"""
Data access for prompt templates.

Each ``Prompt`` row is one template, identified by its ``type`` (for example
the answering system prompt). The template text lives in ``context`` and must
contain the placeholders the API requires for that type.

Every method takes the caller's SQLAlchemy ``session`` as its first argument
and only ever ``flush()``es: committing and rolling back belong to the
``@transactional`` function that owns the session (see
transaction_management.py). Errors are logged with their traceback and
re-raised.
"""
from sqlalchemy.orm import Session
from ..entities.prompt import Prompt
from uuid import UUID
from datetime import datetime, timezone
import logging

log = logging.getLogger(__name__)


class PromptDao:
    """Reads and writes ``Prompt`` rows."""
    def create(self, session: Session, prompt: Prompt) -> Prompt:
        """Insert a prompt and return it."""
        try:
            session.add(prompt)
            session.flush()
            return prompt
        except Exception as e:
            log.exception("Error in PromptDao.create: %s", e)
            raise

    def updatePrompt(self, session: Session, prompt_id: UUID, type: str, context: str) -> Prompt | None:
        """
        Overwrite a prompt's type and text by id, and bump ``updated_on``.

        Returns:
            The updated prompt, or None if ``prompt_id`` does not exist.
        """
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
        """All prompt templates."""
        try:
            return session.query(Prompt).all()
        except Exception as e:
            log.exception("Error in PromptDao.fetchPrompts: %s", e)
            raise

    def fetchPrompt(self, session: Session, prompt_type: str) -> Prompt | None:
        """
        The prompt of a given type.

        Returns:
            The ``Prompt``, or None if that type has never been saved.
        """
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
        """
        Delete a prompt by id.

        Returns:
            True if it existed and was deleted, False otherwise.
        """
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
        """
        Create the prompt of ``prompt_type`` or replace its text.

        This is what ``PUT /prompts`` uses: there is one prompt per type, so the
        type is the natural key.

        Returns:
            The created or updated ``Prompt``.
        """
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