"""``explorador_registro``: the Explorador's do-not-repeat list and success-case catalogue.

Two JSON files in the profile's workspace, the same shape ``/opt/data/scripts/registro.py``
has always written, because the content team reads them:

- ``workspace/directories/registro.json`` — ``{"sitios": [{sitio, url, email, estado,
  notas, fecha}]}``: every directory, list or marketplace where BigLobster signed up or
  tried to. The Explorador checks it before opening a sign-up form, so it never registers
  twice.
- ``workspace/social/casos-exito.json`` — ``{"_note", "actualizado", "casos": [{id, titulo,
  ciudad, resumen, fuente, estado, video_id}]}``: real businesses that grew with AI, each
  with the exact source URL.

The tool is deliberately narrow. The paths are fixed here, never taken from an argument;
every field is a bounded string; an ``estado`` is one of a closed set; a source must be an
http(s) URL. It replaces a Python escape (``phone_exec``) that could read every secret in
the pod, so it must never grow a way to name another file.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

try:
    import fcntl
except ImportError:  # pragma: no cover - non-Unix: no cross-process lock, like plugins/social/inbox.py
    fcntl = None
from typing import Any
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Bangkok")  # registro.py's clock; the dates already in the files use it
DIR_STATES = ("pendiente", "registrado", "bloqueado", "descartado")
CASOS_NOTE = ("Casos de éxito detectados por el explorador. Marcar 'usado' al convertirlos "
              "en vídeo (campo video_id).")
LIMITS = {"texto": 200, "sitio": 120, "url": 300, "email": 120, "notas": 600, "estado": 20,
          "titulo": 300, "resumen": 600, "fuente": 500, "ciudad": 80}
LIST_CAP = 200

REGISTRO_SCHEMA: dict[str, Any] = {
    "name": "explorador_registro",
    "description": (
        "The Explorador's two registries. Directories: action='dir_list' (optional estado) "
        "lists every site already tried; action='dir_check' (texto: a name or domain) says "
        "whether BigLobster is already there; action='dir_add' records a new site (sitio, url, "
        "estado, optional email and notas) and refuses one already listed; action='dir_update' "
        "changes the estado or notas of a listed site (sitio as listed). estado is one of "
        "pendiente, registrado, bloqueado, descartado. Success cases: action='caso_check' "
        "(texto) says whether a business is already catalogued; action='caso_add' records a new "
        "one (titulo, resumen, fuente = the exact source URL, optional ciudad) and returns its "
        "id. Never invent a city, figure or source: leave a field empty when the source does "
        "not say it."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string",
                       "enum": ["dir_list", "dir_check", "dir_add", "dir_update", "caso_check", "caso_add"]},
            "texto": {"type": "string", "description": "dir_check / caso_check: name, domain or business to look up."},
            "sitio": {"type": "string", "description": "dir_add / dir_update: the site's name."},
            "url": {"type": "string", "description": "dir_add: the site's URL (https://...)."},
            "email": {"type": "string", "description": "dir_add: the e-mail used to sign up, if any."},
            "estado": {"type": "string", "enum": list(DIR_STATES),
                       "description": "dir_add / dir_update / dir_list filter."},
            "notas": {"type": "string", "description": "dir_add / dir_update: short notes."},
            "titulo": {"type": "string", "description": "caso_add: 'Business: result in one line'."},
            "resumen": {"type": "string", "description": "caso_add: two lines with the figures the source gives."},
            "fuente": {"type": "string", "description": "caso_add: exact source URL."},
            "ciudad": {"type": "string", "description": "caso_add: city, only if the source says it."},
        },
        "required": ["action"],
    },
}


class RegistroError(ValueError):
    """A refusal the model can act on; its text goes back as the tool error."""


def _workspace() -> Path:
    from hermes_constants import get_hermes_home

    return Path(get_hermes_home()) / "workspace"


def _dirs_path() -> Path:
    return _workspace() / "directories" / "registro.json"


def _casos_path() -> Path:
    return _workspace() / "social" / "casos-exito.json"


def _now() -> str:
    return datetime.now(TZ).isoformat(timespec="seconds")


def _norm(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode()
    return " ".join(value.lower().replace("-", " ").replace("/", " ").split())


def _compact(value: str) -> str:
    """'Product Hunt' == 'producthunt'; the key registro.py matched on."""
    return _norm(value).replace(" ", "")


def _domain(url: str) -> str:
    host = re.sub(r"^[a-z]+://", "", (url or "").strip().lower()).split("/")[0]
    return host.removeprefix("www.")


def _field(args: dict, name: str, *, required: bool = False) -> str:
    raw = args.get(name)
    value = "" if raw is None else str(raw).strip()
    if required and not value:
        raise RegistroError(f"{name} is required")
    if len(value) > LIMITS[name]:
        raise RegistroError(f"{name} is longer than {LIMITS[name]} characters")
    return value


def _http_url(args: dict, name: str, *, required: bool) -> str:
    value = _field(args, name, required=required)
    if not value:
        return value
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
    except ValueError:
        host, parts = "", None
    if (parts is None or parts.scheme not in ("http", "https") or "." not in host
            or parts.username or parts.password or re.search(r"\s", value)):
        raise RegistroError(f"{name} must be an http(s) URL with a host and no credentials")
    return value


def _estado(args: dict, *, required: bool) -> str:
    value = _field(args, "estado", required=required)
    if value and value not in DIR_STATES:
        raise RegistroError(f"estado must be one of {', '.join(DIR_STATES)}")
    return value


@contextmanager
def _locked(path: Path, key: str, defaults: dict):
    """Load ``path`` under an exclusive lock, yield it, write it back atomically if changed."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(path.name + ".lock")
    with open(lock_path, "ab") as lock:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8-sig"))
            if not isinstance(data, dict) or not isinstance(data.get(key), list):
                raise RegistroError(f"{path.name} has no '{key}' list; fix the file by hand")
        else:
            data = {**defaults, key: []}
        before = json.dumps(data, sort_keys=True)
        yield data
        if json.dumps(data, sort_keys=True) != before:
            fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, path)


