# """
# Why does the dense leg return 0 while BM25 returns 12?

# Run from the backend/ directory:

#     python -m diagnose_vector_leg

# Builds the same HybridRetriever the request path builds, then works down the
# dense leg one layer at a time: embedding model -> vector store contents ->
# unfiltered retrieval -> filtered retrieval. The first layer that reports zero
# is the broken one; everything below it is a consequence.

# BM25 reads hybrid.all_nodes (the docstore list) and never touches the vector
# store, so a store that is empty, unembedded or mis-filtered is completely
# invisible until something looks for it directly. That is what this does.
# """

# from collections import Counter

# from llama_index.core.schema import QueryBundle
# from llama_index.core.vector_stores import (FilterCondition, FilterOperator,
#                                             MetadataFilter, MetadataFilters)

# from database.config.config import settings
# from funcs.rag import store

# QUERY = "ανακοινώσεις τμήματος"

# # The document you are scoping to. Leave as None to use whatever the database
# # currently has selected (requires a session; see build_hybrid below).
# DOC_ID = "f9dfd67c-1a42-4035-9cb1-7aacff0ab359"


# def rule(title: str) -> None:
#     print(f"\n{'=' * 78}\n{title}\n{'=' * 78}")


# # ---------------------------------------------------------------------------
# # building the retriever
# # ---------------------------------------------------------------------------

# def build_hybrid_no_session():
#     """
#     The retriever, without a database session.

#     store.get_retriever's first argument is only a cache key, so an arbitrary
#     string gets a freshly built retriever. rules=None is the same state
#     _retrieval_rules falls back to when a stored ruleset does not compile, so
#     this is a configuration the system already runs in.
#     """
#     return store.get_retriever("diagnostic|manual", rules=None)


# def build_hybrid_with_session():
#     """
#     The retriever exactly as the request path builds it, plus the live
#     selected-documents set.

#     Adjust the two imports below to whatever your transaction helper exposes --
#     the traceback you posted points at
#     database/helpers/transaction_management.py.
#     """
#     from database.helpers.transaction_management import transactional
#     from funcs import indexing

#     @transactional
#     def _build(session=None):
#         ruleset, cache_key = indexing._retrieval_rules(session)
#         hybrid = store.get_retriever(cache_key, rules=ruleset)
#         allowed = indexing._allowed_documents(session)
#         return hybrid, allowed

#     return _build()


# def build_hybrid():
#     try:
#         hybrid, allowed = build_hybrid_with_session()
#         print(f"Built with a session. Selected documents: {allowed}")
#         return hybrid, list(allowed) or ([DOC_ID] if DOC_ID else [])
#     except Exception as exc:
#         print(f"Session path unavailable ({type(exc).__name__}: {exc}); "
#               f"building without one.")
#         hybrid = build_hybrid_no_session()
#         return hybrid, ([DOC_ID] if DOC_ID else [])


# # ---------------------------------------------------------------------------
# # layer 0 -- settings
# # ---------------------------------------------------------------------------

# def check_settings() -> None:
#     rule("0. settings")
#     for name in ("RETRIEVAL_MODE", "TOP_K", "TOP_K_VECTOR", "TOP_K_BM25",
#                  "PER_SOURCE_K", "POOL_SIZE", "RERANK_ENABLED",
#                  "QUERY_VARIANTS", "ROUTE_BY_DESCRIPTION"):
#         print(f"  {name:22} = {getattr(settings, name, '<missing>')!r}")

#     top_k = getattr(settings, "TOP_K_VECTOR", None)
#     if not top_k:
#         print("\n  >>> TOP_K_VECTOR is falsy. as_retriever(similarity_top_k=0) "
#               "returns nothing, which is exactly the symptom. Fix this first.")


# # ---------------------------------------------------------------------------
# # layer 1 -- can anything be embedded at all
# # ---------------------------------------------------------------------------

# def check_embed_model() -> None:
#     rule("1. embedding model")
#     try:
#         from llama_index.core import Settings as LISettings
#         model = LISettings.embed_model
#         print(f"  global embed_model: {type(model).__name__}")
#         vec = model.get_query_embedding(QUERY)
#         print(f"  query embedding dim: {len(vec)}")
#         if not any(vec):
#             print("  >>> All-zero embedding. The model is loaded but not "
#                   "producing anything; every similarity will tie at 0.")
#     except Exception as exc:
#         print(f"  >>> Embedding the query FAILED: {type(exc).__name__}: {exc}")
#         print("  Nothing below this line can work. Fix the embedding model.")


