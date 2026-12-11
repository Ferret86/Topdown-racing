extends Control
## Full-screen menus: main, pause, results and the controls reference.

signal action(id: String)

const UI := preload("res://scripts/ui/ui_style.gd")
const SlantButton := preload("res://scripts/ui/menu_button.gd")

const CONTROLS := [
	["THROTTLE / BRAKE", ["W", "S"], ["RT", "LT"]],
	["STEER", ["A", "D"], ["L-STICK"]],
	["HANDBRAKE", ["SPACE"], ["A"]],
	["RESET TO CHECKPOINT", ["R"], ["Y"]],
	["CAMERA MODE", ["C"], ["RB"]],
	["PAUSE", ["ESC"], ["START"]],
]

var mode := ""
var info := {}      ## main menu: title, title_accent, track, length_km, laps, best_lap
var result := {}    ## results: total, laps (Array), best_index, new_record, track

var _buttons: Array[Button] = []
var _return_mode := "main"
var _t := 0.0
var _appear := 0.0


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_STOP
	resized.connect(_layout)
	visible = false


func open(new_mode: String) -> void:
	mode = new_mode
	visible = true
	_appear = 0.0
	for b in _buttons:
		b.queue_free()
	_buttons.clear()
	match mode:
		"main":
			_add("DELIVERIES", "delivery", true)
			_add("TIME TRIAL", "start")
			_add("CONTROLS", "controls")
			_add("QUIT", "quit")
		"pause":
			_add("RESUME", "resume", true)
			_add("RESTART RACE", "restart")
			_add("CONTROLS", "controls")
			_add("MAIN MENU", "menu")
		"pause_delivery":
			_add("RESUME", "resume", true)
			_add("CONTROLS", "controls")
			_add("MAIN MENU", "menu")
		"finish":
			_add("RACE AGAIN", "restart", true)
			_add("MAIN MENU", "menu")
		"controls":
			_add("BACK", "back", true)
	_layout()
	_buttons[0].grab_focus.call_deferred()
	queue_redraw()


func close() -> void:
	visible = false
	mode = ""


## Esc / B: returns true if the menu consumed it.
func back() -> bool:
	if mode == "controls":
		open(_return_mode)
		return true
	return false


func _add(label: String, id: String, primary := false) -> void:
	var b := SlantButton.new(label, primary)
	b.pressed.connect(_on_pressed.bind(id))
	add_child(b)
	_buttons.append(b)


func _on_pressed(id: String) -> void:
	match id:
		"controls":
			_return_mode = mode
			open("controls")
		"back":
			back()
		_:
			action.emit(id)


func _layout() -> void:
	var gap := 84.0
	match mode:
		"main":
			for i in _buttons.size():
				_buttons[i].position = Vector2(110 - i * gap * UI.SKEW, size.y * 0.5 + 10 + i * gap)
		"pause", "pause_delivery":
			var top := size.y * 0.5 - 90
			for i in _buttons.size():
				_buttons[i].position = Vector2(size.x * 0.5 - 215 - i * gap * UI.SKEW + 30, top + i * gap)
		"finish":
			var p := _finish_rect()
			for i in _buttons.size():
				_buttons[i].position = Vector2(p.end.x - 500 - i * gap * UI.SKEW, p.end.y - 200 + i * gap)
		"controls":
			var p := _controls_rect()
			_buttons[0].position = Vector2(p.position.x + 50, p.end.y - 100)


func _process(delta: float) -> void:
	if not visible:
		return
	_t += delta
	_appear = minf(_appear + delta * 4.0, 1.0)
	queue_redraw()


func _draw() -> void:
	match mode:
		"main":
			_draw_main()
		"pause", "pause_delivery":
			_draw_pause()
		"finish":
			_draw_finish()
		"controls":
			_draw_controls()


