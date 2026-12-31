
(function(){
  if (window.__bmW29UiFixInit) return;
  window.__bmW29UiFixInit = true;
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }

  /* 1) 单一主变量 --bm-w29-panel-k：唯一写入口（直接读 W1 有效 cardBg，cardBg/100 = 面板底色遮挡系数），
        W1 四路面板、W24 alpha 滑条与顶栏「背景可见度」快捷滑条三处改任一处都会触发事件流到这里，零互写回弹。 */
  var lastPkStr = '', lastClear = null;
  function syncPanelK(){
    var a = null;
    try{
      var w = window.__bmW1Alpha;
      if (w && w.getEffective){ var ef = w.getEffective() || {}; if (isFinite(Number(ef.cardBg))) a = Number(ef.cardBg); }
      if (a == null && w && w.get){ var st = w.get() || {}; if (isFinite(Number(st.cardBg))) a = Number(st.cardBg); }
    }catch(e){}
    if (a == null){ try{ var pv = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--pm-card-alpha')); if (isFinite(pv)) a = pv * 100; }catch(_e){} }
    if (a == null) a = 78;
    a = Math.max(0, Math.min(100, a));
    var pkStr = String(Math.round(a * 100) / 10000);
    var root = document.documentElement, bd = document.body;
    if (root && pkStr !== lastPkStr){
      root.style.setProperty('--bm-w29-panel-k', pkStr);
      lastPkStr = pkStr;
    }
    if (bd){
      var vis = 100 - a, wantClear = vis >= 96;
      if (wantClear !== lastClear){ bd.classList.toggle('bm-w29-vis-clear', wantClear); lastClear = wantClear; }
    }
  }
  window.addEventListener('bm-w1-alpha-applied', syncPanelK, false);
  window.addEventListener('bm-w24-skin-applied', syncPanelK, false);
  syncPanelK();

  /* 2) 播放状态徽标搬运与左下角贴合（#nowBadge 本身 ID 与 #nowBadgeText 保持不变，原生 renderPlayState 照常写状态/文案） */
  var badgeBound = false, badgeRaf = 0, badgeFrames = 0;
  function setPxIf(el, k, v){
    if (!el || !el.style) return;
    var s = (Math.round(v * 10) / 10) + 'px';
    if (el.style.getPropertyValue(k) !== s) el.style.setProperty(k, s, 'important');
  }
  function placeBadge(){
    // W79：已与封面卡片解绑，位置由已有 .pb-meta 自适应布局决定，不再做封面几何贴合
    return;
  }
  function burstPlace(){
    /* W63：fullscreenchange/resize 后只需 3 帧贴齐。原来 10 帧、每帧 dockBadge()+placeBadge()（每次 2 个
       getBoundingClientRect 强制布局 + 2 次内联写入），全屏退出首帧期与主界面卡片首绘抢主线程。
       dockBadge 只在第一帧做一次父级检查（它内部已调用 placeBadge）。 */
    badgeFrames = 3;
    if (!badgeRaf){
      var first = true;
      var step = function(){
        badgeRaf = 0;
        if (first){ first = false; dockBadge(); }
        else placeBadge();
        if (--badgeFrames > 0 && !document.hidden) badgeRaf = requestAnimationFrame(step);
      };
      badgeRaf = requestAnimationFrame(step);
    }
  }
  function dockBadge(){
    var b = $('nowBadge'), meta = document.querySelector('.playerbar .pb-meta');
    if (!b || !meta) return false;
    var ar = document.getElementById('pbArtist');
    if (b.parentNode !== meta){ try{ meta.appendChild(b); }catch(e){ return false; } }
    if (ar && ar.nextSibling !== b){ try{ meta.insertBefore(b, ar.nextSibling); }catch(e){} }
    return true;
  }
  function bindBadge(){
    if (badgeBound) return true;
    var b = $('nowBadge'), cs = $('coverStage'), cw = $('coverWrap'), card = document.querySelector('#stage > .now-card') || document.querySelector('.now-card');
    if (!b || !cs) return false;
    dockBadge();
    badgeBound = true;
    try{
      if (window.ResizeObserver){
        var ro = new ResizeObserver(function(){ placeBadge(); });
        ro.observe(cs); if (cw) ro.observe(cw);
      }
    }catch(e){}
    window.addEventListener('resize', function(){ burstPlace(); }, { passive: true });
    document.addEventListener('fullscreenchange', function(){ burstPlace(); }, false);
    document.addEventListener('transitionrun', function(ev){
      var t = ev && ev.target;
      if (t && (t.id === 'coverStage' || t.id === 'coverWrap' || (t.classList && t.classList.contains('now-card')))) burstPlace();
    }, true);
    try{
      if (window.MutationObserver && card){
        var mo = new MutationObserver(function(){
          if (b.parentNode !== document.querySelector('.playerbar .pb-meta')) dockBadge();
        });
        mo.observe(card, { childList: true });
      }
    }catch(e){}
    burstPlace();
    return true;
  }
  [0, 150, 500, 1200, 2500].forEach(function(ms){ setTimeout(function(){ syncPanelK(); bindBadge(); }, ms); });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ syncPanelK(); bindBadge(); }, { once: true });
  else { syncPanelK(); bindBadge(); }
})();
