"""The owner's side: the daily question in Telegram, and his «sí D7» / «no D7».

``daily`` is a no-agent cron script (``scripts/explorador_decisiones.py``): what it prints is sent, and
nothing printed is nothing sent. ``on_message`` is the ``post_gateway_admission`` hook: the message has
already passed the gateway's allowlist, and the sender must be in ``TELEGRAM_ALLOWED_USERS`` too, since
a group's allowlist admits everyone in it. It answers by itself, with no model turn.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any, Callable, Optional

from plugins.explorador import tablero
from plugins.explorador.propuestas import (
    ANSWER_DAYS, DAY, MAX_ASKS, NEVER_PAY, REMIND_DAYS, active, costs_money, delicate_reasons, find, ledger, move)
from plugins.explorador.registry import TZ
from tools.registry import tool_error

logger = logging.getLogger(__name__)

JOB_NAME = "Explorador — BigLobster"
CAPTCHA_DAYS = 14
OPEN = ("sin_revisar", "espera", "preguntada")  # what his answer settles, asked or not (D7, 2026-12-30)
CARD_CHARS = 2500  # a whole draft: the Rankia one was 2,100

_REFS = r"D\s?\d{1,5}(?:(?:\s*,\s*|\s+y\s+|\s+)D\s?\d{1,5})*"
_ANSWER = re.compile(rf"(s[ií]|ok|vale|no)[\s,:]+({_REFS})", re.IGNORECASE)
_JOIN = re.compile(r"[\s,.;]*(?:y\s+(?=(?:s[ií]|ok|vale|no)\b))?", re.IGNORECASE)
# «d3, no se dan mis datos» too: it went to the model, which said «apuntado» and changed nothing (2026-12-29).
_LOOKS_LIKE_ONE = re.compile(r"\s*(?:(?:s[ií]|ok|vale|no)[\s,:]+)?D\s?\d{1,5}\b(?!\s*\?)", re.IGNORECASE)
HOW = "Contesta «sí {0}» o «no {0}», con el número de cada una. Para un «no» puedes añadir el motivo."


def parse(text: str) -> Optional[list[tuple[str, bool, str]]]:
    """``[(id, yes, reason)]``; None when it is not an answer, ``[]`` when it is one we cannot be sure of.

    A «sí» with anything else after it is not taken as a yes: «sí D7 pero sin pagar» is a condition."""
    text = " ".join((text or "").split())
    if not _LOOKS_LIKE_ONE.match(text):
        return None
    found, position = [], 0
    while match := _ANSWER.match(text, position):
        yes = match.group(1).lower() != "no"
        found += [[f"D{int(n)}", yes, ""] for n in re.findall(r"\d+", match.group(2))]
        joined = _JOIN.match(text, match.end())
        position = joined.end() if joined else match.end()
    rest = text[position:].strip(" :-")
    refs = [ref for ref, _, _ in found]
    if len(set(refs)) != len(refs):
        return []
    if rest:
        if len(found) != 1 or found[0][1] or re.search(r"\bD\s?\d", rest, re.IGNORECASE):
            return []
        found[0][2] = rest
    return [tuple(row) for row in found]


def decide(answers: list[tuple[str, bool, str]]) -> str:
    """Apply the owner's answers and say what happened."""
    lines, unseen, approved, changed = [], [], False, False
    with ledger() as data:
        for ref, yes, reason in answers:
            proposal = find(data, ref)
            if proposal is None:
                lines.append(f"{ref}: no existe.")
            elif yes and proposal.get("texto") and not proposal.get("preguntada_el") and proposal["estado"] in OPEN:
                # He never saw the words: on 2026-12-29 he approved a reply that was not true.
                proposal.update(estado="preguntada", preguntada_el=int(time.time()))
                unseen.append(f"{ref}: antes de apuntar tu sí, lee lo que se publicaría.\n{_question(proposal)}")
            elif proposal["estado"] not in (OPEN if yes else (*OPEN, "aprobada")):
                lines.append(f"{ref}: ya estaba {proposal['estado'].replace('_', ' ')}; no cambio nada.")
            else:
                move(proposal, "aprobada" if yes else "descartada", "brais", reason)
                approved, changed = approved or yes, True
                lines.append(f"{ref}: {'aprobada' if yes else 'descartada'} · {proposal['titulo']}")
        waiting = any(p["estado"] == "preguntada" for p in data["propuestas"])
        today = datetime.now(TZ).date().isoformat()
        # The last answer may be a «no»: a «sí» given before it still has its run (D3 and D5, 2026-12-30).
        due = any(p["estado"] == "aprobada" and p["por"] == "brais" for p in data["propuestas"])
        run = changed and due and not waiting and data.get("ultima_extra") != today
        if run:
            data["ultima_extra"] = today
    if run and _run_now():
        lines.append("El Explorador se pone ahora con ello.")
    elif approved:
        lines.append("El Explorador lo hará en su próxima ejecución, a las 9:00 como tarde.")
    return "\n\n".join(filter(None, ["\n".join(lines), *unseen]))


def _run_now() -> bool:
    """One extra run a day at most, once nothing is left to answer. A paused job stays paused."""
    try:
        from cron.jobs import list_jobs, trigger_job

        job = next((j for j in list_jobs() if j.get("name") == JOB_NAME), None)
        return bool(job and trigger_job(job["id"]))
    except Exception:
        logger.warning("explorador: the extra run could not be queued", exc_info=True)
        return False


