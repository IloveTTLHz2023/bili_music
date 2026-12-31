
/* ===== W54 控制台首页实时层（自包含 IIFE，幂等 window.__bmConsoleHome；只读接口，不改播放/歌词/曲库）=====
   ① 性能监控条 #bmPerfStrip：位于首页第一排筛选按钮右侧（.bm-home-top 内，宽度不够整条换行右侧）；
      数据：GET /api/perf/tasks（sys.cpu_pct/gpu_pct/gpu_mem_mb/mem_used_mb/mem_total_mb + tasks）+ 最近模型/耗时（__bmAssistant 或 /api/assistant/providers）；
      仅控制台打开（#bmMonConsoleModal.bm-mc-open）且页面可见时 2.5s 轮询，关闭/隐藏即停；失败静默隐藏（不弹提示、不写日志）；按窗口宽度打档：w1 CPU/GPU · w2 +显存/内存 · w3 +模型/后台任务。
   ② AI 任务进度条 #bmAiTaskBar：终端状态条（阶段流水线 + 步骤 x/y + 百分比 + 当前任务高亮 + 最近历史回看 + 空闲收起为简洁完成摘要）；
      数据：__bmMonWorkLog 事件流（USER/AI/TOOL/SYS/FX，本地即时）+ __bmMonWork.events()（合并 ui_events）+ /api/monitor/log（onLogs 钩子，歌词/识曲完成摘要）
           + /api/ui/commands/log + /api/ui/state（MCP 控制 / UI 指令执行）+ /api/perf/tasks（后台 AI 任务）+ 模型自动加载（ensure 事件 / providers load_state）；
      仅控制台打开且可见时 2.5s 轻量轮询；本地事件即时刷新（40ms 合并渲染）；主线程不跑 rAF、不每帧写 DOM（仅在文本变化时写 textContent / 缓存 html）。
   ③ 输入行 #bmAsstGhost：空闲时在 PS> 行内轮显淡色提示，hover/聚焦显示简短按键说明；不新增输入控件（发送/历史逻辑仍在 bmAssistantJs）。 */
