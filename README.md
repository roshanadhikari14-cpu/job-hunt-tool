# Job Auto-Apply

**New here? Follow [SETUP_GUIDE.md](SETUP_GUIDE.md)** for step-by-step installation on a new laptop.

Searches and applies to jobs (from the dashboard's Apply now button, or every morning at 8 AM if scheduled) on:

- **LinkedIn** — jobs with *Easy Apply* (fills the form and answers screening questions).
- **Naukri.com** — jobs with Naukri's own *Apply* button (answers the recruiter chatbot). It also re-uploads your resume each day so your profile shows as updated.

Jobs that send you to a company website are skipped. Every job seen is stored in `applications.db` so you never apply twice. The full history is in `logs/applications.csv`.

## Setup (one time)

1. `setup.bat` (creates `config.yaml` and `about_me.md` from the example files)
2. Copy your resume to `resume\resume.pdf`.
3. Edit `config.yaml`: keywords, locations, daily limits, and the **answers** section (CTC, notice period, experience, and so on).
4. Log in once: `.venv\Scripts\python main.py --login`. A Chrome window opens with LinkedIn and Naukri. Log in to both (including any OTP), then press Enter in the terminal. The session is saved in `browser_profile\`, so it never needs your password again.
5. Test without submitting: `.venv\Scripts\python main.py --dry-run --limit 2`
6. Test for real: `.venv\Scripts\python main.py --limit 1`

## Daily schedule

`schedule_8am.ps1` registers the Windows task **JobAutoApply**. It runs `run_daily.bat` at 8:00 AM, wakes the PC from sleep, and catches up if the PC was off. You must be signed in to Windows because the browser runs in a visible window (LinkedIn and Naukri block hidden browsers).

- Run now: `Start-ScheduledTask JobAutoApply`
- Remove: `Unregister-ScheduledTask -TaskName JobAutoApply -Confirm:$false`

## Adding another portal

Create `portals/<site>.py` with a class that subclasses `BasePortal` and implements `run()`. Then register it in `portals/__init__.py` and add a section under `portals:` in `config.yaml`.

## Notes

- LinkedIn's terms of service do not allow automation. Keep `max_applications` modest (the default is 20 per day) to lower the risk of your account being restricted.
- Websites change their layouts. If applications start failing, check `logs/run_<date>.log`.
- `browser_profile\` holds your logged-in sessions. Keep it private.

## Daily research and mail report

- `research.py`: the daily research run (scheduled task `DailyResearch`, 1 PM). It searches LinkedIn hiring posts in rounds, then scans every job portal, then reads college and company websites. It backs up to Oracle at the end and never sends an email. Each step's findings are saved in the `research_runs` table.
- `report.py`: one list of every email sent from any tab, with its reply, bounce and follow-up state.
- Dashboard sections: **Mail report**, **Research**, **Emails** (database list, LinkedIn posts, manual emails), **Jobs** and **Contacts**.
- Follow-ups go once, 3 days after the first email, in the same thread, and only if there was no reply. Nobody is emailed twice from any tab.
