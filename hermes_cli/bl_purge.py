"""Delete what one rental left inside Hermes (fork-owned).

Two callers: ``hermes_cli/bl_offboarding.py``, for a customer who cancelled, once the owner
confirms it on ``/bajas``; and ``scripts/bl_purge_order.py``, for a rehearsal order. Both build a
``target`` (plain JSON, so an interrupted deletion can carry on from it) and hand it to ``apply``,
which can run again on the same target: what is already gone is skipped.

What goes: the order's records in every state file, its connect sessions, the lead bot's registry
entries, the business rules, the Search Console history, the daily figures of ``/control/metricas``, the log of our entries to
their panel and the permission the customer gave with
Google, the profile (jobs, memory, sessions, ``.env``), its line in ``tenant_profiles`` and the
site's backups. The pool instance is retired, never set free: it holds this customer's data.

What lives outside Hermes (the hosted site, Chatwoot, Dograh) is the host runner's to delete. ``/bajas``
queues that itself; for a rehearsal, ``apply(..., delete_sites=True)`` leaves the hosted site to
``bl_site_ops.cleanup_sweep``.
"""

from __future__ import annotations

import asyncio
import shutil
from pathlib import Path
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from hermes_cli import bl_rental_webhook as rental
from hermes_cli import bl_site_ops
from hermes_cli.bl_metrics import store as metrics

BACKUPS_DIRNAME = "bl-site-backups"
# Files whose records are keyed by order id, and the key holding those records ("" = the top level).
BY_ORDER = (("bl_rental_orders.json", ""), ("bl_order_notices.json", "orders"),
            ("bl_order_notices.json", "once"), ("bl_order_notices.json", "renewed"),
            ("bl_site_domains.json", "domains"), ("bl_chat_setup.json", "chats"),
            ("bl_voice_setup.json", "voices"), ("bl_whatsapp_setup.json", "numbers"), ("bl_site_password.json", "orders"))


class Refused(ValueError):
    """What was asked for is not a customer's rental; the text says why."""


def order_profile(record: dict) -> str:
    result = record.get("result")
    result = result if isinstance(result, dict) else {}
    return str(result.get("profile") or record.get("profile") or "")


def order_site(record: dict) -> str:
    result = record.get("result")
    result = result if isinstance(result, dict) else {}
    return str(result.get("site_url") or record.get("site_url") or "").rstrip("/")


def host_of(url: str) -> str:
    try:
        host = urlsplit(url).hostname or ""
    except ValueError:
        return ""
    return host.lower().removeprefix("www.")


def profile_site(profile: str) -> str:
    """``BL_SITE_URL`` of a profile's ``.env``, or ""."""
    try:
        lines = (rental._hermes_home() / "profiles" / profile / ".env").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return ""
    for line in lines:
        key, _, value = line.partition("=")
        if key.strip() == "BL_SITE_URL":
            return value.strip().strip("'\"").rstrip("/")
    return ""


def is_reference(site_url: str) -> bool:
    """The canary, at either of its addresses."""
    host = host_of(site_url)
    return host == host_of(bl_site_ops.REFERENCE_URL) or host.split(".")[0] == bl_site_ops.REFERENCE_APP


def check(profile: str, sites: Iterable[str]) -> None:
    """Raise ``Refused`` unless ``profile`` is a rental (``bl-…``) and no site is the reference."""
    if not profile.startswith("bl-") or "/" in profile or ".." in profile:
        raise Refused(f"{profile!r} is not a rental (bl-…): refusing.")
    if any(is_reference(site) for site in sites):
        raise Refused(f"{profile} is the reference instance {bl_site_ops.REFERENCE_URL}: refusing.")


def target(profile: str, order_ids: Iterable[str]) -> dict[str, Any]:
    """Who to delete: the profile, its orders and every address and account tied to them. Reads only.

    ``profile`` may be "" for a paid order nobody ever connected: it has records and no profile."""
    order_ids = sorted(set(order_ids))
    orders = rental._load_state("bl_rental_orders.json")
    domains = rental._load_state("bl_site_domains.json").get("domains") or {}
    chats = rental._load_state("bl_chat_setup.json").get("chats") or {}
    voices = rental._load_state("bl_voice_setup.json").get("voices") or {}
    sites = {order_site(orders.get(oid) or {}) for oid in order_ids}
    if profile:
        sites.add(profile_site(profile))
    for oid in order_ids:
        record = domains.get(oid) or {}
        sites.add(str(record.get("site_url") or "").rstrip("/"))
        if record.get("domain"):
            sites.add(f"https://{record['domain']}")
    sites.discard("")
    if profile:
        check(profile, sites)
    registry = rental._load_state("bl_chat_registry.json").get("entries") or {}
    accounts = {str(key) for key, item in registry.items()
                if profile and isinstance(item, dict) and item.get("profile") == profile}
    chat_accounts = {}  # the account, and the order it was made for: the runner checks the two match
    voice_flows = []
    for oid in order_ids:
        voice = voices.get(oid) or {}
        for account in ((chats.get(oid) or {}).get("account_id"), voice.get("account_id")):
            if account:
                chat_accounts.setdefault(str(account), oid)
        if voice.get("workflow_id"):
            voice_flows.append({"workflow_id": str(voice["workflow_id"]), "order_id": oid})
    instances = [{"site_url": e["site_url"], "coolify_uuid": str(e.get("coolify_uuid") or "")}
                 for e in rental._load_state("bl_site_instances.json").get("instances") or []
                 if isinstance(e, dict) and str(e.get("site_url") or "").rstrip("/") in sites]
    return {"profile": profile, "orders": order_ids, "sites": sorted(sites), "registry": sorted(accounts),
            "chat_accounts": chat_accounts, "voice_flows": voice_flows, "instances": instances,
            "domains": sorted(str(domains[oid]["domain"]) for oid in order_ids if (domains.get(oid) or {}).get("domain"))}


