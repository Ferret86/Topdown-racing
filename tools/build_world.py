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
MAP = os.path.join(ROOT, "docs", "island_map.png")
OVERVIEW = os.path.join(ROOT, "assets", "world", "overview.png")

CELL = 2.0                 # metres per height sample
TILE_CELLS = 128           # cells per tile side -> 256 m tiles
TILE = TILE_CELLS * CELL
TILES_X, TILES_Z = 128, 96  # 32768 m x 24576 m: one large island with sea all around
# The generator works in the coordinates of the first region built, the north coast
# (x east, z south, the race track around 0/0). The game wants its origin in the middle of
# the island, where float precision is best, so everything written out is shifted by OX/OZ.
OX, OZ = -1536.0, -10240.0
MIN_X, MIN_Z = -TILES_X * TILE / 2 - OX, -TILES_Z * TILE / 2 - OZ
MAX_X, MAX_Z = MIN_X + TILES_X * TILE, MIN_Z + TILES_Z * TILE
ICX, ICZ = -OX, -OZ                # centre of the island
# the hand-built north coast (desert coast, rock coast) covers this box
LEG_MIN_X, LEG_MAX_X, LEG_MIN_Z, LEG_MAX_Z = -2048.0, 5120.0, -768.0, 3328.0
H_UNIT = 1.0 / 128.0               # heights are stored in steps of this many metres
SEA_FLOOR = -16.0
PART_SIZE = 48 * 1024 * 1024       # the tile pack is split into files of at most this size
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
    w = smoothstep(2000.0, 3050.0, X + 360.0 * (fbm(X, Z, 520.0, 95, 2) - 0.5))
    if np.max(w) <= 0.0:
        return w
    # the heath ends a few kilometres inland and east of the cliffs
    wide = wide_warp(X, Z)
    return w * (1.0 - smoothstep(3000.0, 5200.0, Z - coast_z(X) + 0.5 * wide)) * (1.0 - smoothstep(5400.0, 6400.0, X + 0.3 * wide))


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



# ---------------------------------------------------------------- island ---
ISLE_A, ISLE_BN, ISLE_BS = 14000.0, 11300.0, 10500.0   # half axes: east-west, to the north, to the south
VOLCANO = (ICX - 9300.0, ICZ + 2200.0)


def G(x, z):
    """Game coordinates (origin in the middle of the island) -> generator coordinates."""
    return (x - OX, z - OZ)


def wide_warp(X, Z):
    """Bends region borders so none of them runs straight for long (metres)."""
    return 5200.0 * (fbm(X, Z, 7000.0, 237, 3) - 0.5) + 1500.0 * (fbm(X, Z, 2600.0, 231, 3) - 0.5)


BAYS = []     # bays cut into the coast: x, z, radius, metres the shoreline is pushed back


def isle_shore(X, Z):
    """Roughly metres inland from the island's west, south and east coast (negative at sea)."""
    S = Z - coast_z(X)
    free = smoothstep(800.0, 4000.0, S)        # the north coast is shaped by coast_z alone
    rho = np.hypot((X - ICX) / ISLE_A, (Z - ICZ) / np.where(Z < ICZ, ISLE_BN, ISLE_BS))
    rho = rho * (1.0 + free * (0.18 * (fbm(X, Z, 6500.0, 201, 3) - 0.5) + 0.07 * (fbm(X, Z, 1900.0, 203, 3) - 0.5)
                               + 0.012 * (fbm(X, Z, 450.0, 205, 3) - 0.5)))
    e = (1.0 - rho) * 12000.0
    for bx, bz, r, depth in BAYS:
        e = e - depth * np.exp(-((X - bx) ** 2 + (Z - bz) ** 2) / (r * r))
    return e


def south_coast(gx_):
    """Game z of the south coast at game x (before bays are cut)."""
    lo, hi = 4000.0, 13000.0
    for _ in range(30):
        mid = (lo + hi) / 2
        if float(isle_shore(np.array([[gx_ - OX]]), np.array([[mid - OZ]]))[0, 0]) > 0.0:
            lo = mid
        else:
            hi = mid
    return lo


# Planned settlements, in game coordinates. Those on the coast are placed a given distance
# inland from the real shoreline. `flat` levels the ground to build on, `urban` paints it
# as built-up land; rx/rz are the half sizes in metres.
_port, _sands, _iron_z, _air_z = south_coast(1000), south_coast(6000), south_coast(-5400), south_coast(-8400)
SITE_DEFS = [
    # id, name, x, z, rx, rz, flat, urban
    ("meridian", "MERIDIAN CITY", 500, _port - 3900, 2300, 1700, 1.0, 1.0),
    ("port_solenne", "PORT SOLENNE", 1000, _port - 1150, 1300, 800, 0.0, 1.0),
    ("golden_sands", "GOLDEN SANDS", 6000, _sands - 650, 2200, 450, 0.8, 0.7),
    ("ironhaven", "IRONHAVEN DOCKS", -5400, _iron_z - 900, 1500, 700, 1.0, 1.0),
    ("ironhaven_works", "IRONHAVEN INDUSTRIAL", -4300, _iron_z - 2450, 1500, 800, 1.0, 1.0),
    ("airport", "ISLAND AIRPORT", -8400, _air_z - 1500, 2300, 750, 1.0, 1.0),
    ("dusty_creek", "DUSTY CREEK", -6800, -5200, 780, 780, 1.0, 0.0),
    ("frostpine", "FROSTPINE", 5600, 2300, 380, 320, 0.9, 0.5),
]
SITES = [(sid, name) + G(x, z) + (rx, rz, flat, urban) for sid, name, x, z, rx, rz, flat, urban in SITE_DEFS]
# hills that are placed by hand: x, z, radius, height (the slope above Port Solenne)
HILLS = [G(1000, _port - 1900) + (1400.0, 190.0)]
BAYS += [G(1000, _port) + (900.0, 1500.0), G(-5200, _iron_z + 100) + (700.0, 700.0),
         G(-13200, -2500) + (1900.0, 2400.0)]


def inland_dist(X, Z):
    """Metres inland from the nearest coast of the island."""
    return np.minimum(Z - coast_z(X), isle_shore(X, Z))


def legacy_weight(X, Z, e):
    """1 where the hand-built north coast defines the land, 0 where the island does."""
    S = Z - coast_z(X)
    return (smoothstep(-2900.0, -2200.0, X) * (1.0 - smoothstep(5200.0, 5900.0, X))
            * (1.0 - smoothstep(2600.0, 3400.0, S)) * smoothstep(-900.0, -500.0, e))


SITE_FADE = {"dusty_creek": 2.4}     # the prairie stays flat far around the town


def site_weight(X, Z, site):
    sid, _name, sx, sz, rx, rz, _flat, _urban = site
    return 1.0 - smoothstep(0.75, SITE_FADE.get(sid, 1.25), np.hypot((X - sx) / rx, (Z - sz) / rz))


def island_height(X, Z, e, road_w):
    """Coarse shape of the island outside the north coast: lowlands, a mountain spine
    running east-west, a volcano in the west."""
    sea = SEA_FLOOR * np.clip(-e / 400.0, 0.0, 1.0) ** 0.8
    low = 5.0 * np.tanh(e / 160.0) + smoothstep(150.0, 1500.0, e) * (9.0 + 14.0 * fbm(X, Z, 1800.0, 211, 3))
    und = smoothstep(200.0, 900.0, e) * 9.0 * (fbm(X, Z, 420.0, 213, 3) - 0.5) * (1.0 - 0.75 * road_w)
    foot = 55.0 * fbm(X, Z, 2400.0, 215, 3) * smoothstep(1500.0, 4000.0, e)
    spine = ICZ + 800.0 + 1800.0 * np.sin((X - ICX) / 5200.0)
    ends = 1.0 - smoothstep(9500.0, 12500.0, np.abs(X - ICX))
    mm = np.exp(-((Z - spine) / 2300.0) ** 2) * ends * smoothstep(1500.0, 4500.0, e)
    mm = np.maximum(mm - 0.003, 0.0)
    land = low + und + foot
    if np.max(mm) > 0.0:
        ridge = 1.0 - np.abs(2.0 * fbm(X, Z, 3600.0, 221, 4) - 1.0)
        land = land + mm * (180.0 + 1250.0 * ridge ** 1.4 * (0.55 + 0.45 * mm)) \
            + mm * 40.0 * (fbm(X, Z, 260.0, 223, 3) - 0.5) * (1.0 - 0.8 * road_w)
    r = np.hypot(X - VOLCANO[0], Z - VOLCANO[1])
    if np.min(r) < 4400.0:
        land = land + 1050.0 * np.clip(1.0 - r / 4300.0, 0.0, 1.0) ** 1.7 - 190.0 * np.exp(-(r / 420.0) ** 2)
    for hx, hz, hr, hh in HILLS:
        land = land + hh * np.exp(-((X - hx) ** 2 + (Z - hz) ** 2) / (hr * hr)) * smoothstep(0.0, 300.0, e)
    return np.where(e > 0.0, land, sea)


def biomes(X, Z, h, e):
    """Ground cover of the island: grass, forest, snow, volcanic ash, built-up land (0..1 each).
    Where all are 0 the ground is the sand of the dry west and north."""
    S = Z - coast_z(X)
    wide = wide_warp(X, Z)
    # dry in the north-west and west, wet in the east
    north_dry = (1.0 - smoothstep(3200.0, 5600.0, S + 0.6 * wide)) * (1.0 - smoothstep(ICX + 4200.0, ICX + 7200.0, X + wide))
    west_dry = 1.0 - smoothstep(ICX - 7000.0, ICX - 3800.0, X + wide)
    ash = 1.0 - smoothstep(2600.0, 5200.0, np.hypot(X - VOLCANO[0], Z - VOLCANO[1]) + wide)
    dry = np.maximum(np.maximum(north_dry, west_dry), ash)
    grass = (1.0 - dry) * smoothstep(40.0, 170.0, e + 60.0 * (fbm(X, Z, 300.0, 235, 2) - 0.5))
    east = smoothstep(ICX + 1500.0, ICX + 4500.0, X + wide)
    forest = grass * np.maximum(east, smoothstep(110.0, 300.0, h)) * (1.0 - smoothstep(700.0, 950.0, h))
    snow = smoothstep(850.0, 1050.0, h + 150.0 * (fbm(X, Z, 500.0, 233, 2) - 0.5)) * (1.0 - 0.8 * ash)
    urban = np.zeros_like(h)
    for site in SITES:
        if abs(site[2] - X.mean()) < np.ptp(X) / 2 + site[4] * 1.3 and abs(site[3] - Z.mean()) < np.ptp(Z) / 2 + site[5] * 1.3:
            urban = np.maximum(urban, site_weight(X, Z, site) * site[7])
    urban = urban * (e > 0.0)
    if abs(DC_SITE[2] - X.mean()) < np.ptp(X) / 2 + 1000.0 and abs(DC_SITE[3] - Z.mean()) < np.ptp(Z) / 2 + 1000.0:
        forest = forest * (1.0 - 0.85 * site_weight(X, Z, DC_SITE))     # the town stands in a clearing
    return grass, forest, snow, ash * (e > 0.0), urban


