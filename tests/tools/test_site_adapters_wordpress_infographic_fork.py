"""The Infographic Engineer on a WordPress profile: ``site_infographic``.

What these pin, in order of blast radius:

1. Nothing reaches the post but the figure the tool built from sanitised markup; a figure
   the sanitiser or the validator had to touch is refused, and nothing is written.
2. Only agent-written posts; the owner's are left alone and counted.
3. The post body outside the inserted block is byte-for-byte what WordPress returned, the
   block never lands after the FAQ, and a post that changed meanwhile is not written.
4. Delivery follows ``unfiltered_html``: inline SVG with it, one image plus alt text and a
   data list without it; WordPress altering the figure on save puts the old body back.
5. The ledger in the profile home is the done marker; the next run moves on.
6. Never the network: a fake transport answers every request.
"""

import io
import json
import re

import pytest
from PIL import Image

from tools import site_infographic_tool as tool
from tools.site_adapters import wordpress as wp
from tools.site_adapters import wordpress_infographic as wpi
from tools.site_adapters.wordpress import AGENT_MARKER, content_hash

from tests.tools.test_site_adapters_wordpress_fork import ADMIN, SITE, FakeWP

SVG = (
    '<svg viewBox="0 0 800 400" role="img" aria-labelledby="g-t g-d"><title id="g-t">Ventas por canal</title>'
    '<desc id="g-d">La tienda online vende el doble que la tienda física.</desc>'
    '<rect x="40" y="120" width="600" height="60" rx="8" fill="#B8391C"/>'
    '<text x="56" y="160" font-size="22" fill="#FFFFFF">Online 60</text>'
    '<rect x="40" y="220" width="300" height="60" rx="8" fill="#5B6375"/>'
    '<text x="56" y="260" font-size="22" fill="#FFFFFF">Física 30</text>'
    '<text x="40" y="80" font-size="28" font-weight="600" fill="#111318">Ventas por canal</text></svg>'
)
TABLE = "<table><thead><tr><th scope=\"col\">Canal</th><th>Ventas</th></tr></thead><tbody><tr><td>Online</td><td>60</td></tr></tbody></table>"
AGENT_BODY = (AGENT_MARKER + "\n<p>Intro.</p>\n<h2>Canales de venta</h2>\n<p>Texto con <em>énfasis</em>.</p>\n"
              "<h2>Cómo elegir</h2>\n<p>Más.</p>\n<h2>Preguntas frecuentes</h2>\n<h3>¿Cuánto cuesta?</h3>\n<p>Poco.</p>\n")
OWNER_BODY = "<!-- wp:paragraph --><p>Escrito por la dueña.</p><!-- /wp:paragraph -->"
EDITOR = {"id": 2, "capabilities": {"edit_posts": True, "publish_posts": True, "upload_files": True}}
UNFILTERED = {"id": 1, "capabilities": {**ADMIN["capabilities"], "unfiltered_html": True}}
HOME_HTML = (b"<html><head><style id='global-styles-inline-css'>:root{--wp--preset--color--base:#ffffff;"
             b"--wp--preset--color--contrast:#111111;--wp--preset--color--accent:#b0ba1c;}</style></head></html>")


def post(pid, body, status="publish", title="Artículo"):
    return {"id": pid, "slug": f"post-{pid}", "status": status, "link": f"{SITE}/post-{pid}/",
            "title": {"raw": f"{title} {pid}"}, "content": {"raw": body}}


