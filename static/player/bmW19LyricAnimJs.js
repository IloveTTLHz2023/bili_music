
(function(){
  'use strict';
  if (window.__bmW19LyricAnimInit) return;
  window.__bmW19LyricAnimInit = true;

  var ALIAS = { up:'fade', zoom:'fade', zoom_in:'fade', 'zoom-in':'fade', neon:'blur', wave:'rise', 'char-rise':'rise', down:'rise', 'zoom-out':'rise', 'char-bounce':'rise', typewriter:'fade', 'push_x':'slide', 'push-x':'slide', pan:'slide', flip:'slide', blur:'blur', rise:'rise', fade:'fade', slide:'slide', none:'none', off:'none' };
  var VALID = { fade:1, rise:1, blur:1, slide:1, none:1 };
  var EASE = 'cubic-bezier(.22,.75,.24,1)';
  var EASE_OUT = 'cubic-bezier(.16,1,.3,1)';
  var DEFAULT_DUR = 440, DEFAULT_STRENGTH = 60;
  var MK_MANUAL = 'bm_w19_k2_next_manual';
  var MANUAL_MEM = false;

  function readLsVal(key){
    try{
      var raw = localStorage.getItem(key);
      if (raw == null || raw === '') return null;
      try{ return JSON.parse(raw); }catch(e){ return String(raw).replace(/^"|"$/g, ''); }
    }catch(e){ return null; }
  }
  function w15dAnim(){
    try{ var w = window.__bmW15D; return (w && w.anim) ? w.anim : null; }catch(e){ return null; }
  }
  function normMode(raw){
    var s = String(raw == null ? '' : raw);
    if (ALIAS[s]) s = ALIAS[s];
    return VALID[s] ? s : 'fade';
  }
  function curMode(override){
    if (override != null && override !== ''){ return normMode(override); }
    var a = w15dAnim();
    if (a && typeof a.mode === 'function'){ try{ return normMode(a.mode()); }catch(e){} }
    var v = readLsVal('bm_fx_lyric_anim');
    return normMode(v == null ? 'fade' : v);
  }
  function curDur(){
    var a = w15dAnim();
    if (a && typeof a.dur === 'function'){
      try{ var v0 = Number(a.dur()); if (isFinite(v0) && v0 > 0) return Math.max(200, Math.min(1200, v0)); }catch(e){}
    }
    var v = Number(readLsVal('bm_fx_lyric_dur'));
    if (!isFinite(v) || v <= 0) v = DEFAULT_DUR;
    return Math.max(200, Math.min(1200, v));
  }
  function curStrength(){
    var a = w15dAnim();
    if (a && typeof a.strength === 'function'){
      try{ var v0 = Number(a.strength()); if (isFinite(v0)) return Math.max(0, Math.min(1, v0)); }catch(e){}
    }
    var v = Number(readLsVal('bm_fx_lyric_fx'));
    if (!isFinite(v) || v < 0) v = DEFAULT_STRENGTH;
    return Math.max(0, Math.min(100, v)) / 100;
  }
  function motionState(){
    var a = w15dAnim();
    if (a && typeof a.motion === 'function'){
      try{ var r = a.motion(); if (r && typeof r === 'object' && ('off' in r || 'reduced' in r)) return { off: !!r.off, reduced: !!r.reduced }; }catch(e){}
    }
    try{
      var mt = window.__bmMotionTheme;
      if (mt && typeof mt.resolve === 'function'){
        var e = mt.resolve() || {};
        if (e.effective) return { off: e.effective === 'off', reduced: e.effective === 'reduced' };
      }
    }catch(e){}
    var b = document.body;
    if (b && b.classList){
      if (b.classList.contains('bm-mo-off')) return { off: true, reduced: false };
      return { off: false, reduced: b.classList.contains('bm-mo-reduced') };
    }
    return { off: false, reduced: false };
  }
  function allowed(){
    var a = w15dAnim();
    if (a && typeof a.allowed === 'function'){ try{ return !!a.allowed(); }catch(e){} }
    var b = document.body; if (!b || !b.classList) return false;
    if (b.classList.contains('bm-ph-lyricanim-off')) return false;
    if (b.classList.contains('bm-mo-off')) return false;
    if (document.hidden) return false;
    var ut = readLsVal('bm_ui_trans_anim');
    if (ut === false || ut === 'false') return false;
    return true;
  }
  // 与 W15-D buildSpec 完全同一套关键帧/曲线/强度公式（首页与舞台/双排/K 歌共用同一实现）
  function buildSpec(mode, k, reduced){
    if (reduced) return { kf: [{ opacity: 0 }, { opacity: 1 }], ease: EASE };
    if (mode === 'rise'){
      var ry = (24 + 16 * k).toFixed(1);
      return { kf: [
        { opacity: 0, transform: 'translateY(' + ry + 'px) scale(.95)' },
        { opacity: 1, transform: 'translateY(0px) scale(1)' }
      ], ease: EASE_OUT };
    }
    if (mode === 'blur'){
      return { kf: [
        { opacity: 0.12, filter: 'blur(' + (6 + 6 * k).toFixed(1) + 'px)', transform: 'scale(1.045)' },
        { opacity: 1, filter: 'blur(0px)', transform: 'scale(1)' }
      ], ease: EASE };
    }
    if (mode === 'slide'){
      var sx = (32 + 24 * k).toFixed(1);
      return { kf: [
        { opacity: 0, transform: 'translateX(' + sx + 'px)' },
        { opacity: 1, transform: 'translateX(0px)' }
      ], ease: EASE_OUT };
    }
    if (mode === 'none') return { kf: [], ease: EASE };
    var fy = (8 + 8 * k).toFixed(1);
    return { kf: [
      { opacity: 0, transform: 'translateY(' + fy + 'px)' },
      { opacity: 1, transform: 'translateY(0px)' }
    ], ease: EASE };
  }

  var DBG = { last: null, byView: {}, history: [], count: 0, attempts: 0, skipped: '', skippedByView: {}, ktv2Same: true };
  function pushHistory(o){
    DBG.history.push(o);
    if (DBG.history.length > 80) DBG.history.shift();
  }
  function syncW15D(info){
    try{
      var a = w15dAnim();
      if (!a || typeof a.debug !== 'function') return;
      var d = a.debug(); if (!d) return;
      if (info && info.home){
        if (info.skip){ d.skipped = String(info.skip); return; }
        d.last = { mode: info.mode, dur: info.dur, reduced: info.reduced, strength: Math.round(info.strength * 100) / 100, kf: info.kf, ease: info.ease, at: info.at, target: String(info.target || 'll-wrap'), preview: false };
        if (!Array.isArray(d.history)) d.history = [];
        d.history.push({ mode: info.mode, dur: info.dur, at: info.at, preview: false });
        if (d.history.length > 24) d.history.shift();
        d.count = (d.count || 0) + 1;
        d.skipped = '';
        if (info.idx != null) d.lastIdx = info.idx;
      }
    }catch(e){}
  }

  var origAnimate = (window.Element && Element.prototype && typeof Element.prototype.animate === 'function') ? Element.prototype.animate : null;

  function cancelEl(el){
    if (!el) return;
    ['__bmLA', '__bmFxAn', '__w15dAn', '__ktvPan'].forEach(function(key){
      try{ var a = el[key]; if (a && typeof a.cancel === 'function') a.cancel(); }catch(e){}
      try{ el[key] = null; }catch(e){}
    });
  }
  // 仅 K 歌大屏（kw-big-kara）对 .ktv-cur 有 CSS scale(1.12)：动画期间把它并入 transform，结束后归还 CSS
  function baseTransform(el){
    try{
      if (el && el.classList && el.classList.contains('ktv-cur') && document.body && document.body.classList.contains('kw-big-kara')) return 'scale(1.12)';
    }catch(e){}
    return '';
  }
  function kfWithBase(el, kf){
    var base = baseTransform(el);
    if (!base || !kf || !kf.length) return kf;
    return kf.map(function(f){
      var o = {}, has = false;
      for (var k in f){ o[k] = f[k]; if (k === 'transform' && typeof f[k] === 'string' && f[k] && f[k] !== 'none') has = true; }
      if (has) o.transform = base + ' ' + o.transform;
      return o;
    });
  }
  function viewOf(el){
    try{
      if (!el || !el.id) return 'uni';
      if (el.id === 'fxStageCur') return 'stage-cur';

      if (el.id === 'fltPvCur') return 'preview';
      return 'uni:' + el.id;
    }catch(e){ return 'uni'; }
  }

  function play(el, mode, opt){
    opt = opt || {};
    var view = opt.view || viewOf(el);
    DBG.attempts++;
    if (!el || !el.animate) return null;
    cancelEl(el);
    var ms = motionState();
    var reduced = (opt.reduced != null) ? !!opt.reduced : !!ms.reduced;
    var m = curMode(mode);
    var why = '';
    if (ms.off) why = 'motion-off';
    else if (!allowed()) why = 'guard';
    else if (m === 'none') why = 'none';
    if (why){
      DBG.skipped = why;
      DBG.skippedByView[view] = (DBG.skippedByView[view] || 0) + 1;
      DBG.byView[view] = { view: view, skipped: why, at: Date.now() };
      if (opt.w15d) syncW15D({ home: true, skip: why });
      return null;
    }
    var k = (opt.strength != null) ? Number(opt.strength) : curStrength();
    if (!isFinite(k)) k = DEFAULT_STRENGTH / 100;
    var dur = (opt.dur != null) ? Number(opt.dur) : curDur();
    if (!isFinite(dur) || dur <= 0) dur = DEFAULT_DUR;
    if (reduced) dur = Math.min(dur, 280);
    var delay = Number(opt.delay) || 0;
    if (reduced) delay = 0;
    var spec = buildSpec(m, k, reduced);
    var kf = spec.kf;
    if (!kf || !kf.length){ DBG.skipped = 'none'; return null; }
    try{ kf = kfWithBase(el, kf); }catch(e){}
    var a = null;
    try{
      if (origAnimate) a = origAnimate.call(el, kf, { duration: dur, easing: spec.ease, delay: delay, fill: delay > 0 ? 'backwards' : 'none' });
      else a = el.animate(kf, { duration: dur, easing: spec.ease, delay: delay, fill: delay > 0 ? 'backwards' : 'none' });
    }catch(e){ a = null; }
    if (!a){ DBG.skipped = 'animate-fail'; if (opt.w15d) syncW15D({ home: true, skip: 'animate-fail' }); return null; }
    el.__bmLA = a;
    var now = Date.now();
    var info = { view: view, home: view === 'home', mode: m, dur: dur, delay: delay, reduced: reduced, strength: Math.round(k * 100) / 100, kf: kf, ease: spec.ease, at: now, target: String(el.id || el.className || ''), idx: (opt.idx != null ? opt.idx : null) };
    DBG.last = info; DBG.count++; DBG.skipped = '';
    DBG.byView[view] = info;
    pushHistory({ t: now, view: view, mode: m, dur: dur, delay: delay, reduced: reduced, strength: info.strength });
    if (opt.w15d) syncW15D(info);
    try{
      if (a.finished && a.finished.catch){
        a.finished.catch(function(){}).then(function(){ if (el.__bmLA === a) el.__bmLA = null; });
      }
    }catch(e){}
    return a;
  }

  /* -------------------- KTV2 默认前后句同字号 -------------------- */
  function manualStored(){
    try{ var v = localStorage.getItem(MK_MANUAL); return v === '1'; }catch(e){ return MANUAL_MEM; }
  }
  function isManualNext(){ return manualStored(); }
  function applyK2Class(){
    var st = document.getElementById('fxStage'); if (!st) return;
    var want = st.classList.contains('bm-ktv2-on') && !isManualNext();
    if (st.classList.contains('bm-w19-k2same') !== want) st.classList.toggle('bm-w19-k2same', want);
    DBG.ktv2Same = !isManualNext();
  }
  function setManualNext(v){
    MANUAL_MEM = !!v;
    try{
      if (v) localStorage.setItem(MK_MANUAL, '1');
      else localStorage.removeItem(MK_MANUAL);
    }catch(e){}
    applyK2Class();
    if (!v) alignPreview();
  }
  var lastCfgNextFs = null;
  function pollNextFs(){
    try{
      var b = window.__bmLyrBridge, cfg = b && b.fx;
      if (!cfg) return;
      var v = Number(cfg.nextFs);
      if (!isFinite(v)) return;
      if (lastCfgNextFs === null){ lastCfgNextFs = v; return; }
      if (v !== lastCfgNextFs){
        lastCfgNextFs = v;
        var fs = Number(cfg.fs) || 0;
        setManualNext(Math.abs(v - fs) > 0.01);
      }
    }catch(e){}
  }
  function alignPreview(){
    try{
      var pv = document.getElementById('fltPreview');
      if (!pv || !pv.classList.contains('flt-pv-ktv2') || isManualNext()) return;
      var cur = document.getElementById('fltPvCur'), nxt = document.getElementById('fltPvNext');
      if (cur && nxt && cur.style.fontSize && nxt.style.fontSize !== cur.style.fontSize) nxt.style.fontSize = cur.style.fontSize;
    }catch(e){}
  }

  /* -------------------- 视图 1：首页主列表（接管原 w15dHomeAnim 注册名，同一实现） -------------------- */
  var homeState = { key: '', idx: -999, wrap: null };
  function homeTick(st){
    if (!st || typeof st !== 'object') return;
    var key = String(st.key == null ? '' : st.key);
    var idx = Number(st.idx); if (!isFinite(idx)) idx = -1;
    if (key !== homeState.key){
      homeState.key = key; homeState.idx = idx;
      if (homeState.wrap){ cancelEl(homeState.wrap); homeState.wrap = null; }
      return;
    }
    if (idx === homeState.idx) return;
    var prev = homeState.idx;
    homeState.idx = idx;
    if (prev === -999) return;
    var box = document.getElementById('lyricList');
    if (!box) return;
    var row = box.querySelector('.lyric-line.cur');
    var wrap = row ? (row.querySelector('.ll-wrap') || row) : null;
    if (homeState.wrap && homeState.wrap !== wrap) cancelEl(homeState.wrap);
    if (wrap) cancelEl(wrap);
    homeState.wrap = wrap || null;
    if (idx < 0 || !wrap) return;
    var ms = motionState();
    var mode = curMode();
    if (!allowed()){ DBG.skipped = 'guard'; syncW15D({ home: true, skip: 'guard' }); return; }
    if (mode === 'none'){ DBG.skipped = 'none'; syncW15D({ home: true, skip: 'none' }); return; }
    if (ms.off){ DBG.skipped = 'motion-off'; syncW15D({ home: true, skip: 'motion-off' }); return; }
    var di = row.getAttribute('data-i');
    if (di != null && di !== '' && parseInt(di, 10) !== idx){ DBG.skipped = 'unsync'; syncW15D({ home: true, skip: 'unsync' }); return; }
    play(wrap, mode, { view: 'home', w15d: true, idx: idx });
  }

  /* -------------------- 视图 2：全屏经典 / KTV2 双排（下一句与兜底当前句） -------------------- */
  var stageState = { key: '', idx: -999, layout: '' };
  function hasRunAnim(el){
    if (!el) return false;
    try{ if (el.__bmLA) return true; if (el.getAnimations && el.getAnimations().length) return true; }catch(e){}
    return false;
  }
  function stageTick(st){
    var key = String(st.key == null ? '' : st.key);
    var idx = Number(st.idx); if (!isFinite(idx)) idx = -1;
    var layout = st.layoutMode === 'ktv2' ? 'ktv2' : 'classic';
    if (key !== stageState.key || layout !== stageState.layout){
      stageState.key = key; stageState.idx = idx; stageState.layout = layout;
      try{
        ['fxStageCur', 'fxStageNextBlk'].forEach(function(id){
          var el = document.getElementById(id); if (el) cancelEl(el);
        });
      }catch(e){}
      return;
    }
    if (idx === stageState.idx) return;
    var prev = stageState.idx;
    stageState.idx = idx;
    if (prev === -999) return;
    var stage = document.getElementById('fxStage');
    if (!stage) return;
    var on = stage.classList.contains('on') || !!window.__WP_MODE__;
    if (!on || idx < 0) return;
    var mode = curMode();
    var showNext = !st.style || st.style.showNext !== false;
    if (layout === 'ktv2'){
      var rA = document.getElementById('fxStageCur'), rB = document.getElementById('fxStageNextBlk');
      if (rA && !hasRunAnim(rA)) play(rA, mode, { view: 'ktv2-cur', idx: idx });
      if (rB && showNext){
        var txtB = String(rB.textContent || '').trim();
        var visB = false;
        try{ visB = getComputedStyle(rB).display !== 'none'; }catch(e){}
        if (txtB && visB) play(rB, mode, { view: 'ktv2-next', idx: idx, delay: 55 });
      }
    } else {
      var cEl = document.getElementById('fxStageCur');
      if (cEl && !hasRunAnim(cEl)) play(cEl, mode, { view: 'stage-cur', idx: idx });
      var nBlk = document.getElementById('fxStageNextBlk');
      if (nBlk && showNext){
        var txtN = String(nBlk.textContent || '').trim();
        var visN = false;
        try{ visN = getComputedStyle(nBlk).display !== 'none'; }catch(e){}
        if (txtN && visN) play(nBlk, mode, { view: 'stage-next', idx: idx, delay: 55 });
      }
    }
  }

  /* -------------------- 视图 3：K 歌窗口（接管 updateKtv 的旧平移动画，统一引擎） -------------------- */
  function winBusy(){
    var w = document.getElementById('mvWin');
    if (!w) return false;
    return w.classList.contains('uk-dragging') || w.classList.contains('uk-resizing');
  }
  function cancelKtvAnims(){
    try{
      var kt = document.getElementById('ktvLayer'); if (!kt) return;
      var c = kt.querySelector('.ktv-cur'); if (c) cancelEl(c);
      var n = kt.querySelector('.ktv-next'); if (n) cancelEl(n);
    }catch(e){}
  }
  function swapKtv(){
    try{
      var kt = document.getElementById('ktvLayer'); if (!kt) return;
      if (winBusy()){ cancelKtvAnims(); DBG.skipped = 'ktv-busy'; return; }
      if (kt.classList.contains('hidden') || kt.classList.contains('off') || kt.classList.contains('mv')) return;
      var cur = kt.querySelector('.ktv-cur');
      var nxt = kt.querySelector('.ktv-next') || document.getElementById('ktvNext');
      var mode = curMode();
      if (cur) play(cur, mode, { view: 'ktv-cur' });
      if (nxt && String(nxt.textContent || '').trim()) play(nxt, mode, { view: 'ktv-next', delay: 55 });
    }catch(e){}
  }
  function isLegacyKtvPan(el, kf, opt){
    if (!el || !el.classList || !el.classList.contains('ktv-cur')) return false;
    if (!el.closest || !el.closest('#ktvLayer')) return false;
    if (!opt || Number(opt.duration) !== 420) return false;
    var k = kf && kf[0], t = k && (k.transform || k.translate);
    return typeof t === 'string' && t.indexOf('translateY(16px)') >= 0;
  }
  function makeStub(){
    var p = Promise.resolve();
    return { __bmW19Stub: true, playState: 'running', currentTime: 0, cancel: function(){}, finish: function(){}, pause: function(){}, play: function(){}, finished: p, ready: p, onfinish: null };
  }
  if (origAnimate){
    try{
      Element.prototype.animate = function(kf, opt){
        try{
          if (isLegacyKtvPan(this, kf, opt)){ swapKtv(); return makeStub(); }
        }catch(e){}
        return origAnimate.apply(this, arguments);
      };
    }catch(e){}
  }
  // 拖动/缩放 K 歌窗起点立即停掉进行中的歌词 WAAPI（配合 W18 冻结 --p/字号，避免重栅格）
  try{
    document.addEventListener('pointerdown', function(e){
      try{
        var t = e && e.target;
        if (t && t.closest && t.closest('#mvBar, #mvResize, .uk-rh')) cancelKtvAnims();
      }catch(_e){}
    }, true);
  }catch(e){}

  /* -------------------- 统一渲染视图（沿用 BmLyricCore 20Hz tick，无新增 rAF/定时器） -------------------- */
  function view(st){
    try{ pollNextFs(); applyK2Class(); alignPreview(); }catch(e){}
    try{ homeTick(st); }catch(e){}
    try{ stageTick(st); }catch(e){}
  }

  /* -------------------- 接管 __bmPlayUniAnim（全屏经典/KTV2 当前句/预览共用） -------------------- */
  window.__bmPlayUniAnim = function(el, mode){ return play(el, mode, {}); };

  /* -------------------- 接管 w15dHomeAnim 注册名（保留旧测试对 renderers.w15dHomeAnim 的检查） -------------------- */
  function takeover(){
    var core = window.BmLyricCore;
    if (!core || typeof core.registerRenderer !== 'function') return false;
    if (!takeover.origReg){
      takeover.origReg = core.registerRenderer;
      core.registerRenderer = function(name, fn){
        if (name === 'w15dHomeAnim') return; // 首页换句动效已由 W19 统一引擎接管
        return takeover.origReg.call(core, name, fn);
      };
      try{ takeover.origReg.call(core, 'w15dHomeAnim', view); }catch(e){}
    }
    return true;
  }
  takeover();
  try{
    if (!takeover.origReg){
      document.addEventListener('DOMContentLoaded', function(){ try{ takeover(); }catch(e){} });
      setTimeout(function(){ try{ takeover(); }catch(e){} }, 0);
      window.addEventListener('load', function(){ try{ takeover(); }catch(e){} });
    }
  }catch(e){}

  window.__bmW19LyricAnim = {
    version: 'w19-1',
    engine: {
      play: function(el, mode, opt){ return play(el, mode, opt || {}); },
      swapKtv: swapKtv,
      param: function(){ return { mode: curMode(), dur: curDur(), strength: curStrength(), motion: motionState(), allowed: allowed() }; },
      spec: buildSpec,
      cancelKtvAnims: cancelKtvAnims
    },
    debug: function(){ return DBG; },
    ktv2: {
      same: function(){ return !isManualNext(); },
      manual: function(){ return isManualNext(); },
      setManual: setManualNext
    },
    takeover: takeover
  };
})();
