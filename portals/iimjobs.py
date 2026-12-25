"""IIMjobs (iimjobs.com): collects matching openings for the dashboard. You apply to these yourself.

Reads the public search pages (no login), per keyword and city (IIMjobs' ?loc= filter), the same way a visitor sees them.
Every opening passes the usual title filters; location and age limits come from portals.iimjobs.
"""
import logging
import random
import re
from urllib.parse import quote

from portals.base import BasePortal

log = logging.getLogger("iimjobs")
BASE = "https://www.iimjobs.com"
CARD_JS = r"""els => els.map(e => {
  const a = e.querySelector("a[href*='/j/']");
  return a ? {href: a.href, lines: e.innerText.split('\n').map(s => s.trim()).filter(Boolean)} : null;
}).filter(Boolean)"""
AGE = re.compile(r"posted\s+(\d+|a|an|few)?\s*(minute|hour|day|week|month)s?\s+ago", re.I)
ROLE_WORDS = re.compile(r"\b(manager|director|head|lead|senior|sr|vp|vice|president|chief|officer|executive|associate|assistant|program|programme|partnership|partnerships|alliance|alliances|operations|business|strategic|national|regional|general|key|team|founder|consultant|specialist|analyst|gtm|b2b|account|accounts)\b", re.I)
DAYS = {"minute": 0, "hour": 0, "day": 1, "week": 7, "month": 30}


def age_days(text):
    """'Posted 3 days ago' -> 3, 'Posted today' -> 0, unknown -> None."""
    t = text.lower()
    if "today" in t or "just now" in t:
        return 0
    if "yesterday" in t:
        return 1
    m = AGE.search(t)
    if not m:
        return None
    n = m.group(1)
    n = int(n) if n and n.isdigit() else 1
    return n * DAYS[m.group(2).lower()]


def parse_card(href, lines):
    m = re.search(r"-(\d+)(?:\?|$)", href)
    if not m or not lines:
        return None
    # Titles read "Company - Role - Industry", or just "Role - Function - Industry" when the
    # employer is confidential (common on IIMjobs).
    first, _, rest_title = lines[0].partition(" - ")
    if rest_title and not ROLE_WORDS.search(first):
        company, title = first.strip(), rest_title.strip()
    else:
        company, title = "", lines[0].strip()
    head = lines[1:6]
    exp = next((s for s in head if re.search(r"\d+\s*-\s*\d+\s*yrs?", s, re.I)), "")
    pay = next((s for s in head if re.search(r"\d+\s*-\s*\d+\s*lpa", s, re.I)), "")
    posted = next((s for s in lines if s.lower().startswith("posted")), "")
    rest = [s for s in head if s not in (exp, pay, posted)]
    salary = ""
    pm = re.search(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*lpa", pay, re.I)
    if pm:
        salary = f"{pm.group(1)}-{pm.group(2)} Lacs PA"
    return {"id": m.group(1), "url": href.split("?")[0], "title": title, "company": company,
            "experience": exp, "salary": salary, "location": rest[0] if rest else "", "posted": posted}


class IIMJobs:
    def __init__(self, ctx, config, tracker):
        self.cfg = (config.get("portals") or {}).get("iimjobs") or {}
        self.search = config["search"]
        self.tracker = tracker
        self.ctx = ctx
        self.checker = BasePortal.__new__(BasePortal)
        self.checker.search = self.search
        self.places = [p.lower() for p in self.cfg.get("locations_match") or []]
        self.max_age = int(self.cfg.get("max_age_days", 14))

    def run(self):
        if not self.cfg.get("enabled"):
            return 0
        page = self.ctx.new_page()
        added = 0
        try:
            # IIMjobs' own location filter (?loc=); without it a search is all-India and most results
            # (Mumbai, Delhi, Gurgaon...) get dropped, leaving almost nothing new.
            places = self.cfg.get("search_locations") or ["bangalore", "remote"]
            for kw in self.search["keywords"]:
                slug = re.sub(r"[^a-z0-9]+", "-", kw.lower()).strip("-")
                for loc in places:
                    for n in range(1, int(self.cfg.get("max_pages", 2)) + 1):
                        url = f"{BASE}/search/{quote(slug)}-jobs?" + (f"page={n}&" if n > 1 else "") + f"loc={quote(loc)}"
                        got, new = self.scan(page, url)
                        added += new
                        if got < 40:        # last page (a full page holds 50)
                            break
                        page.wait_for_timeout(random.randint(2500, 5000))
                    page.wait_for_timeout(random.randint(1500, 3000))
        finally:
            page.close()
        log.info("IIMjobs: %d new matching openings", added)
        return added

    def scan(self, page, url):
        page.goto(url, timeout=60000, wait_until="domcontentloaded")
        try:
            page.wait_for_selector(".joblist-card-v2", timeout=20000)
        except Exception:
            return 0, 0
        page.wait_for_timeout(1500)
        cards = page.eval_on_selector_all(".joblist-card-v2", CARD_JS)
        new = 0
        for c in cards:
            j = parse_card(c["href"], c["lines"])
            if not j or self.checker.is_blacklisted(j["title"], j["company"]):
                continue
            if self.places and not any(p in j["location"].lower() for p in self.places):
                continue
            age = age_days(j["posted"])
            if age is not None and age > self.max_age:
                continue
            if self.tracker.job("iimjobs", j["id"]):
                continue
            self.tracker.save_job("iimjobs", j["id"], j["title"], j["company"], j["url"], location=j["location"], salary=j["salary"],
                                  experience=j["experience"], posted=j["posted"].lower())
            new += 1
        return len(cards), new
