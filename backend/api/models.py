import re
from pydantic import BaseModel, ConfigDict, Field, field_validator
from uuid import UUID
from typing import Literal
from datetime import datetime

class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)

class UserCredentials(BaseModel):
    username: str
    password: str
    
class UserDetails(ORMModel):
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
        return value.strip().lower()


class ErrorMessage(BaseModel):
    error_message:str
    error_code:int = 400
    
class Message(BaseModel):
    text:str
    role:Literal['user','assistant']
    
DocStatus = Literal['pending', 'processing', 'ready', 'failed']
# NOTE: this is a typing Literal, NOT an Enum. fast_api._ingest used to write
# `models.DocStatus.PROCESSING.value`, which is an AttributeError. The enum to
# use is DocumentStatus from database.entities.document.
    
class Doc(ORMModel):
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
    # FIX: `name: str | None` with no default is a *required* field that happens
    # to accept null. The route uses exclude_unset=True for partial updates, so
    # it needs a default like its siblings.
    name: str | None = None
    index_name: str | None = None
    link: str | None = None
    description: str | None = None
    selected: bool | None = None
    
class DocSelect(BaseModel):
    # FIX: was `select`. The frontend posts {"selected": true} (see
    # docs.setSelected in endpoints.ts), so every toggle returned 422.
    selected: bool
    
class Chunk(ORMModel):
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
    id: UUID
    type: str
    context: str
    created_on: datetime
    updated_on: datetime
    
class PromptUpsert(BaseModel):
    type: str
    context: str    
    
class Config(ORMModel):
    id: UUID
    max_num: int
    min_num: int
    overlap: int
    strategy: str
    created_on : datetime
    updated_on: datetime
    
class ConfigUpdate(BaseModel):
    max_num: int
    min_num: int
    overlap: int
    strategy: str
    
    def validated(self) -> "ConfigUpdate":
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
    id:UUID
    preset: str
    rules:dict
    updated_on: datetime
    
class RetrievalConfigUpdate(BaseModel):
    rules:dict
    preset:str = 'custom'
    
    
class PlaygroundRequest(BaseModel):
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
    answer:str
    # FIX: was `normalized_query`, but indexing.answer returns the key
    # `normalized_question` and the frontend reads `normalized_question`. The
    # field silently stayed None and the "Searched for..." banner never showed.
    normalized_question: str | None = None
    sources: list[Source]
    
    
class PublicMessage(BaseModel):
    role: str = Field(pattern='^(user|assistant)$')
    # Bounded so a caller cannot smuggle a large payload through the history
    # and have it forwarded to the LLM at your expense.
    text: str = Field(max_length=4000)
 
 
class PublicSourceOut(BaseModel):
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
    answer: str
    normalized_question: str | None = None
    sources: list[PublicSourceOut] = Field(default_factory=list)
 
 
class PublicQuery(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    history: list[PublicMessage] = Field(default_factory=list, max_length=10)