func _dim(alpha: float) -> void:
	draw_rect(Rect2(Vector2.ZERO, size), Color(0.02, 0.025, 0.035, alpha))
	# vignette bars with speed stripes
	draw_rect(Rect2(0, 0, size.x, 10), UI.BG)
	draw_rect(Rect2(0, size.y - 10, size.x, 10), UI.BG)
	UI.hatch(self, Rect2(-20, 0, size.x + 40, 10), Color(UI.ACCENT, 0.9), 26.0, 26.0)
	UI.hatch(self, Rect2(-20, size.y - 10, size.x + 40, 10), Color(UI.ACCENT, 0.9), 26.0, 26.0)


# ------------------------------------------------------------------ main ---

func _draw_main() -> void:
	# darken the left so the scene stays visible on the right
	var w := size.x * 0.62
	draw_polygon(PackedVector2Array([Vector2(0, 0), Vector2(w, 0), Vector2(w - size.y * UI.SKEW, size.y), Vector2(0, size.y)]),
			PackedColorArray([Color(0.02, 0.025, 0.035, 0.94), Color(0.02, 0.025, 0.035, 0.0), Color(0.02, 0.025, 0.035, 0.0), Color(0.02, 0.025, 0.035, 0.94)]))
	draw_rect(Rect2(Vector2.ZERO, size), Color(0.02, 0.025, 0.035, 0.18))
	_dim(0.0)

	var ease_in := ease(_appear, 0.3)
	var x := 110.0 - (1.0 - ease_in) * 50.0
	var y := size.y * 0.5 - 250.0
	UI.hatch(self, Rect2(x + 6, y - 132, 190, 14), UI.ACCENT, 12.0, 10.0)
	UI.text(self, UI.FONT_HEAD, Vector2(x + 220, y - 116), str(info.get("tagline", "")), 28, UI.MUTED)
	UI.text(self, UI.FONT_DISPLAY, Vector2(x, y + 20), str(info.get("title", "TOPDOWN")), 170)
	var tw := UI.text_width(UI.FONT_DISPLAY, str(info.get("title", "TOPDOWN")), 170)
	UI.text(self, UI.FONT_DISPLAY, Vector2(x - 34, y + 160), str(info.get("title_accent", "RACING")), 170, UI.ACCENT)
	var aw := UI.text_width(UI.FONT_DISPLAY, str(info.get("title_accent", "RACING")), 170)
	UI.checker(self, Rect2(x - 34 + aw + 30, y + 110, maxf(tw - aw - 20, 96), 48), 16.0)
	draw_colored_polygon(UI.skew(Rect2(x - 60, y + 188, tw + 60, 8)), UI.TEXT)

	# event card
	var card := Rect2(size.x - 600, size.y - 270, 520, 190)
	UI.panel(self, card)
	UI.text(self, UI.FONT_HEAD, Vector2(card.position.x + 58, card.position.y + 40), "TIME TRIAL", 24, UI.ACCENT)
	UI.text(self, UI.FONT_DISPLAY, Vector2(card.position.x + 48, card.position.y + 100), str(info.get("track", "")), 62)
	draw_line(Vector2(card.position.x + 30, card.position.y + 118), Vector2(card.end.x - 10, card.position.y + 118), UI.LINE, 1.5)
	var cols := [["LENGTH", "%.1f KM" % float(info.get("length_km", 0.0)), UI.TEXT], ["LAPS", str(info.get("laps", 3)), UI.TEXT],
			["BEST LAP", UI.format_time(float(info.get("best_lap", 0.0))), UI.RECORD]]
	var cx := card.position.x + 26
	for col in cols:
		UI.text(self, UI.FONT_HEAD, Vector2(cx, card.position.y + 146), col[0], 20, UI.MUTED)
		UI.text(self, UI.FONT_HEAD, Vector2(cx - 5, card.position.y + 178), col[1], 32, col[2])
		cx += 150.0 if col[0] != "LAPS" else 110.0

	# career card
	var career := Rect2(size.x - 600 + 190 * UI.SKEW - 18, size.y - 400, 520, 110)
	UI.panel(self, career, UI.BG, UI.ACCENT_HOT)
	UI.text(self, UI.FONT_HEAD, Vector2(career.position.x + 50, career.position.y + 40), "DELIVERY CAREER", 24, UI.ACCENT_HOT)
	UI.text(self, UI.FONT_HEAD, Vector2(career.position.x + 36, career.position.y + 88), "EARNED", 20, UI.MUTED)
	UI.text(self, UI.FONT_HEAD, Vector2(career.position.x + 104, career.position.y + 90), "$ %d" % int(info.get("money", 0)), 32, UI.GOOD)
	UI.text(self, UI.FONT_HEAD, Vector2(career.position.x + 270, career.position.y + 88), "DELIVERIES", 20, UI.MUTED)
	UI.text(self, UI.FONT_HEAD, Vector2(career.position.x + 372, career.position.y + 90), str(int(info.get("deliveries", 0))), 32)

	UI.hints(self, Vector2(96, size.y - 44), [["↑", ""], ["↓", "SELECT"], ["ENTER", "CONFIRM"]])
	UI.text(self, UI.FONT_BODY, Vector2(size.x - 400, size.y - 34), str(info.get("version", "")), 20, Color(1, 1, 1, 0.4), HORIZONTAL_ALIGNMENT_RIGHT, 360, false)