def _tenant_lines(home: Path) -> list[str]:
    try:
        text = (home / "tenant_profiles").read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return []
    return [line.strip() for line in text.splitlines() if line.strip()]


def _search_console_files(t: dict) -> list[Path]:
    """This customer's own Search Console files, daily figures and panel entries; a host another profile also works on is kept."""
    root = rental._hermes_home()
    folder, profiles = root / "search-console", root / "profiles"
    others = {host_of(profile_site(p.name)) for p in (profiles.iterdir() if profiles.is_dir() else [])
              if p.name != t["profile"]}
    hosts = {host_of(site) for site in t["sites"]} - others - {""}
    paths = [p for host in sorted(hosts)
             for p in (folder / f"{host}.json", folder / "access" / f"{host}.json", *metrics.files(root, host))]
    if t["profile"]:
        paths.append(root / "bl_panel_entries" / f"{t['profile']}.json")  # bl_control_panel.py: who opened their panel
    return [p for p in paths if p.is_file()]


def _records(t: dict) -> list[tuple[str, str, str]]:
    found = []
    for filename, key in BY_ORDER:
        state = rental._load_state(filename)
        holder = state.get(key) if key else state
        found += [(filename, key, oid) for oid in t["orders"] if isinstance(holder, dict) and oid in holder]
    return found


def _sessions(t: dict) -> list[str]:
    return [sid for sid, s in rental._load_state("bl_connect_sessions.json").items()
            if isinstance(s, dict) and isinstance(s.get("order"), dict) and s["order"].get("order_id") in t["orders"]]


def _folder(parent: str, profile: str) -> Optional[Path]:
    path = rental._hermes_home() / parent / profile
    return path if profile and path.is_dir() and not path.is_symlink() else None


def _house_rules(profile: str) -> Optional[Path]:
    """What the owner edited on ``/reglas`` for a customer whose text the lead bot keeps as a file."""
    from hermes_cli import bl_house_rules

    name = profile.removeprefix("bl-")
    if name == profile or name == bl_house_rules.NAME or name not in bl_house_rules.NAMES:
        return None
    path = rental._hermes_home() / bl_house_rules.filename(name)
    return path if path.is_file() else None


def describe(t: dict) -> list[str]:
    """What ``apply`` would remove right now, one line each."""
    out = [f"remove {name}{' → ' + key if key else ''}[{oid}]" for name, key, oid in _records(t)]
    out += [f"remove connect session {sid[:8]}…" for sid in _sessions(t)]
    out += [f"remove lead-bot registry entry, account {a}" for a in t["registry"]]
    if t["profile"] in (rental._load_state("bl_business_rules.json").get("profiles") or {}):
        out.append(f"remove business rules of {t['profile']}")
    if house := _house_rules(t["profile"]):
        out.append(f"delete {house}")
    out += [f"delete {path}" for path in _search_console_files(t)]
    if _folder("profiles", t["profile"]):
        out.append(f"delete profile {t['profile']}")
    if t["profile"] in _tenant_lines(rental._hermes_home()):
        out.append(f"remove {t['profile']} from tenant_profiles")
    if backups := _folder(BACKUPS_DIRNAME, t["profile"]):
        out.append(f"delete backups {backups}")
    out += [f"retire pool instance {i['site_url']}" for i in t["instances"]]
    return out


async def apply(t: dict, reason: str, *, delete_sites: bool = False) -> None:
    """Remove it all. Raises when something could not go; running it again finishes the rest.

    ``delete_sites`` marks the retired instances for ``bl_site_ops.cleanup_sweep`` to delete."""
    from hermes_cli import bl_business_rules, bl_chat_registry
    from hermes_cli.bl_connect import sessions

    profile = t["profile"]
    if profile:
        check(profile, t["sites"])  # the target may come from a file
    search_console = _search_console_files(t)
    for account in t["registry"]:
        await bl_chat_registry.remove(account)
    if profile in (rental._load_state(bl_business_rules.FILENAME).get("profiles") or {}):
        await bl_business_rules.save(profile, {})  # empty rules drop the profile's entry
    if house := _house_rules(profile):
        house.unlink(missing_ok=True)
    async with sessions.lock:
        gone = _sessions(t)
        if gone:
            state = rental._load_state(sessions.FILENAME)
            for sid in gone:
                state.pop(sid, None)
            rental._save_state(sessions.FILENAME, state)
    for path in search_console:
        path.unlink(missing_ok=True)
    if _folder("profiles", profile):
        from hermes_cli.profiles import delete_profile
        await asyncio.to_thread(delete_profile, profile, yes=True)
    if backups := _folder(BACKUPS_DIRNAME, profile):
        await asyncio.to_thread(shutil.rmtree, backups)
    home = rental._hermes_home()
    async with rental._state_lock:
        lines = _tenant_lines(home)
        if profile in lines:  # after the profile: while it exists it must stay a tenant
            (home / "tenant_profiles").write_text("".join(f"{x}\n" for x in lines if x != profile), encoding="utf-8")
        for filename, key, order_id in _records(t):  # last: they are how a person finds what is left
            state = rental._load_state(filename)
            (state[key] if key else state).pop(order_id, None)
            rental._save_state(filename, state)
        for instance in t["instances"]:
            rental._retire_instance(instance["site_url"], ",".join(t["orders"]), reason,
                                    status="retired", delete=delete_sites)
