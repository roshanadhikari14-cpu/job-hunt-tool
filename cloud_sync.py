"""Keeps the online portal (Vercel) up to date through the Oracle database. Run by n8n.

  python cloud_sync.py           full sync: website buttons -> PC, then pages and tables -> Oracle  (every 10 min)
  python cloud_sync.py actions   only the buttons pressed on the website                            (every 2 min)

The work itself (searching, writing, sending, Gmail) stays on this PC: it needs the logged-in LinkedIn browser and
Gmail. The website reads what this sync puts in Oracle:
  JH_PAGES     ready-made page data (gzip, in parts), so every page opens with one quick query
  JH_FILES     report PDFs
  JH_CONTACTS  the contact database (searched on the website with SQL)
  JH_JOBS      jobs found      JH_SENT  every email sent, with opens and replies      JH_REPLIES  reply actions
  JH_ACTIONS   buttons pressed on the website, waiting for this PC
"""
import base64
import gzip
import hashlib
import json
import sqlite3
import sys
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
import oracle_backup as ob  # noqa: E402  (Oracle sign-in and the sql() helper)

DB = ROOT / "applications.db"
LOCAL = "http://127.0.0.1:8765"
STATE = ROOT / "logs" / "cloud_sync_state.json"
LOG = ROOT / "logs" / "cloud_sync.log"
PART = 900 * 1024
# buttons the website may press; everything else (sending, editing emails) stays on the PC
ALLOWED = {"/api/auto/done", "/api/auto/watchlist/save", "/api/auto/report", "/api/auto/fresh", "/api/auto/alerts",
           "/api/auto/watchlist", "/api/auto/refresh", "/api/auto/act", "/api/auto/fix", "/api/mark", "/api/outcome"}

TABLES = {
    "jh_contacts": (["email"], [("email", 320), ("name", 300), ("company", 300), ("title", 500), ("location", 200),
                    ("linkedin", 400), ("reader", 40), ("sector", 40), ("state", 30), ("reason", 1000), ("opening", 500),
                    ("role", 300), ("subject", 500), ("body", 0), ("sent_at", 30), ("error", 1000), ("reply_at", 30),
                    ("reply_text", 0), ("auto_reply", -1), ("researched_at", 30), ("score", -1), ("resume", 300)]),
    "jh_jobs": (["portal", "job_id"], [("portal", 40), ("job_id", 300), ("title", 500), ("company", 300), ("location", 300),
                ("salary", 200), ("url", 1000), ("first_seen", 30), ("last_seen", 30)]),
    "jh_sent": (["email", "sent_at"], [("email", 320), ("sent_at", 30), ("name", 300), ("company", 300), ("role", 500),
                ("subject", 500), ("src", 40), ("status", 30), ("opened", 20), ("opens", -1), ("reply_kind", 30),
                ("reply_at", 30), ("reply_text", 0)]),
    "jh_replies": (["email"], [("email", 320), ("reply_at", 30), ("kind", 30), ("summary", 1000), ("next_step", 1000),
                   ("interview", -1), ("draft", 0), ("drafted_at", 30), ("done", -1)]),
}


