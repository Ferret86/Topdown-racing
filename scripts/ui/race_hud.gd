extends Control
## In-race HUD, drawn procedurally: lap/time panel, checkpoint bar, minimap,
## speed + rev gauge, start lights and announcements.

const UI := preload("res://scripts/ui/ui_style.gd")
const MARGIN := 40.0
const MAX_KMH := 160.0

# --- state, written by hud.gd / main.gd
var lap := 1
var laps := 3
var lap_time := 0.0
var total_time := 0.0
var last_lap := 0.0
var best_lap := 0.0
var live_delta := INF      ## vs. best lap at the last checkpoint; INF = none
var speed_kmh := 0.0
var gear := "N"
var rpm := 0.0             ## 0..1
var slide := 0.0
var handbrake := false
var checkpoint := 0        ## checkpoints passed this lap
var checkpoint_count := 1
var route := PackedVector2Array()   ## world x/z of the track centreline
var car_pos := Vector2.ZERO
var car_heading := 0.0     ## radians, 0 = north (-z), clockwise
var next_checkpoint_pos := Vector2.ZERO
var countdown := -1        ## 3,2,1 = red lights, 0 = green, -1 = hidden

# --- delivery mode
var mode := "race"         ## race | delivery
var d_state := "pickup"    ## pickup | haul | wait
var d_cargo := ""
var d_target := ""
var d_time := 0.0
var d_par := 0.0
var d_pay := 0
var d_total := 0
var d_intact := 0
var d_money := 0
var d_in_zone := false
var nav_angle := 0.0       ## screen-space bearing to the target, 0 = up
var nav_distance := 0.0
var places: Array = []     ## [{pos: Vector2, name: String}]
var target_place := -1

var _t := 0.0
var _note := ""
var _note_sub := ""
var _note_color := UI.TEXT
var _note_left := 0.0
var _note_total := 1.0
var _split_text := ""
var _split_color := UI.TEXT
var _split_left := 0.0
var _go_left := 0.0
var _hint_left := 9.0
var _speed_shown := 0.0
var _rpm_shown := 0.0
var map_tex: Texture2D      ## top-down picture of the whole world (delivery minimap)
var world_min := Vector2.ZERO
var world_size := Vector2.ONE
const MAP_WINDOW := 1400.0  ## metres shown by the delivery minimap

var _map_min := Vector2.ZERO
var _map_span := 1.0
var _view_min := Vector2.ZERO
var _view_span := 1.0
var _view_pad := 30.0


func _ready() -> void:
	set_anchors_and_offsets_preset(Control.PRESET_FULL_RECT)
	mouse_filter = Control.MOUSE_FILTER_IGNORE


func set_route(points: PackedVector2Array, place_list: Array = []) -> void:
	route = points
	places = place_list
	var lo := Vector2(INF, INF)
	var hi := Vector2(-INF, -INF)
	for p in points:
		lo = lo.min(p)
		hi = hi.max(p)
	_map_min = lo
	_map_span = maxf(hi.x - lo.x, hi.y - lo.y)
	_map_min -= (Vector2(_map_span, _map_span) - (hi - lo)) * 0.5


func announce(title: String, sub := "", color := UI.TEXT, seconds := 2.0) -> void:
	_note = title
	_note_sub = sub
	_note_color = color
	_note_left = seconds
	_note_total = seconds


func show_split(index: int, delta: float) -> void:
	_split_text = "CHECKPOINT %d" % index
	if delta == INF:
		_split_color = UI.TEXT
	else:
		_split_text += "   " + UI.format_delta(delta)
		_split_color = UI.GOOD if delta < 0.0 else UI.BAD
	_split_left = 2.6


func set_countdown(value: int) -> void:
	if value == 0 and countdown != 0:
		_go_left = 1.3
	countdown = value


func reset_hints() -> void:
	_hint_left = 9.0


func _process(delta: float) -> void:
	_t += delta
	_note_left = maxf(_note_left - delta, 0.0)
	_split_left = maxf(_split_left - delta, 0.0)
	if _go_left > 0.0:
		_go_left -= delta
		if _go_left <= 0.0:
			countdown = -1
	if countdown < 0:
		_hint_left = maxf(_hint_left - delta, 0.0)
	_speed_shown = lerpf(_speed_shown, speed_kmh, 1.0 - exp(-14.0 * delta))
	_rpm_shown = lerpf(_rpm_shown, rpm, 1.0 - exp(-10.0 * delta))
	if visible:
		queue_redraw()


