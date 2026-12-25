"""Builds the jobs dashboard: every job found on LinkedIn and Naukri, with company contacts.

  python dashboard.py            rebuild dashboard.html and open it
  python dashboard.py --no-open  rebuild only

For the tick boxes and tailored resumes, open it through the local server instead (open_dashboard.bat).
"""
import json
import sys
import webbrowser
from pathlib import Path

import yaml

from tracker import Tracker

ROOT = Path(__file__).resolve().parent
RUN_FLAG = ROOT / "logs" / "running.txt"


def posted_on(job):
    """Date the job was posted (YYYY-MM-DD): first_seen minus LinkedIn/Naukri's "3 days ago" text."""
    import re
    from datetime import datetime, timedelta
    seen = job.get("first_seen") or ""
    try:
        base = datetime.fromisoformat(seen)
    except ValueError:
        return seen[:10]
    text = (job.get("posted") or "").lower()
    if re.search(r"just now|today|few hours|minute|hour", text):
        return base.date().isoformat()
    if "yesterday" in text:
        return (base - timedelta(days=1)).date().isoformat()
    m = re.search(r"(\d+)\+?\s*(day|week|month)", text)
    if not m:
        return base.date().isoformat()
    days = int(m.group(1)) * {"day": 1, "week": 7, "month": 30}[m.group(2)]
    return (base - timedelta(days=days)).date().isoformat()


def render(tracker=None, running=None, server=False):
    """The dashboard page as an HTML string. server=True enables tick boxes and resume tools."""
    tracker = tracker or Tracker(ROOT / "applications.db")
    if running is None:
        running = RUN_FLAG.exists() and RUN_FLAG.read_text().strip() == "1"
    data = tracker.dashboard_data()
    data["running"] = running
    data["server"] = server
    try:
        cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
        # Jobs saved before a skip word was added are shown as filtered out too.
        from portals.base import BasePortal      # imported here: portals.base imports this module
        checker = BasePortal.__new__(BasePortal)
        checker.search = cfg.get("search") or {}
        is_analyst = lambda j: "analyst" in (j.get("tags") or [])
        for j in data["jobs"]:
            if is_analyst(j):
                continue        # analyst roles have their own word filters (tracks.analyst), applied when found
            if (j["status"] != "applied" and j["reason"] != "already applied" and not j.get("marked_at")
                    and checker.is_blacklisted(j["title"] or "", j["company"] or "")):
                j["status"], j["reason"] = "skipped", "blacklisted"
        # Fit score per job (uses the saved job description when there is one).
        import fit
        jds = dict(((p, j), t) for p, j, t in tracker.db.execute("SELECT portal, job_id, text FROM jds"))
        data["fit_min"] = int(fit.settings(cfg).get("min_score_to_apply") or 0)
        kept = []
        base = fit.settings(cfg)
        # Analyst roles: same pay / experience floor, but "analyst" itself is not a junior title there.
        analyst_s = dict(base, junior_titles=[w for w in base.get("junior_titles") or [] if w != "analyst"])
        for j in data["jobs"]:
            jd = jds.get((j["portal"], j["job_id"]), "")
            j["posted_on"] = posted_on(j)
            if is_analyst(j):
                j["fit"], j["fit_why"] = None, []          # the fit score measures the partnerships profile
                stops = fit.hard_stops(j, cfg, jd, s=analyst_s)
            else:
                j["fit"], j["fit_why"] = fit.score(j, cfg, jd)
                stops = fit.hard_stops(j, cfg, jd)
            # Below the floor (pay under min_pay_lpa, entry-level/junior): left off the dashboard,
            # unless you already applied or are tracking it.
            if (stops and j["status"] != "applied" and not j.get("marked_at")
                    and not j.get("outcome")):
                continue
            kept.append(j)
        data["hidden_below_floor"] = len(data["jobs"]) - len(kept)
        data["jobs"] = kept
        data["name"] = (cfg.get("profile") or {}).get("full_name", "")
        data["followup_line"] = (cfg.get("profile") or {}).get("followup_line", "")
        answers = cfg.get("answers") or {}
        data["target"] = {"ctc": float(answers.get("expected ctc") or 0),
                          "years": float((cfg.get("search") or {}).get("experience_years") or 0)}
        data["run_window"] = (cfg.get("run_window") or [])[:2]
        data["colleges"] = [{"name": i.get("name"), "url": i.get("careers") or i.get("site"), "location": i.get("location", "")}
                            for i in (cfg.get("colleges") or {}).get("institutions") or []]
        data["linkedin_manual"] = int((cfg.get("portals", {}).get("linkedin") or {}).get("max_applications", 0)) == 0
    except Exception:
        data["name"], data["target"], data["linkedin_manual"] = "", {"ctc": 0, "years": 0}, True
    payload = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    return (ROOT / "dashboard_template.html").read_text(encoding="utf-8").replace("__DATA__", payload)


def build(tracker=None, running=False):
    """Write dashboard.html. running=True marks a run in progress, so open pages keep refreshing."""
    RUN_FLAG.parent.mkdir(exist_ok=True)
    RUN_FLAG.write_text("1" if running else "0")
    out = ROOT / "dashboard.html"
    out.write_text(render(tracker, running), encoding="utf-8")
    return out


if __name__ == "__main__":
    path = build()
    print("Dashboard written to", path)
    if "--no-open" not in sys.argv:
        webbrowser.open(path.as_uri())
