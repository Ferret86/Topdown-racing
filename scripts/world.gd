extends Node3D
## The streamed game world (built by tools/build_world.py).
##
## Only the tiles around the focus (the car) exist at any time: terrain, sea, props and
## colliders are created when a tile comes into range and freed when it falls behind.
## Memory and draw cost therefore depend on the view, not on the size of the world.
##   assets/world/world.json  global data: routes, roads, places, power line
##   assets/world/tiles.bin   one compressed blob per 256 m tile

const TILE_PATH := "res://assets/world/tiles.bin"
const WATER_CELL := 1.6       ## sea mesh resolution in metres
const DEEP_WATER_Y := -1.3
const LOAD_DIST := 250.0      ## tiles closer than this to the focus are loaded
const KEEP_DIST := 380.0      ## ... and kept until they are this far away
const MAX_JOBS := 3
const HEIGHT_CACHE := 64      ## height grids kept for queries outside the loaded area

var min_x := 0.0
var min_z := 0.0
var max_x := 0.0
var max_z := 0.0
var tiles_x := 1
var tiles_z := 1
var tile_cells := 128
var cell := 2.0
var tile_size := 256.0
var road_half_width := 7.0
var route := PackedVector3Array()
var checkpoints := PackedInt32Array()
var places: Array[Dictionary] = []   ## delivery locations: id, name, pos, yaw
var roads: Array[PackedVector2Array] = []
var overview: Texture2D              ## top-down map of the whole world, 8 m per pixel
var focus_node: Node3D               ## tiles are streamed around this node
var extra_focus: Array[Vector3] = [] ## further points that need terrain (fixed cameras)

var _data: Dictionary
var _h_unit := 1.0 / 128.0
var _n := 131                        # samples per tile side incl. one sample of margin
var _offsets := PackedInt64Array()
var _sizes := PackedInt32Array()
var _raws := PackedInt32Array()
var _tiles := {}                     # Vector2i -> {root: Node3D, h: PackedFloat32Array}
var _jobs := {}                      # Vector2i -> true while a worker thread decodes it
var _done: Array[Dictionary] = []
var _mutex := Mutex.new()
var _hcache := {}
var _last_focus := Vector3(INF, INF, INF)
var _mood := -1.0                    # current blend of light and haze: 0 desert .. 1 rock coast
var _features := {}                  # Vector2i -> {poles: [int], places: [int]}
var _pole_xf: Array[Transform3D] = []

var _noise_tex: NoiseTexture2D
var _sand_mat: ShaderMaterial
var _water_mat: ShaderMaterial
var _tile_mesh: PlaneMesh
var _cliff_mesh: PlaneMesh            # 1 m grid for tiles with rock faces
var _water_mesh: PlaneMesh
var _rock_meshes: Array[Mesh] = []
var _rock_shapes: Array[Shape3D] = []
var _shrub_meshes: Array[Mesh] = []
var _pole_mesh: Mesh
var _pole_shape: CylinderShape3D
var _wire_mat: StandardMaterial3D
var _place_meshes := {}
var _place_shapes := {}
var _cliff_meshes := {}
var _cliff_shapes := {}
var _cliff_mat: ShaderMaterial
var _buildings: Array = []           # town buildings, trees and props: [model, x, y, z, yaw, scale, stretch along X]
var _town_meshes := {}
var _town_shapes := {}
var start_place := 0                 # index of the place the career starts at
var _cliffs: Array = []              # modelled rock formations: [model, x, y, z, yaw, scale]
var _terrain_physics: PhysicsMaterial
var _beacons: Array[MeshInstance3D] = []


func _ready() -> void:
	var json: JSON = load("res://assets/world/world.json")
	_data = json.data
	min_x = _data["min_x"]
	min_z = _data["min_z"]
	tiles_x = int(_data["tiles_x"])
	tiles_z = int(_data["tiles_z"])
	tile_cells = int(_data["tile_cells"])
	cell = _data["cell"]
	tile_size = tile_cells * cell
	max_x = min_x + tiles_x * tile_size
	max_z = min_z + tiles_z * tile_size
	_n = tile_cells + 3
	_h_unit = _data["h_unit"]
	road_half_width = _data["road_half_width"]
	overview = load("res://assets/world/overview.png")
	_read_index()

	for p in _data["route"]:
		route.append(Vector3(p[0], p[1], p[2]))
	for c in _data["checkpoints"]:
		checkpoints.append(int(c))
	for r in _data["roads"]:
		var line := PackedVector2Array()
		for p in r["points"]:
			line.append(Vector2(p[0], p[1]))
		roads.append(line)

	_noise_tex = _make_noise(FastNoiseLite.TYPE_SIMPLEX_SMOOTH, 0.012, false)
	_build_environment()
	_setup_terrain()
	_setup_water()
	_setup_props()
	_setup_places()
	_setup_towns()
	_build_route_markers()


