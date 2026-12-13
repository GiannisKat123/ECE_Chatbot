/**
 * @file useChat.ts
 * @description All conversation logic of the widget, as one React hook.
 *
 * {@link useChat} holds the transcript, the open/closed and busy state and the draft
 * question; it sends questions over the streaming endpoint, falls back to the
 * non-streaming one when the stream looks buffered, handles stop / clear and the
 * timeouts, and keeps the transcript in sessionStorage. ChatWidget.tsx only renders
 * what this hook returns.
 *
 * Lifecycle of one question (see `ask`):
 * 1. The user turn is appended and the request starts with a short first-frame timeout.
 * 2. Any frame switches to the longer idle timeout. `sources` opens the assistant
 *    bubble, each `token` appends text to it, `error` adds an error line.
 * 3. If the timeout fires before any token arrives, the question is retried once
 *    through `POST /chat/query`; its answer fills the bubble the stream opened, if any.
 * 4. Any other failure adds an error line (the fallback's error, when it ran), and an
 *    assistant bubble that never received text is removed. A deliberate stop adds
 *    nothing.
 */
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
 *
 * @returns The saved turns, or `[]` when there are none, storage is unavailable or the
 *   value is corrupt. Entries without a valid `role` and string `text` are dropped.
 */
function loadHistory(): Turn[] {
    try {
        const raw = sessionStorage.getItem(CONFIG.storageKey)
        if (!raw) return []
        const parsed: unknown = JSON.parse(raw)
        if (!Array.isArray(parsed)) return []
        // Validate each entry: the value is in storage the page's own scripts can
        // also write, so it is not trusted to have the Turn shape.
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

/**
 * Saves the last {@link WidgetConfig.maxHistory} non-error turns to sessionStorage.
 * Never throws.
 *
 * @param turns - The full transcript.
 */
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
/** Returns a new turn id (`t1`, `t2`, …), used as React key and to patch a turn in place. */
const newTurnId = () => `t${++turnSeq}`

/**
 * State and actions of the chat widget.
 *
 * @returns
 * - `turns`: the transcript, oldest first.
 * - `isOpen` / `setIsOpen`: whether the chat panel is shown.
 * - `busy`: true from sending a question until its answer (or error) is complete.
 * - `draft` / `setDraft`: contents of the question box.
 * - `ask(question)`: sends a question; ignored when blank. While busy, the question is
 *   put in the question box instead of being sent.
 * - `stop()`: aborts the answer in progress, keeping what has arrived.
 * - `clear()`: aborts and empties the transcript.
 * - `endRef`: put on an element at the end of the log; scrolled into view on new turns.
 * - `inputRef`: put on the question textarea; refocused after each answer.
 */
export function useChat() {
    // Lazy initialiser: sessionStorage is read once, on mount, not on every render.
    const [turns, setTurns] = useState<Turn[]>(loadHistory)
    const [isOpen, setIsOpen] = useState(false)
    const [busy, setBusy] = useState(false)
    const [draft, setDraft] = useState('')

    /** Controller of the request in flight (stream or fallback); null when idle. */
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

    // Keep the mirror current and persist after every change (including each token).
    useEffect(() => {
        turnsRef.current = turns
        saveHistory(turns)
    }, [turns])
    useEffect(() => {
        busyRef.current = busy
    }, [busy])
    // On unmount, abort any request still running so it does not set state afterwards.
    useEffect(() => () => abortRef.current?.abort(), [])

    useEffect(() => {
        // turns.length, not turns: the array identity changes on every token,
        // and a smooth scroll fired dozens of times a second fights anyone
        // trying to read back up the transcript.
        endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
    }, [turns.length, busy, isOpen])

    /** Aborts the answer in progress. Text that already arrived stays on screen. */
    const stop = useCallback(() => {
        // Set before aborting: the abort is observed synchronously by the
        // generator, and the catch has to be able to tell a deliberate stop
        // from a dead connection.
        stoppedRef.current = true
        abortRef.current?.abort()
    }, [])

    /**
     * Aborts any answer in progress and empties the transcript (the saved copy is
     * overwritten with `[]` by the persistence effect).
     */
    const clear = useCallback(() => {
        // Counts as a stop, so the aborted request neither falls back nor shows an error.
        stoppedRef.current = true
        abortRef.current?.abort()
        setTurns([])
    }, [])

    /**
     * Sends a question and streams the answer into the transcript.
     *
     * Never rejects: every failure ends up as an error turn (or as nothing, for a
     * deliberate stop). While another answer is in progress the question is not sent
     * but placed in the question box. Stable identity (empty dependency list), see the ref mirrors above.
     *
     * @param raw - The question as typed; trimmed before sending.
     */
    const ask = useCallback(async (raw: string) => {
        const question = raw.trim()
        if (!question) return
        // busyRef rather than `busy`: the state value captured by this stable callback
        // would always be the initial `false`.
        if (busyRef.current) {
            // One answer at a time. A question that arrives meanwhile (typically from
            // the page via `ECEChat.ask`) is left in the question box rather than
            // silently dropped, so the visitor can send it once the answer is done.
            setDraft(question)
            return
        }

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
        // Set synchronously as well: the effect that mirrors `busy` runs only after
        // the re-render, and a second ask() in the same tick must already see it.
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
        /** Whether the assistant bubble has been appended yet. */
        let botOpen = false
        /** Answer text accumulated so far; written whole into the bubble on each token. */
        let answer = ''
        /** Whether any token arrived; decides whether the non-streaming fallback may run. */
        let gotToken = false

        /** Merges `patch` into the assistant turn of this question, if it still exists. */
        const patchBot = (patch: Partial<Turn>) =>
            setTurns((prev) => {
                const at = prev.findIndex((t) => t.id === botId)
                if (at === -1) return prev
                const next = [...prev]
                next[at] = { ...next[at], ...patch }
                return next
            })

        /** Appends the (empty, streaming) assistant turn once; later calls do nothing. */
        const openBot = (sources?: PublicSource[]) => {
            if (botOpen) return
            botOpen = true
            setTurns((prev) => [
                ...prev,
                { id: botId, role: 'assistant', text: '', sources, streaming: true },
            ])
        }

        /**
         * Removes this question's assistant turn if it holds no text. Used before an
         * error is shown when no token arrived, so the error does not sit under a
         * blank bubble with a source list.
         */
        const dropEmptyBot = () =>
            setTurns((prev) => prev.filter((t) => t.id !== botId || t.text !== ''))

        // Idle timeout, not a total one: a stream is silent between tokens
        // by design, so elapsed time says nothing. Silence is the signal.
        let idle: number | undefined
        /** (Re)starts the timer that aborts the request after `ms` of silence. */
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
                    // Close the partial answer and show the server's message after it.
                    // A bubble that never received a token is removed instead.
                    patchBot({ streaming: false })
                    if (!gotToken) dropEmptyBot()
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
                // `done` (and any unknown event) needs no handling: the stream
                // simply ends after it.
            }
            patchBot({ streaming: false })
        } catch (err) {
            patchBot({ streaming: false })

            /**
             * The error the visitor is told about. Starts as the stream's error and
             * is replaced by the fallback's when the fallback runs and fails: that
             * one is more recent and more specific (e.g. a 429 or 503 from
             * `POST /chat/query`, rather than the AbortError of the timeout).
             */
            let failure: unknown = err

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
                // Registered so the stop button and clear() can cancel the fallback too.
                abortRef.current = retry
                try {
                    const data = await postChat({ question, history: sent }, retry.signal)
                    const sources = data.sources as PublicSource[]
                    if (botOpen) {
                        // A `sources` frame arrived before the stream went silent,
                        // so an empty bubble is already on screen. Fill that one in;
                        // appending a new turn would leave the empty bubble (with its
                        // source list) above a second copy of the answer.
                        patchBot({ text: data.answer, sources, streaming: false })
                    } else {
                        setTurns((prev) => [
                            ...prev,
                            { id: botId, role: 'assistant', text: data.answer, sources },
                        ])
                    }
                    return
                } catch (fallbackErr) {
                    // The stop button reaches the fallback too, and cancelling
                    // it is still a stop rather than an error.
                    if (stoppedRef.current) return
                    failure = fallbackErr
                }
            }

            // Only ChatError messages are written for visitors; anything else
            // (network TypeError, AbortError from a timeout) gets a generic one.
            const message =
                failure instanceof ChatError
                    ? failure.message
                    : 'Δεν ήταν δυνατή η σύνδεση. Δοκίμασε ξανά.'

            // No token ever arrived, so the bubble (if a `sources` frame opened
            // one) is empty: remove it rather than leave a blank answer with a
            // source list above the error.
            if (!gotToken) dropEmptyBot()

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
        /** The conversation, restored from sessionStorage when the page loads. */
        turns,
        /** Whether the chat panel is open. */
        isOpen,
        /** Setter of `isOpen`. */
        setIsOpen,
        /** True while an answer is in progress. */
        busy,
        /** Text in the input box. */
        draft,
        /** Setter of `draft`. */
        setDraft,
        ask,
        stop,
        clear,
        /** Element at the end of the conversation, scrolled into view on new turns. */
        endRef,
        /** The question text area. */
        inputRef,
    }
}
