extends Node3D
## Game flow: menu -> countdown -> time-trial race -> results.

enum State { MENU, COUNTDOWN, RACING, FINISHED, DELIVERY }

const LAPS := 3
const CHECKPOINT_RADIUS := 17.0
const RECORDS_PATH := "user://records.cfg"
const TRACK_ID := "desert_coast"
const TRACK_NAME := "DESERT COAST"

const WorldScript := preload("res://scripts/world.gd")
const CarScript := preload("res://scripts/car.gd")
const TracksScript := preload("res://scripts/tire_tracks.gd")
const CameraScript := preload("res://scripts/follow_camera.gd")
const HudScript := preload("res://scripts/hud.gd")
const DeliveryScript := preload("res://scripts/delivery.gd")
const UI := preload("res://scripts/ui/ui_style.gd")

var state := State.MENU
var world: Node3D
var car: RigidBody3D
var tracks: Node3D
var cam: Camera3D
var hud: CanvasLayer
var delivery: Node

var lap := 1
var next_checkpoint := 1
var last_checkpoint := 0
var passed_checkpoints := 0
var race_time := 0.0
var lap_start := 0.0
var last_lap := 0.0
var lap_times: Array[float] = []
var splits: Array[float] = []          # this lap: time at each checkpoint
var best_lap_session := 0.0
var best_lap_record := 0.0
var best_splits: Array = []            # checkpoint times of the record lap
var live_delta := INF
var countdown := 0.0

var _autopilot := false
var _route_hint := -1
var _shots: Array = []
var _shot_dir := ""
var _clock := 0.0
var _career_money := 0
var _career_deliveries := 0
var _start_place := -1  # --start-place=<index>: where deliveries begin (default: the world's start town)
var _preview := false  # --ui screen preview: never touches the saved records


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	_setup_input()
	_load_records()

	world = WorldScript.new()
	world.name = "World"
	world.process_mode = Node.PROCESS_MODE_ALWAYS  # keeps streaming tiles in menus
	add_child(world)

	car = CarScript.new()
	car.name = "Car"
	car.process_mode = Node.PROCESS_MODE_PAUSABLE
	add_child(car)
	car.stuck.connect(_respawn)
	world.focus_node = car

	tracks = TracksScript.new()
	tracks.name = "TireTracks"
	tracks.process_mode = Node.PROCESS_MODE_PAUSABLE
	tracks.car = car
	add_child(tracks)

	cam = CameraScript.new()
	cam.name = "Camera"
	cam.target = car
	add_child(cam)
	cam.make_current()

	hud = HudScript.new()
	hud.name = "HUD"
	add_child(hud)
	delivery = DeliveryScript.new()
	delivery.name = "Delivery"
	delivery.process_mode = Node.PROCESS_MODE_PAUSABLE
	delivery.world = world
	delivery.car = car
	add_child(delivery)
	delivery.money = _career_money
	delivery.deliveries = _career_deliveries
	delivery.announced.connect(func(title: String, sub: String, color: Color): hud.race.announce(title, sub, color, 2.6))
	delivery.crate_lost.connect(func(left: int, total: int): hud.race.show_notice("CRATE LOST   %d / %d LEFT" % [left, total], UI.BAD))
	delivery.career_changed.connect(_save_records)
	hud.delivery_requested.connect(_start_delivery)
	hud.start_requested.connect(_start_countdown)
	hud.restart_requested.connect(_start_countdown)
	hud.resume_requested.connect(_set_paused.bind(false))
	hud.menu_requested.connect(_enter_menu)
	hud.quit_requested.connect(get_tree().quit)
	var flat := PackedVector2Array()
	for i in range(0, world.route.size(), 3):
		flat.append(Vector2(world.route[i].x, world.route[i].z))
	var place_list := []
	for p in world.places:
		place_list.append({"pos": Vector2(p["pos"].x, p["pos"].z), "name": p["name"]})
	hud.race.set_route(flat, place_list)
	hud.race.map_tex = world.overview
	hud.race.world_min = Vector2(world.min_x, world.min_z)
	hud.race.world_size = Vector2(world.max_x - world.min_x, world.max_z - world.min_z)
	hud.race.laps = LAPS
	hud.race.checkpoint_count = world.checkpoints.size()

	_enter_menu()

	# developer options:  godot -- --autopilot | --shots=<dir> | --view=... | --ui=<screen>
	var ui_test := ""
	for arg in OS.get_cmdline_user_args():
		if arg == "--autopilot":
			_autopilot = true
		elif arg.begins_with("--shots="):
			_autopilot = true
			_shot_dir = arg.trim_prefix("--shots=")
			_shots = [1.0, 10.0, 20.0, 30.0, 40.0, 50.0, 58.0]
		elif arg.begins_with("--start-place="):
			_start_place = int(arg.trim_prefix("--start-place="))
		elif arg == "--no-ui":  # clean pictures of the world
			hud.visible = false
		elif arg.begins_with("--shot-times="):  # seconds at which --shots takes its pictures
			_shots = Array(arg.trim_prefix("--shot-times=").split_floats(","))
		elif arg.begins_with("--menu-shot="):
			_shot_dir = arg.trim_prefix("--menu-shot=")
			_shots = [1.5]
		elif arg.begins_with("--delivery-test"):  # autopilot hauls contracts; optional =<speed m/s>
			ui_test = "delivery"
			if "=" in arg:
				delivery.autopilot_speed = float(arg.get_slice("=", 1))
		elif arg.begins_with("--ui="):  # preview a screen: pause | finish | controls
			ui_test = arg.trim_prefix("--ui=")
		elif arg.begins_with("--view="):  # x,y,z,target_x,target_y,target_z : fixed camera
			var v := arg.trim_prefix("--view=").split_floats(",")
			var fixed := Camera3D.new()
			fixed.fov = 34.0
			fixed.far = 1500.0
			add_child(fixed)
			fixed.look_at_from_position(Vector3(v[0], v[1], v[2]), Vector3(v[3], v[4], v[5]), Vector3.UP)
			fixed.make_current()
			world.extra_focus.append(Vector3(v[3], v[4], v[5]))
	if _autopilot:
		car.player_controlled = false
		_start_countdown()
		countdown = 0.6
	match ui_test:
		"delivery":
			car.player_controlled = false
			delivery.autopilot = true
			_preview = true
			_start_delivery()
		"pause":
			_start_countdown()
			_set_paused(true)
		"controls":
			hud.menu.open("controls")
		"finish":
			_preview = true
			_start_countdown()
			lap_times = [84.512, 81.207, 82.933]
			best_lap_session = 81.207
			race_time = 248.652
			_finish()


