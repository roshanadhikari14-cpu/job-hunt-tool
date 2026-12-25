"""Application outcomes from the command line (used by the Gmail sync).

  python outcomes.py list [company]                  applications sent, newest first
  python outcomes.py set <portal> <job_id> <stage> [note]
        stage: applied | interview | offer | rejected | closed

The dashboard has the same controls on each applied job.
"""
import json
import sys
from pathlib import Path

import dashboard
from tracker import Tracker

ROOT = Path(__file__).resolve().parent


def main(argv):
    t = Tracker(ROOT / "applications.db")
    if len(argv) >= 1 and argv[0] == "list":
        print(json.dumps(t.applied_jobs(argv[1] if len(argv) > 1 else ""), ensure_ascii=False, indent=1))
    elif len(argv) >= 4 and argv[0] == "set":
        t.set_outcome(argv[1], argv[2], argv[3], " ".join(argv[4:]), source="gmail")
        running = dashboard.RUN_FLAG.exists() and dashboard.RUN_FLAG.read_text().strip() == "1"
        dashboard.build(t, running=running)
        print(f"{argv[1]} {argv[2]} -> {argv[3]}")
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.exit(main(sys.argv[1:]))
