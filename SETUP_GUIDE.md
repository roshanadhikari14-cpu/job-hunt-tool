# Job Search Tool: Setup Guide

This tool finds jobs for you every day and helps you apply. It runs on your own Windows laptop and keeps all your data there.

**What it does**

- **Naukri:** finds matching jobs and applies for you automatically (up to a daily limit you set).
- **LinkedIn, Indeed, Glassdoor, IIMjobs and college careers pages:** collects matching jobs into a dashboard for you to apply to yourself.
- **Contacts:** finds HR and hiring-manager contacts at those companies, plus email addresses that recruiters publish in LinkedIn hiring posts.
- **Mail tab:** writes a short personal email to each contact and, if you want, tailors your resume to the role. Emails go from your own Gmail only when you press Send.
- **Dashboard** at `http://127.0.0.1:8765`, with filters, a fit score for every job, follow-ups and reply tracking.

Setup takes about 30–45 minutes the first time.

---

## 1. What you need

| You need | Why | Where to get it |
|---|---|---|
| Windows 10 or 11 laptop | The tool is built for Windows | — |
| **Python 3.11 or newer** | Runs the tool | [python.org/downloads](https://www.python.org/downloads/). During install, **tick "Add python.exe to PATH"**. |
| **Google Chrome** | The bot uses Chrome to open LinkedIn and Naukri | [google.com/chrome](https://www.google.com/chrome/) |
| **Claude Code**, signed in (needs a paid Claude plan) | Writes the emails and tailors your resume | Open PowerShell and run `irm https://claude.ai/install.ps1 \| iex`, then run `claude` once and sign in. |
| LinkedIn and Naukri accounts | To search and apply | You log in yourself once. The tool never sees your password. |
| A Gmail account with 2-Step Verification (optional) | Only if you want to send emails from the Mail tab | See step 7. |

Without Claude Code, everything except email writing and resume tailoring still works.

---

## 2. Install

1. Unzip `job-tool-share.zip` into a simple folder, for example `C:\job-tool`.
2. Open that folder and double-click **`setup.bat`**. It installs everything it needs (5–10 minutes) and creates two files for you to fill in: `config.yaml` and `about_me.md`.

If it says "Python is not installed", install Python (tick **Add to PATH**), then run `setup.bat` again.

---

## 3. Add your resume

Save your resume as a PDF named **`resume.pdf`** inside the **`resume`** folder, so the path is `C:\job-tool\resume\resume.pdf`.

The tool uploads this file to Naukri, attaches it to emails, and uses it as the base for tailored versions.

---

## 4. Fill in `config.yaml` (your settings)

Open `config.yaml` in Notepad (right-click → Open with → Notepad). Change these parts and leave the rest as it is.

| Section | What to change |
|---|---|
| `profile:` | Your full name, phone (10 digits), email, city, LinkedIn profile URL, and a one-sentence `followup_line` about your best result. |
| `search: keywords` | The job titles you want, for example "Product Manager" or "Business Analyst". The first ones are searched first. |
| `search: locations` | Your cities, plus "Remote" if you want remote jobs. |
| `search: title_must_include` | Words a job title must contain. Jobs without any of these words are ignored. Match it to your keywords. |
| `search: blacklist_title` | Words that rule a job out, such as "intern", "sales" or "developer". |
| `search: experience_years` | Your total years of experience. |
| `answers:` | Your answers to screening questions: expected and current CTC, notice period, years of experience, qualification, CGPA, graduation year, phone, email, city. **Check every line.** These are sent to employers. |
| `fit:` | `min_pay_lpa` (the lowest salary you'd take, in lakhs) and `min_years_asked` (skip junior jobs). |
| `portals: naukri: max_applications` | How many Naukri jobs to apply to per day. 20–30 is sensible. |
| `iimjobs:` | `search_locations` and `locations_match`: your cities. |
| `colleges:` | A list of colleges and universities to check. Delete it or set `enabled: false` if you don't want college jobs. |
| `tracks:` | Extra searches with their own dashboard tabs (Work from home, Analyst). Change the keywords or set `enabled: false`. |
| `linkedin_posts: queries` | LinkedIn post searches used to find recruiters' emails, such as `'hiring "product manager" email'`. |
| `mail:` | Your Gmail address and app password. See step 7. |

Keep the spacing exactly as it is: YAML files break if the indentation changes. Text goes inside quotes.

---

## 5. Fill in `about_me.md` (facts for your emails)

The email writer may only use what you write here, so it never invents anything. Fill in:

- **Facts:** your current and past roles with dates and real numbers, your education and skills, your years of experience, city and notice period, and the roles you're looking for.
- **Proof points:** one result per line, like `revenue/growth: grew sales 3x in 12 months`. Each email uses the two that best fit the reader.

Only write things that are true and that you're happy to have recruiters read.

---

## 6. Log in to LinkedIn and Naukri (once)

1. Double-click **`login.bat`**.
2. A Chrome window opens. Log in to **LinkedIn** and **Naukri** yourself, including any OTP.
3. Close that Chrome window. Your login is saved in the `browser_profile` folder, so you won't need to log in again for weeks.

If LinkedIn or Naukri ever logs you out, run `login.bat` again.

---

## 7. Gmail for sending emails (optional)

1. Turn on 2-Step Verification for your Google account.
2. Go to [myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords), create an app password named "job tool", and copy the 16 letters.
3. In `config.yaml`, under `mail:`, set `from:` to your Gmail address and paste the 16 letters into `app_password:`.

The app password only lets the tool send these emails and read replies to them. Keep it private, and delete it in Google settings if you stop using the tool.

---

## 8. First run

1. Double-click **`open_dashboard.bat`**. The dashboard opens in your browser at `http://127.0.0.1:8765`.
2. **Do a safe test first.** In `config.yaml`, set `dry_run: true`. The bot then fills Naukri forms but never submits them.
3. Click **Apply now** on the dashboard. The bot's Chrome runs off-screen in the background. A full run takes 2–4 hours, and you can keep working meanwhile.
4. When it finishes, refresh the dashboard to see your jobs.
5. If the jobs look right, set `dry_run: false` and click **Apply now** again for real applications.

**Daily use:** open the dashboard, click **Apply now** once a day, then apply yourself to the best LinkedIn, Indeed and IIMjobs jobs (sort by "best fit"). Check the **Mail** tab for drafts and replies.

**Optional, run automatically every morning:** right-click `schedule_8am.ps1` → *Run with PowerShell*. The laptop must be on and signed in.

---

## 9. The Mail tab

1. The tool finds contacts and writes a draft for each one. Drafts are only written for contacts that have an email address.
2. **Read every draft before sending.** Edit it or press Skip if it's wrong.
3. Press **Send**. Emails go one at a time with a 40–90 second gap, so Gmail doesn't flag them.
4. Replies appear in the Mail tab. After 3 days without a reply, a follow-up draft is offered.

Addresses marked **"risky"** may bounce. Skip them, because too many bounces hurt how Gmail treats your account.

---

## 10. Troubleshooting

| Problem | Fix |
|---|---|
| `setup.bat` closes at once or shows "python not found" | Reinstall Python and tick **Add python.exe to PATH**. |
| Dashboard won't open | Double-click `open_dashboard.bat` again. If it still fails, restart the laptop. |
| "Run did not complete" | Usually the internet dropped. Click **Apply now** again: jobs already seen are skipped. |
| Nothing applied on Naukri | Check your keywords and `title_must_include`, and that `dry_run` is `false`. Run `login.bat` if you were logged out. |
| Emails fail with "timed out" | Some office networks block email. Use home Wi-Fi or a phone hotspot. |
| "Gmail rejected the app password" | Make a new app password (step 7) and paste it again. |
| Drafts or tailored resumes fail with "session limit" | Your Claude plan's usage limit was reached. Wait for it to reset, then try again. |
| Something else | Look at the newest file in the `logs` folder. The last lines show what went wrong. |

---

## Please note

- **Never share** `config.yaml`, `about_me.md`, the `browser_profile` folder or `applications.db`. They hold your passwords, logins and contacts.
- LinkedIn's and Naukri's terms don't allow automation. Keep daily limits modest, as in the defaults, so your accounts aren't restricted. LinkedIn applications are left for you to submit yourself.
- The tool never enters passwords or solves CAPTCHAs. If a site asks for either, do it yourself in the Chrome window.
- To give the tool to someone else, run `make_share_zip.ps1` (right-click → *Run with PowerShell*). It creates `job-tool-share.zip` with the code only and none of your data.
