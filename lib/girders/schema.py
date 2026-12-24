"""Validator for girders-scene-1 files.

``validate(scene)`` returns a list of error strings (empty means valid).  It
checks the format, materials/profiles references, finite geometry, bounds,
zero lengths, stats, and a rough structural check: every block rests on a
chain of supports down to the ground, and every beam is anchored (endpoints
meet blocks, ground or other members at nodes).  Beams tagged ``free`` or
``stub`` may cantilever (one end in the air) but must still be anchored at
one end.
"""

from __future__ import annotations

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial import cKDTree

GROUND_TOL = 0.4          # how far above the site ground an end may sit
BLOCK_TOL = 0.4           # beam end -> block surface allowance
NODE_TOL = 0.06           # two beam ends meeting at a node
SEG_TOL = 0.25            # beam end lying on another member's length
BOUNDS_TOL = 0.05
FREE_TAGS = ("free", "stub")

KINDS = ("I", "C", "L", "box", "tube", "rod")


def _finite(*arrs):
    for a in arrs:
        if not np.all(np.isfinite(a)):
            return False
    return True


def _vectors(items, key, n):
    out = np.array([it[key] for it in items], dtype=float)
    if out.shape != (len(items), n) or not np.all(np.isfinite(out)):
        raise ValueError(key)
    return out


def _numbers(items, key):
    vals = [it.get(key, 0.0) for it in items]
    return set(map(type, vals)) <= {int, float} and _finite(np.array(vals, dtype=float))


def _known(items, key, allowed):
    return {it.get(key) for it in items} <= set(allowed)


def _clean_beams(beams, gids, profiles, mats, lo, hi):
    """``(a, b, length)`` arrays when every beam passes, else ``None``.

    ``None`` only means "look closer": the per-beam loop then words the errors.
    """
    try:
        a, b = _vectors(beams, "a", 3), _vectors(beams, "b", 3)
        length = np.linalg.norm(b - a, axis=1)
        ends = np.concatenate([a, b])
        ok = (_known(beams, "group", gids) and _known(beams, "profile", profiles)
              and _known(beams, "material", mats) and _numbers(beams, "roll")
              and np.all(length >= 1e-6)
              and np.all(ends >= lo - BOUNDS_TOL) and np.all(ends <= hi + BOUNDS_TOL))
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    return (a, b, length) if ok else None


def _clean_details(details, gids, mats):
    """True when every detail passes; False sends them to the per-detail loop."""
    try:
        tr, size = _vectors(details, "transform", 16), _vectors(details, "size", 3)
        return bool(_known(details, "group", gids) and _known(details, "material", mats)
                    and all(isinstance(d.get("kind"), str) and d["kind"] for d in details)
                    and np.all(size > 0)
                    and np.all(tr[:, [3, 7, 11, 15]] == [0.0, 0.0, 0.0, 1.0])
                    and np.all(np.linalg.norm(tr[:, :3], axis=1) >= 1e-12))
    except (KeyError, TypeError, ValueError, OverflowError):
        return False