def _site_row(site: dict) -> dict:
    return {k: site.get(k, "") for k in ("sitio", "url", "estado", "fecha", "notas")}


def _site_matches(sitios: list[dict], texto: str) -> list[dict]:
    key = _compact(texto)
    domain = _domain(texto) if "." in texto else ""
    if not key:
        return []
    hits = []
    for site in sitios:
        name, url = _compact(site.get("sitio", "")), site.get("url", "")
        if len(key) < 4 or len(name) < 4:  # "AI" would match half the list
            same = key == name
        else:
            same = key in name or name in key or key in _compact(url)
        if same or (domain and domain == _domain(url)):
            hits.append(site)
    return hits


def _dir_list(args: dict) -> dict:
    estado = _estado(args, required=False)
    with _locked(_dirs_path(), "sitios", {}) as data:
        sitios = [s for s in data["sitios"] if not estado or s.get("estado") == estado]
    return {"total": len(sitios), "sitios": [_site_row(s) for s in sitios[-LIST_CAP:]],
            "truncated": len(sitios) > LIST_CAP}


def _dir_check(args: dict) -> dict:
    texto = _field(args, "texto", required=True)
    with _locked(_dirs_path(), "sitios", {}) as data:
        hits = _site_matches(data["sitios"], texto)
    return {"exists": bool(hits), "matches": [_site_row(s) for s in hits]}


def _dir_add(args: dict) -> dict:
    sitio = _field(args, "sitio", required=True)
    url = _http_url(args, "url", required=True)
    estado = _estado(args, required=True)
    email, notas = _field(args, "email"), _field(args, "notas")
    with _locked(_dirs_path(), "sitios", {}) as data:
        hits = _site_matches(data["sitios"], sitio) or _site_matches(data["sitios"], url)
        if hits:
            raise RegistroError(f"already listed: {hits[0].get('sitio')} ({hits[0].get('estado')}, "
                                f"{hits[0].get('fecha', '')}); use dir_update to change it")
        data["sitios"].append({"sitio": sitio, "url": url, "email": email, "estado": estado,
                               "notas": notas, "fecha": _now()})
    return {"added": sitio, "estado": estado}


