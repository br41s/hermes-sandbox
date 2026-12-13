"""Tests for voz/agents/build_prompt.py, which assembles the prompt published in Dograh.

The error cases use fake trees under tmp_path; the happy path reads the real repo.
"""

import hashlib
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "voz" / "agents"))

import build_prompt

PROMPT = "# Título\n\n## Prompt\n\nEres Ali.\n\n{{NEGOCIO}}\n\nDespués.\n"
NEGOCIO = "### Reglas del negocio\n\nPrecios y pedidos.\n"


def _arbol(tmp_path, prompt=PROMPT, negocio=NEGOCIO):
    raiz = tmp_path / "repo"
    agente = raiz / "voz" / "agents" / "demo"
    agente.mkdir(parents=True)
    (agente / "prompt.md").write_text(prompt, encoding="utf-8")
    carpeta = raiz / "scripts" / "whatsapp-lead-bot" / "negocio"
    carpeta.mkdir(parents=True)
    (carpeta / "demo.md").write_text(negocio, encoding="utf-8")
    return raiz


def test_marcador_sustituido_y_resto_igual(tmp_path):
    raiz = _arbol(tmp_path)
    assert build_prompt.build("demo", raiz) == (
        "# Título\n\n## Prompt\n\nEres Ali.\n\n### Reglas del negocio\n\nPrecios y pedidos.\n\nDespués.\n"
    )


def test_sin_marcador_es_error(tmp_path):
    raiz = _arbol(tmp_path, prompt="# Título\n\n## Prompt\n\nEres Ali.\n")
    with pytest.raises(ValueError, match="0"):
        build_prompt.build("demo", raiz)


def test_dos_marcadores_es_error(tmp_path):
    raiz = _arbol(tmp_path, prompt="## Prompt\n\n{{NEGOCIO}}\n\n{{NEGOCIO}}\n")
    with pytest.raises(ValueError, match="2"):
        build_prompt.build("demo", raiz)


def test_negocio_con_encabezado_de_dos_almohadillas_es_error(tmp_path):
    raiz = _arbol(tmp_path, negocio="### Reglas\n\n## Precios\n")
    with pytest.raises(ValueError, match="## "):
        build_prompt.build("demo", raiz)


def test_nombre_de_agente_invalido_es_error(tmp_path):
    with pytest.raises(ValueError):
        build_prompt.build("../x", tmp_path)


def test_el_repo_real_construye_el_prompt_de_biglobster():
    texto = build_prompt.build("biglobster")
    assert "#### Precios" in texto
    # prompt.md's header mentions the placeholder in prose ("...en el lugar de
    # `{{NEGOCIO}}`"): the contract is that the marker LINE is gone and the
    # published section carries no placeholder at all.
    assert not any(linea.strip() == "{{NEGOCIO}}" for linea in texto.splitlines())
    assert "{{NEGOCIO}}" not in build_prompt.prompt_section(texto)
    assert build_prompt.prompt_section(texto).startswith("Eres Ali")


def test_sha_de_la_seccion(tmp_path):
    raiz = _arbol(tmp_path)
    texto = build_prompt.build("demo", raiz)
    esperado = hashlib.sha256(
        "Eres Ali.\n\n### Reglas del negocio\n\nPrecios y pedidos.\n\nDespués.".encode()
    ).hexdigest()
    assert build_prompt.prompt_sha256(texto) == esperado


def test_source_of_dice_de_que_fichero_sale_el_texto():
    assert (
        build_prompt.source_of("biglobster", "Fundador: Francisco Nieto.")
        == "scripts/whatsapp-lead-bot/negocio/biglobster.md"
    )
    assert (
        build_prompt.source_of("biglobster", "### Cómo hablas")
        == "voz/agents/biglobster/prompt.md"
    )
    assert build_prompt.source_of("biglobster", "texto que no está en ningún fichero") is None
    assert build_prompt.source_of("biglobster", "") is None


def test_cli_imprime_la_seccion_y_sale_cero():
    raiz = Path(__file__).resolve().parents[1]
    salida = subprocess.run(
        [sys.executable, str(raiz / "voz" / "agents" / "build_prompt.py"), "biglobster"],
        cwd=raiz,
        capture_output=True,
        text=True,
        check=False,
    )
    assert salida.returncode == 0, salida.stderr
    assert salida.stdout.startswith("Eres Ali")


def test_cli_sale_dos_con_nombre_invalido():
    raiz = Path(__file__).resolve().parents[1]
    salida = subprocess.run(
        [sys.executable, str(raiz / "voz" / "agents" / "build_prompt.py"), "../x"],
        cwd=raiz,
        capture_output=True,
        text=True,
        check=False,
    )
    assert salida.returncode == 2
    assert "ERROR" in salida.stderr
