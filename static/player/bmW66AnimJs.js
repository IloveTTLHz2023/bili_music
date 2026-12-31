
/* W66-ANIM：统一动画帧调度器 + 动画参数 + 120fps 支持
   ---------------------------------------------------------------------------
   1) 唯一主循环：window.__bmAnim 内部只有一个主 rAF；页面里的常驻动画循环（歌词扫色 --p / 歌词节拍 --bp /
      歌词自动滚动 / W18 浮层几何跟随 / W27 浮层对齐 / W21 封面节拍 / 弹幕 / MV 同步 / 曲名跑马灯 / 超分 /
      标题跑马灯 / W45 跑马灯）统一注册成 tick，由主循环按各自频率/优先级/可见性/画质档调度；
      所有时间相关计算用真实 dt，不假设 60fps 固定步长。
   2) 参数（localStorage bm_anim_prefs_v1；控制台 window.__bmAnim.get()/set({...})/reset()）：
      fpsTarget         'auto' | '30' | '60' | '120'   默认 'auto'（按显示器刷新率，最高 120）
      quality           'saver' | 'balanced' | 'ultra' 默认 'balanced'（= W64 观感与占用）
      beatStrength      0..200 %  默认 100（歌词节拍 --bp 幅度）
      moodSpeed         30..300 % 默认 100（情绪色变化速度：写色频率 + autoHue 过渡时间常数）
      sweepRate         25..200 % 默认 100（主歌词扫色 --p 更新频率）
      lyricScrollSmooth 40..400 ms 默认 150（歌词自动滚动指数阻尼时间常数）
   3) 画质档（同时写回 window.__bmW64Perf，保持 W64 降频语义可配置且默认不劣化）：
      saver    : 主循环≤60 · 特效≤30fps · hue 100ms · fxIdle 100ms · beat 66ms · sweep 66ms · beatQ 24 · ring 采样×0.5 · 画布分辨率×0.75
      balanced : 主循环≤120(受刷新率限制) · 特效≤60fps · hue 66ms · fxIdle 66ms · beat 33ms · sweep 33ms · beatQ 40 · ring 采样×1 · 画布×1
      ultra    : 主循环≤120 · 特效≤120fps · hue 33ms · fxIdle 33ms · beat 16ms · sweep 16ms · beatQ 60 · ring 采样×1.5 · 画布×1
   4) 120fps 生效条件：显示器刷新率≥100Hz（自动探测 rAF 间隔）且浏览器 rAF 按显示刷新回调；用户选 120 或 auto；
      画质档非省电；性能保护关闭时特效绘制才可到 120（性能保护开启时重型画布仍按 30/24 帧，与 W27 一致）；
      系统 prefers-reduced-motion 时最高 30 帧。不满足自动回落 60/30 并在设置面板与 status() 说明。
   5) 回滚：localStorage.removeItem('bm_anim_prefs_v1') 或 __bmAnim.reset()；W64 旧开关 window.__bmW64Perf 仍可直接改。
*/
(function(){
  'use strict';
  if (window.__bmAnim && window.__bmAnimCore) return;

  var LS_KEY = 'bm_anim_prefs_v1';
  var DEFAULTS = { fpsTarget: 'auto', quality: 'balanced', beatStrength: 100, moodSpeed: 100, sweepRate: 100, lyricScrollSmooth: 150 };
  var RANGES = { beatStrength: [0, 200], moodSpeed: [30, 300], sweepRate: [25, 200], lyricScrollSmooth: [40, 400] };
  var QUALITY = {
    saver:    { key: 'saver',    label: '省电', fpsCap: 60,  fxCap: 30,  hueMs: 100, fxIdleMs: 100, beatMs: 66, sweepMs: 66, beatQ: 24, ringScale: 0.5, canvasScale: 0.75 },
    balanced: { key: 'balanced', label: '均衡', fpsCap: 120, fxCap: 60,  hueMs: 66,  fxIdleMs: 66,  beatMs: 33, sweepMs: 33, beatQ: 40, ringScale: 1,   canvasScale: 1 },
    ultra:    { key: 'ultra',    label: '极致', fpsCap: 120, fxCap: 120, hueMs: 33,  fxIdleMs: 33,  beatMs: 16, sweepMs: 16, beatQ: 60, ringScale: 1.5, canvasScale: 1 }
  };

  function clampNum(v, lo, hi, def){
    var n = Number(v);
    if (!isFinite(n)) n = def;
    if (n < lo) n = lo;
    if (n > hi) n = hi;
    return Math.round(n);
  }
  function normalizePrefs(raw){
    raw = (raw && typeof raw === 'object') ? raw : {};
    var out = {};
    var ft = String(raw.fpsTarget == null ? DEFAULTS.fpsTarget : raw.fpsTarget);
    out.fpsTarget = (ft === '30' || ft === '60' || ft === '120' || ft === 'auto') ? ft : DEFAULTS.fpsTarget;
    var q = String(raw.quality == null ? DEFAULTS.quality : raw.quality);
    out.quality = QUALITY[q] ? q : DEFAULTS.quality;
    out.beatStrength = clampNum(raw.beatStrength == null ? DEFAULTS.beatStrength : raw.beatStrength, RANGES.beatStrength[0], RANGES.beatStrength[1], DEFAULTS.beatStrength);
    out.moodSpeed = clampNum(raw.moodSpeed == null ? DEFAULTS.moodSpeed : raw.moodSpeed, RANGES.moodSpeed[0], RANGES.moodSpeed[1], DEFAULTS.moodSpeed);
    out.sweepRate = clampNum(raw.sweepRate == null ? DEFAULTS.sweepRate : raw.sweepRate, RANGES.sweepRate[0], RANGES.sweepRate[1], DEFAULTS.sweepRate);
    out.lyricScrollSmooth = clampNum(raw.lyricScrollSmooth == null ? DEFAULTS.lyricScrollSmooth : raw.lyricScrollSmooth, RANGES.lyricScrollSmooth[0], RANGES.lyricScrollSmooth[1], DEFAULTS.lyricScrollSmooth);
    return out;
  }

  /* ---------------- 纯调度器（可在 Node 假 rAF 环境单独测试） ---------------- */
  function createScheduler(env){
    env = env || {};
    var raf = env.raf || function(){ return 0; };
    var caf = env.caf || function(){};
    var nowFn = env.now || function(){ return (typeof performance !== 'undefined' && performance.now) ? performance.now() : Date.now(); };
    var isHidden = env.isHidden || function(){ return false; };
    var ticks = [];
    var running = false, rafId = 0, lastFrameTs = 0, lastDt = 0, frameCount = 0, rafRequests = 0, lastErrors = 0;
    var fps = 60, fpsWin = { t0: 0, n: 0, fps: 0 };
    function find(name){ for (var i = 0; i < ticks.length; i++) if (ticks[i].name === name) return ticks[i]; return null; }
    function minGap(){ return fps > 0 ? (1000 / fps - 0.35) : 0; }
    function tickInterval(tk, t){
      var v = 0;
      try{
        if (typeof tk.getInterval === 'function') v = Number(tk.getInterval(t));
        else if (tk.hz > 0) v = 1000 / tk.hz;
        else if (tk.ms != null) v = Number(tk.ms);
      }catch(e){ v = 0; }
      return (isFinite(v) && v > 0) ? v : 0;
    }
    function schedule(){
      if (rafId || !running) return;
      rafRequests++;
      try{ rafId = raf(frame); }catch(e){ rafId = 0; running = false; }
      if (!rafId) running = false;
    }
    function frame(ts){
      rafId = 0;
      if (!running) return;
      if (isHidden()){ running = false; return; }
      var t = (typeof ts === 'number' && isFinite(ts)) ? ts : nowFn();
      var gap = minGap();
      if (gap > 0 && lastFrameTs && (t - lastFrameTs) < gap){ schedule(); return; }
      var dt = lastFrameTs ? Math.max(0.001, Math.min(0.25, (t - lastFrameTs) / 1000)) : (1 / Math.max(1, fps || 60));
      lastFrameTs = t; lastDt = dt; frameCount++;
      fpsWin.n++;
      if (!fpsWin.t0) fpsWin.t0 = t;
      if (t - fpsWin.t0 >= 1000){ fpsWin.fps = Math.round(fpsWin.n * 1000 / (t - fpsWin.t0)); fpsWin.n = 0; fpsWin.t0 = t; }
      var any = false;
      var list = ticks.slice();
      for (var i = 0; i < list.length; i++){
        var tk = list[i];
        if (!tk.enabled) continue;
        if (tk.when){ try{ if (!tk.when(t, dt)) continue; }catch(e){ continue; } }
        var iv = tickInterval(tk, t);
        if (iv > 0 && tk.last && (t - tk.last) < (iv - 0.5)){ any = true; continue; }
        tk.last = t; tk.runs++;
        var res;
        try{ res = tk.fn(t, dt, { frame: frameCount, fps: fps, rafRequests: rafRequests }); }
        catch(err){
          tk.errors++; lastErrors++;
          try{ if (env.onError) env.onError(err, tk.name); else if (typeof console !== 'undefined') console.warn('[bmAnim] tick ' + tk.name + ':', err); }catch(e2){}
        }
        if (res === false) tk.enabled = false;
        any = true;
      }
      if (running && any) schedule();
      else running = false;
    }
    function wake(name){
      if (name){ var tk = find(name); if (tk){ tk.enabled = true; tk.last = 0; } }
      if (isHidden()) return false;
      running = true;
      schedule();
      return true;
    }
    function register(name, fn, opts){
      if (typeof fn !== 'function') return function(){};
      opts = opts || {};
      var tk = find(name);
      if (tk){
        tk.fn = fn; tk.when = opts.when || null; tk.hz = opts.hz || 0;
        tk.ms = (opts.ms != null) ? opts.ms : null; tk.getInterval = opts.getInterval || null;
        tk.priority = opts.priority || 0; tk.enabled = opts.enabled !== false; tk.last = 0;
      } else {
        tk = { name: name, fn: fn, when: opts.when || null, hz: opts.hz || 0, ms: (opts.ms != null) ? opts.ms : null, getInterval: opts.getInterval || null, priority: opts.priority || 0, enabled: opts.enabled !== false, runs: 0, errors: 0, last: 0 };
        ticks.push(tk);
        ticks.sort(function(a, b){ return (b.priority || 0) - (a.priority || 0); });
      }
      wake(name);
      return function(){ tk.enabled = false; };
    }
    function enable(name, on){
      var tk = find(name); if (!tk) return false;
      tk.enabled = (on !== false);
      if (tk.enabled){ tk.last = 0; wake(); }
      return tk.enabled;
    }
    function setFps(v){
      var n = Number(v);
      if (isFinite(n) && n >= 0) fps = n;
      return fps;
    }
    function stop(){
      running = false;
      if (rafId && caf){ try{ caf(rafId); }catch(e){} }
      rafId = 0;
    }
    function stats(){
      var arr = [];
      for (var i = 0; i < ticks.length; i++){
        var tk = ticks[i];
        arr.push({ name: tk.name, enabled: !!tk.enabled, runs: tk.runs, errors: tk.errors, last: tk.last, priority: tk.priority || 0 });
      }
      return { running: running, rafPending: !!rafId, rafRequests: rafRequests, frames: frameCount, fps: fpsWin.fps, targetFps: fps, lastDt: lastDt, errors: lastErrors, ticks: arr };
    }
    function isRegistered(name){ return !!find(name); }
    function tickList(){ var a = []; for (var i = 0; i < ticks.length; i++) a.push(ticks[i].name); return a; }
    return { register: register, subscribe: register, enable: enable, wake: wake, disable: function(name){ return enable(name, false); }, setFps: setFps, stop: stop, stats: stats, isRegistered: isRegistered, tickList: tickList, _frame: frame, _find: find };
  }

  /* ---------------- 偏好持久化 ---------------- */
  function loadPrefs(){
    var raw = null;
    try{ var s = window.localStorage && window.localStorage.getItem(LS_KEY); if (s) raw = JSON.parse(s); }catch(e){ raw = null; }
    return normalizePrefs(raw || {});
  }
  function savePrefs(){
    try{ if (window.localStorage) window.localStorage.setItem(LS_KEY, JSON.stringify(prefs)); }catch(e){}
  }

  var prefs = loadPrefs();
  var scheduler = createScheduler({
    raf: function(cb){ return (typeof window.requestAnimationFrame === 'function') ? window.requestAnimationFrame(cb) : 0; },
    caf: function(id){ try{ if (typeof window.cancelAnimationFrame === 'function') window.cancelAnimationFrame(id); }catch(e){} },
    isHidden: function(){ try{ return !!(typeof document !== 'undefined' && document.hidden); }catch(e){ return false; } },
    onError: function(err, name){ try{ if (typeof console !== 'undefined' && console.warn) console.warn('[bmAnim] tick ' + name + ': ' + String(err && err.message || err)); }catch(e){} }
  });
  var probe = { done: false, last: 0, n: 0, samples: [] };
  var detectedHz = 0;
  var lastFallback = '';
  var listeners = [];

  function qtable(){ return QUALITY[prefs.quality] || QUALITY.balanced; }
  function matchMediaFn(q){ try{ return !!(window.matchMedia && window.matchMedia(q).matches); }catch(e){ return false; } }
  function reducedMotion(){ return matchMediaFn('(prefers-reduced-motion: reduce)'); }
  function guardCap(){
    try{
      var g = window.__bmPerfGuardState;
      if (!g || !g.enabled) return 0;
      return g.hot ? 24 : 30;
    }catch(e){ return 0; }
  }
  function computeFps(){
    var q = qtable();
    if (!probe.done){ return { fps: 0, requested: prefs.fpsTarget, detectedHz: detectedHz || 0, quality: prefs.quality, fallback: '', guardCap: guardCap(), reducedMotion: reducedMotion() }; }
    var req = prefs.fpsTarget;
    var base = (req === 'auto') ? (detectedHz || 60) : (Number(req) || 60);
    var fb = '';
    if (req === '120'){
      if (!detectedHz){ base = 60; fb = '尚未探测到显示器刷新率，120 帧暂按 60 回落'; }
      else if (detectedHz < 100){ base = 60; fb = '显示器刷新率约 ' + detectedHz + 'Hz（<120Hz），120 帧不可用，已回落 60'; }
    }
    if (req === 'auto' && detectedHz && detectedHz < 60) base = Math.max(30, detectedHz);
    if (base > 240) base = 240;
    if (q.fpsCap && base > q.fpsCap){
      if (req === '120' && q.fpsCap < 120) fb = '「' + q.label + '」画质档最高 ' + q.fpsCap + ' 帧，已回落 ' + q.fpsCap;
      base = q.fpsCap;
    }
    if (reducedMotion() && base > 30){ base = 30; fb = '系统已开启「减少动态效果」，帧率上限 30'; }
    var gcap = guardCap();
    if (gcap === 24 && base > 24){ base = 24; fb = '性能保护节流中，帧率上限 24'; }
    return { fps: Math.max(8, Math.round(base)), requested: req, detectedHz: detectedHz, quality: prefs.quality, fallback: fb, guardCap: gcap, reducedMotion: reducedMotion() };
  }
  function fxFps(){
    var info = computeFps();
    if (!probe.done) return 60;
    var q = qtable();
    var cap = q.fxCap || 60;
    var gcap = guardCap();
    if (gcap) cap = Math.min(cap, gcap);
    if (prefs.quality !== 'ultra'){ try{ var wf = Number(window.__PERF_FPS__) || 0; if (wf > 0) cap = Math.min(cap, wf); }catch(e){} }
    if (reducedMotion()) cap = Math.min(cap, 24);
    if (info.fps > 0) cap = Math.min(cap, info.fps);
    try{ if (window.__WP_MODE__) cap = Math.min(cap, 40); }catch(e){}
    return Math.max(8, Math.round(cap));
  }
  function applyToW64(){
    var q = qtable();
    var w = window.__bmW64Perf || (window.__bmW64Perf = {});
    w.hueMs = Math.max(0, Math.round(q.hueMs * 100 / Math.max(30, prefs.moodSpeed)));
    w.fxIdleMs = q.fxIdleMs;
    w.beatMs = q.beatMs;
    w.beatQ = q.beatQ;
    w.sweepMs = Math.max(0, Math.round(q.sweepMs * 100 / Math.max(25, prefs.sweepRate)));
    if (w.scrollGuard === undefined) w.scrollGuard = true;
  }
  function applyPrefs(){
    applyToW64();
    var info = computeFps();
    lastFallback = info.fallback || '';
    scheduler.setFps(info.fps);
    scheduler.wake();
    try{
      var b = document.body;
      if (b && b.dataset){
        b.dataset.bmAnimFps = String(info.fps || 0);
        b.dataset.bmAnimQuality = prefs.quality;
        b.dataset.bmAnimTarget = String(prefs.fpsTarget);
      }
    }catch(e){}
    syncUi();
    for (var i = 0; i < listeners.length; i++){ try{ listeners[i](get()); }catch(e){} }
  }
  function finishProbe(samples){
    probe.done = true;
    if (!samples || !samples.length){ detectedHz = 60; }
    else {
      var s = samples.slice().sort(function(a, b){ return a - b; });
      var med = s[Math.floor(s.length / 2)];
      var hz = 1000 / Math.max(1, med);
      var common = [30, 48, 50, 60, 75, 90, 100, 120, 144, 165, 180, 240];
      var best = 60, bd = 1e9;
      for (var i = 0; i < common.length; i++){ var d = Math.abs(common[i] - hz); if (d < bd){ bd = d; best = common[i]; } }
      detectedHz = (bd <= Math.max(2.5, best * 0.06)) ? best : Math.max(30, Math.min(240, Math.round(hz / 5) * 5));
    }
    applyPrefs();
  }

  /* ---------------- 设置面板注入 ---------------- */
  function cardHtml(sfx){
    return ''
      + '<div class="bm66-head"><b>🎞 动画与帧率</b><span class="bm66-st" data-bm66-status>探测显示器刷新率…</span></div>'
      + '<div class="bm66-row"><label for="bm66Fps' + sfx + '">目标帧率</label><select id="bm66Fps' + sfx + '" data-bm66="fpsTarget">'
      +   '<option value="auto">自动（按显示器刷新率，最高 120）</option><option value="30">30 帧（省电）</option><option value="60">60 帧</option><option value="120">120 帧（高刷）</option></select></div>'
      + '<div class="bm66-row"><label for="bm66Q' + sfx + '">画质 / 性能档</label><select id="bm66Q' + sfx + '" data-bm66="quality">'
      +   '<option value="saver">省电（特效 30 帧 · 低分辨率 · 采样减半）</option><option value="balanced">均衡（保持现状观感）</option><option value="ultra">极致（特效可到 120 帧 · 高采样）</option></select></div>'
      + '<div class="bm66-row"><label for="bm66Beat' + sfx + '">节拍强度</label><input type="range" id="bm66Beat' + sfx + '" data-bm66="beatStrength" min="0" max="200" step="10"><b data-bm66-v="beatStrength"></b></div>'
      + '<div class="bm66-row"><label for="bm66Mood' + sfx + '">情绪色变化速度</label><input type="range" id="bm66Mood' + sfx + '" data-bm66="moodSpeed" min="30" max="300" step="10"><b data-bm66-v="moodSpeed"></b></div>'
      + '<div class="bm66-row"><label for="bm66Sweep' + sfx + '">扫色频率</label><input type="range" id="bm66Sweep' + sfx + '" data-bm66="sweepRate" min="25" max="200" step="5"><b data-bm66-v="sweepRate"></b></div>'
      + '<div class="bm66-row"><label for="bm66Pan' + sfx + '">歌词滚动平滑</label><input type="range" id="bm66Pan' + sfx + '" data-bm66="lyricScrollSmooth" min="40" max="400" step="10"><b data-bm66-v="lyricScrollSmooth"></b></div>'
      + '<div class="bm66-fb" data-bm66-fb></div>'
      + '<div class="bm66-hint" data-bm66-hint>默认「自动 + 均衡」与之前性能优化后的观感/占用完全一致。120 帧需显示器 ≥120Hz、选「120 帧」或自动探测到高刷，且特效绘制要到 120 需关闭「性能保护」并选「极致」档；不支持时自动回落并在上方说明。</div>';
  }
  function bindCard(card){
    if (!card || card.__bm66Bound) return;
    card.__bm66Bound = true;
    function onEvt(e){
      var t = e && e.target;
      if (!t || !t.getAttribute) return;
      var key = t.getAttribute('data-bm66');
      if (!key) return;
      var val = t.value;
      if (key === 'fpsTarget' || key === 'quality'){ var o = {}; o[key] = val; set(o); }
      else { var o2 = {}; o2[key] = Number(val); set(o2); }
    }
    card.addEventListener('change', onEvt, false);
    card.addEventListener('input', onEvt, false);
  }
  function bindCards(){
    try{
      var cards = document.querySelectorAll('[data-bm66-card]');
      for (var i = 0; i < cards.length; i++) bindCard(cards[i]);
    }catch(e){}
  }
  function injectUi(){
    try{
      var uni = document.getElementById('bmW2UnifiedPanel');
      if (uni && !document.getElementById('bmW66AnimSec')){
        var sec = document.createElement('div');
        sec.id = 'bmW66AnimSec';
        sec.className = 'bm-w2-sec';
        sec.innerHTML = '<div class="bm-w2-sec-t">🎞 动画与帧率</div><div class="bm-w2-sec-b"><div class="bm66-card" data-bm66-card="U">' + cardHtml('U') + '</div></div>';
        uni.appendChild(sec);
      }
      var sp = document.getElementById('sysSetPop');
      if (sp && !document.getElementById('bmW66AnimCard')){
        var card = document.createElement('div');
        card.id = 'bmW66AnimCard';
        card.className = 'ss-card bm66-card';
        card.setAttribute('data-bm66-card', 'S');
        card.innerHTML = cardHtml('S');
        var anchor = sp.querySelector('.set-pop-sub') || sp.querySelector('.set-pop-title');
        if (anchor && anchor.nextSibling) sp.insertBefore(card, anchor.nextSibling);
        else sp.insertBefore(card, sp.firstChild);
      }
    }catch(e){}
    bindCards();
    syncUi();
  }
  function watchHosts(){
    try{
      var okU = !!(document.getElementById('bmW2UnifiedPanel') && document.getElementById('bmW66AnimSec'));
      var okS = !!(document.getElementById('sysSetPop') && document.getElementById('bmW66AnimCard'));
      if (okU && okS) return;
      if (window.__bm66AnimObserver || typeof MutationObserver === 'undefined') return;
      var ob = new MutationObserver(function(){
        try{
          injectUi();
          var a = !!(document.getElementById('bmW2UnifiedPanel') && document.getElementById('bmW66AnimSec'));
          var b = !!(document.getElementById('sysSetPop') && document.getElementById('bmW66AnimCard'));
          if (a && b){ ob.disconnect(); window.__bm66AnimObserver = null; }
        }catch(e){}
      });
      ob.observe(document.documentElement || document.body, { childList: true, subtree: true });
      window.__bm66AnimObserver = ob;
    }catch(e){}
  }
  function syncUi(){
    try{
      if (typeof document === 'undefined' || !document.querySelectorAll) return;
      var info = computeFps();
      var fpsTxt = probe.done ? (String(info.fps) + ' 帧') : '探测中';
      var stTxt = '屏 ' + (detectedHz ? (detectedHz + 'Hz') : '…') + ' · 主循环 ' + fpsTxt + ' · 特效 ' + fxFps() + ' 帧';
      var fbTxt = info.fallback || '';
      var cards = document.querySelectorAll('[data-bm66-card]');
      for (var i = 0; i < cards.length; i++){
        var c = cards[i];
        var sels = c.querySelectorAll('[data-bm66]');
        for (var j = 0; j < sels.length; j++){
          var el = sels[j];
          var k = el.getAttribute('data-bm66');
          if (k === 'fpsTarget' || k === 'quality'){ if (String(el.value) !== String(prefs[k])) el.value = String(prefs[k]); }
          else if (String(el.value) !== String(prefs[k])) el.value = String(prefs[k]);
        }
        var vs = c.querySelectorAll('[data-bm66-v]');
        for (var m = 0; m < vs.length; m++){
          var vEl = vs[m], vk = vEl.getAttribute('data-bm66-v');
          var unit = (vk === 'lyricScrollSmooth') ? 'ms' : '%';
          var txt = String(prefs[vk]) + unit;
          if (vEl.textContent !== txt) vEl.textContent = txt;
        }
        var st = c.querySelector('[data-bm66-status]');
        if (st && st.textContent !== stTxt) st.textContent = stTxt;
        var fb = c.querySelector('[data-bm66-fb]');
        if (fb && fb.textContent !== fbTxt) fb.textContent = fbTxt;
      }
    }catch(e){}
  }

  /* ---------------- 对外 API ---------------- */
  function get(){
    return { fpsTarget: prefs.fpsTarget, quality: prefs.quality, beatStrength: prefs.beatStrength, moodSpeed: prefs.moodSpeed, sweepRate: prefs.sweepRate, lyricScrollSmooth: prefs.lyricScrollSmooth };
  }
  function set(partial){
    if (!partial || typeof partial !== 'object') return get();
    var merged = {};
    for (var k in prefs) if (Object.prototype.hasOwnProperty.call(prefs, k)) merged[k] = prefs[k];
    for (var k2 in partial) if (Object.prototype.hasOwnProperty.call(partial, k2)) merged[k2] = partial[k2];
    prefs = normalizePrefs(merged);
    savePrefs();
    applyPrefs();
    return get();
  }
  function reset(){
    prefs = normalizePrefs({});
    try{ if (window.localStorage) window.localStorage.removeItem(LS_KEY); }catch(e){}
    applyPrefs();
    return get();
  }
  function w64Ms(key, def){
    try{
      var w = window.__bmW64Perf;
      if (w && w[key] != null && isFinite(Number(w[key]))) return Math.max(0, Number(w[key]));
    }catch(e){}
    return def;
  }
  function status(){
    var info = computeFps();
    return {
      version: 'w66-anim-1',
      prefs: get(),
      qualityTable: qtable(),
      detectedHz: detectedHz,
      probing: !probe.done,
      effective: info,
      fps: info.fps,
      fxDrawnFps: fxFps(),
      fallback: info.fallback,
      w64: (function(){ try{ return window.__bmW64Perf || null; }catch(e){ return null; } })(),
      guardCap: guardCap(),
      reducedMotion: reducedMotion(),
      scheduler: scheduler.stats(),
      w66Api: { hasRegister: true, tickCount: scheduler.tickList().length }
    };
  }

  window.__bmAnimCore = { createScheduler: createScheduler, normalizePrefs: normalizePrefs, DEFAULTS: DEFAULTS, RANGES: RANGES, QUALITY: QUALITY, LS_KEY: LS_KEY };
  window.__bmAnim = {
    version: 'w66-anim-1',
    LS_KEY: LS_KEY,
    DEFAULTS: DEFAULTS,
    RANGES: RANGES,
    QUALITY: QUALITY,
    get: get,
    set: set,
    reset: reset,
    status: status,
    stats: function(){ return scheduler.stats(); },
    register: function(name, fn, opts){ return scheduler.register(name, fn, opts); },
    subscribe: function(name, fn, opts){ return scheduler.register(name, fn, opts); },
    enable: function(name, on){ return scheduler.enable(name, on); },
    disable: function(name){ return scheduler.disable(name); },
    wake: function(name){ return scheduler.wake(name); },
    isRegistered: function(name){ return scheduler.isRegistered(name); },
    ticks: function(){ return scheduler.tickList(); },
    detectedHz: function(){ return detectedHz; },
    setDetectedHz: function(hz){ detectedHz = Math.max(0, Math.round(Number(hz) || 0)); probe.done = true; applyPrefs(); return detectedHz; },
    resolvedFps: function(){ return computeFps().fps; },
    fxFps: fxFps,
    beatStrength: function(){ return prefs.beatStrength / 100; },
    moodSpeed: function(){ return prefs.moodSpeed / 100; },
    sweepRate: function(){ return prefs.sweepRate / 100; },
    lyricScrollSmooth: function(){ return prefs.lyricScrollSmooth; },
    canvasScale: function(){ return qtable().canvasScale; },
    ringScale: function(){ return qtable().ringScale; },
    w64Ms: w64Ms,
    onChange: function(fn){ if (typeof fn === 'function'){ listeners.push(fn); return function(){ listeners = listeners.filter(function(x){ return x !== fn; }); }; } return function(){}; },
    injectUi: injectUi
  };

  /* 启动：先以不节流的主循环探测显示器刷新率（同一主 rAF，不额外开循环），探测完成后按参数设置节拍 */
  applyToW64();
  scheduler.setFps(0);
  scheduler.register('_probe', function(ts){
    if (probe.done) return false;
    if (probe.last){ var d = ts - probe.last; if (d > 2 && d < 60) probe.samples.push(d); }
    probe.last = ts; probe.n++;
    if (probe.n >= 45 || probe.samples.length >= 30){ finishProbe(probe.samples); return false; }
    return true;
  }, { priority: 100, ms: 0 });
  try{
    if (typeof document !== 'undefined' && document.addEventListener){
      document.addEventListener('visibilitychange', function(){
        try{ if (!document.hidden){ scheduler.wake(); } }catch(e){}
      }, false);
    }
  }catch(e){}
  try{
    if (typeof document !== 'undefined' && document.readyState === 'complete') setTimeout(injectUi, 0);
    else if (typeof document !== 'undefined' && document.addEventListener) document.addEventListener('DOMContentLoaded', function(){ injectUi(); setTimeout(injectUi, 300); setTimeout(injectUi, 1200); }, { once: true });
    setTimeout(injectUi, 300);
    setTimeout(injectUi, 1200);
    watchHosts();
  }catch(e){}
})();
