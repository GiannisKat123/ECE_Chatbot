/**
 * @file Types.ts
 * @description Shared TypeScript types of the public chat widget: chat turns, the
 * retrieved-source shape, the payloads of each SSE frame, the widget configuration,
 * and the globals the host page and the widget exchange through `window`.
 *
 * Types for the public chat widget.
 *
 * Mirrors the backend's public chat models (`PublicMessage`, `PublicSourceOut`,
 * `PublicAnswer` in models.py) and the `/chat` routes in fast_api.py. The public
 * source has the same fields as the admin playground's `Source`, plus `title`
 * and `kind`. It is still declared here rather than imported from the dashboard's
 * models/Type.ts: the widget is a separate bundle, and the two shapes are free to
 * diverge (the backend's `_public_source` is the place to filter fields for the
 * public).
 */

/**
 * One message of the conversation, in the exact shape the backend accepts as a
 * history item (`PublicMessage`: `role` plus `text`, at most 4000 characters).
 */
export interface ChatMessage {
    /** Who wrote the message: the visitor (`user`) or the chatbot (`assistant`). */
    role: 'user' | 'assistant'
    /** The message text. For an assistant turn this grows token by token while streaming. */
    text: string
}

/**
 * What a visitor is allowed to see about a retrieved passage.
 *
 * The same shape the admin playground receives.
 *
 * Deliberately identical: a reduced public variant meant every field the
 * dashboard renders had to be re-derived server-side, and a field missed
 * there surfaced as a placeholder in the UI that looked like a bug.
 *
 * Mirrors the backend's `PublicSourceOut` model. Sent in the `sources` SSE frame
 * and in the `sources` array of the non-streaming `POST /chat/query` answer.
 */
export interface PublicSource {
    /** Id of the indexed chunk. Unique within one answer, so it is used as the React key. */
    node_id: string
    /** Reranker score of the passage; not rendered by the widget. */
    score: number | null
    /** Index / source collection the passage came from; last fallback for the row label. */
    source: string | null
    /** Human-readable title of the passage; preferred label of the source row. */
    title: string | null
    /** Kind of passage as classified by the backend; not rendered by the widget. */
    kind: string | null
    /** Id of the uploaded document the chunk belongs to; not rendered by the widget. */
    document_id: string | null
    /** File / display name of that document; label of the row when there is no title. */
    document_name: string | null
    /** Section heading inside the document, shown after the label. */
    section: string | null
    /** Page or page range as a string (e.g. `"12-13"`), shown as "σελ. …". */
    pages: string | null
    /** Link to the original document; rendered as "Άνοιγμα πηγής" when set. */
    url: string | null
    /** Course code the passage refers to, shown as a small tag. */
    course_code: string | null
    /** Full chunk text, revealed when the visitor expands the row. */
    text: string
}

/**
 * A message as the widget holds it in state: a {@link ChatMessage} plus the
 * UI-only fields needed while it streams and when it is rendered.
 *
 * Only `role`, `text` and `sources` are written to sessionStorage (see
 * `saveHistory` in useChat.ts).
 */
export interface Turn extends ChatMessage {
    /**
     * Identity for in-place updates while streaming.
     *
     * Not persisted: restored turns have none, and nothing patches them.
     */
    id?: string
    /** Passages the answer was generated from; only set on assistant turns. */
    sources?: PublicSource[]
    /** True while tokens are still arriving, so the bubble can show a caret. */
    streaming?: boolean
    /** Rendered as an inline error rather than a message bubble. */
    error?: boolean
}

/** Payload of the `sources` SSE frame, sent once before generation. */
export interface SourcesFrame {
    /** Every passage handed to the model, in the server's ranking order. */
    sources: PublicSource[]
}

/** Payload of each `token` frame. */
export interface TokenFrame {
    /** The next piece of the answer, to be appended to what has arrived so far. */
    text: string
}

/** Payload of the `error` frame, which replaces `done` on mid-stream failure. */
export interface ErrorFrame {
    /** Greek, visitor-facing error message written by the server; shown as is. */
    detail: string
}

/**
 * Static configuration of the widget. The single instance is `CONFIG` in api.ts;
 * only `api` comes from the host page, everything else is fixed at build time.
 */
export interface WidgetConfig {
    /** API origin, no trailing slash. Set via window.ECE_CHAT_API. */
    api: string
    /** Heading of the chat panel; also its accessible name (`aria-label`). */
    title: string
    /** Smaller line under the title (department and university). */
    subtitle: string
    /** Welcome text shown as the first assistant bubble. Never sent to the server or stored. */
    greeting: string
    /** Placeholder text of the question box. */
    placeholder: string
    /**
     * Turns sent back to the server; the condense step reads the last four.
     *
     * Also the number of turns kept in sessionStorage. Must stay at or below the
     * backend's limit of 10 history messages, or every request is rejected (422).
     */
    maxHistory: number
    /**
     * Source rows rendered under an answer.
     *
     * The server sends the whole reranked pool (20). A visitor does not
     * read twenty footnotes, and a wall of them buries the one or two the
     * answer actually rests on. Truncation only -- the order is the
     * server's ranking, so the first rows are the best ones.
     */
    maxSources: number
    /** No first token by now means a buffering proxy -- fall back to POST. */
    firstTokenTimeoutMs: number
    /** Silence this long mid-stream counts as a dropped connection. */
    idleTimeoutMs: number
    /** sessionStorage key the transcript is saved under. */
    storageKey: string
}

// Augments the global `Window` type, so the reads and writes of these two
// globals in api.ts and ChatWidget.tsx type-check without casts.
declare global {
    interface Window {
        /**
         * API base URL, set by the host page in a `<script>` BEFORE the widget
         * bundle loads (it is read once, when api.ts is evaluated). Without it the
         * widget does not mount.
         */
        ECE_CHAT_API?: string
        /**
         * Imperative handle the widget publishes once mounted, so the host page can
         * drive it, e.g. `<button onclick="ECEChat.ask('…')">`. Removed again on unmount.
         */
        ECEChat?: {
            /** Opens the chat panel. */
            open: () => void
            /** Closes the chat panel (the transcript is kept). */
            close: () => void
            /**
             * Opens the panel and sends `question`. While an answer is in progress the
             * question is placed in the question box instead, for the visitor to send.
             */
            ask: (question: string) => void
            /** Stops any answer in progress and empties the transcript. */
            clear: () => void
        }
    }
}
