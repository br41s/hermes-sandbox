"""The kanban card of a proposal. It shows the decision; the record is ``propuestas.json``.

A board that cannot be written never stops a decision: it is logged and the record stands.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Iterable

logger = logging.getLogger(__name__)

BOARD = "explorador"
AUTHOR = "explorador"  # not a profile, so no dispatcher ever runs these cards
CAPTCHA = re.compile(r"captcha|turnstile|no soy un robot|not a robot", re.IGNORECASE)
_WORDS = {"aprobada": "Aprobada", "descartada": "Descartada", "espera": "La decide Brais",
          "caducada": "Sin respuesta a tiempo: descartada", "hecha": "Hecha", "sin_revisar": "Sin revisar"}


def show(proposal: dict[str, Any]) -> None:
    state = proposal["estado"]
    if state in ("sin_revisar", "preguntada"):
        return
    try:
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban_db_connect import connect_closing

        with connect_closing(board=BOARD) as conn:
            card = proposal.get("tarjeta") or ""
            if not card or kb.get_task(conn, card) is None:
                body = "\n\n".join(filter(None, (proposal["que"], proposal["porque"],
                                                 f"Coste: {proposal['coste']}", proposal["url"])))
                card = kb.create_task(conn, title=f"{proposal['id']} · {proposal['titulo']}", body=body,
                                      assignee=AUTHOR, created_by=AUTHOR, board=BOARD)
                proposal["tarjeta"] = card
            who = {"revisor": " (revisor)", "brais": " (Brais)"}.get(proposal["por"], "")
            kb.add_comment(conn, card, AUTHOR, f"{proposal['id']}: {_WORDS[state]}{who}. {proposal['motivo']}".strip())
            task = kb.get_task(conn, card)
            status = task.status if task else ""
            if state == "espera" and status != "review":
                kb.request_review(conn, card, summary=proposal["motivo"], force=True)
            elif state == "aprobada" and status == "review":
                kb.reopen_review_task(conn, card)
            elif state == "aprobada" and status == "blocked":
                kb.unblock_task(conn, card)
            elif state in ("descartada", "caducada"):
                kb.archive_task(conn, card)
            elif state == "hecha":
                kb.complete_task(conn, card, summary=proposal["motivo"], force=True)
    except Exception:
        logger.warning("explorador: the card of %s could not be updated", proposal.get("id"), exc_info=True)


def archive_old_captchas(before: int) -> list[str]:
    """Archive the cards blocked by a captcha since before ``before``: nobody but a person can solve one."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    if not kb.board_exists(BOARD):
        return []
    gone = []
    with connect_closing(board=BOARD) as conn:
        for task in kb.list_tasks(conn, status="blocked"):
            row = conn.execute("SELECT payload, created_at FROM task_events WHERE task_id = ? AND kind = 'blocked' "
                               "ORDER BY id DESC LIMIT 1", (task.id,)).fetchone()
            if row and row["created_at"] < before and CAPTCHA.search(row["payload"] or ""):
                kb.add_comment(conn, task.id, AUTHOR, "Archivada: 14 días esperando un captcha.")
                if kb.archive_task(conn, task.id):
                    gone.append(task.title)
    return gone


def archive(board: str, cards: Iterable[str]) -> dict[str, str]:
    """Archive ``cards`` and return the status each one had, for ``restore``."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    before = {}
    with connect_closing(board=board) as conn:
        for card in cards:
            task = kb.get_task(conn, card)
            if task and task.status != "archived" and kb.archive_task(conn, card):
                before[card] = task.status
    return before


def restore(board: str, before: dict[str, str]) -> int:
    """Put archived cards back where they were. Hermes has no unarchive, so this writes the status."""
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing

    with connect_closing(board=board) as conn, kb.write_txn(conn):
        return sum(conn.execute("UPDATE tasks SET status = ? WHERE id = ? AND status = 'archived'",
                                (status, card)).rowcount for card, status in before.items())
