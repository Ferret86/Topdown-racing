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
    ("dusty_creek", "DUSTY CREEK", -6800, -5200, 780, 780, 0.96, 0.0),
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


def site_weight(X, Z, site):
    _sid, _name, sx, sz, rx, rz, _flat, _urban = site
    return 1.0 - smoothstep(0.75, 1.25, np.hypot((X - sx) / rx, (Z - sz) / rz))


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
# name, half width, paved, control points (u, v). Only the highway through town and the two
# cross streets are paved; the rest is graded dirt.
DC_STREETS = [
    ("MAIN STREET", 7.0, True, [(-560, 0), (560, 0)]),
    ("2ND STREET", 4.5, True, [(-110, -240), (-110, 240)]),
    ("3RD STREET", 4.5, True, [(110, -240), (110, 240)]),
    ("NORTH ROAD", 3.5, False, [(-500, -140), (330, -140)]),
    ("SOUTH ROAD", 3.5, False, [(-330, 140), (330, 140)]),
    ("1ST STREET", 3.5, False, [(-330, -240), (-330, 240)]),
    ("4TH STREET", 3.5, False, [(330, -140), (330, 250)]),
    ("RANCH LANE", 3.0, False, [(330, -140), (350, -240), (415, -320), (440, -400)]),
]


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


def asphalt(X, Z):
    """Paved streets as a distance field: 0.5 at the edge of the asphalt, rising to 1 four
    metres inside and falling to 0 four metres outside. Stored like this, the edge the
    shader cuts at 0.5 stays straight however the street lies on the grid."""
    return np.clip(0.5 - _street_edge(X, Z, STREET_PTS) / 8.0, 0.0, 1.0)


YARD_RADIUS = {"wreck": 5.0, "windmill": 7.0, "pumpjack": 8.0, "gas_station": 16.0, "barn": 16.0, "garage": 16.0,
               "feed_store": 15.0, "grain_elevator": 22.0, "bbq": 11.0}
NO_YARD = ("tree", "fence", "ranch_gate", "pickup")
NO_DRIVE = ("wreck", "windmill", "pumpjack", "water_tower")


def yards(X, Z):
    """Bare, trodden earth: the dirt streets of a town, the ground around its buildings and
    their drives (0..1)."""
    out = 0.95 * (1.0 - smoothstep(-0.5, 1.5, _street_edge(X, Z, DIRT_PTS)))
    for model, bx, bz, yaw, _scale in TOWN_BUILDINGS:
        if model.startswith(NO_YARD) or abs(bx - X.mean()) > np.ptp(X) / 2 + 30.0 or abs(bz - Z.mean()) > np.ptp(Z) / 2 + 30.0:
            continue
        r = YARD_RADIUS.get(model, 10.0)
        out = np.maximum(out, 0.85 * (1.0 - smoothstep(r * 0.55, r * 1.25, np.hypot(X - bx, Z - bz))))
        if model not in NO_DRIVE:       # the drive, towards the street
            for k in (7.0, 12.0, 17.0):
                dx, dz = bx + math.sin(yaw) * k, bz + math.cos(yaw) * k
                out = np.maximum(out, 0.8 * (1.0 - smoothstep(2.0, 5.5, np.hypot(X - dx, Z - dz))))
    return out


def in_town(px, pz):
    """True where nothing may be scattered at random: the town plants its own yards."""
    return np.hypot((px - DC_SITE[2]) / DC_SITE[4], (pz - DC_SITE[3]) / DC_SITE[5]) < 0.92


