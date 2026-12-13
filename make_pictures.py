#!/usr/bin/env python3
"""Draw a front-panel picture for every chassis in ilo_drives.TEMPLATES.

    python3 make_pictures.py              # every model that has no picture yet
    python3 make_pictures.py --force      # redraw them all
    python3 make_pictures.py dl360g10-8sff --force

Each picture is a studio-style render of the chassis face built from the same template
geometry the dashboard uses, so photos/<model>.json lands every drive bay exactly. It is a
stand-in, not a photograph: a real server has vent patterns, badges and trim this does not
copy. Photos of the real thing look better and go in the same place -- see add_photo.py.
A picture added with add_photo.py is never overwritten unless you pass --force.
"""
import argparse
import json
import math
import os
import sys

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    sys.exit("make_pictures.py needs Pillow:  pip install pillow")

import ilo_drives as ilo

HERE = os.path.dirname(os.path.abspath(__file__))
PHOTOS = os.path.join(HERE, "photos")

OUT_W = 1900                 # picture width in pixels
SS = 3                       # supersampling while drawing
MARGIN = 0.022               # bezel-free border around the face, as a fraction of its width

BG_TOP, BG_BOT = (247, 248, 249), (228, 230, 233)
BODY_TOP, BODY_BOT = (46, 50, 55), (26, 28, 31)
EDGE_HI, EDGE_LO = (92, 98, 105), (14, 15, 17)
EAR_LIGHT, EAR_DARK, EAR_EDGE = (206, 210, 214), (158, 163, 168), (120, 125, 130)
CARRIER, CARRIER_IN, CARRIER_EDGE = (54, 58, 63), (68, 73, 79), (24, 26, 29)
LABEL_BG, LABEL_INK = (198, 203, 208), (70, 75, 80)
LATCH, LATCH_HI = (146, 32, 44), (188, 58, 70)
LED_GREEN, LED_RING = (54, 214, 126), (34, 120, 76)
SLOT, PORT, PORT_EDGE = (15, 16, 18), (12, 13, 15), (96, 102, 109)
BAYNUM = (190, 195, 200)


def font(px):
    for name in ("HelveticaNeue.ttc", "Helvetica.ttc", "Arial.ttf", "DejaVuSans.ttf"):
        for base in ("/System/Library/Fonts", "/Library/Fonts", "/usr/share/fonts/truetype/dejavu"):
            path = os.path.join(base, name)
            if os.path.exists(path):
                try:
                    return ImageFont.truetype(path, px)
                except OSError:
                    pass
    return ImageFont.load_default()


class Canvas:
    """Draws in template units and paints in supersampled pixels."""

    def __init__(self, tpl):
        self.W, self.H = tpl["W"], tpl["H"]
        self.s = OUT_W * SS / (self.W * (1 + 2 * MARGIN))
        self.ox = self.oy = self.W * MARGIN * self.s
        self.px_w = round(OUT_W * SS)
        self.px_h = round(self.H * self.s + 2 * self.oy)
        self.im = Image.new("RGB", (self.px_w, self.px_h), BG_TOP)
        self.d = ImageDraw.Draw(self.im)

    def P(self, x, y):
        return self.ox + x * self.s, self.oy + y * self.s

    def box(self, rect, **kw):
        x0, y0, x1, y1 = rect
        return [*self.P(x0, y0), *self.P(x1, y1)]

    def rect(self, rect, fill=None, outline=None, r=0, width=1):
        b = self.box(rect)
        if r:
            self.d.rounded_rectangle(b, radius=r * self.s, fill=fill, outline=outline,
                                     width=max(1, round(width * self.s)))
        else:
            self.d.rectangle(b, fill=fill, outline=outline, width=max(1, round(width * self.s)))

    def vgrad(self, rect, top, bot, r=0):
        x0, y0, x1, y1 = rect
        n = max(2, round((y1 - y0) * self.s))
        strip = Image.new("RGB", (1, n))
        for i in range(n):
            t = i / (n - 1)
            strip.putpixel((0, i), tuple(round(a + (b - a) * t) for a, b in zip(top, bot)))
        bx = self.box(rect)
        w, h = max(1, round(bx[2] - bx[0])), max(1, round(bx[3] - bx[1]))
        patch = strip.resize((w, h))
        if r:
            mask = Image.new("L", (w, h), 0)
            ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=r * self.s, fill=255)
            self.im.paste(patch, (round(bx[0]), round(bx[1])), mask)
        else:
            self.im.paste(patch, (round(bx[0]), round(bx[1])))

    def ellipse(self, cx, cy, rx, ry=None, **kw):
        ry = rx if ry is None else ry
        self.d.ellipse([*self.P(cx - rx, cy - ry), *self.P(cx + rx, cy + ry)], **kw)

    def text(self, x, y, s, size, fill, anchor="lt"):
        self.d.text(self.P(x, y), s, font=font(round(size * self.s)), fill=fill, anchor=anchor)

    def finish(self):
        return self.im.resize((OUT_W, round(self.px_h / SS)), Image.LANCZOS)


