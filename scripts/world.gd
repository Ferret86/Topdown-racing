extends Node3D
## Builds the desert coast from assets/world/world.json (see tools/build_world.py):
## terrain, sea, lighting, props and the race route.

const WATER_CELL := 1.5  ## sea mesh resolution in metres
const DEEP_WATER_Y := -1.3

var size := 1024.0
var samples := 513
var cell := 2.0
var road_half_width := 7.0
var heights := PackedFloat32Array()
var route := PackedVector3Array()
var checkpoints := PackedInt32Array()
var places: Array[Dictionary] = []   ## delivery locations: id, name, pos, yaw

var _data: Dictionary
var _height_tex: ImageTexture
var _road_tex: ImageTexture
var _noise_tex: NoiseTexture2D
var _beacons: Array[MeshInstance3D] = []


func _ready() -> void:
	var json: JSON = load("res://assets/world/world.json")
	_data = json.data
	size = _data["size"]
	samples = int(_data["samples"])
	cell = size / float(samples - 1)
	road_half_width = _data["road_half_width"]

	var raw := Marshalls.base64_to_raw(_data["height_f32"])
	heights = raw.to_float32_array()
	_height_tex = ImageTexture.create_from_image(
			Image.create_from_data(samples, samples, false, Image.FORMAT_RF, raw))
	_road_tex = ImageTexture.create_from_image(Image.create_from_data(
			samples, samples, false, Image.FORMAT_R8, Marshalls.base64_to_raw(_data["road_u8"])))
	for p in _data["route"]:
		route.append(Vector3(p[0], p[1], p[2]))
	for c in _data["checkpoints"]:
		checkpoints.append(int(c))

	_noise_tex = _make_noise(FastNoiseLite.TYPE_SIMPLEX_SMOOTH, 0.012, false)
	_build_environment()
	_build_terrain()
	_build_water()
	_build_rocks()
	_build_shrubs()
	_build_poles()
	_build_route_markers()
	_build_places()


# ---------------------------------------------------------------- queries ---

func height_at(x: float, z: float) -> float:
	var fx := clampf((x + size * 0.5) / cell, 0.0, samples - 1.001)
	var fz := clampf((z + size * 0.5) / cell, 0.0, samples - 1.001)
	var ix := int(fx)
	var iz := int(fz)
	var tx := fx - ix
	var tz := fz - iz
	var i := iz * samples + ix
	var a := lerpf(heights[i], heights[i + 1], tx)
	var b := lerpf(heights[i + samples], heights[i + samples + 1], tx)
	return lerpf(a, b, tz)


func route_dir(index: int) -> Vector3:
	var n := route.size()
	var d := route[(index + 2) % n] - route[(index - 2 + n) % n]
	d.y = 0.0
	return d.normalized()


## Transform on the route with -Z pointing along the driving direction.
func route_transform(index: int, back_offset := 0.0, height := 0.8) -> Transform3D:
	var n := route.size()
	index = ((index % n) + n) % n
	var dir := route_dir(index)
	var pos := route[index] - dir * back_offset
	pos.y = height_at(pos.x, pos.z) + height
	return Transform3D(Basis.looking_at(dir, Vector3.UP), pos)


func nearest_route_index(pos: Vector3, hint := -1, window := 60) -> int:
	var n := route.size()
	var best := 0
	var best_d := INF
	var from := 0
	var count := n
	if hint >= 0:
		from = hint - window / 4
		count = window
	for k in count:
		var i := ((from + k) % n + n) % n
		var d := Vector2(route[i].x - pos.x, route[i].z - pos.z).length_squared()
		if d < best_d:
			best_d = d
			best = i
	return best


func is_out_of_bounds(pos: Vector3) -> bool:
	return absf(pos.x) > 485.0 or pos.z > 485.0 or pos.z < -500.0 or pos.y < DEEP_WATER_Y


