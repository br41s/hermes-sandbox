"""Confine a rented tenant's processes to its own profile folder (fork-owned).

Every Hermes profile runs as the same Linux user, so nothing stopped a rented
tenant's ``terminal`` from listing a sibling tenant's profile (2026-12-09). The
terminal boundary here is kernel-enforced with Landlock; the ``file`` tools keep
running inside the shared gateway process and are guarded at the application
level by :func:`file_path_error`.

Outside a tenant run (no ``BL_SITE_URL`` in the run's secret scope, or a home
that is not ``<root>/profiles/<name>``) everything is a no-op.
"""

from __future__ import annotations

import ctypes
import os
import re
import sys
from collections.abc import Mapping
from pathlib import Path

from agent.secret_scope import current_secret_scope, get_secret, is_multiplex_active, load_env_file
from hermes_constants import get_hermes_home

# Landlock syscall numbers. x86_64 and aarch64 share these values.
_LANDLOCK_CREATE_RULESET = 444
_LANDLOCK_ADD_RULE = 445
_LANDLOCK_RESTRICT_SELF = 446
_LANDLOCK_CREATE_RULESET_VERSION = 1
_LANDLOCK_RULE_PATH_BENEATH = 1
_PR_SET_NO_NEW_PRIVS = 38

# Filesystem access rights, in the order the kernel defines them.
_ACCESS_FS_EXECUTE = 1 << 0
_ACCESS_FS_WRITE_FILE = 1 << 1
_ACCESS_FS_READ_FILE = 1 << 2
_ACCESS_FS_READ_DIR = 1 << 3
_ACCESS_FS_REMOVE_DIR = 1 << 4
_ACCESS_FS_REMOVE_FILE = 1 << 5
_ACCESS_FS_MAKE_CHAR = 1 << 6
_ACCESS_FS_MAKE_DIR = 1 << 7
_ACCESS_FS_MAKE_REG = 1 << 8
_ACCESS_FS_MAKE_SOCK = 1 << 9
_ACCESS_FS_MAKE_FIFO = 1 << 10
_ACCESS_FS_MAKE_BLOCK = 1 << 11
_ACCESS_FS_MAKE_SYM = 1 << 12
_ACCESS_FS_REFER = 1 << 13      # ABI >= 2
_ACCESS_FS_TRUNCATE = 1 << 14   # ABI >= 3
_ACCESS_FS_IOCTL_DEV = 1 << 15  # ABI >= 5

_SCOPE_ABSTRACT_UNIX_SOCKET = 1 << 0
_SCOPE_SIGNAL = 1 << 1

# Read-only (plus execute) system roots every agent command needs.
_READ_ONLY_ROOTS = (
    "/usr", "/bin", "/sbin", "/lib", "/lib32", "/lib64", "/etc",
    "/opt/hermes", "/proc", "/sys",
)
# Device files a command needs, one rule each: never the whole /dev, whose /dev/shm and
# /dev/mqueue are shared and writable across every process of the container.
_DEV_FILES = ("/dev/null", "/dev/zero", "/dev/full", "/dev/random", "/dev/urandom", "/dev/tty", "/dev/ptmx")
_DEV_PTS = "/dev/pts"
# Rights a rule on a regular or device file may carry (READ_DIR on a file is EINVAL).
_FILE_RIGHTS = (1 << 0) | (1 << 1) | (1 << 2) | (1 << 14) | (1 << 15)

_ACCESS_READ_EXEC = _ACCESS_FS_EXECUTE | _ACCESS_FS_READ_FILE | _ACCESS_FS_READ_DIR
_ACCESS_DEV = _ACCESS_FS_READ_FILE | _ACCESS_FS_WRITE_FILE | _ACCESS_FS_READ_DIR


class TenantSandboxUnavailable(RuntimeError):
    """Raised when a tenant run cannot be confined (fail closed, never spawn unconfined)."""


class _RulesetAttr(ctypes.Structure):
    _fields_ = [
        ("handled_access_fs", ctypes.c_uint64),
        ("handled_access_net", ctypes.c_uint64),
        ("scoped", ctypes.c_uint64),
    ]


