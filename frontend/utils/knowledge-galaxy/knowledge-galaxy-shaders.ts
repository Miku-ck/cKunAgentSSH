/**
 * 星河视图的全部 GLSL 源 —— 与渲染器分开成域，守住 800 行门禁。
 *
 * 口径：
 *   - 相机 / 视差 / 漂移（orbit wobble）全在**顶点着色器**里算，JS 每帧不再重灌顶点；
 *     公式与 knowledge-galaxy-core.ts 的 projectGalaxyInto 逐项对应，焦距等常数从那边注入，
 *     不在 GLSL 里另写一份数字。
 *   - 恒星 / 背景星尘 / 流光头共用一张启动时烘焙的**精灵图集**（R=白热核 G=光晕 B=星芒 A=亮度，
 *     sqrt 编码、量程 4），运行时一次纹理采样替代原来每片元约 10 次 exp/pow；
 *     选中脉冲环仍解析计算（只有一颗星走那条分支）。
 *   - 星座星云画进 1/3 分辨率的离屏缓冲再上采样：填充率降到 1/9，观感无差（星云本身极平滑）。
 *   - 星丝与流光走实例化：一条连线一个实例，贝塞尔与法向在着色器里算，JS 零写入。
 */
import { GALAXY_FOCAL, GALAXY_SPRITE_GAIN, GALAXY_SPRITE_MAX_PX } from './knowledge-galaxy-core'

const HEADER = `#version 300 es
precision highp float;
`

/** 全屏四边形：烘焙与底纹采样共用 */
export const FULLSCREEN_VS = `${HEADER}
layout(location = 0) in vec2 a_pos;
out vec2 v_uv;
void main() {
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`

/** 相机与投影：与 JS 侧 projectGalaxyInto 同一套公式 */
const PROJECTION = `
uniform vec2 u_res;      // CSS 像素
uniform vec2 u_buffer;   // 绘制缓冲像素
uniform float u_dpr;
uniform float u_zoom;
uniform vec2 u_cam;
uniform vec4 u_rot;      // cosYaw, sinYaw, cosPitch, sinPitch
uniform float u_time;
uniform vec2 u_parallax; // 世界单位的视差偏移（背景星尘专用）

vec3 galaxyWobble(vec3 base, vec2 orbit) {
  return base + vec3(
    cos(u_time * 0.45 + orbit.x) * orbit.y,
    sin(u_time * 0.38 + orbit.x) * orbit.y * 0.85,
    sin(u_time * 0.32 + orbit.x) * orbit.y * 0.6);
}

// 世界 → 屏幕（CSS 像素）：xy = 屏幕坐标，z = 缩放，w = 旋转后深度
vec4 galaxyProject(vec3 w) {
  vec2 t = w.xy + u_parallax - u_cam;
  float x1 = t.x * u_rot.x - w.z * u_rot.y;
  float z1 = t.x * u_rot.y + w.z * u_rot.x;
  float y2 = t.y * u_rot.z - z1 * u_rot.w;
  float z2 = t.y * u_rot.w + z1 * u_rot.z;
  float depth = ${GALAXY_FOCAL.toFixed(1)} - z2;
  float scale = (depth > 180.0 ? ${GALAXY_FOCAL.toFixed(1)} / depth : 2.2) * u_zoom;
  return vec4(u_res.x * 0.5 + x1 * scale, u_res.y * 0.5 + y2 * scale, scale, z2);
}

vec2 toNdc(vec2 cssPx) {
  vec2 n = (cssPx / u_res) * 2.0 - 1.0;
  return vec2(n.x, -n.y);
}
`

/** 精灵四边形：中心在屏幕 px，直径 devSize 设备像素；出屏则塌成屏幕外一点（零片元） */
const SPRITE_QUAD = `
vec4 spritePosition(vec2 centerCss, float devSize) {
  vec2 center = toNdc(centerCss);
  vec2 halfExtent = a_corner * (devSize * 0.5) * 2.0 / u_buffer;
  return vec4(center + vec2(halfExtent.x, -halfExtent.y), 0.0, 1.0);
}

bool spriteOffscreen(vec2 centerCss, float devSize) {
  return centerCss.x < -devSize || centerCss.x > u_res.x + devSize
      || centerCss.y < -devSize || centerCss.y > u_res.y + devSize;
}
`

