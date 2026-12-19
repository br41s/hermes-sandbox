"""Auth, cache and build for the served knowledge (fork-owned).

**Auth.** Each client is a rental profile whose ``.env`` holds ``CHAT_KNOWLEDGE_TOKEN`` (at
least ``MIN_TOKEN`` characters); the bot sends it as ``Authorization: Bearer``. An unknown
profile, a profile without a token and a wrong token are the same ``Unauthorized``, so the
route tells nobody which profiles exist. Compared as SHA-256 digests, in constant time.

**Cache.** A built payload is kept ``KNOWLEDGE_TTL`` seconds and a search answer
``SEARCH_TTL``, per client and per site (a reconnected site starts afresh). One build per
client at a time: a burst of turns waits for the first build instead of each hitting the
customer's site. When a rebuild fails, the last good payload is served: a site that is briefly
down should not make every conversation escalate. With none, the bot gets an error and
escalates, as it does for a bl-site site that does not answer.

**Rules.** The customer's business rules (`hermes_cli/bl_business_rules.py`, written from the
connect page's rules questionnaire) are added to every answer as `business_rules`, outside the
cache, so a change shows on the next request; the ETag covers them.

**Logs** name the profile and the error class only, never site content or a credential.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

from hermes_cli import bl_business_rules
from tools.site_adapters.knowledge import source_for, with_etag
from tools.site_adapters.knowledge.contract import KnowledgeSource, KnowledgeUnavailable

_log = logging.getLogger(__name__)

TOKEN_ENV = "CHAT_KNOWLEDGE_TOKEN"
MIN_TOKEN = 32
KNOWLEDGE_TTL = 300.0
SEARCH_TTL = 60.0
_MAX_SEARCH_ENTRIES = 512
SEARCH_PATH = "/api/bl/knowledge/search"


class Unauthorized(Exception):
    """No such client, no token configured for it, or the wrong token."""


class SiteUnavailable(Exception):
    """The site could not be read and there is no earlier payload to serve."""


@dataclass(frozen=True)
class Client:
    name: str
    env: Mapping[str, str]

    @property
    def site_key(self) -> tuple[str, str, str]:
        return (self.name, (self.env.get("SITE_PLATFORM") or "").strip().lower(),
                (self.env.get("BL_SITE_URL") or "").strip())


def _digest(value: str) -> bytes:
    return hashlib.sha256(value.encode("utf-8")).digest()


def profile_env(client: str) -> Optional[Mapping[str, str]]:
    """A named profile's secret scope, or None when ``client`` is not an existing named profile."""
    from agent.secret_scope import build_profile_secret_scope
    from hermes_cli.profiles import get_profile_dir

    if not client or client == "default":
        return None
    try:
        home = get_profile_dir(client)
    except ValueError:
        return None
    if home.name != client or not home.is_dir():
        return None
    return build_profile_secret_scope(home)


def _failure(error: Exception) -> str:
    status = getattr(error, "status", None)
    return f"{type(error).__name__}{f' {status}' if status else ''}"


class KnowledgeService:
    """Authenticates a client and answers its knowledge and search from a short cache."""

    def __init__(self, *, env_for: Callable[[str], Optional[Mapping[str, str]]] = profile_env,
                 transport: Optional[Callable[..., Any]] = None, clock: Callable[[], float] = time.monotonic,
                 rules_for: Callable[[str], Optional[dict]] = bl_business_rules.load):
        self._env_for = env_for
        self._transport = transport
        self._clock = clock
        self._rules_for = rules_for
        self._guard = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._payloads: dict[tuple[str, str, str], tuple[float, dict]] = {}
        self._searches: OrderedDict[tuple, tuple[float, dict]] = OrderedDict()

    def authenticate(self, client: str, bearer: str) -> Client:
        env = self._env_for(client) if client else None
        configured = (env or {}).get(TOKEN_ENV, "").strip()
        if not configured or len(configured) < MIN_TOKEN or not bearer:
            raise Unauthorized()
        if not hmac.compare_digest(_digest(bearer), _digest(configured)):
            raise Unauthorized()
        return Client(client, env)

    def _lock(self, name: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(name, threading.Lock())

    def _source(self, client: Client) -> KnowledgeSource:
        return source_for(client.env, self._transport)

    def _with_rules(self, client: Client, payload: dict) -> dict:
        try:
            rules = self._rules_for(client.name)
        except Exception as error:  # health: allow BLE001 -- unreadable rules must never take the knowledge down
            _log.warning("chat knowledge: rules unreadable for %s (%s)", client.name, type(error).__name__)
            rules = None
        if rules is None:
            return payload
        return with_etag({**{k: v for k, v in payload.items() if k != "etag"}, "business_rules": rules})

    def knowledge(self, client: Client) -> dict:
        """The payload with its ``etag``. Raises KnowledgeUnavailable or SiteUnavailable."""
        key = client.site_key
        with self._lock(client.name):
            cached = self._payloads.get(key)
            if cached and self._clock() - cached[0] < KNOWLEDGE_TTL:
                return self._with_rules(client, cached[1])
            try:
                payload = with_etag(self._source(client).knowledge(f"{SEARCH_PATH}?client={client.name}"))
            except KnowledgeUnavailable:
                raise
            except Exception as error:  # any failure reading the site: serve the last good payload
                _log.warning("chat knowledge: build failed for %s (%s)", client.name, _failure(error))
                if cached:
                    return self._with_rules(client, cached[1])
                raise SiteUnavailable() from error
            self._payloads[key] = (self._clock(), payload)
            return self._with_rules(client, payload)

    def search(self, client: Client, query: str, limit: int) -> dict:
        """``{products, categories, articles}``. Raises KnowledgeUnavailable or SiteUnavailable."""
        key = (*client.site_key, query, limit)
        with self._guard:
            cached = self._searches.get(key)
        if cached and self._clock() - cached[0] < SEARCH_TTL:
            return cached[1]
        try:
            found = self._source(client).search(query, limit)
        except KnowledgeUnavailable:
            raise
        except Exception as error:
            _log.warning("chat knowledge: search failed for %s (%s)", client.name, _failure(error))
            raise SiteUnavailable() from error
        with self._guard:
            self._searches[key] = (self._clock(), found)
            self._searches.move_to_end(key)
            while len(self._searches) > _MAX_SEARCH_ENTRIES:
                self._searches.popitem(last=False)
        return found
