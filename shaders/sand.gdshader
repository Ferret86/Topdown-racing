shader_type spatial;
// Ground of every region: one flat grid per world tile, displaced by that tile's heightfield.
// Regions blend through the tile's ground mask, so borders can be a kilometre wide.

#include "res://shaders/coast.gdshaderinc"
#include "res://shaders/rock.gdshaderinc"

uniform sampler2D ripple_normal : hint_normal, filter_linear_mipmap_anisotropic, repeat_enable;
uniform vec3 sand_light : source_color = vec3(0.90, 0.78, 0.57);
uniform vec3 sand_dark : source_color = vec3(0.80, 0.66, 0.45);
uniform vec3 sand_wet : source_color = vec3(0.58, 0.45, 0.30);
uniform vec3 road_tint : source_color = vec3(0.95, 0.86, 0.68);
uniform float ripple_strength = 0.32;
uniform vec3 track_dirt : source_color = vec3(0.56, 0.47, 0.34);
// per-tile ground cover of the island: R = grass, G = forest, B = snow, A = volcanic ash
uniform sampler2D biome_tex : filter_linear, repeat_disable;
uniform vec3 grass_a : source_color = vec3(0.36, 0.45, 0.14);
uniform vec3 grass_b : source_color = vec3(0.54, 0.54, 0.22);
uniform vec3 forest_floor : source_color = vec3(0.21, 0.29, 0.11);
uniform vec3 snow_col : source_color = vec3(0.90, 0.93, 0.97);
uniform vec3 ash_col : source_color = vec3(0.15, 0.14, 0.14);
uniform vec3 asphalt_col : source_color = vec3(0.21, 0.21, 0.22);
uniform vec3 prairie_earth : source_color = vec3(0.60, 0.38, 0.24);
uniform vec3 prairie_grass : source_color = vec3(0.74, 0.64, 0.36);
uniform vec3 prairie_sage : source_color = vec3(0.40, 0.42, 0.28);
uniform vec3 prairie_caliche : source_color = vec3(0.80, 0.71, 0.56);

varying vec3 wpos;
varying float up;  // 1 on flat ground, towards 0 on cliff faces

float height_at(vec2 xz) {
	return terrain_height(xz);
}

void vertex() {
	vec2 xz = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xz;
	float e = tile_cell;
	float h = height_at(xz);
	float hx = height_at(xz + vec2(e, 0.0)) - height_at(xz - vec2(e, 0.0));
	float hz = height_at(xz + vec2(0.0, e)) - height_at(xz - vec2(0.0, e));
	vec3 n = normalize(vec3(-hx, 2.0 * e, -hz));
	NORMAL = n;
	TANGENT = normalize(vec3(2.0 * e, hx, 0.0));
	BINORMAL = normalize(vec3(0.0, hz, 2.0 * e));
	up = n.y;

	// Rock faces: push the surface in and out along its normal with noise, so cliffs get
	// bulges, hollows and broken edges the heightfield alone cannot hold. Driving surfaces
	// are flat enough to be left alone, so the collider still matches.
	vec3 p = vec3(xz.x, h, xz.y);
	float rk = textureLod(mask_tex, huv(xz), 0.0).g;
	float face = (1.0 - smoothstep(0.50, 0.84, n.y)) * smoothstep(0.05, 0.30, rk);
	if (face > 0.0) {
		p += n * rock_relief(p) * face;
	}
	VERTEX += p - vec3(xz.x, VERTEX.y, xz.y);
	wpos = p;
}

