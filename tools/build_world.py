#!/usr/bin/env python3
"""Generates the desert coast map: heightfield, race route and prop placement.

Output: assets/world/world.json (read by scripts/world.gd at runtime)
        tools/out/world_preview.png (top-down debug preview, not shipped)

Run:  python3 tools/build_world.py
Only needs numpy (+ Pillow for the optional preview).
"""
import base64
import json
import math
import os

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "world", "world.json")
PREVIEW = os.path.join(ROOT, "tools", "out", "world_preview.png")

N = 513            # heightfield samples per side
SIZE = 1024.0      # world size in metres (x and z in [-512, 512])
CELL = SIZE / (N - 1)
ROAD_HALF_WIDTH = 7.0
SEED = 7

rng = np.random.default_rng(SEED)


# ----------------------------------------------------------------- noise ---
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


def smoothstep(a, b, v):
    t = np.clip((v - a) / (b - a), 0.0, 1.0)
    return t * t * (3 - 2 * t)


# ------------------------------------------------------------- coastline ---
def coast_z(x):
    """z of the waterline for a given x. Sea is north (z smaller than this)."""
    return (-300.0 + 55.0 * np.sin(x / 170.0 + 0.6) + 22.0 * np.sin(x / 61.0 + 2.0)
            + 8.0 * np.sin(x / 23.0))


# ----------------------------------------------------------------- route ---
# Control points as (x, s) where s = metres inland from the waterline.
ROUTE_CTRL = (
    [(x, 21) for x in range(-300, 211, 64)] + [
        (315, 55), (372, 150),
        (340, 250), (235, 290), (150, 360), (185, 465), (120, 560), (-10, 585),
        (-105, 510), (-70, 400), (-110, 300), (-225, 285), (-335, 360),
        (-405, 290), (-415, 150), (-380, 60),
    ])