class Site(FakeWP):
    """FakeWP plus the public home page, posts that change on write, and media uploads."""

    def __init__(self, posts, me=UNFILTERED, home=HOME_HTML, keep=lambda body: body):
        self.posts = {p["id"]: p for p in posts}
        self.keep = keep  # what WordPress's own filters leave of a written body
        super().__init__({("GET", "/wp/v2/users/me"): me, ("GET", "/wp/v2/posts"): self._list,
                          ("POST", "/wp/v2/media"): {"id": 77, "source_url": f"{SITE}/wp-content/uploads/bl-x.webp"},
                          ("POST", "/wp/v2/media/77"): {"id": 77}})
        for pid in self.posts:
            self.routes[("GET", f"/wp/v2/posts/{pid}")] = lambda req, pid=pid: self.posts[pid]
            self.routes[("POST", f"/wp/v2/posts/{pid}")] = lambda req, pid=pid: self._write(pid, req)
        self.home = home

    def _list(self, _req):
        return list(self.posts.values())

    def _write(self, pid, req):
        body = json.loads(req["body"])["content"]
        self.posts[pid] = {**self.posts[pid], "content": {"raw": self.keep(body)}}
        return self.posts[pid]

    def __call__(self, method, url, headers, body):
        if url == SITE + "/":
            assert "Authorization" not in headers, "the public page is read without credentials"
            return 200, {}, self.home
        return super().__call__(method, url, headers, body)

    def writes(self, pid):
        return [json.loads(c["body"])["content"] for c in self.sent("POST", f"/wp/v2/posts/{pid}")]


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv("HERMES_HOME", str(tmp_path))
    values = {"SITE_PLATFORM": "wordpress", "BL_SITE_URL": SITE,
              "WP_USERNAME": "agentes", "WP_APP_PASSWORD": "abcd efgh ijkl mnop"}
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: values.get(key))
    return tmp_path


def wire(monkeypatch, fake):
    real = wp.site_from_profile
    monkeypatch.setattr(wpi, "site_from_profile", lambda: real(transport=fake))
    return fake


def call(**args):
    return json.loads(tool.site_infographic(args))


def ready(monkeypatch, fake):
    """Wire the fake and run candidates once, as every run starts (it stores the palette)."""
    wire(monkeypatch, fake)
    return call(action="candidates")


def args(pid=1, **extra):
    base = {"post_id": str(pid), "format": "svg", "svg": SVG, "before_heading": "Cómo elegir",
            "caption": "Online ya vende el doble.", "schematic": "QUANTITY", "archetype": "HERO BAND"}
    return {**base, **extra}


# ── platform ────────────────────────────────────────────────────────────────

def test_it_runs_on_wordpress_profiles_only(home, monkeypatch):
    monkeypatch.setattr("hermes_cli.config.get_env_value", lambda key: {"BL_SITE_URL": SITE}.get(key))
    result = call(action="candidates")
    assert "wordpress sites only" in result["error"]


def test_an_unknown_action_is_refused(home, monkeypatch):
    wire(monkeypatch, Site([]))
    assert "Unknown action" in call(action="update_blog_post")["error"]


# ── candidates ──────────────────────────────────────────────────────────────

def test_candidates_lists_agent_posts_only_and_counts_the_owners(home, monkeypatch):
    fake = Site([post(1, OWNER_BODY), post(2, AGENT_BODY), post(3, AGENT_BODY + '<figure class="article-infographic">x</figure>'),
                 post(4, AGENT_BODY, status="draft")])
    result = ready(monkeypatch, fake)
    assert [c["id"] for c in result["candidates"]] == [2, 4]
    assert result["owner_posts_left_alone"] == 1 and result["done_or_skipped"] == 1
    assert result["delivery"] == "inline_svg"
    listing = fake.sent("GET", "/wp/v2/posts")[0]["query"]
    assert listing["order"] == "asc" and listing["orderby"] == "date"


def test_the_palette_comes_from_the_themes_own_brand_colour(home, monkeypatch):
    result = ready(monkeypatch, Site([]))
    palette = result["palette"]
    assert palette["accent"] == "#B0BA1C" and palette["accent_source"] == "--wp--preset--color--accent"
    for role in ("ground", "ink", "slate", "atext", "deep", "on_accent", "pale"):
        assert palette[role].startswith("#"), role
    assert wpi.load_ledger()["palette"]["accent"] == "#B0BA1C"


def test_no_brand_colour_means_a_neutral_palette_never_someone_elses(home, monkeypatch):
    result = ready(monkeypatch, Site([], home=b"<style>:root{--wp--preset--color--accent:#ffffff;--x:#b8391c}</style>"))
    assert result["palette"]["accent"] == wpi._NEUTRAL_ACCENT
    assert "neutral" in result["palette"]["accent_source"]


