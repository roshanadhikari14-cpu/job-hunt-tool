"""Portal automations, run by n8n:

  act()     every new useful reply gets a short summary, the next step, an interview flag with prep points, and a
            ready answer saved in your Gmail Drafts (same thread). Nothing is ever sent from here: you send it.
  digest()  the day in one card (12:30 PM, after the send window), kept in logs/digest/ and shown on the portal.

    python portal_auto.py act | digest
"""
import email.utils
import imaplib
import json
import sqlite3
import sys
import time
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "applications.db"
DIGEST = ROOT / "logs" / "digest"
ACT_DAYS = 21                         # replies newer than this get an answer drafted
START = ROOT / "logs" / "portal_auto_start.txt"   # replies before this get their answer on the portal only
SAFE_FACTS = ("notice period", "total experience", "city", "relocate", "mobile", "linkedin", "highest qualification")

SYSTEM = """You help a job seeker answer replies from recruiters and hiring managers.
Write in plain, warm, professional Indian business English. Short sentences. No buzzwords.
Use ONLY the facts given in <facts> and in the emails. Never invent numbers, dates, employers or skills.
If they ask for something that is not in <facts> (current or expected CTC, exact availability, documents), write a
placeholder in square brackets, for example [current CTC], so the sender fills it in before sending.
Never mention money figures yourself."""

SCHEMA = {"type": "object", "properties": {
    "summary": {"type": "string", "description": "one line: what they said"},
    "next_step": {"type": "string", "description": "one line: what the sender should do now"},
    "interview": {"type": "boolean", "description": "true if they propose or ask to schedule an interview or call"},
    "asked": {"type": "array", "items": {"type": "string"}, "description": "details they asked for"},
    "prep": {"type": "array", "items": {"type": "string"}, "description": "3-5 short prep points if interview, else empty"},
    "draft": {"type": "string", "description": "the full answer, greeting to sign-off, 50-130 words; empty if no answer is needed"},
}, "required": ["summary", "next_step", "interview", "asked", "prep", "draft"]}


