/**
 * @file playground_utilities.ts
 * @description State and behaviour of the Playground page ({@link usePlaygroundLogic}):
 * a chat with the live RAG pipeline, streamed token by token, with optional source
 * scoping, metadata filters and a top-N setting, so admins can test changes to
 * documents, prompts and retrieval rules before students see them.
 */
import { type SourceCounts, type ChatMessage, type Source } from "../models/Type"
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react"
import { playground } from "../api/endpoints"
import { ApiError } from "../api/client"

/** One message of the playground transcript (richer than the {@link ChatMessage} sent as history). */
export interface Turn {
    /** Who wrote the turn. */
    role: 'user' | 'assistant'
    /** Turn text; grows while an answer streams. */
    text: string
    /** Passages the answer was built from (assistant turns only). */
    sources?: Source[]
    /** The standalone question produced by the condense step, if it changed the question. */
    normalised?: string | null
    /** True while the answer is still arriving. */
    // True while tokens are still arriving for this turn. Lets the transcript
    // show a caret on the growing answer instead of a spinner below it.
    streaming?: boolean
}

/** One metadata filter row of the form (`key = value`), turned into the request's `where`. */
export interface FilterPair {
    /** Metadata field name. */
    key: string
    /** Value it must equal. */
    value: string
}

/**
 * Playground page logic.
 *
 * State overview:
 * - `question`  text of the input box; `turns` the transcript.
 * - `isAsking`  an answer is streaming.
 * - `counts`    chunks per source (for the source chips); `scope` selected sources.
 * - `filters`   extra metadata filters; `topN` how many chunks to retrieve (clamped 1-50).
 *
 * @returns The state above with setters, `multiSourceUnsupported` (more than one source
 *          selected, which the API cannot filter on), and the actions `ask`, `stop`,
 *          `clear`, `toggleSource`, `clearScope`; plus `endRef` (scroll anchor at the end
 *          of the transcript) and `inputRef` (the question textarea).
 */
