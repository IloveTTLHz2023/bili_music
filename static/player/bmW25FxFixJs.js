
(function(){
  if (window.__bmW25FxFixInit) return;
  window.__bmW25FxFixInit = true;
  'use strict';

  /* 轻量幂等包装与一次性事件同步：零周期定时器、零帧循环、零属性突变观察者。
     仅 1 个 ResizeObserver 只观察 #coverFx（不观察 ov，写 ov 绝不会触发本观察者回调，物理上杜绝自激循环）。 */
  var tNow = 0, tLate = 0, ro = null, roObservedEl = null, apiWrapped = false, bootTries = 0;
  var stats = { roTicks: 0, ovWrites: 0, skips: 0 };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }

  function isBorrowedOrStage(fx){
    try{
      var st = $('fxStage');
      if (st && st.classList.contains('on')) return true;
      if (!fx) return true;
      if (fx.parentNode && fx.parentNode.id === 'ukCoverBox') return true;
      if (fx.closest && fx.closest('#mvWin, #ukCoverBox')) return true;
    }catch(e){}
    return false;
  }

  /* 校正 #bmW18FxOverlay 视觉盒：与 #coverFx 视觉 rect 同心且严格 1:1 正方形（边长取 min(w,h)）。
     用实测 CSS 宽与视觉宽之比吸收祖先 transform scale / zoom，一步算出目标 CSS left/top/width；
     偏差 ≤0.5px 时不写任何样式。height 由 CSS aspect-ratio:1/1 + height:auto 锁定，不写内联 height。 */
  function syncOverlayRect(){
    try{
      var b = document.body, ov = $('bmW18FxOverlay'), fx = $('coverFx');
      if (!b || !ov || !fx){ stats.skips++; return false; }
      if (!b.classList.contains('bm-w18-overlay-on') || b.classList.contains('bm-w18-home-hide') ||
          b.classList.contains('bm-w18-cv-hide') || b.classList.contains('m-cover-off')){
        stats.skips++; return false;
      }
      if (isBorrowedOrStage(fx)){ stats.skips++; return false; }
      if (getComputedStyle(ov).display === 'none'){ stats.skips++; return false; }
      var fr = fx.getBoundingClientRect();
      if (!fr || fr.width < 4 || fr.height < 4){ stats.skips++; return false; }
      var or = ov.getBoundingClientRect();
      if (!or) return false;

      var side = Math.min(fr.width, fr.height);
      var tLeft = fr.left + (fr.width - side) * 0.5;
      var tTop = fr.top + (fr.height - side) * 0.5;

      if (Math.abs(tLeft - or.left) <= 0.5 && Math.abs(tTop - or.top) <= 0.5 &&
          Math.abs(side - or.width) <= 0.5 && Math.abs(side - or.height) <= 0.5){
        return true;   /* 已对齐：只读不写 */
      }

      var wCss = parseFloat(ov.style.width);
      if (!(wCss > 0)) wCss = or.width || side;
      var sx = (or.width > 1 && wCss > 0) ? (or.width / wCss) : 1;
      var sy = (or.height > 1 && wCss > 0) ? (or.height / wCss) : sx;
      if (!(sx > 0.05 && sx < 20)) sx = 1;
      if (!(sy > 0.05 && sy < 20)) sy = sx;

      var curL = parseFloat(ov.style.left), curT = parseFloat(ov.style.top);
      if (!isFinite(curL)) curL = tLeft;
      if (!isFinite(curT)) curT = tTop;

      var nl = Math.round((curL + (tLeft - or.left) / sx) * 100) / 100;
      var nt = Math.round((curT + (tTop - or.top) / sy) * 100) / 100;
      var nw = Math.round((side / sx) * 100) / 100;

      if (ov.style.left !== nl + 'px') ov.style.left = nl + 'px';
      if (ov.style.top !== nt + 'px') ov.style.top = nt + 'px';
      if (ov.style.width !== nw + 'px') ov.style.width = nw + 'px';
      stats.ovWrites++;
      return true;
    }catch(e){ return false; }
  }

  /* 一次性防抖超时（非周期）：0ms 紧接 W18 同步几何后校正一次，160ms 收尾复核一次 */
  function scheduleOverlayFix(){
    if (!tNow){
      tNow = setTimeout(function(){ tNow = 0; syncOverlayRect(); }, 0);
    }
    if (!tLate){
      tLate = setTimeout(function(){ tLate = 0; syncOverlayRect(); }, 160);
    }
  }

  function ensureObserveFx(){
    var fx = $('coverFx');
    if (!fx || typeof window.ResizeObserver === 'undefined') return false;
    if (ro && roObservedEl === fx) return true;
    if (!ro){
      try{ ro = new ResizeObserver(function(){ stats.roTicks++; scheduleOverlayFix(); }); }
      catch(e){ ro = null; return false; }
    }
    try{
      if (roObservedEl){ ro.unobserve(roObservedEl); }
      ro.observe(fx);   /* 只观察 #coverFx 这一个元素 */
      roObservedEl = fx;
    }catch(e){ return false; }
    return true;
  }

  function wrapRenderApi(){
    try{
      var r18 = window.__bmFxRenderW18;
      if (!r18) return false;
      ['refresh', 'set'].forEach(function(k){
        if (typeof r18[k] === 'function' && !r18[k].__bmW25FxFix){
          var orig = r18[k];
          var wrapped = function(){
            var res = orig.apply(this, arguments);
            try{ scheduleOverlayFix(); }catch(e){}
            return res;
          };
          wrapped.__bmW25FxFix = 1;
          r18[k] = wrapped;
        }
      });
      return true;
    }catch(e){ return false; }
  }

  function init(){
    /* 清理历史遗留的内联 height（若有），交回 CSS aspect-ratio:1/1 */
    try{
      var cs = $('coverStage');
      if (cs && cs.style.getPropertyValue('height')) cs.style.removeProperty('height');
    }catch(e){}

    window.addEventListener('resize', scheduleOverlayFix, { passive: true });
    document.addEventListener('fullscreenchange', scheduleOverlayFix, true);
    document.addEventListener('webkitfullscreenchange', scheduleOverlayFix, true);

    ensureObserveFx();
    wrapRenderApi();
    scheduleOverlayFix();

    /* 有界自终止依赖补挂（最多 8 次 × 200ms，条件满足立即停止，绝不常驻） */
    function bootMore(){
      var okRo = ensureObserveFx(), okApi = wrapRenderApi();
      if ((okRo && okApi) || bootTries >= 8){ scheduleOverlayFix(); return; }
      bootTries++;
      setTimeout(bootMore, 200);
    }
    setTimeout(bootMore, 200);

    window.__bmW25FxFixApi = {
      version: 'w25-fx1',
      syncOverlay: function(){ return syncOverlayRect(); },
      stats: function(){ return { roTicks: stats.roTicks, ovWrites: stats.ovWrites, skips: stats.skips }; }
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
