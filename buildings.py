"""Turns OpenStreetMap building outlines into buildings that look like buildings, for build_real_world.py.

Each building gets a style from what the map says it is (flats, house, shop, warehouse ...), walls divided into
storeys and window bays with a drawn facade (granite, roughcast, brick, shopfront, steel cladding), and a roof:
pitched slate where the map says so or the building is a house, otherwise flat with the satellite photo on it.

What is real: outline, position, storey count and roof shape where the map records them, and flat-roof photos.
What is a sensible guess: storey count and roof shape where the map is silent, and all wall colours and windows.
"""
import math
import zlib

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
        g.rect(bay + 0.8, 0, bay + 0.9, 4.7, (60, 62, 66)); g.rect(2 * bay - 0.9, 0, 2 * bay - 0.8, 4.7, (60, 62, 66))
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
    # colours and layouts follow Google Street View of the streets named in STREETS below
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
STREETS = {  # what the homes on each street look like
    "Urquhart Road": "granite", "Urquhart Terrace": "granite", "Park Road": "granite", "Seaforth Road": "granite", "Park Road Court": "granite",
    "Urquhart Court": "white",
    "Frater Place": "townhouse", "Bothwell Road": "townhouse",
    "Constitution Street": "buff", "Bannermill Place": "buff", "Links Road": "buff", "Beach Boulevard": "buff", "Ocean Apartments": "buff",
    "South Constitution Street": "buff", "Constitution Lane": "buff", "Hanover Street": "buff", "Castlehill": "buff", "Merkland Lane": "buff",
    "Wales Street": "block", "Pittodrie Place": "harl", "Roslin Place": "harl",
}
KNOWN_HEIGHTS = {"Richard Donald Stand": 24, "Main Stand": 14, "South Stand": 14, "Linx Ice Arena": 12, "Beach Ballroom": 10.5,
                 "Cineworld": 16, "Asda": 9.5, "Transition Extreme Sports": 10}                # rough real heights, metres
SIGNS = {  # sign board colour, lettering colour: each shop's own colours, approximately; plain lettering, not their logos
    "Asda": ((104, 165, 28), (255, 255, 255)), "Cineworld": ((20, 20, 22), (226, 30, 38)), "The Range": ((238, 118, 35), (255, 255, 255)),
    "Home Bargains": ((250, 250, 250), (200, 20, 40)), "Iceland": ((218, 37, 29), (255, 255, 255)), "Pets at Home": ((0, 122, 62), (255, 255, 255)),
    "Smyths": ((0, 84, 166), (255, 221, 0)), "Costa": ((109, 31, 55), (255, 255, 255)), "Card Factory": ((0, 61, 165), (255, 205, 0)),
    "Pizza Hut": ((200, 16, 46), (255, 255, 255)), "Linx Ice Arena": ((92, 45, 130), (255, 255, 255)),
}
SIGNS.update({"Codona's Sunset Boulevard": ((232, 226, 210), (40, 50, 150)), "Transition Extreme": ((250, 250, 250), (200, 30, 40))})
BLOCK = (196, 172, 150)                                                  # the pinkish-buff blockwork used all over the two retail parks
FRONTS = {  # how each kind of frontage is painted, from Street View of the retail and leisure parks (2019 to 2026 pictures)
    "asda": dict(wall=(236, 238, 238), base=(BLOCK, 3.2), glass=(40, 70, 150), canopy=(246, 246, 246)),
    "retail": dict(wall=(214, 217, 220), base=(BLOCK, 3.2), glass=(60, 70, 90), canopy=(72, 76, 82)),
    "cinema": dict(wall=(188, 170, 140), top=((52, 54, 60), 0.36), courses=True),
    "sunset": dict(wall=(232, 226, 210), stripe=((30, 70, 170), 0.45)),
    "leisure_big": dict(wall=(176, 160, 134), top=((38, 58, 120), 0.3), line=(214, 110, 70), courses=True),
    "leisure_unit": dict(wall=(186, 172, 146), glass=(40, 42, 48), courses=True),
    "silver": dict(wall=(198, 202, 204), ribs=True),
}
LABELS = {463336958: "Codona's Sunset Boulevard"}


def front_spec(tags, ident, style, area):
    name, street = tags.get("name", ""), tags.get("addr:street", "")
    key = ("asda" if name == "Asda" else "cinema" if name == "Cineworld" else "sunset" if ident == 463336958
           else "silver" if tags.get("building") == "sports_centre"
           else ("leisure_big" if area > 1500 else "leisure_unit") if "Leisure Park" in street or name == "The Range"
           else "retail" if style == "retail" else None)
    return key


