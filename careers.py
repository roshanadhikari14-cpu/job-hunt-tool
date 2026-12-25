"""Company career portals: new openings straight from the companies in your contact database.

Big employers post on their own careers page before (or instead of) job boards. Most of those pages run on an
applicant-tracking system with a public job-board feed meant for embedding: Greenhouse, Lever, Ashby,
SmartRecruiters, Workable. For each company with contacts in the database (biggest first) this finds which
feed it uses (once; the answer is kept in `career_boards`), then reads its open jobs every day.

Matching jobs in India or remote go into the `jobs` table as portal "careers", with the description. Then:
  - the database mailer writes first to your contacts at that company, naming the opening (from 4 Jan);
  - a description that prints an email becomes a lead like a LinkedIn post (postjobs.from_jds);
  - the dashboard's Research page lists every opening with the number of contacts you have there, so you can
    ask one of them for a referral or apply yourself.
Nothing here sends an email.
  python careers.py              daily: look up up to 400 new companies, then read every known feed
  python careers.py --report     print what was found
"""
import json
import logging
import re
import sqlite3
import sys
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import yaml

ROOT = Path(__file__).parent
DB = ROOT / "applications.db"
log = logging.getLogger("careers")
NEW_PER_DAY = 400
UA = {"User-Agent": "Mozilla/5.0 (job-search tool; reads public job-board feeds)", "Accept": "application/json"}
INDIA = re.compile(r"india|bengaluru|bangalore|dehradun|delhi|gurgaon|gurugram|noida|mumbai|pune|hyderabad|chennai|"
                   r"kolkata|ahmedabad|jaipur|chandigarh|kochi|remote|anywhere|work from home|\bwfh\b", re.I)
ABROAD_REMOTE = re.compile(r"remote\W*(us|usa|united states|uk|canada|europe|emea|latam|germany|australia)", re.I)

FEEDS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{s}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{s}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{s}",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/{s}/postings?limit=100",
    "workable": "https://apply.workable.com/api/v1/widget/accounts/{s}",
}


def db():
    con = sqlite3.connect(DB, timeout=60)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS career_boards (
        ckey TEXT PRIMARY KEY, company TEXT, ats TEXT, slug TEXT, jobs INTEGER, checked_at TEXT)""")
    return con


def get_json(url):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=20) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, ValueError, TimeoutError, OSError):
        return None


def slugs(name):
    base = re.sub(r"\b(private|pvt|limited|ltd|inc|llp|llc|technologies|technology|solutions|india|services|"
                  r"software|labs|group|corporation|corp|co)\b\.?", " ", name.lower())
    words = re.findall(r"[a-z0-9]+", base) or re.findall(r"[a-z0-9]+", name.lower())
    out = ["".join(words), "-".join(words), words[0] if words else ""]
    full = re.findall(r"[a-z0-9]+", name.lower())
    out += ["".join(full), "-".join(full)]
    return [s for s in dict.fromkeys(out) if len(s) >= 3]


def jobs_of(ats, slug):
    """[(id, title, location, url, posted, description)] from one feed, or None if the feed does not exist."""
    d = get_json(FEEDS[ats].format(s=slug))
    if d is None:
        return None
    out = []
    if ats == "greenhouse" and isinstance(d, dict) and "jobs" in d:
        for j in d["jobs"]:
            out.append((j["id"], j["title"], (j.get("location") or {}).get("name", ""), j.get("absolute_url", ""),
                        (j.get("updated_at") or "")[:10], re.sub(r"<[^>]+>", " ", _unescape(j.get("content") or ""))))
    elif ats == "lever" and isinstance(d, list):
        for j in d:
            c = j.get("categories") or {}
            out.append((j["id"], j.get("text", ""), c.get("location", "") or ", ".join(c.get("allLocations") or []),
                        j.get("hostedUrl", ""), "", j.get("descriptionPlain", "") + "\n" + j.get("additionalPlain", "")))
    elif ats == "ashby" and isinstance(d, dict) and "jobs" in d:
        for j in d["jobs"]:
            loc = j.get("location", "") + (" (Remote)" if j.get("isRemote") else "")
            out.append((j.get("id"), j.get("title", ""), loc, j.get("jobUrl", ""), (j.get("publishedAt") or "")[:10],
                        j.get("descriptionPlain", "")))
    elif ats == "smartrecruiters" and isinstance(d, dict) and d.get("totalFound"):
        for j in d.get("content", []):
            l = j.get("location") or {}
            out.append((j["id"], j.get("name", ""), ", ".join(x for x in (l.get("city"), l.get("country")) if x)
                        + (" (Remote)" if l.get("remote") else ""),
                        f"https://jobs.smartrecruiters.com/{slug}/{j['id']}", (j.get("releasedDate") or "")[:10], ""))
    elif ats == "workable" and isinstance(d, dict) and d.get("jobs") is not None:
        for j in d["jobs"]:
            out.append((j.get("shortcode"), j.get("title", ""), ", ".join(x for x in (j.get("city"), j.get("country")) if x)
                        + (" (Remote)" if j.get("telecommuting") else ""), j.get("url", ""),
                        (j.get("published_on") or "")[:10], ""))
    else:
        return None
    return out


def _unescape(s):
    import html
    return html.unescape(s)


def board_name(ats, slug):
    """The employer name the feed itself gives, where it gives one ('' when it does not)."""
    if ats == "greenhouse":
        return (get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}") or {}).get("name", "")
    if ats == "workable":
        return (get_json(FEEDS[ats].format(s=slug)) or {}).get("name", "")
    if ats == "smartrecruiters":
        c = ((get_json(FEEDS[ats].format(s=slug)) or {}).get("content") or [{}])[0].get("company") or {}
        return c.get("name", "")
    return ""


def same_company(company, name):
    key = lambda x: set(re.findall(r"[a-z0-9]{3,}", re.sub(r"\b(private|pvt|limited|ltd|inc|india|technologies|"
                                                          r"corporation|corp|group|the|of|and)\b", " ", x.lower())))
    a, b = key(company), key(name)
    return bool(a and b and len(a & b) >= min(2, len(a)))      # 'Newton School of Technology' is not 'Newton'


def discover(company, ckey):
    """Which feed this company uses. A feed is only taken when its own name matches the company, or (feeds that
    give no name) when the address is the company's whole name, so 'Union Bank of India' never gets 'union'."""
    sig = re.findall(r"[a-z0-9]+", re.sub(r"\b(private|pvt|limited|ltd|inc|llp|llc|india|co)\b\.?", " ", company.lower()))
    for slug in slugs(company):
        whole = slug.replace("-", "") == "".join(sig)
        for ats in FEEDS:
            jobs = jobs_of(ats, slug)
            if not jobs:                              # an empty board could be anyone's: needs at least one job
                continue
            name = board_name(ats, slug)
            if (name and same_company(company, name)) or (not name and whole and ats in ("lever", "ashby")):
                return ats, slug, len(jobs)
    return "", "", 0


