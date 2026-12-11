extends CanvasLayer
## UI root: owns the in-race HUD and the menu screens and relays menu choices.
## All player-facing text lives in scripts/ui/ (English for now).

signal start_requested
signal delivery_requested
signal resume_requested
signal restart_requested
signal menu_requested
signal quit_requested

const UI := preload("res://scripts/ui/ui_style.gd")
const RaceHud := preload("res://scripts/ui/race_hud.gd")
const MenuScreen := preload("res://scripts/ui/menu_screen.gd")

var race: Control
var menu: Control


func _ready() -> void:
	process_mode = Node.PROCESS_MODE_ALWAYS
	race = RaceHud.new()
	race.name = "RaceHud"
	add_child(race)
	menu = MenuScreen.new()
	menu.name = "Menu"
	add_child(menu)
	menu.action.connect(_on_action)


func _on_action(id: String) -> void:
	match id:
		"start":
			start_requested.emit()
		"delivery":
			delivery_requested.emit()
		"resume":
			resume_requested.emit()
		"restart":
			restart_requested.emit()
		"menu":
			menu_requested.emit()
		"quit":
			quit_requested.emit()


func show_main_menu(info: Dictionary) -> void:
	race.visible = false
	menu.info = info
	menu.open("main")


func show_race() -> void:
	menu.close()
	race.visible = true
	race.reset_hints()


func show_pause(paused: bool, delivery := false) -> void:
	race.visible = not paused
	if paused:
		menu.open("pause_delivery" if delivery else "pause")
	else:
		menu.close()


func show_finish(result: Dictionary) -> void:
	race.visible = false
	menu.result = result
	menu.open("finish")


## Esc while a sub-menu is open: true if handled here.
func handle_back() -> bool:
	return menu.visible and menu.back()
