"""Self-update. The container downloads the program from GitHub at every start (see compose.yaml), so an update
needs nothing but a restart. Once a day, before the daily run, the scheduler asks GitHub for the newest commit of the
branch; if it differs from the one this process started with, the process exits and Docker's restart policy
(`restart: unless-stopped`) starts the container again, which downloads the new code."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

LEAD = timedelta(minutes=30)  # how long before the daily run the check happens (time for the restart to settle)
_SHA = re.compile(r"[0-9a-f]{40}")

# what this process runs; shown by GET /health
running: dict[str, str] = {"sha": "", "started_at": ""}


def _ref_line(branch: str) -> re.Pattern:
    return re.compile(rf"([0-9a-f]{{40}}) refs/heads/{re.escape(branch)}\n")


def latest_sha(http, repo: str, branch: str) -> str:
    """The newest commit of `branch` on GitHub, or '' if GitHub cannot be asked right now.

    Asked from the git address (what `git ls-remote` reads), not from api.github.com: the API allows 60 anonymous
    requests an hour per public IP, shared with every other device at home, and from 2026-12 it answered 429 every
    morning. The API stays as the fallback."""
    try:
        text = http.request("GET", f"https://github.com/{repo}.git/info/refs?service=git-upload-pack",
                            attempts=2).text
        found = _ref_line(branch).search(text)
        if found:
            return found.group(1)
        log.warning("önfrissítés: a git-címen nincs %s ág", branch)
    except Exception as exc:
        log.warning("önfrissítés: a git-cím most nem kérdezhető le (%s), az API-t próbálom", exc)
    try:
        text = http.request("GET", f"https://api.github.com/repos/{repo}/commits/{branch}",
                            headers={"Accept": "application/vnd.github.sha"}, attempts=1).text.strip()
    except Exception as exc:
        log.warning("önfrissítés: a GitHub most nem kérdezhető le (%s)", exc)
        return ""
    return text if _SHA.fullmatch(text) else ""


def remember_start(http, update) -> None:
    """Notes the commit this process runs: the one GitHub had a moment ago, when the container downloaded it."""
    running["sha"] = latest_sha(http, update.repo, update.branch) if update.enabled else ""
    running["started_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    log.info("futó változat: %s", running["sha"][:7] or "ismeretlen")


def newer_version(http, update) -> str:
    """The commit to restart for, or ''. Never restarts while GitHub cannot be asked.

    If the start commit is unknown (GitHub did not answer at the start), the running code may be any older version,
    so a known commit on GitHub means one restart: the container downloads the current code and learns its version.
    At most once a day, since the check runs once a day."""
    if not update.enabled:
        return ""
    latest = latest_sha(http, update.repo, update.branch)
    if not latest:
        return ""
    return latest if latest != running["sha"] else ""
