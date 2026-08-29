from datetime import datetime, timezone
from sqlalchemy import select
from sqlalchemy.orm import Session
from ..entities.retrieval_config import RetrievalConfig

class RetrievalConfigDao:
    def fetchConfig(self, session: Session) -> RetrievalConfig:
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
        config = self.fetchConfig(session)
        config.rules = rules
        config.preset = preset
        # FIX: JSONB columns are mutable-unaware by default. Reassigning the
        # whole dict (as here) is fine, but if anything ever mutates
        # config.rules in place the change will not be detected and the save
        # will silently no-op. Worth knowing.
        session.flush()
        return config