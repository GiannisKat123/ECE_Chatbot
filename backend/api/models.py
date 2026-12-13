"""
Pydantic models for the API: request bodies, response bodies and the SSE
payload shapes.

Naming convention:

* ``Xxx``        -- a response model. Those that subclass ``ORMModel`` can be
                    built straight from a SQLAlchemy entity.
* ``XxxUpdate`` / ``XxxUpsert`` / ``XxxCreate`` -- request bodies.
* ``Public*``    -- models of the unauthenticated /chat endpoints. They carry
                    stricter size limits because anyone can call them.

FastAPI shows these class docstrings in the OpenAPI schema (/docs).
"""
import re
from pydantic import BaseModel, ConfigDict, Field, field_validator
from uuid import UUID
from typing import Literal
from datetime import datetime

class ORMModel(BaseModel):
    """
    Base for response models that are read from ORM objects (``from_attributes=True``).
    """
    model_config = ConfigDict(from_attributes=True)

class UserCredentials(BaseModel):
    """Body of ``POST /auth/login``."""
    username: str
    password: str
    
class UserDetails(ORMModel):
    """Public view of a user account: never includes the password hash."""
    username:str
    role:str
    email:str
    
class AdminCreate(BaseModel):
    """
    Payload for creating a new administrator.

    Validated here rather than in the route so the same rules apply to any
    caller. The minimum length is deliberately a floor and not a policy: a
    password that fails it cannot be saved at all, which is easier to reason
    about than a warning the caller can ignore.
    """
    username: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")
    # A plain str, not pydantic's EmailStr: that type needs the optional
    # `email-validator` package, and UserDetails.email above is already a str.
    # A new runtime dependency for one field, on a model whose sibling does
    # without it, is not a trade worth making -- the check below covers the
    # mistakes people actually make in this form.
    email: str = Field(min_length=5, max_length=254)
    password: str = Field(min_length=12, max_length=128)
    # Defaults to the LESSER role. If a caller forgets the field, the account
    # that gets created should be the one that can do less -- the opposite
    # default turns an omission into an unintended administrator.
    role: Literal["admin", "editor"] = "editor"

    @field_validator("password")
    @classmethod
    def _not_trivial(cls, value: str) -> str:
        """Require at least three of: lower case, upper case, digits, symbols."""
        # Length alone lets through "aaaaaaaaaaaa". Requiring three character
        # classes is cheap and rules out the passwords people actually pick
        # when a form only checks length.
        classes = sum((
            any(c.islower() for c in value),
            any(c.isupper() for c in value),
            any(c.isdigit() for c in value),
            any(not c.isalnum() for c in value),
        ))
        if classes < 3:
            raise ValueError(
                "Password must combine at least three of: lower case, upper "
                "case, digits, symbols"
            )
        return value

    @field_validator("email")
    @classmethod
    def _looks_like_email(cls, value: str) -> str:
        """Loose ``x@y.z`` check; returns the address trimmed and lower-cased."""
        value = value.strip()
        # Deliberately loose. Full RFC 5322 is not expressible in a readable
        # regex and rejecting a valid address is worse than accepting a typo:
        # the address is a contact detail here, not a login credential, and
        # nothing is sent to it.
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise ValueError("Enter a valid email address")
        return value.lower()

    @field_validator("username")
    @classmethod
    def _normalise(cls, value: str) -> str:
        """Store usernames trimmed and lower-cased so logins are case-insensitive."""
        return value.strip().lower()


class ErrorMessage(BaseModel):
    """
    Error result returned by ``funcs`` helpers instead of raising.

    Routes turn it into ``HTTPException(status_code=error_code,
    detail=error_message)``.
    """
    error_message:str
    error_code:int = 400
    
class Message(BaseModel):
    """One turn of chat history sent with a playground question."""
    text:str
    role:Literal['user','assistant']
    
