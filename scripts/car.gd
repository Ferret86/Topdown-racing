extends RigidBody3D
## Arcade rally car: four suspension raycasts with a simple friction-circle tyre model.
## Forward is -Z. All tuning values are exported so they can be tweaked in the editor.

signal stuck  ## flipped over or otherwise unable to continue

@export_group("Suspension")
@export var wheel_radius := 0.37
@export var rest_length := 0.33
@export var spring := 30000.0
@export var damp_compress := 2600.0
@export var damp_rebound := 3400.0
@export_group("Engine")
@export var engine_force := 9800.0
@export var top_speed := 38.0  ## m/s
@export var reverse_speed := 11.0
@export var brake_force := 15000.0
@export var rear_drive_bias := 0.58
@export_group("Tyres")
@export var grip_front := 1.05
@export var grip_rear := 1.02
@export var lateral_rate := 15.0
@export var handbrake_grip := 0.42
@export var min_lateral_grip := 0.6  ## share of side grip kept under full throttle/brake
@export var yaw_stability := 0.9  ## damps spins; lower = looser, driftier car
@export_group("Steering")
@export var steer_max := 0.56
@export var steer_min := 0.15
@export var steer_speed := 2.6

const MODEL_DROP := 0.50   # model origin (ground level) below the body origin
const ANCHOR_Y := 0.10
const TYRE_FORCE_LIFT := 0.22  # raises tyre force application point; tames body roll

var player_controlled := true
var controls_locked := false
var in_throttle := 0.0
var in_brake := 0.0
var in_steer := 0.0
var in_handbrake := false

var wheels: Array[Dictionary] = []
var steer_angle := 0.0
var forward_speed := 0.0
var grounded_wheels := 0
var slide := 0.0      ## 0..1, how much the car is drifting
var in_water := false
var gear := "N"   ## display only: the drivetrain has no real gearbox
var rpm := 0.0      ## 0..1, display only

var _model: Node3D
var _dust: Array[GPUParticles3D] = []
var _splash: Array[GPUParticles3D] = []
var _flip_time := 0.0


func _ready() -> void:
	mass = 1150.0
	center_of_mass_mode = RigidBody3D.CENTER_OF_MASS_MODE_CUSTOM
	center_of_mass = Vector3(0.0, -0.28, 0.05)
	angular_damp = 0.9
	linear_damp = 0.02
	can_sleep = false
	continuous_cd = true
	var pm := PhysicsMaterial.new()
	pm.friction = 0.25
	pm.bounce = 0.05
	physics_material_override = pm

	var box := BoxShape3D.new()
	box.size = Vector3(1.72, 0.68, 4.1)
	var cs := CollisionShape3D.new()
	cs.shape = box
	cs.position = Vector3(0.0, 0.17, 0.0)  # top = load bed floor
	add_child(cs)
	var cabin := BoxShape3D.new()
	cabin.size = Vector3(1.5, 0.52, 1.45)
	var cs2 := CollisionShape3D.new()
	cs2.shape = cabin
	cs2.position = Vector3(0.0, 0.77, -0.10)
	add_child(cs2)
	# load bed walls: keep cargo aboard unless the driving gets rough
	for wall in [[Vector3(0.09, 0.25, 1.38), Vector3(-0.72, 0.635, 1.31)], [Vector3(0.09, 0.25, 1.38), Vector3(0.72, 0.635, 1.31)],
			[Vector3(1.52, 0.25, 0.08), Vector3(0.0, 0.635, 2.0)]]:
		var ws := BoxShape3D.new()
		ws.size = wall[0]
		var wc := CollisionShape3D.new()
		wc.shape = ws
		wc.position = wall[1]
		add_child(wc)

	_model = (load("res://assets/models/car.glb") as PackedScene).instantiate()
	_model.position = Vector3(0.0, -MODEL_DROP, 0.0)
	add_child(_model)
	for wname in ["wheel_fl", "wheel_fr", "wheel_rl", "wheel_rr"]:
		var node: Node3D = _model.find_child(wname, true, false)
		var w := {
			"node": node,
			"front": wname.begins_with("wheel_f"),
			"anchor": Vector3(node.position.x, ANCHOR_Y, node.position.z),
			"length": rest_length,
			"grounded": false,
			"contact": Vector3.ZERO,
			"normal": Vector3.UP,
			"spin": 0.0,
			"slip": 0.0,
			"heading": Vector3.FORWARD,
			"wet": false,
		}
		wheels.append(w)
		_dust.append(_make_particles(Color(0.93, 0.83, 0.64, 0.50), 2.0, 90))
		_splash.append(_make_particles(Color(0.95, 1.0, 1.0, 0.7), 0.7, 50))


