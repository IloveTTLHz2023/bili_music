
(function(){
  if (window.__bmW1AlphaInit) return;
  window.__bmW1AlphaInit = true;

  var LS_KEY = 'bm_w1_alpha_glass_v1';
  var LEGACY_KEY = 'pm_card_alpha_v1';
  var DEF = {
    cardBg: 100, lyrBg: 100, btnOp: 100, lyrOp: 100,
    cardBlur: 0, bgBlur: 0,
    maxAlpha: 100, minText: 0,
    maskAlpha: 60, mode: 'glass'
  };
  var META = {
    cardBg:    { min:0,  max:100, step:1, unit:'%', label:'封面/卡片背景' },
    lyrBg:     { min:0,  max:100, step:1, unit:'%', label:'窗口/歌词栏背景' },
    btnOp:     { min:0,  max:100, step:1, unit:'%', label:'按钮不透明度' },
    lyrOp:     { min:0,  max:100, step:1, unit:'%', label:'文字/字体透明度' },
    cardBlur:  { min:0,  max:40,  step:1, unit:'px', label:'卡片毛玻璃模糊' },
    bgBlur:    { min:0,  max:60,  step:1, unit:'px', label:'背景毛玻璃模糊' },
    maxAlpha:  { min:0,  max:100, step:1, unit:'%', label:'最大不透明度上限' },
    minText:   { min:0,  max:100, step:1, unit:'%', label:'最低可读限制' },
    maskAlpha: { min:0,  max:100, step:1, unit:'%', label:'纯色遮罩不透明度' }
  };
  var ALPHA_KEYS = ['cardBg', 'lyrBg', 'btnOp', 'lyrOp'];
  var SLIDER_KEYS = ['cardBg', 'lyrBg', 'btnOp', 'lyrOp', 'cardBlur', 'bgBlur', 'maxAlpha', 'minText', 'maskAlpha'];
  var st = {};
  for (var dk in DEF) st[dk] = DEF[dk];

  function clamp(v, a, b){
    v = Number(v);
    if (!isFinite(v)) v = a;
    return Math.max(a, Math.min(b, v));
  }
  function normMode(m){
    m = String(m == null ? '' : m).toLowerCase();
    if (m === 'solid' || m === 'mask' || m === 'plain' || m === 'color') return 'solid';
    if (m === 'both' || m === 'mix' || m === 'blend' || m === 'glass_mask' || m === 'glass+solid') return 'both';
    return 'glass';
  }
  function sanitize(k, v){
    var m = META[k];
    if (!m) return 0;
    v = clamp(v, m.min, m.max);
    return Math.round(v);
  }
  // 低功耗工具：值未变化时绝不写 style / class，避免巡检空转触发样式重算
  function setStyleProp(el, prop, val, prio){
    if (!el) return;
    var p = prio || '';
    if (el.style.getPropertyValue(prop) === val && el.style.getPropertyPriority(prop) === p) return;
    el.style.setProperty(prop, val, p);
  }
  function delStyleProp(el, prop){
    if (!el) return;
    if (el.style.getPropertyValue(prop) !== '') el.style.removeProperty(prop);
  }
  function setCls(el, cls, on){
    if (!el) return;
    on = !!on;
    if (el.classList.contains(cls) !== on) el.classList.toggle(cls, on);
  }

  // 先兼容读取旧模块 pm_card_alpha_v1，再用本模块完整存档覆盖（含模式与限制）
  try{
    var lg = JSON.parse(localStorage.getItem(LEGACY_KEY) || 'null');
    if (lg && typeof lg === 'object'){
      ['cardBg','lyrBg','btnOp','lyrOp','cardBlur','bgBlur'].forEach(function(k){
        if (lg[k] != null && isFinite(Number(lg[k]))) st[k] = sanitize(k, lg[k]);
      });
    }
  }catch(e){}
  try{
    var sv = JSON.parse(sessionStorage.getItem(LS_KEY) || localStorage.getItem(LS_KEY) || 'null');
    if (sv && typeof sv === 'object'){
      for (var k in DEF){
        if (k === 'mode') { if (sv.mode != null) st.mode = normMode(sv.mode); }
        else if (sv[k] != null && isFinite(Number(sv[k]))) st[k] = sanitize(k, sv[k]);
      }
    }
  }catch(e){}
  st.mode = normMode(st.mode);

  var origApi = window.__bmCardAlpha || null;
  var origSet = (origApi && typeof origApi.set === 'function') ? origApi.set.bind(origApi) : null;
  var origOpen = (origApi && typeof origApi.openPop === 'function') ? origApi.openPop : null;

  var pop = null;
  var mask = null;
  var rows = {};
  var modeBtns = [];
  var touchTimer = 0;
  var guardsStarted = false;
  var eff = { cardBg:100, lyrBg:100, btnOp:100, lyrOp:100 };

  function touchPrefs(){
    try{
      if (touchTimer) clearTimeout(touchTimer);
      touchTimer = setTimeout(function(){
        touchTimer = 0;
        if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch();
      }, 180);
    }catch(e){}
  }

  function saveLocal(){
    try{
      localStorage.setItem(LS_KEY, JSON.stringify(st));
      try{ sessionStorage.setItem(LS_KEY, JSON.stringify(st)); }catch(_ess){}
      localStorage.setItem('bm_bg_blur', JSON.stringify(st.bgBlur));
      var lg = {};
      try{ lg = JSON.parse(localStorage.getItem(LEGACY_KEY) || '{}') || {}; }catch(e2){ lg = {}; }
      lg.cardBg = eff.cardBg; lg.lyrBg = eff.lyrBg; lg.btnOp = eff.btnOp; lg.lyrOp = eff.lyrOp;
      lg.cardBlur = st.cardBlur; lg.bgBlur = st.bgBlur;
      localStorage.setItem(LEGACY_KEY, JSON.stringify(lg));
    }catch(e){}
  }

  function computeEff(){
    var hi = clamp(st.maxAlpha, 0, 100);
    var loText = Math.min(hi, clamp(st.minText, 0, 100));
    eff.cardBg = clamp(Math.min(st.cardBg, hi), 0, 100);
    eff.lyrBg = clamp(Math.min(st.lyrBg, hi), 0, 100);
    eff.btnOp = clamp(st.btnOp, 0, 100);
    eff.lyrOp = clamp(Math.max(st.minText, st.lyrOp), 0, 100);
  }

  var savedBtnInline = (typeof WeakMap !== 'undefined') ? new WeakMap() : null;
  var savedTxtInline = (typeof WeakMap !== 'undefined') ? new WeakMap() : null;
  var btnGuardMO = null;
  var guardedBtns = [];

  function isExcludedBtn(el){
    if (!el || !el.id) return el && el.closest && !!el.closest('#bmCardViewCtl');
    if (el.id === 'bmAlphaBtn' || el.id === 'bmCleanBgPill' || el.id === 'bmLyricRestorePill') return true;
    return !!(el.closest && el.closest('#bmCardViewCtl'));
  }

  function collectBtnTargets(){
    var list = document.querySelectorAll('#stage .now-card button, #stage .now-card .now-actions > a, #stage .now-card .chip');
    var out = [];
    for (var i = 0; i < list.length; i++){
      if (list[i] && !isExcludedBtn(list[i])) out.push(list[i]);
    }
    return out;
  }

  // 按钮 opacity 守卫：其它片段（如 10 按钮卡片每 600ms 重排）会把按钮 inline 写成 opacity:1!important，
  // 这里在微任务内立即纠回用户设定值；只在 style 属性被外部改动时触发，不是轮询、不产生额外重排。
  function ensureBtnGuard(){
    if (typeof MutationObserver === 'undefined' || !document.body) return;
    if (!btnGuardMO){
      btnGuardMO = new MutationObserver(function(){
        if (!customBtnOn()) return;
        var norm = String(Number((eff.btnOp / 100).toFixed(4)));
        for (var i = 0; i < guardedBtns.length; i++){
          var el = guardedBtns[i];
          if (!el || !el.isConnected || isExcludedBtn(el)) continue;
          if (el.style.getPropertyValue('opacity') !== norm || el.style.getPropertyPriority('opacity') !== 'important'){
            el.style.setProperty('opacity', norm, 'important');
          }
        }
      });
    }
    var cur = collectBtnTargets();
    for (var j = 0; j < cur.length; j++){
      var b = cur[j];
      if (guardedBtns.indexOf(b) === -1){
        guardedBtns.push(b);
        try { btnGuardMO.observe(b, { attributes: true, attributeFilter: ['style'] }); } catch(e){}
      }
    }
    if (guardedBtns.length > 40){
      guardedBtns = guardedBtns.filter(function(x){ return x && x.isConnected; });
    }
  }

  function applyInlineOpacity(list, active, val, store, isBtn){
    var norm = String(Number(val));
    var seen = [];
    for (var i = 0; i < list.length; i++){
      var el = list[i];
      if (!el || el.nodeType !== 1) continue;
      if (seen.indexOf(el) !== -1) continue;
      seen.push(el);
      if (isBtn && isExcludedBtn(el)) continue;
      if (active){
        if (store && !store.has(el)){
          store.set(el, { v: el.style.getPropertyValue('opacity'), p: el.style.getPropertyPriority('opacity') });
        }
        if (el.style.getPropertyValue('opacity') !== norm || el.style.getPropertyPriority('opacity') !== 'important'){
          el.style.setProperty('opacity', norm, 'important');
        }
      } else if (store && store.has(el)){
        var s = store.get(el);
        if (s.v) el.style.setProperty('opacity', s.v, s.p || '');
        else el.style.removeProperty('opacity');
        store.delete(el);
      }
    }
  }

  function customBtnOn(){ return st.btnOp < 100; }
  function customTxtOn(){ return st.lyrOp < 100 || eff.lyrOp < 100; }

  function applyBtnInline(){
    var on = customBtnOn();
    var body = document.body;
    if (!body) return;
    setCls(body, 'bm-w1-btn-op-on', on);
    var targets = document.querySelectorAll('#stage .now-card button, #stage .now-card .now-actions > a, #stage .now-card .chip');
    applyInlineOpacity(targets, on, (eff.btnOp / 100).toFixed(4), savedBtnInline, true);
    if (on) ensureBtnGuard();
  }

  function getUiTextOpacity(){
    try{
      var raw = localStorage.getItem('bm_ui_text_opacity');
      if (raw != null){
        var n = Number(JSON.parse(raw));
        if (isFinite(n) && n >= 0.05 && n <= 1) return n;
      }
    }catch(e){}
    return 1;
  }

  function applyTxtInline(){
    var on = customTxtOn();
    var body = document.body;
    if (!body) return;
    setCls(body, 'bm-w1-text-op-on', on);
    // 未自定义文字通道时把 --pm-lyr-op 协调到 ui_text_opacity，避免原 pm-alpha-on 规则把文字锁成 1 覆盖 dynStyleEl
    var varVal = on ? String(Number((eff.lyrOp / 100).toFixed(4))) : String(getUiTextOpacity());
    setStyleProp(body, '--pm-lyr-op', varVal);
    setStyleProp(body, '--bm-w1-text-op', on ? varVal : String(getUiTextOpacity()));
    var targets = document.querySelectorAll('#nowTitle, #nowSub, #nsLine, #lyricBox .lyric-line, #lyricList .lyric-line, #stage .now-card .now-sub');
    applyInlineOpacity(targets, on, (eff.lyrOp / 100).toFixed(4), savedTxtInline, false);
  }

  function applyBackgrounds(){
    var card = document.querySelector('#stage > .now-card') || document.querySelector('.now-card');
    var cs = document.getElementById('coverStage');
    var lb = document.getElementById('lyricBox');
    /* W25-UI：只维护透明度/模糊 CSS 变量并清掉历史内联简写，不再用内联 background/backdrop-filter
       压制统一卡片外观令牌；同时避免给外层 .now-card 容器重复叠 backdrop-filter。 */
    var a = clamp(eff.cardBg, 0, 100) / 100;
    var b = clamp(eff.lyrBg, 0, 100) / 100;
    var cb = clamp(st.cardBlur, 0, 40);
    var root = document.documentElement, body = document.body;
    setStyleProp(root, '--pm-card-alpha', a.toFixed(4));
    setStyleProp(root, '--pm-lyr-bg-alpha', b.toFixed(4));
    setStyleProp(root, '--pm-card-blur', cb.toFixed(1) + 'px');
    setStyleProp(root, '--bm-ui-card-alpha', a.toFixed(4));
    setStyleProp(root, '--bm-ui-alpha-k', (Math.round(Math.min(1.28, a / 0.78) * 10000) / 10000).toString());
    setStyleProp(root, '--bm-ui-lyr-alpha-k', (Math.round(Math.min(1.28, b / 0.78) * 10000) / 10000).toString());
    if (body){
      setStyleProp(body, '--pm-card-alpha', a.toFixed(4));
      setStyleProp(body, '--pm-lyr-bg-alpha', b.toFixed(4));
      setStyleProp(body, '--pm-card-blur', cb.toFixed(1) + 'px');
    }
    if (card){
      delStyleProp(card, 'backdrop-filter');
      delStyleProp(card, '-webkit-backdrop-filter');
      if (card.style.getPropertyValue('background') && !(window.__bmCoverCardW22 && window.__bmCoverCardW22.getGrad && window.__bmCoverCardW22.getGrad().cardOn)){
        try{ CSSStyleDeclaration.prototype.removeProperty.call(card.style, 'background'); }catch(_e){}
      }
      if (cs) delStyleProp(cs, 'background-color');
    }
    if (lb){
      delStyleProp(lb, 'background');
      delStyleProp(lb, 'backdrop-filter');
      delStyleProp(lb, '-webkit-backdrop-filter');
      setStyleProp(lb, '--pm-lyr-bg-alpha', b.toFixed(4));
      var pcLyrLocal = false;
      try{
        var skNow = window.__bmCardsUIW24 && window.__bmCardsUIW24.getSkin ? window.__bmCardsUIW24.getSkin() : null;
        pcLyrLocal = !!(skNow && skNow.unified && !skNow.ghost && skNow.perCard && skNow.perCard.lyric && skNow.perCard.lyric.follow === false);
      }catch(_ep){}
      if (!pcLyrLocal) setStyleProp(lb, '--bm-ui-card-alpha', b.toFixed(4));
    }
  }

  function blurFilterStr(px){
    var p = Math.max(0, Math.min(60, Number(px == null ? (typeof st !== 'undefined' && st ? st.bgBlur : 0) : px) || 0));
    return (p > 0.05 ? 'blur(' + p.toFixed(1) + 'px) ' : '') + 'brightness(0.62) saturate(1.15)';
  }

  function applyBgBlur(){
    var bv = document.getElementById('bgVideo');
    var px = st.bgBlur + 'px';
    if (document.documentElement) setStyleProp(document.documentElement, '--bm-bg-blur', px, 'important');
    if (document.body) setStyleProp(document.body, '--bm-bg-blur', px, 'important');
    if (bv){
      setStyleProp(bv, '--bm-bg-blur', px, 'important');
      setStyleProp(bv, '--bg-blur', px, 'important');
      var want = blurFilterStr();
      if (bv.style.getPropertyValue('filter') !== want || bv.style.getPropertyPriority('filter') !== 'important'){
        bv.style.setProperty('filter', want, 'important');
      }
    }
    var rg = document.getElementById('rngBgBlur');
    if (rg && document.activeElement !== rg && rg.value !== String(st.bgBlur)) rg.value = String(st.bgBlur);
    var vb = document.getElementById('valBgBlur');
    if (vb && vb.textContent !== String(st.bgBlur)) vb.textContent = String(st.bgBlur);
  }

  function applyMode(){
    st.mode = normMode(st.mode);
    var b = document.body;
    setCls(b, 'bm-w1-mode-glass', st.mode === 'glass');
    setCls(b, 'bm-w1-mode-solid', st.mode === 'solid');
    setCls(b, 'bm-w1-mode-both', st.mode === 'both');
    if (!mask) buildMask();
    if (mask){
      var show = (st.mode === 'solid' || st.mode === 'both');
      var a = (clamp(st.maskAlpha, 0, 100) / 100).toFixed(4);
      var rgba = 'rgba(13, 17, 26, ' + a + ')';
      setStyleProp(mask, 'background', rgba, 'important');
      setStyleProp(mask, 'background-color', rgba, 'important');
      setStyleProp(mask, 'background-image', 'none', 'important');
      if (show){
        if (mask.hidden) mask.hidden = false;
        setCls(mask, 'on', true);
        setStyleProp(mask, 'display', 'block', 'important');
        setStyleProp(mask, 'visibility', 'visible', 'important');
        setStyleProp(mask, 'opacity', '1', 'important');
      } else {
        if (!mask.hidden) mask.hidden = true;
        setCls(mask, 'on', false);
        setStyleProp(mask, 'display', 'none', 'important');
        setStyleProp(mask, 'visibility', 'hidden', 'important');
        setStyleProp(mask, 'opacity', '0', 'important');
      }
    }
    for (var i = 0; i < modeBtns.length; i++){
      var mb = modeBtns[i];
      var on = mb.getAttribute('data-bgmode') === st.mode;
      setCls(mb, 'on', on);
      var ap = on ? 'true' : 'false';
      if (mb.getAttribute('aria-pressed') !== ap) mb.setAttribute('aria-pressed', ap);
    }
  }

  function syncUI(){
    for (var i = 0; i < SLIDER_KEYS.length; i++){
      var k = SLIDER_KEYS[i];
      var item = rows[k];
      if (!item) continue;
      if (item.rng.value !== String(st[k])) item.rng.value = String(st[k]);
      if (item.box && (document.activeElement !== item.box || item.box.dataset.dirty !== '1')){
        if (item.box.value !== String(st[k])) item.box.value = String(st[k]);
      }
      if (item.box) item.box.setAttribute('aria-valuenow', String(st[k]));
    }
  }

  function applyAll(persist){
    computeEff();
    if (origSet){
      try{
        origSet({
          cardBg: eff.cardBg, lyrBg: eff.lyrBg, btnOp: eff.btnOp, lyrOp: eff.lyrOp,
          cardBlur: st.cardBlur, bgBlur: Math.min(40, st.bgBlur)
        });
      }catch(e){}
    }
    setStyleProp(document.body, '--bm-w1-btn-op', String(Number((eff.btnOp / 100).toFixed(4))));
    setStyleProp(document.body, '--pm-card-alpha', String(Number((eff.cardBg / 100).toFixed(4))));
    setStyleProp(document.body, '--pm-btn-op', String(Number((eff.btnOp / 100).toFixed(4))));
    applyBackgrounds();
    applyBtnInline();
    applyTxtInline();
    applyBgBlur();
    applyMode();
    syncUI();
    if (persist) saveLocal();
    if (persist) touchPrefs();
    try{ window.dispatchEvent(new CustomEvent('bm-w1-alpha-applied', { detail: { cardBg: eff.cardBg, lyrBg: eff.lyrBg, cardBlur: st.cardBlur, bgBlur: st.bgBlur, persist: !!persist } })); }catch(_ee){}
  }

  function buildMask(){
    mask = document.getElementById('bmSolidBgMask');
    if (!mask){
      mask = document.createElement('div');
      mask.id = 'bmSolidBgMask';
      mask.setAttribute('aria-hidden', 'true');
      var bv = document.getElementById('bgVideo');
      if (bv && bv.parentNode) bv.parentNode.insertBefore(mask, bv.nextSibling);
      else document.body.insertBefore(mask, document.body.firstChild);
    } else {
      var bv2 = document.getElementById('bgVideo');
      if (bv2 && bv2.parentNode && mask.previousElementSibling !== bv2){
        bv2.parentNode.insertBefore(mask, bv2.nextSibling);
      }
    }
  }

  function makeSliderRow(key, container){
    var m = META[key];
    var row = document.createElement('div');
    row.className = 'pa-row bm-w1-row';
    row.setAttribute('data-row', key);

    var line = document.createElement('div');
    line.className = 'bm-w1-line';
    var id = 'bmW1' + key.charAt(0).toUpperCase() + key.slice(1);
    var lb = document.createElement('label');
    lb.className = 'bm-w1-lb';
    lb.setAttribute('for', id);
    lb.textContent = m.label;

    var nw = document.createElement('span');
    nw.className = 'bm-w1-numwrap';
    var box = document.createElement('input');
    box.type = 'text';
    box.setAttribute('inputmode', 'numeric');
    box.className = 'bm-num-box bm-w1-num';
    box.id = id + 'Num';
    box.setAttribute('data-numfor', key);
    box.setAttribute('aria-label', m.label + '数值');
    box.title = '单击或双击输入数值，回车确认（范围 ' + m.min + '~' + m.max + '）';
    box.value = String(st[key]);
    // 标记不交给全局 range 增强器，杜绝额外数字框与微调按钮
    box.setAttribute('data-bm-num-done', '1');
    var unit = document.createElement('span');
    unit.className = 'bm-w1-unit';
    unit.textContent = m.unit;

    nw.appendChild(box);
    nw.appendChild(unit);
    line.appendChild(lb);
    line.appendChild(nw);

    var r = document.createElement('input');
    r.type = 'range';
    r.className = 'bm-w1-rng';
    r.id = id;
    r.min = String(m.min);
    r.max = String(m.max);
    r.step = String(m.step);
    r.value = String(st[key]);
    r.setAttribute('aria-label', m.label);
    if (key === 'cardBg' || key === 'lyrBg' || key === 'btnOp' || key === 'lyrOp' || key === 'cardBlur' || key === 'bgBlur'){
      r.setAttribute('data-pa', key);
    } else if (key === 'maxAlpha' || key === 'minText'){
      r.setAttribute('data-pa-limit', key);
      r.setAttribute('data-limit', key);
    } else {
      r.setAttribute('data-pa-mask', key);
    }
    r.setAttribute('data-w1-key', key);
    r.setAttribute('data-bm-num-done', '1');
    r.dataset.bmNumDone = '1';

    row.appendChild(line);
    row.appendChild(r);
    container.appendChild(row);

    function fromRange(){
      st[key] = sanitize(key, r.value);
      applyAll(true);
    }
    r.addEventListener('input', fromRange);
    r.addEventListener('change', function(){ fromRange(); try{ if (typeof window.__bmFlushUiPrefs === 'function') window.__bmFlushUiPrefs(); }catch(_ef){} });

    function parseBox(){
      var s = String(box.value || '').replace(/，/g, '.').replace(',', '.').replace(/%/g, '').replace(/px/gi, '');
      var mt = s.match(/-?\d+(?:\.\d+)?/);
      if (!mt) return null;
      var v = Number(mt[0]);
      return isFinite(v) ? v : null;
    }
    function commit(normalize){
      var v = parseBox();
      if (v == null){
        if (normalize) box.value = String(st[key]);
        return;
      }
      st[key] = sanitize(key, v);
      applyAll(true);
      if (normalize) box.value = String(st[key]);
    }
    box.addEventListener('input', function(e){
      e.stopPropagation();
      box.dataset.dirty = '1';
      commit(false);
    });
    box.addEventListener('change', function(e){
      e.stopPropagation();
      commit(true);
      box.dataset.dirty = '';
    });
    box.addEventListener('focus', function(){
      box.dataset.dirty = '';
      box.value = String(st[key]);
      try{ box.select(); }catch(e){}
    });
    box.addEventListener('blur', function(){
      if (box.dataset.dirty === '1') commit(true);
      box.dataset.dirty = '';
      box.value = String(st[key]);
    });
    box.addEventListener('keydown', function(e){
      e.stopPropagation();
      if (e.key === 'Enter'){
        e.preventDefault();
        box.dataset.dirty = '';
        commit(true);
        box.dataset.dirty = '';
        try{ box.blur(); }catch(err){}
      } else if (e.key === 'Escape'){
        e.preventDefault();
        box.dataset.dirty = '';
        box.value = String(st[key]);
        try{ box.blur(); }catch(err){}
      } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown'){
        e.preventDefault();
        box.dataset.dirty = '';
        var d = (e.key === 'ArrowUp') ? m.step : -m.step;
        st[key] = sanitize(key, st[key] + d);
        box.value = String(st[key]);
        applyAll(true);
      }
    });
    ['pointerdown','mousedown','click','dblclick'].forEach(function(ev){
      box.addEventListener(ev, function(e){
        e.stopPropagation();
        if (ev === 'dblclick'){
          e.preventDefault();
          try{ box.focus(); box.select(); }catch(err){}
        }
      });
    });

    rows[key] = { row: row, rng: r, box: box };
  }

  function buildPanel(){
    pop = document.getElementById('bmCardAlphaPop');
    if (!pop){
      pop = document.createElement('div');
      pop.id = 'bmCardAlphaPop';
      pop.className = '';
      document.body.appendChild(pop);
    }
    rows = {};
    modeBtns = [];
    pop.innerHTML = '';

    var head = document.createElement('div');
    head.className = 'pa-head bm-w1-head';
    head.innerHTML = '<span class="pa-title">透明度与毛玻璃调节</span><button type="button" class="pa-x" id="bmAlphaClose" title="收起面板" aria-label="收起面板">×</button>';
    pop.appendChild(head);

    var sub = document.createElement('div');
    sub.className = 'pa-sub bm-w1-sub';
    sub.textContent = '四路独立调节、各自记忆；右侧数值框可单击或双击输入，回车立即生效。';
    pop.appendChild(sub);

    // 前四个即四路透明度滑条，保持原 data-pa 键名兼容
    ALPHA_KEYS.forEach(function(k){ makeSliderRow(k, pop); });

    var sec1 = document.createElement('div');
    sec1.className = 'bm-w1-sec';
    sec1.textContent = '毛玻璃模糊（0 为清晰原画面）';
    pop.appendChild(sec1);
    makeSliderRow('cardBlur', pop);
    makeSliderRow('bgBlur', pop);

    var sec2 = document.createElement('div');
    sec2.className = 'bm-w1-sec';
    sec2.textContent = '透明度限制';
    pop.appendChild(sec2);
    makeSliderRow('maxAlpha', pop);
    makeSliderRow('minText', pop);
    var noteLimit = document.createElement('div');
    noteLimit.className = 'bm-w1-note';
    noteLimit.textContent = '限制说明：上限统一约束各通道最实程度不超过设定值；最低可读限制保护文字不透明度不低于设定值（默认零不额外限制，两者交叉时自动收敛）。';
    pop.appendChild(noteLimit);

    var sec3 = document.createElement('div');
    sec3.className = 'bm-w1-sec';
    sec3.textContent = '首页背景模式（毛玻璃保留，纯色非粉色）';
    pop.appendChild(sec3);
    var modes = document.createElement('div');
    modes.className = 'bm-w1-modes';
    modes.setAttribute('role', 'group');
    modes.setAttribute('aria-label', '首页背景模式');
    [
      ['glass', '毛玻璃背景'],
      ['solid', '纯色半透明遮罩'],
      ['both', '毛玻璃 + 纯色遮罩叠加']
    ].forEach(function(pair){
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'bm-w1-mode';
      b.setAttribute('data-bgmode', pair[0]);
      b.setAttribute('data-mode', pair[0]);
      b.id = 'bmW1Mode' + (pair[0] === 'glass' ? 'Glass' : (pair[0] === 'solid' ? 'Solid' : 'Both'));
      b.textContent = pair[1];
      b.title = pair[1];
      b.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        st.mode = pair[0];
        applyAll(true);
      });
      modes.appendChild(b);
      modeBtns.push(b);
    });
    pop.appendChild(modes);

    makeSliderRow('maskAlpha', pop);

    var presets = document.createElement('div');
    presets.className = 'pa-presets bm-w1-presets';
    [
      ['reset', '恢复原样'],
      ['light', '微透'],
      ['half', '半透看片'],
      ['lyronly', '只留歌词']
    ].forEach(function(pair){
      var b = document.createElement('button');
      b.type = 'button';
      b.className = 'pa-p bm-w1-p';
      b.setAttribute('data-preset', pair[0]);
      b.textContent = pair[1];
      b.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        var p = pair[0];
        if (p === 'reset'){
          for (var dk in DEF) st[dk] = DEF[dk];
        } else if (p === 'light'){
          st.cardBg = 45; st.lyrBg = 40; st.btnOp = 85; st.lyrOp = 100;
          st.maxAlpha = 100; st.minText = 0;
        } else if (p === 'half'){
          st.cardBg = 18; st.lyrBg = 22; st.btnOp = 65; st.lyrOp = 95;
          st.maxAlpha = 100; st.minText = 0;
        } else if (p === 'lyronly'){
          st.cardBg = 0; st.lyrBg = 0; st.btnOp = 0; st.lyrOp = 100;
          st.maxAlpha = 100; st.minText = 0;
        }
        applyAll(true);
      });
      presets.appendChild(b);
    });
    pop.appendChild(presets);

    document.getElementById('bmAlphaClose').addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      setOpen(false);
    });

    // 原模块把输入监听挂在旧节点上，这里阻止原全局点击外部关闭误判并自行处理外部点击
    if (!pop.dataset.bmW1DocBound){
      pop.dataset.bmW1DocBound = '1';
      document.addEventListener('click', function(e){
        if (!pop || !pop.classList.contains('on')) return;
        var t = e.target;
        if (t && t.nodeType !== 1) t = t.parentElement;
        if (!t) return;
        if (pop.contains(t)) return;
        if (t.closest && (t.closest('#bmAlphaBtn') || t.closest('#bmCardViewCtl'))) return;
        // 点击外观面板模糊滑条时也保持透明度面板状态由用户决定，不收起
        if (t.closest && (t.closest('#lookPop') || t.closest('.bm-num-popedit'))) return;
        setOpen(false);
      }, false);

      window.addEventListener('resize', positionPop);
      window.addEventListener('scroll', positionPop, true);

      var moPop = new MutationObserver(function(){
        positionPop();
        syncBtnState();
      });
      moPop.observe(pop, { attributes: true, attributeFilter: ['class'] });
    }
  }

  function positionPop(){
    if (!pop || !pop.classList.contains('on')) return;
    var anchor = document.getElementById('bmAlphaBtn') || document.getElementById('bmCardViewCtl');
    var z = parseFloat(document.body.style.zoom);
    if (!isFinite(z) || z < 0.3 || z > 4) z = 1;
    var pw = pop.offsetWidth || 348;
    var ph = pop.offsetHeight || 760;
    var vw = (window.innerWidth || 1200) / z;
    var vh = (window.innerHeight || 800) / z;
    var left = (vw - pw - 20);
    var top = 70;
    if (anchor){
      var r = anchor.getBoundingClientRect();
      if (r.width || r.height){
        left = r.right / z - pw - 2;
        top = r.bottom / z + 8;
      }
    }
    left = Math.max(10, Math.min(vw - pw - 10, left));
    if (top + ph > vh - 10) top = Math.max(10, vh - ph - 10);
    pop.style.setProperty('left', Math.round(left) + 'px', 'important');
    pop.style.setProperty('top', Math.round(top) + 'px', 'important');
  }

  function syncBtnState(){
    var btn = document.getElementById('bmAlphaBtn');
    if (!btn || !pop) return;
    var open = pop.classList.contains('on');
    var custom = ALPHA_KEYS.some(function(k){ return st[k] !== 100; }) || st.maxAlpha < 100 || st.minText > 0 || st.mode !== 'glass';
    btn.classList.toggle('pa-on', open || custom);
  }

  function setOpen(force){
    if (!pop) buildPanel();
    var on = (typeof force === 'boolean') ? force : !pop.classList.contains('on');
    pop.classList.toggle('on', on);
    syncBtnState();
    if (on){ syncUI(); positionPop(); }
  }

  function bindOpenBtn(){
    var btn = document.getElementById('bmAlphaBtn');
    var ctl = document.getElementById('bmCardViewCtl');
    if (!btn && ctl){
      btn = document.createElement('button');
      btn.type = 'button';
      btn.id = 'bmAlphaBtn';
      btn.className = 'cv-btn';
      btn.textContent = '透明度';
      btn.title = '调节背景、按钮、文字透明度与背景毛玻璃';
      ctl.appendChild(btn);
    }
    if (btn && !btn.dataset.bmW1Bound){
      btn.dataset.bmW1Bound = '1';
      // 捕获阶段统一接管开关并拦截旧重复监听，保证一次点击只切换一次、永不双弹
      btn.addEventListener('click', function(e){
        e.preventDefault();
        e.stopImmediatePropagation();
        setOpen();
      }, true);
    }
  }

  function bindLookBlur(){
    var rg = document.getElementById('rngBgBlur');
    if (!rg || rg.dataset.bmW1Bound) return;
    rg.dataset.bmW1Bound = '1';
    function syncFromLook(){
      var v = sanitize('bgBlur', rg.value);
      if (st.bgBlur !== v || rows.bgBlur.rng.value !== String(v)){
        st.bgBlur = v;
        applyAll(true);
      } else {
        applyBgBlur();
        syncUI();
      }
      var vb = document.getElementById('valBgBlur');
      if (vb) vb.textContent = String(st.bgBlur);
    }
    rg.addEventListener('input', syncFromLook, false);
    rg.addEventListener('change', syncFromLook, false);
  }

  function startGuards(){
    if (guardsStarted) return;
    guardsStarted = true;

    // 监听背景视频 style 外部覆写：立即恢复用户设定 blur，不被定时器弹回
    var bv = document.getElementById('bgVideo');
    if (bv && typeof MutationObserver !== 'undefined'){
      var moBv = new MutationObserver(function(){
        var want = blurFilterStr();
        if (bv.style.getPropertyValue('filter') !== want || bv.style.getPropertyPriority('filter') !== 'important'){
          bv.style.setProperty('filter', want, 'important');
          bv.style.setProperty('--bm-bg-blur', st.bgBlur + 'px', 'important');
          bv.style.setProperty('--bg-blur', st.bgBlur + 'px', 'important');
        }
      });
      moBv.observe(bv, { attributes: true, attributeFilter: ['style'] });
    }

    // 新渲染的歌词行 / 按钮即时补上 inline !important
    if (typeof MutationObserver !== 'undefined' && document.body){
      var pend = false;
      var moBody = new MutationObserver(function(muts){
        if (!customTxtOn() && !customBtnOn()) return;
        var hit = false;
        for (var i = 0; i < muts.length; i++){
          var m = muts[i];
          if (m.type === 'childList' && m.addedNodes && m.addedNodes.length){ hit = true; break; }
        }
        if (!hit || pend) return;
        pend = true;
        (window.queueMicrotask || function(f){ setTimeout(f, 0); })(function(){
          pend = false;
          applyBtnInline();
          applyTxtInline();
        });
      });
      moBody.observe(document.body, { childList: true, subtree: true });
    }

    setInterval(function(){
      try{
        if (!document.body) return;
        // 仅在 DOM 被外部覆写或节点重建时修补，平时不重排
        var bv = document.getElementById('bgVideo');
        if (bv){
          var want = blurFilterStr();
          if (bv.style.getPropertyValue('filter') !== want) applyBgBlur();
        }
        var wantShow = (st.mode === 'solid' || st.mode === 'both');
        if (!mask || !mask.isConnected) buildMask();
        if (mask){
          var disp = getComputedStyle(mask).display;
          if ((wantShow && disp === 'none') || (!wantShow && disp !== 'none')) applyMode();
          if (wantShow){
            var ra = getComputedStyle(mask).backgroundColor;
            var wantA = (clamp(st.maskAlpha, 0, 100) / 100).toFixed(4);
            if (wantA !== '0.0000' && ra && ra.indexOf('rgba') === 0){
              var lastA = parseFloat(ra.slice(ra.lastIndexOf(',') + 1));
              if (isFinite(lastA) && Math.abs(lastA - st.maskAlpha / 100) > 0.01) applyMode();
            }
          }
        }
        applyBtnInline();
        applyTxtInline();
        if (customBtnOn() || eff.cardBg < 100 || eff.lyrBg < 100){
          applyBackgrounds();
          setStyleProp(document.body, '--bm-w1-btn-op', String(Number((eff.btnOp / 100).toFixed(4))));
        }
        bindOpenBtn();
        bindLookBlur();
      }catch(e){}
    }, 700);
  }

  function exposeApi(){
    window.__bmW1Alpha = {
      get: function(){
        var out = {};
        for (var k in st) out[k] = st[k];
        out.effective = { cardBg: eff.cardBg, lyrBg: eff.lyrBg, btnOp: eff.btnOp, lyrOp: eff.lyrOp };
        return out;
      },
      getEffective: function(){ computeEff(); return { cardBg: eff.cardBg, lyrBg: eff.lyrBg, btnOp: eff.btnOp, lyrOp: eff.lyrOp }; },
      set: function(patch){
        if (patch && typeof patch === 'object'){
          for (var k in patch){
            if (k === 'mode') st.mode = normMode(patch.mode);
            else if (META[k] && patch[k] != null && isFinite(Number(patch[k]))) st[k] = sanitize(k, patch[k]);
          }
        }
        applyAll(true);
      },
      setMode: function(m){ st.mode = normMode(m); applyAll(true); },
      setOpen: setOpen,
      openPop: function(){ setOpen(true); },
      closePop: function(){ setOpen(false); },
      apply: function(){ applyAll(false); }
    };
    if (origApi){
      try{
        origApi.set = function(patch){
          window.__bmW1Alpha.set(patch || {});
        };
        origApi.openPop = function(){ setOpen(true); };
        origApi.apply = function(){ applyAll(false); };
      }catch(e){}
    }
  }

  var booted = false;
  function boot(){
    if (booted) return;
    if (!document.body){
      setTimeout(boot, 50);
      return;
    }
    booted = true;
    // 标记：新版透明度/毛玻璃面板已接管，旧面板的兼容补丁样式据此让位，便于两片段同页共存
    setCls(document.body, 'bm-w1-alpha-glass', true);
    buildMask();
    buildPanel();
    bindOpenBtn();
    bindLookBlur();
    exposeApi();
    applyAll(false);
    saveLocal();
    startGuards();
    if (!origApi){
      setTimeout(bindOpenBtn, 600);
      setTimeout(bindOpenBtn, 1500);
    }
  }

  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', function(){ boot(); }, { once: true });
    // 片段合入在 body 末尾时 DOM 已基本可用，同步先建一次避免外部过早调用
    if (document.body && document.getElementById('bmCardAlphaPop')) boot();
  } else {
    boot();
  }
})();
