import json
import os
import re
import anthropic
from datetime import date
from pathlib import Path
from fpdf import FPDF

# Makes a tailored one-page resume PDF for each job at or above
# min_score_to_surface. By default Claude only REORDERS — projects
# most-relevant first, bullets within each entry, and skills — using your exact
# wording from resume.txt, so nothing untrue can sneak in.
#
# Optional (config.json → resume_tailoring), off by default because Claude
# tends to embellish ("shipped to production", "presented to stakeholders"):
#   "allow_rewording": true  — lets Claude rephrase bullets (new numbers are
#                               still rejected, but review every PDF yourself)
#   "include_summary": true  — adds a 1-2 sentence summary at the top
#
# Output: tailored_resumes/<company>_<title>.pdf, tracked in index.json
# (so each job is tailored once).

with open("config.json") as f:
    config = json.load(f)

MODEL     = config["ai"]["model"]
MIN_SCORE = config["ai"]["min_score_to_surface"]
SETTINGS  = config.get("resume_tailoring", {})
ENABLED   = SETTINGS.get("enabled", True)
FOLDER    = Path(SETTINGS.get("folder", "tailored_resumes"))
INDEX     = FOLDER / "index.json"
REWORD    = SETTINGS.get("allow_rewording", False)
SUMMARY   = SETTINGS.get("include_summary", False)


# ── Parse resume.txt ───────────────────────────────────────────────────────────
#
# Expected format (see resume.txt):
#   Header lines "Key: value" (Name, Degree, Email, LinkedIn, GitHub)
#   EXPERIENCE / PROJECTS sections: "- Heading (detail)" then indented lines
#   SKILLS section: comma-separated list

def parse_resume(text: str) -> dict:
    header, sections, current = {}, {"EXPERIENCE": [], "PROJECTS": []}, None
    skills = []
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip() or line.strip() == "---":
            continue
        if line.strip() in ("EXPERIENCE", "PROJECTS", "SKILLS"):
            current = line.strip()
            continue
        if current is None:
            key, _, value = line.partition(":")
            header[key.strip()] = value.strip()
        elif current == "SKILLS":
            line = re.sub(r"^[^,:]+:\s*", "", line)   # drop "Category:" prefix
            skills += [s.strip() for s in line.split(",") if s.strip()]
        elif line.startswith("- "):
            heading = line[2:].strip()
            m = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", heading)
            title, detail = (m.group(1), m.group(2)) if m else (heading, "")
            prefix = "exp" if current == "EXPERIENCE" else "proj"
            sections[current].append({
                "id": f"{prefix}{len(sections[current]) + 1}",
                "title": title, "detail": detail, "bullets": [],
            })
        elif sections.get(current):
            sections[current][-1]["bullets"].append(line.strip())
    return {"header": header, "experience": sections["EXPERIENCE"],
            "projects": sections["PROJECTS"], "skills": skills}


# ── Ask Claude for a tailored version ─────────────────────────────────────────