func _draw() -> void:
	if mode == "delivery":
		_draw_contract_panel()
		_draw_nav()
	else:
		_draw_lap_panel()
		_draw_checkpoints()
	_draw_minimap()
	_draw_gauge()
	_draw_lights()
	_draw_announcement()
	_draw_hints()


# ------------------------------------------------------------- lap panel ---

func _draw_lap_panel() -> void:
	var r := Rect2(MARGIN, 34, 400, 150)
	UI.panel(self, r)
	UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 52, r.position.y + 40), "LAP", 26, UI.MUTED)
	var lap_str := str(mini(lap, laps))
	UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 100, r.position.y + 50), lap_str, 52)
	var lw := UI.text_width(UI.FONT_DISPLAY, lap_str, 52)
	UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 106 + lw, r.position.y + 50), "/ %d" % laps, 30, UI.MUTED)
	# lap pips
	for i in laps:
		var pr := Rect2(r.end.x - 30 - (laps - i) * 34.0, r.position.y + 24, 26, 12)
		var c := Color(1, 1, 1, 0.14)
		if i < lap - 1:
			c = UI.ACCENT
		elif i == lap - 1:
			c = UI.TEXT
		draw_colored_polygon(UI.skew(pr, 0.5), c)
	draw_line(Vector2(r.position.x + 34, r.position.y + 66), Vector2(r.end.x - 8, r.position.y + 66), UI.LINE, 1.5)
	UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 30, r.position.y + 130), UI.format_time(lap_time) if lap_time > 0.0 else "0:00.000", 68)
	if live_delta != INF:
		var dc := UI.GOOD if live_delta < 0.0 else UI.BAD
		var chip := Rect2(r.end.x - 122, r.position.y + 92, 112, 36)
		draw_colored_polygon(UI.skew(chip), Color(dc.r, dc.g, dc.b, 0.20))
		draw_colored_polygon(UI.skew(Rect2(chip.position, Vector2(5, chip.size.y))), dc)
		UI.text(self, UI.FONT_HEAD, Vector2(chip.position.x + 8, chip.position.y + 28), UI.format_delta(live_delta), 26, dc,
				HORIZONTAL_ALIGNMENT_CENTER, chip.size.x)

	var r2 := Rect2(MARGIN - 12, r.end.y + 10, 400, 58)
	UI.panel(self, r2, UI.BG, UI.ACCENT, 0.0)
	UI.text(self, UI.FONT_HEAD, Vector2(r2.position.x + 30, r2.position.y + 38), "LAST", 22, UI.MUTED)
	UI.text(self, UI.FONT_HEAD, Vector2(r2.position.x + 78, r2.position.y + 40), UI.format_time(last_lap), 30)
	UI.text(self, UI.FONT_HEAD, Vector2(r2.position.x + 214, r2.position.y + 38), "BEST", 22, UI.RECORD)
	UI.text(self, UI.FONT_HEAD, Vector2(r2.position.x + 264, r2.position.y + 40), UI.format_time(best_lap), 30, UI.RECORD)

	UI.text(self, UI.FONT_HEAD, Vector2(MARGIN - 6, r2.end.y + 34), "RACE", 20, UI.MUTED)
	UI.text(self, UI.FONT_HEAD, Vector2(MARGIN + 40, r2.end.y + 35), UI.format_time(total_time) if total_time > 0.0 else "0:00.000", 24, Color(1, 1, 1, 0.85))


# -------------------------------------------------------------- delivery ---

