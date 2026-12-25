"""Daily copy of applications.db to the free Oracle database (the same one the TM Hub uses).

The job-hunt app keeps working on this laptop as before; this only keeps a safe copy online.
  backup:   .venv\\Scripts\\python oracle_backup.py
  list:     .venv\\Scripts\\python oracle_backup.py --list
  restore:  .venv\\Scripts\\python oracle_backup.py --restore [YYYY-MM-DD]
            (writes restored-applications-<day>.db next to this file; the live applications.db is never touched)

Oracle sign-in is read from C:\\Users\\MY PC\\Lighthouse\\oracle.env (ORACLE_ORDS_URL, ORACLE_USER, ORACLE_PASSWORD).
The last KEEP_DAYS daily copies are kept in Oracle; older ones are removed.
"""
import base64
import datetime
import gzip
import hashlib
import json
import os
import sqlite3
import sys
import tempfile
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "applications.db")
ENV_FILE = os.environ.get("ORACLE_ENV", r"C:\Users\MY PC\Lighthouse\oracle.env")
LOG = os.path.join(HERE, "logs", "oracle-backup.log")
KEEP_DAYS = 7
PART = 512 * 1024  # characters of base64 per row (Oracle's web endpoint drops very large requests)


def log(line):
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    stamp = datetime.datetime.now().strftime("%d/%m/%Y %H:%M:%S")
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(f"{stamp}  {line}\n")
    print(line)


def settings():
    env = {}
    with open(ENV_FILE, encoding="utf-8") as f:
        for line in f:
            if "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip()
    url = env.get("ORACLE_ORDS_URL", "").rstrip("/")
    user = env.get("ORACLE_USER", "ADMIN") or "ADMIN"
    if not url or not env.get("ORACLE_PASSWORD"):
        raise SystemExit("Oracle settings are incomplete in " + ENV_FILE)
    return url, user, env["ORACLE_PASSWORD"]


URL, USER, PASSWORD = settings()
ENDPOINT = f"{URL}/ords/{USER.lower()}/_/sql"
AUTH = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()


def sql(statement, binds=()):
    body = json.dumps({"statementText": statement, "binds": list(binds)}).encode()
    req = urllib.request.Request(ENDPOINT, data=body, method="POST",
                                 headers={"Authorization": AUTH, "Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=180) as res:
                j = json.load(res)
            break
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"Oracle HTTP {e.code}: {e.read()[:200]!r}") from None
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)
    items = j.get("items", [])
    for it in items:
        if it.get("errorCode") or it.get("errorMessage"):
            raise RuntimeError("Oracle: " + str(it.get("errorMessage") or it.get("errorDetails") or f"error {it.get('errorCode')}"))
    return (items[0].get("resultSet", {}).get("items", []) if items else [])


def bind(name, value, kind="VARCHAR2"):
    return {"name": name, "data_type": kind, "value": value}


def prepare():
    sql("CREATE TABLE IF NOT EXISTS jobhunt_backup ("
        "day VARCHAR2(10), part NUMBER, parts NUMBER, sha256 VARCHAR2(64), bytes NUMBER, "
        "taken_at VARCHAR2(30), data CLOB, PRIMARY KEY (day, part))")


def backup():
    prepare()
    day = datetime.date.today().isoformat()
    # a consistent copy even while the app is writing
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False).name
    try:
        src = sqlite3.connect(DB)
        dst = sqlite3.connect(tmp)
        src.backup(dst)
        dst.close()
        src.close()
        with open(tmp, "rb") as f:
            raw = f.read()
    finally:
        os.remove(tmp)
    sha = hashlib.sha256(raw).hexdigest()
    text = base64.b64encode(gzip.compress(raw, 6)).decode()
    chunks = [text[i:i + PART] for i in range(0, len(text), PART)]
    taken = datetime.datetime.now().isoformat(timespec="seconds")
    sql("DELETE FROM jobhunt_backup WHERE day = :d", [bind("d", day)])
    for n, chunk in enumerate(chunks):
        sql("INSERT INTO jobhunt_backup (day, part, parts, sha256, bytes, taken_at, data) "
            "VALUES (:d, :p, :n, :h, :b, :t, :c)",
            [bind("d", day), bind("p", n, "NUMBER"), bind("n", len(chunks), "NUMBER"), bind("h", sha),
             bind("b", len(raw), "NUMBER"), bind("t", taken), bind("c", chunk, "CLOB")])
    # check what Oracle holds before calling it saved
    got = sql("SELECT COUNT(*) AS n, SUM(DBMS_LOB.GETLENGTH(data)) AS len FROM jobhunt_backup WHERE day = :d",
              [bind("d", day)])[0]
    if int(got["n"]) != len(chunks) or int(got["len"]) != len(text):
        raise RuntimeError("the copy in Oracle is incomplete")
    old = sql("SELECT DISTINCT day FROM jobhunt_backup ORDER BY day DESC")
    for row in old[KEEP_DAYS:]:
        sql("DELETE FROM jobhunt_backup WHERE day = :d", [bind("d", row["day"])])
    log(f"saved {day}: {len(raw) / 1048576:.1f} MB database in {len(chunks)} parts "
        f"({len(text) / 1048576:.1f} MB packed); {min(len(old), KEEP_DAYS)} daily copies kept in Oracle")


def days():
    prepare()
    return sql("SELECT day, MAX(bytes) AS bytes, MAX(taken_at) AS taken_at, COUNT(*) AS parts "
               "FROM jobhunt_backup GROUP BY day ORDER BY day DESC")


def restore(day=None):
    have = days()
    if not have:
        raise SystemExit("No copies in Oracle yet.")
    day = day or have[0]["day"]
    rows = sql("SELECT part, parts, sha256, data FROM jobhunt_backup WHERE day = :d ORDER BY part",
               [bind("d", day)])
    if not rows or len(rows) != int(rows[0]["parts"]):
        raise SystemExit(f"The copy for {day} is missing or incomplete.")
    raw = gzip.decompress(base64.b64decode("".join(r["data"] for r in rows)))
    if hashlib.sha256(raw).hexdigest() != rows[0]["sha256"]:
        raise SystemExit("The restored file does not match the saved fingerprint.")
    out = os.path.join(HERE, f"restored-applications-{day}.db")
    with open(out, "wb") as f:
        f.write(raw)
    print(f"Restored {day} to {out} ({len(raw) / 1048576:.1f} MB, fingerprint matches).")


if __name__ == "__main__":
    try:
        if "--list" in sys.argv:
            for r in days():
                print(r["day"], f"{int(r['bytes']) / 1048576:.1f} MB", r["taken_at"], f"{r['parts']} parts")
        elif "--restore" in sys.argv:
            i = sys.argv.index("--restore")
            restore(sys.argv[i + 1] if len(sys.argv) > i + 1 else None)
        else:
            backup()
    except SystemExit:
        raise
    except Exception as e:
        log(f"FAILED: {e}")
        sys.exit(1)
