shader_type spatial;
// Modelled rock formations (arches, caves, overhangs, stacks). They are meant to be
// indistinguishable from the terrain they stand in: the same stone and relief, and where
// they touch the ground they take on its turf, its bare rock and a contact shadow.

#include "res://shaders/coast.gdshaderinc"
#include "res://shaders/rock.gdshaderinc"

uniform float relief_strength = 0.45;
uniform float turf_cap = 1.0;         // 0 for loose boulders: nothing grows on top of them  // 0 for loose boulders, which are too coarse to deform

varying vec3 wpos;
varying float up;

void vertex() {
	vec3 p = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
	vec3 n = normalize(MODEL_NORMAL_MATRIX * NORMAL);
	// the same relief as the terrain cliffs, fading out on flat tops
	float scale = length(MODEL_MATRIX[0].xyz);
	float face = 1.0 - smoothstep(0.55, 0.9, n.y);
	VERTEX += NORMAL * rock_relief(p) * relief_strength * face / scale;
	wpos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
	up = n.y;
}

void fragment() {
	float n_low = texture(noise_tex, wpos.xz / 210.0).r;
	float n_mid = texture(noise_tex, wpos.xz / 31.0).r;
	float n_hi = texture(noise_tex, wpos.xz / 4.0).r;
	vec3 facet = normalize(cross(dFdy(VERTEX), dFdx(VERTEX)));
	float facet_up = (INV_VIEW_MATRIX * vec4(facet, 0.0)).y;
	vec3 col = rock_albedo(wpos, facet_up, n_low, n_mid, n_hi);

	// the ground this rock stands in
	vec2 uv = huv(wpos.xz);
	float known = step(0.0, min(min(uv.x, uv.y), 1.0 - max(uv.x, uv.y)));
	float ground = terrain_height(wpos.xz);
	float above = wpos.y - ground;
	float e = tile_cell;
	float gx = terrain_height(wpos.xz + vec2(e, 0.0)) - terrain_height(wpos.xz - vec2(e, 0.0));
	float gz = terrain_height(wpos.xz + vec2(0.0, e)) - terrain_height(wpos.xz - vec2(0.0, e));
	float ground_up = normalize(vec3(-gx, 2.0 * e, -gz)).y;
	float outcrop = texture(mask_tex, uv).b;
	float turf_below = smoothstep(0.80, 0.90, ground_up) * smoothstep(2.4, 3.4, ground)
			* (1.0 - smoothstep(0.36, 0.60, outcrop + (n_hi - 0.5) * 0.65 + (n_mid - 0.5) * 0.7));
	float contact = known * (1.0 - smoothstep(0.0, 1.8 + 1.4 * n_hi, above));

	// heath settles on anything flat enough, well above the spray ...
	vec3 heath = heath_albedo(wpos, n_low, n_mid, n_hi);
	float grass = smoothstep(0.80, 0.90, up + (n_hi - 0.5) * 0.08) * smoothstep(5.0, 8.0, wpos.y + n_mid * 2.0) * turf_cap;
	// ... and the turf of the ground creeps a little way up the rock
	grass = max(grass, contact * turf_below * smoothstep(0.25, 0.6, up + n_mid * 0.3));
	col = mix(col, heath, grass);
	// wet at the waterline, exactly like the terrain rock next to it
	float wet = 1.0 - smoothstep(0.02, 0.5, wpos.y);
	col = wet_rock(col, wpos.y, n_mid);
	// a faint crease where rock meets ground
	col *= mix(1.0, 0.88, known * (1.0 - smoothstep(0.0, 0.9, above)) * (1.0 - grass));
	// COLOR.r was baked in Blender: daylight reaching the rock (caves, undersides)
	col *= mix(0.10, 1.0, COLOR.r);

	ALBEDO = col;
	ROUGHNESS = mix(0.95, 0.45, wet);
	SPECULAR = mix(0.15, 0.7, wet);
	NORMAL = normalize(mix(NORMAL, facet, ROCK_FACETING * (1.0 - grass)));
}