func _draw_contract_panel() -> void:
	var r := Rect2(MARGIN, 34, 430, 150)
	UI.panel(self, r)
	var hauling := d_state == "haul"
	UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 52, r.position.y + 36), "CONTRACT" if d_state != "wait" else "NEXT CONTRACT", 22, UI.MUTED)
	UI.text(self, UI.FONT_HEAD, Vector2(r.end.x - 150, r.position.y + 36), "PAYS  $%d" % d_pay if d_state != "wait" else "", 22, UI.ACCENT_HOT,
			HORIZONTAL_ALIGNMENT_RIGHT, 140)
	UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 44, r.position.y + 76), d_cargo if d_state != "wait" else "...", 40)
	draw_line(Vector2(r.position.x + 22, r.position.y + 88), Vector2(r.end.x - 8, r.position.y + 88), UI.LINE, 1.5)
	if hauling:
		var late := d_time > d_par
		UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 18, r.position.y + 138), UI.format_time(d_time) if d_time > 0.0 else "0:00.000", 52,
				UI.BAD if late else UI.TEXT)
		var chip := Rect2(r.end.x - 150, r.position.y + 100, 140, 36)
		var cc := UI.BAD if late else UI.GOOD
		draw_colored_polygon(UI.skew(chip), Color(cc.r, cc.g, cc.b, 0.20))
		draw_colored_polygon(UI.skew(Rect2(chip.position, Vector2(5, chip.size.y))), cc)
		UI.text(self, UI.FONT_HEAD, Vector2(chip.position.x + 8, chip.position.y + 27), "PAR " + UI.format_time(d_par).substr(0, 4), 24, cc,
				HORIZONTAL_ALIGNMENT_CENTER, chip.size.x)
	else:
		UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 22, r.position.y + 128), "PICK UP AT  " + d_target if d_state == "pickup" else "", 30, UI.ACCENT_HOT)

	var r2 := Rect2(MARGIN - 12, r.end.y + 10, 430, 58)
	UI.panel(self, r2, UI.BG, UI.ACCENT, 0.0)
	UI.text(self, UI.FONT_HEAD, Vector2(r2.position.x + 30, r2.position.y + 38), "CARGO", 22, UI.MUTED)
	for i in d_total:
		var box := Rect2(r2.position.x + 100 + i * 34.0, r2.position.y + 16, 26, 26)
		if not hauling:
			draw_rect(box, Color(1, 1, 1, 0.14))
		elif i < d_intact:
			draw_rect(box, UI.ACCENT_HOT)
			draw_rect(box, Color(0, 0, 0, 0.35), false, 3.0)
		else:
			draw_rect(box, Color(UI.BAD, 0.25))
			draw_line(box.position + Vector2(4, 4), box.end - Vector2(4, 4), UI.BAD, 3.0, true)
			draw_line(Vector2(box.end.x - 4, box.position.y + 4), Vector2(box.position.x + 4, box.end.y - 4), UI.BAD, 3.0, true)
	UI.text(self, UI.FONT_HEAD, Vector2(r2.end.x - 190, r2.position.y + 40), "$ %d" % d_money, 30, UI.GOOD, HORIZONTAL_ALIGNMENT_RIGHT, 170)


func _draw_nav() -> void:
	if d_state == "wait":
		return
	var w := 560.0
	var r := Rect2((size.x - w) * 0.5 - 8, 30, w, 70)
	UI.panel(self, r, UI.BG, UI.ACCENT, 0.0)
	# bearing arrow
	var c := Vector2(r.position.x + 62, r.position.y + 35)
	draw_circle(c, 27.0, Color(1, 1, 1, 0.08))
	draw_arc(c, 27.0, 0, TAU, 40, Color(1, 1, 1, 0.25), 1.5, true)
	if d_in_zone:
		draw_rect(Rect2(c - Vector2(10, 10), Vector2(20, 20)), UI.ACCENT_HOT)
	else:
		draw_set_transform(c, nav_angle, Vector2.ONE)
		draw_colored_polygon(PackedVector2Array([Vector2(0, -23), Vector2(15, 14), Vector2(0, 5), Vector2(-15, 14)]), UI.ACCENT_HOT)
		draw_set_transform(Vector2.ZERO, 0.0, Vector2.ONE)
	UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 104, r.position.y + 30), "PICK UP AT" if d_state == "pickup" else "DELIVER TO", 20, UI.MUTED)
	UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 100, r.position.y + 61), d_target, 34)
	if d_in_zone:
		var a := 0.6 + 0.4 * sin(_t * 8.0)
		UI.text(self, UI.FONT_DISPLAY, Vector2(r.end.x - 250, r.position.y + 50), "STOP TO LOAD" if d_state == "pickup" else "STOP TO UNLOAD", 30,
				Color(UI.ACCENT_HOT, a), HORIZONTAL_ALIGNMENT_RIGHT, 240)
	else:
		UI.text(self, UI.FONT_DISPLAY, Vector2(r.end.x - 190, r.position.y + 54), "%d M" % int(nav_distance), 40, UI.TEXT, HORIZONTAL_ALIGNMENT_RIGHT, 180)
	if _split_left > 0.0:
		var a2 := clampf(_split_left / 0.35, 0.0, 1.0)
		var sr := Rect2((size.x - 380.0) * 0.5 - 6, 112, 380, 50)
		draw_colored_polygon(UI.skew(sr), Color(UI.BG.r, UI.BG.g, UI.BG.b, 0.9 * a2))
		draw_colored_polygon(UI.skew(Rect2(sr.position, Vector2(7, sr.size.y))), Color(_split_color, a2))
		UI.text(self, UI.FONT_HEAD, Vector2(sr.position.x + 6, sr.position.y + 37), _split_text, 30, Color(_split_color, a2), HORIZONTAL_ALIGNMENT_CENTER, 380)


