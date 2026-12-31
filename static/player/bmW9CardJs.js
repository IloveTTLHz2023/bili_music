
(function(){
  if (window.__bmW9CardInit) return;
  window.__bmW9CardInit = true;
  'use strict';

  var LS_KEY = 'bm_w9_card_layout_v2';
  var CARDS = ['ctl', 'lyr', 'que'];
  var DEF = {
    v: 2,
    land: { show: { ctl: true, lyr: true, que: true }, order: ['ctl', 'lyr', 'que'], w: { ctl: 460, lyr: 760, que: 380 } },
    port: { show: { ctl: true, lyr: true, que: true }, order: ['ctl', 'lyr', 'que'], w: { ctl: 380, lyr: 470, que: 320 } },
    tab: 'queue'
  };
  var MIN_PX = {
    land: { ctl: 240, lyr: 260, que: 230 },
    port: { ctl: 170, lyr: 150, que: 130 }
  };

  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return o; } }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function byId(id){ return document.getElementById(id); }
  function mk(tag, cls, id, html){
    var d = document.createElement(tag);
    if (cls) d.className = cls;
    if (id) d.id = id;
    if (html != null) d.innerHTML = html;
    return d;
  }
  function validOrder(arr){
    if (!arr || arr.length !== 3) return null;
    var seen = {};
    for (var i = 0; i < 3; i++){ if (CARDS.indexOf(arr[i]) < 0 || seen[arr[i]]) return null; seen[arr[i]] = 1; }
    return arr.slice();
  }

  /* ---------------- 状态：横竖屏分别持久化 ---------------- */
  function loadState(){
    var st = clone(DEF);
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (!raw) return st;
      var sv = JSON.parse(raw);
      if (!sv || typeof sv !== 'object') return st;
      ['land', 'port'].forEach(function(k){
        var s = sv[k];
        if (!s || typeof s !== 'object') return;
        var o = validOrder(s.order); if (o) st[k].order = o;
        if (s.show && typeof s.show === 'object'){
          CARDS.forEach(function(id){ if (typeof s.show[id] === 'boolean') st[k].show[id] = s.show[id]; });
        }
        if (s.w && typeof s.w === 'object'){
          CARDS.forEach(function(id){
            var v = num(s.w[id], NaN);
            if (isFinite(v) && v > 0) st[k].w[id] = clamp(v, 40, 4000);
          });
        }
      });
      /* W63：默认歌曲列表（不恢复上次的评论标签，避免加载后评论自动弹出） */
      st.tab = 'queue';
    }catch(e){}
    // 不允许三张全隐藏
    ['land', 'port'].forEach(function(k){
      var any = CARDS.some(function(id){ return st[k].show[id]; });
      if (!any){ st[k].show = { ctl: true, lyr: true, que: true }; }
    });
    return st;
  }
  var state = loadState();
  function saveState(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){}
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  }

  /* ---------------- 元素引用 ---------------- */
  var els = {};
  var wasActive = false;
  var drag = null;
  var hoverIn = false, focusIn = false, leaveTimer = 0;
  var openBusy = false;
  var cleanTried = 0;
  var lastSplitDown = null;
  var roStage = null, moCard = null;
  var layoutTimer = 0;

  function cardEl(){ return document.querySelector('#stage > .now-card'); }
  function isActive(){ var c = cardEl(); return !!(c && c.classList.contains('bm-w6-ws')); }
  function modeKey(){ var c = cardEl(); return (c && c.classList.contains('bm-w6-port')) ? 'port' : 'land'; }
  function elFor(id){ return id === 'ctl' ? els.ctl : (id === 'lyr' ? els.lb : (id === 'que' ? els.que : null)); }
  function setVar(el, prop, val){
    if (!el || !el.style) return;
    try{ if (el.style.getPropertyValue(prop) !== val) el.style.setProperty(prop, val); }catch(e){}
  }
  function hasCls(el, c){ return !!(el && el.classList && el.classList.contains(c)); }
  function setCls(el, c, on){ if (el && el.classList && el.classList.contains(c) !== !!on) el.classList.toggle(c, !!on); }

  /* ---------------- 旧 chrome 清理 & 自建 chrome（幂等） ---------------- */
  var OLD_CHROME = ['#bmW6Ctl > .bm-w6-head', '#bmW6Ctl > .bm-w6-rs', '#bmW6Que > .bm-w6-head', '#bmW6Que > .bm-w6-rs',
    '#bmW6LyrHead', '#bmW6LyrRs', '#bmW6Split1', '#bmW6Split2'];
  var FS_SVG = '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M8 3H3v5M16 3h5v5M8 21H3v-5M16 21h5v-5"/></svg>';

  function onFsClick(e){
    if (e){ try{ e.preventDefault(); e.stopPropagation(); }catch(err){} }
    var b = byId('btnCoverStage');
    if (b){ try{ b.click(); }catch(err){} }
  }

  function ensureChrome(){
    var c = cardEl(); if (!c) return false;
    var ctl = byId('bmW6Ctl'), que = byId('bmW6Que'), lb = byId('lyricBox');
    if (!ctl || !que || !lb) return false;
    els.card = c; els.ctl = ctl; els.que = que; els.lb = lb;
    els.ctlBody = ctl.querySelector('.bm-w6-body');
    els.queBody = que.querySelector('.bm-w6-body');
    els.cover = byId('coverStage');
    els.meta = byId('pmLeftMetaBox');
    els.sq = byId('pmStageQueue');
    els.cmHost = byId('bmW6CmHost');
    els.cmDrawer = byId('cmDrawer');

    /* 删掉旧 W6 的卡片头/高度手柄/旧分隔条（重复逻辑，全部打回重来） */
    for (var i = 0; i < OLD_CHROME.length; i++){
      var n = c.querySelector(OLD_CHROME[i]);
      if (n && n.parentNode) n.parentNode.removeChild(n);
    }

    /* 常驻右上角放大/全屏按钮（用 span[role=button] 避开页面「按钮透明度」脚本给卡片内 button 写内联 opacity） */
    var fs = byId('bmW9FsBtn');
    if (!fs){
      fs = mk('span', 'c9-fsbtn', 'bmW9FsBtn', FS_SVG);
      fs.setAttribute('role', 'button');
      fs.setAttribute('tabindex', '0');
      fs.setAttribute('aria-label', '放大 / 进入全屏（沉浸舞台）');
      fs.title = '放大 / 进入全屏（沉浸舞台）';
      ctl.appendChild(fs);
      fs.addEventListener('click', onFsClick);
      fs.addEventListener('keydown', function(e){
        if (e && (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar')) onFsClick(e);
      });
    } else if (fs.parentNode !== ctl){
      ctl.appendChild(fs);
    }

    /* 唱片卡拖动把手（展开时可见） */
    if (!byId('bmW9CtlGrip')){
      var g = mk('span', '', 'bmW9CtlGrip',
        '<span class="c9-grip" data-c9-grip="ctl" title="按住拖动以与其他卡片交换位置">⋮⋮</span><span class="c9-cardtitle">唱片 · 控制</span>');
      ctl.appendChild(g);
    }

    /* 歌词卡拖动把手（悬停歌词卡时浮现，不再有整条横杠） */
    var lg = byId('bmW9LyrGrip');
    if (!lg){
      lg = mk('span', 'c9-grip', 'bmW9LyrGrip', '⋮⋮');
      lg.setAttribute('data-c9-grip', 'lyr');
      lg.title = '按住拖动以与其他卡片交换位置';
      lb.appendChild(lg);
    } else if (lg.parentNode !== lb){
      lb.appendChild(lg);
    }

    /* 队列卡卡片头：标题 + 队列/评论标签 + 拖动把手 */
    var qh = byId('bmW9QueHead');
    if (!qh){
      /* W64：旧「队列 / 评论」上下标签与旧标题已删除，卡片头只保留拖动把手（页签由 W64 生成） */
      qh = mk('div', '', 'bmW9QueHead',
        '<span class="c9-grip" data-c9-grip="que" title="按住拖动以与其他卡片交换位置">⋮⋮</span>');
      qh.setAttribute('data-c9-card', 'que');
      if (els.queBody && els.queBody.parentNode === que) que.insertBefore(qh, els.queBody);
      else que.insertBefore(qh, que.firstChild);
    } else if (qh.parentNode !== que){
      que.insertBefore(qh, que.firstChild);
    }
    /* 卡片头拖动/点击委托（ctl 把手、lyr 把手在各自宿主上，统一用 document 级委托更稳） */
    if (!document.__bmW9Deleg){
      document.__bmW9Deleg = true;
      document.addEventListener('pointerdown', onChromeDown, true);
      document.addEventListener('click', onChromeClick, true);
      document.addEventListener('keydown', function(e){
        if (!e) return;
        if (e.key === 'Escape' || e.key === 'Esc'){ closePop(); return; }
        if (e.key === 'Enter' || e.key === ' ' || e.key === 'Spacebar'){
          var t = e.target;
          if (!t || !t.closest) return;
          var tab = t.closest('.c9-tab');
          if (tab && isActive()){ e.preventDefault(); setTab(tab.getAttribute('data-c9-tab'), true); }
          else if (t.closest('#bmW9FsBtn')){ onFsClick(e); }
        }
      });
    }
    /* 分隔条（两条，按可见卡数量自动显示/隐藏并落在相邻卡之间） */
    ensureSplitters();
    return true;
  }

  function ensureSplitters(){
    var c = cardEl(); if (!c) return;
    for (var i = 1; i <= 2; i++){
      var sp = byId('bmW9Split' + i);
      if (!sp){
        sp = mk('div', 'c9-split', 'bmW9Split' + i, '');
        sp.setAttribute('data-c9-split', String(i));
        sp.title = '拖动调整相邻卡片大小（双击恢复默认）';
        c.appendChild(sp);
      } else if (sp.parentNode !== c){
        c.appendChild(sp);
      }
    }
  }

  function ensureTopBar(){
    var pmRight = document.querySelector('#pmBar .pm-right');
    if (!pmRight) return;
    var bar = byId('bmW9TopBar');
    if (!bar){
      bar = mk('span', '', 'bmW9TopBar', '');
      var lbtn = mk('button', 'c9-tbtn', 'bmW9LayoutBtn', '布局 ▾');
      lbtn.type = 'button';
      lbtn.title = '卡片显示与排布：显示 1/2/3 张、自动排布、重置布局';
      bar.appendChild(lbtn);
      var pop = mk('div', '', 'bmW9LayoutPop',
        '<div class="c9-pop-title">显示卡片（至少保留 1 张）</div>'
        + '<div class="c9-pop-row">'
        + '<button type="button" class="c9-showbtn" data-c9-show="ctl">唱片</button>'
        + '<button type="button" class="c9-showbtn" data-c9-show="lyr">歌词</button>'
        + '<button type="button" class="c9-showbtn" data-c9-show="que">队列</button>'
        + '</div>'
        + '<div class="c9-pop-title">排布</div>'
        + '<div class="c9-pop-row">'
        + '<button type="button" class="c9-btn" id="bmW9AutoBtn">自动排布</button>'
        + '<button type="button" class="c9-btn" id="bmW9ResetBtn">重置布局</button>'
        + '</div>');
      bar.appendChild(pop);
      pmRight.appendChild(bar);
      lbtn.addEventListener('click', function(e){ if (e){ e.preventDefault(); e.stopPropagation(); } togglePop(); });
      byId('bmW9AutoBtn').addEventListener('click', function(e){ if (e){ e.preventDefault(); e.stopPropagation(); } autoArrange(); });
      byId('bmW9ResetBtn').addEventListener('click', function(e){ if (e){ e.preventDefault(); e.stopPropagation(); } resetAll(); });
    }
    /* 把原「⚙ 模式与设置」与「透明度」按钮搬进右上角工具条（保留原节点与事件） */
    var lbtn2 = byId('bmW9LayoutBtn');
    var toggle = byId('bmW2UnifiedToggle');
    if (toggle && bar && toggle.parentNode !== bar && lbtn2) bar.insertBefore(toggle, lbtn2);
    var alpha = byId('bmAlphaBtn');
    if (alpha && bar && alpha.parentNode !== bar && lbtn2) bar.insertBefore(alpha, lbtn2);
  }

  /* ---------------- 卡片头交互：拖动换位 / 标签 / 按钮 ---------------- */
  function targetIn(t, sel){ return !!(t && t.closest && t.closest(sel)); }
  function onChromeDown(e){
    if (!isActive()) return;
    var t = e && e.target;
    if (!t || !t.closest) return;
    var grip = t.closest('.c9-grip');
    if (grip){
      e.preventDefault(); e.stopPropagation();
      startCardDrag(e, grip);
      return;
    }
    var sp = t.closest('.c9-split');
    if (sp){
      e.preventDefault(); e.stopPropagation();
      var now = Date.now(), key = sp.id;
      if (lastSplitDown && lastSplitDown.id === key && (now - lastSplitDown.t) <= 430){
        lastSplitDown = null;
        resetWeights();
        return;
      }
      lastSplitDown = { id: key, t: now };
      startSplitDrag(e, sp);
    }
  }
  function onChromeClick(e){
    var t = e && e.target;
    if (!t || !t.closest) return;
    var tab = t.closest('.c9-tab');
    if (tab && isActive()){
      e.preventDefault(); e.stopPropagation();
      setTab(tab.getAttribute('data-c9-tab'), true);
      return;
    }
    var show = t.closest('[data-c9-show]');
    if (show && isActive()){
      e.preventDefault(); e.stopPropagation();
      toggleShow(show.getAttribute('data-c9-show'));
      return;
    }
    /* 歌词相关开关统一走本片段（避免原生把歌词框 .hidden 掉导致工作区让位）
       唱片卡内的「隐藏歌词」/ 歌词底栏「收起」= 隐藏/显示歌词卡 */
    if (isActive()){
      var lyBtn = t.closest('#btnLyricHide, #btnLyric');
      if (lyBtn){
        e.preventDefault(); e.stopPropagation();
        try{ e.stopImmediatePropagation(); }catch(e2){}
        toggleShow('lyr');
        return;
      }
    }
    /* 点击工具条外部关闭布局面板 */
    var pop = byId('bmW9LayoutPop');
    if (pop && pop.classList.contains('on')){
      if (!targetIn(t, '#bmW9TopBar')) closePop();
    }
  }

  /* ---------------- 布局核心 ---------------- */
  function visibleCards(){
    var st = state[modeKey()];
    return st.order.filter(function(id){ return st.show[id]; });
  }
  function applyLayout(){
    if (!isActive() || !els.card || !els.ctl) return;
    if (drag) return;   /* 拖拽过程中由拖拽逻辑直接写变量，避免被巡检覆盖 */
    var key = modeKey(), st = state[key];
    var vis = visibleCards();
    if (!vis.length) vis = ['ctl'];
    for (var i = 0; i < 3; i++){
      var id = CARDS[i], el = elFor(id);
      if (!el) continue;
      var idx = vis.indexOf(id);
      var off = idx < 0;
      setCls(el, 'c9-off', off);
      setVar(el, '--c9-ord', String(off ? 99 : idx * 2));
      var w = num(st.w[id], 0); if (!(w > 0)) w = DEF[key].w[id];
      setVar(el, '--c9-fx', String(Math.round(w)));
    }
    for (var s = 0; s < 2; s++){
      var sp = byId('bmW9Split' + (s + 1)); if (!sp) continue;
      var on = (s + 1) < vis.length;
      setCls(sp, 'c9-off', !on);
      setVar(sp, '--c9-ord', String(s * 2 + 1));
      var pair = on ? (vis[s] + ',' + vis[s + 1]) : '';
      if ((sp.getAttribute('data-c9-pair') || '') !== pair) sp.setAttribute('data-c9-pair', pair);
    }
    /* 10 键里的「隐藏歌词 / 显示歌词」与歌词卡显隐保持一致 */
    try{
      var bl = byId('btnLyric');
      if (bl){
        var sp = bl.querySelector('.btn-label');
        var wantLbl = st.show.lyr ? '隐藏歌词' : '显示歌词';
        if (sp && sp.textContent !== wantLbl) sp.textContent = wantLbl;
      }
    }catch(e){}
    layoutCover();
    updateToolbarUi();
    updateTabUi();
  }

  function metaNaturalHeight(meta){
    if (!meta) return 0;
    var kids = meta.children, sum = 0, n = 0;
    for (var i = 0; i < kids.length; i++){
      var k = kids[i];
      if (!k) continue;
      var cs;
      try{ cs = getComputedStyle(k); }catch(e){ continue; }
      if (cs.display === 'none' || cs.visibility === 'hidden') continue;
      var h = k.offsetHeight || 0;
      if (h > 0){ sum += h; n++; }
    }
    if (n > 1) sum += 5 * (n - 1);
    return sum;
  }

  /* W55：首页封面悬停缩小/放大过渡（JS 插值 --c9-cover，绕开 !important/性能降级规则把 width transition 掐掉的问题） */
  var coverTweenRaf = 0, coverTweenCur = 0, coverTweenTo = 0;
  function cancelCoverTween(){
    if (coverTweenRaf){ try{ cancelAnimationFrame(coverTweenRaf); }catch(e){} coverTweenRaf = 0; }
  }
  function clearCoverTweenStyle(){
    try{ if (els.cover && els.cover.style) els.cover.style.removeProperty('transition'); }catch(e){}
  }
  function setCoverSide(ctl, side, animate){
    try{
      var b = document.body || {};
      var off = b.classList.contains('bm-mo-off') || b.getAttribute('data-bm-motion') === 'off' ||
                b.classList.contains('bm-w26-col-dragging') || window.__bm55CoverTween === false;
      var cur = coverTweenRaf ? coverTweenCur : (parseFloat(ctl.style.getPropertyValue('--c9-cover')) || side);
      if (!isFinite(cur) || cur < 40) cur = side;
      if (!animate || off || Math.abs(side - cur) < 8){
        cancelCoverTween(); clearCoverTweenStyle(); coverTweenCur = side; coverTweenTo = side;
        setVar(ctl, '--c9-cover', side + 'px');
        return;
      }
      if (coverTweenRaf && Math.abs(side - coverTweenTo) < 1){ coverTweenTo = side; return; }
      cancelCoverTween();
      try{ if (els.cover && els.cover.style) els.cover.style.setProperty('transition', 'none', 'important'); }catch(e){}
      var from = cur, to = side, t0 = (window.performance && performance.now) ? performance.now() : Date.now();
      var dur = b.classList.contains('bm-mo-reduced') ? 150 : 340;
      coverTweenCur = from; coverTweenTo = to;
      var step = function(now){
        var t = Math.max(0, Math.min(1, (now - t0) / dur));
        var e = 1 - Math.pow(1 - t, 3);
        var v = from + (to - from) * e;
        coverTweenCur = v;
        setVar(ctl, '--c9-cover', (Math.round(v * 10) / 10) + 'px');
        if (t < 1){ coverTweenRaf = requestAnimationFrame(step); }
        else { coverTweenRaf = 0; coverTweenCur = to; coverTweenTo = to; setVar(ctl, '--c9-cover', to + 'px'); clearCoverTweenStyle(); }
      };
      coverTweenRaf = requestAnimationFrame(step);
    }catch(e){ try{ setVar(ctl, '--c9-cover', side + 'px'); }catch(e2){} }
  }

  /* W62：当前「整体界面缩放」系数（设置→界面缩放写 body.style.zoom；与 W16 zoomOf / syncRootGeometry 同口径） */
  function coverUiZoom(){
    try{
      var b = document.body;
      var v = b ? parseFloat(b.style && b.style.zoom) : 0;
      if (!(v > 0 && isFinite(v))){
        var cs = b ? getComputedStyle(b) : null;
        v = cs ? parseFloat(cs.zoom) : 0;
      }
      return (v > 0.2 && v < 5 && isFinite(v)) ? v : 1;
    }catch(e){ return 1; }
  }

  /* W62：按「卡片可用盒（未缩放 CSS 像素）」算封面贴合边长；collapsed / reveal / 竖屏矮卡(row) 三种口径与原 W9 完全一致 */
  function coverFitSide(W, H, reveal, key, mh){
    var innerW = Math.max(60, W - 12), innerH = Math.max(60, H - 16);
    if (!reveal) return Math.min(innerW - 56, innerH - 6);        /* 左右各留 28px 给环绕频谱 */
    if (key === 'port' && H < W * 0.85) return Math.min(innerH - 4, innerW * 0.45);  /* 竖屏矮卡：封面在左 / 信息在右，铺满整卡 */
    return Math.min(innerW - 56, innerH - mh - 8);
  }

  function layoutCover(){
    if (!isActive() || !els.ctl || !els.cover) return;
    var ctl = els.ctl, meta = els.meta;
    var W = ctl.clientWidth || 0, H = ctl.clientHeight || 0;
    if (W < 60 || H < 60) return;
    var key = modeKey();
    var reveal = ctl.classList.contains('c9-reveal');
    var row = !!(reveal && key === 'port' && H < W * 0.85);
    var mh = (reveal && !row) ? metaNaturalHeight(meta) : 0;
    var side = coverFitSide(W, H, reveal, key, mh);
    /* W62：UI 缩放补偿。--c9-cover 以未缩放 CSS 像素写入、渲染时整页再乘 zoom；
       而 body 缩放 z 时布局宽度 = 视口/z，侧栏/内边距/频谱留白都是固定 CSS 像素 → 卡片 CSS 宽度随 z 增大而变小。
       若只按当前 CSS 盒算，放大界面时封面渲染尺寸反而变小（与界面缩放方向相反）。
       这里换算「同一视口、z=1 时同一张卡片的 CSS 盒」得基准边长 base，与当前贴合上限 fit 取较小值：
         · z<1（缩小界面）：side=base → 渲染尺寸 = base×z，随 UI 缩放等比缩小；
         · z>1（放大界面）：side=fit  → 尽量铺满卡片且不溢出。 */
    var z = coverUiZoom();
    if (z !== 1){
      try{
        var vw = window.innerWidth || 0, vh = window.innerHeight || 0;
        var cardW = 0;
        try{ cardW = (els.card && els.card.clientWidth) || 0; }catch(e0){}
        if (!(cardW > 0)) cardW = Math.max(1, vw / z);
        /* 卡片宽 = 视口/z − 固定像素 → 卡片宽(z=1) = 卡片宽 + 视口×(1−1/z)；ctl 宽按其占卡片比例同步换算 */
        var W1 = W + (W / cardW) * vw * (1 - 1 / z);
        var H1 = H + vh * (1 - 1 / z);
        if (W1 > 60 && H1 > 60){
          var base = coverFitSide(W1, H1, reveal, key, mh);
          if (isFinite(base) && base > 0 && base < side) side = base;
        }
      }catch(e1){}
    }
    setCls(ctl, 'c9-row', row);
    var innerW = Math.max(60, W - 12), innerH = Math.max(60, H - 16);
    side = Math.max(120, Math.round(side));
    if (side > innerW - 4) side = Math.max(90, innerW - 4);
    if (side > innerH - 4) side = Math.max(90, innerH - 4);
    setCoverSide(ctl, side, true);
    els._coverSide = side;
    els._row = row;
  }

  /* ---------------- 收起 ↔ 展开（唯一一套逻辑） ---------------- */
  function cancelLeave(){ if (leaveTimer){ clearTimeout(leaveTimer); leaveTimer = 0; } }
  function scheduleLeave(){
    if (leaveTimer) return;
    leaveTimer = setTimeout(function(){
      leaveTimer = 0;
      if (hoverIn || focusIn || drag) return;
      setReveal(false);
    }, 130);
  }
  function setReveal(on){
    if (!els.ctl) return;
    on = !!on;
    /* W63：class 状态没变时不再重复 layoutCover()——W17 apply() 切换 c9-reveal 后已调 _layoutCover()
       重算过；原来鼠标进出会「W17 _layoutCover + W9 layoutCover」重复各跑 1~2 遍（每次含
       clientWidth/clientHeight 强制布局 + metaNaturalHeight 逐子节点 getComputedStyle/offsetHeight）。
       class 真正变化时（含 W17 未介入的路径 / focus / 拖拽结束）照旧 layoutCover()。 */
    if (hasCls(els.ctl, 'c9-reveal') !== on){
      els.ctl.classList.toggle('c9-reveal', on);
      layoutCover();
    }
  }
  function bindCtlHover(){
    var ctl = els.ctl;
    if (!ctl || ctl.__c9Hov) return;
    ctl.__c9Hov = 1;
    ctl.addEventListener('mouseenter', function(){ hoverIn = true; cancelLeave(); if (isActive()) setReveal(true); });
    ctl.addEventListener('mouseleave', function(){ hoverIn = false; scheduleLeave(); });
    ctl.addEventListener('focusin', function(){ focusIn = true; cancelLeave(); if (isActive()) setReveal(true); });
    ctl.addEventListener('focusout', function(e){
      var rt = e && e.relatedTarget;
      if (rt && ctl.contains && ctl.contains(rt)) return;
      focusIn = false;
      scheduleLeave();
    });
  }

  /* ---------------- 拖拽会话（pointer capture） ---------------- */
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
      try{ document.body.classList.remove('bm-w9-dragging-any'); }catch(e5){}
      drag = null;
      try{ applyLayout(); }catch(e6){}
      if (!hoverIn && !focusIn) scheduleLeave();
    }
    try{ target.setPointerCapture(pid); }catch(e7){}
    target.addEventListener('pointermove', move);
    target.addEventListener('pointerup', up);
    target.addEventListener('pointercancel', cancel);
    try{ document.body.classList.add('bm-w9-dragging-any'); }catch(e8){}
  }

  function startCardDrag(e, grip){
    if (drag) return;
    var src = grip.getAttribute('data-c9-grip');
    var srcEl = elFor(src);
    if (!srcEl) return;
    var vis = visibleCards();
    var rects = {};
    vis.forEach(function(id){ var el = elFor(id); if (el) rects[id] = el.getBoundingClientRect(); });
    var lastTarget = null;
    drag = { type: 'card', src: src };
    srcEl.classList.add('c9-dragging');
    function setTarget(tid){
      if (tid === lastTarget) return;
      if (lastTarget){ var old = elFor(lastTarget); if (old) old.classList.remove('c9-drop'); }
      lastTarget = tid;
      if (tid && tid !== src){ var el = elFor(tid); if (el) el.classList.add('c9-drop'); }
    }
    bindDragSession(grip, e, function(ev){
      var x = ev.clientX, y = ev.clientY, best = null, bestD = 1e18;
      vis.forEach(function(id){
        if (id === src) return;
        var r = rects[id]; if (!r) return;
        var dx = x < r.left ? r.left - x : (x > r.right ? x - r.right : 0);
        var dy = y < r.top ? r.top - y : (y > r.bottom ? y - r.bottom : 0);
        var d = dx * dx + dy * dy;
        if (d < bestD){ bestD = d; best = id; }
      });
      setTarget(best);
    }, function(ev, moved){
      if (lastTarget){ var old = elFor(lastTarget); if (old) old.classList.remove('c9-drop'); }
      srcEl.classList.remove('c9-dragging');
      var tid = lastTarget;
      if (!moved || !tid || tid === src) return;
      var key = modeKey();
      var order = state[key].order.filter(function(x){ return x !== src; });
      var idx = order.indexOf(tid);
      if (idx < 0) idx = order.length;
      order.splice(idx, 0, src);
      var ok = validOrder(order);
      if (ok){ state[key].order = ok; saveState(); }
    });
  }

  function startSplitDrag(e, sp){
    if (drag) return;
    var pair = String(sp.getAttribute('data-c9-pair') || '').split(',');
    if (pair.length !== 2 || !pair[0] || !pair[1]) return;
    var key = modeKey();
    var a = elFor(pair[0]), b = elFor(pair[1]);
    if (!a || !b) return;
    var ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
    var st = state[key];
    var wa0 = num(st.w[pair[0]], DEF[key].w[pair[0]]), wb0 = num(st.w[pair[1]], DEF[key].w[pair[1]]);
    if (!(wa0 > 0)) wa0 = DEF[key].w[pair[0]];
    if (!(wb0 > 0)) wb0 = DEF[key].w[pair[1]];
    var sumW = wa0 + wb0;
    var isPort = key === 'port';
    var pa0 = isPort ? ra.height : ra.width;
    var pb0 = isPort ? rb.height : rb.width;
    var totalPx = Math.max(40, pa0 + pb0);
    var startP = isPort ? e.clientY : e.clientX;
    var minA = MIN_PX[key][pair[0]] || 160, minB = MIN_PX[key][pair[1]] || 160;
    var curA = pa0;
    drag = { type: 'split', pair: pair };
    sp.classList.add('c9-drag');
    try{ if (document.body) document.body.classList.add('bm26-col-dragging'); }catch(e0){}
    bindDragSession(sp, e, function(ev){
      var d = (isPort ? ev.clientY : ev.clientX) - startP;
      var maxA = Math.max(minA, totalPx - minB);
      curA = clamp(pa0 + d, minA, maxA);
      var wa = sumW * (curA / totalPx);
      setVar(a, '--c9-fx', String(Math.round(wa)));
      setVar(b, '--c9-fx', String(Math.round(sumW - wa)));
      setVar(a, '--bm24-fx', String(Math.round(wa * 100) / 100));
      setVar(b, '--bm24-fx', String(Math.round((sumW - wa) * 100) / 100));
    }, function(ev, moved){
      sp.classList.remove('c9-drag');
      try{ if (document.body) document.body.classList.remove('bm26-col-dragging'); }catch(e0){}
      if (!moved) return;
      var wa2 = sumW * (curA / totalPx);
      st.w[pair[0]] = Math.round(wa2 * 10) / 10;
      st.w[pair[1]] = Math.round((sumW - wa2) * 10) / 10;
      saveState();
    });
  }

  /* ---------------- 显隐 / 顺序 / 权重 / 重置 ---------------- */
  function toggleShow(id){
    if (CARDS.indexOf(id) < 0 || !isActive()) return;
    var st = state[modeKey()];
    var next = !st.show[id];
    if (!next){
      var others = CARDS.filter(function(x){ return x !== id && st.show[x]; });
      if (!others.length) return;   /* 至少保留一张 */
    }
    st.show[id] = next;
    saveState();
    applyLayout();
  }
  function setShow(map){
    if (!map || typeof map !== 'object') return;
    var key = modeKey(), st = state[key];
    var tmp = {};
    CARDS.forEach(function(id){ tmp[id] = (typeof map[id] === 'boolean') ? map[id] : st.show[id]; });
    if (!CARDS.some(function(id){ return tmp[id]; })) tmp.ctl = true;
    st.show = tmp;
    saveState();
    if (isActive()) applyLayout();
  }
  function setOrder(arr){
    var key = modeKey();
    var ok = validOrder(arr);
    if (!ok) return;
    state[key].order = ok;
    saveState();
    if (isActive()) applyLayout();
  }
  function resetWeights(){
    var key = modeKey();
    state[key].w = clone(DEF[key].w);
    saveState();
    if (isActive()) applyLayout();
  }
  function autoArrange(){
    var key = modeKey();
    state[key].order = DEF[key].order.slice();
    state[key].w = clone(DEF[key].w);
    saveState();
    if (isActive()) applyLayout();
  }
  function resetAll(){
    var tab = state.tab;
    state = clone(DEF);
    state.tab = tab;
    saveState();
    if (isActive()) applyLayout();
    closePop();
  }

  /* ---------------- 队列 / 评论标签 ---------------- */
  function updateTabUi(){
    if (!els.que) return;
    var tabs = els.que.querySelectorAll('.c9-tab');
    for (var i = 0; i < tabs.length; i++){
      var t = tabs[i];
      var on = t.getAttribute('data-c9-tab') === state.tab;
      setCls(t, 'on', on);
      var sel = on ? 'true' : 'false';
      if (t.getAttribute('aria-selected') !== sel) t.setAttribute('aria-selected', sel);
    }
  }
  function setTab(tab, persist){
    tab = (tab === 'comments') ? 'comments' : 'queue';
    state.tab = tab;
    if (persist !== false) saveState();
    updateTabUi();
    if (!isActive()) return;
    openBusy = true;
    try{
      if (tab === 'comments'){
        if (els.cmHost && els.cmDrawer && els.cmDrawer.parentNode !== els.cmHost){
          els.cmHost.appendChild(els.cmDrawer);
          els.cmDrawer.setAttribute('data-bm-w6-dock', '1');
        }
        if (!document.body.classList.contains('cm-open')){
          if (typeof window.cmOpenDrawer === 'function') window.cmOpenDrawer();
          else { var bc = byId('btnComments'); if (bc) bc.click(); }
        }
        if (typeof window.cmSetPinState === 'function') window.cmSetPinState(true);
        if (els.que) els.que.classList.add('bm-w6-tab-comments');
      } else {
        if (document.body.classList.contains('cm-open')){
          if (typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer();
          else { var cc = byId('cmClose'); if (cc) cc.click(); }
        }
        if (els.que) els.que.classList.remove('bm-w6-tab-comments');
      }
    }catch(e){}
    openBusy = false;
    if (tab === 'comments' && els.cmHost && els.cmDrawer && els.cmDrawer.parentNode !== els.cmHost){
      els.cmHost.appendChild(els.cmDrawer);
    }
  }

  /* ---------------- 布局面板开关 ---------------- */
  function togglePop(){
    var pop = byId('bmW9LayoutPop');
    if (!pop) return;
    var on = !pop.classList.contains('on');
    setCls(pop, 'on', on);
    setCls(byId('bmW9LayoutBtn'), 'on', on);
    if (on) updateToolbarUi();
  }
  function closePop(){
    var pop = byId('bmW9LayoutPop');
    if (pop && pop.classList.contains('on')){ pop.classList.remove('on'); }
    var b = byId('bmW9LayoutBtn');
    if (b) b.classList.remove('on');
  }
  function updateToolbarUi(){
    var pop = byId('bmW9LayoutPop');
    if (!pop) return;
    var key = modeKey(), st = state[key];
    var btns = pop.querySelectorAll('[data-c9-show]');
    for (var i = 0; i < btns.length; i++){
      var id = btns[i].getAttribute('data-c9-show');
      setCls(btns[i], 'on', !!st.show[id]);
    }
  }

  /* ---------------- 兼容旧逻辑 / 数据保护 ---------------- */
  function stripEmbedded(){
    var st = byId('stage'); if (!st) return;
    var bad = st.querySelectorAll('.bm-embedded-away, .bm-embedded-back');
    for (var i = 0; i < bad.length; i++){
      try{ bad[i].classList.remove('bm-embedded-away'); bad[i].classList.remove('bm-embedded-back'); }catch(e){}
    }
  }
  function syncLyricNative(){
    var lb = els.lb; if (!lb) return;
    if (lb.classList.contains('hidden') || lb.classList.contains('lyric-text-only-off')){
      try{ lb.classList.remove('hidden'); lb.classList.remove('lyric-text-only-off'); }catch(e){}
      try{ if (typeof window.__bmLyricSetShown === 'function') window.__bmLyricSetShown(true); }catch(e){}
    }
    /* 旧布局脚本可能往歌词框写内联尺寸，工作区内清掉 */
    if (lb.style){
      ['height', 'max-height', 'min-height', 'width', 'max-width', 'display'].forEach(function(p){
        try{ if (lb.style.getPropertyValue(p) !== '') lb.style.removeProperty(p); }catch(e){}
      });
    }
  }
  function clearLegacyInline(){
    if (!els.card) return;
    ['height', 'min-height', 'max-height', 'margin-bottom', 'margin-top', 'grid-template-columns', 'grid-template-rows', 'display'].forEach(function(p){
      try{ if (els.card.style.getPropertyValue(p) !== '') els.card.style.removeProperty(p); }catch(e){}
    });
    if (els.sq && els.sq.style){
      ['height', 'min-height', 'max-height', 'flex', 'margin', 'margin-top', 'margin-bottom', 'display'].forEach(function(p){
        try{ if (els.sq.style.getPropertyValue(p) !== '') els.sq.style.removeProperty(p); }catch(e){}
      });
    }
  }
  /* 旧「大封面简洁模式」(bm-clean-on) 会在卡片上反复加类并让旧 W6 让位 → 工作区下关掉它（只做一次） */
  function forceCleanOff(){
    if (cleanTried >= 20) return;
    cleanTried++;
    if (!byId('bcspBigCover') && !byId('bmCleanStageBtn')){
      /* 旧「封面排版」设置入口尚未注入（通常 600ms 内出现），下一轮巡检再试 */
      return;
    }
    try{
      var cfg = JSON.parse(localStorage.getItem('bm_clean_stage_cfg_v1') || '{}') || {};
      if (cfg.bigCover !== false){
        cfg.bigCover = false;
        try{ localStorage.setItem('bm_clean_stage_cfg_v1', JSON.stringify(cfg)); }catch(e){}
      }
    }catch(e){}
    try{
      var cb = byId('bcspBigCover');
      var btn = byId('bmCleanStageBtn');
      if (!cb && btn){ try{ btn.click(); }catch(e){} cb = byId('bcspBigCover'); }
      if (cb && cb.checked){
        cb.checked = false;
        try{ cb.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
      }
      var pop = byId('bmCleanStagePop');
      if (btn && pop && !pop.classList.contains('hidden')){ try{ btn.click(); }catch(e){} }
    }catch(e){}
  }

  /* ---------------- 巡检（300ms，轻量；稳态零 DOM 写） ---------------- */
  function sync(){
    try{
      var c = cardEl();
      if (!c) return;
      var act = c.classList.contains('bm-w6-ws');
      if (!act){
        if (wasActive){ wasActive = false; cleanupInactive(); }
        return;
      }
      wasActive = true;
      if (c.classList.contains('bm-clean-on')) forceCleanOff();
      if (!ensureChrome()) return;
      ensureTopBar();
      bindCtlHover();
      syncLyricNative();
      stripEmbedded();
      clearLegacyInline();
      /* 关键节点被旧逻辑挪走时补回 */
      if (els.cover && els.ctlBody && els.cover.parentNode !== els.ctlBody) els.ctlBody.appendChild(els.cover);
      if (els.meta && els.ctlBody && els.meta.parentNode !== els.ctlBody) els.ctlBody.appendChild(els.meta);
      if (els.sq && els.queBody && els.sq.parentNode !== els.queBody){ var _ch9 = byId('bmW6CmHost'); els.queBody.insertBefore(els.sq, (_ch9 && _ch9.parentNode === els.queBody) ? _ch9 : null); }
      if (!openBusy){
        var open = document.body.classList.contains('cm-open');
        if (open && state.tab !== 'comments'){ state.tab = 'comments'; saveState(); }
        else if (!open && state.tab === 'comments'){ state.tab = 'queue'; saveState(); }
      }
      if (state.tab === 'comments' && els.cmHost && els.cmDrawer && els.cmDrawer.parentNode !== els.cmHost){
        els.cmHost.appendChild(els.cmDrawer);
        if (els.que) els.que.classList.add('bm-w6-tab-comments');
      }
      applyLayout();
    }catch(e){}
  }

  function cleanupInactive(){
    cancelLeave();
    hoverIn = false; focusIn = false;
    closePop();
    if (els.ctl) els.ctl.classList.remove('c9-reveal', 'c9-row');
    /* 还原被搬走的按钮 */
    var toggle = byId('bmW2UnifiedToggle');
    var pmLeft = document.querySelector('#pmBar .pm-left');
    if (toggle && pmLeft && toggle.parentNode && toggle.parentNode.id === 'bmW9TopBar'){
      var tag = pmLeft.querySelector('.pm-tag');
      if (tag && tag.parentNode === pmLeft && tag.nextSibling) pmLeft.insertBefore(toggle, tag.nextSibling);
      else pmLeft.appendChild(toggle);
    }
    var alpha = byId('bmAlphaBtn');
    var ctlBar = byId('bmCardViewCtl');
    if (alpha && ctlBar && alpha.parentNode && alpha.parentNode.id === 'bmW9TopBar'){
      var fold = byId('pmFoldCenterBtn');
      if (fold && fold.parentNode === ctlBar) ctlBar.insertBefore(alpha, fold);
      else ctlBar.appendChild(alpha);
    }
  }

  function scheduleLayout(){
    if (layoutTimer) return;
    layoutTimer = setTimeout(function(){
      layoutTimer = 0;
      try{ if (isActive()) applyLayout(); }catch(e){}
    }, 60);
  }

  function boot(){
    if (!cardEl()){ setTimeout(boot, 200); return; }
    try{
      if (typeof ResizeObserver !== 'undefined'){
        var st = byId('stage');
        if (st && !roStage){
          roStage = new ResizeObserver(function(){ scheduleLayout(); });
          roStage.observe(st);
        }
      }
    }catch(e){}
    try{
      var c = cardEl();
      if (c && typeof MutationObserver !== 'undefined' && !moCard){
        moCard = new MutationObserver(function(){ scheduleLayout(); });
        moCard.observe(c, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){}
    window.addEventListener('resize', scheduleLayout);
    window.addEventListener('orientationchange', function(){ setTimeout(scheduleLayout, 140); });
    sync();
    setInterval(function(){ try{ if (!document.hidden) sync(); }catch(e){} }, 1200);
    window.__bmW9Card.ready = true;
  }

  /* ---------------- 对外 API（测试/重置） ---------------- */
  window.__bmW9Card = {
    ready: false,
    version: '2.0',
    key: LS_KEY,
    getState: function(){ return clone(state); },
    getLayout: function(){
      function box(el){
        if (!el) return null;
        var r = el.getBoundingClientRect();
        return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), right: Math.round(r.right), bottom: Math.round(r.bottom) };
      }
      var ctl = byId('bmW6Ctl');
      return {
        mode: modeKey(),
        active: isActive(),
        reveal: hasCls(ctl, 'c9-reveal'),
        row: hasCls(ctl, 'c9-row'),
        order: state[modeKey()].order.slice(),
        show: clone(state[modeKey()].show),
        w: clone(state[modeKey()].w),
        tab: state.tab,
        coverSide: els._coverSide || 0,
        card: box(cardEl()),
        ctl: box(els.ctl), lyr: box(els.lb), que: box(els.que),
        cover: box(els.cover),
        meta: box(els.meta),
        commentsOpen: document.body.classList.contains('cm-open')
      };
    },
    apply: function(){ closePop(); applyLayout(); },
    reset: resetAll,
    autoArrange: autoArrange,
    resetWeights: resetWeights,
    setReveal: function(on){ cancelLeave(); hoverIn = !!on; focusIn = false; setReveal(!!on); },
    toggleShow: toggleShow,
    setShow: setShow,
    setOrder: setOrder,
    setTab: function(t){ setTab(t, true); },
    _layoutCover: function(){ try{ layoutCover(); }catch(e){} },
    _sync: function(){ try{ sync(); }catch(e){} }
  };

  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
