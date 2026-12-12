# Job Search Agent

A daily pipeline that finds internships, scores how well you fit each one with
Claude, tailors your LaTeX resume to each job, and emails you a ranked digest.
It runs on GitHub Actions, so it needs no server.

## What it does each day

| Step | Script | What happens |
|---|---|---|
| 1 | `resume_source.py` | Reads your `main.tex` and writes a plain-text `resume.txt` for Claude to read |
| 2 | `searcher.py` | Pulls postings from Greenhouse, Ashby and Workday job boards and the [SimplifyJobs](https://github.com/SimplifyJobs) internship list, then filters by title, location and keywords |
| 3 | `prune.py` | Moves filled or removed postings to `stale.json` (never prunes a board that failed to load) |
| 4 | `scorer.py` | Rates each new job against your resume on a fixed rubric. Claude gives the ratings; code computes the 1–10 score |
| 5 | `writer.py` | Drafts a cover letter for each job at or above your threshold |
| 6 | `tailor.py` | Reorders your resume's skills and projects for each job and compiles a PDF |
| 7 | `outreach.py` | Finds any recruiting email in the posting and builds LinkedIn search links. Nothing is sent, and nothing is scraped |
| 8 | `tracker.py` | Updates `applications.csv`, your application list |
| 9 | `interview_prep.py` | When you set a job's status to `interview`, writes a prep pack |
| 10 | `skill_gaps.py` | Monthly: groups the gaps across jobs into "what to learn next" |
| 11 | `digest.py` | Emails new matches with cover letters, resumes, follow-up reminders and prep packs |

`python run.py` runs them all in order.

## Design choices

- **The score is computed in code.** Claude rates four criteria (role fit,
  skills, eligibility, standout) against written anchors, and the formula in
  `scorer.py` turns those ratings into the score. Jobs near the cut-off are
  rated twice and the two scores averaged, which keeps scores steady from run
  to run.
- **No invented facts.** Resume tailoring only reorders your lines; your bullet
  wording is never changed. Interview prep and skill-gap prompts may only use
  facts from your resume, and leave `[blanks]` for details it doesn't give.
- **Polite to job sites.** Workday requests are paced, and the search stops for
  the day the first time Workday refuses a request (HTTP 429). A board that
  fails keeps its jobs instead of having them pruned.
- **Nothing goes out without you.** Outreach is drafts and search links only.
  You apply and send messages yourself.

## Setup

> **Run your own copy as a private repository.** The agent saves your
> applications, cover letters and resume back to the repo. The daily workflow
> refuses to save anything if the repo is public.

1. Create a **private** repo from this one (*Use this template*, or clone it
   and push to a new private repo).
2. Delete the "Your data" block in `.gitignore` so the daily run can save its results.
3. Replace `main.tex` with your resume, using the same commands as the sample.
4. Edit `config.json`: your profile, graduation date, target roles, locations,
   keywords and job boards.
5. Add repository secrets (*Settings → Secrets and variables → Actions*):
   - `ANTHROPIC_API_KEY`
   - `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` (a Gmail
     [app password](https://support.google.com/accounts/answer/185833), not
     your normal password)
6. Run the **Daily job search** workflow once from the Actions tab. After that
   it runs every morning.

To run it locally instead: `pip install -r requirements.txt`, copy `.env.example`
to `.env` and fill it in, install a LaTeX distribution with `pdflatex`, then
run `python run.py`.

## Day-to-day

- Read the digest email and apply to the jobs you like.
- In `applications.csv`, set a job's status to `applied` to get follow-up
  reminders at 7 and 14 days. Set it to `interview` to get a prep pack. Set
  `offer` or `rejected` to stop reminders.
- To check resume changes, run the **Preview resume** workflow. It builds your
  resume and a sample reordered version as PDFs.

## Notes

- Workday often refuses requests from GitHub's shared servers. Running
  `python searcher.py` from a home connection works better.
- Each new job costs one or two Claude calls. Jobs that were already scored are
  not scored again.
- The resume template is based on
  [Jake Gutierrez's resume](https://github.com/jakegut/resume) (MIT).

## License

MIT. See `LICENSE`.
