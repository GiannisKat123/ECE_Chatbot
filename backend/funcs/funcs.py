import logging
from uuid import UUID

from database.helpers.transaction_management import transactional
from sqlalchemy.orm import Session
from database.crypt.encrypt_decrypt import check_passwords

from api.models import (
    UserDetails,
    ErrorMessage
)

from funcs.storage import delete_file

from database.entities.user import User
from database.entities.session import Session as SessionModel
from database.entities.document import Document, DocumentStatus
from database.entities.chunk import DocumentChunk
from database.entities.prompt import Prompt
from database.entities.chunking_config import ChunkingConfig

from database.daos.user_dao import UserDao
from database.daos.session_dao import SessionDao
from database.daos.document_dao import DocumentDao
from database.daos.document_chunk_dao import DocumentChunkDao
from database.daos.prompt_dao import PromptDao
from database.daos.chunking_config_dao import ChunkingConfigDao
from database.daos.retrieval_config_dao import RetrievalConfigDao

from funcs import indexing
from funcs.chunk_creation import Chunk, table_extraction_report
# Routing lives in ingestion.py: a tier-1 parser claims the file and emits
# records carrying kind/semester/date, or it falls through to the general
# chunker. build_chunks is re-exported so existing callers keep working.
from funcs.ingestion import build_chunks

log = logging.getLogger(__name__)

user_dao = UserDao()
session_dao = SessionDao()
document_dao = DocumentDao()
document_chunk_dao = DocumentChunkDao()
prompt_dao = PromptDao()
config_dao = ChunkingConfigDao()
retrieval_config_dao = RetrievalConfigDao()

MIN_DATED_RECORD_RATIO: float = 0.80
TABLE_HEALTH_MIN_RECORDS: int = 20
MAX_ORPHAN_DATES: int = 15

REQUIRED_PLACEHOLDERS = {
    'system': {"{retrieved_context}", "{query}"},
    # {history} is deliberately NOT required. A condense template without it
    # still functions -- it just cannot resolve follow-ups -- and requiring it
    # would 422 every prompt already saved in the database.
    'condense': {"{query}"},
    'refusal': set(),
    'guard': {"{query}"},
    'off_topic': set(),
    # doc_router fetches these two by name. This dict is ALSO the whitelist
    # of valid prompt types (fast_api.upsert_prompt rejects anything absent
    # from it), so a prompt the code reads and the dashboard cannot save is a
    # prompt that only ever falls back -- which is why every router call was
    # raising AttributeError on `.context` and silently keeping every
    # document.
    'router_system': set(),
    # choose() does router_user.format(question=..., catalogue=...). A
    # template missing either placeholder does NOT raise -- str.format
    # ignores unused keyword arguments -- it sends the model a prompt with no
    # question or no document list and the reply is arbitrary.
    'router_user': {"{question}", "{catalogue}"},
}

@transactional
def login_user(session: Session, username: str, password: str) -> UserDetails | ErrorMessage:
    user = user_dao.fetchUser(session, username)
    # FIX: the wrong-password branch returned error_code=402 (Payment Required).
    # Both branches are now 401 -- which is also the correct answer for user
    # enumeration: "no such user" and "wrong password" should be
    # indistinguishable to a caller.
    # FIX: this logged the plaintext password, and dereferenced `user.password`
    # BEFORE the None check below -- so an unknown username raised
    # AttributeError and returned 500 instead of 401. It also passed `username`
    # as the format string, so any '%' in a typed username raised again inside
    # logging. Three failures in one line, all on the login path.
    if user is None:
        return ErrorMessage(error_message='Incorrect username or password', error_code=401)
    if not check_passwords(password, user.password):
        return ErrorMessage(error_message='Incorrect username or password', error_code=401)
    return UserDetails(username=user.user_name, role=user.role, email=user.email)


def _hash_password(plain: str) -> str:
    """
    Hash a password with whatever `database.crypt.encrypt_decrypt` provides.

    `check_passwords` is imported at the top of this module but its hashing
    counterpart is not, and different revisions of that module have named it
    differently. Resolved by name at call time so this fails with a readable
    message at the first attempt to create an admin, rather than silently
    storing a plaintext password.
    """
    from database.crypt import encrypt_decrypt as crypt

    for name in ("encrypt_password", "hash_password", "hash_pass",
                 "encrypt", "get_password_hash", "make_password"):
        fn = getattr(crypt, name, None)
        if callable(fn):
            return fn(plain)
    raise RuntimeError(
        "No password hashing function found in database.crypt.encrypt_decrypt. "
        "Point funcs._hash_password at the function that produces the value "
        "check_passwords() compares against."
    )


