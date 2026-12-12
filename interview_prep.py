import csv
import json
import os
import re
import sys
from datetime import date
from pathlib import Path

import anthropic

# Interview prep pack — made once per job when you set its status in
# applications.csv to "interview". The digest emails it to you; a readable copy
# is saved in interview_prep/.
#
#   python interview_prep.py              make packs for new "interview" rows
#   python interview_prep.py "Signet"     make (or remake) one now, by company
#                                         name or URL — any status
#
# The pack only uses what's in your resume and the job posting. Anything it
# can't know (recent company news, who's interviewing you) goes on a
# "look this up" checklist instead of being guessed.

with open("config.json") as f:
    config = json.load(f)

MODEL    = config["ai"]["model"]
_profile = config.get("profile", {})
GRADUATION = _profile.get("graduation", "")
ELIGIBILITY_NOTE = " ".join(x for x in [
    f"The candidate graduates {GRADUATION}." if GRADUATION else "",
    _profile.get("eligibility_note", "")] if x)
CSV_PATH = config["output"]["csv_path"]
FOLDER   = Path("interview_prep")
INDEX    = FOLDER / "index.json"
RESUME   = Path("resume.txt").read_text(encoding="utf-8")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def tracker_rows() -> list[dict]:
    if not os.path.exists(CSV_PATH):
        return []
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def job_details(url: str) -> dict:
    """The scored listing (posting text, fit notes). Closed postings are in stale.json."""
    for path in ("scored.json", "stale.json"):
        for j in load_json(path, []):
            if j.get("url") == url:
                return j
    return {}


# ── Ask Claude ────────────────────────────────────────────────────────────────

def make_pack(row: dict, job: dict) -> dict | None:
    desc = (job.get("description") or "").strip()
    thin = len(desc) < 600
    prompt = f"""Prepare an interview prep pack for this candidate and job.

CANDIDATE RESUME (the ONLY source of facts about them):
{RESUME}

JOB:
Company: {row['company']}
Title: {row['title']}
Location: {row.get('location', '')}
Posting text{" (very short — the full posting wasn't available; lean on what this role type usually covers)" if thin else ""}:
{desc[:4000] or "(none)"}

Earlier fit notes — strengths: {job.get('highlights', [])}; gaps: {job.get('concerns', [])}

RULES
- Use only facts from the resume. Never invent experience, numbers, tools, results or
  titles they don't have. If a story needs a detail the resume doesn't give, leave a
  bracketed blank like [what was the outcome?] for them to fill in.
- Company facts: only what the posting says. Don't state anything else about the company
  (news, products, culture, size) — put it in research_checklist as something to look up.
- The candidate is a student interviewing for an internship ({ELIGIBILITY_NOTE}): questions
  should match that level.
- Never suggest they "could have" or "probably" did something in a project. If the resume
  doesn't say it, it didn't happen — use a general example instead and say it's general.
- Write every text field TO the candidate, in second person ("you", "your <project> project").
- Plain, specific, useful. No filler.

Respond in JSON only, no markdown, in exactly this format:
{{
  "role_summary": "<2-3 sentences: what the job is and what they most care about>",
  "technical": [
    {{"question": "<likely technical question>", "why": "<what they're testing>",
      "approach": "<how to answer, pointing to their relevant resume item if any>"}}
  ],
  "behavioral": [
    {{"question": "<likely behavioral question>", "story": "<which resume item to use>",
      "outline": "<Situation / Task / Action / Result in 2-4 short sentences, facts from the resume only>"}}
  ],
  "gaps": [
    {{"gap": "<a requirement they don't clearly meet>", "answer": "<honest way to address it>"}}
  ],
  "questions_to_ask": ["<thoughtful question for the interviewer>"],
  "research_checklist": ["<specific thing to look up before the interview>"]
}}
Give 5-6 technical, 4 behavioral, 2-3 gaps, 4 questions_to_ask and 4-5 research items."""

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    msg = client.messages.create(model=MODEL, max_tokens=4000,
                                 messages=[{"role": "user", "content": prompt}])
    raw = msg.content[0].text
    start, end = raw.find("{"), raw.rfind("}")
    try:
        pack = json.loads(raw[start:end + 1])
    except (json.JSONDecodeError, ValueError):
        return None
    keys = ["role_summary", "technical", "behavioral", "gaps", "questions_to_ask", "research_checklist"]
    return pack if all(k in pack for k in keys) else None


