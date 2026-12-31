"""``explorador_propuesta``: what the Explorador asks for, and who answers.

Until 2026-12-28 every proposal went to the ``review`` column for the owner: 109 cards in 23 days,
about 100 of them information that asked for nothing. Now the code routes each one:

- a trend is stored for the Flow scriptwriter (``tendencias.json``) and asks for nothing;
- anything that costs money is discarded: the owner never pays (his words, 2026-12-29);
- an action that signs, writes to a person, uses the owner's data or cannot be undone waits for
  the owner, whatever the agent or the reviewer say (``delicate_reasons``);
- any other action goes to a second model (``revisor.py``), which approves it, discards it or passes
  it to the owner. It can never lower a delicate one, and without an answer nothing is approved.

The owner answers «sí D7» or «no D7» in Telegram (``decisiones.py``). At most ``MAX_ASKS`` questions a
day; one unanswered for ``ANSWER_DAYS`` is discarded, so silence never approves.

``workspace/explorador/propuestas.json`` is the record; the kanban card only shows it. The file is
created by ``scripts/setup_explorador_job.py``: until then this tool is hidden and the
Explorador works as it did (``active``).

What this does not do: it cannot stop the agent from acting on the phone without asking. It decides
what counts as approved.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional

from plugins.explorador import revisor, tablero, textos
from plugins.explorador.registry import RegistroError, _compact, _http_url, _locked, _norm, _workspace

logger = logging.getLogger(__name__)

DAY = 86400
MAX_ASKS = 3
ANSWER_DAYS = 7
REMIND_DAYS = 5
TREND_DAYS = 21
MAX_TRENDS = 200
LIMITS = {"titulo": 120, "que": 600, "porque": 500, "coste": 120, "resultado": 400, "tarjeta": 40}
FLAGS = {
    "paga": "cuesta dinero o pide tarjeta",
    "contacta_personas": "escribe o llama a una persona",
    "datos_de_brais": "usa datos personales tuyos",
    "compromete": "firma, acepta condiciones o no se puede deshacer",
}

SCHEMA: dict[str, Any] = {
    "name": "explorador_propuesta",
    "description": (
        "What needs someone's yes, and the trends you find. action='lista' first in every run: the "
        "approved proposals to carry out now, the board's ready cards (listas: your pending work, complete), "
        "the recent refusals with their reason, and the owner's rules. action='tendencia' (titulo, que = the format and why it works, url) stores a trend for "
        "the scriptwriter; it needs no approval. action='enviar' (titulo, que = exactly what you would "
        "do, porque, url, coste, and the four yes/no flags) asks for permission; the answer says "
        "aprobada (do it now), descartada (do not, and do not propose it again) or espera (the owner "
        "decides; go on with something else). If the action publishes or sends a text, `texto` is that exact "
        "text. action='texto' (texto, fuentes) checks a text that needs no permission, such as a listing's "
        "description or a helpful reply, and must come before writing it anywhere: every figure and fact needs "
        "its source page in `fuentes`, and nothing may claim clients, projects or results of ours. "
        "action='hecha' (id, resultado) closes an approved one."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["lista", "tendencia", "enviar", "texto", "hecha"]},
            "titulo": {"type": "string", "description": "Short title, in Spanish, 120 characters at most."},
            "que": {"type": "string", "description": "enviar: the exact action, in Spanish, as the owner would read it. 600 characters at most."},
            "porque": {"type": "string", "description": "enviar: what BigLobster gains."},
            "url": {"type": "string", "description": "The page it is about (https://...)."},
            "coste": {"type": "string", "description": "enviar: 'gratis' or the price with its currency and period."},
            **{name: {"type": "boolean", "description": f"enviar: true if it {what}."} for name, what in {
                "paga": "costs money or asks for a card",
                "contacta_personas": "writes to or calls a person",
                "datos_de_brais": "uses the owner's name, phone, photo or documents",
                "compromete": "signs, accepts terms, changes what we sell or cannot be undone",
            }.items()},
            "texto": {"type": "string", "description": "texto / enviar: the exact text others will read."},
            "fuentes": {"type": "array", "items": {"type": "string"},
                        "description": "texto / enviar: the pages (https) that say each figure and fact, 3 at most."},
            "tarjeta": {"type": "string", "description": "enviar: the card on the board, if it already has one."},
            "id": {"type": "string", "description": "hecha: the proposal, such as D7."},
            "resultado": {"type": "string", "description": "hecha: what you did, with the link."},
        },
        "required": ["action"],
    },
}


def _dir() -> Path:
    return _workspace() / "explorador"


def ledger_path() -> Path:
    return _dir() / "propuestas.json"


def trends_path() -> Path:
    return _dir() / "tendencias.json"


def rules_path() -> Path:
    return _dir() / "normas.md"


def active() -> bool:
    return ledger_path().is_file()


def ledger():
    return _locked(ledger_path(), "propuestas", {})


def rules() -> str:
    """The owner's own rules. Kept on the server, not in the repository, which is public."""
    try:
        return rules_path().read_text(encoding="utf-8-sig").strip()[:4000]
    except FileNotFoundError:
        return ""