/** 恒星 / 背景星尘 / 流光头：同一个实例布局，u_bgMode 切两种取值语义 */
export const STAR_VS = `${HEADER}
layout(location = 0) in vec2 a_corner;
${PROJECTION}${SPRITE_QUAD}
layout(location = 1) in vec3 a_base;
layout(location = 2) in vec2 a_orbit;
layout(location = 3) in vec4 a_look;   // 尺寸基数, 星等, 闪烁速度, 闪烁相位
layout(location = 4) in float a_tint;  // 调色板档位（背景星 = 光谱下标）
layout(location = 5) in vec4 a_state;  // dim, sizeMul, spike, ringMode

uniform float u_bgMode;
uniform float u_bgDim;
uniform float u_sizeFactor;
uniform vec3 u_palette[9];
uniform vec3 u_core[9];
uniform vec3 u_spectrum[5];
uniform float u_magScale[4];

out vec2 v_uv;
out vec3 v_color;
out vec3 v_core;
out float v_alpha;
out float v_spike;
out float v_ring;

void main() {
  bool bg = u_bgMode > 0.5;
  vec3 world = bg ? a_base : galaxyWobble(a_base, a_orbit);
  vec4 pr = galaxyProject(world);
  float sizePx;
  float alpha;
  if (bg) {
    float tw = 0.62 + 0.38 * sin(u_time * a_look.z + a_look.w);
    sizePx = a_look.x * (0.5 + 0.18 * u_zoom);
    alpha = a_state.x * tw * u_bgDim;
  } else {
    float tw = 0.82 + 0.18 * sin(u_time * a_look.z + a_look.w);
    int m = int(clamp(a_look.y, 0.0, 3.0));
    sizePx = a_look.x * ${GALAXY_SPRITE_GAIN.toFixed(2)} * u_magScale[m]
      * clamp(pr.z, 0.62, 1.85) * u_sizeFactor * a_state.y;
    alpha = min(1.0, a_state.x * tw);
  }
  float devSize = clamp(sizePx * u_dpr, 1.0, ${GALAXY_SPRITE_MAX_PX.toFixed(1)});
  gl_Position = spriteOffscreen(pr.xy, devSize)
    ? vec4(2.0, 2.0, 2.0, 1.0)
    : spritePosition(pr.xy, devSize);
  v_uv = a_corner;
  if (bg) {
    v_color = u_spectrum[int(clamp(a_tint, 0.0, 4.0))];
    v_core = vec3(0.97, 0.98, 1.0);
  } else {
    int c = int(clamp(a_tint, 0.0, 8.0));
    v_color = u_palette[c];
    v_core = u_core[c];
  }
  v_alpha = alpha;
  v_spike = a_state.z;
  // ringMode > 0.75 = 选中脉冲环（按时间展开）；否则是悬停的静止环
  v_ring = a_state.w > 0.75 ? fract(u_time * 0.55) * 0.85 + 0.15 : a_state.w;
}
`

/** 运行时精灵着色：一次采样拿四张遮罩，只有脉冲环走解析分支 */
export const SPRITE_FS = `${HEADER}
uniform sampler2D u_sprite;
in vec2 v_uv;
in vec3 v_color;
in vec3 v_core;
in float v_alpha;
in float v_spike;
in float v_ring;
out vec4 outColor;
void main() {
  vec4 m = texture(u_sprite, v_uv * 0.5 + 0.5);
  m *= m;
  m *= 4.0;
  float spikes = m.b * v_spike;
  float ring = 0.0;
  if (v_ring > 0.001) {
    float ringR = clamp(v_ring, 0.18, 0.92);
    float d = (length(v_uv) - ringR) * 20.0;
    ring = exp(-d * d) * (1.0 - ringR * 0.85) * 1.45;
  }
  vec3 col = v_core * m.r + v_color * (m.g + spikes * 1.35 + ring * 1.15);
  float alpha = clamp((m.a + spikes * 1.1 + ring) * v_alpha, 0.0, 1.0);
  outColor = vec4(col * v_alpha, alpha);
}
`

