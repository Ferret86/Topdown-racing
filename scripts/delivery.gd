extends Node
## Delivery mode: take a contract, haul loose crates across the map, get paid for
## speed and for every crate that is still on the truck.

signal announced(title: String, sub: String, color: Color)
signal crate_lost(remaining: int, total: int)
signal career_changed

const UI := preload("res://scripts/ui/ui_style.gd")
const ZONE_RADIUS := 7.5
const STOP_SPEED := 1.6          # m/s: slower than this inside a zone counts as parked
const DWELL := 0.5               # seconds parked before loading / unloading
const CRATE_SIZE := Vector3(0.52, 0.48, 0.52)
const MAX_DEBRIS := 24

# Loads of five or six crates are stacked: the top crates sit above the bed walls
# and slide off in hard cornering, so they pay better.
const CARGO := [
	{"name": "MACHINE PARTS", "crates": 4, "pay": 1.0},
	{"name": "WATER CANISTERS", "crates": 4, "pay": 0.9},
	{"name": "FRESH FISH", "crates": 3, "pay": 1.0},
	{"name": "RADIO EQUIPMENT", "crates": 5, "pay": 1.45},
	{"name": "SPARE TYRES", "crates": 6, "pay": 1.6},
	{"name": "MEDICAL SUPPLIES", "crates": 5, "pay": 1.5},
]
# bed slots in car space (x, layer, z): filled in this order
const SLOTS := [Vector3(-0.30, 0, 1.02), Vector3(0.30, 0, 1.02), Vector3(-0.30, 0, 1.60), Vector3(0.30, 0, 1.60),
		Vector3(-0.28, 1, 1.30), Vector3(0.28, 1, 1.30)]

var world: Node3D
var car: RigidBody3D
var active := false
var autopilot := false

const JOB_RANGE := 7000.0        ## metres, straight line
var state := "pickup"            ## pickup | haul | wait
var from_index := 0
var to_index := 1
var cargo: Dictionary = CARGO[0]
var timer := 0.0
var par := 60.0
var base_pay := 0
var crates_total := 0
var crates_intact := 0
var money := 0
var deliveries := 0
var last_place := 0

var _crates: Array[RigidBody3D] = []
var _off_time: Array[float] = []
var _debris: Array[RigidBody3D] = []
var _dwell := 0.0
var _wait := 0.0
var _rng := RandomNumberGenerator.new()
var _crate_mesh: Mesh
var _crate_shape: BoxShape3D
var _marker: Node3D
var _ring_mat: StandardMaterial3D


func _ready() -> void:
	_rng.randomize()
	var scene: Node = (load("res://assets/models/cargo.glb") as PackedScene).instantiate()
	_crate_mesh = (scene.find_child("crate", true, false) as MeshInstance3D).mesh
	scene.free()
	_crate_shape = BoxShape3D.new()
	_crate_shape.size = CRATE_SIZE
	_build_marker()


# ------------------------------------------------------------------ flow ---

func begin(start_place := 0) -> void:
	active = true
	last_place = start_place
	car.teleport(world.place_transform(start_place))
	_new_job(start_place)


func end() -> void:
	active = false
	_marker.visible = false
	for c in _crates + _debris:
		c.queue_free()
	_crates.clear()
	_off_time.clear()
	_debris.clear()


func target_index() -> int:
	return from_index if state == "pickup" else to_index


func target_pos() -> Vector3:
	return world.places[target_index()]["pos"]


func in_zone() -> bool:
	var d: Vector3 = car.global_position - target_pos()
	return Vector2(d.x, d.z).length() < ZONE_RADIUS


func _new_job(from: int) -> void:
	from_index = from
	to_index = from
	# jobs stay in the neighbourhood: any other place within JOB_RANGE of the pickup
	var here: Vector3 = world.places[from]["pos"]
	var near: Array[int] = []
	for i in world.places.size():
		if i != from and (world.places[i]["pos"] as Vector3).distance_to(here) < JOB_RANGE:
			near.append(i)
	if near.is_empty():
		while to_index == from:
			to_index = _rng.randi_range(0, world.places.size() - 1)
	else:
		to_index = near[_rng.randi_range(0, near.size() - 1)]
	cargo = CARGO[_rng.randi_range(0, CARGO.size() - 1)]
	var a: Vector3 = world.places[from_index]["pos"]
	var b: Vector3 = world.places[to_index]["pos"]
	var dist := a.distance_to(b)
	par = dist / 12.5 + 14.0
	base_pay = int(round((90.0 + dist * 0.55) * float(cargo["pay"]) / 5.0)) * 5
	crates_total = int(cargo["crates"])
	crates_intact = crates_total
	timer = 0.0
	state = "pickup"
	_dwell = 0.0
	_place_marker()


