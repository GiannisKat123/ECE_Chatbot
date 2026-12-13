"""
Persistence for the corpus index, and the cached retriever built over it.

One index for the whole corpus, not one per document. The retrieval layer
(`core.rag_architecture.HybridRetriever`) builds a BM25 index over the full
node list in memory, so per-document directories would have to be loaded and
merged on every query -- all the cost of a single index plus the bookkeeping.
`document_id` lives in node metadata instead, and deletion goes by node id,
which is what DocumentChunk.node_id already stores.

Everything here is process-local and rebuilt from disk on restart. Nothing in
this module touches the database.

A note on what "on disk" means here. The index is an in-memory object that
persists by rewriting its ENTIRE contents to disk on every write. Deleting the
persist files while the process is running therefore does nothing: the next
ingest calls persist() and recreates every node from memory, plus the new ones.
Removing a document means removing it from memory first -- which is what
delete_by_document and purge below do.
"""

from __future__ import annotations

import logging
import shutil
import threading
from pathlib import Path
from uuid import UUID

from llama_index.core import (
    StorageContext,
    VectorStoreIndex,
    load_index_from_storage,
)
from llama_index.core.schema import TextNode

from database.config.config import settings
from funcs.rag import load_models as models

log = logging.getLogger(__name__)

# One writer at a time. Ingestion runs in a BackgroundTask thread while queries
# run in the FastAPI threadpool, so a rebuild can genuinely overlap a read.
_lock = threading.RLock()

_index: VectorStoreIndex | None = None
_retriever = None
_retriever_key: str | None = None


