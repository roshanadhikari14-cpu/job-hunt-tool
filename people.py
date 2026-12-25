"""Finds HR, manager and senior-leader LinkedIn profiles at each company with an opening."""
import logging
import random
import re
import time
from urllib.parse import quote

from playwright._impl._errors import TargetClosedError

import dashboard

# Keyword searches on the company's LinkedIn "People" tab, tried in order until quotas are filled.
QUERIES = [
    ("hr", "talent acquisition"), ("hr", "recruiter"), ("hr", "HR"), ("hr", "people"),
    ("manager", "manager"), ("manager", "program manager"), ("manager", "lead"),
    ("senior", "director"), ("senior", "head"), ("senior", "vice president"), ("senior", "founder"),
]
ROLE_PATTERNS = [   # checked in this order; first match wins
    ("hr", re.compile(r"\bhr\b|human resource|talent|recruit|people (partner|ops|operations)", re.I)),
    ("senior", re.compile(r"director|\bhead\b|\bvp\b|vice president|chief|founder|\bceo\b|\bcoo\b|"
                          r"\bcfo\b|\bcto\b|president|general manager", re.I)),
    ("manager", re.compile(r"manager|\blead\b", re.I)),
]
NOISE = re.compile(r"^(·|•|\d+(st|nd|rd|th)\b|connect$|follow$|message$|pending$|.*mutual|"
                   r".*connection|view .*profile|status is)", re.I)

COMPANY_JS = """() => {
  const out = [];
  for (const a of document.querySelectorAll('main a[href*="/company/"]')) {
    const m = a.href.match(/https:\\/\\/www\\.linkedin\\.com\\/company\\/[^/?#]+/);
    if (m && !out.includes(m[0] + '/')) out.push(m[0] + '/');
  }
  return out;
}"""

# Words too common to prove a LinkedIn page belongs to the company we searched for.
GENERIC = {"the", "and", "solutions", "solution", "technologies", "technology", "tech", "services", "service",
           "consulting", "consultants", "consultancy", "global", "group", "foundation", "labs", "systems",
           "software", "india", "private", "limited", "pvt", "ltd", "inc", "llp", "corp", "company",
           "international", "enterprises", "ventures", "hr", "management", "client", "leading", "hiring",
           # placeholders recruiters use to hide the real employer
           "edtech", "product", "startup", "mnc", "firm", "organization", "organisation", "reputed", "top",
           "confidential", "well", "known", "based", "for", "our", "one"}


def plausible(company, linkedin_url):
    """True if the LinkedIn company page's address contains a distinctive word of the company name.
    Names with no distinctive word ("Leading Client", "EdTech Product Company") can't be verified, so False."""
    slug = re.sub(r"[^a-z0-9]", "", linkedin_url.rstrip("/").rsplit("/", 1)[-1].lower())
    words = [w for w in re.findall(r"[a-z0-9]+", company.lower()) if len(w) >= 3 and w not in GENERIC]
    return any(w in slug for w in words)

PEOPLE_JS = """() => {
  const out = [], seen = new Set();
  for (const a of document.querySelectorAll('main a[href*="/in/"]')) {
    const m = a.href.match(/https:\\/\\/www\\.linkedin\\.com\\/in\\/[^/?#]+/);
    if (!m || seen.has(m[0])) continue;
    const card = a.closest('li') || a.parentElement;
    const lines = (card.innerText || '').split('\\n').map(s => s.trim()).filter(Boolean);
    if (!lines.length) continue;
    seen.add(m[0]);
    out.push({url: m[0], lines});
  }
  return out;
}"""


