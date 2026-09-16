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
        // restore a caret that never resolves, and `id` only has meaning for
        // the stream that created it.
        const clean = turns
            .filter((t) => !t.error)
            .slice(-CONFIG.maxHistory)
            .map(({ role, text, sources }) => ({ role, text, sources }))
        sessionStorage.setItem(CONFIG.storageKey, JSON.stringify(clean))
    } catch {
        /* quota exceeded or storage disabled; the widget works without it */
    }
}

/** Unique within the tab; only ever compared against turns in this component. */
let turnSeq = 0
const newTurnId = () => `t${++turnSeq}`

export function useChat() {
    const [turns, setTurns] = useState<Turn[]>(loadHistory)
    const [isOpen, setIsOpen] = useState(false)
    const [busy, setBusy] = useState(false)
    const [draft, setDraft] = useState('')

    const abortRef = useRef<AbortController | null>(null)
    const endRef = useRef<HTMLDivElement>(null)
    const inputRef = useRef<HTMLTextAreaElement>(null)

    // Mirrors of state that `ask` reads. Kept in refs so `ask` does not have to
    // list them as dependencies: it is handed to the page as `window.ECEChat.ask`,
    // and a callback whose identity changed on every token would republish that
    // handle dozens of times a second and strand any reference the page held.
    const turnsRef = useRef(turns)
    const busyRef = useRef(busy)
    /** Distinguishes the stop button from a timeout abort. */
    const stoppedRef = useRef(false)

    useEffect(() => {
        turnsRef.current = turns
        saveHistory(turns)
    }, [turns])
    useEffect(() => {
        busyRef.current = busy
    }, [busy])
    useEffect(() => () => abortRef.current?.abort(), [])

    useEffect(() => {
        // turns.length, not turns: the array identity changes on every token,
        // and a smooth scroll fired dozens of times a second fights anyone
        // trying to read back up the transcript.
        endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
    }, [turns.length, busy, isOpen])

    const stop = useCallback(() => {
        // Set before aborting: the abort is observed synchronously by the
        // generator, and the catch has to be able to tell a deliberate stop
        // from a dead connection.
        stoppedRef.current = true
        abortRef.current?.abort()
    }, [])

    const clear = useCallback(() => {
        stoppedRef.current = true
        abortRef.current?.abort()
        setTurns([])
    }, [])

    const ask = useCallback(async (raw: string) => {
        const question = raw.trim()
        if (!question || busyRef.current) return

        // Snapshot before appending: the server condenses against prior
        // turns, and including the question itself would have it resolve
        // pronouns against its own text.
        const sent: ChatMessage[] = turnsRef.current
            .filter((t) => !t.error)
            .slice(-CONFIG.maxHistory)
            .map(({ role, text }) => ({ role, text }))

        setTurns((prev) => [...prev, { id: newTurnId(), role: 'user', text: question }])
        setDraft('')
        setBusy(true)
        busyRef.current = true
        stoppedRef.current = false

        const controller = new AbortController()
        abortRef.current = controller

        // The assistant turn is addressed by id, not by position.
        //
        // An index cannot work here: it is only knowable inside the setState
        // updater, which React defers, so a second token arriving in the same
        // batch still saw "no bubble yet" and opened another one -- producing
        // one bubble per token. An id is known before the update is queued, and
        // still degrades correctly if the user clears the transcript
        // mid-stream: the turn is simply not found and the patch is a no-op.
        const botId = newTurnId()
        let botOpen = false
        let answer = ''
        let gotToken = false

        const patchBot = (patch: Partial<Turn>) =>
            setTurns((prev) => {
                const at = prev.findIndex((t) => t.id === botId)
                if (at === -1) return prev
                const next = [...prev]
                next[at] = { ...next[at], ...patch }
                return next
            })

        const openBot = (sources?: PublicSource[]) => {
            if (botOpen) return
            botOpen = true
            setTurns((prev) => [
                ...prev,
                { id: botId, role: 'assistant', text: '', sources, streaming: true },
            ])
        }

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
                    // Nothing to render: the spinner is already showing. It
                    // exists to stop the fallback from firing.
                    continue
                }

                if (frame.event === 'sources') {
                    const { sources } = frame.data as SourcesFrame
                    // Normally the first frame after `status`, but patching
                    // covers a server that sends it after generation starts.
                    if (botOpen) patchBot({ sources })
                    else openBot(sources)
                } else if (frame.event === 'token') {
                    gotToken = true
                    openBot()
                    answer += (frame.data as TokenFrame).text
                    patchBot({ text: answer })
                } else if (frame.event === 'error') {
                    patchBot({ streaming: false })
                    setTurns((prev) => [
                        ...prev,
                        {
                            id: newTurnId(),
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

            // A deliberate stop is not a failure. Whatever had arrived stays on
            // screen, and nothing else is said about it -- in particular the
            // non-streaming fallback below must not run, or pressing stop
            // during retrieval would deliver the full answer anyway.
            if (stoppedRef.current) return

            if (controller.signal.aborted && !gotToken) {
                // Nothing arrived before the timeout. Far more often a
                // proxy buffering the stream than a real outage, so retry
                // without streaming before saying anything is wrong.
                const retry = new AbortController()
                abortRef.current = retry
                try {
                    const data = await postChat({ question, history: sent }, retry.signal)
                    setTurns((prev) => [
                        ...prev,
                        {
                            id: newTurnId(),
                            role: 'assistant',
                            text: data.answer,
                            sources: data.sources as PublicSource[],
                        },
                    ])
                    return
                } catch {
                    // The stop button reaches the fallback too, and cancelling
                    // it is still a stop rather than an error.
                    if (stoppedRef.current) return
                }
            }

            const message =
                err instanceof ChatError
                    ? err.message
                    : 'Δεν ήταν δυνατή η σύνδεση. Δοκίμασε ξανά.'

            // A partial answer stays on screen with the error beside it --
            // more use than an empty bubble.
            setTurns((prev) => [
                ...prev,
                { id: newTurnId(), role: 'assistant', text: message, error: true },
            ])
        } finally {
            if (idle) window.clearTimeout(idle)
            abortRef.current = null
            busyRef.current = false
            setBusy(false)
            inputRef.current?.focus()
        }
    }, [])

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