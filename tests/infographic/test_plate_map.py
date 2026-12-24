"""plate_map cuts a plate to its slot and reports the drawing's outline in canvas units.

The regression it exists for (2026-12-24): portrait artwork came back square, and
plate_check rejected three good plates as "too empty" because nobody had cropped them.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

Image = pytest.importorskip("PIL.Image")
ImageDraw = pytest.importorskip("PIL.ImageDraw")

SCRIPTS = Path(__file__).resolve().parents[2] / "infographic"
PALETTE = {"ground": "#F4EDE6", "pale": "#DDE1E9", "slate": "#5B6375",
           "ink": "#1B1A19", "accent": "#B8391C", "deep": "#D4622A"}


def run(script, *args):
    return subprocess.run([sys.executable, str(SCRIPTS / script), *map(str, args)],
                          capture_output=True, text=True, timeout=60, check=False)


@pytest.fixture
def plate(tmp_path):
    """A tall tower on a square plate."""
    (tmp_path / "pal.json").write_text(json.dumps(PALETTE))
    im = Image.new("RGB", (400, 400), PALETTE["ground"])
    draw = ImageDraw.Draw(im)
    for i in range(6):
        draw.rectangle((150, 40 + 50 * i, 249, 89 + 50 * i), fill=PALETTE["accent" if i % 2 else "slate"])
    im.save(tmp_path / "p.png")
    return tmp_path


def test_a_square_plate_is_cut_to_the_slot_and_then_passes_the_gate(plate):
    pal = plate / "pal.json"
    assert run("plate_check.py", "--plate", plate / "p.png", "--palette", pal).returncode == 1
    cut = run("plate_map.py", "--plate", plate / "p.png", "--palette", pal,
              "--slot", "40,200,200,500", "--dst", plate / "c.png")
    assert cut.returncode == 0, cut.stdout + cut.stderr
    with Image.open(plate / "c.png") as im:
        assert im.width / im.height == pytest.approx(200 / 500, abs=0.01)
    assert run("plate_check.py", "--plate", plate / "c.png", "--palette", pal).returncode == 0


def test_the_edges_are_reported_in_canvas_units(plate):
    out = run("plate_map.py", "--plate", plate / "p.png", "--palette", plate / "pal.json",
              "--slot", "40,200,400,400", "--dst", plate / "c.png", "--rows", "2").stdout
    # Subject 100x300 plus a 9px margin: a 318px square cut into 400 units, scale 1.258.
    rows = [line.split() for line in out.splitlines() if line.strip().startswith("row")]
    assert len(rows) == 2
    for row in rows:
        left, right = float(row[row.index("left") + 1].rstrip(",")), float(row[row.index("right") + 1])
        assert left == pytest.approx(177, abs=2)
        assert right == pytest.approx(303, abs=2)


def test_a_blank_plate_fails(tmp_path):
    (tmp_path / "pal.json").write_text(json.dumps(PALETTE))
    Image.new("RGB", (50, 50), PALETTE["ground"]).save(tmp_path / "p.png")
    res = run("plate_map.py", "--plate", tmp_path / "p.png", "--palette", tmp_path / "pal.json",
              "--slot", "0,0,100,100", "--dst", tmp_path / "c.png")
    assert res.returncode == 1 and "blank" in res.stdout
