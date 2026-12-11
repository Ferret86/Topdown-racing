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


class Builder:
    """Collects geometry with per-face materials into one mesh object."""

    def __init__(self, name):
        self.name = name
        self.bm = bmesh.new()
        self.mats = []

    def _mi(self, material):
        if material not in self.mats:
            self.mats.append(material)
        return self.mats.index(material)

    def face(self, pts, material):
        verts = [self.bm.verts.new(p) for p in pts]
        f = self.bm.faces.new(verts)
        f.material_index = self._mi(material)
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
        bmesh.ops.recalc_face_normals(self.bm, faces=self.bm.faces)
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
def build_car():
    reset()
    paint = mat("car_paint", (0.90, 0.86, 0.76), rough=0.45)
    accent = mat("car_accent", (0.80, 0.22, 0.08), rough=0.5)
    dark = mat("car_trim", (0.06, 0.06, 0.07), rough=0.8)
    glass = mat("car_glass", (0.07, 0.10, 0.13), rough=0.15, metal=0.3)
    tire = mat("car_tire", (0.04, 0.04, 0.045), rough=0.95)
    rim = mat("car_rim", (0.72, 0.70, 0.66), rough=0.4, metal=0.6)
    lamp = mat("car_lamp", (1.0, 0.93, 0.70), rough=0.3, emit=2.5)
    tail = mat("car_tail", (0.9, 0.06, 0.04), rough=0.3, emit=1.5)
    steel = mat("car_steel", (0.25, 0.25, 0.27), rough=0.5, metal=0.7)

    b = Builder("car_body")

    def section(y, w, zb, zm, zt):
        return [Vector((-w * 0.90, y, zb)), Vector((w * 0.90, y, zb)), Vector((w, y, zm)),
                Vector((w * 0.94, y, zt)), Vector((-w * 0.94, y, zt)), Vector((-w, y, zm))]

    # lower body: rear -> front
    b.loft([
        section(-2.06, 0.76, 0.46, 0.64, 0.88),
        section(-1.86, 0.86, 0.32, 0.62, 0.97),
        section(-0.30, 0.88, 0.30, 0.62, 1.00),
        section(0.95, 0.87, 0.30, 0.62, 0.97),
        section(1.84, 0.85, 0.32, 0.60, 0.86),
        section(2.08, 0.75, 0.44, 0.60, 0.78),
    ], paint)

    # greenhouse: glass sides, painted roof
    def cabin(y0, y1, w, z):
        return [Vector((-w, y0, z)), Vector((w, y0, z)), Vector((w, y1, z)), Vector((-w, y1, z))]

    low = cabin(-1.84, 0.90, 0.82, 0.985)
    top = cabin(-1.50, 0.22, 0.68, 1.43)
    for i in range(4):
        j = (i + 1) % 4
        b.face([low[i], low[j], top[j], top[i]], glass)
    b.face(top, paint)
    # pillars
    for sx in (-1, 1):
        for (y0, z0), (y1, z1) in (((0.90, 0.985), (0.22, 1.43)), ((-1.84, 0.985), (-1.50, 1.43))):
            d = Vector((0, y1 - y0, z1 - z0))
            rot = Matrix.Rotation(math.atan2(d.z, d.y), 4, "X")
            b.box((0.07, d.length, 0.07), (sx * 0.75, (y0 + y1) / 2, (z0 + z1) / 2), paint, rot)
        b.box((0.06, 0.07, 0.46), (sx * 0.755, -0.52, 1.20), paint,
              Matrix.Rotation(sx * -0.29, 4, "Y"))
    b.box((1.40, 1.78, 0.05), (0, -0.64, 1.445), paint)  # roof skin

    # bumpers, skid plate, bull bar
    b.box((1.66, 0.20, 0.20), (0, 2.10, 0.46), dark)
    b.box((1.66, 0.18, 0.20), (0, -2.08, 0.50), dark)
    b.box((1.00, 0.50, 0.05), (0, 1.80, 0.29), steel)
    for sx in (-0.42, 0.42):
        b.box((0.06, 0.06, 0.46), (sx, 2.22, 0.66), steel)
    b.box((0.96, 0.06, 0.06), (0, 2.22, 0.88), steel)
    b.box((0.96, 0.06, 0.06), (0, 2.22, 0.62), steel)

    # lights
    for sx in (-0.56, 0.56):
        b.box((0.30, 0.06, 0.14), (sx, 2.085, 0.70), lamp)
        b.box((0.26, 0.06, 0.12), (sx, -2.07, 0.78), tail)
    # rally lamp pod on the bull bar
    for sx in (-0.26, 0.26):
        b.cylinder(0.11, 0.08, (sx, 2.28, 0.76), dark, axis="Y", segments=8, cap_mat=lamp)

    # stripes + hood vent + door numbers
    b.box((0.34, 4.02, 0.012), (0, 0.02, 1.0), accent)
    b.box((0.36, 1.50, 0.012), (0, -0.64, 1.475), accent)
    for sx in (-1, 1):
        b.box((0.012, 2.9, 0.10), (sx * 0.884, -0.10, 0.50), accent)
        b.box((0.012, 0.56, 0.36), (sx * 0.888, -0.05, 0.76), mat("car_plate", (0.95, 0.95, 0.93)))
    b.box((0.50, 0.40, 0.05), (0, 1.25, 0.995), dark)

    # fender flares
    for sx in (-1, 1):
        for wy in (1.32, -1.28):
            b.box((0.10, 0.98, 0.10), (sx * 0.90, wy, 0.80), dark)
            for dy in (-0.50, 0.50):
                b.box((0.10, 0.10, 0.30), (sx * 0.90, wy + dy, 0.66), dark)
        b.box((0.03, 0.26, 0.34), (sx * 0.84, -1.74, 0.36), dark)  # mud flaps

    # roof rack with spare wheel and light bar
    for sy in (-1.25, -0.15):
        b.box((1.34, 0.05, 0.05), (0, sy, 1.52), steel)
    for sx in (-0.64, 0.64):
        b.box((0.05, 1.15, 0.05), (sx, -0.70, 1.52), steel)
    b.cylinder(0.33, 0.20, (0, -0.72, 1.65), tire, axis="Z", segments=12)
    b.cylinder(0.17, 0.21, (0, -0.72, 1.655), rim, axis="Z", segments=8)
    b.box((1.00, 0.09, 0.10), (0, 0.12, 1.53), dark)
    for sx in (-0.36, -0.12, 0.12, 0.36):
        b.box((0.18, 0.03, 0.07), (sx, 0.175, 1.53), lamp)
    # mirrors
    for sx in (-1, 1):
        b.box((0.16, 0.06, 0.10), (sx * 0.95, 0.72, 1.04), dark)
    b.finish()

    for name, x, y in (("wheel_fl", -0.80, 1.32), ("wheel_fr", 0.80, 1.32),
                       ("wheel_rl", -0.80, -1.28), ("wheel_rr", 0.80, -1.28)):
        w = Builder(name)
        w.cylinder(0.37, 0.27, (0, 0, 0), tire, axis="X", segments=14)
        side = 1 if x > 0 else -1
        w.cylinder(0.22, 0.05, (side * 0.125, 0, 0), rim, axis="X", segments=8)
        w.cylinder(0.07, 0.04, (side * 0.16, 0, 0), dark, axis="X", segments=6)
        obj = w.finish()
        obj.location = (x, y, 0.37)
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
