import html
from datetime import date, datetime, timedelta, timezone
import json
import re
import time
import requests
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# ── Load config ────────────────────────────────────────────────────────────────

with open("config.json") as f:
    config = json.load(f)

KEYWORDS      = config["keywords"]
LOCATIONS     = [l.lower() for l in config["preferences"]["locations"]]
REMOTE_OK     = config["preferences"]["remote_ok"]
GH_BOARDS     = config["sources"]["greenhouse_boards"]
LV_BOARDS     = config["sources"]["lever_boards"]
AB_BOARDS     = config["sources"]["ashby_boards"]

# Boards whose request failed this run, as (source, slug). Saved to
# search_status.json so prune.py won't treat their jobs as removed.
FAILED_BOARDS: list[tuple[str, str]] = []

FULL_TIME     = config["preferences"].get("full_time", False)

# Title-level blocklist
TITLE_EXCLUDE = [
    "senior", "staff", "principal", "lead", "director", "manager",
    "head of", "vp ", "vice president", "sr.", "sr ",
    "recruiter", "technical fellow", "distinguished"
]

# Student programs: these titles skip the description keyword check and go
# straight to Claude for scoring. Matched as whole words ("intern" ≠ "internal").
STUDENT_TITLES = [
    "intern", "internship", "co-op", "coop", "fellow", "fellowship",
    "apprentice", "apprenticeship", "externship", "student", "campus",
    "part-time", "part time"
]

# New-grad titles only skip the keyword check when full_time is true.
NEW_GRAD_TITLES = ["new grad", "university grad", "early career", "entry level"]

# Title-level allowlist — a title must contain one of these to be considered
TITLE_ALLOW = STUDENT_TITLES + NEW_GRAD_TITLES + [
    "junior", "associate", "analyst",
    "engineer i", "engineer ii", "data analyst", "data engineer",
    "software engineer", "android", "mobile engineer",
    "backend engineer", "data science", "data scientist",
    "machine learning", "ml engineer",
    # Cybersecurity
    "security", "cyber", "infosec", "soc analyst", "penetration", "pentest",
    "threat", "detection", "incident response", "vulnerability", "grc",
    "red team", "blue team", "appsec", "devsecops"
]

# "3+ years", "2-4 years", "5 years" — experience requirements
YEARS_RE = re.compile(r"(\d{1,2})\s*\+?\s*(?:-|–|to)?\s*\d{0,2}\s*\+?\s*years?\b")

# ── Helpers ────────────────────────────────────────────────────────────────────

def has_phrase(text: str, phrases: list[str]) -> bool:
    """Whole-word/phrase match, so 'intern' doesn't match 'internal'."""
    return any(
        re.search(r"(?<!\w)" + re.escape(p.lower()) + r"(?!\w)", text)
        for p in phrases
    )

def clean_html(text: str) -> str:
    """Greenhouse returns escaped HTML — turn it into plain text."""
    text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()

def to_date(value) -> str:
    """Posting date as YYYY-MM-DD from an ISO string or a Unix timestamp
    (seconds or milliseconds). '' if unknown."""
    try:
        if isinstance(value, (int, float)) and value > 0:
            ts = value / 1000 if value > 1e11 else value
            return datetime.fromtimestamp(ts, timezone.utc).date().isoformat()
        if isinstance(value, str) and len(value) >= 10:
            return date.fromisoformat(value[:10]).isoformat()
    except (ValueError, OverflowError, OSError):
        pass
    return ""

def requires_experience(text: str) -> bool:
    """True if the description asks for 2+ years of experience."""
    return any(int(m.group(1)) >= 2 for m in YEARS_RE.finditer(text))

def title_ok(title: str) -> bool:
    t = title.lower()
    if any(phrase in t for phrase in TITLE_EXCLUDE):
        return False
    if not any(phrase in t for phrase in TITLE_ALLOW):
        return False
    return True

