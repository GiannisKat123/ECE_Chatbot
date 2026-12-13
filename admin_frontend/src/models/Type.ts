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
  /** Login name. */
  username:string
  /** Role, which decides the pages and actions available. */
  role: Role
  /** Contact email of the account. */
  email:string
}

/** Body of the "create administrator" request (admins page). */
export interface AdminCreateFields{
  /** Login name of the new account. */
  username:string
  /** Contact email of the new account. */
  email:string
  /** Plain-text password; hashed by the backend, never stored client-side. */
  password:string
  /** Role of the new account. */
  role: 'admin' | 'editor'
}

// ---------------------------------------------------------------------------
// Documents and chunks
// ---------------------------------------------------------------------------

/** A source document known to the knowledge base (one row of the documents table). */
export interface Doc{
  /** Primary key (UUID). */
  id: string
  /** Display name of the document. */
  name: string
  /** Logical index / source group the document's chunks are stored under. */
  index_name: string
  /** File type or extension (e.g. `pdf`, `json`). */
  type:string
  /** Optional public URL of the original, shown to users as a citation link. */
  link:string | null
  /** Description of the contents, used by the document router to pick the document for a question. */
  description:string | null
  /** Whether the document is active, i.e. its chunks take part in retrieval. */
  selected: boolean
  /** Ingestion status; see {@link DocStatus}. */
  status: DocStatus
  /** Backend error text when `status === 'failed'`. */
  error_message:string |null
  /** Number of chunks produced for this document. */
  n_chunks: number
  /** Size of the uploaded file in bytes, when known. */
  size_bytes: number | null
  /** ISO-8601 timestamps. */
  created_on: string
  /** When the document was last changed (ISO-8601). */
  updated_on: string
}

/** Partial update of a {@link Doc}: only the fields that are present are changed. */
export interface DocUpdate{
  /** New display name. */
  name?:string
  /** New index / source group. */
  index_name?:string
  /** New public URL; null clears it. */
  link?:string | null
  /** New description; null clears it. */
  description?:string | null
  /** Whether the document takes part in retrieval. */
  selected?:boolean
}

/** One stored chunk of a document, as shown in the chunk viewer. */
export interface Chunk{
  /** Primary key of the chunk row. */
  id: string
  /** Stable chunk identifier produced by the chunker. */
  chunk_id:string
  /** Node id of the chunk in the vector store (LlamaIndex node). */
  node_id:string
  /** The chunk text. */
  text:string
  /** Free-form metadata attached during chunking (section, pages, course code, ...). */
  chunk_metadata: Record<string, unknown>
  /** When the chunk was stored (ISO-8601). */
  created_on: string
}

// ---------------------------------------------------------------------------
// Prompts
// ---------------------------------------------------------------------------

/** A stored prompt template; there is one active row per {@link PromptKind}. */
export interface Prompt{
  /** Primary key. */
  id: string
  /** Which template this is. */
  type: PromptKind
  /** The template text itself. */
  context:string
  /** When the row was created (ISO-8601). */
  created_on:string
  /** When the template was last saved (ISO-8601). */
  updated_on:string
}

// ---------------------------------------------------------------------------
// Chunking configuration
// ---------------------------------------------------------------------------

/** Chunker settings, as stored by the backend. */
export interface ChunkingConfig{
  /** Primary key. */
  id:string
  /** Maximum chunk size (in characters or tokens, see `strategy`). */
  max_num: number
  /** Minimum chunk size; smaller trailing pieces are merged. */
  min_num:number
  /** How much consecutive chunks overlap (same unit as the sizes). */
  overlap: number
  /** Unit of `max_num`, `min_num` and `overlap`. */
  strategy: ChunkStrategy
  /** When the settings were last saved (ISO-8601). */
  updated_on:string
}

/** The editable part of a {@link ChunkingConfig}, used as form state on the chunking page. */
export type ConfigDraft = Omit<ChunkingConfig, 'id' | 'updated_on'>

// ---------------------------------------------------------------------------
// Playground (chat testing)
// ---------------------------------------------------------------------------

/** One turn of a playground conversation. */
export interface ChatMessage{
  /** Who wrote the message. */
  role: 'user' | 'assistant'
  /** Message text. */
  text:string
}

