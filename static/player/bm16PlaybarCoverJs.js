
(function(){
  'use strict';
  if (window.__bmPlaybarInit) return;
  window.__bmPlaybarInit = true;
  var VERSION = 'w16p-2';

  /* ==========================================================================
     0. 基础工具 + 动效档位（复用 W14-M __bmMotionTheme 与性能保护）
     ========================================================================== */
  function $(id){ return document.getElementById(id); }
  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function clamp(n, a, b){ n = Number(n); if (!isFinite(n)) n = a; return Math.max(a, Math.min(b, n)); }
  function round(n){ return Math.round(Number(n) * 10) / 10; }
  /* 页面「整体界面缩放」用 body.style.zoom：getBoundingClientRect 给的是缩放后的视觉像素，
     而 CSS 布局/calc/grid 用未缩放的 CSS 像素。两者混算会让比例改变后三栏宽度对不上 → 重叠。
     这里统一取当前缩放系数：所有测量值先除回 CSS 像素再参与布局，动画位移用 CSS 像素（会被祖先 zoom 正确放大）。 */
  function zoomOf(el){
    try{
      var b = document.body;
      var v = b ? parseFloat(b.style && b.style.zoom) : 0;
      if (!(v > 0 && isFinite(v))){
        var t = el || b;
        var cs = t ? getComputedStyle(t) : null;
        v = cs ? parseFloat(cs.zoom) : 0;
      }
      return (v > 0 && isFinite(v)) ? v : 1;
    }catch(e){ return 1; }
  }
  function rectOf(el){
    if (!el) return null;
    var r = el.getBoundingClientRect();
    var z = zoomOf(el) || 1;
    return { x: r.left / z, y: r.top / z, w: r.width / z, h: r.height / z, right: r.right / z, bottom: r.bottom / z };
  }
  function isVisible(el){
    if (!el || !el.isConnected) return false;
    if (!el.getClientRects || !el.getClientRects().length) return false;
    var cs = getComputedStyle(el);
    return cs.display !== 'none' && cs.visibility !== 'hidden';
  }
  function uiTransEnabled(){
    try{ return localStorage.getItem('bm_ui_trans_anim') !== 'false'; }catch(e){ return true; }
  }
  /* 统一动效档位：返回 { mode:'on'|'reduced'|'off', dur, ease, ghost } */
  function fxSpec(){
    var b = document.body;
    var eff = 'on', dur = { fast: 140, base: 240, slow: 360 }, userMode = 'auto';
    try{
      var mt = window.__bmMotionTheme;
      if (mt && typeof mt.state === 'function'){
        var s = mt.state() || {};
        if (s.effective) eff = s.effective;
        if (s.dur && isFinite(s.dur.base)) dur = s.dur;
        if (s.motion) userMode = s.motion;
      } else if (b){
        if (b.classList.contains('bm-mo-off')) eff = 'off';
        else if (b.classList.contains('bm-mo-reduced')) eff = 'reduced';
      }
    }catch(e){}
    /* 性能 hot 自动降级只在「自动」模式下生效；用户显式「始终开」时尊重用户选择（仍受 rAF 30fps 性能保护） */
    if (userMode !== 'on'){
      if (b && b.classList.contains('bm-perf-hot') && eff === 'on') eff = 'reduced';
      try{
        var g = (typeof window.__bmPerfGuardGetState === 'function') ? window.__bmPerfGuardGetState() : null;
        if (g && g.hot && eff === 'on') eff = 'reduced';
      }catch(e2){}
    }
    if (!uiTransEnabled()) eff = 'off';
    if (eff === 'off') return { mode: 'off', dur: 0, ease: 'linear', ghost: false };
    if (eff === 'reduced') return { mode: 'reduced', dur: Math.max(80, Math.min(160, Number(dur.fast) || 110)), ease: 'ease', ghost: true };
    var base = Number(dur.base) || 240, slow = Number(dur.slow) || 360;
    var ease = 'cubic-bezier(.22,.72,.24,1)';
    try{ var es = getComputedStyle(document.documentElement).getPropertyValue('--bm-ease'); if (es && es.trim()) ease = es.trim(); }catch(e3){}
    return { mode: 'on', dur: Math.max(base, slow), ease: ease, ghost: true };
  }

  var D = {
    scenes: {},
    booted: false,
    openMore: '',
    errors: [],
    dbg: { flips: 0, enters: 0, leaves: 0, coverSwaps: 0, coverAnimIn: 0, coverGhosts: 0, coverResizes: 0, layouts: 0, changedLayouts: 0 },
    coverLast: null,
    coverFlips: [],
    coverAttached: {}
  };
  function err(tag, e){ D.errors.push(String(tag) + ':' + String((e && e.message) || e)); if (D.errors.length > 40) D.errors.shift(); }

  /* ==========================================================================
     1. 封面动画（切歌换封面转场 / 缩放 / 位移）
     ========================================================================== */
  var COVER_IMGS = ['cover', 'pbCover', 'fxCoverImg', 'fxsNowCover', 'ukCoverImg'];

  function isVinylLike(img){
    if (!img) return false;
    if (img.id === 'ukCoverImg') return true;
    var p = img.parentElement;
    if (p && p.classList && (p.classList.contains('m-vinyl') || p.classList.contains('m-cd'))) return true;
    return false;
  }
  function spawnCoverGhost(img, prevUrl){
    if (!img || !prevUrl) return null;
    var host = img.parentElement;
    if (!host) return null;
    try{
      var hcs = getComputedStyle(host);
      if (hcs.position === 'static') host.style.position = 'relative';
    }catch(e){}
    var w = img.offsetWidth, h = img.offsetHeight;
    if (!(w > 2 && h > 2)) return null;
    var cs = getComputedStyle(img);
    var g = document.createElement('div');
    g.className = 'bm16-cover-ghost';
    g.setAttribute('aria-hidden', 'true');
    g.style.cssText = 'position:absolute;pointer-events:none;z-index:6;'
      + 'left:' + img.offsetLeft + 'px;top:' + img.offsetTop + 'px;width:' + w + 'px;height:' + h + 'px;'
      + 'border-radius:' + (cs.borderRadius || '0px') + ';'
      + 'background-size:cover;background-position:center;background-repeat:no-repeat;'
      + 'box-shadow:' + (cs.boxShadow || 'none') + ';';
    g.style.backgroundImage = 'url("' + String(prevUrl).replace(/"/g, '%22') + '")';
    host.appendChild(g);
    return g;
  }
  function dropGhost(g){ try{ if (g && g.parentNode) g.parentNode.removeChild(g); }catch(e){} }
  /* 清理某封面遗留的残影/淡入浮层：换图过快或在全屏可见期间被多次同步时，旧浮层可能还没走完定时清理，
     不清会一直以旧图残影叠在新封面上（并阻塞后续残影淡入判断） */
  function cleanCoverGhosts(img){
    try{
      if (!img) return;
      /* 先前未播完的淡入 WAAPI 先取消（fill:both 的残留动画会一直挂在 getAnimations 里干扰新动画/透明度） */
      if (img.__bm16Anim){ try{ img.__bm16Anim.cancel(); }catch(ea){} img.__bm16Anim = null; }
      try{ (img.getAnimations ? img.getAnimations() : []).forEach(function(a){ try{ if (a.animationName === 'bm16coverin' || a.animationName === 'bm16coverghost') a.cancel(); }catch(eb){} }); }catch(ec){}
      if (img.__bm16Ghost){ dropGhost(img.__bm16Ghost); img.__bm16Ghost = null; }
      if (img.__bm16FxOverlay){
        try{ dropGhost(img.__bm16FxOverlay.g); }catch(e0){}
        img.__bm16FxOverlay = null;
      }
      if (img.id === 'fxCoverImg'){
        var fw = $('bm16FsCoverWrap');
        if (fw) qsa('.bm16-cover-ghost, .bm16-cover-fadein', fw).forEach(function(n){ dropGhost(n); });
      }
      var hp = img.parentElement;
      if (hp && img.id !== 'fxCoverImg'){
        qsa('.bm16-cover-ghost', hp).forEach(function(n){ dropGhost(n); });
      }
    }catch(e){}
  }

  function releaseInlineOpacity(img){
    /* 先把内联 opacity 固定为 1（transition 仍为 none），再异步同时撤掉 → 不会触发 CSS opacity 过渡动画 */
    try{ img.style.setProperty('opacity', '1', 'important'); }catch(e){}
    setTimeout(function(){
      try{ if (img.__bm16Anim) return; img.style.removeProperty('opacity'); img.style.removeProperty('transition'); }catch(e){}
    }, 42);
  }
  function finishCoverSwap(img, vinyl, nowUrl){
    if (img.__bm16FxOverlay){ fxOverlayFinish(img, vinyl, nowUrl); return; }
    var spec = fxSpec();
    var ghost = img.__bm16Ghost || null;
    img.__bm16Ghost = null;
    if (img.__bm16ReadyTimer){ clearTimeout(img.__bm16ReadyTimer); img.__bm16ReadyTimer = 0; }
    if (spec.mode === 'off'){
      dropGhost(ghost);
      releaseInlineOpacity(img);
      return;
    }
    var dur = spec.dur, ease = spec.ease;
    if (ghost){
      var gk = (spec.mode === 'on')
        ? (vinyl ? [{ opacity: 1, rotate: '0deg', scale: '1' }, { opacity: 0, rotate: '-16deg', scale: '0.90' }]
                 : [{ opacity: 1, scale: '1' }, { opacity: 0, scale: '0.95' }])
        : [{ opacity: 1 }, { opacity: 0 }];
      var rm = function(){ dropGhost(ghost); };
      try{
        var ga = ghost.animate(gk, { duration: dur, easing: ease, fill: 'forwards' });
        try{ ga.animationName = 'bm16coverghost'; }catch(eg){}
        ga.onfinish = rm; ga.oncancel = rm;
        setTimeout(rm, dur + 450);
      }catch(e){ setTimeout(rm, dur + 60); }
    }
    if (!isVisible(img)){ releaseInlineOpacity(img); return; }
    /* 注意：整个 WAAPI 动画期间保持内联 transition:none，避免 CSS opacity 过渡叠加成长动画 */
    var kf = (spec.mode === 'on')
      ? (vinyl ? [{ opacity: 0, scale: '0.90', rotate: '14deg' }, { opacity: 1, scale: '1', rotate: '0deg' }]
               : [{ opacity: 0, scale: '1.07' }, { opacity: 1, scale: '1' }])
      : [{ opacity: 0 }, { opacity: 1 }];
    try{
      img.style.removeProperty('opacity');
      var a = img.animate(kf, { duration: dur, easing: ease, fill: 'both' });
      try{ a.animationName = 'bm16coverin'; }catch(ena){}
      D.dbg.coverAnimIn++;
      var fin = function(){
        if (img.__bm16Anim !== a) return;
        img.__bm16Anim = null;
        try{ img.style.setProperty('opacity', '1', 'important'); }catch(e0){}
        try{ a.cancel(); }catch(e){}
        setTimeout(function(){ try{ img.style.removeProperty('opacity'); img.style.removeProperty('transition'); }catch(e1){} }, 42);
      };
      a.onfinish = fin;
      img.__bm16Anim = a;
      setTimeout(fin, dur + 220);
    }catch(e2){ releaseInlineOpacity(img); }
  }

  function handleCoverSrc(img){
    if (!img) return;
    var now = img.getAttribute('src') || '';
    var prev = img.__bm16Src || '';
    if (now === prev) return;
    img.__bm16Src = now;
    img.__bm16Pending = '';
    D.dbg.coverSwaps++;
    /* 上一次换封面的残影/全屏浮层先统一清掉（含 fxOverlay 与遗留 DOM，防止叠多层） */
    cleanCoverGhosts(img);
    if (img.__bm16ReadyTimer){ clearTimeout(img.__bm16ReadyTimer); img.__bm16ReadyTimer = 0; }
    if (!now){
      img.style.removeProperty('opacity'); img.style.removeProperty('transition');
      return;
    }
    var spec = fxSpec();
    var vinyl = isVinylLike(img);
    /* 只有当前真正可见（含祖先 visibility/display）的封面才做残影/淡入；隐藏场景（如未开全屏/小窗）只换图不放动画 */
    var hadRect = isVisible(img) && img.offsetWidth > 2 && img.offsetHeight > 2;
    if (spec.mode !== 'off' && prev && hadRect){
      if (img.id === 'fxCoverImg' && fxOverlayStart(img, prev, now)){
        D.dbg.coverGhosts++;
      } else {
        var g = spawnCoverGhost(img, prev);
        if (g){ img.__bm16Ghost = g; D.dbg.coverGhosts++; }
      }
    }
    /* 新图加载完成前先隐藏（旧图残影压在上面，不闪白） */
    img.style.setProperty('opacity', '0', 'important');
    img.style.setProperty('transition', 'none', 'important');
    var token = now;
    img.__bm16Pending = token;
    img.__bm16OnReady = function(){
      if (img.__bm16Pending !== token) return;
      img.__bm16Pending = '';
      D.coverLast = { id: img.id, prev: String(prev).slice(-48), next: String(now).slice(-48), vinyl: vinyl, mode: fxSpec().mode, t: Math.round(performance.now()) };
      finishCoverSwap(img, vinyl, now);
    };
    if (img.complete && img.naturalWidth > 0){
      img.__bm16OnReady();
    } else {
      img.__bm16ReadyTimer = setTimeout(function(){
        if (img.__bm16Pending !== token) return;
        finishCoverSwap(img, vinyl);
      }, 6000);
    }
  }

  function attachCover(img){
    if (!img || img.__bm16CoverBound || img.getAttribute('data-bm16-cover-bound') === '1') return;
    if (img.__bm16CoverBound) return;
    img.__bm16CoverBound = true;
    img.__bm16Src = img.getAttribute('src') || '';
    img.addEventListener('load', function(){
      if (img.__bm16Pending && typeof img.__bm16OnReady === 'function'){ try{ img.__bm16OnReady(); }catch(e){} }
    });
    img.addEventListener('error', function(){
      img.__bm16Pending = '';
      if (img.__bm16ReadyTimer){ clearTimeout(img.__bm16ReadyTimer); img.__bm16ReadyTimer = 0; }
      if (img.__bm16Ghost){ dropGhost(img.__bm16Ghost); img.__bm16Ghost = null; }
      if (img.__bm16FxOverlay){ dropGhost(img.__bm16FxOverlay.g); img.__bm16FxOverlay = null; }
      releaseInlineOpacity(img);
    });
    try{
      var mo = new MutationObserver(function(muts){
        for (var i = 0; i < muts.length; i++){
          if (muts[i].attributeName === 'src'){ handleCoverSrc(img); break; }
        }
      });
      mo.observe(img, { attributes: true, attributeFilter: ['src'] });
      img.__bm16CoverMo = mo;
    }catch(e){}
  }

  /* K 歌封面：把 #ukCoverBox 包进 #bm16UkCoverWrap 做位置/尺寸 FLIP（W14-K 对内层 transition:none 不影响包裹层） */
  var ukFlipTimer = 0;
  function scheduleUkFlip(){ if (ukFlipTimer) clearTimeout(ukFlipTimer); ukFlipTimer = setTimeout(applyUkFlip, 26); }
  /* K 歌封面 FLIP 用「布局几何」(offset*) 而不是 getBoundingClientRect：
     rect 会带上正在跑的 wrap transform/scale，连续改尺寸时会把上一次动画的缩放当成旧尺寸，
     导致 sx 越滚越大、封面来回抽搐；offset* 始终反映真实布局尺寸，稳定无反馈。 */
  function ukLayoutRect(box){
    if (!box) return null;
    return { x: box.offsetLeft, y: box.offsetTop, w: box.offsetWidth, h: box.offsetHeight };
  }
  function applyUkFlip(){
    ukFlipTimer = 0;
    var box = $('ukCoverBox'), wrap = $('bm16UkCoverWrap');
    if (!box || !wrap || !box.__bm16Wrapped) return;
    /* 新一次 FLIP 前先取消上一次未播完的 wrap 动画，避免多层动画叠加 */
    try{
      if (wrap.__bm16UkAnim){ wrap.__bm16UkAnim.cancel(); wrap.__bm16UkAnim = null; }
      if (wrap.getAnimations){ wrap.getAnimations().forEach(function(x){ try{ x.cancel(); }catch(_e){} }); }
    }catch(e0){}
    var r = ukLayoutRect(box);
    var prev = box.__bm16LastRect;
    if (!r || r.w < 2){ box.__bm16LastRect = r; return; }
    box.__bm16LastRect = r;
    if (!prev || prev.w < 2 || prev.h < 2) return;
    if (!isVisible(box)) return;
    var dx = prev.x - r.x, dy = prev.y - r.y;
    var sx = prev.w / r.w, sy = prev.h / r.h;
    if (Math.abs(dx) < 0.5 && Math.abs(dy) < 0.5 && Math.abs(sx - 1) < 0.008 && Math.abs(sy - 1) < 0.008) return;
    var spec = fxSpec();
    if (spec.mode === 'off') return;
    var kf = (spec.mode === 'on')
      ? [{ translate: dx.toFixed(1) + 'px ' + dy.toFixed(1) + 'px', scale: sx.toFixed(4) + ' ' + sy.toFixed(4) }, { translate: '0px 0px', scale: '1 1' }]
      : [{ opacity: 0.35 }, { opacity: 1 }];
    try{
      wrap.style.transformOrigin = '0 0';
      var a = wrap.animate(kf, { duration: spec.mode === 'on' ? spec.dur : Math.min(140, spec.dur), easing: spec.ease });
      D.dbg.coverResizes++;
      D.coverFlips.push({ target: 'ukCoverBox', dx: round(dx), dy: round(dy), sx: round(sx), sy: round(sy), mode: spec.mode, t: Math.round(performance.now()) });
      if (D.coverFlips.length > 30) D.coverFlips.shift();
      if (a){
        var done = function(){ if (wrap.__bm16UkAnim === a) wrap.__bm16UkAnim = null; };
        a.onfinish = done; a.oncancel = done;
        wrap.__bm16UkAnim = a;
      }
    }catch(e){}
  }
  function ensureUkCoverWrap(){
    var box = $('ukCoverBox');
    if (!box || !box.parentNode) return false;
    var wrap = $('bm16UkCoverWrap');
    /* 已经包在当前父节点里 → 复用 */
    if (wrap && box.parentNode === wrap && box.__bm16Wrapped){ return true; }
    /* 核心重开 K 歌窗时可能重建/挪动 #ukCoverBox：重新建包裹层（旧包裹层若残留先移除） */
    if (wrap && box.parentNode !== wrap){ try{ wrap.parentNode && wrap.parentNode.removeChild(wrap); }catch(e){} wrap = null; }
    if (!wrap){
      wrap = document.createElement('div');
      wrap.id = 'bm16UkCoverWrap';
      wrap.className = 'bm16-uk-cover-wrap';
      wrap.setAttribute('data-bm16-uk-cover', '');
    }
    if (box.parentNode !== wrap){
      var host = box.parentNode;
      if (wrap.parentNode !== host) host.insertBefore(wrap, box);
      wrap.appendChild(box);
    }
    box.__bm16Wrapped = true;
    box.__bm16LastRect = ukLayoutRect(box);
    if (!box.__bm16FlipMo){
      try{
        var mo = new MutationObserver(function(){ scheduleUkFlip(); });
        mo.observe(box, { attributes: true, attributeFilter: ['style', 'class'] });
        box.__bm16FlipMo = mo;
      }catch(e){}
    }
    var uimg = $('ukCoverImg'); if (uimg) attachCover(uimg);
    return true;
  }
  var ukWatchTries = 0;
  function watchUkCover(){
    if (ensureUkCoverWrap()) return;
    if (ukWatchTries++ > 40) return;
    setTimeout(watchUkCover, 250);
  }
  function watchKtvBody(){
    var body = $('mvBody');
    if (!body || body.__bm16BodyObs) return;
    body.__bm16BodyObs = true;
    try{
      new MutationObserver(function(){
        var box = $('ukCoverBox'), wrap = $('bm16UkCoverWrap');
        if (box && (!wrap || box.parentNode !== wrap)){ setTimeout(function(){ ensureUkCoverWrap(); }, 0); }
        else if (!box && wrap){ setTimeout(function(){ ensureUkCoverWrap(); }, 120); }
      }).observe(body, { childList: true });
    }catch(e){}
  }

  /* 全屏/屏保封面：把 .fxs-cover 包进 #bm16FsCoverWrap（动画都作用在包裹层，不受 W2FxFix 取消子树动画影响） */
  function ensureFsCoverWrap(){
    var cov = qs('#fxStage .fxs-cover');
    if (!cov || !cov.parentNode) return false;
    var wrap = $('bm16FsCoverWrap');
    if (wrap && cov.parentNode === wrap) return true;
    if (!wrap){
      wrap = document.createElement('div');
      wrap.id = 'bm16FsCoverWrap';
      wrap.className = 'bm16-fs-cover-wrap';
      wrap.setAttribute('aria-hidden', 'true');
      wrap.setAttribute('data-bm16-fs-cover-wrap', '');
    }
    var host = cov.parentNode;
    if (wrap.parentNode !== host || wrap.nextSibling !== cov) host.insertBefore(wrap, cov);
    wrap.appendChild(cov);
    return true;
  }
  function covLocalRect(cov){
    if (!cov) return null;
    return { x: cov.offsetLeft, y: cov.offsetTop, w: cov.offsetWidth, h: cov.offsetHeight };
  }

  /* 全屏封面换图：旧图残影/新图淡入做成包裹层上的浮层（不被 W2FxFix 取消），真实 img 隐藏到动画结束再显示 */
  var FS_OV_CLASS_IN = 'bm16-cover-fadein';
  function fxOverlayMake(ov, cls, url){
    var d = document.createElement('div');
    d.className = cls;
    d.setAttribute('aria-hidden', 'true');
    d.style.cssText = 'position:absolute;pointer-events:none;left:' + ov.left + 'px;top:' + ov.top + 'px;width:' + ov.w + 'px;height:' + ov.h + 'px;'
      + 'border-radius:' + ov.radius + ';box-shadow:' + ov.shadow + ';background-size:cover;background-position:center;background-repeat:no-repeat;z-index:6;';
    d.style.backgroundImage = 'url("' + String(url).replace(/"/g, '%22') + '")';
    ov.wrap.appendChild(d);
    return d;
  }
  function fxOverlayStart(img, prev, now){
    if (!ensureFsCoverWrap()) return false;
    var cov = qs('#fxStage .fxs-cover'), wrap = $('bm16FsCoverWrap');
    if (!cov || !wrap || !isVisible(img)) return false;
    var lr = covLocalRect(cov);
    if (!lr || !(lr.w > 4 && lr.h > 4)) return false;
    var inner = $('fxCoverWrap'); var ics = inner ? getComputedStyle(inner) : null;
    var ov = { wrap: wrap, left: lr.x, top: lr.y, w: lr.w, h: lr.h, radius: ics ? ics.borderRadius : '50%', shadow: ics ? ics.boxShadow : 'none' };
    var ghost = prev ? fxOverlayMake(ov, 'bm16-cover-ghost', prev) : null;
    img.style.setProperty('opacity', '0', 'important');
    img.style.setProperty('transition', 'none', 'important');
    img.__bm16FxOverlay = { ov: ov, g: ghost, now: now };
    return true;
  }
  function fxOverlayFinish(img, vinyl, nowUrl){
    var fx = img.__bm16FxOverlay; img.__bm16FxOverlay = null;
    var spec = fxSpec();
    var ov = fx.ov, g = fx.g;
    if (spec.mode === 'off'){ dropGhost(g); releaseInlineOpacity(img); return; }
    var dur = spec.dur, ease = spec.ease;
    if (g){
      var gk = (spec.mode === 'on')
        ? (vinyl ? [{ opacity: 1, rotate: '0deg', scale: '1' }, { opacity: 0, rotate: '-16deg', scale: '0.90' }]
                 : [{ opacity: 1, scale: '1' }, { opacity: 0, scale: '0.95' }])
        : [{ opacity: 1 }, { opacity: 0 }];
      try{
        var ga = g.animate(gk, { duration: dur, easing: ease, fill: 'forwards' });
        try{ ga.animationName = 'bm16coverghost'; }catch(eg){}
        setTimeout(function(){ dropGhost(g); }, dur + 160);
      }catch(e){ setTimeout(function(){ dropGhost(g); }, dur + 60); }
    }
    var finOverlay = null;
    try{
      if (nowUrl){ finOverlay = fxOverlayMake(ov, FS_OV_CLASS_IN, nowUrl); }
      if (finOverlay){
        finOverlay.style.opacity = '0';
        var kf = (spec.mode === 'on')
          ? (vinyl ? [{ opacity: 0, scale: '0.90', rotate: '14deg' }, { opacity: 1, scale: '1', rotate: '0deg' }]
                   : [{ opacity: 0, scale: '1.07' }, { opacity: 1, scale: '1' }])
          : [{ opacity: 0 }, { opacity: 1 }];
        var fa = finOverlay.animate(kf, { duration: dur, easing: ease, fill: 'both' });
        try{ fa.animationName = 'bm16coverin'; }catch(e2){}
        D.dbg.coverAnimIn++;
        var rmF = function(){ dropGhost(finOverlay); };
        fa.onfinish = rmF; fa.oncancel = rmF;
        setTimeout(rmF, dur + 220);
      }
    }catch(e3){ if (finOverlay) dropGhost(finOverlay); }
    setTimeout(function(){
      dropGhost(g);
      releaseInlineOpacity(img);
    }, dur + 60);
  }

  var fsCoverTimer = 0;
  function scheduleFsCoverFlip(){ if (fsCoverTimer) clearTimeout(fsCoverTimer); fsCoverTimer = setTimeout(applyFsCoverFlip, 28); }
  function applyFsCoverFlip(){
    fsCoverTimer = 0;
    var cov = qs('#fxStage .fxs-cover');
    if (!cov) return;
    ensureFsCoverWrap();
    var wrap = $('bm16FsCoverWrap');
    if (!wrap) return;
    var r = covLocalRect(cov);
    var prev = cov.__bm16LastRect;
    if (!r || r.w < 2){ cov.__bm16LastRect = r; return; }
    cov.__bm16LastRect = r;
    if (!prev || prev.w < 2) return;
    var dx = (prev.x + prev.w / 2) - (r.x + r.w / 2);
    var dy = (prev.y + prev.h / 2) - (r.y + r.h / 2);
    var sx = prev.w / r.w, sy = prev.h / r.h;
    if (Math.abs(dx) < 0.6 && Math.abs(dy) < 0.6 && Math.abs(sx - 1) < 0.008 && Math.abs(sy - 1) < 0.008) return;
    var spec = fxSpec();
    if (spec.mode === 'off') return;
    if (spec.mode === 'reduced'){
      D.coverFlips.push({ target: 'fxsCover', dx: round(dx), dy: round(dy), sx: round(sx), sy: round(sy), mode: 'reduced', t: Math.round(performance.now()) });
      return;
    }
    try{
      /* 动画 #bm16FsCoverWrap（.fxs-cover 的父级，不在 W2FxFix 的取消子树内）；
         transform-origin 设到「新封面中心」，translate 用中心位移差、scale 用旧/新尺寸比 → 精确 FLIP */
      wrap.style.transformOrigin = (r.x + r.w / 2) + 'px ' + (r.y + r.h / 2) + 'px';
      var wa = wrap.animate([
        { translate: dx.toFixed(1) + 'px ' + dy.toFixed(1) + 'px', scale: sx.toFixed(4) + ' ' + sy.toFixed(4) },
        { translate: '0px 0px', scale: '1 1' }
      ], { duration: spec.dur, easing: spec.ease });
      try{ wa.animationName = 'bm16fscoverflip'; }catch(e0){}
      wa.onfinish = function(){ try{ wrap.style.removeProperty('transform-origin'); }catch(e1){} };
      D.dbg.coverResizes++;
      D.coverFlips.push({ target: 'fxsCover', dx: round(dx), dy: round(dy), sx: round(sx), sy: round(sy), mode: 'on', t: Math.round(performance.now()) });
      if (D.coverFlips.length > 30) D.coverFlips.shift();
    }catch(e){}
  }
  function bindFsCoverHooks(){
    ensureFsCoverWrap();
    var cov = qs('#fxStage .fxs-cover');
    var stage = $('fxStage');
    if (!cov && !stage) return;
    if (cov && !cov.__bm16FlipObs){
      cov.__bm16FlipObs = true;
      cov.__bm16LastRect = covLocalRect(cov);
      try{ new MutationObserver(function(){ scheduleFsCoverFlip(); }).observe(cov, { attributes: true, attributeFilter: ['style', 'class'] }); }catch(e){}
    }
    if (stage && !stage.__bm16FlipObs){
      stage.__bm16FlipObs = true;
      try{ new MutationObserver(function(){ scheduleFsCoverFlip(); }).observe(stage, { attributes: true, attributeFilter: ['class'] }); }catch(e){}
    }
  }

  function attachAllCovers(){
    for (var i = 0; i < COVER_IMGS.length; i++){
      var el = $(COVER_IMGS[i]);
      if (el) attachCover(el);
    }
  }

  /* ==========================================================================
     2. 统一播放栏组件
     ========================================================================== */
  var IGNORE_IDS = { btnPlMgrM: 1 };
  var EXTRA_DEFS = {
    fxsDockMixerBtn: { prio: 86, order: 7, role: 'mixer' },
    fxsDockEpBtn: { prio: 88, order: 8, role: 'episode' },
    /* W20 自动音量：属于后加的可选按钮，空间不够时优先收纳进「更多」，不能挤掉 K 歌原有 10 键（尤其独立窗 kv14Pop） */
    avKtvBtn: { prio: 99, order: 99, role: 'autovol' },
    /* W48 控制台开关：常驻播放栏最右端角落（order 120 在「更多 ⋯」99 之后；prio 90 仅空间极紧时先于歌单让位收纳） */
    bmConsoleToggle: { prio: 90, order: 120, role: 'console' }
  };
  var HOME_LEFT_IDS = ['pbCoverPlBtn', 'pb-meta', 'bm14PbPair'];
  var FS_LEFT_IDS = ['fxsNowCover', 'fxs-now-txt'];

  function decorateInfo(sc){
    if (!sc || !sc.left) return;
    var kids = [];
    if (sc.key === 'home'){
      var c = $('pbCoverPlBtn'); if (c) kids.push(c);
      var m = qs('.pb-meta', sc.left); if (m) kids.push(m);
      var p = $('bm14PbPair'); if (p) kids.push(p);
    } else if (sc.key === 'fs'){
      var i = $('fxsNowCover'); if (i) kids.push(i);
      var t = qs('.fxs-now-txt', sc.left); if (t) kids.push(t);
    }
    kids.forEach(function(el){
      if (!el.classList.contains('bm16-item')) el.classList.add('bm16-item');
      if (!el.classList.contains('bm16-info')) el.classList.add('bm16-info');
      if (!el.hasAttribute('data-bm16-item')) el.setAttribute('data-bm16-item', '');
      el.__bm16Item = true;
      try{
        var v = isVisible(el);
        el.__bm16VisKey = (v ? 1 : 0) + '|' + (v ? Math.round(el.getBoundingClientRect().width * 10) / 10 : 0);
      }catch(e){}
      observeItemAttrs(sc, el);
    });
    if (sc.key === 'home'){
      var meta = qs('.pb-meta', sc.left), pair = $('bm14PbPair');
      if (meta && pair && pair.parentNode !== sc.left) sc.left.appendChild(pair);
    }
  }

  function makeMore(sc){
    if (sc.moreBtn && sc.moreBtn.isConnected && sc.morePanel) return;
    /* 自愈重挂时复用页面上已有的「更多」按钮/面板，避免同 ID 双份或事件重复绑定 */
    var oldBtn = $('bm16MoreBtn-' + sc.key), oldPanel = $('bm16More-' + sc.key);
    if (oldBtn && oldBtn.isConnected && oldPanel && oldPanel.isConnected
        && oldPanel.querySelector('[data-bm16-more-list="overflow"]')){
      sc.moreBtn = oldBtn; sc.morePanel = oldPanel;
      sc.moreSlot = oldPanel.querySelector('[data-bm16-more-list="overflow"]');
      sc.proxySlot = oldPanel.querySelector('[data-bm16-more-list="proxy"]');
      return;
    }
    try{ if (oldBtn && oldBtn.parentNode) oldBtn.parentNode.removeChild(oldBtn); }catch(e0){}
    try{ if (oldPanel && oldPanel.parentNode) oldPanel.parentNode.removeChild(oldPanel); }catch(e1){}
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'bm16MoreBtn-' + sc.key;
    btn.className = 'bm16-item bm16-more-btn';
    btn.setAttribute('data-bm16-item', '');
    btn.setAttribute('data-bm16-id', '__more');
    btn.setAttribute('data-bm16-role', 'more');
    btn.setAttribute('aria-haspopup', 'true');
    btn.setAttribute('aria-expanded', 'false');
    btn.title = '更多操作';
    btn.textContent = '⋯';
    btn.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      toggleMore(sc.key);
    });
    var panel = document.createElement('div');
    panel.className = 'bm16-more-panel';
    panel.id = 'bm16More-' + sc.key;
    panel.setAttribute('data-bm16-more', sc.key);
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', '更多操作');
    panel.innerHTML = '<div class="bm16-more-title">更多</div>'
      + '<div class="bm16-more-list" data-bm16-more-list="overflow"></div>'
      + '<div class="bm16-more-sep" data-bm16-more-sep></div>'
      + '<div class="bm16-more-list" data-bm16-more-list="proxy"></div>';
    document.body.appendChild(panel);
    var slot = panel.querySelector('[data-bm16-more-list="overflow"]');
    var pslot = panel.querySelector('[data-bm16-more-list="proxy"]');
    var sep = panel.querySelector('[data-bm16-more-sep]');
    (sc.proxies || []).forEach(function(px){
      if (px.target && !$(px.target)) return;
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'bm16-proxy';
      b.setAttribute('data-bm16-proxy', px.id);
      b.title = px.title || px.label;
      b.innerHTML = '<span class="bm16-proxy-ico">' + (px.ico || '•') + '</span>'
        + '<span class="bm16-proxy-lb">' + px.label + '</span>'
        + (px.sub ? '<span class="bm16-proxy-sub">' + px.sub + '</span>' : '');
      b.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        closeAllMore();
        if (px.action && typeof px.action === 'function'){ try{ px.action(); }catch(err){} return; }
        var t = px.target ? $(px.target) : null;
        if (t){ try{ t.click(); }catch(err2){} }
      });
      pslot.appendChild(b);
    });
    if (sep && !pslot.children.length) sep.classList.add('hidden');
    sc.moreBtn = btn;
    sc.morePanel = panel;
    sc.moreSlot = slot;
    sc.proxySlot = pslot;
  }

  function makeItem(sc, def){
    var el = def.el;
    if (!el) return null;
    var item = {
      id: def.id, el: el, zone: def.zone, zoneName: def.zoneName, key: sc.key,
      order: def.order == null ? 50 : def.order,
      prio: def.prio == null ? 60 : def.prio,
      lock: !!def.lock, role: def.role || '', isMoreBtn: !!def.isMoreBtn,
      w: 0, inMore: false, forceMore: false, extHidden: false, rect: null, active: true
    };
    el.classList.add('bm16-item');
    el.setAttribute('data-bm16-item', '');
    if (!el.getAttribute('data-bm16-id')) el.setAttribute('data-bm16-id', item.id);
    if (item.role) el.setAttribute('data-bm16-role', item.role);
    if (!item.isMoreBtn){
      el.style.setProperty('order', String(item.order), 'important');
    }
    el.__bm16Item = true;
    sc.items.push(item);
    return item;
  }

  function buildScene(key){
    var host = null, row = null, left = null, centerWrap = null, center = null, right = null, prog = null;
    if (key === 'home'){
      host = qs('footer.playerbar'); if (!host) return null;
      left = qs('.pb-left', host); centerWrap = qs('.pb-center', host);
      center = qs('.pb-controls', host); right = qs('.pb-right', host); prog = qs('.pb-progress', host);
      if (!left || !centerWrap || !center || !right || !prog) return null;
      row = null;
      for (var i = 0; i < host.children.length; i++){ if (host.children[i].classList && host.children[i].classList.contains('bm16-row')){ row = host.children[i]; break; } }
      if (!row){ row = document.createElement('div'); row.className = 'bm16-row'; row.setAttribute('data-bm16-row', ''); host.appendChild(row); }
      if (left.parentNode !== row) row.appendChild(left);
      if (centerWrap.parentNode !== row) row.appendChild(centerWrap);
      if (right.parentNode !== row) row.appendChild(right);
      if (center.parentNode !== centerWrap) centerWrap.appendChild(center);
      if (prog.parentNode !== host) host.appendChild(prog);
      if (left.nextElementSibling !== centerWrap || centerWrap.nextElementSibling !== right){
        row.appendChild(left); row.appendChild(centerWrap); row.appendChild(right);
      }
      if (prog.previousElementSibling !== row) host.appendChild(prog);
    } else if (key === 'fs'){
      host = $('fxsDock'); if (!host) return null;
      row = qs('.fxs-dock-main', host); left = qs('.fxs-now', host);
      center = qs('.fxs-transport', host); right = qs('.fxs-tools', host); prog = qs('.fxs-progress', host);
      if (!row || !left || !center || !right || !prog) return null;
      if (left.parentNode !== row) row.appendChild(left);
      if (center.parentNode !== row) row.appendChild(center);
      if (right.parentNode !== row) row.appendChild(right);
    } else if (key === 'ktv'){
      host = $('kv14Dock'); if (!host) return null;
      row = qs('.kv14-row', host); left = qs('.kv14-left', host);
      center = qs('.kv14-center', host); right = qs('.kv14-right', host); prog = $('kv14Prog');
      if (!row || !left || !center || !right || !prog) return null;
      if (left.parentNode !== row) row.appendChild(left);
      if (center.parentNode !== row) row.appendChild(center);
      if (right.parentNode !== row) row.appendChild(right);
    } else {
      return null;
    }
    var sc = {
      key: key, host: host, row: row, left: left, centerWrap: centerWrap || null,
      center: center, right: right, prog: prog,
      items: [], mounted: false, moreBtn: null, morePanel: null, moreSlot: null, proxySlot: null,
      timer: 0, _moving: false, _ro: null, metaMin: key === 'home' ? 118 : 118,
      leftMin: null, lastResult: null, metaMin: 96
    };
    /* 结构标记（组件相同性判定） */
    host.classList.add('bm16-bar');
    host.setAttribute('data-bm16-root', '');
    host.setAttribute('data-bm16-scene', key);
    host.setAttribute('data-bm16-version', VERSION);
    row.classList.add('bm16-row');
    row.setAttribute('data-bm16-row', '');
    left.setAttribute('data-bm16-zone', 'left'); left.classList.add('bm16-zone', 'bm16-zone-left');
    center.setAttribute('data-bm16-zone', 'center'); center.classList.add('bm16-zone', 'bm16-zone-center', 'bm16-items');
    right.setAttribute('data-bm16-zone', 'right'); right.classList.add('bm16-zone', 'bm16-zone-right', 'bm16-items');
    prog.setAttribute('data-bm16-zone', 'progress'); prog.classList.add('bm16-zone-prog');
    if (centerWrap){ centerWrap.classList.add('bm16-center-wrap'); centerWrap.setAttribute('data-bm16-center-wrap', ''); }

    if (key === 'home'){
      [
        { id: 'btnShuffle', zone: center, zoneName: 'center', order: 1, prio: 70, role: 'shuffle' },
        { id: 'btnRepeat', zone: center, zoneName: 'center', order: 2, prio: 72, role: 'repeat' },
        { id: 'btnSeekBack', zone: center, zoneName: 'center', order: 3, prio: 50, role: 'seekback' },
        { id: 'btnPrev', zone: center, zoneName: 'center', order: 4, prio: 0, lock: true, role: 'prev' },
        { id: 'btnPlay', zone: center, zoneName: 'center', order: 5, prio: 0, lock: true, role: 'play' },
        { id: 'btnNext', zone: center, zoneName: 'center', order: 6, prio: 0, lock: true, role: 'next' },
        { id: 'btnSeekFwd', zone: center, zoneName: 'center', order: 7, prio: 52, role: 'seekfwd' },
        { id: 'pbRateMod', zone: center, zoneName: 'center', order: 8, prio: 78, role: 'rate' },
        { id: 'btnBarLyric', zone: center, zoneName: 'center', order: 9, prio: 74, role: 'lyric' },
        { id: 'btnPlMgr', zone: right, zoneName: 'right', order: 1, prio: 86, role: 'queue' },
        { id: 'btnDlPb', zone: right, zoneName: 'right', order: 2, prio: 92, role: 'download' },
        { id: 'btnComments', zone: right, zoneName: 'right', order: 3, prio: 95, role: 'comments' },
        { id: 'btnMute', zone: right, zoneName: 'right', order: 4, prio: 84, role: 'mute' },
        { id: 'vol', zone: right, zoneName: 'right', order: 5, prio: 83, role: 'volume' }
      ].forEach(function(def){ def.el = $(def.id); makeItem(sc, def); });
      sc.proxies = [
        { id: 'fs', target: 'btnBigFxStage', label: '全屏屏保', sub: '封面 + 律动 + 歌词', ico: '⛶', title: '打开全屏屏保舞台' },
        { id: 'ktv', target: 'btnKtv', label: 'K 歌', sub: 'MV + 消音伴奏 + 大字歌词', ico: '♪', title: '打开 K 歌界面' },
        { id: 'mv', target: 'btnMv', label: 'MV 画面', sub: '视频画面小窗', ico: '▶', title: '打开 / 关闭 MV 画面' }
      ];
      sc.leftMin = function(s, gap){
        var cover = $('pbCoverPlBtn'); var cw = (cover && isVisible(cover)) ? (rectOf(cover).w || 54) : 0;
        var pair = $('bm14PbPair'); var pw = (pair && isVisible(pair)) ? (rectOf(pair).w || 0) : 0;
        return cw + (cw ? gap : 0) + (s.metaMin || 96) + (pw ? gap + pw : 0);
      };
    } else if (key === 'fs'){
      [
        { id: 'fxsShuffle', zone: center, zoneName: 'center', order: 1, prio: 70, role: 'shuffle' },
        { id: 'fxsPrev', zone: center, zoneName: 'center', order: 2, prio: 0, lock: true, role: 'prev' },
        { id: 'fxsPlay', zone: center, zoneName: 'center', order: 3, prio: 0, lock: true, role: 'play' },
        { id: 'fxsNext', zone: center, zoneName: 'center', order: 4, prio: 0, lock: true, role: 'next' },
        { id: 'fxsRepeat', zone: center, zoneName: 'center', order: 5, prio: 72, role: 'repeat' },
        { id: 'fxsMute', zone: right, zoneName: 'right', order: 1, prio: 58, role: 'mute' },
        { id: 'fxsVol', zone: right, zoneName: 'right', order: 2, prio: 60, role: 'volume' },
        { id: 'fxsLyrBtn', zone: right, zoneName: 'right', order: 3, prio: 70, role: 'lyric' },
        { id: 'fxsSearchBtn', zone: right, zoneName: 'right', order: 4, prio: 76, role: 'search' },
        { id: 'fxsQueueBtn', zone: right, zoneName: 'right', order: 5, prio: 74, role: 'queue' },
        { id: 'fxsVisualSrcBtn', zone: right, zoneName: 'right', order: 6, prio: 80, role: 'visualsrc' },
        { id: 'fxsDockMixerBtn', zone: right, zoneName: 'right', order: 7, prio: 86, role: 'mixer' },
        { id: 'fxsDockEpBtn', zone: right, zoneName: 'right', order: 8, prio: 88, role: 'episode' }
      ].forEach(function(def){ def.el = $(def.id); makeItem(sc, def); });
      sc.proxies = [
        { id: 'lyrtools', target: 'btnStageLyrToolsBtn', label: '歌词设置', sub: '字号 / 颜色 / 位置 / 动效', ico: 'Aa', title: '打开歌词外观调节' },
        { id: 'art', target: 'bmW15eArtBtn', label: '画面与外观', sub: '背景 / 外圈 / 封面样式', ico: '◈', title: '打开全屏画面与外观面板' },
        { id: 'phon', target: 'btnStagePhon', label: '注音开关', sub: '罗马音 / 拼音注音', ico: '拼', title: '开关注音' },
        { id: 'exit', target: 'btnFxStageExit', label: '退出全屏', sub: 'Esc', ico: '⏏', title: '退出全屏舞台' }
      ];
      sc.leftMin = function(s, gap){
        var img = $('fxsNowCover'); var iw = (img && isVisible(img)) ? (rectOf(img).w || 42) : 0;
        return iw + (iw ? gap : 0) + (s.metaMin || 96);
      };
    } else {
      [
        { id: 'kv14Restart', zone: left, zoneName: 'left', order: 1, prio: 70, role: 'restart' },
        { id: 'kv14Skip', zone: left, zoneName: 'left', order: 2, prio: 72, role: 'skip' },
        { id: 'kv14Lyric', zone: left, zoneName: 'left', order: 3, prio: 68, role: 'lyric' },
        { id: 'kv14Cover', zone: left, zoneName: 'left', order: 4, prio: 76, role: 'cover' },
        { id: 'kv14SheetBtn', zone: left, zoneName: 'left', order: 5, prio: 74, role: 'settings' },
        { id: 'kv14Prev', zone: center, zoneName: 'center', order: 1, prio: 0, lock: true, role: 'prev' },
        { id: 'kv14Play', zone: center, zoneName: 'center', order: 2, prio: 0, lock: true, role: 'play' },
        { id: 'kv14Next', zone: center, zoneName: 'center', order: 3, prio: 0, lock: true, role: 'next' },
        { id: 'kv14Mixer', zone: right, zoneName: 'right', order: 1, prio: 82, role: 'mixer' },
        { id: 'kv14Qual', zone: right, zoneName: 'right', order: 2, prio: 84, role: 'quality' },
        { id: 'kv14List', zone: right, zoneName: 'right', order: 3, prio: 80, role: 'queue' },
        { id: 'kv14Ep', zone: right, zoneName: 'right', order: 4, prio: 88, role: 'episode' },
        { id: 'kv14Pop', zone: right, zoneName: 'right', order: 5, prio: 90, role: 'popout' }
      ].forEach(function(def){ def.el = $(def.id); makeItem(sc, def); });
      sc.proxies = [
        { id: 'vocal', target: 'btnKtvVocal', label: '原唱 / 伴奏', sub: '切换原唱或消音伴奏', ico: '♪', title: '切换原唱 / 伴奏' },
        { id: 'exit', target: 'btnKtvExit', label: '退出 K 歌', sub: '回到主界面', ico: '⏏', title: '退出 K 歌并切回原唱' }
      ];
      sc.leftMin = function(s, gap){
        var n = 0, sum = 0;
        s.items.forEach(function(it){
          if (it.zoneName !== 'left' || it.inMore) return;
          if (!it.el || it.el.parentNode !== it.zone || !isVisible(it.el)) return;
          var w = rectOf(it.el).w;
          if (w > 0.5){ n++; sum += w; }
        });
        return n ? sum + gap * (n - 1) : 0;
      };
    }
    /* 首页中栏：左右不可见平衡占位（让主播放键严格落在窗口正中；不参与视觉/交互/测试计数） */
    if (key === 'home'){
      if (!$('bm16BalHome')){
        var bal = document.createElement('span');
        bal.id = 'bm16BalHome'; bal.className = 'bm16-bal'; bal.setAttribute('aria-hidden', 'true');
        bal.style.cssText = 'visibility:hidden;pointer-events:none;height:1px;width:0;';
        bal.style.setProperty('order', '0', 'important');
        bal.style.setProperty('flex', 'none', 'important');
        center.insertBefore(bal, center.firstChild);
        sc.bal = bal;
      } else { sc.bal = $('bm16BalHome'); }
      if (!$('bm16BalHomeR')){
        var balR = document.createElement('span');
        balR.id = 'bm16BalHomeR'; balR.className = 'bm16-bal'; balR.setAttribute('aria-hidden', 'true');
        balR.style.cssText = 'visibility:hidden;pointer-events:none;height:1px;width:0;';
        balR.style.setProperty('order', '100', 'important');
        balR.style.setProperty('flex', 'none', 'important');
        center.appendChild(balR);
        sc.balR = balR;
      } else { sc.balR = $('bm16BalHomeR'); }
    }
    /* 先建「更多」按钮/面板（需要场景代理项已就绪），再纳入组件统一排序与布局 */
    makeMore(sc);
    var mbtn = makeItem(sc, { id: '__more', el: sc.moreBtn, zone: right, zoneName: 'right', order: 99, prio: 0, lock: true, role: 'more', isMoreBtn: true });
    mbtn.isMoreBtn = true;
    sc.moreBtn.style.setProperty('order', '99', 'important');
    if (sc.moreBtn.parentNode !== right) right.appendChild(sc.moreBtn);

    decorateInfo(sc);
    sc.items.forEach(function(it){
      /* 自愈重挂：之前被收纳进旧「更多」面板的按钮先归位到各自 zone，再统一重新量宽/重排 */
      try{
        if (it.el && it.zone && it.el.parentNode !== it.zone && it.el.parentNode
            && it.el.parentNode.classList && it.el.parentNode.closest
            && it.el.parentNode.closest('.bm16-more-panel')){
          it.zone.appendChild(it.el);
          it.el.classList.remove('bm16-in-more');
        }
      }catch(e0){}
      if (it.el && it.el.parentNode === it.zone && isVisible(it.el)){
        var r = rectOf(it.el);
        if (r && r.w > 0.5){ it.w = r.w; it.rect = r; }
      }
    });
    sc.firstLayout = true;
    D.scenes[key] = sc;
    sc.mounted = true;

    /* 容器观察：新增/移除子节点 + 外部显隐变化 → 重新布局（FLIP） */
    bindContainerObserver(sc, center);
    bindContainerObserver(sc, right);
    bindContainerObserver(sc, left);
    /* 尺寸观察：窗口/卡片/窗口缩放 → 重新布局（防抖，一次性定时器，无常驻 rAF） */
    if (typeof ResizeObserver !== 'undefined'){
      try{
        sc._ro = new ResizeObserver(function(){
          /* 尺寸变化当帧立即重排（在浏览器绘制前完成，避免缩放/拖窗瞬间露出旧布局造成重叠）；
             再留一次防抖兜底，等字体/过渡等异步收敛 */
          if (!sc._inLayout && !(sc._lastLayoutAt && (Date.now() - sc._lastLayoutAt) < 80)){
            sc._inLayout = true;
            try{ layout(key); }catch(e){ err('ro:' + key, e); }
            finally{ sc._inLayout = false; }
          }
          scheduleLayout(key, 60);
        });
        /* 只观察外部尺寸源（宿主/整行）；栏内按钮增减导致的 center/right/left 尺寸变化由
           MutationObserver(subtree) 负责。否则在 RO 回调里同步重排会改变被观察的栏尺寸，
           触发 "ResizeObserver loop completed with undelivered notifications" 警告 */
        sc._ro.observe(host);
        sc._ro.observe(row);
      }catch(e){}
    }
    scheduleLayout(key, 0);
    return sc;
  }

  function bindContainerObserver(sc, zoneEl){
    if (!zoneEl || zoneEl.__bm16Obs) return;
    zoneEl.__bm16Obs = true;
    try{
      var mo = new MutationObserver(function(muts){
        if (sc._moving) return;
        var need = false;
        for (var i = 0; i < muts.length; i++){
          var m = muts[i];
          if (m.type === 'childList'){ need = true; break; }
          if (m.type === 'attributes'){
            var el = m.target;
            if (el && el.__bm16Item){
              var vis = isVisible(el);
              var key = (vis ? 1 : 0) + '|' + (vis ? Math.round(el.getBoundingClientRect().width * 10) / 10 : 0);
              if (key !== el.__bm16VisKey){ el.__bm16VisKey = key; need = true; break; }
            }
          }
        }
        if (need) scheduleLayout(sc.key, 46);
      });
      mo.observe(zoneEl, { childList: true, attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
      zoneEl.__bm16Mo = mo;
    }catch(e){}
  }
  /* 只盯「栏内按钮自身」的显隐/宽度变化（不看整棵子树：内部图标/文字/角标频繁变动会刷屏重排） */
  function observeItemAttrs(sc, el){
    if (!el || !el.__bm16Item || el.__bm16AttrObs) return;
    try{
      el.__bm16AttrObs = true;
      var mo = new MutationObserver(function(){
        if (sc._moving) return;
        var vis = isVisible(el);
        var k = (vis ? 1 : 0) + '|' + (vis ? Math.round(el.getBoundingClientRect().width * 10) / 10 : 0);
        if (k !== el.__bm16VisKey){ el.__bm16VisKey = k; scheduleLayout(sc.key, 46); }
      });
      mo.observe(el, { attributes: true, attributeFilter: ['style', 'class', 'hidden'] });
      el.__bm16AttrMo = mo;
    }catch(e){}
  }

  function scheduleLayout(key, delay){
    var sc = D.scenes[key];
    if (!sc) return;
    if (sc.timer) clearTimeout(sc.timer);
    sc.timer = setTimeout(function(){
      sc.timer = 0;
      if (sc._inLayout){ scheduleLayout(key, 30); return; }
      sc._inLayout = true;
      try{ layout(key); }catch(e){ err('layout:' + key, e); }
      finally{ sc._inLayout = false; }
    }, Math.max(0, delay == null ? 40 : delay));
  }

  /* 把运行期被其它脚本追加进容器的新按钮纳入组件（如全屏底栏的 调音/分P） */
  function adoptNewItems(sc){
    var containers = [sc.center, sc.right];
    if (sc.key === 'ktv') containers.push(sc.left);
    var added = false;
    containers.forEach(function(box){
      if (!box) return;
      var kids = Array.prototype.slice.call(box.children);
      kids.forEach(function(el, idx){
        if (!el || el.nodeType !== 1) return;
        if (el.__bm16Item) return;
        if (el.id && IGNORE_IDS[el.id]) return;
        if (el === sc.moreBtn) return;
        if (el.tagName !== 'BUTTON' && el.tagName !== 'INPUT' && el.tagName !== 'SELECT' && el.tagName !== 'DIV') return;
        var def = EXTRA_DEFS[el.id] || {};
        var item = {
          id: el.id || ('auto_' + sc.key + '_' + (++D._autoSeq || (D._autoSeq = 1))),
          el: el, zone: box, zoneName: box === sc.center ? 'center' : (box === sc.right ? 'right' : 'left'),
          order: def.order != null ? def.order : (50 + idx),
          prio: def.prio != null ? def.prio : 85,
          lock: false, role: def.role || '', isMoreBtn: false,
          w: 0, inMore: false, forceMore: false, extHidden: false, rect: null, active: true
        };
        el.classList.add('bm16-item');
        el.setAttribute('data-bm16-item', '');
        if (!el.getAttribute('data-bm16-id')) el.setAttribute('data-bm16-id', item.id);
        if (item.role) el.setAttribute('data-bm16-role', item.role);
        el.style.setProperty('order', String(item.order), 'important');
        if (!EXTRA_DEFS[el.id]) el.classList.add('bm16-adopted');
        el.__bm16Item = true;
        sc.items.push(item);
        observeItemAttrs(sc, el);
        added = true;
      });
    });
    return added;
  }

  function readBox(el){
    if (!el) return null;
    var cs = getComputedStyle(el);
    return {
      padL: parseFloat(cs.paddingLeft) || 0, padR: parseFloat(cs.paddingRight) || 0,
      gap: parseFloat(cs.columnGap) || (parseFloat(cs.gap) || 0)
    };
  }

  function layout(key){
    var sc = D.scenes[key];
    if (!sc || !sc.mounted || !sc.host) return null;
    if (!isVisible(sc.host)) return { key: key, skipped: 'hidden' };
    var host = sc.host;
    var zScale = zoomOf(host) || 1;
    var W = host.getBoundingClientRect().width / zScale;
    if (!(W > 2)) return { key: key, skipped: 'zero' };
    adoptNewItems(sc);
    decorateInfo(sc);
    D.dbg.layouts++;
    sc._lastLayoutAt = Date.now();

    var hostBox = readBox(host), rowBox = readBox(sc.row), cBox = readBox(sc.center), gBox = readBox(sc.right);
    var gap = cBox.gap || gBox.gap || 10;
    var colGap = rowBox.gap || 14;
    var padX = hostBox.padL + hostBox.padR;
    var prevBal = ((sc.bal && sc.bal.style.width) ? (parseFloat(sc.bal.style.width) || 0) : 0) + ((sc.balR && sc.balR.style.width) ? (parseFloat(sc.balR.style.width) || 0) : 0);

    /* 1) 量取当前仍在栏内的项宽度；已收纳进「更多」的用缓存宽度 */
    sc.items.forEach(function(it){
      var el = it.el;
      if (!el || !el.isConnected){ it.w = 0; it.active = false; it.gone = true; return; }
      it.active = true; it.gone = false;
      if (it.isMoreBtn){
        if (isVisible(el)){ var rm0 = rectOf(el); if (rm0 && rm0.w > 0.5){ it.w = rm0.w; it.rect = { x: rm0.x, y: rm0.y, w: rm0.w, h: rm0.h }; } }
        return;
      }
      if (it.inMore){ if (!(it.w > 0)) it.w = it.lastW || 0; return; }
      if (it.el.parentNode !== it.zone){ return; }
      var vis = isVisible(el);
      it.extHidden = !vis;
      if (vis){ var r = rectOf(el); if (r && r.w > 0.5){ it.w = r.w; it.lastW = r.w; } }
    });

    /* 记录改动前的位置（供 FLIP 平滑让位）：优先用上次布局收敛后的缓存目标位置 it.rect ——
       外部脚本直接改 display/class 时浏览器已立即回流，实时 rect 已是新位置，只有缓存 rect 才是真正的「旧位置」 */
    var oldRects = {}, oldInMore = {};
    sc.items.forEach(function(it){
      oldInMore[it.id] = it.inMore;
      if (it.el && !it.inMore && !it.isMoreBtn && it.el.parentNode === it.zone && isVisible(it.el)){
        if (it.rect && it.rect.w > 0.5){ oldRects[it.id] = it.rect; }
        else { var rr = rectOf(it.el); oldRects[it.id] = rr ? { x: rr.x, y: rr.y, w: rr.w, h: rr.h } : null; }
      }
    });

    /* 2) 计算逻辑可见集合与溢出优先级 */
    var shown = {}, overflowed = {};
    sc.items.forEach(function(it){
      if (it.isMoreBtn){ shown[it.id] = true; return; }
      if (it.gone){ shown[it.id] = false; return; }
      if (it.forceMore){ shown[it.id] = false; return; }
      if (!it.inMore){ shown[it.id] = !it.extHidden && it.w > 0; }
      else { shown[it.id] = it.w > 0; }
    });
    function homeBalWidths(){
      if (sc.key !== 'home' || !sc.bal || !sc.balR) return { l: 0, r: 0 };
      var cis = sc.items.filter(function(it){ return it.zoneName === 'center' && !it.isMoreBtn; }).sort(function(a, b){ return a.order - b.order; });
      var seenPlay = false, lc = 0, ls = 0, rc = 0, rs = 0;
      cis.forEach(function(it){
        if (!shown[it.id]) return;
        if (it.role === 'play'){ seenPlay = true; return; }
        if (!seenPlay){ lc++; ls += it.w; } else { rc++; rs += it.w; }
      });
      if (!seenPlay) return { l: 0, r: 0 };
      /* 两个占位各占一个 flex gap：L0 = 左侧项 + 项间/到播放键间隙 + 左占位 gap；R0 同理 */
      var L0 = ls + gap * lc + gap;
      var R0 = rs + gap * rc + gap;
      var diff = R0 - L0;
      return { l: diff > 0 ? diff : 0, r: diff < 0 ? -diff : 0 };
    }
    function computeNeeds(){
      var cn = 0, cs = 0, rn = 0, rs = 0;
      sc.items.forEach(function(it){
        if (!shown[it.id]) return;
        if (it.zoneName === 'center'){ cn++; cs += it.w; }
        else if (it.zoneName === 'right'){ rn++; rs += it.w; }
      });
      var bal = homeBalWidths();
      if (sc.bal) sc.bal.style.setProperty('width', (bal.l > 0 ? bal.l : 0) + 'px', 'important');
      if (sc.balR) sc.balR.style.setProperty('width', (bal.r > 0 ? bal.r : 0) + 'px', 'important');
      var hasBal = (sc.key === 'home' && sc.bal && sc.balR) ? 1 : 0;
      var centerNeed = cn ? cs + gap * (cn - 1) + (hasBal ? (bal.l + bal.r + gap * 2) : 0) : 0;
      var rightNeed = rn ? rs + gap * (rn - 1) : 0;
      var leftNeed = sc.leftMin ? sc.leftMin(sc, gap) : 0;
      return { left: leftNeed, center: centerNeed, right: rightNeed, bal: bal.l + bal.r, balL: bal.l, balR: bal.r };
    }
    function fits(n){
      var availEach = (W - padX - 2 * colGap - n.center) / 2;
      if (availEach < 0) return false;
      return Math.max(n.left, n.right) <= availEach + 0.75;
    }
    var cands = sc.items.filter(function(it){
      if (!shown[it.id] || it.lock || it.isMoreBtn) return false;
      if (it.w <= 0) return false;
      return true;
    }).sort(function(a, b){ return (b.prio - a.prio) || (b.order - a.order); });
    var guard = 0;
    var needs = computeNeeds();
    while (!fits(needs) && cands.length && guard++ < 60){
      var c = cands.shift();
      shown[c.id] = false;
      overflowed[c.id] = true;
      needs = computeNeeds();
    }
    /* 3) 目标：谁该进「更多」 */
    function desiredInMore(it){
      if (it.isMoreBtn || it.lock || it.gone) return false;   /* 已被外部脚本移除：不复活、不搬移 */
      if (it.forceMore) return true;
      if (!it.inMore && it.extHidden) return false;   /* 外部隐藏：留在原容器不动 */
      return !shown[it.id];
    }
    var changes = [];
    sc.items.forEach(function(it){
      if (it.isMoreBtn || !it.el || it.gone) return;
      var want = desiredInMore(it);
      if (want !== it.inMore) changes.push({ it: it, want: want });
    });

    var firstLayout = !!sc.firstLayout;
    sc.firstLayout = false;
    if (changes.length){
      D.dbg.changedLayouts++;
      sc._moving = true;
      try{
        changes.forEach(function(ch){
          var it = ch.it, el = it.el;
          if (ch.want){
            if (el.parentNode !== sc.moreSlot) sc.moreSlot.appendChild(el);
            it.inMore = true;
            el.classList.add('bm16-in-more');
          } else {
            if (el.parentNode !== it.zone) it.zone.appendChild(el);
            it.inMore = false;
            el.classList.remove('bm16-in-more');
          }
        });
      } catch(e0){ err('move', e0); }
      /* MutationObserver 回调在微任务里执行：异步再复位，避免把本组件自己的搬移当成外部变化 */
      setTimeout(function(){ sc._moving = false; }, 0);
    }

    /* 3.5) 实测兜底：上面是按「量到的宽度 + 令牌」预算的，若仍有外部样式/缩放/字体加载等
       导致真实渲染后右栏向左溢出压住中栏，就按优先级继续收纳，直到三栏之间真正留出列间距（零重叠） */
    function realNoOverlap(){
      if (!sc.left || !sc.right) return true;
      var zz = zoomOf(sc.center || sc.right) || 1;
      var lr = sc.left.getBoundingClientRect(), rr = sc.right.getBoundingClientRect();
      if (!(lr.width > 1) || !(rr.width > 1)) return true;
      /* 左栏被 stretch 到 1fr 轨道，实测宽度就是左右每侧真实可用列宽；
         右栏 justify-self:end + width:auto：内容超宽时盒子比列宽还宽，向左溢出压住中栏 → 判定为重叠 */
      var colW = lr.width / zz, rightW = rr.width / zz;
      return rightW <= colW + 0.75;
    }
    var guard2 = 0;
    while (!realNoOverlap() && guard2++ < 8){
      var rest = sc.items.filter(function(it){
        if (!shown[it.id] || it.lock || it.isMoreBtn || it.forceMore || it.gone) return false;
        if (it.zoneName !== 'right' && it.zoneName !== 'center' && !(sc.key === 'ktv' && it.zoneName === 'left')) return false;
        return true;
      }).sort(function(a, b){ return (b.prio - a.prio) || (b.order - a.order); });
      if (!rest.length) break;
      var drop = rest[0];
      shown[drop.id] = false;
      overflowed[drop.id] = true;
      if (drop.el && sc.moreSlot && drop.el.parentNode !== sc.moreSlot){
        sc._moving = true;
        try{
          sc.moreSlot.appendChild(drop.el);
          drop.inMore = true;
          drop.el.classList.add('bm16-in-more');
          changes.push({ it: drop, want: true });
        }catch(e1){ err('guardMove', e1); }
        setTimeout(function(){ sc._moving = false; }, 0);
      }
      needs = computeNeeds();
    }

    /* 4) 刷新目标位置 + 动画：离场残影 / 所有位移项的 FLIP 平滑让位 / 入场淡入 */
    var spec = firstLayout ? { mode: 'off', dur: 0, ease: 'linear', ghost: false } : fxSpec();
    var movedAny = false;
    sc.items.forEach(function(it){
      var el = it.el;
      if (!el || !el.isConnected){ it.rect = null; return; }
      if (it.isMoreBtn){
        if (it.el.parentNode === it.zone && isVisible(el)) it.rect = rectOf(el);
        return;
      }
      if (it.inMore){
        if (!oldInMore[it.id] && oldRects[it.id] && spec.mode === 'on' && oldRects[it.id].w > 4 && oldRects[it.id].h > 4){
          makeLeaveGhost(el, oldRects[it.id], spec);
          D.dbg.leaves++;
        }
        it.rect = null;
        return;
      }
      if (el.parentNode === it.zone && isVisible(el)){
        var nr = rectOf(el);
        var or = oldRects[it.id];
        it.rect = nr;
        if (oldInMore[it.id]){
          if (spec.mode !== 'off'){ animateEnter(el, spec); D.dbg.enters++; }
        } else if (or){
          if (animateShift(el, or, nr, spec)) movedAny = true;
        }
      } else {
        it.rect = null;
      }
    });
    var balDelta = Math.abs((needs.bal || 0) - prevBal);
    if ((movedAny || balDelta > 0.4) && !changes.length) D.dbg.changedLayouts++;

    var overflowIds = sc.items.filter(function(it){ return it.inMore; }).map(function(it){ return it.id; });
    var result = {
      key: key, W: round(W), gap: round(gap), colGap: round(colGap), padX: round(padX),
      needs: { left: round(needs.left), center: round(needs.center), right: round(needs.right), bal: round(needs.bal || 0) },
      overflow: overflowIds, changed: changes.length > 0 || movedAny || balDelta > 0.4,
      overflowedNow: Object.keys(overflowed)
    };
    sc.lastResult = result;
    if (sc.moreBtn){
      var n = overflowIds.length;
      sc.moreBtn.setAttribute('data-bm16-overflow-count', String(n));
      sc.moreBtn.title = n ? ('更多操作（' + n + ' 项已收纳）') : '更多操作';
    }
    if (D.openMore === key) positionMore(sc);
    return result;
  }

  function animateShift(el, old, now, spec){
    var dx = old.x - now.x, dy = old.y - now.y;
    if (Math.abs(dx) < 0.4 && Math.abs(dy) < 0.4) return false;
    if (spec.mode === 'off') return false;
    if (spec.mode === 'reduced'){
      try{ el.animate([{ opacity: 0.45 }, { opacity: 1 }], { duration: Math.min(130, spec.dur || 130), easing: 'ease' }); D.dbg.flips++; return true; }catch(e){ return false; }
    }
    try{
      el.animate([{ translate: dx.toFixed(1) + 'px ' + dy.toFixed(1) + 'px' }, { translate: '0px 0px' }],
        { duration: spec.dur, easing: spec.ease });
      D.dbg.flips++;
      return true;
    }catch(e){ return false; }
  }
  function animateEnter(el, spec){
    if (spec.mode === 'reduced'){
      try{ el.animate([{ opacity: 0 }, { opacity: 1 }], { duration: Math.min(130, spec.dur || 130), easing: 'ease' }); }catch(e){}
      return;
    }
    try{
      el.animate([{ opacity: 0, scale: '0.9' }, { opacity: 1, scale: '1' }], { duration: spec.dur, easing: spec.ease });
    }catch(e){}
  }
  function makeLeaveGhost(el, rect, spec){
    if (!el || spec.mode !== 'on') return;
    try{
      var g = el.cloneNode(true);
      g.removeAttribute('id');
      qsa('[id]', g).forEach(function(n){ n.removeAttribute('id'); });
      g.setAttribute('aria-hidden', 'true');
      g.classList.add('bm16-leave-ghost');
      g.style.cssText += ';position:fixed !important;left:' + rect.x + 'px !important;top:' + rect.y + 'px !important;'
        + 'width:' + rect.w + 'px !important;height:' + rect.h + 'px !important;margin:0 !important;box-sizing:border-box !important;'
        + 'pointer-events:none !important;z-index:2147481500 !important;opacity:1 !important;transform:none !important;translate:none !important;scale:1 !important;';
      document.body.appendChild(g);
      var rm = function(){ try{ if (g.parentNode) g.parentNode.removeChild(g); }catch(e){} };
      var a = g.animate([{ opacity: 1, scale: '1' }, { opacity: 0, scale: '0.92' }], { duration: Math.max(160, spec.dur - 40), easing: spec.ease, fill: 'forwards' });
      a.onfinish = rm; a.oncancel = rm;
      setTimeout(rm, spec.dur + 420);
    }catch(e){}
  }

  /* ---------------- 更多菜单开合 ---------------- */
  function closeAllMore(){
    var k = D.openMore; D.openMore = '';
    if (k){
      var sc = D.scenes[k];
      if (sc && sc.morePanel){ sc.morePanel.classList.remove('open'); if (sc.moreBtn) sc.moreBtn.setAttribute('aria-expanded', 'false'); }
    }
    for (var key in D.scenes){
      var s = D.scenes[key];
      if (s && s.morePanel && s.morePanel.classList.contains('open')){
        s.morePanel.classList.remove('open');
        if (s.moreBtn) s.moreBtn.setAttribute('aria-expanded', 'false');
      }
    }
  }
  function positionMore(sc){
    if (!sc || !sc.moreBtn || !sc.morePanel) return;
    var z = zoomOf(sc.moreBtn) || 1;
    var r = sc.moreBtn.getBoundingClientRect();
    var p = sc.morePanel;
    /* 面板挂在 body（带整体缩放）里：坐标统一用 CSS 像素 = 视觉像素 / z */
    var pr = p.getBoundingClientRect();
    var vw = (window.innerWidth || 1920) / z, vh = (window.innerHeight || 1080) / z;
    /* 注意：不要临时切换 .open 类（会打断打开状态）；opacity/visibility 不影响尺寸 */
    var pw = (pr.width ? pr.width / z : p.offsetWidth) || 220, ph = (pr.height ? pr.height / z : p.offsetHeight) || 200;
    var left = clamp(r.right / z - pw, 8, Math.max(8, vw - pw - 8));
    var bottom = vh - r.top / z + 10;
    p.style.left = left + 'px'; p.style.right = 'auto';
    p.style.bottom = bottom + 'px'; p.style.top = 'auto';
    if (vh - bottom - ph < 8){
      p.style.bottom = 'auto';
      p.style.top = clamp(r.bottom / z + 10, 8, Math.max(8, vh - ph - 8)) + 'px';
    }
  }
  function openMore(key){
    var sc = D.scenes[key];
    if (!sc || !sc.morePanel || !sc.moreBtn) return false;
    closeAllMore();
    positionMore(sc);
    sc.morePanel.classList.add('open');
    sc.moreBtn.setAttribute('aria-expanded', 'true');
    D.openMore = key;
    return true;
  }
  function toggleMore(key){
    var sc = D.scenes[key];
    if (!sc || !sc.morePanel) return;
    if (sc.morePanel.classList.contains('open')){ closeAllMore(); return; }
    openMore(key);
  }

  /* ==========================================================================
     3. 启动 + 对外 API
     ========================================================================== */
  function tryMountKtv(){
    if (D.scenes.ktv && D.scenes.ktv.mounted) return true;
    if (!$('kv14Dock')) return false;
    try{ buildScene('ktv'); return true; }catch(e){ err('mount:ktv', e); return false; }
  }
  function ensureKtvWatcher(){
    var tries = 0;
    (function poll(){
      if (tryMountKtv()) return;
      if (tries++ > 80) return;
      setTimeout(poll, 300);
    })();
  }

  function syncMotionAttr(){
    var b = document.body; if (!b) return;
    var spec = fxSpec();
    if (b.getAttribute('data-bm16-motion') !== spec.mode) b.setAttribute('data-bm16-motion', spec.mode);
  }

  function boot(){
    if (D.booted) return;
    D.booted = true;
    try{ if (document.documentElement.id !== 'bm16root') document.documentElement.id = 'bm16root'; }catch(e){}
    try{ if (document.body && document.body.id !== 'bm16body') document.body.id = 'bm16body'; }catch(e){}
    ['home', 'fs', 'ktv'].forEach(function(k){
      if (k === 'ktv'){ tryMountKtv(); return; }
      try{
        if (D.scenes[k] && D.scenes[k].mounted) return;
        var sc = buildScene(k);
        if (sc) scheduleLayout(k, 30);
      }catch(e){ err('mount:' + k, e); }
    });
    ensureKtvWatcher();
    attachAllCovers();
    watchUkCover();
    watchKtvBody();
    ensureFsCoverWrap();
    bindFsCoverHooks();
    syncMotionAttr();
    try{
      new MutationObserver(function(){ syncMotionAttr(); }).observe(document.body, { attributes: true, attributeFilter: ['class'] });
    }catch(e){}
    /* 若页面启动后重建封面/窗口，再补挂一次（低频一次性定时器，无常驻 rAF） */
    setTimeout(function(){
      attachAllCovers();
      ensureUkCoverWrap();
      tryMountKtv();
      watchKtvBody();
    }, 1200);
    setTimeout(function(){
      attachAllCovers();
      ensureUkCoverWrap();
      tryMountKtv();
      watchKtvBody();
      Object.keys(D.scenes).forEach(function(k){ scheduleLayout(k, 0); });
    }, 2800);
    /* 自愈巡检（低频 1.2s，仅读几个 rect，无 rAF）：
       ① 页面整体缩放比例(body.style.zoom)/窗口比例变化若没触发 ResizeObserver，也能按实测宽度补排一次；
       ② 其它脚本重建底栏 DOM / 清了 bm16 标记/根 ID 时，自动补挂统一播放栏，避免退回旧布局重叠。 */
    if (!D._healTimer){
      D._healTimer = setInterval(function(){
        try{
          if (document.documentElement.id !== 'bm16root') document.documentElement.id = 'bm16root';
          if (document.body && document.body.id !== 'bm16body') document.body.id = 'bm16body';
          ['home', 'fs', 'ktv'].forEach(function(k){
            var hostSel = k === 'home' ? 'footer.playerbar' : (k === 'fs' ? '#fxsDock' : '#kv14Dock');
            var host = qs(hostSel);
            if (!host) return;
            var sc = D.scenes[k];
            var broken = !sc || !sc.mounted || sc.host !== host || !host.classList.contains('bm16-bar')
              || !host.querySelector('.bm16-row') || !host.querySelector('[data-bm16-zone="center"]')
              || !host.querySelector('[data-bm16-zone="right"]') || !host.querySelector('[data-bm16-zone="left"]');
            if (broken){
              if (sc){
                try{ if (sc._ro) sc._ro.disconnect(); }catch(e0){}
                if (sc.timer){ clearTimeout(sc.timer); sc.timer = 0; }
              }
              delete D.scenes[k];
              try{ var nsc = buildScene(k); if (nsc) scheduleLayout(k, 0); }catch(e1){ err('heal:' + k, e1); }
              return;
            }
            if (!isVisible(host)) return;
            var z = zoomOf(host) || 1;
            var curW = host.getBoundingClientRect().width / z;
            var lastW = sc.lastResult && sc.lastResult.W;
            if (lastW != null && Math.abs(curW - lastW) > 0.6){
              if (!sc._inLayout){
                sc._inLayout = true;
                try{ layout(k); }catch(e3){ err('heal-layout:' + k, e3); }
                finally{ sc._inLayout = false; }
              }
              scheduleLayout(k, 50);
            }
          });
        }catch(e2){}
      }, 1200);
    }
    api.ready = true;
  }

  /* 文档级关闭「更多」 */
  document.addEventListener('pointerdown', function(e){
    if (!D.openMore) return;
    var t = e.target;
    if (t && t.closest && (t.closest('.bm16-more-panel') || t.closest('.bm16-more-btn'))) return;
    closeAllMore();
  }, true);
  document.addEventListener('keydown', function(e){
    if (!D.openMore) return;
    if (e.key === 'Escape' || e.key === 'Esc'){ closeAllMore(); }
  }, true);
  window.addEventListener('resize', function(){
    if (D.openMore){ var sc = D.scenes[D.openMore]; if (sc) positionMore(sc); }
    Object.keys(D.scenes).forEach(function(k){
      var s = D.scenes[k];
      if (s && s.mounted && s.host && isVisible(s.host) && !s._inLayout){
        s._inLayout = true;
        try{ layout(k); }catch(e){ err('rs:' + k, e); }
        finally{ s._inLayout = false; }
      }
      scheduleLayout(k, 80);
    });
  });

  var api = {
    version: VERSION,
    ready: false,
    _scenes: D.scenes,
    _dbg: D,
    /* 挂载 / 复用同一个组件：window.__bmPlaybar.mount(host, {scene:'home'|'fs'|'ktv'}) */
    mount: function(host, opts){
      opts = opts || {};
      var key = opts.scene || (typeof host === 'string' ? host : '');
      if (key && (key === 'home' || key === 'fs' || key === 'ktv')){
        if (D.scenes[key] && D.scenes[key].mounted) return D.scenes[key];
        if (key === 'ktv'){ tryMountKtv(); return D.scenes.ktv || null; }
        return buildScene(key);
      }
      if (host && host.getAttribute){
        var existing = host.getAttribute('data-bm16-scene');
        if (existing && D.scenes[existing]) return D.scenes[existing];
      }
      return null;
    },
    getScene: function(key){ return D.scenes[key] || null; },
    layout: function(key){
      var keys = key ? [key] : Object.keys(D.scenes);
      var out = {};
      keys.forEach(function(k){ try{ out[k] = layout(k); }catch(e){ out[k] = { error: String(e) }; } });
      return key ? out[key] : out;
    },
    refresh: function(key){ return api.layout(key); },
    setItemVisible: function(key, id, visible){
      var sc = D.scenes[key]; if (!sc) return null;
      var it = null;
      for (var i = 0; i < sc.items.length; i++){ if (sc.items[i].id === id){ it = sc.items[i]; break; } }
      if (!it) return null;
      it.forceMore = !visible;
      var r = layout(key);
      return { ok: true, id: id, visible: !!visible, inMore: it.inMore, overflow: r ? r.overflow : [] };
    },
    setSubset: function(key, ids){
      var sc = D.scenes[key]; if (!sc) return null;
      ids = Array.isArray(ids) ? ids : [];
      sc.items.forEach(function(it){
        if (it.isMoreBtn || it.lock) return;
        it.forceMore = ids.indexOf(it.id) < 0;
      });
      var r = layout(key);
      return { ok: true, overflow: r ? r.overflow : [] };
    },
    isOverflowed: function(key, id){
      var sc = D.scenes[key]; if (!sc) return false;
      for (var i = 0; i < sc.items.length; i++){ if (sc.items[i].id === id) return !!sc.items[i].inMore; }
      return false;
    },
    openMore: openMore,
    closeMore: closeAllMore,
    getState: function(){
      var out = {};
      Object.keys(D.scenes).forEach(function(k){
        var sc = D.scenes[k]; if (!sc) return;
        out[k] = {
          mounted: !!sc.mounted,
          W: sc.lastResult ? sc.lastResult.W : round(sc.host.getBoundingClientRect().width),
          gap: sc.lastResult ? sc.lastResult.gap : 0,
          colGap: sc.lastResult ? sc.lastResult.colGap : 0,
          overflow: sc.lastResult ? sc.lastResult.overflow : sc.items.filter(function(it){ return it.inMore; }).map(function(it){ return it.id; }),
          needs: sc.lastResult ? sc.lastResult.needs : null,
          items: sc.items.filter(function(it){ return !it.isMoreBtn; }).map(function(it){
            return { id: it.id, role: it.role, zone: it.zoneName, lock: !!it.lock, prio: it.prio, inMore: !!it.inMore, forceMore: !!it.forceMore, visible: !!(it.el && it.el.parentNode === it.zone && isVisible(it.el)), w: round(it.w) };
          }),
          moreOpen: !!(sc.morePanel && sc.morePanel.classList.contains('open'))
        };
      });
      return out;
    },
    debug: function(){
      return {
        version: VERSION, ready: !!api.ready, errors: D.errors.slice(),
        dbg: JSON.parse(JSON.stringify(D.dbg)),
        motion: fxSpec(),
        openMore: D.openMore,
        coverLast: D.coverLast,
        coverFlips: D.coverFlips.slice(-12),
        scenes: Object.keys(D.scenes)
      };
    },
    /* 封面动画子 API */
    cover: {
      fxSpec: fxSpec,
      attach: function(){ attachAllCovers(); ensureUkCoverWrap(); return true; },
      state: function(){
        var out = {};
        COVER_IMGS.forEach(function(id){
          var el = $(id);
          if (!el) return;
          out[id] = {
            src: String(el.getAttribute('src') || '').slice(-60),
            complete: !!el.complete, naturalW: el.naturalWidth || 0,
            w: el.offsetWidth, h: el.offsetHeight,
            opacity: getComputedStyle(el).opacity,
            anims: (el.getAnimations ? el.getAnimations().length : 0),
            ghost: !!(el.__bm16Ghost || (el.parentElement && el.parentElement.querySelector && el.parentElement.querySelector('.bm16-cover-ghost')))
          };
        });
        return { imgs: out, last: D.coverLast, flips: D.coverFlips.slice(-8), dbg: { swaps: D.dbg.coverSwaps, animIn: D.dbg.coverAnimIn, ghosts: D.dbg.coverGhosts, resizes: D.dbg.coverResizes }, motion: fxSpec() };
      },
      debug: function(){ return { last: D.coverLast, flips: D.coverFlips.slice(-12), dbg: JSON.parse(JSON.stringify(D.dbg)), motion: fxSpec() }; }
    }
  };
  window.__bmPlaybar = api;
  window.__bmPlaybarCover = api.cover;

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
  /* 兜底：无论 DOMContentLoaded 顺序如何都至少执行一次 */
  setTimeout(function(){ try{ if (!D.booted) boot(); }catch(e){ err('boot', e); } }, 0);
})();