# # ---------------------------------------------------------------------------
# # layer 2 -- what the corpus and the vector store actually hold
# # ---------------------------------------------------------------------------

# def check_corpus(hybrid, doc_ids) -> None:
#     rule("2. corpus (hybrid.all_nodes -- what BM25 reads)")
#     nodes = hybrid.all_nodes
#     print(f"  total nodes: {len(nodes)}")

#     ids = Counter(str((n.metadata or {}).get("document_id")) for n in nodes)
#     for doc_id, count in ids.most_common(20):
#         marker = "  <-- scoped" if doc_id in {str(d) for d in doc_ids} else ""
#         print(f"    {doc_id}  {count}{marker}")

#     if nodes:
#         raw = (nodes[0].metadata or {}).get("document_id")
#         print(f"  document_id type on node[0]: {type(raw).__name__} ({raw!r})")

#     for doc_id in doc_ids:
#         if str(doc_id) not in ids:
#             print(f"  >>> {doc_id} is NOT in the corpus. The database and the "
#                   f"index hold different generations of this document.")


# def check_vector_store(hybrid) -> None:
#     rule("3. vector store (what the dense leg reads)")
#     vs = hybrid.index.vector_store
#     print(f"  class: {type(vs).__name__}")

#     counted = False
#     data = getattr(vs, "data", None)
#     if data is not None and hasattr(data, "embedding_dict"):
#         n = len(data.embedding_dict)
#         print(f"  embeddings held: {n}")
#         counted = True
#         if n == 0:
#             print("  >>> The store is EMPTY. Nodes were added to the docstore "
#                   "without embeddings, or the index was rebuilt from nodes "
#                   "whose .embedding was None.")
#         if data.embedding_dict:
#             key = next(iter(data.embedding_dict))
#             print(f"  sample vector id: {key!r} "
#                   f"dim={len(data.embedding_dict[key])}")

#     if not counted:
#         for attr, call in (("client", lambda c: c.count()),
#                            ("_collection", lambda c: c.count())):
#             target = getattr(vs, attr, None)
#             if target is None:
#                 continue
#             try:
#                 print(f"  count via {attr}: {call(target)}")
#                 counted = True
#                 break
#             except Exception as exc:
#                 print(f"  count via {attr} failed: {type(exc).__name__}: {exc}")

#     if not counted:
#         print("  count unavailable for this backend -- rely on the retrieval "
#               "probes below.")


# # ---------------------------------------------------------------------------
# # layer 3 -- retrieval probes
# # ---------------------------------------------------------------------------

# def probe_unfiltered(hybrid, bundle):
#     rule("4. dense leg, NO filters")
#     top_k = getattr(settings, "TOP_K_VECTOR", None) or 10
#     hits = hybrid.index.as_retriever(similarity_top_k=top_k).retrieve(bundle)
#     print(f"  hits: {len(hits)}")
#     for h in hits[:5]:
#         meta = h.node.metadata or {}
#         raw = meta.get("document_id")
#         print(f"    {raw!r} ({type(raw).__name__})  "
#               f"score={h.score}  title={meta.get('title')!r}")

#     if not hits:
#         print("\n  >>> CASE A. The dense leg is dead independently of any "
#               "filter. Look at layers 1-3: no embeddings in the store, a "
#               "failing embedding model, or TOP_K_VECTOR=0.")
#     return hits


# def probe_filter_in(hybrid, bundle, doc_ids):
#     rule("5. dense leg, scoped with a single IN filter (current code)")
#     if not doc_ids:
#         print("  no doc_ids; skipped")
#         return None
#     filters = MetadataFilters(filters=[
#         MetadataFilter(key="document_id",
#                        value=sorted(str(d) for d in doc_ids),
#                        operator=FilterOperator.IN)
#     ])
#     print(f"  filters: {filters}")
#     try:
#         top_k = getattr(settings, "TOP_K_VECTOR", None) or 10
#         hits = hybrid.index.as_retriever(similarity_top_k=top_k,
#                                          filters=filters).retrieve(bundle)
#     except Exception as exc:
#         print(f"  >>> raised {type(exc).__name__}: {exc}")
#         return None
#     print(f"  hits: {len(hits)}")
#     return hits