# ---------------------------------------------------------------------------
# What only the owner decides
# ---------------------------------------------------------------------------

_HARMLESS = re.compile(
    r"\b0(?:[.,]0+)? ?(?:usd|eur|euros|gbp)\b|\$ ?0(?![\d.,])"
    r"|\b(?:sin|no (?:pide|requiere|exige|necesita|hace falta|hay que))\s+(?:(?:dar|ninguna?|la|una|un|de|el)\s+){0,3}"
    r"(?:tarjeta|pagos?|pagar|coste|suscripcion|contrato|compromiso|dinero)\b"
    # A card of the board, not a bank card; and joining only to read.
    r"|\bescrit[oa]s? en la tarjeta\b|\btarjeta t_[0-9a-f]+\b"
    r"|\bsin (?:presentar(?:se|nos) ni )?escribir\b")
_DELICATE = {
    "paga": re.compile(
        r"[$€£]\s?\d|\d\s?(?:[$€£]|usd|eur|gbp|thb|euros?|dolar(?:es)?|libras)\b|\d\s?[€$£]"
        r"|\b(?:pag(?:o|os|ar|ue|amos)|tarjeta|suscripcion|suscribir(?:se|nos)?|compr(?:a|ar|amos)|contratar)\b"),
    "contacta_personas": re.compile(
        r"\b(?:mensajes? privados?|mensajes? directos?|dms?|en frio|llamar a|llamada a"
        r"|(?:email|correo|mensaje|whatsapp)s? (?:a|al|para)|(?:escribir|escribirle|contactar)(?: a| al| con| por)?)\b"),
    "datos_de_brais": re.compile(
        r"\b(?:brais|dni|nie|pasaporte|documento de identidad|numero de telefono|numero de movil"
        r"|nombre y telefono|direccion postal|selfie)\b"),
    "compromete": re.compile(
        r"\b(?:contratos?|firm(?:a|ar)|exclusividad|terminos y condiciones|condiciones de pago|comision(?:es)?"
        r"|cambiar (?:el |los |la )?(?:precios?|oferta)|borrar|eliminar|cerrar la cuenta|dar de baja)\b"),
}


# An action that others will read: the owner and the reviewer must see the words.
_PUBLISHES = re.compile(
    r"\b(?:publicar|responder|contestar|comentar|(?:mandar|enviar|escribir) (?:\w+ ){0,2}"
    r"(?:mensajes?|correos?|emails?|respuestas?|posts?|comentarios?))\b")


def _plain(text: str) -> str:
    """``_norm`` drops the currency signs and joins hyphens; here they matter."""
    text = re.sub(r"([€£])", lambda m: {"€": " eur ", "£": " gbp "}[m.group(1)], text or "")
    return _norm(text)


NEVER_PAY = "nunca pagamos: solo sitios gratis (Brais, 2026-12-29)"


def costs_money(proposal: dict[str, Any]) -> bool:
    """Its own flag or its cost. Money only mentioned in the text is not proof: that one is asked."""
    return bool(proposal.get("paga") or _DELICATE["paga"].search(_HARMLESS.sub(" ", _plain(proposal["coste"]))))


def delicate_reasons(proposal: dict[str, Any]) -> list[str]:
    """Why only the owner may approve it; empty when the reviewer may. The flags are the agent's word,
    so the text is read too. A false alarm costs one question; a miss would cost the owner's say."""
    text = _HARMLESS.sub(" ", _plain(" . ".join(proposal.get(k) or "" for k in ("titulo", "que", "coste"))))
    return [words for flag, words in FLAGS.items()
            if proposal.get(flag) is not False or _DELICATE[flag].search(text)]


# ---------------------------------------------------------------------------
# The record
# ---------------------------------------------------------------------------

def _text(args: dict, name: str, *, required: bool = False) -> str:
    value = " ".join(str(args.get(name) or "").split())
    if required and not value:
        raise RegistroError(f"{name} is required")
    if len(value) > LIMITS[name]:
        raise RegistroError(f"{name} has {len(value)} characters and {LIMITS[name]} is the most; shorten it")
    return value


