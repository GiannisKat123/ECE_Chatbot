const BASE = (import.meta.env.VITE_API_BASE ?? '/api').replace(/\/$/, '')

// FIX: nothing in the app ever cancelled a request. If the API accepted the connection
// and then stalled, `isAsking` / `isSaving` / `isUploading` stayed true forever and the
// only way out was a page reload. 30s covers every JSON endpoint here; uploads opt out
// by passing 0.
const DEFAULT_TIMEOUT_MS = 120_000

export class ApiError extends Error{
    status: number
    constructor(status:number, message:string){
        super(message)
        this.name = 'ApiError'
        this.status=status
    }
}

async function readError(res:Response): Promise<string>{
    try{
        const body = await res.json();
        const detail = body?.detail;
        if (typeof detail === 'string') return detail
        if (Array.isArray(detail)){
            return detail.map((d: {msg?: string}) => d?.msg ?? "Invalid value").join('; ')
        }
    } catch{

    }
    // FIX: "Your sessions has expired" -> "Your session has expired".
    if (res.status === 401) return "Your session has expired. Sign in again";
    if (res.status === 403) return "You do not have permissions to do that";
    if (res.status >= 500) return "The server could not complete the request";
    return `Request failed with status ${res.status}`
}

interface RequestOptions extends RequestInit{
    timeoutMs?: number
}

async function request<T>(path:string, init:RequestOptions = {}): Promise<T>{
    const {timeoutMs = DEFAULT_TIMEOUT_MS, ...rest} = init
    const controller = new AbortController()
    const timer = timeoutMs > 0 ? window.setTimeout(() => controller.abort(), timeoutMs) : undefined

    let res: Response
    try{
        res = await fetch(`${BASE}${path}`, {
            credentials: 'include',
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

const json = (body: unknown): RequestInit => ({
    headers: {"Content-Type": 'application/json'},
    body: JSON.stringify(body)
})

export const api = {
    get: <T,>(path:string) => request<T>(path),
    post: <T,>(path:string, body?:unknown) => request<T>(path, {method: 'POST', ...(body === undefined ? {} : json(body))}),
    put: <T,>(path:string, body?:unknown) => request<T>(path, {method: 'PUT', ...(body === undefined ? {} : json(body))}),
    patch: <T,>(path:string, body?:unknown) => request<T>(path, {method: 'PATCH', ...(body === undefined ? {} : json(body))}),
    del: <T,>(path:string) => request<T>(path, {method: 'DELETE'}),
    // Uploads opt out of the timeout: a large PDF over a slow link is not a stall.
    upload: <T,>(path:string, form: FormData) => request<T>(path, {method:'POST', body: form, timeoutMs: 0}),
}

export interface SseFrame{
    event:string
    data:unknown
}

const STREAM_IDLE_TIMEOUT_MS = 120_000

export async function* stream(
    path: string,
    body: unknown,
    signal?: AbortSignal
): AsyncGenerator<SseFrame>{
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
            buffer += decoder.decode(value, {stream:true})
            let split: number
            while((split = buffer.indexOf('\n\n')) !== -1){
                const raw = buffer.slice(0, split);
                buffer = buffer.slice(split + 2)
                let event = 'message';
                const dataLines: string[] = []
                for (const line of raw.split('\n')){
                    if(line.startsWith('event:')) event = line.slice(6).trim()
                    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
                }
                if (dataLines.length === 0) continue
                try{
                    yield {event, data: JSON.parse(dataLines.join('\n'))}
                }catch{}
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
        reader.cancel().catch(() => {})
    }
}