/** 精灵图集烘焙：把原来的程序化恒星公式一次性烤成四张遮罩 */
export const SPRITE_BAKE_FS = `${HEADER}
in vec2 v_uv;
out vec4 outColor;
void main() {
  vec2 uv = v_uv * 2.0 - 1.0;
  float r = length(uv);
  if (r > 1.0) { outColor = vec4(0.0); return; }
  float pin = exp(-r * r * 68.0) * 1.45;
  float core = exp(-r * r * 18.0) * 1.05;
  float corona = exp(-r * 3.1) * 0.78;
  float halo = pow(max(0.0, 1.0 - r), 2.2) * 0.36;
  vec2 ruv = mat2(0.978, -0.208, 0.208, 0.978) * uv;
  float sx = exp(-abs(ruv.y) * 22.0) * exp(-abs(ruv.x) * 2.15);
  float sy = exp(-abs(ruv.x) * 22.0) * exp(-abs(ruv.y) * 2.15);
  vec2 duv = vec2(ruv.x + ruv.y, ruv.y - ruv.x) * 0.7071;
  float sd1 = exp(-abs(duv.y) * 34.0) * exp(-abs(duv.x) * 3.8) * 0.48;
  float sd2 = exp(-abs(duv.x) * 34.0) * exp(-abs(duv.y) * 3.8) * 0.48;
  vec4 masks = vec4(
    pin + core * 0.65,
    core * 0.85 + corona + halo,
    sx + sy + sd1 + sd2,
    pin + core + corona * 0.9 + halo);
  outColor = sqrt(clamp(masks / 4.0, 0.0, 1.0));
}
`

/** 星座星云：实例化四边形，画进低分辨率离屏缓冲 */
export const NEBULA_VS = `${HEADER}
layout(location = 0) in vec2 a_corner;
${PROJECTION}${SPRITE_QUAD}
layout(location = 1) in vec3 a_base;
layout(location = 2) in vec3 a_shape;  // 半径（世界单位）, 色档, alpha
uniform vec3 u_palette[9];
out vec2 v_uv;
out vec3 v_color;
out float v_alpha;
void main() {
  vec4 pr = galaxyProject(a_base);
  float devSize = clamp(a_shape.x * 2.55 * pr.z * u_dpr, 2.0, 600.0);
  gl_Position = spritePosition(pr.xy, devSize);
  v_uv = a_corner;
  v_color = u_palette[int(clamp(a_shape.y, 0.0, 8.0))];
  v_alpha = a_shape.z;
}
`

export const NEBULA_FS = `${HEADER}
in vec2 v_uv;
in vec3 v_color;
in float v_alpha;
out vec4 outColor;
void main() {
  float r2 = dot(v_uv, v_uv);
  if (r2 > 1.0) discard;
  float g = exp(-r2 * 3.4) * (1.0 - r2);
  outColor = vec4(v_color * g * v_alpha, g * v_alpha);
}
`

/** 星丝与流光共用的实例属性：一条连线一个实例 */
const LINK_INSTANCE = `
layout(location = 1) in vec3 a_src;
layout(location = 2) in vec2 a_srcOrbit;
layout(location = 3) in vec3 a_dst;
layout(location = 4) in vec2 a_dstOrbit;
layout(location = 5) in vec2 a_curve;   // curveSign, curveAmount
layout(location = 6) in vec3 a_tint;    // 色档A, 色档B, 同座
layout(location = 7) in vec2 a_pulse;   // pulseOffset, pulseSpeed
layout(location = 8) in vec4 a_lstate;  // alpha, widthBoost, spark, direct
uniform vec3 u_palette[9];

// 两端投影 + 屏幕空间的微弧控制点（与 JS 侧 curveMidpoint 同一公式）
void linkFrame(out vec2 A, out vec2 B, out vec2 C, out vec3 rgb) {
  A = galaxyProject(galaxyWobble(a_src, a_srcOrbit)).xy;
  B = galaxyProject(galaxyWobble(a_dst, a_dstOrbit)).xy;
  vec2 d = B - A;
  float len = max(length(d), 0.001);
  float bend = a_curve.y * a_curve.x * min(1.3, len / 260.0);
  C = (A + B) * 0.5 + vec2(-d.y, d.x) / len * bend;
  int ia = int(clamp(a_tint.x, 0.0, 8.0));
  int ib = int(clamp(a_tint.y, 0.0, 8.0));
  vec3 ca = u_palette[ia];
  vec3 cb = u_palette[ib];
  rgb = a_tint.z > 0.5 ? min(vec3(1.0), ca * 0.85 + 0.22) : (ca + cb) * 0.52 + 0.12;
}

vec2 linkBezier(vec2 A, vec2 C, vec2 B, float t) {
  return mix(mix(A, C, t), mix(C, B, t), t);
}
`

