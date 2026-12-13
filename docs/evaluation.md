# Evaluation

`backend/rag_eval/` is an offline harness for comparing embedding models,
chunking strategies and retrieval pipelines on the department's own documents.
It is separate from the running app and is used from Python or a notebook
(`rag_eval/test.ipynb`); there is no command-line entry point.

## The idea

1. **Corpora.** Source documents are converted to plain text once
   (`rag_eval/corpora/*.txt`), with section boundaries in a matching
   `*.sections.json`.
2. **Questions.** An LLM writes questions against the corpus text using the
   prompts in `rag_eval/prompts/`: single-hop, multi-hop and deliberately
   **unanswerable** ones (with a near-miss passage). Each answerable question
   carries its **gold spans**: the character ranges of the text that answer it.
   The results are `answerable.csv` and `unanswerable.csv`.
3. **Sweep.** For every combination of embedding model × chunking strategy ×
   pipeline, the corpus is indexed and every question is retrieved.
4. **Score.** Retrieved passages are compared with the gold spans **by
   character overlap**, not by chunk ID. Different strategies cut different
   chunks, so characters are the only coordinates they share.

Questions are generated once and reused for every combination, so all
strategies are scored on identical gold spans.

## Metrics

| Metric | Meaning |
|---|---|
| `recall` | Share of the gold text covered by the retrieved passages |
| `precision` | Share of the retrieved text that is gold |
| `mrr`, `ndcg` | How high the first and all relevant passages rank |
| `iou`, `best_iou` | Overlap of retrieved and gold spans (all, and best single passage) |
| `waste_chars` | Retrieved characters that are not gold, i.e. context the LLM reads for nothing |
| `abstention_rate` | For unanswerable questions: how often retrieval correctly returns nothing |

The latest results are in `rag_eval/sweep.json` (`table` plus per-cell
`diagnostics` such as chunk counts and corpus coverage).

## Running it

```python
from llama_index.embeddings.huggingface import HuggingFaceEmbedding
from rag_eval.run_eval import run_evaluation, default_strategies

embed_models = {
    "e5-large": HuggingFaceEmbedding(model_name="intfloat/multilingual-e5-large"),
}
table = run_evaluation("./docs", "./eval_out", embed_models,
                       chat=json_chat, strategies=default_strategies())
```

`chat` is a function that sends a prompt to an LLM and returns parsed JSON;
it is used to generate questions. The stages are cached on disk separately:
parsing takes seconds, question generation minutes of LLM time, and indexing
minutes of GPU per cell, so a rerun only repeats what changed. Use
`staged_sweep` to sweep in stages instead of the full grid.

## Answer-level results

`backend/rag_eval_*.json` hold earlier end-to-end runs, with answers from the
full pipeline. The fixes documented in the code comments (privacy, conflicts,
missing people, aggregation, date awareness) each came from failures found
there.