def _persist_dir() -> Path:
    """
    Directory where the vector index is persisted (``settings.INDEX_DIR``), created if missing.
    """
    path = Path(settings.INDEX_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _has_persisted_index() -> bool:
    """True if a persisted index exists (its docstore.json is present)."""
    # load_index_from_storage raises on an empty directory rather than
    # returning None, so check for the docstore it writes.
    return (_persist_dir() / "docstore.json").exists()


def vector_index() -> VectorStoreIndex:
    """
    The corpus index, loaded from disk on first use.

    An empty corpus produces an empty index rather than an error: a fresh
    install has no documents, and that is a normal state, not a failure.
    """
    global _index
    with _lock:
        if _index is not None:
            return _index

        models.configure()

        if _has_persisted_index():
            try:
                _index = load_index_from_storage(
                    StorageContext.from_defaults(persist_dir=str(_persist_dir())),
                    embed_model=models.embed_model(),
                )
                log.info(
                    "Loaded corpus index (%d nodes) from %s",
                    len(_index.docstore.docs),
                    _persist_dir(),
                )
                return _index
            except Exception:
                # A half-written index from an interrupted ingest is worse than
                # no index: every query fails and nothing repairs it. Start
                # clean and let reindexing refill it.
                log.exception(
                    "Corpus index at %s could not be loaded; starting empty. "
                    "Reindex documents to rebuild it.",
                    _persist_dir(),
                )

        _index = VectorStoreIndex([], embed_model=models.embed_model())
        return _index


def _persist() -> None:
    """Write the current vector index to the persist directory."""
    vector_index().storage_context.persist(persist_dir=str(_persist_dir()))


def add_nodes(nodes: list[TextNode]) -> list[str]:
    """Embed and insert nodes, then persist. Returns the node ids written."""
    if not nodes:
        return []

    with _lock:
        index = vector_index()
        index.insert_nodes(nodes)
        _persist()
        invalidate()

    log.info("Indexed %d nodes", len(nodes))
    return [node.node_id for node in nodes]


def delete_nodes(node_ids: list[str]) -> int:
    """
    Remove nodes by id and persist.

    Tolerant of ids that are not present: reindexing after a crash can leave
    the database claiming nodes the index never received, and failing here
    would make the document permanently undeletable.
    """
    if not node_ids:
        return 0

    with _lock:
        index = vector_index()
        try:
            index.delete_nodes(node_ids)
        except Exception:
            log.exception("Bulk node delete failed; falling back to per-node")
            for node_id in node_ids:
                try:
                    index.delete_nodes([node_id])
                except Exception:
                    log.warning("Could not delete node %s", node_id)
        _persist()
        invalidate()

    return len(node_ids)


def node_ids_for_document(document_id: UUID | str) -> list[str]:
    """
    Every node id in the docstore carrying this document_id.

    Read from the DOCSTORE, not from the vector store's metadata copy. The
    copy overwrites the reserved keys document_id / doc_id / ref_doc_id with
    node.ref_doc_id, so a filter against it matched the string "None" on every
    vector indexed before build_nodes set a SOURCE relationship. The docstore
    keeps the metadata exactly as build_nodes wrote it.
    """
    target = str(document_id)
    return [
        node_id
        for node_id, node in vector_index().docstore.docs.items()
        if str((node.metadata or {}).get("document_id")) == target
    ]


def delete_by_document(document_id: UUID | str) -> int:
    """
    Remove every node belonging to one document, from memory and from disk.

    Two passes, because the corpus can hold two generations of node at once:

    * The metadata sweep works on anything build_nodes ever produced, including
      nodes indexed before SOURCE relationships existed.
    * delete_ref_doc is the library's own path and also clears the ref-doc
      bookkeeping the metadata sweep leaves behind. It only reaches nodes with
      a ref_doc_id, so on its own it silently misses the older generation.

    FIX: this called `_get_index()` and `settings.PERSIST_DIR`, neither of
    which exists in this module. The NameError was raised outside the try, so
    every call failed -- taking out the pre-insert delete in
    build_document_index and the orphan sweep in delete_document_nodes at the
    same time. That is why reingesting a document added a second generation
    instead of replacing the first, and why the corpus only ever grew.
    """
    target = str(document_id)

    with _lock:
        index = vector_index()
        before = len(index.docstore.docs)

        stale = node_ids_for_document(target)
        if stale:
            try:
                index.delete_nodes(stale)
            except Exception:
                log.exception("Metadata sweep failed for %s; trying per-node",
                              target)
                for node_id in stale:
                    try:
                        index.delete_nodes([node_id])
                    except Exception:
                        log.warning("Could not delete node %s", node_id)

        try:
            index.delete_ref_doc(target, delete_from_docstore=True)
        except Exception:
            # Expected for documents indexed before build_nodes set a SOURCE
            # relationship: there is no ref doc to delete. The sweep above
            # already removed their nodes.
            log.debug("No ref doc for %s (pre-SOURCE generation)", target)

        removed = before - len(index.docstore.docs)
        _persist()
        invalidate()

    log.info("Deleted %d nodes for document %s", removed, target)
    return removed


def prune_to(known_ids) -> int:
    """
    Drop every node whose document_id is not in `known_ids`.

    The repair for a corpus that has drifted from the database -- a Document
    row deleted without its nodes, or a reingest that minted a new id while the
    old generation stayed. Both happened while delete_by_document was raising
    NameError on every call.

    Call with the ids of the documents that should exist, e.g.
    indexing._allowed_documents(session) or every Document row.
    """
    keep = {str(d) for d in known_ids}

    with _lock:
        index = vector_index()
        orphans = [
            node_id
            for node_id, node in index.docstore.docs.items()
            if str((node.metadata or {}).get("document_id")) not in keep
        ]
        if not orphans:
            log.info("No orphaned nodes")
            return 0

        by_doc: dict[str, int] = {}
        for node_id in orphans:
            doc = str((index.docstore.docs[node_id].metadata or {})
                      .get("document_id"))
            by_doc[doc] = by_doc.get(doc, 0) + 1
        for doc, count in sorted(by_doc.items(), key=lambda kv: -kv[1]):
            log.warning("Orphaned: %s (%d nodes)", doc, count)

        removed = delete_nodes(orphans)

    log.info("Pruned %d orphaned nodes across %d documents",
             removed, len(by_doc))
    return removed


def all_nodes() -> list[TextNode]:
    """Every node in the corpus. BM25 needs the full list, not a retriever."""
    return list(vector_index().docstore.docs.values())


def invalidate() -> None:
    """
    Drop the cached retriever.

    Called after any write, and by funcs.update_retrieval_config when the
    rules change. The index itself is kept -- only the thing built on top of
    it is stale.
    """
    global _retriever, _retriever_key
    with _lock:
        _retriever = None
        _retriever_key = None


def reset() -> None:
    """Forget the loaded index entirely. Used by tests and by a full purge."""
    global _index
    with _lock:
        _index = None
        invalidate()


def purge() -> None:
    """
    Drop the entire corpus. Irreversible.

    Memory first, then disk, and the whole directory rather than a list of
    filenames. Removing the files alone accomplishes nothing while the process
    is running -- the index is in memory and the next persist() rewrites every
    one of them. Naming the files individually also misses whatever else
    llama-index wrote there (image__vector_store.json, graph_store.json, a
    default__vector_store.json under a different key).

    FIX: this used to leave _retriever_key set. A rebuild that happened to
    produce the same cache key would then hand back a retriever built over the
    corpus that was just deleted.
    """
    global _index, _retriever, _retriever_key
    with _lock:
        _index = None
        _retriever = None
        _retriever_key = None
        directory = _persist_dir()
        if directory.exists():
            shutil.rmtree(directory)
        directory.mkdir(parents=True, exist_ok=True)
    log.info("Corpus purged")


def get_retriever(cache_key: str, rules=None):
    """
    The hybrid retriever over the current corpus, rebuilt when `cache_key`
    changes.

    The key is supplied by the caller and should fold in anything that changes
    retrieval behaviour -- the stored RetrievalConfig's updated_on, and the
    node count, which moves on every ingest. Building BM25 over the whole
    corpus is the expensive part, so this must not be rebuilt per query.
    """
    global _retriever, _retriever_key

    # Imported here rather than at module scope: rag_architecture imports
    # settings and llama-index retrievers, and this module is imported by
    # warmup before those are guaranteed to be configured.
    from core.rag_architecture import HybridRetriever

    with _lock:
        if _retriever is not None and _retriever_key == cache_key:
            return _retriever

        nodes = all_nodes()
        _retriever = HybridRetriever(vector_index(), nodes, rules=rules)
        _retriever_key = cache_key
        log.info("Built hybrid retriever over %d nodes (rules=%s)",
                 len(nodes), "none" if rules is None or rules.is_empty else "active")
        return _retriever


def stats() -> dict:
    """
    Small summary for diagnostics and the readiness endpoint.

    Counts by document_id as well as by source: `source` is the index name and
    several documents share one, so it could not show a duplicated generation
    of a single document -- which is the failure this module actually had.
    """
    index = vector_index()
    docs: dict[str, int] = {}
    by_document: dict[str, int] = {}
    for node in index.docstore.docs.values():
        metadata = node.metadata or {}
        name = metadata.get("source") or "unknown"
        docs[name] = docs.get(name, 0) + 1
        doc_id = str(metadata.get("document_id"))
        by_document[doc_id] = by_document.get(doc_id, 0) + 1

    embeddings = None
    data = getattr(index.vector_store, "data", None)
    if data is not None and hasattr(data, "embedding_dict"):
        embeddings = len(data.embedding_dict)

    return {
        "nodes": len(index.docstore.docs),
        "embeddings": embeddings,
        "documents": len(by_document),
        "sources": docs,
        "by_document": by_document,
    }