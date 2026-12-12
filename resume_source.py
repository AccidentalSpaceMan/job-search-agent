import json
import re
from pathlib import Path

# Reads your LaTeX resume (main.tex — Jake's Resume template) so the agent can
#   1. regenerate resume.txt from it (the plain-text copy Claude reads when
#      scoring, writing cover letters and drafting outreach), and
#   2. build tailored versions that only REORDER your exact LaTeX lines.
#
#   python resume_source.py    → rewrites resume.txt from main.tex
#
# Edit your resume in main.tex (e.g. in Overleaf, then copy it here) — not
# resume.txt, which is overwritten on every run.

with open("config.json") as f:
    config = json.load(f)

TEMPLATE = Path(config.get("resume_tailoring", {}).get("latex_template", "main.tex"))


# ── LaTeX → plain text ─────────────────────────────────────────────────────────

def plain(tex: str) -> str:
    t = tex.replace("\\\\", " ")          # LaTeX line breaks
    t = t.replace(r"\&", "&").replace(r"\%", "%").replace(r"\$", "$")
    t = t.replace("$|$", "|").replace(r"$\cdot$", "·")
    t = re.sub(r"\\textsubscript\{([^}]*)\}", r"\1", t)
    t = t.replace("---", "—").replace("--", "–")
    for _ in range(3):  # unwrap nested \textbf{..}, \emph{..}, ...
        t = re.sub(r"\\(?:textbf|textit|emph|underline|small|large|Large|Huge|scshape)\s*\{([^{}]*)\}", r"\1", t)
    t = re.sub(r"\\[a-zA-Z]+\*?", "", t)       # drop remaining commands
    t = t.replace("{", "").replace("}", "")
    return re.sub(r"\s+", " ", t).strip(" ,")


def args(line: str) -> list[str]:
    """Top-level {...} groups on a line, e.g. '{A}{B}' → ['A', 'B']."""
    out, depth, cur = [], 0, ""
    for ch in line:
        if ch == "{":
            if depth:
                cur += ch
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth:
                cur += ch
            else:
                out.append(cur)
                cur = ""
        elif depth:
            cur += ch
    return out


# ── Parse main.tex into editable parts ────────────────────────────────────────

def is_item(line: str) -> bool:
    return line.strip().startswith(r"\resumeItem{")


def split_sections(lines: list[str]):
    """Returns (head, [(name, lines)], tail). A section starts at its
    '%----' comment (if directly above) or its \\section line."""
    starts = []
    for i, line in enumerate(lines):
        m = re.match(r"\s*\\section\{([^}]*)\}", line)
        if m:
            s = i - 1 if i > 0 and lines[i - 1].strip().startswith("%---") else i
            starts.append((m.group(1), s))
    end_doc = next(i for i, l in enumerate(lines) if l.strip().startswith(r"\end{document}"))
    head = lines[:starts[0][1]]
    sections = []
    for k, (name, s) in enumerate(starts):
        e = starts[k + 1][1] if k + 1 < len(starts) else end_doc
        sections.append((name, lines[s:e]))
    return head, sections, lines[end_doc:]


def split_blocks(sec: list[str], marker: str):
    """Split a section into (before, [blocks], after) at lines starting with marker."""
    idx = [i for i, l in enumerate(sec) if l.strip().startswith(marker)]
    if not idx:
        return sec, [], []
    end = next((i for i in range(idx[-1], len(sec))
                if sec[i].strip().startswith(r"\resumeSubHeadingListEnd")), len(sec))
    blocks = [sec[s:(idx[k + 1] if k + 1 < len(idx) else end)] for k, s in enumerate(idx)]
    # Fix a block whose bullet list was never closed
    for b in blocks:
        if sum(r"\resumeItemListStart" in l for l in b) > sum(r"\resumeItemListEnd" in l for l in b):
            last = max(i for i, l in enumerate(b) if is_item(l))
            b.insert(last + 1, "          \\resumeItemListEnd")
    return sec[:idx[0]], blocks, sec[end:]


def parse(text: str) -> dict:
    lines = text.splitlines()
    head, sections, tail = split_sections(lines)
    doc = {"head": head, "sections": sections, "tail": tail}

    for name, sec in sections:
        key = name.lower()
        if key == "skills":
            doc["skill_lines"] = [i for i, l in enumerate(sec)
                                  if re.match(r"\s*\\textbf\{[^}]*\}\{:", l)]
        elif key == "experience":
            doc["experience"] = split_blocks(sec, r"\resumeSubheading")
        elif key == "projects":
            doc["projects"] = split_blocks(sec, r"\resumeProjectHeading")
    return doc


def entry_heading(block: list[str]) -> list[str]:
    """Heading args of a \\resumeSubheading / \\resumeProjectHeading block."""
    out = []
    for line in block[1:3]:
        if line.strip().startswith("{"):
            out += args(line.strip())
    return out


def items(block: list[str]) -> list[str]:
    return [l for l in block if is_item(l)]


# ── Plain-text summary for Claude ─────────────────────────────────────────────

def outline(doc: dict) -> dict:
    """What Claude sees when choosing an order — ids + plain text only."""
    sec = dict(doc["sections"])
    skills = [plain(sec["Skills"][i]) for i in doc.get("skill_lines", [])]
    exp = [{"id": f"exp{k + 1}", "heading": " | ".join(plain(a) for a in entry_heading(b)),
            "bullets": [plain(args(l.strip())[0]) for l in items(b)]}
           for k, b in enumerate(doc["experience"][1])]
    proj = [{"id": f"proj{k + 1}", "heading": " | ".join(plain(a) for a in entry_heading(b) if a),
             "bullets": [plain(args(l.strip())[0]) for l in items(b)]}
            for k, b in enumerate(doc["projects"][1])]
    return {"skills": [{"id": f"skill{k + 1}", "line": s} for k, s in enumerate(skills)],
            "experience": exp, "projects": proj}


