#!/usr/bin/env python3
"""A throwaway Hermes to check a change by hand: temp HOME, no credentials, a scripted model.

    scripts/run-in-hermes-env python .claude/skills/verify/sandbox.py [--site URL]   # background task

Prints ``<dir>/hermes``, which runs this checkout's real CLI inside the sandbox (``<dir>/python`` runs
Python there, e.g. ``-m hermes_cli.fork_ext.boot_reconcile``). Profiles: ``default``, ``other`` and
``rental`` (a rented tenant: it has ``BL_SITE_URL``), each with its own key.

The model costs nothing and never leaves 127.0.0.1. A prompt with ``[[tool NAME {json args}]]`` makes
it call that tool and answer with what the tool returned; any other prompt gets ``ok``. Every request
it received is a line in ``<dir>/requests.jsonl``. Ctrl-C or SIGTERM stops what was started inside the
sandbox and deletes it.
"""

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import sys
import tempfile
import threading
import venv
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

import psutil

from tests.e2e.core.tenancy._helpers import free_port
from tests.fakes.fake_llm_provider import FakeLLMServer, Text, ToolCall, write_hermes_home

DIRECTIVE = re.compile(r"\[\[tool (\w+) (\{.*\})\]\]", re.DOTALL)


def as_text(content: object) -> str:
    return content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)


def sandbox_processes(root: Path) -> list[psutil.Process]:
    """Every process whose HOME is this sandbox, detached gateways included."""
    found = []
    for proc in psutil.process_iter():
        try:
            if proc.environ().get("HOME") == str(root / "home"):
                found.append(proc)
        except (psutil.Error, OSError):
            continue
    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--site", default="http://127.0.0.1:9", help="BL_SITE_URL of the rental (default: nothing listens)")
    parser.add_argument("--site-password", default="verify-local", help="its panel password")
    args = parser.parse_args()

    root = Path(tempfile.mkdtemp(prefix="hermes-verify-")).resolve()
    log = root / "requests.jsonl"

    def respond(record: dict) -> Text | ToolCall:
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        messages = record["body"].get("messages") or [{}]
        text = as_text(messages[-1].get("content") or "")
        if messages[-1].get("role") == "tool":
            return Text(f"TOOL RETURNED: {text}", chunk_chars=2000)
        directive = DIRECTIVE.search(text)
        return ToolCall(directive[1], json.loads(directive[2])) if directive else Text("ok")

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    try:
        with FakeLLMServer(respond) as model:
            hermes_home = root / "home" / ".hermes"
            for name in ("default", "other", "rental"):
                home = hermes_home if name == "default" else hermes_home / "profiles" / name
                write_hermes_home(home, model.base_url, api_key=f"sk-fake-{name}")
                (home / "SOUL.md").write_text(f"You are {name}.\n", encoding="utf-8")  # boot skips a profile without one
                config = home / "config.yaml"
                config.write_text(config.read_text(encoding="utf-8").replace(
                    "  provider: custom\n", "  provider: custom\n  key_env: OPENAI_API_KEY\n", 1), encoding="utf-8")
                with (home / ".env").open("a", encoding="utf-8") as fh:
                    fh.write(f"API_SERVER_PORT={free_port()}\n")
                    if name == "rental":
                        fh.write(f"BL_SITE_URL={args.site}\nBL_SITE_PANEL_PASSWORD={args.site_password}\n")
            # Enough for `hermes dashboard --skip-build` to serve its API and the fork's pages.
            (root / "web_dist").mkdir()
            (root / "web_dist" / "index.html").write_text("<html><head></head><body>stub</body></html>", encoding="utf-8")
            # An allow-list: a shell with SMTP, OpenRouter, Telegram or GitHub variables cannot make a
            # local check send, spend or push for real.
            env = {
                "PATH": os.environ["PATH"], "LANG": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1",
                "HOME": str(root / "home"), "HERMES_HOME": str(hermes_home),
                "HERMES_DISABLE_LAZY_INSTALLS": "1", "HERMES_WEB_DIST": str(root / "web_dist"),
            }
            # As in the image, hermes_cli must be importable without PYTHONPATH: Hermes strips its own
            # entries from every child, and a rental's terminal starts through a hermes_cli module.
            venv.create(root / "venv", symlinks=True)
            site = next((root / "venv").glob("lib/python*/site-packages"))
            (site / "checkout.pth").write_text(
                "\n".join([str(REPO), *filter(None, os.environ.get("PYTHONPATH", "").split(os.pathsep))]) + "\n",
                encoding="utf-8")
            exports = " ".join(shlex.quote(f"{k}={v}") for k, v in env.items())
            for name, module in (("python", ""), ("hermes", " -m hermes_cli.main")):
                launcher = root / name
                launcher.write_text(
                    f"#!/bin/sh\nexec env -i {exports} {root}/venv/bin/python{module} \"$@\"\n", encoding="utf-8")
                launcher.chmod(0o755)
            print(f"ready: {root}/hermes", flush=True)
            stop.wait()
    finally:
        left = sandbox_processes(root)
        for proc in left:
            proc.terminate()
        for proc in psutil.wait_procs(left, timeout=20)[1]:
            proc.kill()
        shutil.rmtree(root, ignore_errors=True)
        print(f"stopped {len(left)} process(es), removed {root}", flush=True)


if __name__ == "__main__":
    main()
