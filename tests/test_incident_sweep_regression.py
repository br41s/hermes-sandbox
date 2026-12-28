"""Regression lock for the incident watcher sweep (incidents/sweep.py).

Hermetic: injects synthetic jobs / langfuse incidents / now / state_path, so no
cron data, network, or clock is touched. Guards the configured behaviour —
detect failures, dedup, silent-when-clean, and the 24h heartbeat.
"""
from datetime import UTC, datetime, timedelta

from incidents.sweep import (Incident, checkout_drift_incidents, cron_failure_incidents,
                             cron_stale_incidents, prompt_drift_incidents, sweep)
from incidents.sweep import _now as now_fn


def _failed_job(jid="j1", name="finview-cron", agent_err="boom", delivery_err=None, ago_hours=1):
    last_run = (now_fn() - timedelta(hours=ago_hours)).isoformat()
    return {"id": jid, "name": name, "last_error": agent_err,
            "last_delivery_error": delivery_err, "last_run_at": last_run}


def _ok_job(jid="ok1"):
    return {"id": jid, "name": "healthy", "last_error": None,
            "last_delivery_error": None, "last_run_at": now_fn().isoformat()}


def _recurring_job(jid="r1", name="seo-cron", *, minutes=10, last_run_ago_hours=None,
                   created_ago_hours=None, enabled=True, state="scheduled",
                   kind="interval", expr=None):
    """A recurring job with NO error recorded — the silent-stall shape."""
    schedule = {"kind": kind, "minutes": minutes}
    if kind == "cron":
        schedule = {"kind": "cron", "expr": expr or "*/10 * * * *"}
    last_run = None
    if last_run_ago_hours is not None:
        last_run = (now_fn() - timedelta(hours=last_run_ago_hours)).isoformat()
    created = (now_fn() - timedelta(hours=created_ago_hours if created_ago_hours
                                    is not None else 100)).isoformat()
    return {"id": jid, "name": name, "enabled": enabled, "state": state,
            "schedule": schedule, "created_at": created, "last_run_at": last_run,
            "last_error": None, "last_delivery_error": None}


class TestDetection:
    def test_failed_job_becomes_an_incident(self):
        incs = cron_failure_incidents([_failed_job()])
        assert len(incs) == 1
        assert "finview-cron" in incs[0].title
        assert incs[0].handoff == "cron job id j1"

    def test_healthy_job_is_ignored(self):
        assert cron_failure_incidents([_ok_job()]) == []

    def test_stale_failure_outside_window_is_ignored(self):
        assert cron_failure_incidents([_failed_job(ago_hours=72)]) == []

    def test_delivery_error_is_flagged(self):
        incs = cron_failure_incidents([_failed_job(agent_err=None, delivery_err="telegram 502")])
        assert len(incs) == 1 and "delivery error" in incs[0].title


class TestStaleDetection:
    """The silent-abort blind spot: no last_error, but runs stopped completing."""

    def test_stalled_interval_job_is_flagged(self):
        # 10-min job, last completed run 3h ago, no error recorded.
        incs = cron_stale_incidents([_recurring_job(last_run_ago_hours=3)])
        assert len(incs) == 1
        assert "silently stalled" in incs[0].title
        assert "no error was recorded" in incs[0].detail

    def test_job_within_cadence_plus_grace_is_healthy(self):
        # 10-min job that ran 30 min ago — overdue, but inside the 1h grace.
        assert cron_stale_incidents([_recurring_job(last_run_ago_hours=0.5)]) == []

    def test_paused_and_disabled_jobs_are_ignored(self):
        jobs = [_recurring_job(jid="p", last_run_ago_hours=48, state="paused"),
                _recurring_job(jid="d", last_run_ago_hours=48, enabled=False)]
        assert cron_stale_incidents(jobs) == []

    def test_oneshot_jobs_are_ignored(self):
        job = _recurring_job(last_run_ago_hours=48, kind="once")
        job["schedule"] = {"kind": "once", "run_at": now_fn().isoformat()}
        assert cron_stale_incidents([job]) == []

    def test_job_that_never_ran_is_flagged_from_created_at(self):
        incs = cron_stale_incidents([_recurring_job(last_run_ago_hours=None,
                                                    created_ago_hours=6)])
        assert len(incs) == 1
        assert "never" in incs[0].detail

    def test_stalled_cron_kind_schedule_is_flagged(self):
        incs = cron_stale_incidents([_recurring_job(last_run_ago_hours=5,
                                                    kind="cron", expr="*/10 * * * *")])
        assert len(incs) == 1

    def test_loudly_failing_job_is_not_double_flagged(self):
        # It ran (and recorded an error) recently — cron_failure_incidents
        # owns that signal; staleness must stay quiet.
        job = _recurring_job(last_run_ago_hours=0.1)
        job["last_error"] = "boom"
        assert cron_stale_incidents([job]) == []

    def test_stall_is_reported_once_then_deduped(self, tmp_path):
        sp = tmp_path / "s.json"
        job = _recurring_job(last_run_ago_hours=3)  # stable last_run_at
        first = sweep(jobs=[job], langfuse=[], judge_liveness=[], state_path=sp)
        assert "silently stalled" in first
        assert sweep(jobs=[job], langfuse=[], judge_liveness=[], state_path=sp) == ""

    def test_stall_does_not_classify_as_remediable(self):
        # A silent stall must stay a human-handled incident: blindly
        # re-triggering a job that is stuck on approval (or was killed for
        # cause) is not a bounded fix. Guards against transient-marker drift.
        from remediation.registry import classify
        (inc,) = cron_stale_incidents([_recurring_job(last_run_ago_hours=3)])
        assert classify(inc) is None


