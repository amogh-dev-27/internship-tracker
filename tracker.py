"""Collect and track Canadian technical internships using public job-board APIs."""
from __future__ import annotations

import argparse
import concurrent.futures
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import html
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sqlite3
from typing import Any
from urllib.parse import quote, urlencode, urlsplit, urlunsplit, parse_qsl
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent
DB_PATH = ROOT / "data" / "internships.db"
SOURCES_PATH = ROOT / "sources.json"
TARGET_YEAR = 2027
STATUSES = ("Unreviewed", "Saved", "Applied", "Interviewing", "Offer", "Rejected", "Not interested")
TERMS = ("Summer 2027", "Summer (year unverified)", "2027 (season unverified)", "Term unverified")
PROVIDERS = ("greenhouse", "lever", "ashby")
USER_AGENT = "CanadaInternshipTracker/1.0 (personal job search)"
UTC = timezone.utc


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class _HTMLText(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []

    def handle_data(self, data):
        self.parts.append(data)

    def handle_starttag(self, tag, attrs):
        if tag in {"p", "div", "li", "br", "h1", "h2", "h3", "tr"}:
            self.parts.append(" ")

    handle_endtag = lambda self, tag: self.handle_starttag(tag, [])


def plain_text(s: Any) -> str:
    parser = _HTMLText()
    parser.feed(html.unescape(str(s or "")))
    return re.sub(r"\s+", " ", html.unescape(" ".join(parser.parts))).strip()


def clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def canonical_url(url: str) -> str:
    parsed = urlsplit(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"Invalid job URL: {url!r}")
    params = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
              if not (k.lower().startswith("utm_") or k.lower() in
                      {"source", "ref", "referrer", "gh_src", "lever-source"})]
    return urlunsplit((parsed.scheme, parsed.netloc.lower(), parsed.path.rstrip("/"),
                       urlencode(sorted(params)), ""))


@dataclass(frozen=True)
class Job:
    external_id: str
    title: str
    location: str
    department: str
    employment_type: str
    description: str
    url: str
    apply_url: str
    published_at: str = ""


def _values(items: Any, key: str = "name") -> list[str]:
    if not isinstance(items, list):
        return []
    return [clean(x.get(key) if isinstance(x, dict) else x) for x in items
            if clean(x.get(key) if isinstance(x, dict) else x)]


def _job(external_id: Any, title: Any, location: Any, department: Any,
         employment_type: Any, description: Any, url: Any, apply_url: Any,
         published_at: Any = "") -> Job:
    external_id, title, url = clean(external_id), clean(title), clean(url)
    if not external_id or not title:
        raise ValueError("Job record lacked an ID or title")
    canonical_url(url)
    return Job(external_id, title, clean(location), clean(department), clean(employment_type),
               plain_text(description), url, clean(apply_url) or url, clean(published_at))


def fetch_json(url: str) -> Any:
    request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urlopen(request, timeout=20) as response:
        return json.load(response)


def _list(payload: Any, provider: str, key: str | None = None) -> list[dict]:
    value = payload.get(key) if key and isinstance(payload, dict) else payload
    if not isinstance(value, list) or not all(isinstance(x, dict) for x in value):
        raise ValueError(f"Unexpected {provider} response structure")
    return value


def fetch_greenhouse(token: str) -> list[Job]:
    board = quote(token, safe="")
    payload = fetch_json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true")
    jobs = _list(payload, "Greenhouse", "jobs")
    if isinstance(payload.get("meta"), dict) and isinstance(payload["meta"].get("total"), int):
        if payload["meta"]["total"] != len(jobs):
            raise ValueError("Greenhouse response seems incomplete")
    return [_job(j.get("id"), j.get("title"),
                 (j.get("location") or {}).get("name", "") + (
                     " | " + " | ".join(_values(j.get("offices"))) if j.get("offices") else ""),
                 ", ".join(_values(j.get("departments"))), "",
                 j.get("content"), j.get("absolute_url"), j.get("absolute_url"))
            for j in jobs]