func _read_index() -> void:
	var f := FileAccess.open(TILE_PATH, FileAccess.READ)
	assert(f != null and f.get_buffer(4).get_string_from_ascii() == "TDRW", "missing or invalid tiles.bin")
	f.get_32()  # version
	assert(int(f.get_32()) == tiles_x and int(f.get_32()) == tiles_z)
	for i in tiles_x * tiles_z:
		_offsets.append(f.get_64())
		_sizes.append(f.get_32())
		_raws.append(f.get_32())


# ---------------------------------------------------------------- queries ---

func height_at(x: float, z: float) -> float:
	var fx := clampf((x - min_x) / cell, 0.0, tiles_x * tile_cells - 0.001)
	var fz := clampf((z - min_z) / cell, 0.0, tiles_z * tile_cells - 0.001)
	var tx := int(fx) / tile_cells
	var tz := int(fz) / tile_cells
	var h := _heights_for(Vector2i(tx, tz))
	fx += 1.0 - tx * tile_cells
	fz += 1.0 - tz * tile_cells
	var ix := int(fx)
	var iz := int(fz)
	var i := iz * _n + ix
	var a := lerpf(h[i], h[i + 1], fx - ix)
	var b := lerpf(h[i + _n], h[i + _n + 1], fx - ix)
	return lerpf(a, b, fz - iz)


func _heights_for(key: Vector2i) -> PackedFloat32Array:
	if _tiles.has(key):
		return _tiles[key]["h"]
	if not _hcache.has(key):
		if _hcache.size() >= HEIGHT_CACHE:
			_hcache.erase(_hcache.keys()[0])
		_hcache[key] = _decode_tile(key, false)["h"]
	return _hcache[key]


func route_dir(index: int) -> Vector3:
	var n := route.size()
	var d := route[(index + 2) % n] - route[(index - 2 + n) % n]
	d.y = 0.0
	return d.normalized()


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
	return (pos.x < min_x + 27.0 or pos.x > max_x - 27.0 or pos.z > max_z - 27.0
			or pos.z < min_z + 12.0 or pos.y < DEEP_WATER_Y)


## Parking spot of a place, facing out of the bay.
func place_transform(index: int, height := 0.8) -> Transform3D:
	var p: Dictionary = places[index]
	var pos: Vector3 = p["pos"]
	return Transform3D(Basis(Vector3.UP, p["yaw"]), pos + Vector3(0, height, 0))


func loaded_tile_count() -> int:
	return _tiles.size()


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


# -------------------------------------------------------------- streaming ---

func _physics_process(_delta: float) -> void:
	var points: Array[Vector3] = []
	if focus_node != null:
		points.append(focus_node.global_position)
	points.append_array(extra_focus)
	if points.is_empty():
		return
	# after a teleport the ground has to exist right away; otherwise tiles stream in
	var jumped := points[0].distance_to(_last_focus) > 40.0
	_last_focus = points[0]

	_update_mood(points[-1])

	var wanted := {}
	for p in points:
		var lo := _tile_of(p.x - LOAD_DIST, p.z - LOAD_DIST)
		var hi := _tile_of(p.x + LOAD_DIST, p.z + LOAD_DIST)
		for tz in range(lo.y, hi.y + 1):
			for tx in range(lo.x, hi.x + 1):
				var key := Vector2i(tx, tz)
				var d := _tile_distance(key, p)
				if d <= LOAD_DIST:
					wanted[key] = minf(d, wanted.get(key, INF))

	for key in _tiles.keys():
		var far := true
		for p in points:
			if _tile_distance(key, p) <= KEEP_DIST:
				far = false
		if far:
			_tiles[key]["root"].queue_free()
			_hcache.erase(key)
			_tiles.erase(key)

	var missing: Array = []
	for key in wanted:
		if not _tiles.has(key):
			missing.append(key)
	missing.sort_custom(func(a, b): return wanted[a] < wanted[b])
	if jumped:
		for key in missing:
			_spawn_tile(key, _decode_tile(key, true))
		return
	for key in missing:
		if _jobs.size() >= MAX_JOBS:
			break
		if not _jobs.has(key):
			_jobs[key] = true
			WorkerThreadPool.add_task(_job.bind(key))

	# hand over at most one finished tile per tick to keep frames even
	_mutex.lock()
	var d: Dictionary = {} if _done.is_empty() else _done.pop_front()
	_mutex.unlock()
	if not d.is_empty():
		_jobs.erase(d["key"])
		if wanted.has(d["key"]) and not _tiles.has(d["key"]):
			_spawn_tile(d["key"], d)


