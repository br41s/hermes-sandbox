"""The Explorador's registry tool: fixed files, bounded fields, no duplicates."""

from __future__ import annotations

import json

import pytest

from plugins.explorador import registry as reg


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setattr("hermes_constants.get_hermes_home", lambda: tmp_path, raising=False)
    return tmp_path


def call(**args):
    return json.loads(reg.handle_registro(args))


def test_dir_add_then_check_and_refuse_duplicate(home):
    out = call(action="dir_add", sitio="Kribaia", url="https://kribaia.com/", estado="pendiente")
    assert out == {"success": True, "added": "Kribaia", "estado": "pendiente"}
    assert call(action="dir_check", texto="kribaia.com")["exists"] is True
    assert call(action="dir_check", texto="Product Hunt")["exists"] is False
    dup = call(action="dir_add", sitio="kribaia", url="https://www.kribaia.com/alta", estado="registrado")
    assert dup["success"] is False and "already listed" in dup["error"]
    data = json.loads((home / "workspace/directories/registro.json").read_text(encoding="utf-8-sig"))
    assert [s["sitio"] for s in data["sitios"]] == ["Kribaia"]
    assert set(data["sitios"][0]) == {"sitio", "url", "email", "estado", "notas", "fecha"}


def test_short_names_match_exactly_only(home):
    call(action="dir_add", sitio="AI Agency Search", url="https://aiagencysearch.com", estado="registrado")
    assert call(action="dir_check", texto="AI")["exists"] is False
    assert call(action="dir_add", sitio="AI", url="https://ai.example.org", estado="pendiente")["success"]


def test_dir_update_changes_state_of_one_exact_site(home):
    call(action="dir_add", sitio="IAlento", url="https://ialento.com/", estado="pendiente")
    out = call(action="dir_update", sitio="ialento", estado="registrado", notas="perfil activo")
    assert out == {"success": True, "updated": "IAlento", "estado": "registrado"}
    assert call(action="dir_list", estado="registrado")["total"] == 1
    assert call(action="dir_update", sitio="Nadie", estado="registrado")["success"] is False
    assert call(action="dir_update", sitio="IAlento")["success"] is False


@pytest.mark.parametrize("args", [
    {"action": "dir_add", "sitio": "X site", "url": "file:///opt/data/.env", "estado": "pendiente"},
    {"action": "dir_add", "sitio": "X site", "url": "https://x.example", "estado": "hecho"},
    {"action": "dir_add", "sitio": "X" * 121, "url": "https://x.example", "estado": "pendiente"},
    {"action": "caso_add", "titulo": "Caso", "fuente": "not a url"},
    {"action": "caso_add", "titulo": "Caso", "fuente": "https://user:pw@x.example/a"},
    {"action": "caso_add", "titulo": "Caso", "fuente": "javascript://x.example/%0aalert(1)"},
    {"action": "dir_add", "sitio": "X site", "url": "https://localhost/", "estado": "pendiente"},
    {"action": "caso_add", "titulo": "", "fuente": "https://x.example/a"},
    {"action": "borrar"},
])
def test_refuses_bad_input(home, args):
    assert call(**args)["success"] is False


def test_caso_add_numbers_after_the_highest_id_and_keeps_the_shape(home):
    path = home / "workspace/social/casos-exito.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"_note": "nota", "actualizado": "", "casos": [
        {"id": "CE-01", "titulo": "Gigabit: ops de 32 a 4,5 h", "ciudad": "", "resumen": "",
         "fuente": "https://gigabit.agency/es/proof/x", "estado": "nuevo", "video_id": ""},
        {"id": "CE-119", "titulo": "Aitomatik: 24 reels al mes", "ciudad": "", "resumen": "",
         "fuente": "https://aitomatik.com/es/caso", "estado": "usado", "video_id": "v1"},
    ]}), encoding="utf-8")
    out = call(action="caso_add", titulo="Oryzo: respuesta de 2,7 h a 4 min",
               fuente="https://oryzo.example/case", resumen="ROI 5:1")
    assert out == {"success": True, "added": "CE-120", "titulo": "Oryzo: respuesta de 2,7 h a 4 min"}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    assert data["_note"] == "nota" and data["actualizado"]
    assert data["casos"][-1] == {"id": "CE-120", "titulo": "Oryzo: respuesta de 2,7 h a 4 min",
                                 "ciudad": "", "resumen": "ROI 5:1", "fuente": "https://oryzo.example/case",
                                 "estado": "nuevo", "video_id": ""}
    assert call(action="caso_check", texto="gigabit")["exists"] is True
    again = call(action="caso_add", titulo="Otro título", fuente="https://aitomatik.com/es/caso")
    assert again["success"] is False and "CE-119" in again["error"]


def test_a_refusal_writes_nothing(home):
    call(action="dir_add", sitio="Kribaia", url="https://kribaia.com/", estado="pendiente")
    path = home / "workspace/directories/registro.json"
    before = path.read_bytes()
    call(action="dir_add", sitio="Kribaia", url="https://kribaia.com/", estado="registrado")
    assert path.read_bytes() == before


def test_a_broken_file_is_reported_not_overwritten(home):
    path = home / "workspace/directories/registro.json"
    path.parent.mkdir(parents=True)
    path.write_text("[]", encoding="utf-8")
    out = call(action="dir_add", sitio="Kribaia", url="https://kribaia.com/", estado="pendiente")
    assert out["success"] is False and path.read_text(encoding="utf-8-sig") == "[]"


def test_plugin_registers_only_its_tools_and_hooks():
    import plugins.explorador as plugin

    seen = []

    class Ctx:
        def register_tool(self, **kwargs):
            seen.append((kwargs["name"], kwargs["toolset"]))

        def register_hook(self, name, _callback):
            seen.append(name)

        def register_middleware(self, kind, _callback):
            seen.append(kind)

    plugin.register(Ctx())
    assert seen == [("explorador_registro", "explorador"), ("explorador_propuesta", "explorador"),
                    "post_gateway_admission", "post_tool_call", "transform_llm_output",
                        "tool_execution", "tool_execution", "tool_execution"]
    assert set(reg.REGISTRO_SCHEMA["parameters"]["properties"]).isdisjoint({"path", "file", "code"})


def test_loaded_for_real_and_only_a_job_that_names_it_gets_it(tmp_path, monkeypatch):
    """A bundled backend loads on a fresh profile; no platform turns the toolset on by itself."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))

    from hermes_cli import plugins as pmod
    from tools.registry import registry
    from tools.toolsets import _enabled_plugin_toolsets

    mgr = pmod.get_plugin_manager()
    mgr.discover_and_load()
    loaded = mgr._plugins["explorador"]
    assert loaded.manifest.source == "bundled"
    assert loaded.enabled, loaded.error
    entry = registry.get_entry("explorador_registro", scope=mgr.scope_key)
    assert entry is not None
    assert entry.toolset == "explorador"

    scoped = pmod.get_plugin_toolset_default_platforms()
    assert scoped["explorador"] == frozenset({"explicit-only"})
    for platform in ("cli", "telegram", "cron"):
        assert "explorador" not in _enabled_plugin_toolsets({}, platform, [], {"explorador"}, scoped), platform
    assert _enabled_plugin_toolsets({}, "cron", ["explorador"], {"explorador"}, scoped) == {"explorador"}
