# Document ingestion

Ingestion turns an uploaded file into chunks that are embedded into the vector
index and stored as rows in `DocumentChunk`. The same path serves uploads,
reindexing and the [daily source refresh](source-refresh.md).

```mermaid
flowchart LR
    up[Upload<br/>POST /documents] --> save[Save file<br/>storage/uploads/id.ext]
    save --> verify[Check text<br/>can be extracted]
    verify --> row[Document row<br/>status = pending]
    row --> bg[[Background task]]
    bg --> route{Parser<br/>registry}
    route -->|specialised parser| recs[Records with metadata]
    route -->|no confident match| generic[General chunker]
    recs --> health{Counts<br/>plausible?}
    health -->|yes| chunks[Chunks]
    health -->|no| generic
    generic --> chunks
    chunks --> embed[Embed + write nodes<br/>to the vector index]
    embed --> rows[DocumentChunk rows<br/>status = ready]
```

## Lifecycle

`Document.status` moves through `pending → processing → ready`, or to `failed`
with `error_message` set. Chunking and embedding run in a FastAPI background
task, so the upload request returns right away; `GET /documents/{id}` shows
the current status.

Reindexing (`POST /documents/{id}/reindex`) runs the same steps again on the
stored file. The document's old nodes are deleted from the index before the
new ones are added, so a document never appears twice.

## Supported files

PDF, DOCX, PPTX, XLSX/XLSM, CSV/TSV, JSON/JSONL, HTML, XML, RTF and plain
text, plus common source-code extensions (`funcs/extract_file_contents.py`).
PDFs go through **Docling** (layout and table models). Its weights are
downloaded from Hugging Face on first use; for an offline server set
`DOCLING_ARTIFACTS_PATH` to a folder filled with
`docling-tools models download`.

Docling conversions are cached by file SHA-256 in `DOC_CACHE_DIR`, so
re-uploading the same file under a new name costs nothing.

## Choosing a parser

The department re-issues its documents every term under new file names
(`jan2026_v3.pdf`, `monasept2026_v1__1_.pdf`, ...), so parsers are **not**
chosen by file name. Each parser in `doc_parsing/parsers/` scores a probe of
the document from 0 to 1 using:

- vocabulary on the first page (e.g. "ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΕΩΝ");
- the **roles** its table headers resolve to (a table with date, course and
  examiner columns is an exam schedule, whatever the columns are called);
- the shape of the document (one wide table per page versus pages of prose).

The highest score above `0.45` wins (`doc_parsing/registry.py`). With no
confident match the file goes to the general chunker: it stays searchable but
loses structured metadata.

| Parser | Document | Record kinds |
|---|---|---|
| `exam_schedule` | exam period timetables | `exam` (one per sitting) |
| `weekly_timetable` | weekly lecture timetable | per-course schedule |
| `course_timetable` | course timetables | course rows |
| `study_guide` | the study guide (Οδηγός Σπουδών) | curriculum rows and prose sections |
| `regulation_table` | regulation tables | table rows |
| `staff_json` | `staff.json` from the scraper | `staff` |
| `navigation_json` | website pages from the scraper | `webpage` |
| `generic` | anything else | `table_row`, prose |

### The health check

Every specialised parser declares the record counts it expects, e.g.
`staff_json` expects 20–500 staff. If a re-laid-out document makes a parser
produce, say, 3 exams instead of 133, nothing raises: the corpus is just
quietly missing most of itself. `funcs/ingestion.py` therefore compares the
counts with the declared band and, when they are implausible, **falls back to
the general chunker** and logs an error. The chunks are stamped
`fell_back_from` so the fallback is visible in the index, not just in a log.

!!! tip "When answers about one document suddenly get worse"
    Check the backend log for "produced implausible output" after the latest
    upload of that document. It usually means the department changed the
    layout and the parser needs updating.

## Chunking

Records are turned into chunks in one of two ways:

- **Atomic kinds** (`exam`, `curriculum_row`, `staff`, `table_row`,
  `table_summary`, `data_record`) become exactly one chunk each and are never
  split. An exam slot is already the smallest unit that answers anything.
- **Prose** is split by the configured chunker, and the record's metadata is
  copied onto every piece.

Chunk sizes come from the **Chunking** page of the dashboard
(`Chunking_Config`: min/max size, overlap, and whether sizes are in characters
or tokens). `CHUNK_SIZE` / `CHUNK_OVERLAP` are used only if nothing has been
saved there.

## Metadata

The metadata parsers attach (`kind`, `semester`, `date`, `course_code`,
`room`, `examiners`, `email`, ...) is what makes most questions answerable:

- retrieval filters and boosts on it (semester, date, kind);
- counting and listing questions query it in Postgres directly
  (`chunk_metadata` is `JSONB`; see `deploy/indexes_sql.sql` for its indexes);
- the document's `link` is copied onto every chunk so answers can cite it.

For staff records, empty fields such as `"office": null` are kept on purpose.
A null is an answer ("no office is listed"), and dropping it made the model
invent offices.
