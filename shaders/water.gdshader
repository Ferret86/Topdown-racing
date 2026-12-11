shader_type spatial;
render_mode blend_mix, depth_draw_never, cull_back;
// Stylised coastal sea:
//  - real wave geometry: rollers that shoal and break towards the beach, swash on the sand
//  - refraction + depth absorption (the sea bed shows through in the shallows)
//  - foam at the waterline, on breaking crests and as drifting lace
// Water depth comes from the world heightfield, so the shoreline is exact.

#include "res://shaders/coast.gdshaderinc"

uniform sampler2D screen_tex : hint_screen_texture, filter_linear_mipmap, repeat_disable;
uniform sampler2D normal_a : hint_normal, filter_linear_mipmap_anisotropic, repeat_enable;
uniform sampler2D normal_b : hint_normal, filter_linear_mipmap_anisotropic, repeat_enable;
uniform sampler2D foam_tex : filter_linear_mipmap, repeat_enable;

uniform float north_edge = -1e6;  // world border: the swell flattens into the far sea plane
uniform float wave_scale = 1.0;  // 0 for the flat far-sea plane
uniform vec3 absorption = vec3(0.62, 0.115, 0.17);  // per metre; red goes first -> turquoise
uniform vec3 scatter_shallow : source_color = vec3(0.36, 0.86, 0.72);
uniform vec3 scatter_deep : source_color = vec3(0.04, 0.30, 0.45);
uniform vec3 foam_color : source_color = vec3(1.0, 0.985, 0.95);
uniform vec3 sky_color : source_color = vec3(0.72, 0.86, 0.95);
uniform float refraction_strength = 0.035;
uniform float turbidity_rate = 1.1;  // how quickly the sea bed disappears with depth

varying vec3 wpos;
varying float crest;
varying float rocky;  // rock coast weight: heavier swell and surf

float surface(vec2 xz, float t, out float crest_out) {
	float d0 = -terrain_height(xz);  // still-water depth
	float rk = textureLod(mask_tex, huv(xz), 0.0).g;
	float near = 1.0 - smoothstep(0.8, 4.0, d0);
	float y = mix(MEAN_SEA_LEVEL, swash_level(xz, t), near);

	// rollers: phase runs in "depth space", so crests follow the shape of the coast,
	// bunch up as they shoal and die out on the sand
	float n = textureLod(noise_tex, xz / 140.0, 0.0).r;
	float ph = sqrt(max(d0, 0.0)) * 7.0 + t * 0.95 + n * 2.6 + xz.x * 0.012;
	float c = pow(0.5 + 0.5 * sin(ph), 4.0);
	// on the rock coast the rollers start far out in deep water and come in much higher
	float env = smoothstep(0.03, 0.55, d0) * (1.0 - smoothstep(mix(1.3, 4.0, rk), mix(3.6, 12.5, rk), d0));
	crest_out = c * env;
	y += crest_out * 0.30 * (1.0 + 2.6 * rk) * wave_scale;
	// surge: the whole sea heaves against the rocks
	y += rk * (1.0 - smoothstep(1.5, 9.0, d0)) * 0.32 * sin(t * 0.85 + xz.x * 0.045 + n * 7.0) * wave_scale;

	// open-water swell
	float edge = smoothstep(north_edge + 4.0, north_edge + 40.0, xz.y);
	float deep = smoothstep(1.5, 5.0, d0) * edge * wave_scale * (1.0 + 1.9 * rk);
	y += deep * (0.11 * sin(dot(xz, vec2(0.11, 0.20)) + t * 1.05)
			+ 0.07 * sin(dot(xz, vec2(-0.19, 0.27)) + t * 1.42)
			+ 0.035 * sin(dot(xz, vec2(0.43, 0.31)) + t * 2.1));
	return y;
}

void vertex() {
	vec2 xz = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xz;
	float c;
	float y = surface(xz, TIME, c);
	crest = c;
	rocky = textureLod(mask_tex, huv(xz), 0.0).g;
	if (wave_scale > 0.0) {
		float cx;
		float e = 1.2;
		float yx = surface(xz + vec2(e, 0.0), TIME, cx);
		float yz = surface(xz + vec2(0.0, e), TIME, cx);
		NORMAL = normalize(vec3(y - yx, e, y - yz));
	}
	TANGENT = vec3(1.0, 0.0, 0.0);
	BINORMAL = vec3(0.0, 0.0, 1.0);
	VERTEX.y = y;
	wpos = vec3(xz.x, y, xz.y);
}

