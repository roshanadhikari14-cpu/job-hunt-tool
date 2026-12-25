"""Mail report: every email sent from any tab in one list, with reply, bounce and follow-up state.
Read-only; used by the dashboard's Report tab (GET /api/report) and by `python report.py` (prints the totals)."""
import json
import sqlite3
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


def data():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    rows = []
    for r in _q(con, """SELECT email, name, company, role, subject, sent_at, state, reply_at, fu_sent_at, 'Database' src
                        FROM dbc WHERE sent_at IS NOT NULL"""):
        rows.append(r)
    for r in _q(con, """SELECT email, name, company, title role, subject, sent_at, status state, reply_at, fu_sent_at,
                        CASE WHEN source LIKE 'LinkedIn post%' THEN 'LinkedIn post' ELSE 'Mail tab' END src
                        FROM outreach WHERE sent_at IS NOT NULL"""):
        rows.append(r)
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
                    "dup": dup})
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
        },
        "days": sorted(days.values(), key=lambda d: d["day"], reverse=True)[:30],
        "rows": out,
    }


if __name__ == "__main__":
    d = data()
    print(d["plan"])
    print(json.dumps(d["kpi"], indent=1))
