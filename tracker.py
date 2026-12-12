import json
import csv
import os
from datetime import date

# ── Load config + scored listings ─────────────────────────────────────────────

with open("config.json") as f:
    config = json.load(f)

with open("scored.json") as f:
    scored = json.load(f)

CSV_PATH  = config["output"]["csv_path"]
MIN_SCORE = config["ai"]["min_score_to_surface"]

FIELDS = [
    "date_added", "company", "title", "score", "location",
    "source", "url", "status", "notes"
]

# ── Load existing CSV so we don't add duplicates ───────────────────────────────

def load_existing(path: str) -> set:
    """Return a set of URLs already in the CSV."""
    if not os.path.exists(path):
        return set()
    with open(path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        return {row["url"] for row in reader}

# ── Append new rows ────────────────────────────────────────────────────────────

def update_tracker():
    existing_urls = load_existing(CSV_PATH)
    candidates    = [j for j in scored if j.get("score", 0) >= MIN_SCORE]
    new_rows      = [j for j in candidates if j.get("url") not in existing_urls]

    if not new_rows:
        print("No new listings to add — tracker is up to date.")
        return

    # Write header if file is new
    write_header = not os.path.exists(CSV_PATH)

    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        if write_header:
            writer.writeheader()

        for job in new_rows:
            writer.writerow({
                "date_added": date.today().isoformat(),
                "company":    job.get("company", ""),
                "title":      job.get("title", ""),
                "score":      job.get("score", ""),
                "location":   job.get("location", ""),
                "source":     job.get("source", ""),
                "url":        job.get("url", ""),
                "status":     "not applied",
                "notes":      job.get("reason", "")[:120],
            })

    print(f"Added {len(new_rows)} new listings to {CSV_PATH}")
    print(f"Skipped {len(candidates) - len(new_rows)} already tracked.\n")

    print("Top listings added:")
    for job in sorted(new_rows, key=lambda x: x.get("score", 0), reverse=True)[:10]:
        print(f"  {job['score']}/10  {job['company']} — {job['title']}")
        print(f"        {job['url']}")

    print(f"\nOpen {CSV_PATH} in Excel or Google Sheets to track your applications.")
    print("Update the 'status' column as you apply: not applied → applied → interview → offer → rejected")

if __name__ == "__main__":
    update_tracker()
