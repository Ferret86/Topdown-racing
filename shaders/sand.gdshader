shader_type spatial;
// Dune terrain: a flat grid displaced by the world heightfield.

uniform sampler2D height_tex : filter_linear, repeat_disable;
uniform sampler2D road_tex : filter_linear, repeat_disable;
uniform sampler2D noise_tex : filter_linear_mipmap, repeat_enable;
uniform sampler2D ripple_normal : hint_normal, filter_linear_mipmap_anisotropic, repeat_enable;
uniform float world_size = 1024.0;
uniform float samples = 513.0;
uniform vec3 sand_light : source_color = vec3(0.90, 0.78, 0.57);
uniform vec3 sand_dark : source_color = vec3(0.80, 0.66, 0.45);
uniform vec3 sand_wet : source_color = vec3(0.58, 0.45, 0.30);
uniform vec3 road_tint : source_color = vec3(0.95, 0.86, 0.68);
uniform float ripple_strength = 0.32;

varying vec3 wpos;

vec2 huv(vec2 xz) {
	return (xz / world_size + 0.5) * ((samples - 1.0) / samples) + 0.5 / samples;
}

float height_at(vec2 xz) {
	return textureLod(height_tex, huv(xz), 0.0).r;
}

void vertex() {
	vec2 xz = VERTEX.xz;
	float e = world_size / (samples - 1.0);
	VERTEX.y = height_at(xz);
	float hx = height_at(xz + vec2(e, 0.0)) - height_at(xz - vec2(e, 0.0));
	float hz = height_at(xz + vec2(0.0, e)) - height_at(xz - vec2(0.0, e));
	NORMAL = normalize(vec3(-hx, 2.0 * e, -hz));
	TANGENT = normalize(vec3(2.0 * e, hx, 0.0));
	BINORMAL = normalize(vec3(0.0, hz, 2.0 * e));
	wpos = VERTEX;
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

	// damp band above the waterline, soaked sand where the surf reaches
	float damp = 1.0 - smoothstep(0.25, 0.85 + 0.25 * n_mid, wpos.y);
	float soaked = 1.0 - smoothstep(0.10, 0.32, wpos.y);
	col = mix(col, sand_wet, damp * 0.75);
	col = mix(col, sand_wet * 0.82, soaked);

	ALBEDO = col;
	ROUGHNESS = mix(0.95, 0.30, soaked);
	SPECULAR = mix(0.15, 0.6, soaked);

	// wind ripples, elongated across the prevailing wind
	vec2 ruv = mat2(vec2(0.906, 0.423), vec2(-0.423, 0.906)) * wpos.xz;
	NORMAL_MAP = texture(ripple_normal, ruv * vec2(0.14, 0.045)).rgb;
	NORMAL_MAP_DEPTH = ripple_strength * (1.0 - damp) * (1.0 - road * 0.6);
}