export const RIBBON_VS = `${HEADER}${PROJECTION}${LINK_INSTANCE}
layout(location = 0) in vec2 a_ts;      // t, side
uniform float u_weightFactor;
out float v_side;
out vec4 v_color;
void main() {
  if (a_lstate.x < 0.002) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); return; }
  vec2 A;
  vec2 B;
  vec2 C;
  vec3 rgb;
  linkFrame(A, B, C, rgb);
  float t = a_ts.x;
  vec2 P = linkBezier(A, C, B, t);
  vec2 tangent = 2.0 * (1.0 - t) * (C - A) + 2.0 * t * (B - C);
  vec2 normal = normalize(vec2(-tangent.y, tangent.x) + vec2(1e-5, 0.0));
  float baseHalf = a_tint.z > 0.5 ? 2.6 : 1.7;
  float halfW = baseHalf * a_lstate.y * clamp(u_zoom, 0.75, 1.4) * u_weightFactor;
  gl_Position = vec4(toNdc(P + normal * (a_ts.y * halfW)), 0.0, 1.0);
  v_side = a_ts.y;
  v_color = vec4(rgb, a_lstate.x * (0.24 + 0.76 * sin(t * 3.14159265)));
}
`

export const RIBBON_FS = `${HEADER}
in float v_side;
in vec4 v_color;
out vec4 outColor;
void main() {
  float d = abs(v_side);
  float core = exp(-d * d * 18.0);
  float halo = exp(-d * d * 3.2) * 0.55;
  float intensity = (core + halo) * (1.0 - smoothstep(0.85, 1.0, d));
  vec3 rgb = mix(v_color.rgb, vec3(0.95, 0.98, 1.0), core * 0.55);
  outColor = vec4(rgb, v_color.a * intensity);
}
`

/** 流光拖尾：沿贝塞尔轨迹的一小段，位置完全由时间推出 */
export const SPARK_TAIL_VS = `${HEADER}${PROJECTION}${LINK_INSTANCE}
layout(location = 0) in vec2 a_es;      // end(0|1), side
out float v_side;
out vec4 v_color;
void main() {
  if (a_lstate.z < 0.5) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); return; }
  vec2 A;
  vec2 B;
  vec2 C;
  vec3 rgb;
  linkFrame(A, B, C, rgb);
  float prog = fract(u_time * a_pulse.y + a_pulse.x);
  vec2 P0 = linkBezier(A, C, B, max(0.0, prog - 0.075));
  vec2 P1 = linkBezier(A, C, B, prog);
  vec2 dir = P1 - P0;
  vec2 normal = vec2(-dir.y, dir.x) / max(length(dir), 0.001);
  vec2 P = (a_es.x > 0.5 ? P1 : P0) + normal * (a_es.y * 3.0);
  gl_Position = vec4(toNdc(P), 0.0, 1.0);
  v_side = a_es.y;
  float fade = sin(prog * 3.14159265);
  float tail = fade * (a_lstate.w > 0.5 ? 0.85 : 0.45);
  v_color = vec4(rgb, a_es.x > 0.5 ? tail : 0.0);
}
`

/** 流光头：沿轨迹移动的小亮星，用精灵着色 */
export const SPARK_HEAD_VS = `${HEADER}
layout(location = 0) in vec2 a_corner;
${PROJECTION}${SPRITE_QUAD}${LINK_INSTANCE}
out vec2 v_uv;
out vec3 v_color;
out vec3 v_core;
out float v_alpha;
out float v_spike;
out float v_ring;
void main() {
  if (a_lstate.z < 0.5) { gl_Position = vec4(2.0, 2.0, 2.0, 1.0); return; }
  vec2 A;
  vec2 B;
  vec2 C;
  vec3 rgb;
  linkFrame(A, B, C, rgb);
  float prog = fract(u_time * a_pulse.y + a_pulse.x);
  vec2 P = linkBezier(A, C, B, prog);
  float sizePx = (a_lstate.w > 0.5 ? 11.0 : 7.0) * max(0.7, u_zoom);
  float devSize = clamp(sizePx * u_dpr, 1.0, ${GALAXY_SPRITE_MAX_PX.toFixed(1)});
  gl_Position = spriteOffscreen(P, devSize) ? vec4(2.0, 2.0, 2.0, 1.0) : spritePosition(P, devSize);
  v_uv = a_corner;
  v_color = min(vec3(1.0), rgb + 0.25);
  v_core = vec3(1.0);
  v_alpha = sin(prog * 3.14159265) * (a_lstate.w > 0.5 ? 0.95 : 0.65);
  v_spike = 0.2;
  v_ring = 0.0;
}
`