void fragment() {
	float n_low = texture(noise_tex, wpos.xz / 210.0).r;
	float n_mid = texture(noise_tex, wpos.xz / 31.0).r;
	float n_hi = texture(noise_tex, wpos.xz / 4.0).r;
	vec3 col = mix(sand_dark, sand_light, clamp(n_low * 0.75 + n_mid * 0.35 + n_hi * 0.1 - 0.05, 0.0, 1.0));

	// compacted racing line
	vec4 mask = texture(mask_tex, huv(wpos.xz));
	vec4 cover = texture(biome_tex, huv(wpos.xz));
	float road = mask.r * smoothstep(0.15, 0.55, n_mid + mask.r * 0.45);
	col = mix(col, road_tint * (0.94 + 0.08 * n_hi), road * 0.5);

	// --- rock coast: heath on the flats, layered rock wherever the ground is steep.
	// Vegetation creeps into the sand in patches long before the cliffs start.
	float rocky = smoothstep(0.22, 0.78, mask.g + (n_mid - 0.5) * 0.42 + (n_low - 0.5) * 0.5);
	vec3 heath = heath_albedo(wpos, n_low, n_mid, n_hi);
	heath = mix(heath, track_dirt * (0.92 + 0.12 * n_hi), road * 0.85);
	// Rock is drawn with hard facets: the true face normal of each triangle replaces the
	// smooth terrain normal, so cliffs read as broken stone instead of soft hills.
	vec3 facet = normalize(cross(dFdy(VERTEX), dFdx(VERTEX)));
	float facet_up = (INV_VIEW_MATRIX * vec4(facet, 0.0)).y;
	float steep = 1.0 - smoothstep(0.80, 0.88, mix(up, facet_up, 0.35 * mask.g) + (n_hi - 0.5) * 0.08);
	// bare, wave-washed rock along the shore
	steep = max(steep, mask.g * (1.0 - smoothstep(0.9, 2.4, wpos.y + n_mid * 1.0)));
	// outcrops: bare rock breaking through the turf around the big formations
	float outcrop = smoothstep(0.36, 0.60, mask.b + (n_hi - 0.5) * 0.65 + (n_mid - 0.5) * 0.7);
	steep = max(steep, outcrop);

	vec3 rock = rock_albedo(wpos, facet_up, n_low, n_mid, n_hi);
	vec3 coast_col = mix(heath, rock, steep);
	col = mix(col, coast_col, max(rocky, steep * smoothstep(0.05, 0.3, mask.g)));
	float bare = max(rocky, steep * mask.g);
	float stone = steep * smoothstep(0.05, 0.3, mask.g);

	// --- prairie of the dry west (mask.b away from the rock coast): red earth, bleached
	// grass in tufts and drifts, grey sage here and there, pale caliche on the dirt roads
	float prairie = mask.b * (1.0 - smoothstep(0.0, 0.04, mask.g));
	vec3 earth = mix(prairie_earth, prairie_earth * vec3(1.12, 1.05, 0.95), n_low) * (0.88 + 0.2 * n_hi);
	float tuft = smoothstep(0.44, 0.70, texture(noise_tex, wpos.xz / 3.3).r) * smoothstep(0.25, 0.6, n_mid + (n_low - 0.5) * 0.7);
	earth = mix(earth, prairie_grass * (0.88 + 0.2 * n_hi), max(0.7 * tuft, 0.5 * smoothstep(0.40, 0.75, n_low * 0.6 + n_mid * 0.5)));
	earth = mix(earth, prairie_sage, 0.55 * smoothstep(0.66, 0.74, texture(noise_tex, wpos.zx / 9.0 + vec2(0.4, 0.1)).r));
	earth = mix(earth, prairie_caliche * (0.92 + 0.12 * n_hi), min(road * 1.2, 1.0));
	col = mix(col, earth, smoothstep(0.2, 0.8, prairie + (n_mid - 0.5) * 0.4));

	// --- the rest of the island, so far only as ground cover: meadows, forest floor, ash
	// fields, snow, and bare rock wherever the mountains get steep
	float patchy = (n_mid - 0.5) * 0.5 + (n_hi - 0.5) * 0.25;
	vec3 turf = mix(grass_a, grass_b, clamp(n_low * 0.8 + n_mid * 0.5 - 0.15, 0.0, 1.0)) * (0.9 + 0.2 * n_hi);
	turf = mix(turf, forest_floor * (0.85 + 0.3 * n_mid), smoothstep(0.3, 0.7, cover.g + patchy));
	turf = mix(turf, track_dirt * vec3(0.95, 0.84, 0.72) * (0.80 + 0.14 * n_hi), min(road * 1.15, 1.0));   // trodden earth
	col = mix(col, turf, smoothstep(0.25, 0.75, cover.r + patchy));
	float ash = smoothstep(0.2, 0.8, cover.a + patchy);
	col = mix(col, ash_col * (0.8 + 0.5 * n_mid), ash * (1.0 - 0.5 * road));
	float wild = clamp(cover.r + cover.b + cover.a + smoothstep(60.0, 140.0, wpos.y), 0.0, 1.0) * (1.0 - rocky);
	float crag = (1.0 - smoothstep(0.62, 0.80, up + (n_hi - 0.5) * 0.10)) * wild;
	col = mix(col, rock * mix(1.0, 0.5, ash), crag);
	// snow lies on anything that is not too steep
	col = mix(col, snow_col * (0.93 + 0.1 * n_mid), smoothstep(0.3, 0.7, cover.b + patchy) * smoothstep(0.45, 0.70, up));
	// town streets: mask.a is a distance field with the edge of the asphalt at 0.5. Worn
	// asphalt with patches and cracks, a dusty verge on both sides
	float street = mask.a + (n_hi - 0.5) * 0.035;
	float verge = smoothstep(0.24, 0.47, street + (n_mid - 0.5) * 0.12);
	col = mix(col, track_dirt * (0.95 + 0.15 * n_hi), verge * 0.8);
	float tarmac = smoothstep(0.49, 0.52, street);
	vec3 tar = asphalt_col * (0.82 + 0.30 * n_mid + 0.12 * n_hi);
	tar = mix(tar, asphalt_col * 0.72, smoothstep(0.62, 0.70, texture(noise_tex, wpos.xz / 17.0 + vec2(0.3, 0.7)).r));   // repairs
	tar *= mix(0.72, 1.0, smoothstep(0.02, 0.10, texture(crack_tex, wpos.xz / 7.0).r));
	tar = mix(tar, track_dirt, 0.25 * smoothstep(0.55, 0.8, n_low));     // dust blown over the road
	col = mix(col, tar, tarmac);
	stone = max(stone, crag);
	bare = max(bare, max(crag, max(tarmac, cover.b)));
	NORMAL = normalize(mix(NORMAL, facet, stone * ROCK_FACETING));

	// --- beach: damp band, freshly wetted sheen, submerged sand with caustics
	float damp = 1.0 - smoothstep(0.30, 0.80 + 0.30 * n_mid, wpos.y);
	float lvl = swash_level(wpos.xz, TIME);
	// highest point the water reached in the last few seconds: still glistening
	float recent = max(max(lvl, swash_level(wpos.xz, TIME - 1.0)),
			max(swash_level(wpos.xz, TIME - 2.0), swash_level(wpos.xz, TIME - 3.2) - 0.02));
	float sheen = 1.0 - smoothstep(0.0, 0.07, wpos.y - recent);
	float soaked = max(sheen, 1.0 - smoothstep(0.02, 0.26, wpos.y));
	vec3 wet_col = mix(sand_wet, col * 0.55, bare);
	col = mix(col, wet_col, damp * 0.7);
	col = mix(col, wet_col * 0.80, soaked);
	// foam residue left at the top of each run-up
	float residue = (1.0 - smoothstep(0.0, 0.035, abs(wpos.y - recent - 0.01))) * smoothstep(0.45, 0.7, n_hi);
	col = mix(col, vec3(0.93, 0.90, 0.84), residue * 0.35 * (1.0 - smoothstep(0.0, 0.03, lvl - wpos.y)));

	float under = MEAN_SEA_LEVEL - wpos.y;
	float c1 = texture(noise_tex, wpos.xz / 6.5 + TIME * vec2(0.035, 0.02)).r;
	float c2 = texture(noise_tex, wpos.zx / 8.5 - TIME * vec2(0.025, 0.033)).r;
	float caustic = pow(clamp(1.0 - abs(c1 - c2) * 5.0, 0.0, 1.0), 5.0);
	col += vec3(0.50, 0.46, 0.34) * caustic * smoothstep(0.05, 0.5, under) * exp(-max(under, 0.0) * 0.35);
	// sand ripples on the sea bed
	float bed = smoothstep(0.1, 0.8, under);
	col *= 1.0 - 0.10 * bed * sin(wpos.z * 2.2 + wpos.x * 0.6 + n_mid * 9.0);

	ALBEDO = col;
	ROUGHNESS = mix(0.95, mix(0.16, 0.35, stone), sheen);
	ROUGHNESS = mix(ROUGHNESS, 0.45, (1.0 - sheen) * soaked);
	SPECULAR = mix(0.15, 0.7, soaked);

	// wind ripples, elongated across the prevailing wind
	vec2 ruv = mat2(vec2(0.906, 0.423), vec2(-0.423, 0.906)) * wpos.xz;
	NORMAL_MAP = texture(ripple_normal, ruv * vec2(0.14, 0.045)).rgb;
	NORMAL_MAP_DEPTH = ripple_strength * (1.0 - max(damp, soaked)) * (1.0 - road * 0.6) * (1.0 - 0.55 * bare) * (1.0 - stone) * (1.0 - smoothstep(0.2, 0.45, mask.a)) * (1.0 - 0.75 * prairie);
}
