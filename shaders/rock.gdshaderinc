// Rock of the cliff coast, shared by the terrain and the modelled formations so that
// both are cut from the same stone. Expects `noise_tex` to be declared by the includer.

uniform sampler2D crack_tex : filter_linear_mipmap, repeat_enable;
uniform vec3 rock_dark : source_color = vec3(0.27, 0.28, 0.31);
uniform vec3 rock_light : source_color = vec3(0.57, 0.56, 0.53);

uniform vec3 heath_a : source_color = vec3(0.36, 0.42, 0.20);
uniform vec3 heath_b : source_color = vec3(0.52, 0.50, 0.27);
uniform vec3 heather : source_color = vec3(0.50, 0.33, 0.47);

// Turf of the cliff tops: grass and heath with drifts of flowering heather.
vec3 heath_albedo(vec3 wpos, float n_low, float n_mid, float n_hi) {
	vec3 c = mix(heath_a, heath_b, clamp(n_low * 0.9 + n_hi * 0.5 - 0.2, 0.0, 1.0));
	c *= 0.88 + 0.24 * n_mid;
	float drift = texture(noise_tex, wpos.xz / 57.0 + vec2(0.37, 0.11)).r;
	// soft drifts with ragged edges, never hard-edged patches
	float bloom = smoothstep(0.50, 0.80, drift + (n_mid - 0.5) * 0.25) * (0.35 + 0.65 * smoothstep(0.25, 0.75, n_hi));
	return mix(c, heather * (0.9 + 0.2 * n_hi), bloom * 0.5);
}

// Rock darkens where the sea keeps it wet. Used by everything made of rock.
vec3 wet_rock(vec3 col, float y, float n_mid) {
	float damp = 1.0 - smoothstep(0.30, 0.80 + 0.30 * n_mid, y);
	float soaked = 1.0 - smoothstep(0.02, 0.26, y);
	col = mix(col, col * 0.55, damp * 0.7);
	return mix(col, col * 0.44, soaked);
}

// How strongly rock shows its true facets instead of smooth shading.
const float ROCK_FACETING = 0.35;

// Relief of a rock face in metres along its normal: ribs, clefts and broken edges.
// The same function shapes terrain cliffs and modelled formations.
float rock_relief(vec3 p) {
	float big = textureLod(noise_tex, vec2(p.x + p.z * 0.6, p.y * 1.4) / 26.0, 0.0).r - 0.5;
	float mid = textureLod(noise_tex, vec2(p.x * 0.7 - p.z, p.y * 1.9) / 8.0, 0.0).r - 0.5;
	float fine = textureLod(noise_tex, vec2(p.z * 1.3 + p.x * 0.4, p.y * 2.3) / 2.6, 0.0).r - 0.5;
	// ridged, so the rock breaks into ribs and clefts rather than soft waves
	return (0.5 - abs(big)) * 4.2 + (0.5 - abs(mid)) * 1.7 + fine * 0.7 - 2.0;
}

// facet_up: y of the surface normal; n_*: the includer's noise samples at three scales
vec3 rock_albedo(vec3 wpos, float facet_up, float n_low, float n_mid, float n_hi) {
	// bedding: layers of slightly different tone, gently tilted and of uneven thickness.
	// Tones run into each other; only the joint under each bed is a crisp line.
	float layer = wpos.y * 0.50 + wpos.x * 0.035 + n_mid * 0.9 + n_low * 1.8 + (n_hi - 0.5) * 0.10;
	layer += 0.38 * sin(layer * 2.3);   // beds of uneven thickness
	float bedding = fract(layer);
	float bed = floor(layer);
	float tone = mix(texture(noise_tex, vec2(bed * 0.173, 0.31)).r, texture(noise_tex, vec2((bed + 1.0) * 0.173, 0.31)).r,
			smoothstep(0.55, 1.0, bedding));
	vec3 rock = mix(rock_dark, rock_light, clamp(0.56 + (tone - 0.5) * 0.55 + (n_mid - 0.5) * 0.4, 0.0, 1.0));
	rock *= mix(0.86, 1.0, smoothstep(0.0, 0.07, bedding));        // shadowed joint under every bedding
	rock *= 1.0 + 0.10 * smoothstep(0.80, 1.0, bedding);            // weathered top edge catches light
	// joints: vertical cracks on the faces, a crazed pattern on flat rock
	float wall = texture(crack_tex, vec2(wpos.x + wpos.z * 0.7 + n_mid * 2.5, wpos.y * 0.22 + n_hi * 0.6) / 8.0).r;
	float slab = texture(crack_tex, (wpos.xz + n_mid * 3.0) / 9.0).r;
	float joint = mix(wall, slab, smoothstep(0.55, 0.85, facet_up));
	rock *= mix(0.70, 1.0, smoothstep(0.02, 0.12, joint));
	rock *= 0.90 + 0.22 * n_hi;
	// lichen and salt staining
	rock = mix(rock, vec3(0.55, 0.52, 0.36), smoothstep(0.62, 0.80, n_mid) * 0.22 * smoothstep(3.0, 9.0, wpos.y));
	return rock;
}
