"""Snap generated gold spans onto record boundaries.

QueryGenerator picks a random ~4000-character window, tags it into ~100-char
pieces, and asks the model for a start and end piece. The resulting span has no
relationship to the record boundaries the parsers produced — on the exam corpus,
where records run ~235 characters, roughly three quarters of raw gold spans
straddle two records.

That is not a chunking failure but it scores like one: no strategy can retrieve
"the second half of one exam row plus the first half of the next" cleanly, so
every cell of the sweep loses the same recall for a reason unrelated to what the
sweep is measuring.

The fix is to snap each reference onto the record it is mostly inside, and to
drop questions whose evidence is split too evenly to attribute. Run this between
generation and the answer pass — the answer pass then judges sufficiency from
whole records, which is also what retrieval will actually return.
"""

from __future__ import annotations

import logging
from bisect import bisect_right
from dataclasses import dataclass, replace
from typing import Mapping, Sequence

log = logging.getLogger(__name__)


@dataclass
class SnapStats:
    total: int = 0
    exact: int = 0          # already aligned to a record
    snapped: int = 0        # moved onto its dominant record
    dropped_ambiguous: int = 0
    dropped_degenerate: int = 0
    dropped_unlocated: int = 0
    skipped_multi_hop: int = 0

    def summary(self) -> str:
        kept = self.total - (self.dropped_ambiguous + self.dropped_degenerate
                             + self.dropped_unlocated)
        return (f"gold snapping: {kept}/{self.total} questions kept "
                f"({self.exact} already aligned, {self.snapped} snapped, "
                f"{self.skipped_multi_hop} multi-hop left untouched); "
                f"dropped {self.dropped_ambiguous} ambiguous, "
                f"{self.dropped_degenerate} degenerate, "
                f"{self.dropped_unlocated} unlocated")


def _touching(sections: Sequence, start: int, end: int) -> list:
    """Records overlapping [start, end). Sections are sorted and disjoint."""
    starts = [s.start for s in sections]
    i = max(0, bisect_right(starts, start) - 1)
    out = []
    while i < len(sections) and sections[i].start < end:
        if sections[i].end > start:
            out.append(sections[i])
        i += 1
    return out


def snap_span(start: int, end: int, sections: Sequence) -> tuple[int, int, float] | None:
    """Move a span onto the record holding most of it.

    Dominance is measured as the fraction of the *span* inside the winning
    record, not the fraction of the record covered. A 150-char span sitting
    entirely inside a 1500-char staff record is fully attributed to it; that is
    the case snapping exists to handle.

    Returns (record_start, record_end, dominance) or None if nothing overlaps.
    """
    hits = _touching(sections, start, end)
    if not hits:
        return None
    span_len = max(1, end - start)
    best, best_overlap = None, -1
    for s in hits:
        ov = min(end, s.end) - max(start, s.start)
        if ov > best_overlap:
            best, best_overlap = s, ov
    return best.start, best.end, best_overlap / span_len


SINGLE_SPAN_TYPES = ("single_hop", "unanswerable")


def snap_row(row: dict, sections: Mapping[str, Sequence],
             corpora_text: Mapping[str, str], min_dominance: float = 0.5,
             stats: SnapStats | None = None,
             skip_multi_hop: bool = True) -> dict | None:
    """Snap every reference in one generated row. None means drop the question.

    Multi-hop rows are left alone by default, and that is a correction rather
    than a convenience. Snapping exists because single-hop gold spans landed at
    arbitrary offsets inside a random window and straddled records; per-section
    generation fixed that at the source. Multi-hop references never had that
    problem in the same way — they come from build_passage_sets, which packs
    ~1200-character passages that legitimately span SEVERAL records. Snapping
    such a reference to its dominant record silently discards the rest of the
    evidence, and min_dominance can reject the whole question as ambiguous when
    the hop was perfectly good. That makes snapping the one step in the
    pipeline capable of destroying a multi-hop question outright.
    """
    stats = stats or SnapStats()
    if skip_multi_hop and row.get("question_type") not in SINGLE_SPAN_TYPES:
        stats.skipped_multi_hop += 1
        return dict(row)
    out = dict(row)

    for field in ("references", "near_miss"):
        refs = row.get(field) or []
        if not refs:
            continue

        snapped, seen = [], set()
        for ref in refs:
            secs = sections.get(ref.corpus_id)
            if not secs:
                stats.dropped_unlocated += 1
                return None
            hit = snap_span(ref.start_index, ref.end_index, secs)
            if hit is None:
                stats.dropped_unlocated += 1
                return None
            s, e, dominance = hit
            if dominance < min_dominance:
                stats.dropped_ambiguous += 1
                return None
            if (s, e) == (ref.start_index, ref.end_index):
                stats.exact += 1
            else:
                stats.snapped += 1
            key = (ref.corpus_id, s, e)
            if key in seen:
                continue
            seen.add(key)
            snapped.append(replace(ref, content=corpora_text[ref.corpus_id][s:e],
                                   start_index=s, end_index=e))

        if field == "references" and row.get("question_type") not in ("unanswerable",):
            if not snapped:
                stats.dropped_degenerate += 1
                return None
            if int(row.get("hops") or 1) > 1 and len(snapped) < 2:
                stats.dropped_degenerate += 1
                return None
        out[field] = snapped

    return out


def snap_rows(rows: Sequence[dict], sections: Mapping[str, Sequence],
              corpora_text: Mapping[str, str], min_dominance: float = 0.5,
              skip_multi_hop: bool = True) -> tuple[list[dict], SnapStats]:
    """Snap a whole generated set. Returns (kept rows, stats).

    Dropping is deliberate rather than repairing: a question whose evidence is
    split evenly across two records was written about text that spans a boundary,
    so it is a bad question, not a badly-located one.
    """
    stats = SnapStats(total=len(rows))
    kept = []
    for row in rows:
        snapped = snap_row(row, sections, corpora_text, min_dominance, stats,
                           skip_multi_hop)
        if snapped is not None:
            kept.append(snapped)
    log.info("%s", stats.summary())
    return kept, stats


def straddle_report(rows: Sequence[dict], sections: Mapping[str, Sequence]) -> dict:
    """How many references cross a record boundary. Run before and after."""
    total = crossing = 0
    for row in rows:
        for ref in (row.get("references") or []) + (row.get("near_miss") or []):
            secs = sections.get(ref.corpus_id) or []
            total += 1
            if len(_touching(secs, ref.start_index, ref.end_index)) > 1:
                crossing += 1
    return {"references": total, "crossing": crossing,
            "rate": crossing / total if total else 0.0}