
/* ===== W52 控制台核心（自包含 IIFE，幂等 window.__bmConsoleCore）=====
   - 唯一窗口 #bmMonConsoleModal 骨架：标题栏（>_ 控制台 + 按钮区）+ 单一终端面板容器 .bm-mc-panes + 轻提示；
     旧只读监控面板（概览 4 卡 / 4 页签 tasks·perf·assets·play / 表格 / 分页 / 自动刷新与刷新按钮 / 5s 轮询）全部删除，本文件不创建任何页签或表格 DOM；
   - 入口：设置弹窗 #bmMonConsoleEntrySet、统一面板 #bmMonConsoleEntryUni、[data-w14-act="monConsole"]、[data-w10-open="monitor"]、
     #bmS2P2MonConsole、#btnOpenMonitorFromSet（兼容）→ 全部只开这一个控制台终端窗口；
   - 主题/情绪色：读取 body 计算后的 --pk/--bl/--gn（含 data-theme="mood" 时 moodTick 每帧写入 body.style 的情绪色，以及 autoHue 写入的 --fxpk/--fxbl），
     计算并写入 --mc-bg/--mc-panel/--mc-panel2/--mc-ink(反色文字)/--mc-ink-2/--mc-dim/--mc-accent-t/--mc-accent2-t/--mc-accent3-t/--mc-on-accent/--mc-err/--mc-line；
     亮色（data-lum="light"）时文字取深色反色，深色时文字取浅色反色；主题切换 / 情绪色流动时实时刷新；独立窗同步；
   - 独立窗：优先 Document Picture-in-Picture（window.documentPictureInPicture.requestWindow，置顶悬挂桌面）；不支持或失败时回退 window.open 弹窗；
     独立窗内可输入 / 看日志 / 筛选 / ⚙ 菜单（模型、允许接管、清空、语音）/ 主题随主页面同步；关闭独立窗不影响主页面。 */
