"""
The bridge between the database and the retrieval layer.

This is the only module that knows about both. `funcs.py` calls it and holds
the transaction; `rag/` below it knows nothing about documents or sessions.

Rebuilt against the call sites in funcs.py, which fix the public surface:

    build_nodes(chunks, document_id, index_name, document_name) -> list[TextNode]
    build_document_index(document_id, nodes)                    -> list[str]
    delete_document_nodes(document_id, node_ids=None)           -> int
    index_exists(document_id)                                   -> bool
    invalidate()                                                -> None
    answer(session, question, answer_template, normalize_template,
           history, where, top_n, department_url)               -> dict
"""

from __future__ import annotations

from datetime import date

import logging
from typing import Any, Iterator
from uuid import UUID

from llama_index.core.schema import MetadataMode, NodeWithScore, QueryBundle, TextNode, NodeRelationship, RelatedNodeInfo
from core.rag_architecture import QueryHints

from database.config.config import settings
from database.entities.document import Document, DocumentStatus
from funcs import (aggregation, conflicts, doc_router, identifiers,
                   missing_entity, privacy, structured, table_fields)
from funcs.chunk_creation import Chunk
from funcs.rag import store, load_models as models

log = logging.getLogger(__name__)

_JSON_SAFE = (str, int, float, bool)

# Metadata the LLM may see in a passage header. Everything else is available
# for filtering but costs context window without helping the answer.
LLM_VISIBLE = {
    "pages", "section", "url", "source_url", "document_link", "title", "person",
    "course_code", "course_title", "course", "date", "day",
    "time", "room", "semester", "examiners",
    # Ομάδα Α/Β, and the list of fields the source left blank. Both are things
    # the answer has to state rather than infer -- see metadata_schema.
    "group", "fields_empty", "teaching_status", "content_type",
    "subject_area", "directs_lab", "research_interests", "education",
    "session_type", "period",
}

# Metadata the EMBEDDING may see, prepended to the chunk text.
#
# `title`, `page_title` and `url` were excluded, which is right for a
# guide_section -- `section` carries the heading. It is wrong for a webpage
# record: those have no `section`, and their body is a list of filenames and
# dates. The only place the word "Ανακοινώσεις" appears is the title and the
# URL slug, so excluding both left the announcements page embedded as noise and
# unreachable by a question that names it.
EMBED_VISIBLE = {
    "section", "kind", "course", "course_title",
    "title", "page_title", "url",
}


# ---------------------------------------------------------------------------
# indexing
# ---------------------------------------------------------------------------

def _clean_metadata(raw: dict) -> dict:
    """
    Reduce metadata to JSON scalars.

    Vector stores reject nested structures, and a list that survives to the
    docstore comes back as a string anyway -- doing it here means the same
    value is seen at index time and at query time, which is what metadata
    filters depend on.
    """
    out: dict = {}
    for key, value in (raw or {}).items():
        if value is None or value == "" or value == []:
            continue
        if isinstance(value, _JSON_SAFE):
            out[key] = value
        elif isinstance(value, (list, tuple)):
            out[key] = ", ".join(str(x) for x in value if x is not None)
        else:
            out[key] = str(value)
    return out


def build_nodes(
    chunks: list[Chunk],
    document_id: UUID,
    index_name: str,
    document_name: str,
) -> list[TextNode]:
    """
    Turn chunks into indexable nodes.

    Two things happen here that cannot happen anywhere else:

    * Identifier folding. A course code typed with Greek capitals and the same
      code typed with Latin ones are different strings to every tokenizer, so
      both the indexed text and the query are folded to one spelling. Skip it
      on either side and the exact-match leg silently never fires.
    * Provenance. document_id is what deletion and the selected-documents
      filter work on; without it on every node, removing a document leaves its
      vectors behind and they keep getting retrieved.
    """
    nodes: list[TextNode] = []

    for position, chunk in enumerate(chunks):
        metadata = _clean_metadata(chunk.metadata)
        metadata.update({
            "document_id": str(document_id),
            "source_document_id": str(document_id),
            "document_name": document_name,
            "source": index_name,
            "chunk_index": position,
        })

        # embed_text() prepends the heading stack and page range, which is what
        # makes a bare table row retrievable. The folded form is what gets
        # embedded and BM25-indexed; chunk.text stays intact in the database.
        text = identifiers.fold(chunk.embed_text())

        node = TextNode(
            text=text,
            id_=f"{document_id}:{position}",
            metadata=metadata,
        )
        
        node.relationships[NodeRelationship.SOURCE] = RelatedNodeInfo(
            node_id=str(document_id)
        )
        
        # Everything not in LLM_VISIBLE stays queryable but out of the prompt.
        node.excluded_llm_metadata_keys = [
            k for k in metadata if k not in LLM_VISIBLE
        ]
        # The embedding should see the heading context, not the bookkeeping.
        node.excluded_embed_metadata_keys = [
            k for k in metadata if k not in EMBED_VISIBLE
        ]
        nodes.append(node)

    return nodes


def build_document_index(document_id: UUID, nodes: list[TextNode]) -> list[str]:
    """
    Replace this document's nodes in the corpus index.

    Delete-then-insert rather than insert-alone: reindexing a document that is
    already present would otherwise leave the previous generation of vectors
    in place, and both generations would be retrieved. That failure is silent
    and compounds on every reindex.
    """
    store.delete_by_document(document_id)
    return store.add_nodes(nodes)


