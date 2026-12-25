"""Extra search tracks, each with its own dashboard tab: work-from-home roles and business / data analyst roles.

Every track (config `tracks:`) searches LinkedIn (browser, already logged in) and JobSpy (Indeed, Glassdoor,
Naukri) with its own keywords, locations and title filters, and tags every job it finds with the track's
name (table job_tags). Nothing is applied to by this step. Analyst-tagged Naukri jobs are also kept out of
the Naukri bot's auto-apply queue (see Tracker.pending_jobs), because they don't match your main profile.
"""
import copy
import logging

from jobspy_source import JobSpySource
from portals.linkedin import LinkedIn

log = logging.getLogger("tracks")


class TagTracker:
    """The normal tracker, but every job a track saves or finds again is tagged with the track's name."""

    def __init__(self, tracker, tag):
        self._t, self._tag = tracker, tag

    def __getattr__(self, name):
        return getattr(self._t, name)

    def save_job(self, portal, job_id, *a, **kw):
        self._t.save_job(portal, job_id, *a, **kw)
        self._t.tag_job(portal, job_id, self._tag)

    def job(self, portal, job_id):
        found = self._t.job(portal, job_id)
        if found:
            self._t.tag_job(portal, job_id, self._tag)
        return found


def track_config(cfg, t):
    """A copy of the main config with the track's search settings swapped in."""
    c = copy.deepcopy(cfg)
    s = c["search"]
    s["keywords"] = t.get("keywords") or s["keywords"]
    s["locations"] = t.get("locations") or s.get("locations")
    for key in ("title_must_include", "blacklist_title", "date_posted"):
        if key in t:
            s[key] = t[key]
    li = c["portals"]["linkedin"]
    li.update(max_applications=0, collect_descriptions=False, locations=[],
              max_pages=int(t.get("linkedin_pages", 2)))
    if "experience_levels" in t:
        li["experience_levels"] = t["experience_levels"]
    js = c.setdefault("jobspy", {})
    js.update(enabled=True, sites=t.get("jobspy_sites", ["indeed", "glassdoor", "naukri"]),
              title_must_include=t.get("title_must_include", js.get("title_must_include") or []))
    return c


def run(ctx, cfg, tracker):
    for name, t in (cfg.get("tracks") or {}).items():
        if not t or not t.get("enabled"):
            continue
        c, tagged = track_config(cfg, t), TagTracker(tracker, name)
        log.info("Track '%s': %d keywords in %s", name, len(c["search"]["keywords"]), ", ".join(c["search"]["locations"]))
        try:
            n = JobSpySource(tagged, c).run()
            log.info("Track '%s': %d new from Indeed / Glassdoor / Naukri", name, n)
        except Exception:
            log.exception("Track '%s': JobSpy search crashed", name)
        if t.get("linkedin", True):
            bot = LinkedIn(ctx, c, tagged, dry_run=True, limit=0)
            try:
                bot.run()
            finally:
                try:
                    bot.page.close()
                except Exception:
                    pass
        n = tracker.db.execute("SELECT COUNT(*) FROM job_tags WHERE tag=?", (name,)).fetchone()[0]
        log.info("Track '%s' done: %d jobs tagged in total", name, n)
