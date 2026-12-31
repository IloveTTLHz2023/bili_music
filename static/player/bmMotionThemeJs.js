
(function(){
  'use strict';
  if (window.__bmMotionThemeInit) return;
  window.__bmMotionThemeInit = true;
  var VERSION = 'w14m-1';
  var LS_KEY = 'bm_motion_theme_v1';
  var DEF = {
    motion: 'auto',
    play: { mode: 'emotion', color: '#ff5c7a' },
    bg: { mode: 'auto', color: '#0c0e17', tint: 55 },
    mask: { mode: 'neutral', color: '#0d111a', alpha: 60 },
    w1Mode: ''
  };
  var sessionRestored = false;
  var DURS = {
    on: { fast: 140, base: 240, slow: 360 },
    reduced: { fast: 80, base: 120, slow: 170 },
    off: { fast: 0, base: 0, slow: 0 }
  };
  var st = loadState();
  var effMotion = 'on', effReason = '', effTier = 'balanced', effHot = false;
  var playInfo = { a: [251,114,153], b: [35,173,229], ink: [255,255,255], ratio: 1, bright: false, mode: 'emotion' };
  var booted = false, started = false, tickTimer = 0;
  var errors = [];
  var domDirty = true;
  var lastReveal = false, leaveTimer = 0;
  var ctlObs = null, ctlWatched = null;
  var bodyObs = null;
  var lyricObs = null, lyricListObs = null, observedLines = (typeof WeakSet !== 'undefined') ? new WeakSet() : null;
  var maskEl = null, maskMo = null;
  var mtPopupWin = null, origOpen = null, popupHooked = false;

  /* ---------------- 基础工具 ---------------- */
  function clone(o){ return JSON.parse(JSON.stringify(o)); }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function safe(fn, tag){
    try{ return fn(); }catch(e){ errors.push(String(tag || 'err') + ':' + String(e && e.message || e)); if (errors.length > 30) errors.shift(); try{ console.warn('[bmMotionTheme] ' + tag, e); }catch(e2){} return undefined; }
  }
  function setProp(el, k, v){
    if (!el) return false;
    if (el.style.getPropertyValue(k) === v) return false;
    el.style.setProperty(k, v);
    return true;
  }
  function normHex(s, fb){
    s = String(s == null ? '' : s).trim();
    if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toLowerCase();
    if (/^#[0-9a-fA-F]{3}$/.test(s)) return ('#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3]).toLowerCase();
    return fb;
  }
  function sanitize(src){
    var out = clone(DEF);
    src = (src && typeof src === 'object') ? src : {};
    if (['auto','on','reduced','off'].indexOf(src.motion) >= 0) out.motion = src.motion;
    if (src.play && typeof src.play === 'object'){
      if (src.play.mode === 'fixed' || src.play.mode === 'emotion') out.play.mode = src.play.mode;
      out.play.color = normHex(src.play.color, DEF.play.color);
    }
    if (src.bg && typeof src.bg === 'object'){
      if (['auto','emotion','custom'].indexOf(src.bg.mode) >= 0) out.bg.mode = src.bg.mode;
      out.bg.color = normHex(src.bg.color, DEF.bg.color);
      out.bg.tint = Math.round(clamp(src.bg.tint, 0, 100));
    }
    if (src.mask && typeof src.mask === 'object'){
      if (['neutral','inverse','custom'].indexOf(src.mask.mode) >= 0) out.mask.mode = src.mask.mode;
      out.mask.color = normHex(src.mask.color, DEF.mask.color);
      out.mask.alpha = Math.round(clamp(src.mask.alpha, 0, 100));
    }
    if (['glass','solid','both'].indexOf(src.w1Mode) >= 0) out.w1Mode = src.w1Mode;
    return out;
  }
  function loadState(){
    /* 本程序每次加载会用服务端 ui_prefs.json 覆盖 localStorage；同标签刷新用 sessionStorage 保住最新设置 */
    try{
      var rawS = sessionStorage.getItem(LS_KEY);
      if (rawS){
        var ss = JSON.parse(rawS);
        if (ss && typeof ss === 'object'){ sessionRestored = true; return sanitize(ss); }
      }
    }catch(e){}
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (raw) return sanitize(JSON.parse(raw));
    }catch(e){}
    return clone(DEF);
  }
  var touchTimer = 0;
  function touchPrefs(){
    try{
      if (touchTimer) clearTimeout(touchTimer);
      touchTimer = setTimeout(function(){
        touchTimer = 0;
        if (typeof window.__bmUiPrefsTouch === 'function'){ try{ window.__bmUiPrefsTouch(); }catch(e){} }
      }, 280);
    }catch(e){}
  }
  function save(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify(st)); }catch(e){}
    try{ sessionStorage.setItem(LS_KEY, JSON.stringify(st)); }catch(e){}
    touchPrefs();
  }

  /* ---------------- 颜色工具 ---------------- */
  function parseRGB(v){
    if (!v) return null;
    var m = String(v).match(/-?\d+(?:\.\d+)?/g);
    if (!m || m.length < 3) return null;
    var r = Number(m[0]), g = Number(m[1]), b = Number(m[2]);
    if (![r,g,b].every(function(x){ return isFinite(x); })) return null;
    return [Math.round(clamp(r,0,255)), Math.round(clamp(g,0,255)), Math.round(clamp(b,0,255))];
  }
  function parseHex(hex){
    hex = normHex(hex, '#000000');
    return [parseInt(hex.slice(1,3),16), parseInt(hex.slice(3,5),16), parseInt(hex.slice(5,7),16)];
  }
  function toHex(c){
    return '#' + c.map(function(x){ var s = Math.round(clamp(x,0,255)).toString(16); return ('0' + s).slice(-2); }).join('');
  }
  function rgbToHsl(c){
    var r = c[0]/255, g = c[1]/255, b = c[2]/255;
    var mx = Math.max(r,g,b), mn = Math.min(r,g,b), d = mx - mn;
    var h = 0, l = (mx + mn) / 2, s = 0;
    if (d > 1e-6){
      s = d / (1 - Math.abs(2*l - 1) || 1);
      if (mx === r) h = ((g - b) / d) % 6;
      else if (mx === g) h = (b - r) / d + 2;
      else h = (r - g) / d + 4;
      h *= 60; if (h < 0) h += 360;
    }
    return [h, s, l];
  }
  function hslToRgb(h, s, l){
    h = ((h % 360) + 360) % 360; s = clamp(s,0,1); l = clamp(l,0,1);
    var c = (1 - Math.abs(2*l - 1)) * s, x = c * (1 - Math.abs((h/60) % 2 - 1)), m = l - c/2;
    var r = 0, g = 0, b = 0;
    if (h < 60){ r = c; g = x; }
    else if (h < 120){ r = x; g = c; }
    else if (h < 180){ g = c; b = x; }
    else if (h < 240){ g = x; b = c; }
    else if (h < 300){ r = x; b = c; }
    else { r = c; b = x; }
    return [Math.round((r+m)*255), Math.round((g+m)*255), Math.round((b+m)*255)];
  }
  function relLum(c){
    var f = c.map(function(v){ v = v/255; return v <= 0.03928 ? v/12.92 : Math.pow((v + 0.055)/1.055, 2.4); });
    return 0.2126*f[0] + 0.7152*f[1] + 0.0722*f[2];
  }
  function contrastLum(a, b){
    var l1 = relLum(a), l2 = relLum(b);
    var hi = Math.max(l1,l2), lo = Math.min(l1,l2);
    return (hi + 0.05) / (lo + 0.05);
  }
  /* 播放符号反色/反射：取按钮渐变中值的反色，再按 WCAG 对比度约束向黑白收敛，保证两端都 >= 4.5:1 */
  function computePlayInk(A, B){
    var avg = [(A[0]+B[0])/2, (A[1]+B[1])/2, (A[2]+B[2])/2];
    var inv = [255 - avg[0], 255 - avg[1], 255 - avg[2]];
    var dark = [5, 7, 12], light = [255, 255, 255];
    function mc(c){ return Math.min(contrastLum(c, A), contrastLum(c, B)); }
    var bright = ((relLum(A) + relLum(B)) / 2) > 0.38;
    /* 目标极端色选“与两端对比度更差的那一端也更高”的黑或白，避免中等亮度背景上白/黑都不到 4.5:1 */
    var target = (mc(dark) >= mc(light)) ? dark : light;
    var ink = inv.slice();
    var startRatio = mc(inv);
    if (startRatio < 4.6){
      for (var i = 1; i <= 80 && mc(ink) < 4.6; i++){
        var k = i / 80;
        ink = [
          Math.round(inv[0]*(1-k) + target[0]*k),
          Math.round(inv[1]*(1-k) + target[1]*k),
          Math.round(inv[2]*(1-k) + target[2]*k)
        ];
      }
    }
    if (mc(ink) < 4.5) ink = target.slice();
    ink = ink.map(function(x){ return Math.round(clamp(x, 0, 255)); });
    return { ink: ink, ratio: mc(ink), bright: bright, inverted: inv.map(function(x){ return Math.round(x); }) };
  }
  function shiftColor(A, dh, dl){
    var hsl = rgbToHsl(A);
    var s = clamp(hsl[1] + 0.04, 0, 1);
    var l = clamp(hsl[2] + dl, 0.18, 0.86);
    if (hsl[1] < 0.06) return hslToRgb(hsl[0], hsl[1], clamp(hsl[2] - dl - 0.04, 0.1, 0.86));
    return hslToRgb(hsl[0] + dh, s, l);
  }
  function readEmotion(){
    var pk = [251,114,153], bl = [35,173,229];
    try{
      var cs = getComputedStyle(document.body);
      var p = parseRGB(cs.getPropertyValue('--pk')); if (p) pk = p;
      var b = parseRGB(cs.getPropertyValue('--bl')); if (b) bl = b;
      var fp = parseRGB(cs.getPropertyValue('--fxpk')); if (fp) pk = fp;
      var fb = parseRGB(cs.getPropertyValue('--fxbl')); if (fb) bl = fb;
    }catch(e){}
    return { p: pk, b: bl };
  }
  function isEmotionActive(){
    var b = document.body; if (!b) return false;
    try{
      if (b.getAttribute('data-theme') === 'mood') return true;
      if (b.classList.contains('hue-on')) return true;
      var fx = getComputedStyle(b).getPropertyValue('--fxpk').trim();
      return !!fx;
    }catch(e){ return false; }
  }

  /* ==========================================================================
     A. 动效总开关
     ========================================================================== */
  function readPerf(){
    effHot = !!(document.body && document.body.classList.contains('bm-perf-hot'));
    try{
      var g = (typeof window.__bmPerfGuardGetState === 'function') ? window.__bmPerfGuardGetState() : null;
      if (g && g.hot) effHot = true;
    }catch(e){}
    try{
      var s = (window.__bmPerfHw && typeof window.__bmPerfHw.state === 'function') ? window.__bmPerfHw.state() : null;
      if (s){
        var t = (s.eff && s.eff.fx_tier) ? s.eff.fx_tier : (s.tier === 'auto' ? s.hwTier : (s.tier === 'custom' ? s.baseTier : s.tier));
        if (t) effTier = String(t);
      }
    }catch(e){}
  }
  function resolveMotion(){
    readPerf();
    if (st.motion === 'on') return { effective: 'on', reason: '始终开：完整统一动效' };
    if (st.motion === 'reduced') return { effective: 'reduced', reason: '精简：缩短时长、仅淡入淡出' };
    if (st.motion === 'off') return { effective: 'off', reason: '关闭：不做统一过渡动画' };
    if (effHot) return { effective: 'reduced', reason: '自动：性能保护 hot 降级 → 精简' };
    if (effTier === 'eco' || effTier === 'low') return { effective: 'reduced', reason: '自动：硬件性能档=省电低耗 → 精简' };
    if (effTier === 'high') return { effective: 'on', reason: '自动：硬件性能档=高性能全特效 → 完整动效' };
    return { effective: 'on', reason: '自动：硬件性能档=' + effTier + ' → 完整动效' };
  }
  function applyMotion(){
    var r = resolveMotion();
    var changed = (r.effective !== effMotion) || (r.reason !== effReason);
    effMotion = r.effective; effReason = r.reason;
    var b = document.body; if (!b) return;
    setClass(b, 'bm-mo-on', effMotion === 'on');
    setClass(b, 'bm-mo-reduced', effMotion === 'reduced');
    setClass(b, 'bm-mo-off', effMotion === 'off');
    if (b.getAttribute('data-bm-motion') !== effMotion) b.setAttribute('data-bm-motion', effMotion);
    if (b.getAttribute('data-bm-motion-mode') !== st.motion) b.setAttribute('data-bm-motion-mode', st.motion);
    var d = DURS[effMotion] || DURS.on;
    var root = document.documentElement;
    setProp(root, '--bm-dur-fast', d.fast + 'ms');
    setProp(root, '--bm-dur-base', d.base + 'ms');
    setProp(root, '--bm-dur-slow', d.slow + 'ms');
    if (changed){
      if (effMotion === 'off') cancelLeaving();
      syncUi();
    }
  }
  function setClass(el, c, on){
    if (!el) return;
    on = !!on;
    if (el.classList.contains(c) !== on) el.classList.toggle(c, on);
  }
  function durBase(){
    try{
      var v = getComputedStyle(document.documentElement).getPropertyValue('--bm-dur-base').trim();
      var n = parseFloat(v);
      if (isFinite(n)) return v.indexOf('ms') >= 0 ? n : n * 1000;
    }catch(e){}
    return 240;
  }
  function cancelLeaving(){
    if (leaveTimer){ clearTimeout(leaveTimer); leaveTimer = 0; }
    var c = document.getElementById('bmW6Ctl');
    if (c) c.classList.remove('bm-mo-leaving');
  }
  function onCtlClassChange(){
    var ctl = document.getElementById('bmW6Ctl'); if (!ctl) return;
    var reveal = ctl.classList.contains('c9-reveal');
    if (reveal){
      if (leaveTimer){ clearTimeout(leaveTimer); leaveTimer = 0; }
      if (ctl.classList.contains('bm-mo-leaving')) ctl.classList.remove('bm-mo-leaving');
    } else {
      if (lastReveal && effMotion !== 'off'){
        ctl.classList.add('bm-mo-leaving');
        if (leaveTimer) clearTimeout(leaveTimer);
        leaveTimer = setTimeout(function(){
          leaveTimer = 0;
          var c2 = document.getElementById('bmW6Ctl');
          if (c2 && !c2.classList.contains('c9-reveal')) c2.classList.remove('bm-mo-leaving');
        }, Math.max(60, durBase() + 40));
      } else if (effMotion === 'off'){
        ctl.classList.remove('bm-mo-leaving');
      }
    }
    lastReveal = reveal;
  }
  /* 卡片从隐藏恢复显示：加 .bm-mo-entering 钉住 0 起始态→强制回流→释放，触发 0→目标 的 flex-grow/opacity 过渡 */
  function triggerCardEnter(el){
    if (!el || effMotion === 'off') return;
    try{
      el.classList.add('bm-mo-entering');
      void el.offsetWidth;
      el.classList.remove('bm-mo-entering');
    }catch(e){}
  }
  function ensureCardOffObservers(){
    var ids = ['bmW6Ctl', 'bmW6Que', 'lyricBox'];
    for (var i = 0; i < ids.length; i++){
      var el = document.getElementById(ids[i]);
      if (!el || el.__bmMtCardObs) continue;
      el.__bmMtCardObs = true;
      el.__bmMtWasOff = el.classList.contains('c9-off');
      if (typeof MutationObserver === 'undefined') continue;
      (function(node){
        var mo = new MutationObserver(function(){
          var off = node.classList.contains('c9-off');
          if (node.__bmMtWasOff && !off) triggerCardEnter(node);
          node.__bmMtWasOff = off;
        });
        try{ mo.observe(node, { attributes: true, attributeFilter: ['class'] }); }catch(e){}
      })(el);
    }
  }
  function ensureCtlObserver(){
    var ctl = document.getElementById('bmW6Ctl');
    if (!ctl) return;
    if (ctl === ctlWatched && ctlObs) return;
    if (ctlObs){ try{ ctlObs.disconnect(); }catch(e){} }
    ctlWatched = ctl;
    lastReveal = ctl.classList.contains('c9-reveal');
    if (typeof MutationObserver === 'undefined') return;
    ctlObs = new MutationObserver(function(){ try{ onCtlClassChange(); }catch(e){} });
    ctlObs.observe(ctl, { attributes: true, attributeFilter: ['class'] });
  }

  /* ==========================================================================
     B. 透明度作用域修正
     ========================================================================== */
  var txtSaved = (typeof WeakMap !== 'undefined') ? new WeakMap() : null;
  var btnSaved = (typeof WeakMap !== 'undefined') ? new WeakMap() : null;
  var txtTouched = [], btnTouched = [];
  var textEls = [];
  var lastTxtVal = '', lastBtnVal = '';
  var curTxtOn = false, curTxtVal = null;
  var dbg = { strip: 0, obsClass: 0, varSet: 0 };

  var LYRIC_SEL = '#lyricList, .lyric-list, .lyric-line, .ll-b, .ll-f, #bgLyric, #lM1, #lM2, #lP1, #lP2, #lCurBase, #lCurFill, #lCurPhon, .l-cur, .l-line, .ktv-cur, .ktv-phon-line, .ktv-next, .ktv-layer, #ktvLayer, #fxStage .fxs-text, #fxStage .fxs-cur, #fxStage .fxs-next, #fxStage .fxs-title, #fxStage .fxs-lr-base, #fxStage .fxs-lr-fill';
  var BTN_SEL_FOR_TEXT = 'button, a, [role="button"], input, select, textarea, option, optgroup, label.look-toggle, .play-btn, .icon-btn, .mv-btn, .fxs-play, .fxs-ib, .fxs-pill, .look-chip, .look-b, .kw-tab, .kw-btn, .pmm-btn, .bm-ph-btn, .bm-ph-tier, .bm-mt-segbtn, .c9-tab, .c9-tbtn, .c9-showbtn, .c9-btn, .c9-grip, .w10-btn, .w10-navb, .w10-showbtn, .w10-hbtn, .w10-xbtn, .w10-more-item, .fp-btn, .sr-btn, .plm-ab, .pmm-ab, .accom-song-btn, .bme-hbtn, .bm-mon-btn, .lyr-mini, .pa-p, .bm-w1-mode, .btn';
  var ALPHA_BTN_TARGETS = '#stage .now-card button, #stage .now-card .now-actions > a, #stage .now-card .chip';
  var ALPHA_BTN_EXCLUDE = '#bmCardAlphaPop, #bmCardViewCtl, #bmCleanBgPill, #bmLyricRestorePill, #bmAlphaBtn';

  function alphaInfo(){
    try{
      var api = window.__bmW1Alpha;
      if (api && typeof api.get === 'function'){
        var raw = api.get() || {};
        var eff = (typeof api.getEffective === 'function') ? (api.getEffective() || {}) : (raw.effective || {});
        var ly = Number(raw.lyrOp), bo = Number(raw.btnOp), mx = Number(raw.maxAlpha), mt = Number(raw.minText);
        var txtOn = (ly < 100) || (mt > 0) || (mx < 100);
        var btnOn = (bo < 100) || (mx < 100);
        var tEff = (eff && isFinite(Number(eff.lyrOp))) ? Number(eff.lyrOp) : ly;
        var bEff = (eff && isFinite(Number(eff.btnOp))) ? Number(eff.btnOp) : bo;
        return {
          txtOn: txtOn, btnOn: btnOn,
          txtVal: txtOn ? Number((tEff / 100).toFixed(4)) : null,
          btnVal: btnOn ? Number((bEff / 100).toFixed(4)) : null
        };
      }
    }catch(e){}
    var b = document.body || document.documentElement;
    var tOn = !!(b && b.classList.contains('bm-w1-text-op-on'));
    var bOn = !!(b && b.classList.contains('bm-w1-btn-op-on'));
    var tv = 1, bv = 1;
    try{ tv = parseFloat(getComputedStyle(b).getPropertyValue('--bm-w1-text-op')) || 1; }catch(e){}
    try{ bv = parseFloat(getComputedStyle(b).getPropertyValue('--bm-w1-btn-op')) || 1; }catch(e){}
    return { txtOn: tOn, btnOn: bOn, txtVal: tOn ? tv : null, btnVal: bOn ? bv : null };
  }

  function textHostOk(p){
    if (!p || p.nodeType !== 1) return false;
    if (p.closest(LYRIC_SEL)) return false;
    /* W25-UI：监控卡终端与 [歌词] 任务状态行、正在操作的设置/布局/选集面板不参与文字变淡，避免若隐若现 */
    if (p.closest('#bmW15Card, #bmW18Prog, #bmW18Sys, #bmW10SetPanel, #bmW22BoardPop, #bmW1MpPop')) return false;
    if (p.closest(BTN_SEL_FOR_TEXT)) return false;
    if (p.closest('svg, canvas, video, audio, script, style, noscript, template')) return false;
    /* W1Alpha 自己负责的标题/副标题/nsLine 子树：避免父子 opacity 叠乘，交给它单层控制 */
    if (p.closest('#nowTitle, #nowSub, #nsLine, .now-sub')) return false;
    return true;
  }
  function collectTextEls(){
    var out = [], seen = [];
    if (!document.body) return out;
    var w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT, null, false);
    var n;
    while ((n = w.nextNode())){
      var val = n.nodeValue;
      if (!val || !/\S/.test(val)) continue;
      var p = n.parentElement;
      if (!p) continue;
      if (!textHostOk(p)) continue;
      if (seen.indexOf(p) === -1){ seen.push(p); out.push(p); }
    }
    return out;
  }
  function restoreSaved(store, list, onlySet){
    for (var i = list.length - 1; i >= 0; i--){
      var el = list[i];
      if (!el || !store) continue;
      if (store.has(el)){
        var s = store.get(el);
        if (s.v) el.style.setProperty('opacity', s.v, s.p || '');
        else el.style.removeProperty('opacity');
        store.delete(el);
      } else if (onlySet) {
        el.style.removeProperty('opacity');
      }
    }
    list.length = 0;
  }
  function stripLyricInline(){
    var list = document.querySelectorAll('.lyric-line');
    for (var i = 0; i < list.length; i++){
      var el = list[i];
      if (el && el.style && el.style.getPropertyValue('opacity') !== '') el.style.removeProperty('opacity');
    }
  }
  function observeLyrics(){
    if (typeof MutationObserver === 'undefined') return;
    var list = document.querySelectorAll('.lyric-line');
    for (var i = 0; i < list.length; i++){
      var el = list[i];
      if (!el || (observedLines && observedLines.has(el))) continue;
      if (observedLines) observedLines.add(el);
      if (!lyricObs){
        lyricObs = new MutationObserver(function(muts){
          if (!curTxtOn) return;
          for (var k = 0; k < muts.length; k++){
            var t = muts[k].target;
            if (t && t.nodeType === 1 && t.style && t.style.getPropertyValue('opacity') !== '') t.style.removeProperty('opacity');
          }
        });
      }
      try{ lyricObs.observe(el, { attributes: true, attributeFilter: ['style'] }); }catch(e){}
    }
    if (!lyricListObs){
      var lyrList = document.getElementById('lyricList') || document.querySelector('#lyricBox .lyric-list');
      if (lyrList){
        lyricListObs = new MutationObserver(function(){
          setTimeout(function(){ try{ if (curTxtOn) stripLyricInline(); observeLyrics(); }catch(e){} }, 40);
        });
        try{ lyricListObs.observe(lyrList, { childList: true, subtree: false }); }catch(e){}
      }
    }
  }
  function stripTextClass(){
    var b = document.body;
    if (b && b.classList.contains('bm-w1-text-op-on')){ b.classList.remove('bm-w1-text-op-on'); dbg.strip++; }
  }
  function pinTextVars(on){
    var body = document.body; if (!body) return;
    /* W25-UI：只在 body 钉住 --bm-w1-text-op 防旧变量误伤歌词；--pm-lyr-op 不再钉 1!important，
       允许 UI 文字透明度变量生效（歌词行由 W25 CSS 豁免容器 opacity，仍走描边/扫色比例）。 */
    var k = '--bm-w1-text-op';
    if (on){
      if (body.style.getPropertyValue(k) !== '1' || body.style.getPropertyPriority(k) !== 'important'){
        body.style.setProperty(k, '1', 'important');
        dbg.varSet++;
      }
    } else if (body.style.getPropertyPriority(k) === 'important'){
      body.style.removeProperty(k);
    }
    if (body.style.getPropertyPriority('--pm-lyr-op') === 'important'){
      body.style.removeProperty('--pm-lyr-op');
    }
  }
  function applyTextScope(force){
    var info = alphaInfo();
    curTxtOn = !!info.txtOn; curTxtVal = info.txtVal;
    /* 摘掉 W1Alpha 的文字类：它的 CSS 会把歌词行与标题统一成同一 opacity；
       标题/副标题仍由 W1Alpha 写入的 inline opacity 控制，歌词则完全恢复原生三态。
       同时把 --bm-w1-text-op / --pm-lyr-op 钉成 1（!important）做双保险：
       W1Alpha 与原生 legacy alpha 规则都靠这两个变量给歌词行上 opacity。 */
    stripTextClass();
    pinTextVars(!!info.txtOn);
    if (!info.txtOn){
      restoreSaved(txtSaved, txtTouched);
      lastTxtVal = '';
      return;
    }
    var v = Number(info.txtVal);
    if (!isFinite(v)) v = 1;
    var valStr = String(Number(v.toFixed(4)));
    /* 歌词不参与文字不透明度：清掉 W1Alpha 写在歌词行上的 inline opacity */
    stripLyricInline();
    if (force || domDirty || valStr !== lastTxtVal){
      textEls = collectTextEls();
      domDirty = false;
      lastTxtVal = valStr;
    }
    var current = (typeof Set !== 'undefined') ? new Set(textEls) : null;
    if (current){
      for (var i = txtTouched.length - 1; i >= 0; i--){
        if (!current.has(txtTouched[i])) {
          var el = txtTouched[i];
          if (txtSaved && txtSaved.has(el)){
            var s = txtSaved.get(el);
            if (s.v) el.style.setProperty('opacity', s.v, s.p || ''); else el.style.removeProperty('opacity');
            txtSaved.delete(el);
          }
          txtTouched.splice(i, 1);
        }
      }
    }
    for (var j = 0; j < textEls.length; j++){
      var t = textEls[j];
      if (!t || !t.isConnected) continue;
      if (txtSaved && !txtSaved.has(t)) txtSaved.set(t, { v: t.style.getPropertyValue('opacity'), p: t.style.getPropertyPriority('opacity') });
      if (txtTouched.indexOf(t) === -1) txtTouched.push(t);
      if (t.style.getPropertyValue('opacity') !== valStr || t.style.getPropertyPriority('opacity') !== 'important') t.style.setProperty('opacity', valStr, 'important');
    }
  }
  function isAlphaBtnTarget(el){
    if (!el || !el.closest) return false;
    if (!el.closest(ALPHA_BTN_TARGETS)) return false;
    return true;
  }
  function isBtnExcluded(el){
    if (!el || !el.closest) return true;
    if (el.closest(ALPHA_BTN_EXCLUDE)) return true;
    if (isAlphaBtnTarget(el)) return true; /* W1Alpha 原逻辑负责卡片按钮，避免重复/恢复冲突 */
    return false;
  }
  function collectBtnTargets(){
    var sel = 'button, [role="button"], .play-btn, .icon-btn, .chip, .look-chip, .mv-btn, .fxs-play, .fxs-ib, .fxs-pill, .c9-tab, .kw-tab, .bm-mt-segbtn, a.btn';
    var list = document.querySelectorAll(sel);
    var out = [];
    for (var i = 0; i < list.length; i++){
      var el = list[i];
      if (!el || isBtnExcluded(el)) continue;
      out.push(el);
    }
    return out;
  }
  function applyBtnScope(force){
    var info = alphaInfo();
    var body = document.body;
    if (!info.btnOn){
      if (body){
        setClass(body, 'bm-mt-btn-on', false);
        if (body.style.getPropertyValue('--bm-mt-btn-op') !== '') body.style.removeProperty('--bm-mt-btn-op');
      }
      restoreSaved(btnSaved, btnTouched);
      lastBtnVal = '';
      return;
    }
    var v = Number(info.btnVal);
    if (!isFinite(v)) v = 1;
    var valStr = String(Number(v.toFixed(4)));
    if (body){
      setClass(body, 'bm-mt-btn-on', true);
      if (body.style.getPropertyValue('--bm-mt-btn-op') !== valStr) body.style.setProperty('--bm-mt-btn-op', valStr);
    }
    var targets = collectBtnTargets();
    var current = (typeof Set !== 'undefined') ? new Set(targets) : null;
    if (current){
      for (var i = btnTouched.length - 1; i >= 0; i--){
        if (!current.has(btnTouched[i])){
          var el = btnTouched[i];
          if (btnSaved && btnSaved.has(el)){
            var s = btnSaved.get(el);
            if (s.v) el.style.setProperty('opacity', s.v, s.p || ''); else el.style.removeProperty('opacity');
            btnSaved.delete(el);
          }
          btnTouched.splice(i, 1);
        }
      }
    }
    for (var j = 0; j < targets.length; j++){
      var t = targets[j];
      if (!t || !t.isConnected) continue;
      if (btnSaved && !btnSaved.has(t)) btnSaved.set(t, { v: t.style.getPropertyValue('opacity'), p: t.style.getPropertyPriority('opacity') });
      if (btnTouched.indexOf(t) === -1) btnTouched.push(t);
      if (t.style.getPropertyValue('opacity') !== valStr || t.style.getPropertyPriority('opacity') !== 'important') t.style.setProperty('opacity', valStr, 'important');
    }
    lastBtnVal = valStr;
  }
  function applyAlphaScope(force){
    safe(function(){ applyTextScope(force); }, 'textScope');
    safe(function(){ applyBtnScope(force); }, 'btnScope');
  }

  /* ==========================================================================
     C. 纯色遮罩：透明度联动 + 情绪色反色 / 自定义颜色
     ========================================================================== */
  function ensureMaskEl(){
    var el = document.getElementById('bmSolidBgMask');
    if (el && el !== maskEl){
      maskEl = el;
      if (typeof MutationObserver !== 'undefined' && !maskMo){
        maskMo = new MutationObserver(function(){ safe(function(){ decorateMask(); }, 'maskMo'); });
        try{ maskMo.observe(maskEl, { attributes: true, attributeFilter: ['style'] }); }catch(e){}
      }
    }
    return maskEl;
  }
  function alphaApiRaw(){
    try{ if (window.__bmW1Alpha && typeof window.__bmW1Alpha.get === 'function') return window.__bmW1Alpha.get() || {}; }catch(e){}
    return null;
  }
  function maskAlphaNow(){
    var raw = alphaApiRaw();
    if (raw && raw.maskAlpha != null && isFinite(Number(raw.maskAlpha))) return clamp(Number(raw.maskAlpha), 0, 100);
    var el = ensureMaskEl();
    if (el){
      var m = String(el.style.backgroundColor || el.style.background || '').match(/rgba?\(([^)]+)\)/);
      if (m){
        var parts = m[1].split(',').map(function(x){ return parseFloat(x); });
        if (parts.length >= 4 && isFinite(parts[3])) return clamp(Math.round(parts[3] * 100), 0, 100);
      }
    }
    return st.mask.alpha;
  }
  function maskColorRgb(){
    if (st.mask.mode === 'inverse'){
      var emo = readEmotion();
      var base = emo.p;
      var hsl = rgbToHsl(base);
      var out = hslToRgb(hsl[0] + 180, clamp(hsl[1], 0.36, 0.62), 0.13);
      return out;
    }
    if (st.mask.mode === 'custom') return parseHex(st.mask.color);
    return [13, 17, 26];
  }
  function maskAlphaNowFromStyle(){
    var el = ensureMaskEl(); if (!el) return st.mask.alpha;
    var cur = String(el.style.backgroundColor || '');
    var m = cur.match(/rgba?\(([^)]+)\)/);
    if (m){
      var parts = m[1].split(',').map(function(x){ return parseFloat(x); });
      if (parts.length >= 4 && isFinite(parts[3])) return parts[3];
    }
    return maskAlphaNow() / 100;
  }
  var maskLastWant = '', maskLastWritten = '';
  function decorateMask(){
    if (st.mask.mode === 'neutral') return;
    var el = ensureMaskEl(); if (!el) return;
    var c = maskColorRgb();
    var a = maskAlphaNow() / 100;
    var css = 'rgba(' + c[0] + ', ' + c[1] + ', ' + c[2] + ', ' + a.toFixed(4) + ')';
    var cur = el.style.getPropertyValue('background-color');
    /* 浏览器会把颜色值规范化（如 0.7500→0.75），所以比较“上次写入的规范化结果”，避免观察器自激死循环 */
    if (css === maskLastWant && cur === maskLastWritten) return;
    el.style.setProperty('background', css, 'important');
    el.style.setProperty('background-color', css, 'important');
    el.style.setProperty('background-image', 'none', 'important');
    maskLastWant = css;
    maskLastWritten = el.style.getPropertyValue('background-color');
  }
  function applyMask(){
    var el = ensureMaskEl();
    if (st.mask.mode === 'neutral'){
      /* 中性遮罩：交回 W1Alpha 自己写 rgba(13,17,26,alpha) */
      return;
    }
    decorateMask();
  }
  function syncMaskAlphaFromApi(){
    var raw = alphaApiRaw();
    if (raw && raw.maskAlpha != null && isFinite(Number(raw.maskAlpha))){
      var mv = Math.round(clamp(Number(raw.maskAlpha), 0, 100));
      if (mv !== st.mask.alpha){ st.mask.alpha = mv; save(); }
    }
    var rawMode = raw && raw.mode;
    if (rawMode && ['glass','solid','both'].indexOf(rawMode) >= 0 && rawMode !== bgModeCache){
      bgModeCache = rawMode;
      if (st.w1Mode !== rawMode){ st.w1Mode = rawMode; save(); }
    }
  }
  var bgModeCache = 'glass';

  /* ==========================================================================
     D. 情绪色背景层 + 播放按钮统一反色
     ========================================================================== */
  function ensureBgLayer(){
    var el = document.getElementById('bmMtBgLayer');
    if (!el){
      el = document.createElement('div');
      el.id = 'bmMtBgLayer';
      el.setAttribute('aria-hidden', 'true');
      var b = document.body;
      var anchor = document.getElementById('bgFx') || document.getElementById('bgVideo');
      if (anchor && anchor.parentNode === b) b.insertBefore(el, anchor);
      else b.insertBefore(el, b.firstChild);
    }
    return el;
  }
  function applyBg(){
    var el = ensureBgLayer(); if (!el) return;
    var emo = readEmotion();
    var P = emo.p, B = emo.b;
    var mode = st.bg.mode;
    var useEmotion = (mode === 'emotion') || (mode === 'auto' && isEmotionActive());
    var tint = clamp(st.bg.tint, 0, 100) / 100;
    var css = '', op = 0;
    if (mode === 'custom'){
      var c = parseHex(st.bg.color);
      var cs = c[0] + ',' + c[1] + ',' + c[2];
      css = 'radial-gradient(circle at 16% 8%, rgba(' + cs + ',.62), transparent 58%), radial-gradient(circle at 86% 6%, rgba(' + cs + ',.42), transparent 54%), linear-gradient(160deg, rgba(' + cs + ',.56), rgba(' + cs + ',.3))';
      op = tint;
    } else if (useEmotion){
      var ps = P.join(','), bs = B.join(',');
      css = 'radial-gradient(circle at 16% 8%, rgba(' + ps + ',.46), transparent 58%), radial-gradient(circle at 86% 6%, rgba(' + bs + ',.36), transparent 54%), linear-gradient(160deg, rgba(' + ps + ',.26), rgba(' + bs + ',.22))';
      op = tint;
    } else {
      var ps2 = P.join(','), bs2 = B.join(',');
      css = 'radial-gradient(circle at 16% 8%, rgba(' + ps2 + ',0), transparent 58%), linear-gradient(160deg, rgba(' + ps2 + ',0), rgba(' + bs2 + ',0))';
      op = 0;
    }
    if (el.dataset.bmBgCss !== css){ el.dataset.bmBgCss = css; el.style.background = css; }
    if (el.dataset.bmBgOp !== String(op)){ el.dataset.bmBgOp = String(op); el.style.opacity = String(Number(op.toFixed(3))); }
  }
  var PLAY_BTN_SELS = ['#btnPlay', '#btnBigPlay', '#fxsPlay', '#btnMvPlay', '#fpPlayAll', '#bmePlayAll', '#pmOpPlay'];
  function forceStyleProp(el, k, v){
    /* W2UiFix 会锁住 10 键按钮/子元素的 CSSStyleDeclaration.setProperty；改走 style 属性整体写入绕过锁 */
    var pairs = [], seen = {};
    try{
      for (var i = 0; i < el.style.length; i++){
        var key = el.style[i];
        if (key === k || seen[key]) continue;
        seen[key] = 1;
        var val = el.style.getPropertyValue(key);
        var pri = el.style.getPropertyPriority(key);
        if (val) pairs.push(key + ':' + val + (pri ? ' !important' : ''));
      }
    }catch(e){}
    pairs.push(k + ':' + v + ' !important');
    try{ el.setAttribute('style', pairs.join(';')); }catch(e){}
  }
  function setImp(el, k, v){
    if (!el || !el.style) return;
    if (el.style.getPropertyValue(k) === v && el.style.getPropertyPriority(k) === 'important') return;
    try{ el.style.setProperty(k, v, 'important'); }catch(e){}
    try{
      if (el.style.getPropertyValue(k) !== v || el.style.getPropertyPriority(k) !== 'important') forceStyleProp(el, k, v);
    }catch(e){}
  }
  /* 用 inline !important 统一所有播放按钮：盖过各模块为某些键写的高优先级配色（尤其卡片 10 键的 #btnBigPlay） */
  function applyPlayInline(){
    var A = playInfo.a, B = playInfo.b;
    var ac = A.join(', '), bc = B.join(', ');
    var ink = 'rgb(' + playInfo.ink.join(', ') + ')';
    /* W49：内联渐变改为引用统一色源变量（--bm-accent* 由 @property 过渡），颜色切换时按钮自动平滑过渡 */
    var grad = 'linear-gradient(135deg, var(--bm-accent, rgb(' + ac + ')) 0%, var(--bm-accent-2, rgb(' + bc + ')) 100%)';
    var shadow = '0 8px 24px rgba(var(--bm-accent-rgb, ' + A.join(',') + '), .42), inset 0 1px 0 rgba(255,255,255,.40), inset 0 -8px 14px rgba(0,0,0,.14)';
    for (var i = 0; i < PLAY_BTN_SELS.length; i++){
      var el = document.querySelector(PLAY_BTN_SELS[i]);
      if (!el) continue;
      setImp(el, 'background-image', grad);
      setImp(el, 'background-color', 'var(--bm-accent, rgb(' + ac + '))');
      setImp(el, 'color', ink);
      setImp(el, '-webkit-text-fill-color', ink);
      setImp(el, 'border-color', 'rgba(255,255,255,.26)');
      setImp(el, 'box-shadow', shadow);
      setImp(el, 'text-shadow', '0 1px 1px rgba(0,0,0,.30)');
      var svgs = el.querySelectorAll('svg.ic, svg');
      for (var s = 0; s < svgs.length; s++){
        setImp(svgs[s], 'color', ink);
        setImp(svgs[s], 'fill', 'currentColor');
        setImp(svgs[s], 'filter', 'drop-shadow(0 1px 1.2px rgba(0,0,0,.46)) drop-shadow(0 -1px 0 rgba(255,255,255,.22))');
        var uses = svgs[s].querySelectorAll('use');
        for (var u = 0; u < uses.length; u++) setImp(uses[u], 'fill', 'currentColor');
      }
      var spans = el.querySelectorAll('span');
      for (var k = 0; k < spans.length; k++){
        setImp(spans[k], 'color', ink);
        setImp(spans[k], '-webkit-text-fill-color', ink);
      }
    }
    /* 丢弃本次自身写入产生的 style 变更记录，避免 playGuard 观察器自激 */
    for (var g = 0; g < playGuard.length; g++){ try{ playGuard[g].takeRecords(); }catch(e){} }
  }
  function applyPlay(){
    var A, B;
    if (st.play.mode === 'fixed'){
      A = parseHex(st.play.color);
      B = shiftColor(A, 26, 0.07);
    } else {
      var emo = readEmotion();
      A = emo.p; B = emo.b;
    }
    var res = computePlayInk(A, B);
    playInfo = { a: A, b: B, ink: res.ink, inverted: res.inverted, ratio: res.ratio, bright: res.bright, mode: st.play.mode };
    var body = document.body; if (!body) return;
    setProp(body, '--bm-play-a', A.join(','));
    setProp(body, '--bm-play-b', B.join(','));
    setProp(body, '--bm-play-ink', 'rgb(' + res.ink.join(', ') + ')');
    setProp(body, '--bm-play-ink-hex', toHex(res.ink));
    setProp(body, '--bm-play-glow', 'rgba(' + A.join(',') + ', .42)');
    setClass(body, 'bm-pt-unified', true);
    window.__bmMtPlayInfo = playInfo;
    safe(applyPlayInline, 'playInline');
    updatePopupStyle();
  }

  /* K歌独立弹出窗口：把同一套播放按钮颜色/反色注入到 #btnToggle */
  function popupStyleCss(){
    var p = playInfo; if (!p) return '';
    var A = p.a.join(','), B = p.b.join(','), ink = 'rgb(' + p.ink.join(', ') + ')';
    return '#btnToggle.btn.pink{background:linear-gradient(135deg,rgb(' + A + ') 0%,rgb(' + B + ') 100%) !important;background-image:linear-gradient(135deg,rgb(' + A + ') 0%,rgb(' + B + ') 100%) !important;color:' + ink + ' !important;-webkit-text-fill-color:' + ink + ' !important;border:1px solid rgba(255,255,255,.26) !important;box-shadow:0 10px 26px rgba(' + A + ',.42), inset 0 1px 0 rgba(255,255,255,.4) !important;text-shadow:0 1px 1px rgba(0,0,0,.3) !important;font-weight:800 !important;transition:transform .14s cubic-bezier(.22,.72,.24,1) !important;}'
      + '#btnToggle.btn.pink:hover{filter:brightness(1.08) saturate(1.05) !important;transform:scale(1.06) !important;}#btnToggle.btn.pink:active{transform:scale(.96) !important;}';
  }
  function injectPopupStyle(w){
    try{
      if (!w || w.closed) return;
      var d = w.document; if (!d || !d.head) return;
      if (!d.getElementById('btnToggle')) return;
      var s = d.getElementById('bmMtPopStyle');
      if (!s){ s = d.createElement('style'); s.id = 'bmMtPopStyle'; d.head.appendChild(s); }
      var css = popupStyleCss();
      if (s.textContent !== css) s.textContent = css;
    }catch(e){}
  }
  function updatePopupStyle(){ try{ if (mtPopupWin && !mtPopupWin.closed) injectPopupStyle(mtPopupWin); }catch(e){} }
  function installPopupHook(){
    if (popupHooked) return;
    popupHooked = true;
    try{
      if (typeof window.open === 'function') origOpen = window.open;
      window.open = function(url, name){
        var w = origOpen ? origOpen.apply(window, arguments) : null;
        try{
          if (w && name === 'bm_ktv_pop_win'){
            mtPopupWin = w;
            [60, 260, 700, 1400].forEach(function(ms){
              setTimeout(function(){ injectPopupStyle(w); }, ms);
            });
          }
        }catch(e){}
        return w;
      };
    }catch(e){}
  }

  /* ==========================================================================
     E. 设置 UI 注入（性能与硬件面板 #bmPhSec / 设置中心 W10 / 外观面板 lookPop）
     ========================================================================== */
  function segHtml(){
    return '<div class="bm-mt-seg" role="group" aria-label="动效总开关">'
      + '<button type="button" class="bm-mt-segbtn" data-bm-motion="auto">自动(按硬件档)</button>'
      + '<button type="button" class="bm-mt-segbtn" data-bm-motion="on">始终开</button>'
      + '<button type="button" class="bm-mt-segbtn" data-bm-motion="reduced">精简</button>'
      + '<button type="button" class="bm-mt-segbtn" data-bm-motion="off">关闭</button>'
      + '</div>';
  }
  function rowsHtml(){
    return '<div class="bm-mt-wrap">'
      + '<div class="bm-mt-row"><span class="bm-mt-lb">动效总开关</span>' + segHtml() + '</div>'
      + '<div class="bm-mt-note" data-bm-mt-note="motion">当前生效：—</div>'
      + '<div class="bm-mt-row"><span class="bm-mt-lb">播放按钮颜色</span>'
      +   '<select class="bm-mt-sel" data-bm-mt="playMode" aria-label="播放按钮颜色模式"><option value="emotion">情绪色（随歌曲/主题）</option><option value="fixed">固定色</option></select>'
      +   '<input type="color" class="bm-mt-color" data-bm-mt="playColor" value="#ff5c7a" aria-label="播放按钮固定色" title="固定色（可配合上一项选择「固定色」）">'
      + '</div>'
      + '<div class="bm-mt-row"><span class="bm-mt-lb">情绪色背景</span>'
      +   '<select class="bm-mt-sel" data-bm-mt="bgMode" aria-label="情绪色背景模式"><option value="auto">自动（随歌情绪时铺底）</option><option value="emotion">始终铺情绪色背景</option><option value="custom">自定义背景色</option></select>'
      +   '<input type="color" class="bm-mt-color" data-bm-mt="bgColor" value="#0c0e17" aria-label="自定义背景色" title="自定义背景色">'
      +   '<input type="range" class="bm-mt-range" data-bm-mt="bgTint" min="0" max="100" step="1" value="55" aria-label="背景色强度">'
      +   '<b class="bm-mt-num" data-bm-mt-val="bgTint">55%</b>'
      + '</div>'
      + '<div class="bm-mt-row"><span class="bm-mt-lb">纯色遮罩</span>'
      +   '<select class="bm-mt-sel" data-bm-mt="maskMode" aria-label="纯色遮罩颜色模式"><option value="neutral">中性深灰蓝</option><option value="inverse">情绪色反色</option><option value="custom">自定义颜色</option></select>'
      +   '<input type="color" class="bm-mt-color" data-bm-mt="maskColor" value="#0d111a" aria-label="遮罩自定义颜色" title="遮罩自定义颜色">'
      +   '<input type="range" class="bm-mt-range" data-bm-mt="maskAlpha" min="0" max="100" step="1" value="60" aria-label="纯色遮罩不透明度">'
      +   '<b class="bm-mt-num" data-bm-mt-val="maskAlpha">60%</b>'
      + '</div>'
      + '<div class="bm-mt-row"><span class="bm-mt-lb">背景模式</span>'
      +   '<div class="bm-mt-seg" role="group" aria-label="背景模式">'
      +   '<button type="button" class="bm-mt-segbtn" data-bm-bgmode="glass">毛玻璃背景</button>'
      +   '<button type="button" class="bm-mt-segbtn" data-bm-bgmode="solid">纯色半透明遮罩</button>'
      +   '<button type="button" class="bm-mt-segbtn" data-bm-bgmode="both">两者叠加</button>'
      +   '</div></div>'
      + '<div class="bm-mt-note">遮罩不透明度调低可更多看到后面的视频与特效；颜色/遮罩/背景与外观面板、性能面板实时同步并记忆。</div>'
      + '</div>';
  }
  function ensureW10Card(){
    var panel = document.getElementById('bmW10SetPanel'); if (!panel) return false;
    if (document.getElementById('bmMtSetCard')) return true;
    var pane = panel.querySelector('[data-w10-pane="look"]'); if (!pane) return false;
    var card = document.createElement('div');
    card.id = 'bmMtSetCard';
    card.className = 'w10-card bm-mt-card';
    card.innerHTML = '<div class="w10-card-h"><b>🎬 动效与情绪色</b><span>统一曲线 --bm-ease / --bm-dur-* · 总开关默认开 · 播放按钮反色 · 遮罩/背景自定义</span></div>' + rowsHtml();
    var first = pane.querySelector('.w10-card');
    if (first && first.parentNode === pane) pane.insertBefore(card, first.nextSibling);
    else pane.insertBefore(card, pane.firstChild);
    syncUi();
    return true;
  }
  function ensurePhGroup(){
    var sec = document.getElementById('bmPhSec'); if (!sec) return false;
    if (document.getElementById('bmPhMotionGroup')) return true;
    var root = document.getElementById('bmPhRoot') || sec.querySelector('.bm-ph-root'); if (!root) return false;
    var g = document.createElement('div');
    g.id = 'bmPhMotionGroup';
    g.className = 'bm-ph-group';
    g.setAttribute('data-bm-ph-group', 'motion');
    g.innerHTML = '<div class="bm-ph-gt">🎬 动效总开关 <span class="bm-ph-gtag">统一曲线 · 默认开</span></div>'
      + '<div class="bm-ph-tiers" role="group" aria-label="动效总开关">'
      + '<button type="button" class="bm-ph-tier" id="bmPhMotionAuto" data-bm-motion="auto">自动（按硬件档）</button>'
      + '<button type="button" class="bm-ph-tier" id="bmPhMotionOn" data-bm-motion="on">始终开</button>'
      + '<button type="button" class="bm-ph-tier" id="bmPhMotionReduced" data-bm-motion="reduced">精简</button>'
      + '<button type="button" class="bm-ph-tier" id="bmPhMotionOff" data-bm-motion="off">关闭</button>'
      + '</div>'
      + '<div class="bm-ph-reason" id="bmPhMotionState" data-bm-mt-note="motion">当前生效：—</div>';
    var tier = document.getElementById('bmPhTierCard');
    if (tier && tier.parentNode === root) root.insertBefore(g, tier.nextSibling);
    else root.insertBefore(g, root.firstChild);
    syncUi();
    return true;
  }
  function ensureLookSec(){
    var pop = document.getElementById('lookPop'); if (!pop) return false;
    if (document.getElementById('bmMtLookSec')) return true;
    var sec = document.createElement('div');
    sec.id = 'bmMtLookSec';
    sec.className = 'bm-mt-look-sec';
    sec.innerHTML = '<div class="look-title">动效与色彩（统一动效 · 情绪色播放按钮 · 遮罩/背景）</div>' + rowsHtml();
    pop.appendChild(sec);
    syncUi();
    return true;
  }
  function eachCtrl(key, fn){
    var list = document.querySelectorAll('[data-bm-mt="' + key + '"]');
    for (var i = 0; i < list.length; i++) fn(list[i]);
  }
  function syncUi(){
    if (!document.body) return;
    var btns = document.querySelectorAll('[data-bm-motion]');
    for (var i = 0; i < btns.length; i++){
      var b = btns[i];
      var on = b.getAttribute('data-bm-motion') === st.motion;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      var ap = on ? 'true' : 'false';
      if (b.getAttribute('aria-pressed') !== ap) b.setAttribute('aria-pressed', ap);
    }
    var note = '当前生效：' + (effMotion === 'on' ? '完整动效' : (effMotion === 'reduced' ? '精简' : '关闭')) + '（' + effReason + '）';
    var notes = document.querySelectorAll('[data-bm-mt-note="motion"]');
    for (var n = 0; n < notes.length; n++){ if (notes[n].textContent !== note) notes[n].textContent = note; }
    eachCtrl('playMode', function(el){ if (el.value !== st.play.mode) el.value = st.play.mode; });
    eachCtrl('playColor', function(el){ if (el.value !== st.play.color) el.value = st.play.color; });
    eachCtrl('bgMode', function(el){ if (el.value !== st.bg.mode) el.value = st.bg.mode; });
    eachCtrl('bgColor', function(el){ if (el.value !== st.bg.color) el.value = st.bg.color; });
    eachCtrl('bgTint', function(el){ if (document.activeElement !== el && el.value !== String(st.bg.tint)) el.value = String(st.bg.tint); });
    eachCtrl('maskMode', function(el){ if (el.value !== st.mask.mode) el.value = st.mask.mode; });
    eachCtrl('maskColor', function(el){ if (el.value !== st.mask.color) el.value = st.mask.color; });
    eachCtrl('maskAlpha', function(el){ if (document.activeElement !== el && el.value !== String(st.mask.alpha)) el.value = String(st.mask.alpha); });
    var vTint = document.querySelectorAll('[data-bm-mt-val="bgTint"]');
    for (var a = 0; a < vTint.length; a++){ var t1 = st.bg.tint + '%'; if (vTint[a].textContent !== t1) vTint[a].textContent = t1; }
    var vAlpha = document.querySelectorAll('[data-bm-mt-val="maskAlpha"]');
    for (var c = 0; c < vAlpha.length; c++){ var t2 = st.mask.alpha + '%'; if (vAlpha[c].textContent !== t2) vAlpha[c].textContent = t2; }
    var raw = alphaApiRaw();
    var mode = (raw && raw.mode) ? raw.mode : bgModeCache;
    var bms = document.querySelectorAll('[data-bm-bgmode]');
    for (var g = 0; g < bms.length; g++){
      var onM = bms[g].getAttribute('data-bm-bgmode') === mode;
      if (bms[g].classList.contains('on') !== onM) bms[g].classList.toggle('on', onM);
      var ap2 = onM ? 'true' : 'false';
      if (bms[g].getAttribute('aria-pressed') !== ap2) bms[g].setAttribute('aria-pressed', ap2);
    }
  }
  function setMotion(mode){
    if (['auto','on','reduced','off'].indexOf(mode) < 0) mode = 'auto';
    st.motion = mode;
    applyMotion();
    save();
    syncUi();
  }
  function afterAlphaChanged(){
    var raw = alphaApiRaw();
    if (raw){
      var rm = raw.mode;
      if (rm && ['glass','solid','both'].indexOf(rm) >= 0 && st.w1Mode !== rm){ st.w1Mode = rm; save(); }
    }
    if (raw && raw.maskAlpha != null && isFinite(Number(raw.maskAlpha))){
      var mv = Math.round(clamp(Number(raw.maskAlpha), 0, 100));
      if (st.mask.alpha !== mv){ st.mask.alpha = mv; save(); }
    }
    safe(function(){ applyMask(); }, 'maskAfterAlpha');
    applyAlphaScope(true);
    syncUi();
  }
  function hookAlpha(){
    var api = window.__bmW1Alpha;
    if (!api || api.__bmMtHooked) return;
    api.__bmMtHooked = true;
    try{
      var origSet = api.set;
      if (typeof origSet === 'function') api.set = function(p){ var r = origSet.call(api, p); afterAlphaChanged(); return r; };
      var origApply = api.apply;
      if (typeof origApply === 'function') api.apply = function(){ var r = origApply.call(api); afterAlphaChanged(); return r; };
      var origSetMode = api.setMode;
      if (typeof origSetMode === 'function') api.setMode = function(m){ var r = origSetMode.call(api, m); afterAlphaChanged(); return r; };
      var origOpen = api.openPop;
      if (typeof origOpen === 'function') api.openPop = function(){ var r = origOpen.call(api); setTimeout(function(){ syncUi(); }, 30); return r; };
    }catch(e){}
  }
  function bindUiEvents(){
    document.addEventListener('click', function(e){
      var t = e.target; if (!t || !t.closest) return;
      var mb = t.closest('[data-bm-motion]');
      if (mb && mb.closest('#bmMtSetCard, #bmMtLookSec, #bmPhMotionGroup, #bmPhSec')){
        e.preventDefault(); e.stopPropagation();
        setMotion(mb.getAttribute('data-bm-motion'));
        return;
      }
      var gm = t.closest('[data-bm-bgmode]');
      if (gm && gm.closest('#bmMtSetCard, #bmMtLookSec')){
        e.preventDefault(); e.stopPropagation();
        var mode = gm.getAttribute('data-bm-bgmode');
        try{ if (window.__bmW1Alpha && window.__bmW1Alpha.setMode) window.__bmW1Alpha.setMode(mode); }catch(err){}
        afterAlphaChanged();
        return;
      }
    }, true);
    function onCtrl(e){
      var t = e.target; if (!t || !t.getAttribute) return;
      var key = t.getAttribute('data-bm-mt'); if (!key) return;
      if (!t.closest('#bmMtSetCard, #bmMtLookSec')) return;
      if (key === 'playMode'){ st.play.mode = (t.value === 'fixed') ? 'fixed' : 'emotion'; applyPlay(); save(); syncUi(); }
      else if (key === 'playColor'){ st.play.color = normHex(t.value, DEF.play.color); st.play.mode = 'fixed'; applyPlay(); save(); syncUi(); }
      else if (key === 'bgMode'){ st.bg.mode = (['auto','emotion','custom'].indexOf(t.value) >= 0) ? t.value : 'auto'; applyBg(); save(); syncUi(); }
      else if (key === 'bgColor'){ st.bg.color = normHex(t.value, DEF.bg.color); st.bg.mode = 'custom'; applyBg(); save(); syncUi(); }
      else if (key === 'bgTint'){ st.bg.tint = Math.round(clamp(t.value, 0, 100)); applyBg(); save(); syncUi(); }
      else if (key === 'maskMode'){
        st.mask.mode = (['neutral','inverse','custom'].indexOf(t.value) >= 0) ? t.value : 'neutral';
        if (st.mask.mode === 'neutral'){ try{ if (window.__bmW1Alpha && window.__bmW1Alpha.apply) window.__bmW1Alpha.apply(); }catch(err){} }
        applyMask(); save(); syncUi();
      }
      else if (key === 'maskColor'){ st.mask.color = normHex(t.value, DEF.mask.color); st.mask.mode = 'custom'; applyMask(); save(); syncUi(); }
      else if (key === 'maskAlpha'){
        st.mask.alpha = Math.round(clamp(t.value, 0, 100));
        try{ if (window.__bmW1Alpha && window.__bmW1Alpha.set) window.__bmW1Alpha.set({ maskAlpha: st.mask.alpha }); }catch(err){}
        applyMask(); save(); syncUi();
      }
    }
    document.addEventListener('input', function(e){
      var t = e.target;
      if (t && t.getAttribute && t.getAttribute('data-bm-mt') && t.type === 'range') onCtrl(e);
    }, false);
    document.addEventListener('change', function(e){
      var t = e.target;
      if (t && t.getAttribute && t.getAttribute('data-bm-mt')) onCtrl(e);
    }, false);
    /* 面板内透明度滑条实时跟手：捕获 input/change 后立刻重放本片段作用域 */
    document.addEventListener('input', function(e){
      var t = e.target; if (!t || !t.closest) return;
      if (t.closest('#bmCardAlphaPop')) setTimeout(function(){ afterAlphaChanged(); }, 0);
    }, true);
    document.addEventListener('change', function(e){
      var t = e.target; if (!t || !t.closest) return;
      if (t.closest('#bmCardAlphaPop')) setTimeout(function(){ afterAlphaChanged(); }, 0);
    }, true);
    /* 主题/亮暗切换后即时同步播放按钮/背景色 */
    document.addEventListener('click', function(e){
      var t = e.target; if (!t || !t.closest) return;
      if (t.closest('#lookThemeChips [data-theme], #lookLumChips [data-lum]')){
        setTimeout(function(){ safe(applyPlay, 'themePlay'); safe(applyBg, 'themeBg'); }, 60);
        setTimeout(function(){ safe(applyPlay, 'themePlay2'); safe(applyBg, 'themeBg2'); }, 420);
      }
    }, false);
  }

  /* ==========================================================================
     F. 观察器与巡检（无 rAF）
     ========================================================================== */
  var bodyAttrObs = null;
  function startObservers(){
    if (typeof MutationObserver === 'undefined') return;
    if (!bodyObs){
      /* 只监听节点增删（轻量）：不监听子树 style/class，避免歌词扫色/透明度写入放大成高频回调 */
      bodyObs = new MutationObserver(function(muts){
        for (var i = 0; i < muts.length; i++){
          var m = muts[i];
          if (m.type === 'childList' && m.addedNodes && m.addedNodes.length){ domDirty = true; break; }
        }
      });
      try{ bodyObs.observe(document.body, { childList: true, subtree: true }); }catch(e){}
    }
    if (!bodyAttrObs){
      bodyAttrObs = new MutationObserver(function(muts){
        for (var i = 0; i < muts.length; i++){
          var a = muts[i].attributeName;
          if (a === 'class'){
            /* W1Alpha 每 700ms 可能重新加回文字类：在微任务里立刻摘掉，避免歌词被统一 opacity */
            if (curTxtOn && document.body.classList.contains('bm-w1-text-op-on')){ document.body.classList.remove('bm-w1-text-op-on'); dbg.obsClass++; dbg.strip++; }
            if (curTxtOn) pinTextVars(true);
            domDirty = true; break;
          }
          if (a === 'data-theme'){ domDirty = true; break; }
          if (a === 'style' && curTxtOn){
            /* W1Alpha / 原生透明度模块会重写 --bm-w1-text-op / --pm-lyr-op；发现被改就立刻钉回 1 */
            var bs = document.body.style;
            if (bs.getPropertyValue('--bm-w1-text-op') !== '1' || bs.getPropertyPriority('--bm-w1-text-op') !== 'important' || bs.getPropertyValue('--pm-lyr-op') !== '1' || bs.getPropertyPriority('--pm-lyr-op') !== 'important'){
              pinTextVars(true);
            }
            break;
          }
        }
      });
      try{ bodyAttrObs.observe(document.body, { attributes: true, attributeFilter: ['class', 'data-theme', 'style'] }); }catch(e){}
    }
  }
  /* W54 性能：620ms 巡检门控（低帧元凶 #1）。
     原实现每 620ms 无条件跑全套 ensure 系列 / apply 系列 / syncUi：实测单次 ~10ms（每次 25×querySelectorAll、16×querySelector、
     全量按钮 closest + 样式写入、2×getComputedStyle），是页面里最重的常驻定时任务；在真实全屏/几百行歌词的大 DOM 下更大。
     现在只有「影响输出的状态签名」变化、或距上次全量巡检 ≥ 4000ms（兜底外部 DOM 重建）时才真正执行，其余 tick 直接返回。 */
  var _w54TickSigLast = '', _w54TickFullAt = 0;
  function _w54TickSig(){
    try{
      var ai = alphaInfo() || {};
      return [effMotion, effReason, st.motion, st.play.mode, st.play.color, st.bg.mode, st.bg.tint, st.bg.color,
              st.mask.mode, st.mask.color, st.mask.alpha, st.w1Mode, bgModeCache,
              ai.txtOn ? 1 : 0, ai.txtVal, ai.btnOn ? 1 : 0, ai.btnVal,
              document.fullscreenElement ? 1 : 0].join('|');
    }catch(e){ return 'err' + Math.random(); }
  }
  function tick(){
    if (!document.body) return;
    var _w54now = Date.now();
    var _w54sig = _w54TickSig();
    if (_w54sig === _w54TickSigLast && (_w54now - _w54TickFullAt) < 4000) return;
    _w54TickSigLast = _w54sig;
    _w54TickFullAt = _w54now;
    safe(ensureHooks, 'hooks');
    safe(applyMotion, 'motion');
    safe(ensurePhGroup, 'phGroup');
    safe(ensureW10Card, 'w10Card');
    safe(ensureLookSec, 'lookSec');
    safe(ensureCtlObserver, 'ctlObs');
    safe(ensureCardOffObservers, 'cardObs');
    safe(observeLyrics, 'obsLyrics');
    safe(syncMaskAlphaFromApi, 'maskAlphaSync');
    safe(applyMask, 'mask');
    safe(applyPlay, 'play');
    safe(applyBg, 'bg');
    safe(function(){ applyTextScope(false); }, 'textScope');
    safe(function(){ applyBtnScope(false); }, 'btnScope');
    safe(syncUi, 'syncUi');
  }
  var playGuard = [];
  function ensurePlayGuard(){
    if (typeof MutationObserver === 'undefined') return;
    for (var i = 0; i < PLAY_BTN_SELS.length; i++){
      var el = document.querySelector(PLAY_BTN_SELS[i]);
      if (!el || el.__bmMtPlayGuard) continue;
      el.__bmMtPlayGuard = true;
      (function(node){
        var mo = new MutationObserver(function(){ safe(applyPlayInline, 'playGuard'); });
        try{ mo.observe(node, { attributes: true, attributeFilter: ['style'], subtree: true }); }catch(e){}
        playGuard.push(mo);
      })(el);
    }
  }
  function ensureHooks(){
    hookAlpha();
    installPopupHook();
    ensureMaskEl();
    ensurePlayGuard();
  }

  /* ==========================================================================
     G. 启动 + API
     ========================================================================== */
  function boot(){
    if (booted) return;
    if (!document.body) return;
    booted = true;
    try{
      try{ localStorage.setItem(LS_KEY, JSON.stringify(st)); }catch(e0){}
      try{ sessionStorage.setItem(LS_KEY, JSON.stringify(st)); }catch(e0){}
      ensureBgLayer();
      ensureMaskEl();
      hookAlpha();
      installPopupHook();
      /* 同标签刷新：服务端 ui_prefs 可能滞后（测试里非 GET 被 mock），用本会话保存值补回 W1Alpha 的遮罩透明度/背景模式 */
      if (sessionRestored){
        try{
          var wantMode = st.w1Mode;
          var wantAlpha = Number(st.mask.alpha);
          var rawA = alphaApiRaw();
          /* 先补遮罩透明度，再补背景模式（避免后一步读回旧透明度覆盖已恢复值） */
          if (rawA && isFinite(wantAlpha) && Number(rawA.maskAlpha) !== wantAlpha && window.__bmW1Alpha && window.__bmW1Alpha.set){
            window.__bmW1Alpha.set({ maskAlpha: wantAlpha });
          }
          rawA = alphaApiRaw();
          if (rawA && wantMode && ['glass','solid','both'].indexOf(wantMode) >= 0 && rawA.mode !== wantMode && window.__bmW1Alpha && window.__bmW1Alpha.setMode){
            window.__bmW1Alpha.setMode(wantMode);
          }
        }catch(e0){}
      }
      syncMaskAlphaFromApi();
      ensureCtlObserver();
      ensureCardOffObservers();
      applyMotion();
      applyPlay();
      applyBg();
      applyMask();
      applyAlphaScope(true);
      ensurePhGroup();
      ensureW10Card();
      ensureLookSec();
      bindUiEvents();
      startObservers();
      tickTimer = setInterval(tick, 620);
      setTimeout(tick, 80);
      setTimeout(tick, 420);
      setTimeout(function(){ domDirty = true; tick(); }, 1200);
      window.__bmMotionTheme.ready = true;
    }catch(e){
      errors.push('boot:' + String(e && e.message || e));
      try{ console.warn('[bmMotionTheme] boot failed', e); }catch(e2){}
      window.__bmMotionTheme.bootError = String(e && e.stack || e);
    }
  }
  function start(){
    if (started) return;
    started = true;
    boot();
  }

  var api = {
    version: VERSION,
    ready: false,
    get: function(){ return clone(st); },
    state: function(){
      return {
        version: VERSION, ready: !!api.ready,
        motion: st.motion, effective: effMotion, reason: effReason,
        tier: effTier, hot: effHot,
        dur: (function(){ var d = DURS[effMotion] || DURS.on; return { fast: d.fast, base: d.base, slow: d.slow }; })(),
        play: clone(st.play), bg: clone(st.bg), mask: clone(st.mask),
        w1Mode: st.w1Mode || bgModeCache,
        playInfo: clone(playInfo),
        alphaScope: (function(){
          var a = alphaInfo();
          return {
            txtOn: !!a.txtOn, btnOn: !!a.btnOn, txtVal: a.txtVal, btnVal: a.btnVal,
            textCount: textEls.length, btnCount: btnTouched.length,
            lyricInlineOpacity: (function(){ var l = document.querySelectorAll('.lyric-line'); var n = 0; for (var i = 0; i < l.length; i++){ if (l[i].style.getPropertyValue('opacity') !== '') n++; } return n; })(),
            lyricClassOn: !!(document.body && document.body.classList.contains('bm-w1-text-op-on')),
            dbg: { strip: dbg.strip, obsClass: dbg.obsClass, varSet: dbg.varSet },
            bgMode: bgModeCache
          };
        })(),
        errors: errors.slice()
      };
    },
    set: function(patch){
      if (patch && typeof patch === 'object'){
        var merged = clone(st);
        if (patch.motion !== undefined) merged.motion = patch.motion;
        if (patch.play && typeof patch.play === 'object'){ merged.play = merged.play || {}; for (var k in patch.play) merged.play[k] = patch.play[k]; }
        if (patch.bg && typeof patch.bg === 'object'){ merged.bg = merged.bg || {}; for (var k2 in patch.bg) merged.bg[k2] = patch.bg[k2]; }
        if (patch.mask && typeof patch.mask === 'object'){ merged.mask = merged.mask || {}; for (var k3 in patch.mask) merged.mask[k3] = patch.mask[k3]; }
        st = sanitize(merged);
        applyMotion(); applyPlay(); applyBg();
        if (st.mask.mode === 'neutral'){ try{ if (window.__bmW1Alpha && window.__bmW1Alpha.apply) window.__bmW1Alpha.apply(); }catch(e){} }
        applyMask(); applyAlphaScope(true); save(); syncUi();
      }
      return api.state();
    },
    setMotion: function(m){ setMotion(m); return api.state(); },
    resolve: function(){ return resolveMotion(); },
    sync: function(){ tick(); return api.state(); },
    applyPlay: applyPlay,
    applyBg: applyBg,
    applyMask: applyMask,
    applyAlphaScope: function(){ applyAlphaScope(true); return api.state().alphaScope; },
    computePlayInk: computePlayInk,
    popupStyle: popupStyleCss,
    openLook: function(){ try{ if (typeof window.openSettingsPop === 'function') window.openSettingsPop('lookPop'); }catch(e){} },
    _internals: { DURS: DURS, DEF: DEF, readEmotion: readEmotion, rgbToHsl: rgbToHsl, relLum: relLum, contrastLum: contrastLum, alphaInfo: alphaInfo, maskAlphaNow: maskAlphaNow, maskColorRgb: maskColorRgb }
  };
  window.__bmMotionTheme = api;
  window.__bmMtPlayInfo = playInfo;

  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', start, { once: true });
    if (document.body && document.getElementById('bmW6Ctl')) setTimeout(start, 0);
  } else {
    start();
  }
})();
