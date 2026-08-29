import {api, stream} from './client'
import type { AdminCreateFields, Chunk, ChunkingConfig, Doc, DocUpdate, Prompt, PromptKind, PlaygroundAnswer, PlaygroungQuery, RetrievalConfig, RuleSet, UploadFields, UserDetails, ConfigDraft, SourceCounts } from '../models/Type';

export const auth = {
    login: (username:string, password:string) => api.post<UserDetails>('/auth/login', {username, password}),
    logout: () => api.post<void>('/auth/logout'),
    me: () => api.get<UserDetails>('/auth/me')
}

export const admins = {
    list: () => api.get<UserDetails[]>('/admins/'),
    // Posted without the trailing slash: the API registers both, but a 307 on a
    // POST drops the body on some clients, so match the shape docs.upload uses.
    create: ({username, email, password, role}: AdminCreateFields) =>
        api.post<UserDetails>('/admins', {username, email, password, role}),
    remove: (username:string) => api.del<void>(`/admins/${encodeURIComponent(username)}`),
}

export const docs = {
    list: (indexName?: string) => api.get<Doc[]>(`/documents/${indexName ? `?index_name=${encodeURIComponent(indexName)}`: ""}`),
    get: (id:string) => api.get<Doc>(`/documents/${id}`),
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
    update: (id:string, patch:DocUpdate) => api.patch<Doc>(`/documents/${id}`, patch),
    setSelected: (id:string, selected: boolean) => api.patch<Doc>(`/documents/${id}/selected`, {selected}),
    reindex: (id:string) => api.post<Doc>(`/documents/${id}/reindex`),
    remove: (id:string) => api.del<void>(`/documents/${id}`),
    chunks: (id:string) => api.get<Chunk[]>(`/documents/${id}/chunks`)
}

export const prompts = {
    list: () => api.get<Prompt[]>('/prompts'),
    get: (type: PromptKind) => api.get<Prompt>(`/prompts/${type}`),
    save: (type:PromptKind, context:string) => api.put<Prompt>('/prompts', {type, context})
}

export const configuration = {
    get: () => api.get<ChunkingConfig>('/config'),
    save: (draft: ConfigDraft, reindex: boolean) => api.put<ChunkingConfig>(`/config?reindex=${reindex}`, draft)
}

export const retrieval = {
    get: () => api.get<RetrievalConfig>('/config/retrieval'),
    presets: () => api.get<Record<string,RuleSet>>('/config/retrieval/presets'),
    save: (rules:RuleSet, preset = 'custom') => api.put<RetrievalConfig>('/config/retrieval', {rules, preset})
}

export const playground = {
    ask: (payload: PlaygroungQuery) => api.post<PlaygroundAnswer>('/playground/query', payload),
    sources: () => api.get<SourceCounts>('/playground/sources'),
    askStream: (payload: PlaygroungQuery, signal?: AbortSignal) => stream('/playground/query/stream', payload, signal)
}