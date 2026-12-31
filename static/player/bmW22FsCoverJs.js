
(function(){
  if (window.__bmFsCoverW22 && window.__bmFsCoverW22.version) return;
  'use strict';

  var VERSION = 'w22-1';
  var root = document.documentElement;
  var dbg = { syncs: 0, stageSets: 0, homeSets: 0, errors: [], uiBuilt: false, lastStage: null, lastTarget: null, lastError: '' };
  var lastStageVars = { sx: null, sy: null, ss: null };
  var homeApplied = false;
  var refreshT = 0;
  var timers = {};
  var suppressClickUntil = 0;
  var drag = null;
  var apiWrapped = false;
  var bound = false;
  /* W25-FX1：切样式 500ms 保护窗口与「单击未超 6px 不误入拖拽」状态 */
  var styleGuardUntil = 0, styleGuardTimer = 0, pressGuard = null, inCycle = false, flipGuardBoundEl = null;
  function nowMs(){ return (window.performance && typeof performance.now === 'function') ? performance.now() : Date.now(); }
  function inStyleGuard(){ return nowMs() < styleGuardUntil || nowMs() < (Number(window.__bmCoverStyleOnlyUntil) || 0); }

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function r1(v){ return Math.round(v * 10) / 10; }
  function r4(v){ return Math.round(v * 10000) / 10000; }
  function logErr(tag, e){ try{ dbg.lastError = tag + ':' + String((e && e.message) || e); dbg.errors.push(dbg.lastError); if (dbg.errors.length > 24) dbg.errors.shift(); }catch(_e){} }
  function setVar(el, k, v){ if (el && el.style && el.style.getPropertyValue(k) !== v) el.style.setProperty(k, v); }

  /* 短生命周期的一次性定时同步（无 rAF、无周期定时器） */
  function schedule(){
    for (var i = 0; i < arguments.length; i++){
      var val = Math.max(0, Number(arguments[i]) || 0);
      if (timers[val]) continue;
      timers[val] = setTimeout((function(ms){
        return function(){ timers[ms] = 0; try{ syncAll(); }catch(e){ logErr('timer', e); } };
      })(val), val);
    }
  }

  function stageOn(st){ st = st || $('fxStage'); return !!(st && st.classList.contains('on')); }

  /* ---------------- 舞台基准盒（.fxs-cover 的“无 margin”自然盒） ---------------- */
  function stageGeom(st, cov, wrap){
    st = st || $('fxStage'); if (!st) return null;
    cov = cov || st.querySelector('.fxs-cover');
    wrap = wrap || $('fxCoverWrap');
    if (!cov || !wrap) return null;
    var sr = st.getBoundingClientRect();
    if (sr.width < 4 || sr.height < 4) return null;
    var cs = getComputedStyle(cov);
    var rr = cov.getBoundingClientRect();
    /* W29：基准盒只取布局量 offset*（不含 #bm16FsCoverWrap 祖先 transform 位移/缩放），杜绝用含变换的 rect 反推导致越拖越偏/滑条回拉 */
    var baseSize = cov.offsetWidth || cov.offsetHeight || (rr && rr.height) || 240;
    var baseCx = (typeof cov.offsetLeft === 'number' && isFinite(cov.offsetLeft)) ? cov.offsetLeft : sr.width * 0.5;
    var baseCy = (typeof cov.offsetTop === 'number' && isFinite(cov.offsetTop)) ? cov.offsetTop : sr.height * 0.42;
    return { st: st, cov: cov, wrap: wrap, sr: sr, baseSize: baseSize, baseCx: baseCx, baseCy: baseCy };
  }

  /* ---------------- 目标语义（单一事实源：W15-E 手动锁 > W18 cv 手动 > W15-E 自动方案 > 默认居中） ---------------- */
  function readTarget(){
    var w = window.__bmW15E;
    var D = (w && typeof w.manual === 'function') ? w.manual() : null;
    if (D && D.cover && D.cover.on){
      return { kind: 'manual', show: D.cover.show !== false,
        left: clamp(D.cover.x, 0, 1), top: clamp(D.cover.y, 0, 1), size: clamp(D.cover.size, 0.08, 0.75) };
    }
    try{
      var r18 = window.__bmFxRenderW18;
      var s18 = (r18 && typeof r18.get === 'function') ? r18.get() : null;
      if (s18 && s18.cv && s18.cv.manual){
        return { kind: 'w18', show: s18.cv.show !== false, dx: Number(s18.cv.x) || 0, dy: Number(s18.cv.y) || 0, scale: clamp(Number(s18.cv.scale) || 1, 0.2, 3) };
      }
    }catch(e){}
    var S = (w && w._S) ? w._S : null;
    if (S){
      var plan = S.coverPlan || {};
      var cm = String(S.coverMode || 'default');
      var hidden = !!S.coverHide || cm === 'hide' || plan.show === false || plan.mode === 'hide';
      if (!hidden && (plan.mode === 'corner' || plan.mode === 'manual' || cm === 'corner' || cm === 'manual')){
        var pl = (plan.left != null) ? plan.left : ((plan.x != null) ? plan.x : 0.03);
        var pt = (plan.top != null) ? plan.top : ((plan.y != null) ? plan.y : 0.72);
        var ps = (plan.size != null) ? plan.size : 0.24;
        return { kind: 'auto', show: true, left: clamp(pl, 0, 1), top: clamp(pt, 0, 1), size: clamp(ps, 0.08, 0.75) };
      }
      return { kind: 'default', show: !hidden };
    }
    return { kind: 'default', show: true };
  }

  function effectiveCover(g, t){
    if (!g) return null;
    t = t || readTarget();
    if (t.kind === 'manual' || t.kind === 'auto'){
      var side = clamp(t.size * g.sr.width, 36, Math.min(g.sr.width, g.sr.height) * 0.92);
      var dx = clamp(t.left * g.sr.width + side / 2, side / 2, g.sr.width - side / 2);
      var dy = clamp(t.top * g.sr.height + side / 2, side / 2, g.sr.height - side / 2);
      return { left: t.left, top: t.top, size: t.size, side: side, dx: dx, dy: dy, show: t.show, kind: t.kind };
    }
    if (t.kind === 'w18'){
      var side2 = clamp(g.baseSize * t.scale, 36, Math.min(g.sr.width, g.sr.height) * 0.92);
      return { left: clamp((g.baseCx + t.dx - side2 / 2) / g.sr.width, 0, 1), top: clamp((g.baseCy + t.dy - side2 / 2) / g.sr.height, 0, 1),
        size: clamp(side2 / g.sr.width, 0.08, 0.75), side: side2, dx: g.baseCx + t.dx, dy: g.baseCy + t.dy, show: t.show, kind: 'w18' };
    }
    return { left: clamp((g.baseCx - g.baseSize / 2) / g.sr.width, 0, 1), top: clamp((g.baseCy - g.baseSize / 2) / g.sr.height, 0, 1),
      size: clamp(g.baseSize / g.sr.width, 0.08, 0.75), side: g.baseSize, dx: g.baseCx, dy: g.baseCy, show: t.show, kind: 'default' };
  }

  function stageK(){
    try{ return parseFloat(getComputedStyle(root).getPropertyValue('--bm-fx-k')) || 1; }catch(e){ return 1; }
  }

  /* ---------------- 同步全屏舞台封面盒 + 环心/缩放原点 ---------------- */
  function syncStage(){
    /* W25-FX1：切样式 500ms 保护窗口内不写位置/缩放变量、不做对账刷新，避免切样式位移与抽搐 */
    if (inStyleGuard()) return false;
    var st = $('fxStage'), cov = st ? st.querySelector('.fxs-cover') : null, wrap = $('fxCoverWrap');
    var sx = 0, sy = 0, ss = 1, ox = null, oy = null, kOn = false, t = null;
    if (st && cov && wrap && st.classList.contains('on')){
      var g = stageGeom(st, cov, wrap);
      if (g){
        t = readTarget();
        var cs = getComputedStyle(cov);
        var vis = cs.display !== 'none' && cs.visibility !== 'hidden';
        if (t.kind === 'manual' || t.kind === 'auto'){
          var side = clamp(t.size * g.sr.width, 36, Math.min(g.sr.width, g.sr.height) * 0.92);
          var dx = clamp(t.left * g.sr.width + side / 2, side / 2, g.sr.width - side / 2);
          var dy = clamp(t.top * g.sr.height + side / 2, side / 2, g.sr.height - side / 2);
          sx = dx - g.baseCx; sy = dy - g.baseCy; ss = side / Math.max(1, g.baseSize);
          ox = dx; oy = dy;
        } else if (t.kind === 'w18'){
          sx = t.dx; sy = t.dy; ss = t.scale;
          ox = g.baseCx + t.dx; oy = g.baseCy + t.dy;
        } else {
          ox = g.baseCx; oy = g.baseCy;
        }
        if (vis && stageK() > 1.001) kOn = true;
      }
    }
    sx = r1(clamp(sx, -3000, 3000)); sy = r1(clamp(sy, -3000, 3000)); ss = r4(clamp(ss, 0.05, 6));
    var changed = false;
    if (lastStageVars.sx !== sx || lastStageVars.sy !== sy || lastStageVars.ss !== ss){
      setVar(root, '--w22-sx', sx + 'px'); setVar(root, '--w22-sy', sy + 'px'); setVar(root, '--w22-ss', String(ss));
      lastStageVars.sx = sx; lastStageVars.sy = sy; lastStageVars.ss = ss;
      changed = true; dbg.stageSets++;
    }
    if (st){
      if (ox != null){
        /* W25-FX1：绝不在 syncStage 里按 1.2px 偏差自动 snapFsWrap 强取消 W16-P FLIP（切样式抽搐根因）。
           环心由 drawStageFx 每帧读封面视觉 rect 同帧绘制，--bm-fx-ox/oy 仅作参考同步。 */
        setVar(st, '--bm-fx-ox', r1(ox) + 'px'); setVar(st, '--bm-fx-oy', r1(oy) + 'px');
      }
      if (st.classList.contains('bm-w18-stage-k') !== kOn) st.classList.toggle('bm-w18-stage-k', kOn);
    }
    dbg.lastTarget = t;
    dbg.lastStage = { sx: sx, sy: sy, ss: ss, ox: ox, oy: oy, kOn: kOn };
    /* 拖拽进行中不触发 W18 全量 refresh，避免多路几何重算互抢 */
    if (changed && !(drag && drag.active)) scheduleRefresh();
    return changed;
  }

  /* W25-FX1：snapFsWrap 仅保留为显式硬复位入口（syncStage 绝不自动调用）；
     切样式窗口/拖拽中忽略，且不再篡改 W16-P 自维护的 cov.__bm16LastRect 缓存 */
  function snapFsWrap(){
    if (inStyleGuard() || (drag && drag.active)) return false;
    try{
      var fw = $('bm16FsCoverWrap');
      if (fw && fw.getAnimations){
        var as = fw.getAnimations();
        for (var i = 0; i < as.length; i++){
          var a = as[i]; var n = '';
          try{ n = String(a.animationName || ''); }catch(_e){ n = ''; }
          if (n === 'bm16fscoverflip'){ try{ a.cancel(); }catch(_e2){} }
        }
      }
    }catch(e){}
    return true;
  }

  /* ---------------- W25-FX1：切样式 500ms 保护窗口 + 切样式补显收敛 ---------------- */
  function persistManualShowOnly(D){
    /* 与 W15-E saveManual() 完全相同的键与结构，只落盘已改好的 show，不调用会强置 on=true 的 setManual */
    try{ localStorage.setItem('bm_w15e_autopreset_manual_v1', JSON.stringify(Object.assign({ v: 1 }, D))); }catch(e){}
  }
  function ensureFsCoverShown(){
    try{
      var st = $('fxStage');
      var sel = $('fxStageCoverSel') || $('selFxCoverMode');
      var sv = sel ? String(sel.value || '') : '';
      /* 仅当当前下拉值确为三种显示样式之一时才补显：绝不把 'mv'（不显示封面）或 'pulse'（仅律动）强制改成显示封面 */
      if (['plain', 'vinyl', 'cd'].indexOf(sv) < 0) return false;
      var w = window.__bmW15E;
      var S = w && w._S, D = (w && typeof w._D === 'function') ? w._D() : null;
      try{ if (typeof fxLayers !== 'undefined' && fxLayers) fxLayers.coverOn = true; }catch(_e){}
      if (document.body) document.body.classList.remove('bm-w15e-cover-hide', 'bm-w18-cv-hide');
      if (st) st.classList.remove('bm-w24-cover-hidden', 'fxs-cover-off', 'fxs-no-cover');
      if (S){
        S.coverHide = false;
        if (S.coverMode === 'hide') S.coverMode = 'default';
        if (S.coverPlan){ S.coverPlan.show = true; if (S.coverPlan.mode === 'hide') S.coverPlan.mode = 'default'; }
      }
      if (D && D.cover && D.cover.show === false){
        D.cover.show = true;   /* 只改 show：不改 D.cover.on（手动位置锁）、不改 x/y/size */
        persistManualShowOnly(D);
      }
      try{
        var r18 = window.__bmFxRenderW18;
        if (r18 && typeof r18.get === 'function' && typeof r18.set === 'function'){
          var c18 = (r18.get() || {}).cv || {};
          if (c18.show === false) r18.set({ cv: { show: true } });
        }
      }catch(_e2){}
      return true;
    }catch(e){ logErr('ensureFsCoverShown', e); return false; }
  }

  function markStyleGuard(ms){
    var span = ms || 500;
    styleGuardUntil = nowMs() + span;
    try{ window.__bmCoverStyleOnlyUntil = styleGuardUntil; }catch(e){}
    if (styleGuardTimer) clearTimeout(styleGuardTimer);
    /* 保护窗口结束后一次性对账（此时窗口已过期，syncStage 只做常规变量写入且永不取消 FLIP） */
    styleGuardTimer = setTimeout(function(){
      styleGuardTimer = 0;
      if (!inStyleGuard()){ try{ syncStage(); }catch(e0){} }
      try{ syncUi(); }catch(e){}
    }, span + 30);
    installFlipGuard();
  }

  /* 仅在 #bm16FsCoverWrap 单元素实例上拦截切样式窗口内的位置 FLIP；
     换图残影 ghost / finOverlay 的 animate 作用在各自浮层元素上，完全不受影响 */
  function installFlipGuard(){
    var wrap = $('bm16FsCoverWrap');
    if (!wrap || wrap === flipGuardBoundEl || wrap.__bmW25StyleFlipGuard) return;
    try{
      var origAnim = wrap.animate;
      if (typeof origAnim !== 'function') return;
      var wrappedAnim = function(kf, opts){
        try{
          if (inStyleGuard() && Array.isArray(kf) && kf.length >= 2 && kf[0] && kf[1] && ('translate' in kf[0] || 'scale' in kf[0])){
            wrap.style.removeProperty('transform-origin');
            return {
              animationName: '', onfinish: null, oncancel: null,
              cancel: function(){}, finish: function(){}, play: function(){}, pause: function(){},
              addEventListener: function(){}, removeEventListener: function(){},
              finished: (window.Promise ? Promise.resolve() : null),
              ready: (window.Promise ? Promise.resolve() : null)
            };
          }
        }catch(e){}
        return origAnim.apply(this, arguments);
      };
      wrappedAnim.__bmW25 = 1;
      wrap.animate = wrappedAnim;
      wrap.__bmW25StyleFlipGuard = 1;
      flipGuardBoundEl = wrap;
    }catch(e){ logErr('flipGuard', e); }
  }

  /* 包装全局切样式轮换函数：点击封面 / Enter / 快捷键 C 切样式统一进入 500ms 保护窗口并补显 */
  function wrapStyleCycleApis(){
    ['cycleFxCoverMode', 'cycleFxCoverModeNew'].forEach(function(name){
      try{
        var fn = window[name];
        if (typeof fn !== 'function' || fn.__w25StyleGuard) return;
        var wrapped = function(){
          if (inCycle) return fn.apply(this, arguments);
          inCycle = true;
          markStyleGuard(500);
          var r;
          try{ r = fn.apply(this, arguments); }
          finally{
            inCycle = false;
            markStyleGuard(500);
            try{ ensureFsCoverShown(); }catch(e1){}
            try{ syncUi(); }catch(e2){}
          }
          return r;
        };
        wrapped.__w25StyleGuard = 1;
        window[name] = wrapped;
      }catch(e){ logErr('wrapCycle', e); }
    });
  }

  /* 通知 W18 刷环心/缩放原点（W18 自带的刷新，不新增 rAF 循环；它只在自己短生命周期跟踪里跑） */
  function scheduleRefresh(){
    if (refreshT) return;
    refreshT = setTimeout(function(){
      refreshT = 0;
      try{
        var r = window.__bmFxRenderW18;
        if (r && typeof r.refresh === 'function') r.refresh();
      }catch(e){ logErr('refresh', e); }
    }, 0);
  }

  /* ---------------- 首页：同一套 D.cover 映射到首页封面（位置/显隐走 W18 cv；大小走 --c9-cover，环随封面盒） ---------------- */
  var homeC9Base = 0;   /* 手动缩放前首页 --c9-cover 的自然边长（px） */
  function ctlEl(){ return $('bmW6Ctl'); }
  function c9Now(){
    var ctl = ctlEl();
    if (!ctl) return 0;
    var v = parseFloat(getComputedStyle(ctl).getPropertyValue('--c9-cover'));
    if (!(v > 8)){
      var cs = $('coverStage');
      try{ if (cs){ var rr = cs.getBoundingClientRect(); if (rr.width > 8) v = rr.width; } }catch(e){}
    }
    return (v > 8) ? v : 0;
  }

  function syncHome(){
    /* 首页封面保留卡片内流式布局（尺寸由 W6/W9 的 --c9-cover 决定）。
       全屏舞台手动坐标 D.cover.x/y/size 是舞台归一化值，绝不能换算成首页像素 translate 或强改 --c9-cover，
       否则会把首页封面推出卡片顶部并引发 ResizeObserver/宽度往复抖动。
       这里只同步封面显隐(show)（不传 x/y/scale，避免触发 W18 manual 锁）；真正的首页手动微调由 cv.manual=true 经 W18 生效。 */
    var r18 = window.__bmFxRenderW18;
    if (!r18 || typeof r18.set !== 'function') return;
    var cur = null;
    try{ cur = r18.get(); }catch(e){}
    var cv = (cur && cur.cv) || {};
    var w = window.__bmW15E;
    var D = (w && typeof w.manual === 'function') ? w.manual() : null;
    var wantShow = (D && D.cover && D.cover.on) ? (D.cover.show !== false) : true;
    if ((cv.show !== false) === wantShow) return;
    homeApplied = true;
    dbg.homeSets++;
    try{ r18.set({ cv: { show: wantShow } }); }catch(e){ logErr('home', e); }
    scheduleRefresh();
  }

  /* ---------------- W18 统一面板宿主：#fxStage 内（原生全屏只渲染全屏元素子树） ---------------- */
  var panelObserved = null;
  function observePanel(){
    var p = $('bmW18FxPanel');
    if (!p || p === panelObserved) return;
    panelObserved = p;
    observe(p, { attributes: true, attributeFilter: ['class'] }, function(){ hostPanel(); schedule(0, 80, 220); });
  }
  function fsHostEl(){
    try{
      var fe = document.fullscreenElement || document.webkitFullscreenElement || null;
      if (fe && fe.nodeType === 1 && fe !== document.documentElement && fe !== document.body) return fe;
    }catch(e){}
    return null;
  }
  function hostPanel(){
    var st = $('fxStage'), p = $('bmW18FxPanel');
    if (!st || !p) return;
    observePanel();
    /* 仅原生全屏才需要把面板放进全屏元素子树（非原生全屏的 #fxStage.on 覆盖层：body 下 fixed 面板更高层可见，且 W18 hostSync 也放 body，不与其拉锯） */
    var fe = fsHostEl();
    try{
      if (fe){
        if (p.parentNode !== fe) fe.appendChild(p);
      } else if (p.parentNode === st){
        document.body.appendChild(p);
      }
    }catch(e){}
  }

  function openFxPanel(){
    hostPanel();
    var p = $('bmW18FxPanel');
    if (p && p.classList.contains('open')){ schedule(0, 80); return; }
    var b = $('bmW18FxBarBtn') || $('bmW18FxTopBtn') || document.querySelector('[data-w18-open-fx]');
    if (b){ try{ b.click(); }catch(e){} }
    hostPanel();
    schedule(0, 60, 220);
  }

  /* ---------------- 快捷 UI（#fxStage 内常驻入口 + 紧凑面板） ---------------- */
  function styleNow(){
    var fw = $('fxCoverWrap');
    if (fw){
      if (fw.classList.contains('m-vinyl')) return 'vinyl';
      if (fw.classList.contains('m-cd')) return 'cd';
      if (fw.classList.contains('m-pulse')) return 'pulse';
      if (fw.classList.contains('m-plain')) return 'plain';
    }
    var sel = $('fxStageCoverSel');
    return (sel && sel.value) ? sel.value : 'plain';
  }

  function curManualBase(){
    var w = window.__bmW15E;
    var D = (w && typeof w.manual === 'function') ? w.manual() : null;
    var c = (D && D.cover) || {};
    var g = stageGeom();
    var eff = { show: c.show !== false, x: (c.x != null ? c.x : 0.03), y: (c.y != null ? c.y : 0.72), size: (c.size != null ? c.size : 0.24) };
    if (!(D && D.cover && D.cover.on)){
      var e = effectiveCover(g, readTarget());
      if (e){ eff.show = e.show; eff.x = clamp(e.left, 0, 1); eff.y = clamp(e.top, 0, 1); eff.size = clamp(e.size, 0.08, 0.75); }
    }
    return eff;
  }

  function applyCover(patch){
    var w = window.__bmW15E;
    if (!w || typeof w.setManual !== 'function') return false;
    var p = curManualBase();
    if (patch){
      if (patch.show != null) p.show = !!patch.show;
      if (patch.x != null) p.x = patch.x;
      if (patch.y != null) p.y = patch.y;
      if (patch.size != null) p.size = patch.size;
    }
    p.x = clamp(p.x, 0, 1); p.y = clamp(p.y, 0, 1); p.size = clamp(p.size, 0.08, 0.75);
    try{
      w.setManual('cover', { on: true, show: !!p.show, x: p.x, y: p.y, size: p.size });
      if (typeof w.applyManualPart === 'function') w.applyManualPart('cover');
    }catch(e){ logErr('applyCover', e); }
    schedule(40);
    syncUi();
    return true;
  }

  function applyStyle(v){
    markStyleGuard(500);
    var w = window.__bmW15E;
    v = String(v || 'plain');
    if (['plain', 'vinyl', 'cd', 'pulse'].indexOf(v) < 0) v = 'plain';
    var sel = $('fxStageCoverSel') || $('selFxCoverMode');
    try{
      if (sel){
        if (sel.value !== v) sel.value = v;
        try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(_e){}
      }
      if (w && typeof w.setManual === 'function'){
        w.setManual('coverFrame', { on: true, show: true, style: v });
        if (v !== 'pulse' && typeof w.applyManualPart === 'function'){ try{ w.applyManualPart('coverFrame'); }catch(_e2){} }
        var D = (typeof w.manual === 'function') ? w.manual() : null;
        if (D && D.cover && D.cover.on && D.cover.show === false){
          w.setManual('cover', { on: true, show: true, x: D.cover.x, y: D.cover.y, size: D.cover.size });
          if (typeof w.applyManualPart === 'function') try{ w.applyManualPart('cover'); }catch(_e3){}
        }
      }
    }catch(e){ logErr('applyStyle', e); }
    if (v !== 'pulse'){ ensureFsCoverShown(); schedule(520); }
    syncUi();
    return true;
  }

  function applyPos(name){
    var g = stageGeom();
    if (!g) return false;
    var base = curManualBase();
    var size = clamp(base.size, 0.08, 0.6);
    var hN = size * g.sr.width / Math.max(1, g.sr.height);
    var gap = 0.032, mTop = 0.12;
    var left = gap, top = mTop;
    if (name === 'tl'){ left = gap; top = mTop; }
    else if (name === 'tr'){ left = 1 - size - gap; top = mTop; }
    else if (name === 'bl'){ left = gap; top = Math.max(0.05, 1 - hN - 0.08); }
    else if (name === 'br'){ left = 1 - size - gap; top = Math.max(0.05, 1 - hN - 0.08); }
    else if (name === 'center'){ left = Math.max(0.01, (1 - size) / 2); top = Math.max(0.08, Math.min(0.45, 0.5 - hN / 2)); }
    left = clamp(left, 0.008, Math.max(0.008, 1 - size - 0.008));
    top = clamp(top, 0.02, Math.max(0.02, 1 - hN - 0.02));
    return applyCover({ show: true, x: left, y: top, size: size });
  }

  function resetCover(){
    var w = window.__bmW15E;
    try{
      if (w && typeof w.resetManual === 'function'){
        w.resetManual('cover');
        w.resetManual('coverFrame');
      }
    }catch(e){ logErr('resetCover', e); }
    try{
      var S = (w && w._S) ? w._S : null;
      if (S && !(S.lastPreset && S.lastPreset.valid)){
        S.coverPlan = { mode: 'default', show: true };
        S.coverMode = 'default';
        S.coverHide = false;
        try{ S.coverTf = null; }catch(_e){}
        try{ document.body.classList.remove('bm-w15e-cover-hide', 'bm-w15e-cover-force'); }catch(_e2){}
        var cov = document.querySelector('#fxStage .fxs-cover');
        if (cov){
          cov.classList.remove('bm-w15e-cv-manual', 'bm-w15e-cv-auto');
          var wr = cov.querySelector('.cover-wrap');
          if (wr){ wr.style.removeProperty('--w15-cv-tx'); wr.style.removeProperty('--w15-cv-ty'); wr.style.removeProperty('--w15-cv-sc'); }
        }
      }
    }catch(e2){}
    /* 若手动来自 W18 cv（API / W21 setCover），一并释放 */
    try{
      var r18 = window.__bmFxRenderW18;
      if (r18 && typeof r18.get === 'function'){
        var c18 = (r18.get() || {}).cv || {};
        if (c18.manual && typeof r18.set === 'function') r18.set({ cv: { x: 0, y: 0, scale: 1, show: true, manual: false } });
      }
    }catch(e3){}
    /* 首页 cv 复位由 syncHome 在 homeApplied 仍为 true 时自动完成（恢复 --c9-cover 原值 + cv x/y/scale/show） */
    schedule(0, 40, 180, 460);
    syncUi();
    return true;
  }

  function syncUi(){
    var q = $('bmW22Quick');
    if (!q) return;
    var w = window.__bmW15E;
    var D = (w && typeof w.manual === 'function') ? w.manual() : null;
    var manual = !!(D && D.cover && D.cover.on);
    var eff = curManualBase();
    var show = !!eff.show;
    var size = clamp(eff.size, 0.08, 0.75);
    var x = clamp(eff.x, 0, 1);
    var y = clamp(eff.y, 0, 1);
    var stl = styleNow();
    var tag = q.querySelector('[data-w22-tag]');
    if (tag){
      var txt = manual ? '手动 · 已锁定（自动方案不再覆盖）' : '自动方案（未锁定）';
      if (tag.textContent !== txt) tag.textContent = txt;
      tag.classList.toggle('man', manual);
    }
    var sbs = q.querySelectorAll('[data-w22-set="show"]');
    for (var i1 = 0; i1 < sbs.length; i1++){ var b1 = sbs[i1]; var on1 = (b1.getAttribute('data-v') === '1') === show; if (b1.classList.contains('on') !== on1) b1.classList.toggle('on', on1); }
    var tbs = q.querySelectorAll('[data-w22-set="style"]');
    for (var i2 = 0; i2 < tbs.length; i2++){ var b2 = tbs[i2]; var on2 = b2.getAttribute('data-v') === stl; if (b2.classList.contains('on') !== on2) b2.classList.toggle('on', on2); }
    function setRange(key, pc){
      var r = q.querySelector('[data-w22-rng="' + key + '"]');
      var o = q.querySelector('[data-w22-out="' + key + '"]');
      if (r){ var s = String(pc); if (r.value !== s) r.value = s; }
      if (o){ var t = pc + '%'; if (o.textContent !== t) o.textContent = t; }
    }
    setRange('size', Math.round(size * 100));
    setRange('x', Math.round(x * 100));
    setRange('y', Math.round(y * 100));
    var self = q.querySelector('[data-w22-self]');
    if (self){ var stTxt = manual ? '手动' : '自动'; if (self.textContent !== stTxt) self.textContent = stTxt; }
  }

  function buildQuick(st){
    var q = document.createElement('div');
    q.id = 'bmW22Quick';
    q.className = 'bm-w22-quick';
    q.setAttribute('role', 'dialog');
    q.setAttribute('aria-label', '封面与外框手动控制');
    q.setAttribute('aria-hidden', 'true');
    q.innerHTML = ''
      + '<div class="w22q-head"><strong>🎛 封面 / 外框</strong><span class="w22q-tag" data-w22-tag>自动方案</span><button type="button" class="w22q-x" data-w22-act="close" title="收起" aria-label="关闭封面面板">×</button></div>'
      + '<div class="w22q-row"><span>显示</span><div class="w22q-seg"><button type="button" data-w22-set="show" data-v="1">显示</button><button type="button" data-w22-set="show" data-v="0">隐藏</button></div></div>'
      + '<div class="w22q-row"><span>样式</span><div class="w22q-seg"><button type="button" data-w22-set="style" data-v="plain">方形</button><button type="button" data-w22-set="style" data-v="vinyl">黑胶</button><button type="button" data-w22-set="style" data-v="cd">CD</button><button type="button" data-w22-set="style" data-v="pulse">仅律动</button></div></div>'
      + '<div class="w22q-row"><span>大小</span><input type="range" data-w22-rng="size" min="8" max="60" step="1" aria-label="封面大小"><b data-w22-out="size">24%</b></div>'
      + '<div class="w22q-row"><span>横向</span><input type="range" data-w22-rng="x" min="0" max="100" step="1" aria-label="封面横向位置"><b data-w22-out="x">3%</b></div>'
      + '<div class="w22q-row"><span>纵向</span><input type="range" data-w22-rng="y" min="0" max="100" step="1" aria-label="封面纵向位置"><b data-w22-out="y">72%</b></div>'
      + '<div class="w22q-chips"><span>快捷</span><button type="button" data-w22-pos="tl">左上</button><button type="button" data-w22-pos="tr">右上</button><button type="button" data-w22-pos="bl">左下</button><button type="button" data-w22-pos="br">右下</button><button type="button" data-w22-pos="center">居中</button></div>'
      + '<div class="w22q-acts"><button type="button" class="w22q-auto" data-w22-act="auto">恢复自动</button><button type="button" data-w22-act="more">更多特效…</button></div>'
      + '<div class="w22q-tip">可直接拖动全屏封面调整位置；手动修改后自动方案不再覆盖，跨歌曲保留，可随时「恢复自动」。</div>';
    st.appendChild(q);
    ['click', 'pointerdown', 'mousedown', 'dblclick', 'wheel', 'touchstart'].forEach(function(ev){
      q.addEventListener(ev, function(e){ try{ e.stopPropagation(); }catch(_e){} }, false);
    });
    q.addEventListener('click', function(e){
      var t = e.target && e.target.closest ? e.target.closest('button') : null;
      if (!t || !q.contains(t)) return;
      try{ e.preventDefault(); }catch(_e){}
      var act = t.getAttribute('data-w22-act');
      if (act === 'close'){ toggleQuick(false); return; }
      if (act === 'auto'){ resetCover(); return; }
      if (act === 'more'){ toggleQuick(false); openFxPanel(); return; }
      var set = t.getAttribute('data-w22-set');
      if (set === 'show'){ applyCover({ show: t.getAttribute('data-v') === '1' }); return; }
      if (set === 'style'){ applyStyle(t.getAttribute('data-v')); return; }
      var pos = t.getAttribute('data-w22-pos');
      if (pos){ applyPos(pos); return; }
    });
    q.addEventListener('input', function(e){
      var t = e.target; if (!t || !t.getAttribute) return;
      var k = t.getAttribute('data-w22-rng'); if (!k) return;
      var v = Number(t.value); if (!isFinite(v)) return;
      if (k === 'size') applyCover({ size: v / 100 });
      else if (k === 'x') applyCover({ x: v / 100 });
      else if (k === 'y') applyCover({ y: v / 100 });
    });
    q.addEventListener('change', function(){ schedule(0, 40, 200, 420); });
    dbg.uiBuilt = true;
  }

  function ensureUi(){
    var st = $('fxStage'); if (!st) return;
    var b = $('bmW22FsBtn');
    if (!b){
      b = document.createElement('button');
      b.type = 'button'; b.id = 'bmW22FsBtn'; b.className = 'bm-w22-fsbtn';
      b.title = '手动调整封面：位置 / 大小 / 显隐 / 样式（可直接拖动全屏封面）';
      b.textContent = '🎛 封面 / 外框';
      b.addEventListener('click', function(e){ try{ e.preventDefault(); e.stopPropagation(); }catch(_e){} toggleQuick(); });
      ['pointerdown', 'mousedown', 'dblclick'].forEach(function(ev){ b.addEventListener(ev, function(e){ try{ e.stopPropagation(); }catch(_e){} }, false); });
      st.appendChild(b);
    } else if (b.parentNode !== st) st.appendChild(b);
    if (!$('bmW22Quick')) buildQuick(st);
  }

  function toggleQuick(force){
    ensureUi();
    var q = $('bmW22Quick'); if (!q) return;
    var open = (typeof force === 'boolean') ? force : !q.classList.contains('open');
    if (q.classList.contains('open') !== open) q.classList.toggle('open', open);
    q.setAttribute('aria-hidden', open ? 'false' : 'true');
    var b = $('bmW22FsBtn');
    if (b && b.classList.contains('on') !== open) b.classList.toggle('on', open);
    if (open) syncUi();
  }

  /* ---------------- 全屏直接拖动封面（指针事件；无 rAF；按下不动则交给原有点击逻辑） ---------------- */
  function inUi(t){
    return !!(t && t.closest && t.closest('#bmW22Quick, #bmW22FsBtn, #bmW18FxPanel, #bmW18SetFx, #fxsArtBar, #fxsDock, #fxsDrawer, #fxsLyrTools, #fxsLyrTools, button, select, input, textarea, a'));
  }
  function onDown(e){
    /* W29：全屏封面拖拽统一由 W24 单通道接管，停用 W22 旧 margin 拖拽通道，避免双写几何互抢 */
  }
  function onMove(e){
    if (!drag || !e || (e.pointerId != null && e.pointerId !== drag.pid)) return;
    var ddx = e.clientX - drag.sx, ddy = e.clientY - drag.sy;
    if (!drag.active){
      /* W25-FX1：位移超 6px（欧氏距离）才进入 drag.active；阈值内不添加任何拖拽 class、不关过渡 */
      if (ddx * ddx + ddy * ddy < 36) return;
      drag.active = true;
      try{ drag.st.setPointerCapture(drag.pid); }catch(_e){}
      try{ root.classList.add('bm-w22-dragging'); root.classList.add('bm-cv-dragging'); }catch(_e2){}
    }
    try{ e.preventDefault(); }catch(_e3){}
    var g = stageGeom(drag.st, drag.st.querySelector('.fxs-cover'), $('fxCoverWrap')); if (!g) return;
    var side = clamp(drag.side, 36, Math.min(g.sr.width, g.sr.height) * 0.92);
    var nx = clamp(drag.cx + ddx, side / 2, g.sr.width - side / 2);
    var ny = clamp(drag.cy + ddy, side / 2, g.sr.height - side / 2);
    var left = r4(clamp((nx - side / 2) / g.sr.width, 0, 1));
    var top = r4(clamp((ny - side / 2) / g.sr.height, 0, 1));
    var size = r4(clamp(side / g.sr.width, 0.08, 0.75));
    var w = window.__bmW15E;
    if (w && typeof w._D === 'function'){
      var D = w._D();
      if (D && D.cover){
        D.cover.on = true; D.cover.show = true; D.cover.x = left; D.cover.y = top; D.cover.size = size;
      }
    }
    drag.last = { x: left, y: top, size: size };
    drag.moved = true;
    syncStage(); syncUi();
  }
  function onUp(e){
    if (!drag || !e || (e.pointerId != null && e.pointerId !== drag.pid)) return;
    var d = drag; drag = null;
    try{ d.st.releasePointerCapture(d.pid); }catch(_e){}
    try{ root.classList.remove('bm-w22-dragging'); root.classList.remove('bm-cv-dragging'); }catch(_e2){}
    if (!d.active) return;
    suppressClickUntil = Date.now() + 500;
    var w = window.__bmW15E;
    if (w && d.last && typeof w.setManual === 'function'){
      try{ w.setManual('cover', { on: true, show: true, x: d.last.x, y: d.last.y, size: d.last.size }); }catch(_e3){}
      try{ if (typeof w.applyManualPart === 'function') w.applyManualPart('cover'); }catch(_e4){}
    }
    schedule(0, 30, 180, 420);
    syncUi();
  }

  /* ---------------- W25-FX1：单击封面未超 6px 时不被「按下即拖拽」监听误改几何 ----------------
     兼容 FX2 mod_stagauto_w24：不猴补丁 W24 内部状态，只在本模块内做事件阶段快照/恢复；
     若 FX2 已将 W24 改为 6px 阈值后才进入拖拽，则下方恢复比较全部相等、零 DOM 写入，天然幂等兼容。 */
  var CV_TF_VARS = ['--w24-cv-ox', '--w24-cv-oy', '--w24-cv-tx', '--w24-cv-ty', '--w24-cv-sc'];
  function snapCvTfVars(st){
    var out = {};
    for (var i = 0; i < CV_TF_VARS.length; i++){
      var k = CV_TF_VARS[i];
      out[k] = st.style.getPropertyValue(k);
    }
    return out;
  }
  function restoreCvTfVars(st, snap){
    if (!st || !snap) return;
    for (var i = 0; i < CV_TF_VARS.length; i++){
      var k = CV_TF_VARS[i], want = snap[k] || '';
      if (st.style.getPropertyValue(k) !== want){
        if (want) st.style.setProperty(k, want);
        else st.style.removeProperty(k);
      }
    }
  }
  function onPressDownWin(e){
    pressGuard = null;
    /* W29：停用旧按压快照恢复，避免 pointerup 把新拖动结果覆盖回旧 --w24-cv-* 造成瞬移 */
  }
  function onPressMoveDoc(e){
    if (!pressGuard || !e) return;
    if (pressGuard.id != null && e.pointerId != null && e.pointerId !== pressGuard.id) return;
    if (!pressGuard.moved){
      var dx = e.clientX - pressGuard.sx, dy = e.clientY - pressGuard.sy;
      if (dx * dx + dy * dy >= 36) pressGuard.moved = true;
      else {
        /* 仅阻止冒泡到 document 冒泡阶段的外部拖拽移动监听；document 捕获监听（含本模块 onMove）照常执行 */
        try{ e.stopPropagation(); }catch(_e){}
      }
    }
  }
  function onPressUpWin(e){
    if (!pressGuard) return;
    if (e && pressGuard.id != null && e.pointerId != null && e.pointerId !== pressGuard.id) return;
    var pg = pressGuard; pressGuard = null;
    /* window 冒泡阶段在外部 window 捕获 endDrag 之后、浏览器绘制之前运行：单击未拖拽则恢复原 --w24-cv-* */
    if (!pg.moved){
      restoreCvTfVars(pg.st, pg.vars);
      try{ pg.st.classList.remove('bm-w24-cv-dragging'); }catch(_e){}
    }
  }

  /* ---------------- W15-E / W18 API 包装：任何自动/手动写入后立即对账 ---------------- */
  function wrapApis(){
    try{ wrapStyleCycleApis(); installFlipGuard(); }catch(e0){}
    if (apiWrapped) return;
    apiWrapped = true;
    try{
      var w = window.__bmW15E;
      if (w){
        ['applyPreset', 'setManual', 'resetManual', 'applyManualPart', 'resetAllManual'].forEach(function(k){
          if (typeof w[k] === 'function' && !w[k].__w22){
            var orig = w[k];
            var wrapped = function(){ var r; try{ r = orig.apply(this, arguments); } finally { schedule(0, 20, 190, 420); } return r; };
            wrapped.__w22 = true;
            w[k] = wrapped;
          }
        });
      }
    }catch(e){ logErr('wrapW15', e); }
    try{
      var r18 = window.__bmFxRenderW18;
      if (r18){
        ['set', 'reset', 'refresh'].forEach(function(k){
          if (typeof r18[k] === 'function' && !r18[k].__w22){
            var orig2 = r18[k];
            var wr = function(){ var r; try{ r = orig2.apply(this, arguments); } finally { schedule(0, 70, 240); } return r; };
            wr.__w22 = true;
            r18[k] = wr;
          }
        });
      }
    }catch(e2){ logErr('wrapW18', e2); }
  }

  /* ---------------- 事件绑定（全部幂等，无常驻 rAF / 无周期定时器） ---------------- */
  function observe(el, opt, cb){
    if (!el) return;
    try{ new MutationObserver(cb).observe(el, opt); }catch(e){ logErr('mo', e); }
  }
  function bind(){
    if (bound) return;
    bound = true;
    window.addEventListener('resize', function(){ schedule(0, 80, 260, 620); });
    document.addEventListener('fullscreenchange', function(){ schedule(0, 30, 160, 420); });
    document.addEventListener('webkitfullscreenchange', function(){ schedule(0, 30, 160, 420); });
    document.addEventListener('change', function(e){
      var t = e && e.target; if (!t) return;
      var id = t.id || '';
      if (id === 'fxStageCoverSel' || id === 'selFxCoverMode' || id === 'bmW15eCoverShow' || id === 'bmW15eCoverSize' || id === 'bmW15eCoverX' || id === 'bmW15eCoverY' ||
          (t.getAttribute && (t.getAttribute('data-w18-f') || t.getAttribute('data-w15-cvpreset') || t.getAttribute('data-w22-f')))){
        schedule(0, 40, 200, 480);
      }
    }, true);
    document.addEventListener('input', function(e){
      var t = e && e.target; if (!t) return;
      var id = t.id || '';
      if (id === 'bmW15eCoverSize' || id === 'bmW15eCoverX' || id === 'bmW15eCoverY' || (t.getAttribute && t.getAttribute('data-w22-rng'))) schedule(0, 40, 200);
    }, true);
    document.addEventListener('click', function(e){
      var t = e && e.target;
      if (!t || !t.closest) return;
      if (t.closest('#bmW22Quick, #bmW22FsBtn')) return;
      if (t.closest('#bmW18FxPanel, #bmW18SetFx, #bmW18FxBarBtn, #bmW18FxTopBtn, [data-w18-open-fx], #bmW21AutoPop, #bmW15ePanel, #bmW15eArtBtn, #lookPop')) schedule(0, 60, 240, 520);
      else if (t.closest('#fxStage')){ var q = $('bmW22Quick'); if (q && q.classList.contains('open')) toggleQuick(false); }
    }, true);
    window.addEventListener('pointerdown', onPressDownWin, true);
    document.addEventListener('pointermove', onPressMoveDoc, true);
    window.addEventListener('pointerup', onPressUpWin, false);
    window.addEventListener('pointercancel', onPressUpWin, false);
    window.addEventListener('blur', function(){ pressGuard = null; }, true);
    document.addEventListener('pointerdown', onDown, true);
    document.addEventListener('pointermove', onMove, true);
    document.addEventListener('pointerup', onUp, true);
    document.addEventListener('pointercancel', onUp, true);
    document.addEventListener('click', function(e){
      if (Date.now() < suppressClickUntil){
        suppressClickUntil = 0;
        try{ e.stopPropagation(); e.preventDefault(); }catch(_e){}
      }
    }, true);

    /* 下拉直接选择 plain/vinyl/cd 切样式：在 change 冒泡管线前先开 500ms 保护窗口，完成后统一补显 */
    document.addEventListener('change', function(e){
      try{
        var t = e && e.target;
        if (!t || (t.id !== 'fxStageCoverSel' && t.id !== 'selFxCoverMode')) return;
        if (['plain', 'vinyl', 'cd'].indexOf(String(t.value || '')) < 0) return;
        markStyleGuard(500);
        setTimeout(function(){ ensureFsCoverShown(); syncUi(); }, 0);
      }catch(err){}
    }, true);

    var st = $('fxStage');
    observe(st, { attributes: true, attributeFilter: ['class'] }, function(){ if (inStyleGuard()){ syncUi(); return; } schedule(0, 60, 220); });
    var cov = st ? st.querySelector('.fxs-cover') : null;
    observe(cov, { attributes: true, attributeFilter: ['style', 'class'] }, function(){ if (inStyleGuard()){ syncUi(); return; } schedule(0, 60, 240); });
    observe($('fxCoverWrap'), { attributes: true, attributeFilter: ['style', 'class'] }, function(){ if (inStyleGuard()){ syncUi(); return; } schedule(0, 60, 200, 460); });
    observe(document.body, { attributes: true, attributeFilter: ['class'] }, function(){ schedule(0, 80, 260); });
    observePanel();
    try{
      if (window.ResizeObserver){
        var ro = new ResizeObserver(function(){ schedule(0, 80, 260); });
        [st, $('fxCoverWrap'), $('coverStage'), $('coverWrap'), cov].forEach(function(el){ if (el){ try{ ro.observe(el); }catch(_e){} } });
      }
    }catch(e){ logErr('ro', e); }
  }

  /* ---------------- 状态 / 调试（给测试与主代理） ---------------- */
  function state(){
    var st = $('fxStage'), cov = st ? st.querySelector('.fxs-cover') : null, wrap = $('fxCoverWrap');
    var out = { stageOn: stageOn(st), target: readTarget(), sx: lastStageVars.sx, sy: lastStageVars.sy, ss: lastStageVars.ss };
    if (st && cov && wrap){
      try{
        var sr = st.getBoundingClientRect(), cr = cov.getBoundingClientRect(), wr = wrap.getBoundingClientRect();
        var cs = getComputedStyle(cov);
        var ox = parseFloat(st.style.getPropertyValue('--bm-fx-ox')) || 0;
        var oy = parseFloat(st.style.getPropertyValue('--bm-fx-oy')) || 0;
        var k = stageK();
        out.stage = { l: sr.left, t: sr.top, w: sr.width, h: sr.height };
        out.box = { cx: cr.left + cr.width / 2, cy: cr.top + cr.height / 2, w: cr.width, h: cr.height, l: cr.left, t: cr.top, display: cs.display, visibility: cs.visibility };
        out.wrap = { cx: wr.left + wr.width / 2, cy: wr.top + wr.height / 2, w: wr.width, h: wr.height, l: wr.left, t: wr.top, cw: wrap.clientWidth, op: getComputedStyle(wrap).opacity, cls: wrap.className };
        out.ring = { ox: ox, oy: oy, oxAbs: sr.left + ox, oyAbs: sr.top + oy, inner: wrap.clientWidth * k, k: k, kCls: st.classList.contains('bm-w18-stage-k') };
        out.errBoxCenter = Math.abs((wr.left + wr.width / 2) - (cr.left + cr.width / 2));
        out.errBoxCenterY = Math.abs((wr.top + wr.height / 2) - (cr.top + cr.height / 2));
        out.errRingX = Math.abs((sr.left + ox) - (wr.left + wr.width / 2));
        out.errRingY = Math.abs((sr.top + oy) - (wr.top + wr.height / 2));
        out.errRingSize = Math.abs(out.ring.inner - wr.width);
      }catch(e){ logErr('state', e); }
    }
    out.fs = (function(){ try{ return !!(document.fullscreenElement || document.webkitFullscreenElement); }catch(e){ return false; } })();
    return out;
  }

  function syncAll(){
    try{ syncStage(); }catch(e){ logErr('syncStage', e); }
    try{ syncHome(); }catch(e){ logErr('syncHome', e); }
    try{ ensureUi(); }catch(e){ logErr('ensureUi', e); }
    try{ hostPanel(); }catch(e){ logErr('hostPanel', e); }
    try{ syncUi(); }catch(e){ logErr('syncUi', e); }
    dbg.syncs++;
  }

  window.__bmFsCoverW22 = {
    version: VERSION,
    owner: 'bmFsCoverW22',
    sync: function(){ syncAll(); return true; },
    setCover: function(patch){
      var w = window.__bmW15E;
      if (!w || typeof w.setManual !== 'function') return false;
      var p = curManualBase();
      if (patch){
        if (patch.show != null) p.show = !!patch.show;
        if (patch.x != null) p.x = patch.x;
        if (patch.y != null) p.y = patch.y;
        if (patch.size != null) p.size = patch.size;
      }
      p.x = clamp(p.x, 0, 1); p.y = clamp(p.y, 0, 1); p.size = clamp(p.size, 0.08, 0.75);
      try{
        w.setManual('cover', { on: true, show: !!p.show, x: p.x, y: p.y, size: p.size });
        if (typeof w.applyManualPart === 'function') w.applyManualPart('cover');
      }catch(e){ logErr('apiSet', e); }
      schedule(0, 30, 180, 420);
      syncUi();
      return { show: !!p.show, x: p.x, y: p.y, size: p.size };
    },
    setStyle: function(v){ return applyStyle(v); },
    setPos: function(name){ return applyPos(name); },
    resetCover: function(){ return resetCover(); },
    openQuick: function(){ toggleQuick(true); return true; },
    closeQuick: function(){ toggleQuick(false); return true; },
    openPanel: function(){ openFxPanel(); return true; },
    state: state,
    debug: function(){
      return {
        version: VERSION, syncs: dbg.syncs, stageSets: dbg.stageSets, homeSets: dbg.homeSets, uiBuilt: dbg.uiBuilt,
        errors: dbg.errors.slice(-10), lastStage: dbg.lastStage, lastTarget: dbg.lastTarget,
        homeApplied: homeApplied,
        ui: {
          btn: !!$('bmW22FsBtn'), quick: !!$('bmW22Quick'),
          quickOpen: !!($('bmW22Quick') && $('bmW22Quick').classList.contains('open')),
          panel: !!$('bmW18FxPanel'),
          panelOpen: !!($('bmW18FxPanel') && $('bmW18FxPanel').classList.contains('open')),
          panelParent: (function(){ var p = $('bmW18FxPanel'); return p && p.parentNode ? (p.parentNode.id || p.parentNode.tagName) : ''; })()
        },
        drag: !!drag,
        dragActive: !!(drag && drag.active),
        styleGuard: inStyleGuard()
      };
    }
  };

  /* ---------------- 初始化 ---------------- */
  function init(){
    try{ wrapStyleCycleApis(); installFlipGuard(); }catch(e0){}
    try{ bind(); }catch(e){ logErr('bind', e); }
    try{ wrapApis(); }catch(e){ logErr('wrapApis', e); }
    try{ syncAll(); }catch(e){ logErr('init', e); }
    schedule(60, 240, 720);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
  /* 依赖（W15-E / W18 / W21）若稍晚就绪：短生命周期补一次对账（最多 12 次 × 200ms，自终止，不常驻） */
  var lateTry = 0;
  function latePoke(){
    lateTry++;
    try{ wrapApis(); }catch(e){}
    try{ syncAll(); }catch(e){}
    if (lateTry >= 12) return;
    if (window.__bmW15E && window.__bmFxRenderW18 && window.__bmCoverFxW21) return;
    setTimeout(latePoke, 200);
  }
  setTimeout(latePoke, 200);
})();
