from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Protocol, Sequence

# Kinds that are one chunk each, however long. Mirrors settings.atomic_kinds.
ATOMIC_KINDS = frozenset({
    "exam", "curriculum_row", "staff",
    "table_row", "table_summary", "data_record",
})


@dataclass
class Chunk:
    """A retrievable unit with offsets into its corpus.

    Two spans, because they can differ:
      * (start, end)         what was embedded and what gold spans are scored against
      * (ctx_start, ctx_end) what the generator is shown

    They coincide for every strategy except small_to_parent, where a small
    child is embedded for retrieval precision but its whole parent section is
    handed to the LLM.
    """
    corpus_id: str
    start: int
    end: int
    text: str
    ctx_start: int | None = None
    ctx_end: int | None = None
    embed_text: str | None = None
    kind: str | None = None

    def __post_init__(self):
        if self.ctx_start is None:
            self.ctx_start = self.start
        if self.ctx_end is None:
            self.ctx_end = self.end
        if self.embed_text is None:
            self.embed_text = self.text


class Section(Protocol):
    corpus_id: str
    start: int
    end: int
    kind: str


class Strategy(Protocol):
    name: str
    def __call__(self, text: str, corpus_id: str,
                 sections: Sequence[Section]) -> list[Chunk]: ...


# --------------------------------------------------------------------------
# Offset recovery for chunkers that only return strings
# --------------------------------------------------------------------------

def _find_span(text: str, chunk: str, start: int) -> tuple[int, int] | None:
    if start >= len(text):
        return None
    i = text.find(chunk, start)
    if i != -1:
        return i, i + len(chunk)
    tokens = chunk.split()
    if not tokens:
        return None
    m = re.compile(r"\s+".join(re.escape(t) for t in tokens)).search(text, start)
    return (m.start(), m.end()) if m else None


def recover_spans(text: str, chunks: Sequence[str]) -> list[tuple[int, int] | None]:
    """Map chunker output strings back to spans in the source text.

    Searched in document order from a moving floor just past the previous
    chunk's *start*, so overlapping chunkers work and repeated sentences anchor
    to the right occurrence. A match landing wholly inside the previous chunk
    is retried from that chunk's end.
    """
    spans: list[tuple[int, int] | None] = []
    floor, cursor = 0, 0
    for chunk in chunks:
        if not chunk or not chunk.strip():
            spans.append(None)
            continue
        span = _find_span(text, chunk, floor)
        if span and span[1] <= cursor:
            span = _find_span(text, chunk, cursor) or span
        if span is None:
            span = _find_span(text, chunk, 0)
        spans.append(span)
        if span:
            floor, cursor = span[0] + 1, max(cursor, span[1])
    return spans


# --------------------------------------------------------------------------
# Strategies
# --------------------------------------------------------------------------

def structural(text: str, corpus_id: str, sections: Sequence[Section]) -> list[Chunk]:
    """One chunk per parsed record. What the pipeline ships today.

    The baseline every other strategy has to beat. It is strong on this corpus
    precisely because the parsers already did the segmentation work.
    """
    return [Chunk(corpus_id, s.start, s.end, text[s.start:s.end], kind=s.kind)
            for s in sections if s.end > s.start]


structural.name = "structural"


def make_split_prose(chunker, name: str, atomic: frozenset[str] = ATOMIC_KINDS) -> Strategy:
    """Wrap any BaseChunker so it splits prose sections and leaves atomic ones alone.

    Splitting runs *within* each section, never across, so a chunk can never
    span two records and every chunk inherits exactly one record's metadata.
    Losing that would make the chunk invisible to QueryHints.to_filters().
    """
    def strategy(text: str, corpus_id: str, sections: Sequence[Section]) -> list[Chunk]:
        out: list[Chunk] = []
        for s in sections:
            if s.end <= s.start:
                continue
            body = text[s.start:s.end]
            if s.kind in atomic:
                out.append(Chunk(corpus_id, s.start, s.end, body, kind=s.kind))
                continue
            pieces = chunker.split_text(body)
            spans = recover_spans(body, pieces)
            for piece, span in zip(pieces, spans):
                if span is None:                     # unlocatable: keep, no offsets
                    out.append(Chunk(corpus_id, s.start, s.end, piece, kind=s.kind))
                    continue
                a, b = s.start + span[0], s.start + span[1]
                out.append(Chunk(corpus_id, a, b, text[a:b], kind=s.kind))
        return out

    strategy.name = name
    return strategy


def make_split_all(chunker, name: str) -> Strategy:
    """Split every section, atomic or not. The control condition.

    Included so the atomic-kinds decision is measured rather than assumed — if
    this scores the same, the constraint is costing you nothing but also
    buying nothing.
    """
    return make_split_prose(chunker, name, atomic=frozenset())


def make_small_to_parent(child_chunker, name: str = "small_to_parent",
                         atomic: frozenset[str] = ATOMIC_KINDS) -> Strategy:
    """Embed small children, return the parent section as context.

    Retrieval matches a tight span; the generator still sees the whole record.
    Scored on the child span, since that is what the retriever actually ranked.
    """
    def strategy(text: str, corpus_id: str, sections: Sequence[Section]) -> list[Chunk]:
        out: list[Chunk] = []
        for s in sections:
            if s.end <= s.start:
                continue
            body = text[s.start:s.end]
            if s.kind in atomic:
                out.append(Chunk(corpus_id, s.start, s.end, body, kind=s.kind))
                continue
            pieces = child_chunker.split_text(body)
            spans = recover_spans(body, pieces)
            for piece, span in zip(pieces, spans):
                if span is None:
                    continue
                a, b = s.start + span[0], s.start + span[1]
                out.append(Chunk(corpus_id, a, b, text[a:b],
                                 ctx_start=s.start, ctx_end=s.end,
                                 embed_text=text[a:b], kind=s.kind))
        return out

    strategy.name = name
    return strategy


def describe(strategy) -> str:
    return getattr(strategy, "name", getattr(strategy, "__name__", "strategy"))


def coverage_report(chunks: Sequence[Chunk], text: str) -> dict:
    """Diagnostics that explain a strategy's score before you read the score.

    `coverage` below 1.0 means some corpus text is in no chunk at all and is
    unretrievable by construction — a ceiling on recall that has nothing to do
    with the embedding model.
    """
    covered = set()
    for c in chunks:
        covered.update(range(c.start, c.end))
    sizes = sorted(c.end - c.start for c in chunks) or [0]
    return {
        "n_chunks": len(chunks),
        "coverage": len(covered) / len(text) if text else 0.0,
        "median_chars": sizes[len(sizes) // 2],
        "p95_chars": sizes[int(len(sizes) * 0.95) - 1] if sizes else 0,
        "max_chars": sizes[-1],
    }