/** A retrieved chunk that was used as context for an answer (a citation). */
export interface Source{
  /** Node id of the chunk in the vector store. */
  node_id:string
  /** Retrieval / rerank score, if the backend provides one. */
  score:number | null
  /** Source / index name the chunk came from. */
  source:string | null
  /** Id of the document the chunk belongs to. */
  document_id:string | null
  /** Display name of that document. */
  document_name:string | null
  /** Section heading the chunk was taken from. */
  section:string | null
  /** Page range of the chunk in the original, e.g. `12-13`. */
  pages:string | null
  /** Public URL of the original document. */
  url:string | null
  /** Course code, for chunks about a single course. */
  course_code:string | null
  /** The chunk text. */
  text:string
}

/** Non-streaming answer of the playground endpoint. */
export interface PlaygroundAnswer{
  /** The generated answer. */
  answer:string
  /** The question after the condense step rewrote it (null when unchanged / not run). */
  normalized_question: string | null
  /** Passages the answer was built from, in citation order. */
  sources: Source[]
}

/** Request body of a playground question. (Sic: "Playgroung" is the existing exported name.) */
export interface PlaygroungQuery{
  /** The question to answer. */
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
  /** Label of the rule, shown in the editor and in error messages. */
  name:string
  /** Regular expression that finds the identifier in the question. */
  pattern:string
  /** Chunk metadata field the identifier is compared with. */
  metadata_key:string
  /** Normalisation applied before comparing (default `none`). */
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
  /** Label of the rule, shown in the editor and in error messages. */
  name:string
  /** Regular expression whose first capture group is the facet value. */
  pattern:string
  /** Chunk metadata field the value is compared with. */
  metadata_key:string
  /** Score added on a match (default 0.02 when added from the UI; not editable there). */
  weight?:number
  /** Type the captured value is cast to (default `int`). */
  cast?:CastKind
}

/**
 * Pulls in sibling chunks that share the `group_by` metadata value with a retrieved
 * chunk (e.g. other chunks of the same course), optionally only `when` the chunk's
 * metadata matches, and capped at `max_siblings`.
 */
export interface SiblingGroup{
  /** Metadata field whose value the siblings share. */
  group_by: string
  /** Only apply when the retrieved chunk's metadata matches all of these values. */
  when?: Record<string, string | number | boolean>
  /** Upper limit on the siblings added per chunk. */
  max_siblings?: number
}

/** Full rule set of the retrieval rule engine. Every section is optional. */
export interface RuleSet{
  /** Language mode; see {@link RuleLanguage}. */
  language?: RuleLanguage
  /** Exact-identifier rules. */
  identifier_boosts?: IdentifierBoost[]
  /** Soft facet rules. */
  facet_boosts?: FacetBoost[]
  /** Sibling expansion rules. */
  sibling_groups?: SiblingGroup[]
  /**
   * Citation template per source name, e.g. `{document_name}, σελ. {pages}`. Braced
   * placeholders are filled from chunk metadata when the passage is put in the prompt.
   */
  source_labels?: Record<string, string>
}

/** Stored retrieval configuration: a named preset plus its rule set. */
export interface RetrievalConfig{
  /** Primary key. */
  id:string
  /** Name of the preset the rules came from, or `custom`. */
  preset:string
  /** The rule set in use. */
  rules:RuleSet
  /** When the configuration was last saved (ISO-8601). */
  updated_on:string
}

// ---------------------------------------------------------------------------
// Uploads
// ---------------------------------------------------------------------------

/** Fields of the document upload form; sent as multipart/form-data. */
export interface UploadFields{
  /** The file to upload. */
  file:File
  /** Display name; defaults to the file name on the server. */
  name?:string
  /** Index / source group (default `default`). */
  index_name?:string
  /** Public URL of the original. */
  link?:string
  /** Description used by the document router. */
  description?:string
  /** Whether the document takes part in retrieval (default true). */
  selected?:boolean
}

// ---------------------------------------------------------------------------
// Streaming (server-sent events of the playground)
// ---------------------------------------------------------------------------

/** Payload of the `sources` event, sent once before the answer tokens. */
export interface StreamSources{
  /** Passages the answer will be built from. */
  sources: Source[],
  /** The question after the condense step, or null when unchanged. */
  normalized_question: string | null
}

/** Payload of a `token` event: the next piece of answer text. */
export interface StreamToken{
  /** The next piece of answer text. */
  text:string
}

/** Payload of an `error` event: the stream failed server-side. */
export interface StreamError{
  /** Readable error message. */
  detail:string
}