## 0 in the desert .. 1 on the rock coast, read from the ground mask of a loaded tile.
func rock_coast_at(x: float, z: float) -> float:
	var key := _tile_of(x, z)
	if not _tiles.has(key):
		return -1.0
	var o := _tile_origin(key)
	var px := clampi(int((x - o.x) / cell) + 1, 0, _n - 1)
	var pz := clampi(int((z - o.y) / cell) + 1, 0, _n - 1)
	var cover: Color = (_tiles[key]["biome"] as Image).get_pixel(px, pz)
	var ground: Color = (_tiles[key]["mask"] as Image).get_pixel(px, pz)
	# everything but the sand desert shares the clear light of the rock coast for now
	# (ground.b is bare rock on the rock coast and prairie in the dry west)
	return maxf(maxf(ground.g, maxf(ground.b, ground.a)), maxf(maxf(cover.r, cover.b), cover.a))


## Light and air follow the region: warm sandy haze in the desert, clear sea light on the
## rock coast. Changes slowly, so it is never noticed as a switch.
func _update_mood(at: Vector3) -> void:
	var target := rock_coast_at(at.x, at.z)
	if target < 0.0:
		return
	if _mood < 0.0:
		_mood = target
	elif is_equal_approx(_mood, target):
		return
	else:
		_mood = move_toward(_mood, target, 0.15 / Engine.physics_ticks_per_second)
	var env: Environment = ($Environment as WorldEnvironment).environment
	env.fog_light_color = Color(0.93, 0.82, 0.62).lerp(Color(0.72, 0.82, 0.90), _mood)
	env.fog_density = lerpf(0.0012, 0.0006, _mood)
	env.background_color = Color(0.80, 0.72, 0.58).lerp(Color(0.60, 0.72, 0.82), _mood)
	env.ambient_light_color = Color(0.74, 0.70, 0.78).lerp(Color(0.70, 0.77, 0.88), _mood)
	env.adjustment_saturation = lerpf(1.0, 1.10, _mood)
	($Sun as DirectionalLight3D).light_color = Color(1.0, 0.93, 0.80).lerp(Color(1.0, 0.97, 0.91), _mood)


func _tile_of(x: float, z: float) -> Vector2i:
	return Vector2i(clampi(floori((x - min_x) / tile_size), 0, tiles_x - 1),
			clampi(floori((z - min_z) / tile_size), 0, tiles_z - 1))


func _tile_origin(key: Vector2i) -> Vector2:
	return Vector2(min_x + key.x * tile_size, min_z + key.y * tile_size)


func _tile_distance(key: Vector2i, p: Vector3) -> float:
	var o := _tile_origin(key)
	var dx := maxf(maxf(o.x - p.x, p.x - o.x - tile_size), 0.0)
	var dz := maxf(maxf(o.y - p.z, p.z - o.y - tile_size), 0.0)
	return sqrt(dx * dx + dz * dz)


func _job(key: Vector2i) -> void:
	var d := _decode_tile(key, true)
	_mutex.lock()
	_done.append(d)
	_mutex.unlock()


