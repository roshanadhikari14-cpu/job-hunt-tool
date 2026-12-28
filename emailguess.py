"""Guessed emails for LinkedIn hiring posts that give a person and a company but no email.

One guess at a time, never all patterns at once (a batch of wrong addresses bounces and can get Gmail blocked):
  1. The company's own pattern, learned from real addresses at that domain in the database / Mail tab.
  2. Otherwise the pattern most common across the whole database.
  3. Bounced -> the next pattern goes out on a later day.  No bounce after VERIFY_DAYS -> verified, and the
     pattern is saved for that domain so every later guess there is right first time.
"""
import json
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta

import dbcontacts as dbc
from dbcontacts import now, q

VERIFY_DAYS = 2          # no bounce this long after sending = the address works
DAY_CAP = 8              # guessed addresses sent a day, so bounces stay a small share of all mail
TLDS = ("com", "in", "co.in", "io", "ai", "co", "tech", "org")
SKIP_DOMAINS = {"lnkd.in", "linkedin.com", "bit.ly", "forms.gle", "google.com", "gmail.com", "naukri.com", "instagram.com",
                "youtube.com", "wa.me", "t.co", "x.com", "twitter.com", "facebook.com", "indeed.com"}
SUFFIX = re.compile(r"\b(private|pvt|limited|ltd|llp|inc|corp(oration)?|technologies|technology|tech|solutions|services|"
                    r"india|global|group|holdings?|labs?|software|consulting|ventures|foundation|the|and|co)\b\.?", re.I)

# The six formats, plus two common ones.  f/l = first letter.
PATTERNS = {
    "first.last": lambda f, l: f"{f}.{l}",
    "flast": lambda f, l: f"{f[0]}{l}",
    "first": lambda f, l: f,
    "f.last": lambda f, l: f"{f[0]}.{l}",
    "firstlast": lambda f, l: f"{f}{l}",
    "first.l": lambda f, l: f"{f}.{l[0]}",
    "firstl": lambda f, l: f"{f}{l[0]}",
    "first_last": lambda f, l: f"{f}_{l}",
}


def init():
    with dbc.db() as con:
        con.execute("""CREATE TABLE IF NOT EXISTS email_patterns (domain TEXT PRIMARY KEY, pattern TEXT, verified INTEGER,
                       source TEXT, samples INTEGER, updated TEXT)""")
        con.execute("""CREATE TABLE IF NOT EXISTS email_guesses (key TEXT PRIMARY KEY, person TEXT, company TEXT, domain TEXT,
                       first TEXT, last TEXT, tried TEXT DEFAULT '[]', current TEXT, pattern TEXT, state TEXT,
                       sent_at TEXT, updated TEXT)""")


def _ascii(s):
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


def split_name(name):
    """('ravi', 'sharma') from 'Dr. Ravi K. Sharma, PhD'; None when there is no usable surname."""
    name = re.sub(r"\(.*?\)|,.*$", "", name or "")
    parts = [re.sub(r"[^a-z]", "", _ascii(p)) for p in name.split()]
    parts = [p for p in parts if p and p not in {"dr", "mr", "ms", "mrs", "prof", "ca", "er"}]
    parts = [p for p in parts if len(p) > 1] or parts
    if len(parts) < 2:
        return None
    return parts[0], parts[-1]


def which(local, first, last):
    local = local.lower()
    for k, fn in PATTERNS.items():
        if fn(first, last) == local:
            return k
    return None


def _known(domain=None):
    """(name, email) pairs from addresses that did not bounce."""
    like = ("%@" + domain,) if domain else ("%@%",)
    rows = q("SELECT name, email FROM dbc WHERE email LIKE ? AND name<>'' AND state<>'bounced'", like)
    rows += q("SELECT name, email FROM outreach WHERE email LIKE ? AND name<>'' AND COALESCE(status,'')<>'bounced'", like)
    return rows


_global = None


def global_order():
    """Patterns ordered by how often they occur across all company addresses in the database."""
    global _global
    if _global is None:
        c = Counter()
        for r in _known():
            if dbc.PERSONAL.search(r["email"]):
                continue
            n = split_name(r["name"])
            k = n and which(r["email"].split("@")[0], *n)
            if k:
                c[k] += 1
        _global = [k for k, _ in c.most_common()] + [k for k in PATTERNS if k not in c]
    return _global


def learn(domain):
    """The domain's own pattern: saved/verified one first, else the majority among known addresses there."""
    saved = q("SELECT pattern FROM email_patterns WHERE domain=?", (domain,))
    if saved:
        return saved[0]["pattern"], "verified earlier"
    c = Counter()
    for r in _known(domain):
        n = split_name(r["name"])
        k = n and which(r["email"].split("@")[0], *n)
        if k:
            c[k] += 1
    if c:
        k, n = c.most_common(1)[0]
        with dbc.db() as con:
            con.execute("INSERT OR REPLACE INTO email_patterns VALUES (?,?,0,'database',?,?)", (domain, k, n, now()))
        return k, f"{n} known address(es) at {domain}"
    return None, ""


