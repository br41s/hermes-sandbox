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


def test_las_reglas_salen_de_donde_el_guion_y_si_no_del_repositorio(tmp_path, monkeypatch):
    raiz, copia = _arbol(tmp_path), _arbol(tmp_path / "copia", negocio="### De la copia\n")
    monkeypatch.setattr(build_prompt, "raiz_guiones", lambda root: copia)
    assert "### De la copia" in build_prompt.build("demo", raiz)
    assert build_prompt.source_of("demo", "### De la copia", raiz) == "scripts/whatsapp-lead-bot/negocio/demo.md"
    (copia / "scripts" / "whatsapp-lead-bot" / "negocio" / "demo.md").unlink()
    assert "Precios y pedidos." in build_prompt.build("demo", raiz)
    assert build_prompt.source_of("demo", "Precios y pedidos.", raiz) == "scripts/whatsapp-lead-bot/negocio/demo.md"
    assert build_prompt.source_of("demo", "Eres Ali.", raiz) == "voz/agents/demo/prompt.md"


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


def test_sha_de_la_seccion(tmp_path):
    raiz = _arbol(tmp_path)
    texto = build_prompt.build("demo", raiz)
    esperado = hashlib.sha256(
        "Eres Ali.\n\n### Reglas del negocio\n\nPrecios y pedidos.\n\nDespués.".encode()
    ).hexdigest()
    assert build_prompt.prompt_sha256(texto) == esperado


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


BASE = """# Guion

## Prompt

Eres Ali, de __EMPRESA__.

<!-- bloque: saluda -->
Hola.
<!-- fin -->

<!-- bloque: extra -->
<!-- fin -->

{{initial_context.reglas}}
"""


def _capa(tmp_path, capa):
    raiz = _arbol(tmp_path, prompt="# Título\n\n## Prompt\n\n{{BASE}}\n\n" + capa)
    (raiz / "voz" / "agents" / "base.md").write_text(BASE, encoding="utf-8")
    return raiz


def test_la_capa_cambia_sus_bloques_y_el_resto_es_el_guion_comun(tmp_path):
    capa = "<!-- empresa: Demo S.L. -->\n\n<!-- bloque: saluda -->\nBuenas.\n<!-- fin -->\n"
    assert build_prompt.build("demo", _capa(tmp_path / "a", capa)) == (
        "# Título\n\n## Prompt\n\nEres Ali, de Demo S.L..\n\nBuenas.\n\n{{initial_context.reglas}}\n"
    )
    # Without a layer: the common script, with the token the sign-up replaces.
    assert build_prompt.prompt_section(build_prompt.build("demo", _capa(tmp_path / "b", ""))) == (
        "Eres Ali, de __EMPRESA__.\n\nHola.\n\n{{initial_context.reglas}}"
    )


@pytest.mark.parametrize(
    ("capa", "error"),
    [
        ("<!-- bloque: saluds -->\nBuenas.\n<!-- fin -->\n", "saluds"),
        ("<!-- bloque: extra -->\na\n<!-- fin -->\n<!-- bloque: extra -->\nb\n<!-- fin -->\n", "repetido"),
        ("<!-- bloque: saluda -->\na\n<!-- bloque: extra -->\nb\n<!-- fin -->\n", "fin"),
        ("<!-- bloque: saluda -->\nBuenas.\n", "fuera de un bloque"),
        ("Una regla suelta.\n", "fuera de un bloque"),
    ],
)
def test_una_capa_mal_escrita_es_error(tmp_path, capa, error):
    with pytest.raises(ValueError, match=error):
        build_prompt.build("demo", _capa(tmp_path, capa))
