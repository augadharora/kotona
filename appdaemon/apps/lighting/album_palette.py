"""
album_palette.py - album cover -> one colour per lamp, for Kotona's Music mode.

Pure Python + Pillow. No compiled packages, so it installs anywhere AppDaemon
runs (the Home Assistant VM is ARM, where the Material Color Utilities build
isn't available). The two pieces borrowed from Google's Material Color
Utilities are reimplemented here:
  * CAM16 hue/chroma (the "H" and "C" of HCT; tone is CIE L*)
  * Clustering: median cut seed + weighted k-means in Oklab, run on the
    colourful pixels only, so small accents (red hearts on black) survive.

THE ROOM RULES (agreed Dec 2026, from corrections on 13 real covers)
  govee    = the BACKGROUND: what fills the cover's outer edge, including
             tinted darks and pastels (a dark teal sky, a dusty pink wall).
             A plain black background puts the Govee near off.
  globe    = the colour that stands out most against the Govee (hue and
             strength), even if it is small (teal on a red painting).
  mushroom = the strongest remaining thing, colour or white.
  ricepaper= fill role, off until the wall dimmer is replaced.
  * Skin tones only take a lamp if they cover 10%+ of the cover.
  * Small, muddy colours become a white of matching warmth.
  * The room's brightness follows the cover's average lightness.

USAGE
    plan = album_palette.plan(PIL_image)
    plan["lamps"]["govee"] -> {"kind": "colour", "rgb": (r,g,b), "hs": (h,s),
                               "level": 0.73, "why": "background"}
                            | {"kind": "white", "kelvin": 4000, "level": ...}
                            | {"kind": "off"}
    "level" is a fraction of the app's brightness target (sun curve), and may
    be replaced by "abs" (an absolute brightness_pct, used for black covers).
Run as a script for a quick report:  python3 album_palette.py cover1.jpg ...
"""

import math

from PIL import Image

# --------------------------------------------------------------------------
# Tunables (kept here so the rules and their numbers live together)
# --------------------------------------------------------------------------
SIZE, RING = 160, 16           # analysis size; outer-edge band width in px
CLUSTERS = 24
BLACK_BG_ABS = 2               # Govee brightness_pct when the background is black
GOVEE_BOOST = 1.4              # a colour background on the Govee, relative to target
GLOBE_LEVEL = 0.7
MUSHROOM_LEVEL = 0.5


# --------------------------------------------------------------------------
# Colour maths
# --------------------------------------------------------------------------
def _lin(c):
    c /= 255.0
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _enc(c):
    c = max(0.0, min(1.0, c))
    return int(round(255 * (12.92 * c if c <= 0.0031308 else 1.055 * c ** (1 / 2.4) - 0.055)))


def oklab(rgb):
    r, g, b = (_lin(v) for v in rgb)
    l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b) ** (1 / 3)
    m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b) ** (1 / 3)
    s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b) ** (1 / 3)
    return (0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
            1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
            0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s)


def oklab_to_linear(L, a, b):
    l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3
    m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3
    s = (L - 0.0894841775 * a - 1.2914855480 * b) ** 3
    return (4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
            -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
            -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s)


def oklab_to_rgb(L, a, b):
    return tuple(_enc(c) for c in oklab_to_linear(L, a, b))


# CAM16 under Material's default viewing conditions (D65, L* 50 background,
# adapting luminance 200/pi * Y(L*50)/100, average surround).
def _vc():
    wx, wy, wz = 95.047, 100.0, 108.883
    adapt = 200.0 / math.pi * (((50 + 16) / 116) ** 3 * 100) / 100.0
    f, c, nc = 1.0, 0.69, 1.0
    rW = wx * 0.401288 + wy * 0.650173 + wz * -0.051461
    gW = wx * -0.250268 + wy * 1.204414 + wz * 0.045854
    bW = wx * -0.002079 + wy * 0.048952 + wz * 0.953127
    d = max(0.0, min(1.0, f * (1 - (1 / 3.6) * math.exp((-adapt - 42) / 92))))
    rgbD = [d * 100 / w + 1 - d for w in (rW, gW, bW)]
    k = 1 / (5 * adapt + 1)
    k4 = k ** 4
    fl = k4 * adapt + 0.1 * (1 - k4) ** 2 * (5 * adapt) ** (1 / 3)
    n = (((50 + 16) / 116) ** 3 * 100) / wy
    z = 1.48 + math.sqrt(n)
    nbb = 0.725 / n ** 0.2
    rgbAF = [(fl * rgbD[i] * w / 100) ** 0.42 for i, w in enumerate((rW, gW, bW))]
    rgbA = [400 * x / (x + 27.13) for x in rgbAF]
    aw = (2 * rgbA[0] + rgbA[1] + 0.05 * rgbA[2]) * nbb
    return dict(rgbD=rgbD, fl=fl, n=n, z=z, nbb=nbb, aw=aw, c=c, nc=nc)


