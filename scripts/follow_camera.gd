extends Camera3D
## High, tilted chase camera. Mode 0 keeps a fixed heading (sea at the top of the
## screen), mode 1 swings around behind the car.

const OFFSET := Vector3(0.0, 37.0, 23.5)

var target: RigidBody3D
var mode := 0
var _focus := Vector3.ZERO
var _yaw := 0.0
var _zoom := 1.0
var _snap := true


func _ready() -> void:
	fov = 34.0
	near = 1.0
	far = 1500.0
	physics_interpolation_mode = Node.PHYSICS_INTERPOLATION_MODE_OFF


func snap() -> void:
	_snap = true


## Current rotation around the vertical axis (0 = looking north).
func yaw() -> float:
	return _yaw


func toggle_mode() -> void:
	mode = (mode + 1) % 2


func _process(delta: float) -> void:
	if target == null:
		return
	var xf := target.get_global_transform_interpolated()
	var vel := target.linear_velocity
	var want := xf.origin + Vector3(vel.x, 0.0, vel.z) * 0.38
	var want_yaw := 0.0
	if mode == 1:
		var f := -xf.basis.z
		want_yaw = atan2(-f.x, -f.z)
	var want_zoom := 1.0 + clampf(vel.length() / 40.0, 0.0, 1.0) * 0.22
	if _snap:
		_snap = false
		_focus = want
		_yaw = want_yaw
		_zoom = want_zoom
	else:
		_focus = _focus.lerp(want, 1.0 - exp(-5.0 * delta))
		_yaw = lerp_angle(_yaw, want_yaw, 1.0 - exp(-2.2 * delta))
		_zoom = lerpf(_zoom, want_zoom, 1.0 - exp(-1.5 * delta))
	global_position = _focus + (OFFSET * _zoom).rotated(Vector3.UP, _yaw)
	look_at(_focus, Vector3.UP)