class PeopleFinder:
    def __init__(self, context, config, tracker):
        self.cfg = config.get("people") or {}
        self.tracker = tracker
        self.log = logging.getLogger("people")
        self.page = context.new_page()

    def pause(self, lo=3.0, hi=6.0):
        time.sleep(random.uniform(lo, hi))

    def run(self):
        if not self.cfg.get("enabled", True):
            return
        self.page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
        self.pause(2, 3)
        if "/feed" not in self.page.url:
            self.log.error("Not logged in to LinkedIn; cannot look up company contacts.")
            return
        quotas = self.cfg.get("per_company") or {"hr": 2, "manager": 2, "senior": 1}
        budget = int(self.cfg.get("max_companies_per_run", 15))
        # About a third of each run adds more people at companies looked up earlier (smaller old quotas).
        topups = self.tracker.companies_to_top_up(sum(quotas.values()), budget // 3)
        companies = self.tracker.companies_needing_people(budget - len(topups))
        self.log.info("Looking up contacts for %d companies.", len(companies))
        self.lookup_new(companies, quotas)
        self.top_up(topups, quotas)

    def top_up(self, companies, quotas):
        if companies:
            self.log.info("Adding more contacts at %d companies found earlier.", len(companies))
        for name, url, people in companies:
            have = {r: sum(1 for p in people if p.get("role") == r) for r in quotas}
            need = {r: max(0, quotas[r] - have[r]) for r in quotas}
            try:
                more = self.find_people(url, need, skip={p["url"] for p in people})
            except TargetClosedError:
                raise
            except Exception as e:
                self.log.warning("%s: %s", name, e)
                continue
            self.tracker.save_company(name, url, people + more)   # keeps emails already found
            self.log.info("%s: +%d contacts (%d total)", name, len(more), len(people) + len(more))
            try:
                dashboard.build(self.tracker, running=True)
            except Exception as e:
                self.log.debug("dashboard: %s", e)

    def lookup_new(self, companies, quotas):
        for name in companies:
            try:
                url = self.find_company(name)
                people = self.find_people(url, quotas) if url else []
            except TargetClosedError:
                raise
            except Exception as e:
                self.log.warning("%s: %s", name, e)
                continue
            self.tracker.save_company(name, url, people)
            self.log.info("%s: %d contacts", name, len(people))
            try:
                dashboard.build(self.tracker, running=True)
            except Exception as e:
                self.log.debug("dashboard: %s", e)

    def find_company(self, name):
        # Prefer companies headquartered in India (LinkedIn geo id 102713980), else any match.
        base = "https://www.linkedin.com/search/results/companies/?keywords=" + quote(name)
        for url in (base + "&companyHqGeo=" + quote('["102713980"]'), base):
            self.page.goto(url, wait_until="domcontentloaded")
            self.pause()
            match = next((u for u in self.page.evaluate(COMPANY_JS) if plausible(name, u)), "")
            if match:
                return match
        self.log.info("%s: no LinkedIn page that clearly matches the name; skipping contacts.", name)
        return ""

    def find_people(self, company_url, quotas, skip=()):
        found = {role: [] for role in quotas}
        seen = set(skip)
        for hint, keyword in QUERIES:
            if all(len(found[r]) >= quotas[r] for r in quotas):
                break
            if len(found.get(hint, [])) >= quotas.get(hint, 0):
                continue
            self.page.goto(f"{company_url}people/?keywords={quote(keyword)}", wait_until="domcontentloaded")
            self.pause()
            for card in self.page.evaluate(PEOPLE_JS):
                person = self.parse(card)
                if not person or person["url"] in seen:
                    continue
                role = person["role"]
                if role in found and len(found[role]) < quotas[role]:
                    found[role].append(person)
                    seen.add(person["url"])
        return [p for role in quotas for p in found[role]]

    @staticmethod
    def parse(card):
        lines = [l for l in card["lines"] if not NOISE.match(l)]
        if len(lines) < 2 or lines[0].lower() == "linkedin member":
            return None
        name, title = lines[0], lines[1]
        role = next((r for r, pat in ROLE_PATTERNS if pat.search(title)), None)
        if not role:
            return None
        return {"name": name, "title": title, "url": card["url"], "role": role}
