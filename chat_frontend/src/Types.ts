/**
 * Types for the public chat widget.
 *
 * Mirrors `api/public_chat.py`. The public endpoint returns a deliberately
 * narrower `Source` than the admin playground does -- no score, no node_id, no
 * chunk text -- so this is not the same `Source` as in the dashboard's
 * models/Type.ts and must not be imported from there.
 */

export interface ChatMessage {
    role: 'user' | 'assistant'
    text: string
}

/** What a visitor is allowed to see about a retrieved passage. */
/**
 * The same shape the admin playground receives.
 *
 * Deliberately identical: a reduced public variant meant every field the
 * dashboard renders had to be re-derived server-side, and a field missed
 * there surfaced as a placeholder in the UI that looked like a bug.
 */
export interface PublicSource {
    node_id: string
    score: number | null
    source: string | null
    title: string | null
    kind: string | null
    document_id: string | null
    document_name: string | null
    section: string | null
    pages: string | null
    url: string | null
    course_code: string | null
    text: string
}

export interface Turn extends ChatMessage {
    sources?: PublicSource[]
    /** True while tokens are still arriving, so the bubble can show a caret. */
    streaming?: boolean
    /** Rendered as an inline error rather than a message bubble. */
    error?: boolean
}

/** Payload of the `sources` SSE frame, sent once before generation. */
export interface SourcesFrame {
    sources: PublicSource[]
}

/** Payload of each `token` frame. */
export interface TokenFrame {
    text: string
}

/** Payload of the `error` frame, which replaces `done` on mid-stream failure. */
export interface ErrorFrame {
    detail: string
}

export interface WidgetConfig {
    /** API origin, no trailing slash. Set via window.ECE_CHAT_API. */
    api: string
    title: string
    subtitle: string
    greeting: string
    placeholder: string
    /** Turns sent back to the server; the condense step reads the last four. */
    maxHistory: number
    /** No first token by now means a buffering proxy -- fall back to POST. */
    firstTokenTimeoutMs: number
    /** Silence this long mid-stream counts as a dropped connection. */
    idleTimeoutMs: number
    storageKey: string
}

declare global {
    interface Window {
        ECE_CHAT_API?: string
        ECEChat?: {
            open: () => void
            close: () => void
            ask: (question: string) => void
            clear: () => void
        }
    }
}