func _setup_input() -> void:
	var keys := {
		"accelerate": [KEY_W, KEY_UP],
		"brake": [KEY_S, KEY_DOWN],
		"steer_left": [KEY_A, KEY_LEFT],
		"steer_right": [KEY_D, KEY_RIGHT],
		"handbrake": [KEY_SPACE],
		"reset_car": [KEY_R],
		"toggle_camera": [KEY_C],
		"pause": [KEY_ESCAPE],
	}
	var buttons := {
		"handbrake": JOY_BUTTON_A,
		"reset_car": JOY_BUTTON_Y,
		"toggle_camera": JOY_BUTTON_RIGHT_SHOULDER,
		"pause": JOY_BUTTON_START,
	}
	var axes := {
		"accelerate": [JOY_AXIS_TRIGGER_RIGHT, 1.0],
		"brake": [JOY_AXIS_TRIGGER_LEFT, 1.0],
		"steer_left": [JOY_AXIS_LEFT_X, -1.0],
		"steer_right": [JOY_AXIS_LEFT_X, 1.0],
	}
	for action in keys:
		if not InputMap.has_action(action):
			InputMap.add_action(action, 0.2)
		for key in keys[action]:
			var ev := InputEventKey.new()
			ev.physical_keycode = key
			InputMap.action_add_event(action, ev)
		if buttons.has(action):
			var jb := InputEventJoypadButton.new()
			jb.button_index = buttons[action]
			InputMap.action_add_event(action, jb)
		if axes.has(action):
			var jm := InputEventJoypadMotion.new()
			jm.axis = axes[action][0]
			jm.axis_value = axes[action][1]
			InputMap.action_add_event(action, jm)


func _load_records() -> void:
	var cfg := ConfigFile.new()
	if cfg.load(RECORDS_PATH) == OK:
		best_lap_record = cfg.get_value(TRACK_ID, "best_lap", 0.0)
		best_splits = cfg.get_value(TRACK_ID, "best_splits", [])
		_career_money = cfg.get_value("career", "money", 0)
		_career_deliveries = cfg.get_value("career", "deliveries", 0)


func _save_records() -> void:
	if _preview:
		return
	var cfg := ConfigFile.new()
	cfg.load(RECORDS_PATH)
	if delivery != null:
		cfg.set_value("career", "money", delivery.money)
		cfg.set_value("career", "deliveries", delivery.deliveries)
	cfg.set_value(TRACK_ID, "best_lap", best_lap_record)
	cfg.set_value(TRACK_ID, "best_splits", best_splits)
	cfg.save(RECORDS_PATH)


