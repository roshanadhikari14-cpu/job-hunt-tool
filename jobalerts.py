"""Job-alert inbox parser (n8n, twice a day): job-alert emails from LinkedIn, Naukri, Indeed, iimjobs, Instahyre,
foundit, Hirist, Cutshort, Wellfound and Glassdoor are read from Gmail (read-only), every job in them is pulled out
and scored by Gemini against your profile, and good ones go on the portal (jobs table, portal "alerts").

    python jobalerts.py           read the last 3 days of alerts
"""
import email
import hashlib
import imaplib
import json
import re
import sqlite3
import sys
from datetime import datetime, timedelta
from email.header import decode_header, make_header
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "applications.db"
SENDERS = ["jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com", "naukri.com", "indeed.com", "iimjobs.com",
           "instahyre.com", "foundit.in", "hirist", "cutshort.io", "wellfound.com", "glassdoor", "updazz", "apna.co"]
KEEP_FIT = 6

SYSTEM = """You read job-alert emails and score each job for one candidate.
Candidate: 7+ years in program management, university and B2B partnerships, operations and team leadership in
edtech (Masai School, Uprio, Teach For India); also data/business analytics and AI-assisted automation. Based in
Bengaluru, open to remote. Minimum pay 15 LPA, mid-level or senior roles only.
List every distinct job in the email. Score fit 0-10: 8+ strong match, 6-7 reasonable, below 6 poor (junior, sales
quota roles, engineering/developer roles, unrelated fields, pay clearly under 15 LPA). Use only what the email says."""
SCHEMA = {"type": "object", "properties": {"jobs": {"type": "array", "items": {"type": "object", "properties": {
    "title": {"type": "string"}, "company": {"type": "string"}, "location": {"type": "string"},
    "url": {"type": "string"}, "fit": {"type": "integer"}, "why": {"type": "string"}},
    "required": ["title", "company", "location", "url", "fit", "why"]}}}, "required": ["jobs"]}


def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS alert_jobs (key TEXT PRIMARY KEY, found_at TEXT, source TEXT, title TEXT,
                   company TEXT, location TEXT, url TEXT, fit INTEGER, why TEXT)""")
    con.execute("CREATE TABLE IF NOT EXISTS alert_mails (id TEXT PRIMARY KEY, read_at TEXT, jobs INTEGER)")
    return con


def _text(msg):
    plain, html = "", ""
    for part in msg.walk():
        ct = part.get_content_type()
        if ct not in ("text/plain", "text/html") or part.get_filename():
            continue
        try:
            t = part.get_payload(decode=True).decode(part.get_content_charset() or "utf-8", "replace")
        except Exception:
            continue
        if ct == "text/plain":
            plain += t
        else:
            html += t
    if html and len(plain) < 400:                      # keep the links: "title <url>"
        h = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
        h = re.sub(r'(?is)<a [^>]*href="([^"]+)"[^>]*>(.*?)</a>', lambda m: f" {m.group(2)} <{m.group(1)}> ", h)
        plain = re.sub(r"<[^>]+>", " ", h)
    plain = re.sub(r"[ \t\r\f\v]+", " ", plain)
    return re.sub(r"\n\s*\n+", "\n", plain)[:14000]


def run(days=3):
    import mailer
    cfg = mailer.load_cfg()
    _, user, pw = mailer._mail_cfg(cfg)
    con = db()
    done = {r["id"] for r in con.execute("SELECT id FROM alert_mails")}
    since = (datetime.now() - timedelta(days=days)).strftime("%d-%b-%Y")
    im = imaplib.IMAP4_SSL("imap.gmail.com")
    im.login(user, pw)
    im.select('"[Gmail]/All Mail"', readonly=True)
    found, kept, mails = 0, 0, 0
    try:
        for s in SENDERS:
            _, data = im.search(None, f'(SINCE {since} FROM "{s}")')
            for num in data[0].split()[-25:]:
                _, md = im.fetch(num, "(BODY.PEEK[])")
                msg = email.message_from_bytes(md[0][1])
                mid = msg.get("Message-ID") or hashlib.md5(md[0][1][:2000]).hexdigest()
                if mid in done:
                    continue
                subject = str(make_header(decode_header(msg.get("Subject", ""))))
                source = s.split("@")[-1].split(".")[0].replace("jobalerts-noreply", "linkedin")
                try:
                    out = mailer._claude(f"<subject>{subject}</subject>\n<email>{_text(msg)}</email>", SYSTEM, SCHEMA, "sonnet")
                except Exception as e:
                    print("could not read", subject[:60], e)
                    continue
                mails += 1
                n = 0
                for j in out.get("jobs") or []:
                    if not j.get("title"):
                        continue
                    key = hashlib.md5(f"{j['title'].lower()}|{j['company'].lower()}".encode()).hexdigest()[:16]
                    found += 1
                    if con.execute("SELECT 1 FROM alert_jobs WHERE key=?", (key,)).fetchone():
                        continue
                    con.execute("INSERT INTO alert_jobs VALUES (?,?,?,?,?,?,?,?,?)",
                                (key, datetime.now().isoformat(timespec="seconds"), source, j["title"], j["company"],
                                 j["location"], j["url"], int(j["fit"]), j["why"]))
                    n += 1
                    if int(j["fit"]) >= KEEP_FIT:
                        kept += 1
                        now = datetime.now().isoformat(timespec="seconds")
                        con.execute("INSERT OR IGNORE INTO jobs (portal, job_id, title, company, location, url, first_seen, last_seen) "
                                    "VALUES ('alerts',?,?,?,?,?,?,?)", (key, j["title"], j["company"], j["location"], j["url"], now, now))
                con.execute("INSERT OR REPLACE INTO alert_mails VALUES (?,?,?)", (mid, datetime.now().isoformat(timespec="seconds"), n))
                con.commit()
    finally:
        try:
            im.logout()
        except Exception:
            pass
    con.close()
    return {"alert_mails_read": mails, "jobs_seen": found, "good_jobs_added": kept}


def listing(limit=60):
    con = db()
    rows = [dict(r) for r in con.execute("SELECT * FROM alert_jobs ORDER BY found_at DESC, fit DESC LIMIT ?", (limit,))]
    con.close()
    return rows


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    print(json.dumps(run(int(sys.argv[1]) if len(sys.argv) > 1 else 3), indent=1))
