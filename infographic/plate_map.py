#!/usr/bin/env python3
"""Cut a plate to its slot and say where the drawing is, in canvas units.

The agent that lays out a poster cannot see the plate it commissioned. This tells it
the two things it needs to build the graphic AROUND the drawing instead of beside it:

  * the plate cut to the slot's shape, tight around the subject. The image model does
    not always honour the requested shape: on 2026-12-24 one plate asked for landscape
    and three asked for portrait all came back 1024x1024, and the three portrait ones
    failed plate_check as "too empty" when only the crop was wrong.
  * where the subject's left and right edges are at N evenly spaced heights, so a
    leader line can start ON the drawing.

  python3 plate_map.py --plate p.png --palette pal.json --slot 40,276,400,560 \
      --dst cut.png [--rows 6]

It refuses a plate whose subject is cut off at the top: this is the last step that sees the
frame the model drew.

It measures the outline and nothing else: it does not know what is drawn there.
Pillow only, like the other scripts here.
"""
import argparse, os, sys
from PIL import Image, ImageChops

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from palettize import load_palette
from plate_check import CROPPED, cut_at_top

MARGIN = 0.03     # breathing room around the subject, share of its longer side
MIN_RUN = 0.02    # a thinner run is a ground line or a stray mark, not the subject


def subject_box(im, ground):
    diff = ImageChops.difference(im, Image.new("RGB", im.size, ground))
    return diff.getbbox()


def cut_box(box, ratio):
    """The smallest box of the slot's shape (w/h = ratio) that holds the subject."""
    left, top, right, bottom = box
    pad = MARGIN * max(right - left, bottom - top)
    w, h = right - left + 2 * pad, bottom - top + 2 * pad
    w, h = max(w, h * ratio), max(h, w / ratio)
    cx, cy = (left + right) / 2, (top + bottom) / 2
    return tuple(round(v) for v in (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2))


def cut(im, box, ground):
    """Crop, filling with the ground where the box runs past the plate."""
    out = Image.new("RGB", (box[2] - box[0], box[3] - box[1]), ground)
    out.paste(im, (-box[0], -box[1]))
    return out


def edges(im, ground, y):
    """(left, right) of the subject on pixel row y, or None on an empty row."""
    px, need = im.load(), max(2, round(im.width * MIN_RUN))
    runs, start = [], None
    for x in range(im.width + 1):
        solid = x < im.width and px[x, y] != ground
        if solid and start is None:
            start = x
        elif not solid and start is not None:
            if x - start >= need:
                runs.append((start, x))
            start = None
    return (runs[0][0], runs[-1][1]) if runs else None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--plate", required=True, help="a plate already snapped by palettize.py")
    ap.add_argument("--palette", required=True, help="JSON from palette.py")
    ap.add_argument("--slot", required=True, help="x,y,w,h of the slot on the 800-unit canvas")
    ap.add_argument("--dst", required=True, help="where to write the cut plate")
    ap.add_argument("--rows", type=int, default=0, help="how many heights to measure")
    args = ap.parse_args(argv)

    try:
        sx, sy, sw, sh = (float(v) for v in args.slot.split(","))
    except ValueError:
        ap.error("--slot takes four numbers: x,y,w,h")
    if sw <= 0 or sh <= 0:
        ap.error("the slot needs a width and a height")

    ground = load_palette(args.palette)[0]
    im = Image.open(args.plate).convert("RGB")
    box = subject_box(im, ground)
    if box is None:
        print("FAIL  the plate is blank. Regenerate it.")
        return 1
    if cut_at_top(im, ground):
        code, why = CROPPED
        print(f"FAIL  [{code}] {why}")
        return 1
    out = cut(im, cut_box(box, sw / sh), ground)
    out.save(args.dst)

    k = sw / out.width
    l, t, r, b = subject_box(out, ground)
    print(f"OK  {args.dst}: the subject spans x {sx + l * k:.0f}-{sx + r * k:.0f}, "
          f"y {sy + t * k:.0f}-{sy + b * k:.0f} on the canvas.")
    for i in range(args.rows):
        y = round(t + (b - t) * (i + 0.5) / args.rows)
        hit = edges(out, ground, min(y, out.height - 1))
        where = f"left {sx + hit[0] * k:.0f}, right {sx + hit[1] * k:.0f}" if hit else "nothing drawn"
        print(f"  row {i + 1}: y {sy + y * k:.0f}  {where}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
