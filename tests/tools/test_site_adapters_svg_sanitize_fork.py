"""The sanitiser that lets an infographic's SVG or table onto a WordPress page.

WordPress gives administrators ``unfiltered_html``, so this is the only filter between a
prompt-injected Infographic Engineer and a script on a customer's site. Each case below is
an attack an agent's SVG could carry; every one must come out inert AND be reported, because
the caller refuses any figure the sanitiser had to change.
"""

import pytest

from tools.site_adapters.svg_sanitize import SVG_NS, sanitize_svg, sanitize_table

GOOD = (
    '<svg viewBox="0 0 800 400" role="img" aria-labelledby="g-t g-d">'
    '<title id="g-t">Ventas &amp; canales</title><desc id="g-d">Online vende el doble.</desc>'
    '<g transform="translate(10, 0)"><rect x="40" y="120" width="600" height="60" rx="8" fill="#B8391C"/>'
    '<path d="M10 10 L20 20 Z" stroke="#111318" stroke-width="2" fill="none"/>'
    '<polygon points="0,0 10,0 5,8" fill="currentColor"/></g>'
    '<text x="56" y="160" font-size="22" font-weight="600" text-anchor="start" fill="#FFFFFF">'
    'Online <tspan dx="4">60</tspan></text></svg>'
)

# Anything that could run, load or style something: none of it may survive.
DANGER = ("<script", "javascript", "onload", "onerror", "onclick", "href", "foreignobject",
          "<style", "url(", "<image", "<use", "<a ", "<iframe", "<img", "expression", "<!")


def assert_inert(markup):
    lowered = markup.lower()
    for needle in DANGER:
        assert needle not in lowered, (needle, markup)


def test_a_clean_drawing_comes_back_whole_and_reported_clean():
    result = sanitize_svg(GOOD)
    assert result.clean and result.removed == []
    assert result.markup.startswith(f'<svg xmlns="{SVG_NS}" viewBox="0 0 800 400"')
    for kept in ('aria-labelledby="g-t g-d"', "<title id=\"g-t\">Ventas &amp; canales</title>",
                 'transform="translate(10, 0)"', 'd="M10 10 L20 20 Z"', '<tspan dx="4">60</tspan>',
                 'rx="8"', 'fill="currentColor"'):
        assert kept in result.markup, kept


def test_the_output_is_rebuilt_not_passed_through():
    """Odd spacing, quoting and case in the input never reach the page as written."""
    result = sanitize_svg("<SVG VIEWBOX='0 0 800 300'><RECT X=1 Y=2 WIDTH=3 HEIGHT=4></RECT></SVG>")
    assert result.markup == f'<svg xmlns="{SVG_NS}" viewBox="0 0 800 300"><rect x="1" y="2" width="3" height="4"/></svg>'


@pytest.mark.parametrize("attack, reported", [
    ('<svg><script>alert(1)</script><rect/></svg>', "<script>"),
    ('<svg><script type="text/javascript"><![CDATA[alert(1)]]></script></svg>', "<script>"),
    ('<svg onload="alert(1)"><rect/></svg>', "event handler onload="),
    ('<svg><rect onclick="alert(1)" onmouseover="x()"/></svg>', "event handler onclick="),
    ('<svg><text onfocus=alert(1) tabindex=1>x</text></svg>', "event handler onfocus="),
    ('<svg><a href="javascript:alert(1)"><text>clic</text></a></svg>', "<a>"),
    ('<svg><a xlink:href="javascript:alert(1)"><rect/></a></svg>', "<a>"),
    ('<svg><rect href="javascript:alert(1)"/></svg>', "attribute href="),
    ('<svg><rect xlink:href="https://evil.example/x.png"/></svg>', "attribute xlink:href="),
    ('<svg><image href="https://evil.example/x.png"/></svg>', "<image>"),
    ('<svg><image xlink:href="data:image/svg+xml;base64,PHN2Zz4="/></svg>', "<image>"),
    ('<svg><use href="#x"/></svg>', "<use>"),
    ('<svg><foreignObject><div onclick="x">html</div></foreignObject><rect/></svg>', "<foreignobject>"),
    ('<svg><foreignObject><svg><script>x</script></svg></foreignObject></svg>', "<foreignobject>"),
    ('<svg><style>rect { fill: url("https://evil.example/t") }</style><rect/></svg>', "<style>"),
    ('<svg><style>@import url(https://evil.example/x.css);</style></svg>', "<style>"),
    ('<svg><rect style="fill:url(https://evil.example/t)"/></svg>', "attribute style="),
    ('<svg><rect fill="url(#gradient)"/></svg>', "attribute fill="),
    ('<svg><rect fill="url(https://evil.example/t)"/></svg>', "attribute fill="),
    ('<svg><rect fill="var(--x)"/></svg>', "attribute fill="),
    ('<svg><rect fill="&#106;avascript:alert(1)"/></svg>', "attribute fill="),
    ('<svg><rect fill="&#x75;rl(https://evil.example)"/></svg>', "attribute fill="),
    ('<svg><animate attributeName="href" to="javascript:alert(1)"/></svg>', "<animate>"),
    ('<svg><set attributeName="onload" to="alert(1)"/></svg>', "<set>"),
    ('<svg><iframe src="https://evil.example"></iframe></svg>', "<iframe>"),
    ('<svg><img src=x onerror=alert(1)></svg>', "<img>"),
    ('<svg><defs><linearGradient id="g"/></defs><rect/></svg>', "<defs>"),
    ('<svg><rect transform="translate(1) url(x)"/></svg>', "attribute transform="),
    ('<svg><path d="M0 0 javascript:alert(1)"/></svg>', "attribute d="),
])
def test_an_attack_is_dropped_and_reported(attack, reported):
    result = sanitize_svg(attack)
    assert not result.clean
    assert any(reported in item for item in result.removed), result.removed
    assert_inert(result.markup)


