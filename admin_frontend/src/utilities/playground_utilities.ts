import { type SourceCounts, type ChatMessage, type Source } from "../models/Type"
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react"
import { playground } from "../api/endpoints"
import { ApiError } from "../api/client"

export interface Turn {
    role: 'user' | 'assistant'
    text: string
    sources?: Source[]
    normalised?: string | null
    // True while tokens are still arriving for this turn. Lets the transcript
    // show a caret on the growing answer instead of a spinner below it.
    streaming?: boolean
}

export interface FilterPair {
    key: string
    value: string
}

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

    useEffect(() => {
        let alive = true
        playground.sources()
            .then((c) => { if (alive) setCounts(c) })
            .catch(() => { if (alive) setCounts({}) })
        return () => { alive = false }
    }, [])

    useEffect(() => () => abortRef.current?.abort(), [])

    useEffect(() => {
        endRef.current?.scrollIntoView({ behavior: 'smooth', block: 'end' })
        // turns.length rather than turns: the object identity changes on every
        // token, so depending on `turns` would fire a smooth-scroll animation
        // dozens of times a second and fight the user trying to scroll up.
    }, [turns.length, isAsking])

    const toggleSource = (name: string) =>
        setScope((prev) => prev.includes(name) ? prev.filter((s) => s !== name) : [...prev, name])

    const buildWhere = useCallback((): Record<string, string> | null => {
        const where: Record<string, string> = {}
        if (scope.length === 1) where.source = scope[0]
        for (const f of filters) {
            if (f.key.trim() && f.value.trim()) where[f.key.trim()] = f.value.trim()
        }
        return Object.keys(where).length ? where : null
    }, [scope, filters])

    const multiSourceUnsupported = scope.length > 1

    const stop = useCallback(() => abortRef.current?.abort(), [])

    const ask = useCallback(
        async (event?: FormEvent) => {
            event?.preventDefault()
            const text = question.trim();
            if (!text || isAsking) return;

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
        question,
        setQuestion,
        turns,
        isAsking,
        errorMsg,
        counts,
        scope,
        toggleSource,
        clearScope: () => setScope([]),
        multiSourceUnsupported,
        filters,
        setFilters,
        topN,
        setTopN,
        ask,
        stop,
        clear: () => {
            abortRef.current?.abort()
            setTurns([])
            setErrorMsg('')
        },
        endRef,
        inputRef
    }
}

export default usePlaygroundLogic