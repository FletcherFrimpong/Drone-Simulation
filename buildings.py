"""Turns OpenStreetMap building outlines into buildings that look like buildings, for build_real_world.py.

Each building gets a style from what the map says it is (flats, house, shop, warehouse ...), walls divided into
storeys and window bays with a drawn facade (granite, roughcast, brick, shopfront, steel cladding), and a roof:
pitched slate where the map says so or the building is a house, otherwise flat with the satellite photo on it.

What is real: outline, position, storey count and roof shape where the map records them, and flat-roof photos.
What is a sensible guess: storey count and roof shape where the map is silent, and all wall colours and windows.
"""
import functools
import json
import math
import zlib
from pathlib import Path

import numpy as np
import shapely
import shapely.affinity
import trimesh
from PIL import Image, ImageDraw, ImageFont
from shapely.geometry import MultiPoint, Polygon
from shapely.geometry.polygon import orient

# ------------------------------------------------------------------ drawing facades

class Tex:
    """A picture measured in metres (x right, y up) that repeats cleanly side to side."""

    def __init__(self, wm, hm, W, H, rgb, seed, speckle=9.0, blotch=5.0):
        self.wm, self.hm, self.W, self.H = wm, hm, W, H
        self.r = np.random.default_rng(seed)
        a = np.full((H, W, 3), rgb, float) + self.r.normal(0, speckle, (H, W, 1))
        low = np.tile(self.r.normal(0, 1, (H // 48 + 2, W // 48 + 2)).astype(np.float32), (3, 3))
        low = np.asarray(Image.fromarray(low).resize((3 * W, 3 * H), Image.BICUBIC))[H:2 * H, W:2 * W]
        self.im = Image.fromarray(np.clip(a + low[..., None] * blotch, 0, 255).astype(np.uint8))
        self.d = ImageDraw.Draw(self.im)

    def px(self, x, y):
        return x * self.W / self.wm, self.H - y * self.H / self.hm

    def rect(self, x0, y0, x1, y1, fill):
        (a, b), (c, d) = self.px(x0, y1), self.px(x1, y0)
        if c - a >= 1 and d - b >= 1:
            self.d.rectangle([a, b, c - 1, d - 1], fill=fill)

    def hline(self, y, fill, x0=0.0, x1=None, width=1):
        (a, b), (c, _) = self.px(x0, y), self.px(self.wm if x1 is None else x1, y)
        self.d.line([a, b, c, b], fill=fill, width=width)

    def vline(self, x, fill, y0=0.0, y1=None, width=1):
        (a, b), (_, d) = self.px(x, y0), self.px(x, self.hm if y1 is None else y1)
        self.d.line([a, b, a, d], fill=fill, width=width)

    def glass(self, x0, y0, x1, y1):
        """Window glass: dark at the bottom, reflecting a pale sky towards the top."""
        steps = 10
        for i in range(steps):
            k = i / (steps - 1)
            tone = tuple(int(a + (b - a) * k) for a, b in zip((44, 54, 66), (118, 138, 156)))
            self.rect(x0, y0 + (y1 - y0) * i / steps, x1, y0 + (y1 - y0) * (i + 1) / steps + 0.01, tone)

    def window(self, x, y, w, h, frame=(236, 236, 232), surround=None, sill=(186, 186, 182), cols=1, rows=2, fw=0.07):
        if surround:
            self.rect(x - 0.13, y - 0.13, x + w + 0.13, y + h + 0.13, surround)
        if sill:
            self.rect(x - 0.16, y - 0.11, x + w + 0.16, y, sill)
        self.rect(x, y, x + w, y + h, frame)
        self.glass(x + fw, y + fw, x + w - fw, y + h - fw)
        self.rect(x + fw, y + h - fw - 0.07, x + w - fw, y + h - fw, (30, 36, 44))          # shadow under the lintel
        if self.r.random() < 0.45:                                                       # some have a blind part-way down
            self.rect(x + fw, y + h - fw - (h - 2 * fw) * self.r.uniform(0.25, 0.6), x + w - fw, y + h - fw,
                      tuple(int(v) for v in self.r.choice([(224, 218, 202), (206, 204, 198), (188, 178, 160)])))
        for i in range(1, cols):
            self.rect(x + w * i / cols - 0.025, y + fw, x + w * i / cols + 0.025, y + h - fw, frame)
        for i in range(1, rows):
            self.rect(x + fw, y + h * i / rows - 0.025, x + w - fw, y + h * i / rows + 0.025, frame)

    def door(self, x, y, w, h, colour, frame=(230, 230, 226), fanlight=0.0):
        self.rect(x - 0.09, y, x + w + 0.09, y + h + fanlight + 0.09, frame)
        self.rect(x, y, x + w, y + h, colour)
        dark = tuple(int(v * 0.75) for v in colour)
        for px0 in (0.12, w / 2 + 0.04):                                                  # two rows of panels
            self.rect(x + px0, y + 0.25, x + px0 + w / 2 - 0.16, y + h * 0.45, dark)
            self.rect(x + px0, y + h * 0.52, x + px0 + w / 2 - 0.16, y + h - 0.2, dark)
        if fanlight:
            self.glass(x + 0.05, y + h + 0.06, x + w - 0.05, y + h + fanlight)
        self.rect(x - 0.2, y - 0.02, x + w + 0.2, y + 0.12, (150, 150, 148))                 # step

    def courses(self, rise, run, fill, stagger=True):
        """Masonry joints: level lines every `rise` metres, upright joints every `run`, offset on alternate rows."""
        rows = int(round(self.hm / rise))
        cols = int(round(self.wm / run))
        for i in range(rows):
            self.hline(i * self.hm / rows, fill)
            for j in range(cols):
                self.vline((j + (0.5 if stagger and i % 2 else 0.0)) * self.wm / cols, fill, i * self.hm / rows, (i + 1) * self.hm / rows)


DOORS = [(120, 30, 34), (28, 52, 92), (24, 26, 30), (30, 78, 56), (200, 198, 190)]


def facade_set(style, seed):
    """The pictures for one style: ground floor, upper floors and a plain wall. Sizes in the STYLES table."""
    s = STYLES[style]
    bay, hg, hs, n = s["bay"], s["hg"], s["hs"], 4
    out = {}

    def base(hm, H, ground=False):
        rgb = s.get("ground_rgb", s["rgb"]) if ground else s["rgb"]
        t = Tex(n * bay, hm, 1024, H, rgb, seed, s.get("speckle", 9) if not ground or "ground_rgb" not in s else 11, s.get("blotch", 5))
        if style == "granite":
            t.courses(0.3, 0.68, (150, 146, 140))
        elif style == "white" and ground:
            t.courses(0.3, 0.62, (128, 126, 122))
        elif style in ("buff", "townhouse"):
            t.courses(0.075, 0.225, tuple(int(v * 0.86) for v in rgb))
        elif style == "brick":
            t.courses(0.075, 0.225, (176, 152, 136))
        elif style == "block":
            for i in range(n):
                t.vline(i * bay, (128, 126, 122), width=2)
        elif style == "retail":
            for i in range(8):
                t.vline(i * n * bay / 8, (150, 152, 152), width=2)
        return t

    if style in ("granite", "harl", "brick", "render", "block", "white", "buff", "townhouse"):
        dark = (72, 76, 82)                                                              # grey window frames on the newer buildings
        win = {"granite": dict(w=1.1, h=1.75, sill=0.85, surround=(208, 204, 196), cols=1, rows=2),
               "white": dict(w=1.5, h=1.5, sill=0.9, surround=None, cols=2, rows=2),
               "buff": dict(w=1.6, h=1.6, sill=0.8, surround=None, cols=2, rows=1, frame=dark),
               "townhouse": dict(w=2.3, h=1.4, sill=0.9, surround=None, cols=3, rows=1),
               "harl": dict(w=1.35, h=1.25, sill=0.95, surround=None, cols=2, rows=1),
               "brick": dict(w=1.5, h=1.6, sill=0.95, surround=(204, 198, 188), cols=2, rows=2),
               "render": dict(w=1.3, h=1.5, sill=0.9, surround=None, cols=2, rows=1),
               "block": dict(w=2.3, h=1.35, sill=0.95, surround=None, cols=3, rows=1)}[style]

        def windows(t, y0):
            for i in range(n):
                x = i * bay + (bay - win["w"]) / 2
                if style == "block":                                                     # coloured panel under each window band
                    t.rect(x - 0.1, y0 + 0.15, x + win["w"] + 0.1, y0 + win["sill"] - 0.1, (104, 124, 146))
                t.window(x, y0 + win["sill"], win["w"], win["h"], surround=win["surround"], cols=win["cols"], rows=win["rows"], **frame)
                if style == "buff" and i % 2:                                            # every other bay has a glazed balcony rail
                    t.rect(x - 0.25, y0 + 0.15, x + win["w"] + 0.25, y0 + win["sill"] + 0.25, (150, 168, 178))
                    t.rect(x - 0.25, y0 + win["sill"] + 0.2, x + win["w"] + 0.25, y0 + win["sill"] + 0.27, dark)

        frame = {"frame": win["frame"]} if "frame" in win else {}
        up = base(2 * hs, 512)
        for lv in range(2):
            windows(up, lv * hs)
            if style in ("harl", "block", "render", "white"):
                up.hline(lv * hs, tuple(int(v * 0.82) for v in s["rgb"]), width=2)            # floor line
        out["upper"] = up
        g = base(hg, 256, ground=True)
        g.rect(0, 0, n * bay, 0.45, tuple(int(v * 0.72) for v in s.get("ground_rgb", s["rgb"])))   # darker base course
        for i in range(n):
            x = i * bay + (bay - win["w"]) / 2
            if style == "townhouse":                                                     # every house: garage door and front door
                g.rect(i * bay + 0.45, 0.05, i * bay + 2.95, 2.2, (236, 236, 232))
                for k in range(1, 5):
                    g.hline(0.05 + 2.15 * k / 5, (196, 196, 192), i * bay + 0.45, i * bay + 2.95)
                g.door(i * bay + 3.55, 0.1, 0.95, 2.05, DOORS[(seed + i) % len(DOORS)])
            elif i == 1:                                                                   # one bay in four is the way in
                g.door(i * bay + bay / 2 - 0.5, 0.12, 1.0, 2.05, DOORS[seed % len(DOORS)], fanlight=0.4 if style == "granite" else 0.0)
                if style != "granite":
                    g.rect(i * bay + bay / 2 - 0.9, 2.3, i * bay + bay / 2 + 0.9, 2.42, (120, 120, 118))   # small canopy
            elif style == "render":                                                      # cafe-style big glazing
                g.window(i * bay + 0.5, 0.5, bay - 1.0, 2.1, frame=(60, 62, 66), sill=None, cols=3, rows=1)
            else:
                g.window(x, min(win["sill"] + 0.1, hg - win["h"] - 0.3), min(win["w"], bay - 0.8), min(win["h"], hg - 1.2), surround=win["surround"], cols=win["cols"], rows=win["rows"], **frame)
        out["ground"] = g
        out["blank"] = base(2 * hs, 512)
    elif style == "retail":
        g = base(hg, 256)                                                                # brick piers with glazing between
        for i in range(n):
            x0, x1 = i * bay + 0.45, (i + 1) * bay - 0.45
            g.rect(x0, 0.25, x1, 3.25, (70, 74, 80))
            g.glass(x0 + 0.08, 0.33, x1 - 0.08, 3.17)
            for k in range(1, 4):
                g.rect(x0 + (x1 - x0) * k / 4 - 0.035, 0.33, x0 + (x1 - x0) * k / 4 + 0.035, 3.17, (70, 74, 80))
            g.rect(x0 + 0.08, 2.5, x1 - 0.08, 2.57, (70, 74, 80))
            if i == 1:                                                                   # the entrance
                g.rect(x0 + (x1 - x0) / 4, 0.02, x0 + (x1 - x0) / 2, 2.5, (40, 44, 50))
                g.glass(x0 + (x1 - x0) / 4 + 0.1, 0.1, x0 + (x1 - x0) * 3 / 8 - 0.04, 2.4)
                g.glass(x0 + (x1 - x0) * 3 / 8 + 0.04, 0.1, x0 + (x1 - x0) / 2 - 0.1, 2.4)
        g.rect(0, 3.45, n * bay, hg, (164, 40, 44))                                        # the red sign band over the shop fronts, no lettering
        out["ground"] = g
        clad = Tex(n * bay, 2 * hs, 1024, 512, (206, 208, 208), seed, 4, 3)                 # flat cladding panels above
        for i in range(8):
            clad.vline(i * n * bay / 8, (168, 168, 164), width=2)
        for i in range(4):
            clad.hline(i * hs / 2, (168, 168, 164), width=2)
        out["upper"] = clad
        out["blank"] = base(2 * hs, 512)
    else:                                                                                # steel sheds and stands: one picture, full height
        def sheet():
            t = Tex(n * bay, hg, 1024, 512, s["rgb"], seed, 5, 4)
            a = np.asarray(t.im).astype(float)
            ribs = (np.sin(np.arange(1024) * 2 * np.pi / (1024 * 0.2 / (n * bay))) * 13)[None, :, None]   # a rib every 20 cm
            t.im = Image.fromarray(np.clip(a + ribs, 0, 255).astype(np.uint8))
            t.d = ImageDraw.Draw(t.im)
            t.rect(0, 0, n * bay, 0.9, (150, 150, 146))                                    # low block wall
            for k in range(int(n * bay / 0.45)):
                t.vline(k * 0.45, (126, 126, 122), 0, 0.9)
            t.hline(0.45, (126, 126, 122))
            t.rect(0, hg - 0.25, n * bay, hg, tuple(int(v * 0.6) for v in s["rgb"]))          # trim along the top
            return t
        if style == "stand":
            def wall(doors):
                t = Tex(n * bay, hg, 1024, 512, s["rgb"], seed, 11, 6)
                t.courses(0.075 * hg / 7.5, 0.225, (176, 140, 124))
                for k in range(n):                                                       # a grey concrete panel between each pair of brick towers
                    t.rect(k * bay + 4.0, hg * 0.12, (k + 1) * bay - 4.0, hg * 0.86, (178, 176, 170))
                    if doors:
                        t.rect(k * bay + 4.5, 0, (k + 1) * bay - 4.5, hg * 0.1, (176, 36, 40))
                t.rect(0, hg * 0.86, n * bay, hg, (120, 116, 112))                           # the deep roof edge
                return t
            return {"ground": wall(True).im, "blank": wall(False).im}
        g = sheet()
        g.rect(bay + 0.9, 0, 2 * bay - 0.9, 4.6, (176, 178, 180))                           # roller door
        for k in range(1, 31):
            g.hline(4.6 * k / 31, (146, 148, 150), bay + 0.9, 2 * bay - 0.9)
        g.rect(bay + 0.8, 0, bay + 0.9, 4.7, (60, 62, 66))
        g.rect(2 * bay - 0.9, 0, 2 * bay - 0.8, 4.7, (60, 62, 66))
        g.rect(bay + 0.8, 4.6, 2 * bay - 0.8, 4.75, (60, 62, 66))
        g.door(3 * bay + 1.2, 0.05, 1.0, 2.1, (52, 70, 110), frame=(60, 62, 66))             # staff door
        g.window(0.9, 2.6, 3.2, 1.0, frame=(60, 62, 66), sill=None, cols=3, rows=1)          # office windows
        out["ground"] = g
        out["blank"] = sheet()
    return {k: v.im for k, v in out.items()}


def roofing(rgb):
    """Rows of slates or tiles in the given colour."""
    t = Tex(4.0, 4.0, 512, 512, rgb, 7, 7, 6)
    dark, mid = tuple(int(v * 0.62) for v in rgb), tuple(int(v * 0.8) for v in rgb)
    for i in range(16):                                                                  # rows 25 cm deep
        t.hline(i * 0.25, dark, width=2)
        for j in range(13):
            t.vline((j + (0.5 if i % 2 else 0)) * 4.0 / 13, mid, i * 0.25, (i + 1) * 0.25)
    return t.im


STYLES = {  # bay: width of one window bay; hg: ground-floor height; hs: height of each floor above; metres
    # colours and layouts follow Google Street View; which street gets which style is in the place file
    "granite": dict(bay=3.4, hg=3.2, hs=3.0, rgb=(182, 177, 168), speckle=13, blotch=7, roof="slate"),       # Urquhart Road tenements
    "white": dict(bay=3.6, hg=2.9, hs=2.8, rgb=(236, 234, 226), ground_rgb=(160, 157, 152), speckle=4, blotch=3, roof="slate"),   # white render over a granite-block ground floor
    "buff": dict(bay=3.6, hg=2.9, hs=2.8, rgb=(200, 174, 126), ground_rgb=(156, 108, 78), speckle=10, blotch=6, roof="tile"),     # modern buff-brick flats by the Links
    "townhouse": dict(bay=5.0, hg=2.7, hs=2.7, rgb=(202, 172, 122), ground_rgb=(160, 86, 64), speckle=10, blotch=6, roof="tile"),  # Frater Place: buff over red brick, garages
    "harl": dict(bay=3.6, hg=2.8, hs=2.8, rgb=(204, 197, 182), speckle=9, blotch=5, roof="tile"),            # cream roughcast, as on Roslin Place
    "block": dict(bay=4.2, hg=3.0, hs=2.8, rgb=(172, 170, 164), speckle=6, blotch=5, roof="slate"),          # older panel flats
    "brick": dict(bay=3.8, hg=3.6, hs=3.4, rgb=(150, 90, 68), speckle=12, blotch=7, roof="slate"),           # public and commercial buildings
    "render": dict(bay=4.0, hg=3.6, hs=3.4, rgb=(232, 224, 200), speckle=4, blotch=4, roof="terracotta"),    # the cream Beach Ballroom and seafront cafes
    "retail": dict(bay=6.0, hg=4.2, hs=3.0, rgb=(188, 190, 190), speckle=5, blotch=4, roof="slate"),         # retail park: pale grey cladding, glazed fronts
    "shed_blue": dict(bay=6.0, hg=7.5, hs=0, rgb=(112, 128, 144)),                                           # steel-clad warehouses and workshops
    "shed_green": dict(bay=6.0, hg=7.5, hs=0, rgb=(122, 138, 124)),
    "shed_grey": dict(bay=6.0, hg=7.5, hs=0, rgb=(178, 180, 178)),
    "stand": dict(bay=22.0, hg=7.5, hs=0, rgb=(150, 80, 60)),                                                 # Pittodrie: red-brown brick towers, grey panels between
}
# What is particular to one place (its streets, shops, landmarks) is not in this file: it comes from places/<name>.json,
# read by load_place() and handed to make(). With no such file a place is built from the map's own tags alone.
NO_PLACE = {"streets": {}, "style_by_name": {}, "homes_by_name": {}, "known_heights": {}, "signs": {}, "no_sign": [], "not_standing": [],
            "labels": {}, "label_by_kind": {}, "fronts": {}, "front_rules": [], "domes": {}}


def load_place(path):
    """Reads a place file. Colours written as [r, g, b] lists become the tuples the drawing code uses."""
    def tidy(v):
        if isinstance(v, list):
            return tuple(tidy(x) for x in v) if v and not isinstance(v[0], dict) else [tidy(x) for x in v]
        return {k: tidy(x) for k, x in v.items()} if isinstance(v, dict) else v
    place = dict(NO_PLACE)
    if path and Path(path).exists():
        place.update(tidy(json.loads(Path(path).read_text())))
    place["not_standing"] = set(place["not_standing"])
    return place


def front_spec(tags, ident, style, area, place):
    """Which painted shop frontage a building gets, if any: the first of the place's rules that fits it."""
    name, street = tags.get("name", ""), tags.get("addr:street", "")
    for rule in place["front_rules"]:
        if (rule.get("name") == name if "name" in rule else True) and (str(rule.get("id")) == str(ident) if "id" in rule else True) \
                and (rule.get("kind") == tags.get("building") if "kind" in rule else True) and (rule["street_has"] in street if "street_has" in rule else True):
            return rule["front_if_over"] if area > rule.get("over_m2", float("inf")) else rule["front"]
    return "retail" if style == "retail" and "retail" in place["fronts"] else None


SPECKLE = {"granite": 12, "harl": 9, "render": 4, "brick": 10, "block": 6, "cladding": 3, "concrete": 6, "timber": 6, "glass": 2}


def front_picture(f, Ht, front, seed=1):
    """One 24 m stretch of a building's wall, full height, painted as the real one is. f says how: see the place file's fronts, and surveyed_look()."""
    mat = f.get("material")
    t = Tex(24.0, Ht, 1024, 512, f["wall"], seed, SPECKLE.get(mat, 5), 4)
    shade = lambda rgb, k: tuple(min(255, int(v * k)) for v in rgb)
    wall = f["wall"]
    if f.get("courses") or mat == "block":
        t.courses(0.3, 0.6, shade(wall, 0.9))
    elif mat == "granite":
        t.courses(0.3, 0.68, shade(wall, 0.88))
    elif mat == "brick":
        t.courses(0.075, 0.225, shade(wall, 0.87))
    elif mat == "timber":
        for i in range(160):
            t.vline(i * 0.15, shade(wall, 0.86))
    if mat in (None, "cladding") or f.get("ribs"):
        step = 0.9 if f.get("ribs") else 3.0 if mat is None else 1.2
        for i in range(int(24 / step) + 1):
            t.vline(i * step, shade(wall, 0.9))
    if mat == "glass":
        t.glass(0, 0.3, 24, Ht - 0.4)
        for i in range(17):
            t.vline(i * 1.5, f.get("trim") or (70, 76, 84), 0.3, Ht - 0.4, width=2)
        for i in range(1, int(Ht / 3) + 1):
            t.hline(i * 3.0, f.get("trim") or (70, 76, 84), width=2)
    base_h = 0.0
    if "base" in f:
        rgb, base_h = f["base"]
        t.rect(0, 0, 24, base_h, rgb)
        for i in range(1, 11):
            t.hline(i * base_h / 11, shade(rgb, 0.88), 0, 24)
    if "top" in f:
        rgb, part = f["top"]
        t.rect(0, Ht * (1 - part), 24, Ht, rgb)
    storeys, ground, windows = f.get("storeys"), f.get("ground"), f.get("windows", "none")
    trim = f.get("trim")
    floor_h = (Ht - (0.45 if f.get("flat") else 0.0)) / storeys if storeys else 3.2
    if storeys and windows in ("few", "regular", "large") and mat != "glass":
        bay, ww = {"few": (6.0, 1.1), "regular": (3.0, 1.1), "large": (4.0, 2.6)}[windows]
        frame = trim or (236, 236, 232)
        surround = shade(wall, 1.12) if mat == "granite" else None
        for i in range(storeys):
            if i == 0 and ground in ("shopfront", "glazed", "garage", "blank", "open"):
                continue
            y, h = i * floor_h + min(0.95, floor_h * 0.32), max(0.6, min(1.6, floor_h - 1.5))
            for k in range(int(24 / bay)):
                if i == 0 and front and k % 4 == 0:                       # a front door in place of a window
                    t.door(k * bay + (bay - 0.95) / 2, 0.05, 0.95, 2.05, DOORS[(seed + k) % len(DOORS)])
                else:
                    t.window(k * bay + (bay - ww) / 2, y, ww, h, frame=frame, surround=surround, cols=2 if windows == "large" else 1, rows=2)
    if (ground in ("shopfront", "glazed") or "glass" in f) and front:
        frame = f.get("glass") or trim or (60, 62, 68)
        top = (base_h - 0.25) if base_h > 2 else min(floor_h, 3.6) - 0.55
        for i in range(4):                                               # four glazed bays with their frames
            x0, x1 = i * 6 + 0.5, i * 6 + 5.5
            t.glass(x0, 0.25, x1, top)
            for k in range(6):
                t.vline(x0 + k * (x1 - x0) / 5, frame, 0.25, top, width=3)
            t.hline(0.25, frame, x0, x1, width=3)
            t.hline(top, frame, x0, x1, width=3)
        if ground == "shopfront":
            t.rect(0, top + 0.05, 24, top + 0.5, shade(frame, 0.9))           # the fascia board over the shop windows
    elif ground == "garage" and front:
        for i in range(4):
            t.rect(i * 6 + 0.5, 0.05, i * 6 + 3.0, 2.2, (236, 236, 232))
            for k in range(1, 5):
                t.hline(0.05 + 2.15 * k / 5, (196, 196, 192), i * 6 + 0.5, i * 6 + 3.0)
            t.door(i * 6 + 3.9, 0.08, 0.95, 2.05, DOORS[(seed + i) % len(DOORS)])
    elif ground == "open" and front:
        t.rect(0, 0, 24, min(2.8, floor_h - 0.3), (34, 36, 40))
    if "canopy" in f and front:
        t.rect(0, base_h, 24, base_h + 0.6, f["canopy"])
    if "stripe" in f:
        rgb, at = f["stripe"]
        t.rect(0, Ht * at, 24, Ht * at + 0.5, rgb)
    if "line" in f:
        t.rect(0, Ht - 0.35, 24, Ht, f["line"])
    return t.im


def colour(v):
    """A surveyed colour as three whole numbers, rounded to steps of 12 so like walls share one picture; None if not usable."""
    try:
        r, g, b = (float(x) for x in v)
        return tuple(int(min(252, max(0, round(c / 12) * 12))) for c in (r, g, b))
    except Exception:
        return None


FLOOR = {"granite": 158, "harl": 150, "render": 160, "block": 140, "brick": 105, "concrete": 140, "cladding": 120}


def sunlit(rgb, material):
    """A wall colour measured in shade, lifted to how that material looks in daylight; granite also loses the blue cast of shade."""
    rgb = colour(rgb)
    if rgb is None:
        return None
    r, g, b = rgb
    if material == "granite":
        m = (r + g + b) / 3
        r, g, b = m + (r - m) * 0.4 + 2, m + (g - m) * 0.4, m + (b - m) * 0.4 - 3
    lum, floor = 0.3 * r + 0.59 * g + 0.11 * b, FLOOR.get(material, 0)
    if 0 < lum < floor:
        r, g, b = (v * floor / lum for v in (r, g, b))
    return colour((r, g, b))


WORDS = ("standing", "confidence", "wall_material", "ground_floor", "windows", "roof")


def tidy_record(real):
    """A survey record made safe to use: a field that should be one word but is something else (a list, a number) is dropped,
    so one odd entry cannot stop the build. Numbers are checked where they are used."""
    if not isinstance(real, dict):
        return None
    real = dict(real)
    for field in WORDS:
        if not isinstance(real.get(field), str):
            real[field] = None
    if not isinstance(real.get("signs"), list):
        real["signs"] = []
    return real


def usable(real):
    return bool(real) and real.get("seen") and real.get("confidence") != "low" and colour(real.get("wall")) is not None


def surveyed_look(real, storeys, flat):
    """How to paint a building's walls from what the Street View survey recorded for it."""
    material = real.get("wall_material") if real.get("wall_material") in SPECKLE else "render"
    f = dict(wall=sunlit(real["wall"], material), material=material,
             storeys=storeys, windows=real.get("windows") if real.get("windows") in ("none", "few", "regular", "large") else "regular",
             ground=real.get("ground_floor") or "windows", flat=flat)
    if colour(real.get("trim")):
        f["trim"] = colour(real["trim"])
    try:
        if colour(real.get("base")) and 0.3 <= float(real.get("base_height_m") or 0) <= 8:
            f["base"] = (colour(real["base"]), round(float(real["base_height_m"]) * 2) / 2)
        if colour(real.get("upper")) and 0.05 <= float(real.get("upper_part") or 0) <= 0.7:
            f["top"] = (colour(real["upper"]), round(float(real["upper_part"]) * 10) / 10)
    except (TypeError, ValueError):
        pass
    return f


SIGN_FONT = "/System/Library/Fonts/Helvetica.ttc"


@functools.cache
def sign_font():
    """Helvetica Bold on a Mac. Elsewhere Pillow's built-in font at the same size, so signs stay readable but look different."""
    try:
        return ImageFont.truetype(SIGN_FONT, 92, index=1)
    except OSError:
        print(f"  warning: no {SIGN_FONT}, signs use Pillow's own font: this world will not match one built on a Mac", flush=True)
        return ImageFont.load_default(92)


def sign_picture(name, board=None, ink=None, known=None):
    """A sign board with the place's name on it. Returns the picture and its width divided by its height.
    known: the place's own table of sign colours by name, used when no colours are given."""
    if board is None or ink is None:
        board, ink = (known or {}).get(name, ((38, 42, 50), (255, 255, 255)))
    board, ink = tuple(int(v) for v in board), tuple(int(v) for v in ink)
    if sum(abs(a - b) for a, b in zip(board, ink)) < 90:                 # lettering must stand out from its board
        ink = (255, 255, 255) if sum(board) < 380 else (20, 20, 24)
    font = sign_font()
    left, _, right, _ = font.getbbox(name)
    im = Image.new("RGB", (right - left + 110, 150), board)
    d = ImageDraw.Draw(im)
    d.text((im.width / 2, 75), name, font=font, fill=ink, anchor="mm")
    d.rectangle([0, 0, im.width - 1, 149], outline=tuple(int(v * 0.7) for v in board), width=5)
    return im, im.width / 150


PITCHED = {"gabled", "gambrel", "hipped", "double_saltbox", "half-hipped", "saltbox", "mansard"}


def pick_style(tags, area, key, place):
    """Which of STYLES a building is drawn in, from the map's tags and what the place file says of its streets."""
    kind, name = tags.get("building", "yes"), tags.get("name", "")
    if kind == "grandstand" or "Stand" in name:
        return "stand"
    if kind in ("retail", "supermarket") or tags.get("shop") or tags.get("brand"):
        return "retail"
    if name in place["style_by_name"]:
        return place["style_by_name"][name]
    if tags.get("amenity") in ("cafe", "restaurant", "fast_food", "ice_cream"):
        return "render"
    if kind == "sports_centre":
        return "shed_grey"                                           # Transition Extreme: a tall plain hall
    if kind in ("warehouse", "industrial", "shed", "service") or (kind == "yes" and area > 900):
        return ("shed_blue", "shed_green", "shed_grey")[key % 3]
    if kind in ("apartments", "residential", "house", "terrace", "detached", "semidetached_house"):
        street = place["streets"].get(tags.get("addr:street"))
        if street == "townhouse" and kind == "apartments":
            return "buff"                                            # the flats in the townhouse streets are buff brick too
        if street:
            return street
        if name in place["homes_by_name"]:
            return place["homes_by_name"][name]
        return "block" if levels_of(tags, 3) >= 5 else "harl"
    if kind == "yes" and area < 160:
        return "granite"
    return "brick"


def levels_of(tags, default):
    try:
        return max(1, int(float(str(tags["building:levels"]).split(";")[0])))
    except (KeyError, ValueError):
        return default


DEFAULT_LEVELS = {"granite": 3, "harl": 2, "block": 6, "brick": 2, "render": 1, "white": 4, "buff": 4, "townhouse": 3}
PARAPET = 0.45                    # height of the low wall round a flat roof, metres


def map_size(tags, area, key, place):
    """A full building's (style, storeys, height in metres, pitched roof?) from the map's tags alone."""
    kind, name, known = tags.get("building"), tags.get("name"), place["known_heights"]
    style = pick_style(tags, area, key, place)
    s = STYLES[style]
    levels = 1
    if s["hs"] == 0:                                  # a shed: one tall storey
        height = known.get(name, 11.0 if kind == "sports_centre" else s["hg"] + (2.0 if area > 3000 else 0.0) + (key % 3) * 0.5)
    elif style == "retail":
        height = known.get(name, max(8.0, s["hg"] + s["hs"] * (levels_of(tags, 2) - 1)))
    else:
        levels = levels_of(tags, 2 if style == "granite" and area < 160 else DEFAULT_LEVELS[style])
        if name in known:
            levels = max(1, round((known[name] - s["hg"]) / s["hs"]) + 1)
        height = s["hg"] + s["hs"] * (levels - 1)
    shape = tags.get("roof:shape")
    return style, levels, height, shape in PITCHED or (shape is None and style in ("granite", "harl", "townhouse", "buff", "white") and levels <= 4)


def survey_size(real, levels, shed, area):
    """A surveyed building's (storeys, height in metres, pitched roof?). levels: the map's storeys, used where the notes
    give none. pitched is None where the survey does not settle the roof, so the map's guess stands."""
    try:
        storeys = int(real.get("storeys") or 0) or levels
        h = float(real.get("height_m") or 0)
    except (TypeError, ValueError):
        storeys, h = levels, 0.0
    if real.get("roof") in ("gabled", "hipped") and not shed and area < 1200:
        pitched = True
    else:
        pitched = False if real.get("roof") in ("flat", "curved", "mono") else None
    return storeys, (h if 2.0 <= h <= 45 else max(1, storeys) * 3.0), pitched


def wall_top(height, pitched):
    """How tall a wall picture is: to the eaves, or to the top of a flat roof's parapet."""
    return height + (0.0 if pitched else PARAPET)


def front_wall_size(ident, tags, real, area, place):
    """(height in metres, flat roof?) of a building's front wall picture, as Builder.plan() decides them.
    ai_walls.py asks for pictures of this height, so a painted wall fits the building it goes on."""
    real = tidy_record(real)
    style, levels, height, pitched = map_size(tags, area, zlib.crc32(str(ident).encode()), place)
    if front_spec(tags, ident, style, area, place):
        pitched = False
    elif usable(real) and style != "retail":
        _, height, said = survey_size(real, levels, STYLES[style]["hs"] == 0, area)
        pitched = pitched if said is None else said
    return wall_top(height, pitched), not pitched


# ------------------------------------------------------------------ building the shapes

class Soup:
    """Loose triangles with a picture position at every corner."""

    def __init__(self):
        self.p, self.t = [], []

    def tri(self, a, b, c, ta, tb, tc):
        self.p += [a, b, c]
        self.t += [ta, tb, tc]

    def quad(self, a, b, c, d, ta, tb, tc, td):          # corners anticlockwise as seen from outside
        self.tri(a, b, c, ta, tb, tc)
        self.tri(a, c, d, ta, tc, td)

    def write(self, path):
        p, t = np.asarray(self.p, float).reshape(-1, 3, 3), np.asarray(self.t, float).reshape(-1, 2)
        n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
        n /= np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-9)
        with open(path, "w") as f:
            f.write("".join(f"v {x:.3f} {y:.3f} {z:.3f}\n" for x, y, z in p.reshape(-1, 3)))
            f.write("".join(f"vt {u:.4f} {v:.4f}\n" for u, v in t))
            f.write("".join(f"vn {x:.3f} {y:.3f} {z:.3f}\n" for x, y, z in n))
            f.write("".join(f"f {3*i+1}/{3*i+1}/{i+1} {3*i+2}/{3*i+2}/{i+1} {3*i+3}/{3*i+3}/{i+1}\n" for i in range(len(p))))


def make(found, ground, zero, photo_uv, survey=None, place=None):
    """found: building outlines (each with 'id', 'tags', 'e' and 'n' arrays in metres, and 'poly').
    Returns (soups, pictures, solids, counts): the triangles and the picture for each material, the solid shapes for
    collisions, and how many buildings of each kind were made."""
    builder = Builder(ground, zero, photo_uv, survey or {}, place or load_place(None))
    for b in found:
        builder.add(b)
    return builder.finish()


class FromAbove:
    """A roof that takes its picture from the aerial photograph straight above it, so every roof is the real one."""

    def __init__(self, soup, photo_uv):
        self.soup, self.photo_uv = soup, photo_uv

    def tri(self, a, b, c, *_):
        pts = np.array([a[:2], b[:2], c[:2]], float)
        self.soup.tri(a, b, c, *np.clip(self.photo_uv(pts[:, 0], pts[:, 1]), 0.001, 0.999))

    def quad(self, a, b, c, d, *_):
        self.tri(a, b, c)
        self.tri(a, c, d)


class Plan:
    """What has been decided about one building before any of it is drawn."""

    def __init__(self, **facts):
        self.__dict__.update(facts)


AI_WALLS = Path(__file__).parent / "textures" / "ai"   # front walls painted by ai_walls.py, one picture per building id
AI_SIDE = 1024                                          # those pictures are cut to this width: enough for the camera, light on the GPU


class Builder:
    """Turns building outlines into walls, roofs and signs, one building at a time: add() each, then finish()."""
    SMALL_KINDS = ("yes", "service", "shed", "hut", "kiosk", "garage", "garages", "toilets", "container")
    DEFAULT_LEVELS = DEFAULT_LEVELS
    PARAPET = PARAPET

    def __init__(self, ground, zero, photo_uv, survey, place):
        self.ground, self.zero, self.photo_uv, self.survey, self.place = ground, zero, photo_uv, survey, place
        self.surveyed = survey.get("buildings", {})
        self.soups, self.solids, self.counts = {}, [], {}
        self.signs, self.fronts, self.plains, self.placed = {}, {}, {}, []
        self.ai = {}                  # material -> (picture file, metres of wall the picture shows across)
        self.unread_ai = []           # painted walls left out: no readable .json beside the picture
        self.real_roof = FromAbove(self.soup("roof_photo"), photo_uv)

    # ---- small helpers
    def soup(self, name):
        return self.soups.setdefault(name, Soup())

    def count(self, what):
        self.counts[what] = self.counts.get(what, 0) + 1

    def paint(self, rgb):
        """A flat-coloured surface."""
        rgb = colour(rgb) or (150, 150, 150)
        self.plains["plain_%02x%02x%02x" % rgb] = rgb
        return self.soup("plain_%02x%02x%02x" % rgb)

    def put_sign(self, text, board, ink, ring, eave, z_floor, height, faces=None, where="top", size=None):
        """Fixes a sign board to a wall: the wall facing the way the survey says, or else the longer walls."""
        if not text or not str(text).strip():
            return
        text = str(text).strip()[:40]
        pic = sign_picture(text, board, ink, self.place["signs"])
        mat = "sign_%08x" % zlib.crc32((text + str(board) + str(ink)).encode())
        self.signs[mat] = pic
        aspect = pic[1]
        edges = []
        for a, c in zip(ring[:-1], ring[1:]):
            L = float(np.hypot(*(c - a)))
            if L < 3:
                continue
            bearing = math.degrees(math.atan2((c - a)[1], -(c - a)[0])) % 360      # the way this wall faces, 0 = north
            off = abs((bearing - faces + 180) % 360 - 180) if faces is not None else 0.0
            if off < 75:
                edges.append((L * math.cos(math.radians(off)), L, a, c))
        edges.sort(key=lambda e: -e[0])
        for _, L, a, c in edges[:1 if faces is not None else 4]:
            if faces is None and L < 7:
                continue
            h = min(max(0.5, size) if size else max(1.2, height * 0.38), 5.5, 0.9 * L / aspect, max(0.5, height * 0.6))
            w = h * aspect
            along = (c - a) / L
            out = np.array([along[1], -along[0]]) * 0.14
            p0, p1 = (a + c) / 2 - along * w / 2 + out, (a + c) / 2 + along * w / 2 + out
            z1 = eave - 0.25 if where in ("top", "gable") else z_floor + min(4.3, height - 0.15)
            z1 = max(z1, z_floor + h + 0.1)
            self.soup(mat).quad((*p0, z1 - h), (*p1, z1 - h), (*p1, z1), (*p0, z1), (0, 0), (1, 0), (1, 1), (0, 1))

    # ---- one building
    def add(self, b):
        """Draws one outline as whatever it is: nothing, a canopy, a small plain structure, or a full building."""
        tags = b["tags"]
        real = tidy_record(self.surveyed.get(str(b["id"])))
        if self.left_out(b, tags, real):
            return
        try:
            poly = orient(b["poly"] if "poly" in b else Polygon(np.column_stack([b["e"], b["n"]])).buffer(0), 1.0)
        except Exception:                             # a broken outline in the map: leave it out
            return
        if poly.geom_type != "Polygon" or poly.area < 6:
            return
        key = zlib.crc32(str(b["id"]).encode())
        heights = self.ground(b["e"], b["n"]) - self.zero
        z_base, z_floor = float(heights.min()) - 1.0, float(np.median(heights))   # floor at the typical ground level round the outline
        kind = tags.get("building")
        shelter = tags.get("amenity") == "bicycle_parking" or kind == "carport"
        if kind == "roof" or shelter:
            self.canopy(poly, z_floor, 2.4 if shelter else 4.0, key)
        elif tags.get("man_made") == "storage_tank" or "attraction" in tags or (
                kind in self.SMALL_KINDS and "addr:housenumber" not in tags and "building:levels" not in tags
                and poly.area < (300 if kind == "service" else 160)):
            self.small(poly, tags, real, z_base, z_floor, key)
        else:
            plan = self.plan(b, tags, real, poly, key, z_base, z_floor)
            self.walls(plan)
            self.name_signs(plan)
            self.roof(plan)

    def left_out(self, b, tags, real):
        """True for an outline that is not a standing building: says so in the counts where that is worth knowing."""
        if tags.get("building") == "no" or b["id"] in self.place["not_standing"] or "building:min_level" in tags:   # min_level: a part up on another building
            return True
        real = real or {}
        if str(b["id"]).startswith("ml") and not (real.get("standing") == "yes" or (not real.get("seen") and b["poly"].area >= 60)):
            self.count("traced, not confirmed")       # a machine-traced outline Street View could not back up
            return True
        if real.get("seen") and real.get("standing") == "no" and real.get("confidence") != "low":
            self.count("not standing")                # the survey found nothing above ground here
            return True
        return False

    def canopy(self, poly, z_floor, height, key):
        """A canopy or shelter: a slab on its own."""
        top = z_floor + height
        walls(self.soup("render_blank"), poly, top - 0.35, top, 1, 4.0, 6.4, key)
        flat_roof(self.soup("roof_photo"), poly, top, self.photo_uv)
        self.solids.append(solid(poly, top - 0.35, top))
        self.count("canopy")

    def small(self, poly, tags, real, z_base, z_floor, key):
        """Kiosks, substations, stores, tanks: one plain storey with the real roof, never a house."""
        top = z_floor + (4.0 if tags.get("man_made") == "storage_tank" else 2.6 if poly.area < 30 else 3.2)
        try:
            if usable(real) and 1.5 <= float(real.get("height_m") or 0) <= 9:
                top = z_floor + float(real["height_m"])
        except (TypeError, ValueError):               # the survey's height is not a number: keep the usual one
            pass
        walls(self.paint(sunlit(real["wall"], real.get("wall_material"))) if usable(real) else self.soup("block_blank"), poly, z_base, top, 1, 4.2, 5.6, key)
        self.placed.append(poly)
        flat_roof(self.soup("roof_photo"), poly, top, self.photo_uv)
        self.solids.append(solid(poly, z_base, top))
        self.count("small")

    def plan(self, b, tags, real, poly, key, z_base, z_floor):
        """Decides a full building's style, height, roof and wall pictures: from the map, then from the survey if it was seen."""
        kind = tags.get("building")
        style, levels, height, pitched = map_size(tags, poly.area, key, self.place)
        s = STYLES[style]
        self.count(style)
        shed = s["hs"] == 0
        shape = tags.get("roof:shape")
        p = Plan(b=b, tags=tags, real=real, poly=poly, key=key, z_base=z_base, z_floor=z_floor, kind=kind, style=style, s=s, shed=shed,
                 levels=levels, height=height, material=None, look=None, pitched=pitched,
                 hip=shape == "hipped" or style in ("harl", "buff"), chimneys=style == "granite",
                 front=front_spec(tags, b["id"], style, poly.area, self.place))
        self.placed.append(poly)
        if p.front:                                   # a shop painted as its real frontage, flat-roofed
            p.pitched = False
            p.material = f"front_{p.front}_{round(height)}"
            self.fronts[p.material] = (self.place["fronts"][p.front], wall_top(height, False))
        elif usable(real) and style != "retail":      # seen in Street View: its real height, walls, windows and roof
            storeys, p.height, said = survey_size(real, levels, shed, poly.area)
            if said is not None:
                p.pitched = said
            if said:
                p.hip = real["roof"] == "hipped"
            p.chimneys = bool(real.get("chimneys"))
            p.look = surveyed_look(real, max(1, min(storeys, 14)), not p.pitched)
            p.material = "look_%08x_%d" % (zlib.crc32(repr(sorted(p.look.items())).encode()), round(p.height * 2))
            self.fronts[p.material] = (p.look, wall_top(p.height, p.pitched))
        painted = AI_WALLS / f"{b['id']}.jpg"
        if painted.exists() and usable(real):     # a picture of its own front wall wins over any drawn look; the other walls keep one
            try:
                wide = float(json.loads(painted.with_suffix(".json").read_text())["wide_m"])
            except (OSError, ValueError, KeyError, TypeError):   # no readable notes beside it: how wide it is is unknown
                wide = None
                self.unread_ai.append(painted.name)
            if wide is not None:
                try:
                    storeys = max(1, min(int(real.get("storeys") or 1), 14))
                except (TypeError, ValueError):
                    storeys = 1
                side = self.fronts[p.material][0] if p.material else surveyed_look(real, storeys, not p.pitched)
                p.material = f"ai_{b['id']}"
                self.fronts[p.material] = (side, wall_top(p.height, p.pitched))
                self.ai[p.material] = (painted, wide)
                self.count("painted walls")
        p.eave = z_floor + p.height
        p.ring = np.asarray(poly.exterior.coords)
        return p

    def walls(self, p):
        """Every wall of the building, outer and courtyard, each with the right picture for its floor."""
        s, style, key = p.s, p.style, p.key
        seg = p.ring[1:] - p.ring[:-1]                # longest wall: where a shop or shed has its front
        front = seg[np.argmax(np.hypot(seg[:, 0], seg[:, 1]))]
        front = np.array([front[1], -front[0]]) / np.hypot(*front)
        viewer = (p.real or {}).get("viewer_en")
        if p.material in self.ai and viewer:          # a painted wall goes on the side the surveyor photographed
            best = -2.0
            for a, c in zip(p.ring[:-1], p.ring[1:]):
                L = float(np.hypot(*(c - a)))
                if L > 4:
                    normal = np.array([(c - a)[1], -(c - a)[0]]) / L
                    to_viewer = np.asarray(viewer, float) - (a + c) / 2
                    score = float(normal @ to_viewer) / max(float(np.hypot(*to_viewer)), 1e-6)
                    if score > best:
                        best, front = score, normal
        metric = lambda z0, z1: (0.0, (z1 - z0) / (2 * (s["hs"] or s["hg"] / 2)))    # plain wall: picture at true scale
        for r in [p.poly.exterior] + list(p.poly.interiors):
            pts = np.asarray(r.coords)
            for i, (a, c) in enumerate(zip(pts[:-1], pts[1:])):
                d = c - a
                L = float(np.hypot(*d))
                if L < 0.05:
                    continue
                normal = np.array([d[1], -d[0]]) / L
                is_front = L > 4 and float(normal @ front) > 0.85
                off = (key + i) % 4
                u0, u1 = off / 4, (off + max(1, round(L / s["bay"]))) / 4
                narrow = L < 0.55 * s["bay"]

                def band(name, z0, z1, v0, v1, ua=u0, ub=u1, a=a, c=c):
                    self.soup(name).quad((a[0], a[1], z0), (c[0], c[1], z0), (c[0], c[1], z1), (a[0], a[1], z1), (ua, v0), (ub, v0), (ub, v1), (ua, v1))

                if p.look:                            # below floor level, on sloping ground
                    self.paint(p.look["base"][0] if "base" in p.look else p.look["wall"]).quad(
                        (a[0], a[1], p.z_base), (c[0], c[1], p.z_base), (c[0], c[1], p.z_floor), (a[0], a[1], p.z_floor), (0, 0), (1, 0), (1, 1), (0, 1))
                else:
                    band(f"{style}_blank", p.z_base, p.z_floor, *((0.02, 0.1) if p.shed else metric(p.z_base, p.z_floor)))
                if p.material:                        # one painted picture for the whole wall height
                    across = self.ai[p.material][1] if is_front and p.material in self.ai else 24    # metres one picture covers
                    band(p.material + ("_front" if is_front else "_side"), p.z_floor, p.eave + (0.0 if p.pitched else self.PARAPET), 0.0, 1.0,
                         ua=off / 4, ub=off / 4 + L / across)
                    continue
                if p.shed:
                    band(f"{style}_{'ground' if is_front and not narrow else 'blank'}", p.z_floor, p.eave, 0.0, 1.0)
                elif narrow:
                    band(f"{style}_blank", p.z_floor, p.eave, *metric(p.z_floor, p.eave))
                else:
                    mid = p.z_floor + s["hg"]
                    band(f"{style}_ground", p.z_floor, mid, 0.0, 1.0)
                    if p.levels > 1:
                        band(f"{style}_upper", mid, p.eave, 0.0, (p.levels - 1) / 2)
                if not p.pitched:                     # a low wall round a flat roof, seen from both sides
                    top = p.eave + self.PARAPET
                    band(f"{style}_blank", p.eave, top, *metric(p.eave, top))
                    self.soup(f"{style}_blank").quad((c[0], c[1], p.eave), (a[0], a[1], p.eave), (a[0], a[1], top), (c[0], c[1], top), (u1, 0), (u0, 0), (u0, 0.08), (u1, 0.08))

    def name_signs(self, p):
        """The signs the survey read off the building, where it saw them; failing that, its map name on the longer walls."""
        tags, real = p.tags, p.real
        label = tags.get("name") or self.place["labels"].get(str(p.b["id"])) or self.place["label_by_kind"].get(p.kind)
        if usable(real):
            for sg in real.get("signs") or []:
                if isinstance(sg, dict) and sg.get("where") != "free_standing":
                    try:                              # only the survey's own numbers are allowed to be bad
                        faces = float(sg["faces"]) if sg.get("faces") is not None else None
                        size = max(float(sg.get("height_m") or 0), 0.75, p.height * 0.2 if p.poly.area > 400 else 0)
                    except (TypeError, ValueError):
                        self.count("signs skipped")
                        continue
                    self.put_sign(sg.get("text"), colour(sg.get("board")) or (38, 42, 50), colour(sg.get("ink")) or (255, 255, 255), p.ring, p.eave, p.z_floor, p.height,
                                  faces=faces, where=sg.get("where") or "top", size=size)
        elif label and not any(w in label for w in self.place["no_sign"]):
            self.put_sign(label, None, None, p.ring, p.eave, p.z_floor, p.height, where="top" if (p.shed or p.style == "retail" or p.material) else "band")

    def roof(self, p):
        """The roof, flat or pitched, always showing the aerial photograph; the solid shape for collisions; any dome the place lists."""
        rise = 0.0
        if not p.pitched:
            flat_roof(self.soup("roof_photo"), p.poly, p.eave, self.photo_uv)
        else:
            gable_wall = self.paint(p.look["wall"]) if p.look else self.soup(f"{p.style}_blank")
            box = p.poly.minimum_rotated_rectangle
            if box.geom_type == "Polygon" and p.poly.area / box.area > 0.9:
                rise = ridge_roof(self.real_roof, gable_wall, box, p.eave, hipped=p.hip, scale=2 * (p.s["hs"] or 3.0), bay=p.s["bay"], chimneys=p.chimneys)
            else:
                rise = hip_field_roof(self.real_roof, p.poly, p.eave)
        self.solids.append(solid(p.poly, p.z_base, p.eave + (self.PARAPET if not p.pitched else rise * 0.5)))
        dome = self.place["domes"].get(p.tags.get("name"))
        if dome:                                      # an eight-sided roof with a small square lantern on top
            cx, cy = p.poly.centroid.x, p.poly.centroid.y
            z0, z1, R, half = p.eave + self.PARAPET, p.eave + dome["top"], dome["radius"], dome["lantern"]
            ring8 = [(cx + R * np.cos(np.pi / 8 + k * np.pi / 4), cy + R * np.sin(np.pi / 8 + k * np.pi / 4)) for k in range(8)]
            for k in range(8):
                p0, p1 = ring8[k], ring8[(k + 1) % 8]
                self.real_roof.tri((*p0, z0), (*p1, z0), (cx, cy, z1))
            lantern = [(cx + half * np.cos(np.pi / 4 + k * np.pi / 2), cy + half * np.sin(np.pi / 4 + k * np.pi / 2)) for k in range(4)]
            for k in range(4):
                p0, p1 = lantern[k], lantern[(k + 1) % 4]
                self.soup("render_blank").quad((*p0, z1 - 1.2), (*p1, z1 - 1.2), (*p1, z1 + 2.4), (*p0, z1 + 2.4), (0, 0), (0.1, 0), (0.1, 0.3), (0, 0.3))
                self.soup("roof_terracotta").tri((*p0, z1 + 2.4), (*p1, z1 + 2.4), (cx, cy, z1 + 3.6), (0, 0), (0.5, 0), (0.25, 0.4))

    # ---- when every building is in
    def finish(self):
        """Adds what the survey saw between the buildings, paints every picture that was used, and hands it all back."""
        if self.unread_ai:
            print(f"  {len(self.unread_ai)} painted walls left out, no readable .json beside them in textures/ai: "
                  + ", ".join(self.unread_ai[:5]) + (" ..." if len(self.unread_ai) > 5 else ""), flush=True)
        extras(self.survey, self.soup, self.paint, self.placed, self.ground, self.zero, self.photo_uv, self.solids, self.counts)
        pictures = {"roof_terracotta": roofing((178, 88, 54))}
        pictures.update({k: v[0] for k, v in self.signs.items()})
        for material, (spec, height) in self.fronts.items():
            seed = zlib.crc32(material.encode())
            pictures[material + "_front"], pictures[material + "_side"] = front_picture(spec, height, True, seed), front_picture(spec, height, False, seed)
            if material in self.ai:
                im = Image.open(self.ai[material][0]).convert("RGB")
                pictures[material + "_front"] = im.resize((AI_SIDE, round(AI_SIDE * im.height / im.width)), Image.LANCZOS)
        for material, rgb in self.plains.items():
            pictures[material] = Tex(4.0, 4.0, 64, 64, rgb, zlib.crc32(material.encode()), 5, 3).im
        if "leaf" in self.soups:
            pictures["leaf"] = Tex(4.0, 4.0, 256, 256, (52, 78, 42), 7, 24, 16).im
        for style in STYLES:
            for part, im in facade_set(style, zlib.crc32(style.encode())).items():
                pictures[f"{style}_{part}"] = im
        return {k: v for k, v in self.soups.items() if v.p}, pictures, self.solids, self.counts


def extras(survey, soup, plain, placed, ground, zero, photo_uv, solids, counts):
    """What the Street View survey saw that the map does not have: unmapped buildings, and the walls, hedges, railings and trees between."""
    taken = shapely.unary_union(placed) if placed else None
    z_at = lambda e, n: float(ground(np.array([e]), np.array([n]))[0] - zero)

    def turn_of(e, n):                                                   # face the same way as the nearest mapped building
        if not placed:
            return 0.0
        near = min(placed, key=lambda p: (p.centroid.x - e) ** 2 + (p.centroid.y - n) ** 2)
        c = np.asarray(near.minimum_rotated_rectangle.exterior.coords)
        d = c[1] - c[0]
        return math.atan2(d[1], d[0])

    for m in survey.get("missing", []):
        try:
            e, n, (w, d) = float(m["e"]), float(m["n"]), [min(60.0, max(3.0, float(v))) for v in m["size_m"]]
            if not m.get("storeys") or "open frame" in str(m.get("what")):
                continue                                                 # an open frame or canopy, not a walled building
            h = min(30.0, max(2.5, float(m["storeys"]) * 3.0))
        except (KeyError, TypeError, ValueError):
            continue
        poly = shapely.affinity.rotate(shapely.geometry.box(e - w / 2, n - d / 2, e + w / 2, n + d / 2), turn_of(e, n), use_radians=True)
        if taken is not None and poly.intersection(taken).area > 0.25 * poly.area:
            continue                                                     # the map has something here after all
        zs = [z_at(x, y) for x, y in poly.exterior.coords]
        z0, z1 = min(zs) - 1.0, float(np.median(zs)) + h
        walls(plain(m.get("wall")), poly, z0, z1, 1, 4.0, 6.0, 0)
        flat_roof(soup("roof_photo"), orient(poly, 1.0), z1, photo_uv)
        solids.append(solid(poly, z0, z1))
        counts["added from survey"] = counts.get("added from survey", 0) + 1
        taken = poly.buffer(4) if taken is None else taken.union(poly.buffer(4))    # so two zones reporting the same one add it once

    def tree(e, n, h):
        h = min(22.0, max(3.0, h))
        z = z_at(e, n)
        trunk = plain((92, 74, 58))
        for k in range(4):
            a0, a1 = k * math.pi / 2, (k + 1) * math.pi / 2
            p, q = (e + 0.22 * math.cos(a0), n + 0.22 * math.sin(a0)), (e + 0.22 * math.cos(a1), n + 0.22 * math.sin(a1))
            trunk.quad((*p, z), (*q, z), (*q, z + 0.45 * h), (*p, z + 0.45 * h), (0, 0), (1, 0), (1, 1), (0, 1))
        ball = trimesh.creation.icosphere(subdivisions=1)
        v = ball.vertices * [0.3 * h, 0.3 * h, 0.36 * h] + [e, n, z + 0.66 * h]
        for f in ball.faces:
            soup("leaf").tri(*[tuple(v[i]) for i in f], *[((v[i][0] + v[i][2]) % 4 / 4, (v[i][1] + v[i][2]) % 4 / 4) for i in f])
        counts["trees"] = counts.get("trees", 0) + 1

    for s in survey.get("street", []):
        try:
            what, a = s.get("what"), np.array(s["from_en"], float)
            c = np.array(s["to_en"], float) if s.get("to_en") else None
            h = float(s.get("height_m") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if what in ("tree", "trees_row"):
            spots = [a] if c is None or what == "tree" else [a + (c - a) * k / max(1, round(np.hypot(*(c - a)) / 9)) for k in range(max(1, round(np.hypot(*(c - a)) / 9)) + 1)]
            for p in spots[:40]:
                if taken is None or not taken.contains(shapely.geometry.Point(*p)):
                    tree(p[0], p[1], h or 8.0)
        elif what in ("wall", "fence", "railings", "hedge", "sea_wall", "gate") and c is not None and 1.0 < np.hypot(*(c - a)) < 400:
            h = min(4.0, max(0.4, h or 1.2))
            thick = 0.9 if what == "hedge" else 0.25
            along = (c - a) / np.hypot(*(c - a))
            side = np.array([along[1], -along[0]]) * thick / 2
            sp = plain(s.get("colour") or ((60, 84, 48) if what == "hedge" else (150, 146, 138)))
            steps = max(1, int(np.hypot(*(c - a)) / 8))
            for k in range(steps):                                       # in short lengths, so it follows the ground
                p, q = a + (c - a) * k / steps, a + (c - a) * (k + 1) / steps
                zp, zq = z_at(*p), z_at(*q)
                for sgn in (1, -1):
                    p1, q1 = (p + side * sgn, q + side * sgn) if sgn == 1 else (q - side, p - side)
                    z1, z2 = (zp, zq) if sgn == 1 else (zq, zp)
                    sp.quad((*p1, z1 - 0.3), (*q1, z2 - 0.3), (*q1, z2 + h), (*p1, z1 + h), (0, 0), (1, 0), (1, 1), (0, 1))
                sp.quad((*(p + side), zp + h), (*(q + side), zq + h), (*(q - side), zq + h), (*(p - side), zp + h), (0, 0), (1, 0), (1, 1), (0, 1))
            counts["walls and hedges"] = counts.get("walls and hedges", 0) + 1


def walls(sp, poly, z0, z1, levels, bay, scale, key):
    for r in [poly.exterior] + list(poly.interiors):
        pts = np.asarray(r.coords)
        for a, c in zip(pts[:-1], pts[1:]):
            L = float(np.hypot(*(c - a)))
            if L > 0.05:
                sp.quad((a[0], a[1], z0), (c[0], c[1], z0), (c[0], c[1], z1), (a[0], a[1], z1),
                        (0, 0), (L / (4 * bay), 0), (L / (4 * bay), (z1 - z0) / scale), (0, (z1 - z0) / scale))


def solid(poly, z0, z1):
    m = trimesh.creation.extrude_polygon(poly, z1 - z0)
    m.apply_translation((0, 0, z0))
    return m


def turns_right(u, v):
    """True if going along u then v is a clockwise turn, seen from above."""
    return u[0] * v[1] - u[1] * v[0] < 0


def flat_roof(sp, poly, z, photo_uv):
    v, f = trimesh.creation.triangulate_polygon(poly)
    uv = np.clip(photo_uv(v[:, 0], v[:, 1]), 0.001, 0.999)
    for i, j, k in f:
        if turns_right(v[j] - v[i], v[k] - v[i]):
            j, k = k, j
        sp.tri((*v[i], z), (*v[j], z), (*v[k], z), uv[i], uv[j], uv[k])


def ridge_roof(sp, gable, box, eave, hipped, scale, bay, chimneys=False):
    """A pitched roof over a near-rectangular building: ridge along the long side. Returns its height."""
    c = np.asarray(orient(box, 1.0).exterior.coords)[:4]
    if np.hypot(*(c[1] - c[0])) < np.hypot(*(c[2] - c[1])):
        c = np.roll(c, -1, axis=0)                                   # c0->c1 is now a long side
    long_, short = c[1] - c[0], c[3] - c[0]
    L, W = float(np.hypot(*long_)), float(np.hypot(*short))
    ul, us = long_ / L, short / W
    rise = min(math.tan(math.radians(36)) * W / 2, 4.5)
    over = 0.3
    o = c[0] - ul * over - us * over                                 # roof edge overhangs the walls a little
    Lo, Wo = L + 2 * over, W + 2 * over
    drop = rise * over / (W / 2)
    inset = max(0.0, min(Wo / 2, Lo / 2 - 0.5)) if hipped else 0.0
    P = lambda along, across, up: (*(o + ul * along + us * across), eave + up)
    r0, r1 = P(inset, Wo / 2, rise), P(Lo - inset, Wo / 2, rise)
    slope = math.hypot(Wo / 2, rise + drop)
    t = ((0, 0), (Lo / 4, 0), ((Lo - inset) / 4, slope / 4), (inset / 4, slope / 4))
    sp.quad(P(0, 0, -drop), P(Lo, 0, -drop), r1, r0, *t)             # the two long slopes
    sp.quad(P(Lo, Wo, -drop), P(0, Wo, -drop), r0, r1, *t)
    if chimneys and not hipped and L > 7:                            # a stone chimney stack at each end of the ridge
        for along in (over + 0.9, Lo - over - 0.9):
            c4 = [P(along + da, Wo / 2 + dw, 0)[:2] for da, dw in ((-0.7, -0.35), (0.7, -0.35), (0.7, 0.35), (-0.7, 0.35))]
            z0, z1 = eave + rise - 0.9, eave + rise + 1.3
            for k in range(4):
                a, b = c4[k], c4[(k + 1) % 4]
                gable.quad((*a, z0), (*b, z0), (*b, z1), (*a, z1), (0, 0), (0.1, 0), (0.1, 0.35), (0, 0.35))
            gable.quad(*[(*p, z1) for p in c4], (0, 0), (0.1, 0), (0.1, 0.05), (0, 0.05))
    for end, r in ((0, r0), (1, r1)):                                # the two ends
        a, b = P(end * Lo, 0, -drop), P(end * Lo, Wo, -drop)
        if hipped:
            tri = (b, a, r) if end == 0 else (a, b, r)
            sp.tri(*tri, (0, 0), (Wo / 4, 0), (Wo / 8, slope / 4))
        else:                                                        # a wall triangle under the ridge
            ga, gb, gr = P(over + end * L, over, 0), P(over + end * L, over + W, 0), P(over + end * L, Wo / 2, rise)
            tri = (gb, ga, gr) if end == 0 else (ga, gb, gr)
            gable.tri(*tri, (0, 0), (W / (4 * bay), 0), (W / (8 * bay), rise / scale))
    return rise


def hip_field_roof(sp, poly, eave, pitch=32.0, cap=3.2):
    """A hipped roof over any outline: every point rises with its distance from the nearest wall, up to a cap."""
    edge = shapely.segmentize(poly.boundary, 1.5)
    pts = [np.asarray(g.coords) for g in (edge.geoms if hasattr(edge, "geoms") else [edge])]
    x0, y0, x1, y1 = poly.bounds
    gx, gy = np.meshgrid(np.arange(x0 + 0.6, x1, 1.2), np.arange(y0 + 0.6, y1, 1.2))
    grid = np.column_stack([gx.ravel(), gy.ravel()])
    inside = shapely.contains_xy(poly.buffer(-0.5), grid[:, 0], grid[:, 1]) if len(grid) else np.zeros(0, bool)
    allp = np.vstack(pts + [grid[inside]])
    slope = math.tan(math.radians(pitch))
    top = 0.0
    for t in shapely.delaunay_triangles(MultiPoint(allp)).geoms:
        if not poly.buffer(0.01).contains(t.representative_point()):
            continue
        c = np.asarray(t.exterior.coords)[:3]
        if turns_right(c[1] - c[0], c[2] - c[0]):
            c = c[::-1]
        h = np.minimum(shapely.distance(poly.boundary, shapely.points(c)) * slope, cap)
        top = max(top, float(h.max()))
        sp.tri(*[(c[i, 0], c[i, 1], eave + h[i]) for i in range(3)], *[(c[i, 0] / 4, c[i, 1] / 4) for i in range(3)])
    return top
