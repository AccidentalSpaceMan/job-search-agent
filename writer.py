import json
import os
import re
import anthropic
from pathlib import Path

# ── Load config + scored listings ─────────────────────────────────────────────

with open("config.json") as f:
    config = json.load(f)

with open("scored.json") as f:
    scored = json.load(f)

MODEL         = config["ai"]["model"]
TONE          = config["ai"]["cover_letter_tone"]
NAME          = config["profile"]["name"]
MIN_SCORE     = config["ai"]["min_score_to_surface"]
OUTPUT_FOLDER = config["output"]["cover_letters_folder"]

client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])

# ── Load resume from single source of truth ────────────────────────────────────

RESUME = Path("resume.txt").read_text(encoding="utf-8")

# ── Load already-written cover letter URLs ─────────────────────────────────────

def load_written_urls() -> set:
    if not os.path.exists(OUTPUT_FOLDER):
        return set()
    seen = set()
    for fname in os.listdir(OUTPUT_FOLDER):
        if not fname.endswith(".txt"):
            continue
        fpath = os.path.join(OUTPUT_FOLDER, fname)
        with open(fpath, encoding="utf-8") as f:
            for line in f:
                if line.startswith("URL:"):
                    seen.add(line.replace("URL:", "").strip())
                    break
    return seen

# ── Write cover letter for one job ────────────────────────────────────────────

def write_cover_letter(job: dict) -> str:
    prompt = f"""Write a cover letter for the following job application.

CANDIDATE:
{RESUME}

JOB:
Company: {job['company']}
Title: {job['title']}
Location: {job['location']}
Description:
{job['description'][:2500]}

INSTRUCTIONS:
- Tone: {TONE}
- Length: 3 paragraphs, under 300 words
- Paragraph 1: Why this specific company and role excites {NAME}
- Paragraph 2: Their most relevant experience and projects for this role
- Paragraph 3: Brief closing, enthusiasm, call to action
- Do NOT use generic phrases like "I am writing to express my interest"
- DO reference specific details from the job description
- Sign off as {NAME} with their email and LinkedIn
- Do not include a date or mailing address"""

    message = client.messages.create(
        model=MODEL,
        max_tokens=800,
        messages=[{"role": "user", "content": prompt}]
    )

    return message.content[0].text.strip()

# ── Main ───────────────────────────────────────────────────────────────────────

def write_all():
    os.makedirs(OUTPUT_FOLDER, exist_ok=True)

    written_urls = load_written_urls()
    candidates   = [j for j in scored if j.get("score", 0) >= MIN_SCORE]
    new_jobs     = [j for j in candidates if j.get("url") not in written_urls]
    skip_count   = len(candidates) - len(new_jobs)

    print(f"Total above threshold: {len(candidates)}")
    print(f"Already have letter:   {skip_count} (skipping)")
    print(f"Writing new letters:   {len(new_jobs)}\n")

    if not new_jobs:
        print("No new cover letters to write.")
        return

    for job in new_jobs:
        company = job["company"]
        title   = job["title"]
        score   = job["score"]

        # Letters only: titles like "Internship: Data" put a colon in the name,
        # which Windows can't check out (it broke git pull on the laptop).
        safe = lambda s: re.sub(r"[^\w\-]+", "_", s).strip("_")
        filename = f"{OUTPUT_FOLDER}/{safe(company)}_{safe(title)[:60]}.txt"

        print(f"  [{score}/10] {company} — {title}")
        letter = write_cover_letter(job)

        with open(filename, "w", encoding="utf-8") as f:
            f.write(f"Company:  {company}\n")
            f.write(f"Role:     {title}\n")
            f.write(f"Score:    {score}/10\n")
            f.write(f"URL:      {job['url']}\n")
            f.write(f"Location: {job['location']}\n")
            f.write("-" * 60 + "\n\n")
            f.write(letter)

        print(f"         Saved: {filename}\n")

    print(f"Done. {len(new_jobs)} new cover letters saved to /{OUTPUT_FOLDER}/")

if __name__ == "__main__":
    write_all()
