"""
Data access for the retrieval rules configuration.

``RetrievalConfig`` is a single-row table holding the admin-editable retrieval
``rules`` (JSONB; identifier pins, facet nudges, sibling completion) and the
name of the ``preset`` they came from. The row is created on first read.

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py).
"""
from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..entities.retrieval_config import RetrievalConfig

class RetrievalConfigDao:
    """Reads and writes the single ``RetrievalConfig`` row."""
    def fetchConfig(self, session: Session) -> RetrievalConfig:
        """
        The current retrieval config, created empty if missing.

        If more than one row ever exists, the oldest one is used.
        """
        config = session.execute(
            select(RetrievalConfig).order_by(RetrievalConfig.created_on).limit(1)
        ).scalar_one_or_none()
        if config is None:
            # FIX: RetrievalConfig() left created_on as None. The column default
            # does fill it at flush (checked), but this table is selected with
            # `order_by(created_on).limit(1)`, so passing it explicitly keeps
            # the ordering deterministic if a second row ever appears.
            config = RetrievalConfig(created_on=datetime.now(timezone.utc))
            session.add(config)
            session.flush()
        return config
    
    def updateConfig(self, session:Session, rules:dict, preset:str='custom') -> RetrievalConfig:
        """
        Replace the retrieval rules.

        Args:
            rules:  The full rules dict (already validated by the API).
            preset: Name of the preset these rules started from; 'custom' when
                    they were edited by hand.

        Returns:
            The updated config row.
        """
        config = self.fetchConfig(session)
        config.rules = rules
        config.preset = preset
        # FIX: JSONB columns are mutable-unaware by default. Reassigning the
        # whole dict (as here) is fine, but if anything ever mutates
        # config.rules in place the change will not be detected and the save
        # will silently no-op. Worth knowing.
        session.flush()
        return config