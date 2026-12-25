"""LinkedIn hiring posts: recruiters and hiring managers who post "we're hiring ... send your CV to x@y.com".

Searches LinkedIn *posts* (not the Jobs tab) from the past week for your keywords, in your own logged-in
session at a normal reading pace, and keeps posts that
  * mention one of your roles (search.title_must_include / keywords) and not a blacklisted one,
  * are about India / your locations, and
  * contain an email address written in the post.
Each such post is saved to the `li_posts` table (shown on the dashboard's Hiring posts panel), and its
email addresses are added to the Mail tab (status 'new'). Nothing is sent automatically.
"""
import hashlib
import json
import logging
import random
import re
from datetime import datetime
from urllib.parse import quote

log = logging.getLogger("li_posts")

EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
HIRING = re.compile(r"hiring|we.?re looking|looking for|opening|vacanc|join (our|the) team|opportunit|"
                    r"send (your )?(cv|resume)|share (your )?(cv|resume|profile)|apply|position|role", re.I)
INDIA = re.compile(r"india|bangalore|bengaluru|dehradun|uttarakhand|remote|work from home|wfh|gurgaon|gurugram|"
                   r"delhi|ncr|noida|mumbai|pune|hyderabad|chennai|kolkata|jaipur|ahmedabad|chandigarh|pan.?india|"
                   r"\.in\b|lpa|₹|\binr\b", re.I)
NOT_HIRING = re.compile(r"open to work|#opentowork|actively (looking|exploring)|looking for (my|a) (next|new) (role|opportunit)|"
                        r"exploring (my )?next|we help (businesses|companies)|attention tpos|hire (our|talented) (students|graduates)|"
                        r"campus (placements?|hiring) 20\d\d|b(ú|u)squeda|let.s connect", re.I)
JUNK_EMAIL = re.compile(r"\.(png|jpe?g|gif|svg|webp)$|example\.|^(no-?reply|donotreply)@", re.I)

# One entry per post: its text, the author's profile link and the header lines (name, headline, age).
POSTS_JS = r"""() => {
  const out = [];
  document.querySelectorAll('[data-testid="expandable-text-box"]').forEach(box => {
    let el = box, author = null;
    for (let i = 0; i < 14 && el && !author; i++) {
      el = el.parentElement;
      if (!el) break;
      author = el.querySelector('a[href*="/in/"][aria-label], a[href*="/company/"][aria-label]');
    }
    const head = el ? (el.innerText || '').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 6) : [];
    const mails = [...box.querySelectorAll('a[href^="mailto:"]')].map(a => a.getAttribute('href').slice(7));
    out.push({text: box.innerText || '', mails,
              author: author ? author.getAttribute('aria-label') : '',
              author_url: author ? author.href.split('?')[0] : '', head});
  });
  return out;
}"""