DocStatus = Literal['pending', 'processing', 'ready', 'failed']
# NOTE: this is a typing Literal, NOT an Enum. fast_api._ingest used to write
# `models.DocStatus.PROCESSING.value`, which is an AttributeError. The enum to
# use is DocumentStatus from database.entities.document.
    
class Doc(ORMModel):
    """
    An uploaded document, as returned by every ``/documents`` route.

    ``status`` follows the ingestion lifecycle:
    pending -> processing -> ready | failed (``error_message`` says why).
    """
    id: UUID
    name: str
    index_name:str
    type:str
    # FIX: both of these were required and non-nullable, but the database holds
    # NULL for a document that has no link / has never failed -- so GET /documents
    # raised ValidationError and returned 500 as soon as one such row existed.
    # The frontend already types both as nullable.
    link:str | None = None
    # What this document is, in the uploader's words. Nullable because every
    # row that predates the field has no value and a required field here would
    # turn GET /documents into a 500 the moment one such row exists -- the same
    # failure `link` and `error_message` already caused once.
    description: str | None = None
    selected: bool
    status: DocStatus
    error_message: str | None = None
    n_chunks: int = 0
    size_bytes: int | None = None
    created_on : datetime
    updated_on: datetime
    
class DocUpdate(BaseModel):
    """Body of ``PATCH /documents/{id}``. Only the fields that are sent are changed."""
    # FIX: `name: str | None` with no default is a *required* field that happens
    # to accept null. The route uses exclude_unset=True for partial updates, so
    # it needs a default like its siblings.
    name: str | None = None
    index_name: str | None = None
    link: str | None = None
    description: str | None = None
    selected: bool | None = None
    
class DocSelect(BaseModel):
    """
    Body of ``PATCH /documents/{id}/selected``: include or exclude a document from retrieval.
    """
    # FIX: was `select`. The frontend posts {"selected": true} (see
    # docs.setSelected in endpoints.ts), so every toggle returned 422.
    selected: bool
    
class Chunk(ORMModel):
    """One indexed chunk of a document, for the chunk viewer."""
    id: UUID
    chunk_id: int
    node_id: str
    text: str
    chunk_metadata: dict = Field(default_factory=dict)
    created_on: datetime
      
# FIX: was a plain BaseModel while every other response model subclasses
# ORMModel. funcs.get_prompt returns a SQLAlchemy entity and the route declares
# response_model=models.Prompt, so without from_attributes=True pydantic could
# not read it -> 500 on every prompt fetch.
class Prompt(ORMModel):
    """A stored prompt template, identified by its ``type``."""
    id: UUID
    type: str
    context: str
    created_on: datetime
    updated_on: datetime
    
class PromptUpsert(BaseModel):
    """Body of ``PUT /prompts``: create or replace the template of ``type``."""
    type: str
    context: str    
    
class Config(ORMModel):
    """
    The chunking configuration.

    ``max_num`` / ``min_num`` bound the chunk size and ``overlap`` is shared
    between neighbouring chunks, all measured in units of ``strategy``
    ('char' = characters, 'token' = tokens).
    """
    id: UUID
    max_num: int
    min_num: int
    overlap: int
    strategy: str
    created_on : datetime
    updated_on: datetime
    
class ConfigUpdate(BaseModel):
    """Body of ``PUT /config``. Call ``validated()`` before saving."""
    max_num: int
    min_num: int
    overlap: int
    strategy: str
    
    def validated(self) -> "ConfigUpdate":
        """
        Check the values are consistent and return self.

        Raises:
            ValueError: With a readable message if any rule fails (the route
                turns it into a 422).
        """
        # FIX: the frontend validates all four of these; the API accepted
        # negatives and zero, which produce either an empty index or an
        # infinite chunking loop.
        if self.max_num <= 0: raise ValueError("max_num must be a positive number")
        if self.min_num < 0: raise ValueError("min_num cannot be negative")
        if self.overlap < 0: raise ValueError("Overlap cannot be negative")
        if self.strategy not in ('char', 'token'): raise ValueError(f"Unknown strategy: {self.strategy!r}")
        if self.min_num >= self.max_num: raise ValueError("min_num must be smaller than max_num")
        if self.overlap >= self.max_num: raise ValueError("Overlap must be smaller than max_num")
        return self
    
