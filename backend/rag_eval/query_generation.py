from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

import pandas as pd

CHUNK_TAG_RE = re.compile(r"<(?:start|end)_chunk_\d+>")
PARA_RE = re.compile(r"\n\s*\n")
SENT_END_RE = re.compile(r"[.!?]['\")\]]?\s")



# --------------------------------------------------------------------------
# Chunk tagging and reference resolution
# --------------------------------------------------------------------------

def strip_chunk_tags(text: str) -> str:
    return CHUNK_TAG_RE.sub("", text)


def tag_text(text: str, chunk_length: int = 100) -> tuple[str, list[int]]:
    """Wrap `text` in <start_chunk_i>...<end_chunk_i> markers on word boundaries.

    Returns the tagged string and the character offsets of every chunk edge,
    so chunk index i spans text[tag_indexes[i]:tag_indexes[i + 1]].
    """
    chunks, tag_indexes, start = [], [0], 0
    while start < len(text):
        end = min(start + chunk_length, len(text))
        chunk = text[start:end]
        if end < len(text):
            space = chunk.rfind(" ")
            if space != -1:
                end = start + space + 1
                chunk = text[start:end]
        chunks.append(chunk)
        tag_indexes.append(end)
        start = end
    tagged = "".join(f"<start_chunk_{i}>{c}<end_chunk_{i}>"
                     for i, c in enumerate(chunks))
    return tagged, tag_indexes


@dataclass
class Reference:
    content: str
    start_index: int
    end_index: int
    corpus_id: str


def as_ref_list(raw) -> list:
    """Normalise a reference field that the model may have written as one object.

    Models routinely unwrap single-element arrays: asked for
    "near_miss": [{...}] they return "near_miss": {...}. Iterating that dict
    yields its KEYS, so the caller sees the string "start_chunk" where it
    expected a mapping and reports a missing-index error that describes the
    symptom rather than the cause.

    Prompt wording reduces the rate but cannot eliminate it, and with one
    unanswerable question per record four failed retries lose that record
    entirely. Accepting both shapes costs one branch.
    """
    if raw is None:
        return []
    if isinstance(raw, dict):
        # A bare {"start_chunk": .., "end_chunk": ..} is one reference. A dict
        # keyed by index ({"0": {...}, "1": {...}}) is several.
        if any(k in raw for k in ("start_chunk", "end_chunk")):
            return [raw]
        return [v for v in raw.values() if isinstance(v, dict)]
    if isinstance(raw, (list, tuple)):
        return list(raw)
    return [raw]