# def probe_filter_or_eq(hybrid, bundle, doc_ids):
#     rule("6. dense leg, scoped with an OR of EQ filters (fallback shape)")
#     if not doc_ids:
#         print("  no doc_ids; skipped")
#         return None
#     filters = MetadataFilters(
#         filters=[MetadataFilter(key="document_id", value=str(d),
#                                 operator=FilterOperator.EQ)
#                  for d in sorted(str(x) for x in doc_ids)],
#         condition=FilterCondition.OR,
#     )
#     print(f"  filters: {filters}")
#     try:
#         top_k = getattr(settings, "TOP_K_VECTOR", None) or 10
#         hits = hybrid.index.as_retriever(similarity_top_k=top_k,
#                                          filters=filters).retrieve(bundle)
#     except Exception as exc:
#         print(f"  >>> raised {type(exc).__name__}: {exc}")
#         return None
#     print(f"  hits: {len(hits)}")
#     return hits


# def probe_bm25(hybrid, bundle, doc_ids):
#     rule("7. BM25 over the same scope (the leg that already works)")
#     bm25 = hybrid.bm25_for(doc_ids or None, None)
#     if bm25 is None:
#         print("  >>> no nodes in scope for BM25 either")
#         return None
#     hits = bm25.retrieve(bundle)
#     print(f"  hits: {len(hits)}")
#     for h in hits[:3]:
#         meta = h.node.metadata or {}
#         print(f"    {meta.get('document_id')!r}  score={h.score}  "
#               f"title={meta.get('title')!r}")
#     return hits


# # ---------------------------------------------------------------------------

# def verdict(unfiltered, in_hits, or_hits, bm25_hits) -> None:
#     rule("verdict")
#     n_un = len(unfiltered or [])
#     n_in = len(in_hits or [])
#     n_or = len(or_hits or [])
#     n_bm = len(bm25_hits or [])
#     print(f"  unfiltered={n_un}  IN={n_in}  OR-of-EQ={n_or}  bm25={n_bm}")

#     if n_un == 0:
#         print("\n  CASE A -- the vector store is the problem, not the filter.")
#         print("  Reindex with embeddings, or fix TOP_K_VECTOR / the embed model.")
#     elif n_in == 0 and n_or > 0:
#         print("\n  CASE B -- this backend mishandles the IN operator.")
#         print("  Switch scope_filters() in rag_architecture.py to the "
#               "OR-of-EQ shape.")
#     elif n_in == 0 and n_or == 0:
#         print("\n  CASE C -- filtering on document_id matches nothing even "
#               "though unfiltered retrieval works.")
#         print("  Compare the document_id values printed in section 4 against "
#               "the scope: wrong type (UUID vs str), a stale generation of "
#               "vectors, or metadata nested under a prefix by this backend.")
#     else:
#         print("\n  The dense leg works here. If the request path still shows "
#               "vector=0, the difference is the hint filters -- semester or "
#               "after_date -- combined into the same MetadataFilters group. "
#               "Print hints.to_filters() at the call site.")


# def main() -> None:
#     hybrid, doc_ids = build_hybrid()
#     bundle = QueryBundle(QUERY)
    
#     from collections import Counter
#     vs = hybrid.index.vector_store
#     print(Counter(m.get("document_id") for m in vs.data.metadata_dict.values()))
#     nid = next(iter(vs.data.metadata_dict))
#     print(nid, vs.data.metadata_dict[nid])

#     check_settings()
#     check_embed_model()
#     check_corpus(hybrid, doc_ids)
#     check_vector_store(hybrid)

#     unfiltered = probe_unfiltered(hybrid, bundle)
#     in_hits = probe_filter_in(hybrid, bundle, doc_ids)
#     or_hits = probe_filter_or_eq(hybrid, bundle, doc_ids)
#     bm25_hits = probe_bm25(hybrid, bundle, doc_ids)

#     verdict(unfiltered, in_hits, or_hits, bm25_hits)


# if __name__ == "__main__":
#     main()

import funcs.doc_router as d
print(d.__file__)
print([n for n in dir(d) if not n.startswith("_")])