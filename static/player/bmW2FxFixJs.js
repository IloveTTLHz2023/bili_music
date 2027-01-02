
(function(){
  if (window.__bmW2FxInit) return;
  window.__bmW2FxInit = true;

  /* ============================================================
     常量与状态
     ============================================================ */
  var NEW_FX_ID = 'w2_light_rings';
  var NEW_FX_NAME = '极光涟漪环 · 轻量纯 Canvas';
  var LS_SEL = 'bm_w2_fx_sel';     // 只存「用户最后选择的舞台特效」，用于跨刷新保持
  var LS_LAYERS = 'bm_layers_fx';  // 既有页面图层状态（LS.set 会加 bm_ 前缀）

  // 环形 / 圆环类款式（需要旋转、以及和背景特效重复时要参与去重）
  var RING_LIKE = {
    mc_ring: 1, ncs_neon: 1, avee_mirror: 1, orbit_burst: 1,
    luma_web: 1, ncs_prism: 1, spiral_tower: 1, v1_ripple_orbs: 1,
    luma_ice: 1, luma_cyan: 1, luma_violet: 1
  };
  // 背景特效款式里会画「同心大环」的集合：与外圈特效同时开启时判定为重复叠加
  var BG_DUP_RING = {
    mc_ring: 1, ncs_neon: 1, orbit_burst: 1, luma_web: 1, ncs_prism: 1,
    spiral_tower: 1, v1_ripple_orbs: 1, luma_ice: 1, luma_cyan: 1, luma_violet: 1,
    avee_mirror: 1, audio_smooth: 1, raiden_storm: 1
  };

  var state = {
    mode: 'off',          // '2d'（外圈/舞台 2D 特效）| 'gl'（WebGL 特效）| 'off'
    style: 'off',         // 2D 款式 id，或 GL 款式 id
    prevRingStyle: '',    // 关闭外圈特效前最后使用的 2D 款式，便于重新打开恢复
    suppressBg: false,    // 是否压制背景 2D 画布（防旧特效残留 / 重复环形）
    lastRingSel: 'off',   // 最近一次已知的 #fxStageArtSel 值（用于发现「换一款」等外部修改）
    applying: false,      // 防止本片段下发事件时重入
    inited: false,
    tickN: 0,
    blankHits: 0,
    glPick: '',           // 捕获阶段的 #glVizSel 选择，供 #fxBgArtSel 监听判断来源
    ringPick: '',         // 捕获阶段的 #fxStageArtSel 原始选择（防止被既有处理器回写覆盖）
    lookPick: '',         // 捕获阶段的 #selStageArt 原始选择
    nextClickAt: 0,       // 「换一款」点击时间戳，跳过巡检误判
    coverLock: null,
    coverSig: '',
    coverApplying: false,
    customRaf: 0,
    customLast: 0,
    pivotSig: '',
    spinOn: false
  };

  function $(id){ return document.getElementById(id); }
  function stageEl(){ return document.getElementById('fxStage'); }
  function parseLS(k){ try{ return JSON.parse(localStorage.getItem(k) || 'null'); }catch(e){ return null; } }
  function saveSel(){ try{ localStorage.setItem(LS_SEL, JSON.stringify({ mode: state.mode, style: state.style })); }catch(e){} }
  function layersFx(){ var l = parseLS(LS_LAYERS); return (l && typeof l === 'object') ? l : {}; }
  function glState(){ try{ return (window.bmGlViz && window.bmGlViz.getState) ? window.bmGlViz.getState() : null; }catch(e){ return null; } }
  function glStyles(){ try{ return (window.bmGlViz && window.bmGlViz.STYLES) || []; }catch(e){ return []; } }
  function isGLStyle(v){ return glStyles().indexOf(v) >= 0; }
  function ukActive(){
    try{ return !!(window.__bmUniKara && window.__bmUniKara.getState && window.__bmUniKara.getState().active); }catch(e){ return false; }
  }
  function hasOption(sel, v){ return !!(sel && v && sel.querySelector && sel.querySelector('option[value="' + String(v).replace(/"/g, '\\"') + '"]')); }
  function setImp(el, prop, val){
    if (!el || !el.style) return;
    if (el.style.getPropertyValue(prop) !== val || el.style.getPropertyPriority(prop) !== 'important') el.style.setProperty(prop, val, 'important');
  }
  function refreshGs(){
    try{ if (window.__bmLyrBridge && window.__bmLyrBridge.refreshGsExt) window.__bmLyrBridge.refreshGsExt(); }catch(e){}
  }
  function clearCanvas2D(cv){
    if (!cv) return;
    try{
      var ctx = cv.getContext('2d'); if (!ctx) return;
      var w = cv.width, h = cv.height;
      ctx.save(); ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.clearRect(0, 0, w, h); ctx.restore();
    }catch(e){}
  }

  /* ============================================================
     一、新增轻量特效：注入各特效下拉（不改动原有 46 款）
     说明：FX_NAMES 位于页面主脚本闭包内、无法直接扩展，所以采用
     「合法基底款式 + 本片段独立轻量画布」的方式挂载新特效，见 applyCustomPicked
     ============================================================ */
  function injectNewOption(){
    ['fxStageArtSel', 'selStageArt', 'fxBgArtSel'].forEach(function(id){
      var sel = $(id); if (!sel) return;
      if (hasOption(sel, NEW_FX_ID)) return;
      var og = sel.querySelector('optgroup[data-w2-new]');
      if (!og){
        og = document.createElement('optgroup');
        og.label = '环形律动 · 轻量新增（纯 Canvas）';
        og.setAttribute('data-w2-new', '1');
        sel.appendChild(og);
      }
      var op = document.createElement('option');
      op.value = NEW_FX_ID; op.textContent = NEW_FX_NAME;
      og.appendChild(op);
    });
    // glVizSel 里的「经典 2D 律动特效」分组由 bmGlViz 异步填充，填充后补上我们的新款式
    var grp = document.getElementById('pmClassic2DGroup');
    if (grp && !hasOption(grp, NEW_FX_ID)){
      var o2 = document.createElement('option');
      o2.value = NEW_FX_ID; o2.textContent = NEW_FX_NAME;
      grp.appendChild(o2);
    }
  }

  /* ============================================================
     二、舞台类名统一同步：通道互斥、环形去重、旋转标识
     ============================================================ */
  function currentRingInfo(){
    var l = layersFx();
    var sel = $('fxStageArtSel');
    var selVal = sel ? sel.value : 'off';
    var ringOn, style;
    if (typeof l.ringOn === 'boolean'){
      ringOn = l.ringOn;
      style = l.ringStyle || selVal || 'off';
    } else {
      ringOn = !!(selVal && selVal !== 'off');
      style = selVal || 'off';
    }
    return { on: ringOn, style: style };
  }

  function setStageClass(){
    var st = stageEl(); if (!st) return;
    var want = {
      'w2-ring-spin': false,
      'w2-hide-ring2d': false,
      'w2-hide-bg2d': false,
      'w2-hide-gl': false,
      'w2-custom-fx': false
    };
    var custom = (state.mode === '2d' && state.style === NEW_FX_ID);
    if (custom){
      want['w2-custom-fx'] = true;
      want['w2-hide-ring2d'] = true;
      want['w2-hide-bg2d'] = true;
    } else if (state.mode === 'gl' && state.style && state.style !== 'off'){
      // WebGL 主特效：隐藏 2D 外圈 / 背景画布，避免旧 2D 特效残影或双通道叠加
      want['w2-hide-ring2d'] = true;
      want['w2-hide-bg2d'] = true;
    } else {
      var gs = glState();
      if (!(gs && gs.active)) want['w2-hide-gl'] = true;
      var ri = currentRingInfo();
      var ringShowing = state.mode === '2d' && ri.on && ri.style && ri.style !== 'off';
      if (!ringShowing) want['w2-hide-ring2d'] = true; // 外圈关闭时隐藏画布，避免残留上一帧
      if (state.mode === '2d'){
        var l = layersFx();
        if (ringShowing && RING_LIKE[ri.style]){
          want['w2-ring-spin'] = true;
        }
        // W25-FX2：普通非重复 2D 环绕不再无条件隐藏背景画布；仅当背景与外圈是同一款圆环时才去重
        var bgDupSame = !!(ringShowing && l.bgFxOn && ri.style && l.bgFxStyle === ri.style && BG_DUP_RING[l.bgFxStyle]);
        state.suppressBg = bgDupSame;
        if (bgDupSame) want['w2-hide-bg2d'] = true;
      }
    }
    Object.keys(want).forEach(function(c){
      if (st.classList.contains(c) !== want[c]) st.classList.toggle(c, want[c]);
    });
    state.spinOn = want['w2-ring-spin'];
  }

  /* ============================================================
     三、封面静止居中：尺寸只跟视口 / 控件走，绝不跟歌词行高抖动
     ============================================================ */
  function coverVisible(cov, st){
    if (!cov) return false;
    if (st.classList.contains('fxs-no-cover') || st.classList.contains('fxs-cover-off')) return false;
    var cs = getComputedStyle(cov);
    return cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0.05;
  }
  function computeCoverLock(){
    var st = stageEl(); if (!st) return null;
    var vw = st.clientWidth || window.innerWidth || 1280;
    var vh = st.clientHeight || window.innerHeight || 800;
    var raw = parseLS('bm_fx_cover_sz');
    var auto = (raw && typeof raw.auto === 'boolean') ? raw.auto : true;
    var fs = (raw && Number(raw.fs) > 0) ? Number(raw.fs) : 280;
    fs = Math.max(120, Math.min(560, Math.round(fs)));
    var size = auto ? Math.round(Math.min(420, Math.max(200, Math.min(vw * 0.34, vh * 0.38)))) : fs;
    var sr = st.getBoundingClientRect();
    var topSafe = 64;
    var bar = document.getElementById('fxsArtBar');
    if (bar){
      var br = bar.getBoundingClientRect();
      if (br.height > 0 && br.top < sr.top + 260) topSafe = Math.max(topSafe, Math.round(br.bottom - sr.top) + 10);
    }
    topSafe = Math.max(topSafe, 52);
    var bottomReserve = Math.round(vh * 0.36);      // 固定预留歌词区高度，不测实时歌词
    var avail = Math.max(120, vh - topSafe - bottomReserve);
    size = Math.min(size, avail);
    var top = Math.round(topSafe + Math.max(0, avail - size) * 0.42);
    var sig = vw + 'x' + vh + '|' + (auto ? 1 : 0) + '|' + fs + '|' + topSafe;
    return { w: size, h: size, top: top, left: Math.round((vw - size) / 2), vw: vw, vh: vh, sig: sig };
  }
  function applyCoverLock(forceRecalc){
    var st = stageEl(); if (!st || !st.classList.contains('on')) return;
    var cov = st.querySelector('.fxs-cover'); if (!cov) return;
    if (!coverVisible(cov, st)){ state.coverLock = null; state.coverSig = ''; return; }
    var fresh = computeCoverLock();
    if (!fresh) return;
    if (forceRecalc || !state.coverLock || fresh.sig !== state.coverSig){
      state.coverLock = fresh; state.coverSig = fresh.sig;
    }
    var L = state.coverLock;
    state.coverApplying = true;
    try{
      if (!cov.classList.contains('bm-fxs-placed')) cov.classList.add('bm-fxs-placed');
      setImp(cov, 'width', L.w + 'px');
      setImp(cov, 'height', L.h + 'px');
      setImp(cov, 'top', L.top + 'px');
      setImp(cov, 'left', '50%');
      setImp(cov, 'transform', 'translateX(-50%)');
      setImp(cov, 'animation', 'none');
      setImp(cov, 'transition', 'none');
      // 清掉既有 syncStageCover 留下的 WAAPI 缩放动画（保留 CSS 类的结构性动画）
      try{
        if (cov.getAnimations){
          cov.getAnimations({ subtree: true }).forEach(function(a){
            if (a && !a.animationName){ try{ a.cancel(); }catch(e){} }
          });
        }
      }catch(e){}
    } finally { state.coverApplying = false; }
  }
  function bindCoverObservers(){
    var st = stageEl(); if (!st) return;
    var mo = new MutationObserver(function(){
      if (state.coverApplying) return;
      applyCoverLock(false);
    });
    var cov = st.querySelector('.fxs-cover');
    if (cov) mo.observe(cov, { attributes: true, attributeFilter: ['style', 'class'] });
    mo.observe(st, { attributes: true, attributeFilter: ['class'] });
    window.addEventListener('resize', function(){ state.coverSig = ''; state.pivotSig = ''; applyCoverLock(true); });
  }

  /* ============================================================
     四、环形旋转：以封面中心为轴旋转 #fxCanvas（纯 CSS 动画，GPU 合成）
     ============================================================ */
  function ringPivot(){
    var st = stageEl(); if (!st) return { x: 0, y: 0 };
    var sr = st.getBoundingClientRect();
    var cov = st.querySelector('.fxs-cover');
    var cr = cov ? cov.getBoundingClientRect() : null;
    var visible = coverVisible(cov, st) && cr && cr.width > 2 && cr.height > 2;
    if (visible) return { x: Math.round(cr.left - sr.left + cr.width / 2), y: Math.round(cr.top - sr.top + cr.height / 2) };
    return { x: Math.round(sr.width * 0.5), y: Math.round(sr.height * 0.46) };
  }
  function syncPivot(){
    var st = stageEl(); if (!st || !st.classList.contains('w2-ring-spin')) return;
    var p = ringPivot();
    var ri = currentRingInfo();
    var dur = ri.style === 'ncs_neon' ? '14s' : (ri.style === 'mc_ring' ? '18s' : '16s');
    var sig = p.x + ',' + p.y + ',' + st.clientWidth + 'x' + st.clientHeight + ',' + dur;
    if (sig === state.pivotSig) return;
    state.pivotSig = sig;
    st.style.setProperty('--w2-rot-x', p.x + 'px');
    st.style.setProperty('--w2-rot-y', p.y + 'px');
    st.style.setProperty('--w2-spin-dur', dur);
  }

  /* ============================================================
     五、统一选择逻辑：切换立即生效、互斥、去重
     ============================================================ */
  function syncSelectValues(v){
    ['fxStageArtSel', 'selStageArt'].forEach(function(id){
      var s = $(id); if (s && s.value !== v) s.value = v;
    });
    refreshGs();
  }
  function ensureGlOff(){
    try{
      var gs = glState();
      if (window.bmGlViz && gs && gs.active){
        if (window.bmGlViz.stopAuto) window.bmGlViz.stopAuto();
        else if (window.bmGlViz.setStyle) window.bmGlViz.setStyle('off', true);
      }
    }catch(e){}
    var glc = document.getElementById('bmGlVizCanvas');
    if (glc){ try{ if (glc.style.display !== 'none') glc.style.display = 'none'; }catch(e){} }
    var gsel = $('glVizSel'); if (gsel && gsel.value !== 'off') gsel.value = 'off';
    refreshGs();
  }
  // 通过既有外圈下拉的 change 管线更新页面内部状态（fxLayers / 持久化 / 帧循环）
  function setRingExternally(v){
    var sel = $('fxStageArtSel'); if (!sel) return;
    if (sel.value !== v) sel.value = v;
    state.ringPick = v;
    state.applying = true;
    try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }
    finally { state.applying = false; state.ringPick = ''; }
  }
  // 新特效需要一个合法的页面内 2D 款式作为「隐藏基底」，保证既有帧循环/持久化正常
  function customBaseStyle(){
    var l = layersFx();
    var b = state.prevRingStyle || (l && l.ringStyle) || 'mc_ring';
    if (!b || b === 'off' || b === NEW_FX_ID) b = 'mc_ring';
    if (!hasOption($('fxStageArtSel'), b)) b = 'mc_ring';
    return b;
  }
  function applyCustomPicked(){
    if (state.applying) return;
    state.applying = true;
    var base = customBaseStyle();
    try{
      state.mode = '2d'; state.style = NEW_FX_ID; state.suppressBg = true; state.lastRingSel = NEW_FX_ID;
      saveSel();
      var sel = $('fxStageArtSel');
      if (sel){
        sel.value = base;
        sel.dispatchEvent(new Event('change', { bubbles: true })); // 既有 setStageFxArt：让页面帧循环/图层状态保持合法
      }
      ['fxStageArtSel', 'selStageArt'].forEach(function(id){ var s = $(id); if (s) s.value = NEW_FX_ID; });
      state.lastRingSel = NEW_FX_ID;
      refreshGs();
      clearCanvas2D($('fxCanvas')); clearCanvas2D($('fxBgArtCanvas'));
      ensureGlOff();
    } finally { state.applying = false; state.ringPick = ''; }
    refresh(true);
  }
  function applyRingPicked(v, opts){
    opts = opts || {};
    v = v || 'off';
    if (v === NEW_FX_ID){ applyCustomPicked(); return; }
    if (v !== 'off' && !hasOption($('fxStageArtSel'), v)) v = 'wmp_bars_waves';
    state.lastRingSel = v;
    state.applying = true;
    try{
      if (v === 'off'){
        if (state.style && state.style !== 'off') state.prevRingStyle = state.style;
        state.mode = 'off'; state.style = 'off'; state.suppressBg = false;
      } else {
        state.mode = '2d'; state.style = v;
        var lPick = layersFx();
        state.suppressBg = !!(v !== 'off' && BG_DUP_RING[v] && lPick.bgFxOn && lPick.bgFxStyle === v);
      }
      saveSel();
      syncSelectValues(v);
      clearCanvas2D($('fxCanvas'));
      if (state.mode !== 'gl') ensureGlOff();
    } finally { state.applying = false; }
    refresh(true);
  }
  function dispatchRing(v, opts){
    setRingExternally(v);
    applyRingPicked(v, opts);
  }
  function selectGL(v){
    state.mode = 'gl'; state.style = v; state.suppressBg = true;
    saveSel();
    clearCanvas2D($('fxCanvas'));
    clearCanvas2D($('fxBgArtCanvas'));
    var gsel = $('glVizSel'); if (gsel && gsel.value !== v){ gsel.value = v; }
    refreshGs();
    try{
      var gs = glState();
      if (window.bmGlViz && (!gs || !gs.active || gs.style !== v)) window.bmGlViz.setStyle(v, true);
    }catch(e){}
    refresh(true);
  }

  /* ============================================================
     六、新增轻量特效绘制（纯 Canvas 2D，30fps 节流，无着色器 / 无 shadowBlur）
     ============================================================ */
  function customActive(){
    var st = stageEl();
    return !!(st && st.classList.contains('on') && state.mode === '2d' && state.style === NEW_FX_ID);
  }
  function ensureCustomCanvas(){
    var st = stageEl(); if (!st) return null;
    var cv = document.getElementById('w2FxCanvas');
    if (!cv){
      cv = document.createElement('canvas');
      cv.id = 'w2FxCanvas';
      cv.setAttribute('aria-hidden', 'true');
    }
    var cover = st.querySelector('.fxs-cover');
    if (cv.parentNode !== st){
      if (cover && cover.parentNode === st) st.insertBefore(cv, cover); else st.appendChild(cv);
    } else if (cover && cover.parentNode === st && (cv.compareDocumentPosition(cover) & 4)){
      // 保证新特效画布位于封面之下，不遮挡封面
      st.insertBefore(cv, cover);
    }
    return cv;
  }
  function drawCustom(ts){
    var cv = ensureCustomCanvas(); if (!cv) return;
    var st = stageEl(); if (!st) return;
    var sr = st.getBoundingClientRect();
    var w = sr.width, h = sr.height;
    if (w < 2 || h < 2) return;
    var dpr = 1;
    var pw = Math.round(w * dpr), ph = Math.round(h * dpr);
    if (cv.width !== pw || cv.height !== ph){ cv.width = pw; cv.height = ph; }
    var ctx = cv.getContext('2d'); if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);
    var p = ringPivot();
    var cx = p.x, cy = p.y;
    var t = (ts || performance.now()) / 1000;
    var cov = st.querySelector('.fxs-cover');
    var cr = coverVisible(cov, st) ? cov.getBoundingClientRect() : null;
    var base = (cr && cr.width > 2) ? (cr.width / 2 + 14) : (Math.min(w, h) * 0.16);
    var hues = [188, 280, 332];
    /* W103：去纯时间半径/色相正弦（环半径 ±4 与色相 ±18 的慢呼吸）；几何静态，只吃 ringBeat 短促敲击 */
    var _rb = (window.__bmCoverFxW21 && typeof window.__bmCoverFxW21.ringBeat === 'function') ? window.__bmCoverFxW21.ringBeat() : null;
    var _knock = (_rb && _rb.on) ? Math.min(1, Math.max(0, _rb.env || 0)) : 0;
    ctx.save();
    ctx.lineCap = 'round';
    // 三层同心涟漪环：缺口分段 + 反向缓慢旋转（轻量 arc，仅十几次描边）
    for (var i = 0; i < 3; i++){
      var rr = base + 16 + i * 26 + _knock * 4;
      var rot = t * (i % 2 ? -0.5 : 0.7) + i * 0.9;
      var segs = 3 + i;
      var hue = hues[i];
      for (var s = 0; s < segs; s++){
        var a0 = rot + s * (Math.PI * 2 / segs);
        var a1 = a0 + (Math.PI * 2 / segs) * 0.62;
        ctx.strokeStyle = 'hsla(' + Math.round(hue) + ',92%,66%,' + (0.84 - i * 0.16).toFixed(2) + ')';
        ctx.lineWidth = Math.max(2, 6 - i * 1.4);
        ctx.beginPath(); ctx.arc(cx, cy, rr, a0, a1); ctx.stroke();
      }
    }
    // 12 颗环绕光点
    for (var d = 0; d < 12; d++){
      var a = t * (0.8 + d * 0.03) + d * (Math.PI * 2 / 12);
      var rr2 = base + 12 + (d % 3) * 24 + _knock * 3; /* W103：去纯时间半径呼吸 */
      ctx.fillStyle = 'hsla(' + ((200 + d * 11) % 360) + ',95%,72%,0.9)';
      ctx.beginPath();
      ctx.arc(cx + Math.cos(a) * rr2, cy + Math.sin(a) * rr2, 2.2 + (d % 2) * 0.9, 0, Math.PI * 2);
      ctx.fill();
    }
    ctx.restore();
  }
  function stopCustom(){
    if (state.customRaf){ cancelAnimationFrame(state.customRaf); state.customRaf = 0; }
  }
  function startCustom(){
    if (state.customRaf) return;
    var loop = function(ts){
      state.customRaf = 0;
      if (!customActive()) return;
      if (ts - state.customLast < 32){ state.customRaf = requestAnimationFrame(loop); return; }
      state.customLast = ts;
      drawCustom(ts);
      state.customRaf = requestAnimationFrame(loop);
    };
    state.customRaf = requestAnimationFrame(loop);
  }
  function manageCustom(){
    if (customActive()){ ensureCustomCanvas(); startCustom(); }
    else stopCustom();
  }

  /* ============================================================
     七、去重与整帧刷新
     ============================================================ */
  function refreshDedupe(){
    ['fxCanvas', 'fxBgArtCanvas', 'bmGlVizCanvas', 'w2FxCanvas'].forEach(function(id){
      var list = document.querySelectorAll('#' + id);
      if (list && list.length > 1){
        for (var i = 1; i < list.length; i++){ try{ list[i].remove(); }catch(e){} }
      }
    });
    // GL 处于激活态但画布被误隐藏时恢复显示
    if (state.mode === 'gl' && state.style && state.style !== 'off'){
      var glc = document.getElementById('bmGlVizCanvas');
      var gs = glState();
      if (glc && gs && gs.active && glc.style.display === 'none') glc.style.display = 'block';
    }
  }
  function refresh(force){
    var st = stageEl(); if (!st) return;
    setStageClass();
    if (force) state.pivotSig = '';
    syncPivot();
    applyCoverLock(false);
    manageCustom();
    refreshDedupe();
  }

  /* ============================================================
     八、事件绑定：切换特效 / 开关 / 背景款式 / 新特效
     ============================================================ */
  function bindEvents(){
    // 1) 外圈/舞台特效下拉（既有监听器先跑完 setStageFxArt，再同步状态与去重）
    //    注意：既有 setStageFxArt 不识别新特效 id，会把 select.value 回写成 wmp_bars_waves，
    //    所以捕获阶段先记住用户真正选中的值
    var ringSel = $('fxStageArtSel');
    if (ringSel) ringSel.addEventListener('change', function(){
      var picked = state.ringPick || ringSel.value || 'off';
      state.ringPick = '';
      if (state.applying) return;
      if (isGLStyle(picked)){ selectGL(picked); return; }
      applyRingPicked(picked);
    });
    // 2) 外观面板「全屏舞台特效」
    var lookSel = $('selStageArt');
    if (lookSel) lookSel.addEventListener('change', function(){
      var picked = state.lookPick || lookSel.value || 'off';
      state.lookPick = '';
      if (state.applying) return;
      if (isGLStyle(picked)){ selectGL(picked); return; }
      applyRingPicked(picked);
    });
    // 3) 捕获阶段记录原始取值（新特效 id、#glVizSel 来源）
    document.addEventListener('change', function(e){
      var t = e.target;
      if (!t) return;
      if (t.id === 'glVizSel'){ state.glPick = t.value || ''; }
      else if (t.id === 'fxStageArtSel'){ state.ringPick = t.value || 'off'; }
      else if (t.id === 'selStageArt'){ state.lookPick = t.value || 'off'; }
    }, true);
    // 4) 全屏与舞台视觉特效下拉（WebGL 与经典 2D 共用入口）
    var glSel = $('glVizSel');
    if (glSel) glSel.addEventListener('change', function(){
      if (state.applying) return;
      var v = glSel.value || 'off';
      state.glPick = '';
      if (isGLStyle(v)){ selectGL(v); return; }
      if (v === 'off'){
        state.mode = '2d';
        state.style = currentRingInfo().on ? currentRingInfo().style : 'off';
        state.suppressBg = false;
        saveSel();
        clearCanvas2D($('fxCanvas'));
        refresh(true);
        return;
      }
      if (v === NEW_FX_ID){
        applyCustomPicked();
        return;
      }
      // 经典 2D：统一落到唯一的舞台外圈画布，并关闭 WebGL，保证选什么立即可见
      ensureGlOff();
      dispatchRing(v, { user: true });
    });
    // 5) 背景特效款式：环形类自动镜像到舞台外圈并去重；普通背景款式允许显示
    var bgSel = $('fxBgArtSel');
    if (bgSel) bgSel.addEventListener('change', function(){
      if (state.applying) return;
      var v = bgSel.value || '';
      var fromGl = !!state.glPick;
      state.glPick = '';
      state.suppressBg = false;
      if (v === NEW_FX_ID){
        applyCustomPicked();
        return;
      }
      var ri = currentRingInfo();
      if (fromGl || (BG_DUP_RING[v] && ri.on && ri.style === v)){
        // 环形/经典款统一由唯一的外圈画布绘制：镜像过去并压制背景画布，杜绝重复叠加
        state.suppressBg = true;
        ensureGlOff();
        dispatchRing(v, { user: true });
        return;
      }
      ensureGlOff();
      refresh(true);
    });
    // 6) 「背景特效 / 外圈特效」开关：同步状态，防止自动巡检反而把它打开
    document.addEventListener('click', function(e){
      var t = e.target && e.target.closest ? e.target.closest('#fxsArtBar [data-fxtg]') : null;
      if (!t) return;
      var k = t.getAttribute('data-fxtg');
      if (k === 'ringOn'){
        var wasOn = t.classList.contains('on');
        if (wasOn){
          // 即将关闭：立刻退出 2D 持续生效状态，避免巡检复位
          if (state.style && state.style !== 'off') state.prevRingStyle = state.style;
          state.mode = 'off'; state.style = 'off'; state.lastRingSel = 'off'; state.suppressBg = false;
          saveSel();
          setTimeout(function(){ refresh(true); }, 0);
        } else {
          setTimeout(function(){
            var l = layersFx();
            var v = l.ringStyle || state.prevRingStyle || 'mc_ring';
            if (!v || v === 'off') v = 'mc_ring';
            dispatchRing(v, { user: true });
          }, 0);
        }
      } else if (k === 'bgFxOn'){
        setTimeout(function(){
          if (t.classList.contains('on')){ state.suppressBg = false; refresh(true); }
        }, 0);
      }
    }, true);
    // 7) 「换一款」按钮：setStageFxArt 直接改 select.value 不派发 change，这里兜底同步
    document.addEventListener('click', function(e){
      var t = e.target && e.target.closest ? e.target.closest('#btnFxArtNext, #fxsNextArtBtn') : null;
      if (!t) return;
      state.nextClickAt = Date.now();
      setTimeout(function(){
        var rs = $('fxStageArtSel');
        if (rs && rs.value && rs.value !== state.lastRingSel) applyRingPicked(rs.value);
      }, 0);
    }, false);
    // 8) 切歌/切换播放模式等自动化流程可能调用 pmSetVisual 关掉特效：用户已选中的特效不被自动关掉
    wrapBridge();
  }

  function wrapGl(){
    var gl = window.bmGlViz;
    if (!gl || gl.__w2wrapped) return;
    gl.__w2wrapped = true;
    var origSetStyle = gl.setStyle.bind(gl);
    // 原模块对象字面量里 setManual 被后面的同名键覆盖成了「只记录不激活」，这里修正为真正激活
    gl.setManual = function(v){
      if (v == null && state.mode === 'gl' && state.style && state.style !== 'off') return;
      return origSetStyle(v, true);
    };
    var origClear = gl.clearManual;
    gl.clearManual = function(){
      if (state.mode === 'gl' && state.style && state.style !== 'off') return origSetStyle(state.style, true);
      return origClear.apply(gl, arguments);
    };
  }
  function wrapBridge(){
    var b = window.__bmLyrBridge;
    if (!b || b.__w2pmWrapped || typeof b.pmSetVisual !== 'function') return;
    var orig = b.pmSetVisual;
    b.pmSetVisual = function(opts){
      try{
        if (opts && window.__bmPlayMode !== 'wallpaper'){
          var o = {};
          for (var k in opts) if (Object.prototype.hasOwnProperty.call(opts, k)) o[k] = opts[k];
          // 用户已选中的舞台特效优先于模式自动设置；背景压制由本片段 CSS 负责
          if (state.mode === '2d' && state.style && state.style !== 'off') o.ringOff = false;
          if (state.suppressBg || (state.mode === 'gl' && state.style && state.style !== 'off')) o.bgFxOff = false;
          return orig.call(this, o);
        }
      }catch(e){}
      return orig.apply(this, arguments);
    };
    b.__w2pmWrapped = true;
  }
  // 取消舞台封面上通过 Web Animations 发起的缩放动画（保持静态居中）
  function wrapAnimate(){
    try{
      var orig = Element.prototype.animate;
      if (!orig || orig.__w2wrap) return;
      var wrapped = function(){
        try{
          if (this && this.closest && this.closest('#fxStage .fxs-cover')){
            return { finished: Promise.resolve(), cancel: function(){}, play: function(){}, pause: function(){}, addEventListener: function(){} };
          }
        }catch(e){}
        return orig.apply(this, arguments);
      };
      wrapped.__w2wrap = true;
      Element.prototype.animate = wrapped;
    }catch(e){}
  }

  /* ============================================================
     九、持续生效巡检（900ms 一次，仅在状态漂移时写 DOM；空白抽检 3.6s 一次）
     ============================================================ */
  function reassertRing(reason){
    if (state.mode !== '2d' || !state.style || state.style === 'off' || state.style === NEW_FX_ID) return;
    if (state.applying) return;
    dispatchRing(state.style, { fromWatch: true });
  }
  function checkCanvasAlive(){
    var cv = $('fxCanvas'); if (!cv) return;
    var cs = getComputedStyle(cv);
    if (cs.display === 'none' || parseFloat(cs.opacity || '1') < 0.05){ reassertRing('hidden'); return; }
    if (cv.width < 4 || cv.height < 4){ reassertRing('zero'); return; }
    try{
      var ctx = cv.getContext('2d'); if (!ctx) return;
      var p = ringPivot();
      var dpr = cv.clientWidth > 0 ? (cv.width / cv.clientWidth) : 1;
      var sx = Math.max(0, Math.round(p.x * dpr - 90)), sy = Math.max(0, Math.round(p.y * dpr - 90));
      var bw = Math.min(cv.width - sx, 180), bh = Math.min(cv.height - sy, 180);
      if (bw < 4 || bh < 4) return;
      var d = ctx.getImageData(sx, sy, bw, bh).data;
      var non = 0;
      for (var i = 3; i < d.length; i += 16){ if (d[i] > 6){ non++; if (non > 8) break; } }
      if (non <= 8){
        state.blankHits++;
        if (state.blankHits >= 2){ state.blankHits = 0; reassertRing('blank'); }
      } else state.blankHits = 0;
    }catch(e){}
  }
  function tick(){
    if (!state.inited) return;
    var st = stageEl(); if (!st) return;
    state.tickN++;
    if (state.tickN === 1 || state.tickN === 2 || state.tickN === 4 || state.tickN === 8) injectNewOption();
    var on = st.classList.contains('on');
    if (!on){
      if (st.classList.contains('w2-ring-spin')) st.classList.remove('w2-ring-spin');
      stopCustom();
      return;
    }
    if (ukActive()) return; // 统一 K 歌窗托管 WebGL/2D 时不干预
    // 1) 外部改了外圈下拉（换一款 / 其它脚本直接调用）→ 按用户切换处理
    var ringSel = $('fxStageArtSel');
    var l = layersFx();
    if (ringSel && ringSel.value !== state.lastRingSel && !state.applying){
      // W25-FX2：真实用户改下拉已由 change 监听处理；900ms tick 不再对程序化 value 差异派发 applyRingPicked 抢自动
      state.lastRingSel = ringSel.value || 'off';
    }
    // 2) W25-FX2：900ms 巡检不抢自动/外部改环；仅用户手动锁 ring 时复位漂移，其余跟随 fxLayers 同步本地状态与去重
    var w15mT = null;
    try{ var rawMT = localStorage.getItem('bm_w15e_autopreset_manual_v1'); w15mT = rawMT ? JSON.parse(rawMT) : null; }catch(e){}
    var userRingLockT = !!(w15mT && w15mT.ring && w15mT.ring.on);
    if (state.mode === '2d' && state.style && state.style !== 'off' && state.style !== NEW_FX_ID){
      if (userRingLockT && (l.ringOn === false || (l.ringStyle && l.ringStyle !== state.style && l.ringStyle !== 'off'))){
        reassertRing('state');
      } else if (!userRingLockT){
        if (l.ringOn === false){
          state.mode = 'off'; state.style = 'off'; state.lastRingSel = 'off'; saveSel();
        } else if (l.ringStyle && l.ringStyle !== state.style){
          state.style = l.ringStyle; state.lastRingSel = l.ringStyle; saveSel();
        }
      }
    }
    state.suppressBg = !!(l.bgFxOn && l.ringOn && l.bgFxStyle && l.ringStyle && l.bgFxStyle === l.ringStyle && BG_DUP_RING[l.bgFxStyle]);
    // 3) GL 模式：被自动规则停掉 → 重新激活；非 GL 模式若 GL 还开着 → 关掉
    var gs = glState();
    if (state.mode === 'gl' && state.style && state.style !== 'off'){
      if (window.bmGlViz && (!gs || !gs.active || gs.style !== state.style || gs.currentStyle !== state.style)){
        if (!window.__WP_MODE__){ try{ window.bmGlViz.setStyle(state.style, true); }catch(e){} }
      }
    } else if (gs && gs.active && !ukActive()){
      ensureGlOff();
    }
    // 4) 2D 画布是否仍在画（低频抽检）
    if (userRingLockT && state.mode === '2d' && state.style && state.style !== 'off' && state.style !== NEW_FX_ID && (state.tickN % 4 === 0)){
      checkCanvasAlive();
    }
    refresh(false);
  }

  /* ============================================================
     十、初始化
     ============================================================ */
  function init(){
    if (state.inited) return;
    if (!stageEl() || !$('fxStageArtSel')){
      // DOM 尚未就绪时稍后重试（最多 20 次）
      state._retry = (state._retry || 0) + 1;
      if (state._retry <= 20) setTimeout(init, 250);
      return;
    }
    state.inited = true;
    injectNewOption();
    wrapGl();
    wrapBridge();
    wrapAnimate();

    var saved = parseLS(LS_SEL);
    if (saved && typeof saved === 'object' && saved.mode){
      state.mode = saved.mode;
      state.style = saved.style || 'off';
      if (state.mode === '2d' && state.style !== 'off') state.prevRingStyle = state.style;
    } else {
      // 首次使用：完全跟随页面既有配置，不擅自改用户设置
      var l = layersFx();
      var rs = $('fxStageArtSel');
      var cur = rs ? rs.value : 'off';
      if ((!cur || cur === 'off') && l.ringOn && l.ringStyle) cur = l.ringStyle;
      state.mode = (cur && cur !== 'off') ? '2d' : 'off';
      state.style = cur || 'off';
    }
    state.suppressBg = false;  // W25-FX2：启动不默认压背景，由 setStageClass 按同款圆环重复精确计算

    // 按已保存选择同步 UI（不主动 dispatch change，避免弹出提示）
    if (state.mode === '2d' && state.style === NEW_FX_ID){
      ['fxStageArtSel', 'selStageArt'].forEach(function(id){
        var s = $(id); if (s && hasOption(s, NEW_FX_ID)) s.value = NEW_FX_ID;
      });
      state.lastRingSel = NEW_FX_ID;
      refreshGs();
    } else if (state.mode === '2d' && state.style && state.style !== 'off'){
      ['fxStageArtSel', 'selStageArt'].forEach(function(id){
        var s = $(id); if (s && hasOption(s, state.style)) s.value = state.style;
      });
      refreshGs();
    } else if (state.mode === 'gl' && state.style && state.style !== 'off'){
      var gsSel = $('glVizSel'); if (gsSel) gsSel.value = state.style;
    }
    var rs0 = $('fxStageArtSel');
    state.lastRingSel = rs0 ? rs0.value : 'off';
    if (state.mode === '2d' && state.style === NEW_FX_ID) state.lastRingSel = NEW_FX_ID;

    bindEvents();
    bindCoverObservers();
    // 接管页面既有的封面适配入口，改为我们稳定的静止居中算法
    try{ window.__bmFitFxCover = function(){ applyCoverLock(true); }; }catch(e){}

    refresh(true);
    setInterval(tick, 900);
    setTimeout(function(){ injectNewOption(); refresh(true); }, 800);
    setTimeout(function(){ injectNewOption(); refresh(true); }, 1800);
  }

  // 对外暴露只读状态与手动切换入口（供测试与其它脚本读取，不参与渲染）
  window.__bmW2Fx = {
    getState: function(){
      return {
        mode: state.mode, style: state.style, suppressBg: state.suppressBg, spinOn: state.spinOn,
        coverLock: state.coverLock, newFx: NEW_FX_ID, customActive: customActive(),
        lastRingSel: state.lastRingSel, pivotSig: state.pivotSig
      };
    },
    select: function(v){ if (isGLStyle(v)){ selectGL(v); } else { dispatchRing(v, { user: true }); } },
    getNewFxId: function(){ return NEW_FX_ID; }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
