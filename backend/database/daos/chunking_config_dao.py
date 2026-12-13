"""
Data access for the chunking configuration.

``ChunkingConfig`` is a single-row table holding how documents are split into
chunks: ``max_num`` / ``min_num`` (chunk size bounds), ``overlap`` and
``strategy`` ('char' or 'token'). The row is created with ``_DEFAULTS`` the
first time it is read, so a fresh database always has one.

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py). Errors are logged with their traceback and
re-raised.
"""
from sqlalchemy import select
from sqlalchemy.orm import Session
from database.entities.chunking_config import ChunkingConfig
import logging

log = logging.getLogger(__name__)

# Defaults for the seeded row. These match the frontend's BLANK draft in
# config_utilities.ts, so a fresh install shows the same numbers on both sides.
_DEFAULTS = dict(max_num=512, min_num=32, overlap=64, strategy='token')


class ChunkingConfigDao:
    """Reads and writes the single ``ChunkingConfig`` row."""
    def create(self, session: Session, config: ChunkingConfig) -> ChunkingConfig:
        """Insert a config row explicitly (normally fetchConfig seeds it)."""
        try:
            session.add(config)
            session.flush()
            return config
        except Exception as e:
            log.exception("Error in ChunkingConfigDao.create: %s", e)
            raise

    def fetchConfig(self, session: Session) -> ChunkingConfig:
        """
        The current chunking config, creating it with defaults if missing.

        If more than one row ever exists, the oldest one (by ``created_on``) is
        the one used.
        """
        # FIX (critical): this ended in `.all()`, returning a LIST.
        #
        # funcs.build_chunks then reads config.strategy / config.max_num
        # straight off it -> AttributeError on every single ingest, and
        # GET /config failed response_model validation.
        #
        # FIX: it also had no seeding path. RetrievalConfigDao.fetchConfig
        # creates its row on first read; this one did not, so a fresh database
        # had no chunking config at all and there was no way to create one
        # through the API -- the PUT route calls updateConfig, which needs an
        # existing row.
        try:
            config = session.execute(
                select(ChunkingConfig).order_by(ChunkingConfig.created_on).limit(1)
            ).scalar_one_or_none()
            if config is None:
                config = ChunkingConfig(**_DEFAULTS)
                session.add(config)
                session.flush()
            return config
        except Exception as e:
            log.exception("Error in ChunkingConfigDao.fetchConfig: %s", e)
            raise

    def updateConfig(
        self,
        session: Session,
        *,
        max_num: int | None = None,
        min_num: int | None = None,
        overlap: int | None = None,
        strategy: str | None = None,
    ) -> ChunkingConfig:
        """
        Change some or all chunking settings.

        Fields passed as None are left as they are. Validation of the values is
        done by the API model (``ConfigUpdate.validated``), not here.

        Returns:
            The updated config row.
        """
        # FIX: the old signature was (session, id, *, max_num, ...) -- keyword
        # only after the id. My previous pass at funcs.update_chunking_config
        # called it positionally, which would have been a TypeError; that is
        # corrected in funcs.py alongside this.
        #
        # The `id` parameter is dropped: this is a single-row table (the PUT
        # route has no id to pass and neither does the frontend), so resolving
        # the row here removes a fetch-then-pass dance from the caller.
        #
        # FIX: the old version returned False -- not None, not an exception --
        # when the row was missing, so the route would have serialised `False`
        # as a Config. fetchConfig now guarantees a row.
        try:
            config = self.fetchConfig(session)

            for field, value in (
                ("max_num", max_num),
                ("min_num", min_num),
                ("overlap", overlap),
                ("strategy", strategy),
            ):
                if value is not None:
                    setattr(config, field, value)

            session.flush()
            return config
        except Exception as e:
            log.exception("Error in ChunkingConfigDao.updateConfig: %s", e)
            raise