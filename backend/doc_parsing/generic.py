"""
Pluggable PDF text extraction.

Three backends, chosen by `settings.EXTRACTOR`:

    native        pdftotext -layout, falling back to pdfplumber. The default.
    docling       IBM's layout model. Returns Markdown with real table syntax.
    unstructured  Unstructured.io's partitioner, element by element.

WHERE THIS APPLIES, AND WHERE IT DOES NOT
-----------------------------------------
Only the generic (tier-2) path. The tier-1 parsers cannot use these:

* `study_guide` reads column offsets out of `pdftotext -layout` output --
  `_CURRICULUM_ROW` splits on runs of two or more spaces, and `_teacher_tail`
  locates the teacher column by character index.
* `exam_schedule` and `timetable` read pdfplumber cell geometry, down to
  comparing a word's centre against a column's x-range.

Docling and unstructured both return *reflowed* text: correct reading order,
no column padding, no cell coordinates. That is better text and it destroys
every one of those parsers. Switching the backend under them would silently
undo the wrapped-teacher, merged-cell and clipped-column fixes, and the damage
would show up as slightly wrong answers rather than as an error.

So: a document claimed by a tier-1 route is parsed by that route regardless of
this setting. The setting decides how everything else is read — which is most
of a real corpus, and where a layout model actually earns its keep.

INSTALLING
----------
Neither backend is a dependency. `available()` reports what is importable, and
`get()` falls back to native with a warning rather than failing an ingest.

    pip install docling
    pip install "unstructured[pdf]"
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Protocol

log = logging.getLogger(__name__)

NATIVE = "native"
DOCLING = "docling"
UNSTRUCTURED = "unstructured"
BACKENDS = (NATIVE, DOCLING, UNSTRUCTURED)

# Docling and unstructured load layout models on first use and are an order of
# magnitude slower than pdftotext. Converters are cached per process.
_cache: dict[str, object] = {}


class Extractor(Protocol):
    name: str

    def available(self) -> bool: ...
    def pages(self, path: str | Path) -> list[str]: ...


class NativeExtractor:
    """The current behaviour, unchanged."""

    name = NATIVE

    def available(self) -> bool:
        return True

    def pages(self, path: str | Path) -> list[str]:
        from doc_parsing.pdf_text import pdf_pages
        return pdf_pages(str(path), layout=True)


class DoclingExtractor:
    """
    Docling's layout model.

    API per the official docs (docling-project.github.io/docling):

        from docling.document_converter import DocumentConverter
        doc = DocumentConverter().convert(source).document
        doc.export_to_markdown()

    Four export options matter here, and the first is not optional for this
    corpus:

    `escape_underscores=False`
        The default is True, which renders "ECE_Y320" as "ECE\\_Y320". Every
        course code in this corpus contains an underscore, and an escaped one
        defeats identifiers.fold, the course-code boost and every ECE_ regex in
        the parsers. This single flag is the difference between docling being
        usable here and silently poisoning the index.

    `image_placeholder=""`
        The default inserts "<!-- image -->" per figure. That is noise in a
        passage and noise in an embedding.

    `compact_tables=True`
        Drops the column padding from the Markdown table. `_TABLE_RE` matches
        either form, and the padded one costs tokens for nothing.

    `traverse_pictures=True`
        The docs are explicit: required for scanned PDFs processed with
        full-page OCR, where the layout model puts all OCR text as children of
        a top-level PictureItem. Without it such a document extracts as empty.
    """

    name = DOCLING

    # Passed to every export. See the class docstring for why each is set.
    EXPORT_OPTIONS = dict(
        escape_underscores=False,
        image_placeholder="",
        compact_tables=True,
        traverse_pictures=True,
    )

    def available(self) -> bool:
        try:
            from docling.document_converter import DocumentConverter  # noqa: F401
            return True
        except Exception:
            return False

    def _converter(self):
        if DOCLING in _cache:
            return _cache[DOCLING]
        try:
            from docling.document_converter import DocumentConverter
        except Exception as exc:
            raise RuntimeError(
                "docling is installed but `from docling.document_converter "
                "import DocumentConverter` failed. Check the version against "
                "docling-project.github.io/docling/getting_started/quickstart/"
            ) from exc
        _cache[DOCLING] = DocumentConverter()
        return _cache[DOCLING]

    def _export(self, document, **extra) -> str:
        """
        export_to_markdown, degrading if an option is not in this version.

        The options above were added over several releases. Rather than pin a
        version, an unexpected keyword is caught once and the export retried
        plainly -- a slightly worse extraction beats a failed ingest.
        """
        try:
            return document.export_to_markdown(**self.EXPORT_OPTIONS, **extra)
        except TypeError:
            log.warning("docling: export_to_markdown rejected one of %s; "
                        "exporting with defaults. Course codes may come back "
                        "escaped as ECE\\_Y320.",
                        sorted(self.EXPORT_OPTIONS))
            return document.export_to_markdown(**extra)

    def pages(self, path: str | Path) -> list[str]:
        result = self._converter().convert(str(path))
        document = getattr(result, "document", None)
        if document is None or not hasattr(document, "export_to_markdown"):
            raise RuntimeError(
                "docling returned a result without .document.export_to_markdown(). "
                "Check the version against DoclingExtractor.pages()."
            )

        # `DoclingDocument.pages` is a dict[int, PageItem] and
        # export_to_markdown takes `page_no`, so pages are exported properly
        # rather than recovered by splitting the whole document on a separator.
        page_numbers = sorted(getattr(document, "pages", {}) or {})
        if page_numbers:
            out = []
            for number in page_numbers:
                try:
                    out.append(self._export(document, page_no=number).strip())
                except TypeError:
                    # No page_no in this version: fall back to one page.
                    out = []
                    break
            if out:
                return [page for page in out if page]

        return [self._export(document).strip()]


class UnstructuredExtractor:
    """
    Unstructured.io's partitioner.

    Returns typed elements (Title, NarrativeText, Table, ListItem) with page
    numbers, so pages are reconstructed exactly rather than guessed at. Tables
    are asked for as HTML and converted to Markdown, for the same reason as
    docling: the chunker keeps a Markdown table intact.
    """

    name = UNSTRUCTURED

    def available(self) -> bool:
        try:
            from unstructured.partition.auto import partition  # noqa: F401
            return True
        except Exception:
            return False

    def pages(self, path: str | Path) -> list[str]:
        try:
            from unstructured.partition.auto import partition
        except Exception as exc:
            raise RuntimeError(
                "unstructured is installed but "
                "`from unstructured.partition.auto import partition` failed. "
                "PDF support is a separate extra: pip install 'unstructured[pdf]'"
            ) from exc

        elements = partition(
            filename=str(path),
            # hi_res runs the layout model. `fast` is text-only and no better
            # than the native path, so there would be no reason to switch.
            strategy="hi_res",
            infer_table_structure=True,
            languages=["ell", "eng"],
        )

        by_page: dict[int, list[str]] = {}
        for element in elements:
            metadata = getattr(element, "metadata", None)
            page = getattr(metadata, "page_number", None) or 1
            text = self._render(element)
            if text:
                by_page.setdefault(int(page), []).append(text)

        return ["\n\n".join(chunks) for _, chunks in sorted(by_page.items())]

    @staticmethod
    def _render(element) -> str:
        category = getattr(element, "category", "") or type(element).__name__
        metadata = getattr(element, "metadata", None)
        html = getattr(metadata, "text_as_html", None) if metadata else None
        if category == "Table" and html:
            return _html_table_to_markdown(html)
        return (getattr(element, "text", "") or "").strip()


def _html_table_to_markdown(html: str) -> str:
    """
    Minimal HTML table -> Markdown, so the chunker sees a table it recognises.

    Deliberately not a general HTML converter: the input is unstructured's own
    single-table output, and anything cleverer is a dependency for one shape.
    """
    try:
        from bs4 import BeautifulSoup
    except Exception:
        return re.sub(r"<[^>]+>", " ", html).strip()

    soup = BeautifulSoup(html, "html.parser")
    rows: list[list[str]] = []
    for tr in soup.find_all("tr"):
        cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
        if cells:
            rows.append(cells)
    if not rows:
        return soup.get_text(" ", strip=True)

    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |",
           "| " + " | ".join("---" for _ in range(width)) + " |"]
    out += ["| " + " | ".join(r) + " |" for r in rows[1:]]
    return "\n".join(out)


_EXTRACTORS: dict[str, Extractor] = {
    NATIVE: NativeExtractor(),
    DOCLING: DoclingExtractor(),
    UNSTRUCTURED: UnstructuredExtractor(),
}


def available() -> dict[str, bool]:
    """Which backends can actually run here. For the config screen and /health."""
    return {name: ex.available() for name, ex in _EXTRACTORS.items()}


def get(name: str | None = None) -> Extractor:
    """
    The configured extractor, or native if it cannot run.

    Falls back rather than raising: an ingest that produces slightly worse text
    is recoverable, and one that fails at import time on a machine where the
    optional dependency was never installed is a broken deployment.
    """
    if not name:
        from database.config.config import settings
        name = getattr(settings, "EXTRACTOR", NATIVE) or NATIVE

    name = str(name).strip().lower()
    extractor = _EXTRACTORS.get(name)
    if extractor is None:
        log.warning("Unknown EXTRACTOR %r; using %s. Valid: %s",
                    name, NATIVE, ", ".join(BACKENDS))
        return _EXTRACTORS[NATIVE]

    if not extractor.available():
        log.warning("EXTRACTOR is %r but it is not importable; using %s. "
                    "Install it or change the setting.", name, NATIVE)
        return _EXTRACTORS[NATIVE]

    return extractor


def pages(path: str | Path, name: str | None = None) -> list[str]:
    """Extract with the configured backend, falling back on a runtime failure."""
    extractor = get(name)
    try:
        return extractor.pages(path)
    except Exception:
        if extractor.name == NATIVE:
            raise
        log.exception("%s failed on %s; falling back to %s",
                      extractor.name, Path(path).name, NATIVE)
        return _EXTRACTORS[NATIVE].pages(path)