def delete_document_nodes(
    document_id: UUID,
    node_ids: list[str] | None = None,
) -> int:
    """
    Remove a document's vectors.

    `node_ids` comes from DocumentChunk.node_id and is the precise path. The
    metadata sweep is the fallback for when the database and the index have
    drifted -- which is exactly the case a delete needs to survive.
    """
    removed = 0
    if node_ids:
        removed = store.delete_nodes(node_ids)
    # Always sweep: node_ids can be incomplete after a failed ingest, and a
    # leftover vector is retrieved forever.
    removed += store.delete_by_document(document_id)
    return removed


def index_exists(document_id: UUID | str) -> bool:
    """True if any indexed node belongs to the given document."""
    target = str(document_id)
    return any(
        (node.metadata or {}).get("document_id") == target
        for node in store.all_nodes()
    )


def invalidate() -> None:
    """Rules or config changed; drop the cached retriever."""
    store.invalidate()


# ---------------------------------------------------------------------------
# retrieval
# ---------------------------------------------------------------------------

def _allowed_documents(session) -> dict[str, str]:
    """
    document_id -> name, for documents the admin has selected and that
    finished indexing.

    Deselecting a document has to take effect at query time rather than by
    reindexing: it is a scope toggle in the playground, and rebuilding the
    corpus on every toggle would make it unusable.
    """
    rows = (
        session.query(Document.id, Document.name)
        .filter(
            Document.selected.is_(True),
            Document.status == DocumentStatus.READY.value,
        )
        .all()
    )
    return {str(doc_id): name for doc_id, name in rows}


def _matches(node: TextNode, where: dict | None) -> bool:
    """Exact-match metadata filter, compared as strings."""
    if not where:
        return True
    metadata = node.metadata or {}
    for key, expected in where.items():
        if str(metadata.get(key, "")).casefold() != str(expected).casefold():
            return False
    return True


def _retrieval_rules(session):
    """
    The stored ruleset, and the cache key identifying everything the retriever
    is built from.

    The ruleset's updated_on covers an admin editing the rules; the node count
    covers an ingest. Both change the retriever and neither is visible to it
    otherwise.

    FIX: this used to return the key alone, and the parsed RuleSet was never
    built at all outside request validation -- so the cached retriever was
    correctly invalidated whenever the rules changed, and then rebuilt
    identically. The ruleset is loaded here and handed to the retriever.

    A ruleset that no longer compiles must not take retrieval down: an admin
    can save one through the API today and a later code change can narrow what
    parse() accepts. An unparseable ruleset logs and degrades to no rules,
    which is the behaviour every deployment had until now anyway.
    """
    from database.daos.retrieval_config_dao import RetrievalConfigDao
    from funcs import rules as rules_mod

    stored = RetrievalConfigDao().fetchConfig(session)
    stamp = stored.updated_on.isoformat() if stored.updated_on else "new"
    key = f"{stamp}|{len(store.all_nodes())}"

    try:
        ruleset = rules_mod.parse(stored.rules)
    except rules_mod.RuleError:
        log.exception("Stored ruleset does not compile; retrieving without rules")
        ruleset = rules_mod.parse(None)

    return ruleset, key


def _cache_key(session) -> str:
    """Backwards-compatible shim for callers that only want the key."""
    return _retrieval_rules(session)[1]


def _pipeline(hybrid, scoped_rerank, limit):
    """
    Assemble the retriever named by settings.RETRIEVAL_MODE.

    Built per query rather than cached: only the hybrid retriever underneath
    is expensive, and that one is cached in store.get_retriever. The wrappers
    are cheap objects holding a reference to it.
    """
    mode = settings.RETRIEVAL_MODE

    if mode in ('multi_query', 'graph'):
        from core.multi_query_rag_architecture import (
            LLMQueryExpander,
            MultiQueryRetriever,
            build_graph,
        )

        expander = LLMQueryExpander(models.json_chat, settings.QUERY_VARIANTS)
        if mode == 'graph':
            return 'graph', build_graph(hybrid, scoped_rerank, expander, limit)
        return 'multi', MultiQueryRetriever(hybrid, scoped_rerank, expander, limit)

    # 'vector' and 'hybrid' both go through HybridRetriever; the difference is
    # handled below, because turning BM25 off means not calling it rather than
    # building a different object.
    return mode, hybrid


