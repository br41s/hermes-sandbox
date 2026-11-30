"""docker/cont-init.d/03-biglobster-config section 8: the BigLobster phone is
reconnected over adb on every boot.

A container restart kills the adb server and phone-harness only reconnects over
mDNS, which does not cross Tailscale, so the phone stays invisible until one
`adb connect` runs at boot.

The section is run for real with sh against a fake ``adb`` (recording its args and
HOME) and a fake ``timeout`` on PATH — macOS has no timeout — so the test checks
what the boot actually does, not the script's wording.
"""

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
INIT = ROOT / "docker" / "cont-init.d" / "03-biglobster-config"
ADDR = "100.98.240.124:5555"


def _section() -> str:
    text = INIT.read_text(encoding="utf-8")
    return text[text.index("# --- 8:") : text.index("\nexit 0")]


def _run(
    tmp_path: Path, *, addr: str | None = None, adb_code: int = 0, with_adb: bool = True
):
    home = tmp_path / "data"
    home.mkdir()
    bindir = tmp_path / "bin"
    bindir.mkdir()
    calls = tmp_path / "adb.calls"
    if with_adb:
        adb = bindir / "adb"
        adb.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' "$*" >> "{calls}"\n'
            f'printf \'HOME=%s\\n\' "$HOME" >> "{calls}"\n'
            f'if [ {adb_code} -eq 0 ]; then echo "connected to $2"; '
            'else echo "error: failed to connect to $2"; fi\n'
            f"exit {adb_code}\n",
            encoding="utf-8",
        )
        adb.chmod(adb.stat().st_mode | stat.S_IEXEC)
    timeout = bindir / "timeout"
    timeout.write_text('#!/bin/sh\nshift\nexec "$@"\n', encoding="utf-8")
    timeout.chmod(timeout.stat().st_mode | stat.S_IEXEC)
    script = tmp_path / "section.sh"
    script.write_text('as_hermes() { "$@"; }\n' + _section(), encoding="utf-8")
    env = dict(os.environ, HERMES_HOME=str(home), PATH=f"{bindir}:/usr/bin:/bin")
    env.pop("HERMES_PHONE_ADB_ADDR", None)
    if addr is not None:
        env["HERMES_PHONE_ADB_ADDR"] = addr
    result = subprocess.run(
        ["sh", str(script)],
        capture_output=True,
        text=True,
        env=env,
        timeout=30,
        check=False,
    )
    lines = calls.read_text(encoding="utf-8").splitlines() if calls.exists() else []
    return result, lines, home


def test_an_unset_address_skips_the_connect(tmp_path):
    result, calls, _ = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert calls == []
    assert "not set" in result.stdout


def test_the_phone_is_connected_once_as_hermes_from_the_volume_home(tmp_path):
    result, calls, home = _run(tmp_path, addr=ADDR)
    assert result.returncode == 0, result.stderr
    assert calls == [f"connect {ADDR}", f"HOME={home}"]
    assert f"Phone adb connect {ADDR}" in result.stdout


def test_a_failing_adb_is_reported_and_does_not_stop_the_boot(tmp_path):
    result, calls, _ = _run(tmp_path, addr=ADDR, adb_code=1)
    assert result.returncode == 0
    assert calls == [f"connect {ADDR}", f"HOME={tmp_path / 'data'}"]
    assert "failed to connect" in result.stdout


def test_a_malformed_address_is_skipped_without_echoing_it(tmp_path):
    result, calls, _ = _run(tmp_path, addr="1.2.3.4:5555; touch /tmp/x")
    assert result.returncode == 0
    assert calls == []
    assert "malformed" in result.stdout
    assert "1.2.3.4" not in result.stdout
    assert "touch" not in result.stdout


def test_a_missing_adb_binary_is_skipped(tmp_path):
    if shutil.which("adb", path="/usr/bin:/bin"):
        pytest.skip("a real adb lives in /usr/bin or /bin on this host")
    result, calls, _ = _run(tmp_path, addr=ADDR, with_adb=False)
    assert result.returncode == 0
    assert calls == []
    assert "adb not installed" in result.stdout