func hide_checkpoint_beacons() -> void:
	for b in _beacons:
		b.visible = false


func set_active_checkpoint(cp: int) -> void:
	var t := route_transform(checkpoints[cp], 0.0, 0.0)
	var side := t.basis.x
	for i in 2:
		var p := t.origin + side * (road_half_width + 2.0) * (1.0 if i == 0 else -1.0)
		p.y = height_at(p.x, p.z) + 7.0
		_beacons[i].position = p
		_beacons[i].visible = true


# ---------------------------------------------------------------- builders ---

func _make_noise(type: FastNoiseLite.NoiseType, freq: float, normal: bool) -> NoiseTexture2D:
	var noise := FastNoiseLite.new()
	noise.noise_type = type
	noise.frequency = freq
	noise.fractal_octaves = 4
	var tex := NoiseTexture2D.new()
	tex.width = 512
	tex.height = 512
	tex.seamless = true
	tex.generate_mipmaps = true
	tex.as_normal_map = normal
	tex.bump_strength = 6.0
	tex.noise = noise
	return tex


func _build_environment() -> void:
	var sun := DirectionalLight3D.new()
	sun.name = "Sun"
	sun.light_color = Color(1.0, 0.93, 0.80)
	sun.light_energy = 1.55
	sun.shadow_enabled = true
	sun.directional_shadow_mode = DirectionalLight3D.SHADOW_PARALLEL_4_SPLITS
	sun.directional_shadow_max_distance = 190.0
	sun.directional_shadow_blend_splits = true
	sun.shadow_bias = 0.05
	sun.shadow_normal_bias = 1.5
	sun.shadow_blur = 1.4
	add_child(sun)
	# low sun from the north-west: long shadows falling towards the viewer
	sun.look_at_from_position(Vector3.ZERO, Vector3(0.66, -0.40, 0.62), Vector3.UP)

	var env := Environment.new()
	env.background_mode = Environment.BG_COLOR
	env.background_color = Color(0.80, 0.72, 0.58)
	env.ambient_light_source = Environment.AMBIENT_SOURCE_COLOR
	env.ambient_light_color = Color(0.74, 0.70, 0.78)
	env.ambient_light_energy = 0.62
	env.tonemap_mode = Environment.TONE_MAPPER_FILMIC
	env.tonemap_white = 1.4
	env.ssao_enabled = true
	env.ssao_radius = 1.2
	env.ssao_intensity = 1.6
	env.glow_enabled = true
	env.glow_intensity = 0.35
	env.glow_bloom = 0.04
	env.glow_hdr_threshold = 1.05
	env.fog_enabled = true
	env.fog_light_color = Color(0.93, 0.82, 0.62)
	env.fog_density = 0.0012
	env.fog_sun_scatter = 0.1
	env.adjustment_enabled = true
	env.adjustment_saturation = 1.0
	env.adjustment_contrast = 1.04
	var we := WorldEnvironment.new()
	we.name = "Environment"
	we.environment = env
	add_child(we)


func _build_terrain() -> void:
	var plane := PlaneMesh.new()
	plane.size = Vector2(size, size)
	plane.subdivide_width = samples - 2
	plane.subdivide_depth = samples - 2
	var mat := ShaderMaterial.new()
	mat.shader = load("res://shaders/sand.gdshader")
	mat.set_shader_parameter("height_tex", _height_tex)
	mat.set_shader_parameter("road_tex", _road_tex)
	mat.set_shader_parameter("noise_tex", _noise_tex)
	mat.set_shader_parameter("ripple_normal", _make_noise(FastNoiseLite.TYPE_SIMPLEX_SMOOTH, 0.03, true))
	mat.set_shader_parameter("world_size", size)
	mat.set_shader_parameter("samples", float(samples))
	var mi := MeshInstance3D.new()
	mi.name = "Terrain"
	mi.mesh = plane
	mi.material_override = mat
	mi.custom_aabb = AABB(Vector3(-size * 0.5, -20.0, -size * 0.5), Vector3(size, 90.0, size))
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_ON
	add_child(mi)

	var shape := HeightMapShape3D.new()
	shape.map_width = samples
	shape.map_depth = samples
	shape.map_data = heights
	var cs := CollisionShape3D.new()
	cs.shape = shape
	cs.scale = Vector3(cell, 1.0, cell)
	var body := StaticBody3D.new()
	body.name = "TerrainBody"
	var pm := PhysicsMaterial.new()
	pm.friction = 0.9
	body.physics_material_override = pm
	body.add_child(cs)
	add_child(body)