def _words(company):
    company = re.sub(r"\(.*?\)", " ", company or "")
    return [w for w in re.sub(r"[^a-z0-9 ]", " ", SUFFIX.sub(" ", _ascii(company))).split() if len(w) > 1]


def _homepage_mentions(domain, phrase):
    """The site's homepage shows the company name (all its main words together, not just one)."""
    import requests
    try:
        t = requests.get("https://" + domain, timeout=8, headers={"User-Agent": "Mozilla/5.0"}).text[:80000].lower()
    except Exception:
        return False
    t = re.sub(r"[^a-z0-9]+", " ", _ascii(t))
    return f" {phrase} " in f" {t} "


def find_domain(company, ckey="", text=""):
    """The company's email domain: from the database, a site written in the post, or name.com/.in/... that takes mail."""
    if ckey:
        c = Counter(r["email"].split("@")[1].lower() for r in q("SELECT email FROM dbc WHERE ckey=? AND email LIKE '%@%'", (ckey,))
                    if not dbc.PERSONAL.search(r["email"]))
        if c:
            return c.most_common(1)[0][0], "database"
    words = _words(company)
    if not words:
        return None, ""
    for d in re.findall(r"\b(?:https?://)?(?:www\.)?([a-z0-9-]+(?:\.[a-z]{2,6}){1,2})\b", (text or "").lower()):
        if d not in SKIP_DOMAINS and any(w[:5] in d for w in words) and dbc.has_mail_server(d):
            return d, "website in the post"
    phrase = " ".join(words[:2])                  # e.g. "uni discovery": "uni" alone matches far too much
    stems = list(dict.fromkeys(["".join(words[:2]), "".join(words), "-".join(words[:2])] + ([words[0]] if len(words[0]) >= 5 else [])))
    for s in stems:
        if len(s) < 4:
            continue
        for t in TLDS:
            d = f"{s}.{t}"
            if dbc.has_mail_server(d) and _homepage_mentions(d, phrase):
                return d, "company website"
    return None, ""


def order_for(domain):
    own, why = learn(domain)
    rest = [k for k in global_order() if k != own]
    return ([own] if own else []) + rest, why


def address(g, pattern):
    return f"{PATTERNS[pattern](g['first'], g['last'])}@{g['domain']}"


def first_guess(key, person, company, ckey="", text=""):
    """The one address to try first for this post, or (None, reason)."""
    init()
    n = split_name(person)
    if not n:
        return None, "Only a first name in the post, so no email can be guessed"
    domain, dsrc = find_domain(company, ckey, text)
    if not domain:
        return None, "No email in the post, and the company's email domain could not be found"
    g = {"first": n[0], "last": n[1], "domain": domain}
    order, why = order_for(domain)
    for p in order:
        addr = address(g, p)
        if q("SELECT 1 FROM outreach WHERE email=? AND status='bounced'", (addr,)):
            continue
        with dbc.db() as con:
            con.execute("INSERT OR REPLACE INTO email_guesses (key, person, company, domain, first, last, tried, current, pattern, "
                        "state, updated) VALUES (?,?,?,?,?,?,?,?,?,'guessing',?)",
                        (key, person, company, domain, n[0], n[1], json.dumps([p]), addr, p, now()))
        how = f"pattern {p} ({why})" if why else f"pattern {p} (most common in your database)"
        return addr, f"Guessed email: {how}; domain from {dsrc}"
    return None, "Every guessed address at this company has bounced before"


def advance():
    """After sending: bounced -> queue the next pattern; quiet for VERIFY_DAYS -> verified (green), pattern saved."""
    init()
    out = {"verified": 0, "next": 0, "gave_up": 0}
    cutoff = (datetime.now() - timedelta(days=VERIFY_DAYS)).isoformat()
    for g in q("SELECT g.*, p.state pstate, p.sent_at psent, o.status ostatus FROM email_guesses g JOIN post_jobs p ON p.key=g.key "
               "LEFT JOIN outreach o ON o.email=g.current WHERE g.state='guessing'"):
        if g["pstate"] != "sent" or not g["psent"]:
            continue
        if g["ostatus"] == "bounced":
            tried = json.loads(g["tried"])
            nxt = next((p for p in order_for(g["domain"])[0] if p not in tried
                        and not q("SELECT 1 FROM outreach WHERE email=?", (address(g, p),))), None)
            with dbc.db() as con:
                if nxt and len(tried) < 4:          # at most 4 tries per person
                    a = address(g, nxt)
                    con.execute("UPDATE email_guesses SET tried=?, current=?, pattern=?, updated=? WHERE key=?",
                                (json.dumps(tried + [nxt]), a, nxt, now(), g["key"]))
                    con.execute("UPDATE post_jobs SET state='ready', email=?, sent_at=NULL, error='', reason=? WHERE key=?",
                                (a, f"Guessed email: {g['current']} bounced, now trying pattern {nxt}", g["key"]))
                    out["next"] += 1
                else:
                    con.execute("UPDATE email_guesses SET state='failed', updated=? WHERE key=?", (now(), g["key"]))
                    con.execute("UPDATE post_jobs SET reason=? WHERE key=?",
                                ("Guessed emails all bounced; apply through the post instead", g["key"]))
                    out["gave_up"] += 1
        elif g["psent"] < cutoff and g["ostatus"] != "bounced":
            with dbc.db() as con:
                con.execute("UPDATE email_guesses SET state='verified', updated=? WHERE key=?", (now(), g["key"]))
                con.execute("INSERT OR REPLACE INTO email_patterns VALUES (?,?,1,'verified by a sent email',1,?)",
                            (g["domain"], g["pattern"], now()))
            out["verified"] += 1
    return out


