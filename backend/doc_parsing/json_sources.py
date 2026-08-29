from __future__ import annotations

import json
import re
from typing import Any, Iterator
from pathlib import Path
from doc_parsing.models import Record
from funcs.rag.normalize import norm_text, slugify


_BIO = re.compile(r"Βιογραφία:\s*(.+)", re.S)

# Labelled facts inside a staff member's page_context.
#
# The current parse_staff never read page_context at all -- only the flat
# fields -- so everything the department writes in prose about a person was
# dropped on the floor: subject area, degrees, the laboratory they direct,
# research interests, distinctions. That is most of the "entity question,
# fields missing" cluster in the eval: Χατζηλυγερούδης without "Ρομποτική",
# Τόμκος without his subject area or his laboratory, Πυργιώτη without her
# rank, Κουλουρίδης's research areas unsupported by anything indexed.
#
# The old commented-out parser DID read it (see _BIO below); the rewrite that
# fixed the name/lastname bug lost it.
# Each value is captured lazily and stopped at the NEXT label or the end of the
# sentence. A greedy `(.+)` swallowed the rest of the paragraph -- the mined
# `subject_area` for Τόμκος came out as "Οπτικές Τηλεπικοινωνίες. Διευθυντής
# του Εργαστηρίου... Περιλήφθηκε στη λίστα Photonics100", which is a biography,
# not a field value.
_STOP = (r"(?=\s*(?:Σπουδές|Ερευνητικ|Βιογραφία|Γνωστικ|Διευθυντ|Διευθύντρ|"
         r"Περιλήφθηκε|Research|Email|Τηλέφωνο)\b|\.\s|;|$)")

_CONTEXT_FIELDS: tuple[tuple[str, str], ...] = (
    ("research_interests",
     r"(?:Ερευνητικά\s+ενδιαφέροντα|Ερευνητικές\s+περιοχές|"
     r"Research\s+interests)\s*:?\s*(.+?)" + _STOP),
    ("subject_area",
     r"(?:Γνωστικό\s+αντικείμενο|Γνωστικ[όή]\s+\w*\s*αντικειμέν\w+)"
     r"\s*:?\s*(.+?)" + _STOP),
    ("directs_lab",
     r"(?:Διευθυντής|Διευθύντρια)\s+(?:του\s+|της\s+)?"
     r"((?:Εργαστηρίου|Εργαστήριο|Τομέα)[^\n.;]{0,90})"),
    ("degrees", r"(?:Σπουδές|Πτυχίο|Δίπλωμα)\s*:?\s*(.+?)" + _STOP),
    # This export writes "ΕκπαίδευσηDipl. in Electrical EngineeringPh.D in ..."
    # with no separator and no colon, at the very end of the context. Captured
    # to the end rather than to a sentence boundary, because the degrees are
    # full of full stops ("Dipl.", "Ph.D").
    ("education", r"Εκπαίδευση\s*:?\s*(.{3,140})$"),
)

# How much prose to carry into an atomic staff record. `staff` is normally an
# atomic kind -- one chunk per person, never split -- so an unbounded biography
# would dominate the embedding and make "ποιο είναι το email του Χ" rank worse
# than it does today. The facts stay first; the prose is appended and capped.
MAX_CONTEXT_CHARS = 2600


# Two words run together with no separator, as the scrape produces them:
#   'Τρίτη 13.00-15.00Τετάρτη 10.00-12.00'
#   'ΕκπαίδευσηDipl. in Electrical EngineeringPh.D in Electrical Engineering'
# A digit or lower-case letter immediately followed by an upper-case letter is
# a join, not a word. Kept narrow: an all-caps run like "ΗΜ&ΤΥ" has no
# lower-case or digit before its capitals, so it is untouched.
_GLUED = re.compile(r"(?<=[0-9a-zα-ωά-ώ])(?=[Α-ΩΆΈΉΊΌΎΏA-Z])")


def _unglue(text: str) -> str:
    return _GLUED.sub(" · ", text)


