
(function(){
  'use strict';
  if (window.__bmW22LyricUI) return;

  var VERSION = 'w22-1';
  var DBG = { animStubbed: 0, playDeduped: 0, flushes: 0, lastSrc: '' };
  var SYNCING = false;

  function $(s, r){ try{ return (r || document).querySelector(s); }catch(e){ return null; } }
  function $$(s, r){ try{ return Array.prototype.slice.call((r || document).querySelectorAll(s)); }catch(e){ return []; } }
  function lsGet(k, d){ try{ var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); }catch(e){ return d; } }
  function lsSet(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }
  function bridge(){ try{ return window.__bmLyrBridge || null; }catch(e){ return null; } }
  function toast(m, ms){ try{ if (window.__bmMain && window.__bmMain.toast){ window.__bmMain.toast(m, ms || 2200); return; } }catch(e){} }
  function hex(v, d){ return /^#[0-9a-fA-F]{6}$/.test(String(v || '')) ? String(v) : d; }
  function setV(el, k, v){ try{ if (el && el.style.getPropertyValue(k) !== v) el.style.setProperty(k, v); }catch(e){} }

  /* ============================================================
     A) 换句稳定：让 W19 统一引擎成为唯一换句动效来源
     ============================================================ */
  function W19(){ try{ return window.__bmW19LyricAnim || null; }catch(e){ return null; } }
  var LYRIC_TARGET_IDS = { fxStageCur:1, fxStageNextBlk:1, fxStageBase:1, fxStageFill:1, fxStageInner:1, fxStageNext:1, fxStageTitle:1, ktvBase:1, ktvNext:1, ktvFill:1, ktvInner:1 };
  function isLyricTarget(el){
    try{
      if (!el || el.nodeType !== 1) return false;
      if (el.getAttribute && el.getAttribute('data-bm-stage-fx')) return false;   /* 真实特效临时节点放行 */
      if (el.id && LYRIC_TARGET_IDS[el.id]) return true;
      if (el.classList){
        if (el.classList.contains('ll-wrap') || el.classList.contains('lyric-line')){
          if (el.closest && el.closest('#lyricList')) return true;
        }
        if ((el.classList.contains('ktv-cur') || el.classList.contains('ktv-next')) && el.closest && el.closest('#ktvLayer')) return true;
      }
      return false;
    }catch(e){ return false; }
  }
  function stubAnim(){
    var p = Promise.resolve();
    return { playState:'finished', currentTime:0, startTime:0, pending:false, __w22Stub:true,
      cancel:function(){}, finish:function(){}, pause:function(){}, play:function(){}, commitStyles:function(){},
      effect:null, timeline:null, onfinish:null, ready:p, finished:p };
  }
  if (W19()){
    try{
      var curAnimate = Element.prototype.animate;
      if (typeof curAnimate === 'function' && !curAnimate.__w22Sk){
        var w22Animate = function(kf, opt){
          try{ if (isLyricTarget(this)){ DBG.animStubbed++; return stubAnim(); } }catch(e){}
          return curAnimate.apply(this, arguments);
        };
        w22Animate.__w22Sk = true;
        Element.prototype.animate = w22Animate;
      }
    }catch(e){}
    try{
      var w19Play = window.__bmPlayUniAnim;
      if (typeof w19Play === 'function' && !w19Play.__w22Dedupe){
        var dedupePlay = function(el, mode){
          try{
            if (el && el.nodeType === 1){
              var la = el.__bmLA;
              if (la){
                var age = 0;
                try{ age = (typeof la.startTime === 'number') ? (performance.now() - la.startTime) : 0; }catch(e2){ age = 0; }
                if (age >= 0 && age < 900){ DBG.playDeduped++; return la; }
              }
              var at = el.__w22PlayAt;
              if (at && performance.now() - at < 700){ DBG.playDeduped++; return null; }
              var r = w19Play.apply(this, arguments);
              try{ el.__w22PlayAt = performance.now(); }catch(e3){}
              return r;
            }
          }catch(e){}
          return w19Play.apply(this, arguments);
        };
        dedupePlay.__w22Dedupe = true;
        window.__bmPlayUniAnim = dedupePlay;
      }
    }catch(e){}
  }

  /* ============================================================
     C-0) 兼容节点 #lbColor（原外观面板 #pickLyricColor 处理器会写它，节点已被删 → 抛错导致改色不生效）
     ============================================================ */
  function ensureLbColor(){
    try{
      if (!document.getElementById('lbColor')){
        var i = document.createElement('input');
        i.type = 'text'; i.id = 'lbColor'; i.value = '#63e2ff';
        i.setAttribute('aria-hidden', 'true');
        i.style.cssText = 'position:fixed;left:-9999px;top:-9999px;width:1px;height:1px;opacity:0;pointer-events:none';
        (document.body || document.documentElement).appendChild(i);
      }
      var lb = document.getElementById('lbColor');
      var pc = document.getElementById('pickLyricColor');
      if (lb && pc && !lb.__w22Sync){
        lb.__w22Sync = true;
        pc.addEventListener('input', function(){ try{ lb.value = pc.value; }catch(e){} });
      }
    }catch(e){}
  }

  /* ============================================================
     C) 首页内描边层 .ll-istroke（补齐缺失层，随 --isw/--isc 生效）
     ============================================================ */
  function decorateRows(){
    try{
      var list = document.getElementById('lyricList'); if (!list) return;
      var rows = $$('.lyric-line', list);
      for (var i = 0; i < rows.length; i++){
        var row = rows[i];
        if (row.querySelector('.ll-istroke')) continue;
        var wrap = row.querySelector('.ll-wrap');
        var base = row.querySelector('.ll-b');
        if (!wrap || !base) continue;
        var txt = base.textContent || '';
        if (!txt) continue;
        var sp = document.createElement('span');
        sp.className = 'll-istroke';
        sp.setAttribute('aria-hidden', 'true');
        sp.textContent = txt;
        wrap.appendChild(sp);
      }
    }catch(e){}
  }
  var moRows = null;
  function watchRows(){
    try{
      var list = document.getElementById('lyricList');
      if (!list || typeof MutationObserver === 'undefined') return;
      if (moRows) { try{ moRows.disconnect(); }catch(e){} }
      var tm = 0;
      moRows = new MutationObserver(function(){
        if (tm) return;
        tm = setTimeout(function(){ tm = 0; decorateRows(); }, 40);
      });
      moRows.observe(list, { childList:true });
    }catch(e){}
  }

  /* ============================================================
     C) 内描边持久化（抵抗加载时 normalize 把 lyr_inner_sw 清零）
     ============================================================ */
  var IN_W = Number(lsGet('bm_w22_inner_sw', NaN));
  var IN_C = hex(lsGet('bm_w22_inner_sc', ''), '');
  if (!isFinite(IN_W)){
    var rawW = 0;
    try{ var b0 = bridge(); rawW = Number(b0 && b0.LS ? b0.LS.get('lyr_inner_sw', 0) : lsGet('bm_lyr_inner_sw', 0)) || 0; }catch(e){ rawW = 0; }
    IN_W = rawW;
  }
  if (!IN_C){
    try{ var b1 = bridge(); IN_C = hex(b1 && b1.LS ? b1.LS.get('lyr_inner_sc', '#000000') : lsGet('bm_lyr_inner_sc', '#000000'), '#000000'); }catch(e){ IN_C = '#000000'; }
  }
  if (IN_W < 0 || IN_W > 8 || !isFinite(IN_W)) IN_W = 0;
  function pushInnerVars(){
    try{
      var w = Math.max(0, Math.min(8, Number(IN_W) || 0));
      var c = hex(IN_C, '#000000');
      var root = document.documentElement.style;
      var on = w > 0.01;
      root.setProperty('--isw', (on ? w : 0) + 'px');
      root.setProperty('--isw-p', (on ? w * 0.45 : 0) + 'px');
      root.setProperty('--isc', on ? c : 'transparent');
      lsSet('bm_w22_inner_sw', w); lsSet('bm_w22_inner_sc', c);
      try{ var b = bridge(); if (b && b.LS){ b.LS.set('lyr_inner_sw', w); b.LS.set('lyr_inner_sc', c); } }catch(e){}
      var si = $('#fltInnerStroke'); if (si && document.activeElement !== si && Number(si.value) !== w) si.value = String(w);
      var sv = $('#fltInnerStrokeV'); if (sv && !sv.querySelector('input')) sv.textContent = (Math.round(w * 10) / 10) + 'px';
      var sc = $('#fltInnerStrokeColor'); if (sc && document.activeElement !== sc && String(sc.value).toLowerCase() !== c.toLowerCase()) sc.value = c;
    }catch(e){}
  }

  /* ============================================================
     C) 统一作用域：首页/全屏/KTV/KTV2/背景大歌词 共用同一份外观
     ============================================================ */
  var HOME_SW_CAP = 6;     /* 首页外描边上限（随滑块连续响应，不再卡在 3.2px） */
  /* W60：用户手动选色（设置→外观 #pickLyricColor / 字体面板 #bm25-lyric-color-proxy 代理）
     是歌词底色的最高优先级。此前 applyHomeVars / applyKtvMirror 无条件拿 fx.baseColor
     回写 --lyr-color 与 K 歌内联 color，500ms 巡检一次就把手动选的色冲掉 → 表现为“改歌词颜色没反应”。 */
  function userLyricColor(){
    var v = '';
    try{
      var b = bridge();
      v = (b && b.LS && b.LS.get) ? (b.LS.get('lyric_color', '') || '') : '';
      if (!/^#[0-9a-fA-F]{6}$/.test(String(v))) v = lsGet('lyric_color', '') || '';
    }catch(e){ v = ''; }
    return /^#[0-9a-fA-F]{6}$/.test(String(v)) ? String(v) : '';
  }
  function applyHomeVars(){
    try{
      var box = document.getElementById('lyricBox'); if (!box) return;
      var b = bridge(); var c = (b && b.fx) || {};
      var stroke = Math.max(0, Number(c.stroke) || 0);
      var sc = hex(c.strokeColor, '#0a1020');
      var pick = userLyricColor();
      var base = pick || hex(c.baseColor, '#ffffff');
      var accent = hex(c.accent, '#5ef2ff');
      var next = hex(c.nextColor, '#d4def2');
      var homeSw = Math.round(Math.min(HOME_SW_CAP, stroke * 0.5) * 10) / 10;
      setV(box, '--uni-base', base);
      setV(box, '--uni-sc', sc);
      setV(box, '--uni-m-sw', homeSw + 'px');
      setV(box, '--uni-accent', accent);
      setV(box, '--uni-next', next);
      try{
        document.body.classList.add('lyric-color-custom');
        var au = pick ? '1' : '0';
        if (document.body.getAttribute('data-lyr-user-color') !== au) document.body.setAttribute('data-lyr-user-color', au);
        setV(document.body, '--lyr-color', base);
      }catch(e){}
      setV(box, '--lyr-color', base);
      var pc = document.getElementById('pickLyricColor');
      if (pc && document.activeElement !== pc && String(pc.value).toLowerCase() !== base.toLowerCase()) pc.value = base;
      var lb = document.getElementById('lbColor');
      if (lb) lb.value = base;
    }catch(e){}
  }
  /* __bmApplyUniLyricVars 每 500ms 巡检/各处刷新都会覆盖 --uni-m-sw，这里包一层在其后补写首页上限与配色 */
  try{
    if (typeof window.__bmApplyUniLyricVars === 'function' && !window.__bmApplyUniLyricVars.__w22Wrap){
      var origUniVars = window.__bmApplyUniLyricVars;
      var wrappedUniVars = function(){
        try{ origUniVars.apply(this, arguments); }catch(e){}
        try{ applyHomeVars(); }catch(e2){}
        try{ decorateRows(); }catch(e3){}
      };
      wrappedUniVars.__w22Wrap = true;
      window.__bmApplyUniLyricVars = wrappedUniVars;
    }
  }catch(e){}

  function setStrokeOn(el, stroke, col, k){
    if (!el) return;
    try{
      var w = Math.round(Math.max(0, Math.min(40, Number(stroke) || 0)) * (k == null ? 1 : k) * 100) / 100;
      el.style.setProperty('--lyr-sw', (w > 0.05 ? w : 0) + 'px');
      el.style.setProperty('--lyr-sc', col);
      el.style.setProperty('paint-order', 'stroke fill');
      el.style.setProperty('-webkit-text-stroke', w > 0.05 ? (w + 'px ' + col) : '0px transparent', 'important');
    }catch(e){}
  }
  /* K歌歌词外观镜像：让 K歌小窗（含 K歌歌单大屏同屏时的 #mvWin #ktvLayer）与首页/全屏同源同值 */
  function applyKtvMirror(){
    try{
      var b = bridge(); if (!b || !b.ktv) return;
      var c = b.ktv;
      var kt = document.getElementById('ktvLayer'); if (!kt) return;
      var col = hex(c.strokeColor, '#0a1020');
      var base = userLyricColor() || hex(c.baseColor, '#ffffff');   /* W60：K 歌小窗底字同样是内联 !important 写色，CSS 覆盖不到，这里做同源取值 */
      var next = hex(c.nextColor, '#d4def2');
      var fs = Math.max(10, Math.min(300, Math.round(Number(c.fs) || 44)));
      var nfs = Math.max(10, Math.min(300, Math.round(Number(c.nextFs) || Math.round(fs * 0.58))));
      try{
        if (c.custom === true){
          kt.style.setProperty('--ktv-fs', fs + 'px', 'important');
          kt.style.textAlign = c.align || 'center';
          kt.classList.toggle('ktv-custom-pos', Number(c.posV) > 0);
          kt.style.setProperty('--ktl-bottom', (Number(c.posV) || 0) + '%');
        }
        var op = Math.max(0.05, Math.min(1, (Number(c.opacity) || 100) / 100));
        if (!kt.classList.contains('off')) kt.style.opacity = String(op);
      }catch(e){}
      var kb = document.getElementById('ktvBase');
      if (kb){ try{ kb.__lyrBaseEl = 1; kb.style.setProperty('color', base, 'important'); setStrokeOn(kb, c.stroke, col, 1); }catch(e2){} }
      var kn = document.getElementById('ktvNext');
      if (kn){ try{ kn.__lyrBaseEl = 1; kn.style.setProperty('display', c.showNext === false ? 'none' : 'block', 'important'); kn.style.setProperty('font-size', nfs + 'px', 'important'); kn.style.setProperty('color', next, 'important'); setStrokeOn(kn, c.stroke, col, 0.5); }catch(e3){} }
      var kf = document.getElementById('ktvFill');
      if (kf){ try{ kf.style.setProperty('-webkit-text-stroke', '0px transparent', 'important'); }catch(e4){} }
    }catch(e){}
  }

  var F = ['fs','nextFs','titleFs','baseColor','accent','nextColor','stroke','strokeColor','align','posV','showNext','showTitle'];
  var lastFx = {}, lastKt = {};
  function snap(c, dst){
    var o = {};
    for (var i = 0; i < F.length; i++) o[F[i]] = c ? c[F[i]] : undefined;
    if (dst){ for (var k in o) dst[k] = o[k]; }
    return o;
  }
  function eqv(a, b){
    if (typeof a === 'number' || typeof b === 'number') return Math.abs((Number(a) || 0) - (Number(b) || 0)) < 0.0001;
    return a === b;
  }
  var flushTimer = 0;
  function queueFlush(){
    if (flushTimer) return;
    flushTimer = setTimeout(function(){ flushTimer = 0; try{ flushMirror(); }catch(e){} }, 0);
  }
  function flushMirror(){
    var b = bridge(); if (!b || !b.fx || !b.ktv) return;
    var fx = b.fx, kt = b.ktv, changed = false;
    for (var i = 0; i < F.length; i++){
      var k = F[i];
      var fCh = !eqv(fx[k], lastFx[k]);
      var kCh = !eqv(kt[k], lastKt[k]);
      if (fCh && !kCh){ if (!eqv(kt[k], fx[k])){ kt[k] = fx[k]; changed = true; } }
      else if (kCh && !fCh){ if (!eqv(fx[k], kt[k])){ fx[k] = kt[k]; changed = true; } }
      else if (fCh && kCh && !eqv(fx[k], kt[k])){
        /* 两侧同时改：以当前宿主所在的那份为准 */
        if (activeIsKtv()){ fx[k] = kt[k]; } else { kt[k] = fx[k]; }
        changed = true;
      }
    }
    snap(fx, lastFx); snap(kt, lastKt);
    if (changed){
      try{ if (fx.custom !== true) fx.custom = true; }catch(e){}
      try{ if (kt.custom !== true) kt.custom = true; }catch(e){}
      try{ if (b.LS){ b.LS.set('fx_lyr_cfg', fx); b.LS.set('ktv_lyr_style', kt); } }catch(e){}
      try{ if (b.applyStyle) b.applyStyle(false); }catch(e){}
      DBG.flushes++;
    }
    try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(e){}
    applyKtvMirror();
    applyHomeVars();
    syncOnUi();
  }
  function activeIsKtv(){
    try{
      var st = document.getElementById('fxStage');
      if (st && st.classList.contains('on')) return false;
      var w = document.getElementById('mvWin');
      if (!w || w.classList.contains('hidden') || w.classList.contains('ktv-detached-hide')) return false;
      var b = document.getElementById('btnMvKtv');
      if (b) return String(b.textContent || '').trim() === 'MV';
      return w.classList.contains('uk-active');
    }catch(e){ return false; }
  }
  function setBaseColor(v){
    v = hex(v, '#ffffff');
    var b = bridge(); if (!b || !b.fx || !b.ktv) return;
    b.fx.baseColor = v; b.fx.custom = true;
    b.ktv.baseColor = v; b.ktv.custom = true;
    lastFx.baseColor = v; lastKt.baseColor = v;
    /* W62：手动选纯白 #ffffff 也是合法手动色（原来被映射成空串=恢复主题色，选白色等于没改）。
       “恢复主题色”由 #btnResetLyricColor 的点击处理器（99290-99300）与基座处理器（18030-18031）随后显式写空串。 */
    try{ b.LS.set('lyric_color', v); }catch(e){}
    try{ b.LS.set('fx_lyr_cfg', b.fx); b.LS.set('ktv_lyr_style', b.ktv); }catch(e){}
    try{ if (b.applyStyle) b.applyStyle(false); }catch(e){}
    try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(e){}
    applyKtvMirror(); applyHomeVars();
    var pc = document.getElementById('pickLyricColor');
    if (pc && String(pc.value).toLowerCase() !== v.toLowerCase()) pc.value = v;
  }
  function setKtvOpacityUi(pct){
    var v = Math.max(10, Math.min(100, Math.round(Number(pct) || 100)));
    var el = document.getElementById('rngKtvOpacity');
    if (el && Number(el.value) !== v){
      el.value = String(v);
      try{ el.dispatchEvent(new Event('input', { bubbles:true })); }catch(e){}
    }
    var b = bridge(); if (b && b.ktv) b.ktv.opacity = v;
    var kt = document.getElementById('ktvLayer');
    if (kt && !kt.classList.contains('off')) kt.style.opacity = String(v / 100);
  }
  /* 控件事件：base 监听器先跑（元素级），这里在冒泡到 document 后补一次镜像（click 在面板里会被 stopPropagation，用捕获+延时兜） */
  var FLT_IDS = /^(flt(Fs|NextFs|TitleFs|Stroke|StrokeColor|Opacity|Pos|Align|BaseColor|Accent|NextColor|ShowNext|ShowTitle|Anim|FillMode|FillColor|InnerStroke|InnerStrokeColor|BeatStr|Reset|ToggleOn)|pickLyricColor|btnResetLyricColor|rngKtvOpacity|rngLyricScale|kv18LyrSize)$/;
  document.addEventListener('input', function(e){
    var t = e.target; if (!t || !t.id) return;
    var id = t.id;
    if (id === 'fltInnerStroke'){ IN_W = Math.max(0, Math.min(8, Number(t.value) || 0)); pushInnerVars(); return; }
    if (id === 'fltInnerStrokeColor'){ IN_C = hex(t.value, '#000000'); pushInnerVars(); return; }
    if (id === 'pickLyricColor'){ setBaseColor(t.value); return; }
    if (id === 'rngKtvOpacity'){ var v = Number(t.value) || 0; var b0 = bridge(); if (b0 && b0.fx && Math.abs((Number(b0.fx.opacity) || 100) - v) > 0.01){ b0.fx.opacity = v; lastFx.opacity = v; applyKtvMirror(); applyHomeVars(); } return; }
    if (id === 'fltOpacity'){ setKtvOpacityUi(Number(t.value) || 100); queueFlush(); return; }
    if (FLT_IDS.test(id)) queueFlush();
  }, false);
  document.addEventListener('change', function(e){
    var t = e.target; if (!t || !t.id) return;
    if (FLT_IDS.test(t.id)) queueFlush();
  }, false);
  /* #lookPop 在冒泡阶段 stopPropagation（player.html:17658），必须捕获才能收到恢复主题色点击 */
  document.addEventListener('click', function(e){
    var t = e.target; if (!t || !t.closest) return;
    var id = t.closest('button, [role="button"]');
    var bid = id && id.id ? id.id : '';
    if (bid === 'btnResetLyricColor'){
      setTimeout(function(){
        try{
          var b = bridge();
          var want = '#ffffff';
          if (b && b.fx && b.fx.baseColor !== want) setBaseColor(want);
          try{ if (b && b.LS){ b.LS.set('lyric_color', ''); } }catch(e){}
          toast('歌词颜色已恢复默认（首页/全屏/K歌 同步）', 1600);
        }catch(e){}
      }, 40);
      return;
    }
    if (bid === 'fltReset' || t.closest('[data-flt-pal]') || t.closest('[data-flt-pos]')){
      setTimeout(function(){ queueFlush(); }, 20);
      return;
    }
    if (bid === 'fltClose' || t.closest('#fltClose')){
      setTimeout(closeLyrPanelInKtv, 0);
    }
  }, true);

  /* ============================================================
     D) 歌词总开关（一处关/开 → 首页 + 全屏/KTV2/背景大歌词 + K歌小窗 + 独立窗口）
     ============================================================ */
  var LYR_ON = lsGet('bm_w22_lyr_on', null);
  if (typeof LYR_ON !== 'boolean') LYR_ON = true;
  var USER_TOGGLE_UNTIL = 0;

  /* 基座多处巡检（W14 patrol 350ms / W21 2s heal / W9Card syncLyricNative）会强行把首页歌词弹回显示，
     统一关时必须拦下这些“非用户主动”的恢复；用户自己点开关/恢复胶囊则放行。 */
  function guardHomeShow(){
    try{
      if (LYR_ON !== false) return;
      var origSet = window.__bmLyricSetShown;
      if (typeof origSet === 'function' && !origSet.__w22OffGuard){
        var gSet = function(v){
          if (v && LYR_ON === false && performance.now() > USER_TOGGLE_UNTIL) return;
          if (v) USER_TOGGLE_UNTIL = 0;   /* 一次性放行，随后巡检不得再借窗口弹回 */
          return origSet.apply(this, arguments);
        };
        gSet.__w22OffGuard = true;
        window.__bmLyricSetShown = gSet;
      }
      var b = bridge();
      if (b && typeof b.setLyricShownCore === 'function' && !b.setLyricShownCore.__w22OffGuard){
        var origCore = b.setLyricShownCore;
        var gCore = function(v){
          if (v && LYR_ON === false && performance.now() > USER_TOGGLE_UNTIL) return !!LYR_ON;
          if (v) USER_TOGGLE_UNTIL = 0;
          return origCore.apply(this, arguments);
        };
        gCore.__w22OffGuard = true;
        b.setLyricShownCore = gCore;
      }
      var w14 = window.__bmW14;
      if (w14 && typeof w14.normalizeLyricOff === 'function' && !w14.normalizeLyricOff.__w22OffGuard){
        var origNorm = w14.normalizeLyricOff;
        var gNorm = function(){
          if (LYR_ON === false) return false;
          return origNorm.apply(this, arguments);
        };
        gNorm.__w22OffGuard = true;
        w14.normalizeLyricOff = gNorm;
      }
    }catch(e){}
  }
  function watchHomeHidden(){
    try{
      var box = document.getElementById('lyricBox');
      if (!box || typeof MutationObserver === 'undefined' || box.__w22HideGuard) return;
      box.__w22HideGuard = true;
      new MutationObserver(function(){
        try{
          if (LYR_ON === false && !box.classList.contains('hidden')) box.classList.add('hidden');
        }catch(e){}
      }).observe(box, { attributes:true, attributeFilter:['class'] });
    }catch(e){}
  }

  function homeOn(){ try{ if (typeof window.__bmLyricGetShown === 'function') return !!window.__bmLyricGetShown(); }catch(e){} var bx = document.getElementById('lyricBox'); return !!bx && !bx.classList.contains('hidden'); }
  function ktvVisible(){
    var kt = document.getElementById('ktvLayer'); if (!kt) return true;
    if (kt.classList.contains('off')) return false;
    return true;
  }
  function ktvPrefOff(){
    try{ var b = document.getElementById('kv14Lyric'); return !!(b && !b.classList.contains('on') && !document.getElementById('ktvLayer').classList.contains('off')); }catch(e){ return false; }
  }
  function setKtvVisual(v){
    var kt = document.getElementById('ktvLayer'); if (!kt) return;
    var b = document.getElementById('kv14Lyric');
    var kb = document.getElementById('btnKtvLyric');
    var uk = document.getElementById('ukLyricBtn');
    var isOff = kt.classList.contains('off');
    if (v){
      if (isOff){
        if (b) b.click();            /* kv14Lyric：curOn=false → setLyricPref(true) → 点 btnKtvLyric 打开 + lyricPref='on' */
        else if (kb) kb.click(); else kt.classList.remove('off');
      } else if (b && !b.classList.contains('on')){
        b.click(); b.click();        /* 已显示但 W14-K lyricPref 仍为 off：点两次复位为 on（关闭→打开），保持显示 */
      }
      if (kt.style.display === 'none') kt.style.removeProperty('display');
      if (uk && !uk.classList.contains('on')) { try{ uk.click(); }catch(e){} }
      if (kt.style.display === 'none') kt.style.removeProperty('display');
      if (b) b.classList.add('on');
    } else {
      if (b){
        if (!isOff) b.click();       /* kv14Lyric：curOn=true → setLyricPref(false) → 点 btnKtvLyric 关闭 + lyricPref='off' */
        else { b.click(); b.click(); } /* kt 已 off：先 on 再 off，把 W14-K lyricPref 落到 off（否则 tick 里的 ensureLyricOn 会自动重开） */
      } else if (kb){
        if (!isOff) kb.click(); else kt.classList.add('off');
      } else kt.classList.add('off');
      if (uk && uk.classList.contains('on')) { try{ uk.click(); }catch(e){} }
      kt.classList.add('off');
      if (kt.style.display === 'none') kt.style.removeProperty('display');
      if (b) b.classList.remove('on');
    }
  }
  /* W15-E 手动锁：把「用户手动关/开歌词」写进它的 manual.lyric，阻止自动方案与 W21 守卫把歌词又弹回来（也同步 W21 userLyricOn） */
  function syncW15Manual(v){
    try{
      var w15 = window.__bmW15E;
      if (!w15 || typeof w15.setManual !== 'function') return;
      var cur = (typeof w15.manual === 'function') ? w15.manual() : null;
      var already = !!(cur && cur.lyric && cur.lyric.on && (!!cur.lyric.hide === !v));
      if (!already) w15.setManual('lyric', { hide: !v });
    }catch(e){}
  }
  function setAllLyrics(v, src){
    v = !!v;
    SYNCING = true;
    try{
      LYR_ON = v;
      lsSet('bm_w22_lyr_on', v);
      DBG.lastSrc = String(src || '');
      try{ guardHomeShow(); watchHomeHidden(); document.body.classList.toggle('w22-all-lyr-off', !v); }catch(e){}
      /* 1) 首页歌词框 */
      try{ if (typeof window.__bmLyricGetShown === 'function' && !!window.__bmLyricGetShown() !== v){ if (typeof window.__bmLyricSetShown === 'function') window.__bmLyricSetShown(v); } }catch(e){}
      /* 2) 全屏经典 / KTV2 / 背景大歌词（fxsLyrCfg.on） */
      var b = bridge();
      if (b && b.fx && ((b.fx.on !== false) !== v)){
        b.fx.on = v;
        try{ if (b.LS) b.LS.set('fx_lyr_cfg', b.fx); }catch(e){}
      }
      /* 3) K歌窗内（ktvLyricOn / uk 控制条 / W14-K lyricPref） */
      try{ setKtvVisual(v); }catch(e){}
      /* 3.5) W15-E 手动锁 + W21 自动方案守卫同步（否则自动显隐会在下一拍把歌词又弹回来） */
      try{ syncW15Manual(v); }catch(e){}
      /* 4) 应用到各宿主 */
      try{ var st = document.getElementById('fxStage'); if (st) st.classList.toggle('fxs-lyrics-off', !v); }catch(e){}
      try{ if (b && typeof b.applyStyle === 'function') b.applyStyle(false); }catch(e){}
      try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(e){}
      applyKtvMirror(); applyHomeVars();
      syncOnUi();
    }catch(e){
    } finally {
      setTimeout(function(){ SYNCING = false; }, 50);
    }
  }
  var TOGGLE_IDS = { btnLyric:1, btnLyricHide:1, btnBarLyric:1, fltToggleOn:1, fxsLyrBtn:1, btnKtvLyric:1, kv14Lyric:1, ukLyricBtn:1 };
  function adoptFromToggle(id){
    var on = LYR_ON;
    try{
      if (id === 'btnLyric' || id === 'btnLyricHide' || id === 'btnBarLyric') on = homeOn();
      else if (id === 'btnKtvLyric' || id === 'kv14Lyric') on = ktvVisible();
      else if (id === 'ukLyricBtn'){ var uk = document.getElementById('ukLyricBtn'); on = !!(uk && uk.classList.contains('on')); }
      else if (id === 'fltToggleOn'){ var b1 = document.getElementById('fltToggleOn'); on = !!(b1 && String(b1.textContent || '').indexOf('关闭') >= 0); }
      else if (id === 'fxsLyrBtn'){ var b2 = document.getElementById('fxsLyrBtn'); on = !!(b2 && String(b2.textContent || '').indexOf('关') < 0); }
    }catch(e){}
    if (on !== LYR_ON) setAllLyrics(on, 'toggle:' + id);
    else { try{ if (bridge() && bridge().applyStyle) bridge().applyStyle(false); }catch(e){} applyKtvMirror(); applyHomeVars(); syncOnUi(); }
  }
  var HOME_TOGGLE_IDS = { btnLyric:1, btnLyricHide:1, btnBarLyric:1 };
  document.addEventListener('click', function(e){
    if (SYNCING) return;
    var t = e.target && e.target.closest ? e.target.closest('button,[role="button"]') : null;
    if (!t || !t.id || !TOGGLE_IDS[t.id]) return;
    if (e.isTrusted && LYR_ON === false && HOME_TOGGLE_IDS[t.id]) USER_TOGGLE_UNTIL = performance.now() + 45;
    var id = t.id;
    setTimeout(function(){ if (!SYNCING) { try{ adoptFromToggle(id); }catch(e){} } }, 24);
  }, true);
  /* 恢复胶囊「🎵 歌词已收起 · 点击展开」也是用户显式开 */
  document.addEventListener('click', function(e){
    if (e.isTrusted && LYR_ON === false && e.target && e.target.closest && e.target.closest('#bmLyricRestorePill')) USER_TOGGLE_UNTIL = performance.now() + 45;
  }, true);
  /* 键盘 Y 切换（基座在捕获/冒泡各自处理）：记按下前状态，松开后按生效宿主对齐 */
  try{
    var keyPre = null;
    document.addEventListener('keydown', function(e){
      if (!e || (e.key !== 'y' && e.key !== 'Y')) return;
      var tg = e.target; if (tg && tg.tagName && /^(INPUT|TEXTAREA|SELECT)$/.test(tg.tagName)) return;
      if (keyPre === null) keyPre = LYR_ON;
    }, true);
    document.addEventListener('keyup', function(e){
      if (!e || (e.key !== 'y' && e.key !== 'Y')) return;
      if (keyPre === null) return;
      var pre = keyPre; keyPre = null;
      setTimeout(function(){
        if (SYNCING) return;
        var cur;
        try{
          if (activeIsKtv()) cur = ktvVisible();
          else if (document.getElementById('fxStage') && document.getElementById('fxStage').classList.contains('on')){ var b = bridge(); cur = !(b && b.fx && b.fx.on === false); }
          else cur = homeOn();
        }catch(err){ cur = pre; }
        if (cur !== LYR_ON) setAllLyrics(cur, 'key:Y');
      }, 40);
    }, false);
  }catch(e){}

  function syncOnUi(){
    try{
      var b = document.getElementById('w22KtvLyrBtn');
      if (b){ b.textContent = LYR_ON ? '歌词：开' : '歌词：关'; b.classList.toggle('on', LYR_ON); }
      var pb = document.getElementById('w22KtvLyrPanelBtn');
      if (pb){ var p = document.getElementById('fxsLyrTools'); var op = !!(p && p.classList.contains('open') && p.getAttribute('data-w22-inktv') === '1'); pb.textContent = op ? '收起歌词设置' : '🎨 歌词设置…'; pb.classList.toggle('on', op); }
      var fx = document.getElementById('fxStage'); if (fx) fx.classList.toggle('fxs-lyrics-off', !LYR_ON);
    }catch(e){}
  }

  /* ============================================================
     D) K歌小窗歌词控制入口（挂在 #kv14Sheet「画面与字幕」抽屉顶部）
     ============================================================ */
  function ensureKtvSheetUi(){
    try{
      var look = document.querySelector('#kv14Sheet .kv14-pane[data-kvpane="look"]');
      if (!look || document.getElementById('w22KtvLyrGrp')) return;
      var grp = document.createElement('div');
      grp.className = 'kv14-grp w22-ktv-lyr-grp'; grp.id = 'w22KtvLyrGrp';
      grp.innerHTML = '<b>歌词显示与完整设置（与首页/全屏/K歌歌单大屏/独立窗口同一份状态）</b>'
        + '<div class="kv14-line">'
        +   '<button type="button" class="kv14-b on" id="w22KtvLyrBtn" title="开关歌词：同时作用于首页主歌词、全屏舞台、K歌窗、独立窗口">歌词：开</button>'
        +   '<button type="button" class="kv14-b" id="w22KtvLyrPanelBtn" title="打开歌词调节面板（颜色/描边/字号/位置/动效，与首页/全屏同一份）">🎨 歌词设置…</button>'
        + '</div>'
        + '<div class="kv14-tip">在任意一处关闭歌词，首页/全屏/KTV/K歌小窗/独立窗口全部同步关闭；颜色与内外描边同理。</div>';
      var first = look.firstChild;
      if (first) look.insertBefore(grp, first); else look.appendChild(grp);
      var btn = document.getElementById('w22KtvLyrBtn');
      if (btn) btn.addEventListener('click', function(e){ e.stopPropagation(); setAllLyrics(!LYR_ON, 'ktvBtn'); });
      var pb = document.getElementById('w22KtvLyrPanelBtn');
      if (pb) pb.addEventListener('click', function(e){ e.stopPropagation(); toggleKtvLyrPanel(); });
      syncOnUi();
    }catch(e){}
  }
  function openLyrPanelInKtv(){
    try{
      var p = document.getElementById('fxsLyrTools'); if (!p) return false;
      var win = document.getElementById('mvWin'); if (!win) return false;
      if (p.parentNode !== win) win.appendChild(p);
      p.classList.add('open');
      p.setAttribute('data-w22-inktv', '1');
      var r = win.getBoundingClientRect(); var vw = window.innerWidth || 1280, vh = window.innerHeight || 720;
      // W47：面板铺满 K 歌窗口宽度（不再硬封顶 720 留白），两栏等宽；过窄自动单列
      var w = Math.max(320, Math.min(1600, vw - 12, Math.round((r.width || 560) - 12)));
      var h = Math.max(260, Math.min(600, Math.round((r.height || 370) - 52)));
      p.classList.toggle('flt-narrow', w < 660);
      var left = Math.max(6, Math.min(vw - w - 6, Math.round((r.left || 0) + ((r.width || 560) - w) / 2)));
      var top = Math.max(6, Math.min(vh - h - 6, Math.round((r.top || 0) + 40)));
      p.style.setProperty('position', 'fixed', 'important');
      p.style.setProperty('left', left + 'px', 'important');
      p.style.setProperty('top', top + 'px', 'important');
      p.style.setProperty('width', w + 'px', 'important');
      p.style.setProperty('max-height', h + 'px', 'important');
      p.style.setProperty('right', 'auto', 'important');
      p.style.setProperty('bottom', 'auto', 'important');
      p.style.setProperty('z-index', '2147483000', 'important');
      try{ var b = bridge(); if (b && b.applyStyle) b.applyStyle(false); }catch(e){}
      syncOnUi();
      return true;
    }catch(e){ return false; }
  }
  function closeLyrPanelInKtv(){
    try{
      var p = document.getElementById('fxsLyrTools'); if (!p) return;
      if (p.getAttribute('data-w22-inktv') === '1'){
        p.removeAttribute('data-w22-inktv');
        p.classList.remove('open'); p.classList.remove('flt-narrow');
        ['position','left','top','width','max-height','right','bottom','z-index'].forEach(function(k){ try{ p.style.removeProperty(k); }catch(e){} });
        /* 还回标准宿主（全屏开着回 #fxStage，否则回 #mvWin，让 hpSyncMount/后续逻辑继续管理） */
        try{
          var st = document.getElementById('fxStage');
          var host = (st && st.classList.contains('on')) ? st : (document.getElementById('mvWin') || st);
          if (host && p.parentNode !== host) host.appendChild(p);
        }catch(e){}
      } else if (!p.classList.contains('open')){
        ['position','left','top','width','max-height','right','bottom','z-index'].forEach(function(k){ try{ if (p.style.getPropertyValue(k)) p.style.removeProperty(k); }catch(e){} });
      }
    }catch(e){}
    syncOnUi();
  }
  function toggleKtvLyrPanel(){
    var p = document.getElementById('fxsLyrTools');
    if (p && p.classList.contains('open') && p.getAttribute('data-w22-inktv') === '1'){ closeLyrPanelInKtv(); }
    else { openLyrPanelInKtv(); }
  }
  var moPanel = null, moWin = null;
  function watchPanel(){
    try{
      if (typeof MutationObserver === 'undefined') return;
      var p = document.getElementById('fxsLyrTools');
      if (p && !moPanel){
        moPanel = new MutationObserver(function(){
          try{ if (!p.classList.contains('open') && p.getAttribute('data-w22-inktv') === '1') closeLyrPanelInKtv(); }catch(e){}
        });
        moPanel.observe(p, { attributes:true, attributeFilter:['class'] });
      }
      var win = document.getElementById('mvWin');
      if (win && !moWin){
        moWin = new MutationObserver(function(){
          try{ ensureKtvSheetUi(); }catch(e){}
        });
        moWin.observe(win, { childList:true, subtree:false });
      }
    }catch(e){}
  }

  /* ============================================================
     B) 歌词框：拖动位置 / 调宽高 / 复位 / 持久化
     ============================================================ */
  var POS = (function(){ var p = lsGet('bm_w22_lyr_pos', null); if (!p || typeof p !== 'object') return { x:0, y:0 }; var x = Number(p.x), y = Number(p.y); return { x: isFinite(x) ? x : 0, y: isFinite(y) ? y : 0 }; })();
  var SIZE = (function(){ var s = lsGet('bm_w22_lyr_size', null); if (!s || typeof s !== 'object') return null; var w = Number(s.w), h = Number(s.h); if (!(w >= 200) || !(h >= 120)) return null; return { w: w, h: h }; })();
  function savePos(){ lsSet('bm_w22_lyr_pos', POS); }
  function saveSize(){ if (SIZE) lsSet('bm_w22_lyr_size', SIZE); else lsSet('bm_w22_lyr_size', null); }
  function boxLayoutRect(box){
    /* 不受当前 translate 影响的布局矩形 */
    var r = box.getBoundingClientRect();
    return { left: r.left - POS.x, top: r.top - POS.y, width: r.width, height: r.height };
  }
  function clampPos(x, y){
    var box = document.getElementById('lyricBox'); if (!box) return { x:x, y:y };
    var r = box.getBoundingClientRect();
    var w = r.width || 360, h = r.height || 280;
    var lr = boxLayoutRect(box);
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 720;
    var keepX = Math.min(140, w * 0.5), keepY = Math.min(90, h * 0.5);
    var minX = keepX - (lr.left + w), maxX = vw - keepX - lr.left;
    var minY = keepY - (lr.top + h), maxY = vh - keepY - lr.top;
    if (minX > maxX){ minX = maxX = 0; }
    if (minY > maxY){ minY = maxY = 0; }
    return { x: Math.round(Math.max(minX, Math.min(maxX, x))), y: Math.round(Math.max(minY, Math.min(maxY, y))) };
  }
  function syncHandles(){
    /* 顶层 fixed 覆盖层跟随歌词框矩形；纯事件驱动，无长驻轮询定时器 */
    var box = document.getElementById('lyricBox');
    var host = document.getElementById('w22LyrHandles');
    var d = document.getElementById('w22LyrDrag');
    var rz = document.getElementById('w22LyrResize');
    if (!box || !host || !d || !rz) return;
    var hidden = document.body.classList.contains('w22-all-lyr-off') || box.classList.contains('hidden');
    var r = box.getBoundingClientRect();
    var vis = !hidden && r.width > 0 && r.height > 0 && getComputedStyle(box).display !== 'none';
    host.classList.toggle('w22-lyr-handles-off', !vis);
    if (!vis) return;
    d.style.left = Math.round(r.left + 6) + 'px';
    d.style.top = Math.round(r.top + 6) + 'px';
    rz.style.left = Math.round(r.right - 6 - 24) + 'px';
    rz.style.top = Math.round(r.bottom - 6 - 24) + 'px';
  }
  function applyPos(){
    var box = document.getElementById('lyricBox'); if (!box) return;
    if (POS.x || POS.y){
      box.style.setProperty('--w22-lbx', POS.x + 'px');
      box.style.setProperty('--w22-lby', POS.y + 'px');
      box.classList.add('w22-lyr-moved');
    } else {
      box.style.setProperty('--w22-lbx', '0px');
      box.style.setProperty('--w22-lby', '0px');
      box.classList.remove('w22-lyr-moved');
    }
    syncHandles();
  }
  function clampSize(w, h){
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 720;
    if (!isFinite(w) || !isFinite(h)) return SIZE || { w: 420, h: 360 };
    w = Math.round(Math.max(240, Math.min(Math.max(260, vw - 28), w)));
    h = Math.round(Math.max(130, Math.min(Math.max(150, vh - 90), h)));
    return { w:w, h:h };
  }
  function applySize(){
    var box = document.getElementById('lyricBox'); if (!box) return;
    if (SIZE){
      box.classList.add('w22-lyr-sized');
      box.style.setProperty('--w22-lbw', SIZE.w + 'px');
      box.style.setProperty('--w22-lbh', SIZE.h + 'px');
    } else {
      box.classList.remove('w22-lyr-sized');
      box.style.removeProperty('--w22-lbw');
      box.style.removeProperty('--w22-lbh');
    }
    syncHandles();
  }
  function resetPos(silent){
    POS.x = 0; POS.y = 0; applyPos(); savePos();
    if (!silent) toast('歌词框位置已复位', 1400);
  }
  function resetSize(silent){
    SIZE = null; applySize(); saveSize();
    if (!silent) toast('歌词框尺寸已恢复自适应', 1400);
  }
  function resetBox(){
    resetPos(true); resetSize(true);
    toast('歌词框位置与尺寸已复位', 1500);
  }
  function fitBox(){
    /* 适配屏幕：位置复位到 0；若当前框超出视口则收缩尺寸到视口内 */
    POS.x = 0; POS.y = 0; applyPos(); savePos();
    if (SIZE){ SIZE = clampSize(SIZE.w, SIZE.h); applySize(); saveSize(); }
    toast('歌词框已适配屏幕', 1400);
  }
  var G = null;
  function onDragMove(e){
    if (!G) return;
    if (!isFinite(e.clientX) || !isFinite(e.clientY)) return;
    var dx = e.clientX - G.sx, dy = e.clientY - G.sy;
    if (G.mode === 'move'){
      var np = clampPos(G.ox + dx, G.oy + dy);
      POS.x = np.x; POS.y = np.y; applyPos();
    } else {
      var ns = clampSize(G.ow + dx, G.oh + dy);
      SIZE = ns; applySize();
    }
    try{ e.preventDefault(); }catch(_){}
  }
  function onDragUp(e){
    if (!G) return;
    var mode = G.mode;
    G = null;
    window.removeEventListener('pointermove', onDragMove, true);
    window.removeEventListener('pointerup', onDragUp, true);
    window.removeEventListener('pointercancel', onDragUp, true);
    var box = document.getElementById('lyricBox');
    if (box){ box.classList.remove('w22-lyr-moving', 'w22-lyr-resizing'); }
    var d0 = document.getElementById('w22LyrDrag'), rz0 = document.getElementById('w22LyrResize');
    if (d0) d0.classList.remove('w22-lyr-handle-hot');
    if (rz0) rz0.classList.remove('w22-lyr-handle-hot');
    if (mode === 'move') savePos(); else saveSize();
    syncHandles();
  }
  function onDragDown(e){
    if (!e || (e.button != null && e.button !== 0)) return;
    var box = document.getElementById('lyricBox'); if (!box) return;
    try{ e.preventDefault(); e.stopPropagation(); }catch(_){}
    var r = box.getBoundingClientRect();
    G = { mode: (e.currentTarget && e.currentTarget.id === 'w22LyrResize') ? 'size' : 'move', sx: e.clientX, sy: e.clientY, ox: POS.x, oy: POS.y, ow: r.width, oh: r.height };
    box.classList.add(G.mode === 'move' ? 'w22-lyr-moving' : 'w22-lyr-resizing');
    var hot = document.getElementById(G.mode === 'move' ? 'w22LyrDrag' : 'w22LyrResize');
    if (hot) hot.classList.add('w22-lyr-handle-hot');
    window.addEventListener('pointermove', onDragMove, true);
    window.addEventListener('pointerup', onDragUp, true);
    window.addEventListener('pointercancel', onDragUp, true);
  }
  var handleWatchers = false;
  function watchHandles(){
    if (handleWatchers) return;
    handleWatchers = true;
    /* W64-P5：歌词列表内部滚动不改变 #lyricBox 外框位置，跳过 gBCR+写句柄（播放时歌词逐帧自动滚动会触发海量 scroll 事件） */
    window.addEventListener('scroll', function(e){
      if (!(window.__bmW64Perf && window.__bmW64Perf.scrollGuard === false)){
        try{
          var t = e && e.target, box = document.getElementById('lyricBox');
          if (t && t !== document && t !== document.documentElement && t !== document.body && box && t !== box && box.contains && box.contains(t)) return;
        }catch(_e){}
      }
      syncHandles();
    }, true);
    document.addEventListener('transitionend', syncHandles, true);
    document.addEventListener('animationend', syncHandles, true);
    try{
      if (typeof MutationObserver !== 'undefined'){
        new MutationObserver(syncHandles).observe(document.body, { attributes:true, attributeFilter:['class'] });
        var box0 = document.getElementById('lyricBox');
        if (box0) new MutationObserver(syncHandles).observe(box0, { attributes:true, attributeFilter:['class','style'] });
      }
    }catch(e){}
    try{
      if (typeof ResizeObserver !== 'undefined'){
        var ro = new ResizeObserver(syncHandles);
        var b0 = document.getElementById('lyricBox'), s0 = document.getElementById('stage'), m0 = document.getElementById('mvWin');
        if (b0) ro.observe(b0);
        if (s0) ro.observe(s0);
        if (m0) ro.observe(m0);
      }
    }catch(e){}
  }
  function buildBoxHandles(){
    try{
      var box = document.getElementById('lyricBox'); if (!box) return;
      var host = document.getElementById('w22LyrHandles');
      if (!host){
        host = document.createElement('div');
        host.id = 'w22LyrHandles';
        document.body.appendChild(host);
      }
      if (!document.getElementById('w22LyrDrag')){
        var d = document.createElement('div');
        d.id = 'w22LyrDrag'; d.title = '拖动移动歌词框（双击复位位置）';
        d.setAttribute('role', 'button'); d.setAttribute('aria-label', '拖动移动歌词框');
        d.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 2v20M2 12h20M12 2l-3 3M12 2l3 3M12 22l-3-3M12 22l3-3M2 12l3-3M2 12l3 3M22 12l-3-3M22 12l-3 3"/></svg>';
        d.addEventListener('pointerdown', onDragDown);
        d.addEventListener('dblclick', function(e){ e.stopPropagation(); e.preventDefault(); resetPos(false); });
        d.addEventListener('click', function(e){ e.stopPropagation(); });
        host.appendChild(d);
      }
      if (!document.getElementById('w22LyrResize')){
        var rz = document.createElement('div');
        rz.id = 'w22LyrResize'; rz.title = '拖动调整歌词框宽高（双击恢复自适应）';
        rz.setAttribute('role', 'button'); rz.setAttribute('aria-label', '调整歌词框大小');
        rz.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round"><path d="M21 9L9 21M21 15l-6 6M15 21H3"/></svg>';
        rz.addEventListener('pointerdown', onDragDown);
        rz.addEventListener('dblclick', function(e){ e.stopPropagation(); e.preventDefault(); resetSize(false); });
        rz.addEventListener('click', function(e){ e.stopPropagation(); });
        host.appendChild(rz);
      }
      watchHandles();
      applyPos(); applySize(); syncHandles();
    }catch(e){}
  }

  /* ============================================================
     D) 独立二层窗口（#ktv_pop）：注入统一的歌词开关 + 颜色/描边设置
     ============================================================ */
  function styleSnapshot(){
    var b = bridge(); var c = (b && b.fx) || {};
    return {
      on: LYR_ON,
      baseColor: hex(c.baseColor, '#ffffff'),
      accent: hex(c.accent, '#5ef2ff'),
      nextColor: hex(c.nextColor, '#d4def2'),
      stroke: Math.max(0, Math.min(40, Number(c.stroke) || 0)),
      strokeColor: hex(c.strokeColor, '#0a1020'),
      innerW: Math.max(0, Math.min(8, Number(IN_W) || 0)),
      innerC: hex(IN_C, '#000000')
    };
  }
  var POP_CSS = ''
    + '<style id="w22PopCss">'
    + 'body.w22-lyr-off .stage .l-line, body.w22-lyr-off .stage .l-cur, body.w22-lyr-off .stage .l-phon{ display:none !important; }'
    + 'body.w22-lyr-off #lCurPhon{ display:none !important; }'
    + '.stage .l-cur .base{ color:var(--w22-base, rgba(255,255,255,.72)) !important; -webkit-text-fill-color:var(--w22-base, rgba(255,255,255,.72)) !important; -webkit-text-stroke:var(--w22-sw,0px) var(--w22-sc,#000) !important; paint-order:stroke fill !important; }'
    + '.stage .l-cur .fill{ background:linear-gradient(90deg, var(--w22-accent,#ff4f86), var(--w22-accent2,#ffc0d4)) !important; -webkit-background-clip:text !important; background-clip:text !important; color:transparent !important; -webkit-text-stroke:0px transparent !important; }'
    + '.stage .l-line{ -webkit-text-stroke:var(--w22-nsw,0px) var(--w22-sc,#000) !important; paint-order:stroke fill !important; }'
    + '#w22PopLyrPanel{ position:fixed; z-index:60; top:56px; right:14px; width:min(320px, calc(100vw - 24px)); max-height:min(72vh, 430px); overflow:auto; background:rgba(10,16,30,.97); color:#eef6ff; border:1px solid rgba(150,205,255,.38); border-radius:14px; padding:11px 13px; box-shadow:0 20px 56px rgba(0,0,0,.6); font-size:12.5px; text-align:left; }'
    + '#w22PopLyrPanel.hidden{ display:none !important; }'
    + '#w22PopLyrPanel .w22r{ display:flex; align-items:center; gap:8px; min-height:30px; }'
    + '#w22PopLyrPanel .w22r > span{ flex:none; width:74px; color:#b9cbe6; font-weight:600; }'
    + '#w22PopLyrPanel input[type=color]{ width:40px; height:24px; border:none; background:none; padding:0; }'
    + '#w22PopLyrPanel input[type=range]{ flex:1; min-width:60px; accent-color:#fb7299; }'
    + '#w22PopLyrPanel b{ color:#8fe9ff; font-size:11.5px; width:46px; text-align:right; font-variant-numeric:tabular-nums; }'
    + '#w22PopLyrPanel .w22t{ margin-top:6px; padding-top:6px; border-top:1px dashed rgba(150,205,255,.22); color:#9eb4d8; font-size:11.5px; line-height:1.5; }'
    + '#w22PopLyrPanel .w22h{ display:flex; align-items:center; justify-content:space-between; margin-bottom:6px; font-weight:700; color:#9ee8ff; font-size:13px; }'
    + '#w22PopLyrPanel .w22x{ background:none; border:none; color:#8ea4c8; font-size:16px; cursor:pointer; padding:0 4px; }'
    + '.btn.w22-off{ background:rgba(255,255,255,.05) !important; color:#b9c8e2 !important; }'
    + '</style>';
  var POP_PANEL = ''
    + '<div id="w22PopLyrPanel" class="hidden" role="dialog" aria-label="独立窗口歌词设置">'
    +   '<div class="w22h"><strong>歌词设置（与主窗口同一份状态）</strong><button type="button" class="w22x" id="w22PopLyrClose" title="关闭">×</button></div>'
    +   '<div class="w22r"><span>原词颜色</span><input type="color" id="w22PopBase" value="#ffffff"><b id="w22PopBaseV">#ffffff</b></div>'
    +   '<div class="w22r"><span>高亮颜色</span><input type="color" id="w22PopAccent" value="#5ef2ff"><b id="w22PopAccentV">#5ef2ff</b></div>'
    +   '<div class="w22r"><span>外描边粗细</span><input type="range" id="w22PopStroke" min="0" max="20" step="0.5" value="2.5"><b id="w22PopStrokeV">2.5px</b></div>'
    +   '<div class="w22r"><span>外描边颜色</span><input type="color" id="w22PopStrokeC" value="#0a1020"><b id="w22PopStrokeCV">#0a1020</b></div>'
    +   '<div class="w22t">这里改的颜色 / 描边 / 开关与主窗口首页歌词、全屏、K歌窗完全同步；内描边在内嵌窗口与大屏生效。</div>'
    + '</div>';
  var POP_JS = ''
    + '<scr' + 'ipt id="w22PopJs">(function(){'
    + 'if (window.__w22PopInit) return; window.__w22PopInit = true;'
    + 'var ch = null; try{ ch = new BroadcastChannel("bm_ktv_pop_ch_1"); }catch(e){}'
    + 'var st = { on:true, baseColor:"#ffffff", accent:"#5ef2ff", nextColor:"#d4def2", stroke:2.5, strokeColor:"#0a1020" };'
    + 'function $(id){ return document.getElementById(id); }'
    + 'function apply(){'
    + '  var r = document.documentElement.style;'
    + '  r.setProperty("--w22-base", st.baseColor); r.setProperty("--w22-accent", st.accent); r.setProperty("--w22-accent2", st.accent);'
    + '  r.setProperty("--w22-sc", st.strokeColor); r.setProperty("--w22-sw", (Number(st.stroke)>0.05 ? (Number(st.stroke) * 0.9) : 0) + "px");'
    + '  r.setProperty("--w22-nsw", (Number(st.stroke)>0.05 ? (Number(st.stroke) * 0.5) : 0) + "px");'
    + '  if (document.body) document.body.classList.toggle("w22-lyr-off", !st.on);'
    + '  var b = $("w22PopLyricBtn"); if (b){ b.textContent = "歌词：" + (st.on ? "开" : "关"); b.classList.toggle("w22-off", !st.on); }'
    + '  var el;'
    + '  if ((el = $("w22PopBase")) && el.value.toLowerCase() !== String(st.baseColor).toLowerCase()) el.value = st.baseColor;'
    + '  if ((el = $("w22PopBaseV"))) el.textContent = st.baseColor;'
    + '  if ((el = $("w22PopAccent")) && el.value.toLowerCase() !== String(st.accent).toLowerCase()) el.value = st.accent;'
    + '  if ((el = $("w22PopAccentV"))) el.textContent = st.accent;'
    + '  if ((el = $("w22PopStroke")) && document.activeElement !== el && Number(el.value) !== Number(st.stroke)) el.value = String(st.stroke);'
    + '  if ((el = $("w22PopStrokeV"))) el.textContent = (Math.round(Number(st.stroke)*10)/10) + "px";'
    + '  if ((el = $("w22PopStrokeC")) && el.value.toLowerCase() !== String(st.strokeColor).toLowerCase()) el.value = st.strokeColor;'
    + '  if ((el = $("w22PopStrokeCV"))) el.textContent = st.strokeColor;'
    + '}'
    + 'function post(o){ try{ if (ch) ch.postMessage(o); }catch(e){} }'
    + 'if (ch) ch.onmessage = function(e){ var d = e.data; if (d && d.t === "state" && d.w22){'
    + '  var w = d.w22; st.on = w.on !== false; if (w.baseColor) st.baseColor = w.baseColor; if (w.accent) st.accent = w.accent;'
    + '  if (w.nextColor) st.nextColor = w.nextColor; if (w.stroke != null) st.stroke = Number(w.stroke); if (w.strokeColor) st.strokeColor = w.strokeColor;'
    + '  apply();'
    + '} };'
    + 'document.addEventListener("click", function(e){'
    + '  var t = e.target && e.target.closest ? e.target.closest("button") : null; if (!t) return;'
    + '  if (t.id === "w22PopLyricBtn"){ st.on = !st.on; apply(); post({ t:"cmd", cmd:"w22Set", key:"on", val: st.on }); return; }'
    + '  if (t.id === "w22PopLyrBtn2"){ var p = $("w22PopLyrPanel"); if (p) p.classList.toggle("hidden"); return; }'
    + '  if (t.id === "w22PopLyrClose"){ var p2 = $("w22PopLyrPanel"); if (p2) p2.classList.add("hidden"); return; }'
    + '});'
    + 'document.addEventListener("input", function(e){'
    + '  var t = e.target; if (!t || !t.id) return;'
    + '  if (t.id === "w22PopBase"){ st.baseColor = t.value; apply(); post({ t:"cmd", cmd:"w22Set", key:"baseColor", val: t.value }); return; }'
    + '  if (t.id === "w22PopAccent"){ st.accent = t.value; apply(); post({ t:"cmd", cmd:"w22Set", key:"accent", val: t.value }); return; }'
    + '  if (t.id === "w22PopStroke"){ st.stroke = Number(t.value) || 0; apply(); post({ t:"cmd", cmd:"w22Set", key:"stroke", val: st.stroke }); return; }'
    + '  if (t.id === "w22PopStrokeC"){ st.strokeColor = t.value; apply(); post({ t:"cmd", cmd:"w22Set", key:"strokeColor", val: t.value }); return; }'
    + '});'
    + 'apply();'
    + '})();<\/script>';
  function enhancePopupHtml(html){
    try{
      html = String(html || '');
      if (html.indexOf('w22PopLyricBtn') >= 0) return html;
      if (html.indexOf('K 歌独立窗口') < 0) return html;
      var anchor = '<button class="btn" id="btnSubCfg">';
      if (html.indexOf(anchor) >= 0){
        html = html.replace(anchor, '<button class="btn" id="w22PopLyricBtn" title="开关歌词：与主窗口首页/全屏/K歌窗同一份状态">歌词：开</button>'
          + '<button class="btn" id="w22PopLyrBtn2" title="歌词颜色与描边设置（与主窗口同一份）">歌词设置</button>\n    ' + anchor);
      }
      var stageAnchor = '<div class="stage" id="stage">';
      if (html.indexOf(stageAnchor) >= 0){
        html = html.replace(stageAnchor, POP_PANEL + '\n  ' + stageAnchor);
      }
      var bodyEnd = html.lastIndexOf('</body>');
      if (bodyEnd >= 0){
        html = html.slice(0, bodyEnd) + '\n' + POP_CSS + '\n' + POP_JS + '\n' + html.slice(bodyEnd);
      }
      return html;
    }catch(e){ return html; }
  }
  /* 拦截主窗口 window.open：独立窗口的 document.write 在写入前注入歌词开关/设置 */
  try{
    if (!window.open.__w22Wrap){
      var origOpen = window.open;
      var w22Open = function(url, name, feats){
        var w = origOpen.apply(window, arguments);
        try{
          if (w && /bm_ktv_pop_win/.test(String(name || ''))){
            var doc = w.document;
            if (doc && !doc.__w22Hooked){
              doc.__w22Hooked = true;
              var ow = doc.write.bind(doc);
              doc.write = function(s){
                try{ s = enhancePopupHtml(s); }catch(e){}
                return ow(s);
              };
            }
          }
        }catch(e){}
        return w;
      };
      w22Open.__w22Wrap = true;
      try{ window.open = w22Open; }catch(e){}
    }
  }catch(e){}
  /* 主窗口 BroadcastChannel：发出 state 时附带 w22 快照；接收独立窗口回传的 w22Set */
  try{
    if (typeof BroadcastChannel !== 'undefined'){
      var origPost = BroadcastChannel.prototype.postMessage;
      if (!origPost.__w22Wrap){
        var w22Post = function(msg){
          var replaced = false;
          try{
            if (this && this.name === 'bm_ktv_pop_ch_1' && msg && msg.t === 'state' && !msg.w22){
              var clone = {};
              for (var k in msg){ if (Object.prototype.hasOwnProperty.call(msg, k)) clone[k] = msg[k]; }
              clone.w22 = styleSnapshot();
              msg = clone; replaced = true;
            }
          }catch(e){}
          if (replaced) return origPost.call(this, msg);
          return origPost.apply(this, arguments);
        };
        w22Post.__w22Wrap = true;
        BroadcastChannel.prototype.postMessage = w22Post;
      }
      var w22ch = null;
      try{ w22ch = new BroadcastChannel('bm_ktv_pop_ch_1'); }catch(e){ w22ch = null; }
      if (w22ch){
        w22ch.onmessage = function(ev){
          var m = ev && ev.data; if (!m || m.t !== 'cmd' || m.cmd !== 'w22Set') return;
          try{
            var key = String(m.key || ''), val = m.val;
            if (key === 'on'){ setAllLyrics(!!val, 'popup'); return; }
            var b = bridge(); if (!b || !b.fx || !b.ktv) return;
            if (key === 'stroke'){ val = Math.max(0, Math.min(40, Number(val) || 0)); }
            if (key === 'baseColor' || key === 'accent' || key === 'nextColor' || key === 'strokeColor'){ val = hex(val, '#ffffff'); }
            if (key === 'baseColor' || key === 'accent' || key === 'nextColor' || key === 'stroke' || key === 'strokeColor'){
              b.fx[key] = val; b.ktv[key] = val;
              b.fx.custom = true; b.ktv.custom = true;
              lastFx[key] = val; lastKt[key] = val;
              try{ b.LS.set('fx_lyr_cfg', b.fx); b.LS.set('ktv_lyr_style', b.ktv); }catch(e){}
              try{ if (b.applyStyle) b.applyStyle(false); }catch(e){}
              try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(e){}
              applyKtvMirror(); applyHomeVars();
            }
          }catch(e){}
        };
      }
    }
  }catch(e){}

  /* ============================================================
     启动 / 自愈
     ============================================================ */
  var RES_W = 0;
  window.addEventListener('resize', function(){
    if (RES_W) clearTimeout(RES_W);
    RES_W = setTimeout(function(){
      RES_W = 0;
      try{
        decorateRows(); buildBoxHandles();
        if (SIZE){ SIZE = clampSize(SIZE.w, SIZE.h); applySize(); }
        /* 只在歌词框确实几乎移出视口时才夹取，避免启动/切工作区瞬间的中间布局把用户已保存的拖动位置吃掉 */
        var box = document.getElementById('lyricBox');
        if (box && (POS.x || POS.y) && !box.classList.contains('hidden')){
          var rr = box.getBoundingClientRect();
          var vw0 = window.innerWidth || 1280, vh0 = window.innerHeight || 720;
          if (rr.right < 60 || rr.left > vw0 - 60 || rr.bottom < 60 || rr.top > vh0 - 60){
            var np = clampPos(POS.x, POS.y);
            if (np.x !== POS.x || np.y !== POS.y){ POS.x = np.x; POS.y = np.y; applyPos(); savePos(); }
          }
        }
      }catch(e){}
    }, 120);
  });
  function boot(){
    try{ guardHomeShow(); watchHomeHidden(); document.body.classList.toggle('w22-all-lyr-off', LYR_ON === false); }catch(e){}
    try{ ensureLbColor(); }catch(e){}
    try{ decorateRows(); watchRows(); }catch(e){}
    try{ pushInnerVars(); }catch(e){}
    try{
      var b = bridge();
      if (b && b.fx && b.ktv){ snap(b.fx, lastFx); snap(b.ktv, lastKt); }
    }catch(e){}
    try{ applyHomeVars(); applyKtvMirror(); }catch(e){}
    try{ buildBoxHandles(); }catch(e){}
    try{ ensureKtvSheetUi(); watchPanel(); }catch(e){}
    try{
      /* 总开关：仅当用户显式关过（bm_w22_lyr_on=false）时在启动后统一压成关闭，避免覆盖自动避让/自动隐藏判定 */
      if (LYR_ON === false){
        setTimeout(function(){ try{ setAllLyrics(false, 'boot'); }catch(e){} }, 60);
      } else {
        /* 首次运行：从各宿主推断一致状态并回写（全屏打开时以外层为准） */
        var b2 = bridge();
        var anyOff = (typeof window.__bmLyricGetShown === 'function' && !window.__bmLyricGetShown()) || !!(b2 && b2.fx && b2.fx.on === false);
        syncOnUi();
      }
    }catch(e){}
  }
  if (document.readyState === 'loading'){ document.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once:true }); }
  boot();
  setTimeout(function(){ try{ ensureKtvSheetUi(); decorateRows(); watchPanel(); }catch(e){} }, 600);
  setTimeout(function(){ try{ ensureKtvSheetUi(); decorateRows(); }catch(e){} }, 1800);

  window.__bmW22LyricUI = {
    version: VERSION,
    setLyrics: function(v){ setAllLyrics(!!v, 'api'); return LYR_ON; },
    lyricsOn: function(){ return LYR_ON; },
    homeOn: homeOn,
    ktvVisible: ktvVisible,
    setBaseColor: setBaseColor,
    flushMirror: flushMirror,
    resyncInner: function(){ pushInnerVars(); return { w: IN_W, c: IN_C }; },
    applyHomeVars: applyHomeVars,
    applyKtvMirror: applyKtvMirror,
    openKtvLyrPanel: openLyrPanelInKtv,
    closeKtvLyrPanel: closeLyrPanelInKtv,
    toggleKtvLyrPanel: toggleKtvLyrPanel,
    enhancePopupHtml: enhancePopupHtml,
    styleSnapshot: styleSnapshot,
    resetBox: resetBox,
    fitBox: fitBox,
    resetPos: resetPos,
    resetSize: resetSize,
    getBox: function(){
      var box = document.getElementById('lyricBox');
      return { pos: { x: POS.x, y: POS.y }, size: SIZE ? { w: SIZE.w, h: SIZE.h } : null, cls: box ? box.className : '', vars: box ? { uniBase: box.style.getPropertyValue('--uni-base'), uniMsw: box.style.getPropertyValue('--uni-m-sw'), uniSc: box.style.getPropertyValue('--uni-sc'), lbx: box.style.getPropertyValue('--w22-lbx'), lby: box.style.getPropertyValue('--w22-lby'), lbw: box.style.getPropertyValue('--w22-lbw'), lbh: box.style.getPropertyValue('--w22-lbh') } : null };
    },
    debug: function(){ return DBG; }
  };
  window.__bmW22LyricUIInit = true;
})();