SPECKLE = {"granite": 12, "harl": 9, "render": 4, "brick": 10, "block": 6, "cladding": 3, "concrete": 6, "timber": 6, "glass": 2}


def front_picture(f, Ht, front, seed=1):
    """One 24 m stretch of a building's wall, full height, painted as the real one is. f says how: see FRONTS and surveyed_look()."""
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


NO_SIGN = ("Substation", "Stand", "Renaissance", "Constitution Court", "Supporter Engagement")


def sign_picture(name, board=None, ink=None):
    """A sign board with the place's name on it. Returns the picture and its width divided by its height."""
    if board is None or ink is None:
        board, ink = SIGNS.get(name, ((38, 42, 50), (255, 255, 255)))
    board, ink = tuple(int(v) for v in board), tuple(int(v) for v in ink)
    if sum(abs(a - b) for a, b in zip(board, ink)) < 90:                 # lettering must stand out from its board
        ink = (255, 255, 255) if sum(board) < 380 else (20, 20, 24)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Helvetica.ttc", 92, index=1)
    except Exception:
        font = ImageFont.load_default()
    l, top, r, bottom = font.getbbox(name)
    im = Image.new("RGB", (r - l + 110, 150), board)
    d = ImageDraw.Draw(im)
    d.text((im.width / 2, 75), name, font=font, fill=ink, anchor="mm")
    d.rectangle([0, 0, im.width - 1, 149], outline=tuple(int(v * 0.7) for v in board), width=5)
    return im, im.width / 150


NOT_STANDING = {1106575933, 1106645451,     #  the Esplanade public toilets: below the promenade in the sea wall, nothing above ground (Street View, April 2026)
                1137687213}                # Codona's open-air rides: a fenced yard in the aerial photograph, not a building
PITCHED = {"gabled", "gambrel", "hipped", "double_saltbox", "half-hipped", "saltbox", "mansard"}


def pick_style(tags, area, key):
    kind, name = tags.get("building", "yes"), tags.get("name", "")
    if kind == "grandstand" or "Stand" in name:
        return "stand"
    if kind in ("retail", "supermarket") or tags.get("shop") or tags.get("brand"):
        return "retail"
    if name in ("Beach Ballroom",) or tags.get("amenity") in ("cafe", "restaurant", "fast_food", "ice_cream"):
        return "render"
    if kind == "sports_centre":
        return "shed_grey"                                           # Transition Extreme: a tall plain hall
    if kind in ("warehouse", "industrial", "shed", "service") or (kind == "yes" and area > 900):
        return ("shed_blue", "shed_green", "shed_grey")[key % 3]
    if kind in ("apartments", "residential", "house", "terrace", "detached", "semidetached_house"):
        street = STREETS.get(tags.get("addr:street"))
        if street == "townhouse" and kind == "apartments":
            return "buff"                                            # the flats in the townhouse streets are buff brick too
        if street:
            return street
        if tags.get("name") == "Renaissance":
            return "buff"
        return "block" if levels_of(tags, 3) >= 5 else "harl"
    if kind == "yes" and area < 160:
        return "granite"
    return "brick"


def levels_of(tags, default):
    try:
        return max(1, int(float(str(tags["building:levels"]).split(";")[0])))
    except (KeyError, ValueError):
        return default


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


