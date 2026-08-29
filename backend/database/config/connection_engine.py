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
    pool_pre_ping=True,
    pool_size = 50,
    max_overflow = 100,
    pool_recycle=1800,
    pool_timeout = 30
)

""" Metadata object: Stores schema-level information about tables, constraints, indexes, etc. Shared across all models. """
metadata = MetaData()

"""
Declarative Base: Root class for ORM models. All model classes should inherit from this to gain ORM features and automatic schema generation. """
declarativeBase = declarative_base(metadata = metadata)
