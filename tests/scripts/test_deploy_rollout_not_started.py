"""deploy.sh stops Hermes before it moves the tag, and says how to go back (2026-11-05).

Two containers must never run at once: they would poll Telegram with one bot token (a
duplicate is fatal) and write the same volume and state.db. Coolify's redeploy can start
the new container before stopping the old one, so the script stops first, confirms the
container is gone, then moves the tag and starts. A new container that never reports the
commit gets the rollback steps, because a stopped app is not going to fix itself.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SH = REPO_ROOT / "scripts" / "deploy.sh"
TEXT = DEPLOY_SH.read_text(encoding="utf-8")


def test_stop_then_gone_then_tag_then_start() -> None:
    pull = TEXT.index('run ssh -n "$SSH_HOST" docker pull')
    stop = TEXT.index("run coolify POST /stop")
    gone = TEXT.index('[ -n "$RUNNING_NOW" ] || break')
    move = TEXT.index("run coolify PATCH")
    start = TEXT.index("coolify_reply POST /start")
    assert pull < stop < gone < move < start


def test_hermes_is_not_stopped_behind_another_deployment() -> None:
    block = TEXT[TEXT.index("  DEADLINE=$(( $(date +%s) + 1200 ))"):TEXT.index("# ── Stop, move the tag, start ──")]
    block = block[:block.rindex("fi")]
    assert TEXT.index(block) < TEXT.index("run coolify POST /stop")
    script = ("set -euo pipefail\nn=0\nsleep() { n=$((n+1)); }\ndate() { echo $((n*600)); }\n"
              "coolify_queue() { BODY; }\n" + block + "\necho STOPPING after $n\n")
    run = lambda body: subprocess.run(["bash", "-c", script.replace("BODY", body)], check=False, capture_output=True, text=True, timeout=20)
    assert "STOPPING after 0" in run("echo '[]'").stdout
    assert "STOPPING after 1" in run("""[ $n -gt 0 ] && echo '[]' || echo '["queued"]'""").stdout
    for busy in ("""echo '["in_progress"]'""", "return 7"):
        out = run(busy)
        assert out.returncode == 1 and "STOPPING" not in out.stdout and "was not stopped" in out.stderr


def test_a_container_that_will_not_stop_never_moves_the_tag() -> None:
    block = TEXT[TEXT.index("run coolify POST /stop"):TEXT.index("run coolify PATCH")]
    assert "exit 1" in block
    assert "still running" in block and "The tag was not moved" in block


def _loop_with(container_body: str) -> subprocess.CompletedProcess:
    """The real wait loop, with ``hermes_container`` replaced, then a line standing in for the tag move."""
    block = TEXT[TEXT.index("  DEADLINE=$(( $(date +%s) + 120 ))"):TEXT.index('echo "→ Pointing the app at')]
    block = block[:block.rindex("fi")]  # drop the closing fi of the DRY_RUN branch
    script = (f"set -euo pipefail\nSSH_HOST=host\nsleep() {{ :; }}\nhermes_container() {{ {container_body}; }}\n"
              f"{block}\necho TAG_MOVED\n")
    return subprocess.run(["bash", "-c", script], check=False, capture_output=True, text=True, timeout=20)


def test_a_failed_ssh_is_not_read_as_a_stopped_container() -> None:
    # The hazard: empty output from a failed ssh looking like "gone", then the tag moves
    # while the old container is still terminating.
    out = _loop_with("return 255")
    assert out.returncode == 1
    assert "TAG_MOVED" not in out.stdout
    assert "Cannot reach" in out.stderr


def test_the_tag_moves_only_once_the_container_is_really_gone() -> None:
    assert "TAG_MOVED" in _loop_with("return 0").stdout


def test_the_container_lookup_is_anchored_and_exec_wants_exactly_one() -> None:
    assert "--filter name=^/?$APP_UUID-" in TEXT
    func = TEXT[TEXT.index("pod_exec() {"):]
    assert 'c="$(hermes_container)" || return 1' in func
    assert "\"\"|*$'\\n'*) return 1" in func


def test_the_script_never_uses_coolifys_redeploy() -> None:
    for line in TEXT.splitlines():
        if line.lstrip().startswith("#"):
            continue
        assert "/deploy" not in line.replace("scripts/deploy.sh", "").replace("v1/deployments", "")
        assert "/restart" not in line


def test_the_token_never_reaches_an_argv() -> None:
    func = TEXT[TEXT.index("coolify() {"):TEXT.index("hermes_container() {")]
    assert "-H @-" in func
    assert 'printf \'Authorization: Bearer %s\\n\'' in func
    assert 'ssh "$SSH_HOST"' in func


def test_a_dry_run_touches_nothing() -> None:
    # A dry run reads no commit from the container and never waits on it.
    assert 'if [ "$DRY_RUN" -eq 0 ]; then\n  SHA_BEFORE=' in TEXT
    assert 'if [ "$DRY_RUN" -eq 0 ]; then\n  DEADLINE=' in TEXT


def test_a_container_that_never_reports_says_how_to_roll_back() -> None:
    block = TEXT[TEXT.index("Hermes did not report"):TEXT.index("# ── Verification")]
    assert "sha-${SHA_BEFORE:-" in block
    assert "stop the app" in block and "start it" in block
    assert "Never Redeploy" in block
    assert "exit 1" in block


def _start_with(reply: str, container: str = "", before: str = "") -> subprocess.CompletedProcess:
    """The real EXIT trap and start block, with the Coolify call and the container lookup faked."""
    trap = TEXT[TEXT.index("HERMES_STOPPED=0"):TEXT.index("trap warn_if_left_stopped EXIT") + len("trap warn_if_left_stopped EXIT")]
    start = TEXT.index("if [ \"$DRY_RUN\" -eq 1 ]; then\n  printf '  [dry-run] coolify POST /start")
    block = TEXT[start:TEXT.index("\nfi\n", start) + 4]
    script = (f"set -euo pipefail\nDRY_RUN=0\nTAG=sha-abc\nsleep() {{ :; }}\n"
              f"coolify_reply() {{ printf '%s' '{reply}'; }}\nhermes_container() {{ printf '%s' '{container}'; }}\n"
              f"{trap}\nHERMES_STOPPED=1\n{before}\n{block}\necho STARTED\n")
    return subprocess.run(["bash", "-c", script], check=False, capture_output=True, text=True, timeout=20)


def test_a_queued_start_goes_on_without_the_stopped_warning() -> None:
    out = _start_with('{"message":"Deployment request queued.","deployment_uuid":"abc"}')
    assert out.returncode == 0 and "STARTED" in out.stdout and "HERMES IS STOPPED" not in out.stderr


def test_a_start_that_queues_nothing_says_hermes_is_stopped() -> None:
    out = _start_with('{"message":"Application not found."}')
    assert out.returncode == 1 and "STARTED" not in out.stdout
    assert "HERMES IS STOPPED" in out.stderr and "not Redeploy" in out.stderr and "sha-abc" in out.stderr


def test_a_lost_reply_with_a_container_up_is_never_started_twice() -> None:
    out = _start_with("", container="nqonduf6dnveg889xjvoubbw-1")
    assert out.returncode == 0 and "STARTED" in out.stdout and "up anyway" in out.stdout
    assert "HERMES IS STOPPED" not in out.stderr


def test_any_exit_after_the_stop_and_before_the_start_says_hermes_is_stopped() -> None:
    # 2026-12-16: the run died between the tag move and the start, silently.
    out = _start_with('{"deployment_uuid":"abc"}', before="exit 3")
    assert out.returncode == 3 and "HERMES IS STOPPED" in out.stderr


def test_the_stopped_flag_is_set_before_the_stop_call_and_not_on_a_dry_run() -> None:
    stop = TEXT.index("run coolify POST /stop")
    assert '[ "$DRY_RUN" -eq 1 ] || HERMES_STOPPED=1' in TEXT[stop - 200:stop]
