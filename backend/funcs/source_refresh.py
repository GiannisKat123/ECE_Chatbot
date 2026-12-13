"""
Daily refresh of the scraped sources (``funcs.source_refresh``).

Once a day, at ``SOURCE_REFRESH_TIME`` in ``SOURCE_REFRESH_TIMEZONE``
(default 03:00 Europe/Athens), this module:

1. scrapes the department website (``scripts.parse_website_data``) and the
   staff pages (``scripts.staff_data_scraping_new_website`` +
   ``scripts.process_staff_json_files``);
2. finds the existing Document for each source by name (``staff_new.json``,
   ``navigation_page_info.json`` / ``navigation_page_info_clean.json``;
   configurable), reads its stored file, and upserts the scrape onto it
   record by record, matched on a stable key (page URL / profile URL);
3. if the result differs from what is stored, replaces the stored file and
   re-ingests the document through the SAME path as the dashboard's
   upload/reindex (``funcs.create_doc_chunks``), which swaps the document's
   vectors in the corpus index and rewrites its chunk rows;
4. if no such Document exists yet, creates one (as an upload would) and
   ingests it.

WHY IN-PROCESS, NOT CRON OR A SEPARATE CONTAINER
-------------------------------------------------
The vector index (``funcs.rag.store``) is an in-memory LlamaIndex object owned
by the web process; it is written to ``INDEX_DIR`` by rewriting the whole
directory from memory on every change. A second process that wrote to
``INDEX_DIR`` would be invisible to the running API and then overwritten by the
API's next persist. So the refresh has to run inside the process that owns the
index. Deployment runs gunicorn with exactly one worker (``-w 1``,
deploy/Dockerfile), which makes a scheduler thread in that worker the single
owner. A file lock in ``INDEX_DIR`` stops a second worker from running it too,
should the worker count ever be raised.

The scheduler is a plain daemon thread using ``zoneinfo`` (no new dependency
beyond ``tzdata``). It sleeps in steps of at most an hour and recomputes the
next run each time, so clock changes and DST are handled.

WHAT IS PROTECTED AGAINST
-------------------------
* **Partial scrapes.** A page or profile that failed to load keeps its previous
  record; a listing that failed keeps its whole group (see
  ``scripts.scrape_common.merge_records``). Only things the site no longer
  lists are removed.
* **Broken scrapes.** The merged result must have at least the parser's
  minimum record count (``staff_json``: 20, ``navigation_json``: 10) and at
  least ``SOURCE_REFRESH_MIN_RATIO`` (default 0.5) of the previous count.
  Otherwise the source is left as it was and the run reports it.
* **No-op runs.** If the merged file is byte-identical to the stored one and
  the document is ``ready``, nothing is re-embedded.
* **Failed re-ingest.** The previous file is restored and ingested again, so a
  bad night leaves yesterday's data searchable rather than a ``failed``
  document.
* **Overlap.** A manual run while a scheduled one is in progress is refused.

What the admin set on the document (name, description, link, index, the
"selected" toggle) is never changed by an update; only the file and its
chunks are.
"""
from __future__ import annotations

import hashlib
import io
import json
import logging
import shutil
import threading
import time as _time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterator
from uuid import UUID
from zoneinfo import ZoneInfo

from database.config.config import settings
from database.entities.document import Document, DocumentStatus
from funcs import funcs, warmup
from funcs.storage import UploadRejected, delete_file, save_upload, verify_extractable

log = logging.getLogger(__name__)


class RefreshRejected(RuntimeError):
    """The scrape looks broken; the stored document was left untouched."""


# ------------------------------------------------------------------ sources

@dataclass(frozen=True)
class SourceSpec:
    """
    One scraped source and the Document it feeds.

    Attributes:
        key:           Short name used in logs and the status report.
        document_names: Names an existing Document may have (case-insensitive);
                       the first one is used when creating it.
        link:          Public URL stored on a newly created Document.
        description:   Description for a newly created Document (the document
                       router reads it to decide which questions it answers).
        min_records:   Fewest records a plausible result can have.
        scrape:        Function(session) -> ScrapeResult.
    """
    key: str
    document_names: tuple[str, ...]
    link: str
    description: str
    min_records: int
    scrape: Callable


def _scrape_pages(session):
    """Website pages and announcements."""
    from scrape_data.parse_website_data import scrape_site
    return scrape_site(session=session)


def _scrape_staff(session):
    """Staff of every scraped category, as envelope records."""
    from scrape_data.process_staff_json_files import build_staff_result
    from scrape_data.staff_data_scraping_new_website import scrape_staff
    return build_staff_result(scrape_staff(session=session))


