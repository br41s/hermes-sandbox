#!/usr/bin/env python3
"""Root-only host program: deploys Hermes when the owner presses the button on ``/control/desplegar``.

Why it runs here: Hermes cannot restart itself, and what can (Coolify's API, Docker) is root's on the
server. So the page (``hermes_cli/bl_control_deploy.py``) only leaves a request in the data volume, and
this program, once a minute from root's cron, decides whether to act on it. No port is opened and no new
credential exists: it uses the Coolify token of ``ops/sites-runner.py``.

It does what ``scripts/deploy.sh`` does, in that order: pull, stop, wait until the old container is gone,
move the image tag, set the queued models, start. Never Coolify's Redeploy: two containers would share
one bot token. It also keeps Telegram away for less time than the script used to:

- it waits for Coolify's own queue BEFORE stopping (on 2026-12-27 Hermes sat stopped for 157 s behind
  another site's build), and holds the sites runner's lock so that one queues nothing meanwhile;
- it reads, before stopping, the file tree and the ``state.db`` that the boot is about to walk and
  check, so the boot finds them in memory.

What Hermes writes is not trusted, because an agent with a terminal can write it too. A request can only
name a commit of ``main`` that is newer than the one running and has its image published, or the version
that ran before (this program's own record, out of Hermes's reach). ``MAX_A_DAY`` bounds the restarts, a
request is used once and dies in ``REQUEST_TTL``, and the owner is told on Telegram of each one. Files in
the volume are opened without following links, since root writes one there.

If the new container never comes up, the previous version is put back. If this program dies with Hermes
stopped (a server restart), its next run starts Hermes again. When the container is up but Telegram does
not connect, it only says so: going back is then the owner's button.

Installed by hand as ``/root/hermes-deploy.py`` (``ops/README.md``, "Deploy button"). ``--check`` refreshes
what the page shows and prints it, without acting on any request.
"""

from __future__ import annotations

import fcntl
import json
import os
import re
import stat
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from contextlib import contextmanager
from datetime import datetime

CONFIG = "/etc/bl-sites-runner.env"  # COOLIFY_TOKEN, shared with ops/sites-runner.py
LOCK = "/run/hermes-deploy.lock"
SITES_LOCK = "/run/bl-sites-runner.lock"
STATE = "/var/lib/hermes-deploy/state.json"
DATA = "/data/hermes/opt-data"  # Hermes's /opt/data
FOLDER = "deploy"
HERMES_UID = 10000
COOLIFY_API = "http://localhost:8000/api/v1"
APP = "nqonduf6dnveg889xjvoubbw"
REPO = "br41s/hermes-sandbox"
IMAGE = f"ghcr.io/{REPO}"
MAX_A_DAY = 8
REQUEST_TTL = 600
REFRESH = 300
WAIT_LIMIT = 1800  # for running jobs and Coolify's queue, with Hermes still up
STOP_LIMIT = 120
UP_LIMIT = 600
TELEGRAM_LIMIT = 1200
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
SHORT_RE = re.compile(r"^[0-9a-f]{9}$")
ID_RE = re.compile(r"^[0-9a-f]{32}$")
# The same rule as scripts/deploy.sh: agents can write model_watch's queue.
MODEL_RE = re.compile(
    r"^(HERMES_DEFAULT_MODEL|HERMES_FALLBACK_MODEL|HERMES_AUDITOR_ORCHESTRATOR_MODEL|HERMES_AUDITOR_SYSTEM_MODEL"
    r"|HERMES_AUDITOR_CONTENT_MODEL|AUXILIARY_VISION_MODEL|OPENROUTER_IMAGE_MODEL)=([A-Za-z0-9][A-Za-z0-9._:/-]*)$")