## Small banner under the top bar (used for "crate lost").
func show_notice(text_line: String, color: Color) -> void:
	_split_text = text_line
	_split_color = color
	_split_left = 2.6


# ----------------------------------------------------------- checkpoints ---

func _draw_checkpoints() -> void:
	var n := maxi(checkpoint_count, 1)
	var total_w := minf(620.0, size.x * 0.34)
	var x0 := (size.x - total_w) * 0.5
	var y := 40.0
	var seg := total_w / n
	UI.panel(self, Rect2(x0 - 20, y - 12, total_w + 34, 40), UI.BG, UI.ACCENT, 0.0)
	for i in n:
		var pr := Rect2(x0 + i * seg, y, seg - 4.0, 16)
		var c := Color(1, 1, 1, 0.13)
		if i < checkpoint:
			c = UI.ACCENT.lerp(UI.ACCENT_HOT, float(i) / n)
		elif i == checkpoint:
			c = Color(1, 1, 1, 0.45 + 0.4 * sin(_t * 7.0))
		draw_colored_polygon(UI.skew(pr, 0.5), c)
	UI.checker(self, Rect2(x0 + total_w + 20, y - 8, 24, 32), 8.0)

	if _split_left > 0.0:
		var a := clampf(_split_left / 0.35, 0.0, 1.0) * clampf((2.6 - _split_left) / 0.12, 0.0, 1.0)
		var w := 380.0
		var r := Rect2((size.x - w) * 0.5 - 6, 86 + (1.0 - a) * -10.0, w, 50)
		draw_colored_polygon(UI.skew(r), Color(UI.BG.r, UI.BG.g, UI.BG.b, 0.9 * a))
		draw_colored_polygon(UI.skew(Rect2(r.position, Vector2(7, r.size.y))), Color(_split_color, a))
		UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 6, r.position.y + 37), _split_text, 30, Color(_split_color, a),
				HORIZONTAL_ALIGNMENT_CENTER, w)


# --------------------------------------------------------------- minimap ---

func _map_point(p: Vector2, r: Rect2) -> Vector2:
	var k := (r.size.x - _view_pad * 2.0) / _view_span
	return r.position + Vector2(_view_pad, _view_pad) + (p - _view_min) * k