# ----------------------------------------------------------------- pause ---

func _draw_pause() -> void:
	_dim(0.62)
	var cx := size.x * 0.5
	var top := size.y * 0.5 - 250
	UI.hatch(self, Rect2(cx - 150, top, 300, 12), UI.ACCENT, 12.0, 10.0)
	UI.text(self, UI.FONT_DISPLAY, Vector2(0, top + 120), "PAUSED", 130, UI.TEXT, HORIZONTAL_ALIGNMENT_CENTER, size.x)
	UI.hints(self, Vector2(cx - 190, size.y - 44), [["↑", ""], ["↓", "SELECT"], ["ENTER", "CONFIRM"], ["ESC", "RESUME"]])


# --------------------------------------------------------------- results ---

## Left edge of a slanted panel at height y.
func _lean_x(p: Rect2, y: float) -> float:
	return p.position.x + (p.end.y - y) * UI.SKEW


func _finish_rect() -> Rect2:
	return Rect2(size.x * 0.5 - 520, size.y * 0.5 - 340, 1040, 680)


func _draw_finish() -> void:
	_dim(0.66)
	var p := _finish_rect()
	p.position.y += (1.0 - ease(_appear, 0.3)) * 40.0
	UI.panel(self, p, Color(0.045, 0.05, 0.065, 0.95))
	UI.checker(self, Rect2(p.end.x - 250, p.position.y + 28, 216, 54), 18.0)
	UI.text(self, UI.FONT_HEAD, Vector2(p.position.x + 190, p.position.y + 52), str(result.get("track", "")), 26, UI.MUTED)
	UI.text(self, UI.FONT_DISPLAY, Vector2(p.position.x + 170, p.position.y + 132), "RACE COMPLETE", 92)
	draw_line(Vector2(p.position.x + 110, p.position.y + 160), Vector2(p.end.x + 100, p.position.y + 160), UI.LINE, 1.5)

	var y := p.position.y + 210
	var x := _lean_x(p, y + 96) + 70
	UI.text(self, UI.FONT_HEAD, Vector2(_lean_x(p, y) + 74, y), "TOTAL TIME", 24, UI.MUTED)
	UI.text(self, UI.FONT_DISPLAY, Vector2(x - 12, y + 96), UI.format_time(float(result.get("total", 0.0))), 112)
	if result.get("new_record", false):
		var badge := Rect2(x - 20, y + 124, 300, 46)
		var pulse := 0.75 + 0.25 * sin(_t * 6.0)
		draw_colored_polygon(UI.skew(badge), Color(UI.RECORD, pulse))
		UI.text(self, UI.FONT_DISPLAY, Vector2(badge.position.x + 6, badge.end.y - 11), "NEW LAP RECORD", 32, Color(0.06, 0.03, 0.10),
				HORIZONTAL_ALIGNMENT_CENTER, badge.size.x, false)

	# lap table
	var lap_times: Array = result.get("laps", [])
	var best_index := int(result.get("best_index", -1))
	var ty := y + 220
	var tx := _lean_x(p, ty + 46) + 72
	UI.text(self, UI.FONT_HEAD, Vector2(_lean_x(p, ty - 14) + 74, ty - 14), "LAP TIMES", 22, UI.MUTED)
	for i in lap_times.size():
		var row := Rect2(tx - i * 54.0 * UI.SKEW - 12, ty + i * 54.0, 430, 46)
		var best := i == best_index
		draw_colored_polygon(UI.skew(row), Color(UI.RECORD, 0.22) if best else Color(1, 1, 1, 0.055))
		if best:
			draw_colored_polygon(UI.skew(Rect2(row.position, Vector2(6, row.size.y))), UI.RECORD)
		UI.text(self, UI.FONT_HEAD, Vector2(row.position.x + 30, row.end.y - 12), "LAP %d" % (i + 1), 26, UI.MUTED)
		UI.text(self, UI.FONT_HEAD, Vector2(row.position.x + 130, row.end.y - 11), UI.format_time(lap_times[i]), 32, UI.RECORD if best else UI.TEXT)
		if best:
			UI.text(self, UI.FONT_HEAD, Vector2(row.position.x + 300, row.end.y - 13), "FASTEST", 22, UI.RECORD)
	# record reference
	UI.text(self, UI.FONT_HEAD, Vector2(p.end.x - 470, y), "LAP RECORD", 24, UI.MUTED)
	UI.text(self, UI.FONT_DISPLAY, Vector2(p.end.x - 478, y + 64), UI.format_time(float(result.get("record", 0.0))), 64, UI.RECORD)