# --------------------------------------------------------------------------- pieces
def background(c):
    c.vgrad([-c.W, -c.H, 2 * c.W, 2 * c.H], BG_TOP, BG_BOT)


def body(c):
    """The chassis face: dark bezel with a lit top edge and a shadow under it."""
    sh = c.H * 0.06
    c.d.rounded_rectangle([*c.P(2, sh * 0.5), *c.P(c.W - 2, c.H + sh)], radius=6 * c.s,
                          fill=(214, 217, 220))
    c.vgrad([0, 0, c.W, c.H], BODY_TOP, BODY_BOT, r=5)
    c.rect([0, 0, c.W, c.H], outline=EDGE_LO, r=5, width=1.6)
    c.d.line([*c.P(10, 1.6), *c.P(c.W - 10, 1.6)], fill=EDGE_HI, width=max(1, round(1.2 * c.s)))


def ear(c, rect, right, title):
    x0, y0, x1, y1 = rect
    w, h = x1 - x0, y1 - y0
    c.vgrad([x0, y0, x1, y1], EAR_LIGHT, EAR_DARK, r=4)
    c.rect([x0, y0, x1, y1], outline=EAR_EDGE, r=4, width=1.2)
    for k in range(9):                                    # brushed-metal streaks
        x = x0 + w * (k + 0.5) / 9
        c.d.line([*c.P(x, y0 + 5), *c.P(x, y1 - 5)], fill=(190, 194, 198), width=max(1, round(.4 * c.s)))
    inner = x0 + w * .30 if right else x0 + w * .12      # the thumbscrew slot faces the rack post
    c.rect([inner, y0 + h * .06, inner + w * .58, y0 + h * .16], fill=(128, 133, 138), r=2)
    c.ellipse(inner + w * .29, y0 + h * .30, w * .13, fill=(146, 151, 156), outline=(110, 115, 120))
    if right and title:
        size = min(11, w / 7.0, h / 9.0)
        c.rect([x0 + w * .12, y1 - h * .40, x1 - w * .12, y1 - h * .07], fill=(226, 229, 232), r=3)
        words = title.replace("ProLiant ", "").split(", ")[0].split(" ")[:2]
        for k, word in enumerate(words):
            c.text((x0 + x1) / 2, y1 - h * .36 + k * size * 1.3, word, size, (64, 69, 74), "mt")