def catmull_rom_closed(pts, step=2.0):
    pts = np.array(pts, dtype=np.float64)
    n = len(pts)
    dense = []
    for i in range(n):
        p0, p1, p2, p3 = pts[(i - 1) % n], pts[i], pts[(i + 1) % n], pts[(i + 2) % n]
        for t in np.linspace(0, 1, 60, endpoint=False):
            t2, t3 = t * t, t * t * t
            dense.append(0.5 * ((2 * p1) + (-p0 + p2) * t
                                + (2 * p0 - 5 * p1 + 4 * p2 - p3) * t2
                                + (-p0 + 3 * p1 - 3 * p2 + p3) * t3))
    dense = np.array(dense)
    # resample at constant arc length
    closed = np.vstack([dense, dense[:1]])
    seg = np.linalg.norm(np.diff(closed, axis=0), axis=1)
    cum = np.concatenate([[0], np.cumsum(seg)])
    total = cum[-1]
    count = int(total // step)
    targets = np.arange(count) * (total / count)
    xs = np.interp(targets, cum, closed[:, 0])
    zs = np.interp(targets, cum, closed[:, 1])
    return np.stack([xs, zs], axis=1), total


ctrl_world = [(x, float(coast_z(x)) + s) for x, s in ROUTE_CTRL]
route, route_len = catmull_rom_closed(ctrl_world, step=2.0)

# ---------------------------------------------------------------- places ---
# Delivery locations: (id, display name, x, metres inland, yaw in degrees).
# Each gets a flat pad; the model in assets/models/places.glb is placed on it.
PLACE_DEFS = [
    ("depot", "CENTRAL DEPOT", 30, 200, 20),
    ("harbour", "FISHING HARBOUR", -40, 52, 180),
    ("outpost", "EAST OUTPOST", 335, 425, -60),
    ("radio", "RADIO CAMP", -255, 170, 100),
    ("wells", "DUNE WELLS", -250, 520, 140),
]
PLACE_XZ = np.array([(x, float(coast_z(x)) + s) for _i, _n, x, s, _y in PLACE_DEFS])
PAD_RADIUS = 20.0

# ----------------------------------------------------------- heightfield ---
axis = np.linspace(-SIZE / 2, SIZE / 2, N)
X, Z = np.meshgrid(axis, axis)  # arrays indexed [iz, ix]

# distance to the route centreline
dist = np.empty_like(X)
for row in range(N):
    dx = X[row][:, None] - route[None, :, 0]
    dz = Z[row][:, None] - route[None, :, 1]
    dist[row] = np.sqrt((dx * dx + dz * dz).min(axis=1))

S = Z - coast_z(X)                         # metres inland
base = np.where(S > 0, 6.0 * np.tanh(S / 100.0), 9.0 * np.tanh(S / 150.0))

inland = smoothstep(30.0, 230.0, S)
warp = fbm(X, Z, 320.0, 11, 3)
ang = math.radians(25.0)
u = (X * math.cos(ang) + Z * math.sin(ang)) / 115.0 + 2.2 * warp
p = u - np.floor(u)
crest = 0.72
profile = np.where(p < crest,
                   0.5 - 0.5 * np.cos(math.pi * p / crest),
                   0.5 + 0.5 * np.cos(math.pi * (p - crest) / (1 - crest)))
amp = 1.5 + 7.0 * fbm(X, Z, 260.0, 23, 2)
dunes = inland * (amp * profile + 5.0 * (fbm(X, Z, 170.0, 31, 4) - 0.5)
                  + 0.5 * (fbm(X, Z, 24.0, 41, 2) - 0.5))

# keep the route gentle: reduce dune amplitude close to the road
road_w = 1.0 - smoothstep(ROAD_HALF_WIDTH, 38.0, dist)
height = base + dunes * (1.0 - 0.72 * road_w)

# tall dune walls at the land borders (sea side stays open)
edge = np.maximum(np.abs(X), Z)
height += 30.0 * smoothstep(440.0, 512.0, edge) ** 2 * smoothstep(-40.0, 60.0, S)

# flat pads for the delivery locations
for px, pz in PLACE_XZ:
    pd = np.sqrt((X - px) ** 2 + (Z - pz) ** 2)
    near = pd < 12.0
    h0 = float(height[near].mean())
    w = 1.0 - smoothstep(PAD_RADIUS, PAD_RADIUS + 26.0, pd)
    height = height * (1.0 - w) + h0 * w

height = height.astype(np.float32)
road_mask = (1.0 - smoothstep(3.5, ROAD_HALF_WIDTH + 2.5, dist)).astype(np.float32)


def sample(grid, x, z):
    fx = np.clip((np.asarray(x) + SIZE / 2) / CELL, 0, N - 1.001)
    fz = np.clip((np.asarray(z) + SIZE / 2) / CELL, 0, N - 1.001)
    ix = np.floor(fx).astype(int)
    iz = np.floor(fz).astype(int)
    tx = fx - ix
    tz = fz - iz
    return ((grid[iz, ix] * (1 - tx) + grid[iz, ix + 1] * tx) * (1 - tz)
            + (grid[iz + 1, ix] * (1 - tx) + grid[iz + 1, ix + 1] * tx) * tz)


# ------------------------------------------------------------ route data ---
route_y = sample(height, route[:, 0], route[:, 1])
route_pts = [[round(float(x), 2), round(float(y), 2), round(float(z), 2)]
             for (x, z), y in zip(route, route_y)]
n_route = len(route_pts)
n_checkpoints = max(8, int(round(route_len / 130.0)))
checkpoints = [int(round(i * n_route / n_checkpoints)) % n_route for i in range(n_checkpoints)]


# ----------------------------------------------------------------- props ---
def scatter(count, min_road, min_s, max_s=1e9, cluster=None, tries=40):
    out = []
    while len(out) < count and tries > 0:
        m = count * 3
        if cluster is not None:
            cx, cz, rad = cluster
            px = cx + rng.normal(0, rad, m)
            pz = cz + rng.normal(0, rad, m)
        else:
            px = rng.uniform(-470, 470, m)
            pz = rng.uniform(-470, 470, m)
        ok = ((sample(dist, px, pz) > min_road) & (np.abs(px) < 480) & (np.abs(pz) < 480))
        s = pz - coast_z(px)
        ok &= (s > min_s) & (s < max_s)
        for qx, qz in PLACE_XZ:
            ok &= (px - qx) ** 2 + (pz - qz) ** 2 > (PAD_RADIUS + 6.0) ** 2
        for x, z in zip(px[ok], pz[ok]):
            out.append((float(x), float(z)))
            if len(out) >= count:
                break
        tries -= 1
    return out


def pack(points, smin, smax, variants, sink=0.0):
    res = []
    for x, z in points:
        scale = float(rng.uniform(smin, smax))
        y = float(sample(height, x, z)) - sink * scale
        res.append([round(x, 2), round(y, 2), round(z, 2),
                    round(float(rng.uniform(0, math.tau)), 3), round(scale, 3),
                    int(rng.integers(0, variants))])
    return res


rock_pts = []
for _ in range(60):
    centre = scatter(1, ROAD_HALF_WIDTH + 9.0, 45.0)[0]
    rock_pts += scatter(int(rng.integers(2, 6)), ROAD_HALF_WIDTH + 5.0, 30.0,
                        cluster=(centre[0], centre[1], 7.0))
rocks = pack(rock_pts, 0.7, 2.6, 4, sink=0.25)
pebbles = pack(scatter(1500, ROAD_HALF_WIDTH - 2.0, 6.0), 0.12, 0.38, 4, sink=0.2)
shrubs = pack(scatter(3800, ROAD_HALF_WIDTH - 1.0, 34.0), 0.8, 2.1, 3)

# power line: a gently bent line of poles crossing the dunes
poles = []
t = -470.0
while t < 470.0:
    px = t
    pz = float(coast_z(px)) + 205.0 + 45.0 * math.sin(px / 210.0)
    clear = min(math.hypot(px - qx, pz - qz) for qx, qz in PLACE_XZ) > PAD_RADIUS + 14.0
    if clear and float(sample(dist, px, pz)) > ROAD_HALF_WIDTH + 6.0:
        y = float(sample(height, px, pz))
        nx = t + 1.0
        nz = float(coast_z(nx)) + 205.0 + 45.0 * math.sin(nx / 210.0)
        yaw = math.atan2(nx - px, nz - pz)
        poles.append([round(px, 2), round(y, 2), round(pz, 2), round(yaw, 3)])
    t += 46.0

# ---------------------------------------------------------------- output ---
world = {
    "size": SIZE,
    "samples": N,
    "road_half_width": ROAD_HALF_WIDTH,
    "route_length": round(float(route_len), 1),
    "route": route_pts,
    "checkpoints": checkpoints,
    "rocks": rocks,
    "pebbles": pebbles,
    "shrubs": shrubs,
    "poles": poles,
    "places": [{"id": pid, "name": name, "x": round(float(px), 2), "z": round(float(pz), 2),
                "y": round(float(sample(height, px, pz)), 2), "yaw": math.radians(yaw)}
               for (pid, name, _x, _s, yaw), (px, pz) in zip(PLACE_DEFS, PLACE_XZ)],
    "height_f32": base64.b64encode(height.tobytes()).decode("ascii"),
    "road_u8": base64.b64encode((road_mask * 255).astype(np.uint8).tobytes()).decode("ascii"),
}
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w") as f:
    json.dump(world, f, separators=(",", ":"))
print(f"route {route_len:.0f} m, {n_route} pts, {n_checkpoints} checkpoints, "
      f"{len(rocks)} rocks, {len(shrubs)} shrubs, {len(poles)} poles")
print(f"height range {height.min():.1f} .. {height.max():.1f} m -> {OUT}")

try:
    from PIL import Image
    shade = np.clip((height + 9) / 30.0, 0, 1)
    img = np.stack([shade * 230 + 20, shade * 200 + 20, shade * 140 + 20], axis=-1)
    img[height < 0] = [40, 150, 170]
    img[road_mask > 0.5] = img[road_mask > 0.5] * 0.75
    for x, y, z, *_ in rocks:
        img[int((z + 512) / CELL), int((x + 512) / CELL)] = [90, 70, 60]
    for x, y, z, _ in poles:
        img[int((z + 512) / CELL), int((x + 512) / CELL)] = [255, 0, 0]
    for px, pz in PLACE_XZ:
        img[int((pz + 512) / CELL) - 2:int((pz + 512) / CELL) + 3,
            int((px + 512) / CELL) - 2:int((px + 512) / CELL) + 3] = [255, 60, 30]
    for c in checkpoints:
        x, y, z = route_pts[c]
        img[int((z + 512) / CELL) - 1:int((z + 512) / CELL) + 2,
            int((x + 512) / CELL) - 1:int((x + 512) / CELL) + 2] = [255, 255, 255]
    os.makedirs(os.path.dirname(PREVIEW), exist_ok=True)
    Image.fromarray(img.astype(np.uint8)).save(PREVIEW)
except ImportError:
    pass
