"""Tenant-run filesystem confinement (``hermes_cli/fork_ext/tenant_sandbox.py``).

A run is a tenant run when its secret scope has ``BL_SITE_URL`` and its home is
``<root>/profiles/<name>``. Tests patch the module's own references to the two
readers so the gate is deterministic and never touches a real secret scope.
"""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent.file_safety import get_read_block_error, get_write_denied_error
from hermes_cli.fork_ext import tenant_sandbox

REPO_ROOT = Path(__file__).resolve().parents[2]


def _profiles(tmp_path: Path) -> tuple[Path, Path, Path]:
    """``<tmp>/profiles/bl-a`` (tenant home), ``bl-b`` (sibling), ``bl-a2`` (prefix sibling)."""
    root = tmp_path / "profiles"
    home = root / "bl-a"
    sibling = root / "bl-b"
    prefix_sibling = root / "bl-a2"
    for path in (home, sibling, prefix_sibling):
        path.mkdir(parents=True)
    return home, sibling, prefix_sibling


def _make_tenant(monkeypatch, home: Path) -> None:
    monkeypatch.setattr(tenant_sandbox, "get_env_value", lambda key: "https://tenant.example")
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: home)


def _make_non_tenant(monkeypatch, home: Path) -> None:
    monkeypatch.setattr(tenant_sandbox, "get_env_value", lambda key: None)
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: home)


def test_tenant_home_requires_site_url_and_profile_path(tmp_path, monkeypatch):
    home, _sibling, _prefix = _profiles(tmp_path)

    monkeypatch.setattr(tenant_sandbox, "get_env_value", lambda key: None)
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: home)
    assert tenant_sandbox.tenant_home() is None

    # BL_SITE_URL set but the home is the root, not <root>/profiles/<name>.
    monkeypatch.setattr(tenant_sandbox, "get_env_value", lambda key: "https://tenant.example")
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: tmp_path)
    assert tenant_sandbox.tenant_home() is None

    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: home)
    assert tenant_sandbox.tenant_home() == Path(os.path.realpath(home))


def test_file_path_error_confines_to_tenant_home(tmp_path, monkeypatch):
    home, sibling, prefix_sibling = _profiles(tmp_path)
    outside = sibling / "secret"
    outside.write_text("other tenant")

    _make_non_tenant(monkeypatch, home)
    assert tenant_sandbox.file_path_error(str(outside)) is None
    assert tenant_sandbox.file_path_error(str(home / "x")) is None

    _make_tenant(monkeypatch, home)
    assert tenant_sandbox.file_path_error(str(home / "x")) is None
    assert tenant_sandbox.file_path_error(str(home / "tmp" / "y")) is None
    expected_note = (
        "Access denied: this profile may only use files under its own folder "
        f"({Path(os.path.realpath(home))})."
    )
    assert tenant_sandbox.file_path_error(str(outside)) == expected_note
    assert tenant_sandbox.file_path_error(str(home / ".." / "bl-b" / "secret")) == expected_note
    assert tenant_sandbox.file_path_error(str(prefix_sibling / "x")) == expected_note

    link = home / "link"
    os.symlink(sibling, link)
    assert tenant_sandbox.file_path_error(str(link / "secret")) == expected_note


def test_read_and_write_guards_enforce_tenant_home(tmp_path, monkeypatch):
    home, sibling, _prefix = _profiles(tmp_path)
    blocked = sibling / "secret"
    blocked.write_text("other tenant")
    allowed = home / "x"

    _make_non_tenant(monkeypatch, home)
    read_before = get_read_block_error(str(blocked))
    write_before = get_write_denied_error(str(blocked))
    assert read_before is None
    assert write_before is None

    _make_tenant(monkeypatch, home)
    expected = (
        "Access denied: this profile may only use files under its own folder "
        f"({Path(os.path.realpath(home))})."
    )
    assert get_read_block_error(str(blocked)) == expected
    assert get_write_denied_error(str(blocked)) == expected
    # A path that was allowed before stays allowed inside the tenant home.
    assert get_read_block_error(str(allowed)) == read_before
    assert get_write_denied_error(str(allowed)) == write_before



