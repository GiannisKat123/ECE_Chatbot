"""
Shared plumbing for the department-site scrapers (``scripts.scrape_common``).

Used by ``parse_website_data`` and ``staff_data_scraping_new_website`` when run
by hand, and by ``funcs.source_refresh`` when the daily refresh runs inside the
API process. Everything here is free of application settings, so the scripts
still run from a plain shell with nothing but ``requests``, ``beautifulsoup4``,
``certifi`` and ``cryptography`` installed.

What lives here and why:

* **One verified HTTP session.** www.ece.upatras.gr serves an incomplete
  certificate chain (the intermediate is missing), so a default ``requests``
  session fails verification. ``make_session`` downloads the missing
  intermediate from the leaf certificate's AIA extension and verifies against
  certifi's roots plus that intermediate. It never falls back to
  ``verify=False``: an unattended job that silently stops verifying is worse
  than one that fails and says so.

  The staff scraper used ``truststore.inject_into_ssl()`` instead. That patches
  the ``ssl`` module for the WHOLE process, which is acceptable in a throwaway
  script but not inside the API, where it would also change how the LLM and
  embedding clients verify their connections. Both scrapers now share this
  session instead.

* **Retries.** ``fetch`` retries transient errors ``MAX_RETRIES`` times and
  re-raises the last one. Certificate errors are not retried.

* **Stable record keys and ids.** The old scripts gave every record a fresh
  ``uuid4()``, so two runs over an unchanged site produced different files and
  there was no way to tell "same page, new text" from "new page". Records now
  carry a ``key`` (the page URL, or the staff profile URL) and an ``id``
  derived from it with ``uuid5``. Same page -> same key -> same id, run after
  run. ``merge_records`` uses the key to upsert.

* **ScrapeResult.** A scraper reports not only what it found but what it could
  NOT fetch (``failed_keys``) and which whole groups failed (``failed_groups``,
  e.g. a listing page that did not load). The refresh keeps the previous
  version of those records instead of deleting them: a timeout on one profile
  page must not remove that person from the chatbot until tomorrow.
"""
from __future__ import annotations

import json
import os
import ssl
import time
import uuid
from dataclasses import dataclass, field
from urllib.parse import urldefrag, urljoin, urlsplit, urlunsplit

import certifi
import requests
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from cryptography.x509.oid import AuthorityInformationAccessOID, ExtensionOID

HOST = "www.ece.upatras.gr"
SITE_ROOT = f"https://{HOST}/"

#: Seconds between retries of a failed request.
DELAY = 5
#: Attempts per URL before giving up.
MAX_RETRIES = 3
#: Seconds to pause between page requests, to be polite to the department server.
POLITE_PAUSE = float(os.environ.get("SCRAPER_POLITE_PAUSE", "1"))
#: Per-request timeout in seconds.
TIMEOUT = 20

#: Identifies the bot to the site's administrators. Override with the
#: SCRAPER_USER_AGENT environment variable to put a real contact address in it.
USER_AGENT = os.environ.get(
    "SCRAPER_USER_AGENT",
    "ECE-NavBot-Seeded/1.0 (department chatbot; contact: you@upatras.gr)",
)

# Namespace for record ids. Any fixed UUID works; changing it changes every id.
_ID_NAMESPACE = uuid.UUID("6f1d2c1e-6a49-4c1b-9d7e-3f6a1c0b9e21")


# --------------------------------------------------------------------- results

@dataclass
class ScrapeResult:
    """
    Output of one scraper run.

    Attributes:
        records:       Records in the ingestion envelope
                       (``{id, key, page_context, metadata}``).
        failed_keys:   Keys of records that exist on the site but could not be
                       fetched or parsed this run (keep the previous version).
        failed_groups: Groups (``metadata.scrape_group``) that failed as a
                       whole, e.g. a listing page that did not load (keep every
                       previous record of that group).
    """
    records: list[dict] = field(default_factory=list)
    failed_keys: set[str] = field(default_factory=set)
    failed_groups: set[str] = field(default_factory=set)

    def extend(self, other: "ScrapeResult") -> None:
        """Add another result's records and failures to this one."""
        self.records.extend(other.records)
        self.failed_keys |= other.failed_keys
        self.failed_groups |= other.failed_groups