# ── Markdown copy ─────────────────────────────────────────────────────────────

def to_markdown(row: dict, pack: dict) -> str:
    out = [f"# Interview prep: {row['company']} — {row['title']}", "",
           f"Posting: {row['url']}  ", f"Made: {date.today().isoformat()}", "",
           "## The role", pack["role_summary"], "", "## Technical questions to expect"]
    for q in pack["technical"]:
        out += [f"**{q['question']}**  ", f"*Why they ask:* {q['why']}  ", f"*Approach:* {q['approach']}", ""]
    out.append("## Behavioral questions")
    for q in pack["behavioral"]:
        out += [f"**{q['question']}**  ", f"*Story:* {q['story']}  ", f"*Outline:* {q['outline']}", ""]
    out.append("## Gaps they may ask about")
    for g in pack["gaps"]:
        out += [f"**{g['gap']}**  ", g["answer"], ""]
    out += ["## Questions to ask them"] + [f"- {q}" for q in pack["questions_to_ask"]] + [""]
    out += ["## Look up before the interview"] + [f"- [ ] {q}" for q in pack["research_checklist"]] + [""]
    out += ["---", "Built only from your resume and the posting. Fill any [bracketed blanks] "
            "with real details, and check anything that doesn't sound like you."]
    return "\n".join(out) + "\n"


def safe_name(row: dict) -> str:
    return re.sub(r"[^\w\-]+", "_", f"{row['company']}_{row['title']}")[:90].strip("_") + ".md"


# ── Main ──────────────────────────────────────────────────────────────────────

def build(row: dict, index: dict) -> bool:
    print(f"  {row['company']} — {row['title']}", end=" ")
    pack = make_pack(row, job_details(row["url"]))
    if pack is None:
        print("→ couldn't read the reply; will retry next run")
        return False
    FOLDER.mkdir(exist_ok=True)
    path = FOLDER / safe_name(row)
    taken = {p["file"] for u, p in index.items() if u != row["url"]}
    n = 2
    while str(path).replace("\\", "/") in taken:   # two postings with the same title
        path = FOLDER / safe_name(row).replace(".md", f"_{n}.md")
        n += 1
    path.write_text(to_markdown(row, pack), encoding="utf-8")
    index[row["url"]] = {"company": row["company"], "title": row["title"], "file": str(path).replace("\\", "/"),
                         "created": date.today().isoformat(), "emailed": False, "pack": pack}
    print(f"→ {path}")
    return True


def main():
    index = load_json(INDEX, {})
    rows = tracker_rows()
    wanted = sys.argv[1:]

    if wanted:   # on demand, any status
        todo, seen = [], set()
        for w in wanted:
            for r in rows:
                if r["url"] not in seen and (w == r["url"] or w.lower() in r["company"].lower()):
                    seen.add(r["url"])
                    todo.append(r)
        if not todo:
            print(f"No tracker row matches {wanted}.")
            return
    else:
        seen, todo = set(), []
        for r in rows:
            if (r.get("status", "").strip().lower().startswith("interview")
                    and r["url"] not in index and r["url"] not in seen):
                seen.add(r["url"])
                todo.append(r)
        if not todo:
            print("No new interviews — nothing to prep.")
            return

    print(f"Making {len(todo)} interview prep pack(s):")
    made = sum(build(r, index) for r in todo)
    FOLDER.mkdir(exist_ok=True)
    with open(INDEX, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2)
    print(f"Done. {made} pack(s) saved to {FOLDER}/ — they'll be in the next digest.")


if __name__ == "__main__":
    main()