def test_search_results_outside_the_tenant_home_are_filtered(tmp_path, monkeypatch):
    """Upstream v1.1.2 filters search results through ``read_deny_index.read_block_error``, not
    ``get_read_block_error``: a symlink in the tenant's home must not surface a sibling's file names."""
    from agent.read_deny_index import read_block_error
    from tools.builtin.files.result_paths import ResultPaths

    home, sibling, _prefix = _profiles(tmp_path)
    (sibling / "secret").write_text("other tenant")
    (home / "mine").write_text("own")
    (home / "link").symlink_to(sibling)
    monkeypatch.setattr("tools.builtin.files.result_paths._resolve_path_for_task", lambda p, task_id: Path(p))

    _make_non_tenant(monkeypatch, home)  # first: tenant status is sticky once seen
    assert not ResultPaths("task").blocked(str(home / "link" / "secret"))

    _make_tenant(monkeypatch, home)
    assert read_block_error(str(sibling / "secret")) is not None
    paths = ResultPaths("task")
    assert paths.blocked(str(home / "link" / "secret"))
    assert not paths.blocked(str(home / "mine"))

def test_wrap_argv_identity_outside_tenant(tmp_path, monkeypatch):
    home, _sibling, _prefix = _profiles(tmp_path)
    _make_non_tenant(monkeypatch, home)
    argv = ["/bin/echo", "hi"]
    assert tenant_sandbox.wrap_argv(argv) is argv


def test_wrap_argv_uses_launcher_in_tenant(tmp_path, monkeypatch):
    home, _sibling, _prefix = _profiles(tmp_path)
    _make_tenant(monkeypatch, home)
    monkeypatch.setattr(tenant_sandbox, "landlock_abi", lambda: 6)

    argv = ["/bin/echo", "hi"]
    out_argv = tenant_sandbox.wrap_argv(argv)

    tmp = home / "tmp"
    assert out_argv == [
        sys.executable, "-m", "hermes_cli.fork_ext.tenant_sandbox",
        "--rw", str(home), "--tmp", str(tmp), "--", *argv,
    ]
    assert tmp.is_dir()


def test_wrap_argv_fails_closed_without_landlock(tmp_path, monkeypatch):
    home, _sibling, _prefix = _profiles(tmp_path)
    _make_tenant(monkeypatch, home)
    monkeypatch.setattr(tenant_sandbox, "landlock_abi", lambda: 0)

    with pytest.raises(tenant_sandbox.TenantSandboxUnavailable):
        tenant_sandbox.wrap_argv(["/bin/echo", "hi"])


def test_local_run_bash_wraps_its_argv(tmp_path, monkeypatch):
    from terminal_backends import local
    from terminal_backends.local import LocalEnvironment

    seen = []

    def recorder(argv):
        seen.append(list(argv))
        return argv

    monkeypatch.setattr(local, "wrap_argv", recorder)

    environment = LocalEnvironment(cwd=str(tmp_path), timeout=30)
    try:
        result = environment.execute("echo tenant-hook")
    finally:
        environment.cleanup()

    assert result["returncode"] == 0
    assert any("echo tenant-hook" in " ".join(call) for call in seen)


def test_registry_spawn_local_wraps_argv(tmp_path, monkeypatch):
    import terminal_backends.process_registry_env_scope as env_scope
    from terminal_backends.process_registry import ProcessRegistry

    captured = {}

    def fake_spawn_job(self, session, argv, persist_on_release, **popen_kwargs):
        captured["argv"] = list(argv)
        return SimpleNamespace(pid=123456)

    monkeypatch.setattr(env_scope, "wrap_argv", lambda argv: ["tenant-launcher", *argv])
    monkeypatch.setattr(ProcessRegistry, "_spawn_job", fake_spawn_job)
    monkeypatch.setattr(ProcessRegistry, "_track_started", lambda *a, **k: None)

    registry = ProcessRegistry()
    registry.spawn_local("echo tenant-bg", cwd=str(tmp_path))

    assert captured["argv"][0] == "tenant-launcher"
    assert "echo tenant-bg" in " ".join(captured["argv"])


def test_launcher_exports_tmpdir_and_refuses_bad_arguments(monkeypatch, tmp_path):
    seen = {}

    def fake_exec(file, args):
        seen["tmpdir"] = os.environ.get("TMPDIR")
        seen["args"] = args
        raise OSError("stop")

    monkeypatch.setattr(tenant_sandbox, "landlock_abi", lambda: 6)
    monkeypatch.setattr(tenant_sandbox, "_apply_landlock", lambda abi, roots: seen.setdefault("roots", roots))
    monkeypatch.setattr(tenant_sandbox.os, "execvp", fake_exec)
    monkeypatch.delenv("TMPDIR", raising=False)

    code = tenant_sandbox.main(["--rw", str(tmp_path), "--tmp", str(tmp_path / "t"), "--", "echo", "hi"])
    assert code == 126  # exec failed (faked)
    assert seen["roots"] == [str(tmp_path), str(tmp_path / "t")]
    assert seen["tmpdir"] == str(tmp_path / "t")
    assert seen["args"] == ["echo", "hi"]

    # Bad arguments never reach exec.
    seen.clear()
    assert tenant_sandbox.main(["--bogus", "x", "--", "echo"]) == 126
    assert tenant_sandbox.main(["--rw", str(tmp_path)]) == 126
    assert "args" not in seen