## Reads one tile from the pack. Runs on worker threads: touches no nodes.
func _decode_tile(key: Vector2i, full: bool) -> Dictionary:
	var index := key.y * tiles_x + key.x
	# the top bits of an offset name the part file that holds the tile
	var f := FileAccess.open(TILE_PATH.replace(".bin", "_%02d.bin" % (_offsets[index] >> 40)), FileAccess.READ)
	f.seek(_offsets[index] & 0xFFFFFFFFFF)
	var raw := f.get_buffer(_sizes[index]).decompress(_raws[index], FileAccess.COMPRESSION_DEFLATE)
	var count := _n * _n
	var h := PackedFloat32Array()
	h.resize(count)
	# heights: a base value, then what a plane through the left, upper and upper-left
	# neighbour failed to predict
	var q := PackedInt32Array()
	q.resize(count)
	var base := raw.decode_s32(0)
	var lo := INF
	var hi := -INF
	var i := 0
	for row in _n:
		for col in _n:
			var v := raw.decode_s16(4 + i * 2)
			if col > 0:
				v += q[i - 1]
			if row > 0:
				v += q[i - _n]
				if col > 0:
					v -= q[i - _n - 1]
			q[i] = v
			var y := (base + v) * _h_unit
			h[i] = y
			lo = minf(lo, y)
			hi = maxf(hi, y)
			i += 1
	var d := {"key": key, "h": h}
	if not full:
		return d
	d["lo"] = lo
	d["hi"] = hi
	d["height_img"] = Image.create_from_data(_n, _n, false, Image.FORMAT_RF, h.to_byte_array())
	var o := 4 + count * 2
	# ground mask: R = road, G = rock coast weight, B = bare rock, A = built-up land
	d["mask_img"] = Image.create_from_data(_n, _n, false, Image.FORMAT_RGBA8, raw.slice(o, o + count * 4))
	# ground cover: R = grass, G = forest, B = snow, A = volcanic ash
	d["biome_img"] = Image.create_from_data(_n, _n, false, Image.FORMAT_RGBA8, raw.slice(o + count * 4, o + count * 8))
	# collider: the tile without its margin
	var inner := PackedFloat32Array()
	var side := tile_cells + 1
	for row in side:
		inner.append_array(h.slice((row + 1) * _n + 1, (row + 1) * _n + 1 + side))
	d["collider"] = inner
	o += count * 8
	d["water"] = (raw[o] & 1) != 0
	d["cliffs"] = (raw[o] & 2) != 0
	d["rocky"] = (raw[o] & 4) != 0
	var counts := [raw.decode_u32(o + 1), raw.decode_u32(o + 5), raw.decode_u32(o + 9), raw.decode_u32(o + 13)]
	o += 17
	var lists: Array[PackedFloat32Array] = []
	for c in counts:
		lists.append(raw.slice(o, o + c * 24).to_float32_array())
		o += c * 24
	d["rocks"] = lists[0] + lists[3]   # everything that needs a collider
	d["boulder_buffers"] = _instance_buffers(lists[3], 4)
	d["rock_buffers"] = _instance_buffers(lists[0], 4)
	d["pebble_buffers"] = _instance_buffers(lists[1], 4)
	d["shrub_buffers"] = _instance_buffers(lists[2], 3)
	return d


## Props are rows of x, y, z, yaw, scale, variant -> one MultiMesh buffer per variant.
func _instance_buffers(rows: PackedFloat32Array, variants: int) -> Array[PackedFloat32Array]:
	var out: Array[PackedFloat32Array] = []
	for v in variants:
		out.append(PackedFloat32Array())
	for i in range(0, rows.size(), 6):
		var s := rows[i + 4]
		var c := cos(rows[i + 3]) * s
		var sn := sin(rows[i + 3]) * s
		out[int(rows[i + 5])].append_array(PackedFloat32Array([
				c, 0.0, sn, rows[i], 0.0, s, 0.0, rows[i + 1], -sn, 0.0, c, rows[i + 2]]))
	return out


