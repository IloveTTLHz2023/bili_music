

(function(){
  'use strict';
  if (window.__bm64Pager) return;

  var VER = 'w64-1';
  var LS_KEY = 'bm_w64_pager_v1';
  var S = {
    version: VER, bound: false, engaged: false, ready: false, cur: 'queue', effMode: '', mode: 'merged',
    slides: 0, switches: 0, modeSwitches: 0, errors: [], prevCmlay: null, cmlaySaved: false,
    poll: 0, mo: null, moCard: null, ro: null, roT: 0, bootTries: 0, lastQ: '', lastC: '',
    touchX: 0, touchY: 0, touchOn: false, splitSide: '', splitSig: '', syncing: false
  };

  function err(tag, e){
    try{ S.errors.push(tag + ':' + String((e && e.message) || e).slice(0, 120)); if (S.errors.length > 24) S.errors.shift(); }catch(e2){}
  }
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function cardEl(){ try{ return document.querySelector('#stage > .now-card'); }catch(e){ return null; } }
  function wsOn(){ var c = cardEl(); return !!(c && c.classList && c.classList.contains('bm-w6-ws')); }
  function queEl(){ return $('bmW6Que'); }
  function bodyEl(){ var q = queEl(); return q ? q.querySelector('.bm-w6-body') : null; }
  function sqEl(){ return $('pmStageQueue'); }
  function hostEl(){ return $('bmW6CmHost'); }
  function headEl(){ var q = queEl(); if (!q) return null; return $('bmW9QueHead') || q.querySelector('.bm-w6-head'); }
  function cmOpenNow(){ try{ return !!(document.body && document.body.classList.contains('cm-open')); }catch(e){ return false; } }
  function setAttr(el, a, v){ if (el && el.getAttribute(a) !== v){ try{ el.setAttribute(a, v); }catch(e){} } }
  function delAttr(el, a){ if (el && el.hasAttribute(a)){ try{ el.removeAttribute(a); }catch(e){} } }
  function setCls(el, c, on){ if (el && el.classList && el.classList.contains(c) !== !!on){ try{ el.classList.toggle(c, !!on); }catch(e){} } }
  function setVar(el, p, v){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(p) !== v) el.style.setProperty(p, v); }catch(e){} }
  function delVar(el, p){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(p) !== '') el.style.removeProperty(p); }catch(e){} }
  function toastMsg(msg, ms){
    try{
      if (typeof window.toast === 'function'){ window.toast(msg, ms || 1700); return; }
      if (typeof window.fbToast === 'function'){ window.fbToast(msg, ms || 1700); return; }
    }catch(e){}
  }

  /* ---------------- 模式读写（持久化：默认合并一块） ---------------- */
  function loadMode(){
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (raw){
        var j = JSON.parse(raw);
        if (j && j.mode === 'split') return 'split';
      }
    }catch(e){}
    return 'merged';
  }
  function saveMode(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ v: 1, mode: S.mode, ts: Date.now() })); }catch(e){}
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  }
  S.mode = loadMode();

  /* 当前是否处于「歌曲列表 + 评论同框」工作区（首页三卡工作区 + 队列/评论两块都在） */
  function active(){
    try{
      if (!wsOn()) return false;
      var q = queEl(); if (!q || !q.classList.contains('bm64-on')) return false;
      var b = bodyEl(), sq = sqEl(), host = hostEl();
      if (!b || !sq || !host) return false;
      if (sq.parentNode !== b) return false;
      return host.parentNode === b || !!(host.parentNode && host.parentNode.id === 'bm64SplitWrap');
    }catch(e){ return false; }
  }
  window.__bm64Active = active;
  /* 兼容 W63 的运行时查询入口（W26 cmSyncNow / W14 守卫仍按此名判断；行为由本层接管） */
  window.__bm63TabsActive = active;

  function visibleSiblings(q){
    var card = cardEl(); if (!card) return [];
    var ids = ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'], out = [];
    for (var i = 0; i < ids.length; i++){
      var el = $(ids[i]);
      if (!el || el === q || el.parentNode !== card) continue;
      var cl = el.classList;
      if (cl && (cl.contains('c9-off') || cl.contains('w22-off') || cl.contains('w18-mon-hide') || cl.contains('hidden') || cl.contains('pm-lc-host'))) continue;
      var cs = null; try{ cs = getComputedStyle(el); }catch(e){ continue; }
      if (!cs || cs.display === 'none' || cs.visibility === 'hidden') continue;
      var r = el.getBoundingClientRect();
      if (!(r.width > 60 && r.height > 60)) continue;
      out.push({ el: el, r: r });
    }
    return out;
  }
  /* 找歌单方块左/右相邻的可见方块（横向紧邻，垂直重叠≥60%；竖排/堆叠不算） */
  function findNeighbor(q){
    if (!q) return null;
    var qr = q.getBoundingClientRect();
    if (!(qr.width > 60 && qr.height > 60)) return null;
    var sibs = visibleSiblings(q), left = null, right = null;
    for (var i = 0; i < sibs.length; i++){
      var s = sibs[i], r = s.r;
      var vOverlap = Math.min(r.bottom, qr.bottom) - Math.max(r.top, qr.top);
      if (vOverlap < Math.min(r.height, qr.height) * 0.6) continue;
      if (r.right <= qr.left + 4 && (qr.left - r.right) <= 40){
        if (!left || r.right > left.r.right) left = s;
      } else if (r.left >= qr.right - 4 && (r.left - qr.right) <= 40){
        if (!right || r.left < right.r.left) right = s;
      }
    }
    return left || right || null;
  }
  /* 生效模式：分体需要横向相邻方块；窄屏/竖排/只剩一个方块 → 自动退回合并一块 */
  function effMode(){
    if (S.mode !== 'split') return 'merged';
    var card = cardEl(), q = queEl();
    if (!card || !q || !q.classList.contains('bm64-on')) return 'merged';
    if (card.classList.contains('bm-w6-port')) return 'merged';
    if (card.getAttribute('data-bm-board') === 'stack') return 'merged';
    if (!findNeighbor(q)) return 'merged';
    return 'split';
  }
  function splitSupported(){ return effMode() === 'split'; }
  /* 生效模式（只读）：未接管工作区时一律视为合并一块（供 W22/W26 等外部判断，不暴露偏好值） */
  window.__bm64Mode = function(){ try{ return (S.engaged && active()) ? (S.effMode || effMode()) : 'merged'; }catch(e){ return 'merged'; } };
  window.__bm64Pref = function(){ return S.mode; };

  /* ---------------- 评论组件停靠（单例 #cmDrawer 永远挂在 #bmW6CmHost 内，不再 fixed 抽屉） ---------------- */
  function ensureDrawer(){
    var dr = $('cmDrawer'), host = hostEl();
    if (dr && host && dr.parentNode !== host){
      try{ host.appendChild(dr); dr.setAttribute('data-bm-w6-dock', '1'); }catch(e){ err('dock', e); }
    }
  }

  /* W14 歌词/评论版式（并排/独占/歌词收起后展开）在合并同框下停用，避免整页重排 */
  function applyCmlayOff(){
    try{
      var b = document.body; if (!b) return;
      var cur = b.getAttribute('data-bm14-cmlay');
      if (!S.cmlaySaved){ S.prevCmlay = cur; S.cmlaySaved = true; }
      if (cur !== 'off') b.setAttribute('data-bm14-cmlay', 'off');
    }catch(e){ err('cmlayOff', e); }
  }
  function restoreCmlay(){
    try{
      if (S.cmlaySaved && document.body){
        if (S.prevCmlay == null) document.body.removeAttribute('data-bm14-cmlay');
        else document.body.setAttribute('data-bm14-cmlay', S.prevCmlay);
      }
      S.cmlaySaved = false;
    }catch(e){ err('cmlayRestore', e); }
  }

  /* 彻底移除旧独立评论板块外壳（W22 #bmW22CmWrap）：把评论宿主搬回歌单体，再删外壳 */
  function removeBoardComments(){
    try{
      var wrap = $('bmW22CmWrap');
      if (wrap && wrap.parentNode){
        var host = hostEl(), qb = bodyEl();
        if (host && host.parentNode === wrap && qb) qb.appendChild(host);
        wrap.parentNode.removeChild(wrap);
      }
      try{ if (window.__bmBoard && window.__bmBoard.state){
        var st = window.__bmBoard.state('land');
        if (st && st.order && st.order.indexOf('comments') >= 0 && window.__bmBoard.setPanel){
          window.__bmBoard.setPanel('comments', false);
        }
      } }catch(e1){}
      try{ if (document.body && document.body.classList.contains('bm26-cm-docked-col')) document.body.classList.remove('bm26-cm-docked-col'); }catch(e2){}
    }catch(e){ err('rmBoardCm', e); }
  }

  /* ---------------- 统一卡片头：页签（滑动指示块）+ 同框方式按钮 + 刷新 + 关闭 ---------------- */
  function buildHead(head){
    if (!head) return false;
    var q = queEl();
    /* 旧「队列 / 评论」上下标签（W6 .bm-w6-tabs / W9 .c9-tabs）彻底移除 */
    try{
      var olds = head.querySelectorAll('.c9-tabs, .bm-w6-tabs, .c9-cardtitle');
      for (var i = 0; i < olds.length; i++){ if (olds[i].parentNode) olds[i].parentNode.removeChild(olds[i]); }
      if (q){ var o2 = q.querySelectorAll('.bm-w6-tabs'); for (var j = 0; j < o2.length; j++){ if (o2[j].parentNode) o2[j].parentNode.removeChild(o2[j]); } }
    }catch(e0){}
    var seg = $('bm64Seg');
    if (!seg){
      seg = document.createElement('span');
      seg.id = 'bm64Seg';
      seg.className = 'bm64-seg';
      seg.setAttribute('role', 'tablist');
      seg.setAttribute('aria-label', '歌曲列表与评论同框切换');
      seg.innerHTML = '<i class="bm64-seg-thumb" id="bm64SegThumb" aria-hidden="true"></i>'
        + '<button type="button" class="bm64-seg-btn on" data-bm64-tab="queue" role="tab" aria-selected="true" title="歌曲列表：当前播放队列（同一方块第 1 页）">歌曲列表<b class="bm64-n" id="bm64QN"></b></button>'
        + '<button type="button" class="bm64-seg-btn" data-bm64-tab="comments" role="tab" aria-selected="false" title="评论：B 站评论区（同一方块第 2 页，横向滑入）">评论<b class="bm64-n" id="bm64CN"></b></button>';
    }
    var grip = head.querySelector('.c9-grip');
    if (seg.parentNode !== head){
      if (grip && grip.parentNode === head && grip.nextSibling) head.insertBefore(seg, grip.nextSibling);
      else head.insertBefore(seg, head.firstChild);
    }
    var mb = $('bm64ModeBtn');
    if (!mb){
      mb = document.createElement('button');
      mb.type = 'button';
      mb.id = 'bm64ModeBtn';
      mb.className = 'bm64-mode-btn';
      mb.setAttribute('data-bm64-mode', S.mode);
      mb.innerHTML = '<span class="bm64-mode-ic" aria-hidden="true">\u21c4</span><span class="bm64-mode-t">' + (S.mode === 'split' ? '分体' : '合并') + '</span>';
    }
    if (mb.parentNode !== head) head.insertBefore(mb, seg.nextSibling || null);
    else if (mb.previousSibling !== seg) head.insertBefore(mb, seg.nextSibling || null);
    var x = $('bm64Close');
    if (!x){
      x = document.createElement('span');
      x.id = 'bm64Close';
      x.className = 'bm64-x';
      x.setAttribute('role', 'button');
      x.setAttribute('tabindex', '0');
      x.setAttribute('aria-label', '收起评论，回到歌曲列表');
      x.title = '收起评论，回到歌曲列表';
      x.textContent = '\u00d7';
    }
    var rf = $('cmRefresh');
    if (rf){
      if (rf.parentNode !== head) head.appendChild(rf);
      if (x.parentNode !== head) head.appendChild(x);
      if (rf.nextSibling !== x) head.insertBefore(rf, x);
    } else if (x.parentNode !== head){
      head.appendChild(x);
    }
    return true;
  }
  function restoreRefresh(){
    var rf = $('cmRefresh'), dr = $('cmDrawer');
    if (!rf || !dr) return;
    var ch = dr.querySelector('.cm-head');
    if (!ch || rf.parentNode === ch) return;
    try{
      var pin = $('cmPinBtn');
      if (pin && pin.parentNode === ch) ch.insertBefore(rf, pin);
      else ch.appendChild(rf);
    }catch(e){ err('restoreRefresh', e); }
  }

  /* ---------------- 分体覆盖层几何：覆盖层完全盖住相邻方块，评论块=歌单尺寸从歌单侧滑入 ---------------- */
  function ensureSplitWrap(card){
    var wrap = $('bm64SplitWrap');
    if (!wrap){
      wrap = document.createElement('div');
      wrap.id = 'bm64SplitWrap';
      wrap.className = 'bm64-split-wrap';
      wrap.setAttribute('aria-hidden', 'true');
    }
    if (card && wrap.parentNode !== card) card.appendChild(wrap);
    return wrap;
  }
  function measureSplit(){
    var card = cardEl(), q = queEl(), wrap = $('bm64SplitWrap'), host = hostEl();
    if (!card || !q || !wrap || !host) return false;
    if (host.parentNode !== wrap) return false;
    var nb = findNeighbor(q);
    if (!nb) return false;
    var cr = card.getBoundingClientRect(), qr = q.getBoundingClientRect(), nr = nb.r;
    /* 兼容「整体界面缩放」（body.style.zoom）：rect 是缩放后的视口像素，CSS left/width 是布局像素 */
    var scale = 1;
    try{
      var ow = card.offsetWidth || 0;
      if (ow > 0 && cr.width > 0){ var sc = cr.width / ow; if (isFinite(sc) && sc > 0.3 && sc < 3 && Math.abs(sc - 1) > 0.01) scale = sc; }
    }catch(e0){}
    var inv = function(v){ return v / scale; };
    var ox = cr.left + (card.clientLeft || 0) * scale, oy = cr.top + (card.clientTop || 0) * scale;
    var wl = Math.round(inv(nr.left - ox)), wt = Math.round(inv(nr.top - oy));
    var ww = Math.round(inv(nr.width)), wh = Math.round(inv(nr.height));
    var cw = Math.round(inv(qr.width)), ch = Math.round(inv(qr.height));
    if (ww < 40 || wh < 40 || cw < 40 || ch < 40) return false;
    var isLeft = (nr.right <= qr.left + 4 * scale);
    var cl = isLeft ? Math.max(0, ww - cw) : 0;
    var ct = Math.round(inv(qr.top - nr.top));
    if (ct < 0) ct = 0;
    if (ct + ch > wh) ct = Math.max(0, wh - ch);
    if (ch > wh) ch = wh;
    /* 隐藏位置：评论块完全滑出覆盖层靠歌单一侧（被覆盖层 overflow:hidden 裁掉） */
    var dx = isLeft ? (ww - cl) : -(cl + cw);
    setVar(wrap, '--bm64-wx', wl + 'px');
    setVar(wrap, '--bm64-wy', wt + 'px');
    setVar(wrap, '--bm64-ww', ww + 'px');
    setVar(wrap, '--bm64-wh', wh + 'px');
    setVar(host, '--bm64-cw', cw + 'px');
    setVar(host, '--bm64-ch', ch + 'px');
    setVar(host, '--bm64-cl', cl + 'px');
    setVar(host, '--bm64-ct', ct + 'px');
    setVar(host, '--bm64-dx', dx + 'px');
    S.splitSide = isLeft ? 'left' : 'right';
    S.splitSig = [wl, wt, ww, wh, cw, ch, cl, ct, dx].join(',');
    setAttr(wrap, 'data-bm64-side', S.splitSide);
    return true;
  }
  function clearSplitVars(host){
    if (!host) return;
    ['--bm64-cw', '--bm64-ch', '--bm64-cl', '--bm64-ct', '--bm64-dx'].forEach(function(p){ delVar(host, p); });
  }

  /* 模式 DOM：合并 → 评论页在 .bm-w6-body 内并排；分体 → 评论宿主搬进覆盖层（盖住相邻方块） */
  function applyModeDom(eff){
    var q = queEl(), card = cardEl(), b = bodyEl(), host = hostEl(), sq = sqEl();
    if (!q || !card || !b || !host || !sq) return;
    setCls(q, 'bm64-mode-merged', eff === 'merged');
    setCls(q, 'bm64-mode-split', eff === 'split');
    setAttr(q, 'data-bm64-mode', eff);
    if (eff === 'split'){
      var wrap = ensureSplitWrap(card);
      if (host.parentNode !== wrap){
        setCls(wrap, 'bm64-ready', false);
        wrap.appendChild(host);
      }
      setCls(host, 'bm64-split-host', true);
      measureSplit();
    } else {
      if (host.parentNode !== b || host.previousElementSibling !== sq){
        if (sq.parentNode === b) b.insertBefore(host, sq.nextSibling);
        else b.appendChild(host);
      }
      setCls(host, 'bm64-split-host', false);
      clearSplitVars(host);
      var w = $('bm64SplitWrap');
      if (w && w.parentNode) w.parentNode.removeChild(w);
      S.splitSide = ''; S.splitSig = '';
    }
  }

  /* ---------------- 视觉/文案统一刷新（全部幂等，稳态零 DOM 写） ---------------- */
  function updateCounts(){
    var qn = '', cn = '';
    try{
      var M = window.__bmMain;
      if (M && Array.isArray(M.queue)) qn = String(M.queue.length);
      else {
        var qt = String(($('psqTitle') || {}).textContent || '');
        var mq = qt.match(/[（(]\s*(\d+)\s*首/);
        if (mq) qn = mq[1];
      }
    }catch(e){}
    try{
      var ct = String(($('cmCount') || {}).textContent || '');
      var mc = ct.match(/(\d[\d,]*)/);
      if (mc) cn = mc[1].replace(/,/g, '');
    }catch(e){}
    var qe = $('bm64QN'); if (qe && qe.textContent !== qn) qe.textContent = qn;
    var ce = $('bm64CN'); if (ce && ce.textContent !== cn) ce.textContent = cn;
    S.lastQ = qn; S.lastC = cn;
  }
  function paint(){
    var q = queEl(); if (!q) return;
    var wantCm = cmOpenNow();
    var eff = S.effMode || effMode();
    var seg = $('bm64Seg');
    if (seg){
      var onTab = wantCm ? 'comments' : 'queue';
      var btns = seg.querySelectorAll('.bm64-seg-btn');
      for (var i = 0; i < btns.length; i++){
        var t = btns[i], on = t.getAttribute('data-bm64-tab') === onTab;
        setCls(t, 'on', on);
        setAttr(t, 'aria-selected', on ? 'true' : 'false');
      }
      setCls(seg, 'bm64-seg-cm', wantCm);
    }
    var mb = $('bm64ModeBtn');
    if (mb){
      setAttr(mb, 'data-bm64-mode', S.mode);
      var lbl = mb.querySelector('.bm64-mode-t');
      var txt = (S.mode === 'split') ? '分体' : '合并';
      if (lbl && lbl.textContent !== txt) lbl.textContent = txt;
      var tip = (S.mode === 'split')
        ? (eff === 'split' ? '同框方式：分体覆盖（评论块滑入盖住旁边方块；点一下切回合并一块）' : '同框方式：分体（当前窄屏/竖排/只剩一个方块，已自动按合并一块滑动；点一下切回合并）')
        : '同框方式：合并一块（点一下切为分体覆盖）';
      if (mb.title !== tip) mb.title = tip;
      setAttr(mb, 'aria-label', tip);
    }
    updateCounts();
    setCls(q, 'bm64-has-cm', wantCm);
    setCls(q, 'bm64-page-cm', eff === 'merged' && wantCm);
    setCls(q, 'bm64-split-open', eff === 'split' && wantCm);
    setAttr(q, 'data-bm64-page', wantCm ? 'comments' : 'queue');
    setAttr(q, 'data-bm64-side', eff === 'split' ? (S.splitSide || '') : '');
    var w = $('bm64SplitWrap');
    if (w) setCls(w, 'bm64-split-open', eff === 'split' && wantCm);
    var sq = sqEl(), host = hostEl();
    var sqInert = (eff === 'merged' && wantCm);
    try{ if (sq && sq.inert !== sqInert) sq.inert = sqInert; }catch(e){}
    try{ if (host && host.inert !== !wantCm) host.inert = !wantCm; }catch(e){}
    if (sq){ if (sqInert) setAttr(sq, 'aria-hidden', 'true'); else delAttr(sq, 'aria-hidden'); }
    if (host){ if (!wantCm) setAttr(host, 'aria-hidden', 'true'); else delAttr(host, 'aria-hidden'); }
    var btn = $('btnComments');
    if (btn){
      var bt = wantCm ? '评论（点击收起，回到歌曲列表）' : '评论（点击在同一方块查看评论区）';
      if (btn.title !== bt) btn.title = bt;
    }
  }

  function syncReady(on){
    var q = queEl(); if (!q) return;
    setCls(q, 'bm64-ready', !!on);
    var w = $('bm64SplitWrap');
    if (w) setCls(w, 'bm64-ready', !!on);
    S.ready = !!on;
  }

  function syncAll(force){
    if (!document.body) return;
    var q = queEl(); if (!q) return;
    if (S.syncing) return;
    S.syncing = true;
    try{
      var wantCm = cmOpenNow();
      if (wantCm){
        try{ if (window.cmIsPinned && !window.cmIsPinned() && typeof window.cmSetPinState === 'function') window.cmSetPinState(true); }catch(e0){}
      }
      var eff = effMode();
      if (eff !== S.effMode || force){
        var prevEff = S.effMode;
        S.effMode = eff;
        applyModeDom(eff);
        if (prevEff && prevEff !== eff && S.ready) S.modeSwitches++;
      } else if (eff === 'split'){
        measureSplit();
      }
      /* 记录翻页次数（类变化前判断） */
      var q2 = queEl();
      var hadPage = q2.classList.contains('bm64-page-cm') || q2.classList.contains('bm64-split-open');
      paint();
      var hasPage = q2.classList.contains('bm64-page-cm') || q2.classList.contains('bm64-split-open');
      if (hadPage !== hasPage && S.ready) S.slides++;
    }catch(e){ err('syncAll', e); }
    finally{ S.syncing = false; }
  }
  function syncVisual(){
    if (!active()) return;
    syncAll(false);
  }

  /* ---------------- 切换：歌单 ↔ 评论（合并模式整页横滑；分体模式评论块滑入覆盖相邻方块） ---------------- */
  function setTab(tab){
    tab = (tab === 'comments') ? 'comments' : 'queue';
    if (!active()) return false;
    S.switches++;
    if (tab === 'comments'){
      ensureDrawer();
      if (!cmOpenNow()){
        try{ if (typeof window.cmOpenDrawer === 'function') window.cmOpenDrawer(); }catch(e){ err('open', e); }
      }
      if (!cmOpenNow()) return false;   /* 没在播放歌曲：cmOpenDrawer 内部已提示，保持歌曲列表 */
      try{ if (typeof window.cmSetPinState === 'function') window.cmSetPinState(true); }catch(e){}
    } else {
      try{ if (typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer(); }catch(e){ err('close', e); }
    }
    syncAll(false);
    return true;
  }
  function toggle(){
    if (!active()) return false;
    return setTab(cmOpenNow() ? 'queue' : 'comments');
  }
  window.__bm64SetTab = function(tab){ try{ return setTab(tab); }catch(e){ return false; } };
  window.__bm63SetTab = window.__bm64SetTab;
  window.__bm64Toggle = function(){ try{ return toggle(); }catch(e){ return false; } };

  function setMode(m){
    m = (m === 'split') ? 'split' : 'merged';
    if (S.mode === m){ try{ syncAll(true); }catch(e){} return S.mode; }
    S.mode = m;
    saveMode();
    if (S.engaged && active()){
      var q = queEl();
      syncReady(false);
      S.effMode = '';
      syncAll(true);
      requestAnimationFrame(function(){
        requestAnimationFrame(function(){
          try{
            if (q && q.classList.contains('bm64-on')){ syncReady(true); syncAll(false); }
          }catch(e){}
        });
      });
    }
    return S.mode;
  }
  function toastMode(want){
    var eff = (S.engaged && active()) ? (S.effMode || effMode()) : (S.mode === 'split' && splitSupported() ? 'split' : 'merged');
    if (want === 'split' && eff !== 'split') toastMsg('当前窄屏/竖排/只剩一个方块：已自动按「合并一块」横向滑动', 2200);
    else if (want === 'split') toastMsg('同框方式：分体覆盖（评论块滑入盖住旁边方块）', 1700);
    else toastMsg('同框方式：合并一块（同一方块内左右滑动）', 1700);
  }
  function toggleMode(){
    var next = (S.mode === 'split') ? 'merged' : 'split';
    setMode(next);
    toastMode(next);
    return next;
  }
  window.__bm64SetMode = function(m){ try{ return setMode(m); }catch(e){ return S.mode; } };
  window.__bm64ToastMode = function(m){ try{ toastMode(m === 'split' ? 'split' : 'merged'); }catch(e){} };
  function syncPanelUi(){
    try{
      var cur = (S.engaged && active()) ? (S.effMode || effMode()) : S.mode;
      var btns = document.querySelectorAll('[data-bm64-mode]');
      for (var i = 0; i < btns.length; i++){
        var b = btns[i];
        if (b.id === 'bm64ModeBtn') continue;
        var on = b.getAttribute('data-bm64-mode') === cur;
        setCls(b, 'on', on);
        setAttr(b, 'aria-pressed', on ? 'true' : 'false');
      }
    }catch(e){}
  }
  window.__bm64SyncUi = syncPanelUi;

  /* ---------------- 接管 / 巡检 / 让位 ---------------- */
  function stripLegacy(q){
    try{
      /* 旧 W6/W9「队列 / 评论」硬切类与旧标签节点：模板已删，这里兜底清掉任何残留 */
      if (q.classList.contains('bm-w6-tab-comments')) q.classList.remove('bm-w6-tab-comments');
      var olds = q.querySelectorAll('.c9-tabs, .bm-w6-tabs');
      for (var i = 0; i < olds.length; i++){ if (olds[i].parentNode) olds[i].parentNode.removeChild(olds[i]); }
    }catch(e){}
  }

  function tick(){
    try{
      if (!document.body) return;
      var q = queEl();
      if (!wsOn() || !q){
        if (S.engaged || (q && q.classList.contains('bm64-on'))) teardown();
        return;
      }
      var b = bodyEl(), sq = sqEl(), host = hostEl();
      if (!b || !sq || !host){ if (S.engaged) teardown(); return; }
      if (!q.classList.contains('bm64-on')){
        q.classList.add('bm64-on');
        /* 每次进入工作区都从「歌曲列表」开始（默认第 1 页），不自动弹评论 */
        if (cmOpenNow()){ try{ if (typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer(); }catch(e){} }
      }
      stripLegacy(q);
      ensureDrawer();
      var head = headEl();
      if (head) buildHead(head);
      if (!S.engaged){
        if (cmOpenNow()){ try{ if (typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer(); }catch(e){} }
        S.engaged = true;
        S.cur = 'queue';
        S.effMode = '';
        syncReady(false);
        removeBoardComments();
        ensureDrawer();
        applyCmlayOff();
        syncAll(true);
        requestAnimationFrame(function(){
          requestAnimationFrame(function(){
            try{
              if (q.classList.contains('bm64-on')){ syncReady(true); syncAll(false); }
            }catch(e){}
          });
        });
      } else {
        if (!S.ready && q.classList.contains('bm64-ready')) S.ready = true;
        syncAll(false);
        applyCmlayOff();
        var pop = $('bmW22BoardPop');
        if (pop && pop.classList.contains('on')) syncPanelUi();
      }
    }catch(e){ err('tick', e); }
  }

  function teardown(){
    try{
      var q = queEl(), card = cardEl(), b = bodyEl(), sq = sqEl(), host = hostEl();
      var wrap = $('bm64SplitWrap');
      if (host && host.parentNode === wrap && b && sq){
        if (sq.parentNode === b) b.insertBefore(host, sq.nextSibling);
        else b.appendChild(host);
      }
      if (wrap && wrap.parentNode) wrap.parentNode.removeChild(wrap);
      if (host){
        setCls(host, 'bm64-split-host', false);
        clearSplitVars(host);
        try{ host.inert = false; }catch(e){}
        delAttr(host, 'aria-hidden');
      }
      if (sq){ try{ sq.inert = false; }catch(e){} delAttr(sq, 'aria-hidden'); }
      if (q){
        ['bm64-on', 'bm64-mode-merged', 'bm64-mode-split', 'bm64-page-cm', 'bm64-split-open', 'bm64-ready', 'bm64-has-cm'].forEach(function(c){ q.classList.remove(c); });
        delAttr(q, 'data-bm64-mode'); delAttr(q, 'data-bm64-page'); delAttr(q, 'data-bm64-side');
      }
      var seg = $('bm64Seg'); if (seg && seg.parentNode) seg.parentNode.removeChild(seg);
      var mb = $('bm64ModeBtn'); if (mb && mb.parentNode) mb.parentNode.removeChild(mb);
      var x = $('bm64Close'); if (x && x.parentNode) x.parentNode.removeChild(x);
      restoreRefresh();
      restoreCmlay();
      S.ready = false; S.engaged = false; S.effMode = ''; S.cur = 'queue'; S.splitSide = ''; S.splitSig = '';
    }catch(e){ err('teardown', e); }
  }

  /* ---------------- 事件绑定（捕获阶段统一收口，阻止旧悬停抽屉 / 旧独立列 / 旧标签路径） ---------------- */
  function bind(){
    if (S.bound) return;
    S.bound = true;

    document.addEventListener('click', function(e){
      try{
        if (!active()) return;
        var t = e.target; if (!t || !t.closest) return;
        var segBtn = t.closest('#bm64Seg .bm64-seg-btn');
        if (segBtn){
          e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          setTab(segBtn.getAttribute('data-bm64-tab'));
          return;
        }
        if (t.closest('#bm64Close')){
          e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          setTab('queue');
          return;
        }
        if (t.closest('#bm64ModeBtn')){
          e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          toggleMode();
          return;
        }
        var modeBtn = t.closest('button[data-bm64-mode]:not(#bm64ModeBtn)');
        if (modeBtn){
          e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          var want = modeBtn.getAttribute('data-bm64-mode') === 'split' ? 'split' : 'merged';
          setMode(want);
          toastMode(want);
          syncPanelUi();
          return;
        }
        if (t.closest('#btnComments')){
          e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          toggle();
        }
      }catch(err0){ err('click', err0); }
    }, true);

    document.addEventListener('keydown', function(e){
      try{
        if (!active() || !e) return;
        var t = e.target; if (!t || !t.closest) return;
        var act = (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar');
        var segBtn = t.closest('#bm64Seg .bm64-seg-btn');
        if (segBtn && act){
          e.preventDefault(); e.stopPropagation();
          setTab(segBtn.getAttribute('data-bm64-tab'));
          return;
        }
        if (t.closest('#bm64Close') && act){
          e.preventDefault(); e.stopPropagation();
          setTab('queue');
          return;
        }
        if (t.closest('#bm64ModeBtn') && act){
          e.preventDefault(); e.stopPropagation();
          toggleMode();
          return;
        }
        if (t.closest('#bm64Seg') && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')){
          e.preventDefault(); e.stopPropagation();
          setTab(e.key === 'ArrowLeft' ? 'queue' : 'comments');
          var nt = document.querySelector('#bm64Seg .bm64-seg-btn.on'); if (nt && nt.focus) nt.focus();
        }
      }catch(err1){ err('keydown', err1); }
    }, true);

    /* 底部「评论」按钮不再悬停展开/收起（旧 hover 抽屉彻底停用） */
    function blockHover(e){
      try{
        if (!active()) return;
        var t = e.target;
        if (t && t.id === 'btnComments'){
          if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          e.stopPropagation();
        }
      }catch(e0){}
    }
    window.addEventListener('mouseenter', blockHover, true);
    window.addEventListener('mouseleave', blockHover, true);

    /* 触摸左右滑动：在歌单/评论/分体覆盖层上左滑看评论、右滑回歌单（纵向滚动不拦截） */
    document.addEventListener('touchstart', function(e){
      try{
        if (!active() || !e.touches || e.touches.length !== 1){ S.touchOn = false; return; }
        var t = e.target;
        var zone = !!(t && t.closest && (t.closest('#bmW6Que .bm-w6-body') || t.closest('#bm64SplitWrap') || t.closest('#bmW9QueHead')));
        if (!zone){ S.touchOn = false; return; }
        S.touchOn = true; S.touchX = e.touches[0].clientX; S.touchY = e.touches[0].clientY;
      }catch(e1){ S.touchOn = false; }
    }, { passive: true });
    document.addEventListener('touchend', function(e){
      try{
        if (!S.touchOn || !active()){ S.touchOn = false; return; }
        S.touchOn = false;
        var ch = e.changedTouches && e.changedTouches[0]; if (!ch) return;
        var dx = ch.clientX - S.touchX, dy = ch.clientY - S.touchY;
        if (Math.abs(dx) < 46 || Math.abs(dx) < Math.abs(dy) * 1.6) return;
        if (dx < 0) setTab('comments'); else setTab('queue');
      }catch(e2){ err('swipe', e2); }
    }, { passive: true });

    /* body.cm-open 变化（底栏/其它模块/Esc/遮罩）→ 即时同步滑动/覆盖状态 */
    try{
      if (!S.mo && typeof MutationObserver !== 'undefined' && document.body){
        S.mo = new MutationObserver(function(){ try{ syncVisual(); }catch(e3){ err('mo', e3); } });
        S.mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e4){ err('moBind', e4); }
    /* 卡片布局变化（画板模板切换/竖排/全屏）→ 重新判定模式并重算覆盖层几何 */
    try{
      if (!S.moCard && typeof MutationObserver !== 'undefined'){
        var card = cardEl();
        if (card){
          S.moCard = new MutationObserver(function(){ scheduleSync(); });
          S.moCard.observe(card, { attributes: true, attributeFilter: ['class', 'data-bm-board', 'data-bm-orient'] });
        }
      }
    }catch(e5){ err('moCard', e5); }
    try{
      window.addEventListener('resize', function(){ scheduleSync(); });
      window.addEventListener('orientationchange', function(){ setTimeout(scheduleSync, 140); });
    }catch(e6){}
  }

  var syncT = 0;
  function scheduleSync(){
    if (syncT) return;
    syncT = setTimeout(function(){
      syncT = 0;
      try{ if (document.body && wsOn()) tick(); }catch(e){}
    }, 60);
  }
  function bindRO(){
    try{
      if (S.ro || typeof ResizeObserver === 'undefined') return;
      var card = cardEl(), q = queEl();
      if (!card || !q) return;
      S.ro = new ResizeObserver(function(){
        if (S.roT) return;
        S.roT = setTimeout(function(){ S.roT = 0; try{ if (active() && S.effMode === 'split') syncAll(false); }catch(e){} }, 50);
      });
      S.ro.observe(card); S.ro.observe(q);
    }catch(e){ err('ro', e); }
  }

  function boot(){
    try{
      if (!document.body){ if (S.bootTries++ < 80) setTimeout(boot, 100); return; }
      bind();
      tick();
      bindRO();
      if (!S.poll) S.poll = setInterval(function(){ try{ if (!document.hidden) tick(); }catch(e0){} }, 200);
    }catch(e){ err('boot', e); }
  }

  window.__bm64Pager = {
    version: VER,
    setTab: function(tab){ return setTab(tab); },
    toggle: function(){ return toggle(); },
    setMode: function(m){ return setMode(m); },
    toggleMode: function(){ return toggleMode(); },
    mode: function(){ return window.__bm64Mode(); },
    pref: function(){ return S.mode; },
    sync: function(){ try{ tick(); syncAll(true); }catch(e){} return true; },
    state: function(){
      return { version: VER, ready: S.ready, engaged: S.engaged, cur: S.cur, pref: S.mode, mode: S.effMode || effMode(),
               slides: S.slides, switches: S.switches, modeSwitches: S.modeSwitches, side: S.splitSide,
               active: active(), ws: wsOn(), errors: S.errors.slice(0) };
    },
    probe: function(){
      var q = queEl(), b = bodyEl(), sq = sqEl(), host = hostEl(), wrap = $('bm64SplitWrap'), card = cardEl();
      var cs1 = null, cs2 = null, csB = null, csW = null;
      try{ if (sq) cs1 = getComputedStyle(sq); }catch(e){}
      try{ if (host) cs2 = getComputedStyle(host); }catch(e){}
      try{ if (b) csB = getComputedStyle(b); }catch(e){}
      try{ if (wrap) csW = getComputedStyle(wrap); }catch(e){}
      var rect = function(el){ try{ if (!el) return null; var r = el.getBoundingClientRect(); return { l: Math.round(r.left), t: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) }; }catch(e){ return null; } };
      var head = headEl();
      var cmHead = null;
      try{ cmHead = host ? host.querySelector('#cmDrawer .cm-head') : null; }catch(e2){}
      var nb = null; try{ nb = q ? findNeighbor(q) : null; }catch(e3){}
      return {
        version: VER, active: active(), ws: wsOn(), cur: S.cur, pref: S.mode, mode: S.effMode || effMode(),
        slides: S.slides, switches: S.switches, modeSwitches: S.modeSwitches, side: S.splitSide,
        on: !!(q && q.classList.contains('bm64-on')), readyCls: !!(q && q.classList.contains('bm64-ready')),
        pageCm: !!(q && q.classList.contains('bm64-page-cm')), splitOpen: !!(q && q.classList.contains('bm64-split-open')),
        modeCls: q ? (q.classList.contains('bm64-mode-split') ? 'split' : (q.classList.contains('bm64-mode-merged') ? 'merged' : '')) : '',
        bodyDir: csB ? csB.flexDirection : '', bodyOverflow: csB ? csB.overflow : '',
        sqDisplay: cs1 ? cs1.display : '', sqTransform: cs1 ? cs1.transform : '', sqTransition: cs1 ? cs1.transition : '',
        hostDisplay: cs2 ? cs2.display : '', hostTransform: cs2 ? cs2.transform : '', hostTransition: cs2 ? cs2.transition : '',
        wrapExists: !!wrap, wrapOpen: !!(wrap && wrap.classList.contains('bm64-split-open')),
        wrapVisibility: csW ? csW.visibility : '', wrapOpacity: csW ? csW.opacity : '', wrapTransition: csW ? csW.transition : '',
        wrapRect: rect(wrap), hostRect: rect(host), queRect: rect(q), neighborRect: nb ? rect(nb.el) : null,
        hostInBody: !!(host && b && host.parentNode === b), hostInWrap: !!(host && wrap && host.parentNode === wrap),
        seg: !!$('bm64Seg'), segCm: !!($('bm64Seg') && $('bm64Seg').classList.contains('bm64-seg-cm')),
        modeBtn: !!$('bm64ModeBtn'), closeBtn: !!$('bm64Close'), oldTabs: !!(q && q.querySelector('.c9-tabs, .bm-w6-tabs')),
        refreshInHead: !!($('cmRefresh') && head && $('cmRefresh').parentNode === head),
        cmHeadHidden: !!(cmHead && getComputedStyle(cmHead).display === 'none'),
        cmlay: document.body ? document.body.getAttribute('data-bm14-cmlay') : '',
        cmOpen: cmOpenNow(), pinned: !!(window.cmIsPinned && window.cmIsPinned()),
        qn: (($('bm64QN') || {}).textContent || ''), cn: (($('bm64CN') || {}).textContent || '')
      };
    }
  };

  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
    else boot();
    setTimeout(boot, 0);
    setTimeout(boot, 400);
    setTimeout(boot, 1200);
  }catch(e){ err('start', e); }
})();

