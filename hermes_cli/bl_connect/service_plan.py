"""What the customer contracted, written into their bl-site panel's «Mi servicio» (fork-owned).

The site cannot know the order: until bl-site-package added the ``service_plan`` key, its
«Mi servicio» tab said «Plan mensual» with a generic list on every site, a Site Launch customer
on yearly packs included (Smart Servicios, 2026-12-21). After a Site Launch provisions, this
writes the order there through the panel API (``POST /api/site/texts``, the panel token):

    {"billing": "annual" | "", "website": true, "agents": [{"key": …, "name": …}, …]}

``billing`` is ``annual`` for BigLobster's pack (yearly agents that come with the website,
``site_launch.py``) and empty for a Site Launch sold alone, whose period this engine does not
know: the panel then names no plan rather than a wrong one. Names are the onboarding screens'
(``guides.py``). Best effort: a site too old for the key ignores it (the route drops unknown
keys), and nothing here can fail a paid order.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from hermes_cli.bl_connect import chat, domain, guides, voice

_log = logging.getLogger(__name__)

SITE_SETUP = "site-setup"
# Order keys whose onboarding screen goes by another key.
_GUIDE_KEY = {chat.KEY: "chat", voice.KEY: "voice"}
MAX_AGENTS = 20  # the site's own limit (bl-site-package src/service-plan.js)


def _name(key: str, lang: str) -> str:
    guide = _GUIDE_KEY.get(key, key)
    try:
        return guides.name(guide, lang)
    except KeyError:
        return " ".join(w.capitalize() for w in key.split("-") if w)[:80]


def plan_for(order: dict) -> dict[str, Any]:
    """The ``service_plan`` value for a Site Launch order."""
    lang = "en" if order.get("lang") == "en" else "es"
    keys = [a for a in dict.fromkeys(order.get("agents") or [])
            if isinstance(a, str) and a and a != SITE_SETUP]
    agents = [{"key": key, "name": _name(key, lang)} for key in keys][:MAX_AGENTS]
    return {"billing": "annual" if agents else "", "website": True, "agents": agents}


def push(order: dict, payload: dict) -> Optional[str]:
    """Write the plan to the site (blocking); None on success, else a short problem string."""
    rec = {"profile": str(payload.get("profile") or ""), "site_url": str(payload.get("site_url") or "")}
    if not rec["profile"] or not rec["site_url"]:
        return "no profile or site in the provisioning result"
    try:
        url = chat._site_url(rec)
        token, problem = chat._panel_token(rec, url, str(payload.get("panel_password") or ""))
        if token is None:
            return problem
        body = {"service_plan": json.dumps(plan_for(order), ensure_ascii=False), "author": "hermes"}
        status, saved = domain._json_call("POST", f"{url}/api/site/texts", body,
                                          {"Authorization": f"Bearer {token}"})
    except (OSError, ValueError, TypeError, KeyError) as error:  # never the reason a paid order fails
        _log.warning("service_plan push for %s failed", rec["profile"], exc_info=True)
        return f"{type(error).__name__}: {error}"[:200]
    if status != 200 or not (isinstance(saved, dict) and saved.get("success")):
        return f"saving service_plan at {url} answered {status}"
    return None