# ------------------------------------------------------------------ states ---

func _place_on_grid() -> void:
	car.teleport(world.route_transform(world.checkpoints[0], 14.0))
	cam.snap()


func _enter_menu() -> void:
	state = State.MENU
	get_tree().paused = false
	car.controls_locked = true
	delivery.end()
	car.set_bed_gear(true)
	hud.race.mode = "race"
	_place_on_grid()
	hud.show_main_menu({
		"title": "TOPDOWN", "title_accent": "RACING", "tagline": "DELIVERIES & RALLY RACING",
		"money": delivery.money, "deliveries": delivery.deliveries,
		"track": TRACK_NAME, "length_km": world.route.size() * 2.0 / 1000.0, "laps": LAPS,
		"best_lap": best_lap_record, "version": "PROTOTYPE BUILD 0.1",
	})


func _start_delivery() -> void:
	state = State.DELIVERY
	get_tree().paused = false
	tracks.clear()
	world.hide_checkpoint_beacons()
	car.set_bed_gear(false)
	car.controls_locked = false
	hud.race.mode = "delivery"
	hud.race.set_countdown(-1)
	hud.show_race()
	delivery.begin(_start_place if _start_place >= 0 else world.start_place)
	cam.snap()


func _start_countdown() -> void:
	state = State.COUNTDOWN
	delivery.end()
	car.set_bed_gear(true)
	hud.race.mode = "race"
	get_tree().paused = false
	tracks.clear()
	_place_on_grid()
	car.controls_locked = true
	lap = 1
	next_checkpoint = 1
	last_checkpoint = 0
	passed_checkpoints = 0
	race_time = 0.0
	lap_start = 0.0
	last_lap = 0.0
	lap_times.clear()
	splits.clear()
	best_lap_session = 0.0
	live_delta = INF
	countdown = 3.0
	world.set_active_checkpoint(next_checkpoint)
	hud.show_race()
	hud.race.set_countdown(3)


func _set_paused(paused: bool) -> void:
	get_tree().paused = paused
	hud.show_pause(paused, state == State.DELIVERY)


func _finish() -> void:
	state = State.FINISHED
	car.controls_locked = true
	var record := best_lap_record <= 0.0 or best_lap_session < best_lap_record
	if record:
		best_lap_record = best_lap_session
		if not _preview:
			_save_records()
	hud.show_finish({
		"track": TRACK_NAME, "total": race_time, "laps": lap_times.duplicate(),
		"best_index": lap_times.find(best_lap_session), "new_record": record, "record": best_lap_record,
	})


func _respawn() -> void:
	if state == State.DELIVERY:
		delivery.recover()
		cam.snap()
		return
	if state != State.RACING:
		return
	car.teleport(world.route_transform(world.checkpoints[last_checkpoint], 0.0))
	cam.snap()


# ------------------------------------------------------------------- input ---

func _unhandled_input(event: InputEvent) -> void:
	if event.is_action_pressed("pause") or event.is_action_pressed("ui_cancel"):
		if hud.handle_back():
			pass
		elif state in [State.RACING, State.COUNTDOWN, State.DELIVERY]:
			_set_paused(not get_tree().paused)
		get_viewport().set_input_as_handled()
	elif get_tree().paused:
		return
	elif event.is_action_pressed("reset_car"):
		_respawn()
	elif event.is_action_pressed("toggle_camera"):
		cam.toggle_mode()


# -------------------------------------------------------------------- loop ---

func _physics_process(delta: float) -> void:
	if get_tree().paused:
		return
	match state:
		State.COUNTDOWN:
			countdown -= delta
			if countdown <= 0.0:
				state = State.RACING
				car.controls_locked = false
				hud.race.set_countdown(0)
			else:
				hud.race.set_countdown(ceili(countdown))
		State.RACING:
			race_time += delta
			_check_progress()
			if world.is_out_of_bounds(car.global_position):
				_respawn()
			if _autopilot:
				_drive_autopilot()
		State.DELIVERY:
			if world.is_out_of_bounds(car.global_position):
				delivery.return_to_last_place()
				cam.snap()
	_update_hud()


