from sqlalchemy.orm import Session
from ..entities.prompt import Prompt
from uuid import UUID
from datetime import datetime, timezone
import logging

log = logging.getLogger(__name__)


class PromptDao:
    def create(self, session: Session, prompt: Prompt) -> Prompt:
        try:
            session.add(prompt)
            session.flush()
            return prompt
        except Exception as e:
            log.exception("Error in PromptDao.create: %s", e)
            raise

    def updatePrompt(self, session: Session, prompt_id: UUID, type: str, context: str) -> Prompt | None:
        try:
            prompt = session.query(Prompt).filter(Prompt.id == prompt_id).one_or_none()
            # FIX: returned False on a miss while the annotation promised a
            # Prompt. None is what every caller checks for.
            if prompt is None:
                return None
            prompt.type = type
            prompt.context = context
            # FIX: this set created_on, not updated_on -- so editing a prompt
            # rewrote its creation date and left "last updated" frozen. The
            # frontend displays updated_on under "Updated ...".
            prompt.updated_on = datetime.now(timezone.utc)
            session.flush()
            return prompt
        except Exception as e:
            log.exception("Error in PromptDao.updatePrompt: %s", e)
            raise

    def fetchPrompts(self, session: Session) -> list[Prompt]:
        try:
            return session.query(Prompt).all()
        except Exception as e:
            log.exception("Error in PromptDao.fetchPrompts: %s", e)
            raise

    def fetchPrompt(self, session: Session, prompt_type: str) -> Prompt | None:
        try:
            return session.query(Prompt).filter(Prompt.type == prompt_type).one_or_none()
        except Exception as e:
            log.exception("Error in PromptDao.fetchPrompt: %s", e)
            raise

    # FIX: upsert() called self.fetchByType(), which does not exist on this
    # class -- AttributeError on every prompt save. The method it meant is
    # fetchPrompt(). Adding the alias as well, in case anything else reaches
    # for the name.
    fetchByType = fetchPrompt

    def deletePrompt(self, session: Session, prompt_id: UUID) -> bool:
        try:
            prompt = session.query(Prompt).filter(Prompt.id == prompt_id).one_or_none()
            if prompt is None:
                return False
            # FIX: was `prompt.delete(synchronize_session=False)` -- .delete()
            # is a Query method, not an instance method. AttributeError.
            session.delete(prompt)
            session.flush()
            return True
        except Exception as e:
            log.exception("Error in PromptDao.deletePrompt: %s", e)
            raise

    def upsert(self, session: Session, prompt_type: str, context: str) -> Prompt:
        prompt = self.fetchPrompt(session, prompt_type)
        if prompt is None:
            # FIX: `Prompt(type=..., context=...)` was missing the required
            # positional `created_on`, so creating a prompt for the first time
            # raised TypeError. prompt.py now defaults it (the column already
            # had a default; the constructor just refused to let it apply).
            prompt = Prompt(type=prompt_type, context=context)
            session.add(prompt)
        else:
            prompt.context = context
            # FIX: an update through upsert() never touched updated_on, so the
            # timestamp the UI shows only moved when the row was created.
            prompt.updated_on = datetime.now(timezone.utc)
        session.flush()
        return prompt