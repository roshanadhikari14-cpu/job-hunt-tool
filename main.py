"""Job Auto-Apply: searches and applies to jobs on LinkedIn and Naukri.

Usage:
  python main.py --login          one-time: log in to each portal manually (session is saved)
  python main.py                  apply to jobs on all enabled portals
  python main.py --dry-run        fill forms but never submit
  python main.py --portal naukri  run one portal only
  python main.py --limit 2        cap applications per portal for this run (good for testing)
  python main.py --scan           only collect jobs + company contacts for the dashboard (no applying)
"""
import os
import threading

# Safety net: a run that hangs (e.g. the PC slept mid-run) ends itself after 5 hours,
# so it can never block the next day's scheduled run.
_watchdog = threading.Timer(5 * 3600, lambda: os._exit(3))
_watchdog.daemon = True
_watchdog.start()

# Keep Windows from sleeping while a run is in progress (sleep cuts the network mid-run).
# Released automatically when this process exits. The screen can still turn off.
if os.name == "nt":
    import ctypes
    ES_CONTINUOUS, ES_SYSTEM_REQUIRED = 0x80000000, 0x00000001
    ctypes.windll.kernel32.SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED)

import argparse  # noqa: E402
import logging  # noqa: E402
import sys  # noqa: E402
from datetime import datetime
from pathlib import Path

import yaml
from playwright.sync_api import sync_playwright
from playwright._impl._errors import TargetClosedError

import dashboard
import emails
import site_emails
from jobspy_source import JobSpySource
from people import PeopleFinder
from portals.iimjobs import IIMJobs
from portals.colleges import Colleges
from portals.li_posts import LinkedInPosts
import tracks
from portals import PORTALS
from tracker import Tracker

ROOT = Path(__file__).resolve().parent
LOGIN_PAGES = {
    "linkedin": "https://www.linkedin.com/login",
    "naukri": "https://www.naukri.com/nlogin/login",
}


def setup_logging():
    logs = ROOT / "logs"
    logs.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(levelname)s %(message)s",
        handlers=[
            logging.FileHandler(logs / f"run_{datetime.now():%Y-%m-%d}.log", encoding="utf-8"),
            logging.StreamHandler(sys.stdout),
        ],
    )


NETWORK_ERRORS = ("ERR_NAME_NOT_RESOLVED", "ERR_INTERNET_DISCONNECTED", "ERR_NETWORK_IO_SUSPENDED",
                  "ERR_NETWORK_CHANGED", "ERR_CONNECTION_RESET", "ERR_CONNECTION_TIMED_OUT",
                  "ERR_ADDRESS_UNREACHABLE", "ERR_TIMED_OUT", "Page.goto: Timeout")


def is_network_error(e):
    return any(code in str(e) for code in NETWORK_ERRORS)


def wait_for_internet(log, minutes=15):
    """Wait until Naukri and LinkedIn are reachable again. True if they came back in time."""
    import socket
    import time
    deadline = time.time() + minutes * 60
    while time.time() < deadline:
        try:
            for host in ("www.naukri.com", "www.linkedin.com"):
                socket.create_connection((host, 443), timeout=5).close()
            time.sleep(10)                         # let the connection settle
            return True
        except OSError:
            log.info("No internet; waiting for it to come back...")
            time.sleep(30)
    return False


def launch(p, browser_cfg, headless, background=False):
    kwargs = dict(
        user_data_dir=str(ROOT / browser_cfg.get("profile_dir", "browser_profile")),
        headless=headless,
        args=["--disable-blink-features=AutomationControlled"],
        ignore_default_args=["--enable-automation"],
    )
    if background:
        # A real (non-headless) window, parked off-screen: job sites keep working, your screen stays free.
        kwargs["args"] += ["--window-position=-32000,-32000", "--window-size=1366,900"]
        kwargs["viewport"] = {"width": 1366, "height": 860}
    else:
        kwargs["args"].append("--start-maximized")
        kwargs["no_viewport"] = True
    channel = browser_cfg.get("channel")
    if channel:
        try:
            return p.chromium.launch_persistent_context(channel=channel, **kwargs)
        except Exception as e:
            logging.warning("Could not start '%s' (%s); using bundled Chromium.", channel, e)
    return p.chromium.launch_persistent_context(**kwargs)


