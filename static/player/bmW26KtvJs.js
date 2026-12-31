
(function(){
  if (window.__bmW26KtvInit) return;
  window.__bmW26KtvInit = true;
  'use strict';

  var LS_USER_OFF = 'bm_w26_home_ring_user_off';
  var LS_MAIN_LYR = 'bm_layers_main';
  var LS_FX_STYLE = 'bm_fx_style';
  var stats = { syncs: 0, restores: 0, aligned: 0, lastErr: '' };
  var ro = null, roEl = null, microQueued = false, inOurSet = false;

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function lsGetJson(k, d){
    try{ var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); }catch(e){ return d; }
  }
  function lsSet(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
  function userOff(){ try{ return localStorage.getItem(LS_USER_OFF) === '1'; }catch(e){ return false; } }
  function setUserOff(on){ try{ if (on) localStorage.setItem(LS_USER_OFF, '1'); else localStorage.removeItem(LS_USER_OFF); }catch(e){} }

  function r18(){ try{ return window.__bmFxRenderW18 || null; }catch(e){ return null; } }

  /* 与 W18 baseSpace 完全同算法的定位基准（position:fixed 的 transform/filter/zoom 包含块修正） */
  function baseSpaceOf(el){
    var p = el && el.parentElement;
    while (p && p !== document.documentElement){
      var cs = null;
      try{ cs = getComputedStyle(p); }catch(e){ break; }
      if (!cs) break;
      var zoom = parseFloat(cs.zoom) || 1;
      var tr = cs.transform && cs.transform !== 'none';
      var fil = (cs.filter && cs.filter !== 'none') || (cs.backdropFilter && cs.backdropFilter !== 'none');
      var persp = cs.perspective && cs.perspective !== 'none';
      var wc = /transform|filter|perspective/.test(cs.willChange || '');
      var cont = /paint|layout|strict|content/.test(cs.contain || '');
      if (tr || fil || persp || wc || cont || zoom !== 1){
        var r = p.getBoundingClientRect();
        return { left: r.left, top: r.top, zoom: zoom || 1 };
      }
      p = p.parentElement;
    }
    return { left: 0, top: 0, zoom: 1 };
  }

  function setImp(el, k, v){
    if (!el || !el.style) return;
    try{
      if (el.style.getPropertyValue(k) !== v || el.style.getPropertyPriority(k) !== 'important'){
        el.style.setProperty(k, v, 'important');
        stats.aligned++;
      }
    }catch(e){}
  }

  /* 把 #bmW18FxOverlay 的 left/top/width/height 以 important 对齐 #coverFx 完整视觉盒（不被 W25 height:auto/aspect 压掉） */
  function alignOverlayGeometry(){
    var b = document.body, ov = $('bmW18FxOverlay'), fx = $('coverFx');
    if (!ov || !fx || !b) return false;
    setImp(ov, 'aspect-ratio', 'auto');
    if (!b.classList.contains('bm-w18-overlay-on') || b.classList.contains('bm-w18-home-hide')) return false;
    var cs = null;
    try{ cs = getComputedStyle(ov); }catch(e){}
    if (cs && cs.display === 'none') return false;
    var fr = fx.getBoundingClientRect();
    if (!fr || fr.width < 4 || fr.height < 4) return false;
    var bs = baseSpaceOf(ov), z = bs.zoom || 1;
    var L = (fr.left - bs.left) / z, T = (fr.top - bs.top) / z, W = fr.width / z, H = fr.height / z;
    setImp(ov, 'left', (Math.round(L * 100) / 100) + 'px');
    setImp(ov, 'top', (Math.round(T * 100) / 100) + 'px');
    setImp(ov, 'width', (Math.round(W * 100) / 100) + 'px');
    setImp(ov, 'height', (Math.round(H * 100) / 100) + 'px');
    var api = r18(), st18 = api && api.get ? api.get() : null;
    var zOver = !!(st18 && st18.fx && st18.fx.z === 'over');
    setImp(ov, 'z-index', zOver ? '4' : '1');
    return true;
  }

  /* 通过原生 #selFxStyle change 管线打开主图层 mainLayers.ringOn（同步更新闭包 mainLayers 与 LS） */
  function enableMainRingLayer(){
    var sel = $('selFxStyle');
    if (!sel) return false;
    var mn = lsGetJson(LS_MAIN_LYR, {}) || {};
    var wantStyle = (mn.ringStyle && mn.ringStyle !== 'off') ? mn.ringStyle : 'mc_ring';
    var hasOpt = false;
    try{
      Array.prototype.forEach.call(sel.options || [], function(o){ if (o.value === wantStyle) hasOpt = true; });
      if (!hasOpt){
        for (var i = 0; i < (sel.options || []).length; i++){
          var v = sel.options[i].value;
          if (v && v !== 'off'){ wantStyle = v; hasOpt = true; break; }
        }
      }
    }catch(e){}
    if (!hasOpt) return false;
    var t0 = window.toast, usedT = false;
    try{ if (typeof t0 === 'function'){ window.toast = function(){}; usedT = true; } }catch(e){}
    try{
      if (sel.value !== wantStyle) sel.value = wantStyle;
      sel.dispatchEvent(new Event('change', { bubbles: true }));
    }catch(e){
      /* 兜底直接写 LS，随后由 W18 refresh 对齐 */
      mn.ringOn = true; mn.ringStyle = wantStyle;
      try{ localStorage.setItem(LS_MAIN_LYR, JSON.stringify(mn)); }catch(_e){}
    }finally{
      if (usedT){ try{ window.toast = t0; }catch(e){} }
    }
    return true;
  }

  function callW18Set(patch){
    var api = r18(); if (!api || typeof api.set !== 'function') return false;
    inOurSet = true;
    try{ api.set(patch); return true; }catch(e){ stats.lastErr = String((e && e.message) || e); return false; }
    finally{ inOurSet = false; }
  }

  function callW18Refresh(){
    var api = r18(); if (!api || typeof api.refresh !== 'function') return false;
    try{ api.refresh(); return true; }catch(e){ stats.lastErr = String((e && e.message) || e); return false; }
  }

  /* sync：几何对齐 + 观察器确保；restore(force)：修复状态不一致并恢复首页律动 */
  function sync(){
    stats.syncs++;
    var ok = alignOverlayGeometry();
    ensureObserveCoverFx();
    return ok;
  }

  function scheduleMicroSync(){
    if (microQueued) return;
    microQueued = true;
    try{
      var qm = window.queueMicrotask || function(fn){ Promise.resolve().then(fn); };
      qm(function(){ microQueued = false; try{ sync(); }catch(e){} });
    }catch(e){ microQueued = false; }
  }

  function restore(force){
    stats.restores++;
    var api = r18();
    if (!api || !api.get) { scheduleMicroSync(); return { ok: false, reason: 'no-w18-render-api' }; }
    var st18 = null;
    try{ st18 = api.get(); }catch(e){ st18 = null; }
    var homeRing = st18 && st18.home ? st18.home.ring !== false : true;
    var mn = lsGetJson(LS_MAIN_LYR, {}) || {};
    var mnOn = (typeof mn.ringOn === 'boolean') ? mn.ringOn : null;
    var fxStyle = '';
    try{ var fsRaw = lsGetJson(LS_FX_STYLE, 'off'); fxStyle = String(fsRaw || 'off'); }catch(e){}
    if (mnOn === null) mnOn = (fxStyle !== 'off');

    var explicitOff = userOff() && !force;
    if (!explicitOff){
      if (!homeRing && mnOn){
        /* 图层开关开着而 W18 home.ring 关了：对齐 W18 home.ring=true（去掉 bm-w18-home-hide 对双画布的压制） */
        callW18Set({ home: { ring: true } });
        homeRing = true;
      } else if (homeRing && !mnOn){
        /* W18 home.ring 开着而主图层 ringOn 被关：走原生 #selFxStyle 打开主图层 ringOn */
        if (enableMainRingLayer()){
          mnOn = true;
          callW18Refresh();
        }
      }
      if (force && (!homeRing || !mnOn)){
        callW18Set({ home: { ring: true } });
        enableMainRingLayer();
        homeRing = true; mnOn = true;
      }
    }
    callW18Refresh();
    var ok = sync();
    scheduleMicroSync();
    return { ok: true, homeRing: homeRing, mainRing: mnOn, explicitOff: explicitOff, aligned: ok };
  }

  function ensureObserveCoverFx(){
    if (typeof window.ResizeObserver === 'undefined') return;
    var fx = $('coverFx'); if (!fx || roEl === fx) return;
    if (!ro){
      try{ ro = new ResizeObserver(function(){ try{ alignOverlayGeometry(); }catch(e){} }); }catch(e){ ro = null; return; }
    }
    try{
      if (roEl) ro.unobserve(roEl);
      ro.observe(fx);
      roEl = fx;
    }catch(e){}
  }

  function wrapW18Api(){
    var api = r18(); if (!api) return false;
    ['set', 'refresh'].forEach(function(k){
      if (typeof api[k] === 'function' && !api[k].__w26HomeR){
        var orig = api[k];
        var wrapped = function(){
          var r;
          try{ r = orig.apply(this, arguments); }
          finally{
            try{
              if (k === 'set' && !inOurSet && arguments[0] && arguments[0].home && typeof arguments[0].home.ring === 'boolean'){
                /* 外部（W18 面板或用户代码）显式改 home.ring：记录用户意图 */
                setUserOff(arguments[0].home.ring === false);
              }
              scheduleMicroSync();
            }catch(e){}
          }
          return r;
        };
        wrapped.__w26HomeR = true;
        try{ api[k] = wrapped; }catch(e){}
      }
    });
    return true;
  }

  function bindEvents(){
    /* 用户点击首页图层面板「环绕律动」开关：document 冒泡晚于面板自身处理，直接读最新状态双向对齐 */
    document.addEventListener('click', function(e){
      try{
        var t = e.target && e.target.closest ? e.target.closest('#lton_main_ring, #layerPanelMount [data-lkey="ringOn"][data-lscope="main"]') : null;
        if (!t) return;
        if (e.isTrusted){
          var mn = lsGetJson(LS_MAIN_LYR, {}) || {};
          var on = (typeof mn.ringOn === 'boolean') ? mn.ringOn : true;
          setUserOff(!on);
          callW18Set({ home: { ring: !!on } });
          scheduleMicroSync();
        } else {
          scheduleMicroSync();
        }
      }catch(err){}
    }, false);

    /* 原生「封面外沿律动」下拉（#selFxStyle）：off 视为关首页环，非 off 视为开首页环 */
    document.addEventListener('change', function(e){
      try{
        var t = e.target;
        if (!t || t.id !== 'selFxStyle') return;
        var on = !!(t.value && t.value !== 'off');
        if (e.isTrusted){
          setUserOff(!on);
          callW18Set({ home: { ring: on } });
        }
        scheduleMicroSync();
      }catch(err){}
    }, true);

    window.addEventListener('resize', function(){ scheduleMicroSync(); }, { passive: true });
    window.addEventListener('focus', function(){ restore(false); }, { passive: true });
    window.addEventListener('bm-fxctl-change', function(){ scheduleMicroSync(); });
    document.addEventListener('fullscreenchange', function(){ scheduleMicroSync(); });
  }

  function init(){
    wrapW18Api();
    bindEvents();
    restore(false);
    ensureObserveCoverFx();
    /* 同源 storage 变化（其它标签页或模块改 main layers）时轻量对齐 */
    window.addEventListener('storage', function(e){
      if (e && (e.key === LS_MAIN_LYR || e.key === 'bm_fxrender_w18')) scheduleMicroSync();
    });
    window.__bmHomeRhythmRestore = {
      sync: sync,
      align: alignOverlayGeometry,
      restore: restore,
      debug: function(){
        var api = r18(), st = null;
        try{ st = api && api.get ? api.get() : null; }catch(e){}
        var mn = lsGetJson(LS_MAIN_LYR, {});
        return {
          userOffFlag: userOff(), homeRing: st && st.home ? st.home.ring : null,
          mainRingLs: mn ? mn.ringOn : null, overlayOn: !!(document.body && document.body.classList.contains('bm-w18-overlay-on')),
          homeHideCls: !!(document.body && document.body.classList.contains('bm-w18-home-hide')),
          stats: Object.assign({}, stats)
        };
      }
    };
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