@transactional
def create_admin(session: Session, username: str, email: str, password: str,
                 role: str = "admin") -> UserDetails | ErrorMessage:
    """
    Create an administrator account.

    Callers must already be an admin -- that is enforced by the route, not
    here, so this stays usable from a CLI or a first-run bootstrap.

    The password is hashed before it reaches the session and is never logged.
    Note that login_user() a few lines above currently logs the password it was
    given; that is a separate defect and this function does not repeat it.
    """
    username = (username or "").strip().lower()
    email = (email or "").strip()

    if not username or not password:
        return ErrorMessage(error_message="Username and password are required",
                            error_code=400)

    # Checked rather than relying on the unique constraint, so the caller gets
    # a 409 with a usable message instead of an IntegrityError surfacing as a
    # 500. There is no enumeration concern: the caller is an authenticated
    # admin and needs to know the name is taken.
    if user_dao.fetchUser(session, username) is not None:
        return ErrorMessage(error_message=f"User {username!r} already exists",
                            error_code=409)

    # `user_name`, not `username`: that is the attribute the entity declares --
    # login_user reads `user.user_name`. Constructing with the wrong keyword
    # either raises or sets an attribute SQLAlchemy never persists, so the row
    # lands with a NULL user name and the account can never sign in.
    user = User(
        user_name=username,
        email=email,
        role=role,
        password=_hash_password(password),
    )
    session.add(user)
    session.flush()

    log.info("Created %s account %r", role, username)
    return UserDetails(username=user.user_name, role=user.role, email=user.email)


@transactional
def delete_user(session: Session, username: str,
                actor: str) -> ErrorMessage | None:
    """
    Delete an account. Returns None on success, ErrorMessage otherwise.

    Two guards, both about not locking everyone out:

    * You cannot delete yourself. Doing so leaves a live session holding a
      token for a user that no longer exists, and every subsequent request
      fails somewhere less obvious than here.
    * You cannot delete the last administrator. Editors cannot reach this
      endpoint at all, so removing the final admin would leave an installation
      where nobody can create accounts and the only fix is a manual database
      write.
    """
    username = (username or "").strip().lower()
    if not username:
        return ErrorMessage(error_message="Username is required", error_code=400)

    if username == (actor or "").strip().lower():
        return ErrorMessage(
            error_message="You cannot delete the account you are signed in with",
            error_code=400,
        )

    user = user_dao.fetchUser(session, username)
    if user is None:
        return ErrorMessage(error_message=f"User {username!r} does not exist",
                            error_code=404)

    if user.role == "admin":
        remaining = (
            session.query(User)
            .filter(User.role == "admin", User.user_name != username)
            .count()
        )
        if remaining == 0:
            return ErrorMessage(
                error_message="This is the last administrator; promote another "
                              "account before deleting it",
                error_code=409,
            )

    session.delete(user)
    log.info("Account %r deleted by %r", username, actor)
    return None


@transactional
def list_admins(session: Session) -> list[UserDetails]:
    """Every account, for the admin screen. Never returns password hashes."""
    users = session.query(User).order_by(User.user_name).all()
    return [UserDetails(username=u.user_name, role=u.role, email=u.email or "")
            for u in users]


@transactional
def create_token(session: Session, username: str, token: str, expires_at) -> bool:
    user = user_dao.fetchUser(session, username)
    if user is None:
        return False
    session_dao.create(session, SessionModel(user.id, token, expires_at))
    return True


# FIX: parameter renamed token_id -> token, and re-annotated str. What actually
# arrives is the raw JWT string, never a UUID; the old annotation made every
# call site look wrong when it was the signature that was.
@transactional
def revoke_token(session: Session, token: str) -> bool:
    return session_dao.revokeToken(session, token)


@transactional
def session_is_active(session: Session, token: str) -> bool:
    row: SessionModel | None = session_dao.fetchByToken(session, token)
    return bool(row and row.is_active)

##### Documents


def _invalidate_doc_router() -> None:
    """Import the router only after ``funcs`` has finished initialising."""
    from funcs import doc_router

    doc_router.invalidate()


@transactional
def get_docs(session: Session) -> list[Document]:
    return document_dao.fetchAll(session)


# FIX: get_doc and get_doc_index were missing @transactional. They take
# `session` as their first parameter but nothing injected it, so every call
# from fast_api raised "missing 1 required positional argument: 'session'".
# That broke GET /documents, GET /documents/{id} and reindex.
@transactional
def get_doc(session: Session, document_id: UUID) -> Document | None:
    return document_dao.fetchDocument(session, document_id)


