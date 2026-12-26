"""The verdict on an SEO change: compared with the rest of the site, and honest without data."""

from datetime import date, timedelta

import pytest

from tools import seo_learning as learning

CHANGED = date(2026, 11, 1)


def series(before: int, after: int) -> dict[date, int]:
    """``before`` impressions a day in the 28 days before the change, ``after`` in the 28 after."""
    days = {CHANGED - timedelta(days=n): before for n in range(1, 29)}
    return days | {CHANGED + timedelta(days=n): after for n in range(1, 29)}


@pytest.mark.parametrize(("page", "site", "expected"), [
    ((10, 20), (100, 110), learning.MEJORA),
    ((20, 10), (100, 90), learning.EMPEORA),
    ((10, 10), (100, 100), learning.NEUTRAL),
    # Everything halved, the page included: Google, not the change.
    ((20, 10), (200, 100), learning.NEUTRAL),
    # The site collapsed and the page held: that IS an improvement against the rest.
    ((10, 10), (200, 60), learning.MEJORA),
    # A page that did not exist before has no "before": the 17 false successes of the old loop.
    ((0, 5), (100, 105), learning.SIN_DATOS),
    ((1, 0), (100, 100), learning.SIN_DATOS),
    # biglobster.top in December: the rest of the site has no impressions to compare with.
    ((2, 2), (2, 2), learning.SIN_DATOS),
])
def test_the_page_is_judged_against_the_rest_of_the_site(page, site, expected):
    assert learning.judge(series(*page), series(*site), CHANGED)["resultado"] == expected


def test_a_small_wobble_is_not_a_result():
    page = {CHANGED - timedelta(days=2): 20, CHANGED + timedelta(days=2): 26}
    assert learning.judge(page, series(100, 100), CHANGED)["resultado"] == learning.NEUTRAL


def test_it_waits_for_the_whole_window_and_the_days_google_has_not_counted():
    assert not learning.ready(CHANGED, CHANGED + timedelta(days=30))
    assert learning.ready(CHANGED, CHANGED + timedelta(days=31))


def test_a_kind_is_paused_only_after_several_bad_results():
    def counts(*results):
        return learning.tally({"tipo": "titulo", "resultado": r} for r in results)["titulo"]

    bad, good, same, none = learning.EMPEORA, learning.MEJORA, learning.NEUTRAL, learning.SIN_DATOS
    assert not learning.paused(counts(bad))
    assert not learning.paused(counts(bad, bad, none, none))
    assert learning.paused(counts(bad, bad, same, same))
    assert not learning.paused(counts(bad, bad, good, good))


def test_a_change_not_judged_yet_counts_for_nothing():
    assert learning.tally([{"tipo": "titulo"}, {"tipo": "titulo", "resultado": None}]) == {}
