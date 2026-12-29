"""A rented agent must actually have the tools its prompt tells it to call.

The Product Sheet Writer spent five days doing no work anyone could see. Its
prompt opened with "llama a `bl_site_product`", the tool was registered, it
worked when called by hand — and it was never in the agent's schema, because
the cron default toolset is an allowlist (``_HERMES_CORE_TOOLS``) that carries
no fork tool. The agent improvised: it imported the module under execute_code,
published a batch with no per-product judgement, and reported success. Three
rounds of prompt and tool-shape fixes went past the real cause.

Nothing in the system objected, because nothing compares the two halves. This
does: for every provisioned agent, take the fork tools its prompt names and
check they are reachable under the toolsets that agent is provisioned with.
"""

import re
import types
from pathlib import Path

import pytest

from plugins.bl_site import register as _register_bl_site
from plugins.shorts import register as _register_shorts
from scripts.provision_bl_client import AGENT_SOURCES, REPO_ROOT, WORDPRESS_AGENT_SOURCES
from tools.registry import registry as _registry
from tools.toolsets import resolve_toolset

# Registered through the bundled bl_site plugin, exactly as production does it:
# resolve_toolset() only sees a fork toolset once its tool has been registered.
_register_bl_site(types.SimpleNamespace(register_tool=_registry.register))
_register_shorts(types.SimpleNamespace(register_tool=_registry.register, register_hook=lambda *_: None))

# The fork's own tools. Core tools (web_search, terminal, read_file) are always
# present and are not what goes missing; these are the ones a prompt can name
# with nothing behind them.
FORK_TOOLS = {"bl_site_product", "product_enrich", "bl_site_publish", "shorts_render", "site_infographic",
              "geo_scout"}

# What is left of the gap: the agents nobody has run yet.
#
# All eight content agents instructed `bl_site_publish` without having it. The
# three that are live for a client — gap-hunter, infographic, maintenance — are
# fixed, because their run logs say exactly which tools they use and a list can
# be built that adds the missing one without taking anything away.
#
# These three have never run. Their prompts name the tools they intend, but a
# prompt is what the agent was told to do, not what it turned out to need — the
# three that did run all reached for terminal and file, which none of their
# prompts mention. Guessing a list here would swap a known gap for an unknown
# one, so they keep the cron default until a first run says what to declare.
#
# product-articles left this set without a first run, on purpose: it was
# rewritten as the Product Guide Agent, whose workflow is gap-hunter's (public
# catalogue reads, a live post, an AI cover), so it takes gap-hunter's list —
# which IS built from run logs — rather than a guess.
#
# seo left this set on 2026-12-10 with bl-shoroban's live list, which its daily
# runs use.
#
# Shrinking this set is the point — do not add to it without a note here.
#
# shorts left this set on 2026-12-13 with its WordPress lane's list: the two prompts make the
# same calls, and the WordPress list is checked against them below.
#
# site-setup left this set on 2026-12-21: its first real run (bl-prueba-smart) had no
# bl_site_publish, spent its 90 turns over the shell and published nothing.
AGENTS_WITHOUT_THEIR_TOOLS = {
    "onboarding-content",
}


def tools_named_in(prompt: str) -> set:
    """Fork tools the prompt actually instructs, by name."""
    return {tool for tool in FORK_TOOLS if re.search(rf"\b{tool}\b", prompt)}


def reachable_from(toolsets) -> set:
    """Every tool the agent may call, or None for 'the cron default'."""
    if not toolsets:
        return set()  # the default carries no fork tool — that is the bug
    return {tool for name in toolsets for tool in resolve_toolset(name)}


@pytest.mark.parametrize("agent_key", sorted(AGENT_SOURCES))
def test_prompt_only_instructs_tools_the_agent_has(agent_key):
    source, _display, _kind, toolsets = AGENT_SOURCES[agent_key]
    prompt = Path(REPO_ROOT, source).read_text(encoding="utf-8")

    missing = tools_named_in(prompt) - reachable_from(toolsets)

    if agent_key in AGENTS_WITHOUT_THEIR_TOOLS:
        pytest.xfail(f"{agent_key} reaches the site over the shell; missing {sorted(missing)}")

    assert not missing, (
        f"{agent_key}'s prompt tells it to call {sorted(missing)}, which its "
        f"toolsets {toolsets} do not carry. The agent will improvise — add the "
        f"toolset in AGENT_SOURCES rather than rewording the prompt."
    )


def test_the_known_gaps_are_still_real():
    """Guard the xfail list: an agent that got fixed must leave it."""
    for agent_key in AGENTS_WITHOUT_THEIR_TOOLS:
        source, _display, _kind, toolsets = AGENT_SOURCES[agent_key]
        prompt = Path(REPO_ROOT, source).read_text(encoding="utf-8")
        assert tools_named_in(prompt) - reachable_from(toolsets), (
            f"{agent_key} now has every tool its prompt names — remove it from "
            "AGENTS_WITHOUT_THEIR_TOOLS so the real check applies to it."
        )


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


@pytest.mark.parametrize("agent_key", sorted(WORDPRESS_AGENT_SOURCES))
def test_a_wordpress_agent_has_every_tool_its_prompt_names(agent_key):
    """The WordPress lane declares its list from the start: no cron default, no shell."""
    source, _display, _kind, toolsets = WORDPRESS_AGENT_SOURCES[agent_key]
    prompt = Path(REPO_ROOT, source).read_text(encoding="utf-8")
    reachable = reachable_from(toolsets)
    assert not tools_named_in(prompt) - reachable
    for core in ("image_generate", "web_search"):
        if re.search(rf"\b{core}\b", prompt):
            assert core in reachable, core
    assert "terminal" not in toolsets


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