func _load() -> void:
	for i in crates_total:
		var slot: Vector3 = SLOTS[i]
		var local := Vector3(slot.x, 0.52 + CRATE_SIZE.y * 0.5 + slot.y * (CRATE_SIZE.y + 0.01), slot.z)
		var crate := RigidBody3D.new()
		crate.mass = 22.0
		crate.continuous_cd = true
		var pm := PhysicsMaterial.new()
		pm.friction = 0.6
		pm.bounce = 0.0
		crate.physics_material_override = pm
		var cs := CollisionShape3D.new()
		cs.shape = _crate_shape
		crate.add_child(cs)
		var mi := MeshInstance3D.new()
		mi.mesh = _crate_mesh
		crate.add_child(mi)
		add_child(crate)
		crate.global_transform = car.global_transform * Transform3D(Basis(), local)
		crate.linear_velocity = car.linear_velocity
		crate.reset_physics_interpolation()
		_crates.append(crate)
		_off_time.append(0.0)
	state = "haul"
	timer = 0.0
	_place_marker()
	if autopilot:
		print("LOAD %s x%d -> %s par=%.0f pay=%d" % [cargo["name"], crates_total, world.places[to_index]["name"], par, base_pay])
	announced.emit("CARGO LOADED", "%s  >  %s" % [cargo["name"], world.places[to_index]["name"]], UI.TEXT)


func _deliver() -> void:
	var time_factor := 1.0
	if timer <= par:
		time_factor = 1.0 + 0.5 * (par - timer) / par
	else:
		time_factor = maxf(0.5, 1.0 - (timer - par) / par)
	var payout := int(round(base_pay * time_factor * float(crates_intact) / crates_total / 5.0)) * 5
	money += payout
	if autopilot:
		print("DELIVERED t=%.1f par=%.1f intact=%d/%d payout=%d" % [timer, par, crates_intact, crates_total, payout])
	deliveries += 1
	last_place = to_index
	for i in _crates.size():
		if _off_time[i] >= 0.0:
			_crates[i].queue_free()   # unloaded
		else:
			_keep_as_debris(_crates[i])
	_crates.clear()
	_off_time.clear()
	career_changed.emit()
	var perfect := crates_intact == crates_total and timer <= par
	announced.emit("DELIVERED" if not perfect else "PERFECT DELIVERY",
			"+ $%d    %d/%d CRATES    %s" % [payout, crates_intact, crates_total, UI.format_time(timer)],
			UI.GOOD if perfect else UI.TEXT)
	_next_after_pause(to_index)


func _fail() -> void:
	for c in _crates:
		_keep_as_debris(c)
	_crates.clear()
	_off_time.clear()
	announced.emit("CARGO LOST", "CONTRACT FAILED", UI.BAD)
	# nearest place offers the next contract
	var best := 0
	var best_d := INF
	for i in world.places.size():
		var d: float = (world.places[i]["pos"] as Vector3).distance_to(car.global_position)
		if d < best_d:
			best_d = d
			best = i
	_next_after_pause(best)


func _next_after_pause(from: int) -> void:
	state = "wait"
	_wait = 2.8
	from_index = from
	_marker.visible = false


func _keep_as_debris(crate: RigidBody3D) -> void:
	_debris.append(crate)
	while _debris.size() > MAX_DEBRIS:
		_debris.pop_front().queue_free()


# ------------------------------------------------------------------ tick ---

func _physics_process(delta: float) -> void:
	if not active:
		return
	if state == "wait":
		_wait -= delta
		if _wait <= 0.0:
			_new_job(from_index)
		return
	if state == "haul":
		timer += delta
		_check_crates(delta)
		if state != "haul":
			return
	if in_zone() and car.linear_velocity.length() < STOP_SPEED:
		_dwell += delta
		if _dwell >= DWELL:
			_dwell = 0.0
			if state == "pickup":
				last_place = from_index
				_load()
			else:
				_deliver()
	else:
		_dwell = 0.0
	if autopilot:
		_drive()
	_ring_mat.albedo_color.a = 0.35 + 0.2 * sin(Time.get_ticks_msec() * 0.006)


