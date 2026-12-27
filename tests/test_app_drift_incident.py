"""Regression lock for the Coolify app-drift signal.

Every git-deployed app on the Coolify host can fall behind its branch without
anyone noticing — the Lead Bot sat a month behind in December 2026 because its
auto-deploy silently never fired. The host cron writes a JSON snapshot of
Coolify's database; the watcher compares each app's ``deployed_commit...branch``
on GitHub and counts only the files the app watches.

Hermetic: the snapshot and the compare payload are injected, so no network and
no container.
"""
import json
from datetime import datetime, timedelta, UTC

from incidents.app_drift import APP_DRIFT_SETTLE_MINUTES, app_drift_incidents
from incidents.common import DependencyAlertBlind, Incident, _fetch_deploy_compare
from incidents.sweep import sweep

NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)


def _iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _app(**kw):
    base = {
        "uuid": "uuid-lead-bot",
        "name": "Lead Bot",
        "repo": "br41s/whatsapp-lead-bot",
        "branch": "main",
        "base_directory": "/",
        "watch_paths": None,
        "build_pack": "nixpacks",
        "auto_deploy": True,
        "deployed_commit": "abc1234",
        "deployed_at": _iso(NOW - timedelta(days=30)),
        "last_status": "finished",
        "last_at": _iso(NOW - timedelta(days=30)),
    }
    base.update(kw)
    return base


def _snapshot(apps=None, *, generated_at=None):
    return {
        "generated_at": _iso(generated_at or NOW),
        "apps": apps if apps is not None else [_app()],
    }


def _compare(*, ahead_by=3, status="ahead", files=None, oldest_minutes=200,
             newest_minutes=120, n_commits=None, omit_files=False):
    """A compare payload shaped like the real API response."""
    n = ahead_by if n_commits is None else n_commits
    oldest = NOW - timedelta(minutes=oldest_minutes)
    newest = NOW - timedelta(minutes=newest_minutes)
    payload = {
        "status": status,
        "ahead_by": ahead_by,
        "total_commits": n,
        "commits": [
            {"commit": {"committer": {"date": _iso(oldest if i == 0 else newest)}}}
            for i in range(n)
        ],
    }
    if not omit_files:
        listed = (["scripts/whatsapp-lead-bot/bot.py"] if files is None else files)
        payload["files"] = [{"filename": f} for f in listed]
    return payload


def _constant(payload):
    calls = []

    def fn(repo, base, head):
        calls.append((repo, base, head))
        return payload

    return fn, calls


def _run(snapshot, compare_fn, **kw):
    return app_drift_incidents(snapshot=snapshot, compare_fn=compare_fn, now=NOW, **kw)


class TestTheLeadBotCase:
    def test_settled_auto_deploy_app_behind_fires(self):
        fn, _ = _constant(_compare(ahead_by=3))
        out = _run(_snapshot(), fn)
        assert len(out) == 1
        inc = out[0]
        assert inc.id == "app-drift:uuid-lead-bot:abc1234"
        assert inc.kind == "deploy"
        assert "3 commit(s) behind main" in inc.title
        assert "br41s-coolify" in inc.handoff
        assert "auto-deploy: on" in inc.detail


class TestWatchPaths:
    def test_files_outside_watch_paths_are_silent(self):
        app = _app(watch_paths="scripts/whatsapp-lead-bot/**")
        fn, _ = _constant(_compare(files=["incidents/sweep.py"]))
        assert _run(_snapshot([app]), fn) == []

    def test_files_inside_watch_paths_fire(self):
        app = _app(watch_paths="scripts/whatsapp-lead-bot/**")
        fn, _ = _constant(_compare(files=["scripts/whatsapp-lead-bot/bot.py"]))
        assert len(_run(_snapshot([app]), fn)) == 1

    def test_empty_watch_paths_fall_back_to_base_directory_prefix(self):
        app = _app(base_directory="/apps/web", watch_paths="")
        inside, _ = _constant(_compare(files=["apps/web/x.ts"]))
        assert len(_run(_snapshot([app]), inside)) == 1
        outside, _ = _constant(_compare(files=["apps/webhooks/y.ts"]))
        assert _run(_snapshot([app]), outside) == []

    def test_base_directory_root_watches_every_file(self):
        app = _app(base_directory="/", watch_paths=None)
        fn, _ = _constant(_compare(files=["anything/at/all.py"]))
        assert len(_run(_snapshot([app]), fn)) == 1


class TestRepoNotes:
    def test_a_change_to_repo_notes_only_is_silent(self):
        fn, _ = _constant(_compare(files=["claude.md", "api/README.md"]))
        assert _run(_snapshot(), fn) == []

    def test_other_markdown_and_mixed_changes_still_fire(self):
        for files in (["content/blog/post.md"], ["CLAUDE.md", "api/server.py"]):
            fn, _ = _constant(_compare(files=files))
            assert len(_run(_snapshot(), fn)) == 1


class TestSettleAndGrace:
    def test_omitted_files_list_is_unknown_not_inert(self):
        fn, _ = _constant(_compare(omit_files=True))
        out = _run(_snapshot(), fn)
        assert len(out) == 1
        assert "unknown (too many to list)" in out[0].detail

    def test_not_settled_is_silent(self):
        fn, _ = _constant(_compare(newest_minutes=APP_DRIFT_SETTLE_MINUTES - 20))
        assert _run(_snapshot(), fn) == []

    def test_settled_just_past_the_window_fires(self):
        fn, _ = _constant(_compare(newest_minutes=APP_DRIFT_SETTLE_MINUTES + 1))
        assert len(_run(_snapshot(), fn)) == 1

    def test_manual_app_inside_grace_is_silent(self):
        app = _app(auto_deploy=False)
        fn, _ = _constant(_compare(oldest_minutes=120, newest_minutes=120))
        assert _run(_snapshot([app]), fn) == []

    def test_manual_app_past_grace_fires_with_manual_handoff(self):
        app = _app(auto_deploy=False)
        fn, _ = _constant(_compare(oldest_minutes=7 * 60, newest_minutes=7 * 60))
        out = _run(_snapshot([app]), fn)
        assert len(out) == 1
        assert "manual-deploy app" in out[0].handoff