def find(data: dict, ref: str) -> Optional[dict]:
    ref = str(ref or "").strip().upper().removeprefix("D")
    return next((p for p in data["propuestas"] if p["id"] == f"D{ref}"), None)


def _same(one: dict, other: dict) -> bool:
    return _compact(one["titulo"]) == _compact(other["titulo"]) or (
        bool(one["url"]) and one["url"] == other["url"] and _compact(one["que"]) == _compact(other["que"]))


def move(proposal: dict, state: str, by: str, reason: str = "") -> None:
    """The one place a state changes; the card follows, and never the other way round."""
    proposal.update(estado=state, por=by, motivo=reason[:300], cambiada=int(time.time()))
    tablero.show(proposal)


def _review(proposal: dict) -> None:
    """Route one proposal. Never approves without an explicit answer from the reviewer."""
    if costs_money(proposal):
        return move(proposal, "descartada", "norma", NEVER_PAY)
    reasons = delicate_reasons(proposal)
    if reasons:
        proposal["delicado"] = reasons
        return move(proposal, "espera", "norma", "; ".join(reasons))
    verdict = revisor.review(proposal, rules())
    if verdict is None:
        return move(proposal, "sin_revisar", "norma", "el revisor no ha contestado")
    decision, reason = verdict
    state = {"aprobar": "aprobada", "descartar": "descartada"}.get(decision, "espera")
    if state == "espera":
        proposal["delicado"] = [reason or "el revisor prefiere que decidas tú"]
    move(proposal, state, "revisor", reason)


def _row(proposal: dict) -> dict:
    return {k: proposal.get(k, "") for k in ("id", "titulo", "que", "texto", "url", "tarjeta", "estado", "motivo")}


_ANSWERS = {
    "aprobada": "Aprobada: hazla ahora y ciérrala con action='hecha'.",
    "descartada": "Descartada: no la hagas ni la vuelvas a proponer.",
    "espera": "La decide Brais. No la hagas; sigue con otra cosa.",
    "preguntada": "La decide Brais. No la hagas; sigue con otra cosa.",
    "sin_revisar": "Sin revisar todavía. No la hagas; se revisa en la próxima ejecución.",
    "hecha": "Ya está hecha.",
    "caducada": "Brais no contestó a tiempo: descartada. No la vuelvas a proponer.",
}


_REWRITE = "No lo publiques ni lo propongas así. Corrige cada problema con una fuente real o quita la frase."


def _checked_text(args: dict) -> dict:
    texto, fuentes = textos.arguments(args)
    if not texto:
        raise RegistroError("texto is required")
    with ledger() as data:
        held = next((p for p in data["propuestas"] if p.get("texto") and p["estado"] not in ("aprobada", "hecha")
                     and _compact(p["texto"]) == _compact(texto)), None)
    if held:
        return {"aprobado": False, "siguiente": _ANSWERS[held["estado"]]}
    if problems := textos.check(texto, fuentes, rules()):
        return {"aprobado": False, "problemas": problems, "siguiente": _REWRITE}
    textos.keep(texto, fuentes)
    return {"aprobado": True, "siguiente": "Escríbelo tal cual, sin cambiar nada."}


def _send(args: dict) -> dict:
    proposal: dict = {k: _text(args, k, required=k in ("titulo", "que", "coste"))
                for k in ("titulo", "que", "porque", "coste", "tarjeta")}
    proposal["url"] = _http_url({"fuente": args.get("url")}, "fuente", required=False)
    for flag in FLAGS:
        if not isinstance(args.get(flag), bool):
            raise RegistroError(f"{flag} is required: true or false")
        proposal[flag] = args[flag]
    texto, fuentes = textos.arguments(args)
    if not texto and _PUBLISHES.search(_HARMLESS.sub(" ", _plain(f"{proposal['titulo']} . {proposal['que']}"))):
        raise RegistroError("this publishes or sends a text: pass it whole in texto, with its fuentes")
    proposal.update(texto=texto, fuentes=fuentes)
    with ledger() as data:
        known = next((p for p in data["propuestas"] if _same(p, proposal)), None)
        if known:
            return {**_row(known), "repetida": True, "siguiente": _ANSWERS[known["estado"]]}
    if texto and (problems := textos.check(texto, fuentes, rules())):
        return {"estado": "rechazado", "problemas": problems, "siguiente": _REWRITE}
    with ledger() as data:
        number = max((int(p["id"][1:]) for p in data["propuestas"]), default=0) + 1
        proposal["id"] = f"D{number}"
        proposal["creada"] = int(time.time())
        # On the record before the reviewer is asked: a run cut in the middle leaves it unreviewed.
        move(proposal, "sin_revisar", "explorador")
        data["propuestas"].append(proposal)
    return _settle(proposal["id"])


