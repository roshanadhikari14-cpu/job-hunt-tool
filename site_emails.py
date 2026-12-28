"""Email addresses that colleges publish on their own websites.

For every institution in config `colleges.institutions` this reads the homepage plus its Contact, Careers,
Recruitment/HR, Admissions and Placement pages (same website only, at most `max_pages` per institution) and
collects the email addresses printed there. Nothing is guessed, nothing is checked against mail servers,
no LinkedIn, no proxies: only addresses the institution shows publicly.

Results go to the `site_emails` table and, for the useful kinds (HR / recruitment, placement / corporate
relations, admissions, office of the leadership, general enquiries), into the Mail tab's `outreach` table
with status 'new'. Nothing is drafted or sent automatically.

  python site_emails.py            run for all institutions
  python site_emails.py "UPES"     run for institutions whose name contains this text
"""
import logging
import re
import sqlite3
import sys
import time
from datetime import datetime
from html import unescape
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
import yaml

ROOT = Path(__file__).resolve().parent
DB = ROOT / "applications.db"
log = logging.getLogger("site_emails")

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/131.0 Safari/537.36")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
LINK = re.compile(r"""<a\b[^>]*href\s*=\s*["']([^"'#]+)[^>]*>(.*?)</a>""", re.I | re.S)
PAGE_WORDS = re.compile(r"contact|career|recruit|jobs?\b|vacanc|work with us|join us|human resource|\bhr\b|"
                        r"admission|placement|corporate relation|industry|about", re.I)
BAD_EMAIL = re.compile(r"\.(png|jpe?g|gif|svg|webp|css|js)$|example\.|sentry|wixpress|domain\.com|"
                       r"^(no-?reply|donotreply|webmaster|privacy|abuse)@", re.I)
# What the address is for, judged from the address itself and the text around it.
KINDS = [
    ("Placement / Corporate relations", r"placement|tpo|\bcrc\b|corporate|industry|career ?(service|development)|internship"),
    ("HR / Recruitment", r"\bhr\b|hr[._-]|human ?resource|recruit|career|jobs?\b|talent|hiring|vacanc|establishment"),
    ("Leadership office", r"registrar|\bvc\b|vice ?chancellor|pro ?vc|president|provost|director|dean|chancellor"),
    ("Admissions", r"admission|enrol|outreach|enquir|inquir"),
    ("General", r"\binfo\b|info@|contact|office|helpdesk|connect|reach"),
]
SKIP_KIND = re.compile(r"exam|result|ragging|grievance|griev|library|hostel|fee|accounts?@|finance|scholarship|"
                       r"anti|ombuds|icc|posh|sc-?st|obc|rti|alumni|student|support@|it@|tender|purchase|media|"
                       r"press|research|journal|conference|ethics|clinic|hospital|opd|transport", re.I)


def kind_of(addr, context):
    if SKIP_KIND.search(addr):
        return None
    local = re.sub(r"[._-]", " ", addr.split("@")[0])
    for text in (local, context[-60:]):     # the address decides; the text before it only if the address is vague
        for name, pat in KINDS:
            if re.search(pat, text, re.I):
                return name
    return "Other"


# Only these go into the Mail tab; admissions / other inboxes stay in site_emails for reference.
MAIL_KINDS = {"HR / Recruitment", "Placement / Corporate relations", "Leadership office", "General"}
NOT_FOR_MAIL = re.compile(r"security|catering|store|building|\bpso|coe|legal|\bict|sports|trainer|softskill|aptitude|"
                          r"faculty|medicine|phd|giving|studyabroad|financial|scholar|exam|evaluat|acad|sap\.|anc@|"
                          r"(^|[._-])(pa|ps|psc|osd|jr|executive\d*|officer\d*)([._-]|\d|@)|^pato|^psto|\d@", re.I)
TOP_OFFICE = re.compile(r"^(info|contact|enquiry|vc|vc-office|registrar|registrar-office|reg|office\.reg|director|"
                        r"head\.[a-z]+|director\.[a-z]+|careers?|hr|hroffice|head\.hr|manager\.hr|recruitment|"
                        r"placements?|place|campusrecruitment|careerservices|pesuplacements|[a-z]+\.placement)@", re.I)


def mail_worthy(addr, kind, context):
    """Inboxes worth writing to about a job: HR / careers (not faculty hiring), placement & career-services
    heads, and the main offices. Personal addresses only when the page names them as placement / career heads."""
    if kind not in MAIL_KINDS or NOT_FOR_MAIL.search(addr):
        return False
    if re.search(r"professor|faculty|lab assistant", context, re.I):
        return False
    if TOP_OFFICE.search(addr):
        return True
    return kind == "Placement / Corporate relations" and bool(
        re.search(r"(director|head|manager|dean)\b.{0,30}(placement|career)|(placement|career).{0,30}(director|head|manager)",
                  context, re.I))


def db():
    con = sqlite3.connect(DB, timeout=30)
    con.execute("""CREATE TABLE IF NOT EXISTS site_emails (
        email TEXT PRIMARY KEY, org TEXT, kind TEXT, page TEXT, context TEXT, location TEXT, found_at TEXT)""")
    return con


def root_domain(host):
    parts = host.lower().replace("www.", "").split(".")
    # keep e.g. "upes.ac.in", "christuniversity.in", "mastersunion.org"
    return ".".join(parts[-3:]) if len(parts) >= 3 and parts[-2] in ("ac", "edu", "co", "org", "gov") else ".".join(parts[-2:])


def fetch(session, url):
    r = session.get(url, timeout=25, allow_redirects=True)
    if r.status_code >= 400 or "html" not in r.headers.get("content-type", "html"):
        return None, url
    return r.text, r.url


