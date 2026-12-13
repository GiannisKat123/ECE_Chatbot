/**
 * @file api.ts
 * @description Widget configuration and the HTTP layer of the public chat widget.
 *
 * - {@link CONFIG}: the single configuration object (API base URL from the host page,
 *   Greek UI copy, history/source limits, timeouts, storage key).
 * - {@link streamChat}: `POST /chat/query/stream`, parsed as Server-Sent Events and
 *   yielded frame by frame.
 * - {@link postChat}: `POST /chat/query`, the non-streaming fallback.
 * - {@link ChatError}: the error both functions throw for HTTP failures, classified so
 *   the UI can show a specific message.
 *
 * Neither endpoint needs authentication; the backend rate-limits per IP (429) and caps
 * concurrent answers (503).
 */
import type { WidgetConfig } from './Types'

/**
 * The widget's configuration. Evaluated once, when the bundle loads, so
 * `window.ECE_CHAT_API` must already be set by then.
 */
export const CONFIG: WidgetConfig = {
    // Set by the host page before this bundle loads. Use a RELATIVE path
    // ('/chatbot-api/api') rather than an absolute one: the widget is embedded
    // in an https:// page, so an http:// origin is blocked as mixed content
    // before CORS is even evaluated, and a cross-origin https one needs a
    // preflight the backend must be configured for. A relative path is
    // same-origin through the site's own reverse proxy -- no CORS, no
    // preflight, no certificate to maintain.
    api: (window.ECE_CHAT_API ?? '').replace(/\/$/, ''),
    title: 'Βοηθός Τμήματος',
    subtitle: 'ΗΜΤΥ — Πανεπιστήμιο Πατρών',
    greeting:
        'Καλώς ήρθατε. Απαντώ σε ερωτήσεις σχετικά με το πρόγραμμα σπουδών, τα '
        + 'μαθήματα, τις εξετάσεις, το διδακτικό προσωπικό και τις διαδικασίες '
        + 'του Τμήματος, με βάση τα επίσημα έγγραφα.',
    placeholder: 'Διατυπώστε την ερώτησή σας…',
    // At most 10: the backend rejects a history longer than that with a 422.
    maxHistory: 8,
    // Source rows rendered under an answer. The server sends the whole
    // reranked pool; a visitor does not read twenty footnotes, and a wall of
    // them buries the one or two the answer actually rests on.
    //
    // Required by WidgetConfig, and it must be set here rather than left to a
    // default: ChatWidget does `sources.slice(0, CONFIG.maxSources)`, and
    // `slice(0, undefined)` returns the WHOLE array. The truncation would
    // silently never happen, which looks like a styling problem rather than a
    // missing setting.
    maxSources: 4,
    // Time to the FIRST FRAME, not the first token. The server sends a
    // `status` frame before it starts retrieving, so this only has to cover
    // connect + handshake -- not retrieval and reranking, which can take far
    // longer than any sane value here.
    firstTokenTimeoutMs: 20_000,
    // Silence this long after a frame counts as a dropped connection. It
    // has to exceed the gap between the `status` frame and the first token,
    // which is retrieval + reranking: 35s observed on CPU, so leave headroom.
    idleTimeoutMs: 120_000,
    storageKey: 'ece-chat-history',
}

/**
 * Whether the host page set `window.ECE_CHAT_API` before the bundle loaded.
 *
 * Kept apart from `CONFIG.api` because `'/'` (API at the site root) is a valid
 * setting that becomes `''` once the trailing slash is stripped, so an empty
 * `CONFIG.api` does not mean "not configured". Read at the same moment as
 * `CONFIG.api`, so a variable set too late is still reported as missing.
 */
export const API_CONFIGURED = window.ECE_CHAT_API !== undefined

/**
 * One parsed Server-Sent Event.
 *
 * The public stream sends `status`, `sources`, `token`, then `done`, or `error` in
 * place of `done` on failure. `data` is the JSON-decoded `data:` field; the caller
 * casts it to the matching frame type from Types.ts.
 */
export interface SseFrame {
    /** Value of the `event:` line; `'message'` when the frame has none (SSE default). */
    event: string
    /** JSON-decoded payload. */
    data: unknown
}

// Visitor-facing messages of ChatError, shared by streamChat and postChat so the
// two endpoints cannot drift apart.
/** 429: the per-IP rate limit of the backend was hit. */
const RATE_MESSAGE = 'Πολλά αιτήματα σε λίγη ώρα. Περίμενε ένα λεπτό.'
/** 503: every concurrency slot of the backend is taken. */
const BUSY_MESSAGE = 'Ο βοηθός εξυπηρετεί αυτή τη στιγμή πολλούς φοιτητές. Δοκίμασε ξανά σε λίγο.'
/** Any other failed response. */
const SERVER_MESSAGE = 'Η υπηρεσία δεν είναι διαθέσιμη.'

/**
 * Error thrown by {@link streamChat} and {@link postChat} for a failed HTTP response.
 * `message` is Greek and meant to be shown to the visitor as is.
 *
 * Network failures and aborts are not wrapped: they surface as the browser's own
 * `TypeError` / `AbortError`, which useChat.ts tells apart from this class.
 */
export class ChatError extends Error {
    /** 'rate' and 'busy' get their own copy; the rest share a generic message. */
    kind: 'rate' | 'busy' | 'network' | 'server'
    /**
     * @param kind - Category of the failure (429 → `rate`, 503 → `busy`, other → `server`).
     * @param message - Visitor-facing message in Greek.
     */
    constructor(kind: ChatError['kind'], message: string) {
        super(message)
        // Set explicitly so the class name survives minification in stack traces / logs.
        this.name = 'ChatError'
        this.kind = kind
    }
}

