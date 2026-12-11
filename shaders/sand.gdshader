shader_type spatial;
// Dune terrain: one flat grid per world tile, displaced by that tile's heightfield.

#include "res://shaders/coast.gdshaderinc"

uniform sampler2D road_tex : filter_linear, repeat_disable;
uniform sampler2D ripple_normal : hint_normal, filter_linear_mipmap_anisotropic, repeat_enable;
uniform vec3 sand_light : source_color = vec3(0.90, 0.78, 0.57);
uniform vec3 sand_dark : source_color = vec3(0.80, 0.66, 0.45);
uniform vec3 sand_wet : source_color = vec3(0.58, 0.45, 0.30);
uniform vec3 road_tint : source_color = vec3(0.95, 0.86, 0.68);
uniform float ripple_strength = 0.32;

varying vec3 wpos;

float height_at(vec2 xz) {
	return terrain_height(xz);
}

void vertex() {
	vec2 xz = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xz;
	float e = tile_cell;
	VERTEX.y = height_at(xz);
	float hx = height_at(xz + vec2(e, 0.0)) - height_at(xz - vec2(e, 0.0));
	float hz = height_at(xz + vec2(0.0, e)) - height_at(xz - vec2(0.0, e));
	NORMAL = normalize(vec3(-hx, 2.0 * e, -hz));
	TANGENT = normalize(vec3(2.0 * e, hx, 0.0));
	BINORMAL = normalize(vec3(0.0, hz, 2.0 * e));
	wpos = vec3(xz.x, VERTEX.y, xz.y);
}

void fragment() {
	float n_low = texture(noise_tex, wpos.xz / 210.0).r;
	float n_mid = texture(noise_tex, wpos.xz / 31.0).r;
	float n_hi = texture(noise_tex, wpos.xz / 4.0).r;
	vec3 col = mix(sand_dark, sand_light, clamp(n_low * 0.75 + n_mid * 0.35 + n_hi * 0.1 - 0.05, 0.0, 1.0));

	// compacted racing line
	float road = texture(road_tex, huv(wpos.xz)).r;
	road *= smoothstep(0.15, 0.55, n_mid + road * 0.45);
	col = mix(col, road_tint * (0.94 + 0.08 * n_hi), road * 0.5);

	// --- beach: damp band, freshly wetted sheen, submerged sand with caustics
	float damp = 1.0 - smoothstep(0.30, 0.80 + 0.30 * n_mid, wpos.y);
	float lvl = swash_level(wpos.xz, TIME);
	// highest point the water reached in the last few seconds: still glistening
	float recent = max(max(lvl, swash_level(wpos.xz, TIME - 1.0)),
			max(swash_level(wpos.xz, TIME - 2.0), swash_level(wpos.xz, TIME - 3.2) - 0.02));
	float sheen = 1.0 - smoothstep(0.0, 0.07, wpos.y - recent);
	float soaked = max(sheen, 1.0 - smoothstep(0.02, 0.26, wpos.y));
	col = mix(col, sand_wet, damp * 0.7);
	col = mix(col, sand_wet * 0.80, soaked);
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
	ROUGHNESS = mix(0.95, 0.16, sheen);
	ROUGHNESS = mix(ROUGHNESS, 0.45, (1.0 - sheen) * soaked);
	SPECULAR = mix(0.15, 0.7, soaked);

	// wind ripples, elongated across the prevailing wind
	vec2 ruv = mat2(vec2(0.906, 0.423), vec2(-0.423, 0.906)) * wpos.xz;
	NORMAL_MAP = texture(ripple_normal, ruv * vec2(0.14, 0.045)).rgb;
	NORMAL_MAP_DEPTH = ripple_strength * (1.0 - max(damp, soaked)) * (1.0 - road * 0.6);
}