## The rally kit (spare wheel, cans) rides in the bed; hide it to make room for cargo.
func set_bed_gear(shown: bool) -> void:
	var gear: Node3D = _model.find_child("car_bed_gear", true, false)
	if gear != null:
		gear.visible = shown


func teleport(t: Transform3D) -> void:
	global_transform = t
	linear_velocity = Vector3.ZERO
	angular_velocity = Vector3.ZERO
	PhysicsServer3D.body_set_state(get_rid(), PhysicsServer3D.BODY_STATE_TRANSFORM, t)
	PhysicsServer3D.body_set_state(get_rid(), PhysicsServer3D.BODY_STATE_LINEAR_VELOCITY, Vector3.ZERO)
	PhysicsServer3D.body_set_state(get_rid(), PhysicsServer3D.BODY_STATE_ANGULAR_VELOCITY, Vector3.ZERO)
	steer_angle = 0.0
	_flip_time = 0.0
	reset_physics_interpolation()


func speed_kmh() -> float:
	return linear_velocity.length() * 3.6


func _read_input() -> void:
	if controls_locked:
		in_throttle = 0.0
		in_brake = 0.0
		in_steer = 0.0
		in_handbrake = true
		return
	if not player_controlled:
		return
	in_throttle = Input.get_action_strength("accelerate")
	in_brake = Input.get_action_strength("brake")
	in_steer = Input.get_axis("steer_right", "steer_left")
	in_handbrake = Input.is_action_pressed("handbrake")