def _layout_dusty_creek():
    trng = np.random.default_rng(SEED + 31)
    used, out, lots = [], [], []      # used: (x, z, radius)

    def other_street(x, z, own):
        return min(float(np.hypot(pts[:, 0] - x, pts[:, 1] - z).min()) - half
                   for i, (_n, half, pts, _p) in enumerate(STREETS) if i != own)

    def free(x, z, r):
        return all(math.hypot(x - ux, z - uz) > r + ur for ux, uz, ur in used)

    def put(model, u, v, face, r, scale=1.0):
        x, z = DC(u, v)
        dx, dz = DC_DIR(*face)
        used.append((x, z, r))
        out.append([model, x, z, math.atan2(dx, dz), scale])

    def lot(pid, name, u, v, face):
        x, z = DC(u, v)
        dx, dz = DC_DIR(*face)
        used.append((x, z, 9.0))
        lots.append((pid, "lot", name, (x, z), None, math.degrees(math.atan2(-dx, -dz))))

    def fence(u0, v0, u1, v1, gap=None):
        """Barbed wire in 12 m panels; `gap` (from, to in metres along the line) is left open."""
        length = math.hypot(u1 - u0, v1 - v0)
        du, dv = (u1 - u0) / length, (v1 - v0) / length
        n = max(1, round(length / 12.0))
        for i in range(n):
            t = (i + 0.5) * length / n
            if gap and gap[0] < t < gap[1]:
                continue
            put("fence", u0 + du * t, v0 + dv * t, (-dv, du), 0.5, length / n / 12.0)

    def pasture(u0, v0, u1, v1, gate_side=None):
        fence(u0, v0, u1, v0, (20.0, 34.0) if gate_side == "n" else None)
        fence(u1, v0, u1, v1)
        fence(u1, v1, u0, v1, (20.0, 34.0) if gate_side == "s" else None)
        fence(u0, v1, u0, v0, (20.0, 34.0) if gate_side == "w" else None)

    # the highway through town, placed by hand
    put("gas_station", -430, 27, (0, -1), 13)
    put("garage", -215, -21, (0, 1), 10)
    lot("dc_garage", "DUSTY CREEK GARAGE", -197, -15.0, (0, 1))
    put("feed_store", -40, -22.5, (0, 1), 11)
    lot("dc_feed", "FEED & SUPPLY", -60, -15.0, (0, 1))
    put("diner", -25, 22, (0, -1), 9)
    lot("dc_diner", "CREEK DINER", -5, 15.0, (0, -1))
    put("store", 45, -20.5, (0, 1), 8)
    lot("dc_store", "GENERAL STORE", 61, -15.0, (0, 1))
    put("bbq", 62, 22, (0, -1), 9)
    put("church", 215, 30, (0, -1), 11)
    put("water_tower", 160, -80, (0, 1), 7)
    put("grain_elevator", 440, -42, (0, 1), 19)
    for model, u, v, face in (("pickup", -20, -11.5, (1, 0)), ("pickup2", 76, 12.0, (-1, 0)), ("pickup3", -47, 12.0, (1, 0)),
                              ("pickup2", 236, 13.0, (1, 0)), ("pickup", -236, -12.0, (-1, 0)), ("pickup3", 418, -20.0, (0.3, 1))):
        put(model, u, v, face, 3.2)

    # the Miller ranch at the end of Ranch Lane
    put("barn", 486, -432, (-1, 0), 12)
    put("house_a2", 396, -432, (1, 0), 9)
    lot("dc_farm", "MILLER RANCH", 440, -428, (0, 1))
    lane = STREETS[-1][2]
    gi = len(lane) - 32
    gx, gz = lane[gi]
    out.append(["ranch_gate", gx, gz, math.atan2(lane[gi + 1][0] - gx, lane[gi + 1][1] - gz), 1.0])
    pasture(480, -385, 600, -265, "w")
    put("windmill", 530, -330, (0, 1), 7)
    put("pickup", 425, -412, (-0.3, 1), 3.2)

    # salvage yard on the north road
    put("trailer2", -455, -172, (0, 1), 7)
    lot("dc_salvage", "CREEK SALVAGE", -415, -151.5, (0, 1))
    for _ in range(10):
        u, v = trng.uniform(-495, -385), trng.uniform(-262, -200)
        if free(*DC(u, v), 4.0):
            a = trng.uniform(0, math.tau)
            put("wreck", u, v, (math.cos(a), math.sin(a)), 3.2)
    fence(-505, -272, -375, -272)
    fence(-505, -272, -505, -160)
    fence(-375, -272, -375, -190)

    # a second pasture, a lone windmill and the oil patch south of town
    pasture(-520, 175, -390, 290, "n")
    put("windmill", -470, 240, (1, 0), 7)
    put("windmill", 250, 300, (0, -1), 7)
    for u, v in ((400, 270), (470, 330), (520, 250), (380, 360), (300, 400)):
        a = trng.uniform(0, math.tau)
        put("pumpjack", u, v, (math.cos(a), math.sin(a)), 7)

    # homes along every straight street, facing it: ranch houses, shacks and trailers on big lots
    homes = ["house_a", "house_a2", "house_a3", "house_b", "house_c", "trailer", "trailer2", None]
    trucks = ["pickup", "pickup2", "pickup3"]
    scrub = ["tree_mesquite", "tree_mesquite", "tree_oak1", "tree_yucca", "tree_cactus"]
    for si, (name, half, _paved, ctrl) in enumerate(DC_STREETS):
        if len(ctrl) != 2:
            continue
        (u0, v0), (u1, v1) = ctrl
        length = math.hypot(u1 - u0, v1 - v0)
        du, dv = (u1 - u0) / length, (v1 - v0) / length
        for side in (-1, 1):
            t = 22.0 + trng.uniform(0, 10)
            while t < length - 18.0:
                back = half + 11.5 + trng.uniform(0, 5)
                u, v = u0 + du * t - dv * side * back, v0 + dv * t + du * side * back
                x, z = DC(u, v)
                face = (dv * side, -du * side)
                if other_street(x, z, si) > 12.0 and free(x, z, 10.0):
                    model = trng.choice(homes, p=[0.2, 0.18, 0.07, 0.04, 0.12, 0.11, 0.08, 0.2])
                    if model is not None:
                        put(model, u, v, face, 10.0)
                        if trng.random() < 0.45:      # the truck, on the drive beside the house
                            su, sv = u + face[1] * 8.5 + face[0] * 2.0, v - face[0] * 8.5 + face[1] * 2.0
                            if other_street(*DC(su, sv), -1) > 2.5 and free(*DC(su, sv), 3.0):
                                put(trng.choice(trucks), su, sv, face if trng.random() < 0.7 else (-face[0], -face[1]), 3.0)
                        for k in range(int(trng.choice([0, 1, 2], p=[0.4, 0.45, 0.15]))):   # scrub in the yard
                            bu = u - face[0] * trng.uniform(11, 16) + face[1] * trng.uniform(-8, 8)
                            bv = v - face[1] * trng.uniform(11, 16) - face[0] * trng.uniform(-8, 8)
                            if other_street(*DC(bu, bv), -1) > 6.0 and free(*DC(bu, bv), 3.0):
                                put(trng.choice(scrub), bu, bv, (math.cos(t), math.sin(t)), 2.5, trng.uniform(0.8, 1.3))
                        if trng.random() < 0.12:
                            su, sv = u - face[1] * 9.0 - face[0] * 4.0, v + face[0] * 9.0 - face[1] * 4.0
                            if other_street(*DC(su, sv), -1) > 6.0 and free(*DC(su, sv), 3.2):
                                put("wreck", su, sv, (face[1], -face[0]), 3.2)
                t += 27.0 + trng.uniform(0, 12)
    # mesquite, yucca and prickly pear in the blocks and around the edge of town
    for _ in range(150):
        u, v = trng.uniform(-600, 600), trng.uniform(-460, 460)
        x, z = DC(u, v)
        if other_street(x, z, -1) > 9.0 and free(x, z, 3.5) and in_town(x, z):
            put(trng.choice(["tree_mesquite", "tree_yucca", "tree_cactus", "tree_oak1"], p=[0.42, 0.2, 0.3, 0.08]), u, v,
                (math.cos(u), math.sin(u)), 2.5, trng.uniform(0.8, 1.4))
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
        if site[6] <= 0.0 or abs(site[2] - X.mean()) > np.ptp(X) / 2 + site[4] * 1.3 \
                or abs(site[3] - Z.mean()) > np.ptp(Z) / 2 + site[5] * 1.3:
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
    "buildings": [[m, round(x + OX, 2), round(float(y), 2), round(z + OZ, 2), round(yaw, 3), round(float(sc), 2)]
                  for (m, x, z, yaw, sc), y in zip(TOWN_BUILDINGS, height_at([b[1] for b in TOWN_BUILDINGS],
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
