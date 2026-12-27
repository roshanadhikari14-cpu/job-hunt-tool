"""Autopilot: health checks and safe self-repair for the job tool, called by n8n (and shown on the dashboard).

    python autopilot.py health      print the checks
    python autopilot.py fix         run missed tasks, stop stuck runs
    python autopilot.py refresh     check Gmail for replies and fetch mail opens

Safe by design: it only (re)starts the existing scheduled tasks, which keep all their own rules (8 AM to 12 noon,
holidays, caps, the 2 Jan hold). It never sends an email itself and never touches a process outside this folder.
"""
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LOG = ROOT / "logs" / "autopilot.log"
NOWIN = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# task -> daily start time, and until when a missed run may still be caught up the same day
TASKS = {
    "LinkedInPostJobs": ("08:05", "11:30"),
    "DatabaseContactMail": ("08:00", "11:30"),
    "DailyResearch": ("13:00", "19:30"),
    "MailPrep": ("19:00", "23:30"),
    "Job hunt Oracle backup": ("21:00", "23:59"),
}
# script words in a command line -> hours after which that run is stuck (the PC slept, a browser hung)
STUCK = {"research.py": 5, "remote_jobs.py": 3, "dbcontacts.py": 4, "postjobs.py": 3, "mailer.py": 3, "careers.py": 3}


def _ps(cmd, timeout=60):
    out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", cmd], capture_output=True,
                         text=True, timeout=timeout, creationflags=NOWIN)
    return out.stdout.strip()


def _log(line):
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M} {line}\n")


def tasks():
    names = ",".join(f"'{n}'" for n in TASKS)
    raw = _ps(f"Get-ScheduledTask -TaskName {names} -ErrorAction SilentlyContinue | ForEach-Object {{ $i = $_ | "
              "Get-ScheduledTaskInfo; [pscustomobject]@{n=$_.TaskName; s=[string]$_.State; "
              "last=$i.LastRunTime.ToString('s'); rc=$i.LastTaskResult; next=$i.NextRunTime.ToString('s')} } | "
              "ConvertTo-Json -Compress")
    data = json.loads(raw or "[]")
    return {t["n"]: t for t in (data if isinstance(data, list) else [data])}


def processes():
    raw = _ps("Get-CimInstance Win32_Process -Filter \"Name like 'python%'\" | Where-Object { $_.CommandLine -like "
              f"'*{ROOT.name}*' -or $_.ExecutablePath -like '*{ROOT.name}*' }} | ForEach-Object {{ [pscustomobject]@{{"
              "id=$_.ProcessId; cmd=$_.CommandLine; start=$_.CreationDate.ToString('s')} } | ConvertTo-Json -Compress")
    data = json.loads(raw or "[]")
    return data if isinstance(data, list) else [data]


def _missed(name, info, now):
    at, until = TASKS[name]
    due = datetime.combine(now.date(), datetime.strptime(at, "%H:%M").time())
    stop = datetime.combine(now.date(), datetime.strptime(until, "%H:%M").time())
    if not (due <= now <= stop) or info["s"] == "Running" or info["s"] == "Disabled":
        return False
    last = datetime.fromisoformat(info["last"]) if info.get("last") else datetime.min
    return last < due


