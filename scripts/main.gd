extends Node3D
## Game flow: menu -> countdown -> time-trial race -> results.

enum State { MENU, COUNTDOWN, RACING, FINISHED }

const LAPS := 3
const CHECKPOINT_RADIUS := 17.0
const RECORDS_PATH := "user://records.cfg"

const WorldScript := preload("res://scripts/world.gd")
const CarScript := preload("res://scripts/car.gd")
const TracksScript := preload("res://scripts/tire_tracks.gd")
const CameraScript := preload("res://scripts/follow_camera.gd")
const HudScript := preload("res://scripts/hud.gd")

var state := State.MENU
var world: Node3D
var car: RigidBody3D
var tracks: Node3D
var cam: Camera3D
var hud: CanvasLayer

var lap := 1
var next_checkpoint := 1
var last_checkpoint := 0
var race_time := 0.0
var lap_start := 0.0
var best_lap_session := 0.0
var best_lap_record := 0.0
var countdown := 0.0

var _autopilot := false
var _route_hint := -1
var _shots: Array = []
var _shot_dir := ""
var _clock := 0.0


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	_setup_input()
	_load_records()

	world = WorldScript.new()
	world.name = "World"
	world.process_mode = Node.PROCESS_MODE_PAUSABLE
	add_child(world)

	car = CarScript.new()
	car.name = "Car"
	car.process_mode = Node.PROCESS_MODE_PAUSABLE
	add_child(car)
	car.stuck.connect(_respawn)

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

	_enter_menu()

	# developer options:  godot -- --autopilot | --shots=<dir> | --menu-shot=<dir>
	for arg in OS.get_cmdline_user_args():
		if arg == "--autopilot":
			_autopilot = true
		elif arg.begins_with("--shots="):
			_autopilot = true
			_shot_dir = arg.trim_prefix("--shots=")
			_shots = [1.0, 10.0, 20.0, 30.0, 40.0, 50.0, 58.0]
		elif arg.begins_with("--menu-shot="):
			_shot_dir = arg.trim_prefix("--menu-shot=")
			_shots = [1.5]
		elif arg.begins_with("--view="):  # x,y,z,target_x,target_y,target_z : fixed camera
			var v := arg.trim_prefix("--view=").split_floats(",")
			var fixed := Camera3D.new()
			fixed.fov = 34.0
			fixed.far = 1500.0
			add_child(fixed)
			fixed.look_at_from_position(Vector3(v[0], v[1], v[2]), Vector3(v[3], v[4], v[5]), Vector3.UP)
			fixed.make_current()
	if _autopilot:
		car.player_controlled = false
		_start_countdown()
		countdown = 0.6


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
		"confirm": [KEY_ENTER, KEY_KP_ENTER],
		"quit": [KEY_Q],
	}
	var buttons := {
		"handbrake": JOY_BUTTON_A,
		"reset_car": JOY_BUTTON_Y,
		"toggle_camera": JOY_BUTTON_RIGHT_SHOULDER,
		"pause": JOY_BUTTON_START,
		"confirm": JOY_BUTTON_A,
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
		best_lap_record = cfg.get_value("desert_coast", "best_lap", 0.0)


func _save_records() -> void:
	var cfg := ConfigFile.new()
	cfg.set_value("desert_coast", "best_lap", best_lap_record)
	cfg.save(RECORDS_PATH)


# ------------------------------------------------------------------ states ---

func _place_on_grid() -> void:
	car.teleport(world.route_transform(world.checkpoints[0], 14.0))
	cam.snap()


func _enter_menu() -> void:
	state = State.MENU
	get_tree().paused = false
	car.controls_locked = true
	_place_on_grid()
	hud.set_race_visible(false)
	hud.show_menu(best_lap_record)


func _start_countdown() -> void:
	state = State.COUNTDOWN
	get_tree().paused = false
	tracks.clear()
	_place_on_grid()
	car.controls_locked = true
	lap = 1
	next_checkpoint = 1
	last_checkpoint = 0
	race_time = 0.0
	lap_start = 0.0
	best_lap_session = 0.0
	countdown = 3.0
	world.set_active_checkpoint(next_checkpoint)
	hud.set_race_visible(true)
	hud.show_countdown("3")


func _finish() -> void:
	state = State.FINISHED
	car.controls_locked = true
	var record := best_lap_record <= 0.0 or best_lap_session < best_lap_record
	if record:
		best_lap_record = best_lap_session
		_save_records()
	hud.show_finish(race_time, best_lap_session, record)


func _respawn() -> void:
	if state != State.RACING:
		return
	car.teleport(world.route_transform(world.checkpoints[last_checkpoint], 0.0))
	cam.snap()


# ------------------------------------------------------------------- input ---

func _unhandled_input(event: InputEvent) -> void:
	if event.is_action_pressed("pause") and state in [State.RACING, State.COUNTDOWN]:
		get_tree().paused = not get_tree().paused
		hud.show_pause(get_tree().paused)
	elif get_tree().paused:
		if event.is_action_pressed("reset_car"):
			hud.show_pause(false)
			_start_countdown()
		elif event.is_action_pressed("quit"):
			get_tree().quit()
	elif event.is_action_pressed("confirm") and state in [State.MENU, State.FINISHED]:
		_start_countdown()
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
			var before := ceili(countdown)
			countdown -= delta
			if countdown <= 0.0:
				state = State.RACING
				car.controls_locked = false
				hud.show_countdown("")
				hud.flash("GO!", "", 1.0)
			elif ceili(countdown) != before:
				hud.show_countdown(str(ceili(countdown)))
		State.RACING:
			race_time += delta
			_check_progress()
			if world.is_out_of_bounds(car.global_position):
				_respawn()
			if _autopilot:
				_drive_autopilot()
	hud.update_race(lap, LAPS, race_time - lap_start if state == State.RACING else race_time,
			maxf(best_lap_record, 0.0) if best_lap_session <= 0.0 else _best_shown(), car.speed_kmh())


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
	if next_checkpoint == 0:
		var lap_time := race_time - lap_start
		lap_start = race_time
		if best_lap_session <= 0.0 or lap_time < best_lap_session:
			best_lap_session = lap_time
		lap += 1
		if lap > LAPS:
			_finish()
			return
		hud.flash("LAP %d" % lap if lap < LAPS else "FINAL LAP", hud.format_time(lap_time))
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
		var path := "%s/shot_%02d.png" % [_shot_dir, 8 - _shots.size()]
		img.save_png(path)
		print("shot ", path, " t=%.1f lap=%d cp=%d speed=%.0f pos=%s" % [
				race_time, lap, next_checkpoint, car.speed_kmh(), car.global_position])
		_shots.pop_front()
		if _shots.is_empty():
			get_tree().quit()
