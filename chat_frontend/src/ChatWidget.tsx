/**
 * @file ChatWidget.tsx
 * @description The widget's UI: a round launcher button in the bottom-right corner
 * that opens a chat panel (header, transcript, question box).
 *
 * All state and behaviour come from {@link useChat}; this file only renders it. It also
 * publishes `window.ECEChat` so the host page can open the widget or ask a question
 * from its own buttons, and closes the panel on Escape.
 *
 * Contents, top to bottom: inline SVG icons, `linkify` (safe link rendering of answer
 * text), `Sources` (numbered footnotes under an answer), `Bubble` (one turn),
 * `Searching` (wait indicator) and the default-exported `ChatWidget`.
 *
 * Styling is Tailwind (see index.css); `navy` and `maroon` are the department colours
 * defined there. Visible copy is Greek.
 */
import { useEffect, useState, type ReactNode } from 'react'
import { CONFIG } from './api'
import { useChat } from './useChat'
import type { PublicSource, Turn } from './Types'

/* ------------------------------------------------------------------ icons */

/**
 * A single-path, stroked 24×24 icon that takes the current text colour.
 * Decorative only (`aria-hidden`): the button around it carries the `aria-label`.
 *
 * @param d - SVG path data, one of {@link D}.
 * @param className - Size classes; defaults to 16px.
 */
const Icon = ({ d, className = 'h-4 w-4' }: { d: string; className?: string }) => (
    <svg
        aria-hidden
        className={className}
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth={2}
        strokeLinecap="round"
        strokeLinejoin="round"
    >
        <path d={d} />
    </svg>
)

/**
 * Path data of the icons used by the widget, inlined so the bundle needs no icon
 * library or extra requests: chat (launcher), close, trash (clear), send, stop.
 */
const D = {
    chat: 'M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z',
    close: 'M18 6 6 18M6 6l12 12',
    trash: 'M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6',
    send: 'm22 2-7 20-4-9-9-4Z',
    stop: 'M6 6h12v12H6z',
}

/* --------------------------------------------------------------- linkify */

/**
 * Render answer text with links as anchors.
 *
 * Returns React nodes rather than assigning innerHTML. The text comes from a
 * model reading admin-uploaded documents, so it is not trusted: `innerHTML`
 * would make any script or `onerror=` sequence inside a source PDF executable
 * on every page of the site.
 *
 * Deliberately not a markdown library. The string is re-parsed on every token
 * while streaming, and a full parser over a half-written document flickers as
 * incomplete syntax resolves. Links are the only markup the prompt requests.
 *
 * Only http(s) is linked, so `javascript:` stays inert text.
 */
// Two alternatives, so each match fills either groups 1+2 or group 3:
//   1, 2: markdown link `[label](https://…)`
//   3:    bare `https://…` URL, stopping at whitespace, quotes, `<>`, `)` or `]`.
const LINK_RE = /\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|(https?:\/\/[^\s<>"')\]]+)/g

/**
 * Splits answer text into plain strings and `<a>` elements.
 *
 * @param text - Answer text, possibly incomplete while streaming.
 * @returns Nodes to render in order; links open in a new tab with `noopener`.
 */
function linkify(text: string): ReactNode[] {
    const out: ReactNode[] = []
    /** End of the previous match; text between it and the next match is plain. */
    let last = 0
    // Plain strings in the array need no key; only the anchors do.
    let key = 0

    for (const m of text.matchAll(LINK_RE)) {
        const at = m.index ?? 0
        if (at > last) out.push(text.slice(last, at))

        const [full, label, mdUrl, bareUrl] = m
        let href = mdUrl ?? bareUrl
        let display = label ?? href
        let tail = ''

        if (!mdUrl) {
            // Trailing punctuation belongs to the sentence, not the URL. Only
            // for bare URLs -- a markdown link's extent is already explicit.
            const trimmed = href.replace(/[.,;:!?»)\]]+$/, '')
            tail = href.slice(trimmed.length)
            href = trimmed
            display = trimmed
        }

        out.push(
            <a
                key={`l${key++}`}
                href={href}
                target="_blank"
                rel="noreferrer noopener"
                className="underline decoration-1 underline-offset-2 [overflow-wrap:anywhere] hover:opacity-80"
            >
                {display}
            </a>,
        )
        if (tail) out.push(tail)
        last = at + full.length
    }

    if (last < text.length) out.push(text.slice(last))
    return out
}

