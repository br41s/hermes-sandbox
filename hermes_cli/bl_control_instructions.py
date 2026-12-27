"""What an agent is told, for ``/control/instrucciones`` (fork-owned, read-only).

Two texts make a cron agent: its own prompt, in its job, and the profile's ``SOUL.md``, which every
agent of that profile shares (``cron/scheduler.py`` loads it always). A profile may be a customer's,
whose agent can write in it, so ``SOUL.md`` is read as data: never through a link, with a size limit,
escaped, and with anything that looks like a key hidden.
"""

from __future__ import annotations

import stat
from pathlib import Path
from typing import Any, Optional

from agent.redact import redact_sensitive_text
from hermes_cli.bl_control import Agent
from hermes_cli.bl_status import _e

_MAX_BYTES = 400_000


def _text(value: Any) -> str:
    return f'<pre class="long">{_e(redact_sensitive_text(str(value), force=True))}</pre>'


def _soul(store: Path) -> Optional[str]:
    """None when there is none; OSError or ValueError when it cannot be shown."""
    path = store / "SOUL.md"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_size > _MAX_BYTES:
        raise ValueError(f"{path} is not a plain file of a sensible size")
    return path.read_text(encoding="utf-8-sig").strip()


def _soul_section(store: Path) -> str:
    try:
        soul = _soul(store)
    except (OSError, ValueError):
        return '<p class="box bad">No he podido leer su SOUL.md.</p>'
    return _text(soul) if soul else '<p class="box muted">Este perfil no tiene SOUL.md.</p>'


def _extras(job: dict) -> str:
    skills = job.get("skills")
    names = ", ".join(str(s) for s in skills) if isinstance(skills, list) else ""
    program = job.get("script") or job.get("monitor_script")
    found = ((f"Antes de empezar corre el programa <code>{_e(program)}</code> y recibe lo que dice.", program),
             (f"Usa estas habilidades: {_e(names)}.", names),
             (f"Trabaja en <code>{_e(job.get('workdir'))}</code> y lee también las normas de ese repositorio.", job.get("workdir")))
    items = "".join(f"<li>{words}</li>" for words, there in found if there)
    return f"<ul>{items}</ul>" if items else ""


def body(agent: Agent, store: Path, sharing: int) -> str:
    """``sharing`` is how many agents work under the same ``SOUL.md``."""
    job = agent.job
    if job.get("no_agent"):
        return ('<p class="box muted">Este no usa inteligencia artificial: es un programa, así que no tiene prompt ni usa el '
                f"SOUL.md. Ejecuta <code>{_e(job.get('script') or job.get('monitor_script') or 'sin nombre')}</code>.</p>")
    prompt = str(job.get("prompt") or "").strip()
    shared = f"lo comparten los {sharing} agentes de su perfil, <b>{_e(agent.profile)}</b>" if sharing > 1 else (
        f"solo lo usa este agente, en el perfil <b>{_e(agent.profile)}</b>")
    return ('<p class="muted">Recibe dos textos: su prompt, que es solo suyo, y el SOUL.md. Aquí solo se leen.</p>'
            "<h2>Su prompt</h2>" + (_text(prompt) if prompt else '<p class="box muted">No tiene prompt propio.</p>') + _extras(job)
            + f'<h2>SOUL.md</h2><p class="muted">Dice quién es y cómo se comporta; {shared}.</p>' + _soul_section(store))
