
(function(){
  if (window.__bmFxSyncW27Init) return;
  window.__bmFxSyncW27Init = true;
  'use strict';

  /* W27-FX-SYNC：首页镜像画布 #bmW18FxOverlay 逐帧几何跟随 + #coverFx 内联残留清理
     约束：只写 #bmW18FxOverlay 的 left/top/width/height（fixed 元素，局部布局不影响文档流），
     不碰 #coverWrap / #fxCoverWrap 的 transform/scale/translate/transition（beat-2 包络与 vinylspin 自转零干扰），
     不碰 fxFrame / onFrame / readSharedBass / blitToSlot / 总线循环。 */

  var rafId = 0, idleFrames = 0, lastRunAt = 0, lastChanged = false;
  var cbCacheEl = null, cbCacheParent = null, cbCacheAt = 0, cbCacheChecked = false;
  var lastBox = { left: null, top: null, width: null, height: null };
  var stats = { aligns: 0, writes: 0, cleans: 0, loops: 0, lastErr: '' };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function nowMs(){ try{ return performance.now(); }catch(e){ return Date.now(); } }
  function isStageOn(){
    var st = $('fxStage');
    return !!(st && st.classList.contains('on'));
  }
  function isBorrowedOrStage(fx){
    try{
      if (isStageOn()) return true;
      if (!fx) return true;
      if (fx.parentNode && fx.parentNode.id === 'ukCoverBox') return true;
      if (fx.closest && fx.closest('#mvWin, #ukCoverBox')) return true;
    }catch(e){}
    return false;
  }
  function isWsCoverFx(fx){
    try{
      if (!fx || !fx.parentNode || fx.parentNode.id !== 'coverStage') return false;
      if (fx.closest && (fx.closest('#mvWin') || fx.closest('#ukCoverBox'))) return false;
      // 仅清理 ws 工作区/三列布局下的历史残留；非 ws 状态仍交由 W23 syncCoverFxGeom 原逻辑自管，互不抢写
      return !!(fx.parentNode.closest && fx.parentNode.closest('.now-card.bm-w6-ws'));
    }catch(e){ return false; }
  }

  /* 清理非 ws 时代（W23 syncCoverFxGeom）写入后切回 ws 未清除的固定像素内联 left/top/width/height，
     让 CSS 的 calc(100% + 2*ext) 正方形规则接管（仅在存在内联值时写一次，绝不形成反馈循环） */
  function cleanCoverFxInline(){
    try{
      var fx = $('coverFx');
      if (!isWsCoverFx(fx)) return false;
      var props = ['left', 'top', 'right', 'bottom', 'width', 'height'];
      var dirty = false;
      for (var i = 0; i < props.length; i++){
        if (fx.style.getPropertyValue(props[i])){ dirty = true; break; }
      }
      if (!dirty) return false;
      for (var j = 0; j < props.length; j++) fx.style.removeProperty(props[j]);
      stats.cleans++;
      return true;
    }catch(e){ return false; }
  }

  function propHasCbTrigger(p){
    var cs;
    try{ cs = getComputedStyle(p); }catch(e){ return false; }
    if (!cs) return false;
    var z = parseFloat(cs.zoom);
    if (isFinite(z) && z > 0 && z !== 1) return true;
    if (cs.transform && cs.transform !== 'none') return true;
    if (cs.filter && cs.filter !== 'none') return true;
    if (cs.backdropFilter && cs.backdropFilter !== 'none') return true;
    if (cs.perspective && cs.perspective !== 'none') return true;
    if (cs.willChange && /transform|filter|perspective/.test(cs.willChange)) return true;
    if (cs.contain && /paint|layout|strict|content/.test(cs.contain)) return true;
    return false;
  }

  /* 找 position:fixed 的真实包含块：缓存包含块身份（事件使缓存失效），每帧只读它的 rect 与尺寸，
     缩放比 sx = cbRect.width / cb.offsetWidth 同时吸收 transform scale 与标准 zoom（现代 Chromium 标准 zoom 口径） */
  function resolveFixedCb(ov){
    var now = nowMs();
    var curParent = ov ? ov.parentNode : null;
    // 缓存命中条件只看父节点引用与时间窗：found 为 null（纯视口 fixed）也必须命中缓存，避免每帧爬祖先链读 getComputedStyle
    if (cbCacheChecked && cbCacheParent === curParent && now - cbCacheAt < 800){
      if (!cbCacheEl || cbCacheEl.isConnected) return cbCacheEl;
    }
    var found = null;
    var p = ov && ov.parentElement;
    while (p && p !== document.documentElement && p !== document.body){
      if (propHasCbTrigger(p)){ found = p; break; }
      p = p.parentElement;
    }
    cbCacheEl = found;
    cbCacheParent = curParent;
    cbCacheAt = now;
    cbCacheChecked = true;
    return found;
  }
  function invalidateCbCache(){ cbCacheChecked = false; cbCacheAt = 0; cbCacheEl = null; cbCacheParent = null; }

  /* 纯几何：由目标视觉方框 (tLeft, tTop, sideVis) 一步正推出 ov 的 CSS left/top/width/height。
     不读 ov 旧位置做增量反馈（零反馈漂移），也不在 left/top 里扣除 ov.style.transform 的用户偏移 tx,ty：
     让 CSS 定位盒精确落在 #coverFx 视觉盒上，再由浏览器合成 W18 写入的 transform: translate(dx,dy)，
     使用户环偏移自然且恰好叠加一次。 */
  function calcOverlayCssBox(tLeft, tTop, sideVis, cbOriginX, cbOriginY, sx, sy){
    return {
      left: (tLeft - cbOriginX) / sx,
      top: (tTop - cbOriginY) / sy,
      width: sideVis / sx,
      height: sideVis / sy
    };
  }

  function setImpIfChanged(el, k, valStr, recKey){
    var cur = el.style.getPropertyValue(k);
    var pri = el.style.getPropertyPriority(k);
    if (cur !== valStr || pri !== 'important'){
      el.style.setProperty(k, valStr, 'important');
      stats.writes++;
      return true;
    }
    return false;
  }

  function alignOverlayNow(force){
    var now = nowMs();
    if (!force && lastRunAt && now - lastRunAt < 3) return lastChanged;
    lastRunAt = now;
    try{
      var ov = $('bmW18FxOverlay'), fx = $('coverFx'), b = document.body;
      if (!ov || !fx || !b) return false;
      if (!b.classList.contains('bm-w18-overlay-on') || b.classList.contains('bm-w18-home-hide') || isBorrowedOrStage(fx)){ lastChanged = false; return false; }
      if (ov.style.display === 'none'){ lastChanged = false; return false; }

      /* 阶段 1：批量只读（此阶段不写任何 DOM 样式） */
      var fr = fx.getBoundingClientRect();
      try{ if (window.__bmW40Pred && window.__bmW40Pred.over) fr = window.__bmW40Pred.over(fr); }catch(e){}
      if (!fr || fr.width < 4 || fr.height < 4){ lastChanged = false; return false; }
      var cbEl = resolveFixedCb(ov);
      var cbRect = null, cbCL = 0, cbCT = 0, cbOW = 0, cbOH = 0;
      var rootZ = 1;
      if (cbEl){
        cbRect = cbEl.getBoundingClientRect();
        cbCL = cbEl.clientLeft || 0; cbCT = cbEl.clientTop || 0;
        cbOW = cbEl.offsetWidth || 0; cbOH = cbEl.offsetHeight || 0;
      } else {
        try{ var zv = parseFloat(getComputedStyle(document.documentElement).zoom); if (isFinite(zv) && zv > 0) rootZ = zv; }catch(e){}
      }
      /* 阶段 2：纯算术计算（目标 = #coverFx 视觉内接正方形，与 #coverFx 画布严格 1:1 整幅复制） */
      var sideVis = Math.min(fr.width, fr.height);
      var tLeft = fr.left + (fr.width - sideVis) * 0.5;
      var tTop = fr.top + (fr.height - sideVis) * 0.5;
      var cbOriginX = 0, cbOriginY = 0, sx = rootZ, sy = rootZ;
      if (cbEl && cbRect && cbOW > 1 && cbOH > 1){
        sx = cbRect.width / cbOW;
        sy = cbRect.height / cbOH;
        if (!(sx > 0.02 && sx < 50)) sx = 1;
        if (!(sy > 0.02 && sy < 50)) sy = 1;
        // fixed 包含块为 padding box：其左/上缘 = border-box 视觉左/上缘 + border 宽 × 缩放比
        cbOriginX = cbRect.left + cbCL * sx;
        cbOriginY = cbRect.top + cbCT * sy;
      }
      var box = calcOverlayCssBox(tLeft, tTop, sideVis, cbOriginX, cbOriginY, sx, sy);
      var lStr = (Math.round(box.left * 100) / 100) + 'px';
      var tStr = (Math.round(box.top * 100) / 100) + 'px';
      var wStr = (Math.round(box.width * 100) / 100) + 'px';
      var hStr = (Math.round(box.height * 100) / 100) + 'px';
      if (Math.abs(sx - sy) < 1e-4) hStr = wStr; /* 等比缩放时宽高字符串严格相等，物理正方形 */

      /* 阶段 3：批量只写（仅在值或优先级变化时写，杜绝空写触发观察器/重排） */
      var targetChanged = (lastBox.left !== lStr || lastBox.top !== tStr || lastBox.width !== wStr || lastBox.height !== hStr);
      var w1 = setImpIfChanged(ov, 'left', lStr);
      var w2 = setImpIfChanged(ov, 'top', tStr);
      var w3 = setImpIfChanged(ov, 'width', wStr);
      var w4 = setImpIfChanged(ov, 'height', hStr);
      lastBox = { left: lStr, top: tStr, width: wStr, height: hStr };
      stats.aligns++;
      lastChanged = !!(targetChanged || w1 || w2 || w3 || w4);
      return lastChanged;
    }catch(e){
      stats.lastErr = String((e && e.message) || e);
      lastChanged = false;
      return false;
    }
  }

  /* 对外暴露给 drawRing：主渲染 tick 内非强制调用（3ms 单帧去重，与 followLoop 同帧只跑一次） */
  window.__bmFxSyncOverlayNow = function(force){
    return alignOverlayNow(!!force);
  };

  function wakeLoop(){
    idleFrames = 0;
    if (window.__bmAnim && window.__bmAnim.register){
      window.__bmAnim.register('w27Sync', bmW27FxSyncLoop, { priority: 65, ms: 0, when: function(){ return !document.hidden; } });
      return;
    }
    if (!rafId && !document.hidden){
      try{ rafId = requestAnimationFrame(bmW27FxSyncLoop); }catch(e){}
    }
  }

  /* 事件唤醒 + 活跃期逐帧跟随 + 静止 24 帧（约 400ms）自停休眠：空闲零常驻 rAF、零周期定时器；
     W66：rAF 链由统一调度器 tick('w27Sync') 承接，返回 false 即自动停用，不再单独占用 rAF。 */
  function bmW27FxSyncLoop(){
    rafId = 0;
    stats.loops++;
    if (document.hidden) return false;
    try{
      var b = document.body;
      if (!b || b.classList.contains('bm-w18-home-hide')) return false;
      if (isStageOn()) return false;
      cleanCoverFxInline();
      var changed = alignOverlayNow(true);
      if (changed) idleFrames = 0; else idleFrames++;
      if (idleFrames < 24){
        if (window.__bmAnim && window.__bmAnim.isRegistered && window.__bmAnim.isRegistered('w27Sync')){ rafId = 1; return true; }
        rafId = requestAnimationFrame(bmW27FxSyncLoop);
        return false;
      }
      return false;
    }catch(e){ return false; }
  }

  function bindEvents(){
    window.addEventListener('resize', function(){
      invalidateCbCache(); cleanCoverFxInline(); alignOverlayNow(true); wakeLoop();
    }, { passive: true });

    document.addEventListener('scroll', function(e){
      /* W64-P5：只有会移动封面舞台的滚动（页面/祖先容器）才需要对齐浮层；歌词列表/队列/评论等内部列表滚动
         （含播放时逐帧自动滚动 #lyricList）不改变 #coverStage 位置，跳过 gBCR 强制布局与 24 帧跟随循环。 */
      if (!(window.__bmW64Perf && window.__bmW64Perf.scrollGuard === false)){
        try{
          var t = e && e.target;
          if (t && t !== document && t !== document.documentElement && t !== document.body){
            var cs0 = document.getElementById('coverStage');
            if (!(cs0 && t.contains && t.contains(cs0))) return;
          }
        }catch(_e){}
      }
      alignOverlayNow(true); wakeLoop();
    }, { capture: true, passive: true });

    var trTypes = ['transitionrun', 'transitionend', 'animationstart', 'animationend'];
    for (var i = 0; i < trTypes.length; i++){
      document.addEventListener(trTypes[i], function(e){
        var t = e && e.target;
        try{
          if (t && t.closest && t.closest('#coverStage, #coverWrap, #bmW6Ctl, #bmW6Que, #lyricBox, .now-card, [data-bm-board], #bm16FsCoverWrap, .fxs-cover')){
            wakeLoop();
          }
        }catch(err){}
      }, true);
    }

    var ptrThrottleAt = 0;
    document.addEventListener('pointermove', function(){
      var n = nowMs();
      if (n - ptrThrottleAt < 40) return;
      ptrThrottleAt = n;
      wakeLoop();
    }, { passive: true });
    document.addEventListener('pointerdown', function(){
      invalidateCbCache(); wakeLoop();
    }, { passive: true });

    document.addEventListener('visibilitychange', function(){
      if (!document.hidden) wakeLoop();
    }, false);
    document.addEventListener('fullscreenchange', function(){
      /* W63：全屏切换时不再同步强制对齐一次（alignOverlayNow 会 getBoundingClientRect + 写 fixed 浮层 4 个属性，
         与卡片首绘抢同一帧）；交给下一帧 bmW27FxSyncLoop 首帧完成。舞台开启时循环本身早退，直接不唤醒。 */
      invalidateCbCache();
      if (!isStageOn()) wakeLoop();
    }, true);

    try{
      if (typeof window.ResizeObserver !== 'undefined'){
        var cs = $('coverStage');
        if (cs){
          var ro = new ResizeObserver(function(){
            cleanCoverFxInline(); wakeLoop();
          });
          ro.observe(cs);
          window.__bmW27FxSyncRO = ro;
        }
      }
    }catch(e){}

    try{
      if (typeof window.MutationObserver !== 'undefined'){
        var mo = new MutationObserver(function(){
          invalidateCbCache();
          cleanCoverFxInline();
          alignOverlayNow(true);
          wakeLoop();
        });
        if (document.body) mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
        var card = document.querySelector('#stage .now-card') || document.querySelector('.now-card');
        if (card) mo.observe(card, { attributes: true, attributeFilter: ['class', 'data-bm-board', 'data-bm-orient'] });
        window.__bmW27FxSyncMO = mo;
      }
    }catch(e){}
  }

  function debugInfo(){
    var ov = $('bmW18FxOverlay'), fx = $('coverFx'), cw = $('coverWrap');
    var rOv = null, rFx = null, rCw = null;
    try{ rOv = ov ? ov.getBoundingClientRect() : null; }catch(e){}
    try{ rFx = fx ? fx.getBoundingClientRect() : null; }catch(e){}
    try{ rCw = cw ? cw.getBoundingClientRect() : null; }catch(e){}
    function fmt(r){ return r ? { left: r.left, top: r.top, w: r.width, h: r.height, cx: r.left + r.width / 2, cy: r.top + r.height / 2 } : null; }
    return {
      version: 'w27-fx-sync-1',
      loopActive: !!rafId,
      idleFrames: idleFrames,
      ovRect: fmt(rOv), coverFxRect: fmt(rFx), coverWrapRect: fmt(rCw),
      deltaCenterX: (rOv && rCw) ? (rOv.left + rOv.width / 2) - (rCw.left + rCw.width / 2) : null,
      deltaCenterY: (rOv && rCw) ? (rOv.top + rOv.height / 2) - (rCw.top + rCw.height / 2) : null,
      stats: Object.assign({}, stats)
    };
  }

  window.__bmFxSyncW27 = {
    version: 'w27-fx-sync-1',
    sync: function(){ cleanCoverFxInline(); invalidateCbCache(); return alignOverlayNow(true); },
    wake: wakeLoop,
    debug: debugInfo
  };

  function init(){
    try{
      cleanCoverFxInline();
      alignOverlayNow(true);
      bindEvents();
      wakeLoop();
    }catch(e){}
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