def ask_claude(client, resume: dict, job: dict) -> dict:
    slim = {
        "experience": [{k: e[k] for k in ("id", "title", "bullets")} for e in resume["experience"]],
        "projects":   [{k: p[k] for k in ("id", "title", "detail", "bullets")} for p in resume["projects"]],
        "skills":     resume["skills"],
    }
    if REWORD:
        wording = """- Rewording: you may lightly rephrase a bullet using the job's vocabulary, but ONLY
  restating what the bullet already says. Do not add outcomes, audiences, scale or context
  (no "to stakeholders", "in production", "data-driven decisions" unless the bullet says so).
  Keep each bullet under 25 words."""
    else:
        wording = """- Wording: do NOT change any words. Copy every bullet exactly, character for character —
  you are only choosing the order."""
    summary = ("""- Summary: 1-2 sentences, under 40 words, aimed at this role. Only restate facts that
  appear word-for-word in the resume — no new adjectives about impact or quality."""
               if SUMMARY else '- Summary: return an empty string "".')
    prompt = f"""Tailor this resume for the job below by choosing the best ORDER for its contents.

RESUME (JSON):
{json.dumps(slim, indent=1)}

JOB:
Company: {job['company']}
Title: {job['title']}
Description:
{job['description'][:2500]}

RULES — follow exactly:
- Never invent facts, tools, numbers, employers, or results. Every claim must come from the resume.
- Experience: keep every entry, in the original order. You may reorder and reword the bullets
  within an entry to lead with what matters for this job. Keep the same number of bullets.
- Projects: keep every project, ordered most-relevant first. Same bullet rules.
{wording}
- Skills: reorder so the most relevant come first. Use only skills from the list. Keep all of them.
{summary}

Respond in JSON only, no markdown:
{{
  "summary": "...",
  "experience": [{{"id": "exp1", "bullets": ["...", "..."]}}],
  "projects": [{{"id": "proj1", "bullets": ["..."]}}],
  "skills": ["..."]
}}"""
    message = client.messages.create(
        model=MODEL, max_tokens=1500,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = message.content[0].text
    start, end = raw.find("{"), raw.rfind("}")
    return json.loads(raw[start:end + 1])


# ── Guard against invented facts ──────────────────────────────────────────────

def numbers_in(text: str) -> set:
    return set(re.findall(r"\d[\d,.]*\+?", text))


def safe_bullets(original: list[str], proposed) -> list[str]:
    """Use Claude's bullets only if they pass the checks; otherwise keep the original."""
    if not isinstance(proposed, list) or len(proposed) != len(original):
        return original
    if not REWORD:
        # Reorder only: must be exactly the original bullets in a new order
        return [b.strip() for b in proposed] if sorted(b.strip() for b in proposed if isinstance(b, str)) == sorted(original) else original
    allowed = numbers_in(" ".join(original))
    if any(not isinstance(b, str) or not b.strip() or numbers_in(b) - allowed for b in proposed):
        return original
    return [b.strip() for b in proposed]


def apply_tailoring(resume: dict, t: dict) -> dict:
    def merge(entries, proposed, keep_order):
        by_id = {p.get("id"): p for p in proposed or [] if isinstance(p, dict)}
        order = [e["id"] for e in entries]
        if not keep_order:
            ranked = [p.get("id") for p in proposed or [] if isinstance(p, dict) and p.get("id") in order]
            order = list(dict.fromkeys(ranked + order))
        lookup = {e["id"]: e for e in entries}
        return [{**lookup[i], "bullets": safe_bullets(lookup[i]["bullets"],
                                                      by_id.get(i, {}).get("bullets"))}
                for i in order]

    known = {s.lower(): s for s in resume["skills"]}
    skills = [known[s.lower()] for s in t.get("skills", []) if isinstance(s, str) and s.lower() in known]
    skills = list(dict.fromkeys(skills + resume["skills"]))

    all_text = json.dumps(resume)
    summary = t.get("summary", "") if SUMMARY and isinstance(t.get("summary"), str) else ""
    if numbers_in(summary) - numbers_in(all_text) or len(summary.split()) > 60:
        summary = ""

    return {**resume, "summary": summary.strip(),
            "experience": merge(resume["experience"], t.get("experience"), keep_order=True),
            "projects":   merge(resume["projects"], t.get("projects"), keep_order=False),
            "skills": skills}


# ── PDF ────────────────────────────────────────────────────────────────────────

def latin1(text: str) -> str:
    """Core PDF fonts only cover Latin-1, so swap common Unicode punctuation."""
    for a, b in {"–": "-", "—": "-", "‘": "'", "’": "'", "“": '"', "”": '"',
                 "•": "-", "…": "...", "→": "->", " ": " "}.items():
        text = text.replace(a, b)
    return text.encode("latin-1", "replace").decode("latin-1")


class ResumePDF(FPDF):
    def section(self, title):
        self.ln(2)
        self.set_font("Helvetica", "B", 11)
        self.set_text_color(30, 60, 110)
        self.cell(0, 5.5, title.upper(), new_x="LMARGIN", new_y="NEXT")
        self.set_draw_color(30, 60, 110)
        self.line(self.l_margin, self.get_y(), self.w - self.r_margin, self.get_y())
        self.ln(1.5)
        self.set_text_color(0, 0, 0)

    def entry(self, title, detail, bullets):
        self.set_font("Helvetica", "B", 10.5)
        width = self.w - self.l_margin - self.r_margin
        detail_w = self.get_string_width(latin1(detail)) + 2 if detail else 0
        self.cell(width - detail_w, 5.5, latin1(title))
        if detail:
            self.set_font("Helvetica", "I", 9.5)
            self.cell(detail_w, 5.5, latin1(detail), align="R")
        self.ln(5.5)
        self.set_font("Helvetica", "", 10)
        for b in bullets:
            self.set_x(self.l_margin + 3)
            self.cell(3, 5.1, "-")
            self.multi_cell(width - 6, 5.1, latin1(b), new_x="LMARGIN", new_y="NEXT")
        self.ln(1.8)


def render_pdf(r: dict, path: Path):
    h = r["header"]
    pdf = ResumePDF(format="Letter")
    pdf.set_margins(15, 13, 15)
    pdf.set_auto_page_break(True, 12)
    pdf.add_page()
    pdf.set_title(f"{h.get('Name', '')} - Resume")
    pdf.set_author(h.get("Name", ""))

    pdf.set_font("Helvetica", "B", 18)
    pdf.cell(0, 8, latin1(h.get("Name", "")), align="C", new_x="LMARGIN", new_y="NEXT")
    contact = h.get("Email", "").replace("Phone:", "").replace("  ", " ")
    links = [h.get(k, "").replace("https://", "").replace("www.", "").rstrip("/")
             for k in ("LinkedIn", "GitHub") if h.get(k)]
    pdf.set_font("Helvetica", "", 9)
    pdf.cell(0, 5, latin1(" | ".join([contact] + links)), align="C", new_x="LMARGIN", new_y="NEXT")

    if r.get("summary"):
        pdf.ln(2)
        pdf.set_font("Helvetica", "", 10.5)
        pdf.multi_cell(0, 5.2, latin1(r["summary"]), align="C", new_x="LMARGIN", new_y="NEXT")

    if h.get("Degree"):
        pdf.section("Education")
        m = re.match(r"(.*?)\s*\(([^()]*)\)\s*$", h["Degree"])
        pdf.entry(*(m.groups() if m else (h["Degree"], "")), [])

    pdf.section("Projects")
    for p in r["projects"]:
        pdf.entry(p["title"], p["detail"], p["bullets"])

    pdf.section("Experience")
    for e in r["experience"]:
        pdf.entry(e["title"], e["detail"], e["bullets"])

    pdf.section("Skills")
    pdf.set_font("Helvetica", "", 10)
    pdf.multi_cell(0, 5.1, latin1(", ".join(r["skills"])), new_x="LMARGIN", new_y="NEXT")

    pdf.output(str(path))
    return pdf.pages_count


# ── LaTeX mode: your own resume design, reordered ─────────────────────────────
#
# When main.tex exists and pdflatex is installed (it is on GitHub Actions),
# tailored resumes are built from YOUR LaTeX file: same template, fonts, icons
# and QR code. Claude only chooses an order — Experience vs Projects first,
# skill categories, projects, and bullets — and every line stays exactly as
# you wrote it. Otherwise the simple built-in PDF layout is used.

import shutil
import subprocess
import tempfile
import resume_source

TEMPLATE = Path(SETTINGS.get("latex_template", "main.tex"))
PDFLATEX = shutil.which("pdflatex")
STYLE    = "latex" if TEMPLATE.exists() and PDFLATEX else "simple"


def ask_claude_order(client, outline: dict, job: dict) -> dict:
    prompt = f"""Choose the best ORDER for this resume's contents for the job below.
You cannot change any wording — only the order.

RESUME (ids and text):
{json.dumps(outline, indent=1, ensure_ascii=False)}

JOB:
Company: {job['company']}
Title: {job['title']}
Description:
{job['description'][:2500]}

Decide:
- projects_first: true if the Projects section is more relevant to this job than Experience
  (e.g. software roles where the projects show the key skills), else false.
- skills: all skill ids, most relevant category first.
- experience_bullets: for each experience id, the bullet indexes (0-based) in the best order.
  Jobs themselves stay in date order.
- projects: all project ids, most relevant first.
- project_bullets: for each project id, its bullet indexes in the best order.

Respond in JSON only, no markdown:
{{"projects_first": false, "skills": ["skill1", "..."],
  "experience_bullets": {{"exp1": [0, 1, 2]}}, "projects": ["proj1", "..."],
  "project_bullets": {{"proj1": [0]}}}}"""
    message = client.messages.create(
        model=MODEL, max_tokens=600,
        messages=[{"role": "user", "content": prompt}],
    )
    raw = message.content[0].text
    start, end = raw.find("{"), raw.rfind("}")
    return json.loads(raw[start:end + 1])


def compile_latex(tex: str, out_path: Path) -> int:
    """Compile with pdflatex next to the template's images. Returns page count."""
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for asset in TEMPLATE.parent.glob("*"):
            if asset.suffix.lower() in {".png", ".jpg", ".jpeg", ".pdf", ".cls", ".sty", ".eps"} \
                    and asset.is_file() and asset.resolve() != out_path.resolve():
                shutil.copy(asset, tmp / asset.name)
        (tmp / "resume.tex").write_text(tex, encoding="utf-8")
        result = subprocess.run(
            [PDFLATEX, "-interaction=nonstopmode", "-halt-on-error", "resume.tex"],
            cwd=tmp, capture_output=True, text=True, timeout=120)
        pdf = tmp / "resume.pdf"
        if result.returncode != 0 or not pdf.exists():
            log = (tmp / "resume.log").read_text(errors="replace") if (tmp / "resume.log").exists() else ""
            errors = [l for l in log.splitlines() if l.startswith("!")][:3]
            raise RuntimeError("pdflatex failed: " + (" | ".join(errors) or result.stdout[-300:]))
        shutil.copy(pdf, out_path)
        m = re.search(r"Output written on .*?\((\d+) page", (tmp / "resume.log").read_text(errors="replace"))
        return int(m.group(1)) if m else 1


def tailor_latex(client, tex: str, job: dict, out_path: Path) -> int:
    plan = ask_claude_order(client, resume_source.outline(resume_source.parse(tex)), job)
    return compile_latex(resume_source.reorder(tex, plan), out_path)


# ── Main ───────────────────────────────────────────────────────────────────────

def safe_name(company: str, title: str) -> str:
    title = re.sub(r"[^\w\-]+", "_", title).strip("_")[:60]
    return f"{company}_{title}.pdf"


def tailor_all():
    if not ENABLED:
        print("Resume tailoring is off (config.json → resume_tailoring.enabled).")
        return

    FOLDER.mkdir(exist_ok=True)
    index = json.loads(INDEX.read_text()) if INDEX.exists() else {}
    with open("scored.json") as f:
        scored = json.load(f)

    candidates = [j for j in scored if j.get("score", 0) >= MIN_SCORE]

    def done(job):
        e = index.get(job["url"])
        # Redo PDFs made in the simple layout once your LaTeX design is available
        return e and (FOLDER / e["file"]).exists() and \
            (e.get("style", "simple") == STYLE or STYLE == "simple")

    new_jobs = [j for j in candidates if not done(j)]

    print(f"Resume style:        {'your LaTeX design (' + str(TEMPLATE) + ')' if STYLE == 'latex' else 'simple built-in layout'}")
    if TEMPLATE.exists() and not PDFLATEX:
        print("                     (pdflatex not installed here — runs on GitHub use your design)")
    print(f"Above threshold:     {len(candidates)}")
    print(f"Already tailored:    {len(candidates) - len(new_jobs)} (skipping)")
    print(f"Tailoring new:       {len(new_jobs)}\n")
    if not new_jobs:
        return

    client = anthropic.Anthropic(api_key=os.environ["ANTHROPIC_API_KEY"])
    if STYLE == "latex":
        tex = TEMPLATE.read_text(encoding="utf-8")
    else:
        resume = parse_resume(Path("resume.txt").read_text(encoding="utf-8"))

    for job in new_jobs:
        print(f"  [{job['score']}/10] {job['company']} — {job['title']}")
        name = safe_name(job["company"], job["title"])
        try:
            if STYLE == "latex":
                pages = tailor_latex(client, tex, job, FOLDER / name)
            else:
                pages = render_pdf(apply_tailoring(resume, ask_claude(client, resume, job)), FOLDER / name)
        except (json.JSONDecodeError, ValueError, anthropic.APIError, RuntimeError,
                subprocess.TimeoutExpired) as e:
            print(f"         ⚠ skipped ({type(e).__name__}: {str(e)[:150]}) — will retry next run")
            continue
        index[job["url"]] = {"file": name, "company": job["company"], "title": job["title"],
                             "date": date.today().isoformat(), "style": STYLE}
        INDEX.write_text(json.dumps(index, indent=2))
        warn = f"  ⚠ {pages} pages — trim resume.txt" if pages > 1 else ""
        print(f"         Saved: {FOLDER / name}{warn}\n")


if __name__ == "__main__":
    tailor_all()
