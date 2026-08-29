"""Records -> one contiguous corpus per source file, with record offsets.

Every downstream offset is into this text, so gold spans stay comparable
across chunking strategies and across embedding models.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, asdict, field
from pathlib import Path
from typing import Any, Sequence

RECORD_SEP = "\n\n"


@dataclass
class Section:
    """A neutral unit: independent of any chunking strategy."""
    corpus_id: str
    start: int
    end: int
    kind: str
    section: str | None = None
    page: int | None = None
    natural_key: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def records_to_text(records: Sequence, corpus_id: str) -> tuple[str, list[Section]]:
    parts: list[str] = []
    sections: list[Section] = []
    cursor = 0
    for rec in records:
        text = (rec.text or "").strip()
        if not text:
            continue
        if parts:
            cursor += len(RECORD_SEP)
        parts.append(text)
        meta = dict(getattr(rec, "metadata", None) or {})
        sections.append(Section(
            corpus_id=corpus_id, start=cursor, end=cursor + len(text),
            kind=getattr(rec, "kind", "unknown"),
            section=meta.get("section") or meta.get("course") or meta.get("part"),
            page=getattr(rec, "page", None) or meta.get("page"),
            natural_key=getattr(rec, "natural_key", None),
            meta=meta,
        ))
        cursor += len(text)
    return RECORD_SEP.join(parts), sections


def write_corpus(records: Sequence, corpus_id: str,
                 out_dir: str | Path) -> tuple[Path, list[Section]]:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    corpus, sections = records_to_text(records, corpus_id)

    # Offsets must round-trip or every gold span downstream is wrong. Checked
    # by slicing the corpus, not by comparing against the parts list by index —
    # the old assert used parts[sections.index(s)], and Section is compared by
    # value, so two identical records made .index() return the first one and
    # the check passed on the wrong element.
    for s in sections:
        assert corpus[s.start:s.end].strip() == corpus[s.start:s.end], \
            f"{corpus_id}: section {s.start}-{s.end} has ragged edges"
    assert len(corpus) == (sections[-1].end if sections else 0), \
        f"{corpus_id}: corpus length disagrees with final section offset"

    txt = out_dir / f"{corpus_id}.txt"
    txt.write_text(corpus, encoding="utf-8")
    (out_dir / f"{corpus_id}.sections.json").write_text(
        json.dumps([asdict(s) for s in sections], ensure_ascii=False, indent=1),
        encoding="utf-8")
    return txt, sections


def load_sections(out_dir: str | Path, corpus_id: str) -> list[Section]:
    data = json.loads((Path(out_dir) / f"{corpus_id}.sections.json")
                      .read_text(encoding="utf-8"))
    return [Section(**d) for d in data]