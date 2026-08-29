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
    path = Path(settings.INDEX_DIR)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _has_persisted_index() -> bool:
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


def delete_by_document(document_id: UUID | str) -> int:
    """
    Remove every node carrying this document_id.

    The node-id path is preferred (the caller has them from the database);
    this is the fallback for when those ids are missing or stale, and it is
    the only thing that can clean up an orphaned generation of vectors.
    """
    target = str(document_id)
    with _lock:
        index = vector_index()
        stale = [
            node_id
            for node_id, node in index.docstore.docs.items()
            if (node.metadata or {}).get("document_id") == target
        ]
        if not stale:
            return 0
        return delete_nodes(stale)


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
    """Delete the persisted index from disk. Irreversible."""
    with _lock:
        shutil.rmtree(_persist_dir(), ignore_errors=True)
        reset()


def get_retriever(cache_key: str):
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
        _retriever = HybridRetriever(vector_index(), nodes)
        _retriever_key = cache_key
        log.info("Built hybrid retriever over %d nodes", len(nodes))
        return _retriever


def stats() -> dict:
    """Small summary for diagnostics and the readiness endpoint."""
    index = vector_index()
    docs: dict[str, int] = {}
    for node in index.docstore.docs.values():
        name = (node.metadata or {}).get("source") or "unknown"
        docs[name] = docs.get(name, 0) + 1
    return {"nodes": len(index.docstore.docs), "sources": docs}