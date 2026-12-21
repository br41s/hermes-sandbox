"""The ``social`` toolset stays off unless a job names it, without a patch in upstream's toolsets.

It used to be an entry the fork added to ``tools/toolsets.py`` ``_DEFAULT_OFF_TOOLSETS``. The
plugin now registers its tool for the ``explicit-only`` platform, as ``plugins/bl_site`` does, so
only BigLobster's Community cron job (which lists ``social``) gets the tool.
"""


class _RecordingCtx:
    def __init__(self):
        self.calls: list[dict] = []

    def register_tool(self, **kwargs) -> None:
        self.calls.append(kwargs)


def test_register_asks_for_explicit_only():
    from plugins.social import register

    ctx = _RecordingCtx()
    register(ctx)
    assert [(c["name"], c["toolset"], c["default_platforms"]) for c in ctx.calls] == [
        ("social_inbox", "social", ("explicit-only",))]


def test_upstream_default_off_list_does_not_name_it():
    from tools.toolsets import _DEFAULT_OFF_TOOLSETS

    assert "social" not in _DEFAULT_OFF_TOOLSETS


def test_off_by_default_and_on_when_a_job_names_it(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))

    from hermes_cli import plugins as pmod
    from tools.toolsets import _enabled_plugin_toolsets

    pmod.get_plugin_manager().discover_and_load()
    scoped = pmod.get_plugin_toolset_default_platforms()
    assert scoped.get("social") == frozenset({"explicit-only"})
    for platform in ("cli", "telegram", "cron"):
        assert "social" not in _enabled_plugin_toolsets({}, platform, [], {"social"}, scoped), platform
    assert _enabled_plugin_toolsets({}, "cron", ["social"], {"social"}, scoped) == {"social"}