/**
 * POST a question and yield SSE frames as they arrive.
 *
 * EventSource is not usable: it is GET-only and cannot carry a JSON body.
 * Reading the ReadableStream directly costs about twenty lines and avoids
 * reshaping the endpoint around a transport limitation.
 *
 * @param body - Request body, `{ question, history }` (the backend's `PublicQuery`).
 * @param signal - Aborts the request and ends the generator; used by the stop button
 *   and by the timeouts in useChat.ts.
 * @param onFirstByte - Called once, when the first chunk of the body arrives.
 * @returns An async generator of parsed frames. It finishes when the server closes the
 *   stream, and the underlying reader is always cancelled, also on early `break`.
 * @throws {@link ChatError} for 429, 503 or any other non-OK response (or a response
 *   without a body), before any frame is yielded.
 */
export async function* streamChat(
    body: unknown,
    signal: AbortSignal,
    onFirstByte?: () => void,
): AsyncGenerator<SseFrame> {
    const res = await fetch(`${CONFIG.api}/chat/query/stream`, {
        method: 'POST',
        headers: {
            'Content-Type': 'application/json',
            Accept: 'text/event-stream',
        },
        body: JSON.stringify(body),
        signal,
    })

    if (res.status === 429) {
        throw new ChatError('rate', RATE_MESSAGE)
    }
    if (res.status === 503) {
        // The concurrency cap, not an outage. Worth its own message: "try
        // again shortly" is true and actionable, "service unavailable" is not.
        throw new ChatError('busy', BUSY_MESSAGE)
    }
    if (!res.ok || !res.body) {
        throw new ChatError('server', SERVER_MESSAGE)
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    // Decoded text not yet consumed: a frame can arrive split over several chunks,
    // so whatever follows the last blank line waits here for the rest.
    let buffer = ''
    let first = true

    try {
        for (;;) {
            const { done, value } = await reader.read()
            if (done) break
            if (first) {
                first = false
                onFirstByte?.()
            }

            // stream: true is required, not tidiness. A Greek character is two
            // bytes and can be split across chunk boundaries; decoding each
            // chunk independently corrupts roughly one character in a hundred.
            //
            // The CRLF normalisation is not cosmetic either. SSE frames are
            // separated by a blank line, and this file writes that as '\n\n'
            // -- but minification turns the escape into a template literal
            // holding a LITERAL newline, and a build artefact that passes
            // through a CRLF conversion (git core.autocrlf on Windows is the
            // usual culprit) then searches for '\r\n\r\n'. The server sends
            // '\n\n', indexOf never matches, the buffer grows without bound
            // and not one token is ever yielded.
            //
            // The failure is silent and looks like a slow backend: no frame
            // arrives, firstTokenTimeoutMs fires, and the non-streaming
            // fallback quietly serves the answer in one lump. Normalising the
            // decoded text makes the parser immune to how the bundle was
            // written to disk, and is correct regardless -- the SSE spec
            // allows CR, LF or CRLF as the line terminator, so a server that
            // legitimately sends CRLF works too.
            buffer += decoder.decode(value, { stream: true }).replace(/\r\n?/g, '\n')

            // Consume every complete frame (terminated by a blank line) in the buffer.
            let split: number
            while ((split = buffer.indexOf('\n\n')) !== -1) {
                const raw = buffer.slice(0, split)
                buffer = buffer.slice(split + 2)

                // Minimal SSE field parsing: only `event:` and `data:` are used
                // by this server; `id:`, `retry:` and `:` comment lines are ignored.
                let event = 'message'
                const data: string[] = []
                for (const line of raw.split('\n')) {
                    if (line.startsWith('event:')) event = line.slice(6).trim()
                    else if (line.startsWith('data:')) data.push(line.slice(5).trim())
                }
                // A frame without data (e.g. a keep-alive comment) carries nothing to yield.
                if (!data.length) continue

                try {
                    // Multiple `data:` lines form one payload joined by newlines, per the SSE spec.
                    yield { event, data: JSON.parse(data.join('\n')) }
                } catch {
                    // An unparseable frame is worth skipping, not worth
                    // discarding the answer already on screen.
                }
            }
        }
    } finally {
        // Runs on normal end, on a thrown error and when the consumer breaks out of
        // `for await`: releases the connection. The promise is ignored because
        // cancelling an already-aborted stream rejects, and that is not an error here.
        reader.cancel().catch(() => {})
    }
}

/**
 * Non-streaming fallback.
 *
 * Some corporate proxies buffer text/event-stream into a single delivery,
 * which makes the streaming endpoint look broken rather than slow. Retrying
 * without it is the difference between a working widget and a dead one on
 * those networks.
 *
 * @param body - Same body as {@link streamChat}: `{ question, history }`.
 * @param signal - Aborts the request (the stop button reaches this too).
 * @returns The backend's `PublicAnswer`: the full answer text and its sources. The
 *   type is loose (`unknown[]`); the caller casts the sources to `PublicSource[]`.
 * @throws {@link ChatError} for 429, 503 or any other non-OK status.
 */
export async function postChat(
    body: unknown,
    signal: AbortSignal,
): Promise<{
    /** The complete answer. */
    answer: string
    /** Passages the answer was built from, in citation order. */
    sources: unknown[]
}> {
    const res = await fetch(`${CONFIG.api}/chat/query`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
        signal,
    })
    // Same messages as streamChat: the fallback's error is what the visitor sees
    // when both attempts fail, so it should be just as specific.
    if (res.status === 429) throw new ChatError('rate', RATE_MESSAGE)
    if (res.status === 503) throw new ChatError('busy', BUSY_MESSAGE)
    if (!res.ok) throw new ChatError('server', SERVER_MESSAGE)
    return res.json()
}
