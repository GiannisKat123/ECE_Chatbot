"""Routing: file -> parser, then dedupe and cross-link.

Two changes driven by "other files can be uploaded too":

1. **Routing always resolves.** There is no `None` case any more. Every
   file gets a parser, and the generic one is the last route in the list,
   matching everything. The previous behaviour — return `None`, skip the
   file, log nothing — meant a newly uploaded document quietly did not
   exist as far as the bot was concerned. That is the worst failure mode
   available here, because it is indistinguishable from "the answer isn't
   in the documents".

2. **Detection is content-first, filename-second.** A specific parser
   claims a file by recognising its *contents*. `monasept2026_v1.pdf`,
   `exams_october_FINAL_v3.pdf` and `πρόγραμμα.pdf` all route to the exam
   parser because all three contain "ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΤΙΚΗΣ ΠΕΡΙΟΔΟΥ".
   JSON is claimed by schema for the same reason: `staff.json` renamed to
   `people_2027.json` still routes to the staff parser, because what
   identifies it is that its objects carry a `staff_category`.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from doc_parsing.models import Record
from funcs.rag.normalize import norm_text, norm_title
from doc_parsing import (exam_schedule, generic, json_sources, study_guide,
                         timetable)
from doc_parsing.pdf_text import sniff_text

log = logging.getLogger(__name__)

Parser = Callable[[str], Iterator[Record]]


@dataclass
class Route:
    name: str
    parser: Parser
    tier: int
    suffixes: tuple[str, ...] = ()
    content_markers: tuple[str, ...] = ()      # claim by PDF text
    json_keys: tuple[str, ...] = ()            # claim by JSON schema
    filename_pattern: str | None = None        # documentation / tie-break only
    catch_all: bool = False

    def matches(self, path: Path) -> bool:
        if self.catch_all:
            return True
        if self.suffixes and path.suffix.lower() not in self.suffixes:
            return False
        if self.json_keys:
            return _json_has_keys(path, self.json_keys)
        if self.content_markers:
            return _sniff(path, self.content_markers)
        return False


ROUTES: list[Route] = [
    Route(
        name="exam_schedule",
        parser=exam_schedule.parse,
        tier=1,
        suffixes=(".pdf",),
        content_markers=("ΠΡΟΓΡΑΜΜΑ ΕΞΕΤΑΣΤΙΚΗΣ ΠΕΡΙΟΔΟΥ",),
        filename_pattern=r"(mona|ziga|exam|εξεταστικ)",
    ),
    Route(
        name="timetable",
        parser=timetable.parse,
        tier=1,
        suffixes=(".pdf",),
        # Both the winter and the spring programme. Listed BEFORE study_guide
        # because the guide's markers are broad enough that a timetable
        # mentioning "ΠΕΡΙΕΧΟΜΕΝΟ ΜΑΘΗΜΑΤΩΝ" anywhere would be claimed by it.
        content_markers=("ΠΡΟΓΡΑΜΜΑ ΧΕΙΜΕΡΙΝΟΥ ΕΞΑΜΗΝΟΥ",
                         "ΠΡΟΓΡΑΜΜΑ ΕΑΡΙΝΟΥ ΕΞΑΜΗΝΟΥ"),
        filename_pattern=r"(ωρολογιο|earino|xeimerino|χειμεριν|εαριν)",
    ),
    Route(
        name="study_guide",
        parser=study_guide.parse,
        tier=1,
        suffixes=(".pdf",),
        content_markers=("ΟΔΗΓΟΣ ΠΡΟΠΤΥΧΙΑΚΩΝ ΣΠΟΥΔΩΝ", "ΠΕΡΙΕΧΟΜΕΝΟ ΜΑΘΗΜΑΤΩΝ"),
    ),
    Route(
        name="staff_json",
        parser=json_sources.parse_staff,
        tier=1,
        suffixes=(".json",),
        json_keys=("staff_category",),
    ),
    Route(
        name="navigation_json",
        parser=json_sources.parse_navigation,
        tier=1,
        suffixes=(".json",),
        json_keys=("page_link",),
    ),
    # Always last, always matches. This is what makes the pipeline safe to
    # point at a directory whose future contents you do not control.
    Route(name="generic", parser=generic.parse, tier=2, catch_all=True),
]


def _sniff(path: Path, markers: tuple[str, ...], pages: int = 4) -> bool:
    if path.suffix.lower() != ".pdf":
        return False
    text = sniff_text(path, pages)
    if not text:
        return False
    haystack = norm_text(text)
    return any(norm_text(m) in haystack for m in markers)


def _json_has_keys(path: Path, keys: tuple[str, ...]) -> bool:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return False
    for item in _first_objects(data, limit=5):
        flat = set(item) | {
            k for v in item.values() if isinstance(v, dict) for k in v
        }
        if all(k in flat for k in keys):
            return True
    return False


def _first_objects(node, limit: int, depth: int = 0):
    if depth > 3:
        return
    if isinstance(node, list):
        for item in node[:limit]:
            if isinstance(item, dict):
                yield item
    elif isinstance(node, dict):
        for value in node.values():
            yield from _first_objects(value, limit, depth + 1)


def pick_route(path: str | Path) -> Route:
    """Always returns a Route. The generic one is the floor."""
    p = Path(path)
    for route in ROUTES:
        try:
            if route.matches(p):
                return route
        except Exception as exc:
            log.warning("route %s errored on %s: %s", route.name, p.name, exc)
    return ROUTES[-1]


def load_dir(directory: str | Path) -> list[Record]:
    """Parse every file in a directory. Nothing is skipped silently."""
    records: list[Record] = []
    for path in sorted(Path(directory).iterdir()):
        if path.is_dir() or path.name.startswith("."):
            continue
        route = pick_route(path)
        try:
            produced = list(route.parser(str(path)))
        except Exception as exc:
            # One malformed upload must not take down the whole index build.
            log.error("%s failed under parser %s: %s", path.name, route.name, exc)
            produced = []

        if not produced:
            log.warning("%s produced 0 records (parser: %s)", path.name, route.name)
        elif route.tier > 1:
            log.info(
                "%s -> generic parser (%d records). Worth a specific parser "
                "if this document gets queried often.", path.name, len(produced)
            )
        records.extend(produced)
    return dedupe(records)


def routing_report(directory: str | Path) -> list[dict]:
    """What each file routed to and how much it produced, for `cli inspect`."""
    rows = []
    for path in sorted(Path(directory).iterdir()):
        if path.is_dir() or path.name.startswith("."):
            continue
        route = pick_route(path)
        try:
            n, error = len(list(route.parser(str(path)))), ""
        except Exception as exc:
            n, error = 0, f"{type(exc).__name__}: {exc}"[:70]
        rows.append({
            "file": path.name, "parser": route.name,
            "tier": route.tier, "records": n, "error": error,
        })
    return rows


def dedupe(records: Iterable[Record]) -> list[Record]:
    """Collapse the same fact appearing in several files.

    The September schedule ships both as a merged all-semesters PDF and as
    an even-semesters-only PDF; ~59 exams are in both. Without this, every
    query about a 2nd-semester exam returns the same answer twice and eats
    half the context window doing it.
    """
    seen: dict[str, Record] = {}
    for rec in records:
        prior = seen.get(rec.node_id)
        if prior is None:
            seen[rec.node_id] = rec
            continue
        if prior.content_hash != rec.content_hash:
            keep, drop = _prefer(prior, rec)
            keep.metadata["conflicting_source"] = drop.source_file
            seen[rec.node_id] = keep
    return list(seen.values())


def _prefer(a: Record, b: Record) -> tuple[Record, Record]:
    """Same identity, different content — which one wins.

    Tier first: a specific parser's version of a fact beats the generic
    parser's version of the same fact, always. This matters when someone
    uploads a file that a tier-1 parser partially claims and the generic
    parser would otherwise also have produced rows for.
    """
    tier_a = a.metadata.get("tier", 1)
    tier_b = b.metadata.get("tier", 1)
    if tier_a != tier_b:
        return (a, b) if tier_a < tier_b else (b, a)
    return (a, b) if len(a.text) >= len(b.text) else (b, a)


def cross_link(records: list[Record]) -> list[Record]:
    """Attach the study guide's course code to exam records.

    The exam PDF names courses in shouty unaccented Greek and never gives a
    code; the study guide gives codes and title-case names. Joining them on
    the normalized title lets a student ask "τι ύλη έχει το μάθημα που
    εξετάζεται την Τρίτη;" and get both the schedule and the syllabus.
    """
    by_title: dict[str, str] = {}
    for rec in records:
        if rec.kind in ("course_syllabus", "curriculum_row"):
            code = rec.metadata.get("course_code")
            title = norm_title(rec.metadata.get("course"))
            if code and title:
                by_title.setdefault(title, code)

    titles = list(by_title)
    for rec in records:
        if rec.kind != "exam" or rec.metadata.get("course_code"):
            continue
        target = norm_title(rec.metadata.get("course", ""))
        code = by_title.get(target) or _fuzzy(target, titles, by_title)
        if code:
            rec.metadata["course_code"] = code
    return records


def _fuzzy(target: str, titles: list[str], by_title: dict[str, str]) -> str | None:
    """Substring containment, then token overlap.

    Exam titles are often a slash-joined pair of the current and the legacy
    course name ("ΨΗΦΙΑΚΗ ΛΟΓΙΚΗ/ΕΙΣΑΓΩΓΗ ΣΤΗ ΨΗΦΙΑΚΗ ΛΟΓΙΚΗ"), so exact
    equality misses a lot. Deliberately conservative: a wrong code is worse
    than no code, because it would splice the wrong syllabus onto an exam.
    """
    if not target:
        return None
    for part in re.split(r"\s*/\s*", target):
        part = part.strip()
        if part in by_title:
            return by_title[part]
    best, best_score = None, 0.0
    tokens = set(target.split())
    for title in titles:
        other = set(title.split())
        if not other:
            continue
        score = len(tokens & other) / len(tokens | other)
        if score > best_score:
            best, best_score = title, score
    return by_title[best] if best and best_score >= 0.75 else None