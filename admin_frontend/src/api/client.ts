/**
 * @file client.ts
 * @description Low-level HTTP client for the backend API.
 *
 * - {@link api}: JSON request helpers (GET/POST/PUT/PATCH/DELETE + multipart upload)
 *   with a request timeout, cookie credentials, and uniform {@link ApiError}s.
 * - {@link stream}: POSTs JSON and parses the `text/event-stream` response into
 *   {@link SseFrame}s, as an async generator (used by the playground).
 *
 * The base URL comes from the `VITE_API_BASE` env var, falling back to `/api`
 * (expected to be proxied to the backend by Vite in dev / the web server in prod).
 */

// API base URL without a trailing slash, so paths can always start with '/'.
const BASE = (import.meta.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')

// FIX: nothing in the app ever cancelled a request. If the API accepted the connection
// and then stalled, `isAsking` / `isSaving` / `isUploading` stayed true forever and the
// only way out was a page reload. 30s covers every JSON endpoint here; uploads opt out
// by passing 0.
const DEFAULT_TIMEOUT_MS = 120_000

/**
 * Error thrown by every API call.
 * `status` is the HTTP status, or 0 when no response was received (network error,
 * timeout, cancellation). `message` is already human-readable and safe to show.
 */
export class ApiError extends Error{
    /** HTTP status, or 0 when no response was received. */
    status: number
    constructor(status:number, message:string){
        super(message)
        this.name = 'ApiError'
        this.status=status
    }
}

/**
 * Builds a readable error message from a failed response.
 * Uses FastAPI's `detail` field when present (a string, or a list of validation
 * errors whose `msg`s are joined); otherwise falls back to a message per status code.
 */
async function readError(res:Response): Promise<string>{
    try{
        const body = await res.json();
        const detail = body?.detail;
        if (typeof detail === 'string') return detail
        if (Array.isArray(detail)){
            return detail.map((d: {msg?: string}) => d?.msg ?? "Invalid value").join('; ')
        }
    } catch{
        // Body was not JSON (or empty): fall through to the generic messages below.
    }
    // FIX: "Your sessions has expired" -> "Your session has expired".
    if (res.status === 401) return "Your session has expired. Sign in again";
    if (res.status === 403) return "You do not have permissions to do that";
    if (res.status >= 500) return "The server could not complete the request";
    return `Request failed with status ${res.status}`
}

/** fetch options plus a per-request timeout (ms; 0 disables it). */
interface RequestOptions extends RequestInit{
    timeoutMs?: number
}

/**
 * Performs a request and returns the parsed JSON body.
 * @typeParam T - Expected response type (not validated at runtime).
 * @param path  - API path, appended to {@link BASE}.
 * @param init  - fetch options plus `timeoutMs`.
 * @returns Parsed JSON, or `undefined` for 204 / non-JSON responses.
 * @throws {@link ApiError} on network failure, timeout or a non-2xx status.
 */
async function request<T>(path:string, init:RequestOptions = {}): Promise<T>{
    const {timeoutMs = DEFAULT_TIMEOUT_MS, ...rest} = init
    const controller = new AbortController()
    const timer = timeoutMs > 0 ? window.setTimeout(() => controller.abort(), timeoutMs) : undefined

    let res: Response
    try{
        res = await fetch(`${BASE}${path}`, {
            credentials: 'include', // send the session cookie, also cross-origin
            signal: controller.signal,
            ...rest
        })
    } catch(err){
        // FIX: every network-layer failure was reported as "Cannot reach the server",
        // including a timeout, which sends people to check a server that is running fine.
        if (err instanceof DOMException && err.name === 'AbortError'){
            throw new ApiError(0, "The request took too long and was cancelled. Try again.")
        }
        throw new ApiError(0, "Cannot reach the server. Check that the API is running.")
    } finally {
        if (timer !== undefined) window.clearTimeout(timer)
    }

    if(!res.ok) throw new ApiError(res.status, await readError(res))
    if (res.status === 204) return undefined as T
    const type = res.headers.get('content-type') ?? '';
    // NOTE: a 200 with a non-JSON body still resolves to `undefined` cast as T. That is
    // deliberate for the `void` endpoints (logout, remove), but it means a
    // misconfigured proxy returning an HTML error page with a 200 hands `undefined` to
    // callers that expect `Doc[]`, and the crash surfaces far from the cause. If you
    // want it caught here, throw when T is expected to be JSON.
    return (type.includes('application/json') ? await res.json() : undefined) as T;
}

/** fetch options for a JSON body. */
const json = (body: unknown): RequestInit => ({
    headers: {"Content-Type": 'application/json'},
    body: JSON.stringify(body)
})

/**
 * JSON API helpers. `<T,>` (with the comma) is the TSX-safe way to write a generic arrow
 * function. A body is only sent (with a JSON content type) when one is given.
 */
export const api = {
    /** GET `path`. */
    get: <T,>(path:string) => request<T>(path),
    /** POST `body` as JSON (no body when omitted). */
    post: <T,>(path:string, body?:unknown) => request<T>(path, {method: 'POST', ...(body === undefined ? {} : json(body))}),
    /** PUT `body` as JSON (no body when omitted). */
    put: <T,>(path:string, body?:unknown) => request<T>(path, {method: 'PUT', ...(body === undefined ? {} : json(body))}),
    /** PATCH `body` as JSON (no body when omitted). */
    patch: <T,>(path:string, body?:unknown) => request<T>(path, {method: 'PATCH', ...(body === undefined ? {} : json(body))}),
    /** DELETE `path`. */
    del: <T,>(path:string) => request<T>(path, {method: 'DELETE'}),
    /** POST a multipart form, without the request timeout. */
    // Uploads opt out of the timeout: a large PDF over a slow link is not a stall.
    upload: <T,>(path:string, form: FormData) => request<T>(path, {method:'POST', body: form, timeoutMs: 0}),
}

/** One parsed server-sent event: its `event:` name (default `message`) and JSON-decoded `data:`. */
export interface SseFrame{
    /** Value of the `event:` line; `message` when the frame has none. */
    event:string
    /** JSON-decoded `data:` payload. */
    data:unknown
}

// A stream is aborted if no bytes arrive for this long (reset on every chunk), so a
// long but steadily progressing answer is never cut off.
const STREAM_IDLE_TIMEOUT_MS = 120_000

/**
 * POSTs `body` as JSON and yields the server-sent events of the response as they arrive.
 *
 * Usage: `for await (const frame of stream(path, body, signal)) { ... }`.
 * Breaking out of the loop, or aborting `signal`, cancels the underlying request.
 *
 * @param path   - API path.
 * @param body   - JSON-serialisable request body.
 * @param signal - Optional caller signal to cancel the stream (e.g. a Stop button).
 * @throws {@link ApiError} with message `'Cancelled'` when the caller aborted, an
 *         idle-timeout message when the server stopped sending, or the HTTP error.
 */
export async function* stream(
    path: string,
    body: unknown,
    signal?: AbortSignal
): AsyncGenerator<SseFrame>{
    // Internal controller, aborted by either the caller's signal or the idle timer.
    const controller = new AbortController()
    const abort = () => controller.abort()
    signal?.addEventListener('abort',abort)

    let idleTimer: number | undefined
    const resetIdle = () => {
        if (idleTimer !== undefined) window.clearTimeout(idleTimer)
        idleTimer = window.setTimeout(abort, STREAM_IDLE_TIMEOUT_MS)
    }

    let res: Response;
    try{
        resetIdle()
        res = await fetch(`${BASE}${path}`,{
            method: 'POST',
            credentials: 'include',
            headers: {
                'Content-Type': 'application/json',
                Accept: 'text/event-stream',
            },
            body:JSON.stringify(body),
            signal: controller.signal
        })
    }catch(err){
        // Clean up the timer and listener before throwing, since the finally below is not reached yet.
        if (idleTimer !== undefined) window.clearTimeout(idleTimer)
        signal?.removeEventListener('abort', abort)
        if (err instanceof DOMException && err.name === 'AbortError'){
            if (signal?.aborted) throw new ApiError(0, 'Cancelled')
            throw new ApiError(0, 'The answer stopped arriving. Try again.')
        }
        throw new ApiError(0, 'Cannot reach the server. Check that the API is running.')
    }
    if (!res.ok){
        if (idleTimer !== undefined) window.clearTimeout(idleTimer)
        signal?.removeEventListener('abort', abort)
        throw new ApiError(res.status, await readError(res))
    }
    if (!res.body){
        if (idleTimer !== undefined) window.clearTimeout(idleTimer)
        signal?.removeEventListener('abort', abort)
        throw new ApiError(0, 'The server returned no stream')
    }

    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    try{
        for (;;){
            const {done, value} = await reader.read()
            if (done) break
            resetIdle();
            // {stream:true} keeps multi-byte characters (e.g. Greek) that are split across chunks intact.
            buffer += decoder.decode(value, {stream:true})
            let split: number
            // An SSE event ends with a blank line. Process every complete event in the
            // buffer and keep any partial one for the next chunk.
            while((split = buffer.indexOf('\n\n')) !== -1){
                const raw = buffer.slice(0, split);
                buffer = buffer.slice(split + 2)
                let event = 'message';
                const dataLines: string[] = []
                for (const line of raw.split('\n')){
                    if(line.startsWith('event:')) event = line.slice(6).trim()
                    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
                }
                // Comment / keep-alive frames carry no data.
                if (dataLines.length === 0) continue
                try{
                    yield {event, data: JSON.parse(dataLines.join('\n'))}
                }catch{} // malformed JSON frames are skipped silently
            }
        }
    }catch(err){
        if (err instanceof DOMException && err.name === 'AbortError'){
            if (signal?.aborted) throw new ApiError(0, 'Cancelled')
            throw new ApiError(0, 'The answer stopped arriving. Try Again.')
        }
        throw err
    }finally{
        if (idleTimer !== undefined) window.clearTimeout(idleTimer)
        signal?.removeEventListener('abort', abort)
        // Release the connection, also when the consumer stopped iterating early.
        reader.cancel().catch(() => {})
    }
}
