"""``bl_site_redirect`` on a WordPress profile: 404 fixes through the Redirection plugin.

WordPress core has no redirect store. Of the three plugins the plan names (docs §4.2,
bl-site-package ``docs/platform-agnostic-agents.md``), only **Redirection** publishes a
documented REST API (``redirection/v1``: list, create, bulk enable/disable/delete), so it is
the only one built here, and only when the connected user may manage it
(``wordpress.redirection_ready``; ``manage_options`` by default, so an Administrator's
Application Password). Not built, on purpose:

* **Yoast Premium** keeps its redirects in an option behind its own admin screens; the
  REST route its editor uses is undocumented and Premium-only, and nothing here could test
  it short of a licensed install.
* **Rank Math** manages redirections through admin-ajax, not REST.

On those sites, or with no plugin, every write is refused with a message the agent puts in
its report, so the customer can add the redirect by hand.

The rules carry over from bl-site, made stricter where WordPress verifies nothing:

* ``scan`` is the same two-run confirmation over the site's own sitemap (core
  ``wp-sitemap.xml``, Yoast or Rank Math, via robots.txt), sharing bl-site's history file.
* ``find_target`` proposes only a live post or page with the dead URL's exact slug
  (``match_tier: "slug"``). WordPress already 301s many of those itself
  (``wp_old_slug_redirect``, ``redirect_guess_404_permalink``), so a 404 that survives is
  usually a case for a person; ``found: false`` is the normal answer.
* ``propose`` checks that the old URL really answers 404/410 (a redirect over a live URL
  would hide a real page), that the target answers 200 on this site, and that no redirect for
  it exists yet. Then one of two things (owner's decision, 2026-12-13):

  - **Applied automatically** when the tool itself, not the agent, finds the target: it runs
    ``find_target`` again and the one exact-slug match is the ``new_path`` asked for. Both
    URLs are fetched again right before the redirect is created enabled, titled
    ``AUTO_TITLE``. A plugin version that saves it disabled anyway gets a bulk enable, after
    one more check; if Redirection still reports it off, it is reported as pending.
    The agent cannot claim this tier: it passes no ``match_tier`` here, as on bl-site
    ``_refuse_unpublishable_tier`` reads the tier back instead of accepting it.
  - **Saved disabled**, titled ``AGENT_TITLE``, in every other case: no exact match, a target
    the agent got by other means, or a check that could not run (an API error in the slug
    lookup, a page that did not answer). The owner enables it in Tools → Redirection.

  ``publish`` stays refused: there is nothing for an agent to publish by hand.
* ``scan`` also rechecks the redirects it applied automatically: one whose target now
  answers something other than 200 is switched off (never deleted, so the owner sees it), and
  listed as ``auto_disabled``. A site that does not answer at all switches nothing off.
* ``remove`` deletes only a redirect an agent created (either title), never one the owner made.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Optional
from urllib.parse import urlparse

from tools.site_adapters.wordpress import (
    WordPressSite,
    redirection_ready,
    site_from_profile,
)
from tools.site_adapters.wordpress_publish import Refusal
from tools.site_adapters.wordpress_seo import _same_site_path, sitemap_urls

# How an agent's redirects are told from the owner's in Redirection's list.
AGENT_TITLE = "BigLobster: propuesta del agente SEO (pendiente de revisión)"
AUTO_TITLE = "BigLobster: aplicada automáticamente por el agente SEO (mismo slug exacto)"
AGENT_TITLES = (AGENT_TITLE, AUTO_TITLE)
_RECHECK_CAP = 20
_DEAD = (404, 410)
_LIST_PAGE = 200

NOT_AVAILABLE = (
    "Este WordPress no puede recibir redirecciones del agente: no tiene el plugin Redirection "
    "activo, o el usuario de WordPress conectado no puede gestionarlo (por defecto solo un "
    "Administrador). Yoast Premium y Rank Math no tienen API para esto. No se ha creado nada: "
    "pon en el informe la URL muerta y el destino que propones, para que el cliente cree la "
    "redirección a mano."
)
PUBLISH_REFUSED = (
    "En WordPress las redirecciones que propone un agente se quedan DESACTIVADAS: las activa el "
    "propietario en Herramientas → Redirection, porque aquí el sitio no verifica nada por su "
    "cuenta. Las de slug exacto ya las activa 'propose' solo. No es un fallo: repórtala como "
    "pendiente de que el cliente la active."
)


def _ready(site: WordPressSite) -> None:
    if not redirection_ready(site):
        raise Refusal(NOT_AVAILABLE)


def _rows(site: WordPressSite) -> list[dict]:
    found = site.call("GET", "/redirection/v1/redirect", params={"per_page": _LIST_PAGE})
    items = found.get("items") if isinstance(found, dict) else found
    return [row for row in items or [] if isinstance(row, dict)]


def _row(row: dict) -> dict:
    action = row.get("action_data") if isinstance(row.get("action_data"), dict) else {}
    return {
        "id": row.get("id"),
        "old_path": row.get("url"),
        "new_path": action.get("url"),
        "enabled": bool(row.get("enabled")),
        "status": "live" if row.get("enabled") else "pending",
        "title": row.get("title"),
        "by_agent": row.get("title") in AGENT_TITLES,
        "auto": row.get("title") == AUTO_TITLE,
    }


def _path(site: WordPressSite, url: Optional[str], name: str) -> str:
    path = _same_site_path(site, url or "")
    if not path or "\n" in (url or ""):
        raise Refusal(f"'{name}' tiene que ser una ruta de este mismo sitio (por ejemplo '/2021/05/guia/').")
    return path


# ── detection ───────────────────────────────────────────────────────────────

def recheck_auto(site: WordPressSite) -> list[dict]:
    """Switch off each auto-applied redirect whose target stopped answering 200.

    Only rows titled ``AUTO_TITLE`` and enabled; never the owner's, never a pending proposal.
    Status 0 (the site did not answer) is a check that could not run, not a dead target.
    """
    if not redirection_ready(site):
        return []
    live = [r for r in _rows(site) if r.get("title") == AUTO_TITLE and r.get("enabled")]
    switched = []
    for row in live[:_RECHECK_CAP]:
        target = _row(row)["new_path"]
        try:
            status, _ = site.fetch_public(target or "")
        except ValueError:
            continue
        if status in (0, 200):
            continue
        site.call("POST", "/redirection/v1/bulk/redirect/disable", {"items": [str(row["id"])]})
        switched.append({"id": row.get("id"), "old_path": row.get("url"), "new_path": target,
                         "target_status": status})
    return switched


def scan(site: WordPressSite, confirm_missing: Callable[[set, Callable], dict]) -> dict:
    """bl-site's two-run sitemap diff, over this site's own sitemap, plus ``recheck_auto``."""
    auto_disabled = recheck_auto(site)
    root, urls, error = sitemap_urls(site)
    if error:
        # As on bl-site: a sitemap that did not load is not a sitemap that lost every URL,
        # and diffing it would wipe the only evidence the next run compares against.
        return {"error": f"{error}; no se toca el historial del escaneo", "status": 0,
                "auto_disabled": auto_disabled}

    def fetch(url: str) -> dict:
        try:
            status, body = site.fetch_public(url)
        except ValueError:
            return {"status": 0, "body": ""}
        return {"status": status, "body": body}

    return {"sitemap": root, **confirm_missing(set(urls), fetch), "auto_disabled": auto_disabled}


def _slug(old_path: str) -> str:
    segments = [s for s in urlparse(old_path).path.split("/") if s]
    return segments[-1].rsplit(".", 1)[0].lower() if segments else ""


def find_target(site: WordPressSite, old_path: str) -> dict:
    """A live post or page with the dead URL's exact slug, or ``found: false``."""
    slug = _slug(old_path)
    if not slug:
        return {"found": False, "reason": "la URL no tiene un slug que buscar"}
    site.index()
    matches = []
    for kind, route in (("post", "/wp/v2/posts"), ("page", "/wp/v2/pages")):
        for row in site.call("GET", route, params={"slug": slug, "status": "publish", "_fields": "id,link"}):
            matches.append((kind, row))
    if len(matches) != 1:
        return {"found": False, "reason": (
            f"ninguna entrada ni página publicada tiene el slug '{slug}'" if not matches else
            f"hay {len(matches)} contenidos con el slug '{slug}'; lo decide una persona")}
    kind, row = matches[0]
    new_path = _same_site_path(site, row.get("link") or "")
    if not new_path or new_path == urlparse(old_path).path:
        return {"found": False, "reason": "el único candidato es la misma URL"}
    return {"found": True, "new_path": new_path, "match_tier": "slug",
            "evidence": {"slug": slug, "type": kind, "id": row.get("id")}}


