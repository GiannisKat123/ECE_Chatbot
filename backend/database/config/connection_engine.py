"""
Database engine and ORM base.

Builds the single SQLAlchemy ``Engine`` the application uses, plus the shared
``MetaData`` and declarative base that every ORM entity inherits from.

Pool sizing note: the pool settings below apply PER PROCESS. With N worker
processes Postgres can see up to N x (pool_size + max_overflow) connections,
so keep that below the server's ``max_connections``.
"""
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import declarative_base
from sqlalchemy.schema import MetaData
from    database.config.config import settings

"""
Constructs the SQLAlchemy connection URL using values from Settings. 
This ensures credentials and connection details are loaded securely from environment variables or a `.env` file.
"""
connection_url = URL.create(
    drivername=settings.DB_DRIVER_NAME,
    username = settings.DB_USERNAME,
    password = settings.DB_PASSWORD,
    host = settings.DB_HOST,
    port=int(settings.DB_PORT),
    database=settings.DB_DATABASE_NAME,
)

"""
Engine object: Core interface to the database.
Responsible for managing connections, executing SQL, and pooling.
"""
connection_engine = create_engine(
    connection_url,
    pool_pre_ping=True,      # test a connection before use; drops dead ones
    # FIX: were hard-coded 50 / 100 per process; now configurable so the
    # total across workers can be kept under Postgres max_connections.
    pool_size = settings.DB_POOL_SIZE,          # connections kept open
    max_overflow = settings.DB_MAX_OVERFLOW,    # extra connections allowed under load
    pool_recycle=1800,       # replace connections older than 30 minutes
    pool_timeout = 30,       # seconds to wait for a free connection
    # Keep bound values out of error messages. Without this, a failed query
    # logs "[parameters: ...]", which for the session lookups is the user's
    # JWT, and elsewhere can be emails or password hashes.
    hide_parameters = True,
)

""" Metadata object: Stores schema-level information about tables, constraints, indexes, etc. Shared across all models. """
metadata = MetaData()

"""
Declarative Base: Root class for ORM models. All model classes should inherit from this to gain ORM features and automatic schema generation. """
declarativeBase = declarative_base(metadata = metadata)
