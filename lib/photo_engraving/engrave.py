"""Turn a photograph into evenly spaced strokes that follow its forms.

Tone is carried by spacing: a pen of width ``w`` in lines ``s`` apart covers ``w / s`` of
the paper, so each part of the picture gets the spacing its darkness needs. Light areas
use one set of lines, darker ones add a second and third set crossing the first. Strokes
run along the picture's own edges and grain (the smoothed structure tensor), and settle to
one chosen angle where the picture has no direction of its own.

Lines are placed after Jobard and Lefer, "Creating Evenly-Spaced Streamlines of Arbitrary
Density" (1997), with the separation read from the tone at each point.
"""
from collections import deque
from dataclasses import dataclass, field
from html import escape
import math

import contourpy
import numpy as np
from PIL import Image, ImageDraw, ImageOps
from scipy import ndimage
from scipy.spatial import cKDTree

INK = "#161918"
PAPER = "#f4f0e6"
PAGES = {"a3": (297, 420), "a4": (210, 297), "a5": (148, 210), "codex": (177.8, 254)}


@dataclass
class Settings:
    page: tuple = PAGES["a4"]
    margin: float = 15
    pen: float = .3
    angle: float = 35      # hatching direction where the picture suggests none
    follow: float = .8     # 0 straight hatching at `angle`, 1 strokes follow the forms fully
    grain: float = 2.0     # size in mm of the forms the strokes follow
    layers: int = 3        # 1 to 3 crossing sets
    darkness: float = 1.0  # above 1 a heavier drawing, below 1 a lighter one
    contrast: float = .5   # local contrast: 0 leaves the photograph's own tones
    outline: float = .5    # 0 no outlines, 1 many
    seed: int = 1
    inks: tuple = (INK,)   # one ink, or one per set of lines; outlines use the first

    @property
    def cell(self):
        """Working resolution in mm: about half the pen, so spacing stays accurate."""
        return min(.16, .55 * self.pen)


@dataclass
class Engraving:
    settings: Settings
    box: tuple             # x, y, width, height of the picture on the page, mm
    tone: np.ndarray       # reflectance aimed for, 0 black to 1 paper
    layers: list = field(default_factory=list)  # (name, ink, [Nx2 mm arrays])

    def lengths(self):
        """Metres drawn, and metres travelled with the pen up, in the order written."""
        down = up = 0.0
        for _, _, strokes in self.layers:
            at = None
            for s in strokes:
                down += float(np.hypot(*np.diff(s, axis=0).T).sum())
                if at is not None:
                    up += math.dist(at, s[0])
                at = s[-1]
        return down / 1000, up / 1000

    def svg(self, title="Photograph engraving"):
        w, h = self.settings.page
        out = ['<svg xmlns="http://www.w3.org/2000/svg" '
               'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" '
               f'width="{w:g}mm" height="{h:g}mm" viewBox="0 0 {w:g} {h:g}">',
               f"<title>{escape(title)}</title>"]
        for number, (name, ink, strokes) in enumerate(self.layers, 1):
            label = f"{number} {name}"
            out.append(f'<g id="{name}" inkscape:groupmode="layer" inkscape:label="{label}" '
                       f'fill="none" stroke="{escape(ink)}" stroke-width="{self.settings.pen:g}" '
                       'stroke-linecap="round" stroke-linejoin="round">')
            for s in strokes:
                points = " ".join(f"{x:.2f},{y:.2f}" for x, y in s)
                out.append(f'<polyline points="{points}"/>')
            out.append("</g>")
        return "\n".join(out + ["</svg>", ""])

    def proof(self, pixels=1800):
        """The page drawn at pen width, as an RGB image."""
        w, h = self.settings.page
        scale = 3 * pixels / w
        image = Image.new("RGB", (3 * pixels, round(h * scale)), PAPER)
        pen = ImageDraw.Draw(image)
        for _, ink, strokes in self.layers:
            for s in strokes:
                pen.line([(x * scale, y * scale) for x, y in s], fill=ink,
                         width=max(1, round(self.settings.pen * scale)), joint="curve")
        return image.resize((pixels, round(h * pixels / w)), Image.Resampling.LANCZOS)


def page_size(text):
    """``a4``, ``a4-landscape`` or ``WIDTHxHEIGHT`` in millimetres."""
    name, _, turn = text.lower().partition("-")
    if name in PAGES and turn in ("", "portrait", "landscape"):
        w, h = PAGES[name]
        return (h, w) if turn == "landscape" else (w, h)
    try:
        w, h = (float(v) for v in text.lower().split("x"))
    except ValueError:
        w = h = math.nan
    if not (20 <= w <= 900 and 20 <= h <= 900):
        raise ValueError(f"page must be {', '.join(PAGES)} (optionally -landscape) "
                         f"or WIDTHxHEIGHT in mm from 20 to 900: {text!r}")
    return w, h


