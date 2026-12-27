"""The drawings of ``/control``: day bars, columns, meters and tiles (fork-owned).

HTML and CSS only: the owner's pages allow no script, so a tooltip is a ``:hover``/``:focus`` rule
and a click is a link. Colour never says it alone: a bad day also carries a white mark, and every
figure is written somewhere. Every text is escaped here.
"""

from __future__ import annotations

from typing import Callable, Iterable, NamedTuple, Optional, Sequence

from hermes_cli.bl_control_days import Cell, day_words
from hermes_cli.bl_status import _e

STYLE = """
:root{--ok:#2f8f4e;--part:#a9d3b3;--warn:#e3a008;--bad:#b3261e;--idle:#d8d1c6;--ink:#1d1b19;--soft:#6b645c;--line:#e4ded5;--data:#257de0}
main{max-width:70rem}
a{color:#1f5fae}
.scroll{overflow-x:auto}
.tag{display:inline-block;padding:.1rem .5rem;border-radius:.75rem;font-size:.8rem;background:#eeeae4;color:#4d473f}
.tag.ok,.tag.part{background:#d9efdd;color:#1f5a2f}
.tag.warn{background:#fdeeb5;color:#6f4a08}
.tag.bad{background:#f9d3d3;color:#8f1414}
td small{display:block}
summary{cursor:pointer;margin:.6rem 0}
.hero{display:flex;align-items:center;gap:.9rem;padding:1rem 1.2rem;border-radius:12px;color:#fff;margin:1rem 0 .75rem}
.hero.ok{background:#24733d}.hero.warn{background:#fff3c9;color:#4d3503}.hero.bad{background:var(--bad)}
.hero i{flex:none;font-style:normal;font-weight:700;width:2rem;height:2rem;line-height:2rem;text-align:center;border-radius:50%;background:rgba(255,255,255,.25)}
.hero.warn i{background:var(--warn);color:#3a2800}
.hero b{display:block;font-size:1.2rem;line-height:1.3}
.todo{display:flex;flex-wrap:wrap;gap:.5rem;margin:0 0 1rem;padding:0;list-style:none}
.todo li{margin:0}
.todo a{display:block;padding:.35rem .8rem;border-radius:1rem;text-decoration:none;font-size:.9rem;color:var(--ink);background:#fff;border:1px solid var(--line);border-left:5px solid var(--warn)}
.todo a.bad{border-left-color:var(--bad)}
.tiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(10.5rem,1fr));gap:.75rem;margin:.75rem 0}
.tile{display:flex;flex-direction:column;min-width:0;padding:.8rem 1rem;border-radius:12px;background:#fff;color:var(--ink);text-decoration:none;box-shadow:0 1px 2px rgba(0,0,0,.08);border-top:4px solid var(--idle)}
.tile.ok{border-top-color:var(--ok)}.tile.warn{border-top-color:var(--warn)}.tile.bad{border-top-color:var(--bad)}
.tile span{font-size:.85rem;color:var(--soft)}
.tile b{font-size:1.7rem;line-height:1.25}
.tile b.text{font-size:1.05rem;line-height:1.4;padding:.25rem 0}
.tile small{margin-top:auto}
a.tile:hover,.todo a:hover{box-shadow:0 2px 8px rgba(0,0,0,.18)}
a:focus-visible{outline:3px solid var(--data);outline-offset:2px}
.split{display:flex;gap:2px;height:.5rem;margin:.35rem 0}
.split i{border-radius:2px;min-width:4px}
.panel{background:#fff;border-radius:12px;padding:.4rem 1.1rem .8rem;margin:.75rem 0;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.panel h3{font-size:.8rem;letter-spacing:.04em;text-transform:uppercase;color:var(--soft);margin:1rem 0 .2rem}
.row{padding:.7rem 0 .55rem;border-top:1px solid var(--line)}
h3+.row,.row:first-child{border-top:0}
.row header{display:flex;justify-content:space-between;gap:1rem;align-items:baseline;margin-bottom:.35rem}
.row header a{font-weight:600;text-decoration:none;color:var(--ink)}
.row header a::after{content:" ›";color:var(--soft)}
.row header a:hover{text-decoration:underline}
.row header span{font-size:.85rem;color:var(--soft);text-align:right;flex:none}
.bars,.cols{position:relative;display:flex;padding-bottom:1.35rem}
.bars>a,.bars>span,.cols>a{flex:1;min-width:0;padding:0 1px;outline-offset:0}
.bars i{display:block;height:2.1rem;border-radius:3px;background:var(--idle);position:relative}
.ok>i{background:var(--ok)}.part>i{background:var(--part)}.warn>i{background:var(--warn)}.bad>i{background:var(--bad)}
.bars .bad>i::after{content:"";position:absolute;left:50%;top:50%;width:.3rem;height:.3rem;margin:-.15rem;border-radius:50%;background:#fff}
.bars .idle>i{height:.6rem;margin-top:1.5rem}
.none>i{background:repeating-linear-gradient(45deg,#f1ede6 0 3px,#cfc7bb 3px 4px)}
.bars>a:hover i,.cols>a:hover i{filter:brightness(1.18)}
.ends{position:absolute;left:0;right:0;bottom:0;display:flex;justify-content:space-between;font-size:.75rem;color:var(--soft)}
.tip{display:none;position:absolute;left:0;right:0;bottom:-.1rem;z-index:2;font-size:.78rem;line-height:1.35;padding:.05rem 0;background:#fff;color:var(--ink)}
a:hover>.tip,a:focus-visible>.tip{display:block}
.cols{height:8.5rem;align-items:stretch}
.cols>a{display:flex;flex-direction:column;justify-content:flex-end;border-bottom:1px solid #b9b0a4}
.cols i{display:block;border-radius:4px 4px 0 0;min-height:2px;max-width:24px;width:100%;margin:0 auto;background:var(--data)}
.cols .ok>i{background:var(--ok)}.cols .warn>i{background:var(--warn)}.cols .bad>i{background:var(--bad)}
.cols .none>i{height:100%!important;border-radius:3px;max-width:none;opacity:.6;background:repeating-linear-gradient(45deg,#f1ede6 0 3px,#cfc7bb 3px 4px)}
.peak{font-size:.75rem;color:var(--soft);margin:.6rem 0 .3rem}
.meter{display:block;height:.6rem;border-radius:.3rem;background:#dbe7f7;overflow:hidden;margin:.3rem 0}
.meter i{display:block;height:100%;background:var(--data)}
.meter.warn i{background:var(--warn)}.meter.bad i{background:var(--bad)}
.key{display:flex;flex-wrap:wrap;gap:.3rem 1rem;font-size:.8rem;color:var(--soft);margin:.4rem 0}
.key span{display:flex;align-items:center;gap:.35rem}
.key i{width:.7rem;height:.7rem;border-radius:2px}
.key span:not([class]) i{background:var(--idle)}
pre.long{white-space:pre-wrap;overflow-wrap:anywhere;background:#fff;border-radius:12px;padding:1rem 1.1rem;font:.85rem/1.55 ui-monospace,Menlo,monospace;box-shadow:0 1px 2px rgba(0,0,0,.08)}
.back{margin:0 0 .5rem;font-size:.9rem}
.pager{display:flex;justify-content:space-between;gap:1rem;margin:.75rem 0}
@media(max-width:40rem){main{padding:1.25rem .8rem 2rem}.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}.panel{padding:.3rem .8rem .6rem}.bars>a,.bars>span,.cols>a{padding:0 .5px}}
"""