def companies(limit):
    """Companies with the most contacts in the database (not past employers), not looked up yet."""
    import dbcontacts as dbc
    con = db()
    done = {r[0] for r in con.execute("SELECT ckey FROM career_boards")}
    rows = con.execute("""SELECT ckey, company, COUNT(*) n FROM dbc WHERE COALESCE(ckey,'')!='' AND state IN ('pool','ready')
                          GROUP BY ckey ORDER BY n DESC""").fetchall()
    con.close()
    return [(r["company"], r["ckey"]) for r in rows if r["ckey"] not in done and not dbc.NEVER.search(r["company"] or "")][:limit]


def run(new=NEW_PER_DAY):
    from tracker import Tracker
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    words = [w.lower() for w in (cfg["search"].get("title_must_include") or []) + (cfg["search"].get("keywords") or [])]
    todo = companies(new)
    log.info("looking up the careers feed of %d companies", len(todo))
    with ThreadPoolExecutor(8) as ex:
        found = list(ex.map(lambda c: (c, discover(*c)), todo))
    con = db()
    now = datetime.now().isoformat(timespec="seconds")
    for (company, ckey), (ats, slug, n) in found:
        con.execute("INSERT OR REPLACE INTO career_boards VALUES (?,?,?,?,?,?)", (ckey, company, ats, slug, n, now))
    con.commit()
    boards = [dict(r) for r in con.execute("SELECT * FROM career_boards WHERE ats!=''")]
    con.close()
    log.info("%d companies have a readable careers feed", len(boards))
    t, added, matched = Tracker(DB), 0, 0
    with ThreadPoolExecutor(8) as ex:
        feeds = list(ex.map(lambda b: (b, jobs_of(b["ats"], b["slug"]) or []), boards))
    for b, jobs in feeds:
        for jid, title, loc, url, posted, desc in jobs:
            if not title or not any(w in title.lower() for w in words):
                continue
            if not INDIA.search(loc or "") or ABROAD_REMOTE.search(loc or ""):
                continue
            matched += 1
            job_id = f"{b['ats']}-{b['slug']}-{jid}"
            if t.job("careers", job_id):
                continue
            t.save_job("careers", job_id, title, b["company"], url, location=loc,
                       posted=f"posted {posted}" if posted else "")
            if desc and desc.strip():
                t.save_jd("careers", job_id, desc.strip()[:12000])
            added += 1
    t.db.commit()
    log.info("careers pages: %d matching openings in India/remote, %d new", matched, added)
    return added


def data():
    """For the dashboard: openings from careers pages (last 30 days) with how many contacts you have there."""
    con = db()
    since = (datetime.now() - timedelta(days=30)).isoformat()
    rows = [dict(r) for r in con.execute(
        """SELECT j.title, j.company, j.location, j.posted, j.url, j.first_seen,
                  (SELECT COUNT(*) FROM dbc d WHERE d.company=j.company AND d.state IN ('pool','ready')) contacts,
                  (SELECT COUNT(*) FROM dbc d WHERE d.company=j.company AND d.sent_at IS NOT NULL) emailed
           FROM jobs j WHERE j.portal='careers' AND j.first_seen > ? ORDER BY j.first_seen DESC LIMIT 500""", (since,))]
    boards = con.execute("SELECT COUNT(*), SUM(ats!='') FROM career_boards").fetchone()
    con.close()
    return {"rows": rows, "checked": boards[0] or 0, "with_feed": boards[1] or 0}


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")
    if "--report" in sys.argv:
        d = data()
        print(f"companies checked: {d['checked']}, with a feed: {d['with_feed']}, openings (30 days): {len(d['rows'])}")
        for r in d["rows"][:30]:
            print(f"  {r['company']}: {r['title']} ({r['location']}) - contacts {r['contacts']}")
    else:
        run(int(sys.argv[1]) if len(sys.argv) > 1 else NEW_PER_DAY)
