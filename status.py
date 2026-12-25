"""One-page status of the email system, with no AI involved.

  python status.py          print it (also double-click status.bat)
The scheduled tasks also write it to logs/status.txt after every run, so it is always current.
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import dbcontacts as d   # noqa: E402


def one(sql, args=()):
    r = d.q(sql, args)
    return list(r[0].values())[0] if r else 0


def task_times():
    names = ("DatabaseContactMail", "LinkedInPostJobs", "MailPrep")
    ps = ("Get-ScheduledTask -TaskName " + ",".join(names) + " -ErrorAction SilentlyContinue | ForEach-Object { "
          "$i = $_ | Get-ScheduledTaskInfo; '{0}|{1:dd MMM HH:mm}|{2:dd MMM HH:mm}' -f $_.TaskName,$i.LastRunTime,$i.NextRunTime }")
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=30,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
        return [line.split("|") for line in out.splitlines() if "|" in line]
    except Exception:
        return []


def report():
    today = datetime.now().strftime("%Y-%m-%d")
    t = today + "%"
    week = (datetime.now() - timedelta(days=7)).isoformat()
    L = [f"Email system status - {datetime.now():%d %b %Y, %I:%M %p}", ""]

    sent = one("SELECT COUNT(*) FROM dbc WHERE sent_at LIKE ?", (t,))
    bounced = one("SELECT COUNT(*) FROM dbc WHERE sent_at LIKE ? AND state='bounced'", (t,))
    ready = d.q("SELECT * FROM dbc WHERE state='ready'")
    with_resume = sum(1 for r in ready if d.resume_for(r))
    L += ["DATABASE LIST (weekdays, 8 AM - 12 noon)",
          f"  Sent today: {sent}   bounced: {bounced}   target: {d.get('daily')}",
          f"  Replies today: {one('SELECT COUNT(*) FROM dbc WHERE reply_at LIKE ?', (t,))}"
          f"   replies this week: {one('SELECT COUNT(*) FROM dbc WHERE reply_at > ?', (week,))}",
          f"  Ready for the next send: {with_resume} (with their own resume)",
          f"  Sending: {'ON HOLD - waiting for your go-ahead' if d.get('send_hold') == '1' else ('STARTS ' + d.get('start_on')) if (d.get('start_on') or '') > t[:10] else 'ON' if d.get('enabled') == '1' else 'PAUSED'}" + (f" - {d.get('note')}" if d.get("note") else ""), ""]

    psent = one("SELECT COUNT(*) FROM post_jobs WHERE sent_at LIKE ?", (t,))
    pread = one("SELECT COUNT(*) FROM post_jobs WHERE found_at LIKE ?", (t,))
    drafts = d.q("SELECT company, role FROM post_jobs WHERE state='manual' AND reason LIKE 'In your Gmail Drafts%' "
                 "AND drafted_at LIKE ?", (t,))
    L += ["LINKEDIN JOB POSTS (every day, 8 AM - 12 noon; read again at 7 PM)",
          f"  New posts read today: {pread}   applications sent today: {psent}",
          f"  Put in your Gmail Drafts today: {len(drafts)}"]
    L += [f"    - {r['role']} at {r['company'] or '?'}" for r in drafts]
    L += [f"  Running: {'DRAFTS ONLY - you send them from Gmail' if d.get('posts_to_drafts') == '1' else 'ON HOLD' if d.get('send_hold') == '1' else 'ON' if d.get('posts_enabled') == '1' else 'PAUSED'}"
          + (f" - {d.get('posts_note')}" if d.get("posts_note") else ""), ""]

    replies = d.q("SELECT name, company, substr(reply_text,1,90) t FROM dbc WHERE reply_at LIKE ? AND COALESCE(auto_reply,0)=0", (t,))
    if replies:
        L += ["REPLIES TODAY (read them in Gmail)"] + [f"  - {r['name']} ({r['company']}): {r['t']}" for r in replies] + [""]

    times = task_times()
    if times:
        L += ["SCHEDULED TASKS (last run / next run)"] + [f"  {n:20} {a:>14} / {b}" for n, a, b in times] + [""]
    L.append("Laptop must be awake (plugged in, not shut down) at 7 PM and 8 AM, or the runs wait until you open it.")
    return "\n".join(L)


def save():
    try:
        (ROOT / "logs" / "status.txt").write_text(report(), encoding="utf-8")
    except Exception as e:
        d.log.warning("status report: %s", e)


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    text = report()
    (ROOT / "logs" / "status.txt").write_text(text, encoding="utf-8")
    print(text)
