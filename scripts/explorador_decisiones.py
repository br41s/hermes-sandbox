#!/usr/bin/env python3
"""The Explorador's decisions: the daily question to the owner, and the one-off clean-up of the board.

    scripts/explorador_decisiones.py diario
    scripts/explorador_decisiones.py limpiar <plan.json> [--apply]
    scripts/explorador_decisiones.py deshacer <copia.json>

``diario`` is a no-agent cron script (``setup_explorador_job.py`` registers it): its stdout is the
Telegram message, and no output is no message.

``limpiar`` empties what piled up in ``review`` before ``explorador_propuesta`` existed. The plan
stays out of this public repository; it is a JSON object with any of:

    {"tendencias": ["t_1", ...],                          stored for the scriptwriter, then archived
     "archivar": {"explorador": ["t_2", ...], "default": [...]},
     "proponer": [{"titulo", "que", "porque", "url", "coste", "tarjeta", and the four flags}]}

It is a dry run without ``--apply``, which first writes down each card's status next to the record;
``deshacer`` puts them back from that copy. Run as ``hermes``, never root.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("HERMES_HOME", os.path.join(os.path.expanduser("~"), ".hermes"))


def _trend_of(card) -> tuple[str, str, str]:
    from plugins.explorador.propuestas import LIMITS

    url = re.search(r"https?://[^\s)>\]\"']+", card.body or "")
    return (card.title[:LIMITS["titulo"]], " ".join((card.body or card.title).split())[:LIMITS["que"]],
            url.group().rstrip(".,;") if url else "")


def clean(plan: dict, apply: bool) -> int:
    from hermes_cli import kanban_db as kb
    from hermes_cli.kanban_db_connect import connect_closing
    from plugins.explorador import propuestas, tablero

    if not propuestas.active():
        print("Not switched on: run setup_explorador_job.py first", file=sys.stderr)
        return 1
    trends = plan.get("tendencias", [])
    groups = {tablero.BOARD: [], **plan.get("archivar", {})}
    groups[tablero.BOARD] = [*trends, *groups[tablero.BOARD]]
    before: dict[str, dict[str, str]] = {}
    for board, ids in groups.items():
        if ids and not kb.board_exists(board):
            print(f"No board {board!r}", file=sys.stderr)
            return 1
        with connect_closing(board=board) as conn:
            cards = {i: kb.get_task(conn, i) for i in ids}
        before[board] = {ref: card.status for ref, card in cards.items() if card and card.status != "archived"}
        for ref, card in cards.items():
            print(f"{'archive' if card else 'MISSING'} {board} {ref} {card.status if card else ''} "
                  f"{card.title[:80] if card else ''}")
        if board == tablero.BOARD:
            found = [card for i in trends if (card := cards[i])]
    print(f"{len(found)} trends, {len(plan.get('proponer', []))} proposals")
    if not apply:
        print("(dry run: nothing written)")
        return 0
    for card in found:
        propuestas.add_trend(*_trend_of(card), at=card.created_at)
    if any(before.values()):
        copy = propuestas.ledger_path().with_name(f"limpieza-{int(time.time())}.json")
        with copy.open("x", encoding="utf-8") as out:  # never over an earlier copy
            json.dump(before, out, indent=1)
        done = sum(len(tablero.archive(board, list(cards))) for board, cards in before.items() if cards)
        print(f"{done} archived; undo with: deshacer {copy}")
    else:
        print("Nothing left to archive")
    for row in plan.get("proponer", []):
        print(propuestas.handle({**row, "action": "enviar"}))
    return 0


def undo(before: dict) -> int:
    from plugins.explorador import tablero

    for board, cards in before.items():
        print(f"{board}: {tablero.restore(board, cards)} of {len(cards)} put back")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="what", required=True)
    sub.add_parser("diario")
    cleaning = sub.add_parser("limpiar")
    cleaning.add_argument("plan", type=Path)
    cleaning.add_argument("--apply", action="store_true")
    sub.add_parser("deshacer").add_argument("copia", type=Path)
    args = parser.parse_args(argv)
    if args.what == "diario":
        from plugins.explorador.decisiones import daily

        if text := daily():
            print(text)
        return 0
    if args.what == "limpiar":
        return clean(json.loads(args.plan.read_text(encoding="utf-8-sig")), args.apply)
    return undo(json.loads(args.copia.read_text(encoding="utf-8-sig")))


if __name__ == "__main__":
    sys.exit(main())