# ── resume.txt ────────────────────────────────────────────────────────────────

def to_resume_txt(text: str) -> str:
    doc = parse(text)
    head = "\n".join(doc["head"])
    name = re.search(r"\\Huge[^}\n]*?\\color\{accent\}\s*([^}]*)\}", head)
    phone = re.search(r"\\faPhone\\?\s*([\d\-() ]+)", head)
    email = re.search(r"mailto:([^}]+)\}", head)
    links = dict(re.findall(r"\\href\{(https?://[^}]+)\}\{[^\n]*?\\fa(Linkedin|Github)", head))
    links = {v: k for k, v in links.items()}

    sec = dict(doc["sections"])
    edu = entry_heading(split_blocks(sec["Education"], r"\resumeSubheading")[1][0])
    edu_items = items(split_blocks(sec["Education"], r"\resumeSubheading")[1][0])
    o = outline(doc)

    out = [f"Name: {name.group(1).strip() if name else ''}",
           f"Degree: {plain(edu[2])}, {plain(edu[0])} ({plain(edu[1])})" if len(edu) >= 3 else "",
           f"Email: {email.group(1) if email else ''} | Phone: {phone.group(1).strip() if phone else ''}",
           f"LinkedIn: {links.get('Linkedin', '')}",
           f"GitHub: {links.get('Github', '')}"]
    out += [f"Education note: {plain(args(l.strip())[0])}" for l in edu_items]

    out += ["", "EXPERIENCE"]
    for e, b in zip(o["experience"], doc["experience"][1]):
        h = [plain(a) for a in entry_heading(b)]          # company, dates, title, location
        out.append(f"- {h[2]}, {h[0]} ({h[1]}; {h[3]})" if len(h) >= 4 else f"- {e['heading']}")
        out += [f"  {x}" for x in e["bullets"]]
        out.append("")

    out += ["PROJECTS"]
    for p, b in zip(o["projects"], doc["projects"][1]):
        h = [plain(a) for a in entry_heading(b)]
        title, _, tech = h[0].partition(" | ")
        detail = "; ".join(x for x in (tech, h[1] if len(h) > 1 else "") if x)
        out.append(f"- {title} ({detail})" if detail else f"- {title}")
        out += [f"  {x}" for x in p["bullets"]]
        out.append("")

    out += ["SKILLS"] + [s["line"] for s in o["skills"]]
    return "\n".join(l for l in out if l is not None) + "\n"


# ── Build a reordered .tex ────────────────────────────────────────────────────

def is_perm(order, n) -> bool:
    return isinstance(order, list) and sorted(order) == list(range(n))


def reorder(text: str, plan: dict) -> str:
    """Apply Claude's ordering plan. Only reorders whole lines/blocks you wrote;
    any invalid part of the plan is ignored (original order kept)."""
    doc = parse(text)
    sections = [(n, list(s)) for n, s in doc["sections"]]
    sec = dict(sections)

    # Skills: reorder category lines
    sl = doc.get("skill_lines", [])
    order = [int(str(x).replace("skill", "")) - 1 for x in plan.get("skills", [])
             if str(x).replace("skill", "").isdigit()]
    if sl and is_perm(order, len(sl)):
        original = [sec["Skills"][i] for i in sl]
        for slot, k in zip(sl, order):
            sec["Skills"][slot] = original[k]

    def reorder_items(block, idx_order):
        pos = [i for i, l in enumerate(block) if is_item(l)]
        if is_perm(idx_order, len(pos)):
            original = [block[i] for i in pos]
            for slot, k in zip(pos, idx_order):
                block[slot] = original[k]
        return block

    # Experience: keep jobs in date order, reorder bullets inside each
    before, blocks, after = doc["experience"]
    bullets = plan.get("experience_bullets", {})
    blocks = [reorder_items(list(b), bullets.get(f"exp{k + 1}")) for k, b in enumerate(blocks)]
    sec["Experience"] = before + [l for b in blocks for l in b] + after

    # Projects: reorder projects, and bullets inside each
    before, blocks, after = doc["projects"]
    pb = plan.get("project_bullets", {})
    blocks = [reorder_items(list(b), pb.get(f"proj{k + 1}")) for k, b in enumerate(blocks)]
    porder = [int(str(x).replace("proj", "")) - 1 for x in plan.get("projects", [])
              if str(x).replace("proj", "").isdigit()]
    if is_perm(porder, len(blocks)):
        blocks = [blocks[k] for k in porder]
    sec["Projects"] = before + [l for b in blocks for l in b] + after

    # Section order: Experience and Projects may swap; Education/Skills stay put
    names = [n for n, _ in sections]
    if plan.get("projects_first") and "Experience" in names and "Projects" in names:
        i, j = names.index("Experience"), names.index("Projects")
        names[i], names[j] = names[j], names[i]

    out = doc["head"] + [l for n in names for l in sec[n]] + doc["tail"]
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    if not TEMPLATE.exists():
        print(f"{TEMPLATE} not found — leaving resume.txt as is.")
    else:
        Path("resume.txt").write_text(to_resume_txt(TEMPLATE.read_text(encoding="utf-8")),
                                      encoding="utf-8")
        print(f"resume.txt regenerated from {TEMPLATE}")
