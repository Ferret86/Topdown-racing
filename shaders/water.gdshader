shader_type spatial;
render_mode blend_mix, depth_draw_never, cull_back;
// Stylised sea. Depth comes from the world heightfield, so no depth texture is needed.

uniform sampler2D height_tex : filter_linear, repeat_disable;
uniform sampler2D noise_tex : filter_linear_mipmap, repeat_enable;
uniform float world_size = 1024.0;
uniform float samples = 513.0;
uniform vec3 shallow_color : source_color = vec3(0.52, 0.86, 0.72);
uniform vec3 mid_color : source_color = vec3(0.20, 0.62, 0.60);
uniform vec3 deep_color : source_color = vec3(0.07, 0.30, 0.42);
uniform vec3 foam_color : source_color = vec3(1.0, 0.98, 0.94);

varying vec3 wpos;

vec2 huv(vec2 xz) {
	return (xz / world_size + 0.5) * ((samples - 1.0) / samples) + 0.5 / samples;
}

void vertex() {
	wpos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
}

void fragment() {
	float h = texture(height_tex, huv(wpos.xz)).r;
	// the surf breathes in and out along the beach
	float level = 0.06 + 0.10 * sin(TIME * 0.7 + wpos.x * 0.031) + 0.05 * sin(TIME * 1.27 + wpos.x * 0.113);
	float depth = level - h;
	if (depth < 0.0) {
		discard;
	}
	float n = texture(noise_tex, wpos.xz / 46.0 + TIME * vec2(0.010, 0.006)).r;
	float n2 = texture(noise_tex, wpos.xz / 11.0 - TIME * vec2(0.012, 0.004)).r;

	vec3 col = mix(shallow_color, mid_color, smoothstep(0.0, 1.8, depth));
	col = mix(col, deep_color, smoothstep(1.6, 7.5, depth + (n - 0.5) * 1.5));

	// foam: lace at the waterline plus bands rolling towards the beach
	float foam = 1.0 - smoothstep(0.0, 0.07 + 0.16 * n2, depth);
	float band = sin(depth * 5.5 + TIME * 0.9 + n * 7.0);
	foam += smoothstep(0.80, 1.0, band) * (1.0 - smoothstep(0.25, 1.5, depth)) * smoothstep(0.42, 0.62, n2);
	foam = clamp(foam, 0.0, 1.0);

	// sun glitter
	float s1 = texture(noise_tex, wpos.xz / 2.7 + TIME * vec2(0.02, 0.013)).r;
	float s2 = texture(noise_tex, wpos.zx / 3.9 - TIME * vec2(0.017, 0.011)).r;
	float sparkle = smoothstep(0.42, 0.47, s1 * s2) * smoothstep(0.3, 1.5, depth);

	ALBEDO = mix(col, foam_color, max(foam, sparkle * 0.85));
	EMISSION = foam_color * (sparkle * 0.35 + foam * 0.12);
	ROUGHNESS = 0.14;
	SPECULAR = 0.6;
	ALPHA = max(mix(0.42, 0.97, smoothstep(0.0, 1.3, depth)), foam);
}