def retrieve(
    session,
    question: str,
    where: dict | None = None,
    top_n: int | None = None,
    raw_question: str | None = None,
) -> list[NodeWithScore]:
    """
    Retrieve for one question, in the shape settings.RETRIEVAL_MODE selects.
 
    Two things hold across every mode:
 
    * Document scoping runs BEFORE retrieval, inside the retriever, as
      metadata filters on the vector store and as a pre-filtered corpus for
      BM25 and the kind pools. It used to run in the rerank callback, on a
      list that had already been cut to POOL_SIZE -- so a deselected document
      occupied pool slots, pushed valid passages out, and what reached the
      reranker was whatever happened to survive. With one document selected
      out of many, that was frequently a single node.
    * The reranker scores against what the user actually typed. The folded and
      condensed forms are retrieval artefacts, and a cross-encoder reads them
      as slightly wrong Greek.
    """
    allowed = _allowed_documents(session)
    log.debug("Selected documents in scope: %s", sorted(allowed))
    if not allowed:
        log.info("No selected, ready documents -- nothing to retrieve")
        return []
 
    # Narrow to the documents whose DESCRIPTION suggests they could answer this
    # question. Returns None whenever it is unsure, and None means "keep
    # everything": a wrong exclusion here is invisible and total.
    if settings.ROUTE_BY_DESCRIPTION:
        chosen = doc_router.choose(session, raw_question or question, allowed)
        if chosen:
            allowed = {k: v for k, v in allowed.items() if k in chosen}
            log.debug("Doc router kept: %s", sorted(allowed))
 
    limit = top_n or settings.TOP_K
    target = raw_question or question
    ruleset, cache_key = _retrieval_rules(session)
    hybrid = store.get_retriever(cache_key, rules=ruleset)
 
    doc_ids = list(allowed)
 
    # The selected documents and the indexed ones must be the same generation.
    # A reingest mints a new Document.id while the previous generation of nodes
    # can still be in the store, and then EVERY scoped retrieval matches
    # nothing -- which looks exactly like a broken filter.
    indexed = {str((n.metadata or {}).get("document_id")) for n in hybrid.all_nodes}
    log.debug("[indexing] selected=%s", doc_ids)
    missing = [d for d in doc_ids if d not in indexed]
    if missing:
        # The database and the index hold different generations of these
        # documents. Every scoped retrieval for them matches nothing, which
        # is indistinguishable from a broken filter unless it is said out
        # loud. Reindex them.
        log.warning("Selected documents absent from the index: %s "
                    "(indexed: %s)", missing, sorted(indexed))
 
    def scoped_rerank(nodes, _query, n):
        """
        Rerank only.
 
        No document or `where` filtering here any more: retrieve_with_hints was
        given the scope, so nothing out of scope can reach this point.
        """
        log.debug("[rerank] in=%d n=%d enabled=%s pool=%d", len(nodes), n,
                  settings.RERANK_ENABLED, settings.POOL_SIZE)
        if not nodes:
            return []
 
        ceiling = max(settings.POOL_SIZE, n)
        keep = list(nodes[:ceiling])
 
        if not settings.RERANK_ENABLED:
            result = keep[:n]
            log.debug("[rerank] disabled -> top-n out=%d", len(result))
            return result
 
        result = models.rerank(keep, target, n)
        log.debug("[rerank] out=%d", len(result))
        return result
 
    mode, pipeline = _pipeline(hybrid, scoped_rerank, limit)
 
    # Two folds, and they are different things. identifiers.fold handles the
    # patterns hard-coded for this corpus; rule_engine.fold_query handles the
    # ones an admin configured.
    from funcs.rag import rule_engine
    folded = QueryBundle(rule_engine.fold_query(ruleset,
                                                identifiers.fold(question)))
 
    log.info(
        "retrieve mode=%s docs=%d/%d top_n=%d where=%s",
        mode, len(allowed), len(_allowed_documents(session)), limit,
        sorted(where) if where else "-",
    )
 
    if mode == 'graph':
        # The compiled graph folds each variant itself, so it takes the raw
        # question. Its state key is 'query'.
        state = pipeline.invoke({
            "query": question,
            "doc_ids": doc_ids,
            "where": where or {},
        })
        log.debug("graph: %d reranked", len(state.get("reranked") or []))
        return state.get("reranked") or []
 
    if mode == 'multi':
        # ONE call, held in a variable. Each invocation runs the entire
        # pipeline -- an LLM expansion call, one retrieval per variant, and a
        # cross-encoder pass -- so calling it twice (easy to do accidentally
        # when adding a debug line) doubles the latency and the token spend of
        # every query, and the two runs disagree because expansion is not
        # deterministic.
        result = pipeline.retrieve(question, force_expand=True,
                                   allowed_docs=allowed, where=where)
        log.info(
            "multi_query: %d variants -> %d fused -> %d reranked",
            len(result.variants), len(result.fused), len(result.reranked),
        )
        return result.reranked
 
    hints = QueryHints.infer(folded.query_str, hybrid.today)
 
    if mode == 'vector':
        # Dense only: skip BM25 and the per-kind pools entirely. The scope goes
        # to the vector retriever as metadata filters.
        hits = hybrid.vector(hints, doc_ids, where).retrieve(folded)
    else:
        hits = hybrid.retrieve_with_hints(folded, hints,
                                          doc_ids=doc_ids, where=where)
 
    return scoped_rerank(hits, question, limit)

# ---------------------------------------------------------------------------
# answering
# ---------------------------------------------------------------------------

def render(template: str, **values: str) -> str:
    """
    Fill a stored prompt template.

    str.format is not usable here: the prompts contain literal JSON braces and
    Greek text with braces, and an admin-edited template with an unbalanced
    one would raise mid-request. Replacement is literal and total.
    """
    out = template
    for key, value in values.items():
        out = out.replace("{" + key + "}", value or "")
    return out


# How many prior turns the condense step sees. Two exchanges is what a
# follow-up actually depends on ("who teaches it?" refers to the turn before,
# occasionally two back). More is not better: a long history gives the model
# room to drag stale topics into the rewritten question, and every carried-over
# noun is a term that biases retrieval away from what was just asked.
HISTORY_TURNS = 4

# A prior answer is only there to identify what a pronoun points at. The whole
# thing is often several hundred words of exam timetable, which would dominate
# the condense prompt and invite the model to rewrite toward the answer rather
# than the question.
MAX_HISTORY_CHARS = 400