func _build_water() -> void:
	var mat := ShaderMaterial.new()
	mat.shader = load("res://shaders/water.gdshader")
	mat.set_shader_parameter("height_tex", _height_tex)
	mat.set_shader_parameter("noise_tex", _noise_tex)
	mat.set_shader_parameter("normal_a", _make_noise(FastNoiseLite.TYPE_SIMPLEX_SMOOTH, 0.02, true))
	mat.set_shader_parameter("normal_b", _make_noise(FastNoiseLite.TYPE_PERLIN, 0.035, true))
	var foam := _make_noise(FastNoiseLite.TYPE_CELLULAR, 0.035, false)
	(foam.noise as FastNoiseLite).cellular_return_type = FastNoiseLite.RETURN_DISTANCE2_SUB
	(foam.noise as FastNoiseLite).fractal_octaves = 2
	mat.set_shader_parameter("foam_tex", foam)
	mat.set_shader_parameter("world_size", size)
	mat.set_shader_parameter("samples", float(samples))

	# finely tessellated strip along the coast: this is where the waves have geometry
	var south := -size * 0.5
	for i in samples * samples:
		if heights[i] < 0.6:
			south = maxf(south, -size * 0.5 + float(i / samples) * cell)
	south += 6.0
	var depth := south + size * 0.5
	var plane := PlaneMesh.new()
	plane.size = Vector2(size, depth)
	plane.subdivide_width = int(size / WATER_CELL)
	plane.subdivide_depth = int(depth / WATER_CELL)
	var mi := MeshInstance3D.new()
	mi.name = "Sea"
	mi.mesh = plane
	mi.material_override = mat
	mi.position = Vector3(0.0, 0.0, -size * 0.5 + depth * 0.5)
	mi.custom_aabb = AABB(Vector3(-size * 0.5, -2.0, -depth * 0.5), Vector3(size, 4.0, depth))
	mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(mi)

	# flat open sea beyond the heightfield
	var far_mat: ShaderMaterial = mat.duplicate()
	far_mat.set_shader_parameter("wave_scale", 0.0)
	var far_plane := PlaneMesh.new()
	far_plane.size = Vector2(4000.0, 2000.0)
	var far := MeshInstance3D.new()
	far.name = "OpenSea"
	far.mesh = far_plane
	far.material_override = far_mat
	far.position = Vector3(0.0, 0.0, -size * 0.5 - 1000.0)
	far.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	add_child(far)
	# opaque sea floor out there so the horizon never shows the void
	var floor_mat := StandardMaterial3D.new()
	floor_mat.albedo_color = Color(0.45, 0.40, 0.30)
	var fl := MeshInstance3D.new()
	fl.mesh = far_plane
	fl.material_override = floor_mat
	fl.position = Vector3(0.0, float(heights[samples / 2]), -size * 0.5 - 1000.0)
	add_child(fl)


func _meshes_from(path: String) -> Dictionary:
	var out := {}
	var scene: Node = (load(path) as PackedScene).instantiate()
	for node in scene.find_children("*", "MeshInstance3D", true, false):
		out[String(node.name)] = (node as MeshInstance3D).mesh
	scene.free()
	return out