_V = _vc()


def hct(rgb):
    """(hue 0-360, chroma, tone 0-100) - Material's HCT colour space."""
    r, g, b = (_lin(v) * 100 for v in rgb)
    x = 0.41233895 * r + 0.35762064 * g + 0.18051042 * b
    y = 0.2126 * r + 0.7152 * g + 0.0722 * b
    zz = 0.01932141 * r + 0.11916382 * g + 0.95034478 * b
    V = _V
    rC = 0.401288 * x + 0.650173 * y - 0.051461 * zz
    gC = -0.250268 * x + 1.204414 * y + 0.045854 * zz
    bC = -0.002079 * x + 0.048952 * y + 0.953127 * zz
    out = []
    for i, cC in enumerate((rC, gC, bC)):
        dC = V["rgbD"][i] * cC
        af = (V["fl"] * abs(dC) / 100) ** 0.42
        out.append(math.copysign(1, dC) * 400 * af / (af + 27.13))
    rA, gA, bA = out
    a = (11 * rA - 12 * gA + bA) / 11
    bb = (rA + gA - 2 * bA) / 9
    u = (20 * rA + 20 * gA + 21 * bA) / 20
    p2 = (40 * rA + 20 * gA + bA) / 20
    hue = math.degrees(math.atan2(bb, a)) % 360
    J = 100 * max(0.0, p2 * V["nbb"] / V["aw"]) ** (V["c"] * V["z"])
    hp = hue + 360 if hue < 20.14 else hue
    e = 0.25 * (math.cos(math.radians(hp) + 2) + 3.8)
    p1 = 50000 / 13 * e * V["nc"] * V["nbb"]
    t = p1 * math.hypot(a, bb) / (u + 0.305)
    alpha = t ** 0.9 * (1.64 - 0.29 ** V["n"]) ** 0.73
    chroma = alpha * math.sqrt(J / 100)
    yy = y / 100
    tone = 116 * (yy ** (1 / 3) if yy > 216 / 24389 else (24389 / 27 * yy + 16) / 116) - 16
    return hue, chroma, tone


def hdiff(a, b):
    d = abs(a - b) % 360
    return min(d, 360 - d)


# --------------------------------------------------------------------------
# Clustering: median cut seed, weighted k-means in Oklab
# --------------------------------------------------------------------------
def _cluster(pixels, k):
    if not pixels:
        return []
    strip = Image.new("RGB", (len(pixels), 1))
    strip.putdata(pixels)
    pal_img = strip.quantize(colors=k, method=Image.Quantize.MEDIANCUT)
    pal = pal_img.getpalette()[:3 * k]
    seeds = [oklab(tuple(pal[i:i + 3])) for i in range(0, len(pal), 3)]
    # unique colours (5 bits per channel) with counts
    counts = {}
    for p in pixels:
        key = (p[0] >> 3, p[1] >> 3, p[2] >> 3)
        counts[key] = counts.get(key, 0) + 1
    pts = [(oklab(((r << 3) + 4, (g << 3) + 4, (b << 3) + 4)), n) for (r, g, b), n in counts.items()]
    cents = seeds[:len(set(seeds))] or [pts[0][0]]
    cents = list(dict.fromkeys(cents))
    assign = None
    for _ in range(8):
        sums = [[0.0, 0.0, 0.0, 0] for _ in cents]
        new_assign = []
        for lab, n in pts:
            j = min(range(len(cents)), key=lambda i: (lab[0] - cents[i][0]) ** 2
                    + (lab[1] - cents[i][1]) ** 2 + (lab[2] - cents[i][2]) ** 2)
            new_assign.append(j)
            s = sums[j]
            s[0] += lab[0] * n; s[1] += lab[1] * n; s[2] += lab[2] * n; s[3] += n
        if new_assign == assign:
            break
        assign = new_assign
        cents = [(s[0] / s[3], s[1] / s[3], s[2] / s[3]) if s[3] else c for s, c in zip(sums, cents)]
    sizes = [0] * len(cents)
    for (lab, n), j in zip(pts, assign):
        sizes[j] += n
    return [(oklab_to_rgb(*c), sizes[j]) for j, c in enumerate(cents) if sizes[j]]


