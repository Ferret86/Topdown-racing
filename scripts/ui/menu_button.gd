extends Button
## Slanted menu button with an animated highlight. Works with mouse, keyboard and gamepad focus.

const UI := preload("res://scripts/ui/ui_style.gd")

var label := ""
var primary := false
var _hl := 0.0


func _init(text_label := "", is_primary := false) -> void:
	label = text_label
	primary = is_primary
	custom_minimum_size = Vector2(430, 70)
	size = custom_minimum_size
	focus_mode = Control.FOCUS_ALL
	flat = true
	var empty := StyleBoxEmpty.new()
	for s in ["normal", "hover", "pressed", "focus", "disabled", "hover_pressed"]:
		add_theme_stylebox_override(s, empty)
	mouse_entered.connect(grab_focus)


func _process(delta: float) -> void:
	var target := 1.0 if has_focus() else 0.0
	if not is_equal_approx(_hl, target):
		_hl = move_toward(_hl, target, delta * 9.0)
		queue_redraw()


func _draw() -> void:
	var e := ease(_hl, 0.4)
	var r := Rect2(Vector2(e * 16.0, 0), size)
	draw_colored_polygon(UI.skew(Rect2(r.position + Vector2(5, 7), r.size)), Color(0, 0, 0, 0.3))
	var base := UI.BG_LIGHT if primary else UI.BG
	draw_colored_polygon(UI.skew(r), base.lerp(UI.ACCENT, e))
	var pts := UI.skew(r)
	draw_polyline(PackedVector2Array([pts[0], pts[1]]), Color(1, 1, 1, 0.20 + 0.3 * e), 1.5, true)
	# accent tab grows into a full fill
	draw_colored_polygon(UI.skew(Rect2(r.position, Vector2(8, r.size.y))), UI.ACCENT.lerp(UI.TEXT, e))
	if e > 0.01:
		UI.hatch(self, Rect2(r.end.x - 96, r.position.y + r.size.y - 14, 80, 7), Color(1, 1, 1, 0.35 * e), 7.0, 7.0)
		# chevrons
		for i in 2:
			var cx := r.end.x - 52.0 + i * 16.0
			var cy := r.position.y + r.size.y * 0.46
			draw_polyline(PackedVector2Array([Vector2(cx - 6, cy - 11), Vector2(cx + 5, cy), Vector2(cx - 6, cy + 11)]), Color(1, 1, 1, e), 4.0, true)
	UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 40, r.position.y + r.size.y * 0.5 + 15), label, 42,
			UI.TEXT if e > 0.5 else Color(1, 1, 1, 0.86))
