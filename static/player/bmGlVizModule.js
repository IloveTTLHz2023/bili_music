
/* =========================================================================
 * bmGlViz —— WebGL1 音乐可视化着色器引擎（4 款原创 GLSL 殿堂级视觉）
 * 风格：gl_nebula 星云迷幻 / gl_tunnel 星环隧道 / gl_prism_ring 霓虹星环 / gl_aurora 极光波海
 * 安全降级：WebGL 不可用或任一 shader 编译失败时自动隐藏回退原 2D 特效，不报错不黑屏。
 * ========================================================================= */
(function(){
  if (window.bmGlViz) return;

  var STYLES = ['gl_nebula', 'gl_tunnel', 'gl_prism_ring', 'gl_aurora'];
  var IS_WP = !!(window.__WP_MODE__ || /[?&]wp=1\b/.test(location.search));

  var VS_SRC =
    'attribute vec2 a_pos;\n' +
    'void main(){ gl_Position = vec4(a_pos, 0.0, 1.0); }\n';

  var PRELUDE = [
    '#ifdef GL_FRAGMENT_PRECISION_HIGH',
    'precision highp float;',
    '#else',
    'precision mediump float;',
    '#endif',
    'uniform vec2 u_res;',
    'uniform float u_time;',
    'uniform float u_bass;',
    'uniform float u_mid;',
    'uniform float u_high;',
    'uniform float u_beat;',
    'uniform float u_hue;',
    'uniform sampler2D u_spec;',
    'float specAt(float x){ return texture2D(u_spec, vec2(clamp(x, 0.01, 0.99), 0.5)).r; }',
    'vec3 pal(float t, vec3 a, vec3 b, vec3 c, vec3 d){ return a + b * cos(6.2831853 * (c * t + d)); }',
    'float hash21(vec2 p){ return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453123); }',
    'vec3 nebulaPal(float x){ x = fract(x) * 4.0; vec3 c1 = vec3(0.42,0.12,0.92); vec3 c2 = vec3(0.98,0.18,0.62); vec3 c3 = vec3(0.06,0.78,1.0); vec3 c4 = vec3(1.0,0.52,0.2); if (x < 1.0) return mix(c1, c2, x); if (x < 2.0) return mix(c2, c3, x - 1.0); if (x < 3.0) return mix(c3, c4, x - 2.0); return mix(c4, c1, x - 3.0); }',
    'vec3 neonPal(float x){ x = fract(x) * 4.0; vec3 c1 = vec3(0.0, 0.88, 1.0); vec3 c2 = vec3(0.48, 0.16, 1.0); vec3 c3 = vec3(1.0, 0.18, 0.68); vec3 c4 = vec3(0.12, 0.38, 1.0); if (x < 1.0) return mix(c1, c2, x); if (x < 2.0) return mix(c2, c3, x - 1.0); if (x < 3.0) return mix(c3, c4, x - 2.0); return mix(c4, c1, x - 3.0); }',
    'float noise(vec2 p){',
    '  vec2 i = floor(p), f = fract(p);',
    '  vec2 u = f*f*(3.0-2.0*f);',
    '  return mix(mix(hash21(i), hash21(i+vec2(1.0,0.0)), u.x), mix(hash21(i+vec2(0.0,1.0)), hash21(i+vec2(1.0,1.0)), u.x), u.y);',
    '}',
    'float fbm(vec2 p){',
    '  float v = 0.0, a = 0.5;',
    '  mat2 m = mat2(1.6, 1.2, -1.2, 1.6);',
    '  for(int i=0;i<5;i++){ v += a * noise(p); p = m * p; a *= 0.5; }',
    '  return v;',
    '}'
  ].join('\n') + '\n';

  /* 1. 星云迷幻：多层正弦域扭曲 fBm + 极坐标螺旋 + 5 瓣万花筒柔对称 + 深空尘埃暗沟与黑洞吸积环 */
  var FS_NEBULA = PRELUDE + [
    'void main(){',
    '  vec2 uv = (gl_FragCoord.xy - 0.5 * u_res) / max(u_res.y, 1.0);',
    '  float t = u_time;',
    '  float r0 = length(uv);',
    '  vec2 p = uv * (1.7 - 0.34 * u_bass - 0.2 * u_beat);',
    '  float rad = length(p);',
    '  float ang = atan(p.y, p.x);',
    '  // 极坐标螺旋扭转 + 5 瓣万花筒折叠',
    '  float swirl = 2.4 / max(rad + 0.26, 0.04) * 0.36 + t * 0.08;',
    '  float a2 = ang + swirl;',
    '  float ka = 6.2831853 / 5.0;',
    '  float kAng = abs(mod(a2, ka) - 0.5 * ka);',
    '  vec2 sp = vec2(cos(kAng), sin(kAng)) * rad;',
    '  // 三层域扭曲（Butterchurn/Shadertoy 式 f(p + vec2(f(p), f(p+5.2)))）',
    '  float w1 = fbm(sp * 2.1 + vec2(0.0, t * 0.16));',
    '  float w2 = fbm(sp * 2.1 + vec2(5.2 + w1 * 1.4, 1.3 - t * 0.13));',
    '  vec2 q = vec2(w1, w2);',
    '  vec2 r = vec2(fbm(sp * 2.8 + 3.8 * q + vec2(1.7, 9.2) + t * 0.2), fbm(sp * 2.8 + 3.8 * q + vec2(8.3, 2.8) - t * 0.17));',
    '  float f = fbm(sp * 2.6 + 4.2 * r);',
    '  // 深紫/洋红/电青/暖金的浓郁色带（余弦调色板高饱和）',
    '  vec3 palA = nebulaPal(f * 1.35 + q.y * 0.65 + rad * 0.6 - t * 0.045 + u_hue);',
    '  vec3 palB = nebulaPal(r.x * 1.1 - r.y * 0.8 + t * 0.03 + 0.28 + u_hue);',
    '  vec3 neb = mix(palA, palB, clamp(q.y * 1.15, 0.0, 1.0));',
    '  // 深空暗尘埃沟（把低值区压成深邃夜空，只让星云丝缕发光）',
    '  float cloudMask = smoothstep(0.28, 0.74, f);',
    '  vec3 col = vec3(0.015, 0.008, 0.04) + neb * pow(cloudMask, 1.5) * (0.75 + 0.85 * r.x);',
    '  // 丝缕亮高光（细密旋臂亮带，青与金点缀不铺白）',
    '  float ridge = pow(clamp(1.0 - abs(r.x - 0.55) * 5.2, 0.0, 1.0), 4.0);',
    '  col += mix(vec3(0.15, 0.85, 1.2), vec3(1.1, 0.5, 0.85), fract(rad * 1.4 - t * 0.1)) * ridge * 0.85 * smoothstep(0.2, 0.6, q.y);',
    '  // 沿角向频谱响应的旋臂能量环',
    '  float spc = specAt(fract(ang / 6.2831853 + 0.5));',
    '  float ringR = 0.34 + 0.14 * u_bass + 0.05 * sin(t * 1.7);',
    '  float ring = exp(-38.0 * abs(rad - ringR - 0.04 * spc)) * (0.25 + 1.1 * spc + 0.9 * u_beat);',
    '  col += ring * neonPal(u_hue + t * 0.05 + rad) * 0.9;',
    '  // 中心黑洞视界 + 明亮金青吸积环（强视觉焦点）',
    '  float accR = rad - (0.135 + 0.025 * u_bass);',
    '  float acc = exp(-abs(accR) * 46.0) * (0.85 + 1.2 * u_beat + 0.8 * u_bass);',
    '  col += acc * mix(vec3(1.15, 0.62, 0.22), vec3(0.25, 0.95, 1.2), 0.5 + 0.5 * sin(ang * 2.0 + t));',
    '  col += exp(-rad * rad * 180.0) * vec3(0.6, 0.5, 1.2) * u_beat * 0.6;',
    '  col *= 1.0 - smoothstep(0.0, 0.125, rad) * 0.0;',
    '  float hole = 1.0 - smoothstep(0.075, 0.125, rad);',
    '  col = mix(col, vec3(0.004, 0.002, 0.012), hole);',
    '  col *= smoothstep(1.28, 0.2, r0);',
    '  col = pow(max(col, vec3(0.0)), vec3(1.18));',
    '  col = col / (1.0 + col * 0.32);',
    '  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);',
    '}'
  ].join('\n');

  /* 2. 3D 万花筒星环隧道：极坐标透视隧道 + 12 瓣万花筒折叠 + 频谱光环刻度与超空间星流 */
  var FS_TUNNEL = PRELUDE + [
    'void main(){',
    '  vec2 uv = (gl_FragCoord.xy - 0.5 * u_res) / max(u_res.y, 1.0);',
    '  float t = u_time;',
    '  vec2 p = uv * 2.0 + 0.14 * vec2(sin(t * 0.6), cos(t * 0.47));',
    '  float r = length(p);',
    '  float a = atan(p.y, p.x);',
    '  float sides = 12.0;',
    '  float sector = 6.2831853 / sides;',
    '  float fa = abs(mod(a + 6.2831853 * 4.0, sector) - 0.5 * sector);',
    '  float kAng = fa / max(sector, 0.001);',
    '  float depth = 0.62 / max(r, 0.055);',
    '  float z = depth + t * (1.5 + 2.2 * u_bass);',
    '  float sWall = specAt(fract(depth * 0.11 + u_hue));',
    '  float ringWave = pow(max(0.5 + 0.5 * cos(z * 6.2831853), 0.0), 14.0);',
    '  float ringFine = pow(max(0.5 + 0.5 * cos(z * 25.132741), 0.0), 32.0) * 0.4;',
    '  float spoke = pow(max(0.5 + 0.5 * cos(kAng * 12.56637), 0.0), 28.0);',
    '  float tile = noise(vec2(kAng * 24.0, floor(z) * 3.1));',
    '  vec3 neon = neonPal(z * 0.055 + kAng * 0.22 - t * 0.08 + u_hue);',
    '  vec3 hotCyan = vec3(0.22, 0.95, 1.2);',
    '  vec3 hotMag = vec3(1.2, 0.2, 0.82);',
    '  float energy = 0.42 + 1.25 * sWall + 0.85 * u_beat;',
    '  vec3 col = vec3(0.01, 0.008, 0.032);',
    '  float glow = exp(-r * 1.15) * 0.9 + 0.18 / max(r + 0.18, 0.05);',
    '  col += neon * (0.55 + 0.55 * tile) * glow * energy * 0.85;',
    '  vec3 ringCol = mix(hotCyan, hotMag, 0.5 + 0.5 * sin(z * 0.9 + t));',
    '  col += ringCol * ringWave * (0.55 + 1.6 * sWall + 1.2 * u_beat) * smoothstep(0.08, 0.55, r) * 0.95;',
    '  col += hotCyan * ringFine * 0.55;',
    '  col += mix(hotMag, hotCyan, kAng * 2.0) * spoke * 0.32 * smoothstep(0.1, 0.7, r);',
    '  float aN = (a + 3.14159265) / 6.2831853;',
    '  float lane = floor(aN * 72.0);',
    '  float laneF = fract(aN * 72.0) - 0.5;',
    '  float laneOff = hash21(vec2(lane, 3.7)) * 5.0;',
    '  float prog = fract(r * 1.4 - t * (1.6 + u_bass * 1.4) + laneOff);',
    '  float starOn = step(0.82, hash21(vec2(lane, 9.1)));',
    '  float narrow = exp(-laneF * laneF * 420.0);',
    '  float streak = narrow * smoothstep(0.0, 0.85, prog) * exp(-max(0.0, prog - 0.86) * 40.0) * starOn;',
    '  col += neonPal(aN + t * 0.05) * streak * smoothstep(0.2, 0.75, r) * 1.35;',
    '  float pd = (r - 0.26 - 0.05 * u_bass) * 10.0;',
    '  float portal = exp(-pd * pd);',
    '  col += mix(hotCyan, hotMag, 0.35) * portal * (0.55 + 1.1 * u_beat + 0.8 * u_bass);',
    '  col *= smoothstep(0.03, 0.24, r);',
    '  col = col / (1.0 + col * 0.48);',
    '  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);',
    '}'
  ].join('\n');

  /* 3. 霓虹棱镜星环：多层发光圆环 + 72 根径向频谱柱 + 内圈李萨如声波 + 星尘粒子 */
  var FS_PRISM = PRELUDE + [
    'float ringDots(float u, float r, float R, float n, float speed, float t, float sz){',
    '  float x = (fract(u * n + t * speed) - 0.5) / n * 6.2831853 * max(r, 0.1);',
    '  float y = r - R;',
    '  return exp(-(x*x + y*y) * sz);',
    '}',
    'void main(){',
    '  vec2 p = (gl_FragCoord.xy - 0.5 * u_res) / max(u_res.y, 1.0) * 2.65;',
    '  float t = u_time;',
    '  float r = length(p);',
    '  float ang = atan(p.x, p.y);',
    '  float u = fract(ang / 6.2831853 + 1.0);',
    '  float su = abs(fract(u + 0.5) - 0.5) * 2.0;',
    '  vec3 col = mix(vec3(0.016, 0.022, 0.055), vec3(0.04, 0.018, 0.08), exp(-r*r*0.8));',
    '  for (int layer = 0; layer < 2; layer++){',
    '    float fl = float(layer);',
    '    vec2 sp = p * (2.4 + fl * 1.7) + vec2(t * (0.04 + fl * 0.03), -t * 0.06);',
    '    vec2 cell = floor(sp);',
    '    vec2 f = fract(sp) - 0.5;',
    '    float h = hash21(cell + fl * 17.0);',
    '    vec2 off = vec2(hash21(cell + 3.1), hash21(cell + 7.7)) - 0.5;',
    '    vec2 dv = f - off * 0.7;',
    '    float d = sqrt(dv.x*dv.x + dv.y*dv.y);',
    '    float tw = 0.55 + 0.45 * sin(t * (2.0 + h * 4.0) + h * 40.0);',
    '    float star = exp(-d * d * 380.0) * step(0.88, h) * tw;',
    '    col += star * mix(vec3(0.55, 0.85, 1.0), vec3(1.0, 0.7, 0.95), h) * (0.55 + 0.4*u_high);',
    '  }',
    '  float r0 = 0.46 + 0.05 * u_bass;',
    '  float spec = 0.09 + 0.91 * specAt(su);',
    '  float barsN = 72.0;',
    '  float fu = fract(su * barsN) - 0.5;',
    '  float barW = smoothstep(0.30, 0.16, abs(fu));',
    '  float barTop = r0 + 0.04 + 0.50 * spec;',
    '  float inBar = smoothstep(r0 - 0.006, r0 + 0.006, r) * (1.0 - smoothstep(barTop - 0.01, barTop + 0.004, r));',
    '  float barGlow = exp(-max(0.0, r - barTop) * 11.0) * smoothstep(r0 - 0.02, r0 + 0.03, r) * barW;',
    '  vec3 barCol = pal(su * 0.55 + spec * 0.35 + u_hue + t * 0.04, vec3(0.55, 0.48, 0.58), vec3(0.45, 0.48, 0.42), vec3(1.0), vec3(0.0, 0.2, 0.52));',
    '  col += barCol * barGlow * 0.85 * (0.6 + 0.8 * spec);',
    '  col += mix(barCol, vec3(1.0), 0.28) * inBar * barW * (1.05 + 0.4 * u_bass);',
    '  float inRefTop = r0 - 0.02 - 0.22 * spec;',
    '  float inRef = smoothstep(inRefTop, inRefTop + 0.02, r) * (1.0 - smoothstep(r0 - 0.02, r0 - 0.005, r));',
    '  col += barCol * inRef * barW * 0.30;',
    '  col += vec3(0.5, 0.92, 1.1) * exp(-95.0 * abs(r - r0)) * (0.85 + 0.5 * u_bass);',
    '  float dash = smoothstep(0.35, 0.42, fract(u * 36.0 + t * 0.09));',
    '  col += vec3(0.85, 0.45, 1.0) * exp(-120.0 * abs(r - (r0 + 0.11))) * dash * 0.55;',
    '  col += vec3(0.45, 0.85, 1.0) * ringDots(u, r, r0 + 0.20, 48.0, 0.05, t, 6500.0) * (0.65 + 0.9 * u_high);',
    '  col += vec3(1.0, 0.62, 0.85) * ringDots(u, r, r0 + 0.27, 24.0, -0.03, t, 9000.0) * 0.75;',
    '  col += vec3(0.35, 0.65, 1.0) * exp(-160.0 * abs(r - 0.98)) * (0.25 + 0.45 * u_high);',
    '  float orb = exp(-r * r * 26.0) * (0.28 + 0.45 * u_bass + 0.4 * u_beat);',
    '  col += vec3(0.18, 0.35, 0.75) * orb * 0.7 + exp(-r*r*120.0) * vec3(0.35, 0.75, 1.0) * (0.18 + 0.4*u_beat);',
    '  float lissD = 10.0;',
    '  float lsc = 0.29 + 0.06 * u_mid + 0.025 * sin(t * 1.7);',
    '  float lt0 = t * 0.9;',
    '  vec2 prevP = vec2(sin(0.0 + lt0), sin(0.0 + t * 1.4)) * lsc;',
    '  for (int i = 1; i <= 48; i++){',
    '    float ti = float(i) / 48.0 * 6.2831853;',
    '    vec2 curP = vec2(sin(3.0 * ti + t * 0.9), sin(2.0 * ti + t * 1.4)) * lsc;',
    '    vec2 pa = p - prevP, ba = curP - prevP;',
    '    float hSeg = clamp(dot(pa, ba) / max(dot(ba, ba), 0.000001), 0.0, 1.0);',
    '    vec2 dSeg = pa - ba * hSeg;',
    '    lissD = min(lissD, sqrt(dSeg.x*dSeg.x + dSeg.y*dSeg.y));',
    '    prevP = curP;',
    '  }',
    '  float lissCore = exp(-lissD * 140.0);',
    '  float lissGlow = exp(-lissD * 34.0);',
    '  vec3 lissCol = mix(vec3(0.3, 1.0, 0.9), vec3(1.0, 0.35, 0.85), 0.5 + 0.5*sin(t*0.8));',
    '  col += lissCol * (lissCore * 1.15 + lissGlow * 0.42) * (0.85 + 0.6 * u_mid);',
    '  // 最外圈精致毫米刻度环',
    '  float tickA = exp(-pow(max(0.0, abs(fract(u * 120.0) - 0.5) - 0.12) * 90.0, 2.0));',
    '  col += vec3(0.55, 0.8, 1.0) * tickA * exp(-110.0 * abs(r - 1.03)) * (0.22 + 0.25 * u_high);',
    '  col = col / (1.0 + col * 0.38);',
    '  gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);',
    '}'
  ].join('\n');

  /* 4. 极光流体波海：4 层丝绸 fBm 光幕与垂直光丝 + 底部海面波纹倒影 + 闪烁星空 */
  var FS_AURORA = PRELUDE + [
    'vec3 auroraSky(vec2 uv, float aspect, float t, float forRefl){',
    '  float x = uv.x * aspect;',
    '  vec3 sum = vec3(0.0);',
    '  for (int i = 0; i < 4; i++){',
    '    float fi = float(i);',
    '    float speed = 0.08 + fi * 0.025;',
    '    float n1 = fbm(vec2(x * (0.9 + fi * 0.22) + fi * 6.7, t * speed + fi * 4.1));',
    '    float n2 = fbm(vec2(x * 1.8 - t * 0.11, fi * 9.3 + t * 0.07));',
    '    float silk = noise(vec2(x * 5.5 + fi * 3.0, t * 0.22));',
    '    float yBase = 0.33 + fi * 0.085 + (n1 - 0.5) * 0.30 + 0.06 * sin(x * 1.8 + t * 0.22 + fi * 1.3) + 0.10 * u_mid * (n2 - 0.45);',
    '    float h = uv.y - yBase;',
    '    // 柔和丝绸下沿 + 向上衰减，垂直光丝频率适中保证丝滑无像素锯齿',
    '    float vert = exp(-max(h, 0.0) * (4.6 + fi * 0.9)) * smoothstep(-0.022, 0.035, h);',
    '    float rays = fbm(vec2(x * (9.0 + fi * 2.5) + silk * 3.5, t * 0.25 + fi * 2.0));',
    '    float rayStr = 0.35 + 1.05 * rays * rays;',
    '    float inten = vert * rayStr * (forRefl > 0.5 ? 0.9 : 1.15);',
    '    float hh = max(h, 0.0);',
    '    vec3 cBot = vec3(0.1, 1.0, 0.55);',
    '    vec3 cMid = vec3(0.08, 0.68, 1.0);',
    '    vec3 cTop = vec3(0.62, 0.16, 1.0);',
    '    if (i == 1){ cBot = vec3(0.12, 0.82, 0.95); cMid = vec3(0.18, 0.42, 1.0); cTop = vec3(0.55, 0.18, 1.0); }',
    '    if (i == 2){ cBot = vec3(0.45, 0.2, 1.0); cMid = vec3(0.78, 0.22, 1.0); cTop = vec3(1.0, 0.25, 0.68); }',
    '    if (i == 3){ cBot = vec3(0.9, 0.28, 0.78); cMid = vec3(0.6, 0.25, 1.0); cTop = vec3(0.25, 0.45, 1.0); }',
    '    vec3 c = mix(cBot, cMid, clamp(hh * 3.2, 0.0, 1.0));',
    '    c = mix(c, cTop, clamp((hh - 0.16) * 2.8, 0.0, 1.0));',
    '    sum += c * inten;',
    '  }',
    '  sum = pow(max(sum, vec3(0.0)), vec3(1.32));',
    '  return sum * (0.85 + 0.55 * u_bass + 0.35 * u_beat);',
    '}',
    'void main(){',
    '  float aspect = u_res.x / max(u_res.y, 1.0);',
    '  vec2 uv = gl_FragCoord.xy / u_res;',
    '  float t = u_time;',
    '  float horizon = 0.24;',
    '  vec3 sky = mix(vec3(0.014, 0.026, 0.072), vec3(0.004, 0.007, 0.024), clamp((uv.y - horizon) / max(1.0 - horizon, 0.01), 0.0, 1.0));',
    '  float mw = fbm(vec2(uv.x * aspect * 1.8 + 3.1, uv.y * 2.0 - t * 0.01));',
    '  float mwv = max(mw - 0.4, 0.0) * 2.0;',
    '  sky += vec3(0.06, 0.03, 0.13) * mwv * mwv * smoothstep(horizon, horizon + 0.5, uv.y);',
    '  // 细腻柔和星点（圆点高斯核，无方块）',
    '  vec2 sp = vec2(uv.x * aspect, uv.y) * 70.0;',
    '  vec2 cell = floor(sp), f = fract(sp) - 0.5;',
    '  float hsh = hash21(cell);',
    '  vec2 soff = vec2(hash21(cell + 11.3), hash21(cell + 29.7)) - 0.5;',
    '  vec2 sdv = f - soff * 0.6;',
    '  float sd = sqrt(sdv.x*sdv.x + sdv.y*sdv.y);',
    '  float star = exp(-sd * sd * 180.0) * step(0.94, hsh) * (0.5 + 0.5 * sin(t * 2.2 + hsh * 90.0));',
    '  sky += vec3(0.75, 0.88, 1.0) * star * smoothstep(horizon, horizon + 0.2, uv.y) * 0.8;',
    '  if (uv.y >= horizon){',
    '    vec3 a = auroraSky(uv, aspect, t, 0.0);',
    '    sky += vec3(0.03, 0.1, 0.14) * exp(-(uv.y - horizon) * 12.0) * 0.5;',
    '    vec3 col = sky + a;',
    '    col = col / (1.0 + col * 0.35);',
    '    gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);',
    '  } else {',
    '    float depth = horizon - uv.y;',
    '    float wave = sin(uv.y * 120.0 + t * 2.0 + noise(vec2(uv.x * 10.0, uv.y * 40.0 - t * 0.8)) * 3.0) * 0.004 * (0.6 + u_mid);',
    '    float waveX = (noise(vec2(uv.x * 14.0, uv.y * 55.0 + t * 1.1)) - 0.5) * 0.018;',
    '    vec2 ruv = vec2(uv.x + waveX + wave, horizon + depth * 1.12 + abs(wave) * 0.6);',
    '    vec3 refl = auroraSky(ruv, aspect, t, 1.0);',
    '    vec3 sea = mix(vec3(0.01, 0.032, 0.07), vec3(0.003, 0.008, 0.024), clamp(depth / horizon, 0.0, 1.0));',
    '    float shimv = max(noise(vec2(uv.x * aspect * 45.0 + t * 0.6, uv.y * 130.0 - t * 2.0)) - 0.72, 0.0) * 3.5;',
    '    sea += refl * (0.85 - 0.38 * clamp(depth / horizon, 0.0, 1.0));',
    '    sea += vec3(0.2, 0.65, 0.8) * shimv * shimv * 0.22;',
    '    sea += vec3(0.08, 0.3, 0.42) * exp(-depth * 120.0) * 0.6;',
    '    gl_FragColor = vec4(clamp(sea, 0.0, 1.0), 1.0);',
    '  }',
    '}'
  ].join('\n');

  var FRAG_SRCS = { gl_nebula: FS_NEBULA, gl_tunnel: FS_TUNNEL, gl_prism_ring: FS_PRISM, gl_aurora: FS_AURORA };

  var canvas = document.getElementById('bmGlVizCanvas');
  if (!canvas){
    var stEl = document.getElementById('fxStage');
    canvas = document.createElement('canvas');
    canvas.id = 'bmGlVizCanvas';
    if (stEl) stEl.appendChild(canvas); else document.body.appendChild(canvas);
  }

  var gl = null, quadBuf = null, specTex = null;
  var progs = {};        // style -> { prog, locs }
  var progErrors = {};   // style -> error string
  var linkOk = {};       // style -> bool
  var specArr = new Uint8Array(64);

  var state = {
    supported: true,
    active: false,
    hostOverride: false,
    style: 'off',         // 用户选择或自动规则的目标：off/auto/4款ID
    currentStyle: 'gl_nebula',
    autoIdx: 0,
    autoAt: 0,
    autoPeriod: 30,       // 自动轮播间隔（秒）
    manualPick: null,     // null=未手动指定（遵循自动规则）；用户选过则为具体值
    rafId: 0,
    lastFrameTs: 0,
    bass: 0.2, mid: 0.2, high: 0.15, beat: 0, prevBass: 0,
    liveMix: 0,
    startPerf: performance.now(),
    blend: 'screen',
    opacity: 1
  };

  var prevEqForce = null, eqForceSet = false, lastAudioTryAt = 0;

  function initGl(){
    try{
      var opts = { alpha: false, antialias: false, depth: false, stencil: false, preserveDrawingBuffer: true, powerPreference: 'default' };
      gl = canvas.getContext('webgl', opts) || canvas.getContext('experimental-webgl', opts);
      if (!gl){ state.supported = false; canvas.style.display = 'none'; return false; }
      quadBuf = gl.createBuffer();
      gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1,-1, 1,-1, -1,1, 1,1]), gl.STATIC_DRAW);

      specTex = gl.createTexture();
      gl.bindTexture(gl.TEXTURE_2D, specTex);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.LINEAR);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
      gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
      for (var i = 0; i < 64; i++) specArr[i] = 70;
      gl.texImage2D(gl.TEXTURE_2D, 0, gl.LUMINANCE, 64, 1, 0, gl.LUMINANCE, gl.UNSIGNED_BYTE, specArr);
      return true;
    }catch(e){
      state.supported = false;
      canvas.style.display = 'none';
      return false;
    }
  }

  function compileShader(type, src){
    var s = gl.createShader(type);
    gl.shaderSource(s, src);
    gl.compileShader(s);
    if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)){
      var info = gl.getShaderInfoLog(s) || 'compile failed';
      gl.deleteShader(s);
      throw new Error(info);
    }
    return s;
  }

  function ensureProgram(styleId){
    if (!FRAG_SRCS[styleId]) styleId = 'gl_nebula';
    if (progs[styleId]) return progs[styleId];
    if (progErrors[styleId]) return null;
    if (!gl && !initGl()) return null;
    try{
      var vs = compileShader(gl.VERTEX_SHADER, VS_SRC);
      var fs = compileShader(gl.FRAGMENT_SHADER, FRAG_SRCS[styleId]);
      var p = gl.createProgram();
      gl.attachShader(p, vs);
      gl.attachShader(p, fs);
      gl.bindAttribLocation(p, 0, 'a_pos');
      gl.linkProgram(p);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      if (!gl.getProgramParameter(p, gl.LINK_STATUS)){
        var li = gl.getProgramInfoLog(p) || 'link failed';
        gl.deleteProgram(p);
        throw new Error(li);
      }
      var locs = {
        u_res: gl.getUniformLocation(p, 'u_res'),
        u_time: gl.getUniformLocation(p, 'u_time'),
        u_bass: gl.getUniformLocation(p, 'u_bass'),
        u_mid: gl.getUniformLocation(p, 'u_mid'),
        u_high: gl.getUniformLocation(p, 'u_high'),
        u_beat: gl.getUniformLocation(p, 'u_beat'),
        u_hue: gl.getUniformLocation(p, 'u_hue'),
        u_spec: gl.getUniformLocation(p, 'u_spec')
      };
      progs[styleId] = { prog: p, locs: locs };
      linkOk[styleId] = true;
      return progs[styleId];
    }catch(e){
      progErrors[styleId] = String(e && e.message || e);
      linkOk[styleId] = false;
      return null;
    }
  }

  // 预编译全部 4 个着色器，提前发现编译问题（任一失败不影响其他风格）
  function precompileAll(){
    if (!gl && !initGl()) return;
    for (var i = 0; i < STYLES.length; i++) ensureProgram(STYLES[i]);
  }

  function avgRange(arr, a, b){
    var s = 0, n = 0;
    for (var i = Math.max(0, a); i < Math.min(arr.length, b); i++){ s += arr[i]; n++; }
    return n ? s / n : 0;
  }

  var beatEnv = 0, lastBeatAt = 0, smBass = 0.2, smMid = 0.2, smHigh = 0.15;

  function updateAudio(dt, t){
    var b = window.__bmLyrBridge || null;
    var analyser = b && b.fxAnalyserRef;
    var bins = b && b.fxBinsRef;
    var audio = document.getElementById('audio');
    var rawBass = 0, rawMid = 0, rawHigh = 0, maxBin = 0, hasLive = false;

    if (analyser && bins && bins.length){
      try{
        analyser.getByteFrequencyData(bins);
        rawBass = avgRange(bins, 1, 12) / 255;
        rawMid = avgRange(bins, 12, 90) / 255;
        rawHigh = avgRange(bins, 95, Math.min(bins.length, 320)) / 255;
        for (var k = 1; k < Math.min(bins.length, 400); k++) if (bins[k] > maxBin) maxBin = bins[k];
      }catch(e){}
    }
    hasLive = !!(audio && !audio.paused && !audio.ended && maxBin > 4);
    // 音频信号平滑淡入淡出（暂停或静音环境下也有柔和律动保底，绝不死板黑屏）
    state.liveMix += ((hasLive ? 1 : 0) - state.liveMix) * Math.min(1, dt * 3.5);
    var m = state.liveMix;

    /* W104：去纯时间正弦三频（无音频/暂停时的「呼吸」保底）；有音频时也门控到 ringBeat() 短促敲击，
       无拍点回到静态基线（W103 同一原则），连续频谱平滑不再直接推着环缓慢胀缩 */
    var _knockV = 0;
    try{
      var _bxV = window.__bmCoverFxW21;
      var _rbV = (_bxV && typeof _bxV.ringBeat === 'function') ? _bxV.ringBeat() : null;
      if (_rbV && _rbV.on) _knockV = Math.min(1, Math.max(0, _rbV.env || 0));
    }catch(_e){}
    var targetBass = 0.16 + rawBass * 0.84 * _knockV * m;
    var targetMid = 0.16 + rawMid * 0.84 * _knockV * m;
    var targetHigh = 0.15 + rawHigh * 0.85 * _knockV * m;
    smBass += (targetBass - smBass) * Math.min(1, dt * 12);
    smMid += (targetMid - smMid) * Math.min(1, dt * 12);
    smHigh += (targetHigh - smHigh) * Math.min(1, dt * 12);

    // 鼓点瞬态检测：低频差分突增触发脉冲包络并指数衰减
    var nowMs = performance.now();
    if (hasLive && rawBass - state.prevBass > 0.045 && rawBass > 0.14 && nowMs - lastBeatAt > 170){
      beatEnv = Math.min(1, beatEnv + 0.85 + (rawBass - state.prevBass) * 2.0);
      lastBeatAt = nowMs;
    }
    state.prevBass = rawBass;
    beatEnv *= Math.exp(-dt * 6.5);
    // W104：去纯时间「环境呼吸节拍」（sin(t*2.4)^8），无拍点严格静置
    state.beat = Math.min(1, beatEnv * _knockV * m);
    state.bass = smBass; state.mid = smMid; state.high = smHigh;

    // 64 点频谱重采样（对数分布让低频节奏与高频细节更均衡）
    for (var i = 0; i < 64; i++){
      var tx = i / 63;
      var val = 0;
      if (analyser && bins && bins.length){
        var lo = Math.floor(1 + Math.pow(tx, 1.75) * (bins.length * 0.68));
        var hi = Math.max(lo + 1, Math.floor(1 + Math.pow((i + 1) / 63, 1.75) * (bins.length * 0.68)));
        val = avgRange(bins, lo, hi) / 255;
      }
      var amb = (90 + 55 * Math.sin(i * 0.28) + 35 * Math.sin(i * 0.73) + 20 * Math.cos(i * 1.3)) / 255; /* W104：去时变正弦 */
      var mixV = Math.max(0.04, Math.min(1, (val * m + amb * (1 - m)) * _knockV + 0.04 * (1 - _knockV)));
      specArr[i] = Math.round(mixV * 255);
    }
  }

  function fitCanvas(){
    var cw = canvas.clientWidth || canvas.parentElement && canvas.parentElement.clientWidth || window.innerWidth || 1280;
    var ch = canvas.clientHeight || canvas.parentElement && canvas.parentElement.clientHeight || window.innerHeight || 720;
    var dpr = Math.min(1, window.devicePixelRatio || 1);
    var w = Math.max(64, Math.min(1920, Math.round(cw * dpr)));
    var h = Math.max(64, Math.min(1080, Math.round(ch * dpr)));
    if (canvas.width !== w || canvas.height !== h){
      canvas.width = w;
      canvas.height = h;
    }
  }

  function drawFrame(styleOverride, nowMs){
    if (!state.supported) return false;
    var stg = styleOverride || state.currentStyle || 'gl_nebula';
    var entry = ensureProgram(stg);
    if (!entry) return false;
    fitCanvas();
    var t = (nowMs || performance.now()) - state.startPerf;
    var ts = typeof t === 'number' ? t : 0;
    var tSec = ts / 1000;

    var dt = state.lastFrameTs ? Math.max(0.001, Math.min(0.1, (nowMs - state.lastFrameTs) / 1000)) : 0.016;
    state.lastFrameTs = nowMs || performance.now();
    updateAudio(dt, tSec);

    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.useProgram(entry.prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, quadBuf);
    gl.enableVertexAttribArray(0);
    gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);

    gl.activeTexture(gl.TEXTURE0);
    gl.bindTexture(gl.TEXTURE_2D, specTex);
    gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 64, 1, gl.LUMINANCE, gl.UNSIGNED_BYTE, specArr);
    gl.uniform1i(entry.locs.u_spec, 0);

    gl.uniform2f(entry.locs.u_res, canvas.width, canvas.height);
    gl.uniform1f(entry.locs.u_time, tSec);
    gl.uniform1f(entry.locs.u_bass, state.bass);
    gl.uniform1f(entry.locs.u_mid, state.mid);
    gl.uniform1f(entry.locs.u_high, state.high);
    gl.uniform1f(entry.locs.u_beat, state.beat);
    gl.uniform1f(entry.locs.u_hue, 0.0); /* W104：去色相慢漂移 */

    gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
    return true;
  }

  function resolveTargetStyle(){
    if (state.style === 'auto'){
      var idx = state.autoIdx % STYLES.length;
      return STYLES[idx];
    }
    if (STYLES.indexOf(state.style) >= 0) return state.style;
    return null;
  }

  function ensureAudioForViz(){
    var now = performance.now();
    if (now - lastAudioTryAt < 2000) return;
    lastAudioTryAt = now;
    try{
      var b = window.__bmLyrBridge;
      if (!b) return;
      if (!b.fxAnalyserRef){
        if (!eqForceSet){ prevEqForce = !!window.__bmEqForceAudio; window.__bmEqForceAudio = true; eqForceSet = true; }
        if (b.ensureFxAudioExt) b.ensureFxAudioExt();
      }
    }catch(e){}
  }

  function updateBlendMode(){
    var st = document.getElementById('fxStage');
    var mvOn = st && (st.classList.contains('fxb-mv') || st.classList.contains('fxb-mvblur') || st.classList.contains('fxb-wallpaper'));
    canvas.style.mixBlendMode = 'screen';
    state.blend = 'screen';
    state.opacity = mvOn ? (st.classList.contains('fxb-mv') ? 0.84 : 0.95) : 1.0;
    canvas.style.opacity = String(state.opacity);
  }

  function rafLoop(now){
    state.rafId = 0;
    if (!state.active || !state.supported) return;
    if (document.hidden && !window.__bmUniKaraPopActive){ return; }

    // 自动轮播每 30s 切换一款
    if (state.style === 'auto'){
      var elapsed = (now - state.autoAt) / 1000;
      if (elapsed >= state.autoPeriod){
        state.autoAt = now;
        state.autoIdx = (state.autoIdx + 1) % STYLES.length;
      }
    }
    state.currentStyle = resolveTargetStyle() || 'gl_nebula';

    var minDelta = IS_WP ? (1000 / 32) : (1000 / 60);
    if (!state._lastDraw || now - state._lastDraw >= minDelta - 0.8){
      state._lastDraw = now;
      drawFrame(state.currentStyle, now);
    }
    state.rafId = requestAnimationFrame(rafLoop);
  }

  function activate(style){
    if (!state.supported){
      if (!initGl()) return false;
      precompileAll();
    }
    if (!gl) return false;
    state.style = style || state.style || 'auto';
    var rs = resolveTargetStyle();
    if (rs){ state.currentStyle = rs; if (style !== 'auto' || state.style !== 'auto') state.autoIdx = Math.max(0, STYLES.indexOf(rs)); }
    if (!state.autoAt) state.autoAt = performance.now();
    if (!state.active){
      state.active = true;
      state._lastDraw = 0;
      canvas.style.display = 'block';
      window.__pmGlFxSuspend2D = false;
      // 不清空也不隐藏老 2D 画布（#coverFx / #bgFx 由 2D 循环独立绘制，新老特效可叠加共存）
      var st = document.getElementById('fxStage');
      if (st) st.classList.remove('pm-gl-on');
    }
    try{
      var mvW = document.getElementById('mvWin');
      var stgE = document.getElementById('fxStage');
      var ktvHolds = mvW && canvas.parentElement === mvW && mvW.classList.contains('on') && !(window.__bmUniKaraActive === false);
      var inKtvBody = canvas.parentElement && canvas.parentElement.id === 'mvBody';
      var stageOpen = stgE && stgE.classList.contains('on');
      if (inKtvBody){ /* K歌窗托管中，不搬 */ }
      else if (stageOpen){
        if (canvas.parentElement !== stgE) stgE.appendChild(canvas);
        canvas.style.position = 'absolute'; canvas.style.left = '0'; canvas.style.top = '0'; canvas.style.width = '100%'; canvas.style.height = '100%';
        canvas.style.zIndex = '2';
      } else {
        // 主页自由听歌显式开启 WebGL：放到 body 背景层可见位置，不被隐藏的 #fxStage 遮住
        if (canvas.parentElement !== document.body) document.body.appendChild(canvas);
        canvas.style.position = 'fixed'; canvas.style.left = '0'; canvas.style.top = '0'; canvas.style.width = '100vw'; canvas.style.height = '100vh';
        canvas.style.zIndex = '1'; canvas.style.pointerEvents = 'none';
      }
    }catch(e){}
    updateBlendMode();
    ensureAudioForViz();
    // 立即绘制一帧，避免用户切换后等下一帧空窗
    drawFrame(state.currentStyle, performance.now());
    if (!state.rafId && (!document.hidden || window.__bmUniKaraPopActive)) state.rafId = requestAnimationFrame(rafLoop);
    return true;
  }

  function deactivate(){
    state.active = false;
    if (state.rafId){ cancelAnimationFrame(state.rafId); state.rafId = 0; }
    canvas.style.display = 'none';
    var st = document.getElementById('fxStage');
    if (st) st.classList.remove('pm-gl-on');
    window.__pmGlFxSuspend2D = false;
    try{ if (window.__bmLyrBridge && window.__bmLyrBridge.resumeFx2DExt) window.__bmLyrBridge.resumeFx2DExt(); }catch(e){}
    if (eqForceSet){
      try{ window.__bmEqForceAudio = prevEqForce; }catch(e){}
      eqForceSet = false;
    }
  }

  function syncSelectValue(val){
    var sel = document.getElementById('glVizSel');
    if (sel){
      sel.value = val;
      try{ if (window.__bmLyrBridge && window.__bmLyrBridge.refreshGsExt) window.__bmLyrBridge.refreshGsExt(); }catch(e){}
    }
  }

  function lyricsHiddenNow(){
    var st = document.getElementById('fxStage');
    var b = window.__bmLyrBridge;
    if (st && (st.classList.contains('pm-lyrics-off') || st.classList.contains('fxs-lyrics-off'))) return true;
    if (document.body && document.body.classList.contains('pm-mode-lyric-off')) return true;
    if (b && typeof b.lyricShownNow === 'boolean' && !b.lyricShownNow) return true;
    return false;
  }

  function shouldAutoEnable(){
    var mode = window.__bmPlayMode || 'normal';
    var st = document.getElementById('fxStage');
    var stageOn = !!(st && st.classList.contains('on'));
    var isDesktopWp = IS_WP || (document.body && (document.body.classList.contains('bm-wp-mode') || document.body.classList.contains('screensaver-mode')));
    var lyrHidden = lyricsHiddenNow();

    if (mode === 'wallpaper'){
      // 屏保歌单模式：MV + WebGL 纯享视觉，始终自动开（不强开歌词）
      return true;
    }
    if (mode === 'karaoke_hardsub'){
      // 硬字幕 K歌：全屏舞台/桌面壁纸下无程序歌词时自动开炫酷背景衬托硬字幕画面
      return (stageOn || isDesktopWp) && lyrHidden;
    }
    // 自由听歌（主页 normal）不自动强开 WebGL，保留用户选择的 2D 老特效；只有桌面壁纸模式显式处于壁纸时才自动补视觉
    return IS_WP && lyrHidden;
  }

  function applyAutoRule(){
    if (state.hostOverride){
      if (state.style === 'off') state.style = (state.manualPick && state.manualPick !== 'off') ? state.manualPick : 'auto';
      if (!state.active) activate(state.style);
      else if (!state.rafId && (!document.hidden || window.__bmUniKaraPopActive)) state.rafId = requestAnimationFrame(rafLoop);
      return;
    }
    if (state.manualPick != null){
      if (state.manualPick === 'off'){
        state.style = 'off';
        deactivate();
      } else if (state.manualPick === 'auto'){
        state.style = 'auto';
        if (!state.active) activate('auto');
        else if (!state.rafId && (!document.hidden || window.__bmUniKaraPopActive)) state.rafId = requestAnimationFrame(rafLoop);
      } else {
        state.style = state.manualPick;
        if (!state.active) activate(state.style);
        else {
          state.currentStyle = state.manualPick;
          if (!state.rafId && (!document.hidden || window.__bmUniKaraPopActive)) state.rafId = requestAnimationFrame(rafLoop);
        }
      }
      return;
    }
    if (shouldAutoEnable()){
      if (!state.active || state.style === 'off'){
        state.autoAt = performance.now();
        state.style = 'auto';
        activate('auto');
        syncSelectValue('auto');
      }
    } else {
      if (state.active){
        deactivate();
        state.style = 'off';
        syncSelectValue('off');
      }
    }
  }

  /* 公开 API */
  window.bmGlViz = {
    STYLES: STYLES.slice(),
    setStyle: function(v, manual){
      var selVal = v || 'off';
      if (manual !== false) state.manualPick = selVal;
      syncSelectValue(selVal);
      state.autoAt = performance.now();
      if (selVal === 'off'){
        state.style = 'off';
        deactivate();
      } else if (selVal === 'auto'){
        state.style = 'auto';
        state.autoAt = performance.now();
        activate('auto');
      } else {
        state.style = selVal;
        state.autoIdx = Math.max(0, STYLES.indexOf(selVal));
        activate(selVal);
      }
      return state.style;
    },
    setManual: function(v){ return this.setStyle(v, true); },
    clearManual: function(){ state.manualPick = null; applyAutoRule(); },
    getManual: function(){ return state.manualPick; },
    enableAuto: function(){ state.manualPick = 'auto'; state.autoAt = performance.now(); state.style = 'auto'; activate('auto'); syncSelectValue('auto'); },
    disable: function(){ deactivate(); },
    setHostOverride: function(on){ state.hostOverride = !!on; if (on) applyAutoRule(); },
    setManual: function(v){ state.manualPick = v; },
    stopAuto: function(){ state.manualPick = 'off'; state.style = 'off'; deactivate(); syncSelectValue('off'); },
    drawNow: function(styleId){
      if (styleId){
        state.currentStyle = styleId;
        state.style = styleId;
      }
      if (!state.currentStyle || state.currentStyle === 'off' || state.currentStyle === 'auto') state.currentStyle = resolveTargetStyle() || 'gl_nebula';
      state._lastDraw = performance.now();
      return drawFrame(state.currentStyle, performance.now());
    },
    resize: function(){ fitCanvas(); },
    setAutoPeriod: function(s){ state.autoPeriod = Math.max(0.5, Number(s) || 30); return state.autoPeriod; },
    getContext: function(){ if (!gl) initGl(); return gl; },
    getState: function(){
      return {
        supported: state.supported, active: state.active, style: state.style, currentStyle: state.currentStyle,
        manualPick: state.manualPick, rafRunning: !!state.rafId, blend: state.blend, opacity: state.opacity,
        linkOk: Object.assign({}, linkOk), progErrors: Object.assign({}, progErrors),
        width: canvas.width, height: canvas.height, visible: canvas.style.display !== 'none'
      };
    },
    readPixelsSample: function(styleId){
      // 同步绘制指定风格并采样多个像素点返回 RGB（便于无头自动化验证非全黑且有色彩差异）
      if (styleId) this.drawNow(styleId);
      else this.drawNow();
      if (!gl) return { err: 'no gl' };
      var w = canvas.width, h = canvas.height;
      var pts = [[0.5,0.5],[0.3,0.5],[0.7,0.5],[0.5,0.28],[0.5,0.75],[0.22,0.25],[0.8,0.78]];
      var out = [];
      var buf = new Uint8Array(4);
      gl.bindFramebuffer(gl.FRAMEBUFFER, null);
      for (var i = 0; i < pts.length; i++){
        var x = Math.floor(pts[i][0] * w), y = Math.floor(pts[i][1] * h);
        gl.readPixels(x, y, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, buf);
        out.push([buf[0], buf[1], buf[2]]);
      }
      return { pixels: out, glError: gl.getError(), w: w, h: h, style: state.currentStyle };
    }
  };

  // 事件与自动规则定时心跳
  var sel = document.getElementById('glVizSel');
  function isWebGlVal(v){ return v === 'off' || v === 'auto' || STYLES.indexOf(v) >= 0; }
  function populateClassic2D(){
    if (!sel || document.getElementById('pmClassic2DGroup')) return;
    var bg = document.getElementById('fxBgArtSel');
    if (!bg || !bg.options.length) return;
    var og = document.createElement('optgroup');
    og.id = 'pmClassic2DGroup'; og.label = '经典 2D 律动特效';
    for (var i = 0; i < bg.options.length; i++){
      var op = document.createElement('option');
      op.value = bg.options[i].value;
      op.textContent = bg.options[i].textContent;
      og.appendChild(op);
    }
    sel.appendChild(og);
  }
  if (sel){
    populateClassic2D();
    setTimeout(populateClassic2D, 1500);
    sel.addEventListener('change', function(){
      var v = sel.value;
      if (isWebGlVal(v)){
        window.bmGlViz.setStyle(v, true);
      } else {
        // 选经典 2D 特效：关掉并锁定 WebGL，激活对应的 2D 背景特效并同步按钮标签
        window.bmGlViz.stopAuto();
        var bg = document.getElementById('fxBgArtSel');
        if (bg){ bg.value = v; bg.dispatchEvent(new Event('change', { bubbles: true })); }
        sel.value = v;
        syncSelectValue(v);
      }
    });
    // 用户在全屏直接改「背景特效款式 / 外圈特效款式」时，同步关闭盖在上面的 WebGL，保证选什么立刻看到什么
    var bgSel = document.getElementById('fxBgArtSel');
    if (bgSel) bgSel.addEventListener('change', function(){
      if (bgSel.value){
        if (window.bmGlViz.getState().active) window.bmGlViz.stopAuto();
        sel.value = bgSel.value;
        syncSelectValue(bgSel.value);
      }
    });
    var stArtSel = document.getElementById('fxStageArtSel');
    if (stArtSel) stArtSel.addEventListener('change', function(){
      if (window.bmGlViz.getState().active){
        window.bmGlViz.stopAuto();
      }
    });
  }
  window.addEventListener('bm-playmode-change', function(){
    // 保留用户手动选定的特效，绝不因切换工作模式把手动选择清成自动轮播
    state.autoAt = performance.now();
    applyAutoRule();
  });
  document.addEventListener('visibilitychange', function(){
    if (!document.hidden && state.active && !state.rafId){
      state._lastDraw = 0;
      state.rafId = requestAnimationFrame(rafLoop);
    }
  });
  window.addEventListener('resize', function(){ if (state.active) fitCanvas(); });
  document.addEventListener('fullscreenchange', function(){ if (state.active) setTimeout(applyAutoRule, 120); });

  precompileAll();
  setInterval(applyAutoRule, 800);
  // 桌面壁纸页启动即按规则检查一次
  setTimeout(applyAutoRule, 1200);
})();