@transactional
def get_doc_index(session: Session, index_name: str | None = None) -> list[Document]:
    # FIX: the route passes index_name=None to mean "all documents", which was
    # being handed straight to fetchDocumentIndex as a filter value -- matching
    # zero rows instead of returning everything. (Confirmed against the DAO:
    # fetchDocumentIndex filters index_name == the argument, no None handling.)
    if not index_name:
        return document_dao.fetchAll(session)
    return document_dao.fetchDocumentIndex(session, index_name)


@transactional
def create_doc(session: Session, document: Document) -> Document:
    
    # The router caches its decisions against the document catalogue; a new
    # document changes it.
    _invalidate_doc_router()
    return document_dao.create(session, document)


@transactional
def update_doc(session: Session, document_id: UUID, **fields) -> Document | None:
    # An edited description is exactly what the router reads.
    _invalidate_doc_router()
    return document_dao.updateDocument(session, document_id, **fields)


# FIX: error_message had no default, but _ingest calls this without it when
# moving a document to 'processing' -> TypeError before indexing even started.
@transactional
def set_doc_status(
    session: Session,
    document_id: UUID,
    status: str,
    error_message: str | None = None,
    n_chunks: int | None = None,
) -> Document | None:
    # FIX: n_chunks is NOT NULL, and this used to pass n_chunks=None whenever
    # it was only changing the status -- an IntegrityError on the very first
    # write of every ingest. Omit the field entirely instead of sending None.
    fields = {"status": status, "error_message": error_message or ""}
    if n_chunks is not None:
        fields["n_chunks"] = n_chunks
    # Returns the updated row so a caller that must respond with the document's
    # NEW state does not have to re-fetch it. The reindex route depends on this:
    # its BackgroundTask runs after the response is sent, so anything it fetched
    # beforehand still carries the old status.
    return document_dao.updateDocument(session, document_id=document_id, **fields)


@transactional
def delete_doc(session: Session, document_id: UUID) -> bool:
    doc = document_dao.fetchDocument(session, document_id)
    if doc is None:
        return False
    # Vectors live in the shared corpus index, so removal is by node id with
    # a metadata sweep behind it. A failure here must not abort the delete:
    # an undeletable document is worse than a stray vector, and the sweep in
    # delete_document_nodes cleans those up on the next attempt.
    node_ids = document_chunk_dao.fetchNodeIds(session, document_id)
    try:
        indexing.delete_document_nodes(document_id, node_ids)
    except Exception:
        log.exception("Could not remove the index for %s; deleting the row anyway", document_id)
    storage_path = doc.storage_path

    # FIX: delete the chunk rows explicitly rather than relying on the FK
    # cascade. The entity declares ForeignKey(..., ondelete='CASCADE') and
    # Document.chunks sets passive_deletes=True -- which tells SQLAlchemy NOT
    # to delete children itself, because the database is supposed to. The
    # constraint actually in the database has no ON DELETE CASCADE (it is
    # hand-written, and named plain "document_id"), so nobody deleted them and
    # the FK blocked the parent delete.
    #
    # Worth fixing the constraint too -- see the notes -- but doing it here as
    # well means a delete works on any schema, cascading or not.
    document_chunk_dao.deleteChunks(session, document_id)

    document_dao.deleteDocument(session, document_id)
    delete_file(storage_path)
    return True


@transactional
def del_doc_chunks(session: Session, document_id: UUID) -> int:
    node_ids = document_chunk_dao.fetchNodeIds(session, document_id)
    indexing.delete_document_nodes(document_id, node_ids)
    return document_chunk_dao.deleteChunks(session, document_id)


# Ingestion is split into three phases on purpose.
#
# Parsing, chunking and embedding a large PDF takes minutes. The previous
# version did all of it inside one @transactional call, so a pooled connection
# sat idle-in-transaction for the duration -- and PUT /config?reindex=true
# schedules one of these per document, which exhausted the pool outright.
#
# Now: a short read transaction, the heavy work with no connection held, then
# a short write transaction.
@transactional
def _ingest_inputs(session: Session, document_id: UUID) -> dict:
    doc = document_dao.fetchDocument(session, document_id)
    if doc is None:
        raise ValueError(f"No document with id {document_id}")
    if not doc.storage_path:
        raise ValueError(f"Document with id:{document_id} has no stored file")
    config = config_dao.fetchConfig(session)
    # Plain values, not ORM instances: these outlive the session, and a lazy
    # attribute read after close raises DetachedInstanceError even with
    # expire_on_commit=False.
    return {
        "storage_path": doc.storage_path,
        "index_name": doc.index_name,
        "name": doc.name,
        "link": doc.link,
        "config": config,
    }


