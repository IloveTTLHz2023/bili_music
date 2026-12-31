
/* ===== W52 控制台终端 · 命令终端页（自包含 IIFE，幂等 window.__bmAssistant；替换 W51 同名块）=====
   - 复用 W47/W49/W50/W51 的全部链路：POST /api/assistant/chat（带当前播放上下文）、/api/assistant/action（前端 ui_action 执行回报）、
     /api/assistant/providers + /api/assistant/ensure_provider（本地模型未启动·选中自动加载）、/api/assistant/tools、允许接管 LS bm_assistant_allow_control；
   - UI 改为终端：在 #bmMonConsoleModal 的 .bm-mc-panes 内注入唯一面板 #bmAsstPane（data-mc-pane="assistant"，默认 .on，无页签），只有 筛选条(由外壳模块渲染) + 单一逐行输出流 #bmAsstLog + PS> 输入行；
     旧只读监控面板 4 页签已删除；新增 sendText(text) 供独立窗（Document PiP / window.open）输入行调用；
     旧聊天气泡 / 动作卡 / 快捷与示例按钮 / 3 步引导块全部不再产出；消息仍存 state.msgs（供外壳模块合并成终端行：PS> 命令 / [AI] 回复 / [TOOL] 工具）；
   - 标题栏 #bmMcMenu 里的模型选择(#bmAsstProv)/允许接管(#bmAsstAllow)/刷新模型(#bmAsstRefreshProv)/清空(#bmAsstClear) 仍由本模块在 modal 上委托处理；
   - 输入框 #bmAsstInput：Enter 发送、Shift+Enter 换行、↑/↓ 历史（LS bm_console_hist）、发送前本地模型 ensure；
   - 工具栏入口 #bmAsstToolBtn：改为「>_ 控制台」，点击直接打开/聚焦同一个 #bmMonConsoleModal（终端页）。
   - 前端 ui_action 只调用既有入口：#bmLc2Gen（重新生成歌词）、#rngLyricScale / #fltAlign / [data-w14-act="lyricToggle"]（改版式）。 */
