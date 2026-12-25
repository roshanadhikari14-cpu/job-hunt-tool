"""Extra job discovery with JobSpy (https://github.com/speedyapply/JobSpy): Indeed, Glassdoor and Naukri.

Runs before the browser steps and needs no login. Every opening passes the same filters as the
bots (title_must_include / blacklist). Naukri openings it finds are applied to by the Naukri bot;
Indeed and Glassdoor openings appear on the dashboard to apply yourself.
"""
import logging
import math

from jobspy import scrape_jobs

from portals.base import BasePortal

log = logging.getLogger("jobspy")
ID_PREFIX = {"naukri": "nk-", "linkedin": "li-", "indeed": "in-", "glassdoor": "gd-"}


def clean(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return ""
    return str(v).strip()


def salary_text(r):
    """'6.0-9.5 Lacs PA', matching Naukri's format so the dashboard's pay insights work for every site."""
    lo, hi = r.get("min_amount"), r.get("max_amount")
    vals = [v for v in (lo, hi) if isinstance(v, (int, float)) and not math.isnan(v) and v > 0]
    if not vals or clean(r.get("currency")) not in ("", "INR"):
        return ""
    per_year = {"yearly": 1, "monthly": 12, "weekly": 52, "daily": 260, "hourly": 2080}.get(clean(r.get("interval")), 1)
    lacs = [v * per_year / 1e5 for v in vals]
    return f"{min(lacs):.1f}-{max(lacs):.1f} Lacs PA"


class JobSpySource:
    def __init__(self, tracker, config):
        self.cfg = config.get("jobspy") or {}
        self.search = config["search"]
        self.tracker = tracker
        self.checker = BasePortal.__new__(BasePortal)
        self.checker.search = self.search

    def run(self):
        if not self.cfg.get("enabled"):
            return 0
        added = 0
        for site in self.cfg.get("sites", ["indeed", "naukri", "glassdoor"]):
            n = self.run_site(site)
            log.info("JobSpy %s: %d new matching openings", site, n)
            added += n
        return added

    def run_site(self, site):
        added = 0
        for keyword in self.search["keywords"]:
            for location in self.search.get("locations") or ["India"]:
                remote = BasePortal.is_remote(location)
                try:
                    df = scrape_jobs(
                        site_name=[site],
                        # Indeed also searches descriptions; quoting keeps results on-topic.
                        search_term=f'"{keyword}"' if site == "indeed" else keyword,
                        location="India" if remote else location,
                        is_remote=remote,
                        results_wanted=int(self.cfg.get("results_per_search", 25)),
                        hours_old=int(self.cfg.get("hours_old", 72)),
                        country_indeed="India",
                        fetch_description=site in (self.cfg.get("fetch_description_for") or []),
                        description_format="markdown",
                        verbose=0,
                        # Google Jobs gathers openings from many boards and company career pages.
                        **({"google_search_term": f"{keyword} jobs {'remote India' if remote else 'in ' + location} since yesterday"}
                           if site == "google" else {}),
                    )
                except Exception as e:
                    log.warning("JobSpy %s '%s' in %s failed: %s", site, keyword, location, e)
                    continue
                errors = df.attrs.get("errors") or {}
                if errors:
                    log.warning("JobSpy %s: %s", site, errors)
                    if "429" in str(errors):          # rate limited: stop this site for today
                        return added
                for _, row in df.iterrows():
                    added += self.save(site, row)
        return added

    def save(self, site, r):
        title, company = clean(r.get("title")), clean(r.get("company"))
        url = clean(r.get("job_url"))
        if not title or not url or self.checker.is_blacklisted(title, company):
            return 0
        # JobSpy results are broader than the bots' own searches, so they need a stricter title match.
        strict = self.cfg.get("title_must_include") or []
        if strict and not any(w.lower() in title.lower() for w in strict):
            return 0
        job_id = clean(r.get("id"))
        prefix = ID_PREFIX.get(site, "")
        if prefix and job_id.startswith(prefix):
            job_id = job_id[len(prefix):]           # same ids the browser bots use, so no duplicates
        job_id = job_id or url
        if self.tracker.job(site, job_id):
            return 0                                 # already known; keep the bot's richer data
        location = clean(r.get("location"))
        if r.get("is_remote") is True and "remote" not in location.lower():
            location = (location + " (Remote)").strip()
        posted = clean(r.get("date_posted"))
        self.tracker.save_job(site, job_id, title, company, url, location=location, salary=salary_text(r),
                              experience=clean(r.get("experience_range")),
                              posted=f"posted {posted}" if posted else "")
        description = clean(r.get("description"))
        if description:
            self.tracker.save_jd(site, job_id, description[:12000])
        return 1