def description_ok(title: str, description: str) -> bool:
    t = title.lower()
    text = description.lower()

    # Hard excludes always apply
    if any(phrase.lower() in text for phrase in KEYWORDS["exclude"]):
        return False

    # Student-program titles skip the keyword check — let Claude decide
    if has_phrase(t, STUDENT_TITLES):
        return True
    if FULL_TIME and has_phrase(t, NEW_GRAD_TITLES):
        return True

    # Other titles must mention a must-have keyword as a whole word
    if not has_phrase(text, KEYWORDS["must_have_any"]):
        return False

    # Internships only: drop roles asking for 2+ years of experience
    if not FULL_TIME and requires_experience(text):
        return False
    return True

def location_ok(location: str) -> bool:
    loc = location.lower().strip()
    if not loc:
        return True
    if REMOTE_OK and "remote" in loc:
        return True
    return any(l in loc for l in LOCATIONS)

# ── Greenhouse ─────────────────────────────────────────────────────────────────

def fetch_greenhouse(board_slug: str) -> list[dict]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{board_slug}/jobs?content=true"
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [greenhouse/{board_slug}] request failed: {e}")
        FAILED_BOARDS.append(("greenhouse", board_slug))
        return []

    jobs = resp.json().get("jobs", [])
    results = []
    for job in jobs:
        title    = job.get("title", "")
        location = job.get("location", {}).get("name", "")
        desc     = clean_html(job.get("content", ""))
        apply    = job.get("absolute_url", "")

        if not title_ok(title):
            continue
        if not location_ok(location):
            continue
        if not description_ok(title, desc):
            continue

        results.append({
            "source":      "greenhouse",
            "posted":      to_date(job.get("first_published") or job.get("updated_at")),
            "company":     board_slug,
            "title":       title,
            "location":    location,
            "url":         apply,
            "description": desc[:3000],
        })

    return results

# ── Lever ──────────────────────────────────────────────────────────────────────

def fetch_lever(board_slug: str) -> list[dict]:
    url = f"https://api.lever.co/v0/postings/{board_slug}?mode=json"
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [lever/{board_slug}] request failed: {e}")
        FAILED_BOARDS.append(("lever", board_slug))
        return []

    jobs = resp.json()
    if not isinstance(jobs, list):
        return []

    results = []
    for job in jobs:
        title    = job.get("text", "")
        location = job.get("categories", {}).get("location", "")
        desc     = job.get("descriptionPlain", "") or job.get("description", "")
        apply    = job.get("hostedUrl", "")

        if not title_ok(title):
            continue
        if not location_ok(location):
            continue
        if not description_ok(title, desc):
            continue

        results.append({
            "source":      "lever",
            "posted":      to_date(job.get("createdAt")),
            "company":     board_slug,
            "title":       title,
            "location":    location,
            "url":         apply,
            "description": desc[:3000],
        })

    return results

# ── Ashby ──────────────────────────────────────────────────────────────────────

def fetch_ashby(board_slug: str) -> list[dict]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{board_slug}"
    try:
        resp = requests.get(url, timeout=10)
        resp.raise_for_status()
    except requests.RequestException as e:
        print(f"  [ashby/{board_slug}] request failed: {e}")
        FAILED_BOARDS.append(("ashby", board_slug))
        return []

    jobs = resp.json().get("jobs", [])
    results = []
    for job in jobs:
        title     = job.get("title", "")
        location  = job.get("location", "")
        is_remote = job.get("isRemote", False)
        desc      = job.get("descriptionPlain", "") or ""
        apply     = job.get("jobUrl", "") or f"https://jobs.ashbyhq.com/{board_slug}"

        if is_remote:
            location = "Remote"

        if not title_ok(title):
            continue
        if not location_ok(location):
            continue
        if not description_ok(title, desc):
            continue

        results.append({
            "source":      "ashby",
            "posted":      to_date(job.get("publishedAt")),
            "company":     board_slug,
            "title":       title,
            "location":    location,
            "url":         apply,
            "description": desc[:3000],
        })

    return results