def prairie(X, Z, e):
    """Red earth with dry grass: the inland of the dry west, south of the sand desert."""
    wide = wide_warp(X, Z)
    west = 1.0 - smoothstep(ICX - 7000.0, ICX - 3800.0, X + wide)
    south = smoothstep(2600.0, 4400.0, Z - coast_z(X) + 0.6 * wide)
    ash = 1.0 - smoothstep(2600.0, 5200.0, np.hypot(X - VOLCANO[0], Z - VOLCANO[1]) + wide)
    return west * south * (1.0 - ash) * smoothstep(40.0, 220.0, e)


# ------------------------------------------------------------------ towns ---
# Dusty Creek, the Texan prairie town the game starts in. Everything is laid out in the
# town's own frame: u along Main Street (towards Salt Flats Station), v across it, metres
# from the centre.
def _frame(sid, deg):
    cx, cz = next((s[2], s[3]) for s in SITES if s[0] == sid)
    c, sn = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    return (lambda u, v: (cx + u * c - v * sn, cz + u * sn + v * c)), (lambda du, dv: (du * c - dv * sn, du * sn + dv * c))


DC, DC_DIR = _frame("dusty_creek", -40.0)
DC_SITE = next(s for s in SITES if s[0] == "dusty_creek")
# name, half width, paved, control points (u, v). The highway, the streets round the
# courthouse square and North Street are paved; the rest is graded dirt. Streets with more
# than two control points are curves, so the blocks between them are not rectangles.
DC_STREETS = [
    ("MAIN STREET", 7.0, True, [(-640, 0), (640, 0)]),
    ("2ND STREET", 4.4, True, [(-67, -262), (-67, 250)]),
    ("3RD STREET", 4.4, True, [(67, -262), (67, 250)]),
    ("COURT STREET", 4.4, True, [(-210, 118), (210, 118)]),
    ("NORTH STREET", 4.4, True, [(-210, -100), (210, -100)]),
    ("1ST STREET", 3.5, False, [(-215, -255), (-210, -100), (-210, 0), (-207, 118), (-222, 262)]),
    ("4TH STREET", 3.5, False, [(214, -250), (210, -100), (210, 0), (213, 118), (203, 272)]),
    ("5TH STREET", 3.5, False, [(335, -205), (333, -60), (330, 0), (330, 120), (300, 190), (290, 300)]),
    ("WEST LANE", 3.5, False, [(-410, -170), (-402, -60), (-400, 0), (-395, 160), (-370, 290)]),
    ("ELM STREET", 3.5, False, [(-410, -170), (-300, -188), (-215, -192), (0, -196), (214, -190), (335, -205)]),
    ("PECAN STREET", 3.5, False, [(-395, 160), (-290, 196), (-210, 208), (-67, 216), (67, 213), (210, 204), (300, 190)]),
    ("OAK STREET", 3.5, False, [(-210, -100), (-305, -104), (-402, -60)]),
    ("COTTON STREET", 3.5, False, [(210, -100), (272, -104), (333, -60)]),
    ("WILLOW STREET", 3.5, False, [(-207, 118), (-305, 124), (-395, 160)]),
    ("SYCAMORE STREET", 3.5, False, [(213, 118), (272, 122), (330, 120)]),
    ("HACKBERRY STREET", 3.0, False, [(-300, -188), (-305, -104), (-303, -52)]),
    ("JUNIPER STREET", 3.0, False, [(-303, 52), (-305, 124), (-290, 196)]),
    ("BLUEBONNET STREET", 3.0, False, [(272, -192), (272, -104), (270, -52)]),
    ("SAGE STREET", 3.0, False, [(270, 56), (272, 122), (262, 197)]),
    ("CACTUS STREET", 3.5, False, [(-222, 262), (-130, 296), (12, 300), (120, 292), (203, 272)]),
    ("RIDGE ROAD", 3.5, False, [(-215, -255), (-100, -264), (0, -259), (110, -264), (214, -250)]),
    ("MESQUITE LANE", 3.0, False, [(-395, 160), (-470, 150), (-545, 112)]),
    ("ARROYO ROAD", 3.0, False, [(290, 300), (365, 335), (435, 300), (472, 222), (440, 150), (330, 120)]),
    ("SALVAGE ROAD", 3.0, False, [(-410, -170), (-470, -186), (-528, -180)]),
    ("LEASE ROAD", 3.0, False, [(0, 215), (12, 300), (20, 445)]),
    ("RANCH LANE", 3.0, False, [(335, -205), (368, -295), (420, -350), (440, -400)]),
]
STREET_ZONE = {"ARROYO ROAD": "trailer", "MESQUITE LANE": "outer", "LEASE ROAD": "outer", "RANCH LANE": "outer"}


