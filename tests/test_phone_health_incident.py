"""Regression lock for the BigLobster phone health signal.

Hermes drives the phone over ``adb`` across Tailscale and nothing else watches
that link: a reboot drops ``adb tcpip 5555``, a flat battery takes the phone
down and a Tailscale blip drops the tunnel, all silently. These tests pin the
offline, blind, low-battery and low-storage briefs and their daily dedup.

Hermetic: a fake ``run`` maps adb argv tuples to ``(rc, text)``; adb is never
spawned and no network is touched.
"""
from datetime import datetime, timedelta, UTC

from incidents.common import Incident
from incidents.phone_health import phone_health_incidents
from incidents.sweep import sweep

ADDR = "100.1.2.3:5555"
NOW = datetime(2026, 12, 4, 12, 0, tzinfo=UTC)

BATTERY_80 = """\
Current Battery Service state:
  AC powered: false
  USB powered: false
  Wireless powered: false
  level: 80
  scale: 100
"""

BATTERY_REAL = """\
Current Battery Service state:
  AC powered: false
  USB powered: false
  Wireless powered: false
  Max charging current: 0
  status: 3
  health: 2
  present: true
  level: 25
  scale: 100
12-04 19:11:29.167  Sending ACTION_BATTERY_CHANGED: level:55, status:3, health:2, ac:false, usb:false, wireless:false
"""

BATTERY_25_USB = BATTERY_REAL.replace("  USB powered: false", "  USB powered: true")

DF_HALF = """\
Filesystem     1K-blocks     Used Available Use% Mounted on
/dev/block/dm-50 115343360 52428800 62914560  50% /data
"""

DF_FULL = """\
Filesystem     1K-blocks     Used Available Use% Mounted on
/dev/block/dm-50  110G  104G  6.0G  95% /data
"""


def _responses(*, state=(0, "device"), battery=(0, BATTERY_80), df=(0, DF_HALF)):
    return {
        ("connect", ADDR): (0, f"connected to {ADDR}"),
        ("-s", ADDR, "get-state"): state,
        ("-s", ADDR, "shell", "dumpsys", "battery"): battery,
        ("-s", ADDR, "shell", "df", "/data"): df,
    }


def _call(responses, *, now=NOW):
    calls = []

    def run(argv):
        calls.append(tuple(argv))
        return responses.get(tuple(argv), (1, f"unexpected: {argv}"))

    return phone_health_incidents(run=run, addr=ADDR, now=now), calls


class TestGates:
    def test_no_addr_is_silent_and_run_is_never_called(self, monkeypatch):
        monkeypatch.delenv("HERMES_PHONE_ADB_ADDR", raising=False)
        calls = []

        def run(argv):
            calls.append(argv)
            return 0, "device"

        assert phone_health_incidents(run=run, in_deployment=True,
                                      now=NOW) == []
        assert calls == []

    def test_outside_the_deployment_with_no_run_is_silent(self):
        assert phone_health_incidents(addr=ADDR, in_deployment=False,
                                      now=NOW) == []


class TestHealthy:
    def test_online_charged_and_roomy_is_silent(self):
        out, calls = _call(_responses())
        assert out == []
        assert ("connect", ADDR) in calls


class TestOffline:
    def test_device_not_found_is_one_offline_incident(self):
        out, _ = _call(_responses(
            state=(1, "error: device '100.1.2.3:5555' not found")))
        assert len(out) == 1
        assert out[0].id == "phone-offline:2026-12-04"
        assert out[0].kind == "phone"
        assert "unreachable over adb" in out[0].title
        assert "error: device" in out[0].title
        assert ADDR in out[0].detail
        assert "adb tcpip 5555" in out[0].detail
        assert "ops/phone.md" in out[0].handoff

    def test_unauthorized_is_offline_and_names_it(self):
        out, _ = _call(_responses(state=(1, "unauthorized")))
        assert len(out) == 1
        assert out[0].id == "phone-offline:2026-12-04"
        assert "unauthorized" in out[0].title

    def test_timeout_is_offline(self):
        out, _ = _call(_responses(state=(124, "timeout")))
        assert len(out) == 1
        assert out[0].id == "phone-offline:2026-12-04"
        assert "timeout" in out[0].title


class TestBlind:
    def test_missing_adb_is_the_blind_incident(self):
        out, _ = _call(_responses(state=(127, "adb not found")))
        assert len(out) == 1
        assert out[0].id == "phone-blind:no-adb:2026-12-04"
        assert out[0].kind == "phone"
        assert "BLIND (adb not found)" in out[0].title


class TestBattery:
    def test_low_and_unplugged_is_one_battery_incident(self):
        out, _ = _call(_responses(battery=(0, BATTERY_REAL)))
        assert len(out) == 1
        assert out[0].id == "phone-battery-low:2026-12-04"
        assert out[0].kind == "phone"
        assert "battery at 25% and not charging" in out[0].title
        assert "USB powered: false" in out[0].detail
        assert "plug the phone into a charger" in out[0].handoff

    def test_low_but_usb_powered_is_silent(self):
        out, _ = _call(_responses(battery=(0, BATTERY_25_USB)))
        assert out == []

    def test_the_dump_line_wins_over_the_history_line(self):
        out, _ = _call(_responses(battery=(0, BATTERY_REAL)))
        assert len(out) == 1
        assert "25%" in out[0].title
        assert "55%" not in out[0].title


class TestStorage:
    def test_nearly_full_data_is_one_storage_incident(self):
        out, _ = _call(_responses(df=(0, DF_FULL)))
        assert len(out) == 1
        assert out[0].id == "phone-storage:2026-12-04"
        assert out[0].kind == "phone"
        assert out[0].title == "BigLobster phone storage 95% full"
        assert "free space on the phone" in out[0].handoff

    def test_roomy_data_is_silent(self):
        out, _ = _call(_responses(df=(0, DF_HALF)))
        assert out == []

    def test_unparseable_df_is_silent(self):
        out, _ = _call(_responses(df=(0, "df: /data: No such file")))
        assert out == []


class TestDedup:
    def test_same_day_ids_match_and_the_next_day_moves(self):
        today, _ = _call(_responses(battery=(0, BATTERY_REAL), df=(0, DF_FULL)))
        again, _ = _call(_responses(battery=(0, BATTERY_REAL), df=(0, DF_FULL)))
        tomorrow, _ = _call(_responses(battery=(0, BATTERY_REAL), df=(0, DF_FULL)),
                            now=NOW + timedelta(days=1))
        assert [i.id for i in today] == [i.id for i in again]
        assert [i.id for i in today] != [i.id for i in tomorrow]


class TestSweepDelivery:
    def test_injected_phone_incident_is_delivered(self, tmp_path):
        inc = Incident(id="phone-offline:2026-12-04", kind="phone",
                       title="BigLobster phone unreachable over adb (offline)",
                       detail="detail", handoff="handoff")
        text = sweep(jobs=[], langfuse=[], blocked=[], checkout_drift=[],
                     deploy_drift=[], app_drift=[], judge_liveness=[],
                     dependency_alerts=[], unclean_exits=[], laptop_backup=[],
                     site_down=[], volume_backup=[], openrouter_budget=[],
                     disk_space=[], phone_health=[inc],
                     state_path=tmp_path / "state.json")
        assert "BigLobster phone unreachable over adb" in text
