"""Looks up work emails for the company contacts using an email-finder API (Apollo.io or Hunter.io).

  python emails.py      look up emails for contacts that haven't been checked yet, then rebuild the dashboard

Each contact is looked up once (successful or not), so credits are never spent twice on the same person.
"""
import json
import logging
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent
log = logging.getLogger("emails")


def tomba(cfg, person, company):
    """Tomba LinkedIn finder (https://github.com/tomba-io/linkedin-email-finder): profile URL -> work email."""
    req = urllib.request.Request(
        "https://api.tomba.io/v1/linkedin?" + urllib.parse.urlencode({"url": person["url"]}),
        headers={"X-Tomba-Key": cfg["api_key"], "X-Tomba-Secret": cfg.get("api_secret", ""),
                 "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        body = json.load(r)
    data = body.get("data") if isinstance(body.get("data"), dict) else body
    email = data.get("email") or ""
    status = (data.get("verification") or {}).get("status") or ""
    score = data.get("score")
    label = ", ".join(x for x in [status, f"confidence {score}%" if score else ""] if x)
    return email, label


def apollo(cfg, person, company):
    api_key = cfg["api_key"]
    body = {"linkedin_url": person["url"], "name": person["name"], "organization_name": company,
            "reveal_personal_emails": False}
    req = urllib.request.Request(
        "https://api.apollo.io/api/v1/people/match", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json", "Cache-Control": "no-cache", "X-Api-Key": api_key})
    with urllib.request.urlopen(req, timeout=30) as r:
        found = json.load(r).get("person") or {}
    email = found.get("email") or ""
    if "not_unlocked" in email:          # Apollo's placeholder when no credit was spent
        email = ""
    return email, found.get("email_status") or ""


def hunter(cfg, person, company):
    parts = person["name"].replace(",", " ").split()
    query = urllib.parse.urlencode({"company": company, "first_name": parts[0] if parts else "",
                                    "last_name": parts[-1] if len(parts) > 1 else "", "api_key": cfg["api_key"]})
    with urllib.request.urlopen("https://api.hunter.io/v2/email-finder?" + query, timeout=30) as r:
        data = json.load(r).get("data") or {}
    score = data.get("score")
    return data.get("email") or "", f"confidence {score}%" if score else ""


PROVIDERS = {"tomba": tomba, "apollo": apollo, "hunter": hunter}


def run(tracker, config):
    """Returns the number of emails found. Stops early on a bad key, no credits, or rate limiting."""
    cfg = config.get("email_finder") or {}
    api_key, name = cfg.get("api_key"), cfg.get("provider", "apollo")
    finder = PROVIDERS.get(name)
    if not cfg.get("enabled") or not api_key or not finder or (name == "tomba" and not cfg.get("api_secret")):
        log.info("Email finder not set up (add the API key%s under email_finder in config.yaml); skipping.",
                 " and secret" if name == "tomba" else "")
        return 0
    budget, found, checked = int(cfg.get("max_lookups_per_run", 25)), 0, 0
    companies = tracker.db.execute("SELECT key, name, people FROM companies").fetchall()
    for key, company, people_json in companies:
        people = json.loads(people_json or "[]")
        changed = False
        for person in people:
            if person.get("email_checked") or budget <= 0:
                continue
            try:
                email, status = finder(cfg, person, company)
            except urllib.error.HTTPError as e:
                detail = e.read()[:200].decode(errors="replace")
                if e.code in (401, 403, 429):
                    log.error("%s stopped (HTTP %s): %s", name, e.code, detail)
                    if changed:
                        tracker.db.execute("UPDATE companies SET people=? WHERE key=?", (json.dumps(people), key))
                        tracker.db.commit()
                    return found
                log.warning("%s: no match for %s (HTTP %s)", name, person["name"], e.code)
                email, status = "", ""
            except Exception as e:
                log.warning("%s lookup error for %s: %s", name, person["name"], e)
                continue
            budget -= 1
            checked += 1
            person.update(email_checked=True, email=email, email_status=status)
            changed = True
            if email:
                found += 1
                log.info("%s (%s): %s", person["name"], company, email)
        if changed:
            tracker.db.execute("UPDATE companies SET people=? WHERE key=?", (json.dumps(people), key))
            tracker.db.commit()
    log.info("Email lookup: %d checked, %d emails found.", checked, found)
    return found


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(sys.stdout)])
    from tracker import Tracker
    import dashboard

    t = Tracker(ROOT / "applications.db")
    run(t, yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8")))
    dashboard.build(t)
