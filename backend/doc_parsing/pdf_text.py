"""PDF text extraction with a Poppler-optional fallback.

`pdftotext` is a Poppler binary, not a Python package, so it is absent on most
Windows machines and pip never supplies it. Both the sniffer and the study
guide parser shelled out to it directly; when it is missing, `_sniff` swallows
the FileNotFoundError, every content marker fails to match, and the PDFs fall
through to the generic catch-all parser. That failure is quiet — records are
still produced, just unstructured ones with no semester, date or room — which
is worse than a crash.

The fallback uses pdfplumber, already required by exam_schedule.py.

Layout mode is not optional here: _CURRICULUM_ROW matches columns separated by
two-or-more spaces, so text extracted in reading order rather than visual order
matches nothing and the curriculum tables vanish silently.
"""

from __future__ import annotations

import logging
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

PAGE_BREAK = "\f"


@lru_cache(maxsize=1)
def have_pdftotext() -> bool:
    found = shutil.which("pdftotext") is not None
    if not found:
        log.info("pdftotext not on PATH; using the pdfplumber fallback. "
                 "Install Poppler for faster, more faithful extraction.")
    return found


# pdfplumber's default x_density (7.25) compresses columns until the two-or-more
# space gaps _CURRICULUM_ROW needs collapse to single spaces. Measured against
# pdftotext on the study guide: default recovers 128 rows after dedenting,
# anything in 4.0-6.0 recovers ~253 of Poppler's 265.
FALLBACK_X_DENSITY = 5.0


def _dedent(text: str) -> str:
    """Strip the common left margin, preserving relative indentation.

    pdftotext starts table rows at column 0; pdfplumber indents the whole page.
    _CURRICULUM_ROW is anchored with ^, so every row misses. Removing the shared
    margin rather than lstrip-ing each line matters because _title_continuation
    compares a line's indent against the title column to decide whether it is a
    wrapped title — per-line stripping would destroy that signal.
    """
    lines = text.split("\n")
    margins = [len(l) - len(l.lstrip()) for l in lines if l.strip()]
    cut = min(margins) if margins else 0
    return "\n".join(l[cut:] if l.strip() else l for l in lines)


def pdf_text(path: str | Path, layout: bool = True,
             first_page: int | None = None,
             last_page: int | None = None, timeout: int = 120) -> str:
    """Whole-document text, pages separated by form feeds.

    Signature mirrors the pdftotext flags the parsers were already passing, so
    callers do not have to care which backend ran.
    """
    path = str(path)
    if have_pdftotext():
        cmd = ["pdftotext"]
        if layout:
            cmd.append("-layout")
        if first_page:
            cmd += ["-f", str(first_page)]
        if last_page:
            cmd += ["-l", str(last_page)]
        cmd += [path, "-"]
        try:
            return subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout, check=True).stdout
        except (subprocess.SubprocessError, OSError) as exc:
            # Present on PATH but unusable — fall through rather than fail,
            # since the fallback can still do the job.
            log.warning("pdftotext failed on %s (%s); falling back", path, exc)

    return _plumber_text(path, layout, first_page, last_page)


def _plumber_text(path: str, layout: bool, first_page: int | None,
                  last_page: int | None) -> str:
    import pdfplumber

    pages: list[str] = []
    with pdfplumber.open(path) as pdf:
        lo = (first_page or 1) - 1
        hi = last_page or len(pdf.pages)
        for page in pdf.pages[lo:hi]:
            try:
                text = page.extract_text(layout=layout,
                                         x_density=FALLBACK_X_DENSITY) or ""
            except TypeError:
                # pdfplumber < 0.7.5 has neither layout nor x_density
                text = page.extract_text() or ""
            except Exception as exc:
                log.warning("%s page extraction failed: %s", path, exc)
                text = ""
            pages.append(_dedent(text) if layout else text)
    return PAGE_BREAK.join(pages)


def pdf_pages(path: str | Path, layout: bool = True) -> list[str]:
    """Per-page text. Replaces `_pages()`'s split on the form feed."""
    return pdf_text(path, layout=layout).split(PAGE_BREAK)


def sniff_text(path: str | Path, pages: int = 4) -> str:
    """First few pages, for content-marker routing.

    Returns "" on any failure so a corrupt file cannot take down routing — the
    caller then falls through to the next route, and ultimately to generic.
    """
    if Path(path).suffix.lower() != ".pdf":
        return ""
    try:
        return pdf_text(path, layout=False, first_page=1, last_page=pages)
    except Exception as exc:
        log.warning("could not read %s: %s", Path(path).name, exc)
        return ""