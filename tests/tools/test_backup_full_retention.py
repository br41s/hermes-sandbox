"""ops/backup-full.sh retention: Cloudflare R2 keeps 3 (oldest removed before the upload).

The oldest zip in R2 is deleted BEFORE the upload (make_room prunes to
KEEP-1, never KEEP), the newest zip is then uploaded and verified, and only then
are local zips past the newest LOCAL_KEEP deleted. Nothing local is deleted when
the R2 copy does not verify.

Hermetic: a fake rclone backed by a directory stands in for R2.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKUP_FULL = REPO_ROOT / "ops" / "backup-full.sh"
BASH = shutil.which("bash")

FAKE_RCLONE = r'''#!PYTHON
import filecmp, fnmatch, os, shutil, sys
remote = os.environ["FAKE_REMOTE"]
args = list(sys.argv[1:])
if args[:1] == ["--config"]:
    args = args[2:]
with open(os.environ["FAKE_RCLONE_LOG"], "a") as log:
    log.write(" ".join(args) + "\n")

def opt(name):
    return args[args.index(name) + 1]

cmd = args[0]
if cmd == "copy":
    dest = os.path.join(remote, os.path.basename(args[1]))
    if os.environ.get("FAKE_COPY_FAIL"):
        sys.exit(1)
    if os.path.exists(dest) and not filecmp.cmp(args[1], dest, shallow=False):
        sys.exit(1)  # --immutable: never overwrite a differing file
    shutil.copy2(args[1], dest)
elif cmd == "check":
    name = opt("--include").lstrip("/")
    src, dst = os.path.join(args[1], name), os.path.join(remote, name)
    if os.environ.get("FAKE_CHECK_FAIL"):
        sys.exit(1)
    sys.exit(0 if os.path.exists(dst) and filecmp.cmp(src, dst, shallow=False) else 1)
elif cmd == "lsf":
    if os.environ.get("FAKE_LSF_FAIL"):
        sys.exit(1)
    pattern = opt("--include") if "--include" in args else None
    for name in sorted(os.listdir(remote)):
        if pattern is None or fnmatch.fnmatch("/" + name, pattern):
            print(name)
elif cmd == "deletefile":
    if os.environ.get("FAKE_DELETE_FAIL"):
        sys.exit(1)
    os.remove(os.path.join(remote, os.path.basename(args[1])))
'''

FAKE_SLIM = r'''#!PYTHON
import os, sys
sys.exit(1 if os.environ.get("FAKE_SLIM_FAIL") else 0)
'''


FAKE_AGE = r'''#!PYTHON
import os, sys
if os.environ.get("FAKE_AGE_FAIL"):
    sys.exit(1)
flag, recipient, out, dest, src = sys.argv[1:]
assert (flag, out) == ("-R", "-o") and open(recipient).read()
with open(src, "rb") as fin, open(dest, "xb") as fout:
    fout.write(b"sealed:" + fin.read())
'''


def _bash_major() -> int:
    if BASH is None:
        return 0
    out = subprocess.run([BASH, "-c", 'echo "${BASH_VERSINFO[0]}"'],
                         capture_output=True, text=True, check=False).stdout.strip()
    return int(out or 0)


pytestmark = pytest.mark.skipif(_bash_major() < 4, reason="backup-full.sh uses mapfile (bash >= 4)")


def _exe(path: Path, body: str) -> Path:
    path.write_text(body.replace("#!PYTHON", f"#!{sys.executable}"))
    path.chmod(0o755)
    return path


def _setup(tmp_path: Path, old: dict[str, bytes], in_r2: dict[str, bytes]):
    """Local `old` zips (oldest first) and R2 contents; returns (env, outdir, remote)."""
    outdir, remote = tmp_path / "backups", tmp_path / "remote"
    outdir.mkdir()
    remote.mkdir()
    for i, (name, data) in enumerate(old.items()):
        p = outdir / name
        p.write_bytes(data)
        os.utime(p, (1_000_000 + i, 1_000_000 + i))  # ls -1t order: later = newer
    for name, data in in_r2.items():
        (remote / name).write_bytes(data)
    hermes = _exe(tmp_path / "hermes", '#!/bin/sh\necho "$*" >"$HERMES_ARGV"\necho new >"$3"\n')
    slim = _exe(tmp_path / "backup_slim.py", FAKE_SLIM)
    rclone = _exe(tmp_path / "rclone", FAKE_RCLONE)
    conf = tmp_path / "rclone.conf"
    conf.write_text("[hermesr2]\ntype = s3\n")
    env = {
        **os.environ,
        "BACKUP_HERMES": str(hermes),
        "BACKUP_PYTHON": sys.executable,
        "BACKUP_SLIM": str(slim),
        "BACKUP_HERMES_HOME": str(tmp_path),
        "BACKUP_OUTDIR": str(outdir),
        "BACKUP_RCLONE": str(rclone),
        "BACKUP_AGE": str(_exe(tmp_path / "age", FAKE_AGE)),
        "BACKUP_RCLONE_CONF": str(conf),
        "FAKE_REMOTE": str(remote),
        "FAKE_RCLONE_LOG": str(tmp_path / "rclone.log"),
        "HERMES_ARGV": str(tmp_path / "hermes.argv"),
    }
    return env, outdir, remote


def _run(env):
    return subprocess.run([BASH, str(BACKUP_FULL)], env=env, capture_output=True, text=True, check=False)


def _local(outdir: Path) -> list[str]:
    return sorted(p.name for p in outdir.glob("hermes-backup-*.zip"))


def _log(tmp_path: Path) -> list[str]:
    return (tmp_path / "rclone.log").read_text().splitlines()


def _new_zip(outdir: Path) -> str:
    return next(n for n in _local(outdir) if n not in OLD)


OLD = {
    "hermes-backup-20261018-130038.zip": b"a",
    "hermes-backup-20261019-130038.zip": b"b",
    "hermes-backup-20261020-130046.zip": b"c",
}
SEALED = {f"{name}.age": data for name, data in OLD.items()}  # the same nights, as R2 holds them


def test_hermes_backup_runs_without_its_own_prune(tmp_path: Path) -> None:
    env, _, _ = _setup(tmp_path, {}, {})
    assert _run(env).returncode == 0
    assert "--keep 0" in Path(env["HERMES_ARGV"]).read_text()


def test_remote_keeps_three_and_the_oldest_goes_before_the_upload(tmp_path: Path) -> None:
    env, outdir, remote = _setup(tmp_path, OLD, SEALED)
    proc = _run(env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert proc.stdout == ""  # silent on full success
    new = _new_zip(outdir)
    in_r2 = sorted(p.name for p in remote.iterdir())
    assert len(in_r2) == 3
    assert in_r2 == ["hermes-backup-20261019-130038.zip.age",
                     "hermes-backup-20261020-130046.zip.age", new + ".age"]
    # Retention: the newest is verified, so local keeps only LOCAL_KEEP.
    assert len(_local(outdir)) == 2
    # Order: the delete precedes the upload.
    log = _log(tmp_path)
    delete_at = next(i for i, line in enumerate(log) if line.startswith("deletefile "))
    copy_at = next(i for i, line in enumerate(log) if line.startswith("copy "))
    assert delete_at < copy_at
    assert log[delete_at] == ("deletefile hermesr2:biglobster-backups/HermesBackups/"
                              "hermes-backup-20261018-130038.zip.age")


def test_remote_with_seven_old_zips_ends_with_three(tmp_path: Path) -> None:
    seven = {f"hermes-backup-202610{d:02d}-130000.zip.age": b"x" for d in range(1, 8)}
    env, outdir, remote = _setup(tmp_path, OLD, seven)
    proc = _run(env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    in_r2 = sorted(p.name for p in remote.iterdir())
    assert len(in_r2) == 3
    assert in_r2 == ["hermes-backup-20261006-130000.zip.age",
                     "hermes-backup-20261007-130000.zip.age", _new_zip(outdir) + ".age"]


def test_failed_upload_keeps_two_in_remote_and_every_local_zip(tmp_path: Path) -> None:
    env, outdir, remote = _setup(tmp_path, OLD, SEALED)
    env["FAKE_COPY_FAIL"] = "1"
    proc = _run(env)
    assert proc.returncode == 1
    assert "OFF-HOST SYNC FAILED" in proc.stdout
    assert sorted(p.name for p in remote.iterdir()) == [
        "hermes-backup-20261019-130038.zip.age", "hermes-backup-20261020-130046.zip.age"]
    assert len(_local(outdir)) == 4  # three old + tonight's, none deleted


def test_three_failed_uploads_never_take_remote_below_two(tmp_path: Path) -> None:
    env, _, remote = _setup(tmp_path, OLD, SEALED)
    env["FAKE_COPY_FAIL"] = "1"
    for _ in range(3):
        assert _run(env).returncode == 1
    assert sorted(p.name for p in remote.iterdir()) == [
        "hermes-backup-20261019-130038.zip.age", "hermes-backup-20261020-130046.zip.age"]


def test_slim_failure_alerts_and_uploads_nothing(tmp_path: Path) -> None:
    env, outdir, _ = _setup(tmp_path, OLD, SEALED)
    env["FAKE_SLIM_FAIL"] = "1"
    proc = _run(env)
    assert proc.returncode == 1
    assert "ALERT: Hermes full backup FAILED at" in proc.stdout
    assert not (tmp_path / "rclone.log").exists()  # R2 is never contacted
    assert _local(outdir) == sorted(OLD)  # tonight's zip removed, old ones intact


def test_unverified_remote_copy_alerts_and_deletes_nothing_local(tmp_path: Path) -> None:
    env, outdir, _remote = _setup(tmp_path, OLD, SEALED)
    env["FAKE_CHECK_FAIL"] = "1"
    proc = _run(env)
    assert proc.returncode == 1
    assert "OFF-HOST SYNC FAILED" in proc.stdout
    assert f"R2 copy not verified; kept locally: {_new_zip(outdir)}" in proc.stdout
    assert len(_local(outdir)) == 4


def test_lsf_failure_alerts_but_still_uploads(tmp_path: Path) -> None:
    env, outdir, remote = _setup(tmp_path, OLD, SEALED)
    env["FAKE_LSF_FAIL"] = "1"
    proc = _run(env)
    assert proc.returncode == 1
    assert "OFF-HOST SYNC FAILED" in proc.stdout
    assert (remote / (_new_zip(outdir) + ".age")).read_bytes() == b"sealed:new\n"


def test_oversize_backup_warns(tmp_path: Path) -> None:
    env, _, _ = _setup(tmp_path, OLD, SEALED)
    env["BACKUP_WARN_BYTES"] = "1"
    proc = _run(env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert ("WARN: Hermes backup is" in proc.stdout
            and "MB; three copies get close to the 10 GB that R2 stores for free."
            in proc.stdout)


def test_notes_txt_in_r2_is_never_deleted(tmp_path: Path) -> None:
    env, _outdir, remote = _setup(tmp_path, OLD, {**SEALED, "notes.txt": b"keep me"})
    proc = _run(env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert (remote / "notes.txt").read_bytes() == b"keep me"
    assert len([p for p in remote.iterdir() if p.name.startswith("hermes-backup-")]) == 3


def test_only_the_encrypted_zip_reaches_remote_and_no_copy_of_it_stays(tmp_path: Path) -> None:
    env, outdir, remote = _setup(tmp_path, {}, {})
    proc = _run(env)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    new = _new_zip(outdir)
    assert [p.name for p in remote.iterdir()] == [new + ".age"]
    assert (remote / (new + ".age")).read_bytes().startswith(b"sealed:")
    assert (outdir / new).read_bytes() == b"new\n"  # local stays plain
    assert not list(outdir.glob("*.age"))


@pytest.mark.parametrize("broken", [{"FAKE_AGE_FAIL": "1"}, {"BACKUP_RECIPIENT_FILE": "/nonexistent"}])
def test_without_encryption_nothing_is_uploaded_or_removed(tmp_path: Path, broken: dict[str, str]) -> None:
    env, outdir, remote = _setup(tmp_path, OLD, SEALED)
    proc = _run({**env, **broken})
    assert proc.returncode == 1
    assert "OFF-HOST SYNC FAILED" in proc.stdout and "nothing uploaded" in proc.stdout
    assert sorted(p.name for p in remote.iterdir()) == sorted(SEALED)
    assert len(_local(outdir)) == 4


def test_encrypted_zips_rotate_like_the_plain_ones(tmp_path: Path) -> None:
    sealed = {f"{name}.age": data for name, data in OLD.items()}
    env, outdir, remote = _setup(tmp_path, OLD, sealed)
    assert _run(env).returncode == 0
    assert sorted(p.name for p in remote.iterdir()) == [*sorted(sealed)[1:], _new_zip(outdir) + ".age"]


def test_the_committed_key_is_one_public_key_and_nothing_private() -> None:
    text = (REPO_ROOT / "ops" / "backup-recipient.txt").read_text()
    assert len(text.splitlines()) == 1 and text.startswith("age1pq1")
