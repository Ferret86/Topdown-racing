shader_type spatial;
render_mode blend_mix, depth_draw_never, cull_disabled;
// Tyre ruts: ribbons laid on the sand. UV.x runs across the rut, UV.y along it.

uniform vec3 tint : source_color = vec3(0.78, 0.64, 0.44);
uniform float depth_strength = 1.9;

void fragment() {
	float u = UV.x * 2.0 - 1.0;
	float au = abs(u);
	// cross-section: groove in the middle, pushed-up berms at the edges
	float groove = sin(clamp(au / 0.6, 0.0, 1.0) * PI);
	float berm = sin(clamp((au - 0.6) / 0.4, 0.0, 1.0) * PI);
	float slope = sign(u) * (groove - 0.8 * berm);
	float tread = 0.5 + 0.5 * sin(UV.y * 34.0);
	NORMAL = normalize(NORMAL - TANGENT * slope * depth_strength);
	float inner = 1.0 - smoothstep(0.25, 0.65, au);
	ALBEDO = tint * mix(1.0, 0.80 + 0.07 * tread, inner);
	ROUGHNESS = 0.95;
	SPECULAR = 0.1;
	ALPHA = COLOR.a * (1.0 - smoothstep(0.78, 1.0, au));
}