class TestPromptDrift:
    """Opt-in repo-.prompt vs live-jobs.json drift detection."""

    def _job(self, prompt, source="onsite-seo/seo.prompt", jid="pd1"):
        return {"id": jid, "name": "seo", "prompt": prompt, "prompt_source": source}

    def test_matching_prompt_is_silent(self, tmp_path):
        (tmp_path / "p.prompt").write_text("do seo\n")
        job = self._job("do seo", source="p.prompt")
        assert prompt_drift_incidents([job], repo_root=tmp_path) == []

    def test_drifted_prompt_is_flagged(self, tmp_path):
        (tmp_path / "p.prompt").write_text("do seo v2")
        job = self._job("do seo v1", source="p.prompt")
        incs = prompt_drift_incidents([job], repo_root=tmp_path)
        assert len(incs) == 1 and "drifted" in incs[0].title

    def test_missing_source_file_is_flagged(self, tmp_path):
        job = self._job("do seo", source="gone.prompt")
        incs = prompt_drift_incidents([job], repo_root=tmp_path)
        assert len(incs) == 1 and "missing" in incs[0].title

    def test_jobs_without_prompt_source_are_skipped(self, tmp_path):
        assert prompt_drift_incidents([{"id": "x", "prompt": "hi"}],
                                      repo_root=tmp_path) == []

    def test_drift_realerts_only_when_content_changes_again(self, tmp_path):
        (tmp_path / "p.prompt").write_text("v2")
        job = self._job("v1", source="p.prompt")
        (first,) = prompt_drift_incidents([job], repo_root=tmp_path)
        (again,) = prompt_drift_incidents([job], repo_root=tmp_path)
        assert first.id == again.id  # same drift -> same id -> deduped by sweep
        (tmp_path / "p.prompt").write_text("v3")
        (changed,) = prompt_drift_incidents([job], repo_root=tmp_path)
        assert changed.id != first.id  # content moved -> new alert