# ------------------------------------------------------------ keys and ids

def normalize_url(url: str) -> str:
    """
    Canonical form of a site URL, used as a record key.

    Drops the ``#fragment``, lower-cases scheme and host, forces https for the
    department host and gives the path a trailing slash (WordPress serves
    ``/foo`` and ``/foo/`` as the same page). Query strings are kept.
    """
    url, _ = urldefrag(url.strip())
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    if netloc in (HOST, HOST.removeprefix("www.")):
        scheme, netloc = "https", HOST
    path = parts.path or "/"
    last = path.rsplit("/", 1)[-1]
    if not path.endswith("/") and "." not in last:
        path += "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))


def absolute_url(base: str, href: str) -> str:
    """
    Resolve a link found on ``base``.

    The staff script built links as ``f"{BASE_URL}/{href}"``, which doubles the
    slash for relative links and produces nonsense for absolute ones
    (``https://.../didaktiko-prosopiko//https://...``). ``urljoin`` handles
    both.
    """
    return urljoin(base, href.strip())


def stable_id(key: str) -> str:
    """Deterministic record id for a key: the same key always gives the same id."""
    return str(uuid.uuid5(_ID_NAMESPACE, key))


def record_key(record: dict) -> str | None:
    """
    The stable key of an envelope record.

    Prefers the ``key`` field written by the current scrapers. Files written
    by the old scripts have no ``key``, so it is derived the same way the
    scrapers derive it: a page's ``page_link``; a staff member's profile
    ``link``; and for staff without a profile page of their own (the
    administrative staff all share the listing URL) the category plus email,
    or plus name when there is no email.
    """
    if record.get("key"):
        return record["key"]
    meta = record.get("metadata") or {}
    if meta.get("kind") == "staff":
        return staff_key(
            link=meta.get("link"),
            listing=meta.get("source"),
            category=meta.get("staff_category"),
            email=meta.get("email"),
            name=meta.get("name"),
        )
    link = meta.get("page_link") or meta.get("url") or meta.get("link")
    return normalize_url(link) if link else None


def staff_key(*, link: str | None, listing: str | None, category: str | None,
              email: str | None, name: str | None) -> str | None:
    """
    Key for one staff member: their own profile URL when they have one,
    otherwise ``staff:<category>:<name or email>``.

    Name before email: the administrative staff share mailboxes (three people
    list ecestudents@upatras.gr), so an email key would merge them into one.
    """
    if link and link.strip() not in ("", "#") and (
            not listing or normalize_url(link) != normalize_url(listing)):
        return normalize_url(link)
    who = " ".join((name or "").split()).lower() or (email or "").strip().lower()
    if not who:
        return None
    return f"staff:{category or ''}:{who}"


# ---------------------------------------------------------------- merging

def merge_records(previous: list[dict], result: ScrapeResult) -> tuple[list[dict], dict]:
    """
    Upsert a fresh scrape onto the previous version of a source file.

    * a key in both            -> the new record replaces the old one (updated
                                  or unchanged);
    * a key only in the scrape -> added;
    * a key only in the old file:
        - kept when it failed this run (``failed_keys``, or its
          ``metadata.scrape_group`` is in ``failed_groups``, or -- for files
          written before groups existed -- its staff category is);
        - removed otherwise: the site no longer lists it.

    Returns ``(merged_records, report)`` where the report counts
    added/updated/unchanged/removed/kept. New records come first in scrape
    order, kept ones after them.
    """
    old_by_key: dict[str, dict] = {}
    for rec in previous:
        key = record_key(rec)
        if key:
            old_by_key.setdefault(key, rec)

    merged: list[dict] = []
    seen: set[str] = set()
    report = {"added": 0, "updated": 0, "unchanged": 0, "removed": 0, "kept": 0}

    for rec in result.records:
        key = record_key(rec)
        if not key or key in seen:
            continue
        seen.add(key)
        merged.append(rec)
        old = old_by_key.get(key)
        if old is None:
            report["added"] += 1
        elif _content(old) == _content(rec):
            report["unchanged"] += 1
        else:
            report["updated"] += 1

    for key, old in old_by_key.items():
        if key in seen:
            continue
        meta = old.get("metadata") or {}
        group = meta.get("scrape_group") or meta.get("staff_category")
        if key in result.failed_keys or (group and group in result.failed_groups):
            old = dict(old, key=key, id=stable_id(key))
            merged.append(old)
            report["kept"] += 1
        else:
            report["removed"] += 1

    return merged, report