class _PathBeneathAttr(ctypes.Structure):
    # The kernel struct is packed (12 bytes). Python 3.14 warns on every launch unless the
    # layout that _pack_ implies is named; "ms" is the one it already used (ignored < 3.14).
    _layout_ = "ms"
    _pack_ = 1
    _fields_ = [
        ("allowed_access", ctypes.c_uint64),
        ("parent_fd", ctypes.c_int32),
    ]


# Names of profiles ever seen as tenants, one per line, in the Hermes root: outside every
# profile home, so a sandboxed tenant cannot edit it. A tenant can rewrite its own .env (the
# sandbox grants its home read+write), so BL_SITE_URL alone would let a prompt-injected run
# drop the line and run unconfined from then on. Once registered, always confined.
TENANT_REGISTRY = "tenant_profiles"


def _registered(root: Path) -> set[str]:
    try:
        text = (root / TENANT_REGISTRY).read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        return set()
    return {line.strip() for line in text.splitlines() if line.strip()}


def _register(root: Path, name: str) -> None:
    with open(root / TENANT_REGISTRY, "a", encoding="utf-8") as fh:
        fh.write(name + "\n")


def get_env_value(key: str) -> str | None:
    """``hermes_cli.config.get_env_value`` without importing it: that module needs ``ruamel``,
    and ``agent.file_safety`` (imported by ``hermes_cli.profiles``) must stay importable with
    no site-packages for ``hermes pm repair`` (tests/hermes_cli/test_early_recovery.py)."""
    val = get_secret(key)
    return load_env_file(Path(get_hermes_home()) / ".env").get(key) if val is None else val


def _site_url_in_scope() -> str | None:
    scope = current_secret_scope()
    if scope is not None:
        return scope.get("BL_SITE_URL")
    if is_multiplex_active():
        # Gateway code outside any profile turn: get_env_value would raise UnscopedSecretError
        # and break every profile's terminal. Not a tenant run by itself.
        return None
    return get_env_value("BL_SITE_URL")


def tenant_home() -> Path | None:
    """Realpath of the current profile home in a tenant run, else None.

    A tenant run is a named profile (``<root>/profiles/<name>``) that is in the registry, or
    whose installed secret scope has ``BL_SITE_URL`` (it is then registered for good). No
    catch-all: an error must fail the spawn or the file operation (closed), never read as
    "not a tenant" and run unconfined."""
    home = Path(os.path.realpath(get_hermes_home()))
    if home.parent.name != "profiles":
        return None
    root = home.parent.parent
    if home.name in _registered(root):
        return home
    if not _site_url_in_scope():
        return None
    _register(root, home.name)
    return home


def tenant_tmp(home: Path) -> Path:
    """``<home>/tmp``, created 0700 if missing."""
    tmp = home / "tmp"
    tmp.mkdir(mode=0o700, parents=True, exist_ok=True)
    return tmp


def landlock_abi() -> int:
    """Landlock ABI version, or 0 when unavailable or not Linux. Never raises."""
    if sys.platform != "linux":
        return 0
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        result = libc.syscall(
            _LANDLOCK_CREATE_RULESET, 0, 0, _LANDLOCK_CREATE_RULESET_VERSION)
        return int(result) if result > 0 else 0
    except (OSError, AttributeError):  # no libc handle, or a libc without syscall()
        return 0


def wrap_argv(argv: list[str]) -> list[str]:
    """Identity outside a tenant run; in one, the Landlock launcher argv.

    The launcher sets ``TMPDIR`` itself, so callers keep their environment untouched."""
    home = tenant_home()
    if home is None:
        return argv
    if landlock_abi() < 1:
        raise TenantSandboxUnavailable(
            f"Landlock is unavailable, so the terminal is disabled for rented "
            f"profiles without it (profile home: {home}).")
    tmp = tenant_tmp(home)
    return [
        sys.executable, "-m", "hermes_cli.fork_ext.tenant_sandbox",
        "--rw", str(home), "--tmp", str(tmp), "--", *argv,
    ]


def file_path_error(path: str) -> str | None:
    """None outside a tenant run or when path is inside the tenant home; else the denial."""
    home = tenant_home()
    if home is None:
        return None
    resolved = os.path.realpath(os.path.expanduser(path))
    try:
        inside = os.path.commonpath([str(home), resolved]) == str(home)
    except ValueError:
        inside = False
    if inside:
        return None
    return (
        "Access denied: this profile may only use files under its own folder "
        f"({home})."
    )


