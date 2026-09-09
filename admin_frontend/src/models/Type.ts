// `| string` is kept: the role arrives from a JWT claim, so a token issued
// before a role was renamed still has to parse rather than crash the app.
// Narrow comparisons use ROLES below.
export type Role = 'admin' | 'editor' | string;
export type DocStatus = 'pending' | 'processing' | 'ready' | 'failed';
export type PromptKind = 'system' | 'condense' | 'refusal' | 'router_system' | 'router_user';
export type ChunkStrategy = 'char' | 'token';
export type SourceCounts = Record<string, number>;
export type RuleLanguage = 'auto' | 'greek' | 'generic'
export type Normalise = 'none' | 'upper' | 'lower' | 'greek_upper'
export type CastKind = 'int' | 'str'

export interface UserDetails{
  username:string
  role: Role
  email:string
}

export interface AdminCreateFields{
  username:string
  email:string
  password:string
  role: 'admin' | 'editor'
}

export interface Doc{
  id: string
  name: string
  index_name: string
  type:string
  link:string | null
  description:string | null
  selected: boolean
  status: DocStatus
  error_message:string |null
  n_chunks: number
  size_bytes: number | null
  created_on: string
  updated_on: string
}

export interface DocUpdate{
  name?:string
  index_name?:string
  link?:string | null
  description?:string | null
  selected?:boolean
}

export interface Chunk{
  id: string
  chunk_id:string
  node_id:string
  text:string
  chunk_metadata: Record<string, unknown>
  created_on: string
}

export interface Prompt{
  id: string
  type: PromptKind
  context:string
  created_on:string
  updated_on:string
}

export interface ChunkingConfig{
  id:string
  max_num: number
  min_num:number
  overlap: number
  strategy: ChunkStrategy
  updated_on:string
}

export type ConfigDraft = Omit<ChunkingConfig, 'id' | 'updated_on'>

export interface ChatMessage{
  role: 'user' | 'assistant'
  text:string
}

export interface Source{
  node_id:string
  score:number | null
  source:string | null
  document_id:string | null
  document_name:string | null
  section:string | null
  pages:string | null
  url:string | null
  course_code:string | null
  text:string
}

export interface PlaygroundAnswer{
  answer:string
  normalized_question: string | null
  sources: Source[]
}

export interface PlaygroungQuery{
  question:string
  history: ChatMessage[]
  where?: Record<string, string | number | boolean> | null
  top_n?: number | null
}

export interface IdentifierBoost{
  name:string
  pattern:string
  metadata_key:string
  normalise?:Normalise
  weight?:number
}

export interface FacetBoost{
  name:string
  pattern:string
  metadata_key:string
  weight?:number
  cast?:CastKind
}

export interface SiblingGroup{
  group_by: string
  when?: Record<string, string | number | boolean>
  max_siblings?: number
}

export interface RuleSet{
  language?: RuleLanguage
  identifier_boosts?: IdentifierBoost[]
  facet_boosts?: FacetBoost[]
  sibling_groups?: SiblingGroup[]
  source_labels?: Record<string, string>
}

export interface RetrievalConfig{
  id:string
  preset:string
  rules:RuleSet
  updated_on:string
}

export interface UploadFields{
  file:File
  name?:string
  index_name?:string
  link?:string
  description?:string
  selected?:boolean
}

export interface StreamSources{
  sources: Source[],
  normalized_question: string | null
}

export interface StreamToken{
  text:string
}

export interface StreamError{
  detail:string
}