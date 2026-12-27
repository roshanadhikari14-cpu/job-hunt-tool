"""Dream-company watchlist (n8n, every morning): for each company in watchlist.txt
  - new openings on its own careers board (Greenhouse, Lever, Ashby, SmartRecruiters, Workable; found once and kept),
  - this week's news (Google News RSS) that hints at hiring: funding, expansion, a new office or India launch,
and each lead is shown with the contacts you already have there. Nothing is sent.

    python watchlist.py
"""
import hashlib
import html
import json
import re
import sqlite3
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB = ROOT / "applications.db"
LIST = ROOT / "watchlist.txt"
SEED = """# One company per line. Edit here or on the portal (Automation tab). Past employers are skipped.
upGrad
PhysicsWallah
Unacademy
Eruditus
Emeritus
Simplilearn
Great Learning
Scaler
Newton School
Coursera
Duolingo
Teachmint
LEAD School
Classplus
Leverage Edu
Vedantu
Pearson
Kaplan
Sunstone
Harappa
Azim Premji Foundation
Central Square Foundation
Pratham
Razorpay
Zoho
"""
ROLE = re.compile(r"partner|program|operations|ops\b|chief of staff|founder'?s office|strategy|alliances|"
                  r"university|academic|customer success|account manag|business development|analyst|analytics|"
                  r"growth|expansion|community|outreach|admissions", re.I)
SENIOR_BAD = re.compile(r"\bintern\b|trainee|junior|associate i\b|engineer|developer|scientist|designer", re.I)
PLACE = re.compile(r"india|bengaluru|bangalore|remote|anywhere|apac|asia|delhi|gurgaon|gurugram|mumbai|hyderabad|pune|noida", re.I)

NEWS_SYSTEM = """You read news headlines about companies for a job seeker in program management, partnerships and
operations (education/edtech, Bengaluru or remote). For each headline say if it suggests the company will hire in
India soon (funding raised, expansion, new office, new product line, India launch, big partnership) and why, in
under 15 words. Layoffs, losses or shutdowns mean no."""
NEWS_SCHEMA = {"type": "object", "properties": {"items": {"type": "array", "items": {"type": "object", "properties": {
    "n": {"type": "integer"}, "hiring": {"type": "boolean"}, "why": {"type": "string"}}, "required": ["n", "hiring", "why"]}}},
    "required": ["items"]}


def db():
    con = sqlite3.connect(DB, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS watch_leads (key TEXT PRIMARY KEY, company TEXT, kind TEXT, title TEXT,
                   url TEXT, found_at TEXT, why TEXT, hiring INTEGER)""")
    con.execute("CREATE TABLE IF NOT EXISTS watch_seen (key TEXT PRIMARY KEY)")
    return con


def companies():
    if not LIST.exists():
        LIST.write_text(SEED, encoding="utf-8")
    import dbcontacts as d
    out = []
    for line in LIST.read_text(encoding="utf-8").splitlines():
        c = line.split("#")[0].strip()
        if c and not d.NEVER.search(c):
            out.append(c)
    return list(dict.fromkeys(out))


def save_list(text):
    LIST.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
    return companies()


def _board(con, company):
    import careers
    from tracker import company_key
    ck = company_key(company)
    careers.db().close()
    r = con.execute("SELECT ats, slug, checked_at FROM career_boards WHERE ckey=?", (ck,)).fetchone()
    if r and r["checked_at"]:
        return r["ats"], r["slug"]
    ats, slug, n = careers.discover(company, ck)
    con.execute("INSERT OR REPLACE INTO career_boards (ckey, company, ats, slug, jobs, checked_at) VALUES (?,?,?,?,?,?)",
                (ck, company, ats, slug, n, datetime.now().isoformat(timespec="seconds")))
    con.commit()
    return ats, slug


def _news(company):
    q = urllib.parse.quote(f'"{company}" (funding OR raises OR expansion OR hiring OR launches OR "new office") when:7d')
    req = urllib.request.Request(f"https://news.google.com/rss/search?q={q}&hl=en-IN&gl=IN&ceid=IN:en",
                                 headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        root = ET.fromstring(r.read())
    return [(html.unescape(i.findtext("title") or ""), i.findtext("link") or "") for i in root.iter("item")][:4]


def contacts(con, company):
    from tracker import company_key
    return con.execute("SELECT COUNT(*) FROM dbc WHERE ckey=? AND COALESCE(state,'') NOT IN ('skipped')",
                       (company_key(company),)).fetchone()[0]


def run():
    import careers
    import mailer
    con = db()
    now = datetime.now().isoformat(timespec="seconds")
    openings, heads = 0, []
    for c in companies():
        try:
            ats, slug = _board(con, c)
            for jid, title, loc, url, posted, _ in (careers.jobs_of(ats, slug) or []) if ats else []:
                key = hashlib.md5(f"{c}|{jid}".encode()).hexdigest()[:16]
                if con.execute("SELECT 1 FROM watch_seen WHERE key=?", (key,)).fetchone():
                    continue
                con.execute("INSERT INTO watch_seen VALUES (?)", (key,))
                if ROLE.search(title) and not SENIOR_BAD.search(title) and (not loc or PLACE.search(loc)):
                    con.execute("INSERT OR IGNORE INTO watch_leads VALUES (?,?,?,?,?,?,?,?)",
                                (key, c, "opening", f"{title} ({loc})" if loc else title, url, now, "", 1))
                    openings += 1
        except Exception as e:
            print("board", c, e)
        try:
            taken = 0
            for t, link in _news(c):
                key = hashlib.md5(t.encode()).hexdigest()[:16]
                if c.lower() not in t.lower() or taken >= 2:      # about this company, at most 2 stories a day
                    continue
                if not con.execute("SELECT 1 FROM watch_seen WHERE key=?", (key,)).fetchone():
                    heads.append((key, c, t, link))
                    taken += 1
        except Exception as e:
            print("news", c, e)
    con.commit()
    news = 0
    for i in range(0, len(heads), 25):
        part = heads[i:i + 25]
        try:
            out = mailer._claude("\n".join(f"{n}. [{c}] {t}" for n, (_, c, t, _) in enumerate(part)), NEWS_SYSTEM, NEWS_SCHEMA, "sonnet")
        except Exception as e:
            print("news judge", e)
            continue
        for it in out.get("items") or []:
            if not (0 <= it["n"] < len(part)):
                continue
            key, c, t, link = part[it["n"]]
            con.execute("INSERT OR IGNORE INTO watch_seen VALUES (?)", (key,))
            if it["hiring"] and not con.execute("SELECT 1 FROM watch_leads WHERE company=? AND kind='news' AND substr(found_at,1,10)=?",
                                                (c, now[:10])).fetchone():
                con.execute("INSERT OR IGNORE INTO watch_leads VALUES (?,?,?,?,?,?,?,?)", (key, c, "news", t, link, now, it["why"], 1))
                news += 1
        con.commit()
    con.close()
    return {"companies": len(companies()), "new_openings": openings, "hiring_news": news}


def listing(limit=60):
    con = db()
    rows = [dict(r) for r in con.execute("SELECT * FROM watch_leads ORDER BY found_at DESC LIMIT ?", (limit,))]
    for r in rows:
        r["contacts"] = contacts(con, r["company"])
    con.close()
    return {"companies": companies(), "list_text": LIST.read_text(encoding="utf-8") if LIST.exists() else SEED, "leads": rows}


if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
    print(json.dumps(run(), indent=1))
