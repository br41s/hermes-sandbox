"""``incidents/history.json``: a day no sweep saw stays absent, and a sweep never destroys a day."""
import json
import sqlite3
from datetime import UTC, datetime, timedelta

from incidents import history
from incidents.common import Incident
from incidents import site_probes
from incidents.site_probes import due_probes, probed_hosts
from incidents.sweep import sweep

NOW = datetime(2026, 12, 26, 12, 0, tzinfo=UTC)


def _file(tmp_path):
    return tmp_path / "incidents" / history.FILENAME


def _days(tmp_path):
    return json.loads(_file(tmp_path).read_text(encoding="utf-8"))["days"]


def _ledger(folder, runs):
    (folder / "cron").mkdir(parents=True, exist_ok=True)
    (folder / "cron" / "jobs.json").write_text('{"jobs": []}', encoding="utf-8")
    db = folder / "cron" / "executions.db"
    db.unlink(missing_ok=True)
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE executions (job_id, status, claimed_at)")
    con.executemany("INSERT INTO executions VALUES (?,?,?)", runs)
    con.commit()
    con.close()


def _down(name="FlyWell"):
    return Incident(id=f"site-down:{name}:2026-12-26", kind="site_down", title=f"{name} is down", detail="", handoff="")


def test_sweeps_of_a_day_add_up(tmp_path):
    keys = [(["main", "team"], {"usage_daily": 1.0}), (["auditor"], None), (["bl-uno"], 401)]
    history.record(_file(tmp_path), NOW, [_down()], keys, {"FlyWell": "flywell.example", "FinView": "finview.example"})
    keys[0] = (["main"], {"usage_daily": 1.5})  # the list of holders changes, the key does not
    history.record(_file(tmp_path), NOW + timedelta(hours=1), [], keys, {"FlyWell": "flywell.example", "FinView": "finview.example"})
    day = _days(tmp_path)["2026-12-26"]
    assert day["sweeps"] == 2 and day["spend"] == {"main": 1.5}
    assert day["sites"] == {"FlyWell": {"checked": 2, "down": 1, "host": "flywell.example"},
                            "FinView": {"checked": 2, "down": 0, "host": "finview.example"}}
    assert day["incidents"]["site-down:FlyWell:2026-12-26"]["sweeps"] == 1


def test_a_job_failing_the_same_way_all_day_is_one_row(tmp_path):
    for hour in range(3):
        failed = Incident(id=f"cron:a:{hour}", kind="cron", title="a failed", detail="", handoff="",
                          repeat_key="cron-repeat:a:2026-12-26:x")
        history.record(_file(tmp_path), NOW + timedelta(hours=hour), [failed])
    (row,) = _days(tmp_path)["2026-12-26"]["incidents"].values()
    assert row["title"] == "a failed" and row["sweeps"] == 3


def test_the_first_sweep_fills_in_the_runs_the_ledgers_hold_and_later_ones_keep_them(tmp_path):
    _ledger(tmp_path, [("a", "completed", "2026-12-20T10:00:00+00:00"), ("a", "failed", "2026-12-26T10:00:00+00:00")])
    history.record(_file(tmp_path), NOW, [])
    assert _days(tmp_path)["2026-12-20"]["runs"] == {"principal": {"a": {"completed": 1}}}
    assert "sweeps" not in _days(tmp_path)["2026-12-20"]  # nobody was watching that day
    _ledger(tmp_path, [("a", "completed", "2026-12-26T10:00:00+00:00")])
    history.record(_file(tmp_path), NOW, [])
    assert _days(tmp_path)["2026-12-20"]["runs"]["principal"] == {"a": {"completed": 1}}


def test_an_unreadable_file_is_kept_aside_and_old_days_go(tmp_path):
    _file(tmp_path).parent.mkdir()
    _file(tmp_path).write_text("{", encoding="utf-8")
    history.record(_file(tmp_path), NOW - timedelta(days=history.KEEP_DAYS + 1), [])
    assert (tmp_path / "incidents" / "history.json.unreadable").read_text(encoding="utf-8") == "{"
    history.record(_file(tmp_path), NOW, [])
    assert list(_days(tmp_path)) == ["2026-12-26"]


def test_a_dry_run_writes_nothing_and_a_sweep_writes_its_day(tmp_path):
    state = tmp_path / "incidents" / "state.json"
    quiet = {name: [] for name in ("jobs", "langfuse", "blocked", "checkout_drift", "deploy_drift", "app_drift", "judge_liveness",
                                   "dependency_alerts", "unclean_exits", "laptop_backup", "volume_backup", "hermes_backup",
                                   "openrouter_budget", "disk_space", "phone_health", "site_backup", "rental_health")}
    sweep(now=NOW, state_path=state, site_down=[_down()], dry_run=True, **quiet)
    assert not _file(tmp_path).exists()
    sweep(now=NOW, state_path=state, site_down=[_down()], **quiet)
    assert _days(tmp_path)["2026-12-26"]["sites"] == {"FlyWell": {"checked": 1, "down": 1}}


def test_a_site_is_only_counted_in_the_hours_it_is_probed():
    probes = (("FinView API", "u", "w"), ("FlyWell", "u", "w"))
    assert [p[0] for p in due_probes(NOW.replace(hour=13), probes)] == ["FlyWell"]
    assert len(due_probes(NOW, probes)) == 2


def test_the_record_ties_a_site_to_its_host_and_probes_nothing_elsewhere(tmp_path, monkeypatch):
    assert probed_hosts(NOW) == {}  # outside the deployment
    monkeypatch.setattr(site_probes, "_BUILD_SHA_FILE", tmp_path / "sha")
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    assert probed_hosts(NOW)["Shoroban"] == "shoroban.com"
