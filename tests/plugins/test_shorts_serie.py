"""The lobster series: nothing goes out without the owner's own answer, and never twice."""
import json
from datetime import date, datetime, timedelta, UTC
from pathlib import Path

import pytest

from plugins.shorts import serie, series
from plugins.shorts.social import meta, youtube, youtube_analytics

TEXTS = {"titulo": "La langosta aprende a cobrar", "descripcion": "Una langosta y su primer cliente del día.",
         "etiquetas": ["langosta"], "redes": {"facebook": "Escribe WEB y te paso el enlace.", "instagram": "Escribe WEB aquí."}}
FOLDER = "2027-01-05_es-cobrar"


class Drive:
    def __init__(self):
        self.folders, self.downloads = {}, 0

    def put(self, folder=FOLDER, texts=TEXTS, stamp="a", **more):
        self.folders[folder] = {"v.mp4": stamp, "textos.json": json.dumps(texts), **more}

    def __call__(self, args):
        if args[0] == "mkdir":
            return ""
        if args[0] == "lsjson" and args[1] == "--dirs-only":
            return json.dumps([{"Name": name} for name in self.folders])
        folder, _, name = args[-1 if args[0] != "copyto" else 1].removeprefix("hermesdrive:Serie/").partition("/")
        if args[0] == "lsjson":
            return json.dumps([{"Name": n, "Size": 1, "ModTime": v} for n, v in self.folders[folder].items()])
        if args[0] == "cat":
            return self.folders[folder][name]
        self.downloads += 1
        Path(args[2]).write_bytes(b"\xff\xd8")
        return ""


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    for key, value in {"TELEGRAM_ALLOWED_USERS": "7", "SHORTS_PUBLISH_MODE": "live", "META_PUBLISH_MODE": "live",
                       "META_PAGE_ID": "1", "META_PAGE_ACCESS_TOKEN": "t", "META_IG_USER_ID": "2",
                       "YOUTUBE_CLIENT_ID": "c", "YOUTUBE_CLIENT_SECRET": "s", "YOUTUBE_REFRESH_TOKEN": "r"}.items():
        monkeypatch.setenv(key, value)
    drive, sent = Drive(), []
    monkeypatch.setattr(serie.flow_inbox, "_rclone", drive)
    monkeypatch.setattr(series, "_check_short", lambda path: 42.0)
    monkeypatch.setattr(serie, "_run_now", lambda: None)
    monkeypatch.setattr(meta, "scheduled_texts", list)
    monkeypatch.setattr(meta, "page_posts", list)
    monkeypatch.setattr(meta, "ig_media", list)

    def send(net):
        def post(*args, **kwargs):
            sent.append(net)
            return {"id": net, "url": f"https://{net}.example/1"}
        return post

    monkeypatch.setattr(youtube, "upload", send("youtube"))
    monkeypatch.setattr(meta, "facebook_reel", send("facebook"))
    monkeypatch.setattr(meta, "instagram", send("instagram"))
    serie.switch_on(date(2026, 12, 29))
    drive.sent = sent
    return drive


def say(text, user="7", platform="telegram"):
    return serie.on_message(platform=platform, source={"user_id": user}, text=text)


def test_it_goes_out_once_and_only_after_his_answer(world):
    world.put()
    assert "«publica V1»" in serie.advance()
    assert serie.advance() == "" and world.sent == []
    assert "Apuntado" in say("Publica v1.")["reply"]
    done = serie.advance()
    assert world.sent == ["youtube", "facebook", "instagram"] and "https://facebook.example/1" in done
    assert serie.advance() == "" and len(world.sent) == 3
    assert "no cambio nada" in say("publica V1")["reply"]


@pytest.mark.parametrize("text, user, platform", [("publica V1", "8", "telegram"), ("publica V1", "7", "discord"),
                                                  ("publica V1 pero mañana", "7", "telegram"), ("¿publica V1?", "7", "telegram")])
def test_anything_else_is_not_an_answer(world, text, user, platform):
    world.put()
    serie.advance()
    assert say(text, user, platform) is None
    assert serie.advance() == "" and world.sent == []


def test_an_answer_is_only_good_for_the_files_he_was_shown(world):
    world.put()
    serie.advance()
    say("publica V1")
    world.put(stamp="b")
    assert "«publica V1»" in serie.advance() and world.sent == []
    assert serie.advance() == "" and world.sent == []


def test_discarded_and_dated_videos(world):
    world.put("a")
    world.put("b", {**TEXTS, "fecha": "2099-01-01 20:00"})
    serie.advance()
    say("descarta V1")
    assert "01-01 a las 20:00" in say("publica V2")["reply"]
    assert serie.advance() == "" and world.sent == []


def test_what_the_other_project_posted_is_not_repeated(world, monkeypatch):
    monkeypatch.setattr(meta, "page_posts", lambda: [{"id": "9", "url": "https://fb/9", "text": "Escribe WEB, y te paso el enlace"}])
    world.put()
    serie.advance()
    say("publica V1")
    assert "https://fb/9 (ya estaba)" in serie.advance() and world.sent == ["youtube", "instagram"]


def test_one_still_scheduled_elsewhere_stops_it_and_is_said_once(world, monkeypatch):
    monkeypatch.setattr(meta, "scheduled_texts", lambda: [TEXTS["redes"]["facebook"]])
    world.put()
    serie.advance()
    say("publica V1")
    assert "ya está programado" in serie.advance() and serie.advance() == "" and world.sent == []