def _street_line(ctrl):
    pts = [DC(u, v) for u, v in ctrl]
    if len(pts) > 2:
        return catmull_rom(pts, step=2.0, closed=False)[0]
    (x0, z0), (x1, z1) = pts
    n = int(math.hypot(x1 - x0, z1 - z0) // 2.0) + 1
    return np.stack([np.linspace(x0, x1, n), np.linspace(z0, z1, n)], axis=1)


STREETS = [(name, half, _street_line(ctrl), paved) for name, half, paved, ctrl in DC_STREETS]
_street_pts = lambda want: np.vstack([np.column_stack([pts, np.full(len(pts), half)])
                                      for _n, half, pts, paved in STREETS if paved == want])
STREET_PTS, DIRT_PTS = _street_pts(True), _street_pts(False)
GROUND = []     # painted ground of lots: (kind, quad, bounding box, winding); kind lawn, dirt or paved


def _street_edge(X, Z, table):
    """Distance to the edge of the nearest street in the table (negative on it), capped."""
    near = table[(table[:, 0] > X.min() - 12.0) & (table[:, 0] < X.max() + 12.0)
                 & (table[:, 1] > Z.min() - 12.0) & (table[:, 1] < Z.max() + 12.0)]
    best = np.full(X.size, 99.0)
    fx, fz = X.ravel(), Z.ravel()
    for k in range(0, len(near), 256):
        part = near[k:k + 256]
        d = np.sqrt((fx[:, None] - part[None, :, 0]) ** 2 + (fz[:, None] - part[None, :, 1]) ** 2) - part[None, :, 2]
        best = np.minimum(best, d.min(axis=1))
    return best.reshape(X.shape)


def ground_inside(X, Z, kind):
    """Signed distance into the nearest painted lot of a kind (positive inside, -99 far away)."""
    out = np.full(X.shape, -99.0)
    lo_x, hi_x, lo_z, hi_z = X.min() - 6.0, X.max() + 6.0, Z.min() - 6.0, Z.max() + 6.0
    for k, q, (x0, z0, x1, z1), sgn in GROUND:
        if k != kind or x1 < lo_x or x0 > hi_x or z1 < lo_z or z0 > hi_z:
            continue
        d = np.full(X.shape, 1e9)
        for i in range(4):
            a, b = q[i], q[(i + 1) % 4]
            ex, ez = b[0] - a[0], b[1] - a[1]
            d = np.minimum(d, sgn * (ex * (Z - a[1]) - ez * (X - a[0])) / max(math.hypot(ex, ez), 1e-6))
        out = np.maximum(out, d)
    return out


def asphalt(X, Z):
    """Paved ground as a distance field: 0.5 at the edge of the asphalt, rising to 1 four
    metres inside and falling to 0 four metres outside. Stored like this, the edge the
    shader cuts at 0.5 stays straight however the street lies on the grid."""
    return np.clip(0.5 + np.maximum(-_street_edge(X, Z, STREET_PTS), ground_inside(X, Z, "paved")) / 8.0, 0.0, 1.0)


def lawns(X, Z):
    return np.clip(ground_inside(X, Z, "lawn") / 1.5 + 0.5, 0.0, 1.0)


YARD_BLOB = {"pumpjack": 8.0, "windmill": 7.0, "water_tower": 9.0}


def yards(X, Z):
    """Bare, trodden earth: the dirt streets of a town, yards, drives and car parks (0..1)."""
    out = 0.95 * (1.0 - smoothstep(-0.5, 1.5, _street_edge(X, Z, DIRT_PTS)))
    out = np.maximum(out, 0.9 * np.clip(ground_inside(X, Z, "dirt") / 1.5 + 0.5, 0.0, 1.0))
    for row in TOWN_BUILDINGS:
        model, bx, bz = row[0], row[1], row[2]
        if model in YARD_BLOB and abs(bx - X.mean()) < np.ptp(X) / 2 + 30.0 and abs(bz - Z.mean()) < np.ptp(Z) / 2 + 30.0:
            r = YARD_BLOB[model]
            out = np.maximum(out, 0.85 * (1.0 - smoothstep(r * 0.55, r * 1.25, np.hypot(X - bx, Z - bz))))
    return out


def in_town(px, pz):
    """True where nothing may be scattered at random: the town plants its own yards."""
    return np.hypot((px - DC_SITE[2]) / DC_SITE[4], (pz - DC_SITE[3]) / DC_SITE[5]) < 0.92


# homes: model -> (width along the street, depth, weight in town, on the edge, in the trailer park)
HOMES = {
    "house_a": (10.0, 10.0, 3, 2, 0), "house_a2": (10.0, 10.0, 3, 2, 0), "house_a3": (10.0, 10.0, 2, 1, 0),
    "house_b": (8.5, 10.5, 1, 2, 0), "house_c": (10.0, 7.5, 2, 2, 2),
    "house_d": (23.5, 9.0, 2, 2, 0), "house_d2": (22.5, 9.0, 2, 1, 0), "house_d3": (21.5, 9.5, 2, 1, 0),
    "house_e": (6.5, 14.0, 3, 0, 1), "house_e2": (6.5, 13.5, 3, 0, 1), "house_e3": (7.0, 12.5, 2, 1, 2),
    "house_f": (12.0, 11.0, 2, 2, 0), "house_f2": (12.5, 11.5, 2, 2, 0), "house_f3": (11.5, 10.5, 2, 1, 0),
    "house_g": (9.5, 12.5, 1, 3, 0), "house_g2": (9.0, 11.0, 1, 2, 0),
    "house_h": (8.0, 8.5, 3, 1, 1), "house_h2": (16.0, 8.5, 2, 1, 0),
    "double_wide": (15.5, 10.0, 1, 2, 9), "trailer": (12.5, 6.5, 1, 1, 14), "trailer2": (12.5, 6.5, 1, 1, 14),
}
SIDE_PORT = ("house_d", "house_d2", "house_d3", "house_h2")      # carport or garage on the model's +X side
SHOPS = {"shop_saloon": (10, 14), "shop_bank": (12, 13), "shop_post": (10, 12), "shop_hardware": (13, 16),
         "shop_cafe": (8, 11), "shop_barber": (6, 10), "shop_pharmacy": (9, 13), "shop_cinema": (12, 18),
         "shop_hotel": (14, 14), "shop_sheriff": (9, 11), "shop_laundry": (9, 11), "shop_liquor": (8, 10),
         "shop_parts": (12, 12), "shop_dollar": (16, 14), "shop_bar": (12, 10), "shop_thrift": (8, 12),
         "shop_empty": (8, 12), "shop_empty2": (10, 13), "shop_market": (15, 15), "shop_office": (7, 11),
         "fire_station": (14, 14)}
VEHICLES = ["pickup", "pickup2", "pickup3", "sedan", "sedan2", "sedan3", "sedan4", "pickup", "pickup2"]


def _layout_dusty_creek():
    trng = np.random.default_rng(SEED + 31)
    out, lots, quads = [], [], []
    U = trng.uniform
    pick = lambda seq: seq[int(trng.integers(0, len(seq)))]

    def add(model, x, z, yaw, scale=1.0, sx=1.0):
        out.append([model, float(x), float(z), float(yaw), float(scale), float(sx)])

    def put(model, u, v, face=(0, 1), scale=1.0):
        x, z = DC(u, v)
        dx, dz = DC_DIR(*face)
        add(model, x, z, math.atan2(dx, dz), scale)

    def lot(pid, name, u, v, face):
        x, z = DC(u, v)
        dx, dz = DC_DIR(*face)
        lots.append((pid, "lot", name, (x, z), None, math.degrees(math.atan2(-dx, -dz))))

    # ---- parcels: convex quads that may not overlap each other or a street
    def inside(q, pts):
        pos, neg = np.ones(len(pts), bool), np.ones(len(pts), bool)
        for i in range(4):
            a, b = q[i], q[(i + 1) % 4]
            c = (b[0] - a[0]) * (pts[:, 1] - a[1]) - (b[1] - a[1]) * (pts[:, 0] - a[0])
            pos &= c >= 0.0
            neg &= c <= 0.0
        return pos | neg

    def grid(q, n=5):
        t = np.linspace(0.0, 1.0, n)
        a, c = np.meshgrid(t, t)
        a, c = a.ravel()[:, None], c.ravel()[:, None]
        front, back = q[0] + (q[1] - q[0]) * a, q[3] + (q[2] - q[3]) * a
        return front + (back - front) * c

    def winding(q):
        return np.sign(sum(q[i][0] * q[(i + 1) % 4][1] - q[(i + 1) % 4][0] * q[i][1] for i in range(4)))

    def clear(q, own=-1):
        cr = [(q[(i + 1) % 4][0] - q[i][0]) * (q[(i + 2) % 4][1] - q[(i + 1) % 4][1])
              - (q[(i + 1) % 4][1] - q[i][1]) * (q[(i + 2) % 4][0] - q[(i + 1) % 4][0]) for i in range(4)]
        if not (all(c > 0 for c in cr) or all(c < 0 for c in cr)):
            return False
        pts = grid(q)
        if not in_town(pts[:, 0], pts[:, 1]).all():
            return False
        for i, (_n, half, line, _p) in enumerate(STREETS):
            d = np.sqrt(((pts[:, None, :] - line[None, ::2, :]) ** 2).sum(axis=2)).min()
            if d < half + (0.8 if i == own else 2.0):
                return False
        c0, r0 = q.mean(axis=0), np.hypot(*(q - q.mean(axis=0)).T).max()
        for q2, c2, r2 in quads:
            if math.hypot(c0[0] - c2[0], c0[1] - c2[1]) < r0 + r2 and (inside(q2, pts).any() or inside(q, grid(q2, 4)).any()):
                return False
        return True

    def reserve(q, ground=None):
        q = np.asarray(q, dtype=np.float64)
        quads.append((q, q.mean(axis=0), np.hypot(*(q - q.mean(axis=0)).T).max()))
        if ground:
            paint(q, ground)
        return q

    def paint(q, kind):
        q = np.asarray(q, dtype=np.float64)
        GROUND.append((kind, q, (q[:, 0].min(), q[:, 1].min(), q[:, 0].max(), q[:, 1].max()), winding(q)))

    def rect(u0, v0, u1, v1):
        return np.array([DC(u0, v0), DC(u1, v0), DC(u1, v1), DC(u0, v1)])

    def fence(p0, p1, model, gap=None):
        """A fence between two points; panels are stretched to fit. `gap`: metres left open."""
        p0, p1 = np.asarray(p0, dtype=np.float64), np.asarray(p1, dtype=np.float64)
        length = math.hypot(*(p1 - p0))
        if length < 1.5:
            return
        panel = 12.0 if model == "fence" else 6.0
        d = (p1 - p0) / length
        n = max(1, round(length / panel))
        for i in range(n):
            t0, t1 = i * length / n, (i + 1) * length / n
            if gap and t0 < gap[1] and t1 > gap[0]:
                continue
            c = p0 + d * (t0 + t1) / 2
            add(model, c[0], c[1], math.atan2(-d[1], d[0]), 1.0, (length / n) / panel)

    def fence_uv(pts, model, closed=True, gap=None):
        w = [np.array(DC(u, v)) for u, v in pts]
        for i in range(len(w) if closed else len(w) - 1):
            fence(w[i], w[(i + 1) % len(w)], model, gap if i == 0 else None)

    def cars(u0, u1, v, face, chance=0.6, step=2.7, models=VEHICLES):
        for k in range(int(abs(u1 - u0) / step)):
            if trng.random() < chance:
                put(pick(models), u0 + (k + 0.5) * step * (1 if u1 > u0 else -1), v + U(-0.3, 0.3), face if trng.random() < 0.6 else (-face[0], -face[1]))

    def herd(u0, v0, u1, v1, n, models):
        for _ in range(n):
            a = U(0, math.tau)
            put(pick(models), U(u0 + 4, u1 - 4), U(v0 + 4, v1 - 4), (math.cos(a), math.sin(a)), U(0.9, 1.15))

    def scrub(u0, v0, u1, v1, n, models=("tree_mesquite", "p_bush2", "p_weeds", "tree_cactus", "p_tumbleweed", "tree_yucca")):
        for _ in range(n):
            a = U(0, math.tau)
            put(pick(models), U(u0, u1), U(v0, v1), (math.cos(a), math.sin(a)), U(0.8, 1.3))

    # ================= downtown: rows of storefronts on the highway and round the square
    order = list(SHOPS)
    trng.shuffle(order)
    state = {"i": 0}

    def row(o, along, length, face, back=30.0, spread=False):
        """Shops wall to wall from `o` along `along`; `face` is the way they look."""
        s, misses = 0.0, 0
        while misses < len(order):
            model = order[state["i"] % len(order)]
            state["i"] += 1
            w, d = SHOPS[model]
            if s + w > length:
                misses += 1
                continue
            misses = 0
            c = s + w / 2
            put(model, o[0] + along[0] * c - face[0] * d / 2, o[1] + along[1] * c - face[1] * d / 2, face)
            # behind the shop: bins, crates, a parked car now and then
            bu, bv = o[0] + along[0] * c - face[0] * (d + 2.0), o[1] + along[1] * c - face[1] * (d + 2.0)
            if trng.random() < 0.6:
                put(pick(["dumpster", "p_pallets", "p_drums", "p_tires", "p_ac", "p_trash2"]), bu + along[0] * U(-2, 2), bv + along[1] * U(-2, 2), along)
            if trng.random() < 0.4:
                put(pick(VEHICLES), bu - face[0] * 5.0 + along[0] * U(-1, 1), bv - face[1] * 5.0 + along[1] * U(-1, 1), along)
            # on the pavement in front
            fu, fv = o[0] + along[0] * c + face[0] * 1.2, o[1] + along[1] * c + face[1] * 1.2
            if trng.random() < 0.55:
                put(pick(["p_bench", "p_planter", "p_trash", "p_newsbox", "p_planter", "p_hydrant"]),
                    fu + along[0] * U(-w / 3, w / 3) + face[0] * 1.2, fv + along[1] * U(-w / 3, w / 3) + face[1] * 1.2,
                    (-face[0], -face[1]))
            s += w + (U(3.0, 9.0) if spread else 0.0 if trng.random() < 0.8 else 1.4)
        e = (o[0] + along[0] * length, o[1] + along[1] * length)
        b0, b1 = (o[0] - face[0] * back, o[1] - face[1] * back), (e[0] - face[0] * back, e[1] - face[1] * back)
        reserve([DC(*o), DC(*e), DC(*b1), DC(*b0)], "dirt")

    F1 = 10.4       # facade line from the centre of the highway
    F2 = 7.8        # ... of a paved side street
    for u0, u1 in ((-150, -75), (-59, 59), (75, 150)):
        row((u0, -F1), (1, 0), u1 - u0, (0, 1))
    for u0, u1 in ((-150, -75), (75, 150)):
        row((u0, F1), (1, 0), u1 - u0, (0, -1), back=20.0)
    row((-67 - F2, 34), (0, 1), 76, (1, 0))               # west side of the square
    row((67 + F2, 34), (0, 1), 76, (-1, 0))               # east side
    row((-59, 118 + F2), (1, 0), 118, (0, -1))            # south side, on Court Street

    # the courthouse square
    reserve(rect(-61, 8.5, 61, 112.5), "lawn")
    put("courthouse", 0, 64, (0, -1))
    paint(rect(-3.5, 9, 3.5, 50), "dirt")
    put("flagpole", -13, 30)
    put("monument", 13, 30)
    put("gazebo", -38, 86)
    for u in range(-52, 53, 26):
        for v in (15, 106):
            put("tree_oak0", u + U(-2, 2), v + U(-1, 1), (1, 0), U(1.0, 1.4))
    for v in range(36, 100, 22):
        for u in (-54, 54):
            put("tree_oak0", u + U(-1, 1), v + U(-2, 2), (1, 0), U(1.0, 1.4))
    for u, v, f in ((-8, 22, (1, 0)), (8, 22, (-1, 0)), (-30, 80, (1, 0)), (-38, 76, (0, 1)), (30, 40, (0, -1)), (36, 92, (-1, 0))):
        put("p_bench", u, v, f)
    for u, v in ((-20, 46), (20, 46), (-26, 100), (26, 100), (40, 70)):
        put("p_flowers", u, v, (0, -1))
    put("p_picnic", 34, 84)
    put("p_picnic", 42, 90, (1, 0.4))
    # street furniture of the core
    for u in range(-140, 141, 28):
        if abs(abs(u) - 67) > 9:
            put("street_lamp", u, -7.7, (0, 1))
            put("street_lamp", u + 14, 7.7, (0, -1))
    for u in (-78, 78):
        put("p_crosswalk", u, 0, (1, 0))
    for u, half in ((-67, 4.4), (67, 4.4), (-210, 3.5), (210, 3.5), (330, 3.5), (-400, 3.5)):
        put("stop_sign", u - half - 1.3, -9.2, (0, -1))
        put("stop_sign", u + half + 1.3, 9.2, (0, 1))
    for u0, u1, v, f in ((-140, -76, -5.9, (1, 0)), (-58, 58, -5.9, (1, 0)), (76, 140, -5.9, (1, 0)),
                         (-140, -76, 5.9, (-1, 0)), (76, 140, 5.9, (-1, 0))):
        for k in range(int((u1 - u0) / 6.5)):
            if trng.random() < 0.3:
                put(pick(VEHICLES), u0 + (k + 0.5) * 6.5, v, f)
    put("police_car", -63.0, 40, (0, 1))
    for u in range(-195, 196, 46):                     # power line along North Street and Court Street
        put("power_pole", u, -100 - 6.4, (0, 1))
        put("power_pole", u + 20, 118 + 6.4, (0, 1))
    for u in list(range(-620, -160, 52)) + list(range(180, 630, 52)):   # ... and along the highway
        put("power_pole", u, -9.6, (0, 1))

    # ================= the highway strip west of the core
    reserve(rect(-393, -8.5, -332, -46), "dirt")
    row((-328, -F1), (1, 0), 108, (0, 1), back=26.0, spread=True)
    put("garage", -362, -21)
    lot("dc_garage", "DUSTY CREEK GARAGE", -343, -15.0, (0, 1))
    for u in (-388, -382, -376):
        put("wreck", u, -34 + U(-2, 2), (U(-1, 1), 1))
    put("p_tires", -350, -30)
    put("p_drums", -371, -30)
    reserve(rect(-507, -8.5, -407, -54), "paved")
    put("motel", -458, -40)
    put("p_parking", -462, -27)
    put("p_parking", -445, -27)
    cars(-470, -438, -27, (0, 1), 0.55)
    scrub(-505, -52, -410, -46, 6, ("tree_yucca", "p_bush", "tree_cactus"))
    put("billboard", -600, -26, (-1, 0.25))
    reserve(rect(-393, 8.5, -294, 46), "dirt")
    reserve(rect(-276, 8.5, -217, 40), "dirt")
    row((-292, F1), (1, 0), 14, (0, -1), back=24.0)
    put("shop_dollar", -352, F1 + 7, (0, -1))
    paint(rect(-338, 9, -296, 34), "paved")
    put("p_parking", -318, 14, (0, -1))
    put("p_parking", -318, 28, (0, -1))
    cars(-326, -310, 14, (0, 1), 0.6)
    cars(-326, -310, 28, (0, 1), 0.4)
    put("store", -262, 14.6, (0, -1))
    lot("dc_store", "GENERAL STORE", -238, 15.5, (0, -1))
    put("pickup2", -278, 14, (0, 1))
    put("dumpster", -364, 36, (1, 0))
    reserve(rect(-482, 8.5, -407, 52), "paved")
    put("gas_station", -445, 27, (0, -1))
    put("pickup3", -448, 17.5, (1, 0))
    put("p_trash", -438, 30)
    put("propane", -470, 40, (0, 1))
    reserve(rect(-592, 8.5, -498, 52), "dirt")
    put("shop_bar", -545, F1 + 5, (0, -1))
    cars(-585, -556, 30, (0, 1), 0.7, 3.0, ["pickup", "pickup2", "pickup3"])
    cars(-532, -505, 16, (0, 1), 0.6, 3.0, ["pickup", "pickup2", "pickup3", "sedan4"])
    put("p_drums", -552, 28)
    put("dumpster", -538, 30, (1, 0))

    # ================= ... and east of it
    reserve(rect(215, -8.5, 325, -46), "dirt")
    put("feed_store", 246, -22.5)
    lot("dc_feed", "FEED & SUPPLY", 270, -15.0, (0, 1))
    put("pickup", 238, -11.8, (1, 0))
    put("hay_stack", 228, -36, (1, 0))
    put("hay_bale", 233, -40, (0.3, 1))
    put("p_pallets", 258, -34)
    put("stock_trailer", 290, -34, (1, 0.1))
    put("shop_market", 303, -F1 - 7.5, (0, 1))
    reserve(rect(385, -8.5, 500, -72), "dirt")
    row((338, -F1), (1, 0), 44, (0, 1), back=26.0, spread=True)
    for k in range(12):
        put(pick(["p_pallets", "p_drums", "p_tires", "hay_bale", "p_weeds", "p_tumbleweed", "water_tank"]), U(390, 496), U(-70, -56), (U(-1, 1), 1))
    put("grain_elevator", 440, -42)
    put("flatbed", 405, -22, (1, 0))
    put("pickup3", 470, -18, (0.3, 1))
    put("tractor", 398, -50, (1, 0.3))
    reserve(rect(215, 8.5, 325, 50), "dirt")
    put("diner", 262, 23, (0, -1))
    lot("dc_diner", "CREEK DINER", 232, 15.5, (0, -1))
    paint(rect(246, 9, 296, 18.5), "paved")
    put("p_parking", 271, 13.5, (0, -1))
    cars(263, 290, 13.5, (0, 1), 0.6)
    put("dumpster", 272, 32, (1, 0))
    put("bbq", 310, 26, (0, -1))
    put("pickup2", 318, 38, (1, 0))
    reserve(rect(338, 8.5, 412, 82), "lawn")
    put("church", 372, 36, (0, -1))
    for k, (u, v) in enumerate(((352, 62), (366, 62), (380, 62), (394, 62), (352, 73), (366, 73), (380, 73), (394, 73))):
        put("graves", u, v - 4, (0, -1) if k % 2 else (0, 1))
    fence_uv([(344, 52), (404, 52), (404, 80), (344, 80)], "fence_iron", gap=(26.0, 32.0))
    put("tree_oak0", 348, 20, (1, 0), 1.2)
    put("tree_oak1", 398, 24, (1, 0), 1.1)
    paint(rect(382, 9, 410, 20), "paved")
    put("p_parking", 396, 14.5, (0, -1))
    cars(384, 408, 14.5, (0, 1), 0.5)
    reserve(rect(420, 8.5, 565, 76), "dirt")
    row((568, F1), (1, 0), 40, (0, -1), back=24.0, spread=True)
    for k in range(10):
        put(pick(["p_pallets", "p_drums", "p_weeds", "p_tumbleweed", "p_tires", "stock_trailer"]), U(424, 560), U(64, 74), (U(-1, 1), 1))
    put("gin", 478, 42, (0, -1))
    lot("dc_gin", "COTTON GIN", 436, 16.0, (0, -1))
    for k in range(7):
        put("cotton_module" if k % 3 else "cotton_module2", 515 + k * 6.0, 28 + U(-1.5, 1.5), (0.05, 1))
    for k in range(4):
        put("cotton_module", 520 + k * 6.0, 58 + U(-1.5, 1.5), (0.05, 1))
    put("flatbed", 455, 66, (1, 0))
    put("tractor", 500, 68, (-1, 0.3))
    put("billboard", 612, 26, (1, -0.25))

    # ================= school and football field, north of North Street
    reserve(rect(-61, -105.5, 61, -187), "lawn")
    put("school", -8, -142)
    lot("dc_school", "DUSTY CREEK SCHOOL", 46, -118, (0, 1))
    paint(rect(-58, -108, -26, -128), "paved")
    put("p_parking", -42, -112.5)
    put("p_parking", -42, -123.5)
    cars(-50, -34, -112.5, (0, 1), 0.5)
    put("school_bus", -20, -114, (1, 0))
    put("school_bus", -52, -140, (0, 1))
    paint(rect(-58, -160, -34, -182), "paved")
    put("basketball", -46, -161, (0, -1))
    put("basketball", -46, -181, (0, 1))
    put("p_swing", 40, -168)
    put("p_swing", 50, -160, (1, 0))
    put("p_bench", 34, -160, (1, 0))
    for u in (-24, -10, 6):
        put("tree_oak0", u, -176 + U(-3, 3), (1, 0), U(0.9, 1.3))
    reserve(rect(-203, -105.5, -73, -187.5), "lawn")
    put("p_field_lines", -138, -146)
    put("bleachers", -138, -117.5, (0, -1))
    put("bleachers", -138, -174.5, (0, 1))
    for u in (-196, -80):
        put("light_mast", u, -116, (0, -1))
        put("light_mast", u, -176, (0, 1))
    put("goal_post", -138 - 53, -146, (1, 0))
    put("goal_post", -138 + 53, -146, (-1, 0))
    put("scoreboard", -78, -128, (-1, 0))
    fence_uv([(-202, -107), (-74, -107), (-74, -186), (-202, -186)], "fence_chain", gap=(60.0, 68.0))
    reserve(rect(110, -128, 150, -172), "dirt")
    put("water_tower", 130, -150)
    fence_uv([(118, -138), (142, -138), (142, -162), (118, -162)], "fence_chain", gap=(9.0, 15.0))

    # ================= the edge of town
    # Miller ranch at the end of Ranch Lane
    reserve(rect(372, -408, 612, -470), "dirt")
    reserve(rect(470, -392, 612, -258))
    put("barn", 486, -436, (-1, 0))
    put("house_g", 396, -436, (1, 0))
    lot("dc_farm", "MILLER RANCH", 440, -430, (0, 1))
    lane = STREETS[-1][2]
    gi = len(lane) - 26
    add("ranch_gate", lane[gi][0], lane[gi][1], math.atan2(lane[gi + 1][0] - lane[gi][0], lane[gi + 1][1] - lane[gi][1]))
    fence_uv([(478, -388), (604, -388), (604, -264), (478, -264)], "fence", gap=(118.0, 126.0))
    put("windmill", 530, -330)
    put("trough", 536, -322)
    herd(480, -386, 602, -266, 12, ["p_cow", "p_cow", "p_cow2", "p_cow3", "p_longhorn"])
    put("pickup", 425, -416, (-0.3, 1))
    put("tractor", 466, -452, (1, 0.2))
    put("stock_trailer", 520, -440, (1, 0))
    put("hay_stack", 508, -452, (1, 0))
    put("hay_stack", 514, -452, (1, 0))
    for k in range(4):
        put("hay_bale", 540 + k * 2.4, -455 + U(-1, 1), (U(-0.2, 0.2), 1))
    put("propane", 384, -428, (1, 0))
    put("water_tank", 404, -452)
    put("tree_oak1", 380, -446, (1, 0), 1.3)
    put("tree_mesquite", 410, -418, (1, 0), 1.2)
    # salvage yard
    reserve(rect(-545, -192, -425, -282), "dirt")
    put("trailer2", -520, -205, (0, 1))
    lot("dc_salvage", "CREEK SALVAGE", -470, -203, (0, 1))
    for r in range(4):
        for k in range(11):
            if trng.random() < 0.72:
                put(pick(["wreck", "wreck", "wreck", "sedan4", "p_tires"]), -538 + k * 9.6 + U(-1, 1), -226 - r * 13.0 + U(-1.5, 1.5),
                    (U(-0.3, 0.3), 1 if r % 2 else -1))
    put("p_drums", -500, -208)
    put("p_pallets", -492, -212)
    put("flatbed", -440, -208, (1, 0.1))
    fence_uv([(-544, -194), (-426, -194), (-426, -281), (-544, -281)], "fence_wood", gap=(64.0, 84.0))
    # rodeo ground
    reserve(rect(-400, 296, -262, 392), "dirt")
    ring = [(-382, 318), (-374, 308), (-304, 308), (-296, 318), (-296, 350), (-304, 360), (-374, 360), (-382, 350)]
    fence_uv(ring, "fence_pipe")
    put("rodeo_chutes", -339, 363.5, (0, -1))
    put("bleachers", -339, 300.5, (0, 1))
    herd(-378, 312, -300, 356, 3, ["p_longhorn", "p_horse", "p_horse2"])
    cars(-290, -268, 318, (0, 1), 0.7, 3.2, ["pickup", "pickup2", "pickup3"])
    cars(-290, -268, 340, (0, 1), 0.5, 3.2, ["pickup", "pickup3", "stock_trailer"])
    put("stock_trailer", -390, 378, (1, 0))
    put("trough", -372, 372)
    put("light_mast", -386, 304, (0.7, 0.7))
    put("light_mast", -292, 364, (-0.7, -0.7))
    # longhorn pasture on Mesquite Lane
    reserve(rect(-565, 172, -432, 300))
    fence_uv([(-562, 175), (-435, 175), (-435, 297), (-562, 297)], "fence", gap=(30.0, 40.0))
    put("windmill", -500, 240, (1, 0))
    put("trough", -492, 247)
    herd(-560, 177, -437, 295, 14, ["p_longhorn", "p_longhorn", "p_cow", "p_cow3", "p_horse"])
    put("hay_bale", -520, 200, (1, 0.3))
    put("hay_bale", -470, 270, (0.2, 1))
    scrub(-560, 180, -440, 292, 7, ("tree_mesquite", "p_bush2", "tree_cactus"))
    # oil lease south of town
    reserve(rect(-150, 345, 190, 480))
    for u, v in ((-110, 372), (-34, 410), (64, 378), (150, 420), (26, 462)):
        a = U(0, math.tau)
        put("pumpjack", u, v, (math.cos(a), math.sin(a)))
        paint(rect(u - 7, v - 7, u + 7, v + 7), "dirt")
    for k in range(3):
        put("water_tank", 34 + k * 3.4, 404)
    paint(rect(28, 396, 48, 412), "dirt")
    put("pickup3", 30, 420, (1, 0.2))
    scrub(-145, 350, 185, 476, 22)
    put("windmill", 525, -150, (0, 1))

    # ================= homes: parcels of every size and shape along all streets
    def fill(q, zone):
        A, B, C, D = q
        F, dl, dr = math.hypot(*(B - A)), math.hypot(*(D - A)), math.hypot(*(C - B))
        dep = min(dl, dr)
        tdir = (B - A) / F
        ndir = (D - A) / dl + (C - B) / dr
        ndir /= math.hypot(*ndir)
        yaw0 = math.atan2(-ndir[0], -ndir[1])

        def loc(x, y):
            a = x / F
            front, back = A + (B - A) * a, D + (C - D) * a
            return front + (back - front) * (y / (dl + (dr - dl) * a))

        taken = []

        def place(model, x, y, r, yaw=None, scale=1.0):
            if x < r or x > F - r or y < r or y > dep - r or any(math.hypot(x - tx, y - ty) < r + tr for tx, ty, tr in taken):
                return False
            taken.append((x, y, r))
            p = loc(x, y)
            add(model, p[0], p[1], U(0, math.tau) if yaw is None else yaw, scale)
            return True

        dry = ["tree_mesquite", "tree_mesquite", "tree_yucca", "tree_cactus", "p_bush2", "p_weeds", "tree_oak1"]
        # --- a vacant lot now and then
        names = [m for m, (w, d, *_z) in HOMES.items() if w <= F - 2.5 and d <= dep - 5.0]
        if trng.random() < (0.16 if zone == "outer" else 0.09) or not names:
            for _ in range(int(F * dep / 90.0) + 2):
                place(pick(["p_weeds", "p_weeds", "p_tumbleweed", "p_bush2", "tree_cactus", "tree_mesquite", "tree_yucca"]),
                      U(1, F - 1), U(1, dep - 1), 0.8, scale=U(0.8, 1.3))
            k = trng.random()
            if k < 0.3:
                place(pick(["wreck", "p_tires", "p_pallets", "p_drums", "boat"]), U(3, F - 3), U(4, dep - 4), 2.5)
            elif k < 0.45:
                p = loc(F / 2, -0.8)
                add("p_sign_sale", p[0], p[1], yaw0)
            elif k < 0.55 and F > 12 and dep > 14:      # the slab of a house that is gone
                x0, y0 = U(2, F - 10), U(4, dep - 10)
                paint([loc(x0, y0), loc(x0 + 8, y0), loc(x0 + 8, y0 + 6), loc(x0, y0 + 6)], "paved")
            return
        zi = {"inner": 2, "outer": 3, "trailer": 4}[zone]
        wts = np.array([HOMES[m][zi] + 0.05 for m in names], dtype=np.float64)
        model = names[int(trng.choice(len(names), p=wts / wts.sum()))]
        w, d = HOMES[model][:2]
        turned = model.startswith("trailer") and trng.random() < (0.6 if zone == "trailer" else 0.2) and F >= 9.5 and dep >= 20
        if turned:
            w, d = 6.5, 12.5
        big = F > 30 and dep > 34
        setback = U(4.0, max(4.5, min(dep - d - 3.0, 22.0 if big else 11.0)))
        yaw = yaw0 + U(-0.05, 0.05) + (U(-0.25, 0.25) if big else 0.0)
        hyaw = yaw + (math.pi / 2 if turned else 0.0)
        side = 1 if trng.random() < 0.5 else -1
        if model in SIDE_PORT:      # the drive leads to the carport
            side = 1 if math.cos(yaw) * tdir[0] - math.sin(yaw) * tdir[1] > 0 else -1
            hx = F / 2 + side * max(0.0, (F - w) / 2 - 1.0)
            xd = hx + side * (w / 2 - 2.3)
        else:
            room = F - w - 5.5
            hx = (F - side * 4.5) / 2 + (U(-room, room) / 2 if room > 0 else 0.0)
            xd = (F - 2.4) if side > 0 else 2.4
            if room < -3.0:
                xd = None           # no room for a drive beside the house
        hy = setback + d / 2
        p = loc(hx, hy)
        add(model, p[0], p[1], hyaw)
        taken.append((hx, hy, max(w, d) * 0.5))
        # --- ground of the lot
        k = trng.random()
        cover = {"inner": ("lawn" if k < 0.42 else "dirt" if k < 0.72 else None),
                 "outer": ("lawn" if k < 0.12 else "dirt" if k < 0.4 else None),
                 "trailer": ("dirt" if k < 0.7 else None)}[zone]
        if cover:
            paint(q, cover)
        green = cover == "lawn"
        # --- drive, with something parked on it
        if xd is not None:
            ylen = setback + d * 0.7
            paint([loc(xd - 1.6, -3.0), loc(xd + 1.6, -3.0), loc(xd + 1.6, ylen), loc(xd - 1.6, ylen)],
                  "paved" if trng.random() < 0.07 and zone == "inner" else "dirt")
            if trng.random() < 0.62:
                place(pick(VEHICLES), xd, U(3.0, max(3.2, ylen - 3.0)), 2.3, yaw0 + (0 if trng.random() < 0.6 else math.pi) + U(-0.06, 0.06))
            elif trng.random() < 0.12 and model not in SIDE_PORT:
                place("carport", xd, max(3.5, ylen - 3.0), 2.6, yaw0)
            p = loc(xd - side * 2.4, -1.0)
            add("p_mailbox", p[0], p[1], yaw0)
            if trng.random() < 0.45:
                p = loc(xd + side * 0.3, -0.6)
                add(pick(["p_trash", "p_trash2"]), p[0], p[1], yaw0)
        # --- fence round the lot, or part of it
        k = trng.random()
        kind = {"inner": ("fence_chain" if k < 0.2 else "fence_picket" if k < 0.36 else "fence_wood" if k < 0.54 else None),
                "outer": ("fence" if k < 0.4 else "fence_pipe" if k < 0.5 else "fence_chain" if k < 0.58 else None),
                "trailer": ("fence_chain" if k < 0.35 else None)}[zone]
        if kind and F > 9 and dep > 12:
            e = 0.3
            gap = (xd - 2.2, xd + 2.2) if xd is not None else (F / 2 - 1.0, F / 2 + 1.0)
            dL, dR = dl - e, dr - e
            if kind == "fence_wood":            # only the back yard
                y0 = min(hy + 1.0, dep - 4.0)
                fence(loc(e, y0), loc(e, dL), kind)
                fence(loc(F - e, y0), loc(F - e, dR), kind)
                fence(loc(e, dL), loc(F - e, dR), kind)
            elif kind == "fence_picket":        # only the front yard
                y1 = min(hy, dep - 2.0)
                fence(loc(e, e), loc(F - e, e), kind, (gap[0] - e, gap[1] - e))
                fence(loc(e, e), loc(e, y1), kind)
                fence(loc(F - e, e), loc(F - e, y1), kind)
            else:
                fence(loc(e, e), loc(F - e, e), kind, (gap[0] - e, gap[1] - e))
                fence(loc(e, e), loc(e, dL), kind)
                fence(loc(F - e, e), loc(F - e, dR), kind)
                fence(loc(e, dL), loc(F - e, dR), kind)
        # --- the front of the house
        if green or trng.random() < 0.3:
            for sx in (-1, 1):
                if trng.random() < 0.6 and not turned:
                    place("p_bush", hx + sx * w * 0.3, setback - 1.3, 0.7, scale=U(0.7, 1.1))
            if trng.random() < 0.3 and not turned:
                place("p_flowers", hx + U(-1, 1), setback - 2.6, 1.0, yaw0)
        # --- the yard behind and beside it
        yard = {"inner": [("shed_a", 2.6), ("shed_b", 2.0), ("shed_c", 3.0), ("propane", 1.5), ("p_swing", 2.0), ("pool", 2.8),
                          ("p_clothesline", 2.7), ("p_doghouse", 0.8), ("p_grill", 1.2), ("p_picnic", 1.3), ("p_lawn_chairs", 1.0),
                          ("p_tires", 1.0), ("wreck", 2.8), ("boat", 3.0), ("rv", 3.4), ("basketball", 0.9), ("p_bike", 0.6),
                          ("p_ac", 0.7), ("shed_a", 2.6), ("p_clothesline", 2.7), ("propane", 1.5)],
                "outer": [("shed_c", 3.0), ("shed_a", 2.6), ("propane", 1.5), ("water_tank", 1.6), ("tractor", 2.4), ("hay_stack", 2.2),
                          ("hay_bale", 1.2), ("stock_trailer", 3.1), ("p_horse", 1.3), ("p_horse2", 1.3), ("p_cow", 1.3), ("trough", 1.5),
                          ("wreck", 2.8), ("p_tires", 1.0), ("p_drums", 0.9), ("p_pallets", 1.2), ("rv", 3.4), ("p_clothesline", 2.7),
                          ("flatbed", 3.6), ("p_doghouse", 0.8)],
                "trailer": [("propane", 1.5), ("p_tires", 1.0), ("wreck", 2.8), ("p_lawn_chairs", 1.0), ("p_grill", 1.2), ("shed_b", 2.0),
                            ("p_clothesline", 2.7), ("p_doghouse", 0.8), ("p_drums", 0.9), ("p_bike", 0.6), ("p_pallets", 1.2), ("boat", 3.0)]}[zone]
        for _ in range(int(trng.poisson(min(6.0, F * dep / 260.0 + 0.8)))):
            m, r = pick(yard)
            for _try in range(4):
                if place(m, U(r + 0.8, max(r + 0.9, F - r - 0.8)), U(min(hy, dep - r - 1), max(hy + 0.1, dep - r - 0.8)), r):
                    break
        for _ in range(int(trng.poisson(min(5.0, F * dep / 380.0 + 0.5)))):
            m = pick(["tree_oak0", "tree_oak0", "tree_oak1", "p_bush", "tree_mesquite"]) if green else pick(dry)
            place(m, U(1.5, F - 1.5), U(1.5, dep - 1.5), 1.6 if m.startswith("tree") else 0.8, scale=U(0.8, 1.35))

    for si, (name, half, line, paved) in enumerate(STREETS):
        seg = np.hypot(*np.diff(line, axis=0).T)
        cum = np.concatenate([[0.0], np.cumsum(seg)])
        length = cum[-1]
        verge = 3.0 if paved else 2.2

        def at(s):
            i = int(np.clip(np.searchsorted(cum, s) - 1, 0, len(line) - 2))
            t = (line[min(i + 2, len(line) - 1)] - line[max(i - 1, 0)])
            return line[i] + (line[i + 1] - line[i]) * ((s - cum[i]) / max(seg[i], 1e-6)), t / math.hypot(*t)

        for side in (-1, 1):
            s = 5.0 + U(0, 8)
            while s < length - 12.0:
                p0, t0 = at(s)
                du, dv = p0[0] - DC_SITE[2], p0[1] - DC_SITE[3]
                zone = STREET_ZONE.get(name, "outer" if math.hypot(du, dv) > 470.0 else "inner")
                k = trng.random()
                if zone == "trailer":
                    front, deep = U(9.5, 17.0), U(20.0, 30.0)
                elif zone == "outer":
                    front, deep = U(26.0, 62.0), U(36.0, 80.0)
                else:
                    front = U(10.0, 14.5) if k < 0.28 else U(15.0, 24.0) if k < 0.78 else U(25.0, 40.0)
                    deep = U(22.0, 48.0)
                if s + front > length - 3.0:
                    break
                p1, t1 = at(s + front)
                n0, n1 = side * np.array([-t0[1], t0[0]]), side * np.array([-t1[1], t1[0]])
                done = False
                for shrink in (1.0, 0.72, 0.5):
                    a, b = p0 + n0 * (half + verge), p1 + n1 * (half + verge)
                    q = np.array([a, b, b + n1 * deep * U(0.78, 1.22) * shrink, a + n0 * deep * U(0.78, 1.22) * shrink])
                    if min(math.hypot(*(q[3] - q[0])), math.hypot(*(q[2] - q[1]))) > 11.0 and clear(q, si):
                        reserve(q)
                        fill(q, zone)
                        done = True
                        break
                s += (front + (0.0 if trng.random() < 0.85 else U(1.5, 5.0))) if done else 4.0
    # scrub wherever nothing was built
    for _ in range(420):
        u, v = U(-700, 700), U(-700, 700)
        x, z = DC(u, v)
        pt = np.array([[x, z]])
        if in_town(x, z) and not any(math.hypot(x - c[0], z - c[1]) < r and inside(q, pt)[0] for q, c, r in quads) \
                and min(float(np.hypot(line[:, 0] - x, line[:, 1] - z).min()) - half for _n, half, line, _p in STREETS) > 5.0:
            put(pick(["tree_mesquite", "tree_yucca", "tree_cactus", "p_bush2", "p_weeds", "p_tumbleweed", "tree_mesquite", "tree_cactus"]),
                u, v, (math.cos(u), math.sin(u)), U(0.8, 1.4))
    return out, lots


TOWN_BUILDINGS, TOWN_LOTS = _layout_dusty_creek()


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
] + TOWN_LOTS     # lots in towns give their position directly instead of x and metres inland


