"""bl-site-package's ``package.json`` at a ref, read with our GitHub token.

The package's repo is ours and may be private, so an anonymous read of
raw.githubusercontent.com can answer 404. The token comes from the service env
(``os.environ``), never from a profile's scope: no rental holds a GitHub credential
(``fork_ext.env_pins.TENANT_EXCLUDE``), and nothing about the read reaches one.
"""

import json
import os
import urllib.request
from typing import Any, Optional

CONTENTS_URL = "https://api.github.com/repos/br41s/bl-site-package/contents/package.json?ref={ref}"
# A no-agent cron script never sees GITHUB_TOKEN (the runner strips it), only the other name.
TOKEN_VARS = ("GITHUB_TOKEN", "HERMES_DEPLOY_DRIFT_GITHUB_TOKEN")


def read_package_json(ref: str = "main", *, timeout: float = 15) -> Optional[dict[str, Any]]:
    """The parsed file, or None when no token can read it. Never raises on a failed read."""
    for var in TOKEN_VARS:
        token = os.environ.get(var, "").strip()
        if not token:
            continue
        request = urllib.request.Request(CONTENTS_URL.format(ref=ref), headers={
            "Accept": "application/vnd.github.raw+json", "User-Agent": "hermes-bl-site/1"})
        # Unredirected: urllib would otherwise hand the token to whatever host a redirect names.
        request.add_unredirected_header("Authorization", f"Bearer {token}")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as resp:
                data = json.loads(resp.read(65536))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            return data
    return None