/* ---------------------------------------------------------------- pieces */

/**
 * Retrieved passages as numbered footnotes, the same way the admin playground
 * shows them. The numbering matches the [1] [2] the prompt cites with, so it
 * carries meaning rather than decorating.
 *
 * Each row shows title (or document name / source), section, pages and course code,
 * and expands on click to the passage text and a link to the original document. An
 * empty list renders a warning that the answer is not backed by the department's
 * documents.
 *
 * @param sources - The answer's sources in server order; only the first
 *   {@link WidgetConfig.maxSources} are shown.
 */
const Sources = ({ sources }: { sources: PublicSource[] }) => {
    // Index of the expanded row; one at a time, so opening a row closes the other.
    const [openIdx, setOpenIdx] = useState<number | null>(null)

    if (sources.length === 0) {
        return (
            <p className="mt-3 border-l-2 border-amber-600 bg-amber-600/5 px-2.5 py-1.5 text-[11px] leading-snug text-amber-700">
                Καμία πηγή δεν ανακτήθηκε — η απάντηση δεν τεκμηριώνεται από τα έγγραφα
                του Τμήματος.
            </p>
        )
    }

    // Truncate, never reorder or de-duplicate.
    //
    // The numbering below is positional: [2] under the answer means "the second
    // passage the model was given", which is what the model cites with. Dropping
    // an entry from the middle would shift every row after it and quietly point
    // each citation at the wrong passage. Taking a prefix leaves the surviving
    // indices exactly where they were.
    //
    // A citation past the cut simply has no visible row. That is the honest
    // trade for a readable footnote list, and it is rare: the server ranks the
    // pool, so the passages an answer rests on are almost always the first few.
    const shown = sources.slice(0, CONFIG.maxSources)

    return (
        <div className="mt-3 border-t border-neutral-200 pt-2.5">
            <span className="text-[10px] font-semibold uppercase tracking-wider text-neutral-400">
                Πηγές
            </span>
            <ol className="mt-1.5 grid gap-1.5">
                {shown.map((s, i) => {
                    const open = openIdx === i
                    return (
                        <li
                            key={s.node_id}
                            className="grid grid-cols-[1.5rem_1fr] gap-1.5 text-[11.5px] leading-snug"
                        >
                            <span className="pt-px font-mono text-[10.5px] text-maroon">
                                [{i + 1}]
                            </span>
                            <div>
                                <button
                                    type="button"
                                    onClick={() => setOpenIdx(open ? null : i)}
                                    aria-expanded={open}
                                    className="text-left leading-relaxed text-neutral-700 hover:text-maroon"
                                >
                                    <span className="text-neutral-800">
                                        {s.title ?? s.document_name ?? s.source ?? 'Χωρίς τίτλο'}
                                    </span>
                                    {s.section && (
                                        <span className="text-neutral-400"> · {s.section}</span>
                                    )}
                                    {s.pages && (
                                        <span className="text-neutral-400"> · σελ. {s.pages}</span>
                                    )}
                                    {s.course_code && (
                                        <span className="ml-1 font-mono text-[10px] text-maroon">
                                            {s.course_code}
                                        </span>
                                    )}
                                </button>
                                {open && (
                                    <div className="mt-1.5 border-l-2 border-neutral-200 bg-neutral-50 px-2.5 py-2">
                                        <p className="whitespace-pre-wrap text-[11px] leading-relaxed text-neutral-600">
                                            {s.text}
                                        </p>
                                        {s.url && (
                                            <a
                                                href={s.url}
                                                target="_blank"
                                                rel="noreferrer noopener"
                                                className="mt-1.5 inline-block font-mono text-[9.5px] uppercase tracking-wider text-maroon underline underline-offset-2"
                                            >
                                                Άνοιγμα πηγής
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
 * One turn of the transcript.
 *
 * - Error turns: a full-width alert box (`role="alert"`, so screen readers announce it).
 * - User turns: navy bubble on the right, plain text.
 * - Assistant turns: white bubble on the left, with links rendered by {@link linkify},
 *   a blinking caret while streaming, and the {@link Sources} list once complete.
 *
 * Text is rendered as React text (never as HTML), with line breaks kept by
 * `whitespace-pre-wrap`.
 *
 * @param turn - The turn to render.
 */
const Bubble = ({ turn }: { turn: Turn }) => {
    if (turn.error) {
        return (
            <div
                role="alert"
                className="self-stretch rounded-lg border border-maroon/30 bg-maroon/5 px-3 py-2 text-[13px] text-maroon"
            >
                {turn.text}
            </div>
        )
    }

    if (turn.role === 'user') {
        return (
            <div className="max-w-[88%] self-end whitespace-pre-wrap break-words rounded-xl rounded-br-sm bg-navy px-3 py-2 text-[14px] text-white">
                {turn.text}
            </div>
        )
    }

    return (
        <div className="max-w-[88%] self-start whitespace-pre-wrap break-words rounded-xl rounded-bl-sm border border-neutral-200 bg-white px-3 py-2 text-[14px] text-neutral-800">
            <span className="[&_a]:text-maroon">{linkify(turn.text)}</span>
            {turn.streaming && (
                // The progress indicator belongs where the text is growing. A
                // separate spinner below, while words appear above it, reads as
                // two things happening at once.
                <span
                    aria-hidden
                    className="ml-0.5 inline-block h-[1.05em] w-[2px] translate-y-[0.16em] bg-navy-light motion-safe:animate-blink"
                />
            )}
            {/* Sources only once the answer is complete, so the list does not sit
                between the growing text and the reader. `sources` is undefined (no
                list, no warning) when the answer had no `sources` frame. */}
            {!turn.streaming && turn.sources && <Sources sources={turn.sources} />}
        </div>
    )
}

/**
 * Shown between sending a question and the first token.
 *
 * That gap is retrieval and reranking -- observed at over thirty seconds on
 * CPU -- so it needs to look like work in progress rather than a stall. Three
 * bouncing dots imply "typing", which sets an expectation of a second or two
 * and reads as broken once it lasts half a minute. A spinner with a label
 * says what is happening and carries a long wait.
 *
 * `role="status"` makes screen readers announce the label politely.
 */
const Searching = () => (
    <div className="flex items-center gap-2 self-start px-1 py-1" role="status">
        <svg
            aria-hidden
            className="h-4 w-4 motion-safe:animate-spin"
            viewBox="0 0 24 24"
            fill="none"
        >
            {/* Track and arc, rather than a rotating dash pattern: the two-part
                shape reads as a spinner at 16px, where a single stroked circle
                looks like it is not moving. */}
            <circle
                cx="12" cy="12" r="10"
                stroke="currentColor" strokeWidth="3"
                className="text-neutral-200"
            />
            <path
                d="M12 2a10 10 0 0 1 10 10"
                stroke="currentColor" strokeWidth="3" strokeLinecap="round"
                className="text-navy"
            />
        </svg>
        <span className="text-[11.5px] text-neutral-500">
            Αναζήτηση στα έγγραφα…
        </span>
    </div>
)

/* ---------------------------------------------------------------- widget */

/**
 * Root component of the widget, rendered by mount.tsx inside the shadow root.
 *
 * Closed: a 56px round launcher button. Open: a dialog panel (390px wide, up to 620px
 * tall; nearly full-screen below Tailwind's `sm` breakpoint of 640px) with
 * - a header with title, subtitle, clear and close buttons,
 * - the transcript (`role="log"`): the greeting, every turn, and the
 *   {@link Searching} indicator while waiting for the first token,
 * - a footer with an auto-growing textarea, a send button (a stop button while busy)
 *   and a disclaimer that answers may contain errors.
 *
 * Enter sends on desktop, Shift+Enter inserts a newline; Escape closes the panel.
 */
export default function ChatWidget() {
    const { turns, isOpen, setIsOpen, busy, draft, setDraft, ask, stop, clear, endRef, inputRef } =
        useChat()

    // Expose an imperative handle so the site can drive the widget:
    //   <button onclick="ECEChat.ask('Πότε είναι η εξεταστική;')">
    useEffect(() => {
        window.ECEChat = {
            open: () => setIsOpen(true),
            close: () => setIsOpen(false),
            ask: (q: string) => {
                setIsOpen(true)
                void ask(q)
            },
            clear,
        }
        return () => {
            delete window.ECEChat
        }
    }, [ask, clear, setIsOpen])

    // Listener on `document`, not on the panel: Escape should close the widget even
    // when focus is on the host page. Key events cross the shadow boundary.
    useEffect(() => {
        const onKey = (e: KeyboardEvent) => {
            if (e.key === 'Escape' && isOpen) setIsOpen(false)
        }
        document.addEventListener('keydown', onKey)
        return () => document.removeEventListener('keydown', onKey)
    }, [isOpen, setIsOpen])

    // Focus the question box on open. Deferred a little so the panel (and the
    // textarea in it) has been rendered by the time focus is requested.
    useEffect(() => {
        if (isOpen) setTimeout(() => inputRef.current?.focus(), 40)
    }, [isOpen, inputRef])

    /**
     * Resizes the textarea to its content, up to 110px (then it scrolls).
     * Resetting to `auto` first lets the height shrink when text is deleted.
     */
    const grow = (el: HTMLTextAreaElement) => {
        el.style.height = 'auto'
        el.style.height = `${Math.min(el.scrollHeight, 110)}px`
    }

    // True once the answer's bubble exists (caret shown); until then a busy
    // widget shows the Searching indicator instead.
    const streaming = turns.some((t) => t.streaming)

    return (
        // z-index sits below a WordPress admin bar (99999) and below the
        // 2147483647 that cookie banners use, but above ordinary page content
        // and sticky headers.
        <div className="fixed bottom-5 right-5 z-[99990] max-sm:inset-x-3 max-sm:bottom-3">
            {isOpen ? (
                <div
                    role="dialog"
                    aria-label={CONFIG.title}
                    className="flex w-[min(390px,calc(100vw-32px))] flex-col overflow-hidden rounded-xl border border-neutral-200 bg-white shadow-2xl motion-safe:animate-rise max-sm:h-[calc(100dvh-90px)] max-sm:w-full sm:h-[min(620px,calc(100dvh-120px))]"
                >
                    <header className="flex flex-shrink-0 items-center gap-2 bg-navy px-3.5 py-3 text-white">
                        <div className="flex-1">
                            <h2 className="text-[14.5px] font-semibold leading-tight">
                                {CONFIG.title}
                            </h2>
                            <p className="text-[11.5px] leading-tight opacity-80">
                                {CONFIG.subtitle}
                            </p>
                        </div>
                        <button
                            type="button"
                            onClick={clear}
                            aria-label="Καθαρισμός συνομιλίας"
                            className="rounded p-1.5 hover:bg-white/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
                        >
                            <Icon d={D.trash} />
                        </button>
                        <button
                            type="button"
                            onClick={() => setIsOpen(false)}
                            aria-label="Κλείσιμο"
                            className="rounded p-1.5 hover:bg-white/20 focus-visible:outline focus-visible:outline-2 focus-visible:outline-white"
                        >
                            <Icon d={D.close} />
                        </button>
                    </header>

                    {/* overscroll-contain stops a flick at the end of the log
                        from scrolling the page behind the widget. */}
                    <div
                        role="log"
                        className="flex flex-1 flex-col gap-3 overflow-y-auto overscroll-contain bg-neutral-50 p-3.5"
                    >
                        {/* Greeting: always first, styled like an assistant bubble,
                            but not part of `turns`, so it is never sent or stored. */}
                        <div className="max-w-[88%] self-start rounded-xl rounded-bl-sm border border-neutral-200 bg-white px-3 py-2 text-[14px] text-neutral-800">
                            {CONFIG.greeting}
                        </div>

                        {/* Restored turns carry no id, so the index is the
                            fallback; live turns always have one. */}
                        {turns.map((t, i) => (
                            <Bubble key={t.id ?? `h${i}`} turn={t} />
                        ))}

                        {busy && !streaming && <Searching />}

                        {/* Scroll anchor: useChat scrolls this into view on new turns. */}
                        <div ref={endRef} />
                    </div>

                    <footer className="flex-shrink-0 border-t border-neutral-200 bg-white px-2.5 py-2.5">
                        <div className="flex items-end gap-1.5">
                            <textarea
                                ref={inputRef}
                                rows={1}
                                value={draft}
                                aria-label="Ερώτηση"
                                placeholder={CONFIG.placeholder}
                                onChange={(e) => {
                                    setDraft(e.target.value)
                                    grow(e.target)
                                }}
                                onKeyDown={(e) => {
                                    // On a phone the return key inserts a
                                    // newline, which is what people expect
                                    // there; Enter-to-send is a desktop idiom.
                                    const mobile = /Mobi|Android/i.test(navigator.userAgent)
                                    if (e.key === 'Enter' && !e.shiftKey && !mobile) {
                                        e.preventDefault()
                                        void ask(draft)
                                    }
                                }}
                                className="max-h-[110px] min-h-[38px] flex-1 resize-none rounded-lg border border-neutral-300 px-2.5 py-2 text-[14px] text-neutral-900 outline-none focus:border-navy focus:ring-1 focus:ring-navy"
                            />
                            {/* One slot: stop while an answer is in progress, send otherwise. */}
                            {busy ? (
                                <button
                                    type="button"
                                    onClick={stop}
                                    aria-label="Διακοπή"
                                    className="grid h-[38px] w-[38px] flex-shrink-0 place-items-center rounded-lg border border-neutral-300 text-neutral-500 hover:border-navy hover:text-maroon"
                                >
                                    <Icon d={D.stop} />
                                </button>
                            ) : (
                                <button
                                    type="button"
                                    onClick={() => void ask(draft)}
                                    disabled={!draft.trim()}
                                    aria-label="Αποστολή"
                                    className="grid h-[38px] w-[38px] flex-shrink-0 place-items-center rounded-lg bg-navy text-white disabled:opacity-40"
                                >
                                    <Icon d={D.send} />
                                </button>
                            )}
                        </div>
                        <p className="mt-1.5 px-0.5 text-[10.5px] leading-snug text-neutral-400">
                            Οι απαντήσεις βασίζονται στα έγγραφα του Τμήματος και μπορεί να
                            περιέχουν λάθη.
                        </p>
                    </footer>
                </div>
            ) : (
                <button
                    type="button"
                    onClick={() => setIsOpen(true)}
                    aria-label="Άνοιγμα βοηθού Τμήματος"
                    className="grid h-14 w-14 place-items-center rounded-full bg-navy text-white shadow-lg transition hover:-translate-y-0.5 hover:shadow-xl focus-visible:outline focus-visible:outline-[3px] focus-visible:outline-offset-[-6px] focus-visible:outline-white max-sm:ml-auto"
                >
                    <Icon d={D.chat} className="h-6 w-6" />
                </button>
            )}
        </div>
    )
}