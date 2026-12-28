"""docker/stage2-hook.sh ``tree_has_non_hermes_owner``: the walk that decides whether the boot
repairs a tree's ownership. A false "clean" skips the repair, and ``hermes`` then cannot write there.

The function is run for real. A file cannot be given to another user without root, so a file named
``foreign`` stands for one that hermes does not own.
"""

import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[1] / "docker" / "stage2-hook.sh"
OWNER_TEST = r"\( ! -user hermes -o ! -group hermes \)"


def _has_foreign(tree: Path) -> bool:
    lines = HOOK.read_text(encoding="utf-8").splitlines()
    start = lines.index("tree_has_non_hermes_owner() {")
    body = "\n".join(lines[start:lines.index("}", start) + 1])
    assert body.count(OWNER_TEST) == 2          # the shallow walk and the deep one ask the same thing
    script = body.replace(OWNER_TEST, "-name foreign") + '\ntree_has_non_hermes_owner "$1"\n'
    ran = subprocess.run(["sh", "-c", script, "sh", str(tree)], capture_output=True, text=True, timeout=30, check=False)
    assert ran.returncode in {0, 1}, ran.stderr
    return ran.returncode == 0


def _tree(root: Path) -> Path:
    """40 directories at the depth where the walk splits: more than one batch for each of its 8 workers."""
    for n in range(40):
        deep = root / f"a{n % 4}" / "b" / f"c {n}" / "d"
        deep.mkdir(parents=True)
        (deep / "ours").touch()
    return root


@pytest.mark.parametrize("where", [
    "foreign",                      # depth 1
    "a0/b/foreign",                 # depth 3, the last level of the shallow walk
    "a0/b/c 0/foreign",             # depth 4, the first level of the deep one
    "a3/b/c 39/d/foreign",          # deeper, in the last directory, whose name has a space
])
def test_a_file_hermes_does_not_own_is_found_at_any_depth(tmp_path, where):
    tree = _tree(tmp_path)
    (tree / where).touch()
    assert _has_foreign(tree)


def test_a_tree_hermes_owns_is_clean(tmp_path):
    assert not _has_foreign(_tree(tmp_path))


def test_a_tree_too_shallow_to_split_is_clean(tmp_path):
    assert not _has_foreign(tmp_path)
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "ours").touch()
    assert not _has_foreign(tmp_path)