def _settle(ref: str) -> dict:
    """Review outside the lock (a model call), then write the outcome if nobody moved it meanwhile."""
    with ledger() as data:
        proposal = dict(find(data, ref) or {})
    if proposal.get("estado") == "sin_revisar":
        _review(proposal)
        with ledger() as data:
            stored = find(data, ref)
            if stored and stored["estado"] == "sin_revisar":
                stored.clear()
                stored.update(proposal)
            proposal = dict(stored or proposal)
    return {**_row(proposal), "siguiente": _ANSWERS[proposal["estado"]]}


def _list(_args: dict) -> dict:
    with ledger() as data:
        unreviewed = [p["id"] for p in data["propuestas"] if p["estado"] == "sin_revisar"][:5]
    for ref in unreviewed:
        _settle(ref)
    cards = tablero.ready()
    with ledger() as data:
        rows = data["propuestas"]
        refused = [p for p in rows if p["estado"] in ("descartada", "caducada")]
        return {"aprobadas": [_row(p) for p in rows if p["estado"] == "aprobada"],
                "listas": "el tablero no se ha podido leer" if cards is None else cards,
                "esperan_a_brais": [_row(p) for p in rows if p["estado"] in ("espera", "preguntada")],
                "descartadas": [{k: p[k] for k in ("titulo", "motivo")} for p in refused[-40:]],
                "normas": rules()}


def _done(args: dict) -> dict:
    result = _text(args, "resultado", required=True)
    with ledger() as data:
        proposal = find(data, str(args.get("id") or ""))
        if proposal is None:
            raise RegistroError("no such proposal; action='lista' shows them")
        if proposal["estado"] != "aprobada":
            raise RegistroError(f"{proposal['id']} is {proposal['estado']}, not aprobada")
        move(proposal, "hecha", "explorador", result)
        return _row(proposal)


def _clip(args: dict, name: str) -> str:
    """A note for ourselves is cut at a word, never refused: five refusals in a row stopped a run (2026-12-30)."""
    value = " ".join(str(args.get(name) or "").split())
    if len(value) > LIMITS[name]:
        value = value[:LIMITS[name] - 1].rsplit(" ", 1)[0] + "…"
    return _text({name: value}, name, required=True)


def add_trend(titulo: str, que: str, url: str, *, at: Optional[int] = None) -> bool:
    with _locked(trends_path(), "tendencias", {}) as data:
        if any((url and t["url"] == url) or _compact(t["titulo"]) == _compact(titulo) for t in data["tendencias"]):
            return False
        data["tendencias"] = [*data["tendencias"], {"titulo": titulo, "que": que, "url": url,
                                                    "fecha": at or int(time.time())}][-MAX_TRENDS:]
    return True


def _trend(args: dict) -> dict:
    added = add_trend(_clip(args, "titulo"), _clip(args, "que"),
                      _http_url({"fuente": args.get("url")}, "fuente", required=True))
    return {"guardada": added, "repetida": not added}


def recent_trends(limit: int = 5) -> list[dict]:
    """The newest trends for the scriptwriter; empty when there is no file or it cannot be read."""
    try:
        rows = json.loads(trends_path().read_text(encoding="utf-8-sig"))["tendencias"]
        fresh = [t for t in rows if t["fecha"] > time.time() - TREND_DAYS * DAY]
        return [{k: t[k] for k in ("titulo", "que", "url")} for t in fresh[-limit:][::-1]]
    except FileNotFoundError:
        return []
    except (OSError, ValueError, KeyError, TypeError):
        logger.warning("explorador: the trends could not be read", exc_info=True)
        return []


ACTIONS: dict[str, Callable[[dict], dict]] = {"lista": _list, "tendencia": _trend, "enviar": _send,
                                           "texto": _checked_text, "hecha": _done}


def handle(args: dict[str, Any], **_kwargs: Any) -> str:
    args = args or {}
    try:
        if not active():
            raise RegistroError("not switched on")
        if args.get("action") not in ACTIONS:
            raise RegistroError(f"action must be one of {', '.join(ACTIONS)}")
        result = ACTIONS[args["action"]](args)
    except RegistroError as exc:
        return json.dumps({"success": False, "error": str(exc)}, ensure_ascii=False)
    except (OSError, ValueError) as exc:
        logger.warning("explorador_propuesta failed", exc_info=True)
        return json.dumps({"success": False, "error": f"record unreadable: {type(exc).__name__}"})
    return json.dumps({"success": True, **result}, ensure_ascii=False)
