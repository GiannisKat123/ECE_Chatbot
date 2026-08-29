"""The sweep: corpora -> questions -> (embed model x chunking strategy) -> scores.

Functions only, no CLI. Call the stages individually when iterating, or
`run_evaluation` to do all of them:

    from llama_index.embeddings.huggingface import HuggingFaceEmbedding
    from rag_eval.run_eval import run_evaluation, default_strategies

    embed_models = {
        "e5-small": HuggingFaceEmbedding(model_name="intfloat/multilingual-e5-small"),
        "e5-large": HuggingFaceEmbedding(model_name="intfloat/multilingual-e5-large"),
    }
    table = run_evaluation("./docs", "./eval_out", embed_models,
                           chat=json_chat, strategies=default_strategies())

Stages are separately cached on disk, because they cost very different amounts.
Parsing is seconds, question generation is minutes of LLM time and money, and
indexing is minutes of GPU per cell. Questions are generated once against the
corpus text and reused for every cell — that is what makes the comparison fair,
since all strategies are then scored on identical gold spans.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Callable, Mapping, Sequence

from rag_eval import scoring
from rag_eval.chunking import Chunk, coverage_report, describe

log = logging.getLogger("rag_eval")


# --------------------------------------------------------------------------
# Stage 1 — documents to corpus text + sections
# --------------------------------------------------------------------------

def build_corpora(docs_dir: str | Path,
                  out_dir: str | Path) -> tuple[dict[str, str], dict[str, list]]:
    """Parse every document, serialise per source file, keep record offsets.

    Grouped by source_file rather than one global corpus so `corpus_id` stays
    meaningful in gold spans and a single document can be re-parsed without
    shifting offsets in the others.
    """
    from doc_parsing import registry
    from rag_eval.corpus import write_corpus

    records = registry.cross_link(registry.load_dir(str(docs_dir)))
    by_source: dict[str, list] = {}
    for rec in records:
        by_source.setdefault(rec.source_file or "unknown", []).append(rec)

    corpora, sections = {}, {}
    for source, recs in sorted(by_source.items()):
        cid = Path(source).stem
        path, secs = write_corpus(recs, cid, out_dir)
        corpora[cid], sections[cid] = str(path), secs
        log.info("%s: %d records -> %s", cid, len(recs), path)
    return corpora, sections


def load_corpora_text(corpora: Mapping[str, str]) -> dict[str, str]:
    return {cid: Path(p).read_text(encoding="utf-8") for cid, p in corpora.items()}


# --------------------------------------------------------------------------
# Stage 2 — questions (generated once, reused by every cell)
# --------------------------------------------------------------------------

def exact_searcher(corpus: str, text: str):
    """resolve_exact's lookup: exact substring, or None."""
    i = corpus.find(text)
    return (text, i, i + len(text)) if i != -1 else None


