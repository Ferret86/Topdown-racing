#!/usr/bin/env python3
"""Generates the game world as streamable tiles: terrain, roads, race route, props.

The world is evaluated tile by tile from pure functions of (x, z), so its size only
costs build time and disk space, never memory. At runtime scripts/world.gd loads
just the tiles around the car.

Output: assets/world/world.json   small global data: routes, roads, places, poles
        assets/world/tiles.bin    tile pack (index + one compressed blob per tile)
        assets/world/overview.png top-down map, 8 m per pixel (minimap / world map)

Run:  python3 tools/build_world.py
Needs numpy and Pillow.
"""
import functools
import json
import math
import os
import struct
import zlib

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "world", "world.json")
TILES = os.path.join(ROOT, "assets", "world", "tiles.bin")
OVERVIEW = os.path.join(ROOT, "assets", "world", "overview.png")

CELL = 2.0                 # metres per height sample
TILE_CELLS = 128           # cells per tile side -> 256 m tiles
TILE = TILE_CELLS * CELL
TILES_X, TILES_Z = 28, 16  # 7168 m x 4096 m
MIN_X, MIN_Z = -2048.0, -768.0   # the sea lies along the north edge
MAX_X, MAX_Z = MIN_X + TILES_X * TILE, MIN_Z + TILES_Z * TILE
H_MIN, H_RANGE = -24.0, 512.0    # heights are stored as 16 bit in this range
ROAD_HALF_WIDTH = 7.0
SEED = 7

rng = np.random.default_rng(SEED)


# ----------------------------------------------------------------- noise ---
@functools.lru_cache(maxsize=None)
def _lattice(seed):
    return np.random.default_rng(seed).random((256, 256)).astype(np.float64)


def vnoise(x, z, scale, seed):
    """Smooth value noise in [0, 1]."""
    lat = _lattice(seed)
    fx = x / scale
    fz = z / scale
    ix = np.floor(fx).astype(np.int64)
    iz = np.floor(fz).astype(np.int64)
    tx = fx - ix
    tz = fz - iz
    tx = tx * tx * tx * (tx * (tx * 6 - 15) + 10)
    tz = tz * tz * tz * (tz * (tz * 6 - 15) + 10)
    a = lat[ix & 255, iz & 255]
    b = lat[(ix + 1) & 255, iz & 255]
    c = lat[ix & 255, (iz + 1) & 255]
    d = lat[(ix + 1) & 255, (iz + 1) & 255]
    return (a + (b - a) * tx) * (1 - tz) + (c + (d - c) * tx) * tz


def fbm(x, z, scale, seed, octaves=4):
    total = 0.0
    amp = 1.0
    norm = 0.0
    for o in range(octaves):
        total = total + amp * vnoise(x, z, scale / (2 ** o), seed + o * 17)
        norm += amp
        amp *= 0.5
    return total / norm


def cellular(x, z, scale, seed):
    """Voronoi cells: (random value per cell in 0..1, distance to the cell border in cells).
    Gives rock its blocks and joints, where smooth noise only gives hills."""
    jx, jz, val = _lattice(seed), _lattice(seed + 1), _lattice(seed + 2)
    fx, fz = x / scale, z / scale
    ix, iz = np.floor(fx).astype(np.int64), np.floor(fz).astype(np.int64)
    d1 = np.full(np.shape(fx), 1e9)
    d2 = np.full(np.shape(fx), 1e9)
    v = np.zeros(np.shape(fx))
    for oz in (-1, 0, 1):
        for ox in (-1, 0, 1):
            cx, cz = (ix + ox) & 255, (iz + oz) & 255
            d = (ix + ox + jx[cx, cz] - fx) ** 2 + (iz + oz + jz[cx, cz] - fz) ** 2
            closer = d < d1
            d2 = np.where(closer, d1, np.minimum(d2, d))
            v = np.where(closer, val[cx, cz], v)
            d1 = np.where(closer, d, d1)
    return v, np.sqrt(d2) - np.sqrt(d1)