# --------------------------------------------------------------------------
# Analysis
# --------------------------------------------------------------------------
def _is_colour(lab):
    return math.hypot(lab[1], lab[2]) >= 0.025 and lab[0] >= 0.12


def _neutral(L):
    return "white" if L >= 0.6 else "black" if L < 0.3 else "grey"


def _family_colour(lab_sum, n):
    rgb = oklab_to_rgb(*(v / n for v in lab_sum))
    h, c, t = hct(rgb)
    return {"h": h, "c": c, "t": t, "rgb": rgb}


def analyse(image):
    im = image.convert("RGB").resize((SIZE, SIZE))
    px = list(im.get_flattened_data()) if hasattr(im, "get_flattened_data") else list(im.getdata())
    n = len(px)
    labs = [oklab(p) for p in px]
    mean_L = sum(l[0] for l in labs) / n
    edge = [i for i in range(n) if (i % SIZE) < RING or (i % SIZE) >= SIZE - RING
            or (i // SIZE) < RING or (i // SIZE) >= SIZE - RING]

    neu = {"white": 0.0, "grey": 0.0, "black": 0.0}
    colourful = []
    for i in range(n):
        if _is_colour(labs[i]):
            colourful.append(px[i])
        else:
            neu[_neutral(labs[i][0])] += 1 / n

    # Group shades of one hue into a family; the most vivid member represents it.
    fams = []
    clusters = sorted(((hct(rgb), rgb, cnt) for rgb, cnt in _cluster(colourful, CLUSTERS)),
                      key=lambda x: -x[0][1])
    for (h, c, t), rgb, cnt in clusters:
        p = cnt / n
        if c < 6:
            neu[_neutral(t / 100)] += p
            continue
        for f in fams:
            if hdiff(f["h"], h) < 15:
                f["p"] += p
                f["tw"] += t * p
                break
        else:
            fams.append({"h": h, "c": c, "p": p, "tw": t * p, "rgb": rgb})
    for f in fams:
        f["t"] = f["tw"] / f["p"]
        excited = sum(o["p"] for o in fams if hdiff(o["h"], f["h"]) <= 15)
        f["score"] = 70 * excited + (f["c"] - 48) * (0.1 if f["c"] < 48 else 0.3)
    fams = [f for f in fams if f["p"] >= 0.01 or (f["p"] >= 0.001 and f["c"] >= 40)]

    # What fills the outer edge.
    edge_share = {"white": 0.0, "grey": 0.0, "black": 0.0}
    for f in fams:
        f["edge"], f["esum"] = 0.0, [0.0, 0.0, 0.0]
    nsum = {k: [0.0, 0.0, 0.0, 0] for k in edge_share}
    for i in edge[::2]:
        if _is_colour(labs[i]) and fams:
            hue = hct(px[i])[0]
            f = min(fams, key=lambda f: hdiff(f["h"], hue))
            if hdiff(f["h"], hue) <= 30:
                f["edge"] += 1
                for k in range(3):
                    f["esum"][k] += labs[i][k]
                continue
        cls = _neutral(labs[i][0])
        edge_share[cls] += 1
        if not _is_colour(labs[i]):
            s = nsum[cls]
            s[0] += labs[i][0]; s[1] += labs[i][1]; s[2] += labs[i][2]; s[3] += 1
    total = sum(edge_share.values()) + sum(f["edge"] for f in fams)

    # A neutral edge with a consistent tint (noise cancels out, a tint doesn't).
    dom = max(edge_share, key=edge_share.get)
    tint = None
    s = nsum[dom]
    if s[3]:
        mL, ma, mb = s[0] / s[3], s[1] / s[3], s[2] / s[3]
        if math.hypot(ma, mb) >= 0.012 and mL >= 0.08:
            col = _family_colour((mL, ma * 3, mb * 3), 1)
            tint = dict(col, c=max(col["c"], 20), t=mL * 100, p=edge_share[dom] / total,
                        of=dom, score=0, edge=edge_share[dom] / total)
    for k in edge_share:
        edge_share[k] /= total
    for f in fams:
        if f["edge"]:
            f["edge_col"] = _family_colour(f["esum"], f["edge"])
        f["edge"] /= total
    return fams, neu, edge_share, mean_L, tint


# --------------------------------------------------------------------------
# Lamp colour: same hue, pushed more vivid (a pale light reads as white)
# --------------------------------------------------------------------------
def _max_chroma(L, hue):
    lo, hi = 0.0, 0.4
    for _ in range(18):
        mid = (lo + hi) / 2
        lin = oklab_to_linear(L, mid * math.cos(hue), mid * math.sin(hue))
        lo, hi = (mid, hi) if all(-1e-4 <= v <= 1 + 1e-4 for v in lin) else (lo, mid)
    return lo


def lamp_colour(rgb, strength=1.7):
    """Same hue, pushed more vivid; rendered at the lightness where this hue
    can be most vivid, then scaled to full intensity (brightness is separate)."""
    import colorsys
    L, a, b = oklab(rgb)
    hue = math.atan2(b, a)
    target = max(0.13, math.hypot(a, b) * strength)
    Lc = max((x / 100 for x in range(40, 96, 2)), key=lambda x: _max_chroma(x, hue))
    C = min(target, _max_chroma(Lc, hue))
    out = oklab_to_rgb(Lc, C * math.cos(hue), C * math.sin(hue))
    m = max(out) or 1
    full = tuple(int(round(v * 255 / m)) for v in out)
    h, s_, _ = colorsys.rgb_to_hsv(*(v / 255 for v in full))
    return full, (round(h * 360, 1), round(s_ * 100, 1))


def _chroma_dist(f, g):
    if not f:
        return g["c"]
    ca, cb = f["c"], g["c"]
    return math.sqrt(ca * ca + cb * cb - 2 * ca * cb * math.cos(math.radians(hdiff(f["h"], g["h"]))))


# --------------------------------------------------------------------------
# The plan
# --------------------------------------------------------------------------
def plan(image):
    fams, neu, edge, mean_L, tint = analyse(image)
    room = max(0.02, min(1.0, (mean_L / 0.55) ** 1.7))
    keep_lit = 0.4 + 0.6 * room

    def tone_f(t):
        return 0.45 + 0.55 * t / 100

    def colour(f, level, why, abs_pct=None, hue_shift=0):
        if f.get("p", 1) < 0.05 and f["c"] < 18 and not f.get("edge", 0) >= 0.1:
            k = 2700 if 15 <= f["h"] <= 110 else 5000 if 170 <= f["h"] <= 290 else 3500
            out = {"kind": "white", "kelvin": k, "why": why + ", muted so white"}
        else:
            rgb, hs = lamp_colour(f["rgb"])
            if hue_shift:
                import colorsys
                hs = ((hs[0] + hue_shift) % 360, hs[1])
                rgb = tuple(int(round(v * 255)) for v in colorsys.hsv_to_rgb(hs[0] / 360, hs[1] / 100, 1))
            out = {"kind": "colour", "rgb": rgb, "hs": hs, "why": why}
        out.update({"abs": abs_pct} if abs_pct is not None else {"level": round(level, 3)})
        return out

    def white(level, why, k=4000, abs_pct=None):
        out = {"kind": "white", "kelvin": k, "why": why}
        out.update({"abs": abs_pct} if abs_pct is not None else {"level": round(level, 3)})
        return out

    lamps = {}

    # GOVEE = background
    edge_fam = max(fams, key=lambda f: sum(g["edge"] for g in fams if hdiff(g["h"], f["h"]) <= 35),
                   default=None)
    edge_group = sum(g["edge"] for g in fams if edge_fam and hdiff(g["h"], edge_fam["h"]) <= 35)
    edge_neutral = max(edge, key=edge.get)
    bg, bg_kind = None, None
    if edge_fam and edge_group >= 0.15 and edge_group >= 0.5 * edge[edge_neutral]:
        top = max(fams, key=lambda f: f["edge"])
        bg = dict(top, **top.get("edge_col", {}))
        bg["src"], bg_kind = top, "colour"
        lamps["govee"] = colour(bg, room * tone_f(bg["t"]) * GOVEE_BOOST, "background")
    elif tint:
        near = [f for f in fams if f["edge"] >= 0.1 and hdiff(f["h"], tint["h"]) <= 40]
        if near:
            top = max(near, key=lambda f: f["edge"])
            tint = dict(top, **top.get("edge_col", {}), of=tint["of"])
            tint["src"] = top
        bg, bg_kind = tint, "colour"
        lamps["govee"] = colour(bg, room * tone_f(bg["t"]) * GOVEE_BOOST,
                                f"tinted {tint['of']} background")
    elif edge_neutral == "black":
        bg_kind = "black"
        big = max(fams, key=lambda f: f["p"], default=None)
        if big and big["p"] > neu["white"]:
            lamps["govee"] = colour(big, 0, "black background", abs_pct=BLACK_BG_ABS)
        else:
            lamps["govee"] = white(0, "black background", abs_pct=BLACK_BG_ABS)
    else:
        bg_kind = "white"
        lamps["govee"] = white(room, "white background")

    def skinlike(f):
        return 15 <= f["h"] <= 75 and f["c"] < 40          # faces, skin, browns

    src = bg.get("src") if bg else None

    def is_bg(f):
        return f is src or (bg is not None and hdiff(f["h"], bg["h"]) < 25
                            and (f["edge"] >= 0.08 or abs(f["t"] - bg["t"]) < 15))

    # GLOBE = stands out most against the Govee
    rest = [f for f in fams if not is_bg(f)]
    globe = max(rest, key=lambda f: _chroma_dist(bg, f), default=None)
    if globe and skinlike(globe) and neu["white"] >= max(0.03, globe["p"]) and bg_kind != "white":
        globe = None
    if globe:
        lamps["globe"] = colour(globe, GLOBE_LEVEL * keep_lit * tone_f(globe["t"]), "stands out")
    elif neu["white"] >= 0.03 and bg_kind != "white":
        lamps["globe"] = white(0.5 * keep_lit, "white, no other colour")
    else:
        lamps["globe"] = white(0.4 * room, "black and white only")

    # MUSHROOM = strongest remaining thing (colour or white)
    pool = [f for f in fams if not is_bg(f) and f is not globe
            and not (globe and hdiff(f["h"], globe["h"]) < 15)
            and not (skinlike(f) and f["p"] < 0.10)]
    cands = [(f["score"], f) for f in pool]
    globe_is_white = lamps["globe"]["kind"] == "white"
    if bg_kind != "white" and neu["white"] >= 0.03 and not globe_is_white:
        cands.append((70 * neu["white"], "white"))
    if cands:
        _, pick = max(cands, key=lambda sf: sf[0])
        if pick == "white":
            lamps["mushroom"] = white(MUSHROOM_LEVEL * keep_lit * min(1, 0.4 + 3 * neu["white"]),
                                      "white", 3500)
        else:
            lamps["mushroom"] = colour(pick, MUSHROOM_LEVEL * keep_lit * tone_f(pick["t"]),
                                       "next strongest")
    elif globe:
        lamps["mushroom"] = colour(globe, 0.25 * keep_lit, "shade of globe", hue_shift=-8)
    elif globe_is_white and neu["white"] >= 0.03:
        lamps["mushroom"] = white(0.3 * keep_lit, "white", 3500)
    else:
        lamps["mushroom"] = {"kind": "off", "why": "nothing left"}

    lamps["ricepaper"] = {"kind": "off", "why": "wall dimmer"}
    return {"lamps": lamps, "neutrals": neu, "edge": edge, "mean_L": round(mean_L, 3),
            "background": bg_kind}


def hs_to_xy(hue, sat):
    """[hue 0-360, sat 0-100] -> CIE xy using Home Assistant's wide-gamut
    matrix, exactly as hearth.py does. The IKEA bulbs fade smoothly in xy and
    flicker at the start of big hs fades; HA's matrix (not plain sRGB) keeps
    the colour matching what the HA colour wheel shows for the same hs."""
    import colorsys
    r, g, b = colorsys.hsv_to_rgb(hue / 360.0, sat / 100.0, 1.0)

    def lin(c):
        return ((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92

    r, g, b = lin(r), lin(g), lin(b)
    X = r * 0.664511 + g * 0.154324 + b * 0.162028
    Y = r * 0.283881 + g * 0.668433 + b * 0.047685
    Z = r * 0.000088 + g * 0.072310 + b * 0.986039
    t = X + Y + Z
    return (0.3127, 0.3290) if t <= 0 else (round(X / t, 4), round(Y / t, 4))


def brightness(lamp, target):
    """brightness_pct for a lamp entry, given the app's current target."""
    if lamp["kind"] == "off":
        return 0
    if "abs" in lamp:
        return max(1, int(lamp["abs"]))
    return max(1, min(100, int(round(target * lamp["level"]))))


def describe(lamp, target=45):
    if lamp["kind"] == "off":
        return "off"
    bri = brightness(lamp, target)
    if lamp["kind"] == "white":
        return f"white {lamp['kelvin']}K {bri}%"
    return "#%02x%02x%02x %d%%" % (*lamp["rgb"], bri)


if __name__ == "__main__":
    import sys
    for path in sys.argv[1:]:
        p = plan(Image.open(path))
        print(path.split("/")[-1], f"(background: {p['background']})")
        for name in ("govee", "mushroom", "globe"):
            print(f"  {name:9} {describe(p['lamps'][name]):24} {p['lamps'][name]['why']}")
