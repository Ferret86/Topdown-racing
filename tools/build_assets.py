#!/usr/bin/env python3
"""Builds all low-poly models with Blender and exports them as glTF for Godot.

Run either way:
    blender --background --python tools/build_assets.py
    python3 tools/build_assets.py            (needs `pip install bpy`)

Output: assets/models/*.glb  and  blender/*.blend (editable sources)

Blender is Z-up; the car is modelled facing +Y, which becomes Godot's -Z (forward).
"""
import math
import os
import random

import bpy  # must be imported before bmesh/mathutils when using the pip module
import bmesh
import numpy as np
from mathutils import Matrix, Vector

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MODELS = os.path.join(ROOT, "assets", "models")
BLENDS = os.path.join(ROOT, "blender")
os.makedirs(MODELS, exist_ok=True)
os.makedirs(BLENDS, exist_ok=True)


# --------------------------------------------------------------- helpers ---
def reset():
    bpy.ops.wm.read_factory_settings(use_empty=True)


_mats = {}


def mat(name, color, rough=0.7, metal=0.0, emit=0.0, double=False):
    key = name
    if key in _mats and _mats[key].name in bpy.data.materials:
        return _mats[key]
    m = bpy.data.materials.new(name)
    m.use_nodes = True
    bsdf = m.node_tree.nodes.get("Principled BSDF")
    bsdf.inputs["Base Color"].default_value = (*color, 1.0)
    bsdf.inputs["Roughness"].default_value = rough
    bsdf.inputs["Metallic"].default_value = metal
    if emit > 0.0:
        bsdf.inputs["Emission Color"].default_value = (*color, 1.0)
        bsdf.inputs["Emission Strength"].default_value = emit
    m.use_backface_culling = not double
    _mats[key] = m
    return m


def orient_outward(bm):
    """Flip every connected island whose faces point inwards (works for open shells too)."""
    bm.faces.ensure_lookup_table()
    seen = set()
    for start in bm.faces:
        if start.index in seen:
            continue
        island = []
        stack = [start]
        seen.add(start.index)
        while stack:
            f = stack.pop()
            island.append(f)
            for e in f.edges:
                for g in e.link_faces:
                    if g.index not in seen:
                        seen.add(g.index)
                        stack.append(g)
        centre = sum((f.calc_center_median() for f in island), Vector()) / len(island)
        flux = sum(f.normal.dot(f.calc_center_median() - centre) * f.calc_area() for f in island)
        if flux < 0:
            for f in island:
                f.normal_flip()


class Builder:
    """Collects geometry with per-face materials into one mesh object."""

    def __init__(self, name):
        self.name = name
        self.bm = bmesh.new()
        self.mats = []
        self.facing = []  # (face, wanted normal) for single faces whose side matters

    def _mi(self, material):
        if material not in self.mats:
            self.mats.append(material)
        return self.mats.index(material)

    def face(self, pts, material, normal=None):
        verts = [self.bm.verts.new(p) for p in pts]
        f = self.bm.faces.new(verts)
        f.material_index = self._mi(material)
        if normal is not None:
            self.facing.append((f, Vector(normal)))
        return f

    def box(self, size, loc, material, rot=None):
        sx, sy, sz = (s / 2 for s in size)
        corners = [Vector((x, y, z)) for x in (-sx, sx) for y in (-sy, sy) for z in (-sz, sz)]
        m = Matrix.Translation(loc)
        if rot is not None:
            m = m @ rot
        c = [m @ v for v in corners]
        for idx in ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)):
            self.face([c[i] for i in idx], material)

    def loft(self, rings, material, cap_start=True, cap_end=True, side_mats=None):
        """rings: list of equal-length point loops (counter-clockwise seen from +Y)."""
        n = len(rings[0])
        for r in range(len(rings) - 1):
            a, b = rings[r], rings[r + 1]
            for i in range(n):
                j = (i + 1) % n
                m = material if side_mats is None else side_mats.get(i, material)
                self.face([a[i], b[i], b[j], a[j]], m)
        if cap_start:
            self.face(list(rings[0]), material)
        if cap_end:
            self.face(list(reversed(rings[-1])), material)

    def cylinder(self, radius, depth, loc, material, axis="Z", segments=12, cap_mat=None, radius2=None):
        r2 = radius if radius2 is None else radius2
        ring_a, ring_b = [], []
        for i in range(segments):
            a = math.tau * i / segments
            ca, sa = math.cos(a), math.sin(a)
            if axis == "Z":
                ring_a.append(Vector((ca * radius, sa * radius, -depth / 2)) + Vector(loc))
                ring_b.append(Vector((ca * r2, sa * r2, depth / 2)) + Vector(loc))
            elif axis == "X":
                ring_a.append(Vector((-depth / 2, ca * radius, sa * radius)) + Vector(loc))
                ring_b.append(Vector((depth / 2, ca * r2, sa * r2)) + Vector(loc))
            else:
                ring_a.append(Vector((sa * radius, -depth / 2, ca * radius)) + Vector(loc))
                ring_b.append(Vector((sa * r2, depth / 2, ca * r2)) + Vector(loc))
        for i in range(segments):
            j = (i + 1) % segments
            self.face([ring_a[i], ring_a[j], ring_b[j], ring_b[i]], material)
        cm = cap_mat or material
        self.face(list(reversed(ring_a)), cm)
        self.face(ring_b, cm)

    def finish(self, origin=(0, 0, 0)):
        bmesh.ops.remove_doubles(self.bm, verts=self.bm.verts, dist=1e-5)
        bmesh.ops.recalc_face_normals(self.bm, faces=self.bm.faces)
        self.bm.faces.index_update()
        orient_outward(self.bm)
        for f, wanted in self.facing:
            if f.is_valid:
                f.normal_update()
                if f.normal.dot(wanted) < 0:
                    f.normal_flip()
        mesh = bpy.data.meshes.new(self.name)
        self.bm.to_mesh(mesh)
        self.bm.free()
        for m in self.mats:
            mesh.materials.append(m)
        obj = bpy.data.objects.new(self.name, mesh)
        bpy.context.scene.collection.objects.link(obj)
        if origin != (0, 0, 0):
            mesh.transform(Matrix.Translation(-Vector(origin)))
            obj.location = origin
        return obj


def export(name, **options):
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(BLENDS, name + ".blend"))
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.export_scene.gltf(filepath=os.path.join(MODELS, name + ".glb"),
                              export_format="GLB", use_selection=True,
                              export_apply=True, export_yup=True, **options)
    print("exported", name)


# ------------------------------------------------------------------- car ---
def _tube(b, p0, p1, radius, material, segments=8):
    """Cylinder between two arbitrary points."""
    p0, p1 = Vector(p0), Vector(p1)
    axis = (p1 - p0)
    length = axis.length
    axis.normalize()
    ref = Vector((0, 0, 1)) if abs(axis.z) < 0.9 else Vector((1, 0, 0))
    u = axis.cross(ref).normalized()
    v = axis.cross(u)
    ra, rb = [], []
    for i in range(segments):
        a = math.tau * i / segments
        off = (u * math.cos(a) + v * math.sin(a)) * radius
        ra.append(p0 + off)
        rb.append(p1 + off)
    for i in range(segments):
        j = (i + 1) % segments
        b.face([ra[i], ra[j], rb[j], rb[i]], material)
    b.face(list(reversed(ra)), material)
    b.face(rb, material)
    return length


def _lathe_x(b, profile, material, segments=20, centre=(0, 0, 0), mats=None):
    """Revolve (x, radius) profile points around the X axis."""
    c = Vector(centre)
    rings = []
    for i in range(segments):
        a = math.tau * i / segments
        rings.append([c + Vector((x, r * math.cos(a), r * math.sin(a))) for x, r in profile])
    for i in range(segments):
        j = (i + 1) % segments
        for k in range(len(profile) - 1):
            m = material if mats is None else mats[k]
            b.face([rings[i][k], rings[j][k], rings[j][k + 1], rings[i][k + 1]], m)


def _arc_flare(b, side, wy, wz, r0, r1, x0, x1, material, a0=8.0, a1=172.0, steps=12):
    """Wheel-arch flare: rectangular profile swept around the wheel centre."""
    prev = None
    for s in range(steps + 1):
        a = math.radians(a0 + (a1 - a0) * s / steps)
        cy, cz = math.cos(a), math.sin(a)
        ring = [Vector((side * x0, wy + cy * r0, wz + cz * r0)), Vector((side * x1, wy + cy * r0, wz + cz * r0)),
                Vector((side * x1, wy + cy * r1, wz + cz * r1)), Vector((side * x0, wy + cy * r1, wz + cz * r1))]
        if prev is None:
            b.face(ring, material)
        else:
            for i in range(4):
                j = (i + 1) % 4
                b.face([prev[i], prev[j], ring[j], ring[i]], material)
        prev = ring
    b.face(list(reversed(prev)), material)


def _panel(b, corners, material, inset=0.06, lift=0.012):
    """Inset quad floated just above a surface (windows, decals)."""
    c = [Vector(p) for p in corners]
    centre = sum(c, Vector()) / 4
    n = (c[1] - c[0]).cross(c[3] - c[0]).normalized()
    if n.dot(centre - Vector((0, -0.1, 0.9))) < 0:
        n = -n
    pts = []
    for p in c:
        d = centre - p
        pts.append(p + d.normalized() * min(inset * 1.6, d.length * 0.5) + n * lift)
    b.face(pts, material, normal=n)


def _smooth_shell(obj, cutters=(), bevel=0.022):
    """Boolean-cut, bevel and smooth-shade a body shell, then bake the modifiers."""
    for cutter in cutters:
        mod = obj.modifiers.new("cut", "BOOLEAN")
        mod.operation = "DIFFERENCE"
        mod.solver = "EXACT"
        mod.object = cutter
    if bevel > 0:
        bev = obj.modifiers.new("bevel", "BEVEL")
        bev.width = bevel
        bev.segments = 2
        bev.limit_method = "ANGLE"
        bev.angle_limit = math.radians(28)
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    baked = bpy.data.meshes.new_from_object(obj.evaluated_get(deps))
    obj.modifiers.clear()
    old = obj.data
    obj.data = baked
    bpy.data.meshes.remove(old)
    for cutter in cutters:
        bpy.data.objects.remove(cutter, do_unlink=True)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.faces.index_update()
    orient_outward(bm)
    bm.to_mesh(obj.data)
    bm.free()
    for poly in obj.data.polygons:
        poly.use_smooth = True
    obj.data.set_sharp_from_angle(angle=math.radians(38))


WHEEL_POS = (("wheel_fl", -0.80, 1.32), ("wheel_fr", 0.80, 1.32),
             ("wheel_rl", -0.80, -1.28), ("wheel_rr", 0.80, -1.28))
WHEEL_Z = 0.37


def _build_wheel(b, side, tire, rim, dark, steel, centre=(0, 0, 0), axis_up=False):
    """Knobbly off-road tyre with a dished five-spoke rim. side: +1 = outer face on +X."""
    tyre_profile = [(-0.125, 0.235), (-0.145, 0.30), (-0.135, 0.345), (-0.09, 0.362),
                    (0.09, 0.362), (0.135, 0.345), (0.145, 0.30), (0.125, 0.235)]
    wb = Builder("tmp") if axis_up else b
    c = Vector((0, 0, 0)) if axis_up else Vector(centre)
    _lathe_x(wb, tyre_profile, tire, segments=24, centre=c)
    # tread blocks, staggered left/right
    for i in range(24):
        a = math.tau * (i + 0.5) / 24
        rot = Matrix.Rotation(a, 4, "X")
        x = 0.062 if i % 2 == 0 else -0.062
        wb.box((0.115, 0.062, 0.03), c + rot @ Vector((x, 0, 0.365)), tire, rot)
        if i % 3 == 0:
            for sx in (-1, 1):
                wb.box((0.03, 0.05, 0.05), c + rot @ Vector((sx * 0.142, 0, 0.325)), tire, rot)
    # rim barrel + dish
    rim_profile = [(-0.125, 0.235), (0.125, 0.235), (0.118, 0.215), (0.06, 0.20)]
    if side < 0:
        rim_profile = [(-x, r) for x, r in rim_profile]
    _lathe_x(wb, rim_profile, rim, segments=16, centre=c)
    wb.cylinder(0.20, 0.02, c + Vector((side * 0.02, 0, 0)), dark, axis="X", segments=16)  # brake/backing
    for i in range(5):
        a = math.tau * i / 5
        rot = Matrix.Rotation(a, 4, "X")
        wb.box((0.035, 0.06, 0.20), c + rot @ Vector((side * 0.075, 0, 0.115)), rim, rot)
    wb.cylinder(0.065, 0.06, c + Vector((side * 0.085, 0, 0)), rim, axis="X", segments=10)
    wb.cylinder(0.03, 0.03, c + Vector((side * 0.125, 0, 0)), steel, axis="X", segments=8)
    for i in range(5):
        a = math.tau * (i + 0.5) / 5
        wb.cylinder(0.011, 0.02, c + Vector((side * 0.118, math.cos(a) * 0.045, math.sin(a) * 0.045)),
                    steel, axis="X", segments=5)
    if axis_up:  # lay the wheel flat (spare in the load bed)
        rot = Matrix.Translation(Vector(centre)) @ Matrix.Rotation(math.radians(90), 4, "Y")
        wb.bm.transform(rot)
        tmp_mesh = bpy.data.meshes.new("tmp")
        wb.bm.to_mesh(tmp_mesh)
        wb.bm.free()
        offset = len(b.mats)
        for m in wb.mats:
            b._mi(m)
        remap = [b.mats.index(m) for m in wb.mats]
        start = len(b.bm.faces)
        b.bm.from_mesh(tmp_mesh)
        b.bm.faces.ensure_lookup_table()
        for f in b.bm.faces[start:]:
            f.material_index = remap[f.material_index]
        bpy.data.meshes.remove(tmp_mesh)