def smoothstep(a, b, v):
    t = np.clip((v - a) / (b - a), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ------------------------------------------------------------- coastline ---
def coast_z(x):
    """z of the waterline for a given x. Sea is north (z smaller than this)."""
    x = np.asarray(x, dtype=np.float64)
    far = smoothstep(520.0, 1100.0, np.abs(x))   # bays and headlands away from the race coast
    return (-300.0 + 55.0 * np.sin(x / 170.0 + 0.6) + 22.0 * np.sin(x / 61.0 + 2.0)
            + 8.0 * np.sin(x / 23.0)
            + far * (170.0 * np.sin(x / 520.0 + 1.0) + 80.0 * np.sin(x / 260.0)))


# ----------------------------------------------------------------- route ---
# Control points as (x, s) where s = metres inland from the waterline.
ROUTE_CTRL = (
    [(x, 21) for x in range(-300, 211, 64)] + [
        (315, 55), (372, 150),
        (340, 250), (235, 290), (150, 360), (185, 465), (120, 560), (-10, 585),
        (-105, 510), (-70, 400), (-110, 300), (-225, 285), (-335, 360),
        (-405, 290), (-415, 150), (-380, 60),
    ])


def catmull_rom(pts, step=2.0, closed=True):
    pts = np.array(pts, dtype=np.float64)
    if not closed:
        pts = np.vstack([pts[:1], pts, pts[-1:]])
    n = len(pts)
    dense = []
    for i in (range(n) if closed else range(1, n - 2)):
        p0, p1, p2, p3 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        for t in np.linspace(0, 1, 60, endpoint=False):
            t2, t3 = t * t, t * t * t
            dense.append(0.5 * ((2 * p1) + (-p0 + p2) * t
                                + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2
                                + (-p0 + 3 * p1 - 3 * p2 + p3) * t3))
    dense = np.array(dense)
    # resample at constant arc length
    closed = np.vstack([dense, dense[:1] if closed else pts[-1:]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    cum = np.concatenate([[0], np.cumsum(seg)])
    total = cum[-1]
    count = int(total // step)
    targets = np.arange(count) * (total / count)
    xs = np.interp(targets, cum, closed[:, 0])
    zs = np.interp(targets, cum, closed[:, 1])
    return np.stack([xs, zs], axis=1), total


ctrl_world = [(x, float(coast_z(x)) + s) for x, s in ROUTE_CTRL]
route, route_len = catmull_rom(ctrl_world, step=2.0)

# --------------------------------------------------------------- regions ---
def rocky_weight(X, Z):
    """0 in the desert, 1 on the rock coast; the change takes about a kilometre."""
    return smoothstep(2000.0, 3050.0, X + 360.0 * (fbm(X, Z, 520.0, 95, 2) - 0.5))


def outcrops(X, Z):
    """Where the bedrock breaks through the turf of the plateau (0..1)."""
    return smoothstep(0.66, 0.76, fbm(X, Z, 75.0, 113, 3))


def rocky_height(X, Z):
    """Rock coast: a heath plateau that drops into the sea as cliffs, with coves and stacks."""
    S = Z - coast_z(X)
    # a 2D-warped shoreline gives headlands, coves and the odd island
    Sw = (S + 150.0 * (fbm(X, Z, 360.0, 81, 3) - 0.5) + 190.0 * (fbm(X, Z, 150.0, 83, 2) - 0.5)
          + 9.0 * (fbm(X, Z, 17.0, 84, 2) - 0.5))
    # erosion: ridged noise carves buttresses and gullies into the shoreline, the way
    # water and frost open up a cliff - irregular, but never stepped or square
    spur = 1.0 - np.abs(2.0 * fbm(X, Z, 46.0, 101, 3) - 1.0)
    nick = 1.0 - np.abs(2.0 * fbm(X, Z, 15.0, 104, 2) - 1.0)
    Sw = Sw + 20.0 * (spur - 0.6) + 5.0 * (nick - 0.6)
    plateau = 4.0 + 46.0 * fbm(X, Z, 620.0, 85, 2) + 7.0 * (fbm(X, Z, 280.0, 91, 3) - 0.5) \
        + 1.4 * (fbm(X, Z, 38.0, 92, 2) - 0.5)
    cove = smoothstep(0.60, 0.74, fbm(X, Z, 480.0, 87, 2))      # here the cliff relaxes into a ramp
    width = 9.0 + 14.0 * fbm(X, Z, 70.0, 106, 2) + 150.0 * cove
    width = np.maximum(width, plateau / 1.7)   # tall cliffs lean back a little: no needle-thin faces
    t = np.clip(Sw / width, 0.0, 1.0)
    # steep to the very top, then a sharp edge: a cliff, not a hill
    face = 0.3 * t * t * (3 - 2 * t) + 0.7 * t ** 1.5
    # gullies cut into the face
    face = face - 0.13 * np.abs(fbm(X, Z, 13.0, 93, 2) - 0.5) * 2.0 * np.sin(math.pi * t) * (1.0 - cove)
    # two rock ledges break up the face
    face = face + 0.05 * np.sin(face * math.pi * 3.0) * (1.0 - cove)
    # a broken shelf of fallen rock at the foot, and a weathered, slightly rounded brow
    face = face + 0.05 * np.sin(np.clip(t * 4.0, 0.0, 1.0) * math.pi) * nick * (1.0 - cove)
    face = np.clip(face, 0.0, 1.0)
    land = 0.5 + plateau * face
    sea = -15.0 * np.tanh(-Sw / 55.0)
    # skerries and sea stacks close to the shore
    # sea stacks: flat-topped pillars of the old shoreline, standing clear of the water
    field = fbm(X, Z, 58.0, 89, 3) + 0.035 * (spur - 0.6) + 0.02 * (nick - 0.6)
    reef = smoothstep(0.60, 0.68, field) * smoothstep(-170.0, -30.0, Sw)
    low = smoothstep(0.53, 0.61, field) * smoothstep(-170.0, -30.0, Sw)   # skerries
    sea = sea + low * (6.0 + 4.0 * nick) + reef * (8.0 + 30.0 * fbm(X, Z, 140.0, 90, 2)) * (0.8 + 0.2 * spur)
    return np.where(Sw > 0, land, np.minimum(sea, 30.0))


# ---------------------------------------------------------------- places ---
# Delivery locations: (id, model, display name, x, metres inland, yaw in degrees).
# Each gets a flat pad; the model in assets/models/places.glb is placed on it.
PLACE_DEFS = [
    ("depot", "depot", "CENTRAL DEPOT", 30, 200, 20),
    ("harbour", "harbour", "FISHING HARBOUR", -40, 52, 180),
    ("outpost", "outpost", "EAST OUTPOST", 335, 425, -60),
    ("radio", "radio", "RADIO CAMP", -255, 170, 100),
    ("wells", "wells", "DUNE WELLS", -250, 520, 140),
    ("west_pier", "harbour", "WEST PIER", -1500, 70, 160),
    ("east_bay", "harbour", "EAST BAY", 1500, 110, 200),
    ("junction", "depot", "SOUTH JUNCTION", -200, 1300, -30),
    ("salt_flats", "wells", "SALT FLATS STATION", -1100, 1500, 60),
    ("quarry", "outpost", "HIGH QUARRY", 1450, 1700, -120),
    ("mesa", "radio", "MESA LOOKOUT", 300, 2450, 0),
    # rock coast: "metres inland" is measured from the cliff edge here
    ("lighthouse", "radio", "LIGHTHOUSE POINT", 3320, 70, 180),
    ("cliff_haven", "harbour", "CLIFF HAVEN", 4080, 80, 170),
    ("storm_watch", "outpost", "STORM WATCH", 4780, 110, -90),
    ("heath_farm", "wells", "HEATH FARM", 3650, 1250, 40),
]


def cliff_edge(x):
    """z of the cliff top on the rock coast at a given x (searched from inland)."""
    zs = float(coast_z(x)) + np.arange(600.0, -400.0, -2.0)
    h = rocky_height(np.full_like(zs, x), zs)
    return float(zs[np.argmax(h < 6.0)])


def place_xz(x, s):
    if x > 3000:
        return (x, (cliff_edge(x) + s) if s < 600 else float(coast_z(x)) + s)
    return (x, float(coast_z(x)) + s)


PLACE_XZ = np.array([place_xz(x, s) for _i, _m, _n, x, s, _y in PLACE_DEFS])
PLACE_INDEX = {d[0]: i for i, d in enumerate(PLACE_DEFS)}
PAD_RADIUS = 20.0
SALT_FLATS = PLACE_XZ[PLACE_INDEX["salt_flats"]]


def gate(pid):
    """Point just in front of a place's parking bay: roads pass here, not through the shed."""
    i = PLACE_INDEX[pid]
    yaw = math.radians(PLACE_DEFS[i][5])
    x, z = PLACE_XZ[i]
    return (x - math.sin(yaw) * 17.0, z - math.cos(yaw) * 17.0)


def inland(x, s):
    return (x, float(coast_z(x)) + s)


# Open roads linking the places (drawn on the map, compacted sand in the world).
ROAD_DEFS = [
    ("COAST ROAD", [gate("west_pier"), inland(-1250, 150), inland(-900, 120), inland(-560, 150),
                    gate("radio"), inland(-110, 215), gate("depot"), inland(260, 150),
                    inland(620, 190), inland(1000, 140), inland(1300, 170), gate("east_bay")]),
    ("SOUTH ROAD", [gate("depot"), inland(40, 330), inland(-30, 700), inland(-140, 1000),
                    gate("junction"), inland(-120, 1620), inland(60, 1950), inland(240, 2250),
                    gate("mesa")]),
    ("SALT ROAD", [gate("junction"), inland(-520, 1420), inland(-820, 1380), gate("salt_flats"),
                   inland(-1420, 1250), inland(-1560, 800), inland(-1470, 380), gate("west_pier")]),
    ("CLIFF ROAD", [gate("east_bay"), inland(1800, 230), inland(2150, 280), inland(2500, 300),
                    inland(2850, 290), inland(3120, 270), gate("lighthouse"), inland(3560, 330),
                    inland(3850, 300), gate("cliff_haven"), inland(4330, 320), inland(4600, 340),
                    gate("storm_watch")]),
    ("HEATH ROAD", [gate("cliff_haven"), inland(4020, 600), inland(3850, 950), gate("heath_farm"),
                    inland(3250, 1500), inland(2700, 1650), inland(2100, 1750), gate("quarry")]),
    ("QUARRY ROAD", [gate("junction"), inland(150, 1420), inland(600, 1480), inland(1050, 1620),
                     gate("quarry"), inland(1640, 1300), inland(1700, 800), inland(1560, 380),
                     gate("east_bay")]),
]
roads = []
for name, ctrl in ROAD_DEFS:
    pts, length = catmull_rom(ctrl, step=2.0, closed=False)
    roads.append((name, pts, length))
ALL_ROAD_PTS = np.vstack([route] + [pts for _n, pts, _l in roads])
DIST_CAP = 64.0


def road_distance(X, Z):
    """Distance to the nearest road/route centreline, capped at DIST_CAP."""
    lo_x, hi_x, lo_z, hi_z = X.min(), X.max(), Z.min(), Z.max()
    near = ALL_ROAD_PTS[(ALL_ROAD_PTS[:, 0] > lo_x - DIST_CAP) & (ALL_ROAD_PTS[:, 0] < hi_x + DIST_CAP)
                        & (ALL_ROAD_PTS[:, 1] > lo_z - DIST_CAP) & (ALL_ROAD_PTS[:, 1] < hi_z + DIST_CAP)]
    out = np.full(X.shape, DIST_CAP)
    if len(near) == 0:
        return out
    flat_x, flat_z = X.ravel(), Z.ravel()
    best = np.full(flat_x.shape, DIST_CAP * DIST_CAP)
    for k in range(0, len(near), 256):
        part = near[k:k + 256]
        d = (flat_x[:, None] - part[None, :, 0]) ** 2 + (flat_z[:, None] - part[None, :, 1]) ** 2
        best = np.minimum(best, d.min(axis=1))
    return np.minimum(np.sqrt(best), DIST_CAP).reshape(X.shape)


# --------------------------------------------------------------- terrain ---
def raw_height(X, Z, dist):
    S = Z - coast_z(X)                         # metres inland
    base = np.where(S > 0, 6.0 * np.tanh(S / 100.0), 9.0 * np.tanh(S / 150.0))

    inl = smoothstep(30.0, 230.0, S)
    warp = fbm(X, Z, 320.0, 11, 3)
    ang = math.radians(25.0)
    u = (X * math.cos(ang) + Z * math.sin(ang)) / 115.0 + 2.2 * warp
    p = u - np.floor(u)
    crest = 0.72
    profile = np.where(p < crest,
                       0.5 - 0.5 * np.cos(math.pi * p / crest),
                       0.5 + 0.5 * np.cos(math.pi * (p - crest) / (1 - crest)))
    amp = 1.5 + 7.0 * fbm(X, Z, 260.0, 23, 2)
    dunes = inl * (amp * profile + 5.0 * (fbm(X, Z, 170.0, 31, 4) - 0.5)
                   + 0.5 * (fbm(X, Z, 24.0, 41, 2) - 0.5))

    # salt flats: a wide pan where the dunes die out
    flat = 1.0 - smoothstep(330.0, 680.0, np.hypot(X - SALT_FLATS[0], Z - SALT_FLATS[1])
                            + 120.0 * (fbm(X, Z, 300.0, 53, 2) - 0.5))
    dunes = dunes * (1.0 - 0.93 * flat)

    # keep roads gentle: reduce dune amplitude close to them
    road_w = 1.0 - smoothstep(ROAD_HALF_WIDTH, 38.0, dist)
    height = base + dunes * (1.0 - 0.72 * road_w)

    # rock coast region, blended in over about a kilometre
    rocky = rocky_weight(X, Z)
    if rocky.max() > 0.0:
        height = height * (1.0 - rocky) + rocky_height(X, Z) * rocky
        # outcrops stand a little proud of the turf, as low broken crags (never on a road)
        crag = outcrops(X, Z) * (0.5 + 1.5 * (1.0 - np.abs(2.0 * fbm(X, Z, 9.0, 115, 2) - 1.0)))
        height = height + rocky * crag * (1.0 - road_w) * smoothstep(4.0, 8.0, height)

    # southern highlands: the land climbs towards a broken plateau
    high = smoothstep(1500.0, 2500.0, S + 500.0 * (fbm(X, Z, 700.0, 61, 3) - 0.5))
    rough = np.abs(fbm(X, Z, 150.0, 67, 4) - 0.5) * 2.0
    height = height + high * (26.0 + 30.0 * fbm(X, Z, 520.0, 71, 3) + 9.0 * rough * (1.0 - 0.8 * road_w))

    # tall dune walls at the land borders (sea side stays open)
    edge = np.minimum(np.minimum(X - MIN_X, MAX_X - X), MAX_Z - Z)
    height = height + 30.0 * (1.0 - smoothstep(0.0, 72.0, edge)) ** 2 * smoothstep(-40.0, 60.0, S)
    # the sea always wins at the northern border, so no rock is cut off by the world's edge
    north = 1.0 - smoothstep(0.0, 70.0, Z - MIN_Z)
    return np.maximum(height - 60.0 * north * north, np.minimum(height, -16.0))


def _pad_level(px, pz):
    ax = np.arange(-12.0, 12.1, CELL)
    gx, gz = np.meshgrid(px + ax, pz + ax)
    h = raw_height(gx, gz, road_distance(gx, gz))
    return float(h[np.hypot(gx - px, gz - pz) < 12.0].mean())


PAD_LEVEL = [_pad_level(px, pz) for px, pz in PLACE_XZ]


# Modelled rock formations (assets/models/cliffs.glb), placed after scanning the coast.
# Entries: model, x, y, z, yaw, scale, feet [(local x, top height)]
CLIFF_FEATURES = []
CLIFF_FEET = {"rock_arch": [(-9.5, 1.4), (9.5, 1.4)], "rock_stack": [(0.0, 1.6)],
              "rock_stump": [(0.0, 1.2)]}


def terrain(X, Z):
    """Height, road mask and road distance for any grid of world coordinates."""
    dist = road_distance(X, Z)
    height = raw_height(X, Z, dist)
    for (px, pz), h0 in zip(PLACE_XZ, PAD_LEVEL):   # flat pads for the delivery locations
        if (abs(px - X.mean()) > np.ptp(X) / 2 + 60.0) or (abs(pz - Z.mean()) > np.ptp(Z) / 2 + 60.0):
            continue
        w = 1.0 - smoothstep(PAD_RADIUS, PAD_RADIUS + 26.0, np.hypot(X - px, Z - pz))
        height = height * (1.0 - w) + h0 * w
    for _model, fx, _fy, fz, yaw, scale, feet in CLIFF_FEATURES:   # rock under modelled formations
        if abs(fx - X.mean()) > np.ptp(X) / 2 + 40.0 or abs(fz - Z.mean()) > np.ptp(Z) / 2 + 40.0:
            continue
        for lx, top in feet:   # a foot is a cone of rock breaking the surface, so surf forms around it
            gx, gz = fx + math.cos(yaw) * lx * scale, fz - math.sin(yaw) * lx * scale
            height = np.maximum(height, top - 0.85 * np.hypot(X - gx, Z - gz))
    road = 1.0 - smoothstep(3.5, ROAD_HALF_WIDTH + 2.5, dist)
    road_w = 1.0 - smoothstep(ROAD_HALF_WIDTH, 30.0, dist)
    rocky = rocky_weight(X, Z)
    apron = outcrops(X, Z) * rocky * (1.0 - road_w)
    return height, road, dist, rocky, apron


def quantize(h):
    return np.clip(np.round((h - H_MIN) / H_RANGE * 65535.0), 0, 65535).astype(np.uint16)


def stored(h):
    """Height exactly as the game will read it back."""
    return quantize(h).astype(np.float64) / 65535.0 * H_RANGE + H_MIN


def height_at(x, z):
    x = np.atleast_1d(np.asarray(x, dtype=np.float64))
    z = np.atleast_1d(np.asarray(z, dtype=np.float64))
    return terrain(x[None, :], z[None, :])[0][0]


def with_height(pts):
    out = []
    for k in range(0, len(pts), 512):
        part = pts[k:k + 512]
        ys = height_at(part[:, 0], part[:, 1])
        out += [[round(float(x), 2), round(float(y), 2), round(float(z), 2)]
                for (x, z), y in zip(part, ys)]
    return out


# ----------------------------------------------------- rock formations ---
def _dilate(mask, cells):
    out = mask.copy()
    for _ in range(cells):
        out = out | np.roll(out, 1, 0) | np.roll(out, -1, 0) | np.roll(out, 1, 1) | np.roll(out, -1, 1)
    return out


def find_cliff_features():
    """Scans the rock coast for spots that suit arches, needles, sea caves and overhangs.
    The camera looks north, so caves are only put on faces it can see into."""
    step = 6.0
    xs = np.arange(2950.0, MAX_X - 150.0, step)
    zs = np.arange(MIN_Z + 90.0, 320.0, step)
    X, Z = np.meshgrid(xs, zs)
    H = np.vstack([terrain(X[r:r + 16], Z[r:r + 16])[0] for r in range(0, len(zs), 16)])
    R = rocky_weight(X, Z)
    D = np.vstack([road_distance(X[r:r + 16], Z[r:r + 16]) for r in range(0, len(zs), 16)])
    blur = sum(np.roll(np.roll(H, a, 0), b, 1) for a in (-2, -1, 0, 1, 2) for b in (-2, -1, 0, 1, 2)) / 25.0
    gz, gx = np.gradient(blur, step)
    steep = np.hypot(gx, gz)
    dx, dz = -gx / (steep + 1e-6), -gz / (steep + 1e-6)     # downhill direction
    land = H > 3.0
    clear = (R > 0.85) & (D > 30.0)
    for qx, qz in PLACE_XZ:
        clear &= np.hypot(X - qx, Z - qz) > 70.0
    frng = np.random.default_rng(SEED + 5)
    found = []

    def pick(mask, spacing, limit, make):
        cand = np.argwhere(mask)
        frng.shuffle(cand)
        chosen = []
        for iz, ix in cand:
            p = (X[iz, ix], Z[iz, ix])
            if all(math.hypot(p[0] - q[0], p[1] - q[1]) > s for q, s in chosen) and \
               all(math.hypot(p[0] - f[1], p[1] - f[3]) > 45.0 for f in found):
                chosen.append((p, spacing))
                found.append(make(iz, ix))
                if len(chosen) >= limit:
                    break

    def below(iz, ix, metres):   # height further down the slope
        jz = np.clip(iz + int(round(dz[iz, ix] * metres / step)), 0, H.shape[0] - 1)
        jx = np.clip(ix + int(round(dx[iz, ix] * metres / step)), 0, H.shape[1] - 1)
        return H[jz, jx]

    inner = np.zeros_like(land)
    inner[10:-10, 10:-10] = True

    # A coast falls apart in a fixed order: a headland is cut through (arch), the arch
    # collapses and leaves a stack, the stack wears down to a stump. So formations stand in
    # that order off the tips of headlands, never scattered at random.
    k = 7
    frac = np.zeros(land.shape)
    for a in range(-k, k + 1):
        for b in range(-k, k + 1):
            if a * a + b * b <= k * k:
                frac += np.roll(np.roll(land, a, 0), b, 1)
    frac /= frac.max()
    fz_, fx_ = np.gradient(frac, step)
    flen = np.hypot(fx_, fz_) + 1e-6
    ox, oz = -fx_ / flen, -fz_ / flen                     # points out to sea
    shore = land & _dilate(~land, 1)
    tips = shore & (frac < 0.36) & clear & inner

    def sea_at(x, z):
        return float(terrain(np.array([[x]]), np.array([[z]]))[0][0, 0]) < -1.5

    cand = np.argwhere(tips)
    frng.shuffle(cand)
    headlands = []
    for iz, ix in cand:
        if len(headlands) >= 9:
            break
        tx, tz, ux, uz = X[iz, ix], Z[iz, ix], ox[iz, ix], oz[iz, ix]
        if any(math.hypot(tx - q[0], tz - q[1]) < 260.0 for q in headlands):
            continue
        scale = frng.uniform(0.9, 1.25)
        # The camera looks north, so an arch only shows its opening on headlands that
        # point east or west. The others have already lost theirs and keep the stack.
        arch = abs(ux) > 0.62
        ax, az = tx + ux * 7.0 * scale, tz + uz * 7.0 * scale        # arch: rooted in the tip
        reach = 21.0 * scale + 24.0 if arch else 20.0
        sx, sz = tx + ux * reach, tz + uz * reach
        px, pz = sx + ux * 30.0 - uz * 9.0, sz + uz * 30.0 + ux * 9.0
        if not (sea_at(tx + ux * 14.0 * scale, tz + uz * 14.0 * scale) and sea_at(sx, sz)):
            continue
        headlands.append((tx, tz))
        if arch:
            found.append(["rock_arch", ax, 0.0, az, math.atan2(-uz, ux), scale])
        found.append(["rock_stack", sx, 0.0, sz, frng.uniform(0, math.tau), frng.uniform(0.85, 1.15)])
        if sea_at(px, pz):
            found.append(["rock_stump", px, 0.0, pz, frng.uniform(0, math.tau), frng.uniform(0.8, 1.2)])
    # a few lone stacks where the sea has finished the job
    offshore = (H < -3.5) & _dilate(land, 11) & ~_dilate(land, 6) & clear & inner
    pick(offshore, 260.0, 7, lambda iz, ix: ["rock_stack" if frng.random() < 0.5 else "rock_stump",
                                              X[iz, ix], 0.0, Z[iz, ix],
                                              frng.uniform(0, math.tau), frng.uniform(0.8, 1.2)])
    return [[m, float(x), float(y), float(z), float(yaw), float(s), CLIFF_FEET.get(m, [])]
            for m, x, y, z, yaw, s in found]


CLIFF_FEATURES.extend(find_cliff_features())

# ------------------------------------------------------------ route data ---
route_pts = with_height(route)
n_route = len(route_pts)
n_checkpoints = max(8, int(round(route_len / 130.0)))
checkpoints = [int(round(i * n_route / n_checkpoints)) % n_route for i in range(n_checkpoints)]

# power line: a gently bent line of poles following the coast
poles = []
t = MIN_X + 120.0
while t < 2350.0:    # the line ends where the cliffs begin
    def line(v):
        return float(coast_z(v)) + 205.0 + 45.0 * math.sin(v / 210.0)
    px, pz = t, line(t)
    clear = min(math.hypot(px - qx, pz - qz) for qx, qz in PLACE_XZ) > PAD_RADIUS + 14.0
    one = np.array([[px]]), np.array([[pz]])
    if clear and float(road_distance(*one)[0, 0]) > ROAD_HALF_WIDTH + 6.0:
        yaw = math.atan2(1.0, line(t + 1.0) - pz)
        poles.append([round(px, 2), round(float(height_at(px, pz)[0]), 2), round(pz, 2), round(yaw, 3)])
    t += 46.0


# ----------------------------------------------------------------- tiles ---
def scatter(trng, count, x0, z0, height, dist, rocky, min_road, min_s, smin, smax, variants,
            sink=0.0, cluster=None, shore=False):
    """Random props inside one tile as rows of x, y, z, yaw, scale, variant."""
    if count <= 0:
        return np.zeros((0, 6), np.float32)
    if cluster is None:
        px = trng.uniform(x0, x0 + TILE, count)
        pz = trng.uniform(z0, z0 + TILE, count)
    else:
        px = np.clip(cluster[0] + trng.normal(0, 7.0, count), x0 + 1.0, x0 + TILE - 1.0)
        pz = np.clip(cluster[1] + trng.normal(0, 7.0, count), z0 + 1.0, z0 + TILE - 1.0)
    fx = (px - x0) / CELL + 1.0
    fz = (pz - z0) / CELL + 1.0
    ix, iz = np.floor(fx).astype(int), np.floor(fz).astype(int)
    tx, tz = fx - ix, fz - iz

    def bil(g):
        return ((g[iz, ix] * (1 - tx) + g[iz, ix + 1] * tx) * (1 - tz)
                + (g[iz + 1, ix] * (1 - tx) + g[iz + 1, ix + 1] * tx) * tz)
    gz, gx = np.gradient(height, CELL)
    hy = bil(height)
    # off the beach in the desert; on the rock coast anywhere dry that is not a cliff face
    ok = (bil(dist) > min_road) & (hy > 1.2) & (bil(np.hypot(gx, gz)) < 0.75)
    ok &= (pz - coast_z(px) > min_s) | (bil(rocky) > 0.6)
    if shore:   # boulders fallen from the cliffs: in the surf and at the foot of the rock
        ok = (hy > -1.2) & (hy < 4.5) & (bil(rocky) > 0.45)
    ok &= np.minimum(np.minimum(px - MIN_X, MAX_X - px), MAX_Z - pz) > 30.0
    for qx, qz in PLACE_XZ:
        ok &= (px - qx) ** 2 + (pz - qz) ** 2 > (PAD_RADIUS + 6.0) ** 2
    scale = trng.uniform(smin, smax, count)
    rows = np.stack([px, hy - sink * scale, pz, trng.uniform(0, math.tau, count), scale,
                     trng.integers(0, variants, count).astype(np.float64)], axis=1)
    return rows[ok].astype(np.float32)


def build_tile(tx, tz):
    x0, z0 = MIN_X + tx * TILE, MIN_Z + tz * TILE
    ax = np.arange(-1, TILE_CELLS + 2) * CELL     # one sample of margin on every side
    X, Z = np.meshgrid(x0 + ax, z0 + ax)
    h, road, dist, rocky, apron = terrain(X, Z)
    q = quantize(h)
    hs = q.astype(np.float64) / 65535.0 * H_RANGE + H_MIN
    trng = np.random.default_rng([SEED, tx, tz])

    cx, cz = x0 + TILE / 2, z0 + TILE / 2
    flat = 1.0 - smoothstep(330.0, 680.0, math.hypot(cx - SALT_FLATS[0], cz - SALT_FLATS[1]))
    high = smoothstep(1500.0, 2500.0, cz - float(coast_z(cx)))
    rk = float(rocky.mean())
    lush = (1.0 - 0.9 * flat) * (1.0 - 0.5 * high) * (1.0 - 0.35 * rk)
    rocks = [scatter(trng, 1, x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH + 9.0, 45.0, 0.7, 2.6, 4, 0.25)
             for _ in range(int(trng.poisson(4.0 * (1.0 - 0.8 * flat) * (1.0 + 2.5 * high) * (1.0 + 2.0 * rk))))]
    rock_rows = [r for r in rocks if len(r)]
    for seed_rock in list(rock_rows):
        rock_rows.append(scatter(trng, int(trng.integers(1, 5)), x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH + 5.0,
                                 30.0, 0.7, 2.6, 4, 0.25, cluster=(seed_rock[0, 0], seed_rock[0, 2])))
    rocks = np.vstack(rock_rows) if rock_rows else np.zeros((0, 6), np.float32)
    pebbles = scatter(trng, int(100 * (1.0 + high + rk)), x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH - 2.0, 6.0,
                      0.12, 0.38, 4, 0.2)
    boulders = scatter(trng, int(110 * rk), x0, z0, hs, dist, rocky, 0.0, 0.0, 1.2, 3.0, 4, 0.3,
                       shore=True)
    shrubs = scatter(trng, int(250 * lush), x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH - 1.0, 34.0, 0.8, 2.1, 3)

    # horizontal delta coding makes the smooth 16 bit heights compress well
    delta = np.diff(q.ravel().astype(np.int32), prepend=0).astype(np.uint16)
    has_water = bool(hs.min() < 0.6)
    gz, gx = np.gradient(hs, CELL)
    # tiles with rock faces get a finer mesh in the game
    has_cliffs = bool(((np.hypot(gx, gz) > 0.5) & (rocky > 0.04)).any())
    blob = b"".join([
        delta.tobytes(),
        # ground mask, three interleaved channels: road, rock-coast weight, bare rock
        (np.stack([road, rocky, apron], axis=-1) * 255).astype(np.uint8).tobytes(),
        struct.pack("<B4I", int(has_water) | (int(has_cliffs) << 1) | (int(rk > 0.5) << 2), len(rocks), len(pebbles), len(shrubs), len(boulders)),
        rocks.tobytes(), pebbles.tobytes(), shrubs.tobytes(), boulders.tobytes()])
    return blob, h, road[1:-1, 1:-1], rocks, rocky[1:-2:4, 1:-2:4]


overview = np.zeros((TILES_Z * 32, TILES_X * 32, 3), np.uint8)   # 8 m per pixel
blobs = []
h_lo, h_hi, n_rocks = 1e9, -1e9, 0
for tz in range(TILES_Z):
    for tx in range(TILES_X):
        blob, h, road, rocks, rk = build_tile(tx, tz)
        blobs.append((zlib.compress(blob, 9), len(blob)))
        h_lo, h_hi, n_rocks = min(h_lo, h.min()), max(h_hi, h.max()), n_rocks + len(rocks)
        hh, rr = h[1:-2:4, 1:-2:4], road[:-1:4, :-1:4]
        shade = np.clip(0.55 + (hh - h[0:-3:4, 1:-2:4]) * 0.20 + hh / 160.0, 0.25, 1.0)
        img = np.stack([shade * 226, shade * 196, shade * 142], axis=-1)
        slope = np.clip(np.abs(hh - h[0:-3:4, 1:-2:4]) / 8.0, 0.0, 1.0)[..., None]
        heath = (shade[..., None] * np.array([150, 160, 96])) * (1 - slope) + np.array([120, 112, 104]) * slope
        img = img * (1 - rk[..., None]) + heath * rk[..., None]
        img = img * (1.0 - 0.45 * rr[..., None]) + np.array([255, 236, 190]) * 0.45 * rr[..., None]
        sea = np.clip(-hh / 6.0, 0.0, 1.0)[..., None]
        img = np.where(hh[..., None] < 0.08, np.array([64, 196, 176]) * (1 - sea) + np.array([18, 92, 128]) * sea, img)
        overview[tz * 32:(tz + 1) * 32, tx * 32:(tx + 1) * 32] = img.astype(np.uint8)
    print(f"\rtiles: row {tz + 1}/{TILES_Z}", end="", flush=True)
print()

# pack: header, index (offset u64, packed u32, raw u32 per tile), blobs
os.makedirs(os.path.dirname(OUT), exist_ok=True)
header_size = 16 + len(blobs) * 16
with open(TILES, "wb") as f:
    f.write(struct.pack("<4s3I", b"TDRW", 6, TILES_X, TILES_Z))
    offset = header_size
    for data, raw in blobs:
        f.write(struct.pack("<QII", offset, len(data), raw))
        offset += len(data)
    for data, _raw in blobs:
        f.write(data)

world = {
    "min_x": MIN_X, "min_z": MIN_Z, "tiles_x": TILES_X, "tiles_z": TILES_Z,
    "tile_cells": TILE_CELLS, "cell": CELL, "h_min": H_MIN, "h_range": H_RANGE,
    "road_half_width": ROAD_HALF_WIDTH,
    "regions": [{"id": "desert_coast", "name": "DESERT COAST"}, {"id": "rock_coast", "name": "ROCK COAST"}],
    "route_length": round(float(route_len), 1),
    "route": route_pts,
    "checkpoints": checkpoints,
    "roads": [{"name": name, "length": round(float(length), 1),
               "points": [[round(float(x), 1), round(float(z), 1)] for x, z in pts[::4]]}
              for name, pts, length in roads],
    "poles": poles,
    "cliffs": [[m, round(x, 2), round(y, 2), round(z, 2), round(yaw, 3), round(s, 3)]
               for m, x, y, z, yaw, s, _feet in CLIFF_FEATURES],
    "places": [{"id": pid, "model": model, "name": name, "x": round(float(px), 2),
                "z": round(float(pz), 2), "y": round(float(stored(np.array(h0))), 2),
                "yaw": math.radians(yaw)}
               for (pid, model, name, _x, _s, yaw), (px, pz), h0 in zip(PLACE_DEFS, PLACE_XZ, PAD_LEVEL)],
}
with open(OUT, "w") as f:
    json.dump(world, f, separators=(",", ":"))

from PIL import Image
Image.fromarray(overview).save(OVERVIEW)

size_mb = os.path.getsize(TILES) / 1e6
print(f"world {TILES_X * TILE / 1000:.1f} x {TILES_Z * TILE / 1000:.1f} km, {len(blobs)} tiles, "
      f"{size_mb:.1f} MB, heights {h_lo:.1f} .. {h_hi:.1f} m")
print(f"race route {route_len:.0f} m / {n_checkpoints} checkpoints, "
      f"roads {sum(l for _n, _p, l in roads) / 1000:.1f} km, {len(PLACE_DEFS)} places, "
      f"{n_rocks} rocks, {len(poles)} poles")
print("rock formations:", ", ".join(f"{sum(1 for f in CLIFF_FEATURES if f[0] == m)} {m[5:]}"
                                    for m in ("rock_arch", "rock_stack", "rock_stump")))
for name, pts, _length in roads:   # sanity check: no road may dip into the sea or run down a cliff
    ys = np.array([p[1] for p in with_height(pts)])
    steep = np.abs(np.diff(ys)).max() / 2.0
    if ys.min() < 1.0 or steep > 0.45:
        print(f"WARNING {name}: lowest point {ys.min():.1f} m, steepest grade {steep * 100:.0f} %")