def read_tone(photo):
    """Linear reflectance, 0 to 1, from a path or a PIL image. Transparency reads as paper."""
    image = photo if isinstance(photo, Image.Image) else Image.open(photo)
    image = ImageOps.exif_transpose(image).convert("RGBA")
    a = np.asarray(image, dtype=np.float32) / 255
    rgb = np.where(a[..., :3] <= .04045, a[..., :3] / 12.92, ((a[..., :3] + .055) / 1.055) ** 2.4)
    y = rgb @ np.array([.2126, .7152, .0722], np.float32)
    return y * a[..., 3] + 1 - a[..., 3]


def _blur(values, size):
    """Gaussian blur; a wide one runs on a reduced copy, which looks the same and is quick."""
    values = values.astype(np.float32)
    shrink = min(int(size / 4), min(values.shape) // 8)
    if shrink < 2:
        return ndimage.gaussian_filter(values, size)
    rows, cols = values.shape
    small = Image.fromarray(values).resize((round(cols / shrink), round(rows / shrink)),
                                           Image.Resampling.BOX)
    small = ndimage.gaussian_filter(np.asarray(small), size / shrink)
    return np.asarray(Image.fromarray(small).resize((cols, rows), Image.Resampling.BICUBIC))


def _fit(tone, s):
    """Place the picture on the page and resample it to the working cells."""
    w, h = s.page
    room = (w - 2 * s.margin, h - 2 * s.margin)
    if min(room) < 10:
        raise ValueError("the margin leaves no room for the picture")
    k = min(room[0] / tone.shape[1], room[1] / tone.shape[0])
    bw, bh = tone.shape[1] * k, tone.shape[0] * k
    size = (max(8, round(bw / s.cell)), max(8, round(bh / s.cell)))
    image = Image.fromarray(tone.astype(np.float32))
    grid = np.asarray(image.resize(size, Image.Resampling.LANCZOS))
    return np.clip(grid, 0, 1), ((w - bw) / 2, (h - bh) / 2, bw, bh)


def _expose(y, s):
    """Lightness 0 to 1 with the range stretched and local contrast raised."""
    light = np.where(y > .008856, 1.16 * np.cbrt(y) - .16, 9.033 * y).astype(np.float32)
    if s.contrast > 0:
        reach = min(y.shape) / 9
        around = _blur(light, reach)
        spread = np.sqrt(np.maximum(_blur((light - around) ** 2, reach), 0))
        local = .5 + (light - around) * .22 / (spread + .05)
        # Even areas, such as open sky, have nothing to bring out and keep their own tone.
        light = light + .8 * s.contrast * spread / (spread + .04) * (local - light)
    lo, hi = np.percentile(light, (1, 98))
    # A nearly flat picture stays flat instead of having its noise stretched to black.
    if hi - lo < .08:
        return np.clip(light, 0, 1)
    return np.clip((light - lo) / (hi - lo), 0, 1)


def _directions(light, pixel, s):
    """Stroke angle per cell, along edges, relaxed toward the chosen hatching angle."""
    fine = _blur(light, max(.35, .6 * pixel) / s.cell)
    gy, gx = np.gradient(fine)
    # Doubled angles average correctly: a line and its reverse are the same direction.
    c, d = gy * gy - gx * gx, -2 * gx * gy
    near, wide = s.grain / s.cell / 2, 2.5 * s.grain / s.cell
    c, d = (_blur(v, near) + .15 * _blur(v, wide)
            for v in (c, d))
    strength = np.hypot(c, d)
    typical = np.percentile(strength, 60) + 1e-12
    a = math.radians(2 * s.angle)
    follow = min(max(s.follow, 0), 1)
    pull = typical * (1 - follow) / max(follow, 1e-6) + 1e-3 * typical
    if follow == 0:
        c, d, pull = 0 * c, 0 * d, 1
    return .5 * np.arctan2(d + pull * math.sin(a), c + pull * math.cos(a))


def _coverages(tone, s):
    """Ink each set of lines should lay down, so together they reach the tone."""
    ink = np.clip(1 - tone, 0, .97)
    # Light tones belong to the first set alone; each further set starts where it is needed.
    starts, out = (0, .38, .62), []
    left = 1 - ink
    for k in range(s.layers):
        most = .62 if k == s.layers - 1 else .46
        c = np.where(ink > starts[k], np.minimum(1 - left, most), 0)
        out.append(c)
        left = np.minimum(1, left / (1 - c))
    return out


def _place(coverage, theta, s, rng):
    """Evenly spaced strokes along ``theta`` whose separation gives ``coverage``."""
    rows, cols = coverage.shape
    widest = 7 * s.pen
    # Lines end where they would crowd, so they settle a little closer than their target.
    spacing = np.clip(s.pen * 1.06 / np.maximum(coverage, 1e-3), 1.25 * s.pen, 1e3)
    drawn = spacing <= widest
    gap = (np.where(drawn, spacing, widest) / s.cell).astype(np.float32)
    cos, sin = np.cos(theta).astype(np.float32), np.sin(theta).astype(np.float32)
    # `near` keeps new strokes a full gap from old ones; `hit` stops a stroke that converges.
    near, hit = np.zeros((rows, cols), bool), np.zeros((rows, cols), bool)
    top = int(widest / s.cell) + 1
    yy, xx = np.mgrid[-top:top + 1, -top:top + 1]
    order = np.argsort((xx ** 2 + yy ** 2).ravel(), kind="stable")
    dx, dy = xx.ravel()[order], yy.ravel()[order]
    reach = np.sqrt(dx ** 2 + dy ** 2)
    step = 2.0  # cells between points along a stroke
    shortest = max(1.2, 3 * s.pen) / (2 * s.cell)
    longest = 90 / (2 * s.cell)
    own = 1.0 / (2 * s.cell)  # points of its own tail a stroke may be close to

    def stamp(mask, points, scale):
        ix, iy = points[:, 0].astype(int), points[:, 1].astype(int)
        radius = gap[iy, ix] * scale
        for size in np.unique(np.ceil(radius)):
            chosen = np.ceil(radius) == size
            n = np.searchsorted(reach, size - .5, side="right")
            px = (ix[chosen, None] + dx[:n]).ravel()
            py = (iy[chosen, None] + dy[:n]).ravel()
            ok = (px >= 0) & (px < cols) & (py >= 0) & (py < rows)
            mask[py[ok], px[ok]] = True

    def half(x, y, sign, trail):
        ux, uy = sign * cos[int(y), int(x)], sign * sin[int(y), int(x)]
        points = []
        while len(points) < longest:
            mx, my = x + .5 * step * ux, y + .5 * step * uy
            if not (0 <= mx < cols and 0 <= my < rows):
                break
            vx, vy = float(cos[int(my), int(mx)]), float(sin[int(my), int(mx)])
            dot = vx * ux + vy * uy
            if dot < 0:
                vx, vy, dot = -vx, -vy, -dot
            if dot < .8:  # a kink in the direction field: end the stroke cleanly
                break
            x, y, ux, uy = x + step * vx, y + step * vy, vx, vy
            if not (0 <= x < cols and 0 <= y < rows):
                break
            ix, iy = int(x), int(y)
            if hit[iy, ix] or not drawn[iy, ix]:
                break
            # Spirals run into their own earlier turns.
            cell = (int(x / 3), int(y / 3))
            seen = trail.get(cell)
            here = sign * len(points)
            if seen is not None and abs(here - seen) > own * 2:
                break
            if seen is None:
                trail[cell] = here
            points.append((x, y))
        return points

    strokes = []
    seeds = deque()
    ys, xs = np.nonzero(drawn[2:-2:5, 2:-2:5])
    fresh = np.column_stack([xs, ys]) * 5.0 + 2
    fresh += rng.uniform(0, 1, fresh.shape)
    rng.shuffle(fresh)
    fresh = iter(fresh.tolist())
    while True:
        if seeds:
            x, y = seeds.popleft()
        else:
            following = next(fresh, None)
            if following is None:
                break
            x, y = following
        if not (0 <= x < cols and 0 <= y < rows):
            continue
        ix, iy = int(x), int(y)
        if near[iy, ix] or not drawn[iy, ix]:
            continue
        trail = {}
        back = half(x, y, -1, trail)
        points = np.array(back[::-1] + [(x, y)] + half(x, y, 1, trail))
        if len(points) < shortest:
            near[iy, ix] = True
            continue
        strokes.append(points)
        stamp(near, points, .93)
        stamp(hit, points, .55)
        ix, iy = points[:, 0].astype(int), points[:, 1].astype(int)
        g = gap[iy, ix]
        side = np.column_stack([-sin[iy, ix] * g, cos[iy, ix] * g])
        pick = slice(None, None, 4)
        for sign in (1, -1):
            seeds.extend((points + sign * side)[pick].tolist())
    return strokes


def _outlines(light, pixel, s):
    """Edges as smooth lines: where a band-passed picture crosses zero steeply."""
    if s.outline <= 0:
        return []
    # Never finer than the photograph's own pixels, whose corners would show as wobble.
    size = max(.45, .8 * pixel) / s.cell
    fine = _blur(light, size)
    band = fine - _blur(light, 1.6 * size)
    gy, gx = np.gradient(fine)
    steep = np.hypot(gx, gy)
    keep = np.percentile(steep, 99.2 - 13 * min(s.outline, 1))
    keep = max(keep, .004)
    lines = []
    for line in contourpy.contour_generator(z=band, name="serial").lines(0.0):
        at = steep[np.rint(line[:, 1]).astype(int), np.rint(line[:, 0]).astype(int)]
        strong = ndimage.binary_closing(np.pad(at > keep, 6, mode="edge"), iterations=3)[6:-6]
        labels, n = ndimage.label(strong)
        for k in range(1, n + 1):
            run = np.flatnonzero(labels == k)
            # A run counts when part of it is a clear edge and it is long enough to read.
            if at[run].max() > 1.5 * keep and len(run) * s.cell > 3:
                lines.append(line[run[0]:run[-1] + 1])
    return lines


def _simplify(points, tolerance):
    """Douglas-Peucker without recursion."""
    keep = np.zeros(len(points), bool)
    keep[[0, -1]] = True
    stack = [(0, len(points) - 1)]
    while stack:
        a, b = stack.pop()
        if b - a < 2:
            continue
        chord = points[b] - points[a]
        off = points[a + 1:b] - points[a]
        length = math.hypot(*chord)
        d = (np.abs(chord[0] * off[:, 1] - chord[1] * off[:, 0]) / length if length > 1e-9
             else np.hypot(*off.T))
        i = int(d.argmax())
        if d[i] > tolerance:
            keep[a + 1 + i] = True
            stack += [(a, a + 1 + i), (a + 1 + i, b)]
    return points[keep]


def _in_pen_order(strokes):
    """Greedy nearest-end order, reversing strokes, to cut travel with the pen up."""
    if len(strokes) < 3:
        return strokes
    ends = np.array([(s[0], s[-1]) for s in strokes]).reshape(-1, 2)
    waiting = np.ones(len(strokes), bool)
    tree, ids = cKDTree(ends), np.arange(len(ends))
    at, out = np.zeros(2), []
    while len(out) < len(strokes):
        found, k = None, 8
        while found is None:
            if k > len(ids):
                left = np.flatnonzero(np.repeat(waiting, 2))
                found = int(left[np.hypot(*(ends[left] - at).T).argmin()])
                break
            _, near = tree.query(at, k=k)
            found = next((int(ids[i]) for i in np.atleast_1d(near) if waiting[ids[i] // 2]), None)
            k *= 8
        s = strokes[found // 2]
        waiting[found // 2] = False
        out.append(s[::-1] if found % 2 else s)
        at = out[-1][-1]
        if 2 * waiting.sum() < .5 * len(ids) and waiting.any():
            ids = np.flatnonzero(np.repeat(waiting, 2))
            tree = cKDTree(ends[ids])
    return out


def engrave(photo, settings=None):
    """Engrave a path, a PIL image or a 2-D reflectance array (0 black, 1 paper)."""
    s = settings or Settings()
    if not .1 <= s.pen <= 3:
        raise ValueError("pen must be from 0.1 to 3 mm")
    if s.layers not in (1, 2, 3):
        raise ValueError("layers must be 1, 2 or 3")
    if not (s.grain > 0 and s.darkness > 0):
        raise ValueError("grain and darkness must be above 0")
    source = photo if isinstance(photo, np.ndarray) else read_tone(photo)
    y, box = _fit(np.asarray(source, dtype=np.float32), s)
    light = _expose(y, s)
    # Reflectance: the pen's black on paper, weighted by eye toward the middle tones.
    tone = 1 - np.clip(s.darkness * (1 - light ** 1.6) * .92, 0, 1)
    pixel = box[2] / source.shape[1]  # size on the page of one pixel of the photograph, mm
    theta = _directions(light, pixel, s)
    rng = np.random.default_rng(s.seed)
    if not s.inks:
        raise ValueError("at least one ink is needed")
    names, turns = ("lines", "cross", "deep"), (0, 62, -58)
    result = Engraving(s, box, tone)
    offset = np.array(box[:2])
    for k, coverage in enumerate(_coverages(tone, s)):
        strokes = _place(coverage, theta + math.radians(turns[k]), s, rng)
        ink = s.inks[min(k, len(s.inks) - 1)]
        result.layers.append((names[k], ink, strokes))
    result.layers.append(("outline", s.inks[0], [p + .5 for p in _outlines(light, pixel, s)]))
    limit = np.array(box[2:])
    result.layers = [
        (name, ink, _in_pen_order(
            [np.clip(_simplify(p * s.cell, .03), 0, limit) + offset for p in strokes]))
        for name, ink, strokes in result.layers if strokes]
    return result