def format_history(history: list[dict] | None) -> str:
    """
    Render recent turns for the condense prompt.

    Empty history renders as a placeholder rather than an empty string: a bare
    "CONVERSATION HISTORY\n\nNew question:" reads to the model like history it
    failed to receive, and some models respond by inventing context.
    """
    if not history:
        return "(καμία προηγούμενη ερώτηση / no previous turns)"

    lines = []
    for turn in history[-HISTORY_TURNS:]:
        role = turn.get("role", "user")
        text = " ".join((turn.get("text") or "").split())
        if not text:
            continue
        if role == "assistant" and len(text) > MAX_HISTORY_CHARS:
            text = text[:MAX_HISTORY_CHARS] + "…"
        lines.append(f"{'Απάντηση' if role == 'assistant' else 'Ερώτηση'}: {text}")

    return "\n".join(lines) or "(καμία προηγούμενη ερώτηση / no previous turns)"


def normalize(
    question: str,
    template: str | None,
    history: list[dict] | None = None,
) -> str:
    """
    Rewrite the question for retrieval, resolving follow-ups against history.

    This is where conversational memory has to happen. Retrieval sees one
    string; "ποιος το διδάσκει;" carries no course name, so it embeds and
    BM25-matches against nothing useful no matter how good the index is.
    Passing history to the *answer* prompt instead is too late -- by then the
    wrong passages have already been retrieved.

    Failure is not fatal: an un-normalized question still retrieves, just less
    well. Letting an LLM outage take down search entirely would be a worse
    trade.
    """
    if not template or not question.strip():
        return question
    try:
        rewritten = models.complete(
            render(template, query=question, history=format_history(history))
        ).strip()
    except Exception:
        log.exception("Question normalization failed; using the original")
        return question

    # A model that returns an explanation instead of a query, or nothing at
    # all, must not replace a working question.
    #
    # The ceiling is absolute rather than a multiple of the input: resolving
    # "ποιος το διδάσκει;" into a full question is supposed to grow it several
    # times over, and a relative bound rejects exactly the rewrites that are
    # working. A runaway response is long in absolute terms.
    if not rewritten or len(rewritten) > 600:
        return question
    return rewritten


def with_page_anchor(url: str, page: object) -> str:
    """
    Deep-link to a page, where that means something.

    `#page=N` is a PDF-viewer convention, honoured by Chrome, Firefox and
    Acrobat. On an HTML page it is an anchor that does not exist: the browser
    silently lands at the top, and a citation that claims page 49 while
    opening page 1 is worse than one that never claimed a page at all. So it
    is applied only to .pdf URLs.

    An existing fragment wins -- it was put there deliberately and is more
    specific than a page number.
    """
    if not url or not page or "#" in url:
        return url
    if ".pdf" not in url.lower():
        return url
    try:
        first = int(str(page).split("-")[0].split(",")[0].strip())
    except (TypeError, ValueError):
        return url
    return f"{url}#page={first}"


def node_url(metadata: dict) -> str | None:
    """
    The canonical link, or None.

    Used to walk four possible keys (`url`, `source_url`, `document_link`,
    `personal_website`) because each parser named it differently. That
    resolution now happens once at ingestion in metadata_schema.normalize, so
    this reads one key -- and the http(s) check stays, because a metadata
    value still ends up in an href.
    """
    value = str(metadata.get("url") or "").strip()
    return value if value.startswith(("http://", "https://")) else None


# Ordered, labelled metadata for the passage header.
#
# Order is the point. Iterating the dict gives whatever the parser happened to
# emit, which differs per source, and a model reading thirty inconsistently
# ordered passages has to re-orient on each one. A fixed order puts the same
# fact in the same place every time.
#
# Labels are Greek because the corpus is Greek and the model answers in Greek:
# `room=ΗΛ4` invites "room ΗΛ4" in an otherwise Greek sentence, `Αίθουσα` does
# not.
#
# Grouped by what a record can be, so unrelated groups simply produce nothing --
# a staff record emits no exam fields.
_META_LABELS: tuple[tuple[str, str], ...] = (
    # provenance
    ("document_name", "Έγγραφο"),
    ("source", "Πηγή"),
    ("kind", "Τύπος"),
    # where in the document
    ("section", "Ενότητα"),
    ("part", "Μέρος"),
    ("pages", "Σελίδες"),
    ("academic_year", "Ακαδ. έτος"),
    # course identity
    ("course_code", "Κωδικός μαθήματος"),
    ("course", "Μάθημα"),
    ("semester", "Εξάμηνο"),
    ("track", "Κατεύθυνση"),
    ("group", "Ομάδα"),
    ("ects", "ECTS"),
    ("hours", "Ώρες (διδ./ασκ./εργ.)"),
    ("teachers", "Διδάσκοντες"),
    # exam slot
    ("exam_period", "Εξεταστική περίοδος"),
    ("date", "Ημερομηνία"),
    ("day", "Ημέρα"),
    ("time", "Ώρα"),
    ("room", "Αίθουσα"),
    ("examiners", "Εξεταστές"),
    ("scheduling_note", "Σημείωση προγραμματισμού"),
    # person
    ("name", "Όνομα"),
    ("staff_rank", "Βαθμίδα"),
    ("staff_category", "Κατηγορία"),
    ("lab", "Εργαστήριο/Τομέας"),
    ("email", "Email"),
    ("telephone", "Τηλέφωνο"),
    ("office", "Γραφείο"),
    ("contact_hours", "Ώρες συνεργασίας"),
    ("courses", "Διδάσκει"),
    ("subject_area", "Γνωστικό αντικείμενο"),
    ("directs_lab", "Διευθύνει"),
    ("research_interests", "Ερευνητικά ενδιαφέροντα"),
    ("education", "Εκπαίδευση"),
    ("session_type", "Τύπος"),
    ("period", "Περίοδος"),
    ("teaching_status", "Καθεστώς διδασκαλίας"),
    # Last, and phrased as a statement rather than a label, because it is the
    # one line here that says what the record does NOT contain. A model that
    # reads "Γραφείο: —" invents an office; one that reads this does not.
    ("fields_empty", "ΚΕΝΑ ΠΕΔΙΑ ΣΤΗΝ ΠΗΓΗ (δεν καταγράφεται τιμή· μην τη συμπληρώσεις)"),
)