@pytest.mark.parametrize("html, expected", [
    (":root{--wp--preset--color--primary:#0a7cff}", "#0A7CFF"),
    (":root{--ast-global-color-0:#c33}", "#CC3333"),
    (":root{--accent:#222222;--wp--preset--color--secondary:#e07a00}", "#E07A00"),  # grey is not a brand colour
    (":root{--wp--preset--color--accent:#aa0000} :root{--wp--preset--color--accent:#00aa55}", "#00AA55"),
])
def test_find_accent_reads_the_common_theme_variables(html, expected):
    assert wpi.find_accent(f"<style>{html}</style>")[0] == expected


def test_without_unfiltered_html_the_graphic_ships_as_an_image(home, monkeypatch):
    result = ready(monkeypatch, Site([post(1, AGENT_BODY)], me=EDITOR))
    assert result["delivery"] == "png"


# ── check ───────────────────────────────────────────────────────────────────

def test_check_passes_a_clean_figure_and_writes_nothing(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    result = call(action="check", **args())
    assert result["ok"] is True and result["findings"] == []
    assert result["content_hash"] == content_hash(AGENT_BODY)
    assert fake.writes(1) == [] and fake.sent("POST", "/wp/v2/media") == []


def test_check_reports_what_the_sanitiser_removed(home, monkeypatch):
    ready(monkeypatch, Site([post(1, AGENT_BODY)]))
    bad = SVG.replace("<rect ", '<rect onload="alert(1)" ', 1).replace("</svg>", "<script>alert(1)</script></svg>")
    result = call(action="check", **args(svg=bad))
    assert result["ok"] is False
    assert any("onload" in f for f in result["findings"]) and any("<script>" in f for f in result["findings"])


def test_check_reports_the_validators_findings(home, monkeypatch):
    ready(monkeypatch, Site([post(1, AGENT_BODY)]))
    result = call(action="check", **args(svg=SVG.replace('viewBox="0 0 800 400"', 'viewBox="0 0 600 400"')))
    assert result["ok"] is False and any("800" in f for f in result["findings"])


@pytest.mark.parametrize("heading, message", [
    ("No existe", "exactly one h2/h3"),
    ("¿Cuánto cuesta?", "after the FAQ"),
])
def test_the_anchor_must_be_a_real_heading_above_the_faq(home, monkeypatch, heading, message):
    ready(monkeypatch, Site([post(1, AGENT_BODY)]))
    assert message in call(action="check", **args(before_heading=heading))["error"]


def test_inserting_right_above_the_faq_is_allowed(home, monkeypatch):
    ready(monkeypatch, Site([post(1, AGENT_BODY)]))
    assert call(action="check", **args(before_heading="Preguntas frecuentes"))["ok"] is True


def test_an_owners_post_is_refused_even_by_id(home, monkeypatch):
    fake = Site([post(1, OWNER_BODY.replace("<p>", "<h2>Canales de venta</h2><p>", 1))])
    ready(monkeypatch, fake)
    result = call(action="insert", **args(before_heading="Canales de venta", base_hash=content_hash(OWNER_BODY)))
    assert "written by the site's owner" in result["error"]
    assert fake.writes(1) == []


# ── insert ──────────────────────────────────────────────────────────────────

def test_insert_with_unfiltered_html_puts_the_sanitised_svg_on_the_page(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    result = call(action="insert", **args(base_hash=content_hash(AGENT_BODY)))
    assert result["success"] is True and result["delivery"] == "inline_svg" and result["image"] is None
    (written,) = fake.writes(1)
    pos = AGENT_BODY.index("<h2>Cómo elegir")
    block = written[pos:written.index("<h2>Cómo elegir")]
    assert written[:pos] == AGENT_BODY[:pos] and written[pos + len(block):] == AGENT_BODY[pos:], "prose untouched"
    assert block.startswith('\n<figure class="article-infographic">') and "<svg xmlns=" in block
    assert 'font-family="Inter, Arial, Helvetica, sans-serif"' in block
    assert "<figcaption>Online ya vende el doble.</figcaption>" in block
    assert fake.sent("POST", "/wp/v2/media") == [], "no plates, so no image to upload"
    entry = wpi.load_ledger()["posts"]["1"]
    assert entry["status"] == "done" and entry["schematic"] == "QUANTITY"


def test_the_next_run_moves_on_and_names_the_previous_graphic(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY), post(2, AGENT_BODY)])
    ready(monkeypatch, fake)
    call(action="insert", **args(base_hash=content_hash(AGENT_BODY)))
    fake.posts[1]["content"]["raw"] = AGENT_BODY  # even if the figure were later removed by hand
    result = call(action="candidates")
    assert [c["id"] for c in result["candidates"]] == [2]
    assert result["previous"]["schematic"] == "QUANTITY" and result["previous"]["archetype"] == "HERO BAND"
    assert "already has a graphic" in call(action="check", **args())["error"]


