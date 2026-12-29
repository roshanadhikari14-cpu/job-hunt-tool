"""Local server for the jobs dashboard: http://127.0.0.1:8765

Adds what a plain file can't do: the "I applied" tick boxes, and tailored resumes
(generate / regenerate / preview / download). Only reachable from this computer.

  python server.py          start the server
  python server.py --open   start it (if not already running) and open the dashboard
"""
import json
import logging
import re
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import yaml

import autopilot
import campus
import portal_auto
import jobalerts
import reports
import watchlist
import dashboard
import dbcontacts
import mailer
import postjobs
import report
import research
import resume_tailor
from tracker import Tracker

ROOT = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", 8765
N8N_DB = Path.home() / ".n8n" / "database.sqlite"
_auto_lock = threading.Lock()


def start_fresh():
    """The short LinkedIn search runs in its own hidden process (it uses the browser and takes a few minutes)."""
    import subprocess
    subprocess.Popen([str(ROOT / ".venv" / "Scripts" / "pythonw.exe"), "postjobs.py", "fresh"], cwd=str(ROOT),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return {"started": True}


def fresh_status():
    import re as _re
    lg = ROOT / "logs" / "linkedin_posts.log"
    runs = []
    if lg.exists():
        for line in lg.read_text(encoding="utf-8", errors="replace").splitlines()[-4000:]:
            m = _re.match(r"(\S+ \S+?),\d+ .*fresh search: (\d+) new posts", line)
            if m:
                runs.append({"at": m.group(1)[:16], "new": int(m.group(2))})
    return runs[-12:][::-1]


def automation_runs():
    """The n8n workflows and their last runs (read straight from n8n's own database), plus the autopilot log."""
    out = {"n8n": "http://localhost:5678", "workflows": [], "runs": [], "log": []}
    if N8N_DB.exists():
        import sqlite3
        con = sqlite3.connect(f"file:{N8N_DB}?mode=ro", uri=True, timeout=5)
        con.row_factory = sqlite3.Row
        try:
            out["workflows"] = [dict(r) for r in con.execute("SELECT id, name, active, updatedAt FROM workflow_entity ORDER BY name")]
            out["runs"] = [dict(r) for r in con.execute(
                "SELECT e.id, w.name, e.status, e.mode, e.startedAt, e.stoppedAt FROM execution_entity e "
                "LEFT JOIN workflow_entity w ON w.id = e.workflowId ORDER BY e.id DESC LIMIT 60")]
        except sqlite3.Error as e:
            out["error"] = str(e)
        con.close()
    lg = ROOT / "logs" / "autopilot.log"
    if lg.exists():
        out["log"] = lg.read_text(encoding="utf-8").splitlines()[-40:][::-1]
    return out
URL = f"http://{HOST}:{PORT}/"
DB = ROOT / "applications.db"
browser_lock = threading.Lock()
log = logging.getLogger("server")
VENV_PY = ROOT / ".venv" / "Scripts" / "python.exe"
run_proc = None                      # the run started from the dashboard's "Apply now" button
run_started = None


def load_cfg():
    return yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))


PID_FILE = ROOT / "logs" / "run_pid.txt"


def _alive(pid):
    """True if a process with this id is still running (Windows)."""
    import ctypes
    k = ctypes.windll.kernel32
    h = k.OpenProcess(0x1000, False, int(pid))        # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return False
    code = ctypes.c_ulong()
    ok = k.GetExitCodeProcess(h, ctypes.byref(code))
    k.CloseHandle(h)
    return bool(ok) and code.value == 259                # STILL_ACTIVE


def run_status():
    from datetime import datetime, time as dtime
    cfg = load_cfg()
    window = cfg.get("run_window") or []          # empty = runs allowed any time
    start, end = (window[:2] if len(window) >= 2 else ["00:00", "23:59"])
    now = datetime.now()
    in_window = not window or dtime.fromisoformat(start) <= now.time() <= dtime.fromisoformat(end)
    running = run_proc is not None and run_proc.poll() is None
    if not running and dashboard.RUN_FLAG.exists() and dashboard.RUN_FLAG.read_text().strip() == "1":
        # Started before a server restart: ask Windows whether that run is still alive (it may have slept
        # overnight). Without a saved pid, fall back to ignoring a flag older than 3 h.
        try:
            running = _alive(PID_FILE.read_text().strip())
        except Exception:
            running = (now.timestamp() - dashboard.RUN_FLAG.stat().st_mtime) < 3 * 3600
    return {"running": running, "in_window": in_window, "window": [start, end],
            "started": run_started, "finished_ok": None if running or run_proc is None else run_proc.poll() == 0}


