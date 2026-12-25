"""Fit score: how well a job matches your profile, 0-100, with the reasons.

Free and local (no AI calls). Used to:
  * skip weak Naukri jobs before auto-applying (fit.min_score_to_apply in config.yaml)
  * show a score and its reasons on every dashboard card and in the CSV exports

Score parts (max points):
  role 35 · domain 20 · experience 15 · pay 15 · location 15, minus penalties for off-profile signals.
Every number and word list lives in config.yaml under `fit:` so it can be tuned without code changes.
"""
import functools
import re

DEFAULTS = {
    "min_score_to_apply": 60,
    # Hard limits: a job that breaks one is capped at HARD_CAP points, so it is never auto-applied.
    "min_pay_lpa": 15,             # skip if the top of the stated pay range is below this (undisclosed pay is allowed)
    "min_years_asked": 5,          # skip if the job asks at most this many years minus one (e.g. "2-4 yrs")
    "junior_titles": ["intern", "internship", "trainee", "fresher", "junior", "jr", "entry level", "assistant", "asst",
                      "associate", "executive", "coordinator", "officer", "analyst", "representative", "telecaller"],
    "senior_exceptions": ["associate director", "associate vice president", "avp", "executive director",
                          "chief executive", "executive vice president", "associate partner"],
    # Title words, strongest first. First tier that matches wins.
    "role_tiers": [
        [35, ["university partnership", "institutional partnership", "academic partnership", "university relations",
              "institution relations", "institute relations", "campus partnership", "education partnership",
              "alliances", "alliance manager", "partnerships manager", "partnership manager", "head of partnerships",
              "strategic partnership", "college partnership", "corporate relations", "industry relations"]],
        [30, ["partnership", "alliance", "university", "institution", "academic", "campus", "program head",
              "programme head", "head of programs", "head - program", "fellowship", "chief of staff",
              "corporate partnerships", "placements"]],
        [24, ["program manager", "programme manager", "program lead", "program director", "operations head",
              "head of operations", "senior operations manager", "learning program", "school operations"]],
        [16, ["operations manager", "project manager", "growth", "strategy", "business development", "expansion",
              "relationship", "outreach", "admission", "student recruitment", "enrolment", "enrollment"]],
    ],
    # Found in title, company or job description.
    "good_domains": ["education", "edtech", "university", "universities", "college", "school", "learning",
                     "academic", "students", "skilling", "upskilling", "training", "ngo", "non-profit", "nonprofit",
                     "csr", "social impact", "foundation", "institution", "campus", "higher education", "fellowship"],
    "off_domains": ["logistics", "line haul", "warehouse", "fulfilment", "fulfillment", "supply chain", "pharma",
                    "clinical", "insurance", "lending", "nbfc", "banking", "trading", "real estate", "construction",
                    "manufacturing plant", "aviation", "airline", "ticketing", "tourism", "hospitality", "restaurant",
                    "paid media", "performance marketing", "advertising", "ad operations", "media buying",
                    "sap", "cloud infrastructure", "devops", "software development", "semiconductor"],
    # Penalised if in the title: role is off-profile even when other words match.
    "title_penalties": [[20, ["technical", "engineer", "developer", "paid media", "advertising", "media buying",
                              "tourism", "aviation", "ticketing", "line haul", "fc operations", "warehouse",
                              "legal", "accounts", "payroll", "telecalling", "telesales", "inside sales"]],
                        [10, ["sales", "field", "intern", "trainee", "assistant", "coordinator", "executive",
                              "associate", "specialist"]]],
    "good_locations": ["remote", "work from home", "wfh", "bengaluru", "bangalore", "dehradun", "uttarakhand",
                       "india"],
}

LPA = re.compile(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)\s*(?:lacs?|lakhs?|lpa)", re.I)
HARD_CAP = 30
YEARS = re.compile(r"(\d+)\s*(?:-|to)\s*(\d+)\s*(?:yrs?|years?)", re.I)


def settings(cfg):
    s = dict(DEFAULTS)
    s.update((cfg or {}).get("fit") or {})
    return s


def _any(words, text):
    """Words found in text as whole words (plural allowed: partnership -> partnerships)."""
    # The plain substring check is fast and rules out almost every word before the regex runs.
    return [w for w in words if w in text and _word_re(w).search(text)]


@functools.lru_cache(maxsize=4096)
def _word_re(w):
    return re.compile(r"(?<![a-z])" + re.escape(w) + r"(?:s|es)?(?![a-z])")


# Generic words almost every job description contains ("Education: B.Tech", "training provided"),
# so they only count when they appear in the title or company name.
GENERIC_DOMAIN = {"education", "training", "learning", "foundation", "institution"}


