"""Records from any Doc, whatever produced it.

This replaces the seven per-format branches in `generic.py` -- `_pdf`,
`_pdf_extracted`, `_docx`, `_pptx`, `_html`, `_excel`, `_delimited`, `_plain`,
`_unknown` -- with one function. They differed only in how they found headings
and tables, which is now the loader's job, so what they had in common is all
that is left: emit a section per heading, a summary and a row per table.

Record text, metadata keys and natural_key are byte-identical to what
`generic.py` produced, so switching over does not churn an existing index.

JSON stays in `generic.py`: a JSON file has no headings and no tables, and
`_find_object_lists` is doing something genuinely different.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any, Iterator

from doc_parsing.models import Record
from funcs.rag.normalize import slugify

from .docmodel import HEADING, LIST_ITEM, TABLE, Doc

log = logging.getLogger(__name__)

MAX_TABLE_ROWS = 2000
MAX_CELL_CHARS = 400
MIN_SECTION_CHARS = 60


def records_from_doc(doc: Doc, tier: int = 2) -> Iterator[Record]:
    name = doc.name or Path(doc.path).name
    stem = Path(name).stem

    heading = ""
    heading_page: int | None = None
    buf: list[str] = []
    section_page: int | None = None
    seq = 0
    section_index = 0

    def flush() -> Record | None:
        nonlocal section_index
        body = _clean("\n".join(buf))
        if len(body) < MIN_SECTION_CHARS:
            return None
        record = _section(name, stem, heading, body, section_page, tier,
                          section_index, doc.backend)
        section_index += 1
        return record

    for block in doc.blocks:
        if block.kind == HEADING:
            record = flush()
            if record:
                yield record
            heading, heading_page = block.text, block.page
            buf = []
            section_page = block.page
            continue

        if block.kind == TABLE and block.table is not None:
            # The label is the heading the table sits UNDER, which the IR gives
            # for free by preserving document order. The old PDF path emitted
            # tables before reading the page's lines, so each one carried the
            # previous page's heading.
            yield from _table_records(name, stem, block.table,
                                      heading or stem, seq, tier, block.page,
                                      doc.backend)
            seq += 1
            continue

        if block.text:
            buf.append(f"- {block.text}" if block.kind == LIST_ITEM else block.text)
            if section_page is None:
                section_page = block.page

    record = flush()
    if record:
        yield record

    if not seq and section_index == 0:
        log.warning("%s: %s produced no indexable records", name, doc.backend)


# --------------------------------------------------------------------------

def _base_meta(name: str, tier: int, backend: str, **extra: Any) -> dict[str, Any]:
    return {"source_file": name, "parser": "generic", "tier": tier,
            "extractor": backend, **extra}


def _clean(text: str) -> str:
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", text)).strip()


def _section(name: str, stem: str, heading: str, body: str, page: int | None,
             tier: int, index: int, backend: str) -> Record:
    meta = _base_meta(name, tier, backend, section=heading or stem)
    if page is not None:
        meta["page"] = page
    return Record(
        kind="document_section",
        text=f"{heading}\n\n{body}" if heading else body,
        metadata=meta,
        source_file=name,
        page=page,
        natural_key=f"{slugify(stem)}-{slugify(heading or 'body', 40)}-{index}",
    )


def _row_sentence(headers: list[str], row: list) -> str:
    """`col: value` pairs, each merged cell stated once.

    A cell spanning four columns occupies four positions in the grid. Printed
    per position it reads "ΗΜΕΡΝΙΑ: Σύμφωνα με...; ΗΜΕΡΑ: Σύμφωνα με...;" four
    times over -- the same sentence, filed under four labels that do not
    describe it. Cells are deduplicated on identity, and the labels of the
    columns a cell spans are joined instead.
    """
    pairs: list[str] = []
    seen: dict[int, int] = {}
    for index, (header, cell) in enumerate(zip(headers, row)):
        value = (cell.text if hasattr(cell, "text") else str(cell or "")).strip()
        if not value:
            continue
        marker = id(cell) if hasattr(cell, "text") else -1
        label = header.strip() or "—"
        if marker != -1 and marker in seen:
            position = seen[marker]
            name, _, existing = pairs[position].partition(": ")
            pairs[position] = f"{name}/{label}: {existing}"
            continue
        seen[marker] = len(pairs)
        pairs.append(f"{label}: {value[:MAX_CELL_CHARS]}")
    return "; ".join(pairs)


def _table_records(name: str, stem: str, table, label: str, seq: int,
                   tier: int, page: int | None, backend: str) -> Iterator[Record]:
    if table.n_rows < 2:
        return
    header_index = table.header_rows - 1 if table.header_rows else 0
    headers = [c.strip() for c in table.row_texts(header_index)]
    rows = table.grid[table.header_rows:] if table.header_rows else table.grid

    yield Record(
        kind="table_summary",
        text=(f"Πίνακας «{label}» από το αρχείο {name}: "
              f"{len(rows)} γραμμές, στήλες: {', '.join(h for h in headers if h)}."),
        metadata=_base_meta(name, tier, backend, section=label,
                            columns=headers, n_rows=len(rows), page=page),
        source_file=name,
        page=page,
        natural_key=f"{slugify(stem)}-t{seq}",
    )

    for i, row in enumerate(rows[:MAX_TABLE_ROWS]):
        body = _row_sentence(headers, row)
        if len(body) < 8:
            continue
        yield Record(
            kind="table_row",
            text=f"[{label}] {body}",
            metadata=_base_meta(name, tier, backend, section=label,
                                row_index=i, page=page),
            source_file=name,
            page=page,
            natural_key=f"{slugify(stem)}-t{seq}-r{i}",
        )

    if len(rows) > MAX_TABLE_ROWS:
        log.warning("%s: table truncated at %d rows", name, MAX_TABLE_ROWS)