def guesses_sent_today():
    init()
    return q("SELECT COUNT(*) c FROM post_jobs WHERE email_from='guess' AND sent_at LIKE ?", (now()[:10] + "%",))[0]["c"]


def states():
    """key -> guessing / verified / failed, for colouring the posts tab."""
    init()
    return {r["key"]: r["state"] for r in q("SELECT key, state FROM email_guesses")}


if __name__ == "__main__":
    import sys
    init()
    if sys.argv[1:] == ["advance"]:
        print(advance())
    else:
        print("global pattern order:", global_order()[:6])


def report(force=False):
    """One-time email to the user (own Gmail) once the first guesses are settled: who was guessed, what happened,
    which company patterns were learned.  Sent when nothing sent is still waiting on the 2-day check."""
    import html
    from datetime import datetime as dt
    import reports
    import uni_jobs
    init()
    if dbc.get("guess_report_sent") and not force:
        return False
    rows = q("SELECT g.*, p.role, p.state pstate, p.sent_at, p.reason, o.status ostatus FROM email_guesses g "
             "JOIN post_jobs p ON p.key=g.key LEFT JOIN outreach o ON o.email=g.current ORDER BY g.updated")
    sent = [r for r in rows if r["sent_at"]]
    if not force and (not sent or any(r["state"] == "guessing" for r in sent)):
        return False
    E = lambda s: html.escape(str(s or ""))
    word = {"verified": "Works (no bounce)", "failed": "All guesses bounced", "guessing": "Waiting"}
    table = lambda cols, rs: ("<table><tr>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>"
                              + "".join("<tr>" + "".join(f"<td>{E(c)}</td>" for c in r) + "</tr>" for r in rs) + "</table>")
    pats = q("SELECT * FROM email_patterns ORDER BY verified DESC, updated DESC")
    n = lambda s: sum(1 for r in rows if r["state"] == s)
    doc = f"""<html><head><meta charset="utf-8"><style>{reports.CSS} td,th{{font-size:9px}}</style></head><body><div class="wrap">
<h1>Guessed emails report - {dt.now():%d %b %Y}</h1>
<p>LinkedIn hiring posts with a person and company but no email: the tool guessed one address at a time from the
company's email pattern, sent your application, and watched for bounces for {VERIFY_DAYS} days.</p>
{table(["What", "Count"], [("People guessed", len(rows)), ("Emails sent to a guess", len(sent)),
       ("Address works (no bounce)", n("verified")), ("All guesses bounced", n("failed")),
       ("Still waiting / not sent yet", n("guessing")), ("Company email patterns known", len(pats)),
       ("...of them confirmed by a sent email", sum(1 for p in pats if p["verified"]))])}
<h2>Each person</h2>
{table(["Person", "Company", "Role", "Domain", "Addresses tried", "Current address", "Result", "Sent"],
       [(r["person"], r["company"], r["role"], r["domain"], ", ".join(json.loads(r["tried"])), r["current"],
         "Bounced" if r["ostatus"] == "bounced" and r["state"] == "guessing" else word.get(r["state"], r["state"]),
         (r["sent_at"] or "not yet")[:16].replace("T", " ")) for r in rows])}
<h2>Company email patterns learned ({len(pats)})</h2>
<p>Used for every future guess at these companies. "verified" = confirmed by an email that did not bounce;
"database" = majority pattern among known addresses there.</p>
{table(["Domain", "Pattern", "Source", "Known addresses"], [(p["domain"], p["pattern"], p["source"], p["samples"]) for p in pats])}
<h2>Overall pattern order used when a company is unknown</h2><p>{E(", ".join(global_order()))}</p>
</div></body></html>"""
    pdf = reports._pdf(doc, f"Guessed_Emails_Report_{dt.now():%Y-%m-%d}.pdf")
    uni_jobs.mail([pdf], f"Guessed emails report - {n('verified')} working, {n('failed')} bounced, {len(pats)} company patterns",
                  "Attached: every guessed email, what happened (works / bounced), and the company email patterns collected.")
    dbc.put("guess_report_sent", dt.now().isoformat())
    return True
