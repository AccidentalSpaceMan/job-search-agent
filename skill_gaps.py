import json
import os
import sys
from datetime import date
from pathlib import Path

import anthropic

# Skill-gap report — "what to learn next", once a month.
#
# Every scored job has a list of "concerns" (gaps between the posting and your
# resume). This groups them across all realistic jobs you've seen (live and
# expired), counts how many jobs each gap would help with, and suggests a small
# way to close the biggest ones. The digest includes it when a new one is made.
#
#   python skill_gaps.py           make a report if one is due
#   python skill_gaps.py --force   make one now
#
# Counts are computed in code from the job IDs Claude assigns, so they can be
# checked. Things you can't learn (graduation date, location, citizenship) are
# kept out of the list.

with open("config.json") as f:
    config = json.load(f)

SETTINGS  = config.get("skill_gaps", {})
ENABLED   = SETTINGS.get("enabled", True)
EVERY     = SETTINGS.get("every_days", 30)
MIN_SCORE = SETTINGS.get("min_job_score", 4)   # ignore off-target jobs
TOP_N     = SETTINGS.get("top", 6)
MODEL     = config["ai"]["model"]
THRESHOLD = config["ai"]["min_score_to_surface"]
OUT_JSON  = Path("skill_gaps.json")
OUT_MD    = Path("skill_gaps.md")


def load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def due() -> bool:
    last = load_json(OUT_JSON, {}).get("date")
    return not last or (date.today() - date.fromisoformat(last)).days >= EVERY


def jobs_with_concerns() -> list[dict]:
    seen, out = set(), []
    for j in load_json("scored.json", []) + load_json("stale.json", []):
        if j["url"] in seen or not j.get("concerns") or j.get("score", 0) < MIN_SCORE:
            continue
        if j.get("breakdown", {}).get("role_fit") == 0:
            continue
        seen.add(j["url"])
        out.append(j)
    return out


def ask_claude(jobs: list[dict]) -> dict | None:
    resume = Path("resume.txt").read_text(encoding="utf-8")
    listing = "\n".join(
        f"[{i}] {j['company']} — {j['title']} (score {j['score']}/10): " + " | ".join(j["concerns"])
        for i, j in enumerate(jobs))
    prompt = f"""Below are the gaps ("concerns") an AI reviewer found between a CS student's
resume and {len(jobs)} internship postings they could realistically get. Group them into skill
gaps they could actually close by learning or building something.

CANDIDATE RESUME:
{resume}

JOBS (id, company — title, score, gaps):
{listing}

RULES
- Group gaps that mean the same thing (e.g. "no REST API experience" and "no backend web
  development") under one clear skill name.
- For each skill list EVERY job id whose gaps mention it. Only use ids from the list.
- Leave out things they can't learn: graduation year, class standing, location/relocation,
  citizenship, years of experience, "posting had few details". Also leave out one-off
  domain knowledge that only one job cares about.
- Don't list skills their resume already shows.
- how_to_close: one realistic step for a student with limited time. Lead with a specific
  small project that extends something already on their resume (e.g. add X to one of
  their projects). If you point to a learning resource, name only the platform from this
  list, never a specific course title: Kaggle Learn, Khan Academy, freeCodeCamp,
  Microsoft Learn, Tableau Public, TryHackMe, the tool's official docs or tutorial, or the
  CompTIA Security+ certification. No URLs. Don't comment on whether a resource exists.
- weeks: honest estimate at ~5 hours a week.
- Write why and how_to_close TO the candidate, in second person ("your <project> project").

Respond in JSON only, no markdown:
{{
  "gaps": [
    {{"skill": "<short name>", "area": "<software | data | security | general>",
      "job_ids": [<ids>], "why": "<one sentence: what these employers want>",
      "how_to_close": "<one concrete step>", "weeks": <integer>}}
  ]
}}
Give 6-10 gaps, most common first."""

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    msg = client.messages.create(model=MODEL, max_tokens=4000,
                                 messages=[{"role": "user", "content": prompt}])
    raw = msg.content[0].text
    try:
        return json.loads(raw[raw.find("{"):raw.rfind("}") + 1])
    except (json.JSONDecodeError, ValueError):
        return None


def build(jobs: list[dict], reply: dict) -> dict:
    gaps = []
    for g in reply.get("gaps", []):
        ids = sorted({i for i in g.get("job_ids", []) if isinstance(i, int) and 0 <= i < len(jobs)})
        if len(ids) < 2:      # a gap only one job cares about isn't a pattern
            continue
        near = [i for i in ids if THRESHOLD - 2 <= jobs[i]["score"] < THRESHOLD]
        gaps.append({
            "skill": g.get("skill", ""), "area": g.get("area", ""),
            "jobs": len(ids), "near_misses": len(near),
            "why": g.get("why", ""), "how_to_close": g.get("how_to_close", ""),
            "weeks": g.get("weeks"),
            "examples": list(dict.fromkeys(f"{jobs[i]['company']} — {jobs[i]['title']}" for i in ids))[:4],
        })
    # Most jobs first; near misses (scored just under the cut-off) break ties,
    # since closing the gap could lift those over the line.
    gaps.sort(key=lambda g: (-g["jobs"], -g["near_misses"]))
    return {"date": date.today().isoformat(), "jobs_analyzed": len(jobs),
            "gaps": gaps[:TOP_N], "emailed": False}


def to_markdown(report: dict) -> str:
    out = [f"# What to learn next — {report['date']}", "",
           f"Based on the gaps in {report['jobs_analyzed']} internships you could realistically get "
           f"(scored {MIN_SCORE}+). \"Near misses\" scored just under your cut-off of {THRESHOLD}.", ""]
    for n, g in enumerate(report["gaps"], 1):
        out += [f"## {n}. {g['skill']}",
                f"**{g['jobs']} jobs** ({g['near_misses']} near miss{'es' if g['near_misses'] != 1 else ''}) · {g['area']} · ~{g['weeks']} weeks at 5 h/week  ",
                g["why"], "", f"**Next step:** {g['how_to_close']}", "",
                "Examples: " + "; ".join(g["examples"]), ""]
    return "\n".join(out)


def main():
    if not ENABLED and "--force" not in sys.argv:
        print("Skill-gap report is off (config.json → skill_gaps.enabled).")
        return
    if not due() and "--force" not in sys.argv:
        print(f"Skill-gap report not due yet (every {EVERY} days).")
        return
    jobs = jobs_with_concerns()
    if len(jobs) < 10:
        print(f"Only {len(jobs)} jobs with gaps so far — waiting for more before reporting.")
        return
    print(f"Analyzing gaps across {len(jobs)} jobs...")
    reply = ask_claude(jobs)
    if reply is None:
        print("Couldn't read Claude's reply — will try again next run.")
        return
    report = build(jobs, reply)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    OUT_MD.write_text(to_markdown(report), encoding="utf-8")
    for g in report["gaps"]:
        print(f"  {g['jobs']:>2} jobs ({g['near_misses']} near)  {g['skill']}")
    print(f"Saved {OUT_MD} — it'll be in the next digest.")


if __name__ == "__main__":
    main()
