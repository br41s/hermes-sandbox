"""Read-only Search Console access that a person grants by signing in with Google (fork-owned).

Two kinds of person: BigLobster's owner, whose account already sees the sites they look
after, and a customer, for their own site only. ``hermes_cli/bl_connect/google_access.py``
runs the sign-in; ``maintenance/search_console_watch.py`` reads with the result. Our service
account (``optional-mcps/gsc/server.py``) stays as it is: the agents' only way in.

What is kept is a refresh token that can only read Search Console, one 0600 file each in
``<hermes home>/search-console/access/``: ``owner.json`` (then ``owner-2.json``... for the owner's
other Google accounts) and ``<host>.json``. It never goes to
a rental's home, a log or a message. Whoever granted it withdraws it in their Google account
(myaccount.google.com/permissions); the next reading then fails and the watch says so.

Env (service env): ``GSC_OAUTH_CLIENT_ID`` and ``GSC_OAUTH_CLIENT_SECRET``, a Google OAuth
client of type "Web application".
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlencode, urlparse

import requests

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API = "https://searchconsole.googleapis.com/webmasters/v3"
OWNER = "owner"  # not a host: no site's file can take its place
_OWNER_NAME = re.compile(r"^owner(?:-(\d+))?$")
_HOST = re.compile(r"^[a-z0-9.-]{1,253}$")
_TIMEOUT = 60

Request = Callable[..., dict]


class AccessError(RuntimeError):
    """A sign-in or a stored permission that does not work; ``str()`` is a short code."""


def host_of(url: str) -> str:
    """The bare host of a site URL or a Search Console property (``sc-domain:`` included)."""
    if url.startswith("sc-domain:"):
        host = url.removeprefix("sc-domain:")
    else:
        try:
            host = urlparse(url if "://" in url else f"https://{url}").hostname or ""
        except ValueError:
            return ""
    host = host.lower().removeprefix("www.")
    return host if _HOST.match(host) else ""


def properties(request: Request) -> dict[str, str]:
    """``{host: property}`` for everything the account can read; a domain property wins."""
    found: dict[str, str] = {}
    for entry in request("GET", "/sites").get("siteEntry") or []:
        prop = str(entry.get("siteUrl") or "")
        host = host_of(prop)
        if not host or entry.get("permissionLevel") == "siteUnverifiedUser":
            continue
        if host not in found or prop.startswith("sc-domain:"):
            found[host] = prop
    return found


# ── signing in ──────────────────────────────────────────────────────────────

def _client() -> tuple[str, str]:
    return (os.environ.get("GSC_OAUTH_CLIENT_ID", "").strip(), os.environ.get("GSC_OAUTH_CLIENT_SECRET", "").strip())


def configured() -> bool:
    return all(_client())


def authorize_url(redirect: str, state: str, challenge: str) -> str:
    """Google's consent page. ``consent`` + ``offline``: without both, a second sign-in brings no refresh token.

    ``select_account`` always asks which account: the owner has more than one."""
    return f"{AUTH_URL}?" + urlencode({
        "client_id": _client()[0], "redirect_uri": redirect, "response_type": "code", "scope": SCOPE,
        "access_type": "offline", "prompt": "select_account consent", "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256"})


def _token(**fields: str) -> dict:
    client_id, secret = _client()
    answer = requests.post(TOKEN_URL, timeout=_TIMEOUT, data={"client_id": client_id, "client_secret": secret, **fields})
    if answer.status_code != 200:
        # Google says invalid_grant for a withdrawn or expired permission; its body goes no further.
        refused = answer.status_code == 400 and "invalid_grant" in answer.text
        raise AccessError("withdrawn" if refused else f"token error {answer.status_code}")
    return answer.json()


def redeem(code: str, verifier: str, redirect: str) -> tuple[str, Request]:
    """``(refresh token, request function)`` for the code Google sent back."""
    answer = _token(code=code, code_verifier=verifier, redirect_uri=redirect, grant_type="authorization_code")
    if SCOPE not in str(answer.get("scope") or "").split():
        raise AccessError("not_granted")  # the person can untick the permission and still continue
    if not answer.get("refresh_token"):
        raise AccessError("no_refresh_token")
    return answer["refresh_token"], _request_with(answer["access_token"])


def reader(refresh_token: str) -> Request:
    """The request function for a stored permission. Raises ``AccessError`` when it no longer works."""
    return _request_with(_token(refresh_token=refresh_token, grant_type="refresh_token")["access_token"])


def _request_with(access_token: str) -> Request:
    def request(method: str, path: str, body: dict | None = None) -> dict:
        answer = requests.request(method, f"{API}{path}", json=body, timeout=_TIMEOUT,
                                  headers={"Authorization": f"Bearer {access_token}"})
        if answer.status_code != 200:
            raise RuntimeError(f"GSC API error {answer.status_code}")
        return answer.json()
    return request


# ── what is kept ────────────────────────────────────────────────────────────

def _path(root: Path, name: str) -> Path:
    if not _OWNER_NAME.match(name) and ("." not in name or host_of(name) != name):
        raise ValueError("not a host")
    return root / "search-console" / "access" / f"{name}.json"


def save(root: Path, name: str, refresh_token: str) -> None:
    path = _path(root, name)
    for folder in (path.parent.parent, path.parent):
        folder.mkdir(mode=0o700, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".access.", dir=path.parent)  # mkstemp makes it 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump({"refresh_token": refresh_token}, fh)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def load(root: Path, name: str) -> str:
    """The stored refresh token, or ""."""
    try:
        token = json.loads(_path(root, name).read_text(encoding="utf-8-sig")).get("refresh_token")
    except (OSError, ValueError, AttributeError):
        return ""
    return token if isinstance(token, str) else ""


def owners(root: Path) -> list[str]:
    """The names of the owner's stored accounts, oldest first."""
    found = [_OWNER_NAME.match(path.stem) for path in (root / "search-console" / "access").glob("owner*.json")]
    return [match[0] for match in sorted(filter(None, found), key=lambda match: int(match[1] or 1))]


def save_owner(root: Path, refresh_token: str, hosts: set[str]) -> set[str]:
    """Keep one more of the owner's accounts; returns every host their accounts read.

    We do not ask Google who signs in, so an account is known by the sites it sees: a stored
    one that sees exactly these is this one again and gets the new token, and so does one
    whose permission no longer works. One that merely cannot be read now is left alone."""
    stored = owners(root)
    reusable, seen = [], set(hosts)
    for name in stored:
        try:
            theirs = set(properties(reader(load(root, name))))
        except AccessError as error:
            if str(error) == "withdrawn":
                reusable.append(name)
            continue
        except (RuntimeError, OSError, KeyError, ValueError):  # requests' errors are OSError
            continue
        seen |= theirs
        if theirs == hosts:
            reusable.insert(0, name)
    free = next(name for n in range(1, len(stored) + 2)
                if (name := OWNER if n == 1 else f"{OWNER}-{n}") not in stored)
    save(root, reusable[0] if reusable else free, refresh_token)
    return seen