# ── Workday ───────────────────────────────────────────────────────────────────
#
# Many large employers (Goodyear, KeyBank, Cleveland Clinic…) use Workday. Each
# career site has a public JSON feed behind it. A board in config.json is just
# the career site's address, e.g.
#   {"name": "Goodyear", "url": "https://goodyear.wd1.myworkdayjobs.com/GoodyearCareers"}

WD_BOARDS = config["sources"].get("workday_boards", [])
WD_URL = re.compile(r"https://(([^./]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/?#]+)(/job/[^?#]+)?")
WD_HEADERS = {"Content-Type": "application/json", "Accept": "application/json"}
# Workday's "intern" search also returns staff jobs ("Main Campus", "Part-Time"),
# so a Workday title must name an actual student or early-career program.
WD_TITLE_TERMS = ["intern", "internship", "interns", "co-op", "coop", "apprentice",
                  "apprenticeship", "fellowship", "rotational", "new grad", "early career"]
WD_STATS = {"requests": 0, "throttled": 0}
WD_PACE = 1.5            # seconds between requests — faster gets throttled (HTTP 429)
WD_BUDGET = 15 * 60      # stop Workday after this long so the daily run can't time out
WD_START = None
WD_SESSION = requests.Session()
WD_SESSION.headers.update(WD_HEADERS)


class WorkdayBlocked(requests.RequestException):
    """Workday is refusing us (or the time budget is spent) — stop for today."""


def wd_stop_reason() -> str:
    if WD_STATS.get("blocked"):
        return "Workday is refusing requests (HTTP 429) today"
    if WD_START and time.time() - WD_START > WD_BUDGET:
        return "Workday time budget used up"
    return ""


def wd_request(method: str, url: str, **kw):
    """Workday rate-limits bursts (HTTP 429), so pace requests. On GitHub's
    shared servers it often refuses everything; waiting it out cost 30+ minutes
    a run, so after one short retry we stop Workday for the rest of the run."""
    global WD_START
    WD_START = WD_START or time.time()
    if reason := wd_stop_reason():
        raise WorkdayBlocked(reason)
    for wait in (0, 10):
        time.sleep(wait or WD_PACE)
        r = WD_SESSION.request(method, url, timeout=15, **kw)
        WD_STATS["requests"] += 1
        if r.status_code != 429:
            r.raise_for_status()
            return r.json()
        WD_STATS["throttled"] += 1
    WD_STATS["blocked"] = 1
    raise WorkdayBlocked("Workday refused requests (HTTP 429) — skipping the rest of Workday today")


def wd_api(url: str):
    """(host, api base) for a Workday career-site or job URL, else None."""
    m = WD_URL.match(url)
    if not m:
        return None
    host, tenant, site = m[1], m[2], m[3]
    return host, f"https://{host}/wday/cxs/{tenant}/{site}", site, m[4]