def test_insert_refuses_any_finding_and_writes_nothing(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    result = call(action="insert", **args(svg=SVG.replace("<rect ", '<rect style="fill:url(x)" ', 1),
                                          base_hash=content_hash(AGENT_BODY)))
    assert "Nothing was written" in result["error"] and "style" in result["error"]
    assert fake.writes(1) == [] and fake.sent("POST", "/wp/v2/media") == []
    assert wpi.load_ledger()["posts"] == {}


def test_insert_needs_the_hash_of_the_body_it_was_built_on(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    assert "base_hash" in call(action="insert", **args(base_hash="stale"))["error"]
    assert fake.writes(1) == []


def test_a_post_edited_during_the_run_is_not_overwritten(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    reads = {"n": 0}
    original = fake.routes[("GET", "/wp/v2/posts/1")]

    def edited_after_first_read(req):
        reads["n"] += 1
        if reads["n"] > 1:
            fake.posts[1]["content"]["raw"] = AGENT_BODY + "<p>Añadido por otro agente.</p>"
        return original(req)

    fake.routes[("GET", "/wp/v2/posts/1")] = edited_after_first_read
    result = call(action="insert", **args(base_hash=content_hash(AGENT_BODY)))
    assert "changed while you worked" in result["error"] and fake.writes(1) == []


def test_wordpress_stripping_the_svg_puts_the_post_back(home, monkeypatch):
    """A filter (a security plugin, a multisite) can strip <svg> despite unfiltered_html."""
    fake = Site([post(1, AGENT_BODY)], keep=lambda body: re.sub(r"<svg.*?</svg>", "", body, flags=re.DOTALL))
    ready(monkeypatch, fake)
    result = call(action="insert", **args(base_hash=content_hash(AGENT_BODY)))
    assert "put back exactly as it was" in result["error"]
    assert fake.writes(1)[-1] == AGENT_BODY and fake.posts[1]["content"]["raw"] == AGENT_BODY
    assert wpi.load_ledger()["posts"] == {}


def test_a_table_ships_to_any_author(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)], me=EDITOR)
    ready(monkeypatch, fake)
    result = call(action="insert", **args(format="table", table=TABLE, svg=None, base_hash=content_hash(AGENT_BODY)))
    assert result["success"] is True and result["delivery"] == "table"
    (written,) = fake.writes(1)
    assert f'<figure class="article-infographic article-infographic--table">{TABLE}<figcaption>' in written


# ── delivery png ────────────────────────────────────────────────────────────

def _stub_raster(monkeypatch):
    seen = {}

    def rasterise(svg, height, ground):
        seen["svg"], seen["height"] = svg, height
        return ground

    monkeypatch.setattr(wpi, "rasterise", rasterise)
    return seen


def test_without_unfiltered_html_the_svg_becomes_an_image_with_alt_and_data(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)], me=EDITOR)
    ready(monkeypatch, fake)
    seen = _stub_raster(monkeypatch)
    result = call(action="insert", **args(base_hash=content_hash(AGENT_BODY), alt="Barras: online 60, física 30.",
                                          summary=["Online: 60 ventas", "Física: 30 ventas"]))
    assert result["success"] is True and result["delivery"] == "png"
    assert seen["height"] == 400 and seen["svg"].startswith("<svg xmlns=")
    upload = fake.sent("POST", "/wp/v2/media")[0]
    assert upload["headers"]["Content-Type"] == "image/webp"
    assert Image.open(io.BytesIO(upload["body"])).size == (1600, 800)
    assert fake.json_sent("POST", "/wp/v2/media/77") == {"alt_text": "Barras: online 60, física 30."}
    (written,) = fake.writes(1)
    assert "<svg" not in written
    assert (f'<img src="{SITE}/wp-content/uploads/bl-x.webp" alt="Barras: online 60, física 30." '
            'width="800" height="400" loading="lazy">') in written
    assert "<li>Online: 60 ventas</li><li>Física: 30 ventas</li>" in written


