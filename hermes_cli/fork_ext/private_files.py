"""Where a job's ``.prompt`` file is read from: our private checkout first, this repo second.

BigLobster's shared prompts and guides have a private repo of their own, checked out at
``<hermes root>/privado`` (``HERMES_PRIVATE_DIR`` moves it). It sits outside every profile home, so a rented agent's sandbox can neither read nor
list it (``tenant_sandbox``); in ``/opt/hermes`` it could. Paths inside are the ones the
jobs already record as ``prompt_source``, so nothing in a job changes with the move.
Without a checkout, or for a file it lacks, the repo's own copy is used as before.
"""

import os
from pathlib import Path

PRIVATE_DIR_ENV = "HERMES_PRIVATE_DIR"
PRIVATE_DIR_NAME = "privado"


def private_root() -> Path:
    override = os.environ.get(PRIVATE_DIR_ENV, "").strip()
    if override:
        return Path(override)
    from hermes_constants import get_default_hermes_root

    return get_default_hermes_root() / PRIVATE_DIR_NAME


def source_path(source: str, repo_root: Path) -> Path:
    """The file a repo-relative ``source`` names; it may not exist (the caller reads it)."""
    private = private_root()
    path = private / source
    if path.is_file() and path.resolve().is_relative_to(private.resolve()):
        return path
    return Path(repo_root) / source
