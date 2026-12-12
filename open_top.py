import csv
import json
import os
import sys
import webbrowser

# Opens the highest-scoring jobs you haven't applied to yet in your browser.
# Runs last in run.py. Each job is opened only once — opened URLs are
# remembered in opened.json, so tomorrow's run shows you different jobs.
#
#   python open_top.py            open the top jobs
#   python open_top.py --dry-run  just list what would be opened
#   python open_top.py --all      ignore opened.json (re-open your top jobs)

with open("config.json") as f:
    config = json.load(f)

CSV_PATH    = config["output"]["csv_path"]
MIN_SCORE   = config["ai"]["min_score_to_surface"]
AUTO_OPEN   = config.get("auto_open", {})
ENABLED     = AUTO_OPEN.get("enabled", True)
COUNT       = AUTO_OPEN.get("count", 5)
OPENED_PATH = "opened.json"


def load_opened() -> set:
    if not os.path.exists(OPENED_PATH):
        return set()
    with open(OPENED_PATH) as f:
        return set(json.load(f))


def pick_jobs(skip: set) -> list[dict]:
    if not os.path.exists(CSV_PATH):
        return []
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))

    def score(row):
        try:
            return int(row.get("score") or 0)
        except ValueError:
            return 0

    candidates = [
        r for r in rows
        if r.get("status", "").strip() == "not applied"
        and score(r) >= MIN_SCORE
        and r.get("url")
        and r["url"] not in skip
    ]
    candidates.sort(key=score, reverse=True)
    return candidates[:COUNT]


def main():
    dry_run  = "--dry-run" in sys.argv
    show_all = "--all" in sys.argv

    if not ENABLED and not show_all and not dry_run:
        print("Auto-open is off (config.json → auto_open.enabled).")
        return
    if os.environ.get("CI"):
        print("Running in CI — not opening a browser.")
        return

    opened = load_opened()
    jobs = pick_jobs(set() if show_all else opened)

    if not jobs:
        print("No new top jobs to open — you've seen them all.")
        return

    verb = "Would open" if dry_run else "Opening"
    print(f"{verb} {len(jobs)} top job(s):\n")
    for job in jobs:
        print(f"  {job['score']}/10  {job['company']} — {job['title']}")
        print(f"        {job['url']}")
        if not dry_run:
            webbrowser.open_new_tab(job["url"])

    if not dry_run:
        opened.update(j["url"] for j in jobs)
        with open(OPENED_PATH, "w") as f:
            json.dump(sorted(opened), f, indent=2)
        print(f"\nMark them 'applied' in {CSV_PATH} once you apply.")


if __name__ == "__main__":
    main()