def build_questions(corpora: Mapping[str, str], out_dir: str | Path, chat,
                    embed_fn, sections: Mapping[str, Sequence],
                    n_single: "int | Mapping[str, int] | None" = None,
                    n_unanswerable: int = 1, n_multi: int = 15,
                    sample: int | None = None, kinds: Sequence[str] | None = None,
                    prompts_dir: str = "prompts", seed: int = 0,
                    min_dominance: float = 0.5, dedupe_jaccard: float = 0.85,
                    embed_tag: str = "", cache_dir: str | Path | None = None,
                    keep_partial: bool = True, snap_multi_hop: bool = False,
                    force: bool = False) -> tuple[Path, Path]:
    """Generate the question set once. Returns (answerable, unanswerable) paths.

    `chat` is a callable (system, user) -> dict; pass your json_chat. It is a
    required argument rather than being pulled from settings, because question
    generation wants a different temperature than the answer pass and the
    caller is the only one who knows which model should do it.

    `sections` is required, not optional. Questions are generated per record
    via by_section rather than from random windows: random draws cluster
    wherever they land, so the study guide absorbs most of them by being 20x
    the size of an exam schedule while many records are never asked about.
    Per-record generation also puts gold spans inside one record by
    construction, which is the problem the snapping pass exists to repair.

    `n_single` is PER RECORD, not per corpus — None uses QUESTIONS_PER_KIND,
    which scales the count to how many facts a record actually holds. Use
    `sample` for a first pass; the full corpus at full count is thousands of
    calls before you have read a single generated question.
    """
    from query_generation import (Config, QueryGenerator, build_passage_sets,
                                  dedupe_rows, plan_by_section, write_datasets)

    out_dir = Path(out_dir)
    answerable = out_dir / "answerable.csv"
    unanswerable = out_dir / "unanswerable.csv"
    if answerable.exists() and not force:
        log.info("reusing %s", answerable)
        return answerable, unanswerable

    budget = plan_by_section(sections, n_single, n_unanswerable, sample)
    log.info("plan: %d records -> %d single-hop + %d unanswerable + %d multi-hop "
             "= ~%d LLM calls (plus one answer pass each)",
             budget["sections"], budget["single_hop"], budget["unanswerable"],
             n_multi, budget["llm_calls_min"] + n_multi)

    gen = QueryGenerator(chat, dict(corpora), prompts_dir,
                         searcher=exact_searcher, config=Config(seed=seed))

    rows = gen.by_section(sections, n_single=n_single,
                          n_unanswerable=n_unanswerable, sample=sample, kinds=kinds)
    log.info("by_section produced %d rows", len(rows))

    prev = [r["question"] for r in rows]
    # embed_tag keys the passage-embedding cache. Set it whenever you change
    # which model does the pairing, or a warm cache will hand back vectors
    # from the previous one.
    rows += gen.multi_hop(
        build_passage_sets(embed_fn, gen, n_sets=n_multi,
                           cache_dir=cache_dir or (out_dir / "cache"),
                           embed_tag=embed_tag),
        prev=prev)
    log.info("after multi-hop: %d rows", len(rows))
    _summarise(rows, "generated")

    # Before the answer pass, not after: an answer pass on a question about to
    # be discarded is a wasted LLM call. Duplicates arise because _prev shows
    # the model 20 randomly sampled previous questions, which under
    # per-section generation rarely includes the others drawn from the same
    # record moments earlier — exactly the ones most likely to be repeated.
    rows, n_dupes = dedupe_rows(rows, jaccard=dedupe_jaccard)
    if n_dupes:
        log.info("removed %d duplicate questions", n_dupes)

    # Cheap now that generation is per record, but not free: it still catches
    # multi-hop spans, which are cut from packed ~1200-char passages and can
    # straddle, and any record short enough that the tagger overshot its end.
    from rag_eval.gold import snap_rows, straddle_report
    corpora_text = load_corpora_text(corpora)
    before = straddle_report(rows, sections)
    rows, stats = snap_rows(rows, sections, corpora_text, min_dominance,
                            skip_multi_hop=not snap_multi_hop)
    after = straddle_report(rows, sections)
    log.info("references crossing a record boundary: %.1f%% -> %.1f%%",
             100 * before["rate"], 100 * after["rate"])

    rows = gen.answer_pass(rows)
    _summarise(rows, "after answer pass")
    # keep_partial defaults True here, unlike write_datasets' own default. A
    # multi-hop question whose answer pass settled one hop and flagged the
    # other as missing is judged 'partial', and discarding those removes the
    # category the sweep most needs — the questions that require two places at
    # once are exactly what discriminates chunking strategies.
    write_datasets(rows, str(answerable), str(unanswerable),
                   keep_partial=keep_partial)
    return answerable, unanswerable


def _summarise(rows: Sequence[dict], label: str) -> None:
    """One line per stage, plus sufficiency broken down BY question type.

    The aggregate hides the failure that matters. A run can report 45% dropped
    and look like a uniform quality problem while in fact every multi-hop
    question was discarded and the single-hop ones were mostly fine — a whole
    category silently vanishing from the dataset. Per-type reporting makes that
    visible in the log instead of at analysis time.
    """
    from collections import Counter
    kinds = Counter(r.get("question_type", "?") for r in rows)
    log.info("%s: %d rows  %s", label, len(rows), dict(kinds))

    scored = [r for r in rows if "sufficiency" in r]
    if not scored:
        return
    by_type: dict[str, Counter] = {}
    for r in scored:
        by_type.setdefault(r.get("question_type", "?"), Counter())[r["sufficiency"]] += 1
    for qtype, counts in sorted(by_type.items()):
        total = sum(counts.values())
        good = counts.get("sufficient", 0)
        log.info("    %-16s %d/%d sufficient  %s", qtype, good, total, dict(counts))
        if total and good == 0:
            log.warning("    %s: EVERY question was rejected — inspect before "
                        "trusting the dataset", qtype)