# The header the scrape puts above the biography: the person's own name on two
# lines, then Εργαστήριο and Μαθήματα. All three duplicate fields the record
# already carries, and "Μαθήματα: []" is worse than redundant -- it states in
# prose that the person teaches nothing, which the study guide contradicts.
_CONTEXT_HEADER = re.compile(
    r"^(?:Εργαστήριο|Μαθήματα|Τμήμα|Βαθμίδα|Email|Τηλέφωνο)\s*:.*$",
    re.MULTILINE,
)


def _clean_context(raw: object) -> str:
    """The person's prose description, whitespace-collapsed and bounded."""
    text = str(raw or "")
    # Drop the duplicated header lines before collapsing, while the line
    # structure that identifies them still exists.
    text = _CONTEXT_HEADER.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    if len(text) > MAX_CONTEXT_CHARS:
        # Cut on a sentence boundary so the passage does not end mid-word.
        cut = text.rfind(". ", 0, MAX_CONTEXT_CHARS)
        text = text[: cut + 1] if cut > MAX_CONTEXT_CHARS // 2 else text[:MAX_CONTEXT_CHARS]
    return text.strip()


def _context_fields(context: str) -> dict[str, str]:
    """Labelled facts pulled out of the prose, for filtering and the header."""
    out: dict[str, str] = {}
    for key, pattern in _CONTEXT_FIELDS:
        m = re.search(pattern, context, re.IGNORECASE)
        if not m:
            continue
        value = re.sub(r"\s+", " ", m.group(1)).strip(" .;·")
        # A label match that runs to the end of a long paragraph is not a
        # field value, it is the rest of the biography.
        if value and len(value) <= 160:
            out[key] = _unglue(value)
    return out

# A page whose body is a list of downloads rather than content of its own.
#
# Several department pages -- "Πρόγραμμα Αιθουσών", "Ωρολόγιο Πρόγραμμα",
# "Πρακτική Άσκηση", "Πρόγραμμα Σπουδών" -- consist of a heading and a list of
# link labels. The scrape keeps the labels and drops the files, so the passage
# reads exactly like a page that HAS the information. The assistant answered
# "you can find the ΚΥΠΕΣ Ι schedule on the linked page" when no schedule is in
# the corpus at all.
#
# FIRST ATTEMPT FAILED, AND WHY
# -----------------------------
# The markers were written accented and lower case (λήψη, κατεβάστε, δείτε εδώ)
# with re.IGNORECASE. The pages say ΛΗΨΗ and ΠΡΟΒΟΛΗ -- unaccented capitals --
# and IGNORECASE folds case but NOT accents, so not one marker matched and
# `content_type` came back as 'page' for all 76 pages. Everything is now folded
# through norm_text before matching, which is what the rest of the codebase
# does and what this should have done from the start.
#
# The observed bodies, which set the thresholds below:
#
#   Πρόγραμμα Αιθουσών   len 83   no markers, three repeated link labels
#   Ωρολόγιο Πρόγραμμα   len 480  "ΛΗΨΗ ΠΡΟΓΡΑΜΜΑΤΟΣ", "Δείτε τη χωροταξία"
#   Πρακτική Άσκηση      len 732  "ΛΗΨΗ", real sentences, no actual results
#   Πρόγραμμα Σπουδών    len 533  "ΠΡΟΒΟΛΗ", a list of curriculum links
_LINK_MARKERS = (
    "ΛΗΨΗ", "ΚΑΤΕΒΑΣΤΕ", "ΠΡΟΒΟΛΗ", "ΠΑΤΗΣΤΕ ΕΔΩ", "ΔΕΙΤΕ ΕΔΩ",
    "ΔΕΙΤΕ ΤΟ", "ΔΕΙΤΕ ΤΟΝ", "ΔΕΙΤΕ ΤΗ", "ΣΥΝΗΜΜΕΝ", "ΕΠΙΣΥΝΑΠΤ",
    "DOWNLOAD", ".PDF", ".DOC", ".XLS", "HTTP",
)

# A body this short cannot hold the content its title promises, whatever it
# says. "Πρόγραμμα Αιθουσών" is 83 characters of link labels and carries no
# call-to-action word for the markers above to catch.
STUB_CHARS = 150