AS_HERMES = ["/usr/bin/env", "PATH=/command:/usr/local/bin:/usr/bin:/bin", "/command/with-contenv", "s6-setuidgid", "hermes"]
IN_FLIGHT = """
import glob, sqlite3
for db in glob.glob("/opt/data/cron/executions.db") + glob.glob("/opt/data/profiles/*/cron/executions.db"):
    con = sqlite3.connect("file:" + db + "?mode=ro", uri=True)
    for row in con.execute("select job_id from executions where status in ('claimed', 'running')"):
        print(row[0])
print("__in_flight_check_ok__")
"""


class Refused(Exception):
    """Nothing was stopped; the message is for the owner."""


def log(message: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}", flush=True)


# ── what this program remembers, and what it shares with Hermes ─────────────

def load_state() -> dict:
    try:
        with open(STATE, encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}


def save_state(state: dict) -> None:
    os.makedirs(os.path.dirname(STATE), mode=0o700, exist_ok=True)
    with open(f"{STATE}.tmp", "w", encoding="utf-8") as handle:
        json.dump(state, handle)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(f"{STATE}.tmp", STATE)


@contextmanager
def shared_folder():
    """``<data>/deploy``, opened without following a link anywhere Hermes could have put one."""
    root = os.open(DATA, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            os.mkdir(FOLDER, 0o700, dir_fd=root)
            os.chown(FOLDER, HERMES_UID, HERMES_UID, dir_fd=root, follow_symlinks=False)
        except FileExistsError:
            pass
        folder = os.open(FOLDER, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
    finally:
        os.close(root)
    try:
        yield folder
    finally:
        os.close(folder)


def read_request() -> dict:
    try:
        with shared_folder() as folder:
            handle = os.open("request.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
            with os.fdopen(handle, "rb") as opened:
                if not stat.S_ISREG(os.fstat(opened.fileno()).st_mode):
                    return {}
                data = json.loads(opened.read(4096))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def publish(status: dict) -> None:
    """Show ``status`` to Hermes. Never fatal: a deploy must not stop because a page cannot be fed."""
    try:
        with shared_folder() as folder:
            name = f".status.{os.getpid()}"
            try:
                os.unlink(name, dir_fd=folder)
            except FileNotFoundError:
                pass
            handle = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=folder)
            with os.fdopen(handle, "w", encoding="utf-8") as opened:
                json.dump({**status, "checked_at": int(time.time())}, opened)
                os.fchown(opened.fileno(), HERMES_UID, HERMES_UID)
            os.replace(name, "status.json", src_dir_fd=folder, dst_dir_fd=folder)
    except OSError as exc:
        log(f"could not write the status: {type(exc).__name__}: {exc}")


# ── Coolify, Docker, GitHub, Telegram ───────────────────────────────────────

def coolify_token() -> str:
    with open(CONFIG, encoding="utf-8") as handle:
        for line in handle:
            key, _sep, value = line.strip().partition("=")
            if key.strip() == "COOLIFY_TOKEN" and value.strip():
                return value.strip()
    raise ValueError(f"{CONFIG} lacks COOLIFY_TOKEN")


def coolify(method: str, path: str, body: dict | None = None):
    request = urllib.request.Request(
        f"{COOLIFY_API}{path}", method=method, data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": f"Bearer {coolify_token()}", "Accept": "application/json", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        text = response.read().decode()
    return json.loads(text) if text else {}


def coolify_busy() -> bool:
    """Whether Coolify has a deployment running or queued. It builds one at a time."""
    return bool(coolify("GET", "/deployments"))


def containers() -> list[str]:
    """The running Hermes containers. Raises when Docker does not answer: empty only ever means none."""
    return subprocess.run(["docker", "ps", "--filter", f"name=^/?{APP}-", "--format", "{{.Names}}"],
                          capture_output=True, text=True, timeout=30, check=True).stdout.split()


def inside(*command: str, timeout: int = 60) -> str | None:
    """What ``command`` prints in the one Hermes container, or None."""
    try:
        names = containers()
        if len(names) != 1:
            return None
        done = subprocess.run(["docker", "exec", names[0], *command], capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def running_version() -> str:
    found = (inside("cat", "/opt/hermes/.hermes_build_sha") or "").strip()
    return found if SHORT_RE.match(found) else ""


def jobs_in_flight() -> int:
    """How many agents are at work. 0 when Hermes cannot say: a broken Hermes must still be fixable."""
    lines = (inside(*AS_HERMES, "/opt/hermes/.venv/bin/python", "-c", IN_FLIGHT) or "").split()
    if "__in_flight_check_ok__" not in lines:
        log("could not ask Hermes which jobs are running; going on")
        return 0
    return len(lines) - 1


def queued_models() -> list[tuple[str, str]]:
    text = inside(*AS_HERMES, "sh", "-c", "cd /opt/hermes && HOME=/opt/data .venv/bin/python -m model_watch queue-env") or ""
    return [(found[1], found[2]) for found in map(MODEL_RE.match, text.splitlines()) if found]


def fetch(url: str, headers: dict | None = None, method: str = "GET") -> bytes:
    request = urllib.request.Request(url, method=method, headers={"User-Agent": "hermes-deploy/1", **(headers or {})})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read()


def main_commit() -> str:
    found = fetch(f"https://api.github.com/repos/{REPO}/commits/main", {"Accept": "application/vnd.github.sha"}).decode().strip()
    if not SHA_RE.match(found):
        raise ValueError("GitHub gave no commit for main")
    return found


def compare(old: str, new: str) -> dict:
    return json.loads(fetch(f"https://api.github.com/repos/{REPO}/compare/{old}...{new}"))


def published(short: str) -> bool:
    token = json.loads(fetch(f"https://ghcr.io/token?service=ghcr.io&scope=repository:{REPO}:pull"))["token"]
    try:
        fetch(f"https://ghcr.io/v2/{REPO}/manifests/sha-{short}", method="HEAD", headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.oci.image.index.v1+json,application/vnd.docker.distribution.manifest.v2+json,"
                      "application/vnd.docker.distribution.manifest.list.v2+json"})
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return False
        raise
    return True


def telegram_target() -> tuple[str, str, str]:
    """Read while Hermes is up; it is used while Hermes is down. Never logged."""
    token, chat, thread = ((inside("printenv", name) or "").strip() for name in (
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_HOME_CHANNEL", "TELEGRAM_HOME_CHANNEL_THREAD_ID"))
    return token, chat, thread


def tell(target: tuple[str, str, str], text: str) -> None:
    log(text)
    token, chat, thread = target
    if not (token and chat):
        log("no Telegram token or chat: the owner was not told")
        return
    fields = {"chat_id": chat, "text": text, **({"message_thread_id": thread} if thread else {})}
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                               data=urllib.parse.urlencode(fields).encode(), timeout=20).close()
    except (OSError, ValueError) as exc:
        log(f"Telegram did not take the message: {type(exc).__name__}")  # the address holds the token


# ── what the page shows ─────────────────────────────────────────────────────

def refresh(state: dict) -> dict:
    """Which version runs, which ran before, and what ``main`` has that is not running."""
    running = running_version()
    if running and running != state.get("running"):  # deployed from the Mac, or by this program
        state["previous"], state["running"] = state.get("running", ""), running
    offer: dict = {}
    problem = ""
    try:
        sha = main_commit()
        if running and not sha.startswith(running):
            found = compare(running, sha)
            if found.get("status") == "ahead":
                titles = [str(c["commit"]["message"]).splitlines()[0][:160] for c in found.get("commits", [])]
                offer = {"sha": sha, "count": int(found.get("total_commits") or len(titles)),
                         "titles": titles[::-1][:30], "published": published(sha[:9])}
            else:
                problem = "La versión que corre no está en main, así que no sé qué hay de nuevo."
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problem = "No he podido preguntar a GitHub qué hay de nuevo."
        log(f"GitHub: {type(exc).__name__}: {exc}")
    state["shown"] = {"running": running, "previous": state.get("previous", ""), "offer": offer, "problem": problem}
    state["refreshed_at"] = int(time.time())
    save_state(state)
    return state["shown"]


def show(state: dict, phase: str = "idle", words: str = "") -> None:
    publish({**state.get("shown", {}), "phase": phase, "words": words, "handled": state.get("last_request", ""),
             "last": state.get("last", {})})


# ── a request ───────────────────────────────────────────────────────────────

def target_of(request: dict, state: dict) -> str:
    """The nine-letter version to run, or Refused. ``request`` may come from anyone with a shell in Hermes."""
    now = time.time()
    limit = MAX_A_DAY + (2 if request.get("action") == "back" else 0)  # the last deploy can still be undone
    if len([t for t in state.get("restarts", []) if now - t < 86400]) >= limit:
        raise Refused(f"Ya van {MAX_A_DAY} despliegues en 24 horas, que es el máximo.")
    running = running_version()
    if request.get("action") == "back":
        previous = state.get("previous", "")
        if not SHORT_RE.match(previous) or request.get("sha") != previous:
            raise Refused("Esa no es la versión anterior.")
        if previous == running:
            raise Refused("Esa versión ya es la que corre.")
        return previous
    sha = request.get("sha")
    if request.get("action") != "deploy" or not isinstance(sha, str) or not SHA_RE.match(sha):
        raise Refused("No he entendido la petición.")
    if running and sha.startswith(running):
        raise Refused("Esa versión ya es la que corre.")
    try:
        if compare(sha, "main").get("status") not in ("ahead", "identical"):
            raise Refused("Esa versión no está en main.")
        if running and compare(running, sha).get("status") != "ahead":
            raise Refused("Esa versión no es más nueva que la que corre.")
        if not published(sha[:9]):
            raise Refused("La imagen de esa versión aún no está publicada. Prueba en unos minutos.")
    except (OSError, ValueError, KeyError) as exc:
        log(f"GitHub: {type(exc).__name__}: {exc}")
        raise Refused("No he podido comprobar esa versión en GitHub.") from exc
    return sha[:9]


def warm() -> None:
    """Bring into memory what the boot reads first: every file's owner, and the whole ``state.db``."""
    for folder in ("profiles", "cron", "installs", "cache/uv", "pairing"):
        try:
            subprocess.run(["find", f"{DATA}/{folder}", "!", "-user", str(HERMES_UID), "-print", "-quit"],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=300, check=False)
        except (OSError, subprocess.SubprocessError) as exc:
            log(f"warming {folder}: {type(exc).__name__}")
    try:
        handle = os.open(f"{DATA}/state.db", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(handle, "rb", buffering=0) as opened:
            while opened.read(1 << 22):
                pass
    except OSError as exc:
        log(f"warming state.db: {type(exc).__name__}")


def wait_for_quiet(state: dict, request: dict, sites) -> None:
    """Until no agent works and Coolify has nothing in hand, with Hermes still up. Holds the sites lock."""
    deadline = time.time() + WAIT_LIMIT
    while True:
        held = False
        try:
            fcntl.flock(sites, fcntl.LOCK_EX | fcntl.LOCK_NB)
            held = True
            jobs = 0 if request.get("cut") is True else jobs_in_flight()
            why = (f"Espero a que terminen {jobs} agentes." if jobs > 1 else "Espero a que termine un agente." if jobs
                   else "Espero a que Coolify termine otro despliegue." if coolify_busy() else "")
        except BlockingIOError:
            why = "Espero a que termine el trabajo con las webs de clientes."
        except (OSError, ValueError) as exc:
            log(f"Coolify: {type(exc).__name__}: {exc}")
            why = "Coolify no contesta."
        if not why:
            return
        if held:
            fcntl.flock(sites, fcntl.LOCK_UN)
        if time.time() >= deadline:
            raise Refused(f"He esperado media hora y sigue igual: {why} No he parado Hermes.")
        show(state, "waiting", why)
        time.sleep(20)


def stop() -> None:
    coolify("POST", f"/applications/{APP}/stop")
    deadline = time.time() + STOP_LIMIT
    while containers():
        if time.time() >= deadline:
            raise RuntimeError("Hermes sigue en marcha dos minutos después de pararlo")
        time.sleep(3)


def start(version: str) -> None:
    """Only ever called with no Hermes container left."""
    coolify("PATCH", f"/applications/{APP}", {"docker_registry_image_tag": f"sha-{version}"})
    answer = coolify("POST", f"/applications/{APP}/start")
    if "deployment_uuid" not in json.dumps(answer):
        raise RuntimeError("Coolify no ha puesto en cola el arranque")


def nothing_in_hand() -> bool:
    """No Hermes container and nothing on its way in Coolify. False when either does not answer."""
    try:
        return not containers() and not coolify_busy()
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def comes_up(version: str) -> bool:
    """Whether ``version`` answers in time. Gives up early once nothing has been on its way for a minute."""
    deadline = time.time() + UP_LIMIT
    idle_since = None
    while time.time() < deadline:
        time.sleep(5)
        if running_version() == version:
            return True
        idle_since = (idle_since or time.time()) if nothing_in_hand() else None
        if idle_since and time.time() - idle_since >= 60:
            return False
    return False


def telegram_connected(since: float) -> bool:
    text = inside(*AS_HERMES, "cat", "/opt/data/gateway_state.json")
    try:
        telegram = json.loads(text or "{}")["platforms"]["telegram"]
        return telegram["state"] == "connected" and datetime.fromisoformat(telegram["updated_at"]).timestamp() >= since
    except (ValueError, KeyError, TypeError, AttributeError):
        return False


def minutes(seconds: float) -> str:
    return f"{int(seconds) // 60} min {int(seconds) % 60} s"


def swap(version: str, before: str, state: dict, request: dict) -> dict:
    """Stop, move the tag, start. Hermes may be down at any line below, so every way out starts it."""
    models = queued_models() if request["action"] == "deploy" else []
    down_at = time.time()
    state["restarts"] = [t for t in state.get("restarts", []) if down_at - t < 86400] + [int(down_at)]
    state["stopped_for"] = version  # a next run finds this if we die here
    state["stopped_from"] = before
    save_state(state)
    show(state, "deploying", "Hermes está parado y arranca con la otra versión.")
    try:
        stop()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"stop: {type(exc).__name__}: {exc}")
        if running_version():  # the next run looks again, in case Coolify stops it late
            return {"ok": False, "down": True, "words": "Coolify no ha parado Hermes, así que sigue con la versión de antes."}
    for key, value in models:
        try:
            coolify("PATCH", f"/applications/{APP}/envs", {"key": key, "value": value})
        except (OSError, ValueError) as exc:
            log(f"could not set {key}: {type(exc).__name__}")  # it stays queued
    try:
        start(version)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"start: {type(exc).__name__}: {exc}")  # its answer may be lost and the start queued: look
    up = comes_up(version)
    if not up:
        if before and before != version and put_back(before):
            return {"ok": False, "words": f"La versión {version} no arrancó. He vuelto a poner la {before}."}
        return {"ok": False, "down": True, "words": f"La versión {version} no arrancó y no he podido volver a la anterior. "
                                                    "Hermes puede estar parado: hay que mirarlo en Coolify."}
    state.pop("stopped_for", None)
    save_state(state)
    deadline = time.time() + TELEGRAM_LIMIT
    while time.time() < deadline:
        if telegram_connected(down_at):
            return {"ok": True, "seconds": int(time.time() - down_at),
                    "words": f"Hermes corre la versión {version}. Telegram estuvo {minutes(time.time() - down_at)} sin conexión."}
        time.sleep(5)
    return {"ok": False, "words": f"Hermes corre la versión {version}, pero Telegram no se ha conectado en "
                                  f"{TELEGRAM_LIMIT // 60} minutos."}


def put_back(version: str) -> bool:
    """Stop whatever is there and start ``version``."""
    log(f"putting {version} back")
    deadline = time.time() + UP_LIMIT
    try:
        while coolify_busy() and time.time() < deadline:  # never stop and start around a deployment under way
            time.sleep(5)
        if containers():
            stop()
        start(version)
        return comes_up(version)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
        log(f"putting {version} back: {type(exc).__name__}: {exc}")
        return False


def rescue(state: dict) -> None:
    """A run died with Hermes stopped. Start it again, unless it or Coolify is already on it."""
    version, before = state["stopped_for"], state.get("stopped_from", "")
    if coolify_busy():
        return  # the next run looks again
    if containers():
        time.sleep(30)
        up = bool(running_version())
    else:
        log(f"Hermes was left stopped on the way to {version}; starting it")
        start(version)
        up = comes_up(version) or bool(before and before != version and put_back(before))
    if up:
        state.pop("stopped_for", None)
        state["last"] = {"ok": False, "at": int(time.time()),
                         "words": f"El último despliegue no terminó bien. Hermes está en marcha con la versión {running_version()}."}
        save_state(state)
        tell(telegram_target(), state["last"]["words"])


def handle(request: dict, state: dict) -> None:
    state["last_request"] = request["id"]  # used once, whatever comes of it
    save_state(state)
    show(state, "waiting", "Compruebo la versión.")
    target = telegram_target()
    try:
        version, before = target_of(request, state), running_version()
        verb = "Vuelvo a la versión anterior de Hermes" if request["action"] == "back" else "Despliego Hermes"
        tell(target, f"{verb} ({version}), como has pedido en Control. Te aviso al terminar.")
        with open(SITES_LOCK, "a", encoding="utf-8") as sites:
            pull = subprocess.run(["docker", "pull", "-q", f"{IMAGE}:sha-{version}"], capture_output=True, text=True, timeout=900, check=False)
            if pull.returncode:
                log(f"pull: {pull.stderr.strip()[:300]}")
                raise Refused("No he podido descargar la versión. No he parado Hermes.")
            show(state, "waiting", "Preparo el arranque.")
            warm()
            wait_for_quiet(state, request, sites)
            result = swap(version, before, state, request)
    except Refused as exc:
        result = {"ok": False, "words": str(exc)}
    except (OSError, subprocess.SubprocessError) as exc:  # before the stop: swap handles its own
        log(f"{type(exc).__name__}: {exc}")
        result = {"ok": False, "words": "Algo ha fallado antes de parar Hermes, así que sigue como estaba."}
    if not result.pop("down", False):
        state.pop("stopped_for", None)
    state["last"] = {**result, "at": int(time.time())}
    save_state(state)
    tell(target, str(result["words"]))
    refresh(state)
    show(state)


def wanted(request: dict, state: dict) -> bool:
    at = request.get("at")
    return (isinstance(request.get("id"), str) and bool(ID_RE.match(request["id"])) and request["id"] != state.get("last_request")
            and isinstance(at, (int, float)) and -60 <= time.time() - at <= REQUEST_TTL)


def main() -> int:
    with open(LOCK, "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0  # a deploy is under way
        state = load_state()
        if "--check" in sys.argv:
            print(json.dumps(refresh(state), ensure_ascii=False, indent=1))
            show(state)
            return 0
        if state.get("stopped_for"):
            try:
                rescue(state)
            except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as exc:
                log(f"rescue: {type(exc).__name__}: {exc}")
                return 1
        request = read_request()
        if wanted(request, state):
            handle(request, state)
        else:
            if time.time() - state.get("refreshed_at", 0) >= REFRESH:
                refresh(state)
            show(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
