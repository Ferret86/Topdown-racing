extends Node3D
## Persistent tyre ruts drawn as ribbons that hug the sand behind each wheel.

const SEGMENT_LENGTH := 0.4
const QUADS_PER_CHUNK := 320
const MAX_CHUNKS := 700
const LIFT := 0.05
const TYRE_WIDTH := 0.34
const TYRE_CONTACT := 0.75

var car: RigidBody3D

var _material: ShaderMaterial
var _states: Array[Dictionary] = []
var _chunks: Array[MeshInstance3D] = []
var _current: MeshInstance3D
var _quads := 0
var _dirty := false
var _verts := PackedVector3Array()
var _normals := PackedVector3Array()
var _tangents := PackedFloat32Array()
var _uvs := PackedVector2Array()
var _colors := PackedColorArray()


func _ready() -> void:
	_material = ShaderMaterial.new()
	_material.shader = load("res://shaders/track.gdshader")
	_material.render_priority = -1
	_new_chunk()


func clear() -> void:
	for c in _chunks:
		c.queue_free()
	_chunks.clear()
	_states.clear()
	_new_chunk()


func _new_chunk() -> void:
	_current = MeshInstance3D.new()
	_current.mesh = ArrayMesh.new()
	_current.cast_shadow = GeometryInstance3D.SHADOW_CASTING_SETTING_OFF
	_current.physics_interpolation_mode = Node.PHYSICS_INTERPOLATION_MODE_OFF
	add_child(_current)
	_chunks.append(_current)
	_quads = 0
	_verts.clear()
	_normals.clear()
	_tangents.clear()
	_uvs.clear()
	_colors.clear()
	if _chunks.size() > MAX_CHUNKS:
		_chunks.pop_front().queue_free()


func _physics_process(_delta: float) -> void:
	if car == null:
		return
	while _states.size() < car.wheels.size():
		_states.append({"active": false})
	for i in car.wheels.size():
		var w: Dictionary = car.wheels[i]
		var st := _states[i]
		if not w["grounded"] or w["wet"]:
			st["active"] = false
			continue
		var n: Vector3 = w["normal"]
		var pos: Vector3 = w["contact"] + n * LIFT
		if not st["active"]:
			st["active"] = true
			st["has_edge"] = false
			st["pos"] = pos
			st["v"] = 0.0
			continue
		var move: Vector3 = pos - st["pos"]
		var dist := move.length()
		if dist < SEGMENT_LENGTH:
			continue
		if dist > 3.0:  # teleported
			st["active"] = false
			continue
		var dir := move / dist
		var across := dir.cross(n).normalized()
		# a sliding tyre ploughs a wider rut than a rolling one
		var heading: Vector3 = w["heading"]
		var align := absf(dir.dot(heading))
		var half := 0.5 * lerpf(TYRE_CONTACT, TYRE_WIDTH, align) * 1.75
		var alpha := 0.74 + 0.24 * float(w["slip"])
		var left := pos - across * half
		var right := pos + across * half
		var v1: float = st["v"] + dist
		if st["has_edge"]:
			_add_quad(st["left"], st["right"], left, right, n, across, st["v"], v1, st["alpha"], alpha)
		else:
			# feather the start of a strip
			var l0: Vector3 = st["pos"] - across * half
			var r0: Vector3 = st["pos"] + across * half
			_add_quad(l0, r0, left, right, n, across, st["v"], v1, 0.0, alpha)
		st["has_edge"] = true
		st["left"] = left
		st["right"] = right
		st["pos"] = pos
		st["v"] = v1
		st["alpha"] = alpha
	if _dirty:
		_commit()


func _add_quad(l0: Vector3, r0: Vector3, l1: Vector3, r1: Vector3, n: Vector3, across: Vector3,
		v0: float, v1: float, a0: float, a1: float) -> void:
	# Godot front faces are clockwise
	for item in [[l0, 0.0, v0, a0], [l1, 0.0, v1, a1], [r1, 1.0, v1, a1],
			[l0, 0.0, v0, a0], [r1, 1.0, v1, a1], [r0, 1.0, v0, a0]]:
		_verts.append(item[0])
		_normals.append(n)
		_tangents.append_array([across.x, across.y, across.z, 1.0])
		_uvs.append(Vector2(item[1], item[2]))
		_colors.append(Color(1, 1, 1, item[3]))
	_quads += 1
	_dirty = true


func _commit() -> void:
	_dirty = false
	var arrays := []
	arrays.resize(Mesh.ARRAY_MAX)
	arrays[Mesh.ARRAY_VERTEX] = _verts
	arrays[Mesh.ARRAY_NORMAL] = _normals
	arrays[Mesh.ARRAY_TANGENT] = _tangents
	arrays[Mesh.ARRAY_TEX_UV] = _uvs
	arrays[Mesh.ARRAY_COLOR] = _colors
	var mesh: ArrayMesh = _current.mesh
	mesh.clear_surfaces()
	mesh.add_surface_from_arrays(Mesh.PRIMITIVE_TRIANGLES, arrays)
	mesh.surface_set_material(0, _material)
	if _quads >= QUADS_PER_CHUNK:
		_new_chunk()