LINKS_ONLY_NOTICE = (
    "ΠΡΟΣΟΧΗ: η σελίδα αυτή παραθέτει ΜΟΝΟ τίτλους συνδέσμων ή αρχείων προς "
    "λήψη. Το ίδιο το αρχείο (πρόγραμμα, πίνακας, αποτελέσματα) ΔΕΝ "
    "περιλαμβάνεται σε αυτό το απόσπασμα.\n"
    "- ΜΗΝ συμπεράνεις περιεχόμενο από τους τίτλους των συνδέσμων.\n"
    "- Αν η πληροφορία υπάρχει σε ΑΛΛΟ απόσπασμα, χρησιμοποίησε ΕΚΕΙΝΟ "
    "κανονικά· αυτή η προειδοποίηση αφορά μόνο τη συγκεκριμένη σελίδα.\n"
    "- Αλλιώς πες ότι δεν έχεις το ίδιο το αρχείο και παρέπεμψε στη σελίδα."
)


def _is_links_only(body: str) -> bool:
    """
    Is this page a link index rather than content?

    Either a download call-to-action, or a body too short to hold anything.
    Deliberately not both: the two shapes observed in the corpus are disjoint,
    and requiring both is what let every page through last time.
    """
    if len(body.strip()) < STUB_CHARS:
        return True
    folded = norm_text(body)
    return any(marker in folded for marker in _LINK_MARKERS)


def _canonical_lab(raw: object) -> str:
    """
    One string per τομέας.

    The export writes the same department two ways -- the diagnostic found all
    of these live in the corpus at once:

        'Συστημάτων και Αυτόματου Ελέγχου'
        'Τομέας Συστημάτων και Αυτόματου Ελέγχου'
        'Τομέας Τηλεπικοινωνιών και Τεχνολογίας Πληροφορίας'
        'Τηλεπικοινωνιών & Τεχνολογίας Πληροφορίας'

    Nine distinct values for what are really five places. A count filtered on
    one spelling silently misses everybody stored under the other, which is
    why "πόσα μέλη ΔΕΠ έχει ο Τομέας Σ&ΑΕ" resolved to a value matching zero
    rows and the aggregate gave up.

    The leading "Τομέας" is dropped rather than added, because the short form
    is what reads correctly after "του Τομέα ..." in generated prose. "&" is
    spelled out so the two Τηλεπικοινωνιών spellings converge.
    """
    lab = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not lab:
        return ""
    lab = re.sub(r"^Τομ(?:έας|έα|εας|εα)\s+", "", lab, flags=re.IGNORECASE)
    lab = lab.replace("&", "και")
    return re.sub(r"\s+", " ", lab).strip(" -–—")


def _courses(raw: Any) -> list[str]:
    """The scrape stores courses as a Python-repr string with None entries."""
    if not raw:
        return []
    if isinstance(raw, list):
        items = raw
    else:
        items = re.findall(r"'([^']+)'", str(raw))
    return [str(c).strip() for c in items if c and str(c).strip().lower() != "none"]


# def parse_staff(path: str) -> Iterator[Record]:
#     filename = path.split("/")[-1]
#     people = json.load(open(path, encoding="utf-8"))

#     for person in people:
#         meta = person.get("metadata", {}) or {}
#         first = (meta.get("firstname") or "").strip()
#         last = (meta.get("lastname") or "").strip()
#         full = f"{first} {last}".strip()
#         if not full:
#             continue

#         rank = (meta.get("staff_rank") or "").strip()
#         category = (meta.get("staff_category") or "").strip()
#         lab = (meta.get("lab") or "").strip()
#         courses = _courses(meta.get("courses"))

#         bio_m = _BIO.search(person.get("page_context") or "")
#         bio = re.sub(r"\s+", " ", bio_m.group(1)).strip() if bio_m else ""