def fetch_lever(token: str) -> list[Job]:
    board = quote(token, safe="")
    jobs, ids = [], set()
    limit = 100
    for page in range(40):
        payload = fetch_json(f"https://api.lever.co/v0/postings/{board}?mode=json&limit={limit}&skip={page * limit}")
        items = _list(payload, "Lever")
        for j in items:
            c = j.get("categories") or {}
            loc = " | ".join(dict.fromkeys([clean(c.get("location")), *_values(c.get("allLocations"))]))
            job = _job(j.get("id"), j.get("text"), loc.strip(" |"),
                       c.get("team") or c.get("department"), c.get("commitment"),
                       j.get("descriptionPlain") or j.get("description"),
                       j.get("hostedUrl"), j.get("applyUrl"))
            if job.external_id in ids:
                raise ValueError("Lever returned duplicate IDs during pagination")
            ids.add(job.external_id)
            jobs.append(job)
        if len(items) < limit:
            return jobs
    raise ValueError("Lever pagination limit exceeded; snapshot may be incomplete")


def fetch_ashby(token: str) -> list[Job]:
    board = quote(token, safe="")
    payload = fetch_json(f"https://api.ashbyhq.com/posting-api/job-board/{board}")
    items = _list(payload, "Ashby", "jobs")
    return [_job(j.get("id") or j.get("jobUrl"), j.get("title"),
                 " | ".join(filter(None, [clean(j.get("location")),
                                           *_values(j.get("secondaryLocations"), "location")])),
                 j.get("department") or j.get("team"), j.get("employmentType"),
                 j.get("descriptionPlain") or j.get("descriptionHtml"),
                 j.get("jobUrl"), j.get("applyUrl"), j.get("publishedAt"))
            for j in items if j.get("isListed") is not False]


FETCHERS = {"greenhouse": fetch_greenhouse, "lever": fetch_lever, "ashby": fetch_ashby}

# Do not match "CA" alone: US job boards commonly use it for California.
CANADA = re.compile(r"\b(?:canada|canadien(?:ne)?|canadian|british columbia|ontario|qu[eé]bec|alberta|manitoba|saskatchewan|nova scotia|new brunswick|newfoundland(?: and labrador)?|prince edward island|northwest territories|nunavut|yukon)\b", re.I)
PROVINCE = re.compile(r"(?:[,/]|\s)\s*(?:BC|ON|QC|AB|MB|SK|NS|NB|NL|PE|NT|NU|YT)\b(?=$|[,\s|;/)-])")
CITY = re.compile(r"\b(?:toronto|vancouver|burnaby|waterloo|montr[eé]al|ottawa|calgary|edmonton|mississauga|markham|richmond hill|halifax|saskatoon|regina|winnipeg|qu[eé]bec city|kitchener|guelph|oakville|kanata)\b", re.I)
AMBIGUOUS = re.compile(r"\b(?:vancouver\s*,?\s*(?:WA|washington)|waterloo\s*,?\s*(?:IA|iowa)|victoria\s*,?\s*(?:TX|texas|australia|VIC)|surrey\s*,?\s*(?:UK|england))\b", re.I)
INTERN = re.compile(r"\b(?:intern(?:ship)?s?|co[ -]?op(?:erative)?|student placement|work term|stagiaire|stage)\b", re.I)
ROLE = re.compile(r"\b(?:software|(?:back|front)[ -]?end|full[ -]?stack|(?:app|web|mobile|android|ios|game) development|(?:software|web|game|mobile|application) developer|developer|programming|machine learning|deep learning|artificial intelligence|ml(?:[ /-]ai)?|ai(?:[ /-]ml)?|data (?:engineer(?:ing)?|scientist|science|analytics|platform|infrastructure|developer)|data analytics|research (?:engineer|scientist)|computer vision|natural language processing|nlp|cloud|devops|site reliability|sre|platform engineer(?:ing)?|infrastructure|systems engineer(?:ing)?|security engineer(?:ing)?|cybersecurity|qa (?:engineer(?:ing)?|automation)|test automation|quality assurance engineer|distributed systems|embedded software|firmware|computer engineering|computer science)\b", re.I)
NONTECH = re.compile(r"\b(?:sales|marketing|business development|recruiting|human resources|customer success|graphic design|accounting|legal|product management|technical writing|finance|financial analyst)\b", re.I)
TITLE_ENG = re.compile(r"\b(?:engineer(?:ing)?|technical|research|developer|scientist|analyst)\b", re.I)
SEASONS = re.compile(r"\b(?:summer|winter|spring|fall|autumn|automne|hiver|printemps|[eé]t[eé])\b", re.I)
YEARS = re.compile(r"\b20(?:2[4-9]|3[0-5])\b")
MONTHS = re.compile(r"\b(?:may|june|july|august)\s+(20\d{2})\b", re.I)