func _physics_process(delta: float) -> void:
	_read_input()
	var space := get_world_3d().direct_space_state
	var up := global_basis.y
	var fwd := -global_basis.z
	forward_speed = linear_velocity.dot(fwd)
	var speed_ratio := clampf(absf(forward_speed) / top_speed, 0.0, 1.0)

	var steer_target := in_steer * lerpf(steer_max, steer_min, pow(speed_ratio, 0.7))
	steer_angle = move_toward(steer_angle, steer_target, steer_speed * delta)

	# pedal logic: brake first, then reverse once nearly stopped
	var drive := 0.0
	var brake := 0.0
	if in_throttle > 0.0:
		drive = in_throttle * engine_force * clampf(1.0 - pow(maxf(forward_speed, 0.0) / top_speed, 2.0), 0.0, 1.0)
		if forward_speed < -1.0:
			brake = in_throttle
	if in_brake > 0.0:
		if forward_speed > 1.5:
			brake = maxf(brake, in_brake)
		else:
			drive -= in_brake * engine_force * 0.6 * clampf(1.0 + forward_speed / reverse_speed, 0.0, 1.0)

	grounded_wheels = 0
	var slide_sum := 0.0
	var wet_count := 0
	var quarter_mass := mass * 0.25
	for i in wheels.size():
		var w := wheels[i]
		var origin := to_global(w["anchor"])
		var query := PhysicsRayQueryParameters3D.create(origin, origin - up * (rest_length + wheel_radius))
		query.exclude = [get_rid()]
		var hit := space.intersect_ray(query)
		var front: bool = w["front"]
		if hit.is_empty():
			w["grounded"] = false
			w["slip"] = 0.0
			w["length"] = move_toward(w["length"], rest_length, delta * 3.0)
			w["spin"] += (forward_speed / wheel_radius) * delta
			continue

		grounded_wheels += 1
		var n: Vector3 = hit["normal"]
		var contact: Vector3 = hit["position"]
		var length := clampf(origin.distance_to(contact) - wheel_radius, 0.0, rest_length)
		var r := contact - global_position
		var v := linear_velocity + angular_velocity.cross(r)

		# --- suspension
		var compression := rest_length - length
		var vn := v.dot(n)
		var fn := spring * compression - (damp_compress if vn < 0.0 else damp_rebound) * vn
		if length < 0.03:
			fn += (0.03 - length) * spring * 8.0  # bump stop
		fn = clampf(fn, 0.0, mass * 60.0)
		apply_force(n * fn, r)

		# --- tyre
		var wheel_basis := global_basis
		if front:
			wheel_basis = wheel_basis * Basis(Vector3.UP, steer_angle)
		var f := -wheel_basis.z
		f = (f - n * f.dot(n)).normalized()
		var s := f.cross(n)
		var v_long := v.dot(f)
		var v_lat := v.dot(s)
		var grip := grip_front if front else grip_rear
		var max_f := grip * fn

		var share := (1.0 - rear_drive_bias) * 0.5 if front else rear_drive_bias * 0.5
		var f_long := drive * share
		f_long -= clampf(v_long * 3.0, -1.0, 1.0) * brake * brake_force * (0.3 if front else 0.2)
		f_long -= v_long * 14.0  # rolling resistance in sand
		if in_throttle == 0.0 and in_brake == 0.0:
			f_long -= clampf(v_long * 2.0, -1.0, 1.0) * 320.0  # engine braking
		var lat_grip := 1.0
		if in_handbrake and not front:
			f_long = -clampf(v_long * 3.0, -1.0, 1.0) * max_f * 0.9
			lat_grip = handbrake_grip
		f_long = clampf(f_long, -max_f, max_f)
		var lat_cap := sqrt(maxf(max_f * max_f - f_long * f_long, 0.0))
		lat_cap = maxf(lat_cap, max_f * min_lateral_grip) * lat_grip
		var f_lat := clampf(-v_lat * lateral_rate * quarter_mass, -lat_cap, lat_cap)
		apply_force(f * f_long + s * f_lat, r + up * TYRE_FORCE_LIFT)

		# --- water drag
		var wet := contact.y < -0.12
		if wet:
			wet_count += 1
			apply_force(-v * 260.0 * clampf(-contact.y, 0.0, 1.0), r)

		var slip := clampf((absf(v_lat) - 1.0) / 6.0, 0.0, 1.0)
		if absf(f_long) >= max_f * 0.98 and absf(v_long) > 2.0:
			slip = maxf(slip, 0.5)
		slide_sum += slip
		w["grounded"] = true
		w["contact"] = contact
		w["normal"] = n
		w["length"] = length
		w["slip"] = slip
		w["wet"] = wet
		w["heading"] = f
		w["spin"] += (v_long / wheel_radius) * delta

	slide = slide_sum / 4.0
	_update_dash(delta)
	in_water = wet_count >= 2

	# yaw damping keeps slides catchable; the handbrake switches it off
	if grounded_wheels >= 2 and not in_handbrake:
		apply_torque(-up * angular_velocity.dot(up) * mass * yaw_stability)

	# a little extra stability: resist roll/pitch spin in the air
	if grounded_wheels == 0:
		apply_torque(-angular_velocity * mass * 0.6)

	# flipped / wedged detection
	if up.y < 0.35 or (grounded_wheels == 0 and linear_velocity.length() < 0.5):
		_flip_time += delta
		if _flip_time > 2.0:
			_flip_time = 0.0
			stuck.emit()
	else:
		_flip_time = 0.0

	_update_visuals()


const GEAR_SPEEDS := [0.0, 8.0, 15.0, 22.0, 29.0, 36.0, 60.0]  # m/s where each gear starts


func _update_dash(delta: float) -> void:
	var target := 0.12
	if forward_speed < -0.6:
		gear = "R"
		target = 0.2 + 0.7 * clampf(-forward_speed / reverse_speed, 0.0, 1.0)
	elif forward_speed < 0.6 and in_throttle < 0.05:
		gear = "N"
		target = 0.12
	else:
		var g := 1
		while g < 6 and forward_speed >= GEAR_SPEEDS[g]:
			g += 1
		gear = str(g)
		var lo: float = GEAR_SPEEDS[g - 1]
		var hi: float = GEAR_SPEEDS[g]
		target = 0.32 + 0.62 * clampf((forward_speed - lo) / (hi - lo), 0.0, 1.0)
		if g == 1:
			target = maxf(target, in_throttle * 0.55)
		if grounded_wheels == 0:
			target = maxf(target, 0.5 + 0.5 * in_throttle)
	rpm = lerpf(rpm, target, 1.0 - exp(-9.0 * delta))