def _names(value: str) -> tuple[str, ...]:
    """Comma-separated setting -> tuple of non-empty names."""
    return tuple(n.strip() for n in value.split(",") if n.strip())


def sources() -> list[SourceSpec]:
    """The sources refreshed every day, built from the current settings."""
    return [
        SourceSpec(
            key="website",
            document_names=_names(settings.SOURCE_REFRESH_PAGES_DOCUMENT),
            link="https://www.ece.upatras.gr/",
            description=(
                "Σελίδες του ιστότοπου του Τμήματος ΗΜ&ΤΥ και οι πρόσφατες "
                "ανακοινώσεις: σπουδές, κανονισμοί, γραμματεία, υπηρεσίες, νέα."
            ),
            min_records=10,  # navigation_json.EXPECTED lower bound
            scrape=_scrape_pages,
        ),
        SourceSpec(
            key="staff",
            document_names=_names(settings.SOURCE_REFRESH_STAFF_DOCUMENT),
            link="https://www.ece.upatras.gr/didaktiko-prosopiko/",
            description=(
                "Προσωπικό του Τμήματος ΗΜ&ΤΥ: μέλη ΔΕΠ, ΕΔΙΠ, ΚΥΠΕΣ, ομότιμοι "
                "και διοικητικό προσωπικό, με email, τηλέφωνο, ώρες "
                "συνεργασίας, βαθμίδα και εργαστήριο."
            ),
            min_records=20,  # staff_json.EXPECTED lower bound
            scrape=_scrape_staff,
        ),
    ]


# ------------------------------------------------------------- documents

def _find_document(spec: SourceSpec) -> Document | None:
    """
    The existing Document for a source, matched by name.

    If several match (the file was uploaded twice), the ready, most recently
    updated one is used and the others are named in a warning.
    """
    wanted = {n.casefold() for n in spec.document_names}
    matches = [d for d in funcs.get_docs() if (d.name or "").strip().casefold() in wanted]
    if not matches:
        return None
    epoch = datetime.min.replace(tzinfo=timezone.utc)
    matches.sort(
        key=lambda d: (d.status == DocumentStatus.READY.value, d.updated_on or epoch),
        reverse=True,
    )
    if len(matches) > 1:
        log.warning("%s: %d documents named %s; updating %s and leaving %s",
                    spec.key, len(matches), "/".join(spec.document_names), matches[0].id,
                    ", ".join(str(d.id) for d in matches[1:]))
    return matches[0]


def _read_records(path: str | None) -> list[dict]:
    """The records of a stored source file; [] if missing or unreadable."""
    if not path or not Path(path).exists():
        return []
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        log.exception("Stored file %s is not valid JSON; treating it as empty", path)
        return []
    return data if isinstance(data, list) else []


def _ingest(document_id: UUID) -> int:
    """
    Chunk, embed and index one document, as the upload route's background task
    does; marks it 'failed' and re-raises on error.
    """
    funcs.set_doc_status(document_id=document_id, status=DocumentStatus.PROCESSING.value)
    try:
        n = funcs.create_doc_chunks(document_id=document_id)
    except Exception as exc:
        funcs.set_doc_status(document_id=document_id,
                             status=DocumentStatus.FAILED.value, error_message=str(exc))
        raise
    log.info("Indexed document %s (%d chunks)", document_id, n)
    return n


def _create_document(spec: SourceSpec, payload: bytes) -> tuple[UUID, int]:
    """Store ``payload`` as a new Document and ingest it."""
    name = spec.document_names[0]
    doc = Document(
        name=name,
        type="json",
        index_name=settings.SOURCE_REFRESH_INDEX_NAME,
        link=spec.link,
        description=spec.description,
    )
    saved = save_upload(io.BytesIO(payload), name, doc.id)
    try:
        verify_extractable(saved["storage_path"])
        doc.storage_path = saved["storage_path"]
        doc.checksum = saved["checksum"]
        doc.size_bytes = saved["size_bytes"]
        doc.type = saved["type"]
        funcs.create_doc(document=doc)
    except Exception:
        delete_file(saved["storage_path"])
        raise
    return doc.id, _ingest(doc.id)


