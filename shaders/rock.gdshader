shader_type spatial;
// Modelled rock formations (arches, caves, overhangs, needles): the same stone as the
// terrain cliffs, heath on their tops, dark and wet where the sea reaches them.

uniform sampler2D noise_tex : filter_linear_mipmap, repeat_enable;
#include "res://shaders/rock.gdshaderinc"

uniform vec3 heath_a : source_color = vec3(0.36, 0.42, 0.20);
uniform vec3 heath_b : source_color = vec3(0.52, 0.50, 0.27);

varying vec3 wpos;
varying float up;

void vertex() {
	wpos = (MODEL_MATRIX * vec4(VERTEX, 1.0)).xyz;
	up = normalize(MODEL_NORMAL_MATRIX * NORMAL).y;
}

void fragment() {
	float n_low = texture(noise_tex, wpos.xz / 210.0).r;
	float n_mid = texture(noise_tex, wpos.xz / 31.0).r;
	float n_hi = texture(noise_tex, wpos.xz / 4.0).r;
	vec3 facet = normalize(cross(dFdy(VERTEX), dFdx(VERTEX)));
	float facet_up = (INV_VIEW_MATRIX * vec4(facet, 0.0)).y;
	vec3 col = rock_albedo(wpos, facet_up, n_low, n_mid, n_hi);

	// heath settles on anything flat enough, well above the spray
	vec3 heath = mix(heath_a, heath_b, clamp(n_low * 0.9 + n_hi * 0.5 - 0.2, 0.0, 1.0)) * (0.88 + 0.24 * n_mid);
	float grass = smoothstep(0.80, 0.90, up + (n_hi - 0.5) * 0.08) * smoothstep(5.0, 8.0, wpos.y + n_mid * 2.0);
	col = mix(col, heath, grass);
	// wet, weed-dark rock in the splash zone
	float wet = 1.0 - smoothstep(0.6, 2.6, wpos.y + n_mid * 1.2);
	col *= mix(1.0, 0.55, wet);
	// COLOR.r was baked in Blender: daylight reaching the rock (caves, undersides)
	col *= mix(0.10, 1.0, COLOR.r);

	ALBEDO = col;
	ROUGHNESS = mix(0.92, 0.4, wet);
	SPECULAR = mix(0.15, 0.5, wet);
	NORMAL = normalize(mix(NORMAL, facet, 0.6 * (1.0 - grass)));
}
