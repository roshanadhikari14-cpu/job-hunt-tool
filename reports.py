"""Reports emailed to you as PDF documents (n8n):
  daily()   every day 12:45 PM: the day's sending, opens, replies, actions, fresh posts, job alerts, watchlist, health
  weekly()  Sunday 7 PM: the week's numbers split by role, source and subject, and Gemini's advice for next week
Each is kept in logs/reports/ and listed on the portal (Automation tab).

    python reports.py daily | weekly [--no-mail]
"""
import email.utils
import html
import json
import re
import smtplib
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from email.message import EmailMessage
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "applications.db"
OUT = ROOT / "logs" / "reports"
E = lambda v: html.escape(str(v if v is not None else ""))

CSS = """body{font-family:Segoe UI,Arial,sans-serif;color:#1f2937;margin:0;font-size:12.5px;line-height:1.5}
.top{background:#111a3a;color:#fff;padding:22px 28px}.top h1{margin:0;font-size:24px}.top p{margin:4px 0 0;color:#c7cdee}
.wrap{padding:18px 28px}h2{font-size:16px;margin:22px 0 8px;color:#111827;border-bottom:1px solid #e5e7eb;padding-bottom:4px}
.kpis{display:grid;grid-template-columns:repeat(6,1fr);gap:8px}.k{border:1px solid #e5e7eb;border-radius:8px;padding:8px 10px}
.k b{display:block;font-size:20px}.k span{color:#6b7280;font-size:11px}table{border-collapse:collapse;width:100%;margin-top:4px}
td,th{border-bottom:1px solid #eef0f3;padding:5px 6px;text-align:left;vertical-align:top}th{color:#6b7280;font-weight:600;font-size:11px}
.tag{display:inline-block;padding:1px 7px;border-radius:5px;font-size:11px;background:#f3f4f6}.g{background:#dcfce7;color:#166534}
.r{background:#fee2e2;color:#991b1b}.b{background:#dbeafe;color:#1e40af}.muted{color:#6b7280}.note{background:#eef2ff;border-radius:8px;padding:10px 12px}
.bar{height:9px;background:#c7d2fe;border-radius:4px}ul{margin:4px 0;padding-left:18px}"""


def _cfg():
    import mailer
    return mailer.load_cfg()


def _to(cfg):
    return (cfg.get("reports") or {}).get("to") or (cfg.get("profile") or {}).get("email")


def _db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("CREATE TABLE IF NOT EXISTS report_log (at TEXT, kind TEXT, file TEXT, status TEXT)")
    return con


def _pdf(html_doc, name):
    from playwright.sync_api import sync_playwright
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / name
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page()
        pg.set_content(html_doc, wait_until="load")
        pg.pdf(path=str(f), format="A4", print_background=True, margin={"top": "0", "bottom": "12mm", "left": "0", "right": "0"})
        b.close()
    return f


def _mail(cfg, subject, text, pdf):
    import mailer
    _, sender, pw = mailer._mail_cfg(cfg)
    msg = EmailMessage()
    msg["From"] = email.utils.formataddr(("Job tool reports", sender))
    msg["To"] = _to(cfg)
    msg["Subject"] = subject
    msg["Message-ID"] = email.utils.make_msgid(domain=sender.split("@")[1])
    msg.set_content(text)
    msg.add_attachment(pdf.read_bytes(), maintype="application", subtype="pdf", filename=pdf.name)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(sender, pw)
        s.send_message(msg)


def _log(kind, f, status):
    """Never fails a report that already went out: retries while another task is writing to the database."""
    import time
    for i in range(6):
        try:
            con = _db()
            con.execute("INSERT INTO report_log VALUES (?,?,?,?)", (datetime.now().isoformat(timespec="seconds"), kind, f.name, status))
            con.commit()
            con.close()
            return
        except sqlite3.OperationalError:
            time.sleep(20)


def _kpis(items):
    return '<div class="kpis">' + "".join(f'<div class="k"><b>{E(n)}</b><span>{E(l)}</span></div>' for n, l in items) + "</div>"


