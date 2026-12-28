"""plugins/skill_drafts: with the approval gate on, a draft approval could not install, or one that
repeats a waiting draft, is refused when it is saved; everything else is staged as before.

Every case goes through the real tool dispatch with the bundled plugin loaded, against real
skills and a real pending store in a temp home."""

from __future__ import annotations

import json

import pytest

from approval import write_approval as wa
from tools import skill_provenance

BODY = """---
name: {name}
description: Use when testing drafts. Shows the steps.
---

# Steps

Run the first step before anything else.
"""
LESSON = ("Before you publish a poster, open the page on a phone width and read every label, because "
          "text that fits on a desktop is often cut on a small screen and nobody sees it afterwards.")


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    (home / "skills" / "posters" / "references").mkdir(parents=True)
    (home / "skills" / "posters" / "SKILL.md").write_text(BODY.format(name="posters"), encoding="utf-8")
    (home / "config.yaml").write_text("skills:\n  write_approval: true\n", encoding="utf-8")
    monkeypatch.setenv("HERMES_HOME", str(home))
    from hermes_cli.plugins import discover_plugins

    discover_plugins(force=True)
    return home


@pytest.fixture
def reviewer():
    token = skill_provenance.set_current_write_origin(skill_provenance.BACKGROUND_REVIEW)
    yield
    skill_provenance.reset_current_write_origin(token)


def call(tool, args):
    from tools.calls import handle_function_call

    return json.loads(handle_function_call(tool, args))


def save(*operations):
    return call("skill_manage", {"operations": list(operations)})


def patch(old, new, name="posters", **extra):
    return {"action": "patch", "name": name, "old_string": old, "new_string": new, **extra}


def create(name, content=None):
    return {"action": "create", "name": name, "content": content or BODY.format(name=name)}


def write(path, text, name="posters"):
    return {"action": "write_file", "name": name, "file_path": path, "file_content": text}


FIRST = "Run the first step before anything else."


@pytest.mark.parametrize("operation, reason", [
    (create("new-skill", "# No header\n\nText."), "frontmatter"),
    (create("new-skill", BODY.format(name="new-skill").replace("Shows the steps.", "word " * 20)), "Description is"),
    (create("phone-harness:phone-harness"), "Invalid skill name"),
    (create("posters"), "already exists"),
    (patch("This sentence is nowhere in the file at all.", "x"), "posters"),
    (patch("step", "stage"), "2 matches"),
    (patch(FIRST, "x", name="no-such-skill"), "not found"),
    (patch(FIRST, "x", file_path="references/none.md"), "File not found"),
    (patch(BODY.format(name="posters")[:20], "# "), "must start with YAML"),
    (write("notes/a.md", "text"), "must be under"),
    (write("references/a.md", "x" * 100_001), "limit"),
    ({"action": "remove_file", "name": "posters", "file_path": "references/none.md"}, "not found"),
])
def test_uninstallable_draft_is_refused_and_nothing_is_saved(home, operation, reason):
    out = save(operation)
    assert reason.lower() in out["error"].lower()
    assert wa.list_pending(wa.SKILLS) == []


def test_every_accepted_draft_installs_on_approval(home):
    from tools.skill_manager_tool import apply_skill_pending

    drafts = [
        [patch(FIRST, f"{FIRST}\n\n{LESSON}")],
        [create("new-skill"), write("references/a.md", "Topic text.", name="new-skill")],
        [write("references/b.md", "More on that topic.", name="new-skill")],  # builds on a waiting create
        [patch("read every label", "read every single label")],  # corrects a waiting draft's text
        [patch("Run the first", "Always run the first", name="new-skill")],
    ]
    for draft in drafts:
        assert save(*draft).get("staged"), draft
    for record in wa.list_pending(wa.SKILLS):
        assert json.loads(apply_skill_pending(record["payload"], record["origin"]))["success"]
    skill = (home / "skills" / "posters" / "SKILL.md").read_text(encoding="utf-8")
    assert "read every single label" in skill


def test_repeats_of_a_waiting_draft_are_refused_and_name_it(home):
    first = save(patch(FIRST, f"{FIRST}\n\n{LESSON}"))["pending_id"]
    creation = save(create("new-skill"))["pending_id"]
    repeats = {
        "the same draft": (patch(FIRST, f"{FIRST}\n\n{LESSON}"), first),
        "a reworded lesson": (patch(FIRST, f"{FIRST}\n\n{LESSON.replace('afterwards', 'later')}"), first),
        "the lesson in another file": (write("references/phone.md", LESSON), first),
        "a second creation": (create("new-skill", BODY.format(name="new-skill") + "\nMore."), creation),
    }
    for what, (operation, draft_id) in repeats.items():
        assert draft_id in save(operation)["error"], what
    assert len(wa.list_pending(wa.SKILLS)) == 2


def test_another_lesson_for_the_same_skill_is_saved(home):
    save(patch(FIRST, f"{FIRST}\n\n{LESSON}"))
    other = ("Keep the drawing at least a third of the canvas, since a small drawing beside a wall of text "
             "reads like a table and people scroll past it without stopping.")
    assert save(patch(FIRST, f"{FIRST}\n\n{other}"))["staged"]


def test_a_waiting_draft_that_cannot_install_blocks_nothing(home):
    wa.stage_write(wa.SKILLS, create("new-skill", "no header"), summary="old", origin="foreground")
    assert save(create("new-skill"))["staged"]


def test_legacy_flat_call_is_checked_too(home):
    assert "not found" in call("skill_manage", patch(FIRST, "x", name="no-such-skill"))["error"]
    assert call("skill_manage", patch(FIRST, "Do it."))["staged"]


def test_checker_failure_saves_the_draft_as_before(home, monkeypatch):
    from tools import skill_manager_tool

    def broken(_name):
        raise OSError("disk")

    monkeypatch.setattr(skill_manager_tool, "_validate_name", broken)
    assert save(patch(FIRST, "Do it."))["staged"]


def test_gate_off_leaves_the_tool_alone(home, reviewer):
    save(patch(FIRST, f"{FIRST}\n\n{LESSON}"))
    (home / "config.yaml").write_text("skills:\n  write_approval: false\n", encoding="utf-8")
    assert "waiting_drafts" not in call("skill_view", {"name": "posters"})
    assert "Draft not saved" not in save(create("posters"))["error"]


def test_reviewer_sees_waiting_drafts_and_a_working_agent_does_not(home):
    draft_id = save(patch(FIRST, f"{FIRST}\n\n{LESSON}"))["pending_id"]
    save(create("new-skill"))
    assert "waiting_drafts" not in call("skill_view", {"name": "posters"})
    assert "waiting_drafts" not in call("skills_list", {})

    token = skill_provenance.set_current_write_origin(skill_provenance.BACKGROUND_REVIEW)
    try:
        viewed = call("skill_view", {"name": "posters"})["waiting_drafts"]["drafts"]
        listed = call("skills_list", {})["waiting_drafts"]["drafts"]
    finally:
        skill_provenance.reset_current_write_origin(token)
    assert [draft["id"] for draft in viewed] == [draft_id]
    assert "phone width" in viewed[0]["text"]
    assert [draft["skills"] for draft in listed] == ["new-skill", "posters"]


def test_saving_names_the_other_waiting_drafts_without_their_text(home):
    draft_id = save(patch(FIRST, f"{FIRST}\n\n{LESSON}"))["pending_id"]
    out = save(write("references/colours.md", "Use the brand palette."))
    assert [draft["id"] for draft in out["waiting_drafts"]["drafts"]] == [draft_id]
    assert LESSON[:40] not in json.dumps(out)