LEGEND = ('<div class="key"><span class="ok"><i></i>Todo bien</span><span class="part"><i></i>Bien, con datos a medias</span><span class="warn"><i></i>Algún fallo</span>'
          '<span class="bad"><i></i>Mal</span><span><i></i>Sin ejecuciones</span>'
          '<span class="none"><i></i>Sin datos guardados</span></div>')


def tile(href: str, label: str, value: str, note: str = "", kind: str = "", extra: str = "") -> str:
    """``extra`` is markup from this module; a value that is words is set smaller than a figure."""
    size = "" if any(c.isdigit() for c in value) else ' class="text"'
    return (f'<a class="tile {kind}" href="{_e(href)}"><span>{_e(label)}</span><b{size}>{_e(value)}</b>{extra}'
            f"<small>{_e(note)}</small></a>")


def split(parts: Iterable[tuple[str, int]]) -> str:
    """One strip shared out between counts, each with its CSS colour."""
    return ('<span class="split" aria-hidden="true">'
            + "".join(f'<i style="flex:{n};background:{colour}"></i>' for colour, n in parts if n) + "</span>")


def day_bars(cells: Sequence[Cell], href: Callable[[Cell], str]) -> str:
    marks = []
    for cell in cells:
        words = f"{day_words(cell.day)}: {cell.words}"
        marks.append(f'<a class="{cell.kind}" href="{_e(href(cell))}" aria-label="{_e(words)}"><i></i>'
                     f'<span class="tip">{_e(words)}</span></a>')
    return (f'<div class="bars">{"".join(marks)}<div class="ends"><span>hace {len(cells)} días</span>'
            "<span>hoy</span></div></div>")


def bar_row(title: str, href: str, note: str, cells: Sequence[Cell], cell_href: Callable[[Cell], str]) -> str:
    name = f'<a href="{_e(href)}">{_e(title)}</a>' if href else f"<b>{_e(title)}</b>"
    return (f'<div class="row"><header>{name}<span>{_e(note)}</span></header>'
            f"{day_bars(cells, cell_href)}</div>")


class Column(NamedTuple):
    value: Optional[float]  # None: nobody wrote it down
    words: str
    href: str
    kind: str = ""


def columns(data: Sequence[Column], first: str, last: str, peak: Callable[[float], str]) -> str:
    top = max((c.value for c in data if c.value is not None), default=0)
    marks = "".join(
        f'<a class="{"none" if c.value is None else c.kind}" href="{_e(c.href)}" aria-label="{_e(c.words)}">'
        f'<i style="height:{0 if c.value is None or not top else 100 * c.value / top:.1f}%"></i>'
        f'<span class="tip">{_e(c.words)}</span></a>' for c in data)
    note = f'<p class="peak">La más alta: {_e(peak(top))}</p>' if top else ""
    return (f'{note}<div class="cols">{marks}<div class="ends"><span>{_e(first)}</span>'
            f"<span>{_e(last)}</span></div></div>")


def meter(share: float, kind: str = "") -> str:
    return (f'<span class="meter {kind}" aria-hidden="true">'
            f'<i style="width:{100 * min(1, max(0, share)):.0f}%"></i></span>')