(function(){
  'use strict';
  if (window.__bmConsoleHomeInit) return;
  window.__bmConsoleHomeInit = true;

  var VER = 'w54-console-home-1.0.0';
  var API_PERF = '/api/perf/tasks';
  var API_UI_LOG = '/api/ui/commands/log?limit=20';
  var API_UI_STATE = '/api/ui/state';
  var API_PROV = '/api/assistant/providers';
  var POLL_MS = 2500;
  var GHOST_IDLE = ['在这里输入文字…', 'Enter 发送 · Shift+Enter 换行', '试试：重新生成歌词', '试试：看最近日志', '试试：把歌词字号调到 1.3'];
  var GHOST_HELP = '在这里输入文字 · Enter 发送 · Shift+Enter 换行 · ↑↓ 历史';

  var S = {
    attached: false, observed: false, open: false, live: false,
    timer: null, tickTimer: null, pollBusy: false, seq: 0, pollAt: 0,
    perfEl: null, barEl: null, lastW: 0,
    perf: { ok: false, visible: false, level: 0, at: 0, sys: {}, tasks: [] },
    prov: { at: 0, list: null, starting: '' },
    ui: { pending: 0, fresh: false, at: 0, exec: 0 },
    uiLog: { at: 0 },
    mcpMap: {}, mcpTasks: [],
    bgTasks: [],
    tasks: [], curChat: null, seqTask: 0,
    seenEv: {}, seenN: 0,
    histOpen: false, viewId: '',
    renderTimer: null, lastHead: null, lastLog: null, lastLlm: null, modelLoading: false,
    G: { idx: 0, timer: null, help: false, focus: false, hover: false, cur: '', swapT: null }
  };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c];
    });
  }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function nowS(){ return Date.now() / 1000; }
  function trunc(s, n){ s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim(); return s.length > n ? (s.slice(0, Math.max(0, n - 1)) + '…') : s; }
  function pad2(x){ return String(x).padStart(2, '0'); }
  function fmtClock(ts){
    var n = Number(ts); if (!isFinite(n) || n <= 0) return '—';
    if (n > 1e11) n = n / 1000;
    try{ var d = new Date(n * 1000); return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds()); }catch(e){ return '—'; }
  }
  function fmtPct(v){ if (v == null) return '—'; var n = Number(v); return isFinite(n) ? (Math.round(n) + '%') : '—'; }
  function pctLevel(v){ if (v == null) return 0; var n = Number(v); if (!isFinite(n)) return 0; return n >= 85 ? 3 : (n >= 60 ? 2 : 0); }
  function memText(used, total){
    if (used == null) return '—';
    var u = Number(used); if (!isFinite(u)) return '—';
    var s = String(Math.round(u / 102.4) / 10);
    if (total != null && isFinite(Number(total)) && Number(total) > 0) return s + '/' + Math.round(Number(total) / 1024) + 'G';
    return s + 'G';
  }
  function fmtMs(v){ var n = Number(v); if (!isFinite(n) || n < 0) return '—'; return n >= 1000 ? ((n / 1000).toFixed(1) + 's') : (Math.round(n) + 'ms'); }
  function fmtSec(v){ var n = Number(v); if (!isFinite(n) || n < 0) return '—'; return n >= 60 ? (Math.round(n / 6) / 10 + '分') : (Math.round(n) + 's'); }
  function durText(sec){ var n = Number(sec); if (!isFinite(n) || n < 0) return ''; return n >= 10 ? (Math.round(n) + 's') : ((Math.round(n * 10) / 10) + 's'); }
  function elapsedS(t0, now){ var d = Math.max(0, (Number(now) || nowS()) - (Number(t0) || 0)); return d >= 10 ? String(Math.round(d)) : String(Math.round(d * 10) / 10); }
  function setText(el, txt){ if (!el) return; txt = String(txt == null ? '' : txt); if (el.textContent !== txt) el.textContent = txt; }
  function setHtml(el, html){
    if (!el) return; html = String(html == null ? '' : html);
    if (el.__bmH === html) return;
    el.__bmH = html; el.innerHTML = html;
  }
  function qs(root, sel){ try{ return root && root.querySelector ? root.querySelector(sel) : null; }catch(e){ return null; } }
  function setLevel(item, lv){
    if (!item || !item.classList) return;
    item.classList.toggle('lv2', lv === 2);
    item.classList.toggle('lv3', lv === 3);
  }
  function getJson(url, timeout){
    try{
      if (typeof fetch !== 'function') return Promise.resolve({ ok: false, error: 'no_fetch' });
      var ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
      var timer = ctl ? setTimeout(function(){ try{ ctl.abort(); }catch(e){} }, timeout || 6000) : null;
      var opt = { method: 'GET', cache: 'no-store', headers: { 'Accept': 'application/json' } };
      if (ctl) opt.signal = ctl.signal;
      return fetch(url, opt).then(function(r){
        if (timer) clearTimeout(timer);
        return r.text().then(function(tx){
          var j = null; try{ j = tx ? JSON.parse(tx) : null; }catch(e){ j = null; }
          if (j && typeof j === 'object') return j;
          return { ok: false, error: 'HTTP ' + (r && r.status) };
        });
      }).catch(function(err){ if (timer) clearTimeout(timer); return { ok: false, error: String((err && err.message) || err) }; });
    }catch(e0){ return Promise.resolve({ ok: false, error: String(e0) }); }
  }

  /* ============================ 1) 模型名 / 事件 → 任务 ============================ */
  function curModelLabel(){
    try{ var a = window.__bmAssistant; if (a && typeof a.provLabelNow === 'function'){ var l = a.provLabelNow(); if (l) return String(l).slice(0, 20); } }catch(e){}
    try{
      var sel = $('bmAsstProv');
      if (sel && sel.selectedOptions && sel.selectedOptions[0]){
        var tx = String(sel.selectedOptions[0].textContent || '').replace(/（.*$/, '').replace(/\s*[✓⚠].*$/, '').trim();
        if (tx && tx !== '自动选择') return tx.slice(0, 20);
      }
    }catch(e2){}
    return '';
  }
  function evSig(e){
    return String((e && e.kind) || '') + '|' + String(Math.round((Number(e && e.ts) || 0) * 10)) + '|' + String((e && e.text) || '').slice(0, 48);
  }
  function markSeen(k){
    S.seenEv[k] = 1; S.seenN++;
    if (S.seenN > 1500){ S.seenEv = {}; S.seenN = 0; S.seenEv[k] = 1; S.seenN = 1; }
  }
  function mkTask(kind, title){
    var t = {
      id: 'tk' + (++S.seqTask), kind: kind, title: String(title || ''), startedAt: nowS(), endedAt: 0, status: 'running',
      model: '', gen: { state: 'pending', wall: '', tokens: '' }, tools: [], fx: { state: 'skip', detail: '' },
      note: '', __fin: null
    };
    S.tasks.push(t);
    if (S.tasks.length > 16) S.tasks.splice(0, S.tasks.length - 16);
    return t;
  }
  function latestChat(){
    for (var i = S.tasks.length - 1; i >= 0; i--){ if (S.tasks[i].kind === 'chat') return S.tasks[i]; }
    return null;
  }
  function toolDup(tt, name, state, ts){
    var a = tt.tools || [];
    for (var i = a.length - 1; i >= 0 && i >= a.length - 3; i--){
      if (a[i].name === name && a[i].state === state && Math.abs((a[i].ts || 0) - ts) < 1.6) return true;
    }
    return false;
  }
  function scheduleFinalize(tt, ms){
    if (!tt) return;
    if (tt.__fin){ try{ clearTimeout(tt.__fin); }catch(e){} tt.__fin = null; }
    tt.__fin = setTimeout(function(){
      tt.__fin = null;
      try{
        if (!tt || tt.kind !== 'chat' && tt.kind !== 'tool') return;
        if (tt.status !== 'tools') return;
        var act = false, fail = false;
        for (var i = 0; i < (tt.tools || []).length; i++){ if (tt.tools[i].state === 'active') act = true; if (tt.tools[i].state === 'fail') fail = true; }
        if (act) return;
        tt.status = fail ? 'done' : 'done';
        if (fail && (!tt.fx || tt.fx.state === 'skip')) tt.fx = { state: 'fail', detail: '' };
        tt.endedAt = nowS();
        if (S.curChat === tt) S.curChat = null;
        scheduleRender();
      }catch(e){}
    }, ms || 600);
    try{ if (tt.__fin && tt.__fin.unref) tt.__fin.unref(); }catch(e2){}
  }
  function ensureFromEvent(text, stt, ts){
    var m = /[「『]([^」』]+)[」』]/.exec(text);
    var label = m ? String(m[1]).slice(0, 24) : '';
    var cur = null;
    for (var i = S.tasks.length - 1; i >= 0; i--){ if (S.tasks[i].kind === 'ensure'){ cur = S.tasks[i]; break; } }
    if (stt === 'wait' || /正在启动|正在加载/.test(text)){
      if (!cur || cur.status !== 'running'){
        cur = mkTask('ensure', label || '本地模型');
        cur.model = label || '本地模型'; cur.status = 'running';
        cur.gen = { state: 'active', wall: '', tokens: '' }; cur.fx = { state: 'skip', detail: '' };
        S.viewId = '';
      } else if (label){ cur.model = label; cur.title = label; }
      S.modelLoading = true;
      return;
    }
    if (stt === 'ok' || /已就绪/.test(text)){
      S.modelLoading = false;
      if (cur && cur.status === 'running'){ cur.status = 'done'; cur.endedAt = ts || nowS(); cur.note = '已就绪'; cur.gen = { state: 'done', wall: '', tokens: '' }; }
      return;
    }
    if (stt === 'bad' || /失败|超时/.test(text)){
      S.modelLoading = false;
      if (cur && cur.status === 'running'){ cur.status = 'failed'; cur.endedAt = ts || nowS(); cur.note = trunc(text, 40); cur.gen = { state: 'fail', wall: '', tokens: '' }; }
    }
  }
  function applyEvent(ev){
    if (!ev) return;
    var kind = String(ev.kind || 'sys');
    var text = String(ev.text == null ? '' : ev.text);
    var meta = (ev.meta && typeof ev.meta === 'object') ? ev.meta : {};
    var ts = Number(ev.ts) || nowS();
    if (kind === 'user'){
      if (meta.which === 'chat'){
        var t = mkTask('chat', text);
        t.model = curModelLabel();
        t.gen = { state: 'active', wall: '', tokens: '' };
        t.tools = []; t.fx = { state: 'skip', detail: '' }; t.status = 'running';
        S.curChat = t; S.viewId = '';
      }
      return;
    }
    if (kind === 'llm'){
      S.lastLlm = { label: String(meta.provider || curModelLabel() || ''), wall: (meta.wall_s != null ? String(meta.wall_s) : ''), ts: ts };
      var ct = S.curChat;
      if (!ct || (ct.status !== 'running' && ct.status !== 'tools')){ ct = mkTask('chat', ''); ct.model = ''; }
      if (meta.provider) ct.model = String(meta.provider);
      var stt = String(meta.status || '');
      var wall = (meta.wall_s != null) ? String(meta.wall_s) : '';
      var toks = (meta.tokens != null) ? String(meta.tokens) : '';
      if (stt === 'aborted'){
        ct.gen = { state: 'fail', wall: wall, tokens: toks }; ct.status = 'aborted'; ct.endedAt = ts; ct.note = '已停止';
      } else if (stt === 'failed'){
        ct.gen = { state: 'fail', wall: wall, tokens: toks }; ct.status = 'failed'; ct.endedAt = ts; ct.note = trunc(text, 40);
      } else {
        ct.gen = { state: 'done', wall: wall, tokens: toks };
        if (Number(meta.actions || 0) > 0){ ct.status = 'tools'; scheduleFinalize(ct, 2600); }
        else { ct.status = 'done'; ct.endedAt = ts; }
      }
      if (ct.status !== 'running' && ct.status !== 'tools'){
        if (S.curChat === ct) S.curChat = null;
      } else if (ct.__fin == null) {
        scheduleFinalize(ct, 4000);
      }
      return;
    }
    if (kind === 'tool'){
      var mt = meta.tool ? String(meta.tool) : '';
      if (meta.which === 'ensure'){ ensureFromEvent(text, String(meta.status || ''), ts); return; }
      if (!mt) return;
      var tt = S.curChat, i;
      if (!tt || (tt.status !== 'running' && tt.status !== 'tools')){
        var prev = latestChat();
        if (prev && prev.status === 'tools' && (ts - (prev.startedAt || 0)) < 120){ tt = prev; S.curChat = prev; }
      }
      if (!tt || (tt.kind === 'chat' && tt.status !== 'running' && tt.status !== 'tools')){
        tt = mkTask('tool', mt); tt.model = '工具直调';
        tt.gen = { state: 'done', wall: (meta.wall_s != null ? String(meta.wall_s) : ''), tokens: '' }; tt.status = 'running';
        tt.fx = { state: 'skip', detail: '' };
        S.viewId = '';
      }
      var isFx = /^前端执行反馈/.test(text) || meta.exec_status === 'ui_ok' || meta.exec_status === 'ui_failed';
      if (isFx){
        var ok = (meta.ok === true || meta.exec_status === 'ui_ok');
        tt.fx = { state: ok ? 'done' : 'fail', detail: trunc(text.replace(/^前端执行反馈：/, ''), 46) };
        var found = false;
        for (i = 0; i < (tt.tools || []).length; i++){
          if (tt.tools[i].name === mt && tt.tools[i].state !== 'done' && tt.tools[i].state !== 'fail'){ tt.tools[i].state = ok ? 'done' : 'fail'; found = true; break; }
        }
        if (!found && !toolDup(tt, mt, ok ? 'done' : 'fail', ts)) tt.tools.push({ name: mt, state: ok ? 'done' : 'fail', ts: ts });
        tt.status = ok ? 'done' : 'failed'; tt.endedAt = ts;
        if (tt.__fin){ try{ clearTimeout(tt.__fin); }catch(e1){} tt.__fin = null; }
        if (S.curChat === tt) S.curChat = null;
        return;
      }
      var mst = String(meta.status || '');
      var tstate = (mst === 'ok' || mst === 'ui_ok' || meta.ok === true) ? 'done'
        : ((mst.indexOf('denied') === 0 || mst === 'failed' || mst === 'invalid_args' || mst === 'ui_failed' || meta.ok === false) ? 'fail' : 'active');
      if (!toolDup(tt, mt, tstate, ts)) tt.tools.push({ name: mt, state: tstate, ts: ts });
      if (tstate === 'active' && tt.fx && tt.fx.state === 'skip') tt.fx = { state: 'pending', detail: '' };
      if (tt.kind === 'tool'){
        tt.status = 'done'; tt.endedAt = ts;
        tt.fx = { state: (tstate === 'fail' ? 'fail' : (tstate === 'done' ? 'done' : 'skip')), detail: '' };
        if (meta.wall_s != null) tt.gen = { state: 'done', wall: String(meta.wall_s), tokens: '' };
      } else if (tstate === 'fail'){
        tt.fx = { state: 'fail', detail: mt };
      }
      if (tt.kind === 'chat' && tt.status === 'tools'){
        var act = false;
        for (i = 0; i < tt.tools.length; i++){ if (tt.tools[i].state === 'active') act = true; }
        scheduleFinalize(tt, act ? 12000 : 520);
      }
    }
  }
  function applyTests(evOrArr){
    var arr = Object.prototype.toString.call(evOrArr) === '[object Array]' ? evOrArr : [evOrArr];
    arr.sort(function(a, b){ return (Number(a && a.ts) || 0) - (Number(b && b.ts) || 0); });
    for (var i = 0; i < arr.length; i++){ try{ applyEvent(arr[i]); }catch(e){} }
  }

  /* ============================ 2) 轮询结果 → 状态 ============================ */
  function perfHasData(){
    var s = S.perf.sys || {};
    return s.cpu_pct != null || s.gpu_pct != null || s.gpu_mem_mb != null || s.mem_used_mb != null;
  }
  function perfFail(){
    S.perf.ok = false; S.perf.visible = false; S.perf.sys = {}; S.perf.tasks = []; S.bgTasks = [];
  }
  function applyPerf(j){
    if (!j || j.ok === false || !j.sys || typeof j.sys !== 'object'){ perfFail(); return; }
    S.perf.ok = true; S.perf.at = Date.now(); S.perf.sys = j.sys || {};
    S.perf.tasks = Object.prototype.toString.call(j.tasks) === '[object Array]' ? j.tasks : [];
    var bg = [], now = nowS();
    for (var i = 0; i < S.perf.tasks.length; i++){
      var t = S.perf.tasks[i] || {};
      bg.push({
        id: 'bg:' + String(t.kind || 'task') + ':' + String(t.key || t.id || i), kind: 'bg',
        title: String(t.kind_name || t.kind || '后台任务'), name: String(t.name || t.key || ''), stage: String(t.stage || ''),
        pct: (t.pct != null && isFinite(Number(t.pct))) ? clamp(t.pct, 0, 100) : 0,
        elapsed: (t.elapsed != null ? Number(t.elapsed) : null), eta: (t.eta != null ? Number(t.eta) : null),
        device: String(t.device || ''), startedAt: now - Number(t.elapsed || 0), endedAt: 0, status: 'running', tools: [], gen: { state: 'pending' }, fx: { state: 'skip', detail: '' }, model: ''
      });
    }
    S.bgTasks = bg;
    S.perf.visible = perfHasData();
  }
  function shortArgs(a){
    if (a == null) return '';
    if (typeof a === 'string') return trunc(a, 44);
    try{ var s = JSON.stringify(a); if (s === '{}' || s === 'null') return ''; return trunc(s, 44); }catch(e){ return ''; }
  }
  function applyUiLog(j){
    if (!j || j.ok === false || Object.prototype.toString.call(j.items) !== '[object Array]') return;
    S.uiLog.at = Date.now();
    for (var i = 0; i < j.items.length; i++){
      var it = j.items[i] || {};
      var id = String(it.id || '');
      if (!id) continue;
      var t = S.mcpMap[id];
      if (!t){
        t = { id: 'mcp:' + id, kind: 'mcp', title: String(it.action || '指令'), action: String(it.action || ''), source: String(it.source || ''), session: String(it.session || ''),
          startedAt: (Number(it.ts) || 0), endedAt: 0, status: 'running', ok: null, elapsed: null, err: '', args: '', tools: [],
          gen: { state: 'pending' }, fx: { state: 'pending', detail: '' }, model: '' };
        S.mcpMap[id] = t; S.mcpTasks.push(t);
      }
      var its = Number(it.ts) || 0;
      if (its > 1e11) its = its / 1000;
      if (it.ev === 'command'){
        t.startedAt = its || t.startedAt || (Date.now() / 1000);
        t.action = String(it.action || t.action); t.title = t.action;
        t.source = String(it.source || t.source || 'unknown');
        t.session = String(it.session || t.session || '');
        t.args = shortArgs(it.args) || t.args;
        if (t.status === 'done' || t.status === 'failed' || t.status === 'expired'){ /* 保持终态 */ } else t.status = 'running';
      } else if (it.ev === 'result'){
        t.ok = !!it.ok; t.status = it.ok ? 'done' : 'failed';
        t.endedAt = its || (Date.now() / 1000);
        t.elapsed = (it.elapsed_ms != null && isFinite(Number(it.elapsed_ms))) ? Math.round(Number(it.elapsed_ms)) : t.elapsed;
        t.err = String(it.error || '');
        t.fx = { state: it.ok ? 'done' : 'fail', detail: trunc(t.err, 40) };
      } else if (it.ev === 'expire'){
        if (t.status === 'running'){ t.status = 'expired'; t.endedAt = its || (Date.now() / 1000); t.fx = { state: 'fail', detail: '过期未执行' }; }
      }
    }
    if (S.mcpTasks.length > 24){
      S.mcpTasks.sort(function(a, b){ return (a.startedAt || 0) - (b.startedAt || 0); });
      var drop = S.mcpTasks.slice(0, S.mcpTasks.length - 24);
      for (var d = 0; d < drop.length; d++){ try{ delete S.mcpMap[String(drop[d].id || '').replace(/^mcp:/, '')]; }catch(e){} }
      S.mcpTasks = S.mcpTasks.slice(-24);
    }
  }
  function applyUiState(j){
    if (!j || j.ok === false) return;
    S.ui.at = Date.now();
    S.ui.pending = Math.max(0, parseInt(j.pending, 10) || 0);
    S.ui.fresh = !!j.fresh;
    var ex = 0; try{ ex = Number(j.state && j.state.bridge && j.state.bridge.exec_count) || 0; }catch(e){ ex = 0; }
    S.ui.exec = ex;
  }
  function applyProv(j){
    if (!j || j.ok === false || Object.prototype.toString.call(j.providers) !== '[object Array]') return;
    S.prov.at = Date.now(); S.prov.list = j.providers;
    var starting = null, i, p;
    for (i = 0; i < j.providers.length; i++){ p = j.providers[i] || {}; if (String(p.kind || '') === 'local' && String(p.load_state || '') === 'starting') starting = p; }
    var run = null;
    for (i = S.tasks.length - 1; i >= 0; i--){ if (S.tasks[i].kind === 'ensure' && S.tasks[i].status === 'running'){ run = S.tasks[i]; break; } }
    var prev = S.prov.starting || '';
    S.prov.starting = starting ? String(starting.id || starting.label || 'local') : '';
    if (starting){
      var lb = String(starting.label || starting.id || '本地模型').slice(0, 24);
      if (!run){
        run = mkTask('ensure', lb); run.model = lb; run.status = 'running'; run.fromProv = true;
        run.gen = { state: 'active', wall: '', tokens: '' }; run.fx = { state: 'skip', detail: '' };
        if (!S.viewId) S.viewId = '';
      } else if (run.fromProv || !run.model){ run.model = lb; run.title = lb; }
      S.modelLoading = true;
    } else {
      S.modelLoading = false;
      if (run && run.fromProv){ run.status = 'done'; run.endedAt = nowS(); run.note = '已就绪'; run.gen = { state: 'done', wall: '', tokens: '' }; }
    }
    if (prev && !starting && !run){ /* 上一轮 starting 已结束 */ }
  }
  function syncProvFromAssistant(){
    try{
      var a = window.__bmAssistant;
      if (a && typeof a.providers === 'function'){
        var pv = a.providers();
        if (pv && Object.prototype.toString.call(pv.providers) === '[object Array]') applyProv(pv);
      }
    }catch(e){}
  }
  function onLogs(items){
    if (Object.prototype.toString.call(items) !== '[object Array]') return;
    for (var i = 0; i < items.length; i++){
      var e = items[i] || {};
      var k = String(e.kind || '');
      if (k !== 'lyric' && k !== 'songid') continue;
      var ts = Number(e.ts) || 0;
      if (ts > 1e11) ts = ts / 1000;
      if (!ts) continue;
      if (!S.lastLog || ts >= (Number(S.lastLog.ts) || 0)){
        S.lastLog = { kind: k, label: String(e.kind_label || (k === 'lyric' ? '歌词字幕' : '听歌识曲')), name: String(e.name || ''), ts: ts, duration: (e.duration_ms != null ? Number(e.duration_ms) : null) };
      }
    }
    if (S.live) queueRender();
  }
  function ingestRemote(){
    var evs = null;
    try{ if (window.__bmMonWork && typeof window.__bmMonWork.events === 'function') evs = window.__bmMonWork.events(); }catch(e){}
    if (!evs || !evs.length) return;
    var start = Math.max(0, evs.length - 140), fresh = [], i, ev, k;
    for (i = start; i < evs.length; i++){
      ev = evs[i]; if (!ev) continue;
      k = evSig(ev);
      if (S.seenEv[k]) continue;
      markSeen(k); fresh.push(ev);
    }
    if (!fresh.length) return;
    fresh.sort(function(a, b){ return (Number(a.ts) || 0) - (Number(b.ts) || 0); });
    for (i = 0; i < fresh.length; i++){ try{ applyEvent(fresh[i]); }catch(e2){} }
  }

  /* ============================ 3) 任务读取 / 阶段流水线 ============================ */
  function allTasks(){
    var arr = S.tasks.concat(S.mcpTasks || []);
    for (var i = 0; i < (S.bgTasks || []).length; i++) arr.push(S.bgTasks[i]);
    arr.sort(function(a, b){ return (Number(a.startedAt) || 0) - (Number(b.startedAt) || 0); });
    return arr;
  }
  function findTask(id){
    if (!id) return null;
    var arr = allTasks();
    for (var i = 0; i < arr.length; i++){ if (arr[i] && arr[i].id === id) return arr[i]; }
    return null;
  }
  function isRunningTask(t){
    if (!t) return false;
    if (t.kind === 'chat' || t.kind === 'tool') return t.status === 'running' || t.status === 'tools';
    if (t.kind === 'ensure' || t.kind === 'mcp') return t.status === 'running';
    if (t.kind === 'bg') return true;
    return false;
  }
  function activeChat(){
    for (var i = S.tasks.length - 1; i >= 0; i--){ var t = S.tasks[i]; if (t.kind === 'chat' && (t.status === 'running' || t.status === 'tools')) return t; }
    return null;
  }
  function activeEnsure(){
    for (var i = S.tasks.length - 1; i >= 0; i--){ var t = S.tasks[i]; if (t.kind === 'ensure' && t.status === 'running') return t; }
    return null;
  }
  function mcpLive(now){
    var tasks = S.mcpTasks || [], best = null, i, t;
    for (i = tasks.length - 1; i >= 0; i--){
      t = tasks[i]; if (!t) continue;
      if (t.status === 'running' && now - (t.startedAt || 0) < 200){ best = t; break; }
      if ((t.status === 'done' || t.status === 'failed' || t.status === 'expired') && now - (t.endedAt || t.startedAt || 0) < 18){ best = best || t; }
    }
    var pending = (S.ui && S.ui.pending) || 0;
    if (!best && pending > 0){
      best = { id: 'mcp:pending', kind: 'mcp', title: '待执行指令', action: '待执行指令', source: 'mcp', session: '', args: '', startedAt: now, endedAt: 0, status: 'running', ok: null, elapsed: null, err: '', tools: [], gen: { state: 'pending' }, fx: { state: 'pending', detail: '' }, model: '' };
    }
    var recent = !!(best && (best.status === 'running' ? (now - (best.startedAt || 0) < 200) : (now - (best.endedAt || best.startedAt || 0) < 18)));
    if (pending > 0) recent = true;
    return { task: best, recent: recent, pending: pending };
  }
  function kindLabel(t){
    if (!t) return '';
    if (t.kind === 'chat') return 'AI';
    if (t.kind === 'ensure') return '模型';
    if (t.kind === 'mcp') return 'MCP';
    if (t.kind === 'bg') return '后台';
    if (t.kind === 'tool') return '工具';
    return '任务';
  }
  function shortTitle(t){
    if (!t) return '';
    if (t.kind === 'mcp') return (t.action || t.title || '指令') + (t.source && t.source !== 'unknown' ? (' · ' + t.source) : '');
    if (t.kind === 'bg') return (t.title || '后台任务') + (t.name ? (' · ' + t.name) : '');
    if (t.kind === 'ensure') return '自动加载 ' + (t.model || '本地模型');
    var s = String(t.title || '').replace(/\s+/g, ' ').trim();
    if (!s && t.kind === 'tool' && t.tools && t.tools[0]) s = t.tools[0].name;
    return s || (t.kind === 'chat' ? '用户请求' : '任务');
  }
  function stagesOf(t, now){
    var st = [], i;
    if (!t) return st;
    if (t.kind === 'chat' || t.kind === 'tool'){
      st.push({ key: 'req', tag: '[用户请求]', detail: trunc(shortTitle(t), 20), state: 'done' });
      var ml = t.model || curModelLabel();
      st.push({ key: 'model', tag: '[模型]', detail: ml || '自动选择', state: ml ? 'done' : 'active' });
      var g = t.gen || { state: 'pending' }, gs = g.state || 'pending', gd = '等待';
      if (gs === 'active') gd = '生成中 ' + elapsedS(t.startedAt, now) + 's';
      else if (gs === 'done') gd = '已完成' + (g.wall ? (' ' + g.wall + 's') : '') + (g.tokens ? (' · tokens ' + g.tokens) : '');
      else if (gs === 'fail') gd = (t.status === 'aborted' ? '已停止' : '失败') + (g.wall ? (' ' + g.wall + 's') : '');
      st.push({ key: 'gen', tag: '[生成]', detail: gd, state: gs === 'done' ? 'done' : (gs === 'fail' ? 'fail' : (gs === 'active' ? 'active' : 'pending')) });
      var tools = t.tools || [], ts = 'skip', td = '—';
      if (tools.length){
        var anyAct = false, anyFail = false, parts = [];
        for (i = 0; i < tools.length; i++){
          var tl = tools[i];
          if (tl.state === 'active') anyAct = true;
          if (tl.state === 'fail') anyFail = true;
          parts.push(tl.name + '·' + (tl.state === 'done' ? '✓' : (tl.state === 'fail' ? '✗' : '…')));
        }
        ts = anyAct ? 'active' : (anyFail ? 'fail' : 'done');
        td = tools.length + ' 项 ' + trunc(parts.join(' '), 42);
      }
      st.push({ key: 'tools', tag: '[工具]', detail: td, state: ts });
      var fx = t.fx || { state: 'skip' };
      st.push({ key: 'fx', tag: '[前端执行]', detail: fx.state === 'done' ? '成功' : (fx.state === 'fail' ? ('失败' + (fx.detail ? ' · ' + trunc(fx.detail, 22) : '')) : (fx.state === 'pending' ? '等待' : '—')), state: fx.state === 'done' ? 'done' : (fx.state === 'fail' ? 'fail' : (fx.state === 'pending' ? 'pending' : 'skip')) });
      var ds = t.status === 'done' ? 'done' : ((t.status === 'failed' || t.status === 'aborted') ? 'fail' : 'pending');
      var dd = t.status === 'done' ? ('完成' + (t.endedAt ? (' ' + durText(t.endedAt - t.startedAt)) : '')) : (t.status === 'failed' ? '失败' : (t.status === 'aborted' ? '已停止' : '进行中'));
      st.push({ key: 'done', tag: '[完成]', detail: dd, state: ds });
      return st;
    }
    if (t.kind === 'ensure'){
      st.push({ key: 'model', tag: '[模型]', detail: trunc(t.model || t.title || '本地模型', 22), state: 'done' });
      var run = t.status === 'running';
      st.push({ key: 'load', tag: '[自动加载]', detail: run ? ('启动中 ' + elapsedS(t.startedAt, now) + 's') : (t.status === 'done' ? '已就绪' : '失败'), state: run ? 'active' : (t.status === 'done' ? 'done' : 'fail') });
      st.push({ key: 'done', tag: '[完成]', detail: run ? '进行中' : (t.status === 'done' ? ('完成 ' + durText((t.endedAt || now) - t.startedAt)) : '失败'), state: run ? 'pending' : (t.status === 'done' ? 'done' : 'fail') });
      return st;
    }
    if (t.kind === 'mcp'){
      st.push({ key: 'mcp', tag: '[MCP 控制]', detail: trunc((t.source || 'mcp') + (t.session ? ' · ' + t.session : ''), 28), state: 'done' });
      st.push({ key: 'cmd', tag: '[指令]', detail: trunc(t.action || t.title || '—', 24) + (t.args ? (' ' + trunc(t.args, 18)) : ''), state: 'done' });
      var mst = t.status === 'done' ? 'done' : ((t.status === 'failed' || t.status === 'expired') ? 'fail' : 'active');
      var fxd = mst === 'done' ? ('成功' + (t.elapsed != null ? ' ' + t.elapsed + 'ms' : ''))
        : (mst === 'fail' ? ((t.status === 'expired' ? '过期' : '失败') + (t.err ? ' ' + trunc(t.err, 16) : '') + (t.elapsed != null ? ' ' + t.elapsed + 'ms' : '')) : ('待执行 ' + elapsedS(t.startedAt, now) + 's'));
      st.push({ key: 'fx', tag: '[前端执行]', detail: fxd, state: mst });
      st.push({ key: 'done', tag: '[完成]', detail: mst === 'done' ? '完成' : (mst === 'fail' ? (t.status === 'expired' ? '已过期' : '失败') : '进行中'), state: mst === 'done' ? 'done' : (mst === 'fail' ? 'fail' : 'pending') });
      return st;
    }
    if (t.kind === 'bg'){
      var pct = clamp(Number(t.pct) || 0, 0, 100);
      st.push({ key: 'bg', tag: '[后台任务]', detail: trunc((t.title || '后台任务') + (t.name ? (' · ' + t.name) : ''), 30), state: 'active' });
      st.push({ key: 'stage', tag: '[阶段]', detail: t.stage ? trunc(t.stage, 22) : '运行中', state: 'active' });
      st.push({ key: 'pct', tag: '[进度]', detail: Math.round(pct) + '%', state: pct >= 100 ? 'done' : 'active' });
      st.push({ key: 'eta', tag: '[剩余]', detail: (t.eta != null && Number(t.eta) > 0) ? fmtSec(t.eta) : ((t.elapsed != null) ? ('已用 ' + fmtSec(t.elapsed)) : '—'), state: 'pending' });
      return st;
    }
    return st;
  }
  function progressOf(t, stages){
    stages = stages || [];
    if (!t || !stages.length) return { pct: 0, step: 0, total: 0 };
    if (t.kind === 'bg'){ var bp = Math.round(clamp(Number(t.pct) || 0, 0, 100)); return { pct: bp, step: bp, total: 100 }; }
    /* 跳过阶段（无工具调用 / 无前端执行）不计入总步数，避免空闲阶段把进度虚高 */
    var total = 0, done = 0, act = 0, i;
    for (i = 0; i < stages.length; i++){
      var s = stages[i].state;
      if (s === 'skip') continue;
      total++;
      if (s === 'done' || s === 'fail') done++;
      else if (s === 'active') act++;
    }
    if (!total) return { pct: 0, step: 0, total: 0 };
    var pct = Math.round(((done + act * 0.5) / total) * 100);
    return { pct: Math.max(0, Math.min(100, pct)), step: Math.min(total, done + (act ? 1 : 0)), total: total };
  }
  function statusInfo(t){
    if (!t) return { text: '', cls: '' };
    if (t.kind === 'bg') return { text: '运行中', cls: '' };
    if (t.status === 'done') return { text: '完成' + (t.endedAt && t.startedAt ? (' ' + durText(t.endedAt - t.startedAt)) : ''), cls: 'ok' };
    if (t.status === 'failed') return { text: '失败', cls: 'bad' };
    if (t.status === 'aborted') return { text: '已停止', cls: 'bad' };
    if (t.status === 'expired') return { text: '已过期', cls: 'bad' };
    return { text: '运行中', cls: '' };
  }
  function barHtml(pct){
    var cells = 10, p = clamp(pct, 0, 100), f = Math.round(cells * p / 100), a = '', b = '', i;
    for (i = 0; i < f; i++) a += '█';
    for (i = f; i < cells; i++) b += '░';
    return '<span class="f">' + a + '</span><span class="e">' + b + '</span>';
  }

  /* ============================ 4) 渲染：性能条 / 任务条 ============================ */
  function layoutPerf(force){
    var strip = S.perfEl || $('bmPerfStrip'); if (!strip || strip.hidden) return;
    var m = $('bmMonConsoleModal'); if (!m) return;
    var mini = !!(m.classList && m.classList.contains('bm-mc-mini'));
    var win = qs(m, '.bm-mc-win');
    var w = win ? (Number(win.clientWidth) || 0) : (Number(window.innerWidth) || 0);
    if (!w) return;
    if (!force && w === S.lastW) return;
    S.lastW = w;
    var lv = mini ? 1 : (w >= 900 ? 3 : (w >= 420 ? 2 : 1));
    S.perf.level = lv;
    if (strip.classList){
      strip.classList.toggle('bm-pf-w2', lv >= 2);
      strip.classList.toggle('bm-pf-w3', lv >= 3);
    }
    try{ strip.setAttribute('data-pf-lv', String(lv)); }catch(e){}
  }
  function renderPerf(){
    var strip = S.perfEl || $('bmPerfStrip');
    if (!strip) return;
    if (!S.perf.ok || !perfHasData()){ if (strip.hidden !== true) strip.hidden = true; S.perf.visible = false; return; }
    var sys = S.perf.sys || {};
    setText($('bmPfCpu'), fmtPct(sys.cpu_pct)); setLevel(qs(strip, '[data-pf="cpu"]'), pctLevel(sys.cpu_pct));
    setText($('bmPfGpu'), fmtPct(sys.gpu_pct)); setLevel(qs(strip, '[data-pf="gpu"]'), pctLevel(sys.gpu_pct));
    setText($('bmPfVram'), (sys.gpu_mem_mb != null && isFinite(Number(sys.gpu_mem_mb))) ? (Math.round(Number(sys.gpu_mem_mb)) + 'MB') : '—');
    setText($('bmPfMem'), memText(sys.mem_used_mb, sys.mem_total_mb));
    var mdl = (S.lastLlm && S.lastLlm.label) ? (S.lastLlm.label + (S.lastLlm.wall ? (' ' + S.lastLlm.wall + 's') : '')) : (curModelLabel() || '—');
    setText($('bmPfModel'), mdl);
    var n = (S.bgTasks || []).length;
    setText($('bmPfTasks'), String(n));
    var mi = qs(strip, '[data-pf="model"]'); if (mi) mi.hidden = !(S.lastLlm && S.lastLlm.label) && !curModelLabel();
    var ti = qs(strip, '[data-pf="tasks"]'); if (ti) ti.hidden = !n;
    if (strip.hidden !== false) strip.hidden = false;
    S.perf.visible = true;
    if (sys.gpu_name){ var gi = qs(strip, '[data-pf="gpu"]'); if (gi){ gi.title = 'GPU ' + String(sys.gpu_name); } }
    layoutPerf(false);
  }
  function renderTaskbar(){
    var m = $('bmMonConsoleModal'); if (!m) return;
    var bar = S.barEl || $('bmAiTaskBar');
    if (!bar || (m.contains && !m.contains(bar))){ S.barEl = $('bmAiTaskBar'); bar = S.barEl; if (!bar) return; }
    var now = nowS();
    var chat = activeChat(), ens = activeEnsure(), ml = mcpLive(now), bg = S.bgTasks || [];
    var pendingUi = (S.ui && S.ui.pending) || 0;
    var review = S.viewId ? findTask(S.viewId) : null;
    if (S.viewId && !review) S.viewId = '';
    var primary = null, state = 'idle', tag = '[空闲]';
    if (review){ primary = review; state = isRunningTask(review) ? 'running' : 'review'; tag = '[' + kindLabel(review) + ']'; }
    else if (chat){ primary = chat; state = 'running'; tag = '[AI]'; }
    else if (ens){ primary = ens; state = 'running'; tag = '[模型]'; }
    else if (ml.recent && ml.task){ primary = ml.task; state = (ml.task.status === 'running') ? 'running' : 'review'; tag = '[MCP]'; }
    else if (bg.length){ primary = bg[0]; state = 'running'; tag = '[后台]'; }
    else {
      var all = allTasks();
      for (var i = all.length - 1; i >= 0; i--){ if (all[i] && all[i].kind !== 'bg'){ primary = all[i]; break; } }
      state = 'idle'; tag = '[空闲]';
    }
    var title = '';
    if (state === 'idle'){
      if (primary) title = '空闲 · 最近：' + trunc(shortTitle(primary), 18) + ' · ' + statusInfo(primary).text;
      else if (S.lastLog) title = '空闲 · 最近：' + S.lastLog.label + (S.lastLog.name ? (' · ' + trunc(S.lastLog.name, 12)) : '') + (S.lastLog.duration != null ? (' · ' + fmtMs(S.lastLog.duration)) : '');
      else title = '空闲 · 等待任务';
    } else {
      title = (state === 'review' ? '回看：' : '') + trunc(shortTitle(primary), 28);
      if (primary && primary.kind === 'chat' && primary.status === 'tools') title = trunc(shortTitle(primary), 22) + ' · 工具执行中';
    }
    var stages = [];
    if (primary && (state !== 'idle' || S.histOpen || S.viewId)){ try{ stages = stagesOf(primary, now); }catch(eS){ stages = []; } }
    var pg = progressOf(primary, stages);
    var stepTxt = '', pctTxt = '', barTxt = '';
    if (stages.length){
      pctTxt = Math.round(pg.pct) + '%';
      barTxt = barHtml(pg.pct);
      stepTxt = (primary && primary.kind === 'bg') ? '进度' : ('步骤 ' + pg.step + '/' + pg.total);
    }
    var ex = [];
    if (ml.recent && !(primary && primary.kind === 'mcp')) ex.push('MCP 控制中');
    if (pendingUi > 0) ex.push('前端待执行 ×' + pendingUi);
    if (bg.length && !(primary && primary.kind === 'bg')) ex.push('后台 ' + bg.length + ' 项');
    if (ens && primary !== ens) ex.push('模型加载中');
    var extra = ex.slice(0, 3).join(' · ');
    var allT = allTasks();
    setText($('bmTbTag'), tag);
    setText($('bmTbTitle'), title);
    setText($('bmTbStep'), stepTxt);
    setHtml($('bmTbBar'), barTxt);
    setText($('bmTbPct'), pctTxt);
    setText($('bmTbExtra'), extra);
    setText($('bmTbHistCnt'), String(allT.length));
    var hb = $('bmTbHistBtn');
    if (hb){
      if (hb.classList){ hb.classList.toggle('on', !!(S.histOpen || S.viewId)); }
      try{ hb.setAttribute('aria-expanded', S.histOpen ? 'true' : 'false'); hb.title = S.histOpen ? '收起历史' : '最近任务（点击回看）'; }catch(eH){}
    }
    try{ if (bar.getAttribute('data-state') !== state) bar.setAttribute('data-state', state); }catch(eA){}
    if (bar.classList) bar.classList.toggle('is-hist', !!(S.histOpen || S.viewId));
    var pipe = $('bmTbPipe');
    if (pipe){
      var pipeHidden = (!stages.length) || (state === 'idle' && !S.histOpen && !S.viewId);
      var ph = '';
      if (!pipeHidden){
        for (var s = 0; s < stages.length; s++){
          var sg = stages[s];
          ph += '<span class="bm-tb-chip is-' + esc(sg.state) + '" data-stage="' + esc(sg.key) + '" role="listitem"><i>' + esc(sg.tag) + '</i>' + (sg.detail ? ('<b>' + esc(sg.detail) + '</b>') : '') + '</span>';
        }
      }
      setHtml(pipe, ph);
      if (pipe.hidden !== pipeHidden) pipe.hidden = pipeHidden;
    }
    var hist = $('bmTbHist');
    if (hist){
      var rows = '', arr = allT.slice(-8).reverse();
      for (var r = 0; r < arr.length; r++){
        var t2 = arr[r]; if (!t2) continue;
        var si = statusInfo(t2);
        rows += '<button type="button" class="bm-tb-hrow' + (S.viewId === t2.id ? ' on' : '') + '" data-tb-view="' + esc(t2.id) + '"><span class="t">' + esc(fmtClock(t2.startedAt)) + '</span><span class="k">' + esc('[' + kindLabel(t2) + ']') + '</span><span class="x">' + esc(trunc(shortTitle(t2), 32)) + '</span><span class="s ' + si.cls + '">' + esc(si.text) + '</span></button>';
      }
      if (!rows) rows = '<div class="bm-tb-empty">暂无历史任务</div>';
      setHtml(hist, rows);
      if (hist.hidden !== !S.histOpen) hist.hidden = !S.histOpen;
    }
    S.lastHead = { state: state, tag: tag, title: title, step: stepTxt, pct: stages.length ? Math.round(pg.pct) : null, extra: extra, primaryId: primary ? primary.id : '', stages: stages };
    syncTick();
  }

  /* ============================ 5) 轮询（仅打开且可见）/ 渲染节流 ============================ */
  function queueRender(){
    if (S.renderTimer) return;
    S.renderTimer = setTimeout(function(){
      S.renderTimer = null;
      try{ if (S.live){ renderTaskbar(); } }catch(e){}
    }, 40);
    try{ if (S.renderTimer && S.renderTimer.unref) S.renderTimer.unref(); }catch(e2){}
  }
  function scheduleRender(){ queueRender(); }
  function refreshUi(){
    ensureDom();
    if (!S.attached && !S.perfEl && !S.barEl) return;
    if (S.live || $('bmMonConsoleModal')){ try{ renderPerf(); }catch(e){} try{ renderTaskbar(); }catch(e2){} }
  }
  function pollAllowed(){
    try{
      var m = $('bmMonConsoleModal');
      return !!(m && m.classList && m.classList.contains('bm-mc-open') && !document.hidden);
    }catch(e){ return false; }
  }
  function stopPolling(){
    if (S.timer){ clearTimeout(S.timer); S.timer = null; }
    S.seq++; S.pollBusy = false; stopTick();
  }
  function schedulePoll(ms){
    if (S.timer){ clearTimeout(S.timer); S.timer = null; }
    if (!S.live) return;
    S.timer = setTimeout(function(){ S.timer = null; pollOnce(); }, ms || POLL_MS);
    try{ if (S.timer && S.timer.unref) S.timer.unref(); }catch(e){}
  }
  function pollOnce(){
    if (!S.live || !pollAllowed()){ stopPolling(); return; }
    if (S.pollBusy) return;
    S.pollBusy = true;
    var seq = ++S.seq;
    var jobs = [getJson(API_PERF, 6000), getJson(API_UI_LOG, 6000), getJson(API_UI_STATE, 6000)];
    /* 本地模型启动中（load_state=starting）时每个轮询周期都复查 providers，就绪后回到 30s 一次 */
    var needProv = !S.prov.at || (Date.now() - S.prov.at) > 30000 || !!S.prov.starting;
    var asstProv = false;
    try{ asstProv = !!(window.__bmAssistant && typeof window.__bmAssistant.providers === 'function' && window.__bmAssistant.providers()); }catch(e0){}
    if (needProv && !asstProv) jobs.push(getJson(API_PROV, 6000));
    Promise.all(jobs).then(function(arr){
      if (seq !== S.seq) return;
      S.pollBusy = false; S.pollAt = Date.now();
      try{ applyPerf(arr[0]); }catch(e1){ perfFail(); }
      try{ applyUiLog(arr[1]); }catch(e2){}
      try{ applyUiState(arr[2]); }catch(e3){}
      if (arr.length > 3){ try{ applyProv(arr[3]); }catch(e4){} } else { syncProvFromAssistant(); }
      try{ ingestRemote(); }catch(e5){}
      refreshUi();
      schedulePoll(POLL_MS);
    }, function(){
      if (seq !== S.seq) return;
      S.pollBusy = false; S.pollAt = Date.now();
      perfFail(); try{ syncProvFromAssistant(); }catch(e6){} try{ ingestRemote(); }catch(e7){} refreshUi();
      schedulePoll(POLL_MS);
    });
    try{ Promise.resolve(jobs).catch(function(){}); }catch(eJ){}
  }
  function anyLive(){
    var now = nowS();
    if (activeChat() || activeEnsure()) return true;
    if ((S.bgTasks || []).length) return true;
    var ml = mcpLive(now);
    return !!(ml && ml.recent);
  }
  function stopTick(){ if (S.tickTimer){ clearInterval(S.tickTimer); S.tickTimer = null; } }
  function syncTick(){
    if (!S.live || !anyLive()){ stopTick(); return; }
    if (S.tickTimer) return;
    S.tickTimer = setInterval(function(){
      if (!S.live || document.hidden){ stopTick(); return; }
      try{ if (!anyLive()){ stopTick(); renderTaskbar(); return; } }catch(e){}
      try{ renderTaskbar(); }catch(e2){}
    }, 1000);
    try{ if (S.tickTimer && S.tickTimer.unref) S.tickTimer.unref(); }catch(eT){}
  }

  /* ============================ 6) 输入行提示（PH> 行内淡色 ghost） ============================ */
  function ghostEls(){ return { inp: $('bmAsstInput'), comp: $('bmAsstComposer'), gh: $('bmAsstGhost'), row: $('bmAsstInputRow') }; }
  function setGhostText(txt){
    var gh = $('bmAsstGhost'); if (!gh) return;
    txt = String(txt || '');
    if (S.G.cur === txt) return;
    S.G.cur = txt;
    if (S.G.swapT){ clearTimeout(S.G.swapT); S.G.swapT = null; }
    try{
      if (gh.classList) gh.classList.remove('in');
      gh.textContent = txt;
      if (txt && gh.classList){
        try{ void gh.offsetWidth; }catch(e0){}
        gh.classList.add('in');
      }
    }catch(e){ gh.textContent = txt; }
  }
  function syncInput(){
    var g = ghostEls();
    if (!g.inp || !g.comp) return;
    var has = String(g.inp.value || '').length > 0;
    if (g.comp.classList) g.comp.classList.toggle('has-val', has);
    var want = '';
    if (!has){ want = S.G.help ? GHOST_HELP : GHOST_IDLE[S.G.idx % GHOST_IDLE.length]; }
    setGhostText(want);
    ensureGhostTimer();
  }
  function ghostAllowed(){
    var m = $('bmMonConsoleModal');
    if (!(m && m.classList && m.classList.contains('bm-mc-open'))) return false;
    if (document.hidden) return false;
    var g = ghostEls();
    if (!g.inp || !g.comp) return false;
    if (String(g.inp.value || '').length > 0) return false;
    if (S.G.focus || S.G.hover || S.G.help) return false;
    return true;
  }
  function stopGhostTimer(){ if (S.G.timer){ clearTimeout(S.G.timer); S.G.timer = null; } }
  function ensureGhostTimer(){
    if (S.G.timer) return;
    if (!ghostAllowed()) return;
    S.G.timer = setTimeout(function(){
      S.G.timer = null;
      if (!ghostAllowed()) return;
      S.G.idx = (S.G.idx + 1) % GHOST_IDLE.length;
      syncInput();
    }, 5200);
    try{ if (S.G.timer && S.G.timer.unref) S.G.timer.unref(); }catch(e){}
  }
  function bindGhost(){
    var g = ghostEls();
    if (g.inp && !g.inp.__bmHomeGhost){
      g.inp.__bmHomeGhost = true;
      g.inp.addEventListener('input', function(){ try{ syncInput(); }catch(e){} }, false);
      g.inp.addEventListener('focus', function(){ S.G.focus = true; S.G.help = true; try{ syncInput(); }catch(e){} }, false);
      g.inp.addEventListener('blur', function(){ S.G.focus = false; S.G.help = false; try{ syncInput(); }catch(e){} }, false);
      g.inp.addEventListener('keydown', function(e){ if (e && (e.key === 'Escape' || e.key === 'Esc')){ S.G.help = false; try{ syncInput(); }catch(e2){} } }, false);
    }
    if (g.row && !g.row.__bmHomeHover){
      g.row.__bmHomeHover = true;
      g.row.addEventListener('mouseenter', function(){ S.G.hover = true; S.G.help = true; try{ syncInput(); }catch(e){} }, false);
      g.row.addEventListener('mouseleave', function(){ S.G.hover = false; S.G.help = false; try{ syncInput(); }catch(e){} }, false);
    }
  }

  /* ============================ 7) 挂载 / 开关同步 / 事件绑定 ============================ */
  function ensureDom(){
    var m = $('bmMonConsoleModal');
    if (!m) return false;
    S.perfEl = $('bmPerfStrip');
    S.barEl = $('bmAiTaskBar');
    var bar = S.barEl;
    if (bar && !bar.__bmHomeBound){
      bar.__bmHomeBound = true;
      bar.addEventListener('click', onBarClick, false);
    }
    return !!(S.perfEl || S.barEl);
  }
  function onBarClick(e){
    var t = e && e.target; if (!t || !t.closest) return;
    try{
      if (t.closest('#bmTbHistBtn')){ toggleHist(); return; }
      var v = t.closest('[data-tb-view]');
      if (v){
        var id = v.getAttribute('data-tb-view') || '';
        S.viewId = (S.viewId === id) ? '' : id;
        if (S.viewId) S.histOpen = true;
        renderTaskbar();
        return;
      }
      if (t.closest('#bmTbTitle') && S.viewId){ S.viewId = ''; S.histOpen = false; renderTaskbar(); }
    }catch(e0){}
  }
  function toggleHist(){ S.histOpen = !S.histOpen; if (!S.histOpen) S.viewId = ''; try{ renderTaskbar(); }catch(e){} return S.histOpen; }
  function view(id){ if (!id || S.viewId === id){ S.viewId = ''; } else { S.viewId = String(id); S.histOpen = true; } try{ renderTaskbar(); }catch(e){} return S.viewId; }
  function observe(m){
    if (S.observed || !m) return;
    S.observed = true;
    try{
      if (window.MutationObserver){
        var mo = new MutationObserver(function(){ try{ onModalClass(); }catch(e){} });
        mo.observe(m, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e0){}
    try{
      var win = qs(m, '.bm-mc-win');
      if (window.ResizeObserver && win){
        var ro = new ResizeObserver(function(){ try{ layoutPerf(false); }catch(eR){} });
        ro.observe(win);
      }
    }catch(e1){}
    try{ window.addEventListener('resize', function(){ try{ layoutPerf(false); }catch(e2){} }, false); }catch(e3){}
    try{ document.addEventListener('visibilitychange', function(){ try{ syncOpen(); }catch(e4){} }, false); }catch(e5){}
  }
  function onModalClass(){
    ensureDom();
    syncOpen();
    try{ layoutPerf(false); }catch(e){}
  }
  function attach(){
    var m = $('bmMonConsoleModal'); if (!m) return false;
    ensureDom(); observe(m); bindGhost();
    var ok = !!(S.perfEl || S.barEl);
    if (ok){
      S.attached = true;
      try{ renderPerf(); }catch(e0){}
      try{ renderTaskbar(); }catch(e1){}
    }
    return ok;
  }
  function syncOpen(){
    var m = $('bmMonConsoleModal');
    var open = !!(m && m.classList && m.classList.contains('bm-mc-open'));
    var live = open && !document.hidden;
    var was = S.live;
    S.open = open; S.live = live;
    if (live && !was){ S.lastW = 0; try{ pollOnce(); }catch(e0){} }
    else if (!live && was){ stopPolling(); }
    if (open){
      ensureDom(); bindGhost();
      try{ layoutPerf(true); }catch(e1){}
      try{ syncInput(); }catch(e2){}
      if (live) ensureGhostTimer();
    } else {
      stopGhostTimer(); stopTick();
      S.histOpen = false; S.viewId = '';
    }
    if (live && !was){ try{ renderPerf(); renderTaskbar(); }catch(e3){} }
  }
  function onMode(){
    try{ ensureDom(); layoutPerf(true); renderPerf(); renderTaskbar(); }catch(e){}
  }
  function onEvent(ev){
    if (!ev) return;
    var k = evSig(ev);
    if (S.seenEv[k]) return;
    markSeen(k);
    try{ applyEvent(ev); }catch(e){}
    queueRender();
  }

  function state(){
    var head = S.lastHead || {};
    var gh = $('bmAsstGhost');
    return {
      version: VER, attached: !!S.attached, open: !!S.open, live: !!S.live, polling: !!S.timer, pollAt: S.pollAt || 0,
      perf: { ok: !!S.perf.ok, visible: !!S.perf.visible, level: S.perf.level || 0, sys: S.perf.sys || {}, at: S.perf.at || 0, tasks: (S.perf.tasks || []).length },
      task: { state: head.state || 'idle', tag: head.tag || '[空闲]', title: head.title || '', step: head.step || '', pct: head.pct, extra: head.extra || '', primaryId: head.primaryId || '', viewId: S.viewId || '', histOpen: !!S.histOpen, stages: (head.stages || []).map(function(s){ return { key: s.key, tag: s.tag, detail: s.detail, state: s.state }; }) },
      tasks: S.tasks.length, mcp: (S.mcpTasks || []).length, bg: (S.bgTasks || []).length, histCount: allTasks().length,
      mcpRecent: mcpLive(nowS()).recent, pending: (S.ui && S.ui.pending) || 0, modelLoading: !!S.modelLoading,
      ghost: { text: gh ? String(gh.textContent || '') : '', visible: !!(gh && String(gh.textContent || '')), help: !!S.G.help, idx: S.G.idx }
    };
  }
  function reset(){
    stopPolling(); stopGhostTimer();
    if (S.renderTimer){ clearTimeout(S.renderTimer); S.renderTimer = null; }
    S.perf = { ok: false, visible: false, level: 0, at: 0, sys: {}, tasks: [] };
    S.prov = { at: 0, list: null, starting: '' };
    S.ui = { pending: 0, fresh: false, at: 0, exec: 0 };
    S.uiLog = { at: 0 }; S.mcpMap = {}; S.mcpTasks = []; S.bgTasks = [];
    S.tasks = []; S.curChat = null; S.seqTask = 0; S.seenEv = {}; S.seenN = 0;
    S.histOpen = false; S.viewId = ''; S.lastHead = null; S.lastLog = null; S.lastLlm = null; S.modelLoading = false;
    S.G = { idx: 0, timer: null, help: false, focus: false, hover: false, cur: '', swapT: null };
  }

  window.__bmConsoleHome = {
    version: VER,
    attach: attach, syncOpen: syncOpen, onMode: onMode, onEvent: onEvent, onLogs: onLogs, syncInput: syncInput,
    toggleHist: toggleHist, view: view,
    state: state,
    internals: {
      reset: reset, feed: applyTests, applyPerf: applyPerf, applyUiLog: applyUiLog, applyUiState: applyUiState, applyProv: applyProv,
      render: function(){ ensureDom(); renderPerf(); renderTaskbar(); },
      refreshUi: refreshUi, mcpLive: mcpLive, allTasks: allTasks, stagesOf: stagesOf, progressOf: progressOf,
      perfHasData: perfHasData, perfFail: perfFail, ingestRemote: ingestRemote, pollAllowed: pollAllowed, pollOnce: pollOnce,
      taskList: function(){ return S.tasks.slice(); }, mcpTasks: function(){ return (S.mcpTasks || []).slice(); }, bgTasks: function(){ return (S.bgTasks || []).slice(); },
      setLastLog: function(x){ S.lastLog = x; }, ghostAllowed: ghostAllowed, GHOST_IDLE: GHOST_IDLE.slice(), GHOST_HELP: GHOST_HELP
    }
  };

  function start(){
    attach();
    try{ var m = $('bmMonConsoleModal'); if (m) observe(m); }catch(e0){}
    try{ syncOpen(); }catch(e1){}
    try{ if (!S.attached){ setTimeout(attach, 700); setTimeout(attach, 1800); } }catch(e2){}
  }
  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
    else setTimeout(start, 0);
  }catch(eS0){ try{ start(); }catch(eS1){} }
})();
