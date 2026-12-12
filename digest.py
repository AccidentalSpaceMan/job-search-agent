import csv
import html
import json
import os
import smtplib
import sys
import time
from datetime import date
from email.message import EmailMessage
from pathlib import Path

import followup

# Emails you a summary of new job matches, with their cover letters attached.
# Runs in run.py after tracker.py. Each job is emailed once — sent URLs are
# remembered in emailed.json.
#
#   python digest.py            send the digest (if there's anything new)
#   python digest.py --preview  write digest_preview.html instead of sending
#
# Setup (Gmail):
#   1. Turn on 2-Step Verification for your Google account.
#   2. Create an app password at https://myaccount.google.com/apppasswords
#   3. Add these two lines to .env:
#        GMAIL_ADDRESS=you@gmail.com
#        GMAIL_APP_PASSWORD=the16charpassword

with open("config.json") as f:
    config = json.load(f)

CSV_PATH      = config["output"]["csv_path"]
LETTERS_DIR   = config["output"]["cover_letters_folder"]
MIN_SCORE     = config["ai"]["min_score_to_surface"]
DIGEST        = config.get("email_digest", {})
ENABLED       = DIGEST.get("enabled", True)
TO_ADDRESS    = DIGEST.get("to") or config["profile"]["email"]
SEND_IF_EMPTY = DIGEST.get("send_when_empty", False)
REMINDER_MAX  = DIGEST.get("reminder_count", 5)
EMAILED_PATH  = "emailed.json"
PREP_INDEX    = "interview_prep/index.json"
GAPS_PATH     = "skill_gaps.json"
PREVIEW_PATH  = "digest_preview.html"
OUTREACH      = {}   # filled from outreach.json in main()

# Careers pages with no public API (Google, Microsoft, Amazon, Meta, Apple).
# Every `every_days` days the digest includes a reminder to check them by
# hand — and sends even if there are no new matches that day.
MANUAL        = config.get("manual_checks", {})
MANUAL_SITES  = MANUAL.get("sites", [])
MANUAL_EVERY  = MANUAL.get("every_days", 7)
REMINDER_PATH = "reminders.json"


def manual_check_due() -> bool:
    if not MANUAL_SITES:
        return False
    last = load_json(REMINDER_PATH, {}).get("manual_checks_last_sent")
    if not last:
        return True
    return (date.today() - date.fromisoformat(last)).days >= MANUAL_EVERY


# ── Load data ──────────────────────────────────────────────────────────────────