def on_message(platform: str = "", source: Optional[dict] = None, text: str = "", **_: Any) -> Optional[dict]:
    if platform != "telegram":
        return None
    answers = parse(text)
    if answers is None or not active():
        return None
    from plugins.shorts._env import env

    owners = {u.strip() for u in env("TELEGRAM_ALLOWED_USERS").split(",") if u.strip()}
    if str((source or {}).get("user_id") or "") not in owners:
        return None
    return {"action": "handled", "reply": decide(answers) if answers else f"No he apuntado nada. {HOW.format('D7')}"}


def own_board_middleware(tool_name: str = "", args: Optional[dict] = None,
                         next_call: Optional[Callable] = None, **_: Any) -> Any:
    """A card for the Explorador goes to its board even when the call forgets ``board``.

    Without it the card falls on the ``default`` board, where nothing here sees it. The prompt asks for
    it in every call and the model still left it out in 9 of 191 creations (2026-12)."""
    if next_call is None:
        return None
    if tool_name == "kanban_create" and isinstance(args, dict) and not args.get("board") \
            and str(args.get("assignee") or "").strip().lower() == tablero.AUTHOR and active():
        return next_call({**args, "board": tablero.BOARD})
    return next_call()


def review_step_middleware(tool_name: str = "", args: Optional[dict] = None,
                           next_call: Optional[Callable] = None, **_: Any) -> Any:
    """The board's own «ask for review» would put a card in front of nobody, so it is answered here.

    A middleware and not a ``pre_tool_call`` hook: this plugin loads on every profile, and upstream's
    tests hold that Hermes itself brings no such hook."""
    if (tool_name == "kanban_request_review" and isinstance(args, dict)
            and args.get("board") == tablero.BOARD and active()):
        return tool_error("On this board use explorador_propuesta (action='enviar', with `tarjeta` if the "
                          "card exists): it decides or asks the owner.")
    return next_call() if next_call is not None else None


# ---------------------------------------------------------------------------
# The daily message
# ---------------------------------------------------------------------------

def _refresh(proposal: dict) -> None:
    """Read a waiting one with today's rules: its stored reason may be a false alarm fixed since."""
    if proposal["por"] != "norma":
        return
    if costs_money(proposal):
        move(proposal, "descartada", "norma", NEVER_PAY)
    elif reasons := delicate_reasons(proposal):
        proposal["delicado"] = reasons
    else:
        move(proposal, "sin_revisar", "norma", "ya no es delicada: la mira el revisor")


def _question(proposal: dict) -> str:
    lines = [f"{proposal['id']} · {proposal['titulo']}", proposal["que"]]
    if proposal.get("texto"):
        lines.append(f"El texto exacto:\n«{proposal['texto']}»")
        lines += [f"Fuente: {url}" for url in proposal.get("fuentes") or []]
    card = "" if proposal.get("texto") else proposal.get("tarjeta") or ""
    # «Publicar lo que está escrito en la tarjeta» can only be answered with the text in sight.
    if card and re.search(r"\btarjeta\b", proposal["que"], re.IGNORECASE) and (text := tablero.text_of(card)):
        more = f"… (sigue en la tarjeta {card})" if len(text) > CARD_CHARS else ""
        lines.append(f"La tarjeta dice:\n«{text[:CARD_CHARS]}{more}»")
    if proposal["porque"]:
        lines.append(f"Para qué: {proposal['porque']}")
    lines.append(f"Coste: {proposal['coste']}. Te lo pregunto porque {'; '.join(proposal.get('delicado') or ['hay dudas'])}.")
    return "\n".join(lines + ([proposal["url"]] if proposal["url"] else []))


def daily(now: Optional[float] = None) -> str:
    """Expire, ask and remind; the text to send, or "" for nothing."""
    if not active():
        return ""
    now = now or time.time()
    parts = []
    with ledger() as data:
        rows = data["propuestas"]
        asked = [p for p in rows if p["estado"] == "preguntada"]
        expired = [p for p in asked if now - p["preguntada_el"] >= ANSWER_DAYS * DAY]
        for proposal in expired:
            move(proposal, "caducada", "norma", f"{ANSWER_DAYS} días sin respuesta")
        today = datetime.fromtimestamp(now, TZ).date()
        room = MAX_ASKS - sum(datetime.fromtimestamp(p["preguntada_el"], TZ).date() == today
                              for p in rows if p.get("preguntada_el"))
        for proposal in [p for p in rows if p["estado"] == "espera"]:
            _refresh(proposal)
        new = [p for p in rows if p["estado"] == "espera"][:max(0, room)]
        for proposal in new:
            proposal.update(estado="preguntada", preguntada_el=int(now))
        remind = [p for p in asked if p not in expired and not p.get("recordada")
                  and now - p["preguntada_el"] >= REMIND_DAYS * DAY]
        for proposal in remind:
            proposal["recordada"] = int(now)
    if new:
        parts.append(f"Necesito tu decisión en {len(new)}:" if len(new) > 1 else "Necesito una decisión tuya:")
        parts += [_question(p) for p in new]
        parts.append(f"{HOW.format(new[0]['id'])} Sin respuesta en {ANSWER_DAYS} días, se descartan.")
    if remind:
        parts.append("Siguen sin respuesta y se descartan en 2 días: "
                     + "; ".join(f"{p['id']} · {p['titulo']}" for p in remind))
    if expired:
        parts.append("Descartadas por falta de respuesta: " + "; ".join(f"{p['id']} · {p['titulo']}" for p in expired))
    try:
        gone = tablero.archive_old_captchas(int(now - CAPTCHA_DAYS * DAY))
        if gone:
            logger.info("explorador: archived %d cards waiting for a captcha", len(gone))
    except Exception:
        logger.warning("explorador: old captcha cards could not be archived", exc_info=True)
    return "\n\n".join(parts)