func _update_hud() -> void:
	var r: Control = hud.race
	r.lap = lap
	r.lap_time = race_time - lap_start
	r.total_time = race_time
	r.last_lap = last_lap
	r.best_lap = best_lap_record if best_lap_session <= 0.0 else _best_shown()
	r.live_delta = live_delta
	r.speed_kmh = car.speed_kmh()
	r.gear = car.gear
	r.rpm = car.rpm
	r.slide = car.slide
	r.handbrake = car.in_handbrake and state == State.RACING
	r.checkpoint = passed_checkpoints
	r.car_pos = Vector2(car.global_position.x, car.global_position.z)
	var f: Vector3 = -car.global_basis.z
	r.car_heading = atan2(f.x, -f.z)
	var cp: Vector3 = world.route[world.checkpoints[next_checkpoint]]
	r.next_checkpoint_pos = Vector2(cp.x, cp.z)
	if state == State.DELIVERY:
		var target: Vector3 = delivery.target_pos()
		var to := target - car.global_position
		r.d_state = delivery.state
		r.d_cargo = delivery.cargo["name"]
		r.d_target = world.places[delivery.target_index()]["name"]
		r.d_time = delivery.timer
		r.d_par = delivery.par
		r.d_pay = delivery.base_pay
		r.d_total = delivery.crates_total
		r.d_intact = delivery.crates_intact
		r.d_money = delivery.money
		r.d_in_zone = delivery.in_zone()
		r.nav_distance = Vector2(to.x, to.z).length()
		r.nav_angle = atan2(to.x, -to.z) + cam.yaw()
		r.target_place = delivery.target_index()


func _best_shown() -> float:
	if best_lap_record <= 0.0:
		return best_lap_session
	return minf(best_lap_record, best_lap_session)


func _check_progress() -> void:
	var cp_pos: Vector3 = world.route[world.checkpoints[next_checkpoint]]
	var d := Vector2(car.global_position.x - cp_pos.x, car.global_position.z - cp_pos.z).length()
	if d > CHECKPOINT_RADIUS:
		return
	last_checkpoint = next_checkpoint
	passed_checkpoints += 1
	var split := race_time - lap_start
	splits.append(split)
	var ref_index := splits.size() - 1
	live_delta = split - float(best_splits[ref_index]) if ref_index < best_splits.size() else INF
	if next_checkpoint == 0:
		last_lap = split
		lap_start = race_time
		lap_times.append(split)
		if best_lap_session <= 0.0 or split < best_lap_session:
			best_lap_session = split
		var is_record := best_lap_record <= 0.0 or split < best_lap_record
		if is_record:
			best_splits = splits.duplicate()
		splits.clear()
		passed_checkpoints = 0
		lap += 1
		if lap > LAPS:
			_finish()
			return
		var UI := preload("res://scripts/ui/ui_style.gd")
		hud.race.announce("FINAL LAP" if lap == LAPS else "LAP %d" % lap,
				UI.format_time(split) + ("   LAP RECORD" if is_record and best_lap_record > 0.0 else ""),
				UI.RECORD if is_record and best_lap_record > 0.0 else UI.TEXT)
		if is_record:
			best_lap_record = split
			_save_records()
	else:
		hud.race.show_split(passed_checkpoints, live_delta)
	next_checkpoint = (next_checkpoint + 1) % world.checkpoints.size()
	world.set_active_checkpoint(next_checkpoint)


func _drive_autopilot() -> void:
	_route_hint = world.nearest_route_index(car.global_position, _route_hint, 80)
	var speed: float = car.linear_velocity.length()
	var ahead := int((9.0 + speed * 0.55) / 2.0)
	var far := int((20.0 + speed * 1.6) / 2.0)
	var n: int = world.route.size()
	var local: Vector3 = car.to_local(world.route[(_route_hint + ahead) % n])
	var angle := atan2(-local.x, -local.z)
	var bend: float = absf(world.route_dir(_route_hint).signed_angle_to(
			world.route_dir((_route_hint + far) % n), Vector3.UP))
	var target_speed := clampf(34.0 - bend * 22.0, 11.0, 34.0)
	car.in_steer = clampf(angle * 1.7, -1.0, 1.0)
	car.in_throttle = 1.0 if speed < target_speed else 0.0
	car.in_brake = 1.0 if speed > target_speed + 5.0 else 0.0
	car.in_handbrake = false


func _process(delta: float) -> void:
	if _shots.is_empty():
		return
	_clock += delta
	if _clock >= _shots[0]:
		var img := get_viewport().get_texture().get_image()
		var path := "%s/shot_%02d.png" % [_shot_dir, int(_shots[0])]
		img.save_png(path)
		print("shot ", path, " tiles=%d t=%.1f lap=%d cp=%d speed=%.0f pos=%s" % [world.loaded_tile_count(), 
				race_time, lap, next_checkpoint, car.speed_kmh(), car.global_position])
		_shots.pop_front()
		if _shots.is_empty():
			get_tree().quit()