def build_car():
    """Rally-raid pickup: cab, open load bed with spares, roll bar, bull bar."""
    reset()
    paint = mat("car_paint", (0.035, 0.27, 0.36), rough=0.38, metal=0.15)
    cream = mat("car_cream", (0.92, 0.87, 0.76), rough=0.5)
    accent = mat("car_accent", (0.95, 0.42, 0.06), rough=0.5)
    dark = mat("car_trim", (0.05, 0.05, 0.055), rough=0.85)
    glass = mat("car_glass", (0.05, 0.09, 0.12), rough=0.08, metal=0.5)
    tire = mat("car_tire", (0.035, 0.035, 0.04), rough=0.95)
    rim = mat("car_rim", (0.90, 0.87, 0.80), rough=0.45)
    lamp = mat("car_lamp", (1.0, 0.94, 0.72), rough=0.25, emit=2.5)
    amber = mat("car_amber", (1.0, 0.55, 0.05), rough=0.3, emit=1.2)
    tail = mat("car_tail", (0.9, 0.05, 0.03), rough=0.3, emit=1.6)
    steel = mat("car_steel", (0.30, 0.30, 0.32), rough=0.45, metal=0.8)
    chrome = mat("car_chrome", (0.80, 0.80, 0.82), rough=0.2, metal=1.0)
    plate = mat("car_plate", (0.96, 0.96, 0.94), rough=0.6)
    seat = mat("car_seat", (0.16, 0.10, 0.07), rough=0.9)

    # ---------------------------------------------------------- body shell
    stations = [  # y, half width, z bottom, z belt, z top
        (-2.08, 0.80, 0.50, 0.66, 0.92),
        (-1.95, 0.86, 0.38, 0.64, 0.98),
        (-0.60, 0.88, 0.32, 0.64, 1.00),
        (0.80, 0.88, 0.32, 0.64, 0.99),
        (1.50, 0.87, 0.34, 0.63, 0.93),
        (1.95, 0.85, 0.40, 0.62, 0.87),
        (2.10, 0.78, 0.48, 0.62, 0.80),
    ]

    def section(y, w, zb, zm, zt):
        half = [(0.86 * w, zb), (w, zb + 0.07), (w, zm + 0.12), (0.95 * w, zt - 0.05), (0.84 * w, zt)]
        pts = [Vector((x, y, z)) for x, z in half]
        pts += [Vector((-x, y, z)) for x, z in reversed(half)]
        return pts

    shell = Builder("car_body")
    shell.loft([section(*s) for s in stations], paint)
    body = shell.finish()

    cutters = []
    for _name, x, y in WHEEL_POS:
        cb = Builder("cutter")
        cb.cylinder(0.47, 0.60, (x * 1.12, y, WHEEL_Z + 0.02), paint, axis="X", segments=24)
        cutters.append(cb.finish())
    _smooth_shell(body, cutters)

    # cab
    cab = Builder("car_cab")
    low = [Vector((-0.83, 0.84, 0.985)), Vector((0.83, 0.84, 0.985)), Vector((0.83, -0.62, 0.985)), Vector((-0.83, -0.62, 0.985))]
    mid = [Vector((-0.80, 0.70, 1.08)), Vector((0.80, 0.70, 1.08)), Vector((0.80, -0.62, 1.08)), Vector((-0.80, -0.62, 1.08))]
    top = [Vector((-0.68, 0.20, 1.50)), Vector((0.68, 0.20, 1.50)), Vector((0.68, -0.56, 1.50)), Vector((-0.68, -0.56, 1.50))]
    crown = [Vector((-0.58, 0.10, 1.53)), Vector((0.58, 0.10, 1.53)), Vector((0.58, -0.48, 1.53)), Vector((-0.58, -0.48, 1.53))]
    cab.loft([low, mid, top, crown], paint)
    cab_obj = cab.finish()
    _smooth_shell(cab_obj, bevel=0.03)

    # ------------------------------------------------------------- details
    b = Builder("car_details")

    # glazing (floats just above the cab skin) with rubber seals
    for corners in ((mid[0], mid[1], top[1], top[0]),      # windscreen
                    (mid[2], mid[3], top[3], top[2])):     # rear window
        _panel(b, corners, dark, inset=0.035, lift=0.008)
        _panel(b, corners, glass, inset=0.06, lift=0.014)
    for sx in (-1, 1):
        m0 = Vector((sx * 0.80, 0.70, 1.08))
        m1 = Vector((sx * 0.80, -0.62, 1.08))
        t0 = Vector((sx * 0.68, 0.20, 1.50))
        t1 = Vector((sx * 0.68, -0.56, 1.50))
        split_m = m0.lerp(m1, 0.60)
        split_t = t0.lerp(t1, 0.56)
        _panel(b, (m0, split_m, split_t, t0), dark, inset=0.03, lift=0.008)
        _panel(b, (m0, split_m, split_t, t0), glass, inset=0.055, lift=0.014)
        _panel(b, (split_m, m1, t1, split_t), dark, inset=0.03, lift=0.008)
        _panel(b, (split_m, m1, t1, split_t), glass, inset=0.055, lift=0.014)
        # door: shut lines, handle, mirror, rally roundel
        for y in (0.78, -0.42):
            b.box((0.008, 0.012, 0.60), (sx * 0.884, y, 0.70), dark)
        b.box((0.008, 1.20, 0.012), (sx * 0.884, 0.18, 0.40), dark)
        b.box((0.02, 0.13, 0.03), (sx * 0.888, -0.26, 0.90), chrome)
        _tube(b, (sx * 0.82, 0.72, 1.06), (sx * 1.00, 0.76, 1.14), 0.015, dark, 6)
        b.box((0.05, 0.09, 0.15), (sx * 1.02, 0.77, 1.17), dark)
        b.box((0.012, 0.07, 0.12), (sx * 1.02, 0.722, 1.17), chrome)
        b.cylinder(0.19, 0.012, (sx * 0.886, 0.18, 0.74), plate, axis="X", segments=18)
        b.box((0.014, 0.05, 0.20), (sx * 0.888, 0.18, 0.74), dark)  # "1"
        # two-tone flash along the flank
        b.box((0.010, 3.10, 0.07), (sx * 0.884, -0.10, 0.905), cream)
        b.box((0.011, 3.10, 0.025), (sx * 0.885, -0.10, 0.855), accent)
        # rock sliders / side steps
        _tube(b, (sx * 0.90, 0.72, 0.36), (sx * 0.90, -0.70, 0.36), 0.04, steel, 8)
        for y in (0.55, -0.05, -0.55):
            _tube(b, (sx * 0.90, y, 0.36), (sx * 0.74, y, 0.40), 0.025, steel, 6)
        # wheel-arch flares, liners, mud flaps
        for _n, wx, wy in WHEEL_POS:
            if wx * sx < 0:
                continue
            _arc_flare(b, sx, wy, WHEEL_Z + 0.02, 0.47, 0.545, 0.80, 0.955, dark)
            b.box((0.36, 1.00, 0.50), (sx * 0.48, wy, 0.57), dark)
            b.box((0.025, 0.30, 0.30), (sx * 0.80, wy - 0.53, 0.30), dark)
            b.box((0.027, 0.20, 0.06), (sx * 0.80, wy - 0.535, 0.36), accent)
        # snorkel on the driver's side only
        if sx > 0:
            b.box((0.09, 0.22, 0.09), (0.93, 1.02, 0.95), dark)
            _tube(b, (0.93, 0.95, 0.97), (0.84, 0.46, 1.50), 0.045, dark, 8)
            b.box((0.10, 0.14, 0.14), (0.84, 0.47, 1.58), dark)

    # roof: cream top, antenna, light bar
    b.face([v + Vector((0, 0, 0.006)) for v in crown], cream, normal=(0, 0, 1))
    _tube(b, (-0.45, -0.40, 1.53), (-0.50, -0.62, 2.15), 0.008, dark, 5)
    b.box((1.10, 0.10, 0.035), (0, 0.19, 1.555), steel)
    for sx in (-0.50, 0.50):
        b.box((0.04, 0.08, 0.07), (sx, 0.19, 1.52), steel)
    b.box((1.04, 0.11, 0.10), (0, 0.21, 1.62), dark)
    for i in range(6):
        b.box((0.145, 0.02, 0.075), (-0.43 + i * 0.172, 0.27, 1.62), lamp)

    # bonnet: stripes, vents, washer jets, wipers
    def top_z(y):
        for (y0, _w0, _a, _b, z0), (y1, _w1, _c, _d, z1) in zip(stations, stations[1:]):
            if y0 <= y <= y1:
                return z0 + (z1 - z0) * (y - y0) / (y1 - y0)
        return stations[-1][4]

    for sx, width, m in ((-0.17, 0.15, cream), (0.17, 0.15, cream), (0.0, 0.05, accent)):
        ys = [0.86, 1.50, 1.95, 2.085]
        for y0, y1 in zip(ys, ys[1:]):
            b.face([Vector((sx - width / 2, y0, top_z(y0) + 0.007)), Vector((sx + width / 2, y0, top_z(y0) + 0.007)),
                    Vector((sx + width / 2, y1, top_z(y1) + 0.007)), Vector((sx - width / 2, y1, top_z(y1) + 0.007))], m, normal=(0, 0, 1))
    for sx in (-0.52, 0.52):
        for i in range(4):
            y = 1.05 + i * 0.09
            b.box((0.26, 0.035, 0.02), (sx, y, top_z(y) + 0.012), dark, Matrix.Rotation(-0.35, 4, "X"))
        _tube(b, (sx * 0.6, 0.80, 1.00), (sx * 0.6 - 0.30, 0.72, 1.09), 0.01, dark, 5)  # wiper
    # bonnet pins
    for sx in (-0.60, 0.60):
        b.cylinder(0.025, 0.02, (sx, 1.88, top_z(1.88) + 0.012), chrome, segments=8)

    # nose: grille, headlights, indicators, bumper, winch, bull bar, skid plate
    b.box((0.86, 0.04, 0.20), (0, 2.105, 0.69), dark)
    for i in range(5):
        b.box((0.80, 0.02, 0.014), (0, 2.13, 0.615 + i * 0.038), chrome)
    for sx in (-0.58, 0.58):
        b.cylinder(0.105, 0.05, (sx, 2.085, 0.70), chrome, axis="Y", segments=14)
        b.cylinder(0.085, 0.06, (sx, 2.09, 0.70), lamp, axis="Y", segments=14)
        b.box((0.10, 0.04, 0.05), (sx * 1.22, 2.02, 0.72), amber)
    b.box((1.70, 0.22, 0.17), (0, 2.14, 0.47), dark)
    b.box((1.20, 0.05, 0.05), (0, 2.26, 0.47), steel)
    b.box((0.40, 0.14, 0.12), (0, 2.21, 0.56), steel)       # winch
    b.cylinder(0.05, 0.26, (0, 2.24, 0.57), dark, axis="X", segments=8)
    b.box((0.34, 0.012, 0.09), (0, 2.262, 0.40), plate)
    for sx in (-0.70, 0.70):
        b.box((0.05, 0.10, 0.05), (sx, 2.27, 0.42), accent)  # tow eyes
    for sx in (-0.36, 0.36):
        _tube(b, (sx, 2.24, 0.42), (sx, 2.32, 0.80), 0.03, steel, 8)
        _tube(b, (sx, 2.32, 0.80), (sx, 2.24, 0.98), 0.03, steel, 8)
        b.cylinder(0.115, 0.09, (sx * 0.62, 2.36, 0.93), dark, axis="Y", segments=12, cap_mat=lamp)
    _tube(b, (-0.36, 2.32, 0.80), (0.36, 2.32, 0.80), 0.03, steel, 8)
    _tube(b, (-0.36, 2.24, 0.98), (0.36, 2.24, 0.98), 0.03, steel, 8)
    b.box((1.05, 0.62, 0.035), (0, 1.86, 0.33), steel, Matrix.Rotation(0.16, 4, "X"))

    # load bed: floor, walls, tailgate, roll bar
    b.box((1.36, 1.30, 0.02), (0, -1.32, 1.0), dark)
    for sx in (-1, 1):
        b.box((0.09, 1.38, 0.25), (sx * 0.72, -1.31, 1.11), paint)
        b.box((0.10, 1.38, 0.02), (sx * 0.72, -1.31, 1.24), dark)
    b.box((1.52, 0.07, 0.25), (0, -2.0, 1.11), paint)
    b.box((1.52, 0.08, 0.02), (0, -2.0, 1.24), dark)
    b.box((1.36, 0.06, 0.25), (0, -0.66, 1.11), dark)
    for sx in (-0.70, 0.70):
        _tube(b, (sx, -0.74, 1.0), (sx * 0.93, -0.74, 1.56), 0.035, steel, 8)
        _tube(b, (sx * 0.93, -0.74, 1.56), (sx * 0.97, -1.30, 1.25), 0.03, steel, 8)
    _tube(b, (-0.66, -0.74, 1.56), (0.66, -0.74, 1.56), 0.035, steel, 8)
    for sx in (-0.42, -0.14, 0.14, 0.42):
        b.cylinder(0.095, 0.08, (sx, -0.72, 1.67), dark, axis="Y", segments=10, cap_mat=lamp)

    # rally kit carried in the bed; a separate object so the game can hide it when hauling cargo
    gear = Builder("car_bed_gear")
    _build_wheel(gear, 1, tire, rim, dark, steel, centre=(-0.26, -1.52, 1.16), axis_up=True)
    for i, sx in enumerate((0.30, 0.52)):
        gear.box((0.17, 0.36, 0.44), (sx, -1.72, 1.23), accent if i == 0 else mat("car_can", (0.30, 0.34, 0.20), rough=0.7))
        gear.box((0.05, 0.05, 0.05), (sx, -1.60, 1.47), dark)
        gear.box((0.03, 0.18, 0.03), (sx, -1.74, 1.47), dark)
    gear.box((0.50, 0.42, 0.26), (0.40, -1.10, 1.14), steel)        # tool box
    gear.box((0.52, 0.44, 0.02), (0.40, -1.10, 1.275), dark)
    gear.finish()

    # tail: lights, bumper, plate, exhaust, hitch
    for sx in (-0.70, 0.70):
        b.box((0.16, 0.03, 0.20), (sx, -2.085, 0.80), tail)
        b.box((0.16, 0.032, 0.05), (sx, -2.086, 0.69), amber)
        b.box((0.16, 0.032, 0.04), (sx, -2.086, 0.92), plate)
    b.box((1.10, 0.012, 0.30), (0, -2.092, 0.80), cream)
    b.box((0.36, 0.014, 0.10), (0, -2.096, 0.76), plate)
    b.box((1.72, 0.20, 0.14), (0, -2.10, 0.50), dark)
    b.box((1.30, 0.21, 0.03), (0, -2.11, 0.575), steel)
    b.box((0.08, 0.16, 0.08), (0, -2.22, 0.44), steel)
    _tube(b, (0.52, -1.80, 0.34), (0.58, -2.20, 0.36), 0.04, steel, 8)

    # underside: chassis rails, axles, diffs, shocks, interior seats seen through the glass
    for sx in (-0.40, 0.40):
        b.box((0.08, 3.7, 0.10), (sx, 0.0, 0.34), dark)
    for wy in (1.32, -1.28):
        _tube(b, (-0.70, wy, WHEEL_Z), (0.70, wy, WHEEL_Z), 0.05, steel, 8)
        b.cylinder(0.13, 0.20, (0.1, wy, WHEEL_Z), steel, axis="X", segments=10)
        for sx in (-0.55, 0.55):
            _tube(b, (sx, wy + 0.10, WHEEL_Z + 0.03), (sx * 0.95, wy + 0.16, 0.78), 0.035, accent, 8)
    for sx in (-0.36, 0.36):
        b.box((0.42, 0.44, 0.14), (sx, -0.12, 1.02), seat)
        b.box((0.42, 0.12, 0.52), (sx, -0.40, 1.22), seat)
    b.finish()

    for name, x, y in WHEEL_POS:
        w = Builder(name)
        _build_wheel(w, 1 if x > 0 else -1, tire, rim, dark, steel)
        obj = w.finish()
        obj.location = (x, y, WHEEL_Z)
    export("car")


# ----------------------------------------------------------------- rocks ---
def build_rocks():
    reset()
    rock = mat("rock", (0.60, 0.50, 0.39), rough=0.95)
    rnd = random.Random(3)
    for v in range(4):
        bm = bmesh.new()
        bmesh.ops.create_icosphere(bm, subdivisions=2, radius=1.0)
        stretch = Vector((rnd.uniform(0.8, 1.5), rnd.uniform(0.8, 1.5), rnd.uniform(0.55, 1.0)))
        if v == 3:  # tall slab
            stretch = Vector((0.7, 1.1, 1.7))
        lean = Matrix.Rotation(rnd.uniform(-0.3, 0.3), 3, "X") @ Matrix.Rotation(rnd.uniform(-0.3, 0.3), 3, "Y")
        for vert in bm.verts:
            n = vert.co.normalized()
            vert.co = n * (1.0 + rnd.uniform(-0.22, 0.22))
            # chiselled planes
            for axis_dir in (Vector((0.6, 0.2, 0.77)), Vector((-0.5, 0.6, 0.62)), Vector((0.1, -0.8, 0.59))):
                d = vert.co.dot(axis_dir)
                if d > 0.72:
                    vert.co -= axis_dir * (d - 0.72)
            vert.co = lean @ Vector((vert.co.x * stretch.x, vert.co.y * stretch.y, vert.co.z * stretch.z))
            vert.co.z = max(vert.co.z, -0.3 * stretch.z)
        bmesh.ops.dissolve_limit(bm, angle_limit=math.radians(14), verts=bm.verts, edges=bm.edges)
        bmesh.ops.triangulate(bm, faces=bm.faces)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
        mesh = bpy.data.meshes.new(f"rock_{v}")
        bm.to_mesh(mesh)
        bm.free()
        mesh.materials.append(rock)
        obj = bpy.data.objects.new(f"rock_{v}", mesh)
        obj.location = (v * 4.0, 0, 0)
        bpy.context.scene.collection.objects.link(obj)
    export("rocks")


# ---------------------------------------------------------------- shrubs ---
def build_shrubs():
    reset()
    leaf = mat("shrub", (0.21, 0.19, 0.09), rough=1.0, double=True)
    leaf2 = mat("shrub_dry", (0.36, 0.29, 0.14), rough=1.0, double=True)
    rnd = random.Random(11)
    for v in range(3):
        b = Builder(f"shrub_{v}")
        blades = (9, 13, 7)[v]
        height = (0.9, 0.6, 1.3)[v]
        for i in range(blades):
            a = math.tau * i / blades + rnd.uniform(-0.3, 0.3)
            lean = rnd.uniform(0.15, 0.75)
            h = height * rnd.uniform(0.6, 1.1)
            width = rnd.uniform(0.05, 0.09)
            out = Vector((math.cos(a), math.sin(a), 0))
            side = Vector((-math.sin(a), math.cos(a), 0))
            base = out * 0.05
            mid = out * (0.05 + lean * h * 0.45) + Vector((0, 0, h * 0.6))
            tip = out * (0.05 + lean * h) + Vector((0, 0, h))
            m = leaf if rnd.random() < 0.7 else leaf2
            b.face([base - side * width, base + side * width, mid + side * width * 0.7, mid - side * width * 0.7], m)
            b.face([mid - side * width * 0.7, mid + side * width * 0.7, tip], m)
        obj = b.finish()
        obj.location = (v * 2.0, 0, 0)
    export("shrubs")


# ------------------------------------------------------------- power pole ---
def build_pole():
    reset()
    wood = mat("pole_wood", (0.20, 0.15, 0.11), rough=0.95)
    iso = mat("pole_insulator", (0.55, 0.62, 0.60), rough=0.4)
    b = Builder("power_pole")
    b.cylinder(0.14, 9.6, (0, 0, 4.0), wood, segments=7, radius2=0.09)
    b.box((2.5, 0.12, 0.14), (0, 0.08, 8.0), wood)
    b.box((1.5, 0.10, 0.12), (0, 0.08, 7.2), wood)
    for sx in (-1, 1):
        b.box((0.07, 0.07, 1.0), (sx * 0.42, 0.08, 7.62), wood, Matrix.Rotation(sx * 0.75, 4, "Y"))
    for x, z in ((-1.1, 8.0), (1.1, 8.0), (-0.65, 7.2), (0.65, 7.2)):
        b.cylinder(0.05, 0.16, (x, 0.08, z + 0.15), iso, segments=6)
    b.finish()
    export("power_pole")


# --------------------------------------------------------------- markers ---
def build_markers():
    reset()
    white = mat("marker_white", (0.92, 0.90, 0.85), rough=0.8)
    red = mat("marker_red", (0.82, 0.16, 0.08), rough=0.7)
    cloth = mat("marker_flag", (0.95, 0.38, 0.06), rough=0.9, double=True)
    b = Builder("gate_flag")
    b.cylinder(0.05, 4.4, (0, 0, 2.2), white, segments=6)
    b.cylinder(0.35, 0.30, (0, 0, 0.15), red, segments=10)
    b.face([Vector((0.05, 0, 4.35)), Vector((0.05, 0, 3.25)), Vector((1.55, 0, 3.8))], cloth)
    b.finish()

    p = Builder("route_post")
    p.box((0.14, 0.14, 1.0), (0, 0, 0.5), white)
    p.box((0.16, 0.16, 0.30), (0, 0, 1.10), red)
    obj = p.finish()
    obj.location = (3, 0, 0)

    f = Builder("finish_banner")
    for sx in (-1, 1):
        f.cylinder(0.10, 5.6, (sx * 8.0, 0, 2.8), white, segments=8)
        f.cylinder(0.45, 0.35, (sx * 8.0, 0, 0.17), red, segments=10)
    cells = 16
    cw = 16.0 / cells
    black = mat("marker_black", (0.05, 0.05, 0.05), rough=0.9, double=True)
    white2 = mat("marker_white2", (0.95, 0.95, 0.95), rough=0.9, double=True)
    for i in range(cells):
        for j in range(2):
            x0 = -8.0 + i * cw
            z0 = 4.6 + j * 0.5
            f.face([Vector((x0, 0, z0)), Vector((x0 + cw, 0, z0)), Vector((x0 + cw, 0, z0 + 0.5)),
                    Vector((x0, 0, z0 + 0.5))], black if (i + j) % 2 == 0 else white2)
    obj = f.finish()
    obj.location = (0, 6, 0)
    export("markers")


# ---------------------------------------------------------------- places ---
def _shed(b, size, loc, wall, roof, trim, door=None):
    """Simple pitched-roof building. size = (width x, depth y, wall height)."""
    w, d, h = size
    x, y, z = loc
    b.box((w, d, h), (x, y, z + h / 2), wall)
    rise = w * 0.22
    for sy in (-1, 1):
        b.face([Vector((x - w / 2, y + sy * d / 2, z + h)), Vector((x + w / 2, y + sy * d / 2, z + h)),
                Vector((x, y + sy * d / 2, z + h + rise))], wall, normal=(0, sy, 0))
    over = 0.35
    for sx in (-1, 1):
        b.loft([[Vector((x, y - d / 2 - over, z + h + rise + 0.06)), Vector((x + sx * (w / 2 + over), y - d / 2 - over, z + h - 0.10)),
                 Vector((x + sx * (w / 2 + over), y - d / 2 - over, z + h - 0.02)), Vector((x, y - d / 2 - over, z + h + rise + 0.16))],
                [Vector((x, y + d / 2 + over, z + h + rise + 0.06)), Vector((x + sx * (w / 2 + over), y + d / 2 + over, z + h - 0.10)),
                 Vector((x + sx * (w / 2 + over), y + d / 2 + over, z + h - 0.02)), Vector((x, y + d / 2 + over, z + h + rise + 0.16))]], roof)
    # corrugation ribs
    n = int(w / 0.8)
    for i in range(n + 1):
        px = x - w / 2 + i * w / n
        for sy in (-1, 1):
            b.box((0.07, 0.05, h), (px, y + sy * (d / 2 + 0.02), z + h / 2), trim)
    if door is not None:
        dw, dh = door
        b.box((dw + 0.3, 0.08, dh + 0.15), (x, y + d / 2 + 0.03, z + dh / 2 + 0.07), trim)
        b.box((dw, 0.10, dh), (x, y + d / 2 + 0.05, z + dh / 2), mat("place_door", (0.10, 0.11, 0.13), rough=0.8))
        for i in range(1, 5):
            b.box((dw, 0.12, 0.04), (x, y + d / 2 + 0.05, z + dh * i / 5), trim)


def _crate_stack(b, loc, wood, dark_wood, layout=((0, 0, 0), (1.0, 0.1, 0), (0.5, 0.05, 1))):
    for ox, oy, level in layout:
        c = Vector(loc) + Vector((ox, oy, 0.45 + level * 0.9))
        b.box((0.9, 0.9, 0.9), c, wood)
        for sx in (-1, 1):
            for sz in (-1, 1):
                b.box((0.08, 0.94, 0.08), c + Vector((sx * 0.43, 0, sz * 0.43)), dark_wood)
                b.box((0.94, 0.08, 0.08), c + Vector((0, sx * 0.43, sz * 0.43)), dark_wood)


def _barrel(b, loc, color):
    x, y, z = loc
    b.cylinder(0.30, 0.88, (x, y, z + 0.44), color, segments=10)
    for dz in (0.2, 0.68):
        b.cylinder(0.32, 0.05, (x, y, z + dz), mat("place_steel", (0.33, 0.34, 0.36), rough=0.5, metal=0.6), segments=10)


def _sign(b, loc, post, board):
    x, y, z = loc
    for sx in (-1.1, 1.1):
        b.cylinder(0.07, 3.4, (x + sx, y, z + 1.7), post, segments=6)
    b.box((2.9, 0.10, 1.0), (x, y, z + 2.9), board)
    b.box((2.5, 0.12, 0.16), (x, y, z + 3.1), mat("place_accent", (1.0, 0.31, 0.16), rough=0.6))
    b.box((1.8, 0.12, 0.10), (x, y, z + 2.75), mat("place_white", (0.93, 0.92, 0.88), rough=0.7))


