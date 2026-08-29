"""
Two things I cannot explain from the eval output alone.

1. ΟΜΑΔΑ Β banners. "Ποια μαθήματα Ομάδας Α έχει η κατεύθυνση Έξυπνα Δίκτυα στο
   7ο" returned FIVE courses where the truth is three -- and the two extras
   (ECE_ΒΚ705, ECE_ΒΚ707) should be Ομάδα Β. If the Β banner is not being
   recognised, every row after it stays tagged Α and the filter cannot help.

2. `last`. The diagnostic showed aggregation.run() producing the correct
   2026-09-24 block for "Ποια είναι η τελευταία εξέταση της περιόδου;", yet the
   eval answer has been byte-identical across three runs (23/09, ΒΟΒΟ).
   Generation is temperature 0, so an identical answer means an identical
   prompt -- the block is not reaching it. `first` DID change, on the same code
   path.

Run from the project root:  python probe_group_and_last.py
"""

from __future__ import annotations

import re

from database.helpers.transaction_management import transactional


@transactional
def probe(session) -> None:
    from funcs import aggregation, structured, indexing
    from doc_parsing.study_guide import _GROUP, _SEM_TABLE, _TRACK, _pages
    from doc_parsing.registry import pick_route
    from funcs.rag.normalize import norm_text
    from database.config.config import settings
    from pathlib import Path

    print("=" * 74)
    print("1. Which ΟΜΑΔΑ banners does _GROUP actually see?")
    print("=" * 74)
    guide = next(
        (p for p in sorted(Path(settings.UPLOAD_DIR).iterdir())
         if p.suffix.lower() == ".pdf" and pick_route(p).name == "study_guide"),
        None,
    )
    if guide is None:
        print("   study guide not found in UPLOAD_DIR")
    else:
        pages = _pages(str(guide))
        for pageno, page in enumerate(pages, start=1):
            for line in page.split("\n"):
                folded = norm_text(line)
                if "ΟΜΑΔΑ" not in folded and "ΟΜΑΔΑΣ" not in folded:
                    continue
                m = _GROUP.match(folded)
                letter = (m.group(1) or m.group(2)) if m else None
                mark = f"-> {letter}" if letter else "-> NOT RECOGNISED"
                print(f"   [p{pageno}] {mark:20} {line.strip()[:60]!r}")

    print()
    print("=" * 74)
    print("2. What is stored for the 7th semester of Έξυπνα Δίκτυα?")
    print("=" * 74)
    try:
        tracks = structured.distinct(session, "track", kind="curriculum_row")
        target = next((t for t in tracks if "ΕΞΥΠΝΑ" in norm_text(t)), None)
        print(f"   track value: {target!r}")
        if target:
            for group in ("Α", "Β"):
                rows = structured.records(session, kind="curriculum_row",
                                          semester=7, track=target, group=group)
                codes = [(r.chunk_metadata or {}).get("course_code") for r in rows]
                print(f"   Ομάδα {group}: {len(rows)} rows  {codes}")
            rows = structured.records(session, kind="curriculum_row",
                                      semester=7, track=target)
            print(f"   no group filter: {len(rows)} rows")
            print("   expected: Ομάδα Α = 3 (ΒΚ701, ΒΚ702, ΒΚ704)")
    except Exception as exc:
        print(f"   {type(exc).__name__}: {exc}")

    print()
    print("=" * 74)
    print("3. Does the `last` block reach the prompt?")
    print("=" * 74)
    question = "Ποια είναι η τελευταία εξέταση της περιόδου;"
    print(f"   detect(): {aggregation.detect(question)}")
    block = aggregation.run(session, question)
    print(f"   run() -> {'BLOCK' if block else 'None'}")
    if block:
        for line in block.split("\n")[:5]:
            print(f"      {line[:100]}")

    # the same call the answer path makes
    ctx = indexing._structured_context(session, question)
    print(f"\n   indexing._structured_context() -> {'BLOCK' if ctx else 'None'}")
    if ctx and block and ctx.split("\n")[0] != block.split("\n")[0]:
        print("   ^ differs from run() -- something else is producing it")
    if block and not ctx:
        print("   ^ run() produces a block but _structured_context drops it.")
        print("     That is the bug: look at the filtering between them.")


if __name__ == "__main__":
    probe()