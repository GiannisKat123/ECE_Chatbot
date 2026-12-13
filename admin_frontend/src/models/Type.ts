/**
 * @file Type.ts
 * @description Shared TypeScript models of the admin frontend.
 *
 * These types mirror the JSON shapes of the FastAPI backend (the Pydantic response and
 * request models). Field names are kept in the backend's snake_case on purpose, so a
 * response can be used as-is without a mapping layer. When a backend model changes,
 * this file is the one place to update.
 */

// ---------------------------------------------------------------------------
// Enumerations / aliases
// ---------------------------------------------------------------------------

// `| string` is kept: the role arrives from a JWT claim, so a token issued
// before a role was renamed still has to parse rather than crash the app.
// Narrow comparisons use ROLES below.
/** Role of a signed-in administrator. `admin` can manage other admins; `editor` cannot. */
export type Role = 'admin' | 'editor' | string;
/** Ingestion lifecycle of an uploaded document: queued, being chunked/indexed, done, or errored. */
export type DocStatus = 'pending' | 'processing' | 'ready' | 'failed';
/**
 * Which prompt template a {@link Prompt} row holds:
 * - `system`        main answering prompt of the RAG chatbot.
 * - `condense`      rewrites a follow-up question into a standalone one using the chat history.
 * - `refusal`       text returned when the question is out of scope / no context was found.
 * - `router_system` / `router_user`  system and user templates of the query router (multi-query RAG).
 * - `guard`         relevance check run before retrieval; decides whether the question is on topic.
 * - `off_topic`     text returned when the guard rejects a question.
 */
// FIX: `guard` and `off_topic` were missing. The backend accepts and uses both
// (REQUIRED_PLACEHOLDERS in funcs/funcs.py), but they could not be edited here.
export type PromptKind = 'system' | 'condense' | 'refusal' | 'guard' | 'off_topic' | 'router_system' | 'router_user';
/** Unit the chunker measures sizes in: characters or model tokens. */
export type ChunkStrategy = 'char' | 'token';
/** Count of indexed chunks per source / index name, e.g. `{ syllabus: 120 }`. */
export type SourceCounts = Record<string, number>;
/** Language mode of the retrieval rule engine: auto-detect, Greek-specific rules, or generic rules. */
export type RuleLanguage = 'auto' | 'greek' | 'generic'
/** How a matched identifier is normalised before comparing it with metadata (`greek_upper` also strips accents). */
export type Normalise = 'none' | 'upper' | 'lower' | 'greek_upper'
/** Type a facet value captured by a regex is cast to before it is compared with metadata. */
export type CastKind = 'int' | 'str'

// ---------------------------------------------------------------------------
// Users / authentication
// ---------------------------------------------------------------------------

/** The signed-in user, as returned by `GET /auth/me` and `POST /auth/login`. */
export interface UserDetails{
  username:string
  role: Role
  email:string
}

/** Body of the "create administrator" request (admins page). */
export interface AdminCreateFields{
  username:string
  email:string
  /** Plain-text password; hashed by the backend, never stored client-side. */
  password:string
  role: 'admin' | 'editor'
}

// ---------------------------------------------------------------------------
// Documents and chunks
// ---------------------------------------------------------------------------

/** A source document known to the knowledge base (one row of the documents table). */
export interface Doc{
  id: string
  /** Display name of the document. */
  name: string
  /** Logical index / source group the document's chunks are stored under. */
  index_name: string
  /** File type or extension (e.g. `pdf`, `json`). */
  type:string
  /** Optional public URL of the original, shown to users as a citation link. */
  link:string | null
  description:string | null
  /** Whether the document is active, i.e. its chunks take part in retrieval. */
  selected: boolean
  status: DocStatus
  /** Backend error text when `status === 'failed'`. */
  error_message:string |null
  /** Number of chunks produced for this document. */
  n_chunks: number
  /** Size of the uploaded file in bytes, when known. */
  size_bytes: number | null
  /** ISO-8601 timestamps. */
  created_on: string
  updated_on: string
}

/** Partial update of a {@link Doc}: only the fields that are present are changed. */
export interface DocUpdate{
  name?:string
  index_name?:string
  link?:string | null
  description?:string | null
  selected?:boolean
}

/** One stored chunk of a document, as shown in the chunk viewer. */
export interface Chunk{
  id: string
  /** Stable chunk identifier produced by the chunker. */
  chunk_id:string
  /** Node id of the chunk in the vector store (LlamaIndex node). */
  node_id:string
  text:string
  /** Free-form metadata attached during chunking (section, pages, course code, ...). */
  chunk_metadata: Record<string, unknown>
  created_on: string
}

// ---------------------------------------------------------------------------
// Prompts
// ---------------------------------------------------------------------------

/** A stored prompt template; there is one active row per {@link PromptKind}. */
export interface Prompt{
  id: string
  type: PromptKind
  /** The template text itself. */
  context:string
  created_on:string
  updated_on:string
}