def make(found, ground, zero, photo_uv, half, survey=None):
    """found: OpenStreetMap ways (with 'tags' and 'e', 'n' outline arrays in metres). Returns (soups, pictures, solids, counts)."""
    soups, solids, counts = {}, [], {}
    soup = lambda name: soups.setdefault(name, Soup())

    class FromAbove:
        """A roof that takes its picture from the aerial photograph straight above it, so every roof is the real one."""
        def tri(self, a, b, c, *_):
            pts = np.array([a[:2], b[:2], c[:2]], float)
            soup("roof_photo").tri(a, b, c, *np.clip(photo_uv(pts[:, 0], pts[:, 1]), 0.001, 0.999))

        def quad(self, a, b, c, d, *_):
            self.tri(a, b, c)
            self.tri(a, c, d)
    real_roof = FromAbove()
    signs, fronts, plains, placed = {}, {}, {}, []
    surveyed = (survey or {}).get("buildings", {})

    def paint(rgb):
        """A flat-coloured surface."""
        rgb = colour(rgb) or (150, 150, 150)
        plains["plain_%02x%02x%02x" % rgb] = rgb
        return soup("plain_%02x%02x%02x" % rgb)

    def put_sign(text, board, ink, ring, eave, z_floor, height, faces=None, where="top", size=None):
        """Fixes a sign board to a wall: the wall facing the way the survey says, or else the longer walls."""
        if not text or not str(text).strip():
            return
        text = str(text).strip()[:40]
        pic = sign_picture(text, board, ink)
        mat = "sign_%08x" % zlib.crc32((text + str(board) + str(ink)).encode())
        signs[mat] = pic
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
            soup(mat).quad((*p0, z1 - h), (*p1, z1 - h), (*p1, z1), (*p0, z1), (0, 0), (1, 0), (1, 1), (0, 1))
    for b in found:
        tags = b["tags"]
        cmat = None                                                      # set afresh for each building that has a painted front
        if tags.get("building") == "no" or b["id"] in NOT_STANDING or "building:min_level" in tags:   # min_level: a part up on another building
            continue
        real = surveyed.get(str(b["id"]))
        if str(b["id"]).startswith("ml") and not ((real or {}).get("standing") == "yes" or (not (real or {}).get("seen") and b["poly"].area >= 60)):
            counts["traced, not confirmed"] = counts.get("traced, not confirmed", 0) + 1   # a machine-traced outline Street View could not back up
            continue
        if real and real.get("seen") and real.get("standing") == "no" and real.get("confidence") != "low":
            counts["not standing"] = counts.get("not standing", 0) + 1     # the survey found nothing above ground here
            continue
        try:
            poly = orient(b["poly"] if "poly" in b else Polygon(np.column_stack([b["e"], b["n"]])).buffer(0), 1.0)
        except Exception:
            continue
        if poly.geom_type != "Polygon" or poly.area < 6:
            continue
        key = zlib.crc32(str(b["id"]).encode())
        gz_ = ground(b["e"], b["n"]) - zero
        z_base, z_floor = float(gz_.min()) - 1.0, float(np.median(gz_))   # floor at the typical ground level round the outline
        kind = tags.get("building")
        shelter = tags.get("amenity") == "bicycle_parking" or kind == "carport"
        if kind == "roof" or shelter:                                                    # a canopy: a slab on its own
            top = z_floor + (2.4 if shelter else 4.0)
            walls(soup("render_blank"), poly, top - 0.35, top, 1, 4.0, 6.4, key)
            flat_roof(soup("roof_photo"), poly, top, photo_uv)
            solids.append(solid(poly, top - 0.35, top))
            counts["canopy"] = counts.get("canopy", 0) + 1
            continue
        lowly = kind in ("yes", "service", "shed", "hut", "kiosk", "garage", "garages", "toilets", "container")
        if tags.get("man_made") == "storage_tank" or "attraction" in tags or (lowly and "addr:housenumber" not in tags and "building:levels" not in tags
                                                       and poly.area < (300 if kind == "service" else 160)):
            # kiosks, substations, stores, tanks: one plain storey with the real roof, never a house
            top = z_floor + (4.0 if tags.get("man_made") == "storage_tank" else 2.6 if poly.area < 30 else 3.2)
            try:
                if usable(real) and 1.5 <= float(real.get("height_m") or 0) <= 9:
                    top = z_floor + float(real["height_m"])
            except (TypeError, ValueError):
                pass
            walls(paint(sunlit(real["wall"], real.get("wall_material"))) if usable(real) else soup("block_blank"), poly, z_base, top, 1, 4.2, 5.6, key)
            placed.append(poly)
            flat_roof(soup("roof_photo"), poly, top, photo_uv)
            solids.append(solid(poly, z_base, top))
            counts["small"] = counts.get("small", 0) + 1
            continue
        style = pick_style(tags, poly.area, key)
        s = STYLES[style]
        counts[style] = counts.get(style, 0) + 1
        shed, retail = s["hs"] == 0, style == "retail"
        if shed:
            height = KNOWN_HEIGHTS.get(tags.get("name"), 11.0 if kind == "sports_centre" else s["hg"] + (2.0 if poly.area > 3000 else 0.0) + (key % 3) * 0.5)
            levels = 1
        elif retail:
            height = KNOWN_HEIGHTS.get(tags.get("name"), max(8.0, s["hg"] + s["hs"] * (levels_of(tags, 2) - 1)))
            levels = 1 + max(1, round((height - s["hg"]) / s["hs"]))
        else:
            levels = levels_of(tags, {"granite": 2 if poly.area < 160 else 3, "harl": 2, "block": 6, "brick": 2, "render": 1, "white": 4, "buff": 4, "townhouse": 3}[style])
            if tags.get("name") in KNOWN_HEIGHTS:
                levels = max(1, round((KNOWN_HEIGHTS[tags["name"]] - s["hg"]) / s["hs"]) + 1)
            height = s["hg"] + s["hs"] * (levels - 1)
        eave = z_floor + height
        shape = tags.get("roof:shape")
        pitched = shape in PITCHED or (shape is None and style in ("granite", "harl", "townhouse", "buff", "white") and levels <= 4)
        roof = "roof_" + s.get("roof", "slate")
        custom = front_spec(tags, b["id"], style, poly.area)
        hip, stacks = shape == "hipped" or style in ("harl", "buff"), style == "granite"
        placed.append(poly)
        if custom:                                                       # a shop painted as its real frontage, flat-roofed
            pitched = False
            cmat = f"front_{custom}_{round(height)}"
            fronts[cmat] = (FRONTS[custom], height + 0.45)
        if usable(real) and not custom and style != "retail":            # seen in Street View: its real height, walls, windows and roof
            try:
                storeys = int(real.get("storeys") or 0) or levels
                h = float(real.get("height_m") or 0)
            except (TypeError, ValueError):
                storeys, h = levels, 0.0
            height = h if 2.0 <= h <= 45 else storeys * 3.0
            eave = z_floor + height
            if real.get("roof") in ("gabled", "hipped") and not shed and poly.area < 1200:
                pitched, hip = True, real["roof"] == "hipped"
            elif real.get("roof") in ("flat", "curved", "mono"):
                pitched = False
            stacks = bool(real.get("chimneys"))
            look = surveyed_look(real, max(1, min(storeys, 14)), not pitched)
            custom = "surveyed"
            cmat = "look_%08x_%d" % (zlib.crc32(repr(sorted(look.items())).encode()), round(height * 2))
            fronts[cmat] = (look, height + (0.0 if pitched else 0.45))
        # longest wall: where a shop or shed has its front
        ring = np.asarray(poly.exterior.coords)
        seg = ring[1:] - ring[:-1]
        front = seg[np.argmax(np.hypot(seg[:, 0], seg[:, 1]))]
        front = np.array([front[1], -front[0]]) / np.hypot(*front)
        for r in [poly.exterior] + list(poly.interiors):
            pts = np.asarray(r.coords)
            for i, (a, c) in enumerate(zip(pts[:-1], pts[1:])):
                d = c - a
                L = float(np.hypot(*d))
                if L < 0.05:
                    continue
                normal = np.array([d[1], -d[0]]) / L
                is_front = L > 4 and float(normal @ front) > 0.85
                nb = max(1, round(L / s["bay"]))
                off = (key + i) % 4
                u0, u1 = off / 4, (off + nb) / 4
                plain = L < 0.55 * s["bay"]

                def band(name, z0, z1, v0, v1, ua=u0, ub=u1):
                    soup(name).quad((a[0], a[1], z0), (c[0], c[1], z0), (c[0], c[1], z1), (a[0], a[1], z1), (ua, v0), (ub, v0), (ub, v1), (ua, v1))

                metric = lambda z0, z1: (0.0, (z1 - z0) / (2 * (s["hs"] or s["hg"] / 2)))    # plain wall: picture at true scale
                if custom == "surveyed":                                 # below floor level, on sloping ground
                    spec = fronts[cmat][0]
                    paint(spec["base"][0] if "base" in spec else spec["wall"]).quad((a[0], a[1], z_base), (c[0], c[1], z_base), (c[0], c[1], z_floor), (a[0], a[1], z_floor), (0, 0), (1, 0), (1, 1), (0, 1))
                else:
                    band(f"{style}_blank", z_base, z_floor, *((0.02, 0.1) if shed else metric(z_base, z_floor)))
                if custom:
                    band(cmat + ("_front" if is_front else "_side"), z_floor, eave + (0.0 if pitched else 0.45), 0.0, 1.0, ua=off / 4, ub=off / 4 + L / 24)
                    continue
                if shed:
                    band(f"{style}_{'ground' if is_front and not plain else 'blank'}", z_floor, eave, 0.0, 1.0)
                else:
                    mid = z_floor + s["hg"]
                    if plain:
                        band(f"{style}_blank", z_floor, eave, *metric(z_floor, eave))
                    else:
                        if retail and not is_front:
                            band("retail_blank", z_floor, mid, *metric(z_floor, mid))
                        else:
                            band(f"{style}_ground", z_floor, mid, 0.0, 1.0)
                        if levels > 1:
                            band(f"{style}_upper", mid, eave, 0.0, (levels - 1) / 2)
                if not pitched:                                                          # a low wall round a flat roof, seen from both sides
                    top = eave + 0.45
                    name = "retail_upper" if retail else f"{style}_blank"
                    band(name, eave, top, *metric(eave, top))
                    soup(name).quad((c[0], c[1], eave), (a[0], a[1], eave), (a[0], a[1], top), (c[0], c[1], top), (u1, 0), (u0, 0), (u0, 0.08), (u1, 0.08))
        label = tags.get("name") or LABELS.get(b["id"]) or ("Transition Extreme" if kind == "sports_centre" else None)
        if usable(real):                                                 # the signs the survey read off the building, where it saw them
            for sg in real.get("signs") or []:
                if isinstance(sg, dict) and sg.get("where") != "free_standing":
                    try:                                         # only the survey's own numbers are allowed to be bad
                        faces = float(sg["faces"]) if sg.get("faces") is not None else None
                        size = max(float(sg.get("height_m") or 0), 0.75, height * 0.2 if poly.area > 400 else 0)
                    except (TypeError, ValueError):
                        counts["signs skipped"] = counts.get("signs skipped", 0) + 1
                        continue
                    put_sign(sg.get("text"), colour(sg.get("board")) or (38, 42, 50), colour(sg.get("ink")) or (255, 255, 255), ring, eave, z_floor, height,
                             faces=faces, where=sg.get("where") or "top", size=size)
        elif label and not any(w in label for w in NO_SIGN):             # not surveyed: its map name on the longer walls
            put_sign(label, None, None, ring, eave, z_floor, height, where="top" if (shed or retail or custom) else "band")
        blank = "retail_upper" if retail else f"{style}_blank"
        gable_wall = paint(fronts[cmat][0]["wall"]) if custom == "surveyed" else soup(blank)
        rise = 0.0
        if not pitched:
            flat_roof(soup("roof_photo"), poly, eave, photo_uv)
        else:
            box = poly.minimum_rotated_rectangle
            if box.geom_type == "Polygon" and poly.area / box.area > 0.9:
                rise = ridge_roof(real_roof, gable_wall, box, eave, hipped=hip, scale=2 * (s["hs"] or 3.0), bay=s["bay"], chimneys=stacks)
            else:
                rise = hip_field_roof(real_roof, poly, eave)
        solids.append(solid(poly, z_base, eave + (0.45 if not pitched else rise * 0.5)))
        if tags.get("name") == "Beach Ballroom":                     # its eight-sided terracotta roof with the white lantern on top
            cx, cy = poly.centroid.x, poly.centroid.y
            z0, z1, R = eave + 0.45, eave + 6.5, 15.0
            ring8 = [(cx + R * np.cos(np.pi / 8 + k * np.pi / 4), cy + R * np.sin(np.pi / 8 + k * np.pi / 4)) for k in range(8)]
            for k in range(8):
                p0, p1 = ring8[k], ring8[(k + 1) % 8]
                real_roof.tri((*p0, z0), (*p1, z0), (cx, cy, z1))
            lantern = [(cx + 1.6 * np.cos(np.pi / 4 + k * np.pi / 2), cy + 1.6 * np.sin(np.pi / 4 + k * np.pi / 2)) for k in range(4)]
            for k in range(4):
                p0, p1 = lantern[k], lantern[(k + 1) % 4]
                soup("render_blank").quad((*p0, z1 - 1.2), (*p1, z1 - 1.2), (*p1, z1 + 2.4), (*p0, z1 + 2.4), (0, 0), (0.1, 0), (0.1, 0.3), (0, 0.3))
                soup("roof_terracotta").tri((*p0, z1 + 2.4), (*p1, z1 + 2.4), (cx, cy, z1 + 3.6), (0, 0), (0.5, 0), (0.25, 0.4))
    pictures = {"roof_slate": roofing((74, 80, 92)), "roof_tile": roofing((98, 84, 74)), "roof_terracotta": roofing((178, 88, 54))}
    pictures.update({k: v[0] for k, v in signs.items()})
    extras(survey or {}, soup, paint, placed, ground, zero, photo_uv, solids, counts)
    for cmat, (spec, Ht) in fronts.items():
        seed = zlib.crc32(cmat.encode())
        pictures[cmat + "_front"], pictures[cmat + "_side"] = front_picture(spec, Ht, True, seed), front_picture(spec, Ht, False, seed)
    for mat, rgb in plains.items():
        pictures[mat] = Tex(4.0, 4.0, 64, 64, rgb, zlib.crc32(mat.encode()), 5, 3).im
    if "leaf" in soups:
        pictures["leaf"] = Tex(4.0, 4.0, 256, 256, (52, 78, 42), 7, 24, 16).im
    for style in STYLES:
        for part, im in facade_set(style, zlib.crc32(style.encode())).items():
            pictures[f"{style}_{part}"] = im
    return {k: v for k, v in soups.items() if v.p}, pictures, solids, counts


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
