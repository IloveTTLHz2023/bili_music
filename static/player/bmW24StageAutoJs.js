
(function(){
  if (window.__bmStageAutoW24Init) return;
  window.__bmStageAutoW24Init = true;
  'use strict';

  var VERSION = 'w24-stagauto-2-w25';
  var LS_KEY = 'bm_stageauto_w24_v1';

  /* ===================== 基础工具 ===================== */
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function body(){ return document.body || document.documentElement; }
  function rootEl(){ return document.documentElement; }
  function stageEl(){ return $('fxStage'); }
  function now(){ try{ return performance.now(); }catch(e){ return Date.now(); } }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function r1(v){ return Math.round(v * 10) / 10; }
  function r2(v){ return Math.round(v * 100) / 100; }
  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return null; } }
  function safeJson(s, d){ try{ var v = JSON.parse(s); return v == null ? d : v; }catch(e){ return d; } }
  function fire(el, type){ if (!el) return false; try{ el.dispatchEvent(new Event(type, { bubbles: true })); return true; }catch(e){ return false; } }
  function setVarIf(el, k, v){ if (!el || !el.style) return; if (el.style.getPropertyValue(k) !== v) el.style.setProperty(k, v); }
  function toggleCls(el, c, on){ if (el && el.classList && el.classList.contains(c) !== !!on) el.classList.toggle(c, !!on); }
  function hasOpt(sel, v){ try{ return !!(sel && sel.querySelector && sel.querySelector('option[value="' + String(v).replace(/"/g, '\\"') + '"]')); }catch(e){ return false; } }

  var ERR = [];
  function logErr(where, e){
    try{
      ERR.push(String(where || '') + ':' + String((e && e.message) || e || 'err'));
      if (ERR.length > 30) ERR.shift();
    }catch(_e){}
  }

  function motionOff(){
    try{
      var b = body();
      if (b && (b.classList.contains('bm-mo-off') || b.getAttribute('data-bm-motion') === 'off')) return true;
      var mt = window.__bmMotionTheme;
      if (mt && typeof mt.resolve === 'function'){ var r = mt.resolve(); if (r && r.effective === 'off') return true; }
    }catch(e){}
    return false;
  }
  function motionReduced(){
    try{
      if (motionOff()) return false;
      var b = body();
      if (b && b.classList.contains('bm-mo-reduced')) return true;
      var mt = window.__bmMotionTheme;
      if (mt && typeof mt.resolve === 'function'){ var r = mt.resolve(); if (r && r.effective === 'reduced') return true; }
    }catch(e){}
    return false;
  }
  function cssDurMs(varName, fallback){
    try{
      var raw = getComputedStyle(document.documentElement).getPropertyValue(varName);
      var v = parseFloat(raw);
      if (isFinite(v) && v >= 0){
        if (/\bs\b/.test(raw) && !/ms\b/.test(raw)) return v * 1000;
        return v;
      }
    }catch(e){}
    return fallback;
  }
  function durMs(slow){
    if (motionOff()) return 0;
    if (motionReduced()) return slow ? 160 : 140;
    var v = slow ? cssDurMs('--bm-dur-slow', 360) : cssDurMs('--bm-dur-base', 240);
    return slow ? Math.max(320, v) : Math.max(220, v);
  }
  function syncDurVarsOnStage(){
    var st = stageEl(); if (!st || !st.style) return;
    var db = durMs(false), ds = durMs(true);
    setVarIf(st, '--w24-dur-base', db + 'ms');
    setVarIf(st, '--w24-dur-slow', ds + 'ms');
  }

  // 静音包裹：W15-E / 主程序 setStageFxArt 会弹 toast，自动切换时屏蔽同步弹出的提示音条
  function withSilentToast(fn){
    var t0 = window.toast, b = window.__bmMain, t1 = (b && b.toast) || null, usedT0 = false, usedT1 = false;
    var noop = function(){ return undefined; };
    try{
      if (typeof t0 === 'function'){ window.toast = noop; usedT0 = true; }
      if (b && typeof t1 === 'function'){ try{ b.toast = noop; usedT1 = (b.toast === noop); }catch(_e){} }
    }catch(e){}
    try{ return fn(); }
    finally{
      if (usedT0){ try{ window.toast = t0; }catch(e){} }
      if (usedT1 && b){ try{ b.toast = t1; }catch(e){} }
    }
  }

  /* ===================== 状态 ===================== */
  var S = {
    ready: false,
    layoutAuto: true,
    avoidOn: true,
    manualPreset: '',        // 用户手动选定的固定布局 id（'auto'/空 = 跟随自动）
    modeManual: false,       // 用户手动点了「经典居中 / KTV 错行双排」按钮，本次会话尊重其版式选择
    k2ManualFs: false,       // 用户改过当前句字号（c.fs !== 44 或手动滑条）
    k2FixEnabled: false,     // W52：旧 W24 左右错开(KTV2)布局已删除（全屏 KTV2 改由统一皮肤两栏等宽铺满），停用旧 fitK2/k2GuardTick
    trackKey: '',
    trackMeta: null,
    simMode: false,
    featByKey: {},           // key -> { ft, meta, at }（只读缓存已有检测结果）
    lastRealMainKey: '',
    lastW21Profile: '',
    w21Plan: null,
    targetSig: '',
    sceneSig: '',
    transitionId: 0,
    intensity: 1,            /* 自动挡强度：0 低（收敛）/ 1 标准（默认原行为）/ 2 高（丰富） */
    partAuto: { ring: true, bgfx: true, cover: true, lyric: true },  /* 按子项自动/手动唯一判据（true=自动） */
    seq: { cover: 0, ring: 0, bgfx: 0, lyric: 0 },                 /* 各通道独立过渡序列号，互不取消 */
    partSig: { cover: '', ring: '', bgfx: '', lyric: '', stageBg: '' },
    timerPart: {},           /* timer handle -> part 标签 */
    partHoldUntil: { ring: 0, bgfx: 0, cover: 0, lyric: 0, ringLen: 0 },  /* 手动事件后 400ms 保护窗 */
    avoidTimer: 0,
    avoidApplying: false,
    lastManualAvoidAt: 0,
    target: null,            // 目标 spec（含经避让后的最终值）
    active: null,            // 上一个目标 spec
    reasons: [],
    avoidReasons: [],
    avoidInfo: null,
    timers: [],
    lyrSwapTimer: 0,
    domFixTimer: 0,
    lyrAnim: null,
    trackRaf: 0,
    trackUntil: 0,
    trackFrames: 0,
    trackActive: false,
    ringState: 'off',        // 'on' | 'off' | 'fading' | 'prime' | 'dip'
    bgState: 'off',          // 'on' | 'off' | 'fading' | 'prime'
    lyrModeApplied: '',
    lyrShownApplied: null,
    k2FsA: 0, k2FsB: 0, k2BottomOffset: 76,
    k2Metrics: null,
    internal: false,         // 本片段正在写 DOM 的重入标记
    inWatch: false,
    injectingCard: false,
    draggingCover: false,
    drag: null,              /* W26：{ pid, sx, sy, at, active } 拖拽会话，6px 阈值后才进入 active */
    inlayActive: false,
    inlayPrevCover: null,
    lastNonInlayCover: null,
    inlayManualExit: false,
    _inlaySyncT: 0,
    lastCfgFs: null,
    lastCoverDSig: '',
    lastCacheCount: -1,
    hist: [],
    stats: {
      transitions: 0, noop: 0, coalescedCancel: 0, staleIgnored: 0, intercepted: 0,
      ringFadeOut: 0, ringPrimeIn: 0, ringDip: 0, ringReversal: 0,
      bgFadeOut: 0, bgPrimeIn: 0, coverMoves: 0, coverFades: 0, modeSwaps: 0,
      avoidAdjusts: 0, manualLocksSkipped: 0, applyPresetWrapped: 0, domCorrects: 0, errors: 0
    }
  };

  /* ===================== 固定舞台布局库（6 套，每套 9 个明确维度） =====================
     9 个维度：coverShow(封面显隐)、coverStyle(封面样式)、coverPos(封面位置 zone/left/top)、coverSize(封面大小)、
               ring(环绕/外延特效 on/style/len/strength)、bgfx(背景特效 on/style/alpha/blend)、
               lyricShow(歌词显隐)、lyricMode(歌词模式 classic/ktv2/bottom/right)、lyricFont(字号档位 tier/scale)。 */
  var PRESETS = {
    mv_clean: {
      id: 'mv_clean', label: 'MV 本位 · 克制字', short: 'MV 本位',
      desc: '清晰 MV 画面优先，角落小封面与底部单句歌词让出主体，弱外延不抢戏',
      coverShow: true, coverStyle: 'plain',
      coverPos: { zone: 'left_top', left: 0.034, top: 0.11 },
      coverSize: 0.15,
      ring: { on: true, style: 'audio_smooth', len: 22, strength: 0.30 },
      bgfx: { on: false, style: 'wmp_bars_waves', alpha: 34, blend: 'screen' },
      stageBg: 'mv',
      lyricShow: true, lyricMode: 'bottom',
      lyricFont: { tier: 'normal', scale: 1.0 },
      preferZones: ['left_top', 'right_top', 'left_bottom']
    },
    gmv_badge: {
      id: 'gmv_badge', label: 'GMV 角标 · 一侧律动', short: 'GMV 角标',
      desc: '角落小角标封面 + 一侧环形律动 + 居中歌词，明确音乐视频身份又保留混剪冲击',
      coverShow: true, coverStyle: 'plain',
      coverPos: { zone: 'left_top', left: 0.034, top: 0.11 },
      coverSize: 0.135,
      ring: { on: true, style: 'mc_ring', len: 26, strength: 0.48 },
      bgfx: { on: false, style: 'wmp_bars_waves', alpha: 36, blend: 'screen' },
      stageBg: 'mv',
      lyricShow: true, lyricMode: 'classic',
      lyricFont: { tier: 'normal', scale: 1.04 },
      preferZones: ['left_top', 'right_top', 'left_bottom']
    },
    ktv_stage: {
      id: 'ktv_stage', label: 'K歌主场 · 大字外置封面', short: 'K歌主场',
      desc: '大字号居中 K 歌歌词为视觉中心，封面外置到侧下角并带柔和律动与轻背景特效',
      coverShow: true, coverStyle: 'plain',
      coverPos: { zone: 'right_bottom', left: 0.80, top: 0.58 },
      coverSize: 0.16,
      ring: { on: true, style: 'mc_ring', len: 30, strength: 0.58 },
      bgfx: { on: true, style: 'wmp_bars_waves', alpha: 36, blend: 'screen' },
      stageBg: 'mv',
      lyricShow: true, lyricMode: 'classic',
      lyricFont: { tier: 'large', scale: 1.28 },
      preferZones: ['right_bottom', 'left_bottom', 'right_top']
    },
    stagger_lr: {
      id: 'stagger_lr', label: '左右错开 · 对称分岔', short: '左右错开',
      desc: '上句左半区、下句右半区对称错位分行，大字号增强跟唱仪式感，封面收在上方侧角',
      coverShow: true, coverStyle: 'plain',
      coverPos: { zone: 'left_top', left: 0.035, top: 0.105 },
      coverSize: 0.145,
      ring: { on: true, style: 'ncs_neon', len: 28, strength: 0.52 },
      bgfx: { on: true, style: 'wmp_mystify', alpha: 30, blend: 'screen' },
      stageBg: 'mv',
      lyricShow: true, lyricMode: 'ktv2',
      lyricFont: { tier: 'xlarge', scale: 1.0 },
      preferZones: ['left_top', 'right_top', 'left_side']
    },
    immersive_ring: {
      id: 'immersive_ring', label: '沉浸大封面 · 强外延律动', short: '沉浸律动',
      desc: '黑胶大封面居中偏上 + 强外延律动 + 背景流光，适合纯音乐与封面美感向曲目',
      coverShow: true, coverStyle: 'vinyl',
      coverPos: { zone: 'center', left: 0.33, top: 0.12 },
      coverSize: 0.34,
      ring: { on: true, style: 'mc_ring', len: 44, strength: 0.88 },
      bgfx: { on: true, style: 'wmp_bars_waves', alpha: 50, blend: 'screen' },
      stageBg: 'mv',
      lyricShow: true, lyricMode: 'classic',
      lyricFont: { tier: 'normal', scale: 1.02 },
      preferZones: ['center']
    },
    minimal_side: {
      id: 'minimal_side', label: '极简分置 · 左封面右歌词', short: '极简分置',
      desc: '左侧中号封面、右侧歌词区左右分置，弱背景氛围、关环绕，适合屏保长时间静看',
      coverShow: true, coverStyle: 'plain',
      coverPos: { zone: 'left_side', left: 0.065, top: 0.30 },
      coverSize: 0.27,
      ring: { on: false, style: 'mc_ring', len: 24, strength: 0 },
      bgfx: { on: true, style: 'wmp_mystify', alpha: 26, blend: 'screen' },
      stageBg: 'mv',
      lyricShow: true, lyricMode: 'right',
      lyricFont: { tier: 'large', scale: 1.16 },
      preferZones: ['left_side', 'left_bottom', 'left_top']
    }
  };
  var PRESET_ORDER = ['mv_clean', 'gmv_badge', 'ktv_stage', 'stagger_lr', 'immersive_ring', 'minimal_side'];

  function getPreset(id){
    var p = PRESETS[id];
    return p ? clone(p) : null;
  }

  /* W21 11 档 profile → W24 固定舞台布局预设映射（在 W21 决策之上做 9 维度二次定稿，不双写冲突） */
  var W21_TO_W24 = {
    mv: 'mv_clean',
    gmv: 'gmv_badge',
    mv_caption: 'mv_clean',
    mv_caption_top: 'mv_clean',
    embedded_disc: 'mv_clean',
    embedded_square: 'mv_clean',
    embedded_person: 'gmv_badge',
    embedded_visualizer: 'mv_clean',
    portrait: 'gmv_badge',
    audio: 'immersive_ring',
    lowfi: 'mv_clean'
  };

  /* ===================== 既有模块状态读取 / 手动锁 / 自动总开关 ===================== */
  function w15(){ return window.__bmW15E || null; }
  function S15(){ try{ var w = w15(); return (w && w._S) || null; }catch(e){ return null; } }
  function D15(){
    try{
      var w = w15(); if (!w) return null;
      if (typeof w._D === 'function') return w._D();
      if (typeof w.manual === 'function') return w.manual();
    }catch(e){}
    return null;
  }
  var GROUP_PARTS = {
    ring: ['ring', 'ringLen'],
    bgfx: ['bgfx'],
    cover: ['cover'],
    lyric: ['lyric']
  };
  var PART_AUTO_KEYS = ['ring', 'bgfx', 'cover', 'lyric'];
  var ALL_LOCK_PARTS = ['ring', 'ringLen', 'bgfx', 'stageBg', 'backdrop', 'coverFrame', 'lyric', 'lyricAnim', 'cover'];

  function partGroup(part){
    part = String(part || '');
    if (part === 'ring' || part === 'ringLen') return 'ring';
    if (part === 'bgfx' || part === 'stageBg' || part === 'backdrop') return 'bgfx';
    if (part === 'cover' || part === 'coverFrame') return 'cover';
    if (part === 'lyric' || part === 'lyricAnim') return 'lyric';
    return part;
  }
  function partAutoOn(part){
    var g = partGroup(part);
    return !(S.partAuto && S.partAuto[g] === false);
  }
  function anyAutoPart(){
    return partAutoOn('ring') || partAutoOn('bgfx') || partAutoOn('cover') || partAutoOn('lyric');
  }
  function markManualHold(part, ms){
    if (!part) return;
    var g = partGroup(part), until = now() + Math.max(50, num(ms, 400));
    if (!S.partHoldUntil) S.partHoldUntil = {};
    S.partHoldUntil[g] = Math.max(S.partHoldUntil[g] || 0, until);
    S.partHoldUntil[part] = Math.max(S.partHoldUntil[part] || 0, until);
  }
  /* 统一手动判据：子项 partAuto=false，或 400ms 手动保护窗内，或 W15-E D[part].on=true */
  function isLocked(part){
    if (!part) return false;
    var g = partGroup(part);
    if (S.partAuto && S.partAuto[g] === false) return true;
    var t = now();
    if (S.partHoldUntil && ((S.partHoldUntil[part] || 0) > t || (S.partHoldUntil[g] || 0) > t)) return true;
    try{
      var d = D15();
      if (d && d[part] && d[part].on) return true;
    }catch(e){}
    return false;
  }
  /* 与 isLocked 完全同一口径（不再混入 W18 W.ul 提前 90~200ms 的信号造成 watch 抢跑） */
  function manualObj(){
    var out = {};
    for (var i = 0; i < ALL_LOCK_PARTS.length; i++){ var p = ALL_LOCK_PARTS[i]; out[p] = isLocked(p); }
    return out;
  }
  /* W24 自动导演总判定：W24 自身 layoutAuto + 是否仍有自动子项；解耦 W18 W.auto / w15.prefs.enabled 全局绑架 */
  function autoOn(){
    return !!(S.layoutAuto && anyAutoPart());
  }

  /* 图层 LS 状态（250ms 微缓存，只读） */
  var _lyCache = { at: 0, obj: {} };
  function layersFx(){
    var t = now();
    if (t - _lyCache.at < 250 && _lyCache.obj) return _lyCache.obj;
    var l = safeJson((function(){ try{ return localStorage.getItem('bm_layers_fx'); }catch(e){ return null; } })(), {}) || {};
    _lyCache = { at: t, obj: l };
    return l;
  }
  function ringOnDom(){
    try{
      var l = layersFx();
      if (typeof l.ringOn === 'boolean') return l.ringOn && !!(l.ringStyle || $('fxStageArtSel') && $('fxStageArtSel').value !== 'off');
      var sel = $('fxStageArtSel'); return !!(sel && sel.value && sel.value !== 'off');
    }catch(e){ return false; }
  }
  function ringStyleDom(){
    try{ var l = layersFx(); if (l.ringStyle && l.ringOn) return String(l.ringStyle); }catch(e){}
    try{ var s = $('fxStageArtSel'); return s && s.value && s.value !== 'off' ? String(s.value) : ''; }catch(e){ return ''; }
  }
  function bgOnDom(){
    try{ var l = layersFx(); if (typeof l.bgFxOn === 'boolean') return l.bgFxOn; }catch(e){}
    try{
      var b = document.querySelector('#fxsArtBar [data-fxtg="bgFxOn"]');
      if (b) return b.classList.contains('on');
    }catch(e){}
    return false;
  }
  function bgStyleDom(){ try{ var s = $('fxBgArtSel'); return (s && s.value && s.value !== 'off') ? String(s.value) : String(layersFx().bgFxStyle || 'wmp_bars_waves'); }catch(e){ return 'wmp_bars_waves'; } }
  function currentRingLenDom(){
    try{
      var r = document.querySelector('#layerPanelMount [data-lrng="ringLen"][data-lscope="fx"]') || document.querySelector('[data-lrng="ringLen"][data-lscope="fx"]');
      if (r && r.value !== '') return Math.round(clamp(Number(r.value), 12, 90));
    }catch(e){}
    var d = D15();
    return Math.round(clamp(num(d && d.ringLen && d.ringLen.value, 36), 12, 90));
  }
  function bgAlphaDom(){
    try{
      var r = document.querySelector('#layerPanelMount [data-lrng="bgFxAlpha"][data-lscope="fx"]') || document.querySelector('[data-lrng="bgFxAlpha"][data-lscope="fx"]');
      if (r && r.value !== '') return Math.round(clamp(Number(r.value), 10, 100));
    }catch(e){}
    var l = layersFx();
    return Math.round(clamp(num(l.bgFxAlpha, 62), 10, 100));
  }
  function bgBlendDom(){
    try{
      var b = document.querySelector('#layerPanelMount [data-lsel="bgBlend"][data-lscope="fx"]') || document.querySelector('[data-lsel="bgBlend"][data-lscope="fx"]');
      if (b && b.value) return String(b.value);
    }catch(e){}
    return String(layersFx().bgBlend || 'screen');
  }
  function lyricVisibleDom(){
    var el = $('fxStageText');
    if (!el) return false;
    try{
      var cs = getComputedStyle(el);
      return cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0.08 && el.getClientRects().length > 0;
    }catch(e){ return false; }
  }
  function lyricHiddenClassDom(){ var st = stageEl(); return !!(st && (st.classList.contains('fxs-lyrics-off') || st.classList.contains('pm-lyrics-off'))); }

  /* 当前有效曲 key（真实 __bmMain.curKey 优先，测试/通知模拟 key 兜底） */
  function realMainKey(){ try{ return String((window.__bmMain && window.__bmMain.curKey) || ''); }catch(e){ return ''; } }
  function effCurKey(){
    var mk = realMainKey();
    if (mk && (!S.simMode || mk !== S.lastRealMainKey)) return mk;
    if (S.trackKey) return S.trackKey;
    var st = S15(); if (st && st.curKey) return String(st.curKey);
    return mk || '';
  }

  /* ===================== 通用几何与矩形运算（纯数学，零布局开销） ===================== */
  function rectArea(r){ return (r && r.right > r.left && r.bottom > r.top) ? (r.right - r.left) * (r.bottom - r.top) : 0; }
  function interArea(a, b){
    if (!a || !b) return 0;
    var w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    var h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return (w > 0 && h > 0) ? w * h : 0;
  }
  function rectsOverlap(a, b, tol){
    var w = Math.min(a.right, b.right) - Math.max(a.left, b.left);
    var h = Math.min(a.bottom, b.bottom) - Math.max(a.top, b.top);
    return w > (tol || 0) && h > (tol || 0);
  }
  // 合并相交障碍框为不相交的包围盒集合 → 面积求和无重复计数、完全精确
  function mergeObstacles(list){
    var out = (list || []).map(function(r){ return { left:r.left, top:r.top, right:r.right, bottom:r.bottom }; }).filter(function(r){ return rectArea(r) > 4; });
    var changed = true, guard = 0;
    while (changed && guard++ < 20){
      changed = false;
      for (var i = 0; i < out.length; i++){
        for (var j = i + 1; j < out.length; j++){
          if (interArea(out[i], out[j]) > 0){
            out[i] = { left:Math.min(out[i].left, out[j].left), top:Math.min(out[i].top, out[j].top), right:Math.max(out[i].right, out[j].right), bottom:Math.max(out[i].bottom, out[j].bottom) };
            out.splice(j, 1); changed = true; break;
          }
        }
        if (changed) break;
      }
    }
    return out;
  }
  function sumOverlap(rect, obsList){
    var s = 0;
    for (var i = 0; i < (obsList || []).length; i++) s += interArea(rect, obsList[i]);
    return s;
  }

  /* 归一化视频坐标 box {x,y,w,h} → 舞台像素 rect（舞台 .fxs-bg 为 object-fit:cover） */
  function stageWH(){
    var st = stageEl(), r = st ? st.getBoundingClientRect() : null;
    var W = (r && r.width > 10) ? r.width : (window.innerWidth || 1280);
    var H = (r && r.height > 10) ? r.height : (window.innerHeight || 720);
    var L = (r && r.width > 10) ? r.left : 0, T = (r && r.height > 10) ? r.top : 0;
    return { W: W, H: H, left: L, top: T };
  }
  function mapNormBoxToStage(b, W, H, va){
    if (!b || typeof b !== 'object') return null;
    va = num(va, 16 / 9); if (!(va > 0.05)) va = 16 / 9;
    var dw = Math.max(W, H * va), dh = dw / va;
    var ox = (dw - W) / 2, oy = (dh - H) / 2;
    var l = num(b.x, 0) * dw - ox, t = num(b.y, 0) * dh - oy;
    var w = num(b.w, 0) * dw, h = num(b.h, 0) * dh;
    var r = { left: Math.max(0, l), top: Math.max(0, t), right: Math.min(W, l + w), bottom: Math.min(H, t + h) };
    if (r.right - r.left < 2 || r.bottom - r.top < 2) return null;
    return r;
  }
  function mapBoxPublic(b){
    var wh = stageWH();
    var va = num(S._lastAspect, 16 / 9);
    var r = mapNormBoxToStage(b, wh.W, wh.H, va);
    return r ? { left: r1(r.left), top: r1(r.top), right: r1(r.right), bottom: r1(r.bottom), width: r1(r.right - r.left), height: r1(r.bottom - r.top) } : null;
  }

  var ZONE_ZH = { bottom: '底部', top: '顶部', top_left: '左上', top_right: '右上', middle: '中部', bottom_left: '左下', bottom_right: '右下', left: '左侧', right: '右侧' };
  var KIND_ZH = { disc: '内嵌唱片', square_cover: '内嵌封面图', avatar: '人物/头像', person: '人物', visualizer: '内嵌频谱' };
  var ZONE_SIDE_ZH = {
    left_top: '左上角', right_top: '右上角', left_bottom: '左下角', right_bottom: '右下角',
    left_side: '左侧中部', right_side: '右侧中部', center: '居中'
  };
  var POS_FALLBACK = ['left_top', 'right_top', 'left_bottom', 'right_bottom', 'left_side', 'right_side'];

  function coverSidePx(size, W, H){
    return clamp(size * W, 36, Math.min(W, H) * 0.92);
  }
  function posToLeftTop(zone, size, W, H){
    var s = coverSidePx(size, W, H);
    var ml = 0.032 * W;
    var topSafe = Math.max(0.10 * H, 68);
    var botTop = H - Math.max(0.11 * H, 92) - s;
    var midTop = Math.max(topSafe, 0.43 * H - s / 2);
    var left = ml, top = topSafe;
    if (zone === 'right_top'){ left = W - ml - s; top = topSafe; }
    else if (zone === 'left_bottom'){ left = ml; top = botTop; }
    else if (zone === 'right_bottom'){ left = W - ml - s; top = botTop; }
    else if (zone === 'left_side'){ left = ml; top = midTop; }
    else if (zone === 'right_side'){ left = W - ml - s; top = midTop; }
    else if (zone === 'center'){ left = (W - s) / 2; top = Math.max(topSafe, 0.40 * H - s / 2); }
    top = clamp(top, Math.max(50, 0.06 * H), Math.max(50, H - s - 36));
    left = clamp(left, 8, Math.max(8, W - s - 8));
    return { left: left / W, top: top / H, pxLeft: left, pxTop: top, side: s };
  }

  /* 预测歌词盒（舞台像素，坐标相对舞台左上角；与 CSS 排版公式一致） */
  function predictLyricRect(mode, W, H, fsPx, bottomPx, lyricShown){
    if (!lyricShown) return null;
    var padV = 16;
    if (mode === 'ktv2'){
      var f = Math.max(24, fsPx || 54);
      var estH = Math.min(H * 0.36, Math.max(140, f * 1.24 * 2 + Math.max(20, f * 0.36) + 34));
      var cY = H * 0.63;
      var top = clamp(cY - estH / 2, Math.max(64, H * 0.08), Math.max(70, H - 108 - estH));
      return { left: 0.04 * W, top: top, right: 0.96 * W, bottom: top + estH };
    }
    if (mode === 'right'){
      return { left: 0.43 * W, top: 0.25 * H, right: 0.95 * W, bottom: 0.25 * H + Math.max(120, fsPx * 3.4) };
    }
    var w = Math.min(0.86 * W, 1080);
    var h = (mode === 'bottom') ? (fsPx * 1.3 + padV + 4) : (fsPx * 1.3 + Math.round(fsPx * 0.64) * 1.3 + 36);
    var b = bottomPx || (mode === 'bottom' ? Math.max(0.06 * H, 54) : Math.max(0.08 * H, 68));
    var bot = H - b;
    return { left: (W - w) / 2, top: bot - h, right: (W + w) / 2, bottom: bot };
  }

  /* 避让核心：在固定候选位（左下/右下/左上/右上/左侧/右侧/居中）中挑「与障碍+歌词零重叠且最接近预设审美偏好」的位置 */
  function choosePlacement(preset, size, obstacles, lyricRect, W, H){
    var info = { candidates: [], chosenZone: '', overlapArea: 0, pass: 1, shrunk: false };
    var prefer = (preset.preferZones && preset.preferZones.length) ? preset.preferZones.slice() : [preset.coverPos.zone || 'left_top'];
    var zones = [];
    prefer.forEach(function(z){ if (zones.indexOf(z) < 0) zones.push(z); });
    POS_FALLBACK.forEach(function(z){ if (zones.indexOf(z) < 0) zones.push(z); });
    // 非居中预设不把 center 塞进自动候选（避免突然盖到 MV 人物正中）；center 预设允许保留居中但碰撞时才让开
    if (prefer.indexOf('center') < 0 && zones.indexOf('center') >= 0) zones.splice(zones.indexOf('center'), 1);

    var obsMerged = mergeObstacles(obstacles.map(function(o){ return o.rect || o; }));
    var sizesToTry = [size, Math.max(0.12, Math.round(size * 0.84 * 1000) / 1000)];

    for (var pass = 0; pass < sizesToTry.length; pass++){
      var sz = sizesToTry[pass];
      var sPx = coverSidePx(sz, W, H);
      var prefPos = preset.coverPos && preset.coverPos.zone && prefer.indexOf(preset.coverPos.zone) >= 0
        ? posToLeftTop(preset.coverPos.zone, sz, W, H)
        : posToLeftTop(prefer[0] || 'left_top', sz, sz ? W : W, H);
      var prefCx = prefPos.pxLeft + sPx / 2, prefCy = prefPos.pxTop + sPx / 2;
      var best = null;
      info.candidates = [];
      for (var i = 0; i < zones.length; i++){
        var z = zones[i];
        var lt = posToLeftTop(z, sz, W, H);
        var r = { left: lt.pxLeft, top: lt.pxTop, right: lt.pxLeft + sPx, bottom: lt.pxTop + sPx };
        var ovObs = sumOverlap(r, obsMerged);
        var ovLyr = (lyricRect && preset.lyricShow) ? interArea(r, lyricRect) : 0;
        var dist = Math.sqrt(Math.pow((lt.pxLeft + sPx / 2) - prefCx, 2) + Math.pow((lt.pxTop + sPx / 2) - prefCy, 2));
        // 偏好顺序加成（0.02*对角线 微小权重，优先保留预设设计的审美构图）
        var idxPenalty = (prefer.indexOf(z) >= 0 ? prefer.indexOf(z) : prefer.length) * (0.012 * Math.sqrt(W * W + H * H));
        var overlap = ovObs + ovLyr;
        var score = overlap * 1000 + dist + idxPenalty;
        var row = { zone: z, left: r1(r.left), top: r1(r.top), right: r1(r.right), bottom: r1(r.bottom), overlapObs: r1(ovObs), overlapLyric: r1(ovLyr), score: r1(score) };
        info.candidates.push(row);
        if (!best || score < best.score) best = { zone: z, lt: lt, r: r, overlap: overlap, score: score, ovObs: ovObs, ovLyr: ovLyr };
      }
      info.pass = pass + 1;
      info.shrunk = (pass > 0);
      info.bestOverlap = best ? best.overlap : 0;
      if (best && best.overlap <= 0.5){
        info.chosenZone = best.zone;
        info.overlapArea = 0;
        info.chosenRect = { left: best.r.left, top: best.r.top, right: best.r.right, bottom: best.r.bottom };
        info.preferredUnchanged = (best.zone === prefer[0] && pass === 0);
        return { zone: best.zone, left: r2(best.lt.left), top: r2(best.lt.top), size: sz, info: info };
      }
      info._lastBest = best;
    }
    var fb = info._lastBest || { zone: prefer[0] || 'left_top', lt: posToLeftTop(prefer[0] || 'left_top', size, W, H), overlap: 0 };
    info.chosenZone = fb.zone;
    info.overlapArea = r1(fb.overlap);
    info.chosenRect = { left: fb.r.left, top: fb.r.top, right: fb.r.right, bottom: fb.r.bottom };
    info.preferredUnchanged = false;
    return { zone: fb.zone, left: r2(fb.lt.left), top: r2(fb.lt.top), size: size, info: info };
  }

  /* ===================== 场景特征采集（只读已有内存/缓存，绝不启动抓帧/像素分析） ===================== */
  function featCacheStore(key, ft, meta){
    if (!key || !ft) return;
    S.featByKey[key] = { ft: ft, meta: meta || {}, at: now() };
    var ks = Object.keys(S.featByKey);
    if (ks.length > 24){ ks.sort(function(a, b){ return S.featByKey[a].at - S.featByKey[b].at; }); for (var i = 0; i < ks.length - 20; i++) delete S.featByKey[ks[i]]; }
  }
  function lookupCachedFeature(key){
    if (S.featByKey[key] && S.featByKey[key].ft) return S.featByKey[key];
    var st = S15();
    if (st && st.lastFeature && (!st.curKey || st.curKey === key || key === st.curKey)){
      featCacheStore(key, st.lastFeature, null);
      return S.featByKey[key];
    }
    try{
      var w = w15();
      if (w && typeof w.getCache === 'function'){
        var c = w.getCache() || {};
        var ks = Object.keys(c);
        for (var i = 0; i < ks.length; i++){
          var ent = c[ks[i]];
          if (ent && (ent.key === key || ks[i].indexOf(key + '||') === 0)){
            var ft = ent.features || ent.ft || (ent.preset && ent.preset.features) || null;
            // W15-E cache entry 的 features 是 compactFeatures（含 region/embedded/placement）
            if (ft && (ft.region || ft.embedded)){
              var out = { ft: ft, meta: { fromW15Cache: true }, at: now() };
              S.featByKey[key] = out;
              return out;
            }
          }
        }
      }
    }catch(e){}
    return null;
  }

  function collectScene(){
    var key = effCurKey();
    var st = S15();
    var meta = {};
    if (S.trackMeta && (!S.trackMeta.key || S.trackMeta.key === key)) meta = clone(S.trackMeta) || {};
    var cached = lookupCachedFeature(key);
    var ft = (cached && cached.ft) || null;
    if (!ft && st && st.lastFeature && (st.curKey === key || S.simMode)){ ft = st.lastFeature; }

    var m = (window.__bmMain && window.__bmMain.byKey) ? (window.__bmMain.byKey.get(key) || null) : null;
    if (m){
      if (!meta.title) meta.title = String(m.title || '');
      if (!meta.duration) meta.duration = num(m.duration, 0);
    }
    if (cached && cached.meta){ for (var k0 in cached.meta){ if (meta[k0] == null) meta[k0] = cached.meta[k0]; } }

    var fp = String((st && st.curFp) || '');
    var fm = /^(\d+)x(\d+)\|([\d.]+)s\|/.exec(fp);
    var vw = num(meta.videoW, 0), vh = num(meta.videoH, 0), dur = num(meta.duration, 0);
    if (fm){ if (!vw) vw = Number(fm[1]) || 0; if (!vh) vh = Number(fm[2]) || 0; if (!dur) dur = Number(fm[3]) || 0; }
    if ((!vw || !vh) && st && st.curFp === '' && !S.simMode){
      // 尝试舞台背景视频尺寸（只读属性，不 seek 不抓帧）
      try{
        var bv = $('fxBgVideo');
        if (bv && bv.videoWidth > 0 && bv.videoHeight > 0){ vw = vw || bv.videoWidth; vh = vh || bv.videoHeight; }
      }catch(e){}
    }
    var va = num(meta.aspect, 0);
    if (!(va > 0.05)){
      if (vw > 0 && vh > 0) va = vw / vh;
      else if (ft && ft.region && num(ft.region.aspect, 0) > 0.05) va = num(ft.region.aspect, 16 / 9);
      else va = 16 / 9;
    }
    S._lastAspect = va;

    var w21 = null;
    try{ if (window.__bmW21Auto && typeof window.__bmW21Auto.get === 'function') w21 = window.__bmW21Auto.get(); }catch(e){}
    // 仅当 W21 的 curKey 与当前曲一致（或未标曲号）时才采用其 profile，避免切歌瞬间误用上一曲 profile
    var w21Profile = (w21 && w21.profile && (!w21.curKey || w21.curKey === key)) ? w21.profile : '';
    if (w21 && w21.plan){ S.w21Plan = w21.plan; }

    // 纯音乐 / 无画面判定：显式 meta.hasVideo===false，或没有任何视频尺寸且 W15-E 处于 no-video / idle 且无内嵌框
    var hasVideo = meta.hasVideo;
    if (hasVideo == null){
      hasVideo = !!(vw > 0 && vh > 0) || !!(ft && ((ft.region && ft.region.ok !== false) || (ft.embedded && ft.embedded.found)));
      if (!hasVideo && st && st.curStatus === 'no-video') hasVideo = false;
      if (!hasVideo && st && !st.curKey && !key) hasVideo = true;
      if (!hasVideo && !vw && !ft) hasVideo = false;
    }

    var wh = stageWH(), W = wh.W, H = wh.H;
    var obstacles = [], embedBoxes = [], hardsubBoxes = [], featSummary = {};
    if (ft){
      var reg = ft.region, emb = ft.embedded;
      var hasSub = !!(reg && reg.ok !== false && reg.has_subtitle && num(reg.confidence, 0) >= 0.5);
      var zone = String((reg && reg.zone) || 'bottom').toLowerCase();
      var subConf = hasSub ? num(reg.confidence, 0) : 0;
      featSummary.hasSub = hasSub; featSummary.subConf = subConf; featSummary.zone = zone;
      if (hasSub){
        var srect = mapNormBoxToStage(reg.box, W, H, va);
        if (!srect){
          // 只有 zone 没有 box 时按区域带兜底
          var zb = zone.indexOf('top') === 0 ? { x: 0.12, y: 0.05, w: 0.76, h: 0.12 }
            : (zone === 'middle' ? { x: 0.15, y: 0.40, w: 0.7, h: 0.18 } : { x: 0.12, y: 0.84, w: 0.76, h: 0.12 });
          srect = mapNormBoxToStage(zb, W, H, va);
        }
        if (srect){
          var hItem = { rect: srect, zone: zone, conf: subConf, type: 'hardsub', label: '原片硬字幕（' + (ZONE_ZH[zone] || zone) + '，置信 ' + Math.round(subConf * 100) + '%）' };
          hardsubBoxes.push(hItem); obstacles.push(hItem);
        }
      }
      var embFound = !!(emb && emb.ok !== false && emb.found && emb.kind && emb.kind !== 'none' && num(emb.confidence, 0) >= 0.55);
      var kind = embFound ? String(emb.kind) : 'none', embConf = embFound ? num(emb.confidence, 0) : 0;
      featSummary.embFound = embFound; featSummary.embKind = kind; featSummary.embConf = embConf;
      var eboxNorm = (embFound && emb.box && num(emb.box.w, 0) > 0.01 && num(emb.box.h, 0) > 0.01) ? emb.box : null;
      if (eboxNorm){
        var erect = mapNormBoxToStage(eboxNorm, W, H, va);
        if (erect){
          var eItem = { rect: erect, kind: kind, conf: embConf, type: 'embed', normBox: { x: num(eboxNorm.x, 0), y: num(eboxNorm.y, 0), w: num(eboxNorm.w, 0), h: num(eboxNorm.h, 0) }, label: (KIND_ZH[kind] || '画面元素') + '（置信 ' + Math.round(embConf * 100) + '%）' };
          embedBoxes.push(eItem); obstacles.push(eItem);
        }
      } else if (embFound && kind !== 'visualizer') {
        // 检出内嵌元素但无精确 box：给保守中置偏下避让带（仅作兜底）
        var fbR = mapNormBoxToStage({ x: 0.30, y: 0.24, w: 0.40, h: 0.48 }, W, H, va);
        if (fbR){ var fbIt = { rect: fbR, kind: kind, conf: embConf, type: 'embed-est', normBox: null, label: (KIND_ZH[kind] || '内嵌元素') + '（区域估算）' }; embedBoxes.push(fbIt); obstacles.push(fbIt); }
      }
    }

    // W4 内存中的最近一次内嵌检测结果（只读 __bmW4CoverHide.state()，不触发其检测）
    try{
      var W4 = window.__bmW4CoverHide;
      if (W4 && typeof W4.state === 'function'){
        var ws = W4.state();
        if (ws && ws.enabled !== false && ws.box && num(ws.confidence, 0) >= 0.55 && ws.kind && ws.kind !== 'none' && (!ws.lastKey || ws.lastKey === key)){
          var wrect = mapNormBoxToStage(ws.box, W, H, va);
          var dup = false;
          for (var di = 0; di < embedBoxes.length; di++){ if (interArea(wrect, embedBoxes[di].rect) > 0.5 * Math.min(rectArea(wrect), rectArea(embedBoxes[di].rect))){ dup = true; break; } }
          if (wrect && !dup){
            var wIt = { rect: wrect, kind: String(ws.kind), conf: num(ws.confidence, 0), type: 'embed-w4', normBox: { x: num(ws.box.x, 0), y: num(ws.box.y, 0), w: num(ws.box.w, 0), h: num(ws.box.h, 0) }, label: 'W4 ' + (KIND_ZH[ws.kind] || ws.kind) + '（置信 ' + Math.round(num(ws.confidence, 0) * 100) + '%）' };
            embedBoxes.push(wIt); obstacles.push(wIt);
            if (!featSummary.embFound){ featSummary.embFound = true; featSummary.embKind = String(ws.kind); featSummary.embConf = num(ws.confidence, 0); }
          }
        }
      }
    }catch(e){}

    var bgmSel = $('fxBgModeSel');
    var fxMvOn = !!(bgmSel && (bgmSel.value === 'mv' || bgmSel.value === 'mvblur'));
    var w21LyricHide = null;
    try{
      if (w21 && w21.auto !== false && !isLocked('lyric') && w21.wantLyricHidden === true) w21LyricHide = true;
    }catch(e){}

    return {
      key: key, title: String(meta.title || ''), hasVideo: !!hasVideo, aspect: va, videoW: vw, videoH: vh, duration: dur,
      lowRes: (vw > 0 && vh > 0 && (vw < 480 || vh < 360)), vertical: (va < 1.05),
      ft: ft, fs: featSummary, obstacles: obstacles, embedBoxes: embedBoxes, hardsubBoxes: hardsubBoxes,
      W: W, H: H, w21: w21, w21Profile: w21Profile, w21LyricHide: w21LyricHide, fxMvOn: fxMvOn
    };
  }

  /* ===================== 方案生成（W21 11 档映射 + 固定预设 9 维度 + 自动避让 + 审美依据） ===================== */
  var GMV_RE = /(GMV|AMV|MAD|混剪|卡点|高燃|燃向|踩点|剪辑向)/i;
  var KTV_RE = /(KTV|卡拉OK|karaoke|伴奏|伴唱)/i;
  var BOTTOM_ZONES = { bottom: 1, bottom_left: 1, bottom_right: 1 };

  function localW21Profile(scene){
    if (!scene.hasVideo) return 'audio';
    var fs = scene.fs || {};
    if (fs.embFound && fs.embConf >= 0.62){
      var k = fs.embKind;
      if (k === 'disc') return 'embedded_disc';
      if (k === 'square_cover') return 'embedded_square';
      if (k === 'visualizer') return 'embedded_visualizer';
      return 'embedded_person';
    }
    if (fs.hasSub && fs.subConf >= 0.62){
      return BOTTOM_ZONES[fs.zone] ? 'mv_caption' : 'mv_caption_top';
    }
    if (scene.lowRes) return 'lowfi';
    if (scene.vertical) return 'portrait';
    if (GMV_RE.test(scene.title || '')) return 'gmv';
    return 'mv';
  }
  function posWord(xN, yN){
    var h = xN < 0.36 ? '左' : (xN > 0.64 ? '右' : '中');
    var v = yN < 0.35 ? '上方' : (yN > 0.65 ? '下方' : '部');
    if (v === '部') return h === '中' ? '中央' : ('中' + h);
    return h + v; // 如「右上方」「左下方」「中上方」
  }

  function currentDomLyricMode(){
    var st = stageEl();
    if (st && st.classList.contains('bm-ktv2-on')) return 'ktv2';
    if (st && st.classList.contains('bm-w24-lyr-bottom')) return 'bottom';
    if (st && st.classList.contains('bm-w24-lyr-right')) return 'right';
    return 'classic';
  }

  var HARD_RING_DUP = { mc_ring:1, ncs_neon:1, orbit_burst:1, luma_web:1, ncs_prism:1, spiral_tower:1, v1_ripple_orbs:1, luma_ice:1, luma_cyan:1, luma_violet:1, avee_mirror:1, audio_smooth:1, raiden_storm:1 };

  function isHardVetoProfile(wp){
    return wp === 'embedded_disc' || wp === 'embedded_square' || wp === 'embedded_visualizer' || wp === 'lowfi';
  }

  /* 硬场景约束（在 applyIntensity 之后强制执行，任何档位都不能覆盖硬字幕/内嵌画面退让规则） */
  function applyHardSceneVeto(p, wp, scene){
    if (wp === 'embedded_disc' || wp === 'embedded_square' || wp === 'embedded_visualizer'){
      p.coverShow = false; p.ring.on = false; p.bgfx.on = false;
      p.lyricShow = true; p.lyricMode = 'classic';
    } else if (wp === 'lowfi' && scene && scene.hasVideo){
      p.ring.on = false; p.bgfx.on = false; p.stageBg = 'solid'; p.lyricMode = 'classic';
    } else if (wp === 'mv_caption' && scene && scene.hasVideo){
      /* 底部硬字幕避让：低背景干扰，不随高挡堆背景特效 */
      p.ring.style = 'audio_smooth'; p.ring.len = Math.min(num(p.ring.len, 20), 20);
      p.bgfx.on = false; p.stageBg = 'mv';
    }
    return p;
  }

  /* 自动挡强度映射（只改候选 p，随后由 locked / partAuto 决定哪些真正应用；1 档严格原行为） */
  function applyIntensity(p, inten, wp, scene){
    inten = clamp(Math.round(num(inten, 1)), 0, 2);
    if (inten === 1) return p;   /* 标准档：保持现有行为完全不变 */
    var hard = isHardVetoProfile(wp) || wp === 'mv_caption';
    if (inten === 0){
      p.ring.on = false;
      p.bgfx.on = false;
      if (p.coverShow){
        p.coverSize = Math.min(num(p.coverSize, 0.2), 0.14);
        p.coverStyle = 'plain';
      }
      p.ring.len = Math.min(num(p.ring.len, 20), 20);
    } else if (inten === 2 && !hard){
      if (!HARD_RING_DUP[p.ring.style]) p.ring.style = 'mc_ring';
      p.ring.on = true;
      p.ring.len = Math.min(80, Math.round(num(p.ring.len, 26) * 1.25));
      p.ring.strength = Math.min(1, num(p.ring.strength, 0.5) * 1.2);
      p.bgfx.on = true;
      p.bgfx.alpha = Math.min(64, Math.round(Math.max(num(p.bgfx.alpha, 36), 36) * 1.2));  /* 封顶 ≤64 防刺眼/糊屏 */
      if (p.bgfx.style === p.ring.style) p.bgfx.style = (p.ring.style === 'mc_ring' ? 'wmp_mystify' : 'wmp_bars_waves');
      if (p.stageBg === 'solid' && wp !== 'lowfi') p.stageBg = 'mv';
      /* 封面尺寸不随高挡放大，避免遮挡歌词 */
    }
    return p;
  }

  /* 动次打次自动挡联动方案（纯数据，在 applySpec 时才真正调用 W21 setAuto） */
  function computeBeatAutoSpec(wp, inten, autoBranch, action){
    var bx = window.__bmCoverFxW21;
    var supported = !!(bx && typeof bx.setAuto === 'function');
    inten = clamp(Math.round(num(inten, 1)), 0, 2);
    if (!supported) return { supported: false, enabled: false, strength: 0.42, level: inten };
    var hard = isHardVetoProfile(wp) || wp === 'mv_caption';
    /* W51：画面已足够（none）/中间态（light）不自动抖动；仅素画面（full）+ 高档才开；动效关闭时也不开 */
    var act = action || 'full';
    var want = !!(autoBranch && S.layoutAuto && inten === 2 && !hard && act === 'full' && !motionOff());
    /* 不同档位下振幅/震幅不同：低 0.2、标准 0.42、高 0.72（经 setAuto 传给引擎映射到缩放/震幅/光影）；轻量档 0.44 仅保留参数字段 */
    var strengthByLevel = [0.2, 0.42, 0.72];
    var strength = (act === 'light') ? 0.44 : strengthByLevel[inten];
    return { supported: true, enabled: want, strength: strength, level: inten, action: act };
  }

  /* ===================== W26 环 / 方形封面严丝合缝镶嵌 ===================== */
  function ringInlayKind(style){
    style = String(style || '');
    if (!style || style === 'off' || style === 'audio_smooth' || style.indexOf('gl_') === 0) return '';
    if (style.indexOf('tri') >= 0 || style.indexOf('triangle') >= 0) return '';
    if (style === 'luma_squircle' || /squircle|square_ring|box_ring/.test(style)) return 'square';
    var roundMap = { mc_ring:1, ncs_neon:1, avee_mirror:1, orbit_burst:1, luma_web:1, ncs_prism:1, v1_ripple_orbs:1, luma_ice:1, luma_cyan:1, luma_violet:1, spiral_tower:1, w2_light_rings:1 };
    if (roundMap[style]) return 'round';
    if (/wave|bars|smooth/.test(style)) return '';
    if (/ring|circle|donut|halo/.test(style)) return 'round';
    return '';
  }

  function currentEffRingInfo(){
    var dR = D15() && D15().ring;
    var manualR = !!(dR && dR.on) || !partAutoOn('ring') || isLocked('ring');
    if (manualR){
      var stR = (dR && dR.value && dR.value !== 'off') ? String(dR.value) : ringStyleDom();
      return { on: ringOnDom(), style: stR || 'mc_ring', len: currentRingLenDom(), manual: true };
    }
    if (S.target && S.target.ring && !S.target.ring.locked && autoOn()){
      return { on: S.target.ring.on !== false, style: S.target.ring.style || ringStyleDom() || 'mc_ring', len: S.target.ring.len || currentRingLenDom(), manual: false };
    }
    return { on: ringOnDom(), style: ringStyleDom() || 'mc_ring', len: currentRingLenDom(), manual: false };
  }

  /* 环内沿紧贴封面外沿 +8px（drawStageFx rFn(coverR,8)，squircle 沿 rFn(a)+4）：令封面边长 D 贴合环内净直径，
     外圈律动条长度按 ringLen*2.1（drawStageFx maxLen 公式）预留在外侧，整体居中于安全区不碰歌词与底栏。 */
  function computeInlayCover(rSt, rLen, lyricOn, W, H, lyrRect){
    var kind = ringInlayKind(rSt);
    if (!kind) return null;
    W = W || stWidth(); H = H || stHeight();
    var band = lyricAvoidBand(W, H);
    var topSafe = band.topSafe, botLimit = band.botLimit;
    var rightMode = false;
    if (lyricOn && lyrRect){
      if (lyrRect.left > W * 0.35 && (lyrRect.right - lyrRect.left) < W * 0.62) rightMode = true;
      else if (isFinite(lyrRect.top) && (lyrRect.top - 24) > topSafe + 90) botLimit = Math.min(botLimit, lyrRect.top - 24);
    }
    if (lyricOn && !lyrRect){
      var lr = measuredLyricRectRel();
      if (lr){
        if (lr.left > W * 0.35 && (lr.right - lr.left) < W * 0.62) rightMode = true;
        else if ((lr.top - 24) > topSafe + 90) botLimit = Math.min(botLimit, lr.top - 24);
      }
    }
    var availH = Math.max(110, botLimit - topSafe);
    var availW = Math.max(110, W * 0.86);
    var barSpace = Math.min(110, Math.max(34, num(rLen, 26) * 2.1));
    var room = Math.max(72, Math.min(availH, availW) - 2 * barSpace - 22);
    var kInt = (S.intensity === 0 ? 0.88 : (S.intensity === 2 ? 1.1 : 1));
    var D = Math.min(room, Math.min(W, H) * 0.56) * kInt;
    var maxD = Math.max(56, Math.min(availH, availW) - 2 * barSpace - 16);
    D = clamp(D, 56, maxD);
    var cx = W * 0.5, cy = topSafe + availH * 0.5;
    if (rightMode && lyricOn){
      var rightLim = (lyrRect && isFinite(lyrRect.left) ? lyrRect.left : W * 0.42) - 26;
      var leftLim = 18;
      var dLim = rightLim - leftLim - 2 * barSpace - 12;
      if (dLim >= 56) D = Math.min(D, dLim);
      cx = clamp((leftLim + rightLim) / 2, D / 2 + barSpace + leftLim, Math.max(D / 2 + barSpace + leftLim, rightLim - D / 2 - barSpace));
    }
    cy = clamp(cy, topSafe + D / 2 + barSpace + 8, Math.max(topSafe + D / 2 + barSpace + 8, botLimit - D / 2 - barSpace - 8));
    var left = (cx - D / 2) / W, top = (cy - D / 2) / H;
    return {
      kind: kind, square: (kind === 'square'),
      style: kind === 'square' ? 'plain' : 'vinyl',
      show: true, left: r4(left), top: r4(top), size: r4(D / W),
      cx: r1(cx), cy: r1(cy), side: r1(D)
    };
  }

  function inlayBlockedByObstacles(inlay, obstacles){
    if (!inlay || !obstacles || !obstacles.length) return false;
    var half = inlay.side / 2 + 18;
    var box = { left: inlay.cx - half, top: inlay.cy - half, right: inlay.cx + half, bottom: inlay.cy + half };
    var area = Math.max(1, (box.right - box.left) * (box.bottom - box.top));
    for (var i = 0; i < obstacles.length; i++){
      var o = obstacles[i];
      if (!o || !o.rect || o.type === 'hardsub') continue;
      if (interArea(box, o.rect) > area * 0.06) return true;
    }
    return false;
  }

  function applyRingInlayToSpec(spec, scene, wp){
    if (!spec || !spec.cover || !spec.ring) return;
    spec.cover.inlay = false; spec.cover.inlayKind = '';
    var dC = D15() && D15().cover;
    if (dC && dC.on) return;                          /* 手动锁封面绝不开镶嵌 */
    if (!partAutoOn('cover') || isLocked('cover')) return;
    if (S.inlayManualExit) return;
    if (wp === 'embedded_person') return;             /* 人物画面不把封面拉大到中心抢人 */
    var rOn, rSt, rLen;
    if (!partAutoOn('ring')){
      rOn = ringOnDom(); rSt = ringStyleDom(); rLen = currentRingLenDom();
    } else {
      rOn = !!spec.ring.on; rSt = spec.ring.style; rLen = spec.ring.len;
      var dR = D15() && D15().ring;
      if (dR && dR.on){ rOn = ringOnDom(); rSt = ringStyleDom() || (dR.value !== 'off' ? String(dR.value) : ''); rLen = currentRingLenDom(); }
    }
    if (!rOn) return;
    var k = ringInlayKind(rSt);
    if (!k) return;
    var lyrOn = spec.lyric ? !!spec.lyric.show : lyricVisibleDom();
    var lyrRect = (spec.lyric && lyrOn) ? predictLyricRect(spec.lyric.mode, scene.W, scene.H, spec.lyric.fsPx, spec.lyric.lyrBottomPx, true) : null;
    var inl = computeInlayCover(rSt, rLen, lyrOn, scene.W, scene.H, lyrRect);
    if (!inl) return;
    if (inlayBlockedByObstacles(inl, scene.obstacles)) return;
    spec.cover.show = true;
    spec.cover.style = inl.style;
    spec.cover.styleLocked = false;
    spec.cover.left = inl.left; spec.cover.top = inl.top; spec.cover.size = inl.size;
    spec.cover.inlay = true; spec.cover.inlayKind = inl.kind;
    spec.cover.locked = false;
    spec.reasons.push('环绕款「' + rSt + '」' + (k === 'square' ? '方形' : '圆环') + '镶嵌 → 封面嵌入环内沿同心居中（圆环配黑胶 / 方环配方形封面），外圈律动避开歌词');
  }

  function clearInlayDom(st){
    st = st || stageEl();
    if (st){
      st.classList.remove('bm-w26-inlay', 'bm-w26-inlay-sq');
      if (st.style){ try{ st.style.removeProperty('--w26-inlay-br'); }catch(e){} }
    }
    var els = coverEls();
    if (els && els.fw) els.fw.classList.remove('bm-w26-sq-inlay');
  }

  function clearInlayState(st, markManualExit){
    clearInlayDom(st);
    S.inlayActive = false;
    S.inlayPrevCover = null;
    if (markManualExit) S.inlayManualExit = true;
  }

  function syncRingInlay(reason, opts){
    opts = opts || {};
    var st = stageEl(); if (!st) return { ok: false, reason: 'no-stage' };
    var els = coverEls(); if (!els || !els.cov) return { ok: false, reason: 'no-cover-el' };
    st.classList.add('bm-w24-geom', 'bm-w24-cv-own');
    var ri = currentEffRingInfo();
    var k = ringInlayKind(ri.style);
    var dC = D15() && D15().cover;
    var canCover = !(dC && dC.on) && partAutoOn('cover') && !isLocked('cover');
    if (opts.force) canCover = !(dC && dC.on) && partAutoOn('cover');
    if (opts.resetExit) S.inlayManualExit = false;
    if (!ri.on || !k || !canCover || S.inlayManualExit){
      var wasInlay = !!S.inlayActive;
      if (wasInlay){
        clearInlayDom(st);
        S.inlayActive = false;
        var prev = S.inlayPrevCover ? clone(S.inlayPrevCover) : null;
        S.inlayPrevCover = null;
        if (autoOn() && !S.manualPreset && opts.rerunAuto !== false && canCover){
          var spec = decideFromScene(collectScene(), {});
          return { ok: true, inlay: false, applied: applySpec(spec, { trigger: 'inlay-exit:' + (reason || 'api') }) };
        }
        var rc = prev || S.lastNonInlayCover || { show: true, style: 'plain', left: 0.04, top: 0.12, size: 0.22 };
        rc.inlay = false; rc.inlayKind = ''; rc.locked = false; rc.styleLocked = false;
        clearPartTimers('cover'); S.seq.cover++; S.partSig.cover = partCoverSig(rc);
        applyCoverTransition(rc, S.seq.cover, durMs(false));
        if (S.target){ S.target.cover = clone(rc); S.targetSig = specSig(S.target); }
        return { ok: true, inlay: false, restored: true };
      }
      return { ok: true, inlay: false, noop: true, reason: !ri.on ? 'ring-off' : (!k ? 'non-inlay-ring' : 'cover-manual-or-locked') };
    }
    var lyrOn = lyricVisibleDom() && !lyricHiddenClassDom();
    var inl = computeInlayCover(ri.style, ri.len, lyrOn, stWidth(), stHeight(), null);
    if (!inl) return { ok: false, reason: 'no-inlay-geom' };
    if (inlayBlockedByObstacles(inl, S.lastObstacles || [])) return { ok: false, reason: 'obstacle' };
    var base = (S.lastNonInlayCover && !S.inlayActive) ? clone(S.lastNonInlayCover) : { show: true, style: inl.style, left: 0.04, top: 0.12, size: 0.24 };
    base.show = true; base.style = inl.style; base.styleLocked = false; base.locked = false;
    base.left = inl.left; base.top = inl.top; base.size = inl.size;
    base.inlay = true; base.inlayKind = inl.kind;
    clearPartTimers('cover'); S.seq.cover++; S.partSig.cover = partCoverSig(base);
    applyCoverTransition(base, S.seq.cover, durMs(false));
    if (S.target){ S.target.cover = clone(base); S.targetSig = specSig(S.target); }
    return { ok: true, inlay: true, cover: clone(base) };
  }

  function getInlayState(){
    var st = stageEl();
    return {
      active: !!S.inlayActive,
      kind: st && st.classList.contains('bm-w26-inlay-sq') ? 'square' : (S.inlayActive ? 'round' : ''),
      manualExit: !!S.inlayManualExit,
      prevCover: clone(S.inlayPrevCover),
      ringKind: ringInlayKind(currentEffRingInfo().style),
      cover: S.target && S.target.cover ? clone(S.target.cover) : null
    };
  }

  /* partAuto[part]===false 的子项：在 decideFromScene 输出后替换为当前手动/DOM 状态并标 locked，applySpec 不再覆盖 */
  function overlayManualPartsIntoSpec(spec){
    if (!partAutoOn('ring')){
      var dR = (D15() && D15().ring) || {};
      spec.ring.on = ringOnDom();
      spec.ring.style = ringStyleDom() || (dR.value && dR.value !== 'off' ? dR.value : 'mc_ring');
      spec.ring.len = currentRingLenDom();
      spec.ring.locked = true; spec.ring.lenLocked = true;
    }
    if (!partAutoOn('bgfx')){
      spec.bgfx.on = bgOnDom(); spec.bgfx.style = bgStyleDom();
      spec.bgfx.alpha = bgAlphaDom(); spec.bgfx.blend = bgBlendDom(); spec.bgfx.locked = true;
    }
    if (!partAutoOn('cover')){
      var dC = D15() && D15().cover;
      spec.cover.locked = true; spec.cover.styleLocked = true;
      if (dC && dC.on){
        spec.cover.show = dC.show !== false;
        spec.cover.left = clamp(num(dC.x, spec.cover.left), 0, 1);
        spec.cover.top = clamp(num(dC.y, spec.cover.top), 0, 1);
        spec.cover.size = clamp(num(dC.size, spec.cover.size), 0.08, 0.75);
      }
    }
    if (!partAutoOn('lyric')){
      spec.lyric.locked = true;
      spec.lyric.show = lyricVisibleDom();
      spec.lyric.mode = currentDomLyricMode();
    }
    return spec;
  }

  function decideFromScene(scene, opts){
    opts = opts || {};
    var reasons = [], avoidReasons = [];
    var manualP = S.manualPreset && PRESETS[S.manualPreset] ? S.manualPreset : '';
    var gPick = null;
    var richA = null, richAction = 'full';
    var p, wp = '';

    if (manualP && !(opts.forceAuto)){
      p = getPreset(manualP);
      reasons.push('手动选定固定舞台布局「' + p.label + '」（优先级高于自动推荐）');
    } else {
      var hint = opts.presetHint || null;
      wp = (hint && hint.profile) ? String(hint.profile) : localW21Profile(scene);
      if (!scene.hasVideo) wp = 'audio';   /* 纯音频画面绝不套用 MV/低清/硬字幕 veto */
      var knownMap = !!W21_TO_W24[wp];
      if (!knownMap) wp = localW21Profile(scene);
      var baseId = W21_TO_W24[wp] || 'mv_clean';
      // K 歌/伴奏标题的画面片 → K 歌主场；对唱/错行向 → 左右错开；长 MV/屏保向 → 极简分置；其余纯 MV 默认 MV 本位
      if (wp === 'mv' && KTV_RE.test(scene.title || '')) baseId = 'ktv_stage';
      if (wp === 'mv' && /(对唱|合唱|错行|错开|一左一右)/.test(scene.title || '')) baseId = 'stagger_lr';
      if (wp === 'mv' && baseId === 'mv_clean' && scene.duration >= 300) baseId = 'minimal_side';
      /* W51：先评估画面本身是否已有歌词/律动、美术是否已足够（丰度主导；手动锁已在外层短路；硬场景约束由本模块识别） */
      try{
        if (window.__bmStageAvoid && typeof window.__bmStageAvoid.assess === 'function'){
          richA = window.__bmStageAvoid.assess(scene, { wp: wp, baseId: baseId, hasHint: !!hint });
          richAction = richA.action || 'full';
          if (richA.extraLyricBoxes && richA.extraLyricBoxes.length && scene.hardsubBoxes && !(scene.fs && scene.fs.hasSub)){
            for (var rbi = 0; rbi < richA.extraLyricBoxes.length; rbi++){
              var rb = richA.extraLyricBoxes[rbi];
              var rrect = mapNormBoxToStage(rb.box, scene.W, scene.H, scene.aspect);
              if (rrect){
                var ritem = { rect: rrect, zone: rb.zone, conf: rb.conf, type: 'hardsub', label: '画面疑似艺术字/大字幕（' + (ZONE_ZH[rb.zone] || rb.zone) + '，置信 ' + Math.round(rb.conf * 100) + '%）' };
                scene.hardsubBoxes.push(ritem); scene.obstacles.push(ritem);
              }
            }
          }
          if (richAction === 'none'){
            baseId = 'mv_clean';
            reasons.push('画面评估：' + (richA.summary || '画面已足够丰富') + ' → 不叠加额外特效/大字，干净 MV 本位 + 最小避让');
          } else if (richAction === 'light'){
            reasons.push('画面评估：' + (richA.summary || '画面中等') + ' → 轻量增强（弱环绕/关背景/不大字）');
          } else {
            reasons.push('画面评估：' + (richA.summary || '画面较素') + ' → 可增强');
          }
        }
      }catch(e){ richA = null; richAction = 'full'; }
      /* W50：音乐风格规则（仅在「决定要增强」后用于挑舞台/强度；画面已足够时不换舞台、不叠加） */
      try{
        if (!hint && window.__bmStageGenre && typeof window.__bmStageGenre.pick === 'function'){
          gPick = window.__bmStageGenre.pick(scene, { wp: wp, baseId: baseId });
          if (window.__bmStageAvoid && typeof window.__bmStageAvoid.gateGenre === 'function') gPick = window.__bmStageAvoid.gateGenre(gPick, { action: richAction }, {});
          if (richAction === 'none' && gPick && gPick.genre && gPick.genre !== 'default') reasons.push('音乐风格「' + gPick.label + '」仅作辅助：画面已足够，不换舞台不加特效（' + (gPick.why || 'art-enough') + '）');
          if (richAction !== 'none' && gPick && gPick.applied && PRESETS[gPick.stage]) baseId = gPick.stage;
        }
      }catch(e){ gPick = null; }
      p = getPreset(baseId);
      reasons.push('画面识别归类「' + wp + '」→ 映射固定布局「' + p.label + '」');
      try{
        if (richAction !== 'none' && gPick && gPick.applied && window.__bmStageGenre && window.__bmStageGenre.tune){
          window.__bmStageGenre.tune(p, gPick, 'pre');
          reasons.push('音乐风格「' + gPick.label + '」→ 舞台「' + gPick.stageLabel + '」（置信 ' + Math.round(gPick.confidence * 100) + '%：' + (gPick.reasons || []).slice(0, 3).join('；') + '）');
        } else if (gPick && gPick.blockedBy && gPick.blockedBy !== 'richness'){
          reasons.push('音乐风格「' + gPick.label + '」遇到硬场景约束（' + gPick.blockedBy + '）→ 画面识别优先，不换舞台');
        }
      }catch(e){}
      if (!scene.hasVideo || wp === 'audio'){
        p.coverShow = true; p.lyricShow = true;
        reasons.push('当前无 MV 主画面（纯音乐/音频）：采用封面黑胶 + 强外延律动 + 背景流光作为主场');
      } else if (wp === 'embedded_disc' || wp === 'embedded_square' || wp === 'embedded_visualizer'){
        p.coverShow = false; p.ring.on = false; p.bgfx.on = false;
        p.lyricShow = true; p.lyricMode = 'classic';
        reasons.push(wp === 'embedded_disc' ? '画面自带唱片/CD → 程序封面与环绕律动主动退让，歌词居中清晰呈现'
          : wp === 'embedded_square' ? '画面自带专辑封面 → 隐藏程序封面避免双封面，保留 MV 原图与歌词'
          : '画面自带频谱 → 关闭叠加频谱与封面，避免两套律动互相干扰');
      } else if (wp === 'embedded_person'){
        p.coverShow = true; p.coverSize = 0.135;
        reasons.push('画面检出人物主体 → 程序封面缩为角标小图并交给避让算法选空位');
      } else if (wp === 'mv_caption' && scene.hasVideo){
        p.ring.style = 'audio_smooth'; p.ring.len = 20; p.bgfx.on = false; p.stageBg = 'mv';
        var fsCap = scene.fs || {};
        if (partAutoOn('lyric') && !isLocked('lyric') && (scene.w21LyricHide || (fsCap.hasSub && BOTTOM_ZONES[fsCap.zone] && num(fsCap.subConf, 0) >= 0.72))){
          p.lyricShow = false;
          reasons.push('底部高置信硬字幕（≥72%）→ 程序歌词平滑淡出，避免与画面内嵌歌词双重重叠');
        } else {
          p.lyricShow = true; p.lyricMode = 'classic';
          reasons.push('底部中置信硬字幕 → 不盲目隐藏歌词，改为整体上移至字幕带上方避让');
        }
      } else if (wp === 'mv_caption_top'){
        reasons.push('顶部/非歌词区硬字幕 → 与底部歌词带错开，封面避开字幕角，歌词保持显示');
        p.lyricShow = true;
      } else if (wp === 'lowfi' && scene.hasVideo){
        p.ring.on = false; p.bgfx.on = false; p.stageBg = 'solid'; p.lyricMode = 'classic';
        reasons.push('低分辨率片源 → 关闭叠加特效减少压缩噪点干扰，保留封面与居中歌词');
      } else if (baseId === 'ktv_stage'){
        reasons.push('曲目标题偏 K 歌/伴奏向 → 大字歌词主场 + 侧位封面外置');
      } else if (wp === 'gmv'){
        reasons.push('剪辑/混剪节奏向画面 → 小角标封面 + 一侧律动 + 歌词，保留混剪视觉张力');
      }
      if (p.coverShow && p.ring.on === false && baseId !== 'minimal_side' && wp.indexOf('embedded_') !== 0 && wp !== 'lowfi'){
        // 默认微调环长（无额外强制）
      }
      if (baseId === 'mv_clean' && p.lyricMode === 'bottom'){
        reasons.push('MV 本位采用底部单行歌词与角落封面，把画面中心留给原片');
      }
    }

    var autoBranch = !manualP || !!opts.forceAuto;
    if (autoBranch){
      if (!scene.hasVideo) wp = 'audio';
      /* W51：画面丰度主导 —— 画面已足够（none）不套强度；中间态（light）轻量增强；素（full）才走原增强 */
      if (richAction === 'full') applyIntensity(p, S.intensity, wp, scene);
      applyHardSceneVeto(p, wp, scene);   /* 先 intensity 再硬约束否决 */
      /* W26：画面无内嵌唱片/封面/频谱硬元素且非硬字幕避让否决时，主动补音乐律动元素（尊重子项自动与手动锁） */
      var fsW = scene.fs || {};
      var embHard = (fsW.embKind === 'disc' || fsW.embKind === 'square_cover' || fsW.embKind === 'visualizer') && num(fsW.embConf, 0) >= 0.55;
      var noMusicEl = !fsW.embFound || !embHard;
      var hardCapVeto = (wp === 'mv_caption' && fsW.hasSub && num(fsW.subConf, 0) >= 0.62);
      if (richAction === 'full' && noMusicEl && !hardCapVeto && wp !== 'lowfi' && wp !== 'embedded_disc' && wp !== 'embedded_square' && wp !== 'embedded_visualizer'){
        if (S.intensity === 0){
          /* 低档位保持收敛：不主动开启环/背景 */
        } else {
          var hiI = (S.intensity === 2);
          if (partAutoOn('cover') && !isLocked('cover') && !p.coverShow && wp !== 'embedded_person'){
            p.coverShow = true;
            reasons.push('画面无内嵌唱片/封面硬元素 → 自动补入封面主体');
          }
          if (partAutoOn('ring') && !isLocked('ring') && (!p.ring.on || p.ring.style === 'audio_smooth' || num(p.ring.len, 0) < 22)){
            p.ring.on = true;
            p.ring.style = hiI ? 'ncs_neon' : 'mc_ring';
            p.ring.len = hiI ? 32 : 24;
            p.ring.strength = hiI ? 0.72 : 0.52;
            reasons.push('画面缺少内嵌律动 → 自动补入真环绕频谱环（' + (hiI ? '高挡 ncs_neon' : '标准 mc_ring') + '）');
          }
          if (partAutoOn('bgfx') && !isLocked('bgfx') && !p.bgfx.on){
            p.bgfx.on = true;
            p.bgfx.style = hiI ? 'wmp_mystify' : 'wmp_bars_waves';
            p.bgfx.alpha = hiI ? 46 : 32;
            p.bgfx.blend = 'screen';
            reasons.push('画面背景干净 → 自动补入低透明度背景律动氛围');
          }
          if (partAutoOn('bgfx') && !isLocked('bgfx')){
            p.bgfx.alpha = Math.min(64, Math.round(num(p.bgfx.alpha, 32)));
            if (HARD_RING_DUP[p.bgfx.style]) p.bgfx.style = 'wmp_bars_waves';
            p.bgfx.blend = p.bgfx.blend || 'screen';
          }
          if (partAutoOn('bgfx') && !isLocked('bgfx') && !isLocked('stageBg') && p.stageBg === 'solid' && scene.hasVideo) p.stageBg = 'mv';
        }
      } else if (richAction === 'full' && !scene.hasVideo){
        /* 纯音频主场：低档位也保留封面，标准/高档补齐封面与环 */
        if (partAutoOn('cover') && !isLocked('cover')) p.coverShow = true;
        if (S.intensity !== 0 && partAutoOn('ring') && !isLocked('ring') && !p.ring.on){ p.ring.on = true; if (p.ring.style === 'audio_smooth') p.ring.style = 'mc_ring'; }
      }
      if (S.intensity !== 1) reasons.push('自动挡强度：' + (S.intensity === 0 ? '低（收敛）' : '高（丰富）') + '（硬场景约束与手动锁仍优先）');
    }

    /* W51/W50：画面丰度落结论（none=不叠加 / light=轻量增强 / full=原增强）；曲风后置微调只在「决定要增强」时执行，丰度收口在其后（不触碰手动锁与硬场景否决） */
    try{
      if (autoBranch && richAction !== 'none' && gPick && gPick.applied && window.__bmStageGenre && window.__bmStageGenre.tune){
        window.__bmStageGenre.tune(p, gPick, 'post');
      }
      if (autoBranch && richA && window.__bmStageAvoid){
        if (richAction === 'none' && typeof window.__bmStageAvoid.applyEnoughVeto === 'function'){
          window.__bmStageAvoid.applyEnoughVeto(p, richA, { wp: wp });
          reasons.push('画面已足够 → 不叠加环绕/背景/抖动/大字歌词，仅保留角落封面与最小避让');
        } else if (richAction === 'light' && typeof window.__bmStageAvoid.applyLightTrim === 'function'){
          window.__bmStageAvoid.applyLightTrim(p, richA, { hardKtv: !!(richA.hard && richA.hard.ktv) });
          reasons.push('中间态画面 → 轻量增强：弱环绕/关背景/封面收角/不大字（自带歌词时隐藏或上移避让）');
        }
        if (richA.hard && richA.hard.vertical && typeof window.__bmStageAvoid.applyVerticalFit === 'function'){
          window.__bmStageAvoid.applyVerticalFit(p, richA);
          reasons.push('竖屏画面 → 不居中大封面、不用左右错开大字（封面≤0.18）');
        }
      }
      if (autoBranch) S.lastRich = richA;
    }catch(e){}

    // ---- 手动锁保护标记（applySpec 逐维度尊重） ----
    var locked = {
      cover: isLocked('cover') || !partAutoOn('cover'),
      coverFrame: isLocked('coverFrame') || !partAutoOn('cover'),
      ring: isLocked('ring') || !partAutoOn('ring'),
      ringLen: isLocked('ringLen') || !partAutoOn('ring'),
      bgfx: isLocked('bgfx') || !partAutoOn('bgfx'),
      stageBg: isLocked('stageBg') || !partAutoOn('bgfx'),
      lyric: isLocked('lyric') || !partAutoOn('lyric')
    };
    var lockNames = Object.keys(locked).filter(function(k){ return locked[k]; });
    if (lockNames.length) reasons.push('手动锁定项保持不动：' + lockNames.join('、') + '（手动优先于自动）');

    // ---- 歌词字号与字幕避让 ----
    var c = (window.__bmLyrBridge && window.__bmLyrBridge.fx) || {};
    var cfgFs = num(c.fs, 44), cfgNext = num(c.nextFs, Math.round(cfgFs * 0.56));
    var manualFs = !!(S.k2ManualFs || Math.round(cfgFs) !== 44);
    var fsPx, nextFsPx;
    if (manualFs){
      fsPx = clamp(Math.round(cfgFs), 14, 140);
      nextFsPx = clamp(Math.round(cfgNext), 12, 120);
      reasons.push('检测到手动字号设置（fs=' + Math.round(cfgFs) + 'px）→ 保留手动字号覆盖');
    } else {
      var k2Base = clamp(Math.round(Math.max(cfgFs * 1.3, scene.H * 0.055)), 36, 62);
      fsPx = (p.lyricMode === 'ktv2') ? k2Base : clamp(Math.round(cfgFs * num(p.lyricFont && p.lyricFont.scale, 1)), 18, 110);
      nextFsPx = (p.lyricMode === 'ktv2') ? k2Base : clamp(Math.round(Math.max(cfgNext, cfgFs * 0.6) * num(p.lyricFont && p.lyricFont.scale, 1)), 14, 90);
    }

    var defaultBottom = (p.lyricMode === 'bottom') ? Math.max(scene.H * 0.065, 56) : Math.max(scene.H * 0.085, 72);
    var lyrBottomPx = defaultBottom;
    var avoidOn = S.avoidOn;

    if (avoidOn && p.lyricShow && p.lyricMode !== 'right' && scene.hardsubBoxes.length){
      var hObs = scene.hardsubBoxes;
      for (var hi = 0; hi < hObs.length; hi++){
        var hb = hObs[hi];
        if (hb.rect.top < scene.H * 0.45) continue; // 只处理下半屏字幕带
        var pred = predictLyricRect(p.lyricMode, scene.W, scene.H, fsPx, lyrBottomPx, true);
        if (pred && interArea(pred, hb.rect) > 4){
          var need = scene.H - hb.rect.top + 20;
          if (need > lyrBottomPx && need < scene.H * 0.58){
            lyrBottomPx = need;
            avoidReasons.push('底部有原片字幕带 → 歌词整体上移至字幕上方 20px 处，互不重叠');
          } else if (need >= scene.H * 0.58){
            // 字幕带过高：改用底部单行减少高度并尽量抬高，封面让到另一侧
            if (p.lyricMode === 'classic'){ p.lyricMode = 'bottom'; reasons.push('字幕带偏高 → 歌词切为紧凑底部单行并上移避让'); }
            avoidReasons.push('字幕带位置较高，歌词切换紧凑模式避让');
          }
        }
      }
    }

    // W21 高置信自动隐藏歌词的守卫在自动模式下同样尊重（非手动预设时）
    var effLyricShow = p.lyricShow;
    var fsSubE = scene.fs || {};
    if (!locked.lyric && !S.manualPreset && partAutoOn('lyric') && (scene.w21LyricHide || (p.lyricMode !== 'ktv2' && fsSubE.hasSub && num(fsSubE.subConf, 0) >= 0.72 && BOTTOM_ZONES[fsSubE.zone]) || (richA && richA.hasLyrics && num(richA.lyricConf, 0) >= 0.72))) effLyricShow = false;

    // ---- 封面位置/大小自动避让 ----
    var origZone = p.coverPos.zone;
    var avoidInfo = null;
    if (p.coverShow && !locked.cover){
      if (avoidOn){
        var lyrRectForAvoid = predictLyricRect(p.lyricMode, scene.W, scene.H, fsPx, lyrBottomPx, effLyricShow);
        var ch = choosePlacement(p, p.coverSize, scene.obstacles, lyrRectForAvoid, scene.W, scene.H);
        avoidInfo = ch.info;
        avoidInfo.obstacles = scene.obstacles.map(function(o){
          return { type: o.type, label: o.label, rect: { left: r1(o.rect.left), top: r1(o.rect.top), right: r1(o.rect.right), bottom: r1(o.rect.bottom) } };
        });
        p.coverPos.zone = ch.zone; p.coverPos.left = ch.left; p.coverPos.top = ch.top; p.coverSize = ch.size;
        if (ch.zone !== origZone || ch.left !== presetLeftOf(origZone, ch.size, scene.W, scene.H)){
          var lab = '';
          if (scene.embedBoxes.length){
            var eb = scene.embedBoxes[0];
            var exN = ((eb.rect.left + eb.rect.right) / 2) / scene.W, eyN = ((eb.rect.top + eb.rect.bottom) / 2) / scene.H;
            lab = (eb.kind === 'avatar' || eb.kind === 'person' ? '画面人物在' : '画面元素在') + posWord(exN, eyN);
          } else if (scene.hardsubBoxes.length){
            lab = scene.hardsubBoxes[0].label;
          } else if (lyrRectForAvoid){
            lab = '歌词摆放区';
          }
          avoidReasons.unshift(lab ? (lab + '，封面移至' + (ZONE_SIDE_ZH[ch.zone] || ch.zone) + '避让') : ('封面移至' + (ZONE_SIDE_ZH[ch.zone] || ch.zone) + '避让元素'));
          S.stats.avoidAdjusts++;
        } else if (!avoidReasons.length){
          avoidReasons.push('当前封面位置（' + (ZONE_SIDE_ZH[ch.zone] || ch.zone) + '）与画面主元素、字幕区、歌词框均无重叠');
        }
        if (ch.info.shrunk) avoidReasons.push('画面较拥挤，封面尺寸适度收敛至 ' + Math.round(p.coverSize * 100) + '% 宽度以保证零重叠');
      }
    } else if (locked.cover){
      var dc = D15() && D15().cover;
      if (dc) avoidReasons.push('封面已手动锁定（' + (dc.show === false ? '隐藏' : ('位置 ' + Math.round(num(dc.x, 0) * 100) + '%, ' + Math.round(num(dc.y, 0) * 100) + '%')) + '），自动不移动');
    }

    if (!locked.lyric){
      reasons.push('歌词：' + (effLyricShow ? ('显示 · ' + ({ classic: '经典居中', ktv2: '左右错开对称分岔', bottom: '底部单行', right: '右侧分栏' }[p.lyricMode] || p.lyricMode)) : '平滑淡出隐藏'));
    }
    if (manualP){
      // 手动预设也允许在自动开启时保持手动布局不被 W21 覆盖；若手动关掉自动总开关同样保持
    }

    var lyricModeFinal = p.lyricMode;
    var modeLocked = !!(S.modeManual && !manualP);
    if (modeLocked) lyricModeFinal = currentDomLyricMode();

    var spec = {
      presetId: p.id, presetLabel: p.label, mode: manualP ? 'manual-preset' : 'auto', w21Profile: wp,
      cover: { show: !!p.coverShow, style: p.coverStyle || 'plain', left: clamp(num(p.coverPos.left, 0.03), 0, 1), top: clamp(num(p.coverPos.top, 0.1), 0, 1), size: clamp(num(p.coverSize, 0.2), 0.08, 0.6), zone: p.coverPos.zone || 'left_top', locked: locked.cover, styleLocked: locked.coverFrame },
      ring: { on: !!p.ring.on, style: p.ring.style || 'mc_ring', len: clamp(Math.round(num(p.ring.len, 26)), 12, 90), strength: num(p.ring.strength, 0.5), locked: locked.ring, lenLocked: locked.ringLen },
      bgfx: { on: !!p.bgfx.on, style: p.bgfx.style || 'wmp_bars_waves', alpha: clamp(Math.round(num(p.bgfx.alpha, 40)), 10, 100), blend: p.bgfx.blend || 'screen', locked: locked.bgfx },
      stageBg: p.stageBg || 'mv', stageBgLocked: locked.stageBg,
      lyric: { show: !!effLyricShow, mode: lyricModeFinal, scale: num(p.lyricFont && p.lyricFont.scale, 1), fsPx: fsPx, nextFsPx: nextFsPx, lyrBottomPx: lyrBottomPx, fontManual: manualFs, locked: locked.lyric, modeLocked: modeLocked },
      beatAuto: computeBeatAutoSpec(wp, autoBranch ? S.intensity : 1, autoBranch, richAction),
      reasons: reasons, avoidReasons: avoidReasons, avoidInfo: avoidInfo, key: scene.key
    };
    applyRingInlayToSpec(spec, scene, wp);
    overlayManualPartsIntoSpec(spec);
    // 保存最新障碍框供 checkCollision 实时使用（舞台相对像素）
    S.lastObstacles = scene.obstacles.map(function(o){
      return { type: o.type, label: o.label, rect: { left: o.rect.left, top: o.rect.top, right: o.rect.right, bottom: o.rect.bottom } };
    });
    S.lastScene = { key: scene.key, aspect: scene.aspect, hasVideo: scene.hasVideo, fs: scene.fs };
    return spec;
  }
  function presetLeftOf(zone, size, W, H){
    var lt = posToLeftTop(zone, size, W, H);
    return r2(lt.left);
  }

  /* ===================== 定时器生命周期（按子项分桶清理，互不取消其它通道的淡出/收尾） ===================== */
  function addTimer(fn, ms, part){
    part = part || 'meta';
    var h = setTimeout(function(){
      var i = S.timers.indexOf(h);
      if (i >= 0) S.timers.splice(i, 1);
      try{ delete S.timerPart[h]; }catch(e){}
      try{ fn(); }catch(e){ S.stats.errors++; logErr('timer', e); }
    }, Math.max(0, Number(ms) || 0));
    S.timers.push(h);
    try{ S.timerPart[h] = part; }catch(e){}
    return h;
  }
  function stopRingTrack(){
    if (S.trackRaf){ try{ cancelAnimationFrame(S.trackRaf); }catch(e){} }
    S.trackRaf = 0; S.trackActive = false; S.trackUntil = 0;
  }
  function clearPartTimers(part){
    if (!part || part === 'all'){ clearSeqTimers(); return; }
    for (var i = S.timers.length - 1; i >= 0; i--){
      var h = S.timers[i];
      if ((S.timerPart[h] || 'meta') === part){
        try{ clearTimeout(h); }catch(e){}
        S.timers.splice(i, 1);
        try{ delete S.timerPart[h]; }catch(e2){}
        S.stats.coalescedCancel++;
      }
    }
    if (part === 'cover') stopRingTrack();
    if (part === 'lyric'){
      var st = stageEl();
      if (st && st.classList.contains('bm-w24-lyr-swapping')) st.classList.remove('bm-w24-lyr-swapping');
    }
  }
  function clearSeqTimers(){
    S.stats.coalescedCancel += S.timers.length;
    for (var i = 0; i < S.timers.length; i++){ try{ clearTimeout(S.timers[i]); }catch(e){} }
    S.timers = [];
    S.timerPart = {};
    stopRingTrack();
    var st = stageEl();
    if (st && st.classList.contains('bm-w24-lyr-swapping')) st.classList.remove('bm-w24-lyr-swapping');
  }

  /* ===================== 封面几何（transform 在父包装，环心与内沿半径按视觉盒精确跟随） ===================== */
  function coverEls(){
    var st = stageEl(); if (!st) return null;
    var cov = st.querySelector('.fxs-cover');
    var wrap = $('bm16FsCoverWrap') || (cov && cov.parentNode);
    var fw = $('fxCoverWrap') || (cov && (cov.querySelector('.cover-wrap') || cov.firstElementChild));
    return (st && cov) ? { st: st, cov: cov, wrap: wrap, fw: fw } : null;
  }
  function elemVisibleNow(el){
    if (!el || !el.getClientRects) return false;
    try{
      if (!el.getClientRects().length) return false;
      var cs = getComputedStyle(el);
      if (cs.display === 'none' || cs.visibility === 'hidden') return false;
      if (parseFloat(cs.opacity == null ? '1' : cs.opacity) <= 0.05) return false;
      return true;
    }catch(e){ return false; }
  }

  /* 实测可见歌词障碍矩形（舞台相对像素；含注音/译文行；KTV2 只取 KTV2 可见行，非 KTV2 不碰 KTV2 容器） */
  function measuredLyricRectRel(){
    var st = stageEl();
    if (!st) return null;
    var sr = st.getBoundingClientRect();
    if (!sr || !(sr.width > 10)) return null;
    var boxes = [];
    function pushEl(el){
      if (!el || !elemVisibleNow(el)) return;
      var t = '';
      try{ t = (el.textContent || '').trim(); }catch(e){}
      var r = el.getBoundingClientRect();
      if (r.width <= 2 || r.height <= 2) return;
      /* 注音/译文节点若为空文本跳过；容器本身只要有尺寸即可 */
      if (!r.height) return;
      if (el.id !== 'fxStageText' && !t && !el.querySelector) return;
      if ((el.classList.contains('fxs-univ-phon') || el.classList.contains('fxs-univ-tr')) && !t) return;
      boxes.push({ left: r.left - sr.left, top: r.top - sr.top, right: r.right - sr.left, bottom: r.bottom - sr.top });
    }
    var isK2 = st.classList.contains('bm-ktv2-on');
    if (isK2){
      /* W60：#bmKtv2Wrap/#bk2* 已删除，KTV2 可见歌词就是同一组 #fxStageCur / #fxStageNextBlk */
      pushEl($('fxStageCur'));
      pushEl($('fxStageNextBlk'));
    } else {
      var root = $('fxStageText');
      if (!elemVisibleNow(root)) return null;
      var rr = root.getBoundingClientRect();
      boxes.push({ left: rr.left - sr.left, top: rr.top - sr.top, right: rr.right - sr.left, bottom: rr.bottom - sr.top });
      /* 把可见当前句/下句/注音/译文子块并进来，防容器高度未包含绝对定位行 */
      try{
        var subs = root.querySelectorAll('#fxStageCur, #fxStageNextBlk, .fxs-univ-phon, .fxs-univ-tr');
        for (var i = 0; i < subs.length; i++) pushEl(subs[i]);
      }catch(e){}
    }
    if (!boxes.length) return null;
    var L = boxes[0].left, Tp = boxes[0].top, R = boxes[0].right, Bm = boxes[0].bottom;
    for (var j = 1; j < boxes.length; j++){
      L = Math.min(L, boxes[j].left); Tp = Math.min(Tp, boxes[j].top);
      R = Math.max(R, boxes[j].right); Bm = Math.max(Bm, boxes[j].bottom);
    }
    if (R - L <= 2 || Bm - Tp <= 2) return null;
    return { left: L, top: Tp, right: R, bottom: Bm };
  }

  function lyricAvoidBand(W, H){
    var st = stageEl(), sr = st ? st.getBoundingClientRect() : null;
    var sLeft = sr ? sr.left : 0, sTop = sr ? sr.top : 0;
    var topSafe = Math.max(54, Math.round(H * 0.075));
    try{
      var bar = $('fxsArtBar');
      if (bar && elemVisibleNow(bar)){
        var br = bar.getBoundingClientRect();
        if (br.height > 0 && br.top < sTop + 260) topSafe = Math.max(topSafe, Math.round(br.bottom - sTop) + 10);
      }
    }catch(e){}
    var dockH = (st && st.classList.contains('fxs-dock-on')) ? 132 : 84;
    var botLimit = H - dockH;
    if (botLimit < topSafe + 40) botLimit = Math.max(topSafe + 20, H - 30);
    return { W: W, H: H, topSafe: topSafe, botLimit: botLimit, sLeft: sLeft, sTop: sTop };
  }

  /* 共享轻量校正：仅当候选封面矩形与实测可见歌词矩形重叠时做最小位移（水平推开或压入歌词上方安全带），不改尺寸/样式 */
  function avoidLyricRectOnly(candidateRect){
    if (!candidateRect) return null;
    var wIn = candidateRect.width != null ? candidateRect.width : (candidateRect.right - candidateRect.left);
    var hIn = candidateRect.height != null ? candidateRect.height : (candidateRect.bottom - candidateRect.top);
    var c0 = {
      left: num(candidateRect.left, 0), top: num(candidateRect.top, 0),
      right: num(candidateRect.left, 0) + wIn, bottom: num(candidateRect.top, 0) + hIn
    };
    function pack(l, t, rr, bb, ch, ov){
      return { left: r1(l), top: r1(t), right: r1(l + (rr - l)), bottom: r1(t + (bb - t)), width: r1(rr - l), height: r1(bb - t), changed: !!ch, overlap: r1(ov || 0) };
    }
    var lr = measuredLyricRectRel();
    /* 以舞台实际宽高为准（避免候选框超出可视区时算错边界） */
    var st = stageEl(), sr = st ? st.getBoundingClientRect() : null;
    var W = (sr && sr.width > 10) ? sr.width : (window.innerWidth || 1280), H = (sr && sr.height > 10) ? sr.height : (window.innerHeight || 720);
    var band = lyricAvoidBand(W, H);
    if (!lr) return pack(c0.left, c0.top, c0.right, c0.bottom, false, 0);

    var gap = 14;
    var obs = { left: lr.left - gap, top: lr.top - gap, right: lr.right + gap, bottom: lr.bottom + gap };
    var ov0 = interArea(c0, obs);
    if (ov0 <= 4) return pack(c0.left, c0.top, c0.right, c0.bottom, false, 0);

    var w = c0.right - c0.left, h = c0.bottom - c0.top;
    var minX = 8, maxX = Math.max(8, W - 8 - w), minY = band.topSafe, maxY = Math.max(minY, Math.min(band.botLimit - h, H - h - 8));
    var cands = [
      { x: obs.left - w, y: c0.top },   /* 推到歌词左侧 */
      { x: obs.right, y: c0.top },      /* 推到歌词右侧 */
      { x: c0.left, y: obs.top - h },   /* 压入歌词上方安全带（保留水平位置） */
      { x: c0.left, y: obs.bottom },    /* 放歌词下方（空间够时） */
      { x: (W - w) / 2, y: obs.top - h }/* 上方安全带居中兜底（仅当前几个都放不下时靠得分自然落后） */
    ];
    var best = null;
    for (var i = 0; i < cands.length; i++){
      var x = clamp(cands[i].x, minX, maxX), y = clamp(cands[i].y, minY, maxY);
      var rc = { left: x, top: y, right: x + w, bottom: y + h };
      var rov = interArea(rc, obs);
      var dx = x - c0.left, dy = y - c0.top;
      var dist = Math.sqrt(dx * dx + dy * dy);
      /* 重叠惩罚远大于任何位移距离：零重叠候选里选位移最小者；都重叠时选残余重叠最小者 */
      var score = rov * 10000 + dist + (i === 4 ? 12 : 0);
      if (!best || score < best.score) best = { x: x, y: y, score: score, ov: rov };
    }
    var bx = best ? best.x : c0.left, by = best ? best.y : c0.top;
    var moved = Math.abs(bx - c0.left) > 0.05 || Math.abs(by - c0.top) > 0.05;
    var outR = { left: bx, top: by, right: bx + w, bottom: by + h };
    return pack(outR.left, outR.top, outR.right, outR.bottom, moved, interArea(outR, obs));
  }

  function computeCoverTf(st, cov, left, top, size, noAvoid){
    var sr = st.getBoundingClientRect();
    var W = sr.width || window.innerWidth || 1280, H = sr.height || window.innerHeight || 720;
    /* .fxs-cover 固定 left:50%; top:42%; transform:translate(-50%,-50%)：offsetLeft/offsetTop 不含 transform，
       故 (offsetLeft, offsetTop) 恰为自然盒视觉中心在 wrap 局部坐标中的位置 */
    var baseSize = cov.offsetWidth || cov.offsetHeight || 280;
    var baseCx = (typeof cov.offsetLeft === 'number' && isFinite(cov.offsetLeft)) ? cov.offsetLeft : W / 2;
    var baseCy = (typeof cov.offsetTop === 'number' && isFinite(cov.offsetTop)) ? cov.offsetTop : H * 0.42;
    /* W42-A6 修复（老问题，非本轮引入；A4 之前的备份实测同样偏 side/2）：
       本函数原本假设 .fxs-cover 恒为样式表写的 left:50%; top:42%; transform:translate(-50%,-50%)，
       于是把 offsetTop 直接当成「自然盒视觉中心」。但 W2FxFix 用内联 !important 写的是
       top:135px; transform:translateX(-50%)（没有纵向 -50%），内联 !important 压过样式表的 7×ID !important，
       于是 offsetTop 其实是「盒顶」，渲染出来的封面中心恒定比目标 cy 低 side/2 ——
       表现就是拖圆柄缩放时封面一边变大一边向下漂半个边长（用户说的「手感很怪」）。
       这里改为按元素自身计算后的 transform / translate / scale 矩阵求真实自然视觉中心，
       不再依赖那条已被内联覆盖的样式表假设；rotate 非 none 时放弃修正，退回旧行为。 */
    try{
      var ow = cov.offsetWidth || 0, oh = cov.offsetHeight || 0;
      if (ow > 0 && oh > 0 && window.getComputedStyle){
        var ccs = getComputedStyle(cov);
        var rot = String(ccs.rotate || 'none');
        if (rot === 'none' || rot === ''){
          var ma = 1, mb = 0, mc = 0, md = 1, me = 0, mf = 0;
          var mtx = String(ccs.transform || 'none');
          var mm = mtx.match(/matrix\(([^)]*)\)/);
          if (mm){
            var pp = mm[1].split(',');
            if (pp.length >= 6){
              var q0 = parseFloat(pp[0]), q1 = parseFloat(pp[1]), q2 = parseFloat(pp[2]),
                  q3 = parseFloat(pp[3]), q4 = parseFloat(pp[4]), q5 = parseFloat(pp[5]);
              if (isFinite(q0) && isFinite(q1) && isFinite(q2) && isFinite(q3) && isFinite(q4) && isFinite(q5)){
                ma = q0; mb = q1; mc = q2; md = q3; me = q4; mf = q5;
              }
            }
          }
          var sX = 1, sY = 1, tX = 0, tY = 0;
          var scv = String(ccs.scale || 'none');
          if (scv && scv !== 'none'){
            var sp = scv.split(' ');
            var s0 = parseFloat(sp[0]);
            if (isFinite(s0) && Math.abs(s0) > 0.01){
              sX = s0;
              var s1 = sp.length > 1 ? parseFloat(sp[1]) : s0;
              sY = (isFinite(s1) && Math.abs(s1) > 0.01) ? s1 : s0;
            }
          }
          var trv = String(ccs.translate || 'none');
          if (trv && trv !== 'none'){
            var tp = trv.split(' ');
            var t0 = parseFloat(tp[0]);
            if (isFinite(t0)) tX = t0;
            if (tp.length > 1){ var t1 = parseFloat(tp[1]); if (isFinite(t1)) tY = t1; }
          }
          var natCx = cov.offsetLeft + ow / 2, natCy = cov.offsetTop + oh / 2;
          var nCx = ma * natCx + mc * natCy + me;
          var nCy = mb * natCx + md * natCy + mf;
          baseCx = sX * nCx + tX;
          baseCy = sY * nCy + tY;
          baseSize = baseSize * Math.abs(ma) * Math.abs(sX);
        }
      }
    }catch(_bc){}
    var side = coverSidePx(size, W, H);
    var cx = clamp(left * W + side / 2, side / 2, W - side / 2);
    var cy = clamp(top * H + side / 2, side / 2, H - side / 2);
    /* 软避让仅限自动未锁场景；手动锁、镶嵌同心、拖拽中一律不推走封面 */
    var dCovM = D15() && D15().cover;
    var manualLockM = !!(dCovM && dCovM.on);
    if (!noAvoid && !S.inlayActive && !manualLockM && !S.draggingCover && !(S.drag && S.drag.active) && S.avoidOn !== false){
      var adj = avoidLyricRectOnly({ left: cx - side / 2, top: cy - side / 2, right: cx + side / 2, bottom: cy + side / 2 });
      if (adj && adj.changed){ cx = (adj.left + adj.right) / 2; cy = (adj.top + adj.bottom) / 2; }
    }
    setVarIf(st, '--bm-fx-ox', r1(cx) + 'px');
    setVarIf(st, '--bm-fx-oy', r1(cy) + 'px');
    return {
      ox: r1(baseCx), oy: r1(baseCy),
      tx: r1(cx - baseCx), ty: r1(cy - baseCy), sc: Math.round((side / Math.max(1, baseSize)) * 10000) / 10000,
      side: r1(side), cx: r1(cx), cy: r1(cy), baseSize: r1(baseSize),
      targetRect: { left: r1(cx - side / 2), top: r1(cy - side / 2), right: r1(cx + side / 2), bottom: r1(cy + side / 2) }
    };
  }
  function writeCoverTf(cov, tf){
    var st = cov.closest ? cov.closest('#fxStage') : stageEl();
    if (!st) return;
    setVarIf(st, '--w24-cv-ox', tf.ox + 'px');
    setVarIf(st, '--w24-cv-oy', tf.oy + 'px');
    setVarIf(st, '--w24-cv-tx', tf.tx + 'px');
    setVarIf(st, '--w24-cv-ty', tf.ty + 'px');
    setVarIf(st, '--w24-cv-sc', String(tf.sc));
  }

  function syncRingNow(){
    /* W25：#fxCanvas 不再做 CSS scale，环几何由 drawStageFx 每帧按封面视觉盒计算，无需追环心 rAF 或写 --w24-ring-k */
    var st = stageEl();
    if (st) setVarIf(st, '--w24-ring-k', '1');
  }
  function startRingTrack(id, msTotal){
    stopRingTrack();
    syncRingNow();
  }

  function applyRingLenDom(len){
    if (len == null) return;
    len = Math.round(clamp(len, 12, 90));
    try{
      var r = document.querySelector('#layerPanelMount [data-lrng="ringLen"][data-lscope="fx"]') || document.querySelector('[data-lrng="ringLen"][data-lscope="fx"]');
      if (r && Number(r.value) !== len){ r.value = String(len); fire(r, 'input'); }
    }catch(e){ logErr('ringLen', e); }
  }
  function applyRingOnNow(style, len, lenLocked){
    style = String(style || 'mc_ring');
    if (style === 'off') style = 'mc_ring';
    var sel = $('fxStageArtSel');
    if (!sel) return;
    if (!hasOpt(sel, style)) style = hasOpt(sel, 'mc_ring') ? 'mc_ring' : (sel.options[0] ? sel.options[0].value : style);
    try{
      sel.value = style;
      fire(sel, 'change');
      var s2 = $('selStageArt'); if (s2 && s2.value !== style) s2.value = style;
    }catch(e){ logErr('ringOnNow', e); }
    if (!lenLocked) applyRingLenDom(len);
    try{ syncRingNow(); }catch(e){}
  }
  function commitRingOff(id){
    if (id !== S.seq.ring) return;
    var st = stageEl(); if (!st) return;
    var t = S.target && S.target.ring;
    if (!t || t.locked || t.on !== false) return;
    S.internal = true;
    try{
      withSilentToast(function(){
        var sel = $('fxStageArtSel');
        if (sel && sel.value !== 'off'){ sel.value = 'off'; fire(sel, 'change'); }
        var s2 = $('selStageArt'); if (s2 && s2.value !== 'off') s2.value = 'off';
      });
      // 同一同步帧内由「淡出态」换成「关闭保持态」：两者 opacity 均为 0，无缝衔接
      st.classList.remove('bm-w24-ring-fading', 'bm-w24-ring-prime', 'bm-w24-ring-dip');
      st.classList.add('bm-w24-ring-off');
      S.ringState = 'off';
    }finally{ S.internal = false; }
  }

  function applyRingTransition(r, id, dB){
    var addT = function(fn, ms){ return addTimer(fn, ms, 'ring'); };
    var st = stageEl(); if (!st) return;
    if (r.locked){
      // 手动锁：清掉 W24 自己的透明度托管类，让手动状态直接呈现
      st.classList.remove('bm-w24-ring-off', 'bm-w24-ring-prime', 'bm-w24-ring-fading', 'bm-w24-ring-dip');
      S.ringState = ringOnDom() ? 'on' : 'off';
      return;
    }
    if (r.on === false){
      if (st.classList.contains('bm-w24-ring-off')){
        st.classList.remove('bm-w24-ring-fading', 'bm-w24-ring-prime', 'bm-w24-ring-dip');
        if (ringOnDom()) addT(function(){ commitRingOff(id); }, 20);
        S.ringState = 'off';
        return;
      }
      if (st.classList.contains('bm-w24-ring-prime') || st.classList.contains('bm-w24-ring-dip')){
        // 尚在透明预备态 → 直接落入不可见的 off 保持态，不闪出
        st.classList.remove('bm-w24-ring-prime', 'bm-w24-ring-dip', 'bm-w24-ring-fading');
        st.classList.add('bm-w24-ring-off');
        addT(function(){ commitRingOff(id); }, 30);
        S.ringState = 'off';
        return;
      }
      if (!st.classList.contains('bm-w24-ring-fading')){
        // 开始淡出：保留 fxLayers.ringOn=true 让渲染循环继续画，避免清屏闪没
        st.classList.add('bm-w24-ring-fading');
        S.stats.ringFadeOut++;
      }
      S.ringState = 'fading';
      // 连续切歌时旧 off 定时器已被 clearSeqTimers 取消，这里只按最新 transitionId 重新排一个
      addT(function(){ commitRingOff(id); }, Math.max(20, dB));
      return;
    }

    // r.on === true
    var fading = st.classList.contains('bm-w24-ring-fading');
    var offOrPrime = st.classList.contains('bm-w24-ring-off') || st.classList.contains('bm-w24-ring-prime');
    var curStyle = ringStyleDom();
    var wantStyle = r.style || curStyle || 'mc_ring';
    if (wantStyle === 'off') wantStyle = 'mc_ring';

    if (fading){
      // 淡出中途撤销：opacity 从当前插值平滑回升，绝不回跳 0 或闪 1
      S.stats.ringReversal++;
      st.classList.remove('bm-w24-ring-fading');
      S.ringState = 'on';
      if (!ringOnDom()){
        // 极端情况下 ringOn 已被外部关掉 → 走先画后显
        st.classList.add('bm-w24-ring-prime');
        st.classList.remove('bm-w24-ring-off');
        S.internal = true; try{ withSilentToast(function(){ applyRingOnNow(wantStyle, r.len, r.lenLocked); }); }finally{ S.internal = false; }
        addT(function(){
          if (id !== S.seq.ring) return;
          st.classList.remove('bm-w24-ring-prime');
        }, Math.max(30, dB * 0.25));
        return;
      }
      if (wantStyle !== curStyle){
        // 同时换款式：用 0.2 柔暗交叉过渡（连续 opacity，不清可见画布）
        st.classList.add('bm-w24-ring-dip');
        var dipMs = dB === 0 ? 0 : Math.max(50, Math.round(dB * 0.45));
        addT(function(){
          if (id !== S.seq.ring) return;
          S.internal = true; try{ withSilentToast(function(){ applyRingOnNow(wantStyle, r.len, r.lenLocked); }); }finally{ S.internal = false; }
          st.classList.remove('bm-w24-ring-dip');
          syncRingNow();
        }, dipMs);
      } else if (!r.lenLocked){
        S.internal = true; try{ withSilentToast(function(){ applyRingLenDom(r.len); }); }finally{ S.internal = false; }
      }
      return;
    }

    if (offOrPrime || !ringOnDom()){
      // 关闭态 → 开启：先不透明锁定 opacity:0，写好款式并让它画出首帧，再淡入
      st.classList.add('bm-w24-ring-prime');
      st.classList.remove('bm-w24-ring-off', 'bm-w24-ring-fading', 'bm-w24-ring-dip');
      S.internal = true; try{ withSilentToast(function(){ applyRingOnNow(wantStyle, r.len, r.lenLocked); }); }finally{ S.internal = false; }
      S.ringState = 'prime';
      var primeMs = dB === 0 ? 0 : Math.max(45, Math.min(80, Math.round(dB * 0.25)));
      addT(function(){
        if (id !== S.seq.ring) return;
        var rr = S.target && S.target.ring;
        if (!rr || rr.locked || rr.on !== true) return;
        syncRingNow();
        st.classList.remove('bm-w24-ring-prime');
        S.ringState = 'on';
        S.stats.ringPrimeIn++;
      }, primeMs);
      return;
    }

    // 已开启可见态
    st.classList.remove('bm-w24-ring-off', 'bm-w24-ring-prime');
    S.ringState = 'on';
    if (wantStyle !== curStyle || st.classList.contains('bm-w24-ring-dip')){
      if (!st.classList.contains('bm-w24-ring-dip')){ st.classList.add('bm-w24-ring-dip'); S.stats.ringDip++; }
      var dipMs2 = dB === 0 ? 0 : Math.max(50, Math.round(dB * 0.45));
      addT(function(){
        if (id !== S.seq.ring) return;
        S.internal = true; try{ withSilentToast(function(){ applyRingOnNow(wantStyle, r.len, r.lenLocked); }); }finally{ S.internal = false; }
        st.classList.remove('bm-w24-ring-dip');
        S.ringState = 'on';
        syncRingNow();
      }, dipMs2);
    } else if (!r.lenLocked){
      S.internal = true; try{ withSilentToast(function(){ applyRingLenDom(r.len); }); }finally{ S.internal = false; }
    }
  }

  /* ===================== 背景特效平滑切换（与环绕同一套淡出停画 / 先画淡入范式） ===================== */
  function bgToggleEl(){
    return document.querySelector('#layerPanelMount .lyr-tgl[data-lkey="bgFxOn"][data-lscope="fx"]') ||
           $('lton_fx_bgfx') ||
           document.querySelector('#fxsArtBar [data-fxtg="bgFxOn"]');
  }
  function setBgToggle(on){
    on = !!on;
    var cur = bgOnDom();
    if (cur === on) return;
    var tg = bgToggleEl();
    if (tg){ try{ tg.click(); }catch(e){ logErr('bgToggle', e); } }
    _lyCache.at = 0;
    if (bgOnDom() !== on){
      /* 兜底：只写 fx 域图层，绝不写 bm_layers_main 污染首页背景 */
      try{
        var l = layersFx(); l.bgFxOn = on;
        try{ if (typeof fxLayers !== 'undefined' && fxLayers) fxLayers.bgFxOn = on; }catch(_e1){}
        localStorage.setItem('bm_layers_fx', JSON.stringify(l));
        try{ if (typeof applyFxLayers === 'function') applyFxLayers(); }catch(_e2){}
      }catch(e){}
    }
  }
  function applyBgStyleAlphaDom(style, alpha, blend){
    // 注意：主程序 fxBgArtSel change 会把 bgFxOn 置 true，因此只在开启态调用
    var sel = $('fxBgArtSel');
    if (sel && style){
      var v = style;
      if (!hasOpt(sel, v)) v = hasOpt(sel, 'wmp_bars_waves') ? 'wmp_bars_waves' : sel.value;
      if (sel.value !== v){ sel.value = v; fire(sel, 'change'); }
    }
    if (alpha != null){
      var r = document.querySelector('#layerPanelMount [data-lrng="bgFxAlpha"][data-lscope="fx"]') || document.querySelector('[data-lrng="bgFxAlpha"][data-lscope="fx"]');
      if (r && Number(r.value) !== Math.round(alpha)){ r.value = String(Math.round(alpha)); fire(r, 'input'); }
    }
    if (blend){
      var b = document.querySelector('#layerPanelMount [data-lsel="bgBlend"][data-lscope="fx"]') || document.querySelector('[data-lsel="bgBlend"][data-lscope="fx"]');
      if (b && b.value !== blend){ b.value = blend; fire(b, 'change'); }
    }
    _lyCache.at = 0;
  }
  function commitBgOff(id){
    if (id !== S.seq.bgfx) return;
    var st = stageEl(); if (!st) return;
    var t = S.target && S.target.bgfx;
    if (!t || t.locked || t.on !== false) return;
    S.internal = true;
    try{
      withSilentToast(function(){ setBgToggle(false); });
      st.classList.remove('bm-w24-bg-fading', 'bm-w24-bg-prime');
      st.classList.add('bm-w24-bg-off');
      S.bgState = 'off';
    }finally{ S.internal = false; }
  }
  function applyBgTransition(b, id, dB){
    var addT = function(fn, ms){ return addTimer(fn, ms, 'bgfx'); };
    var st = stageEl(); if (!st) return;
    if (b.locked){
      st.classList.remove('bm-w24-bg-off', 'bm-w24-bg-prime', 'bm-w24-bg-fading');
      S.bgState = bgOnDom() ? 'on' : 'off';
      return;
    }
    if (b.on === false){
      if (st.classList.contains('bm-w24-bg-off')){
        st.classList.remove('bm-w24-bg-fading', 'bm-w24-bg-prime');
        if (bgOnDom()) addT(function(){ commitBgOff(id); }, 20);
        S.bgState = 'off';
        return;
      }
      if (st.classList.contains('bm-w24-bg-prime')){
        st.classList.remove('bm-w24-bg-prime', 'bm-w24-bg-fading');
        st.classList.add('bm-w24-bg-off');
        addT(function(){ commitBgOff(id); }, 30);
        S.bgState = 'off';
        return;
      }
      if (!st.classList.contains('bm-w24-bg-fading')){
        st.classList.add('bm-w24-bg-fading');
        S.stats.bgFadeOut++;
      }
      S.bgState = 'fading';
      addT(function(){ commitBgOff(id); }, Math.max(20, dB));
      return;
    }

    // b.on === true
    var fading = st.classList.contains('bm-w24-bg-fading');
    var offOrPrime = st.classList.contains('bm-w24-bg-off') || st.classList.contains('bm-w24-bg-prime');
    if (fading){
      // 淡出中反转：保持 bgFxOn 仍为 true，移除淡出类即平滑回升
      st.classList.remove('bm-w24-bg-fading');
      S.bgState = 'on';
      S.internal = true;
      try{ withSilentToast(function(){ applyBgStyleAlphaDom(b.style, b.alpha, b.blend); setBgToggle(true); }); }finally{ S.internal = false; }
      return;
    }
    if (offOrPrime || !bgOnDom()){
      st.classList.add('bm-w24-bg-prime');
      st.classList.remove('bm-w24-bg-off', 'bm-w24-bg-fading');
      S.bgState = 'prime';
      S.internal = true;
      try{
        withSilentToast(function(){
          applyBgStyleAlphaDom(b.style, b.alpha, b.blend); // 会把 bgFxOn 打开并开始绘制
          setBgToggle(true);
          applyBgStyleAlphaDom(b.style, b.alpha, b.blend);
        });
      }finally{ S.internal = false; }
      var primeMs = dB === 0 ? 0 : Math.max(45, Math.min(80, Math.round(dB * 0.25)));
      addT(function(){
        if (id !== S.seq.bgfx) return;
        var bb = S.target && S.target.bgfx;
        if (!bb || bb.locked || bb.on !== true) return;
        st.classList.remove('bm-w24-bg-prime');
        S.bgState = 'on';
        S.stats.bgPrimeIn++;
      }, primeMs);
      return;
    }
    // 已开启：主程序换 bg 款不清画布，下一帧直接新图案，无闪屏；alpha/style 平滑更新
    st.classList.remove('bm-w24-bg-off', 'bm-w24-bg-prime');
    S.bgState = 'on';
    S.internal = true;
    try{ withSilentToast(function(){ applyBgStyleAlphaDom(b.style, b.alpha, b.blend); }); }finally{ S.internal = false; }
  }

  /* ===================== 左右错开 KTV2：自适应字号/错位间距/居中对称测量 ===================== */
  function fitK2(force){
    var st = stageEl();
    if (!st || !st.classList.contains('bm-ktv2-on') || S.k2FixEnabled === false) return null;
    toggleCls(st, 'bm-w24-k2fix', true);
    var rA = $('fxStageCur'), rB = $('fxStageNextBlk');   /* W61：KTV2 标准实例节点 */
    if (!rA || !rB) return null;
    var sr = st.getBoundingClientRect();
    var W = sr.width || st.clientWidth || 1280, H = sr.height || st.clientHeight || 720;
    var c = (window.__bmLyrBridge && window.__bmLyrBridge.fx) || {};
    var manualFs = !!(S.k2ManualFs || Math.round(num(c.fs, 44)) !== 44);
    var manualNext = false;
    try{
      if (window.__bmW19LyricAnim && window.__bmW19LyricAnim.ktv2) manualNext = !!window.__bmW19LyricAnim.ktv2.manual();
      else manualNext = (localStorage.getItem('bm_w19_k2_next_manual') === '1');
    }catch(e){}

    var scaleK = 1;
    if (!manualFs && S.target && S.target.lyric && S.target.lyric.mode === 'ktv2' && !S.target.lyric.fontManual) scaleK = num(S.target.lyric.scale, 1);
    var fsA = manualFs ? clamp(Math.round(num(c.fs, 44)), 20, 120) : clamp(Math.round(Math.max(num(c.fs, 44) * 1.3, H * 0.055) * scaleK), 36, 64);
    var fsB = manualNext ? clamp(Math.round(num(c.nextFs, 24)), 18, 120) : fsA;
    var minFs = manualFs ? 20 : 30;

    var twA = rA.querySelector('.fxs-univ-textwrap'), twB = rB.querySelector('.fxs-univ-textwrap');
    var tit = $('fxStageTitle');
    st.classList.add('bm-w24-k2-measuring');
    var dispB = true, hA = 0, hB = 0, titH = 0, wrapH = 0, totalH = 0, textTop = 0, topMin = 60, botLimit = H - 100;
    for (var it = 0; it < 9; it++){
      setVarIf(st, '--w24-k2-fs-a', fsA + 'px');
      setVarIf(st, '--w24-k2-fs-b', fsB + 'px');
      dispB = getComputedStyle(rB).display !== 'none';
      hA = rA.offsetHeight || Math.round(fsA * 1.24);
      hB = dispB ? (rB.offsetHeight || Math.round(fsB * 1.24)) : 0;
      var gap = Math.max(20, Math.round(Math.max(fsA, fsB) * 0.36));
      var bTop = dispB ? (hA + gap) : 0;
      wrapH = dispB ? (hA + gap + hB) : hA;
      setVarIf(st, '--w24-k2-b-top', bTop + 'px');
      setVarIf(st, '--w24-k2-wrap-h', wrapH + 'px');

      var titVis = false;
      try{ titVis = !!(tit && tit.textContent && tit.textContent.trim() && getComputedStyle(tit).display !== 'none'); }catch(e){}
      titH = titVis ? (tit.getBoundingClientRect().height + 10) : 0;
      totalH = titH + wrapH;
      topMin = Math.max(58, Math.round(H * 0.085));
      var dockH = st.classList.contains('fxs-dock-on') ? 134 : 84;
      botLimit = H - dockH - 14;

      textTop = Math.round(H * 0.64 - totalH / 2);
      textTop = clamp(textTop, topMin, Math.max(topMin, botLimit - totalH));

      // 若与封面目标框重叠：优先向下让；空间不够则缩字号
      var covPushOk = true;
      if (S.avoidOn && !st.classList.contains('bm-w24-cover-hidden')){
        var cT = S.coverTargetRect || null;
        if (cT){
          var tBlock = { left: 0.04 * W, top: textTop + titH, right: 0.96 * W, bottom: textTop + totalH };
          if (interArea(tBlock, cT) > 0){
            var wantTop = Math.round(cT.bottom + 16 - titH);
            if (wantTop + totalH <= botLimit){ textTop = wantTop; covPushOk = true; }
            else { covPushOk = false; }
          }
        }
      }
      var tooTall = totalH > (botLimit - topMin + 2);
      var tooManyLines = (hA > fsA * 2.85) || (dispB && hB > fsB * 2.85);
      if ((tooTall || tooManyLines || !covPushOk) && fsA > minFs){
        fsA = Math.max(minFs, fsA - 3);
        if (manualNext) fsB = Math.max(18, fsB - 3); else fsB = fsA;
        continue;
      }
      break;
    }
    setVarIf(st, '--w24-k2-text-top', textTop + 'px');

    var ra = rA.getBoundingClientRect(), rb = rB.getBoundingClientRect();
    var stageCx = sr.left + sr.width / 2;
    var cAx = ra.left + ra.width / 2, cBx = rb.left + rb.width / 2;
    var twaR = twA ? twA.getBoundingClientRect() : ra, twbR = twB ? twB.getBoundingClientRect() : rb;
    var twCxA = twaR.left + twaR.width / 2, twCxB = twbR.left + twbR.width / 2;
    var offA = cAx - stageCx, offB = cBx - stageCx;
    var absA = Math.abs(offA), absB = Math.abs(offB);
    var symRatio = (dispB && Math.max(absA, absB) > 1) ? Math.abs(absA - absB) / Math.max(absA, absB) : 0;
    var overlapArea = dispB ? interArea({ left: ra.left, top: ra.top, right: ra.right, bottom: ra.bottom }, { left: rb.left, top: rb.top, right: rb.right, bottom: rb.bottom }) : 0;
    var vertGap = dispB ? (rb.top - ra.bottom) : null;
    var cfsA = parseFloat(getComputedStyle(rA).fontSize) || fsA, cfsB = parseFloat(getComputedStyle(rB).fontSize) || fsB;
    st.classList.remove('bm-w24-k2-measuring');
    var inVp = ra.left >= sr.left - 1 && ra.right <= sr.right + 1 && ra.top >= sr.top - 1 && ra.bottom <= sr.bottom + 1 &&
      (!dispB || (rb.left >= sr.left - 1 && rb.right <= sr.right + 1 && rb.top >= sr.top - 1 && rb.bottom <= sr.bottom + 1));
    var twInVp = twaR.left >= sr.left - 1 && twaR.right <= sr.right + 1 && (!dispB || (twbR.left >= sr.left - 1 && twbR.right <= sr.right + 1 && twbR.bottom <= sr.bottom + 1));

    S.k2FsA = cfsA; S.k2FsB = cfsB;
    S.k2Metrics = {
      active: true,
      rowA: { cx: r1(cAx), cy: r1(ra.top + ra.height / 2), left: r1(ra.left), top: r1(ra.top), right: r1(ra.right), bottom: r1(ra.bottom), w: r1(ra.width), h: r1(ra.height) },
      rowB: { cx: r1(cBx), cy: r1(rb.top + rb.height / 2), left: r1(rb.left), top: r1(rb.top), right: r1(rb.right), bottom: r1(rb.bottom), w: r1(rb.width), h: r1(rb.height) },
      twCenterA: r1(twCxA), twCenterB: r1(twCxB), twWidthA: r1(twaR.width), twWidthB: r1(twbR.width),
      stageCx: r1(stageCx),
      offA: r1(offA), offB: r1(offB), symDiffRatio: r2(symRatio * 100) / 100,
      vertGap: vertGap == null ? null : r1(vertGap), overlapArea: r1(overlapArea),
      fsA: r1(cfsA), fsB: r1(cfsB), cfgFs: num(c.fs, 44), cfgNextFs: num(c.nextFs, 24),
      manualFs: manualFs, manualNext: manualNext, dispB: dispB, inViewport: inVp, twInViewport: twInVp
    };
    return S.k2Metrics;
  }

  function k2GuardTick(){
    try{
      var st = stageEl(); if (!st) return;
      if (S.k2FixEnabled === false){ toggleCls(st, 'bm-w24-k2fix', false); return; }
      var on = st.classList.contains('bm-ktv2-on');
      toggleCls(st, 'bm-w24-k2fix', on);
      if (!on) return;
      var rA = $('fxStageCur'), rB = $('fxStageNextBlk');   /* W61：KTV2 标准实例节点 */
      var c = (window.__bmLyrBridge && window.__bmLyrBridge.fx) || {};
      var sig = (rA ? rA.textContent : '') + '|' + (rB ? rB.textContent : '') + '|' + (rB ? rB.style.display : '') + '|' + num(c.fs, 44) + '|' + st.clientWidth + 'x' + st.clientHeight + '|' + (st.classList.contains('fxs-dock-on') ? 'd' : '');
      if (sig !== S._k2Sig || !S.k2Metrics){ S._k2Sig = sig; fitK2(false); }
    }catch(e){}
  }

  /* ===================== 歌词模式 / 显隐 / 字号过渡 ===================== */
  function syncLyricModeClasses(m){
    var st = stageEl(); if (!st) return;
    st.classList.remove('bm-w24-lyr-classic', 'bm-w24-lyr-bottom', 'bm-w24-lyr-right');
    if (m === 'classic' || m === 'bottom' || m === 'right') st.classList.add('bm-w24-lyr-' + m);
    toggleCls(st, 'bm-w24-k2fix', m === 'ktv2' && st.classList.contains('bm-ktv2-on') && S.k2FixEnabled !== false);
  }
  function doModeDom(m){
    S.internal = true;
    try{
      withSilentToast(function(){
        if (window.__bmKtv2 && typeof window.__bmKtv2.setMode === 'function'){
          window.__bmKtv2.setMode(m === 'ktv2' ? 'ktv2' : 'classic');
        } else {
          var B = window.__bmLyrBridge, c = B && B.fx;
          if (c){ c.layoutMode = m === 'ktv2' ? 'ktv2' : 'classic'; if (B.LS && B.LS.set) B.LS.set('fx_lyr_cfg', c); }
          try{ localStorage.setItem('bm_ktv2_explicit', m === 'ktv2' ? '1' : '0'); }catch(e){}
          if (window.BmLyricCore && BmLyricCore.kick) BmLyricCore.kick(true);
        }
      });
    }catch(e){ logErr('doModeDom', e); }finally{ S.internal = false; }
    syncLyricModeClasses(m);
    S.lyrModeApplied = m;
    if (m === 'ktv2'){
      S._k2Sig = '';
      fitK2(true);
      // 再排一次轻量校准（文字渲染/注音高度落定后）
      S.k2ReflowPending = true;
    } else {
      S.k2Metrics = null;
      try{ if (window.BmLyricCore && BmLyricCore.kick) BmLyricCore.kick(true); }catch(e){}
    }
  }

  function applyLyricTransition(ly, id, dB){
    var addT = function(fn, ms){ return addTimer(fn, ms, 'lyric'); };
    var st = stageEl(); if (!st) return;
    var m = ly.mode || 'classic';
    // 字号与位置变量（非 KTV2 或字号覆盖用）
    setVarIf(st, '--w24-lyr-fs', Math.round(ly.fsPx || 46) + 'px');
    setVarIf(st, '--w24-lyr-next-fs', Math.round(ly.nextFsPx || 28) + 'px');
    setVarIf(st, '--w24-lyr-bottom', Math.round(ly.lyrBottomPx || 76) + 'px');

    // 显隐：手动锁/非自动子项绝不碰 fxs-lyrics-off；自动分支统一经 __bmLyricScope.set('fs') 单一事实源驱动
    if (isLocked('lyric') || !partAutoOn('lyric') || ly.locked){
      st.classList.remove('bm-w24-lyric-on', 'bm-w24-lyric-off');
      S.lyrShownApplied = null;
    } else {
      var fsWant = !!ly.show;
      var scopeApi = null;
      try{ scopeApi = window.__bmLyricScope; }catch(e){}
      if (scopeApi && typeof scopeApi.set === 'function'){
        try{
          var curFsOn = scopeApi.get('fs') !== false;
          if (curFsOn !== fsWant) scopeApi.set('fs', fsWant, { src: 'w24-auto', quiet: true });
        }catch(e){ logErr('lyricScopeSet', e); }
        st.classList.remove('bm-w24-lyric-on', 'bm-w24-lyric-off');
        try{ st.classList.toggle('fxs-lyrics-off', !fsWant); }catch(e){}
        /* W61：旧 #bmKtv2Wrap 第二实例已删除，全屏歌词显隐只走 #fxStage.fxs-lyrics-off（stageClassicView 节点） */
      } else {
        toggleCls(st, 'bm-w24-lyric-on', fsWant);
        toggleCls(st, 'bm-w24-lyric-off', !fsWant);
      }
      S.lyrShownApplied = fsWant;
      if (S15()) S15().lyricHide = !fsWant;
    }

    var domMode = currentDomLyricMode();
    var needSwap = (S.lyrModeApplied !== m) || (domMode !== m && (m === 'ktv2' || S.lyrModeApplied !== m));
    if (!needSwap){
      syncLyricModeClasses(m);
      if (m === 'ktv2'){ fitK2(false); }
      if (S.k2ReflowPending){ S.k2ReflowPending = false; addT(function(){ if (m === 'ktv2') fitK2(false); }, 90); }
      return;
    }

    S.stats.modeSwaps++;
    if (dB <= 0 || !ly.show){
      doModeDom(m);
      if (m === 'ktv2') addT(function(){ if (id === S.seq.lyric && S.lyrModeApplied === 'ktv2') fitK2(false); }, 80);
      return;
    }
    // 平滑交叉过渡：先淡至 0.18（110ms 内），再切换内部 DOM 版式，再淡回 1
    toggleCls(st, 'bm-w24-lyr-swapping', true);
    var swapMs = Math.max(40, Math.min(110, Math.round(dB * 0.45)));
    addT(function(){
      if (id !== S.seq.lyric) return;
      doModeDom(m);
      // 同一帧去掉 swapping：opacity 从 0.18 平滑过渡回目标值（bm-w24-lyric-on 的 1 或隐藏 0）
      st.classList.remove('bm-w24-lyr-swapping');
      if (m === 'ktv2') addT(function(){ if (id === S.seq.lyric && S.lyrModeApplied === 'ktv2') fitK2(false); }, 70);
    }, swapMs);
  }

  /* ===================== 封面应用（含手动锁 D.cover 同步） ===================== */
  function syncCoverTfExact(){
    var st = stageEl(), els = coverEls();
    if (!st || !els || !S.coverTargetSpec) return;
    var s = S.coverTargetSpec;
    var tf = computeCoverTf(st, els.cov, s.left, s.top, s.size, !!s.inlay);
    writeCoverTf(els.cov, tf);
    S._lastCoverTf = tf;
    S.coverTargetRect = tf.targetRect;
  }

  function syncCoverFromD(st, cov, animateTrack, noAvoid){
    var d = D15() && D15().cover;
    if (!d || !st || !cov) return false;
    var left = clamp(num(d.x, 0.03), 0, 1), top = clamp(num(d.y, 0.72), 0, 1), size = clamp(num(d.size, 0.24), 0.08, 0.75);
    var tf = computeCoverTf(st, cov, left, top, size, noAvoid !== false);
    writeCoverTf(cov, tf);
    toggleCls(st, 'bm-w24-cover-hidden', d.show === false);
    if (S.inlayActive && d.on) clearInlayState(st, true);
    S.coverTargetRect = tf.targetRect;
    var sr = st.getBoundingClientRect(), W = sr.width || window.innerWidth || 1280, H = sr.height || window.innerHeight || 720;
    S.coverTargetSpec = { left: tf.targetRect.left / W, top: tf.targetRect.top / H, size: size, show: d.show !== false };
    if (animateTrack) startRingTrack(S.seq.cover, durMs(true) + 60);
    else syncRingNow();
    return true;
  }

  function applyCoverTransition(c, id, dB){
    var addT = function(fn, ms){ return addTimer(fn, ms, 'cover'); };
    var st = stageEl(), els = coverEls();
    if (!st || !els) return;
    st.classList.add('bm-w24-cv-own');
    var cov = els.cov;

    if (c.locked){
      // 封面手动锁定：把手动 D.cover 映射到统一 transform 层，手动移动同样平滑且环心跟随
      if (S.inlayActive) clearInlayState(st, true);
      syncCoverFromD(st, cov, true);
      return;
    }
    if (c.inlay && partAutoOn('cover') && !(D15() && D15().cover && D15().cover.on)){
      if (!S.inlayActive) S.inlayPrevCover = S.lastNonInlayCover ? clone(S.lastNonInlayCover) : { show: true, style: 'plain', left: 0.04, top: 0.12, size: 0.22 };
      S.inlayActive = true;
    } else {
      if (S.inlayActive || st.classList.contains('bm-w26-inlay') || st.classList.contains('bm-w26-inlay-sq')) clearInlayState(st, false);
      c.inlay = false; c.inlayKind = '';
      S.lastNonInlayCover = clone(c);
    }

    // 1) 封面样式（plain / vinyl / cd）：用既有 select change 管线（isTrusted=false 不写手动锁）
    S.internal = true;
    try{
      withSilentToast(function(){
        var style = c.style || 'plain';
        if (!c.styleLocked){
          var sel = $('fxStageCoverSel') || $('selFxCoverMode');
          if (sel){
            var cur = String(sel.value || 'mv');
            var wantSel = c.show ? style : (cur === 'mv' ? cur : style);
            if (c.show || cur !== 'mv'){
              if (wantSel !== 'mv' && cur !== wantSel){
                sel.value = wantSel;
                fire(sel, 'change');
                var s2 = $('selFxCoverMode'); if (s2) s2.value = wantSel;
              }
            }
          }
        }
        // 封面显示时确保图层 coverOn 打开（否则 fxs-cover-off 会影响 drawStageFx 模式）
        if (c.show){
          var sel2 = $('fxStageCoverSel');
          if (sel2 && (sel2.value === 'mv' || st.classList.contains('fxs-cover-off') || st.classList.contains('fxs-no-cover'))){
            sel2.value = c.style || 'plain'; fire(sel2, 'change');
          }
          st.classList.remove('fxs-cover-off', 'fxs-no-cover');
        }
      });
    }finally{ S.internal = false; }
    _lyCache.at = 0;

    // 2) 位置与大小（先记录当前环心位置再写目标 transform，短窗 rAF 逐帧同步环心/内沿半径）
    var prevTf = S._lastCoverTf;
    var tf = computeCoverTf(st, cov, c.left, c.top, c.size, !!c.inlay);
    syncRingNow(); // 读取变换前视觉位置（若首次无 transform 则为自然中心）
    writeCoverTf(cov, tf);
    if (c.inlay){
      toggleCls(st, 'bm-w26-inlay', true);
      toggleCls(st, 'bm-w26-inlay-sq', c.inlayKind === 'square');
      if (els.fw) toggleCls(els.fw, 'bm-w26-sq-inlay', c.inlayKind === 'square');
      setVarIf(st, '--w26-inlay-br', Math.max(8, Math.round(tf.side * 0.22)) + 'px');
    }
    S._lastCoverTf = tf;
    S.coverTargetRect = tf.targetRect;
    S.coverTargetSpec = { left: c.left, top: c.top, size: c.size, show: c.show };

    var posChanged = !prevTf || Math.abs(prevTf.tx - tf.tx) > 0.5 || Math.abs(prevTf.ty - tf.ty) > 0.5 || Math.abs(prevTf.sc - tf.sc) > 0.002;
    if (posChanged){
      S.stats.coverMoves++;
      startRingTrack(id, dB === 0 ? 0 : (durMs(true) + 90));
    } else {
      syncRingNow();
    }

    // 3) 显隐（只在父包装 opacity 淡入淡出，永不 display:none）
    var prevHidden = st.classList.contains('bm-w24-cover-hidden');
    toggleCls(st, 'bm-w24-cover-hidden', !c.show);
    if (prevHidden !== !c.show) S.stats.coverFades++;
    var s15 = S15();
    if (s15){
      if (c.show){
        s15.coverHide = false; s15.coverMode = 'corner';
        s15.coverPlan = { mode: 'corner', show: true, left: c.left, top: c.top, size: c.size, align: 'left', avoidSubtitle: false, hideForEmbedded: false };
        if (document.body && document.body.classList.contains('bm-w15e-cover-hide')) document.body.classList.remove('bm-w15e-cover-hide');
      } else {
        s15.coverHide = true; s15.coverMode = 'hide';
        s15.coverPlan = { mode: 'hide', show: false, left: c.left, top: c.top, size: c.size, align: 'left', avoidSubtitle: true, hideForEmbedded: false };
      }
    }
    if (c.show && posChanged) syncRingNow();
    // 版式变化会触发 fitFxs/W2 重算封面基准高宽：在基准稳定后重同步一次精确目标 transform（不改变目标矩形，仅校正基准参考）
    if (!c.locked){
      addT(function(){ if (id !== S.seq.cover || !S.target || S.target.cover.locked) return; syncCoverTfExact(); syncRingNow(); }, 85);
      addT(function(){ if (id !== S.seq.cover || !S.target || S.target.cover.locked) return; syncCoverTfExact(); syncRingNow(); }, durMs(true) + 35);
    }
  }

  /* ===================== 主入口：applySpec（合并连续请求 + transitionId + 取消过期定时器） ===================== */
  function partCoverSig(c){ return c.locked ? 'L' : [c.show ? 1 : 0, c.styleLocked ? 'S' : c.style, r2(c.left), r2(c.top), r2(c.size), c.inlay ? ('I' + (c.inlayKind || '')) : ''].join(','); }
  function partRingSig(r){ return r.locked ? 'L' : [r.on ? 1 : 0, r.style, r.lenLocked ? 'L' : r.len].join(','); }
  function partBgSig(b){ return b.locked ? 'L' : [b.on ? 1 : 0, b.style, b.alpha, b.blend || 'screen'].join(','); }
  function partLyricSig(l){ return [l.locked ? 'L' : (l.show ? 1 : 0), l.modeLocked ? 'ML' : l.mode, Math.round(l.fsPx), Math.round(l.lyrBottomPx)].join(','); }
  function specSig(sp){
    var c = sp.cover, r = sp.ring, b = sp.bgfx, l = sp.lyric;
    return [sp.presetId, sp.mode, sp.key || '', sp.stageBgLocked ? 'L' : sp.stageBg, partCoverSig(c), partRingSig(r), partBgSig(b), partLyricSig(l)].join('|');
  }
  function partSigMap(sp){
    return {
      cover: partCoverSig(sp.cover), ring: partRingSig(sp.ring),
      bgfx: partBgSig(sp.bgfx), lyric: partLyricSig(sp.lyric),
      stageBg: sp.stageBgLocked ? 'L' : String(sp.stageBg || '')
    };
  }
  function applyBeatFromSpec(spec){
    var ba = spec && spec.beatAuto;
    if (!ba || !ba.supported) return;
    try{
      var bx = window.__bmCoverFxW21;
      if (bx && typeof bx.setAuto === 'function') bx.setAuto({ enabled: !!ba.enabled, strength: num(ba.strength, 0.42), level: num(ba.level, 1) });
    }catch(e){ logErr('beatAuto', e); }
  }

  function applySpec(spec, opts){
    opts = opts || {};
    spec = clone(spec);
    if (!spec || !spec.presetId) return { ok: false, reason: 'invalid-spec' };
    if (opts.presetMode && spec.mode === 'auto') spec.mode = 'manual-preset';
    var sig = specSig(spec);
    var ps = partSigMap(spec);
    var st = stageEl();
    if (st){
      toggleCls(st, 'bm-w24-geom', true);
      toggleCls(st, 'bm-w24-cv-own', true);
    }

    /* 动次打次是独立轻量光影层：随方案意图同步，不影响其它通道过渡 */
    applyBeatFromSpec(spec);

    var partKeys = ['cover', 'ring', 'bgfx', 'lyric'];
    var dirty = {}, dirtyKeys = [], anyDirty = false;
    for (var i = 0; i < partKeys.length; i++){
      var k = partKeys[i];
      if (k === 'cover' && (S.draggingCover || (S.drag && S.drag.active))){ dirty[k] = false; continue; }
      /* partAuto 手动子项永远不被 applySpec 覆盖 */
      if (!partAutoOn(k)){ dirty[k] = false; continue; }
      if (opts.parts && opts.parts.indexOf(k) < 0){ dirty[k] = false; continue; }
      dirty[k] = !!opts.force || S.partSig[k] !== ps[k];
      if (dirty[k]){ anyDirty = true; dirtyKeys.push(k); }
    }
    var stageBgDirty = !spec.stageBgLocked && partAutoOn('bgfx') && (!opts.parts || opts.parts.indexOf('bgfx') >= 0) &&
                       (!!opts.force || S.partSig.stageBg !== ps.stageBg);

    if (!opts.force && !anyDirty && !stageBgDirty){
      S.stats.noop++;
      S.active = S.target ? clone(S.target) : null;
      S.target = spec;
      S.targetSig = sig;
      S.reasons = (spec.reasons || []).slice();
      S.avoidReasons = (spec.avoidReasons || []).slice();
      updateUiState();
      return { ok: true, changed: false, transitionId: S.transitionId, reason: 'same-target' };
    }

    var prevTarget = S.target ? clone(S.target) : null;
    S.transitionId++;             /* 保留全局计数仅作 API/日志统计；通道过期判断一律用 S.seq[part] */
    S.active = prevTarget;
    S.target = spec;
    S.targetSig = sig;
    S.reasons = (spec.reasons || []).slice();
    S.avoidReasons = (spec.avoidReasons || []).slice();
    S.lastAvoidInfo = spec.avoidInfo || null;
    S.stats.transitions++;
    var lockCnt = (spec.cover.locked ? 1 : 0) + (spec.cover.styleLocked ? 1 : 0) + (spec.ring.locked ? 1 : 0) + (spec.ring.lenLocked ? 1 : 0) + (spec.bgfx.locked ? 1 : 0) + (spec.stageBgLocked ? 1 : 0) + (spec.lyric.locked ? 1 : 0);
    S.stats.manualLocksSkipped += lockCnt;
    S.hist.push({
      t: Math.round(now()), id: S.transitionId, key: spec.key || effCurKey(), preset: spec.presetId,
      prevPreset: prevTarget ? prevTarget.presetId : '', trigger: opts.trigger || 'api', parts: dirtyKeys.slice(),
      ringOn: spec.ring.on, bgOn: spec.bgfx.on, coverShow: spec.cover.show, lyricMode: spec.lyric.mode
    });
    if (S.hist.length > 180) S.hist.shift();

    syncDurVarsOnStage();
    var dB = durMs(false);
    if (stageBgDirty){
      S.partSig.stageBg = ps.stageBg;
      S.internal = true;
      try{
        withSilentToast(function(){
          var sBg = $('fxBgModeSel');
          if (sBg && sBg.value !== spec.stageBg){ sBg.value = spec.stageBg; fire(sBg, 'change'); }
        });
      }catch(e){ logErr('stageBg', e); }finally{ S.internal = false; }
    }

    /* 只对子签名变化（且处自动模式）的通道调用对应过渡，清各自定时器、用各自序列号 */
    if (dirty.cover){
      clearPartTimers('cover'); S.seq.cover++; S.partSig.cover = ps.cover;
      try{ applyCoverTransition(spec.cover, S.seq.cover, dB); }catch(e){ S.stats.errors++; logErr('applyCover', e); }
    }
    if (dirty.ring){
      clearPartTimers('ring'); S.seq.ring++; S.partSig.ring = ps.ring;
      try{ applyRingTransition(spec.ring, S.seq.ring, dB); }catch(e){ S.stats.errors++; logErr('applyRing', e); }
    }
    if (dirty.bgfx){
      clearPartTimers('bgfx'); S.seq.bgfx++; S.partSig.bgfx = ps.bgfx;
      try{ applyBgTransition(spec.bgfx, S.seq.bgfx, dB); }catch(e){ S.stats.errors++; logErr('applyBg', e); }
    }
    if (dirty.lyric){
      clearPartTimers('lyric'); S.seq.lyric++; S.partSig.lyric = ps.lyric;
      try{ applyLyricTransition(spec.lyric, S.seq.lyric, dB); }catch(e){ S.stats.errors++; logErr('applyLyric', e); }
    }

    updateUiState();
    if (dirty.cover || dirty.lyric){
      var covSeqSnap = S.seq.cover;
      addTimer(function(){ verifyAndCorrect({ cover: covSeqSnap }, 1); }, Math.max(dB + 140, 220), 'cover');
    }

    return { ok: true, changed: true, transitionId: S.transitionId, sig: sig, parts: dirtyKeys };
  }

  /* 实测碰撞检查（舞台相对像素）：返回封面与障碍/字幕/歌词的重叠面积 */
  function collisionSnapshot(){
    var st = stageEl(); if (!st) return { ok: false };
    var sr = st.getBoundingClientRect();
    var cov = st.querySelector('.fxs-cover'), wrap = $('bm16FsCoverWrap') || (cov && cov.parentNode);
    var cr = cov ? cov.getBoundingClientRect() : { left: sr.left, top: sr.top, right: sr.left, bottom: sr.top, width: 0, height: 0 };
    var wr = wrap ? wrap.getBoundingClientRect() : cr;
    function rel(r){ return { left: r.left - sr.left, top: r.top - sr.top, right: r.right - sr.left, bottom: r.bottom - sr.bottom ? r.bottom - sr.top : 0 }; }
    function relBox(r){ return { left: r1(r.left - sr.left), top: r1(r.top - sr.top), right: r1(r.right - sr.left), bottom: r1(r.bottom - sr.top) }; }
    var cVis = relBox(cr), wVis = relBox(wr);
    var lyrR = measuredLyricRectRel();
    var lyrShown = !!lyrR;

    var covTarget = S.coverTargetRect || null;
    var hardPx = 0, embPx = 0, obsPx = 0, tgtObsPx = 0, tgtHardPx = 0, tgtEmbPx = 0;
    var list = S.lastObstacles || [];
    for (var i = 0; i < list.length; i++){
      var ob = list[i], a = interArea(cVis, ob.rect), t = covTarget ? interArea(covTarget, ob.rect) : 0;
      obsPx += a; tgtObsPx += t;
      if (ob.type === 'hardsub'){ hardPx += a; tgtHardPx += t; }
      else { embPx += a; tgtEmbPx += t; }
    }
    var lyrOv = (lyrR && lyrShown) ? interArea(cVis, lyrR) : 0;
    var tgtLyrOv = (lyrR && lyrShown && covTarget) ? interArea(covTarget, lyrR) : 0;

    // KTV2 实时测量刷新（若处于该模式）
    var k2 = st.classList.contains('bm-ktv2-on') ? fitK2(false) : S.k2Metrics;
    return {
      ok: true, at: Math.round(now()),
      coverRect: cVis, wrapRect: wVis, coverTargetRect: covTarget, lyricRect: lyrR, lyricShown: lyrShown,
      coverObstaclePx: r1(obsPx), coverHardsubPx: r1(hardPx), coverEmbedPx: r1(embPx),
      coverTargetObstaclePx: r1(tgtObsPx), coverTargetHardsubPx: r1(tgtHardPx), coverTargetEmbedPx: r1(tgtEmbPx),
      coverLyricPx: r1(lyrOv), coverTargetLyricPx: r1(tgtLyrOv),
      ktv2: k2 ? clone(k2) : null
    };
  }

  function verifyAndCorrect(id, passNum){
    var seqExpect = (id && typeof id === 'object') ? id.cover : id;
    /* 兼容旧调用：数值 id 若等于 S.transitionId 也允许（内部统一用对象快照） */
    if (seqExpect !== S.seq.cover && !(typeof id === 'number' && id === S.transitionId)) return false;
    if (S.draggingCover || (S.drag && S.drag.active) || S.inlayActive) return false;
    if (S.target && (S.target.cover.locked || S.target.cover.inlay || !partAutoOn('cover'))) return false;
    var dCvV = D15() && D15().cover;
    if (dCvV && dCvV.on) return false;   /* 手动锁封面位置由用户决定，绝不被巡检推离歌词 */
    if (!S.target || !S.avoidOn) return false;
    var snap = collisionSnapshot();
    S.lastCollision = snap;
    if (!snap.ok) return false;
    var t = S.target, W = stWidth(), H = stHeight();

    /* 修复反向逻辑：歌词是否 locked 与封面该不该压它无关；只要封面可见且歌词实测可见且重叠，就必须避让 */
    var badLyr = (t.cover.show && snap.lyricShown && snap.lyricRect) ? Math.max(snap.coverTargetLyricPx || 0, snap.coverLyricPx || 0) : 0;
    if (badLyr > 24){
      var adj = avoidLyricRectOnly(snap.coverTargetRect || snap.coverRect);
      if (adj && adj.changed){
        if (t.cover.locked || !partAutoOn('cover') || S.draggingCover || t.cover.inlay){
          /* 手动/镶嵌封面不自动拉回 */
        } else {
          clearPartTimers('cover');
          S.seq.cover++;
          var cid = S.seq.cover;
          t.cover.left = r2(clamp(adj.left / Math.max(1, W), 0, 1));
          t.cover.top = r2(clamp(adj.top / Math.max(1, H), 0, 1));
          t.avoidReasons = (t.avoidReasons || []).concat(['实测封面与可见歌词重叠，仅平移封面位置让开（歌词锁定/显隐保持不变）']);
          S.target = t; S.targetSig = specSig(t);
          S.avoidReasons = t.avoidReasons.slice();
          applyCoverTransition(t.cover, cid, durMs(false));
        }
        S.stats.domCorrects++;
        updateUiState();
        return true;
      }
    }

    /* 原片硬字幕/内嵌元素碰撞复核：只对自动且未锁的封面生效 */
    if (t.cover.locked || !partAutoOn('cover') || !t.cover.show) return false;
    var badObs = Math.max(snap.coverTargetObstaclePx || 0, snap.coverObstaclePx || 0);
    if ((passNum || 1) < 2 && badObs > 24 && !motionOff()){
      var fakePreset = { coverSize: t.cover.size, coverPos: { zone: t.cover.zone, left: t.cover.left, top: t.cover.top }, preferZones: [t.cover.zone].concat(POS_FALLBACK), lyricShow: !!snap.lyricShown };
      var ch = choosePlacement(fakePreset, t.cover.size, S.lastObstacles || [], snap.lyricShown ? snap.lyricRect : null, W, H);
      if (ch && (Math.abs(ch.left - t.cover.left) > 0.001 || Math.abs(ch.top - t.cover.top) > 0.001 || Math.abs(ch.size - t.cover.size) > 0.001)){
        t.cover.left = ch.left; t.cover.top = ch.top; t.cover.size = ch.size; t.cover.zone = ch.zone;
        t.avoidReasons = (t.avoidReasons || []).concat(['DOM 实测接近重叠，封面平滑微调至' + (ZONE_SIDE_ZH[ch.zone] || ch.zone)]);
        S.avoidReasons = t.avoidReasons.slice();
        S.target = t;
        S.targetSig = specSig(t);
        clearPartTimers('cover');
        S.seq.cover++;
        var nid = S.seq.cover;
        applyCoverTransition(t.cover, nid, durMs(false));
        S.stats.domCorrects++;
        addTimer(function(){ if (S.seq.cover === nid) S.lastCollision = collisionSnapshot(); }, durMs(true) + 80, 'cover');
        updateUiState();
        return true;
      }
    }
    return false;
  }

  function r4(v){ return Math.round(v * 10000) / 10000; }

  /* 手动封面歌词避让提交：保留手动档（on:true）与 partAuto.cover，只微调位置写回 w.setManual('cover', ...) */
  function commitManualCoverAvoid(opts){
    opts = opts || {};
    /* W26：仅显式 API 调用（opts.force===true）才允许微调手动封面；自动巡检/拖拽松手一律不推走 */
    if (opts.force !== true) return false;
    if (S.draggingCover || (S.drag && S.drag.active)) return false;
    if (S.avoidApplying) return false;
    var st = stageEl(), els = coverEls();
    if (!st || !els || !els.cov) return false;
    var d = D15() && D15().cover;
    var manualMode = !!(d && d.on) || !partAutoOn('cover');
    if (!manualMode && !opts.force) return false;
    var left, top, size;
    if (d && d.on){
      var W0 = st.getBoundingClientRect().width || window.innerWidth || 1280;
      var H0 = st.getBoundingClientRect().height || window.innerHeight || 720;
      size = clamp(num(d.size, 0.24), 0.08, 0.75);
      var side0 = coverSidePx(size, W0, H0);
      left = clamp(num(d.x, 0.03), 0, 1); top = clamp(num(d.y, 0.72), 0, 1);
      var cx0 = clamp(left * W0 + side0 / 2, side0 / 2, W0 - side0 / 2), cy0 = clamp(top * H0 + side0 / 2, side0 / 2, H0 - side0 / 2);
      var r0 = { left: cx0 - side0 / 2, top: cy0 - side0 / 2, right: cx0 + side0 / 2, bottom: cy0 + side0 / 2 };
      var adj = avoidLyricRectOnly(r0);
      if (!adj || !adj.changed) return false;
      var nx = r4(clamp(adj.left / W0, 0, Math.max(0, 1 - side0 / W0)));
      var ny = r4(clamp(adj.top / H0, 0, Math.max(0, 1 - side0 / H0)));
      var w = w15();
      S.avoidApplying = true; S.internal = true;
      try{
        if (w && typeof w.setManual === 'function'){
          w.setManual('cover', { on: true, show: d.show !== false, x: nx, y: ny, size: size });
        } else if (d){
          d.x = nx; d.y = ny; d.on = true;
        }
        var d2 = D15() && D15().cover;
        if (d2) S.lastCoverDSig = [r2(d2.x), r2(d2.y), r2(d2.size), d2.show !== false ? 1 : 0].join(',');
        syncCoverFromD(st, els.cov, false);
      }finally{
        S.avoidApplying = false; S.internal = false;
      }
      S.lastManualAvoidAt = now();
      return true;
    }
    return false;
  }

  function scheduleManualCoverAvoid(delayMs){
    if (S.avoidTimer){ clearTimeout(S.avoidTimer); S.avoidTimer = 0; }
    S.avoidTimer = setTimeout(function(){
      S.avoidTimer = 0;
      try{ commitManualCoverAvoid({}); }catch(e){ logErr('manualAvoidTimer', e); }
    }, delayMs == null ? 180 : Math.max(0, delayMs));
  }

  /* 非自动 watch 轻量守卫：只在实测封面与可见歌词重叠时才做位置微调，绝不启动 runAuto */
  function avoidManualCoverIfOverlap(){
    var dM = D15() && D15().cover;
    if ((dM && dM.on) || S.draggingCover || (S.drag && S.drag.active) || S.inlayActive) return false;
    var st = stageEl(); if (!st || !S.avoidOn) return false;
    var t = now();
    if (S._lastWatchAvoidAt && t - S._lastWatchAvoidAt < 650) return false;
    S._lastWatchAvoidAt = t;
    var lr = measuredLyricRectRel();
    if (!lr) return false;
    var els = coverEls(); if (!els || !els.cov) return false;
    var sr = st.getBoundingClientRect();
    if (!sr || sr.width < 10) return false;
    var cr = els.cov.getBoundingClientRect();
    var rel = { left: cr.left - sr.left, top: cr.top - sr.top, right: cr.right - sr.left, bottom: cr.bottom - sr.top };
    if (interArea(rel, lr) <= 24) return false;   /* 无重叠零写 DOM */
    return commitManualCoverAvoid({});
  }

  function stWidth(){ var st = stageEl(); var r = st && st.getBoundingClientRect(); return (r && r.width) || window.innerWidth || 1280; }
  function stHeight(){ var st = stageEl(); var r = st && st.getBoundingClientRect(); return (r && r.height) || window.innerHeight || 720; }

  /* ===================== 自动导演运行与切歌 ===================== */
  function runAuto(trigger){
    if (!autoOn()) return { ok: false, reason: 'auto-off' };
    var scene = collectScene();
    try{ if (window.__bmStageAvoid && typeof window.__bmStageAvoid.ensureProbe === 'function' && !S.simMode) window.__bmStageAvoid.ensureProbe(scene); }catch(e){}
    var spec = decideFromScene(scene, { presetHint: null });
    return applySpec(spec, { trigger: trigger || 'auto' });
  }

  function onTrackChanged(key, trigger){
    key = String(key || '');
    S.trackKey = key;
    S.inlayManualExit = false;
    S.targetSig = S.targetSig; // 保留，applySpec 的 sig 含 key → 新曲一定生成新 transitionId 并清旧定时器
    if (S.manualPreset){
      var sceneM = collectScene(), specM = decideFromScene(sceneM, {});
      return applySpec(specM, { trigger: trigger || 'track-manual-preset' });
    }
    if (autoOn()) return runAuto(trigger || 'track');
    return { ok: false, reason: 'auto-off-manual-track-keeps-css-smooth' };
  }

  function notifyScene(features, meta){
    meta = meta || {};
    var key = String(meta.key || effCurKey() || '');
    if (meta && (meta.title || meta.aspect || meta.hasVideo != null)){
      if (S.trackMeta && S.trackMeta.key === key) S.trackMeta = Object.assign({}, S.trackMeta, meta);
      else S.trackMeta = Object.assign({ key: key }, meta);
    }
    if (features){
      featCacheStore(key, features, meta);
      var st = S15();
      if (st && key === (st.curKey || key)){ st.lastFeature = features; }
    }
    if (key === effCurKey()){
      S.needAutoRefresh = true;
      if (S.manualPreset || autoOn()){
        var scene = collectScene();
        try{ if (window.__bmStageAvoid && typeof window.__bmStageAvoid.ensureProbe === 'function' && !S.simMode) window.__bmStageAvoid.ensureProbe(scene); }catch(e){}
        var spec = decideFromScene(scene, {});
        return applySpec(spec, { trigger: 'scene-feed' });
      }
    }
    return { ok: true, key: key, deferred: key !== effCurKey() };
  }

  function trackSwitch(key, info){
    info = info || {};
    S.simMode = true;
    S.trackKey = String(key || '');
    S.trackMeta = Object.assign({ key: S.trackKey }, info.meta || {});
    if (info.features) featCacheStore(S.trackKey, info.features, S.trackMeta);
    var cached = lookupCachedFeature(S.trackKey);
    var ft = info.features || (cached && cached.ft) || null;
    var st = S15();
    if (st){
      st.curKey = S.trackKey;
      if (S.trackMeta.fp) st.curFp = String(S.trackMeta.fp);
      else if (S.trackMeta.videoW && S.trackMeta.videoH) st.curFp = S.trackMeta.videoW + 'x' + S.trackMeta.videoH + '|' + (S.trackMeta.duration || 180) + 's|w24';
      st.curId = S.trackKey + '||' + (st.curFp || 'w24');
      st.lastFeature = ft;
      st.curStatus = ft ? 'ok' : (S.trackMeta.hasVideo === false ? 'no-video' : (st.curStatus || 'ok'));
      st.curError = '';
    }
    S._lastFeatRef = st ? st.lastFeature : null;
    S.lastRealMainKey = realMainKey(); // 避免 watch 把真实旧 main key 误判为又一次切歌
    return onTrackChanged(S.trackKey, info.trigger || 'trackSwitch');
  }

  /* ===================== 包装 W15-E applyPreset / feed 接口与 W2 select（防双写与硬切） ===================== */
  var origW15ApplyPreset = null;
  function wrapW15SetManual(){
    var w = w15(); if (!w || typeof w.setManual !== 'function' || w.setManual.__w24manual) return false;
    var origSM = w.setManual;
    var wrappedSM = function(part, patch){
      var r = origSM.apply(this, arguments);
      try{
        if (!S.internal && !S.avoidApplying){
          if (part === 'ring' || part === 'ringLen') markManualHold('ring', 400);
          else if (part === 'bgfx') markManualHold('bgfx', 400);
          if (part === 'cover' && patch && (patch.x != null || patch.y != null || patch.size != null)){
            S.partHoldUntil.cover = now() + 400;
            S.inlayManualExit = true;
            if (S.inlayActive){ clearInlayDom(stageEl()); S.inlayActive = false; }
          }
        }
      }catch(e){}
      return r;
    };
    wrappedSM.__w24manual = true;
    w.setManual = wrappedSM;
    if (typeof w.applyManualPart === 'function' && !w.applyManualPart.__w24manual){
      var origAMP = w.applyManualPart;
      var wrappedAMP = function(part){
        var r = origAMP.apply(this, arguments);
        try{
          if (!S.internal && !S.avoidApplying){
            if (part === 'cover'){
              var st = stageEl(), els = coverEls();
              if (st && els && els.cov) syncCoverFromD(st, els.cov, false, true);
            } else if (part === 'ring' || part === 'ringLen'){
              markManualHold('ring', 400);
            } else if (part === 'bgfx'){
              markManualHold('bgfx', 400);
            }
          }
        }catch(e){}
        return r;
      };
      wrappedAMP.__w24manual = true;
      w.applyManualPart = wrappedAMP;
    }
    if (typeof w.resetManual === 'function' && !w.resetManual.__w26rm){
      var origRM = w.resetManual;
      var wrappedRM = function(part){
        var r = origRM.apply(this, arguments);
        try{
          if (part === 'cover' || part === 'all'){
            S.inlayManualExit = false;
            S.lastCoverDSig = '';
            S.partSig.cover = '__manual_reset_' + now();
            setTimeout(function(){ try{ if (autoOn() && !S.manualPreset) runAuto('reset-cover-manual'); }catch(_e){} }, 60);
          }
        }catch(e){}
        return r;
      };
      wrappedRM.__w26rm = true;
      w.resetManual = wrappedRM;
    }
    return true;
  }
  function wrapW15Apis(){
    var w = w15(); if (!w) return false;
    wrapW15SetManual();
    if (typeof w.applyPreset === 'function' && !w.applyPreset.__w24){
      origW15ApplyPreset = w.applyPreset;
      var wrappedApply = function(preset, meta){
        meta = meta || {};
        if (S.internal || S.bypassWrap || !origW15ApplyPreset) return origW15ApplyPreset.apply(this, arguments);
        var src = String(meta.source || 'auto');
        var isAutoSrc = (src !== 'manual' && src !== 'manual-user' && src !== 'user-manual');
        if (isAutoSrc && !autoOn()){
          S.stats.autoOffBlocked = (S.stats.autoOffBlocked || 0) + 1;
          return { ok: true, changed: [], skipped: ['w24-auto-off'], w24: true };
        }
        if (isAutoSrc){
          S.stats.applyPresetWrapped++;
          var mk = effCurKey(), pk = String(meta.key || '');
          if (pk && mk && pk !== mk){
            S.stats.staleIgnored++;
            return { ok: true, stale: true, changed: [], skipped: ['w24-stale-key'] };
          }
          var s15 = S15();
          if (s15 && s15.lastFeature && s15.curKey) featCacheStore(s15.curKey, s15.lastFeature, {});
          var scene = collectScene();
          var hint = (src === 'w21-auto' && preset && preset.profile) ? { profile: preset.profile } : null;
          if (hint && hint.profile) S.lastW21Profile = hint.profile;
          var spec = decideFromScene(scene, { presetHint: hint });
          // 外部 W21 决策里的高置信歌词隐藏意图也并入（若未手动锁歌词）
          if (preset && preset.lyric && preset.lyric.hide === true && !isLocked('lyric') && !S.manualPreset && preset.profile === 'mv_caption'){
            spec.lyric.show = false;
          }
          var res = applySpec(spec, { trigger: 'wrapped:' + src });
          // 把 W15-E lastApply 标记为 w21-auto 同源，阻断 W21 watch 看到「外部覆盖」后反复 reapply
          try{
            if (S15()) S15().lastApply = { source: 'w21-auto', key: mk, fp: meta.fp || (S15().curFp || ''), ts: Date.now(), changed: [], skipped: ['w24-managed'], w24: true };
          }catch(e){}
          S.lastSeenApplyTs = (S15() && S15().lastApply) ? S15().lastApply.ts : 0;
          return { ok: true, changed: res && res.changed ? ['w24-stage'] : [], skipped: [], w24: true, transitionId: S.transitionId };
        }
        // 显式手动 preset 调用：直通但保持 CSS 平滑过渡
        var r = origW15ApplyPreset.apply(this, arguments);
        S.targetSig = ''; // 让下次自动评估重新对账
        if (S15() && S15().lastApply) S.lastSeenApplyTs = S15().lastApply.ts;
        return r;
      };
      wrappedApply.__w24 = true;
      w.applyPreset = wrappedApply;
    }

    ['feedDetectJson', 'applyFeatures'].forEach(function(fnName){
      if (typeof w[fnName] === 'function' && !w[fnName].__w24){
        var origFeed = w[fnName];
        var wrappedFeed = function(json, opts){
          opts = opts || {};
          S.suppressAutoDom = true;
          var r;
          try{ r = origFeed.apply(this, arguments); }catch(e){ r = { ok: false, error: String(e && e.message || e) }; }
          finally{ S.suppressAutoDom = false; }
          try{
            var s15 = S15();
            var k = String(opts.key || (s15 && s15.curKey) || effCurKey() || '');
            if (s15 && s15.lastFeature) featCacheStore(k, s15.lastFeature, { fromFeed: true });
            if (k === effCurKey() || k === S.trackKey){
              runAuto('feed:' + fnName);
            }
          }catch(e){ logErr('wrapFeed', e); }
          return r;
        };
        wrappedFeed.__w24 = true;
        w[fnName] = wrappedFeed;
      }
    });
    return true;
  }

  function wrapW2Select(){
    var W2 = window.__bmW2Fx;
    if (!W2 || typeof W2.select !== 'function' || W2.select.__w24) return false;
    var origSel = W2.select;
    var wrappedSel = function(v){
      if (S.internal || S.suppressW2WrapPass || isLocked('ring') || !partAutoOn('ring')) return origSel.apply(this, arguments);
      if (S.suppressAutoDom || autoOn()){
        S.stats.intercepted++;
        v = String(v || 'off');
        var st = stageEl();
        var curOn = ringOnDom() && st && !st.classList.contains('bm-w24-ring-off') && !st.classList.contains('bm-w24-ring-fading');
        var rSpec = {
          on: v !== 'off', style: (v === 'off' ? (curOn ? ringStyleDom() : 'mc_ring') : v),
          len: null, lenLocked: true, locked: isLocked('ring')
        };
        clearPartTimers('ring');
        S.seq.ring++;
        S.partSig.ring = partRingSig(rSpec);
        if (!rSpec.locked) applyRingTransition(rSpec, S.seq.ring, durMs(false));
        S.needAutoRefresh = true;
        scheduleGuardAuto('w2-select');
        return true;
      }
      return origSel.apply(this, arguments);
    };
    wrappedSel.__w24 = true;
    W2.select = wrappedSel;
    return true;
  }

  var _guardRetryT = 0;
  function scheduleGuardAuto(reason){
    if (!autoOn() && !S.manualPreset) return;
    if (_guardRetryT) return;
    _guardRetryT = setTimeout(function(){
      _guardRetryT = 0;
      try{
        if (S.manualPreset || autoOn()){
          var scene = collectScene(), spec = decideFromScene(scene, {});
          applySpec(spec, { trigger: 'guard:' + reason });
        }
      }catch(e){}
    }, 45);
  }

  function installDomGuards(){
    var doc = document;
    if (doc.__bmW24Guards) return;
    doc.__bmW24Guards = true;

    // 1) 拦截「外部程序派发的非可信 change/click」对自动域的瞬切；手动子项（partAuto=false / isLocked）一律放行不拦
    doc.addEventListener('change', function(e){
      try{
        if (S.internal) return;
        var t = e.target;
        if (e.isTrusted){
          if (t && t.closest){
            if (t.closest('#fxStageArtSel, #selStageArt, #glVizSel, [data-lrng="ringLen"][data-lscope="fx"]')){
              markManualHold('ring', 400);
              if (t.closest('#fxStageArtSel, #selStageArt')){
                S.inlayManualExit = false;
                if (S._inlaySyncT) clearTimeout(S._inlaySyncT);
                S._inlaySyncT = setTimeout(function(){
                  S._inlaySyncT = 0;
                  try{ syncRingInlay('manual-ring-change', { resetExit: true }); }catch(_ie){}
                }, 160);
              }
            }
            if (t.closest('#fxBgArtSel, [data-lsel="bgFxStyle"], [data-lsel="bgBlend"], [data-lrng="bgFxAlpha"][data-lscope="fx"]')) markManualHold('bgfx', 400);
            if (t.closest('[data-w22-rng], [data-w18-f="coverSize"], [data-w18-f="coverX"], [data-w18-f="coverY"], #bmW15eCoverSize, #bmW15eCoverX, #bmW15eCoverY')){
              if (S.inlayActive) clearInlayState(stageEl(), true);
            }
          }
          setTimeout(function(){
            try{ var c = (window.__bmLyrBridge && __bmLyrBridge.fx) || {}; if (Math.round(num(c.fs, 44)) !== 44) S.k2ManualFs = true; else S.k2ManualFs = false; }catch(_e){}
          }, 0);
          return;
        }
        if (!t || !t.matches) return;
        if ((S.suppressAutoDom || autoOn()) && partAutoOn('ring') && !isLocked('ring')){
          if (t.matches('#fxStageArtSel, #selStageArt, #glVizSel')){
            e.preventDefault(); e.stopImmediatePropagation();
            S.stats.intercepted++;
            scheduleGuardAuto('ext-ring-change');
            return;
          }
        }
        if ((S.suppressAutoDom || autoOn()) && partAutoOn('bgfx') && !isLocked('bgfx')){
          if (t.matches('#fxBgArtSel, [data-lsel="bgFxStyle"]')){
            e.preventDefault(); e.stopImmediatePropagation();
            S.stats.intercepted++;
            scheduleGuardAuto('ext-bg-change');
            return;
          }
        }
      }catch(err){}
    }, true);

    doc.addEventListener('click', function(e){
      try{
        var t = e.target;
        if (!t || !t.closest) return;
        if (e.isTrusted){
          if (t.closest('#lton_fx_ring, #fxsArtBar [data-fxtg="ringOn"], #btnStageArtToggle')) markManualHold('ring', 400);
          if (t.closest('#lton_fx_bgfx, #fxsArtBar [data-fxtg="bgFxOn"]')) markManualHold('bgfx', 400);
          /* 手动位置预设属于用户主动摆放封面：退出镶嵌并尊重位置，不再推离歌词 */
          if (t.closest('[data-w22-pos], [data-w18-f="coverPos"], [data-w15-cvpreset]')){
            S.inlayManualExit = true;
            if (S.inlayActive) clearInlayState(stageEl(), true);
          }
          return;
        }
        if (S.internal) return;
        var tg = t.closest('#lton_fx_ring, #lton_fx_bgfx, #layerPanelMount .lyr-tgl[data-lkey="ringOn"], #layerPanelMount .lyr-tgl[data-lkey="bgFxOn"], #fxsArtBar [data-fxtg="bgFxOn"], #fxsArtBar [data-fxtg="ringOn"]');
        if (tg){
          var lkey = tg.getAttribute('data-lkey') || tg.getAttribute('data-fxtg') || '';
          if (lkey === 'ringOn' && (!partAutoOn('ring') || isLocked('ring'))) return;
          if (lkey === 'bgFxOn' && (!partAutoOn('bgfx') || isLocked('bgfx'))) return;
          if (!(S.suppressAutoDom || autoOn())) return;
          e.preventDefault(); e.stopImmediatePropagation();
          S.stats.intercepted++;
          scheduleGuardAuto('ext-toggle-click');
        }
      }catch(err){}
    }, true);

    // 2) 用户手动点歌词版式按钮 → 本次会话尊重手动版式
    doc.addEventListener('click', function(e){
      try{
        if (!e.isTrusted) return;
        var t = e.target && e.target.closest ? e.target.closest('#fltModeClassic, #fltModeKtv2') : null;
        if (t){
          S.modeManual = true;
          S.lyrModeApplied = currentDomLyricMode();
        }
      }catch(err){}
    }, true);

    // 3) W29 全屏封面单通道流畅拖拽 + 右下角角柄缩放 + 滑条即时跟手（IIFE 隔离变量名，避免与外层同名冲突）
    (function(){
      function stEl(){ return stageEl(); }
      function isCoverShownNow(st){
        if (!st || !st.classList.contains('on')) return false;
        if (st.classList.contains('fxs-cover-off') || st.classList.contains('fxs-no-cover') || st.classList.contains('bm-w24-cover-hidden')) return false;
        if (document.body && (document.body.classList.contains('bm-w15e-cover-hide') || document.body.classList.contains('bm-w18-cv-hide'))) return false;
        return true;
      }
      function dSig(d){
        return [r2(num(d.x, 0.03)), r2(num(d.y, 0.72)), r2(num(d.size, 0.24)), d.show !== false ? 1 : 0].join(',');
      }
      function applyTfLive(st, cov, left, top, size){
        if (!st || !cov) return;
        var dRef = D15() && D15().cover;
        var tf = computeCoverTf(st, cov, left, top, size, true); /* true=手动期禁用歌词软避让，指哪打哪 */
        writeCoverTf(cov, tf);
        if (dRef){
          toggleCls(st, 'bm-w24-cover-hidden', dRef.show === false);
          S.lastCoverDSig = dSig(dRef);
        }
        S.coverTargetRect = tf.targetRect;
        S.coverTargetSpec = { left: tf.targetRect.left / Math.max(1, st.getBoundingClientRect().width), top: tf.targetRect.top / Math.max(1, st.getBoundingClientRect().height), size: size, show: !dRef || dRef.show !== false };
        syncRingNow();
      }
      function queueApply(st, cov, left, top, size){
        S._w29PendingTf = { st: st, cov: cov, left: left, top: top, size: size };
        if (S._w29Raf) return;
        S._w29Raf = requestAnimationFrame(function(){
          S._w29Raf = 0;
          var p = S._w29PendingTf;
          S._w29PendingTf = null;
          if (p) applyTfLive(p.st, p.cov, p.left, p.top, p.size);
        });
      }
      function ensureHandle(){
        var st = stEl(); if (!st) return null;
        var cov = st.querySelector('.fxs-cover'); if (!cov) return null;
        var h = cov.querySelector('.bm29-fs-cv-rs');
        if (!h){
          h = document.createElement('div');
          h.className = 'bm29-fs-cv-rs';
          h.setAttribute('role', 'separator');
          h.setAttribute('aria-label', '拖动调整封面大小');
          h.title = '按住拖动调整封面大小（保持正方形，松手自动保存）';
          cov.appendChild(h);
        }
        return h;
      }
      // 当前可视封面中心/尺寸 -> D.cover 语义（left/top 归一化左上角，size 相对舞台宽）
      function curGeom(st, cov, W, H){
        var sr = st.getBoundingClientRect();
        var cr = cov.getBoundingClientRect();
        var side = (cr.width > 4 ? cr.width : (cov.offsetWidth || 280) * (sr.width / Math.max(1, W)));
        var cx = (cr.width > 4 ? (cr.left + cr.width * 0.5 - sr.left) : W * 0.5);
        var cy = (cr.height > 4 ? (cr.top + cr.height * 0.5 - sr.top) : H * 0.42);
        var size = clamp(side / Math.max(1, W), 0.08, 0.75);
        var sPx = Math.max(36, Math.min(Math.min(W, H) * 0.92, size * W));
        return { cx: cx, cy: cy, side: sPx, size: size };
      }
      function markHold(st){
        st.classList.add('bm-w24-cv-dragging');
        S.inlayManualExit = true;
        if (S.inlayActive && st.querySelector('.fxs-cover')) clearInlayState(st, true);
      }
      function unholdLater(st, ms){
        if (S._w29HoldTimer) clearTimeout(S._w29HoldTimer);
        S._w29HoldTimer = setTimeout(function(){
          S._w29HoldTimer = 0;
          try{ st.classList.remove('bm-w24-cv-dragging'); }catch(e){}
        }, ms);
      }

      ensureHandle();
      try{
        var st0 = stEl(), cov0 = st0 ? st0.querySelector('.fxs-cover') : null;
        if (cov0 && typeof MutationObserver !== 'undefined'){
          new MutationObserver(function(){ if (!cov0.querySelector('.bm29-fs-cv-rs')) ensureHandle(); })
            .observe(cov0, { childList: true });
        }
      }catch(e){}

      doc.addEventListener('pointerdown', function(e){
        try{
          if (S.cv29Drag || (e.button != null && e.button !== 0)) return;
          var st = stEl(); if (!isCoverShownNow(st)) return;
          var covEl = st.querySelector('.fxs-cover');
          if (!covEl) return;
          var t0 = e.target;
          var cov = t0 && t0.closest ? t0.closest('#fxStage .fxs-cover') : null;
          var isRsDirect = !!(t0 && t0.closest && t0.closest('.bm29-fs-cv-rs'));
          var isCtl = !!(t0 && t0.closest && t0.closest('#bmW22FsBtn, #bmW22Quick, #bmW18FxPanel, .bm-w24-ui, button, input, select, textarea, a'));
          var isRs = isRsDirect;
          /* W42-A2 几何兜底：圆柄 22px 且向右下外探 7px（约 54% 面积在封面盒外），而 .fxs-cover 的
             z-index:3 低于歌词层 z-index:4 —— 圆柄一旦与歌词 / 控制栏重叠就被上层挡住，
             pointer-events 修好了也抓不到（实测落点命中 #fxStageNext）。
             这里按「落点是否落在圆柄屏幕矩形内」判定，不再依赖 e.target 是不是圆柄本身。 */
          if (!isRs && !isCtl){
            try{
              var kn0 = covEl.querySelector('.bm29-fs-cv-rs');
              if (kn0){
                var kr = kn0.getBoundingClientRect();
                if (kr.width > 4 && kr.height > 4 &&
                    e.clientX >= kr.left - 2 && e.clientX <= kr.right + 2 &&
                    e.clientY >= kr.top - 2 && e.clientY <= kr.bottom + 2) isRs = true;
              }
            }catch(_kr){}
          }
          if (isCtl && !isRsDirect) return;
          if (!cov && !isRs) return;
          if (!cov) cov = covEl;
          if (cov !== covEl) return;
          ensureHandle();
          var sr = st.getBoundingClientRect();
          if (sr.width < 10 || sr.height < 10) return;
          var W = sr.width, H = sr.height;
          // 舞台若被 zoom/scale 缩放，屏幕像素位移换算成舞台 CSS 像素位移
          var unit = (st.offsetWidth > 10) ? (W / st.offsetWidth) : 1;
          var g0 = curGeom(st, cov, W, H);
          S.draggingCover = true;
          S.cv29Drag = {
            mode: isRs ? 'resize' : 'move', pid: (e.pointerId != null ? e.pointerId : 1),
            sx: e.clientX, sy: e.clientY, unit: unit, W: W, H: H,
            cx0: g0.cx, cy0: g0.cy, side0: g0.side, size0: g0.size,
            lastX: null, lastY: null, lastSize: g0.size, active: false, at: now(), moved: false
          };
          // W42-A1 修复：原先无条件 setPointerCapture 会把随后的 click 事件目标改写成 #fxStage，
          // 而「单击封面切形态」绑定在 #fxCoverWrap 上（18669），于是单击永远切不了形态。
          // 现在只有缩放才立刻锁捕获；拖动要等超过 5px 阈值确认是拖拽后再锁（见 pointermove）。
          if (isRs){ try{ st.setPointerCapture(e.pointerId); }catch(_pc){} }
          if (isRs){
            e.preventDefault(); e.stopPropagation();
            S.cv29Drag.active = true; S.cv29Drag.moved = true;
            S.drag = { pid: S.cv29Drag.pid, sx: e.clientX, sy: e.clientY, at: now(), active: true };
            markHold(st);
          }
        }catch(err){}
      }, true);

      doc.addEventListener('pointermove', function(e){
        var d = S.cv29Drag;
        if (!d || !S.draggingCover) return;
        if (e && e.pointerId != null && d.pid != null && e.pointerId !== d.pid) return;
        var ddx = (e.clientX - d.sx) * d.unit, ddy = (e.clientY - d.sy) * d.unit;
        if (!d.active){
          if (ddx * ddx + ddy * ddy < 25) return; /* 5px 阈值内视为点击封面切样式，不改动几何 */
          d.active = true; d.moved = true;
          S.drag = { pid: d.pid, sx: d.sx, sy: d.sy, at: now(), active: true };
          var stA = stEl();
          /* W42-A1：确认是拖拽后才锁 pointer 捕获 —— 兼顾「拖到画布外/歌词上/窗口边缘依然跟手不丢事件」
             与「原地单击不被改写 click 目标，仍能切封面形态」 */
          try{ if (stA && e && e.pointerId != null) stA.setPointerCapture(e.pointerId); }catch(_pc2){}
          if (stA) markHold(stA);
          try{ e.preventDefault(); }catch(_e0){}
        }
        d.at = now();
        if (S.drag) S.drag.at = d.at; /* 同步给 W24 360ms watch 的活动时间戳，防止持续慢拖超 3s 被巡检误判超时取消拖拽 */
        var W = d.W, H = d.H;
        var minSide = 36, maxSide = Math.max(minSide, Math.min(W, H) * 0.92);
        var side = d.side0, cx = d.cx0, cy = d.cy0;
        if (d.mode === 'resize'){
          /* 角柄缩放：按右下主方向位移增量保持正方形，中心固定 */
          side = clamp(d.side0 + Math.max(ddx, ddy), minSide, maxSide);
          side = Math.round(side);
        } else {
          cx = clamp(d.cx0 + ddx, side * 0.5, W - side * 0.5);
          cy = clamp(d.cy0 + ddy, side * 0.5, H - side * 0.5);
        }
        // 让最终视觉盒落在舞台安全范围内
        cx = clamp(cx, side * 0.5, W - side * 0.5);
        cy = clamp(cy, side * 0.5, H - side * 0.5);
        var left = clamp((cx - side * 0.5) / W, 0, 1);
        var top = clamp((cy - side * 0.5) / H, 0, 1);
        var size = clamp(side / W, 0.08, 0.75);
        d.lastX = left; d.lastY = top; d.lastSize = size; d.lastSide = side; d.lastCx = cx; d.lastCy = cy;
        // 只写内存单一事实源 D.cover 字段（不走 setManual/saveManual，拖拽中零 localStorage 落盘）
        var dRef = D15() && D15().cover;
        if (dRef){ dRef.on = true; dRef.show = true; dRef.x = left; dRef.y = top; dRef.size = size; }
        var st = stEl(), cov = st && st.querySelector('.fxs-cover');
        if (st && cov) queueApply(st, cov, left, top, size);
      }, true);

      function endCvDrag(e){
        var d = S.cv29Drag;
        if (!d && !S.draggingCover) return;
        if (d && e && e.pointerId != null && d.pid != null && e.pointerId !== d.pid) return;
        S.cv29Drag = null; S.draggingCover = false; S.drag = null;
        var st = stEl(), cov = st && st.querySelector('.fxs-cover');
        try{ if (st && d && e && e.pointerId != null) st.releasePointerCapture(e.pointerId); }catch(_rc){}
        if (!d || !d.active){
          if (st) st.classList.remove('bm-w24-cv-dragging');
          return;
        }
        S.cvSuppressUntil = now() + 350;
        // 若最后一帧 rAF 尚未执行，先同步落到最终位置再交棒，绝不回跳
        if (S._w29Raf){ try{ cancelAnimationFrame(S._w29Raf); }catch(_cf){} S._w29Raf = 0; S._w29PendingTf = null; }
        var left = d.lastX != null ? d.lastX : (d.cx0 - d.side0 * 0.5) / d.W;
        var top = d.lastY != null ? d.lastY : (d.cy0 - d.side0 * 0.5) / d.H;
        var size = d.lastSize != null ? d.lastSize : d.size0;
        var patch = { x: r2(left), y: r2(top), size: Math.round(size * 10000) / 10000 };
        try{
          if (window.__bmFsCoverW22 && typeof window.__bmFsCoverW22.setCover === 'function'){
            window.__bmFsCoverW22.setCover({ x: patch.x, y: patch.y, size: patch.size, manual: true });
          } else {
            var w = window.__bmW15E;
            if (w && w.setManual){ w.setManual('cover', { on: true, show: true, x: patch.x, y: patch.y, size: patch.size }); if (w.applyManualPart) w.applyManualPart('cover'); }
          }
        }catch(_sp){}
        if (st && cov){
          var dRef = D15() && D15().cover;
          if (dRef){ dRef.x = patch.x; dRef.y = patch.y; dRef.size = patch.size; }
          applyTfLive(st, cov, patch.x, patch.y, patch.size);
          requestAnimationFrame(function(){ try{ st.classList.remove('bm-w24-cv-dragging'); }catch(_e1){} });
        }
      }
      doc.addEventListener('pointerup', endCvDrag, true);
      doc.addEventListener('pointercancel', endCvDrag, true);
      window.addEventListener('blur', function(){ if (S.cv29Drag) endCvDrag(null); }, false);

      /* W42-A2：封面「热区」跟踪 —— 鼠标落在封面矩形（含外探 12px）内就给 #fxStage 挂 bm-w29-cv-hot，
         让圆柄显形。纯 CSS :hover 在封面被歌词层（z-index 更高）盖住时不会触发，所以用几何判定补一条。
         60ms 节流，避免每次 mousemove 都强制同步布局。 */
      var hotLast = 0, hotTimer = 0;
      doc.addEventListener('pointermove', function(e){
        try{
          var tnow = Date.now();
          if (tnow - hotLast < 60) return;
          hotLast = tnow;
          var st = stEl(); if (!st) return;
          var covEl = st.querySelector('.fxs-cover');
          var hot = false;
          if (covEl && isCoverShownNow(st)){
            var r = covEl.getBoundingClientRect();
            if (r.width > 4 && e.clientX >= r.left - 12 && e.clientX <= r.right + 12 &&
                e.clientY >= r.top - 12 && e.clientY <= r.bottom + 12) hot = true;
          }
          if (hot){
            st.classList.add('bm-w29-cv-hot');
            if (hotTimer) clearTimeout(hotTimer);
            hotTimer = setTimeout(function(){ hotTimer = 0; try{ var s2 = stEl(); if (s2) s2.classList.remove('bm-w29-cv-hot'); }catch(_h){} }, 900);
          }
        }catch(_hm){}
      }, true);

      // 拖拽结束后拦截尾随 click，避免误触封面切样式 / 重检测画面特征 / 关闭快捷面板
      window.addEventListener('click', function(e){
        if (S.cvSuppressUntil && now() < S.cvSuppressUntil){
          try{ e.preventDefault(); e.stopImmediatePropagation(); }catch(_e2){}
        }
      }, true);

      // 三组封面滑条（W15-E 面板、W18 面板、W22 快捷面板）input 即时生效：
      // window 冒泡阶段在原处理器更新 D.cover 之后立即无过渡写入 transform，去掉 0~360ms 巡检延迟 + 360ms CSS 过渡的顿挫。
      function isCvSlider(t){
        if (!t || !t.getAttribute) return false;
        if (t.id === 'bmW15eCoverSize' || t.id === 'bmW15eCoverX' || t.id === 'bmW15eCoverY') return true;
        var k = t.getAttribute('data-w22-rng');
        if (k === 'size' || k === 'x' || k === 'y') return true;
        var f = t.getAttribute('data-w18-f');
        return f === 'coverSize' || f === 'coverX' || f === 'coverY';
      }
      window.addEventListener('input', function(e){
        try{
          if (!isCvSlider(e && e.target)) return;
          var st = stEl(); if (!st || !st.classList.contains('on')) return;
          var cov = st.querySelector('.fxs-cover'); if (!cov) return;
          var dRef = D15() && D15().cover; if (!dRef) return;
          markHold(st);
          applyTfLive(st, cov, clamp(num(dRef.x, 0.03), 0, 1), clamp(num(dRef.y, 0.72), 0, 1), clamp(num(dRef.size, 0.24), 0.08, 0.75));
          unholdLater(st, 160);
        }catch(err){}
      }, false);
      window.addEventListener('change', function(e){
        try{
          if (!isCvSlider(e && e.target)) return;
          var st = stEl(); if (!st) return;
          unholdLater(st, 40);
        }catch(err){}
      }, false);
    })();

    // 4) 绘制前守卫（只清理 W24 自己在管的自动通道类，不碰手动子项）
    try{
      var mo = new MutationObserver(function(){
        if (S.inGuardMo) return;
        S.inGuardMo = true;
        try{
          var b = body();
          if (b && b.classList.contains('bm-w21-snap')) b.classList.remove('bm-w21-snap');
          var st = stageEl();
          if (st){
            if (st.classList.contains('w2-hide-ring2d') && !st.classList.contains('bm-w24-ring-off') && !st.classList.contains('bm-w24-ring-fading') && ringOnDom() && partAutoOn('ring') && isLocked('ring') === false){
              st.classList.remove('w2-hide-ring2d');
            }
          }
          if (!S.internal && partAutoOn('cover') && !isLocked('cover')){
            var t = S.target;
            if (t && t.cover && t.cover.show && !t.cover.locked && b && b.classList.contains('bm-w15e-cover-hide')) b.classList.remove('bm-w15e-cover-hide');
          }
        }finally{ S.inGuardMo = false; }
      });
      var st0 = stageEl();
      if (st0) mo.observe(st0, { attributes: true, attributeFilter: ['class'] });
      if (document.body) mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
      S.guardMo = mo;
    }catch(e){ logErr('guardMo', e); }

    // 5) W18 fxcontrol 锁/总开关变化、resize、字体滑条手动输入
    window.addEventListener('bm-fxctl-change', function(){
      if (S.internal || S._inPartAutoApi) return;
      S._lastManualSig = ''; S.needAutoRefresh = true;
      if (S.manualPreset || autoOn()) scheduleGuardAuto('fxctl-change');
    });
    window.addEventListener('resize', function(){
      clearTimeout(S._rsT);
      S._rsT = setTimeout(function(){
        try{
          S._k2Sig = '';
          if (stageEl() && stageEl().classList.contains('bm-ktv2-on')) fitK2(true);
          if (autoOn() || S.manualPreset) runAuto('resize');
          else { syncRingNow(); avoidManualCoverIfOverlap(); }
        }catch(e){}
      }, 180);
    });
    doc.addEventListener('input', function(e){
      try{
        if (e.isTrusted && e.target && e.target.closest){
          if (e.target.closest('#fltPanel, #fxsLyrTools, #bmW15ePanel')){
            var c = (window.__bmLyrBridge && __bmLyrBridge.fx) || {};
            setTimeout(function(){ S.k2ManualFs = (Math.round(num(c.fs, 44)) !== 44); }, 0);
          }
          if (e.target.closest('[data-w22-rng="x"], [data-w22-rng="y"], [data-w22-rng="size"], [data-w18-f="coverSize"], [data-w18-f="coverX"], [data-w18-f="coverY"], #bmW15eCoverSize, #bmW15eCoverX, #bmW15eCoverY')){
            S.inlayManualExit = true;
            if (S.inlayActive) clearInlayState(stageEl(), true);
          }
        }
      }catch(err){}
    }, true);
  }

  /* ===================== 360ms 轻量 watch（只读字段/引用比较，稳态零布局测量） ===================== */
  function manualSigStr(){
    var m = manualObj(), ks = Object.keys(m).sort(), out = [];
    for (var i = 0; i < ks.length; i++){ if (m[ks[i]]) out.push(ks[i]); }
    var d = D15(), extra = '';
    if (d){ for (var j = 0; j < ALL_LOCK_PARTS.length; j++){ var k = ALL_LOCK_PARTS[j]; if (d[k] && d[k].on) extra += k + ':' + JSON.stringify(d[k]) + ';'; } }
    return out.join(',') + '#' + extra + '@' + JSON.stringify(S.partAuto);
  }

  /* 外部手动锁变化同步 partAuto（只改对应子项，绝不动其它子项；本模块内部写入时跳过） */
  function syncPartAutoFromD(){
    if (S.internal || S._inPartAutoApi) return [];
    var d = D15(); if (!d) return [];
    if (!S._dGroupOnInit){
      S._dGroupOnInit = true; S._dGroupOn = {};
      for (var i0 = 0; i0 < PART_AUTO_KEYS.length; i0++){
        var g0 = PART_AUTO_KEYS[i0];
        S._dGroupOn[g0] = g0 === 'ring' ? !!(d.ring && d.ring.on) : !!(d[g0] && d[g0].on);
      }
      return [];
    }
    var changedGroups = [];
    for (var i = 0; i < PART_AUTO_KEYS.length; i++){
      var g = PART_AUTO_KEYS[i];
      var cur = g === 'ring' ? !!(d.ring && d.ring.on) : !!(d[g] && d[g].on);
      var prev = !!S._dGroupOn[g];
      if (cur !== prev){
        S._dGroupOn[g] = cur;
        if (cur && S.partAuto[g] !== false){
          /* 外部（旧下拉/W15E 面板/工具条）刚写入该组手动锁 → 仅该组进入手动挡，保护窗防 200ms 抢跑 */
          S.partAuto[g] = false;
          markManualHold(g, 400);
          saveSettings();
          changedGroups.push(g);
        } else if (!cur && prev && S.partAuto[g] === false && !S._lockEditedInternally){
          /* 外部调用了 resetManual('part')（非公开回贴 preset 路径）→ 恢复该组跟随自动 */
          S.partAuto[g] = true;
          S.partHoldUntil[g] = 0;
          S.partSig[g] = '__d_reset_' + now() + '_' + i;
          saveSettings();
          changedGroups.push(g);
        }
      }
    }
    return changedGroups;
  }

  function watch(){
    if (S.inWatch) return;
    S.inWatch = true;
    try{
      var stEl = stageEl();
      if (S.draggingCover && S.drag && S.drag.at && now() - S.drag.at > 3000){
        S.draggingCover = false; S.drag = null;
        if (stEl) stEl.classList.remove('bm-w24-cv-dragging');
      }
      // 1) 真实主程序切歌检测
      var mk = realMainKey();
      if (mk && mk !== S.lastRealMainKey){
        var prevReal = S.lastRealMainKey;
        S.lastRealMainKey = mk;
        if (mk !== S.trackKey || S.simMode || !prevReal){
          S.simMode = false;
          S.trackKey = mk;
          S.trackMeta = null;
          onTrackChanged(mk, 'main-curKey');
        }
      }

      // 2) 手动 D.cover 外部改动（滑条/按钮）→ 平滑映射进 transform 层（computeCoverTf 内含歌词软避让）
      var d = D15() && D15().cover;
      if (stEl && stEl.classList.contains('bm-w24-cv-own') && d && d.on && !S.draggingCover){
        var dsig = [r2(d.x), r2(d.y), r2(d.size), d.show !== false ? 1 : 0].join(',');
        if (dsig !== S.lastCoverDSig){
          S.lastCoverDSig = dsig;
          var cov = stEl.querySelector('.fxs-cover');
          if (cov) syncCoverFromD(stEl, cov, true);
        }
      } else if (!d || !d.on){ S.lastCoverDSig = ''; }

      // 3) KTV2 手动类存在时确保 k2fix
      if (stEl && stEl.classList.contains('bm-ktv2-on') && S.k2FixEnabled !== false && !stEl.classList.contains('bm-w24-k2fix')) toggleCls(stEl, 'bm-w24-k2fix', true);

      // 4) 自动方案重估：按子签名只应用发生变化的自动子项；手动子项切换不触发其它通道重贴
      var partChg = syncPartAutoFromD();
      var s15 = S15();
      var featObj = (s15 && s15.curKey === effCurKey()) ? s15.lastFeature : null;
      if (!featObj && s15 && s15.lastFeature && S.simMode && s15.curKey === S.trackKey) featObj = s15.lastFeature;
      var la = (s15 && s15.lastApply) || null;
      var laTs = la ? (la.ts || 0) : 0, laSrc = la ? String(la.source || '') : '';
      var mSig = manualSigStr();
      var w21p = S.lastW21Profile;
      try{ if (window.__bmW21Auto && window.__bmW21Auto.get){ var wj = window.__bmW21Auto.get(); w21p = wj ? (wj.profile || '') : ''; } }catch(e){}

      var extApply = !!(laTs && laTs !== S.lastSeenApplyTs && laSrc !== 'w21-auto');
      var sigChanged = S.needAutoRefresh || extApply || (featObj !== S._lastFeatRef) || (mSig !== S._lastManualSig) || (w21p !== S._lastWatchW21Profile);

      if (partChg.length){
        /* partAuto 刚发生变化：只对切回自动的组做局部平滑恢复，切入手动的组保留当前 DOM 不动 */
        var toAutoParts = partChg.filter(function(g){ return partAutoOn(g); });
        if (toAutoParts.length && (autoOn() || S.layoutAuto)){
          var scP = collectScene(), spP = decideFromScene(scP, {});
          applySpec(spP, { trigger: 'part-auto-detect', parts: toAutoParts });
        }
        updateUiState();
      }

      if (sigChanged){
        S.needAutoRefresh = false;
        S._lastFeatRef = featObj;
        S._lastManualSig = mSig;
        S._lastWatchW21Profile = w21p;
        S.lastSeenApplyTs = laTs;
        if (autoOn() && !partChg.length){
          if (w21p) S.lastW21Profile = w21p;
          runAuto('watch');   /* applySpec 内部只调用子签名变化的自动通道，手动锁项全部跳过 */
          if (extApply && s15 && s15.lastApply){
            s15.lastApply = { source: 'w21-auto', key: effCurKey(), fp: s15.curFp || '', ts: laTs, changed: [], skipped: ['w24-managed'], w24: true };
            S.lastSeenApplyTs = laTs;
          }
        }
      }

      // 5) 非自动挡 / 封面手动模式下：实测与歌词重叠才做位置微调，绝不启动 runAuto
      if ((!autoOn() || !partAutoOn('cover')) && stEl && stEl.classList.contains('on')){
        avoidManualCoverIfOverlap();
      }
    }catch(e){ logErr('watch', e); }
    S.inWatch = false;
  }

  /* ===================== 用户偏好持久化（仅存 W24 两个开关，不动用户数据文件） ===================== */
  function loadSettings(){
    try{
      var raw = safeJson(localStorage.getItem(LS_KEY), null);
      if (raw && typeof raw === 'object'){
        if (raw.layoutAuto === false) S.layoutAuto = false;
        if (raw.avoidOn === false) S.avoidOn = false;
        if (raw.intensity != null && isFinite(Number(raw.intensity))) S.intensity = clamp(Math.round(Number(raw.intensity)), 0, 2);
        if (raw.partAuto && typeof raw.partAuto === 'object'){
          PART_AUTO_KEYS.forEach(function(k){ if (typeof raw.partAuto[k] === 'boolean') S.partAuto[k] = raw.partAuto[k]; });
        }
      }
    }catch(e){}
  }
  function saveSettings(){
    try{
      localStorage.setItem(LS_KEY, JSON.stringify({
        v: 1, layoutAuto: !!S.layoutAuto, avoidOn: !!S.avoidOn,
        intensity: clamp(Math.round(num(S.intensity, 1)), 0, 2),
        partAuto: { ring: S.partAuto.ring !== false, bgfx: S.partAuto.bgfx !== false, cover: S.partAuto.cover !== false, lyric: S.partAuto.lyric !== false }
      }));
    }catch(e){}
  }

  function setW18UserLock(subPart, on){
    try{
      var fc = window.__bmFxCtlW18;
      if (!fc) return;
      if (typeof fc.setUserLock === 'function'){ fc.setUserLock(subPart, !!on); return; }
      if (on && typeof fc.markUserLock === 'function') fc.markUserLock(subPart);
    }catch(e){}
  }

  /* 当前 DOM/D 的各组手动快照（写 D 锁时保证视觉零跳变） */
  function snapshotGroupManual(k){
    var w = w15(), dom = {};
    try{ dom = w && w.dom ? (w.dom() || {}) : {}; }catch(e){}
    var d = D15() || {};
    if (k === 'ring'){
      return {
        ring: { on: true, value: ringOnDom() ? (ringStyleDom() || dom.stage || 'mc_ring') : 'off' },
        ringLen: { on: true, value: currentRingLenDom() }
      };
    }
    if (k === 'bgfx'){
      return { bgfx: { on: true, enabled: bgOnDom(), style: bgStyleDom(), alpha: bgAlphaDom(), blend: bgBlendDom() } };
    }
    if (k === 'cover'){
      var dc = d.cover || {};
      var out = { on: true, show: dc.show !== false, x: num(dc.x, 0.03), y: num(dc.y, 0.72), size: num(dc.size, 0.24) };
      if (S.coverTargetRect){
        var st = stageEl(), sr = st ? st.getBoundingClientRect() : null;
        var W = (sr && sr.width) || window.innerWidth || 1280, H = (sr && sr.height) || window.innerHeight || 720;
        out.show = !st || !st.classList.contains('bm-w24-cover-hidden');
        out.x = r4(clamp(S.coverTargetRect.left / W, 0, 1));
        out.y = r4(clamp(S.coverTargetRect.top / H, 0, 1));
        out.size = r4(clamp(S.coverTargetRect.width != null ? S.coverTargetRect.width / W : (S.coverTargetRect.right - S.coverTargetRect.left) / W, 0.08, 0.75));
      }
      return { cover: out };
    }
    if (k === 'lyric'){
      var dl = d.lyric || {};
      return { lyric: { on: true, hide: (typeof dl.hide === 'boolean' && dl.on) ? !!dl.hide : !lyricVisibleDom() } };
    }
    return {};
  }

  /* 切入手动档时清掉 W24 对该通道的自动覆盖类/定时器（不覆盖用户当前 DOM 值） */
  function clearChannelAutoClasses(k){
    var st = stageEl();
    clearPartTimers(k);
    S.seq[k]++;
    S.partSig[k] = '__manual_' + k + '_' + now();
    if (k === 'ring' && st){
      st.classList.remove('bm-w24-ring-off', 'bm-w24-ring-prime', 'bm-w24-ring-fading', 'bm-w24-ring-dip');
      S.ringState = ringOnDom() ? 'on' : 'off';
    } else if (k === 'bgfx' && st){
      st.classList.remove('bm-w24-bg-off', 'bm-w24-bg-prime', 'bm-w24-bg-fading');
      S.bgState = bgOnDom() ? 'on' : 'off';
    } else if (k === 'lyric' && st){
      st.classList.remove('bm-w24-lyric-on', 'bm-w24-lyric-off', 'bm-w24-lyr-swapping');
      S.lyrShownApplied = null;
    }
  }

  /* 清底层 D[sp].on=false 并持久化（不调公开 w.resetManual，避免 81128 立刻 applyPreset 回贴全套预设） */
  function clearDLocksSilently(subParts){
    var dd = D15();
    if (dd) subParts.forEach(function(sp){ if (dd[sp]) dd[sp].on = false; });
    try{
      var liveD = D15() || dd;
      if (liveD) localStorage.setItem('bm_w15e_autopreset_manual_v1', JSON.stringify(Object.assign({ v: 1 }, liveD)));
    }catch(e){}
    var w = w15();
    try{ if (w && typeof w._reloadPrefs === 'function') w._reloadPrefs(); }catch(e){ logErr('reloadPrefsAfterUnlock', e); }
    subParts.forEach(function(sp){ setW18UserLock(sp, false); });
  }

  function setPartAuto(part, on, opts){
    opts = opts || {};
    if (part === 'all') return setAllPartAuto(on);
    var k = partGroup(part);
    if (PART_AUTO_KEYS.indexOf(k) < 0) return false;
    on = !!on;
    var prev = S.partAuto[k] !== false;
    S.partAuto[k] = on;
    if (k === 'cover' && on) S.inlayManualExit = false;
    saveSettings();

    S._inPartAutoApi = true;
    try{
      var subParts = GROUP_PARTS[k] || [k];
      if (!on){
        /* 切到手动：把当前有效值快照写进 D（保留手动参数同步持久化），W15-E/W21 原有 manualPart 守卫自然跳过 */
        var snap = snapshotGroupManual(k);
        var w = w15();
        S.internal = true;
        try{
          subParts.forEach(function(sp){
            if (w && typeof w.setManual === 'function' && snap[sp]) w.setManual(sp, snap[sp]);
          });
        }finally{ S.internal = false; }
        subParts.forEach(function(sp){ setW18UserLock(sp, true); });
        markManualHold(k, 400);
        if (k === 'ring') S._dGroupOn && (S._dGroupOn.ring = true);
        clearChannelAutoClasses(k);
      } else {
        /* 切回自动：清该项 D 手动锁与 W.ul（不回贴全套 preset），并立即按当前场景平滑应用该子项一次 */
        clearDLocksSilently(subParts);
        subParts.forEach(function(sp){ S.partHoldUntil[sp] = 0; });
        S.partHoldUntil[k] = 0;
        if (k === 'ring'){ S.partHoldUntil.ringLen = 0; if (S._dGroupOn) S._dGroupOn.ring = false; }
        else if (S._dGroupOn) S._dGroupOn[k] = false;
        clearPartTimers(k);
        S.seq[k]++;
        S.partSig[k] = '__auto_reset_' + k + '_' + now();
        S.partSig.stageBg = '';
        S.targetSig = '';
        var sc = collectScene(), spc = decideFromScene(sc, {});
        /* 确保目标通道子签名必定与失效占位不同 → 立即对该子项 apply*Transition 一次 */
        applySpec(spc, { trigger: 'part-auto:' + k, parts: [k] });
      }
    }finally{
      S._inPartAutoApi = false;
    }
    S._lastManualSig = manualSigStr();
    updateUiState();
    try{ window.dispatchEvent(new CustomEvent('bm25-partauto-change', { detail: { part: k, auto: on, partAuto: clone(S.partAuto) } })); }catch(e){}
    return S.partAuto[k] !== false;
  }

  function setAllPartAuto(on){
    on = !!on;
    PART_AUTO_KEYS.forEach(function(k){ setPartAuto(k, on); });
    S.targetSig = '';
    updateUiState();
    return clone(S.partAuto);
  }

  function setIntensity(v){
    S.intensity = clamp(Math.round(num(v, 1)), 0, 2);
    S.inlayManualExit = false;
    saveSettings();
    /* 不重置 manualPreset，不重置手动锁/partAuto；只重算自动分支候选并按子签名增量应用自动子项 */
    if (!S.manualPreset && S.layoutAuto && anyAutoPart()){
      var scene = collectScene();
      var spec = decideFromScene(scene, { forceAuto: true });
      applySpec(spec, { trigger: 'intensity' });
    } else {
      applyBeatFromSpec(computeBeatAutoSpecStandalone());
      S.targetSig = '';
      try{ syncRingInlay('intensity'); }catch(e){}
    }
    updateUiState();
    try{ window.dispatchEvent(new CustomEvent('bm25-intensity-change', { detail: { intensity: S.intensity } })); }catch(e){}
    return S.intensity;
  }
  function computeBeatAutoSpecStandalone(){
    var wp = S.lastW21Profile || '';
    return { beatAuto: computeBeatAutoSpec(wp, (!S.manualPreset ? S.intensity : 1), !S.manualPreset, (S.lastRich && S.lastRich.action) || 'full') };
  }

  function setPreset(id, opts){
    opts = opts || {};
    if (!id || id === 'auto'){
      S.manualPreset = '';
      S.modeManual = false;
      var scene0 = collectScene();
      var spec0 = decideFromScene(scene0, { forceAuto: true });
      var r0 = applySpec(spec0, { trigger: 'user-auto-layout' });
      updateUiState();
      return { ok: true, preset: spec0.presetId, auto: true, transitionId: r0.transitionId };
    }
    if (!PRESETS[id]) return { ok: false, error: 'unknown-preset', id: id };
    S.manualPreset = id;
    S.modeManual = false;
    // 手动选预设：无论自动总开关开或关都立即生效，且走过渡引擎（平滑动画）；各维度仍尊重 D.* 手动锁
    var scene = collectScene();
    var spec = decideFromScene(scene, {});
    var r = applySpec(spec, { trigger: (opts.manual === false ? 'api' : 'manual') + '-preset:' + id });
    updateUiState();
    return { ok: true, preset: id, transitionId: r.transitionId, changed: r.changed };
  }

  function setLayoutAuto(on){
    S.layoutAuto = !!on;
    saveSettings();
    S.needAutoRefresh = true;
    if (S.layoutAuto && !S.manualPreset && autoOn()) runAuto('layout-auto-on');
    updateUiState();
    return S.layoutAuto;
  }
  function setAvoid(on){
    S.avoidOn = !!on;
    saveSettings();
    // 立即按当前布局/自动重算一次（开启时避让，关闭时回到预设默认构图），走平滑过渡
    var scene = collectScene();
    var spec = decideFromScene(scene, {});
    applySpec(spec, { trigger: 'avoid-toggle' });
    if (on) scheduleManualCoverAvoid(40);
    updateUiState();
    return S.avoidOn;
  }

  /* ===================== 注入 W21「🎨 自动风格」弹窗的 W24 卡片 ===================== */
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[c]; }); }

  function ensureCardEl(){
    if (S.cardEl) return S.cardEl;
    var exist = $('bmW24StageCard');
    if (exist){ S.cardEl = exist; return exist; }
    var card = document.createElement('div');
    card.className = 'w21-card w24-card bm-w24-ui';
    card.id = 'bmW24StageCard';
    card.setAttribute('data-w24-card', '1');
    var bh = '';
    bh += '<div class="w21-ct">🎛 舞台布局与自动避让（W24） <span class="w21-tag" id="bmW24CurLayout">—</span></div>';
    bh += '<div class="w24-pgrid" id="bmW24PGrid">';
    bh += '<button type="button" class="w24-pbtn w24-auto-btn" data-w24-preset="auto"><span>✨ 自动推荐布局</span></button>';
    for (var i = 0; i < PRESET_ORDER.length; i++){
      var p = PRESETS[PRESET_ORDER[i]];
      bh += '<button type="button" class="w24-pbtn" data-w24-preset="' + p.id + '" title="' + esc(p.desc) + '"><span>' + esc(p.short) + '</span><small>' + esc(p.label) + '</small></button>';
    }
    bh += '</div>';
    bh += '<div class="w24-reason" id="bmW24AesReason">等待画面特征…</div>';
    bh += '<div class="w24-ilabel" id="bmW24IntensityLabel">自动挡画面强度（仅作用于自动子项，手动锁不动）</div>';
    bh += '<div class="w24-igrid" id="bmW24IntensityRow">';
    bh += '<button type="button" class="w24-pbtn" data-w24-intensity="0" title="收起环绕与背景律动，封面缩为简洁小角标，动次打次自动联动关闭">低（收敛）</button>';
    bh += '<button type="button" class="w24-pbtn" data-w24-intensity="1" title="默认标准自动推荐行为">标准</button>';
    bh += '<button type="button" class="w24-pbtn" data-w24-intensity="2" title="更积极开启环绕与轻背景律动（保留硬字幕/内嵌画面避让）">高（丰富）</button>';
    bh += '</div>';
    bh += '<label class="w21-chk"><input type="checkbox" id="bmW24AutoChk"> 自动按画面识别切换舞台布局（手动锁项不改）</label>';
    bh += '<label class="w21-chk"><input type="checkbox" id="bmW24AvoidChk"> 封面与人物/内嵌元素/硬字幕及可见歌词避让（含手动模式）</label>';
    bh += '<label class="w21-chk"><input type="checkbox" id="bmStageAvoidChk"> 画面优先：画面已有歌词/律动或美术够丰富就不叠加特效，画面素才加（自动避让）</label>';
    bh += '<label class="w21-chk"><input type="checkbox" id="bmStageAvoidForceChk"> 始终开启增强（忽略画面丰度，仍保留手动锁与硬场景约束）</label>';
    bh += '<span class="w24-avrow">艺术字/书法/竖排字幕检测灵敏度：<select id="bmStageAvoidSens"><option value="0.35">低</option><option value="0.5">中</option><option value="0.65">高</option></select> · 曲风只决定「加什么」，不决定「加不加」</span>';
    bh += '<label class="w21-chk"><input type="checkbox" id="bmStageGenreChk"> 按音乐风格选舞台（古风·戏腔 / 电音·DJ / K歌·翻唱 / 说唱 / 纯音乐 / 抒情 / 长混剪）</label>';
    bh += '<span class="w24-gnote">优先级：手动锁定 ＞ 硬场景约束（内嵌唱片/方封/频谱/低清/竖屏/纯K歌/硬字幕）＞ 画面丰度（已有歌词/律动/画面丰富就不加）＞ 曲风微调（只在决定要加时挑舞台与强度）＞ 默认。可在「MCP/大模型 → 舞台风格」里覆盖单风格映射。</span>';
    card.innerHTML = bh;
    card.addEventListener('click', function(e){
      var ib = e.target && e.target.closest ? e.target.closest('[data-w24-intensity]') : null;
      if (ib && card.contains(ib)){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        setIntensity(ib.getAttribute('data-w24-intensity'));
        return;
      }
      var t = e.target && e.target.closest ? e.target.closest('[data-w24-preset]') : null;
      if (!t || !card.contains(t)) return;
      try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
      var id = t.getAttribute('data-w24-preset');
      setPreset(id, { manual: true });
    }, false);
    card.addEventListener('change', function(e){
      var t = e.target; if (!t || !t.id) return;
      if (t.id === 'bmW24AutoChk'){ setLayoutAuto(!!t.checked); }
      else if (t.id === 'bmW24AvoidChk'){ setAvoid(!!t.checked); }
      else if (t.id === 'bmStageAvoidChk'){
        try{
          if (window.__bmStageAvoid && window.__bmStageAvoid.setConfig) window.__bmStageAvoid.setConfig({ enabled: !!t.checked });
          if (window.__bmStageAuto && window.__bmStageAuto.reapply && window.__bmStageAuto.get && !window.__bmStageAuto.get().manualPreset) window.__bmStageAuto.reapply();
        }catch(e){}
      }
      else if (t.id === 'bmStageAvoidForceChk'){
        try{
          if (window.__bmStageAvoid && window.__bmStageAvoid.setConfig) window.__bmStageAvoid.setConfig({ forceEnhance: !!t.checked });
          if (window.__bmStageAuto && window.__bmStageAuto.reapply && window.__bmStageAuto.get && !window.__bmStageAuto.get().manualPreset) window.__bmStageAuto.reapply();
        }catch(e){}
      }
      else if (t.id === 'bmStageAvoidSens'){
        try{
          if (window.__bmStageAvoid && window.__bmStageAvoid.setConfig) window.__bmStageAvoid.setConfig({ sensitivity: Number(t.value) });
          if (window.__bmStageAuto && window.__bmStageAuto.reapply && window.__bmStageAuto.get && !window.__bmStageAuto.get().manualPreset) window.__bmStageAuto.reapply();
        }catch(e){}
      }
      else if (t.id === 'bmStageGenreChk'){
        try{
          if (window.__bmStageGenre && window.__bmStageGenre.setConfig) window.__bmStageGenre.setConfig({ enabled: !!t.checked });
          if (window.__bmStageAuto && window.__bmStageAuto.reapply && window.__bmStageAuto.get && !window.__bmStageAuto.get().manualPreset) window.__bmStageAuto.reapply();
        }catch(e){}
      }
    }, false);
    S.cardEl = card;
    return card;
  }

  function attachCard(){
    try{
      var pop = $('bmW21AutoPop');
      if (!pop) return false;
      var card = ensureCardEl();
      S.injectingCard = true;
      try{
        if (card.parentNode !== pop || pop.lastElementChild !== card){
          // 放在「分项手动覆盖」卡片之后（若有），否则追加到末尾；避免被 W21 renderPop 覆盖丢失
          pop.appendChild(card);
        }
      }finally{ S.injectingCard = false; }
      if (!S.cardMo){
        try{
          S.cardMo = new MutationObserver(function(){
            if (S.injectingCard) return;
            var p = $('bmW21AutoPop');
            if (p && S.cardEl && S.cardEl.parentNode !== p) attachCard();
          });
          S.cardMo.observe(pop, { childList: true });
        }catch(e){}
      }
      updateUiState();
      return true;
    }catch(e){ logErr('attachCard', e); return false; }
  }

  function updateUiState(){
    try{
      var card = S.cardEl;
      if (!card || !card.isConnected) return;
      var t = S.target;
      var labEl = $('bmW24CurLayout'), rEl = $('bmW24AesReason');
      if (labEl){
        var txt = S.manualPreset ? ('手动 · ' + (t ? t.presetLabel : S.manualPreset)) : (t ? t.presetLabel : '自动推荐');
        if (!autoOn() && !S.manualPreset) txt += '（自动已关）';
        if (labEl.textContent !== txt) labEl.textContent = txt;
      }
      if (rEl){
        var lines = [];
        var rs = (S.reasons || []).slice(0, 3), as = (S.avoidReasons || []).slice(0, 3);
        for (var i = 0; i < rs.length; i++) lines.push('· ' + rs[i]);
        for (var j = 0; j < as.length; j++) lines.push('· 避让：' + as[j]);
        var html = '<b>审美依据</b>（当前布局 ' + esc(t ? t.presetId : '—') + '）：<br>' + lines.map(esc).join('<br>');
        if (rEl.innerHTML !== html) rEl.innerHTML = html;
      }
      var btns = card.querySelectorAll('[data-w24-preset]');
      for (var b = 0; b < btns.length; b++){
        var id = btns[b].getAttribute('data-w24-preset');
        var on = (id === 'auto') ? !S.manualPreset : (S.manualPreset === id);
        if (btns[b].classList.contains('on') !== on) btns[b].classList.toggle('on', on);
      }
      var ibs = card.querySelectorAll('[data-w24-intensity]');
      for (var ii = 0; ii < ibs.length; ii++){
        var ion = Number(ibs[ii].getAttribute('data-w24-intensity')) === S.intensity;
        if (ibs[ii].classList.contains('on') !== ion) ibs[ii].classList.toggle('on', ion);
        ibs[ii].setAttribute('aria-pressed', ion ? 'true' : 'false');
      }
      var ac = $('bmW24AutoChk'), vc = $('bmW24AvoidChk');
      if (ac && ac.checked !== S.layoutAuto) ac.checked = S.layoutAuto;
      if (vc && vc.checked !== S.avoidOn) vc.checked = S.avoidOn;
      var gc = $('bmStageGenreChk');
      if (gc){
        var ge = true;
        try{ if (window.__bmStageGenre && window.__bmStageGenre.isEnabled) ge = !!window.__bmStageGenre.isEnabled(); }catch(e){ ge = true; }
        if (gc.checked !== ge) gc.checked = ge;
      }
      try{ if (window.__bmStageAvoid && typeof window.__bmStageAvoid.syncUi === 'function') window.__bmStageAvoid.syncUi(); }catch(e){}
    }catch(e){}
  }

  function wrapW21Ui(){
    var W = window.__bmW21Auto;
    if (!W) return false;
    ['open', 'toggle'].forEach(function(k){
      if (typeof W[k] === 'function' && !W[k].__w24){
        var orig = W[k];
        var wr = function(){ var r = orig.apply(this, arguments); try{ attachCard(); updateUiState(); }catch(e){} return r; };
        wr.__w24 = true;
        W[k] = wr;
      }
    });
    return true;
  }

  /* ===================== 对外公开 API（含供 K歌重做选用的 applyPresetTo 与 CSS 变量） ===================== */
  function liveRectOf(el, sr){
    if (!el) return null;
    var r = el.getBoundingClientRect();
    return { left: r1(r.left - sr.left), top: r1(r.top - sr.top), right: r1(r.right - sr.left), bottom: r1(r.bottom - sr.top), width: r1(r.width), height: r1(r.height) };
  }
  function getState(){
    var st = stageEl();
    var sr = st ? st.getBoundingClientRect() : { left: 0, top: 0, width: window.innerWidth || 1280, height: window.innerHeight || 720 };
    var t = S.target;
    var cov = st ? st.querySelector('.fxs-cover') : null;
    var wrap = $('bm16FsCoverWrap');
    var fxC = $('fxCanvas'), bgC = $('fxBgArtCanvas'), txt = $('fxStageText');
    function csOf(el, prop){ try{ return el ? getComputedStyle(el)[prop] : ''; }catch(e){ return ''; } }
    var k2 = null;
    if (st && st.classList.contains('bm-ktv2-on')) k2 = fitK2(false);
    else k2 = S.k2Metrics ? clone(S.k2Metrics) : null;

    return {
      version: VERSION, ready: S.ready,
      bmDurBase: csOf(rootEl(), '--bm-dur-base'), bmDurSlow: csOf(rootEl(), '--bm-dur-slow'), motionBodyCls: body() ? String(body().className) : '',
      auto: autoOn(), layoutAuto: S.layoutAuto, avoidOn: S.avoidOn,
      intensity: S.intensity, partAuto: clone(S.partAuto),
      manualPreset: S.manualPreset || '', modeManual: S.modeManual,
      transitionId: S.transitionId, targetSig: S.targetSig,
      preset: t ? t.presetId : '', presetLabel: t ? t.presetLabel : '', mode: t ? t.mode : '', w21Profile: t ? t.w21Profile : '',
      cover: {
        show: t ? t.cover.show : true, style: t ? t.cover.style : 'plain',
        left: t ? t.cover.left : 0, top: t ? t.cover.top : 0, size: t ? t.cover.size : 0.2, zone: t ? t.cover.zone : '',
        locked: t ? t.cover.locked : isLocked('cover'),
        rect: liveRectOf(cov, sr), wrapRect: liveRectOf(wrap, sr), targetRect: S.coverTargetRect ? clone(S.coverTargetRect) : null,
        wrapOpacity: csOf(wrap, 'opacity'), coverOpacity: csOf(cov, 'opacity'),
        display: csOf(cov, 'display'), wrapDisplay: csOf(wrap, 'display'), visibility: csOf(wrap, 'visibility'),
        covParent: cov && cov.parentNode ? (cov.parentNode.id || cov.parentNode.tagName) : '',
        wrapTransform: csOf(wrap, 'transform'), wrapTransDur: csOf(wrap, 'transitionDuration'),
        covMarginLeft: csOf(cov, 'marginLeft'), cvVarTx: st ? st.style.getPropertyValue('--w24-cv-tx') : '',
        tf: S._lastCoverTf ? clone(S._lastCoverTf) : null
      },
      ring: {
        on: t ? t.ring.on : null, style: t ? t.ring.style : '', len: t ? t.ring.len : null,
        state: S.ringState, locked: t ? t.ring.locked : isLocked('ring'), lenLocked: t ? t.ring.lenLocked : isLocked('ringLen'),
        canvasOpacity: csOf(fxC, 'opacity'), canvasDisplay: csOf(fxC, 'display'), canvasVisibility: csOf(fxC, 'visibility'),
        domRingOn: ringOnDom(), domRingStyle: ringStyleDom()
      },
      bgfx: {
        on: t ? t.bgfx.on : null, style: t ? t.bgfx.style : '', alpha: t ? t.bgfx.alpha : 0,
        state: S.bgState, locked: t ? t.bgfx.locked : isLocked('bgfx'),
        canvasOpacity: csOf(bgC, 'opacity'), canvasDisplay: csOf(bgC, 'display'), domBgOn: bgOnDom(), domBgStyle: bgStyleDom()
      },
      stageBg: t ? t.stageBg : '', stageBgDom: ($('fxBgModeSel') && $('fxBgModeSel').value) || '',
      lyric: {
        show: t ? t.lyric.show : null, mode: t ? t.lyric.mode : currentDomLyricMode(), domMode: currentDomLyricMode(),
        fontPx: t ? t.lyric.fsPx : 0, scale: t ? t.lyric.scale : 1, lyrBottomPx: t ? t.lyric.lyrBottomPx : 0,
        locked: t ? t.lyric.locked : isLocked('lyric'), modeLocked: t ? t.lyric.modeLocked : false,
        opacity: csOf(txt, 'opacity'), display: csOf(txt, 'display'), visibility: csOf(txt, 'visibility'),
        stageKtv2: !!(st && st.classList.contains('bm-ktv2-on')),
        k2fixOn: !!(st && st.classList.contains('bm-w24-k2fix'))
      },
      ktv2: k2,
      reasons: S.reasons.slice(), avoidReasons: S.avoidReasons.slice(),
      avoidance: S.lastAvoidInfo ? clone(S.lastAvoidInfo) : null,
      manualLocks: manualObj(),
      timersPending: S.timers.length,
      rafActive: !!(S.trackRaf || S.trackActive),
      trackFrames: S.trackFrames,
      history: S.hist.slice(-80),
      stats: clone(S.stats),
      errors: ERR.slice()
    };
  }

  /* K歌重做 / 任意宿主容器选用：只写 CSS 变量与 data 属性，不改按钮或 DOM 结构 */
  function applyPresetTo(host, presetOrId){
    var p = (typeof presetOrId === 'string') ? getPreset(presetOrId) : clone(presetOrId);
    if (!p || !p.id) return { ok: false, reason: 'unknown-preset' };
    var vars = {
      '--bm-w24-cover-show': p.coverShow ? '1' : '0',
      '--bm-w24-cover-style': String(p.coverStyle || 'plain'),
      '--bm-w24-cover-left': String(r2(p.coverPos.left)),
      '--bm-w24-cover-top': String(r2(p.coverPos.top)),
      '--bm-w24-cover-size': String(r2(p.coverSize)),
      '--bm-w24-ring-on': p.ring.on ? '1' : '0',
      '--bm-w24-ring-len': String(p.ring.len),
      '--bm-w24-ring-strength': String(p.ring.strength),
      '--bm-w24-bgfx-on': p.bgfx.on ? '1' : '0',
      '--bm-w24-bgfx-style': String(p.bgfx.style || 'wmp_bars_waves'),
      '--bm-w24-bgfx-alpha': String(r2(p.bgfx.alpha / 100)),
      '--bm-w24-lyric-show': p.lyricShow ? '1' : '0',
      '--bm-w24-lyric-scale': String(p.lyricFont.scale),
      '--bm-w24-lyric-mode': String(p.lyricMode),
      '--bm-w24-dur': 'var(--bm-dur-slow, 360ms)',
      '--bm-w24-ease': 'var(--bm-ease, cubic-bezier(.22,.72,.24,1))'
    };
    var attrs = { 'data-bm-w24-preset': p.id, 'data-bm-w24-lyric-mode': p.lyricMode };
    var el = host;
    if (typeof host === 'string'){ try{ el = document.querySelector(host); }catch(e){ el = null; } }
    if (el && el.style){
      for (var k in vars){ if (vars.hasOwnProperty(k)) el.style.setProperty(k, vars[k]); }
      for (var a in attrs){ if (attrs.hasOwnProperty(a)) el.setAttribute(a, attrs[a]); }
    }
    return {
      ok: true, appliedToDom: !!(el && el.style), presetId: p.id, presetLabel: p.label,
      vars: vars, attrs: attrs,
      dims: {
        coverShow: p.coverShow, coverStyle: p.coverStyle, coverPos: clone(p.coverPos), coverSize: p.coverSize,
        ring: clone(p.ring), bgfx: clone(p.bgfx), lyricShow: p.lyricShow, lyricMode: p.lyricMode, lyricFont: clone(p.lyricFont)
      },
      note: '宿主可读取这些 CSS 变量映射自身封面/歌词/画布显隐与几何（transition: transform/opacity var(--bm-w24-dur) var(--bm-w24-ease)），本接口不新增或修改任何按钮。'
    };
  }

  function decidePreview(features, meta){
    meta = meta || {};
    var key = String(meta.key || 'preview');
    var prevSim = S.simMode, prevKey = S.trackKey, prevMeta = S.trackMeta;
    S.simMode = true; S.trackKey = key; S.trackMeta = meta;
    if (features) featCacheStore(key, features, meta);
    try{
      var scene = collectScene();
      return decideFromScene(scene, { forceAuto: !meta.presetId });
    }finally{
      S.simMode = prevSim; S.trackKey = prevKey; S.trackMeta = prevMeta;
    }
  }

  window.__bmStageAuto = {
    version: VERSION,
    get ready(){ return S.ready; },
    presets: PRESET_ORDER.slice(),
    presetTable: clone(PRESETS),
    profileMap: clone(W21_TO_W24),
    getPresets: function(){ return clone(PRESETS); },
    get: getState,
    getStats: function(){ var s = clone(S.stats) || {}; s.errors = ERR.slice(); s.histLen = S.hist.length; return s; },
    setPreset: setPreset,
    selectPreset: setPreset,
    setAutoPreset: function(){ return setPreset('auto'); },
    setLayoutAuto: setLayoutAuto,
    setAvoid: setAvoid,
    setIntensity: setIntensity,
    getIntensity: function(){ return S.intensity; },
    setPartAuto: setPartAuto,
    setAllPartAuto: setAllPartAuto,
    isPartAuto: function(part){ return partAutoOn(part); },
    getPartAuto: function(part){ return part ? partAutoOn(part) : clone(S.partAuto); },
    avoidLyricRectOnly: avoidLyricRectOnly,
    ringInlayKind: ringInlayKind,
    syncRingInlay: syncRingInlay,
    getInlayState: getInlayState,
    avoidManualCover: function(){ return commitManualCoverAvoid({ force: true }); },
    syncCoverNow: function(){ var st = stageEl(), els = coverEls(); return (st && els) ? syncCoverFromD(st, els.cov, false) : false; },
    direct: function(trigger){ return S.manualPreset ? setPreset(S.manualPreset, { manual: false }) : runAuto(trigger || 'direct'); },
    reapply: function(){ S.targetSig = ''; return S.manualPreset ? setPreset(S.manualPreset, { manual: false }) : runAuto('force-reapply'); },
    trackSwitch: trackSwitch,
    simulateTrack: trackSwitch,
    notifyTrack: trackSwitch,
    notifyScene: notifyScene,
    feedFeatures: notifyScene,
    mapBox: mapBoxPublic,
    choosePlacement: choosePlacement,
    collision: collisionSnapshot,
    fitK2: fitK2,
    decidePreview: decidePreview,
    applyPresetTo: applyPresetTo,
    _setK2Fix: function(on){ S.k2FixEnabled = !!on; var st = stageEl(); if (!on && st) st.classList.remove('bm-w24-k2fix'); S._k2Sig = ''; if (on && st && st.classList.contains('bm-ktv2-on')) fitK2(true); return S.k2FixEnabled !== false; },
    getStageDecision: function(){
      var g = null; try{ g = (window.__bmStageGenre && typeof window.__bmStageGenre.getLast === 'function') ? window.__bmStageGenre.getLast() : null; }catch(e){ g = null; }
      var r = S.lastRich || null;
      var av = null; try{ av = (window.__bmStageAvoid && typeof window.__bmStageAvoid.getConfig === 'function') ? window.__bmStageAvoid.getConfig() : null; }catch(e){ av = null; }
      var t = S.target || {};
      var pl = currentDomLyricMode();
      var rs = []; if (r && r.reasons && r.reasons.length) rs = rs.concat(r.reasons.slice(0, 2)); if (g && g.reasons && g.reasons.length) rs = rs.concat(g.reasons); if (S.reasons && S.reasons.length) rs = rs.concat(S.reasons.slice(0, 8));
      var act = (r && r.action) || 'full';
      return {
        style: g ? (g.genre || '') : '', styleLabel: g ? (g.label || '') : '',
        layout: t.presetId || '', layoutLabel: t.presetLabel || '', preset: t.presetId || '', chosenPreset: t.presetId || '',
        w21Profile: t.w21Profile || '', confidence: g ? (g.confidence || 0) : 0,
        genreStages: g ? (g.stage || '') : '', stageLabel: g ? (g.stageLabel || '') : '',
        applied: g ? !!g.applied : false, blockedBy: g ? (g.blockedBy || '') : '',
        enabled: g ? !!g.enabled : false, lowConfidence: g ? !!g.lowConfidence : true, llmSuggested: g ? !!g.llmSuggested : false,
        llmNote: g ? (g.llmNote || '') : '', manualPreset: S.manualPreset || '',
        /* W51 画面丰度主导字段 */
        richness: r ? (r.richness || '') : '', richnessLabel: r ? (r.richnessLabel || '') : '', richnessScore: r ? (r.richnessScore || 0) : 0,
        hasLyrics: r ? !!r.hasLyrics : false, lyricConf: r ? (r.lyricConf || 0) : 0, lyricSource: r ? (r.lyricSource || 'none') : 'none',
        hasRhythm: r ? !!r.hasRhythm : false, rhythmScore: r ? (r.rhythmScore || 0) : 0, rhythmSource: r ? (r.rhythmSource || 'none') : 'none',
        busy: r ? !!r.busy : false, busyScore: r ? (r.busyScore || 0) : 0, dynamicScore: r ? (r.dynamicScore || 0) : 0,
        action: act, actionReason: r ? (r.actionReason || '') : 'no-assessment',
        avoidEnabled: av ? !!av.enabled : false, avoidForce: av ? !!av.forceEnhance : false, avoidSensitivity: av ? av.sensitivity : 0.5,
        avoidVotes: r ? (r.votes || null) : null, probe: r ? (r.probe || null) : null, probeStatus: r ? (r.probeStatus || '') : '',
        summary: r ? (r.summary || '') : '', avoidLLM: av ? !!av.allowLLM : false,
        auto: autoOn(), layoutAuto: !!S.layoutAuto, intensity: S.intensity, lyricMode: pl,
        key: (g && g.key) ? g.key : (r ? (r.key || '') : ''), title: (g && g.title) ? g.title : (r ? (r.title || '') : ''),
        reasons: rs.slice(0, 10), avoidReasons: (S.avoidReasons || []).slice(0, 4), at: Date.now()
      };
    },
    openPanel: function(){ try{ if (window.__bmW21Auto && __bmW21Auto.open){ __bmW21Auto.open(); attachCard(); } }catch(e){} return !!$('bmW24StageCard'); },
    _clearTimers: clearSeqTimers,
    _fitK2: fitK2
  };

  /* ===================== 初始化（幂等 + 有界重试依赖包装，无额外常驻定时器） ===================== */
  function init(){
    if (S.ready) return;
    S.ready = true;
    loadSettings();
    var st = stageEl();
    if (st){ st.classList.add('bm-w24-geom', 'bm-w24-cv-own'); }
    syncDurVarsOnStage();
    S.lyrModeApplied = currentDomLyricMode();
    // 把初始画布/歌词状态纳入引擎视野（不改动现有开关，仅确保后续切换有过渡基准）
    S.ringState = ringOnDom() ? 'on' : 'off';
    if (S.ringState === 'off' && st && partAutoOn('ring')) st.classList.add('bm-w24-ring-off');
    S.bgState = bgOnDom() ? 'on' : 'off';
    if (S.bgState === 'off' && st && partAutoOn('bgfx')) st.classList.add('bm-w24-bg-off');
    try{ window.__bmAvoidFsLyric = avoidLyricRectOnly; }catch(e){}
    try{ syncPartAutoFromD(); }catch(e){}

    installDomGuards();
    wrapW15Apis();
    wrapW2Select();
    wrapW21Ui();
    try{ if (window.BmLyricCore && BmLyricCore.registerRenderer) BmLyricCore.registerRenderer('bmW24K2Guard', k2GuardTick); }catch(e){}
    try{ attachCard(); }catch(e){}

    // 依赖晚就绪有界补包（150ms × 最多 40 次，全部就绪即终止；一次性自终止链，非常驻）
    var bootTry = 0;
    function bootMore(){
      bootTry++;
      var okW15 = wrapW15Apis(), okW2 = wrapW2Select(), okUi = wrapW21Ui();
      try{
        if (window.BmLyricCore && BmLyricCore.registerRenderer && !BmLyricCore.renderers.bmW24K2Guard){
          BmLyricCore.registerRenderer('bmW24K2Guard', k2GuardTick);
        }
      }catch(e){}
      try{ attachCard(); }catch(e){}
      if (okW15 && okW2 && okUi && bootTry >= 2) return;
      if (bootTry < 40) setTimeout(bootMore, 150);
    }
    setTimeout(bootMore, 150);

    // 初始自动定稿：仅当 500ms 内还没有任何手动/测试切换（transitionId 仍为 0）时才跑，绝不覆盖用户操作
    setTimeout(function(){
      try{
        if (S.transitionId === 0 && !S.manualPreset && autoOn()){
          runAuto('init');
        }
      }catch(e){}
      syncRingNow();
    }, 500);

    S.watchTimer = setInterval(function(){ try{ watch(); }catch(e){} }, 360);
    setTimeout(function(){ try{ attachCard(); syncRingNow(); }catch(e){} }, 900);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ init(); }, { once: true });
  else init();
})();
