"""
Turn scraped staff (raw person dicts) into the ingestion envelope of staff.json.

``build_staff_result(result)`` is what the daily refresh
(``funcs.source_refresh``) calls on the output of
``staff_data_scraping_new_website.scrape_staff``: each person becomes
``{id, key, page_context, metadata}`` with a Greek text block, and the scrape's
failed profiles and groups are passed through so the refresh keeps their
previous version.

Run by hand from ``backend/`` after the scraper, to rebuild staff.json from the
per-category files::

    python -m scrape_data.process_staff_json_files
"""
from __future__ import annotations

import json
import os

from scrape_data.scrape_common import ScrapeResult, record_key, stable_id

OUT_DIR = "./scrape_data/files/staff"
SOURCE_FILE = "staff_new.json"

#: Per-category files written by the scraper, and the category of each (used
#: only for files from older runs whose rows carry no ``staff_category``).
FILE_TO_CATEGORY = {
    "administrative_staff": "Διοικητικό Προσωπικό",
    "dep": "Μέλη Διδακτικού Ερευνητικού Προσωπικού",
    "edip": "Μέλη Εργαστηριακού Διδακτικού Προσωπικού",
    "etep": "Μέλη Ειδικού Τεχνικού Εργαστηριακού Προσωπικού",
    "omotimoi": "Ομότιμοι Καθηγητές",
    "kypes": "Κέντρο Υπολογιστικών και Επικοινωνιακών Συστημάτων (ΚΥΠΕΣ)",
}

#: The department page that lists each category.
STAFF_LINKS = {
    "Ομότιμοι Καθηγητές": "https://www.ece.upatras.gr/omotimoi-kathigites/",
    "Μέλη Εργαστηριακού Διδακτικού Προσωπικού": "https://www.ece.upatras.gr/didaktiko-prosopiko/",
    "Μέλη Ειδικού Τεχνικού Εργαστηριακού Προσωπικού": "https://www.ece.upatras.gr/didaktiko-prosopiko/",
    "Διοικητικό Προσωπικό": "https://www.ece.upatras.gr/dioikitiko-prosopiko/",
    "Μέλη Διδακτικού Ερευνητικού Προσωπικού": "https://www.ece.upatras.gr/didaktiko-prosopiko/",
    "Κέντρο Υπολογιστικών και Επικοινωνιακών Συστημάτων (ΚΥΠΕΣ)": "https://www.ece.upatras.gr/didaktiko-prosopiko/",
}


def academic_staff_text_builder(entry: dict) -> str:
    """
    Build the Greek text block describing one staff member.

    Includes name, rank, staff category, lab, courses and biography, skipping
    fields that are missing.
    """
    parts = [p for p in (entry.get("firstname"), entry.get("lastname")) if p]
    if entry.get("staff_rank") is not None:
        parts.append(f"Βαθμίδα: {entry.get('staff_rank')}")
    if entry.get("staff_category") is not None:
        parts.append(f"Κατηγορία Προσωπικού: {entry.get('staff_category')}")
    if entry.get("lab") is not None:
        parts.append(f"Εργαστήριο: {entry.get('lab')}")
    if entry.get("courses"):
        parts.append(f"Μαθήματα: {entry.get('courses')}")
    if entry.get("description") is not None:
        parts.append(f"Βιογραφία: {entry.get('description')}")
    return "\n".join(parts)


def to_envelope(staff: dict, category: str | None = None) -> dict | None:
    """
    One raw person dict -> one staff.json record, or None if it has no key.

    ``category`` overrides a missing ``staff.staff_category`` (old files).
    """
    category = staff.get("staff_category") or category
    source = staff.get("source") or STAFF_LINKS.get(category)
    name = " ".join(p for p in (staff.get("firstname"), staff.get("lastname")) if p)
    metadata = {
        "kind": "staff",
        "name": name,
        "email": staff.get("email"),
        "telephone": staff.get("telephone"),
        "office": staff.get("office"),
        "contact_hours": staff.get("contact_hours"),
        "link": staff.get("link"),
        "personal_website": staff.get("personal_website"),
        "google_scholar": staff.get("google_scholar"),
        "staff_category": category,
        "staff_rank": staff.get("member_title"),
        "lab": staff.get("lab"),
        "courses": staff.get("courses"),
        "source": source,
        "scrape_group": category,
        "source_file": SOURCE_FILE,
    }
    record = {
        "page_context": academic_staff_text_builder({**staff, **metadata,
                                                     "staff_rank": staff.get("member_title")}),
        "metadata": metadata,
    }
    key = staff.get("key") or record_key(record)
    if not key:
        return None
    return {"id": stable_id(key), "key": key, **record}


def build_staff_result(scraped: ScrapeResult) -> ScrapeResult:
    """
    Envelope records for a staff scrape, failures passed through unchanged.

    Records are ordered by category, then surname, so the stored file does not
    change just because the site listed people in a different order.
    """
    out = ScrapeResult(failed_keys=set(scraped.failed_keys),
                       failed_groups=set(scraped.failed_groups))
    order = {c: i for i, c in enumerate(FILE_TO_CATEGORY.values())}
    envelopes = [e for e in (to_envelope(p) for p in scraped.records) if e]
    envelopes.sort(key=lambda e: (order.get(e["metadata"]["staff_category"], len(order)),
                                  e["metadata"]["name"] or ""))
    out.records = envelopes
    return out


def main() -> None:
    """Read the per-category files and write staff.json."""
    records: list[dict] = []
    for prefix, category in FILE_TO_CATEGORY.items():
        path = os.path.join(OUT_DIR, f"{prefix}_academic_staff.json")
        if not os.path.exists(path):
            print(f"{prefix}: no file, skipped")
            continue
        with open(path, encoding="utf-8") as f:
            for staff in json.load(f):
                envelope = to_envelope(staff, category)
                if envelope:
                    records.append(envelope)
    with open(os.path.join(OUT_DIR, SOURCE_FILE), "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(records)} staff records.")


if __name__ == "__main__":
    main()
