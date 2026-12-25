import re
import time
from urllib.parse import urlencode

from .base import BasePortal

DATE_FILTER = {"24h": "r86400", "week": "r604800", "month": "r2592000"}
MODAL = "div.jobs-easy-apply-modal, div[data-test-modal-id='easy-apply-modal']"
# LinkedIn's job search page (Nov 2026): cards are div[role=button] with componentkey "job-card-component-ref-<id>".
CARD_SEL = "div[role=button][componentkey^='job-card-component-ref-']"
CARD_JS = r"""el => el.innerText.split('\n').map(s => s.trim()).filter(Boolean)"""
MONEY = re.compile(r"([\d.]+)\s*([KM])?\s*INR/yr(?:\s*-\s*([\d.]+)\s*([KM])?\s*INR/yr)?", re.I)


def card_id(card):
    return (card.get_attribute("componentkey") or "").replace("job-card-component-ref-", "") or None


def _lakhs(num, unit):
    v = float(num) * {"K": 1e3, "M": 1e6}.get((unit or "").upper(), 1)
    return round(v / 1e5, 1)


def parse_card(lines):
    """Card text lines -> title, company, location, salary (as 'x-y Lacs PA'), posted ('5 days ago')."""
    clean = lambda t: re.sub(r"\s*\(Verified job\)$", "", re.sub(r"^Selected,\s*", "", t)).strip()
    lines = [clean(l) for l in lines]
    if len(lines) > 1 and lines[0] == lines[1]:
        lines = lines[1:]
    info = {"title": lines[0] if lines else "", "company": lines[1] if len(lines) > 1 else "",
            "location": lines[2] if len(lines) > 2 else "", "salary": "", "posted": ""}
    for l in lines[3:]:
        m = MONEY.search(l)
        if m and not info["salary"]:
            lo = _lakhs(m.group(1), m.group(2))
            hi = _lakhs(m.group(3), m.group(4)) if m.group(3) else lo
            info["salary"] = f"{lo:g}-{hi:g} Lacs PA"
        if l.lower().startswith("posted ") and not info["posted"]:
            info["posted"] = l[7:]
        elif re.match(r"(reposted )?\d+ (minute|hour|day|week|month)s? ago$", l, re.I) and not info["posted"]:
            info["posted"] = l
    return info


