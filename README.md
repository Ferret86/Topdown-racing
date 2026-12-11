# Topdown Racing (working title)

A top-down desert rally time trial built with **Godot 4.5** (Forward+ renderer, Jolt physics)
and **Blender**. Sand dunes, a turquoise coast, dust plumes and tyre ruts that stay in the sand.

![Beach section](docs/screenshot_beach.png)

## Run

1. Install [Godot 4.5](https://godotengine.org/download) (standard build, no .NET needed).
2. Open `project.godot` in the editor (first start imports the models) and press **F5**.

## Controls

| Action            | Keyboard            | Gamepad        |
|-------------------|---------------------|----------------|
| Throttle / brake  | W / S or Up / Down  | RT / LT        |
| Steer             | A / D or Left/Right | Left stick     |
| Handbrake (drift) | Space               | A              |
| Reset to checkpoint | R                 | Y              |
| Camera mode       | C                   | RB             |
| Pause             | Esc                 | Start          |
| Start / confirm   | Enter               | A              |

## Project layout

| Path | Purpose |
|------|---------|
| `scenes/main.tscn`, `scripts/main.gd` | Game flow: menu, countdown, laps, results, records |
| `scripts/world.gd` | Builds terrain, sea, lighting, props and route markers from `world.json` |
| `scripts/car.gd` | Raycast-suspension arcade car (all tuning values are `@export`ed) |
| `scripts/tire_tracks.gd` | Persistent tyre ruts |
| `scripts/follow_camera.gd`, `scripts/hud.gd` | Camera and UI (all in-game text is in `hud.gd`) |
| `shaders/` | Sand, sea and tyre-rut shaders |
| `assets/models/*.glb` | Models exported from Blender |
| `assets/world/world.json` | Heightfield, race route and prop placement |
| `blender/*.blend` | Editable Blender sources of the models |
| `tools/` | Content pipeline scripts (below) |

## Content pipeline

Everything in `assets/` is generated, so the map and models can be changed and rebuilt:

```sh
# models -> assets/models/*.glb and blender/*.blend
blender --background --python tools/build_assets.py
# (or: pip install bpy && python3 tools/build_assets.py)

# map -> assets/world/world.json  (needs numpy; writes a preview to tools/out/)
python3 tools/build_world.py
```

The models can also be edited by hand in the `.blend` files and re-exported as glTF binary
(`.glb`, +Y up) over the files in `assets/models/`. Note that re-running `build_assets.py`
overwrites both.

## Developer options

```sh
godot -- --autopilot            # the car drives itself around the route
godot -- --shots=/some/dir      # autopilot + timed screenshots, then quit
godot -- --view=x,y,z,tx,ty,tz  # fixed camera at x,y,z looking at tx,ty,tz
```