func _update_visuals() -> void:
	var speed := linear_velocity.length()
	for i in wheels.size():
		var w := wheels[i]
		var node: Node3D = w["node"]
		var anchor: Vector3 = w["anchor"]
		node.position = Vector3(anchor.x, anchor.y - float(w["length"]) + MODEL_DROP, anchor.z)
		var b := Basis(Vector3.RIGHT, -float(w["spin"]))
		if w["front"]:
			b = Basis(Vector3.UP, steer_angle) * b
		node.basis = b

		var grounded: bool = w["grounded"]
		var wet: bool = w["wet"]
		var dust := _dust[i]
		var splash := _splash[i]
		var contact: Vector3 = w["contact"]
		if grounded:
			dust.global_position = contact + Vector3(0, 0.15, 0)
			splash.global_position = contact + Vector3(0, 0.25, 0)
		var amount := clampf(speed / 26.0, 0.0, 1.0) * (0.55 if w["front"] else 1.0)
		amount = maxf(amount, float(w["slip"]))
		dust.emitting = grounded and not wet and speed > 2.5
		dust.amount_ratio = clampf(amount, 0.05, 1.0)
		splash.emitting = grounded and wet and speed > 2.0
		splash.amount_ratio = clampf(speed / 15.0, 0.1, 1.0)


func _make_particles(color: Color, lifetime: float, amount: int) -> GPUParticles3D:
	var p := GPUParticles3D.new()
	p.top_level = true
	p.amount = amount
	p.lifetime = lifetime
	p.local_coords = false
	p.emitting = false
	p.fixed_fps = 0
	p.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	p.visibility_aabb = AABB(Vector3(-40, -10, -40), Vector3(80, 30, 80))
	p.physics_interpolation_mode = Node.PHYSICS_INTERPOLATION_MODE_OFF

	var pm := ParticleProcessMaterial.new()
	pm.emission_shape = ParticleProcessMaterial.EMISSION_SHAPE_SPHERE
	pm.emission_sphere_radius = 0.25
	pm.direction = Vector3(0, 1, 0)
	pm.spread = 55.0
	pm.initial_velocity_min = 0.6
	pm.initial_velocity_max = 2.4 if lifetime > 1.0 else 5.0
	pm.gravity = Vector3(0.9, 0.35, 0.5) if lifetime > 1.0 else Vector3(0, -9.0, 0)
	pm.damping_min = 0.6
	pm.damping_max = 1.2
	pm.angle_min = 0.0
	pm.angle_max = 360.0
	pm.scale_min = 0.8
	pm.scale_max = 1.5
	var sc := Curve.new()
	sc.add_point(Vector2(0.0, 0.25))
	sc.add_point(Vector2(0.3, 0.7))
	sc.add_point(Vector2(1.0, 1.0))
	var sct := CurveTexture.new()
	sct.curve = sc
	pm.scale_curve = sct
	var grad := Gradient.new()
	grad.set_color(0, Color(color.r, color.g, color.b, 0.0))
	grad.add_point(0.12, color)
	grad.set_color(grad.get_point_count() - 1, Color(color.r, color.g, color.b, 0.0))
	var gt := GradientTexture1D.new()
	gt.gradient = grad
	pm.color_ramp = gt
	p.process_material = pm

	var blob := Gradient.new()
	blob.set_color(0, Color(1, 1, 1, 1))
	blob.add_point(0.55, Color(1, 1, 1, 0.55))
	blob.set_color(blob.get_point_count() - 1, Color(1, 1, 1, 0))
	var bt := GradientTexture2D.new()
	bt.gradient = blob
	bt.fill = GradientTexture2D.FILL_RADIAL
	bt.fill_from = Vector2(0.5, 0.5)
	bt.fill_to = Vector2(1.0, 0.5)
	bt.width = 64
	bt.height = 64
	var mat := StandardMaterial3D.new()
	mat.shading_mode = BaseMaterial3D.SHADING_MODE_UNSHADED
	mat.transparency = BaseMaterial3D.TRANSPARENCY_ALPHA
	mat.billboard_mode = BaseMaterial3D.BILLBOARD_PARTICLES
	mat.vertex_color_use_as_albedo = true
	mat.albedo_texture = bt
	mat.proximity_fade_enabled = true
	mat.proximity_fade_distance = 0.6
	var quad := QuadMesh.new()
	quad.size = Vector2(3.4, 3.4) if lifetime > 1.0 else Vector2(0.9, 0.9)
	quad.material = mat
	p.draw_pass_1 = quad
	add_child(p)
	return p
