#!/usr/bin/env python3
"""Construye el prompt que se publica en Dograh.

El guion de Ali es común (``voz/agents/base.md``) y cada empresa pone su capa
(``voz/agents/<agente>/prompt.md``): la línea ``{{BASE}}`` trae el guion y los bloques de la capa
sustituyen a los del mismo nombre. Esos ficheros están en el repositorio privado
(``br41s/hermes-privado``); ver ``raiz_guiones``. Una capa con texto suelto, un bloque que el guion no tiene o uno
repetido es un error: nada escrito en la capa se pierde en silencio.

Junta después la capa de voz con las reglas del negocio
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
import os
import re
import sys
from pathlib import Path

_AGENTE = re.compile(r"^[a-z0-9-]+$")
_MARCADOR = "{{NEGOCIO}}"
_REGLAS_EN_LLAMADA = "{{initial_context.reglas}}"
_ENCABEZADO_PROMPT = "## Prompt"
_BASE = "{{BASE}}"
_EMPRESA = "__EMPRESA__"
_LINEA_EMPRESA = re.compile(r"^<!-- empresa: (.+?) -->\n", re.MULTILINE)
_BLOQUE = re.compile(r"^<!-- bloque: ([a-z_]+) -->\n(.*?)^<!-- fin -->(?:\n|\Z)", re.MULTILINE | re.DOTALL)


def repo_root() -> Path:
    return Path(__file__).resolve().parents[2]


def raiz_guiones(root: Path) -> Path:
    """Dónde están el guion y las capas: en la copia del repositorio privado o, si no hay, en ``root``.

    La copia es ``HERMES_PRIVATE_DIR``, ``$HERMES_HOME/privado`` (la que Hermes descarga al arrancar)
    o, en un ordenador de trabajo, la carpeta ``hermes-privado`` junto a este repositorio.
    """
    if Path(root) != repo_root():
        return Path(root)
    casa = os.environ.get("HERMES_HOME", "").strip()
    fijada = os.environ.get("HERMES_PRIVATE_DIR", "").strip()
    copias = [Path(fijada)] if fijada else [*([Path(casa) / "privado"] if casa else []), repo_root().parent / "hermes-privado"]
    return next((copia for copia in copias if (copia / "voz" / "agents").is_dir()), Path(root))


def _rutas(agent: str, root: Path) -> tuple[Path, Path]:
    if not isinstance(agent, str) or not _AGENTE.match(agent):
        raise ValueError(f"nombre de agente no válido: {agent!r}")
    reglas = [base / "scripts" / "whatsapp-lead-bot" / "negocio" / f"{agent}.md" for base in (raiz_guiones(root), Path(root))]
    return (
        raiz_guiones(root) / "voz" / "agents" / agent / "prompt.md",
        next((ruta for ruta in reglas if ruta.is_file()), reglas[-1]),
    )


def _bloques(texto: str, ruta: Path) -> dict[str, str]:
    bloques: dict[str, str] = {}
    for nombre, cuerpo in _BLOQUE.findall(texto):
        if nombre in bloques:
            raise ValueError(f"{ruta}: bloque repetido: {nombre}")
        if "<!-- bloque:" in cuerpo:
            raise ValueError(f"{ruta}: al bloque {nombre} le falta su <!-- fin -->")
        bloques[nombre] = cuerpo
    return bloques


def _empresa(capa: str) -> str:
    match = _LINEA_EMPRESA.search(capa)
    return match.group(1) if match else _EMPRESA


def _con_base(prompt: str, prompt_path: Path, root: Path) -> str:
    """El prompt con el guion común en su línea ``{{BASE}}``; tal cual si no la tiene."""
    cabecera, marca, capa = prompt.partition(f"\n{_BASE}\n")
    if not marca:
        return prompt
    base_path = raiz_guiones(root) / "voz" / "agents" / "base.md"
    guion = prompt_section(base_path.read_text(encoding="utf-8")) + "\n"
    propios = _bloques(capa, prompt_path)
    desconocidos = sorted(set(propios) - set(_bloques(guion, base_path)))
    if desconocidos:
        raise ValueError(f"{prompt_path}: bloques que {base_path.name} no tiene: {', '.join(desconocidos)}")
    suelto = _LINEA_EMPRESA.sub("", _BLOQUE.sub("", capa), count=1).strip()
    if suelto:
        raise ValueError(f"{prompt_path}: texto fuera de un bloque: {suelto.splitlines()[0]!r}")
    texto = _BLOQUE.sub(lambda m: propios.get(m.group(1), m.group(2)), guion)
    if "<!--" in texto:
        raise ValueError(f"{base_path}: queda una marca de bloque sin cerrar")
    # An empty block leaves its blank lines behind.
    texto = re.sub(r"\n{3,}", "\n\n", texto).replace(_EMPRESA, _empresa(capa))
    return f"{cabecera}\n{texto}"


def build(agent: str, root: Path | None = None, con_reglas: bool = False) -> str:
    root = repo_root() if root is None else Path(root)
    prompt_path, negocio_path = _rutas(agent, root)
    prompt = _con_base(prompt_path.read_text(encoding="utf-8"), prompt_path, root)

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
            base = raiz_guiones(root) if ruta.is_relative_to(raiz_guiones(root)) else root
            return ruta.relative_to(base).as_posix()
        if ruta == prompt_path and f"\n{_BASE}\n" in texto:
            base_path = raiz_guiones(root) / "voz" / "agents" / "base.md"
            guion = base_path.read_text(encoding="utf-8").replace(_EMPRESA, _empresa(texto))
            if fragment in guion:
                return base_path.relative_to(raiz_guiones(root)).as_posix()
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