class TestSweepBehaviour:
    def test_clean_first_run_emits_heartbeat(self, tmp_path):
        # No incidents, no prior state -> first run proves it's alive.
        out = sweep(jobs=[_ok_job()], langfuse=[], judge_liveness=[], state_path=tmp_path / "s.json")
        assert "still running" in out

    def test_clean_run_after_recent_heartbeat_is_silent(self, tmp_path):
        sp = tmp_path / "s.json"
        sweep(jobs=[_ok_job()], langfuse=[], judge_liveness=[], state_path=sp)          # emits heartbeat, records ts
        out = sweep(jobs=[_ok_job()], langfuse=[], judge_liveness=[], state_path=sp)    # within 24h -> silent
        assert out == ""

    def test_heartbeat_returns_after_24h_of_silence(self, tmp_path):
        sp = tmp_path / "s.json"
        sweep(jobs=[_ok_job()], langfuse=[], judge_liveness=[], state_path=sp)
        later = now_fn() + timedelta(hours=25)
        out = sweep(jobs=[_ok_job()], langfuse=[], judge_liveness=[], state_path=sp, now=later)
        assert "still running" in out

    def test_incident_is_reported_then_deduped(self, tmp_path):
        sp = tmp_path / "s.json"
        job = _failed_job()  # same record (stable last_run_at) across both sweeps
        first = sweep(jobs=[job], langfuse=[], judge_liveness=[], state_path=sp)
        assert "Incident" in first and "finview-cron" in first
        second = sweep(jobs=[job], langfuse=[], judge_liveness=[], state_path=sp)  # same failure, same run
        assert second == ""  # deduped, and not yet heartbeat-due

    def test_the_same_error_is_briefed_once_a_day_per_job(self, tmp_path):
        noon = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)

        def run(hours, error, jid="j1"):
            at = noon + timedelta(hours=hours)
            job = {**_failed_job(jid=jid, agent_err=error), "last_run_at": at.isoformat()}
            return sweep(jobs=[job], langfuse=[], judge_liveness=[], site_down=[],
                         state_path=tmp_path / "s.json", now=at + timedelta(minutes=5))

        limit = "Key limit exceeded, ${} used (request gen-17667{}abc)"
        assert "Incident" in run(0, limit.format("4.00", 1))
        assert run(1, limit.format("4.01", 2)) == ""       # same error, another run
        assert "Incident" in run(2, "Connection refused")  # another error is news
        assert "Incident" in run(3, limit.format("4.01", 3), jid="j2")  # so is another job
        assert "Incident" in run(24, limit.format("4.02", 4))  # and it is said again the next day

    def test_a_repeat_seen_only_yesterday_is_not_briefed_after_midnight(self, tmp_path):
        late = datetime(2026, 12, 20, 22, 0, tzinfo=UTC)  # 23:00 in Madrid

        def run(failed, looked):
            job = {**_failed_job(agent_err="no credit"), "last_run_at": failed.isoformat()}
            return sweep(jobs=[job], langfuse=[], judge_liveness=[], site_down=[],
                         state_path=tmp_path / "s.json", now=looked)

        assert "Incident" in run(late - timedelta(hours=2), late - timedelta(hours=1))
        assert run(late, late + timedelta(hours=2)) == ""

    def test_a_repeat_with_a_proposed_fix_is_still_briefed(self, tmp_path):
        for hour in (3, 2):  # each brief carries the approve command of its own failure
            job = _failed_job(agent_err="429 Too Many Requests", ago_hours=hour)
            out = sweep(jobs=[job], langfuse=[], judge_liveness=[], state_path=tmp_path / "s.json")
            assert f"remediation.cli apply cron:j1:{job['last_run_at']}" in out

    def test_langfuse_incident_is_included(self, tmp_path):
        lf = [Incident(id="trace:abc", kind="langfuse", title="Langfuse error trace abc…",
                       detail="signal: boom", handoff="trace-id abc")]
        out = sweep(jobs=[_ok_job()], langfuse=lf, judge_liveness=[], state_path=tmp_path / "s.json")
        assert "trace-id abc" in out

    def test_dry_run_does_not_persist_state(self, tmp_path):
        sp = tmp_path / "s.json"
        sweep(jobs=[_failed_job()], langfuse=[], judge_liveness=[], state_path=sp, dry_run=True)
        assert not sp.exists()  # nothing written -> next real run still reports it
        out = sweep(jobs=[_failed_job()], langfuse=[], judge_liveness=[], state_path=sp)
        assert "Incident" in out