def cliff_edge(x):
    """z of the cliff top on the rock coast at a given x (searched from inland)."""
    zs = float(coast_z(x)) + np.arange(600.0, -400.0, -2.0)
    h = rocky_height(np.full_like(zs, x), zs)
    return float(zs[np.argmax(h < 6.0)])


def place_xz(x, s):
    if s is None:
        return x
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


def _ring_point(deg, inland_m):
    """Point `inland_m` metres from the coast, in the direction `deg` (clockwise from north)."""
    dx, dz = math.sin(math.radians(deg)), -math.cos(math.radians(deg))
    lo, hi = 2000.0, 17000.0
    for _ in range(30):
        mid = (lo + hi) / 2
        if float(inland_dist(np.array([[ICX + dx * mid]]), np.array([[ICZ + dz * mid]]))[0, 0]) > inland_m:
            lo = mid
        else:
            hi = mid
    return (ICX + dx * lo, ICZ + dz * lo)


def site_xz(sid):
    return next((s[2], s[3]) for s in SITES if s[0] == sid)


# The island's trunk roads. The ring follows the coast from the east end of the cliff road
# round the south to the west pier; the others tie the planned settlements to it.
_ring = [_ring_point(d, 800.0) for d in range(30, 335, 4)]
_near = lambda p: min(_ring, key=lambda q: math.hypot(q[0] - p[0], q[1] - p[1]))
_mer, _air, _iron, _creek = site_xz("meridian"), site_xz("airport"), site_xz("ironhaven"), site_xz("dusty_creek")
_sf = gate("salt_flats")
_creek_mid = ((_sf[0] + DC(1000, 0)[0]) / 2 - 150.0, (_sf[1] + DC(1000, 0)[1]) / 2 - 150.0)
ROAD_DEFS += [
    ("ISLAND RING", [gate("storm_watch"), inland(5300, 420), inland(6000, 640)] + _ring
     + [inland(-2700, 520), inland(-2000, 260), gate("west_pier")]),
    ("MERIDIAN AVENUE", [_near(site_xz("port_solenne")), (_mer[0] + 300.0, _mer[1] + 1600.0), _mer, (_mer[0] - 200.0, _mer[1] - 1500.0)]),
    ("AIRPORT ROAD", [_mer, (_mer[0] - 2600.0, _mer[1] + 200.0), ((_mer[0] + _air[0]) / 2, (_mer[1] + _air[1]) / 2 + 300.0),
                      (_air[0] + 2400.0, _air[1] + 300.0), _air]),
    ("DOCK ROAD", [(_air[0] + 2400.0, _air[1] + 300.0), (_iron[0] - 300.0, _iron[1] - 900.0), _iron, _near(_iron)]),
    # the highway through Dusty Creek: from Salt Flats Station across the prairie to the west coast
    ("CREEK HIGHWAY", [gate("salt_flats"), _creek_mid, DC(1000, 0), DC(560, 0), DC(-560, 0), DC(-1000, 0),
                       G(-9400.0, -4750.0), _near(G(-11500.0, -4600.0))]),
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
    """Height of the whole island before pads and formations are added."""
    e = inland_dist(X, Z)
    road_w = 1.0 - smoothstep(ROAD_HALF_WIDTH, 38.0, dist)
    height = island_height(X, Z, e, road_w)
    wl = legacy_weight(X, Z, e)
    if np.max(wl) > 0.0:
        height = height * (1.0 - wl) + legacy_height(X, Z, dist) * wl
    for site in SITES:     # level building land for the planned settlements
        reach = SITE_FADE.get(site[0], 1.25) + 0.05
        if site[6] <= 0.0 or abs(site[2] - X.mean()) > np.ptp(X) / 2 + site[4] * reach \
                or abs(site[3] - Z.mean()) > np.ptp(Z) / 2 + site[5] * reach:
            continue
        w = site_weight(X, Z, site) * site[6] * smoothstep(0.0, 120.0, e)
        height = height * (1.0 - w) + SITE_LEVEL[site[0]] * w
    # open sea at the border of the world, whatever the noise does
    border = np.minimum(np.minimum(X - MIN_X, MAX_X - X), np.minimum(Z - MIN_Z, MAX_Z - Z))
    height = np.minimum(height, SEA_FLOOR + 4000.0 * smoothstep(150.0, 500.0, border))
    return np.maximum(height, SEA_FLOOR)


def legacy_height(X, Z, dist):
    """The hand-built north coast: desert coast in the west, rock coast in the east."""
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

    return height


SITE_LEVEL = {}
for _site in SITES:     # building land sits at the mean height of what was there
    _gx, _gz = np.meshgrid(np.linspace(_site[2] - _site[4], _site[2] + _site[4], 24),
                           np.linspace(_site[3] - _site[5], _site[3] + _site[5], 24))
    _e = inland_dist(_gx, _gz)
    _h = island_height(_gx, _gz, _e, np.zeros_like(_gx))
    SITE_LEVEL[_site[0]] = max(4.0, float(np.median(_h[_e > 0.0])))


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
    return np.round(np.asarray(h) / H_UNIT).astype(np.int64)


def stored(h):
    """Height exactly as the game will read it back."""
    return quantize(h) * H_UNIT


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
    xs = np.arange(2950.0, LEG_MAX_X - 150.0, step)
    zs = np.arange(LEG_MIN_Z + 90.0, 320.0, step)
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
t = LEG_MIN_X + 120.0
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
    ok &= ~in_town(px, pz)
    scale = trng.uniform(smin, smax, count)
    rows = np.stack([px, hy - sink * scale, pz, trng.uniform(0, math.tau, count), scale,
                     trng.integers(0, variants, count).astype(np.float64)], axis=1)
    return rows[ok].astype(np.float32)


def encode_heights(q):
    """Heights as a base value plus signed 16 bit residuals of a plane predictor (left + up -
    up-left). Smooth ground then compresses to almost nothing."""
    base = int(q[0, 0])
    rel = q - base
    pad = np.zeros((rel.shape[0] + 1, rel.shape[1] + 1), np.int64)
    pad[1:, 1:] = rel
    res = pad[1:, 1:] - pad[1:, :-1] - pad[:-1, 1:] + pad[:-1, :-1]
    assert np.abs(res).max() < 32768, "terrain too rough to store"
    return struct.pack("<i", base) + res.astype(np.int16).tobytes()


N = TILE_CELLS + 3
EMPTY = np.zeros((0, 6), np.float32)
SEA_BLOB = b"".join([encode_heights(np.full((N, N), quantize(SEA_FLOOR))), bytes(N * N * 8),
                     struct.pack("<B4I", 1, 0, 0, 0, 0)])
SEA_PACKED = zlib.compress(SEA_BLOB, 9)
SEA_COLOUR = np.full((32, 32, 3), (18, 92, 128), np.uint8)


def build_tile(index):
    tx, tz = index % TILES_X, index // TILES_X
    x0, z0 = MIN_X + tx * TILE, MIN_Z + tz * TILE
    coarse = np.linspace(-CELL, TILE + 2 * CELL, 9)
    if inland_dist(*np.meshgrid(x0 + coarse, z0 + coarse)).max() < -1000.0:   # open sea
        return SEA_PACKED, len(SEA_BLOB), SEA_FLOOR, SEA_FLOOR, 0, SEA_COLOUR
    ax = np.arange(-1, TILE_CELLS + 2) * CELL     # one sample of margin on every side
    X, Z = np.meshgrid(x0 + ax, z0 + ax)
    h, road, dist, rocky, apron = terrain(X, Z)
    q = quantize(h)
    hs = q * H_UNIT
    e = inland_dist(X, Z)
    grass, forest, snow, ash, urban = biomes(X, Z, hs, e)
    grass = np.maximum(grass, lawns(X, Z))        # watered lawns in town
    dry_grass = prairie(X, Z, e)
    trng = np.random.default_rng([SEED, tx, tz])

    cx, cz = x0 + TILE / 2, z0 + TILE / 2
    one = np.array([[cx]]), np.array([[cz]])
    old = float(legacy_weight(*one, inland_dist(*one))[0, 0])      # tile of the hand-built coast?
    flat = old * (1.0 - smoothstep(330.0, 680.0, math.hypot(cx - SALT_FLATS[0], cz - SALT_FLATS[1])))
    high = old * smoothstep(1500.0, 2500.0, cz - float(coast_z(cx)))
    rk = float(rocky.mean())
    empty = max(float(urban.mean()), float(snow.mean()))           # nothing is scattered here yet
    lush = (1.0 - 0.9 * flat) * (1.0 - 0.5 * high) * (1.0 - 0.35 * rk) * (old + (1.0 - old) * 0.45) * (1.0 - empty)
    stony = (old + (1.0 - old) * (0.4 + 1.5 * float(ash.mean()))) * (1.0 - empty)
    rocks = [scatter(trng, 1, x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH + 9.0, 45.0, 0.7, 2.6, 4, 0.25)
             for _ in range(int(trng.poisson(4.0 * stony * (1.0 - 0.8 * flat) * (1.0 + 2.5 * high) * (1.0 + 2.0 * rk))))]
    rock_rows = [r for r in rocks if len(r)]
    for seed_rock in list(rock_rows):
        rock_rows.append(scatter(trng, int(trng.integers(1, 5)), x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH + 5.0,
                                 30.0, 0.7, 2.6, 4, 0.25, cluster=(seed_rock[0, 0], seed_rock[0, 2])))
    rocks = np.vstack(rock_rows) if rock_rows else EMPTY
    pebbles = scatter(trng, int(100 * stony * (1.0 + high + rk)), x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH - 2.0, 6.0,
                      0.12, 0.38, 4, 0.2)
    boulders = scatter(trng, int(110 * rk), x0, z0, hs, dist, rocky, 0.0, 0.0, 1.2, 3.0, 4, 0.3,
                       shore=True)
    shrubs = scatter(trng, int(250 * lush), x0, z0, hs, dist, rocky, ROAD_HALF_WIDTH - 1.0, 34.0, 0.8, 2.1, 3)
    for rows in (rocks, pebbles, boulders, shrubs):     # the game's origin is the island's centre
        rows[:, 0] += OX
        rows[:, 2] += OZ

    has_water = bool(hs.min() < 0.6)
    gz, gx = np.gradient(hs, CELL)
    # tiles with rock faces get a finer mesh in the game
    has_cliffs = bool(((np.hypot(gx, gz) > 0.5) & (rocky > 0.04)).any())
    u8 = lambda *ch: (np.clip(np.stack(ch, axis=-1), 0.0, 1.0) * 255).astype(np.uint8).tobytes()
    blob = b"".join([
        encode_heights(q),
        # ground mask: road and trodden earth, rock-coast weight, bare rock on the rock
        # coast and prairie everywhere else, asphalt (a distance field, see asphalt())
        u8(np.maximum(road, yards(X, Z)), rocky, np.where(rocky > 0.0, apron, dry_grass), asphalt(X, Z)),
        u8(grass, forest, snow, ash),       # ground cover
        struct.pack("<B4I", int(has_water) | (int(has_cliffs) << 1) | (int(rk > 0.5) << 2), len(rocks), len(pebbles), len(shrubs), len(boulders)),
        rocks.tobytes(), pebbles.tobytes(), shrubs.tobytes(), boulders.tobytes()])

    # 8 m per pixel picture of the tile for the map
    c = lambda a: a[1:-2:4, 1:-2:4][..., None]
    hh = h[1:-2:4, 1:-2:4]
    dh = hh - h[0:-3:4, 1:-2:4]
    shade = np.clip(0.62 + dh * 0.20 + np.minimum(hh, 60.0) / 400.0, 0.3, 1.0)[..., None]
    slope = np.clip(np.abs(dh) / 8.0, 0.0, 1.0)[..., None]
    img = np.array([226, 196, 142]) * np.ones_like(shade)
    img = img * (1 - c(dry_grass)) + np.array([196, 158, 106]) * c(dry_grass)
    img = img * (1 - c(rocky)) + np.array([150, 160, 96]) * c(rocky)
    img = img * (1 - c(grass)) + np.array([128, 158, 84]) * c(grass)
    img = img * (1 - c(forest)) + np.array([62, 104, 62]) * c(forest)
    img = img * (1 - c(ash)) + np.array([74, 66, 64]) * c(ash)
    stone = slope * np.clip(c(rocky) + c(grass) + c(ash) + (hh[..., None] > 150.0), 0.0, 1.0)
    img = img * (1 - stone) + np.array([124, 118, 112]) * stone
    img = img * (1 - c(snow)) + np.array([240, 244, 250]) * c(snow)
    img = img * (1 - 0.8 * c(urban)) + np.array([150, 148, 150]) * 0.8 * c(urban)
    img = img * shade
    rr = c(road)
    img = img * (1.0 - 0.6 * rr) + np.array([255, 240, 200]) * 0.6 * rr
    sea = np.clip(-hh / 6.0, 0.0, 1.0)[..., None]
    img = np.where(hh[..., None] < 0.08, np.array([64, 196, 176]) * (1 - sea) + np.array([18, 92, 128]) * sea, img)
    return zlib.compress(blob, 9), len(blob), float(h.min()), float(h.max()), len(rocks), img.astype(np.uint8)


import multiprocessing
overview = np.zeros((TILES_Z * 32, TILES_X * 32, 3), np.uint8)   # 8 m per pixel
blobs = []
h_lo, h_hi, n_rocks = 1e9, -1e9, 0
todo = list(range(TILES_X * TILES_Z))
only = os.environ.get("ONLY")      # ONLY="x,z,radius" (game coordinates): rebuild just those tiles
if only:
    ox_, oz_, orad = (float(v) for v in only.split(","))
    todo = [i for i in todo if math.hypot(MIN_X + (i % TILES_X + 0.5) * TILE + OX - ox_,
                                          MIN_Z + (i // TILES_X + 0.5) * TILE + OZ - oz_) < orad]
    from PIL import Image as _Image
    overview = np.array(_Image.open(OVERVIEW).convert("RGB"))
    with open(TILES, "rb") as f:
        f.seek(16)
        old_index = [struct.unpack("<QII", f.read(16)) for _ in range(TILES_X * TILES_Z)]
    old_parts = {}
    for off, packed, raw in old_index:
        k = off >> 40
        if k not in old_parts:
            old_parts[k] = open(TILES.replace(".bin", f"_{k:02d}.bin"), "rb").read()
        blobs.append((old_parts[k][off & 0xFFFFFFFFFF:(off & 0xFFFFFFFFFF) + packed], raw))
with multiprocessing.get_context("fork").Pool() as pool:
    for i, (data, raw, lo, hi, nr, img) in zip(todo, pool.imap(build_tile, todo, chunksize=8 if only else 32)):
        if only:
            blobs[i] = (data, raw)
        else:
            blobs.append((data, raw))
        h_lo, h_hi, n_rocks = min(h_lo, lo), max(h_hi, hi), n_rocks + nr
        tx, tz = i % TILES_X, i // TILES_X
        overview[tz * 32:(tz + 1) * 32, tx * 32:(tx + 1) * 32] = img
        if tx == TILES_X - 1:
            print(f"\rtiles: row {tz + 1}/{TILES_Z}", end="", flush=True)
print()

# pack: tiles.bin holds the header and the index (offset u64, packed u32, raw u32 per tile);
# the blobs follow in tiles_00.bin, tiles_01.bin ... The top 24 bits of an offset are the
# number of the part file. Parts stay small enough for git hosting.
os.makedirs(os.path.dirname(OUT), exist_ok=True)
for name in os.listdir(os.path.dirname(TILES)):
    if name.startswith("tiles_") and name.endswith(".bin"):
        os.remove(os.path.join(os.path.dirname(TILES), name))
parts, index = [bytearray()], []
for data, raw in blobs:
    if len(parts[-1]) + len(data) > PART_SIZE:
        parts.append(bytearray())
    index.append(((len(parts) - 1) << 40 | len(parts[-1]), len(data), raw))
    parts[-1] += data
with open(TILES, "wb") as f:
    f.write(struct.pack("<4s3I", b"TDRW", 7, TILES_X, TILES_Z))
    for entry in index:
        f.write(struct.pack("<QII", *entry))
for k, part in enumerate(parts):
    with open(TILES.replace(".bin", f"_{k:02d}.bin"), "wb") as f:
        f.write(part)

route_pts = [[round(x + OX, 2), y, round(z + OZ, 2)] for x, y, z in route_pts]

# centre lines of the town streets, broken where streets cross
STREET_MARKS = []
for si, (name, half, pts, paved) in enumerate(STREETS):
    if not paved:       # dirt streets carry no markings
        continue
    others = np.vstack([p for j, (_n, _h, p, _p) in enumerate(STREETS) if j != si])
    clear = np.array([np.hypot(others[:, 0] - x, others[:, 1] - z).min() > 10.0 for x, z in pts])
    ys = height_at(pts[:, 0], pts[:, 1])
    runs, run = [], []
    for (x, z), y, ok in zip(pts, ys, clear):
        if ok:
            run.append([round(float(x) + OX, 2), round(float(y), 2), round(float(z) + OZ, 2)])
        elif run:
            runs.append(run)
            run = []
    if run:
        runs.append(run)
    STREET_MARKS.append({"name": name, "half": half, "runs": [r for r in runs if len(r) > 3]})
poles = [[round(x + OX, 2), y, round(z + OZ, 2), yaw] for x, y, z, yaw in poles]
world = {
    "min_x": MIN_X + OX, "min_z": MIN_Z + OZ, "tiles_x": TILES_X, "tiles_z": TILES_Z,
    "tile_cells": TILE_CELLS, "cell": CELL, "h_unit": H_UNIT,
    "road_half_width": ROAD_HALF_WIDTH,
    "regions": [{"id": "desert_coast", "name": "DESERT COAST"}, {"id": "rock_coast", "name": "ROCK COAST"}],
    # planned settlements: land is levelled and marked, nothing is built there yet
    "sites": [{"id": sid, "name": name, "x": round(sx + OX, 1), "z": round(sz + OZ, 1), "rx": rx, "rz": rz,
               "y": round(SITE_LEVEL[sid], 1)} for sid, name, sx, sz, rx, rz, _f, _u in SITES],
    "route_length": round(float(route_len), 1),
    "route": route_pts,
    "checkpoints": checkpoints,
    "roads": [{"name": name, "length": round(float(length), 1),
               "points": [[round(float(x) + OX, 1), round(float(z) + OZ, 1)] for x, z in pts[::4]]}
              for name, pts, length in roads],
    "poles": poles,
    "start_place": PLACE_INDEX["dc_garage"],
    # model, x, y, z, yaw, scale, extra stretch along the model's X axis (fences)
    "buildings": [[m, round(x + OX, 2), round(float(y), 2), round(z + OZ, 2), round(yaw, 3), round(float(sc), 2), round(float(sx), 3)]
                  for (m, x, z, yaw, sc, sx), y in zip(TOWN_BUILDINGS, height_at([b[1] for b in TOWN_BUILDINGS],
                                                                              [b[2] for b in TOWN_BUILDINGS]))],
    "streets": STREET_MARKS,
    "cliffs": [[m, round(x + OX, 2), round(y, 2), round(z + OZ, 2), round(yaw, 3), round(s, 3)]
               for m, x, y, z, yaw, s, _feet in CLIFF_FEATURES],
    "places": [{"id": pid, "model": model, "name": name, "x": round(float(px) + OX, 2),
                "z": round(float(pz) + OZ, 2), "y": round(float(stored(np.array(h0))), 2),
                "yaw": math.radians(yaw)}
               for (pid, model, name, _x, _s, yaw), (px, pz), h0 in zip(PLACE_DEFS, PLACE_XZ, PAD_LEVEL)],
}
with open(OUT, "w") as f:
    json.dump(world, f, separators=(",", ":"))

from PIL import Image
Image.fromarray(overview).save(OVERVIEW)

size_mb = sum(len(p) for p in parts) / 1e6
print(f"world {TILES_X * TILE / 1000:.1f} x {TILES_Z * TILE / 1000:.1f} km, {len(blobs)} tiles, "
      f"{size_mb:.1f} MB in {len(parts)} parts, heights {h_lo:.1f} .. {h_hi:.1f} m")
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

# labelled map of the whole island for planning (docs/island_map.png)
from PIL import ImageDraw, ImageFont
plan = Image.fromarray(overview).resize((TILES_X * 16, TILES_Z * 16), Image.LANCZOS)
draw = ImageDraw.Draw(plan)
font_dir = os.path.join(ROOT, "assets", "fonts")
big = ImageFont.truetype(os.path.join(font_dir, "BarlowCondensed-BoldItalic.ttf"), 30)
small = ImageFont.truetype(os.path.join(font_dir, "BarlowCondensed-Medium.ttf"), 21)


def label(x, z, text, font, fill):
    px, pz = (x - MIN_X) / 16.0, (z - MIN_Z) / 16.0
    draw.text((px, pz), text, font=font, fill=fill, anchor="mm", stroke_width=3, stroke_fill=(20, 28, 36))


for _sid, name, sx, sz, _rx, _rz, _f, _u in SITES:
    label(sx, sz, name, big, (255, 255, 255))
for (pid, _m, name, _x, _s, _y), (px, pz) in zip(PLACE_DEFS, PLACE_XZ):
    if pid in ("depot", "lighthouse", "salt_flats", "mesa"):   # the rest would crowd the map
        label(px, pz, name, small, (255, 236, 190))
for text, gx_, gz_ in [("DESERT COAST", -1500, -9300), ("ROCK COAST", 2700, -9300), ("MOUNT EMBER", -9300, 2200),
                       ("HIGH RANGE", -1500, 900), ("EAST WOODS", 9500, 2500), ("WEST BADLANDS", -9500, -3500),
                       ("FARMLAND", 3500, 8000), ("NORTH PLAINS", 500, -4500)]:
    label(gx_ - OX, gz_ - OZ, text, small, (200, 232, 255))
# scale bar: 5 km
draw.rectangle((40, plan.height - 50, 40 + 5000 / 16.0, plan.height - 44), fill=(255, 255, 255))
draw.text((40, plan.height - 78), "5 KM", font=small, fill=(255, 255, 255))
plan.save(MAP)
