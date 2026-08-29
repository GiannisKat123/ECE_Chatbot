from typing import Literal

from pydantic import Field, model_validator
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
import json

class Settings(BaseSettings):

    model_config = SettingsConfigDict(
        env_file = '.env',
        env_file_encoding = 'utf-8',
        extra = 'ignore'
    )
    
    ### Database
    
    DB_USERNAME: str = Field(..., description = "Database username credential")
    DB_PASSWORD: str = Field(..., description = 'Database password credential')
    DB_HOST: str = Field(..., description = 'Hostname or IP address of the database server')
    DB_DATABASE_NAME: str = Field(..., description = "Name of the application's database")
    DB_DRIVER_NAME: str = Field(..., description='Database driver (e.g. `postgresql`, `mysql`, `sqlite`)')
    DB_PORT: int = Field(..., description='Database port')
    
    VECTOR_TABLE: str = Field(..., description='...')
    
    ### AUTH
    ROUND_ENCRYPTION: int = Field(..., description = 'Rounds for encryption')
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(..., description = 'Time for cookie to expire')
    ALGORITHM:str = Field(..., description='Algorith which is used for the token')
    COOKIE_SECURE: bool = Field(..., description='Type of security for cookie') ## True in prod
    COOKIE_SAMESITE: Literal['lax', 'strict', 'none'] = Field(
        ..., description='SameSite policy for the auth cookie'
    )
    SECRET_KEY: str = Field(..., description='Cookie secret key')
    
    ### Storage
    UPLOAD_DIR: Path = Field(..., description='Path in which uploaded files will be stored')
    MAX_UPLOADED_BYTES: int = Field(..., description='Maximum file size')
    
    ### Models
    OPENAI_KEY: str = Field(..., description = "OpenAI Key")
    LLM_MODEL: str = Field(..., description='Type of OpenAI model to use')
    LLM_PROVIDER: str = Field(..., description='LLM Provider')
    OLLAMA_BASE_URL: str = Field(..., description='Type of OpenAI model to use')
    OLLAMA_TIMEOUT: str = Field(..., description='LLM Provider')
    
    # Huggingface
    EMBED_PROVIDER: str = Field(..., description='Provided for embedding models')
    EMBED_MODEL: str = Field(..., description='Embedding model')
    EMBED_DIM: int = Field(..., description='Embedding dimension of the model')
    RERANK_MODEL: str = Field(..., description='Reranker to use in the pipeline')
    HF_TOKEN: str = Field(..., description='HuggingFace token to use for access embedding and reranking models')
        
    ### Retrieval pipeline
    #
    # RETRIEVAL_MODE selects the shape of the pipeline. Each step up adds
    # latency and cost, so they are opt-in rather than on by default:
    #
    #   vector       dense only. One embedding call, no BM25. Cheapest.
    #   hybrid       dense + BM25 + per-kind pools, fused by RRF. The
    #                default: exact identifiers (course codes, room labels)
    #                are what dense retrieval is worst at.
    #   multi_query  hybrid, run once per generated paraphrase and fused.
    #                Costs one LLM call plus N times the retrieval work.
    #   graph        multi_query plus conditional expansion and a second
    #                attempt with relaxed filters when results are thin.
    #                Requires langgraph.
    RETRIEVAL_MODE: Literal['vector', 'hybrid', 'multi_query', 'graph'] = Field(
        default='multi_query',
        description="Retrieval pipeline shape",
    )

    RERANK_ENABLED: bool = Field(
        default=True,
        description="Run the cross-encoder over the pool before answering",
    )

    QUERY_VARIANTS: int = Field(
        default=2,
        description="Paraphrases generated per question in multi_query/graph mode",
    )

    # Candidate counts, one canonical name each.
    #
    # These used to exist twice: POOL_SIZE/TOP_K read from the environment,
    # and top_k_vector/top_k_bm25/top_k_final hardcoded in this class and read
    # directly by HybridRetriever. Two sets described one pipeline, and only
    # one of them responded to configuration.
    TOP_K_VECTOR: int = Field(default=12, description='Dense candidates per query')
    TOP_K_BM25: int = Field(default=12, description='Lexical candidates per query')
    POOL_SIZE: int = Field(default=20, description='Nodes entering the reranker')
    PER_SOURCE_K: int = Field(default=20, description='Cap per source inside the pool')
    TOP_K: int = Field(default=10, description='Passages handed to the LLM')
    
    DEPARTMENT_URL: str = Field(..., description='URL of the Department')
    
    PUBLIC_MAX_CONCURRENT: int = Field(..., description='URL of the Department')
    PUBLIC_RATE_WINDOW_SECONDS: int = Field(..., description='URL of the Department')
    PUBLIC_RATE_LIMIT: int = Field(..., description='URL of the Department')
    PUBLIC_TOP_K: int = Field(..., description='URL of the Department')
                
    CORS_ORIGIN: str = Field(..., description='Allowed origins, JSON list or comma-separated')

    # Referenced by warmup.start() via getattr; declared so it is configurable
    # rather than silently defaulting.
    WARMUP_BLOCKING: bool = Field(
        default=False,
        description='Hold the port until models are loaded, instead of warming in a thread',
    )

    # utils.create_access_token(option='verification') reads this. It did not
    # exist, so that branch was an AttributeError waiting for its first caller.
    VERIFICATION_TOKEN_EXPIRE_MINUTES: int = Field(
        default=60,
        description='Lifetime of a verification token',
    )
    
    INDEX_DIR: Path = Field(
        default=Path('./vector_indexes'),
        description='Directory holding the persisted corpus vector index',
    )

    # Greek is the whole ballgame here. An English-only embedding model will
    # happily return "ΨΗΦΙΑΚΗ ΤΕΧΝΟΛΟΓΙΑ ΗΧΟΥ" for a question about power
    # systems, because it is mostly matching character n-grams it has never
    # seen. Both options below are genuinely multilingual and handle Greek:
    #   * intfloat/multilingual-e5-large  (local, free, needs the
    #     "query: " / "passage: " prefixes to hit its published quality)
    #   * text-embedding-3-large          (hosted, no prefixes, costs money)

    # Fallback chunk sizes, used only when no ChunkingConfig row exists.
    # The stored row is authoritative -- the admin sets it through the UI.
    CHUNK_SIZE: int = Field(default=900, description='Fallback chunk size')
    CHUNK_OVERLAP: int = Field(default=150, description='Fallback chunk overlap')
    
    ROUTE_BY_DESCRIPTION: bool = Field(
        default=True,
        description="Run the cross-encoder over the pool before answering",
    )
    
    DOC_BACKEND: str = Field(
        default='docling',
        description='Directory holding the persisted corpus vector index',
    )
    DOC_CACHE_DIR: str = Field(
        default='./doc_conversions',
        description='Directory holding the persisted corpus vector index',
    )

    # Records of these kinds are one node each, no matter how long.
    atomic_kinds: tuple[str, ...] = (
        "exam", "curriculum_row", "staff",
        # generic-parser equivalents: a table row is already the smallest
        # unit that answers anything, whoever parsed it.
        "table_row", "table_summary", "data_record",
    )
 
    # Metadata keys hidden from the LLM prompt but still available for
    # filtering. Keeps the context window for actual content.
    excluded_llm_metadata: tuple[str, ...] = (
        "course_norm", "courses_norm", "lastname_norm", "page_end",
        "start_hour", "end_hour", "conflicting_source", "tier", "parser",
        "row_index", "n_rows",
    )
 
    academic_calendar_note: str = (
        "Οι ημερομηνίες εξετάσεων ισχύουν μόνο για την εξεταστική περίοδο που "
        "αναφέρεται στο ίδιο απόσπασμα."
    )
 
    extra: dict = Field(default_factory=dict)
    
    @model_validator(mode='after')
    def _resolve_paths(self) -> 'Settings':
        """
        Anchor relative paths to the project root and create them.

        A relative default resolves against the current working directory, so
        `python main.py`, `uvicorn main:app` from a parent directory, and a
        container entrypoint each pointed somewhere different -- and the first
        upload failed on a missing directory rather than at startup.
        """
        root = Path(__file__).resolve().parents[2]
        for name in ('UPLOAD_DIR', 'INDEX_DIR'):
            path = getattr(self, name)
            if not path.is_absolute():
                path = (root / path).resolve()
                object.__setattr__(self, name, path)
            path.mkdir(parents=True, exist_ok=True)
        return self

    @model_validator(mode='after')
    def _check_retrieval(self) -> 'Settings':
        """Fail at startup rather than at the first query."""
        if self.TOP_K > self.POOL_SIZE:
            raise ValueError(
                f"TOP_K ({self.TOP_K}) cannot exceed POOL_SIZE "
                f"({self.POOL_SIZE}): the reranker cannot return more "
                "passages than it was given."
            )
        if self.RETRIEVAL_MODE in ('multi_query', 'graph') and self.QUERY_VARIANTS < 1:
            raise ValueError(
                f"RETRIEVAL_MODE={self.RETRIEVAL_MODE!r} needs QUERY_VARIANTS >= 1"
            )
        return self

    @property
    def cors_origins(self) -> list[str]:
        text = self.CORS_ORIGIN.strip()
        if not text: return []
        if text.startswith("["):
            return [str(origin) for origin in json.loads(text)]
        return [part.strip() for part in text.split(',') if part.strip()]
    
    
settings = Settings()
"""Defines a Settings object that contains the contents of the .env file"""