def emails_in(html):
    """[(email, context)] for addresses printed on the page or in mailto: links."""
    found = {}
    for m in re.finditer(r"mailto:([^\"'?>\s]+)", html, re.I):
        found.setdefault(unescape(m.group(1)).strip().lower(), "")
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.I | re.S)
    text = unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"\s+", " ", text)
    for m in EMAIL.finditer(text):
        addr = m.group(0).strip(".").lower()
        ctx = text[max(0, m.start() - 90): m.start()].strip()
        if not found.get(addr):
            found[addr] = ctx
    return [(a, c) for a, c in found.items() if EMAIL.fullmatch(a) and not BAD_EMAIL.search(a)]


def crawl(session, inst, max_pages):
    start = inst.get("site")
    host = root_domain(urlparse(start).netloc)
    queue, seen, out = [start] + list(inst.get("extra_pages") or []), set(), {}
    while queue and len(seen) < max_pages:
        url = queue.pop(0)
        key = url.split("#")[0].rstrip("/")
        if key in seen:
            continue
        seen.add(key)
        try:
            html, final = fetch(session, url)
        except Exception as e:
            log.info("%s: could not open %s (%s)", inst["name"], url, type(e).__name__)
            continue
        if not html:
            continue
        for addr, ctx in emails_in(html):
            out.setdefault(addr, (final, ctx))
        if len(seen) == 1:      # from the homepage, queue the relevant pages of the same site
            for href, label in LINK.findall(html):
                label = re.sub(r"<[^>]+>|\s+", " ", unescape(label)).strip()
                link = urljoin(final, href.strip())
                if not link.startswith("http") or link.lower().endswith((".pdf", ".jpg", ".png", ".doc", ".docx")):
                    continue
                if root_domain(urlparse(link).netloc) != host and not urlparse(link).netloc.endswith(host):
                    continue
                if PAGE_WORDS.search(label) or PAGE_WORDS.search(urlparse(link).path.replace("-", " ")):
                    if re.search(r"student|alumni|exam|result|news|event|blog|login", label + link, re.I):
                        continue
                    queue.append(link)
        time.sleep(1.5)
    # keep only the institution's own addresses (its domain or a subdomain)
    own = {a: v for a, v in out.items() if a.split("@")[1].endswith(host)}
    return own, len(seen)


def add_to_mail_tab(con, addr, org, kind, location, page):
    local = addr.split("@")[0]
    person = re.fullmatch(r"([a-z]{2,})[._]([a-z]{2,})", local)
    name = f"{person.group(1).title()} {person.group(2).title()}" if person else f"{kind} team"
    first = person.group(1).title() if person else "Team"
    con.execute(SCHEMA_OUTREACH)
    cur = con.execute(
        """INSERT OR IGNORE INTO outreach (email, name, first_name, company, title, location, linkedin,
           email_status, source, added_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
        (addr, name, first, org, kind, location, "", "published on website", page,
         datetime.now().isoformat(timespec="seconds"), "new"))
    return cur.rowcount


SCHEMA_OUTREACH = """CREATE TABLE IF NOT EXISTS outreach (
    email TEXT PRIMARY KEY, name TEXT, first_name TEXT, company TEXT, title TEXT, location TEXT,
    linkedin TEXT, email_status TEXT, source TEXT, added_at TEXT,
    research TEXT, researched_at TEXT, angle TEXT, relevance TEXT,
    subject TEXT, body TEXT, drafted_at TEXT, edited INTEGER DEFAULT 0, skip INTEGER DEFAULT 0,
    status TEXT DEFAULT 'new', sent_at TEXT, message_id TEXT, error TEXT,
    reply_at TEXT, reply_from TEXT, reply_snippet TEXT)"""


def run(config=None, only=""):
    cfg = config or yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    ccfg = cfg.get("colleges") or {}
    max_pages = int(ccfg.get("email_pages", 8))
    session = requests.Session()
    session.headers["User-Agent"] = UA
    total = mail = 0
    now = datetime.now().isoformat(timespec="seconds")
    with db() as con:
        for inst in ccfg.get("institutions") or []:
            if only and only.lower() not in inst["name"].lower():
                continue
            # careers pages the job search already found for this institution
            known = [r[0].split("#")[0] for r in con.execute(
                "SELECT DISTINCT url FROM jobs WHERE portal='college' AND company=? AND url NOT LIKE '%.pdf'", (inst["name"],))]
            inst = {**inst, "extra_pages": ([inst["careers"]] if inst.get("careers") else []) + known[:4]}
            max_pages_inst = max_pages + len(inst["extra_pages"])
            try:
                found, pages = crawl(session, inst, max_pages_inst)
            except Exception as e:
                log.warning("%s: email search failed: %s", inst["name"], e)
                continue
            new = []
            for addr, (page, ctx) in found.items():
                kind = kind_of(addr, ctx)
                if not kind:
                    continue
                cur = con.execute("INSERT OR IGNORE INTO site_emails VALUES (?,?,?,?,?,?,?)",
                                  (addr, inst["name"], kind, page, ctx[-90:], inst.get("location", ""), now))
                if cur.rowcount:
                    new.append(addr)
                    total += 1
                    if mail_worthy(addr, kind, ctx):
                        mail += add_to_mail_tab(con, addr, inst["name"], kind, inst.get("location", ""), page)
            con.commit()                 # save per institution: an open write would lock the database for hours
            log.info("%s: %d pages read, %d new email addresses %s", inst["name"], pages, len(new),
                     ", ".join(new[:6]))
    log.info("Website emails: %d new addresses, %d added to the Mail tab", total, mail)
    return total


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s %(message)s")
    run(only=sys.argv[1] if len(sys.argv) > 1 else "")
