
/* ======================================================================
   W41 · 把 KTV 封面（W24-KTV：#ukCoverBox + .bm24-cov-rs + 点一下切样式 + 面板）的手感移植到 #fxStage
   已有（W29 单通道，本段不重复绑定）：封面拖动 / 右下角 .bm29-fs-cv-rs 圆柄缩放 / 单击切样式 / 拖后 350ms 拦截尾 click / 滑条即时跟手
   本段补齐 KTV 有而全屏缺的入口：
     1) 悬停提示：对齐 KTV title「点一下切换封面样式（拖动可移动位置）」，补全屏全部手势
     2) 右键 / 长按封面 → 打开 W22「封面 / 外框」快捷面板（样式 4 型 plain/vinyl/cd/pulse、显示/隐藏、
        大小·横向·纵向滑条、左上/右上/左下/右下/居中、恢复自动）= KTV 面板封面区的等价入口
     3) 滚轮在封面上 → 以封面中心为锚微调大小（保持正方形；1 格 = 1% 舞台宽；80ms 合并落盘；走 __bmFsCoverW22.setCover 手动锁）
     4) 双击右下圆柄 → __bmFsCoverW22.resetCover() 恢复自动布局（等价 KTV 面板「复位」/ 快捷面板「恢复自动」）
     5) 拖动期间给 fxsWake 续命，避免 fxs-idle 把光标/圆柄隐藏
   幂等：window.__bmW41CoverDrag.ver >= 1 直接 return；无常驻定时器 / rAF（仅滚轮 80ms 合并定时器，触发后自清）。
   依赖均为「存在才用」：__bmFsCoverW22 / __bmW15E / fxsTip / fxsWake 缺失时静默降级。 */