func _spawn_tile(key: Vector2i, d: Dictionary) -> void:
	var origin := _tile_origin(key)
	var centre := Vector3(origin.x + tile_size * 0.5, 0.0, origin.y + tile_size * 0.5)
	var root := Node3D.new()
	root.name = "Tile_%d_%d" % [key.x, key.y]
	add_child(root)
	_tiles[key] = {"root": root, "h": d["h"], "mask": d["mask_img"], "biome": d["biome_img"]}
	_hcache.erase(key)

	var height_tex := ImageTexture.create_from_image(d["height_img"])
	var mat: ShaderMaterial = _sand_mat.duplicate()
	mat.set_shader_parameter("height_tex", height_tex)
	var mask_tex := ImageTexture.create_from_image(d["mask_img"])
	mat.set_shader_parameter("mask_tex", mask_tex)
	mat.set_shader_parameter("biome_tex", ImageTexture.create_from_image(d["biome_img"]))
	mat.set_shader_parameter("tile_origin", origin)
	var lo: float = d["lo"]
	var hi: float = d["hi"]
	var mi := MeshInstance3D.new()
	mi.mesh = _cliff_mesh if d["cliffs"] else _tile_mesh
	mi.material_override = mat
	mi.position = centre
	mi.custom_aabb = AABB(Vector3(-tile_size * 0.5 - 3.0, lo - 3.0, -tile_size * 0.5 - 3.0),
			Vector3(tile_size + 6.0, hi - lo + 6.0, tile_size + 6.0))
	root.add_child(mi)

	var shape := HeightMapShape3D.new()
	shape.map_width = tile_cells + 1
	shape.map_depth = tile_cells + 1
	shape.map_data = d["collider"]
	var cs := CollisionShape3D.new()
	cs.shape = shape
	cs.scale = Vector3(cell, 1.0, cell)
	var body := StaticBody3D.new()
	body.physics_material_override = _terrain_physics
	body.position = centre
	body.add_child(cs)
	root.add_child(body)

	if d["water"]:
		var wm: ShaderMaterial = _water_mat.duplicate()
		wm.set_shader_parameter("height_tex", height_tex)
		wm.set_shader_parameter("mask_tex", mask_tex)
		wm.set_shader_parameter("tile_origin", origin)
		var sea := MeshInstance3D.new()
		sea.mesh = _water_mesh
		sea.material_override = wm
		sea.position = centre
		sea.custom_aabb = AABB(Vector3(-tile_size * 0.5, -3.0, -tile_size * 0.5), Vector3(tile_size, 6.0, tile_size))
		sea.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		root.add_child(sea)

	# On the rock coast every stone - formation, boulder or pebble - is drawn with the same
	# rock shader as the cliffs and reads the ground it lies on.
	var rock_mat: ShaderMaterial = null
	var stone_mat: ShaderMaterial = null
	if d["rocky"] or d["cliffs"] or _features.get(key, {}).has("cliffs"):
		rock_mat = _cliff_mat.duplicate()
		rock_mat.set_shader_parameter("height_tex", height_tex)
		rock_mat.set_shader_parameter("mask_tex", mask_tex)
		rock_mat.set_shader_parameter("tile_origin", origin)
		stone_mat = rock_mat.duplicate()
		stone_mat.set_shader_parameter("relief_strength", 0.0)
		stone_mat.set_shader_parameter("turf_cap", 0.0)
	for v in 4:
		_add_multimesh(root, _rock_meshes[v], d["rock_buffers"][v], stone_mat if d["rocky"] else null)
		_add_multimesh(root, _rock_meshes[v], d["pebble_buffers"][v], stone_mat if d["rocky"] else null)
		_add_multimesh(root, _rock_meshes[v], d["boulder_buffers"][v], stone_mat)
	for v in 3:
		_add_multimesh(root, _shrub_meshes[v], d["shrub_buffers"][v])
	var rows: PackedFloat32Array = d["rocks"]
	if rows.size() > 0:
		var rocks := StaticBody3D.new()
		for i in range(0, rows.size(), 6):
			var rc := CollisionShape3D.new()
			rc.shape = _rock_shapes[int(rows[i + 5])]
			rc.transform = Transform3D(Basis(Vector3.UP, rows[i + 3]).scaled(Vector3.ONE * rows[i + 4]),
					Vector3(rows[i], rows[i + 1], rows[i + 2]))
			rocks.add_child(rc)
		root.add_child(rocks)

	var feats: Dictionary = _features.get(key, {})
	if feats.has("poles"):
		_spawn_poles(root, feats["poles"])
	for index in feats.get("places", []):
		_spawn_place(root, index)
	for index in feats.get("cliffs", []):
		_spawn_cliff(root, index, rock_mat)
	_spawn_buildings(root, feats.get("buildings", []))


func _add_multimesh(parent: Node, mesh: Mesh, buffer: PackedFloat32Array, material: Material = null) -> void:
	if buffer.is_empty():
		return
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	mm.mesh = mesh
	mm.instance_count = buffer.size() / 12
	mm.buffer = buffer
	var mmi := MultiMeshInstance3D.new()
	mmi.multimesh = mm
	mmi.material_override = material
	parent.add_child(mmi)


func _feature(pos: Vector3, kind: String, index: int) -> void:
	var key := _tile_of(pos.x, pos.z)
	if not _features.has(key):
		_features[key] = {}
	if not _features[key].has(kind):
		_features[key][kind] = []
	_features[key][kind].append(index)


# ------------------------------------------------------------------ setup ---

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


func _setup_terrain() -> void:
	_tile_mesh = PlaneMesh.new()
	_tile_mesh.size = Vector2(tile_size, tile_size)
	_tile_mesh.subdivide_width = tile_cells - 1
	_tile_mesh.subdivide_depth = tile_cells - 1
	_cliff_mesh = PlaneMesh.new()
	_cliff_mesh.size = Vector2(tile_size, tile_size)
	_cliff_mesh.subdivide_width = tile_cells * 2 - 1
	_cliff_mesh.subdivide_depth = tile_cells * 2 - 1
	_sand_mat = ShaderMaterial.new()
	_sand_mat.shader = load("res://shaders/sand.gdshader")
	_sand_mat.set_shader_parameter("noise_tex", _noise_tex)
	_sand_mat.set_shader_parameter("ripple_normal", _make_noise(FastNoiseLite.TYPE_SIMPLEX_SMOOTH, 0.03, true))
	var cracks := _make_noise(FastNoiseLite.TYPE_CELLULAR, 0.045, false)
	(cracks.noise as FastNoiseLite).cellular_return_type = FastNoiseLite.RETURN_DISTANCE2_SUB
	(cracks.noise as FastNoiseLite).fractal_octaves = 1
	_sand_mat.set_shader_parameter("crack_tex", cracks)
	_cliff_mat = ShaderMaterial.new()
	_cliff_mat.shader = load("res://shaders/rock.gdshader")
	_cliff_mat.set_shader_parameter("noise_tex", _noise_tex)
	_cliff_mat.set_shader_parameter("crack_tex", cracks)
	_cliff_mat.set_shader_parameter("tile_cell", cell)
	_cliff_mat.set_shader_parameter("tile_samples", float(_n))
	_cliff_meshes = _meshes_from("res://assets/models/cliffs.glb")
	_cliffs = _data.get("cliffs", [])
	for i in _cliffs.size():
		_feature(Vector3(_cliffs[i][1], 0.0, _cliffs[i][3]), "cliffs", i)
	_sand_mat.set_shader_parameter("tile_cell", cell)
	_sand_mat.set_shader_parameter("tile_samples", float(_n))
	_terrain_physics = PhysicsMaterial.new()
	_terrain_physics.friction = 0.9


