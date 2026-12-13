"""
Scrape the department's staff from the NEW website.

``scrape_staff(session)`` is what the daily refresh (``funcs.source_refresh``)
calls. It returns a ``ScrapeResult`` whose records are RAW person dicts
(firstname, lastname, email, ... plus ``staff_category``, ``source`` and a
stable ``key``); ``process_staff_json_files.build_staff_result`` turns them
into the ingestion envelope.

Groups scraped (``staff_category``):

* teaching staff listing (/didaktiko-prosopiko/): ΔΕΠ, ΕΔΙΠ and ΕΤΕΠ per
  sector, plus the ΚΥΠΕΣ block at the end; each person has a profile page;
* emeritus professors (/omotimoi-kathigites/): a card grid, most without a
  profile page (``href="#"``), in which case only the name is known;
* administrative staff (/dioikitiko-prosopiko/): cards on the listing itself.

Failure handling: a profile that fails is reported in ``failed_keys`` and a
listing that fails puts its categories in ``failed_groups``, so the refresh
keeps yesterday's version of them instead of deleting people.

Run by hand from ``backend/`` to write one file per category::

    python -m scrape_data.staff_data_scraping_new_website
"""
from __future__ import annotations

import json
import logging
import os
import time

from bs4 import BeautifulSoup

from scrape_data.scrape_common import (
    HOST, POLITE_PAUSE, ScrapeResult, absolute_url, clean_text, fetch,
    make_session, staff_key,
)

log = logging.getLogger(__name__)

TEACHING_URL = f"https://{HOST}/didaktiko-prosopiko/"
EMERITI_URL = f"https://{HOST}/omotimoi-kathigites/"
ADMIN_URL = f"https://{HOST}/dioikitiko-prosopiko/"

OUT_DIR = "./scrape_data/files/staff"
BUNDLE_PATH = os.path.join(OUT_DIR, "ca_bundle_with_intermediate.pem")

#: File prefix -> staff category, as stored in staff.json.
CATEGORIES = {
    "dep": "Μέλη Διδακτικού Ερευνητικού Προσωπικού",
    "edip": "Μέλη Εργαστηριακού Διδακτικού Προσωπικού",
    "etep": "Μέλη Ειδικού Τεχνικού Εργαστηριακού Προσωπικού",
    "kypes": "Κέντρο Υπολογιστικών και Επικοινωνιακών Συστημάτων (ΚΥΠΕΣ)",
    "omotimoi": "Ομότιμοι Καθηγητές",
    "administrative_staff": "Διοικητικό Προσωπικό",
}

#: Sub-heading on the teaching listing -> file prefix.
_LISTING_LABELS = {"Μέλη ΔΕΠ": "dep", "Μέλη ΕΔΙΠ": "edip", "Μέλη ΕΤΕΠ": "etep"}

#: Text the site shows instead of a biography.
_PLACEHOLDERS = {"Πληροφορίες στο Πλήρες Βιογραφικό", "Πληροφορίες στο CV"}

_BIO = "Βιογραφικό"
_EDUCATION = "Εκπαίδευση"
_HOURS = "Ώρες γραφείου για φοιτητές"


# ------------------------------------------------------------------ helpers

def _split_name(name: str) -> tuple[str | None, str | None]:
    """The site prints "Surname Given-names": (firstname, lastname)."""
    parts = (name or "").split()
    if not parts:
        return None, None
    return (" ".join(parts[1:]) or None), parts[0]


def _person(*, name: str, category_key: str, listing: str, link: str | None,
            **fields) -> dict:
    """A raw person dict in the shape process_staff_json_files expects."""
    firstname, lastname = _split_name(name)
    category = CATEGORIES[category_key]
    person = {
        "firstname": firstname,
        "lastname": lastname,
        "lab": None,
        "google_scholar": None,
        "email": None,
        "telephone": None,
        "contact_hours": None,
        "description": None,
        "office": None,
        "personal_website": None,
        "link": link or listing,
        "member_title": None,
        "courses": [],
        "staff_category": category,
        "source": listing,
    }
    person.update(fields)
    person["key"] = staff_key(link=link, listing=listing, category=category,
                              email=person.get("email"),
                              name=f"{firstname or ''} {lastname or ''}")
    return person


