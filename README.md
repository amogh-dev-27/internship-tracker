# Canada Internship Tracker — Summer 2027

A local, private Python and Streamlit application for discovering Canadian software engineering, AI/ML, data engineering, and related technical internships and co-ops.

## Quick start (Windows)

1. Extract the entire ZIP into a folder you can keep, e.g. `Documents\internship_tracker`.
2. Open PowerShell in that folder. Install Python 3.10+ first if you don't have it.
3. Run:

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run dashboard.py
```

If `py` isn't available, use `python` to create the virtual environment instead.
Streamlit opens a local browser dashboard. Keep the terminal running while you use it.
Click **Refresh jobs** to retrieve current postings. The initial database, if included,
is a point-in-time snapshot, not a guarantee the jobs are still available.

### macOS / Linux

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m streamlit run dashboard.py
```

## Included initial snapshot

A live API scan on December 20, 2026 succeeded for all 24 automatic sources and
found 8 matching postings. One title
explicitly identified Summer 2027; the others require term verification.

## What V1 does

- Queries public Greenhouse, Lever and Ashby job-board APIs concurrently (four workers by default).
- Filters job titles for technical internships/co-ops and advertised Canadian locations.
- Labels term confidence from the **title**: Summer 2027, summer without a year, 2027 without a season, or unknown. Explicit other terms/years in the title are excluded.
- Does not filter by degree level, so undergraduate, graduate, mixed-eligibility and degree-unspecified postings remain visible.
- Keeps one SQLite record per provider job and removes common tracking parameters from URLs for deduplication. The intended configuration is one automatic board per company.
- Preserves first/last-seen timestamps, application status and notes across refreshes.
- Marks jobs inactive only when a successful subsequent snapshot no longer returns them as matching. Source failures preserve previous results.
- Displays provider health and opens the original posting or application link.
- Supports manual posting entry for unsupported companies, and CSV export.

## Command-line use (optional)

Run these from the extracted project directory. The collector uses only Python's standard library; it works even without Streamlit installed.

```powershell
py tracker.py refresh
py tracker.py refresh --source stripe
py tracker.py status
py tracker.py export --output internships.csv
py -m unittest discover -s tests -v
```

On macOS/Linux, substitute `python3` for `py`.
A refresh exits with code 1 if any source fails, even if others succeeded; this is intended for
monitoring scheduled runs. Check Sources for error details.

## Companies

`sources.json` specifies each company, provider, public board token and careers-page link.
It includes 24 automatic boards and a separate manual watchlist for employers such as
Amazon, Microsoft, Google, Apple, Meta, Shopify, Autodesk, NVIDIA, EA and Uber.
To add a new supported company, add an entry:

```json
{
  "id": "example",
  "company": "Example",
  "provider": "greenhouse",
  "token": "example",
  "careers_url": "https://example.com/careers",
  "enabled": true
}
```

Supported provider strings are `greenhouse`, `lever`, `ashby` and `manual`. Manual
entries don't need a token. Set `enabled` to false to pause an automated source. A paused
board's last-known postings remain in the database.

## Database and privacy

`data/internships.db` is your local database. Application notes are stored there, not sent
to any job provider. Back up this file (preferably while the tracker is stopped) before
moving to a new version. Do not delete it if you want to keep tracked applications.
The app does not apply to jobs, ask for credentials, or send messages.

## Known limitations / next version

- This is not a complete Canadian jobs index. The manual watchlist is not scraped;
  Workday and custom recruitment sites need separate adapters.
- Location and title matching are conservative heuristics. They may miss jobs with
  unusual titles or locations, or include a role that is not suitable. Check the actual
  posting for eligibility, dates, location, co-op requirements and application deadlines.
- A posting without a year/season in its title is **not confirmed** as a Summer 2027 job.
  The tracker intentionally retains those possibilities.
- Manual entries cannot be automatically checked for removal until matched by an
  automated board. Removal is inferred from disappearance from the latest successful
  filtered snapshot, not from an explicit employer closure notice.
- Public APIs can change, be rate-limited, or become unavailable. Source-health reporting
  is a useful starting point, not a full monitoring platform.
- V1 runs when you click Refresh or execute the CLI. A future version can schedule a
  daily refresh and send a digest of new jobs; neither is automatically configured now.