def _db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS reply_actions (email TEXT PRIMARY KEY, reply_at TEXT, kind TEXT,
                   summary TEXT, next_step TEXT, interview INTEGER, asked TEXT, prep TEXT, draft TEXT,
                   drafted_at TEXT, done INTEGER DEFAULT 0, error TEXT)""")
    return con


def _original(con, addr):
    for sql in ("SELECT subject, body, message_id, fu_message_id, name FROM dbc WHERE lower(email)=?",
                "SELECT subject, body, message_id, fu_message_id, name FROM outreach WHERE lower(email)=?"):
        r = con.execute(sql, (addr,)).fetchone()
        if r and r["message_id"]:
            return dict(r)
    return None


def _save_draft(cfg, to, name, subject, text, refs):
    import mailer
    _, sender, pw = mailer._mail_cfg(cfg)
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr(((cfg.get("profile") or {}).get("full_name", ""), sender))
    msg["To"] = email.utils.formataddr((name or "", to))
    msg["Subject"] = subject if subject.lower().startswith("re:") else "Re: " + subject
    msg["In-Reply-To"] = refs[-1]
    msg["References"] = " ".join(refs)
    msg.set_content(text)
    im = imaplib.IMAP4_SSL("imap.gmail.com")
    try:
        im.login(sender, pw)
        ok = im.append('"[Gmail]/Drafts"', r"(\Draft)", imaplib.Time2Internaldate(time.time()), msg.as_bytes())[0]
    finally:
        try:
            im.logout()
        except Exception:
            pass
    if ok != "OK":
        raise RuntimeError("Gmail did not accept the draft")


def act(limit=15):
    import mailer
    import report
    cfg = mailer.load_cfg()
    ans = cfg.get("answers") or {}
    facts = {k: ans[k] for k in SAFE_FACTS if ans.get(k)}
    facts["name"] = (cfg.get("profile") or {}).get("full_name", "")
    if not START.exists():
        START.write_text(datetime.now().strftime("%Y-%m-%d %H:%M"))
    start = START.read_text().strip()
    con = _db()
    have = {r["email"]: r["reply_at"] for r in con.execute("SELECT email, reply_at FROM reply_actions")}
    since = (datetime.now() - timedelta(days=ACT_DAYS)).strftime("%Y-%m-%d")
    todo = [r for r in report.data()["rows"] if r["status"] == "replied" and r["kind"] in ("Interested", "Other reply")
            and r["reply_at"][:10] >= since and have.get(r["email"].lower()) != r["reply_at"]][:limit]
    done = []
    for r in todo:
        addr = r["email"].lower()
        orig = _original(con, addr)
        row = {"email": addr, "reply_at": r["reply_at"], "kind": r["kind"]}
        try:
            prompt = (f"<facts>{json.dumps(facts)}</facts>\n<my_email subject=\"{r['subject']}\">{(orig or {}).get('body') or ''}</my_email>\n"
                      f"<their_reply from=\"{r['name']}, {r['company']}\">{r['reply_text']}</their_reply>")
            out = mailer._claude(prompt, SYSTEM, SCHEMA, "sonnet")
            row.update(summary=out["summary"], next_step=out["next_step"], interview=int(bool(out["interview"])),
                       asked=json.dumps(out["asked"]), prep=json.dumps(out["prep"]), draft=out["draft"].strip(), error=None)
            if row["draft"] and orig and r["reply_at"] >= start:
                refs = [x for x in (orig["message_id"], orig.get("fu_message_id")) if x]
                _save_draft(cfg, addr, r["name"], r["subject"] or "Your reply", row["draft"], refs)
                row["drafted_at"] = datetime.now().isoformat(timespec="seconds")
            done.append(f"{r['name'] or addr}: {out['summary']}")
        except Exception as e:
            row["error"] = str(e)[:300]
        cols = ",".join(row)
        con.execute(f"INSERT OR REPLACE INTO reply_actions ({cols}) VALUES ({','.join('?' * len(row))})", list(row.values()))
        con.commit()
    con.close()
    return {"handled": len(todo), "done": done}


def actions():
    """Open items for the portal: replies with a next step that you have not marked done."""
    con = _db()
    rows = [dict(r) for r in con.execute("SELECT * FROM reply_actions WHERE done=0 ORDER BY interview DESC, reply_at DESC")]
    for r in rows:
        who = con.execute("SELECT name, company FROM dbc WHERE lower(email)=? UNION ALL "
                          "SELECT name, company FROM outreach WHERE lower(email)=?", (r["email"], r["email"])).fetchone()
        r["name"], r["company"] = (who["name"], who["company"]) if who else ("", "")
        r["asked"] = json.loads(r["asked"] or "[]")
        r["prep"] = json.loads(r["prep"] or "[]")
    con.close()
    return rows


def mark_done(addr):
    con = _db()
    con.execute("UPDATE reply_actions SET done=1 WHERE email=?", (addr.lower(),))
    con.commit()
    con.close()


def digest(save=True):
    import report
    d = report.data()
    today = datetime.now().strftime("%Y-%m-%d")
    day_ago = (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")
    rows = d["rows"]
    out = {
        "at": datetime.now().isoformat(timespec="seconds"),
        "sent_today": sum(r["day"] == today for r in rows),
        "opened_today": sum(r["day"] == today and r["open"] == "opened" for r in rows),
        "replies_24h": [{"name": r["name"], "company": r["company"], "kind": r["kind"]} for r in rows
                        if r["status"] == "replied" and r["reply_at"] >= day_ago],
        "bounced_today": sum(r["day"] == today and r["status"] == "bounced" for r in rows),
        "hot_leads": [{"name": r["name"], "company": r["company"], "opens": r["opens"]} for r in rows
                      if r["opens"] >= 2 and r["status"] == "sent"][:15],
        "open_actions": len(actions()),
        "ready": d["kpi"]["ready"], "plan": d["plan"],
    }
    try:
        con = sqlite3.connect(DB)
        out["new_wfh_jobs"] = con.execute("SELECT COUNT(*) FROM jobs WHERE portal='remote' AND substr(first_seen,1,10)=?",
                                          (today,)).fetchone()[0]
        con.close()
    except sqlite3.Error:
        out["new_wfh_jobs"] = 0
    if save:
        DIGEST.mkdir(parents=True, exist_ok=True)
        (DIGEST / f"{today}.json").write_text(json.dumps(out, indent=1), encoding="utf-8")
    return out


def last_digest():
    files = sorted(DIGEST.glob("*.json")) if DIGEST.exists() else []
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else digest(save=False)


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    print(json.dumps({"act": act, "digest": digest}[(sys.argv[1:] or ["digest"])[0]](), indent=1, default=str))