func _setup_water() -> void:
	_water_mesh = PlaneMesh.new()
	_water_mesh.size = Vector2(tile_size, tile_size)
	_water_mesh.subdivide_width = int(tile_size / WATER_CELL) - 1
	_water_mesh.subdivide_depth = int(tile_size / WATER_CELL) - 1
	_water_mat = ShaderMaterial.new()
	_water_mat.shader = load("res://shaders/water.gdshader")
	_water_mat.set_shader_parameter("noise_tex", _noise_tex)
	_water_mat.set_shader_parameter("normal_a", _make_noise(FastNoiseLite.TYPE_SIMPLEX_SMOOTH, 0.02, true))
	_water_mat.set_shader_parameter("normal_b", _make_noise(FastNoiseLite.TYPE_PERLIN, 0.035, true))
	var foam := _make_noise(FastNoiseLite.TYPE_CELLULAR, 0.035, false)
	(foam.noise as FastNoiseLite).cellular_return_type = FastNoiseLite.RETURN_DISTANCE2_SUB
	(foam.noise as FastNoiseLite).fractal_octaves = 2
	_water_mat.set_shader_parameter("foam_tex", foam)
	_water_mat.set_shader_parameter("tile_cell", cell)
	_water_mat.set_shader_parameter("tile_samples", float(_n))

	# flat open sea beyond every edge of the world, with an opaque floor below it so the
	# horizon never shows the void
	var deep := Image.create(1, 1, false, Image.FORMAT_RF)
	deep.set_pixel(0, 0, Color(-16.0, 0.0, 0.0))
	var far_mat: ShaderMaterial = _water_mat.duplicate()
	far_mat.set_shader_parameter("wave_scale", 0.0)
	far_mat.set_shader_parameter("height_tex", ImageTexture.create_from_image(deep))
	far_mat.set_shader_parameter("mask_tex", ImageTexture.create_from_image(Image.create(1, 1, false, Image.FORMAT_RGBA8)))
	var floor_mat := StandardMaterial3D.new()
	floor_mat.albedo_color = Color(0.45, 0.40, 0.30)
	var w := tiles_x * tile_size
	var d := tiles_z * tile_size
	var mid := Vector2((min_x + max_x) * 0.5, (min_z + max_z) * 0.5)
	const FAR := 3000.0
	for side in [[Vector2(0.0, -(d + FAR) * 0.5), Vector2(w + 2.0 * FAR, FAR)],
			[Vector2(0.0, (d + FAR) * 0.5), Vector2(w + 2.0 * FAR, FAR)],
			[Vector2(-(w + FAR) * 0.5, 0.0), Vector2(FAR, d)],
			[Vector2((w + FAR) * 0.5, 0.0), Vector2(FAR, d)]]:
		var plane := PlaneMesh.new()
		plane.size = side[1]
		for layer in 2:
			var mi := MeshInstance3D.new()
			mi.mesh = plane
			mi.material_override = far_mat if layer == 0 else floor_mat
			mi.position = Vector3(mid.x + side[0].x, 0.0 if layer == 0 else -16.0, mid.y + side[0].y)
			mi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
			add_child(mi)


func _meshes_from(path: String) -> Dictionary:
	var out := {}
	var scene: Node = (load(path) as PackedScene).instantiate()
	for node in scene.find_children("*", "MeshInstance3D", true, false):
		out[String(node.name)] = (node as MeshInstance3D).mesh
	scene.free()
	return out


