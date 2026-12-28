"""docker/bake_bytecode.py: the image reads bytecode for our code instead of compiling it on every start."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from docker import bake_bytecode
from scripts.build.launchers import write_launchers

REPO = Path(__file__).resolve().parents[2]


@pytest.fixture
def image(tmp_path: Path) -> tuple[Path, Path]:
    root, stdlib = tmp_path / "hermes", tmp_path / "stdlib"
    for relative, body in {
        "pkg/__init__.py": "",
        "pkg/main.py": "import tools.one\n\ndef run():\n    print('ran')\n",
        "tools/one.py": "",
        "tools/__init__.py": "",
        "tools/sub/__init__.py": "",
        "tools/node-22/lib/gyp.py": "print 'python 2'\n",
        "skills/demo/run.py": "",
        "plugins/x/node_modules/y.py": "",
    }.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(body, encoding="utf-8")
    (stdlib / "test").mkdir(parents=True)
    (stdlib / "lib.py").write_text("")
    (stdlib / "test/bad.py").write_text("")
    write_launchers(root, {"hermes": "pkg.main:run"}, python=sys.executable, repo=".",
                    site=".", target="linux-x64", bin_dir="libexec")
    return root, stdlib


def _cached(folder: Path) -> set[str]:
    return {path.parent.parent.joinpath(path.name.split(".")[0]).relative_to(folder).as_posix()
            for path in folder.rglob("__pycache__/*.pyc")}


def test_compiles_our_code_and_the_stdlib_and_nothing_else(image):
    root, stdlib = image
    bake_bytecode.bake(root, stdlib)
    assert _cached(root) == {"pkg/__init__", "pkg/main", "tools/__init__", "tools/one", "tools/sub/__init__"}
    assert _cached(stdlib) == {"lib"}


def test_the_launcher_reads_the_baked_bytecode(image):
    root, stdlib = image
    env = {"PATH": os.environ["PATH"], "HOME": str(root), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONVERBOSE": "1"}

    def compiled_from_source() -> bool:
        ran = subprocess.run([str(root / "libexec/hermes")], env=env, capture_output=True, text=True, check=True)
        assert ran.stdout.strip() == "ran"
        origins = [line for line in ran.stderr.splitlines() if "code object from" in line and "/pkg/" in line]
        assert origins
        return any(line.endswith("/pkg/main.py") for line in origins)

    assert compiled_from_source()
    bake_bytecode.bake(root, stdlib)
    assert not compiled_from_source()
    # A file patched by hand in the container is honoured, not shadowed by its old bytecode.
    main = root / "pkg/main.py"
    main.write_text(main.read_text(encoding="utf-8") + "# patched\n", encoding="utf-8")
    assert compiled_from_source()


def test_the_build_fails_when_a_module_is_still_compiled(image, monkeypatch):
    root, stdlib = image
    monkeypatch.setenv("PYTHONPATH", str(root))
    bake_bytecode.bake(root, stdlib)
    bake_bytecode.verify_read(Path(sys.executable), "pkg.main", root)
    for cached in (root / "tools/__pycache__").iterdir():
        cached.unlink()
    with pytest.raises(SystemExit, match="tools/one.py"):
        bake_bytecode.verify_read(Path(sys.executable), "pkg.main", root)


def test_a_launcher_upstream_changed_fails_the_build(image):
    root, stdlib = image
    launcher = root / "libexec/hermes"
    launcher.write_text(launcher.read_text(encoding="utf-8").replace("export PYTHONPYCACHEPREFIX", "PYTHONPYCACHEPREFIX"),
                        encoding="utf-8")
    with pytest.raises(SystemExit, match="launchers.py changed"):
        bake_bytecode.bake(root, stdlib)


def test_the_image_bakes_after_the_launchers_exist():
    lines = (REPO / "Dockerfile").read_text(encoding="utf-8").splitlines()
    steps = [line.rsplit("docker.", 1)[1] for line in lines if line.startswith("RUN") and "-m docker." in line]
    assert steps == ["build_agent", "bake_bytecode"]