# -------------------------------------------------------------- controls ---

func _controls_rect() -> Rect2:
	return Rect2(size.x * 0.5 - 500, size.y * 0.5 - 340, 1000, 680)


func _draw_controls() -> void:
	_dim(0.72)
	var p := _controls_rect()
	UI.panel(self, p, Color(0.045, 0.05, 0.065, 0.96))
	UI.text(self, UI.FONT_DISPLAY, Vector2(p.position.x + 180, p.position.y + 104), "CONTROLS", 92)
	var x := p.position.x + 140
	var y := p.position.y + 176
	UI.text(self, UI.FONT_HEAD, Vector2(x + 380, y), "KEYBOARD", 22, UI.ACCENT)
	UI.text(self, UI.FONT_HEAD, Vector2(x + 640, y), "GAMEPAD", 22, UI.ACCENT)
	for i in CONTROLS.size():
		var row_y := y + 58 + i * 56.0
		var lean := -(i + 1) * 56.0 * UI.SKEW
		draw_colored_polygon(UI.skew(Rect2(x + lean - 30, row_y - 36, 880, 48)), Color(1, 1, 1, 0.05 if i % 2 == 0 else 0.02))
		UI.text(self, UI.FONT_HEAD, Vector2(x + lean, row_y), CONTROLS[i][0], 30)
		var kx := x + lean + 380
		for k in CONTROLS[i][1]:
			kx = UI.keycap(self, Vector2(kx, row_y), k, 24)
		kx = x + lean + 640
		for k in CONTROLS[i][2]:
			kx = UI.keycap(self, Vector2(kx, row_y), k, 24)
	UI.text(self, UI.FONT_BODY, Vector2(p.end.x - 470, p.end.y - 56), "Arrow keys also steer and accelerate.", 24, UI.MUTED)
