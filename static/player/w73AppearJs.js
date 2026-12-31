
/* =====================================================================
   W73 · Appear 外观模块（一级合并菜单：特效 / 布局与文字美术）
   片段名：w73AppearJs  （EOF 追加 <script id="w73AppearJs">，排在 w72Fix3 之后）
   设计要点：
     · 不删除、不改写任何生产节点；只新建 #w73AppearBtn / #w73AppearPop / #w73HomeDim / #w73FxDim
     · 所有滑条/开关/下拉直接读写「拥有该状态的模块」的公开 API 或真实 LS 键，不另建影子状态
       （唯一自有状态：bm_w73_appear_v1 = 当前页签/作用域 + 卡片显隐 + 遮罩 + 互动开关）
     · 首页 = mainLayers（layers_main）/ #bgVideo / #coverFx / #bgFx；K歌 = fxLayers（layers_fx）/ #fxStage
       两侧写入互不调用 syncRingPrefs，彻底隔离
     · 幂等：window.__w73Appear.__inited；无常驻 rAF；只在打开时 500ms 轻量同步、隐藏卡片时 400ms 复核
   ===================================================================== */
(function(){
  'use strict';
  if (window.__w73Appear && window.__w73Appear.__inited) return;

  var VER = 'w73-appear-1.0';
  var LS_KEY = 'bm_w73_appear_v1';
  var isOpenFlag = false;
  var panel = null, built = false;
  var openTimer = 0, syncTimer = 0, thrTimer = 0, hideTimer = 0, hoverTimer = 0;
  var pendApply = {};
  var hiddenRec = [];      // [{el, key, prev:{v,p}|null}]
  var wrappedAgain = 0;

  /* ------------------------------ 基础工具 ------------------------------ */
  function byId(id){ return document.getElementById(id); }
  function clampNum(n, a, b){ n = Number(n); if (!isFinite(n)) n = a; return Math.max(a, Math.min(b, n)); }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[c]; }); }
  function logErr(){ try{ if (window.console && console.warn) console.warn.apply(console, ['[W73]'].concat([].slice.call(arguments))); }catch(e){} }
  function touchPrefs(){ try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){} }
  function flushPrefs(){ try{ if (typeof window.__bmFlushUiPrefs === 'function') window.__bmFlushUiPrefs(); }catch(e){} }
  function toastMsg(msg){ try{ if (typeof window.toast === 'function'){ window.toast(String(msg), 1800); return; } }catch(e){} try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function') window.__bmMain.toast(String(msg), 1800); }catch(e){} }

  /* 生产模块引用（全部惰性获取，未就绪时返回 null） */
  function M(){ return {
    w18: window.__bmFxCtlW18 || null,
    w15: window.__bmW15E || null,
    sa: window.__bmStageAuto || null,
    w24: window.__bmCardsUIW24 || null,
    w27: window.__bmW27UiFix || null,
    w1: window.__bmW1Alpha || null,
    w21: window.__bmCoverFxW21 || null,
    board: window.__bmBoard || null,
    perf: window.__bmPerfHw || null
  }; }

  /* 真实图层对象：首页 mainLayers / K歌 fxLayers（生产全局词法变量） */
  function L(scope){
    /* 生产主脚本是 IIFE，mainLayers/fxLayers 不是全局；统一走生产暴露的 __bmLayers 桥（真实图层对象） */
    try{ var api = window.__bmLayers; if (api && api.get) return api.get(scope === 'ktv' ? 'ktv' : 'home'); }catch(e){}
    try{ return scope === 'ktv' ? fxLayers : mainLayers; }catch(e){ return null; }
  }
  function saveApply(scope){
    try{
      var api = window.__bmLayers;
      if (api && api.save && api.apply){
        api.save(scope === 'ktv' ? 'fx' : 'main');
        api.apply(scope === 'ktv' ? 'ktv' : 'home');
      } else {
        if (scope === 'ktv'){ saveLayers('fx'); applyFxLayers(); }
        else { saveLayers('main'); applyMainLayers(); }
        try{ if (typeof syncLayerPanelUi === 'function') syncLayerPanelUi(); }catch(e){}
      }
    }catch(e){ logErr('saveApply', e); }
  }
  function scopeKey(scope){ return scope === 'ktv' ? 'fx' : 'main'; }
  function sceneKey(scope){ return scope === 'ktv' ? 'fs' : 'home'; }

  /* ------------------------------ 自有状态 ------------------------------ */
  var S = { v: 1, tab: 'fx', scope: 'home',
    cards: { cover: true, lyric: true, queue: true, comments: true, monitor: true },
    dim: { home: 0, ktv: 0 },
    inter: { hoverReveal: true, clickCycle: true } };

  function loadState(){
    try{
      var o = JSON.parse(localStorage.getItem(LS_KEY) || 'null');
      if (o && typeof o === 'object'){
        if (o.tab === 'fx' || o.tab === 'layout') S.tab = o.tab;
        if (o.scope === 'home' || o.scope === 'ktv') S.scope = o.scope;
        if (o.cards && typeof o.cards === 'object'){ Object.keys(S.cards).forEach(function(k){ if (typeof o.cards[k] === 'boolean') S.cards[k] = o.cards[k]; }); }
        if (o.dim && typeof o.dim === 'object'){ S.dim.home = clampNum(o.dim.home, 0, 90); S.dim.ktv = clampNum(o.dim.ktv, 0, 90); }
        if (o.inter && typeof o.inter === 'object'){ if (typeof o.inter.hoverReveal === 'boolean') S.inter.hoverReveal = o.inter.hoverReveal; if (typeof o.inter.clickCycle === 'boolean') S.inter.clickCycle = o.inter.clickCycle; }
      }
    }catch(e){}
  }
  function saveState(flush){
    try{ localStorage.setItem(LS_KEY, JSON.stringify(S)); }catch(e){}
    touchPrefs();
    if (flush) flushPrefs();
  }

  /* ------------------------------ 顶栏合并按钮 ------------------------------ */
  function ensureTopBtn(){
    try{
      var ta = document.querySelector('.topbar .top-actions') || document.querySelector('.top-actions');
      if (!ta) return false;
      var b = byId('w73AppearBtn');
      if (!b){
        b = document.createElement('button');
        b.id = 'w73AppearBtn';
        b.type = 'button';
        b.className = 'btn-ghost settings-btn w73-top-btn';
        b.title = '外观：特效 · 布局 · 文字美术';
        b.setAttribute('aria-haspopup', 'dialog');
        b.setAttribute('aria-expanded', 'false');
        b.innerHTML = '<span class="w73-tb-ic">🎛</span><span class="w73-tb-lb btn-label">外观</span>';
        b.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); toggle(); });
      }
      var anchors = ['bmW18FxTopBtn', 'bmW22BoardBtn', 'bmW27BgQuick', 'bmW10SetBtn', 'btnShare', 'btnSysBtn'];
      var ref = null;
      for (var i = 0; i < anchors.length; i++){
        var el = byId(anchors[i]);
        if (el && el.parentNode === ta){ ref = el; break; }
      }
      if (ref){
        if (b.parentNode !== ta || b.nextElementSibling !== ref) ta.insertBefore(b, ref);
      } else if (b.parentNode !== ta){
        ta.insertBefore(b, ta.firstChild);
      }
      return true;
    }catch(e){ logErr('ensureTopBtn', e); return false; }
  }

  /* ------------------------------ 遮罩层（L1） ------------------------------ */
  function ensureDims(){
    try{
      if (!document.body) return;
      var d = byId('w73HomeDim');
      if (!d){
        d = document.createElement('div'); d.id = 'w73HomeDim'; d.setAttribute('aria-hidden', 'true');
        document.body.appendChild(d);
      }
      d.style.setProperty('opacity', String(clampNum(S.dim.home, 0, 90) / 100));
      var st = byId('fxStage');
      if (st){
        var f = byId('w73FxDim');
        if (!f){ f = document.createElement('div'); f.id = 'w73FxDim'; f.setAttribute('aria-hidden', 'true'); st.appendChild(f); }
        f.style.setProperty('opacity', String(clampNum(S.dim.ktv, 0, 90) / 100));
      }
    }catch(e){ logErr('ensureDims', e); }
  }

  /* ------------------------------ 卡片显隐（内联 !important + 复核） ------------------------------ */
  var CARD_MAP = {
    cover: ['#stage #coverStage'],
    lyric: ['#lyricBox'],
    queue: ['#pmStageQueue', '#bmW6Que'],
    comments: ['#cmDrawer', '#bmW22CmWrap', '#bmW6CmHost', '.bm-w6-tab[data-w6-tab="comments"]'],
    monitor: ['#bmW15Card']
  };
  function cardEls(key){
    var out = [], sels = CARD_MAP[key] || [];
    for (var i = 0; i < sels.length; i++){
      try{ var list = document.querySelectorAll(sels[i]); for (var j = 0; j < list.length; j++){ if (out.indexOf(list[j]) < 0) out.push(list[j]); } }catch(e){}
    }
    return out;
  }
  function anyHidden(){ return Object.keys(S.cards).some(function(k){ return !S.cards[k]; }); }
  function applyCards(){
    try{
      var hide = [];
      Object.keys(S.cards).forEach(function(k){ if (!S.cards[k]) hide.push(k); });
      try{
        if (hide.length) document.documentElement.setAttribute('data-w73-hide', hide.join(' '));
        else document.documentElement.removeAttribute('data-w73-hide');
      }catch(e){}
      /* 1) 恢复已显示的 */
      hiddenRec = hiddenRec.filter(function(rec){
        if (hide.indexOf(rec.key) >= 0) return true;
        try{
          rec.el.style.removeProperty('display');
          if (rec.prev) rec.el.style.setProperty('display', rec.prev.v, rec.prev.p);
        }catch(e){}
        return false;
      });
      /* 2) 隐藏 + 复核 */
      hide.forEach(function(k){
        cardEls(k).forEach(function(el){
          var found = false;
          for (var i = 0; i < hiddenRec.length; i++){ if (hiddenRec[i].el === el){ found = true; break; } }
          if (!found){
            var pv = '', pp = '';
            try{ pv = el.style.getPropertyValue('display'); pp = el.style.getPropertyPriority('display'); }catch(e){}
            hiddenRec.push({ el: el, key: k, prev: pv ? { v: pv, p: pp } : null });
          }
          try{
            if (el.style.getPropertyValue('display') !== 'none' || el.style.getPropertyPriority('display') !== 'important'){
              el.style.setProperty('display', 'none', 'important');
            }
          }catch(e){}
        });
      });
      /* 3) 仍有隐藏 → 400ms 复核（新创建的 #bmW15Card / 重挂载节点 / 生产 JS 改写）；全部显示 → 停表 */
      if (hide.length){
        if (!hideTimer) hideTimer = setInterval(function(){
          if (!anyHidden()){ clearInterval(hideTimer); hideTimer = 0; return; }
          applyCards();
        }, 400);
      } else if (hideTimer){ clearInterval(hideTimer); hideTimer = 0; }
    }catch(e){ logErr('applyCards', e); }
  }

  /* ------------------------------ 互动设置 ------------------------------ */
  var HOVER_TICK = 150;
  function hoverCard(){ try{ return document.querySelector('#stage > .now-card'); }catch(e){ return null; } }
  function forceRevealNow(){
    if (S.inter.hoverReveal){
      document.body.classList.remove('w73-hover-off');
      return;
    }
    try{ document.body.classList.add('w73-hover-off'); }catch(e){}
    var c = hoverCard();
    if (!c) return;
    /* 仅作尽力而为（生产 W3 会按真实 hover 移除该 class）；功能由 body.w73-hover-off + 内联 !important 保证 */
    if (!c.classList.contains('bm-w3-reveal')) c.classList.add('bm-w3-reveal');
    if (c.classList.contains('bm-clean-on') && !c.classList.contains('bm-clean-hover')) c.classList.add('bm-clean-hover');
    var WANT = 'opacity:1 !important; visibility:visible !important; pointer-events:auto !important;';
    var acts = c.querySelectorAll('.now-actions');
    for (var i = 0; i < acts.length; i++){
      if (acts[i].getAttribute('data-w73-na') !== '1' || acts[i].getAttribute('style') !== WANT){
        try{ acts[i].setAttribute('data-w73-na', '1'); acts[i].setAttribute('style', WANT); }catch(e){}
      }
    }
  }
  function restoreHoverCss(){
    try{ document.body.classList.remove('w73-hover-off'); }catch(e){}
    var cards = document.querySelectorAll('#stage > .now-card');
    for (var i = 0; i < cards.length; i++){
      var acts = cards[i].querySelectorAll('.now-actions');
      for (var j = 0; j < acts.length; j++){
        try{
          if (acts[j].getAttribute('data-w73-na') === '1'){
            acts[j].removeAttribute('style');
            acts[j].removeAttribute('data-w73-na');
          }
        }catch(e){}
      }
      if (cards[i].__w73RevealForced === 'r'){
        cards[i].classList.remove('bm-w3-reveal');
        cards[i].classList.remove('bm-clean-hover');
        delete cards[i].__w73RevealForced;
      }
    }
  }
  function syncHoverTimer(){
    if (!S.inter.hoverReveal){
      if (!hoverTimer){
        var tick = function(){
          if (S.inter.hoverReveal){ clearInterval(hoverTimer); hoverTimer = 0; restoreHoverCss(); return; }
          forceRevealNow();
        };
        tick();
        hoverTimer = setInterval(tick, HOVER_TICK);
      }
    } else {
      if (hoverTimer){ clearInterval(hoverTimer); hoverTimer = 0; }
      restoreHoverCss();
    }
  }
  function applyInter(){
    try{ syncHoverTimer(); }catch(e){ logErr('hover', e); }
  }
  /* 点击封面切换形态：关闭时在捕获阶段拦截 #coverWrap 的 click / Enter（生产监听挂在 #coverWrap 上） */
  function installClickCycleGuard(){
    try{
      window.addEventListener('click', function(e){
        if (S.inter.clickCycle) return;
        var t = e.target;
        if (!t || !t.closest) return;
        if (t.closest('#btnCoverStage')) return;
        if (t.closest('#coverWrap')){ e.stopImmediatePropagation(); e.preventDefault(); }
      }, true);
      window.addEventListener('keydown', function(e){
        if (S.inter.clickCycle) return;
        if (e.key !== 'Enter' && e.key !== ' ') return;
        var t = e.target;
        if (t && t.closest && t.closest('#coverWrap') && !t.closest('#btnCoverStage')){ e.stopImmediatePropagation(); e.preventDefault(); }
      }, true);
    }catch(e){ logErr('clickCycleGuard', e); }
  }

  /* ------------------------------ KTV 舞台辅助 ------------------------------ */
  function lockKtv(part){
    if (S.scope !== 'ktv') return;
    try{ var s = M().sa; if (s && typeof s.isPartAuto === 'function' && typeof s.setPartAuto === 'function' && s.isPartAuto(part)) s.setPartAuto(part, false); }catch(e){}
  }
  /* K歌 环绕款式/开关：必须走 #fxStageArtSel 的 DOM 路线（生产 setStageFxArt + StageArtWatcher.applyRingPicked 同步本地 state，900ms 巡检才不会回滚） */
  function ktvSetRing(val){
    val = String(val || 'off');
    lockKtv('ring');
    var sel = byId('fxStageArtSel');
    var ok = false;
    if (sel){
      for (var i = 0; i < sel.options.length; i++){ if (sel.options[i].value === val){ ok = true; break; } }
    }
    if (sel && ok){
      if (sel.value !== val){ sel.value = val; try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){} }
      else { try{ if (typeof window.setStageFxArt === 'function') window.setStageFxArt(val, false); }catch(e){} }
    } else {
      var l = L('ktv');
      if (l){ l.ringOn = val !== 'off'; if (val !== 'off') l.ringStyle = val; saveApply('ktv'); }
    }
    try{ var w = M().w15; if (w && typeof w.setManual === 'function') w.setManual('ring', { on: true, value: val }); }catch(e){}
    reassertFxBlur();
  }
  /* K歌 背景画面（solid / mvblur / mv）：优先走 #fxBgModeSel 下拉（生产监听写 fxLayers + wpBg=false），并记录 W15E stageBg 手动锁 */
  function ktvSetStageBg(val){
    val = (val === 'mv' || val === 'mvblur') ? val : 'solid';
    lockKtv('stageBg');
    try{ var w = M().w15; if (w && typeof w.setManual === 'function') w.setManual('stageBg', { on: true, value: val }); }catch(e){}
    var sel = byId('fxBgModeSel');
    if (sel && sel.value !== val){ sel.value = val; try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){} }
    else {
      var l = L('ktv');
      if (l){ l.wpBg = false; l.mvOn = val !== 'solid'; if (val !== 'solid') l.mvMode = val === 'mv' ? 'mv' : 'mvblur'; saveApply('ktv'); }
    }
  }
  /* KTV 背景模糊：fxLayers.mvBlur → #fxStage --fx-bg-blur（对抗 W27.syncVisUi 用首页 W1 bgBlur 覆盖该变量） */
  function reassertFxBlur(){
    try{
      var st = byId('fxStage'); if (!st) return;
      var l = L('ktv'); if (!l) return;
      var px = clampNum(l.mvBlur, 0, 60) + 'px';
      if (st.style.getPropertyValue('--fx-bg-blur') !== px) st.style.setProperty('--fx-bg-blur', px);
    }catch(e){}
  }
  function applyFxStageBgSafe(){ try{ if (typeof applyFxStageBg === 'function') applyFxStageBg(); }catch(e){} reassertFxBlur(); }

  /* ------------------------------ 控件读写 ------------------------------ */
  function readState(){
    var v = {};
    var m = M();
    /* 全局 */
    v.bgVis = 45;
    try{ if (m.w27 && m.w27.getVisibility) v.bgVis = Math.round(m.w27.getVisibility()); }catch(e){}
    v.glassBlur = 0;
    try{ if (m.w24) v.glassBlur = Math.round(m.w24.getSkin().blur); }catch(e){}
    /* 当前作用域图层 */
    var l = L(S.scope) || {};
    v.mvMode = l.mvOn ? (l.mvMode === 'mv' ? 'mv' : 'mvblur') : 'off';
    v.dim = S.scope === 'ktv' ? S.dim.ktv : S.dim.home;
    if (S.scope === 'home'){
      v.vidBlur = 0;
      try{ if (m.w1) v.vidBlur = Math.round(m.w1.get().bgBlur); }catch(e){}
    } else {
      v.vidBlur = l.mvBlur != null ? Math.round(l.mvBlur) : 0;
    }
    v.bgFxOn = !!l.bgFxOn;
    v.bgFxStyle = l.bgFxStyle || 'wmp_bars_waves';
    v.bgFxAlpha = l.bgFxAlpha != null ? Math.round(l.bgFxAlpha) : 65;
    v.bgBlend = l.bgBlend || 'screen';
    v.ringOn = !!l.ringOn;
    v.ringStyle = l.ringStyle || 'wmp_bars_waves';
    v.ringLen = l.ringLen != null ? Math.round(l.ringLen) : 36;
    v.coverOn = l.coverOn !== false;
    v.coverStyle = l.coverStyle === 'vinyl' || l.coverStyle === 'cd' ? l.coverStyle : 'plain';
    /* 动次打次（按场景：home / fs） */
    v.beatOn = false; v.beatStrength = 40; v.beatSync = false; v.beatMode = 'tempo';
    try{
      if (m.w21){
        var p = m.w21.getScenePrefs(sceneKey(S.scope)) || {};
        var syncNow = !!m.w21.getSyncScenes();
        if (syncNow && S.scope !== 'ktv'){ var pFs = m.w21.getScenePrefs('fs') || {}; if (pFs.manualEnabled != null) p = pFs; }
        /* W90/T1-S3：面板复选框只反映「手动开关」，不再被自动挡 effective enabled 顶亮 */
        v.beatOn = !!p.manualEnabled;
        var st = p.strength != null ? p.strength : (p.effStrength != null ? p.effStrength : 0.4);
        v.beatStrength = Math.round(clampNum(st != null ? st : 0.4, 0, 1) * 100);
        v.beatSync = syncNow;
        v.beatMode = (typeof m.w21.getMode === 'function' ? m.w21.getMode() : 'tempo');
      }
    }catch(e){}
    /* 自动挡（K歌） */
    v.autoMaster = undefined; v.autoPreset = 'auto'; v.intensity = 1; v.partAuto = {}; v.autoInfo = null;
    try{ if (m.w18 && m.w18.isAuto) v.autoMaster = !!m.w18.isAuto(); }catch(e){}
    try{
      if (m.sa && m.sa.get){
        var g = m.sa.get() || {};
        v.partAuto = g.partAuto || {};
        v.intensity = g.intensity != null ? Number(g.intensity) : 1;
        v.autoPreset = g.manualPreset ? String(g.manualPreset) : 'auto';
        v.autoInfo = g;
        if (v.autoMaster === undefined) v.autoMaster = g.auto !== false;
      }
    }catch(e){}
    /* 布局页 */
    v.board = null;
    try{ if (m.board && m.board.state) v.board = m.board.state(); }catch(e){}
    v.skin = null;
    try{ if (m.w24) v.skin = m.w24.getSkin(); }catch(e){}
    v.cDisplay = Math.round(100 - v.bgVis);   /* 卡片不透明度 = 100 - W27 背景可见度（同一真源 --bm-w29-panel-k ↔ W1 cardBg） */
    v.uiTrans = true;
    try{ v.uiTrans = (typeof window.uiTransAnim !== 'undefined') ? !!window.uiTransAnim : document.body.classList.contains('trans-on'); }catch(e){ v.uiTrans = document.body.classList.contains('trans-on'); }
    v.items = {};
    try{ if (m.perf && m.perf.state) v.items = (m.perf.state().items || {}); }catch(e){}
    v.inter = { hoverReveal: !!S.inter.hoverReveal, clickCycle: !!S.inter.clickCycle };
    return v;
  }

  function hasOpt(sel, val){ try{ for (var i = 0; i < sel.options.length; i++){ if (sel.options[i].value === String(val)) return true; } }catch(e){} return false; }
  function setEl(el, val){
    if (!el) return;
    try{
      if (el.type === 'checkbox'){
        if (el !== document.activeElement && el.checked !== !!val) el.checked = !!val;
        return;
      }
      if (el.tagName === 'SELECT'){
        var sv = String(val == null ? '' : val);
        if (el !== document.activeElement && el.value !== sv && hasOpt(el, sv)) el.value = sv;
        return;
      }
      if (el.type === 'range'){
        if (el !== document.activeElement && Number(el.value) !== Number(val)) el.value = val;
        return;
      }
      el.value = val;
    }catch(e){}
  }
  var OUT_UNIT = { bgVis: '%', vidBlur: 'px', dim: '%', glassBlur: 'px', bgFxAlpha: '%', ringLen: '', beatStrength: '%', cDisplay: '%', cMaster: '%', cBlur: 'px', cBorder: '%', cRadius: 'px', cGrad: '%' };
  function updateOut(k, val){
    if (!panel) return;
    var unit = OUT_UNIT.hasOwnProperty(k) ? OUT_UNIT[k] : '';
    var outs = panel.querySelectorAll('[data-w73-out="' + k + '"]');
    for (var i = 0; i < outs.length; i++) outs[i].textContent = Math.round(Number(val)) + unit;
  }
  function setCtl(k, val){
    if (!panel) return;
    var els = panel.querySelectorAll('[data-w73-ctl="' + k + '"]');
    for (var i = 0; i < els.length; i++){
      setEl(els[i], val);
      if (els[i].type === 'range') updateOut(k, val);
    }
  }

  /* ------------------------------ W90/T1-S3：外观场景参数登记进 __bmParams ------------------------------ */
  /* 数据仍留在原处（layers_main / layers_fx / bm_w73_appear_v1.dim）；__bmParams 只做统一写入口 + 校验/审计（适配器型参数）。 */
  var AP_FIELDS = {
    bgFxOn: { type: 'bool1', def: false, label: '背景特效' },
    bgFxStyle: { type: 'str', def: 'wmp_bars_waves', label: '背景特效款式' },
    bgFxAlpha: { type: 'num', min: 10, max: 100, def: 65, label: '背景特效强度' },
    bgBlend: { type: 'str', def: 'screen', label: '背景混合' },
    ringOn: { type: 'bool1', def: false, label: '环绕特效' },
    ringStyle: { type: 'str', def: 'wmp_bars_waves', label: '环绕款式' },
    ringLen: { type: 'num', min: 12, max: 90, def: 36, label: '环绕长度' },
    coverOn: { type: 'bool1', def: true, label: '封面显示' },
    coverStyle: { type: 'str', values: ['plain', 'vinyl', 'cd'], def: 'plain', label: '封面形态' },
    dim: { type: 'num', min: 0, max: 90, def: 0, label: '遮罩(压暗)' }
  };
  function apScope(){ return S.scope === 'ktv' ? 'ktv' : 'home'; }
  function apId(field, sc){ return 'appear.' + field + '.' + (sc === 'ktv' ? 'ktv' : 'home'); }
  function apGet(field, sc){
    var v;
    if (field === 'dim') return clampNum(Math.round(S.dim[sc === 'ktv' ? 'ktv' : 'home'] || 0), 0, 90);
    var l = L(sc === 'ktv' ? 'ktv' : 'home') || {};
    switch (field){
      case 'bgFxOn': v = !!l.bgFxOn; break;
      case 'bgFxStyle': v = l.bgFxStyle || 'wmp_bars_waves'; break;
      case 'bgFxAlpha': v = clampNum(Math.round(l.bgFxAlpha != null ? l.bgFxAlpha : 65), 10, 100); break;
      case 'bgBlend': v = l.bgBlend || 'screen'; break;
      case 'ringOn': v = !!l.ringOn; break;
      case 'ringStyle': v = l.ringStyle || 'wmp_bars_waves'; break;
      case 'ringLen': v = clampNum(Math.round(l.ringLen != null ? l.ringLen : 36), 12, 90); break;
      case 'coverOn': v = l.coverOn !== false; break;
      case 'coverStyle': v = (l.coverStyle === 'vinyl' || l.coverStyle === 'cd') ? l.coverStyle : 'plain'; break;
      default: v = undefined;
    }
    return v;
  }
  function apSet(field, sc, val){
    var scN = sc === 'ktv' ? 'ktv' : 'home';
    var prev = S.scope;
    S.scope = scN;   /* applyField 按 S.scope 分支；写指定场景时临时切过去，写完立刻还原 */
    try{ applyField(field, val, true); }catch(e){ logErr('paramSet:' + field, e); }
    finally { S.scope = prev; }
    return true;
  }
  function registerParams(){
    var P = window.__bmParams;
    if (!P || typeof P.register !== 'function' || typeof P.has !== 'function') return false;
    if (P.has(apId('ringOn', 'home'))) return true;
    ['home', 'ktv'].forEach(function(sc){
      Object.keys(AP_FIELDS).forEach(function(field){
        var d = AP_FIELDS[field];
        P.register({
          id: apId(field, sc), adapter: true, type: d.type, def: d.def, min: d.min, max: d.max, values: d.values,
          scope: 'scoped', label: d.label + (sc === 'ktv' ? '(K歌)' : '(首页)'),
          get: function(){ return apGet(field, sc); },
          set: function(v){ return apSet(field, sc, v); }
        });
      });
    });
    return true;
  }
  function applyCtl(name, val, final){
    /* 节拍来源（W91）：__bmParams 的 beatMode 适配器参数 */
    if (name === 'beatMode'){
      var Pm = window.__bmParams;
      if (Pm && typeof Pm.has === 'function' && Pm.has('beatMode') && typeof Pm.set === 'function'){
        var okm = false;
        try{ okm = Pm.set('beatMode', val) !== false; }catch(e){ okm = false; }
        if (okm) return;
      }
    }
    /* 已登记的场景参数统一经 __bmParams.set 写入（校验/钳制/范围拒绝都在注册表）；未登记或注册表缺失时走本地分支 */
    if (AP_FIELDS.hasOwnProperty(name)){
      var P = window.__bmParams;
      var pid = apId(name, apScope());
      if (P && typeof P.has === 'function' && P.has(pid) && typeof P.set === 'function'){
        var okp = false;
        try{ okp = P.set(pid, val) !== false; }catch(e){ okp = false; }
        if (okp) return;
      }
    }
    return applyField(name, val, final);
  }
  /* ------------------------------ 写入（唯一执行口） ------------------------------ */
  function applyField(name, val, final){
    var m = M();
    try{
      switch(name){
        /* ===== L0–L1 ===== */
        case 'bgVis': {
          var n1 = clampNum(Math.round(val), 0, 100);
          if (m.w27 && m.w27.setVisibility) m.w27.setVisibility(n1);
          else if (m.w1) m.w1.set({ cardBg: 100 - n1, lyrBg: 100 - n1, maxAlpha: 100 });
          break;
        }
        case 'vidBlur': {
          var n2 = clampNum(Math.round(val), 0, 40);
          if (S.scope === 'home'){
            if (m.w1) m.w1.set({ bgBlur: n2 });
          } else {
            lockKtv('stageBg');
            var l2 = L('ktv');
            if (l2){ l2.mvBlur = n2; saveApply('ktv'); }
            applyFxStageBgSafe();
            try{ var w15b = m.w15; if (w15b && typeof w15b.setManual === 'function') w15b.setManual('bgfx', { on: true, blur: n2 }); }catch(e){}
          }
          break;
        }
        case 'dim': {
          var n3 = clampNum(Math.round(val), 0, 90);
          if (S.scope === 'ktv') S.dim.ktv = n3; else S.dim.home = n3;
          ensureDims();
          if (final) saveState(false);
          break;
        }
        case 'glassBlur': {
          var n4 = clampNum(Math.round(val), 0, 40);
          if (m.w24) m.w24.setSkin({ blur: n4 });
          else if (m.w1) m.w1.set({ cardBlur: n4 });
          break;
        }
        case 'mvMode': {
          var mv = val === 'mv' ? 'mv' : ((val === 'mvblur' && Number(V.vidBlur) > 0) ? 'mvblur' : 'off');
          if (S.scope === 'home'){
            var lh = L('home');
            if (lh){ lh.mvOn = mv !== 'off'; if (mv !== 'off') lh.mvMode = mv; saveApply('home'); }
          } else {
            ktvSetStageBg(mv === 'off' ? 'solid' : mv);
          }
          break;
        }
        /* ===== L2 背景特效 ===== */
        case 'bgFxOn': {
          if (S.scope === 'ktv') lockKtv('bgfx');
          var l3 = L(S.scope);
          if (l3){ l3.bgFxOn = !!val; saveApply(S.scope); }
          break;
        }
        case 'bgFxStyle': {
          if (S.scope === 'ktv') lockKtv('bgfx');
          var l4 = L(S.scope);
          if (l4){ l4.bgFxStyle = String(val); saveApply(S.scope); }
          break;
        }
        case 'bgFxAlpha': {
          if (S.scope === 'ktv') lockKtv('bgfx');
          var l5 = L(S.scope);
          if (l5){ l5.bgFxAlpha = clampNum(Math.round(val), 10, 100); saveApply(S.scope); }
          break;
        }
        case 'bgBlend': {
          if (S.scope === 'ktv') lockKtv('bgfx');
          var l6 = L(S.scope);
          if (l6){ l6.bgBlend = String(val); saveApply(S.scope); }
          break;
        }
        /* ===== L3 环绕特效 ===== */
        case 'ringOn': {
          if (S.scope === 'home'){
            var l7 = L('home');
            if (l7){
              if (val){ l7.ringOn = true; if (!l7.ringStyle) l7.ringStyle = 'wmp_bars_waves'; }
              else l7.ringOn = false;
              saveApply('home');
            }
          } else {
            var curL = L('ktv') || {};
            ktvSetRing(val ? (curL.ringStyle || 'wmp_bars_waves') : 'off');
          }
          break;
        }
        case 'ringStyle': {
          if (S.scope === 'home'){
            var l8 = L('home');
            if (l8){ l8.ringStyle = String(val); saveApply('home'); }
          } else {
            ktvSetRing(val || 'off');
          }
          break;
        }
        case 'ringLen': {
          var n9 = clampNum(Math.round(val), 12, 90);
          if (S.scope === 'ktv') lockKtv('ring');
          var l9 = L(S.scope);
          if (l9){ l9.ringLen = n9; saveApply(S.scope); }
          if (S.scope === 'ktv'){
            try{ var w15r = m.w15; if (w15r && typeof w15r.setManual === 'function') w15r.setManual('ringLen', { on: true, value: n9 }); }catch(e){}
          }
          break;
        }
        /* ===== 动次打次 ===== */
        case 'beatOn': {
          if (!m.w21) break;
          var sc = sceneKey(S.scope);
          var cur = m.w21.getScenePrefs(sc) || {};
          if (m.w21.getSyncScenes && m.w21.getSyncScenes() && sc === 'home'){ var curF = m.w21.getScenePrefs('fs') || {}; if (curF.strength != null) cur = curF; }
          var st = cur.strength != null ? cur.strength : 0.4;
          m.w21.setScenePrefs(sc, { enabled: !!val, strength: clampNum(st, 0, 1) });
          break;
        }
        case 'beatStrength': {
          if (!m.w21) break;
          var sc2 = sceneKey(S.scope);
          var cur2 = m.w21.getScenePrefs(sc2) || {};
          var on2 = !!cur2.manualEnabled;
          m.w21.setScenePrefs(sc2, { enabled: on2, strength: clampNum(Number(val) / 100, 0, 1) });
          break;
        }
        case 'beatSync': {
          if (m.w21 && m.w21.setSyncScenes) m.w21.setSyncScenes(!!val);
          break;
        }
        case 'beatMode': {
          if (m.w21 && typeof m.w21.setMode === 'function') m.w21.setMode(val === 'audio' ? 'audio' : 'tempo');
          break;
        }
        /* ===== L4 封面 ===== */
        case 'coverOn': {
          if (S.scope === 'ktv') lockKtv('cover');
          var l10 = L(S.scope);
          if (l10){ l10.coverOn = !!val; saveApply(S.scope); }
          break;
        }
        case 'coverStyle': {
          var cs = (val === 'vinyl' || val === 'cd') ? val : 'plain';
          if (S.scope === 'ktv') lockKtv('cover');
          var l11 = L(S.scope);
          if (l11){ l11.coverStyle = cs; saveApply(S.scope); }
          break;
        }
        /* ===== 自动挡 ===== */
        case 'autoMaster': {
          if (m.w18 && m.w18.setAuto) m.w18.setAuto(!!val);
          else if (m.sa && m.sa.setAllPartAuto) m.sa.setAllPartAuto(!!val);
          break;
        }
        case 'autoPreset': {
          if (m.sa && m.sa.setPreset) m.sa.setPreset(val === 'auto' ? '' : String(val));
          break;
        }
        case 'intensity': {
          if (m.sa && m.sa.setIntensity) m.sa.setIntensity(clampNum(Number(val), 0, 2));
          break;
        }
        case 'autoReset': {
          try{ if (m.w18 && m.w18.resetAllLocks) m.w18.resetAllLocks(); }catch(e){}
          try{
            if (m.sa){
              if (m.sa.setAllPartAuto) m.sa.setAllPartAuto(true);
              if (m.sa.setLayoutAuto) m.sa.setLayoutAuto(true);
              if (m.sa.setPreset) m.sa.setPreset('');
            }
          }catch(e){}
          try{ if (m.w18 && m.w18.setAuto) m.w18.setAuto(true); }catch(e){}
          toastMsg('已恢复自动挡并清除手动锁');
          break;
        }
        /* ===== L6 卡片外观 ===== */
        case 'cDisplay': {
          var n12 = clampNum(Math.round(val), 0, 100);
          if (m.w27 && m.w27.setVisibility) m.w27.setVisibility(100 - n12);
          break;
        }
        case 'cMaster': { if (m.w24) m.w24.setSkin({ master: clampNum(Math.round(val), 0, 100) }); break; }
        case 'cBlur': { if (m.w24) m.w24.setSkin({ blur: clampNum(Math.round(val), 0, 40) }); break; }
        case 'cBorder': { if (m.w24) m.w24.setSkin({ borderStrength: clampNum(Math.round(val), 0, 100) }); break; }
        case 'cRadius': { if (m.w24) m.w24.setSkin({ radius: clampNum(Math.round(val), 0, 28) }); break; }
        case 'cGrad': { if (m.w24) m.w24.setSkin({ gradK: clampNum(Math.round(val), 0, 100) }); break; }
        case 'cGradAnim': { if (m.w24) m.w24.setSkin({ gradAnim: !!val }); break; }
        case 'cReset': {
          if (m.w24) m.w24.setSkin({ master: 100, alpha: 0.55, borderOn: true, borderStrength: 28, blur: 14, radius: 14, gradK: 65, gradAnim: false });
          if (m.w27 && m.w27.setVisibility) m.w27.setVisibility(45);
          toastMsg('已恢复卡片外观默认');
          break;
        }
        /* ===== 互动设置（W73 主代理补接：原片段漏了这 5 个开关的 applyCtl 分支） ===== */
        case 'hoverReveal': {
          S.inter.hoverReveal = !!val;
          saveState(!!final);
          applyInter();
          break;
        }
        case 'clickCycle': {
          S.inter.clickCycle = !!val;
          saveState(!!final);
          break;
        }
        case 'uiTrans': {
          if (m.perf && typeof m.perf.setItem === 'function') m.perf.setItem('uiTrans', !!val);
          else { try{ if (typeof window.setUiTransAnim === 'function') window.setUiTransAnim(!!val); else if (typeof setUiTransAnim === 'function') setUiTransAnim(!!val); }catch(e){} }
          break;
        }
        case 'decoAnim': {
          if (m.perf && typeof m.perf.setItem === 'function') m.perf.setItem('anim', !!val);
          break;
        }
        case 'homeFx': {
          if (m.perf && typeof m.perf.setItem === 'function') m.perf.setItem('homeFx', !!val);
          break;
        }
        default: break;
      }
    }catch(e){ logErr('applyCtl:' + name, e); }
  }
  function scheduleApply(k, val){
    pendApply[k] = val;
    if (k === 'dim') updateOut(k, val);
    if (!thrTimer){
      thrTimer = setTimeout(function(){
        thrTimer = 0;
        var keys = Object.keys(pendApply);
        var vals = {};
        keys.forEach(function(kk){ vals[kk] = pendApply[kk]; });
        pendApply = {};
        keys.forEach(function(kk){ applyCtl(kk, vals[kk], false); });
      }, 45);
    }
  }

  /* ------------------------------ 面板 HTML ------------------------------ */
  function fxOptsHtml(cur, allowAuto, kind){
    try{ var api = window.__bmLayers; if (api && api.fxOptionsHtml) return api.fxOptionsHtml(cur || '', !!allowAuto, kind); }catch(e){}
    try{ if (typeof window.layerFxOptionsHtml === 'function') return window.layerFxOptionsHtml(cur || '', !!allowAuto, kind); }catch(e){}
    var h = allowAuto ? '<option value="auto_mix">自动轮换（每 20 秒换一款）</option>' : '';
    try{
      var api2 = window.__bmLayers;
      var cats = (api2 && api2.fxCats) ? api2.fxCats() : ((typeof window.fxCats === 'function') ? window.fxCats() : []);
      var names = (api2 && api2.fxNames) ? api2.fxNames() : (window.FX_NAMES || {});
      for (var i = 0; i < cats.length; i++){
        h += '<optgroup label="' + esc(cats[i].label) + '">';
        for (var j = 0; j < cats[i].ids.length; j++){
          var id = cats[i].ids[j];
          h += '<option value="' + esc(id) + '">' + esc(names[id] || id) + '</option>';
        }
        h += '</optgroup>';
      }
    }catch(e){}
    return h;
  }
  function blendOptsHtml(cur){
    try{ var api = window.__bmLayers; if (api && api.blendOptionsHtml) return api.blendOptionsHtml(cur || 'screen'); }catch(e){}
    try{ if (typeof window.bgFxBlendOptionsHtml === 'function') return window.bgFxBlendOptionsHtml(cur || 'screen'); }catch(e){}
    var opts = [['screen','滤色叠加（默认）'],['difference','反色差值'],['exclusion','柔和反色'],['lighten','变亮融合'],['overlay','柔光融合'],['normal','普通透明']];
    return opts.map(function(o){ return '<option value="' + o[0] + '"' + (o[0] === cur ? ' selected' : '') + '>' + esc(o[1]) + '</option>'; }).join('');
  }
  function presetsHtml(){
    var h = '<option value="auto">自动推荐（按画面场景）</option>';
    try{
      var ps = M().sa && M().sa.getPresets ? M().sa.getPresets() : null;
      if (ps && typeof ps === 'object'){
        var keys = Object.keys(ps);
        for (var i = 0; i < keys.length; i++){
          var p = ps[keys[i]] || {};
          h += '<option value="' + esc(keys[i]) + '">' + esc(p.label || keys[i]) + '</option>';
        }
      }
    }catch(e){}
    return h;
  }
  function rowRange(ctl, label, min, max, step, unit, id, tag, attrs){
    return '<div class="w73-row"' + (attrs ? ' ' + attrs : '') + '>' +
      '<label class="w73-row-l" for="' + id + '">' + label + (tag ? '<em class="w73-tag g">' + tag + '</em>' : '') + '</label>' +
      '<input class="w73-rng" id="' + id + '" type="range" min="' + min + '" max="' + max + '" step="' + (step || 1) + '" data-w73-ctl="' + ctl + '" aria-label="' + esc(label) + '">' +
      '<output class="w73-val" data-w73-out="' + ctl + '">' + (unit || '') + '</output>' +
      '</div>';
  }
  function rowSw(ctl, label, tag, attrs){
    return '<div class="w73-row"' + (attrs ? ' ' + attrs : '') + '>' +
      '<span class="w73-row-l">' + label + (tag ? '<em class="w73-tag g">' + tag + '</em>' : '') + '</span>' +
      '<label class="w73-sw"><input type="checkbox" data-w73-ctl="' + ctl + '" aria-label="' + esc(label.replace(/<[^>]+>/g, '')) + '"><i></i></label>' +
      '</div>';
  }

  function buildPanel(){
    if (built || !document.body) return panel;
    panel = document.createElement('div');
    panel.id = 'w73AppearPop';
    panel.className = 'w73-pop';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', '外观：特效 · 布局 · 文字美术');
    panel.setAttribute('aria-hidden', 'true');
    panel.setAttribute('data-w73-scope', S.scope);
    var html = ''
      + '<div class="w73-head">'
      +   '<div class="w73-title"><span class="w73-title-ic">🎛</span><span>外观</span><span class="w73-title-sub">特效 · 布局 · 文字美术</span></div>'
      +   '<button id="w73AppearClose" class="w73-x" type="button" title="关闭 (Esc)" aria-label="关闭">×</button>'
      + '</div>'
      + '<div class="w73-tabs" role="tablist" aria-label="外观分区">'
      +   '<button class="w73-tab on" type="button" role="tab" data-w73-tab="fx" aria-selected="true"><span class="w73-tab-ic">✦</span>特效</button>'
      +   '<button class="w73-tab" type="button" role="tab" data-w73-tab="layout" aria-selected="false"><span class="w73-tab-ic">▦</span>布局与文字美术</button>'
      + '</div>'
      + '<div class="w73-body" id="w73AppearBody">'
      /* ================= 页签 1：特效 ================= */
      +   '<div class="w73-pane on" data-w73-pane="fx">'
      +     '<div class="w73-scopebar" role="group" aria-label="作用范围">'
      +       '<span class="w73-scope-lb">作用范围</span>'
      +       '<button class="w73-scope-btn on" type="button" data-w73-scope="home">首页</button>'
      +       '<button class="w73-scope-btn" type="button" data-w73-scope="ktv">舞台 · K歌/屏保/桌面/大屏MV</button>'
      +     '</div>'
      +     '<div class="w73-scope-hint" id="w73ScopeHint"></div>'
      /* ---- L0–L1 背景层 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">L0–L1</span><span class="w73-sec-t">背景层 · 画面 / 模糊 / 遮罩</span><span class="w73-sec-d">底图在最下层，遮罩压在其上</span></div>'
      +       '<div class="w73-sec-b">'
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlMvMode">背景画面</label>'
      +           '<select class="w73-sel" id="w73CtlMvMode" data-w73-ctl="mvMode" aria-label="背景画面">'
      +             '<option value="off">关闭（纯色 / 壁纸底）</option>'
      +             '<option value="mvblur">毛玻璃视频</option>'
      +             '<option value="mv">清晰视频</option>'
      +           '</select></div>'
      +         rowRange('vidBlur', '视频模糊', 0, 40, 1, 'px', 'w73CtlVidBlur')
      +         '<div class="w73-note" data-w73-only="home">首页：写 W1 <code>bgBlur</code> → <code>#bgVideo</code> filter（W1 内联 !important 是唯一真源）。</div>'
      +         '<div class="w73-note" data-w73-only="ktv">K歌：写 <code>fxLayers.mvBlur</code> → <code>#fxStage --fx-bg-blur</code>（仅「毛玻璃视频」生效；本模块会压住 W27 用首页 bgBlur 覆盖该变量的旧行为）。</div>'
      +         rowRange('dim', '变暗遮罩', 0, 90, 1, '%', 'w73CtlDim')
      +         '<div class="w73-note" data-w73-only="home">首页：<code>#w73HomeDim</code>（z0，位于壁纸/视频之上、特效画布之下）。</div>'
      +         '<div class="w73-note" data-w73-only="ktv">K歌：<code>#w73FxDim</code>（#fxStage 内 z0，压住视频/壁纸、位于特效画布之下）。</div>'
      +         rowRange('bgVis', '背景可见度', 0, 100, 1, '%', 'w73CtlBgVis', '全局')
      +         '<div class="w73-note">全局·<b>卡片与面板透出度</b>：W27 → W1 <code>cardBg=100-值</code> → <code>--bm-w29-panel-k</code>，100 = 完全露出背景。</div>'
      +         rowRange('glassBlur', '毛玻璃', 0, 40, 1, 'px', 'w73CtlGlass', '全局')
      +         '<div class="w73-note">全局·卡片/面板玻璃模糊：W24 <code>--bm-ui-card-blur</code>（与 W1 <code>cardBlur</code> 事件桥接，同一状态）。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- L2 背景特效 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">L2</span><span class="w73-sec-t">背景特效</span><span class="w73-sec-d">#bgFx（首页）/ #fxBgArtCanvas（K歌）</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowSw('bgFxOn', '启用背景特效')
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlBgFxStyle">款式</label><select class="w73-sel" id="w73CtlBgFxStyle" data-w73-ctl="bgFxStyle" aria-label="背景特效款式">' + fxOptsHtml('', false, 'bg') + '</select></div>'
      +         rowRange('bgFxAlpha', '浓度', 10, 100, 1, '%', 'w73CtlBgFxAlpha')
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlBgBlend">混合模式</label><select class="w73-sel" id="w73CtlBgBlend" data-w73-ctl="bgBlend" aria-label="混合模式">' + blendOptsHtml('') + '</select></div>'
      +         '<div class="w73-note">写 <code>' + 'layers_main' + '</code>/<code>layers_fx</code> 的 <code>bgFxOn / bgFxStyle / bgFxAlpha / bgBlend</code>；混合模式仅在引擎真正支持的 6 种（screen / difference / exclusion / lighten / overlay / normal）中选。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- L3 环绕特效 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">L3</span><span class="w73-sec-t">环绕频谱特效</span><span class="w73-sec-d">#coverFx（首页）/ #fxCanvas（K歌）</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowSw('ringOn', '启用环绕特效')
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlRingStyle">款式</label><select class="w73-sel" id="w73CtlRingStyle" data-w73-ctl="ringStyle" aria-label="环绕特效款式">' + fxOptsHtml('', true, 'ring') + '</select></div>'
      +         rowRange('ringLen', '律动长度', 12, 90, 1, '', 'w73CtlRingLen')
      +         '<div class="w73-note">环绕款式下拉列出引擎 <code>FX_NAMES</code> 全部真正可绘制的款式（首页 <code>drawRingOn</code> 与 K歌 <code>drawStageFx</code> 均支持全量，并不限于旧面板白名单 13 款）。环绕律动本身按鼓点自动打拍（无需另开开关）；暂停/无音频时静止。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- 动次打次 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">律动</span><span class="w73-sec-t">动次打次（封面律动）</span><span class="w73-sec-d">W21 · 按场景独立</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowSw('beatOn', '启用动次打次')
      +         rowRange('beatStrength', '强度', 0, 100, 1, '%', 'w73CtlBeatStrength')
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlBeatMode">节拍来源</label><select class="w73-sel" id="w73CtlBeatMode" data-w73-ctl="beatMode" aria-label="节拍来源"><option value="tempo">跟歌曲节拍（识别一次 BPM，最省电）</option><option value="audio">跟低音 / 全频谱响度（实时检测）</option></select></div>'
      +         rowSw('beatSync', '首页与K歌共用一套参数', '共享')
      +         '<div class="w73-note">开启「启用动次打次」＝封面（纯封面 / 黑胶唱片 / CD 镜面都生效）随拍点胀缩 + 拍桌式震颤；同时环绕会与封面共用同一拍点包络（更齐）。「节拍来源」：跟歌曲节拍＝先识别本曲 BPM/相位，再按固定节拍出拍（识别后不再读频谱，最省电、更稳）；跟低音/全频谱＝实时检测每个鼓点。强度控制振幅（0% 最轻，100% 最强）。读写 <code>__bmCoverFxW21.getScenePrefs(\'home\'|\'fs\')</code> / <code>setScenePrefs</code>；默认两场景各自独立。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- L4 封面 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">L4</span><span class="w73-sec-t">封面</span><span class="w73-sec-d">#coverWrap（首页）/ .fxs-cover（K歌）</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowSw('coverOn', '显示封面')
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlCoverStyle">封面形态</label><select class="w73-sel" id="w73CtlCoverStyle" data-w73-ctl="coverStyle" aria-label="封面形态">'
      +           '<option value="plain">纯封面（方）</option><option value="vinyl">黑胶唱片</option><option value="cd">CD 镜面</option>'
      +         '</select></div>'
      +         '<div class="w73-note">写 <code>coverOn / coverStyle</code>（引擎仅支持 plain / vinyl / cd 三态）。尺寸与位置由自动挡预设（K歌）/ 卡片几何（首页）决定，不在此重复提供。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- 自动挡（仅 K歌） ---- */
      +     '<div class="w73-sec" data-w73-only="ktv">'
      +       '<div class="w73-sec-h"><span class="w73-layer">AUTO</span><span class="w73-sec-t">自动挡（K歌 · 全屏舞台）</span><span class="w73-sec-d">W18 / StageAuto / W15E</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowSw('autoMaster', '自动挡总开关')
      +         '<div class="w73-row"><label class="w73-row-l" for="w73CtlAutoPreset">场景预设</label><select class="w73-sel" id="w73CtlAutoPreset" data-w73-ctl="autoPreset" aria-label="场景预设">' + presetsHtml() + '</select></div>'
      +         '<div class="w73-row"><span class="w73-row-l">自动强度</span><div class="w73-seg" role="group" aria-label="自动强度">'
      +           '<button type="button" data-w73-act="intensity" data-v="0">柔和</button>'
      +           '<button type="button" data-w73-act="intensity" data-v="1">标准</button>'
      +           '<button type="button" data-w73-act="intensity" data-v="2">强</button>'
      +         '</div></div>'
      +         '<div class="w73-row"><span class="w73-row-l">分项托管<em class="w73-tag">亮=自动</em></span><div class="w73-chips">'
      +           '<button type="button" class="w73-chip" data-w73-act="part" data-w73-part="cover"><i class="w73-dot"></i>封面</button>'
      +           '<button type="button" class="w73-chip" data-w73-act="part" data-w73-part="ring"><i class="w73-dot"></i>环绕</button>'
      +           '<button type="button" class="w73-chip" data-w73-act="part" data-w73-part="bgfx"><i class="w73-dot"></i>背景</button>'
      +           '<button type="button" class="w73-chip" data-w73-act="part" data-w73-part="lyric"><i class="w73-dot"></i>歌词</button>'
      +         '</div></div>'
      +         '<div class="w73-stat" id="w73AutoStat">读取中…</div>'
      +         '<div class="w73-btnrow"><button type="button" class="w73-btn acc wide" data-w73-act="autoReset">恢复自动 · 清除全部手动锁</button></div>'
      +         '<div class="w73-note">在 K歌 范围改环绕/背景/封面/背景画面时，若该组仍由自动挡托管，会自动改为「手动」锁定该组，不再被自动挡改回；点上方按钮一键恢复。</div>'
      +       '</div>'
      +     '</div>'
      +     '<div class="w73-note" data-w73-only="home" style="padding:2px 4px 8px">首页特效为手动直控（<code>layers_main</code> + W1/W21(home)），不使用自动挡；自动挡只作用于 K歌 / 全屏舞台（切到「K歌 · 全屏舞台」可调）。</div>'
      +     '<div class="w73-btnrow"><button type="button" class="w73-btn wide" data-w73-act="resetScope">恢复当前范围特效默认（不影响另一范围）</button></div>'
      +   '</div>'
      /* ================= 页签 2：布局与文字美术 ================= */
      +   '<div class="w73-pane" data-w73-pane="layout">'
      /* ---- W47/W81 统一颜色（情绪色唯一入口） ---- */
      +     '<div class="w73-sec" id="w81ColorSec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">颜色</span><span class="w73-sec-t">统一颜色 · 情绪色</span><span class="w73-sec-d">一处调色：进度条 / 播放按钮 / 歌词 / 环形特效 全站同步</span></div>'
      +       '<div class="w73-sec-b">'
      +         '<div class="w73-row"><span class="w73-row-l">配色来源</span><div class="w73-chips" id="w81ColorModes">'
      +           '<button type="button" class="w73-chip" data-w81-color-mode="theme">跟随主题</button>'
      +           '<button type="button" class="w73-chip" data-w81-color-mode="mood">随歌情绪</button>'
      +           '<button type="button" class="w73-chip" data-w81-color-mode="auto">自动色调</button>'
      +           '<button type="button" class="w73-chip" data-w81-color-mode="custom">自定义</button>'
      +         '</div></div>'
      +         '<div class="w73-row"><span class="w73-row-l">主色选择</span><div class="w81-swatches" id="w81ColorPresets">'
      +           '<button type="button" class="w81-sw" data-w81-hex="#fb7299" title="星夜粉 #fb7299" style="background:#fb7299"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#ff7eb3" title="樱粉 #ff7eb3" style="background:#ff7eb3"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#b98bff" title="紫罗兰 #b98bff" style="background:#b98bff"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#5ef2ff" title="冰青 #5ef2ff" style="background:#5ef2ff"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#4a86ff" title="海蓝 #4a86ff" style="background:#4a86ff"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#3ddc97" title="薄荷 #3ddc97" style="background:#3ddc97"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#f3a24b" title="暖金 #f3a24b" style="background:#f3a24b"></button>'
      +           '<button type="button" class="w81-sw" data-w81-hex="#ff2e46" title="绯红 #ff2e46" style="background:#ff2e46"></button>'
      +           '<input type="color" id="w81ColorPick" value="#fb7299" title="自定义主色" aria-label="自定义主色">'
      +         '</div></div>'
      +         '<div class="w73-row"><span class="w73-row-l">当前颜色</span><div class="w81-cur">'
      +           '<span class="w81-chip"><i id="w81SwAcc"></i>主色 <b id="w81SwAccT">--</b></span>'
      +           '<span class="w81-chip"><i id="w81SwAcc2"></i>副色 <b id="w81SwAcc2T">--</b></span>'
      +           '<span class="w81-chip"><i id="w81SwInv"></i>反色 <b id="w81SwInvT">--</b></span>'
      +         '</div></div>'
      +         '<div class="w73-note">主色 / 副色 / 反色（同一主色色轮 +180°）由唯一模块 <code>window.__bmUniColor</code> 计算并写入 <code>--bm-accent / -2 / -inv</code>：进度条、播放按钮、歌词填色（情绪色=主色→副色渐变，情绪色反色=反色）、环形频谱与面板高亮全部同源联动。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- 卡片显隐 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">卡片</span><span class="w73-sec-t">首页卡片显隐</span><span class="w73-sec-d">隐藏 = 内联 display:none!important</span></div>'
      +       '<div class="w73-sec-b">'
      +         '<div class="w73-row"><span class="w73-row-l">封面卡<em class="w73-tag g">#coverStage</em></span><label class="w73-sw"><input type="checkbox" data-w73-card="cover" aria-label="封面卡"><i></i></label></div>'
      +         '<div class="w73-row"><span class="w73-row-l">歌词卡<em class="w73-tag g">#lyricBox</em></span><label class="w73-sw"><input type="checkbox" data-w73-card="lyric" aria-label="歌词卡"><i></i></label></div>'
      +         '<div class="w73-row"><span class="w73-row-l">队列 / 歌单<em class="w73-tag g">#pmStageQueue</em></span><label class="w73-sw"><input type="checkbox" data-w73-card="queue" aria-label="队列卡"><i></i></label></div>'
      +         '<div class="w73-row"><span class="w73-row-l">评论区<em class="w73-tag g">#cmDrawer</em></span><label class="w73-sw"><input type="checkbox" data-w73-card="comments" aria-label="评论区"><i></i></label></div>'
      +         '<div class="w73-row"><span class="w73-row-l">监控卡<em class="w73-tag g">#bmW15Card</em></span><label class="w73-sw"><input type="checkbox" data-w73-card="monitor" aria-label="监控卡"><i></i></label></div>'
      +         '<div class="w73-note">显隐状态存 <code>bm_w73_appear_v1.cards</code>；关闭后对应节点不删除、可随时恢复。监控卡 / 独立评论卡仅在画板（布局模板）模式下存在。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- 布局模板 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">布局</span><span class="w73-sec-t">布局模板</span><span class="w73-sec-d">W22 __bmBoard</span></div>'
      +       '<div class="w73-sec-b">'
      +         '<div class="w73-row"><span class="w73-row-l">快速切换</span><div class="w73-chips">'
      +           '<button type="button" class="w73-chip" data-w73-act="tpl" data-v="trio-col">三列</button>'
      +           '<button type="button" class="w73-chip" data-w73-act="tpl" data-v="grid2x2">四宫格</button>'
      +           '<button type="button" class="w73-chip" data-w73-act="tpl" data-v="duo-h">左右两栏</button>'
      +           '<button type="button" class="w73-chip" data-w73-act="tpl" data-v="single">单卡</button>'
      +         '</div></div>'
      +         '<div class="w73-btnrow">'
      +           '<button type="button" class="w73-btn" data-w73-act="tplReset">恢复默认布局（退出画板）</button>'
      +           '<button type="button" class="w73-btn" data-w73-act="tplFull">打开完整布局面板…</button>'
      +         '</div>'
      +         '<div class="w73-note">点模板即进入画板并套用（写入 W22 <code>__bmBoard.setTpl</code>）；「完整布局面板」打开生产原生的 <code>#bmW22BoardPop</code>（含列宽/顺序/内容等全部能力）。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- L5 文字美术 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">L5</span><span class="w73-sec-t">文字美术 · 歌词</span><span class="w73-sec-d">W72Fix3 面板（字号 / 换句动效 / 颜色描边 / 注音译文）</span></div>'
      +       '<div class="w73-sec-b">'
      +         '<div class="w73-btnrow">'
      +           '<button type="button" class="w73-btn acc" data-w73-act="openLyrLook">歌词外观（字号·动效·描边）</button>'
      +           '<button type="button" class="w73-btn" data-w73-act="openLyrPhon">注音 · 译文对照</button>'
      +           '<button type="button" class="w73-btn" data-w73-act="openLyrGen">歌词内容生成</button>'
      +           '<button type="button" class="w73-btn" data-w73-act="stageLyrBar">舞台歌词工具栏</button>'
      +         '</div>'
      +         '<div class="w73-note">前三项打开 W72 原生歌词美术面板（关闭本面板后打开，避免叠层）；「舞台歌词工具栏」仅在 K歌 / 全屏舞台打开时可用。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- L6 卡片外观 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">L6</span><span class="w73-sec-t">卡片外观与透明度</span><span class="w73-sec-d">全局 · W24 --bm-ui-card-*</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowRange('cDisplay', '卡片不透明度', 0, 100, 1, '%', 'w73CtlCDisplay')
      +         rowRange('cMaster', '总显示强度', 0, 100, 1, '%', 'w73CtlCMaster')
      +         rowRange('cBlur', '玻璃模糊', 0, 40, 1, 'px', 'w73CtlCBlur')
      +         rowRange('cBorder', '边框强度', 0, 100, 1, '%', 'w73CtlCBorder')
      +         rowRange('cRadius', '圆角', 0, 28, 1, 'px', 'w73CtlCRadius')
      +         rowRange('cGrad', '卡片渐变', 0, 100, 1, '%', 'w73CtlCGrad')
      +         rowSw('cGradAnim', '渐变流动动画')
      +         '<div class="w73-btnrow"><button type="button" class="w73-btn" data-w73-act="cReset">恢复卡片外观默认</button></div>'
      +         '<div class="w73-note">「卡片不透明度」与「背景可见度」互为倒数（同一真源 <code>--bm-w29-panel-k</code>）；其余写 <code>__bmCardsUIW24.setSkin()</code> → <code>--bm-ui-card-alpha / -blur / -border-alpha / -radius / --bm-ui-grad-k</code>。</div>'
      +       '</div>'
      +     '</div>'
      /* ---- 互动设置 ---- */
      +     '<div class="w73-sec">'
      +       '<div class="w73-sec-h"><span class="w73-layer">互动</span><span class="w73-sec-t">互动设置</span><span class="w73-sec-d">全部对应真实存在的交互逻辑</span></div>'
      +       '<div class="w73-sec-b">'
      +         rowSw('hoverReveal', '悬停封面才显示操作键', '关闭=常显')
      +         rowSw('clickCycle', '点击封面切换形态', '方→黑胶→CD')
      +         rowSw('uiTrans', '切换过渡动画')
      +         rowSw('decoAnim', '界面装饰动效')
      +         rowSw('homeFx', '首页特效画布动效')
      +         '<div class="w73-note">① 常显 = 给主卡片持续挂 <code>bm-w3-reveal</code>（与 W3 悬停展开同一套样式）；② 关闭后拦截 <code>#coverWrap</code> 的 click/Enter；③④⑤ 走生产 <code>setUiTransAnim</code> 与性能面板 <code>__bmPerfHw.setItem(\'uiTrans\'|\'anim\'|\'homeFx\')</code>。生产没有「首页空闲无 UI」功能，故未列。</div>'
      +       '</div>'
      +     '</div>'
      +   '</div>'
      + '</div>'
      + '<div class="w73-foot"><span class="w73-foot-hint">改动即时生效并写入各自模块的持久化</span><span class="w73-foot-ver">W73 · 外观 v1.0</span></div>';
    panel.innerHTML = html;
    document.body.appendChild(panel);
    built = true;
    bindPanel();
    return panel;
  }

  function bindPanel(){
    panel.addEventListener('input', function(e){
      var t = e.target;
      if (!t || t.type !== 'range' || !t.getAttribute) return;
      var k = t.getAttribute('data-w73-ctl');
      if (k) scheduleApply(k, t.value);
    });
    panel.addEventListener('change', function(e){
      var t = e.target;
      if (!t || !t.getAttribute) return;
      var k = t.getAttribute('data-w73-ctl');
      if (k){
        applyCtl(k, t.type === 'checkbox' ? t.checked : t.value, true);
        if (k === 'dim') updateOut(k, t.value);
        scheduleSync(30);
        return;
      }
      var ck = t.getAttribute('data-w73-card');
      if (ck && S.cards.hasOwnProperty(ck)){
        S.cards[ck] = !!t.checked;
        saveState(true);
        applyCards();
      }
    });
    panel.addEventListener('click', function(e){
      var t = e.target && e.target.closest ? e.target : null;
      if (!t) return;
      var tabBtn = t.closest('[data-w73-tab]');
      if (tabBtn){ setTab(tabBtn.getAttribute('data-w73-tab')); return; }
      var scBtn = t.closest('[data-w73-scope]');
      if (scBtn){ setScope(scBtn.getAttribute('data-w73-scope')); return; }
      if (t.closest('#w73AppearClose')){ close(); return; }
      var act = t.closest('[data-w73-act]');
      if (act){ doAct(act.getAttribute('data-w73-act'), act); return; }
    });
    panel.addEventListener('pointerdown', function(e){ e.stopPropagation(); });
  }

  function setTab(tab){
    if (tab !== 'fx' && tab !== 'layout') return;
    S.tab = tab;
    saveState(false);
    var body = byId('w73AppearBody'); if (body) body.scrollTop = 0;
    syncAll();
  }
  function setScope(scope){
    if (scope !== 'home' && scope !== 'ktv') return;
    S.scope = scope;
    saveState(false);
    syncAll();
  }

  function doAct(name, el){
    var m = M();
    try{
      switch(name){
        case 'tpl': {
          var v = el.getAttribute('data-v');
          if (m.board && m.board.setTpl) m.board.setTpl(v);
          toastMsg('已套用布局模板：' + (el.textContent || v));
          setTimeout(function(){ try{ syncAll(); close(); }catch(e){} }, 80);
          break;
        }
        case 'tplReset': {
          if (m.board && m.board.reset) m.board.reset();
          toastMsg('已恢复默认布局');
          setTimeout(function(){ try{ syncAll(); close(); }catch(e){} }, 80);
          break;
        }
        case 'tplFull': {
          close();
          setTimeout(function(){ try{ if (typeof window.__w73BoardOpenOrig === 'function') window.__w73BoardOpenOrig(); }catch(e){} }, 60);
          break;
        }
        case 'intensity': {
          applyCtl('intensity', el.getAttribute('data-v'), true);
          scheduleSync(60);
          break;
        }
        case 'part': {
          var p = el.getAttribute('data-w73-part');
          if (m.sa && m.sa.setPartAuto){
            var cur = m.sa.isPartAuto ? !!m.sa.isPartAuto(p) : true;
            m.sa.setPartAuto(p, !cur);
          }
          scheduleSync(260);
          break;
        }
        case 'autoReset': {
          applyCtl('autoReset', 1, true);
          scheduleSync(450);
          break;
        }
        case 'resetScope': {
          resetScope();
          break;
        }
        case 'cReset': {
          applyCtl('cReset', 1, true);
          scheduleSync(80);
          break;
        }
        case 'openLyrLook': {
          close();
          setTimeout(function(){ try{ window.__w72Fix3 && window.__w72Fix3.open('look'); }catch(e){} }, 60);
          break;
        }
        case 'openLyrPhon': {
          close();
          setTimeout(function(){ try{ window.__w72Fix3 && window.__w72Fix3.open('phontr'); }catch(e){} }, 60);
          break;
        }
        case 'openLyrGen': {
          close();
          setTimeout(function(){ try{ window.__w72Fix3 && window.__w72Fix3.open('gen'); }catch(e){} }, 60);
          break;
        }
        case 'stageLyrBar': {
          var ok = false;
          try{ ok = (typeof window.hpKind === 'function') && !!window.hpKind(); }catch(e){}
          if (ok){
            close();
            setTimeout(function(){ try{ window.openSharedLyrTools && window.openSharedLyrTools(true); }catch(e){} }, 60);
          } else {
            toastMsg('先打开 K歌 或全屏舞台，再使用舞台歌词工具栏');
          }
          break;
        }
        default: break;
      }
    }catch(e){ logErr('doAct:' + name, e); }
  }

  function resetScope(){
    var scope = S.scope, m = M();
    try{
      if (scope === 'ktv'){
        lockKtv('ring'); lockKtv('bgfx'); lockKtv('cover'); lockKtv('stageBg');
        var l = L('ktv');
        if (l){
          l.coverOn = true; l.coverStyle = 'plain';
          l.wpBg = false; l.mvOn = true; l.mvMode = 'mv'; l.mvBlur = 0;
          l.bgFxOn = false; l.bgFxStyle = 'wmp_bars_waves'; l.bgFxAlpha = 65; l.bgBlend = 'screen';
          l.ringLen = 36;
          saveApply('ktv');
        }
        ktvSetRing('off');
        ktvSetStageBg('mv');
        try{ if (m.w15 && m.w15.setManual) m.w15.setManual('ringLen', { on: true, value: 36 }); }catch(e){}
        S.dim.ktv = 0; ensureDims(); saveState(false);
      } else {
        var lh = L('home');
        if (lh){
          lh.coverOn = true; lh.coverStyle = 'plain';
          lh.mvOn = false; lh.mvMode = 'mvblur';
          lh.bgFxOn = false; lh.bgFxStyle = 'wmp_bars_waves'; lh.bgFxAlpha = 65; lh.bgBlend = 'screen';
          lh.ringOn = false; lh.ringStyle = 'wmp_bars_waves'; lh.ringLen = 36;
          saveApply('home');
        }
        try{ if (m.w21) m.w21.setScenePrefs('home', { enabled: false, strength: 0.4 }); }catch(e){}
        S.dim.home = 0; ensureDims(); saveState(false);
      }
      toastMsg('已恢复「' + (scope === 'ktv' ? '舞台 · K歌/屏保/桌面/大屏MV' : '首页') + '」特效默认');
      setTimeout(function(){ try{ syncAll(); }catch(e){} }, 260);
    }catch(e){ logErr('resetScope', e); }
  }

  /* ------------------------------ 自动挡状态行 ------------------------------ */
  function autoStatHtml(V){
    var g = V.autoInfo || {};
    var on = v => v ? '<span class="on">自动</span>' : '<span class="off">手动</span>';
    var pa = V.partAuto || {};
    var lbl = g.presetLabel || g.preset || '';
    if (!lbl && V.autoPreset && V.autoPreset !== 'auto'){
      try{ var ps = M().sa && M().sa.getPresets ? M().sa.getPresets() : null; if (ps && ps[V.autoPreset]) lbl = ps[V.autoPreset].label || V.autoPreset; }catch(e){}
    }
    if (V.autoPreset === 'auto' || !lbl) lbl = '自动推荐' + (g.preset && g.preset !== 'auto' ? '（当前：' + g.preset + '）' : (V.autoPreset === 'auto' ? '' : lbl));
    var master = V.autoMaster !== false;
    var stOn50 = false, liveLbl50 = '';
    try{
      var sEl50 = document.getElementById('fxStage');
      stOn50 = !!(sEl50 && sEl50.classList.contains('on'));
      var gd50 = (window.__bmStageAuto && typeof window.__bmStageAuto.getStageDecision === 'function') ? window.__bmStageAuto.getStageDecision() : null;
      liveLbl50 = gd50 ? (gd50.layoutLabel || gd50.presetLabel || gd50.layout || '') : '';
    }catch(e){}
    return '自动挡：' + (master ? '<span class="on">开</span>' : '<span class="off">已关闭（手动直控）</span>')
      + ' · 预设：<b>' + esc(lbl) + '</b>'
      + '<br>分项托管：封面 ' + on(pa.cover !== false) + ' · 环绕 ' + on(pa.ring !== false) + ' · 背景 ' + on(pa.bgfx !== false) + ' · 歌词 ' + on(pa.lyric !== false)
      + '<br>当前生效：' + (stOn50 ? '<span class="on">舞台/屏保已开</span> ' + esc(liveLbl50 || lbl) : '<span class="off">舞台未打开</span>（进入 K歌 / 屏保 / 大屏时立即按此预设生效）');
  }

  var HINT_HOME = '当前编辑：<b>首页</b> <code>#bgVideo · #bgFx · #coverFx · #coverWrap</code>（layers_main / W1 / W21(home)）— 手动直控，不受自动挡覆盖。';
  var HINT_KTV = '当前编辑：<b>舞台 · K歌/屏保/桌面/大屏MV</b> <code>#fxStage / #mvWin · #fxBgVideo · #fxBgArtCanvas · #fxCanvas</code>（layers_fx / W15E / StageAuto）— 与首页隔离；自动挡托管的分项被手动修改时会自动锁定为手动。';

  /* ------------------------------ 同步 UI ------------------------------ */
  function syncAll(){
    try{
      if (!panel || !built) return;
      var V = readState();
      /* 页签 / 范围 */
      var q = function(s){ return panel.querySelectorAll(s); };
      var tabs = q('.w73-tab');
      for (var i = 0; i < tabs.length; i++){ var onT = tabs[i].getAttribute('data-w73-tab') === S.tab; tabs[i].classList.toggle('on', onT); tabs[i].setAttribute('aria-selected', onT ? 'true' : 'false'); }
      var panes = q('.w73-pane');
      for (var j = 0; j < panes.length; j++) panes[j].classList.toggle('on', panes[j].getAttribute('data-w73-pane') === S.tab);
      panel.setAttribute('data-w73-scope', S.scope);
      var sbs = q('.w73-scope-btn');
      for (var k = 0; k < sbs.length; k++) sbs[k].classList.toggle('on', sbs[k].getAttribute('data-w73-scope') === S.scope);
      var hint = byId('w73ScopeHint');
      if (hint) hint.innerHTML = S.scope === 'ktv' ? HINT_KTV : HINT_HOME;

      /* 特效控件 */
      setCtl('bgVis', V.bgVis); setCtl('vidBlur', V.vidBlur); setCtl('dim', V.dim); setCtl('glassBlur', V.glassBlur);
      setCtl('mvMode', V.mvMode);
      setCtl('bgFxOn', V.bgFxOn); setCtl('bgFxStyle', V.bgFxStyle); setCtl('bgFxAlpha', V.bgFxAlpha); setCtl('bgBlend', V.bgBlend);
      setCtl('ringOn', V.ringOn); setCtl('ringStyle', V.ringStyle); setCtl('ringLen', V.ringLen);
      setCtl('beatOn', V.beatOn); setCtl('beatStrength', V.beatStrength); setCtl('beatSync', V.beatSync); setCtl('beatMode', V.beatMode);
      setCtl('coverOn', V.coverOn); setCtl('coverStyle', V.coverStyle);

      /* 自动挡 */
      if (V.autoMaster !== undefined) setCtl('autoMaster', V.autoMaster);
      setCtl('autoPreset', V.autoPreset || 'auto');
      var ints = q('[data-w73-act="intensity"]');
      for (var a = 0; a < ints.length; a++) ints[a].classList.toggle('on', Number(ints[a].getAttribute('data-v')) === Number(V.intensity));
      var parts = q('[data-w73-part]');
      for (var b = 0; b < parts.length; b++){
        var pk = parts[b].getAttribute('data-w73-part');
        var autoOn = !(V.partAuto && V.partAuto[pk] === false);
        parts[b].classList.toggle('on', autoOn);
        if (autoOn) parts[b].removeAttribute('data-w73-off'); else parts[b].setAttribute('data-w73-off', '1');
      }
      var ast = byId('w73AutoStat');
      if (ast && S.scope === 'ktv') ast.innerHTML = autoStatHtml(V);

      /* 卡片显隐 */
      var cbs = q('[data-w73-card]');
      for (var c = 0; c < cbs.length; c++){
        var ck = cbs[c].getAttribute('data-w73-card');
        if (cbs[c] !== document.activeElement && cbs[c].checked !== !!S.cards[ck]) cbs[c].checked = !!S.cards[ck];
      }
      /* 布局模板 */
      var activeTpl = (V.board && V.board.active) ? (V.board.tpl || '') : '';
      var tpls = q('[data-w73-act="tpl"]');
      for (var d = 0; d < tpls.length; d++) tpls[d].classList.toggle('on', tpls[d].getAttribute('data-v') === activeTpl);
      /* 卡片外观 */
      if (V.skin){
        setCtl('cDisplay', V.cDisplay);
        setCtl('cMaster', Math.round(V.skin.master));
        setCtl('cBlur', Math.round(V.skin.blur));
        setCtl('cBorder', Math.round((V.skin.borderAlpha / 0.85) * 100));
        setCtl('cRadius', Math.round(V.skin.radius));
        setCtl('cGrad', Math.round(V.skin.gradK));
        setCtl('cGradAnim', !!V.skin.gradAnim);
      }
      /* 互动 */
      setCtl('hoverReveal', !!V.inter.hoverReveal);
      setCtl('clickCycle', !!V.inter.clickCycle);
      setCtl('uiTrans', !!V.uiTrans);
      setCtl('decoAnim', V.items.anim !== false);
      setCtl('homeFx', V.items.homeFx !== false);

      if (S.scope === 'ktv') reassertFxBlur();
      if (V.autoInfo && S.scope === 'ktv'){ /* 已在上面渲染 */ }
    }catch(e){ logErr('syncAll', e); }
  }
  function scheduleSync(ms){
    if (syncTimer) return;
    syncTimer = setTimeout(function(){ syncTimer = 0; if (isOpenFlag) syncAll(); }, ms == null ? 60 : ms);
  }

  /* ------------------------------ 开 / 关 / 互斥 ------------------------------ */
  function closeOthers(){
    var m = M();
    try{ if (m.w18 && m.w18.closeFx) m.w18.closeFx(); }catch(e){}
    try{ if (m.board && m.board.closePanel) m.board.closePanel(); }catch(e){}
    try{ if (m.w15 && m.w15.closePanel) m.w15.closePanel(); }catch(e){}
    try{ if (window.__w72Fix3 && typeof window.__w72Fix3.close === 'function' && window.__w72Fix3.isOpen && window.__w72Fix3.isOpen()) window.__w72Fix3.close(); }catch(e){}
    try{ if (typeof window.closeAllSettingsPops === 'function') window.closeAllSettingsPops(); }catch(e){}
    /* 生产 closeAllSettingsPops 不在 window 上：按 SETTINGS_POP_DEFS 的 pop/btn 直接收掉 .settings-pop */
    try{
      [['lookPop', 'btnLook'], ['themePop', 'btnThemeBtn'], ['fontSetPop', 'btnFontBtn'], ['sysSetPop', 'btnSysBtn']].forEach(function(pair){
        var el = byId(pair[0]); if (el && el.classList.contains('settings-pop')){ el.classList.add('hidden'); }
        var bt = byId(pair[1]); if (bt) bt.classList.remove('on');
      });
    }catch(e){}
    try{ if (typeof window.closeSharedLyrTools === 'function') window.closeSharedLyrTools(true); }catch(e){}
    try{ if (m.w24 && m.w24.isPanelOpen && m.w24.isPanelOpen() && m.w24.closePanel) m.w24.closePanel(); }catch(e){}
    try{ if (m.perf && m.perf.closePanel) m.perf.closePanel(); }catch(e){}
    try{ var p27 = byId('bmW27BgQuickPop'); if (p27){ p27.classList.remove('open', 'on'); } }catch(e){}
    try{ var p27b = byId('bmW27FxBgQuickPop'); if (p27b){ p27b.classList.remove('open', 'on'); } }catch(e){}
  }
  function open(tab, scope){
    try{
      ensureTopBtn(); ensureDims(); ensurePanelReady();
      if (tab === 'fx' || tab === 'layout') S.tab = tab;
      if (scope === 'home' || scope === 'ktv') S.scope = scope;
      saveState(false);
      closeOthers();
      isOpenFlag = true;
      panel.classList.add('open');
      panel.setAttribute('aria-hidden', 'false');
      var b = byId('w73AppearBtn');
      if (b){ b.classList.add('on'); b.setAttribute('aria-expanded', 'true'); }
      syncAll();
      if (!openTimer) openTimer = setInterval(function(){
        if (!isOpenFlag){ clearInterval(openTimer); openTimer = 0; return; }
        if (panel && panel.classList.contains('open')) syncAll();
      }, 500);
    }catch(e){ logErr('open', e); }
  }
  function close(){
    try{
      isOpenFlag = false;
      if (panel){ panel.classList.remove('open'); panel.setAttribute('aria-hidden', 'true'); }
      var b = byId('w73AppearBtn');
      if (b){ b.classList.remove('on'); b.setAttribute('aria-expanded', 'false'); }
    }catch(e){ logErr('close', e); }
  }
  function toggle(tab, scope){
    if (isOpenFlag) close(); else open(tab || S.tab, scope || S.scope);
  }
  function ensurePanelReady(){
    if (!built && document.body) buildPanel();
    if (built && panel && panel.parentNode !== document.body) document.body.appendChild(panel);
    return panel;
  }
  function onDocKey(e){
    if (!isOpenFlag) return;
    if (e.key === 'Escape' || e.key === 'Esc'){
      try{ e.preventDefault(); e.stopPropagation(); e.stopImmediatePropagation(); }catch(_e){}
      close();
    }
  }
  function onDocDown(e){
    if (!isOpenFlag) return;
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('#w73AppearPop') || t.closest('#w73AppearBtn')) return;
    close();
  }

  /* ------------------------------ 旧入口路由（幂等包裹） ------------------------------ */
  function wrapEntries(){
    var m = M();
    try{
      var a = m.w18;
      if (a && !a.__w73wrapped && typeof a.openFx === 'function'){
        var oCloseFx = a.closeFx;
        a.openFx = function(){ try{ if (oCloseFx) oCloseFx.call(a); }catch(e){} open('fx', S.scope); return true; };
        a.toggleFx = function(){ if (isOpenFlag && S.tab === 'fx') close(); else open('fx', S.scope); return true; };
        a.__w73wrapped = true; wrappedAgain++;
      }
    }catch(e){ logErr('wrap w18', e); }
    try{
      var w = m.w15;
      if (w && !w.__w73wrapped && typeof w.openPanel === 'function'){
        w.openPanel = function(){ try{ if (w.closePanel) w.closePanel(); }catch(e){} open('fx', 'ktv'); return true; };
        w.togglePanel = function(){ if (isOpenFlag && S.tab === 'fx') close(); else open('fx', 'ktv'); return true; };
        w.__w73wrapped = true; wrappedAgain++;
      }
    }catch(e){ logErr('wrap w15', e); }
    try{
      var b = m.board;
      if (b && !b.__w73wrapped && typeof b.openPanel === 'function'){
        var oOpenBoard = b.openPanel.bind(b);
        window.__w73BoardOpenOrig = oOpenBoard;
        b.openPanel = function(){ if (isOpenFlag && S.tab === 'layout'){ close(); return true; } open('layout', S.scope); return true; };
        b.__w73wrapped = true; wrappedAgain++;
      }
    }catch(e){ logErr('wrap board', e); }
    try{
      if (typeof window.openSettingsPop === 'function' && !window.openSettingsPop.__w73wrapped){
        var oOpenSet = window.openSettingsPop;
        var wrapped = function(popId){
          if (popId === 'lookPop'){ try{ if (typeof window.closeAllSettingsPops === 'function') window.closeAllSettingsPops(); }catch(e){} open('fx', 'home'); return; }
          return oOpenSet.apply(this, arguments);
        };
        wrapped.__w73wrapped = true;
        window.openSettingsPop = wrapped;
      }
    }catch(e){ logErr('wrap openSettingsPop', e); }
    /* 生产 openSettingsPop 不挂在 window 上（块级函数），改走捕获阶段点击拦截：
       顶栏旧「外观」#btnLook → 新面板布局页签；旧 lookPop/themePop/fontSetPop 的页签按钮 [data-apprtab] → 新面板。 */
    try{
      if (!window.__w73LookClickHooked){
        window.__w73LookClickHooked = true;
        document.addEventListener('click', function(ev){
          var t = ev.target;
          if (!t || !t.closest) return;
          var btn = t.closest('#btnLook');
          if (btn && !(t.closest && t.closest('#w73AppearPop'))){
            ev.preventDefault(); ev.stopImmediatePropagation();
            toggle('layout', S.scope);
            return;
          }
          var tabBtn = t.closest('[data-apprtab]');
          if (tabBtn && !tabBtn.closest('#w73AppearPop')){
            var pid = tabBtn.getAttribute('data-apprtab');
            ev.preventDefault(); ev.stopImmediatePropagation();
            // 旧的 .settings-pop（lookPop 等）由 open() → closeOthers() 统一收掉
            if (pid === 'lookPop') open('fx', 'home'); else open('layout', S.scope);
          }
        }, true);
      }
    }catch(e){ logErr('hook look click', e); }
  }

  /* ------------------------------ 事件桥 ------------------------------ */
  function bindEvents(){
    try{
      document.addEventListener('keydown', onDocKey, true);
      window.addEventListener('keydown', onDocKey, true);
      document.addEventListener('pointerdown', onDocDown, true);
      document.addEventListener('mousedown', onDocDown, true);
      window.addEventListener('pointerdown', onDocDown, true);
      window.addEventListener('mousedown', onDocDown, true);
    }catch(e){}
    try{ window.addEventListener('w73-key', function(){}); }catch(e){}
    ['bm25-partauto-change', 'bm25-intensity-change', 'bm25-beatfx-change', 'bm-w24-skin-applied', 'bm-w1-alpha-applied', 'bm25-auto-change', 'bm25-preset-change'].forEach(function(ev){
      try{ window.addEventListener(ev, function(){ scheduleSync(70); }); }catch(e){}
    });
    /* KTV 视频模糊真源修正：W1/W24 任何事件之后，把 #fxStage --fx-bg-blur 拉回 fxLayers.mvBlur */
    ['bm-w1-alpha-applied', 'bm-w24-skin-applied'].forEach(function(ev){
      try{ window.addEventListener(ev, function(){ reassertFxBlur(); }); }catch(e){}
    });
  }

  /* ------------------------------ 启动 ------------------------------ */
  function bootAll(){
    try{
      loadState();
      ensureTopBtn();
      ensureDims();
      ensurePanelReady();
      applyCards();
      applyInter();
      wrapEntries();
    }catch(e){ logErr('bootAll', e); }
  }
  function start(){
    try{ registerParams(); }catch(e){ logErr('registerParams', e); }
    installClickCycleGuard();
    bindEvents();
    bootAll();
    [120, 400, 900, 1800, 3000, 5200].forEach(function(ms){
      setTimeout(function(){
        try{ ensureTopBtn(); ensureDims(); applyCards(); wrapEntries(); if (!S.inter.hoverReveal) syncHoverTimer(); }catch(e){}
      }, ms);
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
  setTimeout(function(){ if (!byId('w73AppearBtn')) start(); }, 900);

  /* ------------------------------ 公共 API（供测试 / 主代理调用） ------------------------------ */
  window.__w73Appear = {
    __inited: true,
    version: VER,
    open: open,
    close: close,
    toggle: toggle,
    isOpen: function(){ return isOpenFlag; },
    state: function(){ return JSON.parse(JSON.stringify(S)); },
    readState: readState,
    sync: syncAll,
    syncAll: syncAll,
    setTab: setTab,
    setScope: setScope,
    applyCtl: function(name, val, final){ applyCtl(name, val, final !== false); },
    applyCards: applyCards,
    applyInter: applyInter,
    resize: function(){
      try{
        if (isOpenFlag) syncAll();
        var hint = byId('w73ScopeHint'); if (hint) hint.innerHTML = S.scope === 'ktv' ? HINT_KTV : HINT_HOME;
      }catch(e){}
    },
    _hidden: function(){ return hiddenRec.map(function(r){ return r.el.id || r.key; }); },
    _wrappedEntries: function(){ return wrappedAgain; },
    _fxBlur: reassertFxBlur,
    _boardOpenOrig: function(){ return typeof window.__w73BoardOpenOrig === 'function'; }
  };
})();