#         parts = [f"{full} — {rank or category}."]
#         if category and category != rank:
#             parts.append(f"Κατηγορία προσωπικού: {category}.")
#         if lab:
#             parts.append(f"Εργαστήριο/Τομέας: {lab}.")
#         if courses:
#             parts.append(f"Διδάσκει τα μαθήματα: {'; '.join(courses)}.")
#         for label, key in (
#             ("Email", "email"), ("Τηλέφωνο", "telephone"),
#             ("Γραφείο", "office"), ("Ώρες συνεργασίας", "contact_hours"),
#         ):
#             val = (meta.get(key) or "").strip() if meta.get(key) else ""
#             if val:
#                 parts.append(f"{label}: {val}.")
#         if bio:
#             parts.append(f"Σύντομο βιογραφικό: {bio}")

#         yield Record(
#             kind="staff",
#             text=" ".join(parts),
#             metadata={
#                 "kind": "staff",
#                 "name": full,
#                 "lastname": last,
#                 "lastname_norm": norm_text(last),
#                 "rank": rank,
#                 "staff_category": category,
#                 "lab": lab,
#                 "email": meta.get("email"),
#                 "telephone": (meta.get("telephone") or "").strip(),
#                 "office": meta.get("office"),
#                 "contact_hours": meta.get("contact_hours"),
#                 "courses": courses,
#                 "courses_norm": [norm_text(c) for c in courses],
#                 "personal_website": meta.get("personal_website"),
#                 "google_scholar": meta.get("google_scholar"),
#                 "source_file": filename,
#                 "source_url": meta.get("source"),
#             },
#             source_file=filename,
#             source_url=meta.get("source"),
#             natural_key=person.get("id") or slugify(full),
#         )