const usePlaygroundLogic = () => {
    const [question, setQuestion] = useState('');
    const [turns, setTurns] = useState<Turn[]>([])
    const [isAsking, setIsAsking] = useState(false);
    const [errorMsg, setErrorMsg] = useState('');
    const [counts, setCounts] = useState<SourceCounts>({});
    const [scope, setScope] = useState<string[]>([]);
    const [filters, setFilters] = useState<FilterPair[]>([]);
    const [topN, setTopN] = useState(10)

    const endRef = useRef<HTMLDivElement>(null);
    const inputRef = useRef<HTMLTextAreaElement>(null);
    // Lets the user stop a running answer, and lets unmount cancel it. Without
    // the second, navigating away leaves the stream reading into setState calls
    // on an unmounted component.
    const abortRef = useRef<AbortController | null>(null)

    // Load the per-source chunk counts once; on failure just show no source chips.
    useEffect(() => {
        let alive = true
        playground.sources()
            .then((c) => { if (alive) setCounts(c) })
            .catch(() => { if (alive) setCounts({}) })
        return () => { alive = false }
    }, [])

    // Cancel a running stream on unmount.
    useEffect(() => () => abortRef.current?.abort(), [])

    // Keep the newest message in view.
    useEffect(() => {
        endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
        // turns.length rather than turns: the object identity changes on every
        // token, so depending on `turns` would fire a smooth-scroll animation
        // dozens of times a second and fight the user trying to scroll up.
    }, [turns.length, isAsking])

    /** Adds / removes a source from the scope selection. */
    const toggleSource = (name: string) =>
        setScope((prev) => prev.includes(name) ? prev.filter((s) => s !== name) : [...prev, name])

    /**
     * Builds the metadata filter sent with a question: `source` when exactly one source
     * is selected, plus every complete key/value filter row (trimmed).
     * @returns The filter object, or null when there is nothing to filter on.
     */
    const buildWhere = useCallback((): Record<string, string> | null => {
        const where: Record<string, string> = {}
        if (scope.length === 1) where.source = scope[0]
        for (const f of filters) {
            if (f.key.trim() && f.value.trim()) where[f.key.trim()] = f.value.trim()
        }
        return Object.keys(where).length ? where : null
    }, [scope, filters])

    // The `where` filter is an equality match, so it can express only one source;
    // with several selected, no source filter is sent and the UI warns about it.
    const multiSourceUnsupported = scope.length > 1

    /** Stops the answer that is streaming (keeps what has arrived). */
    const stop = useCallback(() => abortRef.current?.abort(), [])

    /**
     * Sends the current question and streams the answer into the transcript.
     *
     * Flow: append the user turn -> open the stream -> on `sources` append an empty
     * assistant turn with its citations -> on each `token` append text to it -> on
     * `error` show the message and stop. If the request fails before any text arrived,
     * the question is put back in the input and the turn is removed.
     */
    const ask = useCallback(
        async (event?: FormEvent) => {
            event?.preventDefault()
            const text = question.trim();
            if (!text || isAsking) return;

            // Prior turns, as the API's ChatMessage shape (without sources).
            const history: ChatMessage[] = turns.map((t) => ({ role: t.role, text: t.text }))
            setTurns((prev) => [...prev, { role: 'user', text }])
            setQuestion('');
            setIsAsking(true)
            setErrorMsg('')

            const controller = new AbortController()
            abortRef.current = controller

            // The assistant turn is created empty and filled in place. Index is
            // captured now rather than searched for later: the user can clear
            // the transcript mid-stream, and appending to "the last turn" would
            // then write into whatever happens to be there.
            let assistantIndex = -1
            let received = false

            /** Merges `patch` into the assistant turn of this question, if it still exists. */
            const patchAssistant = (patch: Partial<Turn>) =>
                setTurns((prev) => {
                    if (assistantIndex < 0 || assistantIndex >= prev.length) return prev
                    const next = [...prev]
                    next[assistantIndex] = { ...next[assistantIndex], ...patch }
                    return next
                })

            try {
                const frames = playground.askStream(
                    {
                        question: text,
                        history,
                        where: buildWhere(),
                        // Clamp to 1-50; NaN/0 from an empty input falls back to 10.
                        top_n: Math.min(50, Math.max(1, Math.round(topN) || 10)),
                    },
                    controller.signal,
                )

                for await (const frame of frames) {
                    if (frame.event === 'sources') {
                        const data = frame.data as {
                            sources: Source[]
                            normalized_question: string | null
                        }
                        // Sources arrive before any text, so citations render
                        // while the answer is still being written.
                        setTurns((prev) => {
                            assistantIndex = prev.length
                            return [...prev, {
                                role: 'assistant',
                                text: '',
                                sources: data.sources,
                                normalised: data.normalized_question,
                                streaming: true,
                            }]
                        })
                    } else if (frame.event === 'token') {
                        received = true
                        const { text: delta } = frame.data as { text: string }
                        setTurns((prev) => {
                            if (assistantIndex < 0 || assistantIndex >= prev.length) return prev
                            const next = [...prev]
                            const turn = next[assistantIndex]
                            next[assistantIndex] = { ...turn, text: turn.text + delta }
                            return next
                        })
                    } else if (frame.event === 'error') {
                        const { detail } = frame.data as { detail: string }
                        // Mid-stream failure. Whatever arrived stays on screen --
                        // a partial answer with an error beside it is more use
                        // than an empty transcript.
                        setErrorMsg(detail || 'The answer could not be completed')
                        break
                    }
                    // 'done' needs no handling; the loop ends with the stream.
                }

                patchAssistant({ streaming: false })
            }
            catch (err) {
                // A user-initiated stop is not an error worth showing.
                const cancelled = err instanceof ApiError && err.message === 'Cancelled'

                if (received) {
                    // Tokens already landed. Keep them and mark the turn
                    // finished; the text on screen is real, just incomplete.
                    patchAssistant({ streaming: false })
                    if (!cancelled) {
                        setErrorMsg(err instanceof ApiError ? err.message : 'The answer was cut short')
                    }
                } else {
                    if (!cancelled) {
                        setErrorMsg(err instanceof ApiError ? err.message : "The query could not be completed")
                    }
                    // Nothing was produced, so restore the question and take
                    // back the user turn -- but only if it is still the last
                    // one, in case the transcript was cleared in flight.
                    setQuestion(text)
                    setTurns((prev) => {
                        const trimmed =
                            prev.length > 0
                                && prev[prev.length - 1].role === 'user'
                                && prev[prev.length - 1].text === text
                                ? prev.slice(0, -1)
                                : prev
                        // Drop the empty assistant turn if `sources` arrived but
                        // no text ever did.
                        return trimmed.length > 0
                            && trimmed[trimmed.length - 1].role === 'assistant'
                            && trimmed[trimmed.length - 1].text === ''
                            ? trimmed.slice(0, -1)
                            : trimmed
                    })
                }
            }
            finally {
                abortRef.current = null
                setIsAsking(false)
                inputRef.current?.focus()
            }
        }, [question, isAsking, turns, topN, buildWhere]
    )

    return {
        /** Question being typed. */
        question,
        /** Setter of `question`. */
        setQuestion,
        /** Transcript of this session. */
        turns,
        /** True while an answer is being generated. */
        isAsking,
        /** Error message shown on the page; empty when there is none. */
        errorMsg,
        /** Chunk counts per source, for the source filter. */
        counts,
        /** Sources the question is restricted to; empty means all. */
        scope,
        toggleSource,
        /** Clears the source selection. */
        clearScope: () => setScope([]),
        /** True when more than one source is selected: the filter can express only one, so none is sent. */
        multiSourceUnsupported,
        /** Metadata filter rows of the form. */
        filters,
        /** Setter of `filters`. */
        setFilters,
        /** Number of passages to retrieve. */
        topN,
        /** Setter of `topN`. */
        setTopN,
        ask,
        stop,
        /** Clears the transcript, cancelling any answer in progress. */
        // Clear the transcript (cancelling any running answer).
        clear: () => {
            abortRef.current?.abort()
            setTurns([])
            setErrorMsg('')
        },
        /** Element at the end of the transcript, scrolled into view as it grows. */
        endRef,
        /** The question text area. */
        inputRef
    }
}

export default usePlaygroundLogic