def validate(scene):
    """Return a list of problems; an empty list means the scene is valid."""
    errs = []
    if not isinstance(scene, dict):
        return ["scene is not a dict"]
    if scene.get("format") != "girders-scene-1":
        errs.append(f"format must be 'girders-scene-1', got {scene.get('format')!r}")
    if not isinstance(scene.get("seed"), int):
        errs.append("seed must be an int")
    gen = scene.get("generator", {})
    if gen.get("name") != "girders":
        errs.append(f"generator.name must be 'girders', got {gen.get('name')!r}")

    # ---- top-level containers
    for key in ("blocks", "beams", "details", "groups"):
        if not isinstance(scene.get(key), list):
            errs.append(f"{key} must be a list")
            return errs
    if not isinstance(scene.get("profiles"), dict) or not scene["profiles"]:
        errs.append("profiles must be a non-empty dict")
    mats = scene.get("materials")
    if not isinstance(mats, list) or not mats:
        errs.append("materials must be a non-empty list")
        mats = []

    # ---- bounds
    bnd = scene.get("bounds")
    if not isinstance(bnd, dict) or "min" not in bnd or "max" not in bnd:
        errs.append("bounds missing min/max")
        lo = np.array([-1e9, -1e9, -1e9])
        hi = np.array([1e9, 1e9, 1e9])
    else:
        lo, hi = np.asarray(bnd["min"], dtype=float), np.asarray(bnd["max"], dtype=float)
        if lo.shape != (3,) or hi.shape != (3,) or not _finite(lo, hi):
            errs.append("bounds must be finite 3-vectors")
        elif np.any(hi <= lo):
            errs.append("bounds.max must exceed bounds.min per axis")
    ground = float(lo[2])

    profiles = scene["profiles"]
    for name, pr in profiles.items():
        if not isinstance(pr, dict) or pr.get("kind") not in KINDS:
            errs.append(f"profile {name!r}: kind must be one of {KINDS}")
            continue
        for dim, v in pr.items():
            if dim == "kind":
                continue
            if not isinstance(v, (int, float)) or not np.isfinite(v) or v <= 0:
                errs.append(f"profile {name!r}: dimension {dim!r} must be a positive number")
    for m in mats:
        if not isinstance(m, str) or not m:
            errs.append(f"material entry {m!r} must be a non-empty string")

    # ---- numeric arrays
    blocks = scene["blocks"]
    beams = scene["beams"]
    details = scene["details"]
    groups = scene["groups"]
    gids = set()
    for g in groups:
        if not isinstance(g, dict) or not isinstance(g.get("id"), int):
            errs.append(f"bad group entry {g!r}")
            continue
        if g["id"] in gids:
            errs.append(f"duplicate group id {g['id']}")
        gids.add(g["id"])
    for g in groups:
        if g.get("parent") is not None and g["parent"] not in gids:
            errs.append(f"group {g.get('id')}: parent {g.get('parent')} does not exist")

    # ----- blocks
    bcenter = np.zeros((len(blocks), 3))
    bsize = np.zeros((len(blocks), 3))
    for i, b in enumerate(blocks):
        if b.get("group") not in gids:
            errs.append(f"block {i}: unknown group {b.get('group')}")
        if b.get("material") not in mats:
            errs.append(f"block {i}: unknown material {b.get('material')!r}")
        c = np.asarray(b.get("center", [np.nan] * 3), dtype=float)
        s = np.asarray(b.get("size", [np.nan] * 3), dtype=float)
        bcenter[i], bsize[i] = c, s
        if c.shape != (3,) or s.shape != (3,) or not _finite(c, s):
            errs.append(f"block {i}: center/size must be finite 3-vectors")
            continue
        if np.any(s <= 0):
            errs.append(f"block {i}: size must be strictly positive")
        if np.any(c - s / 2.0 < lo - BOUNDS_TOL) or np.any(c + s / 2.0 > hi + BOUNDS_TOL):
            errs.append(f"block {i}: outside bounds")
        yaw = b.get("yaw", 0.0)
        if not isinstance(yaw, (int, float)) or not np.isfinite(yaw):
            errs.append(f"block {i}: yaw must be finite")

    # ----- beams
    clean = _clean_beams(beams, gids, profiles, mats, lo, hi)
    if clean:
        ba, bb, blen = clean
    else:
        ba = np.zeros((len(beams), 3))
        bb = np.zeros((len(beams), 3))
        blen = np.zeros(len(beams))
    for i, b in enumerate([] if clean else beams):
        if b.get("group") not in gids:
            errs.append(f"beam {i}: unknown group {b.get('group')}")
        if b.get("profile") not in profiles:
            errs.append(f"beam {i}: unknown profile {b.get('profile')!r}")
        if b.get("material") not in mats:
            errs.append(f"beam {i}: unknown material {b.get('material')!r}")
        a = np.asarray(b.get("a", [np.nan] * 3), dtype=float)
        c = np.asarray(b.get("b", [np.nan] * 3), dtype=float)
        ba[i], bb[i] = a, c
        if a.shape != (3,) or c.shape != (3,) or not _finite(a, c):
            errs.append(f"beam {i}: endpoints must be finite 3-vectors")
            continue
        ln = float(np.linalg.norm(c - a))
        blen[i] = ln
        if ln < 1e-6:
            errs.append(f"beam {i}: zero length")
        if np.any(a < lo - BOUNDS_TOL) or np.any(a > hi + BOUNDS_TOL) or \
           np.any(c < lo - BOUNDS_TOL) or np.any(c > hi + BOUNDS_TOL):
            errs.append(f"beam {i}: endpoint outside bounds")
        roll = b.get("roll", 0.0)
        if not isinstance(roll, (int, float)) or not np.isfinite(roll):
            errs.append(f"beam {i}: roll must be finite")

    # ----- details
    for i, d in enumerate([] if _clean_details(details, gids, mats) else details):
        if d.get("group") not in gids:
            errs.append(f"detail {i}: unknown group {d.get('group')}")
        if d.get("material") not in mats:
            errs.append(f"detail {i}: unknown material {d.get('material')!r}")
        tr = np.asarray(d.get("transform", [np.nan] * 16), dtype=float)
        sz = np.asarray(d.get("size", [np.nan] * 3), dtype=float)
        if tr.shape != (16,) or sz.shape != (3,) or not _finite(tr, sz):
            errs.append(f"detail {i}: transform/size must be finite")
            continue
        if np.any(sz <= 0):
            errs.append(f"detail {i}: size must be strictly positive")
        if not isinstance(d.get("kind"), str) or not d["kind"]:
            errs.append(f"detail {i}: kind must be a non-empty string")
        if not (tr[3] == 0.0 and tr[7] == 0.0 and tr[11] == 0.0 and tr[15] == 1.0):
            errs.append(f"detail {i}: transform last row should be [0,0,0,1]")
        if np.linalg.norm(tr[:3]) < 1e-12:
            errs.append(f"detail {i}: transform x axis is zero")

    # ----- stats
    st = scene.get("stats")
    if isinstance(st, dict):
        for key, n in (("blocks", len(blocks)), ("beams", len(beams)), ("details", len(details))):
            if st.get(key) != n:
                errs.append(f"stats.{key} says {st.get(key)} but there are {n}")
    else:
        errs.append("stats missing")

    if errs:
        return errs
    if len(bcenter):
        ground = float(np.min(bcenter[:, 2] - bsize[:, 2] / 2.0))
    errs.extend(_support_check(scene, lo, ground, bcenter, bsize, ba, bb, blen))
    return errs