class TestSkips:
    def test_in_flight_deploy_is_silent_and_not_compared(self):
        app = _app(last_status="in_progress")
        fn, calls = _constant(_compare())
        assert _run(_snapshot([app]), fn) == []
        assert calls == []

    def test_identical_is_silent(self):
        fn, _ = _constant(_compare(status="identical", ahead_by=0))
        assert _run(_snapshot(), fn) == []

    def test_diverged_is_the_not_on_branch_incident(self):
        fn, _ = _constant(_compare(status="diverged"))
        out = _run(_snapshot(), fn)
        assert len(out) == 1
        assert out[0].id == "app-drift:uuid-lead-bot:abc1234:diverged"
        assert "not on main" in out[0].title

    def test_dockerimage_app_is_skipped_and_not_compared(self):
        app = _app(build_pack="dockerimage")
        fn, calls = _constant(_compare())
        assert _run(_snapshot([app]), fn) == []
        assert calls == []

    def test_two_apps_sharing_repo_and_commit_cost_one_call(self):
        apps = [_app(uuid="u1", name="A"), _app(uuid="u2", name="B")]
        fn, calls = _constant(_compare())
        out = _run(_snapshot(apps), fn)
        assert len(calls) == 1
        assert len(out) == 2


class TestBlindAndTransient:
    def test_api_404_is_one_blind_incident_naming_both_repos(self):
        def fn(repo, base, head):
            raise DependencyAlertBlind(404, f"compare {base}...{head}")

        apps = [_app(uuid="u1", name="Lead Bot"),
                _app(uuid="u2", name="FlyWell", repo="br41s/flywell")]
        out = _run(_snapshot(apps), fn)
        assert len(out) == 1
        assert out[0].id == "app-drift-blind:api-404:2026-12-04"
        assert "br41s/whatsapp-lead-bot" in out[0].detail
        assert "br41s/flywell" in out[0].detail
        assert "HERMES_DEPLOY_DRIFT_GITHUB_TOKEN" in out[0].detail

    def test_transient_none_is_silent(self):
        fn, _ = _constant(None)
        assert _run(_snapshot(), fn) == []

    def test_null_deployed_commit_is_one_blind_incident(self):
        apps = [_app(uuid="u1", name="A", deployed_commit=None),
                _app(uuid="u2", name="B", deployed_commit=None)]
        fn, calls = _constant(_compare())
        out = _run(_snapshot(apps), fn)
        assert len(out) == 1
        assert out[0].id == "app-drift-blind:no-deployed-commit:2026-12-04"
        assert calls == []

    def test_stale_snapshot_is_blind(self):
        snap = _snapshot(generated_at=NOW - timedelta(hours=2))
        out = _run(snap, lambda *a: None)
        assert len(out) == 1
        assert out[0].id == "app-drift-blind:stale-snapshot:2026-12-04"


class TestSnapshotFile:
    def test_missing_snapshot_outside_deployment_is_not_applicable(self, tmp_path):
        missing = tmp_path / "coolify-apps.json"
        assert app_drift_incidents(snapshot_path=missing, in_deployment=False,
                                   now=NOW) == []

    def test_missing_snapshot_inside_deployment_is_blind(self, tmp_path):
        missing = tmp_path / "coolify-apps.json"
        out = app_drift_incidents(snapshot_path=missing, in_deployment=True, now=NOW)
        assert len(out) == 1
        assert out[0].id.startswith("app-drift-blind:no-snapshot:")

    def test_snapshot_is_read_from_snapshot_path(self, tmp_path):
        path = tmp_path / "coolify-apps.json"
        path.write_text(json.dumps(_snapshot()), encoding="utf-8")
        fn, _ = _constant(_compare())
        out = app_drift_incidents(snapshot_path=path, compare_fn=fn,
                                  in_deployment=True, now=NOW)
        assert len(out) == 1
        assert out[0].id == "app-drift:uuid-lead-bot:abc1234"


class TestSweepDelivery:
    def test_injected_incident_is_delivered_once(self, tmp_path):
        state = tmp_path / "s.json"
        inc = Incident(id="app-drift:x:abc1234", kind="deploy",
                       title="Coolify app 'X' is 3 commit(s) behind main",
                       detail="detail", handoff="handoff")

        def run():
            return sweep(jobs=[], langfuse=[], blocked=[], checkout_drift=[],
                         judge_liveness=[], dependency_alerts=[], deploy_drift=[],
                         app_drift=[inc], state_path=state)

        assert "Coolify app 'X' is 3 commit(s) behind main" in run()
        assert run() == ""


class TestCompareFetch:
    def test_default_head_is_main_and_head_is_honoured(self, monkeypatch):
        import io
        import urllib.request

        captured = {}

        def fake_urlopen(req, timeout=None):
            captured["url"] = req.full_url
            return io.BytesIO(b'{"status": "identical", "ahead_by": 0}')

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        _fetch_deploy_compare("o/r", "abc1234", "")
        assert "/compare/abc1234...main" in captured["url"]
        _fetch_deploy_compare("o/r", "abc1234", "", head="develop")
        assert "/compare/abc1234...develop" in captured["url"]
