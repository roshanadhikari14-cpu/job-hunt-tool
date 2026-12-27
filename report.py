"""Mail report: every email sent from any tab in one list, with reply, bounce and follow-up state.
Read-only; used by the dashboard's Report tab (GET /api/report) and by `python report.py` (prints the totals)."""
import json
import re
import sqlite3

import mailtrack
from datetime import datetime, timedelta
from pathlib import Path

DB = Path(__file__).with_name("applications.db")
FU_AFTER_DAYS = 3


def _q(con, sql, args=()):
    try:
        return [dict(r) for r in con.execute(sql, args)]
    except sqlite3.OperationalError:
        return []


def _fu(sent_at, fu_sent_at, status):
    """Follow-up text for one row: sent date, due date, or why none."""
    if fu_sent_at and not str(fu_sent_at).startswith("failed"):
        return "sent " + fu_sent_at[:10], fu_sent_at[:10]
    if status in ("replied", "bounced", "failed"):
        return "-", ""
    if fu_sent_at:
        return "failed, will retry", ""
    due = (datetime.fromisoformat(sent_at[:19]) + timedelta(days=FU_AFTER_DAYS)).strftime("%Y-%m-%d")
    return ("due " + due) if due > datetime.now().strftime("%Y-%m-%d") else "due now", ""


AUTO = re.compile(r"out of (the )?office|auto(matic)?[- ]?reply|on (annual |sick )?leave|away from (the )?office|"
                  r"limited access to (my )?e-?mail|no longer (with|at|working)|this (mailbox|inbox) is not monitored|"
                  r"will (be back|return)|thank you for (your )?(e-?mail|message|reaching out)[^.]{0,60}(will|shall) (get back|respond)", re.I)
NO = re.compile(r"wrong (reach ?out|person|contact)|(role|position|opening|requirement|job) (has been|is|was|got) (now )?(closed|filled|on hold)|"
                r"closed (this|the) (position|role|opening)|not accepting|no longer (open|available|hiring)|"
                r"not (a )?(fit|match|suitable|moving forward|proceed)|doesn'?t fit|does not fit|regret|unfortunately|"
                r"no (current |open )?(openings?|positions?|vacanc)|not (hiring|looking)|position (has been|is) (filled|closed)|"
                r"decided to (move|go) (ahead|forward) with other|keep your (profile|resume|cv) (on file|in (our|mind))", re.I)
YES = re.compile(r"loop(ing|ed)? in|^\\s*@\\w|adding .{0,40}(team|hr|recruit)|(please|kindly) (share|provide|send|fill)|following details|below details|"
                 r"interview|schedule|call (you|me)|connect (with|over|on)|available (for|to)|share (your|a) (number|availability|slot)|"
                 r"shortlist|next (round|step)|forward(ed)? (your|it|this) (profile|resume|cv)|referr?ed|please apply|"
                 r"apply (through|via|on|here)|let'?s (talk|discuss|speak)|happy to (help|refer|connect)|send (me )?your", re.I)


QUOTE = re.compile(r"\n\s*(On .{5,160}?wrote:|-{3,}\s*Original Message|From: .{3,120}\n|Sent from my )", re.I | re.S)


def _own(text):
    """Only what they wrote: the quoted earlier email and long blank runs are cut."""
    t = QUOTE.split(text or "", 1)[0]
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", t.replace("\r", "")).strip()[:4000]


def reply_kind(text, auto=False):
    """A rough label for a reply, so the page can show the good ones first."""
    t = re.split(r"\n(On .{5,80}wrote:|From: |-----Original)", text or "")[0]
    if auto or AUTO.search(t):
        return "Auto-reply"
    if NO.search(t):
        return "Not a fit"
    if YES.search(t):
        return "Interested"
    return "Other reply"


def _seen(o):
    """Open state for one address: 'opened', 'not opened' or 'not tracked' (sent before tracking began)."""
    if not o:
        return {"open": "not tracked", "opens": 0, "first_open": "", "last_open": "", "open_from": ""}
    return {"open": "opened" if o["opens"] else "not opened", "opens": o["opens"],
            "first_open": o["first"][:16].replace("T", " "), "last_open": o["last"][:16].replace("T", " "),
            "open_from": o["from"]}


