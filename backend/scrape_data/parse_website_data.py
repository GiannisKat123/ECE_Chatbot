"""
Scrape the department website's navigation pages and latest announcements.

``scrape_site(session)`` is what the daily refresh (``funcs.source_refresh``)
calls: it returns a ``ScrapeResult`` of envelope records
(``{id, key, page_context, metadata}``) keyed on the page URL, plus the pages
and groups it could not fetch, so the refresh keeps their previous version.

Run by hand from ``backend/`` to write the file for inspection::

    python -m scrape_data.parse_website_data
"""
from __future__ import annotations

import json
import logging
import os
import time
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from scrape_data.scrape_common import (
    HOST, POLITE_PAUSE, ScrapeResult, absolute_url, clean_text, fetch,
    make_session, normalize_url, stable_id,
)

log = logging.getLogger(__name__)

OUT_DIR = "./scrape_data/files/website"
OUT_FILE = "navigation_page_info.json"
BUNDLE_PATH = os.path.join(OUT_DIR, "ca_bundle_with_intermediate.pem")

START_URL = f"https://{HOST}/hm-ty/"
ANNOUNCEMENTS_URL = f"https://{HOST}/announcements/"

#: Pages not reachable from the menu that are still worth indexing.
EXTRA_PAGES = [
    ("Χαιρετισμός του Προέδρου του Τμήματος", START_URL),
]

GROUP_PAGES = "pages"
GROUP_ANNOUNCEMENTS = "announcements"


def page_text(html: str) -> str | None:
    """Visible text of a page's main content wrapper, or None if it is missing."""
    soup = BeautifulSoup(html, "html.parser")
    wrapper = soup.find("div", class_="kingster-page-wrapper")
    return clean_text(wrapper.get_text(" ", strip=True)) if wrapper else None


def make_record(title: str, link: str, text: str, group: str) -> dict:
    """One envelope record for a site page, with a stable key and id."""
    key = normalize_url(link)
    return {
        "id": stable_id(key),
        "key": key,
        "page_context": text,
        "metadata": {
            "title": title,
            "page_link": link,
            "kind": "navigation page",
            "scrape_group": group,
            "source_file": OUT_FILE,
        },
    }


def _menu_links(session) -> list[tuple[str, str]]:
    """
    (title, url) of every sub-menu entry of the main navigation.

    Raises if the menu is missing: that means the layout changed, and an empty
    result must not be mistaken for "the site has no pages".
    """
    soup = BeautifulSoup(fetch(session, START_URL, log=log.warning).text, "html.parser")
    menu = soup.find("ul", id="menu-main-navigation-1")
    if menu is None:
        raise RuntimeError("Main menu not found - the page layout may have changed.")

    items = (menu.find_all("li", class_="kingster-normal-menu")
             + menu.find_all("li", class_="kingster-mega-menu"))
    links: list[tuple[str, str]] = []
    for li in items:
        for ul in li.find_all("ul", class_="sub-menu"):
            for a in ul.find_all("a", href=True):
                href = a["href"].strip()
                if not href or href.startswith(("mailto:", "tel:", "#")) or href.endswith("#"):
                    continue
                link = absolute_url(START_URL, href)
                # Lab and programme sites linked from the menu are not built
                # on the department theme, so page_text finds nothing there;
                # several are also unreachable and only cost retries.
                if urlsplit(link).netloc.lower() not in (HOST, HOST.removeprefix("www.")):
                    continue
                links.append((a.get_text(strip=True), link))
    return links


def _scrape_pages(session, result: ScrapeResult, seen: set[str]) -> None:
    """Menu pages plus EXTRA_PAGES. A page that fails is marked, not dropped."""
    for title, link in _menu_links(session) + EXTRA_PAGES:
        key = normalize_url(link)
        if key in seen:
            continue
        seen.add(key)
        try:
            text = page_text(fetch(session, link, log=log.warning).text)
        except Exception as exc:
            log.warning("Page %s failed: %s", link, exc)
            result.failed_keys.add(key)
            continue
        finally:
            time.sleep(POLITE_PAUSE)
        if not text:
            # Off-site or a page without the usual wrapper (a PDF, a form):
            # nothing to index, and not an error.
            log.info("Skipping %s: no kingster-page-wrapper", link)
            continue
        result.records.append(make_record(title, link, text, GROUP_PAGES))


def _scrape_announcements(session, result: ScrapeResult, seen: set[str]) -> None:
    """
    The announcements on the first listing page.

    Older announcements drop off the listing and are then removed from the
    document, which is intended: the chatbot should know the current ones. If
    the listing itself fails, the whole group is kept as it was.
    """
    try:
        soup = BeautifulSoup(fetch(session, ANNOUNCEMENTS_URL, log=log.warning).text,
                             "html.parser")
        holder = soup.find("div", class_="gdlr-core-blog-item-holder")
        if holder is None:
            raise RuntimeError("announcement list not found")
        items = holder.find_all("div", class_="gdlr-core-item-list")
    except Exception as exc:
        log.warning("Announcements listing failed: %s", exc)
        result.failed_groups.add(GROUP_ANNOUNCEMENTS)
        return

    for item in items:
        a = item.select_one("h3.gdlr-core-blog-title a[href]") or item.find("a", href=True)
        if a is None:
            continue
        link = absolute_url(ANNOUNCEMENTS_URL, a["href"])
        key = normalize_url(link)
        if key in seen:
            continue
        seen.add(key)
        title = clean_text(a.get_text(" ", strip=True)) or "Ανακοίνωση"
        try:
            text = page_text(fetch(session, link, log=log.warning).text)
        except Exception as exc:
            log.warning("Announcement %s failed: %s", link, exc)
            result.failed_keys.add(key)
            continue
        finally:
            time.sleep(POLITE_PAUSE)
        if text:
            result.records.append(
                make_record(f"Ανακοίνωση: {title}", link, text, GROUP_ANNOUNCEMENTS))


def scrape_site(session) -> ScrapeResult:
    """
    Scrape the navigation pages and the latest announcements.

    Args:
        session: A verified session from ``scrape_common.make_session``.

    Raises:
        Exception: the start page or its menu could not be read (nothing is
            usable; the caller leaves the stored document untouched).
    """
    result = ScrapeResult()
    seen: set[str] = set()
    _scrape_pages(session, result, seen)
    _scrape_announcements(session, result, seen)
    log.info("Website scrape: %d records, %d failed pages, failed groups %s",
             len(result.records), len(result.failed_keys), sorted(result.failed_groups))
    return result


def main() -> None:
    """Scrape and write OUT_DIR/OUT_FILE."""
    logging.basicConfig(level=logging.INFO)
    result = scrape_site(make_session(BUNDLE_PATH))
    os.makedirs(OUT_DIR, exist_ok=True)
    with open(os.path.join(OUT_DIR, OUT_FILE), "w", encoding="utf-8") as f:
        json.dump(result.records, f, ensure_ascii=False, indent=2)
    print(f"Saved {len(result.records)} pages "
          f"({len(result.failed_keys)} failed, groups failed: {sorted(result.failed_groups)}).")


if __name__ == "__main__":
    main()