def start_run():
    global run_proc, run_started
    import subprocess
    from datetime import datetime
    status = run_status()
    if status["running"]:
        raise RuntimeError("A run is already in progress.")
    if not status["in_window"]:
        raise RuntimeError(f"Runs can only be started between {status['window'][0]} and {status['window'][1]}.")
    out = open(ROOT / "logs" / "manual_runs.log", "a", encoding="utf-8")
    run_proc = subprocess.Popen([str(VENV_PY), "main.py"], cwd=str(ROOT), stdout=out, stderr=subprocess.STDOUT,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    run_started = datetime.now().isoformat(timespec="seconds")
    PID_FILE.write_text(str(run_proc.pid))
    dashboard.RUN_FLAG.write_text("1")
    log.info("Run started from the dashboard (pid %s)", run_proc.pid)
    return run_status()


def mail_payload():
    cfg = load_cfg()
    m = cfg.get("mail") or {}
    prof = cfg.get("profile") or {}
    keep = ("email", "name", "first_name", "company", "title", "location", "linkedin", "email_status", "angle",
            "relevance", "subject", "body", "drafted_at", "edited", "skip", "status", "sent_at", "error",
            "reply_at", "reply_from", "reply_snippet", "message_id", "fu_subject", "fu_body", "fu_drafted_at",
            "fu_edited", "fu_status", "fu_sent_at", "fu_error", "fu_angle")
    rows = [{k: r.get(k) for k in keep} for r in mailer.rows()]
    return {"rows": rows, "configured": bool((m.get("app_password") or "").strip()),
            "from": m.get("from") or prof.get("email", ""), "from_name": prof.get("full_name", ""),
            "signature": mailer.signature(cfg),
            "attach": (prof.get("full_name", "Resume").replace(" ", "_") + "_Resume.pdf") if m.get("attach_resume", True) else "",
            "sending": dict(mailer.send_state), "pipeline": dict(pipeline)}


pipeline = {"running": False, "step": "", "added": 0}


def import_and_draft(path):
    """Import a CSV, then (after any job run finishes) research the new contacts and draft their emails."""
    import time
    pipeline.update(running=True, step="importing", added=0)
    try:
        added, _ = mailer.import_csv(path)
        pipeline["added"] = added
        while run_status()["running"]:            # the job run uses the same browser profile
            pipeline["step"] = "waiting for the job run to finish"
            time.sleep(60)
        pipeline["step"] = "reading LinkedIn profiles"
        mailer.research()
        pipeline["step"] = "writing emails"
        mailer.draft(researched_only=False)
    except Exception as e:
        log.exception("mail import")
        pipeline["step"] = f"error: {e}"
    finally:
        pipeline["running"] = False
        if not pipeline["step"].startswith("error"):
            pipeline["step"] = "done"


def mail_row(addr):
    return next(r for r in mail_payload()["rows"] if r["email"] == addr)


def reply_watcher():
    """Check Gmail for replies every 20 minutes (only once an app password is set and mail has been sent)."""
    import time
    while True:
        time.sleep(1200)
        try:
            if (load_cfg().get("mail") or {}).get("app_password") and mailer.rows("status='sent'"):
                n = mailer.check_replies()
                if n:
                    log.info("Mail: %d new replies/bounces", n)
            if not dbcontacts.running():
                dbcontacts.check_replies()
        except Exception as e:
            log.warning("Mail reply check: %s", e)


def fetch_jd(url, portal):
    """Open the job page in the bot's logged-in browser and read the description."""
    from playwright.sync_api import sync_playwright
    if not browser_lock.acquire(blocking=False):
        raise RuntimeError("Another job page is being read; try again in a moment.")
    try:
        with sync_playwright() as p:
            try:
                ctx = p.chromium.launch_persistent_context(
                    str(ROOT / "browser_profile"), channel="chrome", headless=False,
                    args=["--window-position=-32000,-32000", "--window-size=1366,900"],   # off-screen
                    viewport={"width": 1366, "height": 860}, ignore_default_args=["--enable-automation"])
            except Exception:
                raise RuntimeError("The bot's browser is busy (a run is in progress). Paste the job "
                                   "description into the box instead, or try after the run.")
            try:
                page = ctx.new_page()
                page.goto(url, wait_until="domcontentloaded")
                page.wait_for_timeout(5000)
                sels = ([".jobs-description__content", "#job-details", "[class*='jobs-description']", "main"]
                        if portal == "linkedin" else
                        ["section[class*='job-desc']", "div[class*='job-desc']", "main"])
                for sel in sels:
                    loc = page.locator(sel).first
                    if loc.count():
                        text = loc.inner_text(timeout=4000).strip()
                        if len(text) > 150:
                            return text[:12000]
                return ""
            finally:
                ctx.close()
    finally:
        browser_lock.release()



_cloud_procs = {}


def cloud_start(mode):
    """Run cloud_sync.py hidden in the background; one run per mode at a time."""
    import subprocess
    mode = "actions" if mode == "actions" else "full"
    p = _cloud_procs.get(mode)
    if p and p.poll() is None:
        return {"busy": f"cloud {mode} already running"}
    exe = Path(sys.executable).with_name("pythonw.exe")
    args = [str(exe if exe.exists() else sys.executable), str(ROOT / "cloud_sync.py")] + (["actions"] if mode == "actions" else [])
    _cloud_procs[mode] = subprocess.Popen(args, cwd=str(ROOT), creationflags=0x08000000)
    return {"started": mode}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        log.debug(fmt, *args)

    # ---------- helpers ----------
    def send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else (
            json.dumps(body).encode() if ctype == "application/json" else body.encode("utf-8"))
        self.send_response(code)
        self.send_header("Content-Type", ctype + ("; charset=utf-8" if "text" in ctype or "json" in ctype else ""))
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def body(self):
        n = int(self.headers.get("Content-Length") or 0)
        return json.loads(self.rfile.read(n) or b"{}")

    # ---------- routes ----------
    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            if u.path in ("/", "/index.html"):
                return self.send(200, dashboard.render(Tracker(DB), server=True), "text/html")
            if u.path == "/api/jd":
                return self.send(200, {"jd": Tracker(DB).get_jd(q["portal"], q["job_id"])})
            if u.path == "/api/run":
                return self.send(200, run_status())
            if u.path == "/api/resume":
                return self.send(200, {"resume": resume_tailor.existing(q["portal"], q["job_id"])})
            if u.path == "/api/mail":
                return self.send(200, mail_payload())
            if u.path == "/api/research":
                return self.send(200, research.data())
            if u.path == "/api/report":
                return self.send(200, report.data())
            if u.path == "/api/auto/health":
                return self.send(200, autopilot.health())
            if u.path == "/api/auto/actions":
                return self.send(200, {"actions": portal_auto.actions(), "digest": portal_auto.last_digest()})
            if u.path == "/api/campus":
                return self.send(200, campus.listing())
            if u.path == "/api/auto/extra":
                return self.send(200, {"alerts": jobalerts.listing(), "watch": watchlist.listing(), "reports": reports.listing(),
                                       "fresh": fresh_status()})
            if u.path.startswith("/reports/"):
                f = reports.OUT / Path(u.path).name
                if f.suffix == ".pdf" and f.is_file():
                    return self.send(200, f.read_bytes(), "application/pdf")
            if u.path == "/api/auto/runs":
                return self.send(200, automation_runs())
            if u.path == "/api/dbc":
                return self.send(200, dbcontacts.summary())
            if u.path == "/api/posts":
                return self.send(200, {**postjobs.summary(), "list": postjobs.listing(q.get("tab", "all"), max(0, int(q.get("page") or 0)))})
            if u.path == "/api/dbc/list":
                return self.send(200, dbcontacts.listing(q.get("tab", "all"), q.get("q", ""), q.get("sector", ""),
                                                         q.get("reader", ""), max(0, int(q.get("page") or 0))))
            if u.path.startswith("/resumes/"):
                name = Path(u.path).name                       # no directories: only files in resumes/
                f = resume_tailor.OUT_DIR / name
                if f.suffix in (".pdf", ".html") and f.is_file():
                    ctype = "application/pdf" if f.suffix == ".pdf" else "text/html"
                    return self.send(200, f.read_bytes(), ctype)
            self.send(404, {"error": "not found"})
        except Exception as e:
            log.exception("GET %s", self.path)
            self.send(500, {"error": str(e)})

    def do_POST(self):
        # Only accept requests from the dashboard itself.
        if self.headers.get("Origin") not in (None, URL.rstrip("/")):
            return self.send(403, {"error": "forbidden"})
        u = urlparse(self.path)
        try:
            b = self.body()
            t = Tracker(DB)
            if u.path == "/api/auto/fresh":
                return self.send(200, start_fresh())
            if u.path == "/api/auto/alerts":
                return self.send(200, jobalerts.run())
            if u.path == "/api/auto/watchlist":
                return self.send(200, watchlist.run())
            if u.path == "/api/auto/watchlist/save":
                return self.send(200, {"companies": watchlist.save_list(b.get("text", ""))})
            if u.path == "/api/auto/report":
                fn = reports.weekly if b.get("kind") == "weekly" else reports.daily
                return self.send(200, fn())
            if u.path == "/api/auto/act":
                return self.send(200, portal_auto.act())
            if u.path == "/api/auto/digest":
                return self.send(200, portal_auto.digest())
            if u.path == "/api/auto/done":
                portal_auto.mark_done(b.get("email", ""))
                return self.send(200, {"ok": True})
            if u.path == "/api/auto/campus":                 # n8n, twice a week: refresh the Campus jobs tab
                import subprocess
                exe = Path(sys.executable).with_name("pythonw.exe")
                subprocess.Popen([str(exe if exe.exists() else sys.executable), str(ROOT / "campus.py")], cwd=str(ROOT),
                                 creationflags=0x08000000)
                return self.send(200, {"started": "campus"})
            if u.path == "/api/auto/cloud":
                try:
                    reports.send_due_reminders()             # one-time reminder emails to you, when their time comes
                except Exception as e:
                    log.warning("reminders: %s", e)
                return self.send(200, cloud_start(b.get("mode", "full")))
            if u.path == "/api/auto/fix":
                return self.send(200, autopilot.fix())
            if u.path == "/api/auto/refresh":
                if not _auto_lock.acquire(blocking=False):
                    return self.send(200, {"busy": "a refresh is already running"})
                try:
                    return self.send(200, autopilot.refresh())
                finally:
                    _auto_lock.release()
            if u.path == "/api/run":
                try:
                    return self.send(200, start_run())
                except RuntimeError as e:
                    return self.send(409, {"error": str(e), **run_status()})
            if u.path == "/api/mail/save":
                fields = {"subject": b["subject"].strip(), "body": b["body"].strip(), "edited": 1}
                if "skip" in b:
                    fields["skip"] = int(bool(b["skip"]))
                row = next(r for r in mailer.rows("email=?", (b["email"],)))
                if row["status"] not in ("new", "draft", "failed"):
                    return self.send(409, {"error": "This email was already sent."})
                if row["status"] == "new" and fields["body"]:
                    fields["status"] = "draft"
                mailer.update(b["email"], **fields)
                return self.send(200, {"row": mail_row(b["email"])})
            if u.path == "/api/mail/regenerate":
                row = next(r for r in mailer.rows("email=?", (b["email"],)))
                mailer.draft_one(row, note=(b.get("note") or "").strip())
                return self.send(200, {"row": mail_row(b["email"])})
            if u.path == "/api/mail/followup/save":
                mailer.update(b["email"], fu_subject=b["subject"].strip(), fu_body=b["body"].strip(), fu_edited=1,
                              fu_status="draft")
                return self.send(200, {"row": mail_row(b["email"])})
            if u.path == "/api/mail/followup/regenerate":
                row = next(r for r in mailer.rows("email=?", (b["email"],)))
                mailer.draft_followup(row, note=(b.get("note") or "").strip())
                return self.send(200, {"row": mail_row(b["email"])})
            if u.path == "/api/mail/followup/send":
                try:
                    return self.send(200, mailer.send_followups(b.get("emails") or []))
                except RuntimeError as e:
                    return self.send(409, {"error": str(e)})
            if u.path == "/api/mail/send":
                try:
                    return self.send(200, mailer.send(b.get("emails") or []))
                except RuntimeError as e:
                    return self.send(409, {"error": str(e)})
            if u.path == "/api/mail/import":
                if pipeline["running"]:
                    return self.send(409, {"error": "An import is already being processed."})
                from datetime import datetime
                folder = ROOT / "logs" / "mail_imports"
                folder.mkdir(parents=True, exist_ok=True)
                name = re.sub(r"[^A-Za-z0-9._-]+", "_", b.get("filename") or "contacts.csv")[-80:]
                path = folder / f"{datetime.now():%Y%m%d_%H%M%S}_{name}"
                path.write_text(b["csv"], encoding="utf-8")
                with open(path, encoding="utf-8") as f:
                    head = f.readline().lower()
                if "email" not in head or "name" not in head:
                    return self.send(400, {"error": "The CSV needs at least 'name' and 'email' columns (and ideally 'linkedin', 'company', 'title')."})
                threading.Thread(target=import_and_draft, args=(path,), daemon=True).start()
                return self.send(200, {"ok": True})
            if u.path == "/api/dbc":
                try:
                    return self.send(200, dbcontacts.act(b))
                except RuntimeError as e:
                    return self.send(409, {"error": str(e)})
            if u.path == "/api/posts":
                try:
                    return self.send(200, postjobs.act(b))
                except RuntimeError as e:
                    return self.send(409, {"error": str(e)})
            if u.path == "/api/mail/replies":
                try:
                    return self.send(200, {"found": mailer.check_replies()})
                except RuntimeError as e:
                    return self.send(409, {"error": str(e)})
            if u.path == "/api/outcome":
                t.set_outcome(b["portal"], b["job_id"], b["stage"], b.get("note", ""))
                return self.send(200, {"ok": True})
            if u.path == "/api/mark":
                t.set_manual_mark(b["portal"], b["job_id"], bool(b["applied"]))
                dashboard.build(t, running=dashboard.RUN_FLAG.exists() and dashboard.RUN_FLAG.read_text() == "1")
                return self.send(200, {"ok": True})
            if u.path == "/api/jd":
                job = t.job(b["portal"], b["job_id"])
                text = fetch_jd(job["url"], b["portal"])
                t.save_jd(b["portal"], b["job_id"], text)
                return self.send(200, {"jd": text})
            if u.path == "/api/resume":
                job = t.job(b["portal"], b["job_id"])
                jd = (b.get("jd") or "").strip() or t.get_jd(b["portal"], b["job_id"])
                if b.get("jd"):
                    t.save_jd(b["portal"], b["job_id"], jd)
                cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
                info = resume_tailor.tailor(b["portal"], b["job_id"], job["title"], job["company"], jd, cfg)
                return self.send(200, {"resume": info})
            self.send(404, {"error": "not found"})
        except Exception as e:
            log.exception("POST %s", self.path)
            self.send(500, {"error": str(e)})


def already_running():
    with socket.socket() as s:
        return s.connect_ex((HOST, PORT)) == 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s",
                        handlers=[logging.FileHandler(ROOT / "logs" / "server.log", encoding="utf-8")])
    if already_running():
        if "--open" in sys.argv:
            webbrowser.open(URL)
        sys.exit(0)
    postjobs.init()
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    threading.Thread(target=reply_watcher, daemon=True).start()
    log.info("Dashboard server on %s", URL)

    def warm_up():                          # score the jobs once now, so the first page opens fast too
        try:
            dashboard.render(Tracker(DB), server=True)
        except Exception as e:
            log.warning("warm-up: %s", e)
    threading.Thread(target=warm_up, daemon=True).start()
    if "--open" in sys.argv:
        threading.Timer(0.8, lambda: webbrowser.open(URL)).start()
    server.serve_forever()
