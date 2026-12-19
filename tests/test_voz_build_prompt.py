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


def test_reglas_en_llamada_no_incrusta_y_con_reglas_es_el_mismo_texto(tmp_path):
    en_llamada = PROMPT.replace("{{NEGOCIO}}", "{{initial_context.reglas}}")
    raiz = _arbol(tmp_path, prompt=en_llamada)
    assert build_prompt.build("demo", raiz) == en_llamada
    # The simulator's prompt: what the call reads when the site has no rules, i.e. the very
    # text the {{NEGOCIO}} build bakes in.
    otra = _arbol(tmp_path / "otra")
    assert build_prompt.build("demo", raiz, con_reglas=True) == build_prompt.build("demo", otra)


def test_con_reglas_no_cambia_un_prompt_con_negocio(tmp_path):
    raiz = _arbol(tmp_path)
    assert build_prompt.build("demo", raiz, con_reglas=True) == build_prompt.build("demo", raiz)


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
    # Since v25 BigLobster's rules arrive with the pre-call: the published section keeps the
    # placeholder line and bakes nothing in.
    seccion = build_prompt.prompt_section(build_prompt.build("biglobster"))
    assert seccion.startswith("Eres Ali")
    assert "{{initial_context.reglas}}" in seccion
    assert "#### Precios" not in seccion
    assert "{{NEGOCIO}}" not in seccion
    # What the call reads (and the simulator runs on): the rules file in that line.
    llamada = build_prompt.prompt_section(build_prompt.build("biglobster", con_reglas=True))
    assert "#### Precios" in llamada
    assert "{{initial_context.reglas}}" not in llamada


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
