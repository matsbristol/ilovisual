#!/usr/bin/env python3
"""Add a server photo to the picture library.

Crops a front-panel photo to the chassis face, scales it down, and writes the
photos/<model>.json profile that ilo_drives.py needs to project drive bays onto it.

    python3 add_photo.py dl360g10-8sff ~/Downloads/dl360.jpg --auto --check
    python3 add_photo.py dl380g9-24sff shot.png --corners "40,96 1610,88 1612,330 42,340"

--auto finds the face on a plain background: the widest band of the silhouette, which on
a rack server is the front face with its rack ears. It is a starting point, not gospel.
Always pass --check, open photos/<model>-check.png, and confirm the outlines sit on the
bays; nudge with --inset "top,right,bottom,left" (pixels, negative grows) or set --corners
by hand. Corners are the four outer corners of the face, rack ears included, in source
pixels, in this order: top-left, top-right, bottom-right, bottom-left.
"""
import argparse
import json
import os
import sys

try:
    from PIL import Image, ImageDraw
except ImportError:
    sys.exit("add_photo.py needs Pillow:  pip install pillow")

import ilo_drives as ilo

HERE = os.path.dirname(os.path.abspath(__file__))
PHOTOS = os.path.join(HERE, "photos")


def detect_face(im, bg_tol=26):
    """The front face of a server shot against a plain background."""
    g = im.convert("L")
    w, h = g.size
    px = g.load()
    bg = sorted(px[x, y] for x, y in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)])[1]
    dark = bg > 128
    step = max(1, w // 1400)

    def row(y):
        xs = [x for x in range(0, w, step)
              if (px[x, y] < bg - bg_tol if dark else px[x, y] > bg + bg_tol)]
        return (xs[0], xs[-1]) if len(xs) > 3 else None

    rows = {y: r for y in range(0, h, max(1, h // 900)) if (r := row(y))}
    if not rows:
        sys.exit("Could not find the server against the background. Pass --corners instead.")
    widest = max(r[1] - r[0] for r in rows.values())
    band = sorted(y for y, r in rows.items() if r[1] - r[0] >= widest * 0.97)
    # the face is the longest run of near-widest rows (the rack ears), not a stray reflection
    gap = max(3, h // 150)
    runs, run = [], [band[0]]
    for y in band[1:]:
        if y - run[-1] <= gap:
            run.append(y)
        else:
            runs.append(run)
            run = [y]
    runs.append(run)
    face = max(runs, key=len)
    y0, y1 = face[0], face[-1]
    x0, x1 = rows[y0][0], rows[y0][1]
    x2, x3 = rows[y1][0], rows[y1][1]
    return [[x0, y0], [x1, y0], [x3, y1], [x2, y1]]


def parse_corners(text):
    pts = [[float(v) for v in p.split(",")] for p in text.replace(";", " ").split()]
    if len(pts) != 4 or any(len(p) != 2 for p in pts):
        sys.exit('--corners needs four "x,y" points: top-left, top-right, bottom-right, bottom-left')
    return pts


def check_image(path, tpl, corners, out):
    """Draw every bay outline onto the photo so the fit can be eyeballed."""
    im = Image.open(path).convert("RGB")
    d = ImageDraw.Draw(im)
    h = ilo.homography([(0, 0), (tpl["W"], 0), (tpl["W"], tpl["H"]), (0, tpl["H"])], corners)
    d.polygon([tuple(p) for p in corners], outline=(0, 160, 255), width=4)
    for b in tpl["bays"]:
        x0, y0, x1, y1 = b["rect"]
        quad = [tuple(ilo.project(h, x, y)) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        d.polygon(quad, outline=(255, 70, 60), width=3)
        d.text(ilo.project(h, x0 + 10, y0 + 6), f"{b['box']}:{b['bay']}", fill=(255, 220, 0))
    im.save(out)
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("model", help="chassis id from --list-models, e.g. dl360g10-8sff")
    p.add_argument("image", help="front-panel photo")
    p.add_argument("--corners", help='face corners in source pixels: "x,y x,y x,y x,y"')
    p.add_argument("--auto", action="store_true", help="find the face on a plain background")
    p.add_argument("--inset", default="0,0,0,0",
                   help="shrink the detected face by top,right,bottom,left pixels (negative grows)")
    p.add_argument("--margin", type=float, default=2.5, help="keep this %% of the face width around it")
    p.add_argument("--width", type=int, default=3000, help="output width in pixels (default 3000)")
    p.add_argument("--quality", type=int, default=82, help="JPEG quality (default 82)")
    p.add_argument("--png", action="store_true", help="store as PNG instead of JPEG")
    p.add_argument("--source", default="", help="where the picture came from, kept in the profile")
    p.add_argument("--check", action="store_true", help="also write photos/<model>-check.png")
    a = p.parse_args()

    tpl = ilo.TEMPLATES.get(a.model)
    if not tpl:
        sys.exit(f"Unknown model '{a.model}'. Run: python3 ilo_drives.py --list-models")
    if not a.corners and not a.auto:
        sys.exit("Give --corners or --auto.")

    im = Image.open(a.image).convert("RGB")
    corners = parse_corners(a.corners) if a.corners else detect_face(im)
    t, r, b, l = [float(v) for v in a.inset.split(",")]
    corners = [[corners[0][0] + l, corners[0][1] + t], [corners[1][0] - r, corners[1][1] + t],
               [corners[2][0] - r, corners[2][1] - b], [corners[3][0] + l, corners[3][1] - b]]

    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    pad = (max(xs) - min(xs)) * a.margin / 100
    box = (max(0, int(min(xs) - pad)), max(0, int(min(ys) - pad)),
           min(im.width, int(max(xs) + pad)), min(im.height, int(max(ys) + pad)))
    im = im.crop(box)
    scale = min(1.0, a.width / im.width)
    if scale < 1:
        im = im.resize((round(im.width * scale), round(im.height * scale)), Image.LANCZOS)
    corners = [[round((c[0] - box[0]) * scale, 1), round((c[1] - box[1]) * scale, 1)] for c in corners]

    os.makedirs(PHOTOS, exist_ok=True)
    ext = "png" if a.png else "jpg"
    img_path = os.path.join(PHOTOS, f"{a.model}.{ext}")
    im.save(img_path, **({} if a.png else {"quality": a.quality, "subsampling": 1}))
    prof = {"template": a.model, "image": os.path.basename(img_path), "corners": corners,
            "source": a.source or "added with add_photo.py",
            "note": "Outer corners of the front face (rack ears included), in image pixels: "
                    "top-left, top-right, bottom-right, bottom-left."}
    prof_path = os.path.join(PHOTOS, f"{a.model}.json")
    with open(prof_path, "w", encoding="utf-8") as f:
        json.dump(prof, f, indent=2)
        f.write("\n")
    print(f"{img_path}  {im.width}x{im.height}  {os.path.getsize(img_path) // 1024} KiB")
    print(f"{prof_path}  corners {corners}")
    if a.check:
        print("check:", check_image(img_path, tpl, corners, os.path.join(PHOTOS, f"{a.model}-check.png")))


if __name__ == "__main__":
    main()
