"""The accounts' own daily figures, for ``/control/metricas``."""
import pytest

from plugins.shorts.social import meta, youtube, youtube_analytics


class Answer:
    def __init__(self, body, status=200):
        self.body, self.status_code, self.text = body, status, ""

    def json(self):
        return self.body


class Client:
    def __init__(self, answer):
        self.answer, self.asked = answer, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return None

    def get(self, url, params=None, headers=None):
        self.asked.append((url, params))
        return self.answer(url, params)


@pytest.fixture
def keys(monkeypatch):
    for name, value in {"META_PAGE_ID": "11", "META_PAGE_ACCESS_TOKEN": "t", "META_IG_USER_ID": "22"}.items():
        monkeypatch.setenv(name, value)


def _series(name, *values):
    return {"data": [{"name": name, "values": [{"value": v, "end_time": at} for at, v in values]}]}


def test_meta_gives_each_day_its_own_value(keys, monkeypatch):
    def answer(url, params):
        if params.get("fields"):
            return Answer({"followers_count": 120 if "/22" in url else 90})
        # Meta stamps a day with the moment it ended, midnight in California.
        return Answer(_series(params["metric"], ("2026-12-27T08:00:00+0000", 5), ("2026-12-28T08:00:00+0000", 0)))

    client = Client(answer)
    monkeypatch.setattr(meta, "_client", lambda: client)
    series, followers = meta.account_metrics()
    assert series == {"facebook_views": {"2026-12-26": 5, "2026-12-27": 0}, "instagram_reach": {"2026-12-26": 5, "2026-12-27": 0}}
    assert followers == {"facebook": 90, "instagram": 120}
    assert all(p["until"] - p["since"] <= 30 * 86400 for _url, p in client.asked if "since" in p)


def test_a_metric_meta_refuses_costs_only_itself_and_all_refused_raises(keys, monkeypatch):
    def refuse(url, params):
        if params.get("metric") == "reach":
            return Answer(_series("reach", ("2026-12-28T08:00:00+0000", 7)))
        return Answer({"error": {"message": "no", "code": 100}}, 400)

    monkeypatch.setattr(meta, "_client", lambda: Client(refuse))
    assert meta.account_metrics() == ({"instagram_reach": {"2026-12-27": 7}}, {})
    monkeypatch.setattr(meta, "_client", lambda: Client(lambda *a: Answer({"error": {"message": "no", "code": 190}}, 400)))
    with pytest.raises(meta.MetaError):
        meta.account_metrics()


@pytest.mark.parametrize("hidden, expected", [(False, 50), (True, None)])
def test_youtube_gives_the_channels_days_and_subscribers(monkeypatch, hidden, expected):
    def answer(url, params):
        if url == youtube_analytics.REPORTS_URL:
            assert params["dimensions"] == "day"
            assert params["metrics"].split(",")[:3] == ["views", "estimatedMinutesWatched", "averageViewDuration"]
            return Answer({"rows": [["2026-12-25", 12, 4, 20, 55.5, 1, 0], ["2026-12-26", 3, 1, 15, 40, 0, 0]]})
        return Answer({"items": [{"statistics": {"subscriberCount": "50", "hiddenSubscriberCount": hidden}}]})

    monkeypatch.setattr(youtube_analytics, "_client", lambda: Client(answer))
    monkeypatch.setattr(youtube, "access_token", lambda client: "t")
    assert youtube_analytics.channel_days("2026-12-01", "2026-12-28") == (
        {"2026-12-25": {"views": 12, "estimatedMinutesWatched": 4, "averageViewDuration": 20, "averageViewPercentage": 55.5, "likes": 1, "shares": 0},
         "2026-12-26": {"views": 3, "estimatedMinutesWatched": 1, "averageViewDuration": 15, "averageViewPercentage": 40, "likes": 0, "shares": 0}},
        expected)


def test_youtube_names_its_most_seen_public_videos(monkeypatch):
    def answer(url, params):
        if url == youtube_analytics.REPORTS_URL:
            assert (params["startDate"], params["dimensions"]) == ("2026-05-01", "video")
            return Answer({"rows": [["a", 90, 21, 60.5, 4, 1], ["b", 50, 10, 30, 0, 0]]})
        if url == youtube.VIDEOS_URL:
            return Answer({"items": [{"id": name, "snippet": {"title": f"Vídeo {name}", "publishedAt": "2026-06-02T10:00:00Z"},
                                      "status": {"privacyStatus": state}} for name, state in (("a", "public"), ("b", "private"))]})
        return Answer({"items": [{"snippet": {"publishedAt": "2026-05-01T08:00:00Z"}}]})

    monkeypatch.setattr(youtube_analytics, "_client", lambda: Client(answer))
    monkeypatch.setattr(youtube, "access_token", lambda client: "t")
    assert youtube_analytics.channel_videos("2026-12-28") == [
        {"video": "a", "views": 90, "averageViewDuration": 21, "averageViewPercentage": 60.5, "likes": 4, "shares": 1,
         "title": "Vídeo a", "published": "2026-06-02"}]


def test_seconds_watched_and_scheduled_texts(keys, monkeypatch):
    def answer(url, params):
        if url.endswith("/scheduled_posts"):
            return Answer({"data": [{"message": "Uvas"}, {}]})
        if params.get("fields") == "length":
            return Answer({"length": 24.4} if url.endswith("/55") else {"error": {"message": "no", "code": 100}},
                          200 if url.endswith("/55") else 400)
        return Answer({"data": [{"name": params["metric"], "period": "day", "values": [{"value": 0}]},
                                {"name": params["metric"], "period": "lifetime", "values": [{"value": 7284}]}]})

    client = Client(answer)
    monkeypatch.setattr(meta, "_client", lambda: client)
    assert meta.scheduled_texts() == ["Uvas", ""]
    assert meta._watched(client, {"id": "9"}, True, "55") == {"segundos": 7.284, "duracion": 24.4}
    assert meta._watched(client, {"id": "9"}, True, "56") == {"segundos": 7.284, "duracion": None}
    assert meta._watched(client, {"id": "9"}, True) == {"segundos": 7.284, "duracion": None}
    assert meta._watched(client, {"id": "9"}, False) == {}