# A single field long enough to dominate the block is a parsing accident, not
# information -- a staff bio landing in `office`, say. Truncated rather than
# dropped so the model can still see something is there.
MAX_META_VALUE = 160

# Emitted separately by format_context on its own ΣΥΝΔΕΣΜΟΣ line, so it must
# not also appear here. One key now that metadata_schema normalizes every
# parser's spelling into `url`.
_META_SKIP = frozenset({"url", "title", "page"})
# `title` and `page` are skipped for a different reason: `title` is a copy of
# whichever of name/course/page_title is already labelled below, and `page` is
# the integer behind the `pages` display string. Both would print twice.


def _context_meta(metadata: dict) -> str:
    """
    The labelled metadata block for one passage.

    Everything here is a fact the answer may need to quote: an exam's room and
    hour, a lecturer's phone number and office, a course's ECTS. These live in
    node metadata rather than in the chunk text -- a `staff` record's text is
    prose about the person, and their telephone number is a field. Without
    this block the model can only answer from the prose, and will say it does
    not have the number that is sitting right there in the record.
    """
    lines = []

    for key, label in _META_LABELS:
        if key in _META_SKIP:
            continue
        value = metadata.get(key)
        if value in (None, "", []):
            continue

        text = " ".join(str(value).split())
        if len(text) > MAX_META_VALUE:
            text = text[:MAX_META_VALUE] + "…"
        lines.append(f"{label}: {text}")

    return "\n".join(lines)


def format_context(results: list[NodeWithScore]) -> str:
    """
    Number the passages so the model can cite them.

    The URL is on its own labelled line rather than folded into the pipe-
    separated header. Inside `key=value | key=value` a model reliably treats it
    as one more attribute to summarise; on its own line, labelled, it is
    something to copy. It is also emitted verbatim -- never truncated for
    display -- because a shortened URL that reaches the answer is a broken
    link, and the model has no way to know it was shortened.
    """
    blocks = []
    for i, hit in enumerate(results, start=1):
        metadata = hit.node.metadata or {}
        parts = [f"[{i}]"]

        header = _context_meta(metadata)
        if header:
            parts.append(header)

        url = node_url(metadata)
        if url:
            # `page` is the int; `pages` is the display range ("101-103").
            # A multi-page chunk anchors to where it starts.
            parts.append(
                f"ΣΥΝΔΕΣΜΟΣ / LINK: {with_page_anchor(url, metadata.get('page'))}"
            )

        # MetadataMode.NONE explicitly: the block above is the metadata
        # channel, and letting llama-index prepend its own would duplicate
        # every field in a different format and order.
        parts.append("---")
        parts.append(hit.node.get_content(metadata_mode=MetadataMode.NONE))
        blocks.append("\n".join(parts))
    return "\n\n".join(blocks)


def node_title(metadata: dict) -> str | None:
    """What the passage is about. Resolved at ingestion; one key here."""
    value = metadata.get("title")
    return str(value) if value else None


def _source(hit: NodeWithScore) -> dict:
    """Convert a retrieved node into the source dict returned to the client."""
    metadata = hit.node.metadata or {}
    return {
        "title": node_title(metadata),
        "kind": metadata.get("kind"),
        "node_id": hit.node.node_id,
        "score": float(hit.score) if hit.score is not None else None,
        "source": metadata.get("source"),
        "document_id": metadata.get("document_id"),
        "document_name": metadata.get("document_name"),
        "section": metadata.get("section"),
        "pages": str(metadata["pages"]) if metadata.get("pages") else None,
        # Anchored the same way format_context anchors it, so the link the
        # model cites and the link under Άνοιγμα πηγής open the same page.
        # They diverged while only the prompt applied the anchor.
        "url": (
            with_page_anchor(node_url(metadata) or "", metadata.get("page")) or None
        ),
        "course_code": metadata.get("course_code"),
        "text": hit.node.get_content(),
    }


