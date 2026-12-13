"""
The unit a tier-1 parser emits.

`funcs/ingestion.py` fixes this contract and nothing here may drift from it:

    record.kind             -> str, the record type; drives atomic_kinds,
                               _KIND_HINTS routing and the `where` filter
    record.text             -> str, what gets embedded and shown
    record.clean_metadata() -> dict of JSON scalars
    record.page             -> int | None
    record.source_url       -> str | None

`clean_metadata` does the dropping and flattening that both the vector store
and DocumentChunk.chunk_metadata need. It deliberately does NOT drop the keys
in metadata_schema.ABSENCE_SIGNIFICANT when they are empty -- an absent office
is an answer ("δεν καταγράφεται γραφείο"), and metadata_schema turns the empty
value into a `fields_empty` note further down the pipeline. Dropping it here
would destroy that information before it ever reached the code written to use
it, which is the bug the ABSENCE_SIGNIFICANT comment describes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# Kept in sync with metadata_schema.ABSENCE_SIGNIFICANT. Imported lazily in
# clean_metadata so that this module stays importable without the app package
# (the parser tests run it standalone).
_ABSENCE_FALLBACK = (
    "office", "telephone", "email", "contact_hours", "google_scholar",
    "personal_website", "lab", "courses", "staff_rank", "staff_category",
    "room", "date", "time", "examiners", "teachers", "ects",
)


def _absence_significant() -> tuple[str, ...]:
    """
    Metadata keys whose empty value is meaningful and must be kept.

    Read from ``metadata_schema.ABSENCE_SIGNIFICANT``; falls back to a built-in
    list if that import fails.
    """
    try:
        from funcs.metadata_schema import ABSENCE_SIGNIFICANT
        return tuple(ABSENCE_SIGNIFICANT)
    except Exception:
        return _ABSENCE_FALLBACK


@dataclass
class Record:
    """
    One parsed unit of a document, before it becomes an index node.

    Attributes:
        kind:       Record type, e.g. 'exam', 'staff', 'webpage', 'table_row'.
        text:       Text to index.
        metadata:   Extra fields (course, semester, date, section, ...).
        page:       Source page number, if any.
        source_url: Where the content came from, if any.
    """
    kind: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)
    page: int | None = None
    source_url: str | None = None

    def clean_metadata(self) -> dict[str, Any]:
        """
        JSON-scalar metadata, lists flattened to comma-joined strings.

        Values that are None or empty are dropped, EXCEPT for the keys whose
        absence is itself an answer -- those survive as empty strings so that
        metadata_schema.normalize can collect them into `fields_empty`.
        """
        keep_empty = _absence_significant()
        out: dict[str, Any] = {}

        for key, value in (self.metadata or {}).items():
            if isinstance(value, (list, tuple, set)):
                parts = [str(v).strip() for v in value if str(v).strip()]
                value = ", ".join(dict.fromkeys(parts))
            elif isinstance(value, bool):
                value = str(value).lower()
            elif value is not None and not isinstance(value, (str, int, float)):
                value = str(value)

            if value in (None, "", [], {}):
                if key in keep_empty:
                    out[key] = ""
                continue

            if isinstance(value, str):
                value = " ".join(value.split())
                if not value:
                    if key in keep_empty:
                        out[key] = ""
                    continue

            out[key] = value

        return out

    def __repr__(self) -> str:  # pragma: no cover - diagnostics only
        """Kind, page and the start of the text, for debugging."""
        head = " ".join((self.text or "").split())[:60]
        return f"<Record {self.kind} p{self.page} {head!r}>"