import re
import time
from urllib.parse import urlencode, urlparse

import fit
import resume_tailor

from .base import BasePortal

JOB_AGE = {"24h": 1, "week": 7, "month": 30}
CHAT = "div[class*='chatbot_Drawer']"
CARD_JS = """c => {
  const t = s => { const n = c.querySelector(s); return n ? n.innerText.trim() : ''; };
  const a = c.querySelector('a.title');
  return {
    url: a ? a.href : '',
    title: a ? a.innerText.trim() : '',
    company: t('a.comp-name') || t('.comp-name'),
    location: t('.locWdth') || t('.loc-wrap') || t('.loc'),
    experience: t('.expwdth') || t('.exp-wrap') || t('.exp'),
    salary: t('.sal-wrap') || t('.sal'),
    posted: t('.job-post-day'),
  };
}"""


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


class Naukri(BasePortal):
    """Applies to Naukri.com jobs that use Naukri's own 'Apply' (not company-site redirects)."""

    name = "naukri"

    # ---------- login ----------
    def logged_in(self):
        # The login page carries the original URL as a parameter, so check only the path.
        return (urlparse(self.page.url).path.startswith("/mnjuser/")
                and "access denied" not in self.page.title().lower()
                and not self.page.locator("input[type='password']").count())

    def ensure_login(self):
        self.page.goto("https://www.naukri.com/mnjuser/homepage", wait_until="domcontentloaded")
        self.pause(3, 5)
        if "access denied" in self.page.title().lower():
            self.log.error("Naukri blocked the browser (Access Denied). Use headless: false in config.yaml.")
            return False
        if self.logged_in():
            return True
        email, pwd = self.pcfg.get("email"), self.pcfg.get("password")
        if not (email and pwd):
            return False
        self.log.info("Logging in with saved credentials")
        self.page.goto("https://www.naukri.com/nlogin/login", wait_until="domcontentloaded")
        self.page.fill("#usernameField", email)
        self.page.fill("#passwordField", pwd)
        self.page.click("button[type='submit']")
        deadline = time.time() + 180          # time for OTP if Naukri asks
        while time.time() < deadline:
            if self.logged_in():
                return True
            time.sleep(3)
        return False

    def refresh_resume(self):
        """Re-uploading the resume marks the profile as updated today, which boosts recruiter visibility."""
        if not self.resume_path:
            self.log.warning("Resume file not found; skipping Naukri profile refresh.")
            return
        try:
            self.page.goto("https://www.naukri.com/mnjuser/profile", wait_until="domcontentloaded")
            self.pause(3, 5)
            self.page.locator("input#attachCV, input[type='file']").first.set_input_files(str(self.resume_path))
            self.pause(4, 6)
            self.log.info("Naukri resume re-uploaded (profile refreshed).")
        except Exception as e:
            self.log.warning("Could not refresh Naukri resume: %s", e)

    # ---------- search ----------
    def search_url(self, keyword, location, page_no):
        remote = self.is_remote(location)
        path = f"{slug(keyword)}-jobs" + (f"-in-{slug(location)}" if location and not remote else "")
        if page_no > 1:
            path += f"-{page_no}"
        params = {"k": keyword}
        if remote:
            params["wfhType"] = 2             # Naukri's "Remote / Work from home" filter
        elif location:
            params["l"] = location
        if self.search.get("experience_years") is not None:
            params["experience"] = self.search["experience_years"]
        if self.pcfg.get("job_age_days"):
            params["jobAge"] = int(self.pcfg["job_age_days"])
        elif self.search.get("date_posted") in JOB_AGE:
            params["jobAge"] = JOB_AGE[self.search["date_posted"]]
        return f"https://www.naukri.com/{path}?" + urlencode(params)

    def run(self):
        if not self.ensure_login():
            self.log.error("Not logged in to Naukri. Run: python main.py --login")
            return
        self.log.info("Logged in. Can apply to %d more jobs today.", self.remaining)
        if self.pcfg.get("refresh_resume"):
            self.refresh_resume()
        try:
            self.search_and_apply()
        finally:
            if getattr(self, "custom_resume_uploaded", False):
                self.log.info("Restoring your base resume on the Naukri profile.")
                self.refresh_resume()

    def search_and_apply(self):
        for keyword in self.search["keywords"]:
            for location in self.locations:
                for page_no in range(1, int(self.pcfg.get("max_pages", 3)) + 1):
                    self.log.info("Searching '%s' in '%s' (page %d)", keyword, location, page_no)
                    self.page.goto(self.search_url(keyword, location, page_no), wait_until="domcontentloaded")
                    self.pause(3, 5)
                    jobs = self.collect_jobs()
                    if not jobs:
                        break
                    for job in jobs:
                        if self.remaining <= 0:
                            break
                        if not self.tracker.seen(self.name, job["id"]):
                            self.process_job(job)
        # Then Naukri openings found by JobSpy that the searches above didn't reach.
        extra = self.tracker.pending_jobs(self.name, days=int(self.pcfg.get("job_age_days") or 3))
        if extra and self.remaining > 0:
            self.log.info("Applying to Naukri openings found by JobSpy (%d waiting).", len(extra))
        strict = (self.cfg.get("jobspy") or {}).get("title_must_include") or []
        for job in extra:
            if self.remaining <= 0:
                break
            if strict and not any(w.lower() in (job["title"] or "").lower() for w in strict):
                continue
            self.process_job(job)

    def collect_jobs(self):
        """Read every job card on the page and save it for the dashboard."""
        jobs = []
        cards = self.page.locator("div.srp-jobtuple-wrapper")
        for i in range(cards.count()):
            c = cards.nth(i)
            try:
                info = c.evaluate(CARD_JS)
                if not info["url"] or self.is_blacklisted(info["title"], info["company"]):
                    continue
                job = {"id": c.get_attribute("data-job-id") or info["url"], **info}
                self.tracker.save_job(self.name, job["id"], **info)
                jobs.append(job)
            except Exception as e:
                self.log.debug("card %d: %s", i, e)
        self.refresh_dashboard()
        return jobs

    def process_job(self, job):
        if self.is_blacklisted(job["title"], job["company"]):
            return self.record(job["id"], job["title"], job["company"], job["url"], "skipped", "blacklisted")
        cap = int(self.search.get("max_per_company_per_day") or 0)
        if cap and self.tracker.company_applied_today(self.name, job["company"]) >= cap:
            # Not recorded, so the job can still be applied to on a later day.
            self.log.info("Skipping %s @ %s: already %d applications there today.", job["title"], job["company"], cap)
            return
        page = self.context.new_page()
        try:
            status, reason = self.apply(page, job)
        except Exception as e:
            status, reason = "failed", str(e)[:200]
        finally:
            page.close()
        self.record(job["id"], job["title"], job["company"], job["url"], status, reason)
        self.pause(2, 5)

    def read_jd(self, page):
        """Job description text from a Naukri job page (saved for resume tailoring)."""
        for sel in ("section[class*='job-desc']", "div[class*='job-desc']", "section[class*='JD']", "main"):
            loc = page.locator(sel).first
            try:
                if loc.count():
                    text = loc.inner_text(timeout=3000).strip()
                    if len(text) > 150:
                        return text[:12000]
            except Exception:
                pass
        return ""

    def tailor_and_upload(self, job, jd):
        """Before an auto-apply: tailor the resume to this JD with Claude and make it the Naukri profile resume."""
        rcfg = self.cfg.get("resume_tailoring") or {}
        if not (rcfg.get("enabled") and rcfg.get("auto_for_naukri")) or not jd:
            return
        try:
            info = resume_tailor.tailor(self.name, job["id"], job["title"], job["company"], jd, self.cfg)
            pdf = resume_tailor.naukri_upload_copy(resume_tailor.OUT_DIR / info["pdf"], self.cfg.get("profile") or {})
            up = self.context.new_page()
            try:
                up.goto("https://www.naukri.com/mnjuser/profile", wait_until="domcontentloaded")
                self.pause(3, 5)
                up.locator("input#attachCV, input[type='file']").first.set_input_files(str(pdf))
                self.pause(4, 6)
            finally:
                up.close()
            self.custom_resume_uploaded = True
            self.log.info("Tailored resume uploaded for %s @ %s", job["title"], job["company"])
        except Exception as e:
            self.log.warning("Resume tailoring skipped for %s (%s); applying with your base resume.", job["title"], e)

    def apply(self, page, job):
        url = job["url"]
        page.goto(url, wait_until="domcontentloaded")
        self.pause(3, 5)
        if page.locator("#already-applied").count():
            return "skipped", "already applied"
        jd = self.read_jd(page)
        self.tracker.save_jd(self.name, job["id"], jd)
        if page.locator("#company-site-button, button:has-text('Apply on company site')").count():
            return "skipped", "applies on company website"
        points, why = fit.score(job, self.cfg, jd)
        minimum = int(fit.settings(self.cfg).get("min_score_to_apply") or 0)
        if points < minimum:
            self.log.info("Skipping %s @ %s: fit %d < %d (%s)", job["title"], job["company"], points, minimum,
                          "; ".join(why))
            return "skipped", f"low fit {points}"
        btn = page.locator("#apply-button, button.apply-button").first
        if not btn.count():
            return "skipped", "no apply button"
        if self.dry_run:
            return "dry-run", ""
        self.tailor_and_upload(job, jd)
        btn.click()
        self.pause(3, 5)
        try:
            self.answer_chatbot(page)
        except Exception as e:
            self.log.debug("chatbot: %s", e)
        # Naukri's confirmation is unreliable on the same page. A fresh visit to the job a few
        # seconds later shows the "Applied" mark once Naukri has recorded the application.
        chat_open = False
        for attempt in range(3):
            body = page.locator("body").inner_text().lower()
            if ("successfully applied" in body or "you have applied" in body
                    or page.locator("#already-applied").count()):
                return "applied", ""
            if attempt == 0:
                chat_open = page.locator(CHAT).count() > 0
            if attempt < 2:
                self.pause(4, 6)
                page.goto(url, wait_until="domcontentloaded")
                self.pause(4, 6)
        return "failed", "questionnaire not completed" if chat_open else "no confirmation shown"

    def answer_chatbot(self, page):
        """Naukri asks recruiter questions in a chat drawer after clicking Apply."""
        for _ in range(15):
            drawer = page.locator(CHAT).first
            if not drawer.count() or not drawer.is_visible():
                return
            msgs = drawer.locator("li.botItem, div.botMsg")
            question = msgs.last.inner_text() if msgs.count() else ""
            answer = self.answer_for(question)

            options = drawer.locator("input[type='radio'], input[type='checkbox']")
            chips = drawer.locator("div[class*='chatbot_Chip'], span[class*='chatbot_Chip']")
            if options.count():
                labels = drawer.locator("label")
                texts = [labels.nth(j).inner_text().strip() for j in range(labels.count())]
                choice = self.pick_option(texts, answer)
                if choice:
                    labels.nth(texts.index(choice)).click()
            elif chips.count():
                texts = [chips.nth(j).inner_text().strip() for j in range(chips.count())]
                choice = self.pick_option(texts, answer)
                if choice:
                    chips.nth(texts.index(choice)).click()
            else:
                box = drawer.locator("div[contenteditable='true']:visible, textarea:visible, "
                                     "input[type='text']:visible").first
                if not box.count():
                    return
                box.click(timeout=5000)
                box.press_sequentially(answer, delay=60)
            self.pause(1, 2)
            send = drawer.locator("div[class*='sendMsg'], button:has-text('Save'), button:has-text('Submit')").first
            if send.count():
                send.click()
            self.pause(2, 3)
