"""Where a job's ``.prompt`` file is read from: our private checkout first, this repo second.

BigLobster's prompts and guides live in a private repo of their own (br41s/hermes-privado), checked out at
``<hermes root>/privado`` (``HERMES_PRIVATE_DIR`` moves it). It sits outside every profile home, so a rented agent's sandbox can neither read nor
list it (``tenant_sandbox``); in ``/opt/hermes`` it could. Paths inside are the ones the
jobs already record as ``prompt_source``, so nothing in a job changes with the move.
Without a checkout, or for a file it lacks, the repo's own copy is used as before.

Boot brings the checkout up to date (``03-biglobster-config``), and so can
``python -m hermes_cli.fork_ext.private_files`` between deploys, run as ``hermes``. It is a
download of ``main``, not a git clone: nothing in it is ever run, and no credential stays on
disk. A failed download leaves the previous checkout in place.
"""

import io
import os
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

ARCHIVE_URL = "https://api.github.com/repos/br41s/hermes-privado/tarball/main"
MAX_ARCHIVE = 20 * 1024 * 1024
PRIVATE_DIR_ENV = "HERMES_PRIVATE_DIR"
PRIVATE_DIR_NAME = "privado"


def private_root() -> Path:
    override = os.environ.get(PRIVATE_DIR_ENV, "").strip()
    if override:
        return Path(override)
    from hermes_constants import get_default_hermes_root

    return get_default_hermes_root() / PRIVATE_DIR_NAME


def source_path(source: str, repo_root: Path) -> Path:
    """The file a repo-relative ``source`` names; it may not exist (the caller reads it).

    Some jobs recorded the absolute path of the repo's own copy: that names the same file.
    """
    if Path(source).is_absolute() and Path(source).is_relative_to(repo_root):
        source = str(Path(source).relative_to(repo_root))
    private = private_root()
    path = private / source
    if path.is_file() and path.resolve().is_relative_to(private.resolve()):
        return path
    return Path(repo_root) / source


def _download(token: str, timeout: float) -> bytes:
    request = urllib.request.Request(ARCHIVE_URL, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "hermes-privado/1"})
    # Unredirected: GitHub sends the download to another host, which must not get the token.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(request, timeout=timeout) as resp:
        data = resp.read(MAX_ARCHIVE + 1)
    if len(data) > MAX_ARCHIVE:
        raise ValueError(f"the archive is over {MAX_ARCHIVE} bytes")
    return data


def _unpack(data: bytes, into: Path) -> Path:
    """The archive's single top folder (``<owner>-<repo>-<sha>``), unpacked under ``into``."""
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
        archive.extractall(into, filter="data")
    tops = list(into.iterdir())
    if len(tops) != 1 or not any(tops[0].rglob("*.prompt")):
        raise ValueError("the archive holds no prompts")
    return tops[0]


def refresh(token: str, *, timeout: float = 30) -> str:
    """Replace the checkout with ``main`` and return its short commit. Raises, changing nothing, if it can't."""
    root = private_root()
    root.parent.mkdir(parents=True, exist_ok=True)
    data = _download(token, timeout)
    with tempfile.TemporaryDirectory(prefix=f".{root.name}-", dir=root.parent) as scratch:
        new = _unpack(data, Path(scratch) / "new")
        commit = new.name.rsplit("-", 1)[-1][:9]
        old = Path(scratch) / "old"
        had = root.exists()
        if had:
            root.rename(old)
        try:
            new.rename(root)
        except OSError:
            if had:
                old.rename(root)
            raise
        os.chmod(root, 0o700)
    return commit


def main() -> int:
    token = os.environ.get("GITHUB_TOKEN", "").strip()
    root = private_root()
    kept = "the previous copy stays" if root.is_dir() else "there is no copy: jobs keep the prompt they have"
    if not token:
        print(f"[privado] Warning: no GITHUB_TOKEN; {kept}")
        return 1
    try:
        commit = refresh(token)
    except (OSError, ValueError, tarfile.TarError) as exc:
        print(f"[privado] Warning: could not download the private prompts ({type(exc).__name__}: {exc}); {kept}")
        return 1
    print(f"[privado] Prompts and guides at {commit} in {root}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