def load_json(path: str, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_tracker() -> list[dict]:
    if not os.path.exists(CSV_PATH):
        return []
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def as_int(value) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def resumes_by_url() -> dict:
    """Map job URL → tailored resume PDF, from tailor.py's index.json."""
    folder = Path(config.get("resume_tailoring", {}).get("folder", "tailored_resumes"))
    index = load_json(str(folder / "index.json"), {})
    return {url: folder / e["file"] for url, e in index.items() if (folder / e["file"]).exists()}


def cover_letters_by_url() -> dict:
    """Map job URL → cover letter path, using the URL: line writer.py adds."""
    found = {}
    if not os.path.isdir(LETTERS_DIR):
        return found
    for path in Path(LETTERS_DIR).glob("*.txt"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("URL:"):
                found[line.replace("URL:", "").strip()] = path
                break
    return found


# ── Build the email ────────────────────────────────────────────────────────────

def score_color(score: int) -> str:
    if score >= 7:
        return "#1a7f37"
    if score >= 5:
        return "#9a6700"
    return "#57606a"


def days_old(posted: str):
    try:
        return (date.today() - date.fromisoformat(posted)).days
    except (TypeError, ValueError):
        return None


def age_label(posted: str) -> str:
    d = days_old(posted)
    if d is None:
        return "posting date unknown"
    if d <= 0:
        return "posted today"
    if d == 1:
        return "posted yesterday"
    if d < 60:
        return f"posted {d} days ago"
    return f"posted {d // 30} months ago"


def age_style(posted: str) -> str:
    """Green + bold for fresh postings — those are the ones to apply to today."""
    d = days_old(posted)
    if d is not None and d <= 2:
        return "color:#1a7f37;font-weight:600"
    return "color:#57606a"


def freshness_key(job: dict, details: dict):
    """Sort newest postings first, then by score. Unknown dates go last."""
    d = days_old(details.get(job["url"], {}).get("posted", ""))
    return (d if d is not None else 10_000, -as_int(job.get("score")))


def outreach_block(url: str) -> str:
    """Who to contact after applying + a draft note (from outreach.py)."""
    o = OUTREACH.get(url)
    if not o:
        return ""
    e = html.escape
    lines = []
    if o.get("emails"):
        mails = ", ".join(f'<a href="mailto:{e(m)}" style="color:#0969da">{e(m)}</a>' for m in o["emails"])
        lines.append(f'<div style="margin-bottom:4px">📧 In the posting: {mails}</div>')
    links = " · ".join(f'<a href="{e(l["url"])}" style="color:#0969da">{e(l["label"])}</a>'
                       for l in o.get("links", []))
    if links:
        lines.append(f'<div style="margin-bottom:6px">🔎 Find someone: {links}</div>')
    if o.get("draft"):
        draft = e(o["draft"]).replace("\n", "<br>")
        lines.append('<div style="font-size:12px;color:#57606a;margin-bottom:2px">'
                     'Draft note — rewrite it in your own words before sending:</div>'
                     f'<div style="background:#f6f8fa;border-left:3px solid #d0d7de;padding:8px 10px;'
                     f'font-size:13px;color:#24292f">{draft}</div>')
    return ('<div style="margin-top:12px;padding-top:10px;border-top:1px dashed #d0d7de;font-size:13px">'
            '<div style="font-weight:600;margin-bottom:6px">🤝 After you apply, reach out</div>'
            + "".join(lines) + "</div>")


def job_card(job: dict, details: dict, has_letter: bool) -> str:
    e = html.escape
    score = as_int(job.get("score"))
    reason = details.get("reason", job.get("notes", ""))
    highlights = details.get("highlights", [])[:3]
    concerns = details.get("concerns", [])[:3]

    def bullets(items, label):
        if not items:
            return ""
        lis = "".join(f"<li>{e(i)}</li>" for i in items)
        return (f'<p style="margin:8px 0 2px;font-weight:600;font-size:13px">{label}</p>'
                f'<ul style="margin:0;padding-left:18px;font-size:13px;color:#333">{lis}</ul>')

    letter = ("📎 Cover letter + tailored resume attached" if has_letter else "")
    return f"""
<div style="border:1px solid #d0d7de;border-radius:8px;padding:14px 16px;margin:0 0 12px">
  <div style="font-size:12px;color:#57606a">{e(job['company'])} · {e(job.get('location', ''))} ·
    <span style="{age_style(details.get('posted', ''))}">{age_label(details.get('posted', ''))}</span></div>
  <div style="font-size:16px;font-weight:600;margin:2px 0 6px">
    <span style="display:inline-block;min-width:42px;color:#fff;background:{score_color(score)};
      border-radius:4px;padding:1px 6px;font-size:13px;text-align:center;margin-right:6px">{score}/10</span>
    {e(job['title'])}
  </div>
  <p style="margin:0;font-size:14px;color:#24292f">{e(reason)}</p>
  {bullets(highlights, "✅ Strengths")}
  {bullets(concerns, "⚠️ Gaps")}
  <p style="margin:10px 0 0;font-size:14px">
    <a href="{e(job['url'])}" style="color:#0969da;font-weight:600">View &amp; apply →</a>
    <span style="color:#57606a;font-size:12px;margin-left:10px">{letter}</span>
  </p>
  {outreach_block(job['url'])}
</div>"""


def prep_section(packs) -> str:
    """Interview prep packs not emailed yet (see interview_prep.py)."""
    e = html.escape

    def ul(items):
        return ('<ul style="margin:4px 0 10px;padding-left:18px;font-size:13px">'
                + "".join(f"<li style='margin-bottom:6px'>{i}</li>" for i in items) + "</ul>")

    def h(t):
        return f'<div style="font-weight:600;font-size:14px;margin-top:10px">{t}</div>'

    cards = []
    for url, p in packs:
        k = p["pack"]
        body = [f'<p style="margin:4px 0 8px;font-size:14px">{e(k["role_summary"])}</p>',
                h("💻 Technical questions to expect"),
                ul(f"<b>{e(q['question'])}</b><br><span style='color:#57606a'>Why: {e(q['why'])}</span>"
                   f"<br>Approach: {e(q['approach'])}" for q in k["technical"]),
                h("🗣️ Behavioral questions"),
                ul(f"<b>{e(q['question'])}</b><br><span style='color:#57606a'>Story: {e(q['story'])}</span>"
                   f"<br>{e(q['outline'])}" for q in k["behavioral"]),
                h("⚠️ Gaps they may ask about"),
                ul(f"<b>{e(g['gap'])}</b><br>{e(g['answer'])}" for g in k["gaps"]),
                h("❓ Questions to ask them"), ul(e(q) for q in k["questions_to_ask"]),
                h("🔍 Look up before the interview"), ul("☐ " + e(q) for q in k["research_checklist"])]
        cards.append(f"""
<div style="border:2px solid #8250df;border-radius:8px;padding:14px 16px;margin:0 0 12px">
  <div style="font-size:16px;font-weight:600">
    <a href="{e(url)}" style="color:#24292f;text-decoration:none">{e(p['company'])} — {e(p['title'])}</a></div>
  {''.join(body)}
  <div style="font-size:12px;color:#57606a">Built only from your resume and the posting. Fill any
    [bracketed blanks] with real details. Saved as {e(p['file'])}.</div>
</div>""")
    return ('<h3 style="margin:16px 0 6px">🎯 Interview prep</h3>' + "".join(cards))


def skill_gap_section(report) -> str:
    """Monthly 'what to learn next' (see skill_gaps.py)."""
    e = html.escape
    rows = []
    for n, g in enumerate(report["gaps"], 1):
        near = (f", {g['near_misses']} near miss{'es' if g['near_misses'] != 1 else ''}"
                if g["near_misses"] else "")
        rows.append(f"""
<div style="margin:0 0 10px">
  <div style="font-weight:600;font-size:14px">{n}. {e(g['skill'])}
    <span style="font-weight:400;color:#57606a;font-size:12px"> · {g['jobs']} jobs{near} · ~{e(str(g['weeks']))} weeks</span></div>
  <div style="font-size:13px;color:#24292f">{e(g['why'])}</div>
  <div style="font-size:13px;margin-top:2px"><b>Next step:</b> {e(g['how_to_close'])}</div>
</div>""")
    return (f"""
<div style="background:#ddf4ff;border:1px solid #54aeff;border-radius:8px;padding:12px 16px;margin:20px 0 12px">
  <div style="font-weight:600;margin-bottom:4px">📚 What to learn next (monthly)</div>
  <div style="font-size:13px;color:#57606a;margin-bottom:10px">The most common gaps across
    {report['jobs_analyzed']} internships you could realistically get. Near misses scored just
    under your cut-off, so closing that gap could put them over.</div>"""
            + "".join(rows) + "</div>")


def followup_section(jobs) -> str:
    """Applied jobs that are due a follow-up (see followup.py)."""
    e = html.escape
    note = ('<div style="font-size:12px;color:#57606a;margin-bottom:2px">{}</div>'
            '<div style="background:#f6f8fa;border-left:3px solid #d0d7de;padding:8px 10px;'
            'font-size:13px;color:#24292f;margin-bottom:8px">{}</div>')
    cards = []
    for j in jobs:
        o = OUTREACH.get(j["url"], {})
        contact = []
        if o.get("emails"):
            contact.append("📧 " + ", ".join(
                f'<a href="mailto:{e(m)}" style="color:#0969da">{e(m)}</a>' for m in o["emails"]))
        links = " · ".join(f'<a href="{e(l["url"])}" style="color:#0969da">{e(l["label"])}</a>'
                           for l in o.get("links", []))
        if links:
            contact.append("🔎 " + links)
        drafts = ""
        if o.get("draft"):
            drafts += note.format("Haven't reached out yet? Draft first note (rewrite in your own words):",
                                  e(o["draft"]).replace("\n", "<br>"))
        drafts += note.format("Already messaged someone with no reply? Short follow-up:",
                              e(followup.follow_up_template(j)).replace("\n", "<br>"))
        last = ('<div style="font-size:12px;color:#9a6700;margin-top:2px">Last reminder for this one. '
                'If there\'s no reply after this, put the energy into new applications.</div>'
                if j["last_step"] else "")
        cards.append(f"""
<div style="border:1px solid #d0d7de;border-radius:8px;padding:12px 16px;margin:0 0 10px">
  <div style="font-size:15px;font-weight:600">
    <a href="{e(j['url'])}" style="color:#24292f;text-decoration:none">{e(j['company'])} — {e(j['title'])}</a></div>
  <div style="font-size:12px;color:#57606a;margin:2px 0 8px">Applied {j['days_since']} days ago</div>
  {''.join(f'<div style="font-size:13px;margin-bottom:6px">{c}</div>' for c in contact)}
  {drafts}{last}
</div>""")
    return ('<h3 style="margin:20px 0 4px">⏰ Time to follow up</h3>'
            '<p style="margin:0 0 10px;font-size:13px;color:#57606a">One short, polite message per job. '
            'Change the status in the tracker when you hear back, and the reminders stop.</p>'
            + "".join(cards))


def manual_section(sites) -> str:
    links = " · ".join(
        f'<a href="{html.escape(s["url"])}" style="color:#0969da;font-weight:600">{html.escape(s["name"])}</a>'
        for s in sites)
    return f"""
<div style="background:#fff8c5;border:1px solid #d4a72c;border-radius:8px;padding:12px 16px;margin:20px 0 12px">
  <div style="font-weight:600;margin-bottom:4px">📋 Weekly manual check</div>
  <div style="font-size:13px;color:#24292f;margin-bottom:8px">
    These companies don't have a public job API, so the agent can't search them.
    Take 10 minutes to check their student and internship pages:</div>
  <div style="font-size:14px">{links}</div>
</div>"""


def build_email(new_jobs, waiting, details, letters, manual_sites=(), followups=(), packs=(), gaps=None):
    today = date.today().strftime("%A, %B %-d" if os.name != "nt" else "%A, %B %#d")
    n = len(new_jobs)
    if n:
        subject = (f"🤖 {n} new job match{'es' if n != 1 else ''} — top score "
                   f"{max(as_int(j['score']) for j in new_jobs)}/10")
    elif followups:
        subject = (f"🤖 Time to follow up on {len(followups)} application"
                   f"{'s' if len(followups) != 1 else ''}")
    elif gaps:
        subject = "🤖 Monthly: what to learn next"
    elif manual_sites:
        subject = "🤖 Weekly reminder: check Google, Microsoft, Amazon, Meta & Apple"
    else:
        subject = "🤖 Job Agent: no new matches today"
    if packs:   # an interview matters more than anything else in the email
        names = ", ".join(dict.fromkeys(p["company"] for _, p in packs))
        subject = f"🎯 Interview prep ready: {names}" + (f" (+ {n} new match{'es' if n != 1 else ''})" if n else "")

    parts = [f"""<div style="font-family:-apple-system,Segoe UI,Arial,sans-serif;max-width:640px;color:#24292f">
<h2 style="margin:0 0 4px">Job Agent digest</h2>
<div style="color:#57606a;font-size:13px;margin-bottom:16px">{today}</div>"""]

    if packs:
        parts.append(prep_section(packs))

    if new_jobs:
        fresh = sum(1 for j in new_jobs
                    if (days_old(details.get(j["url"], {}).get("posted", "")) or 99) <= 2)
        parts.append(f'<h3 style="margin:16px 0 4px">New matches ({n})</h3>')
        if fresh:
            parts.append(f'<p style="margin:0 0 10px;font-size:13px;color:#1a7f37;font-weight:600">'
                         f'⚡ {fresh} posted in the last 2 days — apply to these today, '
                         f'early applicants get read first.</p>')
        parts += [job_card(j, details.get(j["url"], {}), j["url"] in letters) for j in new_jobs]
    else:
        parts.append('<p>No new matches scored above your threshold today.</p>')

    if followups:
        parts.append(followup_section(followups))

    if manual_sites:
        parts.append(manual_section(manual_sites))

    if gaps:
        parts.append(skill_gap_section(gaps))

    if waiting:
        rows = "".join(
            f'<tr><td style="padding:4px 8px 4px 0;font-weight:600">{as_int(j["score"])}/10</td>'
            f'<td style="padding:4px 0"><a href="{html.escape(j["url"])}" style="color:#0969da">'
            f'{html.escape(j["company"])} — {html.escape(j["title"])}</a>'
            f'<span style="font-size:12px;{age_style(details.get(j["url"], {}).get("posted", ""))}"> · '
            f'{age_label(details.get(j["url"], {}).get("posted", ""))}</span></td></tr>'
            for j in waiting)
        parts.append(f'<h3 style="margin:20px 0 6px">Still waiting on you</h3>'
                     f'<table style="font-size:14px;border-collapse:collapse">{rows}</table>')

    parts.append(f'<p style="color:#57606a;font-size:12px;margin-top:24px">'
                 f'Update the status column in {html.escape(CSV_PATH)} as you apply.</p></div>')
    html_body = "\n".join(parts)

    text_lines = [f"Job Agent digest — {today}", ""]
    for url, p in packs:
        text_lines += [f"Interview prep: {p['company']} — {p['title']} (see {p['file']})", ""]
    for j in new_jobs:
        d = details.get(j["url"], {})
        text_lines += [f"{j['score']}/10  {j['company']} — {j['title']} ({j.get('location', '')}, "
                       f"{age_label(d.get('posted', ''))})",
                       f"  {d.get('reason', j.get('notes', ''))}", f"  {j['url']}"]
        o = OUTREACH.get(j["url"], {})
        if o.get("emails"):
            text_lines.append(f"  Contact in posting: {', '.join(o['emails'])}")
        for link in o.get("links", []):
            text_lines.append(f"  {link['label']}: {link['url']}")
        if o.get("draft"):
            text_lines.append("  Draft note (rewrite in your own words):")
            text_lines += [f"    {line}" for line in o["draft"].splitlines()]
        text_lines.append("")
    if followups:
        text_lines.append("Time to follow up:")
        for j in followups:
            text_lines += [f"  {j['company']} — {j['title']} (applied {j['days_since']} days ago)  {j['url']}"]
            for link in OUTREACH.get(j["url"], {}).get("links", []):
                text_lines.append(f"    {link['label']}: {link['url']}")
            text_lines += [f"    {line}" for line in followup.follow_up_template(j).splitlines()]
        text_lines.append("")
    if gaps:
        text_lines.append("What to learn next (monthly):")
        text_lines += [f"  {g['skill']} — {g['jobs']} jobs. Next step: {g['how_to_close']}" for g in gaps["gaps"]]
        text_lines.append("")
    if manual_sites:
        text_lines.append("Weekly manual check (no public API):")
        text_lines += [f"  {s['name']}: {s['url']}" for s in manual_sites]
        text_lines.append("")
    if waiting:
        text_lines.append("Still waiting on you:")
        text_lines += [f"  {j['score']}/10  {j['company']} — {j['title']}  {j['url']}" for j in waiting]
    return subject, html_body, "\n".join(text_lines)


# ── Send ───────────────────────────────────────────────────────────────────────

def send(subject, html_body, text_body, attachments) -> bool:
    user = os.environ.get("GMAIL_ADDRESS", "").strip()
    password = os.environ.get("GMAIL_APP_PASSWORD", "").replace(" ", "").strip()
    if not user or not password:
        print("⚠ Email not sent: add GMAIL_ADDRESS and GMAIL_APP_PASSWORD to .env "
              "(see the setup notes at the top of digest.py).")
        return False

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = f"Job Agent <{user}>"
    msg["To"] = TO_ADDRESS
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    for path in attachments:
        if path.suffix == ".pdf":
            msg.add_attachment(path.read_bytes(), maintype="application", subtype="pdf",
                               filename=f"Resume_{path.name}")
        else:
            msg.add_attachment(path.read_bytes(), maintype="text", subtype="plain",
                               filename=path.name)

    # Use AUTH PLAIN only. If Gmail rejects the password, smtplib otherwise
    # retries with AUTH LOGIN, Gmail hangs up, and the real "bad password"
    # error is hidden behind "Connection unexpectedly closed".
    for attempt in (1, 2):
        try:
            with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as smtp:
                smtp.ehlo()
                smtp.esmtp_features["auth"] = "PLAIN"
                smtp.login(user, password)
                smtp.send_message(msg)
            return True
        except smtplib.SMTPAuthenticationError:
            print(f"⚠ Gmail rejected the login for {user}. Check that GMAIL_ADDRESS is the "
                  "exact account the app password was made in, and that GMAIL_APP_PASSWORD "
                  "is the 16-character app password (not your normal password).")
            return False
        except (smtplib.SMTPException, OSError) as e:
            print(f"  email attempt {attempt} failed: {type(e).__name__}: {e}")
            time.sleep(5)
    print("⚠ Email failed.")
    return False


def main():
    preview = "--preview" in sys.argv
    if not ENABLED and not preview:
        print("Email digest is off (config.json → email_digest.enabled).")
        return

    emailed = set(load_json(EMAILED_PATH, []))
    rows = load_tracker()
    details = {j["url"]: j for j in load_json("scored.json", [])}
    letters = cover_letters_by_url()
    OUTREACH.update(load_json("outreach.json", {}))

    candidates = [r for r in rows if as_int(r.get("score")) >= MIN_SCORE
                  and r.get("status", "").strip() == "not applied"]
    new_jobs = sorted((r for r in candidates if r["url"] not in emailed),
                      key=lambda r: freshness_key(r, details))
    new_urls = {r["url"] for r in new_jobs}
    waiting = sorted((r for r in candidates if r["url"] not in new_urls),
                     key=lambda r: as_int(r["score"]), reverse=True)[:REMINDER_MAX]

    manual_due = manual_check_due()
    manual_sites = MANUAL_SITES if manual_due else []

    fu_state = followup.record_applied(followup.load())
    if not preview:
        followup.save(fu_state)   # remember when each job was first seen as "applied"
    followups = followup.due(fu_state)

    prep_index = load_json(PREP_INDEX, {})
    packs = [(u, p) for u, p in prep_index.items() if not p.get("emailed")]
    gap_report = load_json(GAPS_PATH, {})
    gaps = gap_report if gap_report.get("gaps") and not gap_report.get("emailed") else None

    if not new_jobs and not manual_due and not followups and not packs and not gaps and not SEND_IF_EMPTY and not preview:
        print("No new matches — skipping today's email.")
        return

    subject, html_body, text_body = build_email(new_jobs, waiting, details, letters, manual_sites, followups, packs, gaps)
    resumes = resumes_by_url()
    attachments = [files[r["url"]] for r in new_jobs
                   for files in (letters, resumes) if r["url"] in files]

    if preview:
        Path(PREVIEW_PATH).write_text(
            f"<!-- Subject: {html.escape(subject)} -->\n<title>{html.escape(subject)}</title>\n{html_body}",
            encoding="utf-8")
        print(f"Subject: {subject}")
        print(f"Preview written to {PREVIEW_PATH} ({len(new_jobs)} new, "
              f"{len(waiting)} waiting, {len(followups)} follow-up(s), {len(packs)} prep pack(s), {len(attachments)} attachment(s)). Nothing was sent.")
        return

    if send(subject, html_body, text_body, attachments):
        emailed.update(new_urls)
        with open(EMAILED_PATH, "w") as f:
            json.dump(sorted(emailed), f, indent=2)
        if gaps:
            gap_report["emailed"] = True
            with open(GAPS_PATH, "w", encoding="utf-8") as f:
                json.dump(gap_report, f, indent=2)
            print("📚 Included the monthly skill-gap report.")
        if packs:
            for u, _ in packs:
                prep_index[u]["emailed"] = True
            with open(PREP_INDEX, "w", encoding="utf-8") as f:
                json.dump(prep_index, f, indent=2)
            print(f"🎯 Included {len(packs)} interview prep pack(s).")
        if followups:
            followup.save(followup.mark_reminded(fu_state, followups))
            print(f"⏰ Included {len(followups)} follow-up reminder(s).")
        if manual_due:
            reminders = load_json(REMINDER_PATH, {})
            reminders["manual_checks_last_sent"] = date.today().isoformat()
            with open(REMINDER_PATH, "w") as f:
                json.dump(reminders, f, indent=2)
            print(f"📋 Included the weekly manual-check reminder "
                  f"(next one in {MANUAL_EVERY} days).")
        print(f"📧 Digest sent to {TO_ADDRESS}: {len(new_jobs)} new match(es), "
              f"{len(attachments)} attachment(s) (cover letters + resumes).")


if __name__ == "__main__":
    main()
