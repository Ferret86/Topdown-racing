// Shared by the sand and sea shaders so the waterline, wet sand and foam always agree.

uniform sampler2D height_tex : filter_linear, repeat_disable;
// per-tile ground mask: R = road, G = rock coast weight (0 desert .. 1 rock coast),
// B = bare rock, A = built-up land
uniform sampler2D mask_tex : filter_linear, repeat_disable;
uniform sampler2D noise_tex : filter_linear_mipmap, repeat_enable;
// the height texture covers one world tile plus one sample of margin on every side
uniform vec2 tile_origin = vec2(0.0);
uniform float tile_cell = 2.0;
uniform float tile_samples = 131.0;

const float MEAN_SEA_LEVEL = 0.08;

vec2 huv(vec2 xz) {
	return ((xz - tile_origin) / tile_cell + 1.5) / tile_samples;
}

float terrain_height(vec2 xz) {
	return textureLod(height_tex, huv(xz), 0.0).r;
}

// Height of the thin sheet of water that runs up the beach and drains back (the swash).
// Fast run-up, slow retreat, out of phase along the shore.
float swash_level(vec2 xz, float t) {
	float ph = t * 0.62 + xz.x * 0.021 + 2.0 * sin(xz.x * 0.0063);
	float run = 0.5 + 0.5 * sin(ph + 0.7 * sin(ph));
	return 0.01 + 0.21 * pow(run, 1.25) + 0.025 * sin(t * 1.31 + xz.x * 0.117);
}