/** 银河底纹：启动时离屏烘焙一次 */
export const MILKY_BAKE_FS = `${HEADER}
in vec2 v_uv;
out vec4 outColor;
float hash(vec2 p) {
  p = fract(p * vec2(127.1, 311.7));
  p += dot(p, p + 34.53);
  return fract(p.x * p.y);
}
float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i), hash(i + vec2(1.0, 0.0)), f.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), f.x),
    f.y);
}
float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  mat2 rot = mat2(0.8, 0.6, -0.6, 0.8);
  for (int i = 0; i < 6; i++) {
    v += a * noise(p);
    p = rot * p * 2.04 + vec2(13.7, 29.3);
    a *= 0.5;
  }
  return v;
}
void main() {
  vec2 p = (v_uv - 0.5) * vec2(1.85, 1.0);
  float ang = 0.42;
  vec2 rp = mat2(cos(ang), -sin(ang), sin(ang), cos(ang)) * p;
  float rad = length(p);
  vec3 col = mix(vec3(0.008, 0.014, 0.036), vec3(0.001, 0.002, 0.005), smoothstep(0.0, 1.15, rad));
  float band = exp(-pow(rp.y * 2.9, 2.0));
  float warp = fbm(rp * 2.2 + vec2(2.1, -1.4));
  float cloud1 = fbm(rp * 3.4 + vec2(warp * 1.4, -warp * 0.8));
  float cloud2 = fbm(rp * 7.2 - vec2(cloud1 * 1.3, 2.7));
  float dust = smoothstep(0.42, 0.72, fbm(rp * 5.2 + vec2(5.3, 1.8)));
  vec3 indigo = vec3(0.055, 0.125, 0.300);
  vec3 violet = vec3(0.145, 0.070, 0.280);
  vec3 teal = vec3(0.045, 0.200, 0.320);
  vec3 warm = vec3(0.180, 0.135, 0.220);
  float coreBand = exp(-pow(rp.y * 5.2, 2.0)) * exp(-pow(rp.x * 1.1, 2.0));
  float neb = band * smoothstep(0.24, 0.86, cloud1) * (1.0 - dust * 0.62);
  col += mix(indigo, violet, cloud2) * neb * 0.92;
  col += teal * band * pow(cloud2, 2.2) * (1.0 - dust * 0.45) * 0.65;
  col += warm * coreBand * smoothstep(0.35, 0.82, cloud1) * 0.36;
  outColor = vec4(max(col, vec3(0.0)), 1.0);
}
`

/** 每帧底纹采样：视差 + 缩放联动 + 边缘压暗 */
export const BG_FS = `${HEADER}
in vec2 v_uv;
uniform sampler2D u_tex;
uniform vec2 u_cam;
uniform float u_zoom;
uniform vec2 u_mouse;
out vec4 outColor;
void main() {
  vec2 parallax = u_cam * 0.00018 + u_mouse * 0.014;
  float scale = 0.86 + clamp(u_zoom - 0.8, -0.25, 0.45) * 0.14;
  vec2 uv = (v_uv - 0.5) * scale + 0.5 - parallax;
  vec3 col = texture(u_tex, uv).rgb;
  vec2 c = v_uv - 0.5;
  float vig = 1.0 - dot(c, c) * 0.42;
  outColor = vec4(col * vig, 1.0);
}
`

/** 低分辨率星云上采样合成（加法混合） */
export const NEBULA_COMPOSITE_FS = `${HEADER}
in vec2 v_uv;
uniform sampler2D u_tex;
out vec4 outColor;
void main() {
  outColor = texture(u_tex, v_uv);
}
`