def is_canada(location: str) -> bool:
    # Evaluate each listed location individually, so one US location does not obscure another in Canada.
    for part in re.split(r"\s*(?:\||;|\n)\s*", location):
        part = AMBIGUOUS.sub("", part)
        if CANADA.search(part) or PROVINCE.search(part) or CITY.search(part):
            return True
    return False


def is_technical_internship(job: Job) -> bool:
    title, department = job.title, job.department
    if not INTERN.search(title + " " + job.employment_type):
        return False
    if NONTECH.search(title) and not ROLE.search(title):
        return False
    return bool(ROLE.search(title) or (TITLE_ENG.search(title) and ROLE.search(department)))


def classify_term(title: str) -> str | None:
    """Title-only term classification; no inference from graduation dates in descriptions."""
    years = {int(x) for x in YEARS.findall(title)}
    seasons = {x.lower() for x in SEASONS.findall(title)}
    summer = bool(seasons & {"summer", "été", "ete", "éte", "eté"})
    month_years = {int(x) for x in MONTHS.findall(title)}
    if years and TARGET_YEAR not in years:
        return None
    if seasons and not summer:
        return None
    if summer or month_years:
        if TARGET_YEAR in years:
            return TERMS[0]
        if not years:
            return TERMS[1]
    if TARGET_YEAR in years:
        return TERMS[2]
    return TERMS[3]


def match_job(job: Job) -> str | None:
    if not is_canada(job.location) or not is_technical_internship(job):
        return None
    return classify_term(job.title)


def source_config(path: Path = SOURCES_PATH) -> list[dict]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError("sources.json must contain a list of source objects")
    ids = set()
    for s in data:
        if not isinstance(s, dict) or not all(s.get(k) for k in ("id", "company", "provider", "careers_url")):
            raise ValueError("Each source requires id, company, provider, careers_url")
        if s["id"] in ids:
            raise ValueError(f"Duplicate source ID: {s['id']}")
        ids.add(s["id"])
        if s["provider"] not in (*PROVIDERS, "manual"):
            raise ValueError(f"Unknown provider: {s['provider']}")
        if s["provider"] != "manual" and not s.get("token"):
            raise ValueError(f"Missing board token: {s['id']}")
    return data


SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY,
    source_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL,
    department TEXT NOT NULL,
    term TEXT NOT NULL,
    description TEXT NOT NULL,
    url TEXT NOT NULL,
    canonical_url TEXT NOT NULL UNIQUE,
    apply_url TEXT NOT NULL,
    published_at TEXT NOT NULL,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    active INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'Unreviewed',
    notes TEXT NOT NULL DEFAULT '',
    UNIQUE(source_id, external_id)
);
CREATE INDEX IF NOT EXISTS idx_jobs_active ON jobs(active, first_seen);
CREATE TABLE IF NOT EXISTS source_runs (
    source_id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    provider TEXT NOT NULL,
    last_attempt TEXT NOT NULL,
    last_success TEXT,
    outcome TEXT NOT NULL,
    fetched INTEGER,
    matched INTEGER,
    error TEXT
);
"""


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def _save_success(conn: sqlite3.Connection, source: dict, jobs: list[Job], stamp: str) -> dict:
    source_id = source["id"]
    matches = [(job, term) for job in jobs if (term := match_job(job)) is not None]
    # Deactivate this source's previous results only after a complete successful fetch.
    # A temporary source failure leaves last known postings and application data intact.
    with conn:
        conn.execute("UPDATE jobs SET active=0 WHERE source_id=?", (source_id,))
        for job, term in matches:
            canon = canonical_url(job.url)
            old = conn.execute(
                "SELECT id,source_id FROM jobs WHERE (source_id=? AND external_id=?) OR canonical_url=? ORDER BY id LIMIT 1",
                (source_id, job.external_id, canon)).fetchone()
            details = (source["company"], job.title, job.location, job.department, term, job.description,
                       job.url, canon, job.apply_url, job.published_at, stamp)
            if old:
                conn.execute("""UPDATE jobs SET company=?,title=?,location=?,department=?,term=?,
                    description=?,url=?,canonical_url=?,apply_url=?,published_at=?,last_seen=?,active=1
                    WHERE id=?""", (*details, old["id"]))
                if old["source_id"] == "manual":
                    conn.execute("UPDATE jobs SET source_id=?,external_id=? WHERE id=?",
                                 (source_id, job.external_id, old["id"]))
            else:
                conn.execute("""INSERT INTO jobs(source_id,external_id,company,title,location,department,
                    term,description,url,canonical_url,apply_url,published_at,first_seen,last_seen)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (source_id, job.external_id, *details[:-1], stamp, stamp))
        conn.execute("""INSERT INTO source_runs(source_id,company,provider,last_attempt,last_success,outcome,fetched,matched,error)
            VALUES(?,?,?,?,?,'OK',?,?,NULL)
            ON CONFLICT(source_id) DO UPDATE SET company=excluded.company,provider=excluded.provider,
            last_attempt=excluded.last_attempt,last_success=excluded.last_success,outcome='OK',
            fetched=excluded.fetched,matched=excluded.matched,error=NULL""",
            (source_id, source["company"], source["provider"], stamp, stamp, len(jobs), len(matches)))
    return {"company": source["company"], "outcome": "OK", "fetched": len(jobs),
            "matched": len(matches), "error": ""}


def _save_failure(conn, source, stamp, error) -> dict:
    error = clean(error)[:400]
    with conn:
        conn.execute("""INSERT INTO source_runs(source_id,company,provider,last_attempt,outcome,error)
            VALUES(?,?,?,?,'ERROR',?)
            ON CONFLICT(source_id) DO UPDATE SET company=excluded.company,provider=excluded.provider,
            last_attempt=excluded.last_attempt,outcome='ERROR',error=excluded.error""",
            (source["id"], source["company"], source["provider"], stamp, error))
    return {"company": source["company"], "outcome": "ERROR", "fetched": None,
            "matched": None, "error": error}


def refresh(db: Path = DB_PATH, config: Path = SOURCES_PATH, only: str | None = None,
            workers: int = 4) -> list[dict]:
    sources = [s for s in source_config(config) if s["provider"] != "manual"
               and s.get("enabled", True) and (not only or s["id"] == only)]
    if only and not sources:
        raise ValueError(f"No enabled automated source named {only!r}")
    results = []
    conn = connect(db)
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
            futures = {pool.submit(FETCHERS[s["provider"]], s["token"]): s for s in sources}
            for future in concurrent.futures.as_completed(futures):
                source = futures[future]
                stamp = now()
                try:
                    jobs = future.result()
                    if len({j.external_id for j in jobs}) != len(jobs):
                        raise ValueError("Duplicate IDs in provider response")
                    result = _save_success(conn, source, jobs, stamp)
                except Exception as exc:
                    result = _save_failure(conn, source, stamp, f"{type(exc).__name__}: {exc}")
                results.append(result)
    finally:
        conn.close()
    return sorted(results, key=lambda r: r["company"])