# ── writes ──────────────────────────────────────────────────────────────────

def _group_id(site: WordPressSite) -> int:
    found = site.call("GET", "/redirection/v1/group", params={"per_page": 50})
    groups = found.get("items") if isinstance(found, dict) else found
    for group in groups or []:
        if str(group.get("module_id")) == "1" and group.get("enabled", True):
            return int(group["id"])
    raise Refusal("Redirection no tiene ningún grupo de redirecciones de WordPress activo. No se ha "
                  "creado nada: repórtalo para que el cliente lo revise.")


def _check_paths(site: WordPressSite, old: str, new: str) -> None:
    if old == new:
        raise Refusal("old_path y new_path son la misma URL.")
    old_status, _ = site.fetch_public(old)
    if old_status not in _DEAD:
        raise Refusal(f"{old} responde {old_status or 'sin respuesta'}, no 404: redirigir una URL que "
                      "funciona taparía una página real. No se ha creado nada.")
    new_status, _ = site.fetch_public(new)
    if new_status != 200:
        raise Refusal(f"El destino {new} responde {new_status or 'sin respuesta'}, no 200. No se ha "
                      "creado nada.")


def _created(site: WordPressSite, answer: Any, old: str) -> dict:
    """The row just created: Redirection answers it, or the refreshed list."""
    if isinstance(answer, dict) and answer.get("id") and answer.get("url") == old:
        return answer
    rows = answer.get("items") if isinstance(answer, dict) and "items" in answer else _rows(site)
    mine = [r for r in rows or [] if r.get("url") == old and r.get("title") in AGENT_TITLES]
    if not mine:
        raise Refusal("Redirection no devolvió la redirección creada; revísalo en Herramientas → "
                      "Redirection antes de proponer otra.")
    return max(mine, key=lambda r: int(r.get("id") or 0))