def test_an_image_graphic_needs_alt_text_and_a_data_list(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)], me=EDITOR)
    ready(monkeypatch, fake)
    _stub_raster(monkeypatch)
    assert "'summary'" in call(action="check", **args(alt="Barras."))["error"]
    assert "'alt'" in call(action="check", **args(summary=["a", "b"]))["error"]
    assert fake.sent("POST", "/wp/v2/media") == []


@pytest.mark.skipif(not wpi.inter_fonts(), reason="the Inter font is not installed here")
def test_the_rasteriser_draws_the_svg_over_the_ground():
    palette = wpi.build_palette("#B8391C", "test")
    ground = wpi.compose_ground(palette, 400, [])
    drawn = wpi.rasterise(wpi.sanitize_svg(SVG).markup, 400, ground)
    assert drawn.size == (1600, 800)
    assert drawn.getpixel((100, 300)) == (0xB8, 0x39, 0x1C), "the first bar is painted"
    assert drawn.getpixel((1500, 50)) == ground.getpixel((1500, 50)), "the ground shows elsewhere"


def test_without_the_font_an_image_graphic_is_refused(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)], me=EDITOR)
    ready(monkeypatch, fake)
    monkeypatch.setattr(wpi, "inter_fonts", list)
    result = call(action="insert", **args(base_hash=content_hash(AGENT_BODY), alt="Barras.", summary=["a", "b"]))
    assert "no Inter font" in result["error"] and fake.writes(1) == []


# ── plates ──────────────────────────────────────────────────────────────────

def _png(colour, size=(64, 48)):
    buffer = io.BytesIO()
    Image.new("RGB", size, colour).save(buffer, "PNG")
    return buffer.getvalue()


def test_a_plate_is_palettized_and_gated_by_the_committed_scripts(home, monkeypatch):
    ready(monkeypatch, Site([]))
    runs = []

    def run_script(name, *argv):
        runs.append(name)
        if name == "palettize.py":
            dst = argv[argv.index("--dst") + 1]
            Image.new("RGB", (64, 48), (240, 240, 230)).save(dst)
        return 0, "OK"

    monkeypatch.setattr(wpi, "_run_script", run_script)
    monkeypatch.setattr(tool, "_download_bytes", lambda url: _png((10, 20, 30)))
    result = call(action="plate", image_url="https://fal.example/raw.png")
    assert result["usable"] is True and runs == ["palettize.py", "plate_check.py"]
    assert (home / "infographic" / "plates" / f"{result['plate_id']}.png").is_file()
    assert sorted(p.name for p in (home / "infographic" / "plates").iterdir()) == [f"{result['plate_id']}.png"]


def test_a_failing_plate_is_deleted_not_kept(home, monkeypatch):
    ready(monkeypatch, Site([]))
    monkeypatch.setattr(wpi, "_run_script", lambda name, *a: (0, "ok") if name == "palettize.py" else (1, "[field-too-busy]"))
    monkeypatch.setattr(tool, "_download_bytes", lambda url: _png((10, 20, 30)))
    result = call(action="plate", image_url="https://fal.example/raw.png")
    assert result["usable"] is False and "field-too-busy" in result["finding"]
    assert list((home / "infographic" / "plates").iterdir()) == []


def test_a_plate_from_a_file_outside_the_profile_is_refused(home, monkeypatch):
    ready(monkeypatch, Site([]))
    monkeypatch.setattr(tool, "_download_bytes", lambda url: pytest.fail(f"read {url}"))
    for path in ("/etc/passwd", "../../other/profile.png", "http://plain.example/x.png"):
        assert "image_url must be" in call(action="plate", image_url=path)["error"]


