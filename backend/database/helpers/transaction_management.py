"""
Transaction management for the data layer.

Provides ``@transactional``, the decorator that gives a function a SQLAlchemy
session and owns commit / rollback / close for it. DAO methods only ever
``flush()``; committing is always the job of the outermost ``@transactional``
call, so a multi-step operation either fully succeeds or fully rolls back.

The active session is stored in a ``ContextVar``, which is per thread and per
asyncio task, so concurrent requests never share a session.

Usage::

    @transactional
    def create_doc(*, session, document):
        return DocumentDao().create(session, document)

    create_doc(document=doc)   # session is injected, committed and closed
"""
from functools import wraps
from sqlalchemy.orm.session import sessionmaker
import contextvars
from database.config.connection_engine import connection_engine

# The session of the transaction currently running in this context, or None
# when no @transactional function is on the stack.
db_session_context = contextvars.ContextVar("db_session_context", default=None)

# FIX (critical): expire_on_commit=False.
#
# The decorator commits and then closes the session before returning. With the
# default expire_on_commit=True, commit() expires every attribute on every
# instance, and close() detaches them -- so the caller gets an object that
# raises DetachedInstanceError the moment anything reads a field.
#
# That is exactly what FastAPI does next: `response_model=models.Doc` reads
# .name, .status, .n_chunks off the returned entity. Every route that returns
# an ORM object was a 500.
#
#   (checked: commit+close with expire_on_commit=True raises
#    DetachedInstanceError on the first attribute access; with False it
#    returns the value.)
#
# FIX: the sessionmaker was also being constructed on every single call. It is
# a factory and is meant to be built once.
SessionFactory = sessionmaker(bind=connection_engine, expire_on_commit=False)


def transactional(func):
    """
    Decorator to wrap functions in a managed SQLAlchemy transaction.

    Ensures that:
    - If a session already exists in context, it is reused (so nested
      @transactional calls share one unit of work and one commit).
    - Otherwise, a new session is created, committed, and closed.
    - On errors, the session is rolled back and closed.

    The wrapped function must accept a `session` keyword argument.
    """

    @wraps(func)
    def wrap_func(*args, **kwargs):
        """Run ``func`` in the caller's, the enclosing, or a new session."""
        # Three cases, in order:
        #   1. the caller passed session=... explicitly -> use it untouched;
        #   2. an outer @transactional is running       -> join its session;
        #   3. otherwise                                -> open, commit, close.
        
        if kwargs.get('session') is not None:
            return func(*args, **kwargs)
        
        session = db_session_context.get()
        # Reusing an outer session: the outer frame owns commit/rollback, so
        # this branch must not touch either.
        if session is not None:
            return func(*args, session=session, **kwargs)

        session = SessionFactory()
        # FIX: the original did `db_session_context.set(None)` in the finally
        # block. Resetting with the token restores whatever was there before,
        # which is the correct behaviour under concurrency and for nesting.
        token = db_session_context.set(session)

        try:
            result = func(*args, session=session, **kwargs)
            # NOTE: commit() flushes on its own; the explicit flush() the
            # original had was redundant but harmless. Kept out.
            session.commit()
            return result
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
            db_session_context.reset(token)

    return wrap_func