class TestCheckoutDrift:
    """docker/cont-init.d/03-biglobster-config section 6b writes one JSON line
    per dirty-and-diverged site checkout to checkout-drift.jsonl. Regression
    lock for the 2026-09-05 incident: four checkouts sat silently broken for a
    month because nothing surfaced the boot-time warning."""

    def test_missing_file_yields_no_incidents(self, tmp_path):
        assert checkout_drift_incidents(path=tmp_path / "missing.jsonl") == []

    def test_drift_signal_becomes_an_incident(self, tmp_path):
        p = tmp_path / "checkout-drift.jsonl"
        p.write_text(
            '{"ts":"2026-09-05T00:00:00Z","checkout":"biglobster-seo","ahead":4,'
            '"reason":"dirty tracked file + local commits ahead of origin/main"}\n',
            encoding="utf-8",
        )
        incs = checkout_drift_incidents(path=p)
        assert len(incs) == 1
        assert "biglobster-seo" in incs[0].title
        assert "biglobster-seo" in incs[0].handoff

    def test_workspace_drift_names_its_path_and_realerts_on_a_new_head(self, tmp_path):
        p = tmp_path / "checkout-drift.jsonl"
        line = ('{"ts":"2026-12-28T00:00:00Z","checkout":"biglobster/biglobster",'
                '"path":"/opt/data/profiles/biglobster/workspace/biglobster",'
                '"ahead":1,"behind":935,"head":"%s","reason":"r"}\n')
        p.write_text(line % "aaa" + line % "bbb", encoding="utf-8")
        first, second = checkout_drift_incidents(path=p)
        assert "/opt/data/profiles/biglobster/workspace/biglobster" in first.handoff
        assert "behind: 935" in first.detail
        assert first.id != second.id

    def test_malformed_lines_are_skipped(self, tmp_path):
        p = tmp_path / "checkout-drift.jsonl"
        p.write_text("not json\n\n", encoding="utf-8")
        assert checkout_drift_incidents(path=p) == []

    def test_checkout_drift_incident_flows_through_sweep(self, tmp_path):
        cd = [Incident(id="checkout-drift:biglobster-seo:4", kind="checkout_drift",
                       title="Site checkout 'biglobster-seo' diverged and stopped pulling",
                       detail="ahead: 4", handoff="inspect biglobster-seo before resetting")]
        out = sweep(jobs=[_ok_job()], langfuse=[], judge_liveness=[], checkout_drift=cd,
                   state_path=tmp_path / "s.json")
        assert "biglobster-seo" in out


