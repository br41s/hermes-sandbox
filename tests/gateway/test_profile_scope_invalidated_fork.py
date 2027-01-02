"""Settings saved by another profile while a turn prepares its own scope must not fail the turn
(backport of upstream #178522; drop this file when the upstream merge brings theirs)."""
import threading
from pathlib import Path

import pytest

from agent.prepared_scopes import prepared_for
from agent.secret_scope import get_secret
from gateway import run_profile_scope
from gateway.run import _async_profile_runtime_scope
from hermes_cli.profile_env import invalidate_env_file_cache


@pytest.mark.asyncio
async def test_a_turn_starts_on_its_own_profile_while_others_save_settings(tmp_path, monkeypatch):
    home, other = (tmp_path / "profiles" / name for name in ("coder", "writer"))
    for each in (home, other):
        each.mkdir(parents=True)
        (each / ".env").write_text(f"PROBE_TOKEN={each.name}-secret\n", encoding="utf-8")
    real, threads = run_profile_scope.prepare_profile_runtime_scope, []

    def prepare_while_another_profile_saves(profile_home: Path, *args):
        prepared = real(profile_home, *args)
        threads.append(threading.get_ident())
        invalidate_env_file_cache(other / ".env")
        return prepared

    monkeypatch.setattr(run_profile_scope, "prepare_profile_runtime_scope", prepare_while_another_profile_saves)
    async with _async_profile_runtime_scope(home):
        assert get_secret("PROBE_TOKEN") == "coder-secret"
        assert prepared_for(home) is None
    assert len(threads) == 3 and threading.get_ident() not in threads