class LinkedInPosts:
    def __init__(self, ctx, config, tracker):
        self.cfg = config.get("linkedin_posts") or {}
        self.search = config.get("search") or {}
        self.ctx = ctx
        self.tracker = tracker
        must = self.search.get("title_must_include") or []
        self.role_re = re.compile("|".join(re.escape(w) for w in must + list(self.search.get("keywords") or [])), re.I) \
            if must else None
        bl = self.search.get("blacklist_title") or []
        self.black_re = re.compile(r"\b(" + "|".join(re.escape(w) for w in bl) + r")\b", re.I) if bl else None

    def queries(self):
        qs = list(self.cfg.get("queries") or [])
        for kw in self.search.get("keywords") or []:
            qs.append(f'hiring "{kw}"')
        return list(dict.fromkeys(qs))

    def run(self):
        if not self.cfg.get("enabled", True):
            return 0
        page = self.ctx.new_page()
        posts = mails = 0
        try:
            for q in self.queries():
                try:
                    p, m = self.one(page, q)
                    posts += p
                    mails += m
                except Exception as e:
                    log.warning("Post search '%s' failed: %s", q, e)
                    if "ERR_" in str(e) or "Timeout" in str(e):
                        continue
                page.wait_for_timeout(random.randint(4000, 8000))
        finally:
            page.close()
        log.info("LinkedIn posts: %d new hiring posts with an email, %d new emails added to the Mail tab", posts, mails)
        return posts

    def one(self, page, q):
        url = ("https://www.linkedin.com/search/results/content/?keywords=" + quote(q)
               + "&datePosted=%22" + self.cfg.get("date_posted", "past-week") + "%22&sortBy=%22date_posted%22")
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(random.randint(5000, 7000))
        for _ in range(int(self.cfg.get("scrolls", 8))):        # each scroll loads a few more posts
            page.mouse.wheel(0, random.randint(1300, 1800))
            page.wait_for_timeout(random.randint(1800, 3000))
            more = page.locator("button:has-text('Show more results')")
            if more.count():
                try:
                    more.first.click(timeout=3000)
                    page.wait_for_timeout(2500)
                except Exception:
                    pass
        new_posts = new_mails = 0
        for post in page.evaluate(POSTS_JS):
            text = post["text"].strip()
            addrs = {a.strip().lower().rstrip(".") for a in post["mails"] + EMAIL.findall(text)}
            addrs = sorted(a for a in addrs if EMAIL.fullmatch(a) and not JUNK_EMAIL.search(a))
            if not addrs or not HIRING.search(text):
                continue
            if self.role_re and not self.role_re.search(text):
                continue
            if not INDIA.search(text + " " + " ".join(addrs)):
                continue
            if NOT_HIRING.search(text[:600]):
                continue
            opening = " ".join([l for l in text.split("\n") if l.strip()][:2])[:200]
            if self.black_re and self.black_re.search(opening):        # e.g. "WE'RE HIRING | Senior Java Software Developer"
                continue
            name = re.sub(r"^View (company: )?|[’']s profile$|,.*$", "", post["author"] or "").strip() \
                or (post["head"][0] if post["head"] else "")
            start = text[:60]
            headline = next((h for h in post["head"][1:] if 15 < len(h) < 160 and h[:60] not in start
                             and start not in h and not re.match(r"^\d+\s?[hdwmo]", h)
                             and not re.search(r"hiring|what you", h, re.I)), "")
            posted = next((h.split("•")[0].strip() for h in post["head"] if re.match(r"^\d+\s?[hdwmo]", h)), "")
            key = hashlib.sha1(re.sub(r"\W+", "", text[:300]).encode()).hexdigest()[:16]   # same post reshared = one
            added = self.save(key, name, post["author_url"], headline, posted, text, addrs, q)
            if added is None:
                continue
            new_posts += 1
            new_mails += added
        if new_posts:
            log.info("'%s': %d new hiring posts with emails", q, new_posts)
        return new_posts, new_mails

    def save(self, key, name, author_url, headline, posted, text, addrs, q):
        import sqlite3
        from pathlib import Path
        db = Path(__file__).resolve().parent.parent / "applications.db"
        now = datetime.now().isoformat(timespec="seconds")
        with sqlite3.connect(db, timeout=30) as con:
            con.execute("""CREATE TABLE IF NOT EXISTS li_posts (key TEXT PRIMARY KEY, author TEXT, author_url TEXT,
                headline TEXT, posted TEXT, text TEXT, emails TEXT, query TEXT, found_at TEXT)""")
            if con.execute("SELECT 1 FROM li_posts WHERE key=?", (key,)).fetchone():
                return None
            con.execute("INSERT INTO li_posts VALUES (?,?,?,?,?,?,?,?,?)",
                        (key, name, author_url, headline, posted, text[:4000], json.dumps(addrs), q, now))
            role = re.search(r"(?im)^.*\b(hiring|position|role|opening)\b.*$", text)
            title = (role.group(0) if role else headline)[:150]
            company = company_of(headline, addrs[0])
            n = 0
            for a in addrs:
                n += con.execute(
                    """INSERT OR IGNORE INTO outreach (email, name, first_name, company, title, location, linkedin,
                       email_status, source, added_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                    (a, name or a.split("@")[0], (name.split() or ["there"])[0].title(), company, title, "",
                     author_url, "written in LinkedIn post", "LinkedIn post: " + q, now, "new")).rowcount
            return n


FREE_MAIL = {"gmail.com", "yahoo.com", "outlook.com", "hotmail.com", "rediffmail.com", "yahoo.co.in", "icloud.com"}


def company_of(headline, addr):
    m = re.search(r"\b(?:at|@)\s+([A-Z][\w&.' -]{2,40})", headline or "")
    if m:
        return m.group(1).strip(" .|-")
    dom = addr.split("@")[1].lower()
    if dom in FREE_MAIL:
        return ""
    return dom.split(".")[0].replace("-", " ").title()
