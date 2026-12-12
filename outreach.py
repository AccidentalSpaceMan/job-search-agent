import json
import os
import re
import anthropic
from datetime import date
from pathlib import Path
from urllib.parse import quote_plus

# Outreach helper: for each job at or above the threshold, prepares what you
# need to contact a real person after applying —
#   1. any recruiting email found in the posting itself
#   2. one-click LinkedIn people searches (school alumni first, then recruiters)
#   3. a short draft note built from your resume, to rewrite in your own words
#
# Nothing is ever sent automatically, and no site is scraped: the LinkedIn
# links just open a normal search that you run yourself.
# Output: outreach.json (one entry per job URL), shown in the email digest.

with open("config.json") as f:
    config = json.load(f)

MODEL     = config["ai"]["model"]
MIN_SCORE = config["ai"]["min_score_to_surface"]
SETTINGS  = config.get("outreach", {})
ENABLED   = SETTINGS.get("enabled", True)
SCHOOL    = SETTINGS.get("school", "")
OUT_PATH  = Path("outreach.json")

# Emails in postings that are NOT for reaching the hiring team
SKIP_EMAIL = re.compile(
    r"accommodat|privacy|noreply|no-reply|donotreply|eeo|benefits|legal|"
    r"security@|abuse|fraud|gdpr|dpo@|compliance|payroll|support@|help@", re.I)
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def company_name(job: dict) -> str:
    """Board slugs like 'abnormalsecurity' → 'Abnormalsecurity'; list names stay as-is."""
    name = job.get("company", "")
    return name if any(c.isupper() for c in name) or " " in name else name.capitalize()


def posting_emails(description: str) -> list[str]:
    found = {e.rstrip(".").lower() for e in EMAIL_RE.findall(description)}
    return sorted(e for e in found if not SKIP_EMAIL.search(e))


def linkedin_search(keywords: str) -> str:
    return f"https://www.linkedin.com/search/results/people/?keywords={quote_plus(keywords)}"


def search_links(job: dict) -> list[dict]:
    company = company_name(job)
    links = []
    if SCHOOL:
        links.append({"label": f"{SCHOOL} alumni at {company}",
                      "url": linkedin_search(f"{SCHOOL} {company}")})
    links.append({"label": f"University recruiters at {company}",
                  "url": linkedin_search(f"{company} university recruiter")})
    links.append({"label": f"Recruiters at {company}",
                  "url": linkedin_search(f"{company} technical recruiter")})
    return links


def write_draft(client, job: dict, resume: str) -> str:
    prompt = f"""Draft a short LinkedIn message or email from a student who just applied to this job,
to a recruiter, alum, or team member at the company.

CANDIDATE RESUME:
{resume}

JOB: {job['title']} at {company_name(job)}
WHY THEY FIT (from an earlier review): {'; '.join(job.get('highlights', [])[:3])}
JOB DESCRIPTION (excerpt):
{job['description'][:1200]}

RULES:
- 3 to 5 sentences, under 90 words. Plain, direct, a little informal — not salesy.
- Start with "Hi [Name]," on its own line.
- Say they applied for this specific role.
- Mention ONE concrete thing from the resume that fits the role (one project OR one job — not
  both). Only facts from the resume — no invented numbers, tools, outcomes, or timing
  ("just finished", "recently"). Keep projects and jobs separate: a project listed under
  PROJECTS was not done as part of a job listed under EXPERIENCE.
- End with one small ask: a quick question about the team, or whether they'd be open to a
  10-minute chat. Don't ask them to forward the resume or for a referral.
- No flattery, no "I hope this finds you well", no "I am writing to".
- Sign off with just the first name.
Return only the message text."""
    message = client.messages.create(
        model=MODEL, max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )
    return message.content[0].text.strip()


def run():
    if not ENABLED:
        print("Outreach helper is off (config.json → outreach.enabled).")
        return

    data = json.loads(OUT_PATH.read_text()) if OUT_PATH.exists() else {}
    with open("scored.json") as f:
        scored = json.load(f)

    candidates = [j for j in scored if j.get("score", 0) >= MIN_SCORE]
    new_jobs = [j for j in candidates if not data.get(j["url"], {}).get("draft")]
    print(f"Above threshold:     {len(candidates)}")
    print(f"Already prepared:    {len(candidates) - len(new_jobs)} (skipping)")
    print(f"Preparing new:       {len(new_jobs)}\n")
    if not new_jobs:
        return

    resume = Path("resume.txt").read_text(encoding="utf-8")
    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

    for job in new_jobs:
        print(f"  [{job['score']}/10] {job['company']} — {job['title']}")
        try:
            draft = write_draft(client, job, resume)
        except anthropic.APIError as e:
            print(f"         ⚠ draft skipped ({type(e).__name__}) — will retry next run")
            draft = ""
        emails = posting_emails(job.get("description", ""))
        data[job["url"]] = {
            "company": job["company"], "title": job["title"],
            "emails": emails, "links": search_links(job),
            "draft": draft, "date": date.today().isoformat(),
        }
        OUT_PATH.write_text(json.dumps(data, indent=2))
        if emails:
            print(f"         Contact in posting: {', '.join(emails)}")

    print(f"\nOutreach notes saved to {OUT_PATH}")


if __name__ == "__main__":
    run()