def wd_posted(text: str) -> str:
    """'Posted 3 Days Ago' / 'Posted Today' → YYYY-MM-DD ('' if unclear)."""
    t = (text or "").lower()
    if "today" in t:
        return date.today().isoformat()
    if "yesterday" in t:
        return (date.today() - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\+?\s*days?", t)
    return (date.today() - timedelta(days=int(m[1]))).isoformat() if m else ""


def wd_job(api: str, path: str) -> dict:
    return wd_request("GET", api + path).get("jobPostingInfo", {})


def fetch_workday(board: dict) -> list[dict]:
    name = board["name"]
    parsed = wd_api(board["url"])
    if not parsed:
        print(f"  [workday/{name}] not a Workday career-site URL: {board['url']}")
        return []
    host, api, site, _ = parsed
    if reason := wd_stop_reason():
        print(f"  [workday/{name}] skipped — {reason}")
        FAILED_BOARDS.append(("workday", name))   # keep its jobs; try again tomorrow
        return []

    postings, offset, total = [], 0, None
    try:
        while total is None or offset < min(total, 200):
            data = wd_request("POST", f"{api}/jobs", json={
                "appliedFacets": {}, "limit": 20, "offset": offset,
                "searchText": board.get("search", "intern")})
            total = data.get("total", 0) if total is None else total
            page = data.get("jobPostings", [])
            if not page:
                break
            postings += page
            offset += 20
    except (requests.RequestException, ValueError) as e:
        print(f"  [workday/{name}] request failed: {e}")
        FAILED_BOARDS.append(("workday", name))
        return []

    results = []
    for p in postings:
        title = p.get("title", "")
        if not title_ok(title) or not has_phrase(title.lower(), WD_TITLE_TERMS):
            continue
        loc = p.get("locationsText", "")
        # "3 Locations" hides the real list — check it on the job page instead
        if loc and not re.match(r"\d+ Locations", loc) and not location_ok(loc):
            continue
        if wd_stop_reason():   # blocked mid-board: don't wait on each remaining job
            if ("workday", name) not in FAILED_BOARDS:
                FAILED_BOARDS.append(("workday", name))
            break
        try:
            info = wd_job(api, p["externalPath"])
        except (requests.RequestException, ValueError, KeyError):
            # Couldn't load this job — mark the board failed so prune doesn't
            # drop its jobs because of a hiccup.
            if ("workday", name) not in FAILED_BOARDS:
                FAILED_BOARDS.append(("workday", name))
            continue
        locs = [info.get("location", "")] + info.get("additionalLocations", [])
        if info.get("remoteType", "").lower().startswith("fully remote"):
            locs.append("Remote")
        matching = [l for l in locs if l and location_ok(l)]
        if not matching:
            continue
        desc = clean_html(info.get("jobDescription", ""))
        if not description_ok(title, desc):
            continue
        results.append({
            "source":      "workday",
            "posted":      to_date(info.get("startDate")) or wd_posted(p.get("postedOn")),
            "company":     name,
            "title":       title,
            "location":    "; ".join(matching),
            "url":         clean_url(info.get("externalUrl") or f"https://{host}/{site}{p['externalPath']}"),
            "description": desc[:3000],
        })
    return results

# ── Community internship list (Simplify) ─────────────────────────────────────
#
# SimplifyJobs keeps a public list of thousands of tech internships across all
# job sites. It has no descriptions, so for Greenhouse/Ashby/Lever postings we
# fetch the real description; for others (Workday etc.) Claude scores from the
# title, company, category and location.

SIMPLIFY = config["sources"].get("simplify", {})


def clean_url(url: str) -> str:
    """Strip tracking params and Ashby's /application suffix so the same job
    from two sources has the same URL."""
    parts = urlsplit(url)
    # Some sites keep the job ID in the query string, so only drop tracking params
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_")
             and k.lower() not in {"ref", "embed", "source", "gh_src", "lever-source"}]
    path = re.sub(r"/application/?$", "", parts.path.rstrip("/"))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(query), ""))


GH_URL    = re.compile(r"https://(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/([^/]+)/jobs/(\d+)")
ASHBY_URL = re.compile(r"https://jobs\.ashbyhq\.com/([^/]+)/([0-9a-f-]{36})")
LEVER_URL = re.compile(r"https://jobs\.lever\.co/([^/]+)/([0-9a-f-]{36})")
_ashby_cache: dict[str, dict] = {}


def fetch_description(url: str) -> str:
    """Real job description for Greenhouse/Ashby/Lever/Workday URLs, else ''."""
    try:
        if m := GH_URL.match(url):
            r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{m[1]}/jobs/{m[2]}", timeout=10)
            return clean_html(r.json().get("content", "")) if r.ok else ""
        if m := ASHBY_URL.match(url):
            slug, job_id = m[1], m[2]
            if slug not in _ashby_cache:
                r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{slug}", timeout=10)
                jobs = r.json().get("jobs", []) if r.ok else []
                _ashby_cache[slug] = {j.get("id"): j for j in jobs}
            return (_ashby_cache[slug].get(job_id) or {}).get("descriptionPlain", "") or ""
        if m := LEVER_URL.match(url):
            r = requests.get(f"https://api.lever.co/v0/postings/{m[1]}/{m[2]}", timeout=10)
            return r.json().get("descriptionPlain", "") if r.ok else ""
        if (wd := wd_api(url)) and wd[3]:   # a Workday job page
            return clean_html(wd_job(wd[1], wd[3]).get("jobDescription", ""))
    except (requests.RequestException, ValueError):
        pass
    return ""