def _replace_document(spec: SourceSpec, doc: Document, payload: bytes) -> int:
    """
    Replace an existing Document's file with ``payload`` and re-ingest it.

    On failure the previous file is put back and ingested again, so the
    document stays searchable with yesterday's content; the original error is
    re-raised.
    """
    old_path = doc.storage_path
    backup: Path | None = None
    if old_path and Path(old_path).exists():
        backup = Path(f"{old_path}.previous")
        shutil.copy2(old_path, backup)

    saved = save_upload(io.BytesIO(payload), spec.document_names[0], doc.id)
    try:
        verify_extractable(saved["storage_path"])
        funcs.update_doc(document_id=doc.id, storage_path=saved["storage_path"],
                         checksum=saved["checksum"], size_bytes=saved["size_bytes"])
        n = _ingest(doc.id)
    except Exception:
        log.exception("%s: re-ingest failed; restoring the previous file", spec.key)
        if backup is not None:
            shutil.copy2(backup, old_path)
            if old_path != saved["storage_path"]:
                delete_file(saved["storage_path"])
            funcs.update_doc(document_id=doc.id, storage_path=old_path,
                             checksum=doc.checksum, size_bytes=doc.size_bytes)
            try:
                _ingest(doc.id)
            except Exception:
                log.exception("%s: restoring the previous version failed too", spec.key)
        raise
    finally:
        if backup is not None:
            backup.unlink(missing_ok=True)

    # The upload directory moved since the original upload: drop the old copy.
    if old_path and old_path != saved["storage_path"]:
        delete_file(old_path)
    return n


def _snapshot(spec: SourceSpec, payload: bytes) -> None:
    """Keep the latest merged file in SCRAPE_DIR for inspection; never fatal."""
    try:
        folder = Path(settings.SCRAPE_DIR)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / spec.document_names[0]).write_bytes(payload)
    except Exception:
        log.warning("Could not write the %s snapshot", spec.key, exc_info=True)


def refresh_source(spec: SourceSpec, session) -> dict:
    """
    Scrape one source and upsert it into its Document.

    Returns a report: ``status`` (created / updated / unchanged), the
    document id, chunk count and the per-record counts from the merge.

    Raises:
        RefreshRejected: the result failed the plausibility checks; nothing
            was changed.
        Exception: scraping or ingestion errors (after restoring the previous
            version, see ``_replace_document``).
    """
    from scrape_data.scrape_common import merge_records

    result = spec.scrape(session)
    doc = _find_document(spec)
    previous = _read_records(doc.storage_path) if doc else []
    merged, report = merge_records(previous, result)
    report["failed_pages"] = len(result.failed_keys)
    report["failed_groups"] = sorted(result.failed_groups)
    report["records"] = len(merged)

    floor = max(spec.min_records,
                int(len(previous) * settings.SOURCE_REFRESH_MIN_RATIO))
    if len(merged) < floor:
        raise RefreshRejected(
            f"{spec.key}: only {len(merged)} records (previous {len(previous)}, "
            f"minimum {floor}); the site layout has probably changed. "
            f"The stored document was not touched."
        )

    payload = json.dumps(merged, ensure_ascii=False, indent=2).encode("utf-8")
    _snapshot(spec, payload)
    checksum = hashlib.sha256(payload).hexdigest()

    if doc is None:
        doc_id, n = _create_document(spec, payload)
        return {"status": "created", "document_id": str(doc_id), "chunks": n, **report}

    if doc.checksum == checksum and doc.status == DocumentStatus.READY.value:
        return {"status": "unchanged", "document_id": str(doc.id),
                "chunks": doc.n_chunks, **report}

    n = _replace_document(spec, doc, payload)
    return {"status": "updated", "document_id": str(doc.id), "chunks": n, **report}


# ------------------------------------------------------------- one run

_run_lock = threading.Lock()
_state: dict = {"running": False, "last_run": None, "next_run": None}


