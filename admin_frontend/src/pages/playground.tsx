/**
 * @file playground.tsx
 * @description Playground page (`/playground`): ask the live chatbot questions and see
 * the streamed answer together with the exact passages it was built from, to check
 * documents, prompts and retrieval rules end to end. A side panel scopes retrieval to a
 * source, adds metadata filters and sets how many passages reach the model.
 * Logic lives in {@link usePlaygroundLogic}.
 */
import { useEffect, useState, type ReactNode } from 'react'
import usePlaygroundLogic, { type Turn } from '../utilities/playground_utilities'
import {
    EmptyState,
    Eyebrow,
    Notice,
    Rule,
    SectionHead,
    Sheet,
    Spinner
} from '../components/ui/primitives'
import type { Source } from '../models/Type'

/**
 * Retrieved passages appear as numbered footnotes under the answer. The system
 * prompt asks the model to cite as [1], [2] — so this numbering is the same
 * numbering the answer refers to, and carries meaning rather than decorating.
 *
 * Clicking a footnote expands the passage text and its link. With no sources at all,
 * a prominent "not grounded" warning is shown instead.
 *
 * @param sources - Passages returned with the answer, in citation order.
 */
const Footnotes = ({ sources }: { sources: Source[] }) => {
    // Index of the footnote whose full passage text is expanded (one at a time).
    const [openIdx, setOpenIdx] = useState<number | null>(null)

    if (sources.length === 0) {
        return (
            <p className='ui-ungrounded mt-4 font-mono text-[10.5px] uppercase tracking-[0.08em]'>
                No passages retrieved — this answer is not grounded in your documents
            </p>
        )
    }

    return (
        <div className='mt-5 border-t border-rule pt-3'>
            <Eyebrow>Sources</Eyebrow>
            <ol className='mt-2 grid gap-1.5'>
                {sources.map((s, i) => {
                    const open = openIdx === i
                    return (
                        <li key={s.node_id} className='grid grid-cols-[1.75rem_1fr] gap-2'>
                            <span className='ui-cite pt-0.5 font-mono text-[11px]'>[{i + 1}]</span>
                            <div>
                                <button
                                    type='button'
                                    onClick={() => setOpenIdx(open ? null : i)}
                                    aria-expanded={open}
                                    className='ui-src-btn text-[12px] leading-relaxed text-neutral-700'
                                >
                                    <span className='text-ink'>
                                        {s.document_name ?? s.source ?? 'Untitled'}
                                    </span>
                                    {s.section && <span className='text-muted'> · {s.section}</span>}
                                    {s.pages && <span className='text-muted'> · σελ. {s.pages}</span>}
                                    {s.course_code && (
                                        <span className='ui-cite ml-1.5 font-mono text-[10.5px]'>
                                            {s.course_code}
                                        </span>
                                    )}
                                    {typeof s.score === 'number' && (
                                        <span className='ml-2 font-mono text-[10px] text-neutral-400'>
                                            {s.score.toFixed(3)}
                                        </span>
                                    )}
                                </button>
                                {open && (
                                    <div className='mt-2 border-l-2 border-rule bg-neutral-50 px-3 py-2'>
                                        <p className='whitespace-pre-wrap text-[12px] leading-relaxed text-neutral-600'>
                                            {s.text}
                                        </p>
                                        {s.url && (
                                            <a
                                                href={s.url}
                                                target='_blank'
                                                rel='noreferrer'
                                                className='ui-cite mt-2 inline-block font-mono text-[10px] uppercase tracking-[0.08em] underline underline-offset-2'
                                            >
                                                Open source
                                            </a>
                                        )}
                                    </div>
                                )}
                            </div>
                        </li>
                    )
                })}
            </ol>
        </div>
    )
}