@transactional
def _write_chunks(
    session: Session,
    document_id: UUID,
    chunks: list[Chunk],
    node_ids: list[str],
) -> int:
    document_chunk_dao.deleteChunks(session, document_id)
    rows = [
        DocumentChunk(
            document_id=document_id,
            chunk_id=i,
            node_id=node_ids[i],
            text=chunk.text,
            chunk_metadata=chunk.metadata
        )
        for i, chunk in enumerate(chunks)
    ]
    document_chunk_dao.bulkCreate(session, rows)
    document_dao.updateDocument(
        session, document_id,
        status=DocumentStatus.READY.value,
        n_chunks=len(rows),
        error_message=""
    )
    return len(rows)


# Deliberately NOT @transactional -- see _ingest_inputs.
def create_doc_chunks(document_id: UUID) -> int:
    info = _ingest_inputs(document_id=document_id)

    chunks = build_chunks(info["storage_path"], info["config"])
    if not chunks:
        raise ValueError("Chunking produced no output")

    health = table_extraction_report(chunks)
    if health['records']:
        log.info("Table extraction for %s: %s", document_id, health)
    if health['orphan_dates'] >= MAX_ORPHAN_DATES:
        raise ValueError(
            f"Table extraction looks broken: {health['orphan_dates']} rows contain "
            f"a date in their text but carry no date field. The date column did "
            f"not resolve -- run diagnose_tables.py against this file. "
            f"({health['headerless']} rows had a header recovered from a "
            f"neighbouring table.)"
        )

    # Carry the document's link down onto every chunk, so it reaches BOTH the
    # node metadata (for citations) and DocumentChunk.chunk_metadata (for the
    # inspector). setdefault, not assignment: an extractor that found a more
    # specific URL for a chunk knows better than the document-level link.
    if info["link"]:
        for chunk in chunks:
            chunk.metadata.setdefault('url', info["link"])
            chunk.metadata['document_link'] = info["link"]

    # Embedding happens here, outside any transaction.
    nodes = indexing.build_nodes(
        chunks, document_id, info["index_name"], info["name"]
    )
    node_ids = indexing.build_document_index(document_id, nodes)

    return _write_chunks(
        document_id=document_id, chunks=chunks, node_ids=node_ids
    )


@transactional
def get_doc_chunks(session: Session, document_id: UUID) -> list[DocumentChunk]:
    return document_chunk_dao.fetchDocumentChunks(session, document_id)


@transactional
def set_doc_selected(session: Session, document_id: UUID, selected: bool) -> Document | None:
    return document_dao.updateDocument(session, document_id, selected=selected)


@transactional
def selected_document_ids(session: Session) -> list[UUID]:
    docs: list[Document] = document_dao.fetchAll(session)
    # FIX: returned the Document objects, not their ids, despite the name and
    # the return annotation both promising ids.
    return [doc.id for doc in docs if doc.selected]


@transactional
def all_document_ids(session: Session) -> list[UUID]:
    docs: list[Document] = document_dao.fetchAll(session)
    return [doc.id for doc in docs]

### Prompts


@transactional
def create_prompt(session: Session, prompt: Prompt) -> Prompt:
    return prompt_dao.create(session, prompt)


@transactional
def get_prompts(session: Session) -> list[Prompt]:
    return prompt_dao.fetchPrompts(session) or []


@transactional
def get_prompt(session: Session, prompt_type: str) -> Prompt | None:
    return prompt_dao.fetchPrompt(session, prompt_type=prompt_type)


PRESETS = {
    "generic": {
        "system": get_prompt(prompt_type='generic_answer').context,
        "condense": get_prompt(prompt_type='generic_normalize').context,
        "refusal": get_prompt(prompt_type='generic_refusal').context,
        "guard": get_prompt(prompt_type='generic_guard').context,
        "off_topic": get_prompt(prompt_type='generic_off_topic').context,
    },
    "ece_upatras": {
        "system": get_prompt(prompt_type='answer_prompt').context,
        "condense": get_prompt(prompt_type='normalize_prompt').context,
        "refusal": get_prompt(prompt_type='refusal_prompt').context,
        "guard": get_prompt(prompt_type='guard_prompt').context,
        "off_topic": get_prompt(prompt_type='off_topic_prompt').context,
    },
}
 
 
def defaults(preset: str = "generic") -> dict[str, str]:
    return PRESETS.get(preset, PRESETS["generic"])
 
PROMPT_DEFAULTS = defaults('ece_upatras')

