
(function(){
  'use strict';
  if (window.__bmBoard && window.__bmBoard.version) return;
  window.__bmBoard = { version: 'w23-1', ready: false };

  var LS_KEY = 'bm_board_v1', OLD_W9 = 'bm_w9_card_layout_v2', OLD_W6 = 'bm_w6_card_layout_v1';
  /* W64：评论区已并入歌曲列表方块（同框横向分页），画板不再有独立评论板块 */
  var BLOCKS = ['cover', 'lyric', 'queue', 'monitor'];
  var FILL = ['cover', 'lyric', 'queue', 'monitor'];
  /* W25-UI：点选宫格模板自动补齐时优先歌单/歌词/封面/评论，绝不优先强塞 PowerShell 监控弹窗 */
  var FILL_AUTO = ['queue', 'lyric', 'cover', 'monitor'];
  var B2LEG = { cover: 'ctl', lyric: 'lyr', queue: 'que' };
  var SLOTS = ['a', 'b', 'c', 'd'];
  var TPL_CAP = { 'single': 1, 'duo-h': 2, 'duo-v': 2, 'trio-col': 3, 'trio-left': 3, 'trio-right': 3, 'trio-row': 3, 'trio-top': 3, 'grid2x2': 4, 'quad-col': 4 };
  var TPL_N = { 1: 'single', 2: 'duo-h', 3: 'trio-col', 4: 'grid2x2' };
  var TPL_COLS = {
    'trio-col': [0.2875, 0.475, 0.2375], 'duo-h': [0.4, 0.6], 'duo-v': [0.4, 0.6],
    'trio-left': [0.5, 0.5], 'trio-right': [0.5, 0.5], 'trio-row': [0.5, 0.5], 'trio-top': [0.5, 0.5], 'grid2x2': [0.5, 0.5],
    'quad-col': [0.25, 0.25, 0.25, 0.25], 'single': [1]
  };
  var TPL_ROWS = { 'duo-v': [0.5, 0.5], 'trio-left': [0.5, 0.5], 'trio-right': [0.5, 0.5], 'trio-row': [0.5, 0.5], 'trio-top': [0.5, 0.5], 'grid2x2': [0.5, 0.5] };
  var COL_N = { 'trio-col': 3, 'quad-col': 4, 'single': 1 };
  var DEF_CONTENT = { cover: 'cover-only', lyric: 'full', queue: 'now', comments: 'hot', monitor: 'all' };
  var CONTENT_OPTS = {
    cover: ['cover-only', 'cover-ops', 'pure-cover'], lyric: ['full', 'minimal', 'large'],
    queue: ['now', 'history'], comments: ['hot', 'new'], monitor: ['all', 'log-only', 'metrics']
  };
  var SUB_LYRIC = ['bottom', 'top'], SUB_MON = ['top', 'bottom', 'compact'], SPLIT_MODES = ['none', 'h', 'v'];
  var BLOCK_NAMES = { cover: '封面', lyric: '歌词', queue: '歌单', comments: '评论', monitor: '监控' };
  var SPX = {
    'duo-h': ['x', ''], 'duo-v': ['y', ''], 'trio-col': ['x', 'x'], 'trio-left': ['x', 'y'],
    'trio-right': ['x', 'y'], 'trio-row': ['y', 'x'], 'trio-top': ['y', 'x'], 'grid2x2': ['x', 'y'],
    'quad-col': ['', ''], 'single': ['', ''], 'stack': ['', '']
  };

  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return o; } }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) return a; return Math.max(a, Math.min(b, v)); }
  function clampInt(v, a, b){ v = Math.round(num(v, a)); return Math.max(a, Math.min(b, v)); }
  function byId(id){ return document.getElementById(id); }
  function setCls(el, c, on){ if (el && el.classList && el.classList.contains(c) !== !!on){ try{ el.classList.toggle(c, !!on); }catch(e){} } }
  function setVar(el, p, v){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(p) !== v) el.style.setProperty(p, v); }catch(e){} }
  function delVar(el, p){ if (!el || !el.style) return; try{ if (el.style.getPropertyValue(p) !== '') el.style.removeProperty(p); }catch(e){} }
  function delAttr(el, a){ if (el && el.hasAttribute && el.hasAttribute(a)){ try{ el.removeAttribute(a); }catch(e){} } }
  function setAttr(el, a, v){ if (el && el.getAttribute && el.getAttribute(a) !== v){ try{ el.setAttribute(a, v); }catch(e){} } }
  function rmNode(el){ if (el && el.parentNode){ try{ el.parentNode.removeChild(el); }catch(e){} } }
  function lsRaw(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function lsRestore(k, raw){ try{ if (raw != null) localStorage.setItem(k, raw); else localStorage.removeItem(k); }catch(e){} }
  function fr(v){ v = clamp(v, 0.001, 0.999); return String(Math.round(v * 1000) / 1000) + 'fr'; }
  function getCard(){ return document.querySelector('#stage > .now-card'); }
  /* W54：旧 W18 监控台已删除（其全局对象 / 停靠接口均已移除）→ 监控块状态恒为空，旧停靠 / 收起逻辑停用；不再生成旧面板、不再读写旧状态键 */
  function monState(){ return { open: false, docked: false, state: '', mode: '' }; }
  function monFull(){ return null; }
  function ensureMonOpen(){}
  function closeMonIfIdle(ord){}
  function orientKey(card){
    card = card || getCard();
    if (!card) return 'land';
    /* W25-UI：以工作区真实横竖排类为准，不再把 800~1099px 的桌面横屏窗口硬判为竖屏堆叠 */
    if (card.classList.contains('bm-w6-port')) return 'port';
    return 'land';
  }
  function colCount(tpl){
    if (!tpl) return 2;
    if (COL_N[tpl]) return COL_N[tpl];
    if (tpl === 'trio-col') return 3;
    return 2;
  }
  function defOrient(){
    return {
      n: 3, tpl: 'trio-col', order: ['cover', 'lyric', 'queue'], content: clone(DEF_CONTENT),
      split: { monitor: { mode: 'none', ratio: 0.5 } }, cols: TPL_COLS['trio-col'].slice(), rows: [0.5, 0.5],
      subbars: { lyric: 'bottom', monitor: 'top' }, monitor: { visible: true }
    };
  }
  function defState(){ return { v: 1, active: false, land: defOrient(), port: defOrient() }; }

  function sanitizeOrient(src){
    var out = defOrient();
    if (!src || typeof src !== 'object') return out;
    var tpl = (typeof src.tpl === 'string' && TPL_CAP[src.tpl]) ? src.tpl : 'trio-col';
    out.tpl = tpl;
    var n = clampInt(src.n, 1, 4);
    var ord = [];
    if (Object.prototype.toString.call(src.order) === '[object Array]'){
      src.order.forEach(function(id){ if (BLOCKS.indexOf(id) >= 0 && ord.indexOf(id) < 0 && ord.length < 4) ord.push(id); });
    }
    var fi = 0;
    while (ord.length < n && fi < FILL.length){ var fid = FILL[fi++]; if (ord.indexOf(fid) < 0) ord.push(fid); }
    if (!ord.length) ord = ['cover'];
    out.order = ord; out.n = ord.length;
    if (src.content && typeof src.content === 'object'){
      BLOCKS.forEach(function(k){ if (CONTENT_OPTS[k] && CONTENT_OPTS[k].indexOf(src.content[k]) >= 0) out.content[k] = src.content[k]; });
    }
    if (src.split && src.split.monitor && typeof src.split.monitor === 'object'){
      if (SPLIT_MODES.indexOf(src.split.monitor.mode) >= 0) out.split.monitor.mode = src.split.monitor.mode;
      var r = num(src.split.monitor.ratio, 0.5);
      out.split.monitor.ratio = clamp(r, 0.3, 0.7);
    }
    if (Object.prototype.toString.call(src.cols) === '[object Array]'){
      var c = [];
      src.cols.forEach(function(v){ var x = num(v, 0); if (x > 0) c.push(x); });
      if (c.length >= 2) out.cols = c;
    }
    if (Object.prototype.toString.call(src.rows) === '[object Array]' && src.rows.length === 2){
      var r0 = num(src.rows[0], 0), r1 = num(src.rows[1], 0);
      if (r0 > 0 && r1 > 0) out.rows = [r0, r1];
    }
    if (src.subbars && typeof src.subbars === 'object'){
      if (SUB_LYRIC.indexOf(src.subbars.lyric) >= 0) out.subbars.lyric = src.subbars.lyric;
      if (SUB_MON.indexOf(src.subbars.monitor) >= 0) out.subbars.monitor = src.subbars.monitor;
    }
    return out;
  }
  function normCols(st){
    var t = st.tpl, c = st.cols || [], want = colCount(t);
    var def = TPL_COLS[t] || [0.5, 0.5];
    if (c.length !== want){
      if (want === 2 && c.length === 3) return [c[0], c[1] + c[2]];
      if (want === 3 && c.length === 2) return [c[0], c[1] * 0.66, c[1] * 0.34];
      return def.slice();
    }
    return c.slice();
  }
  function normRows(st){
    var r = st.rows || [0.5, 0.5];
    if (r.length !== 2 || !(r[0] > 0) || !(r[1] > 0)) return (TPL_ROWS[st.tpl] || [0.5, 0.5]).slice();
    return r.slice();
  }

  /* ---------- 迁移旧键（只读旧键，不删；迁移结果仅供偏好预览，默认不激活） ---------- */
  function migrateFromW9(){
    var out = defState();
    try{
      var w9 = JSON.parse(localStorage.getItem(OLD_W9) || 'null');
      if (w9 && typeof w9 === 'object'){
        ['land', 'port'].forEach(function(k){
          var s = w9[k];
          if (!s || typeof s !== 'object' || !s.show) return;
          var ord0 = (Object.prototype.toString.call(s.order) === '[object Array]') ? s.order : ['ctl', 'lyr', 'que'];
          var ord = [];
          ord0.forEach(function(x){
            var id = x === 'ctl' ? 'cover' : (x === 'lyr' ? 'lyric' : (x === 'que' ? 'queue' : ''));
            if (!id) return;
            var leg = B2LEG[id];
            if (s.show[leg] && ord.indexOf(id) < 0) ord.push(id);
          });
          if (!ord.length) ord = ['cover'];
          out[k].order = ord; out[k].n = ord.length;
          out[k].tpl = TPL_N[ord.length] || 'trio-col';
          if (ord.length === 3 && s.w && num(s.w.ctl, 0) > 0 && num(s.w.lyr, 0) > 0 && num(s.w.que, 0) > 0){
            var ws = ord.map(function(id){ return num(s.w[B2LEG[id]], 1); });
            var sum = ws.reduce(function(a, b){ return a + b; }, 0);
            if (sum > 0) out[k].cols = ws.map(function(w){ return Math.round(w / sum * 1000) / 1000; });
          }
        });
      }
      /* W54：旧 W18 监控台已删除 → 不再从旧状态键迁移 monitor 块（避免历史 open 状态把旧监控块塞回版式） */
    }catch(e){}
    return out;
  }
  function loadState(){
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (raw){
        var j = JSON.parse(raw);
        if (j && typeof j === 'object' && (j.land || j.port)){
          /* 仅当持久化里显式带 active:true（用户上次明确开启并保存）才自动恢复激活；
             历史脏持久化（无 active 字段）一律视为未激活，保持原 W6/W9 布局。 */
          return { v: 1, active: (j.active === true), land: sanitizeOrient(j.land), port: sanitizeOrient(j.port) };
        }
      }
    }catch(e){}
    var m = migrateFromW9();
    m.active = false;
    return m;
  }
  function save(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify(state)); }catch(e){}
  }

  var state = defState();
  var booted = false, applying = false, suspended = false, gridMounted = false;
  var lastVis = [], applyTimer = 0, popOpen = false;
  var preSnap = null;            /* 第一次上屏前拍摄的完整还原点（暂挂/恢复不重置，退出时消费并清空） */
  var nativeW9 = null;           /* 原始 W9 方法引用（内部同步只调它，绝不调被门面包裹后的方法） */
  var savedW9Fns = null;         /* 安装门面时被覆盖的原方法，卸载门面时写回 */

  function getNativeW9(){
    var w9 = window.__bmW9Card;
    if (!w9) return null;
    if (!nativeW9 && !w9.__bmW22){
      nativeW9 = {
        getState: w9.getState, setShow: w9.setShow, setOrder: w9.setOrder,
        apply: w9.apply, _sync: w9._sync, setTab: w9.setTab
      };
    }
    return nativeW9;
  }

  function isActive(){ var c = getCard(); return !!(c && c.getAttribute('data-bm-board')); }

  function blockEl(id){
    if (id === 'cover') return byId('bmW6Ctl');
    if (id === 'lyric') return byId('lyricBox');
    if (id === 'queue') return byId('bmW6Que');
    if (id === 'comments') return byId('bmW22CmWrap');
    if (id === 'monitor'){
      var mc = byId('bmW15Card'), card = getCard();
      return (mc && card && mc.parentNode === card) ? mc : null;
    }
    return null;
  }

  /* ---------- 顶栏按钮与面板 DOM（挂在 body / top-actions，绝不放进卡片） ---------- */
  function ensureTopButton(){
    if (byId('bmW22BoardBtn') && byId('bmW22BoardBtn').parentNode) return true;
    var ta = document.querySelector('.top-actions') || document.querySelector('.topbar .top-actions');
    if (!ta) return false;
    var b = document.createElement('button');
    b.type = 'button'; b.id = 'bmW22BoardBtn'; b.className = 'btn-ghost settings-btn bm-w22-board-btn';
    b.title = '布局·外观：首页模板分格、槽位互换、卡片统一外观与透明度（露出背景视频）';
    b.setAttribute('aria-haspopup', 'dialog');
    b.innerHTML = '<span class="ic w22p-ic" aria-hidden="true">\u25a6</span><span class="btn-label">布局·外观</span>';
    var anchor = byId('bmW10SetBtn') || byId('btnShare') || byId('btnHelp');
    if (anchor && anchor.parentNode === ta) ta.insertBefore(b, anchor); else ta.appendChild(b);
    return true;
  }
  function panelHtml(){
    var tpls = [['single', '单卡'], ['duo-h', '左右二分'], ['duo-v', '上下二分'], ['trio-col', '三列（现役三卡）'],
      ['trio-left', '三宫格·左一右二'], ['trio-right', '三宫格·右一左二'], ['trio-row', '三宫格·上一下二'], ['trio-top', '三宫格·上二下一'],
      ['grid2x2', '四宫格'], ['quad-col', '四列']];
    var h = '';
    h += '<div class="w22p-head"><b>\u25a6 布局 · 外观</b><span class="w22p-sub">选图标启用 · 下拉换槽位</span><button type="button" class="w22p-x" id="bmW22PopClose" title="关闭">\u00d7</button></div>';
    h += '<div class="w22p-body">';
    h += '<div class="w22p-sec"><div class="w22p-t">显示板块 <em>勾选显示几块（1\u20134）</em></div><div class="w22p-row">';
    BLOCKS.forEach(function(id){ h += '<button type="button" class="w22p-btn" data-bm22-panel="' + id + '">' + BLOCK_NAMES[id] + '</button>'; });
    h += '</div></div>';
    h += '<div class="w22p-sec"><div class="w22p-t">布局模板 <em>点图标直接套用</em></div><div class="w22p-tpls">';
    tpls.forEach(function(t){ h += '<button type="button" class="w22p-btn" data-bm22-tpl="' + t[0] + '">' + t[1] + '</button>'; });
    h += '</div></div>';
    h += '<div class="w22p-sec"><div class="w22p-t">每格放什么 <em>下拉互换板块，不改模板</em></div><div class="w22p-ord" id="bmW22OrderList"></div></div>';
    h += '<div class="w22p-sec"><div class="w22p-t">每块内容</div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">封面</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-content="cover" data-bm22-val="cover-only">仅封面</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="cover" data-bm22-val="cover-ops">展开互动</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="cover" data-bm22-val="pure-cover">纯封面</button></div></div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">歌词</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-content="lyric" data-bm22-val="full">完整</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="lyric" data-bm22-val="minimal">极简</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="lyric" data-bm22-val="large">大字号</button></div></div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">歌单</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-content="queue" data-bm22-val="now">当前歌单</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="queue" data-bm22-val="history">最近播放</button></div></div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">评论</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-content="comments" data-bm22-val="hot">热门</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="comments" data-bm22-val="new">最新</button></div></div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">监控</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-content="monitor" data-bm22-val="all">全部</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="monitor" data-bm22-val="log-only">只看日志</button>'
       + '<button type="button" class="w22p-btn" data-bm22-content="monitor" data-bm22-val="metrics">进度+指标</button></div></div>';
    h += '</div>';
    h += '<div class="w22p-sec"><div class="w22p-t">监控第四卡 · 二分方向 <em>拖卡内分隔线调比例，双击复位</em></div><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-split="none">整卡</button>'
       + '<button type="button" class="w22p-btn w22p-alt" data-bm22-split="h">左右二分</button>'
       + '<button type="button" class="w22p-btn w22p-alt" data-bm22-split="v">上下二分</button></div>'
       + '<p class="w22p-hint">左右二分：左=日志 / 右=进度+指标；上下二分：上=进度+指标 / 下=日志。</p></div>';
    h += '<div class="w22p-sec"><div class="w22p-t">子栏位置 <em>工具条可换到卡顶/卡底</em></div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">歌词条</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-sub="lyric:bottom">卡底</button>'
       + '<button type="button" class="w22p-btn" data-bm22-sub="lyric:top">卡顶</button></div></div>';
    h += '<div class="w22p-crow"><span class="w22p-clb">监控条</span><div class="w22p-row">'
       + '<button type="button" class="w22p-btn" data-bm22-sub="monitor:top">卡顶</button>'
       + '<button type="button" class="w22p-btn" data-bm22-sub="monitor:bottom">卡底</button>'
       + '<button type="button" class="w22p-btn" data-bm22-sub="monitor:compact">收起</button></div></div></div>';
    h += '<div class="w22p-sec"><div class="w22p-act">'
       + '<button type="button" class="w22p-btn w22p-primary" data-bm22-act="quad4" title="四宫格 + 监控自动展开为第四卡">四卡·含监控</button>'
       + '<button type="button" class="w22p-btn" data-bm22-act="auto">自动排布</button>'
       + '<button type="button" class="w22p-btn" data-bm22-act="reset" title="退出多板块并恢复原 W6/W9 布局">恢复默认</button></div>'
       + '<p class="w22p-hint">「恢复默认」退出多板块并完整还原原三卡布局。拖动分隔线可调列宽/行高。</p></div>';
    h += '</div>';
    return h;
  }
  function ensurePanelDom(){
    if (byId('bmW22BoardPop')) return;
    var pop = document.createElement('div');
    pop.id = 'bmW22BoardPop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', '首页布局与板块');
    pop.innerHTML = panelHtml();
    (document.body || document.documentElement).appendChild(pop);
  }

  /* ---------- 激活期才创建的板块辅助节点（退出/未激活全部拆除） ---------- */
  function ensureHosts(card){
    card = card || getCard();
    if (!card) return;
    for (var i = 1; i <= 2; i++){
      var sid = 'bmW22Sp' + i;
      if (!byId(sid)){
        var sp = document.createElement('div');
        sp.id = sid; sp.className = 'bm-bd-split bm-bd-spx';
        sp.title = '拖动调整列宽 / 行高（双击恢复默认）';
        card.appendChild(sp);
      }
    }
    /* W64：评论区已并入歌曲列表方块（同框横向分页），不再创建独立评论板块 #bmW22CmWrap */
    var mc = byId('bmW15Card');
    if (mc && !byId('bmW22MonMain')){
      var main = document.createElement('div');
      main.id = 'bmW22MonMain'; main.className = 'bm-bd-half bm-bd-main';
      var sub = document.createElement('div');
      sub.id = 'bmW22MonSub'; sub.className = 'bm-bd-half bm-bd-sub';
      var bar = document.createElement('div');
      bar.id = 'bmW22MonBar'; bar.className = 'bm-bd-splitbar';
      bar.title = '拖动调整监控二分比例（双击恢复 50%）';
      var prog = byId('bmW18Prog'), sys = byId('bmW18Sys'), term = byId('bmW15Body');
      if (prog) main.appendChild(prog);
      if (sys) main.appendChild(sys);
      if (term) sub.appendChild(term);
      var foot = mc.querySelector('.w18-foot');
      if (foot && foot.parentNode === mc){ mc.insertBefore(main, foot); mc.insertBefore(sub, foot); mc.insertBefore(bar, foot); }
      else { mc.appendChild(main); mc.appendChild(sub); mc.appendChild(bar); }
    }
    var tool = byId('bmW18Tool');
    if (tool && !byId('bmW22MonSplitSeg')){
      var seg = document.createElement('span');
      seg.className = 'w18-seg'; seg.id = 'bmW22MonSplitSeg';
      seg.setAttribute('role', 'group'); seg.setAttribute('aria-label', '监控板块二分方向');
      seg.innerHTML = '<span class="w18-seg-lb">二分</span>'
        + '<button type="button" class="w18-sbtn" data-bm22-split="none" title="监控整卡显示（不二分）">关</button>'
        + '<button type="button" class="w18-sbtn" data-bm22-split="h" title="左右二分：左=日志，右=进度+指标">左右</button>'
        + '<button type="button" class="w18-sbtn" data-bm22-split="v" title="上下二分：上=进度+指标，下=日志">上下</button>';
      var pause = byId('bmW18PauseBtn');
      if (pause && pause.parentNode === tool) tool.insertBefore(seg, pause); else tool.appendChild(seg);
    }
  }
  function syncW18Segs(inBoard){
    var tool = byId('bmW18Tool'); if (!tool) return;
    var segs = tool.querySelectorAll('.w18-seg');
    for (var i = 0; i < segs.length; i++){
      var s = segs[i]; if (s.id === 'bmW22MonSplitSeg') continue;
      var legacy = !!(s.querySelector('[data-w18-slot]') || s.querySelector('[data-w18-fit]'));
      setCls(s, 'bm-w22-hide', !!inBoard && legacy);
    }
    var my = byId('bmW22MonSplitSeg'); if (my) setCls(my, 'bm-w22-hide', !inBoard);
  }

  /* ---------- DOM 无损还原（零冗余 DOM 写；不动封面卡内部结构，不搬 #lyricBox 除非历史脏状态把它搬离了 .now-info） ---------- */
  function cmQueBody(){ var q = byId('bmW6Que'); return (q && q.querySelector('.bm-w6-body')) || q; }
  function restoreLyricHome(){
    var lb = byId('lyricBox'), card = getCard(); if (!lb || !card) return;
    var info = card.querySelector('.now-info'); if (!info || lb.parentNode === info) return;
    var ref = info.querySelector('.now-actions');
    try{ info.insertBefore(lb, ref || null); }catch(e){ try{ info.appendChild(lb); }catch(e2){} }
  }
  function moveCmHostBack(){
    var cmHost = byId('bmW6CmHost'); if (!cmHost) return;
    var qb = cmQueBody(); if (!qb) return;
    /* W64：分体覆盖模式下评论宿主由同框分页层放在 #bm64SplitWrap 里，画板还原时不要抢回 */
    if (window.__bm64Active && window.__bm64Active() && window.__bm64Mode && window.__bm64Mode() === 'split') return;
    var ref = null;
    if (preSnap && preSnap.cmHome && preSnap.cmHome.next && preSnap.cmHome.next.parentNode === qb) ref = preSnap.cmHome.next;
    if (cmHost.parentNode !== qb || (ref && cmHost.nextSibling !== ref)){
      try{ qb.insertBefore(cmHost, ref); }catch(e){ try{ qb.appendChild(cmHost); }catch(e2){} }
    }
  }
  function normalizeCmDrawer(){
    var card = getCard(), dr = byId('cmDrawer');
    if (!card || !dr) return;
    if (!card.classList.contains('bm-w6-ws') && dr.parentNode !== document.body){
      if (dr.getAttribute('data-bm-w6-dock') === '1' || dr.parentNode === byId('bmW6CmHost')){
        try{
          dr.removeAttribute('data-bm-w6-dock');
          var ct = byId('cmToast');
          if (ct && ct.parentNode === document.body) document.body.insertBefore(dr, ct);
          else document.body.appendChild(dr);
        }catch(e){}
      }
    }
  }
  function unwrapMon(){
    var main = byId('bmW22MonMain'), sub = byId('bmW22MonSub'), bar = byId('bmW22MonBar');
    if (main || sub || bar){
      var mc = byId('bmW15Card'), foot = mc ? mc.querySelector('.w18-foot') : null;
      if (mc && foot && foot.parentNode === mc){
        ['bmW18Prog', 'bmW18Sys', 'bmW15Body'].forEach(function(id){
          var el = byId(id);
          if (el){ try{ mc.insertBefore(el, foot); }catch(e){} }
        });
      }
      rmNode(main); rmNode(sub); rmNode(bar);
    }
  }
  function clearMonAttrs(mc){
    if (!mc) return;
    delAttr(mc, 'data-bm-splitmode'); delAttr(mc, 'data-bm-subbar'); delAttr(mc, 'data-bm-content');
    delVar(mc, '--bm-f1'); delVar(mc, '--bm-f2');
  }
  function restoreGridDom(){
    restoreLyricHome();
    moveCmHostBack();
    rmNode(byId('bmW22CmWrap'));
    rmNode(byId('bmW22Sp1'));
    rmNode(byId('bmW22Sp2'));
    unwrapMon();
    rmNode(byId('bmW22MonSplitSeg'));
    var tool = byId('bmW18Tool');
    if (tool){
      var segs = tool.querySelectorAll('.w18-seg');
      for (var i = 0; i < segs.length; i++) setCls(segs[i], 'bm-w22-hide', false);
    }
    var card = getCard(), body = document.body;
    if (card){
      delAttr(card, 'data-bm-board'); delAttr(card, 'data-bm-orient');
      delVar(card, '--bm-bc1'); delVar(card, '--bm-bc2'); delVar(card, '--bm-bc3'); delVar(card, '--bm-br1'); delVar(card, '--bm-br2');
    }
    if (body){ delAttr(body, 'data-bm22-board'); setCls(body, 'bm-bd-drag', false); }
    ['bmW6Ctl', 'lyricBox', 'bmW6Que', 'bmW15Card'].forEach(function(id){
      var el = byId(id); if (!el) return;
      setCls(el, 'w22-off', false); setCls(el, 'bm-bd-dragging', false); setCls(el, 'bm-bd-drop', false);
      delAttr(el, 'data-bm-slot-on');
      if (id !== 'bmW15Card'){
        delAttr(el, 'data-bm-content'); delAttr(el, 'data-bm-subbar'); delAttr(el, 'data-bm-splitmode');
        delVar(el, '--bm-f1'); delVar(el, '--bm-f2');
      } else {
        clearMonAttrs(el);
      }
      delVar(el, '--bm-slot'); delVar(el, '--bm-ord');
    });
    try{
      var offs = document.querySelectorAll('.w22-off');
      for (var j = 0; j < offs.length; j++) offs[j].classList.remove('w22-off');
    }catch(e){}
    normalizeCmDrawer();
    gridMounted = false; lastVis = [];
  }

  /* ---------- 激活前状态快照（W9 / W18 / LS / 页签 / 评论开合） ---------- */
  function capturePreState(card){
    var w9 = getNativeW9() || window.__bmW9Card;
    var cmHost = byId('bmW6CmHost');
    var ctl = byId('bmW6Ctl');
    var w9st = null;
    try{ if (w9 && w9.getState) w9st = clone(w9.getState()); }catch(e){}
    return {
      w9Raw: lsRaw(OLD_W9), w9State: w9st,
      w6Raw: lsRaw(OLD_W6),
      cmHome: cmHost ? { p: cmHost.parentNode, next: cmHost.nextSibling } : null,
      ctlReveal: ctl ? ctl.classList.contains('c9-reveal') : null,
      qTab: (byId('tabHistory') && byId('tabHistory').classList.contains('active')) ? 'history' : 'now',
      cmTab: (byId('cmTabNew') && (byId('cmTabNew').classList.contains('on') || byId('cmTabNew').classList.contains('active'))) ? 'new' : 'hot',
      cmOpen: !!(document.body && document.body.classList.contains('cm-open'))
    };
  }
  function restoreW9Only(){
    var w9 = window.__bmW9Card, nw = getNativeW9();
    if (!w9 || !nw || !preSnap || !preSnap.w9State) return;
    try{
      var key = orientKey();
      var ps = preSnap.w9State[key] || preSnap.w9State.land;
      if (nw.setShow && ps.show) nw.setShow.call(w9, ps.show);
      if (nw.setOrder && ps.order) nw.setOrder.call(w9, ps.order);
    }catch(e){}
  }

  /* ---------- __bmW9Card 门面：只在网格生效期间安装，退出/暂挂立即恢复原方法 ---------- */
  function syncW9State(st, key){
    var w9 = window.__bmW9Card, nw = getNativeW9();
    if (!w9 || !nw || !nw.setShow) return;
    var ord = st.order.slice(0, st.n);
    var show = { ctl: ord.indexOf('cover') >= 0, lyr: ord.indexOf('lyric') >= 0, que: ord.indexOf('queue') >= 0 };
    if (!show.ctl && !show.lyr && !show.que) return;
    try{
      var cur = nw.getState ? (nw.getState.call(w9) || {}) : {};
      var cs = cur[key] || {};
      var diff = false;
      ['ctl', 'lyr', 'que'].forEach(function(k){ if (!!(cs.show && cs.show[k]) !== show[k]) diff = true; });
      if (diff) nw.setShow.call(w9, show);
      var want = [];
      ord.forEach(function(id){ var leg = B2LEG[id]; if (leg && want.indexOf(leg) < 0) want.push(leg); });
      ['ctl', 'lyr', 'que'].forEach(function(k){ if (want.indexOf(k) < 0) want.push(k); });
      if (want.length === 3 && want.join(',') !== (cs.order || []).join(',') && nw.setOrder) nw.setOrder.call(w9, want);
    }catch(e){}
  }
  function installFacade(){
    var w9 = window.__bmW9Card;
    if (!w9 || w9.__bmW22) return;
    getNativeW9();
    savedW9Fns = {
      toggleShow: w9.toggleShow, setShow: w9.setShow, setOrder: w9.setOrder,
      autoArrange: w9.autoArrange, reset: w9.reset, resetWeights: w9.resetWeights, apply: w9.apply
    };
    w9.__bmW22 = true;
    w9.toggleShow = function(id){
      var bid = id === 'ctl' ? 'cover' : (id === 'lyr' ? 'lyric' : (id === 'que' ? 'queue' : (BLOCKS.indexOf(id) >= 0 ? id : '')));
      if (!bid) return;
      var has = state[orientKey()].order.indexOf(bid) >= 0;
      setPanel(bid, !has);
    };
    w9.setShow = function(map){
      if (!map || typeof map !== 'object') return;
      /* W25-UI（C10）：外部显隐请求只同步板块可见成员，锁死当前模板不被顺带改掉 */
      var keepKey = orientKey(), keepTpl = state[keepKey].tpl;
      ['ctl', 'lyr', 'que'].forEach(function(k){
        if (typeof map[k] !== 'boolean') return;
        var bid = k === 'ctl' ? 'cover' : (k === 'lyr' ? 'lyric' : 'queue');
        var has = state[orientKey()].order.indexOf(bid) >= 0;
        if (map[k] !== has) togglePanel(bid);
      });
      if (TPL_CAP[keepTpl]) state[orientKey()].tpl = keepTpl;
      save(); applyNow();
    };
    w9.setOrder = function(arr){
      if (Object.prototype.toString.call(arr) !== '[object Array]') return;
      var st = state[orientKey()];
      var mapped = arr.map(function(x){ return x === 'ctl' ? 'cover' : (x === 'lyr' ? 'lyric' : (x === 'que' ? 'queue' : x)); });
      var rest = st.order.filter(function(id){ return mapped.indexOf(id) < 0 && id !== 'cover' && id !== 'lyric' && id !== 'queue'; });
      setOrder(mapped.concat(rest));
    };
    w9.autoArrange = function(){ autoArrange(); };
    w9.reset = function(){ reset(); };
    w9.resetWeights = function(){ resetRatios(); };
    w9.apply = function(){ applyNow(); };
  }
  function uninstallFacade(){
    var w9 = window.__bmW9Card;
    if (!w9 || !w9.__bmW22) return;
    if (savedW9Fns){
      Object.keys(savedW9Fns).forEach(function(k){ if (typeof savedW9Fns[k] === 'function') w9[k] = savedW9Fns[k]; });
    }
    try{ delete w9.__bmW22; }catch(e){ w9.__bmW22 = false; }
    savedW9Fns = null;
  }

  /* ---------- 内容变体 ---------- */
  function ensureCommentsOn(){
    try{
      if (window.__bm35CmRestoring) return;
      if (!document.body || document.body.classList.contains('cm-open')) return;
      var main = window.__bmMain;
      var hasSong = !!(main && main.curKey) || document.body.classList.contains('has-song');
      if (!hasSong) return;
      if (typeof window.cmOpenDrawer === 'function') window.cmOpenDrawer();
      /* W35：由评论列布局自动拉起的评论区视作已钉住，点底部「评论」按钮即可直接收起（否则第一次点击只会改钉住状态） */
      try{ if (document.body.classList.contains('cm-open') && typeof window.cmSetPinState === 'function') window.cmSetPinState(true); }catch(e){}
    }catch(e){}
  }
  function applyContentTabs(st){
    try{
      var h = byId('tabHistory'), qq = byId('tabQueue');
      if (h && qq){
        if (st.content.queue === 'history'){ if (!h.classList.contains('active')) h.click(); }
        else if (!qq.classList.contains('active')) qq.click();
      }
    }catch(e){}
    try{
      var tb = byId(st.content.comments === 'new' ? 'cmTabNew' : 'cmTabHot');
      if (tb && !(tb.classList.contains('on') || tb.classList.contains('active'))) tb.click();
    }catch(e){}
  }
  function applyContent(st, vis){
    var ctl = byId('bmW6Ctl'), lb = byId('lyricBox'), qu = byId('bmW6Que'), wrap = byId('bmW22CmWrap'), mc = byId('bmW15Card');
    if (ctl) setAttr(ctl, 'data-bm-content', st.content.cover);
    if (lb){ setAttr(lb, 'data-bm-content', st.content.lyric); setAttr(lb, 'data-bm-subbar', st.subbars.lyric); }
    if (qu) setAttr(qu, 'data-bm-content', st.content.queue);
    if (wrap) setAttr(wrap, 'data-bm-content', st.content.comments);
    if (mc && vis.indexOf('monitor') >= 0){
      var sp = st.split.monitor || {};
      var mode = SPLIT_MODES.indexOf(sp.mode) >= 0 ? sp.mode : 'none';
      setAttr(mc, 'data-bm-splitmode', mode);
      setAttr(mc, 'data-bm-subbar', st.subbars.monitor);
      setAttr(mc, 'data-bm-content', st.content.monitor);
      var r = clamp(num(sp.ratio, 0.5), 0.3, 0.7);
      setVar(mc, '--bm-f1', String(Math.round(r * 1000) / 1000));
      setVar(mc, '--bm-f2', String(Math.round((1 - r) * 1000) / 1000));
    } else if (mc){ clearMonAttrs(mc); }
    if (vis.length) applyContentTabs(st);
  }
  function enforceCoverReveal(){
    if (!state.active || !isActive()) return;
    var ctl = byId('bmW6Ctl'); if (!ctl) return;
    var c = state[orientKey()].content.cover;
    var has = ctl.classList.contains('c9-reveal');
    if (c === 'cover-ops'){
      if (!has){
        ctl.classList.add('c9-reveal');
        try{ var nw = getNativeW9(); if (nw && nw.apply) nw.apply.call(window.__bmW9Card); }catch(e){}
      }
    } else if (c === 'pure-cover'){
      if (has){
        ctl.classList.remove('c9-reveal');
        try{ var nw2 = getNativeW9(); if (nw2 && nw2.apply) nw2.apply.call(window.__bmW9Card); }catch(e){}
      }
    }
  }

  function pickTpl(tpl, n, w, key){
    if (key === 'port') return 'stack';
    if (n <= 1) return 'single';
    if (n === 2) return (tpl === 'duo-v') ? 'duo-v' : 'duo-h';
    if (n === 3) return (tpl === 'trio-row' || tpl === 'trio-left' || tpl === 'trio-right' || tpl === 'trio-top') ? tpl : 'trio-col';
    /* W25-UI：四列在 >=960px 横屏即可四列呈现，避免图标亮四列画面却是四宫格 */
    if (tpl === 'quad-col' && w >= 960) return 'quad-col';
    return 'grid2x2';
  }

  /* ---------- 退出 / 暂挂（完整还原） ---------- */
  function exitBoardToNative(){
    uninstallFacade();
    restoreGridDom();
    if (preSnap){
      var ps = preSnap;
      try{
        if (!ps.cmOpen && document.body.classList.contains('cm-open') && typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer();
        else if (ps.cmOpen && !document.body.classList.contains('cm-open') && typeof window.cmOpenDrawer === 'function') window.cmOpenDrawer();
      }catch(e){}
      try{
        var h = byId('tabHistory'), q = byId('tabQueue');
        if (h && q){
          if (ps.qTab === 'history' && !h.classList.contains('active')) h.click();
          else if (ps.qTab === 'now' && !q.classList.contains('active')) q.click();
        }
        var tb = byId(ps.cmTab === 'new' ? 'cmTabNew' : 'cmTabHot');
        if (tb && !(tb.classList.contains('on') || tb.classList.contains('active'))) tb.click();
      }catch(e){}
      var ctl = byId('bmW6Ctl');
      if (ctl && ps.ctlReveal !== null){
        if (ctl.classList.contains('c9-reveal') !== ps.ctlReveal){
          setCls(ctl, 'c9-reveal', ps.ctlReveal);
          try{ var nw0 = getNativeW9(); if (nw0 && nw0.apply) nw0.apply.call(window.__bmW9Card); }catch(e){}
        }
      }
      var w9 = window.__bmW9Card, nw = getNativeW9();
      try{
        if (w9 && nw && ps.w9State){
          var key = orientKey(), st = ps.w9State[key] || ps.w9State.land;
          if (nw.setShow && st.show) nw.setShow.call(w9, st.show);
          if (nw.setOrder && st.order) nw.setOrder.call(w9, st.order);
          if (nw.apply) nw.apply.call(w9);
        }
      }catch(e){}
      try{ if (window.__bmW6Ws && window.__bmW6Ws._sync) window.__bmW6Ws._sync(); }catch(e){}
      try{ if (w9 && nw && nw._sync) nw._sync.call(w9); }catch(e){}
      /* 最后恢复持久化原文，确保 bm_w9_card_layout_v2 / bm_w6_card_layout_v1 等零漂移（W54：旧监控台状态键已退役，不再回写） */
      lsRestore(OLD_W9, ps.w9Raw);
      lsRestore(OLD_W6, ps.w6Raw);
      preSnap = null;
    }
    normalizeCmDrawer();
    suspended = false; gridMounted = false; lastVis = [];
    syncBtnLabel();
  }
  function suspendGrid(card){
    var had = gridMounted;
    restoreGridDom();
    uninstallFacade();
    if (had && preSnap) restoreW9Only();
    suspended = true; gridMounted = false; lastVis = [];
    syncBtnLabel();
  }

  /* ---------- 主应用（仅 state.active === true 时才可能上屏） ---------- */
  function apply(){
    var card = getCard();
    applying = true;
    try{
      if (!state.active){
        if (gridMounted || preSnap || byId('bmW22Sp1') || byId('bmW22CmWrap') || byId('bmW22MonMain') || (card && card.hasAttribute('data-bm-board'))){
          exitBoardToNative();
        }
        suspended = false; lastVis = [];
        syncBtnLabel();
        return;
      }
      if (!card || !card.classList.contains('bm-w6-ws')){ suspendGrid(card); return; }
      var body = document.body;
      if (body && (body.classList.contains('screensaver-mode') || body.classList.contains('bm-wp-mode') || body.classList.contains('bm-w15-fx'))){ suspendGrid(card); return; }
      var key = orientKey(card);
      if (key === 'port' && state.port.tpl !== state.land.tpl) state.port.tpl = state.land.tpl;
      var st = state[key];
      var ms = monState();
      var monInOrd = st.order.indexOf('monitor') >= 0;
      var monInAny = state.land.order.indexOf('monitor') >= 0 || state.port.order.indexOf('monitor') >= 0;
      /* W18 以旧方式停靠（两个方向都未把监控纳入板块）→ 暂挂网格，沿用原三卡 + W18 旧停靠。
         W25-UI（C1）：补上 ms.docked 条件——仅仅打开浮窗监控绝不再把宫格拆散。 */
      if (ms.open && ms.docked && !monInOrd && !monInAny){ suspendGrid(card); return; }

      if (!preSnap) preSnap = capturePreState(card);
      ensureHosts(card);
      installFacade();
      syncW9State(st, key);

      if (monInOrd && !ms.open) ensureMonOpen();
      ms = monState();

      var vis = [];
      for (var i = 0; i < st.order.length && i < st.n; i++){
        var id = st.order[i];
        if (id === 'monitor'){ if (ms.open && ms.docked) vis.push(id); continue; }
        /* W64：comments 已从 BLOCKS 移除，独立评论板块不再参与画板可见性/渲染 */
        if (byId(id === 'cover' ? 'bmW6Ctl' : (id === 'lyric' ? 'lyricBox' : 'bmW6Que'))) vis.push(id);
      }
      if (!monInOrd && monInAny && ms.open && ms.docked && vis.indexOf('monitor') < 0 && vis.length < 4) vis.push('monitor');
      if (!vis.length) vis = ['cover'];
      lastVis = vis;
      var w = window.innerWidth || 1280;
      var effTpl = pickTpl(st.tpl, vis.length, w, key);
      setAttr(card, 'data-bm-board', effTpl);
      setAttr(card, 'data-bm-orient', key);
      setAttr(document.body, 'data-bm22-board', '1');
      suspended = false; gridMounted = true;

      var bmap = { cover: 'bmW6Ctl', lyric: 'lyricBox', queue: 'bmW6Que', monitor: 'bmW15Card' };
      BLOCKS.forEach(function(bid){
        var el = byId(bmap[bid]); if (!el) return;
        var idx = vis.indexOf(bid);
        setCls(el, 'w22-off', idx < 0);
        if (idx >= 0){ setVar(el, '--bm-slot', SLOTS[idx] || 'a'); setVar(el, '--bm-ord', String(idx)); }
        else { delVar(el, '--bm-slot'); delVar(el, '--bm-ord'); }
      });
      var cmHost = byId('bmW6CmHost'), wrap = byId('bmW22CmWrap');
      if (wrap && cmHost && vis.indexOf('comments') >= 0){
        if (cmHost.parentNode !== wrap) wrap.appendChild(cmHost);
        var dr = byId('cmDrawer');
        if (dr && dr.parentNode !== cmHost) cmHost.appendChild(dr);
        ensureCommentsOn();
      } else if (cmHost && cmHost.parentNode === wrap){
        moveCmHostBack();
      }
      var cols = normCols(st), rows = normRows(st);
      if (effTpl === 'trio-col'){
        setVar(card, '--bm-bc1', fr(cols[0])); setVar(card, '--bm-bc2', fr(cols[1])); setVar(card, '--bm-bc3', fr(cols[2]));
      } else if (effTpl === 'quad-col' || effTpl === 'single' || effTpl === 'stack'){
        delVar(card, '--bm-bc1'); delVar(card, '--bm-bc2'); delVar(card, '--bm-bc3');
      } else {
        setVar(card, '--bm-bc1', fr(cols[0])); setVar(card, '--bm-bc2', fr(cols[1]));
        delVar(card, '--bm-bc3');
      }
      setVar(card, '--bm-br1', fr(rows[0])); setVar(card, '--bm-br2', fr(rows[1]));
      var spm = SPX[effTpl] || ['', ''];
      var sp1 = byId('bmW22Sp1'), sp2 = byId('bmW22Sp2');
      if (sp1){ setCls(sp1, 'bm-bd-spx', spm[0] === 'x'); setCls(sp1, 'bm-bd-spy', spm[0] === 'y'); }
      if (sp2){ setCls(sp2, 'bm-bd-spx', spm[1] === 'x'); setCls(sp2, 'bm-bd-spy', spm[1] === 'y'); }
      applyContent(st, vis);
      syncW18Segs(vis.indexOf('monitor') >= 0);
      enforceCoverReveal();
      if (monInOrd && ms.open && !ms.docked) scheduleApply(160);
      syncBtnLabel();
    } finally {
      setTimeout(function(){ applying = false; }, 0);
    }
  }
  function scheduleApply(delay){
    if (applyTimer) return;
    applyTimer = setTimeout(function(){
      applyTimer = 0;
      if (applying || !state.active) return;
      applyNow();
    }, delay == null ? 60 : delay);
  }
  function applyNow(){ try{ apply(); }catch(e){} try{ syncPanelUi(); }catch(e){} }

  function ensurePreSnap(){
    if (preSnap) return;
    var card = getCard();
    if (card && card.classList.contains('bm-w6-ws')) preSnap = capturePreState(card);
  }

  /* ---------- 状态变更（只有明确选择模板 / 板块 / 四卡 / 排布才激活 state.active） ---------- */
  function setN(n){
    n = clampInt(n, 1, 4);
    var st = state[orientKey()];
    state.active = true;
    ensurePreSnap();
    if (n !== st.order.length || st.n !== n){
      var ord = st.order.slice(0, n);
      var fi = 0;
      while (ord.length < n && fi < FILL.length){ var id = FILL[fi++]; if (ord.indexOf(id) < 0) ord.push(id); }
      st.order = ord; st.n = ord.length;
      if (TPL_CAP[st.tpl] !== st.n){
        st.tpl = TPL_N[st.n] || st.tpl;
        if (colCount(st.tpl) !== (st.cols || []).length) st.cols = (TPL_COLS[st.tpl] || [0.5, 0.5]).slice();
      }
    }
    if (ordHas(st, 'monitor')) ensureMonOpen();
    save(); applyNow();
  }
  function ordHas(st, id){ return st.order.indexOf(id) >= 0; }
  function setTpl(name){
    if (!TPL_CAP[name]) return;
    state.active = true;
    ensurePreSnap();
    var key = orientKey(), st = state[key], cap = TPL_CAP[name];
    var ord = st.order.slice(0, cap);
    var fi = 0;
    /* W25-UI：保持现有槽位顺序，只在缺格时按 FILL_AUTO 补齐（monitor 最后，不无故弹监控） */
    while (ord.length < cap && fi < FILL_AUTO.length){ var id = FILL_AUTO[fi++]; if (ord.indexOf(id) < 0) ord.push(id); }
    st.cols = (TPL_COLS[name] || [0.5, 0.5]).slice();
    st.rows = (TPL_ROWS[name] || [0.5, 0.5]).slice();
    st.tpl = name; st.order = ord; st.n = ord.length;
    state.active = true;
    if (ord.indexOf('monitor') >= 0) ensureMonOpen(); else closeMonIfIdle(ord);
    save(); applyNow();
  }
  function setOrder(arr, keepTpl){
    if (Object.prototype.toString.call(arr) !== '[object Array]') return;
    var key = orientKey(), st = state[key], ord = [];
    arr.forEach(function(id){ if (BLOCKS.indexOf(id) >= 0 && ord.indexOf(id) < 0 && ord.length < 4) ord.push(id); });
    if (!ord.length) return;
    state.active = true;
    ensurePreSnap();
    st.order = ord; st.n = ord.length;
    if (!keepTpl && TPL_CAP[st.tpl] !== st.n){
      st.tpl = TPL_N[st.n] || st.tpl;
      if (colCount(st.tpl) !== (st.cols || []).length) st.cols = (TPL_COLS[st.tpl] || [0.5, 0.5]).slice();
    }
    state.active = true;
    if (ord.indexOf('monitor') >= 0) ensureMonOpen(); else closeMonIfIdle(ord);
    save(); applyNow();
  }
  function togglePanel(id){
    if (BLOCKS.indexOf(id) < 0) return;
    var key = orientKey(), st = state[key];
    state.active = true;
    ensurePreSnap();
    var i = st.order.indexOf(id);
    if (i >= 0){
      if (st.order.length <= 1) { save(); applyNow(); return; }
      st.order.splice(i, 1); st.n = st.order.length;
      if (TPL_CAP[st.tpl] !== st.n){
        st.tpl = TPL_N[st.n] || 'trio-col';
        if (colCount(st.tpl) !== (st.cols || []).length) st.cols = (TPL_COLS[st.tpl] || [0.5, 0.5]).slice();
      }
      if (id === 'comments'){ try{ if (document.body.classList.contains('cm-open') && typeof window.cmCloseDrawer === 'function') window.cmCloseDrawer(); }catch(e){} }
      if (id === 'monitor') closeMonIfIdle(st.order);
    } else {
      if (st.order.length >= 4) st.order.pop();
      st.order.push(id); st.n = st.order.length;
      if (TPL_CAP[st.tpl] < st.n){
        st.tpl = TPL_N[st.n] || st.tpl;
        if (colCount(st.tpl) !== (st.cols || []).length) st.cols = (TPL_COLS[st.tpl] || [0.5, 0.5]).slice();
      }
      if (st.order.indexOf('monitor') >= 0) ensureMonOpen(); else closeMonIfIdle(st.order);
    }
    save(); applyNow();
  }
  function setPanel(id, on){
    if (BLOCKS.indexOf(id) < 0) return;
    var has = state[orientKey()].order.indexOf(id) >= 0;
    if (on == null) on = !has;
    if (!!on !== has) togglePanel(id);
    else if (on){ state.active = true; save(); applyNow(); }
  }
  function moveOrder(id, dir){
    var st = state[orientKey()];
    var i = st.order.indexOf(id); if (i < 0) return;
    var j = i + (dir < 0 ? -1 : 1);
    if (j < 0 || j >= st.order.length) return;
    var t = st.order[i]; st.order[i] = st.order[j]; st.order[j] = t;
    state.active = true;
    save(); applyNow();
  }
  function setContent(id, val){
    if (!CONTENT_OPTS[id] || CONTENT_OPTS[id].indexOf(val) < 0) return;
    state[orientKey()].content[id] = val;
    if (id === 'cover' && val === 'cover-only' && state.active){
      var ctl = byId('bmW6Ctl');
      if (ctl && ctl.classList.contains('c9-reveal')){
        ctl.classList.remove('c9-reveal');
        try{ var nw = getNativeW9(); if (nw && nw.apply) nw.apply.call(window.__bmW9Card); }catch(e){}
      }
    }
    save(); applyNow();
  }
  function setSplit(id, mode, ratio){
    if (String(id) !== 'monitor') return;
    var st = state[orientKey()];
    if (mode != null){ if (SPLIT_MODES.indexOf(mode) < 0) return; st.split.monitor.mode = mode; }
    if (ratio != null) st.split.monitor.ratio = clamp(num(ratio, 0.5), 0.3, 0.7);
    save(); applyNow();
  }
  function setSubbar(which, pos){
    var st = state[orientKey()];
    if (which === 'lyric' && SUB_LYRIC.indexOf(pos) >= 0) st.subbars.lyric = pos;
    else if (which === 'monitor' && SUB_MON.indexOf(pos) >= 0) st.subbars.monitor = pos;
    else return;
    save(); applyNow();
  }
  function resetRatios(){
    var st = state[orientKey()];
    st.cols = (TPL_COLS[st.tpl] || [0.5, 0.5]).slice();
    st.rows = (TPL_ROWS[st.tpl] || [0.5, 0.5]).slice();
    save(); applyNow();
  }
  function setRatios(cols, rows){
    var st = state[orientKey()];
    if (Object.prototype.toString.call(cols) === '[object Array]'){
      var c = [];
      cols.forEach(function(v){ var x = num(v, 0); if (x > 0) c.push(Math.round(x * 1000) / 1000); });
      if (c.length >= 2) st.cols = c;
    }
    if (Object.prototype.toString.call(rows) === '[object Array]' && rows.length === 2){
      var r0 = num(rows[0], 0), r1 = num(rows[1], 0);
      if (r0 > 0 && r1 > 0) st.rows = [Math.round(r0 * 1000) / 1000, Math.round(r1 * 1000) / 1000];
    }
    save(); applyNow();
  }
  function autoArrange(){
    var st = state[orientKey()];
    st.tpl = 'grid2x2';
    st.order = ['cover', 'lyric', 'queue', 'monitor']; st.n = 4;
    st.cols = (TPL_COLS[st.tpl] || [0.5, 0.5]).slice();
    st.rows = (TPL_ROWS[st.tpl] || [0.5, 0.5]).slice();
    state.active = true;
    ensurePreSnap();
    ensureMonOpen();
    save(); applyNow();
  }
  function reset(){
    /* W23：恢复默认 = 退出多板块并完整还原原 W6/W9 布局（不是再套一个三列网格） */
    state = defState();
    state.active = false;
    closeBoardPop();
    save();
    exitBoardToNative();
    applyNow();
  }
  function deactivate(){
    state.active = false;
    save();
    exitBoardToNative();
    applyNow();
  }
  function activate(){
    state.active = true;
    save();
    applyNow();
  }
  function doAction(a){
    if (a === 'quad4'){
      var st = state[orientKey()];
      st.order = ['cover', 'lyric', 'queue', 'monitor']; st.n = 4; st.tpl = 'grid2x2';
      st.cols = TPL_COLS['grid2x2'].slice(); st.rows = [0.5, 0.5];
      state.active = true;
      ensurePreSnap();
      ensureMonOpen(); save(); applyNow();
    } else if (a === 'auto'){ autoArrange(); }
    else if (a === 'reset'){ reset(); }
  }

  /* ---------- 面板 ---------- */
  function openBoardPop(){
    ensurePanelDom();
    /* W25-UI：布局·外观面板与设置中心互斥，避免右侧两个面板叠开 */
    try{ if (window.__bmW14S && typeof window.__bmW14S.close === 'function') window.__bmW14S.close(); }catch(_e){}
    var p = byId('bmW22BoardPop'); if (!p) return;
    p.classList.add('on'); popOpen = true; setCls(byId('bmW22BoardBtn'), 'on', true); syncPanelUi();
  }
  function closeBoardPop(){ var p = byId('bmW22BoardPop'); if (p){ p.classList.remove('on'); p.classList.remove('w22p-transient'); } popOpen = false; setCls(byId('bmW22BoardBtn'), 'on', false); }
  var transientTimer = 0;
  function transientHidePop(){
    var p = byId('bmW22BoardPop'); if (!p || !popOpen) return;
    p.classList.add('w22p-transient');
    if (transientTimer) clearTimeout(transientTimer);
    transientTimer = setTimeout(function(){
      transientTimer = 0;
      var q = byId('bmW22BoardPop'); if (q) q.classList.remove('w22p-transient');
    }, 320);
  }
  function toggleBoardPop(){ if (popOpen) closeBoardPop(); else openBoardPop(); }
  function syncBtnLabel(){
    var btn = byId('bmW22BoardBtn'); if (!btn) return;
    btn.title = '布局·外观：首页模板分格、槽位互换、卡片统一外观与透明度';
    var lb = btn.querySelector('.btn-label'); if (!lb) return;
    var txt = '布局·外观';
    if (lb.textContent !== txt) lb.textContent = txt;
  }
  function swapSlotTo(slotIdx, newId){
    var st = state[orientKey()];
    slotIdx = clampInt(slotIdx, 0, Math.max(0, st.order.length - 1));
    if (BLOCKS.indexOf(newId) < 0 || !st.order.length) return;
    var next = st.order.slice();
    if (slotIdx >= next.length || next[slotIdx] === newId) return;
    var j = next.indexOf(newId);
    /* 目标板块已在另一格 → 两格内容互换位置（长度不变，模板原样保留） */
    if (j >= 0){ var t = next[slotIdx]; next[slotIdx] = next[j]; next[j] = t; }
    else { next[slotIdx] = newId; }
    setOrder(next, true);
  }
  function syncPanelUi(){
    syncBtnLabel();
    var pop = byId('bmW22BoardPop'); if (!pop) return;
    var st = state[orientKey()];
    var cardEl = getCard();
    var realTpl = (state.active && !suspended && cardEl && cardEl.getAttribute('data-bm-board')) ? cardEl.getAttribute('data-bm-board') : '';
    var wantTplHi = realTpl || st.tpl;
    var i, b, els;
    els = pop.querySelectorAll('[data-bm22-panel]');
    for (i = 0; i < els.length; i++){ b = els[i]; setCls(b, 'on', st.order.indexOf(b.getAttribute('data-bm22-panel')) >= 0); }
    els = pop.querySelectorAll('[data-bm22-tpl]');
    for (i = 0; i < els.length; i++){ b = els[i]; setCls(b, 'on', wantTplHi === b.getAttribute('data-bm22-tpl')); }
    els = pop.querySelectorAll('[data-bm22-content]');
    for (i = 0; i < els.length; i++){ b = els[i]; setCls(b, 'on', st.content[b.getAttribute('data-bm22-content')] === b.getAttribute('data-bm22-val')); }
    els = pop.querySelectorAll('[data-bm22-split]');
    for (i = 0; i < els.length; i++){ b = els[i]; if (b.closest('#bmW22MonSplitSeg')) continue; setCls(b, 'on', st.split.monitor.mode === b.getAttribute('data-bm22-split')); }
    els = pop.querySelectorAll('[data-bm22-sub]');
    for (i = 0; i < els.length; i++){
      b = els[i]; var pr = String(b.getAttribute('data-bm22-sub')).split(':');
      setCls(b, 'on', st.subbars[pr[0]] === pr[1]);
    }
    var seg = byId('bmW22MonSplitSeg');
    if (seg){
      var sb = seg.querySelectorAll('[data-bm22-split]');
      for (i = 0; i < sb.length; i++) setCls(sb[i], 'on', st.split.monitor.mode === sb[i].getAttribute('data-bm22-split'));
    }
    var box = byId('bmW22OrderList');
    if (box){
      var sig = 'w25slot2|' + orientKey() + '|' + st.order.slice(0, st.n).join(',');
      if (box.__sig !== sig){
        box.__sig = sig;
        var nums = ['\u2460', '\u2461', '\u2462', '\u2463'], h = '';
        st.order.slice(0, st.n).forEach(function(id, idx){
          h += '<span class="w22p-orditem" data-bm22-ord="' + id + '"><b>' + nums[idx] + '</b>'
            + '<select class="w22p-slot-sel" data-bm22-slot-sel="' + idx + '" aria-label="第 ' + (idx + 1) + ' 格放置的板块" title="选择这一格放哪个板块；与其它格重复时自动互换，不改变宫格模板">';
          BLOCKS.forEach(function(bid){
            h += '<option value="' + bid + '"' + (bid === id ? ' selected' : '') + '>' + BLOCK_NAMES[bid] + '</option>';
          });
          h += '</select>'
            + '<button type="button" class="w22p-mini" data-bm22-mv="-1" data-bm22-id="' + id + '" title="前移"' + (idx === 0 ? ' disabled' : '') + '>\u2191</button>'
            + '<button type="button" class="w22p-mini" data-bm22-mv="1" data-bm22-id="' + id + '" title="后移"' + (idx === st.order.length - 1 ? ' disabled' : '') + '>\u2193</button>'
            + '<button type="button" class="w22p-mini w22p-rm" data-bm22-rm="' + id + '" title="隐藏此板块">\u00d7</button></span>';
        });
        box.innerHTML = h;
      }
    }
  }

  /* ---------- 点击 / 拖动 / 复位 ---------- */
  function onClick(e){
    var t = e && e.target; if (!t || !t.closest) return;
    if (t.closest('#bmW22BoardBtn')){
      e.preventDefault(); try{ e.stopImmediatePropagation(); }catch(_){ try{ e.stopPropagation(); }catch(__){} }
      if (window.__bmCardsUIW24 && typeof window.__bmCardsUIW24.togglePanel === 'function'){
        window.__bmCardsUIW24.togglePanel({ closeSettings: true });
      } else {
        toggleBoardPop();
      }
      return;
    }
    var pop = byId('bmW22BoardPop');
    if (pop && pop.contains(t)){
      try{ e.stopPropagation(); }catch(_){}
      var rm = t.closest('[data-bm22-rm]');
      if (rm){ if (!rm.disabled) togglePanel(rm.getAttribute('data-bm22-rm')); return; }
      var p = t.closest('[data-bm22-panel]'); if (p){ togglePanel(p.getAttribute('data-bm22-panel')); return; }
      var tp = t.closest('[data-bm22-tpl]'); if (tp){ setTpl(tp.getAttribute('data-bm22-tpl')); return; }
      if (t.closest('[data-bm22-slot-sel]')) return;
      var mv = t.closest('[data-bm22-mv]');
      if (mv){ if (!mv.disabled) moveOrder(mv.getAttribute('data-bm22-id'), parseInt(mv.getAttribute('data-bm22-mv'), 10)); return; }
      var ct = t.closest('[data-bm22-content]'); if (ct){ setContent(ct.getAttribute('data-bm22-content'), ct.getAttribute('data-bm22-val')); return; }
      var sp = t.closest('[data-bm22-split]'); if (sp){ setSplit('monitor', sp.getAttribute('data-bm22-split')); return; }
      var sbb = t.closest('[data-bm22-sub]');
      if (sbb){ var pr = String(sbb.getAttribute('data-bm22-sub')).split(':'); setSubbar(pr[0], pr[1]); return; }
      var ac = t.closest('[data-bm22-act]'); if (ac){ doAction(ac.getAttribute('data-bm22-act')); return; }
      if (t.closest('#bmW22PopClose')){ closeBoardPop(); return; }
      return;
    }
    var segb = t.closest('#bmW22MonSplitSeg [data-bm22-split]');
    if (segb && isActive()){ e.preventDefault(); try{ e.stopPropagation(); }catch(_){} setSplit('monitor', segb.getAttribute('data-bm22-split')); return; }
    var lgb = t.closest('[data-c9-show]');
    if (lgb && isActive()){
      e.preventDefault(); try{ e.stopPropagation(); }catch(_){}
      var cid = lgb.getAttribute('data-c9-show');
      var bid = cid === 'ctl' ? 'cover' : (cid === 'lyr' ? 'lyric' : (cid === 'que' ? 'queue' : ''));
      if (bid) togglePanel(bid);
      return;
    }
    if (pop && pop.classList.contains('on') && e.isTrusted && !(t.closest && t.closest('#stage'))) closeBoardPop();
  }
  function onChange(e){
    try{
      var t = e && e.target;
      if (!t || !t.getAttribute) return;
      var sv = t.getAttribute('data-bm22-slot-sel');
      if (sv != null){ swapSlotTo(parseInt(sv, 10), t.value); }
    }catch(err){}
  }
  function onKey(e){
    if (!e) return;
    if (e.key === 'Escape' || e.key === 'Esc'){ if (popOpen) closeBoardPop(); }
  }
  function onDbl(e){
    var t = e && e.target; if (!t || !t.closest) return;
    if (!isActive()) return;
    var sp = t.closest('#bmW22Sp1, #bmW22Sp2');
    if (sp){ e.preventDefault(); e.stopPropagation(); resetRatios(); return; }
    var bar = t.closest('#bmW22MonBar');
    if (bar){ e.preventDefault(); e.stopPropagation(); setSplit('monitor', null, 0.5); return; }
  }
  function svgClass(el, c, on){ if (el && el.classList){ try{ el.classList.toggle(c, !!on); }catch(_){} } }
  function startSwapDrag(e, src){
    var key = orientKey(), vis = lastVis.slice();
    if (vis.length < 2) return;
    var srcEl = byId(src === 'cover' ? 'bmW6Ctl' : (src === 'lyric' ? 'lyricBox' : (src === 'queue' ? 'bmW6Que' : (src === 'comments' ? 'bmW22CmWrap' : 'bmW15Card'))));
    if (!srcEl) return;
    svgClass(srcEl, 'bm-bd-dragging', true);
    var last = '';
    function elOf(id){ return byId(id === 'cover' ? 'bmW6Ctl' : (id === 'lyric' ? 'lyricBox' : (id === 'queue' ? 'bmW6Que' : (id === 'comments' ? 'bmW22CmWrap' : 'bmW15Card')))); }
    function nearest(x, y){
      var best = '', bestD = 1e18;
      vis.forEach(function(id){
        if (id === src) return;
        var el = elOf(id); if (!el) return;
        var r; try{ r = el.getBoundingClientRect(); }catch(_){ return; }
        var dx = x < r.left ? r.left - x : (x > r.right ? x - r.right : 0);
        var dy = y < r.top ? r.top - y : (y > r.bottom ? y - r.bottom : 0);
        var d = dx * dx + dy * dy;
        if (d < bestD){ bestD = d; best = id; }
      });
      return best;
    }
    function mv(ev){
      var id = nearest(ev.clientX, ev.clientY);
      if (id === last) return;
      if (last){ var o = elOf(last); if (o) svgClass(o, 'bm-bd-drop', false); }
      last = id;
      if (id){ var n = elOf(id); if (n) svgClass(n, 'bm-bd-drop', true); }
    }
    function up(){
      window.removeEventListener('pointermove', mv, true);
      window.removeEventListener('pointerup', up, true);
      window.removeEventListener('pointercancel', up, true);
      try{ document.body.classList.remove('bm-bd-drag'); }catch(_){}
      if (last){ var o = elOf(last); if (o) svgClass(o, 'bm-bd-drop', false); }
      svgClass(srcEl, 'bm-bd-dragging', false);
      if (!last) return;
      var st = state[key];
      var a = st.order.indexOf(src), b = st.order.indexOf(last);
      if (a >= 0 && b >= 0 && a !== b){
        var tmp = st.order[a]; st.order[a] = st.order[b]; st.order[b] = tmp;
        state.active = true;
        save(); applyNow();
      }
    }
    try{ document.body.classList.add('bm-bd-drag'); }catch(_){}
    window.addEventListener('pointermove', mv, true);
    window.addEventListener('pointerup', up, true);
    window.addEventListener('pointercancel', up, true);
  }
  function startBoardSplitDrag(e, sp){
    var key = orientKey(), st = state[key], card = getCard(); if (!card) return;
    var tpl = card.getAttribute('data-bm-board') || '';
    var horiz = sp.classList.contains('bm-bd-spy');
    var isSp2 = (sp.id === 'bmW22Sp2');
    var cr = card.getBoundingClientRect();
    /* W26 修复：起点快照只读一次，杜绝把累计位移反复加到已更新值上的二次加速跑飞 */
    var cols0 = normCols(st).slice(), rows0 = normRows(st).slice();
    var cols = cols0.slice(), rows = rows0.slice();
    var sx = e.clientX, sy = e.clientY;
    var z = 1;
    try{ var bz = parseFloat(document.body && document.body.style.zoom); if (bz > 0.2) z = bz; }catch(_bz){}
    var W = Math.max(1, cr.width), H = Math.max(1, cr.height);
    var mvd = false;
    function write(){
      if (tpl === 'trio-col'){
        setVar(card, '--bm-bc1', fr(cols[0])); setVar(card, '--bm-bc2', fr(cols[1])); setVar(card, '--bm-bc3', fr(cols[2]));
      } else if (tpl === 'duo-h' || tpl === 'trio-left' || tpl === 'trio-right' || tpl === 'trio-row' || tpl === 'trio-top' || tpl === 'grid2x2'){
        setVar(card, '--bm-bc1', fr(cols[0])); setVar(card, '--bm-bc2', fr(cols[1]));
      }
      setVar(card, '--bm-br1', fr(rows[0])); setVar(card, '--bm-br2', fr(rows[1]));
    }
    function mv(ev){
      mvd = true;
      if (horiz){
        /* 横向调行高：只改 rows，不动 cols；从 rows0[0] 加总位移 */
        var r0 = clamp(rows0[0] + (ev.clientY - sy) / (H * z), 0.2, 0.8);
        rows = [r0, 1 - r0];
      } else {
        var dFrac = (ev.clientX - sx) / (W * z);
        if (tpl === 'trio-col'){
          if (!isSp2){
            var s1 = cols0[0] + cols0[1];
            var a = clamp(cols0[0] + dFrac, Math.max(0.12, s1 - 0.76), Math.min(0.76, s1 - 0.12));
            cols = [a, s1 - a, cols0[2]];
          } else {
            var s2 = cols0[1] + cols0[2];
            var b = clamp(cols0[1] + dFrac, Math.max(0.12, s2 - 0.76), Math.min(0.76, s2 - 0.12));
            cols = [cols0[0], b, s2 - b];
          }
        } else {
          var c0 = clamp(cols0[0] + dFrac, 0.2, 0.8);
          cols = [c0, 1 - c0];
        }
      }
      write();
    }
    function clearDragCls(){
      try{ document.body.classList.remove('bm26-col-dragging'); }catch(_e1){}
      try{ card.classList.remove('bm26-col-dragging'); }catch(_e2){}
    }
    function up(){
      window.removeEventListener('pointermove', mv, true);
      window.removeEventListener('pointerup', up, true);
      window.removeEventListener('pointercancel', up, true);
      clearDragCls();
      svgClass(sp, 'bm-bd-drag', false);
      if (!mvd) return;
      st.cols = cols.map(function(v){ return Math.round(v * 1000) / 1000; });
      st.rows = rows.map(function(v){ return Math.round(v * 1000) / 1000; });
      save(); applyNow();
    }
    try{ document.body.classList.add('bm26-col-dragging'); card.classList.add('bm26-col-dragging'); }catch(_e3){}
    svgClass(sp, 'bm-bd-drag', true);
    window.addEventListener('pointermove', mv, true);
    window.addEventListener('pointerup', up, true);
    window.addEventListener('pointercancel', up, true);
  }
  function startMonSplitDrag(e){
    var key = orientKey(), st = state[key], mc = byId('bmW15Card');
    if (!mc) return;
    var mode = mc.getAttribute('data-bm-splitmode'); if (mode !== 'h' && mode !== 'v') return;
    var bar = byId('bmW22MonBar'), main = byId('bmW22MonMain'), sub = byId('bmW22MonSub');
    if (!bar || !main || !sub) return;
    var rm = main.getBoundingClientRect(), rs = sub.getBoundingClientRect();
    var sx = e.clientX, sy = e.clientY;
    var r0 = clamp(num(st.split.monitor.ratio, 0.5), 0.3, 0.7);
    var cur = r0, mvd = false;
    var tot = mode === 'v' ? (rm.height + rs.height) : (rm.width + rs.width);
    if (!(tot > 20)) return;
    function mv(ev){
      mvd = true;
      var d = mode === 'v' ? (ev.clientY - sy) : (ev.clientX - sx);
      cur = clamp((r0 * tot + d) / tot, 0.3, 0.7);
      setVar(mc, '--bm-f1', String(Math.round(cur * 1000) / 1000));
      setVar(mc, '--bm-f2', String(Math.round((1 - cur) * 1000) / 1000));
    }
    function clearMonDragCls(){
      try{ document.body.classList.remove('bm26-col-dragging'); }catch(_e1){}
      try{ mc.classList.remove('bm26-col-dragging'); }catch(_e2){}
    }
    function up(){
      window.removeEventListener('pointermove', mv, true);
      window.removeEventListener('pointerup', up, true);
      window.removeEventListener('pointercancel', up, true);
      clearMonDragCls();
      svgClass(bar, 'bm-bd-drag', false);
      if (!mvd) return;
      st.split.monitor.ratio = Math.round(cur * 1000) / 1000;
      save(); applyNow();
    }
    try{ document.body.classList.add('bm26-col-dragging'); mc.classList.add('bm26-col-dragging'); }catch(_e3){}
    svgClass(bar, 'bm-bd-drag', true);
    window.addEventListener('pointermove', mv, true);
    window.addEventListener('pointerup', up, true);
    window.addEventListener('pointercancel', up, true);
  }
  function onDown(e){
    if (!isActive()) return;
    var t = e && e.target; if (!t || !t.closest) return;
    if (e.button != null && e.button !== 0) return;
    var pop = byId('bmW22BoardPop');
    if (pop && pop.contains(t)) return;
    if (t.closest('#stage')) transientHidePop();
    var sp = t.closest('#bmW22Sp1, #bmW22Sp2');
    if (sp){ e.preventDefault(); try{ e.stopPropagation(); }catch(_){} startBoardSplitDrag(e, sp); return; }
    if (t.closest('#bmW22MonBar')){ e.preventDefault(); try{ e.stopPropagation(); }catch(_){} startMonSplitDrag(e); return; }
    var grip = t.closest('.c9-grip[data-c9-grip]');
    var bid = grip ? (grip.getAttribute('data-c9-grip') === 'ctl' ? 'cover' : (grip.getAttribute('data-c9-grip') === 'lyr' ? 'lyric' : (grip.getAttribute('data-c9-grip') === 'que' ? 'queue' : ''))) : '';
    if (!bid){ var cg = t.closest('.bm-bd-grip[data-bm-grip]'); if (cg) bid = cg.getAttribute('data-bm-grip'); }
    if (!bid && t.closest('#bmW15Card.w18-docked > .w18-tbar') && !t.closest('button')) bid = 'monitor';
    if (!bid) return;
    e.preventDefault(); try{ e.stopPropagation(); }catch(_){}
    startSwapDrag(e, bid);
  }

  /* ---------- 观察者（只在 board 启用意图下响应；未激活零监听回调副作用） ---------- */
  var obsBound = false;
  function bindObservers(){
    if (obsBound || typeof MutationObserver === 'undefined') return;
    var card = getCard(); if (!card) return;
    obsBound = true;
    var mo1 = new MutationObserver(function(){ if (!applying && state.active) scheduleApply(50); });
    try{ mo1.observe(card, { attributes: true, attributeFilter: ['class'] }); }catch(e){}
    /* W54：旧监控 dock 已删除，不再观察旧 dock / 旧监控卡（原 400ms 自递归观察一并移除，避免空转定时器） */
    window.addEventListener('resize', function(){ if (state.active) scheduleApply(180); });
    window.addEventListener('orientationchange', function(){ if (state.active) scheduleApply(220); });
  }

  /* ---------- 快照 / API ---------- */
  function snapshot(){
    var card = getCard(), key = orientKey(card), st = state[key];
    var rects = {}, cr = null;
    ['cover', 'lyric', 'queue', 'comments', 'monitor'].forEach(function(id){
      var el = null;
      if (id === 'cover') el = byId('bmW6Ctl');
      else if (id === 'lyric') el = byId('lyricBox');
      else if (id === 'queue') el = byId('bmW6Que');
      else if (id === 'comments') el = byId('bmW22CmWrap');
      else if (id === 'monitor'){
        var mc = byId('bmW15Card');
        el = (mc && card && mc.parentNode === card) ? mc : null;
      }
      if (!el || (el.classList && el.classList.contains('w22-off'))) return;
      var r; try{ r = el.getBoundingClientRect(); }catch(e){ return; }
      if (!(r.width > 0 && r.height > 0)) return;
      rects[id] = { l: Math.round(r.left), t: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), r: Math.round(r.right), b: Math.round(r.bottom) };
    });
    if (card){ var c = card.getBoundingClientRect(); cr = { l: Math.round(c.left), t: Math.round(c.top), w: Math.round(c.width), h: Math.round(c.height), r: Math.round(c.right), b: Math.round(c.bottom) }; }
    return {
      key: key, n: st.n, tpl: st.tpl, effTpl: (card && card.getAttribute('data-bm-board')) || '',
      order: st.order.slice(), vis: lastVis.slice(), content: clone(st.content), split: clone(st.split),
      subbars: clone(st.subbars), cols: (st.cols || []).slice(), rows: (st.rows || []).slice(),
      monitor: monState(), card: cr, rects: rects, suspended: suspended,
      active: !!(card && card.getAttribute('data-bm-board')), enabled: !!state.active,
      panel: popOpen, ready: !!window.__bmBoard.ready
    };
  }
  window.__bmBoard = {
    version: 'w23-1', ready: false,
    state: function(o){ return clone(state[o === 'port' ? 'port' : 'land']); },
    full: function(){ return clone(state); },
    isEnabled: function(){ return !!state.active; },
    setActive: function(v){ if (v) activate(); else deactivate(); },
    activate: activate, deactivate: deactivate,
    stateSnapshot: snapshot,
    effective: function(){ var c = getCard(); return { tpl: (c && c.getAttribute('data-bm-board')) || '', key: orientKey(c), vis: lastVis.slice() }; },
    setN: setN, setTpl: setTpl, setOrder: setOrder, setPanel: setPanel, setContent: setContent,
    setSplit: setSplit, setSubbar: setSubbar, moveOrder: moveOrder, swapSlotTo: swapSlotTo,
    apply: function(){ applyNow(); }, reset: reset, autoArrange: autoArrange, resetRatios: resetRatios, setRatios: setRatios,
    migrateFromW9: function(){ state = migrateFromW9(); state.active = false; save(); applyNow(); return clone(state); },
    openPanel: openBoardPop, closePanel: closeBoardPop,
    stop: function(){ if (applyTimer){ clearTimeout(applyTimer); applyTimer = 0; } }
  };

  /* ---------- 启动（自洁历史脏痕迹；默认未激活不动原布局） ---------- */
  function bindGlobals(){
    if (window.__bmW23BoardGlob) return;
    window.__bmW23BoardGlob = true;
    window.addEventListener('click', onClick, true);
    window.addEventListener('change', onChange, true);
    window.addEventListener('keydown', onKey, true);
    window.addEventListener('dblclick', onDbl, true);
    window.addEventListener('pointerdown', onDown, true);
  }
  function boot(){
    if (!document.body){ setTimeout(boot, 60); return; }
    if (booted) return;
    booted = true;
    state = loadState();
    /* 首次加载自洁：先清掉任何历史 board 残留（DOM 搬动 / w22-off / data-bm-* / 分隔线 / 包裹 / 变量 / body 属性） */
    restoreGridDom();
    try{ if (window.__bmW6Ws && window.__bmW6Ws._sync) window.__bmW6Ws._sync(); }catch(e){}
    ensureTopButton();
    ensurePanelDom();
    bindGlobals();
    bindObservers();
    syncBtnLabel();
    var tries = 0;
    (function wait(){
      ensureTopButton();
      var card = getCard();
      var w9 = window.__bmW9Card;
      if (!card || !w9 || !w9.ready){
        if (tries++ < 60){ setTimeout(wait, 100); return; }
      }
      getNativeW9();
      if (!state.active){
        restoreGridDom();
        try{ if (window.__bmW6Ws && window.__bmW6Ws._sync) window.__bmW6Ws._sync(); }catch(e){}
      }
      applyNow();
      window.__bmBoard.ready = true;
      setTimeout(function(){ if (state.active) applyNow(); }, 600);
    })();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once: true });
  else setTimeout(boot, 0);
})();