def _exact_slug_match(site: WordPressSite, old: str, new: str) -> bool:
    """Whether this tool's own ``find_target`` picks exactly ``new`` for ``old``.

    A lookup that fails is a check that could not run: the redirect stays a proposal.
    """
    try:
        match = find_target(site, old)
    except (RuntimeError, ValueError):
        return False
    return bool(match.get("found")) and match.get("match_tier") == "slug" and match.get("new_path") == new


def _still_holds(site: WordPressSite, old: str, new: str) -> bool:
    """The old URL still answers 404/410 and the target 200, fetched now."""
    try:
        return site.fetch_public(old)[0] in _DEAD and site.fetch_public(new)[0] == 200
    except ValueError:
        return False


def _enable(site: WordPressSite, row: dict, old: str, new: str) -> bool:
    """Make sure an auto redirect is on: a plugin that ignored ``enabled`` gets a bulk enable."""
    if row.get("enabled"):
        return True
    if not _still_holds(site, old, new):
        return False
    site.call("POST", "/redirection/v1/bulk/redirect/enable", {"items": [str(row["id"])]})
    fresh = next((r for r in _rows(site) if str(r.get("id")) == str(row["id"])), {})
    return bool(fresh.get("enabled"))


def propose(site: WordPressSite, old_path: Optional[str], new_path: Optional[str]) -> dict:
    _ready(site)
    old, new = _path(site, old_path, "old_path"), _path(site, new_path, "new_path")
    _check_paths(site, old, new)
    existing = next((r for r in _rows(site) if r.get("url") == old), None)
    if existing:
        raise Refusal(f"Ya hay una redirección para {old} en Redirection (id {existing.get('id')}). "
                      "No se ha creado otra.")
    auto = _exact_slug_match(site, old, new) and _still_holds(site, old, new)
    answer = site.call("POST", "/redirection/v1/redirect", {
        "url": old, "match_type": "url", "action_type": "url", "action_code": 301,
        "action_data": {"url": new}, "group_id": _group_id(site),
        "title": AUTO_TITLE if auto else AGENT_TITLE, "regex": False,
        "enabled": auto, "status": "enabled" if auto else "disabled",
    })
    row = _created(site, answer, old)
    result = {"success": True, "id": row.get("id"), "old_path": old, "new_path": new}
    if auto and _enable(site, row, old, new):
        return {**result, "status": "live", "applied": True, "match_tier": "slug",
                "note": ("ACTIVADA automáticamente en Redirection: el destino es la única entrada o "
                         "página publicada con el mismo slug exacto. Repórtala como aplicada.")}
    if auto:
        return {**result, "status": "pending", "applied": False,
                "note": ("Era de slug exacto, pero Redirection no la dejó activa: queda DESACTIVADA "
                         "(con el título de aplicada automáticamente) hasta que el propietario la "
                         "active en Herramientas → Redirection. Repórtala como pendiente.")}
    if row.get("enabled"):
        # A plugin version that ignored "disabled" on create: switch it off at once.
        site.call("POST", "/redirection/v1/bulk/redirect/disable", {"items": [str(row["id"])]})
    return {**result, "status": "pending", "applied": False,
            "note": ("Guardada DESACTIVADA en Redirection: no funciona hasta que el propietario la "
                     "active en Herramientas → Redirection. No intentes publicarla.")}