// ---------------------------------------------------------------------------
// Chunking configuration
// ---------------------------------------------------------------------------

/** Chunker settings, as stored by the backend. */
export interface ChunkingConfig{
  id:string
  /** Maximum chunk size (in characters or tokens, see `strategy`). */
  max_num: number
  /** Minimum chunk size; smaller trailing pieces are merged. */
  min_num:number
  /** How much consecutive chunks overlap (same unit as the sizes). */
  overlap: number
  strategy: ChunkStrategy
  updated_on:string
}

/** The editable part of a {@link ChunkingConfig}, used as form state on the chunking page. */
export type ConfigDraft = Omit<ChunkingConfig, 'id' | 'updated_on'>

// ---------------------------------------------------------------------------
// Playground (chat testing)
// ---------------------------------------------------------------------------

/** One turn of a playground conversation. */
export interface ChatMessage{
  role: 'user' | 'assistant'
  text:string
}

/** A retrieved chunk that was used as context for an answer (a citation). */
export interface Source{
  node_id:string
  /** Retrieval / rerank score, if the backend provides one. */
  score:number | null
  /** Source / index name the chunk came from. */
  source:string | null
  document_id:string | null
  document_name:string | null
  section:string | null
  pages:string | null
  url:string | null
  course_code:string | null
  /** The chunk text. */
  text:string
}

/** Non-streaming answer of the playground endpoint. */
export interface PlaygroundAnswer{
  answer:string
  /** The question after the condense step rewrote it (null when unchanged / not run). */
  normalized_question: string | null
  sources: Source[]
}

/** Request body of a playground question. (Sic: "Playgroung" is the existing exported name.) */
export interface PlaygroungQuery{
  question:string
  /** Previous turns, sent so the backend can condense follow-up questions. */
  history: ChatMessage[]
  /** Optional metadata filter applied to retrieval, e.g. `{ course_code: 'ECE_101' }`. */
  where?: Record<string, string | number | boolean> | null
  /** Optional override of how many chunks to retrieve. */
  top_n?: number | null
}

// ---------------------------------------------------------------------------
// Retrieval rules
// ---------------------------------------------------------------------------

/**
 * Identifier rule: a code that names one exact record (e.g. a course code). When the
 * regex `pattern` finds one in the question, it is normalised and the chunks whose
 * `metadata[metadata_key]` equals it are forced into the results.
 */
export interface IdentifierBoost{
  name:string
  pattern:string
  metadata_key:string
  normalise?:Normalise
  /** Strength of the boost (default 1 when added from the UI; not editable there). */
  weight?:number
}

/**
 * Facet rule: a phrase naming a metadata value (e.g. "7ου εξαμήνου" -> semester 7).
 * The first capture group of `pattern` is cast with `cast` and chunks whose
 * `metadata[metadata_key]` equals it are ranked higher. Soft: it reorders, never removes.
 */
export interface FacetBoost{
  name:string
  pattern:string
  metadata_key:string
  /** Score added on a match (default 0.02 when added from the UI; not editable there). */
  weight?:number
  cast?:CastKind
}

/**
 * Pulls in sibling chunks that share the `group_by` metadata value with a retrieved
 * chunk (e.g. other chunks of the same course), optionally only `when` the chunk's
 * metadata matches, and capped at `max_siblings`.
 */
export interface SiblingGroup{
  group_by: string
  when?: Record<string, string | number | boolean>
  max_siblings?: number
}

/** Full rule set of the retrieval rule engine. Every section is optional. */
export interface RuleSet{
  language?: RuleLanguage
  identifier_boosts?: IdentifierBoost[]
  facet_boosts?: FacetBoost[]
  sibling_groups?: SiblingGroup[]
  /**
   * Citation template per source name, e.g. `{document_name}, σελ. {pages}`. Braced
   * placeholders are filled from chunk metadata when the passage is put in the prompt.
   */
  source_labels?: Record<string, string>
}

/** Stored retrieval configuration: a named preset plus its rule set. */
export interface RetrievalConfig{
  id:string
  preset:string
  rules:RuleSet
  updated_on:string
}

// ---------------------------------------------------------------------------
// Uploads
// ---------------------------------------------------------------------------

/** Fields of the document upload form; sent as multipart/form-data. */
export interface UploadFields{
  file:File
  name?:string
  index_name?:string
  link?:string
  description?:string
  selected?:boolean
}

// ---------------------------------------------------------------------------
// Streaming (server-sent events of the playground)
// ---------------------------------------------------------------------------

/** Payload of the `sources` event, sent once before the answer tokens. */
export interface StreamSources{
  sources: Source[],
  normalized_question: string | null
}

/** Payload of a `token` event: the next piece of answer text. */
export interface StreamToken{
  text:string
}

/** Payload of an `error` event: the stream failed server-side. */
export interface StreamError{
  detail:string
}
