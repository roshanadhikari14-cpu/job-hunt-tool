import csv
import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path


def company_key(name):
    """'Acme Technologies Pvt. Ltd.' and 'ACME Technologies' map to the same key."""
    key = re.sub(r"[^a-z0-9 ]+", " ", (name or "").lower())
    key = re.sub(r"\b(private|pvt|limited|ltd|llp|inc|corp|corporation|co|india)\b", " ", key)
    return " ".join(key.split())


class Tracker:
    """Remembers every job already seen so nothing is applied to twice."""

    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.executescript(
            """CREATE TABLE IF NOT EXISTS applications (
                portal TEXT, job_id TEXT, title TEXT, company TEXT, url TEXT,
                status TEXT, reason TEXT, at TEXT,
                PRIMARY KEY (portal, job_id));
            CREATE TABLE IF NOT EXISTS jobs (
                portal TEXT, job_id TEXT, title TEXT, company TEXT, location TEXT,
                salary TEXT, experience TEXT, posted TEXT, url TEXT,
                first_seen TEXT, last_seen TEXT,
                PRIMARY KEY (portal, job_id));
            CREATE TABLE IF NOT EXISTS companies (
                key TEXT PRIMARY KEY, name TEXT, linkedin_url TEXT,
                people TEXT, fetched_at TEXT);
            CREATE TABLE IF NOT EXISTS jds (
                portal TEXT, job_id TEXT, text TEXT, fetched_at TEXT,
                PRIMARY KEY (portal, job_id));
            CREATE TABLE IF NOT EXISTS manual_marks (
                portal TEXT, job_id TEXT, at TEXT,
                PRIMARY KEY (portal, job_id));
            CREATE TABLE IF NOT EXISTS job_tags (
                portal TEXT, job_id TEXT, tag TEXT,
                PRIMARY KEY (portal, job_id, tag));
            CREATE TABLE IF NOT EXISTS outcomes (
                portal TEXT, job_id TEXT, stage TEXT, note TEXT, at TEXT, source TEXT,
                PRIMARY KEY (portal, job_id));"""
        )
        self.db.commit()

    # ---------- job descriptions (for resume tailoring) ----------
    def save_jd(self, portal, job_id, text):
        if text and text.strip():
            self.db.execute("INSERT OR REPLACE INTO jds VALUES (?,?,?,?)",
                            (portal, job_id, text.strip(), datetime.now().isoformat(timespec="seconds")))
            self.db.commit()

    def get_jd(self, portal, job_id):
        row = self.db.execute("SELECT text FROM jds WHERE portal=? AND job_id=?", (portal, job_id)).fetchone()
        return row[0] if row else ""

    def job(self, portal, job_id):
        row = self.db.execute("SELECT title, company, url FROM jobs WHERE portal=? AND job_id=?",
                              (portal, job_id)).fetchone()
        return {"title": row[0], "company": row[1], "url": row[2]} if row else None

    def pending_jobs(self, portal, days=3):
        """Recent openings on a portal that no bot has looked at yet (e.g. found by JobSpy), newest first."""
        rows = self.db.execute(
            """SELECT j.job_id, j.title, j.company, j.url FROM jobs j
               LEFT JOIN applications a ON a.portal=j.portal AND a.job_id=j.job_id
               LEFT JOIN manual_marks m ON m.portal=j.portal AND m.job_id=j.job_id
               WHERE j.portal=? AND a.job_id IS NULL AND m.job_id IS NULL AND j.first_seen >= date('now', ?)
                 AND NOT EXISTS (SELECT 1 FROM job_tags t WHERE t.portal=j.portal AND t.job_id=j.job_id
                                 AND t.tag IN ('analyst'))
               ORDER BY j.first_seen DESC""", (portal, f"-{int(days)} day")).fetchall()
        return [{"id": r[0], "title": r[1], "company": r[2], "url": r[3]} for r in rows]

    # ---------- search tracks (work from home, analyst roles...) ----------
    def tag_job(self, portal, job_id, tag):
        self.db.execute("INSERT OR IGNORE INTO job_tags VALUES (?,?,?)", (portal, job_id, tag))
        self.db.commit()

    # ---------- "I applied" ticks from the dashboard ----------
    def set_manual_mark(self, portal, job_id, applied):
        if applied:
            self.db.execute("INSERT OR REPLACE INTO manual_marks VALUES (?,?,?)",
                            (portal, job_id, datetime.now().isoformat(timespec="seconds")))
        else:
            self.db.execute("DELETE FROM manual_marks WHERE portal=? AND job_id=?", (portal, job_id))
        self.db.commit()

    # ---------- every job found (for the dashboard) ----------
    def save_job(self, portal, job_id, title, company, url, location="", salary="",
                 experience="", posted=""):
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """INSERT INTO jobs VALUES (?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(portal, job_id) DO UPDATE SET
                 title=excluded.title, company=excluded.company, location=excluded.location,
                 salary=excluded.salary, experience=excluded.experience,
                 posted=excluded.posted, url=excluded.url, last_seen=excluded.last_seen""",
            (portal, job_id, title, company, location, salary, experience, posted, url, now, now),
        )
        self.db.commit()

    # ---------- company contacts ----------
    def companies_needing_people(self, limit):
        done = {r[0] for r in self.db.execute("SELECT key FROM companies")}
        # Companies with LinkedIn openings first, then the most recently seen.
        rows = self.db.execute(
            "SELECT company FROM jobs WHERE company != '' GROUP BY company "
            "ORDER BY MAX(portal = 'linkedin') DESC, MAX(last_seen) DESC"
        ).fetchall()
        todo, keys = [], set()
        for (name,) in rows:
            k = company_key(name)
            if k and k not in done and k not in keys:
                keys.add(k)
                todo.append(name)
            if len(todo) >= limit:
                break
        return todo

    def companies_to_top_up(self, target, limit):
        """Companies already found on LinkedIn that have fewer than `target` contacts,
        LinkedIn-opening companies first. Returns (name, linkedin_url, people) tuples."""
        li = {company_key(r[0]) for r in self.db.execute("SELECT DISTINCT company FROM jobs WHERE portal='linkedin'")}
        rows = []
        for key, name, url, people, fetched in self.db.execute(
                "SELECT key, name, linkedin_url, people, fetched_at FROM companies WHERE linkedin_url != ''"):
            people = json.loads(people or "[]")
            if len(people) < target:
                rows.append((key not in li, fetched or "", name, url, people))
        rows.sort()
        return [(name, url, people) for _, _, name, url, people in rows[:limit]]

    def save_company(self, name, linkedin_url, people):
        self.db.execute(
            "INSERT OR REPLACE INTO companies VALUES (?,?,?,?,?)",
            (company_key(name), name, linkedin_url or "", json.dumps(people),
             datetime.now().isoformat(timespec="seconds")),
        )
        self.db.commit()

    def dashboard_data(self):
        cols = ["portal", "job_id", "title", "company", "location", "salary", "experience",
                "posted", "url", "first_seen", "last_seen", "status", "reason", "applied_at"]
        jobs = [dict(zip(cols, r)) for r in self.db.execute(
            """SELECT j.portal, j.job_id, j.title, j.company, j.location, j.salary, j.experience,
                      j.posted, j.url, j.first_seen, j.last_seen, a.status, a.reason, a.at
               FROM jobs j LEFT JOIN applications a ON a.portal=j.portal AND a.job_id=j.job_id
               ORDER BY j.first_seen DESC""")]
        for j in jobs:
            j["company_key"] = company_key(j["company"])
        companies = {
            key: {"name": name, "linkedin_url": url, "people": json.loads(people or "[]"), "fetched_at": fetched}
            for key, name, url, people, fetched in self.db.execute(
                "SELECT key, name, linkedin_url, people, fetched_at FROM companies")
        }
        app_cols = ["portal", "title", "company", "status", "reason", "at"]
        applications = [dict(zip(app_cols, r)) for r in self.db.execute(
            "SELECT portal, title, company, status, reason, at FROM applications "
            "WHERE status != 'dry-run' ORDER BY at")]

        # Jobs you ticked as applied yourself count as applications too.
        marks = {(p, j): at for p, j, at in self.db.execute("SELECT portal, job_id, at FROM manual_marks")}
        jd_keys = {(p, j) for p, j in self.db.execute("SELECT portal, job_id FROM jds")}
        resume_dir = Path(__file__).resolve().parent / "resumes"
        for j in jobs:
            key = (j["portal"], j["job_id"])
            j["marked_at"] = marks.get(key)
            j["has_jd"] = key in jd_keys
            safe = re.sub(r"[^A-Za-z0-9_-]+", "_", str(j["job_id"]))[-80:]
            j["resume"] = (resume_dir / f"{j['portal']}_{safe}.pdf").exists()
            if j["marked_at"] and j["status"] != "applied":
                applications.append({"portal": j["portal"], "title": j["title"], "company": j["company"],
                                     "status": "applied", "reason": "applied by you", "at": j["marked_at"]})
        applications.sort(key=lambda a: a["at"] or "")
        outcomes = {(p, j): {"stage": s, "note": n, "at": at, "source": src}
                    for p, j, s, n, at, src in self.db.execute(
                        "SELECT portal, job_id, stage, note, at, source FROM outcomes")}
        tags = {}
        for p, jid, tag in self.db.execute("SELECT portal, job_id, tag FROM job_tags"):
            tags.setdefault((p, jid), []).append(tag)
        for j in jobs:
            j["outcome"] = outcomes.get((j["portal"], j["job_id"]))
            j["tags"] = tags.get((j["portal"], j["job_id"]), [])
        return {"jobs": jobs, "companies": companies, "applications": applications,
                "generated": datetime.now().strftime("%d %b %Y, %I:%M %p")}

    STAGES = ("applied", "interview", "offer", "rejected", "closed")

    def set_outcome(self, portal, job_id, stage, note="", source="you"):
        """Where an application stands: applied -> interview -> offer / rejected / closed.
        stage 'applied' clears the record (the default for every sent application)."""
        if stage not in self.STAGES:
            raise ValueError(f"stage must be one of {', '.join(self.STAGES)}")
        if stage == "applied":
            self.db.execute("DELETE FROM outcomes WHERE portal=? AND job_id=?", (portal, job_id))
        else:
            self.db.execute("INSERT OR REPLACE INTO outcomes VALUES (?,?,?,?,?,?)",
                            (portal, job_id, stage, note or "", datetime.now().isoformat(timespec="seconds"),
                             source))
        self.db.commit()

    def applied_jobs(self, company_like=""):
        """Applications sent (by the bot or ticked by you), newest first, optionally filtered by company."""
        rows = self.db.execute(
            """SELECT j.portal, j.job_id, j.title, j.company, COALESCE(a.at, m.at) AS at, o.stage
               FROM jobs j
               LEFT JOIN applications a ON a.portal=j.portal AND a.job_id=j.job_id AND a.status='applied'
               LEFT JOIN manual_marks m ON m.portal=j.portal AND m.job_id=j.job_id
               LEFT JOIN outcomes o ON o.portal=j.portal AND o.job_id=j.job_id
               WHERE (a.job_id IS NOT NULL OR m.job_id IS NOT NULL) AND j.company LIKE ?
               ORDER BY at DESC""", (f"%{company_like}%",)).fetchall()
        return [dict(zip(["portal", "job_id", "title", "company", "at", "stage"], r)) for r in rows]

    def seen(self, portal, job_id):
        row = self.db.execute(
            # Dry-run jobs stay eligible so the real run can still apply to them.
            "SELECT 1 FROM applications WHERE portal=? AND job_id=? AND status != 'dry-run'",
            (portal, job_id),
        ).fetchone()
        return row is not None

    def record(self, portal, job_id, title, company, url, status, reason=""):
        self.db.execute(
            "INSERT OR REPLACE INTO applications VALUES (?,?,?,?,?,?,?,?)",
            (portal, job_id, title, company, url, status, reason,
             datetime.now().isoformat(timespec="seconds")),
        )
        self.db.commit()

    def today_count(self, portal):
        today = datetime.now().date().isoformat()
        return self.db.execute(
            "SELECT COUNT(*) FROM applications WHERE portal=? AND status='applied' AND at LIKE ?",
            (portal, today + "%"),
        ).fetchone()[0]

    def company_applied_today(self, portal, company):
        today = datetime.now().date().isoformat()
        rows = self.db.execute(
            "SELECT company FROM applications WHERE portal=? AND status='applied' AND at LIKE ?",
            (portal, today + "%"),
        ).fetchall()
        key = company_key(company)
        return sum(1 for (c,) in rows if company_key(c) == key)

    def today_summary(self):
        today = datetime.now().date().isoformat()
        return self.db.execute(
            "SELECT portal, status, COUNT(*) FROM applications WHERE at LIKE ? GROUP BY portal, status",
            (today + "%",),
        ).fetchall()

    def export_csv(self, path):
        rows = self.db.execute("SELECT * FROM applications ORDER BY at DESC").fetchall()
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["portal", "job_id", "title", "company", "url", "status", "reason", "at"])
            w.writerows(rows)