def _dir_update(args: dict) -> dict:
    sitio = _field(args, "sitio", required=True)
    estado = _estado(args, required=False)
    notas = _field(args, "notas") if "notas" in args else None
    if not estado and notas is None:
        raise RegistroError("dir_update needs estado or notas")
    with _locked(_dirs_path(), "sitios", {}) as data:
        exact = [s for s in data["sitios"] if _compact(s.get("sitio", "")) == _compact(sitio)]
        if len(exact) != 1:
            raise RegistroError(f"no single site named {sitio!r} in the registry; use dir_check "
                                "for the exact name")
        site = exact[0]
        if estado:
            site["estado"] = estado
        if notas is not None:
            site["notas"] = notas
        site["fecha"] = _now()
    return {"updated": site["sitio"], "estado": site["estado"]}


def _caso_matches(casos: list[dict], texto: str) -> list[dict]:
    words = [w for w in _norm(texto).split() if len(w) > 3]
    if not words:
        return []
    hits = []
    for caso in casos:
        hay = _norm(f"{caso.get('titulo', '')} {caso.get('ciudad', '')} {caso.get('fuente', '')}")
        score = sum(1 for w in words if w in hay)
        if score >= max(1, (len(words) * 2 + 2) // 3):
            hits.append((score, caso))
    return [c for _, c in sorted(hits, key=lambda hit: -hit[0])]


def _caso_row(caso: dict) -> dict:
    return {k: caso.get(k, "") for k in ("id", "titulo", "estado", "fuente")}


def _caso_check(args: dict) -> dict:
    texto = _field(args, "texto", required=True)
    with _locked(_casos_path(), "casos", {"_note": CASOS_NOTE}) as data:
        hits = _caso_matches(data["casos"], texto)
    return {"exists": bool(hits), "matches": [_caso_row(c) for c in hits[:10]]}


def _next_caso_id(casos: list[dict]) -> str:
    numbers = [int(m.group(1)) for c in casos if (m := re.fullmatch(r"CE-(\d+)", str(c.get("id", ""))))]
    return f"CE-{max(numbers, default=0) + 1:02d}"


def _caso_add(args: dict) -> dict:
    titulo = _field(args, "titulo", required=True)
    resumen = _field(args, "resumen") or titulo
    fuente = _http_url(args, "fuente", required=True)
    ciudad = _field(args, "ciudad")
    prefix = _compact(titulo)[:24]
    with _locked(_casos_path(), "casos", {"_note": CASOS_NOTE}) as data:
        for caso in data["casos"]:
            if caso.get("fuente") == fuente:
                raise RegistroError(f"already catalogued from that source: {caso.get('id')}")
            if prefix in _compact(caso.get("titulo", "")):
                raise RegistroError(f"already catalogued: {caso.get('id')} | {caso.get('titulo')}")
        new_id = _next_caso_id(data["casos"])
        data["casos"].append({"id": new_id, "titulo": titulo, "ciudad": ciudad, "resumen": resumen,
                              "fuente": fuente, "estado": "nuevo", "video_id": ""})
        data["actualizado"] = _now()
    return {"added": new_id, "titulo": titulo}


ACTIONS = {"dir_list": _dir_list, "dir_check": _dir_check, "dir_add": _dir_add,
           "dir_update": _dir_update, "caso_check": _caso_check, "caso_add": _caso_add}


def handle_registro(args: dict[str, Any], **_kwargs: Any) -> str:
    args = args or {}
    action = args.get("action")
    if action not in ACTIONS:
        return json.dumps({"success": False, "error": f"action must be one of {', '.join(ACTIONS)}"})
    try:
        result = ACTIONS[action](args)
    except RegistroError as exc:
        return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False)
    except (OSError, json.JSONDecodeError) as exc:
        return json.dumps({"success": False, "error": f"registry unreadable: {type(exc).__name__}"})
    return json.dumps({"success": True, **result}, ensure_ascii=False)