class TestProfileStores:
    """Stage 3 step 0d: a job in a profile's own store is watched too.

    The sweep used to read the default store only, so a job moved into its
    profile's store would fail, stall or drift without a word in thread 1904.
    Default-store ids must stay exactly as they were: ``incidents/state.json``
    holds them as ``seen``, and changing them would re-alert every open one.
    """

    @staticmethod
    def _satellite(job):
        from incidents.sweep import _STORE_PROFILE_KEY
        return {**job, _STORE_PROFILE_KEY: "grow-shop"}

    def test_default_store_ids_are_unchanged(self):
        job = _failed_job(jid="j1", name="finview-cron")
        (inc,) = cron_failure_incidents([job])
        assert inc.id == f"cron:j1:{job['last_run_at']}"
        assert inc.title == "Cron job 'finview-cron' failed (agent error)"
        assert inc.handoff == "cron job id j1"
        stale = _recurring_job(jid="r1", minutes=10, last_run_ago_hours=5)
        (s_inc,) = cron_stale_incidents([stale])
        assert s_inc.id == f"cron-stale:r1:{stale['last_run_at']}"

    def test_profile_store_ids_carry_the_profile(self, tmp_path):
        job = self._satellite(_failed_job(jid="j1", name="shop-sweeper"))
        (inc,) = cron_failure_incidents([job])
        assert inc.id == f"cron:grow-shop/j1:{job['last_run_at']}"
        assert "(profile grow-shop)" in inc.title
        assert "grow-shop" in inc.handoff

        stale = self._satellite(_recurring_job(jid="r1", minutes=10, last_run_ago_hours=5))
        (s_inc,) = cron_stale_incidents([stale])
        assert s_inc.id.startswith("cron-stale:grow-shop/r1:")

        drift = self._satellite({"id": "p1", "name": "writer", "prompt": "live",
                                 "prompt_source": "p.prompt"})
        (tmp_path / "p.prompt").write_text("repo", encoding="utf-8")
        (d_inc,) = prompt_drift_incidents([drift], repo_root=tmp_path)
        assert d_inc.id.startswith("prompt-drift:grow-shop/p1:")

    def test_remediation_never_resolves_a_profile_store_job(self):
        """``remediation`` reads ``cron job id <jid>`` off the handoff and acts on
        the DEFAULT store. It must not resolve a job that lives elsewhere."""
        from remediation.registry import _cron_job_id

        (sat,) = cron_failure_incidents([self._satellite(_failed_job(jid="j1"))])
        (dflt,) = cron_failure_incidents([_failed_job(jid="j1")])
        assert _cron_job_id(sat) is None
        assert _cron_job_id(dflt) == "j1"

    def test_same_id_in_two_stores_gives_two_incidents(self):
        default = _failed_job(jid="j1")
        satellite = self._satellite(default)  # same id, same run time
        ids = {i.id for i in cron_failure_incidents([default, satellite])}
        assert len(ids) == 2

    def test_interrupted_run_points_at_the_profile_cli(self):
        job = self._satellite({
            "id": "j9", "name": "x", "last_status": "interrupted",
            "last_error": "container restart",
            "last_interrupted_at": now_fn().isoformat()})
        (inc,) = cron_failure_incidents([job])
        assert "hermes -p grow-shop cron runs j9" in inc.detail

    def test_a_profile_job_is_judged_in_its_own_timezone(self, monkeypatch, tmp_path):
        """A Madrid rental's 05:35 job, seen by a sweep whose own clock is Bangkok."""
        import cron.jobs as cron_jobs
        import hermes_time
        from hermes_cli import profiles
        from incidents.sweep import load_served_store_jobs

        monkeypatch.setenv("HERMES_TIMEZONE", "Asia/Bangkok")
        hermes_time.reset_cache()
        shop = profiles.get_profile_dir("grow-shop")
        (shop / "cron").mkdir(parents=True, exist_ok=True)
        (shop / "config.yaml").write_text("timezone: Europe/Madrid\n", encoding="utf-8")
        with cron_jobs.use_cron_store(shop):
            cron_jobs.create_job(prompt="s", schedule="35 5 * * *", name="maintenance")
        monkeypatch.setattr(profiles, "profiles_to_serve", lambda multiplex: [
            ("default", cron_jobs.get_hermes_home()), ("grow-shop", shop)])

        (job,) = load_served_store_jobs()
        job["last_run_at"] = "2026-12-26T04:36:00+00:00"  # 05:36 in Madrid
        before = datetime(2026, 12, 27, 3, 0, tzinfo=UTC)  # 10:00 Bangkok, 04:00 Madrid
        assert cron_stale_incidents([job], now=before) == []
        assert len(cron_stale_incidents([job], now=before + timedelta(hours=6))) == 1

        # The job's own zone wins over the profile's.
        pinned = {**job, "timezone": "Asia/Bangkok"}
        assert len(cron_stale_incidents([pinned], now=before)) == 1

    def test_load_served_store_jobs_reads_every_served_store(self, monkeypatch, tmp_path):
        import cron.jobs as cron_jobs
        from hermes_cli.profiles import get_profile_dir
        from incidents.sweep import _STORE_PROFILE_KEY, load_served_store_jobs

        default_job = cron_jobs.create_job(prompt="d", schedule="every 1h", name="default-job")
        shop = get_profile_dir("grow-shop")
        (shop / "cron").mkdir(parents=True, exist_ok=True)
        with cron_jobs.use_cron_store(shop):
            shop_job = cron_jobs.create_job(prompt="s", schedule="every 1h", name="shop-job")
        # A served profile with no store is skipped, and never gets one created.
        empty = get_profile_dir("auditor")
        empty.mkdir(parents=True, exist_ok=True)

        from hermes_cli import profiles
        monkeypatch.setattr(profiles, "profiles_to_serve", lambda multiplex: [
            ("default", cron_jobs.get_hermes_home()), ("grow-shop", shop), ("auditor", empty)])

        jobs = {j["id"]: j for j in load_served_store_jobs()}
        assert _STORE_PROFILE_KEY not in jobs[default_job["id"]]
        assert jobs[shop_job["id"]][_STORE_PROFILE_KEY] == "grow-shop"
        assert not (empty / "cron").exists()

    def test_sweep_reports_a_failure_in_a_profile_store(self, monkeypatch, tmp_path):
        import incidents.sweep as sweep_mod

        job = self._satellite(_failed_job(jid="j1", name="shop-sweeper"))
        monkeypatch.setattr(sweep_mod, "load_served_store_jobs", lambda: [job])
        out = sweep(state_path=tmp_path / "state.json", langfuse=[], blocked=[],
                    checkout_drift=[], deploy_drift=[], judge_liveness=[],
                    dependency_alerts=[], unclean_exits=[])
        assert "shop-sweeper' (profile grow-shop) failed" in out

    def test_remediation_reconcile_sees_default_store_jobs_only(self, monkeypatch, tmp_path):
        import incidents.sweep as sweep_mod

        default = _ok_job(jid="j1")
        satellite = self._satellite(_failed_job(jid="j1"))
        monkeypatch.setattr(sweep_mod, "load_served_store_jobs", lambda: [default, satellite])
        seen = []
        monkeypatch.setattr(sweep_mod, "_reconcile_text",
                            lambda jobs, **_kw: seen.append(jobs) or "")
        sweep(state_path=tmp_path / "state.json", langfuse=[], blocked=[],
              checkout_drift=[], deploy_drift=[], judge_liveness=[],
              dependency_alerts=[], unclean_exits=[], dry_run=True)
        assert seen == [[default]]