def _handled_access_fs(abi: int) -> int:
    handled = (
        _ACCESS_FS_EXECUTE | _ACCESS_FS_WRITE_FILE | _ACCESS_FS_READ_FILE
        | _ACCESS_FS_READ_DIR | _ACCESS_FS_REMOVE_DIR | _ACCESS_FS_REMOVE_FILE
        | _ACCESS_FS_MAKE_CHAR | _ACCESS_FS_MAKE_DIR | _ACCESS_FS_MAKE_REG
        | _ACCESS_FS_MAKE_SOCK | _ACCESS_FS_MAKE_FIFO | _ACCESS_FS_MAKE_BLOCK
        | _ACCESS_FS_MAKE_SYM)
    if abi >= 2:
        handled |= _ACCESS_FS_REFER
    if abi >= 3:
        handled |= _ACCESS_FS_TRUNCATE
    if abi >= 5:
        handled |= _ACCESS_FS_IOCTL_DEV
    return handled


def _ruleset_size(abi: int) -> int:
    if abi >= 6:
        return 24
    if abi >= 4:
        return 16
    return 8


def _read_only_roots() -> list[str]:
    candidates = [
        *_READ_ONLY_ROOTS,
        sys.prefix,
        sys.base_prefix,
        os.path.dirname(os.path.realpath(sys.executable)),
        *_path_venv_roots(os.environ.get("PATH", "")),
    ]
    return _unique_realpaths(candidates)


def _path_venv_roots(path: str) -> list[str]:
    """Virtualenvs whose ``bin`` dir is on *path*, the command's PATH.

    ``pm.environments.activate_dependencies`` puts Hermes's dependency venv (under
    ``<root>/installs/``) first on the gateway's PATH, so a bare ``python3`` in a tenant's
    terminal is that venv's interpreter, which reads ``<venv>/pyvenv.cfg`` before anything
    else; without this every one died with ``init_import_site`` (2026-12-19). Only a dir
    holding ``pyvenv.cfg`` qualifies, and PATH here is the gateway's, not the tenant's."""
    roots = []
    for entry in path.split(os.pathsep):
        entry = entry.rstrip("/")
        if os.path.basename(entry) == "bin":
            venv = os.path.dirname(entry)
            if os.path.isfile(os.path.join(venv, "pyvenv.cfg")):
                roots.append(venv)
    return roots


def _unique_realpaths(paths: list[str]) -> list[str]:
    seen: dict[str, None] = {}
    for path in paths:
        if not path:
            continue
        real = os.path.realpath(path)
        if real not in seen:
            seen[real] = None
    return list(seen)


def _add_rule(libc, ruleset_fd: int, path: str, access: int, handled: int) -> None:
    """Add one PATH_BENEATH rule; any failure is fatal for the caller."""
    access &= handled
    if not access:
        return
    parent_fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        attr = _PathBeneathAttr(allowed_access=access, parent_fd=parent_fd)
        if libc.syscall(
            _LANDLOCK_ADD_RULE, ruleset_fd, _LANDLOCK_RULE_PATH_BENEATH,
            ctypes.byref(attr), 0
        ) != 0:
            raise OSError(ctypes.get_errno(), f"landlock_add_rule({path})")
    finally:
        os.close(parent_fd)