@contextmanager
def _process_lock() -> Iterator[bool]:
    """
    Exclusive lock across processes (a file in INDEX_DIR), yielding whether it
    was acquired. Always acquired where ``fcntl`` does not exist (Windows dev).
    """
    try:
        import fcntl
    except ImportError:
        yield True
        return
    path = Path(settings.INDEX_DIR) / ".source_refresh.lock"
    with open(path, "w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _wait_for_warmup(limit_seconds: int = 1800) -> None:
    """Block until the models and index are loaded; raise if warm-up failed."""
    deadline = _time.monotonic() + limit_seconds
    while True:
        state = warmup.status()
        if state.get("ready"):
            return
        if state.get("finished"):
            raise RuntimeError("warm-up failed; not refreshing sources")
        if _time.monotonic() > deadline:
            raise RuntimeError("warm-up did not finish in time; not refreshing sources")
        _time.sleep(10)


def refresh_sources(trigger: str = "schedule") -> dict:
    """
    Run the whole refresh once: every source, each independently.

    A failure in one source is logged and reported and does not stop the
    others. Returns the run report (also kept for ``status()``), or
    ``{"status": "busy"}`` if a run is already in progress.
    """
    if not _run_lock.acquire(blocking=False):
        return {"status": "busy"}
    try:
        with _process_lock() as acquired:
            if not acquired:
                log.info("Source refresh already running in another process")
                return {"status": "busy"}
            _state["running"] = True
            started = datetime.now(timezone.utc)
            report: dict = {"trigger": trigger, "started_at": started.isoformat(),
                            "sources": {}}
            try:
                _wait_for_warmup()
                from scrape_data.scrape_common import make_session
                session = make_session(str(Path(settings.SCRAPE_DIR) / "ca_bundle.pem"))
                for spec in sources():
                    try:
                        report["sources"][spec.key] = refresh_source(spec, session)
                        log.info("Source refresh %s: %s", spec.key, report["sources"][spec.key])
                    except Exception as exc:
                        log.exception("Source refresh %s failed", spec.key)
                        report["sources"][spec.key] = {"status": "failed", "error": str(exc)}
            except Exception as exc:
                log.exception("Source refresh failed before scraping")
                report["error"] = str(exc)
            report["finished_at"] = datetime.now(timezone.utc).isoformat()
            failed = report.get("error") or any(
                s.get("status") == "failed" for s in report["sources"].values())
            report["status"] = "failed" if failed else "ok"
            _state["last_run"] = report
            return report
    finally:
        _state["running"] = False
        _run_lock.release()


def trigger_now() -> bool:
    """Start a run in a background thread; False if one is already running."""
    if _run_lock.locked():
        return False
    threading.Thread(target=refresh_sources, kwargs={"trigger": "manual"},
                     name="source-refresh-manual", daemon=True).start()
    return True


# --------------------------------------------------------------- scheduler

def parse_time(value: str) -> time:
    """'HH:MM' -> datetime.time; raises ValueError otherwise."""
    hours, minutes = value.strip().split(":")
    return time(int(hours), int(minutes))


def next_run_after(now: datetime, at: time, tz: ZoneInfo) -> datetime:
    """
    The first ``at`` (wall-clock time in ``tz``) strictly after ``now``.

    Compared as instants, not wall-clock values, so DST changes behave: on the
    night the clocks go forward a non-existent 03:00 runs at 04:00, and on the
    night they go back the repeated hour runs once.
    """
    local = now.astimezone(tz)
    day = local.date()
    for _ in range(3):
        candidate = datetime.combine(day, at, tzinfo=tz)
        if candidate.timestamp() > now.timestamp():
            return candidate
        day += timedelta(days=1)
    raise AssertionError("unreachable")


_stop = threading.Event()
_thread: threading.Thread | None = None


def _loop(at: time, tz: ZoneInfo) -> None:
    """Scheduler thread: sleep until the next run time, run, repeat."""
    while not _stop.is_set():
        target = next_run_after(datetime.now(timezone.utc), at, tz)
        _state["next_run"] = target.isoformat()
        log.info("Next source refresh at %s", target.isoformat())
        # Sleep in steps so a changed system clock or a suspended host does
        # not push the run off by hours.
        while not _stop.is_set():
            remaining = target.timestamp() - _time.time()
            if remaining <= 0:
                break
            _stop.wait(min(remaining, 3600))
        if _stop.is_set():
            return
        try:
            refresh_sources(trigger="schedule")
        except Exception:  # refresh_sources reports its own errors
            log.exception("Scheduled source refresh crashed")


def start_scheduler() -> None:
    """
    Start the daily scheduler thread (called from main's lifespan).

    Does nothing when ``SOURCE_REFRESH_ENABLED`` is false or it is already
    running. With ``SOURCE_REFRESH_ON_START`` a run is also started at once
    (it waits for warm-up first).
    """
    global _thread
    if not settings.SOURCE_REFRESH_ENABLED:
        log.info("Daily source refresh disabled (SOURCE_REFRESH_ENABLED=false)")
        return
    if _thread is not None and _thread.is_alive():
        return
    at = parse_time(settings.SOURCE_REFRESH_TIME)
    tz = ZoneInfo(settings.SOURCE_REFRESH_TIMEZONE)
    _stop.clear()
    _thread = threading.Thread(target=_loop, args=(at, tz),
                               name="source-refresh-scheduler", daemon=True)
    _thread.start()
    if settings.SOURCE_REFRESH_ON_START:
        trigger_now()


def stop_scheduler() -> None:
    """Stop the scheduler thread (a run in progress finishes in the background)."""
    _stop.set()


def status() -> dict:
    """What ``GET /config/source-refresh`` returns."""
    return {
        "enabled": settings.SOURCE_REFRESH_ENABLED,
        "time": settings.SOURCE_REFRESH_TIME,
        "timezone": settings.SOURCE_REFRESH_TIMEZONE,
        "next_run": _state["next_run"],
        "running": _state["running"],
        "last_run": _state["last_run"],
    }