func _draw_minimap() -> void:
	if route.size() < 2:
		return
	var s := 270.0
	var r := Rect2(size.x - MARGIN - s, 34, s, s)
	draw_colored_polygon(PackedVector2Array([r.position + Vector2(5, 7), Vector2(r.end.x + 5, r.position.y + 7), r.end + Vector2(5, 7), Vector2(r.position.x + 5, r.end.y + 7)]), Color(0, 0, 0, 0.28))
	draw_rect(r, UI.BG)
	draw_rect(Rect2(r.position, Vector2(r.size.x, 5)), UI.ACCENT)
	draw_rect(r, UI.LINE, false, 1.5)
	# faint grid
	for i in range(1, 4):
		var o := s * i / 4.0
		draw_line(r.position + Vector2(o, 5), r.position + Vector2(o, s), Color(1, 1, 1, 0.04), 1.0)
		draw_line(r.position + Vector2(0, o), r.position + Vector2(s, o), Color(1, 1, 1, 0.04), 1.0)
	_view_min = _map_min
	_view_span = _map_span
	_view_pad = 30.0
	if mode == "delivery":
		# a window of the world map that follows the car
		_view_span = MAP_WINDOW
		_view_pad = 0.0
		_view_min = (car_pos - Vector2(MAP_WINDOW, MAP_WINDOW) * 0.5).clamp(
				world_min, world_min + world_size - Vector2(MAP_WINDOW, MAP_WINDOW))
		if map_tex != null:
			var px := Vector2(map_tex.get_size()) / world_size
			var inner := Rect2(r.position + Vector2(0, 5), r.size - Vector2(0, 5))
			var src := Rect2((_view_min + Vector2(0, 5.0 / s * MAP_WINDOW) - world_min) * px,
					Vector2(MAP_WINDOW, MAP_WINDOW * (1.0 - 5.0 / s)) * px)
			draw_texture_rect_region(map_tex, inner, src, Color(0.62, 0.62, 0.66))
			draw_rect(r, UI.LINE, false, 1.5)
	else:
		var pts := PackedVector2Array()
		for p in route:
			pts.append(_map_point(p, r))
		pts.append(pts[0])
		draw_polyline(pts, Color(0, 0, 0, 0.6), 9.0, true)
		draw_polyline(pts, Color(0.86, 0.88, 0.92), 4.0, true)
		# start / finish
		var sdir := (pts[1] - pts[0]).normalized().orthogonal()
		draw_line(pts[0] - sdir * 10.0, pts[0] + sdir * 10.0, UI.TEXT, 4.0, true)
		draw_line(pts[0] - sdir * 10.0 + sdir.orthogonal() * 3.0, pts[0] + sdir * 10.0 + sdir.orthogonal() * 3.0, Color(0, 0, 0, 0.8), 2.0, true)
	var pulse := 0.5 + 0.5 * sin(_t * 6.0)
	if mode == "delivery":
		for i in places.size():
			var pp := _map_point(places[i]["pos"], r)
			if i != target_place and not r.grow(-8.0).has_point(pp):
				continue
			pp = pp.clamp(r.position + Vector2(12, 17), r.end - Vector2(12, 12))  # target sticks to the edge
			if i == target_place:
				draw_circle(pp, 11.0 + pulse * 6.0, Color(UI.ACCENT_HOT, 0.25))
				draw_circle(pp, 8.0, UI.ACCENT_HOT)
			else:
				draw_rect(Rect2(pp - Vector2(5, 5), Vector2(10, 10)), Color(0, 0, 0, 0.7))
				draw_rect(Rect2(pp - Vector2(3.5, 3.5), Vector2(7, 7)), UI.TEXT)
	else:
		# next checkpoint
		var cp := _map_point(next_checkpoint_pos, r)
		draw_circle(cp, 9.0 + pulse * 5.0, Color(UI.ACCENT_HOT, 0.25))
		draw_circle(cp, 6.0, UI.ACCENT_HOT)
	# car
	var c := _map_point(car_pos, r)
	c = c.clamp(r.position + Vector2(10, 14), r.end - Vector2(10, 10))
	draw_set_transform(c, car_heading, Vector2.ONE)
	draw_colored_polygon(PackedVector2Array([Vector2(0, -15), Vector2(10, 11), Vector2(0, 5), Vector2(-10, 11)]), Color(0, 0, 0, 0.7))
	draw_colored_polygon(PackedVector2Array([Vector2(0, -12), Vector2(7.5, 8), Vector2(0, 3.5), Vector2(-7.5, 8)]), UI.ACCENT)
	draw_set_transform(Vector2.ZERO, 0.0, Vector2.ONE)
	var caption := "CHECKPOINT %d / %d" % [checkpoint, checkpoint_count]
	if mode == "delivery":
		caption = d_target
	UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 12, r.end.y - 12), caption, 20, UI.MUTED)


# ----------------------------------------------------------------- gauge ---