def sample_questions(rows: Sequence[dict], corpora_text: Mapping[str, str],
                     n: int = 5) -> None:
    """Print questions next to the corpus text their gold spans point at.

    The one check worth doing by hand before committing to a full run: a
    question that reads well but whose span does not contain the answer will
    silently depress every cell of the sweep.
    """
    for row in list(rows)[:n]:
        print(f"\n[{row.get('question_type')}] {row['question']}")
        for ref in (row.get("references") or []) + (row.get("near_miss") or []):
            body = corpora_text[ref.corpus_id][ref.start_index:ref.end_index]
            print(f"    -> {ref.corpus_id}[{ref.start_index}:{ref.end_index}] "
                  f"{body[:140]!r}")


# --------------------------------------------------------------------------
# Stage 3 — one cell of the sweep
# --------------------------------------------------------------------------

def span_of(node_with_score) -> scoring.Span | None:
    meta = getattr(node_with_score, "node", node_with_score).metadata or {}
    if "start_index" not in meta or "corpus_id" not in meta:
        return None
    return scoring.Span(str(meta["corpus_id"]), int(meta["start_index"]),
                        int(meta["end_index"]))


def build_cell_index(corpora_text: Mapping[str, str], sections: Mapping[str, list],
                     strategy, embed_model) -> tuple[object, list, dict]:
    """Chunk and index once for a given (strategy, embedding model).

    Separated from evaluation because the index does not depend on the
    retrieval pipeline: every pipeline in the sweep reads this same index, so
    building it per pipeline would multiply the most expensive stage by the
    size of an axis it has nothing to do with.
    """
    from rag_eval.indexing import build_index, chunks_to_nodes

    all_chunks: list[Chunk] = []
    cov = {}
    for cid, text in corpora_text.items():
        chunks = strategy(text, cid, sections[cid])
        cov[cid] = coverage_report(chunks, text)
        all_chunks.extend(chunks)

    nodes = chunks_to_nodes(all_chunks, dict(corpora_text), dict(sections))
    diag = {"n_chunks": sum(c["n_chunks"] for c in cov.values()),
            "min_coverage": min((c["coverage"] for c in cov.values()), default=1.0),
            "per_corpus": cov}
    return build_index(nodes, embed_model), nodes, diag


def evaluate(retriever: Callable, questions: Sequence[dict], top_k: int = 8,
             min_overlap: float = 0.5,
             abstain_threshold: float = 0.0) -> list[dict]:
    """Score one retriever over the question set."""
    rows = []
    for q in questions:
        hits = retriever(q["question"], top_k)
        if q.get("question_type") == "unanswerable":
            row = {"question_type": "unanswerable",
                   **scoring.score_unanswerable([h.score or 0.0 for h in hits],
                                                abstain_threshold)}
        else:
            spans = [s for s in (span_of(h) for h in hits) if s]
            row = {"question_type": q.get("question_type", "single_hop"),
                   **scoring.score_question(q["gold"], spans, k=top_k,
                                            min_overlap=min_overlap)}
        row["hops"] = q.get("hops")
        rows.append(row)

    return rows


# --------------------------------------------------------------------------
# Stage 4 — the sweep
# --------------------------------------------------------------------------

