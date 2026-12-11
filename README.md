# Topdown Racing (working title)

A top-down desert rally time trial built with **Godot 4.5** (Forward+ renderer, Jolt physics)
and **Blender**. Sand dunes, a turquoise coast, dust plumes and tyre ruts that stay in the sand.

![Beach section](docs/screenshot_beach.png)

## Run

1. Install [Godot 4.5](https://godotengine.org/download) (standard build, no .NET needed).
2. Open `project.godot` in the editor (first start imports the models) and press **F5**.

## Game modes

**Deliveries** – pick up a contract at one of the eleven places on the map, haul it to its
destination and park in the marked zone. Crates are real physics bodies on the load bed:
they stay put if you drive cleanly and fly off in jumps, crashes and hard cornering
(stacked loads of five or six crates pay more and are easier to lose). The payout depends
on the time against par and on how much cargo arrives.

![Delivery mode](docs/screenshot_delivery.png)

**Time trial** – three laps of the Desert Coast route against your own records. No loose
cargo here.

## Controls

| Action            | Keyboard            | Gamepad        |
|-------------------|---------------------|----------------|
| Throttle / brake  | W / S or Up / Down  | RT / LT        |
| Steer             | A / D or Left/Right | Left stick     |
| Handbrake (drift) | Space               | A              |
| Reset to checkpoint | R                 | Y              |
| Camera mode       | C                   | RB             |
| Pause             | Esc                 | Start          |
| Menus             | Up / Down, Enter, Esc | D-pad, A, B  |

## Project layout

| Path | Purpose |
|------|---------|
| `scenes/main.tscn`, `scripts/main.gd` | Game flow: menu, countdown, laps, results, records |
| `scripts/world.gd` | Streams the world: loads the tiles around the car (terrain, sea, props, colliders) and frees the rest |
| `scripts/car.gd` | Raycast-suspension arcade car (all tuning values are `@export`ed) |
| `scripts/tire_tracks.gd` | Persistent tyre ruts |
| `scripts/follow_camera.gd` | Camera |
| `scripts/hud.gd`, `scripts/ui/` | UI: race HUD, menus, shared style (`ui_style.gd` holds colours and fonts; all in-game text is in `scripts/ui/`) |
| `assets/fonts/` | Barlow Condensed (SIL Open Font License, see `OFL.txt`) |
| `shaders/` | Sand, sea and tyre-rut shaders |
| `assets/models/*.glb` | Models exported from Blender |
| `assets/world/world.json` | Global world data: race route, roads, places, power line |
| `assets/world/tiles.bin` | Tile pack: heights, road mask and props of every 256 m tile |
| `assets/world/overview.png` | Top-down map of the whole world (minimap) |
| `blender/*.blend` | Editable Blender sources of the models |
| `tools/` | Content pipeline scripts (below) |

## Content pipeline

Everything in `assets/` is generated, so the map and models can be changed and rebuilt:

```sh
# models -> assets/models/*.glb and blender/*.blend
blender --background --python tools/build_assets.py
# (or: pip install bpy && python3 tools/build_assets.py)

# world -> assets/world/{world.json,tiles.bin,overview.png}  (needs numpy and Pillow)
python3 tools/build_world.py
```

The models can also be edited by hand in the `.blend` files and re-exported as glTF binary
(`.glb`, +Y up) over the files in `assets/models/`. Note that re-running `build_assets.py`
overwrites both.

## The world

The world is 4 x 4 km for now and built to grow: it is cut into 256 m tiles and only the
tiles within about 250 m of the car are loaded (8-12 at a time), decoded on worker threads.
Memory and frame cost therefore stay the same however large the map becomes.

![World map](assets/world/overview.png)

- `tools/build_world.py` evaluates terrain, roads and props tile by tile from functions of
  (x, z); change `TILES_X` / `TILES_Z` to resize the world. 4 x 4 km takes about 10 s to
  build and 5 MB on disk, so 20 x 20 km is roughly 4 minutes and 130 MB.
- New regions are added as terrain functions in the generator plus their own ground shader
  and props in `scripts/world.gd`.
- When exporting the game, add `*.bin` to the export preset's non-resource include filter,
  otherwise `tiles.bin` is left out of the build.

## Developer options

```sh
godot -- --autopilot            # the car drives itself around the route
godot -- --shots=/some/dir      # autopilot + timed screenshots, then quit
godot -- --shot-times=2,9       # with --shots: seconds at which pictures are taken
godot -- --delivery-test[=speed] # autopilot hauls contracts (m/s, default 17), logs results
godot -- --view=x,y,z,tx,ty,tz  # fixed camera at x,y,z looking at tx,ty,tz
godot -- --ui=finish            # preview a UI screen: pause | finish | controls
```