def parse_staff(path: str) -> Iterator[Record]:
    """
    One Record per person.

    Reads two shapes, because the export has been through both:

        original  {metadata: {firstname, lastname, staff_category, ...}}
        current   {name, staff_category, staff_rank, email, telephone,
                   office, lab, google_scholar, contact_hours, courses, url}

    Getting this wrong is silent and expensive. The route required
    `lastname`, the current export renamed it to `name`, so staff.json fell
    through to the generic chunker -- which emits ONE `table_record` per
    person with every field flattened into the text as `email: x` lines and
    no node metadata at all. Retrieval still found the right person, so
    nothing looked broken; but `telephone` was not a field, so conflict
    detection had nothing to compare, `office` was not a field, so "who has
    an office recorded" was unanswerable, and `kind` was `table_record`, so
    every aggregate filtered on `kind='staff'` matched nothing. The category
    sat at exactly 50% across three runs.
    """
    filename = Path(path).name

    with open(path, encoding="utf-8") as fh:
        people = json.load(fh)

    if isinstance(people, dict):
        people = next((v for v in people.values() if isinstance(v, list)), [people])

    seen: set[str] = set()

    for person in people:
        if not isinstance(person, dict):
            continue
        # The original nested everything under `metadata`; the current export
        # is flat. Merged so a field is found either way.
        meta = {**(person.get("metadata") or {}), **person}

        name = str(meta.get("name") or "").strip()
        if not name:
            first = str(meta.get("firstname") or "").strip()
            last = str(meta.get("lastname") or "").strip()
            name = f"{first} {last}".strip()
        if not name:
            continue

        rank = str(meta.get("staff_rank") or meta.get("rank") or "").strip()
        category = str(meta.get("staff_category") or "").strip()
        lab = _canonical_lab(meta.get("lab"))

        # An emeritus professor's `courses` list is a record of what they USED
        # to teach. Nothing in the text said so -- the line read "Μαθήματα: ..."
        # exactly as it does for an active lecturer -- so asked who teaches
        # Ψηφιακή Επεξεργασία Σημάτων today the assistant answered with two
        # emeritus professors, and asked who is responsible for Έλεγχος και
        # Ευστάθεια ΣΗΕ it answered with two more. The rank was sitting in the
        # metadata the whole time; it was the text that implied currency.
        #
        # Επίτιμος is included for the same reason: an honorary title carries no
        # teaching duty either.
        former = any(
            marker in norm_text(f"{rank} {category}")
            for marker in ("ΟΜΟΤΙΜ", "ΕΠΙΤΙΜ", "ΑΦΥΠΗΡΕΤ")
        )

        # `link` in the original, `profile_link` in the current export. The
        # person's OWN page, preferred over the directory listing every record
        # shares -- a citation pointing at /didaktiko-prosopiko/ tells the
        # reader nothing about the person the passage is about.
        url = str(
            meta.get("profile_link") or meta.get("link")
            or meta.get("personal_website") or meta.get("source_url")
            or meta.get("url") or ""
        ).strip() or None

        courses = meta.get("courses") or []
        if isinstance(courses, str):
            courses = [courses]

        # The text is what gets embedded and BM25-indexed, so it carries the
        # facts in prose. The same values also go into metadata, where they
        # are filterable and comparable -- the text alone is what the generic
        # parser produced, and it is not enough.
        lines = [f"{name}"]
        if rank:
            lines.append(f"Βαθμίδα: {rank}")
        if category:
            lines.append(f"Κατηγορία προσωπικού: {category}")
        if lab:
            lines.append(f"Εργαστήριο/Τομέας: {lab}")
        for label, key in (
            ("Email", "email"), ("Τηλέφωνο", "telephone"),
            ("Γραφείο", "office"), ("Ώρες συνεργασίας", "contact_hours"),
        ):
            value = str(meta.get(key) or "").strip()
            if value:
                # "Τρίτη 13.00-15.00Τετάρτη 10.00-12.00" is two office-hour
                # slots with the separator lost by the scrape. Printed as-is it
                # reads as one nonsensical time.
                lines.append(f"{label}: {_unglue(value)}")
        if courses:
            label = ("Μαθήματα (ΠΑΛΑΙΟΤΕΡΕΣ αναθέσεις — δεν διδάσκονται πλέον "
                     "από το πρόσωπο αυτό)" if former else "Μαθήματα")
            lines.append(f"{label}: " + ", ".join(str(c) for c in courses))

        # The department's own prose about the person. Read from page_context
        # (or `bio`/`description`, depending on the export), mined for a few
        # labelled facts, then appended in full.
        context = _clean_context(
            meta.get("page_context") or meta.get("bio")
            or meta.get("description") or meta.get("page_content")
        )
        extracted = _context_fields(context)
        for key, heading in (("subject_area", "Γνωστικό αντικείμενο"),
                             ("directs_lab", "Διευθύνει"),
                             ("research_interests", "Ερευνητικά ενδιαφέροντα"),
                             ("degrees", "Σπουδές"),
                             ("education", "Εκπαίδευση")):
            if extracted.get(key):
                lines.append(f"{heading}: {extracted[key]}")

        if context:
            bio_match = _BIO.search(context)
            body = bio_match.group(1).strip() if bio_match else context
            # The Εκπαίδευση tail is emitted as its own line above; leaving it
            # here repeats it in its raw glued form
            # ("ΕκπαίδευσηDipl. in Electrical EngineeringPh.D in ...").
            if extracted.get("education"):
                body = re.sub(r"\s*Εκπαίδευση\s*:?.*$", "", body).strip()
            if body:
                lines.append(f"Περιγραφή: {body}")
        if former:
            lines.append(
                "Καθεστώς: δεν ανήκει στο ενεργό διδακτικό προσωπικό· "
                "οι παραπάνω αναθέσεις είναι ιστορικές."
            )

        key = slugify(name, 70)
        while key in seen:
            key = f"{key}-{len(seen)}"
        seen.add(key)

        yield Record(
            kind="staff",
            text="\n".join(lines),
            metadata={
                "kind": "staff",
                "name": name,
                "title": name,
                "staff_rank": rank,
                "staff_category": category,
                "lab": lab,
                "email": str(meta.get("email") or "").strip(),
                "telephone": str(meta.get("telephone") or "").strip(),
                # Kept even when empty: "which members have no office
                # recorded" is a question about ABSENCE, and a key that is
                # dropped when empty is indistinguishable from a key that was
                # never part of the schema. metadata_schema strips empties
                # afterwards for the prompt; what matters is that the parser
                # does not decide the field is missing.
                "office": str(meta.get("office") or "").strip(),
                "contact_hours": _unglue(str(meta.get("contact_hours") or "").strip()),
                "google_scholar": str(meta.get("google_scholar") or "").strip(),
                "personal_website": str(meta.get("personal_website") or "").strip(),
                "courses": ", ".join(str(c) for c in courses),
                # Filterable counterpart of the sentence above, so an aggregate
                # ("ποια μέλη ΔΕΠ...") can exclude former staff instead of
                # counting them, and so indexing can surface it in the header.
                "teaching_status": "former" if former else "active",
                # Kept as fields, not just prose, so "ποιος διευθύνει το
                # Εργαστήριο X" and "με τι ασχολείται ο Χ" become filterable
                # and appear in the passage header rather than only inside a
                # paragraph the model may skim past.
                "subject_area": extracted.get("subject_area", ""),
                "directs_lab": extracted.get("directs_lab", ""),
                "research_interests": extracted.get("research_interests", ""),
                "education": extracted.get("education", ""),
                "source_file": filename,
                "source_url": url,
            },
            source_file=filename,
            source_url=url,
            natural_key=key,
        )