def resolve_approx(corpus: str, doc_start: int, tag_indexes: list[int],
                   raw_refs: list[dict], corpus_id: str) -> list[Reference]:
    n = len(tag_indexes) - 1
    refs: list[Reference] = []
    for r in as_ref_list(raw_refs):
        try:
            sc, ec = int(r["start_chunk"]), int(r["end_chunk"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(
                f"reference missing valid chunk indices: {r!r} "
                f"(type {type(r).__name__}) — expected an object with "
                f"integer 'start_chunk' and 'end_chunk'")
        if sc > ec:
            sc, ec = ec, sc
        if ec >= n or sc < 0:
            # Off-by-one past the last chunk is the common case on short
            # sections: with only 2 or 3 chunks the model has little to anchor
            # on and reaches one too far. Clamping costs nothing — the span is
            # snapped to the record boundary downstream anyway — while raising
            # would burn all four retries and lose the question entirely.
            if sc >= n:
                raise ValueError(
                    f"chunk indices out of range 0..{n - 1}: {sc}, {ec} "
                    f"(start is past the end of a {n}-chunk section)")
            print(f"  clamping chunk range {sc}-{ec} to 0..{n - 1}")
            sc, ec = max(0, sc), min(ec, n - 1)
        s = doc_start + tag_indexes[sc]
        e = doc_start + tag_indexes[ec + 1]
        refs.append(Reference(corpus[s:e], s, e, corpus_id))
    return refs


def resolve_exact(corpus: str, raw_refs: list[Any], corpus_id: str,
                  searcher: Callable) -> list[Reference]:
    refs: list[Reference] = []
    for r in raw_refs:
        text = r if isinstance(r, str) else r.get("content", "")
        text = strip_chunk_tags(text).strip()
        if not text:
            raise ValueError("empty reference content")
        hit = searcher(corpus, text)
        if hit is None:
            raise ValueError(f"reference not found in corpus: {text[:80]!r}")
        content, start, end = hit
        refs.append(Reference(content, start, end, corpus_id))
    return refs


# --------------------------------------------------------------------------
# Config
# --------------------------------------------------------------------------

@dataclass
class Config:
    document_length: int = 4000
    max_refs: int = 5
    max_attempts: int = 4
    prev_question_sample: int = 20
    chunk_length: int = 100
    snap_slack: int = 400       # how far _window may move an edge to find a boundary
    seed: int | None = None


# How many distinct questions one record can actually support, by kind. Bounded
# by the number of facts in the record, not by budget: an exam row has course,
# semester, period, date, day, time, room and examiners, and two of those are
# identical across every row in the file. Asking for more produces near
# duplicates, and duplicates point at the SAME gold span, so they measure the
# same retrieval twice instead of adding discrimination.
QUESTIONS_PER_KIND = {
    "exam": 3,
    "curriculum_row": 4,
    "staff": 3,
    "webpage": 8,
    "course_syllabus": 8,
    "guide_section": 12,
}

DEFAULT_PER_SECTION = 6
MIN_SECTION_CHARS = 120

MULTIHOP_TYPES = ["bridge", "comparison", "aggregation", "causal_chain"]
UNANSWERABLE_TYPES = ["missing_attribute", "false_premise", "wrong_entity",
                      "beyond_scope", "unsupported_comparison"]


# --------------------------------------------------------------------------
# Generator
# --------------------------------------------------------------------------

class QueryGenerator:
    """Generates questions carrying gold character spans.

    Takes a `chat` callable rather than a client object: pass
    `llm_services.json_chat`, or `functools.partial(json_chat,
    temperature=0.3, max_tokens=900)` to pin sampling per stage. Nothing in
    this module imports settings, so the class is testable with a stub.
    """

    def __init__(self, llm, corpora: dict[str, str],
                 prompts_dir: str, searcher: Callable, config: Config):
        self.chat = llm
        self.prompts = Path(prompts_dir)
        self.searcher = searcher
        self.corpora = corpora
        self.config = config
        self.rng = random.Random(config.seed)
        self._text: dict[str, str] = {}
        self._prompt_cache: dict[str, str] = {}
        self._target: tuple[int, int] | None = None

    def text(self, corpus_id: str) -> str:
        if corpus_id not in self._text:
            self._text[corpus_id] = Path(self.corpora[corpus_id]).read_text(encoding="utf-8")
        return self._text[corpus_id]

    def prompt(self, name: str) -> str:
        if name not in self._prompt_cache:
            path = self.prompts / f"{name}.txt"
            if not path.exists():
                raise FileNotFoundError(f"prompt not found: {path}")
            self._prompt_cache[name] = path.read_text(encoding="utf-8")
        return self._prompt_cache[name]

    def _prev(self, prev: Sequence[str]) -> str:
        prev = [p for p in prev if isinstance(p, str)]
        if len(prev) > self.config.prev_question_sample:
            prev = self.rng.sample(prev, self.config.prev_question_sample)
        return "\n".join(prev)

    def target(self, start: int, end: int) -> None:
        """Show the model exactly this span until cleared. See by_section()."""
        self._target = (start, end)

    def clear_target(self) -> None:
        self._target = None

    def _window(self, corpus: str) -> tuple[str, int]:
        """Pick the text to show the model.

        With a target set, that span exactly — this is the single place both
        _single_hop_once and _unanswerable_once decide what to read, so
        targeting here is enough to redirect both.

        Otherwise a random document-sized window, snapped to paragraph or
        sentence edges: slicing at raw character offsets leaves the model
        reading half a sentence at each end, which produces questions about
        truncated facts.
        """
        if self._target is not None:
            start, end = self._target
            return corpus[start:end], start

        n = self.config.document_length
        if len(corpus) <= n:
            return corpus, 0

        start = self.rng.randint(0, len(corpus) - n)
        start = _snap_forward(corpus, start, self.config.snap_slack)
        end = _snap_backward(corpus, start, min(start + n, len(corpus)),
                             self.config.snap_slack)
        return corpus[start:end], start

    def _attempt(self, fn, *args, **kwargs):
        last = None
        for _ in range(self.config.max_attempts):
            try:
                return fn(*args, **kwargs)
            except (ValueError, KeyError, TypeError, IndexError,
                    AttributeError, json.JSONDecodeError) as e:
                last = e
                print(f"  retry: {e}")
        print(f"  giving up: {last}")
        return None

    # -- single hop ---------------------------------------------------------

    def _single_hop_once(self, corpus_id: str, prev: Sequence[str], approx: bool) -> dict:
        corpus = self.text(corpus_id)
        document, doc_start = self._window(corpus)
        suffix = "_approx" if approx else ""

        if approx:
            payload, tag_indexes = tag_text(document, self.config.chunk_length)
        else:
            payload, tag_indexes = document, None

        user = (self.prompt(f"question_maker{suffix}_user")
                .replace("{document}", payload)
                .replace("{prev_questions_str}", self._prev(prev)))
        out = self.chat(self.prompt(f"question_maker{suffix}_system"), user)

        question = out.get("question")
        raw_refs = as_ref_list(out.get("references"))
        if not question or not raw_refs:
            raise ValueError("missing question or references")
        if len(raw_refs) > self.config.max_refs:
            raise ValueError(f"{len(raw_refs)} references exceeds max")

        if approx:
            refs = resolve_approx(corpus, doc_start, tag_indexes, raw_refs, corpus_id)
        else:
            refs = resolve_exact(corpus, raw_refs, corpus_id, self.searcher)

        return {"question": question.strip(), "references": refs,
                "corpus_id": corpus_id, "question_type": "single_hop", "hops": 1}

    def single_hop(self, corpus_id: str, n: int, approx: bool = True,
                   prev: list[str] | None = None) -> list[dict]:
        prev = list(prev or [])
        rows = []
        for i in range(n):
            print(f"[single_hop] {corpus_id} {i + 1}/{n}")
            row = self._attempt(self._single_hop_once, corpus_id, prev, approx)
            if row:
                rows.append(row)
                prev.append(row["question"])
        return rows

    # -- multi hop ----------------------------------------------------------

    def _multi_hop_once(self, passages: list[dict], qtype: str,
                        prev: Sequence[str]) -> dict:
        blocks: list[str] = []
        index: dict[int, tuple[str, int, list[int], int]] = {}

        for p in passages:
            corpus = self.text(p["corpus_id"])
            segment = corpus[p["start"]:p["end"]]
            tagged, tag_indexes = tag_text(segment, self.config.chunk_length)
            base = len(index)
            renumbered = re.sub(
                r"<(start|end)_chunk_(\d+)>",
                lambda m: f"<{m.group(1)}_chunk_{int(m.group(2)) + base}>",
                tagged)
            for local in range(len(tag_indexes) - 1):
                index[base + local] = (p["corpus_id"], p["start"], tag_indexes, local)
            blocks.append(f'[source_id: "{p["corpus_id"]}"] "{renumbered}"')

        user = (self.prompt("multihop_question_maker_user")
                .replace("{passages}", "\n".join(blocks))
                .replace("{question_type}", qtype)
                .replace("{prev_questions_str}", self._prev(prev)))
        out = self.chat(self.prompt("multihop_question_maker_system"), user)

        if not out.get("question"):
            raise ValueError("model declined to produce a question for these passages")

        raw_refs = as_ref_list(out.get("references"))
        if len(raw_refs) < 2:
            raise ValueError("multi-hop question with fewer than 2 references")
        if len(raw_refs) > self.config.max_refs:
            raise ValueError(f"{len(raw_refs)} references exceeds max")

        refs: list[Reference] = []
        origins: set[tuple[str, int]] = set()
        for r in raw_refs:
            try:
                sc, ec = int(r["start_chunk"]), int(r["end_chunk"])
            except (KeyError, TypeError, ValueError):
                raise ValueError(f"reference missing valid chunk indices: {r}")
            if sc not in index or ec not in index:
                raise ValueError(f"chunk index out of range: {sc}-{ec}")
            cid, seg_start, tag_indexes, local_s = index[sc]
            cid_e, seg_start_e, _, local_e = index[ec]
            if cid != cid_e or seg_start != seg_start_e:
                raise ValueError("reference spans two different passages")
            if local_e < local_s:
                raise ValueError(f"end_chunk precedes start_chunk: {sc}-{ec}")
            s = seg_start + tag_indexes[local_s]
            e = seg_start + tag_indexes[local_e + 1]
            refs.append(Reference(self.text(cid)[s:e], s, e, cid))
            origins.add((cid, seg_start))

        # A 'multi-hop' question whose evidence all sits in one passage is a
        # single-hop question wearing a hat — it won't discriminate retrievers.
        if len(origins) < 2:
            raise ValueError("degenerate multi-hop question: all refs in one passage")

        return {"question": out["question"].strip(), "references": refs,
                "corpus_id": refs[0].corpus_id,
                "question_type": out.get("question_type", qtype),
                "hops": int(out.get("hops", len(refs)))}

    def multi_hop(self, passage_sets: list[list[dict]],
                  prev: list[str] | None = None) -> list[dict]:
        prev = list(prev or [])
        rows = []
        for i, passages in enumerate(passage_sets):
            qtype = self.rng.choice(MULTIHOP_TYPES)
            print(f"[multi_hop:{qtype}] set {i + 1}/{len(passage_sets)}")
            row = self._attempt(self._multi_hop_once, passages, qtype, prev)
            if row:
                rows.append(row)
                prev.append(row["question"])
        return rows

    # -- unanswerable -------------------------------------------------------

    def _unanswerable_once(self, corpus_id: str, utype: str, prev: Sequence[str]) -> dict:
        corpus = self.text(corpus_id)
        document, doc_start = self._window(corpus)
        tagged, tag_indexes = tag_text(document, self.config.chunk_length)

        user = (self.prompt("unanswerable_question_maker_user")
                .replace("{document}", tagged)
                .replace("{unanswerable_type}", utype)
                .replace("{prev_questions_str}", self._prev(prev)))
        out = self.chat(self.prompt("unanswerable_question_maker_system"), user)

        question = out.get("question")
        if not question:
            raise ValueError("missing question")

        near_miss = resolve_approx(corpus, doc_start, tag_indexes,
                                   as_ref_list(out.get("near_miss")), corpus_id)
        if not near_miss:
            raise ValueError("no near_miss spans - question is not retrievable")

        return {"question": question.strip(), "references": [],
                "near_miss": near_miss, "corpus_id": corpus_id,
                "question_type": "unanswerable",
                "unanswerable_type": out.get("unanswerable_type", utype),
                "why_unanswerable": out.get("why_unanswerable", ""),
                "expected_behaviour": "abstain"}

    def unanswerable(self, corpus_id: str, n: int,
                     prev: list[str] | None = None) -> list[dict]:
        prev = list(prev or [])
        rows = []
        for i in range(n):
            utype = UNANSWERABLE_TYPES[i % len(UNANSWERABLE_TYPES)]
            print(f"[unanswerable:{utype}] {corpus_id} {i + 1}/{n}")
            row = self._attempt(self._unanswerable_once, corpus_id, utype, prev)
            if row:
                rows.append(row)
                prev.append(row["question"])
        return rows

    # -- per-section generation ---------------------------------------------

    def by_section(self, sections: "Mapping[str, Sequence]",
                   n_single: "int | Mapping[str, int] | None" = None,
                   n_unanswerable: int = 1, sample: int | None = None,
                   kinds: Iterable[str] | None = None,
                   min_chars: int = MIN_SECTION_CHARS,
                   prev: list[str] | None = None) -> list[dict]:
        """Ask about every record instead of sampling random windows.

        Random windows cluster wherever the draw lands, so the study guide
        soaks up most of them by being 20x the size of an exam schedule and
        many records are never asked about at all. This walks the records.

        Two things fall out of it. Gold spans land inside one record by
        construction, so the straddling that gold-snapping exists to repair
        mostly disappears at the source. And coverage is even across kinds.

        The cost: the model sees one record and cannot ask anything needing
        surrounding context. That is correct for single-hop; use multi_hop for
        questions that genuinely need two places at once.

        `n_single` may be an int, a mapping of kind -> count, or None for
        QUESTIONS_PER_KIND. `sample` caps records per corpus — use it for a
        first pass, since every record at full count is thousands of calls
        before you have read a single generated question.
        """
        prev = list(prev or [])
        rows: list[dict] = []
        wanted = set(kinds) if kinds else None

        try:
            for cid, secs in sections.items():
                chosen = [s for s in secs
                          if (s.end - s.start) >= min_chars
                          and (wanted is None or s.kind in wanted)]
                if sample:
                    chosen = chosen[:sample]
                print(f"[by_section] {cid}: {len(chosen)}/{len(secs)} records")

                for i, sec in enumerate(chosen, 1):
                    n = (n_single if isinstance(n_single, int)
                         else questions_for(sec, n_single))
                    self.target(sec.start, sec.end)
                    print(f"[section {i}/{len(chosen)}] {cid} {sec.kind} "
                          f"({sec.end - sec.start} chars) -> {n} questions")

                    rows += self.single_hop(cid, n, prev=prev)
                    prev = [r["question"] for r in rows]
                    if n_unanswerable:
                        # One per record by default: a 236-character exam row
                        # has few genuine gaps, and forcing several produces
                        # absurd questions that test nothing.
                        rows += self.unanswerable(cid, n_unanswerable, prev=prev)
                        prev = [r["question"] for r in rows]
        finally:
            # Leave the generator usable for multi_hop, which must not be
            # pinned to one record.
            self.clear_target()
        return rows

    # -- answer / verification pass -----------------------------------------

    def answer_pass(self, rows: list[dict]) -> list[dict]:
        """Second pass: answer each question from its references ONLY.

        Doubles as a filter — rows judged 'insufficient' had broken gold spans.
        Rows the LLM failed on are kept with sufficiency='error' so that a
        transport failure is distinguishable from a genuinely bad question.
        """
        system = self.prompt("reference_answer_system")
        template = self.prompt("reference_answer_user")
        out_rows = []

        for i, row in enumerate(rows):
            refs = row.get("references") or []
            if not refs:
                out_rows.append(row)
                continue

            block = "\n".join(f'{j + 1}. "{r.content.strip()}"'
                              for j, r in enumerate(refs))
            user = (template.replace("{question}", row["question"])
                            .replace("{references}", block))
            print(f"[answer] {i + 1}/{len(rows)}")
            res = self._attempt(self.chat, system, user)

            row = dict(row)
            if res is None:
                row["sufficiency"] = "error"
            else:
                row["sufficiency"] = res.get("sufficiency", "unknown")
                row["answer"] = res.get("answer")
                row["claims"] = res.get("claims") or []
                row["missing"] = res.get("missing")
            out_rows.append(row)
        return out_rows


# --------------------------------------------------------------------------
# Duplicate removal
# --------------------------------------------------------------------------

def _fold(question: str) -> str:
    """Comparison key: accent-insensitive, case-insensitive, punctuation-free.

    Greek needs the accent fold specifically — «πότε» and «ποτε» are the same
    question typed two ways, and a model asked not to repeat itself will
    happily return one having produced the other.
    """
    import unicodedata
    text = unicodedata.normalize("NFD", question.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^\w\s]", " ", text, flags=re.UNICODE)
    return " ".join(text.split())


def dedupe_rows(rows: Sequence[dict], jaccard: float = 0.85) -> tuple[list[dict], int]:
    """Drop repeated questions. Returns (kept, n_dropped).

    Nothing else in the pipeline does this: `_prev` only *asks* the model not
    to repeat, and it samples 20 previous questions at random, so with
    thousands generated the ones most likely to be duplicated — the others
    drawn from the same record — are usually not even shown.

    Exact folded matches always go. Near-duplicates are caught by token
    overlap within the same record, which is where they cluster: two ways of
    asking for the same exam room point at the same gold span and measure the
    same retrieval twice.
    """
    kept: list[dict] = []
    exact: set[str] = set()
    by_span: dict[tuple, list[set]] = {}
    dropped = 0

    for row in rows:
        key = _fold(row.get("question", ""))
        if not key or key in exact:
            dropped += 1
            continue

        refs = row.get("references") or row.get("near_miss") or []
        span = tuple(sorted((r.corpus_id, r.start_index, r.end_index) for r in refs))
        tokens = set(key.split())
        near = any(len(tokens & prior) / max(1, len(tokens | prior)) >= jaccard
                   for prior in by_span.get(span, []))
        if near:
            dropped += 1
            continue

        exact.add(key)
        by_span.setdefault(span, []).append(tokens)
        kept.append(row)
    return kept, dropped


# --------------------------------------------------------------------------
# Per-section planning
# --------------------------------------------------------------------------

# Tuned so a dense 236-char exam row still supports 3 questions while a
# 180-char staff stub drops well below its kind ceiling of 8. Structured
# records pack far more askable facts per character than prose, so this is
# deliberately generous; the per-kind ceiling is what stops prose overshooting.
CHARS_PER_QUESTION = 60


def questions_for(section, per_kind: "Mapping[str, int] | None" = None,
                  default: int = DEFAULT_PER_SECTION) -> int:
    """Question budget for one record: the kind's ceiling, capped by its length.

    The kind alone is not enough. Staff records run from a 1,500-character
    entry with courses, office hours and a biography down to a ~150-character
    stub that is barely a name and a rank. Asking the kind's budget of 8 from
    the stub cannot produce 8 distinct questions, so it produces near
    duplicates that all point at the same gold span — measuring the same
    retrieval repeatedly rather than adding signal.
    """
    per_kind = per_kind or QUESTIONS_PER_KIND
    budget = per_kind.get(getattr(section, "kind", ""), default)
    chars = max(0, getattr(section, "end", 0) - getattr(section, "start", 0))
    return max(1, min(budget, chars // CHARS_PER_QUESTION))


def plan_by_section(sections: "Mapping[str, Sequence]",
                    n_single: "int | Mapping[str, int] | None" = None,
                    n_unanswerable: int = 1, sample: int | None = None,
                    min_chars: int = MIN_SECTION_CHARS) -> dict:
    """What by_section() would cost, before paying for it."""
    total_sections = total_single = 0
    by_kind: dict[str, list[int]] = {}
    for secs in sections.values():
        chosen = [s for s in secs if (s.end - s.start) >= min_chars]
        if sample:
            chosen = chosen[:sample]
        for s in chosen:
            n = n_single if isinstance(n_single, int) else questions_for(s, n_single)
            by_kind.setdefault(s.kind, []).append(n)
            total_sections += 1
            total_single += n
    return {"sections": total_sections, "single_hop": total_single,
            "unanswerable": total_sections * n_unanswerable,
            "llm_calls_min": total_single + total_sections * n_unanswerable,
            "by_kind": {k: {"sections": len(v), "questions": sum(v)}
                        for k, v in sorted(by_kind.items())}}


# --------------------------------------------------------------------------
# Window boundary snapping
# --------------------------------------------------------------------------

def _snap_forward(text: str, pos: int, slack: int) -> int:
    """Move `pos` forward to the next paragraph break, else sentence end."""
    window = text[pos:pos + slack]
    m = PARA_RE.search(window)
    if m:
        return pos + m.end()
    m = SENT_END_RE.search(window)
    if m:
        return pos + m.end()
    return pos


def _snap_backward(text: str, start: int, end: int, slack: int) -> int:
    """Move `end` back to the last paragraph break, else sentence end."""
    lo = max(start + 1, end - slack)
    window = text[lo:end]
    matches = list(PARA_RE.finditer(window)) or list(SENT_END_RE.finditer(window))
    if matches:
        return lo + matches[-1].end()
    return end


# --------------------------------------------------------------------------
# Cross-document passage selection for multi-hop
# --------------------------------------------------------------------------

def split_sections(text: str, target: int = 1200) -> list[tuple[int, int]]:
    """Split on blank lines, then pack into ~target-sized spans. Offsets only."""
    spans, start = [], 0
    for m in PARA_RE.finditer(text):
        spans.append((start, m.start()))
        start = m.end()
    spans.append((start, len(text)))
    spans = [(s, e) for s, e in spans if e - s > 50]

    packed, cur_s, cur_e = [], None, None
    for s, e in spans:
        if cur_s is None:
            cur_s, cur_e = s, e
        elif e - cur_s <= target:
            cur_e = e
        else:
            packed.append((cur_s, cur_e))
            cur_s, cur_e = s, e
    if cur_s is not None:
        packed.append((cur_s, cur_e))
    return packed


def build_passage_sets(embed_fn, generator: QueryGenerator, n_sets: int,
                       per_set: int = 3, cross_doc_ratio: float = 0.7,
                       seed: int | None = None) -> list[list[dict]]:
    """Pair each seed section with its nearest neighbours in OTHER corpora.

    Random pairing produces forced questions; nearest-neighbour pairing across
    documents produces topically related but physically distant passages, which
    is what actually discriminates chunking strategies.
    """
    import numpy as np

    rng = random.Random(seed if seed is not None else generator.config.seed)
    print("NICE")
    catalogue = []
    for cid in generator.corpora:
        text = generator.text(cid)
        for s, e in split_sections(text):
            catalogue.append({"corpus_id": cid, "start": s, "end": e,
                              "text": text[s:e]})
    if len(catalogue) < per_set:
        raise ValueError(f"only {len(catalogue)} sections available for sets of {per_set}")

    vecs = np.asarray(embed_fn([c["text"] for c in catalogue]), dtype=np.float32)
    vecs /= np.linalg.norm(vecs, axis=1, keepdims=True) + 1e-12
    sim = vecs @ vecs.T
    np.fill_diagonal(sim, -1.0)

    ids = np.array([c["corpus_id"] for c in catalogue])
    same_corpus = ids[:, None] == ids[None, :]

    sets, seen = [], set()
    for _ in range(n_sets * 4):          # oversample; dedupe below
        if len(sets) >= n_sets:
            break
        i = rng.randrange(len(catalogue))
        row = sim[i].copy()
        if rng.random() < cross_doc_ratio:
            row[same_corpus[i]] = -1.0   # force partners from other documents
        order = np.argsort(row)[::-1][:per_set - 1]
        partners = [int(j) for j in order if row[j] > 0]
        if not partners:
            continue

        key = tuple(sorted([i] + partners))
        if key in seen:
            continue
        seen.add(key)

        sets.append([{k: c[k] for k in ("corpus_id", "start", "end")}
                     for c in [catalogue[i]] + [catalogue[j] for j in partners]])

    if len(sets) < n_sets:
        print(f"warning: produced {len(sets)} of {n_sets} requested passage sets")
    return sets


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def to_dataframe(rows: list[dict]) -> pd.DataFrame:
    records = []
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError(f"expected dict rows, got {type(row).__name__}")
        rec = dict(row)
        rec["references"] = json.dumps(
            [asdict(r) for r in row.get("references", [])], ensure_ascii=False)
        if "near_miss" in rec:
            rec["near_miss"] = json.dumps(
                [asdict(r) for r in row["near_miss"]], ensure_ascii=False)
        if "claims" in rec and not isinstance(rec["claims"], str):
            rec["claims"] = json.dumps(rec["claims"], ensure_ascii=False)
        records.append(rec)
    return pd.DataFrame(records)


def write_datasets(rows: list[dict], answerable_csv: str,
                   unanswerable_csv: str, keep_partial: bool = False) -> None:
    """Split answerable from unanswerable and drop rows the answer pass rejected."""
    allowed = {"sufficient"} | ({"partial"} if keep_partial else set())

    answerable, unanswerable, dropped = [], [], 0
    for row in rows:
        if row.get("question_type") == "unanswerable":
            unanswerable.append(row)
        elif "sufficiency" not in row or row["sufficiency"] in allowed:
            answerable.append(row)
        else:
            dropped += 1

    print(f"answerable: {len(answerable)}  unanswerable: {len(unanswerable)}  "
          f"dropped by answer pass: {dropped}")

    for path, subset in ((answerable_csv, answerable), (unanswerable_csv, unanswerable)):
        if not subset:
            continue
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        to_dataframe(subset).to_csv(path, index=False)