def log(line):
    LOG.parent.mkdir(exist_ok=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")


def coltype(n):
    return "CLOB" if n == 0 else "NUMBER" if n < 0 else f"VARCHAR2({n})"


def prepare():
    ob.sql("CREATE TABLE IF NOT EXISTS jh_pages (name VARCHAR2(300), part NUMBER, parts NUMBER, sha VARCHAR2(64), "
           "updated VARCHAR2(30), data CLOB, PRIMARY KEY (name, part))")
    ob.sql("CREATE TABLE IF NOT EXISTS jh_files (name VARCHAR2(300), part NUMBER, parts NUMBER, updated VARCHAR2(30), "
           "data CLOB, PRIMARY KEY (name, part))")
    ob.sql("CREATE TABLE IF NOT EXISTS jh_actions (id VARCHAR2(60) PRIMARY KEY, at VARCHAR2(30), path VARCHAR2(200), "
           "body CLOB, done_at VARCHAR2(30), result CLOB)")
    for t, (key, cols) in TABLES.items():
        ob.sql(f"CREATE TABLE IF NOT EXISTS {t} ({', '.join(f'{c} {coltype(n)}' for c, n in cols)}, "
               f"synced_at VARCHAR2(30), PRIMARY KEY ({', '.join(key)}))")


def state():
    try:
        return json.loads(STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(s):
    STATE.write_text(json.dumps(s), encoding="utf-8")


def local(path, body=None, timeout=600):
    req = urllib.request.Request(LOCAL + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="GET" if body is None else "POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    return raw


# ---------- website buttons -> PC ----------
def actions():
    rows = ob.sql("SELECT id, path, body FROM jh_actions WHERE done_at IS NULL ORDER BY at")
    done = 0
    for r in rows:
        path, result = r["path"], ""
        try:
            if path not in ALLOWED:
                result = "not allowed online"
            else:
                result = local(path, json.loads(r.get("body") or "{}"), timeout=1200).decode("utf-8", "replace")[:3000]
        except Exception as e:
            result = "error: " + str(e)[:300]
        ob.sql("UPDATE jh_actions SET done_at=:d, result=:r WHERE id=:i",
               [ob.bind("d", datetime.now().isoformat(timespec="seconds")), ob.bind("r", result, "CLOB"), ob.bind("i", r["id"])])
        log(f"action {path}: {result[:120]}")
        done += 1
    return done


# ---------- pages ----------
def put_blob(table, name, raw, st, extra_sha=True):
    sha = hashlib.sha256(raw).hexdigest()
    if st.get(table + ":" + name) == sha:
        return False
    text = base64.b64encode(gzip.compress(raw, 6)).decode()
    parts = [text[i:i + PART] for i in range(0, len(text), PART)] or [""]
    now = datetime.now().isoformat(timespec="seconds")
    ob.sql(f"DELETE FROM {table} WHERE name=:n", [ob.bind("n", name)])
    for i, p in enumerate(parts):
        if table == "jh_pages":
            ob.sql("INSERT INTO jh_pages (name, part, parts, sha, updated, data) VALUES (:n, :p, :c, :s, :u, :d)",
                   [ob.bind("n", name), ob.bind("p", i, "NUMBER"), ob.bind("c", len(parts), "NUMBER"), ob.bind("s", sha),
                    ob.bind("u", now), ob.bind("d", p, "CLOB")])
        else:
            ob.sql("INSERT INTO jh_files (name, part, parts, updated, data) VALUES (:n, :p, :c, :u, :d)",
                   [ob.bind("n", name), ob.bind("p", i, "NUMBER"), ob.bind("c", len(parts), "NUMBER"), ob.bind("u", now),
                    ob.bind("d", p, "CLOB")])
    st[table + ":" + name] = sha
    return True


def dashboard_data():
    """The dashboard's data, trimmed for the web: jobs seen in the last 30 days, or ones you acted on."""
    html = local("/").decode("utf-8")
    s = html.index("const DATA = ") + 13
    e = html.index(";\n", s)
    d = json.loads(html[s:e].replace("<\\/", "</"))
    cut = (datetime.now() - timedelta(days=30)).isoformat()
    d["jobs"] = [j for j in d["jobs"] if (j.get("last_seen") or "") >= cut or j.get("status") == "applied"
                 or j.get("marked_at") or j.get("outcome")]
    d["online"] = True
    d["synced_at"] = datetime.now().isoformat(timespec="seconds")
    return json.dumps(d, ensure_ascii=False).replace("</", "<\\/").encode()


PAGES = [("report", "/api/report"), ("research", "/api/research"), ("dbc", "/api/dbc"), ("mail", "/api/mail"),
         ("run", "/api/run"), ("auto_health", "/api/auto/health"), ("auto_runs", "/api/auto/runs"),
         ("auto_actions", "/api/auto/actions"), ("auto_extra", "/api/auto/extra"), ("campus", "/api/campus")]
POST_TABS = ["all", "ready", "manual", "sent", "replied", "bounced", "skipped"]


def pages(st):
    changed = 0
    changed += put_blob("jh_pages", "template", (ROOT / "dashboard_template.html").read_bytes(), st)
    changed += put_blob("jh_pages", "dashboard", dashboard_data(), st)
    for name, path in PAGES:
        try:
            changed += put_blob("jh_pages", name, local(path), st)
        except Exception as e:
            log(f"page {name}: {e}")
    for tab in POST_TABS:
        for page in range(3):
            try:
                raw = local(f"/api/posts?tab={tab}&page={page}")
            except Exception:
                break
            changed += put_blob("jh_pages", f"posts:{tab}:{page}", raw, st)
            if len((json.loads(raw).get("list") or {}).get("rows") or []) < 50:
                break
    rep = ROOT / "logs" / "reports"
    for f in sorted(rep.glob("*.pdf"))[-40:] if rep.exists() else []:
        changed += put_blob("jh_files", f.name, f.read_bytes(), st)
    return changed


# ---------- tables ----------
def rows_for(table):
    con = sqlite3.connect(DB, timeout=60)
    con.row_factory = sqlite3.Row
    try:
        if table == "jh_contacts":
            import dbcontacts as d
            out = []
            for r in con.execute("SELECT email,name,company,title,location,linkedin,reader,sector,state,reason,opening,role,"
                                 "resume_key,subject,body,sent_at,error,reply_at,reply_text,auto_reply,researched_at,score FROM dbc"):
                r = dict(r)
                p = d.personal_paths(r)["pdf"] if r.pop("resume_key") else None
                r["resume"] = p.name if p and p.exists() else ""
                out.append(r)
            return out
        if table == "jh_jobs":
            return [dict(r) for r in con.execute("SELECT portal,job_id,title,company,location,salary,url,first_seen,last_seen FROM jobs")]
        if table == "jh_replies":
            return [dict(r) for r in con.execute("SELECT email,reply_at,kind,summary,next_step,interview,draft,drafted_at,done FROM reply_actions")]
    finally:
        con.close()
    if table == "jh_sent":
        import report
        return [{"email": r["email"], "sent_at": f'{r["day"]}T{r["time"]}', "name": r["name"], "company": r["company"],
                 "role": r["role"], "subject": r["subject"], "src": r["src"], "status": r["status"], "opened": r["open"],
                 "opens": r["opens"], "reply_kind": r["kind"], "reply_at": r["reply_at"], "reply_text": r["reply_text"]}
                for r in report.data()["rows"]]


def upsert(table, rows):
    key, cols = TABLES[table]
    names = [c for c, _ in cols]
    jt = ", ".join(f"{c} {'CLOB' if n == 0 else 'NUMBER' if n < 0 else f'VARCHAR2({n})'} PATH '$.{c}'" for c, n in cols)
    sets = ", ".join(f"t.{c}=s.{c}" for c in names if c not in key) + ", t.synced_at=s.synced_at"
    stmt = (f"MERGE INTO {table} t USING (SELECT j.*, :now synced_at FROM JSON_TABLE(:j, '$[*]' COLUMNS ({jt})) j) s "
            f"ON ({' AND '.join(f't.{k}=s.{k}' for k in key)}) WHEN MATCHED THEN UPDATE SET {sets} "
            f"WHEN NOT MATCHED THEN INSERT ({', '.join(names)}, synced_at) VALUES ({', '.join('s.' + c for c in names)}, s.synced_at)")
    now = datetime.now().isoformat(timespec="seconds")
    batch, size = [], 0
    for r in rows:
        clean = {}
        for c, n in cols:
            v = r.get(c)
            if n > 0 and v is not None:
                v = str(v)[: n // 2]                     # characters, leaving room for multi-byte text
            clean[c] = v
        batch.append(clean)
        size += len(json.dumps(clean, ensure_ascii=False))
        if size > 1_200_000:
            ob.sql(stmt, [ob.bind("now", now), ob.bind("j", json.dumps(batch, ensure_ascii=False), "CLOB")])
            batch, size = [], 0
    if batch:
        ob.sql(stmt, [ob.bind("now", now), ob.bind("j", json.dumps(batch, ensure_ascii=False), "CLOB")])


def tables(st):
    out = {}
    for t, (key, _) in TABLES.items():
        h = st.setdefault("rows:" + t, {})
        changed = []
        for r in rows_for(t) or []:
            k = "|".join(str(r.get(x)) for x in key)
            sig = hashlib.md5(json.dumps(r, sort_keys=True, default=str).encode()).hexdigest()[:12]
            if h.get(k) != sig:
                changed.append(r)
                h[k] = sig
        if changed:
            upsert(t, changed)
        out[t] = len(changed)
        save_state(st)
    return out


def full():
    prepare()
    a = actions()
    st = state()
    p = pages(st)
    save_state(st)
    t = tables(st)
    log(f"sync: {a} actions, {p} pages updated, rows {t}")
    return {"actions": a, "pages_updated": p, "rows": t}


if __name__ == "__main__":
    if sys.stdout:
        sys.stdout.reconfigure(encoding="utf-8")
    what = (sys.argv[1:] or ["full"])[0]
    print(json.dumps(actions() if what == "actions" else full(), indent=1))
