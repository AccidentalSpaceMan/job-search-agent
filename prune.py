import csv
import json
import os
from datetime import date

# Removes jobs from scored.json that no longer appear in listings.json
# (filled or taken down). Runs right after searcher.py.
#
# Safety rules:
#   - If listings.json is empty, nothing is pruned (likely a network outage).
#   - Jobs from boards that failed this run (search_status.json) are kept.
#   - Pruned jobs are appended to stale.json, never just deleted.
#   - In applications.csv, only rows still "not applied" are marked "closed";
#     rows you've applied/interviewed for are left untouched.

with open("config.json") as f:
    config = json.load(f)

CSV_PATH = config["output"]["csv_path"]


def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path) as f:
        return json.load(f)


def mark_closed_in_tracker(stale_urls: set) -> int:
    if not os.path.exists(CSV_PATH):
        return 0
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fields = reader.fieldnames
        rows = list(reader)

    changed = 0
    for row in rows:
        if row.get("url") in stale_urls and row.get("status", "").strip() == "not applied":
            row["status"] = "closed"
            changed += 1

    if changed:
        try:
            with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
        except PermissionError:
            print(f"  ⚠ {CSV_PATH} is open in another program (Excel?) — "
                  "close it and rerun prune.py to mark closed rows.")
            return 0
    return changed


def prune():
    listings = load_json("listings.json", [])
    scored   = load_json("scored.json", [])
    status   = load_json("search_status.json", {"failed_boards": []})

    if not scored:
        print("scored.json is empty — nothing to prune.")
        return
    if not listings:
        print("listings.json is empty — skipping prune (search may have failed).")
        return

    live_urls = {j["url"] for j in listings}
    failed    = {tuple(b) for b in status.get("failed_boards", [])}

    keep, stale = [], []
    for job in scored:
        if (job.get("url") in live_urls
                or (job.get("source"), job.get("company")) in failed
                or (job.get("source"), "*") in failed):   # whole source failed
            keep.append(job)
        else:
            stale.append(job)

    if not stale:
        print(f"No stale listings — all {len(scored)} scored jobs are still live.")
        return

    today = date.today().isoformat()
    archive = load_json("stale.json", [])
    archive.extend({**job, "pruned_on": today} for job in stale)
    with open("stale.json", "w") as f:
        json.dump(archive, f, indent=2)

    with open("scored.json", "w") as f:
        json.dump(keep, f, indent=2)

    print(f"Pruned {len(stale)} stale listing(s) — {len(keep)} remain in scored.json")
    for job in sorted(stale, key=lambda j: j.get("score", 0), reverse=True):
        print(f"  {job.get('score', '?')}/10  {job['company']} — {job['title']}")

    closed = mark_closed_in_tracker({j["url"] for j in stale})
    if closed:
        print(f"Marked {closed} 'not applied' row(s) as 'closed' in {CSV_PATH}")
    print("Archived to stale.json")


if __name__ == "__main__":
    prune()