func _draw_gauge() -> void:
	var c := Vector2(size.x - MARGIN - 190, size.y - MARGIN - 204)
	var radius := 168.0
	var a0 := deg_to_rad(140.0)
	var a1 := deg_to_rad(400.0)
	# backing
	draw_circle(c + Vector2(4, 7), radius + 22, Color(0, 0, 0, 0.25))
	draw_circle(c, radius + 22, UI.BG)
	draw_arc(c, radius + 22, 0, TAU, 96, UI.LINE, 1.5, true)
	draw_arc(c, radius, a0, a1, 96, Color(1, 1, 1, 0.10), 16.0, true)
	# speed arc
	var k := clampf(_speed_shown / MAX_KMH, 0.0, 1.0)
	if k > 0.004:
		var steps := 48
		for i in steps:
			var f0 := float(i) / steps
			if f0 >= k:
				break
			var f1 := minf(float(i + 1) / steps, k)
			draw_arc(c, radius, lerpf(a0, a1, f0), lerpf(a0, a1, f1) + 0.004, 4, UI.ACCENT_HOT.lerp(UI.ACCENT, f0), 16.0, true)
		var tip := c + Vector2.from_angle(lerpf(a0, a1, k)) * radius
		draw_circle(tip, 11.0, Color(1, 1, 1, 0.95))
	# ticks and numbers
	for i in 17:
		var f := i / 16.0
		var dir := Vector2.from_angle(lerpf(a0, a1, f))
		var major := i % 4 == 0
		draw_line(c + dir * (radius - 14.0), c + dir * (radius - (30.0 if major else 22.0)), Color(1, 1, 1, 0.85 if major else 0.35), 3.0 if major else 2.0, true)
		if major:
			var label := str(int(f * MAX_KMH))
			var tp := c + dir * (radius - 52.0)
			UI.text(self, UI.FONT_HEAD, Vector2(tp.x - 30, tp.y + 8), label, 22, UI.MUTED, HORIZONTAL_ALIGNMENT_CENTER, 60, false)
	# rev arc (inner) with red line
	var rr := radius - 80.0
	draw_arc(c, rr, a0, a1, 64, Color(1, 1, 1, 0.08), 7.0, true)
	draw_arc(c, rr, lerpf(a0, a1, 0.86), a1, 16, Color(UI.BAD, 0.45), 7.0, true)
	var rk := clampf(_rpm_shown, 0.0, 1.0)
	if rk > 0.01:
		var rc := UI.TEXT if rk < 0.86 else UI.BAD
		draw_arc(c, rr, a0, lerpf(a0, a1, rk), 48, rc, 7.0, true)
	# shift lights
	for i in 6:
		var on := rk > 0.55 + i * 0.07
		var lc := UI.GOOD if i < 2 else (UI.ACCENT_HOT if i < 4 else UI.BAD)
		draw_circle(c + Vector2(-50 + i * 20.0, -58), 6.0, lc if on else Color(1, 1, 1, 0.10))
	# speed read-out
	UI.text(self, UI.FONT_DISPLAY, Vector2(c.x - 150, c.y + 38), str(int(round(_speed_shown))), 104, UI.TEXT, HORIZONTAL_ALIGNMENT_CENTER, 300)
	UI.text(self, UI.FONT_HEAD, Vector2(c.x - 150, c.y + 70), "KM/H", 24, UI.MUTED, HORIZONTAL_ALIGNMENT_CENTER, 300, false)
	# gear
	var g := Rect2(c.x - 40, c.y + 92, 74, 70)
	draw_colored_polygon(UI.skew(g), UI.ACCENT if gear != "N" else UI.BG_LIGHT)
	UI.text(self, UI.FONT_DISPLAY, Vector2(g.position.x + 6, g.end.y - 12), gear, 60, UI.TEXT, HORIZONTAL_ALIGNMENT_CENTER, g.size.x)
	# status lamps
	_lamp(Rect2(c.x - 250, c.y + 172, 150, 30), "HANDBRAKE", handbrake, UI.BAD)
	_lamp(Rect2(c.x - 90, c.y + 172, 110, 30), "DRIFT", slide > 0.28, UI.ACCENT_HOT)


