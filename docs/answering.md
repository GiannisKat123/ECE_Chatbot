# Answering a question

The public chat and the dashboard's playground both go through
`funcs/indexing.py`. The streaming variants run the same steps and then stream
the LLM's tokens.

```mermaid
flowchart TB
    q([Question + history]) --> priv{Bulk personal<br/>data request?}
    priv -->|yes| refuse1[Privacy refusal]
    priv -->|no| guard{On topic?<br/>guard prompt}
    guard -->|no| refuse2[Off-topic reply]
    guard -->|yes| cond[Condense with history<br/>condense prompt]
    cond --> route[Choose documents<br/>doc_router]
    route --> ret[Retrieve<br/>hybrid / multi-query / graph]
    ret --> rr[Rerank against<br/>the original question]
    rr --> empty{Any passages?}
    empty -->|no| refuse3[Refusal with link to<br/>DEPARTMENT_URL]
    empty -->|yes| agg[Count / list block<br/>from Postgres]
    agg --> warn[Conflict and<br/>missing-person warnings]
    warn --> prompt[Build prompt<br/>system prompt]
    prompt --> llm[LLM]
    llm --> a([Answer + sources])
```

## 1. Gates

**Privacy** (`funcs/privacy.py`) runs first, before anything is retrieved. It
refuses requests that would assemble personal contact details in bulk ("the
emails of the 2006 graduates", "all professors' phone numbers"). Office
contacts and single professional contacts are allowed ("the Secretariat's
phone", "Prof. X's email").

**Relevance** uses the `guard` prompt to turn away questions that have
nothing to do with the department, before the expensive steps run.

**Condense** uses the `condense` prompt to rewrite a follow-up ("and his
office hours?") into a standalone question using the conversation history.

## 2. Choose the documents

Two scopes narrow which documents are searched:

- **Selected documents**, a standing choice: only documents switched on
  (`selected`) in the dashboard are searched.
- **Per question** (`funcs/doc_router.py`, when `ROUTE_BY_DESCRIPTION=true`):
  the LLM reads each document's **description** and picks the ones the
  question could be answered from. A question about office hours should not
  retrieve from the exam schedule just because the professor's surname is in
  it.

The router **fails open**: no descriptions, a single document, an unreadable
reply or an error all mean "keep every document". Wrongly excluding the right
document produces a confident "not found", which is the worst outcome.

!!! tip "Write good descriptions"
    Document descriptions are part of retrieval. Say what the document
    answers, e.g. "Πρόγραμμα εξετάσεων Σεπτεμβρίου 2026: ημερομηνία, ώρα,
    αίθουσα και εξεταστές ανά μάθημα."

## 3. Retrieve

`RETRIEVAL_MODE` chooses the shape of the pipeline. Each step up adds latency
and cost.

| Mode | What it does |
|---|---|
| `vector` | Dense similarity only. Cheapest. |
| `hybrid` | Dense + BM25 (Greek stemmer and stopwords, run per document) + extra BM25 pools for the record kinds the question is about, merged by weighted Reciprocal Rank Fusion. Good at exact identifiers such as course codes and rooms, which dense retrieval misses. |
| `multi_query` (default) | `hybrid`, run for the original question and `QUERY_VARIANTS` LLM paraphrases in parallel, all fused (the original weighted higher). |
| `graph` | `multi_query` as a LangGraph state machine: skips paraphrasing for precise questions and retries once with relaxed filters when results are thin. |

After fusion (`core/rag_architecture.py`):

- passages tagged with a semester the question did not ask about are dropped
  (untagged passages are kept);
- past exams are moved down unless the question is about the past;
- the **retrieval rules** are applied (below);
- the list is cut to `POOL_SIZE` and passed to the reranker.

### Rerank

A cross-encoder (`RERANK_MODEL`) scores the pool against the question **as
the user typed it**, not the condensed version, and keeps the best `TOP_K`
(`PUBLIC_TOP_K` for the public chat). Turn it off with `RERANK_ENABLED=false`.

### Retrieval rules

Rules are edited on the dashboard's **Retrieval** page and stored as JSON in
`Retrieval_Config`. They describe the corpus so retrieval can use it without
code changes. Two presets ship: `generic` and `ece_upatras`.

| Rule | Effect |
|---|---|
| `identifier_boosts` | A regex for identifiers (e.g. course codes) and the metadata key holding them. A passage whose identifier is named in the question is **pinned** to the front. |
| `facet_boosts` | A regex that captures a value from the question (e.g. a semester) and the metadata key to favour. |
| `sibling_groups` | A metadata key grouping passages that belong together; when one is retrieved, the rest of its group is added. |

Rules are validated on save (`funcs/rules.py`); an invalid rule is rejected
with a 422 and a readable message.

## 4. Questions retrieval cannot answer

Retrieval returns the *ten most similar* passages, which is the wrong shape
for "how many", "list every", "which is the first" and "which has no ...".
`funcs/aggregation.py` detects these questions, extracts the filters they
name, and fetches **every** matching record from `DocumentChunk.chunk_metadata`
in Postgres (`funcs/structured.py`). The result is put in front of the
passages as an authoritative block. The operations are fixed and their
arguments whitelisted; this is deliberately not text-to-SQL.

## 5. Build the prompt

The `system` prompt is filled with `{retrieved_context}` and `{query}`.
The context also includes:

- **today's date**, so questions like "is the programme still accredited?"
  can be answered;
- a **conflict warning** (`funcs/conflicts.py`) when the question asks for an
  attribute of a person or course described in two different documents,
  telling the model to compare them and report any difference;
- a **missing-person note** (`funcs/missing_entity.py`) when the question
  names a person that no retrieved passage mentions, so the model does not
  answer from near-miss surnames.

## Prompts

All prompt templates live in the `Prompt` table and are edited on the
dashboard's **Prompt** page. A template missing a required placeholder is
rejected on save.

| Type | Used for | Required placeholders |
|---|---|---|
| `system` | the answer | `{retrieved_context}`, `{query}` |
| `condense` | rewriting follow-ups | `{query}` (`{history}` recommended) |
| `guard` | the relevance check | `{query}` |
| `off_topic` | reply to off-topic questions | none |
| `refusal` | reply when nothing relevant is found | none |
| `router_system` | document routing, system part | none |
| `router_user` | document routing, user part | `{question}`, `{catalogue}` |

## Sources

Every answer returns the passages it was built from, with document name,
link and metadata. The public endpoints strip internal fields before sending
them.
