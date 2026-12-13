"""
Application settings.

Every tunable value of the backend lives on the ``Settings`` class below. Values
are read, in order of precedence, from:

1. process environment variables, then
2. a ``.env`` file in the current working directory (UTF-8).

Unknown variables are ignored (``extra='ignore'``). Fields declared with
``Field(...)`` have no default and are REQUIRED: if one is missing, importing
this module raises a ``ValidationError`` and the app does not start.

A single instance, ``settings``, is created at import time and shared by the
whole application::

    from database.config.config import settings
    settings.TOP_K
"""
from typing import Literal

from pydantic import Field, model_validator
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict
import json

class Settings(BaseSettings):
    """
    Typed configuration for the API, the database, the LLM/embedding models and
    the retrieval pipeline.

    Sections:
        * Database            -- connection parameters and the vector table.
        * AUTH                -- password hashing, JWT and cookie settings.
        * Storage             -- upload directory and size limit.
        * Models              -- LLM provider (OpenAI / Ollama / vLLM),
                                 reranker and embedding model.
        * Retrieval pipeline  -- pipeline mode and candidate counts.
        * Public chat         -- rate limiting and concurrency for /chat.
        * Indexing            -- fallback chunk sizes, document backend.
        * Source refresh      -- schedule and safety limits of the daily
                                 website/staff scrape.

    Three validators run after loading: ``_resolve_paths`` makes directories
    absolute and creates them, ``_check_source_refresh`` rejects a malformed
    refresh time or time zone, and ``_check_retrieval`` rejects inconsistent
    retrieval numbers, so errors show at startup, not at the first query.
    """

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
    
    # FIX: was required with description '...'. Nothing reads it: the corpus
    # index is persisted to INDEX_DIR by funcs/rag/store.py, not to Postgres.
    # Optional now, so a fresh .env does not need a value that does nothing.
    VECTOR_TABLE: str = Field('', description='Reserved for a Postgres (pgvector) vector table; currently unused')
    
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
    # FIX: OPENAI_KEY, OLLAMA_BASE_URL and OLLAMA_TIMEOUT were declared here a
    # first time with wrong descriptions. The later declarations below always
    # won, so removing these changes nothing at runtime.
    
        # ---- provider selection -------------------------------------------------
    LLM_PROVIDER: str = Field("openai", description="openai | ollama | vllm")
    LLM_MODEL: str = Field(..., description="Model name. For vLLM this must "
                                            "match --served-model-name")

    # ---- OpenAI -------------------------------------------------------------
    # Optional: a self-hosted deployment has no OpenAI key and must still boot.
    OPENAI_KEY: str = Field("", description="OpenAI key. Only needed when "
                                            "LLM_PROVIDER=openai")

    # ---- Ollama -------------------------------------------------------------
    OLLAMA_BASE_URL: str = Field("http://localhost:11434",
                                 description="Ollama server")
    OLLAMA_TIMEOUT: float = Field(300.0, description="Seconds. The library "
                                                     "default of 30 is too low")
    OLLAMA_CONTEXT_WINDOW: int = Field(16384, description="num_ctx. Too small "
                                       "and Ollama silently drops the oldest "
                                       "tokens of the prompt")
    OLLAMA_KEEP_ALIVE: str = Field("30m", description="How long to keep the "
                                                      "model resident")
    OLLAMA_THINKING: bool = Field(False, description="Reasoning blocks. Off "
                                                     "for RAG answers")

    # ---- vLLM ---------------------------------------------------------------
    VLLM_BASE_URL: str = Field("http://127.0.0.1:8010/v1",
                               description="vLLM OpenAI-compatible base. "
                                           "Normalised to end in /v1")
    VLLM_API_KEY: str = Field("", description="Bearer token, if the server was "
                                              "started with one")
    VLLM_CONTEXT_WINDOW: int = Field(65536, description="Must match the "
                                     "server's --max-model-len. The client "
                                     "trims context to this before sending")
    VLLM_MAX_TOKENS: int = Field(2048, description="Max tokens per answer")
    VLLM_TIMEOUT: float = Field(300.0, description="Seconds")
    VLLM_MAX_RETRIES: int = Field(2, description="Retries on a failed request")
    VLLM_THINKING: bool = Field(False, description="enable_thinking in the "
                                                   "chat template")

    # ---- reranker -----------------------------------------------------------
    RERANK_MODEL: str = Field("BAAI/bge-reranker-v2-m3",
                              description="A Qwen3-Reranker name routes to the "
                                          "instructed wrapper instead")
    
    # Huggingface
    EMBED_PROVIDER: str = Field(..., description='Provided for embedding models')
    EMBED_MODEL: str = Field(..., description='Embedding model')
    EMBED_DIM: int = Field(..., description='Embedding dimension of the model')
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
    
    ### Public chat (/chat endpoints)
    #
    # The descriptions on the PUBLIC_* fields below are copy-pasted and wrong.
    # What each one actually does (see api/fast_api.py):
    #   PUBLIC_MAX_CONCURRENT       answers generated at the same time, per
    #                               process; extra requests get 503.
    #   PUBLIC_RATE_WINDOW_SECONDS  length of the sliding rate-limit window.
    #   PUBLIC_RATE_LIMIT           requests allowed per client IP per window;
    #                               extra requests get 429.
    #   PUBLIC_TOP_K                passages handed to the LLM for a public
    #                               answer (the playground uses its own top_n).
    DEPARTMENT_URL: str = Field(..., description='URL of the Department website, linked from the refusal message')

    # FIX: these four all said 'URL of the Department'.
    PUBLIC_MAX_CONCURRENT: int = Field(..., description='Public answers generated at the same time, per process; extra requests get 503')
    PUBLIC_RATE_WINDOW_SECONDS: int = Field(..., description='Length of the sliding rate-limit window, in seconds')
    PUBLIC_RATE_LIMIT: int = Field(..., description='Requests allowed per client IP per window; extra requests get 429')
    PUBLIC_TOP_K: int = Field(..., description='Passages handed to the LLM for a public answer')
                
    # Parsed by the `cors_origins` property below; main.py passes that list to
    # CORSMiddleware.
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
    
    # FIX: the three descriptions below were copy-pasted from other fields.
    ROUTE_BY_DESCRIPTION: bool = Field(
        default=True,
        description="Narrow retrieval per question to the documents whose "
                    "uploaded description fits it (funcs/doc_router.py)",
    )

    DOC_BACKEND: str = Field(
        default='docling',
        description='Document conversion backend, e.g. docling',
    )
    DOC_CACHE_DIR: str = Field(
        default='./doc_conversions',
        description='Directory where converted documents are cached',
    )

    # Connection pool, per process. With N workers Postgres can see up to
    # N x (DB_POOL_SIZE + DB_MAX_OVERFLOW) connections; keep that under
    # max_connections. Defaults are the values that were hard-coded before.
    DB_POOL_SIZE: int = Field(default=50, description='Connections kept open per process')
    DB_MAX_OVERFLOW: int = Field(default=100, description='Extra connections allowed under load, per process')

    ### Daily source refresh (funcs/source_refresh.py)
    #
    # Scrapes the department website and staff pages once a day and upserts
    # them into their documents and the vector index. Runs inside the web
    # process because that process owns the in-memory index; see the module
    # docstring for why a cron container would not work.
    SOURCE_REFRESH_ENABLED: bool = Field(
        default=True,
        description='Run the daily website/staff refresh inside the API process',
    )
    SOURCE_REFRESH_TIME: str = Field(
        default='03:00',
        description='Wall-clock time of the daily refresh, HH:MM (24h)',
    )
    SOURCE_REFRESH_TIMEZONE: str = Field(
        default='Europe/Athens',
        description='IANA time zone SOURCE_REFRESH_TIME is in',
    )
    SOURCE_REFRESH_ON_START: bool = Field(
        default=False,
        description='Also run one refresh right after startup (after warm-up)',
    )
    SOURCE_REFRESH_MIN_RATIO: float = Field(
        default=0.5, gt=0, le=1,
        description='Refuse an update that would leave fewer than this share '
                    'of the previous record count (a broken scrape)',
    )
    SOURCE_REFRESH_INDEX_NAME: str = Field(
        default='default',
        description='index_name given to a source document the refresh creates',
    )
    SOURCE_REFRESH_STAFF_DOCUMENT: str = Field(
        default='staff_new.json',
        description='Name(s) of the existing staff document, comma-separated; '
                    'the first is used when creating it',
    )
    SOURCE_REFRESH_PAGES_DOCUMENT: str = Field(
        default='navigation_page_info.json,navigation_page_info_clean.json',
        description='Name(s) of the existing website-pages document, comma-separated; '
                    'the first is used when creating it',
    )
    SCRAPE_DIR: Path = Field(
        default=Path('./scrape_data'),
        description='Where the refresh keeps its CA bundle and a copy of the '
                    'latest merged files (for inspection only)',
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
 
    # Free-form bag for experimental settings that do not deserve a field yet.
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
        for name in ('UPLOAD_DIR', 'INDEX_DIR', 'SCRAPE_DIR'):
            path = getattr(self, name)
            if not path.is_absolute():
                path = (root / path).resolve()
                object.__setattr__(self, name, path)
            path.mkdir(parents=True, exist_ok=True)
        return self

    @model_validator(mode='after')
    def _check_source_refresh(self) -> 'Settings':
        """Reject a bad refresh time or time zone at startup, not at 03:00."""
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            hours, minutes = self.SOURCE_REFRESH_TIME.strip().split(':')
            if not (0 <= int(hours) <= 23 and 0 <= int(minutes) <= 59):
                raise ValueError
        except ValueError:
            raise ValueError(
                f"SOURCE_REFRESH_TIME must be HH:MM, got {self.SOURCE_REFRESH_TIME!r}"
            ) from None
        try:
            ZoneInfo(self.SOURCE_REFRESH_TIMEZONE)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError(
                f"SOURCE_REFRESH_TIMEZONE {self.SOURCE_REFRESH_TIMEZONE!r} is not a "
                "known IANA time zone (is the tzdata package installed?)"
            ) from None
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
        """
        CORS_ORIGIN parsed into a list of origins.

        Accepts either a JSON list (``["https://a.edu", "https://b.edu"]``) or
        a comma-separated string (``https://a.edu, https://b.edu``). An empty
        value yields ``[]``, i.e. no cross-origin access.
        """
        text = self.CORS_ORIGIN.strip()
        if not text: return []
        if text.startswith("["):
            return [str(origin) for origin in json.loads(text)]
        return [part.strip() for part in text.split(',') if part.strip()]
    
    
settings = Settings()
"""Defines a Settings object that contains the contents of the .env file"""