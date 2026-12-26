"""plugins/dsml_tool_calls: a call DeepSeek wrote as text goes back to the agent as a call.

The markup is the one production saved (2026-10-27 to 2026-12-26), shortened: complete tags with a
space after the bar, and broken JSON inside.
"""
import json
from types import SimpleNamespace

import pytest

import plugins.dsml_tool_calls as dsml

REQUEST = {"tools": [{"type": "function", "function": {"name": "tool_call"}}]}


def _markup(*parameters, tool="tool_call", outer="calls"):
    body = "\n".join(f'<｜DSML｜ parameter name="{name}" string="{is_string}">{value}</｜DSML｜ parameter>'
                     for name, is_string, value in parameters)
    return (f'<｜DSML｜ {outer}>\n<｜DSML｜ invoke name="{tool}">\n{body}\n'
            f"</｜DSML｜ invoke>\n</｜DSML｜ {outer}>\n")


def _response(content, finish_reason="stop", tool_calls=None):
    message = SimpleNamespace(content=content, tool_calls=tool_calls, reasoning=None,
                              reasoning_content=None, reasoning_details=None)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish_reason)],
                           usage=None, model="test-model")


def _calls(response):
    return [(c.function.name, json.loads(c.function.arguments)) for c in response.choices[0].message.tool_calls]


BROKEN = '[{"name": "bl_site_publish", "arguments": {"action": "create_blog_post", "title": "Guía"}}'


def test_broken_json_is_handed_over_as_the_model_wrote_it():
    response = _response("Ahora publico.\n\n" + _markup(("calls", "false", BROKEN)))
    assert dsml.dsml_tool_calls_middleware(REQUEST, lambda: response) is response
    assert _calls(response) == [("tool_call", {"calls": BROKEN})]
    assert response.choices[0].message.content == "Ahora publico."
    assert response.choices[0].finish_reason == "tool_calls"


def test_good_json_several_calls_and_the_compact_form():
    one = _markup(("calls", "false", '[{"name": "x", "arguments": {}}]'), ("name", "true", "12"))
    invoke = one.split("\n", 1)[1].rsplit("</｜DSML｜ calls>", 1)[0]
    text = f"<｜DSML｜tool_calls>{invoke}{invoke}</｜DSML｜tool_calls>".replace("｜ ", "｜")
    response = _response(text)
    assert dsml.recover(response, REQUEST)
    assert _calls(response) == [("tool_call", {"calls": [{"name": "x", "arguments": {}}], "name": "12"})] * 2
    assert response.choices[0].message.content is None


@pytest.mark.parametrize("response", [
    _response("Todo en orden."),
    _response("Nunca escribas <｜DSML｜ calls> como texto."),
    _response(_markup(("calls", "false", BROKEN)) + "\nEso es lo que no hay que escribir."),
    _response(_markup(("calls", "false", BROKEN)), finish_reason="length"),
    _response(_markup(("calls", "false", BROKEN)), tool_calls=[object()]),
    _response(_markup(("calls", "false", BROKEN), tool="otra")),
    _response(_markup(("calls", "false", BROKEN)).replace("</｜DSML｜ parameter>", "")),
    SimpleNamespace(choices=[]), None,
])
def test_anything_else_is_left_alone(response):
    before = repr(response)
    assert dsml.dsml_tool_calls_middleware(REQUEST, lambda: response) is response
    assert repr(response) == before


def test_the_agent_answers_the_leaked_call_and_the_turn_goes_on(tmp_path, monkeypatch):
    """Through the real loop with the plugin loaded by discovery: the model sees why its call did
    not run and gets another go, instead of the markup ending the run."""
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    (tmp_path / ".env").write_text("", encoding="utf-8")
    (tmp_path / "config.yaml").write_text("{}\n", encoding="utf-8")
    from hermes_cli import plugins as pmod
    from run_agent import AIAgent

    manager = pmod.get_plugin_manager()
    manager.discover_and_load()
    assert manager._plugins["dsml_tool_calls"].enabled, manager._plugins["dsml_tool_calls"].error

    agent = AIAgent(model="test-model", api_key="sk-dummy", base_url="https://example.invalid/v1",
                    quiet_mode=True, skip_context_files=True, skip_memory=True, platform="cli")
    agent._disable_streaming = True
    tool = "read_file"
    assert tool in agent.valid_tool_names
    missing = str(tmp_path / "no-existe.txt")
    answers = [_response(_markup(("path", "true", missing), tool=tool)), _response("Hecho.")]
    asked = []
    monkeypatch.setattr(agent, "_interruptible_api_call",
                        lambda kwargs, **_k: asked.append(kwargs) or answers.pop(0))

    result = agent.run_conversation("Lee el fichero")

    assert result["final_response"] == "Hecho."
    assert len(asked) == 2
    assert [m["role"] for m in result["messages"][-3:]] == ["assistant", "tool", "assistant"]
    assert "DSML" not in json.dumps(asked[1]["messages"], ensure_ascii=False)
