"""Tailor a resume for each outreach email that is about to be sent (one per company + role)."""
import json, logging, sys
from concurrent.futures import ThreadPoolExecutor
import mailer, resume_tailor

logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s",
                    handlers=[logging.FileHandler("logs/mail_tailor.log", encoding="utf-8"), logging.StreamHandler()])
log = logging.getLogger("mail_tailor")


def jd_for(r):
    res = json.loads(r["research"] or "{}")
    jobs = mailer.company_jobs(r["company"])
    return (f"Target role (from the hiring post / the email we are sending):\nSubject: {r['subject']}\n"
            f"Hiring post headline: {r['title']}\nOrganisation: {r['company']}\n\n"
            f"The email the candidate is sending (it names the role and why he fits):\n{r['body']}\n\n"
            f"The recruiter's recent LinkedIn post(s) (may contain the job description):\n{(res.get('posts') or '')[:6000]}\n\n"
            + (f"Other open roles at this organisation:\n" + "\n".join(jobs) + "\n" if jobs else ""))


def run(emails, workers=3):
    rows = [r for r in mailer.rows() if r["email"] in set(emails)]
    groups = {}
    for r in rows:
        groups.setdefault(mailer.tailor_key(r), r)
    todo = [(k, r) for k, r in groups.items() if not mailer.tailored_resume(r)]
    log.info("%d emails, %d distinct roles, %d resumes to tailor", len(rows), len(groups), len(todo))

    def one(kr):
        k, r = kr
        try:
            resume_tailor.tailor("mail", k, r["subject"], r["company"] or r["name"], jd_for(r))
            log.info("tailored: %s | %s", r["company"] or r["name"], r["subject"])
        except Exception as e:
            log.warning("FAILED %s: %s", r["email"], e)
    with ThreadPoolExecutor(workers) as ex:
        list(ex.map(one, todo))


if __name__ == "__main__":
    run(json.load(open(sys.argv[1])), int(sys.argv[2]) if len(sys.argv) > 2 else 3)