def _text(node) -> str | None:
    """Cleaned text of a BeautifulSoup node, or None when the node is missing."""
    return clean_text(node.get_text(" ", strip=True)) if node is not None else None


def parse_profile(html: str) -> dict:
    """
    Fields of one /personnel/<slug>/ page.

    Sections are found by their headings rather than by element position, so
    a profile with an extra or missing block does not shift every field.

    Raises:
        ValueError: the page has no name heading (not a profile page).
    """
    soup = BeautifulSoup(html, "html.parser")
    elements = soup.find_all("div", class_="gdlr-core-pbf-element")

    def heading(el):
        """Section title of a page element, or None if it has no title."""
        h = el.find("h3", class_="gdlr-core-title-item-title")
        return _text(h) if h is not None else None

    name_at = next((i for i, el in enumerate(elements) if heading(el)), None)
    if name_at is None:
        raise ValueError("no name heading on the profile page")
    name = heading(elements[name_at])
    rank = _text(elements[name_at].find("span", class_="gdlr-core-title-item-caption"))

    def after(i: int) -> str | None:
        """Text of the first non-empty, non-heading element after index i."""
        for el in elements[i + 1:]:
            if heading(el):
                return None
            text = _text(el)
            if text:
                return None if text in _PLACEHOLDERS else text
        return None

    sections = {heading(el): after(i) for i, el in enumerate(elements)
                if i != name_at and heading(el)}
    intro = after(name_at)

    description_parts = [intro, sections.get(_BIO)]
    if sections.get(_EDUCATION):
        description_parts.append(f"{_EDUCATION}: {sections[_EDUCATION]}")
    description = "\n".join(p for p in description_parts if p) or None

    scholar = soup.select_one("div.ece-scholar-header a[href]")
    return {
        "name": name,
        "member_title": rank,
        "email": _text(soup.find("div", class_="kingster-type-email")),
        "telephone": _text(soup.find("div", class_="kingster-type-phone")),
        "location": _text(soup.find("div", class_="kingster-type-location")),
        "contact_hours": sections.get(_HOURS),
        "description": description,
        "google_scholar": scholar["href"] if scholar else None,
    }


def _profile_person(session, result: ScrapeResult, link: str, category_key: str,
                    listing: str, lab: str | None, fallback_name: str | None = None) -> None:
    """Fetch one profile and append the person; on failure mark its key."""
    category = CATEGORIES[category_key]
    try:
        info = parse_profile(fetch(session, link, log=log.warning).text)
    except Exception as exc:
        log.warning("Profile %s failed: %s", link, exc)
        key = staff_key(link=link, listing=listing, category=category,
                        email=None, name=fallback_name)
        if key:
            result.failed_keys.add(key)
        return
    finally:
        time.sleep(POLITE_PAUSE)
    result.records.append(_person(
        name=info["name"] or fallback_name or "",
        category_key=category_key, listing=listing, link=link,
        lab=lab or info["location"],
        google_scholar=info["google_scholar"],
        email=info["email"],
        telephone=info["telephone"],
        contact_hours=info["contact_hours"],
        description=info["description"],
        member_title=info["member_title"],
    ))


# ------------------------------------------------------------- the groups

def _scrape_teaching(session, result: ScrapeResult) -> None:
    """ΔΕΠ / ΕΔΙΠ / ΕΤΕΠ by sector, then the ΚΥΠΕΣ block."""
    groups = [CATEGORIES[k] for k in ("dep", "edip", "etep", "kypes")]
    try:
        soup = BeautifulSoup(fetch(session, TEACHING_URL, log=log.warning).text, "html.parser")
        container = soup.find("div", class_="gdlr-core-text-box-item-content").find("div")
        sectors = container.find("div", class_="ece-sectors").find_all("div", recursive=False)
        kypes_block = container.find_all("div", recursive=False)[-1]
        if not sectors:
            raise RuntimeError("no sectors on the listing")
    except Exception as exc:
        log.warning("Teaching staff listing failed: %s", exc)
        result.failed_groups.update(groups)
        return

    seen: set[str] = set()
    for sector in sectors:
        lab = _text(sector.find("h3"))
        label_key = None
        for p in sector.find_all("p"):
            if p.has_attr("style"):
                label = _text(p) or ""
                label_key = _LISTING_LABELS.get(label)
                if label_key is None:
                    log.warning("Unknown staff sub-heading %r under %r; skipped", label, lab)
                continue
            if label_key is None:
                continue
            for a in p.find_all("a", href=True):
                link = absolute_url(TEACHING_URL, a["href"])
                if link in seen:
                    continue
                seen.add(link)
                _profile_person(session, result, link, label_key, TEACHING_URL, lab,
                                fallback_name=_text(a))

    if kypes_block is not None and kypes_block not in sectors:
        for a in kypes_block.find_all("a", href=True):
            link = absolute_url(TEACHING_URL, a["href"])
            if link in seen:
                continue
            seen.add(link)
            _profile_person(session, result, link, "kypes", TEACHING_URL, None,
                            fallback_name=_text(a))