/**
 * Render answer text with links as anchors.
 *
 * The answer arrives as plain text in a whitespace-pre-wrap block, so a
 * markdown link the model produced shows up literally as "[text](url)". This
 * turns those, and bare URLs, into anchors.
 *
 * Deliberately not a markdown library: the answer is streaming, so the string
 * is re-parsed on every token. A full parser over a partial document is both
 * wasteful and prone to flicker as half-finished syntax resolves. Links are
 * the only markup the prompt asks for.
 *
 * Only http(s) is linked. A model that emits `javascript:` or `data:` -- from
 * a prompt-injected document, say -- must not get a clickable one.
 */
// Group 1+2: markdown link [label](url). Group 3: bare http(s) URL.
const LINK_RE = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"')\]]+)/g

/**
 * Splits answer text into plain strings and <a> elements (see the comment above).
 * @param text - The (possibly partial) answer text.
 * @returns Nodes to render inside the answer paragraph.
 */
const linkify = (text: string): ReactNode[] => {
    const out: ReactNode[] = []
    let last = 0
    let key = 0

    for (const m of text.matchAll(LINK_RE)) {
        const at = m.index ?? 0
        if (at > last) out.push(text.slice(last, at))

        const [full, label, mdUrl, bareUrl] = m
        const href = mdUrl ?? bareUrl
        // Trailing punctuation belongs to the sentence, not the URL. Only for
        // bare URLs -- a markdown link's extent is already explicit.
        let display = label ?? href
        let tail = ''
        if (!mdUrl) {
            const trimmed = href.replace(/[.,;:!?»)]+$/, '')
            tail = href.slice(trimmed.length)
            display = trimmed
        }
        const target = mdUrl ?? display

        out.push(
            <a
                key={`l${key++}`}
                href={target}
                target='_blank'
                rel='noreferrer noopener'
                className='ui-link'
            >
                {display}
            </a>
        )
        if (tail) out.push(tail)
        last = at + full.length
    }

    if (last < text.length) out.push(text.slice(last))
    return out
}


/**
 * Renders one transcript entry: a user question (crimson left rule), or an assistant
 * answer card with the rewritten search query (if any), linkified text, a blinking
 * caret while streaming, and the source footnotes.
 */
const TurnBlock = ({ turn }: { turn: Turn }) => {
    if (turn.role === 'user') {
        return (
            <div
                className='border-l-2 pl-4'
                style={{ borderColor: 'var(--color-crimson, #9b1b30)' }}
            >
                <Eyebrow>Ερώτηση</Eyebrow>
                <p className='mt-1 whitespace-pre-wrap text-[14px] leading-relaxed text-ink'>
                    {turn.text}
                </p>
            </div>
        )
    }

    return (
        <div className='border border-rule bg-white p-5'>
            {turn.normalised && (
                <p className='mb-3 border-l-2 border-rule bg-neutral-50 px-3 py-1.5 font-mono text-[10.5px] leading-relaxed text-muted'>
                    <span className='uppercase tracking-[0.08em]'>Searched for</span>{' '}
                    {turn.normalised}
                </p>
            )}
            <p className='whitespace-pre-wrap text-[13.5px] leading-[1.75] text-neutral-800'>
                {linkify(turn.text)}
                {turn.streaming && (
                    /*
                     * The progress indicator belongs at the point of growth.
                     * A spinner below the transcript, while text is visibly
                     * appearing above it, reads as two separate things
                     * happening.
                     */
                    <span aria-hidden className='ui-caret' />
                )}
            </p>
            {turn.streaming && (
                <span className='sr-only' role='status' aria-live='polite'>
                    Η απάντηση γράφεται
                </span>
            )}
            {turn.sources && <Footnotes sources={turn.sources} />}
        </div>
    )
}