(function(){
  'use strict';
  if (window.__bmConsoleCoreInit) return;
  window.__bmConsoleCoreInit = true;

  var VER = 'w52-console-core-1.0.0';
  var MODAL_ID = 'bmMonConsoleModal';
  var S = {
    built: false, palette: {}, palKey: '', palTheme: '', palLum: '', look: null,
    themeTimer: null, themePoll: null, pip: null, pipTimer: null, ensureAt: 0
  };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function bodyEl(){ return document.body || document.documentElement; }
  function clampNum(v, lo, hi){ v = Number(v); if (!isFinite(v)) return lo; if (hi < lo) hi = lo; return Math.max(lo, Math.min(hi, v)); }
  function pad2(x){ return String(x).padStart(2, '0'); }
  function escHtml(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[c]; }); }

  /* ============================ 1) 主题 / 情绪色 → --mc-* 调色板 ============================ */
  function parseTriplet(raw, fb){
    var m = String(raw == null ? '' : raw).match(/(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)\s*,\s*(-?\d+(?:\.\d+)?)/);
    if (!m) return fb.slice();
    return [clampNum(Math.round(parseFloat(m[1])), 0, 255), clampNum(Math.round(parseFloat(m[2])), 0, 255), clampNum(Math.round(parseFloat(m[3])), 0, 255)];
  }
  function rgb2hsl(r, g, b){
    r = r / 255; g = g / 255; b = b / 255;
    var mx = Math.max(r, g, b), mn = Math.min(r, g, b), df = mx - mn;
    var h = 0;
    if (df > 1e-6){
      if (mx === r) h = ((g - b) / df + (g < b ? 6 : 0));
      else if (mx === g) h = (b - r) / df + 2;
      else h = (r - g) / df + 4;
      h *= 60;
    }
    var l = (mx + mn) / 2;
    var s = (df < 1e-6) ? 0 : (df / (1 - Math.abs(2 * l - 1) || 1));
    return [((h % 360) + 360) % 360, clampNum(s, 0, 1), clampNum(l, 0, 1)];
  }
  function pct(v){ return (Math.round(clampNum(v, 0, 1) * 1000) / 10) + '%'; }
  function hsl(h, s, l){ return 'hsl(' + Math.round(((h % 360) + 360) % 360) + ', ' + pct(s) + ', ' + pct(l) + ')'; }
  function cssVar(cs, name){
    try{
      if (cs && typeof cs.getPropertyValue === 'function'){
        var v = String(cs.getPropertyValue(name) || '').trim();
        if (v) return v;
      }
    }catch(e){}
    try{
      var b = bodyEl();
      if (b && b.style && typeof b.style.getPropertyValue === 'function') return String(b.style.getPropertyValue(name) || '').trim();
    }catch(e2){}
    return '';
  }
  function bodyAttr(name){
    try{
      var b = bodyEl();
      if (!b) return '';
      var v = (b.getAttribute && b.getAttribute(name)) || (b.dataset && b.dataset[name]) || '';
      return String(v || '');
    }catch(e){ return ''; }
  }
  /* ============================ 1.5) 外观：情绪色映射 / 强度 / 文字反色风格（LS: bm_console_mc_look_v1） ============================ */
  var LOOK_LS = 'bm_console_mc_look_v1';
  var LOOK_DEF = { hue: 'theme', strength: 50, ink: 'auto' };
  function lsRawGet(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function normLook(src){
    var o = { hue: LOOK_DEF.hue, strength: LOOK_DEF.strength, ink: LOOK_DEF.ink };
    if (!src || typeof src !== 'object') return o;
    if (src.hue === 'theme' || src.hue === 'cover' || src.hue === 'shift') o.hue = src.hue;
    if (src.ink === 'auto' || src.ink === 'light' || src.ink === 'dark') o.ink = src.ink;
    if (src.strength != null && isFinite(Number(src.strength))) o.strength = clampNum(Math.round(Number(src.strength)), 0, 100);
    return o;
  }
  function loadLook(){
    try{ return normLook(JSON.parse(lsRawGet(LOOK_LS) || 'null')); }catch(e){ return normLook(null); }
  }
  function saveLook(){
    try{ localStorage.setItem(LOOK_LS, JSON.stringify(normLook(S.look))); }catch(e){}
  }
  function mixHue(a, b, t){
    var d = ((b - a + 540) % 360) - 180;
    return a + d * t;
  }
  S.look = loadLook();
  function computePalette(){
    var cs = null;
    try{ if (window.getComputedStyle) cs = window.getComputedStyle(bodyEl()); }catch(e){}
    var theme = bodyAttr('data-theme') || 'nebula';
    var lum = bodyAttr('data-lum') || 'dark';
    var light = String(lum).toLowerCase() === 'light';
    var look = normLook(S.look);
    var pk = parseTriplet(cssVar(cs, '--pk'), [122, 162, 255]);
    var bl = parseTriplet(cssVar(cs, '--bl'), [224, 123, 181]);
    var gn = parseTriplet(cssVar(cs, '--gn'), [98, 217, 184]);
    /* 自动色调（跟随封面主色）写 --fxpk/--fxbl；主题/情绪色写 --pk/--bl（data-theme="mood" 时 moodTick 实时刷新） */
    var fxpRaw = cssVar(cs, '--fxpk'), fxbRaw = cssVar(cs, '--fxbl');
    var hasFx = !!fxpRaw && !!fxbRaw;
    var fxp = hasFx ? parseTriplet(fxpRaw, pk) : null;
    var fxb = hasFx ? parseTriplet(fxbRaw, bl) : null;
    var acc = pk.slice(), acc2 = bl.slice();
    var h1 = rgb2hsl(pk[0], pk[1], pk[2]);
    var h2 = rgb2hsl(bl[0], bl[1], bl[2]);
    var h3 = rgb2hsl(gn[0], gn[1], gn[2]);
    var h = h1[0], hh2 = h2[0];
    var s = Math.max(0.18, h1[1]);
    var s2 = Math.max(0.25, h2[1]);
    if (look.hue === 'cover' && fxp && fxb){
      /* 跟随封面主色：按强度与主题色混色（0=主题，100=封面主色） */
      var k = clampNum(look.strength, 0, 100) / 100;
      var hc1 = rgb2hsl(fxp[0], fxp[1], fxp[2]);
      var hc2 = rgb2hsl(fxb[0], fxb[1], fxb[2]);
      h = mixHue(h1[0], hc1[0], k);
      hh2 = mixHue(h2[0], hc2[0], k);
      s = Math.max(0.18, h1[1] + (hc1[1] - h1[1]) * k);
      s2 = Math.max(0.25, h2[1] + (hc2[1] - h2[1]) * k);
      if (k >= 0.5){ acc = fxp.slice(); acc2 = fxb.slice(); }
    } else if (look.hue === 'shift'){
      /* 自定义色相偏移：滑条 50 = 0°，0 = -180°，100 = +180° */
      var off = Math.round((clampNum(look.strength, 0, 100) - 50) * 3.6);
      h = h1[0] + off;
      hh2 = h2[0] + off;
    }
    var inv = (h + 180) % 360;                       /* 情绪色反色（色轮 +180°） */
    var inkLight;
    if (look.ink === 'light') inkLight = true;       /* 常亮：始终浅色文字 */
    else if (look.ink === 'dark') inkLight = false;  /* 常暗：始终深色文字 */
    else inkLight = !light;                          /* 自动反色：亮色主题深字 / 深色主题浅字 */
    var vars;
    if (light){
      vars = {
        '--mc-bg': hsl(h, s * 0.40, 0.965),
        '--mc-panel': hsl(h, s * 0.38, 0.925),
        '--mc-panel2': hsl(h, s * 0.34, 0.875),
        '--mc-dim': hsl(h, clampNum(s * 0.35, 0.2, 0.5), 0.42),
        '--mc-accent-t': hsl(h, clampNum(s, 0.62, 0.95), 0.35),
        '--mc-accent2-t': hsl(hh2, clampNum(s2, 0.55, 0.95), 0.36),
        '--mc-accent3-t': hsl(h3[0], clampNum(h3[1], 0.5, 0.9), 0.33),
        '--mc-on-accent': '#ffffff',
        '--mc-err': hsl(350, 0.75, 0.41),
        '--mc-line': 'rgba(' + acc.join(',') + ', .40)'
      };
    } else {
      vars = {
        '--mc-bg': hsl(h, s * 0.55, 0.055),
        '--mc-panel': hsl(h, s * 0.50, 0.085),
        '--mc-panel2': hsl(h, s * 0.44, 0.125),
        '--mc-dim': hsl(h, clampNum(s * 0.32, 0.18, 0.5), 0.56),
        '--mc-accent-t': hsl(h, clampNum(s, 0.6, 0.95), 0.72),
        '--mc-accent2-t': hsl(hh2, clampNum(s2, 0.55, 0.95), 0.75),
        '--mc-accent3-t': hsl(h3[0], clampNum(h3[1], 0.5, 0.9), 0.70),
        '--mc-on-accent': hsl(h, 0.6, 0.08),
        '--mc-err': hsl(350, 0.85, 0.74),
        '--mc-line': 'rgba(' + acc.join(',') + ', .32)'
      };
    }
    /* 文字反色：自动 / 常亮 / 常暗（反色文字色相取情绪色反色 inv） */
    if (inkLight){
      vars['--mc-ink'] = hsl(inv, clampNum(s, 0.5, 0.92), 0.88);
      vars['--mc-ink-2'] = hsl(inv, clampNum(s * 0.8, 0.4, 0.82), 0.74);
      vars['--mc-ink-soft'] = hsl(inv, clampNum(s * 0.6, 0.3, 0.7), 0.64);
    } else {
      vars['--mc-ink'] = hsl(inv, clampNum(s * 0.9, 0.45, 0.9), 0.18);
      vars['--mc-ink-2'] = hsl(inv, clampNum(s * 0.7, 0.32, 0.75), 0.30);
      vars['--mc-ink-soft'] = hsl(inv, clampNum(s * 0.5, 0.25, 0.6), 0.40);
    }
    return {
      theme: theme, lum: lum, light: light, pk: acc, bl: acc2, gn: gn, invHue: Math.round(inv),
      look: { hue: look.hue, strength: look.strength, ink: look.ink },
      key: theme + '|' + lum + '|' + acc.join(',') + '|' + acc2.join(',') + '|' + gn.join(',') + '|' + (hasFx ? 'fx' : 'base') + '|' + look.hue + ':' + look.strength + ':' + look.ink,
      vars: vars
    };
  }
  function applyPaletteToEl(el){
    if (!el || !el.style || typeof el.style.setProperty !== 'function') return;
    var v = S.palette || {};
    for (var k in v){ if (Object.prototype.hasOwnProperty.call(v, k)){ try{ el.style.setProperty(k, v[k]); }catch(e){} } }
  }
  function applyPaletteToPip(){
    if (!S.pip || !S.pip.alive || !S.pip.root) return;
    applyPaletteToEl(S.pip.root);
    try{
      var b = S.pip.doc && S.pip.doc.body;
      if (b && b.style){ b.style.background = (S.palette && S.palette['--mc-bg']) || '#0a0d13'; }
    }catch(e){}
  }
  function syncTheme(force){
    var p;
    try{ p = computePalette(); }catch(e){ return; }
    if (!force && p.key === S.palKey) return p;
    S.palKey = p.key; S.palette = p.vars; S.palTheme = p.theme; S.palLum = p.lum;
    var m = $(MODAL_ID);
    if (m) applyPaletteToEl(m);
    applyPaletteToPip();
    try{
      if (window.__bmMonWork && typeof window.__bmMonWork.onThemePalette === 'function') window.__bmMonWork.onThemePalette(p);
    }catch(e2){}
    return p;
  }
  function scheduleTheme(){
    if (S.themeTimer) return;
    S.themeTimer = setTimeout(function(){
      S.themeTimer = null;
      try{ syncTheme(false); }catch(e){}
    }, 90);
  }
  function isAnyOpen(){
    try{
      var m = $(MODAL_ID);
      if (m && m.classList && m.classList.contains('bm-mc-open')) return true;
      if (S.pip && S.pip.alive) return true;
    }catch(e){}
    return false;
  }
  function initThemeWatch(){
    try{
      if (window.MutationObserver && bodyEl()){
        new MutationObserver(scheduleTheme).observe(bodyEl(), { attributes: true, attributeFilter: ['data-theme', 'data-lum', 'style'] });
      }
    }catch(e){}
    try{
      if (S.themePoll) clearInterval(S.themePoll);
      S.themePoll = setInterval(function(){ if (isAnyOpen()){ try{ syncTheme(false); }catch(e0){} } }, 400);
    }catch(e2){}
  }

  /* ============================ 2) 唯一窗口骨架（无页签/无概览卡/无表格） ============================ */
  function modalHtml(){
    return '<div class="bm-mc-win">' +
      '<div class="bm-mc-head">' +
        '<div class="bm-mc-title"><b>&gt;_ 控制台</b><span>命令 · 日志 · 性能 · 任务</span></div>' +
        '<div class="bm-mc-head-btns">' +
          '<button type="button" class="bm-mc-x" id="bmMcClose" title="关闭控制台" aria-label="关闭控制台">×</button>' +
        '</div>' +
      '</div>' +
      '<div class="bm-mc-body"><div class="bm-mc-panes"></div></div>' +
      '<div class="bm-mc-toast" id="bmMcToast" role="status" aria-live="polite"></div>' +
    '</div>';
  }
  function bindCore(m){
    if (!m || m.__bmConsoleCoreBound) return;
    m.__bmConsoleCoreBound = true;
    m.addEventListener('click', function(ev){
      var t = ev.target;
      if (!t || !t.closest) return;
      if (t.closest('#bmMcClose')){
        try{ ev.preventDefault(); ev.stopPropagation(); }catch(e){}
        var w = window.__bmMonWork;
        if (w && typeof w.close === 'function'){ try{ w.close({ via: '×' }); return; }catch(e0){} }
        closeFallback();
        return;
      }
    }, true);
  }
  function buildModal(){
    var m = $(MODAL_ID);
    if (!m){
      m = document.createElement('div');
      m.id = MODAL_ID;
      m.setAttribute('role', 'dialog');
      m.setAttribute('aria-label', '控制台');
      m.setAttribute('aria-modal', 'false');
      m.innerHTML = modalHtml();
      (bodyEl()).appendChild(m);
    }
    bindCore(m);
    S.built = true;
    try{ syncTheme(true); }catch(e){}
    return m;
  }
  function closeFallback(){
    var m = $(MODAL_ID);
    if (m) try{ m.classList.remove('bm-mc-open'); }catch(e){}
  }

  /* ============================ 3) 入口（全部指向同一个控制台终端窗口） ============================ */
  function entryOpen(via){
    var opts = { pin: true, focus: true };
    if (via) opts.via = via;
    if (window.__bmMonWork && typeof window.__bmMonWork.open === 'function'){
      try{ window.__bmMonWork.open(opts); return; }catch(e){}
    }
    buildModal();
    var m = $(MODAL_ID);
    if (m) try{ m.classList.add('bm-mc-open'); m.setAttribute('aria-modal', 'false'); }catch(e2){}
  }
  function ensureEntries(){
    try{
      var setPop = document.getElementById('sysSetPop');
      if (setPop && !setPop.querySelector('#bmMonConsoleEntrySet')){
        var b = document.createElement('button');
        b.type = 'button';
        b.id = 'bmMonConsoleEntrySet';
        b.className = 'bm-mc-entry';
        b.innerHTML = '<span class="bm-mc-entry-l"><b>&gt;_ 控制台</b><span>终端：命令对话 · 操作与事件日志 · 性能与任务状态</span></span><span class="bm-mc-entry-r">打开控制台 →</span>';
        b.addEventListener('click', function(e){
          try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
          entryOpen('设置入口');
        });
        var anchor = setPop.querySelector('.set-pop-sub') || setPop.querySelector('.set-pop-title');
        if (anchor && anchor.nextSibling) setPop.insertBefore(b, anchor.nextSibling);
        else setPop.insertBefore(b, setPop.firstChild);
      }
      var uni = document.getElementById('bmW2UnifiedPanel');
      if (uni && !uni.querySelector('#bmMonConsoleEntryUni')){
        var sec = document.createElement('div');
        sec.className = 'bm-w2-sec bm-mc-entry-sec';
        sec.innerHTML = '<div class="bm-w2-sec-t">&gt;_ 控制台</div>' +
          '<div class="bm-w2-sec-b"><span class="bm-w2-hint">唯一的控制台窗口：命令对话、操作/事件日志、性能监控与 AI 任务进度；可迷你悬浮或弹出独立窗</span>' +
          '<button type="button" class="bm-w2-linkbtn bm-mc-linkbtn" id="bmMonConsoleEntryUni">打开控制台 →</button></div>';
        uni.appendChild(sec);
        var btn2 = sec.querySelector('#bmMonConsoleEntryUni');
        if (btn2){
          btn2.addEventListener('click', function(e){
            try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
            entryOpen('统一面板入口');
          });
        }
      }
    }catch(e){}
  }
  function bindEntryRedirect(){
    try{
      document.addEventListener('click', function(e){
        var t = e.target;
        if (!t || !t.closest) return;
        var hit = null;
        try{
          hit = t.closest('#bmMonConsoleEntrySet') || t.closest('#bmMonConsoleEntryUni') || t.closest('[data-w14-act="monConsole"]') ||
            t.closest('[data-w10-open="monitor"]') || t.closest('#bmS2P2MonConsole') || t.closest('#btnOpenMonitorFromSet');
        }catch(e0){ hit = null; }
        if (!hit) return;
        try{ e.preventDefault(); e.stopPropagation(); }catch(e1){}
        var via = '旧入口';
        if (hit.id === 'bmMonConsoleEntrySet') via = '设置入口';
        else if (hit.id === 'bmMonConsoleEntryUni') via = '统一面板入口';
        else if (hit.id === 'bmS2P2MonConsole') via = '工具栏入口';
        else if (hit.id === 'btnOpenMonitorFromSet') via = '旧入口';
        else if (hit.getAttribute && hit.getAttribute('data-w14-act') === 'monConsole') via = '设置中心入口';
        else if (hit.getAttribute && hit.getAttribute('data-w10-open') === 'monitor') via = '设置中心入口';
        entryOpen(via);
      }, true);
    }catch(e){}
  }

  /* ============================ 4) 独立窗：Document Picture-in-Picture 优先，回退 window.open ============================ */
  function pipApi(){ try{ return (window.documentPictureInPicture && typeof window.documentPictureInPicture.requestWindow === 'function') ? window.documentPictureInPicture : null; }catch(e){ return null; } }
  function pipOpen(){ try{ return !!(S.pip && S.pip.alive); }catch(e){ return false; } }
  function pipState(){ return { open: pipOpen(), kind: pipOpen() ? String(S.pip.kind || '') : '', supported: !!pipApi() }; }

  function pipHtml(){
    function fbtn(cat, label){
      return '<button type="button" class="bm-pip-fbtn' + (cat === 'all' ? ' on' : '') + '" data-pip-cat="' + cat + '" title="' + label + '">' + label + ' <i data-pip-cnt="' + cat + '">0</i></button>';
    }
    return '<div class="bm-mc-pip" data-bm-pip="1">' +
      '<div class="bm-mc-pip-bar">' +
        '<span class="bm-mc-pip-title">&gt;_ 控制台 · 独立窗</span>' +
        '<span class="bm-mc-pip-btns">' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-menu-btn" title="⚙ 菜单：模型选择 / 允许接管 / 刷新日志 / 清空 / 语音" aria-haspopup="true" aria-expanded="false">⚙ 菜单</button>' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-close" title="关闭独立窗（不影响主页面控制台）" aria-label="关闭独立窗">×</button>' +
        '</span>' +
      '</div>' +
      '<div class="bm-mc-pip-menu" role="menu" aria-label="独立窗菜单">' +
        '<div class="bm-pip-mm-lb">模型</div>' +
        '<select class="bm-pip-prov" aria-label="模型选择"><option value="">自动选择</option></select>' +
        '<div class="bm-mc-pip-mm-grid">' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-allow" role="switch" aria-checked="false" title="允许 AI 接管操作">允许接管：关</button>' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-menu-refresh" title="重新读取日志">刷新日志</button>' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-clear" title="清空命令记录">清空</button>' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-voice" title="语音输入开关">语音：开</button>' +
        '</div>' +
        '<div class="bm-mc-pip-tip">独立窗与主页面共享同一终端流 / 模型 / 日志 / 主题；关闭独立窗不影响主页面。</div>' +
      '</div>' +
      '<div class="bm-mc-pip-bar bm-pip-filters" role="toolbar" aria-label="终端日志筛选">' +
        fbtn('all', '全部') + fbtn('llm', '大模型') + fbtn('user', '用户') + fbtn('sys', '系统') + fbtn('tool', '工具') + fbtn('fx', '特效') +
        '<input type="search" class="bm-pip-search" placeholder="过滤…" autocomplete="off" title="在当前筛选结果中搜索关键词">' +
        '<button type="button" class="bm-pip-fbtn bm-pip-refresh" title="重新读取运行记录 / 助手审计 / UI 事件">刷新</button>' +
        '<span class="bm-pip-cnt"></span>' +
      '</div>' +
      '<div class="bm-mc-pip-log bm-asst-log bm-term-out" role="log" aria-live="polite" tabindex="0"></div>' +
      '<div class="bm-mc-pip-note bm-asst-modelnote" role="status" aria-live="polite"></div>' +
      '<div class="bm-mc-pip-inputrow">' +
        '<div class="bm-mc-pip-composer">' +
          '<span class="bm-mc-pip-ps" aria-hidden="true">PS&gt;</span>' +
          '<textarea class="bm-mc-pip-input" rows="1" maxlength="2000" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" enterkeyhint="send" aria-label="独立窗命令行输入框" placeholder="输入指令…"></textarea>' +
        '</div>' +
        '<div class="bm-mc-pip-btns">' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-mic" title="语音输入（本地 ASR→浏览器→系统输入法；识别文本填入主窗口控制台输入行）">语音</button>' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-send" title="发送（Enter）">发送</button>' +
          '<button type="button" class="bm-mc-pip-btn bm-pip-stop" disabled title="停止等待当前回复">停止</button>' +
        '</div>' +
      '</div>' +
      '<div class="bm-mc-pip-foot"><span class="bm-pip-status">就绪</span><span class="bm-pip-ctx">上下文：—</span></div>' +
    '</div>';
  }

  function pipEl(sel){ try{ return (S.pip && S.pip.root && S.pip.root.querySelector) ? S.pip.root.querySelector(sel) : null; }catch(e){ return null; } }
  function pipEls(sel){ try{ return (S.pip && S.pip.root && S.pip.root.querySelectorAll) ? S.pip.root.querySelectorAll(sel) : []; }catch(e){ return []; } }
  function setTxt(el, txt){ if (el && String(el.textContent || '') !== String(txt || '')) el.textContent = String(txt || ''); }
  function fireEvent(el, type){
    try{
      var Ev = window.Event;
      if (typeof Ev === 'function'){ el.dispatchEvent(new Ev(type, { bubbles: true })); return; }
      if (el && typeof el.dispatchEvent === 'function'){ el.dispatchEvent({ type: type, bubbles: true }); }
    }catch(e){}
  }
  function proxyClickMain(id){
    var el = document.getElementById(id);
    if (el && typeof el.click === 'function'){ try{ el.click(); }catch(e){} return true; }
    return false;
  }
  function proxySetProvider(val){
    var sel = document.getElementById('bmAsstProv');
    if (!sel) return false;
    try{ sel.value = String(val == null ? '' : val); }catch(e){}
    fireEvent(sel, 'change');
    return true;
  }
  function togglePipMenu(force){
    var menu = pipEl('.bm-mc-pip-menu'), btn = pipEl('.bm-pip-menu-btn');
    if (!menu) return;
    var want = (force === undefined) ? !menu.classList.contains('open') : !!force;
    menu.classList.toggle('open', want);
    if (btn){ btn.classList.toggle('on', want); btn.setAttribute('aria-expanded', want ? 'true' : 'false'); }
  }
  function pipSendFromInput(){
    var inp = pipEl('.bm-mc-pip-input');
    var txt = inp ? String(inp.value || '').trim() : '';
    if (!txt) return false;
    if (inp){ inp.value = ''; fireEvent(inp, 'input'); }
    var ok = false;
    try{
      if (window.__bmMonWork && typeof window.__bmMonWork.pipSend === 'function') ok = !!window.__bmMonWork.pipSend(txt);
    }catch(e){ ok = false; }
    if (!ok){
      try{
        var a = window.__bmAssistant;
        if (a && typeof a.sendText === 'function') ok = !!a.sendText(txt);
        else if (a && typeof a.send === 'function'){ a.send(txt); ok = true; }
      }catch(e2){ ok = false; }
    }
    return ok;
  }
  function pipRefresh(){
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.pipRefresh === 'function'){ window.__bmMonWork.pipRefresh(); return; } }catch(e){}
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.refresh === 'function') window.__bmMonWork.refresh(); }catch(e2){}
    syncPipNow();
  }
  function pipSetFilter(cat){
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.pipSetFilter === 'function'){ window.__bmMonWork.pipSetFilter(cat); return; } }catch(e){}
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.setRecordFilter === 'function') window.__bmMonWork.setRecordFilter(cat); }catch(e2){}
    syncPipNow();
  }
  function pipSetKeyword(kw){
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.pipSetKeyword === 'function'){ window.__bmMonWork.pipSetKeyword(kw); return; } }catch(e){}
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.setRecordKeyword === 'function') window.__bmMonWork.setRecordKeyword(kw); }catch(e2){}
    syncPipNow();
  }
  function pipCopy(txt){
    txt = String(txt || ''); if (!txt) return;
    try{
      if (navigator.clipboard && navigator.clipboard.writeText){ navigator.clipboard.writeText(txt); return; }
    }catch(e){}
    try{
      var d = S.pip && S.pip.doc; if (!d) return;
      var ta = d.createElement('textarea'); ta.value = txt;
      d.body.appendChild(ta); ta.select(); d.execCommand && d.execCommand('copy'); ta.remove && ta.remove();
    }catch(e2){}
  }
  function bindPip(){
    var p = S.pip; if (!p || !p.root) return;
    var root = p.root;
    root.addEventListener('click', function(ev){
      var t = ev.target; if (!t || !t.closest) return;
      if (t.closest('.bm-pip-menu-btn')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e0){} togglePipMenu(); return; }
      if (t.closest('.bm-pip-close')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e1){} closeStandalone('按钮'); return; }
      if (t.closest('.bm-pip-refresh')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e2){} pipRefresh(); return; }
      if (t.closest('.bm-pip-mic')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(ePm){} proxyClickMain('bmAsstVoice'); setTimeout(syncPipNow, 120); return; }
      if (t.closest('.bm-pip-send')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e3){} pipSendFromInput(); return; }
      if (t.closest('.bm-pip-stop')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e4){} try{ if (window.__bmMonWork && window.__bmMonWork.pipStop) window.__bmMonWork.pipStop(); }catch(e5){} return; }
      if (t.closest('.bm-pip-allow')){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e6){} proxyClickMain('bmAsstAllow'); setTimeout(syncPipNow, 60); return; }
      if (t.closest('.bm-pip-menu-refresh')){ togglePipMenu(false); pipRefresh(); return; }
      if (t.closest('.bm-pip-clear')){ togglePipMenu(false); proxyClickMain('bmAsstClear'); setTimeout(syncPipNow, 60); return; }
      if (t.closest('.bm-pip-voice')){ togglePipMenu(false); proxyClickMain('bmMcMenuVoice'); setTimeout(syncPipNow, 80); return; }
      var fb = t.closest('[data-pip-cat]');
      if (fb){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e7){} pipSetFilter(fb.getAttribute('data-pip-cat')); return; }
      var cp = t.closest('[data-rec-copy]');
      if (cp){ try{ ev.preventDefault(); ev.stopPropagation(); }catch(e8){} pipCopy(cp.getAttribute('data-rec-copy')); return; }
      if (t.closest('.bm-mc-pip-composer')){ try{ var ti = pipEl('.bm-mc-pip-input'); if (ti && typeof ti.focus === 'function') ti.focus(); }catch(e9){} }
    }, true);
    root.addEventListener('change', function(ev){
      var t = ev.target; if (!t) return;
      if (t.classList && t.classList.contains('bm-pip-prov')){ proxySetProvider(t.value); setTimeout(syncPipNow, 60); }
    }, true);
    var kwT = null;
    root.addEventListener('input', function(ev){
      var t = ev.target; if (!t) return;
      if (t.classList && t.classList.contains('bm-pip-search')){
        var v = String(t.value || '');
        if (kwT) clearTimeout(kwT);
        kwT = setTimeout(function(){ kwT = null; pipSetKeyword(v.trim()); }, 160);
      }
    }, true);
    root.addEventListener('keydown', function(ev){
      var t = ev.target;
      if (!t || !t.classList || !t.classList.contains('bm-mc-pip-input')) return;
      if (ev.key === 'Enter' && !ev.shiftKey){
        /* W57：输入法合成期间（isComposing / keyCode 229）Enter 只确认候选词，绝不误发送 */
        if (ev.isComposing || ev.keyCode === 229){ try{ ev.stopPropagation(); }catch(eIme){} return; }
        try{ ev.preventDefault(); ev.stopPropagation(); }catch(e0){}
        pipSendFromInput();
        return;
      }
      if (ev.key === 'Escape'){ togglePipMenu(false); return; }
      try{ ev.stopPropagation(); }catch(e1){}
    }, true);
    try{
      p.doc.addEventListener('keydown', function(ev){
        if (ev.key === 'Escape'){
          var menu = pipEl('.bm-mc-pip-menu');
          if (menu && menu.classList.contains('open')){ ev.preventDefault(); ev.stopPropagation(); togglePipMenu(false); }
        }
      }, true);
    }catch(eD){}
  }

  function readMainSnapshot(){
    var m = $(MODAL_ID);
    var log = $('bmAsstLog');
    var counts = { all: 0, llm: 0, user: 0, sys: 0, tool: 0, fx: 0 };
    var cntEls = m ? m.querySelectorAll('[data-rec-cnt]') : [];
    for (var i = 0; i < cntEls.length; i++){
      var k = cntEls[i].getAttribute('data-rec-cnt');
      var n = parseInt(String(cntEls[i].textContent || '0'), 10);
      if (counts[k] != null && isFinite(n)) counts[k] = n;
    }
    var provMain = $('bmAsstProv');
    var allowEl = $('bmAsstAllow');
    var sendB = $('bmAsstSend'), stopB = $('bmAsstStop');
    return {
      logHtml: log ? String(log.innerHTML || '') : '',
      counts: counts,
      cat: (function(){ var on = m ? m.querySelector('[data-rec-cat].on') : null; return on ? String(on.getAttribute('data-rec-cat') || 'all') : 'all'; })(),
      kw: ($('bmRecSearch') ? String($('bmRecSearch').value || '') : ''),
      countText: ($('bmRecCount') ? String($('bmRecCount').textContent || '') : ''),
      statusText: ($('bmAsstStatus') ? String($('bmAsstStatus').textContent || '') : '就绪'),
      ctxText: ($('bmAsstCtx') ? String($('bmAsstCtx').textContent || '') : ''),
      noteText: ($('bmAsstProvNote') ? String($('bmAsstProvNote').textContent || '') : ''),
      noteCls: ($('bmAsstProvNote') ? String($('bmAsstProvNote').className || '') : ''),
      provHtml: provMain ? String(provMain.innerHTML || '') : '',
      provValue: provMain ? String(provMain.value || '') : '',
      allowOn: !!(allowEl && allowEl.classList && allowEl.classList.contains('on')),
      voiceOn: !!(function(){ try{ if (window.__bmMonWork && typeof window.__bmMonWork.state === 'function'){ var s = window.__bmMonWork.state(); return !!(s.voice && s.voice.on); } }catch(e){} return true; })(),
      busy: !!(sendB && sendB.disabled) || !!(stopB && stopB.disabled === false)
    };
  }
  function updateStandalone(snap){
    if (!S.pip || !S.pip.alive) return;
    if (!snap) snap = readMainSnapshot();
    var root = S.pip.root; if (!root) return;
    var logEl = pipEl('.bm-mc-pip-log');
    if (logEl && snap.logHtml != null && logEl.__bmPipHtml !== snap.logHtml){
      logEl.__bmPipHtml = snap.logHtml;
      try{ logEl.innerHTML = snap.logHtml; }catch(e0){}
    }
    if (logEl){ try{ if (logEl.scrollHeight) logEl.scrollTop = logEl.scrollHeight; }catch(e1){} }
    var counts = snap.counts || {};
    var fbs = pipEls('[data-pip-cat]');
    for (var i = 0; i < fbs.length; i++){
      var c = fbs[i].getAttribute('data-pip-cat');
      fbs[i].classList.toggle('on', c === (snap.cat || 'all'));
      var nEl = fbs[i].querySelector ? fbs[i].querySelector('i') : null;
      if (nEl){
        var n = (counts[c] != null) ? counts[c] : 0;
        if (String(nEl.textContent) !== String(n)) nEl.textContent = String(n);
      }
    }
    setTxt(pipEl('.bm-pip-cnt'), snap.countText || '');
    var srch = pipEl('.bm-pip-search');
    if (srch && (!S.pip.doc || S.pip.doc.activeElement !== srch) && String(srch.value || '') !== String(snap.kw || '')) srch.value = snap.kw || '';
    var noteEl = pipEl('.bm-mc-pip-note');
    if (noteEl){
      var nt = String(snap.noteText || '');
      setTxt(noteEl, nt);
      var extra = String(snap.noteCls || '').replace(/bm-asst-modelnote/g, '').trim();
      var nc = 'bm-mc-pip-note bm-asst-modelnote' + (nt ? ' show' : '') + (extra ? (' ' + extra) : '');
      if (noteEl.className !== nc) noteEl.className = nc;
    }
    setTxt(pipEl('.bm-pip-status'), snap.statusText || '就绪');
    setTxt(pipEl('.bm-pip-ctx'), snap.ctxText || '');
    var provSel = pipEl('.bm-pip-prov');
    if (provSel){
      var ph = String(snap.provHtml || '');
      if (provSel.__bmPipHtml !== ph){ provSel.__bmPipHtml = ph; try{ provSel.innerHTML = ph; }catch(e2){} }
      try{ if (String(provSel.value || '') !== String(snap.provValue || '')) provSel.value = snap.provValue || ''; }catch(e3){}
    }
    var allowBtn = pipEl('.bm-pip-allow');
    if (allowBtn){
      allowBtn.classList.toggle('on', !!snap.allowOn);
      allowBtn.setAttribute('aria-checked', snap.allowOn ? 'true' : 'false');
      setTxt(allowBtn, snap.allowOn ? '允许接管：开' : '允许接管：关');
    }
    var voiceBtn = pipEl('.bm-pip-voice');
    if (voiceBtn) setTxt(voiceBtn, '语音：' + (snap.voiceOn ? '开' : '关'));
    var sendB = pipEl('.bm-pip-send'); if (sendB) sendB.disabled = !!snap.busy;
    var stopB = pipEl('.bm-pip-stop'); if (stopB) stopB.disabled = !snap.busy;
  }
  function syncPipNow(){
    if (!S.pip || !S.pip.alive) return;
    var snap = null;
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.pipSnapshot === 'function') snap = window.__bmMonWork.pipSnapshot(); }catch(e){ snap = null; }
    if (!snap) snap = readMainSnapshot();
    updateStandalone(snap);
  }
  function refreshPipButton(){
    var m = $(MODAL_ID);
    var isMini = !!(m && m.classList && m.classList.contains('bm-mc-mini'));
    var open = pipOpen();
    var btn = $('bmMcPipBtn');
    if (btn){
      btn.classList.toggle('on', open);
      btn.setAttribute('aria-pressed', open ? 'true' : 'false');
      btn.textContent = isMini ? (open ? '窗•' : '窗') : (open ? '关闭独立窗' : '独立窗');
      btn.title = open ? '关闭独立窗（独立窗关闭不影响主页面控制台）' : '弹出独立窗：置顶悬挂桌面（Document Picture-in-Picture；不支持时回退浏览器弹窗）';
      btn.setAttribute('aria-label', btn.title);
    }
    var mi = $('bmMcMenuPip');
    if (mi){
      mi.classList.toggle('on', open);
      mi.textContent = open ? '关闭独立窗' : '弹出独立窗';
      mi.title = btn ? btn.title : '弹出独立窗';
    }
  }

  function onPipClosed(win){
    if (!S.pip || (win && S.pip.win !== win)) return;
    S.pip = null;
    try{ if (S.pipTimer){ clearInterval(S.pipTimer); S.pipTimer = null; } }catch(e){}
    refreshPipButton();
    try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '独立窗已关闭（用户关闭独立窗，主控制台不受影响）', { which: 'standalone_close' }); }catch(e2){}
  }
  function closeStandalone(via, silent){
    var p = S.pip;
    if (!p) return;
    S.pip = null;
    try{ if (S.pipTimer){ clearInterval(S.pipTimer); S.pipTimer = null; } }catch(e){}
    try{ if (p.win && !p.win.closed && typeof p.win.close === 'function') p.win.close(); }catch(e2){}
    refreshPipButton();
    if (!silent){
      try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '关闭独立窗' + (via ? ('（' + via + '）') : '') + ' · 主控制台不受影响', { which: 'standalone_close', via: via || '' }); }catch(e3){}
    }
  }

  function mountStandalone(w, kind){
    var doc = null;
    try{ doc = w && w.document; }catch(e){ doc = null; }
    if (!w || !doc || !doc.body || typeof doc.createElement !== 'function'){ try{ if (w && w.close) w.close(); }catch(e2){} return null; }
    try{
      try{ doc.title = '控制台 · 独立窗'; }catch(eT){}
      /* 复制核心样式（console_core.css：--mc-* 变量 + 窗口 + .bm-mc-pip 独立窗全部样式） */
      var cssEl = document.getElementById('bmMonConsoleCss');
      var head = doc.head || doc.documentElement;
      if (head && cssEl && cssEl.textContent && typeof head.appendChild === 'function'){
        try{
          var stEl = doc.createElement('style');
          stEl.textContent = String(cssEl.textContent || '');
          head.appendChild(stEl);
        }catch(eS){}
      }
      try{ doc.body.innerHTML = ''; }catch(eB0){}
      try{
        doc.body.style.margin = '0'; doc.body.style.padding = '0';
        doc.body.style.height = '100vh'; doc.body.style.overflow = 'hidden';
      }catch(eB1){}
      doc.body.innerHTML = pipHtml();
      var root = (doc.body.querySelector ? doc.body.querySelector('.bm-mc-pip') : null);
      if (!root){ try{ w.close(); }catch(e3){} return null; }
      S.pip = { win: w, doc: doc, kind: String(kind || 'popup'), root: root, alive: true };
      bindPip();
      applyPaletteToPip();
      syncPipNow();
      try{
        if (typeof w.addEventListener === 'function'){
          w.addEventListener('pagehide', function(){ onPipClosed(w); });
          w.addEventListener('beforeunload', function(){ onPipClosed(w); });
        }
      }catch(eL){}
      try{
        if (S.pipTimer) clearInterval(S.pipTimer);
        S.pipTimer = setInterval(function(){
          if (!S.pip) return;
          var closed = false;
          try{ closed = !!(S.pip.win && S.pip.win.closed); }catch(eC){ closed = true; }
          if (closed) onPipClosed(S.pip.win);
        }, 1200);
      }catch(eP){}
      try{ refreshPipButton(); }catch(eR){}
      try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '弹出独立窗（' + (kind === 'pip' ? 'Document Picture-in-Picture 置顶窗' : 'window.open 浏览器弹窗') + '）· 与主页面共享终端流 / 模型 / 日志 / 主题；关闭独立窗不影响主页面', { which: 'standalone_open', kind: kind }); }catch(eLog){}
      return S.pip;
    }catch(eM){
      S.pip = null;
      try{ if (w.close) w.close(); }catch(e4){}
      return null;
    }
  }
  function fallbackOpen(){
    var w = null;
    var l = 40, t = 60;
    try{
      l = Math.max(0, Math.round(((Number(window.screenX) || 0) + (Number(window.innerWidth) || 1280) - 460) / 2));
      t = Math.max(0, Math.round(((Number(window.screenY) || 0) + (Number(window.innerHeight) || 800) - 600) / 2));
    }catch(e0){}
    try{
      w = window.open('', 'bmConsoleStandalone', 'popup=yes,width=420,height=560,left=' + l + ',top=' + t + ',resizable=yes,scrollbars=no');
    }catch(e1){ w = null; }
    if (!w || !w.document){
      try{ if (window.__bmMonWork && window.__bmMonWork.toast) window.__bmMonWork.toast('独立窗被浏览器拦截：请允许弹出窗口，或继续使用迷你悬浮控制台'); }catch(e2){}
      return null;
    }
    return mountStandalone(w, 'popup');
  }
  function openStandalone(){
    if (pipOpen()){ try{ S.pip.win.focus(); }catch(e0){} return S.pip; }
    try{
      if (window.__bmMonWork && typeof window.__bmMonWork.open === 'function' && !(window.__bmMonWork.isOpen && window.__bmMonWork.isOpen())){
        window.__bmMonWork.open({ focus: false, log: false });
      }
    }catch(e1){}
    if (!$(MODAL_ID)) buildModal();
    var api = pipApi();
    if (api){
      try{
        var req = api.requestWindow({ width: 420, height: 560 });
        if (req && typeof req.then === 'function'){
          req.then(function(w){ mountStandalone(w, 'pip'); }, function(){ fallbackOpen(); });
          return null;
        }
        if (req && req.document){ return mountStandalone(req, 'pip'); }
      }catch(e2){}
    }
    return fallbackOpen();
  }
  function toggleStandalone(){
    if (pipOpen()){ closeStandalone('按钮'); return true; }
    openStandalone();
    return true;
  }

  /* ============================ 5) 对外 API ============================ */
  window.__bmOpenMonitorConsole = function(opts){
    if (window.__bmMonWork && typeof window.__bmMonWork.open === 'function'){
      try{ window.__bmMonWork.open((opts && typeof opts === 'object') ? opts : {}); return; }catch(e){}
    }
    entryOpen((opts && opts.via) || '');
  };
  window.__bmCloseMonitorConsole = function(){
    if (window.__bmMonWork && typeof window.__bmMonWork.close === 'function'){
      try{ window.__bmMonWork.close({ log: false }); return; }catch(e){}
    }
    closeFallback();
  };

  window.__bmConsoleCore = {
    version: VER,
    ensureModal: buildModal,
    open: function(opts){ try{ window.__bmOpenMonitorConsole(opts || {}); }catch(e){} },
    close: function(){ try{ window.__bmCloseMonitorConsole(); }catch(e){} },
    syncTheme: function(force){ try{ return syncTheme(!!force); }catch(e){ return null; } },
    computePalette: computePalette,
    look: function(){ var o = normLook(S.look); return { hue: o.hue, strength: o.strength, ink: o.ink }; },
    setLook: function(patch){
      var cur = normLook(S.look);
      patch = patch || {};
      if (patch.hue === 'theme' || patch.hue === 'cover' || patch.hue === 'shift') cur.hue = patch.hue;
      if (patch.ink === 'auto' || patch.ink === 'light' || patch.ink === 'dark') cur.ink = patch.ink;
      if (patch.strength != null && isFinite(Number(patch.strength))) cur.strength = clampNum(Math.round(Number(patch.strength)), 0, 100);
      S.look = cur;
      saveLook();
      try{ syncTheme(true); }catch(eL0){}
      return { hue: cur.hue, strength: cur.strength, ink: cur.ink };
    },
    palette: function(){ return { key: S.palKey, theme: S.palTheme, lum: S.palLum, vars: (function(){ var o = {}; for (var k in S.palette) o[k] = S.palette[k]; return o; })() }; },
    openStandalone: function(){ try{ return openStandalone(); }catch(e){ return null; } },
    closeStandalone: function(via){ try{ closeStandalone(via || 'API'); }catch(e){} },
    toggleStandalone: function(){ try{ return toggleStandalone(); }catch(e){ return false; } },
    isStandaloneOpen: pipOpen,
    standaloneState: pipState,
    updateStandalone: updateStandalone,
    syncPipNow: syncPipNow,
    refreshPipButton: refreshPipButton,
    ensureEntries: ensureEntries,
    state: function(){
      return {
        version: VER, built: !!S.built, modal: !!$(MODAL_ID),
        palette: (function(){ var o = {}; for (var k in S.palette) o[k] = S.palette[k]; return o; })(),
        palKey: S.palKey, theme: S.palTheme, lum: S.palLum,
        standalone: pipState()
      };
    }
  };

  /* ============================ 6) 启动 ============================ */
  function start(){
    try{ ensureEntries(); }catch(e){}
    try{ bindEntryRedirect(); }catch(e2){}
    try{ buildModal(); }catch(e3){}
    try{ initThemeWatch(); }catch(e4){}
    try{ refreshPipButton(); }catch(e5){}
    try{
      if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', ensureEntries);
    }catch(e6){}
    try{
      setTimeout(ensureEntries, 500);
      setTimeout(ensureEntries, 1500);
      setTimeout(function(){ syncTheme(true); }, 400);
    }catch(e7){}
    try{
      document.addEventListener('click', function(e){
        try{
          var t = e.target;
          if (t && t.closest && t.closest('#btnSysBtn, #bmW2UnifiedToggle, #pmBar')) setTimeout(ensureEntries, 80);
        }catch(e8){}
      }, true);
    }catch(e9){}
  }

  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
    else start();
  }catch(e0){ try{ start(); }catch(e1){} }
})();