def check_relevance(question: str, template: str | None) -> str | None:
    """
    Should this question enter the pipeline?

    Returns None to proceed, or the reply to send instead.

    The reply comes back from the same call as the verdict, because the guard
    is the only stage that has seen the question before anything expensive
    runs -- so it is the only place that knows what language to answer in
    without paying for a second completion. A fixed constant here answered an
    English or French question in Greek.

    One short call, before condensing and retrieval. An off-topic question
    otherwise costs a condense call, three expansion retrievals, a
    cross-encoder pass and a generation -- roughly forty seconds and four API
    calls -- to reach a conclusion decidable in one.

    Fails OPEN. Errors, timeouts and unparseable output all let the question
    through: the downstream refusal still catches genuinely unanswerable ones,
    whereas a guard failing closed silently turns the assistant off and looks
    identical to an empty corpus.
    """
    if not template or not question.strip():
        return None

    try:
        verdict = models.json_chat("", render(template, query=question))
    except Exception:
        log.exception("Relevance guard failed; letting the question through")
        return None

    allowed = verdict.get("relevant")
    if not isinstance(allowed, bool):
        log.warning("Relevance guard returned %r; letting it through", verdict)
        return None
    if allowed:
        return None

    log.info("Rejected as off-topic: %r", question[:80])

    reply = str(verdict.get("reply") or "").strip()
    if not reply or len(reply) > 600:
        # No usable reply, or a model that started explaining itself. The
        # bilingual constant is worse than a localized sentence but better
        # than nothing.
        return _off_topic()
    return reply


def _structured_context(session, question: str) -> str | None:
    """
    Answer the corpus-shaped part of an exhaustive question from the table.

    Retrieval returns TOP_K passages ranked by similarity, so "πόσα μαθήματα
    έχει το 7ο εξάμηνο" gets ten of the forty-seven and the model reports the
    total it can see. No prompt fixes that -- the other thirty-seven were
    never retrieved.

    Runs only when the question asks for everything AND names something to
    filter on. Both conditions matter: a bare "πόσα" with no filter would
    count the whole corpus, and a filter without enumerating intent is an
    ordinary question that retrieval answers better.

    Returns a context block to prepend, or None to leave retrieval alone.
    """
    # Counting, superlatives and absence questions first. They are the ones
    # retrieval structurally cannot answer -- it returns TOP_K by similarity,
    # and "how many" or "the earliest" needs every matching row. Measured at
    # 55% on the eval set against 72% overall, with every failure the same
    # shape: counted 5 of 6, named one of four tied earliest exams.
    block = aggregation.run(session, question)
    if block:
        return block

    raw = table_fields.filters_in(question)
    if not raw or not table_fields.wants_full_list(question, raw):
        return None

    filters = {k: v for k, v in raw.items() if k in structured.FILTERABLE}
    if not filters:
        return None

    try:
        result = structured.summarise(session, **filters)
    except structured.StructuredError as exc:
        log.info("Structured query rejected: %s", exc)
        return None
    except Exception:
        # Never fatal: retrieval still runs and answers as well as it did
        # before this path existed.
        log.exception("Structured query failed; falling back to retrieval")
        return None

    if not result["total"]:
        return None

    log.info(
        "Structured: %d rows match %s (showing %d)",
        result["total"], result["filters"], result["shown"],
    )

    lines = [
        f"ΠΛΗΡΗΣ ΚΑΤΑΛΟΓΟΣ ΑΠΟ ΤΗ ΒΑΣΗ — {result['total']} εγγραφές ταιριάζουν "
        f"με {result['filters']}.",
        "Αυτές ΔΕΝ είναι δείγμα: είναι όλες οι σχετικές εγγραφές. Χρησιμοποίησε "
        "τον αριθμό αυτόν όταν σε ρωτούν πόσες είναι.",
    ]
    if result["truncated"]:
        lines.append(
            f"(Εμφανίζονται οι πρώτες {result['shown']}. Το σύνολο παραμένει "
            f"{result['total']}.)"
        )
    lines.append("")

    for row in result["rows"]:
        meta = row.chunk_metadata or {}
        title = meta.get("title") or meta.get("course") or meta.get("name") or ""
        extras = [
            f"{label}: {meta[key]}"
            for key, label in (
                ("course_code", "κωδικός"), ("semester", "εξάμηνο"),
                ("track", "κατεύθυνση"), ("ects", "ECTS"),
                ("date", "ημερομηνία"), ("time", "ώρα"), ("room", "αίθουσα"),
            )
            if meta.get(key) not in (None, "")
        ]
        lines.append(f"- {title}" + (f" ({', '.join(extras)})" if extras else ""))

    return "\n".join(lines)


def answer(
    session,
    question: str,
    answer_template: str,
    normalize_template: str,
    history: list[dict] | None = None,
    where: dict | None = None,
    top_n: int | None = None,
    department_url: str | None = None,
    guard_template: str | None = None,
) -> dict:
    """
    Retrieve, then answer from what was retrieved.

    Returns the shape api.models.PlaygroundResponse declares:
    {answer, normalized_question, sources}.
    """
    # The gate runs first: everything below it is expensive, and an off-topic
    # question reaches the same refusal either way.
    # Before the guard and before retrieval: a bulk request for personal
    # contact details must not reach a stage that assembles those details into
    # a prompt. Anything that reaches the context can reach the answer.
    refusal = privacy.blocks(question)
    if refusal:
        return {"answer": refusal, "normalized_question": None, "sources": []}

    off_topic = check_relevance(question, guard_template)
    if off_topic:
        return {
            "answer": off_topic,
            "normalized_question": None,
            "sources": [],
        }

    normalized = normalize(question, normalize_template, history)
    results = retrieve(session, normalized, where, top_n, raw_question=question)

    if not results:
        # Answering with an empty context invites the model to fall back on
        # its own knowledge, which is fluent, confident and unsourced -- the
        # single worst output this system can produce.
        return {
            "answer": _refusal(department_url),
            "normalized_question": normalized if normalized != question else None,
            "sources": [],
        }

    prompt = _build_prompt(
        question, results, answer_template, history,
        _structured_context(session, question),
    )

    generated = models.complete(prompt)

    return {
        "answer": generated,
        "normalized_question": normalized if normalized != question else None,
        "sources": [_source(hit) for hit in results],
    }