def remove(site: WordPressSite, redirect_id: Optional[int]) -> dict:
    if not redirect_id:
        raise Refusal("remove requiere 'redirect_id'.")
    _ready(site)
    row = next((r for r in _rows(site) if str(r.get("id")) == str(redirect_id)), None)
    if row is None:
        raise Refusal(f"No hay ninguna redirección con id {redirect_id} en Redirection.")
    if row.get("title") not in AGENT_TITLES:
        raise Refusal(f"La redirección {redirect_id} la creó el propietario, no un agente: no se borra. "
                      "Si crees que está mal, repórtalo.")
    site.call("POST", "/redirection/v1/bulk/redirect/delete", {"items": [str(redirect_id)]})
    return {"success": True, "removed": int(redirect_id)}


def _list(site: WordPressSite) -> dict:
    _ready(site)
    return {"redirects": [_row(r) for r in _rows(site)]}


def _find_target(site: WordPressSite, old_path: Optional[str]) -> dict:
    if not old_path:
        raise Refusal("find_target requiere 'old_path'.")
    return find_target(site, old_path)


def run(action: str, *, old_path: Optional[str] = None, new_path: Optional[str] = None,
        redirect_id: Optional[int] = None, confirm_missing: Callable[[set, Callable], dict],
        discover_legacy: Callable[[str], dict], site: Optional[WordPressSite] = None) -> str:
    """Answer one ``bl_site_redirect`` call on this profile's WordPress."""
    if action == "publish":
        raise Refusal(PUBLISH_REFUSED)
    handlers: dict[str, Callable[[WordPressSite], dict]] = {
        "scan": lambda s: scan(s, confirm_missing),
        "scan_legacy": lambda s: discover_legacy(s.site_url),
        "find_target": lambda s: _find_target(s, old_path),
        "list": _list,
        "propose": lambda s: propose(s, old_path, new_path),
        "remove": lambda s: remove(s, redirect_id),
    }
    if action not in handlers:
        raise Refusal(f"Acción desconocida '{action}'. Usa 'scan', 'scan_legacy', 'find_target', "
                      "'list', 'propose' o 'remove' ('publish' no existe en WordPress).")
    return json.dumps(handlers[action](site or site_from_profile()), ensure_ascii=False)
