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
uniform vec3 heath_a : source_color = vec3(0.36, 0.42, 0.20);
uniform vec3 heath_b : source_color = vec3(0.52, 0.50, 0.27);
uniform vec3 track_dirt : source_color = vec3(0.56, 0.47, 0.34);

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
		float big = textureLod(noise_tex, vec2(p.x + p.z * 0.6, p.y * 1.4) / 26.0, 0.0).r - 0.5;
		float mid = textureLod(noise_tex, vec2(p.x * 0.7 - p.z, p.y * 1.9) / 8.0, 0.0).r - 0.5;
		float fine = textureLod(noise_tex, vec2(p.z * 1.3 + p.x * 0.4, p.y * 2.3) / 2.6, 0.0).r - 0.5;
		// ridged, so the rock breaks into ribs and clefts rather than soft waves
		float d = (0.5 - abs(big)) * 4.2 + (0.5 - abs(mid)) * 1.7 + fine * 0.7 - 2.0;
		p += n * d * face;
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
	vec2 mask = texture(mask_tex, huv(wpos.xz)).rg;
	float road = mask.r * smoothstep(0.15, 0.55, n_mid + mask.r * 0.45);
	col = mix(col, road_tint * (0.94 + 0.08 * n_hi), road * 0.5);

	// --- rock coast: heath on the flats, layered rock wherever the ground is steep.
	// Vegetation creeps into the sand in patches long before the cliffs start.
	float rocky = smoothstep(0.22, 0.78, mask.g + (n_mid - 0.5) * 0.42 + (n_low - 0.5) * 0.5);
	vec3 heath = mix(heath_a, heath_b, clamp(n_low * 0.9 + n_hi * 0.5 - 0.2, 0.0, 1.0));
	heath *= 0.88 + 0.24 * n_mid;
	heath = mix(heath, track_dirt * (0.92 + 0.12 * n_hi), road * 0.85);
	// Rock is drawn with hard facets: the true face normal of each triangle replaces the
	// smooth terrain normal, so cliffs read as broken stone instead of soft hills.
	vec3 facet = normalize(cross(dFdy(VERTEX), dFdx(VERTEX)));
	float facet_up = (INV_VIEW_MATRIX * vec4(facet, 0.0)).y;
	float steep = 1.0 - smoothstep(0.80, 0.88, mix(up, facet_up, 0.35 * mask.g) + (n_hi - 0.5) * 0.08);
	// bare, wave-washed rock along the shore
	steep = max(steep, mask.g * (1.0 - smoothstep(0.9, 2.4, wpos.y + n_mid * 1.0)));

	vec3 rock = rock_albedo(wpos, facet_up, n_low, n_mid, n_hi);
	vec3 coast_col = mix(heath, rock, steep);
	col = mix(col, coast_col, max(rocky, steep * smoothstep(0.05, 0.3, mask.g)));
	float bare = max(rocky, steep * mask.g);
	float stone = steep * smoothstep(0.05, 0.3, mask.g);
	NORMAL = normalize(mix(NORMAL, facet, stone * 0.6));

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
	NORMAL_MAP_DEPTH = ripple_strength * (1.0 - max(damp, soaked)) * (1.0 - road * 0.6) * (1.0 - 0.55 * bare) * (1.0 - stone);
}
