"""Render the pi-auto cluster PWA icons from the same geometry as icon.svg.

PIL cannot rasterise SVG, so this draws the gauge directly (arc + needle +
hub) at 512px and downsamples. Outputs:
  icon-192.png, icon-512.png        rounded-square app icons
  icon-maskable-512.png             full-bleed, art inside the safe zone
  apple-touch-icon.png              180px full-bleed (iOS masks it itself)

Run:  python tools/make_icons.py     (from the repo root)
"""
import os

from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, '..', 'webapp', 'icons')

NAVY = (26, 32, 53, 255)      # #1A2035
TRACK = (43, 53, 80, 255)     # #2B3550
ACCENT = (21, 114, 232, 255)  # #1572E8
WHITE = (255, 255, 255, 255)


def draw_gauge(size=512):
    """Draw the gauge art centred in a `size`x`size` transparent canvas.

    Geometry mirrors icon.svg: r=150/256 of half-size, 270° sweep with the
    gap at the bottom, needle pointing 45° up-right.
    """
    img = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    c = size / 2
    r = size * 150 / 256
    w = size * 44 / 512

    bbox = [c - r, c - r, c + r, c + r]
    # track: full 270° (gap at the bottom), value arc: two thirds of it
    d.arc(bbox, start=135, end=405, fill=TRACK, width=int(w))
    d.arc(bbox, start=135, end=315, fill=ACCENT, width=int(w))

    # needle: 45° up-right, round ends (PIL lines have no caps)
    import math
    L = size * 116 / 256
    x2, y2 = c + L * math.cos(math.radians(45)), c - L * math.sin(math.radians(45))
    nw = size * 26 / 512
    d.line([c, c, x2, y2], fill=WHITE, width=int(nw))
    for (px, py) in ((c, c), (x2, y2)):
        d.ellipse([px - nw / 2, py - nw / 2, px + nw / 2, py + nw / 2], fill=WHITE)

    # hub
    r1, r2 = size * 30 / 512, size * 14 / 512
    d.ellipse([c - r1, c - r1, c + r1, c + r1], fill=WHITE)
    d.ellipse([c - r2, c - r2, c + r2, c + r2], fill=NAVY)
    return img


def rounded_icon(size, radius):
    base = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(base)
    d.rounded_rectangle([0, 0, size - 1, size - 1], radius=radius, fill=NAVY)
    art = draw_gauge(size)
    base.alpha_composite(art)
    return base


def full_bleed_icon(size):
    base = Image.new('RGBA', (size, size), NAVY)
    # keep the art inside the maskable safe zone (central 80% circle)
    art = draw_gauge(int(size * 0.9))
    off = (size - art.width) // 2
    base.alpha_composite(art, (off, off))
    return base


def main():
    os.makedirs(OUT, exist_ok=True)
    big = rounded_icon(512, 96)
    big.save(os.path.join(OUT, 'icon-512.png'))
    big.resize((192, 192), Image.Resampling.LANCZOS).save(os.path.join(OUT, 'icon-192.png'))
    full_bleed_icon(512).save(os.path.join(OUT, 'icon-maskable-512.png'))
    full_bleed_icon(180).save(os.path.join(OUT, 'apple-touch-icon.png'))
    print('wrote 4 PNGs to', os.path.abspath(OUT))


if __name__ == '__main__':
    main()