def data():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = []
    for r in _q(con, """SELECT email, name, company, role, subject, sent_at, state, reply_at, fu_sent_at, 'Database' src,
                        reply_from, reply_text, auto_reply auto
                        FROM dbc WHERE sent_at IS NOT NULL"""):
        rows.append(r)
    for r in _q(con, """SELECT email, name, company, title role, subject, sent_at, status state, reply_at, fu_sent_at,
                        reply_from, reply_snippet reply_text, 0 auto,
                        CASE WHEN source LIKE 'LinkedIn post%' THEN 'LinkedIn post' ELSE 'Mail tab' END src
                        FROM outreach WHERE sent_at IS NOT NULL"""):
        rows.append(r)
    try:
        mailtrack.pull()                 # fresh opens from the hub; the page still loads when it cannot be reached
    except Exception:
        pass
    opens = mailtrack.by_email()
    out, seen = [], set()
    for r in sorted(rows, key=lambda x: x["sent_at"], reverse=True):
        key = (r["email"] or "").lower()
        dup = key in seen
        seen.add(key)
        st = r["state"] or "sent"
        st = "replied" if r["reply_at"] and st != "bounced" else st
        fu, fu_day = _fu(r["sent_at"], r["fu_sent_at"], st)
        out.append({"day": r["sent_at"][:10], "time": r["sent_at"][11:16], "email": r["email"], "name": r["name"] or "",
                    "company": r["company"] or "", "role": r["role"] or "", "subject": r["subject"] or "",
                    "src": r["src"], "status": st, "reply": (r["reply_at"] or "")[:10], "fu": fu, "fu_day": fu_day,
                    "dup": dup, "reply_at": (r["reply_at"] or "")[:16].replace("T", " "),
                    "reply_from": r["reply_from"] or "", "reply_text": _own(r["reply_text"]),
                    "auto": bool(r["auto"]), **_seen(opens.get(key)),
                    "kind": reply_kind(r["reply_text"], r["auto"]) if st == "replied" else ""})
    get = lambda k: (_q(con, "SELECT v FROM dbc_settings WHERE k=?", (k,)) or [{"v": ""}])[0]["v"] or ""
    today = datetime.now().strftime("%Y-%m-%d")
    week = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
    count = lambda f: sum(1 for x in out if f(x))
    ready = _q(con, "SELECT COUNT(*) n FROM dbc WHERE state='ready'")[0]["n"]
    drafts = _q(con, "SELECT COUNT(*) n FROM post_jobs WHERE state='manual' AND reason LIKE 'In your Gmail Drafts%'")[0]["n"]
    days = {}
    for x in out:
        d = days.setdefault(x["day"], {"day": x["day"], "sent": 0, "bounced": 0, "replied": 0})
        d["sent"] += 1
        d["bounced"] += x["status"] == "bounced"
        d["replied"] += x["status"] == "replied"
    for x in out:
        if x["fu_day"]:
            d = days.setdefault(x["fu_day"], {"day": x["fu_day"], "sent": 0, "bounced": 0, "replied": 0})
            d["fu"] = d.get("fu", 0) + 1
    start, hold = get("start_on"), get("send_hold") == "1"
    if hold:
        plan = "On hold: nothing is sent until you give the go-ahead."
    elif get("enabled") != "1":
        plan = "Paused: " + (get("note") or "turned off")
    elif start > today:
        plan = f"Scheduled: database emails start {start}, 8 AM to 12 noon, up to {get('daily')} that day."
    else:
        plan = f"Sending weekdays 8 AM to 12 noon, up to {get('daily')} a day."
    if get("posts_to_drafts") == "1":
        plan += " LinkedIn-post emails go to your Gmail Drafts for you to send."
    return {
        "plan": plan,
        "kpi": {
            "today": count(lambda x: x["day"] == today), "week": count(lambda x: x["day"] >= week), "total": len(out),
            "replied": count(lambda x: x["status"] == "replied"), "bounced": count(lambda x: x["status"] == "bounced"),
            "fu_sent": count(lambda x: x["fu"].startswith("sent")), "fu_due": count(lambda x: x["fu"] == "due now"),
            "ready": ready, "drafts": drafts, "dups": count(lambda x: x["dup"]),
            "tracked": count(lambda x: x["open"] != "not tracked"), "opened": count(lambda x: x["open"] == "opened"),
            "auto": count(lambda x: x["kind"] == "Auto-reply"), "interested": count(lambda x: x["kind"] == "Interested"),
            "no_fit": count(lambda x: x["kind"] == "Not a fit"),
        },
        "days": sorted(days.values(), key=lambda d: d["day"], reverse=True)[:30],
        "rows": out,
    }


if __name__ == "__main__":
    d = data()
    print(d["plan"])
    print(json.dumps(d["kpi"], indent=1))
