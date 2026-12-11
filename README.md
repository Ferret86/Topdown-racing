# Topdown Racing (working title)

A top-down desert rally time trial built with **Godot 4.5** (Forward+ renderer, Jolt physics)
and **Blender**. Sand dunes, a turquoise coast, dust plumes and tyre ruts that stay in the sand.

![Beach section](docs/screenshot_beach.png)

## Run

1. Install [Godot 4.5](https://godotengine.org/download) (standard build, no .NET needed).
2. Open `project.godot` in the editor (first start imports the models) and press **F5**.

## Game modes

**Deliveries** – pick up a contract at one of the fifteen places on the map, haul it to its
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

# world -> assets/world/{world.json,tiles*.bin,overview.png}, docs/island_map.png  (needs numpy and Pillow)
python3 tools/build_world.py
```

The models can also be edited by hand in the `.blend` files and re-exported as glTF binary
(`.glb`, +Y up) over the files in `assets/models/`. Note that re-running `build_assets.py`
overwrites both.

## The world

The world is one island of about 28 x 21 km in a 32.8 x 24.6 km sea. It is cut into 256 m
tiles and only the tiles within about 250 m of the car are loaded (8-12 at a time), decoded
on worker threads. Memory and frame cost therefore stay the same however large the map is.
The game's origin is the middle of the island, so no point is further than about 16 km from
it and float precision stays in the millimetre range.

![Island map](docs/island_map.png)

Only the north coast (Desert Coast, Rock Coast) is built out so far. The rest of the island
is a coarse layout to plan with: terrain, ground cover (meadow, forest floor, snow, volcanic
ash), levelled building land for the planned settlements (`SITE_DEFS`, shown on the map),
and 113 km of trunk roads. Apart from Dusty Creek there are no buildings, forests or
mountain passes yet.

**Dusty Creek**, the Texan prairie town in the dry west where the career starts, is the
first settlement that is built: about 320 homes, 80 businesses and some 5000 placed
objects on 26 streets.

- The highway from Salt Flats Station to the west coast is its Main Street. Downtown,
  storefronts stand wall to wall along it and round the courthouse square (saloon, bank,
  hotel, cinema, cafe, barber, sheriff, fire station, empty shops ...); further out come
  motel, gas station, garage, feed store, diner, grain elevator and cotton gin.
- School with a football field, church with a cemetery, water tower, rodeo ground, salvage
  yard, the Miller ranch, cattle pastures, an oil lease and a trailer park lie around it.
- Homes stand on parcels cut along the streets one by one: frontage 10 to 60 m, depth 20
  to 80 m, both sides of different length, so no two lots are alike and on curved streets
  they turn into wedges. Each lot gets a house that fits (21 types from shotgun shack to
  brick ranch house), its own ground (lawn, bare earth or prairie), a drive with a
  vehicle, perhaps a fence (picket, chain link, boards, pipe, barbed wire) and yard
  clutter: sheds, propane tanks, washing lines, pools, wrecks, boats, dog houses.
- Eight lots take deliveries. Contracts go to places within 7 km of the pickup.

The models are in `assets/models/town.glb` (`build_town()` in `tools/build_assets.py`,
about 150 of them; `town_p_*` are small props without a collider). Streets, special sites
and the parcel generator are in `_layout_dusty_creek()` in the world generator; it also
paints lawns, yards and car parks into the ground masks. The game draws each model once
per tile as a MultiMesh (`_spawn_buildings()` in `scripts/world.gd`).

![Dusty Creek](docs/screenshot_dusty_creek.png)
![Main Street](docs/screenshot_dusty_creek_main.png)
![Homes](docs/screenshot_dusty_creek_homes.png)
![Miller Ranch](docs/screenshot_dusty_creek_ranch.png)

- `tools/build_world.py` evaluates terrain, roads and props tile by tile from functions of
  (x, z), on all CPU cores; the full island takes about five minutes. `ONLY="x,z,radius"`
  (game coordinates) rebuilds just the tiles around a point. Output is
  `tiles.bin` (index) plus `tiles_00.bin`, `tiles_01.bin` ... (75 MB in parts of at most
  48 MB, so they stay below the file size limits of git hosting).
- The generator works in the coordinates of the north coast (race track at 0/0) and shifts
  everything by `OX`/`OZ` when writing. Use `G(x, z)` to place things by game coordinates.
- Regions: **Desert Coast** in the west, **Rock Coast** (cliffs, sea stacks, heavy surf) in
  the east. A region is a weight function plus a terrain function in the generator; the
  weight is stored in every tile's ground mask, and the ground and sea shaders blend by it.
  The desert turns into heath over about a kilometre.

![Rock coast](docs/screenshot_rock_coast.png)

- Arches and stacks cannot exist in a heightfield. They are sculpted in Blender
  (`build_cliffs()` in `tools/build_assets.py`: a solid defined by blobs of rock minus
  hollows, meshed and reduced to low poly) and placed by the world generator in the order
  a coast really falls apart: an arch through the tip of a headland, a stack beyond it, a
  worn-down stump beyond that. Arches are only built on headlands pointing east or west,
  where the camera can see through them.
- Terrain cliffs, formations and loose boulders all use the same stone
  (`shaders/rock.gdshaderinc`: bedding, joints, wetness at the waterline, heath on flat
  tops). Fog, sky and sunlight shift from the hazy desert to clear sea air along the way
  (`_update_mood` in `scripts/world.gd`).

![Sea arch](docs/screenshot_rock_arch.png)
- When exporting the game, add `*.bin` to the export preset's non-resource include filter,
  otherwise `tiles.bin` is left out of the build.

## Developer options

```sh
godot -- --autopilot            # the car drives itself around the route
godot -- --shots=/some/dir      # autopilot + timed screenshots, then quit
godot -- --shot-times=2,9       # with --shots: seconds at which pictures are taken
godot -- --delivery-test[=speed] # autopilot hauls contracts (m/s, default 17), logs results
godot -- --start-place=12       # deliveries begin at this place (index in world.json)
godot -- --no-ui                # hide all UI, for clean pictures
godot -- --view=x,y,z,tx,ty,tz  # fixed camera at x,y,z looking at tx,ty,tz
godot -- --ui=finish            # preview a UI screen: pause | finish | controls
```
