import json
import os
import sys
import anthropic
from pathlib import Path

# ── Load config + listings ─────────────────────────────────────────────────────

with open("config.json") as f:
    config = json.load(f)

with open("listings.json") as f:
    listings = json.load(f)

MIN_SCORE = config["ai"]["min_score_to_surface"]
MODEL     = config["ai"]["model"]
_profile = config.get("profile", {})
GRADUATION = _profile.get("graduation", "")
ELIGIBILITY_NOTE = " ".join(x for x in [
    f"The candidate graduates {GRADUATION}." if GRADUATION else "",
    _profile.get("eligibility_note", "")] if x)

client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

# ── Load resume from single source of truth ────────────────────────────────────

RESUME = Path("resume.txt").read_text(encoding="utf-8")

# ── Candidate priorities from config.json → preferences ───────────────────────

_prefs  = config.get("preferences", {})
TARGETS = "\n".join(f"{i}. {r}" for i, r in enumerate(_prefs.get("roles", []), 1))
if _prefs.get("interests_note"):
    TARGETS += f"\nNote: {_prefs['interests_note']}"

# ── Load already-seen URLs ─────────────────────────────────────────────────────

def load_seen_urls() -> set:
    """URLs already scored successfully. Parse errors aren't counted, so
    they get rescored on the next run."""
    if not os.path.exists("scored.json"):
        return set()
    with open("scored.json") as f:
        existing = json.load(f)
    return {job["url"] for job in existing if job.get("reason") != PARSE_ERROR}

# ── Score a single listing ─────────────────────────────────────────────────────

# Scores used to swing ±2 between runs because "1-10" meant something
# different each time. Now Claude rates four fixed criteria against written
# anchors, and the 1-10 score is computed from them in code:
#   score = 2 × skills (0-4)  + 1 if one of the target role types
#         + 1 if a project/job directly matches  − 1 if eligibility is unclear
# Ineligible or off-target jobs are capped at 3. Jobs that land near the
# threshold are scored a second time and the two totals averaged.

RUBRIC = f"""Rate each criterion using ONLY these anchors. Judge from the posting's stated
requirements and the candidate's resume — not from how prestigious or exciting the job is.

role_fit (0-2) — is this one of the role types above?
  2 = clearly one of them
  1 = adjacent technical role (IT/support, product/business analyst, GIS, technical program,
      solutions/sales engineering, QA)
  0 = outside them (sales, marketing, HR, finance, mechanical/electrical engineering, etc.)

skills (0-4) — the posting's REQUIRED skills vs. evidence in the resume
  4 = nearly all required skills appear in their experience or projects
  3 = most required skills appear; gaps are minor or "nice to have"
  2 = about half; at least one key requirement is missing but learnable on the job
  1 = only a few; several core requirements missing
  0 = essentially none of the required skills

eligibility (0-2) — can the candidate be hired into it? ({ELIGIBILITY_NOTE})
  2 = internship/entry level and nothing in the posting rules them out
  1 = unclear or a stretch: prefers grad students, a specific major they lack, prior
      internships, or a graduation window they only arguably fit
  0 = ruled out: requires a graduation date/year they don't fit, a degree they won't have,
      PhD/master's only, or multiple years of professional experience

standout (0-1) — 1 only if one of their specific projects or jobs directly matches this
role's core work (e.g. the Android app for a mobile role, SQL analysis for a data analyst
role). Otherwise 0."""


def ask_once(listing: dict):
    prompt = f"""You are evaluating how qualified and competitive a candidate is for a job posting.

CANDIDATE PROFILE:
{RESUME}

ROLE TYPES THE CANDIDATE IS OPEN TO (all equally — don't favor one over another):
{TARGETS}

{RUBRIC}

JOB POSTING:
Company: {listing['company']}
Title: {listing['title']}
Location: {listing['location']}
Description:
{listing['description'][:3000]}

Respond in JSON only, no markdown, exactly this format:
{{
  "role_fit": <0-2>,
  "skills": <0-4>,
  "eligibility": <0-2>,
  "standout": <0-1>,
  "reason": "<2-3 sentences on fit>",
  "highlights": ["<skill or experience that matches>", "..."],
  "concerns": ["<gap or mismatch>", "..."]
}}"""

    message = client.messages.create(
        model=MODEL,
        max_tokens=600,
        messages=[{"role": "user", "content": prompt}]
    )
    return parse_json_reply(message.content[0].text.strip())


