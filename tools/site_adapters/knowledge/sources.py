"""Platform name → knowledge source (fork-owned).

bl-site is absent on purpose: a bl-site site serves ``/api/knowledge`` itself and the bot
reads it there. A new platform is one module beside ``wordpress.py`` and one row here.
"""

from __future__ import annotations

from typing import Any, Callable, Mapping, Optional

from tools.site_adapters import wordpress as wp
from tools.site_adapters.knowledge.contract import KnowledgeSource, KnowledgeUnavailable
from tools.site_adapters.knowledge.wordpress import WordPressKnowledge


def _wordpress(env: Mapping[str, str], transport: Optional[Callable[..., Any]]) -> KnowledgeSource:
    keys = (wp.URL_ENV, wp.USER_ENV, wp.PASSWORD_ENV)
    missing = [key for key in keys if not (env.get(key) or "").strip()]
    if missing:
        raise KnowledgeUnavailable("missing_credentials", f"missing {', '.join(missing)}")
    try:
        site = wp.WordPressSite(*(env[key].strip() for key in keys), transport=transport or wp.urllib_transport)
    except ValueError as error:
        raise KnowledgeUnavailable("missing_credentials", str(error)) from error
    return WordPressKnowledge(site)


SOURCES: dict[str, Callable[[Mapping[str, str], Optional[Callable[..., Any]]], KnowledgeSource]] = {
    "wordpress": _wordpress,
}


def source_for(env: Mapping[str, str], transport: Optional[Callable[..., Any]] = None) -> KnowledgeSource:
    """The source for a profile's ``.env`` (``SITE_PLATFORM`` + that platform's credentials)."""
    platform = (env.get("SITE_PLATFORM") or "").strip().lower() or "bl-site"
    factory = SOURCES.get(platform)
    if factory is None:
        raise KnowledgeUnavailable("unsupported_platform", f"no knowledge source for platform '{platform}'")
    return factory(env, transport)