def _scrape_emeriti(session, result: ScrapeResult) -> None:
    """Emeritus professors: profile when linked, otherwise name only."""
    try:
        soup = BeautifulSoup(fetch(session, EMERITI_URL, log=log.warning).text, "html.parser")
        cards = soup.find("div", class_="gdlr-core-text-box-item-content").find_all("a", href=True)
        if not cards:
            raise RuntimeError("no cards on the listing")
    except Exception as exc:
        log.warning("Emeritus listing failed: %s", exc)
        result.failed_groups.add(CATEGORIES["omotimoi"])
        return

    for card in cards:
        name = _text(card.find("span")) or _text(card)
        href = card["href"].strip()
        if href and href != "#":
            _profile_person(session, result, absolute_url(EMERITI_URL, href),
                            "omotimoi", EMERITI_URL, None, fallback_name=name)
        elif name:
            result.records.append(_person(name=name, category_key="omotimoi",
                                          listing=EMERITI_URL, link=None))


def _scrape_admin(session, result: ScrapeResult) -> None:
    """Administrative staff: everything is on the listing page."""
    try:
        soup = BeautifulSoup(fetch(session, ADMIN_URL, log=log.warning).text, "html.parser")
        cards = soup.find_all("div", style=lambda s: s and "background: white" in s)
        if not cards:
            raise RuntimeError("no cards on the listing")
    except Exception as exc:
        log.warning("Administrative staff listing failed: %s", exc)
        result.failed_groups.add(CATEGORIES["administrative_staff"])
        return

    for card in cards:
        name = _text(card.find(["h3", "h4"]))
        if not name:
            continue
        email = phone = None
        for a in card.find_all("a", href=True):
            href = a["href"].strip()
            if href.startswith("mailto:"):
                email = href.removeprefix("mailto:").strip() or None
            elif href.startswith("tel:"):
                phone = clean_text(a.get_text(" ", strip=True).replace("📞", ""))
        # The role is a caption div with no links, above the name.
        title = next((_text(d) for d in card.find_all("div", recursive=False)
                      if not d.find("a") and _text(d)), None)
        result.records.append(_person(
            name=name, category_key="administrative_staff", listing=ADMIN_URL,
            link=None, email=email, telephone=phone, member_title=title, courses=None,
        ))


def scrape_staff(session) -> ScrapeResult:
    """
    Scrape every staff group.

    Returns raw person dicts (see the module docstring); pass the result to
    ``process_staff_json_files.build_staff_result`` for envelope records.
    """
    result = ScrapeResult()
    _scrape_teaching(session, result)
    _scrape_emeriti(session, result)
    _scrape_admin(session, result)
    log.info("Staff scrape: %d people, %d failed profiles, failed groups %s",
             len(result.records), len(result.failed_keys), sorted(result.failed_groups))
    return result


def main() -> None:
    """Scrape and write one ``<prefix>_academic_staff.json`` per category."""
    logging.basicConfig(level=logging.INFO)
    result = scrape_staff(make_session(BUNDLE_PATH))
    os.makedirs(OUT_DIR, exist_ok=True)
    for prefix, category in CATEGORIES.items():
        people = [p for p in result.records if p["staff_category"] == category]
        if category in result.failed_groups:
            print(f"{prefix}: listing failed, file not rewritten")
            continue
        with open(os.path.join(OUT_DIR, f"{prefix}_academic_staff.json"), "w",
                  encoding="utf-8") as f:
            json.dump(people, f, ensure_ascii=False, indent=2)
        print(f"{prefix}: {len(people)} people")
    if result.failed_keys:
        print(f"Failed profiles: {sorted(result.failed_keys)}")


if __name__ == "__main__":
    main()