func _lamp(r: Rect2, label: String, on: bool, color: Color) -> void:
	draw_colored_polygon(UI.skew(r), color if on else UI.BG)
	UI.text(self, UI.FONT_HEAD, Vector2(r.position.x + 4, r.end.y - 7), label, 21,
			Color(0.07, 0.07, 0.08) if on else Color(1, 1, 1, 0.28), HORIZONTAL_ALIGNMENT_CENTER, r.size.x, false)


# ---------------------------------------------------------- start lights ---

func _draw_lights() -> void:
	if countdown < 0:
		return
	var w := 420.0
	var r := Rect2((size.x - w) * 0.5 - 12, 170, w, 124)
	UI.panel(self, r, Color(0.03, 0.035, 0.045, 0.95), UI.ACCENT, 0.0)
	UI.hatch(self, Rect2(r.position.x + 30, r.end.y - 12, w - 40, 6), Color(1, 1, 1, 0.12), 8.0, 8.0)
	for i in 3:
		var c := Vector2(size.x * 0.5 - 120 + i * 120.0, r.position.y + 58)
		var lit := countdown == 0 or i < 4 - countdown
		var col := UI.GOOD if countdown == 0 else Color(1.0, 0.13, 0.10)
		draw_circle(c, 46.0, Color(0, 0, 0, 0.8))
		draw_arc(c, 46.0, 0, TAU, 48, Color(1, 1, 1, 0.18), 2.0, true)
		if lit:
			draw_circle(c, 60.0, Color(col, 0.16))
			draw_circle(c, 38.0, col)
			draw_circle(c + Vector2(-10, -12), 12.0, Color(1, 1, 1, 0.35))
		else:
			draw_circle(c, 38.0, Color(0.16, 0.05, 0.05))
	if countdown == 0:
		var a := clampf(_go_left / 0.4, 0.0, 1.0)
		UI.text(self, UI.FONT_DISPLAY, Vector2(0, r.end.y + 170), "GO!", 190, Color(UI.GOOD, a), HORIZONTAL_ALIGNMENT_CENTER, size.x)
	else:
		UI.text(self, UI.FONT_DISPLAY, Vector2(0, r.end.y + 170), str(countdown), 190, UI.TEXT, HORIZONTAL_ALIGNMENT_CENTER, size.x)


# ---------------------------------------------------------- announcement ---

func _draw_announcement() -> void:
	if _note_left <= 0.0 or countdown >= 0:
		return
	var a := clampf(_note_left / 0.35, 0.0, 1.0)
	var slide_in := clampf((_note_total - _note_left) / 0.18, 0.0, 1.0)
	var y := size.y * 0.30
	var w := maxf(UI.text_width(UI.FONT_DISPLAY, _note, 120) + 160.0, 520.0)
	var r := Rect2((size.x - w) * 0.5 - 60.0 * (1.0 - slide_in), y - 100, w, 124)
	draw_colored_polygon(UI.skew(r), Color(UI.BG.r, UI.BG.g, UI.BG.b, 0.86 * a))
	draw_colored_polygon(UI.skew(Rect2(r.position, Vector2(12, r.size.y))), Color(_note_color, a))
	draw_colored_polygon(UI.skew(Rect2(r.end.x - 12, r.position.y, 12, r.size.y)), Color(_note_color, a))
	UI.text(self, UI.FONT_DISPLAY, Vector2(r.position.x + 14, y), _note, 120, Color(_note_color, a), HORIZONTAL_ALIGNMENT_CENTER, w)
	if _note_sub != "":
		UI.text(self, UI.FONT_HEAD, Vector2(0, y + 76), _note_sub, 46, Color(UI.TEXT, a), HORIZONTAL_ALIGNMENT_CENTER, size.x)


func _draw_hints() -> void:
	if _hint_left <= 0.0:
		return
	var a := clampf(_hint_left / 1.0, 0.0, 1.0)
	draw_set_transform(Vector2(0, (1.0 - a) * 90.0), 0.0, Vector2.ONE)
	UI.hints(self, Vector2(MARGIN, size.y - MARGIN), [["SPACE", "HANDBRAKE"], ["R", "RESET"], ["C", "CAMERA"], ["ESC", "PAUSE"]])
	draw_set_transform(Vector2.ZERO, 0.0, Vector2.ONE)
