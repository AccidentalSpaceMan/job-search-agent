import csv
import json
import os
from datetime import date

# Follow-up reminders for jobs you've applied to.
#
# The tracker has no "date applied" column, so the agent notes the first day it
# sees a job's status set to "applied" in applications.csv (stored in
# followups.json). After `remind_after_days` (default 7 and 14) the digest
# shows the job under "Time to follow up", once per step. Changing the status to
# anything else (interview, rejected, offer…) stops the reminders.
#
#   python followup.py    list what's due (changes nothing)
#
# Know the real date you applied? Edit "applied" for that job in followups.json.

with open("config.json") as f:
    config = json.load(f)

CSV_PATH = config["output"]["csv_path"]
SETTINGS = config.get("followups", {})
ENABLED  = SETTINGS.get("enabled", True)
STEPS    = sorted(SETTINGS.get("remind_after_days", [7, 14]))
PATH     = "followups.json"
FIRST    = config.get("profile", {}).get("name", "").split(" ")[0]


def load() -> dict:
    if not os.path.exists(PATH):
        return {}
    with open(PATH, encoding="utf-8") as f:
        return json.load(f)


def save(state: dict):
    with open(PATH, "w", encoding="utf-8") as f:
        json.dump(state, f, indent=2)


def applied_rows() -> list[dict]:
    if not os.path.exists(CSV_PATH):
        return []
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        rows = [r for r in csv.DictReader(f) if r.get("status", "").strip().lower() == "applied"]
    seen, out = set(), []
    for r in rows:              # the CSV can hold duplicate rows for one URL
        if r["url"] not in seen:
            seen.add(r["url"])
            out.append(r)
    return out


def record_applied(state: dict, today: date | None = None) -> dict:
    """Note today's date for jobs newly marked "applied"."""
    today = today or date.today()
    for r in applied_rows():
        state.setdefault(r["url"], {"applied": today.isoformat(), "reminded": []})
    return state


def due(state: dict, today: date | None = None) -> list[dict]:
    """Applied jobs that reached a follow-up step they haven't been reminded of."""
    if not ENABLED:
        return []
    today = today or date.today()
    out = []
    for r in applied_rows():
        s = state.get(r["url"])
        if not s:
            continue
        days = (today - date.fromisoformat(s["applied"])).days
        step = max((d for d in STEPS if days >= d), default=None)
        if step is not None and step not in s.get("reminded", []):
            out.append({**r, "days_since": days, "step": step,
                        "last_step": step == STEPS[-1], "applied_on": s["applied"]})
    return sorted(out, key=lambda j: -j["days_since"])


def mark_reminded(state: dict, jobs: list[dict]) -> dict:
    for j in jobs:
        rem = state[j["url"]].setdefault("reminded", [])
        # Count every step up to this one as done, so a late first reminder
        # doesn't fire twice in a row.
        for d in STEPS:
            if d <= j["step"] and d not in rem:
                rem.append(d)
    return state


def follow_up_template(job: dict) -> str:
    """Fixed wording — no API call, nothing invented."""
    return (f"Hi [Name],\n\nI applied for the {job['title']} role at {job['company']} "
            f"about {job['days_since'] // 7 or 1} week{'s' if job['days_since'] >= 14 else ''} ago "
            f"and wanted to follow up. I'm still very interested and would be glad to share "
            f"anything else that would help. Thank you for your time!\n\n{FIRST}")


if __name__ == "__main__":
    state = record_applied(load())
    jobs = due(state)
    if not jobs:
        print(f"No follow-ups due. Tracking {len(state)} applied job(s).")
    for j in jobs:
        print(f"{j['days_since']:>3} days  {j['company']} — {j['title']}  {j['url']}")