def vents(c, rect, cell=13, hole=(8, 4)):
    x0, y0, x1, y1 = rect
    cols = max(1, int((x1 - x0) // cell))
    rows = max(1, int((y1 - y0) // (hole[1] + 3)))
    for r in range(rows):
        for q in range(cols):
            x = x0 + 2 + q * cell
            y = y0 + 2 + r * (hole[1] + 3)
            if x + hole[0] <= x1 and y + hole[1] <= y1:
                c.rect([x, y, x + hole[0], y + hole[1]], fill=SLOT, r=1)


def carrier(c, b):
    """One drive carrier: label block, ribbed handle, status LED, release latch."""
    x0, y0, x1, y1 = b["rect"]
    w, h = x1 - x0, y1 - y0
    vertical = h > w
    c.vgrad([x0, y0, x1, y1], CARRIER_IN, CARRIER, r=3)
    c.rect([x0, y0, x1, y1], outline=CARRIER_EDGE, r=3, width=1.2)
    if vertical:
        c.rect([x0 + w * .14, y0 + h * .055, x1 - w * .14, y0 + h * .20], fill=LABEL_BG, r=2)
        for k in range(3):
            c.d.line([*c.P(x0 + w * .22, y0 + h * (.085 + k * .038)), *c.P(x1 - w * .22, y0 + h * (.085 + k * .038))],
                     fill=LABEL_INK, width=max(1, round(.9 * c.s)))
        for k in range(9):                               # ribbed handle
            y = y0 + h * (.28 + k * .045)
            c.d.line([*c.P(x0 + w * .18, y), *c.P(x1 - w * .18, y)], fill=(40, 43, 47), width=max(1, round(1.1 * c.s)))
        c.rect([x0 + w * .20, y1 - h * .14, x1 - w * .20, y1 - h * .035], fill=LATCH, r=2)
        c.rect([x0 + w * .20, y1 - h * .14, x1 - w * .20, y1 - h * .115], fill=LATCH_HI, r=1)
        cx, cy, r = (x0 + x1) / 2, y0 + h * .245, w * .13
    else:
        lw = min(w * .22, h * 1.5)
        c.rect([x0 + w * .035, y0 + h * .13, x0 + w * .035 + lw, y1 - h * .13], fill=LABEL_BG, r=2)
        for k in range(3):
            y = y0 + h * (.27 + k * .20)
            c.d.line([*c.P(x0 + w * .07, y), *c.P(x0 + w * .035 + lw - w * .035, y)],
                     fill=LABEL_INK, width=max(1, round(1.1 * c.s)))
        rib0, rib1 = x0 + w * .05 + lw, x0 + w * .74
        for k in range(2):
            y = y0 + h * (.22 + k * .56)
            c.rect([rib0, y, rib1, y + h * .16], fill=(40, 43, 47), r=2)
        c.rect([x1 - w * .145, y0 + h * .17, x1 - w * .035, y1 - h * .17], fill=LATCH, r=2)
        c.rect([x1 - w * .145, y0 + h * .17, x1 - w * .035, y0 + h * .27], fill=LATCH_HI, r=1)
        cx, cy, r = x1 - w * .215, (y0 + y1) / 2, min(h * .19, w * .055)
    c.ellipse(cx, cy, r * 1.45, fill=(38, 41, 45))
    c.ellipse(cx, cy, r, outline=LED_RING, width=max(1, round(r * .45 * c.s)))
    c.ellipse(cx, cy, r * .42, fill=LED_GREEN)


def bay_number(c, b, left_gap, H):
    """HPE prints the bay number on the bezel beside the carrier, where there is bezel to
    print it on. Upright carriers get it above, flat ones get it to the left."""
    x0, y0, x1, y1 = b["rect"]
    if (y1 - y0) > (x1 - x0):
        if y0 < 11:
            return
        size = min(13, y0 * .72, (x1 - x0) * .55)
        c.text((x0 + x1) / 2, y0 - size * .25, str(b["bay"]), size, BAYNUM, "mb")
    else:
        if left_gap < 7:
            return
        size = min(13, left_gap * 1.5, (y1 - y0) * .42)
        c.text(x0 - left_gap * .4, (y0 + y1) / 2, str(b["bay"]), size, BAYNUM, "rm")


def part(c, p):
    x0, y0, x1, y1 = p["rect"]
    if p["type"] == "ear":
        return
    c.vgrad([x0, y0, x1, y1], (44, 47, 52), (30, 33, 36), r=3)
    c.rect([x0, y0, x1, y1], outline=EDGE_LO, r=3, width=1)
    if p["type"] == "blank":
        vents(c, [x0 + 14, y0 + (y1 - y0) * .22, x1 - 14, y1 - (y1 - y0) * .22])
        if p.get("label"):
            c.text((x0 + x1) / 2, y1 - (y1 - y0) * .13, p["label"], min(15, (y1 - y0) * .16),
                   (122, 128, 134), "mm")
        return
    ports = p.get("ports", [])
    top = y0 + (y1 - y0) * .18
    if not any(q["rect"][1] < top for q in ports):
        vents(c, [x0 + 10, y0 + 6, x1 - 10, top], cell=11, hole=(7, 3))
    for q in ports:
        qx0, qy0, qx1, qy1 = q["rect"]
        label = q["label"].lower()
        size = min(12, (qy1 - qy0) * .5, (qx1 - qx0) * .13)
        if "label" in label:                              # serial label pull tab
            c.vgrad([qx0, qy0, qx1, qy1], (206, 210, 214), (168, 173, 178), r=2)
            c.rect([qx0, qy0, qx1, qy1], outline=(110, 115, 120), r=2, width=1)
            c.rect([qx0 + (qx1 - qx0) * .80, qy0 + (qy1 - qy0) * .3, qx1 - 3, qy1 - (qy1 - qy0) * .3],
                   fill=(132, 137, 142), r=2)
            c.text((qx0 + qx1) / 2, (qy0 + qy1) / 2, q["label"], size, (74, 79, 84), "mm")
            continue
        if "optical" in label:                            # slim optical / media bay
            c.rect([qx0, qy0, qx1, qy1], fill=(34, 37, 41), outline=PORT_EDGE, r=2, width=1)
            c.rect([qx0 + 10, qy0 + (qy1 - qy0) * .34, qx1 - (qx1 - qx0) * .20, qy1 - (qy1 - qy0) * .34],
                   fill=(18, 20, 22), r=1)
            c.ellipse(qx1 - (qx1 - qx0) * .07, (qy0 + qy1) / 2, min(5, (qy1 - qy0) * .18), fill=(96, 102, 108))
            c.text(qx0 + (qx1 - qx0) * .36, (qy0 + qy1) / 2, q["label"], size, (120, 126, 132), "mm")
            continue
        c.rect([qx0, qy0, qx1, qy1], fill=PORT, outline=PORT_EDGE, r=2, width=1)
        c.rect([qx0 + 2, qy0 + (qy1 - qy0) * .55, qx1 - 2, qy1 - 2], fill=(150, 155, 160), r=1)
        c.text((qx0 + qx1) / 2, qy1 + 3, q["label"], size, (118, 124, 130), "mt")


def system_leds(c, tpl):
    size = max(4, tpl["H"] * .028)
    for k, p in (tpl.get("leds") or {}).items():
        col = {"power": LED_GREEN, "health": LED_GREEN, "nic": LED_GREEN, "uid": (48, 152, 232)}[k]
        c.ellipse(p[0], p[1], size * 1.5, fill=(26, 28, 31))
        c.ellipse(p[0], p[1], size, fill=col)


def draw(tpl_id, tpl):
    c = Canvas(tpl)
    background(c)
    body(c)
    for p in tpl["parts"]:
        part(c, p)
    for p in tpl["parts"]:
        if p["type"] == "ear":
            ear(c, p["rect"], p.get("side") == "right", tpl["title"])
    edges = sorted({b["rect"][2] for b in tpl["bays"]} | {p["rect"][2] for p in tpl["parts"]})
    for b in tpl["bays"]:
        carrier(c, b)
        left = [e for e in edges if e <= b["rect"][0] + 0.5]
        bay_number(c, b, b["rect"][0] - (max(left) if left else 0), tpl["H"])
    system_leds(c, tpl)
    im = c.finish()
    corners = [[round(x / SS, 1), round(y / SS, 1)] for x, y in
               (c.P(0, 0), c.P(tpl["W"], 0), c.P(tpl["W"], tpl["H"]), c.P(0, tpl["H"]))]
    return im, corners


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("models", nargs="*", help="chassis ids (default: all without a picture)")
    p.add_argument("--force", action="store_true", help="redraw models that already have a picture")
    p.add_argument("--replace-photos", action="store_true",
                   help="also draw over a real photo added with add_photo.py")
    a = p.parse_args()

    os.makedirs(PHOTOS, exist_ok=True)
    ids = a.models or list(ilo.TEMPLATES)
    made = 0
    for tid in ids:
        tpl = ilo.TEMPLATES.get(tid)
        if not tpl:
            sys.exit(f"Unknown model '{tid}'. Run: python3 ilo_drives.py --list-models")
        prof_path = os.path.join(PHOTOS, f"{tid}.json")
        if os.path.exists(prof_path):
            with open(prof_path, encoding="utf-8") as f:
                was = json.load(f).get("source", "")
            if "make_pictures" not in was and not a.replace_photos:
                print(f"{tid:<17}kept: {was} (pass --replace-photos to draw over it)")
                continue
            if not a.force:
                continue
        im, corners = draw(tid, tpl)
        img_path = os.path.join(PHOTOS, f"{tid}.png")
        im.convert("P", palette=Image.ADAPTIVE, colors=200).save(img_path, optimize=True)
        for stale in (".jpg", ".jpeg"):                   # a drawn picture replaces an older one
            old = os.path.join(PHOTOS, tid + stale)
            if os.path.exists(old) and a.force and a.models:
                os.remove(old)
        with open(prof_path, "w", encoding="utf-8") as f:
            json.dump({"template": tid, "image": os.path.basename(img_path), "corners": corners,
                       "source": "drawn by make_pictures.py",
                       "note": "Outer corners of the front face (rack ears included), in image "
                               "pixels: top-left, top-right, bottom-right, bottom-left."}, f, indent=2)
            f.write("\n")
        print(f"{tid:<17}{im.width}x{im.height}  {os.path.getsize(img_path) // 1024} KiB")
        made += 1
    print(f"{made} picture(s) written to {PHOTOS}" if made else "Nothing to do (use --force to redraw).")


if __name__ == "__main__":
    main()