def health():
    now = datetime.now()
    checks, problems = [], []

    def add(name, ok, detail, fix=""):
        checks.append({"name": name, "ok": ok, "detail": detail})
        if not ok and fix:
            problems.append(fix)

    try:
        ts = tasks()
    except Exception as e:
        ts = {}
        add("Scheduled tasks", False, f"could not read them: {e}")
    for name in TASKS:
        t = ts.get(name)
        if not t:
            add(name, False, "task not found")
            continue
        missed = _missed(name, t, now)
        rc = t.get("rc")
        detail = f"last {t['last'][:16].replace('T', ' ')} · next {(t.get('next') or '-')[:16].replace('T', ' ')}"
        if t["s"] == "Running":
            detail = "running now · " + detail
        add(name, not missed, ("missed today (PC was asleep?) · " if missed else "") + detail,
            {"do": "run_task", "task": name} if missed else "")
        if rc not in (0, 267009, 267011, 267014, None) and not missed:
            checks[-1]["detail"] += f" · last result code {rc}"
    try:
        procs = processes()
    except Exception:
        procs = []
    seen = set()
    for p in sorted(procs, key=lambda x: x.get("start") or ""):   # the venv launcher first; its child is the same run
        script = next((s for s in STUCK if s in (p.get("cmd") or "")), None)
        if not script or "server.py" in (p.get("cmd") or "") or (script, (p.get("cmd") or "")[-60:]) in seen:
            continue
        seen.add((script, (p.get("cmd") or "")[-60:]))
        hours = (now - datetime.fromisoformat(p["start"])).total_seconds() / 3600
        stuck = hours > STUCK[script]
        add(f"Run: {script}", not stuck, f"running {hours:.1f} h" + (" — stuck, will be stopped" if stuck else ""),
            {"do": "kill", "pid": p["id"], "what": script} if stuck else "")
    try:
        import dbcontacts as d
        ready = d.q("SELECT COUNT(*) n FROM dbc WHERE state='ready'")[0]["n"]
        cap = int(d.get("daily") or 0)
        add("Emails ready for the next send", ready >= min(cap, 100) if cap else True, f"{ready} ready (day cap {cap})")
        last = d.q("SELECT MAX(found_at) m FROM post_jobs")[0]["m"] or ""
        add("LinkedIn research fresh", last[:10] >= (now - timedelta(days=2)).strftime("%Y-%m-%d"),
            f"newest post found {last[:16].replace('T', ' ') or 'never'}")
    except Exception as e:
        add("Database", False, str(e)[:200])
    bk = ROOT / "logs" / "oracle-backup.log"
    if bk.exists():
        age = (now - datetime.fromtimestamp(bk.stat().st_mtime)).total_seconds() / 3600
        add("Oracle backup", age < 30, f"last written {age:.0f} h ago")
    return {"at": now.isoformat(timespec="seconds"), "ok": not any(not c["ok"] for c in checks),
            "checks": checks, "problems": problems}


def fix(problems=None):
    problems = problems if problems is not None else health()["problems"]
    done = []
    for p in problems:
        try:
            if p["do"] == "run_task" and p["task"] in TASKS:
                _ps(f"Start-ScheduledTask -TaskName '{p['task']}'")
                done.append(f"started missed task {p['task']}")
            elif p["do"] == "kill":
                procs = {x["id"]: x for x in processes()}       # only a python process of this folder, checked again
                if p["pid"] in procs and p["what"] in (procs[p["pid"]].get("cmd") or ""):
                    subprocess.run(["taskkill", "/PID", str(p["pid"]), "/T", "/F"], capture_output=True,
                                   creationflags=NOWIN)
                    done.append(f"stopped stuck {p['what']} (pid {p['pid']})")
        except Exception as e:
            done.append(f"could not {p['do']}: {e}")
    for line in done:
        _log("fix: " + line)
    return {"done": done}


def refresh():
    """Replies (both lists) and mail opens. Read-only on Gmail."""
    out = {}
    import dbcontacts as d
    import mailer
    import mailtrack
    for name, fn in (("database replies", d.check_replies), ("mail tab replies", mailer.check_replies),
                     ("opens", mailtrack.pull)):
        try:
            out[name] = fn()
        except Exception as e:
            out[name] = "error: " + str(e)[:150]
    _log("refresh: " + json.dumps(out, default=str))
    return out


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    what = (sys.argv[1:] or ["health"])[0]
    print(json.dumps({"health": health, "fix": fix, "refresh": refresh}[what](), indent=1, default=str))