def daily(mail=True):
    import autopilot
    import jobalerts
    import portal_auto
    import report
    import watchlist
    cfg = _cfg()
    g = portal_auto.digest()
    rows = report.data()["rows"]
    acts = portal_auto.actions()
    today = datetime.now().strftime("%Y-%m-%d")
    con = _db()
    fresh = con.execute("SELECT COUNT(*) n, SUM(state='ready') r FROM post_jobs WHERE substr(found_at,1,10)=?", (today,)).fetchone()
    con.close()
    alerts = [a for a in jobalerts.listing(80) if a["found_at"][:10] == today and a["fit"] >= 6]
    leads = [l for l in watchlist.listing(80)["leads"] if l["found_at"][:10] >= (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")]
    try:
        h = autopilot.health()
    except Exception:
        h = {"checks": []}
    bad = [c for c in h["checks"] if not c["ok"]]
    replies = [r for r in rows if r["status"] == "replied" and r["reply_at"] >= (datetime.now() - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M")]
    body = f'<div class="top"><h1>Daily job-search report</h1><p>{datetime.now():%A %d %B %Y} · {E(g["plan"])}</p></div><div class="wrap">'
    body += _kpis([(g["sent_today"], "Emails sent today"), (g["opened_today"], "Opened"), (len(replies), "Replies (24 h)"),
                   (g["bounced_today"], "Bounced"), (len(g["hot_leads"]), "Hot leads"), (g["ready"], "Ready for next send")])
    body += "<h2>Action needed</h2>"
    body += ("<table><tr><th>Who</th><th>What they said</th><th>Next step</th></tr>" + "".join(
        f'<tr><td>{"<span class=\'tag g\'>Interview</span> " if a["interview"] else ""}<b>{E(a["name"] or a["email"])}</b><br><span class="muted">{E(a["company"])}</span></td>'
        f'<td>{E(a["summary"])}</td><td>{E(a["next_step"])}{" <span class=\'tag b\'>answer in Gmail Drafts</span>" if a["drafted_at"] else ""}</td></tr>'
        for a in acts[:15]) + "</table>") if acts else '<p class="muted">Nothing waiting.</p>'
    body += "<h2>Replies in the last 24 hours</h2>"
    body += ("<table>" + "".join(f'<tr><td><b>{E(r["name"])}</b> · {E(r["company"])}</td><td><span class="tag {"g" if r["kind"] == "Interested" else "r" if r["kind"] == "Not a fit" else ""}">{E(r["kind"])}</span></td>'
                                f'<td class="muted">{E(r["reply_text"][:220])}</td></tr>' for r in replies) + "</table>") if replies else '<p class="muted">No new replies.</p>'
    body += f'<h2>Fresh LinkedIn posts</h2><p>{fresh["n"] or 0} new hiring posts found today; {fresh["r"] or 0} emails ready for the next send window.</p>'
    body += "<h2>Job alerts (fit 6+)</h2>"
    body += ("<table><tr><th>Fit</th><th>Role</th><th>Company</th><th>Source</th></tr>" + "".join(
        f'<tr><td><b>{a["fit"]}</b></td><td><a href="{E(a["url"])}">{E(a["title"])}</a><br><span class="muted">{E(a["why"])}</span></td><td>{E(a["company"])}<br><span class="muted">{E(a["location"])}</span></td><td>{E(a["source"])}</td></tr>'
        for a in sorted(alerts, key=lambda x: -x["fit"])[:20]) + "</table>") if alerts else '<p class="muted">No new alert jobs today. Turn on job alerts on LinkedIn, Naukri, Indeed, iimjobs and Instahyre to fill this.</p>'
    body += "<h2>Dream-company watchlist</h2>"
    body += ("<table>" + "".join(f'<tr><td><span class="tag {"b" if l["kind"] == "opening" else "g"}">{E(l["kind"])}</span></td><td><b>{E(l["company"])}</b>: <a href="{E(l["url"])}">{E(l["title"])}</a><br><span class="muted">{E(l["why"])}</span></td>'
                                f'<td class="muted">{l["contacts"]} contacts</td></tr>' for l in leads[:20]) + "</table>") if leads else '<p class="muted">No new openings or hiring news.</p>'
    if g["hot_leads"]:
        body += "<h2>Hot leads</h2><p>Opened your email 2+ times without replying (their follow-up goes first): " + ", ".join(E(f'{x["name"]} ({x["company"]})') for x in g["hot_leads"]) + "</p>"
    body += "<h2>System health</h2>" + ("<p>All checks fine.</p>" if not bad else "<ul>" + "".join(f'<li><b>{E(c["name"])}</b>: {E(c["detail"])}</li>' for c in bad) + "</ul>")
    body += "</div>"
    f = _pdf(f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{body}</body></html>", f"Daily_Report_{today}.pdf")
    text = (f"Daily job-search report, {datetime.now():%d %b %Y}\n\nSent today: {g['sent_today']} · opened: {g['opened_today']} · "
            f"replies (24 h): {len(replies)} · bounced: {g['bounced_today']}\nAction needed: {len(acts)}"
            f"{' (' + str(sum(a['interview'] for a in acts)) + ' interview)' if any(a['interview'] for a in acts) else ''}\n"
            f"New alert jobs (fit 6+): {len(alerts)} · watchlist leads: {len(leads)} · fresh posts: {fresh['n'] or 0}\n"
            f"System: {'all fine' if not bad else str(len(bad)) + ' checks need attention'}\n\nThe full report is attached (PDF).")
    status = "kept"
    if mail:
        try:
            _mail(cfg, f"Daily job-search report - {datetime.now():%d %b}", text, f)
            status = "emailed"
        except Exception as e:
            status = "mail failed: " + str(e)[:120]
    _log("daily", f, status)
    return {"file": f.name, "status": status}


GROUPS = [("Partnerships", r"partner|alliance|business development|bd\b"), ("Program / project", r"program|project|pmo"),
          ("Operations", r"operat|ops\b"), ("Chief of staff / strategy", r"chief of staff|founder|strategy"),
          ("Customer success", r"customer|account"), ("Analytics", r"analy|data|insight"), ("Product", r"product")]


def _group(role):
    for name, rx in GROUPS:
        if re.search(rx, role or "", re.I):
            return name
    return "Other"


def _subject(s):
    s = (s or "").lower()
    return "Request for referral" if s.startswith("request for referral") else "Looking for a referral" if s.startswith("looking for a referral") \
        else "Application for ..." if s.startswith("application for") else "Other subject"


REVIEW_SYSTEM = """You coach a job seeker (program management, partnerships, operations; 7+ years; Bengaluru/remote).
From one week of outreach numbers, write a short, honest review. Only claim what the numbers show; say when numbers
are too small to tell. Plain English, short bullets. Opens are tracked only for emails sent after tracking began:
when "tracked" is 0 there is simply no open data yet; never call that a problem or suggest another tracking tool."""
REVIEW_SCHEMA = {"type": "object", "properties": {"headline": {"type": "string"}, "worked": {"type": "array", "items": {"type": "string"}},
                 "not_working": {"type": "array", "items": {"type": "string"}}, "next_week": {"type": "array", "items": {"type": "string"}}},
                 "required": ["headline", "worked", "not_working", "next_week"]}


def weekly(mail=True):
    import mailer
    import portal_auto
    import report
    cfg = _cfg()
    start = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
    rows = [r for r in report.data()["rows"] if r["day"] >= start]
    acts = {a["email"]: a for a in portal_auto.actions()}
    con = _db()
    interviews = con.execute("SELECT COUNT(*) FROM reply_actions WHERE interview=1 AND substr(reply_at,1,10)>=?", (start,)).fetchone()[0]
    posts = con.execute("SELECT COUNT(*) FROM post_jobs WHERE substr(found_at,1,10)>=?", (start,)).fetchone()[0]
    alerts = con.execute("SELECT COUNT(*) FROM alert_jobs WHERE fit>=6 AND substr(found_at,1,10)>=?", (start,)).fetchone()[0] if \
        con.execute("SELECT 1 FROM sqlite_master WHERE name='alert_jobs'").fetchone() else 0
    con.close()

    def split(key):
        d = defaultdict(lambda: Counter())
        for r in rows:
            k = key(r)
            d[k]["sent"] += 1
            d[k]["opened"] += r["open"] == "opened"
            d[k]["tracked"] += r["open"] != "not tracked"
            d[k]["replied"] += r["status"] == "replied"
            d[k]["interested"] += r["kind"] == "Interested"
        return sorted(d.items(), key=lambda x: -x[1]["sent"])

    parts = {"By role": split(lambda r: _group(r["role"] + " " + r["subject"])), "By source": split(lambda r: r["src"]),
             "By subject line": split(lambda r: _subject(r["subject"]))}
    tot = Counter(sent=len(rows), opened=sum(r["open"] == "opened" for r in rows), tracked=sum(r["open"] != "not tracked" for r in rows),
                  replied=sum(r["status"] == "replied" for r in rows), bounced=sum(r["status"] == "bounced" for r in rows))
    stats = {"total": dict(tot), "interviews": interviews, "posts_found": posts, "alert_jobs": alerts,
             **{k: {n: dict(c) for n, c in v} for k, v in parts.items()}}
    try:
        rv = mailer._claude(json.dumps(stats), REVIEW_SYSTEM, REVIEW_SCHEMA, "sonnet")
    except Exception as e:
        rv = {"headline": "Review text unavailable this week (" + str(e)[:80] + ")", "worked": [], "not_working": [], "next_week": []}
    pct = lambda a, b: f"{round(100 * a / b)}%" if b else "-"
    body = f'<div class="top"><h1>Weekly job-search review</h1><p>{datetime.now() - timedelta(days=7):%d %b} to {datetime.now():%d %b %Y}</p></div><div class="wrap">'
    body += _kpis([(tot["sent"], "Emails sent"), (pct(tot["opened"], tot["tracked"]), "Open rate"), (tot["replied"], "Replies"),
                   (pct(tot["replied"], tot["sent"]), "Reply rate"), (interviews, "Interviews"), (tot["bounced"], "Bounced")])
    body += f'<h2>Summary</h2><div class="note"><b>{E(rv["headline"])}</b></div>'
    for title, key in (("What worked", "worked"), ("What is not working", "not_working"), ("Next week", "next_week")):
        if rv[key]:
            body += f"<h2>{title}</h2><ul>" + "".join(f"<li>{E(x)}</li>" for x in rv[key]) + "</ul>"
    for title, items in parts.items():
        mx = max([c["sent"] for _, c in items] or [1])
        body += f"<h2>{title}</h2><table><tr><th>Group</th><th></th><th>Sent</th><th>Open rate</th><th>Replies</th><th>Interested</th></tr>" + "".join(
            f'<tr><td>{E(n)}</td><td style="width:30%"><div class="bar" style="width:{100 * c["sent"] / mx:.0f}%"></div></td><td>{c["sent"]}</td>'
            f'<td>{pct(c["opened"], c["tracked"])}</td><td>{c["replied"]}</td><td>{c["interested"]}</td></tr>' for n, c in items) + "</table>"
    body += f'<h2>Pipeline</h2><p>{posts} LinkedIn hiring posts found · {alerts} good jobs from alert emails · {len(acts)} replies waiting for you.</p></div>'
    f = _pdf(f"<html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{body}</body></html>", f"Weekly_Review_{datetime.now():%Y-%m-%d}.pdf")
    text = (f"Weekly job-search review\n\n{rv['headline']}\n\nSent {tot['sent']} · replies {tot['replied']} · interviews {interviews}\n\n"
            "Next week:\n" + "\n".join("- " + x for x in rv["next_week"]) + "\n\nThe full review is attached (PDF).")
    status = "kept"
    if mail:
        try:
            _mail(cfg, f"Weekly job-search review - week to {datetime.now():%d %b}", text, f)
            status = "emailed"
        except Exception as e:
            status = "mail failed: " + str(e)[:120]
    _log("weekly", f, status)
    return {"file": f.name, "status": status}


def listing():
    con = _db()
    rows = [dict(r) for r in con.execute("SELECT * FROM report_log ORDER BY at DESC LIMIT 40")]
    con.close()
    return rows


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    fn = {"daily": daily, "weekly": weekly}[(sys.argv[1:] or ["daily"])[0]]
    print(json.dumps(fn(mail="--no-mail" not in sys.argv), indent=1))


# ---------- one-time reminders to the user's own Gmail (checked every few minutes from the n8n cloud sync) ----------
def remind_at(when, subject, body):
    """Queue a reminder email for the user at 'YYYY-MM-DDTHH:MM' (local time)."""
    import dbcontacts as d
    items = json.loads(d.get("reminders") or "[]")
    items.append({"at": when, "subject": subject, "body": body, "sent": ""})
    d.put("reminders", json.dumps(items))


def send_due_reminders():
    import email.utils
    import smtplib
    from email.message import EmailMessage
    import dbcontacts as d
    import mailer
    items = json.loads(d.get("reminders") or "[]")
    due = [r for r in items if not r["sent"] and r["at"] <= datetime.now().strftime("%Y-%m-%dT%H:%M")]
    if not due:
        return 0
    cfg = _cfg()
    _, sender, pw = mailer._mail_cfg(cfg)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(sender, pw)
        for r in due:
            m = EmailMessage()
            m["From"] = email.utils.formataddr(("Job tool reminder", sender))
            m["To"] = _to(cfg)
            m["Subject"] = r["subject"]
            m.set_content(r["body"])
            s.send_message(m)
            r["sent"] = datetime.now().isoformat(timespec="seconds")
    d.put("reminders", json.dumps(items))
    return len(due)