class RetrievalConfig(ORMModel):
    """The stored retrieval rules and the preset they came from."""
    id:UUID
    preset: str
    rules:dict
    updated_on: datetime
    
class RetrievalConfigUpdate(BaseModel):
    """
    Body of ``PUT /config/retrieval``. ``rules`` is validated by ``funcs.rules.parse``.
    """
    rules:dict
    preset:str = 'custom'
    
    
class PlaygroundRequest(BaseModel):
    """
    Body of the playground query endpoints.

    Attributes:
        question: The question to answer.
        history:  Earlier turns of the conversation, oldest first.
        where:    Optional exact-match metadata filter applied before retrieval,
                  e.g. ``{"kind": "exam"}``.
        top_n:    Passages to keep after reranking (None = server default).
    """
    # FIX: was `query` / `top_k`. The frontend sends `question` / `top_n`
    # (see playground.ask in endpoints.ts), so every playground request was a
    # 422. Renamed here rather than in the client so the whole chain --
    # route -> funcs.run_playground -> indexing.answer -- uses one name.
    question: str
    history: list[Message] = Field(default_factory=list)
    # FIX: was `dict[str, str | int, bool]`. dict takes two type parameters.
    # This does not raise -- types.GenericAlias does not check arity and
    # pydantic v2 silently drops the third argument, treating the field as
    # dict[str, str | int] and coercing bools to ints. Wrong as documentation.
    where: dict[str, str | int | bool] | None = None
    top_n: int | None = None
    
class Source(BaseModel):
    """A passage used to answer, with where it came from (document, section, pages, url)."""
    node_id: str
    score:float | None = None
    source: str | None = None
    document_id: str | None = None
    document_name: str| None = None
    section: str | None = None
    pages: str | None = None
    url: str | None = None
    course_code: str | None = None
    text: str
    
class PlaygroundResponse(BaseModel):
    """
    Answer of ``POST /playground/query``.

    ``normalized_question`` is the question as it was actually searched (after
    normalisation), shown in the UI as "Searched for ...".
    """
    answer:str
    # FIX: was `normalized_query`, but indexing.answer returns the key
    # `normalized_question` and the frontend reads `normalized_question`. The
    # field silently stayed None and the "Searched for..." banner never showed.
    normalized_question: str | None = None
    sources: list[Source]
    
    
class PublicMessage(BaseModel):
    """One turn of chat history from the website widget (size-limited)."""
    role: str = Field(pattern='^(user|assistant)$')
    # Bounded so a caller cannot smuggle a large payload through the history
    # and have it forwarded to the LLM at your expense.
    text: str = Field(max_length=4000)
 
 
class PublicSourceOut(BaseModel):
    """A source passage as returned to the public widget."""
    node_id: str
    score: float | None = None
    source: str | None = None
    title: str | None = None
    kind: str | None = None
    document_id: str | None = None
    document_name: str | None = None
    section: str | None = None
    pages: str | None = None
    url: str | None = None
    course_code: str | None = None
    text: str
 
 
class PublicAnswer(BaseModel):
    """Answer of the non-streaming ``POST /chat/query``."""
    answer: str
    normalized_question: str | None = None
    sources: list[PublicSourceOut] = Field(default_factory=list)
 
 
class PublicQuery(BaseModel):
    """
    Body of the public ``/chat`` endpoints.

    Limits: question 1-1000 characters, at most 10 history messages of at most
    4000 characters each.
    """
    question: str = Field(min_length=1, max_length=1000)
    history: list[PublicMessage] = Field(default_factory=list, max_length=10)