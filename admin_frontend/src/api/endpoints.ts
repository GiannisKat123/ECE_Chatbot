/**
 * @file endpoints.ts
 * @description Typed wrappers for every backend route the admin UI calls, grouped by
 * area (auth, admins, documents, prompts, chunking config, retrieval config, playground).
 * Paths are relative to the API base URL configured in client.ts. Every function returns
 * a promise that rejects with {@link ApiError} on failure.
 */
import {api, stream} from './client'
import type { AdminCreateFields, Chunk, ChunkingConfig, Doc, DocUpdate, Prompt, PromptKind, PlaygroundAnswer, PlaygroungQuery, RetrievalConfig, RuleSet, UploadFields, UserDetails, ConfigDraft, SourceCounts } from '../models/Type';

/** Session endpoints (cookie-based). */
export const auth = {
    /** Signs in; the server sets the session cookie and returns the user. */
    login: (username:string, password:string) => api.post<UserDetails>('/auth/login', {username, password}),
    /** Ends the session server-side. */
    logout: () => api.post<void>('/auth/logout'),
    /** Returns the current user, or rejects with 401 when there is no valid session. */
    me: () => api.get<UserDetails>('/auth/me')
}

/** Administrator management (admin role only on the server). */
export const admins = {
    /** Lists every administrator account. */
    list: () => api.get<UserDetails[]>('/admins/'),
    /** Creates an account and returns it. */
    // Posted without the trailing slash: the API registers both, but a 307 on a
    // POST drops the body on some clients, so match the shape docs.upload uses.
    create: ({username, email, password, role}: AdminCreateFields) =>
        api.post<UserDetails>('/admins', {username, email, password, role}),
    /** Deletes an administrator by username (URL-encoded, since usernames may contain any character). */
    remove: (username:string) => api.del<void>(`/admins/${encodeURIComponent(username)}`),
}

/** Knowledge-base documents. */
export const docs = {
    /** Lists documents, optionally only those of one index. */
    list: (indexName?: string) => api.get<Doc[]>(`/documents/${indexName ? `?index_name=${encodeURIComponent(indexName)}`: ""}`),
    /** Fetches one document by id. */
    get: (id:string) => api.get<Doc>(`/documents/${id}`),
    /**
     * Uploads a file as multipart/form-data. `index_name` defaults to `'default'` and
     * `selected` to true; optional text fields are only sent when non-empty.
     */
    upload: ({file, name, index_name, link, description, selected}: UploadFields) => {
        const form = new FormData();
        form.append('file', file);
        if (name) form.append('name', name);
        form.append('index_name', index_name ?? 'default');
        if (link) form.append('link', link);
        // Appended only when non-empty, matching how `name` and `link` are
        // handled: an empty part would arrive as '' and the server would have
        // to undo it.
        if (description) form.append('description', description);
        form.append('selected', String(selected ?? true));
        return api.upload<Doc>('/documents', form)
    },
    /** Edits document metadata (partial update). */
    update: (id:string, patch:DocUpdate) => api.patch<Doc>(`/documents/${id}`, patch),
    /** Activates/deactivates a document for retrieval. */
    setSelected: (id:string, selected: boolean) => api.patch<Doc>(`/documents/${id}/selected`, {selected}),
    /** Re-runs chunking and indexing for one document. */
    reindex: (id:string) => api.post<Doc>(`/documents/${id}/reindex`),
    /** Deletes a document together with its chunks. */
    remove: (id:string) => api.del<void>(`/documents/${id}`),
    /** Lists the stored chunks of a document. */
    chunks: (id:string) => api.get<Chunk[]>(`/documents/${id}/chunks`)
}

/** Prompt templates, one per {@link PromptKind}. */
export const prompts = {
    /** Lists the stored templates. */
    list: () => api.get<Prompt[]>('/prompts'),
    /** Fetches the template of one kind. */
    get: (type: PromptKind) => api.get<Prompt>(`/prompts/${type}`),
    /** Creates or replaces the template of the given kind. */
    save: (type:PromptKind, context:string) => api.put<Prompt>('/prompts', {type, context})
}

/** Chunking configuration. */
export const configuration = {
    /** Fetches the stored chunking settings. */
    get: () => api.get<ChunkingConfig>('/config'),
    /** Saves the chunking settings; with `reindex=true` the backend also re-chunks all documents. */
    save: (draft: ConfigDraft, reindex: boolean) => api.put<ChunkingConfig>(`/config?reindex=${reindex}`, draft)
}

/** Retrieval rule-engine configuration. */
export const retrieval = {
    /** Fetches the stored retrieval configuration. */
    get: () => api.get<RetrievalConfig>('/config/retrieval'),
    /** Built-in rule sets, keyed by preset name. */
    presets: () => api.get<Record<string,RuleSet>>('/config/retrieval/presets'),
    /** Saves a rule set; `preset` records which preset it came from (`custom` when edited by hand). */
    save: (rules:RuleSet, preset = 'custom') => api.put<RetrievalConfig>('/config/retrieval', {rules, preset})
}

/** Chat testing against the live RAG pipeline. */
export const playground = {
    /** Asks a question and waits for the complete answer. */
    ask: (payload: PlaygroungQuery) => api.post<PlaygroundAnswer>('/playground/query', payload),
    /** Chunk counts per source, used to populate the source filter. */
    sources: () => api.get<SourceCounts>('/playground/sources'),
    /** Asks a question and yields server-sent events (`sources`, `token`, `error`, ...) as they arrive. Abort with `signal`. */
    askStream: (payload: PlaygroungQuery, signal?: AbortSignal) => stream('/playground/query/stream', payload, signal)
}