(function(){
  if (window.__bmW41CoverDrag && window.__bmW41CoverDrag.ver >= 1) return;
  var VERSION = '41.1';
  var HINT = '点一下切换封面样式（拖动可移动位置 · 拖右下角圆柄缩放 · 滚轮微调 · 右键更多）';
  var KNOB = '.bm29-fs-cv-rs';
  var KNOB_HINT = '拖动调整封面大小（保持正方形，松手自动保存；双击恢复自动）';
  var MIN_SIZE = 0.08, MAX_SIZE = 0.75, MIN_SIDE = 36, MAX_SIDE_K = 0.92;
  var STEP = 0.01, GAP_MS = 80, SESSION_MS = 900;

  function byId(id){ return document.getElementById(id); }
  function stage(){ return byId('fxStage'); }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return v < a ? a : (v > b ? b : v); }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function r4(v){ return Math.round(v * 10000) / 10000; }
  function tip(msg){
    try{
      if (typeof window.fxsTip === 'function'){ window.fxsTip(msg); return; }
      if (typeof window.toast === 'function'){ window.toast(msg, 1500); }
    }catch(e){}
  }
  function wake(ms){ try{ if (typeof window.fxsWake === 'function') window.fxsWake(ms || 4000); }catch(e){} }
  function coverEl(){ var st = stage(); return st ? st.querySelector('.fxs-cover') : null; }
  function coverOf(t){ return (t && t.closest) ? t.closest('#fxStage .fxs-cover') : null; }
  function shown(st){
    st = st || stage();
    if (!st || !st.classList.contains('on')) return false;
    if (st.classList.contains('fxs-cover-off') || st.classList.contains('fxs-no-cover') || st.classList.contains('bm-w24-cover-hidden')) return false;
    if (document.body && (document.body.classList.contains('bm-w15e-cover-hide') || document.body.classList.contains('bm-w18-cv-hide'))) return false;
    return true;
  }

  /* 1) 悬停提示 */
  function refreshHint(t){
    var cov = coverOf(t); if (!cov) return;
    var wr = cov.querySelector('#fxCoverWrap');
    if (wr && wr.title !== HINT) wr.title = HINT;
    if (cov.title !== HINT) cov.title = HINT;
    var k = cov.querySelector(KNOB);
    if (k && k.title !== KNOB_HINT) k.title = KNOB_HINT;
  }
  var lastWake = 0;
  document.addEventListener('pointermove', function(e){
    try{
      refreshHint(e && e.target);
      var st = stage();
      if (st && st.classList.contains('bm-w24-cv-dragging')){
        var nowT = Date.now();
        if (nowT - lastWake > 600){ lastWake = nowT; wake(4000); }
      }
    }catch(_e){}
  }, true);
  document.addEventListener('pointerdown', function(e){
    try{ if (coverOf(e && e.target)) wake(5000); }catch(_e){}
  }, true);

  /* 2) 右键 / 长按封面 → W22 封面 / 外框快捷面板（KTV 面板封面区等价入口） */
  document.addEventListener('contextmenu', function(e){
    try{
      if (!coverOf(e && e.target)) return;
      if (!shown()) return;
      var api = window.__bmFsCoverW22;
      if (!api || typeof api.openQuick !== 'function') return;
      e.preventDefault(); e.stopPropagation();
      try{ api.openQuick(); }catch(_e1){}
      wake(4000);
    }catch(_e){}
  }, true);

  /* 3) 滚轮：以封面中心为锚微调大小 */
  var wPend = null, wTimer = 0, wSess = null, wSessUntil = 0, wTipAt = 0;
  function maxVisSize(W, H){ return clamp(MAX_SIDE_K * Math.min(W, H) / Math.max(1, W), MIN_SIZE, MAX_SIZE); }
  function readGeo(W, H){
    var w = window.__bmW15E;
    var D = (w && typeof w.manual === 'function') ? w.manual() : null;
    if (D && D.cover && D.cover.on){
      var s0 = clamp(num(D.cover.size, 0.24), MIN_SIZE, MAX_SIZE);
      var sd = clamp(s0 * W, MIN_SIDE, Math.min(W, H) * MAX_SIDE_K);
      return { size: sd / W, cx: clamp(num(D.cover.x, 0) * W + sd / 2, sd / 2, W - sd / 2), cy: clamp(num(D.cover.y, 0) * H + sd / 2, sd / 2, H - sd / 2) };
    }
    try{
      var api = window.__bmFsCoverW22, s = (api && typeof api.state === 'function') ? api.state() : null;
      if (s && s.box && s.stage && s.box.w > 4 && s.stage.w > 10 && s.stage.h > 10){
        var sw = s.stage.w, sh = s.stage.h;
        var sd2 = clamp(s.box.w, MIN_SIDE, Math.min(sw, sh) * MAX_SIDE_K);
        return { size: sd2 / sw, cx: clamp(s.box.cx - s.stage.l, sd2 / 2, sw - sd2 / 2), cy: clamp(s.box.cy - s.stage.t, sd2 / 2, sh - sd2 / 2) };
      }
    }catch(_e){}
    return null;
  }
  function applyWheel(g){
    var api = window.__bmFsCoverW22;
    if (!api || typeof api.setCover !== 'function') return;
    try{ api.setCover({ x: g.x, y: g.y, size: g.size, manual: true }); }catch(_e){}
    var nowT = Date.now();
    if (nowT - wTipAt > 320){ wTipAt = nowT; tip('封面大小：' + Math.round(g.size * 100) + '%（滚轮微调 · 双击圆柄恢复自动）'); }
  }
  function flushWheel(){
    wTimer = 0;
    if (!wPend) return;
    var g = wPend; wPend = null; applyWheel(g);
  }
  function wheelPush(step){
    var st = stage(); if (!st) return;
    var sr = st.getBoundingClientRect(); var W = sr.width, H = sr.height;
    if (W < 10 || H < 10) return;
    var nowT = Date.now();
    var base = (wSess && nowT < wSessUntil) ? wSess : readGeo(W, H);
    if (!base) return;
    var size = clamp(r4(base.size + step), MIN_SIZE, maxVisSize(W, H));
    if (wSess && size === base.size) return; /* 已到边界（最小 8% / 视觉最大 0.92·min(W,H)）不再空写 */
    var sd = clamp(size * W, MIN_SIDE, Math.min(W, H) * MAX_SIDE_K);
    var cx = clamp(base.cx, sd / 2, W - sd / 2), cy = clamp(base.cy, sd / 2, H - sd / 2);
    wSess = { size: size, cx: cx, cy: cy }; wSessUntil = nowT + SESSION_MS;
    var g = { x: clamp((cx - sd / 2) / W, 0, 1), y: clamp((cy - sd / 2) / H, 0, 1), size: size };
    var idle = (!wTimer && !wPend);
    wPend = g;
    if (idle) flushWheel();
    if (!wTimer) wTimer = setTimeout(flushWheel, GAP_MS);
  }
  function onWheel(e){
    try{
      if (!coverOf(e && e.target)) return;
      if (!shown()) return;
      if (!e.deltaY) return;
      var api = window.__bmFsCoverW22;
      if (!api || typeof api.setCover !== 'function') return;
      e.preventDefault(); e.stopPropagation();
      wheelPush(e.deltaY < 0 ? STEP : -STEP);
      wake(3000);
    }catch(_e){}
  }
  var st0 = stage();
  if (st0) st0.addEventListener('wheel', onWheel, { passive: false });

  /* 4) 双击右下圆柄 → 恢复自动布局 */
  document.addEventListener('dblclick', function(e){
    try{
      var t = e && e.target; if (!t || !t.closest) return;
      if (!t.closest('#fxStage .fxs-cover > ' + KNOB)) return;
      var api = window.__bmFsCoverW22;
      if (!api || typeof api.resetCover !== 'function') return;
      e.preventDefault(); e.stopPropagation();
      try{ api.resetCover(); }catch(_e1){}
      wake(4000);
      tip('封面已恢复自动布局（位置 / 大小交还自动方案）');
    }catch(_e){}
  }, true);

  window.__bmW41CoverDrag = {
    ver: 1, version: VERSION, hint: HINT, wheelStep: STEP,
    refreshHint: function(){ refreshHint(coverEl()); return true; },
    openMenu: function(){ var api = window.__bmFsCoverW22; if (api && typeof api.openQuick === 'function'){ api.openQuick(); return true; } return false; },
    resetCover: function(){ var api = window.__bmFsCoverW22; if (api && typeof api.resetCover === 'function'){ api.resetCover(); return true; } return false; },
    state: function(){
      var st = stage(), cov = coverEl(), kn = cov ? cov.querySelector(KNOB) : null;
      var wr = cov ? cov.querySelector('#fxCoverWrap') : null;
      return { ver: 1, version: VERSION, stageOn: !!(st && st.classList.contains('on')), coverShown: shown(st),
        knob: !!kn, knobTitle: kn ? kn.title : '', coverTitle: wr ? wr.title : '',
        dragging: !!(st && st.classList.contains('bm-w24-cv-dragging')), pendingWheel: !!wPend, wheelTimer: !!wTimer };
    }
  };
  var c0 = coverEl(); if (c0) refreshHint(c0);
})();
