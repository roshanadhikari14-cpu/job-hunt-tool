"""Colleges & universities: openings posted by the institutions themselves.

For every institution in config `colleges.institutions`:
  1. LinkedIn: searches LinkedIn jobs for the institution's name and keeps cards whose company is that
     institution (saved under portal "linkedin", so they show with the other LinkedIn jobs).
  2. Careers page: opens the institution's website, follows its Careers / Jobs / Recruitment link and
     reads the openings listed there (saved under portal "college").
Deep mode (colleges.deep): also finds each institution's own LinkedIn page and reads every job it posts
(LinkedIn's company filter), follows more careers-page links, tries the usual /careers paths when the home
page has no link, and looks up HR / placement / partnerships contacts at institutions not looked up yet.
Only roles that fit (partnerships, corporate relations, placement, admissions, programs, operations,
student success...) at mid level or above are kept; teaching and research posts are skipped.
You apply to all of these yourself.
"""
import hashlib
import logging
import random
import re
from urllib.parse import quote, urljoin, urlparse

from portals.linkedin import CARD_SEL, CARD_JS, card_id, parse_card
from tracker import company_key

log = logging.getLogger("colleges")

RELEVANT = re.compile(
    r"partner|alliance|corporate relation|industry (relation|connect|engagement|interface)|placement|career (service|development)|"
    r"\bcareers? (office|centre|center)|training (and|&) placement|admission|outreach|business development|marketing|"
    r"program(me)? (manager|head|director|lead)|operations|student (success|affairs|experience|life|engagement|services)|"
    r"alumni|external relation|international (relation|affairs|office)|global (engagement|relations)|strategic|growth|"
    r"enrol|chief of staff|incubat|entrepreneur|institutional|advancement|fundrais|development office|stakeholder|"
    r"academic (operations|affairs|administration)|community engagement|office of the (vc|vice chancellor|president|provost)",
    re.I)
SENIOR = re.compile(r"\b(manager|director|head|dean|lead|chief|vp|vice president|avp|controller|in-?charge|"
                    r"(senior|sr\.?|principal|chief) (officer|executive|associate|specialist)|coordinator)\b", re.I)
SKIP = re.compile(r"professor|lecturer|faculty|teaching|teacher|research (scientist|associate|fellow|assistant)|post-?doc|"
                  r"\bphd\b|technician|lab |clerk|driver|nurse|warden|accountant|intern\b|internship|trainee|junior|"
                  r"\bjr\b|fresher|attendant|peon|security guard|librarian|tender|quotation|result|syllabus|admit card|"
                  r"merit list|notice|circular|fee structure|scholarship|hostel|\bex[- ]|\||\b(mba|ma|ms|phd|b\.?tech),", re.I)
NEXT_LINK = re.compile(r"job|opening|opportunit|vacanc|current|non[- ]?academic|administrative|staff|positions|apply", re.I)
CAREERS_LINK = re.compile(r"career|jobs?\b|recruit|vacanc|work (with|at) us|join (us|our)|openings|opportunit|employment", re.I)
ITEM_JS = r"""() => {
  const out = [], seen = new Set();
  const take = (text, href) => {
    text = (text || '').replace(/\s+/g, ' ').trim();
    if (text.length < 6 || text.length > 160 || seen.has(text)) return;
    seen.add(text); out.push({text, href: href || ''});
  };
  document.querySelectorAll('a').forEach(a => take(a.innerText, a.href));
  document.querySelectorAll('h1,h2,h3,h4,h5,h6,li,td,strong,b,p,[class*=title],[class*=job],[class*=position]')
    .forEach(e => { if (e.children.length <= 3) take(e.innerText, (e.closest('a') || e.querySelector('a') || {}).href); });
  return out;
}"""


def norm(s):
    return re.sub(r"[^a-z0-9 ]", " ", (s or "").lower()).split()


def same_org(company, inst):
    """'CHRIST (Deemed to be University)' vs 'Christ University' -> True."""
    stop = {"university", "the", "of", "and", "deemed", "to", "be", "institute", "college", "school", "ltd", "pvt"}
    a = set(norm(company)) - stop
    b = set(norm(inst["name"])) - stop
    b |= {w.lower() for w in inst.get("aliases", [])}
    return bool(a and b and (a & b))


def fits(title):
    if SKIP.search(title):
        return False
    return bool(RELEVANT.search(title)) and bool(SENIOR.search(title))