def _past_exams(results: list[NodeWithScore]) -> str | None:
    """
    Every exam that was retrieved has already been sat.

    The companion to DateAwarePostProcessor no longer DROPPING past exams. It
    used to delete them, so a course whose exams were all in the past returned
    nothing and the assistant answered "δεν βρέθηκε" -- telling the student the
    course does not exist when the truth is that its exam is over. Now the
    passage survives, which creates the opposite risk: the model reads
    "Ημερομηνία: 12/06/2026" and presents it as upcoming.

    So this says it out loud. Fires only when EVERY retrieved exam is past: one
    future exam among them is the answer and needs no warning.

    ΣΗΜΕΡΙΝΗ ΗΜΕΡΟΜΗΝΙΑ is already at the top of the context; what was missing
    was the instruction to compare against it.
    """
    today = date.today()
    exams = [h for h in results
             if (h.node.metadata or {}).get("kind") == "exam"]
    if not exams:
        return None

    past: list[tuple[str, date]] = []
    for hit in exams:
        metadata = hit.node.metadata or {}
        try:
            when = date.fromisoformat(str(metadata.get("date") or ""))
        except (TypeError, ValueError):
            # An undated or non-ISO exam is not evidence either way, and
            # treating it as past would warn on a schedule that simply parsed
            # its dates badly.
            return None
        if when >= today:
            return None
        name = (metadata.get("course") or metadata.get("course_title")
                or metadata.get("title") or "?")
        past.append((str(name), when))

    listed = "; ".join(f"{name} — {when.isoformat()}" for name, when in past[:8])
    log.info("All %d retrieved exam(s) are in the past", len(past))

    return (
        "ΠΡΟΣΟΧΗ — ΟΙ ΕΞΕΤΑΣΕΙΣ ΑΥΤΕΣ ΕΧΟΥΝ ΗΔΗ ΓΙΝΕΙ\n"
        f"Όλες οι εξετάσεις στα αποσπάσματα έχουν παρελθοντική ημερομηνία: "
        f"{listed}.\n"
        "ΜΗΝ πεις ότι το μάθημα δεν υπάρχει ή ότι δεν βρέθηκε: υπάρχει, αλλά "
        "η εξέτασή του έχει περάσει. ΜΗΝ παρουσιάσεις την ημερομηνία σαν "
        "επικείμενη.\n"
        "ΑΠΑΝΤΗΣΕ πότε έγινε η εξέταση και ότι στα διαθέσιμα έγγραφα δεν "
        "υπάρχει νεότερη ημερομηνία. Πρότεινε να ελεγχθούν οι ανακοινώσεις "
        "του Τμήματος για την επόμενη εξεταστική."
    )


def _build_prompt(
    question: str,
    results: list[NodeWithScore],
    answer_template: str,
    history: list[dict] | None,
    structured_block: str | None = None,
) -> str:
    """The prompt assembly shared by answer() and prepare()."""
    context = format_context(results)

    # Today's date, stated up front.
    #
    # The model had no idea what day it was, so any question whose answer is a
    # COMPARISON against now was unanswerable however good the retrieval:
    # "είναι πιστοποιημένο το πρόγραμμα;" (the passage gives a validity window
    # ending 09.09.2023 and the answer said yes), "καλύπτει το ημερολόγιο την
    # εξεταστική Σεπτεμβρίου 2026;" (the passage gives 2025 dates and the answer
    # said yes). Both retrieved exactly the right text and had no way to draw
    # the conclusion.
    context = (
        f"ΣΗΜΕΡΙΝΗ ΗΜΕΡΟΜΗΝΙΑ: {date.today().isoformat()}\n"
        "Χρησιμοποίησέ την όταν η ερώτηση ρωτά αν κάτι ΙΣΧΥΕΙ, ΕΧΕΙ ΛΗΞΕΙ, "
        "ΕΠΙΚΕΙΤΑΙ ή ΠΕΡΑΣΕ. Σύγκρινε ρητά τις ημερομηνίες των αποσπασμάτων "
        "με αυτήν.\n\n---\n\n"
    ) + context

    # Disagreement warning, ahead of the passages.
    #
    # After them it reads as a footnote to material already absorbed; the
    # instruction has to arrive before the model has formed an answer, because
    # what it asks for is a comparison performed WHILE reading.
    conflict = conflicts.detect(question, results)
    if conflict:
        context = f"{conflict}\n\n---\n\n{context}"

    # Nonexistent person, same placement and for the same reason. Retrieval
    # always returns its nearest neighbours, so a question about a professor who
    # does not exist comes back with real staff records for similar surnames and
    # nothing marking them as the wrong people. The warning has to arrive before
    # the model reads them; afterwards it is arguing with an answer already
    # formed. See funcs/missing_entity.py.
    absent = missing_entity.detect(question, results)
    if absent:
        context = f"{absent}\n\n---\n\n{context}"

    # Same placement, same reason: the model has to know these dates are in
    # the past BEFORE it reads them, not after it has drafted "η εξέταση θα
    # γίνει στις...".
    stale = _past_exams(results)
    if stale:
        context = f"{stale}\n\n---\n\n{context}"

    # Prepended, not appended: it is the authoritative answer to "how many",
    # and a model reading the retrieved passages first will have already
    # started counting them.
    if structured_block:
        context = f"{structured_block}\n\n---\n\n{context}"

    if table_fields.wants_full_list(question, table_fields.filters_in(question)):
        context = (
            f"ΤΑ ΠΑΡΑΚΑΤΩ {len(results)} ΑΠΟΣΠΑΣΜΑΤΑ ΕΙΝΑΙ ΟΛΑ ΤΑ ΣΧΕΤΙΚΑ.\n"
            "Ανάφερε ΚΑΘΕ σχετική εγγραφή χωρίς καμία παράλειψη και πες πόσες "
            "είναι συνολικά. ΜΗΝ σταματήσεις στις πρώτες.\n\n"
            + context
        )

    prompt = render(answer_template, retrieved_context=context, query=question)

    if history:
        # Kept even though the condense step now resolves references, because
        # the two do different jobs: condense makes the question retrievable,
        # this makes the ANSWER read as part of a conversation rather than as
        # a reply to a stranger. Reuses format_history so the truncation rules
        # are defined once.
        prompt = f"Προηγούμενη συνομιλία:\n{format_history(history)}\n\n{prompt}"

    return prompt