func _prop_transform(p: Array) -> Transform3D:
	var b := Basis(Vector3.UP, p[3]).scaled(Vector3.ONE * float(p[4]))
	return Transform3D(b, Vector3(p[0], p[1], p[2]))


func _add_multimesh(mesh: Mesh, transforms: Array[Transform3D], shadows := true) -> void:
	if transforms.is_empty():
		return
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	mm.mesh = mesh
	mm.instance_count = transforms.size()
	for i in transforms.size():
		mm.set_instance_transform(i, transforms[i])
	var mmi := MultiMeshInstance3D.new()
	mmi.multimesh = mm
	mmi.cast_shadow = (GeometryInstance3D.SHADOW_CASTING_SETTING_ON if shadows
			else GeometryInstance3D.SHADOW_CASTING_SETTING_OFF)
	add_child(mmi)


func _build_rocks() -> void:
	var meshes := _meshes_from("res://assets/models/rocks.glb")
	var body := StaticBody3D.new()
	body.name = "Rocks"
	add_child(body)
	var shapes := {}
	for v in 4:
		var mesh: Mesh = meshes["rock_%d" % v]
		shapes[v] = mesh.create_convex_shape(true, true)
		var list: Array[Transform3D] = []
		for p in _data["rocks"]:
			if int(p[5]) == v:
				var t := _prop_transform(p)
				list.append(t)
				var cs := CollisionShape3D.new()
				cs.shape = shapes[v]
				cs.transform = t
				body.add_child(cs)
		_add_multimesh(mesh, list)
		var small: Array[Transform3D] = []
		for p in _data["pebbles"]:
			if int(p[5]) == v:
				small.append(_prop_transform(p))
		_add_multimesh(mesh, small)


func _build_shrubs() -> void:
	var meshes := _meshes_from("res://assets/models/shrubs.glb")
	for v in 3:
		var list: Array[Transform3D] = []
		for p in _data["shrubs"]:
			if int(p[5]) == v:
				list.append(_prop_transform(p))
		_add_multimesh(meshes["shrub_%d" % v], list)


func _build_poles() -> void:
	var mesh: Mesh = _meshes_from("res://assets/models/power_pole.glb")["power_pole"]
	var body := StaticBody3D.new()
	body.name = "Poles"
	add_child(body)
	var shape := CylinderShape3D.new()
	shape.radius = 0.22
	shape.height = 9.0
	var list: Array[Transform3D] = []
	var rng := RandomNumberGenerator.new()
	rng.seed = 5
	for p in _data["poles"]:
		var basis := Basis(Vector3.UP, p[3])
		basis = basis * Basis(Vector3.RIGHT, rng.randf_range(-0.05, 0.05)) * Basis(Vector3.BACK, rng.randf_range(-0.05, 0.05))
		var t := Transform3D(basis, Vector3(p[0], p[1], p[2]))
		list.append(t)
		var cs := CollisionShape3D.new()
		cs.shape = shape
		cs.transform = t * Transform3D(Basis(), Vector3(0, 4.3, 0))
		body.add_child(cs)
	_add_multimesh(mesh, list)

	# sagging wires between neighbouring poles
	var verts := PackedVector3Array()
	var attach: Array[Vector3] = [Vector3(-1.1, 8.25, -0.08), Vector3(1.1, 8.25, -0.08),
			Vector3(-0.65, 7.45, -0.08), Vector3(0.65, 7.45, -0.08)]
	for i in list.size() - 1:
		if list[i].origin.distance_to(list[i + 1].origin) > 60.0:
			continue
		for a in attach:
			var p0 := list[i] * a
			var p1 := list[i + 1] * a
			var prev := p0
			for s in range(1, 13):
				var k := s / 12.0
				var q := p0.lerp(p1, k)
				q.y -= 4.0 * k * (1.0 - k) * 1.4
				verts.append(prev)
				verts.append(q)
				prev = q
	if verts.size() > 0:
		var arrays := []
		arrays.resize(Mesh.ARRAY_MAX)
		arrays[Mesh.ARRAY_VERTEX] = verts
		var am := ArrayMesh.new()
		am.add_surface_from_arrays(Mesh.PRIMITIVE_LINES, arrays)
		var wm := StandardMaterial3D.new()
		wm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
		wm.albedo_color = Color(0.12, 0.10, 0.09)
		am.surface_set_material(0, wm)
		var mi := MeshInstance3D.new()
		mi.name = "Wires"
		mi.mesh = am
		add_child(mi)


