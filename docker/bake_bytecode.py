"""Bake the image's Python bytecode and let every process read it (fork-owned).

The image sets ``PYTHONDONTWRITEBYTECODE=1`` and ``/opt/hermes`` is read-only at runtime, so a module
that ships without a ``.pyc`` is compiled again by every process that imports it. uv compiles the
dependencies; nothing compiled our own code or the interpreter's standard library. On top, the POSIX
launchers (``scripts/build/launchers.py``) export ``PYTHONPYCACHEPREFIX``: the prefix moves bytecode
READS as well as writes, so ``hermes`` and everything it spawns (cron scripts, MCP servers) ignored
the dependencies' bytecode too and compiled all of it, on every start.

Measured 2026-12-28 on a cloud VM (CPU seconds, today -> baked): ``gateway.run`` import 5.3 -> 1.6,
``hermes`` CLI import 1.15 -> 0.3, ``incidents.sweep`` 3.4 -> 1.0.

Runs once in the Dockerfile, after ``docker.build_agent``. Upstream's own baker
(``scripts/bundles/bytecode.py``) is for signed desktop payloads and uses unchecked pycs, which would
ignore a source file patched by hand in the container; these are ordinary timestamp pycs, so an edited
file is simply compiled again.
"""

from __future__ import annotations

import compileall
import os
import py_compile
import re
import subprocess
import sys
import sysconfig
import tempfile
from importlib.util import cache_from_source
from pathlib import Path

# skills: copied to the data volume and hashed there; the rest is never imported by the runtime.
SKIPPED_TOP = {"skills", "optional-skills", "apps", "uv-cache", "node_modules", "web", "ui-tui",
               "vendor-plugins", ".venv", "pm-runtime"}
SKIPPED_ANY = {"node_modules", "__pycache__", "site-packages", "idlelib", "turtledemo", "lib2to3"}
STDLIB_TESTS = {"test", "tests"}

_PREFIX_EXPORT = re.compile(r"^export PYTHONPYCACHEPREFIX=.*\n", re.MULTILINE)


def sources(root: Path, *, skip_top: set[str], skip_any: set[str]) -> list[Path]:
    """Every ``.py`` under ``root`` outside the skipped directories."""
    found: list[Path] = []
    for folder, dirs, files in os.walk(root):
        skipped = skip_any | skip_top if Path(folder) == root else skip_any
        dirs[:] = sorted(d for d in dirs if d not in skipped)
        found.extend(Path(folder, name) for name in sorted(files) if name.endswith(".py"))
    return found


def compile_sources(paths: list[Path]) -> int:
    """Compile ``paths`` in place; return how many cannot be parsed (templates, py2 leftovers)."""
    for path in paths:
        compileall.compile_file(str(path), quiet=2, force=True,
                                invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    return sum(not Path(cache_from_source(str(path))).is_file() for path in paths)


def drop_launcher_prefix(launchers: list[Path]) -> None:
    """Remove the prefix export from the generated launchers; a launcher without it fails the build.

    Upstream changing that line must be noticed here: silently kept, it hides all of this bytecode.
    """
    for launcher in launchers:
        text, removed = _PREFIX_EXPORT.subn("", launcher.read_text(encoding="utf-8"))
        if removed != 1 or "PYTHONPYCACHEPREFIX" in text:
            raise SystemExit(f"[bake] {launcher}: expected one PYTHONPYCACHEPREFIX export, removed {removed}; "
                             "scripts/build/launchers.py changed, update docker/bake_bytecode.py")
        launcher.write_text(text, encoding="utf-8")


def verify_read(python: Path, module: str, root: Path) -> None:
    """Import ``module`` in a fresh interpreter; fail the build if any file under ``root`` was compiled.

    ``python -v`` quotes the ``.pyc`` it reads and names the bare ``.py`` it compiles.
    """
    env = {name: value for name, value in os.environ.items() if name != "PYTHONPYCACHEPREFIX"}
    with tempfile.TemporaryDirectory() as home:
        ran = subprocess.run([str(python), "-v", "-c", f"import {module}"], cwd=home, capture_output=True, text=True,
                             check=False, timeout=300,
                             env={**env, "HOME": home, "HERMES_HOME": home, "PYTHONDONTWRITEBYTECODE": "1"})
    if ran.returncode:
        raise SystemExit(f"[bake] importing {module} failed:\n{ran.stderr[-3000:]}")
    loaded = [line.removeprefix("# code object from ") for line in ran.stderr.splitlines()
              if line.startswith("# code object from ")]
    compiled = [path for path in loaded if path.startswith(f"{root}/")]
    if compiled or not any(path.startswith(f"'{root}/") for path in loaded):
        raise SystemExit(f"[bake] importing {module} read no bytecode for: {compiled[:10] or 'any module'}")


def bake(root: Path, stdlib: Path) -> None:
    if sys.pycache_prefix:
        raise SystemExit("[bake] PYTHONPYCACHEPREFIX is set: the bytecode would land outside the image")
    code = sources(root, skip_top=SKIPPED_TOP | {"tools"}, skip_any=SKIPPED_ANY)
    # /opt/hermes/tools is both our tools/ package and the pm tool store (Chromium, node, Python).
    store = {entry.name for entry in (root / "tools").iterdir()
             if entry.is_dir() and not any(entry.glob("*.py"))}
    code += sources(root / "tools", skip_top=store, skip_any=SKIPPED_ANY)
    library = sources(stdlib, skip_top=STDLIB_TESTS, skip_any=SKIPPED_ANY | STDLIB_TESTS)
    if not code or not library:
        raise SystemExit(f"[bake] nothing to compile: {len(code)} modules, {len(library)} stdlib modules")
    failed = compile_sources(code) + compile_sources(library)
    # A handful of files are not importable Python on purpose. More means the bake is broken.
    if failed > 20:
        raise SystemExit(f"[bake] {failed} files did not compile")
    drop_launcher_prefix(sorted(path for path in (root / "libexec").iterdir() if path.is_file()))
    print(f"[bake] {len(code)} modules and {len(library)} stdlib modules compiled, {failed} skipped")


if __name__ == "__main__":
    bake(Path("/opt/hermes"), Path(sysconfig.get_path("stdlib")))
    verify_read(Path("/opt/hermes/.venv/bin/python"), "gateway.run", Path("/opt/hermes"))
