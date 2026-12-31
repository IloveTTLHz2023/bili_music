
/* ===== W44 统一 K 歌歌词引擎（逻辑层）====================================================
   · 一个配置中心 / 一套版式 / 一套切换形式：window.__bmKtvLyric
   · 版式 layouts: mv = KTV MV 经典双行（当前句大字居中 + 下一句预告，逐字扫色）
                   lr = 左右双栏大字（左=当前句 右=下一句，字体按屏幕自动 fit 满屏，默认无特效整句高亮）
                   fill = 巨幕居中（单句超大字）
     —— bm24 KTV 组件沿用旧属性 data-bm24-lyrmode="stack|lr|fill"，本引擎把 stack 语义升级为 MV 双行，
        并通过既有按钮回流（setLyricUiMain / 弹窗广播 / LS 持久化）保证主窗、独立窗、底栏循环钮一致。
   · 切换形式 switchModes: sweep(逐字·卡拉OK，默认) / fade(整句淡入) / pop(弹跳) / glow(霓虹辉光) / none(无特效·硬切)
   · 全屏舞台 KTV2（#fxStage.bm-ktv2-on 旧「错行双排」斜排）由本引擎的 CSS 层统一改为水平 MV 双行，并做同源字号 fit。
   · 性能：零常驻 rAF / 零定时器 / 零网络；只在文本变化、ResizeObserver、模式切换时 rAF 合并一次测量；
          字号用 canvas measureText（不触发布局）；左右大字无特效模式 CSS 层零 filter / 零动画。
   ============================================================================ */