# ------------------------------------------------------------- support check

PAIR_CHUNK = 20000        # queries per batch, so candidate lists stay small
SAMPLE_STEP = 1.0         # spacing of the points that stand in for a member


def _near(tree, points, radii):
    """Yield ``(query, found)`` index arrays: tree points within reach of each query."""
    for lo in range(0, len(points), PAIR_CHUNK):
        hits = tree.query_ball_point(points[lo:lo + PAIR_CHUNK], radii[lo:lo + PAIR_CHUNK],
                                     return_sorted=False)
        counts = np.fromiter(map(len, hits), dtype=np.int64, count=len(hits))
        if counts.sum():
            found = np.concatenate([h for h in hits if h]).astype(np.int64)
            yield lo + np.repeat(np.arange(len(hits)), counts), found


class _Links:
    """Which members touch, as edges between node indices."""

    def __init__(self, n):
        self.n = n
        self.edges = []

    def add(self, a, b):
        a, b = np.broadcast_arrays(np.asarray(a, dtype=np.int64), np.asarray(b, dtype=np.int64))
        self.edges.append(np.stack([a, b]))

    def reached(self, node):
        """Mask of the nodes joined to ``node`` by any chain of links."""
        a, b = np.concatenate(self.edges, axis=1)
        graph = coo_matrix((np.ones(len(a), dtype=np.int8), (a, b)), shape=(self.n, self.n))
        label = connected_components(graph, directed=False)[1]
        # Keep one edge per node, so repeated calls stay cheap.
        first = np.unique(label, return_index=True)[1]
        self.edges = [np.stack([np.arange(self.n), first[label]])]
        return label == label[node]


