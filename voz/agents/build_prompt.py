#!/usr/bin/env python3
"""Construye el prompt que se publica en Dograh a partir de dos ficheros.

Junta la capa de voz (``voz/agents/<agente>/prompt.md``) con las reglas del negocio
(``scripts/whatsapp-lead-bot/negocio/<agente>.md``), la fuente única que comparte con el
asistente de chat, en la línea ``{{NEGOCIO}}``. ``prompt.md`` nunca se pega tal cual: en Dograh
va la salida de este script (``python3 voz/agents/build_prompt.py biglobster``).

Un prompt que lleva ``{{initial_context.reglas}}`` en lugar de ``{{NEGOCIO}}`` no incrusta nada:
las reglas llegan en cada llamada con el pre-call (las de la web del cliente, o este mismo fichero
de ``negocio/`` como respaldo), y el script lo devuelve tal cual. ``--con-reglas`` pone en esa
línea el fichero de ``negocio/``, lo que la llamada recibe cuando la web no tiene reglas: es el
prompt que usa el simulador.
"""
import argparse
import hashlib
import re
import sys
from pathlib import Path

_AGENTE = re.compile(r"^[a-z0-9-]+$")
_MARCADOR = "{{NEGOCIO}}"
_REGLAS_EN_LLAMADA = "{{initial_context.reglas}}"
_ENCABEZADO_PROMPT = "## Prompt"


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _rutas(agent: str, root: Path) -> tuple[Path, Path]:
    if not isinstance(agent, str) or not _AGENTE.match(agent):
        raise ValueError(f"nombre de agente no válido: {agent!r}")
    return (
        root / "voz" / "agents" / agent / "prompt.md",
        root / "scripts" / "whatsapp-lead-bot" / "negocio" / f"{agent}.md",
    )


def build(agent: str, root: Path | None = None, con_reglas: bool = False) -> str:
    root = repo_root() if root is None else Path(root)
    prompt_path, negocio_path = _rutas(agent, root)
    prompt = prompt_path.read_text(encoding="utf-8")

    marcador = _MARCADOR
    indices = [i for i, linea in enumerate(prompt.splitlines()) if linea.strip() == _MARCADOR]
    if not indices and _REGLAS_EN_LLAMADA in prompt:
        # The rules arrive with every call (pre-call `reglas`, from the customer's site):
        # nothing to bake in, and the same flow serves every customer.
        if not con_reglas:
            return prompt
        # What a call gets when the site has no rules: the pre-call sends this same file.
        marcador = _REGLAS_EN_LLAMADA
        indices = [i for i, linea in enumerate(prompt.splitlines()) if linea.strip() == marcador]
    negocio = negocio_path.read_text(encoding="utf-8")
    if len(indices) != 1:
        raise ValueError(
            f"{prompt_path} debe tener exactamente una línea {marcador}: tiene {len(indices)}"
        )
    if _MARCADOR in negocio:
        raise ValueError(f"{negocio_path} no puede contener {_MARCADOR}")
    if any(linea.startswith("## ") for linea in negocio.splitlines()):
        raise ValueError(f"{negocio_path} no puede tener encabezados «## »: usa «###» o «####»")

    lineas = prompt.splitlines(keepends=True)
    original = lineas[indices[0]]
    # Keep this line's own ending, so every other byte of prompt.md is unchanged.
    fin = original[len(original.rstrip("\r\n")) :]
    lineas[indices[0]] = negocio.strip() + fin
    return "".join(lineas)


def prompt_section(text: str) -> str:
    lineas = text.splitlines()
    for i, linea in enumerate(lineas):
        if linea.strip() == _ENCABEZADO_PROMPT:
            return "\n".join(lineas[i + 1 :]).strip()
    raise ValueError(f"falta la línea «{_ENCABEZADO_PROMPT}»")


def prompt_sha256(text: str) -> str:
    return hashlib.sha256(prompt_section(text).encode("utf-8")).hexdigest()


def source_of(agent: str, fragment: str, root: Path | None = None) -> str | None:
    if not fragment:
        return None
    root = repo_root() if root is None else Path(root)
    prompt_path, negocio_path = _rutas(agent, root)
    for ruta in (negocio_path, prompt_path):
        try:
            texto = ruta.read_text(encoding="utf-8")
        except OSError:
            continue
        if fragment in texto:
            return ruta.relative_to(root).as_posix()
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description="Construye el prompt del agente para Dograh.")
    parser.add_argument("agent", help="nombre del agente, p. ej. biglobster")
    grupo = parser.add_mutually_exclusive_group()
    grupo.add_argument("--full", action="store_true", help="imprime el fichero construido entero")
    grupo.add_argument("--sha", action="store_true", help="imprime el sha256 de la sección «## Prompt»")
    parser.add_argument(
        "--con-reglas",
        action="store_true",
        help="pone negocio/<agente>.md en la línea de las reglas en llamada (lo que usa el simulador)",
    )
    args = parser.parse_args(argv)
    try:
        texto = build(args.agent, con_reglas=args.con_reglas)
        if args.sha:
            print(prompt_sha256(texto))
        elif args.full:
            print(texto, end="")
        else:
            print(prompt_section(texto))
    except (ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
