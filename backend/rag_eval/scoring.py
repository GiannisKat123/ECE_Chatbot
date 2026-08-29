"""Scoring retrieval against gold character spans.

Span overlap rather than chunk-ID matching, because the whole point of the
sweep is that chunk boundaries move. Two strategies never produce the same
chunk IDs, so any ID-based metric can only compare a strategy against itself.
Characters are the one coordinate system all strategies share.
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, asdict
from statistics import mean
from typing import Iterable, Sequence


@dataclass(frozen=True)
class Span:
    corpus_id: str
    start: int
    end: int

    @property
    def length(self) -> int:
        return max(0, self.end - self.start)


def overlap(a: Span, b: Span) -> int:
    if a.corpus_id != b.corpus_id:
        return 0
    return max(0, min(a.end, b.end) - max(a.start, b.start))


# --------------------------------------------------------------------------
# Interval-union arithmetic
# --------------------------------------------------------------------------

def _merge(spans: Sequence[Span]) -> dict[str, list[tuple[int, int]]]:
    """Collapse overlapping spans into disjoint intervals, per corpus.

    Needed because retrieved chunks overlap: an overlapping chunker returns two
    chunks sharing 150 characters, and counting those characters twice would
    inflate the union and depress IoU for a reason that has nothing to do with
    retrieval quality.
    """
    by_corpus: dict[str, list[tuple[int, int]]] = {}
    for s in spans:
        if s.length:
            by_corpus.setdefault(s.corpus_id, []).append((s.start, s.end))
    out: dict[str, list[tuple[int, int]]] = {}
    for cid, intervals in by_corpus.items():
        merged: list[tuple[int, int]] = []
        for start, end in sorted(intervals):
            if merged and start <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], end))
            else:
                merged.append((start, end))
        out[cid] = merged
    return out


def _total(merged: dict[str, list[tuple[int, int]]]) -> int:
    return sum(e - s for intervals in merged.values() for s, e in intervals)


def _intersection(a: dict[str, list[tuple[int, int]]],
                  b: dict[str, list[tuple[int, int]]]) -> int:
    """Characters present in both merged interval sets."""
    total = 0
    for cid, a_intervals in a.items():
        b_intervals = b.get(cid)
        if not b_intervals:
            continue
        i = j = 0
        while i < len(a_intervals) and j < len(b_intervals):
            lo = max(a_intervals[i][0], b_intervals[j][0])
            hi = min(a_intervals[i][1], b_intervals[j][1])
            if hi > lo:
                total += hi - lo
            if a_intervals[i][1] < b_intervals[j][1]:
                i += 1
            else:
                j += 1
    return total


def span_iou(a: Span, b: Span) -> float:
    """IoU of two individual spans."""
    inter = overlap(a, b)
    union = a.length + b.length - inter
    return inter / union if union else 0.0


def set_iou(gold: Sequence[Span], retrieved: Sequence[Span]) -> float:
    """IoU between the union of gold spans and the union of retrieved spans.

    The one number that punishes both directions at once: missing evidence
    shrinks the intersection, and dragging in irrelevant text inflates the
    union. Recall alone is maximised by retrieving the entire corpus, and
    waste_chars is absolute rather than normalised, so neither catches a
    strategy that wins recall by returning 10,000-character chunks.
    """
    g, r = _merge(gold), _merge(retrieved)
    inter = _intersection(g, r)
    union = _total(g) + _total(r) - inter
    return inter / union if union else 0.0


def best_iou(gold: Sequence[Span], retrieved: Sequence[Span]) -> float:
    """Mean over gold spans of the best *single* chunk's IoU.

    Boundary alignment rather than coverage: it asks whether any one chunk
    actually corresponds to the unit of meaning the question was written
    against. This is the metric chunk size moves most directly — a chunk twice
    the size of the gold span caps at 0.5 however perfectly it contains it.
    """
    if not gold:
        return 0.0
    return mean(max((span_iou(g, r) for r in retrieved), default=0.0) for g in gold)


def parse_gold(cell: str | list) -> list[Span]:
    """Gold spans out of a questions.csv references column."""
    refs = json.loads(cell) if isinstance(cell, str) else (cell or [])
    return [Span(str(r["corpus_id"]), int(r["start_index"]), int(r["end_index"]))
            for r in refs]


# --------------------------------------------------------------------------
# Per-question metrics
# --------------------------------------------------------------------------

def covered_fraction(gold: Span, retrieved: Sequence[Span]) -> float:
    """How much of one gold span the retrieved set covers, counting each
    character once.

    Union rather than best-single-chunk: a chunk boundary can bisect a gold
    span, and two adjacent chunks that each hold half of it have in fact
    retrieved the evidence. Scoring max-over-chunks would call that a miss and
    penalise small chunks for a reason unrelated to retrieval quality.
    """
    if gold.length == 0:
        return 0.0
    covered = set()
    for r in retrieved:
        if r.corpus_id != gold.corpus_id:
            continue
        lo, hi = max(gold.start, r.start), min(gold.end, r.end)
        if hi > lo:
            covered.update(range(lo, hi))
    return len(covered) / gold.length


def first_hit_rank(gold: Sequence[Span], ranked: Sequence[Span],
                   min_overlap: float = 0.5) -> int | None:
    """1-based rank of the first chunk that materially covers any gold span."""
    for i, r in enumerate(ranked, start=1):
        for g in gold:
            if g.length and overlap(g, r) / g.length >= min_overlap:
                return i
    return None


def score_question(gold: Sequence[Span], ranked: Sequence[Span],
                   k: int | None = None, min_overlap: float = 0.5) -> dict:
    """Metrics for one answerable question.

    recall    fraction of gold spans covered at >= min_overlap
    precision fraction of retrieved chunks touching any gold span
    mrr       1/rank of the first materially-covering chunk
    ndcg      graded by covered fraction, so partial coverage earns partial credit
    iou       union-vs-union overlap: penalises misses and over-retrieval together
    best_iou  best single chunk's alignment with a gold span — the boundary metric
    waste     characters retrieved that overlap nothing — the context-window cost
    """
    ranked = list(ranked[:k] if k else ranked)
    if not gold:
        return {"recall": None, "precision": None, "mrr": None, "ndcg": None,
                "iou": None, "best_iou": None,
                "n_retrieved": len(ranked), "waste_chars": 0}

    fractions = [covered_fraction(g, ranked) for g in gold]
    hits = sum(1 for f in fractions if f >= min_overlap)

    useful = sum(1 for r in ranked if any(overlap(g, r) > 0 for g in gold))
    rank = first_hit_rank(gold, ranked, min_overlap)

    gains = [max((overlap(g, r) / g.length if g.length else 0.0) for g in gold)
             if gold else 0.0 for r in ranked]
    dcg = sum(g / math.log2(i + 2) for i, g in enumerate(gains))
    ideal = sum(g / math.log2(i + 2)
                for i, g in enumerate(sorted(gains, reverse=True)))

    waste = sum(r.length for r in ranked
                if not any(overlap(g, r) > 0 for g in gold))

    return {
        "recall": hits / len(gold),
        "precision": useful / len(ranked) if ranked else 0.0,
        "mrr": 1.0 / rank if rank else 0.0,
        "ndcg": dcg / ideal if ideal else 0.0,
        "iou": set_iou(gold, ranked),
        "best_iou": best_iou(gold, ranked),
        "n_retrieved": len(ranked),
        "waste_chars": waste,
    }


def score_unanswerable(ranked_scores: Sequence[float], threshold: float) -> dict:
    """For a question with no answer in the corpus: did anything clear the bar?

    `abstained` is the desired outcome. Reported separately from recall because
    a system that retrieves nothing scores a perfect abstention rate and a
    useless recall — the pair has to be read together.
    """
    top = max(ranked_scores) if ranked_scores else float("-inf")
    return {"abstained": top < threshold, "top_score": None if not ranked_scores else top}


# --------------------------------------------------------------------------
# Aggregation
# --------------------------------------------------------------------------

def _mean(values: Iterable) -> float | None:
    vals = [v for v in values if v is not None]
    return mean(vals) if vals else None


def aggregate(rows: Sequence[dict], group_by: str | None = None) -> dict | list[dict]:
    """Mean each metric, optionally split by a question field.

    Grouping by question_type is where the interesting result usually lives:
    chunking barely moves single-hop recall on this corpus (the parsers already
    isolated the facts) but moves multi-hop a lot, because a multi-hop question
    needs two spans and a strategy that fragments records makes both harder to
    land in one top-k.
    """
    metrics = ("recall", "precision", "mrr", "ndcg", "iou", "best_iou",
               "waste_chars")

    def summarise(subset):
        out = {"n": len(subset)}
        for m in metrics:
            out[m] = _mean(r.get(m) for r in subset)
        abst = [r["abstained"] for r in subset if "abstained" in r]
        if abst:
            out["abstention_rate"] = sum(abst) / len(abst)
        return out

    if group_by is None:
        return summarise(rows)

    groups: dict[str, list[dict]] = {}
    for r in rows:
        groups.setdefault(str(r.get(group_by, "?")), []).append(r)
    return [{group_by: key, **summarise(sub)} for key, sub in sorted(groups.items())]


def sweep_table(results: dict[tuple, list[dict]],
                key_fields: Sequence[str] = ("embed_model", "strategy", "pipeline"),
                ) -> list[dict]:
    """One row per cell. Keys are tuples; `key_fields` names their components.

    Kept generic so the sweep can gain an axis without this needing to know
    about it — a two-part key still works, it just names the first two fields.
    """
    table = []
    for key, rows in results.items():
        key = key if isinstance(key, tuple) else (key,)
        labels = dict(zip(key_fields, key))
        table.append({**labels, **aggregate(rows)})
    table.sort(key=lambda r: (-(r.get("recall") or 0), r.get("waste_chars") or 0))
    return table


def format_table(table: Sequence[dict], columns: Sequence[str] | None = None) -> str:
    """Plain-text sweep table, no pandas dependency."""
    if columns is None:
        present = [f for f in ("embed_model", "strategy", "pipeline")
                   if table and f in table[0]]
        columns = present + ["n", "recall", "precision", "mrr", "ndcg",
                             "iou", "best_iou", "waste_chars"]
    columns = list(columns)
    widths = {c: max(len(c), *(len(_fmt(r.get(c))) for r in table)) for c in columns} \
        if table else {c: len(c) for c in columns}
    head = "  ".join(c.ljust(widths[c]) for c in columns)
    lines = [head, "-" * len(head)]
    for r in table:
        lines.append("  ".join(_fmt(r.get(c)).ljust(widths[c]) for c in columns))
    return "\n".join(lines)


def _fmt(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, float):
        return f"{v:.3f}" if v < 1000 else f"{v:.0f}"
    return str(v)