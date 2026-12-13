# Daily source refresh

Staff and website content change more often than the PDFs. Once a day (by
default at 03:00 Europe/Athens) the backend re-scrapes www.ece.upatras.gr and
updates two documents: the **staff directory** and the **website pages**.
The code is in `backend/funcs/source_refresh.py`; the scrapers are in
`backend/scrape_data/`.

## What a run does

For each source, independently:

1. **Scrape.** `scrape_site()` reads the main menu's pages and the first page
   of announcements. `scrape_staff()` reads ΔΕΠ, ΕΔΙΠ, ΕΤΕΠ, ΚΥΠΕΣ, emeritus
   and administrative staff and their profile pages, and
   `build_staff_result()` turns them into `staff.json` records.
2. **Find the document** by name (`SOURCE_REFRESH_STAFF_DOCUMENT`,
   `SOURCE_REFRESH_PAGES_DOCUMENT`). If none exists it is created.
3. **Merge** the scrape into the stored file record by record, matched on a
   stable key (the page or profile URL; for staff without a profile page,
   category + name).
4. **Check** the result has at least the parser's minimum record count and at
   least `SOURCE_REFRESH_MIN_RATIO` of the previous count. If not, the run
   stops and the stored document is left untouched.
5. **Skip** if the merged file is byte-identical to the stored one.
6. **Replace** the stored file in `UPLOAD_DIR` and re-ingest the document
   through the same path as a dashboard reindex: its old vectors are removed
   from `INDEX_DIR`, new ones added, and its chunk rows rewritten.

A copy of each merged file is also written to `SCRAPE_DIR` for inspection.
That copy is not what gets indexed.

What an admin set on the document (name, description, link, selection) is
never changed by a refresh.

## Protection against bad nights

| Problem | What happens |
|---|---|
| One page or profile fails to load | Its previous version is kept |
| A whole listing fails (e.g. the emeritus page) | Every previous record of that group is kept |
| The site layout changed and the scrape is mostly empty | The size check rejects it; nothing changes |
| Re-ingesting fails | The previous file is restored and ingested again |
| A run is already in progress | A second run is refused (409 for a manual run) |

Records disappear only when the site no longer lists them. Old announcements
drop off the first listing page and are then removed, which is intended.

## Running it

- **Automatically**: on by default (`SOURCE_REFRESH_ENABLED`). Time and zone
  come from `SOURCE_REFRESH_TIME` and `SOURCE_REFRESH_TIMEZONE`.
- **At startup**: `SOURCE_REFRESH_ON_START=true` runs once after warm-up.
- **Now**: `POST /config/source-refresh` (staff only) starts a run in the
  background and returns 202. `GET /config/source-refresh` shows the
  schedule, whether a run is in progress and the last run's report.
- **By hand, without indexing**: from `backend/`, to inspect what the site
  currently gives:

    ```bash
    python -m scrape_data.parse_website_data            # -> scrape_data/files/website/
    python -m scrape_data.staff_data_scraping_new_website  # -> one file per staff category
    python -m scrape_data.process_staff_json_files      # -> scrape_data/files/staff/staff.json
    ```

    These files are **not** indexed. Upload them from the dashboard, or let
    the refresh do it.

The last run's report gives, per source: `status` (`created`, `updated`,
`unchanged` or `failed`), the record counts `added` / `updated` /
`unchanged` / `removed` / `kept`, and the failed pages and groups.

## Why it runs inside the API

The vector index belongs to the API process (see
[Architecture](architecture.md#where-the-data-lives)). A separate cron job
writing to `INDEX_DIR` would be invisible to the running API and then
overwritten by it. The scheduler is a daemon thread started in `main.py`'s
lifespan. A lock file in `INDEX_DIR` stops a second worker from also running
it if the worker count is ever raised.

## When the website changes

The scrapers rely on the WordPress theme's markup (`kingster-page-wrapper`,
`gdlr-core-*` classes, the `menu-main-navigation-1` menu). If the department
redesigns the site, the refresh will start reporting `failed` or rejected runs
while the stored documents stay as they were. Run the scrapers by hand, check
the output, and update the selectors in `scrape_data/`.

The scraper identifies itself with `SCRAPER_USER_AGENT`; set it to include a
real contact address so the site's administrators can reach you.