def score(job, cfg, jd=""):
    """job: dict with title, company, location, salary, experience. Returns (score 0-100, [reasons])."""
    s = settings(cfg)
    title = (job.get("title") or "").lower()
    company = (job.get("company") or "").lower()
    where = (job.get("location") or "").lower()
    head = f"{title} {company}"
    body = (jd or "").lower()[:8000]
    answers = (cfg or {}).get("answers") or {}
    my_years = float(((cfg or {}).get("search") or {}).get("experience_years") or 7)
    current = float(answers.get("current ctc") or 0)
    reasons, total = [], 0

    # Role (35)
    role = 5
    for pts, words in s["role_tiers"]:
        hit = _any(words, title)
        if hit:
            role = pts
            reasons.append(f"+{pts} role: {hit[0]}")
            break
    else:
        reasons.append("+5 role: no partnership/program words in title")
    total += role

    # Domain (20): title/company is strong evidence; the description needs 2+ specific mentions.
    good_head, bad_head = _any(s["good_domains"], head), _any(s["off_domains"], head)
    good_body = [w for w in _any(s["good_domains"], body) if w not in GENERIC_DOMAIN]
    bad_body = _any(s["off_domains"], body)
    if bad_head:
        dom, why = 0, "off-profile: " + ", ".join(bad_head[:2])
    elif good_head:
        dom, why = (14, f"{good_head[0]} / also mentions {', '.join(bad_body[:2])}") if len(bad_body) >= 2 \
            else (20, ", ".join(good_head[:2]))
    elif len(good_body) >= 2:
        dom, why = (8, f"mentions {', '.join(good_body[:2])} and {', '.join(bad_body[:2])}") if len(bad_body) >= 2 \
            else (15, "mentions " + ", ".join(good_body[:3]))
    elif len(bad_body) >= 2:
        dom, why = 2, "off-profile: " + ", ".join(bad_body[:2])
    else:
        dom, why = 8, "unclear"
    total += dom
    reasons.append(f"+{dom} domain: {why}")

    # Experience (15)
    m = YEARS.search(job.get("experience") or "") or YEARS.search(jd or "")
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        exp = 15 if lo <= my_years <= hi else 8 if lo - 2 <= my_years <= hi + 3 else 0
        reasons.append(f"+{exp} experience: asks {lo}-{hi} yrs, you have {my_years:g}")
    else:
        exp = 9
        reasons.append("+9 experience: not stated")
    total += exp

    # Pay (15): upper end of the range vs current CTC
    m = LPA.search(job.get("salary") or "")
    if m:
        top = float(m.group(2))
        pay = 15 if top >= current else 9 if top >= current * 0.75 else 0 if top >= current * 0.5 else -8
        reasons.append(f"{pay:+d} pay: up to {top:g} LPA (you earn {current:g})")
    else:
        pay = 9
        reasons.append("+9 pay: not disclosed")
    total += pay

    # Location (15)
    loc = 15 if _any(s["good_locations"][:-1], where) else 8 if not where or "india" in where else 4
    total += loc
    reasons.append(f"+{loc} location: {job.get('location') or 'not stated'}")

    # Penalties
    for pts, words in s["title_penalties"]:
        hit = _any(words, title)
        if hit:
            total -= pts
            reasons.append(f"-{pts} title: {hit[0]}")
            break

    # Hard limits (pay and seniority)
    stops = hard_stops(job, cfg, jd, s)
    if stops:
        total = min(total, HARD_CAP)
        reasons.extend("✗ " + r for r in stops)

    return max(0, min(100, total)), reasons


def hard_stops(job, cfg, jd="", s=None):
    """Reasons the job is below the floor: pay under min_pay_lpa, or a junior / entry-level role."""
    s = s or settings(cfg)
    title = (job.get("title") or "").lower()
    out = []
    m = LPA.search(job.get("salary") or "")
    floor = float(s.get("min_pay_lpa") or 0)
    if m and floor and float(m.group(2)) < floor:
        out.append(f"pay up to {float(m.group(2)):g} LPA, below {floor:g} LPA")
    if not _any(s.get("senior_exceptions") or [], title):
        junior = _any(s.get("junior_titles") or [], title)
        if junior:
            out.append(f"junior title: {junior[0]}")
    m = YEARS.search(job.get("experience") or "") or YEARS.search(jd or "")
    need = int(s.get("min_years_asked") or 0)
    if m and need and int(m.group(2)) < need:
        out.append(f"entry/junior level: asks {m.group(1)}-{m.group(2)} yrs")
    return out


def verdict(points):
    return "Strong fit" if points >= 75 else "Good fit" if points >= 60 else "Weak fit" if points >= 45 else "Poor fit"
