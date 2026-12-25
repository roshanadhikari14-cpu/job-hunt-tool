"""Read the email a LinkedIn member shows you in their Contact info (your own logged-in session).

  python profile_email.py https://www.linkedin.com/in/<slug>/ [more profile URLs...]

LinkedIn only shows an email when the member has chosen to share it with you (usually 1st-degree
connections). Nothing is guessed. Prints the email only; add --save to also put it in the Mail tab.
"""
import re
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import yaml
from playwright.sync_api import sync_playwright

import main

ROOT = Path(__file__).resolve().parent
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")


def lookup(page, url):
    slug = re.search(r"linkedin\.com/in/([^/?#]+)", url).group(1)
    base = f"https://www.linkedin.com/in/{slug}/"
    page.goto(base, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(5000)
    top = page.locator("main").first.inner_text(timeout=10000) if page.locator("main").count() else ""
    lines = [l.strip() for l in top.split("\n") if l.strip()]
    name = lines[0] if lines else slug
    headline = next((l for l in lines[1:6] if len(l) > 12 and not re.match(r"^(·|\d)", l)), "")
    try:   # the new layout opens Contact info only from the link on the profile
        page.locator("a:has-text('Contact info'), button:has-text('Contact info')").first.click(timeout=10000)
    except Exception:
        page.goto(base + "overlay/contact-info/", wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(4000)
    box = page.locator("[role=dialog]").filter(has_text="Contact info")
    if not box.count():
        box = page.locator("[role=dialog]:has(a[href*='/in/'])")
    text = box.first.inner_text(timeout=10000) if box.count() else page.inner_text("body")
    mails = [h.split(":", 1)[1] for h in page.eval_on_selector_all(
        "a[href^='mailto:']", "els => els.map(a => a.getAttribute('href'))")]
    mails = sorted({m.lower() for m in mails + EMAIL.findall(text)})
    return {"url": base, "name": name, "headline": headline, "emails": mails,
            "contact_info": re.sub(r"\n+", " | ", text)[:600]}


def save(r):
    if not r["emails"]:
        return
    with sqlite3.connect(ROOT / "applications.db", timeout=30) as con:
        for a in r["emails"]:
            con.execute("""INSERT OR IGNORE INTO outreach (email, name, first_name, company, title, location, linkedin,
                           email_status, source, added_at, status) VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (a, r["name"], r["name"].split()[0].title() if r["name"] else "", "", r["headline"], "",
                         r["url"], "shown in LinkedIn contact info", "LinkedIn profile", datetime.now().isoformat(timespec="seconds"), "new"))


if __name__ == "__main__":
    cfg = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    with sync_playwright() as p:
        ctx = main.launch(p, cfg.get("browser") or {}, headless=False, background=True)
        page = ctx.new_page()
        keep = "--save" in sys.argv          # only add to the Mail tab when asked
        for u in [a for a in sys.argv[1:] if a != "--save"]:
            try:
                r = lookup(page, u)
                if keep:
                    save(r)
                print(f"{r['name']} | {r['headline']}\n  emails: {', '.join(r['emails']) or 'none shown'}\n  contact info: {r['contact_info']}")
            except Exception as e:
                print(f"{u}: failed ({e})")
        ctx.close()
