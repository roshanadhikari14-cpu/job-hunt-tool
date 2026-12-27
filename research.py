"""Daily research engine (about 2-3 hours). It never sends an email.

Steps, one after another:
  1. LinkedIn hiring posts: a long search in rounds (last week's posts, every role search plus work-from-home searches),
     with long pauses so LinkedIn does not restrict the account. Posts with a recruiter email get a drafted email.
  2. Job portals: LinkedIn jobs, IIM Jobs, colleges, Naukri, Indeed and Glassdoor, plus contacts at those companies.
     Then the careers pages of the companies in your contact database (careers.py), and every job description
     that prints an email becomes a lead with a drafted email (postjobs.py jds).
  3. College and company websites: emails they publish on their own contact, careers and placement pages.
  4. Status report and the daily copy of the database to Oracle.

Every run and step is recorded in the `research_runs` table with what it found, so the dashboard's Research
page shows which source gives the most. Log: logs/research.log
  python research.py            full run
  python research.py --quick    one LinkedIn round, no pauses (for a test)
  python research.py --report   print the last runs
"""
import json
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).parent
DB = ROOT / "applications.db"
PY = str(ROOT / ".venv" / "Scripts" / "python.exe")
LOG = ROOT / "logs" / "research.log"

STEPS = [
    ("LinkedIn hiring posts", ["postjobs.py", "deep", "4", "20"]),
    ("Job portals", ["main.py", "--scan", "--headless"]),
    ("Company careers pages", ["careers.py"]),
    ("Work-from-home jobs (analytics + ops)", ["remote_jobs.py"]),
    ("Leads from job descriptions", ["postjobs.py", "jds"]),
    ("Website emails", ["site_emails.py"]),
    ("Status report", ["status.py"]),
    ("Oracle backup", ["oracle_backup.py"]),
]


