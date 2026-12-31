
(function(){
  'use strict';
  if (window.__bmCoverCardW22 && window.__bmCoverCardW22.version) return;
  var VERSION = 'w22cc-2';
  var LS_GRAD = 'bm_covercard_grad_w23';
  var MOOD_GRADIENT = 'linear-gradient(135deg, rgba(var(--pk), calc(.26 * var(--bm-cg-k, 1))) 0%, rgba(var(--pk), calc(.12 * var(--bm-cg-k, 1))) 32%, rgba(var(--bl), calc(.10 * var(--bm-cg-k, 1))) 68%, rgba(var(--bl), calc(.22 * var(--bm-cg-k, 1))) 100%)';
  var dbg = {
    version: VERSION, ready: false, flips: 0, flipFrames: 0, flipPending: 0,
    w3Sync: 0, w3Reveal: 0, w3Collapse: 0, w3PatrolSaved: 0,
    homeRestore: 0, snapRefresh: 0, fxSaves: 0, mainSaves: 0, saveCalls: 0,
    bgIntercept: 0, bgEnsure: 0, bgRestore: 0, geomSyncs: 0, geomWrites: 0, geomSkippedKtv: 0,
    sheenBuilds: 0, uiInjects: 0, lastCardAlpha: null, lastGeomErr: null, lastInlineBg: '',
    lastRestore: null, errors: []
  };
  function note(tag, e){ try{ dbg.errors.push(tag + ':' + String((e && e.message) || e).slice(0, 140)); if (dbg.errors.length > 20) dbg.errors.shift(); }catch(_e){} }
  function $(id){ return document.getElementById(id); }
  function card(){ return document.querySelector('#stage > .now-card') || document.querySelector('.now-card'); }
  function ctl(){ return $('bmW6Ctl'); }
  function coverStage(){ return $('coverStage'); }
  function coverWrap(){ return $('coverWrap'); }
  function bd(){ return document.body; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) return a; return Math.min(b, Math.max(a, v)); }
  function w17(){ return window.__bmCoverHover || null; }
  function w3(){ return window.__bmW3Hover || null; }
  function mode(){ try{ var h = w17(); return (h && typeof h.mode === 'function') ? h.mode() : ''; }catch(e){ return ''; } }
  function isRevealed(){ try{ var h = w17(); return !!(h && typeof h.isRevealed === 'function' && h.isRevealed()); }catch(e){ return false; } }
  function motionOff(){
    var b = bd(); if (!b) return true;
    if (b.classList.contains('bm-mo-off')) return true;
    try{ if (b.getAttribute('data-bm-motion') === 'off') return true; }catch(e){}
    return false;
  }
  function motionReduced(){ var b = bd(); return !!(b && b.classList.contains('bm-mo-reduced')); }
  function readTok(name, fb){
    try{
      var v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
      var n = parseFloat(v);
      return isFinite(n) ? n : fb;
    }catch(e){ return fb; }
  }

  /* ==========================================================================
     B. W17 ↔ W3 状态镜像（保留 W22 原实现）
     ========================================================================== */
  var w3Busy = false, w3WatchCard = null, w3Obs = null;

  function applyW3State(){
    /* W25-FX1：停用 W22 → W3 的 hover 镜像驱动。clean 态 bm-w3-reveal 已由 W17 apply 自己写入，
       ws 态由 W17 写 c9-reveal；保留函数名兼容 _test.applyW3State，避免外部调用报错。 */
    return false;
  }

  function watchW3Card(){
    var c = card();
    if (c !== w3WatchCard){
      w3WatchCard = c;
      if (w3Obs){ try{ w3Obs.disconnect(); }catch(e){} }
      if (c && typeof MutationObserver !== 'undefined'){
        try{
          w3Obs = new MutationObserver(function(){ scheduleGeom(80); });
          w3Obs.observe(c, { attributes: true, attributeFilter: ['class'] });
        }catch(e){ note('w3obs', e); }
      }
    }
    watchCardStyle(c);
  }

  /* ==========================================================================
     A. ws 封面收起/展开 FLIP（保留 W22 原实现）
     ========================================================================== */
  var flipRaf = 0, flipPending = false;
  var watch = { has: false, cy: 0, rev: false };
  var watchCtl = null, ctlObs = null;

  function centerY(el){ try{ var r = el.getBoundingClientRect(); return r.top + r.height / 2; }catch(e){ return 0; } }
  function easeOutCubic(p){ return 1 - Math.pow(1 - p, 3); }

  /* W25-FX1：彻底停用 W22 第二套 FLIP（不再写 #coverStage 内联 translate、不再起 rAF）。
     hover 位移交给统一 CSS width 过渡 + aspect-ratio（及 W17 唯一状态机），消除多状态机抢 translate 抖动。 */
  function startFlip(){
    flipRaf = 0;
    return false;
  }

  function checkFlip(){
    flipPending = false;
    watch.has = false;
    return false;
  }
  function scheduleFlipCheck(){
    flipPending = false;
  }

  function watchCtlEl(){
    var cl = ctl();
    if (cl && cl !== watchCtl){
      watchCtl = cl;
      if (ctlObs){ try{ ctlObs.disconnect(); }catch(e){} }
      if (typeof MutationObserver !== 'undefined'){
        try{
          ctlObs = new MutationObserver(function(){
            scheduleGeom(80);
          });
          ctlObs.observe(cl, { attributes: true, attributeFilter: ['class'] });
        }catch(e){ note('ctlobs', e); }
      }
      observeRoTargets();
    }
  }

  /* ==========================================================================
     C. 首页封面环 / 封面样式保护（保留 W22 原实现：仅拦 saveLayers fx→main 镜像）
     ========================================================================== */
  var HOME_KEYS = ['ringOn', 'ringStyle', 'ringLen', 'coverStyle'];
  var HOME = null, HOME_READY = false;

  function lsHome(){
    try{
      var raw = localStorage.getItem('bm_layers_main');
      if (!raw) return null;
      var o = JSON.parse(raw);
      return (o && typeof o === 'object') ? o : null;
    }catch(e){ return null; }
  }
  function pickHome(src){
    if (!src) return null;
    return {
      ringOn: src.ringOn !== false,
      ringStyle: String(src.ringStyle || ''),
      ringLen: Number(src.ringLen) || 0,
      coverStyle: String(src.coverStyle || 'plain')
    };
  }
  function snapHome(){
    /* 只读快照（仅供 debug 查看）：绝不写 mainLayers，也不包装全局序列化函数 */
    var h = pickHome(lsHome());
    if (h){ HOME = h; HOME_READY = true; }
    return HOME;
  }

  /* W25-FX1：首页/全屏分域写入与开关解耦改由 FX2 在 saveLayers 源头及 W18 reconcile 完成。
     这里彻底移除全局序列化函数包装、字段属性描述符劫持和本地存储写入钩子三类全局猴补丁，
     protectHome / restoreHome 改为安全空函数（保留接口名存在、调用不报错，避免拆除一半时互相吞写开关）。 */
  function protectHome(){ return false; }
  function restoreHome(){ return false; }

  /* ==========================================================================
     D. 卡片渐变特效：兼容内联 background 简写 !important 与 cardBg=0/50/100
        原理：applyBackgrounds 写的是内联 background 简写 !important（会把 background-image 重置为 none）。
        这里仅对 .now-card 的 style 对象包装 setProperty/removeProperty：把 dark 底色保留为同透明度
        rgba(20,25,40,a)，与情绪 linear-gradient 一起用原生 _sp 一次性写回 background 简写 !important。
        cardBg=0 → 底色 alpha 0（不涂黑，保留用户透明偏好）+ 粉紫情绪渐变；cardBg=50 → 半透明底色 + 渐变；
        cardBg=100 → 深玻璃底色(.88) + 可见粉紫/情绪渐变。伪元素光晕在 z-index:-1（宿主层叠上下文内、内容之下）。
     ========================================================================== */
  var stG = { cardOn: true, k: 65, sheenOn: true };
  try{
    var gr = JSON.parse(localStorage.getItem(LS_GRAD) || 'null');
    if (gr && typeof gr === 'object'){
      if (typeof gr.cardOn === 'boolean') stG.cardOn = gr.cardOn;
      if (gr.k != null && isFinite(Number(gr.k))) stG.k = Math.round(clamp(Number(gr.k), 20, 100));
      if (typeof gr.sheenOn === 'boolean') stG.sheenOn = gr.sheenOn;
    }
  }catch(e){}

  var curA = 1, saveGT = 0, styleObs = null, styleObsCard = null, styleQueued = false;
  var _sp = CSSStyleDeclaration.prototype.setProperty;
  var _rm = CSSStyleDeclaration.prototype.removeProperty;
  var _gp = CSSStyleDeclaration.prototype.getPropertyValue;

  function saveGrad(defer){
    try{
      if (defer){
        if (saveGT) return;
        saveGT = setTimeout(function(){ saveGT = 0; saveGrad(false); }, 140);
        return;
      }
      if (saveGT){ clearTimeout(saveGT); saveGT = 0; }
      localStorage.setItem(LS_GRAD, JSON.stringify({ cardOn: !!stG.cardOn, k: stG.k, sheenOn: !!stG.sheenOn }));
    }catch(e){ note('saveGrad', e); }
  }

  function parseBgAlpha(v){
    v = String(v || '');
    if (!v) return null;
    if (v.indexOf('transparent') >= 0 && v.indexOf('rgba') < 0 && v.indexOf('gradient') < 0) return 0;
    var m = v.match(/rgba\(\s*[\d.]+\s*,\s*[\d.]+\s*,\s*[\d.]+\s*,\s*([\d.]+)\s*\)/i);
    if (m){
      var al = parseFloat(m[1]);
      if (!isFinite(al)) return null;
      if (/linear-gradient/i.test(v)) al = al / 0.86;
      return clamp(al, 0, 1);
    }
    return null;
  }

  function writeCardBg(el, a){
    if (!el || !el.style) return;
    a = clamp(a, 0, 1);
    curA = a;
    dbg.lastCardAlpha = Math.round(a * 10000) / 10000;
    var st = el.style;
    if (el.classList.contains('bm-w6-ws')){
      _rm.call(st, 'background');
      _sp.call(st, 'background-color', 'rgba(20, 25, 40, 0)', 'important');
      _sp.call(st, 'background-image', MOOD_GRADIENT, 'important');
      dbg.lastInlineBg = MOOD_GRADIENT;
    }else{
      var sh = MOOD_GRADIENT + ' rgba(20, 25, 40, ' + a.toFixed(4) + ')';
      _sp.call(st, 'background', sh, 'important');
      _sp.call(st, '--bm-cg-a', a.toFixed(4), 'important');
      dbg.lastInlineBg = sh;
    }
  }

  function alphaFromCard(el){
    var a = null;
    try{
      var bg = el.style.getPropertyValue('background');
      if (bg && bg !== dbg.lastInlineBg) a = parseBgAlpha(bg);
      if (a == null){
        var pa = parseFloat(el.style.getPropertyValue('--pm-card-alpha'));
        if (isFinite(pa)) a = pa;
      }
    }catch(e){}
    if (a == null){
      try{
        if (window.__bmW1Alpha && window.__bmW1Alpha.getEffective){
          var ef = window.__bmW1Alpha.getEffective();
          if (ef && isFinite(Number(ef.cardBg))) a = Number(ef.cardBg) / 100;
        }
      }catch(e0){}
    }
    if (a == null){
      try{
        var j = JSON.parse(localStorage.getItem('bm_w1_alpha_glass_v1') || localStorage.getItem('pm_card_alpha_v1') || 'null');
        if (j && j.cardBg != null && isFinite(Number(j.cardBg))) a = Number(j.cardBg) / 100;
      }catch(e){}
    }
    return a == null ? curA : clamp(a, 0, 1);
  }

  function applyCardBgNow(){
    var el = card(); if (!el || !stG.cardOn) return false;
    tagCardStyle(el);
    var a = alphaFromCard(el);
    writeCardBg(el, a);
    dbg.bgEnsure++;
    return true;
  }

  function restoreCardBgNow(){
    var el = card(); if (!el || !el.style) return;
    _rm.call(el.style, 'background');
    _rm.call(el.style, 'background-image');
    _rm.call(el.style, 'background-color');
    _rm.call(el.style, '--bm-cg-a');
    try{ if (window.__bmW1Alpha && typeof window.__bmW1Alpha.apply === 'function') window.__bmW1Alpha.apply(); }catch(e){}
    dbg.bgRestore++;
  }

  function hookCardStyleProto(){
    try{
      if (CSSStyleDeclaration.prototype.__bmW23BgHook) return true;
      var spW = function(name, value, priority){
        try{
          if (this && this.__bmW23Card && stG.cardOn && name){
            var n = String(name).toLowerCase();
            if (n === 'background'){
              var v = String(value == null ? '' : value);
              var a = parseBgAlpha(v);
              if (a == null) a = curA;
              writeCardBg(cardOfStyle(this) || card(), a);
              dbg.bgIntercept++;
              return;
            }
            if (n === 'background-image'){
              var el = cardOfStyle(this) || card();
              writeCardBg(el, alphaFromCard(el));
              dbg.bgIntercept++;
              return;
            }
          }
        }catch(e){ note('spHook', e); }
        return _sp.apply(this, arguments);
      };
      var rmW = function(name){
        try{
          if (this && this.__bmW23Card && stG.cardOn && name){
            var n = String(name).toLowerCase();
            if (n === 'background' || n === 'background-image'){
              var el = cardOfStyle(this) || card();
              var a = alphaFromCard(el);
              writeCardBg(el, a);
              /* cardBg=100 时移除旧的内联 --pm-card-alpha 覆盖，让卡片/子卡按 CSS 继承 body 最新透明度（W1 在 >=100 分支只更新 body） */
              if (n === 'background' && el && el.style) _rm.call(el.style, '--pm-card-alpha');
              dbg.bgIntercept++;
              return '';
            }
          }
        }catch(e){ note('rmHook', e); }
        return _rm.apply(this, arguments);
      };
      spW.__bmW23 = 1; rmW.__bmW23 = 1;
      CSSStyleDeclaration.prototype.setProperty = spW;
      CSSStyleDeclaration.prototype.removeProperty = rmW;
      CSSStyleDeclaration.prototype.__bmW23BgHook = 1;
      return true;
    }catch(e){ note('hookCss', e); return false; }
  }

  function cardOfStyle(st){
    try{
      if (!st) return null;
      var c = card();
      return (c && c.style === st) ? c : null;
    }catch(e){ return null; }
  }

  function tagCardStyle(el){
    if (!el || !el.style) return;
    try{ el.style.__bmW23Card = 1; }catch(e){}
  }

  function watchCardStyle(el){
    if (el && el !== styleObsCard){
      styleObsCard = el;
      if (styleObs){ try{ styleObs.disconnect(); }catch(e){} }
      styleObs = null;
    }
    if (!el || typeof MutationObserver === 'undefined') return;
    tagCardStyle(el);
    if (styleObs) return;
    try{
      styleObs = new MutationObserver(function(){
        if (styleQueued || !stG.cardOn) return;
        var c = card(); if (!c) return;
        var bi = '';
        try{ bi = c.style.getPropertyValue('background-image') || ''; }catch(e){}
        if (bi.indexOf('linear-gradient') >= 0) return;
        styleQueued = true;
        setTimeout(function(){
          styleQueued = false;
          if (stG.cardOn) writeCardBg(card(), curA);
        }, 0);
      });
      styleObs.observe(el, { attributes: true, attributeFilter: ['style'] });
    }catch(e){ note('styleObs', e); }
  }

  function applyCardGradState(){
    var root = document.documentElement;
    if (stG.cardOn) root.classList.add('bm-cg-card-on');
    else root.classList.remove('bm-cg-card-on');
    var k = Math.round(clamp(stG.k / 65, 0.25, 1.6) * 100) / 100;
    try{ root.style.setProperty('--bm-cg-k', String(k)); }catch(e){}
    applySheenStateClass();
  }

  function setCardGrad(on, persist){
    stG.cardOn = !!on;
    applyCardGradState();
    if (stG.cardOn) applyCardBgNow();
    else restoreCardBgNow();
    if (persist !== false) saveGrad(false);
    syncUiState();
    return stG.cardOn;
  }
  function setCardK(k, persist){
    stG.k = Math.round(clamp(k, 20, 100));
    applyCardGradState();
    if (persist !== false) saveGrad(true);
    syncUiState();
    return stG.k;
  }

  /* ==========================================================================
     E. 封面渐变光效：独立子元素层（不碰 ::before/::after，不改用户 coverStyle）
     ========================================================================== */
  function ensureSheen(){
    var wrap = coverWrap(); if (!wrap) return null;
    var sh = $('bmW23CoverSheen');
    if (sh && sh.parentNode !== wrap && sh.parentNode){ try{ sh.parentNode.removeChild(sh); }catch(e){} sh = null; }
    if (!sh){
      sh = document.createElement('div');
      sh.id = 'bmW23CoverSheen';
      sh.className = 'bm-cg-sheen';
      sh.setAttribute('aria-hidden', 'true');
      try{ wrap.appendChild(sh); dbg.sheenBuilds++; }catch(e){ note('sheen', e); return null; }
    }
    return sh;
  }
  function applySheenStateClass(){
    var root = document.documentElement;
    if (stG.sheenOn) root.classList.add('bm-cg-sheen-on');
    else root.classList.remove('bm-cg-sheen-on');
    ensureSheen();
  }
  function setCoverSheen(on, persist){
    stG.sheenOn = !!on;
    applySheenStateClass();
    if (persist !== false) saveGrad(false);
    syncUiState();
    return stG.sheenOn;
  }

  /* ==========================================================================
     UI 开关注入：统一特效·封面面板 (#bmW18FxBody 封面/唱片卡) + 卡片工具「封面排版」弹窗 (#bmCleanStagePop)
     所有控件以 data-bm23-role 标识，事件在 document 上委托一次。
     ========================================================================== */
  function swRowHtml(role, label, title, suffix){
    var spSt = ' style="white-space:nowrap !important;flex:0 0 auto !important;width:auto !important;min-width:0 !important;max-width:none !important;overflow:visible !important;text-overflow:clip !important"';
    if (role === 'cardK'){
      return '<div class="w18-row" title="' + title + '" style="display:flex;align-items:center;justify-content:space-between;gap:8px"><span' + spSt + '>' + label + '</span>' +
        '<span style="display:inline-flex;flex:0 0 auto;align-items:center;gap:6px"><input class="bm23-rng" type="range" min="20" max="100" step="5" data-bm23-role="cardK" id="bmW23CardGradK' + suffix + '" aria-label="渐变强度" style="width:118px !important;min-width:100px !important;max-width:128px !important;flex:0 0 auto !important"><b data-bm23-kval="1" style="font-size:11px !important;min-width:36px !important;text-align:right !important">65%</b></span></div>';
    }
    return '<div class="w18-row" title="' + title + '" style="display:flex;align-items:center;justify-content:space-between;gap:8px"><span' + spSt + '>' + label + '</span>' +
      '<label class="bm23-sw-lb" style="flex:0 0 auto"><input type="checkbox" data-bm23-role="' + role + '"' + (role === 'cardGrad' ? ' id="bmW23CardGradChk' + suffix + '"' : ' id="bmW23CoverSheenChk' + suffix + '"') + ' aria-label="' + label + '"><span>开启</span></label></div>';
  }
  function bcspHtml(){
    return '<div id="bmW23GradPopSec">' +
      '<div class="bcsp-sec">卡片渐变与封面光效</div>' +
      '<label class="bcsp-row bcsp-check"><input type="checkbox" data-bm23-role="cardGrad" id="bmW23CardGradChkPop"><span>卡片渐变特效（粉紫/情绪色渐变 + 径向光晕）</span></label>' +
      '<label class="bcsp-row"><span style="width:100%">渐变强度：<input type="range" min="20" max="100" step="5" class="bm23-rng" data-bm23-role="cardK" id="bmW23CardGradKPop" style="vertical-align:middle"> <b data-bm23-kval="1">65%</b></span></label>' +
      '<label class="bcsp-row bcsp-check" style="border-bottom:1px solid rgba(255,255,255,.08);padding-bottom:8px"><input type="checkbox" data-bm23-role="coverSheen" id="bmW23CoverSheenChkPop"><span>封面渐变光效（封面渐变高光/流光，不改封面模式）</span></label>' +
      '</div>';
  }

  function syncUiState(){
    try{
      var list = document.querySelectorAll('[data-bm23-role]');
      for (var i = 0; i < list.length; i++){
        var el = list[i], role = el.getAttribute('data-bm23-role');
        if (role === 'cardGrad'){ if (el.checked !== stG.cardOn) el.checked = stG.cardOn; el.setAttribute('aria-checked', stG.cardOn ? 'true' : 'false'); }
        else if (role === 'coverSheen'){ if (el.checked !== stG.sheenOn) el.checked = stG.sheenOn; el.setAttribute('aria-checked', stG.sheenOn ? 'true' : 'false'); }
        else if (role === 'cardK'){ if (String(el.value) !== String(stG.k)) el.value = String(stG.k); }
      }
      var vals = document.querySelectorAll('[data-bm23-kval]');
      for (var j = 0; j < vals.length; j++){ var t = stG.k + '%'; if (vals[j].textContent !== t) vals[j].textContent = t; }
    }catch(e){ note('syncUi', e); }
  }

  function injectUi(){
    try{
      var fxBody = $('bmW18FxBody');
      if (fxBody){
        var grid = fxBody.querySelector('.w18-fx-grid') || fxBody;
        var cardSec = null;
        var secs = grid.querySelectorAll('section.w18-card');
        for (var i = 0; i < secs.length; i++){
          if (secs[i].querySelector('[data-w18-tag="cover"]') || (secs[i].textContent || '').indexOf('封面') >= 0){ cardSec = secs[i]; break; }
        }
        cardSec = cardSec || (secs.length ? secs[0] : null);
        if (cardSec && !cardSec.querySelector('[data-bm23-role="coverSheen"]')){
          var tmp = document.createElement('div');
          tmp.id = 'bmW23GradFxSec';
          tmp.innerHTML = swRowHtml('cardGrad', '卡片渐变', '封面卡片粉紫/情绪色渐变 + 径向光晕（默认开启）', '') +
                          swRowHtml('cardK', '渐变强度', '调节卡片渐变与光晕浓度（20%~100%）', '') +
                          swRowHtml('coverSheen', '封面渐变光效', '封面表层粉紫蓝渐变高光/流光（不改变纯封面/黑胶/CD/律动模式，默认开启）', '');
          cardSec.appendChild(tmp);
          dbg.uiInjects++;
        }
      }
      var pop = $('bmCleanStagePop');
      if (pop && !pop.querySelector('#bmW23GradPopSec')){
        var head = pop.querySelector('.bcsp-head');
        var d2 = document.createElement('div');
        d2.innerHTML = bcspHtml();
        var node = d2.firstChild;
        if (head && head.nextSibling) pop.insertBefore(node, head.nextSibling);
        else pop.appendChild(node);
        dbg.uiInjects++;
      }
      syncUiState();
    }catch(e){ note('injectUi', e); }
  }

  function onGradUiChange(e){
    try{
      var t = e.target;
      if (!t || !t.getAttribute) return;
      var role = t.getAttribute('data-bm23-role');
      if (!role) return;
      if (role === 'cardGrad') setCardGrad(!!t.checked, true);
      else if (role === 'coverSheen') setCoverSheen(!!t.checked, true);
      else if (role === 'cardK') setCardK(Number(t.value), true);
      if (e.type === 'input' && role !== 'cardK') syncUiState();
    }catch(err){ note('uiChange', err); }
  }

  /* ==========================================================================
     F. #coverFx 与封面同心对齐（无 rAF、无常驻定时器：ResizeObserver + 事件 + 短一次性定时器）
        · K歌借用 (#ukCoverBox) 或全屏舞台时不动
        · 以 #coverWrap 实际渲染中心为基准，差值反馈校正 left/top（内联 !important），尺寸按封面边长+固定外延计算（6px 量化防抖）
     ========================================================================== */
  var geoSoon = 0, geoLate = 0, geoRo = null, geoRoTargets = [], lastFx18Refresh = 0, fxStyleObs = null, fxWatchEl = null;

  function isKtvBorrowing(fx){
    try{
      if (!fx) return false;
      if (fx.parentNode && fx.parentNode.id === 'ukCoverBox') return true;
      if (fx.closest && fx.closest('#mvWin, #ukCoverBox')) return true;
    }catch(e){}
    return false;
  }

  function syncCoverFxGeom(){
    dbg.geomSyncs++;
    try{
      var fx = $('coverFx'), wrap = coverWrap(), st = coverStage();
      if (!fx || !wrap || !st) return false;
      if (isKtvBorrowing(fx)){ dbg.geomSkippedKtv++; return false; }
      var stg = $('fxStage');
      if (stg && stg.classList.contains('on')) return false;
      if (fx.parentNode !== st){
        try{ st.insertBefore(fx, st.firstChild || null); }catch(e){}
      }
      if (getComputedStyle(st).position === 'static') st.style.setProperty('position', 'relative', 'important');

      var isWs = false;
      try{ isWs = !!(st.closest('#bmW6Ctl') || st.closest('.now-card.bm-w6-ws')); }catch(e){}
      if (isWs){
        /* ws 态 W18 的 inset:-ext 规则已按 #coverStage 对称居中 #coverFx：直接跳过，不再写内联几何覆盖它 */
        dbg.lastGeomErr = { x: 0, y: 0, mode: 'ws-css-inset' };
        return true;
      }

      /* 非 ws（clean 或脱离 bmW6Ctl）：用未受 CSS transform 缩放影响的布局尺寸 clientWidth 计算绝对目标框，
         直接写绝对 left/top（绝不读 fx.getBoundingClientRect 做 curL+err 增量反馈，杜绝反馈环越推越偏） */
      var baseW = st.clientWidth || wrap.clientWidth || 0;
      var baseH = st.clientHeight || baseW;
      if (!(baseW >= 8)) return false;
      var pad = 110;
      var wantW = Math.round((baseW + pad * 2) / 2) * 2;
      var wantH = wantW;
      var wantL = Math.round(((baseW - wantW) / 2) * 100) / 100;
      var wantT = Math.round(((baseH - wantH) / 2) * 100) / 100;

      var sizeChanged = false;
      function putProp(k, v){
        if (fx.style.getPropertyValue(k) !== v){ fx.style.setProperty(k, v, 'important'); return true; }
        return false;
      }
      putProp('right', 'auto');
      putProp('bottom', 'auto');
      putProp('max-width', 'none');
      putProp('max-height', 'none');
      sizeChanged = putProp('width', wantW + 'px') || sizeChanged;
      sizeChanged = putProp('height', wantH + 'px') || sizeChanged;
      sizeChanged = putProp('left', wantL + 'px') || sizeChanged;
      sizeChanged = putProp('top', wantT + 'px') || sizeChanged;
      if (sizeChanged) dbg.geomWrites++;
      dbg.lastGeomErr = { x: 0, y: 0, w: wantW, h: wantH, abs: true };

      if (sizeChanged){
        try{
          var b = bd(), ov = $('bmW18FxOverlay'), now = Date.now();
          if (b && b.classList.contains('bm-w18-overlay-on') && ov && now - lastFx18Refresh > 260){
            lastFx18Refresh = now;
            if (window.__bmFxRenderW18 && window.__bmFxRenderW18.refresh) window.__bmFxRenderW18.refresh();
          }
        }catch(e2){}
      }
      return true;
    }catch(e){ note('geom', e); return false; }
  }

  function scheduleGeom(ms){
    if (geoSoon) return;
    geoSoon = setTimeout(function(){ geoSoon = 0; syncCoverFxGeom(); }, ms == null ? 30 : ms);
  }
  function scheduleGeomLate(ms){
    if (geoLate) return;
    geoLate = setTimeout(function(){ geoLate = 0; syncCoverFxGeom(); }, ms == null ? 380 : ms);
  }

  function observeRoTargets(){
    /* W25-FX1：移除对 #coverFx 自身 style 的 MutationObserver（fxStyleObs 自激回路）与对 #coverFx 的 RO，
       只观察封面/卡片外层布局盒，syncCoverFxGeom 写入 #coverFx 自身样式不会再回调触发重算 */
    if (fxStyleObs){ try{ fxStyleObs.disconnect(); }catch(e){} fxStyleObs = null; }
    if (typeof ResizeObserver === 'undefined') return;
    var els = [coverWrap(), coverStage(), card(), ctl()];
    var clean = [], i;
    for (i = 0; i < els.length; i++) if (els[i] && clean.indexOf(els[i]) < 0) clean.push(els[i]);
    var same = clean.length === geoRoTargets.length;
    for (i = 0; same && i < clean.length; i++) if (clean[i] !== geoRoTargets[i]) same = false;
    if (same && geoRo) return;
    geoRoTargets = clean;
    if (!geoRo){
      try{ geoRo = new ResizeObserver(function(){ scheduleGeom(30); }); }catch(e){ note('geoRo', e); return; }
    } else {
      try{ geoRo.disconnect(); }catch(e){}
    }
    for (i = 0; i < geoRoTargets.length; i++){ try{ geoRo.observe(geoRoTargets[i]); }catch(e){} }
  }

  function onGeomEvent(){
    observeRoTargets();
    ensureSheen();
    scheduleGeom(30);
    scheduleGeomLate(360);
  }
  function onTransitionEnd(e){
    try{
      if (!e) return;
      var t = e.target;
      if (t === coverStage() || t === coverWrap() || t === card()){
        var p = String(e.propertyName || '');
        if (!p || /width|height|left|top|transform|translate/.test(p)) scheduleGeom(0);
      }
    }catch(e2){}
  }

  /* ==========================================================================
     事件绑定 / 启动
     ========================================================================== */
  function onPointer(){
    /* W25-FX1：不在鼠标移动/进出时触发 applyW3State 或 scheduleFlipCheck 连锁重算（hover 归 W17） */
    return false;
  }

  function bindOnce(){
    if (document.__bmCoverCardW22Bound) return;
    document.__bmCoverCardW22Bound = true;
    /* W25-FX1：移除 window pointermove/pointerdown/mouseover/mouseout 与 document mouseover 的 onPointer/applyW3State 绑定 */
    window.addEventListener('resize', function(){ watch.has = false; onGeomEvent(); });
    window.addEventListener('scroll', function(){ scheduleGeom(60); }, { passive: true, capture: true });
    document.addEventListener('transitionend', onTransitionEnd, true);
    document.addEventListener('change', onGradUiChange, false);
    document.addEventListener('input', onGradUiChange, false);
    document.addEventListener('click', function(e){
      try{
        var t = e.target;
        if (t && t.closest && t.closest('#bmCleanStageBtn, #btnLook, #bmW22FsBtn, #layerPanelMount, #bmW18FxPanel, #bmW10SetPanel')) setTimeout(injectUi, 50);
      }catch(err){}
    }, true);
    try{
      var mo = new MutationObserver(function(){
        if (bd().classList.contains('bm-w6-ws')){ watchW3Card(); watchCtlEl(); }
        else { watch.has = false; }
        observeRoTargets();
        scheduleGeom(60);
      });
      mo.observe(document.documentElement, { attributes: true, attributeFilter: ['class'] });
      if (bd()) mo.observe(bd(), { attributes: true, attributeFilter: ['class', 'data-bm-motion'] });
    }catch(e){}
  }

  var bootTries = 0;
  function boot(){
    try{
      var c = card();
      if (!c || !w17()){
        if (bootTries++ < 60) setTimeout(boot, 250);
        return;
      }
      hookCardStyleProto();
      applyCardGradState();
      bindOnce();
      watchW3Card(); watchCtlEl();
      watchCardStyle(c);
      if (!HOME_READY) snapHome();
      /* W25-FX1：protectHome / hookStorage 猴补丁与 applyW3State 镜像启动均已移除（分域由 FX2 saveLayers 源头负责） */
      injectUi();
      ensureSheen();
      applyCardBgNow();
      observeRoTargets();
      syncCoverFxGeom();
      setTimeout(function(){ applyCardBgNow(); injectUi(); ensureSheen(); syncCoverFxGeom(); }, 300);
      setTimeout(function(){ injectUi(); ensureSheen(); syncCoverFxGeom(); }, 900);
      setTimeout(function(){ injectUi(); ensureSheen(); syncCoverFxGeom(); }, 1800);
      dbg.ready = true;
    }catch(e){ note('boot', e); }
  }

  window.__bmCoverCardW22 = {
    version: VERSION,
    getGrad: function(){ return { cardOn: !!stG.cardOn, k: stG.k, sheenOn: !!stG.sheenOn, cardAlpha: curA }; },
    setCardGrad: function(on){ return setCardGrad(on, true); },
    setCoverSheen: function(on){ return setCoverSheen(on, true); },
    setCardK: function(k){ return setCardK(k, true); },
    syncCoverFxGeom: function(){ return syncCoverFxGeom(); },
    debug: function(){
      return {
        version: VERSION, ready: dbg.ready, mode: mode(), revealed: isRevealed(),
        home: HOME ? JSON.parse(JSON.stringify(HOME)) : null,
        mainCaptured: false, guard: false,
        grad: { cardOn: !!stG.cardOn, k: stG.k, sheenOn: !!stG.sheenOn, cardAlpha: curA },
        geom: { syncs: dbg.geomSyncs, writes: dbg.geomWrites, lastErr: dbg.lastGeomErr, skippedKtv: dbg.geomSkippedKtv },
        stats: {
          flips: dbg.flips, flipFrames: dbg.flipFrames, flipPending: dbg.flipPending,
          w3Sync: dbg.w3Sync, w3Reveal: dbg.w3Reveal, w3Collapse: dbg.w3Collapse, w3PatrolSaved: dbg.w3PatrolSaved,
          homeRestore: dbg.homeRestore, snapRefresh: dbg.snapRefresh, fxSaves: dbg.fxSaves, mainSaves: dbg.mainSaves, saveCalls: dbg.saveCalls,
          bgIntercept: dbg.bgIntercept, bgEnsure: dbg.bgEnsure, bgRestore: dbg.bgRestore,
          geomSyncs: dbg.geomSyncs, geomWrites: dbg.geomWrites,
          lastRestore: dbg.lastRestore,
          raf: flipRaf ? 1 : 0,
          geoPending: (geoSoon || geoLate || saveGT) ? 1 : 0
        },
        errors: dbg.errors.slice()
      };
    },
    _test: {
      applyW3State: applyW3State,
      checkFlip: checkFlip,
      snapHome: snapHome,
      restoreHome: restoreHome,
      protectHome: protectHome,
      startFlip: startFlip,
      watch: function(){ return { has: watch.has, cy: watch.cy, rev: watch.rev }; },
      syncCoverFxGeom: syncCoverFxGeom,
      applyCardBgNow: applyCardBgNow,
      injectUi: injectUi,
      syncUiState: syncUiState,
      ensureSheen: ensureSheen
    }
  };

  // 首屏即同步开关根类，避免闪烁
  applyCardGradState();
  hookCardStyleProto();

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