def main():
    ap = argparse.ArgumentParser(description="Auto-apply to jobs")
    ap.add_argument("--login", action="store_true", help="open portals to log in manually")
    ap.add_argument("--portal", choices=list(PORTALS), help="run only this portal")
    ap.add_argument("--dry-run", action="store_true", help="never submit applications")
    ap.add_argument("--headless", action="store_true", help="hide the browser window")
    ap.add_argument("--limit", type=int, help="max applications per portal for this run")
    ap.add_argument("--scan", action="store_true", help="collect jobs and contacts only, never apply")
    ap.add_argument("--no-people", action="store_true", help="skip looking up company contacts")
    ap.add_argument("--no-jobspy", action="store_true", help="skip the JobSpy search (Indeed/Glassdoor/Naukri)")
    ap.add_argument("--daily", action="store_true",
                    help="scheduler mode: run once per day, at the first chance after 8 AM")
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    args = ap.parse_args()

    # The scheduler fires hourly and on unlock/sign-in; only the first chance after 8 AM does the work.
    marker = ROOT / "logs" / "last_daily_run.txt"
    today = datetime.now().date().isoformat()
    if args.daily:
        if datetime.now().hour < 8:
            return
        if marker.exists() and marker.read_text().strip() == today:
            return

    setup_logging()
    log = logging.getLogger("main")
    cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8"))
    browser_cfg = cfg.get("browser") or {}
    names = [args.portal] if args.portal else [n for n in PORTALS if cfg["portals"].get(n, {}).get("enabled")]

    with sync_playwright() as p:
        if args.login:
            ctx = launch(p, browser_cfg, headless=False)
            for n in names:
                ctx.new_page().goto(LOGIN_PAGES[n])
            log.info("Log in to every opened tab, then CLOSE the browser window to save the session.")
            ctx.wait_for_event("close", timeout=0)
            log.info("Sessions saved. Scheduled runs will reuse them.")
            return

        tracker = Tracker(ROOT / "applications.db")
        dry = args.dry_run or cfg.get("dry_run", False)
        limit = 0 if args.scan else args.limit
        log.info("=== Run started (portals: %s, dry_run=%s, scan=%s) ===", ", ".join(names), dry, args.scan)
        dashboard.build(tracker, running=True)    # open dashboards start live-refreshing
        if not args.no_jobspy and not args.portal:
            try:
                JobSpySource(tracker, cfg).run()     # Indeed / Glassdoor / Naukri, no browser needed
                dashboard.build(tracker, running=True)
            except Exception:
                log.exception("JobSpy search crashed")
        ctx = launch(p, browser_cfg, headless=args.headless or browser_cfg.get("headless", False),
                     background=bool(browser_cfg.get("background")))
        closed = crashed = False
        for n in names:
            for attempt in range(1, 4):           # retry after internet drop-outs
                try:
                    PORTALS[n](ctx, cfg, tracker, dry_run=dry, limit=limit).run()
                    break
                except TargetClosedError:
                    log.error("The browser window was closed during the run; stopping.")
                    closed = True
                    break
                except Exception as e:
                    if is_network_error(e) and attempt < 3 and wait_for_internet(log):
                        log.warning("Internet dropped during %s; retrying (attempt %d of 3).", n, attempt + 1)
                        continue
                    log.exception("Portal %s crashed", n)
                    crashed = True
                    break
            if closed:
                break
        if not closed and not args.portal:
            # IIMjobs: collect for the dashboard, apply yourself. Colleges: their own LinkedIn jobs + careers pages.
            for name, step in (("IIMjobs", lambda: IIMJobs(ctx, cfg, tracker).run()),
                               ("Colleges", lambda: Colleges(ctx, cfg, tracker).run()),
                               ("LinkedIn posts", lambda: LinkedInPosts(ctx, cfg, tracker).run()),
                               ("Work from home / analyst searches", lambda: tracks.run(ctx, cfg, tracker))):
                if closed:
                    break
                try:
                    step()
                    dashboard.build(tracker, running=True)
                except TargetClosedError:
                    closed = True
                except Exception:
                    log.exception("%s search crashed", name)
            try:
                site_emails.run(cfg)                  # emails the colleges publish on their own websites
            except Exception:
                log.exception("Website email search crashed")
        if not closed and not args.no_people:
            try:
                PeopleFinder(ctx, cfg, tracker).run()
            except TargetClosedError:
                log.error("The browser window was closed during the run; stopping.")
            except Exception:
                log.exception("Contact lookup crashed")
        try:
            ctx.close()
        except Exception:
            pass

        if not args.no_people:
            try:
                emails.run(tracker, cfg)
            except Exception:
                log.exception("Email lookup crashed")
        dashboard.build(tracker)
        tracker.export_csv(ROOT / "logs" / "applications.csv")
        if not (args.scan or dry or args.portal or args.limit is not None):
            if crashed or closed:
                # Leave the day open so the next hourly check runs it again (e.g. no internet yet).
                log.warning("Run did not complete; it will be retried at the next hourly check.")
            else:
                marker.write_text(today)      # a full apply run happened today
        for portal, status, count in tracker.today_summary():
            log.info("Today: %-9s %-8s %d", portal, status, count)
        log.info("=== Run finished. Full history: logs/applications.csv ===")


if __name__ == "__main__":
    main()