def sweep(corpora_text: Mapping[str, str], sections: Mapping[str, list],
          questions: Sequence[dict], embed_models: Mapping[str, object],
          strategies: Sequence, pipelines: Sequence, rerank_fn=None,
          expander=None, out_dir: str | Path = "eval_out", top_k: int = 8,
          today=None, **eval_kwargs) -> list[dict]:
    """Every (embedding model, strategy, pipeline) cell. Written incrementally.

    Looped so the index is the outer cost and pipelines the inner: chunk and
    embed once per (embedding, strategy), then run every pipeline against that
    one index. A 2x6x6 sweep costs 12 index builds, not 72.

    Results are written after each cell rather than at the end — a sweep is
    long enough that losing it to a failure in the last cell is a real cost,
    and a partial table is still worth reading. One failing cell is logged and
    skipped rather than aborting the run.
    """
    from rag_eval.pipelines import make_factory

    results, diagnostics = {}, {}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    for embed_name, embed_model in embed_models.items():
        for strategy in strategies:
            sname = describe(strategy)
            try:
                index, nodes, diag = build_cell_index(
                    corpora_text, sections, strategy, embed_model)
            except Exception as exc:
                log.error("index %s x %s failed: %s", embed_name, sname, exc)
                continue
            log.info("%s x %s: %d chunks, min coverage %.3f",
                     embed_name, sname, diag["n_chunks"], diag["min_coverage"])
            diagnostics[f"{embed_name}|{sname}"] = diag

            for spec in pipelines:
                key = (embed_name, sname, spec.name)
                try:
                    factory = make_factory(spec, rerank_fn, expander, today)
                    rows = evaluate(factory(index, nodes), questions, top_k,
                                    **eval_kwargs)
                except Exception as exc:
                    log.error("cell %s failed: %s", key, exc)
                    continue
                results[key] = rows

                table = scoring.sweep_table(results)
                (out / "sweep.json").write_text(
                    json.dumps({"table": table, "diagnostics": diagnostics},
                               ensure_ascii=False, indent=1), encoding="utf-8")
            print(scoring.format_table(scoring.sweep_table(results)))

    for key, rows in results.items():
        name = "_".join(key).replace("/", "-").replace("+", "-")
        (out / f"detail_{name}.json").write_text(
            json.dumps(scoring.aggregate(rows, group_by="question_type"),
                       ensure_ascii=False, indent=1), encoding="utf-8")
    return scoring.sweep_table(results)


# --------------------------------------------------------------------------
# Defaults and composition
# --------------------------------------------------------------------------

def default_strategies() -> list:
    """A spread that isolates one variable at a time.

    structural is the baseline the others must beat; the *_prose variants hold
    atomic records whole and differ only in how they split long prose;
    char_900_all is the control that splits everything, so the atomic-kinds
    decision is measured rather than assumed.
    """
    from chunkers import (CharacterChunker, RecursiveCharacterChunker,
                          SentenceChunker, TokenChunker)
    from rag_eval.chunking import (make_small_to_parent, make_split_all,
                                   make_split_prose, structural)

    return [
        structural,
        make_split_prose(RecursiveCharacterChunker(900, 150), "recursive_900_prose"),
        make_split_prose(TokenChunker(256, 32), "token_256_prose"),
        make_split_prose(SentenceChunker(3), "sentence_3_prose"),
        make_split_all(CharacterChunker(900, 150), "char_900_all"),
        make_small_to_parent(SentenceChunker(2), "small_to_parent"),
    ]


def embedding_fn(embed_model) -> Callable[[Sequence[str]], list[list[float]]]:
    """Adapter for build_passage_sets, which wants a plain embed callable."""
    return lambda texts: embed_model.get_text_embedding_batch(list(texts))


def run_evaluation(docs_dir: str | Path, out_dir: str | Path,
                   embed_models: Mapping[str, object], chat,
                   strategies: Sequence | None = None,
                   pipelines: Sequence | None = None, rerank_fn=None,
                   top_k: int = 8, prompts_dir: str = "prompts",
                   n_variants: int = 3, today=None,
                   n_single: "int | Mapping[str, int] | None" = None,
                   n_unanswerable: int = 1, n_multi: int = 15,
                   sample: int | None = None, passage_embed_fn: Callable | None = None,
                   passage_embed_tag: str = "",
                   regenerate_questions: bool = False, **eval_kwargs) -> list[dict]:
    """All stages. Returns the sweep table.

    Questions are embedded with the first model in `embed_models`, since
    build_passage_sets only uses embeddings to pair topically related passages
    — that pairing does not need to match the model under test, and varying it
    per cell would give each cell a different question set.

    Query expansion is warmed before the sweep starts, so every multi-query
    cell sees identical variants and the LLM cost is paid once and visibly.

    `passage_embed_fn` overrides which model pairs passages for multi-hop
    generation. It defaults to the first model under test, but it does not
    have to be one of them — pairing happens once, before any cell runs, and
    only decides which passages get combined into a question. A hosted model
    is a reasonable choice here precisely because it avoids loading local
    weights for a step that is not being measured.
    """
    from rag_eval.indexing import load_questions
    from rag_eval.pipelines import build_expander, default_pipelines

    corpora, sections = build_corpora(docs_dir, Path(out_dir) / "corpora")
    corpora_text = load_corpora_text(corpora)

    if passage_embed_fn is None:
        first_name = next(iter(embed_models))
        passage_embed_fn = embedding_fn(embed_models[first_name])
        passage_embed_tag = passage_embed_tag or first_name

    answerable, unanswerable = build_questions(
        corpora, out_dir, chat=chat, embed_fn=passage_embed_fn,
        sections=sections, n_single=n_single, n_unanswerable=n_unanswerable,
        n_multi=n_multi, sample=sample, prompts_dir=prompts_dir,
        embed_tag=passage_embed_tag, force=regenerate_questions)
    questions = load_questions(answerable, unanswerable)

    pipelines = list(pipelines if pipelines is not None
                     else default_pipelines(include_multi_query=chat is not None))
    expander = build_expander(chat, n_variants) if any(p.multi_query for p in pipelines) else None
    if expander is not None:
        expander.warm([q["question"] for q in questions])

    return sweep(corpora_text, sections, questions, embed_models,
                 strategies if strategies is not None else default_strategies(),
                 pipelines, rerank_fn, expander, out_dir, top_k, today,
                 **eval_kwargs)