def _apply_landlock(abi: int, rw_roots: list[str]) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    handled = _handled_access_fs(abi)
    scoped = (_SCOPE_ABSTRACT_UNIX_SOCKET | _SCOPE_SIGNAL) if abi >= 6 else 0
    attr = _RulesetAttr(
        handled_access_fs=handled, handled_access_net=0, scoped=scoped)
    ruleset_fd = libc.syscall(
        _LANDLOCK_CREATE_RULESET, ctypes.byref(attr), _ruleset_size(abi), 0)
    if ruleset_fd < 0:
        raise OSError(ctypes.get_errno(), "landlock_create_ruleset")
    try:
        for root in _read_only_roots():
            if os.path.exists(root):
                _add_rule(libc, ruleset_fd, root, _ACCESS_READ_EXEC, handled)
        dev_access = _ACCESS_DEV | (_ACCESS_FS_IOCTL_DEV if abi >= 5 else 0)
        for dev in _DEV_FILES:
            if os.path.exists(dev):
                _add_rule(libc, ruleset_fd, dev, dev_access & _FILE_RIGHTS, handled)
        if os.path.isdir(_DEV_PTS):
            _add_rule(libc, ruleset_fd, _DEV_PTS, dev_access, handled)
        for root in _unique_realpaths(rw_roots):
            if os.path.exists(root):
                _add_rule(libc, ruleset_fd, root, handled, handled)
        if libc.prctl(_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "prctl(PR_SET_NO_NEW_PRIVS)")
        if libc.syscall(_LANDLOCK_RESTRICT_SELF, ruleset_fd, 0) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(ruleset_fd)


def _parse_args(argv: list[str]) -> tuple[list[str], str | None, list[str]]:
    """``--rw DIR`` (repeatable), ``--tmp DIR`` (read-write and exported as TMPDIR), ``--`` command."""
    if "--" not in argv:
        raise ValueError("missing '--' before the command")
    split = argv.index("--")
    head, command = argv[:split], argv[split + 1:]
    rw_roots: list[str] = []
    tmp: str | None = None
    i = 0
    while i < len(head):
        if head[i] in ("--rw", "--tmp") and i + 1 < len(head):
            rw_roots.append(head[i + 1])
            if head[i] == "--tmp":
                tmp = head[i + 1]
            i += 2
        else:
            raise ValueError(f"unexpected argument: {head[i]!r}")
    if not command:
        raise ValueError("no command given")
    return rw_roots, tmp, command


# A variable that holds a credential, by a whole word of its name, or by a URL with a login in it.
_SECRET_NAME = re.compile(
    r"(?:^|_)(?:SECRET|TOKEN|PASSWORD|PASSWD|PASS|PASSPHRASE|KEY|KEYS|B64|CREDENTIALS?|PAT|DSN)(?:_|$)", re.IGNORECASE)
_URL_LOGIN = re.compile(r"://[^/\s:@]*:[^/\s@]+@")
# Hermes sets these per session, for the command itself.
_SESSION_NAMES = frozenset({"HERMES_SESSION_KEY", "HERMES_RPC_TOKEN"})


def inherited_secrets(environ: Mapping[str, str], own: Mapping[str, str]) -> list[str]:
    """Names of the credentials in *environ* that are not the tenant's *own* (its ``.env``).

    The gateway's process env is the whole service env, and the terminal's scrubbers remove only
    the names they list: on 2026-12-26 a rental's command held ``BL_OPS_RUNNER_SECRET``,
    ``BL_RENTAL_WEBHOOK_SECRET`` and ``BL_SITES_TURNSTILE_SECRET``. So this keeps what is the
    tenant's instead of listing what is ours. Values are compared, not names: a tenant can write
    any name into its own ``.env``."""
    return [name for name, value in environ.items()
            if value and name not in _SESSION_NAMES and own.get(name) != value
            and (_SECRET_NAME.search(name) or _URL_LOGIN.search(value))]


def main(argv: list[str] | None = None) -> int:
    """Apply the ruleset, then exec the command; any failure exits 126 without exec."""
    args = list(sys.argv[1:] if argv is None else argv)
    try:
        rw_roots, tmp, command = _parse_args(args)
        abi = landlock_abi()
        if abi < 1:
            raise OSError("Landlock is not available")
        for name in inherited_secrets(os.environ, load_env_file(Path(rw_roots[0]) / ".env") if rw_roots else {}):
            del os.environ[name]
        _apply_landlock(abi, rw_roots)
    except (OSError, ValueError) as exc:
        print(f"tenant_sandbox: {exc}", file=sys.stderr)
        return 126
    if tmp:
        os.environ["TMPDIR"] = tmp
    try:
        os.execvp(command[0], command)
    except OSError as exc:
        print(f"tenant_sandbox: cannot exec {command[0]!r}: {exc}", file=sys.stderr)
        return 126
    return 126


if __name__ == "__main__":
    sys.exit(main())