def _content(record: dict) -> str:
    """What counts as a change: the text and the metadata, not the id."""
    return json.dumps(
        [record.get("page_context"), record.get("metadata") or {}],
        sort_keys=True, ensure_ascii=False, default=str,
    )


# ---------------------------------------------------------- SSL chain fix

def _ca_issuer_url(cert: x509.Certificate) -> str | None:
    """URL of the issuing CA certificate from a certificate's AIA extension, or None."""
    try:
        aia = cert.extensions.get_extension_for_oid(
            ExtensionOID.AUTHORITY_INFORMATION_ACCESS
        ).value
    except x509.ExtensionNotFound:
        return None
    for desc in aia:
        if desc.access_method == AuthorityInformationAccessOID.CA_ISSUERS:
            return desc.access_location.value
    return None


def _load_cert(data: bytes) -> x509.Certificate:
    """Load a certificate from DER, falling back to PEM."""
    try:
        return x509.load_der_x509_certificate(data)
    except ValueError:
        return x509.load_pem_x509_certificate(data)


def build_ca_bundle(host: str, path: str) -> str:
    """
    Write a CA bundle for ``host`` to ``path`` and return the path.

    The bundle is certifi's roots plus every intermediate reachable by walking
    the AIA "CA Issuers" links up from the server's leaf certificate (at most
    three levels). Fetching the leaf here does not verify it -- that is fine,
    because the bundle only ADDS intermediates; the real request that uses it
    still has to chain up to one of certifi's trusted roots.
    """
    leaf_pem = ssl.get_server_certificate((host, 443), timeout=TIMEOUT)
    cert = x509.load_pem_x509_certificate(leaf_pem.encode())

    extra: list[str] = []
    for _ in range(3):
        url = _ca_issuer_url(cert)
        if not url or cert.issuer == cert.subject:
            break
        resp = requests.get(url, timeout=TIMEOUT)
        resp.raise_for_status()
        cert = _load_cert(resp.content)
        extra.append(cert.public_bytes(Encoding.PEM).decode())

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(certifi.where(), encoding="utf-8") as f:
        base = f.read()
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(base + "\n" + "\n".join(extra))
    os.replace(tmp, path)  # never leave a half-written bundle behind
    return path


def make_session(bundle_path: str, host: str = HOST) -> requests.Session:
    """
    A ``requests`` session with the bot's User-Agent that verifies ``host``.

    Tries the system/certifi defaults first (in case the site fixes its
    chain), then the downloaded-intermediate bundle. Raises if neither
    verifies; there is no unverified fallback.
    """
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    try:
        s.get(f"https://{host}/", timeout=TIMEOUT).raise_for_status()
        return s
    except requests.exceptions.SSLError:
        pass
    s.verify = build_ca_bundle(host, bundle_path)
    s.get(f"https://{host}/", timeout=TIMEOUT).raise_for_status()
    return s


def fetch(session: requests.Session, url: str, log=print) -> requests.Response:
    """
    GET ``url`` with retries.

    Retries connection errors, timeouts and HTTP errors up to MAX_RETRIES
    times, ``DELAY`` seconds apart, then re-raises the last error. An
    ``SSLError`` is raised at once: retrying cannot fix a certificate.
    """
    last_err: Exception | None = None
    for attempt in range(1, MAX_RETRIES + 1):
        try:
            r = session.get(url, timeout=TIMEOUT)
            r.raise_for_status()
            return r
        except requests.exceptions.SSLError:
            raise
        except requests.RequestException as e:
            last_err = e
            log(f"Attempt {attempt}/{MAX_RETRIES} failed for {url}: {e}")
            if attempt < MAX_RETRIES:
                time.sleep(DELAY)
    assert last_err is not None
    raise last_err


def clean_text(value: str | None) -> str | None:
    """Collapse whitespace (including non-breaking spaces); None for empty."""
    if value is None:
        return None
    text = " ".join(value.replace("\xa0", " ").split())
    return text or None