def read_jobs(db: Path = DB_PATH) -> list[dict]:
    conn = connect(db)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM jobs ORDER BY active DESC,first_seen DESC,company,title")]
    finally:
        conn.close()


def read_source_runs(db: Path = DB_PATH) -> list[dict]:
    conn = connect(db)
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM source_runs ORDER BY company")]
    finally:
        conn.close()


def update_application(job_id: int, status: str, notes: str, db: Path = DB_PATH) -> None:
    if status not in STATUSES:
        raise ValueError("Invalid application status")
    conn = connect(db)
    try:
        with conn:
            conn.execute("UPDATE jobs SET status=?,notes=? WHERE id=?", (status, notes, job_id))
    finally:
        conn.close()


def add_manual_job(company: str, title: str, location: str, term: str, url: str,
                   db: Path = DB_PATH) -> int:
    company, title, location, url = map(clean, (company, title, location, url))
    if not all((company, title, location, url)):
        raise ValueError("Company, title, location and URL are required")
    if term not in TERMS:
        raise ValueError("Invalid term")
    canon = canonical_url(url)
    stamp = now()
    external = hashlib.sha256(canon.encode()).hexdigest()
    conn = connect(db)
    try:
        with conn:
            existing = conn.execute("SELECT id FROM jobs WHERE canonical_url=?", (canon,)).fetchone()
            if existing:
                return int(existing["id"])
            cursor = conn.execute("""INSERT INTO jobs(source_id,external_id,company,title,location,
                department,term,description,url,canonical_url,apply_url,published_at,first_seen,last_seen,status)
                VALUES('manual',?,?,?,?,?,?,?,?,?,?,?,?,?,'Saved')""",
                (external, company, title, location, "", term, "", url, canon, url, "", stamp, stamp))
            return int(cursor.lastrowid)
    finally:
        conn.close()


def csv_text(jobs: list[dict]) -> str:
    import io
    fields = ["company","title","location","term","status","active","first_seen","last_seen","url","apply_url","notes"]
    out = io.StringIO(newline="")
    writer = csv.DictWriter(out, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for job in jobs:
        writer.writerow(job)
    return out.getvalue()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=DB_PATH)
    parser.add_argument("--sources", type=Path, default=SOURCES_PATH)
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("refresh", help="Fetch all enabled job boards")
    p.add_argument("--source", help="Refresh one source ID only")
    p.add_argument("--workers", type=int, default=4)
    sub.add_parser("status", help="Show job totals and provider health")
    p = sub.add_parser("export", help="Export tracked jobs to CSV")
    p.add_argument("--output", type=Path, default=ROOT / "internships.csv")
    args = parser.parse_args()
    if args.command == "refresh":
        results = refresh(args.db, args.sources, args.source, args.workers)
        for r in results:
            if r["outcome"] == "OK":
                print(f"{r['company']}: {r['matched']} matched / {r['fetched']} fetched")
            else:
                print(f"{r['company']}: ERROR - {r['error']}")
        print(f"Successful sources: {sum(r['outcome']=='OK' for r in results)}/{len(results)}")
        if any(r["outcome"] != "OK" for r in results):
            raise SystemExit(1)
    elif args.command == "status":
        jobs = read_jobs(args.db)
        print(f"{sum(bool(j['active']) for j in jobs)} active / {len(jobs)} tracked jobs")
        for r in read_source_runs(args.db):
            print(r["company"], r["outcome"], r["last_attempt"], r["error"] or "")
    elif args.command == "export":
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(csv_text(read_jobs(args.db)), encoding="utf-8-sig")
        print(f"Saved {args.output}")


if __name__ == "__main__":
    main()
