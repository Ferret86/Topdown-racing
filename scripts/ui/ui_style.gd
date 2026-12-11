extends RefCounted
## Shared look of the UI: colours, fonts and drawing helpers.
## World-neutral motorsport style: dark slanted panels, one hot accent colour.

const FONT_DISPLAY: Font = preload("res://assets/fonts/BarlowCondensed-BoldItalic.ttf")
const FONT_HEAD: Font = preload("res://assets/fonts/BarlowCondensed-SemiBoldItalic.ttf")
const FONT_BODY: Font = preload("res://assets/fonts/BarlowCondensed-Medium.ttf")

const BG := Color(0.050, 0.056, 0.072, 0.88)
const BG_LIGHT := Color(0.13, 0.145, 0.175, 0.92)
const LINE := Color(1, 1, 1, 0.10)
const ACCENT := Color(1.0, 0.31, 0.16)
const ACCENT_HOT := Color(1.0, 0.72, 0.10)
const TEXT := Color(0.97, 0.97, 0.98)
const MUTED := Color(0.60, 0.65, 0.72)
const GOOD := Color(0.24, 0.87, 0.52)
const BAD := Color(1.0, 0.27, 0.34)
const RECORD := Color(0.74, 0.45, 1.0)
const SKEW := 0.22  ## horizontal lean per unit of height


## Parallelogram leaning right.
static func skew(rect: Rect2, lean := SKEW) -> PackedVector2Array:
	var s := rect.size.y * lean
	return PackedVector2Array([
		Vector2(rect.position.x + s, rect.position.y),
		Vector2(rect.end.x + s, rect.position.y),
		Vector2(rect.end.x, rect.end.y),
		Vector2(rect.position.x, rect.end.y)])


static func panel(ci: CanvasItem, rect: Rect2, color := BG, accent_color := ACCENT, accent_width := 7.0) -> void:
	# soft drop shadow
	ci.draw_colored_polygon(skew(Rect2(rect.position + Vector2(5, 7), rect.size)), Color(0, 0, 0, 0.28))
	ci.draw_colored_polygon(skew(rect), color)
	# top sheen
	var sheen := skew(Rect2(rect.position, Vector2(rect.size.x, minf(rect.size.y * 0.5, 44.0))))
	ci.draw_polygon(sheen, PackedColorArray([Color(1, 1, 1, 0.07), Color(1, 1, 1, 0.07), Color(1, 1, 1, 0.0), Color(1, 1, 1, 0.0)]))
	var pts := skew(rect)
	ci.draw_polyline(PackedVector2Array([pts[0], pts[1]]), Color(1, 1, 1, 0.22), 1.5, true)
	ci.draw_polyline(PackedVector2Array([pts[1], pts[2], pts[3]]), LINE, 1.5, true)
	if accent_width > 0.0:
		ci.draw_colored_polygon(skew(Rect2(rect.position, Vector2(accent_width, rect.size.y))), accent_color)


## Diagonal "speed stripes".
static func hatch(ci: CanvasItem, rect: Rect2, color: Color, stripe := 10.0, gap := 10.0) -> void:
	var x := rect.position.x
	while x + stripe <= rect.end.x:
		ci.draw_colored_polygon(skew(Rect2(x, rect.position.y, stripe, rect.size.y), 0.9), color)
		x += stripe + gap


static func checker(ci: CanvasItem, rect: Rect2, cell: float, a := Color(1, 1, 1, 0.9), b := Color(0, 0, 0, 0.55)) -> void:
	var rows := int(rect.size.y / cell)
	var cols := int(rect.size.x / cell)
	for r in rows:
		for c in cols:
			var lean := (rows - r - 1) * cell * SKEW
			ci.draw_colored_polygon(skew(Rect2(rect.position.x + c * cell + lean, rect.position.y + r * cell, cell, cell)),
					a if (r + c) % 2 == 0 else b)


static func text(ci: CanvasItem, font: Font, pos: Vector2, s: String, font_size: int, color := TEXT,
		align := HORIZONTAL_ALIGNMENT_LEFT, width := -1.0, shadow := true) -> void:
	if shadow:
		ci.draw_string(font, pos + Vector2(2, 3), s, align, width, font_size, Color(0, 0, 0, 0.55 * color.a))
	ci.draw_string(font, pos, s, align, width, font_size, color)


static func text_width(font: Font, s: String, font_size: int) -> float:
	return font.get_string_size(s, HORIZONTAL_ALIGNMENT_LEFT, -1, font_size).x


## Small key / button cap with a label; returns the x just after it.
static func keycap(ci: CanvasItem, pos: Vector2, label: String, font_size := 22) -> float:
	var w := maxf(text_width(FONT_HEAD, label, font_size) + 20.0, font_size + 16.0)
	var h := font_size + 12.0
	var r := Rect2(pos.x, pos.y - h + 8.0, w, h)
	ci.draw_colored_polygon(skew(Rect2(r.position + Vector2(0, 3), r.size), 0.12), Color(0, 0, 0, 0.5))
	ci.draw_colored_polygon(skew(r, 0.12), Color(0.92, 0.93, 0.95))
	ci.draw_string(FONT_HEAD, Vector2(r.position.x + h * 0.06, pos.y), label, HORIZONTAL_ALIGNMENT_CENTER, w, font_size, Color(0.08, 0.09, 0.11))
	return pos.x + w + 8.0


## Row of "KEY label" hints; returns the end x.
static func hints(ci: CanvasItem, pos: Vector2, pairs: Array, font_size := 22) -> float:
	var x := pos.x
	for pair in pairs:
		x = keycap(ci, Vector2(x, pos.y), pair[0], font_size)
		text(ci, FONT_HEAD, Vector2(x + 2.0, pos.y), pair[1], font_size, MUTED)
		x += text_width(FONT_HEAD, pair[1], font_size) + 30.0
	return x


static func format_time(t: float) -> String:
	if t <= 0.0 or t == INF:
		return "NO TIME"
	var ms := int(round(t * 1000.0))
	return "%d:%02d.%03d" % [ms / 60000, (ms / 1000) % 60, ms % 1000]


static func format_delta(d: float) -> String:
	return ("+" if d >= 0.0 else "-") + "%.3f" % absf(d)
