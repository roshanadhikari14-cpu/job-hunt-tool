"""Personalised outreach emails: import contacts, research them on LinkedIn, draft, send, track replies.

  python mailer.py import <file.csv>     add contacts from a CSV (columns: linkedin, name, company, title, email ...)
  python mailer.py research [--all]      read each contact's LinkedIn profile + recent posts (hidden browser)
  python mailer.py draft [--all]         write a personalised email for each contact (Claude Code, no API key)
  python mailer.py replies               check Gmail for replies and bounces
  python mailer.py status                counts per status

Sending happens only from the dashboard's Mail tab (Send button), through Gmail SMTP with an app password
that you put in config.yaml under mail → app_password. Nothing is ever sent automatically.
"""
import csv
import email
import email.utils
import imaplib
import json
import logging
import random
import re
import smtplib
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
DB = ROOT / "applications.db"
log = logging.getLogger("mail")
send_state = {"running": False, "done": 0, "total": 0, "error": "", "current": ""}
_send_lock = threading.Lock()

SCHEMA = """CREATE TABLE IF NOT EXISTS outreach (
    email TEXT PRIMARY KEY, name TEXT, first_name TEXT, company TEXT, title TEXT, location TEXT,
    linkedin TEXT, email_status TEXT, source TEXT, added_at TEXT,
    research TEXT, researched_at TEXT, angle TEXT, relevance TEXT,
    subject TEXT, body TEXT, drafted_at TEXT, edited INTEGER DEFAULT 0, skip INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new', sent_at TEXT, message_id TEXT, error TEXT,
    reply_at TEXT, reply_from TEXT, reply_snippet TEXT)"""


def load_cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


FOLLOWUP_COLS = {"fu_subject": "TEXT", "fu_body": "TEXT", "fu_drafted_at": "TEXT", "fu_edited": "INTEGER DEFAULT 0",
                 "fu_status": "TEXT DEFAULT ''", "fu_sent_at": "TEXT", "fu_message_id": "TEXT", "fu_error": "TEXT", "fu_angle": "TEXT"}


def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute(SCHEMA)
    have = {r[1] for r in con.execute("PRAGMA table_info(outreach)")}
    for col, kind in FOLLOWUP_COLS.items():
        if col not in have:
            con.execute(f"ALTER TABLE outreach ADD COLUMN {col} {kind}")
    return con


def rows(where="1=1", args=()):
    with db() as con:
        return [dict(r) for r in con.execute(f"SELECT * FROM outreach WHERE {where} ORDER BY company, name", args)]


def update(addr, **fields):
    with db() as con:
        con.execute(f"UPDATE outreach SET {', '.join(k + '=?' for k in fields)} WHERE email=?",
                    (*fields.values(), addr))


# ---------- import ----------
def first_name(name):
    parts = [p for p in re.split(r"\s+", (name or "").strip()) if p and not p.endswith(".")]
    return (parts[0] if parts else (name or "").split()[0] if name else "").title()


# Column names from our own CSV exports (and common variants) -> the names used here.
ALIASES = {"contact name": "name", "full name": "name", "contact email": "email", "email address": "email",
           "contact linkedin profile link": "linkedin", "linkedin profile link": "linkedin",
           "linkedin url": "linkedin", "profile link": "linkedin", "contact title": "title",
           "job title": "title", "company name": "company", "email status": "email_status"}


def _normalise(row):
    out = {}
    for k, v in row.items():
        if k is None:
            continue
        key = k.strip()
        out.setdefault(ALIASES.get(key.lower(), key.lower() if key.lower() in ("name", "email", "linkedin", "company", "title", "location", "email_status") else key), v)
    return out


