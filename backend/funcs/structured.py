"""
Structured queries over node metadata.

Retrieval answers "what does the corpus say about X". It cannot answer "how
many" or "list every" -- it returns TOP_K passages ranked by similarity, and a
question with 47 correct answers gets 10 of them. The model then summarises
those 10 and states a total, confidently and wrongly.

`table_fields.wants_full_list` and the "ΤΑ ΠΑΡΑΚΑΤΩ N ΑΠΟΣΠΑΣΜΑΤΑ ΕΙΝΑΙ ΟΛΑ ΤΑ
ΣΧΕΤΙΚΑ" prompt already try to compensate. They cannot: if the right rows were
never retrieved, no instruction recovers them.

This module goes at the rows directly. DocumentChunk.chunk_metadata is JSONB,
so the corpus is already queryable -- what was missing is a vocabulary shared
by every parser, which metadata_schema now provides.

Deliberately NOT text-to-SQL. The operations here are fixed and the arguments
are validated against a whitelist, so a model choosing between them cannot
express anything the code does not already do. A generated query would need a
read-only role, a statement timeout and a SELECT-only parser, and would still
fail in ways nobody can debug from a chat transcript.
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.entities.chunk import DocumentChunk
from database.entities.document import Document, DocumentStatus

log = logging.getLogger(__name__)

# Keys a caller may filter or group on.
#
# A whitelist rather than "any key": the values reach a SQL expression, and an
# open key set also lets a question probe for metadata the corpus was never
# meant to expose. These are the canonical keys from metadata_schema plus the
# per-kind fields worth counting.
FILTERABLE = frozenset({
    "kind", "semester", "track", "course_code", "course",
    "academic_year", "exam_period", "date", "day", "room",
    "staff_rank", "staff_category", "lab", "section", "source",
    # active | former. Lets a count of "μέλη ΔΕΠ" exclude emeritus staff rather
    # than folding them in; see json_sources.parse_staff.
    "teaching_status",
    # Mined from the staff page_context. "ποιος διευθύνει το Εργαστήριο Χ" and
    # "με τι ασχολείται ο Χ" were unanswerable because this prose was never
    # indexed at all; now it is both text and filter.
    "subject_area", "directs_lab", "research_interests", "education",
    # Weekly timetable. `day` and `session_type` are what make
    # "τι έχω Δευτέρα" and "πότε είναι το εργαστήριο" answerable.
    "session_type", "period",
    # Ομάδα Α / Ομάδα Β. The study guide parser now emits this; without it here
    # the key was stripped by the FILTERABLE intersection in
    # indexing._structured_context and the filter silently became "the whole
    # semester", which is what produced the superset listings in the eval.
    "group",
    # Matched by containment, not equality -- see CONTAINS. These hold joined
    # lists ("Λογοθέτης, Δεναζής") or free text, so `= 'Μητρονίκας'` never
    # matches a row that names two examiners, and "σε πόσες εξετάσεις
    # συμμετέχει ο Μητρονίκας" undercounted every shared exam.
    "examiners", "examiners_norm", "teachers", "scheduling_note", "content_type",
    # BUG FOUND IN RUN 2: _MISSING_FIELDS in aggregation maps questions onto
    # these keys, but they were not listed here -- so structured.missing()
    # raised StructuredError on every one of them and the caller silently fell
    # back to retrieval. "ποια μέλη ΔΕΠ δεν έχουν Google Scholar" therefore
    # never reached the database at all and was answered from ten passages,
    # which is the failure the whole module exists to prevent.
    "office", "telephone", "email", "contact_hours", "google_scholar",
    "personal_website", "courses", "time", "fields_empty",
})

# Keys whose stored value is a joined list or free text. An equality test on
# these is almost always wrong; ILIKE '%value%' is what the question means.
CONTAINS = frozenset({"examiners", "examiners_norm", "teachers", "courses",
                      "scheduling_note", "fields_empty",
                      # Asked for by acronym, stored spelled out. See
                      # aggregation._category_synonym.
                      "staff_category", "lab",
                      "subject_area", "directs_lab", "research_interests",
                      "education",
                      # The exam PDF's ΗΜΕΡΑ cell can carry trailing text or a
                      # combined value; equality on it is brittle.
                      "day"})

# Hard ceiling on rows returned to a caller. An exhaustive answer over 300
# curriculum rows is not an answer -- it is a context window overflow and a
# minute of generation. Past this the honest response is the count plus a
# pointer at the document.
MAX_ROWS = 60


class StructuredError(ValueError):
    """A query that cannot be run as asked."""


def _validate(filters: dict[str, Any]) -> dict[str, Any]:
    """Reject filter keys that are not in FILTERABLE and drop empty values."""
    unknown = sorted(set(filters) - FILTERABLE)
    if unknown:
        raise StructuredError(f"Not a filterable field: {', '.join(unknown)}")
    return {k: v for k, v in filters.items() if v not in (None, "")}


def _base(session: Session, filters: dict[str, Any]):
    """
    Rows from selected, ready documents matching every filter.

    Joined to Document rather than filtered on chunk metadata alone: a
    deselected document's chunks are still in the table, and counting them
    would make the structured path disagree with what retrieval can see. Two
    subsystems answering the same question differently is worse than either
    being wrong.
    """
    stmt = (
        select(DocumentChunk)
        .join(Document, Document.id == DocumentChunk.document_id)
        .where(
            Document.selected.is_(True),
            Document.status == DocumentStatus.READY.value,
        )
    )

    for key, value in filters.items():
        # .astext compares as text, so 7 and "7" both match a JSONB number.
        # Postgres stores the int unquoted; the parsers are not consistent
        # about which they emit, and casting the column would fail on the rows
        # that hold a string.
        column = DocumentChunk.chunk_metadata[key].astext
        if key in CONTAINS:
            # LIKE metacharacters escaped so a value holding % or _ is matched
            # literally rather than as a wildcard.
            needle = (str(value).replace("\\", "\\\\")
                      .replace("%", "\\%").replace("_", "\\_"))
            stmt = stmt.where(column.ilike(f"%{needle}%", escape="\\"))
        else:
            stmt = stmt.where(column == str(value))

    return stmt


def missing(session: Session, key: str, limit: int = MAX_ROWS,
            **filters: Any) -> tuple[int, list[DocumentChunk]]:
    """
    Rows where `key` has no value, and how many there are in total.

    Split out for the same reason as extremes(): aggregation's `missing` branch
    used to fetch a capped page of rows and filter it in Python, so "ποια
    μαθήματα δεν έχουν προγραμματισμένη ημερομηνία" searched 60 of several
    hundred exam rows and reported what it found there as the complete answer.
    Absence is the one question where a partial scan is worthless -- the rows
    you did not look at are exactly the candidates.

    "No value" means the key is absent, JSON null, or an empty string. All three
    occur: metadata_schema drops empties, the exam parser writes an explicit
    null date, and some parsers write "".
    """
    if key not in FILTERABLE:
        raise StructuredError(f"Not a checkable field: {key}")
    clean = _validate(filters)

    column = DocumentChunk.chunk_metadata[key].astext
    condition = column.is_(None) | (column == "")

    total = session.execute(
        _base(session, clean).where(condition)
        .with_only_columns(func.count(DocumentChunk.id))
    ).scalar_one()

    rows = list(session.execute(
        _base(session, clean).where(condition)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_id)
        .limit(min(limit, MAX_ROWS))
    ).scalars())

    return total, rows


def count(session: Session, **filters: Any) -> int:
    """How many records match. The question 'πόσα' asks exactly this."""
    clean = _validate(filters)
    stmt = _base(session, clean).with_only_columns(func.count(DocumentChunk.id))
    return session.execute(stmt).scalar_one()


def records(session: Session, limit: int = MAX_ROWS, **filters: Any) -> list[DocumentChunk]:
    """
    Every matching record, capped.

    Ordered by document then chunk_id so a listing follows the order of the
    source document rather than insertion order -- a curriculum listed out of
    semester order reads as wrong even when every row is right.
    """
    clean = _validate(filters)
    stmt = (
        _base(session, clean)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_id)
        .limit(min(limit, MAX_ROWS))
    )
    return list(session.execute(stmt).scalars())


def extremes(
    session: Session,
    key: str = "date",
    last: bool = False,
    **filters: Any,
) -> tuple[str | None, list[DocumentChunk]]:
    """
    The rows holding the smallest (or largest) value of `key`, ties included.

    Split out of `records()` because a superlative CANNOT be answered from a
    capped page of rows. aggregation.run used to ask for records(limit=MAX_ROWS)
    -- 60 rows ordered by document_id, chunk_id -- and then take the min in
    Python, so "η πρώτη εξέταση της περιόδου" returned the earliest of an
    arbitrary 60 out of several hundred. It answered 7/9 where the true first
    exam is 27/8, and confidently, because the ordering it did was correct over
    the set it was given.

    The ordering therefore happens in the database, over the whole matching set.
    Two statements rather than one window function: the first finds the extreme
    value, the second returns every row carrying it. Ties are the common case --
    four exams share 27/8 -- and naming one of four is the failure this exists
    to prevent.

    Values are compared as text, which is correct for the ISO dates exam records
    store ('2026-08-27' sorts lexicographically) and wrong for anything numeric.
    Callers must only pass a key whose values are ISO dates or otherwise
    lexicographically ordered; `date` is the only one in use.
    """
    if key not in FILTERABLE:
        raise StructuredError(f"Not a sortable field: {key}")
    clean = _validate(filters)

    column = DocumentChunk.chunk_metadata[key].astext
    ordering = column.desc() if last else column.asc()

    best = session.execute(
        _base(session, clean)
        .with_only_columns(column)
        .where(column.isnot(None), column != "")
        .order_by(ordering)
        .limit(1)
    ).scalar()

    if best is None:
        return None, []

    rows = list(session.execute(
        _base(session, clean)
        .where(column == best)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_id)
        .limit(MAX_ROWS)
    ).scalars())

    return best, rows


def having(session: Session, key: str, limit: int = MAX_ROWS,
           **filters: Any) -> tuple[int, list[DocumentChunk]]:
    """
    Rows where `key` DOES have a value. The mirror of missing().

    "ποια μέλη ΔΕΠ έχουν γραφείο καταγεγραμμένο" is not a missing-question and
    not a plain list-question: it asks which records have a field filled in.
    Without this it fell through to retrieval, which returned the ten staff
    passages that rank highest for "γραφείο" -- none of which is the same set as
    "the ones whose office field is non-empty". Ground truth is two people; the
    answer named three others.
    """
    if key not in FILTERABLE:
        raise StructuredError(f"Not a checkable field: {key}")
    clean = _validate(filters)

    column = DocumentChunk.chunk_metadata[key].astext
    condition = column.isnot(None) & (column != "")

    total = session.execute(
        _base(session, clean).where(condition)
        .with_only_columns(func.count(DocumentChunk.id))
    ).scalar_one()

    rows = list(session.execute(
        _base(session, clean).where(condition)
        .order_by(DocumentChunk.document_id, DocumentChunk.chunk_id)
        .limit(min(limit, MAX_ROWS))
    ).scalars())

    return total, rows


def duplicates(session: Session, key: str, **filters: Any
               ) -> list[tuple[str, list[DocumentChunk]]]:
    """
    Values of `key` shared by more than one record, with the records.

    "δύο καθηγητές έχουν τον ίδιο σύνδεσμο Google Scholar -- ποιοι;" is a
    question about a COLLISION, and a collision is invisible to retrieval: each
    record is unremarkable on its own and the two are not near each other in
    embedding space. Only a GROUP BY sees it. The same query answers the wider
    "which of these look like scrape errors", since a shared email or phone is
    the signature of exactly that.
    """
    if key not in FILTERABLE:
        raise StructuredError(f"Not a groupable field: {key}")
    clean = _validate(filters)

    column = DocumentChunk.chunk_metadata[key].astext
    shared = session.execute(
        _base(session, clean)
        .with_only_columns(column)
        .where(column.isnot(None), column != "")
        .group_by(column)
        .having(func.count(DocumentChunk.id) > 1)
    ).scalars().all()

    out: list[tuple[str, list[DocumentChunk]]] = []
    for value in shared:
        rows = list(session.execute(
            _base(session, clean).where(column == value)
            .order_by(DocumentChunk.document_id, DocumentChunk.chunk_id)
        ).scalars())
        if len(rows) > 1:
            out.append((value, rows))
    return out


def distinct(session: Session, key: str, **filters: Any) -> list[str]:
    """
    The distinct values of `key` among matching records.

    Answers "which tracks exist", "which exam periods are covered" -- questions
    about the shape of the corpus rather than its contents, which retrieval
    cannot answer at all.
    """
    if key not in FILTERABLE:
        raise StructuredError(f"Not a groupable field: {key}")
    clean = _validate(filters)

    column = DocumentChunk.chunk_metadata[key].astext
    stmt = (
        _base(session, clean)
        .with_only_columns(column)
        .where(column.isnot(None))
        .distinct()
        .order_by(column)
    )
    return [v for v in session.execute(stmt).scalars() if v]


def summarise(session: Session, **filters: Any) -> dict:
    """
    Count plus rows, which is what an exhaustive question actually needs.

    The count is computed independently of the row cap, so an answer can say
    "47 μαθήματα" while showing 60 of them -- rather than the model counting
    the passages it was handed and reporting that.
    """
    clean = _validate(filters)
    total = count(session, **clean)
    rows = records(session, **clean) if total else []
    return {
        "total": total,
        "shown": len(rows),
        "truncated": total > len(rows),
        "rows": rows,
        "filters": clean,
    }