func _setup_props() -> void:
	var rocks := _meshes_from("res://assets/models/rocks.glb")
	for v in 4:
		var mesh: Mesh = rocks["rock_%d" % v]
		_rock_meshes.append(mesh)
		_rock_shapes.append(mesh.create_convex_shape(true, true))
	var shrubs := _meshes_from("res://assets/models/shrubs.glb")
	for v in 3:
		_shrub_meshes.append(shrubs["shrub_%d" % v])

	_pole_mesh = _meshes_from("res://assets/models/power_pole.glb")["power_pole"]
	_pole_shape = CylinderShape3D.new()
	_pole_shape.radius = 0.22
	_pole_shape.height = 9.0
	_wire_mat = StandardMaterial3D.new()
	_wire_mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	_wire_mat.albedo_color = Color(0.12, 0.10, 0.09)
	var rng := RandomNumberGenerator.new()
	rng.seed = 5
	for p in _data["poles"]:
		var basis := Basis(Vector3.UP, p[3])
		basis = basis * Basis(Vector3.RIGHT, rng.randf_range(-0.05, 0.05)) * Basis(Vector3.BACK, rng.randf_range(-0.05, 0.05))
		_pole_xf.append(Transform3D(basis, Vector3(p[0], p[1], p[2])))
		_feature(_pole_xf[-1].origin, "poles", _pole_xf.size() - 1)


## Poles standing in one tile, each with the sagging wires to the next pole of the line.
func _spawn_poles(root: Node3D, indices: Array) -> void:
	var body := StaticBody3D.new()
	root.add_child(body)
	var verts := PackedVector3Array()
	var attach: Array[Vector3] = [Vector3(-1.1, 8.25, -0.08), Vector3(1.1, 8.25, -0.08),
			Vector3(-0.65, 7.45, -0.08), Vector3(0.65, 7.45, -0.08)]
	for i: int in indices:
		var t := _pole_xf[i]
		var mi := MeshInstance3D.new()
		mi.mesh = _pole_mesh
		mi.transform = t
		root.add_child(mi)
		var cs := CollisionShape3D.new()
		cs.shape = _pole_shape
		cs.transform = t * Transform3D(Basis(), Vector3(0, 4.3, 0))
		body.add_child(cs)
		if i + 1 >= _pole_xf.size() or t.origin.distance_to(_pole_xf[i + 1].origin) > 60.0:
			continue
		for a in attach:
			var p0 := t * a
			var p1 := _pole_xf[i + 1] * a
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
		am.surface_set_material(0, _wire_mat)
		var wires := MeshInstance3D.new()
		wires.mesh = am
		root.add_child(wires)


func _setup_places() -> void:
	_place_meshes = _meshes_from("res://assets/models/places.glb")
	for p in _data["places"]:
		var pos := Vector3(p["x"], p["y"], p["z"])
		places.append({"id": p["id"], "model": "place_" + String(p["model"]), "name": p["name"],
				"pos": pos, "yaw": float(p["yaw"])})
		_feature(pos, "places", places.size() - 1)


## Towns: buildings and trees stream in with their tile, lane markings are always there.
func _setup_towns() -> void:
	start_place = int(_data.get("start_place", 0))
	_town_meshes = _meshes_from("res://assets/models/town.glb")
	_buildings = _data.get("buildings", [])
	for i in _buildings.size():
		_feature(Vector3(_buildings[i][1], 0.0, _buildings[i][3]), "buildings", i)

	# centre lines: a double yellow line on wide streets, a broken one on the others
	var paint := StandardMaterial3D.new()
	paint.albedo_color = Color(0.86, 0.68, 0.16)
	paint.roughness = 0.8
	var st := SurfaceTool.new()
	st.begin(Mesh.PRIMITIVE_TRIANGLES)
	st.set_normal(Vector3.UP)
	var any := false
	for street in _data.get("streets", []):
		var wide: bool = float(street["half"]) >= 4.5
		for run in street["runs"]:
			for i in range(run.size() - 1):
				if not wide and i % 5 > 1:      # 4 m of paint, 6 m gap
					continue
				var a := Vector3(run[i][0], run[i][1] + 0.05, run[i][2])
				var b := Vector3(run[i + 1][0], run[i + 1][1] + 0.05, run[i + 1][2])
				var side := (b - a).cross(Vector3.UP).normalized()
				for off in ([-0.16, 0.16] if wide else [0.0]):
					var o: Vector3 = side * float(off)
					var w := side * 0.06
					for v in [a + o - w, b + o - w, b + o + w, a + o - w, b + o + w, a + o + w]:
						st.add_vertex(v)
					any = true
	if any:
		var lines := MeshInstance3D.new()
		lines.name = "StreetMarkings"
		lines.mesh = st.commit()
		lines.material_override = paint
		lines.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
		add_child(lines)