# --------------------------------------------------------------------------
# Staged sweep
# --------------------------------------------------------------------------

def staged_sweep(corpora_text: Mapping[str, str], sections: Mapping[str, list],
                 questions: Sequence[dict], embed_models: Mapping[str, object],
                 strategies: Sequence, pipelines: Sequence, rerank_fn=None,
                 expander=None, out_dir: str | Path = "eval_out", top_k: int = 8,
                 probe_model: str | None = None, keep_strategies: int = 6,
                 metric: str = "recall", today=None, **eval_kwargs) -> dict:
    """Three stages instead of the full product. Returns each stage's table.

    The full grid is a trap at this size: 68 strategies x 5 embedding models x 6
    pipelines is 340 index builds and 2040 evaluated cells, and almost all of it
    is spent distinguishing chunkers that a single cheap embedding model already
    ranks the same way.

        A. every strategy, one probe embedding, vector-only   -> ~68 cells
        B. the best `keep_strategies`, every embedding        -> ~30 cells
        C. the single best (embedding, strategy), every pipeline -> ~6 cells

    Roughly 100 index builds instead of 340, and the ordering is the point:
    chunking is compared under a fixed retriever, then the retriever is varied
    only where it can change a decision.

    The assumption worth knowing you are making: that strategy ranking is stable
    across embedding models. Stage B tests it — if the winner under the probe
    model is not in the top few under the others, the assumption failed and the
    full grid is warranted.
    """
    from rag_eval.pipelines import PipelineSpec

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    probe_model = probe_model or next(iter(embed_models))
    vector_only = [PipelineSpec("vector")]
    tables = {}

    log.info("stage A: %d strategies x 1 embedding (%s) x vector-only",
             len(strategies), probe_model)
    tables["A"] = sweep(corpora_text, sections, questions,
                        {probe_model: embed_models[probe_model]}, strategies,
                        vector_only, rerank_fn, expander, out / "stage_a", top_k,
                        today, **eval_kwargs)

    ranked = sorted(tables["A"], key=lambda r: -(r.get(metric) or 0))
    winners = [r["strategy"] for r in ranked[:keep_strategies]]
    by_name = {describe(s): s for s in strategies}
    short = [by_name[n] for n in winners if n in by_name]
    log.info("stage A winners by %s: %s", metric, winners)

    log.info("stage B: %d strategies x %d embeddings x vector-only",
             len(short), len(embed_models))
    tables["B"] = sweep(corpora_text, sections, questions, embed_models, short,
                        vector_only, rerank_fn, expander, out / "stage_b", top_k,
                        today, **eval_kwargs)

    best = max(tables["B"], key=lambda r: (r.get(metric) or 0))
    log.info("stage B winner: %s x %s (%s=%.3f)",
             best["embed_model"], best["strategy"], metric, best.get(metric) or 0)

    log.info("stage C: best cell x %d pipelines", len(pipelines))
    tables["C"] = sweep(corpora_text, sections, questions,
                        {best["embed_model"]: embed_models[best["embed_model"]]},
                        [by_name[best["strategy"]]], pipelines, rerank_fn, expander,
                        out / "stage_c", top_k, today, **eval_kwargs)

    (out / "staged.json").write_text(
        json.dumps({k: v for k, v in tables.items()}, ensure_ascii=False, indent=1),
        encoding="utf-8")
    return tables