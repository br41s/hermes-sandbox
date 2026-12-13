"""Which posts an agent has already handled, kept in the profile home (fork-owned).

On bl-site the Social Shorts agent marks a post done by appending ``<!-- shorts:auto -->``
to its body. On WordPress that would mean rewriting a post the owner wrote, which the
adapter refuses (``wordpress_publish._update_payload``) and must keep refusing. So a
WordPress lane records the post here instead, and the site is never written.

One JSON file per agent, ``<profile home>/site_ledgers/<agent>.json``:
``{"agent": "shorts", "posts": {"<post id>": {"slug", "title", "marked_at"}}}``. The home
is the profile's own (``get_hermes_home`` follows the run's profile under multiplex), so
two clients never share a ledger, and a tenant's sandbox already confines it there.
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

from hermes_constants import get_hermes_home

LEDGER_DIR = "site_ledgers"
# The agent's name is the file name: a short slug, never a path.
_AGENT_NAME = re.compile(r"^[a-z][a-z0-9-]{0,39}$")


def valid_agent(agent: str | None) -> bool:
    return bool(agent) and bool(_AGENT_NAME.match(agent))


def ledger_path(agent: str) -> Path:
    if not valid_agent(agent):
        raise ValueError(f"not a ledger name: {agent!r}")
    return Path(get_hermes_home()) / LEDGER_DIR / f"{agent}.json"


def load(agent: str) -> dict[str, dict]:
    """The posts ``agent`` has handled, by post id (as a string). Empty when none yet."""
    path = ledger_path(agent)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        return {}
    except ValueError:
        data = None
    posts = data.get("posts") if isinstance(data, dict) else None
    if not isinstance(posts, dict):
        # A ledger that does not parse as one must not read as "nothing done": that would
        # redo every post. Fail loudly and let a human look.
        raise RuntimeError(f"{path} is not a ledger file; fix or remove it by hand.")
    return posts


def record(agent: str, post_id: int, slug: str | None, title: str | None) -> int:
    """Add one post to ``agent``'s ledger (idempotent); returns how many it now holds."""
    posts = load(agent)
    posts.setdefault(str(post_id), {
        "slug": slug,
        "title": title,
        "marked_at": datetime.now(UTC).isoformat(timespec="seconds"),
    })
    path = ledger_path(agent)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps({"agent": agent, "posts": posts}, ensure_ascii=False, indent=2),
                   encoding="utf-8")
    os.replace(tmp, path)
    return len(posts)