(function(){
  'use strict';
  if (window.__bmAssistantInit) return;
  window.__bmAssistantInit = true;
  var VER = 'w52-assistant-term-2.0.0';
  var LS_ALLOW = 'bm_assistant_allow_control';
  var LS_PROV = 'bm_assistant_provider';
  var LS_HIST = 'bm_console_hist';
  var API_CHAT = '/api/assistant/chat';
  var API_ACTION = '/api/assistant/action';
  var API_TOOLS = '/api/assistant/tools';
  var API_PROV = '/api/assistant/providers';
  var TAB = 'assistant';
  var PANE_ID = 'bmAsstPane';
  var state = {
    allow: false, provider: '', busy: false, sid: '', xhr: null,
    msgs: [], tools: null, toolsAt: 0, prov: null, provAt: 0, provBusy: false,
    hist: [], histIdx: -1, histDraft: ''
  };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c];
    });
  }
  function safeGet(k, d){
    try{ var v = localStorage.getItem(k); return (v == null) ? d : v; }catch(e){ return d; }
  }
  function safeSet(k, v){
    try{ localStorage.setItem(k, String(v == null ? '' : v)); }catch(e){}
  }
  function getAllow(){
    var v = String(safeGet(LS_ALLOW, '') || '').toLowerCase();
    return v === '1' || v === 'true' || v === 'on' || v === 'yes';
  }
  function setAllow(on){
    state.allow = !!on;
    safeSet(LS_ALLOW, state.allow ? '1' : '0');
    syncAllowUi();
    try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '允许 AI 接管：' + (state.allow ? '开' : '关'), { which: 'allow', on: !!state.allow }); }catch(eLogAl){}
  }
  function getProvider(){
    return String(state.provider || safeGet(LS_PROV, '') || '').trim();
  }
  function makeSid(){
    return 'asst_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 8);
  }
  function toast(msg){
    try{
      var t = $('bmMcToast');
      if (t){
        t.textContent = String(msg || '');
        t.classList.add('show');
        if (window.__bmAsstToastT) clearTimeout(window.__bmAsstToastT);
        window.__bmAsstToastT = setTimeout(function(){ try{ t.classList.remove('show'); }catch(e){} }, 1800);
        return;
      }
    }catch(e0){}
    try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg || ''), 1800); return; } }catch(e1){}
  }

  function getJson(url){
    try{
      return fetch(url, { cache: 'no-store', headers: { 'Accept': 'application/json' } }).then(function(r){
        return r.text().then(function(tx){
          var j = null;
          try{ j = tx ? JSON.parse(tx) : null; }catch(e){ j = null; }
          if (j && typeof j === 'object') return j;
          return { ok: false, error: 'HTTP ' + (r && r.status) };
        });
      }).catch(function(err){ return { ok: false, error: String((err && err.message) || err || 'network_error') }; });
    }catch(e0){ return Promise.resolve({ ok: false, error: String(e0) }); }
  }

  function postJson(url, body, timeoutMs, track){
    return new Promise(function(resolve){
      var xhr = null;
      try{ xhr = new XMLHttpRequest(); }catch(e){ resolve({ ok: false, error: 'xhr_unavailable' }); return; }
      if (track !== false) state.xhr = xhr;
      var done = false;
      function finish(v){
        if (done) return;
        done = true;
        if (state.xhr === xhr) state.xhr = null;
        resolve(v);
      }
      try{
        xhr.open('POST', url, true);
        xhr.setRequestHeader('Content-Type', 'application/json');
        xhr.timeout = timeoutMs || 90000;
        xhr.onload = function(){
          var j = null;
          try{ j = xhr.responseText ? JSON.parse(xhr.responseText) : null; }catch(e){ j = null; }
          if (j && typeof j === 'object'){ finish(j); return; }
          finish({ ok: false, error: 'HTTP ' + xhr.status, detail: String(xhr.responseText || '').slice(0, 160) });
        };
        xhr.onerror = function(){ finish({ ok: false, error: 'network_error' }); };
        xhr.ontimeout = function(){ finish({ ok: false, error: 'timeout' }); };
        xhr.onabort = function(){ finish({ ok: false, error: 'aborted' }); };
        xhr.send(JSON.stringify(body || {}));
      }catch(e2){ finish({ ok: false, error: String((e2 && e2.message) || e2) }); }
    });
  }

  /* ---------------- 当前播放上下文（只读） ---------------- */
  function curKey(){
    try{ var b = window.__bmLyrBridge; if (b && b.curKey) return String(b.curKey); }catch(e){}
    try{ if (window.__bmMain && window.__bmMain.curKey) return String(window.__bmMain.curKey); }catch(e1){}
    return '';
  }
  function collectContext(){
    var ctx = { curKey: '', title: '', time: 0, duration: 0, lyric_lines_count: 0, scene: '' };
    ctx.curKey = curKey();
    try{
      var m = window.__bmMain;
      var it = (m && m.byKey && ctx.curKey && typeof m.byKey.get === 'function') ? m.byKey.get(ctx.curKey) : null;
      if (it){ ctx.title = String(it.title || ''); ctx.duration = Number(it.duration || 0) || 0; }
    }catch(e2){}
    try{
      var a = $('audio');
      if (a){
        ctx.time = Math.round(Number(a.currentTime || 0) * 10) / 10;
        if (!ctx.duration) ctx.duration = Math.round(Number(a.duration || 0) * 10) / 10 || 0;
        ctx.playing = !a.paused;
      }
    }catch(e3){}
    try{
      var b2 = window.__bmLyrBridge;
      var lines = (b2 && b2.lines) ? b2.lines : [];
      var arr = [];
      for (var i = 0; i < lines.length && i < 120; i++){
        var l = lines[i] || {};
        var tx = (l.text != null) ? String(l.text) : '';
        if (!tx) continue;
        var tt = Number(l.t != null ? l.t : (l.time || 0));
        arr.push([isFinite(tt) ? Math.round(tt * 100) / 100 : 0, tx.slice(0, 120)]);
      }
      ctx.lyric_lines_count = lines.length || arr.length;
      if (arr.length) ctx.lyric_lines = arr;
    }catch(e4){}
    try{ if (window.__bmPlayMode) ctx.scene = String(window.__bmPlayMode); }catch(e5){}
    return ctx;
  }
  function refreshCtxLine(){
    var el = $('bmAsstCtx');
    if (!el) return;
    var c = collectContext();
    var parts = [];
    parts.push(c.title ? ('《' + c.title + '》') : '无曲目');
    if (c.curKey) parts.push(c.curKey);
    if (c.lyric_lines_count) parts.push('歌词 ' + c.lyric_lines_count + ' 行');
    if (c.time != null) parts.push('进度 ' + Math.round(c.time) + 's');
    el.textContent = '上下文：' + parts.join(' · ');
  }

  /* ---------------- 输入历史（↑/↓，LS bm_console_hist，最多 50 条） ---------------- */
  function loadHist(){
    try{
      var a = JSON.parse(safeGet(LS_HIST, '[]') || '[]');
      state.hist = Array.isArray(a) ? a.filter(function(x){ return typeof x === 'string' && x; }).slice(-50) : [];
    }catch(e){ state.hist = []; }
    state.histIdx = -1;
    state.histDraft = '';
  }
  function saveHist(){
    try{ safeSet(LS_HIST, JSON.stringify(state.hist.slice(-50))); }catch(e){}
  }
  function pushHist(text){
    text = String(text || '').trim();
    if (!text) return;
    if (state.hist[state.hist.length - 1] !== text){
      state.hist.push(text);
      if (state.hist.length > 50) state.hist.shift();
      saveHist();
    }
    state.histIdx = -1;
    state.histDraft = '';
  }
  function onHistKey(dir){
    var inp = $('bmAsstInput');
    if (!inp || !state.hist.length) return false;
    if (dir < 0){
      if (state.histIdx < 0){ state.histDraft = String(inp.value || ''); state.histIdx = state.hist.length - 1; }
      else if (state.histIdx > 0) state.histIdx--;
      else return true;
      inp.value = state.hist[state.histIdx];
    } else {
      if (state.histIdx < 0) return false;
      if (state.histIdx < state.hist.length - 1){ state.histIdx++; inp.value = state.hist[state.histIdx]; }
      else { state.histIdx = -1; inp.value = state.histDraft || ''; }
    }
    try{ inp.setSelectionRange(inp.value.length, inp.value.length); }catch(e){}
    try{ inp.dispatchEvent(new Event('input', { bubbles: true })); }catch(e2){}
    return true;
  }

  /* ---------------- 窗口注入：终端页签（无气泡/无卡片/无 chips/无引导块） ---------------- */
  function paneHtml(){
    return '' +
      '<div class="bm-asst-bar" id="bmAsstBar">' +
        '<span class="bm-asst-lb">模型</span>' +
        '<select id="bmAsstProv" class="bm-asst-sel" title="选择模型（本地未启动时选中自动加载）"><option value="">自动选择</option></select>' +
        '<button type="button" class="bm-asst-tg" id="bmAsstAllow" role="switch" aria-checked="false" title="允许 AI 接管操作（关闭时只回复建议）"><span class="dot"></span><span id="bmAsstAllowTxt">允许 AI 接管操作：关</span></button>' +
        '<button type="button" class="bm-asst-btn sm" id="bmAsstRefreshProv" title="重新读取模型状态">刷新模型</button>' +
        '<button type="button" class="bm-asst-btn sm" id="bmAsstClear" title="清空命令记录">清空</button>' +
      '</div>' +
      '<div class="bm-home-top" id="bmHomeTop">' +
        '<div class="bm-term-bar" id="bmTermBar" role="toolbar" aria-label="终端日志筛选">' +
          '<button type="button" class="bm-term-fbtn on" data-rec-cat="all" title="全部记录">全部 <i data-rec-cnt="all">0</i></button>' +
          '<button type="button" class="bm-term-fbtn" data-rec-cat="llm" title="只看大模型对话">大模型 <i data-rec-cnt="llm">0</i></button>' +
          '<button type="button" class="bm-term-fbtn" data-rec-cat="user" title="只看用户行为">用户 <i data-rec-cnt="user">0</i></button>' +
          '<button type="button" class="bm-term-fbtn" data-rec-cat="sys" title="只看系统事件">系统 <i data-rec-cnt="sys">0</i></button>' +
          '<button type="button" class="bm-term-fbtn" data-rec-cat="tool" title="只看工具调用">工具 <i data-rec-cnt="tool">0</i></button>' +
          '<button type="button" class="bm-term-fbtn" data-rec-cat="fx" title="只看外观与特效调整">特效 <i data-rec-cnt="fx">0</i></button>' +
          '<input type="search" id="bmRecSearch" class="bm-term-search" placeholder="过滤…" autocomplete="off" title="在当前筛选结果中搜索关键词">' +
          '<button type="button" class="bm-term-fbtn" id="bmRecRefresh" title="刷新日志">刷新</button>' +
          '<span class="bm-term-cnt" id="bmRecCount"></span>' +
        '</div>' +
        '<div class="bm-perf-strip" id="bmPerfStrip" role="status" aria-label="性能监控" hidden>' +
          '<span class="bm-pf-item" data-pf="cpu" title="CPU 使用率"><i>CPU</i><b id="bmPfCpu">—</b></span>' +
          '<span class="bm-pf-item" data-pf="gpu" title="GPU 使用率"><i>GPU</i><b id="bmPfGpu">—</b></span>' +
          '<span class="bm-pf-item bm-pf-mid" data-pf="vram" title="显存占用"><i>显存</i><b id="bmPfVram">—</b></span>' +
          '<span class="bm-pf-item bm-pf-mid" data-pf="mem" title="内存占用"><i>内存</i><b id="bmPfMem">—</b></span>' +
          '<span class="bm-pf-item bm-pf-lo" data-pf="model" title="最近一次模型调用"><i>模型</i><b id="bmPfModel">—</b></span>' +
          '<span class="bm-pf-item bm-pf-lo" data-pf="tasks" title="后台任务数"><i>任务</i><b id="bmPfTasks">0</b></span>' +
        '</div>' +
      '</div>' +
      '<div class="bm-ai-taskbar" id="bmAiTaskBar" data-state="idle" role="status" aria-live="polite">' +
        '<div class="bm-tb-head" id="bmTbHead">' +
          '<span class="bm-tb-tag" id="bmTbTag">[空闲]</span>' +
          '<span class="bm-tb-title" id="bmTbTitle" title="AI 任务进度（点击历史可回看）">空闲</span>' +
          '<span class="bm-tb-step" id="bmTbStep"></span>' +
          '<span class="bm-tb-bar" id="bmTbBar" aria-hidden="true"></span>' +
          '<span class="bm-tb-pct" id="bmTbPct"></span>' +
          '<span class="bm-tb-extra" id="bmTbExtra"></span>' +
          '<button type="button" class="bm-tb-btn" id="bmTbHistBtn" aria-expanded="false" title="最近任务（点击回看）">历史 <i id="bmTbHistCnt">0</i></button>' +
        '</div>' +
        '<div class="bm-tb-pipe" id="bmTbPipe" role="list" aria-label="任务阶段" hidden></div>' +
        '<div class="bm-tb-hist" id="bmTbHist" hidden></div>' +
      '</div>' +
      '<div class="bm-asst-log bm-term-out" id="bmAsstLog" role="log" aria-live="polite" tabindex="0"></div>' +
      '<div class="bm-asst-modelnote" id="bmAsstProvNote" role="status" aria-live="polite"></div>' +
      '<div class="bm-asst-inputrow" id="bmAsstInputRow">' +
        '<div class="bm-asst-composer" id="bmAsstComposer" title="在这里输入文字 · Enter 发送 · Shift+Enter 换行 · ↑↓ 历史">' +
          '<span class="bm-asst-ps" aria-hidden="true">PS&gt;</span>' +
          '<div class="bm-asst-field">' +
            '<textarea id="bmAsstInput" class="bm-asst-input" rows="1" maxlength="2000" autocomplete="off" autocorrect="off" autocapitalize="off" spellcheck="false" enterkeyhint="send" aria-label="控制台输入行：输入文字或指令，Enter 发送" aria-describedby="bmAsstGhost" placeholder=""></textarea>' +
            '<span class="bm-asst-ghost" id="bmAsstGhost" aria-hidden="true"></span>' +
          '</div>' +
        '</div>' +
        '<div class="bm-asst-btns">' +
          '<button type="button" class="bm-asst-btn" id="bmAsstVoice" title="语音输入" aria-label="语音输入" aria-pressed="false">语音</button>' +
          '<button type="button" class="bm-asst-btn pri" id="bmAsstSend" title="发送（Enter）" aria-label="发送">发送</button>' +
          '<button type="button" class="bm-asst-btn" id="bmAsstStop" disabled title="停止等待当前回复" aria-label="停止">停止</button>' +
        '</div>' +
      '</div>' +
      '<div class="bm-asst-foot"><span id="bmAsstStatus">就绪</span><span id="bmAsstCtx">上下文：—</span></div>';
  }

  function bindModalOnce(m){
    if (!m || m.__bmAsstBound) return;
    m.__bmAsstBound = true;
    m.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (!t.closest('#' + PANE_ID) && !t.closest('#bmMcMenu')) return;
      if (t.closest('#bmAsstSend')){ try{ e.preventDefault(); e.stopPropagation(); }catch(e1){} onSend(); return; }
      if (t.closest('#bmAsstStop')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e2){}
        if (state.xhr){ try{ state.xhr.abort(); }catch(e3){} }
        setBusy(false);
        return;
      }
      if (t.closest('#bmAsstAllow')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e4){}
        setAllow(!state.allow);
        toast(state.allow ? '已允许 AI 接管操作' : '已关闭 AI 接管：只回复建议');
        return;
      }
      if (t.closest('#bmAsstRefreshProv')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e5){}
        refreshProviders(true);
        toast('正在刷新模型…');
        return;
      }
      if (t.closest('#bmAsstClear')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e6){}
        var _clrN = state.msgs.length;
        state.msgs = [];
        try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '清空对话（原有 ' + _clrN + ' 条消息）', { which: 'clear' }); }catch(eLogCl){}
        renderAll();
        return;
      }
    }, true);
    m.addEventListener('change', function(e){
      var t = e.target;
      if (!t) return;
      if (t.id === 'bmAsstProv'){
        var _oldProv = state.provider;
        state.provider = String(t.value || '');
        safeSet(LS_PROV, state.provider);
        try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '切换模型：' + (provLabel(_oldProv) || '自动选择') + ' → ' + (provLabel(state.provider) || '自动选择') + '（' + (state.provider || 'auto') + '）', { which: 'provider', from: _oldProv || 'auto', to: state.provider || 'auto' }); }catch(eLogPv){}
        try{ onProviderPicked(state.provider); }catch(eP){}
      }
    }, true);
    m.addEventListener('keydown', function(e){
      var t = e.target;
      if (!t || t.id !== 'bmAsstInput' || !e) return;
      if (e.key === 'Enter' && !e.shiftKey){
        /* W57：输入法合成期间（isComposing / keyCode 229）Enter 只确认候选词，绝不误发送 */
        if (e.isComposing || e.keyCode === 229){ try{ e.stopPropagation(); }catch(eIme){} return; }
        try{ e.preventDefault(); e.stopPropagation(); }catch(e8){}
        onSend();
        return;
      }
      if (e.key === 'ArrowUp' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.isComposing){
        if (onHistKey(-1)){ try{ e.preventDefault(); e.stopPropagation(); }catch(e9){} }
        return;
      }
      if (e.key === 'ArrowDown' && !e.shiftKey && !e.ctrlKey && !e.altKey && !e.isComposing){
        if (onHistKey(1)){ try{ e.preventDefault(); e.stopPropagation(); }catch(e10){} }
        return;
      }
    }, true);
  }

  function injectUi(){
    var m = $('bmMonConsoleModal');
    if (!m) return false;
    var panes = m.querySelector('.bm-mc-panes');
    if (!panes) return false;
    if (!panes.querySelector('[data-mc-pane="' + TAB + '"]')){
      var p = document.createElement('div');
      p.className = 'bm-mc-pane bm-asst-pane bm-term-pane on';
      p.id = PANE_ID;
      p.setAttribute('data-mc-pane', TAB);
      p.setAttribute('role', 'tabpanel');
      p.setAttribute('aria-label', '控制台终端');
      p.innerHTML = paneHtml();
      panes.appendChild(p);
      state.msgs = [];
    }
    var oldPane = panes.querySelector('#' + PANE_ID);
    if (oldPane && !oldPane.classList.contains('on')) oldPane.classList.add('on');
    bindModalOnce(m);
    state.allow = getAllow();
    state.provider = getProvider();
    if (!state.sid) state.sid = makeSid();
    syncAllowUi();
    renderAll();
    refreshProviders(false);
    prefetchTools();
    return true;
  }

  function activateTab(){
    var m = $('bmMonConsoleModal');
    if (!m) return;
    var panes = m.querySelectorAll('[data-mc-pane]');
    for (var j = 0; j < panes.length; j++) panes[j].classList.toggle('on', panes[j].getAttribute('data-mc-pane') === TAB);
    var oldPane = $('bmAsstPane');
    if (oldPane) oldPane.classList.add('on');
    refreshCtxLine();
    refreshProviders(false);
    try{ if (typeof window.__bmMonWorkSyncView === 'function') window.__bmMonWorkSyncView(); }catch(e1){}
    try{ if (typeof window.__bmMonWorkRenderStream === 'function') window.__bmMonWorkRenderStream(true); }catch(e2){}
  }

  function syncAllowUi(){
    var b = $('bmAsstAllow'), t = $('bmAsstAllowTxt');
    if (b){ b.classList.toggle('on', !!state.allow); b.setAttribute('aria-checked', state.allow ? 'true' : 'false'); }
    if (t) t.textContent = state.allow ? '允许 AI 接管操作：开' : '允许 AI 接管操作：关';
  }

  /* ---------------- 工具清单 / 模型列表 ---------------- */
  function prefetchTools(){
    var now = Date.now();
    if (state.tools && (now - state.toolsAt) < 60000) return;
    getJson(API_TOOLS).then(function(j){
      if (j && j.ok){ state.tools = j; state.toolsAt = Date.now(); }
    });
  }
  function refreshProviders(force){
    var now = Date.now();
    if (!force && state.prov && (now - state.provAt) < 30000){ fillProvSelect(); return; }
    if (state.provBusy) return;
    state.provBusy = true;
    getJson(API_PROV).then(function(j){
      state.provBusy = false;
      state.prov = (j && typeof j === 'object') ? j : { ok: false };
      state.provAt = Date.now();
      fillProvSelect();
      try{ syncEnsureNote(); }catch(eN){}
      try{
        if (window.__bmMonWorkLog && force){
          var _pvList = (state.prov && state.prov.providers) || [], _pvAv = 0;
          for (var _pvi = 0; _pvi < _pvList.length; _pvi++){ if (_pvList[_pvi] && _pvList[_pvi].available) _pvAv++; }
          window.__bmMonWorkLog('sys', '刷新模型列表：可用 ' + _pvAv + ' / 共 ' + _pvList.length + ' 个；自动选择：' + String((state.prov && state.prov.auto_pick) || '未知'), { which: 'providers', available: _pvAv, total: _pvList.length });
        }
      }catch(eLogRp){}
    });
  }
  function fillProvSelect(){
    var sel = $('bmAsstProv');
    if (!sel) return;
    var cur = getProvider();
    var arr = (state.prov && state.prov.providers) || [];
    var order = (state.prov && state.prov.default_order) || [];
    var byId = {}, out = [], seen = {}, i;
    for (i = 0; i < arr.length; i++){ if (arr[i] && arr[i].id) byId[arr[i].id] = arr[i]; }
    for (i = 0; i < order.length; i++){ if (byId[order[i]]){ out.push(byId[order[i]]); seen[order[i]] = 1; } }
    for (i = 0; i < arr.length; i++){ if (arr[i] && !seen[arr[i].id]) out.push(arr[i]); }
    var h = '<option value="">自动选择</option>';
    for (i = 0; i < out.length; i++){
      var p = out[i];
      var lb = String(p.label || p.id || '');
      h += '<option value="' + esc(p.id) + '"' + (p.available ? '' : (p.can_load ? ' data-can-load="1"' : '')) + '>' + esc(lb + provSuffix(p)) + '</option>';
    }
    sel.innerHTML = h;
    try{ sel.value = cur; }catch(e){}
    if (sel.value !== cur) sel.value = '';
    state.provider = sel.value || '';
    try{ syncEnsureNote(); }catch(eN2){}
  }

  /* ======================= 本地模型「未启动·可自动加载」+ 选中即自动加载（沿用 W49/W50，不改） ======================= */
  var API_ENSURE = '/api/assistant/ensure_provider';
  var ensureState = { pid: '', busy: false, timer: null, startedAt: 0, note: '', waiters: [] };

  function findProv(id){
    var arr = (state.prov && state.prov.providers) || [];
    for (var i = 0; i < arr.length; i++){ if (arr[i] && arr[i].id === id) return arr[i]; }
    return null;
  }
  function provLabel(id){
    var p = findProv(id);
    return String((p && (p.label || p.id)) || id || '');
  }
  function provSuffix(p){
    if (!p) return '（不可用）';
    if (p.available) return ' ✓';
    var ls = String(p.load_state || '');
    if (ls === 'starting') return '（启动中…）';
    if (ls === 'running') return ' ✓';
    if (p.can_load) return '（未启动 · 选中自动加载）';
    if (ls === 'not_deployed') return '（未部署 · 需先部署模型）';
    if (ls === 'disabled') return '（已停用 · 去 AI 能力启用）';
    if (ls === 'manual') return '（需手动启动）';
    if (ls === 'no_runtime') return '（缺少 llama-server）';
    return '（不可用）';
  }
  function provLabelNow(){
    var id = getProvider();
    var p = id ? findProv(id) : null;
    if (!p && state.prov && state.prov.auto_pick) p = findProv(String(state.prov.auto_pick));
    return p ? String(p.label || p.id || '') : '';
  }
  var _lastEnsureLog = '';
  function setEnsureNote(txt, cls){
    ensureState.note = String(txt || '');
    try{
      var _en = ensureState.note;
      if (_en && _en !== _lastEnsureLog && /本地模型|启动本地|加载超时/.test(_en) && window.__bmMonWorkLog){
        _lastEnsureLog = _en;
        window.__bmMonWorkLog('tool', _en.replace(/^[⏳✓⚠]\s*/, ''), { which: 'ensure', status: String(cls || '') });
      }
    }catch(eLogEn){}
    var el = $('bmAsstProvNote');
    if (!el) return;
    el.textContent = ensureState.note;
    el.className = 'bm-asst-modelnote' + (ensureState.note ? ' show' : '') + (cls ? (' ' + cls) : '');
  }
  function syncEnsureNote(){
    if (ensureState.busy) return;
    var id = getProvider();
    if (!id){ setEnsureNote('自动选择：本地优先 → 在线', ''); return; }
    var p = findProv(id);
    if (!p){ setEnsureNote('', ''); return; }
    if (p.kind !== 'local'){
      setEnsureNote(p.available ? ('在线模型：' + String(p.label || id)) : ('在线模型不可用：' + String(p.note || '未配置 Key')), p.available ? 'ok' : 'bad');
      return;
    }
    if (p.available){ setEnsureNote('本地模型运行中：' + String(p.label || id), 'ok'); return; }
    if (p.load_state === 'starting'){ setEnsureNote('正在启动本地模型：' + String(p.label || id) + '…', 'wait'); return; }
    if (p.can_load){ setEnsureNote('本地模型未启动，发送时自动加载', ''); return; }
    var extra = String(p.deploy_hint || p.note || '');
    setEnsureNote('该本地模型无法自动加载：' + extra, 'bad');
  }
  function settleEnsureWaiters(res){
    var ws = ensureState.waiters.slice();
    ensureState.waiters = [];
    for (var i = 0; i < ws.length; i++){ try{ ws[i](res); }catch(e){ } }
  }
  function stopEnsurePoll(){
    if (ensureState.timer){ clearTimeout(ensureState.timer); ensureState.timer = null; }
  }
  function ensureProvider(id, opts){
    opts = opts || {};
    id = String(id || '').trim();
    return new Promise(function(resolve){
      if (!id){ resolve({ ok: true, skipped: true, state: 'auto' }); return; }
      var p = findProv(id);
      if (p && p.kind && p.kind !== 'local'){ resolve({ ok: true, skipped: true, state: 'online', available: !!p.available }); return; }
      if (p && p.available){ resolve({ ok: true, state: 'running', available: true, already: true }); return; }
      if (p && p.load_state === 'not_deployed'){
        resolve({ ok: false, state: 'not_deployed', reason: 'not_deployed',
          note: String(p.load_note || p.note || '模型文件未部署') + (p.deploy_hint ? ('；' + p.deploy_hint) : '；请打开 设置 → AI 能力 → 推荐与分级 → 点「⚡ 一键部署推荐组合」') });
        return;
      }
      if (p && p.load_state === 'disabled'){
        resolve({ ok: false, state: 'disabled', reason: 'disabled',
          note: String(p.load_note || p.note || '该模型已停用') + (p.deploy_hint ? ('；' + p.deploy_hint) : '；请到 设置 → AI 能力 打勾启用') });
        return;
      }
      if (p && p.load_state === 'manual'){
        resolve({ ok: false, state: 'manual', reason: 'manual_required', note: String(p.load_note || p.note || '该模型需手动启动'), hint: String(p.hint || '') });
        return;
      }
      if (p && p.load_state === 'no_runtime'){
        resolve({ ok: false, state: 'no_runtime', reason: 'exe_missing', note: String(p.load_note || p.note || '缺少 llama-server.exe') });
        return;
      }
      if (p && p.can_load === false && !p.load_state){
        resolve({ ok: false, state: 'unavailable', reason: 'cannot_load', note: String(p.note || '无法自动加载') });
        return;
      }
      ensureState.waiters.push(resolve);
      if (ensureState.busy) return;
      ensureState.busy = true; ensureState.pid = id; ensureState.startedAt = Date.now();
      setEnsureNote('正在启动本地模型：' + provLabel(id) + '…', 'wait');
      toast('正在加载本地模型：' + provLabel(id));
      postJson(API_ENSURE, { provider: id }, 45000, false).then(function(j){
        if (!j || j.ok === false){
          ensureState.busy = false; ensureState.pid = '';
          var msg = String((j && (j.note || j.error)) || '启动请求失败');
          if (j && j.deploy_hint) msg += '（' + j.deploy_hint + '）';
          setEnsureNote('⚠ ' + msg, 'bad');
          toast(msg);
          settleEnsureWaiters({ ok: false, state: (j && (j.state || j.reason)) || 'error', note: msg, detail: j && j.detail });
          return;
        }
        if (j.available || j.state === 'running'){
          ensureState.busy = false; ensureState.pid = '';
          setEnsureNote('本地模型已就绪：' + provLabel(id), 'ok');
          settleEnsureWaiters({ ok: true, state: 'running', available: true, note: String(j.note || '') });
          refreshProviders(true);
          return;
        }
        pollEnsure(id, Date.now());
      });
    });
  }
  function pollEnsure(id, t0){
    var elapsed = Date.now() - t0;
    if (elapsed > 65000){
      ensureState.busy = false; ensureState.pid = '';
      var tm = '本地模型加载超时：' + provLabel(id);
      setEnsureNote(tm, 'bad');
      settleEnsureWaiters({ ok: false, state: 'timeout', reason: 'start_timeout', note: tm });
      return;
    }
    ensureState.timer = setTimeout(function(){
      ensureState.timer = null;
      getJson(API_PROV).then(function(j){
        if (j && typeof j === 'object'){ state.prov = j; state.provAt = Date.now(); }
        var p = findProv(id);
        if (p && (p.available || p.load_state === 'running')){
          ensureState.busy = false; ensureState.pid = '';
          setEnsureNote('本地模型已就绪：' + provLabel(id), 'ok');
          toast('模型已就绪：' + provLabel(id));
          settleEnsureWaiters({ ok: true, state: 'running', available: true });
          refreshProviders(true);
          return;
        }
        var ls = String((p && p.load_state) || '');
        if (p && ls && ls !== 'starting' && ls !== 'running'){
          ensureState.busy = false; ensureState.pid = '';
          var fm = '本地模型加载失败：' + String(p.note || p.load_note || ls);
          setEnsureNote('⚠ ' + fm, 'bad');
          toast(fm);
          settleEnsureWaiters({ ok: false, state: ls, reason: String(p.load_reason || ls), note: fm, hint: String(p.hint || '') });
          fillProvSelect();
          return;
        }
        setEnsureNote('正在启动本地模型：' + provLabel(id) + '…（' + Math.round(elapsed / 1000) + 's）', 'wait');
        pollEnsure(id, t0);
      });
    }, 1500);
  }
  function onProviderPicked(id){
    id = String(id || '');
    if (!id){ setEnsureNote('', ''); return; }
    var p = findProv(id);
    var p = findProv(id);
    if (!p){ return; }
    if (p.kind !== 'local'){
      setEnsureNote(p.available ? ('在线模型：' + String(p.label || id)) : ('在线模型不可用：' + String(p.note || '未配置 Key')), p.available ? 'ok' : 'bad');
    }
    if (p.available){ setEnsureNote('本地模型运行中：' + String(p.label || id), 'ok'); return; }
    ensureProvider(id).then(function(r){
      if (r && r.ok === false){ try{ syncEnsureNote(); }catch(e){ } }
    });
  }

  /* ---------------- 工具/消息辅助 ---------------- */
  function statusLabel(st){
    var map = {
      ok: ['已执行', 'ok'],
      dispatched: ['已派发前端', 'dispatched'],
      denied_need_allow_control: ['已拒绝 · 需允许接管', 'denied'],
      denied_tool_not_allowlisted: ['已拒绝 · 工具不在白名单', 'denied'],
      denied_param_forbidden: ['已拒绝 · 危险参数', 'denied'],
      denied_param_not_allowlisted: ['已拒绝 · 参数未声明', 'denied'],
      invalid_args: ['参数非法', 'failed'],
      failed: ['执行失败', 'failed'],
      pending: ['等待中', 'pending']
    };
    return map[st] || [String(st || '未知'), 'pending'];
  }
  function argsText(args){
    try{
      var s = JSON.stringify(args || {});
      if (s === '{}') return '';
      if (s.length > 110) s = s.slice(0, 110) + '…';
      return s;
    }catch(e){ return ''; }
  }
  function resultText(a){
    if (!a) return '';
    if (a.ui_result && typeof a.ui_result === 'object'){
      return (a.ui_result.ok ? '前端执行成功：' : '前端执行失败：') + String(a.ui_result.detail || '');
    }
    var r = a.result;
    if (!r || typeof r !== 'object') return a.error ? ('错误：' + a.error) : '';
    if (r.error === 'need_allow_control'){
      return '未执行：用户未开启「允许 AI 接管操作」，仅给出建议，未改变任何状态。';
    }
    if (a.exec_status === 'ui_ok') return '前端已执行，等待回报';
    if (r.dispatched === 'frontend' && r.ui_action) return '已派发到前端执行：' + String((r.ui_action && r.ui_action.type) || '');
    var t = '';
    try{ t = JSON.stringify(r); }catch(e){ t = String(r); }
    if (t.length > 260) t = t.slice(0, 260) + '…';
    if (!r.ok && a.error) t = '错误：' + a.error + (t ? (' · ' + t) : '');
    return t;
  }
  function normalizeActions(list){
    var out = [];
    if (!list || !list.length) return out;
    for (var i = 0; i < list.length; i++){
      var a = list[i] || {};
      out.push({
        tool: a.tool || a.name || '?',
        args: (a.args && typeof a.args === 'object') ? a.args : {},
        level: a.level || '', status: a.status || 'pending',
        error: a.error || null, result: a.result || null,
        ui_action: a.ui_action || null, ui_result: null, exec_status: ''
      });
    }
    return out;
  }
  /* 把一次回复里的工具调用（名称/参数/级别/状态/结果/耗时）写入终端日志流（[TOOL] 行） */
  function logToolActions(msg, wallSec){
    try{
      if (!window.__bmMonWorkLog || !msg) return;
      var acts = msg.actions || [];
      for (var i = 0; i < acts.length; i++){
        var a = acts[i] || {};
        var sl = statusLabel(a.status);
        var lv = (a.level === 'read') ? '只读' : (a.level === 'action' ? '操作·需允许接管' : String(a.level || ''));
        var at = argsText(a.args);
        var rt = resultText(a);
        var stTxt = (a.exec_status === 'ui_ok') ? '前端已执行' : ((a.exec_status === 'ui_failed') ? '前端执行失败' : sl[0]);
        window.__bmMonWorkLog('tool', '工具 ' + String(a.tool || '?') + (lv ? ('（' + lv + '）') : '') + (at ? (' 参数 ' + at) : '') + ' → ' + stTxt + (rt ? ('：' + rt) : '') + (wallSec ? (' · 耗时 ' + wallSec + 's') : ''),
          { tool: String(a.tool || ''), level: String(a.level || ''), status: String(a.status || ''), wall_s: wallSec || '' });
      }
    }catch(eLTA){}
  }
  function metaLine(j, wallSec){
    var u = (j && j.usage) || {};
    var tk = (u.prompt_tokens || 0) + '+' + (u.completion_tokens || 0);
    var who = (j && (j.provider_label || j.provider)) || '模型';
    return who + ' · ' + wallSec + 's · tokens ' + tk + ' · 允许接管：' + (j && j.allow_control ? '是' : '否');
  }
  /* 终端流由外壳模块（window.__bmMonWork）统一渲染（#bmAsstLog.bm-term-out）；本模块只在消息变化时通知重绘 */
  function fallbackRender(){
    var log = $('bmAsstLog');
    if (!log) return;
    var h = '';
    for (var i = 0; i < state.msgs.length; i++){
      var m = state.msgs[i] || {};
      var pfx = (m.role === 'user') ? 'PS>' : ((m.role === 'note') ? '[SYS]' : '[AI]');
      h += '<div class="bm-tl k-' + ((m.role === 'user') ? 'user' : ((m.role === 'note') ? 'sys' : 'llm')) + '"><span class="bm-tl-p">' + esc(pfx) + '</span><span class="bm-tl-x">' + esc(String(m.text == null ? '' : m.text)) + '</span></div>';
    }
    log.innerHTML = h;
    log.scrollTop = log.scrollHeight;
  }
  function renderAll(){
    try{ if (typeof window.__bmMonWorkOnMsgs === 'function') window.__bmMonWorkOnMsgs(); }catch(eHub){}
    if (typeof window.__bmMonWorkRenderStream !== 'function'){ try{ fallbackRender(); }catch(e0){} }
    try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.syncInput === 'function') window.__bmConsoleHome.syncInput(); }catch(e1){}
  }

  /* ---------------- 命令发送 ---------------- */
  function setStatus(t){ var el = $('bmAsstStatus'); if (el) el.textContent = String(t || '就绪'); }
  function setBusy(on){
    state.busy = !!on;
    var s = $('bmAsstSend'), st = $('bmAsstStop');
    if (s) s.disabled = !!on;
    if (st) st.disabled = !on;
    setStatus(on ? '正在回复…' : '就绪');
  }
  function onSend(){
    if (state.busy){ toast('请等待上一条回复结束'); return; }
    var inp = $('bmAsstInput');
    var text = inp ? String(inp.value || '').trim() : '';
    if (!text) return;
    if (inp){
      inp.value = '';
      try{ inp.dispatchEvent(new Event('input', { bubbles: true })); }catch(e0){}
    }
    pushHist(text);
    sendChat(text);
  }
  /* 独立窗（Document PiP / window.open）输入行调用：与主输入框同一条链路（历史 + 发送） */
  function sendText(text){
    text = String(text == null ? '' : text).trim();
    if (!text) return false;
    if (state.busy){ toast('请等待上一条回复结束'); return false; }
    pushHist(text);
    sendChat(text);
    return true;
  }
  function sendChat(text){
    state.msgs.push({ role: 'user', text: String(text) });
    try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('user', String(text), { which: 'chat' }); }catch(eLogU){}
    renderAll();
    var pid = getProvider();
    var p = pid ? findProv(pid) : null;
    if (p && p.kind === 'local' && !p.available){
      setBusy(true);
      setStatus('正在启动本地模型…');
      ensureProvider(pid).then(function(r){
        if (!r || r.ok === false){
          setBusy(false);
          var em = (r && (r.note || r.reason)) || '本地模型启动失败';
          state.msgs.push({ role: 'assistant', text: '无法发送：' + em + (r && r.hint ? ('\n引导命令：' + r.hint) : ''), actions: [], meta: '本地模型未就绪 · 未发送', failed: true });
          renderAll();
          return;
        }
        setStatus('正在发送…');
        postChat(text);
      });
      return;
    }
    postChat(text);
  }
  function postChat(text){
    setBusy(true);
    var ctx = collectContext();
    refreshCtxLine();
    var body = {
      message: String(text).slice(0, 2000), provider: getProvider(),
      allow_control: !!state.allow, session_id: state.sid, context: ctx
    };
    var t0 = Date.now();
    postJson(API_CHAT, body, 110000, true).then(function(j){
      var wall = ((Date.now() - t0) / 1000).toFixed(1);
      setBusy(false);
      if (j && j.error === 'aborted'){
        state.msgs.push({ role: 'note', text: '已停止等待（后端可能仍在处理，结果不计入当前对话）' });
        try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('llm', '已停止等待（用户中止，后端可能仍在处理）', { status: 'aborted', wall_s: wall }); }catch(eLogA){}
        renderAll();
        return;
      }
      if (!j || j.ok === false){
        var errTxt = (j && (j.reply || j.error)) || '请求失败';
        var det = (j && j.detail && String(j.detail) !== String(errTxt)) ? ('（' + j.detail + '）') : '';
        var fmsg = { role: 'assistant', text: String(errTxt) + det, actions: normalizeActions((j && j.actions) || []), meta: '失败 · 耗时 ' + wall + 's', failed: true };
        state.msgs.push(fmsg);
        try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('llm', 'AI 回复失败：' + String(errTxt) + det, { status: 'failed', provider: String((j && (j.provider_label || j.provider)) || ''), wall_s: wall }); }catch(eLogF){}
        renderAll();
        runDispatched(fmsg);
        return;
      }
      var msg = {
        role: 'assistant', text: String(j.reply || ''),
        actions: normalizeActions(j.actions), meta: metaLine(j, wall)
      };
      state.msgs.push(msg);
      try{
        var _u = (j && j.usage) || {};
        if (window.__bmMonWorkLog) window.__bmMonWorkLog('llm', String(j.reply || ''), { provider: String((j && (j.provider_label || j.provider)) || ''), wall_s: wall, tokens: ((_u.prompt_tokens || 0) + '+' + (_u.completion_tokens || 0)), actions: msg.actions.length });
        logToolActions(msg, wall);
      }catch(eLogR){}
      renderAll();
      runDispatched(msg);
    });
  }

  function runDispatched(msg){
    var list = [];
    var acts = (msg && msg.actions) || [];
    for (var i = 0; i < acts.length; i++){
      if (acts[i] && acts[i].ui_action && acts[i].status === 'dispatched') list.push(acts[i]);
    }
    if (!list.length) return;
    var chain = Promise.resolve();
    for (var k = 0; k < list.length; k++){
      (function(a){
        chain = chain.then(function(){
          var ui = a.ui_action || {};
          var p;
          if (ui.type === 'regenerate_lyric') p = doRegenerate(ui.args || {});
          else if (ui.type === 'reformat_lyric') p = doReformat(ui.args || {});
          else p = Promise.resolve({ ok: false, detail: '未知前端动作：' + String(ui.type || '') });
          return p.then(function(r){
            a.ui_result = (r && typeof r === 'object') ? r : { ok: false, detail: '无返回' };
            a.exec_status = a.ui_result.ok ? 'ui_ok' : 'ui_failed';
            renderAll();
            reportUi(a.tool, a.args || {}, a.ui_result);
            try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('tool', '前端执行反馈：' + String(a.tool || '?') + (argsText(a.args) ? (' ' + argsText(a.args)) : '') + ' → ' + (a.ui_result.ok ? '成功' : '失败') + '：' + String(a.ui_result.detail || ''), { tool: String(a.tool || ''), ok: !!a.ui_result.ok, exec_status: a.exec_status }); }catch(eLogFr){}
          });
        });
      })(list[k]);
    }
  }
  function reportUi(tool, args, uiResult){
    try{
      postJson(API_ACTION, {
        tool: tool, args: args || {}, allow_control: !!state.allow, session_id: state.sid,
        report_only: true, ui_result: { ok: !!(uiResult && uiResult.ok), detail: String((uiResult && uiResult.detail) || '').slice(0, 180) }
      }, 20000, false);
    }catch(e){}
  }

  /* ---------------- 前端 ui_action 执行（只调既有入口/控件） ---------------- */
  function doRegenerate(args){
    return new Promise(function(resolve){
      var key = String((args && args.key) || curKey() || '');
      var cur = curKey();
      if (!key && !cur){ resolve({ ok: false, detail: '没有指定 key，且当前无播放曲目' }); return; }
      var targetKey = key || cur;
      postJson('/api/lyric/auto_policy/one_click', { key: targetKey, force_refresh: true, allow_local_asr: true }, 30000, false).then(function(j){
        if (j && (j.locked || j.manual_preserved)){
          resolve({ ok: true, locked: true, detail: '该曲受 P0 人工成果保护（未覆盖）：' + targetKey });
          return;
        }
        if (j && j.ok){
          resolve({ ok: true, detail: '已为 ' + targetKey + ' 启动「自适应歌词引擎」一键生成（后台任务 ' + String(j.job_id || j.task_id || '') + '，规则直通/按需模型自动决策）' });
          return;
        }
        postJson('/api/lyric/task/refresh', { key: targetKey, async: true, reason: 'assistant_console' }, 30000, false).then(function(j2){
          if (j2 && j2.ok) resolve({ ok: true, detail: '自适应入口返回异常，已回退调用 /api/lyric/task/refresh（任务 ' + String(j2.task_id || '') + '）' });
          else resolve({ ok: false, detail: '一键生成启动失败：' + String((j && j.error) || (j2 && j2.error) || '未知错误') });
        });
      }, function(){
        postJson('/api/lyric/task/refresh', { key: targetKey, async: true, reason: 'assistant_console' }, 30000, false).then(function(j2){
          if (j2 && j2.ok) resolve({ ok: true, detail: '自适应接口不可达，已回退 /api/lyric/task/refresh（任务 ' + String(j2.task_id || '') + '）' });
          else resolve({ ok: false, detail: '一键生成接口不可达且回退失败' });
        });
      });
    });
  }
  function doReformat(args){
    var applied = [], failed = [];
    args = (args && typeof args === 'object') ? args : {};
    if (args.font_scale != null && args.font_scale !== ''){
      var fs = Number(args.font_scale);
      if (isFinite(fs)){
        fs = Math.round(Math.max(0.8, Math.min(1.8, fs)) * 10) / 10;
        try{
          var rng = $('rngLyricScale');
          if (rng){
            rng.value = String(fs);
            try{ rng.dispatchEvent(new Event('input', { bubbles: true })); }catch(e0){}
            applied.push('字号倍率=' + fs.toFixed(1) + 'x');
          } else failed.push('未找到歌词字号滑块 #rngLyricScale');
        }catch(e1){ failed.push('字号设置失败：' + String((e1 && e1.message) || e1)); }
      } else failed.push('font_scale 非法');
    }
    if (args.show != null){
      var want = (args.show === true || args.show === 'true' || args.show === '1' || args.show === 1);
      try{
        var curShown = null;
        try{ if (window.__bmLyrBridge && typeof window.__bmLyrBridge.lyricShownNow === 'boolean') curShown = window.__bmLyrBridge.lyricShownNow; }catch(e2){}
        if (curShown !== null && curShown === want){
          applied.push(want ? '歌词已是显示状态' : '歌词已是隐藏状态');
        } else {
          var tg = document.querySelector('[data-w14-act="lyricToggle"]');
          if (tg){ tg.click(); applied.push(want ? '显示歌词' : '隐藏歌词'); }
          else failed.push('未找到歌词显隐控件');
        }
      }catch(e3){ failed.push('显隐设置失败：' + String((e3 && e3.message) || e3)); }
    }
    if (args.text_align != null && args.text_align !== ''){
      var al = String(args.text_align).toLowerCase();
      if (al === 'center' || al === 'left' || al === 'right'){
        try{
          var sel = $('fltAlign');
          if (sel){
            sel.value = al;
            try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e4){}
            applied.push('对齐=' + (al === 'center' ? '居中' : (al === 'left' ? '左对齐' : '右对齐')));
          } else failed.push('未找到歌词对齐控件 #fltAlign');
        }catch(e5){ failed.push('对齐设置失败：' + String((e5 && e5.message) || e5)); }
      } else failed.push('text_align 仅支持 center/left/right');
    }
    if (!applied.length && !failed.length) failed.push('未给出可应用的版式参数（font_scale / show / text_align）');
    var ok = applied.length > 0 && failed.length === 0;
    var detail = (applied.length ? ('已应用：' + applied.join('，')) : '') + (failed.length ? ((applied.length ? '；' : '') + '未应用：' + failed.join('，')) : '');
    return Promise.resolve({ ok: ok, detail: detail });
  }

  /* ---------------- 工具直调（供 __bmAssistant.sendQuick / 旧桥接；不占终端界面版面） ---------------- */
  function runAction(tool, args){
    if (state.busy){ toast('正在等待上一条请求…'); return; }
    setBusy(true);
    var ctx = collectContext();
    refreshCtxLine();
    var body = { tool: tool, args: args || {}, allow_control: !!state.allow, session_id: state.sid, provider: getProvider(), context: ctx };
    var t0 = Date.now();
    postJson(API_ACTION, body, 110000, true).then(function(j){
      var wall = ((Date.now() - t0) / 1000).toFixed(1);
      setBusy(false);
      if (!j || (j.ok === false && !(j.actions && j.actions.length))){
        state.msgs.push({ role: 'assistant', text: '快捷操作失败：' + String((j && (j.reply || j.error)) || '无返回'), actions: [], meta: '失败 · ' + wall + 's', failed: true });
        try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('tool', '快捷操作失败：' + String(tool || '') + ' → ' + String((j && (j.reply || j.error)) || '无返回'), { tool: String(tool || ''), ok: false, wall_s: wall }); }catch(eLogQ1){}
        renderAll();
        return;
      }
      var msg = { role: 'assistant', text: String(j.reply || ''), actions: normalizeActions(j.actions), meta: metaLine(j, wall) };
      state.msgs.push(msg);
      try{ if (window.__bmMonWorkLog){ window.__bmMonWorkLog('tool', '快捷操作 ' + String(tool || '') + (argsText(args) ? (' 参数 ' + argsText(args)) : '') + ' → ' + String(j.reply || '').slice(0, 600), { tool: String(tool || ''), ok: true, wall_s: wall }); logToolActions(msg, wall); } }catch(eLogQ2){}
      renderAll();
      runDispatched(msg);
    });
  }
  function showTools(){
    function render(j){
      var ts = (j && j.tools) || [];
      var lines = ['当前可用工具（共 ' + ts.length + ' 个；模型供给自动选择：' + String((state.prov && state.prov.auto_pick) || '未知') + '）：'];
      for (var i = 0; i < ts.length; i++){
        var t = ts[i] || {};
        lines.push((t.level === 'read' ? '· [只读] ' : '· [操作 · 需允许接管] ') + String(t.name || '') + ' — ' + String(t.description || ''));
      }
      state.msgs.push({ role: 'assistant', text: lines.join('\n'), actions: [], meta: '工具清单 · GET /api/assistant/tools' });
      renderAll();
    }
    if (state.tools){ render(state.tools); return; }
    state.msgs.push({ role: 'user', text: '[快捷] 查看可用工具与权限' });
    getJson(API_TOOLS).then(function(j){
      if (j && j.ok){ state.tools = j; state.toolsAt = Date.now(); render(j); return; }
      state.msgs.push({ role: 'assistant', text: '读取工具清单失败：后端尚未加载 /api/assistant/tools（合入补丁并重启后台后生效）', actions: [], failed: true });
      renderAll();
    });
  }
  function onQuick(kind){
    if (kind === 'tools'){ showTools(); return; }
    if (kind === 'now'){
      state.msgs.push({ role: 'user', text: '[快捷] 查看当前播放与歌词状态' });
      runAction('get_now_playing', {});
      return;
    }
    if (kind === 'logs'){
      state.msgs.push({ role: 'user', text: '[快捷] 读取最近运行日志（10 条）' });
      runAction('get_recent_logs', { limit: 10 });
      return;
    }
    var key = curKey();
    if (kind === 'proof'){
      state.msgs.push({ role: 'user', text: '[快捷] 校对当前歌词' });
      var pa = { max_lines: 80 };
      if (key) pa.key = key;
      runAction('proofread_lyric', pa);
      return;
    }
    if (kind === 'regen'){
      state.msgs.push({ role: 'user', text: '[快捷] 重新生成当前曲歌词（' + (key || '未在播放') + '）' });
      runAction('regenerate_lyric', key ? { key: key } : {});
      return;
    }
    if (kind === 'fmt'){
      var cur = 1;
      try{ cur = parseFloat(safeGet('lyric_scale', '1') || '1'); if (!isFinite(cur)) cur = 1; }catch(e){ cur = 1; }
      var next = cur >= 1.5 ? 1.0 : Math.round((cur + 0.2) * 10) / 10;
      state.msgs.push({ role: 'user', text: '[快捷] 调整歌词版式：字号 ' + next.toFixed(1) + 'x' });
      runAction('reformat_lyric', { font_scale: next });
      return;
    }
  }

  /* ---------------- 入口：工具栏「>_ 控制台」按钮 + 打开同一控制台窗口 ---------------- */
  function ensureToolbarEntry(){
    try{
      var tool = $('bmW18Tool');
      if (!tool) return;
      var b = $('bmAsstToolBtn');
      if (!b){
        b = document.createElement('button');
        b.type = 'button';
        b.id = 'bmAsstToolBtn';
        b.className = 'w18-sbtn w18-act bm-asst-entry';
        b.addEventListener('click', function(e){
          try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
          openAssistant();
        }, true);
        var bar = $('bmS2P2MonBar');
        if (bar && bar.parentNode === tool && bar.nextSibling) tool.insertBefore(b, bar.nextSibling);
        else tool.appendChild(b);
      }
      b.title = '打开控制台（命令 / 日志 / 性能 / 任务）';
      b.innerHTML = '&gt;_ 控制台';
    }catch(e){}
  }
  function openAssistant(){
    ensureToolbarEntry();
    var m = $('bmMonConsoleModal');
    if (!(m && m.classList.contains('bm-mc-open'))){
      try{
        if (typeof window.__bmOpenMonitorConsole === 'function') window.__bmOpenMonitorConsole();
        else {
          var p = document.querySelector('#bmW10SetPanel [data-w14-act="monConsole"]');
          if (p) p.click();
        }
      }catch(e1){}
    }
    var tries = 0;
    var timer = setInterval(function(){
      tries++;
      var mm = $('bmMonConsoleModal');
      if (mm && mm.classList.contains('bm-mc-open')){
        if (injectUi()){
          clearInterval(timer);
          activateTab();
          return;
        }
      }
      if (tries >= 25) clearInterval(timer);
    }, 80);
  }
  function wrapOpen(){
    try{
      var orig = window.__bmOpenMonitorConsole;
      if (typeof orig === 'function' && !orig.__bmAsstWrapped){
        var w = function(){
          var r = orig.apply(this, arguments);
          try{ setTimeout(function(){ try{ injectUi(); }catch(e){} }, 0); }catch(e0){}
          return r;
        };
        w.__bmAsstWrapped = true;
        window.__bmOpenMonitorConsole = w;
      }
    }catch(e){}
  }

  /* ---------------- 初始化 ---------------- */
  function start(){
    loadHist();
    wrapOpen();
    ensureToolbarEntry();
    try{ document.addEventListener('click', function(){ setTimeout(ensureToolbarEntry, 80); }, true); }catch(e1){}
    setTimeout(function(){ wrapOpen(); ensureToolbarEntry(); }, 800);
    setTimeout(function(){ wrapOpen(); ensureToolbarEntry(); }, 2400);
  }
  state.allow = getAllow();
  state.provider = getProvider();
  state.sid = makeSid();
  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
    else setTimeout(start, 0);
  }catch(e0){ start(); }

  window.__bmAssistant = {
    version: VER,
    terminal: true,
    open: openAssistant,
    activateTab: activateTab,
    inject: injectUi,
    send: function(text){ return sendChat(String(text || '')); },
    sendText: function(text){ return sendText(text); },
    runAction: function(tool, args){ return runAction(tool, args); },
    /* W48 兼容桥接：复用同一份消息 / 允许接管开关(LS bm_assistant_allow_control) / 模型选择(LS bm_assistant_provider) */
    msgs: function(){ return state.msgs.slice(); },
    getAllow: getAllow,
    setAllow: function(on){ setAllow(!!on); return state.allow; },
    setProvider: function(id){ state.provider = String(id || ''); safeSet(LS_PROV, state.provider); return getProvider(); },
    clearMsgs: function(){ var _n = state.msgs.length; state.msgs = []; try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '清空对话（原有 ' + _n + ' 条消息）', { which: 'clear' }); }catch(eLogCl2){} renderAll(); },
    sendQuick: onQuick,
    stop: function(){ if (state.xhr){ try{ state.xhr.abort(); }catch(e){} } setBusy(false); },
    /* W49 兼容：本地模型按需自动加载（选中即加载 / 发送前 ensure / providers 可加载提示） */
    ensureProvider: function(id, opts){ return ensureProvider(id, opts); },
    refreshProviders: function(force){ refreshProviders(!!force); },
    provSuffix: provSuffix,
    providerInfo: function(id){ return findProv(id); },
    pickProvider: function(id){ state.provider = String(id || ''); safeSet(LS_PROV, state.provider); try{ onProviderPicked(state.provider); }catch(ePk){} return getProvider(); },
    ensureState: function(){ return { pid: ensureState.pid, busy: !!ensureState.busy, note: ensureState.note }; },
    providers: function(){ return state.prov || null; },
    provLabelNow: function(){ return provLabelNow(); },
    busy: function(){ return !!state.busy; },
    collectContext: collectContext,
    history: function(){ return state.hist.slice(); },
    state: function(){
      var m = $('bmMonConsoleModal');
      return {
        version: VER,
        injected: !!(m && m.querySelector('#' + PANE_ID)),
        modalOpen: !!(m && m.classList.contains('bm-mc-open')),
        tabActive: !!(m && m.querySelector('[data-mc-pane="' + TAB + '"].on')),
        tabBtn: false,
        allow: !!state.allow, provider: getProvider(), busy: !!state.busy, msgs: state.msgs.length,
        toolbarEntry: !!$('bmAsstToolBtn'), toolbarEntryText: $('bmAsstToolBtn') ? String($('bmAsstToolBtn').textContent || '') : '',
        input: !!$('bmAsstInput'), send: !!$('bmAsstSend'),
        provCount: ((state.prov && state.prov.providers) || []).length,
        toolCount: ((state.tools && state.tools.tools) || []).length,
        hist: state.hist.length
      };
    }
  };
})();