/** Playground page component: transcript + question form on the left, scope panel on the right. */
const Playground = () => {
    const {
        question,
        setQuestion,
        turns,
        isAsking,
        errorMsg,
        counts,
        scope,
        toggleSource,
        clearScope,
        multiSourceUnsupported,
        filters,
        setFilters,
        topN,
        setTopN,
        ask,
        stop,
        clear,
        endRef,
        inputRef
    } = usePlaygroundLogic()

    // Source names for the scope checkboxes.
    const sourceNames = Object.keys(counts)

    // True once the first token has been received for the turn in progress.
    // Separates "still retrieving" from "writing the answer" -- they need
    // different affordances and the old single `isAsking` could not tell them
    // apart.
    const streaming = turns.some((t) => t.streaming)

    /*
     * Grow the question box to fit what is in it.
     *
     * Three rows was enough for "ποτε ειναι η εξεταστικη" and nothing else.
     * A realistic test question -- the kind with a clause about which year the
     * student is in -- scrolled inside a box too short to show it, so you
     * could not read back what you were about to ask.
     *
     * Height is reset to auto first: scrollHeight only shrinks if the element
     * is allowed to collapse before it is measured. Depending on `question`
     * rather than on the change event means it also collapses after a send,
     * when the hook clears the field.
     */
    useEffect(() => {
        const el = inputRef.current
        if (!el) return
        el.style.height = 'auto'
        el.style.height = `${Math.min(el.scrollHeight, 340)}px`
    }, [question, inputRef])

    return (
        <div className='grid gap-6 lg:grid-cols-[1fr_19rem] lg:items-start'>
            {/*
              Control styles, scoped to this page.

              Here rather than index.css because `btn`, `btn-quiet`, `crimson`
              and `warn` are custom tokens: while the theme is not compiling
              they produce nothing, which left every button as bare text, the
              citation markers the same colour as body copy, and the "not
              grounded in your documents" warning invisible.

              Three weights on this page:
                quiet    outlined   Clear -- discards the transcript
                primary  filled     Ask -- the action the page exists for
                ghost    text only  Reset, + Add, row × -- small, reversible
            */}
            <style>{`
                .ui-btn {
                    --crimson: var(--color-crimson, #9b1b30);
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    gap: 0.4rem;
                    padding: 0.45rem 0.95rem;
                    border: 1px solid transparent;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 10.5px;
                    text-transform: uppercase;
                    letter-spacing: 0.09em;
                    line-height: 1.4;
                    cursor: pointer;
                    transition: background-color 140ms ease, color 140ms ease,
                                border-color 140ms ease, transform 90ms ease, filter 140ms ease;
                }
                .ui-btn:focus-visible { outline: 2px solid var(--crimson); outline-offset: 2px; }
                .ui-btn:not(:disabled):active { transform: translateY(1px); }
                .ui-btn:disabled { opacity: 0.4; cursor: not-allowed; }

                .ui-quiet { background: #ffffff; border-color: #e5e5e5; color: #1a1a1a; }
                .ui-quiet:not(:disabled):hover { background: #f5f5f5; border-color: #9a9a9a; }

                .ui-primary { background: var(--crimson); border-color: var(--crimson); color: #ffffff; }
                .ui-primary:not(:disabled):hover { filter: brightness(1.18); }

                /* Small reversible actions in the scope panel. */
                .ui-ghost {
                    --crimson: var(--color-crimson, #9b1b30);
                    background: transparent;
                    border: none;
                    padding: 0.15rem 0.3rem;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 10px;
                    text-transform: uppercase;
                    letter-spacing: 0.08em;
                    color: #7a7a7a;
                    cursor: pointer;
                    transition: color 130ms ease, background-color 130ms ease;
                }
                .ui-ghost:hover { color: var(--crimson); background: rgba(155, 27, 48, 0.06); }
                .ui-ghost:focus-visible { outline: 2px solid var(--crimson); outline-offset: 2px; }

                .ui-x {
                    --crimson: var(--color-crimson, #9b1b30);
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    width: 1.5rem; height: 1.5rem;
                    border: 1px solid transparent;
                    background: transparent;
                    color: #7a7a7a;
                    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
                    font-size: 12px;
                    line-height: 1;
                    cursor: pointer;
                    transition: background-color 130ms ease, color 130ms ease, border-color 130ms ease;
                }
                .ui-x:hover { background: var(--crimson); border-color: var(--crimson); color: #ffffff; }
                .ui-x:focus-visible { outline: 2px solid var(--crimson); outline-offset: 2px; }

                /* Citation markers and the answer's provenance affordances. */
                .ui-cite { color: var(--color-crimson, #9b1b30); }
                .ui-src-btn { text-align: left; transition: color 130ms ease; }
                .ui-src-btn:hover { color: var(--color-crimson, #9b1b30); }

                /*
                 * An answer with no retrieved passages is the single most
                 * important state on this page -- it means the model answered
                 * from its own weights, not from the documents. It must not be
                 * quiet.
                 */
                .ui-ungrounded {
                    border-left: 2px solid var(--color-warn, #b45309);
                    background: rgba(180, 83, 9, 0.06);
                    color: var(--color-warn, #b45309);
                    padding: 0.5rem 0.75rem;
                }

                .ui-textarea {
                    display: block;
                    width: 100%;
                    box-sizing: border-box;
                    border: 1px solid #e5e5e5;
                    background: #ffffff;
                    padding: 0.7rem 0.85rem;
                    font-size: 13.5px;
                    line-height: 1.65;
                    color: #262626;
                    outline: none;
                    resize: vertical;
                    transition: border-color 140ms ease, box-shadow 140ms ease;
                }
                .ui-textarea::placeholder { color: #a3a3a3; }
                .ui-textarea:focus {
                    border-color: var(--color-crimson, #9b1b30);
                    box-shadow: 0 0 0 1px var(--color-crimson, #9b1b30);
                }
                .ui-textarea:disabled { background: #fafafa; color: #737373; cursor: not-allowed; }

                /*
                 * Blinking caret at the tail of a streaming answer. Stepped
                 * rather than eased so it reads as a cursor rather than a
                 * pulse, and it collapses to a static bar under
                 * prefers-reduced-motion.
                 */
                .ui-caret {
                    display: inline-block;
                    width: 2px;
                    height: 1.05em;
                    margin-left: 0.12em;
                    transform: translateY(0.16em);
                    background: var(--color-crimson, #9b1b30);
                    animation: ui-blink 1s steps(2, start) infinite;
                }
                @keyframes ui-blink { to { visibility: hidden; } }
                @media (prefers-reduced-motion: reduce) {
                    .ui-caret { animation: none; opacity: 0.5; }
                }

                /* Links inside an answer. Underlined rather than colour-only,
                   so they are distinguishable without relying on hue. */
                .ui-link {
                    color: var(--color-crimson, #9b1b30);
                    text-decoration: underline;
                    text-underline-offset: 2px;
                    overflow-wrap: anywhere;
                }
                .ui-link:hover { background: rgba(155, 27, 48, 0.08); }
                .ui-link:focus-visible {
                    outline: 2px solid var(--color-crimson, #9b1b30);
                    outline-offset: 2px;
                }

                .ui-num { -moz-appearance: textfield; appearance: textfield; }
                .ui-num::-webkit-outer-spin-button,
                .ui-num::-webkit-inner-spin-button { -webkit-appearance: none; margin: 0; }
            `}</style>

            <Sheet>
                <SectionHead
                    label='Playground'
                    title='Δοκιμή του chatbot'
                    action={
                        turns.length > 0 && (
                            <button
                                type='button'
                                onClick={clear}
                                title='Discard this transcript and start again'
                                className='ui-btn ui-quiet'
                            >
                                Clear
                            </button>
                        )
                    }
                />
                <Rule />

                <div className='min-h-[22rem] px-6 py-6'>
                    {turns.length === 0 && !isAsking ? (
                        <EmptyState
                            title='Καμία ερώτηση ακόμη'
                            hint='Ask something a real user would ask. The answer comes back with the exact passages it was built from, so you can see whether the documents actually cover the question.'
                        />
                    ) : (
                        <div className='grid gap-6'>
                            {/* Index keys are fine: turns are only appended, or all cleared. */}
                            {turns.map((turn, i) => (
                                <TurnBlock key={i} turn={turn} />
                            ))}
                            {/*
                              Retrieval only. Once an assistant turn exists the
                              caret inside it takes over, so the two indicators
                              never overlap.
                            */}
                            {isAsking && !streaming && (
                                <div className='flex items-center gap-2 text-muted'>
                                    <Spinner />
                                    <span className='font-mono text-[10.5px] uppercase tracking-[0.1em]'>
                                        Αναζήτηση στα έγγραφα
                                    </span>
                                </div>
                            )}
                            {/* Scroll anchor for auto-scrolling to the newest message. */}
                            <div ref={endRef} />
                        </div>
                    )}
                </div>

                {errorMsg && (
                    <div className='px-6 pb-4'>
                        <Notice>{errorMsg}</Notice>
                    </div>
                )}

                <Rule />

                <form onSubmit={ask} className='px-6 py-5'>
                    <label htmlFor='question' className='sr-only'>
                        Ερώτηση
                    </label>
                    <textarea
                        id='question'
                        ref={inputRef}
                        value={question}
                        onChange={(e) => setQuestion(e.target.value)}
                        // Cmd/Ctrl+Enter sends; plain Enter inserts a newline.
                        onKeyDown={(e) => {
                            if (e.key === 'Enter' && (e.metaKey || e.ctrlKey)) void ask()
                        }}
                        rows={5}
                        // Editable while an answer streams. Generation takes
                        // seconds and the next question is often already formed;
                        // locking the field for the duration wastes that. Send
                        // is what stays blocked, not typing.
                        disabled={false}
                        placeholder='Π.χ. Ποιες είναι οι προϋποθέσεις για την πτυχιακή εργασία;'
                        // width comes from .ui-textarea. minHeight is the floor
                        // the auto-grow cannot drop below; maxHeight matches the
                        // 340px cap in the effect, so the box stops growing and
                        // starts scrolling at the same point instead of jumping
                        // between the two behaviours.
                        style={{ width: '100%', minHeight: '9rem', maxHeight: '340px' }}
                        className='field ui-textarea'
                    />
                    <div className='mt-3 flex items-center justify-between gap-3'>
                        <span className='font-mono text-[10px] uppercase tracking-[0.08em] text-neutral-400'>
                            ⌘ / Ctrl + Enter to send
                        </span>
                        {/*
                          Two buttons rather than one that changes action under
                          the cursor. A single button flipping from Ask to Stop
                          mid-render is how people cancel answers they meant to
                          keep.
                        */}
                        {isAsking ? (
                            <button
                                type='button'
                                onClick={stop}
                                title='Stop generating'
                                className='ui-btn ui-quiet'
                            >
                                Stop
                            </button>
                        ) : (
                            <button
                                type='submit'
                                disabled={!question.trim()}
                                className='ui-btn ui-primary'
                            >
                                Ask
                            </button>
                        )}
                    </div>
                </form>
            </Sheet>

            {/* ------------------------------------------------------ scope panel */}
            <Sheet accent={false} className='lg:sticky lg:top-28'>
                <div className='flex items-baseline justify-between gap-2 px-6 pb-4 pt-5'>
                    <span
                        className='font-mono text-[10.5px] uppercase tracking-[0.16em]'
                        style={{ color: 'var(--color-crimson, #9b1b30)' }}
                    >
                        Scope
                    </span>
                    {/* Reset clears both the source scope and the metadata filters. */}
                    {(scope.length > 0 || filters.length > 0) && (
                        <button
                            type='button'
                            onClick={() => {
                                clearScope()
                                setFilters([])
                            }}
                            className='ui-ghost'
                        >
                            Reset
                        </button>
                    )}
                </div>
                <Rule />

                <div className='px-6 py-5'>
                    {/* Source checkboxes with their chunk counts. */}
                    <Eyebrow>Sources</Eyebrow>
                    <ul className='mt-2 grid gap-2'>
                        {sourceNames.length === 0 && (
                            <li className='text-[12px] text-muted'>
                                No indexed documents yet. Upload one and wait for it to report Ready.
                            </li>
                        )}
                        {sourceNames.map((name) => (
                            <li key={name}>
                                <label className='flex cursor-pointer items-center justify-between gap-2'>
                                    <span className='flex items-center gap-2'>
                                        <input
                                            type='checkbox'
                                            checked={scope.includes(name)}
                                            onChange={() => toggleSource(name)}
                                            style={{ accentColor: 'var(--color-crimson, #9b1b30)' }}
                                            className='h-3.5 w-3.5'
                                        />
                                        <span className='text-[12px] text-neutral-700'>{name}</span>
                                    </span>
                                    <span className='font-mono text-[10.5px] text-neutral-400'>
                                        {counts[name]}
                                    </span>
                                </label>
                            </li>
                        ))}
                    </ul>
                    <p className='mt-3 text-[11.5px] leading-relaxed text-muted'>
                        {scope.length === 0
                            ? 'Searching every source.'
                            : multiSourceUnsupported
                              ? 'The filter takes one source at a time, so this selection is being ignored. Pick a single source to restrict retrieval.'
                              : `Restricted to “${scope[0]}”.`}
                    </p>

                    <Rule className='my-5' />

                    <div className='flex items-baseline justify-between'>
                        <Eyebrow>Metadata filter</Eyebrow>
                        <button
                            type='button'
                            onClick={() => setFilters([...filters, { key: '', value: '' }])}
                            className='ui-ghost'
                        >
                            + Add
                        </button>
                    </div>
                    <p className='mt-1.5 text-[11.5px] leading-relaxed text-muted'>
                        Exact match on a chunk's metadata, e.g. <code>semester</code> = 7. Applied
                        while the pool fills, so it narrows rather than trims.
                    </p>
                    <ul className='mt-2 grid gap-2'>
                        {/* Key/value filter rows; incomplete rows are ignored when the question is sent. Values are sent as strings. */}
                        {filters.map((f, i) => (
                            <li key={i} className='grid grid-cols-[1fr_1fr_auto] gap-1.5'>
                                <input
                                    value={f.key}
                                    onChange={(e) =>
                                        setFilters(
                                            filters.map((x, idx) =>
                                                idx === i ? { ...x, key: e.target.value } : x
                                            )
                                        )
                                    }
                                    placeholder='key'
                                    aria-label={`Filter ${i + 1} key`}
                                    className='field px-2 py-1 font-mono text-[11px]'
                                />
                                <input
                                    value={f.value}
                                    onChange={(e) =>
                                        setFilters(
                                            filters.map((x, idx) =>
                                                idx === i ? { ...x, value: e.target.value } : x
                                            )
                                        )
                                    }
                                    placeholder='value'
                                    aria-label={`Filter ${i + 1} value`}
                                    className='field px-2 py-1 font-mono text-[11px]'
                                />
                                <button
                                    type='button'
                                    onClick={() => setFilters(filters.filter((_, idx) => idx !== i))}
                                    aria-label={`Remove filter ${i + 1}`}
                                    title='Remove this filter'
                                    className='ui-x'
                                >
                                    ×
                                </button>
                            </li>
                        ))}
                    </ul>

                    <Rule className='my-5' />

                    <div className='grid gap-1.5'>
                        <label htmlFor='topn' className='eyebrow'>
                            Passages to the model
                        </label>
                        <input
                            id='topn'
                            type='number'
                            min={1}
                            max={50}
                            value={topN}
                            onChange={(e) => setTopN(Number(e.target.value))} // clamped to 1-50 when sent
                            className='field ui-num w-full min-w-0 font-mono'
                        />
                        <p className='text-[11.5px] leading-relaxed text-muted'>
                            How many survive reranking. Sibling expansion can push the final count
                            above this.
                        </p>
                    </div>
                </div>
            </Sheet>
        </div>
    )
}

export default Playground