(function(){
  'use strict';
  if (window.__bmKtvLyric && window.__bmKtvLyric.__w44) return;

  var VERSION = 'w44-ktvlyric-1';
  var LS_KEY = 'bm_w44_ktv_lyric_v1';
  var LAYOUTS = [
    { id: 'mv', name: 'KTV MV 双行', legacy: 'stack', short: 'MV', desc: '当前句大字居中 + 下一句小字预告，水平不倾斜，逐字扫色高亮' },
    { id: 'lr', name: '左右双栏大字', legacy: 'lr', short: '左右', desc: '左栏当前句 / 右栏下一句，字号自动放大填满屏幕，可无特效整句高亮' },
    { id: 'fill', name: '巨幕居中', legacy: 'fill', short: '巨幕', desc: '单句超大字居中铺满画面' }
  ];
  var SWITCHES = [
    { id: 'sweep', name: '逐字·卡拉OK', legacyFx: 'none', desc: '从左到右逐字扫色填充，无换句动效（默认）' },
    { id: 'fade', name: '整句淡入', legacyFx: 'fade', desc: '整句高亮 + 淡入' },
    { id: 'pop', name: '弹跳', legacyFx: 'pop', desc: '整句高亮 + 弹跳' },
    { id: 'glow', name: '霓虹辉光', legacyFx: 'glow', desc: '逐字扫色 + 换句柔光' },
    { id: 'none', name: '无特效·硬切', legacyFx: 'none', desc: '整句高亮硬切，零动画零滤镜' }
  ];
  var LAYOUT_BY_ID = {}, LAYOUT_BY_LEGACY = { stack: 'mv', lr: 'lr', fill: 'fill' }, SWITCH_BY_ID = {}, SWITCH_BY_FX = {};
  LAYOUTS.forEach(function(x){ LAYOUT_BY_ID[x.id] = x; LAYOUT_BY_LEGACY[x.legacy] = x.id; });
  SWITCHES.forEach(function(x){ SWITCH_BY_ID[x.id] = x; });

  var st = {
    layout: 'mv', switchMode: 'sweep', lowEnd: 'auto',
    nofx: false, reduced: false, lowEndHw: false,
    fsCur: 0, fsNext: 0, k2FsA: 0, k2FsB: 0,
    _busy: false, _lastMode: '', _lastFx: '', _lastAnimTxt: '', _animToken: 0
  };
  var pending = false, measureCtx = null, measureCache = {}, measureCacheN = 0;
  var roRoot = null, roStage = null, roEls = [];
  var lastLayoutWritten = '';

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qs(sel, r){ try{ return (r || document).querySelector(sel); }catch(e){ return null; } }
  function qsa(sel, r){ try{ return Array.prototype.slice.call((r || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function lsGetRaw(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function lsSetRaw(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
  function rootEl(){ return $('bmKtv24Root'); }
  function stageEl(){ return $('fxStage'); }
  function isPopDoc(){
    try{
      if (document.documentElement && document.documentElement.getAttribute('data-bm24-popdoc') === '1') return true;
      if (document.body && document.body.classList.contains('bm24-pop-body')) return true;
    }catch(e){}
    return false;
  }
  function setAttrIf(el, k, v){ try{ if (el && el.getAttribute(k) !== v) el.setAttribute(k, v); }catch(e){} }
  function setVarIf(el, k, v){ try{ if (el && el.style.getPropertyValue(k) !== v) el.style.setProperty(k, v); }catch(e){} }
  function r1(v){ return Math.round(Number(v) * 10) / 10; }
  function raf(fn){
    try{
      if (window.requestAnimationFrame) return window.requestAnimationFrame(fn);
    }catch(e){}
    return setTimeout(fn, 16);
  }
  function micro(fn){
    try{
      if (window.queueMicrotask){ window.queueMicrotask(fn); return; }
      if (window.Promise){ Promise.resolve().then(fn); return; }
    }catch(e){}
    setTimeout(fn, 0);
  }
  function clearBusySoon(){
    st._busy = true;
    micro(function(){ st._busy = false; });
  }
  /* ---------------- 状态读写 ---------------- */
  function loadLS(){
    var raw = lsGetRaw(LS_KEY), o = null;
    if (raw){
      try{ o = JSON.parse(raw); }catch(e){ o = null; }
    }
    if (o && typeof o === 'object'){
      if (o.switch && SWITCH_BY_ID[o.switch]) st.switchMode = o.switch;
      if (o.lowEnd === '1' || o.lowEnd === '0' || o.lowEnd === 'auto') st.lowEnd = o.lowEnd;
      if (o.layout && LAYOUT_BY_ID[o.layout]) st._lsLayout = o.layout;
    }
    st._hadLS = !!raw;
  }
  function saveLS(){
    try{
      lsSetRaw(LS_KEY, JSON.stringify({ v: 1, layout: st.layout, switch: st.switchMode, lowEnd: st.lowEnd, at: Date.now() }));
    }catch(e){}
  }
  function detectHw(){
    var mq = false;
    try{ mq = !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches); }catch(e){}
    var b = document.body;
    var moOff = !!(b && b.classList && (b.classList.contains('bm-mo-off') || b.getAttribute('data-bm-motion') === 'off'));
    var moRed = !!(b && b.classList && b.classList.contains('bm-mo-reduced'));
    var nav = window.navigator || {};
    var hwLow = false;
    try{
      var hc = Number(nav.hardwareConcurrency); if (isFinite(hc) && hc > 0 && hc <= 2) hwLow = true;
      var dm = Number(nav.deviceMemory); if (isFinite(dm) && dm > 0 && dm <= 2) hwLow = true;
    }catch(e){}
    st.reduced = mq || moRed;
    st.lowEndHw = hwLow || moOff;
    var forced = st.lowEnd === '1' ? true : (st.lowEnd === '0' ? false : null);
    st.nofx = (forced === null) ? !!(mq || moOff || hwLow) : forced;
  }
  function readLayoutFromDom(){
    var root = rootEl(), m = '';
    try{ m = root ? String(root.getAttribute('data-bm24-lyrmode') || '') : ''; }catch(e){}
    return LAYOUT_BY_LEGACY[m] || st.layout || 'mv';
  }
  function readFxFromDom(){
    var root = rootEl(), fx = '';
    try{ fx = root ? String(root.getAttribute('data-bm24-lyrfx') || '') : ''; }catch(e){}
    return fx;
  }
  function layoutName(id){ return (LAYOUT_BY_ID[id] || LAYOUT_BY_ID.mv).name; }
  function switchName(id){ return (SWITCH_BY_ID[id] || SWITCH_BY_ID.sweep).name; }
  /* 当前版式下实际生效的切换形式：
     - 左右大字：无特效整句高亮为默认（fade 仍可淡入；sweep/glow/pop → none）
     - nofx / reduced-motion / 低端机：pop/glow → none；sweep 只在 MV/巨幕保留（核心逐字功能），lr 强制 none */
  function effectiveSwitch(){
    var sw = st.switchMode, lay = st.layout;
    if (st.nofx) return 'none';
    /* W47：lr（左右双栏/左右错开）不再强制降级为无扫色，与 mv/fill 共用同一逐字扫色填充；仅 nofx/reduced-motion 降级 */
    return sw;
  }
  function applyAttrs(){
    var b = document.body, h = document.documentElement, root = rootEl();
    var lay = st.layout, sw = st.switchMode, nf = st.nofx ? '1' : '0';
    setAttrIf(h, 'data-w44-kl-layout', lay); setAttrIf(b, 'data-w44-kl-layout', lay);
    setAttrIf(h, 'data-w44-kl-switch', sw); setAttrIf(b, 'data-w44-kl-switch', sw);
    setAttrIf(h, 'data-w44-kl-nofx', nf); setAttrIf(b, 'data-w44-kl-nofx', nf);
    setAttrIf(h, 'data-w44-kl-eff', effectiveSwitch()); setAttrIf(b, 'data-w44-kl-eff', effectiveSwitch());
    if (root) setAttrIf(root, 'data-w44-kl', lay + ':' + sw);
    lastLayoutWritten = lay;
  }
  /* ---------------- 界面文案/选中态同步（不改底栏 DOM 结构，只写文案） ---------------- */
  var LMODE_LABEL = { stack: 'MV 双行', lr: '左右双栏大字', fill: '巨幕居中' };
  var LFX_LABEL = { fade: '整句淡入', pop: '弹跳', glow: '霓虹辉光', none: '逐字·无动效' };
  var DOCK_SHORT = { mv: 'MV', lr: '左右', fill: '巨幕' };
  function setTxtIf(el, s){ if (el && el.textContent !== s) el.textContent = s; }
  function syncUiLabels(){
    var root = rootEl();
    if (root){
      qsa('[data-bm24-lmode]', root).forEach(function(b){
        var code = b.getAttribute('data-bm24-lmode');
        if (LMODE_LABEL[code]) setTxtIf(b, LMODE_LABEL[code]);
        b.classList.toggle('on', LAYOUT_BY_LEGACY[code] === st.layout);
      });
      qsa('[data-bm24-lfx]', root).forEach(function(b){
        var code = b.getAttribute('data-bm24-lfx');
        if (LFX_LABEL[code]) setTxtIf(b, LFX_LABEL[code]);
      });
      qsa('[data-bm24-dock-lmode]', root.parentNode || document).forEach(function(b){
        setTxtIf(b, '版式·' + (DOCK_SHORT[st.layout] || 'MV'));
      });
    }
    qsa('[data-bm24-dock-lmode]').forEach(function(b){
      setTxtIf(b, '版式·' + (DOCK_SHORT[st.layout] || 'MV'));
    });
    var k2b = $('fltModeKtv2'); if (k2b) setTxtIf(k2b, 'KTV MV 双行');
  }

  /* ---------------- 字号测量与自适应 fit（canvas measureText，不触发 DOM 布局） ---------------- */
  function measure100(text){
    text = String(text == null ? '' : text).trim();
    if (!text) return 0;
    if (measureCache[text] != null) return measureCache[text];
    var w = 0;
    try{
      if (!measureCtx){
        var cv = document.createElement('canvas');
        measureCtx = cv.getContext('2d');
      }
      if (measureCtx){
        measureCtx.font = '700 100px "Microsoft YaHei","PingFang SC","Noto Sans CJK SC",sans-serif';
        w = Number(measureCtx.measureText(text).width) || 0;
      }
    }catch(e){ w = 0; }
    if (!(w > 0)) w = text.length * 100;
    if (measureCacheN > 120){ measureCache = {}; measureCacheN = 0; }
    measureCache[text] = w; measureCacheN++;
    return w;
  }
  /* 在 [availW × availH] 区域内为 text 求最大可读字号：逐行数尝试（1..maxLines），取可行最大字号 */
  function fitFont(text, availW, availH, o){
    o = o || {};
    text = String(text == null ? '' : text).trim();
    if (!text) return 0;
    availW = Math.max(24, Number(availW) || 0); availH = Math.max(24, Number(availH) || 0);
    var w100 = measure100(text) || text.length * 100;
    var maxFs = Math.max(12, Number(o.max) || 96), minFs = Math.max(10, Number(o.min) || 20);
    var maxLines = Math.max(1, Number(o.maxLines) || 2), lh = Number(o.lineH) || 1.24;
    var wFill = Number(o.wFill) || 0.96, wrapPenalty = Number(o.wrapPenalty) || 0.93;
    var best = 0;
    for (var lines = 1; lines <= maxLines; lines++){
      var fsW = (availW * lines * 100 / w100) * wFill;
      var fsH = availH / (lines * lh);
      var fs = Math.min(fsW, fsH, maxFs);
      if (lines > 1) fs *= wrapPenalty;
      if (fs > best) best = fs;
    }
    if (!(best > 0)) best = minFs;
    return Math.max(minFs, Math.min(maxFs, Math.round(best)));
  }
  function boxText(el){ try{ return el ? String(el.textContent || '').trim() : ''; }catch(e){ return ''; } }

  /* bm24 KTV 歌窗（主窗内嵌 / 独立窗）字号 fit：写 --w44-fs-cur / --w44-fs-next 到 root */
  function fitBm24(){
    var root = rootEl(); if (!root) return;
    var rr = null;
    try{ rr = root.getBoundingClientRect(); }catch(e){ rr = null; }
    if (!rr || rr.width < 60 || rr.height < 60){
      var body = document.body;
      var W0 = (body && body.clientWidth) || window.innerWidth || 1280;
      var H0 = (body && body.clientHeight) || window.innerHeight || 720;
      rr = { width: W0, height: H0 };
    }
    var W = rr.width, H = rr.height;
    var lay = st.layout;
    var curTxt = boxText(qs('.bm24-lb', root));
    var nextTxt = boxText(qs('[data-bm24-lyr="p1"]', root));
    var fsC = 0, fsN = 0;
    if (lay === 'lr'){
      /* W52 左右等宽铺满：两栏等宽 = (W - 2*pad - gap)/2，与 W44 CSS 的 padding:0 clamp(8px,2vw,40px) / column-gap:clamp(10px,1.6vw,30px) 完全一致；
         两栏取「同一字号」：按较长一行恰好铺满列宽（wFill 0.90 留出离散折行余量 / 最多 2 行）自适应，避免一栏很窄一栏很宽或字号只到 100px 就封顶。 */
      var pad = Math.max(8, Math.min(40, 0.02 * W));
      var gap = Math.max(10, Math.min(30, 0.016 * W));
      var colW = Math.max(90, (W - pad * 2 - gap) / 2);
      var availH = Math.min(0.78 * H, H - 230) * 0.78;
      var maxFs = Math.min(200, H * 0.34, colW * 0.92);
      var fsA = fitFont(curTxt, colW, availH, { max: maxFs, min: 20, maxLines: 2, lineH: 1.24, wrapPenalty: 1, wFill: 0.90 });
      var fsB = fitFont(nextTxt, colW, availH, { max: maxFs, min: 20, maxLines: 2, lineH: 1.24, wrapPenalty: 1, wFill: 0.90 });
      var fsC = Math.min(fsA || maxFs, fsB || fsA || maxFs);
      var fsN = fsC;
      if (fsC){ setVarIf(root, '--w44-fs-cur', fsC + 'px'); setVarIf(root, '--w44-fs-next', fsN + 'px'); }
      else { try{ root.style.removeProperty('--w44-fs-next'); }catch(e){} }
    } else if (lay === 'fill'){
    } else if (lay === 'fill'){
      var aw = Math.min(1780, 0.96 * W) - Math.max(16, 0.02 * W);
      var ah = Math.min(H * 0.52, 500, H - 160) * 0.9;
      var maxF = Math.min(124, H * 0.30, W * 0.18);
      fsC = fitFont(curTxt, aw, ah, { max: maxF, min: 28, maxLines: 2, lineH: 1.18, wrapPenalty: 0.95 });
      if (fsC) setVarIf(root, '--w44-fs-cur', fsC + 'px');
      try{ root.style.removeProperty('--w44-fs-next'); }catch(e){}
    } else {
      var aw2 = Math.min(1600, 0.94 * W) - Math.max(16, 0.02 * W);
      var ah2 = Math.min(H * 0.44, 380, H - 150) * 0.74;
      var maxF2 = Math.min(96, H * 0.22, W * 0.14);
      fsC = fitFont(curTxt, aw2, ah2, { max: maxF2, min: 24, maxLines: 2, lineH: 1.2, wrapPenalty: 0.94 });
      if (fsC) setVarIf(root, '--w44-fs-cur', fsC + 'px');
      try{ root.style.removeProperty('--w44-fs-next'); }catch(e){}
    }
    st.fsCur = fsC; st.fsNext = fsN;
  }

  /* 全屏舞台 KTV2（已改为水平 MV 双行）字号 fit：写 --w44-k2-fs-a / --w44-k2-fs-b 到 #fxStage */
  function fitK2(){
    var stg = stageEl(); if (!stg) return;
    var on = false;
    try{ on = stg.classList.contains('bm-ktv2-on'); }catch(e){}
    if (!on){ st.k2FsA = 0; st.k2FsB = 0; return; }
    var W = stg.clientWidth || window.innerWidth || 1280, H = stg.clientHeight || window.innerHeight || 720;
    var availW = Math.min(1600, 0.94 * W) - Math.max(16, 0.02 * W);
    var region = H * 0.44, titleH = 30;
    var txtA = boxText($('fxStageCur')), txtB = boxText($('fxStageNextBlk'));
    var maxA = Math.min(96, H * 0.15, availW * 0.22);
    var fsA = fitFont(txtA, availW, Math.max(60, (region - titleH) * 0.66), { max: maxA, min: 22, maxLines: 2, lineH: 1.24, wrapPenalty: 0.93 });
    var maxB = clamp(fsA * 0.46, 16, 44);
    var fsB = fitFont(txtB, availW, Math.max(28, (region - titleH) * 0.30), { max: maxB, min: 16, maxLines: (availW < 700 ? 2 : 1), lineH: 1.3, wFill: 0.97 });
    if (fsA) setVarIf(stg, '--w44-k2-fs-a', fsA + 'px');
    if (fsB) setVarIf(stg, '--w44-k2-fs-b', fsB + 'px');
    st.k2FsA = fsA; st.k2FsB = fsB;
  }
  function runFit(){
    try{ fitBm24(); }catch(e){}
    try{ fitK2(); }catch(e){}
    try{ reconcileLegacyFx(); }catch(e){}
    try{ syncUiLabels(); }catch(e){}
  }
  function schedule(){
    if (pending) return;
    pending = true;
    raf(function(){ pending = false; try{ runFit(); }catch(e){} });
  }
  /* ---------------- 版式 / 切换形式 设置 ---------------- */
  function clickEl(el){
    if (!el) return false;
    try{ if (typeof el.click === 'function'){ el.click(); return true; } }catch(e){}
    try{ el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, view: window })); return true; }catch(e2){}
    return false;
  }
  function normLayout(id){
    var s = String(id == null ? '' : id).toLowerCase();
    if (s === 'stack' || s === 'mv' || s === 'ktv' || s === 'ktv-mv' || s === 'double') return 'mv';
    if (s === 'lr' || s === 'leftright' || s === 'split' || s === 'cols') return 'lr';
    if (s === 'fill' || s === 'big' || s === 'full') return 'fill';
    return LAYOUT_BY_ID[s] ? s : 'mv';
  }
  function normSwitch(id){
    var s = String(id == null ? '' : id).toLowerCase();
    if (s === 'karaoke' || s === 'sweep' || s === '逐字') return 'sweep';
    if (s === 'fade') return 'fade';
    if (s === 'pop') return 'pop';
    if (s === 'glow') return 'glow';
    if (s === 'none' || s === 'off' || s === 'cut') return 'none';
    return SWITCH_BY_ID[s] ? s : 'sweep';
  }
  function curEl(){ var r = rootEl(); return r ? qs('.bm24-lyr-cur', r) : null; }
  function clearFxClasses(el){ try{ if (el) el.classList.remove('w44-fx-fade', 'w44-fx-pop', 'w44-fx-glow'); }catch(e){} }
  function replayChange(force){
    var el = curEl(); if (!el) return;
    clearFxClasses(el);
    var eff = effectiveSwitch();
    if (st.nofx || (eff !== 'fade' && eff !== 'pop' && eff !== 'glow')) return;
    var cls = 'w44-fx-' + eff;
    var tok = ++st._animToken;
    raf(function(){
      if (tok !== st._animToken) return;
      if (effectiveSwitch() !== eff || st.nofx) return;
      var e2 = curEl(); if (!e2) return;
      clearFxClasses(e2);
      try{ e2.classList.add(cls); }catch(e){}
    });
  }
  function setLayout(id, opts){
    id = normLayout(id); opts = opts || {};
    var leg = LAYOUT_BY_ID[id].legacy;
    var root = rootEl();
    if (root && String(root.getAttribute('data-bm24-lyrmode') || '') !== leg){
      var btn = qs('[data-bm24-lmode="' + leg + '"]', root);
      if (btn){ clearBusySoon(); clickEl(btn); }
      else {
        for (var i = 0; i < 3; i++){
          var cyc = qs('[data-bm24-dock-lmode]', root.parentNode || document) || qs('[data-bm24-dock-lmode]');
          if (!cyc) break;
          clearBusySoon(); clickEl(cyc);
          if (String(root.getAttribute('data-bm24-lyrmode') || '') === leg) break;
        }
      }
    }
    if (root && opts.force !== false && String(root.getAttribute('data-bm24-lyrmode') || '') !== leg){
      try{ root.setAttribute('data-bm24-lyrmode', leg); }catch(e){}
      st._lastMode = leg;
    }
    st.layout = id;
    applyAttrs(); syncUiLabels(); saveLS(); schedule();
    return state();
  }
  function setSwitch(id, opts){
    id = normSwitch(id); opts = opts || {};
    st.switchMode = id;
    var lfx = SWITCH_BY_ID[id].legacyFx;
    var root = rootEl();
    if (root && opts.legacy !== false){
      if (String(root.getAttribute('data-bm24-lyrfx') || '') !== lfx){
        var btn = qs('[data-bm24-lfx="' + lfx + '"]', root);
        if (btn){ clearBusySoon(); clickEl(btn); }
      }
      if (String(root.getAttribute('data-bm24-lyrfx') || '') !== lfx){
        try{ root.setAttribute('data-bm24-lyrfx', lfx); }catch(e){}
      }
    }
    if (root) st._lastFx = String(root.getAttribute('data-bm24-lyrfx') || '');
    applyAttrs(); syncUiLabels(); saveLS();
    if (opts.replay !== false) replayChange(true);
    schedule();
    return state();
  }
  function syncSwitchLegacy(){
    var root = rootEl(); if (!root) return;
    var lfx = SWITCH_BY_ID[st.switchMode] ? SWITCH_BY_ID[st.switchMode].legacyFx : 'none';
    if (String(root.getAttribute('data-bm24-lyrfx') || '') === lfx) return;
    var btn = qs('[data-bm24-lfx="' + lfx + '"]', root);
    if (btn){ clearBusySoon(); clickEl(btn); }
    if (String(root.getAttribute('data-bm24-lyrfx') || '') !== lfx){
      try{ root.setAttribute('data-bm24-lyrfx', lfx); }catch(e){}
    }
  }

  /* 兜底自愈：若首次接线时旧控件尚未绑定导致点击未生效，下一次 fit（rAF）时把 legacy lyrfx 校正到当前切换形式 */
  function reconcileLegacyFx(){
    var root = rootEl(); if (!root || st._busy) return;
    var want = SWITCH_BY_ID[st.switchMode] ? SWITCH_BY_ID[st.switchMode].legacyFx : 'none';
    var cur = String(root.getAttribute('data-bm24-lyrfx') || '');
    if (cur === want) return;
    var btn = qs('[data-bm24-lfx="' + want + '"]', root);
    if (btn){ clearBusySoon(); clickEl(btn); }
  }

  /* ---------------- DOM 变化接线（事件驱动，无轮询） ---------------- */
  function adoptDom(){
    detectHw();
    var root = rootEl();
    if (root){
      var m = String(root.getAttribute('data-bm24-lyrmode') || '');
      st.layout = LAYOUT_BY_LEGACY[m] || st.layout || 'mv';
    }
    applyAttrs(); syncUiLabels(); schedule();
  }
  function handleLyricTextMut(){
    var root = rootEl(); if (!root) return;
    var t = boxText(qs('.bm24-lb', root));
    if (t !== st._lastAnimTxt){
      st._lastAnimTxt = t;
      replayChange(false);
    }
    schedule();
  }
  function onRootAttr(){
    var root = rootEl(); if (!root) return;
    var m = String(root.getAttribute('data-bm24-lyrmode') || '');
    var fx = String(root.getAttribute('data-bm24-lyrfx') || '');
    if (m !== st._lastMode){
      st._lastMode = m;
      st.layout = LAYOUT_BY_LEGACY[m] || st.layout || 'mv';
      applyAttrs(); syncUiLabels(); saveLS(); schedule();
    }
    if (fx !== st._lastFx){
      st._lastFx = fx;
      if (!st._busy){
        var want = (fx === 'fade' || fx === 'pop' || fx === 'glow') ? fx : 'sweep';
        if (want !== st.switchMode){ st.switchMode = want; applyAttrs(); syncUiLabels(); saveLS(); schedule(); }
      }
    }
  }
  function attachRoot(){
    var root = rootEl(); if (!root) return false;
    if (!root.__w44klBound){
      root.__w44klBound = true;
      try{
        new MutationObserver(onRootAttr).observe(root, { attributes: true, attributeFilter: ['data-bm24-lyrmode', 'data-bm24-lyrfx'] });
      }catch(e){}
      try{
        var lbEl = qs('.bm24-lb', root);
        if (lbEl) new MutationObserver(handleLyricTextMut).observe(lbEl, { childList: true, characterData: true, subtree: true });
        var p1El = qs('[data-bm24-lyr="p1"]', root);
        if (p1El) new MutationObserver(handleLyricTextMut).observe(p1El, { childList: true, characterData: true, subtree: true });
      }catch(e){}
    }
    if (typeof ResizeObserver !== 'undefined' && roRoot !== root){
      try{
        if (!roRoot) roRoot = new ResizeObserver(function(){ schedule(); });
        roRoot.observe(root);
      }catch(e){ roRoot = null; }
    }
    if (!root.__w44klInit){
      root.__w44klInit = true;
      st.layout = LAYOUT_BY_LEGACY[String(root.getAttribute('data-bm24-lyrmode') || '')] || st.layout || 'mv';
      var fx0 = String(root.getAttribute('data-bm24-lyrfx') || '');
      st._lastMode = String(root.getAttribute('data-bm24-lyrmode') || '');
      st._lastFx = fx0;
      /* 首次接线：默认 KTV MV + 逐字·卡拉OK（无换句动效）；若已有 W44 存档则沿用存档 */
      syncSwitchLegacy();
      st._lastFx = String(root.getAttribute('data-bm24-lyrfx') || '');
      st._lastAnimTxt = boxText(qs('.bm24-lb', root));
    }
    adoptDom();
    return true;
  }
  function attachStage(){
    var stg = stageEl(); if (!stg) return;
    if (!stg.__w44klBound){
      stg.__w44klBound = true;
      try{
        new MutationObserver(function(){ schedule(); }).observe(stg, { attributes: true, attributeFilter: ['class'] });
      }catch(e){}
      try{
        var onK2 = function(){ schedule(); };
        var a = $('fxStageCur'), b = $('fxStageNextBlk');
        if (a) new MutationObserver(onK2).observe(a, { childList: true, characterData: true, subtree: true });
        if (b) new MutationObserver(onK2).observe(b, { childList: true, characterData: true, subtree: true });
      }catch(e){}
    }
    if (typeof ResizeObserver !== 'undefined' && roStage !== stg){
      try{
        if (!roStage) roStage = new ResizeObserver(function(){ schedule(); });
        roStage.observe(stg);
      }catch(e){ roStage = null; }
    }
    schedule();
  }
  function watchHost(){
    try{
      var mb = $('mvBody');
      if (mb && !mb.__w44klWatched){
        mb.__w44klWatched = true;
        new MutationObserver(function(){
          var r = rootEl();
          if (r && !r.__w44klBound){ attachRoot(); attachStage(); }
        }).observe(mb, { childList: true });
      }
    }catch(e){}
  }
  function bindGlobal(){
    window.addEventListener('resize', schedule, { passive: true });
    window.addEventListener('orientationchange', schedule, { passive: true });
    document.addEventListener('fullscreenchange', schedule);
    document.addEventListener('visibilitychange', function(){ if (!document.hidden) schedule(); });
    try{
      var mql = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)');
      if (mql && mql.addEventListener) mql.addEventListener('change', function(){ detectHw(); applyAttrs(); schedule(); });
    }catch(e){}
    window.addEventListener('storage', function(e){
      if (!e || e.key !== LS_KEY) return;
      try{
        var o = JSON.parse(e.newValue || '{}');
        if (o && o.switch && SWITCH_BY_ID[o.switch] && o.switch !== st.switchMode){
          clearBusySoon();
          setSwitch(o.switch, { legacy: true, replay: true });
        }
        if (o && (o.lowEnd === '1' || o.lowEnd === '0' || o.lowEnd === 'auto') && o.lowEnd !== st.lowEnd){
          st.lowEnd = o.lowEnd; detectHw(); applyAttrs(); schedule();
        }
      }catch(err){}
    });
    try{
      var b = document.body;
      if (b && !b.__w44klBodyWatched){
        b.__w44klBodyWatched = true;
        new MutationObserver(function(){ detectHw(); applyAttrs(); schedule(); }).observe(b, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){}
  }

  /* ---------------- 对外状态 / API ---------------- */
  function rectOf(el){
    if (!el) return null;
    try{ var r = el.getBoundingClientRect(); return { left: r1(r.left), top: r1(r.top), width: r1(r.width), height: r1(r.height), right: r1(r.right), bottom: r1(r.bottom) }; }catch(e){ return null; }
  }
  function computedFs(el){ try{ return el ? parseFloat(getComputedStyle(el).fontSize) || 0 : 0; }catch(e){ return 0; } }
  function state(){
    var root = rootEl(), lb = root ? qs('.bm24-lb', root) : null, p1 = root ? qs('[data-bm24-lyr="p1"]', root) : null;
    var box = root ? qs('.bm24-lyrics-box', root) : null, p1e = root ? qs('[data-bm24-lyr="p1"]', root) : null;
    var stg = stageEl();
    var modeRaw = root ? String(root.getAttribute('data-bm24-lyrmode') || '') : '';
    var lay = root ? (LAYOUT_BY_LEGACY[modeRaw] || st.layout) : st.layout;
    var eff = effectiveSwitch();
    var k2 = false; try{ k2 = !!(stg && stg.classList.contains('bm-ktv2-on')); }catch(e){}
    return {
      version: VERSION, doc: isPopDoc() ? 'pop' : 'main',
      layout: lay, layoutName: layoutName(lay), legacyMode: modeRaw,
      switch: st.switchMode, switchName: switchName(st.switchMode),
      effectiveSwitch: eff, effectiveSwitchName: switchName(eff),
      nofx: !!st.nofx, reducedMotion: !!st.reduced, lowEnd: st.lowEnd, lowEndHw: !!st.lowEndHw,
      layouts: LAYOUTS.map(function(x){ return { id: x.id, name: x.name, legacy: x.legacy }; }),
      switchModes: SWITCHES.map(function(x){ return { id: x.id, name: x.name, legacyFx: x.legacyFx }; }),
      fs: { cur: st.fsCur, next: st.fsNext, k2A: st.k2FsA, k2B: st.k2FsB },
      bm24: {
        present: !!root, mode: modeRaw, fx: root ? String(root.getAttribute('data-bm24-lyrfx') || '') : '',
        curText: boxText(lb), nextText: boxText(p1e),
        curFontPx: computedFs(lb), nextFontPx: computedFs(p1),
        box: rectOf(box), stage: rectOf(root),
        dockLabel: (function(){ var b = qs('[data-bm24-dock-lmode]'); return b ? String(b.textContent || '') : ''; })()
      },
      ktv2: {
        active: k2, rowA: rectOf($('fxStageCur')), rowB: rectOf($('fxStageNextBlk')),
        fsA: computedFs($('fxStageCur')), fsB: computedFs($('fxStageNextBlk')),
        fillA: (function(){ var f = $('fxStageFill'); if (!f) return 'missing'; try{ var cs = getComputedStyle(f); return cs.display + '/' + cs.visibility; }catch(e){ return ''; } })()
      }
    };
  }
  function exportApi(){
    var api = {
      __w44: true, version: VERSION,
      layouts: LAYOUTS.map(function(x){ return { id: x.id, name: x.name, legacy: x.legacy }; }),
      switchModes: SWITCHES.map(function(x){ return { id: x.id, name: x.name, legacyFx: x.legacyFx }; }),
      state: state,
      setLayout: function(id, opts){ return setLayout(id, opts); },
      setSwitch: function(id, opts){ return setSwitch(id, opts); },
      cycleLayout: function(){
        var ids = ['mv', 'lr', 'fill'], i = ids.indexOf(st.layout);
        return setLayout(ids[(i + 1) % ids.length]);
      },
      cycleSwitch: function(opts){
        var ids = ['sweep', 'fade', 'pop', 'glow', 'none'], i = ids.indexOf(st.switchMode);
        return setSwitch(ids[(i + 1) % ids.length], opts);
      },
      setLowEnd: function(m){
        m = (m === '1' || m === true || m === 'on') ? '1' : ((m === '0' || m === false || m === 'off') ? '0' : 'auto');
        st.lowEnd = m; detectHw(); applyAttrs(); saveLS(); schedule();
        return state();
      },
      refresh: function(){ adoptDom(); detectHw(); applyAttrs(); syncUiLabels(); schedule(); return state(); },
      fit: function(){ runFit(); return state(); }
    };
    try{ window.__bmKtvLyric = api; }catch(e){}
  }

  function boot(){
    if (window.__bmKtvLyric && window.__bmKtvLyric.__w44) return;
    loadLS(); detectHw();
    attachRoot();
    attachStage();
    watchHost();
    bindGlobal();
    applyAttrs(); syncUiLabels();
    exportApi();
    schedule();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
