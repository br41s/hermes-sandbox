"""A Site Launch run that published nothing is a failed run (fork-owned).

The Site Launch job (``site-setup/bl-site-package-site-setup.prompt``) runs once and fills a blank
customer website. On 2026-12-21 the run for bl-prueba-smart had no ``bl_site_publish`` in its tools,
spent its 90 turns and ended as ``ok``. Its report opened with ``[SILENT]``, so the cron silence
rule kept it from being delivered at all. Nobody heard that the customer's website was empty.

:func:`checked` wraps one run of that job (``run_guard.guarded_run_job``, the fork's seam around
upstream's ``run_job``):

- Before and after the run it reads the site's public state: every ``page_*`` field of
  ``GET /api/site/config`` and the published posts of ``GET /api/blog/posts``. A run that
  succeeded with both unchanged is turned into a failure that says so, which cron delivers as an
  error.
- A report that opens or closes with ``[SILENT]`` but carries content keeps the content and loses
  the marker: this job has no next run, so a silenced report is a lost one.
- A report with the line ``WEB ANTERIOR NO LEÍDA: …`` (the prompt asks for it) pings the CEO: the
  pages were written without the customer's own website, and a rental's report stays on the server.
- It deletes ``cache/scratch/jwt.txt`` from the profile home, where that run left the panel token.

A site it cannot read (network, no ``BL_SITE_URL``) is not judged: the run keeps its own result.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("cron.scheduler")

SITE_LAUNCH_SOURCE = "site-setup/bl-site-package-site-setup.prompt"
SILENT_MARKER = "[SILENT]"
OLD_SITE_MARKER = "WEB ANTERIOR NO LEÍDA:"
# Where the 2026-12-21 run saved the site's panel token. The job no longer has a shell, so nothing
# should write it again; removing it after every run keeps an old copy from outliving the run.
TOKEN_LEFTOVERS = ("cache/scratch/jwt.txt",)

NOTHING_PUBLISHED = (
    "Site Launch published nothing: no page field and no blog post of {site} changed during the run, "
    "so the customer's website is still empty. Check the run's tools and its trace, then run the job "
    "again."
)


def is_site_launch(job: dict) -> bool:
    return str(job.get("prompt_source") or "").replace("\\", "/").endswith(SITE_LAUNCH_SOURCE)


def _site_url() -> str:
    from hermes_cli.config import get_env_value

    return (get_env_value("BL_SITE_URL") or "").strip().rstrip("/")


def _get(url: str):
    from tools.bl_site_client import request_json

    return request_json("GET", url, raw_errors=True)


def snapshot(site_url: str, get: Callable[[str], object] = _get) -> Optional[tuple]:
    """``(page fields, published post ids)`` as a visitor sees them, or None when unreadable."""
    try:
        config = get(f"{site_url}/api/site/config")
    except Exception:  # health: allow BLE001 -- an unreadable site is not judged
        logger.info("Site Launch check: %s/api/site/config unreadable", site_url, exc_info=True)
        return None
    if not isinstance(config, dict):
        return None
    pages = tuple(sorted((k, str(v or "")) for k, v in config.items() if k.startswith("page_")))
    try:
        posts = get(f"{site_url}/api/blog/posts")
    except Exception:  # health: allow BLE001 -- the pages alone still tell
        posts = None
    items = (posts.get("posts") or posts.get("data")) if isinstance(posts, dict) else posts
    if not isinstance(items, list):
        items = []
    ids = tuple(sorted(str(p.get("id") or p.get("slug")) for p in items if isinstance(p, dict)))
    return pages, ids


def unsilenced(text: str) -> str:
    """``text`` without a ``[SILENT]`` first or last line when anything else is left."""
    if not isinstance(text, str) or SILENT_MARKER.lower() not in text.lower():
        return text
    lines = text.strip().splitlines()
    while lines and lines[0].strip().lower() == SILENT_MARKER.lower():
        lines.pop(0)
    while lines and lines[-1].strip().lower() == SILENT_MARKER.lower():
        lines.pop()
    if lines and lines[0].strip().lower().startswith(SILENT_MARKER.lower()):
        lines[0] = lines[0].strip()[len(SILENT_MARKER):].lstrip(" :-")
    rest = "\n".join(lines).strip()
    return rest or text


def _notify(text: str) -> None:
    from hermes_cli.bl_rental_webhook import _notify_ceo  # health: allow PLC0415 -- only when there is something to say

    _notify_ceo(text)


def _tell_old_site_unread(report: object, site_url: str, notify: Callable[[str], None]) -> None:
    for line in report.splitlines() if isinstance(report, str) else ():
        text = line.strip().lstrip("-*⚠️ ").replace("**", "")
        if text.upper().startswith(OLD_SITE_MARKER):
            reason = text[len(OLD_SITE_MARKER):].strip()[:300]
            try:
                notify(f"⚠️ Site Launch: {site_url} se ha escrito sin leer la web anterior del cliente ({reason}). "
                       "Revisa sus textos.")
            except Exception:  # health: allow BLE001 -- a lost notice never changes the run's result
                logger.warning("Site Launch check: the old-site notice did not go out", exc_info=True)
            return


def _remove_token_leftovers(home: Optional[Path]) -> None:
    if home is None:
        return
    for relpath in TOKEN_LEFTOVERS:
        path = Path(home) / relpath
        try:
            if path.is_file() and not path.is_symlink():
                path.unlink()
                logger.info("Site Launch check: removed %s", path)
        except OSError:
            logger.warning("Site Launch check: could not remove %s", path, exc_info=True)


def _profile_home() -> Optional[Path]:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home())


def checked(job: dict, run: Callable[[], tuple], *, site_url: Optional[Callable[[], str]] = None,
            get: Callable[[str], object] = _get, home: Optional[Callable[[], Optional[Path]]] = None,
            notify: Callable[[str], None] = _notify) -> tuple:
    """``run()`` (upstream's ``(success, output_doc, final_response, error)``), judged as above."""
    if not is_site_launch(job):
        return run()
    url = (site_url or _site_url)()
    before = snapshot(url, get) if url else None
    try:
        result = run()
    finally:
        _remove_token_leftovers((home or _profile_home)())
    if not isinstance(result, tuple) or len(result) != 4:
        return result
    success, output_doc, final_response, error = result
    final_response = unsilenced(final_response)
    _tell_old_site_unread(final_response, url, notify)
    if success and before is not None:
        after = snapshot(url, get)
        if after is not None and after == before:
            message = NOTHING_PUBLISHED.format(site=url)
            logger.warning("Job '%s': %s", job.get("id"), message)
            report = f"{message}\n\nThe agent's report:\n{final_response}" if final_response else message
            return False, output_doc, report, message
    return success, output_doc, final_response, error