class Colleges:
    def __init__(self, ctx, config, tracker):
        self.cfg = config.get("colleges") or {}
        self.ctx = ctx
        self.tracker = tracker
        self.config = config
        self.deep = bool(self.cfg.get("deep"))
        self._pf = None

    @property
    def pf(self):
        if self._pf is None:
            from people import PeopleFinder
            self._pf = PeopleFinder(self.ctx, self.config, self.tracker)
        return self._pf

    def run(self):
        if not self.cfg.get("enabled"):
            return 0
        page = self.ctx.new_page()
        li = site = 0
        try:
            for inst in self.cfg.get("institutions") or []:
                if self.cfg.get("linkedin", True):
                    try:
                        li += self.linkedin(page, inst)
                    except Exception as e:
                        log.warning("LinkedIn search for %s failed: %s", inst["name"], e)
                if self.cfg.get("careers_pages", True):
                    try:
                        site += self.careers(page, inst)
                    except Exception as e:
                        log.warning("Careers page for %s failed: %s", inst["name"], e)
                page.wait_for_timeout(random.randint(2500, 5000))
            if self.deep:
                self.contacts()
        finally:
            page.close()
            if self._pf is not None:
                try:
                    self._pf.page.close()
                except Exception:
                    pass
        log.info("Colleges: %d new LinkedIn openings, %d new careers-page openings", li, site)
        return li + site

    # ---------- deep: the institution's own LinkedIn page ----------
    def company_url(self, inst):
        row = self.tracker.db.execute("SELECT linkedin_url FROM companies WHERE key=?",
                                      (company_key(inst["name"]),)).fetchone()
        if row and row[0]:
            return row[0]
        return self.pf.find_company(inst["name"])

    def company_id(self, page, url):
        page.goto(url.rstrip("/") + "/jobs/", wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(3500)
        html = page.content()
        m = re.search(r"f_C=(\d+)", html)        # only present when the page lists open jobs
        return m.group(1) if m else None

    def linkedin_company(self, page, inst):
        """Every job the institution posts on LinkedIn, via its company id. None if the page can't be found."""
        url = self.company_url(inst)
        if not url:
            return None
        cid = self.company_id(page, url)
        if not cid:
            return None
        new = seen = 0
        for n in range(int(self.cfg.get("linkedin_pages", 2))):
            page.goto(f"https://www.linkedin.com/jobs/search-results/?f_C={cid}&sortBy=DD&start={n * 25}",
                      wait_until="domcontentloaded", timeout=60000)
            try:
                page.locator(CARD_SEL).first.wait_for(timeout=12000)
            except Exception:
                break
            page.wait_for_timeout(1500)
            cards = page.locator(CARD_SEL).all()
            for card in cards:
                jid = card_id(card)
                if not jid:
                    continue
                card.scroll_into_view_if_needed()
                info = parse_card(card.evaluate(CARD_JS))
                seen += 1
                if not fits(info["title"]) or self.tracker.job("linkedin", jid):
                    continue
                self.tracker.save_job("linkedin", jid, info["title"], info["company"] or inst["name"],
                                      f"https://www.linkedin.com/jobs/view/{jid}/", location=info["location"],
                                      salary=info["salary"], posted=info["posted"])
                new += 1
            if len(cards) < 25:
                break
            page.wait_for_timeout(random.randint(2000, 4000))
        log.info("%s: LinkedIn page lists %d jobs, %d new that fit", inst["name"], seen, new)
        return new if seen else None             # nothing listed: fall back to a keyword search

    # ---------- deep: contacts at the institutions ----------
    def contacts(self):
        done = {r[0] for r in self.tracker.db.execute("SELECT key FROM companies")}
        todo = [i["name"] for i in self.cfg.get("institutions") or [] if company_key(i["name"]) not in done]
        todo = todo[:int(self.cfg.get("people_per_run", 15))]
        if todo:
            log.info("Looking up contacts at %d institutions", len(todo))
            quotas = (self.config.get("people") or {}).get("per_company") or {"hr": 3, "manager": 3, "senior": 3}
            self.pf.lookup_new(todo, quotas)

    # ---------- LinkedIn ----------
    def linkedin(self, page, inst):
        if self.deep:
            try:
                n = self.linkedin_company(page, inst)
                if n is not None:
                    return n
            except Exception as e:
                log.info("%s: company page search failed (%s); using keyword search", inst["name"], e)
        url = ("https://www.linkedin.com/jobs/search-results/?keywords="
               + quote(f'{inst["name"]} in India') + "&sortBy=DD")
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        try:
            page.locator(CARD_SEL).first.wait_for(timeout=12000)
        except Exception:
            return 0
        page.wait_for_timeout(1500)
        new = 0
        for card in page.locator(CARD_SEL).all()[:25]:
            jid = card_id(card)
            if not jid:
                continue
            info = parse_card(card.evaluate(CARD_JS))
            if not same_org(info["company"], inst) or not fits(info["title"]):
                continue
            if self.tracker.job("linkedin", jid):
                continue
            self.tracker.save_job("linkedin", jid, info["title"], info["company"],
                                  f"https://www.linkedin.com/jobs/view/{jid}/", location=info["location"],
                                  salary=info["salary"], posted=info["posted"])
            new += 1
        if new:
            log.info("%s: %d new on LinkedIn", inst["name"], new)
        return new

    # ---------- institution careers page ----------
    def find_careers(self, page, inst):
        if inst.get("careers"):
            return inst["careers"]
        page.goto(inst["site"], wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(2500)
        links = page.eval_on_selector_all(
            "a[href]", "els => els.map(a => ({t: (a.innerText || a.title || '').trim(), h: a.href}))")
        host = urlparse(inst["site"]).netloc.replace("www.", "")
        best = None
        for l in links:
            t, h = l["t"], l["h"]
            if not h.startswith("http") or h.lower().endswith(".pdf"):
                continue
            if CAREERS_LINK.search(t) and not re.search(r"student|placement|alumni|course|programme|recruiting|recruiters|companies", t, re.I):
                return h
            if best is None and re.search(r"/(careers?|jobs|recruitment|vacanc\w*|work-with-us|join-us)\b", h, re.I) \
                    and host.split(".")[0] in h:
                best = h
        if best or not self.deep:
            return best
        # No link on the home page: try the usual paths.
        root = "{0.scheme}://{0.netloc}".format(urlparse(inst["site"]))
        for path in ("/careers", "/career", "/jobs", "/recruitment", "/careers.html", "/work-with-us", "/join-us"):
            try:
                r = page.goto(root + path, wait_until="domcontentloaded", timeout=30000)
                if r and r.ok and not re.search(r"not found|404", page.title(), re.I):
                    return root + path
            except Exception:
                continue
        return None

    def careers(self, page, inst):
        url = self.find_careers(page, inst)
        if not url:
            log.info("%s: no careers page found on %s", inst["name"], inst["site"])
            return 0
        new = self.scan(page, inst, url)
        # Landing pages often link onward to the real list ("Job Opportunities", "Non-Academic Openings").
        links = page.eval_on_selector_all(
            "a[href]", "els => els.map(a => ({t: (a.innerText || '').replace(/\\s+/g, ' ').trim(), h: a.href}))")
        seen, hops = {url.rstrip("/")}, 0
        for l in links:
            t, h = l["t"], l["h"]
            h = h.split("#")[0]
            if hops >= int(self.cfg.get("careers_hops", 8) if self.deep else 3) or not h.startswith("http") or h.rstrip("/") in seen or h.lower().endswith(".pdf"):
                continue
            if len(t) > 40 or not NEXT_LINK.search(t) or re.search(r"academic openings$|^academic|research|teaching|faculty|login|sign", t, re.I) \
                    and not re.search(r"non[- ]?academic", t, re.I):
                continue
            if re.search(r"/(staff|people|team|directory|faculty|leadership|administration|recruiting-companies|recruiters)/?$", h, re.I)                     or re.fullmatch(r"(our )?(staff|people|team)", t, re.I):
                continue                              # directories list people's titles, not openings
            seen.add(h.rstrip("/")); hops += 1
            try:
                new += self.scan(page, inst, h)
            except Exception as e:
                log.info("%s: could not open %s (%s)", inst["name"], h, e)
        log.info("%s: careers page %s, %d new", inst["name"], url, new)
        return new

    def scan(self, page, inst, url):
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(4000)
        items = page.evaluate(ITEM_JS)
        new = 0
        for it in items:
            title = re.sub(r"^(advertisement|applications? (are )?invited|hiring|we are hiring|opening|vacancy)( for)?( the)?"
                           r"( post| position)?( of)?\s*[:\-–]?\s*", "", it["text"], flags=re.I).strip(" -–:")
            if not fits(title):
                continue
            link = it["href"] if it["href"].startswith("http") else urljoin(url, it["href"]) if it["href"] else url
            jid = hashlib.sha1(f'{inst["name"]}|{title.lower()}'.encode()).hexdigest()[:16]
            if self.tracker.job("college", jid):
                continue
            self.tracker.save_job("college", jid, title, inst["name"], link, location=inst.get("location", ""))
            new += 1
        return new
