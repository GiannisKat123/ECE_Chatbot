"""
The scraped department website: `navigation_page_info_clean.json`.

A thin parser over `json_sources`, for the same reason `staff_json` is one:
the health band is per-parser and this file contains no staff records. See the
note in `staff_json`.
"""

from __future__ import annotations

from pathlib import Path
from typing import Iterator

from doc_parsing.parsers import json_sources
from doc_parsing.records import Record

KIND = "navigation_json"

# 76 rows in the current scrape, two of which are empty and are dropped.
EXPECTED = {"webpage": (10, 500)}


def score(probe) -> float:
    base = json_sources.envelope_score(probe)
    if not base:
        return 0.0
    share = json_sources.kind_share(probe, json_sources._PAGE_KINDS)
    if share < 0.5:
        return 0.0
    return min(1.0, base + 0.4 * share)


def parse(path: str | Path) -> Iterator[Record]:
    return json_sources.parse(path)