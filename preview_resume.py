from pathlib import Path
import resume_source
import tailor

# Builds two preview PDFs from main.tex (needs pdflatex — run on GitHub with
# the "Preview resume" workflow, or locally if LaTeX is installed):
#   resume_preview/original.pdf        your resume as-is
#   resume_preview/software_first.pdf  an example of a tailored order
#
# Use it after editing main.tex to check everything still compiles to one page.

OUT = Path("resume_preview")
SAMPLE_PLAN = {
    "projects_first": True,
    "skills": ["skill3", "skill1", "skill2"],
    "projects": ["proj2", "proj1"],
}

if __name__ == "__main__":
    if not tailor.PDFLATEX:
        raise SystemExit("pdflatex not found — run the 'Preview resume' workflow on GitHub instead.")
    OUT.mkdir(exist_ok=True)
    tex = tailor.TEMPLATE.read_text(encoding="utf-8")
    for name, plan in [("original", {}), ("software_first", SAMPLE_PLAN)]:
        pages = tailor.compile_latex(resume_source.reorder(tex, plan), OUT / f"{name}.pdf")
        print(f"{OUT / name}.pdf — {pages} page(s)")
