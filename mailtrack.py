"""Open tracking for the job emails, through the TM Hub (the same idea as the hub's own mail tracker).

Each email gets an HTML copy of its text with a 1-pixel picture at <hub>/api/m/j/<id>.gif. The hub notes when a
mail app loads it; pull() fetches those times for our ids and stores them here. The id is random (20 hex), so
nobody can read or fake another mail's opens without it. Nothing about the mail itself leaves this PC.

    python mailtrack.py          pull the opens now and print the totals
"""
import html
import json
import re
import secrets
import sqlite3
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).parent
DB = ROOT / "applications.db"
KEEP_DAYS = 45                       # opens are fetched for mails sent this recently
TOO_SOON = 20                        # seconds after sending: a mail scanner, not a person


def _cfg():
    try:
        c = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")) or {}
    except Exception:
        c = {}
    t = c.get("tracking") or {}
    return {"on": t.get("enabled", True), "url": (t.get("url") or "https://tm-task-mailer.vercel.app").rstrip("/")}


def _db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS mail_track (id TEXT PRIMARY KEY, email TEXT, kind TEXT, made_at TEXT,
                   opens INTEGER DEFAULT 0, first_open TEXT, last_open TEXT, open_from TEXT, scanner INTEGER DEFAULT 0)""")
    con.execute("CREATE INDEX IF NOT EXISTS mail_track_email ON mail_track(lower(email))")
    return con


def _html(text, pixel):
    body = html.escape(text).replace("\n", "<br>\n")
    body = re.sub(r"(https?://[^\s<]+)", r'<a href="\1">\1</a>', body)
    return (f'<!DOCTYPE html><html><body><div style="font-family:Arial,sans-serif;font-size:14px;line-height:1.5;'
            f'color:#222">{body}</div>{pixel}</body></html>')


def tag(msg, to, kind="first"):
    """Call right after msg.set_content(text) and before attachments: adds the tracked HTML copy.
    Never stops a send: on any problem the mail simply goes as plain text."""
    try:
        c = _cfg()
        if not c["on"]:
            return ""
        text = msg.get_content()
        tid = datetime.now().strftime("%Y%m%d") + secrets.token_hex(10)
        pixel = (f'<img src="{c["url"]}/api/m/j/{tid}.gif" width="1" height="1" alt="" '
                 f'style="display:block;width:1px;height:1px;border:0">')
        msg.add_alternative(_html(text, pixel), subtype="html")
        with _db() as con:
            con.execute("INSERT INTO mail_track (id, email, kind, made_at) VALUES (?,?,?,?)",
                        (tid, (to or "").lower(), kind, datetime.now().isoformat(timespec="seconds")))
        return tid
    except Exception:
        return ""


def pull():
    """Fetch the opens of recent mails from the hub. Returns how many mails have at least one open."""
    c = _cfg()
    con = _db()
    since = (datetime.now() - timedelta(days=KEEP_DAYS)).isoformat()
    rows = {r["id"]: dict(r) for r in con.execute("SELECT * FROM mail_track WHERE made_at > ?", (since,))}
    ids = list(rows)
    for i in range(0, len(ids), 60):
        part = ids[i:i + 60]
        req = urllib.request.Request(c["url"] + "/api/m/j-opens?ids=" + ",".join(part), headers={"User-Agent": "job-tool"})
        with urllib.request.urlopen(req, timeout=60) as r:
            got = json.loads(r.read().decode()).get("opens") or {}
        for tid, hits in got.items():
            if tid not in rows:
                continue
            made = datetime.fromisoformat(rows[tid]["made_at"])
            real, scan = [], 0
            for h in hits:
                at = datetime.fromisoformat(h["at"].replace("Z", "+00:00")).astimezone().replace(tzinfo=None)
                if h.get("auto") or (at - made).total_seconds() < TOO_SOON:
                    scan += 1
                else:
                    real.append((at.isoformat(timespec="seconds"), h.get("from") or ""))
            real.sort()
            con.execute("UPDATE mail_track SET opens=?, first_open=?, last_open=?, open_from=?, scanner=? WHERE id=?",
                        (len(real), real[0][0] if real else None, real[-1][0] if real else None,
                         real[-1][1] if real else None, scan, tid))
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM mail_track WHERE opens > 0").fetchone()[0]
    con.close()
    return n


def by_email():
    """{email: {'opens', 'first', 'last', 'from', 'fu_opens'}} over all tracked mails to that address."""
    con = _db()
    out = {}
    for r in con.execute("SELECT * FROM mail_track ORDER BY made_at"):
        e = out.setdefault(r["email"], {"tracked": 0, "opens": 0, "first": "", "last": "", "from": "", "fu_opens": 0})
        e["tracked"] += 1
        e["opens"] += r["opens"] or 0
        if r["kind"] == "followup":
            e["fu_opens"] += r["opens"] or 0
        if r["first_open"] and (not e["first"] or r["first_open"] < e["first"]):
            e["first"] = r["first_open"]
        if r["last_open"] and r["last_open"] > e["last"]:
            e["last"], e["from"] = r["last_open"], r["open_from"] or ""
    con.close()
    return out


if __name__ == "__main__":
    print("mails opened:", pull())