def test_only_the_networks_it_asks_for(world):
    world.put(texts={**TEXTS, "publicar_en": ["facebook"]})
    serie.advance()
    say("publica V1")
    serie.advance()
    assert world.sent == ["facebook"]
    assert not {"youtube", "instagram"} & set(serie._load()["videos"][FOLDER])


def test_a_retry_sends_only_what_is_left_and_the_third_failure_waits_for_him(world, monkeypatch):
    def refuse(*args, **kwargs):
        raise meta.MetaError("no")

    works = meta.facebook_reel
    monkeypatch.setattr(meta, "facebook_reel", refuse)
    world.put()
    serie.advance()
    say("publica V1")
    assert serie.advance() == "" == serie.advance()
    assert "no se ha podido publicar" in serie.advance() and serie.advance() == ""
    monkeypatch.setattr(meta, "facebook_reel", works)
    say("publica V1")
    serie.advance()
    assert world.sent == ["youtube", "facebook", "instagram"]


def test_instagram_still_processing_is_finished_later(world, monkeypatch):
    answers = [{"pending": "p1"}, {"id": "i", "url": "https://ig/1"}]
    asked = []
    monkeypatch.setattr(meta, "instagram", lambda *a, pending_container=None, **k: asked.append(pending_container) or answers.pop(0))
    world.put()
    serie.advance()
    say("publica V1")
    assert serie.advance() == ""
    assert "https://ig/1" in serie.advance() and asked == [None, "p1"] and world.sent == ["youtube", "facebook"]


def test_the_warnings_he_must_see(world):
    world.put(texts={**TEXTS, "titulo": "Una langosta en Ourense", "redes": {"facebook": "Mira.", "instagram": "Mira."}})
    said = serie.advance()
    assert "«Ourense»" in said and "No pide que escriban WEB (Facebook, Instagram)" in said


def test_a_bad_folder_is_said_once_and_does_not_stop_the_next(world, monkeypatch):
    world.put("a", {**TEXTS, "titulo": "x"})
    world.put("b")
    world.folders["c"] = {"v.mp4": "still uploading"}
    said = serie.advance()
    assert "titulo" in said and "«publica V1»" in said
    assert serie.advance() == ""


def test_a_video_that_cannot_go_out_is_not_downloaded_every_hour(world, monkeypatch):
    def flat(path):
        raise series.SeriesError("not vertical")

    monkeypatch.setattr(series, "_check_short", flat)
    world.put()
    assert "not vertical" in serie.advance() and serie.advance() == "" and world.downloads == 1


def test_switched_off_it_does_nothing(world):
    serie._ledger_path().unlink()
    world.put()
    assert serie.advance() == "" == serie.report() and say("publica V1") is None


def _row(net, day, reach, text="Uno", watched=9.4):
    return {"red": net, "fecha": day, "tipo": "reel" if net == "facebook" else "VIDEO", "alcance": reach, "texto": text,
            "enlace": "u", "comentarios": 2, "segundos": watched,
            "duracion": 24.0 if net == "facebook" else None}


@pytest.fixture
def results(world, monkeypatch):
    rows = [_row("facebook", "2026-12-30", 14940), _row("facebook", "2027-01-02", 213, "Dos"),
            _row("facebook", "2026-12-20", 9, "Antes"), _row("instagram", "2026-12-30", None, watched=None)]
    monkeypatch.setattr(meta, "post_metrics", lambda days, with_text, with_watch: rows)
    monkeypatch.setattr(youtube_analytics, "channel_videos", lambda end: [
        {"title": "Uno", "published": "2026-12-30", "views": 119, "averageViewPercentage": 61.2}])
    return lambda days: monkeypatch.setattr(serie, "_now", lambda: datetime(2026, 12, 29, tzinfo=UTC) + timedelta(days=days))


def test_the_report_holds_the_videos_against_both_goals(results):
    results(6)
    said = serie.report()
    assert "semana 1 de 4" in said and "14.940 personas, 9 de 24 s vistos" in said and "Antes" not in said
    assert "visto un 39% de media" in said
    assert "sin dato personas" in said and "61 % visto" in said
    assert "1 de 1 (mediana 14.940)" in said  # the one of two days ago is not judged yet
    assert "el chat no da cifras y 0 enlaces" in said


def test_the_last_report_says_what_was_agreed(results, tmp_path):
    from hermes_cli.bl_metrics import store

    results(28)
    store.save(store.path(tmp_path, store.OWN_HOST, store.CHATS), {"series": {"chats_facebook": {"2026-12-28": 9, "2027-01-03": 1}}})
    assert "resultado final" in (said := serie.report()) and "1 de 2" in said
    assert "Lo acordado es parar: faltan conversaciones." in said
    results(40)
    assert serie.report() == ""


def test_switching_on_twice_changes_nothing(world, monkeypatch, capsys):
    from cron.jobs import list_jobs
    from scripts import serie_langosta

    assert serie_langosta.main(["activar"]) == 0 == serie_langosta.main(["activar"])
    jobs = [job for job in list_jobs(include_disabled=True) if "langosta" in job["name"]]
    assert len(jobs) == 2 and all(job["no_agent"] for job in jobs)
    assert serie._load()["inicio"] == "2026-12-29"