@pytest.mark.parametrize("attack", [
    '<!DOCTYPE svg [<!ENTITY x "<script>alert(1)</script>">]><svg><text>&x;</text></svg>',
    '<?xml-stylesheet href="https://evil.example/x.css"?><svg><rect/></svg>',
    '<svg><![CDATA[<script>alert(1)</script>]]><rect/></svg>',
    '<svg><rect/></svg><script>alert(1)</script>',
    '<p>hola</p><svg><rect/></svg>',
    '<svg><svg onload="alert(1)"></svg></svg>',
])
def test_declarations_and_anything_outside_the_root_are_refused(attack):
    result = sanitize_svg(attack)
    assert not result.clean, attack
    assert_inert(result.markup)


@pytest.mark.parametrize("text", [
    "&lt;script&gt;alert(1)&lt;/script&gt;",
    "&#x3C;img src=x onerror=alert(1)&#x3E;",
    "&#60;script&#62;",
    "<b>negrita</b>",
])
def test_text_is_always_re_escaped(text):
    """An entity is decoded and escaped again: it can only ever be shown, never parsed."""
    result = sanitize_svg(f"<svg><text>{text}</text><title>{text}</title></svg>")
    assert "<script" not in result.markup and "<img" not in result.markup and "<b>" not in result.markup
    assert "&lt;" in result.markup


def test_title_content_cannot_close_the_title():
    result = sanitize_svg("<svg><title></title><script>alert(1)</script></svg>")
    assert "<script" not in result.markup and "<script>" in result.removed


def test_an_attribute_value_cannot_break_out_of_its_quotes():
    result = sanitize_svg('<svg><text aria-label="a&quot; onload=&quot;alert(1)">x</text></svg>')
    assert 'aria-label="a&quot; onload=&quot;alert(1)"' in result.markup
    assert ' onload="' not in result.markup


def test_an_unclosed_dangerous_element_swallows_the_rest_and_is_reported():
    result = sanitize_svg("<svg><foreignObject><rect/><text>x</text></svg>")
    assert "unclosed <foreignobject>" in result.removed
    assert result.markup == f'<svg xmlns="{SVG_NS}"></svg>'


def test_only_the_svg_namespace_is_kept():
    result = sanitize_svg('<svg xmlns="http://www.w3.org/1999/xhtml"><rect/></svg>')
    assert "attribute xmlns=" in result.removed[0]
    assert result.markup.count("xmlns=") == 1 and SVG_NS in result.markup


def test_no_markup_at_all_is_not_clean():
    assert not sanitize_svg("").clean
    assert not sanitize_svg("just text").clean


# ── tables ──────────────────────────────────────────────────────────────────

def test_a_plain_table_survives_with_its_structure():
    table = ('<table><caption>Precios</caption><thead><tr><th scope="col">Plan</th><th>€</th></tr></thead>'
             '<tbody><tr><td><strong>Básico</strong></td><td colspan="2">9 &amp; 12<br>al mes</td></tr></tbody></table>')
    result = sanitize_table(table)
    assert result.clean
    assert result.markup == table.replace("<br>", "<br/>")


@pytest.mark.parametrize("attack, reported", [
    ('<table><tr><td onclick="x">a</td></tr></table>', "event handler onclick="),
    ('<table><tr><td><a href="javascript:alert(1)">a</a></td></tr></table>', "<a>"),
    ('<table><tr><td><script>alert(1)</script></td></tr></table>', "<script>"),
    ('<table style="background:url(x)"><tr><td>a</td></tr></table>', "attribute style="),
    ('<table><tr><td><img src=x onerror=alert(1)></td></tr></table>', "<img>"),
    ('<table><tr><td><svg onload=alert(1)></svg></td></tr></table>', "<svg>"),
    ('<table><tr><td colspan="999">a</td></tr></table>', "attribute colspan="),
    ('<table><tr><th scope="javascript:x">a</th></tr></table>', "attribute scope="),
])
def test_a_table_attack_is_dropped_and_reported(attack, reported):
    result = sanitize_table(attack)
    assert not result.clean
    assert any(reported in item for item in result.removed), result.removed
    assert_inert(result.markup)