def test_only_the_tenants_own_credentials_reach_its_command(monkeypatch, tmp_path):
    # 2026-12-26: a rental's terminal held three of our service secrets.
    (tmp_path / ".env").write_text(
        "BL_SITE_URL=https://client.example\nBL_SITE_PANEL_PASSWORD='own pass'\nBL_OPS_RUNNER_SECRET=guess\n")
    ours = {
        "BL_OPS_RUNNER_SECRET": "ours", "BL_RENTAL_WEBHOOK_SECRET": "ours", "BL_SITES_TURNSTILE_SECRET": "ours",
        "SHORTS_OPENROUTER_API_KEY": "ours", "FLOW_ASSET_KEY": "ours", "GSC_SERVICE_ACCOUNT_B64": "ours",
        "SOME_DATABASE_URL": "postgres://user:pw@db/x"}
    kept = {
        "BL_SITE_PANEL_PASSWORD": "own pass", "BL_SITE_URL": "https://client.example", "HERMES_RPC_TOKEN": "t",
        "HERMES_SESSION_KEY": "k", "HERMES_REDACT_SECRETS": "true", "MONKEY_COUNT": "3", "PATH": os.environ["PATH"]}
    seen = {}

    def fake_exec(file, args):
        seen.update(os.environ)
        raise OSError("stop")

    monkeypatch.setattr(tenant_sandbox, "landlock_abi", lambda: 6)
    monkeypatch.setattr(tenant_sandbox, "_apply_landlock", lambda abi, roots: None)
    monkeypatch.setattr(tenant_sandbox.os, "execvp", fake_exec)
    for name, value in {**ours, **kept}.items():
        monkeypatch.setenv(name, value)

    tenant_sandbox.main(["--rw", str(tmp_path), "--", "env"])
    assert not ours.keys() & seen.keys()
    assert kept.items() <= seen.items()


def test_launcher_never_execs_unconfined_when_landlock_fails(monkeypatch, tmp_path):
    def boom(abi, roots):
        raise OSError("landlock_restrict_self")

    monkeypatch.setattr(tenant_sandbox, "landlock_abi", lambda: 6)
    monkeypatch.setattr(tenant_sandbox, "_apply_landlock", boom)
    monkeypatch.setattr(tenant_sandbox.os, "execvp", lambda *a: pytest.fail("exec'd unconfined"))
    assert tenant_sandbox.main(["--rw", str(tmp_path), "--", "echo", "hi"]) == 126


def test_venvs_on_path_are_read_only_roots(tmp_path, monkeypatch):
    # Hermes's dependency venv lives under <root>/installs/ and leads the gateway's PATH: its
    # python3 must be able to read its own pyvenv.cfg inside the sandbox (2026-12-19).
    venv = tmp_path / "installs" / "env" / "venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text("home = /usr/bin\n")
    plain_bin = tmp_path / "secrets" / "bin"  # a bin dir without pyvenv.cfg is not a venv
    plain_bin.mkdir(parents=True)
    path = os.pathsep.join([str(venv / "bin") + "/", str(plain_bin), "/usr/bin", ""])

    assert tenant_sandbox._path_venv_roots(path) == [str(venv)]
    monkeypatch.setenv("PATH", path)
    roots = tenant_sandbox._read_only_roots()
    assert os.path.realpath(venv) in roots
    assert os.path.realpath(tmp_path / "secrets") not in roots


def test_launcher_import_is_silent_and_struct_packed():
    # The launcher's stderr is the tenant command's: a DeprecationWarning there prefixed
    # every terminal output on Python 3.14 (2026-12-19).
    code = ("import ctypes; from hermes_cli.fork_ext import tenant_sandbox as t; "
            "print(ctypes.sizeof(t._PathBeneathAttr))")
    done = subprocess.run(
        [sys.executable, "-W", "error::DeprecationWarning", "-c", code],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "12"


def _run_launcher(home: Path, script: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "hermes_cli.fork_ext.tenant_sandbox",
         "--rw", str(home), "--", "sh", "-c", script],
        cwd=str(REPO_ROOT), capture_output=True, text=True, timeout=60, check=False,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )


@pytest.mark.platforms("linux")
@pytest.mark.skipif(
    sys.platform != "linux" or tenant_sandbox.landlock_abi() < 1,
    reason="requires Linux Landlock",
)
def test_real_landlock_confines_the_child(tmp_path):
    home, sibling, _prefix = _profiles(tmp_path)
    (sibling / "secret").write_text("other tenant")

    denied = _run_launcher(home, f"cat {sibling / 'secret'}")
    assert denied.returncode != 0

    inside = _run_launcher(home, f"printf hi > {home / 'f'} && cat {home / 'f'}")
    assert inside.returncode == 0
    assert inside.stdout == "hi"

    listing = _run_launcher(home, f"ls {sibling}")
    assert listing.returncode != 0

    system_read = _run_launcher(home, "python3 -c 'print(1)'")
    assert system_read.returncode == 0
    assert system_read.stdout.strip() == "1"

    etc_read = _run_launcher(home, "cat /etc/hostname")
    assert etc_read.returncode == 0

    # /proc is granted read, but another process's secrets are not: environ and mem go
    # through ptrace_may_access, which Landlock denies for any process outside the domain
    # (every ABI). This test process plays the gateway: same uid, unconfined.
    outsider = os.getpid()
    assert _run_launcher(home, f"cat /proc/{outsider}/environ").returncode != 0
    assert _run_launcher(home, "cat /proc/self/status").returncode == 0
    # Signals to processes outside the domain need the ABI-6 scope.
    if tenant_sandbox.landlock_abi() >= 6:
        assert _run_launcher(home, f"kill -0 {outsider}").returncode != 0


@pytest.mark.platforms("macos")
def test_macos_landlock_is_unavailable():
    assert tenant_sandbox.landlock_abi() == 0


def test_tenant_run_is_read_from_the_installed_secret_scope(tmp_path, monkeypatch):
    from agent import secret_scope as ss

    home, _sibling, _prefix = _profiles(tmp_path)
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: home)
    monkeypatch.setattr(tenant_sandbox, "get_env_value", lambda key: pytest.fail("scope must win"))
    token = ss.set_secret_scope({"BL_SITE_URL": "https://tenant.example"}, profile_home=str(home))
    try:
        assert tenant_sandbox.tenant_home() == home
    finally:
        ss.reset_secret_scope(token)
    # A scope without BL_SITE_URL, on a profile never registered as a tenant.
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: _sibling)
    token = ss.set_secret_scope({"OTHER": "x"}, profile_home=str(_sibling))
    try:
        assert tenant_sandbox.tenant_home() is None
    finally:
        ss.reset_secret_scope(token)


def test_unscoped_gateway_code_under_multiplex_is_not_a_tenant_run(tmp_path, monkeypatch):
    # get_env_value raises UnscopedSecretError here; the hook must not, or every
    # profile's terminal breaks (seen in test_local_env_blocklist's snapshot tests).
    from agent import secret_scope as ss

    home, _sibling, _prefix = _profiles(tmp_path)
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: home)
    ss.set_multiplex_active(True)
    try:
        assert tenant_sandbox.tenant_home() is None
        assert tenant_sandbox.wrap_argv(["/bin/echo"]) == ["/bin/echo"]
        assert tenant_sandbox.file_path_error("/etc/hostname") is None
    finally:
        ss.set_multiplex_active(False)


def test_a_tenant_stays_confined_after_dropping_bl_site_url(tmp_path, monkeypatch):
    # The sandbox lets a tenant rewrite its own .env; removing BL_SITE_URL must not
    # unconfine its next run. The registry lives in the Hermes root, outside every home.
    home, sibling, _prefix = _profiles(tmp_path)
    _make_tenant(monkeypatch, home)
    assert tenant_sandbox.tenant_home() == home
    registry = tmp_path / tenant_sandbox.TENANT_REGISTRY
    assert registry.read_text(encoding="utf-8").split() == ["bl-a"]

    _make_non_tenant(monkeypatch, home)
    assert tenant_sandbox.tenant_home() == home
    assert tenant_sandbox.file_path_error(str(sibling / "x")) is not None
    assert registry.read_text(encoding="utf-8").split() == ["bl-a"]  # registered once

    # A profile never seen as a tenant is still free, and the root home never is one.
    _make_non_tenant(monkeypatch, sibling)
    assert tenant_sandbox.tenant_home() is None
    monkeypatch.setattr(tenant_sandbox, "get_hermes_home", lambda: tmp_path)
    assert tenant_sandbox.tenant_home() is None
