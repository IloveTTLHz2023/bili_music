
(function(){
  'use strict';
  if (window.__bmAutoVol && window.__bmAutoVol.__ready) return;
  var VERSION = 'w20av-1';
  var LS_KEY = 'bm_autovol_v1';
  var TICK_MS = 250;

  /* ---------------- 算法参数（dBFS：1.0 = 满刻度 RMS/峰值） ---------------- */
  var TARGET_DB = -18;       /* 目标短时响度（RMS） */
  var GATE_DB = -52;         /* 静音门限：低于此视为无节目声 → 保持当前增益（不放大底噪/间奏） */
  var DEADBAND_DB = 0.8;     /* 死区：|误差| 小于此不再追目标，避免微抖 */
  var GAIN_MIN = 0.25;       /* -12 dB */
  var GAIN_MAX = 4.0;        /* +12 dB */
  var PEAK_CEIL = 0.97;      /* 增益后估算峰值上限（≈ -0.26 dBFS），再交给限幅器兜底 */
  var TAU_UP = 1.2;          /* 提升（release）时间常数 s：偏慢，防抽吸 */
  var TAU_DOWN = 0.45;       /* 压低（attack）时间常数 s：适中 */
  var MIN_ELEM_VOL = 0.02;   /* 元素音量低于此不测量（避免除以极小值）；静音时同样保持 */
  var PROBE_FFT = 8192;      /* ≈170ms @48k / 186ms @44.1k 短时窗 */
  var LIM = { threshold: -3, knee: 0, ratio: 20, attack: 0.002, release: 0.15 };

  var ERRORS = [];
  function logErr(e){ try{ ERRORS.push(String((e && e.stack) || e).slice(0, 280)); if (ERRORS.length > 24) ERRORS.shift(); }catch(_){} }
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }

  var A = {
    on: false, chainOn: false,
    ctx: null, an: null, probe: null, gainNode: null, limiter: null, buf: null,
    curGain: 1, wantGain: 1, levelDb: -120, peakDb: -120,
    ticks: 0, holds: 0, lastTickAt: 0,
    timer: 0, revTimer: 0,
    destSet: [], redirected: [],          /* destSet：见过「直连 destination」的节点；redirected：当前被改接进自动链的节点 {node, mode} */
    mesAtLoad: (typeof window.__mesCount === 'number') ? window.__mesCount : -1
  };
  function addUnique(arr, node){ for (var i = 0; i < arr.length; i++){ if (arr[i] === node) return false; } arr.push(node); return true; }
  function removeNode(arr, node){ for (var i = arr.length - 1; i >= 0; i--){ if (arr[i] === node) arr.splice(i, 1); } }
  function redirIndex(node){ for (var i = 0; i < A.redirected.length; i++){ if (A.redirected[i].node === node) return i; } return -1; }
  function isRedirected(node){ return redirIndex(node) >= 0; }
  function removeRedir(node){ var i = redirIndex(node); if (i >= 0) A.redirected.splice(i, 1); }
  function isOurNode(n){ return !!n && (n === A.probe || n === A.gainNode || n === A.limiter); }

  /* ---------------- 基础访问（不触碰用户数据） ---------------- */
  function getAudio(){
    try{ if (typeof audio !== 'undefined' && audio) return audio; }catch(e){}
    return document.getElementById('audio');
  }
  function getCtx(){ try{ return window.__bmAudioCtx || null; }catch(e){ return null; } }
  /* 主播放器脚本在 IIFE 内：只能经 window 桥（__bmLyrBridge.fxAnalyserRef / ensureFxAudioExt）访问唯一 fxAnalyser / ensureAudioFx */
  function getFxAnalyser(){
    try{ if (window.__bmLyrBridge && window.__bmLyrBridge.fxAnalyserRef) return window.__bmLyrBridge.fxAnalyserRef; }catch(e){}
    return null;
  }
  function callEnsureAudioFx(){
    var prevForce = window.__bmEqForceAudio;
    window.__bmEqForceAudio = true;
    var ok = false;
    try{
      if (window.__bmLyrBridge && typeof window.__bmLyrBridge.ensureFxAudioExt === 'function') ok = !!window.__bmLyrBridge.ensureFxAudioExt();
    }catch(e){ logErr(e); }
    finally{ window.__bmEqForceAudio = prevForce; }
    return ok;
  }
  function clamp(v, lo, hi){ return v < lo ? lo : (v > hi ? hi : v); }
  function dbOf(x){ return 20 * Math.log10(Math.max(x, 1e-7)); }

  /* ---------------- 持久化（直写 localStorage，不触发 ui_prefs 同步，避免写用户数据） ---------------- */
  function loadLS(){
    var raw = null;
    try{ raw = localStorage.getItem(LS_KEY); }catch(e){}
    return raw === '1' || raw === 'true' || raw === '{"on":true}';
  }
  function saveLS(){ try{ if (window.__bmParams){ window.__bmParams.set('autoVol', !!A.on); return; } localStorage.setItem(LS_KEY, A.on ? '1' : '0'); }catch(e){} }

  /* =====================================================================
     1) 音频图接管（只在 destination 入口插桩，兼容既有链路 / W14 调音台 / 倒放）
        · 主脚本 IIFE：ensureAudioFx() → src → fxAnalyser → destination
        · W14 调音台脚本 #bmMixerScript 拿不到闭包内 fxAnalyser：均衡器关时 src → destination；开时 src → eq链 → destination
        · 倒放 #bmTempoScript：revGain → destination
        自动音量开启时：任何「连到 destination」的节点都改接 avProbe → avGain → avLimiter → destination（限幅器自身除外）；
        源节点 src 直连 destination 时改接回 fxAnalyser（保住频谱/可视化）。
        关闭时：断开内部链，把被改接的节点原样接回 destination，并保证 fxAnalyser → destination（即恢复原样）。
        复用唯一 fxActx / 唯一 MediaElementSource：不新建 AudioContext，不重复 createMediaElementSource。
     ===================================================================== */
  var GRAPH_PATCHED = false;
  function redirectTargetFor(node, an){
    /* 源节点直连 destination（W14 调音台旁路分支的老行为，只在均衡器关闭时发生）：还原为 源 → fxAnalyser（fxAnalyser 随后 → probe），频谱不丢 */
    if (node === window.__bmAudioSrcNode && an) return an;
    return A.probe;
  }
  function installGraphHooks(){
    if (GRAPH_PATCHED) return;
    var ANp = (window.AudioNode && window.AudioNode.prototype) || null;
    if (!ANp || typeof ANp.connect !== 'function' || typeof ANp.disconnect !== 'function') return;
    GRAPH_PATCHED = true;
    var origConnect = ANp.connect, origDisconnect = ANp.disconnect;
    ANp.connect = function(dst){
      try{
        var ctx = getCtx();
        if (ctx && dst === ctx.destination && !isOurNode(this)){
          if (A.on && A.chainOn && A.probe && A.limiter){
            var an = getFxAnalyser();
            var tgt = redirectTargetFor(this, an);
            if (tgt){
              if (!isRedirected(this)) A.redirected.push({ node: this, mode: (tgt === an ? 'an' : 'probe') });
              removeNode(A.destSet, this);
              return origConnect.call(this, tgt);
            }
          }
          if (!isRedirected(this)) addUnique(A.destSet, this);
        }
      }catch(e){ logErr(e); }
      return origConnect.apply(this, arguments);
    };
    ANp.disconnect = function(){
      try{
        var a0 = arguments.length ? arguments[0] : null;
        var ctx = getCtx();
        if (arguments.length === 0 || typeof a0 === 'number'){ removeNode(A.destSet, this); removeRedir(this); }
        else {
          if (ctx && a0 === ctx.destination) removeNode(A.destSet, this);
          if (A.probe && a0 === A.probe) removeRedir(this);
          if (a0 && a0 === getFxAnalyser()) removeRedir(this);
        }
      }catch(e){}
      return origDisconnect.apply(this, arguments);
    };
  }
  function setLimiter(on){
    var lim = A.limiter; if (!lim) return;
    try{
      if (on){
        lim.threshold.value = LIM.threshold; lim.knee.value = LIM.knee; lim.ratio.value = LIM.ratio;
        lim.attack.value = LIM.attack; lim.release.value = LIM.release;
      } else {
        lim.threshold.value = 0; lim.knee.value = 0; lim.ratio.value = 1; lim.attack.value = 0.002; lim.release.value = 0.1;
      }
    }catch(e){ logErr(e); }
  }

  /* 把「已经连在 destination 上」的通路接管进自动链 */
  function attachExisting(ctx, an){
    var dest = ctx.destination;
    if (!A.probe) return;
    var list = A.destSet.slice();
    A.destSet = [];
    for (var i = 0; i < list.length; i++){
      var n = list[i];
      if (!n || isOurNode(n)) continue;
      try{ n.disconnect(dest); }catch(e0){}
      try{
        var tgt = redirectTargetFor(n, an);
        if (!isRedirected(n)) A.redirected.push({ node: n, mode: (tgt === an ? 'an' : 'probe') });
        n.connect(tgt);
      }catch(e1){ logErr(e1); }
    }
    /* fxAnalyser：保证只流向 probe（它可能在钩子装好前就直连 destination → 先断开旧直连，避免双路叠加） */
    try{
      if (an){
        try{ an.disconnect(dest); }catch(e2){}
        if (!isRedirected(an)){
          an.connect(A.probe);
          A.redirected.push({ node: an, mode: 'probe' });
        }
      }
    }catch(e3){ logErr(e3); }
  }

  function ensureChain(){
    var a = getAudio();
    if (!a) return false;
    if (!getCtx() || !getFxAnalyser()) callEnsureAudioFx();
    var ctx = getCtx(), an = getFxAnalyser();
    if (!ctx || !an || !ctx.destination) return false;
    if (A.chainOn && A.ctx === ctx && A.probe && A.gainNode && A.limiter){
      A.an = an;
      try{ if (ctx.state === 'suspended') ctx.resume(); }catch(e0){}
      return true;
    }
    installGraphHooks();   /* 建链期间 A.chainOn 仍为 false：limiter → destination 不会被拦截 */
    if (A.ctx !== ctx || !A.probe || !A.gainNode || !A.limiter){
      try{
        var probe = ctx.createAnalyser();
        probe.fftSize = PROBE_FFT;
        probe.smoothingTimeConstant = 0;
        probe.minDecibels = -100; probe.maxDecibels = 0;
        var g = ctx.createGain(); g.gain.value = 1;
        var lim = ctx.createDynamicsCompressor();
        A.probe = probe; A.gainNode = g; A.limiter = lim;
        A.buf = new Float32Array(probe.fftSize || PROBE_FFT);
        A.destSet = []; A.redirected = [];
      }catch(e1){ logErr(e1); A.probe = null; A.gainNode = null; A.limiter = null; return false; }
    }
    /* 内部串联：probe → gain → limiter → destination */
    var ok = false;
    try{
      try{ A.probe.disconnect(); }catch(ea){}
      try{ A.gainNode.disconnect(); }catch(eb){}
      try{ A.limiter.disconnect(); }catch(ec){}
      setLimiter(true);
      A.probe.connect(A.gainNode);
      A.gainNode.connect(A.limiter);
      A.limiter.connect(ctx.destination);
      ok = true;
    }catch(e2){ logErr(e2); }
    if (!ok){
      try{ A.probe.disconnect(); }catch(e3){}
      try{ A.gainNode.disconnect(); }catch(e4){}
      try{ A.limiter.disconnect(); }catch(e5){}
      A.probe = null; A.gainNode = null; A.limiter = null;
      return false;
    }
    A.ctx = ctx; A.an = an;
    A.chainOn = true;
    A.curGain = 1; A.wantGain = 1; A.lastTickAt = 0;
    applyGain(1, 0);
    attachExisting(ctx, an);
    try{ if (ctx.state === 'suspended') ctx.resume(); }catch(e6){}
    return true;
  }

  /* 旁路：断开自动链并归 1，把被改接的节点原样接回 destination，恢复 fxAnalyser → destination（开关关闭即原样） */
  function detachChain(){
    var ctx = A.ctx, dest = (ctx && ctx.destination) || null, an = getFxAnalyser() || A.an;
    A.chainOn = false;                        /* 先关标志：下面的还原 connect 不再被拦截 */
    try{ if (A.gainNode){ A.gainNode.gain.cancelScheduledValues(0); A.gainNode.gain.value = 1; } }catch(e0){}
    try{ if (A.probe) A.probe.disconnect(); }catch(e1){}
    try{ if (A.gainNode) A.gainNode.disconnect(); }catch(e2){}
    try{ if (A.limiter) A.limiter.disconnect(); }catch(e3){}
    setLimiter(false);
    var red = A.redirected.slice(); A.redirected = [];
    for (var i = 0; i < red.length; i++){
      var ent = red[i], n = ent && ent.node;
      if (!n || isOurNode(n)) continue;
      try{ if (A.probe) n.disconnect(A.probe); }catch(e4){}
      if (ent.mode === 'an') continue;         /* 源节点已接回 fxAnalyser：保持（fxAnalyser 会接回 destination），频谱照旧 */
      try{ if (dest){ n.connect(dest); addUnique(A.destSet, n); } }catch(e5){ logErr(e5); }
    }
    if (an && dest){
      try{ an.disconnect(); }catch(e6){}
      try{ an.connect(dest); addUnique(A.destSet, an); }catch(e7){ logErr(e7); }
    }
    A.curGain = 1; A.wantGain = 1; A.lastTickAt = 0;
    try{ if (ctx && ctx.state === 'suspended') ctx.resume(); }catch(e8){}
  }

  /* =====================================================================
     2) 响度 → 增益（纯函数 + 平滑 + 限幅）
     ===================================================================== */
  /* 输入为「按元素音量归一化后的源电平」：refDb(dBFS) / refPeak(线性峰值) / curGain(当前线性增益) / dtSec */
  function gainStep(refDb, refPeak, curGain, dtSec){
    var dt = (dtSec > 0 && isFinite(dtSec)) ? clamp(dtSec, 0.02, 1.0) : (TICK_MS / 1000);
    if (!(refDb > GATE_DB)) return { mode: 'hold', want: curGain, gain: curGain, err: 0, tau: 0 };
    var err = TARGET_DB - refDb;
    if (Math.abs(err) < DEADBAND_DB) return { mode: 'dead', want: curGain, gain: curGain, err: err, tau: 0 };
    var want = Math.pow(10, err / 20);
    var cap = PEAK_CEIL / Math.max(refPeak, 1e-4);
    if (cap < want) want = cap;
    want = clamp(want, GAIN_MIN, GAIN_MAX);
    var tau = want < curGain ? TAU_DOWN : TAU_UP;
    var alpha = 1 - Math.exp(-dt / tau);
    var next = clamp(curGain + (want - curGain) * alpha, GAIN_MIN, GAIN_MAX);
    return { mode: 'move', want: want, gain: next, err: err, tau: tau };
  }

  function applyGain(target, tau){
    var ctx = A.ctx, node = A.gainNode;
    if (!ctx || !node) return;
    try{
      var p = node.gain, now = ctx.currentTime;
      if (tau > 0){ p.setTargetAtTime(target, now, tau); }
      else { p.cancelScheduledValues(now); p.setValueAtTime(target, now); }
    }catch(e){ logErr(e); }
  }

  /* 一次决策（tick 与 _sim 共用，保证测试与线上完全同一套数学） */
  function stepOnce(refDb, refPeak, dt){
    A.levelDb = refDb;
    A.peakDb = dbOf(refPeak);
    var r = gainStep(refDb, refPeak, A.curGain, dt);
    A.ticks++;
    var d = (dt > 0 && isFinite(dt)) ? clamp(dt, 0.02, 1.0) : (TICK_MS / 1000);
    if (r.mode === 'hold'){
      A.holds++; A.wantGain = A.curGain;
      return { mode: 'hold', gain: A.curGain, want: A.curGain, levelDb: refDb, err: 0, tau: 0 };
    }
    if (r.mode === 'dead'){
      var tau0 = A.wantGain < A.curGain ? TAU_DOWN : TAU_UP;
      var a0 = 1 - Math.exp(-d / tau0);
      A.curGain = clamp(A.curGain + (A.wantGain - A.curGain) * a0, GAIN_MIN, GAIN_MAX);
      return { mode: 'dead', gain: A.curGain, want: A.wantGain, levelDb: refDb, err: r.err, tau: 0 };
    }
    A.wantGain = r.want; A.curGain = r.gain;
    applyGain(r.want, r.tau);
    return { mode: 'move', gain: A.curGain, want: A.wantGain, levelDb: refDb, err: r.err, tau: r.tau };
  }

  /* =====================================================================
     3) 运行期测量（仅 开启 && 播放中 && 页面可见 时才有 250ms 定时器）
     ===================================================================== */
  function isReverseActive(){
    try{
      var t = window.__bmTempo;
      if (t && typeof t.getState === 'function'){ var s = t.getState(); return !!(s && (s.revActive || s.revPlaying)); }
    }catch(e){}
    return false;
  }
  function isPlayingNow(){
    var a = getAudio();
    if (!a) return false;
    if (!a.paused && !a.ended) return true;
    return isReverseActive();
  }
  function startTimer(){
    if (A.timer) return;
    A.lastTickAt = 0;
    A.timer = setInterval(tick, TICK_MS);
  }
  function stopTimer(){
    if (A.timer){ clearInterval(A.timer); A.timer = 0; }
    A.lastTickAt = 0;
  }
  function refreshTimer(){
    if (A.on && !document.hidden && isPlayingNow()) startTimer();
    else stopTimer();
  }

  function tick(){
    try{
      if (!A.on || document.hidden) return;
      var a = getAudio();
      if (!a || !isPlayingNow()) return;
      if (!A.chainOn || A.ctx !== getCtx() || A.an !== getFxAnalyser()){
        if (!ensureChain()) return;
      }
      var ctx = A.ctx;
      if (ctx && ctx.state === 'suspended'){ try{ ctx.resume(); }catch(e0){} }
      var elemVol = a.muted ? 0 : (a.volume == null ? 1 : a.volume);
      if (!(elemVol >= MIN_ELEM_VOL)){ A.holds++; return; }   /* 静音/极小音量：保持，不放大底噪 */
      var n = A.probe.fftSize || PROBE_FFT;
      if (!A.buf || A.buf.length !== n) A.buf = new Float32Array(n);
      try{ A.probe.getFloatTimeDomainData(A.buf); }catch(e1){ logErr(e1); return; }
      var buf = A.buf, sum = 0, peak = 0;
      for (var i = 0; i < n; i++){ var v = buf[i]; sum += v * v; var av = v < 0 ? -v : v; if (av > peak) peak = av; }
      var rms = Math.sqrt(sum / n);
      /* 关键：Chromium 中元素 volume/muted 在 MediaElementSource 之前生效 → 还原到源电平再比较（用户音量仍是主音量） */
      var refRms = rms / elemVol, refPeak = peak / elemVol;
      var now = Date.now();
      var dt = A.lastTickAt ? (now - A.lastTickAt) / 1000 : (TICK_MS / 1000);
      A.lastTickAt = now;
      stepOnce(dbOf(refRms), refPeak, dt);
      syncUi();
    }catch(e){ logErr(e); }
  }

  /* =====================================================================
     4) 开关 / 事件
     ===================================================================== */
  function setOn(v, src){
    v = !!v;
    var changed = (A.on !== v);
    A.on = v;
    saveLS();
    if (v){
      /* 开启：立刻建链并 resume（点击=用户手势，允许启动 AudioContext）；暂停中由 play 事件再兜底 */
      if (src !== 'boot'){
        try{ ensureChain(); }catch(e0){ logErr(e0); }
        try{ var c0 = getCtx(); if (c0 && c0.state === 'suspended') c0.resume(); }catch(e1){}
      }
      refreshTimer();
    } else {
      stopTimer();
      try{ if (A.revTimer){ clearTimeout(A.revTimer); A.revTimer = 0; } }catch(e2){}
      if (A.chainOn) detachChain();
      /* 曾经为自动音量建过 AudioContext：关闭后直接通路也要保证它能出声 */
      try{ var c1 = getCtx(); if (c1 && c1.state === 'suspended') c1.resume(); }catch(e3){}
    }
    syncUi(true);
    if (changed && src === 'user'){
      try{
        if (typeof window.toast === 'function') window.toast(v ? '自动音量已开启：不同视频响度自动平衡' : '自动音量已关闭：恢复原始音量', 2200);
      }catch(e4){}
    }
    return true;
  }
  function toggle(src){ return setOn(!A.on, src || 'user'); }

  function onPlayLike(){
    /* 保底：只要图被建过，任何播放都要保证 AudioContext 处于 running，否则会无声 */
    try{ var c = window.__bmAudioCtx; if (c && c.state === 'suspended') c.resume(); }catch(e0){}
    if (!A.on) return;
    if (!A.chainOn) ensureChain();
    refreshTimer();
  }
  function onPauseLike(){
    if (!A.on) return;
    if (isReverseActive()){ refreshTimer(); return; }
    stopTimer();
    /* 倒放走独立 BufferSource（元素处于 paused）：稍后若进入倒放则恢复测量 */
    try{
      if (A.revTimer) clearTimeout(A.revTimer);
      A.revTimer = setTimeout(function(){ A.revTimer = 0; if (A.on && isReverseActive() && !document.hidden) startTimer(); }, 700);
    }catch(e){}
  }
  function onLoadStart(){
    /* 换曲/换源：增益回中性 1.0（此刻新源尚未出声，不会跳变），随后按新曲响度平滑调整，避免上一首的大增益砸到新曲开头 */
    A.lastTickAt = 0;
    if (A.chainOn && A.gainNode && A.ctx){
      A.curGain = 1; A.wantGain = 1;
      applyGain(1, 0);
    }
  }
  function bindAudioEvents(){
    var a = getAudio();
    if (!a || a.__bmAvBound) return;
    a.__bmAvBound = true;
    try{
      a.addEventListener('play', onPlayLike);
      a.addEventListener('playing', onPlayLike);
      a.addEventListener('pause', onPauseLike);
      a.addEventListener('ended', onPauseLike);
      a.addEventListener('loadstart', onLoadStart);
    }catch(e){ logErr(e); }
    try{
      document.addEventListener('visibilitychange', function(){
        refreshTimer();
        if (!document.hidden) syncUi();
      });
    }catch(e2){ logErr(e2); }
  }

  /* =====================================================================
     5) 入口按钮（底栏 / 全屏 / K歌）
        · 追加到 #pb-right / #fxs-tools / #kv14-right：由 W16-P adoptNewItems 自动量宽/排序/收纳到「更多」，不挤坏布局；
        · 图标自带「A」角标，不依赖定位技巧，在任何容器（含「更多」菜单行）都能正常显示
     ===================================================================== */
  var ICO_SVG = '<svg class="ic" viewBox="0 0 24 24" aria-hidden="true" focusable="false">'
    + '<path d="M2.6 9.4v5.2h3l4.2 3.4V6L5.6 9.4H2.6z" fill="currentColor"/>'
    + '<path d="M12.4 9.1c.9.8 1.4 1.8 1.4 2.9s-.5 2.1-1.4 2.9" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/>'
    + '<text x="18.8" y="15.8" text-anchor="middle" font-family="Arial,Helvetica,sans-serif" font-size="9.6" font-weight="800" fill="currentColor">A</text>'
    + '</svg>';

  function makeToggleBtn(id, cls, titleTip){
    var b = document.createElement('button');
    b.type = 'button';
    b.id = id;
    b.className = cls;
    b.setAttribute('aria-pressed', 'false');
    b.setAttribute('aria-label', '自动音量（响度平衡）');
    b.title = statusTitle();
    b.innerHTML = ICO_SVG + '<span class="av-lbl">自动音量</span>';
    b.addEventListener('click', function(e){
      try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
      toggle('user');
    });
    /* 记录提示用途（调试/测试用） */
    b.setAttribute('data-av-tip', titleTip || '');
    return b;
  }

  var ktvObs = null;
  function ensureDockButtons(){
    if (!document.getElementById('avPbBtn')){
      var pb = document.querySelector('footer.playerbar .pb-right');
      if (pb) pb.appendChild(makeToggleBtn('avPbBtn', 'av-toggle', 'pb'));
    }
    if (!document.getElementById('avFsBtn')){
      var ft = document.querySelector('#fxsDock .fxs-tools');
      if (ft) ft.appendChild(makeToggleBtn('avFsBtn', 'av-toggle', 'fs'));
    }
    if (!document.getElementById('avKtvBtn')){
      var kr = document.querySelector('#kv14Dock .kv14-right');
      if (kr) kr.appendChild(makeToggleBtn('avKtvBtn', 'av-toggle av-pill', 'ktv'));
    }
  }
  function watchKtvDock(){
    if (document.getElementById('avKtvBtn')) return;
    if (ktvObs) return;
    var win = document.getElementById('mvWin');
    if (!win) return;
    try{
      ktvObs = new MutationObserver(function(){
        if (document.getElementById('avKtvBtn')){ try{ ktvObs.disconnect(); }catch(e0){} ktvObs = null; return; }
        if (document.getElementById('kv14Dock')) ensureDockButtons();
      });
      ktvObs.observe(win, { childList: true });   /* 只看 #mvWin 直接子节点增减（kv14Dock 直接挂在 #mvWin 下） */
    }catch(e){ logErr(e); }
  }

  /* =====================================================================
     6) 设置中心注入（W18 极简设置：#bmW10SetPanel.w18-set）
        · 顶部常用外露条的「音量」组旁加「自动音量 关/开」快捷开关
        · 「播放与歌词」页 播放卡 顶部加一行「自动音量 [响度平衡：开/关] 增益」+ 状态说明
     ===================================================================== */
  function ensureSetCard(){
    if (document.getElementById('avSetRow') && document.getElementById('avQuickGrp')) return true;
    var panel = document.getElementById('bmW10SetPanel');
    if (!panel || !panel.querySelector('.w18-set-wrap')) return false;
    try{
      var quick = panel.querySelector('.w18-quick');
      if (quick && !document.getElementById('avQuickGrp')){
        var grp = document.createElement('div');
        grp.className = 'w18-qgrp';
        grp.id = 'avQuickGrp';
        grp.title = '自动音量（响度平衡）：自动监听响度，把不同视频统一到同一响度水平（目标 ' + TARGET_DB + ' dBFS）';
        grp.innerHTML = '<span class="w18-qlb">自动音量</span>'
          + '<button type="button" class="w18-qbtn" id="avQuickBtn" aria-pressed="false" aria-label="自动音量（响度平衡）" title="自动音量（响度平衡）开关">关</button>';
        var vol = document.getElementById('bmW14Vol');
        var volGrp = (vol && vol.closest) ? vol.closest('.w18-qgrp') : null;
        if (volGrp && volGrp.parentNode === quick) quick.insertBefore(grp, volGrp.nextSibling);
        else quick.appendChild(grp);
      }
      var pane = panel.querySelector('.w18-pane[data-w18-pane="play"]');
      if (pane && !document.getElementById('avSetRow')){
        var card = pane.querySelector('.w18-card') || pane;
        var row = document.createElement('div');
        row.className = 'w18-row';
        row.id = 'avSetRow';
        row.title = '自动音量（响度平衡）：目标 ' + TARGET_DB + ' dBFS，安静自动提升、吵闹自动压低，平滑过渡 + 限幅防破音；关闭即恢复原样';
        row.innerHTML = '<span>自动音量</span>'
          + '<button type="button" class="w18-btn" id="avSetBtn" aria-pressed="false" title="点击开关自动音量（响度平衡）"><i class="w18-dot"></i><span class="av-set-lbl">响度平衡：关</span></button>'
          + '<b class="w18-val" id="avSetVal">—</b>';
        var firstRow = card.querySelector('.w18-row');
        if (firstRow && firstRow.parentNode === card) card.insertBefore(row, firstRow);
        else {
          var ct = card.querySelector('.w18-ct');
          if (ct && ct.parentNode === card) card.insertBefore(row, ct.nextSibling);
          else card.appendChild(row);
        }
        var tip = document.createElement('div');
        tip.className = 'w18-tip';
        tip.id = 'avSetTip';
        if (row.nextSibling) card.insertBefore(tip, row.nextSibling); else card.appendChild(tip);
      }
      var qb = document.getElementById('avQuickBtn');
      if (qb && !qb.__avBound){ qb.__avBound = true; qb.addEventListener('click', function(e){ try{ e.preventDefault(); e.stopPropagation(); }catch(_e){} toggle('user'); }); }
      var sb = document.getElementById('avSetBtn');
      if (sb && !sb.__avBound){ sb.__avBound = true; sb.addEventListener('click', function(e){ try{ e.preventDefault(); e.stopPropagation(); }catch(_e){} toggle('user'); }); }
      syncUi(false);
      return !!(document.getElementById('avSetRow') || document.getElementById('avQuickGrp'));
    }catch(e){ logErr(e); return false; }
  }

  /* =====================================================================
     7) UI 同步
     ===================================================================== */
  function fmtGain(g){ return (Math.abs(g - 1) < 0.005) ? '1.00×' : (g.toFixed(2) + '×'); }
  function fmtDb(db){ return (!isFinite(db) || db <= -90) ? '—' : ((db >= 0 ? '+' : '') + db.toFixed(1)); }
  function statusTitle(){
    if (!A.on) return '自动音量（响度平衡）：关（点击开启）';
    if (!A.chainOn) return '自动音量（响度平衡）：开 · 等待播放时接入';
    return '自动音量（响度平衡）：开 · 增益 ' + fmtGain(A.curGain) + (A.levelDb > -90 ? ' · 实测 ' + fmtDb(A.levelDb) + ' dBFS' : '');
  }
  function syncUi(){
    ensureSetCard();
    ensureDockButtons();
    var on = !!A.on;
    var title = statusTitle();
    var ids = ['avPbBtn', 'avFsBtn', 'avKtvBtn'];
    for (var i = 0; i < ids.length; i++){
      var b = $(ids[i]); if (!b) continue;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      var pr = on ? 'true' : 'false';
      if (b.getAttribute('aria-pressed') !== pr) b.setAttribute('aria-pressed', pr);
      if (b.title !== title) b.title = title;
    }
    var sb = $('avSetBtn');
    if (sb){
      if (sb.classList.contains('on') !== on) sb.classList.toggle('on', on);
      var prs = on ? 'true' : 'false';
      if (sb.getAttribute('aria-pressed') !== prs) sb.setAttribute('aria-pressed', prs);
      var lbl = sb.querySelector('.av-set-lbl');
      var lt = on ? '响度平衡：开' : '响度平衡：关';
      if (lbl && lbl.textContent !== lt) lbl.textContent = lt;
    }
    var qb = $('avQuickBtn');
    if (qb){
      if (qb.classList.contains('on') !== on) qb.classList.toggle('on', on);
      var prq = on ? 'true' : 'false';
      if (qb.getAttribute('aria-pressed') !== prq) qb.setAttribute('aria-pressed', prq);
      var qt = on ? '开' : '关';
      if (qb.textContent !== qt) qb.textContent = qt;
    }
    var val = $('avSetVal');
    var vt = on ? (A.levelDb > -90 ? fmtGain(A.curGain) : '—') : '—';
    if (val && val.textContent !== vt) val.textContent = vt;
    var tip = $('avSetTip');
    if (tip){
      var tt;
      if (!on) tt = '关闭：恢复原始音量（已旁路自动增益，增益 1.00×）。';
      else if (!A.chainOn) tt = '已开启：等待播放时接入音频链…';
      else tt = '已开启：实测 ' + fmtDb(A.levelDb) + ' dBFS → 自动增益 ' + fmtGain(A.curGain) + '（目标 ' + TARGET_DB + ' dBFS；安静提升 / 吵闹压低，平滑过渡 + 限幅防破音）。';
      if (tip.textContent !== tt) tip.textContent = tt;
    }
  }

  /* =====================================================================
     8) 启动
     ===================================================================== */
  var bootTries = 0;
  function bootRetry(){
    var okCard = ensureSetCard();
    ensureDockButtons();
    watchKtvDock();
    if (okCard && (document.getElementById('avKtvBtn') || ktvObs)) return;
    if (++bootTries < 70) setTimeout(bootRetry, 400);   /* 最多 ~28s：覆盖 W18 重写设置面板 / K歌底栏延迟构建 */
  }
  function boot(){
    try{ installGraphHooks(); }catch(e0){ logErr(e0); }   /* 尽早装钩子：之后任何「连到 destination」的通路都会被登记，开启时可无缝接管 */
    try{ bindAudioEvents(); }catch(e){ logErr(e); }
    try{ A.on = loadLS(); }catch(e1){ A.on = false; }
    try{ ensureDockButtons(); watchKtvDock(); }catch(e2){ logErr(e2); }
    try{ syncUi(); }catch(e3){ logErr(e3); }
    try{ setTimeout(bootRetry, 60); }catch(e4){}
  }

  /* =====================================================================
     9) 对外状态 / 测试接口
     ===================================================================== */
  window.__bmAutoVol = {
    __ready: true,
    version: VERSION,
    state: function(){
      var a = getAudio();
      var pg = 1;
      try{ pg = (A.gainNode && A.gainNode.gain) ? A.gainNode.gain.value : 1; }catch(e){}
      return {
        version: VERSION, on: !!A.on, wired: !!A.chainOn,
        ctx: !!A.ctx, ctxState: A.ctx ? A.ctx.state : '',
        gain: A.curGain, want: A.wantGain, paramGain: pg,
        levelDb: A.levelDb, peakDb: A.peakDb, ticks: A.ticks, holds: A.holds,
        timer: !!A.timer,
        hasProbe: !!A.probe, hasGain: !!A.gainNode, hasLimiter: !!A.limiter,
        probeFft: A.probe ? A.probe.fftSize : 0,
        lim: A.limiter ? { threshold: A.limiter.threshold.value, knee: A.limiter.knee.value, ratio: A.limiter.ratio.value, attack: A.limiter.attack.value, release: A.limiter.release.value } : null,
        audioVol: a ? a.volume : null, audioMuted: a ? !!a.muted : null,
        visible: !document.hidden,
        graph: { patch: GRAPH_PATCHED, mesAtLoad: A.mesAtLoad, destSet: A.destSet.length, redirected: A.redirected.length,
          redirNodes: A.redirected.map(function (x) { return (x && x.node && x.node.__aid ? ('#' + x.node.__aid) : '?') + ':' + (x && x.mode || ''); }) },
        entries: {
          pb: !!$('avPbBtn'), fs: !!$('avFsBtn'), ktv: !!$('avKtvBtn'),
          setRow: !!$('avSetRow'), setBtn: !!$('avSetBtn'), quick: !!$('avQuickBtn'), setTip: !!$('avSetTip')
        },
        ls: (function(){ try{ return localStorage.getItem(LS_KEY); }catch(e){ return null; } })(),
        errors: ERRORS.slice()
      };
    },
    setOn: function(v){ return setOn(!!v, 'api'); },
    _setOn: function(v){ return setOn(!!v, 'api'); },
    toggle: function(){ return toggle('api'); },
    config: function(){
      return { TARGET_DB: TARGET_DB, GATE_DB: GATE_DB, DEADBAND_DB: DEADBAND_DB, GAIN_MIN: GAIN_MIN, GAIN_MAX: GAIN_MAX,
        PEAK_CEIL: PEAK_CEIL, TAU_UP: TAU_UP, TAU_DOWN: TAU_DOWN, TICK_MS: TICK_MS, MIN_ELEM_VOL: MIN_ELEM_VOL,
        PROBE_FFT: PROBE_FFT, LIM: LIM };
    },
    _gainStep: function(refDb, refPeak, curGain, dtSec){ return gainStep(refDb, refPeak, curGain, dtSec); },
    /* 用与 tick 完全相同的数学模拟一次测量（probeRms/probePeak 为探针实测线性值，elemVol 为元素音量） */
    _sim: function(probeRms, probePeak, elemVol, dtSec){
      var res;
      if (!(elemVol >= MIN_ELEM_VOL)){ A.holds++; res = { mode: 'hold-vol', gain: A.curGain, want: A.curGain, levelDb: A.levelDb }; }
      else { res = stepOnce(dbOf(probeRms / elemVol), probePeak / elemVol, dtSec); }
      try{ syncUi(); }catch(e){}
      return res;
    },
    _resetGain: function(g){ A.curGain = A.wantGain = (g == null ? 1 : g); applyGain(A.curGain, 0); return A.curGain; },
    _tick: function(){ tick(); return true; },
    _ensure: function(){ return ensureChain(); },
    _detach: function(){ detachChain(); return true; },
    _nodes: function(){ return { probe: A.probe, gain: A.gainNode, limiter: A.limiter }; },
    _applyStored: function(){ A.on = loadLS(); syncUi(); return A.on; },
    _errors: function(){ return ERRORS.slice(); }
  };

  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
    else boot();
  }catch(e){ logErr(e); }
})();