def parse_navigation(path: str, min_chars: int = 80) -> Iterator[Record]:
    """
    One Record per page of the department site.

    Reads two shapes, because the scrape has been through both:

        original   {page_title, page_link, text}
        current    {metadata: {title, page_link}, page_context}

    Both are accepted rather than picking one. A file that matches neither
    does not fail -- registry.pick_route always resolves, so it falls through
    to the generic chunker and 76 pages quietly become a handful of chunks
    with nothing in the log but a `-> generic parser` line. Reading both keys
    costs nothing; guessing wrong costs the whole corpus.
    """
    # Path().name rather than split('/'): on Windows the separator is a
    # backslash, so splitting on '/' leaves the whole path in source_file and
    # every record claims to come from '..\storage\uploads\x.json'.
    filename = Path(path).name

    with open(path, encoding="utf-8") as fh:
        pages = json.load(fh)

    # A single object, or {"pages": [...]}, rather than a bare list.
    if isinstance(pages, dict):
        pages = next(
            (v for v in pages.values() if isinstance(v, list)),
            [pages],
        )

    seen_keys: set[str] = set()
    skipped = 0

    for page in pages:
        if not isinstance(page, dict):
            continue
        meta = page.get("metadata") or {}

        title = str(page.get("page_title") or meta.get("title") or "").strip()
        raw_body = page.get("text") or page.get("page_context") or meta.get("text") or ""
        body = re.sub(r"\s+", " ", str(raw_body)).strip()

        if len(body) < min_chars:
            # Menu stubs with no content of their own. Keeping them teaches
            # the retriever that a title alone is a fine answer.
            skipped += 1
            continue

        link = str(page.get("page_link") or meta.get("page_link")
                   or page.get("link") or meta.get("link") or "").strip()
        if not link:
            url = None
        elif link.startswith(("http://", "https://")):
            url = link
        else:
            url = f"https://www.ece.upatras.gr/{link.lstrip('/')}"

        # natural_key is what dedupe() collapses on. Two untitled pages would
        # both slugify to 'x' and the second would silently replace the first,
        # so fall back through url and then a positional index.
        key = slugify(title or url or f"page-{len(seen_keys)}", 70)
        while key in seen_keys:
            key = f"{key}-{len(seen_keys)}"
        seen_keys.add(key)

        links_only = _is_links_only(body)
        header = (f"Σελίδα ιστοτόπου Τμήματος — {title}" if title
                  else "Σελίδα ιστοτόπου Τμήματος")
        # The notice goes in the TEXT, not only the metadata, because the text
        # is what the model reads as the passage. A metadata flag alone would
        # sit in the header and be summarised away.
        text = (f"{header}\n\n{LINKS_ONLY_NOTICE}\n\n{body}" if links_only
                else f"{header}\n\n{body}")

        yield Record(
            kind="webpage",
            text=text,
            metadata={
                "kind": "webpage",
                "page_title": title,
                "section": title,
                "content_type": "links_only" if links_only else "page",
                "source_file": filename,
                "source_url": url,
            },
            source_file=filename,
            source_url=url,
            natural_key=key,
        )

    if skipped:
        print("%s: skipped %d pages under %d chars", filename, skipped, min_chars)