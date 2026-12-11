extends CanvasLayer
## In-game HUD and menu overlays. All player-facing text lives here (English for now).

var _lap: Label
var _time: Label
var _best: Label
var _speed: Label
var _center: Label
var _sub: Label
var _hint: Label
var _dim: ColorRect
var _title: Label
var _flash_left := 0.0


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	_dim = ColorRect.new()
	_dim.color = Color(0.05, 0.03, 0.0, 0.45)
	_dim.set_anchors_preset(Control.PRESET_FULL_RECT)
	_dim.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(_dim)

	_lap = _label(40, Control.PRESET_TOP_LEFT, Vector2(36, 24))
	_time = _label(56, Control.PRESET_TOP_LEFT, Vector2(36, 70))
	_best = _label(28, Control.PRESET_TOP_LEFT, Vector2(36, 140))
	_speed = _label(64, Control.PRESET_BOTTOM_RIGHT, Vector2(-36, -24))
	_title = _label(120, Control.PRESET_CENTER, Vector2(0, -170))
	_center = _label(110, Control.PRESET_CENTER, Vector2(0, -40))
	_sub = _label(40, Control.PRESET_CENTER, Vector2(0, 70))
	_hint = _label(26, Control.PRESET_CENTER_BOTTOM, Vector2(0, -28))
	_hint.modulate = Color(1, 1, 1, 0.85)


func _label(font_size: int, preset: Control.LayoutPreset, offset: Vector2) -> Label:
	var l := Label.new()
	l.add_theme_font_size_override("font_size", font_size)
	l.add_theme_color_override("font_color", Color(1.0, 0.97, 0.90))
	l.add_theme_color_override("font_outline_color", Color(0.20, 0.12, 0.05))
	l.add_theme_constant_override("outline_size", maxi(6, font_size / 6))
	l.mouse_filter = Control.MOUSE_FILTER_IGNORE
	add_child(l)
	l.set_anchors_preset(preset, false)
	l.set_offsets_preset(preset)
	match preset:
		Control.PRESET_CENTER, Control.PRESET_CENTER_BOTTOM:
			l.horizontal_alignment = HORIZONTAL_ALIGNMENT_CENTER
			l.grow_horizontal = Control.GROW_DIRECTION_BOTH
			l.grow_vertical = (Control.GROW_DIRECTION_BEGIN if preset == Control.PRESET_CENTER_BOTTOM
					else Control.GROW_DIRECTION_BOTH)
		Control.PRESET_BOTTOM_RIGHT:
			l.horizontal_alignment = HORIZONTAL_ALIGNMENT_RIGHT
			l.grow_horizontal = Control.GROW_DIRECTION_BEGIN
			l.grow_vertical = Control.GROW_DIRECTION_BEGIN
	l.position += offset
	return l


static func format_time(t: float) -> String:
	if t <= 0.0 or t == INF:
		return "--:--.---"
	var ms := int(round(t * 1000.0))
	return "%d:%02d.%03d" % [ms / 60000, (ms / 1000) % 60, ms % 1000]


func _process(delta: float) -> void:
	if _flash_left > 0.0:
		_flash_left -= delta
		if _flash_left <= 0.0:
			_center.text = ""
			_sub.text = ""


func set_race_visible(v: bool) -> void:
	_lap.visible = v
	_time.visible = v
	_best.visible = v
	_speed.visible = v


func update_race(lap: int, laps: int, time: float, best: float, kmh: float) -> void:
	_lap.text = "LAP %d/%d" % [mini(lap, laps), laps]
	_time.text = format_time(time) if time > 0.0 else "0:00.000"
	_best.text = "BEST LAP  " + format_time(best)
	_speed.text = "%d km/h" % int(kmh)


func show_menu(best: float) -> void:
	_dim.visible = true
	_title.text = "TOPDOWN RACING"
	_center.text = ""
	_sub.text = "Press ENTER to start"
	if best > 0.0:
		_sub.text += "\nBest lap  " + format_time(best)
	_hint.text = "W/S or Up/Down: throttle & brake    A/D or Left/Right: steer    SPACE: handbrake    R: reset    C: camera    ESC: pause"
	_flash_left = 0.0


func show_countdown(text: String) -> void:
	_dim.visible = false
	_title.text = ""
	_sub.text = ""
	_hint.text = ""
	_center.text = text
	_flash_left = 0.0


func flash(text: String, sub := "", seconds := 1.6) -> void:
	_center.text = text
	_sub.text = sub
	_flash_left = seconds


func show_pause(paused: bool) -> void:
	_dim.visible = paused
	_title.text = "PAUSED" if paused else ""
	_hint.text = "ESC: resume    R: restart race    Q: quit to desktop" if paused else ""


func show_finish(total: float, best_lap: float, new_record: bool) -> void:
	_dim.visible = true
	_title.text = "FINISH"
	_center.text = format_time(total)
	_sub.text = "Best lap  " + format_time(best_lap) + ("\nNEW RECORD!" if new_record else "")
	_hint.text = "Press ENTER to race again"
	_flash_left = 0.0