void fragment() {
	float h = texture(height_tex, huv(wpos.xz)).r;
	float depth = wpos.y - h;
	if (depth < 0.0) {
		discard;
	}
	float t = TIME;
	float n_big = texture(noise_tex, wpos.xz / 46.0 + t * vec2(0.010, 0.006)).r;
	float lace = texture(foam_tex, wpos.xz / 7.5 + t * vec2(0.012, 0.03)).r;
	float lace2 = texture(foam_tex, wpos.zx / 13.0 - t * vec2(0.02, 0.008)).r;

	// --- ripples
	vec3 na = texture(normal_a, wpos.xz / 9.0 + t * vec2(0.035, 0.022)).rgb;
	vec3 nb = texture(normal_b, wpos.xz / 4.3 - t * vec2(0.028, 0.041)).rgb;
	vec3 nm = normalize(na + nb - 1.0);
	float calm = mix(0.35, 1.0, smoothstep(0.0, 1.2, depth));
	NORMAL_MAP = vec3(nm.xy * 0.5 + 0.5, 1.0);
	NORMAL_MAP_DEPTH = 0.65 * calm;

	// --- foam
	// 1. lace right at the waterline
	float foam = 1.0 - smoothstep(0.0, 0.035 + 0.10 * lace, depth);
	// rock coast: a wide belt of churned white water that pulses with the surge
	float surge = 0.6 + 0.4 * sin(t * 0.85 + wpos.x * 0.045 + n_big * 7.0);
	float churn = 1.0 - smoothstep(0.0, (1.3 + 3.6 * lace) * surge, depth);
	churn = max(churn, (1.0 - smoothstep(0.5, 5.5, depth)) * smoothstep(0.42, 0.62, lace * 0.55 + lace2 * 0.6));
	foam += rocky * churn;
	// 2. the swash sheet carries streaky foam that thins as it drains
	float sheet = (1.0 - smoothstep(0.05, 0.42, depth)) * smoothstep(0.50, 0.78, lace * 0.6 + lace2 * 0.6);
	foam += sheet * 0.85;
	// 3. breaking rollers: bright crest, dissolving foam trail behind it
	float breaking = smoothstep(0.50 - 0.30 * rocky, 0.88 - 0.2 * rocky, crest) * smoothstep(0.22, 0.50, lace + crest * 0.25);
	foam += breaking;
	foam += smoothstep(0.10, 0.5, crest) * smoothstep(0.70, 0.90, lace2 + lace * 0.3) * 0.45;
	// 4. drifting patches further out
	float patches = smoothstep(0.60, 0.72, n_big) * smoothstep(0.58, 0.80, lace) * smoothstep(1.0, 3.0, depth);
	foam += patches * 0.7;
	// backwash streaks drifting out from the cliffs
	foam += rocky * smoothstep(0.62, 0.80, lace2 * 0.7 + n_big * 0.5) * (1.0 - smoothstep(3.0, 14.0, depth)) * 0.55;
	foam = clamp(foam, 0.0, 1.0);

	// --- refraction and absorption
	vec2 offs = nm.xy * refraction_strength * clamp(depth * 1.5, 0.0, 1.0);
	vec3 bed = textureLod(screen_tex, SCREEN_UV + offs, 0.0).rgb;
	vec3 transmit = exp(-absorption * depth * 1.6);
	float turbidity = 1.0 - exp(-depth * turbidity_rate);
	vec3 sc_shallow = mix(scatter_shallow, vec3(0.22, 0.60, 0.60), rocky);
	vec3 sc_deep = mix(scatter_deep, vec3(0.02, 0.17, 0.27), rocky);
	vec3 scatter = mix(sc_shallow, sc_deep, smoothstep(0.8, 7.0, depth + (n_big - 0.5) * 1.6));
	// churned-up sand makes the surf zone milky
	scatter = mix(scatter, vec3(0.62, 0.80, 0.70), crest * 0.5);
	scatter = mix(scatter, vec3(0.66, 0.84, 0.82), rocky * (1.0 - smoothstep(0.0, 6.0, depth)) * 0.55);

	float fres = pow(1.0 - clamp(dot(NORMAL, VIEW), 0.0, 1.0), 4.0);

	vec3 lit = scatter * turbidity;
	ALBEDO = mix(lit, foam_color, foam);
	EMISSION = (bed * transmit * (1.0 - turbidity * 0.85) + sky_color * fres * 0.35) * (1.0 - foam);
	ROUGHNESS = mix(0.06, 0.85, foam);
	SPECULAR = mix(0.75, 0.2, foam);
	// soft edge so the waterline never looks cut out
	ALPHA = max(smoothstep(0.0, 0.025, depth), foam);
}