def import_csv(path):
    added = skipped = 0
    now = datetime.now().isoformat(timespec="seconds")
    with open(path, encoding="utf-8-sig", newline="") as f, db() as con:
        for raw in csv.DictReader(f):
            r = _normalise(raw)
            addr = (r.get("email") or r.get("Work Email") or "").strip().lower()
            name = re.sub(r"\s+", " ", (r.get("name") or "").strip())
            if not name:
                continue
            key = addr or "no-email:" + (r.get("linkedin") or r.get("LinkedIn Profile URL") or name)
            cur = con.execute(
                """INSERT OR IGNORE INTO outreach (email, name, first_name, company, title, location, linkedin,
                   email_status, source, added_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (key, name, first_name(name), (r.get("company") or "").strip(), re.sub(r"\s+", " ", r.get("title") or "").strip(),
                 (r.get("location") or "").strip(), (r.get("linkedin") or r.get("LinkedIn Profile URL") or "").strip(),
                 (r.get("email_status") or "").strip() or ("" if addr else "no email"), Path(path).name, now,
                 "new" if addr else "no email"))
            added += cur.rowcount
            skipped += 1 - cur.rowcount
    sync_contact_emails()
    return added, skipped


def _slug(url):
    m = re.search(r"linkedin\.com/in/([^/?#]+)", url or "", re.I)
    return m.group(1).lower().rstrip("-") if m else ""


def sync_contact_emails():
    """Copy email addresses from outreach contacts onto the matching LinkedIn contacts (same profile URL)."""
    with db() as con:
        found = {_slug(r["linkedin"]): r for r in con.execute(
            "SELECT linkedin, email, email_status FROM outreach WHERE status != 'no email'") if _slug(r["linkedin"])}
        changed = 0
        for key, people in con.execute("SELECT key, people FROM companies").fetchall():
            ppl = json.loads(people or "[]")
            dirty = False
            for person in ppl:
                hit = found.get(_slug(person.get("url")))
                if hit and person.get("email") != hit["email"]:
                    person["email"], person["email_status"] = hit["email"], hit["email_status"] or "found"
                    dirty = True
                    changed += 1
            if dirty:
                con.execute("UPDATE companies SET people=? WHERE key=?", (json.dumps(ppl, ensure_ascii=False), key))
    return changed


# ---------- research (LinkedIn profile + posts, read in the bot's hidden browser) ----------
def _text(page, url, limit):
    page.goto(url, wait_until="domcontentloaded")
    page.wait_for_timeout(random.randint(5000, 8000))
    for _ in range(3):
        page.mouse.wheel(0, 1400)
        page.wait_for_timeout(900)
    txt = page.locator("main").first.inner_text(timeout=8000) if page.locator("main").count() else page.inner_text("body")
    txt = re.sub(r"\n{2,}", "\n", txt)
    return txt[:limit]


def research(redo=False):
    from playwright.sync_api import sync_playwright
    todo = [r for r in rows("linkedin != '' AND status != 'no email'") if redo or not r["researched_at"]]
    log.info("Researching %d contacts on LinkedIn", len(todo))
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(
            str(ROOT / "browser_profile"), channel="chrome", headless=False,
            args=["--window-position=-32000,-32000", "--window-size=1366,900"],
            viewport={"width": 1366, "height": 860}, ignore_default_args=["--enable-automation"])
        page = ctx.new_page()
        for i, r in enumerate(todo, 1):
            base = r["linkedin"].rstrip("/")
            try:
                profile = _text(page, base + "/", 6000)
                if "/login" in page.url or "authwall" in page.url:
                    raise RuntimeError("LinkedIn is not logged in")
                posts = _text(page, base + "/recent-activity/all/", 5000)
                update(r["email"], research=json.dumps({"profile": profile, "posts": posts}, ensure_ascii=False),
                       researched_at=datetime.now().isoformat(timespec="seconds"))
                log.info("[%d/%d] researched %s (%s)", i, len(todo), r["name"], r["company"])
            except Exception as e:
                log.warning("[%d/%d] %s: %s", i, len(todo), r["name"], e)
                if "not logged in" in str(e):
                    break
            time.sleep(random.uniform(6, 14))
        ctx.close()


# ---------- drafting ----------
STYLE = """You write short cold emails for {NAME}, who is looking for their next role. Write exactly like
{FIRST} would type it himself in Gmail: warm, direct, specific, a little informal, Indian professional English.

Who {NAME} is (facts only, never add any):
{FACTS}

How to write it (punchy, outcome-first, built for how recruiters and senior managers actually read):
- 80-130 words in the body. 3 short paragraphs. No bullet points, no bold, no headings. Readable in 20 seconds.
- Purpose: {FIRST} is looking for a job. Never pitch a collaboration, partnership, project or service; never
  sound like a vendor or a networking chat.
- Paragraph 1 (1-2 sentences): the hook. One specific, true detail about THIS person or their company taken
  from the research (a post, a hire they announced, their team's work, an opening), tied straight to the role
  {FIRST} wants there. Name the role (the actual opening if there is one). Never invent a post or fact; if the
  research has nothing usable, open with the role and why their company specifically.
- Paragraph 2: proof, led by numbers. Two outcome statements that answer what THIS reader screens for, each
  starting with the result, not the duty ("Brought in 4-5 crore in 6 months by..." not "I was responsible
  for..."). Pick the two that best match their role or opening:
{PROOF}
  Recruiters scan for title match, years, measurable results, location and availability, so for HR/TA
  contacts end this paragraph with one quick line on years of experience, location and notice period (from the facts).
  Senior managers and leaders care about problems solved and speed to impact: frame one line as what they'd
  take off their plate in the role.
- Paragraph 3: a high-intent, specific call to action with an easy yes. Offer a concrete next step and time:
  HR/recruiter -> "Could we do a 10-minute call this week to see if I fit the [role]?" (never name specific
  days or times; {FIRST}'s availability isn't known) or ask them to forward to the hiring manager; hiring manager/leader -> "Worth a
  15-minute conversation this week about the [role] on your team?"; peer/IC -> "Would you be open to
  referring me for the [role], or telling me who's hiring for it?". Mention the resume is attached.
- Tone: confident and direct, not salesy. Short sentences, active verbs, contractions fine. Sound like a sharp
  person who respects their time, not a template.
- Banned: "I hope this email finds you well", "I came across your profile", "I am writing to", "reach out",
  "delve", "passionate", "synergy", "leverage", "excited to", "thrilled", "would love to", "esteemed",
  "kindly", "results-driven", "dynamic", "go-getter", "game-changer", em dashes, exclamation marks, emojis,
  flattery, buzzwords.
- Subject: catchy but clear, 5-10 words. Must make the role request obvious and carry one hook, ideally a
  number. Formula: [Role] at [Company] + a short proof or hook. Examples: "Program Manager at Azim Premji
  Foundation: 20 university partners built", "Partnerships Manager role, 4-5 Cr in 6 months",
  "Referral ask: Program Manager role at Infosys". Never a subject about their post, a collaboration or a chat.
- Greeting "Hi {first name}," and sign off with just:
  Best,
  {FIRST}
  (the full signature is added automatically - don't add phone, email or links).
- relevance: "high" if this person is close to hiring for roles like the ones in the "Looking for" line
  (or people/TA in a relevant company), "medium" if the company could fit, "low" if unrelated
  (e.g. a finance auditor at a bank abroad). Still write a sensible email for "low".
- angle: one short line for {FIRST} saying what hook you used and why."""

def about_me():
    """(facts, proof points) from about_me.md: the only facts the email writer may use."""
    path = ROOT / "about_me.md"
    if not path.exists():
        raise RuntimeError("Create about_me.md (copy about_me.example.md) with your own facts first.")
    lines = [l for l in path.read_text(encoding="utf-8").splitlines() if not l.lstrip().startswith("#") or l.startswith("## ")]
    text = "\n".join(lines)
    facts, _, proof = text.partition("## Proof points")
    facts = facts.split("## Facts", 1)[-1].strip()
    proof = "\n".join("    " + l.strip() for l in proof.strip().splitlines() if l.strip())
    return facts, proof


def prompt_for(template, cfg):
    """Fill a writing prompt with this user's name and facts."""
    name = (cfg.get("profile") or {}).get("full_name", "") or "the candidate"
    facts, proof = about_me()
    return (template.replace("{NAME}", name).replace("{FIRST}", name.split()[0])
            .replace("{FACTS}", facts).replace("{PROOF}", proof))


DRAFT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["subject", "body", "angle", "relevance"],
    "properties": {"subject": {"type": "string"}, "body": {"type": "string"}, "angle": {"type": "string"},
                   "relevance": {"type": "string", "enum": ["high", "medium", "low"]}},
}


def company_jobs(company):
    from tracker import company_key
    key = company_key(company)
    if not key:
        return []
    with db() as con:
        out = []
        for r in con.execute("SELECT title, company, url, first_seen FROM jobs ORDER BY first_seen DESC"):
            if company_key(r["company"]) == key:
                out.append(f"{r['title']} ({r['url']}, found {r['first_seen'][:10]})")
        return out[:6]


def _gemini_json(prompt, system, schema):
    """Free Gemini, answer as JSON matching the schema. A busy or used-up model is skipped for the next one."""
    import urllib.error
    import urllib.request
    from resume_tailor import GEMINI_MODELS, _gemini_key
    body = json.dumps({"systemInstruction": {"parts": [{"text": system}]},
                       "contents": [{"role": "user", "parts": [{"text": prompt + "\n\nReturn one JSON object matching this JSON schema, and nothing else:\n" + json.dumps(schema)}]}],
                       "generationConfig": {"responseMimeType": "application/json", "maxOutputTokens": 20000}}).encode()
    need = schema.get("required") or []
    last = ""
    for m in GEMINI_MODELS:
        req = urllib.request.Request(f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent",
                                     data=body, headers={"x-goog-api-key": _gemini_key(), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=90) as r:
                parts = json.load(r)["candidates"][0]["content"]["parts"]
            out = json.loads("".join(p.get("text", "") for p in parts if not p.get("thought")))
            if isinstance(out, dict) and all(k in out for k in need):
                return out
            last = f"{m}: answer missing fields"
        except urllib.error.HTTPError as e:
            last = f"{m}: HTTP {e.code}"
        except (OSError, KeyError, IndexError, ValueError) as e:
            last = f"{m}: {type(e).__name__}"
    raise RuntimeError(f"No free Gemini model answered ({last}). It will be tried again on the next run.")


def _claude(prompt, system, schema, model):
    """Every AI job here (drafts, follow-ups, contacts, posts) goes through this.
    Free Gemini by default so no Claude tokens are used; set mail -> engine: "claude" in config.yaml to go back."""
    from resume_tailor import _gemini_key
    if ((load_cfg().get("mail") or {}).get("engine", "gemini")) != "claude":
        if not _gemini_key():
            raise RuntimeError("GEMINI_API_KEY is missing (Lighthouse/.env), and Claude is switched off to save tokens.")
        return _gemini_json(prompt, system, schema)
    from resume_tailor import _claude_exe
    cmd = [_claude_exe(), "-p", "--system-prompt", system, "--tools", "", "--output-format", "json",
           "--json-schema", json.dumps(schema), "--model", model, "--no-session-persistence",
           "--strict-mcp-config", "--setting-sources", ""]
    out = subprocess.run(cmd, input=prompt, capture_output=True, text=True, encoding="utf-8", timeout=300,
                         cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = json.loads(out.stdout)
    if data.get("is_error") or not data.get("structured_output"):
        raise RuntimeError(str(data.get("result") or data.get("subtype"))[:300])
    return data["structured_output"]


def draft_one(r, cfg=None, note=""):
    cfg = cfg or load_cfg()
    res = json.loads(r["research"] or "{}")
    jobs = company_jobs(r["company"])
    prompt = (f"Contact: {r['name']} (first name: {r['first_name']})\nTitle: {r['title']}\nCompany: {r['company']}\n"
              f"Location: {r['location']}\nLinkedIn: {r['linkedin']}\n\n"
              f"Open roles we found at their company:\n{chr(10).join(jobs) if jobs else 'none found'}\n\n"
              f"Their LinkedIn profile (page text):\n<profile>\n{res.get('profile', 'not available')}\n</profile>\n\n"
              f"Their recent LinkedIn activity (page text):\n<posts>\n{res.get('posts', 'not available')}\n</posts>\n"
              + (f"\nThe candidate's instructions for this email: {note}\n" if note else "")
              + "\nWrite the email.")
    model = (cfg.get("mail") or {}).get("model") or (cfg.get("resume_tailoring") or {}).get("model", "claude-opus-5-5")
    out = _claude(prompt, prompt_for(STYLE, cfg), DRAFT_SCHEMA, model)
    body = out["body"].replace("—", ", ").replace("–", "-").strip()
    update(r["email"], subject=out["subject"].strip(), body=body, angle=out["angle"], relevance=out["relevance"],
           drafted_at=datetime.now().isoformat(timespec="seconds"), edited=0,
           status="draft" if r["status"] in ("new", "draft", "failed") else r["status"])
    return out


def draft(redo=False, workers=4, researched_only=False):
    cfg = load_cfg()
    todo = [r for r in rows("status IN ('new','draft')") if (redo and not r["edited"] or not r["drafted_at"])
            and (r["researched_at"] or not researched_only)]
    log.info("Drafting %d emails", len(todo))

    def job(r):
        try:
            draft_one(r, cfg)
            log.info("drafted %s (%s)", r["name"], r["company"])
        except Exception as e:
            log.warning("draft %s: %s", r["name"], e)
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(job, todo))


# ---------- sending (Gmail SMTP, only when you click Send) ----------
def signature(cfg):
    p = cfg.get("profile") or {}
    m = cfg.get("mail") or {}
    return m.get("signature") or (f"{p.get('full_name', '')}\n"
                                  f"+91 {p.get('phone', '')} | {p.get('linkedin_url', '')}")


def full_body(r, cfg):
    """Body with the signature. A closing line that is just your first (or full) name becomes the full signature,
    so the name isn't written twice (the dashboard preview does the same)."""
    body = r["body"].rstrip()
    lines = body.split("\n")
    full = ((cfg.get("profile") or {}).get("full_name") or "").strip().lower()
    if lines and full and lines[-1].strip().lower() in (full.split()[0], full):
        return "\n".join(lines[:-1]) + "\n" + signature(cfg)
    return body + "\n\n" + signature(cfg)


def _mail_cfg(cfg):
    m = cfg.get("mail") or {}
    sender = m.get("from") or (cfg.get("profile") or {}).get("email")
    pw = (m.get("app_password") or "").replace(" ", "")
    if not pw:
        raise RuntimeError("Add your Gmail app password in config.yaml under mail → app_password first "
                           "(Google Account → Security → App passwords).")
    return m, sender, pw


def tailor_key(r):
    """One tailored resume per company + role (several contacts from one post share it)."""
    import hashlib
    return hashlib.sha1(f"{(r['company'] or '').lower()}|{(r['subject'] or '').lower()}".encode()).hexdigest()[:16]


def tailored_resume(r):
    """The resume tailored for this email's role, if one was made (resumes/mail_<key>.pdf)."""
    import resume_tailor
    pdf = resume_tailor.paths("mail", tailor_key(r))["pdf"]
    return pdf if pdf.exists() else None


def send(addresses):
    """Send the given drafts one by one, with a pause between each. Runs in a background thread."""
    cfg = load_cfg()
    m, sender, pw = _mail_cfg(cfg)
    gap = m.get("gap_seconds") or [40, 90]
    resume = ROOT / (cfg.get("profile") or {}).get("resume_path", "resume/resume.pdf")
    todo = [r for r in rows("status IN ('draft','failed') AND skip=0") if r["email"] in set(addresses) and r["body"]]
    with _send_lock:
        if send_state["running"]:
            raise RuntimeError("Already sending.")
        send_state.update(running=True, done=0, total=len(todo), error="", current="")

    def run():
        try:
            for i, r in enumerate(todo):
                send_state["current"] = r["name"]
                msg = EmailMessage()
                msg["From"] = email.utils.formataddr(((cfg.get("profile") or {}).get("full_name", ""), sender))
                msg["To"] = email.utils.formataddr((r["name"], r["email"]))
                msg["Subject"] = r["subject"]
                msg["Message-ID"] = email.utils.make_msgid(domain=sender.split("@")[1])
                msg.set_content(full_body(r, cfg))
                own = tailored_resume(r)
                if m.get("attach_resume", True) and (own or resume).exists():
                    msg.add_attachment((own or resume).read_bytes(), maintype="application", subtype="pdf",
                                       filename=f"{(cfg.get('profile') or {}).get('full_name', 'Resume').replace(' ', '_')}_Resume.pdf")
                try:
                    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
                        s.login(sender, pw)
                        s.send_message(msg)
                    update(r["email"], status="sent", sent_at=datetime.now().isoformat(timespec="seconds"),
                           message_id=msg["Message-ID"], error="")
                except smtplib.SMTPAuthenticationError:
                    send_state["error"] = "Gmail rejected the app password. Check mail → app_password in config.yaml."
                    break
                except Exception as e:
                    update(r["email"], status="failed", error=str(e)[:300])
                send_state["done"] = i + 1
                if i + 1 < len(todo):
                    time.sleep(random.uniform(*gap))
        finally:
            send_state.update(running=False, current="")
    threading.Thread(target=run, daemon=True).start()
    return dict(send_state)


# ---------- replies ----------
def _plain(msg):
    if msg.is_multipart():
        for part in msg.walk():
            if part.get_content_type() == "text/plain" and not part.get_filename():
                return part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        return ""
    return msg.get_payload(decode=True).decode(msg.get_content_charset() or "utf-8", "replace")


def check_replies():
    cfg = load_cfg()
    m, sender, pw = _mail_cfg(cfg)
    sent = rows("status IN ('sent','replied','bounced')")
    if not sent:
        return 0
    found = 0
    since = min(r["sent_at"] for r in sent)[:10]
    since_imap = datetime.fromisoformat(since).strftime("%d-%b-%Y")
    by_addr = {r["email"]: r for r in sent}
    by_msgid = {r["message_id"]: r for r in sent if r["message_id"]}
    by_msgid.update({r["fu_message_id"]: r for r in sent if r.get("fu_message_id")})
    im = imaplib.IMAP4_SSL("imap.gmail.com")
    try:
        im.login(sender, pw)
        im.select('"[Gmail]/All Mail"', readonly=True)
        _, data = im.search(None, f'(SINCE {since_imap})')
        for num in data[0].split()[-2000:]:
            _, msgdata = im.fetch(num, "(BODY.PEEK[HEADER.FIELDS (FROM IN-REPLY-TO REFERENCES DATE SUBJECT)])")
            head = email.message_from_bytes(msgdata[0][1])
            frm = email.utils.parseaddr(head.get("From", ""))[1].lower()
            refs = (head.get("In-Reply-To", "") + " " + head.get("References", "")).split()
            r = next((by_msgid[x] for x in refs if x in by_msgid), None) or by_addr.get(frm)
            bounce = "mailer-daemon" in frm or "postmaster" in frm
            if frm == sender.lower():           # your own email or follow-up in the thread, not a reply
                continue
            if not r and not bounce:
                continue
            _, full = im.fetch(num, "(BODY.PEEK[])")
            msg = email.message_from_bytes(full[0][1])
            text = _plain(msg)
            if bounce:
                r = next((x for a, x in by_addr.items() if a in text.lower()), None) or r
                if r and r["status"] == "sent":
                    update(r["email"], status="bounced", reply_snippet=text.strip()[:300])
                    found += 1
                continue
            when = email.utils.parsedate_to_datetime(head.get("Date")).replace(tzinfo=None).isoformat(timespec="seconds")
            if r["status"] != "replied" and when >= (r["sent_at"] or ""):
                snippet = re.split(r"\n\s*On .{5,120}wrote:", text)[0].strip()
                update(r["email"], status="replied", reply_at=when, reply_from=frm, reply_snippet=snippet[:1200])
                found += 1
    finally:
        try:
            im.logout()
        except Exception:
            pass
    return found


# ---------- follow-ups (for sent emails with no reply) ----------
FOLLOWUP_STYLE = """You write a short follow-up email for {NAME}, who is looking for their next role. It is sent as a
reply in the same Gmail thread as their first email, which got no answer. Write it exactly like {FIRST} would type it.

Rules:
- 45-80 words. 2 short paragraphs. No bullets, no bold. Readable in 10 seconds.
- Do NOT repeat the first email. Do not say "just following up", "circling back", "bumping this", "gentle
  reminder", "I know you're busy", or apologise for writing again.
- Open with one line that moves things forward: the role again in plain words, plus ONE new proof point that the
  first email did not use, chosen for what this reader screens for. Facts you may use (never add others):
{FACTS}
{PROOF}
- If there is a specific opening at their company, name it. If the person is unlikely to be the hiring
  contact, ask who is.
- End with one high-intent, low-effort ask: a 10-minute call this week, a yes/no on fit, or the name of the
  right person. Never name specific days or times.
- Confident, warm, direct. No flattery, no buzzwords, no em dashes, no exclamation marks, no emojis.
- Start "Hi {first name}," and sign off with just:
  Best,
  {FIRST}
- angle: one short line for {FIRST} on what new point you used."""

FOLLOWUP_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["body", "angle"],
    "properties": {"body": {"type": "string"}, "angle": {"type": "string"}},
}


def followup_due(r, days=3):
    return (r["status"] == "sent" and not r["skip"] and r["sent_at"] and r.get("fu_status") != "sent"
            and datetime.fromisoformat(r["sent_at"]) <= datetime.now() - timedelta(days=days))


def draft_followup(r, cfg=None, note=""):
    cfg = cfg or load_cfg()
    jobs = company_jobs(r["company"])
    prompt = (f"Contact: {r['name']} (first name: {r['first_name']}), {r['title']} at {r['company']}\n"
              f"First email was sent on {r['sent_at'][:10]} and got no reply.\n\n"
              f"First email subject: {r['subject']}\nFirst email:\n<first>\n{r['body']}\n</first>\n\n"
              f"Open roles found at their company:\n{chr(10).join(jobs) if jobs else 'none found'}\n"
              + (f"\nThe candidate's instructions for this follow-up: {note}\n" if note else "")
              + "\nWrite the follow-up.")
    model = (cfg.get("mail") or {}).get("model") or (cfg.get("resume_tailoring") or {}).get("model", "claude-opus-5-5")
    out = _claude(prompt, prompt_for(FOLLOWUP_STYLE, cfg), FOLLOWUP_SCHEMA, model)
    body = out["body"].replace("\u2014", ", ").replace("\u2013", "-").strip()
    subject = r["subject"] if (r["subject"] or "").lower().startswith("re:") else f"Re: {r['subject']}"
    update(r["email"], fu_subject=subject, fu_body=body, fu_drafted_at=datetime.now().isoformat(timespec="seconds"),
           fu_edited=0, fu_status="draft", fu_angle=out["angle"], fu_error="")
    return out


def draft_followups(days=3, redo=False, workers=4):
    cfg = load_cfg()
    todo = [r for r in rows("status='sent'") if followup_due(r, days)
            and (redo and not r["fu_edited"] or not r["fu_drafted_at"])]
    log.info("Drafting %d follow-ups", len(todo))

    def job(r):
        try:
            draft_followup(r, cfg)
            log.info("follow-up drafted for %s (%s)", r["name"], r["company"])
        except Exception as e:
            log.warning("follow-up %s: %s", r["name"], e)
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(job, todo))
    return len(todo)


def send_followups(addresses):
    """Send follow-ups as replies in the original thread. Background thread, paced like send()."""
    cfg = load_cfg()
    m, sender, pw = _mail_cfg(cfg)
    gap = m.get("gap_seconds") or [40, 90]
    name = (cfg.get("profile") or {}).get("full_name", "")
    todo = [r for r in rows("status='sent' AND skip=0") if r["email"] in set(addresses)
            and r["fu_body"] and r["fu_status"] in ("draft", "failed")]
    with _send_lock:
        if send_state["running"]:
            raise RuntimeError("Already sending.")
        send_state.update(running=True, done=0, total=len(todo), error="", current="")

    def run():
        try:
            for i, r in enumerate(todo):
                send_state["current"] = r["name"] + " (follow-up)"
                msg = EmailMessage()
                msg["From"] = email.utils.formataddr((name, sender))
                msg["To"] = email.utils.formataddr((r["name"], r["email"]))
                msg["Subject"] = r["fu_subject"]
                msg["Message-ID"] = email.utils.make_msgid(domain=sender.split("@")[1])
                if r["message_id"]:
                    msg["In-Reply-To"] = r["message_id"]
                    msg["References"] = r["message_id"]
                when = datetime.fromisoformat(r["sent_at"]).strftime("%a, %d %b %Y at %H:%M")
                quoted = "\n".join("> " + line for line in full_body(r, cfg).split("\n"))
                msg.set_content(full_body({"body": r["fu_body"]}, cfg) + f"\n\nOn {when}, {name} <{sender}> wrote:\n{quoted}\n")
                try:
                    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
                        s.login(sender, pw)
                        s.send_message(msg)
                    update(r["email"], fu_status="sent", fu_sent_at=datetime.now().isoformat(timespec="seconds"),
                           fu_message_id=msg["Message-ID"])
                except smtplib.SMTPAuthenticationError:
                    send_state["error"] = "Gmail rejected the app password. Check mail → app_password in config.yaml."
                    break
                except Exception as e:
                    update(r["email"], fu_status="failed", fu_error=str(e)[:300])
                send_state["done"] = i + 1
                if i + 1 < len(todo):
                    time.sleep(random.uniform(*gap))
        finally:
            send_state.update(running=False, current="")
    threading.Thread(target=run, daemon=True).start()
    return dict(send_state)


def status():
    with db() as con:
        return dict(con.execute("SELECT status, COUNT(*) FROM outreach GROUP BY status").fetchall())


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout),
                                  logging.FileHandler(ROOT / "logs" / "mail.log", encoding="utf-8")])
    a = sys.argv[1:]
    if a[:1] == ["import"] and len(a) > 1:
        print("added %d, already there %d" % import_csv(a[1]))
    elif a[:1] == ["research"]:
        research(redo="--all" in a)
    elif a[:1] == ["draft"]:
        draft(redo="--all" in a, researched_only="--ready" in a)
    elif a[:1] == ["followups"]:
        print("follow-ups drafted:", draft_followups(days=int(a[1]) if len(a) > 1 else 3, redo="--all" in a))
    elif a[:1] == ["replies"]:
        print("new replies/bounces:", check_replies())
    elif a[:1] == ["status"]:
        print(status())
    else:
        print(__doc__)