def test_the_real_scripts_snap_and_gate_a_plate(home, monkeypatch):
    """No stubs: palettize.py and plate_check.py run by path, as on bl-site."""
    ready(monkeypatch, Site([]))
    generated = home / "cache" / "generated" / "images" / "raw.png"
    generated.parent.mkdir(parents=True)
    image = Image.new("RGB", (200, 120), (250, 248, 240))
    image.paste((200, 60, 30), (60, 30, 140, 90))  # a small subject in a wide empty field
    image.save(generated)
    empty = call(action="plate", image_url=str(generated))
    assert empty["usable"] is False and "field-too-empty" in empty["finding"]
    image.paste((40, 40, 50), (30, 20, 170, 100))  # a subject that fills about half the frame
    image.save(generated)
    result = call(action="plate", image_url=str(generated))
    assert result["usable"] is True, result


def test_plates_are_composed_into_one_poster_image(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    plates = home / "infographic" / "plates"
    plates.mkdir(parents=True)
    Image.new("RGB", (300, 200), (10, 120, 60)).save(plates / "abcdef012345.png")
    result = call(action="insert", **args(base_hash=content_hash(AGENT_BODY),
                                          plates=[{"plate_id": "abcdef012345", "rect": [40, 290, 720, 100]}]))
    assert result["success"] is True and result["image"].endswith("bl-x.webp")
    image = Image.open(io.BytesIO(fake.sent("POST", "/wp/v2/media")[0]["body"]))
    assert image.size == (1600, 800)
    assert image.convert("RGB").getpixel((800, 680))[1] > 100, "the plate sits in its slot"
    (written,) = fake.writes(1)
    assert 'class="article-infographic article-infographic--poster"' in written
    assert f'<img src="{SITE}/wp-content/uploads/bl-x.webp" alt="" width="800" height="400"' in written
    assert 'style="position:absolute;top:0;left:0;width:100%;height:100%"' in written


@pytest.mark.parametrize("plates, message", [
    ([{"plate_id": "../../etc/passwd", "rect": [0, 0, 100, 100]}], "Unknown plate_id"),
    ([{"plate_id": "abcdef012345", "rect": [0, 0, 900, 100]}], "outside the 800x400 canvas"),
    ([{"plate_id": "abcdef012345", "rect": [0, 0, "100", 100]}], "whole numbers"),
    ([{"plate_id": "abcdef012345", "rect": [0, 0, 100, 100]}] * 3, "at most 2"),
])
def test_plates_are_checked_before_anything_is_uploaded(home, monkeypatch, plates, message):
    fake = Site([post(1, AGENT_BODY)])
    ready(monkeypatch, fake)
    (home / "infographic" / "plates").mkdir(parents=True)
    Image.new("RGB", (30, 20)).save(home / "infographic" / "plates" / "abcdef012345.png")
    assert message in call(action="insert", **args(base_hash=content_hash(AGENT_BODY), plates=plates))["error"]
    assert fake.sent("POST", "/wp/v2/media") == [] and fake.writes(1) == []


def test_a_background_in_the_svg_is_refused_only_over_a_plate(home, monkeypatch):
    """Over a plate an opaque ground hides the artwork; without one it is the graphic's own ground."""
    ready(monkeypatch, Site([post(1, AGENT_BODY)]))
    folder = home / "infographic" / "plates"
    folder.mkdir(parents=True)
    Image.new("RGB", (30, 20)).save(folder / "abcdef012345.png")
    grounded = SVG.replace("</desc>", '</desc><rect x="0" y="0" width="800" height="400" fill="#FFF7F2"/>')
    plates = [{"plate_id": "abcdef012345", "rect": [40, 290, 720, 100]}]

    covered = call(action="check", **args(svg=grounded, plates=plates))
    assert not covered["ok"] and any("poster-art-covered" in item for item in covered["findings"])
    assert call(action="check", **args(svg=grounded))["ok"], "no plate, nothing to hide"
    assert call(action="check", **args(plates=plates))["ok"], "bars alone leave the artwork visible"


# ── skip ────────────────────────────────────────────────────────────────────

def test_skip_marks_a_post_considered_so_the_next_run_moves_on(home, monkeypatch):
    fake = Site([post(1, AGENT_BODY), post(2, AGENT_BODY)])
    ready(monkeypatch, fake)
    assert call(action="skip", post_id="1", reason="Nota corta, sin datos.")["skipped"] is True
    assert [c["id"] for c in call(action="candidates")["candidates"]] == [2]
    assert wpi.load_ledger()["posts"]["1"]["reason"] == "Nota corta, sin datos."
    assert fake.writes(1) == []