def build_places():
    """One object per delivery location. Origin = centre of the parking pad, the
    truck stops there; buildings stand around it, leaving a 7 m clear circle."""
    reset()
    wall = mat("place_wall", (0.80, 0.74, 0.62), rough=0.9)
    wall_blue = mat("place_wall_blue", (0.30, 0.46, 0.52), rough=0.85)
    roof = mat("place_roof", (0.55, 0.22, 0.14), rough=0.8)
    roof_grey = mat("place_roof_grey", (0.42, 0.44, 0.46), rough=0.6, metal=0.3)
    trim = mat("place_trim", (0.22, 0.20, 0.18), rough=0.9)
    wood = mat("place_wood", (0.62, 0.45, 0.26), rough=0.9)
    dark_wood = mat("place_wood_dark", (0.36, 0.24, 0.14), rough=0.95)
    steel = mat("place_steel", (0.33, 0.34, 0.36), rough=0.5, metal=0.6)
    white = mat("place_white", (0.93, 0.92, 0.88), rough=0.7)
    accent = mat("place_accent", (1.0, 0.31, 0.16), rough=0.6)
    canvas = mat("place_canvas", (0.86, 0.80, 0.62), rough=1.0, double=True)
    canvas_red = mat("place_canvas_red", (0.75, 0.26, 0.16), rough=1.0, double=True)
    water = mat("place_water", (0.20, 0.50, 0.60), rough=0.2)
    board = mat("place_board", (0.10, 0.11, 0.13), rough=0.8)

    def pad(b):
        """Painted parking bay and corner bollards."""
        for sx in (-1, 1):
            b.box((0.18, 6.4, 0.03), (sx * 2.2, 0, 0.015), white)
        for sy in (-1, 1):
            b.box((4.58, 0.18, 0.03), (0, sy * 3.2, 0.015), white)
        for sx in (-1, 1):
            for sy in (-1, 1):
                b.cylinder(0.13, 0.9, (sx * 3.0, sy * 4.0, 0.45), accent, segments=8)
                b.cylinder(0.14, 0.14, (sx * 3.0, sy * 4.0, 0.62), white, segments=8)

    # --- central depot: big warehouse with loading dock
    b = Builder("place_depot")
    pad(b)
    _shed(b, (16.0, 9.0, 5.0), (0, -14.5, 0), wall, roof_grey, trim, door=(4.6, 3.8))
    b.box((16.0, 2.4, 0.9), (0, -8.9, 0.45), mat("place_concrete", (0.62, 0.60, 0.56), rough=0.95))
    b.box((6.0, 0.6, 0.9), (-10.5, -9.0, 0.3), mat("place_concrete", (0.62, 0.60, 0.56), rough=0.95), Matrix.Rotation(0.0, 4, "X"))
    _crate_stack(b, (-6.0, -8.9, 0.9), wood, dark_wood)
    _crate_stack(b, (5.2, -8.8, 0.9), wood, dark_wood, layout=((0, 0, 0), (1.0, 0, 0), (2.0, 0.1, 0), (0.5, 0, 1), (1.5, 0, 1)))
    _crate_stack(b, (9.5, 1.5, 0.0), wood, dark_wood)
    for i in range(4):
        _barrel(b, (-9.5 + (i % 2) * 0.7, 2.0 + (i // 2) * 0.7, 0), accent if i == 0 else steel)
    _sign(b, (9.0, -7.0, 0), trim, board)
    for sx in (-7.5, 7.5):  # floodlight masts
        b.cylinder(0.10, 8.0, (sx, 8.5, 4.0), steel, segments=6)
        b.box((1.2, 0.3, 0.4), (sx, 8.3, 8.1), trim)
        b.box((1.0, 0.05, 0.3), (sx, 8.14, 8.1), mat("place_lamp", (1.0, 0.95, 0.75), emit=2.0))
    b.finish()

    # --- fishing harbour: blue hut, drying racks, boats on the sand
    b = Builder("place_harbour")
    pad(b)
    _shed(b, (7.0, 5.5, 3.2), (-8.5, -11.0, 0), wall_blue, roof, trim, door=(2.2, 2.4))
    _shed(b, (4.5, 4.0, 2.6), (2.5, -12.5, 0), wall, roof, trim, door=(1.6, 2.1))
    for bx, by, rot in ((9.0, -5.0, 0.5), (11.5, 2.0, -0.3)):   # beached boats
        m = Matrix.Translation((bx, by, 0)) @ Matrix.Rotation(rot, 4, "Z")
        hull = [[m @ Vector((0, -2.6, 0.9))] * 4,
                [m @ Vector((-0.9, -1.3, 0.85)), m @ Vector((-0.55, -1.3, 0.1)), m @ Vector((0.55, -1.3, 0.1)), m @ Vector((0.9, -1.3, 0.85))],
                [m @ Vector((-1.0, 1.3, 0.8)), m @ Vector((-0.6, 1.3, 0.1)), m @ Vector((0.6, 1.3, 0.1)), m @ Vector((1.0, 1.3, 0.8))],
                [m @ Vector((-0.7, 2.3, 0.8)), m @ Vector((-0.4, 2.3, 0.3)), m @ Vector((0.4, 2.3, 0.3)), m @ Vector((0.7, 2.3, 0.8))]]
        hull[0] = [m @ Vector((-0.02, -2.6, 0.95)), m @ Vector((-0.02, -2.6, 0.5)), m @ Vector((0.02, -2.6, 0.5)), m @ Vector((0.02, -2.6, 0.95))]
        b.loft(hull, white if bx < 10 else accent)
        b.box((1.7, 0.25, 0.06), m @ Vector((0, 0.3, 0.62)), wood, Matrix.Rotation(rot, 4, "Z"))
        b.box((1.5, 0.25, 0.06), m @ Vector((0, -1.0, 0.62)), wood, Matrix.Rotation(rot, 4, "Z"))
    for i in range(3):   # net drying racks
        x0 = -11.0 + i * 0.1
        y0 = 1.5 + i * 2.6
        for sx in (0, 4.0):
            _tube(b, (x0 + sx, y0 - 0.5, 0), (x0 + sx, y0, 2.2), 0.05, dark_wood, 5)
            _tube(b, (x0 + sx, y0 + 0.5, 0), (x0 + sx, y0, 2.2), 0.05, dark_wood, 5)
        _tube(b, (x0, y0, 2.2), (x0 + 4.0, y0, 2.2), 0.04, dark_wood, 5)
        b.face([Vector((x0 + 0.2, y0, 2.15)), Vector((x0 + 3.8, y0, 2.15)), Vector((x0 + 3.6, y0 + 0.25, 0.5)), Vector((x0 + 0.4, y0 + 0.25, 0.5))], canvas)
    _crate_stack(b, (-3.0, -9.0, 0), wood, dark_wood, layout=((0, 0, 0), (1.0, 0.1, 0)))
    for i in range(3):
        _barrel(b, (6.5 + i * 0.75, -10.0, 0), wall_blue)
    _sign(b, (-9.5, -5.5, 0), trim, board)
    b.finish()

    # --- east outpost: canvas tents, fuel drums, watch tower
    b = Builder("place_outpost")
    pad(b)
    for tx, ty, tw, m in ((-8.5, -10.5, 6.0, canvas), (1.5, -12.0, 5.0, canvas_red)):
        d = 5.0
        ridge = 3.0
        for sx in (-1, 1):
            b.face([Vector((tx, ty - d / 2, ridge)), Vector((tx, ty + d / 2, ridge)),
                    Vector((tx + sx * tw / 2, ty + d / 2, 0.05)), Vector((tx + sx * tw / 2, ty - d / 2, 0.05))], m)
        b.face([Vector((tx - tw / 2, ty - d / 2, 0.05)), Vector((tx + tw / 2, ty - d / 2, 0.05)), Vector((tx, ty - d / 2, ridge))], m)
        for sy in (-1, 1):
            b.cylinder(0.06, ridge + 0.3, (tx, ty + sy * d / 2, (ridge + 0.3) / 2), dark_wood, segments=5)
        _tube(b, (tx, ty - d / 2, ridge), (tx, ty + d / 2, ridge), 0.05, dark_wood, 5)
    # watch tower
    tx, ty = 9.5, -8.5
    for sx in (-1, 1):
        for sy in (-1, 1):
            _tube(b, (tx + sx * 1.3, ty + sy * 1.3, 0), (tx + sx * 0.9, ty + sy * 0.9, 6.0), 0.09, dark_wood, 6)
    for z in (2.0, 4.0):
        for sx in (-1, 1):
            k = 1.3 - 0.4 * z / 6.0
            _tube(b, (tx + sx * k, ty - k, z), (tx + sx * k, ty + k, z), 0.05, dark_wood, 5)
            _tube(b, (tx - k, ty + sx * k, z), (tx + k, ty + sx * k, z), 0.05, dark_wood, 5)
    b.box((2.6, 2.6, 0.14), (tx, ty, 6.0), wood)
    for sx in (-1, 1):
        b.box((0.08, 2.6, 0.8), (tx + sx * 1.26, ty, 6.5), wood)
        b.box((2.6, 0.08, 0.8), (tx, ty + sx * 1.26, 6.5), wood)
        for sy in (-1, 1):
            b.cylinder(0.05, 1.9, (tx + sx * 1.2, ty + sy * 1.2, 7.0), dark_wood, segments=5)
    b.box((3.2, 3.2, 0.12), (tx, ty, 8.0), roof)
    _tube(b, (tx, ty, 8.0), (tx, ty, 10.2), 0.03, steel, 5)
    b.face([Vector((tx, ty, 10.2)), Vector((tx, ty, 9.5)), Vector((tx + 1.1, ty, 9.85))], canvas_red)
    for i in range(6):
        _barrel(b, (-10.5 + (i % 3) * 0.72, 3.0 + (i // 3) * 0.72, 0), accent if i % 2 else steel)
    _crate_stack(b, (8.0, 3.0, 0), wood, dark_wood)
    _sign(b, (-3.5, -8.5, 0), trim, board)
    b.finish()

    # --- radio camp: lattice mast with guy wires, equipment hut, dish
    b = Builder("place_radio")
    pad(b)
    _shed(b, (5.5, 4.5, 2.8), (-8.0, -10.5, 0), wall, roof_grey, trim, door=(1.5, 2.1))
    mx, my, mh = 7.0, -10.0, 22.0
    legs = [(-0.7, -0.7), (0.7, -0.7), (0.7, 0.7), (-0.7, 0.7)]
    for lx, ly in legs:
        _tube(b, (mx + lx, my + ly, 0), (mx + lx * 0.25, my + ly * 0.25, mh), 0.06, accent, 5)
    levels = 9
    for i in range(levels):
        z0 = mh * i / levels
        z1 = mh * (i + 1) / levels
        k0 = 1.0 - 0.75 * i / levels
        k1 = 1.0 - 0.75 * (i + 1) / levels
        for j in range(4):
            a = legs[j]
            c = legs[(j + 1) % 4]
            _tube(b, (mx + a[0] * k0, my + a[1] * k0, z0), (mx + c[0] * k1, my + c[1] * k1, z1), 0.03, white if i % 2 else accent, 4)
            _tube(b, (mx + a[0] * k1, my + a[1] * k1, z1), (mx + c[0] * k1, my + c[1] * k1, z1), 0.03, white if i % 2 else accent, 4)
    _tube(b, (mx, my, mh), (mx, my, mh + 3.0), 0.03, steel, 5)
    b.cylinder(0.14, 0.2, (mx, my, mh + 3.0), mat("place_beacon", (1.0, 0.1, 0.05), emit=3.0), segments=8)
    for ang in (0.4, 2.5, 4.6):
        _tube(b, (mx, my, mh * 0.7), (mx + math.cos(ang) * 9.0, my + math.sin(ang) * 9.0, 0), 0.015, trim, 4)
    # dish
    dx, dy = -1.0, -12.0
    b.cylinder(0.12, 2.2, (dx, dy, 1.1), steel, segments=6)
    dish_rot = Matrix.Translation((dx, dy, 2.4)) @ Matrix.Rotation(-0.9, 4, "X")
    ring = [dish_rot @ Vector((math.cos(math.tau * i / 12) * 1.3, math.sin(math.tau * i / 12) * 1.3, 0.35)) for i in range(12)]
    centre = dish_rot @ Vector((0, 0, 0))
    for i in range(12):
        b.face([centre, ring[i], ring[(i + 1) % 12]], mat("place_dish", (0.90, 0.90, 0.88), rough=0.5, double=True))
    _tube(b, centre, dish_rot @ Vector((0, 0, 1.2)), 0.03, steel, 4)
    b.box((1.2, 0.8, 1.0), (-11.5, 1.5, 0.5), steel)   # generator
    b.box((1.0, 0.6, 0.12), (-11.5, 1.5, 1.06), accent)
    _crate_stack(b, (9.5, 2.5, 0), wood, dark_wood, layout=((0, 0, 0), (1.0, 0.1, 0)))
    _sign(b, (-3.0, -8.5, 0), trim, board)
    b.finish()

    # --- dune wells: water tower, stone well, palm-thatch shelter
    b = Builder("place_wells")
    pad(b)
    tx, ty = -8.5, -10.5
    for i in range(4):
        a = math.tau * (i + 0.5) / 4
        _tube(b, (tx + math.cos(a) * 1.9, ty + math.sin(a) * 1.9, 0), (tx + math.cos(a) * 1.3, ty + math.sin(a) * 1.3, 6.0), 0.10, steel, 6)
        a2 = math.tau * (i + 1.5) / 4
        _tube(b, (tx + math.cos(a) * 1.8, ty + math.sin(a) * 1.8, 1.0), (tx + math.cos(a2) * 1.4, ty + math.sin(a2) * 1.4, 5.0), 0.04, steel, 4)
    b.cylinder(2.0, 2.8, (tx, ty, 7.4), wall_blue, segments=14)
    b.cylinder(2.08, 0.12, (tx, ty, 6.6), steel, segments=14)
    b.cylinder(2.08, 0.12, (tx, ty, 8.2), steel, segments=14)
    b.cylinder(2.15, 0.9, (tx, ty, 9.25), roof, segments=14, radius2=0.1)
    _tube(b, (tx + 1.0, ty + 1.9, 6.0), (tx + 1.0, ty + 2.0, 0.6), 0.06, steel, 5)
    # stone well
    wx, wy = 2.5, -11.0
    stone = mat("place_stone", (0.63, 0.58, 0.50), rough=1.0)
    for i in range(10):
        a = math.tau * i / 10
        b.box((0.85, 0.5, 0.9), (wx + math.cos(a) * 1.3, wy + math.sin(a) * 1.3, 0.45), stone, Matrix.Rotation(a + math.pi / 2, 4, "Z"))
    b.cylinder(1.15, 0.05, (wx, wy, 0.6), water, segments=12)
    for sx in (-1, 1):
        b.cylinder(0.08, 2.6, (wx + sx * 1.5, wy, 1.3), dark_wood, segments=5)
    _tube(b, (wx - 1.6, wy, 2.5), (wx + 1.6, wy, 2.5), 0.07, dark_wood, 6)
    _tube(b, (wx, wy, 2.5), (wx, wy, 1.2), 0.015, trim, 4)
    b.box((0.35, 0.35, 0.4), (wx, wy, 1.05), wood)
    # shelter
    sx0, sy0 = 9.5, -8.0
    for ax in (-1, 1):
        for ay in (-1, 1):
            b.cylinder(0.08, 2.9, (sx0 + ax * 2.0, sy0 + ay * 1.6, 1.45), dark_wood, segments=5)
    b.box((4.8, 4.0, 0.16), (sx0, sy0, 2.95), mat("place_thatch", (0.66, 0.55, 0.30), rough=1.0), Matrix.Rotation(0.12, 4, "Y"))
    _crate_stack(b, (sx0 - 1.0, sy0, 0), wood, dark_wood, layout=((0, 0, 0), (1.0, 0.1, 0)))
    for i in range(4):
        _barrel(b, (-11.0 + (i % 2) * 0.72, 2.0 + (i // 2) * 0.72, 0), wall_blue)
    _sign(b, (-3.5, -8.0, 0), trim, board)
    b.finish()

    # --- lot: just the bay, for deliveries to buildings that stand in a town
    b = Builder("place_lot")
    pad(b)
    _sign(b, (4.9, -3.4, 0), trim, board)
    _crate_stack(b, (-4.4, -3.6, 0), wood, dark_wood, layout=((0, 0, 0), (1.0, 0.1, 0)))
    b.finish()
    export("places")


def build_cargo():
    """Cargo crate (0.52 x 0.52 x 0.48 m), origin at its centre."""
    reset()
    wood = mat("cargo_wood", (0.70, 0.52, 0.30), rough=0.9)
    frame = mat("cargo_frame", (0.40, 0.27, 0.15), rough=0.95)
    band = mat("cargo_band", (1.0, 0.31, 0.16), rough=0.6)
    b = Builder("crate")
    w, d, h = 0.50, 0.50, 0.46
    b.box((w, d, h), (0, 0, 0), wood)
    for sx in (-1, 1):
        for sz in (-1, 1):
            b.box((0.05, d + 0.02, 0.05), (sx * (w / 2 - 0.015), 0, sz * (h / 2 - 0.015)), frame)
            b.box((w + 0.02, 0.05, 0.05), (0, sx * (d / 2 - 0.015), sz * (h / 2 - 0.015)), frame)
        for sy in (-1, 1):
            b.box((0.05, 0.05, h + 0.02), (sx * (w / 2 - 0.015), sy * (d / 2 - 0.015), 0), frame)
        b.box((0.012, 0.30, 0.04), (sx * (w / 2 + 0.004), 0, 0), frame, Matrix.Rotation(0.7, 4, "X"))
    b.box((0.10, d + 0.025, 0.012), (0, 0, h / 2 + 0.004), band)
    b.box((0.012, 0.10, h + 0.02), (0, d / 2 + 0.006, 0), band)
    b.box((0.012, 0.10, h + 0.02), (0, -d / 2 - 0.006, 0), band)
    b.finish()
    export("cargo")


# ------------------------------------------------------- rock formations ---
# Arches, caves and overhangs cannot exist in a heightfield, so they are sculpted here:
# a formation is a solid defined by a field (blobs of rock minus hollows, roughened by
# noise), turned into a mesh, relaxed and reduced to a low-poly surface.
def _noise3(x, y, z, scale, seed):
    lat = np.random.default_rng(seed).random((32, 32, 32))
    fx, fy, fz = x / scale, y / scale, z / scale
    ix, iy, iz = np.floor(fx).astype(int), np.floor(fy).astype(int), np.floor(fz).astype(int)
    tx, ty, tz = fx - ix, fy - iy, fz - iz
    tx, ty, tz = tx * tx * (3 - 2 * tx), ty * ty * (3 - 2 * ty), tz * tz * (3 - 2 * tz)

    def g(a, b, c):
        return lat[(ix + a) & 31, (iy + b) & 31, (iz + c) & 31]
    x00 = g(0, 0, 0) * (1 - tx) + g(1, 0, 0) * tx
    x10 = g(0, 1, 0) * (1 - tx) + g(1, 1, 0) * tx
    x01 = g(0, 0, 1) * (1 - tx) + g(1, 0, 1) * tx
    x11 = g(0, 1, 1) * (1 - tx) + g(1, 1, 1) * tx
    return (x00 * (1 - ty) + x10 * ty) * (1 - tz) + (x01 * (1 - ty) + x11 * ty) * tz


def _ellipsoid(x, y, z, centre, radii):
    """Rough signed distance in metres, positive inside."""
    q = np.sqrt(((x - centre[0]) / radii[0]) ** 2 + ((y - centre[1]) / radii[1]) ** 2
                + ((z - centre[2]) / radii[2]) ** 2)
    return (1.0 - q) * min(radii)


def _rock_solid(blobs, hollows, seed, top=None):
    def field(x, y, z):
        d = np.full(np.shape(x), -1e9)
        for centre, radii in blobs:
            d = np.maximum(d, _ellipsoid(x, y, z, centre, radii))
        # weathering: broad bulges, ribs that follow the bedding, small breaks
        d = d + 2.4 * (_noise3(x, y, z, 6.5, seed) - 0.5)
        d = d + 1.9 * (0.5 - np.abs(_noise3(x, y, z * 2.6, 3.4, seed + 1) - 0.5) * 2.0)
        d = d + 1.0 * (0.5 - np.abs(_noise3(x, y, z * 1.6, 1.5, seed + 2) - 0.5) * 2.0)
        for centre, radii in hollows:
            d = np.minimum(d, -_ellipsoid(x, y, z, centre, radii)
                           + 0.9 * (_noise3(x, y, z, 2.6, seed + 3) - 0.5))
        if top is not None:   # flat, walkable top
            d = np.minimum(d, top - z + 0.5 * (_noise3(x, y, z, 5.0, seed + 4) - 0.5))
        return d
    return field


def _sculpt(name, field, lo, hi, material, shade=None, voxel=0.4, faces=5000, location=(0, 0, 0)):
    xs = np.arange(lo[0], hi[0], voxel) + voxel / 2
    ys = np.arange(lo[1], hi[1], voxel) + voxel / 2
    zs = np.arange(lo[2], hi[2], voxel) + voxel / 2
    X, Y, Z = np.meshgrid(xs, ys, zs, indexing="ij")
    solid = np.pad(field(X, Y, Z) > 0.0, 1)
    index = {}
    verts = []
    quads = []

    def vert(i, j, k):
        key = (i, j, k)
        if key not in index:
            index[key] = len(verts)
            verts.append((lo[0] + (i - 1) * voxel, lo[1] + (j - 1) * voxel, lo[2] + (k - 1) * voxel))
        return index[key]

    corners = {   # face of a voxel towards each neighbour, counter-clockwise from outside
        (1, 0, 0): [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)],
        (-1, 0, 0): [(0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0)],
        (0, 1, 0): [(0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)],
        (0, -1, 0): [(0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1)],
        (0, 0, 1): [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)],
        (0, 0, -1): [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)],
    }
    for (a, b, c), ring in corners.items():
        neighbour = np.roll(solid, (-a, -b, -c), axis=(0, 1, 2))
        for i, j, k in np.argwhere(solid & ~neighbour):
            quads.append([vert(i + u, j + v, k + w) for u, v, w in ring])

    bm = bmesh.new()
    bverts = [bm.verts.new(v) for v in verts]
    for q in quads:
        try:
            bm.faces.new([bverts[i] for i in q])
        except ValueError:
            pass
    for _ in range(6):   # relax the voxel steps into a continuous surface
        bmesh.ops.smooth_vert(bm, verts=bm.verts, factor=0.5, use_axis_x=True, use_axis_y=True, use_axis_z=True)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    mesh = bpy.data.meshes.new(name)
    bm.to_mesh(mesh)
    bm.free()
    # vertex colour: how much daylight reaches the rock (dark inside caves and under arches)
    co = np.array([v.co[:] for v in mesh.vertices])
    light = np.ones(len(co)) if shade is None else np.clip(shade(co[:, 0], co[:, 1], co[:, 2]), 0.0, 1.0)
    attr = mesh.color_attributes.new("Col", "FLOAT_COLOR", "POINT")
    for i, value in enumerate(light):
        attr.data[i].color = (value, value, value, 1.0)
    mesh.polygons.foreach_set("use_smooth", [True] * len(mesh.polygons))
    mesh.materials.append(material)
    obj = bpy.data.objects.new(name, mesh)
    obj.location = location
    bpy.context.scene.collection.objects.link(obj)
    dec = obj.modifiers.new("lowpoly", "DECIMATE")
    dec.ratio = min(1.0, faces / (len(mesh.polygons) * 2.0))
    obj.modifiers.new("tris", "TRIANGULATE")
    print(f"  {name}: {len(mesh.polygons)} voxel faces -> about {faces} triangles")
    return obj


def build_cliffs():
    """Rock formations for the cliff coast. Front (the open, seaward side) is -Y; the origin
    sits at sea level."""
    reset()
    rock = mat("cliff_rock", (0.45, 0.45, 0.46), rough=0.9)

    # sea arch: a fin of rock with the sea broken through it
    hole = ((0.0, 0.0, -1.0), (6.6, 12.0, 8.2))
    _sculpt("rock_arch", _rock_solid(
        [((0.0, 0.0, 2.0), (14.0, 4.6, 12.5)), ((-10.5, 0.8, 0.0), (5.0, 5.2, 8.5)),
         ((10.0, -0.8, -1.0), (4.6, 4.8, 7.0)), ((2.0, 0.5, 11.0), (8.0, 3.6, 3.2))],
        [hole], seed=3),
        (-18, -8, -7), (18, 8, 17), rock,
        shade=lambda x, y, z: 1.0 - 0.6 * np.clip(_ellipsoid(x, y, z, hole[0], (8.0, 5.0, 9.6)) / 2.0, 0, 1),
        location=(0, 0, 0))

    # stack: what is left when an arch falls - a tall, leaning block with a turf cap
    _sculpt("rock_stack", _rock_solid(
        [((0.0, 0.0, 1.0), (5.6, 4.8, 9.0)), ((0.6, 0.3, 7.5), (4.4, 3.8, 5.5)),
         ((1.0, 0.4, 11.0), (3.6, 3.0, 3.0)), ((-4.4, 1.0, -1.0), (3.2, 3.0, 4.6)),
         ((3.6, -2.4, -1.5), (3.0, 2.6, 3.4))], [], seed=7, top=13.2),
        (-10, -8, -7), (10, 8, 16), rock, faces=3500, location=(40, 0, 0))

    # stump: a stack worn down almost to the waterline, washed over in heavy seas
    _sculpt("rock_stump", _rock_solid(
        [((0.0, 0.0, -1.0), (6.0, 4.6, 4.6)), ((-3.6, 1.6, -1.5), (3.4, 3.0, 4.0)),
         ((3.8, -1.0, -2.0), (3.0, 3.4, 3.4)), ((0.6, 0.4, 1.8), (2.6, 2.2, 2.6))], [], seed=13),
        (-10, -8, -7), (10, 8, 7), rock, faces=2200, location=(80, 0, 0))
    try:
        export("cliffs", export_vertex_color="ACTIVE", export_active_vertex_color_when_no_material=True)
    except TypeError:
        export("cliffs")




# ------------------------------------------------------------------ town ---
def _gable(b, size, loc, wall, roof, over=0.45, pitch=0.34):
    """House body with the ridge along X: eaves face the street (-Y) and the yard."""
    w, d, h = size
    x, y, z = loc
    rise = d * pitch
    b.box((w, d, h), (x, y, z + h / 2), wall)
    for sx in (-1, 1):
        b.face([Vector((x + sx * w / 2, y - d / 2, z + h)), Vector((x + sx * w / 2, y + d / 2, z + h)),
                Vector((x + sx * w / 2, y, z + h + rise))], wall, normal=(sx, 0, 0))
    drop = rise * over / (d / 2)
    for sy in (-1, 1):
        ring = lambda px: [Vector((px, y, z + h + rise + 0.04)), Vector((px, y + sy * (d / 2 + over), z + h - drop + 0.04)),
                           Vector((px, y + sy * (d / 2 + over), z + h - drop + 0.16)), Vector((px, y, z + h + rise + 0.18))]
        b.loft([ring(x - w / 2 - over), ring(x + w / 2 + over)], roof)


def _window(b, loc, w, h, facing, glass, frame):
    """Window on a wall; facing is 'x' or 'y' with sign, e.g. '-y' looks to the street."""
    x, y, z = loc
    if facing[1] == "y":
        b.box((w + 0.22, 0.10, h + 0.22), (x, y, z), frame)
        b.box((w, 0.14, h), (x, y, z), glass)
        b.box((0.06, 0.16, h), (x, y, z), frame)
    else:
        b.box((0.10, w + 0.22, h + 0.22), (x, y, z), frame)
        b.box((0.14, w, h), (x, y, z), glass)
        b.box((0.16, 0.06, h), (x, y, z), frame)


def _porch(b, w, y_wall, z, floor, post, roof, depth=2.2, height=2.5):
    b.box((w, depth, 0.32), (0, y_wall - depth / 2, z + 0.16), floor)
    b.box((1.6, 0.5, 0.16), (0, y_wall - depth - 0.25, z + 0.08), floor)
    n = max(2, int(w / 2.6))
    for i in range(n + 1):
        b.box((0.14, 0.14, height), (-w / 2 + 0.12 + i * (w - 0.24) / n, y_wall - depth + 0.12, z + 0.32 + height / 2), post)
    b.box((w + 0.4, depth + 0.5, 0.10), (0, y_wall - depth / 2 - 0.1, z + height + 0.52), roof, Matrix.Rotation(0.14, 4, "X"))
    for i in range(n):   # railing
        if i != n // 2:
            x0 = -w / 2 + 0.12 + (i + 0.5) * (w - 0.24) / n
            b.box(((w - 0.24) / n, 0.06, 0.08), (x0, y_wall - depth + 0.12, z + 1.15), post)


def _blob(b, centre, radii, material, rnd, segments=7, rings=4):
    """Low-poly lump (tree crown): a squashed, slightly irregular sphere."""
    cx, cy, cz = centre
    loops = []
    for r in range(1, rings):
        phi = math.pi * r / rings
        loop = []
        for i in range(segments):
            a = math.tau * (i + 0.5 * r) / segments
            k = rnd.uniform(0.82, 1.12)
            loop.append(Vector((cx + math.cos(a) * math.sin(phi) * radii[0] * k, cy + math.sin(a) * math.sin(phi) * radii[1] * k,
                                cz - math.cos(phi) * radii[2] * k)))
        loops.append(loop)
    bottom, top = Vector((cx, cy, cz - radii[2])), Vector((cx, cy, cz + radii[2]))
    for i in range(segments):
        j = (i + 1) % segments
        b.face([bottom, loops[0][j], loops[0][i]], material)
        b.face([top, loops[-1][i], loops[-1][j]], material)
        for r in range(len(loops) - 1):
            b.face([loops[r][i], loops[r][j], loops[r + 1][j]], material)
            b.face([loops[r][i], loops[r + 1][j], loops[r + 1][i]], material)


def build_town():
    """Buildings of a small American back-country town. Front (street side) is -Y, the
    origin is on the ground in the middle of the building."""
    reset()
    rnd = random.Random(23)
    white = mat("town_white", (0.88, 0.86, 0.80), rough=0.85)
    yellow = mat("town_yellow", (0.83, 0.72, 0.42), rough=0.85)
    blue = mat("town_blue", (0.42, 0.55, 0.62), rough=0.85)
    red = mat("town_red", (0.56, 0.17, 0.13), rough=0.85)
    barn_red = mat("town_barn", (0.50, 0.14, 0.11), rough=0.9)
    cream = mat("town_cream", (0.90, 0.85, 0.70), rough=0.7)
    old_wood = mat("town_old_wood", (0.45, 0.37, 0.28), rough=1.0)
    wood = mat("town_wood", (0.58, 0.43, 0.27), rough=0.9)
    shingle = mat("town_shingle", (0.28, 0.27, 0.29), rough=0.9)
    shingle_red = mat("town_shingle_red", (0.45, 0.22, 0.17), rough=0.9)
    tin = mat("town_tin", (0.55, 0.42, 0.33), rough=0.6, metal=0.35)
    alu = mat("town_alu", (0.74, 0.76, 0.77), rough=0.45, metal=0.5)
    block = mat("town_block", (0.62, 0.61, 0.58), rough=0.95)
    concrete = mat("town_concrete", (0.55, 0.54, 0.51), rough=0.95)
    dark = mat("town_dark", (0.12, 0.12, 0.13), rough=0.8)
    glass = mat("town_glass", (0.16, 0.25, 0.32), rough=0.15, metal=0.2)
    steel = mat("town_steel", (0.36, 0.37, 0.39), rough=0.5, metal=0.6)
    rust = mat("town_rust", (0.46, 0.25, 0.14), rough=0.95)
    teal = mat("town_teal", (0.25, 0.58, 0.56), rough=0.7)
    sign_red = mat("town_sign_red", (0.82, 0.16, 0.12), rough=0.6)
    rubber = mat("town_rubber", (0.07, 0.07, 0.08), rough=0.95)
    bark = mat("town_bark", (0.30, 0.22, 0.15), rough=1.0)
    leaf = mat("town_leaf", (0.24, 0.40, 0.16), rough=1.0)
    leaf_dry = mat("town_leaf_dry", (0.40, 0.44, 0.18), rough=1.0)
    needle = mat("town_needle", (0.13, 0.28, 0.17), rough=1.0)
    tan = mat("town_tan", (0.72, 0.62, 0.47), rough=0.9)
    galv = mat("town_galv", (0.62, 0.64, 0.64), rough=0.45, metal=0.55)
    sage = mat("town_sage", (0.38, 0.42, 0.24), rough=1.0)
    cactus = mat("town_cactus", (0.30, 0.44, 0.24), rough=0.9)
    spike = mat("town_yucca", (0.42, 0.50, 0.30), rough=1.0, double=True)
    bloom = mat("town_bloom", (0.92, 0.88, 0.70), rough=1.0)
    black = mat("town_black", (0.09, 0.09, 0.10), rough=0.7)
    hazard = mat("town_hazard", (0.88, 0.62, 0.10), rough=0.7)
    silo = mat("town_silo", (0.80, 0.78, 0.72), rough=0.9)
    pond = mat("town_pond", (0.20, 0.42, 0.46), rough=0.2)
    made = []

    def done(b):
        obj = b.finish()
        obj.location = (len(made) * 30.0, 0, 0)
        made.append(obj)

    # --- clapboard house with a full-width porch (three colours)
    for name, wall, roof in (("house_a", white, tin), ("house_a2", tan, tin), ("house_a3", yellow, shingle_red)):
        b = Builder("town_" + name)
        b.box((9.4, 6.9, 0.5), (0, 0.6, 0.25), concrete)
        _gable(b, (9.0, 6.5, 2.9), (0, 0.6, 0.5), wall, roof)
        _porch(b, 9.0, -2.65, 0.18, wood, white, roof)
        b.box((1.0, 0.12, 2.1), (0, -2.68, 1.55), dark)
        for wx in (-2.8, 2.8):
            _window(b, (wx, -2.66, 2.0), 1.2, 1.3, "-y", glass, white)
            _window(b, (wx, 3.86, 2.0), 1.2, 1.3, "+y", glass, white)
        for sx in (-1, 1):
            _window(b, (sx * 4.51, 0.6, 2.0), 1.2, 1.3, "+x", glass, white)
        b.box((0.8, 0.8, 2.4), (2.6, 1.6, 5.0), block)
        done(b)

    # --- two-storey farmhouse
    b = Builder("town_house_b")
    b.box((7.9, 7.4, 0.5), (0, 0.6, 0.25), concrete)
    _gable(b, (7.5, 7.0, 5.6), (0, 0.6, 0.5), cream, shingle_red, pitch=0.42)
    _porch(b, 7.5, -2.9, 0.18, wood, white, shingle_red)
    b.box((1.0, 0.12, 2.1), (-1.6, -2.93, 1.55), dark)
    for wz in (2.0, 4.7):
        for wx in (-2.2, 0.4, 2.4):
            if wz > 3 or wx > 0:
                _window(b, (wx, -2.91, wz), 1.0, 1.4, "-y", glass, white)
            _window(b, (wx, 4.11, wz), 1.0, 1.4, "+y", glass, white)
        for sx in (-1, 1):
            _window(b, (sx * 3.76, 0.6, wz), 1.0, 1.4, "+x", glass, white)
    b.box((0.9, 0.9, 2.6), (-2.2, 1.2, 8.4), red)
    done(b)

    # --- shack with a rusty tin roof
    b = Builder("town_house_c")
    b.box((6.0, 5.0, 2.5), (0, 0.5, 1.25), old_wood)
    b.box((6.8, 5.9, 0.10), (0, 0.5, 2.95), tin, Matrix.Rotation(-0.16, 4, "X"))
    b.box((6.0, 0.08, 0.9), (0, 2.96, 2.9), old_wood)
    b.box((0.9, 0.12, 1.95), (-1.2, -2.03, 0.98), dark)
    _window(b, (1.4, -2.02, 1.5), 1.0, 1.0, "-y", glass, wood)
    b.box((3.0, 1.6, 0.14), (1.4, -2.8, 0.07), wood)
    b.box((2.4, 2.0, 1.9), (-4.1, 1.5, 0.95), old_wood)
    b.box((2.7, 2.3, 0.08), (-4.1, 1.5, 2.0), tin, Matrix.Rotation(0.12, 4, "Y"))
    _barrel(b, (3.4, -2.3, 0), rust)
    done(b)

    # --- mobile home
    for name, band in (("trailer", teal), ("trailer2", sign_red)):
        b = Builder("town_" + name)
        b.box((11.6, 3.2, 0.5), (0, 0, 0.25), dark)
        b.box((12.0, 3.5, 2.5), (0, 0, 1.75), alu)
        b.box((12.04, 3.54, 0.45), (0, 0, 1.3), band)
        b.box((12.2, 3.7, 0.14), (0, 0, 3.07), white)
        b.box((0.9, 0.1, 1.9), (-2.0, -1.78, 1.5), white)
        b.box((1.4, 1.0, 0.5), (-2.0, -2.3, 0.25), wood)
        for wx in (-4.6, 1.2, 4.2):
            _window(b, (wx, -1.76, 2.0), 1.3, 0.9, "-y", glass, white)
            _window(b, (wx, 1.76, 2.0), 1.3, 0.9, "+y", glass, white)
        b.box((4.4, 2.4, 0.06), (2.6, -2.9, 2.75), band, Matrix.Rotation(0.2, 4, "X"))
        for px in (0.6, 4.6):
            b.cylinder(0.04, 2.5, (px, -3.9, 1.25), steel, segments=5)
        b.cylinder(0.35, 1.1, (5.2, 2.3, 0.55), white, axis="X", segments=8)   # gas bottle
        done(b)

    # --- gas station: kiosk, canopy with two pumps, sign on a tall pole
    b = Builder("town_gas_station")
    b.box((8.0, 5.0, 3.2), (0, 3.0, 1.6), cream)
    b.box((8.6, 5.6, 0.3), (0, 3.0, 3.35), sign_red)
    b.box((5.0, 0.12, 1.6), (-1.0, 0.47, 1.9), glass)
    b.box((1.0, 0.12, 2.1), (2.9, 0.47, 1.05), dark)
    b.box((10.0, 6.5, 0.2), (0, -5.5, 0.1), concrete)
    b.box((10.5, 7.0, 0.45), (0, -5.5, 4.6), white)
    b.box((10.6, 7.1, 0.18), (0, -5.5, 4.6), sign_red)
    for sx in (-1, 1):
        b.box((0.3, 0.3, 4.4), (sx * 3.6, -5.5, 2.2), white)
        b.box((2.2, 1.0, 0.2), (sx * 3.6, -5.5, 0.3), concrete)
        for sy in (-0.9, 0.9):
            b.box((0.6, 0.45, 1.5), (sx * 3.6 + (0.7 if sy > 0 else -0.7), -5.5, 1.15), sign_red)
            b.box((0.5, 0.47, 0.4), (sx * 3.6 + (0.7 if sy > 0 else -0.7), -5.5, 1.55), white)
    b.cylinder(0.14, 9.0, (-6.5, -8.0, 4.5), steel, segments=6)
    b.cylinder(1.5, 0.3, (-6.5, -8.0, 8.6), sign_red, axis="Y", segments=14, cap_mat=white)
    for i in range(3):
        b.cylinder(0.42, 0.24, (5.6, 1.2, 0.12 + i * 0.24), rubber, segments=10)
    done(b)

    # --- diner
    b = Builder("town_diner")
    b.box((14.0, 6.0, 3.2), (0, 0, 1.6), cream)
    b.box((14.1, 6.1, 0.5), (0, 0, 0.9), sign_red)
    b.box((14.4, 6.4, 0.35), (0, 0, 3.35), alu)
    b.box((10.5, 0.12, 1.3), (1.2, -3.02, 2.0), glass)
    for i in range(6):
        b.box((0.08, 0.16, 1.3), (-3.8 + i * 2.0, -3.02, 2.0), alu)
    b.box((1.1, 0.12, 2.2), (-5.4, -3.02, 1.1), glass)
    b.box((2.4, 1.2, 0.2), (-5.4, -3.6, 0.1), concrete)
    b.box((7.0, 0.3, 1.5), (0, -2.2, 4.5), sign_red)
    b.box((6.2, 0.34, 0.5), (0, -2.2, 4.5), white)
    for sx in (-2.6, 2.6):
        b.box((0.14, 0.14, 0.9), (sx, -2.2, 3.6), steel)
    b.box((1.2, 1.2, 0.9), (5.0, 1.0, 3.9), alu)
    done(b)

    # --- general store with a false front and a boardwalk
    b = Builder("town_store")
    _gable(b, (8.0, 9.0, 3.4), (0, 1.5, 0.3), old_wood, tin, pitch=0.2)
    b.box((9.0, 0.35, 5.6), (0, -3.1, 2.8), wood)
    b.box((9.4, 0.5, 0.3), (0, -3.1, 5.7), old_wood)
    b.box((6.5, 0.1, 1.0), (0, -3.3, 4.4), white)
    b.box((9.0, 2.4, 0.3), (0, -4.5, 0.15), wood)
    b.box((9.4, 2.8, 0.1), (0, -4.6, 3.0), tin, Matrix.Rotation(0.12, 4, "X"))
    for i in range(4):
        b.box((0.14, 0.14, 2.7), (-4.3 + i * 2.87, -5.55, 1.6), old_wood)
    b.box((1.1, 0.1, 2.1), (0, -3.3, 1.35), dark)
    for wx in (-2.6, 2.6):
        b.box((2.2, 0.1, 1.5), (wx, -3.3, 1.75), glass)
    b.box((1.8, 0.5, 0.45), (-2.6, -4.2, 0.55), wood)
    _barrel(b, (3.6, -4.3, 0.3), wood)
    done(b)

    # --- church
    b = Builder("town_church")
    _shed(b, (7.0, 13.0, 4.6), (0, 2.5, 0.3), white, shingle, white)
    b.box((2.8, 2.8, 9.0), (0, -4.6, 4.5), white)
    b.box((3.2, 3.2, 0.3), (0, -4.6, 9.1), shingle)
    b.cylinder(1.9, 3.6, (0, -4.6, 11.0), shingle, segments=4, radius2=0.05)
    b.box((1.4, 0.12, 2.4), (0, -6.02, 1.2), dark)
    b.box((2.0, 1.2, 0.3), (0, -6.6, 0.15), concrete)
    b.box((0.9, 0.12, 1.3), (0, -6.02, 6.8), dark)
    for wy in (-0.5, 2.5, 5.5):
        for sx in (-1, 1):
            _window(b, (sx * 3.51, wy, 2.6), 0.8, 2.2, "+x", glass, white)
    done(b)

    # --- workshop garage
    b = Builder("town_garage")
    b.box((12.0, 8.0, 4.0), (0, 0, 2.0), block)
    b.box((12.3, 8.3, 0.3), (0, 0, 4.15), concrete)
    b.box((12.1, 0.2, 0.8), (0, -4.0, 3.5), sign_red)
    b.box((6.0, 0.24, 0.4), (-1.0, -4.0, 3.5), white)
    for dx in (-3.9, -0.2):
        b.box((3.3, 0.12, 3.0), (dx, -4.02, 1.5), alu)
        for i in range(1, 6):
            b.box((3.3, 0.14, 0.04), (dx, -4.02, i * 0.5), steel)
    b.box((1.0, 0.12, 2.1), (3.2, -4.02, 1.05), dark)
    b.box((1.6, 0.12, 1.1), (4.9, -4.02, 1.9), glass)
    b.box((13.0, 4.0, 0.16), (0, -6.0, 0.08), concrete)
    for i in range(4):
        b.cylinder(0.42, 0.24, (5.2, -4.8, 0.12 + i * 0.24), rubber, segments=10)
    b.cylinder(0.42, 0.24, (4.3, -4.9, 0.12), rubber, segments=10)
    _barrel(b, (-6.4, -3.4, 0), sign_red)
    _barrel(b, (-6.5, -2.6, 0), steel)
    done(b)

    # --- barn with a gambrel roof and a silo
    b = Builder("town_barn")
    w, d, h = 10.0, 14.0, 4.6
    b.box((w, d, h), (0, 0, h / 2), barn_red)
    prof = [(-w / 2 - 0.4, h - 0.2), (-w * 0.30, h + 2.6), (0, h + 3.8), (w * 0.30, h + 2.6), (w / 2 + 0.4, h - 0.2)]
    for sy in (-1, 1):
        b.face([Vector((px, sy * d / 2, pz)) for px, pz in prof], barn_red, normal=(0, sy, 0))
    for i in range(4):
        (x0, z0), (x1, z1) = prof[i], prof[i + 1]
        b.loft([[Vector((x0, -d / 2 - 0.4, z0)), Vector((x1, -d / 2 - 0.4, z1)), Vector((x1, -d / 2 - 0.4, z1 + 0.14)), Vector((x0, -d / 2 - 0.4, z0 + 0.14))],
                [Vector((x0, d / 2 + 0.4, z0)), Vector((x1, d / 2 + 0.4, z1)), Vector((x1, d / 2 + 0.4, z1 + 0.14)), Vector((x0, d / 2 + 0.4, z0 + 0.14))]], tin)
    b.box((4.0, 0.12, 3.6), (0, -d / 2 - 0.02, 1.8), barn_red)
    for sx in (-1, 1):
        b.box((0.16, 0.16, 3.6), (sx * 2.0, -d / 2 - 0.06, 1.8), white)
        b.box((0.14, 0.16, 5.3), (sx * 0.0, -d / 2 - 0.06, 1.8), white, Matrix.Rotation(sx * 0.84, 4, "Y"))
    b.box((4.2, 0.16, 0.16), (0, -d / 2 - 0.06, 3.6), white)
    b.box((1.2, 0.12, 1.2), (0, -d / 2 - 0.02, 6.4), white)
    b.cylinder(2.1, 10.0, (7.6, -3.0, 5.0), alu, segments=12)
    b.cylinder(2.15, 1.6, (7.6, -3.0, 10.8), steel, segments=12, radius2=0.2)
    for z in (2.5, 5.0, 7.5):
        b.cylinder(2.14, 0.12, (7.6, -3.0, z), steel, segments=12)
    done(b)

    # --- water tower
    b = Builder("town_water_tower")
    b.cylinder(3.2, 4.2, (0, 0, 13.5), white, segments=14)
    b.cylinder(3.3, 1.6, (0, 0, 16.4), sign_red, segments=14, radius2=0.3)
    b.cylinder(1.0, 1.4, (0, 0, 10.9), white, segments=14, radius2=3.2)
    b.cylinder(3.25, 0.3, (0, 0, 13.0), sign_red, segments=14)
    for i in range(4):
        a = math.tau * (i + 0.5) / 4
        top = (math.cos(a) * 2.6, math.sin(a) * 2.6, 11.6)
        foot = (math.cos(a) * 4.2, math.sin(a) * 4.2, 0)
        _tube(b, foot, top, 0.14, steel, 6)
        a2 = math.tau * (i + 1.5) / 4
        for z0, z1 in ((0.3, 5.5), (5.5, 11.0)):
            k0, k1 = 4.2 - 1.6 * z0 / 11.6, 4.2 - 1.6 * z1 / 11.6
            _tube(b, (math.cos(a) * k0, math.sin(a) * k0, z0), (math.cos(a2) * k1, math.sin(a2) * k1, z1), 0.05, steel, 4)
    b.cylinder(0.3, 10.5, (0, 0, 5.25), steel, segments=8)
    done(b)

    # --- car wreck on blocks
    b = Builder("town_wreck")
    b.box((1.75, 4.3, 0.65), (0, 0, 0.75), rust)
    b.box((1.55, 2.0, 0.6), (0, 0.3, 1.35), rust)
    b.box((1.57, 1.6, 0.4), (0, 0.3, 1.38), dark)
    b.box((1.6, 1.3, 0.06), (0, -1.75, 1.35), rust, Matrix.Rotation(0.7, 4, "X"))
    for sx in (-0.6, 0.6):
        for sy in (-1.4, 1.4):
            b.box((0.4, 0.4, 0.42), (sx, sy, 0.21), block)
    b.cylinder(0.36, 0.22, (1.4, 1.2, 0.11), rubber, segments=10)
    done(b)

    # --- trees
    for v in range(2):
        b = Builder(f"town_tree_oak{v}")
        b.cylinder(0.32, 3.4, (0, 0, 1.7), bark, segments=6, radius2=0.22)
        _blob(b, (0, 0, 5.4), (3.0, 3.0, 2.4), leaf if v == 0 else leaf_dry, rnd)
        _blob(b, (1.5, 0.8, 4.3), (1.9, 1.8, 1.5), leaf, rnd, segments=6, rings=3)
        _blob(b, (-1.4, -0.9, 4.6), (1.8, 1.9, 1.5), leaf if v == 0 else leaf_dry, rnd, segments=6, rings=3)
        done(b)
    b = Builder("town_tree_pine")
    b.cylinder(0.26, 2.4, (0, 0, 1.2), bark, segments=6, radius2=0.2)
    for i, (r, z, hgt) in enumerate(((2.3, 3.0, 3.0), (1.8, 4.9, 2.8), (1.2, 6.7, 2.6))):
        b.cylinder(r, hgt, (0, 0, z), needle, segments=7, radius2=0.05)
    done(b)
    # --- Texas: mesquite, yucca, prickly pear
    b = Builder("town_tree_mesquite")
    _tube(b, (0, 0, 0), (0.5, 0.2, 1.5), 0.22, bark, 6)
    _tube(b, (0.5, 0.2, 1.5), (1.7, 0.6, 2.7), 0.14, bark, 5)
    _tube(b, (0.5, 0.2, 1.5), (-1.2, -0.5, 2.6), 0.14, bark, 5)
    _tube(b, (0.5, 0.2, 1.5), (0.3, 1.3, 2.8), 0.12, bark, 5)
    _blob(b, (1.8, 0.6, 3.1), (2.2, 1.9, 0.8), sage, rnd, segments=7, rings=3)
    _blob(b, (-1.3, -0.6, 3.0), (2.0, 2.1, 0.75), sage, rnd, segments=7, rings=3)
    _blob(b, (0.3, 1.4, 3.3), (1.8, 1.7, 0.7), leaf_dry, rnd, segments=6, rings=3)
    done(b)
    b = Builder("town_tree_yucca")
    b.cylinder(0.16, 1.3, (0, 0, 0.65), bark, segments=6)
    for i in range(14):
        a = math.tau * i / 14 + rnd.uniform(-0.2, 0.2)
        tilt = rnd.uniform(0.2, 1.3)
        out = Vector((math.cos(a) * math.sin(tilt), math.sin(a) * math.sin(tilt), math.cos(tilt)))
        side = Vector((-math.sin(a), math.cos(a), 0)) * 0.07
        base = Vector((0, 0, 1.25))
        b.face([base - side, base + side, base + out * 1.1], spike)
    b.cylinder(0.04, 1.6, (0, 0, 2.3), bark, segments=4)
    _blob(b, (0, 0, 3.2), (0.22, 0.22, 0.5), bloom, rnd, segments=5, rings=3)
    done(b)
    b = Builder("town_tree_cactus")
    for cx, cy, cz, rx, ry, rz in ((0, 0, 0.55, 0.5, 0.14, 0.6), (0.45, 0.1, 1.25, 0.14, 0.42, 0.5), (-0.4, -0.05, 1.3, 0.4, 0.13, 0.48),
                                   (0.6, 0.3, 0.5, 0.13, 0.4, 0.45), (-0.5, 0.2, 1.95, 0.13, 0.34, 0.4), (-0.9, -0.3, 0.45, 0.42, 0.14, 0.45)):
        _blob(b, (cx, cy, cz), (rx, ry, rz), cactus, rnd, segments=6, rings=3)
    done(b)

    # --- windmill pump with a stock tank
    b = Builder("town_windmill")
    for sx in (-1, 1):
        for sy in (-1, 1):
            _tube(b, (sx * 1.5, sy * 1.5, 0), (sx * 0.25, sy * 0.25, 9.0), 0.06, galv, 4)
    for z in (2.0, 4.5, 7.0):
        k = 1.5 - 1.25 * z / 9.0
        for (ax, ay), (bx, by) in (((-1, -1), (1, -1)), ((1, -1), (1, 1)), ((1, 1), (-1, 1)), ((-1, 1), (-1, -1))):
            _tube(b, (ax * k, ay * k, z), (bx * k, by * k, z), 0.035, galv, 4)
    b.box((0.7, 0.7, 0.1), (0, 0, 9.0), galv)
    b.cylinder(0.18, 0.5, (0, -0.3, 9.4), galv, axis="Y", segments=8)
    for i in range(14):
        a = math.tau * i / 14
        c, sn = math.cos(a), math.sin(a)
        c2, sn2 = math.cos(a + 0.32), math.sin(a + 0.32)
        b.face([Vector((c * 0.45, -0.6, 9.4 + sn * 0.45)), Vector((c * 1.9, -0.6, 9.4 + sn * 1.9)),
                Vector((c2 * 1.9, -0.72, 9.4 + sn2 * 1.9)), Vector((c2 * 0.45, -0.66, 9.4 + sn2 * 0.45))],
               mat("town_fan", (0.66, 0.68, 0.68), rough=0.45, metal=0.55, double=True))
    b.face([Vector((0, 0.1, 9.35)), Vector((0, 2.6, 8.9)), Vector((0, 2.6, 9.9)), Vector((0, 0.1, 9.45))],
           mat("town_vane", (0.70, 0.22, 0.16), rough=0.7, double=True))
    b.cylinder(0.04, 9.0, (0, 0, 4.5), galv, segments=4)
    b.cylinder(2.3, 0.85, (4.6, 0, 0.42), galv, segments=14, cap_mat=pond)
    _tube(b, (0, 0, 0.4), (2.4, 0, 0.95), 0.05, galv, 4)
    done(b)

    # --- oil pump jack
    b = Builder("town_pumpjack")
    b.box((1.6, 6.4, 0.25), (0, 0, 0.12), concrete)
    for sx in (-1, 1):
        _tube(b, (sx * 0.6, -0.9, 0.25), (0, 0, 3.4), 0.09, black, 5)
        _tube(b, (sx * 0.6, 0.9, 0.25), (0, 0, 3.4), 0.09, black, 5)
    tilt = Matrix.Rotation(0.16, 4, "X")
    b.box((0.3, 5.6, 0.42), (0, -0.2, 3.6), hazard, tilt)
    b.box((0.36, 0.55, 1.7), (0, -3.0, 3.0), black, tilt)
    b.cylinder(0.03, 2.3, (0, -3.15, 1.5), steel, segments=4)
    b.cylinder(0.16, 0.9, (0, -3.15, 0.5), steel, segments=8)
    b.box((0.9, 1.5, 1.1), (0, 2.3, 0.8), black)
    b.cylinder(0.75, 0.3, (0.6, 2.3, 1.3), hazard, axis="X", segments=10)
    _tube(b, (0.6, 2.3, 1.9), (0.3, 2.4, 3.9), 0.06, black, 4)
    b.box((0.8, 0.9, 0.7), (0, 3.4, 0.6), sign_red)
    done(b)

    # --- grain elevator
    b = Builder("town_grain_elevator")
    for i in range(4):
        b.cylinder(2.7, 16.0, (-8.1 + i * 5.4, 0, 8.0), silo, segments=12)
    b.box((21.0, 2.6, 2.6), (0, 0, 17.3), galv)
    b.box((21.4, 3.0, 0.2), (0, 0, 18.7), tin)
    b.box((3.6, 3.6, 24.0), (13.2, 0, 12.0), silo)
    b.box((4.0, 4.0, 0.3), (13.2, 0, 24.1), tin)
    _tube(b, (13.2, -1.9, 20.0), (4.0, -4.5, 6.0), 0.2, galv, 6)
    b.box((7.0, 5.0, 3.0), (14.0, -5.5, 1.5), galv)
    b.box((7.6, 5.6, 0.16), (14.0, -5.5, 3.2), tin, Matrix.Rotation(0.1, 4, "X"))
    b.box((1.0, 0.1, 2.0), (12.5, -8.03, 1.0), dark)
    done(b)

    # --- feed store: a metal building with a loading dock
    b = Builder("town_feed_store")
    _gable(b, (14.0, 9.0, 4.2), (0, 0.5, 0), galv, tin, pitch=0.18)
    b.box((14.1, 0.14, 1.0), (0, -4.03, 3.4), sign_red)
    b.box((7.0, 0.18, 0.5), (0, -4.03, 3.4), white)
    b.box((4.0, 0.14, 3.0), (-3.0, -4.03, 1.5), tan)
    b.box((1.0, 0.14, 2.1), (3.2, -4.03, 1.05), dark)
    b.box((1.6, 0.14, 1.0), (5.2, -4.03, 1.9), glass)
    b.box((14.0, 2.6, 0.7), (0, -5.3, 0.35), concrete)
    b.box((14.4, 3.2, 0.1), (0, -5.5, 3.0), tin, Matrix.Rotation(0.1, 4, "X"))
    for i in range(4):
        b.box((0.12, 0.12, 2.3), (-6.6 + i * 4.4, -6.5, 1.8), steel)
    for i, (px, py) in enumerate(((1.0, -5.2), (1.9, -5.4), (1.4, -5.3))):
        b.box((0.8, 0.5, 0.28), (px, py, 0.84 + (0.28 if i == 2 else 0)), cream)
    _barrel(b, (6.2, -5.4, 0.7), blue)
    done(b)

    # --- barbecue shack
    b = Builder("town_bbq")
    b.box((5.0, 4.0, 2.6), (0, 1.0, 1.3), old_wood)
    b.box((5.8, 5.0, 0.1), (0, 0.8, 2.9), tin, Matrix.Rotation(-0.14, 4, "X"))
    b.box((2.4, 0.12, 1.0), (0.6, -1.03, 1.7), dark)
    b.box((2.8, 0.5, 0.1), (0.6, -1.3, 1.15), wood)
    b.box((0.9, 0.12, 2.0), (-1.7, -1.03, 1.0), dark)
    b.box((4.0, 0.3, 0.9), (0, -0.9, 3.5), sign_red)
    b.cylinder(0.5, 1.8, (4.2, 0.5, 1.0), black, axis="X", segments=10)
    for sx in (3.6, 4.8):
        b.box((0.08, 0.6, 0.6), (sx, 0.5, 0.3), black)
    b.cylinder(0.09, 1.4, (5.0, 0.5, 2.1), black, segments=6)
    for ty in (-4.0, -6.2):
        b.box((2.0, 0.8, 0.08), (0, ty, 0.78), wood)
        for sy in (-0.7, 0.7):
            b.box((2.0, 0.3, 0.06), (0, ty + sy, 0.45), wood)
        for sx in (-0.8, 0.8):
            b.box((0.08, 1.5, 0.74), (sx, ty, 0.37), old_wood)
    done(b)

    # --- parked pickups
    for name, paint in (("pickup", red), ("pickup2", white), ("pickup3", teal)):
        b = Builder("town_" + name)
        b.box((1.9, 5.1, 0.62), (0, 0, 0.78), paint)
        b.box((1.8, 1.7, 0.72), (0, -0.45, 1.45), paint)
        b.box((1.82, 1.3, 0.42), (0, -0.45, 1.52), glass)
        b.box((1.62, 1.95, 0.5), (0, 1.45, 0.95), dark)
        b.box((1.9, 0.14, 0.22), (0, -2.58, 0.6), steel)
        b.box((1.9, 0.14, 0.22), (0, 2.58, 0.6), steel)
        for sx in (-0.86, 0.86):
            for sy in (-1.6, 1.55):
                b.cylinder(0.4, 0.28, (sx, sy, 0.4), rubber, axis="X", segments=10)
        done(b)

    # --- barbed-wire fence, 12 m, and a ranch gate
    b = Builder("town_fence")
    for i in range(5):
        b.box((0.11, 0.11, 1.35 + 0.08 * (i % 2)), (-6.0 + i * 3.0, 0, 0.67), old_wood)
    for z in (0.45, 0.8, 1.15):
        b.box((12.0, 0.02, 0.02), (0, 0, z), steel)
    done(b)
    b = Builder("town_ranch_gate")
    for sx in (-3.8, 3.8):
        b.cylinder(0.17, 5.2, (sx, 0, 2.6), old_wood, segments=7)
    _tube(b, (-4.3, 0, 4.9), (4.3, 0, 4.9), 0.15, old_wood, 7)
    b.box((2.6, 0.08, 0.6), (0, 0, 4.2), old_wood)
    for sx in (-1.1, 1.1):
        b.cylinder(0.02, 0.5, (sx, 0, 4.65), steel, segments=4)
    done(b)
    # =====================================================================
    # Details: many more house and shop types, public buildings, fences,
    # vehicles, livestock and yard clutter. Models named town_p_* are small
    # props the car drives through (no collider in the game).
    brick = mat("town_brick", (0.52, 0.26, 0.20), rough=0.95)
    brick2 = mat("town_brick2", (0.64, 0.44, 0.32), rough=0.95)
    stone = mat("town_stone", (0.78, 0.70, 0.56), rough=0.95)
    mint = mat("town_mint", (0.60, 0.76, 0.68), rough=0.85)
    pink = mat("town_pink", (0.80, 0.56, 0.52), rough=0.85)
    sky = mat("town_sky", (0.56, 0.70, 0.80), rough=0.85)
    green = mat("town_green", (0.18, 0.34, 0.24), rough=0.8)
    navy = mat("town_navy", (0.15, 0.21, 0.36), rough=0.7)
    mustard = mat("town_mustard", (0.82, 0.63, 0.18), rough=0.8)
    grave = mat("town_grave", (0.68, 0.68, 0.66), rough=0.9)
    hide = mat("town_hide", (0.45, 0.24, 0.14), rough=0.95)
    hide2 = mat("town_hide2", (0.16, 0.13, 0.12), rough=0.95)
    hay = mat("town_hay", (0.80, 0.68, 0.36), rough=1.0)
    lamp = mat("town_lamp", (1.0, 0.92, 0.70), rough=0.4, emit=1.5)
    bush = mat("town_bush", (0.30, 0.42, 0.20), rough=1.0)
    weed = mat("town_weed", (0.62, 0.52, 0.34), rough=1.0)
    orange = mat("town_orange", (0.86, 0.42, 0.12), rough=0.7)
    bus = mat("town_bus", (0.92, 0.70, 0.12), rough=0.6)
    paint = mat("town_paint", (0.92, 0.92, 0.88), rough=0.8)

    def letters(b, x, y, z, width, col, hgt=0.42):
        """A row of little blocks that reads as lettering from the driver's seat."""
        n = max(3, int(width / 0.62))
        for i in range(n):
            if rnd.random() > 0.14:
                b.box((0.36, 0.06, hgt), (x - width / 2 + (i + 0.5) * width / n, y, z), col)

    def gable_y(b, size, loc, wall, roof, over=0.4, pitch=0.36):
        """Like _gable with the ridge along Y: a gable end faces the street."""
        w, d, h = size
        x, y, z = loc
        rise = w * pitch
        b.box((w, d, h), (x, y, z + h / 2), wall)
        for sy in (-1, 1):
            b.face([Vector((x - w / 2, y + sy * d / 2, z + h)), Vector((x + w / 2, y + sy * d / 2, z + h)),
                    Vector((x, y + sy * d / 2, z + h + rise))], wall, normal=(0, sy, 0))
        drop = rise * over / (w / 2)
        for sx in (-1, 1):
            def ring(py):
                return [Vector((x, py, z + h + rise + 0.04)), Vector((x + sx * (w / 2 + over), py, z + h - drop + 0.04)),
                        Vector((x + sx * (w / 2 + over), py, z + h - drop + 0.16)), Vector((x, py, z + h + rise + 0.18))]
            b.loft([ring(y - d / 2 - over), ring(y + d / 2 + over)], roof)

    def frustum(b, w0, d0, w1, d1, z0, z1, material, x=0.0, y=0.0):
        def ring(w, d, z):
            return [Vector((x - w / 2, y - d / 2, z)), Vector((x + w / 2, y - d / 2, z)), Vector((x + w / 2, y + d / 2, z)), Vector((x - w / 2, y + d / 2, z))]
        b.loft([ring(w0, d0, z0), ring(w1, d1, z1)], material)

    def porch_at(b, x0, x1, fy, floor, post, roofm, depth=2.0, height=2.45):
        w, cx = x1 - x0, (x0 + x1) / 2
        b.box((w, depth, 0.3), (cx, fy - depth / 2, 0.3), floor)
        b.box((1.5, 0.45, 0.15), (cx, fy - depth - 0.22, 0.12), floor)
        n = max(1, int(w / 2.8))
        for i in range(n + 1):
            b.box((0.13, 0.13, height), (x0 + 0.1 + i * (w - 0.2) / n, fy - depth + 0.1, 0.45 + height / 2), post)
        b.box((w + 0.4, depth + 0.45, 0.09), (cx, fy - depth / 2 - 0.1, height + 0.62), roofm, Matrix.Rotation(0.13, 4, "X"))

    def house(name, w, d, h, wall, roof, trim=white, pitch=0.34, porch="full", wing=None, side=None, shutter=None,
              chimney=None, end_on=False, skirt=concrete, door=dark):
        b = Builder("town_" + name)
        fy = -d / 2
        b.box((w + 0.3, d + 0.3, 0.45), (0, 0, 0.22), skirt)
        (gable_y if end_on else _gable)(b, (w, d, h), (0, 0, 0.45), wall, roof, pitch=pitch)
        storeys = 2 if h > 4.5 else 1
        wing_span = None
        if wing:           # a gabled wing stepping out towards the street
            ww, wd, wx = wing
            gable_y(b, (ww, wd, h if storeys == 1 else 2.7), (wx, fy - wd / 2 + 0.05, 0.45), wall, roof, pitch=0.34)
            _window(b, (wx, fy - wd, 2.0), 1.3, 1.3, "-y", glass, trim)
            wing_span = (wx - ww / 2, wx + ww / 2)
        free0, free1 = -w / 2, w / 2
        if wing_span:
            free0, free1 = (wing_span[1], w / 2) if wing[2] < 0 else (-w / 2, wing_span[0])
        door_x = (free0 + free1) / 2 if (wing or end_on) else -w * 0.17
        b.box((1.16, 0.08, 2.22), (door_x, fy - 0.01, 1.56), trim)
        b.box((0.98, 0.12, 2.1), (door_x, fy - 0.03, 1.5), door)
        xs = [free0 + 1.3 + i * 2.6 for i in range(int((free1 - free0 - 1.0) / 2.6) + 1)]
        for k in range(storeys):
            for wx in xs:
                if k == 0 and abs(wx - door_x) < 1.5:
                    continue
                _window(b, (wx, fy - 0.01, 2.0 + 2.75 * k), 1.1, 1.3, "-y", glass, trim)
                if shutter:
                    for sx in (-0.78, 0.78):
                        b.box((0.3, 0.07, 1.35), (wx + sx, fy - 0.02, 2.0 + 2.75 * k), shutter)
            for wx in [-w / 2 + 1.5 + i * 3.0 for i in range(int((w - 2.0) / 3.0) + 1)]:
                _window(b, (wx, d / 2 + 0.01, 2.0 + 2.75 * k), 1.0, 1.2, "+y", glass, trim)
            for sx in (-1, 1):
                for wy in ((-d * 0.22, d * 0.22) if d > 7 else (0.0,)):
                    _window(b, (sx * (w / 2 + 0.01), wy, 2.0 + 2.75 * k), 1.0, 1.2, "+x", glass, trim)
        if porch == "full":
            porch_at(b, free0 + 0.1, free1 - 0.1, fy, wood, trim, roof)
        elif porch == "stoop":
            b.box((2.2, 1.4, 0.3), (door_x, fy - 0.7, 0.3), concrete)
            b.box((1.4, 0.4, 0.15), (door_x, fy - 1.6, 0.1), concrete)
            b.box((2.6, 1.7, 0.08), (door_x, fy - 0.8, 2.9), roof, Matrix.Rotation(0.16, 4, "X"))
            for sx in (-1.0, 1.0):
                b.box((0.1, 0.1, 2.3), (door_x + sx, fy - 1.3, 1.6), trim)
        if side == "carport":
            cx = w / 2 + 2.0
            b.box((3.8, d * 0.8, 0.12), (cx, 0, 0.06), concrete)
            b.box((4.2, d * 0.85, 0.12), (cx - 0.1, 0, 2.75), roof)
            for sy in (-1, 1):
                b.box((0.12, 0.12, 2.7), (cx + 1.8, sy * d * 0.36, 1.35), trim)
        elif side == "garage":
            cx = w / 2 + 2.0
            b.box((4.0, d * 0.8, 2.7), (cx, d * 0.08, 1.35), wall)
            b.box((4.3, d * 0.8 + 0.5, 0.12), (cx, d * 0.08, 2.78), roof, Matrix.Rotation(-0.06, 4, "Y"))
            b.box((2.9, 0.1, 2.1), (cx, d * 0.08 - d * 0.4 - 0.02, 1.05), trim)
            for i in range(1, 4):
                b.box((2.9, 0.12, 0.03), (cx, d * 0.08 - d * 0.4 - 0.02, i * 0.52), concrete)
        if chimney:
            top = 0.45 + h + (w if end_on else d) * pitch * 0.5
            b.box((0.8, 0.8, top + 0.9), (-w * 0.28 if not end_on else 0, d * 0.18, (top + 0.9) / 2), chimney)
        b.box((0.75, 0.55, 0.5), (-w / 2 - 0.3, d * 0.22, 1.7), alu)                 # window air conditioner
        b.cylinder(0.33, 0.06, (w / 2 - 0.6, fy - 0.25, 0.45 + h - 0.1), alu, axis="Y", segments=8)   # dish
        b.box((0.5, 0.3, 0.6), (w / 2 + 0.16 if side is None else -w / 2 - 0.16, -d * 0.3, 1.0), steel)   # meter
        done(b)

    house("house_d", 15.0, 7.4, 2.7, brick, shingle, pitch=0.22, porch="stoop", side="carport", shutter=green, chimney=brick)
    house("house_d2", 14.0, 7.2, 2.7, tan, shingle_red, pitch=0.22, porch="stoop", side="garage", shutter=barn_red)
    house("house_d3", 13.0, 7.0, 2.7, sky, shingle, pitch=0.24, porch="full", side="carport", chimney=block)
    house("house_e", 4.8, 11.5, 2.8, mint, tin, end_on=True, porch="full", pitch=0.42)
    house("house_e2", 4.8, 11.0, 2.8, pink, tin, end_on=True, porch="full", pitch=0.42)
    house("house_e3", 5.2, 10.0, 2.8, old_wood, tin, end_on=True, porch="full", pitch=0.40, trim=wood, skirt=block)
    house("house_f", 11.0, 6.6, 2.8, yellow, shingle, wing=(4.6, 3.4, -3.0), porch="full", shutter=white, chimney=brick)
    house("house_f2", 11.5, 6.8, 2.8, white, shingle_red, wing=(4.8, 3.6, 3.2), porch="full", shutter=navy, chimney=brick)
    house("house_f3", 10.5, 6.4, 2.8, blue, tin, wing=(4.4, 3.2, -2.9), porch="full")
    house("house_g", 8.6, 8.2, 5.6, white, green, wing=(4.0, 2.4, 2.2), porch="full", pitch=0.40, shutter=green, chimney=brick)
    house("house_g2", 8.2, 8.0, 5.6, stone, shingle, porch="full", pitch=0.42, shutter=barn_red, chimney=brick)
    house("house_h", 7.0, 6.0, 2.7, mustard, shingle, porch="stoop", pitch=0.40, shutter=white)
    house("house_h2", 7.4, 6.2, 2.7, cream, shingle_red, porch="stoop", pitch=0.38, shutter=green, side="carport")
    house("double_wide", 14.5, 7.2, 2.6, alu, white, pitch=0.14, porch="stoop", skirt=dark, trim=white)

    # --- storefronts. Origin in the middle of the building, facade at y = -d/2; every one
    # brings 3.2 m of sidewalk, so a row of them makes a continuous pavement.
    def shop(name, w, d, h, wall, front, sign, par=1.2, storeys=1, awning=None, posts=False, extras=(), glassy=True):
        b = Builder("town_" + name)
        fy = -d / 2
        b.box((w - 0.05, d, h), (0, 0, h / 2), wall)
        b.box((w, 0.3, h + par), (0, fy - 0.1, (h + par) / 2), front)             # false front
        b.box((w + 0.1, 0.45, 0.25), (0, fy - 0.12, h + par + 0.1), sign if "cornice" in extras else front)
        for sx in (-1, 1):                                                         # parapet on the side walls
            b.box((0.25, d, 0.5), (sx * (w / 2 - 0.15), 0, h + 0.25), wall)
        b.box((w + 0.02, 3.2, 0.18), (0, fy - 1.6, 0.09), concrete)                # sidewalk
        b.box((w + 0.02, 0.2, 0.2), (0, fy - 3.3, 0.1), block)                     # curb
        g0 = 3.1 if storeys == 1 or h < 6 else 3.0
        if "bays" in extras:                 # fire station doors
            for sx in (-1, 1):
                b.box((w * 0.36, 0.14, 3.6), (sx * w * 0.24, fy - 0.26, 1.95), sign_red)
                for i in range(1, 5):
                    b.box((w * 0.36, 0.16, 0.05), (sx * w * 0.24, fy - 0.26, i * 0.75), white)
                b.box((w * 0.36, 0.16, 0.6), (sx * w * 0.24, fy - 0.27, 2.7), glass)
        elif glassy:
            b.box((1.3, 0.12, 2.3), (0, fy - 0.2, 1.33), dark)
            b.box((0.9, 0.14, 1.5), (0, fy - 0.21, 1.55), glass)
            ww = w / 2 - 1.6
            for sx in (-1, 1):
                if ww > 0.9:
                    b.box((ww, 0.12, 1.8), (sx * (0.95 + ww / 2), fy - 0.2, 1.7), glass)
                    b.box((ww + 0.2, 0.2, 0.55), (sx * (0.95 + ww / 2), fy - 0.2, 0.46), sign)
                    b.box((0.08, 0.16, 1.8), (sx * (0.95 + ww / 2), fy - 0.22, 1.7), front)
        else:                                # bar: one door, a small barred window
            b.box((1.1, 0.12, 2.2), (-w * 0.2, fy - 0.2, 1.28), dark)
            b.box((1.4, 0.12, 0.7), (w * 0.2, fy - 0.2, 2.0), glass)
            b.box((1.5, 0.16, 0.08), (w * 0.2, fy - 0.22, 2.0), steel)
        sign_z = g0 + 0.75
        b.box((w * 0.78, 0.14, 0.95), (0, fy - 0.3, sign_z), sign)
        letters(b, 0, fy - 0.38, sign_z, w * 0.62, paint if sign is not white else dark)
        for k in range(1, storeys):
            n = max(2, int(w / 3.0))
            for i in range(n):
                _window(b, (-w / 2 + (i + 0.5) * w / n, fy - 0.26, 2.2 + 3.3 * k), 1.0, 1.6, "-y", glass, white)
        if awning:
            az = g0 + 0.05
            b.box((w - 0.3, 2.3, 0.08), (0, fy - 1.3, az - 0.22), awning, Matrix.Rotation(0.2 if not posts else 0.08, 4, "X"))
            if posts:
                for i in range(max(2, int(w / 3.5)) + 1):
                    b.box((0.13, 0.13, az - 0.3), (-w / 2 + 0.3 + i * (w - 0.6) / max(2, int(w / 3.5)), fy - 2.35, (az - 0.3) / 2 + 0.1), old_wood)
            else:
                b.box((w - 0.3, 0.06, 0.3), (0, fy - 2.42, az - 0.6), awning)
        if "balcony" in extras:
            b.box((w, 2.4, 0.14), (0, fy - 1.3, 3.25), wood)
            n = max(2, int(w / 3.2))
            for i in range(n + 1):
                px = -w / 2 + 0.15 + i * (w - 0.3) / n
                b.box((0.14, 0.14, 3.2), (px, fy - 2.4, 1.7), white)
                b.box((0.1, 0.1, 1.0), (px, fy - 2.4, 3.8), white)
            b.box((w, 0.08, 0.1), (0, fy - 2.4, 4.3), white)
            b.box((w, 0.06, 0.08), (0, fy - 2.4, 3.8), white)
        if "columns" in extras:
            for i in range(4):
                b.cylinder(0.28, h - 0.4, (-w / 2 + 1.2 + i * (w - 2.4) / 3, fy - 0.6, (h - 0.4) / 2 + 0.18), white, segments=8)
            b.box((w - 0.6, 1.1, 0.5), (0, fy - 0.6, h + 0.05), white)
            b.face([Vector((-w / 2 + 0.3, fy - 1.1, h + 0.3)), Vector((w / 2 - 0.3, fy - 1.1, h + 0.3)), Vector((0, fy - 1.1, h + 1.9))], white, normal=(0, -1, 0))
        if "pole" in extras:                 # barber's pole
            b.cylinder(0.12, 1.2, (w / 2 - 0.5, fy - 0.5, 1.6), white, segments=8)
            for z in (1.25, 1.6, 1.95):
                b.cylinder(0.125, 0.14, (w / 2 - 0.5, fy - 0.5, z), sign_red if z != 1.6 else navy, segments=8)
        if "flag" in extras:
            _tube(b, (w / 2 - 1.0, fy - 0.3, h - 0.5), (w / 2 - 1.0, fy - 2.2, h + 1.6), 0.04, steel, 4)
            b.box((0.04, 1.1, 0.7), (w / 2 - 1.0, fy - 1.9, h + 0.9), navy, Matrix.Rotation(-0.8, 4, "X"))
        if "marquee" in extras:              # cinema
            b.face([Vector((-w * 0.4, fy - 0.2, 3.2)), Vector((w * 0.4, fy - 0.2, 3.2)), Vector((0, fy - 3.0, 3.2))], white, normal=(0, 0, -1))
            b.face([Vector((-w * 0.4, fy - 0.2, 4.4)), Vector((w * 0.4, fy - 0.2, 4.4)), Vector((0, fy - 3.0, 4.4))], sign_red, normal=(0, 0, 1))
            for sx in (-1, 1):
                b.face([Vector((sx * w * 0.4, fy - 0.2, 3.2)), Vector((0, fy - 3.0, 3.2)), Vector((0, fy - 3.0, 4.4)), Vector((sx * w * 0.4, fy - 0.2, 4.4))],
                       cream, normal=(sx, -1, 0))
                b.face([Vector((sx * w * 0.4, fy - 0.25, 3.25)), Vector((0, fy - 3.05, 3.25)), Vector((0, fy - 3.05, 3.4)), Vector((sx * w * 0.4, fy - 0.25, 3.4))],
                       lamp, normal=(sx, -1, 0))
            b.box((1.2, 0.5, 5.5), (0, fy - 0.5, h + par + 1.2), sign_red)
            b.box((0.8, 0.56, 4.6), (0, fy - 0.5, h + par + 1.2), lamp)
        if "boarded" in extras:
            for sx in (-1, 1):
                for k in range(3):
                    b.box((w / 2 - 1.3, 0.06, 0.3), (sx * (0.95 + (w / 2 - 1.6) / 2), fy - 0.28, 1.1 + k * 0.6), old_wood, Matrix.Rotation(0.08 * (k - 1), 4, "Y"))
        if "star" in extras:
            b.cylinder(0.55, 0.1, (0, fy - 0.3, h + par - 0.55), mustard, axis="Y", segments=5)
        if "neon" in extras:
            b.box((0.3, 1.2, 2.6), (-w / 2 + 0.4, fy - 0.9, h + 0.4), dark)
            b.box((0.34, 0.9, 2.2), (-w / 2 + 0.4, fy - 0.9, h + 0.4), lamp)
        # the back: service door, steps, meter, roof units
        b.box((1.0, 0.1, 2.1), (w * 0.2, d / 2 + 0.02, 1.05), dark)
        b.box((1.4, 0.9, 0.2), (w * 0.2, d / 2 + 0.45, 0.1), concrete)
        b.box((0.5, 0.25, 0.7), (-w * 0.3, d / 2 + 0.12, 1.4), steel)
        b.box((1.5, 1.3, 0.9), (w * 0.15, d * 0.2, h + 0.45), alu)
        b.cylinder(0.18, 0.9, (-w * 0.25, d * 0.3, h + 0.45), steel, segments=6)
        done(b)

    shop("shop_saloon", 10.0, 14.0, 6.4, old_wood, wood, barn_red, storeys=2, extras=("balcony",))
    shop("shop_bank", 12.0, 13.0, 5.6, brick, stone, navy, par=0.6, extras=("columns", "cornice"))
    shop("shop_post", 10.0, 12.0, 4.2, brick2, brick2, navy, par=0.8, awning=navy, extras=("flag", "cornice"))
    shop("shop_hardware", 13.0, 16.0, 4.4, tan, yellow, green, par=1.8, awning=tin, posts=True)
    shop("shop_cafe", 8.0, 11.0, 4.0, cream, mint, sign_red, awning=sign_red)
    shop("shop_barber", 6.0, 10.0, 3.8, white, white, navy, awning=navy, extras=("pole",))
    shop("shop_pharmacy", 9.0, 13.0, 4.2, block, sky, white, awning=teal, extras=("cornice",))
    shop("shop_cinema", 12.0, 18.0, 7.0, cream, cream, sign_red, par=0.8, extras=("marquee",))
    shop("shop_hotel", 14.0, 14.0, 6.8, brick, brick, cream, par=0.9, storeys=2, extras=("balcony", "cornice"))
    shop("shop_sheriff", 9.0, 11.0, 4.0, block, stone, hide, par=0.8, extras=("star", "flag"))
    shop("shop_laundry", 9.0, 11.0, 3.8, alu, white, teal, par=0.9, awning=teal)
    shop("shop_liquor", 8.0, 10.0, 3.8, yellow, mustard, sign_red, par=1.4, extras=("neon",))
    shop("shop_parts", 12.0, 12.0, 4.2, block, white, orange, par=1.0, extras=("cornice",))
    shop("shop_dollar", 16.0, 14.0, 4.6, tan, cream, mustard, par=1.0, awning=green)
    shop("shop_bar", 12.0, 10.0, 3.8, hide, old_wood, lamp, par=1.5, awning=tin, posts=True, glassy=False, extras=("neon",))
    shop("shop_thrift", 8.0, 12.0, 4.0, pink, pink, white, awning=cream)
    shop("shop_empty", 8.0, 12.0, 4.2, old_wood, block, weed, par=1.3, extras=("boarded",))
    shop("shop_empty2", 10.0, 13.0, 6.2, brick2, brick2, weed, par=0.7, storeys=2, extras=("boarded", "cornice"))
    shop("shop_market", 15.0, 15.0, 4.6, brick2, cream, green, par=1.5, awning=green, posts=True)
    shop("shop_office", 7.0, 11.0, 6.4, stone, stone, dark, par=0.7, storeys=2, extras=("cornice",))
    shop("fire_station", 14.0, 14.0, 5.2, brick, brick, white, par=1.0, extras=("bays", "flag", "cornice"))

    # --- county courthouse with a clock tower
    b = Builder("town_courthouse")
    b.box((23.0, 19.0, 0.9), (0, 0, 0.45), block)
    b.box((22.0, 18.0, 8.0), (0, 0, 4.9), stone)
    b.box((22.6, 18.6, 0.5), (0, 0, 9.0), white)
    frustum(b, 22.6, 18.6, 12.0, 8.0, 9.25, 12.2, shingle_red)
    for k in range(2):
        for i in range(7):
            if not (k == 0 and i == 3):
                _window(b, (-9.0 + i * 3.0, -9.01, 3.1 + 3.6 * k), 1.2, 2.2, "-y", glass, white)
            _window(b, (-9.0 + i * 3.0, 9.01, 3.1 + 3.6 * k), 1.2, 2.2, "+y", glass, white)
        for i in range(5):
            for sx in (-1, 1):
                _window(b, (sx * 11.01, -6.0 + i * 3.0, 3.1 + 3.6 * k), 1.2, 2.2, "+x", glass, white)
    b.box((9.0, 3.4, 0.9), (0, -10.6, 0.45), block)
    for i in range(3):
        b.box((7.0, 0.5, 0.3 * (3 - i)), (0, -12.5 - i * 0.5, 0.15 * (3 - i)), block)
    for i in range(4):
        b.cylinder(0.4, 6.2, (-3.6 + i * 2.4, -11.6, 4.0), white, segments=10)
    b.box((9.4, 3.2, 0.7), (0, -10.6, 7.45), white)
    b.face([Vector((-4.7, -12.2, 7.8)), Vector((4.7, -12.2, 7.8)), Vector((0, -12.2, 9.9))], white, normal=(0, -1, 0))
    b.face([Vector((-4.7, -12.2, 7.8)), Vector((0, -12.2, 9.9)), Vector((0, -9.0, 9.9)), Vector((-4.7, -9.0, 7.8))], shingle_red, normal=(-1, 0, 1))
    b.face([Vector((4.7, -12.2, 7.8)), Vector((0, -12.2, 9.9)), Vector((0, -9.0, 9.9)), Vector((4.7, -9.0, 7.8))], shingle_red, normal=(1, 0, 1))
    b.box((2.0, 0.14, 3.0), (0, -9.03, 2.4), dark)
    b.box((5.2, 5.2, 9.0), (0, 0, 13.6), stone)
    b.box((5.8, 5.8, 0.4), (0, 0, 18.2), white)
    for a in range(4):
        rot = Matrix.Rotation(a * math.pi / 2, 4, "Z")
        b.cylinder(1.5, 0.12, rot @ Vector((0, -2.62, 15.8)), white, axis="Y" if a % 2 == 0 else "X", segments=14)
        b.box((0.08, 0.16, 1.1) if a % 2 == 0 else (0.16, 0.08, 1.1), rot @ Vector((0, -2.7, 16.2)), dark)
    frustum(b, 5.8, 5.8, 0.2, 0.2, 18.4, 22.5, green)
    b.cylinder(0.05, 2.5, (0, 0, 23.6), steel, segments=4)
    done(b)

    # --- school with a gym
    b = Builder("town_school")
    b.box((34.0, 10.0, 4.2), (0, 0, 2.1), brick2)
    b.box((34.4, 10.4, 0.35), (0, 0, 4.35), white)
    for i in range(11):
        if i != 5:
            b.box((2.2, 0.12, 1.6), (-15.0 + i * 3.0, -5.02, 2.2), glass)
            b.box((0.08, 0.16, 1.6), (-15.0 + i * 3.0, -5.03, 2.2), white)
        b.box((2.2, 0.12, 1.6), (-15.0 + i * 3.0, 5.02, 2.2), glass)
    b.box((3.0, 0.14, 2.6), (0, -5.03, 1.3), glass)
    b.box((6.0, 3.0, 0.25), (0, -6.5, 3.2), white)
    for sx in (-2.7, 2.7):
        b.box((0.2, 0.2, 3.1), (sx, -7.8, 1.55), white)
    b.box((8.0, 4.0, 0.16), (0, -7.0, 0.08), concrete)
    b.box((7.0, 0.16, 0.9), (0, -5.1, 3.85), navy)
    letters(b, 0, -5.2, 3.85, 6.0, paint)
    b.box((15.0, 13.0, 7.5), (24.5, 1.5, 3.75), brick2)
    b.box((15.4, 13.4, 0.4), (24.5, 1.5, 7.6), white)
    b.box((3.0, 0.14, 2.4), (24.5, -5.03, 1.2), navy)
    b.cylinder(0.06, 9.0, (-8.0, -10.0, 4.5), steel, segments=5)
    b.box((1.5, 0.04, 0.9), (-7.2, -10.0, 8.4), navy)
    b.box((1.5, 0.05, 0.3), (-7.2, -10.0, 8.1), sign_red)
    done(b)

    # --- motel: a row of rooms, an office and a tall sign
    b = Builder("town_motel")
    b.box((36.0, 6.0, 3.0), (0, 0, 1.5), cream)
    b.box((36.6, 8.6, 0.2), (0, -1.0, 3.1), teal)
    b.box((36.0, 2.2, 0.14), (0, -4.1, 0.07), concrete)
    for i in range(9):
        x0 = -16.0 + i * 4.0
        b.box((0.95, 0.1, 2.05), (x0 - 0.9, -3.02, 1.1), teal if i % 2 else orange)
        b.box((1.5, 0.1, 1.1), (x0 + 0.8, -3.02, 1.7), glass)
        b.box((0.8, 0.5, 0.4), (x0 + 0.8, -3.2, 0.85), alu)
        b.box((0.1, 0.1, 3.0), (x0 - 2.0, -5.1, 1.5), white)
    b.box((7.0, 8.0, 3.4), (-21.5, -1.0, 1.7), stone)
    b.box((7.4, 8.4, 0.25), (-21.5, -1.0, 3.5), teal)
    b.box((4.5, 0.12, 2.0), (-21.5, -5.02, 1.5), glass)
    b.cylinder(0.16, 10.0, (-27.0, -9.0, 5.0), steel, segments=6)
    b.box((4.4, 0.4, 2.0), (-27.0, -9.0, 9.0), teal)
    letters(b, -27.0, -9.24, 9.0, 3.6, paint, hgt=0.9)
    b.box((3.0, 0.4, 0.8), (-27.0, -9.0, 7.4), lamp)
    b.face([Vector((-25.3, -9.0, 6.3)), Vector((-28.7, -9.0, 6.3)), Vector((-27.0, -9.0, 5.2))], orange, normal=(0, -1, 0))
    done(b)

    # --- cotton gin / warehouse and its bales
    b = Builder("town_gin")
    _gable(b, (26.0, 14.0, 6.5), (0, 0, 0), galv, tin, pitch=0.2)
    b.box((26.0, 5.0, 0.12), (0, -9.4, 4.2), tin, Matrix.Rotation(0.12, 4, "X"))
    for i in range(6):
        b.box((0.16, 0.16, 3.9), (-12.5 + i * 5.0, -11.7, 1.95), steel)
    for dx in (-7.0, 3.0):
        b.box((4.6, 0.14, 4.2), (dx, -7.03, 2.1), tan)
        for i in range(1, 6):
            b.box((4.6, 0.16, 0.05), (dx, -7.03, i * 0.7), steel)
    b.cylinder(1.2, 5.0, (10.0, 2.0, 9.2), galv, segments=10)
    b.cylinder(1.25, 1.2, (10.0, 2.0, 12.3), galv, segments=10, radius2=0.2)
    _tube(b, (10.0, 2.0, 11.0), (2.0, 9.5, 3.0), 0.35, galv, 6)
    b.box((9.0, 0.16, 1.2), (0, -7.1, 5.6), white)
    letters(b, 0, -7.2, 5.6, 7.5, dark, hgt=0.7)
    done(b)
    for name, tarp in (("cotton_module", sky), ("cotton_module2", mustard)):
        b = Builder("town_" + name)
        b.box((2.4, 9.6, 2.3), (0, 0, 1.15), paint)
        b.box((2.5, 9.7, 0.5), (0, 0, 2.2), tarp)
        done(b)

    # --- football: bleachers, light mast, goal post, scoreboard, pitch markings
    b = Builder("town_bleachers")
    for i in range(6):
        b.box((30.0, 0.9, 0.12), (0, i * 0.9, 0.5 + i * 0.55), alu)
        b.box((30.0, 0.1, 0.5 + i * 0.55), (0, i * 0.9 + 0.4, (0.5 + i * 0.55) / 2), steel)
    for sx in range(7):
        b.box((0.1, 5.4, 0.1), (-15.0 + sx * 5.0, 2.5, 1.9), steel, Matrix.Rotation(0.55, 4, "X"))
    b.box((30.0, 0.08, 1.0), (0, 5.3, 4.2), steel)
    b.box((8.0, 2.6, 2.6), (0, 6.2, 5.6), white)
    b.box((7.0, 0.1, 1.0), (0, 4.88, 5.8), glass)
    for sx in (-3.5, 3.5):
        b.box((0.16, 0.16, 4.4), (sx, 6.2, 2.2), steel)
    done(b)
    b = Builder("town_light_mast")
    b.cylinder(0.22, 20.0, (0, 0, 10.0), galv, segments=6, radius2=0.12)
    b.box((4.6, 0.3, 1.6), (0, -0.2, 20.4), steel, Matrix.Rotation(-0.3, 4, "X"))
    for i in range(4):
        for k in range(2):
            b.box((0.8, 0.12, 0.55), (-1.65 + i * 1.1, -0.42 + k * 0.2, 20.05 + k * 0.7), lamp, Matrix.Rotation(-0.3, 4, "X"))
    done(b)
    b = Builder("town_goal_post")
    b.cylinder(0.1, 3.0, (0, 0.6, 1.5), mustard, segments=6)
    b.cylinder(0.08, 5.6, (0, 0.6, 3.0), mustard, axis="X", segments=6)
    for sx in (-2.8, 2.8):
        b.cylinder(0.07, 6.0, (sx, 0.6, 6.0), mustard, segments=6)
    done(b)
    b = Builder("town_scoreboard")
    for sx in (-2.6, 2.6):
        b.cylinder(0.14, 6.0, (sx, 0, 3.0), steel, segments=6)
    b.box((7.0, 0.4, 3.4), (0, 0, 6.2), navy)
    b.box((6.4, 0.44, 0.7), (0, 0, 7.3), paint)
    for sx in (-2.0, 0, 2.0):
        b.box((1.2, 0.46, 1.0), (sx, 0, 5.7), dark)
        b.box((0.5, 0.48, 0.7), (sx, 0, 5.7), lamp)
    done(b)
    b = Builder("town_p_field_lines")      # 110 x 49 m, the long axis along X
    for i in range(13):
        b.box((0.12, 48.8, 0.02), (-45.7 + i * 7.62, 0, 0.05), paint)
    for sy in (-1, 1):
        b.box((109.7, 0.14, 0.02), (0, sy * 24.4, 0.05), paint)
    for sx in (-1, 1):
        b.box((0.14, 48.8, 0.02), (sx * 54.85, 0, 0.05), paint)
        b.box((9.0, 48.6, 0.02), (sx * 50.3, 0, 0.045), navy)
    done(b)

    # --- rodeo: chutes with the announcer's box
    b = Builder("town_rodeo_chutes")
    for i in range(5):
        b.box((0.14, 3.0, 2.0), (-6.0 + i * 3.0, 0, 1.0), steel)
        for z in (0.5, 1.0, 1.5):
            b.box((3.0, 0.08, 0.1), (-4.5 + min(i, 3) * 3.0, -1.5, z), hide)
    b.box((12.4, 0.1, 0.12), (0, 1.5, 2.0), steel)
    for sx in (-5.0, 5.0):
        b.box((0.2, 0.2, 4.2), (sx, 2.6, 2.1), old_wood)
    b.box((11.0, 3.0, 0.16), (0, 2.6, 3.2), wood)
    b.box((11.0, 3.0, 2.2), (0, 2.6, 4.4), white)
    b.box((9.0, 0.1, 1.0), (0, 1.08, 4.6), glass)
    b.box((11.6, 3.6, 0.12), (0, 2.6, 5.6), tin, Matrix.Rotation(0.08, 4, "X"))
    b.box((8.0, 0.14, 0.9), (0, 1.0, 6.2), barn_red)
    letters(b, 0, 0.9, 6.2, 6.8, paint, hgt=0.5)
    done(b)

    # --- fences, 6 m panels along X (stretched along X in the game to fit)
    b = Builder("town_fence_picket")
    for i in range(3):
        b.box((0.1, 0.1, 1.05), (-3.0 + i * 3.0, 0, 0.52), white)
    for z in (0.35, 0.8):
        b.box((6.0, 0.05, 0.08), (0, 0, z), white)
    for i in range(20):
        b.box((0.11, 0.03, 0.95), (-2.85 + i * 0.3, -0.04, 0.5), white)
    done(b)
    b = Builder("town_fence_chain")
    for i in range(3):
        b.cylinder(0.04, 1.5, (-3.0 + i * 3.0, 0, 0.75), galv, segments=5)
    b.box((6.0, 0.04, 0.04), (0, 0, 1.48), galv)
    mesh_mat = mat("town_chainlink", (0.62, 0.64, 0.64), rough=0.6, metal=0.4, double=True)
    for i in range(12):
        b.box((0.015, 0.015, 1.4), (-2.75 + i * 0.5, 0, 0.72), mesh_mat)
    for z in (0.25, 0.6, 0.95, 1.3):
        b.box((6.0, 0.012, 0.015), (0, 0, z), mesh_mat)
    done(b)
    b = Builder("town_fence_wood")
    for i in range(3):
        b.box((0.12, 0.12, 1.9), (-3.0 + i * 3.0, 0.06, 0.95), old_wood)
    for i in range(24):
        b.box((0.235, 0.03, 1.75 + 0.06 * ((i * 7) % 3)), (-2.875 + i * 0.25, 0, 0.9), wood if (i * 5) % 7 else old_wood)
    done(b)
    b = Builder("town_fence_pipe")
    for i in range(3):
        b.cylinder(0.06, 1.6, (-3.0 + i * 3.0, 0, 0.8), steel, segments=5)
    for z in (0.4, 0.8, 1.2, 1.56):
        b.cylinder(0.04, 6.0, (0, 0, z), steel, axis="X", segments=5)
    done(b)
    b = Builder("town_fence_iron")
    for z in (0.2, 1.2):
        b.box((6.0, 0.04, 0.05), (0, 0, z), black)
    for i in range(25):
        b.box((0.03, 0.03, 1.35 if i % 6 else 1.6), (-3.0 + i * 0.25, 0, 0.7), black)
    done(b)

    # --- outbuildings
    b = Builder("town_shed_a")
    _shed(b, (3.0, 3.6, 2.1), (0, 0, 0), galv, tin, steel, door=(1.2, 1.8))
    done(b)
    b = Builder("town_shed_b")
    b.box((2.6, 2.2, 2.2), (0, 0, 1.1), barn_red)
    b.box((3.0, 2.6, 0.08), (0, 0, 2.4), shingle, Matrix.Rotation(0.2, 4, "X"))
    b.box((1.0, 0.08, 1.8), (0, -1.11, 0.9), white)
    done(b)
    b = Builder("town_shed_c")
    b.box((4.4, 3.0, 2.3), (0, 0, 1.15), old_wood)
    b.box((4.9, 3.5, 0.08), (0, 0, 2.45), tin, Matrix.Rotation(-0.14, 4, "X"))
    b.box((1.6, 0.08, 1.9), (-0.8, -1.52, 0.95), dark)
    b.box((1.4, 0.5, 0.9), (1.4, -1.8, 0.45), wood)
    done(b)
    b = Builder("town_carport")
    for sx in (-1.7, 1.7):
        for sy in (-2.6, 2.6):
            b.box((0.1, 0.1, 2.4), (sx, sy, 1.2), steel)
    b.box((3.9, 5.8, 0.1), (0, 0, 2.5), alu, Matrix.Rotation(0.05, 4, "Y"))
    done(b)
    b = Builder("town_propane")
    b.cylinder(0.5, 2.0, (0, 0, 0.85), white, axis="X", segments=10)
    for sx in (-1, 1):
        b.cylinder(0.5, 0.3, (sx * 1.15, 0, 0.85), white, axis="X", segments=10, radius2=0.25) if sx > 0 else \
            b.cylinder(0.25, 0.3, (sx * 1.15, 0, 0.85), white, axis="X", segments=10, radius2=0.5)
        b.box((0.3, 0.8, 0.35), (sx * 0.7, 0, 0.17), block)
    b.cylinder(0.14, 0.2, (0, 0, 1.42), steel, segments=6)
    done(b)
    b = Builder("town_pool")
    b.cylinder(2.3, 1.2, (0, 0, 0.6), sky, segments=14, cap_mat=pond)
    b.cylinder(2.38, 0.12, (0, 0, 1.2), white, segments=14, cap_mat=pond)
    b.box((0.5, 0.9, 1.3), (2.6, 0, 0.65), alu)
    done(b)
    b = Builder("town_water_tank")
    b.cylinder(1.3, 2.2, (0, 0, 1.1), galv, segments=12)
    b.cylinder(1.35, 0.4, (0, 0, 2.4), galv, segments=12, radius2=0.15)
    done(b)
    b = Builder("town_billboard")
    for sx in (-3.5, 3.5):
        b.cylinder(0.16, 7.0, (sx, 0.2, 3.5), old_wood, segments=6)
        _tube(b, (sx, 2.2, 0), (sx, 0.2, 5.0), 0.08, old_wood, 4)
    b.box((11.0, 0.2, 4.2), (0, 0, 7.0), cream)
    b.box((11.0, 0.22, 1.2), (0, 0, 5.5), sign_red)
    b.cylinder(1.3, 0.24, (-3.0, 0, 7.6), mustard, axis="Y", segments=12)
    letters(b, 1.5, -0.13, 7.7, 6.0, dark, hgt=0.8)
    letters(b, 0, -0.13, 5.5, 8.5, paint, hgt=0.6)
    done(b)
    b = Builder("town_dumpster")
    b.box((2.0, 1.3, 1.2), (0, 0, 0.7), green)
    b.box((2.1, 1.4, 0.08), (0, 0.05, 1.36), dark, Matrix.Rotation(-0.12, 4, "X"))
    done(b)
    b = Builder("town_street_lamp")
    b.cylinder(0.09, 6.0, (0, 0, 3.0), black, segments=6, radius2=0.06)
    _tube(b, (0, 0, 5.9), (0, -1.5, 6.3), 0.05, black, 4)
    b.box((0.35, 0.8, 0.14), (0, -1.6, 6.25), black)
    b.box((0.25, 0.6, 0.05), (0, -1.6, 6.16), lamp)
    done(b)
    b = Builder("town_stop_sign")
    b.cylinder(0.04, 2.3, (0, 0, 1.15), galv, segments=5)
    b.cylinder(0.38, 0.04, (0, -0.05, 2.2), sign_red, axis="Y", segments=8)
    b.box((0.45, 0.05, 0.14), (0, -0.07, 2.2), paint)
    done(b)
    b = Builder("town_power_pole")
    b.cylinder(0.15, 9.0, (0, 0, 4.5), old_wood, segments=6, radius2=0.1)
    b.box((2.4, 0.1, 0.12), (0, 0, 8.4), old_wood)
    for sx in (-1.0, 0.0, 1.0):
        b.cylinder(0.05, 0.2, (sx, 0, 8.56), glass, segments=5)
    b.cylinder(0.25, 0.7, (0.35, 0, 7.2), steel, segments=8)
    done(b)
    b = Builder("town_flagpole")
    b.cylinder(0.07, 10.0, (0, 0, 5.0), alu, segments=6, radius2=0.04)
    b.box((1.9, 0.04, 0.4), (1.0, 0, 9.55), sign_red)
    b.box((1.9, 0.04, 0.4), (1.0, 0, 9.15), paint)
    b.box((0.7, 0.05, 0.8), (0.4, 0, 9.35), navy)
    b.cylinder(0.4, 0.3, (0, 0, 0.15), concrete, segments=8)
    done(b)
    b = Builder("town_monument")
    b.box((2.0, 2.0, 0.5), (0, 0, 0.25), stone)
    b.box((1.3, 1.3, 1.4), (0, 0, 1.2), stone)
    frustum(b, 0.9, 0.9, 0.3, 0.3, 1.9, 5.0, grave)
    done(b)
    b = Builder("town_gazebo")
    b.cylinder(3.0, 0.5, (0, 0, 0.25), white, segments=8, cap_mat=wood)
    for i in range(8):
        a = math.tau * (i + 0.5) / 8
        b.box((0.14, 0.14, 2.6), (math.cos(a) * 2.75, math.sin(a) * 2.75, 1.8), white)
    b.cylinder(3.4, 1.6, (0, 0, 3.9), green, segments=8, radius2=0.15)
    done(b)
    b = Builder("town_basketball")
    b.cylinder(0.07, 3.2, (0, 0, 1.6), steel, segments=5)
    b.box((1.4, 0.06, 0.9), (0, -0.5, 3.2), paint)
    b.cylinder(0.24, 0.04, (0, -0.85, 2.95), orange, segments=8)
    _tube(b, (0, 0, 3.1), (0, -0.5, 3.1), 0.04, steel, 4)
    done(b)
    b = Builder("town_graves")           # a 12 x 9 m plot of a cemetery
    for i in range(5):
        for k in range(3):
            if rnd.random() < 0.85:
                x, y = -4.8 + i * 2.4 + rnd.uniform(-0.2, 0.2), -3.0 + k * 3.0
                kind = rnd.random()
                if kind < 0.55:
                    b.box((0.7, 0.16, rnd.uniform(0.6, 1.0)), (x, y, 0.4), grave, Matrix.Rotation(rnd.uniform(-0.08, 0.08), 4, "Y"))
                elif kind < 0.8:
                    b.box((0.16, 0.14, 1.3), (x, y, 0.65), paint)
                    b.box((0.7, 0.14, 0.16), (x, y, 0.95), paint)
                else:
                    b.box((0.9, 0.5, 0.3), (x, y, 0.15), grave)
                    frustum(b, 0.5, 0.3, 0.2, 0.15, 0.3, 1.5, grave, x, y)
    done(b)

    # --- vehicles
    for name, body_col in (("sedan", navy), ("sedan2", cream), ("sedan3", green), ("sedan4", rust)):
        b = Builder("town_" + name)
        b.box((1.8, 4.5, 0.55), (0, 0, 0.62), body_col)
        b.box((1.66, 2.3, 0.55), (0, 0.15, 1.15), body_col)
        b.box((1.68, 2.0, 0.36), (0, 0.15, 1.2), glass)
        b.box((1.82, 0.12, 0.18), (0, -2.26, 0.5), steel)
        b.box((1.82, 0.12, 0.18), (0, 2.26, 0.5), steel)
        for sx in (-0.82, 0.82):
            for sy in (-1.4, 1.4):
                b.cylinder(0.33, 0.24, (sx, sy, 0.33), rubber, axis="X", segments=10)
        done(b)
    b = Builder("town_police_car")
    b.box((1.85, 4.7, 0.58), (0, 0, 0.64), paint)
    b.box((1.87, 1.9, 0.5), (0, 0.1, 0.66), black)
    b.box((1.7, 2.3, 0.55), (0, 0.15, 1.2), paint)
    b.box((1.72, 2.0, 0.36), (0, 0.15, 1.24), glass)
    b.box((1.1, 0.25, 0.14), (0, 0.1, 1.55), sign_red)
    b.box((0.5, 0.27, 0.15), (0.3, 0.1, 1.55), navy)
    for sx in (-0.84, 0.84):
        for sy in (-1.45, 1.45):
            b.cylinder(0.34, 0.24, (sx, sy, 0.34), rubber, axis="X", segments=10)
    done(b)
    b = Builder("town_school_bus")
    b.box((2.4, 9.6, 2.0), (0, 0.6, 1.7), bus)
    b.box((2.3, 1.6, 1.1), (0, -5.0, 1.25), bus)
    b.box((2.42, 8.6, 0.6), (0, 0.8, 2.05), glass)
    b.box((2.44, 9.6, 0.12), (0, 0.6, 1.3), black)
    b.box((2.2, 0.1, 0.8), (0, -4.22, 2.1), glass)
    b.box((2.46, 0.2, 0.3), (0, -5.8, 0.75), black)
    for sx in (-1.1, 1.1):
        for sy in (-4.0, 3.2):
            b.cylinder(0.48, 0.3, (sx, sy, 0.48), rubber, axis="X", segments=10)
    done(b)
    b = Builder("town_flatbed")
    b.box((2.2, 2.0, 1.5), (0, -2.4, 1.5), barn_red)
    b.box((2.22, 1.3, 0.6), (0, -2.5, 1.85), glass)
    b.box((2.1, 1.3, 0.8), (0, -3.9, 1.1), barn_red)
    b.box((2.4, 4.6, 0.16), (0, 1.0, 1.15), wood)
    b.box((2.4, 0.1, 0.9), (0, -1.3, 1.65), old_wood)
    for sx in (-1.0, 1.0):
        for sy in (-3.4, 1.8):
            b.cylinder(0.5, 0.3, (sx, sy, 0.5), rubber, axis="X", segments=10)
    done(b)
    b = Builder("town_tractor")
    b.box((1.0, 2.6, 0.8), (0, -0.5, 1.3), green)
    b.box((1.3, 1.3, 1.5), (0, 1.0, 2.0), green)
    b.box((1.32, 1.1, 0.8), (0, 1.0, 2.25), glass)
    b.cylinder(0.06, 1.0, (0.3, -1.2, 2.2), black, segments=5)
    for sx in (-0.85, 0.85):
        b.cylinder(0.85, 0.45, (sx, 1.0, 0.85), rubber, axis="X", segments=12, cap_mat=mustard)
        b.cylinder(0.45, 0.28, (sx * 0.8, -1.5, 0.45), rubber, axis="X", segments=10, cap_mat=mustard)
    done(b)
    b = Builder("town_stock_trailer")
    b.box((2.2, 5.6, 1.9), (0, 0, 1.55), alu)
    for z in (1.0, 1.5, 2.0):
        b.box((2.24, 5.0, 0.12), (0, 0, z), black)
    b.box((0.1, 1.6, 0.1), (0, -3.5, 0.7), steel)
    for sx in (-1.05, 1.05):
        for sy in (0.2, 1.2):
            b.cylinder(0.36, 0.24, (sx, sy, 0.36), rubber, axis="X", segments=10)
    done(b)
    b = Builder("town_rv")
    b.box((2.3, 6.4, 2.2), (0, 0, 1.75), paint)
    b.box((2.32, 6.4, 0.3), (0, 0, 1.4), teal)
    b.box((2.33, 1.4, 0.6), (0, -1.5, 2.1), glass)
    b.box((2.33, 1.0, 0.6), (0, 1.6, 2.1), glass)
    b.box((0.1, 1.5, 0.1), (0, -3.9, 0.7), steel)
    for sx in (-1.05, 1.05):
        b.cylinder(0.36, 0.24, (sx, 0.5, 0.36), rubber, axis="X", segments=10)
    done(b)
    b = Builder("town_boat")
    b.loft([[Vector((-0.9, -2.4, 0.9)), Vector((0.9, -2.4, 0.9)), Vector((0.9, -2.4, 1.6)), Vector((-0.9, -2.4, 1.6))],
            [Vector((-1.0, 0.8, 0.8)), Vector((1.0, 0.8, 0.8)), Vector((1.0, 0.8, 1.6)), Vector((-1.0, 0.8, 1.6))],
            [Vector((-0.15, 2.6, 1.2)), Vector((0.15, 2.6, 1.2)), Vector((0.15, 2.6, 1.65)), Vector((-0.15, 2.6, 1.65))]], paint)
    b.box((1.9, 3.0, 0.1), (0, -0.8, 1.62), sky)
    b.box((0.5, 0.4, 0.9), (0, -2.6, 1.3), black)
    b.box((1.6, 5.4, 0.12), (0, 0, 0.7), steel)
    b.box((0.1, 1.6, 0.1), (0, 3.4, 0.7), steel)
    for sx in (-0.95, 0.95):
        b.cylinder(0.3, 0.2, (sx, -0.8, 0.3), rubber, axis="X", segments=10)
    done(b)

    # --- livestock and farm things
    def animal(name, body_col, face_col, long_horns=False, lying=False, horse=False):
        b = Builder("town_p_" + name)
        z = 0.55 if lying else 1.15
        L = 1.9 if not horse else 1.8
        b.box((0.62, L, 0.7 if not horse else 0.62), (0, 0, z), body_col)
        if not lying:
            for sx in (-0.2, 0.2):
                for sy in (-L / 2 + 0.2, L / 2 - 0.2):
                    b.box((0.16, 0.18, 0.85 if not horse else 1.0), (sx, sy, 0.42 if not horse else 0.5), body_col)
        hz = z + (0.25 if not horse else 0.75)
        if horse:
            b.box((0.3, 0.9, 0.34), (0, -L / 2 - 0.2, z + 0.45), body_col, Matrix.Rotation(-0.9, 4, "X"))
        b.box((0.36, 0.6, 0.4), (0, -L / 2 - (0.3 if not horse else 0.65), hz), face_col)
        b.box((0.1, 0.1, 0.7), (0, L / 2 + 0.03, z - 0.1), hide2)
        if long_horns:
            for sx in (-1, 1):
                _tube(b, (sx * 0.15, -L / 2 - 0.2, hz + 0.2), (sx * 1.0, -L / 2 - 0.3, hz + 0.45), 0.05, cream, 4)
        done(b)
    animal("cow", hide, paint)
    animal("cow2", hide2, hide2)
    animal("cow3", hide, paint, lying=True)
    animal("longhorn", weed, paint, long_horns=True)
    animal("horse", hide, hide, horse=True)
    animal("horse2", grave, grave, horse=True)
    b = Builder("town_hay_bale")
    b.cylinder(0.9, 1.5, (0, 0, 0.9), hay, axis="X", segments=12)
    done(b)
    b = Builder("town_hay_stack")
    for i, (x, z) in enumerate(((-1.0, 0.9), (1.0, 0.9), (0, 2.45))):
        b.cylinder(0.9, 1.5, (x, 0, z), hay, axis="Y", segments=12)
    done(b)
    b = Builder("town_trough")
    b.box((2.6, 0.9, 0.6), (0, 0, 0.35), galv)
    b.box((2.4, 0.7, 0.04), (0, 0, 0.6), pond)
    done(b)

    # --- small clutter (no collider)
    b = Builder("town_p_mailbox")
    b.box((0.09, 0.09, 1.1), (0, 0, 0.55), old_wood)
    b.box((0.2, 0.48, 0.24), (0, -0.1, 1.2), alu)
    b.box((0.03, 0.03, 0.2), (0.12, -0.2, 1.3), sign_red)
    done(b)
    for name, col in (("trash", green), ("trash2", steel)):
        b = Builder("town_p_" + name)
        b.cylinder(0.3, 0.9, (0, 0, 0.45), col, segments=8, radius2=0.34)
        b.cylinder(0.36, 0.08, (0, 0, 0.94), dark, segments=8)
        done(b)
    b = Builder("town_p_bench")
    b.box((1.8, 0.5, 0.08), (0, 0, 0.45), wood)
    b.box((1.8, 0.08, 0.5), (0, 0.24, 0.8), wood)
    for sx in (-0.8, 0.8):
        b.box((0.08, 0.5, 0.45), (sx, 0, 0.22), black)
    done(b)
    b = Builder("town_p_hydrant")
    b.cylinder(0.13, 0.7, (0, 0, 0.35), sign_red, segments=6)
    b.cylinder(0.08, 0.4, (0, 0, 0.5), sign_red, axis="X", segments=5)
    done(b)
    b = Builder("town_p_planter")
    b.box((1.2, 0.5, 0.5), (0, 0, 0.25), wood)
    _blob(b, (0, 0, 0.7), (0.6, 0.3, 0.3), bush, rnd, segments=5, rings=3)
    b.box((0.2, 0.2, 0.15), (0.3, 0, 0.9), pink)
    b.box((0.2, 0.2, 0.15), (-0.3, 0, 0.88), mustard)
    done(b)
    b = Builder("town_p_newsbox")
    b.box((0.5, 0.45, 1.0), (0, 0, 0.55), navy)
    b.box((0.4, 0.05, 0.4), (0, -0.23, 0.8), glass)
    done(b)
    b = Builder("town_p_swing")
    for sx in (-1.6, 1.6):
        for sy in (-1, 1):
            _tube(b, (sx, sy * 0.9, 0), (sx, 0, 2.3), 0.04, sign_red, 4)
    _tube(b, (-1.6, 0, 2.3), (1.6, 0, 2.3), 0.04, sign_red, 4)
    for sx in (-0.7, 0.7):
        b.box((0.45, 0.2, 0.04), (sx, 0, 0.55), navy)
        for k in (-0.2, 0.2):
            b.box((0.015, 0.015, 1.75), (sx + k, 0, 1.42), steel)
    done(b)
    b = Builder("town_p_clothesline")
    for sx in (-2.5, 2.5):
        b.box((0.08, 0.08, 1.9), (sx, 0, 0.95), steel)
        b.box((0.06, 1.2, 0.06), (sx, 0, 1.85), steel)
    for sy in (-0.5, 0.5):
        b.box((5.0, 0.01, 0.01), (0, sy, 1.86), dark)
    for i, col in enumerate((paint, sky, sign_red, paint, mustard)):
        b.box((0.7, 0.02, 0.8 - 0.1 * (i % 2)), (-1.8 + i * 0.9, 0.5 if i % 2 else -0.5, 1.45), col)
    done(b)
    b = Builder("town_p_doghouse")
    gable_y(b, (0.9, 1.1, 0.6), (0, 0, 0), wood, shingle_red, over=0.12)
    b.box((0.4, 0.04, 0.45), (0, -0.56, 0.25), dark)
    done(b)
    b = Builder("town_p_tires")
    for i, (x, y, z) in enumerate(((0, 0, 0.12), (0.05, 0.03, 0.36), (0.7, 0.2, 0.12), (-0.1, 0.75, 0.12), (0.02, 0.01, 0.6))):
        b.cylinder(0.36, 0.22, (x, y, z), rubber, segments=9)
    done(b)
    b = Builder("town_p_pallets")
    for i in range(4):
        b.box((1.2, 1.0, 0.14), (0.04 * i, 0.03 * i, 0.08 + i * 0.16), wood)
    b.box((1.2, 1.0, 0.14), (1.5, 0.2, 0.08), old_wood)
    done(b)
    b = Builder("town_p_drums")
    for i, (x, y, col) in enumerate(((0, 0, navy), (0.65, 0.1, rust), (0.3, 0.6, sign_red))):
        b.cylinder(0.29, 0.88, (x, y, 0.44), col, segments=8)
    done(b)
    b = Builder("town_p_grill")
    b.cylinder(0.3, 0.3, (0, 0, 0.85), black, axis="X", segments=8)
    for sx in (-0.25, 0.25):
        b.box((0.04, 0.04, 0.75), (sx, 0, 0.37), black)
    b.box((0.5, 0.5, 0.04), (1.0, 0.2, 0.42), paint)
    b.box((0.5, 0.04, 0.4), (1.0, 0.45, 0.65), paint)
    for sx in (0.8, 1.2):
        b.box((0.04, 0.04, 0.42), (sx, 0.2, 0.21), alu)
    done(b)
    b = Builder("town_p_picnic")
    b.box((1.8, 0.75, 0.06), (0, 0, 0.76), wood)
    for sy in (-0.65, 0.65):
        b.box((1.8, 0.28, 0.05), (0, sy, 0.45), wood)
    for sx in (-0.7, 0.7):
        b.box((0.07, 1.5, 0.07), (sx, 0, 0.42), old_wood)
        b.box((0.07, 0.07, 0.74), (sx, 0, 0.37), old_wood)
    done(b)
    b = Builder("town_p_bike")
    for sy in (-0.5, 0.5):
        b.cylinder(0.3, 0.04, (0, sy, 0.3), rubber, axis="X", segments=8)
    _tube(b, (0, -0.5, 0.3), (0, 0.5, 0.3), 0.03, sign_red, 4)
    _tube(b, (0, -0.4, 0.3), (0, -0.3, 0.85), 0.03, sign_red, 4)
    done(b)
    b = Builder("town_p_sign_sale")
    b.box((0.06, 0.06, 1.2), (0, 0, 0.6), paint)
    b.box((0.8, 0.04, 0.55), (0, -0.04, 1.05), sign_red)
    b.box((0.6, 0.05, 0.15), (0, -0.05, 1.1), paint)
    done(b)
    b = Builder("town_p_bush")
    _blob(b, (0, 0, 0.55), (0.9, 0.85, 0.6), bush, rnd, segments=6, rings=3)
    done(b)
    b = Builder("town_p_bush2")
    _blob(b, (0, 0, 0.45), (0.8, 0.7, 0.5), sage, rnd, segments=6, rings=3)
    _blob(b, (0.7, 0.3, 0.3), (0.5, 0.5, 0.35), sage, rnd, segments=5, rings=3)
    done(b)
    b = Builder("town_p_tumbleweed")
    _blob(b, (0, 0, 0.45), (0.5, 0.5, 0.45), weed, rnd, segments=6, rings=3)
    done(b)
    b = Builder("town_p_flowers")
    b.box((2.4, 0.7, 0.12), (0, 0, 0.06), hide2)
    for i in range(7):
        b.box((0.2, 0.2, 0.22), (-1.0 + i * 0.33, rnd.uniform(-0.2, 0.2), 0.22), (pink, mustard, paint, sign_red)[i % 4])
    done(b)
    b = Builder("town_p_weeds")
    for i in range(7):
        a = rnd.uniform(0, math.tau)
        x, y = rnd.uniform(-0.9, 0.9), rnd.uniform(-0.9, 0.9)
        b.face([Vector((x - 0.12 * math.cos(a), y - 0.12 * math.sin(a), 0)), Vector((x + 0.12 * math.cos(a), y + 0.12 * math.sin(a), 0)),
                Vector((x + rnd.uniform(-0.2, 0.2), y + rnd.uniform(-0.2, 0.2), rnd.uniform(0.4, 0.8)))], spike)
    done(b)
    b = Builder("town_p_ac")
    b.box((0.9, 0.9, 0.8), (0, 0, 0.45), alu)
    b.cylinder(0.3, 0.04, (0, 0, 0.87), dark, segments=8)
    done(b)
    b = Builder("town_p_lawn_chairs")
    for sx, col in ((-0.5, teal), (0.5, paint)):
        b.box((0.5, 0.5, 0.05), (sx, 0, 0.38), col)
        b.box((0.5, 0.05, 0.5), (sx, 0.25, 0.65), col)
        for k in (-0.2, 0.2):
            b.box((0.03, 0.5, 0.38), (sx + k, 0, 0.19), alu)
    done(b)
    b = Builder("town_p_parking")       # six bays of paint, 16.2 x 5 m
    for i in range(7):
        b.box((0.1, 5.0, 0.02), (-8.1 + i * 2.7, 0, 0.05), paint)
    done(b)
    b = Builder("town_p_crosswalk")     # 14 m across the highway
    for i in range(12):
        b.box((0.5, 3.0, 0.02), (-6.6 + i * 1.2, 0, 0.05), paint)
    done(b)
    b = Builder("town_p_pennants")      # a string of flags over a car lot, 16 m
    for sx in (-8.0, 8.0):
        b.cylinder(0.05, 5.0, (sx, 0, 2.5), steel, segments=5)
    for i in range(16):
        x = -7.5 + i
        z = 4.9 - 0.9 * math.sin(math.pi * (i + 0.5) / 16)
        b.face([Vector((x - 0.25, 0, z)), Vector((x + 0.25, 0, z)), Vector((x, 0, z - 0.55))],
               mat("town_pennant%d" % (i % 3), ((0.85, 0.2, 0.15), (0.95, 0.85, 0.3), (0.2, 0.4, 0.7))[i % 3], rough=0.8, double=True))
    done(b)
    export("town")


if __name__ == "__main__":
    build_car()
    build_rocks()
    build_shrubs()
    build_pole()
    build_markers()
    build_places()
    build_cargo()
    build_cliffs()
    build_town()