class LinkedIn(BasePortal):
    """Applies to LinkedIn jobs that support 'Easy Apply'."""

    name = "linkedin"

    # ---------- login ----------
    def ensure_login(self):
        self.page.goto("https://www.linkedin.com/feed/", wait_until="domcontentloaded")
        self.pause(2, 4)
        if "/feed" in self.page.url:
            return True
        email, pwd = self.pcfg.get("email"), self.pcfg.get("password")
        if not (email and pwd):
            return False
        self.log.info("Logging in with saved credentials")
        self.page.goto("https://www.linkedin.com/login", wait_until="domcontentloaded")
        self.page.fill("#username", email)
        self.page.fill("#password", pwd)
        self.page.click("button[type='submit']")
        # Give time to solve an OTP / captcha in the open window if LinkedIn asks.
        deadline = time.time() + 180
        while time.time() < deadline:
            if "/feed" in self.page.url:
                return True
            time.sleep(3)
        return False

    # ---------- search ----------
    def search_url(self, keyword, location, start):
        remote = self.is_remote(location)
        params = {"keywords": f"{keyword} remote" if remote else f"{keyword} in {location}",
                  "sortBy": "DD", "start": start}
        if self.pcfg.get("easy_apply_only"):
            params["f_AL"] = "true"
        if self.search.get("date_posted") in DATE_FILTER:
            params["f_TPR"] = DATE_FILTER[self.search["date_posted"]]
        if self.pcfg.get("experience_levels"):
            params["f_E"] = ",".join(map(str, self.pcfg["experience_levels"]))
        if remote:
            params["f_WT"] = "2"
        elif self.pcfg.get("work_types"):
            params["f_WT"] = ",".join(map(str, self.pcfg["work_types"]))
        return "https://www.linkedin.com/jobs/search-results/?" + urlencode(params)

    def text_of(self, *selectors):
        for sel in selectors:
            loc = self.page.locator(sel).first
            if loc.count():
                try:
                    return loc.inner_text(timeout=3000).strip()
                except Exception:
                    pass
        return ""

    def run(self):
        if not self.ensure_login():
            self.log.error("Not logged in to LinkedIn. Run: python main.py --login")
            return
        self.log.info("Logged in. Can apply to %d more jobs today.", self.remaining)
        for keyword in self.search["keywords"]:
            for location in self.locations:
                for page_no in range(int(self.pcfg.get("max_pages", 3))):
                    self.log.info("Searching '%s' in '%s' (page %d)", keyword, location, page_no + 1)
                    self.page.goto(self.search_url(keyword, location, page_no * 25),
                                   wait_until="domcontentloaded")
                    self.pause(3, 5)
                    if not self.process_results_page():
                        break

    def process_results_page(self):
        cards = self.page.locator(CARD_SEL)
        try:
            cards.first.wait_for(timeout=10000)
        except Exception:
            pass
        count = cards.count()
        if count == 0:
            self.log.info("No job cards on this page.")
            return False
        self.log.info("Found %d job cards.", count)
        self.harvest(cards, count)
        if self.remaining <= 0 and self.pcfg.get("collect_descriptions", True):
            self.collect_descriptions(cards, count)
        for i in range(count):
            if self.remaining <= 0:
                break
            card = cards.nth(i)
            try:
                job_id = card_id(card)
                if not job_id or self.tracker.seen(self.name, job_id):
                    continue
                self.clear_leftover_dialogs()
                card.scroll_into_view_if_needed()
                card.click()
                self.pause(2, 3)
                self.process_job(job_id)
            except Exception as e:
                self.log.warning("Error on job card %d: %s", i, e)
                self.discard()
        return True

    def harvest(self, cards, count):
        """Save every job on the page for the dashboard, whether or not we apply."""
        for i in range(count):
            card = cards.nth(i)
            try:
                job_id = card_id(card)
                card.scroll_into_view_if_needed()
                time.sleep(0.3)               # cards render their text only when scrolled into view
                info = parse_card(card.evaluate(CARD_JS))
                if job_id and info["title"] and not self.is_blacklisted(info["title"], info["company"]):
                    self.tracker.save_job(self.name, job_id,
                                          url=f"https://www.linkedin.com/jobs/view/{job_id}/", **info)
            except Exception as e:
                self.log.debug("harvest card %d: %s", i, e)
        self.refresh_dashboard()

    def collect_descriptions(self, cards, count):
        """Open each new (kept) job and save its description, so a tailored resume can be made for it."""
        for i in range(count):
            card = cards.nth(i)
            try:
                job_id = card_id(card)
                if not job_id or not self.tracker.job(self.name, job_id) or self.tracker.get_jd(self.name, job_id):
                    continue
                self.clear_leftover_dialogs()
                card.scroll_into_view_if_needed()
                card.click()
                self.pause(2, 3)
                text = self.text_of(".jobs-description__content", "#job-details", ".jobs-box__html-content",
                                    "[class*='jobs-description']") or self.about_the_job()
                self.tracker.save_jd(self.name, job_id, text[:12000])
            except Exception as e:
                self.log.debug("description %d: %s", i, e)

    def about_the_job(self):
        """Description text on the new search page: everything after the 'About the job' heading."""
        try:
            self.page.get_by_text("About the job", exact=True).first.wait_for(timeout=6000)
            return self.page.evaluate(r"""() => {
              const h = [...document.querySelectorAll('h2, h3, p, span')].find(e => e.innerText.trim() === 'About the job');
              let e = h; while (e && e.parentElement && e.innerText.length < 300) e = e.parentElement;
              return e ? e.innerText.replace(/^About the job\s*/, '') : '';
            }""")
        except Exception:
            return ""

    def process_job(self, job_id):
        url = f"https://www.linkedin.com/jobs/view/{job_id}/"
        title = self.text_of(".job-details-jobs-unified-top-card__job-title",
                             ".jobs-unified-top-card__job-title", "h1")
        company = self.text_of(".job-details-jobs-unified-top-card__company-name",
                               ".jobs-unified-top-card__company-name")
        if self.is_blacklisted(title, company):
            return self.record(job_id, title, company, url, "skipped", "blacklisted")
        btn = self.page.locator("button.jobs-apply-button:visible").first
        # "Continue" = an Easy Apply draft left unfinished earlier
        label = btn.inner_text().lower() if btn.count() else ""
        if "easy apply" not in label and "continue" not in label:
            return self.record(job_id, title, company, url, "skipped", "no Easy Apply / already applied")
        btn.click()
        status, reason = self.easy_apply()
        self.record(job_id, title, company, url, status, reason)
        self.pause(2, 5)

    # ---------- Easy Apply form ----------
    def easy_apply(self):
        modal = self.page.locator(MODAL).first
        try:
            modal.wait_for(state="visible", timeout=10000)
        except Exception:
            return "failed", "Easy Apply window did not open"
        errors_in_a_row = 0
        for _ in range(15):
            self.pause(1, 2)
            self.maybe_upload_resume(modal)
            self.fill_fields(modal)
            submit = modal.locator("button[aria-label='Submit application']")
            if submit.count():
                self.uncheck_follow(modal)
                if self.dry_run:
                    self.discard()
                    return "dry-run", ""
                submit.click()
                ok, why = self.wait_for_confirmation()
                if ok:
                    self.close_dialog()
                    return "applied", ""
                self.discard()
                return "failed", why
            nxt = modal.locator("button[aria-label='Review your application'], "
                                "button[aria-label='Continue to next step']").first
            if not nxt.count():
                break
            nxt.click()
            self.pause(1, 2)
            if modal.locator(".artdeco-inline-feedback--error:visible").count():
                errors_in_a_row += 1
                if errors_in_a_row >= 3:
                    self.discard()
                    return "failed", "could not answer required questions"
            else:
                errors_in_a_row = 0
        self.discard()
        return "failed", "unexpected form layout"

    def fill_fields(self, modal):
        # Text / number inputs and text areas
        fields = modal.locator("input[type='text'], input[type='tel'], input[type='email'], "
                               "input[type='number'], input:not([type]), textarea")
        for i in range(fields.count()):
            f = fields.nth(i)
            try:
                if not f.is_visible() or not f.is_editable() or f.input_value().strip():
                    continue
                q = self.label_of(f)
                numeric = f.get_attribute("type") == "number" or "numeric" in (f.get_attribute("id") or "")
                ans = self.answer_for(q, numeric)
                if f.get_attribute("role") == "combobox":
                    f.press_sequentially(ans, delay=80)
                    self.pause(1, 2)
                    f.press("ArrowDown")
                    f.press("Enter")
                else:
                    f.fill(ans)
            except Exception as e:
                self.log.debug("text field: %s", e)

        # Drop-downs
        email = (self.cfg.get("profile") or {}).get("email", "").lower()
        selects = modal.locator("select")
        for i in range(selects.count()):
            s = selects.nth(i)
            try:
                if not s.is_visible():
                    continue
                options = s.evaluate("el => Array.from(el.options).map(o => o.text.trim())")
                if email and "email" in self.label_of(s).lower():
                    match = next((o for o in options if o.lower() == email), None)
                    if match:
                        s.select_option(label=match)
                    else:
                        self.log.warning("%s is not in LinkedIn's email list; using default.", email)
                    continue
                current = s.evaluate("el => el.selectedIndex > 0 ? el.options[el.selectedIndex].text : ''")
                if current and not current.lower().startswith("select"):
                    continue
                choice = self.pick_option(options, self.answer_for(self.label_of(s)))
                if choice:
                    s.select_option(label=choice)
            except Exception as e:
                self.log.debug("select: %s", e)

        # Radio button groups
        groups = modal.locator("fieldset:has(input[type='radio'])")
        for i in range(groups.count()):
            g = groups.nth(i)
            try:
                if g.locator("input[type='radio']:checked").count():
                    continue
                legend = g.locator("legend").first
                q = legend.inner_text() if legend.count() else self.label_of(g.locator("input").first)
                labels = g.locator("label")
                texts = [labels.nth(j).inner_text().strip() for j in range(labels.count())]
                choice = self.pick_option(texts, self.answer_for(q))
                if choice:
                    labels.nth(texts.index(choice)).click()
            except Exception as e:
                self.log.debug("radio: %s", e)

        # Consent / terms check boxes
        boxes = modal.locator("input[type='checkbox']")
        for i in range(boxes.count()):
            b = boxes.nth(i)
            try:
                if b.is_checked() or b.get_attribute("id") == "follow-company-checkbox":
                    continue
                if re.search(r"agree|acknowledge|consent|terms|confirm|certify", self.label_of(b), re.I):
                    bid = b.get_attribute("id")
                    if bid:
                        modal.locator(f"label[for='{bid}']").click()
                    else:
                        b.check(force=True)
            except Exception as e:
                self.log.debug("checkbox: %s", e)

    def maybe_upload_resume(self, modal):
        resume = self.resume_path
        uploads = modal.locator("input[type='file']")
        if not resume or not uploads.count():
            return
        # LinkedIn pre-selects your last used resume; only upload when nothing is selected.
        if modal.locator("[class*='document-upload-redesign-card__container--selected'], "
                         "input[type='radio'][id*='resume']:checked").count():
            return
        for i in range(uploads.count()):
            up = uploads.nth(i)
            if "cover" in self.label_of(up).lower():
                continue
            up.set_input_files(str(resume))
            self.pause(2, 3)
            return

    def uncheck_follow(self, modal):
        box = modal.locator("input#follow-company-checkbox")
        try:
            if box.count() and box.is_checked():
                modal.locator("label[for='follow-company-checkbox']").click()
        except Exception:
            pass

    def wait_for_confirmation(self, timeout=15):
        """Only count an application once LinkedIn says it was sent."""
        end = time.time() + timeout
        while time.time() < end:
            time.sleep(1)
            try:
                text = " ".join(self.page.locator(
                    "[role='dialog'], [role='alert'], .artdeco-toasts_toasts").all_inner_texts()).lower()
            except Exception:
                continue
            if "application was sent" in text or "application submitted" in text:
                return True, ""
            if "job is now closed" in text or "no longer accepting" in text:
                return False, "job closed before submitting"
        return False, "LinkedIn did not confirm the submission"

    def clear_leftover_dialogs(self):
        """Close anything left open (e.g. 'Save this application?') so it can't block the next click."""
        for _ in range(3):
            discard = self.page.locator("button[data-control-name='discard_application_confirm_btn'], "
                                        "[role='alertdialog'] button:has-text('Discard'), "
                                        "[role='dialog'] button:has-text('Discard')").first
            try:
                if discard.count() and discard.is_visible():
                    discard.click(timeout=3000)
                elif self.page.locator("[role='dialog']:visible, [role='alertdialog']:visible").count():
                    self.page.keyboard.press("Escape")
                else:
                    return
            except Exception:
                self.page.keyboard.press("Escape")
            self.pause(1, 1.5)

    def close_dialog(self):
        try:
            self.page.locator("button[aria-label='Dismiss']").first.click(timeout=3000)
        except Exception:
            pass

    def discard(self):
        try:
            if not self.page.locator(MODAL).count():
                return
            self.close_dialog()
            self.pause(1, 2)
        except Exception:
            pass
        self.clear_leftover_dialogs()
