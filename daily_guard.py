"""Exit 0 if today's scheduled run is due, else exit 1.

Due = after 8 AM, not yet done today, and the internet is reachable (right after the PC wakes up
the network is often still off; the hourly re-check tries again later).
Uses only the standard library so it starts instantly: the heavy bot only loads when a run is due.
"""
import socket
import sys
from datetime import datetime
from pathlib import Path

marker = Path(__file__).resolve().parent / "logs" / "last_daily_run.txt"
now = datetime.now()
done_today = marker.exists() and marker.read_text().strip() == now.date().isoformat()
if now.hour < 8 or done_today:
    sys.exit(1)


def online():
    for host in ("www.naukri.com", "www.linkedin.com"):
        try:
            socket.create_connection((host, 443), timeout=8).close()
            return True
        except OSError:
            pass
    return False


sys.exit(0 if online() else 1)
