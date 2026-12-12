import os
import sys
import subprocess
from datetime import datetime
from pathlib import Path

# ── Load .env file ─────────────────────────────────────────────────────────────

env_path = Path(".env")
if env_path.exists():
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())

# ── Check API key is set ───────────────────────────────────────────────────────

if not os.environ.get("ANTHROPIC_API_KEY"):
    print("❌ ANTHROPIC_API_KEY is not set.")
    print("   Add it to your .env file:")
    print('   ANTHROPIC_API_KEY=sk-ant-your-key-here')
    sys.exit(1)

# ── Run a script and stream its output ────────────────────────────────────────

def run(script: str):
    print(f"\n{'─' * 60}")
    print(f"▶ Running {script}...")
    print(f"{'─' * 60}")
    result = subprocess.run(
        [sys.executable, script],
        env=os.environ
    )
    if result.returncode != 0:
        print(f"\n❌ {script} failed. Fix the error above and run again.")
        sys.exit(1)

# ── Main ───────────────────────────────────────────────────────────────────────

print(f"\n🤖 Job Agent — {datetime.now().strftime('%A %B %d, %Y %I:%M %p')}")
print("Running full pipeline: search → prune → score → write → tailor → outreach → track → interview prep → email → open\n")

run("resume_source.py")
run("searcher.py")
run("prune.py")
run("scorer.py")
run("writer.py")
run("tailor.py")
run("outreach.py")
run("tracker.py")
run("interview_prep.py")
run("skill_gaps.py")
run("digest.py")
run("open_top.py")

print(f"\n{'─' * 60}")
print("✅ Done! Check:")
print("   • applications.csv  — your ranked job list")
print("   • cover_letters/    — tailored cover letters")
print("   • tailored_resumes/ — tailored resume PDFs")
print(f"{'─' * 60}\n")