def prepare(
    session,
    question: str,
    normalize_template: str,
    answer_template: str,
    history: list[dict] | None = None,
    where: dict | None = None,
    top_n: int | None = None,
    department_url: str | None = None,
    guard_template: str | None = None,
) -> dict:
    """
    Everything that needs the database, done before a single token is emitted.

    Split out of answer() because streaming inverts the lifetime: @transactional
    commits and closes the session when the decorated function RETURNS, and a
    generator returns immediately, yielding afterwards. Anything touching the
    session from inside the generator would run against a closed one.

    So: normalize and retrieve here, inside the transaction. Only generation --
    which needs nothing but the prompt -- streams outside it.

    Returns {prompt, sources, normalized_question, refusal}. A non-None refusal
    means retrieval found nothing and there is nothing to generate.
    """
    refusal = privacy.blocks(question)
    if refusal:
        return {
            "prompt": None,
            "sources": [],
            "normalized_question": None,
            "refusal": refusal,
        }

    off_topic = check_relevance(question, guard_template)
    if off_topic:
        return {
            "prompt": None,
            "sources": [],
            "normalized_question": None,
            "refusal": off_topic,
        }

    normalized = normalize(question, normalize_template, history)
    results = retrieve(session, normalized, where, top_n, raw_question=question)
    shown = normalized if normalized != question else None

    if not results:
        return {
            "prompt": None,
            "sources": [],
            "normalized_question": shown,
            "refusal": _refusal(department_url),
        }

    return {
        "prompt": _build_prompt(
            question, results, answer_template, history,
            _structured_context(session, question),
        ),
        "sources": [_source(hit) for hit in results],
        "normalized_question": shown,
        "refusal": None,
    }


def stream_answer(prepared: dict) -> Iterator[str]:
    """
    Yield the answer text for an already-prepared request.

    Takes no session: by the time this runs the transaction is closed. The
    caller is responsible for having emitted `sources` first -- they are known
    before generation starts, and sending them up front lets the client render
    citations while the text is still arriving.
    """
    if prepared["refusal"] is not None:
        yield prepared["refusal"]
        return

    yield from models.stream_complete(prepared["prompt"])


def _off_topic() -> str:
    """
    The guard's message.

    Separate from _refusal, and deliberately without the department URL: this
    reply is not "look here instead", it is "that is not what I do". Appending
    a link invites the reader to believe the question could be answered
    somewhere on that site, which for a recipe or a football score it cannot.
    """
    from funcs.funcs import PROMPT_DEFAULTS

    # FIX: only the seeded default was read, so editing the off_topic prompt
    # (now a dashboard tab) had no effect. The stored prompt wins when set.
    return (_stored_prompt("off_topic") or PROMPT_DEFAULTS.get("off_topic")
            or PROMPT_DEFAULTS["refusal"])


def _stored_prompt(prompt_type: str) -> str | None:
    """
    The text of a prompt saved from the dashboard, or None if there is none.

    Runs inside the caller's transaction (``get_prompt`` reuses the active
    session). A failure falls back to the default rather than failing the
    answer: these are the messages sent when nothing else can be.
    """
    from funcs.funcs import get_prompt

    try:
        row = get_prompt(prompt_type=prompt_type)
    except Exception:
        log.exception("Could not read the stored %r prompt; using the default", prompt_type)
        return None
    text = (row.context if row else "") or ""
    return text.strip() or None


def _refusal(department_url: str | None) -> str:
    """
    The default 'not found' answer, followed by the department URL when one is configured.
    """
    from funcs.funcs import PROMPT_DEFAULTS

    # FIX: the dashboard's "Απάντηση άγνοιας" tab saves the `refusal` prompt,
    # but only the seeded default was ever read. The stored one wins when set.
    text = _stored_prompt("refusal") or PROMPT_DEFAULTS["refusal"]
    url = department_url or getattr(settings, "DEPARTMENT_URL", "")
    return f"{text} {url}".strip() if url else text