def _ends_on_members(tree, ends, end_beam, ba, bb, blen):
    """Yield ``(beam, end)`` where another beam's end lies along the beam.

    Points every ``SAMPLE_STEP`` along a member find the candidates. One ball around the
    whole member would also return most of the scene for a long bridge chord.
    """
    steps = np.maximum(np.ceil(blen / SAMPLE_STEP), 1).astype(np.int64)
    owner = np.repeat(np.arange(len(ba)), steps + 1)
    first = np.repeat(np.cumsum(steps + 1) - (steps + 1), steps + 1)
    t = (np.arange(len(owner)) - first) / steps[owner]
    points = ba[owner] + t[:, None] * (bb - ba)[owner]
    # An end within SEG_TOL of the member is at most half a step along from some point.
    reach = np.sqrt(SEG_TOL ** 2 + (blen / steps / 2.0) ** 2)[owner] + 1e-6
    for q, e in _near(tree, points, reach):
        beam = owner[q]
        other = end_beam[e] != beam
        beam, e = beam[other], e[other]
        a, v = ba[beam], bb[beam] - ba[beam]
        t = np.clip(np.sum((ends[e] - a) * v, axis=1) / np.sum(v * v, axis=1), 0.0, 1.0)
        gap = a + t[:, None] * v - ends[e]
        ok = np.sum(gap * gap, axis=1) <= SEG_TOL * SEG_TOL
        yield beam[ok], e[ok]