func _build_places() -> void:
	var meshes := _meshes_from("res://assets/models/places.glb")
	for p in _data.get("places", []):
		var pos := Vector3(p["x"], p["y"], p["z"])
		var xf := Transform3D(Basis(Vector3.UP, p["yaw"]), pos)
		var mesh: Mesh = meshes["place_" + String(p["id"])]
		var mi := MeshInstance3D.new()
		mi.name = "Place_" + String(p["id"])
		mi.mesh = mesh
		mi.transform = xf
		add_child(mi)
		var body := StaticBody3D.new()
		var cs := CollisionShape3D.new()
		cs.shape = mesh.create_trimesh_shape()
		body.add_child(cs)
		body.transform = xf
		add_child(body)
		places.append({"id": p["id"], "name": p["name"], "pos": pos, "yaw": float(p["yaw"])})


## Parking spot of a place, facing out of the bay.
func place_transform(index: int, height := 0.8) -> Transform3D:
	var p: Dictionary = places[index]
	var pos: Vector3 = p["pos"]
	return Transform3D(Basis(Vector3.UP, p["yaw"]), pos + Vector3(0, height, 0))


func _build_route_markers() -> void:
	var meshes := _meshes_from("res://assets/models/markers.glb")
	var n := route.size()
	# posts along both edges
	var posts: Array[Transform3D] = []
	var step := 14
	for i in range(0, n, step):
		var t := route_transform(i, 0.0, 0.0)
		var side := 1.0 if (i / step) % 2 == 0 else -1.0
		var p := t.origin + t.basis.x * side * (road_half_width + 1.0)
		p.y = height_at(p.x, p.z)
		posts.append(Transform3D(t.basis, p))
	_add_multimesh(meshes["route_post"], posts)

	# flag gates at every checkpoint, banner at start/finish
	var flags: Array[Transform3D] = []
	for c in checkpoints.size():
		var t := route_transform(checkpoints[c], 0.0, 0.0)
		if c == 0:
			var banner := MeshInstance3D.new()
			banner.name = "FinishBanner"
			banner.mesh = meshes["finish_banner"]
			banner.transform = Transform3D(t.basis, t.origin - Vector3(0, 0.1, 0))
			add_child(banner)
			continue
		for side in [-1.0, 1.0]:
			var p: Vector3 = t.origin + t.basis.x * side * (road_half_width + 2.0)
			p.y = height_at(p.x, p.z)
			flags.append(Transform3D(t.basis.rotated(Vector3.UP, PI * 0.5), p))
	_add_multimesh(meshes["gate_flag"], flags)

	# light beams marking the next checkpoint
	var beam := CylinderMesh.new()
	beam.top_radius = 0.55
	beam.bottom_radius = 0.55
	beam.height = 14.0
	beam.radial_segments = 10
	beam.cap_top = false
	beam.cap_bottom = false
	var bm := StandardMaterial3D.new()
	bm.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	bm.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	bm.blend_mode = BaseMaterial3D.BLEND_MODE_ADD
	bm.cull_mode = BaseMaterial3D.CULL_DISABLED
	bm.albedo_color = Color(1.0, 0.55, 0.15, 0.30)
	for i in 2:
		var mi := MeshInstance3D.new()
		mi.mesh = beam
		mi.material_override = bm
		mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		mi.visible = false
		add_child(mi)
		_beacons.append(mi)