## Everything a town puts into one tile. Each model is drawn as one MultiMesh; colliders
## share one body. Small clutter (town_p_*) has none, trees stop a car only with the trunk,
## fences are plain boxes, everything else collides with its own mesh.
func _spawn_buildings(root: Node3D, indices: Array) -> void:
	if indices.is_empty():
		return
	var groups := {}
	var body := StaticBody3D.new()
	root.add_child(body)
	for index: int in indices:
		var b: Array = _buildings[index]
		var model: String = "town_" + String(b[0])
		if not _town_meshes.has(model):
			continue
		var s := float(b[5])
		var sx := float(b[6]) if b.size() > 6 else 1.0
		var turn := Basis(Vector3.UP, b[4])
		var origin := Vector3(b[1], b[2], b[3])
		var xf := Transform3D(turn * Basis.from_scale(Vector3(s * sx, s, s)), origin)
		if not groups.has(model):
			groups[model] = []
		groups[model].append(xf)
		if model.begins_with("town_p_"):
			continue
		var cs := CollisionShape3D.new()
		if model.begins_with("town_tree"):
			if not _town_shapes.has("trunk"):
				var trunk := CylinderShape3D.new()
				trunk.radius = 0.35
				trunk.height = 4.0
				_town_shapes["trunk"] = trunk
			cs.shape = _town_shapes["trunk"]
			cs.transform = Transform3D(Basis.IDENTITY, origin + Vector3(0.0, 2.0, 0.0))
		elif model.begins_with("town_fence"):
			var box := BoxShape3D.new()
			box.size = Vector3((12.0 if model == "town_fence" else 6.0) * s * sx, 1.5, 0.14)
			cs.shape = box
			cs.transform = Transform3D(turn, origin + Vector3(0.0, 0.75, 0.0))
		else:
			if not _town_shapes.has(model):
				_town_shapes[model] = (_town_meshes[model] as Mesh).create_trimesh_shape()
			cs.shape = _town_shapes[model]
			cs.transform = Transform3D(turn.scaled_local(Vector3.ONE * s), origin)
		body.add_child(cs)
	for model: String in groups:
		var list: Array = groups[model]
		var mm := MultiMesh.new()
		mm.transform_format = MultiMesh.TRANSFORM_3D
		mm.mesh = _town_meshes[model]
		mm.instance_count = list.size()
		for i in list.size():
			mm.set_instance_transform(i, list[i])
		var mmi := MultiMeshInstance3D.new()
		mmi.multimesh = mm
		if model.begins_with("town_p_") and not model.contains("cow") and not model.contains("horse"):
			mmi.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF if model in ["town_p_field_lines", "town_p_parking", "town_p_crosswalk"] else GeometryInstance3D.SHADOW_CASTING_SETTING_ON
		root.add_child(mmi)


## Arches, sea caves, overhangs and needles sculpted in Blender (tools/build_assets.py).
func _spawn_cliff(root: Node3D, index: int, material: ShaderMaterial) -> void:
	var c: Array = _cliffs[index]
	var model: String = c[0]
	var mesh: Mesh = _cliff_meshes[model]
	if not _cliff_shapes.has(model):
		_cliff_shapes[model] = mesh.create_trimesh_shape()
	var body := StaticBody3D.new()
	body.transform = Transform3D(Basis(Vector3.UP, c[4]).scaled(Vector3.ONE * float(c[5])), Vector3(c[1], c[2], c[3]))
	var mi := MeshInstance3D.new()
	mi.mesh = mesh
	mi.material_override = material
	body.add_child(mi)
	var cs := CollisionShape3D.new()
	cs.shape = _cliff_shapes[model]
	body.add_child(cs)
	root.add_child(body)


func _spawn_place(root: Node3D, index: int) -> void:
	var p: Dictionary = places[index]
	var model: String = p["model"]
	var mesh: Mesh = _place_meshes[model]
	if not _place_shapes.has(model):
		_place_shapes[model] = mesh.create_trimesh_shape()
	var xf := Transform3D(Basis(Vector3.UP, p["yaw"]), p["pos"])
	var mi := MeshInstance3D.new()
	mi.mesh = mesh
	mi.transform = xf
	root.add_child(mi)
	var body := StaticBody3D.new()
	var cs := CollisionShape3D.new()
	cs.shape = _place_shapes[model]
	body.add_child(cs)
	body.transform = xf
	root.add_child(body)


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
	_add_markers(meshes["route_post"], posts)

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
	_add_markers(meshes["gate_flag"], flags)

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


func _add_markers(mesh: Mesh, transforms: Array[Transform3D]) -> void:
	var mm := MultiMesh.new()
	mm.transform_format = MultiMesh.TRANSFORM_3D
	mm.mesh = mesh
	mm.instance_count = transforms.size()
	for i in transforms.size():
		mm.set_instance_transform(i, transforms[i])
	var mmi := MultiMeshInstance3D.new()
	mmi.multimesh = mm
	add_child(mmi)
