"""
The scraped staff directory: `staff.json`.

A thin parser over `json_sources`, which holds the record shaping both scrape
files share. What lives here is the part that must NOT be shared: the score
that recognises this file specifically, and the health band.

WHY THE BAND HAS TO BE SEPARATE
-------------------------------
`ingestion._health` requires every band a parser declares to be met. One
parser covering both scrapes declared `staff` AND `webpage` bands, and the two
files are disjoint -- this one has 83 staff and no pages. It failed the
`webpage: 0 (expected 3-500)` check on every ingest, was declared implausible,
and fell back to the general chunker, losing the `fields_empty` chain that
stops the model inventing an office. The band belongs to the parser, so the
parser has to be per-document.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from doc_parsing.parsers import json_sources
from doc_parsing.records import Record

KIND = "staff_json"

# 83 people in the current scrape. The floor is what matters: a scrape that
# returns a handful of rows because the site changed should be caught, and a
# department that grows is not a problem.
EXPECTED = {"staff": (20, 500)}


def score(probe) -> float:
    base = json_sources.envelope_score(probe)
    if not base:
        return 0.0
    share = json_sources.kind_share(probe, json_sources._STAFF_KINDS)
    if share < 0.5:
        return 0.0
    return min(1.0, base + 0.4 * share)


def parse(path: str | Path) -> Iterator[Record]:
    return json_sources.parse(path)