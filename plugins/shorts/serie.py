"""The lobster series: publish a finished video from Drive once the owner says so, and count what it brought.

The videos are made and approved in another project. Whoever finishes one leaves ``Serie/<carpeta>/`` in
Drive with one vertical ``.mp4`` and ``textos.json`` (``portada.jpg`` and ``captions.srt`` are optional)::

    {"titulo", "descripcion", "etiquetas": [], "redes": {"facebook", "instagram"},
     "idioma": "es", "publicar_en": ["youtube", "facebook", "instagram"], "fecha": "2027-01-05 20:00"}

The last three may be left out. ``fecha`` is in the Hermes timezone, and only holds a video back.

Nothing is rendered and no model is called: ``scripts/serie_langosta.py`` is a no-agent cron script, and what
these functions return is the Telegram message. States: ``espera`` (announced) -> ``publicando`` ->
``publicado``, or ``fallo``, which a new «publica V7» tries again; ``descartado`` by «descarta V7».

The answer is taken by ``on_message``, a ``post_gateway_admission`` hook, so no agent can claim it. It is
written to a file of its own: the script holds the ledger's lock while it uploads, and the gateway must not
wait for that. It names the exact files that were announced; if they change, the video is announced again.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import shutil
import statistics
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Iterator, Optional

from plugins.shorts import flow_inbox, series
from plugins.shorts._env import env

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows has no fcntl; the pod is Linux
    fcntl = None

logger = logging.getLogger(__name__)

JOB_NAME = "Serie de la langosta — publicar"
NETWORKS = ("youtube", "facebook", "instagram")
LABELS = {"youtube": "YouTube", "facebook": "Facebook", "instagram": "Instagram"}
MAX_ATTEMPTS = 3
TEST_WEEKS = 4
GOAL_REACH = 1000
GOAL_TALKS = 3
SETTLED_DAYS = 3  # a video keeps growing its first days: younger ones are listed, not judged
_ANSWER = re.compile(r"\s*(publica|descarta)\s+v\s?(\d{1,5})\s*[.!]?\s*", re.IGNORECASE)
# The owner decides himself before either is named in public (2026-12-28).
_ASK_FIRST = re.compile(r"\b(españa|español|española|españoles|españolas|spain|spanish|ourense|orense|galicia)\b", re.IGNORECASE)


def drive_remote() -> str:
    return env("SERIE_DRIVE_REMOTE", "hermesdrive:Serie")


def _root() -> Path:
    from plugins.shorts.ledger import shorts_root

    return shorts_root() / "serie"


def _ledger_path() -> Path:
    return _root() / "ledger.json"


def _load() -> dict[str, Any]:
    return {"videos": {}, **series._load(_ledger_path())}


def _save(data: dict[str, Any]) -> None:
    series._save(data, _ledger_path())


def active() -> bool:
    return _ledger_path().exists()


def switch_on(start: date) -> None:
    if not active():
        _save({"inicio": start.isoformat(), "videos": {}})


def _now() -> datetime:
    from hermes_time import now

    return now()


@contextlib.contextmanager
def _single_runner() -> Iterator[bool]:
    """False when another run is still uploading: two at once would publish twice."""
    if fcntl is None:
        yield True
        return
    path = _root() / ".lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True


# ---------------------------------------------------------------------------
# The owner's answer
# ---------------------------------------------------------------------------

def _answer_path(ref: str) -> Path:
    return _root() / "respuestas" / f"{ref}.json"


def _answer(ref: str) -> dict[str, Any]:
    try:
        return series._load(_answer_path(ref))
    except ValueError:
        return {}


def on_message(platform: str = "", source: Optional[dict] = None, text: str = "", **_: Any) -> Optional[dict]:
    match = _ANSWER.fullmatch(text or "")
    if platform != "telegram" or match is None or not active():
        return None
    owners = {u.strip() for u in env("TELEGRAM_ALLOWED_USERS").split(",") if u.strip()}
    if str((source or {}).get("user_id") or "") not in owners:
        return None
    publish, ref = match.group(1).lower() == "publica", f"V{int(match.group(2))}"
    entry = next((e for e in _load()["videos"].values() if e.get("ref") == ref), None)
    state = (entry or {}).get("estado")
    if entry is None:
        return {"action": "handled", "reply": f"No tengo ningún vídeo {ref}."}
    if state not in ("espera", "fallo"):
        return {"action": "handled", "reply": f"{ref} ya estaba «{state}»; no cambio nada."}
    series._save({"publica": publish, "huella": entry.get("huella"), "at": time.time()}, _answer_path(ref))
    if not publish:
        reply = f"{ref} descartado. No se publicará."
    elif (when := _when(entry)) and when > _now():
        reply = f"Apuntado: {ref} saldrá el {when:%d-%m a las %H:%M}."
    else:
        reply = f"Apuntado: publico {ref} en unos minutos y te paso los enlaces."
    _run_now()
    return {"action": "handled", "reply": reply}


def _run_now() -> None:
    """Ahead of the next hour; when it cannot be queued, that run does it."""
    try:
        from cron.jobs import list_jobs, trigger_job

        if job := next((j for j in list_jobs() if j.get("name") == JOB_NAME), None):
            trigger_job(job["id"])
    except Exception:
        logger.warning("serie: the run could not be queued", exc_info=True)


# ---------------------------------------------------------------------------
# What a folder holds
# ---------------------------------------------------------------------------

def _rclone(*args: str) -> str:
    return flow_inbox._rclone(list(args))


def _files(carpeta: str) -> dict[str, dict[str, Any]]:
    rows = flow_inbox._json(_rclone("lsjson", "--files-only", f"{drive_remote()}/{carpeta}"), "lsjson")
    return {str(row["Name"]): row for row in rows if row.get("Name")}


def _download(carpeta: str, name: str) -> Path:
    dest = _root() / "descargas" / carpeta / name
    dest.parent.mkdir(parents=True, exist_ok=True)
    _rclone("copyto", f"{drive_remote()}/{carpeta}/{name}", str(dest))
    return dest


def _when(entry: dict[str, Any]) -> Optional[datetime]:
    text = (entry.get("textos") or {}).get("fecha")
    return datetime.strptime(text, "%Y-%m-%d %H:%M").replace(tzinfo=_now().tzinfo) if text else None


def _texts(raw: str) -> dict[str, Any]:
    """``textos.json``, checked. ``SeriesError`` lists every problem."""
    try:
        data = json.loads(raw.lstrip("\ufeff"))
    except ValueError as exc:
        raise series.SeriesError(f"textos.json no se puede leer: {exc}") from exc
    if not isinstance(data, dict):
        raise series.SeriesError("textos.json no es un objeto")
    problems: list[str] = []
    meta = series._metadata(data, "", problems)
    wanted = data.get("publicar_en", list(NETWORKS))
    if not isinstance(wanted, list) or not wanted or any(net not in NETWORKS for net in wanted):
        problems.append(f"publicar_en: una lista con {', '.join(NETWORKS)}")
        wanted = []
    given = data.get("redes") if isinstance(data.get("redes"), dict) else {}
    redes = {net: str(given.get(net) or "").strip() for net in ("facebook", "instagram")}
    for net, text in redes.items():
        if net in wanted and (not text or "\n" in text or "\r" in text):
            problems.append(f"redes.{net}: un texto en una sola línea")  # Meta cuts it at the break
    when = str(data.get("fecha") or "").strip()
    if when:
        try:
            datetime.strptime(when, "%Y-%m-%d %H:%M")
        except ValueError:
            problems.append("fecha: AAAA-MM-DD HH:MM")
    lang = str(data.get("idioma") or "es")
    if lang not in ("es", "en"):
        problems.append("idioma: es o en")
    if problems:
        raise series.SeriesError("textos.json: " + "; ".join(problems))
    return {**meta, "redes": redes, "idioma": lang, "publicar_en": wanted, "fecha": when}


def _look(carpeta: str) -> tuple[Optional[dict[str, str]], dict[str, Any], str]:
    """``(file names, texts, fingerprint)``; no names while the folder is still being filled."""
    files = _files(carpeta)
    videos = [name for name in files if name.lower().endswith(".mp4")]
    if not videos or "textos.json" not in files:
        return None, {}, ""
    if len(videos) > 1:
        raise series.SeriesError("hay más de un .mp4; deja solo el que se publica")
    names = {"video": videos[0], **{kind: name for kind, name in (("cover", "portada.jpg"), ("srt", "captions.srt"))
                                    if name in files}}
    raw = _rclone("cat", f"{drive_remote()}/{carpeta}/textos.json")
    stamp = [[name, files[name].get("Size"), files[name].get("ModTime")] for name in names.values()]
    return names, _texts(raw), hashlib.sha256(json.dumps([stamp, raw]).encode()).hexdigest()


# ---------------------------------------------------------------------------
# One step: announce what is new, publish what he answered
# ---------------------------------------------------------------------------

def _announcement(carpeta: str, entry: dict[str, Any]) -> str:
    from plugins.social.inbox import _dm_keyword

    texts, ref = entry["textos"], entry["ref"]
    shown = [net for net in ("facebook", "instagram") if net in texts["publicar_en"]]
    lines = [f"🦞 {ref} · {texts['titulo']} ({entry['segundos']:.0f} s)", f"Carpeta de Drive: Serie/{carpeta}",
             "Sale en: " + ", ".join(LABELS[net] for net in texts["publicar_en"])]
    if texts["fecha"]:
        lines.append(f"Fecha: {texts['fecha']}")
    lines += [f"{LABELS[net]}: {texts['redes'][net]}" for net in shown]
    if "youtube" in texts["publicar_en"]:
        lines.append(f"YouTube: {texts['descripcion']}")
    if silent := [LABELS[net] for net in shown if not _dm_keyword(texts["redes"][net])]:
        lines.append(f"⚠️ No pide que escriban WEB ({', '.join(silent)}): nadie recibirá el enlace por mensaje.")
    if named := _ASK_FIRST.search(" ".join([texts["titulo"], texts["descripcion"], *texts["redes"].values()])):
        lines.append(f"⚠️ Menciona «{named.group()}»: publícalo solo si te parece bien.")
    if "facebook" in texts["publicar_en"] and entry["segundos"] > 90:
        lines.append("⚠️ Dura más de 90 s: Facebook no lo admite y no saldrá ahí.")
    return "\n".join([*lines, f"Contesta «publica {ref}» o «descarta {ref}»."])


def _announce(carpeta: str, entry: dict[str, Any], names: dict[str, str], texts: dict[str, Any], mark: str) -> str:
    try:
        seconds = series._check_short(_download(carpeta, names["video"]))
        if "cover" in names:
            series._check_thumb(_download(carpeta, names["cover"]))
    finally:
        _forget(carpeta)
    entry.update(estado="espera", huella=mark, textos=texts, segundos=round(seconds, 1), intentos=0)
    entry.pop("error", None)
    return _announcement(carpeta, entry)


def _forget(carpeta: str) -> None:
    shutil.rmtree(_root() / "descargas" / carpeta, ignore_errors=True)


def _same(one: str, other: str) -> bool:
    return bool(one) and flow_inbox._norm(one) == flow_inbox._norm(other)


def _already_out(entry: dict[str, Any]) -> None:
    """The other project can post by itself too: take its post as ours instead of repeating it."""
    from plugins.shorts.social import meta

    texts = entry["textos"]
    wanted = [net for net in ("facebook", "instagram") if net in texts["publicar_en"] and not entry.get(net)]
    if not wanted or not meta.configured(instagram="instagram" in wanted):
        return
    if "facebook" in wanted and any(_same(texts["redes"]["facebook"], text) for text in meta.scheduled_texts()):
        raise series.SeriesError("ya está programado en Facebook con el mismo texto; quítalo de allí o quita "
                                 "facebook de publicar_en")
    for net in wanted:
        for post in meta.page_posts() if net == "facebook" else meta.ig_media():
            if _same(texts["redes"][net], post.get("text") or ""):
                entry[net] = {"id": post["id"], "url": post.get("url"), "at": post.get("created"), "ya_estaba": True}
                break


def _publish(carpeta: str, entry: dict[str, Any], names: dict[str, str], data: dict[str, Any]) -> str:
    from plugins.shorts.social import meta, youtube
    from plugins.shorts.studio_tool import publish_mode

    texts = entry["textos"]
    wanted = texts["publicar_en"]
    if publish_mode() != "live":
        raise series.SeriesError("la publicación está apagada en /control/ajustes (SHORTS_PUBLISH_MODE)")
    if "youtube" in wanted and not youtube.configured():
        raise series.SeriesError("YouTube no está conectado")
    if set(wanted) - {"youtube"} and not (meta.publish_mode() == "live" and meta.configured(instagram="instagram" in wanted)):
        raise series.SeriesError("Facebook e Instagram están apagados o sin conectar (META_PUBLISH_MODE)")
    _already_out(entry)
    entry["estado"] = "publicando"
    _save(data)
    # _publish_files does only the networks that have nothing yet.
    skipped = [net for net in NETWORKS if net not in wanted]
    for net in skipped:
        entry[net] = {"id": "-", "seconds": entry["segundos"], "omitida": True}
    paths = {kind: _download(carpeta, name) for kind, name in names.items()}
    try:
        series._publish_files({"short": carpeta, **texts}, entry, video=paths["video"], cover=paths.get("cover"),
                              srt=paths.get("srt"), save=lambda: _save(data), report={"meta_shadow": []})
    finally:
        warnings = (entry.get("youtube") or {}).get("warnings") or []
        for net in skipped:
            entry.pop(net, None)
        _forget(carpeta)
    entry.update(estado="publicado", publicado=_now().isoformat(timespec="seconds"))
    entry.pop("error", None)
    lines = [f"🦞 {entry['ref']} publicado: {texts['titulo']}"]
    lines += [f"{LABELS[net]}: {entry[net]['url']}{' (ya estaba)' if entry[net].get('ya_estaba') else ''}"
              for net in wanted if (entry.get(net) or {}).get("url")]
    return "\n".join(lines + [f"⚠️ {text}" for text in warnings])


def _step(carpeta: str, data: dict[str, Any]) -> str:
    entry: dict[str, Any] = data["videos"].get(carpeta) or {}
    if entry.get("estado") in ("publicado", "descartado"):
        return ""
    names, texts, mark = _look(carpeta)
    if names is None:
        return ""
    if not entry:
        numbers = [int(e["ref"][1:]) for e in data["videos"].values()]
        entry = data["videos"][carpeta] = {"ref": f"V{max(numbers, default=0) + 1}"}
    if entry.get("estado") != "publicando" and entry.get("huella") != mark:
        if entry.get("rechazada") == mark:
            return ""  # said already; downloading it again would find the same
        try:
            return _announce(carpeta, entry, names, texts, mark)
        except series.SeriesError:
            entry["rechazada"] = mark
            raise
    answer = _answer(entry["ref"])
    if answer.get("huella") != entry["huella"] or answer["at"] <= entry.get("fallo_at", 0):
        return ""
    if not answer["publica"]:
        entry["estado"] = "descartado"
        return ""
    if (when := _when(entry)) and when > _now():
        return ""
    if entry["estado"] == "fallo":
        entry["estado"], entry["intentos"] = "espera", 0
    return _publish(carpeta, entry, names, data)


def advance() -> str:
    """Move every folder one step; what the owner must read, or nothing."""
    if not active():
        return ""
    said = []
    with _single_runner() as alone:
        if not alone:
            return ""
        data = _load()
        rows = flow_inbox._json(_rclone("lsjson", "--dirs-only", drive_remote()), "lsjson")
        for carpeta in sorted(str(row["Name"]) for row in rows if row.get("Name")):
            try:
                said.append(_step(carpeta, data))
            except series.SeriesPending:
                pass  # Instagram is still processing it: the next run goes on
            except Exception as exc:  # one folder must never stop the rest
                logger.exception("serie: %s failed", carpeta)
                said.append(_problem(carpeta, data, str(exc)[:400]))
            _save(data)
    return "\n\n".join(text for text in said if text)


def _problem(carpeta: str, data: dict[str, Any], error: str) -> str:
    """Said once, not every hour; the third failed upload in a row waits for him."""
    entry = data["videos"].get(carpeta)
    if entry is None:
        seen = data.setdefault("problemas", {})
        known, seen[carpeta] = seen.get(carpeta) == error, error
        return "" if known else f"⚠️ Serie/{carpeta}: {error}"
    known, entry["error"] = entry.get("error") == error, error
    if entry.get("estado") == "publicando":
        entry["intentos"] = int(entry.get("intentos") or 0) + 1
        if entry["intentos"] < MAX_ATTEMPTS:
            return ""
        entry.update(estado="fallo", fallo_at=time.time())
        return f"⚠️ {entry['ref']} no se ha podido publicar entero: {error}\nPara probar otra vez: «publica {entry['ref']}»."
    return "" if known else f"⚠️ {entry['ref']} (Serie/{carpeta}): {error}"


# ---------------------------------------------------------------------------
# The weekly report
# ---------------------------------------------------------------------------

def _talks(start: str) -> tuple[dict[str, Optional[int]], int]:
    """New conversations since ``start`` in the chats of Facebook and Instagram, and the links sent for a keyword."""
    from hermes_cli.bl_metrics import store
    from hermes_constants import get_hermes_home
    from plugins.social import inbox

    kept = store.load(Path(get_hermes_home()), store.OWN_HOST)["series"]
    found: dict[str, Optional[int]] = {
        name: sum(v for day, v in kept[key].items() if day >= start) if key in kept else None
        for name, key in (("facebook", "chats_facebook"), ("instagram", "chats_instagram"), ("visitas", "from_social"))}
    links = sum(1 for dm in inbox._load()["dms"].values() if dm.get("state") == "sent" and str(dm.get("at") or "") >= start)
    return found, links


def _figure(value: Any) -> str:
    return "sin dato" if value is None else f"{value:,}".replace(",", ".")


def report() -> str:
    """Every video since the test began, whoever published it, against the two goals he agreed to."""
    from plugins.shorts.social import meta, youtube, youtube_analytics

    if not active():
        return ""
    start, today = date.fromisoformat(_load()["inicio"]), _now().date()
    days = (today - start).days
    week = min(max(1, -(-days // 7)), TEST_WEEKS)
    if days < 1 or days > TEST_WEEKS * 7 + 7:
        return ""
    final = days >= TEST_WEEKS * 7
    videos = [row for row in meta.post_metrics(days + 1, with_text=True, with_watch=True)
              if row["fecha"] >= start.isoformat() and row["tipo"] in ("reel", "VIDEO")]
    lines = [f"🦞 Prueba de la langosta, {'resultado final' if final else f'semana {week} de {TEST_WEEKS}'}"]
    for net in ("facebook", "instagram"):
        mine = [row for row in videos if row["red"] == net]
        lines += ["", f"{LABELS[net]}: {len(mine)} vídeos"]
        for row in sorted(mine, key=lambda row: -(row["alcance"] or 0)):
            whole = f" de {row['duracion']:.0f}" if row.get("duracion") else ""
            seen = f", {row['segundos']:.0f}{whole} s vistos de media" if row.get("segundos") else ""
            lines.append(f"• {row['texto'][:45] or row['enlace']}: {_figure(row['alcance'])} personas{seen}, "
                         f"{_figure(row['comentarios'])} comentarios")
    if youtube.configured():
        try:
            tubes = [v for v in youtube_analytics.channel_videos(today.isoformat()) if v["published"] >= start.isoformat()]
            lines += ["", f"YouTube: {len(tubes)} vídeos"]
            lines += [f"• {v['title'][:45]}: {_figure(int(v['views']))} vistas, {v['averageViewPercentage']:.0f} % visto"
                      for v in tubes]
        except youtube.YouTubeError as exc:
            lines += ["", f"YouTube: no se pudo leer ({str(exc)[:120]})"]
    if kept := [(row["segundos"] / row["duracion"], row["texto"]) for row in videos if row.get("segundos") and row.get("duracion")]:
        share, text = max(kept)
        lines += ["", f"El que más retuvo en Facebook: «{text[:60]}», visto un {share:.0%} de media. Es el candidato a repetir."]
    settled = (today - timedelta(days=SETTLED_DAYS)).isoformat()
    judged = [row["alcance"] for row in videos if row["red"] == "facebook" and row["alcance"] is not None
              and row["fecha"] <= settled]
    over = sum(reach >= GOAL_REACH for reach in judged)
    talks, links = _talks(start.isoformat())
    chats = [count for net in ("facebook", "instagram") if (count := talks[net]) is not None]
    lines += ["", f"Objetivo 1, la mitad pasa de {_figure(GOAL_REACH)} personas en Facebook: "
              + (f"{over} de {len(judged)} (mediana {_figure(round(statistics.median(judged)))})" if judged
                 else "aún no hay vídeos con tres días"),
              f"Objetivo 2, {GOAL_TALKS} conversaciones de posibles clientes: "
              + (f"{sum(chats)} conversaciones nuevas en los chats de Facebook e Instagram" if chats else "el chat no da cifras")
              + f" y {links} enlaces enviados por mensaje. Cuáles son de posibles clientes hay que mirarlo.",
              f"Visitas a la web desde redes: {_figure(talks['visitas'])}"]
    if final:
        failed = [text for bad, text in ((judged and over * 2 < len(judged), "el alcance no llega"),
                                         (chats and sum(chats) + links < GOAL_TALKS, "faltan conversaciones")) if bad]
        lines += ["", f"Lo acordado es parar: {' y '.join(failed)}." if failed else
                  "Si al menos tres conversaciones son de posibles clientes, lo acordado es seguir; si no, parar."]
    return "\n".join(lines)
