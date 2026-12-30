"""A rented agent must actually have the tools its prompt tells it to call.

The Product Sheet Writer spent five days doing no work anyone could see. Its
prompt opened with "llama a `bl_site_product`", the tool was registered, it
worked when called by hand — and it was never in the agent's schema, because
the cron default toolset is an allowlist (``_HERMES_CORE_TOOLS``) that carries
no fork tool. The agent improvised: it imported the module under execute_code,
published a batch with no per-product judgement, and reported success. Three
rounds of prompt and tool-shape fixes went past the real cause.

Nothing in the system objected, because nothing compared the two halves. The private
repo's tests do, prompt by prompt; these hold the lists themselves.
"""

import types

import pytest

from plugins.bl_site import register as _register_bl_site
from plugins.shorts import register as _register_shorts
from scripts.provision_bl_client import AGENT_SOURCES, WORDPRESS_AGENT_SOURCES
from tools.registry import registry as _registry
from tools.toolsets import resolve_toolset

# Registered through the bundled bl_site plugin, exactly as production does it:
# resolve_toolset() only sees a fork toolset once its tool has been registered.
_register_bl_site(types.SimpleNamespace(register_tool=_registry.register))
_register_shorts(types.SimpleNamespace(register_tool=_registry.register, register_hook=lambda *_: None))

def reachable_from(toolsets) -> set:
    """Every tool the agent may call, or None for 'the cron default'."""
    if not toolsets:
        return set()  # the default carries no fork tool — that is the bug
    return {tool for name in toolsets for tool in resolve_toolset(name)}


def test_product_sheets_carries_exactly_what_its_prompt_asks_for():
    # The regression that started this. Explicit rather than parametrised so a
    # rename cannot quietly drop the case.
    _source, _display, _kind, toolsets = AGENT_SOURCES["product-sheets"]
    reachable = reachable_from(toolsets)

    assert {"bl_site_product", "product_enrich", "web_search"} <= reachable
    # And deliberately not these: with no shell there is no way to turn the
    # per-product workflow back into a script.
    assert not {"terminal", "execute_code"} & reachable


# Tools each live agent's runs have actually used, read off the production logs
# for profile bl-shoroban. Declaring toolsets removes as well as adds, so this
# is the floor: a narrower list would take away something an agent is using and
# the failure would show up as improvisation, not as an error.
OBSERVED_IN_PRODUCTION = {
    "gap-hunter": {
        "image_generate", "patch", "read_file", "search_files", "skill_manage",
        "skill_view", "terminal", "web_extract", "web_search", "write_file",
    },
    "infographic": {
        "patch", "read_file", "skill_manage", "skill_view", "terminal", "write_file",
    },
    "maintenance": {"terminal"},
}


@pytest.mark.parametrize("agent_key", sorted(OBSERVED_IN_PRODUCTION))
def test_narrowing_never_removes_a_tool_the_agent_uses(agent_key):
    _source, _display, _kind, toolsets = AGENT_SOURCES[agent_key]
    assert toolsets, f"{agent_key} should declare toolsets"

    removed = OBSERVED_IN_PRODUCTION[agent_key] - reachable_from(toolsets)

    assert not removed, (
        f"declaring toolsets for {agent_key} takes away {sorted(removed)}, which "
        f"its production runs use. Add the toolset that carries them."
    )


def test_the_live_agents_finally_have_their_publish_tool():
    # The whole point of the exercise: their prompts have instructed
    # bl_site_publish since the day they were written.
    for agent_key in ("gap-hunter", "infographic", "maintenance"):
        _source, _display, _kind, toolsets = AGENT_SOURCES[agent_key]
        assert "bl_site_publish" in reachable_from(toolsets), agent_key


def test_todo_survives_narrowing():
    # todo lives in the core set, so declaring toolsets would drop it. All
    # three prompts use it, and losing it would be invisible. (v2026.9.24 renamed
    # the tool todo -> todo_list; the toolset is still "todo".)
    for agent_key in ("gap-hunter", "infographic", "maintenance"):
        _source, _display, _kind, toolsets = AGENT_SOURCES[agent_key]
        assert "todo_list" in reachable_from(toolsets), agent_key


def test_wordpress_shorts_can_render_and_hook_but_not_reach_the_site_another_way():
    """The WordPress shorts lane's whole workflow, under its declared toolsets, with no shell."""
    _source, _display, _kind, toolsets = WORDPRESS_AGENT_SOURCES["shorts"]
    reachable = reachable_from(toolsets)
    assert {"bl_site_publish", "shorts_render", "video_generate", "write_file", "todo_list"} <= reachable
    assert not {"terminal", "execute_code", "send_message"} & reachable


def test_site_launch_carries_what_its_prompt_calls_and_no_shell():
    _source, _display, _kind, toolsets = AGENT_SOURCES["site-setup"]
    reachable = reachable_from(toolsets)

    assert {"bl_site_publish", "image_generate", "web_extract", "todo_list"} <= reachable
    # It reads the site through bl_site_publish site_context: a shell is how it ended up
    # saving the panel token to disk.
    assert not {"terminal", "execute_code"} & reachable
