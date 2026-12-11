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


def export(name):
    bpy.ops.wm.save_as_mainfile(filepath=os.path.join(BLENDS, name + ".blend"))
    bpy.ops.object.select_all(action="SELECT")
    bpy.ops.export_scene.gltf(filepath=os.path.join(MODELS, name + ".glb"),
                              export_format="GLB", use_selection=True,
                              export_apply=True, export_yup=True)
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

    # load bed: floor, rails, tailgate, spares, jerry cans, roll bar
    b.box((1.36, 1.30, 0.02), (0, -1.32, 1.0), dark)
    for sx in (-1, 1):
        b.box((0.09, 1.38, 0.12), (sx * 0.72, -1.31, 1.05), paint)
        b.box((0.10, 1.38, 0.02), (sx * 0.72, -1.31, 1.115), dark)
    b.box((1.52, 0.07, 0.12), (0, -2.0, 1.04), paint)
    b.box((1.52, 0.08, 0.02), (0, -2.0, 1.105), dark)
    b.box((1.36, 0.06, 0.12), (0, -0.66, 1.05), dark)
    _build_wheel(b, 1, tire, rim, dark, steel, centre=(-0.26, -1.52, 1.16), axis_up=True)
    for i, sx in enumerate((0.30, 0.52)):
        b.box((0.17, 0.36, 0.44), (sx, -1.72, 1.23), accent if i == 0 else mat("car_can", (0.30, 0.34, 0.20), rough=0.7))
        b.box((0.05, 0.05, 0.05), (sx, -1.60, 1.47), dark)
        b.box((0.03, 0.18, 0.03), (sx, -1.74, 1.47), dark)
    b.box((0.50, 0.42, 0.26), (0.40, -1.10, 1.14), steel)        # tool box
    b.box((0.52, 0.44, 0.02), (0.40, -1.10, 1.275), dark)
    _tube(b, (-0.2, -0.92, 1.03), (-0.2, -1.05, 1.03), 0.012, accent, 5)  # ratchet strap
    for sx in (-0.70, 0.70):
        _tube(b, (sx, -0.74, 1.0), (sx * 0.93, -0.74, 1.56), 0.035, steel, 8)
        _tube(b, (sx * 0.93, -0.74, 1.56), (sx, -1.50, 1.08), 0.03, steel, 8)
    _tube(b, (-0.66, -0.74, 1.56), (0.66, -0.74, 1.56), 0.035, steel, 8)
    for sx in (-0.42, -0.14, 0.14, 0.42):
        b.cylinder(0.095, 0.08, (sx, -0.72, 1.67), dark, axis="Y", segments=10, cap_mat=lamp)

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


if __name__ == "__main__":
    build_car()
    build_rocks()
    build_shrubs()
    build_pole()
    build_markers()
