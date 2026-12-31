
(function(){
  /* 幂等守卫：重复注入 / 合并进 player.html 只初始化一次 */
  if (window.__bmW6WsInit) return;
  window.__bmW6WsInit = true;
  'use strict';

  var LS_KEY = 'bm_w6_card_layout_v1';
  var CARDS = ['ctl', 'lyr', 'que'];
  var DEF = {
    v: 1,
    land: { order: ['ctl', 'lyr', 'que'], w1: 336, w3: 380, h: { ctl: 1, lyr: 1, que: 1 } },
    port: { order: ['ctl', 'lyr', 'que'], h: { ctl: 0.33, lyr: 0.38, que: 0.28 } },
    tab: 'queue'
  };
  var MIN_SIDE = 260, MIN_MID = 320, GAP = 12;
  var PORT_MINGAP = 12;
  var LAND_MIN_W = 880;      // 三列卡片所需的最小舞台可用宽度
  var PORT_MIN_H = { ctl: 250, lyr: 220, que: 210 };
  var LAND_MIN_H = 260;

  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return o; } }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function byId(id){ return document.getElementById(id); }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function validOrder(arr){
    if (!arr || arr.length !== 3) return null;
    var seen = {};
    for (var i = 0; i < 3; i++){ if (CARDS.indexOf(arr[i]) < 0 || seen[arr[i]]) return null; seen[arr[i]] = 1; }
    return arr.slice();
  }

  function loadState(){
    var st = clone(DEF);
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (!raw) return st;
      var sv = JSON.parse(raw);
      if (!sv || typeof sv !== 'object') return st;
      if (sv.land && typeof sv.land === 'object'){
        var lo = validOrder(sv.land.order); if (lo) st.land.order = lo;
        st.land.w1 = clamp(num(sv.land.w1, DEF.land.w1), MIN_SIDE, 2000);
        st.land.w3 = clamp(num(sv.land.w3, DEF.land.w3), MIN_SIDE, 2000);
        if (sv.land.h && typeof sv.land.h === 'object'){
          CARDS.forEach(function(id){ st.land.h[id] = clamp(num(sv.land.h[id], 1), 0.3, 1); });
        }
      }
      if (sv.port && typeof sv.port === 'object'){
        var po = validOrder(sv.port.order); if (po) st.port.order = po;
        if (sv.port.h && typeof sv.port.h === 'object'){
          CARDS.forEach(function(id){ st.port.h[id] = clamp(num(sv.port.h[id], DEF.port.h[id]), 0.15, 0.85); });
        }
      }
      /* W63：默认歌曲列表（不恢复上次的评论标签，避免加载后评论自动弹出） */
      st.tab = 'queue';
    }catch(e){}
    return st;
  }

  var state = loadState();
  var mode = 'off';          // off / landscape / portrait
  var active = false;
  var busy = false;
  var els = {};
  var drag = null;
  var lastSig = '';
  var patrolTimer = 0, resizeTimer = 0, syncTimer = 0;
  var ro = null, moCard = null, moBody = null;
  var built = false;
  var docBound = false;

  function saveState(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){}
  }
  function modeKey(){ return mode === 'portrait' ? 'port' : 'land'; }

  /* ---------------- 内联样式拦截（工作区启用期间接管旧脚本的尺寸/底色写入） ---------------- */
  function lower(s){ return String(s || '').toLowerCase(); }
  var CARD_BLOCK = {
    'height':1, 'max-height':1, 'min-height':1, 'flex':1, 'flex-grow':1, 'flex-shrink':1, 'flex-basis':1,
    'margin-bottom':1, 'margin-top':1, 'margin':1,
    'grid-template-columns':1, 'grid-template-rows':1, 'grid-template-areas':1,
    'background':1, 'background-color':1, 'background-image':1, 'border-color':1, 'box-shadow':1,
    'backdrop-filter':1, '-webkit-backdrop-filter':1, 'padding':1, 'padding-top':1, 'padding-bottom':1
  };
  var LB_BLOCK = {
    'height':1, 'max-height':1, 'min-height':1, 'flex':1, 'flex-grow':1, 'flex-shrink':1, 'flex-basis':1,
    'grid-column':1, 'grid-row':1, 'grid-area':1, 'align-self':1, 'justify-self':1, 'place-self':1,
    'width':1, 'min-width':1, 'max-width':1, 'margin':1, 'margin-top':1, 'margin-bottom':1,
    'background':1, 'background-color':1, 'background-image':1, 'border-color':1, 'box-shadow':1,
    'backdrop-filter':1, '-webkit-backdrop-filter':1, 'padding':1, 'padding-top':1, 'padding-bottom':1,
    'position':1, 'inset':1, 'top':1, 'left':1, 'right':1, 'bottom':1
  };
  var SQ_BLOCK = {
    'height':1, 'max-height':1, 'min-height':1, 'flex':1, 'flex-grow':1, 'flex-shrink':1, 'flex-basis':1,
    'margin':1, 'margin-top':1, 'margin-bottom':1, 'transition':1
  };
  function blockedIn(map, prop){
    prop = lower(prop);
    if (prop.indexOf('--') === 0) return false;   // 自定义属性（透明度/歌词字号等）一律放行
    return !!map[prop];
  }
  function wrapStyleSet(el, map){
    if (!el || !el.style || el.__bmW6SetWrapped) return;
    var origSet = el.style.setProperty.bind(el.style);
    el.__bmW6SetWrapped = true;
    try{
      el.style.setProperty = function(prop, val, prio){
        if (active && blockedIn(map, prop)) return;
        return origSet(prop, val, prio);
      };
    }catch(e){}
  }
  function clearInline(el, map){
    if (!el || !el.style) return;
    var props = [];
    for (var k in map) props.push(k);
    for (var i = 0; i < props.length; i++){
      try{ if (el.style.getPropertyValue(props[i]) !== '') el.style.removeProperty(props[i]); }catch(e){}
    }
  }

  /* ---------------- 构建卡片 chrome（幂等） ---------------- */
  function mk(tag, cls, html){
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (html) d.innerHTML = html;
    return d;
  }
  function headHTML(cardId, title, extra){
    return '<span class="bm-w6-grip" data-w6-grip="' + cardId + '" title="按住拖动卡片头，可与其他卡片交换位置">⋮⋮</span>'
      + '<span class="bm-w6-title">' + title + '</span>'
      + (extra || '')
      + '<span class="bm-w6-sp"></span>'
      + '<button type="button" class="bm-w6-mini" data-w6-act="reset" title="重置全部卡片布局（位置、列宽、高度）">↺</button>';
  }
  function buildChrome(){
    if (built) return true;
    var stage = byId('stage');
    var card = document.querySelector('#stage > .now-card') || document.querySelector('.now-card');
    var lb = byId('lyricBox');
    if (!stage || !card || !lb) return false;
    built = true;
    els.stage = stage;
    els.card = card;
    els.lb = lb;
    els.info = card.querySelector('.now-info');
    els.cover = byId('coverStage');
    els.meta = byId('pmLeftMetaBox');
    els.sq = byId('pmStageQueue');
    els.cmDrawer = byId('cmDrawer');
    els.upnext = card.parentElement ? card.parentElement.querySelector(':scope > .upnext') : null;

    /* 左卡包装层（未启用时 display:contents 让位旧布局） */
    var ctl = byId('bmW6Ctl');
    if (!ctl){
      ctl = mk('div', 'bm-w6-card', '');
      ctl.id = 'bmW6Ctl';
      ctl.setAttribute('data-w6-card', 'ctl');
      ctl.innerHTML = '<div class="bm-w6-head" data-w6-card="ctl">' + headHTML('ctl', '唱片 · 控制', '') + '</div>'
        + '<div class="bm-w6-body"></div>'
        + '<div class="bm-w6-rs" data-w6-rs="ctl" title="上下拖动调整卡片高度（双击恢复）"></div>';
      card.appendChild(ctl);
    }
    els.ctl = ctl; els.ctlBody = ctl.querySelector('.bm-w6-body');

    /* 右卡包装层（队列 + 评论标签） */
    var que = byId('bmW6Que');
    if (!que){
      que = mk('div', 'bm-w6-card', '');
      que.id = 'bmW6Que';
      que.setAttribute('data-w6-card', 'que');
      /* W64：旧「队列 / 评论」上下标签已删除（同框分页由 W64 卡片头页签接管） */
      var tabs = '';
      que.innerHTML = '<div class="bm-w6-head" data-w6-card="que">' + headHTML('que', '歌单 · 队列', tabs) + '</div>'
        + '<div class="bm-w6-body"><div id="bmW6CmHost"></div></div>'
        + '<div class="bm-w6-rs" data-w6-rs="que" title="上下拖动调整卡片高度（双击恢复）"></div>';
      card.appendChild(que);
    }
    els.que = que; els.queBody = que.querySelector('.bm-w6-body'); els.cmHost = byId('bmW6CmHost');

    /* 两条列间 splitter */
    if (!byId('bmW6Split1')){
      var s1 = mk('div', 'bm-w6-split', ''); s1.id = 'bmW6Split1'; s1.setAttribute('data-w6-split', '1'); s1.title = '左右拖动调整列宽（双击恢复默认）';
      card.appendChild(s1);
      var s2 = mk('div', 'bm-w6-split', ''); s2.id = 'bmW6Split2'; s2.setAttribute('data-w6-split', '2'); s2.title = '左右拖动调整列宽（双击恢复默认）';
      card.appendChild(s2);
    }
    els.split1 = byId('bmW6Split1'); els.split2 = byId('bmW6Split2');

    /* 歌词卡的头与高度手柄（直接作为 #lyricBox 子节点，保持其父级链不变） */
    if (lb && !byId('bmW6LyrHead')){
      var lh = mk('div', 'bm-w6-head', headHTML('lyr', '歌词',
        '<button type="button" class="bm-w6-mini" data-w6-act="fold" title="收起歌词（恢复原折叠布局）">收起</button>'));
      lh.id = 'bmW6LyrHead';
      lh.setAttribute('data-w6-card', 'lyr');
      lb.insertBefore(lh, lb.firstChild);
      var lrs = mk('div', 'bm-w6-rs', '');
      lrs.id = 'bmW6LyrRs';
      lrs.setAttribute('data-w6-rs', 'lyr');
      lrs.title = '上下拖动调整卡片高度（双击恢复）';
      lb.appendChild(lrs);
      try{ lb.classList.add('bm-w6-card'); }catch(e){}
    }
    els.lyrHead = byId('bmW6LyrHead');
    els.lyrRs = byId('bmW6LyrRs');

    /* 样式拦截：必须在启用前装好 */
    wrapStyleSet(card, CARD_BLOCK);
    wrapStyleSet(lb, LB_BLOCK);
    if (els.sq) wrapStyleSet(els.sq, SQ_BLOCK);
    bindEvents();
    return true;
  }

  /* ---------------- 卡片元素映射 ---------------- */
  function elForCard(id){
    if (id === 'ctl') return els.ctl;
    if (id === 'lyr') return els.lb;
    if (id === 'que') return els.que;
    return null;
  }
  function cardIdFromNode(node){
    if (!node) return null;
    if (node === els.ctl) return 'ctl';
    if (node === els.lb) return 'lyr';
    if (node === els.que) return 'que';
    return null;
  }

  /* ---------------- 布局变量（幂等写入，无变化零 DOM 写） ---------------- */
  function setVar(el, prop, val){
    if (!el || !el.style) return;
    try{ if (el.style.getPropertyValue(prop) !== val) el.style.setProperty(prop, val); }catch(e){}
  }
  function landscapeMetrics(){
    var total = Math.max(0, els.card.clientWidth || Math.round(els.card.getBoundingClientRect().width));
    var avail = total - 2 * GAP - MIN_MID;
    var w1 = clamp(state.land.w1, MIN_SIDE, Math.max(MIN_SIDE, avail - MIN_SIDE));
    var w3 = clamp(state.land.w3, MIN_SIDE, Math.max(MIN_SIDE, avail - w1));
    var mid = Math.max(0, total - w1 - w3 - 2 * GAP);
    return { total: total, w1: w1, w3: w3, mid: mid, avail: avail };
  }
  function applyLayout(){
    if (!active || !els.card) return;
    var card = els.card;
    var total = Math.max(0, card.clientWidth || Math.round(card.getBoundingClientRect().width));
    var wsH = Math.max(200, Math.round(card.clientHeight || card.getBoundingClientRect().height));

    if (mode === 'landscape'){
      var m = landscapeMetrics();
      setVar(card, '--w6-w1', Math.round(m.w1) + 'px');
      setVar(card, '--w6-w3', Math.round(m.w3) + 'px');
    }
    var o = state[modeKey()].order;
    for (var i = 0; i < 3; i++){
      var id = o[i];
      setVar(card, '--w6-col-' + id, String(i * 2 + 1));
      setVar(card, '--w6-ord-' + id, String(i));
    }
    var hs = state[modeKey()].h;
    if (mode === 'landscape'){
      for (var j = 0; j < 3; j++){
        var cid = CARDS[j];
        var r = clamp(num(hs[cid], 1), 0.3, 1);
        var px;
        if (r >= 0.995) px = wsH;
        else px = clamp(Math.round(wsH * r), LAND_MIN_H, Math.max(LAND_MIN_H, wsH));
        setVar(card, '--w6-h-' + cid, px + 'px');
      }
    } else {
      var availH = Math.max(180, wsH - 2 * PORT_MINGAP);
      for (var k = 0; k < 3; k++){
        var cid2 = CARDS[k];
        var rr = clamp(num(hs[cid2], DEF.port.h[cid2]), 0.15, 0.85);
        var px2 = Math.max(PORT_MIN_H[cid2], Math.round(availH * rr));
        setVar(card, '--w6-h-' + cid2, px2 + 'px');
      }
    }
    els._wsH = wsH;
    els._total = total;
  }

  /* ---------------- 模式判定 ---------------- */
  function detectMode(){
    if (!els.stage || !els.card) return 'off';
    /* W63：原生全屏切换瞬间视口/舞台宽度可能瞬时为 0 或跨档；900ms 窗口内保持当前模式，
       避免 deactivate()→activate() 把工作区卡片拆掉重建（clearInlineAll + 节点搬家 + 全量重排）。 */
    if (active && mode && mode !== 'off' && (Date.now() - (window.__bm63FsBusy || 0) < 900)) return mode;
    var vw = window.innerWidth || document.documentElement.clientWidth || 0;
    var vh = window.innerHeight || document.documentElement.clientHeight || 0;
    if (!vw || !vh) return 'off';
    if (vw <= 820) return 'off';
    if (vw <= 960 && vh <= 520) return 'off';          // 横屏手机：保持旧紧凑横版
    var body = document.body;
    if (body && body.classList.contains('screensaver-mode')) return 'off';
    var c = els.card;
    if (c.classList.contains('pm-pure-mode') || c.classList.contains('pm-fold-stage') || c.classList.contains('pm-lof-on')
        || c.classList.contains('bm-lc-host-on') || c.classList.contains('pm-fill-right') || c.classList.contains('bm-clean-on')
        || c.classList.contains('bm-w2-folded')){
      return 'off';
    }
    var stW = els.stage.clientWidth || 0;
    if (vw >= 1000 && (vw / vh) >= 1.15 && stW >= 880) return 'landscape';
    return 'portrait';
  }

  /* ---------------- 标签页（队列 / 评论） ---------------- */
  function updateTabUi(){
    var que = els.que;
    if (que){
      var cm = (state.tab === 'comments');
      if (que.classList.contains('bm-w6-tab-comments') !== cm) que.classList.toggle('bm-w6-tab-comments', cm);
    }
    if (els.que){
      var tabs = els.que.querySelectorAll('.bm-w6-tab');
      for (var i = 0; i < tabs.length; i++){
        var t = tabs[i];
        var on = t.getAttribute('data-w6-tab') === state.tab;
        if (t.classList.contains('on') !== on) t.classList.toggle('on', on);
        var sel = on ? 'true' : 'false';
        if (t.getAttribute('aria-selected') !== sel) t.setAttribute('aria-selected', sel);
      }
    }
  }
  function openCommentsImpl(){
    if (!active || !els.cmDrawer) return;
    if (els.cmHost && els.cmDrawer.parentNode !== els.cmHost) els.cmHost.appendChild(els.cmDrawer);
    busy = true;
    try{
      if (!document.body.classList.contains('cm-open')){
        if (typeof window.cmOpenDrawer === 'function') window.cmOpenDrawer();
        else { var bc = byId('btnComments'); if (bc) bc.click(); }
      }
      if (typeof window.cmSetPinState === 'function') window.cmSetPinState(true);
    }catch(e){}
    busy = false;
  }
  function closeCommentsImpl(){
    busy = true;
    try{
      if (document.body.classList.contains('cm-open')){
        if (typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer();
        else { var cc = byId('cmClose'); if (cc) cc.click(); }
      }
    }catch(e){}
    busy = false;
  }
  function setTab(tab, persist){
    tab = (tab === 'comments') ? 'comments' : 'queue';
    if (state.tab === tab){ updateTabUi(); return; }
    state.tab = tab;
    if (persist !== false) saveState();
    updateTabUi();
    if (!active) return;
    if (tab === 'comments') openCommentsImpl();
    else closeCommentsImpl();
  }

  /* ---------------- 激活 / 停用（自动让位旧布局） ---------------- */
  function clearInlineAll(){
    clearInline(els.card, CARD_BLOCK);
    clearInline(els.lb, LB_BLOCK);
    if (els.sq) clearInline(els.sq, SQ_BLOCK);
  }
  function activate(m){
    mode = m;
    active = true;
    clearInlineAll();
    if (els.cover && els.ctlBody && els.cover.parentNode !== els.ctlBody) els.ctlBody.appendChild(els.cover);
    if (els.meta && els.ctlBody && els.meta.parentNode !== els.ctlBody) els.ctlBody.appendChild(els.meta);
    if (els.sq && els.queBody){
      var oldCmHost = byId('bmW6CmHost');
      if (els.sq.parentNode !== els.queBody) els.queBody.insertBefore(els.sq, (oldCmHost && oldCmHost.parentNode === els.queBody) ? oldCmHost : null);
    }
    if (els.cmDrawer && els.cmHost && els.cmDrawer.parentNode !== els.cmHost){
      els.cmHost.appendChild(els.cmDrawer);
      els.cmDrawer.setAttribute('data-bm-w6-dock', '1');
    }
    if (els.cmDrawer) els.cmDrawer.setAttribute('data-bm-w6-dock', '1');
    document.body.classList.add('bm-w6-ws');
    els.card.classList.add('bm-w6-ws');
    if (els.card.classList.contains('bm-w6-port') !== (m === 'portrait')) els.card.classList.toggle('bm-w6-port', m === 'portrait');
    if (els.lb && !els.lb.classList.contains('bm-w6-card')) els.lb.classList.add('bm-w6-card');
    lastSig = '';
    applyLayout();
    updateTabUi();
    if (state.tab === 'comments') openCommentsImpl();
  }
  function deactivate(){
    if (!active) return;
    active = false;
    mode = 'off';
    if (state.tab === 'comments'){
      closeCommentsImpl();
      state.tab = 'queue';
      updateTabUi();
    }
    if (els.card){
      els.card.classList.remove('bm-w6-ws', 'bm-w6-port');
    }
    document.body.classList.remove('bm-w6-ws');
    /* 恢复 #pmStageQueue 为 .now-card 的兄弟（在 .upnext 之前） */
    if (els.sq && els.stage){
      try{
        var up = els.stage.querySelector(':scope > .upnext');
        if (up && up.parentNode === els.stage) els.stage.insertBefore(els.sq, up);
        else els.stage.appendChild(els.sq);
      }catch(e){ try{ els.stage.appendChild(els.sq); }catch(e2){} }
    }
    /* 恢复封面为 .now-card 直接子项、pmLeftMetaBox 回到 .now-info */
    if (els.cover && els.card){
      try{
        if (els.cover.parentNode !== els.card){
          var info = els.card.querySelector('.now-info');
          if (info && info.parentNode === els.card) els.card.insertBefore(els.cover, info);
          else els.card.appendChild(els.cover);
        }
      }catch(e){}
    }
    if (els.meta && els.info){
      try{
        if (els.meta.parentNode !== els.info){
          if (els.lb && els.lb.parentNode === els.info) els.info.insertBefore(els.meta, els.lb);
          else els.info.insertBefore(els.meta, els.info.firstChild);
        }
      }catch(e){}
    }
    /* 评论区抽屉复位到 body（#cmToast 之前），走原有右侧抽屉/底部弹层逻辑 */
    if (els.cmDrawer){
      try{
        els.cmDrawer.removeAttribute('data-bm-w6-dock');
        if (els.cmDrawer.parentNode !== document.body){
          var ct = byId('cmToast');
          if (ct && ct.parentNode === document.body) document.body.insertBefore(els.cmDrawer, ct);
          else document.body.appendChild(els.cmDrawer);
        }
      }catch(e){}
    }
    if (els.lb) els.lb.classList.remove('bm-w6-card');
  }

  function syncMode(force){
    if (!built && !buildChrome()) return;
    var want = detectMode();
    if (want === 'off'){
      if (active) deactivate();
      mode = 'off';
      return;
    }
    if (!active || mode !== want){
      if (active) deactivate();
      activate(want);
    }
    /* 确保关键节点没有被旧逻辑挪走（幂等修复） */
    if (active){
      if (els.cover && els.ctlBody && els.cover.parentNode !== els.ctlBody) els.ctlBody.appendChild(els.cover);
      if (els.meta && els.ctlBody && els.meta.parentNode !== els.ctlBody) els.ctlBody.appendChild(els.meta);
      if (els.sq && els.queBody && els.sq.parentNode !== els.queBody){ var _ch6 = byId('bmW6CmHost'); els.queBody.insertBefore(els.sq, (_ch6 && _ch6.parentNode === els.queBody) ? _ch6 : null); }
      if (force || true) applyLayout();
    }
  }
  function scheduleSync(delay){
    if (syncTimer) return;
    syncTimer = setTimeout(function(){
      syncTimer = 0;
      try{ syncMode(false); }catch(e){}
    }, delay || 30);
  }
  function onResize(){
    if (resizeTimer) clearTimeout(resizeTimer);
    resizeTimer = setTimeout(function(){
      resizeTimer = 0;
      if (drag) return;
      try{ syncMode(false); }catch(e){}
    }, 90);
  }

  /* ---------------- 拖拽：卡片头重排 / splitter 列宽 / 右下高度手柄 ---------------- */
  function pxRect(el){
    var r = el.getBoundingClientRect();
    return { x: r.left, y: r.top, w: r.width, h: r.height, right: r.right, bottom: r.bottom };
  }
  function bindDragSession(target, e, onMove, onEnd){
    var pid = e.pointerId;
    var moved = false;
    function move(ev){
      if (ev.pointerId !== pid) return;
      moved = true;
      ev.preventDefault();
      try{ onMove(ev); }catch(err){}
    }
    function up(ev){
      if (ev && ev.pointerId !== pid) return;
      try{ onEnd(ev, moved); }catch(err){}
      cleanup();
    }
    function cancel(ev){ up(ev); }
    function cleanup(){
      try{ target.removeEventListener('pointermove', move); }catch(e1){}
      try{ target.removeEventListener('pointerup', up); }catch(e2){}
      try{ target.removeEventListener('pointercancel', cancel); }catch(e3){}
      try{ if (target.releasePointerCapture) target.releasePointerCapture(pid); }catch(e4){}
      document.body.classList.remove('bm-w6-dragging-any');
      drag = null;
    }
    try{ target.setPointerCapture(pid); }catch(e5){}
    target.addEventListener('pointermove', move);
    target.addEventListener('pointerup', up);
    target.addEventListener('pointercancel', cancel);
    document.body.classList.add('bm-w6-dragging-any');
  }

  function startCardDrag(e, grip){
    if (!active || drag) return;
    var srcId = grip.getAttribute('data-w6-grip');
    var srcEl = elForCard(srcId);
    if (!srcEl) return;
    var rects = {};
    CARDS.forEach(function(id){ var el = elForCard(id); if (el) rects[id] = pxRect(el); });
    var lastTarget = null;
    drag = { type: 'card', src: srcId };
    srcEl.classList.add('bm-w6-dragging');
    function setTarget(tid){
      if (tid === lastTarget) return;
      if (lastTarget){
        var old = elForCard(lastTarget);
        if (old) old.classList.remove('bm-w6-drop');
      }
      lastTarget = tid;
      if (tid && tid !== srcId){
        var el = elForCard(tid);
        if (el) el.classList.add('bm-w6-drop');
      }
    }
    bindDragSession(grip, e, function(ev){
      var x = ev.clientX, y = ev.clientY, best = null, bestD = 1e18;
      CARDS.forEach(function(id){
        var r = rects[id]; if (!r) return;
        var dx = x < r.x ? r.x - x : (x > r.right ? x - r.right : 0);
        var dy = y < r.y ? r.y - y : (y > r.bottom ? y - r.bottom : 0);
        var d = dx * dx + dy * dy;
        if (d < bestD){ bestD = d; best = id; }
      });
      setTarget(best);
    }, function(ev, moved){
      var tid = lastTarget;
      if (lastTarget){
        var old = elForCard(lastTarget);
        if (old) old.classList.remove('bm-w6-drop');
      }
      srcEl.classList.remove('bm-w6-dragging');
      if (tid && tid !== srcId){
        var key = modeKey();
        var oldOrder = state[key].order.slice();
        var tIdx = oldOrder.indexOf(tid);
        var next = oldOrder.filter(function(id){ return id !== srcId; });
        next.splice(Math.max(0, Math.min(tIdx, next.length)), 0, srcId);
        var ok = validOrder(next);
        if (ok){
          state[key].order = ok;
          saveState();
          applyLayout();
        }
      }
    });
  }

  function startSplitDrag(e, split){
    if (!active || drag || mode !== 'landscape') return;
    var idx = Number(split.getAttribute('data-w6-split')) || 1;
    var total = Math.max(0, els.card.clientWidth || Math.round(els.card.getBoundingClientRect().width));
    var startX = e.clientX;
    var m0 = landscapeMetrics();
    var startW1 = m0.w1, startW3 = m0.w3;
    var maxSide = Math.max(MIN_SIDE, total - 2 * GAP - MIN_MID - MIN_SIDE);
    var curW1 = startW1, curW3 = startW3;
    drag = { type: 'split', idx: idx };
    split.classList.add('bm-w6-drag');
    bindDragSession(split, e, function(ev){
      var dx = ev.clientX - startX;
      if (idx === 1){
        var hi = Math.max(MIN_SIDE, total - 2 * GAP - MIN_MID - curW3);
        curW1 = clamp(startW1 + dx, MIN_SIDE, hi);
        setVar(els.card, '--w6-w1', Math.round(curW1) + 'px');
      } else {
        var hi2 = Math.max(MIN_SIDE, total - 2 * GAP - MIN_MID - curW1);
        curW3 = clamp(startW3 - dx, MIN_SIDE, hi2);
        setVar(els.card, '--w6-w3', Math.round(curW3) + 'px');
      }
    }, function(ev, moved){
      split.classList.remove('bm-w6-drag');
      if (!moved) return;
      state.land.w1 = Math.round(curW1);
      state.land.w3 = Math.round(curW3);
      saveState();
      applyLayout();
    });
  }

  function startHeightDrag(e, handle){
    if (!active || drag) return;
    var id = handle.getAttribute('data-w6-rs');
    var cardEl = elForCard(id);
    if (!cardEl) return;
    var startY = e.clientY;
    var wsH = Math.max(200, Math.round(els.card.clientHeight || els.card.getBoundingClientRect().height));
    var startH = Math.max(60, Math.round(cardEl.getBoundingClientRect().height));
    var availH = Math.max(180, wsH - 2 * PORT_MINGAP);
    var minH = (mode === 'landscape') ? LAND_MIN_H : PORT_MIN_H[id];
    var maxH = (mode === 'landscape') ? wsH : Math.max(minH, wsH);
    var curH = startH;
    drag = { type: 'height', id: id };
    cardEl.classList.add('bm-w6-dragging');
    bindDragSession(handle, e, function(ev){
      var dy = ev.clientY - startY;
      curH = clamp(startH + dy, minH, maxH);
      setVar(els.card, '--w6-h-' + id, Math.round(curH) + 'px');
    }, function(ev, moved){
      cardEl.classList.remove('bm-w6-dragging');
      if (!moved) return;
      var key = modeKey();
      if (mode === 'landscape'){
        var r = curH / wsH;
        state.land.h[id] = (r >= 0.985) ? 1 : Math.round(clamp(r, 0.3, 1) * 1000) / 1000;
      } else {
        var rr = curH / availH;
        state.port.h[id] = Math.round(clamp(rr, 0.15, 0.85) * 1000) / 1000;
      }
      saveState();
      applyLayout();
    });
  }

  function resetWidths(){
    state.land.w1 = DEF.land.w1;
    state.land.w3 = DEF.land.w3;
    saveState();
    applyLayout();
  }
  function resetCardHeight(id){
    if (mode === 'landscape') state.land.h[id] = 1;
    else state.port.h[id] = DEF.port.h[id];
    saveState();
    applyLayout();
  }
  function resetLayout(){
    var tab = state.tab;
    state = clone(DEF);
    if (active && state.tab === 'comments'){ /* DEF.tab 为 queue，下面切回 */ }
    updateTabUi();
    if (active && tab === 'comments') closeCommentsImpl();
    saveState();
    if (active) applyLayout();
    updateTabUi();
  }

  function findGripOwner(node){
    var g = node && node.closest ? node.closest('.bm-w6-grip') : null;
    return g;
  }

  var lastDown = null;   // 自行识别双击（避免 pointerdown preventDefault 抑制原生 dblclick）

  function bindEvents(){
    if (docBound) return;
    docBound = true;
    var card = els.card;
    card.addEventListener('pointerdown', function(e){
      if (!active || !e || (e.pointerType === 'mouse' && e.button !== 0)) return;
      var t = e.target;
      if (!t || !t.closest) return;
      var grip = t.closest('.bm-w6-grip');
      if (grip){ e.preventDefault(); e.stopPropagation(); startCardDrag(e, grip); return; }
      var rs = t.closest('.bm-w6-rs');
      var sp = t.closest('.bm-w6-split');
      if (!rs && !sp) return;
      e.preventDefault(); e.stopPropagation();
      /* 双击：splitter 恢复默认列宽；高度手柄恢复该卡默认高度 */
      var dblKey = rs ? ('rs:' + rs.getAttribute('data-w6-rs')) : ('sp:' + sp.getAttribute('data-w6-split'));
      var now = Date.now();
      if (lastDown && lastDown.key === dblKey && (now - lastDown.t) <= 420){
        lastDown = null;
        if (rs) resetCardHeight(rs.getAttribute('data-w6-rs'));
        else resetWidths();
        return;
      }
      lastDown = { key: dblKey, t: now };
      if (rs) startHeightDrag(e, rs);
      else startSplitDrag(e, sp);
    }, true);
    card.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      var actBtn = t.closest('[data-w6-act]');
      if (actBtn){
        e.preventDefault(); e.stopPropagation();
        var act = actBtn.getAttribute('data-w6-act');
        if (act === 'reset') resetLayout();
        else if (act === 'fold'){
          var b = byId('btnLyricHide');
          if (b){ try{ b.click(); }catch(err){} }
        }
        return;
      }
      var tabBtn = t.closest('.bm-w6-tab');
      if (tabBtn){
        e.preventDefault(); e.stopPropagation();
        setTab(tabBtn.getAttribute('data-w6-tab'), true);
        return;
      }
    }, true);
    card.addEventListener('dblclick', function(e){
      if (!active) return;
      var t = e.target;
      if (!t || !t.closest) return;
      var sp = t.closest('.bm-w6-split');
      if (sp){ e.preventDefault(); e.stopPropagation(); resetWidths(); return; }
      var rs = t.closest('.bm-w6-rs');
      if (rs){ e.preventDefault(); e.stopPropagation(); resetCardHeight(rs.getAttribute('data-w6-rs')); return; }
    }, true);
  }

  /* ---------------- 轻量巡检 + 观察者（无常驻 rAF） ---------------- */
  function patrol(){
    try{
      if (drag) return;
      if (!built && !buildChrome()) return;
      if (!els.card || !els.card.isConnected){ built = false; els = {}; if (!buildChrome()) return; }
      syncMode(false);
    }catch(e){}
  }
  function startObservers(){
    try{
      if (typeof ResizeObserver !== 'undefined' && els.stage && !ro){
        ro = new ResizeObserver(function(){ onResize(); });
        ro.observe(els.stage);
      }
    }catch(e){}
    try{
      if (typeof MutationObserver !== 'undefined' && els.card && !moCard){
        moCard = new MutationObserver(function(){ scheduleSync(20); });
        moCard.observe(els.card, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){}
    try{
      if (typeof MutationObserver !== 'undefined' && document.body && !moBody){
        moBody = new MutationObserver(function(){
          if (busy) return;
          if (!active) return;
          try{
            var open = document.body.classList.contains('cm-open');
            if (open && state.tab !== 'comments'){
              state.tab = 'comments'; updateTabUi(); saveState();
              if (els.cmDrawer && els.cmHost && els.cmDrawer.parentNode !== els.cmHost) els.cmHost.appendChild(els.cmDrawer);
            } else if (!open && state.tab === 'comments'){
              state.tab = 'queue'; updateTabUi(); saveState();
            }
            if (document.body.classList.contains('screensaver-mode')) scheduleSync(0);
          }catch(e){}
        });
        moBody.observe(document.body, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){}
  }

  function boot(){
    if (!buildChrome()){
      setTimeout(boot, 300);
      return;
    }
    startObservers();
    window.addEventListener('resize', onResize);
    window.addEventListener('orientationchange', function(){ setTimeout(onResize, 120); });
    syncMode(true);
    if (!patrolTimer) patrolTimer = setInterval(patrol, 750);
    window.__bmW6Ws.ready = true;
    try{ window.__bmW6Ws.apply(); }catch(e){}
  }

  /* ---------------- 对外测试/重置接口 ---------------- */
  window.__bmW6Ws = {
    ready: false,
    version: '1.0',
    key: LS_KEY,
    getState: function(){ return clone(state); },
    getLayout: function(){
      function r(id){
        var el = elForCard(id);
        if (!el) return null;
        var b = el.getBoundingClientRect();
        return { x: Math.round(b.left), y: Math.round(b.top), w: Math.round(b.width), h: Math.round(b.height), right: Math.round(b.right), bottom: Math.round(b.bottom) };
      }
      return {
        mode: mode, active: active,
        order: state[modeKey()].order.slice(),
        w1: els.card ? els.card.style.getPropertyValue('--w6-w1') : '',
        w3: els.card ? els.card.style.getPropertyValue('--w6-w3') : '',
        ctl: r('ctl'), lyr: r('lyr'), que: r('que'),
        tab: state.tab,
        commentsOpen: document.body.classList.contains('cm-open')
      };
    },
    reset: resetLayout,
    resetWidths: resetWidths,
    apply: function(){ syncMode(true); },
    setTab: function(t){ setTab(t, true); },
    _sync: function(){ try{ syncMode(true); }catch(e){} }
  };

  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
