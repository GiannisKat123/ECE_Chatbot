import { useCallback, useEffect, useRef, useState } from 'react'
import { CONFIG, ChatError, postChat, streamChat } from './api'
import type { ChatMessage, PublicSource, SourcesFrame, TokenFrame, ErrorFrame, Turn } from './Types'

/**
 * sessionStorage, not localStorage.
 *
 * A shared library machine must not hand the next student the previous one's
 * conversation. Session scope also means no cookie banner obligation, since
 * nothing survives the tab closing.
 *
 * Wrapped because Safari in private mode throws on access rather than
 * returning null, and an uncaught throw here would take the widget down before
 * it renders.
 */
function loadHistory(): Turn[] {
    try {
        const raw = sessionStorage.getItem(CONFIG.storageKey)
        if (!raw) return []
        const parsed: unknown = JSON.parse(raw)
        if (!Array.isArray(parsed)) return []
        return parsed.filter(
            (t): t is Turn =>
                !!t &&
                typeof t === 'object' &&
                (t as Turn).role !== undefined &&
                ((t as Turn).role === 'user' || (t as Turn).role === 'assistant') &&
                typeof (t as Turn).text === 'string',
        )
    } catch {
        return []
    }
}

function saveHistory(turns: Turn[]): void {
    try {
        // Strip the transient fields: `streaming` persisted as true would
        // restore a caret that never resolves.
        const clean = turns
            .filter((t) => !t.error)
            .slice(-CONFIG.maxHistory)
            .map(({ role, text, sources }) => ({ role, text, sources }))
        sessionStorage.setItem(CONFIG.storageKey, JSON.stringify(clean))
    } catch {
        /* quota exceeded or storage disabled; the widget works without it */
    }
}

export function useChat() {
    const [turns, setTurns] = useState<Turn[]>(loadHistory)
    const [isOpen, setIsOpen] = useState(false)
    const [busy, setBusy] = useState(false)
    const [draft, setDraft] = useState('')

    const abortRef = useRef<AbortController | null>(null)
    const endRef = useRef<HTMLDivElement>(null)
    const inputRef = useRef<HTMLTextAreaElement>(null)

    useEffect(() => saveHistory(turns), [turns])
    useEffect(() => () => abortRef.current?.abort(), [])

    useEffect(() => {
        // turns.length, not turns: the array identity changes on every token,
        // and a smooth scroll fired dozens of times a second fights anyone
        // trying to read back up the transcript.
        endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
    }, [turns.length, busy, isOpen])

    const stop = useCallback(() => abortRef.current?.abort(), [])

    const clear = useCallback(() => {
        abortRef.current?.abort()
        setTurns([])
    }, [])

    const ask = useCallback(
        async (raw: string) => {
            const question = raw.trim()
            if (!question || busy) return

            // Snapshot before appending: the server condenses against prior
            // turns, and including the question itself would have it resolve
            // pronouns against its own text.
            const sent: ChatMessage[] = turns
                .filter((t) => !t.error)
                .slice(-CONFIG.maxHistory)
                .map(({ role, text }) => ({ role, text }))

            setTurns((prev) => [...prev, { role: 'user', text: question }])
            setDraft('')
            setBusy(true)

            const controller = new AbortController()
            abortRef.current = controller

            // Index captured at creation rather than "the last turn": the user
            // can clear the transcript mid-stream, and appending to whatever is
            // last would write into an unrelated bubble.
            let botIndex = -1
            let answer = ''
            let gotToken = false

            const patchBot = (patch: Partial<Turn>) =>
                setTurns((prev) => {
                    if (botIndex < 0 || botIndex >= prev.length) return prev
                    const next = [...prev]
                    next[botIndex] = { ...next[botIndex], ...patch }
                    return next
                })

            const openBot = (sources?: PublicSource[]) =>
                setTurns((prev) => {
                    botIndex = prev.length
                    return [...prev, { role: 'assistant', text: '', sources, streaming: true }]
                })

            // Idle timeout, not a total one: a stream is silent between tokens
            // by design, so elapsed time says nothing. Silence is the signal.
            let idle: number | undefined
            const armIdle = (ms: number) => {
                if (idle) window.clearTimeout(idle)
                idle = window.setTimeout(() => controller.abort(), ms)
            }
            armIdle(CONFIG.firstTokenTimeoutMs)

            try {
                const frames = streamChat({ question, history: sent }, controller.signal, () =>
                    armIdle(CONFIG.idleTimeoutMs),
                )

                for await (const frame of frames) {
                    // Any frame proves the connection is alive and unbuffered,
                    // so switch from the short first-byte timeout to the long
                    // idle one. The server sends `status` before it starts
                    // retrieving precisely so this happens immediately rather
                    // than after half a minute of silence.
                    armIdle(CONFIG.idleTimeoutMs)

                    if (frame.event === 'status') {
                        // Nothing to render: the dots are already showing. It
                        // exists to stop the fallback from firing.
                        continue
                    }

                    if (frame.event === 'sources') {
                        openBot((frame.data as SourcesFrame).sources)
                    } else if (frame.event === 'token') {
                        gotToken = true
                        if (botIndex < 0) openBot()
                        answer += (frame.data as TokenFrame).text
                        patchBot({ text: answer })
                    } else if (frame.event === 'error') {
                        patchBot({ streaming: false })
                        setTurns((prev) => [
                            ...prev,
                            {
                                role: 'assistant',
                                text: (frame.data as ErrorFrame).detail,
                                error: true,
                            },
                        ])
                        break
                    }
                }
                patchBot({ streaming: false })
            } catch (err) {
                patchBot({ streaming: false })

                const aborted = controller.signal.aborted && !gotToken
                if (aborted) {
                    // Nothing arrived before the timeout. Far more often a
                    // proxy buffering the stream than a real outage, so retry
                    // without streaming before saying anything is wrong.
                    try {
                        const data = await postChat({ question, history: sent }, new AbortController().signal)
                        setTurns((prev) => [
                            ...prev,
                            {
                                role: 'assistant',
                                text: data.answer,
                                sources: data.sources as PublicSource[],
                            },
                        ])
                        return
                    } catch {
                        /* fall through to the error below */
                    }
                }

                const message =
                    err instanceof ChatError
                        ? err.message
                        : 'Δεν ήταν δυνατή η σύνδεση. Δοκίμασε ξανά.'

                // A partial answer stays on screen with the error beside it --
                // more use than an empty bubble.
                setTurns((prev) => [...prev, { role: 'assistant', text: message, error: true }])
            } finally {
                if (idle) window.clearTimeout(idle)
                abortRef.current = null
                setBusy(false)
                inputRef.current?.focus()
            }
        },
        [busy, turns],
    )

    return {
        turns,
        isOpen,
        setIsOpen,
        busy,
        draft,
        setDraft,
        ask,
        stop,
        clear,
        endRef,
        inputRef,
    }
}