def total(r: dict) -> int:
    s = 2 * r["skills"] + (r["role_fit"] == 2) + r["standout"] - (r["eligibility"] == 1)
    if r["eligibility"] == 0 or r["role_fit"] == 0:
        s = min(s, 3)
    return max(1, min(10, s))


def score_listing(listing: dict) -> dict:
    result = ask_once(listing)
    if result is None:
        print("(parse error — will retry next run)", end=" ")
        return {**listing, "score": 0, "reason": PARSE_ERROR, "highlights": [], "concerns": []}

    scores = [total(result)]
    # Near the cut-off a one-point wobble decides whether you ever see the job,
    # so get a second opinion and average.
    if abs(scores[0] - MIN_SCORE) <= 1:
        second = ask_once(listing)
        if second is not None:
            scores.append(total(second))
    score = int(sum(scores) / len(scores) + 0.5)

    breakdown = {k: result[k] for k in CRITERIA}
    return {**listing, "score": score, "score_runs": scores, "breakdown": breakdown,
            "reason": result.get("reason", ""), "highlights": result.get("highlights", []),
            "concerns": result.get("concerns", [])}

# ── Parse Claude's reply ───────────────────────────────────────────────────────

PARSE_ERROR = "Parse error"

def parse_json_reply(raw: str):
    """Parse the JSON object in Claude's reply, even if it's wrapped in
    ```json fences or surrounded by extra text. Returns None on failure."""
    start, end = raw.find("{"), raw.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        result = json.loads(raw[start:end + 1])
        for k, hi in CRITERIA.items():   # clamp each rating to its range
            result[k] = max(0, min(hi, int(result[k])))
        return result
    except (json.JSONDecodeError, KeyError, TypeError, ValueError):
        return None

CRITERIA = {"role_fit": 2, "skills": 4, "eligibility": 2, "standout": 1}

# ── Keep posting dates current on already-scored jobs (no API calls) ──────────

def refresh_posted_dates():
    if not os.path.exists("scored.json"):
        return
    with open("scored.json") as f:
        scored = json.load(f)
    posted = {j["url"]: j.get("posted", "") for j in listings if j.get("posted")}
    changed = 0
    for job in scored:
        if posted.get(job["url"]) and job.get("posted") != posted[job["url"]]:
            job["posted"] = posted[job["url"]]
            changed += 1
    if changed:
        with open("scored.json", "w") as f:
            json.dump(scored, f, indent=2)

# ── Score all listings ─────────────────────────────────────────────────────────

def score_all():
    # --rescore: score every current listing again (e.g. after changing
    # target roles in config.json or updating resume.txt)
    seen_urls = set() if "--rescore" in sys.argv else load_seen_urls()

    new_listings  = [j for j in listings if j.get("url") not in seen_urls]
    skip_listings = [j for j in listings if j.get("url") in seen_urls]

    print(f"Total listings:   {len(listings)}")
    print(f"Already scored:   {len(skip_listings)} (skipping)")
    print(f"New to score:     {len(new_listings)}\n")

    refresh_posted_dates()

    if not new_listings:
        print("Nothing new to score — all listings already in scored.json.")
        return

    existing_scored = []
    if os.path.exists("scored.json"):
        with open("scored.json") as f:
            existing_scored = json.load(f)
    # Drop old parse-error entries for jobs we're about to rescore
    rescoring = {j["url"] for j in new_listings}
    existing_scored = [j for j in existing_scored if j["url"] not in rescoring]

    newly_scored = []
    for i, listing in enumerate(new_listings):
        print(f"  [{i+1}/{len(new_listings)}] {listing['company']} — {listing['title']}", end=" ")
        result = score_listing(listing)
        score = result.get("score", 0)
        print(f"→ {score}/10")
        newly_scored.append(result)

    all_scored = existing_scored + newly_scored
    all_scored.sort(key=lambda x: x.get("score", 0), reverse=True)

    with open("scored.json", "w") as f:
        json.dump(all_scored, f, indent=2)

    surfaced = [j for j in newly_scored if j.get("score", 0) >= MIN_SCORE]
    print(f"\n── {len(surfaced)} NEW jobs scored {MIN_SCORE}+ ──\n")
    for job in sorted(surfaced, key=lambda x: x.get("score", 0), reverse=True):
        print(f"  {job['score']}/10  {job['company'].upper()} — {job['title']}")
        print(f"        {job['reason']}")
        print(f"        URL: {job['url']}")
        print()

    print(f"scored.json updated ({len(all_scored)} total listings)")

if __name__ == "__main__":
    score_all()
