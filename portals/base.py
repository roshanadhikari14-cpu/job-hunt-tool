import logging
import random
import re
import time
from pathlib import Path

import dashboard

# Finds the human-readable question text for a form element.
LABEL_JS = """el => {
  let t = '';
  if (el.id) {
    const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
    if (l) t = l.innerText;
  }
  if (!t) { const l = el.closest('label'); if (l) t = l.innerText; }
  if (!t) {
    const fs = el.closest('fieldset');
    const lg = fs && fs.querySelector('legend');
    if (lg) t = lg.innerText;
  }
  if (!t) t = el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';
  return (t || '').trim();
}"""

NUMERIC_HINT = re.compile(r"how many|years|number of|ctc|salary|lpa|notice", re.I)


class BasePortal:
    name = "base"

    def __init__(self, context, config, tracker, dry_run=False, limit=None):
        self.context = context
        self.cfg = config
        self.pcfg = config["portals"][self.name]
        self.search = config["search"]
        self.tracker = tracker
        self.dry_run = dry_run
        self.log = logging.getLogger(self.name)
        daily_max = limit if limit is not None else int(self.pcfg.get("max_applications", 20))
        self.remaining = max(0, daily_max - tracker.today_count(self.name))
        self.page = context.new_page()
        self._last_dashboard = 0.0

    def refresh_dashboard(self):
        """Rebuild dashboard.html mid-run (at most every 10 s) so the open page shows live progress."""
        if time.time() - self._last_dashboard < 10:
            return
        self._last_dashboard = time.time()
        try:
            dashboard.build(self.tracker, running=True)
        except Exception as e:
            self.log.debug("dashboard: %s", e)

    # ---------- helpers ----------
    def pause(self, lo=1.0, hi=3.0):
        time.sleep(random.uniform(lo, hi))

    @property
    def locations(self):
        return self.pcfg.get("locations") or self.search.get("locations") or [""]

    @property
    def resume_path(self):
        p = Path(self.cfg.get("profile", {}).get("resume_path", ""))
        return p.resolve() if p.is_file() else None

    @staticmethod
    def is_remote(location):
        return location.strip().lower() in ("remote", "work from home", "wfh")

    def is_blacklisted(self, title, company):
        t, c = title.lower(), company.lower()
        must = self.search.get("title_must_include") or []
        if must and not any(w.lower() in t for w in must):
            return True
        # Whole-word match (plural allowed), so "ai" blocks "AI Program Manager" but not "maintenance".
        def hits(words, text):
            return any(re.search(r"\b" + re.escape(w.lower()) + r"s?\b", text) for w in words or [])
        return hits(self.search.get("blacklist_title"), t) or hits(self.search.get("blacklist_company"), c)

    def label_of(self, locator):
        try:
            return locator.evaluate(LABEL_JS) or ""
        except Exception:
            return ""

    def answer_for(self, question, numeric=False):
        q = " ".join(question.lower().split())
        for key, ans in (self.cfg.get("answers") or {}).items():
            if key.lower() in q:
                return str(ans)
        defaults = self.cfg.get("default_answers") or {}
        if numeric or NUMERIC_HINT.search(q):
            return str(defaults.get("number", "1"))
        return str(defaults.get("text", "Yes"))

    @staticmethod
    def pick_option(options, answer):
        real = [o for o in options if o and not o.lower().startswith("select")]
        if not real:
            return None
        if answer:
            a = answer.lower()
            for o in real:
                if o.lower() == a:
                    return o
            for o in real:
                if a in o.lower() or o.lower() in a:
                    return o
        for o in real:
            if o.lower() == "yes":
                return o
        return real[0]

    def record(self, job_id, title, company, url, status, reason=""):
        self.tracker.record(self.name, job_id, title, company, url, status, reason)
        msg = f"[{status.upper()}] {title} @ {company}" + (f" ({reason})" if reason else "")
        (self.log.info if status in ("applied", "dry-run") else self.log.debug)(msg)
        if status == "applied":
            self._last_dashboard = 0.0        # always show a new application right away
        self.refresh_dashboard()
        if status in ("applied", "dry-run"):
            self.remaining -= 1
            if self.remaining == 0:
                self.log.info("Daily %s limit reached; still collecting jobs for the dashboard.", self.name)

    def run(self):
        raise NotImplementedError
