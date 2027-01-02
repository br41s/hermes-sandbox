"""A Site Launch run that published nothing fails (cron/fork_ext/site_launch_check.py)."""

from cron.fork_ext.site_launch_check import NOTHING_PUBLISHED, SITE_LAUNCH_SOURCE, checked, unsilenced

SITE = "https://cliente.example"
JOB = {"id": "abc", "prompt_source": SITE_LAUNCH_SOURCE}


class FakeSite:
    def __init__(self):
        self.config = {"company_name": "Smart", "page_index_title": "", "page_quienes_desc": ""}
        self.posts = []

    def get(self, url):
        if url.endswith("/api/site/config"):
            return dict(self.config)
        if url.endswith("/api/blog/posts"):
            return list(self.posts)
        raise AssertionError(url)


def _run(site, job=JOB, writes=None, result=(True, "doc", "✅ Web puesta en marcha", None), home=None):
    def run():
        if writes:
            writes(site)
        return result
    return checked(job, run, site_url=lambda: SITE, get=site.get, home=lambda: home)


def test_a_run_that_wrote_a_page_keeps_its_result():
    site = FakeSite()
    out = _run(site, writes=lambda s: s.config.update(page_index_title="Hola"))
    assert out == (True, "doc", "✅ Web puesta en marcha", None)


def test_a_run_that_only_published_the_post_keeps_its_result():
    site = FakeSite()
    out = _run(site, writes=lambda s: s.posts.append({"id": 1, "slug": "lanzamiento"}))
    assert out[0] is True


def test_a_run_that_published_nothing_fails_and_says_so():
    site = FakeSite()
    success, _doc, report, error = _run(site)
    assert success is False
    assert error == NOTHING_PUBLISHED.format(site=SITE)
    assert report.startswith(error) and "✅ Web puesta en marcha" in report


def test_a_silenced_failure_report_is_delivered():
    site = FakeSite()
    result = (True, "doc", "[SILENT]\nNo pude publicar: falta bl_site_publish.", None)
    out = _run(site, writes=lambda s: s.config.update(page_index_title="x"), result=result)
    assert out[2] == "No pude publicar: falta bl_site_publish."


def test_a_bare_silent_stays_silent_text():
    assert unsilenced("[SILENT]") == "[SILENT]"
    assert unsilenced("[SILENT] nada que hacer") == "nada que hacer"
    assert unsilenced("Informe\n[SILENT]") == "Informe"


def test_an_unreadable_site_is_not_judged():
    def broken(url):
        raise RuntimeError("down")
    out = checked(JOB, lambda: (True, "doc", "ok", None), site_url=lambda: SITE, get=broken, home=lambda: None)
    assert out == (True, "doc", "ok", None)


def test_a_failed_run_keeps_its_own_error():
    site = FakeSite()
    out = _run(site, result=(False, "doc", "", "boom"))
    assert out == (False, "doc", "", "boom")


def test_other_jobs_are_untouched():
    calls = []

    def get(url):
        calls.append(url)
        return {}
    out = checked({"id": "x", "prompt_source": "gap-hunter/x.prompt"}, lambda: (True, "", "[SILENT]", None),
                  site_url=lambda: SITE, get=get)
    assert out == (True, "", "[SILENT]", None) and not calls


def test_the_panel_token_left_in_scratch_is_removed(tmp_path):
    token = tmp_path / "cache" / "scratch" / "jwt.txt"
    token.parent.mkdir(parents=True)
    token.write_text("eyJ...")
    site = FakeSite()
    _run(site, writes=lambda s: s.config.update(page_index_title="x"), home=tmp_path)
    assert not token.exists()


def _told(report):
    site, told = FakeSite(), []
    checked(JOB, lambda: site.config.update(page_index_title="x") or (True, "doc", report, None),
            site_url=lambda: SITE, get=site.get, home=lambda: None, notify=told.append)
    return told


def test_a_site_written_without_reading_the_old_one_is_told():
    [notice] = _told("✅ Web puesta en marcha\n- **WEB ANTERIOR NO LEÍDA:** https://antes.example, HTTP 500\n- Idiomas: es")
    assert SITE in notice and "https://antes.example, HTTP 500" in notice
    assert _told("✅ Web puesta en marcha\n- Material de origen: config + web anterior") == []


def test_a_notice_that_fails_keeps_the_runs_result():
    def broken(_text):
        raise RuntimeError("telegram")
    site = FakeSite()
    out = checked(JOB, lambda: site.config.update(page_index_title="x") or (True, "doc", "WEB ANTERIOR NO LEÍDA: x", None),
                  site_url=lambda: SITE, get=site.get, home=lambda: None, notify=broken)
    assert out[0] is True
