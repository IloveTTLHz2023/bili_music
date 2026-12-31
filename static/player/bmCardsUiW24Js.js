
(function(){
  'use strict';
  if (window.__bmCardsUIW24 && window.__bmCardsUIW24.version) return;

  var VERSION = 'w25-ui-1';
  var LS_KEY = 'bm_w24_cardsui_v1';
  var LS_LYR_LEGACY = 'bm_w22_lyr_pos';
  var LS_W9 = 'bm_w9_card_layout_v2';

  function $(id){ return document.getElementById(id); }
  function $$(s, r){ try{ return Array.prototype.slice.call((r || document).querySelectorAll(s)); }catch(e){ return []; } }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return o; } }
  function lsGet(k, d){ try{ var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); }catch(e){ return d; } }
  function lsSet(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }
  function byIdIn(el, s){ try{ return el && el.querySelector ? el.querySelector(s) : null; }catch(e){ return null; } }
  function setCls(el, c, on){ if (el && el.classList && el.classList.contains(c) !== !!on){ try{ el.classList.toggle(c, !!on); }catch(e){} } }
  function setVar(el, k, v){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(k) !== v) el.style.setProperty(k, v); }catch(e){} }
  function delVar(el, k){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(k) !== '') el.style.removeProperty(k); }catch(e){} }
  function setStyle(el, k, v){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(k) !== v) el.style.setProperty(k, v); }catch(e){} }
  function setStyleImp(el, k, v){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(k) !== v || el.style.getPropertyPriority(k) !== 'important') el.style.setProperty(k, v, 'important'); }catch(e){} }
  function delStyleImp(el, k){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(k) !== '') el.style.removeProperty(k); }catch(e){} }
  function escHtml(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c]; }); }
  function toast(msg, ms){
    try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(msg, ms || 1800); return; } }catch(e){}
  }
  function boardApi(){ return window.__bmBoard || null; }
  function w22l(){ return window.__bmW22LyricUI || null; }
  function w9(){ return window.__bmW9Card || null; }
  function cardWrap(){ return document.querySelector('#stage > .now-card'); }
  function isBoardGrid(){
    var c = cardWrap();
    return !!(c && c.getAttribute('data-bm-board'));
  }

  /* ==================== 状态与持久化 ==================== */
  var PC_KEYS = ['cover', 'lyric', 'que', 'cm', 'mon'];
  function defPerCardOne(){
    return {
      cover: { follow: true, alpha: 78, blur: 14, baseHex: '' },
      lyric: { follow: true, alpha: 78, blur: 14, baseHex: '' },
      que:   { follow: true, alpha: 78, blur: 14, baseHex: '' },
      cm:    { follow: true, alpha: 78, blur: 14, baseHex: '' },
      mon:   { follow: true, alpha: 78, blur: 14, baseHex: '' }
    };
  }
  function normPerOne(src, fb){
    var o = { follow: fb.follow !== false, alpha: clamp(num(src && src.alpha, fb.alpha), 0, 100), blur: clamp(num(src && src.blur, fb.blur), 0, 40), baseHex: '' };
    if (src && src.follow === false) o.follow = false;
    if (src && typeof src.baseHex === 'string' && /^#[0-9a-f]{6}$/i.test(src.baseHex)) o.baseHex = src.baseHex;
    return o;
  }
  function normPerCard(src){
    var def = defPerCardOne(), out = defPerCardOne();
    PC_KEYS.forEach(function(k){ out[k] = normPerOne(src && src[k], def[k]); });
    return out;
  }
  var DEF_SKIN = {
    unified: true, master: 100, alpha: 0.78, baseRgb: '17, 22, 36', baseHex: '#111624',
    borderOn: true, borderAlpha: 0.24, borderHex: '#9ec0f0', blur: 14, radius: 14, grain: 0,
    gradK: 65, gradAnim: false, colorMode: 'solid', ghost: false, preGhost: null, perCard: defPerCardOne(), userCardOn: null
  };
  var S = {
    v: 1, skin: clone(DEF_SKIN),
    monAutoHide: true, monManualOpen: false, monCollapsed: false, monTitle: '',
    ratios: { land: null, port: null }, cardSizes: { land: {}, port: {} },
    lyrPos: null, cm3Pref: 'merged'
  };
  (function loadS(){
    var j = null;
    try{ var sr = sessionStorage.getItem(LS_KEY); if (sr) j = JSON.parse(sr); }catch(_ess){}
    if (!j || typeof j !== 'object') j = lsGet(LS_KEY, null);
    if (!j || typeof j !== 'object') return;
    if (j.skin && typeof j.skin === 'object'){
      var sk = j.skin;
      if (typeof sk.unified === 'boolean') S.skin.unified = sk.unified;
      if (sk.master != null) S.skin.master = clamp(num(sk.master, 100), 0, 100);
      if (sk.alpha != null) S.skin.alpha = clamp(num(sk.alpha, 0.78), 0, 1);   /* W25：允许拉到 0% */
      if (typeof sk.baseRgb === 'string' && /^\d+\s*,\s*\d+\s*,\s*\d+$/.test(sk.baseRgb)) S.skin.baseRgb = sk.baseRgb;
      if (typeof sk.baseHex === 'string' && /^#[0-9a-f]{6}$/i.test(sk.baseHex)){ S.skin.baseHex = sk.baseHex; S.skin.baseRgb = hexToRgb(sk.baseHex).join(', '); }
      else { S.skin.baseHex = rgbToHex(S.skin.baseRgb.split(',').map(function(x){ return parseInt(x, 10) || 0; })); }
      if (typeof sk.borderOn === 'boolean') S.skin.borderOn = sk.borderOn;
      if (sk.borderAlpha != null) S.skin.borderAlpha = clamp(num(sk.borderAlpha, 0.24), 0, 0.85);
      if (typeof sk.borderHex === 'string' && /^#[0-9a-f]{6}$/i.test(sk.borderHex)) S.skin.borderHex = sk.borderHex;
      if (sk.blur != null) S.skin.blur = clamp(num(sk.blur, 14), 0, 40);
      if (sk.radius != null) S.skin.radius = clamp(num(sk.radius, 14), 0, 28);
      if (sk.grain != null) S.skin.grain = clamp(num(sk.grain, 0), 0, 100);
      if (sk.gradK != null) S.skin.gradK = clamp(num(sk.gradK, 65), 0, 100);
      if (typeof sk.gradAnim === 'boolean') S.skin.gradAnim = sk.gradAnim;
      if (['solid', 'moodAll', 'perCard'].indexOf(sk.colorMode) >= 0) S.skin.colorMode = sk.colorMode;
      if (typeof sk.ghost === 'boolean') S.skin.ghost = sk.ghost;
      if (sk.preGhost && typeof sk.preGhost === 'object' && sk.preGhost.skin && typeof sk.preGhost.skin === 'object'){
        S.skin.preGhost = clone(sk.preGhost);
      }
      if (S.skin.ghost && !S.skin.preGhost) S.skin.ghost = false;
      S.skin.perCard = normPerCard(sk.perCard);
      if (typeof sk.userCardOn === 'boolean') S.skin.userCardOn = sk.userCardOn;
    }
    if (typeof j.monAutoHide === 'boolean') S.monAutoHide = j.monAutoHide;
    if (typeof j.monTitle === 'string') S.monTitle = j.monTitle.trim().slice(0, 24);
    if (j.ratios && typeof j.ratios === 'object'){
      if (j.ratios.land && typeof j.ratios.land === 'object') S.ratios.land = j.ratios.land;
      if (j.ratios.port && typeof j.ratios.port === 'object') S.ratios.port = j.ratios.port;
    }
    if (j.cardSizes && typeof j.cardSizes === 'object'){
      ['land', 'port'].forEach(function(mk){
        var src = j.cardSizes[mk];
        if (!src || typeof src !== 'object') return;
        Object.keys(src).forEach(function(k){
          var it = src[k];
          if (it && isFinite(Number(it.w)) && isFinite(Number(it.h)) && Number(it.w) > 80 && Number(it.h) > 60){
            S.cardSizes[mk][k] = { w: Math.round(Number(it.w)), h: Math.round(Number(it.h)) };
          }
        });
      });
    }
    if (j.lyrPos && typeof j.lyrPos === 'object' && isFinite(Number(j.lyrPos.x)) && isFinite(Number(j.lyrPos.y))){
      S.lyrPos = { x: Number(j.lyrPos.x), y: Number(j.lyrPos.y) };
    }
    if (j.cm3Pref === 'split') S.cm3Pref = 'split'; else if (['col', 'tab', 'merged'].indexOf(j.cm3Pref) >= 0) S.cm3Pref = 'merged';
  })();
  function saveS(){
    try{
      var cur = lsGet(LS_KEY, {});
      if (!cur || typeof cur !== 'object') cur = {};
      cur.v = 1; cur.skin = S.skin; cur.monAutoHide = !!S.monAutoHide; cur.monTitle = S.monTitle || '';
      cur.ratios = S.ratios; cur.cardSizes = S.cardSizes;
      cur.lyrPos = S.lyrPos ? { x: S.lyrPos.x, y: S.lyrPos.y } : { x: 0, y: 0 };
      cur.cm3Pref = S.cm3Pref || 'merged';
      lsSet(LS_KEY, cur);
      try{ sessionStorage.setItem(LS_KEY, JSON.stringify(cur)); }catch(_ess){}
      try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
    }catch(e){}
  }

  var CUR_LYR = { x: 0, y: 0 };   /* 当前已应用到 #lyricBox 的实际偏移 */

  /* ==================== 1) 模板 SVG 图标 ==================== */
  var TPL_META = {
    'single':    { label: '单卡布局', svg: '<rect x="3" y="3" width="42" height="26" rx="3"/>' },
    'duo-h':     { label: '左右二分', svg: '<rect x="3" y="3" width="19.5" height="26" rx="3"/><rect x="25.5" y="3" width="19.5" height="26" rx="3"/>' },
    'duo-v':     { label: '上下二分', svg: '<rect x="3" y="3" width="42" height="11.5" rx="3"/><rect x="3" y="17.5" width="42" height="11.5" rx="3"/>' },
    'trio-col':  { label: '三列并排（默认三卡）', svg: '<rect x="3" y="3" width="12" height="26" rx="2.5"/><rect x="18" y="3" width="12" height="26" rx="2.5"/><rect x="33" y="3" width="12" height="26" rx="2.5"/>' },
    'trio-left': { label: '三宫格·左一右二', svg: '<rect x="3" y="3" width="19.5" height="26" rx="3"/><rect x="25.5" y="3" width="19.5" height="11.5" rx="3"/><rect x="25.5" y="17.5" width="19.5" height="11.5" rx="3"/>' },
    'trio-right':{ label: '三宫格·右一左二', svg: '<rect x="3" y="3" width="19.5" height="11.5" rx="3"/><rect x="3" y="17.5" width="19.5" height="11.5" rx="3"/><rect x="25.5" y="3" width="19.5" height="26" rx="3"/>' },
    'trio-row':  { label: '三宫格·上一下二', svg: '<rect x="3" y="3" width="42" height="11.5" rx="3"/><rect x="3" y="17.5" width="19.5" height="11.5" rx="3"/><rect x="25.5" y="17.5" width="19.5" height="11.5" rx="3"/>' },
    'trio-top':  { label: '三宫格·上二下一', svg: '<rect x="3" y="3" width="19.5" height="11.5" rx="3"/><rect x="25.5" y="3" width="19.5" height="11.5" rx="3"/><rect x="3" y="17.5" width="42" height="11.5" rx="3"/>' },
    'grid2x2':   { label: '四宫格', svg: '<rect x="3" y="3" width="19.5" height="11.5" rx="3"/><rect x="25.5" y="3" width="19.5" height="11.5" rx="3"/><rect x="3" y="17.5" width="19.5" height="11.5" rx="3"/><rect x="25.5" y="17.5" width="19.5" height="11.5" rx="3"/>' },
    'quad-col':  { label: '四列并排', svg: '<rect x="3" y="3" width="9.3" height="26" rx="2"/><rect x="13.9" y="3" width="9.3" height="26" rx="2"/><rect x="24.8" y="3" width="9.3" height="26" rx="2"/><rect x="35.7" y="3" width="9.3" height="26" rx="2"/>' }
  };
  function svgClean(key){
    var m = TPL_META[key]; if (!m) return '';
    return '<svg class="w24-tpl-svg" viewBox="0 0 48 32" width="46" height="30" aria-hidden="true" focusable="false">'
      + '<g class="c">' + m.svg + '</g></svg>';
  }
  function applyTplIcons(){
    var pop = $('bmW22BoardPop'); if (!pop) return 0;
    var tplsBox = byIdIn(pop, '.w22p-tpls');
    /* 防御性补齐：即使旧 board 模板按钮未更新，也保证 10 个 SVG 模板入口齐全（无新增 id） */
    if (tplsBox){
      Object.keys(TPL_META).forEach(function(k){
        if (!pop.querySelector('[data-bm22-tpl="' + k + '"]')){
          var b = document.createElement('button');
          b.type = 'button'; b.className = 'w22p-btn'; b.setAttribute('data-bm22-tpl', k);
          tplsBox.appendChild(b);
        }
      });
    }
    var n = 0;
    $$('[data-bm22-tpl]', pop).forEach(function(b){
      var key = b.getAttribute('data-bm22-tpl');
      var m = TPL_META[key]; if (!m) return;
      setCls(b, 'w24-tpl-ico', true);
      if (b.getAttribute('data-w24-ico') !== key || !byIdIn(b, 'svg.w24-tpl-svg') || (b.textContent || '').trim() !== ''){
        b.innerHTML = svgClean(key);
        b.setAttribute('data-w24-ico', key);
      }
      if (b.getAttribute('aria-label') !== m.label) b.setAttribute('aria-label', m.label);
      var wantTitle = m.label + '（点选启用此布局模板）';
      if (b.getAttribute('title') !== wantTitle) b.setAttribute('title', wantTitle);
      n++;
    });
    return n;
  }

  /* ==================== 4) 共享卡片外观 ==================== */
  function hexToRgb(hex, fb){
    var m = String(hex || '').trim().match(/^#([0-9a-f]{6})$/i);
    if (!m) return fb || [17, 22, 36];
    var v = parseInt(m[1], 16);
    return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
  }
  function rgbToHex(rgb){
    return '#' + rgb.map(function(x){ var h = clamp(Math.round(x), 0, 255).toString(16); return h.length < 2 ? '0' + h : h; }).join('');
  }
  function rgbTriplet(rgb){ return rgb.map(function(x){ return clamp(Math.round(x), 0, 255); }).join(', '); }

  /* W25 外观协调器：S.skin 为唯一门面，单向同步 CSS 变量、W1 透明度与 covercard 渐变，杜绝多方向内联互写 */
  var SKIN_SYNCING = false, CC_SYNCING = false;
  var PC_EL_MAP = { cover: 'bmW6Ctl', lyric: 'lyricBox', que: 'bmW6Que', cm: 'bmW22CmWrap', mon: 'bmW15Card' };
  function w1AlphaApi(){ return window.__bmW1Alpha || null; }
  function coverApi(){ return window.__bmCoverCardW22 || null; }

  /* 磨砂颗粒度：纯静态内联 SVG feTurbulence 噪点贴图（slope 控制颗粒强度），不用 canvas / rAF / 伪元素 */
  function grainDataUri(grain){
    var g = clamp(num(grain, 0), 0, 100);
    if (g < 0.5) return 'none';
    var slope = (g / 100 * 0.2).toFixed(4);
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">'
      + '<filter id="bm25-grain-n" x="0" y="0" width="100%" height="100%">'
      + '<feTurbulence type="fractalNoise" baseFrequency="0.85" numOctaves="2" seed="7" stitchTiles="stitch"/>'
      + '<feColorMatrix type="saturate" values="0"/>'
      + '<feComponentTransfer><feFuncA type="linear" slope="' + slope + '" intercept="0"/></feComponentTransfer>'
      + '</filter><rect width="128" height="128" filter="url(#bm25-grain-n)"/></svg>';
    return 'url("data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg) + '")';
  }

  /* 各面板「各自情绪色」默认色板（粉/蓝/紫/青/琥珀，均取自现有主题色族，不覆盖封面唱片纹理） */
  var PC_TINT = { cover: '251, 114, 153', lyric: '94, 209, 255', que: '185, 139, 255', cm: '59, 227, 200', mon: '255, 179, 71' };
  var PC_NAMES = { cover: '封面', lyric: '歌词', que: '队列', cm: '评论', mon: '监控' };
  function applyPerCardLocal(ghost, m, kMult){
    var sk = S.skin;
    var pcMode = (!ghost && sk.unified && sk.colorMode === 'perCard');
    PC_KEYS.forEach(function(k){
      var el = $(PC_EL_MAP[k]); if (!el || !el.style) return;
      var p = sk.perCard[k] || { follow: true };
      if (!sk.unified || ghost || p.follow){
        if (k === 'lyric' && sk.unified && !ghost){
          var lyA = 0.78;
          try{ var pv = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--pm-lyr-bg-alpha')); if (isFinite(pv)) lyA = pv; }catch(_el){}
          setVar(el, '--bm-ui-card-alpha', String(Math.round(lyA * 10000) / 10000));
        } else {
          delVar(el, '--bm-ui-card-alpha');
        }
        delVar(el, '--bm-ui-card-blur');
        delVar(el, '--bm-ui-card-bg-a');
      } else {
        setVar(el, '--bm-ui-card-alpha', (Math.round(clamp(num(p.alpha, 78), 0, 100) / 100 * m * 1000) / 1000).toString());
        setVar(el, '--bm-ui-card-blur', (Math.round(clamp(num(p.blur, 14), 0, 40) * m * 10) / 10) + 'px');
        if (p.baseHex && /^#[0-9a-f]{6}$/i.test(p.baseHex)) setVar(el, '--bm-ui-card-bg-a', rgbTriplet(hexToRgb(p.baseHex)));
        else delVar(el, '--bm-ui-card-bg-a');
      }
      if (pcMode){
        var tint = (p.baseHex && /^#[0-9a-f]{6}$/i.test(p.baseHex)) ? rgbTriplet(hexToRgb(p.baseHex)) : PC_TINT[k];
        var locScale = (ghost || m <= 0.001) ? 0 : ((p.follow !== false) ? 1 : clamp(num(p.alpha, 78) / 78, 0, 3));
        var kf = clamp(num(kMult, 0) * locScale, 0, 4);
        setVar(el, '--bm-ui-pc-img', kf > 0.001 ? ('var(--bm-ui-grain-img), linear-gradient(135deg, rgba(' + tint + ', ' + (0.22 * kf).toFixed(3) + ') 0%, rgba(' + tint + ', ' + (0.07 * kf).toFixed(3) + ') 52%, rgba(' + tint + ', 0) 100%))') : 'var(--bm-ui-grain-img)');
      } else {
        delVar(el, '--bm-ui-pc-img');
      }
    });
  }

  function applySkin(){
    var sk = S.skin;
    var root = document.documentElement;
    if (!root || SKIN_SYNCING) return;
    SKIN_SYNCING = true;
    try{
      var ghost = !!sk.ghost;
      var m = ghost ? 0 : clamp(num(sk.master, 100), 0, 100) / 100;
      var alphaEff = ghost ? 0 : clamp(num(sk.alpha, 0.78), 0, 1) * m;
      var ba = (sk.borderOn && !ghost) ? Math.round(clamp(num(sk.borderAlpha, 0.24), 0, 0.85) * m * 1000) / 1000 : 0;
      var blurEff = ghost ? 0 : clamp(num(sk.blur, 14), 0, 40) * m;
      var parts = sk.baseRgb.split(',').map(function(s){ return clamp(parseInt(s, 10) || 0, 0, 255); });
      var rgbA = (parts.length === 3) ? parts : [17, 22, 36];
      var rgbB = [clamp(rgbA[0] + 5, 0, 255), clamp(rgbA[1] + 4, 0, 255), clamp(rgbA[2] + 10, 0, 255)];
      root.classList.toggle('bm-w24-uni-card', !!sk.unified);
      root.classList.toggle('bm-ui-ghost', ghost);
      root.classList.toggle('bm-ui-mood-on', !!(!ghost && sk.unified && sk.colorMode === 'moodAll'));
      setVar(root, '--bm-ui-card-bg-a', rgbTriplet(rgbA));
      setVar(root, '--bm-ui-card-bg-b', rgbTriplet(rgbB));
      setVar(root, '--bm-ui-card-alpha', (Math.round(alphaEff * 1000) / 1000).toString());
      setVar(root, '--bm-ui-card-border-alpha', ba.toString());
      setVar(root, '--bm-ui-card-border', 'rgba(' + sk.borderHex.slice(1).match(/.{2}/g).map(function(h){ return parseInt(h, 16); }).join(', ') + ', ' + ba + ')');
      setVar(root, '--bm-ui-card-blur', (Math.round(blurEff * 10) / 10) + 'px');
      setVar(root, '--bm-ui-card-radius', Math.round(clamp(sk.radius, 0, 28) * 10) / 10 + 'px');
      setVar(root, '--bm-ui-card-border-w', '1px');
      setVar(root, '--bm-ui-card-shadow', (ghost || ba <= 0.001) ? 'none' : ('0 10px 26px rgba(0, 0, 0, ' + (0.26 * Math.min(1, m)).toFixed(3) + ')'));
      setVar(root, '--bm-ui-chrome-alpha', (Math.round(alphaEff * 1000) / 1000).toString());
      setVar(root, '--bm-ui-alpha-k', String(Math.round(Math.min(1.28, alphaEff / 0.78) * 10000) / 10000));
      setVar(root, '--bm-ui-lyr-alpha-k', String(Math.round(Math.min(1.28, alphaEff / 0.78) * 10000) / 10000));
      setVar(root, '--bm-ui-grain-img', ghost ? 'none' : grainDataUri(sk.grain));
      var gk = clamp(num(sk.gradK, 65), 0, 100);
      setVar(root, '--bm-ui-grad-k', String(Math.round(gk / 65 * 1000) / 1000));
      /* W27：渐变统一受「gradK × 不透明度有效值 alphaEff」线性控制；消除 m 重复相乘的平方衰减，alphaEff=0 时严格归零 */
      var alphaScale = clamp(alphaEff / 0.78, 0, 2);
      var kMult = (ghost || m <= 0.001 || alphaEff <= 0.0005) ? 0 : (gk / 65) * alphaScale;
      var kMultStr = String(Math.round(kMult * 1000) / 1000);
      var beforeOp = String(Math.round(clamp(kMult * 0.85, 0, 1) * 1000) / 1000);
      var afterOp = String(Math.round(clamp(kMult * 0.32, 0, 0.5) * 1000) / 1000);
      setVar(root, '--bm-cg-k', kMultStr);
      setVar(root, '--bm-grad-before-op', beforeOp);
      setVar(root, '--bm-grad-after-op', afterOp);
      setCls(root, 'bm26-grad-anim', !!sk.gradAnim && !ghost && kMult > 0.001);
      /* 外层 ws 容器不铺渐变（--bm-cg-k 置 0），封面卡 #bmW6Ctl 与其余卡片按 kMult 承载统一渐变 */
      var cwEl = document.querySelector('#stage > .now-card');
      var ctlEl = $('bmW6Ctl');
      if (sk.unified){
        if (cwEl) setVar(cwEl, '--bm-cg-k', '0');
        if (ctlEl) setVar(ctlEl, '--bm-cg-k', kMultStr);
      } else {
        if (cwEl) delVar(cwEl, '--bm-cg-k');
        if (ctlEl) delVar(ctlEl, '--bm-cg-k');
      }
      var ga1 = (0.20 * kMult).toFixed(3), ga2 = (0.08 * kMult).toFixed(3), ga3 = (0.17 * kMult).toFixed(3);
      setVar(root, '--bm-ui-card-grad', 'linear-gradient(135deg, rgba(var(--pk, 251,114,153), ' + ga1 + ') 0%, rgba(var(--pk, 251,114,153), ' + ga2 + ') 32%, rgba(var(--bl, 35,173,229), ' + ga2 + ') 68%, rgba(var(--bl, 35,173,229), ' + ga3 + ') 100%)');
      var bgImg = (ghost || alphaEff <= 0.0005) ? 'none' : (kMult > 0.001 ? 'var(--bm-ui-grain-img), var(--bm-ui-card-grad)' : 'var(--bm-ui-grain-img)');
      setVar(root, '--bm-ui-card-bg-img', bgImg);
      applyPerCardLocal(ghost, m, kMult);

      /* W27：移除 applySkin 内无条件 w1.set 反写（旧逻辑在启动/改渐变/改模糊时把 W1 cardBg/lyrBg 强改成 sk.alpha*m 并落盘，
         造成先全透再弹回）；W1 与 W24 改由 bm-w1-alpha-applied / bm-w24-skin-applied 事件桥按真实输入源同步。 */
      /* 统一外观下按 kMult 同步 covercard cardOn：kMult>0 时开启 covercard 渐变与光晕（视觉强度由 --bm-cg-k 控制），0 或 ghost 时关闭 */
      try{
        var cc = coverApi();
        if (cc && typeof cc.getGrad === 'function' && typeof cc.setCardGrad === 'function'){
          var curCardOn = !!cc.getGrad().cardOn;
          if (sk.userCardOn == null && sk.unified) sk.userCardOn = curCardOn;
          if (!CC_SYNCING){
            CC_SYNCING = true;
            try{
              if (!sk.unified){
                if (typeof sk.userCardOn === 'boolean' && curCardOn !== sk.userCardOn) cc.setCardGrad(sk.userCardOn);
              } else {
                var wantOn = !ghost && kMult > 0.001;
                if (curCardOn !== wantOn) cc.setCardGrad(wantOn);
              }
            } finally { CC_SYNCING = false; }
          }
        }
      }catch(e){}
      /* setCardGrad / applyCardGradState 会写 root --bm-cg-k，最后重申一次确保 root 也是有效 kMult */
      setVar(root, '--bm-cg-k', kMultStr);
      if (sk.unified && ctlEl) setVar(ctlEl, '--bm-cg-k', kMultStr);
    } finally {
      SKIN_SYNCING = false;
    }
    try{ window.dispatchEvent(new CustomEvent('bm-w24-skin-applied', { detail: { alphaEff: alphaEff, blurEff: blurEff, ghost: !!ghost, unified: !!sk.unified } })); }catch(_esk){}
  }

  function setSkin(patch, opts){
    opts = opts || {};
    if (!patch || typeof patch !== 'object') return getSkin();
    if (typeof patch.ghost === 'boolean' && patch.ghost !== !!S.skin.ghost){
      setGhost(patch.ghost);
    }
    /* 在 ghost 态直接拖分 bar 时先退出 ghost，保证拖动必有视觉反馈 */
    var touchesVal = ['alpha', 'blur', 'borderStrength', 'borderAlpha', 'master', 'grain', 'gradK'].some(function(k){ return patch[k] != null; });
    if (S.skin.ghost && touchesVal) setGhost(false);
    var sk = S.skin;
    if (opts.fromInput && !sk.unified) sk.unified = true;   /* classic 下拖滑条自动进入统一编辑，不留假滑条 */
    if (typeof patch.unified === 'boolean') sk.unified = patch.unified;
    if (patch.master != null) sk.master = clamp(num(patch.master, sk.master), 0, 100);
    if (patch.alpha != null) sk.alpha = clamp(num(patch.alpha, sk.alpha), 0, 1);
    if (patch.baseHex && /^#[0-9a-f]{6}$/i.test(patch.baseHex)){
      sk.baseHex = patch.baseHex; sk.baseRgb = rgbTriplet(hexToRgb(patch.baseHex));
    }
    if (typeof patch.borderOn === 'boolean') sk.borderOn = patch.borderOn;
    if (patch.borderAlpha != null) sk.borderAlpha = clamp(num(patch.borderAlpha, sk.borderAlpha), 0, 0.85);
    if (patch.borderStrength != null) sk.borderAlpha = Math.round(clamp(num(patch.borderStrength, 28), 0, 100) / 100 * 0.85 * 1000) / 1000;
    if (patch.borderHex && /^#[0-9a-f]{6}$/i.test(patch.borderHex)) sk.borderHex = patch.borderHex;
    if (patch.blur != null) sk.blur = clamp(num(patch.blur, sk.blur), 0, 40);
    if (patch.radius != null) sk.radius = clamp(num(patch.radius, sk.radius), 0, 28);
    if (patch.grain != null) sk.grain = clamp(num(patch.grain, sk.grain), 0, 100);
    if (patch.colorMode && ['solid', 'moodAll', 'perCard'].indexOf(patch.colorMode) >= 0) sk.colorMode = patch.colorMode;
    if (patch.perCard && typeof patch.perCard === 'object'){
      var merged = {};
      PC_KEYS.forEach(function(k){ merged[k] = (patch.perCard[k] && typeof patch.perCard[k] === 'object') ? Object.assign({}, sk.perCard[k], patch.perCard[k]) : sk.perCard[k]; });
      sk.perCard = normPerCard(merged);
    }
    if (typeof patch.gradAnim === 'boolean') sk.gradAnim = patch.gradAnim;
    if (patch.gradK != null){
      /* W26：gradK 0–100 直管全部卡片渐变强度；covercard 内部 k 同步 >=20 部分（视觉 0 由 --bm-cg-k=0 精确表达） */
      sk.gradK = clamp(Math.round(num(patch.gradK, sk.gradK)), 0, 100);
      try{
        var cc = coverApi();
        if (cc && typeof cc.setCardK === 'function' && sk.gradK >= 20 && Math.round(num(cc.getGrad().k, -1)) !== sk.gradK) cc.setCardK(sk.gradK);
      }catch(e){}
    }
    applySkin();
    saveS();
    if (!opts.noSyncUi) syncSkinUi();
    return getSkin();
  }
  function hookCoverCardK(){
    try{
      var cc = coverApi();
      if (!cc || cc.__bm26KHook || typeof cc.setCardK !== 'function') return;
      cc.__bm26KHook = true;
      var oSetK = cc.setCardK;
      cc.setCardK = function(k){
        var r = oSetK.apply(this, arguments);
        try{ if (!SKIN_SYNCING && S.skin && S.skin.unified) applySkin(); }catch(e){}
        return r;
      };
    }catch(e){}
  }
  function getSkin(){ return clone(S.skin); }

  /* 一键全透明露出视频：进入时快照，退出时按快照精确恢复所有滑条原值与 covercard/W1 背景设置 */
  function setGhost(on){
    on = !!on;
    var sk = S.skin;
    if (on === !!sk.ghost) return sk.ghost;
    if (on){
      var skinSnap = clone(sk);
      skinSnap.preGhost = null; skinSnap.ghost = false;
      var pg = { skin: skinSnap, cardOn: null, w1: null };
      try{ var cc = coverApi(); if (cc && cc.getGrad) pg.cardOn = !!cc.getGrad().cardOn; }catch(e){}
      try{ var w1 = w1AlphaApi(); if (w1 && w1.get){ var g = w1.get() || {}; pg.w1 = { bgBlur: g.bgBlur, mode: g.mode, maxAlpha: g.maxAlpha }; } }catch(e2){}
      sk.preGhost = pg;
      sk.ghost = true;
      applySkin();
      try{
        var w1s = w1AlphaApi();
        if (w1s && w1s.set) w1s.set({ bgBlur: 0, mode: 'glass', maxAlpha: 100, cardBg: 0, lyrBg: 0, cardBlur: 0 });
      }catch(e3){}
    } else {
      var pg0 = sk.preGhost;
      if (pg0 && pg0.skin){
        var restored = Object.assign(clone(DEF_SKIN), clone(pg0.skin));
        restored.perCard = normPerCard(restored.perCard);
        restored.ghost = false; restored.preGhost = null;
        S.skin = restored;
        try{
          var w1r = w1AlphaApi();
          if (w1r && w1r.set && pg0.w1){
            var wp = {};
            if (pg0.w1.bgBlur != null) wp.bgBlur = pg0.w1.bgBlur;
            if (pg0.w1.mode) wp.mode = pg0.w1.mode;
            if (pg0.w1.maxAlpha != null) wp.maxAlpha = pg0.w1.maxAlpha;
            w1r.set(wp);
          }
        }catch(e4){}
        S.skin.ghost = false;
        /* applySkin 再按恢复后的 S.skin 与 userCardOn/colorMode 对齐卡片与 covercard */
        applySkin();
        if (pg0.cardOn != null){
          try{
            var cc0 = coverApi();
            if (cc0 && cc0.getGrad().cardOn !== !!pg0.cardOn && S.skin.colorMode === 'perCard') cc0.setCardGrad(!!pg0.cardOn);
          }catch(e5){}
        }
      } else {
        sk.ghost = false;
        applySkin();
      }
    }
    saveS();
    syncSkinUi();
    return S.skin.ghost;
  }

  /* 背景视频本身模糊（W1 bgBlur）与亮度/不透明度（mainLayers mvAlpha）读写，不弹任何窗口 */
  function readBgBlur(){
    try{ var w1 = w1AlphaApi(); if (w1 && w1.get){ var g = w1.get() || {}; return Math.round(clamp(num(g.bgBlur, 0), 0, 40)); } }catch(e){}
    return 16;
  }
  function readMvAlpha(){
    try{
      var b = window.__bmLyrBridge, L = b && b.LS;
      var j = L ? L.get('layers_main', null) : lsGet('bm_layers_main', null);
      if (j && isFinite(Number(j.mvAlpha))) return Math.round(clamp(Number(j.mvAlpha), 15, 100));
    }catch(e){}
    return 90;
  }
  function setMvAlpha(v){
    v = Math.round(clamp(num(v, 90), 15, 100));
    try{
      /* 原图层面板已渲染时直接借原滑条触发原生 setter（内部 saveLayers + applyMainLayers 闭环） */
      var src = document.querySelector('input[data-lrng="mvAlpha"][data-lscope="main"]');
      if (src){
        src.value = String(v);
        src.dispatchEvent(new Event('input', { bubbles: true }));
        return;
      }
      var b = window.__bmLyrBridge, L = b && b.LS;
      var cur = L ? L.get('layers_main', null) : lsGet('bm_layers_main', null);
      if (!cur || typeof cur !== 'object') cur = {};
      var obj = Object.assign({}, cur, { mvAlpha: v });
      if (L) L.set('layers_main', obj); else localStorage.setItem('bm_layers_main', JSON.stringify(obj));
    }catch(e){}
    var bv = $('bgVideo');
    if (bv) bv.style.opacity = String(v / 100);
  }

  /* 外观控件 HTML（布局面板与设置页同源模板，只用 data-* 区分、不生成任何新 id） */
  function skinControlsHtml(ns){
    var rcls = ns === 'set' ? 'w24s-row' : 'w24-srow';
    function rng(key, min, max, label, title){
      return '<div class="' + rcls + '"><span title="' + escHtml(title || label) + '">' + label + '</span>'
        + '<input type="range" data-w24-skin="' + key + '" min="' + min + '" max="' + max + '" step="1" aria-label="' + label + '" title="' + escHtml(title || label) + '">'
        + '<b data-w24-skin-val="' + key + '"></b></div>';
    }
    function bgRng(key, min, max, label){
      return '<div class="' + rcls + '"><span>' + label + '</span>'
        + '<input type="range" data-w24-bgctl="' + key + '" min="' + min + '" max="' + max + '" step="1" aria-label="' + label + '">'
        + '<b data-w24-bgctl-val="' + key + '"></b></div>';
    }
    var h = '';
    /* 常用直出：总强度、一键露出视频、不透明度、卡片渐变强度（0–100 紧跟不透明度）、模糊、描边、渐变流动开关 */
    h += rng('master', 0, 100, '总显示强度', '同时缩放面板、侧边列表与队列容器的底色、描边与模糊强度（拉到 0 全部透明）');
    h += '<button type="button" class="w22p-btn w18-btn w25-ghost-btn" data-w24-ghost="1" aria-pressed="false">露出背景视频（一键全透明消描边）</button>';
    h += '<div class="w24-skin-grid' + (ns === 'set' ? ' bm25-skin-grid2' : '') + '">';
    h += rng('alpha', 0, 100, '面板不透明度', '控制面板、侧边歌单列表与渐变层的整体不透明度；拉到 0% 时渐变也一起隐去');
    h += rng('gradK', 0, 100, '卡片渐变强度', '控制所有卡片的情绪渐变与封面光晕强度（0% 为纯纯色无渐变，100% 最浓）');
    h += rng('blur', 0, 40, '磨砂模糊程度');
    h += rng('borderStrength', 0, 100, '描边强度');
    h += '</div>';
    h += '<div class="' + rcls + ' w25-grad-row"><span title="开启后卡片背景渐变缓慢流动；默认关闭以保持零动画开销">渐变流动动效</span>'
      + '<label class="w24-chk" title="开启卡片渐变缓慢流动（只动卡片背景渐变，不动文字与封面图）"><input type="checkbox" data-w24-skin="gradAnim">开启渐变流动（默认关）</label></div>';
    h += '<div class="' + rcls + '" style="margin-top:2px"><span>外观模式</span><div class="w24-seg2">'
      + '<button type="button" class="w22p-btn w18-btn" data-w24-skin-mode="unified">统一外观</button>'
      + '<button type="button" class="w22p-btn w18-btn" data-w24-skin-mode="classic">各自特色(旧)</button></div></div>';

    /* 折叠 1：颜色来源、描边色、圆角、颗粒度与背景视频清晰度（不重复放渐变强度滑条） */
    h += '<details class="w25-skin-det"><summary>颜色来源、描边色、圆角与背景画面清晰度</summary>';
    h += '<div class="w25-colorsrc-seg">'
      + '<button type="button" class="w22p-btn w18-btn" data-w24-colorsrc="solid" title="全部卡片统一底色与统一主题粉蓝渐变（可用上方卡片渐变强度拉到 0 变纯纯色）">统一主题色</button>'
      + '<button type="button" class="w22p-btn w18-btn" data-w24-colorsrc="moodAll" title="随当前歌曲情绪配色的统一渐变">统一情绪色</button>'
      + '<button type="button" class="w22p-btn w18-btn" data-w24-colorsrc="perCard" title="各卡片使用各自情绪色调（仍受卡片渐变强度控制）">卡片各自情绪色</button></div>';
    h += '<div class="' + rcls + '"><span>统一底色</span><input type="color" data-w24-skin="baseHex" aria-label="统一纯色底色"></div>';
    h += '<div class="' + rcls + '"><span>卡片描边</span><label class="w24-chk"><input type="checkbox" data-w24-skin="borderOn">启用描边</label><input type="color" data-w24-skin="borderHex" aria-label="描边颜色"></div>';
    h += rng('radius', 0, 28, '卡片圆角');
    h += rng('grain', 0, 100, '磨砂颗粒度');
    h += bgRng('bgBlur', 0, 40, '背景视频模糊');
    h += bgRng('mvAlpha', 15, 100, '背景画面亮度');
    h += '<div class="bm25-skin-note">总显示强度管全站面板与列表外框；卡片渐变强度管全部卡片渐变（含封面光晕，拉到 0 即无渐变）。性能保护开启时模糊可能被自动降级。</div></details>';

    /* 折叠 2：5 张面板各自微调（取消「跟随」后单独生效；W27 卡片式两列自适应网格，保留全部原 data 控件属性） */
    h += '<details class="w25-skin-det w25-pc-det"><summary>各面板单独微调（取消「跟随」即可单独调不透明度/模糊/底色）</summary>';
    h += '<div class="w25-pc-grid">';
    PC_KEYS.forEach(function(k){
      var nm = PC_NAMES[k] || k;
      var cur = (S.skin.perCard && S.skin.perCard[k]) || { follow: true, alpha: 78, blur: 14 };
      h += '<div class="w25-pc-item">'
        + '<div class="w25-pc-top"><span class="w25-pc-name" title="' + nm + '面板单独外观">' + nm + '</span>'
        + '<label class="w25-pc-follow" title="勾选后跟随全局统一外观；取消勾选可单独调节"><input type="checkbox" data-w24-pc-follow="' + k + '" aria-label="' + nm + '跟随全局外观">跟随</label>'
        + '<input type="color" class="w25-pc-color" data-w24-pc-color="' + k + '" aria-label="' + nm + '底色" title="单独底色（双击清空恢复全局底色）"></div>'
        + '<div class="w25-pc-row"><span>不透明度</span><input type="range" data-w24-pc-alpha="' + k + '" min="0" max="100" step="1" value="' + Math.round(cur.alpha) + '" data-bm-num-done="1" aria-label="' + nm + '不透明度"><b data-w24-pc-alpha-val="' + k + '">' + Math.round(cur.alpha) + '%</b></div>'
        + '<div class="w25-pc-row"><span>磨砂模糊</span><input type="range" data-w24-pc-blur="' + k + '" min="0" max="40" step="1" value="' + Math.round(cur.blur) + '" data-bm-num-done="1" aria-label="' + nm + '模糊"><b data-w24-pc-blur-val="' + k + '">' + Math.round(cur.blur) + 'px</b></div>'
        + '</div>';
    });
    h += '</div><div class="bm25-skin-note">取消「跟随」即可单独调该项；色块双击清空局部底色恢复全局。所有原有参数与事件保持不变。</div></details>';
    return h;
  }

  function setPerCard(key, patch){
    if (PC_KEYS.indexOf(key) < 0) return;
    var cur = S.skin.perCard[key] || { follow: true, alpha: 78, blur: 14, baseHex: '' };
    var merged = Object.assign({}, cur, patch || {});
    var one = {};
    one[key] = merged;
    var all = Object.assign({}, S.skin.perCard);
    all[key] = merged;
    S.skin.perCard = normPerCard(all);
    applySkin();
    saveS();
    syncSkinUi();
  }

  function controlCurrentVal(key){
    var sk = S.skin;
    if (key === 'master') return Math.round(clamp(num(sk.master, 100), 0, 100));
    if (key === 'alpha') return Math.round(clamp(num(sk.alpha, 0.78), 0, 1) * 100);
    if (key === 'borderStrength') return Math.round(clamp(num(sk.borderAlpha, 0), 0, 0.85) / 0.85 * 100);
    if (key === 'blur') return Math.round(clamp(num(sk.blur, 14), 0, 40));
    if (key === 'grain') return Math.round(clamp(num(sk.grain, 0), 0, 100));
    if (key === 'radius') return Math.round(clamp(num(sk.radius, 14), 0, 28));
    if (key === 'gradK') return Math.round(clamp(num(sk.gradK, 65), 0, 100));
    return 0;
  }
  function controlFmt(key, v){
    if (key === 'blur' || key === 'radius') return v + 'px';
    if (key === 'borderStrength') return (S.skin.borderOn && v > 0) ? (v + '%') : '关';
    return v + '%';
  }
  function setAttrIfDiff(el, k, v){ if (el.getAttribute(k) !== String(v)) el.setAttribute(k, String(v)); }

  /* 幂等同步全部外观控件：只在值/文本/状态确有变化时写 DOM，绝不引发循环 */
  function syncSkinUi(){
    var sk = S.skin;
    $$('[data-w24-skin-mode]').forEach(function(b){
      var on = b.getAttribute('data-w24-skin-mode') === (sk.unified ? 'unified' : 'classic');
      setCls(b, 'on', on);
      setAttrIfDiff(b, 'aria-pressed', on ? 'true' : 'false');
    });
    $$('[data-w24-colorsrc]').forEach(function(b){
      var on = b.getAttribute('data-w24-colorsrc') === sk.colorMode;
      setCls(b, 'on', on);
      setAttrIfDiff(b, 'aria-pressed', on ? 'true' : 'false');
    });
    $$('[data-w24-ghost]').forEach(function(b){
      setCls(b, 'on', !!sk.ghost);
      setAttrIfDiff(b, 'aria-pressed', sk.ghost ? 'true' : 'false');
      var txt = sk.ghost ? '已全透明露出视频 · 点击恢复原外观' : '露出背景视频（一键全透明消描边）';
      if (b.textContent !== txt) b.textContent = txt;
    });
    var baseHexNow = sk.baseHex || rgbToHex(sk.baseRgb.split(',').map(function(x){ return parseInt(x, 10); }));
    $$('[data-w24-skin]').forEach(function(el){
      var key = el.getAttribute('data-w24-skin');
      if (key === 'borderOn'){
        if (el.checked !== !!sk.borderOn) el.checked = !!sk.borderOn;
      } else if (key === 'gradAnim'){
        if (el.checked !== !!sk.gradAnim) el.checked = !!sk.gradAnim;
      } else if (key === 'baseHex'){
        if (document.activeElement !== el && String(el.value).toLowerCase() !== String(baseHexNow).toLowerCase()) el.value = baseHexNow;
      } else if (key === 'borderHex'){
        if (document.activeElement !== el && String(el.value).toLowerCase() !== String(sk.borderHex).toLowerCase()) el.value = sk.borderHex;
      } else if (el.type === 'range'){
        var v = String(controlCurrentVal(key));
        if (document.activeElement !== el && el.value !== v) el.value = v;
      }
    });
    $$('[data-w24-skin-val]').forEach(function(b){
      var key = b.getAttribute('data-w24-skin-val');
      var t = controlFmt(key, controlCurrentVal(key));
      if (b.textContent !== t) b.textContent = t;
    });
    $$('[data-w24-bgctl]').forEach(function(el){
      var k = el.getAttribute('data-w24-bgctl');
      var v = String(k === 'bgBlur' ? readBgBlur() : readMvAlpha());
      if (document.activeElement !== el && el.value !== v) el.value = v;
    });
    $$('[data-w24-bgctl-val]').forEach(function(b){
      var k = b.getAttribute('data-w24-bgctl-val');
      var t = k === 'bgBlur' ? (readBgBlur() + 'px') : (readMvAlpha() + '%');
      if (b.textContent !== t) b.textContent = t;
    });
    $$('[data-w24-pc-follow]').forEach(function(el){
      var k = el.getAttribute('data-w24-pc-follow'), p = sk.perCard[k];
      if (p && el.checked !== (p.follow !== false)) el.checked = (p.follow !== false);
    });
    $$('[data-w24-pc-alpha]').forEach(function(el){
      var k = el.getAttribute('data-w24-pc-alpha'), p = sk.perCard[k]; if (!p) return;
      var dis = p.follow !== false, v = String(Math.round(p.alpha));
      if (el.disabled !== dis) el.disabled = dis;
      if (document.activeElement !== el && el.value !== v) el.value = v;
      setAttrIfDiff(el, 'title', '不透明度 ' + v + '%');
    });
    $$('[data-w24-pc-blur]').forEach(function(el){
      var k = el.getAttribute('data-w24-pc-blur'), p = sk.perCard[k]; if (!p) return;
      var dis = p.follow !== false, v = String(Math.round(p.blur));
      if (el.disabled !== dis) el.disabled = dis;
      if (document.activeElement !== el && el.value !== v) el.value = v;
      setAttrIfDiff(el, 'title', '模糊 ' + v + 'px');
    });
    $$('[data-w24-pc-color]').forEach(function(el){
      var k = el.getAttribute('data-w24-pc-color'), p = sk.perCard[k]; if (!p) return;
      var dis = p.follow !== false, hex = p.baseHex || baseHexNow;
      if (el.disabled !== dis) el.disabled = dis;
      if (document.activeElement !== el && String(el.value).toLowerCase() !== String(hex).toLowerCase()) el.value = hex;
    });
    $$('[data-w24-pc-alpha-val]').forEach(function(el){
      var k = el.getAttribute('data-w24-pc-alpha-val'), p = sk.perCard[k]; if (!p) return;
      var t = Math.round(p.alpha) + '%'; if (el.textContent !== t) el.textContent = t;
    });
    $$('[data-w24-pc-blur-val]').forEach(function(el){
      var k = el.getAttribute('data-w24-pc-blur-val'), p = sk.perCard[k]; if (!p) return;
      var t = Math.round(p.blur) + 'px'; if (el.textContent !== t) el.textContent = t;
    });
  }

  function bindSkinInputEvents(rootEl){
    if (!rootEl || rootEl.__w25SkinBound) return;
    rootEl.__w25SkinBound = true;
    rootEl.addEventListener('input', function(e){
      try{
        var t = e.target; if (!t || !t.getAttribute) return;
        var key = t.getAttribute('data-w24-skin');
        if (key){
          if (key === 'borderOn'){ setSkin({ borderOn: !!t.checked }); return; }
          var patch = {}, fromInput = true;
          if (key === 'master') patch.master = Number(t.value);
          else if (key === 'alpha') patch.alpha = Number(t.value) / 100;
          else if (key === 'borderStrength'){ patch.borderStrength = Number(t.value); if (Number(t.value) > 0 && !S.skin.borderOn) patch.borderOn = true; }
          else if (key === 'blur') patch.blur = Number(t.value);
          else if (key === 'grain') patch.grain = Number(t.value);
          else if (key === 'radius') patch.radius = Number(t.value);
          else if (key === 'gradK') patch.gradK = Number(t.value);
          else if (key === 'baseHex') patch.baseHex = t.value;
          else if (key === 'borderHex') patch.borderHex = t.value;
          else fromInput = false;
          if (Object.keys(patch).length) setSkin(patch, { fromInput: fromInput });
          return;
        }
        var bgk = t.getAttribute('data-w24-bgctl');
        if (bgk){
          if (bgk === 'bgBlur'){ try{ var w1 = w1AlphaApi(); if (w1 && w1.set) w1.set({ bgBlur: clamp(Number(t.value), 0, 40) }); }catch(_e){} }
          else if (bgk === 'mvAlpha') setMvAlpha(Number(t.value));
          syncSkinUi();
          return;
        }
        var pa = t.getAttribute('data-w24-pc-alpha');
        if (pa){ setPerCard(pa, { follow: false, alpha: Number(t.value) }); return; }
        var pb = t.getAttribute('data-w24-pc-blur');
        if (pb){ setPerCard(pb, { follow: false, blur: Number(t.value) }); return; }
        var pc = t.getAttribute('data-w24-pc-color');
        if (pc){ setPerCard(pc, { baseHex: t.value }); return; }
      }catch(err){}
    }, false);
    rootEl.addEventListener('change', function(e){
      try{
        var t = e.target; if (!t || !t.getAttribute) return;
        var f = t.getAttribute('data-w24-pc-follow');
        if (f){
          if (!S.skin.unified) setSkin({ unified: true });
          setPerCard(f, { follow: !!t.checked });
          return;
        }
        if (t.getAttribute('data-w24-skin') === 'borderOn') setSkin({ borderOn: !!t.checked });
        if (t.getAttribute('data-w24-skin') === 'gradAnim') setSkin({ gradAnim: !!t.checked });
      }catch(err){}
    }, false);
    rootEl.addEventListener('dblclick', function(e){
      try{
        var t = e.target; if (!t || !t.getAttribute) return;
        var pc = t.getAttribute('data-w24-pc-color');
        if (pc){ e.preventDefault(); setPerCard(pc, { baseHex: '' }); syncSkinUi(); }
      }catch(err){}
    }, false);
  }

  /* ==================== 2) 统一布局面板构建与收口 ==================== */
  function secOf(pop, sel){
    var el = byIdIn(pop, sel);
    return (el && el.closest) ? el.closest('.w22p-sec') : null;
  }
  function makePopSec(id, innerHtml){
    var d = document.createElement('div');
    d.className = 'w22p-sec';
    if (id) d.id = id;
    d.innerHTML = innerHtml;
    return d;
  }

  var CM3_CUR = '';
  function activeCm3Mode(){
    /* W64：同框分页生效时，版式面板高亮当前同框方式（merged=合并一块 / split=分体覆盖） */
    if (window.__bm64Active && window.__bm64Active()) return (window.__bm64Mode ? window.__bm64Mode() : 'merged');
    if (isBoardGrid()){
      try{
        var b = boardApi(), st = b && b.state ? b.state('land') : null;
        if (st && st.order && st.order.indexOf('queue') >= 0 && st.order.indexOf('comments') >= 0){
          if (CM3_CUR === 'col' || CM3_CUR === 'split') return CM3_CUR;
          return st.tpl === 'trio-col' ? 'col' : 'split';
        }
      }catch(e){}
    }
    if (CM3_CUR === 'tab' || (CM3_CUR === '' && S.cm3Pref === 'tab' && !isBoardGrid())){
      if (CM3_CUR === 'tab') return 'tab';
    }
    return '';
  }
  function syncCmModeUi(){
    var cur = activeCm3Mode();
    $$('#bmW22BoardPop [data-bm64-mode]').forEach(function(b){
      var on = b.getAttribute('data-bm64-mode') === cur;
      setCls(b, 'on', on);
      setAttrIfDiff(b, 'aria-pressed', on ? 'true' : 'false');
    });
  }

  function syncMonPanelInputs(){
    var t = getMonTitle(), ah = !!S.monAutoHide;
    ['bm25-mon-title-inp', 'bm25-set-mon-title'].forEach(function(id){
      var inp = $(id);
      if (inp && document.activeElement !== inp && inp.value !== t) inp.value = t;
    });
    ['bm25-mon-title-preset', 'bm25-set-mon-preset'].forEach(function(id){
      var s = $(id);
      if (s && document.activeElement !== s){
        var want = ['控制台'].indexOf(t) >= 0 ? t : '';
        if (s.value !== want) s.value = want;
      }
    });
    var chk = $('bmW24MonAutoHideChk');
    if (chk && chk.checked !== ah) chk.checked = ah;
  }

  function enhanceBoardPop(){
    var pop = $('bmW22BoardPop');
    if (!pop) return false;
    pop.classList.add('w24-enhanced');
    var body = byIdIn(pop, '.w22p-body');
    if (body && pop.getAttribute('data-bm25-ui') !== '2'){
      var secVis = secOf(body, '[data-bm22-panel]');
      var secTpl = secOf(body, '.w22p-tpls');
      var secOrd = secOf(body, '.w22p-ord');
      var secContent = secOf(body, '[data-bm22-content]');
      var secMonSplit = secOf(body, '[data-bm22-split]');
      var secSub = secOf(body, '[data-bm22-sub]');
      var secAct = secOf(body, '[data-bm22-act="quad4"]');
      var oldCm = $('bm14CmlaySeg');
      var cmWrap = byIdIn(body, '.bm14-cmseg-wrap') || (oldCm && oldCm.closest ? oldCm.closest('.bm14-cmseg-wrap') : null);

      /* 1. 统一外观与透明度（置顶第一屏） */
      var skSec = $('bmW24SkinSec');
      if (!skSec){ skSec = makePopSec('bmW24SkinSec', ''); }
      skSec.innerHTML = '<div class="w22p-t">统一外观与透明度 <em>总强度 + 露出视频 + 分开调</em></div>' + skinControlsHtml('pop');
      bindSkinInputEvents(skSec);

      /* 2. 评论区与歌单三模式主控件 + 原 #bm14CmlaySeg 原节点收进 details */
      var cmSec = $('bmW24CmSec');
      if (cmSec && cmSec.parentNode) cmSec.parentNode.removeChild(cmSec);
      cmSec = makePopSec('bmW24CmSec',
        '<div class="w22p-t">歌曲列表 + 评论同框 <em>二选一 · 共用同一个方块</em></div>'
        + '<div class="w24-seg2">'
        + '<button type="button" class="w22p-btn w18-btn" data-bm64-mode="merged" title="合并一块（默认）：歌曲列表与评论共用同一个方块，点评论时整页横向滑动切换">合并一块</button>'
        + '<button type="button" class="w22p-btn w18-btn" data-bm64-mode="split" title="分体覆盖：点评论时评论块从歌单方块滑出并完全盖住旁边方块（歌单保留在旁）；窄屏/竖排/只剩一个方块时自动按合并一块滑动">分体覆盖</button></div>'
        + '<div class="w24-mini-note">默认「合并一块」：歌曲列表与评论是同一个方块的两页，点底部「评论」或卡片头页签即整页横向滑动（曲线 300ms）；「分体覆盖」：评论块滑入并盖住左/右相邻方块，歌单保留在旁；窗口太窄或只剩一个方块时自动退回「合并一块」。选择会记住，下次打开继续生效。</div>'
        + '<details class="w25-skin-det"><summary>与歌词卡的位置关系（旧版式 · 已停用）</summary></details>');
      if (cmWrap) byIdIn(cmSec, 'details').appendChild(cmWrap);

      /* 3. 字体统一设置直达 */
      var fontSec = $('bm25-font-jump-sec') || makePopSec('bm25-font-jump-sec',
        '<div class="w22p-t">全部文字字体 · 字号 · 描边</div>'
        + '<div class="w25-font-jump"><span>UI / 歌词 / K歌 / 弹幕</span>'
        + '<button type="button" class="w22p-btn" data-w24-act="openFontSet">字体 / 字号 / 描边设置 →</button></div>');

      /* 4. 快捷恢复（含复位卡片单独尺寸） */
      var qSec = $('bmW24QuickSec') || makePopSec('bmW24QuickSec',
        '<div class="w22p-t">快捷恢复 <em>不改动卡片内容</em></div>'
        + '<div class="w22p-act">'
        + '<button type="button" class="w22p-btn" data-w24-act="native3" title="退出多板块网格，回到 W6/W9 原生三卡布局">原生三卡</button>'
        + '<button type="button" class="w22p-btn" data-w24-act="equalCols" title="当前版式恢复默认均等比例">均分列宽</button>'
        + '<button type="button" class="w22p-btn" data-w24-act="resetLyrPos" title="歌词位置恢复到原位（不偏移）">复位歌词位置</button>'
        + '<button type="button" class="w22p-btn" data-w24-act="resetCardSizes" title="清除角柄单独拉出的卡片宽高，回到自适应">复位卡片尺寸</button></div>'
        + '<p class="w22p-hint">角柄只调本卡宽高，双击角柄恢复本卡；分隔条调相邻比例，双击均分相邻两卡；歌词只用顶边中央手柄移动。</p>');

      /* 5. 高级折叠：每块内容 / 监控二分 / 子栏位置（附监控改名+预设+自动收起）/ 原生底部 act */
      var advBox = $('bmW25UiBoardAdv');
      if (!advBox){
        advBox = document.createElement('details');
        advBox.className = 'w25-board-adv'; advBox.id = 'bmW25UiBoardAdv';
        advBox.innerHTML = '<summary>高级：每块内容与更多预设</summary>';
      }
      [secContent, secMonSplit, secSub, secAct].forEach(function(sec){ if (sec) advBox.appendChild(sec); });

      if (secSub && !$('bm25-mon-open-console')){
        var mrow = document.createElement('div');
        mrow.innerHTML = '<div class="w25-mon-set-row"><span>控制台</span>'
          + '<button type="button" class="w22p-btn w18-btn" id="bm25-mon-open-console" data-w54-open-console="1" title="打开唯一控制台窗口（命令 / 日志 / 性能 / 任务）">打开控制台 →</button></div>';
        while (mrow.firstChild) secSub.appendChild(mrow.firstChild);
        var cb = $('bm25-mon-open-console');
        if (cb) cb.addEventListener('click', function(e){
          try{ e.preventDefault(); e.stopPropagation(); }catch(_c0){}
          try{
            if (typeof window.__bmOpenMonitorConsole === 'function') window.__bmOpenMonitorConsole({ via: '布局面板' });
            else if (typeof window.__bmOpenMonitor === 'function') window.__bmOpenMonitor();
          }catch(_c1){}
        });
      }

      /* 一次性按目标顺序挂回 body（所有 body 子节点均在本排列或已进 advBox，单次即精确有序） */
      [skSec, secTpl, secVis, cmSec, secOrd, fontSec, qSec, advBox].forEach(function(n){ if (n) body.appendChild(n); });

      pop.setAttribute('data-bm25-ui', '2');
      var sub = byIdIn(pop, '.w22p-sub');
      if (sub && sub.textContent !== '外观透明度置顶 · 图标选版式 · 下拉换槽') sub.textContent = '外观透明度置顶 · 图标选版式 · 下拉换槽';
    }
    /* 非首次调用：仅做值级幂等同步，零结构重写（防 MO 循环） */
    applyTplIcons();
    syncSkinUi();
    syncCmModeUi();
    syncMonPanelInputs();
    return true;
  }

  function injectSettingsCard(){
    var panel = $('bmW10SetPanel'); if (!panel) return false;
    /* 新版 W25 设置：优先填充设置模板自带的同源宿主 #bmW25UiSkinHostFx，绝不另建重复外观卡 */
    if (panel.classList.contains('bm25-set')){
      var host = byIdIn(panel, '#bmW25UiSkinHostFx');
      if (!host) return false;
      if (host.getAttribute('data-mounted') !== '1'){
        host.innerHTML = skinControlsHtml('set');
        host.setAttribute('data-mounted', '1');
        bindSkinInputEvents(host);
      }
      syncSkinUi();
      return true;
    }
    /* 兼容旧版 settings（仅当没有 bm25-set 且没有 bm25 宿主节点时回退） */
    var fxPane = panel.querySelector('[data-w22-pane="fx"]');
    if (fxPane && !$('bmW24SkinSetCard') && !byIdIn(panel, '#bmW25UiSkinHostFx')){
      var sec = document.createElement('section');
      sec.className = 'w18-card'; sec.id = 'bmW24SkinSetCard';
      sec.innerHTML = '<div class="w18-ct">统一卡片外观（封面 / 歌词 / 队列 / 评论 / 监控）</div>'
        + skinControlsHtml('set')
        + '<div class="w22-row" style="margin-top:6px"><span>首页布局模板 / 列宽 / 歌词位置</span>'
        + '<button type="button" class="w18-btn pri" data-w24-open-uni="1">打开统一布局面板 →</button></div>';
      fxPane.appendChild(sec);
      bindSkinInputEvents(sec);
    }
    syncSkinUi();
    return !!$('bmW24SkinSetCard');
  }

  function legacyLayoutPopClose(){
    var pop = $('bmW9LayoutPop');
    if (pop && pop.classList.contains('on')) pop.classList.remove('on');
    var lbtn = $('bmW9LayoutBtn'); if (lbtn) setCls(lbtn, 'on', false);
    var b10 = $('bmW10LayoutBtn'); if (b10) setCls(b10, 'on', false);
    var dock = $('bmW10LayoutDock'); if (dock) setCls(dock, 'w10-show', false);
    setCls(document.body, 'bm-w10-layout-open', false);
  }

  function isUnifiedPanelOpen(){
    var pop = $('bmW22BoardPop');
    return !!(pop && pop.classList.contains('on') && !pop.classList.contains('w22p-transient'));
  }
  function closeSettingsIfOpen(){
    try{
      var p = $('bmW10SetPanel');
      if (p && !p.hidden){
        if (window.__bmW14S && typeof window.__bmW14S.close === 'function') window.__bmW14S.close();
        else if (window.__bmW10 && typeof window.__bmW10.closeSettings === 'function') window.__bmW10.closeSettings();
      }
    }catch(e){}
  }
  function syncPanelBodyClass(){
    try{ if (document.body) document.body.classList.toggle('w24-panel-open', isUnifiedPanelOpen()); }catch(e){}
  }
  function openUnifiedPanel(opts){
    opts = opts || {};
    legacyLayoutPopClose();
    /* 默认互斥：打开布局·外观面板即关闭设置中心（除非显式传 closeSettings:false） */
    if (opts.closeSettings !== false) closeSettingsIfOpen();
    /* 收起旧「⚙ 模式与设置」面板，避免多层叠放 */
    try{
      var up = $('bmW2UnifiedPanel');
      if (up && !up.hidden){ up.hidden = true; var ut = $('bmW2UnifiedToggle'); if (ut) setCls(ut, 'is-open', false); }
    }catch(e){}
    var pop = $('bmW22BoardPop');
    if (pop){ pop.classList.remove('w22p-transient'); }
    enhanceBoardPop();
    var b = boardApi();
    if (b && typeof b.openPanel === 'function'){
      try{ b.openPanel(); }catch(e){ if (pop) pop.classList.add('on'); }
    } else if (pop){
      pop.classList.add('on');
    }
    var p2 = $('bmW22BoardPop');
    if (p2) p2.classList.remove('w22p-transient');
    legacyLayoutPopClose();
    syncPanelBodyClass();
    return isUnifiedPanelOpen();
  }
  function closeUnifiedPanel(){
    legacyLayoutPopClose();
    var b = boardApi();
    if (b && typeof b.closePanel === 'function'){
      try{ b.closePanel(); }catch(e){}
    }
    var pop = $('bmW22BoardPop');
    if (pop){ pop.classList.remove('on', 'w22p-transient'); }
    setCls($('bmW22BoardBtn'), 'on', false);
    syncPanelBodyClass();
    return true;
  }
  function toggleUnifiedPanel(opts){
    if (isUnifiedPanelOpen()) return closeUnifiedPanel();
    return openUnifiedPanel(opts || { closeSettings: true });
  }

  function unifiedAutoArrange(){
    if (isBoardGrid() || (boardApi() && boardApi().isEnabled && boardApi().isEnabled())){
      try{ if (boardApi() && boardApi().resetRatios) boardApi().resetRatios(); }catch(e){}
      toast('已恢复当前板块模板默认比例', 1700);
    } else {
      equalizeColumns(true);
    }
  }
  function resetCardSizes(){
    S.cardSizes = { land: {}, port: {} };
    ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'].forEach(function(id){ clearCardSizeInline($(id)); });
    try{ if (w22l() && w22l().resetSize) w22l().resetSize(true); }catch(e){}
    saveS();
    applyCardSizes();
    return true;
  }
  function unifiedResetLayout(){
    if (boardApi() && ((boardApi().isEnabled && boardApi().isEnabled()) || isBoardGrid())){
      try{ boardApi().reset(); }catch(e){}
    }
    S.ratios = { land: null, port: null };
    clearAllBm24Fx();
    resetCardSizes();
    saveS();
    try{ mirrorRatiosToW9(500); }catch(e){}
    try{ if (w9() && w9().resetWeights) w9().resetWeights(); }catch(e){}
    mirrorRatiosToW9(500);
    toast('布局已恢复默认比例与默认卡片尺寸', 1800);
  }

  function wrapApis(){
    try{
      var b10 = window.__bmW10;
      if (b10 && !b10.__w24CardsHook){
        b10.__w24CardsHook = true;
        var oc = b10.closeLayoutPop;
        b10.openLayoutPop = function(){ return openUnifiedPanel(); };
        b10.toggleLayoutPop = function(){ return toggleUnifiedPanel(); };
        b10.closeLayoutPop = function(){ if (typeof oc === 'function') try{ oc(); }catch(e){} return closeUnifiedPanel(); };
      }
      var w14s = window.__bmW14S;
      if (w14s && !w14s.__w24CardsHook){
        w14s.__w24CardsHook = true;
        var ol = w14s.openLegacy;
        w14s.openLegacy = function(kind){
          if (kind === 'openLayout'){ openUnifiedPanel({ closeSettings: true }); return true; }
          if (kind === 'autoArrange'){ unifiedAutoArrange(); return true; }
          if (kind === 'resetLayout'){ unifiedResetLayout(); return true; }
          return ol.apply(this, arguments);
        };
      }
      var lu = w22l();
      if (lu && !lu.__w24CardsHook){
        lu.__w24CardsHook = true;
        ['resetPos', 'resetBox', 'fitBox'].forEach(function(fn){
          if (typeof lu[fn] === 'function'){
            var of = lu[fn];
            lu[fn] = function(){
              var r = of.apply(this, arguments);
              CUR_LYR.x = 0; CUR_LYR.y = 0;
              S.lyrPos = { x: 0, y: 0 };
              applyLyrOffset(0, 0, true);
              if (fn !== 'resetPos'){
                try{
                  var mk = modeKey();
                  if (S.cardSizes && S.cardSizes[mk]){ delete S.cardSizes[mk].lyr; saveS(); clearCardSizeInline($('lyricBox')); applyCardSizes(); }
                }catch(_e){}
              }
              return r;
            };
          }
        });
        if (typeof lu.getBox === 'function'){
          var ogb = lu.getBox;
          lu.getBox = function(){
            var r = ogb.apply(this, arguments) || {};
            r.pos = { x: CUR_LYR.x, y: CUR_LYR.y };
            return r;
          };
        }
      }
      if (lu && !lu.__w25SizeHook){
        lu.__w25SizeHook = true;
        if (typeof lu.resetSize === 'function'){
          var ors = lu.resetSize;
          lu.resetSize = function(){
            var r = ors.apply(this, arguments);
            try{
              var mk2 = modeKey();
              if (S.cardSizes && S.cardSizes[mk2]){ delete S.cardSizes[mk2].lyr; saveS(); }
              clearCardSizeInline($('lyricBox'));
              applyCardSizes();
            }catch(_e2){}
            return r;
          };
        }
      }
    }catch(e){}
  }

  /* ==================== 3) 统一拖拽缩放 ==================== */
  function modeKey(){
    var c = cardWrap();
    return (c && c.classList.contains('bm-w6-port')) ? 'port' : 'land';
  }
  function elKey(el){
    if (!el) return '';
    if (el.id === 'bmW6Ctl') return 'ctl';
    if (el.id === 'lyricBox') return 'lyr';
    if (el.id === 'bmW6Que') return 'que';
    if (el.id === 'bmW15Card') return 'monitor';
    return el.id || '';
  }
  function isHorizLayout(){
    var c = cardWrap(); if (!c) return true;
    if (c.classList.contains('bm-w6-port')) return false;
    try{ return getComputedStyle(c).flexDirection !== 'column'; }catch(e){ return true; }
  }
  function visibleFlexItems(){
    var c = cardWrap(); if (!c || isBoardGrid()) return [];
    var list = [];
    var ids = ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'];
    for (var i = 0; i < ids.length; i++){
      var el = $(ids[i]); if (!el || !c.contains(el)) continue;
      if (el.classList.contains('c9-off') || el.classList.contains('w22-off') || el.classList.contains('w18-mon-hide') || el.classList.contains('hidden')) continue;
      if (el.classList.contains('pm-lc-host')) continue;
      var cs; try{ cs = getComputedStyle(el); }catch(e){ continue; }
      if (!cs || cs.display === 'none' || cs.visibility === 'hidden') continue;
      var r = el.getBoundingClientRect();
      if (!(r.width > 4 && r.height > 4)) continue;
      list.push({
        el: el, key: elKey(el), rect: r,
        share: el.classList.contains('w18-mon-share') || el.classList.contains('w18-half')
      });
    }
    var horiz = isHorizLayout();
    list.sort(function(a, b){
      return horiz ? (a.rect.left - b.rect.left || a.rect.top - b.rect.top) : (a.rect.top - b.rect.top || a.rect.left - b.rect.left);
    });
    return list;
  }
  function readFx(el){
    if (!el) return 1;
    try{
      var raw = el.style.getPropertyValue('--bm24-fx');
      if (raw !== ''){ var v = parseFloat(raw); if (v > 0) return v; }
      var fg = parseFloat(getComputedStyle(el).flexGrow);
      if (fg > 0) return fg;
      var c9 = parseFloat(el.style.getPropertyValue('--c9-fx'));
      if (c9 > 0) return c9;
    }catch(e){}
    return 1;
  }
  function pairIndexForSplitter(sp, items){
    if (!sp || items.length < 2) return -1;
    var r = sp.getBoundingClientRect();
    var horiz = isHorizLayout();
    var sc = horiz ? (r.left + r.width / 2) : (r.top + r.height / 2);
    var best = -1, bestD = 1e18;
    for (var i = 0; i < items.length - 1; i++){
      var a = items[i].rect, b = items[i + 1].rect;
      var mid = horiz ? (a.right + b.left) / 2 : (a.bottom + b.top) / 2;
      var d = Math.abs(mid - sc);
      if (d < bestD){ bestD = d; best = i; }
    }
    return best;
  }
  function applyPairPreview(elA, elB, fa, fb){
    [elA, elB].forEach(function(el){
      if (!el || !el.style) return;
      /* 角柄留下的 inline flex:0 0 Xpx !important / width:Xpx !important 会压死 flex 权重，拖分隔条前必须解锁 */
      ['flex', 'flex-basis', 'width', 'max-width'].forEach(function(p){ try{ el.style.removeProperty(p); }catch(_eu){} });
      if (el.classList && el.classList.contains('bm25-card-sized')) el.classList.remove('bm25-card-sized');
    });
    ensureFxReadWrap(elA); ensureFxReadWrap(elB);
    setVar(elA, '--bm24-fx', String(Math.round(fa * 1000) / 1000));
    setVar(elB, '--bm24-fx', String(Math.round(fb * 1000) / 1000));
  }
  /* C5①：包装卡片实例 style.getPropertyValue，W18 readWeight 读 --c9-fx 时优先拿到真实 --bm24-fx 权重 */
  function ensureFxReadWrap(el){
    if (!el || !el.style || el.style.__bm25FxWrap) return;
    try{
      var st = el.style, orig = st.getPropertyValue.bind(st);
      st.getPropertyValue = function(p){
        if (String(p).toLowerCase() === '--c9-fx'){
          var v = orig('--bm24-fx');
          if (v !== '' && parseFloat(v) > 0) return v;
        }
        return orig(p);
      };
      try{ Object.defineProperty(st, '__bm25FxWrap', { value: true, configurable: true }); }catch(_){ st.__bm25FxWrap = true; }
    }catch(e){}
  }
  function bodyZoom(){
    try{ var z = parseFloat(document.body && document.body.style.zoom); return (z && isFinite(z) && z > 0.2) ? z : 1; }catch(e){ return 1; }
  }
  var SIZE_PROPS = ['flex', 'width', 'max-width', 'height', 'max-height', 'align-self'];
  function clearCardSizeInline(el){
    if (!el || !el.style || !el.classList.contains('bm25-card-sized')) return;
    SIZE_PROPS.forEach(function(p){ try{ el.style.removeProperty(p); }catch(_){} });
    el.classList.remove('bm25-card-sized');
  }
  function applyCardSizeInline(el, sz, mk){
    if (mk === 'port'){
      setStyleImp(el, 'flex', '0 0 ' + sz.h + 'px');
      setStyleImp(el, 'width', 'auto'); setStyleImp(el, 'max-width', 'none');
      setStyleImp(el, 'align-self', 'stretch');
    } else {
      setStyleImp(el, 'flex', '0 0 ' + sz.w + 'px');
      setStyleImp(el, 'width', sz.w + 'px'); setStyleImp(el, 'max-width', sz.w + 'px');
      setStyleImp(el, 'align-self', 'flex-start');
    }
    setStyleImp(el, 'height', sz.h + 'px'); setStyleImp(el, 'max-height', sz.h + 'px');
    setCls(el, 'bm25-card-sized', true);
  }
  function cardSizesStore(){
    if (!S.cardSizes || typeof S.cardSizes !== 'object') S.cardSizes = { land: {}, port: {} };
    var mk = modeKey();
    if (!S.cardSizes[mk]) S.cardSizes[mk] = {};
    return S.cardSizes[mk];
  }
  /* C6：最右可见卡（横排）外缘已被钉在右边界，角柄只做垂直调高，消除角柄反向漂移 */
  function updateResizeGripModes(){
    var horiz = isHorizLayout(), items = visibleFlexItems();
    var titleH = '左右拖动调宽度（右缘卡向左拖变宽），上下拖动调高度；双击恢复本卡默认尺寸';
    var titleV = '竖排模式下上下拖动调本卡高度；双击恢复本卡默认尺寸';
    $$('.w24-card-rs').forEach(function(g){
      var vo = !horiz;
      setCls(g, 'bm25-rs-vonly', vo);
      var t = vo ? titleV : titleH;
      if (g.getAttribute('title') !== t) g.setAttribute('title', t);
    });
    var rz = $('w22LyrResize');
    if (rz){
      var lv = !horiz;
      setCls(rz, 'bm25-rs-vonly', lv);
      var lt = lv ? titleV : titleH;
      if (!boardGridActiveForHandle() && rz.getAttribute('title') !== lt) rz.setAttribute('title', lt);
    }
  }
  function boardGridActiveForHandle(){ return isBoardGrid(); }
  function applyCardSizes(){
    var board = isBoardGrid(), mk = modeKey(), rm = (S.cardSizes && S.cardSizes[mk]) || {};
    var singleMode = !board && visibleFlexItems().length <= 1;
    ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'].forEach(function(id){
      var el = $(id); if (!el) return;
      var sz = !board && !singleMode && rm[elKey(el)];
      if (!sz){ clearCardSizeInline(el); return; }
      if (el.classList.contains('c9-off') || el.classList.contains('w22-off') || el.classList.contains('hidden') || el.classList.contains('w18-mon-hide')) return;
      applyCardSizeInline(el, { w: clamp(num(sz.w, 360), 160, 1600), h: clamp(num(sz.h, 280), 120, 1200) }, mk);
    });
    updateResizeGripModes();
    syncSingleCardClass();
  }
  function syncSingleCardClass(){
    var c = cardWrap(); if (!c) return;
    var n = visibleFlexItems().length;
    setCls(c, 'bm26-single-card', !isBoardGrid() && n > 0 && n <= 1);
  }
  /* C8①：非 board 不再往容器写 --w6-w1/w3 与 --bm-bc*（只清理历史遗留值，稳态零 DOM 写） */
  function syncContainerRatioVars(){
    var c = cardWrap(); if (!c || isBoardGrid()) return;
    ['--bm-bc1', '--bm-bc2', '--bm-bc3', '--w6-w1', '--w6-w3'].forEach(function(k){ delVar(c, k); });
  }
  function mirrorRatiosToW9(equalW){
    try{
      var raw = localStorage.getItem(LS_W9);
      var j = raw ? JSON.parse(raw) : null;
      if (!j || typeof j !== 'object') return;
      var mk = modeKey();
      if (!j[mk] || typeof j[mk] !== 'object') j[mk] = {};
      var wmap = {};
      if (equalW){
        ['ctl', 'lyr', 'que'].forEach(function(k){ wmap[k] = equalW; });
      } else {
        var rm = S.ratios[mk] || {};
        ['ctl', 'lyr', 'que'].forEach(function(k){ if (rm[k] > 0) wmap[k] = Math.round(rm[k] * 100); });
      }
      if (Object.keys(wmap).length >= 2) j[mk].w = wmap;
      localStorage.setItem(LS_W9, JSON.stringify(j));
    }catch(e){}
  }
  function persistCurrentRatios(){
    if (isBoardGrid()) return;
    var items = visibleFlexItems(); if (!items.length) return;
    var mk = modeKey();
    var rm = (S.ratios[mk] && typeof S.ratios[mk] === 'object') ? S.ratios[mk] : {};
    items.forEach(function(it){
      rm[it.key] = Math.round(readFx(it.el) * 1000) / 1000;
    });
    S.ratios[mk] = rm;
    saveS();
    mirrorRatiosToW9(0);
    syncContainerRatioVars();
  }
  function applySavedRatios(){
    ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'].forEach(function(id){ ensureFxReadWrap($(id)); });
    if (isBoardGrid()){ applyCardSizes(); return; }
    var mk = modeKey();
    var rm = S.ratios[mk];
    var ids = { ctl: 'bmW6Ctl', lyr: 'lyricBox', que: 'bmW6Que', monitor: 'bmW15Card' };
    Object.keys(ids).forEach(function(k){
      var el = $(ids[k]); if (!el) return;
      if (rm && rm[k] > 0) setVar(el, '--bm24-fx', String(Math.round(rm[k] * 1000) / 1000));
      else delVar(el, '--bm24-fx');
    });
    applyCardSizes();
  }
  function clearAllBm24Fx(){
    ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'].forEach(function(id){ delVar($(id), '--bm24-fx'); });
  }
  function equalizeColumns(silent){
    if (isBoardGrid()){
      try{ if (boardApi() && boardApi().resetRatios) boardApi().resetRatios(); }catch(e){}
      if (!silent) toast('已恢复板块模板默认比例', 1600);
      return;
    }
    var items = visibleFlexItems();
    var mk = modeKey();
    var rm = {};
    items.forEach(function(it){
      rm[it.key] = 1;
      setVar(it.el, '--bm24-fx', '1');
    });
    /* 全局「均分列宽」按钮同时清掉本模式单独角柄尺寸，确保各列真均等 */
    S.cardSizes[mk] = {};
    items.forEach(function(it){ clearCardSizeInline(it.el); });
    try{ if (w22l() && w22l().resetSize) w22l().resetSize(true); }catch(e){}
    S.ratios[mk] = rm;
    saveS();
    mirrorRatiosToW9(500);
    syncContainerRatioVars();
    if (!silent) toast('列宽比例已恢复均等', 1500);
  }

  /* 拖动会话（仅拖动期间挂 window pointermove/up/cancel） */
  var DS = null;
  function startSession(ds, moveFn, endFn){
    if (DS) stopSession(false);
    try{ document.body.classList.add('bm26-col-dragging'); }catch(_e0){}
    try{ var cw0 = cardWrap(); if (cw0) cw0.classList.add('bm26-col-dragging'); }catch(_e1){}
    DS = { data: ds, moveFn: moveFn, endFn: endFn };
    window.addEventListener('pointermove', onSessionMove, true);
    window.addEventListener('pointerup', onSessionUp, true);
    window.addEventListener('pointercancel', onSessionCancel, true);
  }
  function onSessionMove(e){
    if (!DS) return;
    if (e.clientX == null || !isFinite(e.clientX)) return;
    DS.data.moved = true;
    try{ DS.moveFn(e); }catch(err){}
    try{ e.preventDefault(); }catch(_){}
  }
  function onSessionUp(){ stopSession(true); }
  function onSessionCancel(){ stopSession(false); }
  function stopSession(commit){
    if (!DS) return;
    var d = DS; DS = null;
    window.removeEventListener('pointermove', onSessionMove, true);
    window.removeEventListener('pointerup', onSessionUp, true);
    window.removeEventListener('pointercancel', onSessionCancel, true);
    try{ document.body.classList.remove('bm26-col-dragging'); }catch(_e0){}
    try{ var cw0 = cardWrap(); if (cw0) cw0.classList.remove('bm26-col-dragging'); }catch(_e1){}
    try{ if (d.endFn) d.endFn(commit && !!d.data.moved, d.data); }catch(e){}
  }

  function startPairResize(e, elA, elB, deltaSign){
    var horiz = isHorizLayout();
    var rA = elA.getBoundingClientRect(), rB = elB.getBoundingClientRect();
    var sA0 = horiz ? rA.width : rA.height, sB0 = horiz ? rB.width : rB.height;
    var tot = Math.max(60, sA0 + sB0);
    var fxA = readFx(elA), fxB = readFx(elB), sumF = fxA + fxB;
    var sx = e.clientX, sy = e.clientY;
    var minEach = Math.min(Math.max(110, tot * 0.14), tot * 0.4);
    var maxA = Math.max(minEach, tot - minEach);
    var clsB = cardWrap(); if (clsB) clsB.classList.add('w24-resizing');
    if (!horiz) document.body.classList.add('w24-resizing-v');
    try{
      var mk0 = modeKey();
      if (S.cardSizes && S.cardSizes[mk0]){ delete S.cardSizes[mk0][elKey(elA)]; delete S.cardSizes[mk0][elKey(elB)]; }
    }catch(_es){}
    window.__bmW27PairDragging = true;
    startSession({ kind: 'pair', elA: elA, elB: elB, fxA0: fxA, fxB0: fxB }, function(ev){
      var rawD = (horiz ? (ev.clientX - sx) : (ev.clientY - sy)) / bodyZoom();
      var d = rawD * (deltaSign || 1);
      var na = clamp(sA0 + d, minEach, maxA);
      var fa = sumF * (na / tot);
      applyPairPreview(elA, elB, fa, sumF - fa);
    }, function(commit, data){
      window.__bmW27PairDragging = false;
      document.body.classList.remove('w24-resizing-v');
      var c = cardWrap(); if (c) c.classList.remove('w24-resizing');
      $$('.w24-split-hot').forEach(function(sp){ setCls(sp, 'w24-split-hot', false); setCls(sp, 'w18-drag', false); });
      if (commit){
        persistCurrentRatios();
        /* W54：旧 W18 监控台已删除 → 不再同步其停靠比例 */
        applySavedRatios();
      } else {
        applySavedRatios();
      }
    });
  }

  /* 相邻两卡权重均分（仅 .c9-split 双击使用；不动其它卡） */
  function equalizePair(elA, elB){
    if (!elA || !elB) return;
    var fa = readFx(elA), fb = readFx(elB), avg = Math.max(0.3, (fa + fb) / 2);
    applyPairPreview(elA, elB, avg, avg);
    persistCurrentRatios();
  }

  /* 角柄单卡尺寸拖拽：只改本卡内联尺寸，绝不动兄弟卡 --bm24-fx（C2/C6 收口） */
  var SIZE_ID_BY_KEY = { ctl: 'bmW6Ctl', que: 'bmW6Que', lyr: 'lyricBox', mon: 'bmW15Card', monitor: 'bmW15Card' };
  function startCardCornerResize(e, el, key, allowW, pinRight){
    if (!el) return;
    var horiz = isHorizLayout(), z = bodyZoom(), storeKey = elKey(el) || key;
    if (key === 'lyr'){ try{ if (w22l() && w22l().resetSize) w22l().resetSize(true); }catch(_){} }
    var r = el.getBoundingClientRect();
    var w0 = Math.round(el.offsetWidth || (r.width / z)), h0 = Math.round(el.offsetHeight || (r.height / z));
    var sx = e.clientX, sy = e.clientY;
    var minW = 180, maxW = Math.max(minW, Math.round((window.innerWidth || 1280) / z) - 40);
    var minH = 130, maxH = Math.max(minH, Math.round((window.innerHeight || 800) / z) - 140);
    var card = cardWrap(); if (card) card.classList.add('w24-resizing');
    var sd = { kind: 'cardsize', w: w0, h: h0 };
    startSession(sd, function(ev){
      var dx = (ev.clientX - sx) / z, dy = (ev.clientY - sy) / z;
      var nh = clamp(Math.round(h0 + dy), minH, maxH);
      if (horiz){
        var nx = pinRight ? -dx : dx;
        var nw = allowW ? clamp(Math.round(w0 + nx), minW, maxW) : w0;
        applyCardSizeInline(el, { w: nw, h: nh }, 'land');
        sd.w = nw; sd.h = nh;
      } else {
        applyCardSizeInline(el, { w: w0, h: nh }, 'port');
        sd.w = w0; sd.h = nh;
      }
      try{ syncLyrHandlePos(); }catch(_el2){}
    }, function(commit, d){
      var cw = cardWrap(); if (cw) cw.classList.remove('w24-resizing');
      if (commit){
        cardSizesStore()[storeKey] = { w: Math.round(d.w || w0), h: Math.round(d.h || h0) };
        saveS();
        updateResizeGripModes();
      } else {
        clearCardSizeInline(el);
        applyCardSizes();
      }
    });
  }

  /* ==================== 5) 监控顶栏精简与工具栏点击展开（无 hover 抖动、流内占位） ==================== */
  var MON_HIDE_T = 0, MON_BAR_HOVER = false, MON_TOP_HOVER = false, MON_BAR_FOCUS = false, MON_SUPPRESS = false;
  var MON_PRESETS = ['控制台'];
  function monCard(){ return $('bmW15Card'); }
  function monOpenNow(){ return S.monAutoHide ? !!S.monManualOpen : !S.monCollapsed; }
  function refreshMonClasses(){
    var mc = monCard(); if (!mc) return;
    var open = monOpenNow();
    setCls(mc, 'w24-mon-autohide', !!S.monAutoHide);
    setCls(mc, 'w24-mon-force-open', !S.monAutoHide);
    setCls(mc, 'w24-mon-manual-collapsed', !open);
    setCls(mc, 'w24-mon-bar-open', open);
    var tool = $('bmW18Tool');
    if (tool){
      if (isBoardGrid() || (tool.parentNode && tool.parentNode.closest && tool.parentNode.closest('[data-bm-board]'))){
        /* board / 单显示下让 data-bm-subbar（top/bottom/compact）与 CSS 决定显隐，清除旧内联 !important */
        ['display', 'position', 'top', 'left', 'right', 'bottom'].forEach(function(p){ delStyleImp(tool, p); });
      } else {
        setStyleImp(tool, 'display', open ? 'flex' : 'none');
        setStyleImp(tool, 'position', 'relative');
        setStyleImp(tool, 'top', 'auto'); setStyleImp(tool, 'left', 'auto');
        setStyleImp(tool, 'right', 'auto'); setStyleImp(tool, 'bottom', 'auto');
      }
      setStyleImp(tool, 'box-shadow', 'none');
      delStyleImp(tool, 'grid-area');
    }
    var btn = $('bmW24MonToolBtn');
    if (btn) setAttrIfDiff(btn, 'aria-expanded', open ? 'true' : 'false');
  }
  function toolbarEffectivelyVisible(){
    var mc = monCard(), tool = $('bmW18Tool');
    if (!mc || !tool) return false;
    var cs = getComputedStyle(tool);
    var r = tool.getBoundingClientRect();
    return cs.display !== 'none' && cs.visibility !== 'hidden' && r.width > 10 && r.height > 5;
  }
  function openMonBar(){
    S.monManualOpen = true; S.monCollapsed = false;
    refreshMonClasses();
  }
  function closeMonBar(){
    S.monManualOpen = false; S.monCollapsed = true;
    refreshMonClasses();
  }
  function toggleMonBar(){
    if (monOpenNow()) closeMonBar(); else openMonBar();
    return toolbarEffectivelyVisible();
  }
  function setMonAutoHide(v){
    S.monAutoHide = !!v;
    S.monManualOpen = false; S.monCollapsed = false;
    refreshMonClasses();
    saveS();
    syncMonPanelInputs();
  }

  function monTitleFromPref(){ return ''; }
  function getMonTitle(){ return (S.monTitle && String(S.monTitle).trim()) || '控制台'; }
  /* W54：旧监控台状态键已退役 → 不再合并写回；标题仅保存在 W24 自身状态 S.monTitle */
  function mergeMonPrefTitle(t){}
  function applyMonTitleText(){
    var mc = monCard(); if (!mc) return;
    var title = byIdIn(mc, '.w18-tbar .w18-title') || byIdIn(mc, '.w18-title');
    if (title && title.style.display !== 'none'){
      var t = getMonTitle();
      if (title.textContent !== t) title.textContent = t;
      setAttrIfDiff(title, 'title', t + '（双击可修改名称）');
      setStyleImp(title, 'cursor', 'text');
    }
  }
  function setMonTitle(name, opts){
    opts = opts || {};
    name = String(name == null ? '' : name).trim().slice(0, 24) || '控制台';
    S.monTitle = name;
    saveS();
    mergeMonPrefTitle(name);
    applyMonTitleText();
    syncMonPanelInputs();
    if (!opts.fromEvent){
      try{ window.dispatchEvent(new CustomEvent('bm25-mon-title', { detail: { title: name } })); }catch(e){}
    }
    return name;
  }
  function startMonTitleEdit(ti){
    var mc = monCard(); if (!mc || !ti) return;
    var old = byIdIn(mc, '#bmW25UiMonTitleEdit');
    if (old){ try{ old.focus(); old.select(); }catch(_){} return; }
    var inp = document.createElement('input');
    inp.type = 'text'; inp.id = 'bmW25UiMonTitleEdit'; inp.className = 'w25-mon-title-inp';
    inp.maxLength = 24; inp.value = getMonTitle();
    inp.setAttribute('aria-label', '修改控制台名称');
    inp.addEventListener('pointerdown', function(e){ e.stopPropagation(); }, true);
    inp.addEventListener('mousedown', function(e){ e.stopPropagation(); }, true);
    inp.addEventListener('dblclick', function(e){ e.preventDefault(); e.stopPropagation(); }, true);
    inp.addEventListener('click', function(e){ e.stopPropagation(); }, true);
    ti.parentNode.insertBefore(inp, ti.nextSibling);
    ti.style.display = 'none';
    var done = false;
    function finish(save){
      if (done) return; done = true;
      var val = inp.value;
      if (inp.parentNode) inp.parentNode.removeChild(inp);
      ti.style.display = '';
      if (save) setMonTitle(val); else applyMonTitleText();
    }
    inp.addEventListener('keydown', function(e){
      if (!e) return;
      if (e.key === 'Enter'){ e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){} finish(true); }
      else if (e.key === 'Escape' || e.key === 'Esc'){ e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){} finish(false); }
    }, true);
    inp.addEventListener('blur', function(){ finish(true); }, false);
    setTimeout(function(){ try{ inp.focus(); inp.select(); }catch(_){} }, 0);
  }

  function iconData(svgInner){
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="#000" stroke-width="2.1" stroke-linecap="round" stroke-linejoin="round">' + svgInner + '</svg>';
    return 'url("data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg) + '")';
  }
  var ICON_MAP = [
    ['#bmW15Card .w18-tbar [data-w15="refresh"]', iconData('<path d="M20 11a8 8 0 1 0-2.3 5.7"/><path d="M20 4v7h-7"/>')],
    ['#bmW15Card .w18-tbar [data-w15="mute"]', iconData('<path d="M18 8a6 6 0 0 0-12 0c0 7-3 8-3 8h18s-3-1-3-8"/><path d="M13.7 21a2 2 0 0 1-3.4 0"/>')],
    ['#bmW15Card .w18-tbar [data-w15="mute"].off', iconData('<path d="M18 8a6 6 0 0 0-12 0c0 7-3 8-3 8h18s-3-1-3-8"/><path d="M3 3l18 18"/>')],
    ['#bmW15Card .w18-tbar [data-w15="collapse"]', iconData('<path d="M5 12h14"/>')],
    ['#bmW15Card .w18-tbar [data-w15="hide"]', iconData('<circle cx="12" cy="12" r="8"/><path d="M8 12h8"/>')],
    ['#bmW15Card .w18-tbar [data-w15="close"]', iconData('<path d="M6 6l12 12M18 6L6 18"/>')],
    ['#bmW24MonToolBtn', iconData('<path d="M4 7h16M4 12h16M4 17h16"/><circle cx="9" cy="7" r="2" fill="#000"/><circle cx="15" cy="12" r="2" fill="#000"/><circle cx="8" cy="17" r="2" fill="#000"/>')],
    ['#bmW15Card [data-w18-slot="0"]', iconData('<rect x="3.5" y="4" width="17" height="16" rx="2"/><path d="M3.5 4h6v16h-6z" fill="#000" stroke="none"/>')],
    ['#bmW15Card [data-w18-slot="1"]', iconData('<rect x="3.5" y="4" width="17" height="16" rx="2"/><path d="M9 4h6v16H9z" fill="#000" stroke="none"/>')],
    ['#bmW15Card [data-w18-slot="2"]', iconData('<rect x="3.5" y="4" width="17" height="16" rx="2"/><path d="M14.5 4h6v16h-6z" fill="#000" stroke="none"/>')],
    ['#bmW15Card [data-w18-fit="half"]', iconData('<rect x="3" y="4.5" width="7.5" height="15" rx="1.5" fill="#000" stroke="none"/><rect x="13" y="4.5" width="8" height="15" rx="1.5"/>')],
    ['#bmW15Card [data-w18-fit="full"]', iconData('<rect x="3.5" y="4" width="17" height="16" rx="2"/>')],
    ['#bmW15Card [data-w18-filter="all"]', iconData('<path d="M4 6h16M4 12h16M4 18h16"/>')],
    ['#bmW15Card [data-w18-filter="sys"]', iconData('<path d="M4 5h16v14H4z"/><path d="M7.5 9l3 3-3 3M12.5 15H17"/>')],
    ['#bmW15Card [data-w18-filter="user"]', iconData('<circle cx="12" cy="8" r="3.4"/><path d="M5.5 20c0-3.8 2.9-6 6.5-6s6.5 2.2 6.5 6"/>')],
    ['#bmW15Card #bmW18PauseBtn', iconData('<path d="M9 5.5v13M15 5.5v13" stroke-width="2.8"/>')],
    ['#bmW15Card #bmW18PauseBtn.on', iconData('<path d="M7.5 4.5l12 7.5-12 7.5z" fill="#000" stroke="none"/>')],
    ['#bmW15Card [data-w18-act="clear"]', iconData('<path d="M4 7h16M9.5 7V4h5v3M6.5 7l1 13h9l1-13"/>')],
    ['#bmW15Card [data-w18-act="copy"]', iconData('<rect x="9" y="9" width="11" height="11" rx="2"/><path d="M16 6V5a1 1 0 0 0-1-1H5a1 1 0 0 0-1 1v10a1 1 0 0 0 1 1h2"/>')],
    ['#bmW15Card [data-bm22-split="none"]', iconData('<rect x="4" y="4" width="16" height="16" rx="2"/>')],
    ['#bmW15Card [data-bm22-split="h"]', iconData('<path d="M12 4v16"/><rect x="3.5" y="4.5" width="17" height="15" rx="2"/>')],
    ['#bmW15Card [data-bm22-split="v"]', iconData('<path d="M4 12h16"/><rect x="3.5" y="4.5" width="17" height="15" rx="2"/>')]
  ];
  function injectMonitorIconCss(){
    if ($('bmCardsUiW24MonIcons')) return;
    var css = '';
    for (var i = 0; i < ICON_MAP.length; i++){
      css += 'html body ' + ICON_MAP[i][0] + '::before{ -webkit-mask-image:' + ICON_MAP[i][1] + ' !important; mask-image:' + ICON_MAP[i][1] + ' !important; }\n';
    }
    var st = document.createElement('style');
    st.id = 'bmCardsUiW24MonIcons';
    st.textContent = css;
    (document.head || document.documentElement).appendChild(st);
  }
  var MON_ARIA = {
    slot0: '停靠到左卡位置', slot1: '停靠到中卡位置', slot2: '停靠到右卡位置',
    fithalf: '占位半卡', fitfull: '占位整卡',
    fall: '筛选全部日志', fsys: '只看系统日志', fuser: '只看用户日志',
    pause: '暂停或继续日志自动滚动', clear: '清空监控日志显示', copy: '复制当前日志'
  };
  function setAriaIfDiff(el, k, v){ if (el && el.getAttribute(k) !== v) el.setAttribute(k, v); }
  function ensureMonUi(){
    injectMonitorIconCss();
    var mc = monCard(); if (!mc) return false;
    var tb = byIdIn(mc, '.w18-tbar');
    if (!tb) return false;
    applyMonTitleText();
    var btn = $('bmW24MonToolBtn');
    if (!btn){
      btn = document.createElement('button');
      btn.type = 'button'; btn.id = 'bmW24MonToolBtn'; btn.className = 'w18-tbtn w24-mt-btn';
      btn.setAttribute('aria-label', '展开或收起监控工具栏');
      btn.title = '监控工具栏：仅点此按钮展开 / 收起';
      tb.appendChild(btn);
    }
    /* 紧跟在状态胶囊 .w18-mode (#bmW15ModeTag) 后方：幂等判断 previousElementSibling，稳态零 DOM 写 */
    var modeTag = $('bmW15ModeTag') || byIdIn(tb, '.w18-mode');
    if (modeTag && (btn.parentNode !== tb || btn.previousElementSibling !== modeTag)){
      if (modeTag.parentNode === tb) tb.insertBefore(btn, modeTag.nextSibling);
      else tb.appendChild(btn);
    } else if (!modeTag && btn.parentNode !== tb){
      tb.appendChild(btn);
    }
    setAttrIfDiff(btn, 'title', '监控工具栏：仅点此按钮展开 / 收起');
    if (!mc.__w25MonBound){
      mc.__w25MonBound = true;
      /* 双击标题原位改名；捕获阶段拦截，绝不触发 tbar (#bmW15Drag) 的双击复位或拖拽 */
      mc.addEventListener('dblclick', function(e){
        var t = e.target, ti = (t && t.closest) ? t.closest('.w18-title') : null;
        if (ti && mc.contains(ti) && ti.style.display !== 'none'){
          e.preventDefault(); e.stopPropagation();
          try{ e.stopImmediatePropagation(); }catch(_){}
          startMonTitleEdit(ti);
        }
      }, true);
      mc.addEventListener('pointerdown', function(e){
        var t = e.target;
        if (t && t.closest && t.closest('.w25-mon-title-inp')){ try{ e.stopImmediatePropagation(); }catch(_){} }
      }, true);
      mc.addEventListener('keydown', function(e){
        if (e && (e.key === 'Escape' || e.key === 'Esc') && e.target && e.target.closest && e.target.closest('#bmW18Tool')){
          e.stopPropagation();
          closeMonBar();
          var b = $('bmW24MonToolBtn'); if (b) try{ b.focus(); }catch(_){}
        }
      }, true);
      /* W54：旧监控台状态键已退役，点击后不再合并补写标题（仅在 setMonTitle 时写入 W24 自身状态） */
      mc.addEventListener('click', function(){
        setTimeout(function(){ mergeMonPrefTitle(getMonTitle()); }, 200);
      }, false);
    }
    /* 无障碍标签（纯图标按钮，值同才写） */
    $$('[data-w18-slot]', mc).forEach(function(b){ var k = 'slot' + b.getAttribute('data-w18-slot'); setAriaIfDiff(b, 'aria-label', MON_ARIA[k] || '停靠位置'); });
    $$('[data-w18-fit]', mc).forEach(function(b){ var k = b.getAttribute('data-w18-fit') === 'half' ? 'fithalf' : 'fitfull'; setAriaIfDiff(b, 'aria-label', MON_ARIA[k]); });
    $$('[data-w18-filter]', mc).forEach(function(b){ var m = { all: 'fall', sys: 'fsys', user: 'fuser' }; setAriaIfDiff(b, 'aria-label', MON_ARIA[m[b.getAttribute('data-w18-filter')] || 'fall']); });
    var pb = $('bmW18PauseBtn'); if (pb) setAriaIfDiff(pb, 'aria-label', MON_ARIA.pause);
    $$('[data-w18-act]', mc).forEach(function(b){ var k = b.getAttribute('data-w18-act'); if (MON_ARIA[k]) setAriaIfDiff(b, 'aria-label', MON_ARIA[k]); });
    mergeMonPrefTitle(getMonTitle());
    refreshMonClasses();
    return true;
  }

  /* ==================== 6) 歌词位置解耦与手柄跟随 ==================== */
  function ensureLyrMoveHandle(){
    var h = $('bmW24LyrMove');
    if (!h){
      h = document.createElement('div');
      h.id = 'bmW24LyrMove';
      h.setAttribute('role', 'button');
      h.setAttribute('tabindex', '0');
      h.setAttribute('aria-label', '移动歌词位置（仅移动歌词框位置，双击复位）');
      h.title = '按住拖动调整歌词位置（不交换卡片位置）· 双击复位';
      h.innerHTML = '<svg width="22" height="12" viewBox="0 0 24 12" fill="currentColor" aria-hidden="true"><circle cx="3" cy="3" r="1.7"/><circle cx="12" cy="3" r="1.7"/><circle cx="21" cy="3" r="1.7"/><circle cx="3" cy="9" r="1.7"/><circle cx="12" cy="9" r="1.7"/><circle cx="21" cy="9" r="1.7"/></svg>';
      var host = $('w22LyrHandles');
      if (!host){
        host = document.createElement('div');
        host.id = 'w22LyrHandles';
        host.style.cssText = 'position:fixed;inset:0;pointer-events:none;z-index:2147483100;';
        document.body.appendChild(host);
      }
      host.appendChild(h);
      h.addEventListener('dblclick', function(e){
        e.preventDefault(); e.stopPropagation();
        resetLyrPos();
      }, true);
      h.addEventListener('keydown', function(e){
        if (!e) return;
        if (e.key === 'Enter' || e.key === ' '){
          e.preventDefault(); e.stopPropagation(); resetLyrPos();
        } else if (e.key === 'ArrowLeft' || e.key === 'ArrowRight' || e.key === 'ArrowUp' || e.key === 'ArrowDown'){
          e.preventDefault(); e.stopPropagation();
          var dx = e.key === 'ArrowLeft' ? -12 : (e.key === 'ArrowRight' ? 12 : 0);
          var dy = e.key === 'ArrowUp' ? -12 : (e.key === 'ArrowDown' ? 12 : 0);
          applyLyrOffset(CUR_LYR.x + dx, CUR_LYR.y + dy, true);
        }
      }, true);
    } else if (hostParentMissing(h)){
      var host2 = $('w22LyrHandles') || document.body;
      host2.appendChild(h);
    }
    return h;
  }
  function hostParentMissing(el){ return !el.parentNode || !el.isConnected; }

  function translateOf(box){
    try{
      var tf = getComputedStyle(box).transform;
      if (!tf || tf === 'none') return { x: 0, y: 0 };
      var m = tf.match(/^matrix3d\((.+)\)$/);
      if (m){ var p3 = m[1].split(','); return { x: num(parseFloat(p3[12]), 0), y: num(parseFloat(p3[13]), 0) }; }
      var m2 = tf.match(/^matrix\((.+)\)$/);
      if (m2){ var p = m2[1].split(','); return { x: num(parseFloat(p[4]), 0), y: num(parseFloat(p[5]), 0) }; }
    }catch(e){}
    return { x: CUR_LYR.x, y: CUR_LYR.y };
  }
  function safeBounds(box){
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 720;
    var r = box.getBoundingClientRect();
    var w = r.width || 360, h = r.height || 260;
    var topSafe = 8;
    var tb = document.querySelector('.topbar') || document.querySelector('header.topbar');
    /* C9：去掉 tr.top<8 限制，按顶栏底边避让（顶栏略下移时也不会把歌词拖进顶栏） */
    if (tb){ try{ var tr = tb.getBoundingClientRect(); if (tr.height > 10 && tr.bottom > 0 && tr.bottom < vh * 0.45) topSafe = Math.max(topSafe, tr.bottom + 5); }catch(e){} }
    var pm = $('pmBar');
    if (pm){ try{ var pr = pm.getBoundingClientRect(); var cs = getComputedStyle(pm); if (cs.display !== 'none' && pr.height > 8 && pr.top < vh * 0.3) topSafe = Math.max(topSafe, pr.bottom + 4); }catch(e2){} }
    topSafe = Math.min(topSafe, vh * 0.4);
    var bottomSafe = vh - 104;
    var pb = document.querySelector('footer.playerbar') || document.querySelector('.playerbar');
    if (pb){
      try{
        var pbr = pb.getBoundingClientRect(), pcs = getComputedStyle(pb);
        if (pcs.display !== 'none' && pcs.visibility !== 'hidden' && pbr.height > 12 && pbr.bottom >= vh - 30) bottomSafe = pbr.top - 8;
      }catch(e3){}
    }
    if (bottomSafe < topSafe + 60) bottomSafe = vh - 24;
    return {
      vw: vw, vh: vh, w: w, h: h,
      minLeft: 8, maxLeft: Math.max(8, vw - w - 8),
      minTop: topSafe, maxTop: Math.max(topSafe, bottomSafe - h),
      bottomSafe: bottomSafe, topSafe: topSafe
    };
  }
  function clampLyr(x, y){
    var box = $('lyricBox');
    if (!box) return { x: 0, y: 0 };
    var t = translateOf(box);
    var r = box.getBoundingClientRect();
    if (r.width < 5 || r.height < 5){
      return { x: Math.round(clamp(x, -200, 200)), y: Math.round(clamp(y, -200, 200)) };
    }
    var layoutLeft = r.left - t.x, layoutTop = r.top - t.y;
    var sb = safeBounds(box);
    var cx = clamp(Number(x), sb.minLeft - layoutLeft, sb.maxLeft - layoutLeft);
    var cy = clamp(Number(y), sb.minTop - layoutTop, sb.maxTop - layoutTop);
    return { x: Math.round(cx), y: Math.round(cy) };
  }
  function applyLyrOffset(x, y, persist){
    var box = $('lyricBox'); if (!box) return { x: 0, y: 0 };
    /* C9：board 网格激活时歌词由槽位摆放，禁止 translate 压相邻格或被裁切 */
    var np = isBoardGrid() ? { x: 0, y: 0 } : clampLyr(x, y);
    CUR_LYR.x = np.x; CUR_LYR.y = np.y;
    setVar(box, '--w22-lbx', np.x + 'px');
    setVar(box, '--w22-lby', np.y + 'px');
    setCls(box, 'w22-lyr-moved', np.x !== 0 || np.y !== 0);
    S.lyrPos = { x: np.x, y: np.y };
    if (persist !== false){
      saveS();
      try{ localStorage.setItem(LS_LYR_LEGACY, JSON.stringify({ x: np.x, y: np.y })); }catch(e){}
    }
    syncLyrHandlePos();
    return np;
  }
  function resetLyrPos(){
    applyLyrOffset(0, 0, true);
    S.lyrPos = { x: 0, y: 0 };
    saveS();
    try{ localStorage.setItem(LS_LYR_LEGACY, JSON.stringify({ x: 0, y: 0 })); }catch(e){}
    toast('歌词位置已复位到原位', 1500);
    return { x: 0, y: 0 };
  }
  function sanitizeInitialLyrPos(){
    var raw = lsGet(LS_LYR_LEGACY, null);
    if (S.lyrPos && typeof S.lyrPos.x === 'number'){
      /* 已有 W24 校验持久化位置：清掉 W22 闭包内可能的非零旧 POS 后由 W24 接管 */
      try{ if (w22l() && w22l().resetPos) w22l().resetPos(true); }catch(e){}
      applyLyrOffset(S.lyrPos.x, S.lyrPos.y, true);
      return;
    }
    if (raw && typeof raw === 'object' && (num(raw.x, 0) !== 0 || num(raw.y, 0) !== 0)){
      /* 旧版/测试遗留的非零默认 POS（无 W24 校验标记）→ 首次自恢复居中/原位 */
      try{ if (w22l() && w22l().resetPos) w22l().resetPos(true); }catch(e){}
      S.lyrPos = { x: 0, y: 0 };
      applyLyrOffset(0, 0, true);
      return;
    }
    S.lyrPos = { x: 0, y: 0 };
    applyLyrOffset(0, 0, true);
  }
  function syncLyrHandlePos(){
    var h = ensureLyrMoveHandle();
    var box = $('lyricBox');
    if (!h || !box) return;
    var off = false;
    try{
      var bcls = document.body.classList;
      if (isBoardGrid()) off = true;
      if (bcls.contains('w22-all-lyr-off') || bcls.contains('screensaver-mode') || bcls.contains('bm-wp-mode')) off = true;
      var fxst = $('fxStage');
      if (fxst && fxst.classList.contains('on')) off = true;
      if (box.classList.contains('hidden') || box.classList.contains('c9-off') || box.classList.contains('w22-off')) off = true;
      var host = $('w22LyrHandles');
      if (host && host.classList.contains('w22-lyr-handles-off')) off = true;
    }catch(e){}
    var r = box.getBoundingClientRect();
    if (!(r.width > 20 && r.height > 20)) off = true;
    setCls(h, 'w24-lyr-handle-off', off);
    if (!off){
      /* 吸附歌词框顶边中央（与左上角 #bmW9LyrGrip left:8 完全错开），受视口左右边界夹取 */
      var vw = window.innerWidth || 1280;
      var hx = Math.round(clamp(r.left + r.width / 2 - 19, 4, Math.max(4, vw - 42)));
      var hy = Math.round(r.top + 3);
      setStyle(h, 'left', hx + 'px');
      setStyle(h, 'top', hy + 'px');
    }
    /* 角柄 #w22LyrResize 跟随歌词框真实矩形右下角（非 board 下由我们接管角柄） */
    var rz = $('w22LyrResize');
    if (rz && !off && !isBoardGrid()){
      setStyle(rz, 'left', Math.round(r.right - 30) + 'px');
      setStyle(rz, 'top', Math.round(r.bottom - 30) + 'px');
    }
  }

  function ensureCardResizeGrips(){
    [['bmW6Ctl', 'ctl', '封面卡'], ['bmW6Que', 'que', '队列卡'], ['bmW15Card', 'monitor', '监控卡']].forEach(function(pair){
      var host = $(pair[0]); if (!host) return;
      var g = byIdIn(host, '.w24-card-rs');
      if (!g){
        g = document.createElement('div');
        g.className = 'w24-card-rs';
        g.setAttribute('data-w24-rs', pair[1]);
        g.setAttribute('role', 'separator');
        host.appendChild(g);
      }
      setAttrIfDiff(g, 'aria-label', pair[2] + '尺寸角柄（左右调宽、上下调高，双击恢复默认）');
    });
    var rz = $('w22LyrResize');
    if (rz) setAttrIfDiff(rz, 'aria-label', '歌词卡尺寸角柄（左右调宽、上下调高，双击恢复默认）');
    updateResizeGripModes();
  }

  /* ==================== 7) 评论区与歌单三模式（复用 board / 原 tab，单例 #cmDrawer；W26 独立完整列不打架） ==================== */
  var CM_RETURN = null, CM_INTERNAL = false, CM_CLICK_T = 0;
  function boardLandState(){ try{ var b = boardApi(); return (b && b.state) ? b.state('land') : null; }catch(e){ return null; } }
  function computeCmOrder(mode){
    if (mode === 'split') return ['queue', 'comments'];
    var st = boardLandState(), curOrd = (st && st.order) ? st.order.slice() : [];
    var valid = ['cover', 'lyric', 'queue', 'monitor'];
    var base = [];
    curOrd.forEach(function(id){ if (id !== 'comments' && valid.indexOf(id) >= 0 && base.indexOf(id) < 0) base.push(id); });
    if (base.indexOf('queue') < 0) base.push('queue');
    var others = base.filter(function(x){ return x !== 'queue'; });
    var firstOther = others.length ? others[0] : 'lyric';
    if (firstOther === 'queue') firstOther = 'cover';
    return [firstOther, 'queue', 'comments'];
  }
  function isCmLayoutApplied(mode, ord){
    if (!isBoardGrid()) return false;
    var st = boardLandState(); if (!st || !st.order) return false;
    var curVis = st.order.slice(0, st.n || st.order.length);
    if (curVis.join(',') !== ord.join(',')) return false;
    var wantTpl = (ord.length === 2) ? 'duo-h' : 'trio-col';
    if (mode === 'split') wantTpl = 'duo-h';
    var cw = cardWrap(), effTpl = cw ? (cw.getAttribute('data-bm-board') || '') : '';
    if (st.tpl !== wantTpl && effTpl !== wantTpl) return false;
    var wrap = $('bmW22CmWrap');
    return !!(wrap && !wrap.classList.contains('w22-off'));
  }
  function fixCommentColumnDom(){
    var cmHost = $('bmW6CmHost'), wrap = $('bmW22CmWrap');
    var docked = !!(cmHost && wrap && cmHost.parentNode === wrap && isBoardGrid());
    setCls(document.body, 'bm26-cm-docked-col', docked);
    if (docked){
      var dr = $('cmDrawer');
      if (dr && dr.parentNode !== cmHost){ try{ cmHost.appendChild(dr); }catch(e){} }
    }
  }
  function applyCm3Mode(mode, opts){
    opts = opts || {};
    /* W64：旧「单独一列 / 分一半 / 队列内标签」版式已删除，统一转成同框分页模式（合并一块 / 分体覆盖） */
    if (window.__bm64SetMode && window.__bm64Active && window.__bm64Active()){
      try{ window.__bm64SetMode(mode === 'split' ? 'split' : 'merged'); }catch(e64){}
      syncCmModeUi();
      return true;
    }
    if (['split', 'col', 'tab'].indexOf(mode) < 0) return false;
    var b = boardApi();
    var narrow = (window.innerWidth || 1280) < 960 || !!(cardWrap() && cardWrap().classList.contains('bm-w6-port'));
    if (!opts.keepPref){ S.cm3Pref = mode; saveS(); }

    if (mode === 'split'){
      if (!b || !b.setTpl) return false;
      if (narrow && !opts.silent) toast('窗口偏窄：分一半版式可能纵向堆叠，可拉宽窗口看左右两栏', 2200);
      var ordS = ['queue', 'comments'];
      if (!isCmLayoutApplied('split', ordS)){
        b.setTpl('duo-h');
        b.setOrder(ordS, true);
        b.setRatios([0.5, 0.5], [0.5, 0.5]);
      }
      CM3_CUR = 'split';
      if (!opts.silent) toast('歌单与评论已左右分一半（各占 50%）', 1800);
    } else if (mode === 'col'){
      if (!b || !b.setTpl) return false;
      if (narrow && !opts.silent) toast('窗口偏窄：三列版式在竖排下会纵向堆叠', 2200);
      var ord = computeCmOrder('col');
      if (!isCmLayoutApplied('col', ord)){
        b.setTpl(ord.length === 2 ? 'duo-h' : 'trio-col');
        b.setOrder(ord, true);
        b.setRatios(ord.length === 2 ? [0.5, 0.5] : [0.28, 0.32, 0.40], [0.5, 0.5]);
      }
      CM3_CUR = 'col';
      if (!opts.silent) toast('评论已单独占右侧完整一列（歌单保留），分隔条可继续拉宽', 2000);
    } else if (mode === 'tab'){
      CM_RETURN = null;
      if (b && b.deactivate){ CM_INTERNAL = true; try{ b.deactivate(); }catch(e){} finally { CM_INTERNAL = false; } }
      var que = $('bmW6Que');
      var toCm = !document.body.classList.contains('cm-open');
      var sel = toCm ? '.bm-w6-tab[data-w6-tab="comments"], .c9-tab[data-c9-tab="comments"]' : '.bm-w6-tab[data-w6-tab="queue"], .c9-tab[data-c9-tab="queue"]';
      var tabBtn = (que && que.querySelector(sel)) || document.querySelector(sel);
      if (tabBtn){ try{ tabBtn.click(); }catch(e2){} }
      else if (w9() && w9().setTab){ try{ w9().setTab(toCm ? 'comments' : 'queue'); }catch(e3){} }
      CM3_CUR = 'tab';
      toast(toCm ? '已切到队列卡的「评论」标签（点标签可切回歌单）' : '已切回队列卡的「队列」标签', 1900);
    }
    fixCommentColumnDom();
    setTimeout(function(){ try{ fixCommentColumnDom(); applyCardSizes(); syncLyrHandlePos(); syncCmModeUi(); }catch(e){} }, 60);
    syncCmModeUi();
    return true;
  }

  /* 显式关闭评论时恢复原布局（不触发 board ensureCommentsOn 重新弹出） */
  function closeCommentsLayoutClean(){
    if (CM_INTERNAL) return;
    var b = boardApi();
    var st = boardLandState();
    var hasCm = !!(st && st.order && st.order.indexOf('comments') >= 0);
    var __w35reclose = !!(CM_RETURN && !CM_RETURN.active);
    CM_INTERNAL = true;
    window.__bm35CmRestoring = true;
    try{
      if (b && hasCm){
        if (CM_RETURN){
          var r = CM_RETURN; CM_RETURN = null;
          if (!r.active && typeof b.deactivate === 'function'){
            b.deactivate();
          } else {
            if (r.tpl && b.setTpl) b.setTpl(r.tpl);
            if (r.order && r.order.length && b.setOrder) b.setOrder(r.order, true);
            if (r.cols && r.cols.length >= 2 && b.setRatios) b.setRatios(r.cols, [0.5, 0.5]);
          }
        } else if (typeof b.setPanel === 'function'){
          b.setPanel('comments', false);
        }
      } else {
        CM_RETURN = null;
      }
    }catch(e){}
    finally { CM_INTERNAL = false; window.__bm35CmRestoring = false; }
    /* W35：版式还原后立刻收尾（停靠类/按钮态/评论列 DOM 归位），与上面的布局还原同帧完成；
       原来这里只有 50ms 定时器，导致「cm-open 先去掉 → 几十毫秒后列才塌回去 → 停靠类再晚一步去掉」的分段回弹。 */
    try{ fixCommentColumnDom(); syncCmModeUi(); }catch(e){}
    /* exitBoardToNative 可能按快照重开 cmOpenDrawer；仅当本次是从 board 网格停用还原时才兜底重关 */
    setTimeout(function(){
      try{
        if (__w35reclose && document.body && document.body.classList.contains('cm-open') && typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer();
      }catch(e){}
      fixCommentColumnDom();
      syncCmModeUi();
    }, 50);
  }

  var CM_SYNCING = false;
  /* W35：版式协调的同步内核。打开(已钉住)→记录原布局并展开评论列；关闭→还原原布局。全部在调用栈内同步完成，同一帧绘制前生效。 */
  function cmSyncNow(){
    if (CM_SYNCING || CM_INTERNAL) return;
    try{
      CM_SYNCING = true;
      var openNow = !!(document.body && document.body.classList.contains('cm-open'));
      if (openNow){
        /* 悬停展开且未钉住 = 按钮下方的预览抽屉，不重排整页版式；点击钉住后才展开为评论列 */
        var pinnedNow = (typeof window.cmIsPinned === 'function') ? !!window.cmIsPinned() : true;
        if (!pinnedNow) return;
        /* W63：歌曲列表与评论已合并为同一卡片内的滑动标签页——打开评论不再切换成独立一列 / 分一半版式 */
        var pref = (window.__bm63TabsActive && window.__bm63TabsActive()) ? 'tab' : (S.cm3Pref || 'col');
        if (pref === 'tab'){ fixCommentColumnDom(); syncCmModeUi(); return; }
        if (!CM_RETURN){
          var st = boardLandState();
          var hadCm = !!(isBoardGrid() && st && st.order && st.order.indexOf('comments') >= 0);
          if (!hadCm){
            var b = boardApi();
            CM_RETURN = {
              active: !!(isBoardGrid() || (b && b.isEnabled && b.isEnabled())),
              tpl: (st && st.tpl) || 'trio-col',
              order: (st && st.order) ? st.order.slice() : ['cover', 'lyric', 'queue'],
              cols: (st && st.cols) ? st.cols.slice() : [0.33, 0.33, 0.34]
            };
          }
        }
        applyCm3Mode(pref === 'split' ? 'split' : 'col', { fromOpen: true, silent: true, keepPref: true });
      } else {
        closeCommentsLayoutClean();
      }
    }catch(e){} finally { CM_SYNCING = false; }
  }
  window.__bm35CmSync = cmSyncNow;
  function scheduleCmAfterClick(){
    if (CM_CLICK_T) clearTimeout(CM_CLICK_T);
    CM_CLICK_T = setTimeout(function(){
      CM_CLICK_T = 0;
      cmSyncNow();
    }, 70);
  }
  /* W35：版式协调改由 body.cm-open 状态变化驱动（MutationObserver 在微任务里跑，赶在本帧绘制前）——
     悬停展开、Esc、遮罩、队列卡里点「评论/队列」标签、其它模块直接调 cmOpenDrawer/cmCloseDrawer，都与点击底部「评论」按钮走同一套展开列/还原逻辑
     （原先只挂在 #btnComments/#cmClose 的点击上，Esc/遮罩/队列标签关闭都不还原版式，关的时候还要等 70ms 定时器，表现为分几段抽搐）。 */
  try{
    if (!window.__bm35CmObs && document.body){
      window.__bm35CmObs = true;
      var __w35LastCmOpen = document.body.classList.contains('cm-open');
      new MutationObserver(function(){
        var nowOpen = !!(document.body && document.body.classList.contains('cm-open'));
        if (nowOpen === __w35LastCmOpen) return;
        __w35LastCmOpen = nowOpen;
        cmSyncNow();
      }).observe(document.body, { attributes: true, attributeFilter: ['class'] });
    }
  }catch(e){}

  function openFontUnifiedSettings(){
    closeUnifiedPanel();
    setTimeout(function(){
      try{
        if (window.__bmW22 && typeof window.__bmW22.open === 'function'){ window.__bmW22.open('fx', '#bm25-font-unified-card'); return; }
        if (window.__bmW14S && typeof window.__bmW14S.open === 'function') window.__bmW14S.open('fx');
      }catch(e){}
    }, 40);
    return true;
  }

  /* ==================== 8) 多P：底栏平行入口 + 合并选集与策略弹层（无次级行、原 id 全保留） ==================== */
  var MP_CACHE = { bvid: '', pages: [], ts: 0 };
  var MP_LOADING_BV = '';
  var MP_WANT_OPEN = false;
  var mpLabelObs = null, mpPopClsObs = null, mpPopLastOn = false, ccSaveTimer = 0;

  function mpCurInfo(){
    var M = window.__bmMain || {};
    var ck = String(M.curKey || '');
    if (!ck && window.__bmW1Mp && typeof window.__bmW1Mp.state === 'function'){
      try{ ck = String(window.__bmW1Mp.state().curKey || ''); }catch(_){}
    }
    var bv = (ck.split('#')[0] || '').trim();
    if (!/^BV/i.test(bv)){ var m = ck.match(/BV[0-9A-Za-z]{10}/); bv = m ? m[0] : ''; }
    var pm = ck.match(/#p(\d+)$/i);
    var curP = pm ? (parseInt(pm[1], 10) || 1) : 1;
    return { bvid: bv, curP: curP, curKey: ck };
  }
  function mpIsPopOpen(){ var p = $('bmW1MpPop'); return !!(p && p.classList.contains('on')); }
  function mpClosePop(){
    MP_WANT_OPEN = false;
    try{ if (window.__bmW1Mp && typeof window.__bmW1Mp.closeSettings === 'function'){ window.__bmW1Mp.closeSettings(); return; } }catch(e){}
    var p = $('bmW1MpPop'); if (p) p.classList.remove('on');
  }
  function normalizeMpLabel(){
    var b = $('btnEpisodePick'); if (!b) return;
    var t = b.textContent || '';
    var m = t.match(/(\d+)\s*\/\s*(\d+)/);
    if (m){
      var want = '视频 ' + m[1] + '/' + m[2];
      if (t !== want) b.textContent = want;
    }
  }
  /* W26：一次性消除歌词底栏短名歧义（只在文本仍是旧短词时替换，绝不覆盖「弹幕·开」等动态状态或原生提示） */
  var STATIC_BTN_LABELS = [
    ['lfcSongId', '识曲', '听歌识曲', '听歌识曲：识别真实 BGM / 原曲并查看候选（打开识曲面板）'],
    ['bmBgmRhythmBtn', '借词打轴', '借词', '纯音乐借词：借用对应原曲歌词文本，按本曲自身节奏打时间轴（可选手动原词版本）'],
    ['lfcSrc', '歌词源', '换歌词源', '切换 / 搜索当前曲歌词来源（歌词文本与来源）'],
    ['lfcFont', '字号', '歌词字号', '歌词字号大小调整（打开字号弹层）'],
    ['lfcFx', '动效', '换句动效', '歌词换句动效与过渡时长强度设置'],
    ['lfcColor', '颜色', '歌词颜色', '歌词字内填色、反色与内外描边设置'],
    ['lfcPhon', '注音', '注音设置', '注音开关与注音字号（主界面 / K歌 / 全屏注音同步）'],
    ['lfcTr', '对照', '译文对照', '中文译文 / 外文原文对照显示开关与设置'],
    ['btnLyricHide', '收起', '隐藏歌词', '隐藏首页歌词框（不影响全屏舞台字幕显示）']
  ];
  function clarifyAmbiguousLabels(){
    for (var i = 0; i < STATIC_BTN_LABELS.length; i++){
      var it = STATIC_BTN_LABELS[i], b = $(it[0]);
      if (!b) continue;
      try{
        var cur = String(b.textContent || '').trim();
        if (cur === it[1]) b.textContent = it[2];
        if (b.getAttribute('title') !== it[3]) b.setAttribute('title', it[3]);
        if (it[0] === 'btnLyricHide' && b.getAttribute('aria-label') !== '隐藏首页歌词') b.setAttribute('aria-label', '隐藏首页歌词');
      }catch(e){}
    }
  }

  function placeMpParallelNode(node){
    if (!node) return;
    var host = $('bm14PbPair') || document.querySelector('footer.playerbar .pb-left') || document.querySelector('footer.playerbar');
    if (!host) return;
    if (node.parentNode !== host) Node.prototype.appendChild.call(host, node);
    if (!node.__bm25MpClean){
      node.__bm25MpClean = true;
      try{
        node.removeAttribute('data-bm16-item'); node.removeAttribute('data-bm16-id');
        node.classList.remove('bm16-item', 'bm16-adopted', 'bm16-in-more');
      }catch(e){}
    }
  }
  function ensureMpParallel(){
    var footer = document.querySelector('footer.playerbar'); if (!footer) return false;
    var dock = $('bmW24MpDock'), changed = false;
    if (dock){
      if (dock.parentNode !== footer){ Node.prototype.appendChild.call(footer, dock); changed = true; }
      setStyleImp(dock, 'display', 'none');
      setStyleImp(dock, 'height', '0px'); setStyleImp(dock, 'min-height', '0px'); setStyleImp(dock, 'max-height', '0px');
      setStyleImp(dock, 'padding', '0px'); setStyleImp(dock, 'margin', '0px');
      /* 实例级拦截 lyricscope ensureMpDock 的 dock.appendChild/insertBefore 回收：
         保留空 dock 为 footer 直属隐藏子节点，两按钮始终平行放进 #bm14PbPair */
      if (!dock.__bm25MpHook){
        dock.__bm25MpHook = true;
        dock.appendChild = function(node){
          if (node && (node.id === 'btnEpisodePick' || node.id === 'bmW1MpBtn')){ placeMpParallelNode(node); return node; }
          return Node.prototype.appendChild.call(this, node);
        };
        dock.insertBefore = function(node, ref){
          if (node && (node.id === 'btnEpisodePick' || node.id === 'bmW1MpBtn')){ placeMpParallelNode(node); return node; }
          return Node.prototype.insertBefore.call(this, node, ref);
        };
      }
    }
    var host = $('bm14PbPair') || document.querySelector('footer.playerbar .pb-left');
    ['btnEpisodePick', 'bmW1MpBtn'].forEach(function(id){
      var b = $(id); if (!b) return;
      if (host && b.parentNode !== host){ placeMpParallelNode(b); changed = true; }
      else if (!host) placeMpParallelNode(b);
      if (id === 'btnEpisodePick'){
        placeMpParallelNode(b);
        normalizeMpLabel();
        if (!mpLabelObs && typeof MutationObserver !== 'undefined'){
          try{
            mpLabelObs = new MutationObserver(function(){ normalizeMpLabel(); });
            mpLabelObs.observe(b, { childList: true, characterData: true, subtree: true });
          }catch(e){}
        }
      }
    });
    if (changed){
      try{ if (typeof window.__bmLayoutMain === 'function') window.__bmLayoutMain(); }catch(e){}
      try{ if (window.__bmPlaybar && window.__bmPlaybar.refresh) window.__bmPlaybar.refresh('home'); }catch(e2){}
    }
    return true;
  }

  function mpFmtDur(sec){
    sec = Math.max(0, Math.round(Number(sec) || 0));
    var m = Math.floor(sec / 60), s = sec % 60;
    return (m < 10 ? '0' + m : m) + ':' + (s < 10 ? '0' + s : s);
  }
  function paintMpRows(){
    var list = $('bm25-mp-list'), cnt = $('bm25-mp-count-lbl'), flt = $('bm25-mp-filter');
    if (!list) return;
    var info = mpCurInfo();
    if (!info.bvid){
      if (cnt && cnt.textContent !== '分 P 选集（当前无 BV）') cnt.textContent = '分 P 选集（当前无 BV）';
      var eh = '<div class="accom-empty" style="padding:12px;font-size:12px;color:#9fb8d8">当前没有可切集的视频</div>';
      if (list.__bm25Html !== eh){ list.innerHTML = eh; list.__bm25Html = eh; }
      return;
    }
    if (MP_CACHE.bvid !== info.bvid || !MP_CACHE.pages){
      if (cnt && cnt.textContent !== '分 P 选集（读取中…）') cnt.textContent = '分 P 选集（读取中…）';
      var lh = '<div class="accom-empty" style="padding:12px;font-size:12px;color:#9fb8d8">正在读取分 P 列表…</div>';
      if (list.__bm25Html !== lh){ list.innerHTML = lh; list.__bm25Html = lh; }
      return;
    }
    var all = MP_CACHE.pages || [];
    var q = ((flt && flt.value) || '').trim().toLowerCase();
    var curP = info.curP || 1;
    var filtered = all.filter(function(p){
      var pno = Number(p && (typeof p === 'object' ? p.page : p)) || 0;
      var part = String((p && typeof p === 'object' && p.part) || '').toLowerCase();
      return !q || String(pno) === q || ('p' + pno).indexOf(q) === 0 || part.indexOf(q) >= 0;
    });
    var html = filtered.map(function(p){
      var obj = (p && typeof p === 'object') ? p : { page: p };
      var pno = Number(obj.page) || 1;
      return '<div class="ep-row' + (pno === curP ? ' on' : '') + '" data-ep-page="' + pno + '" data-bvid="' + escHtml(MP_CACHE.bvid) + '" role="button">'
        + '<span class="ep-no">P' + pno + '</span>'
        + '<span class="ep-t">' + escHtml(obj.part || ('第 ' + pno + ' P')) + '</span>'
        + '<span class="ep-d">' + mpFmtDur(obj.duration) + '</span></div>';
    }).join('');
    if (!filtered.length) html = '<div class="accom-empty" style="padding:12px;font-size:12px;color:#9fb8d8">没有匹配的分 P</div>';
    if (list.__bm25Html !== html){ list.innerHTML = html; list.__bm25Html = html; }
    var lbl = q ? ('筛选 ' + filtered.length + '/' + all.length + ' · P' + curP) : ('共 ' + all.length + ' 集 · 当前 P' + curP);
    if (cnt && cnt.textContent !== lbl) cnt.textContent = lbl;
  }
  function renderMpPageList(fromCache){
    ensureMpPopMerged();
    var info = mpCurInfo();
    if (fromCache !== false && MP_CACHE.bvid === info.bvid && info.bvid){ paintMpRows(); return; }
    if (!info.bvid){ paintMpRows(); return; }
    if (MP_CACHE.bvid === info.bvid && MP_CACHE.pages && MP_CACHE.pages.length){ paintMpRows(); return; }
    if (MP_LOADING_BV === info.bvid){ paintMpRows(); return; }
    var bv = info.bvid;
    var fetchFn = (typeof window.__epFetchPages === 'function') ? window.__epFetchPages
      : ((window.__bmW1Mp && typeof window.__bmW1Mp.getPages === 'function') ? window.__bmW1Mp.getPages : null);
    if (!fetchFn){ paintMpRows(); return; }
    MP_LOADING_BV = bv;
    paintMpRows();
    Promise.resolve().then(function(){ return fetchFn(bv); }).then(function(arr){
      if (MP_LOADING_BV === bv) MP_LOADING_BV = '';
      if (!Array.isArray(arr)) arr = [];
      MP_CACHE = { bvid: bv, pages: arr, ts: Date.now() };
      if (mpCurInfo().bvid === bv){ paintMpRows(); if (mpIsPopOpen()) positionMergedMpPop(); }
    }).catch(function(){
      if (MP_LOADING_BV === bv) MP_LOADING_BV = '';
    });
  }
  function positionMergedMpPop(anchorEl){
    var pop = $('bmW1MpPop'); if (!pop || !pop.classList.contains('on')) return;
    var a = anchorEl || $('btnEpisodePick') || $('bm14PbPair');
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
    var z = bodyZoom();
    var pw = (pop.offsetWidth || 372) * z, ph = (pop.offsetHeight || 420) * z;
    var leftVis = Math.max(8, (vw - pw) / 2), topVis = Math.max(8, vh - ph - 112);
    if (a && a.getBoundingClientRect){
      var r = a.getBoundingClientRect();
      if (r.width || r.height || r.left || r.top){
        leftVis = r.left;
        /* 优先放在按钮上方（底栏上方空间充足、下方会撞屏底），上方不够才下翻 */
        topVis = r.top - ph - 8;
        if (topVis < 8) topVis = r.bottom + 8;
      }
    }
    leftVis = Math.max(8, Math.min(Math.max(8, vw - pw - 8), leftVis));
    topVis = Math.max(8, Math.min(Math.max(8, vh - ph - 8), topVis));
    setStyleImp(pop, 'left', Math.round(leftVis / z) + 'px');
    setStyleImp(pop, 'top', Math.round(topVis / z) + 'px');
    setStyleImp(pop, 'right', 'auto'); setStyleImp(pop, 'bottom', 'auto');
  }
  function ensureMpPopMerged(){
    var pop = $('bmW1MpPop'); if (!pop) return false;
    if (mpPopClsObs == null && typeof MutationObserver !== 'undefined'){
      try{
        mpPopLastOn = pop.classList.contains('on');
        MP_WANT_OPEN = mpPopLastOn;
        mpPopClsObs = new MutationObserver(function(){
          var on = pop.classList.contains('on');
          MP_WANT_OPEN = on;
          if (on && !mpPopLastOn){
            setTimeout(function(){ positionMergedMpPop(); renderMpPageList(true); }, 30);
          }
          mpPopLastOn = on;
        });
        mpPopClsObs.observe(pop, { attributes: true, attributeFilter: ['class'] });
      }catch(e){}
    }
    if (pop.getAttribute('data-bm25-mp') !== '1'){
      pop.setAttribute('data-bm25-mp', '1');
      pop.classList.add('bm25-mp-pop');
      setAttrIfDiff(pop, 'aria-label', '视频选集与播放');
      var head = byIdIn(pop, '.w1-h'), modes = $('bmW1MpModes');
      if (head){ var hb = head.querySelector('b'); if (hb && hb.textContent !== '视频选集与播放') hb.textContent = '视频选集与播放'; }
      if (modes){
        setCls(modes, 'bm25-mp-modes-compact', true);
        var names = { random3: '随机 3P', randomAll: '随机全部', seqAll: '顺序全部', customN: '只播 N 个' };
        $$('.w1-mode', modes).forEach(function(lb){
          var m = lb.getAttribute('data-m'), want = names[m]; if (!want) return;
          for (var i = 0; i < lb.childNodes.length; i++){
            var nd = lb.childNodes[i];
            if (nd.nodeType === 3 && nd.nodeValue.trim()){
              if (nd.nodeValue !== want) nd.nodeValue = want;
              break;
            }
          }
        });
      }
      var pickSec = document.createElement('div');
      pickSec.className = 'bm25-mp-pick'; pickSec.id = 'bm25-mp-pick-sec';
      pickSec.innerHTML = '<div class="bm25-mp-pick-head"><span id="bm25-mp-count-lbl">分 P 选集</span><span>点击直接切到该 P</span></div>'
        + '<input type="search" id="bm25-mp-filter" placeholder="筛选集数或标题…" autocomplete="off" aria-label="筛选分 P">'
        + '<div id="bm25-mp-list"></div>';
      var adv = document.createElement('details');
      adv.className = 'bm25-mp-adv';
      adv.innerHTML = '<summary>策略详情、个数 N 与本轮进度</summary>';
      [$('bmW1MpNRow'), $('bmW1MpSkip'), byIdIn(pop, '.w1-stat'), byIdIn(pop, '.w1-foot')].forEach(function(n){ if (n) adv.appendChild(n); });
      [head, modes, pickSec, adv].forEach(function(n){ if (n) pop.appendChild(n); });
      var flt = byIdIn(pop, '#bm25-mp-filter');
      if (flt){
        flt.addEventListener('input', function(){ paintMpRows(); });
        flt.addEventListener('keydown', function(e){ try{ e.stopPropagation(); }catch(_){} });
      }
    }
    return true;
  }
  function openMergedMpPop(anchorEl){
    var ep = $('episodePop'); if (ep) ep.classList.add('hidden');
    ensureMpPopMerged();
    MP_WANT_OPEN = true;
    if (window.__bmW1Mp && typeof window.__bmW1Mp.openSettings === 'function'){
      try{ window.__bmW1Mp.openSettings(); }catch(e){ var p0 = $('bmW1MpPop'); if (p0) p0.classList.add('on'); }
    } else { var p = $('bmW1MpPop'); if (p) p.classList.add('on'); }
    var a = anchorEl || $('btnEpisodePick');
    positionMergedMpPop(a);
    renderMpPageList(true);
    setTimeout(function(){ positionMergedMpPop(a); }, 80);
    return true;
  }
  function toggleMergedMpPop(btn){
    if (MP_WANT_OPEN){ mpClosePop(); return false; }
    return openMergedMpPop(btn || $('btnEpisodePick'));
  }
  function playMpPageFromRow(row){
    if (!row) return;
    var pg = parseInt(row.getAttribute('data-ep-page'), 10);
    var bvid = String(row.getAttribute('data-bvid') || mpCurInfo().bvid || '').split('#')[0];
    if (!bvid || !(pg > 0)) return;
    if (window.__bmW1Mp && typeof window.__bmW1Mp.playPage === 'function'){
      try{ var pr = window.__bmW1Mp.playPage(bvid, pg); if (pr && typeof pr.catch === 'function') pr.catch(function(){}); }catch(e){}
    }
    mpClosePop();
    setTimeout(function(){
      try{ if (typeof window.__epRefreshBtn === 'function') window.__epRefreshBtn(); }catch(e){}
      normalizeMpLabel();
    }, 320);
  }

  /* ==================== 全局事件路由（window 捕获统一收口） ==================== */
  var swapOrderBefore = null, lyrRestoreQ = false;
  function readW9OrderSig(){
    try{
      var l = w9() && w9().getLayout ? w9().getLayout() : null;
      return (l && l.order) ? l.order.join(',') : '';
    }catch(e){ return ''; }
  }
  function onGlobalPointerUpSwap(){
    if (swapOrderBefore === null) return;
    var before = swapOrderBefore; swapOrderBefore = null;
    setTimeout(function(){
      try{
        if (isBoardGrid() || !before) return;
        var after = readW9OrderSig();
        /* 卡片换位落槽后清掉旧平移偏移，避免带着旧 translate 错位（D 解耦） */
        if (after && after !== before) applyLyrOffset(0, 0, true);
      }catch(e){}
    }, 150);
  }
  /* W26：根据手柄坐标在视觉相邻对中定位左右卡（对 .c9-split / #bmW18Split / .w18-resize 通吃） */
  function pairForHandle(hEl, items){
    if (!hEl || !items || items.length < 2) return null;
    var horiz = isHorizLayout();
    var hr = hEl.getBoundingClientRect();
    var isMonResize = !!(hEl.id === 'bmW18Resize' || (hEl.classList && hEl.classList.contains('w18-resize')));
    if (isMonResize){
      var mc = $('bmW15Card'), mi = -1;
      for (var m = 0; m < items.length; m++) if (items[m].el === mc){ mi = m; break; }
      if (mi >= 1) return { A: items[mi - 1], B: items[mi], sign: 1 };
      if (mi === 0 && items.length >= 2) return { A: items[0], B: items[1], sign: -1 };
    }
    var hc = horiz ? (hr.left + hr.width / 2) : (hr.top + hr.height / 2);
    var best = -1, bestD = 1e18;
    for (var i = 0; i < items.length - 1; i++){
      var ra = items[i].rect, rb = items[i + 1].rect;
      var mid = horiz ? (ra.right + rb.left) / 2 : (ra.bottom + rb.top) / 2;
      var d = Math.abs(mid - hc);
      if (d < bestD){ bestD = d; best = i; }
    }
    if (best < 0) return null;
    return { A: items[best], B: items[best + 1], sign: 1 };
  }

  function onGlobalPointerDown(e){
    if (!e || (e.button != null && e.button !== 0)) return;
    var t = e.target; if (!t || !t.closest) return;

    /* 记录 .c9-grip 换位前顺序（不拦截 W9 换位本身，pointerup 后对比处理） */
    if (!isBoardGrid() && t.closest('.c9-grip')) swapOrderBefore = readW9OrderSig();

    /* 1) 明确歌词位置手柄：只移动歌词位置（只改 translate），绝不触发卡片换位/双击误判 */
    var lh = t.closest('#bmW24LyrMove');
    if (lh){
      if (isBoardGrid()) return;
      e.preventDefault(); try{ e.stopImmediatePropagation(); }catch(_){}
      try{ if (e.pointerId != null && lh.setPointerCapture) lh.setPointerCapture(e.pointerId); }catch(_c){}
      var sx = e.clientX, sy = e.clientY, ox = CUR_LYR.x, oy = CUR_LYR.y;
      var box = $('lyricBox');
      if (box){ setCls(box, 'w22-lyr-moving', true); setCls(box, 'bm25-lyr-dragging', true); }
      setCls(lh, 'w24-dragging', true);
      startSession({ kind: 'lyrpos' }, function(ev){
        var z = bodyZoom();
        applyLyrOffset(ox + (ev.clientX - sx) / z, oy + (ev.clientY - sy) / z, false);
      }, function(commit){
        if (box){ setCls(box, 'w22-lyr-moving', false); setCls(box, 'bm25-lyr-dragging', false); }
        setCls(lh, 'w24-dragging', false);
        if (commit) applyLyrOffset(CUR_LYR.x, CUR_LYR.y, true);
        else applyLyrOffset(ox, oy, false);
      });
      return;
    }

    /* 2) 卡片缩放与换位解耦：board 激活时完全不接管，交给 W23 board 原规则 */
    if (isBoardGrid()) return;

    /* W26：所有列分隔条（含 W18 半卡 #bmW18Split）与监控左缘手柄（.w18-resize / #bmW18Resize）统一接管，
       实时写 --bm24-fx（CSS flex 统一读 --bm24-fx），拖动会话挂 bm26-col-dragging 禁 transition，松手持久化 */
    var sp = t.closest('.c9-split, #bmW18Split, .w18-msplit, .w18-resize, #bmW18Resize');
    if (sp){
      if (!cardWrap() || !cardWrap().contains(sp)) return;
      var items = visibleFlexItems();
      var pair = pairForHandle(sp, items);
      if (!pair) return;
      e.preventDefault(); e.stopPropagation();
      try{ e.stopImmediatePropagation(); }catch(_){}
      setCls(sp, 'w24-split-hot', true);
      startPairResize(e, pair.A.el, pair.B.el, pair.sign || 1);
      return;
    }

    var rs = t.closest('.w24-card-rs');
    var w22rs = (!rs && t.closest && t.closest('#w22LyrResize')) ? t.closest('#w22LyrResize') : null;
    if (rs || w22rs){
      var items2 = visibleFlexItems();
      if (!items2.length) return;
      var key = rs ? (rs.getAttribute('data-w24-rs') || '') : 'lyr';
      if (key === 'mon') key = 'monitor';
      var ci = -1;
      for (var i = 0; i < items2.length; i++) if (items2[i].key === key) ci = i;
      if (ci < 0) return;
      var el = $(SIZE_ID_BY_KEY[key]) || (rs ? rs.parentNode : null);
      if (!el) return;
      e.preventDefault(); try{ e.stopImmediatePropagation(); }catch(_){}
      /* W27：右缘卡同样允许左右调宽（pinRight 反向映射位移），不再静默吞掉横向拖动 */
      var allowW = isHorizLayout();
      var pinRight = isHorizLayout() && ci === items2.length - 1;
      startCardCornerResize(e, el, key, allowW, pinRight);
      return;
    }

    /* 3) 统一布局面板点外立即关闭（设置面板也列入白名单，配合双向互斥不互踩） */
    var popEl = $('bmW22BoardPop');
    if (popEl && popEl.classList.contains('on')){
      var inPop = !!(t.closest('#bmW22BoardPop'));
      var isEntry = !!(t.closest('#bmW22BoardBtn, #bmW9LayoutBtn, [data-w14-open="openLayout"], [data-w24-open-uni], #bmW24SkinSetCard [data-w24-open-uni], #bmW10SetPanel, #bmW10SetBtn'));
      if (!inPop && !isEntry) closeUnifiedPanel();
    }
  }

  function onGlobalClickCapture(e){
    var t = e && e.target; if (!t || !t.closest) return;

    /* W26：点评论区按钮（含设置面板 data-w14-open=comments 转发的 click）或评论关闭钮 → 按用户所选版式展开完整列/分半，关闭则还原 */
    if (t.closest('#cmClose') || t.closest('#btnComments')){
      scheduleCmAfterClick();
      return;
    }

    /* 多P：平行「视频 N/M」按钮统一打开合并弹层；弹层内选 P 直接走官方 playPage 并关弹层（window 捕获先于原生 document 捕获） */
    var epBtn = t.closest('#btnEpisodePick');
    if (epBtn){
      e.preventDefault(); e.stopImmediatePropagation();
      toggleMergedMpPop(epBtn);
      return;
    }
    var mpRow = t.closest('.ep-row[data-ep-page]');
    if (mpRow && mpRow.closest('#bm25-mp-list')){
      e.preventDefault(); e.stopImmediatePropagation();
      playMpPageFromRow(mpRow);
      return;
    }

    /* 顶部模式栏「布局 ▾」(#bmW9LayoutBtn) 在 window 捕获阶段直接重定向到统一面板，拦截 W9 原 togglePop */
    if (t.closest('#bmW9LayoutBtn')){
      e.preventDefault(); e.stopImmediatePropagation();
      toggleUnifiedPanel({ closeSettings: true });
      return;
    }

    var monBtn = t.closest('#bmW24MonToolBtn');
    if (monBtn){
      e.preventDefault(); e.stopPropagation();
      toggleMonBar();
      return;
    }

    var skinModeBtn = t.closest('[data-w24-skin-mode]');
    if (skinModeBtn){
      e.preventDefault(); e.stopPropagation();
      setSkin({ unified: skinModeBtn.getAttribute('data-w24-skin-mode') === 'unified' });
      return;
    }
    var ghostBtn = t.closest('[data-w24-ghost]');
    if (ghostBtn){
      e.preventDefault(); e.stopPropagation();
      setGhost(!S.skin.ghost);
      return;
    }
    var csBtn = t.closest('[data-w24-colorsrc]');
    if (csBtn){
      e.preventDefault(); e.stopPropagation();
      var m = csBtn.getAttribute('data-w24-colorsrc');
      var patch = { colorMode: m };
      if (!S.skin.unified) patch.unified = true;
      setSkin(patch);
      if (m === 'perCard'){
        var secRoot = (csBtn.closest && (csBtn.closest('.w22p-sec') || csBtn.closest('#bmW25UiSkinHostFx'))) || csBtn.parentNode;
        var dets = secRoot && secRoot.querySelectorAll ? secRoot.querySelectorAll('details.w25-skin-det') : [];
        if (dets.length) dets[dets.length - 1].open = true;
      }
      return;
    }
    var cm3Btn = t.closest('#bmW22BoardPop [data-bm64-mode]');
    if (cm3Btn){
      e.preventDefault(); e.stopPropagation();
      /* W64：歌曲列表 + 评论同框方式（合并一块 / 分体覆盖），持久化到本机；旧「单独一列 / 分一半 / 队列内标签」已删除 */
      var __w64m = cm3Btn.getAttribute('data-bm64-mode') === 'split' ? 'split' : 'merged';
      try{ if (window.__bm64SetMode) window.__bm64SetMode(__w64m); }catch(e64){}
      try{ if (window.__bm64ToastMode) window.__bm64ToastMode(__w64m); }catch(e64t){}
      try{ if (window.__bm64SyncUi) window.__bm64SyncUi(); }catch(e64b){}
      return;
    }
    var act = t.closest('[data-w24-act]');
    if (act){
      var a = act.getAttribute('data-w24-act');
      if (['native3', 'equalCols', 'resetLyrPos', 'resetCardSizes', 'openFontSet'].indexOf(a) < 0) return;
      e.preventDefault(); e.stopPropagation();
      if (a === 'native3'){
        S.ratios = { land: null, port: null };
        S.cardSizes = { land: {}, port: {} };
        ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'].forEach(function(id){ clearCardSizeInline($(id)); });
        clearAllBm24Fx(); saveS(); applyCardSizes();
        try{ if (boardApi() && boardApi().deactivate) boardApi().deactivate(); }catch(err){}
        try{ if (window.__bmW6Ws && window.__bmW6Ws._sync) window.__bmW6Ws._sync(); }catch(e2){}
        toast('已切回原生三卡布局', 1600);
      } else if (a === 'equalCols'){ equalizeColumns(false); }
      else if (a === 'resetLyrPos'){ resetLyrPos(); }
      else if (a === 'resetCardSizes'){ resetCardSizes(); toast('各卡单独尺寸已复位（列宽比例不变）', 1600); }
      else if (a === 'openFontSet'){ openFontUnifiedSettings(); }
      return;
    }
    var openU = t.closest('[data-w24-open-uni]');
    if (openU){
      e.preventDefault(); e.stopPropagation();
      openUnifiedPanel({ closeSettings: true });
      return;
    }
    var w14open = t.closest('#bmW10SetPanel [data-w14-open]');
    if (w14open){
      var kind = w14open.getAttribute('data-w14-open');
      if (kind === 'openLayout'){
        e.preventDefault(); e.stopPropagation();
        openUnifiedPanel({ closeSettings: true });
        return;
      }
      if (kind === 'autoArrange'){
        e.preventDefault(); e.stopPropagation();
        unifiedAutoArrange();
        return;
      }
      if (kind === 'resetLayout'){
        e.preventDefault(); e.stopPropagation();
        unifiedResetLayout();
        return;
      }
    }
    /* 点了统一面板自己的标题栏关闭钮 → 清干净状态类（board 自己会 closeBoardPop） */
    if (t.closest('#bmW22PopClose')){ legacyLayoutPopClose(); return; }
  }

  function onGlobalKeydown(e){
    if (!e) return;
    if (e.key === 'Escape' || e.key === 'Esc'){
      if (isUnifiedPanelOpen()) closeUnifiedPanel();
    }
  }

  function bindTopLayoutBtn(){
    var b = $('bmW9LayoutBtn');
    if (!b) return;
    var want = '首页布局与卡片外观（统一布局面板）';
    if (b.title !== want) b.title = want;
  }

  function onCardDblClickCapture(e){
    if (isBoardGrid()) return;
    var t = e && e.target; if (!t || !t.closest) return;
    var rs = t.closest('.w24-card-rs') || t.closest('#w22LyrResize');
    if (rs){
      e.preventDefault(); e.stopImmediatePropagation();
      var key = rs.getAttribute('data-w24-rs') || 'lyr';
      var idMap = { ctl: 'bmW6Ctl', que: 'bmW6Que', lyr: 'lyricBox', mon: 'bmW15Card', monitor: 'bmW15Card' };
      var el = $(idMap[key]);
      delete cardSizesStore()[key];
      clearCardSizeInline(el);
      if (key === 'lyr'){ try{ if (w22l() && w22l().resetSize) w22l().resetSize(true); }catch(_){} }
      saveS(); applyCardSizes();
      toast('已恢复该卡默认尺寸（其它卡片不变）', 1500);
      return;
    }
    var sp = t.closest('.c9-split, #bmW18Split, .w18-msplit, .w18-resize, #bmW18Resize');
    if (sp && cardWrap() && cardWrap().contains(sp)){
      var items = visibleFlexItems();
      var pair = pairForHandle(sp, items);
      if (!pair) return;
      e.preventDefault(); e.stopPropagation();
      try{ e.stopImmediatePropagation(); }catch(_){}
      var avg = Math.max(0.3, (readFx(pair.A.el) + readFx(pair.B.el)) / 2);
      applyPairPreview(pair.A.el, pair.B.el, avg, avg);
      persistCurrentRatios();
      toast('已均分相邻两卡列宽', 1300);
    }
  }

  /* ==================== 观察者与启动（零常驻 rAF / 零新增 setInterval） ==================== */
  var obsList = [];
  function safeObserve(target, opts, cb){
    if (!target || typeof MutationObserver === 'undefined') return null;
    try{ var mo = new MutationObserver(cb); mo.observe(target, opts); obsList.push(mo); return mo; }catch(e){ return null; }
  }
  var popSyncQ = false, lyrSyncQ = false, setSyncQ = false, ratioSyncT = 0, winResT = 0;
  function queuePopSync(){
    if (popSyncQ) return;
    popSyncQ = true;
    setTimeout(function(){
      popSyncQ = false;
      enhanceBoardPop();
      if (isUnifiedPanelOpen()) legacyLayoutPopClose();
      syncPanelBodyClass();
    }, 0);
  }
  function queueLyrSync(){
    if (lyrSyncQ) return;
    lyrSyncQ = true;
    setTimeout(function(){
      lyrSyncQ = false;
      syncLyrHandlePos();
    }, 30);
  }
  function queueSettingsSync(){
    if (setSyncQ) return;
    setSyncQ = true;
    setTimeout(function(){
      setSyncQ = false;
      injectSettingsCard();
      wrapApis();
    }, 40);
  }

  var STRUCT_CLS_RE = ['c9-off', 'w22-off', 'hidden', 'bm-w6-port', 'w18-mon-hide', 'w18-docked', 'w18-mon-share', 'w18-full']
    .map(function(c){ return new RegExp('(?:^|\\s)' + c + '(?:\\s|$)'); });
  function structSig(clsStr){
    var s = String(clsStr || ''), out = [];
    for (var i = 0; i < STRUCT_CLS_RE.length; i++) if (STRUCT_CLS_RE[i].test(s)) out.push(i);
    return out.join(',');
  }

  function bindObservers(){
    var pop = $('bmW22BoardPop');
    if (pop) safeObserve(pop, { attributes: true, attributeFilter: ['class'], childList: true, subtree: true }, function(){
      queuePopSync();
    });
    var c = cardWrap();
    if (c){
      /* C5②：不观察 style；class 仅在结构类真变化时才回放比例，普通 hover/tab 类不回放旧 S.ratios */
      safeObserve(c, { attributes: true, attributeOldValue: true, attributeFilter: ['class', 'data-bm-board', 'data-bm-orient'] }, function(muts){
        var needRatios = false, boardCh = false;
        for (var i = 0; i < muts.length; i++){
          var m = muts[i], an = m.attributeName;
          if (an === 'data-bm-board' && m.oldValue !== c.getAttribute('data-bm-board')) boardCh = true;
          if (an === 'data-bm-orient' && m.oldValue !== c.getAttribute('data-bm-orient')) needRatios = true;
          if (an === 'class' && structSig(m.oldValue) !== structSig(c.className)) needRatios = true;
        }
        if (boardCh){
          applyCardSizes();
          if (isBoardGrid() && (CUR_LYR.x || CUR_LYR.y)) applyLyrOffset(0, 0, true);
        }
        if ((needRatios || boardCh) && !DS && ratioSyncT === 0){
          ratioSyncT = setTimeout(function(){
            ratioSyncT = 0;
            applySavedRatios();
          }, 80);
        }
        queueLyrSync();
      });
    }
    var lb = $('lyricBox');
    if (lb) safeObserve(lb, { attributes: true, attributeFilter: ['class', 'style'] }, function(){
      queueLyrSync();
      /* 外部（如 W22 buildBoxHandles/applyPos）把 --w22-lbx/lby 归零时，微任务恢复我们的 CUR_LYR（防刷新/缩放窗口飞位置） */
      if (DS || isBoardGrid()) return;
      var lx = parseFloat(lb.style.getPropertyValue('--w22-lbx')) || 0;
      var ly = parseFloat(lb.style.getPropertyValue('--w22-lby')) || 0;
      if (Math.abs(lx - CUR_LYR.x) > 0.6 || Math.abs(ly - CUR_LYR.y) > 0.6){
        if (lyrRestoreQ) return;
        lyrRestoreQ = true;
        Promise.resolve().then(function(){
          lyrRestoreQ = false;
          if (DS || isBoardGrid()) return;
          var b = $('lyricBox'); if (!b) return;
          var wx = (CUR_LYR.x || 0) + 'px', wy = (CUR_LYR.y || 0) + 'px';
          if (b.style.getPropertyValue('--w22-lbx') !== wx) b.style.setProperty('--w22-lbx', wx);
          if (b.style.getPropertyValue('--w22-lby') !== wy) b.style.setProperty('--w22-lby', wy);
          setCls(b, 'w22-lyr-moved', !!(CUR_LYR.x || CUR_LYR.y));
        });
      }
    });

    var panel = $('bmW10SetPanel');
    if (panel) safeObserve(panel, { childList: true, subtree: true }, function(){
      var h = byIdIn(panel, '#bmW25UiSkinHostFx');
      if (h){ if (h.getAttribute('data-mounted') !== '1') queueSettingsSync(); }
      else if (!panel.classList.contains('bm25-set') && !$('bmW24SkinSetCard')) queueSettingsSync();
    });

    /* covercard 面板自身「渐变强度」与「卡片渐变」开关 → 回读同步到统一外观（双向一致） */
    document.addEventListener('input', function(e){
      var t = e.target; if (!t || !t.getAttribute) return;
      if (t.getAttribute('data-bm23-role') !== 'cardK') return;
      try{
        var cc = coverApi(); if (!cc || !cc.getGrad) return;
        var k = clamp(Math.round(num(cc.getGrad().k, 65)), 0, 100);
        if (S.skin.gradK !== k){ S.skin.gradK = k; applySkin(); }
        syncSkinUi();
        if (ccSaveTimer) clearTimeout(ccSaveTimer);
        ccSaveTimer = setTimeout(function(){ ccSaveTimer = 0; saveS(); }, 120);
      }catch(err){}
    }, false);
    document.addEventListener('change', function(e){
      var t = e.target; if (!t || !t.getAttribute) return;
      if (t.getAttribute('data-bm23-role') !== 'cardGrad') return;
      try{
        var on = !!t.checked;
        S.skin.userCardOn = on;
        if (S.skin.unified && !S.skin.ghost) S.skin.colorMode = on ? 'moodAll' : 'solid';
        applySkin(); saveS(); syncSkinUi();
      }catch(err){}
    }, false);

    window.addEventListener('bm25-mon-title', function(e){
      if (e && e.detail && typeof e.detail.title === 'string' && e.detail.title.trim() !== (S.monTitle || '').trim()){
        setMonTitle(e.detail.title, { fromEvent: true });
      }
    }, false);
    window.addEventListener('pagehide', function(){
      try{ mergeMonPrefTitle(getMonTitle()); saveS(); }catch(e){}
    }, false);

    window.addEventListener('resize', function(){
      if (winResT) clearTimeout(winResT);
      winResT = setTimeout(function(){
        winResT = 0;
        syncLyrHandlePos();
        applyCardSizes();
        if (CUR_LYR.x || CUR_LYR.y) applyLyrOffset(CUR_LYR.x, CUR_LYR.y, true);
        positionMergedMpPop();
      }, 180);
    }, { passive: true });
    /* W64-P5：歌词框内部滚动不移动 #lyricBox，跳过 30ms 去抖的句柄重排（播放时逐帧自动滚动不再触发） */
    window.addEventListener('scroll', function(e){
      if (!(window.__bmW64Perf && window.__bmW64Perf.scrollGuard === false)){
        try{
          var t = e && e.target, box = document.getElementById('lyricBox');
          if (t && t !== document && t !== document.documentElement && t !== document.body && box && t !== box && box.contains && box.contains(t)) return;
        }catch(_e){}
      }
      queueLyrSync();
    }, true);
    document.addEventListener('transitionend', function(e){ if (e && e.target === $('lyricBox')) queueLyrSync(); }, true);
    window.addEventListener('blur', function(){ if (DS) stopSession(true); }, false);
  }

  var bootDone = false, bootTries = 0;
  function boot(){
    if (bootDone) return;
    var pop = $('bmW22BoardPop');
    if (!document.body || !pop || !cardWrap() || !$('lyricBox')){
      if (bootTries++ < 60){ setTimeout(boot, 100); return; }
      hookCoverCardK();
      applySkin();
      clarifyAmbiguousLabels();
      try{ ensureMpParallel(); ensureMpPopMerged(); ensureMonUi(); }catch(_e){}
      bootDone = true;
      return;
    }
    bootDone = true;

    /* 若 covercard 已持久化了渐变强度，首次以 covercard 的强度初始化我们的渐变滑条（保持用户已认可强度） */
    try{
      var cc = window.__bmCoverCardW22;
      if (cc && typeof cc.getGrad === 'function' && !(lsGet(LS_KEY, null) && lsGet(LS_KEY, null).skin && lsGet(LS_KEY, null).skin.gradK != null)){
        var g = cc.getGrad();
        if (g && isFinite(Number(g.k))) S.skin.gradK = clamp(Number(g.k), 0, 100);
      }
    }catch(e){}

    hookCoverCardK();
    applySkin();
    clarifyAmbiguousLabels();
    ensureMpParallel();
    ensureMpPopMerged();
    enhanceBoardPop();
    injectSettingsCard();
    ensureMonUi();
    ensureCardResizeGrips();
    ensureLyrMoveHandle();
    sanitizeInitialLyrPos();
    applySavedRatios();
    applyCardSizes();
    wrapApis();
    bindTopLayoutBtn();

    window.addEventListener('pointerdown', onGlobalPointerDown, true);
    window.addEventListener('pointerup', onGlobalPointerUpSwap, true);
    window.addEventListener('pointercancel', onGlobalPointerUpSwap, true);
    window.addEventListener('click', onGlobalClickCapture, true);
    window.addEventListener('keydown', onGlobalKeydown, true);
    window.addEventListener('dblclick', onCardDblClickCapture, true);

    bindObservers();
    syncLyrHandlePos();

    /* 延迟幂等兜底（非轮询，仅两次有限超时以覆盖 W22/W18 晚到节点） */
    setTimeout(function(){
      try{ hookCoverCardK(); clarifyAmbiguousLabels(); wrapApis(); ensureMonUi(); ensureCardResizeGrips(); ensureMpParallel(); ensureMpPopMerged(); enhanceBoardPop(); injectSettingsCard(); bindTopLayoutBtn(); syncLyrHandlePos(); applySavedRatios(); applyCardSizes(); fixCommentColumnDom(); }catch(e){}
    }, 500);
    setTimeout(function(){
      try{ hookCoverCardK(); clarifyAmbiguousLabels(); wrapApis(); ensureMonUi(); ensureCardResizeGrips(); ensureMpParallel(); ensureMpPopMerged(); enhanceBoardPop(); injectSettingsCard(); bindTopLayoutBtn(); syncLyrHandlePos(); applyCardSizes(); fixCommentColumnDom(); }catch(e){}
    }, 1600);

    window.__bmCardsUIW24.ready = true;
  }

  function mountSkinControls(el){
    if (!el) return false;
    el.innerHTML = skinControlsHtml('set');
    el.setAttribute('data-mounted', '1');
    bindSkinInputEvents(el);
    syncSkinUi();
    return true;
  }

  window.__bmCardsUIW24 = {
    version: VERSION,
    ready: false,
    openPanel: function(opts){ return openUnifiedPanel(opts || { closeSettings: true }); },
    closePanel: function(){ return closeUnifiedPanel(); },
    togglePanel: function(opts){ return toggleUnifiedPanel(opts); },
    isPanelOpen: isUnifiedPanelOpen,
    getSkin: getSkin,
    setSkin: setSkin,
    setUnified: function(v){ return setSkin({ unified: !!v }); },
    setGhost: setGhost,
    isGhost: function(){ return !!S.skin.ghost; },
    mountSkinControls: mountSkinControls,
    setMonAutoHide: setMonAutoHide,
    setMonTitle: function(name){ return setMonTitle(name); },
    getMonTitle: getMonTitle,
    openMonBar: function(){ openMonBar(); },
    closeMonBar: function(){ closeMonBar(); },
    toggleMonBar: toggleMonBar,
    monBarVisible: toolbarEffectivelyVisible,
    getMonDebug: function(){
      var mc = monCard(), tool = $('bmW18Tool'), ae = document.activeElement;
      return {
        autoHide: !!S.monAutoHide, manualOpen: !!S.monManualOpen, collapsed: !!S.monCollapsed, suppress: false,
        open: monOpenNow(), barHover: false, topHover: false, barFocus: false, hideT: false,
        title: getMonTitle(), monTitle: getMonTitle(),
        mcCls: mc ? mc.className : null, toolParent: tool && tool.parentNode ? (tool.parentNode.id || tool.parentNode.className) : null,
        toolDisp: tool ? getComputedStyle(tool).display : null,
        toolPos: tool ? getComputedStyle(tool).position : null,
        ae: ae ? (ae.id || ae.tagName) : '', aeFocusVisible: !!(ae && ae.matches && ae.matches(':focus-visible')),
        mcRect: mc ? mc.getBoundingClientRect().toJSON() : null
      };
    },
    applyCm3Mode: applyCm3Mode,
    syncCmModeUi: syncCmModeUi,
    openMergedMpPop: function(anchorEl){ return openMergedMpPop(anchorEl); },
    closeMergedMpPop: function(){ mpClosePop(); return true; },
    resetLyrPos: resetLyrPos,
    resetLyrPosition: resetLyrPos,
    setLyrPos: function(x, y){ return applyLyrOffset(num(x, 0), num(y, 0), true); },
    getLyrPos: function(){ return { x: CUR_LYR.x, y: CUR_LYR.y }; },
    clampLyr: clampLyr,
    applyCardSizes: applyCardSizes,
    resetCardSizes: resetCardSizes,
    getRatios: function(){
      var items = visibleFlexItems(), m = {};
      items.forEach(function(it){ m[it.key] = Math.round(readFx(it.el) * 1000) / 1000; });
      return { mode: modeKey(), weights: m, boardActive: isBoardGrid(), saved: clone(S.ratios), cardSizes: clone(S.cardSizes) };
    },
    equalizeColumns: function(){ equalizeColumns(false); },
    applyTplIcons: applyTplIcons,
    state: function(){
      var tplBtns = $$('#bmW22BoardPop [data-bm22-tpl]');
      return {
        version: VERSION, ready: !!window.__bmCardsUIW24.ready,
        panelOpen: isUnifiedPanelOpen(),
        legacyPopOn: !!( $('bmW9LayoutPop') && $('bmW9LayoutPop').classList.contains('on') ),
        tplTotal: tplBtns.length,
        tplSvg: tplBtns.filter(function(b){ return !!byIdIn(b, 'svg.w24-tpl-svg') && !(b.textContent || '').trim(); }).length,
        unified: !!S.skin.unified,
        ghost: !!S.skin.ghost,
        skin: getSkin(),
        cm3: activeCm3Mode(),
        monAutoHide: !!S.monAutoHide,
        monTitle: getMonTitle(),
        monToolVisible: toolbarEffectivelyVisible(),
        lyrPos: { x: CUR_LYR.x, y: CUR_LYR.y },
        boardActive: isBoardGrid(),
        dragging: !!DS
      };
    }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once: true });
  else setTimeout(boot, 0);
})();
