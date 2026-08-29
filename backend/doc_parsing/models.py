from __future__ import annotations
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any

Kind = str

KNOWN_KINDS: tuple[str, ...] = (
    # tier 1 — specific parsers
    "exam",             # one exam slot: course x date x time x room x examiner
    "course_syllabus",  # "Περιεχόμενο Μαθημάτων" entry
    "curriculum_row",   # one row of a semester's course table
    "guide_section",    # prose section of the study guide
    "staff",            # one person
    "webpage",          # one page of the department site
    # tier 2/3 — generic parser
    "table_row",        # one row of an unrecognised table
    "table_summary",    # what an unrecognised table contains
    "data_record",      # one object from an unknown JSON schema
    "document_section", # heading-scoped prose from any document
)

_PROVENANCE = frozenset({'source_file', 'page', 'source_url', 'retrieved_at'})

@dataclass
class Record:
    kind: Kind
    text: str
    metadata: dict[str,Any] = field(default_factory=dict)
    source_file: str = ''
    source_url: str | None = None
    page: int | None = None
    natural_key: str | None = None

    @property
    def content_hash(self) -> str:
        meaning = {
            k: v for k,v in scalar(self.metadata).items() if k not in _PROVENANCE
        }
        payload = json.dumps({'kind':self.kind, 'text':self.text, 'meta':meaning},
                            ensure_ascii=False,
                            sort_keys=True)
        return hashlib.sha256(payload.encode('utf-8')).hexdigest()
    
    @property
    def node_id(self) -> str:
        key = self.natural_key or self.content_hash[:16]
        return f"{self.kind}:{key}"
    
    def clean_metadata(self) -> dict[str, Any]:
        return {k: v for k,v in scalar(self.metadata).items() if v not in (None, "", [])}
    
def scalar(meta:dict[str,Any]) -> dict[str,Any]:
    out: dict[str,Any] = {}
    for k,v in meta.items(): 
        if isinstance(v, (list, tuple, set)): out[k] = ", ".join(str(x) for x in v if x is not None)
        elif isinstance(v,dict): out[k] = json.dumps(v, ensure_ascii=False)
        else: out[k] = v
    return out