func _check_crates(delta: float) -> void:
	for i in _crates.size():
		if _off_time[i] < 0.0:
			continue
		var local := car.to_local(_crates[i].global_position)
		var aboard := absf(local.x) < 0.85 and local.z > 0.55 and local.z < 2.15 and local.y > 0.35 and local.y < 1.9
		if aboard:
			_off_time[i] = 0.0
			continue
		_off_time[i] += delta
		if _off_time[i] > 0.6:
			_off_time[i] = -1.0   # lost for good
			crates_intact -= 1
			if autopilot:
				print("LOST crate at t=%.1f speed=%.0f local=%s" % [timer, car.speed_kmh(), local])
			crate_lost.emit(crates_intact, crates_total)
	if crates_intact <= 0:
		_fail()


## Flip the truck back onto its wheels where it stands (cargo is not rescued).
func recover() -> void:
	var f: Vector3 = -car.global_basis.z
	var yaw := atan2(-f.x, -f.z)
	var p: Vector3 = car.global_position
	p.y = world.height_at(p.x, p.z) + 1.0
	car.teleport(Transform3D(Basis(Vector3.UP, yaw), p))


func return_to_last_place() -> void:
	car.teleport(world.place_transform(last_place))


var autopilot_speed := 17.0
var _stuck := 0.0
var _backing := 0.0


## Test driver: heads straight for the target and backs out when it gets wedged.
func _drive() -> void:
	var dt := 1.0 / Engine.physics_ticks_per_second
	if Engine.get_physics_frames() % 1800 == 0:
		var cp := car.global_position
		print("AP tiles=%d pos=%s ground=%.1f speed=%.0f" % [world.loaded_tile_count(), cp, world.height_at(cp.x, cp.z), car.speed_kmh()])
	var local: Vector3 = car.to_local(target_pos())
	var dist := Vector2(local.x, local.z).length()
	var speed: float = car.linear_velocity.length()
	var want := clampf(dist * 0.45, 0.0, autopilot_speed)
	if dist < ZONE_RADIUS - 2.5:
		want = 0.0
	if _backing > 0.0:
		_backing -= dt
		car.in_steer = -0.8
		car.in_throttle = 0.0
		car.in_brake = 1.0
		car.in_handbrake = false
		return
	_stuck = _stuck + dt if (want > 1.0 and speed < 0.6) else 0.0
	if _stuck > 1.5:
		_stuck = 0.0
		_backing = 3.0
	car.in_steer = clampf(atan2(-local.x, -local.z) * 1.6, -1.0, 1.0)
	car.in_throttle = 0.8 if speed < want else 0.0
	car.in_brake = 1.0 if speed > want + 2.0 and speed > 0.4 else 0.0
	car.in_handbrake = want == 0.0 and speed < 0.5


# ---------------------------------------------------------------- marker ---

func _build_marker() -> void:
	_marker = Node3D.new()
	_marker.visible = false
	add_child(_marker)
	_ring_mat = StandardMaterial3D.new()
	_ring_mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	_ring_mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	_ring_mat.blend_mode = BaseMaterial3D.BLEND_MODE_ADD
	_ring_mat.cull_mode = BaseMaterial3D.CULL_DISABLED
	_ring_mat.albedo_color = Color(1.0, 0.55, 0.15, 0.45)
	var wall := CylinderMesh.new()
	wall.top_radius = ZONE_RADIUS
	wall.bottom_radius = ZONE_RADIUS
	wall.height = 1.1
	wall.radial_segments = 40
	wall.cap_top = false
	wall.cap_bottom = false
	var ring := MeshInstance3D.new()
	ring.mesh = wall
	ring.material_override = _ring_mat
	ring.position.y = 0.5
	ring.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	_marker.add_child(ring)
	var beam_mesh := CylinderMesh.new()
	beam_mesh.top_radius = 0.9
	beam_mesh.bottom_radius = 0.9
	beam_mesh.height = 60.0
	beam_mesh.radial_segments = 10
	beam_mesh.cap_top = false
	beam_mesh.cap_bottom = false
	var beam_mat: StandardMaterial3D = _ring_mat.duplicate()
	beam_mat.albedo_color = Color(1.0, 0.55, 0.15, 0.22)
	var beam := MeshInstance3D.new()
	beam.mesh = beam_mesh
	beam.material_override = beam_mat
	beam.position = Vector3(0, 30.0, -9.0)
	beam.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	_marker.add_child(beam)


func _place_marker() -> void:
	var p: Dictionary = world.places[target_index()]
	_marker.transform = Transform3D(Basis(Vector3.UP, p["yaw"]), p["pos"])
	_marker.visible = true