def fetch_simplify() -> list[dict]:
    try:
        resp = requests.get(SIMPLIFY["url"], timeout=60)
        resp.raise_for_status()
        jobs = resp.json()
    except (requests.RequestException, ValueError) as e:
        print(f"  [simplify] download failed: {e}")
        FAILED_BOARDS.append(("simplify", "*"))
        return []

    terms = set(SIMPLIFY.get("terms", []))
    categories = set(SIMPLIFY.get("categories", []))
    results = []
    for job in jobs:
        if not job.get("active") or not job.get("is_visible", True):
            continue
        if terms and not terms & set(job.get("terms", [])):
            continue
        if categories and job.get("category") not in categories:
            continue
        degrees = job.get("degrees") or []
        if degrees and "Bachelor's" not in degrees:
            continue  # Master's/PhD only
        title = job.get("title", "")
        if not title_ok(title):
            continue
        locations = job.get("locations") or [""]
        matching = [l for l in locations if location_ok(l)]
        if not matching:
            continue

        url = clean_url(job.get("url", ""))
        desc = fetch_description(url)
        if desc and not description_ok(title, desc):
            continue
        if not desc:
            desc = ("(No full description available — summary from an internship list.)\n"
                    f"Company: {job.get('company_name')}\nRole: {title}\n"
                    f"Category: {job.get('category')}\nTerm: {', '.join(job.get('terms', []))}\n"
                    f"Locations: {'; '.join(locations)}\n"
                    f"Degrees: {', '.join(degrees) or 'not specified'}\n"
                    f"Sponsorship: {job.get('sponsorship', 'unknown')}")

        results.append({
            "source":      "simplify",
            "posted":      to_date(job.get("date_posted")),
            "company":     job.get("company_name", ""),
            "title":       title,
            "location":    "; ".join(matching),
            "url":         url,
            "description": desc[:3000],
        })
    return results

# ── Main ───────────────────────────────────────────────────────────────────────

def search_all() -> list[dict]:
    listings = []

    print("Searching Greenhouse boards...")
    for slug in GH_BOARDS:
        found = fetch_greenhouse(slug)
        print(f"  {slug}: {len(found)} matches")
        listings.extend(found)

    print("\nSearching Lever boards...")
    for slug in LV_BOARDS:
        found = fetch_lever(slug)
        print(f"  {slug}: {len(found)} matches")
        listings.extend(found)

    print("\nSearching Ashby boards...")
    for slug in AB_BOARDS:
        found = fetch_ashby(slug)
        print(f"  {slug}: {len(found)} matches")
        listings.extend(found)

    if WD_BOARDS:
        print("\nSearching Workday career sites...")
        for board in WD_BOARDS:
            found = fetch_workday(board)
            print(f"  {board['name']}: {len(found)} matches")
            listings.extend(found)
        print(f"  Workday: {WD_STATS['requests']} requests, {WD_STATS['throttled']} refused")

    if SIMPLIFY.get("enabled"):
        print("\nSearching Simplify internship list...")
        seen = {clean_url(j["url"]) for j in listings}
        found = [j for j in fetch_simplify() if j["url"] not in seen]
        with_desc = sum(not j["description"].startswith("(No full description") for j in found)
        print(f"  {len(found)} new matches ({with_desc} with full descriptions)")
        listings.extend(found)

    print(f"\nTotal matches: {len(listings)}")
    return listings

if __name__ == "__main__":
    results = search_all()
    with open("listings.json", "w") as f:
        json.dump(results, f, indent=2)
    print("Saved to listings.json")

    with open("search_status.json", "w") as f:
        json.dump({"failed_boards": [list(b) for b in FAILED_BOARDS]}, f, indent=2)
    if FAILED_BOARDS:
        print(f"{len(FAILED_BOARDS)} board(s) failed — their existing jobs won't be pruned")