def db():
    con = sqlite3.connect(DB, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS research_runs (
        run_id TEXT, step TEXT, started TEXT, ended TEXT, rc INTEGER, found TEXT,
        PRIMARY KEY (run_id, step))""")
    return con


def counts():
    """What the database holds right now, per source, for the before/after difference."""
    con = db()
    one = lambda sql: con.execute(sql).fetchone()[0] or 0
    out = {f"jobs_{r[0]}": r[1] for r in con.execute("SELECT portal, COUNT(*) FROM jobs GROUP BY portal")}
    out["jobs_wfh"] = one("SELECT COUNT(*) FROM job_tags WHERE tag='wfh'")
    out["posts"] = one("SELECT COUNT(*) FROM post_jobs")
    out["posts_email"] = one("SELECT COUNT(*) FROM post_jobs WHERE COALESCE(email,'')!=''")
    out["posts_drafted"] = one("SELECT COUNT(*) FROM post_jobs WHERE drafted_at IS NOT NULL")
    out["site_emails"] = one("SELECT COUNT(*) FROM site_emails")
    try:
        out["contacts"] = one("SELECT COUNT(*) FROM people")
    except sqlite3.OperationalError:
        pass
    con.close()
    return out


def run(quick=False):
    run_id = datetime.now().strftime("%Y-%m-%d %H:%M")
    steps = [(n, ["postjobs.py", "deep", "1", "0"] if quick and n.startswith("LinkedIn") else c) for n, c in STEPS]
    with open(LOG, "a", encoding="utf-8") as log:
        for name, cmd in steps:
            before, started = counts(), datetime.now().isoformat(timespec="seconds")
            log.write(f"\n===== {run_id} | {name}: {' '.join(cmd)} =====\n")
            log.flush()
            rc = subprocess.run([PY, *cmd], cwd=ROOT, stdout=log, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode
            after = counts()
            found = {k: after.get(k, 0) - before.get(k, 0) for k in after if after.get(k, 0) != before.get(k, 0)}
            con = db()
            con.execute("INSERT OR REPLACE INTO research_runs VALUES (?,?,?,?,?,?)",
                        (run_id, name, started, datetime.now().isoformat(timespec="seconds"), rc, json.dumps(found)))
            con.commit()
            con.close()
            log.write(f"----- {name} found: {json.dumps(found)} -----\n")


LABEL = {"posts": "LinkedIn posts", "posts_email": "Posts with email", "posts_drafted": "Emails drafted",
         "site_emails": "Website emails", "jobs_wfh": "WFH jobs", "contacts": "Company contacts"}


def data():
    """For the dashboard: the last runs, totals by source for today / 7 days, and today's posts with an email."""
    con = db()
    rows = [dict(r) for r in con.execute("SELECT * FROM research_runs ORDER BY started DESC LIMIT 60")]
    runs = {}
    for r in rows:
        x = runs.setdefault(r["run_id"], {"run": r["run_id"], "steps": [], "found": {}, "ended": r["ended"]})
        f = json.loads(r["found"] or "{}")
        mins = round((datetime.fromisoformat(r["ended"]) - datetime.fromisoformat(r["started"])).seconds / 60)
        x["steps"].append({"step": r["step"], "mins": mins, "ok": r["rc"] == 0, "found": f})
        for k, v in f.items():
            x["found"][k] = x["found"].get(k, 0) + v
    today = datetime.now().strftime("%Y-%m-%d")
    week = (datetime.now() - timedelta(days=6)).strftime("%Y-%m-%d")
    by_src = lambda since: [dict(r) for r in con.execute(
        "SELECT portal, COUNT(*) n FROM jobs WHERE first_seen >= ? GROUP BY portal ORDER BY n DESC", (since,))]
    q1 = lambda sql, a=(): con.execute(sql, a).fetchone()[0] or 0
    posts = [dict(r) for r in con.execute(
        """SELECT found_at, person, company, role, location, email, state, post_url, author_url FROM post_jobs
           WHERE found_at >= ? AND COALESCE(email,'')!='' ORDER BY found_at DESC LIMIT 300""", (week,))]
    out = {
        "runs": list(runs.values())[:10],
        "today": {"jobs": by_src(today), "posts": q1("SELECT COUNT(*) FROM post_jobs WHERE found_at >= ?", (today,)),
                  "posts_email": q1("SELECT COUNT(*) FROM post_jobs WHERE found_at >= ? AND COALESCE(email,'')!=''", (today,)),
                  "wfh": q1("SELECT COUNT(*) FROM jobs j JOIN job_tags t ON t.portal=j.portal AND t.job_id=j.job_id "
                            "AND t.tag='wfh' WHERE j.first_seen >= ?", (today,))},
        "week": {"jobs": by_src(week), "posts": q1("SELECT COUNT(*) FROM post_jobs WHERE found_at >= ?", (week,)),
                 "posts_email": len(posts)},
        "totals": {"jobs": q1("SELECT COUNT(*) FROM jobs"), "posts": q1("SELECT COUNT(*) FROM post_jobs"),
                   "site_emails": q1("SELECT COUNT(*) FROM site_emails"),
                   "database": q1("SELECT COUNT(*) FROM dbc")},
        "posts": posts,
        "labels": LABEL,
    }
    try:
        import careers
        out["careers"] = careers.data()
    except Exception as e:                       # the page still shows the rest
        out["careers"] = {"rows": [], "checked": 0, "with_feed": 0, "error": str(e)[:200]}
    con.close()
    return out


if __name__ == "__main__":
    if "--report" in sys.argv:
        for r in data()["runs"]:
            print(r["run"], json.dumps(r["found"]))
    else:
        import socket                                # one research run at a time (scheduled + manual)
        guard = socket.socket()
        try:
            guard.bind(("127.0.0.1", 48765))
        except OSError:
            print("research is already running")
            sys.exit(0)
        run(quick="--quick" in sys.argv)