@transactional
def update_prompt(session: Session, prompt_id: UUID, prompt_type: str, text: str) -> Prompt | None:
    return prompt_dao.updatePrompt(session, prompt_id, prompt_type, text)


@transactional
def upsert_prompt(session: Session, prompt_type: str, context: str) -> Prompt:
    return prompt_dao.upsert(session, prompt_type, context)


##### Chunking Config

@transactional
def get_chunking_config(session: Session) -> ChunkingConfig:
    return config_dao.fetchConfig(session)


# FIX: was (session, config: ChunkingConfig), but the only caller passes the
# individual fields via **payload.model_dump() -> TypeError on every save.
@transactional
def update_chunking_config(
    session: Session,
    max_num: int,
    min_num: int,
    overlap: int,
    strategy: str,
) -> ChunkingConfig:
    # CORRECTION: my previous pass called
    #     config_dao.updateConfig(session, current.id, max_num, min_num, overlap, strategy)
    # positionally. The DAO's parameters after `id` were keyword-only (`*`), so
    # that would have been a TypeError -- I was guessing at the signature
    # without having seen the file. updateConfig now resolves the single-row
    # config itself and takes keywords, so there is no id to pass.
    return config_dao.updateConfig(
        session,
        max_num=max_num,
        min_num=min_num,
        overlap=overlap,
        strategy=strategy,
    )


#### Playground

# FIX: three things here. (1) No @transactional, so `session` was never
# injected. (2) Named its parameters query/top_k while the route passes
# question/top_n. (3) Asked for prompt_type='normalize', which is not one of
# the three stored types (system / condense / refusal) -- so the admin-edited
# condense prompt was ALWAYS ignored in favour of the hard-coded default, and
# editing it in the UI appeared to work while changing nothing.
@transactional
def run_playground(
    session: Session,
    question: str,
    top_n: int | None = None,
    history: list[dict] | None = None,
    where: dict | None = None,
) -> dict:
    
    answer_template = get_prompt(prompt_type='system')
    normalize_template = get_prompt(prompt_type='condense')
    guard_template = get_prompt(prompt_type='guard')
    # indexing.answer takes the session so it can ask which documents are
    # selected and ready. The vectors themselves come off disk.
    return indexing.answer(
        session,
        question,
        answer_template=(answer_template.context if answer_template else PROMPT_DEFAULTS['system']),
        normalize_template=(normalize_template.context if normalize_template else PROMPT_DEFAULTS['condense']),
        guard_template=(guard_template.context if guard_template else PROMPT_DEFAULTS.get('guard')),
        history=history,
        where=where,
        # FIX: was top_k=, which indexing.answer does not accept.
        top_n=top_n,
        department_url=None,
    )


# NOT a streaming function itself -- it returns the prepared request and then
# the transaction closes. fast_api streams from what this hands back.
#
# Splitting it this way is what makes streaming safe under @transactional: a
# generator decorated with it would commit and close the session before the
# first token was produced, and every later database touch would fail.
@transactional
def prepare_playground(
    session: Session,
    question: str,
    top_n: int | None = None,
    history: list[dict] | None = None,
    where: dict | None = None,
) -> dict:
    
    

    answer_template = get_prompt(prompt_type='system')
    normalize_template = get_prompt(prompt_type='condense')
    guard_template = get_prompt(prompt_type='guard')
    return indexing.prepare(
        session,
        question,
        answer_template=(answer_template.context if answer_template else PROMPT_DEFAULTS['system']),
        normalize_template=(normalize_template.context if normalize_template else PROMPT_DEFAULTS['condense']),
        guard_template=(guard_template.context if guard_template else PROMPT_DEFAULTS.get('guard')),
        history=history,
        where=where,
        top_n=top_n,
        department_url=None,
    )


@transactional
def get_retrieval_config(session: Session):
    return retrieval_config_dao.fetchConfig(session)


@transactional
def update_retrieval_config(session: Session, rules: dict, preset: str = 'custom'):
    config = retrieval_config_dao.updateConfig(session, rules, preset)
    indexing.invalidate()
    return config


@transactional
def retrieval_sources(session: Session) -> dict[str, int]:
    # Was: build the whole in-memory retriever just to count its buckets.
    # There is no in-memory corpus any more, and this is a GROUP BY.
    from sqlalchemy import func as sa_func, select as sa_select
    rows = session.execute(
        sa_select(Document.index_name, sa_func.count(DocumentChunk.id))
        .join(DocumentChunk, DocumentChunk.document_id == Document.id)
        .where(
            Document.selected.is_(True),
            Document.status == DocumentStatus.READY.value,
        )
        .group_by(Document.index_name)
    ).all()
    return {name: count for name, count in rows}