def _support_check(scene, lo, ground, bcenter, bsize, ba, bb, blen):
    """Join touching blocks, beams and ground; report members that float.

    Order matters for speed: cheap checks (ground, shared nodes, member
    contact) run first and mark endpoints anchored; block-distance checks
    then only run for endpoints nothing else anchored, and the beam-through-
    slab test only runs for blocks that are still floating.
    """
    errs = []
    nK = len(bcenter)
    nB = len(ba)
    if nB == 0:
        return errs
    GROUND = nK + nB
    links = _Links(nK + nB + 1)

    blk_min = bcenter - bsize / 2.0
    blk_max = bcenter + bsize / 2.0
    ends = np.concatenate([ba, bb])                       # (2 nB, 3)
    end_beam = np.concatenate([np.arange(nB), np.arange(nB)])
    radii = np.sqrt(np.sum(bsize * bsize, axis=1)) / 2.0 + BLOCK_TOL

    def join_ends_to_blocks(which):
        """Anchor the given beam ends to every block surface they meet."""
        if not len(which) or not nK:
            return
        for j, e in _near(cKDTree(ends[which]), bcenter, radii):
            e = which[e]
            d = np.maximum(blk_min[j] - ends[e], 0.0) + np.maximum(ends[e] - blk_max[j], 0.0)
            ok = np.sum(d * d, axis=1) <= BLOCK_TOL * BLOCK_TOL
            anchored[e[ok]] = True
            links.add(nK + end_beam[e[ok]], j[ok])

    # 1. grounded blocks and beam ends
    links.add(np.nonzero(blk_min[:, 2] <= ground + GROUND_TOL)[0], GROUND)
    anchored = ends[:, 2] <= ground + GROUND_TOL
    links.add(nK + end_beam[anchored], GROUND)

    # 2. beams meeting at nodes
    tree = cKDTree(ends)
    pairs = tree.query_pairs(NODE_TOL, output_type="ndarray")
    links.add(nK + end_beam[pairs[:, 0]], nK + end_beam[pairs[:, 1]])

    # 3. beam end lying on another member's length (directed per beam)
    for beam, e in _ends_on_members(tree, ends, end_beam, ba, bb, blen):
        anchored[e] = True
        links.add(nK + beam, nK + end_beam[e])

    # 4. beam end near a block surface: only ends nothing else anchored
    # (floating members get a second chance in the repair pass below)
    join_ends_to_blocks(np.nonzero(~anchored)[0])

    # 5. blocks resting on blocks (chunked O(n^2) with numpy)
    tol = 0.75
    for ci in range(0, nK, 1024):
        i = np.arange(ci, min(ci + 1024, nK))
        bottoms = blk_min[:, 2][None, :]
        z_ok = (bottoms >= blk_min[i, 2][:, None] - tol) & \
               (bottoms <= blk_max[i, 2][:, None] + tol)
        ox = np.minimum(blk_max[i, 0][:, None], blk_max[:, 0][None, :]) - \
            np.maximum(blk_min[i, 0][:, None], blk_min[:, 0][None, :])
        oy = np.minimum(blk_max[i, 1][:, None], blk_max[:, 1][None, :]) - \
            np.maximum(blk_min[i, 1][:, None], blk_min[:, 1][None, :])
        a, b = np.nonzero(z_ok & (ox > 0.2) & (oy > 0.2))
        links.add(ci + a, b)

    # 6. blocks supported by beams passing through their slab box: only
    # blocks that are still floating need it
    need = np.nonzero(~links.reached(GROUND)[:nK])[0]
    if len(need):
        slab_lo = np.column_stack([blk_min[:, 0] - 0.35, blk_min[:, 1] - 0.35,
                                   blk_min[:, 2] - 0.8]) - 1e-4
        slab_hi = np.column_stack([blk_max[:, 0] + 0.35, blk_max[:, 1] + 0.35,
                                   blk_min[:, 2] + 0.6]) + 1e-4
        reach = blen / 2.0 + float(radii[need].max())
        for beam, k in _near(cKDTree(bcenter[need]), (ba + bb) / 2.0, reach):
            k = need[k]
            ok = _segments_hit_boxes(ba[beam], bb[beam], slab_lo[k], slab_hi[k])
            links.add(nK + beam[ok], k[ok])

    # 7. repair pass: beams of floating components get one more chance to
    # reach blocks (their ends may have been anchored by other members
    # without ever touching the support chain). Steps 5 and 6 already tried
    # everything that could hold up a floating block.
    float_beams = np.nonzero(~links.reached(GROUND)[nK:GROUND])[0]
    join_ends_to_blocks(np.concatenate([float_beams, float_beams + nB]))

    # 8. every block reaches ground
    supported = links.reached(GROUND)
    for i in np.nonzero(~supported[:nK])[0]:
        errs.append(f"block {i}: no support path to the ground")

    # 9. every beam: anchored at >= 1 end; connected to ground unless free
    held = anchored[:nB] | anchored[nB:]
    for i in np.nonzero(~held | ~supported[nK:GROUND])[0]:
        if not held[i]:
            errs.append(f"beam {i}: neither end meets a block, ground or member")
            continue
        tags = scene["beams"][i].get("tags") or []
        if not any(t in FREE_TAGS for t in tags):
            errs.append(f"beam {i}: member chain does not reach the ground")
    return errs


def _segments_hit_boxes(a, c, lo, hi):
    """Row by row: does segment a->c intersect AABB [lo, hi]? (slab method)"""
    d = c - a
    flat = np.abs(d) < 1e-12
    with np.errstate(divide="ignore", invalid="ignore"):
        t0, t1 = (lo - a) / d, (hi - a) / d
    enter = np.where(flat, 0.0, np.minimum(t0, t1)).max(axis=1)
    leave = np.where(flat, 1.0, np.maximum(t0, t1)).min(axis=1)
    beside = np.any(flat & ((a < lo) | (a > hi)), axis=1)
    holds_end = np.all((a >= lo) & (a <= hi), axis=1) | np.all((c >= lo) & (c <= hi), axis=1)
    return holds_end | (~beside & (np.maximum(enter, 0.0) <= np.minimum(leave, 1.0)))
