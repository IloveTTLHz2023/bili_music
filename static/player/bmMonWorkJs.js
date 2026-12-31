
/* ===== W52 控制台终端外壳（自包含 IIFE，幂等 window.__bmMonWork；替换 W51 同名块）=====
   - 唯一窗口 #bmMonConsoleModal（非模态悬浮终端窗）：旧只读监控面板 4 页签（tasks/perf/assets/play）、概览卡、脚注全部移除，只保留终端视图；
   - 三档形态：mini（迷你悬浮，默认 340×400 贴右下角，仅终端流 + 输入行 + 极简标题条，可半透明）/ standard（560×460）/ large（1180×780）；
     MIN_W=300 / MIN_H=180，8 向自由拖拽改宽高，位置/大小按形态记 LS（bm_mon_console_pos / bm_mon_console_size / bm_mon_console_mode）；
   - 标题栏按钮：#bmMcMiniBtn 迷你/展开 · #bmMcSizeBtn 标准/放大 · #bmMcPipBtn 独立窗（Document PiP 优先，回退 window.open）· #bmMcMenuBtn ⚙ 菜单 · #bmMcMinBtn 收起 · #bmMcClose ×；
   - 主题/情绪色：由 console_core.js 计算 --mc-* 变量（窗口/文字随主题与随歌情绪色实时变化）；本模块只负责终端数据流、菜单、窗口几何、独立窗快照；
   - 单一流 = /api/monitor/log + /api/assistant/audit + /api/assistant/ui_events（+ LS 缓存） 与命令记录 state.msgs 合并去重后逐行打印：
       [USER]/[AI]/[TOOL]/[SYS]/[FX]；用户输入命令 → `PS> 命令`；工具 → `[TOOL] 工具名 参数 → 结果`；AI 回复 → `[AI] 文本`（纯文本行，无气泡/卡片）；
   - ⚙ 菜单 #bmMcMenu：模型选择(#bmAsstProv) / 允许接管(#bmAsstAllow) / 刷新模型(#bmAsstRefreshProv) / 清空(#bmAsstClear) 由终端页迁入；
     另有 刷新日志 / 切换形态 / 弹出独立窗 / 重置窗口 / 语音开关；每项操作写日志流；
   - 全量行为记录 window.__bmMonWorkLog(kind,text,meta)（USER/AI/TOOL/SYS/FX）本地即时显示 + LS 环形缓存 + POST /api/assistant/ui_event；
     打开/刷新/每 5 秒（控制台或独立窗打开且页面可见时）GET /api/assistant/ui_events + audit + monitor/log 合并回显。 */
(function(){
  'use strict';
  if (window.__bmMonWorkInit) return;
  window.__bmMonWorkInit = true;

  var VER = 'w52-monwork-4.0.0';
  var LS_MODE = 'bm_mon_console_mode';
  var LS_POS = 'bm_mon_console_pos';
  var LS_SIZE = 'bm_mon_console_size';
  var LS_EVENTS = 'bm_mon_console_events';
  var LS_VOICE = 'bm_mon_console_voice';
  var API_LOG = '/api/monitor/log';
  var API_AUDIT = '/api/assistant/audit';
  var API_UI_EVENTS = '/api/assistant/ui_events';
  var API_UI_EVENT = '/api/assistant/ui_event';
  var MIN_W = 300, MIN_H = 180;
  var MINI_W = 340, MINI_H = 400, STD_W = 560, STD_H = 460, LARGE_W = 1180, LARGE_H = 780;
  var MODES = ['mini', 'standard', 'large'];
  var EV_KINDS = { user: 1, llm: 1, tool: 1, sys: 1, fx: 1 };
  var EV_BADGE = { user: 'USER', llm: 'AI', tool: 'TOOL', sys: 'SYS', fx: 'FX' };
  var EV_CAT = { user: 'user', llm: 'llm', tool: 'tool', sys: 'sys', fx: 'fx' };
  var EV_TITLE = { user: '用户输入 / 命令', llm: 'AI 回复', tool: '工具调用 / 系统动作', sys: '系统事件', fx: '特效 / 外观调整' };
  var KIND_LABELS = {
    func: '函数调用', op: '用户操作', play: '播放记录', lyric: '歌词字幕', asr: '语音识别',
    strip: '去人声音伴', songid: '听歌识曲', media: '音视频缓存', sys: '系统事件'
  };
  var CT_ICON = '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="3"></rect><path d="M7 9l3 3-3 3"></path><path d="M13 15h4"></path></svg>';
  var FX_NAME = {
    rngLyricScale: '歌词字号倍率', fltAlign: '歌词对齐方式', selKtvFont: '歌词字体', fltFs: '全屏歌词字号', fltNextFs: '下一句字号',
    fltTitleFs: '标题字号', fltStroke: '歌词描边粗细', fltOpacity: '歌词不透明度', rngKtvOpacity: 'K歌歌词不透明度',
    fltPos: '歌词位置', fltBaseColor: '歌词主色', fltAccent: '歌词高亮色', fltNextColor: '下一句颜色', fltStrokeColor: '描边颜色',
    selFontInkMode: '字体填充模式', selFontInkModeFs: '字体填充模式', rngUiZoom: '界面缩放', rngUiOpacity: '界面透明度',
    rngInkStrength: '墨色强度', rngBgBlur: '卡片背景模糊', tempoRange: '播放速度', rngAvOffset: '音画偏移',
    fxStageCoverSel: '全屏封面样式', selFxCoverMode: '封面样式', selCoverMode: '封面样式', vol: '音量',
    ui_zoom: '界面缩放', ui_opacity: '界面透明度', lyric_scale: '歌词字号倍率', lyric_align: '歌词对齐方式',
    ui_prefs: '界面偏好(ui_prefs)', sub_cfg: '字幕设置', ui_theme: '界面主题', look_theme: '界面主题', look_lum: '明暗模式',
    fx_stage: '全屏舞台设置', wp_layer_blur: '壁纸模糊', wp_layer_dim: '壁纸暗度', card_alpha: '卡片透明度'
  };
  var SET_ROOT = '#bmW10SetPanel, #bmW18FxPanel, #bmW18SetFx, #bmW9LayoutPop, #bmW22BoardPop, #bmW15ePanel, #bmLyricConsolePanel, #fxsLyrTools, #lookPop, #bmAiPanelV2, #bmAiAbility, #bmTrPop, #bm25-font-unified-card, .settings-pop, #bmS2Root, #bmS2Panel';
  var FX_CLICK_SEL = '[data-w14-act], [data-w18-f], [data-w18-hf], [data-bm22-content], [data-bm22-act], [data-w24-skin-mode], [data-w24-ghost], [data-w24-colorsrc], [data-c9-show], .tp-chip, #btnCoverStage, #btnFxStageOpen, #btnLyricHide, #btnLyric';
  var LS_FX_RE = /^(ui_pref|ui_zoom|ui_opacity|lyric|ktv|cover|fx|stage|look|theme|lum|sub_cfg|wallpaper|wp_|ink_|card_alpha|bm25_|bm24_|bm44_|bm_w44|bm_w22|bm_w15|bm_w18|bm_w21|bg_|flt|font|align|blur|glass|opacity|speed|tempo|av_|accent|skin)/i;

  var S = {
    built: false, pinned: false, mode: 'mini', prevMode: 'standard', cat: 'all', kw: '',
    kwDebounce: null, msgTs: [], records: [], counts: null, termRendered: 0,
    logItems: null, auditItems: null, logAt: 0, auditAt: 0, logBusy: false, auditBusy: false,
    events: [], evSeq: 0, evAt: 0, evBusy: false,
    savedPos: {}, savedSize: {}, geo: {},
    drag: null, menuOpen: false, voiceOn: true, voiceMode: 'auto', voiceAutoSend: true, voiceCaps: null, voiceCapsAt: 0, voiceDev: '',
    renderTimer: null, streamTimer: null, toastTimer: null,
    voice: { rec: null, listening: false, engine: '', phase: 'idle' }
  };
  var entriesWrapped = false;
  var fxLast = {}, fxTimers = {}, lsLast = {};

  /* ---------------- 基础工具 ---------------- */
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function safeGet(k, d){
    try{ var v = localStorage.getItem(k); return (v == null) ? d : v; }catch(e){ return d; }
  }
  function safeSet(k, v){
    try{ localStorage.setItem(k, String(v == null ? '' : v)); }catch(e){}
  }
  function pad2(x){ return String(x).padStart(2, '0'); }
  function fmtClock(ts){
    var n = Number(ts);
    if (!isFinite(n) || n <= 0) return '—';
    try{
      var d = new Date(n * 1000);
      return pad2(d.getHours()) + ':' + pad2(d.getMinutes()) + ':' + pad2(d.getSeconds());
    }catch(e){ return '—'; }
  }
  function clockToTs(txt){
    try{
      var m = /^(\d{1,2}):(\d{2}):(\d{2})$/.exec(String(txt || '').trim());
      if (!m) return 0;
      var d = new Date();
      d.setHours(parseInt(m[1], 10), parseInt(m[2], 10), parseInt(m[3], 10), 0);
      var t = d.getTime() / 1000;
      if (t > Date.now() / 1000 + 60) t -= 86400;
      return t;
    }catch(e){ return 0; }
  }
  function evTime(e){
    if (e && e.time) return String(e.time);
    if (e && e.ts) return fmtClock(Number(e.ts));
    return '—';
  }
  function entryTs(e){
    var t = Number(e && e.ts);
    if (!isFinite(t) || t <= 0) t = clockToTs(e && e.time);
    return t || 0;
  }
  function fmtMs(v){
    var n = Number(v);
    if (!isFinite(n) || n <= 0) return '—';
    if (n >= 60000) return (n / 60000).toFixed(1) + ' 分';
    if (n >= 1000) return (n / 1000).toFixed(2) + ' s';
    return (Math.round(n * 10) / 10) + ' ms';
  }
  function clampNum(v, lo, hi){
    v = Number(v);
    if (!isFinite(v)) return lo;
    if (hi < lo) hi = lo;
    return Math.max(lo, Math.min(hi, v));
  }
  function normKey(s){ return String(s == null ? '' : s).replace(/\s+/g, ' ').trim().slice(0, 120); }
  function raf(fn){
    if (window.requestAnimationFrame) return window.requestAnimationFrame(fn);
    return setTimeout(fn, 16);
  }
  function cancelRaf(id){ try{ if (window.cancelAnimationFrame) window.cancelAnimationFrame(id); else clearTimeout(id); }catch(e){} }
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
  function postJson(url, body, timeoutMs){
    try{
      if (typeof fetch !== 'function') return Promise.resolve({ ok: false, error: 'no_fetch' });
      var ctl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
      var timer = ctl ? setTimeout(function(){ try{ ctl.abort(); }catch(e){} }, timeoutMs || 8000) : null;
      var opt = { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) };
      if (ctl) opt.signal = ctl.signal;
      return fetch(url, opt).then(function(r){
        if (timer) clearTimeout(timer);
        return r.text().then(function(tx){
          var j = null; try{ j = tx ? JSON.parse(tx) : null; }catch(e){ j = null; }
          if (j && typeof j === 'object') return j;
          return { ok: !!r.ok };
        }).catch(function(){ return { ok: !!r.ok }; });
      }).catch(function(err){
        if (timer) clearTimeout(timer);
        return { ok: false, error: String((err && err.message) || err || 'network_error') };
      });
    }catch(e0){ return Promise.resolve({ ok: false, error: String(e0) }); }
  }
  function toast(msg){
    try{
      var t = $('bmMcToast');
      if (t){
        t.textContent = String(msg || '');
        t.classList.add('show');
        if (S.toastTimer) clearTimeout(S.toastTimer);
        S.toastTimer = setTimeout(function(){ S.toastTimer = null; try{ t.classList.remove('show'); }catch(e){} }, 1900);
        return;
      }
    }catch(e0){}
    try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg || ''), 1800); } }catch(e1){}
  }
  function copyText(txt){
    txt = String(txt || '');
    if (!txt) return;
    function done(){ toast('已复制：' + (txt.length > 42 ? (txt.slice(0, 42) + '…') : txt)); }
    try{
      if (navigator.clipboard && navigator.clipboard.writeText){
        navigator.clipboard.writeText(txt).then(done, function(){ fallbackCopy(txt); done(); });
        return;
      }
    }catch(e){}
    fallbackCopy(txt); done();
  }
  function fallbackCopy(txt){
    try{
      var ta = document.createElement('textarea');
      ta.value = txt;
      ta.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0';
      (document.body || document.documentElement).appendChild(ta);
      ta.select();
      document.execCommand('copy');
      ta.remove();
    }catch(e){}
  }

  /* ---------------- W47 助手桥接（同一份 state / LS） ---------------- */
  function asst(){ try{ return window.__bmAssistant || null; }catch(e){ return null; } }
  function asstMsgs(){
    try{ var a = asst(); if (a && typeof a.msgs === 'function') return a.msgs() || []; }catch(e){}
    return [];
  }
  function trackMsgTs(){
    var msgs = asstMsgs();
    if (msgs.length < S.msgTs.length) S.msgTs = [];
    while (S.msgTs.length < msgs.length) S.msgTs.push(Date.now() / 1000);
  }

  /* =====================================================================
     全量行为记录：pushEvent(kind, text, meta) → 本地立即显示 + LS 环形缓存 + POST /api/assistant/ui_event
     ===================================================================== */
  function evKey(e){
    return String((e && e.kind) || '') + '|' + String(Math.round((Number(e && e.ts) || 0) * 10)) + '|' + String((e && e.text) || '').slice(0, 60);
  }
  function saveEventsLS(){
    try{
      var arr = S.events.slice(-150).map(function(e){ return { ts: e.ts, kind: e.kind, text: String(e.text || '').slice(0, 400), meta: e.meta || null }; });
      safeSet(LS_EVENTS, JSON.stringify(arr));
    }catch(e){}
  }
  function loadEventsLS(){
    try{
      var arr = JSON.parse(safeGet(LS_EVENTS, '[]') || '[]');
      if (Array.isArray(arr)){
        for (var i = 0; i < arr.length; i++){
          var e = arr[i] || {};
          if (!EV_KINDS[e.kind]) continue;
          S.events.push({ ts: Number(e.ts) || 0, kind: e.kind, text: String(e.text || ''), meta: (e.meta && typeof e.meta === 'object') ? e.meta : null, local: true, id: 'ls' + i + '_' + Math.round(Number(e.ts) || 0) });
        }
      }
    }catch(e0){}
    S.events.sort(function(a, b){ return (a.ts || 0) - (b.ts || 0); });
  }
  function persistEvent(ev){
    try{
      postJson(API_UI_EVENT, { kind: ev.kind, text: String(ev.text || '').slice(0, 3800), meta: ev.meta || null, ts: ev.ts }, 8000);
    }catch(e){}
  }
  function pushEvent(kind, text, meta){
    try{
      kind = String(kind || 'sys').toLowerCase();
      if (!EV_KINDS[kind]) kind = 'sys';
      var tx = String(text == null ? '' : text);
      if (tx.length > 2000) tx = tx.slice(0, 2000) + '…';
      var ev = { ts: Math.round(Date.now()) / 1000, kind: kind, text: tx, meta: (meta && typeof meta === 'object') ? meta : null, local: true, id: 'ev' + (++S.evSeq) + '_' + Date.now().toString(36) };
      var last = S.events[S.events.length - 1];
      if (last && last.kind === kind && last.text === tx && Math.abs((Number(last.ts) || 0) - ev.ts) < 1.2) return last;
      S.events.push(ev);
      if (S.events.length > 400) S.events.splice(0, S.events.length - 400);
      /* W54：头部 AI 任务进度条本地即时刷新（事件流：USER / AI / TOOL / SYS / FX） */
      try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.onEvent === 'function') window.__bmConsoleHome.onEvent(ev); }catch(eHm){}
      saveEventsLS();
      scheduleRender();
      persistEvent(ev);
      return ev;
    }catch(e0){ return null; }
  }
  function loadUiEvents(force){
    var now = Date.now();
    if (!force && S.evAt && (now - S.evAt) < 8000) return;
    if (S.evBusy) return;
    S.evBusy = true;
    getJson(API_UI_EVENTS + '?limit=100').then(function(j){
      S.evBusy = false; S.evAt = Date.now();
      if (j && j.ok !== false && Array.isArray(j.events)){
        var have = {}, i, added = 0;
        for (i = 0; i < S.events.length; i++) have[evKey(S.events[i])] = 1;
        for (i = 0; i < j.events.length; i++){
          var e = j.events[i] || {};
          if (!EV_KINDS[e.kind]) continue;
          var ev = { ts: Number(e.ts) || 0, kind: e.kind, text: String(e.text || ''), meta: (e.meta && typeof e.meta === 'object') ? e.meta : null, local: false, id: 'sr' + i + '_' + Math.round(Number(e.ts) || 0) };
          var k = evKey(ev);
          if (have[k]) continue;
          have[k] = 1; S.events.push(ev); added++;
        }
        if (added){
          S.events.sort(function(a, b){ return (a.ts || 0) - (b.ts || 0); });
          if (S.events.length > 400) S.events.splice(0, S.events.length - 400);
        }
      }
      renderStream(false);
    });
  }

  /* ---------------- 统一条目构造（纯函数；msgs + events + monitor/log + audit） ---------------- */
  function actStatusLabel(a){
    if (a && a.exec_status === 'ui_ok') return ['前端已执行', 'ok'];
    if (a && a.exec_status === 'ui_failed') return ['前端执行失败', 'failed'];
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
    var st = (a && a.status) || 'pending';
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
  function actionResultText(a){
    if (!a) return '';
    if (a.ui_result && typeof a.ui_result === 'object'){
      return (a.ui_result.ok ? '前端执行成功：' : '前端执行失败：') + String(a.ui_result.detail || '');
    }
    var r = a.result;
    if (!r || typeof r !== 'object') return a.error ? ('错误：' + a.error) : '';
    if (r.error === 'need_allow_control') return '未执行：未开启「允许 AI 接管操作」，仅给出建议';
    if (r.dispatched === 'frontend' && r.ui_action) return '已派发到前端执行：' + String((r.ui_action && r.ui_action.type) || '');
    var t = '';
    try{ t = JSON.stringify(r); }catch(e){ t = String(r); }
    if (t.length > 260) t = t.slice(0, 260) + '…';
    if (!r.ok && a.error) t = '错误：' + a.error + (t ? (' · ' + t) : '');
    return t;
  }
  function evMetaText(ev){
    var m = ev && ev.meta;
    if (!m || typeof m !== 'object') return '';
    var mp = [];
    if (m.provider) mp.push('模型 ' + m.provider);
    if (m.wall_s) mp.push('耗时 ' + m.wall_s + ' s');
    if (m.tokens) mp.push('tokens ' + m.tokens);
    if (m.status) mp.push('状态 ' + m.status);
    return mp.join(' · ');
  }
  function buildEntriesFrom(src){
    src = src || {};
    var msgs = src.msgs || [], msgTs = src.msgTs || [], logs = src.logs || [], audit = src.audit || [], evts = src.events || [];
    var out = [], seq = 0, i, j, k;
    var msgToolKeys = {}, msgUserTxt = {}, msgAsstTxt = {}, msgActIdx = [];
    for (i = 0; i < msgs.length; i++){
      var m = msgs[i] || {};
      var ts = msgTs[i] || 0;
      var role = String(m.role || 'assistant');
      var who = (role === 'user') ? '你' : ((role === 'note') ? '提示' : '大模型');
      var mtxt = String(m.text == null ? '' : m.text);
      if (role === 'user') msgUserTxt[normKey(mtxt)] = 1;
      else if (role === 'assistant') msgAsstTxt[normKey(mtxt)] = 1;
      out.push({
        src: 'chat', cat: 'llm', ts: ts, seq: seq++, role: role, timeStr: fmtClock(ts),
        badge: (role === 'user') ? 'USER' : ((role === 'note') ? 'SYS' : 'AI'),
        kbadge: (role === 'user') ? 'user' : ((role === 'note') ? 'sys' : 'llm'),
        badgeCls: (role === 'user') ? 'info' : ((role === 'note') ? 'muted' : 'ok'),
        title: who + (m.failed ? '（失败）' : ''),
        text: mtxt,
        meta: String(m.meta || ''),
        files: []
      });
      var acts = m.actions || [];
      for (j = 0; j < acts.length; j++){
        var a = acts[j] || {};
        if (a.tool){
          msgToolKeys[String(a.tool) + '|' + Math.floor(ts / 6)] = 1;
          msgActIdx.push({ tool: String(a.tool), ts: ts });
        }
        var sl = actStatusLabel(a);
        var rt = actionResultText(a);
        var at = argsText(a.args);
        out.push({
          src: 'chat', cat: 'tool', ts: ts, seq: seq++, role: '', timeStr: fmtClock(ts),
          badge: 'TOOL', kbadge: 'tool',
          badgeCls: (sl[0] === '已执行' || sl[0] === '前端已执行') ? 'ok' : (String(a.status || '').indexOf('denied') === 0 ? 'err' : 'warn'),
          title: String(a.tool || '?') + (a.level === 'read' ? '（只读）' : (a.level === 'action' ? '（操作 · 需允许接管）' : '')),
          text: (at ? (at + (rt ? ('  →  ' + rt) : '')) : rt) || '（无返回内容）',
          meta: '状态：' + sl[0] + (a.exec_status === 'ui_ok' ? ' · 前端已执行' : (a.exec_status === 'ui_failed' ? ' · 前端执行失败' : '')),
          files: []
        });
      }
    }
    /* 持久化行为事件（USER / AI / TOOL / SYS / FX）—— 与本次会话消息按内容/工具名+时间窗去重 */
    var evUserSeen = {}, evLlmSeen = {};
    for (i = 0; i < evts.length; i++){
      var ev = evts[i] || {};
      var kd = String(ev.kind || '');
      if (!EV_KINDS[kd]) continue;
      var etx = String(ev.text == null ? '' : ev.text);
      var ets = Number(ev.ts) || 0;
      if (kd === 'user'){
        var uk = normKey(etx);
        if (msgUserTxt[uk] || evUserSeen[uk]) continue;
        evUserSeen[uk] = 1;
      } else if (kd === 'llm'){
        var lk = normKey(etx);
        var lk2 = normKey(etx.replace(/^AI 回复失败：/, ''));
        if (msgAsstTxt[lk] || msgAsstTxt[lk2] || evLlmSeen[lk]) continue;
        evLlmSeen[lk] = 1;
      } else if (kd === 'tool'){
        var dup = false;
        for (j = 0; j < msgActIdx.length; j++){
          if (Math.abs((Number(msgActIdx[j].ts) || 0) - ets) <= 9 && (etx.indexOf(msgActIdx[j].tool) >= 0 || (ev.meta && String(ev.meta.tool || '') === msgActIdx[j].tool))){ dup = true; break; }
        }
        if (dup) continue;
      }
      var cat = EV_CAT[kd] || 'sys';
      out.push({
        src: 'evt', cat: cat, ts: ets, seq: seq++, role: '', timeStr: fmtClock(ets),
        badge: EV_BADGE[kd] || 'SYS', kbadge: kd,
        badgeCls: (kd === 'user') ? 'info' : ((kd === 'llm') ? 'ok' : ((kd === 'tool') ? 'warn' : ((kd === 'fx') ? 'fx' : 'muted'))),
        title: EV_TITLE[kd] || '记录',
        text: etx, meta: evMetaText(ev), files: []
      });
    }
    for (i = 0; i < logs.length; i++){
      var e = logs[i] || {};
      var kind = String(e.kind || '');
      var cat2 = (kind === 'op' || kind === 'play') ? 'user' : (kind === 'func' ? 'tool' : 'sys');
      var kb2 = (cat2 === 'user') ? 'user' : (cat2 === 'tool' ? 'tool' : 'sys');
      out.push({
        src: 'log', cat: cat2, ts: entryTs(e), seq: seq++, role: '', timeStr: evTime(e),
        badge: EV_BADGE[kb2] || 'SYS', kbadge: kb2,
        badgeCls: (cat2 === 'user') ? 'info' : (cat2 === 'tool' ? 'warn' : 'muted'),
        title: String(e.kind_label || KIND_LABELS[kind] || kind || '记录') + ' · ' + String(e.name || '—'),
        text: String(e.detail || '') + (e.result ? ((e.detail ? ' · ' : '') + '结果：' + String(e.result)) : ''),
        meta: [
          (e.phase ? ('阶段 ' + e.phase) : ''),
          (e.duration_ms != null ? ('耗时 ' + fmtMs(e.duration_ms)) : ''),
          (e.status ? ('状态 ' + e.status) : ''),
          (e.gpu === true ? 'GPU' : '')
        ].filter(Boolean).join(' · '),
        files: Array.isArray(e.files) ? e.files : []
      });
    }
    for (i = 0; i < audit.length; i++){
      var r = audit[i] || {};
      if (r.kind !== 'action' && r.kind !== 'ui_report') continue;
      var ats = Number(r.ts) || 0;
      var tool = String(r.tool || r.kind || '—');
      if (msgToolKeys[tool + '|' + Math.floor(ats / 6)]) continue;
      out.push({
        src: 'audit', cat: 'tool', ts: ats, seq: seq++, role: '', timeStr: fmtClock(ats),
        badge: 'TOOL', kbadge: 'tool', badgeCls: 'info',
        title: (r.kind === 'ui_report') ? '前端执行回报 · ' + tool : '工具调用（审计） · ' + tool,
        text: String(r.detail || r.error || r.outcome || ''),
        meta: [
          ('结果 ' + String(r.outcome || '—')),
          (r.args_keys && r.args_keys.length ? ('参数 ' + r.args_keys.join(',')) : ''),
          (r.allow_control ? '允许接管' : '未允许接管')
        ].filter(Boolean).join(' · '),
        files: []
      });
    }
    return out;
  }
  function filterEntries(all, opt){
    opt = opt || {};
    var cat = String(opt.cat || 'all');
    var kw = String(opt.kw || '').trim().toLowerCase();
    var list = all || [];
    if (cat !== 'all') list = list.filter(function(x){ return x && x.cat === cat; });
    if (kw){
      list = list.filter(function(x){
        return (String(x.title || '') + ' ' + String(x.text || '') + ' ' + String(x.meta || '') + ' ' + String(x.badge || '')).toLowerCase().indexOf(kw) >= 0;
      });
    }
    return list;
  }
  function countEntries(all){
    var c = { all: 0, llm: 0, user: 0, sys: 0, tool: 0, fx: 0 };
    var arr = all || [];
    for (var i = 0; i < arr.length; i++){ c.all++; if (arr[i] && c[arr[i].cat] != null) c[arr[i].cat]++; }
    return c;
  }
  function unifiedEntries(){
    trackMsgTs();
    try{
      return buildEntriesFrom({ msgs: asstMsgs(), msgTs: S.msgTs, logs: S.logItems || [], audit: S.auditItems || [], events: S.events || [] });
    }catch(e){ return []; }
  }

  /* ---------------- 终端输出流渲染：单一逐行流（PS> 命令 / [AI] / [TOOL] / [USER] / [SYS] / [FX]） ---------------- */
  function termKind(en){
    var src = String((en && en.src) || '');
    var role = String((en && en.role) || '');
    var cat = String((en && en.cat) || '');
    if (src === 'chat'){
      if (role === 'user') return { kb: 'user', prefix: 'PS>' };
      if (role === 'note') return { kb: 'sys', prefix: '[SYS]' };
      if (cat === 'tool') return { kb: 'tool', prefix: '[TOOL]' };
      var err = String((en && en.title) || '').indexOf('失败') >= 0;
      return { kb: err ? ('llm k-err') : 'llm', prefix: '[AI]' };
    }
    var kb = String((en && en.kbadge) || 'sys');
    if (!EV_BADGE[kb]) kb = 'sys';
    return { kb: kb, prefix: '[' + EV_BADGE[kb] + ']' };
  }
  function termText(en){
    if (!en) return '';
    if (en.src === 'chat'){
      if (en.role === 'user') return String(en.text || '');
      if (en.cat === 'tool'){ return String((en.title ? (en.title + ' ') : '') + (en.text || '')).trim(); }
      return String(en.text || '');
    }
    if (en.src === 'evt') return String(en.text || '');
    var t = String(en.title || '');
    if (en.text) t += (t ? ' — ' : '') + String(en.text);
    return t;
  }
  function termLineHtml(en){
    var k = termKind(en);
    var txt = termText(en);
    var files = (en && en.files) || [];
    var fs = '';
    for (var i = 0; i < files.length; i++){
      var f = String(files[i] || '');
      if (!f) continue;
      fs += '<span class="bm-tl-f" data-rec-copy="' + esc(f) + '" title="点击复制路径">' + esc(f) + '</span> ';
    }
    var meta = String((en && en.meta) || '');
    return '<div class="bm-tl k-' + k.kb + '" data-cat="' + esc(en.cat || '') + '" data-src="' + esc(en.src || '') + '">' +
      '<span class="bm-tl-t">' + esc((en && en.timeStr) || '—') + '</span>' +
      '<span class="bm-tl-p">' + esc(k.prefix) + '</span>' +
      '<span class="bm-tl-x">' + esc(txt) + (fs ? (' ' + fs) : '') + '</span>' +
      (meta ? '<span class="bm-tl-m">' + esc(meta) + '</span>' : '') +
    '</div>';
  }
  function termHintHtml(){
    return '<div class="bm-tl bm-tl-hint">终端已就绪：输入指令后 Enter 发送；Shift+Enter 换行，↑↓ 历史；模型与外观在标题栏 ⚙ 菜单。</div>';
  }
  function renderStream(forceBottom){
    if (!S.built) return;
    var m = $('bmMonConsoleModal');
    if (!m) return;
    var el = $('bmAsstLog');
    if (!el) return;
    var all = unifiedEntries();
    S.records = all;
    var counts = countEntries(all);
    S.counts = counts;
    var cntEls = m.querySelectorAll('[data-rec-cnt]');
    for (var c = 0; c < cntEls.length; c++){
      var k = cntEls[c].getAttribute('data-rec-cnt');
      var n = (counts[k] != null) ? counts[k] : 0;
      if (cntEls[c].textContent !== String(n)) cntEls[c].textContent = String(n);
    }
    var fbs = m.querySelectorAll('[data-rec-cat]');
    for (var f = 0; f < fbs.length; f++) fbs[f].classList.toggle('on', fbs[f].getAttribute('data-rec-cat') === S.cat);
    var list = filterEntries(all, { cat: S.cat, kw: S.kw });
    list.sort(function(a, b){ return ((Number(a.ts) || 0) - (Number(b.ts) || 0)) || ((a.seq || 0) - (b.seq || 0)); });
    var cnt = $('bmRecCount');
    if (cnt) cnt.textContent = '显示 ' + list.length + ' / 共 ' + all.length + ' 条';
    var nearBottom = (forceBottom !== false) || ((Number(el.scrollHeight) || 0) - (Number(el.scrollTop) || 0) - (Number(el.clientHeight) || 0) < 90);
    var html = '';
    if (!list.length){
      html = all.length
        ? '<div class="bm-tl bm-tl-more">当前筛选条件下没有记录：切换上方筛选、清空搜索关键词，或点「刷新」重新读取运行记录 / 助手审计 / 行为事件。</div>'
        : termHintHtml();
    } else {
      var LIM = 400;
      var start = Math.max(0, list.length - LIM);
      if (start > 0) html += '<div class="bm-tl bm-tl-more">… 更早 ' + start + ' 条已省略（用筛选或搜索缩小范围）</div>';
      for (var i = start; i < list.length; i++) html += termLineHtml(list[i]);
    }
    if (el.__bmTermHtml !== html){
      el.__bmTermHtml = html;
      try{ el.innerHTML = html; }catch(e0){}
      S.termRendered = list.length;
    }
    if (nearBottom){ try{ el.scrollTop = el.scrollHeight; }catch(e1){} }
    try{ syncPip(); }catch(eP){}
  }
  function scheduleRender(){
    if (S.renderTimer) return;
    S.renderTimer = setTimeout(function(){
      S.renderTimer = null;
      try{ renderStream(false); }catch(e){}
    }, 40);
  }

  /* ---------------- 运行日志 / 助手审计（与终端流共用同一份数据；窗口打开且可见时 5 秒轮询） ---------------- */
  function loadLogs(force){
    var now = Date.now();
    if (!force && S.logItems && (now - S.logAt) < 4000) return;
    if (S.logBusy) return;
    S.logBusy = true;
    getJson(API_LOG + '?type=all&page=1&limit=60').then(function(j){
      S.logBusy = false;
      if (j && j.ok !== false){
        var items = j.items || j.logs || [];
        S.logItems = Array.isArray(items) ? items : [];
        S.logAt = Date.now();
        try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.onLogs === 'function') window.__bmConsoleHome.onLogs(S.logItems); }catch(eHmLog){}
      } else if (!S.logItems){
        S.logItems = [];
      }
      renderStream(false);
    });
  }
  function loadAudit(force){
    var now = Date.now();
    if (!force && S.auditItems && (now - S.auditAt) < 15000) return;
    if (S.auditBusy) return;
    S.auditBusy = true;
    getJson(API_AUDIT + '?limit=100').then(function(j){
      S.auditBusy = false;
      if (j && j.ok !== false){
        var items = j.audit || [];
        S.auditItems = Array.isArray(items) ? items : [];
        S.auditAt = Date.now();
      } else if (!S.auditItems){
        S.auditItems = [];
      }
      renderStream(false);
    });
  }
  function refreshRecords(force){
    if (force){ S.logAt = 0; S.auditAt = 0; S.evAt = 0; }
    loadLogs(!!force);
    loadAudit(!!force);
    loadUiEvents(!!force);
  }
  function startStreamPoll(){
    stopStreamPoll();
    scheduleStreamPoll();
  }
  function scheduleStreamPoll(){
    stopStreamPoll();
    if (!isLive()) return;
    S.streamTimer = setTimeout(function(){
      S.streamTimer = null;
      if (!isLive() || document.hidden) return;
      loadLogs(true);
      loadAudit(false);
      loadUiEvents(false);
      scheduleStreamPoll();
    }, 5000);
  }
  function stopStreamPoll(){
    if (S.streamTimer){ clearTimeout(S.streamTimer); S.streamTimer = null; }
  }

  /* ---------------- W57 语音输入：本地 ASR（/api/voice/transcribe）→ 浏览器语音识别 → 系统输入法提示 ----------------
     职责边界：语音只负责「语音→文字」；语义/意图由既有助手 /api/assistant/chat（W56 能力路由/LLM）或确定性命令解析完成。
     识别文本写入 #bmAsstInput（用户可继续编辑/取消）；「语音自动发送」默认开 → 复用现有 #bmAsstSend 发送链路（不重复绑定）。
     设置：LS bm_mon_console_voice_mode = auto|local|browser|system；LS bm_mon_console_voice_autosend = 1|0。 */
  var LS_VOICE_MODE = 'bm_mon_console_voice_mode';
  var LS_VOICE_SEND = 'bm_mon_console_voice_autosend';
  var VOICE_MAX_SEC = 15;
  var VOICE_TARGET_RATE = 16000;
  var VOICE_API_STATUS = '/api/voice/status';
  var VOICE_API_TRANSCRIBE = '/api/voice/transcribe';
  var LS_VOICE_DEV = 'bm_mon_voice_dev';
  var VOICE_PROBE_MS = 500;
  var VOICE_PROBE_FLOOR = 0.002;
  var VOICE_VIRTUAL_RE = /voicemeeter|steam\s*streaming|wo\s*mic|stereo\s*mix|立体声混音|cable\s*(output|input)|vb-audio|virtual\s*(audio|cable|mic|device)|obs\s*virtual/i;
  var VOICE_MODE_ORDER = ['auto', 'local', 'browser', 'system'];
  var VOICE_MODE_SHORT = { auto: '自动', local: '仅本地', browser: '仅浏览器', system: '系统输入法' };
  var VOICE_MODES = {
    auto: '自动（本地ASR→浏览器→系统输入法）',
    local: '仅本地 ASR',
    browser: '仅浏览器语音识别',
    system: '系统输入法提示（Win+H）'
  };
  var VOICE_ENGINE_LABEL = { local: '本地 ASR', browser: '浏览器语音识别', system: '系统输入法' };
  var V = {
    opening: false, starting: false, processing: false, capsPending: null,
    engine: '', stream: null, ac: null, src: null, proc: null, chunks: [], srcRate: 0, t0: 0,
    ticker: null, maxTimer: null, maxSec: 0,
    level: 0, meter: null, meterTimer: null,
    probeId: 0, probeT0: 0, probePeak: 0, probeTimer: null
  };

  function voiceApi(){
    try{ return window.SpeechRecognition || window.webkitSpeechRecognition || null; }catch(e){ return null; }
  }
  function voiceMode(){ return VOICE_MODES[S.voiceMode] ? S.voiceMode : 'auto'; }
  function voiceModeLabel(m){ return VOICE_MODES[m || voiceMode()] || VOICE_MODES.auto; }
  function voiceNow(){ return Date.now(); }
  function voiceMicApi(){
    try{ return !!(navigator && navigator.mediaDevices && typeof navigator.mediaDevices.getUserMedia === 'function'); }catch(e){ return false; }
  }

  /* ---- W60 麦克风可用性：设备选择（label / 虚拟设备标注 / localStorage 记忆）+ 实时电平条 + 录音前 0.5s 电平探测 ----
     只作用于本地录音链路；不新增任何请求链路，不改变 window.__bmVoiceInput 既有方法。 */
  var VOICE_DEV_CACHE = [];
  function voiceDevIsVirtual(label){
    try{ return VOICE_VIRTUAL_RE.test(String(label || '')); }catch(e){ return false; }
  }
  function voiceDevShortLabel(label, idx){
    var lb = String(label || '').replace(/\s+/g, ' ').trim();
    if (!lb) lb = '设备 ' + ((Number(idx) || 0) + 1) + '（未授权）';
    if (lb.length > 26) lb = lb.slice(0, 26) + '…';
    return lb;
  }
  function voiceDevOptions(){
    var out = [{ id: '', label: '系统默认麦克风', virtual: false }];
    var list = VOICE_DEV_CACHE || [];
    for (var i = 0; i < list.length; i++){
      out.push({ id: String(list[i].deviceId || ''), label: voiceDevShortLabel(list[i].label, i), virtual: voiceDevIsVirtual(list[i].label) });
    }
    return out;
  }
  function voiceDevLabel(){
    var id = String(S.voiceDev || '');
    if (!id) return '系统默认麦克风';
    var list = VOICE_DEV_CACHE || [];
    for (var i = 0; i < list.length; i++){
      if (String(list[i].deviceId) === id){
        return voiceDevShortLabel(list[i].label, i) + (voiceDevIsVirtual(list[i].label) ? '（虚拟，可能无声）' : '');
      }
    }
    return '已保存设备（当前不可用）';
  }
  function voiceDevSyncSelect(){
    var sel = $('bmMcVoiceDev');
    if (!sel) return;
    var devId = String(S.voiceDev || '');
    var opts = voiceDevOptions();
    var html = '', found = !devId;
    for (var i = 0; i < opts.length; i++){
      var on = (opts[i].id === devId);
      if (on) found = true;
      html += '<option value="' + esc(opts[i].id) + '"' + (on ? ' selected' : '') + '>' +
        esc(opts[i].label + (opts[i].virtual ? '（虚拟，可能无声）' : '')) + '</option>';
    }
    if (!found) html = '<option value="' + esc(devId) + '" selected>已保存设备（当前不可用）</option>' + html;
    if (sel.__bmDevHtml !== html){ sel.__bmDevHtml = html; sel.innerHTML = html; }
    sel.title = '麦克风设备：' + voiceDevLabel();
  }
  function voiceDevRefresh(silent){
    var md = null;
    try{ md = navigator && navigator.mediaDevices; }catch(e0){ md = null; }
    if (!md || typeof md.enumerateDevices !== 'function'){ voiceDevSyncSelect(); return Promise.resolve(VOICE_DEV_CACHE); }
    var p = null;
    try{ p = md.enumerateDevices(); }catch(e1){ voiceDevSyncSelect(); return Promise.resolve(VOICE_DEV_CACHE); }
    return Promise.resolve(p).then(function(list){
      var ins = [], arr = list || [];
      for (var i = 0; i < arr.length; i++){
        if (String(arr[i].kind || '') !== 'audioinput') continue;
        ins.push({ deviceId: String(arr[i].deviceId || ''), label: String(arr[i].label || '') });
      }
      VOICE_DEV_CACHE = ins;
      voiceDevSyncSelect();
      if (!silent && !ins.length) toast('没有检测到麦克风设备（可插入麦克风或按 Win+H 用系统语音输入）');
      return ins;
    }, function(){ voiceDevSyncSelect(); return VOICE_DEV_CACHE; });
  }
  function setVoiceDevice(id, logIt){
    var devId = String(id || '');
    S.voiceDev = devId;
    safeSet(LS_VOICE_DEV, devId);
    voiceDevSyncSelect();
    var lb = voiceDevLabel();
    if (logIt){
      try{ pushEvent('sys', '语音输入：麦克风设备 → ' + lb, { which: 'voice', device: devId, device_label: lb, virtual: voiceDevIsVirtual(lb) }); }catch(e0){}
      if (devId && voiceDevIsVirtual(lb)) toast('已选：' + lb + '（录音可能全零，建议换真实麦克风）');
    }
    return S.voiceDev;
  }
  function cycleVoiceDevice(dir){
    var opts = voiceDevOptions(), cur = 0;
    for (var i = 0; i < opts.length; i++){ if (opts[i].id === String(S.voiceDev || '')){ cur = i; break; } }
    cur = (cur + (Number(dir) || 1) + opts.length) % opts.length;
    return setVoiceDevice(opts[cur].id, true);
  }
  /* 实时电平条：10 段，position:fixed 悬浮在语音按钮上方（不参与控制台布局、不改全局 CSS） */
  function voiceMeterEnsure(){
    if (V.meter) return V.meter;
    var b = $('bmAsstVoice');
    if (!b || !b.parentNode || !document.body) return null;
    var wrap = document.createElement('div');
    wrap.id = 'bmVoiceMeter';
    wrap.setAttribute('aria-hidden', 'true');
    wrap.style.cssText = 'position:fixed;z-index:2147483000;display:none;align-items:flex-end;gap:2px;height:14px;padding:2px 4px;border-radius:6px;background:rgba(0,0,0,.55);pointer-events:none';
    for (var i = 0; i < 10; i++){
      var seg = document.createElement('span');
      seg.style.cssText = 'display:block;width:3px;height:4px;border-radius:1px;background:rgba(255,255,255,.16)';
      wrap.appendChild(seg);
    }
    try{ document.body.appendChild(wrap); }catch(eApp){ return null; }
    V.meter = wrap;
    return wrap;
  }
  function voiceMeterPlace(){
    var b = $('bmAsstVoice'), w = V.meter;
    if (!b || !w || !b.getBoundingClientRect) return;
    try{
      var r = b.getBoundingClientRect();
      var top = Math.round(r.top) - 16;
      if (top < 2) top = Math.round(r.bottom) + 2;
      w.style.left = Math.max(2, Math.round(r.left)) + 'px';
      w.style.top = top + 'px';
    }catch(e){}
  }
  function voiceMeterShow(on){
    var w = voiceMeterEnsure();
    if (!w) return;
    if (!on){ w.style.display = 'none'; return; }
    voiceMeterPlace();
    w.style.display = 'flex';
  }
  function voiceMeterPaint(peak){
    var w = V.meter;
    if (!w) return;
    var lv = Math.max(0, Math.min(1, Number(peak) || 0));
    var lit = Math.max(0, Math.min(10, Math.round(Math.sqrt(lv / 0.08) * 10)));
    var segs = w.childNodes || [];
    for (var i = 0; i < segs.length; i++){
      var on = (i < lit);
      segs[i].style.background = on ? (i < 7 ? '#5ad469' : (i < 9 ? '#e6c34a' : '#e0605a')) : 'rgba(255,255,255,.16)';
      segs[i].style.height = on ? (5 + i) + 'px' : '4px';
    }
  }
  function voiceMeterTick(){
    if (!S.voice.listening){ voiceMeterShow(false); return; }
    voiceMeterPaint(V.level || 0);
  }
  function voiceProbeArm(){
    /* 录音前 0.5s 电平探测：peak < VOICE_PROBE_FLOOR → 停止录音、直接提示、不发起上传（避免后端静音短路 + 浏览器兜底二次失败） */
    V.probeId = (V.probeId || 0) + 1;
    var id = V.probeId;
    V.probeT0 = voiceNow();
    V.probePeak = 0;
    if (V.probeTimer){ clearTimeout(V.probeTimer); V.probeTimer = null; }
    V.probeTimer = setTimeout(function(){
      V.probeTimer = null;
      if (V.probeId !== id) return;
      if (!S.voice.listening || S.voice.engine !== 'local') return;
      var peak = Number(V.probePeak || 0);
      if (peak >= VOICE_PROBE_FLOOR) return;
      var devLb = voiceDevLabel();
      try{ voiceCleanup(); }catch(eCl){}
      S.voice.listening = false; S.voice.engine = ''; S.voice.phase = 'idle';
      setVoiceUi(false);
      var msg = '当前麦克风没有声音：' + devLb + ' —— 请换一个设备或检查是否被静音（也可按 Win+H 用系统语音输入）';
      toast(msg);
      try{ pushEvent('sys', '语音输入：' + msg, { which: 'voice', engine: 'local', error: 'mic_silent', peak: peak, device: String(S.voiceDev || ''), device_label: devLb }); }catch(e1){}
      try{ focusInputNow(); }catch(e2){}
    }, VOICE_PROBE_MS);
  }
  /* 设备下拉变更（菜单里是 <select>，change 冒泡到 document，不在菜单构建处额外绑定） */
  document.addEventListener('change', function(e){
    try{
      var t = e && e.target;
      if (t && t.id === 'bmMcVoiceDev') setVoiceDevice(t.value, true);
    }catch(eDev){}
  });
  /* 打开 ⚙ 菜单时刷新设备列表（未授权前 label 为空 → 显示「设备 N（未授权）」；授权后自动补真实名字） */
  document.addEventListener('click', function(e){
    try{
      var t = e && e.target;
      if (t && t.closest && t.closest('#bmMcMenuBtn')) setTimeout(function(){ try{ voiceDevRefresh(true); }catch(eR){} }, 0);
    }catch(eM){}
  }, true);
  try{
    if (navigator && navigator.mediaDevices && typeof navigator.mediaDevices.addEventListener === 'function'){
      navigator.mediaDevices.addEventListener('devicechange', function(){ try{ voiceDevRefresh(true); }catch(eDC2){} });
    }
  }catch(eDC){}

  /* ---- 纯函数：重采样 / 编码 16k 单声道 PCM16 WAV / base64 / 引擎选择（可在假 DOM 单测里直接验证） ---- */
  function voiceResample(input, srcRate, dstRate){
    var n = (input && input.length) ? input.length : 0;
    if (!n) return new Float32Array(0);
    if (!srcRate || !dstRate || srcRate === dstRate) return input;
    var ratio = srcRate / dstRate;
    var outN = Math.max(1, Math.round(n / ratio));
    var out = new Float32Array(outN);
    for (var i = 0; i < outN; i++){
      var pos = i * ratio;
      var i0 = Math.floor(pos);
      if (i0 > n - 1) i0 = n - 1;
      var i1 = Math.min(n - 1, i0 + 1);
      var a = Number(input[i0]) || 0;
      var b = Number(input[i1]) || 0;
      out[i] = a + ((b - a) * (pos - i0));
    }
    return out;
  }
  function voiceEncodeWav(samples, rate){
    rate = Number(rate) || VOICE_TARGET_RATE;
    var n = (samples && samples.length) ? samples.length : 0;
    var buf = new ArrayBuffer(44 + n * 2);
    var dv = new DataView(buf);
    function ws(off, s){ for (var i = 0; i < s.length; i++) dv.setUint8(off + i, s.charCodeAt(i)); }
    ws(0, 'RIFF'); dv.setUint32(4, 36 + n * 2, true); ws(8, 'WAVE');
    ws(12, 'fmt '); dv.setUint32(16, 16, true); dv.setUint16(20, 1, true); dv.setUint16(22, 1, true);
    dv.setUint32(24, rate, true); dv.setUint32(28, rate * 2, true); dv.setUint16(32, 2, true); dv.setUint16(34, 16, true);
    ws(36, 'data'); dv.setUint32(40, n * 2, true);
    for (var j = 0; j < n; j++){
      var x = Number(samples[j]) || 0;
      if (x > 1) x = 1; else if (x < -1) x = -1;
      dv.setInt16(44 + j * 2, x < 0 ? Math.round(x * 32768) : Math.round(x * 32767), true);
    }
    return new Uint8Array(buf);
  }
  function voiceBytesToBase64(bytes){
    var out = '', chunk = 0x8000;
    var len = bytes ? bytes.length : 0;
    for (var i = 0; i < len; i += chunk){
      out += String.fromCharCode.apply(null, bytes.subarray(i, Math.min(len, i + chunk)));
    }
    return btoa(out);
  }
  function voicePickEngine(mode, env){
    mode = (mode && VOICE_MODES[mode]) ? mode : 'auto';
    env = env || {};
    var localOk = !!env.localReady && !!env.mic;
    var srOk = !!env.browser;
    if (mode === 'local') return localOk ? 'local' : 'none';
    if (mode === 'browser') return srOk ? 'browser' : 'none';
    if (mode === 'system') return 'system';
    if (localOk) return 'local';
    if (srOk) return 'browser';
    return 'system';
  }

  /* ---- 设置 / 菜单 / 按钮状态 ---- */
  function syncVoiceMenu(){
    var mb = $('bmMcMenuVoice');
    if (mb) mb.textContent = '语音输入：' + (S.voiceOn ? '开' : '关');
    var sb = $('bmMcMenuVoiceSend');
    if (sb) sb.textContent = '语音自动发送：' + (S.voiceAutoSend ? '开' : '关');
    var mdb = $('bmMcVoiceMode');
    if (mdb) mdb.textContent = '语音方式：' + (VOICE_MODE_SHORT[voiceMode()] || '自动');
    voiceDevSyncSelect();
  }
  function initVoiceUi(){
    var b = $('bmAsstVoice');
    if (!b) return;
    if (!S.voiceOn){
      b.disabled = true; b.classList.add('off');
      b.title = '语音输入已关闭'; b.setAttribute('aria-label', '语音输入已关闭');
      return;
    }
    b.disabled = false;
    b.classList.remove('off');
    var tip = '语音输入：' + voiceModeLabel(voiceMode());
    b.title = tip; b.setAttribute('aria-label', tip);
  }
  function setVoiceEnabled(on, logIt){
    S.voiceOn = !!on;
    safeSet(LS_VOICE, S.voiceOn ? '1' : '0');
    syncVoiceMenu();
    initVoiceUi();
    if (logIt) pushEvent('sys', '语音输入开关：' + (S.voiceOn ? '开' : '关'), { which: 'voice', on: S.voiceOn });
    try{ syncPip(); }catch(eV){}
  }
  function setVoiceMode(m, logIt){
    S.voiceMode = VOICE_MODES[m] ? m : 'auto';
    safeSet(LS_VOICE_MODE, S.voiceMode);
    syncVoiceMenu();
    initVoiceUi();
    if (logIt) pushEvent('sys', '语音输入方式：' + voiceModeLabel(S.voiceMode), { which: 'voice', mode: S.voiceMode });
    try{ syncPip(); }catch(eV2){}
  }
  function cycleVoiceMode(dir){
    var i = VOICE_MODE_ORDER.indexOf(voiceMode());
    if (i < 0) i = 0;
    i = (i + (dir || 1) + VOICE_MODE_ORDER.length) % VOICE_MODE_ORDER.length;
    setVoiceMode(VOICE_MODE_ORDER[i], true);
  }
  function setVoiceAutoSend(on, logIt){
    S.voiceAutoSend = !!on;
    safeSet(LS_VOICE_SEND, S.voiceAutoSend ? '1' : '0');
    syncVoiceMenu();
    if (logIt) pushEvent('sys', '语音输入：识别后自动发送 ' + (S.voiceAutoSend ? '开' : '关'), { which: 'voice', auto_send: !!S.voiceAutoSend });
    try{ syncPip(); }catch(eV3){}
  }
  function setVoiceUi(on){
    var b = $('bmAsstVoice');
    if (!b) return;
    b.classList.toggle('listening', !!on);
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    b.textContent = on ? (S.voice.engine === 'browser' ? '听 0s' : '停止 0s') : '语音';
  }
  function voiceSetBtnText(txt){
    var b = $('bmAsstVoice');
    if (b && String(b.textContent || '') !== txt) b.textContent = txt;
  }
  function voiceStopTicker(){
    if (V.ticker){ clearInterval(V.ticker); V.ticker = null; }
    if (V.maxTimer){ clearTimeout(V.maxTimer); V.maxTimer = null; }
  }
  function voiceTick(){
    if (!S.voice.listening){ voiceStopTicker(); return; }
    var elapsed = Math.max(0, voiceNow() - V.t0) / 1000;
    var maxS = V.maxSec || VOICE_MAX_SEC;
    if (elapsed >= maxS) elapsed = maxS;
    var txt = (S.voice.engine === 'browser' ? '听 ' : '停止 ') + elapsed.toFixed(1) + 's';
    voiceSetBtnText(txt);
  }
  function voiceFail(code, msg, resetUi){
    var tip = msg || ('语音输入失败：' + code);
    if (resetUi) setVoiceUi(false);
    toast(tip);
    try{ pushEvent('sys', '语音输入失败：' + tip, { which: 'voice', code: String(code || '') }); }catch(e0){}
  }
  function voiceSystemHint(reason){
    try{ focusInputNow(); }catch(eF){}
    var tip = '请按 Win+H 用系统语音输入（输入框已聚焦）';
    toast(tip);
    try{
      pushEvent('sys', '语音输入：' + tip + '；也可用输入法自带语音' + (reason ? (' · ' + reason) : ''),
        { which: 'voice', engine: 'system', reason: String(reason || '') });
    }catch(e1){}
  }

  /* ---- 识别文本交付：写 #bmAsstInput + 记事件 + 按设置自动发送（复用 #bmAsstSend → 既有 onSend 链路） ---- */
  function voiceDeliver(text, meta){
    meta = meta || {};
    text = String(text == null ? '' : text).replace(/\s+/g, ' ').trim();
    if (!text) return false;
    var inp = $('bmAsstInput');
    var base = (meta.base !== undefined) ? String(meta.base || '') : (inp ? String(inp.value || '') : '');
    if (inp){
      inp.value = (base ? (base + ' ') : '') + text;
      try{ inp.dispatchEvent(new Event('input', { bubbles: true })); }catch(e0){}
      try{ autoGrowInput(); }catch(e1){}
      try{ if (window.__bmConsoleHome && window.__bmConsoleHome.syncInput) window.__bmConsoleHome.syncInput(); }catch(e2){}
    }
    var eng = String(meta.engine || 'local');
    var busy = false;
    try{ busy = !!(window.__bmAssistant && typeof window.__bmAssistant.busy === 'function' && window.__bmAssistant.busy()); }catch(e3){}
    var willSend = !!(S.voiceAutoSend && !base && !busy);
    try{
      pushEvent('sys', '语音输入：' + text + '（' + (VOICE_ENGINE_LABEL[eng] || eng)
        + (meta.elapsed_ms ? (' · ' + (Number(meta.elapsed_ms) / 1000).toFixed(1) + 's') : '') + '）',
        { which: 'voice', engine: eng, lang: String(meta.lang || ''), elapsed_ms: Number(meta.elapsed_ms) || 0,
          duration_ms: Number(meta.duration_ms) || 0, confidence: (meta.confidence === undefined ? null : meta.confidence),
          auto_send: willSend });
    }catch(e4){}
    if (willSend){
      var sb = $('bmAsstSend');
      if (sb && !sb.disabled && typeof sb.click === 'function'){
        try{ sb.click(); }catch(e5){}
        return true;
      }
    }
    try{ focusInputNow(); }catch(e6){}
    if (S.voiceAutoSend && busy) toast('已填入识别文本（上一条回复尚未结束，未自动发送，按 Enter 发送）');
    else if (S.voiceAutoSend && base) toast('已追加到输入框（含你已输入的内容，未自动发送，可编辑后按 Enter 发送）');
    else if (S.voiceAutoSend) toast('已填入识别文本，按 Enter 发送');
    return true;
  }

  /* ---- 本地录音（getUserMedia + WebAudio → 重采样 16k → PCM16 WAV） ---- */
  function voiceCleanup(){
    voiceStopTicker();
    if (V.probeTimer){ clearTimeout(V.probeTimer); V.probeTimer = null; }
    V.probeId = (V.probeId || 0) + 1;
    V.probePeak = 0;
    if (V.meterTimer){ clearInterval(V.meterTimer); V.meterTimer = null; }
    try{ voiceMeterShow(false); }catch(eM0){}
    V.level = 0;
    try{ if (V.proc){ V.proc.onaudioprocess = null; try{ V.proc.disconnect(); }catch(e1){} } }catch(e2){}
    try{ if (V.src && typeof V.src.disconnect === 'function') V.src.disconnect(); }catch(e3){}
    try{
      if (V.stream && typeof V.stream.getTracks === 'function'){
        var ts = V.stream.getTracks() || [];
        for (var i = 0; i < ts.length; i++){ try{ ts[i].stop(); }catch(e4){} }
      }
    }catch(e5){}
    try{
      if (V.ac && typeof V.ac.close === 'function'){
        var cp = V.ac.close();
        if (cp && typeof cp.catch === 'function') cp.catch(function(){});
      }
    }catch(e6){}
    V.proc = null; V.src = null; V.stream = null; V.ac = null;
  }
  function voiceCapsFetch(force){
    var now = voiceNow();
    if (!force && S.voiceCaps && (now - (S.voiceCapsAt || 0)) < 60000) return Promise.resolve(S.voiceCaps);
    if (!force && V.capsPending) return V.capsPending;
    var p = getJson(VOICE_API_STATUS).then(function(j){
      V.capsPending = null;
      var okObj = !!(j && j.ok !== false && typeof j === 'object');
      var caps = {
        ok: okObj,
        ready: !!(okObj && j.ready),
        reason: String((j && (j.reason || j.error)) || (okObj && j.ready ? '' : 'status_unavailable')),
        engine: String((j && j.engine) || ''),
        at: voiceNow()
      };
      S.voiceCaps = caps; S.voiceCapsAt = caps.at;
      return caps;
    });
    V.capsPending = p;
    return p;
  }
  function voiceStartLocal(){
    var md = null;
    try{ md = navigator && navigator.mediaDevices; }catch(e0){ md = null; }
    if (!md || typeof md.getUserMedia !== 'function'){
      try{ focusInputNow(); }catch(eF0){}
      voiceFail('insecure', '当前页面无法使用麦克风（需 http://127.0.0.1 或 https 安全上下文）；请按 Win+H 用系统语音输入（输入框已聚焦）', false);
      return;
    }
    var AC = window.AudioContext || window.webkitAudioContext;
    if (!AC){ voiceLocalFailed('no_audio_context', '当前浏览器不支持 WebAudio 录音', {}); return; }
    V.starting = true;
    var wantDev = String(S.voiceDev || '');
    var micCons = wantDev ? { audio: { deviceId: { exact: wantDev } }, video: false } : { audio: true, video: false };
    function voiceOpenMic(c){
      var r0 = null;
      try{ r0 = md.getUserMedia(c); }catch(eG0){ return Promise.reject(eG0); }
      return Promise.resolve(r0).catch(function(err){
        var nm = String((err && err.name) || '');
        if (wantDev && (nm === 'OverconstrainedError' || nm === 'ConstraintNotSatisfiedError' || nm === 'NotFoundError' ||
            nm === 'DevicesNotFoundError' || nm === 'NotReadableError')){
          /* 记忆的设备已不存在 / 被独占：回退系统默认（不让用户卡死），并清掉失效记忆 */
          setVoiceDevice('', false);
          toast('已保存的麦克风不可用，改用系统默认麦克风');
          return md.getUserMedia({ audio: true, video: false });
        }
        throw err;
      });
    }
    var p = voiceOpenMic(micCons);
    Promise.resolve(p).then(function(stream){
      try{
        V.stream = stream;
        var ac = new AC();
        V.ac = ac;
        var src = ac.createMediaStreamSource(stream);
        V.src = src;
        var proc = null;
        if (typeof ac.createScriptProcessor === 'function') proc = ac.createScriptProcessor(4096, 1, 1);
        else if (typeof ac.createJavaScriptNode === 'function') proc = ac.createJavaScriptNode(4096, 1, 1);
        if (!proc) throw { __voice: 'no_audio_context', message: '当前浏览器不支持 WebAudio 采集' };
        V.proc = proc;
        V.srcRate = Number(ac.sampleRate) || 48000;
        V.chunks = [];
        V.level = 0;
        try{
          var _tk = (stream && typeof stream.getAudioTracks === 'function') ? stream.getAudioTracks()[0] : null;
          var _st = (_tk && typeof _tk.getSettings === 'function') ? _tk.getSettings() : null;
          var _real = (_st && _st.deviceId) ? String(_st.deviceId) : '';
          if (wantDev && _real && _real !== wantDev){
            setVoiceDevice('', false);
            toast('系统实际给了另一个麦克风，已改回系统默认');
          }
        }catch(eDev2){}
        try{ voiceDevRefresh(true); }catch(eDev3){}   /* 授权后 label 才有值：录一次即补全设备名 */
        proc.onaudioprocess = function(ev){
          try{
            var ib = ev && ev.inputBuffer;
            var buf = ib.getChannelData(0);
            var copy = new Float32Array(buf.length);
            copy.set(buf);
            V.chunks.push(copy);
            var pk = 0, av = 0;
            for (var vi = 0; vi < buf.length; vi += 4){
              av = buf[vi] < 0 ? -buf[vi] : buf[vi];
              if (av > pk) pk = av;
            }
            V.level = (pk > (V.level || 0)) ? pk : (V.level || 0) * 0.7;
            if (V.probeT0 && (voiceNow() - V.probeT0) <= (VOICE_PROBE_MS + 150) && pk > (V.probePeak || 0)) V.probePeak = pk;
          }catch(eCp){}
        };
        try{ src.connect(proc); proc.connect(ac.destination); }catch(eConn){}
        V.starting = false;
        V.t0 = voiceNow();
        V.maxSec = VOICE_MAX_SEC;
        S.voice.engine = 'local';
        S.voice.listening = true;
        S.voice.phase = 'recording';
        setVoiceUi(true);
        voiceStopTicker();
        V.ticker = setInterval(voiceTick, 200);
        if (V.meterTimer){ clearInterval(V.meterTimer); }
        V.meterTimer = setInterval(voiceMeterTick, 100);
        try{ voiceMeterShow(true); }catch(eM1){}
        try{ voiceProbeArm(); }catch(eP1){}
        V.maxTimer = setTimeout(function(){ V.maxTimer = null; try{ voiceStopLocal(true); }catch(eMt){} }, VOICE_MAX_SEC * 1000);
        try{ focusInputNow(); }catch(eF1){}
        toast('正在录音… ' + voiceDevLabel() + '（最长 ' + VOICE_MAX_SEC + ' 秒，前 0.5 秒检测电平）');
        pushEvent('sys', '语音输入：开始录音（本地 ASR，最长 ' + VOICE_MAX_SEC + ' 秒，设备：' + voiceDevLabel() + '）', { which: 'voice', engine: 'local', max_sec: VOICE_MAX_SEC, device: String(S.voiceDev || ''), device_label: voiceDevLabel() });
      }catch(e2){
        V.starting = false;
        voiceCleanup();
        S.voice.listening = false; S.voice.engine = ''; S.voice.phase = 'idle';
        setVoiceUi(false);
        var code = (e2 && e2.__voice) || 'mic_error';
        voiceLocalFailed(code, (e2 && e2.message) || String(e2), {});
      }
    }, function(err){
      try{
        V.starting = false;
        voiceCleanup();
        S.voice.listening = false; S.voice.engine = ''; S.voice.phase = 'idle';
        setVoiceUi(false);
        var name = String((err && err.name) || '');
        if (name === 'NotAllowedError' || name === 'SecurityError' || name === 'PermissionDeniedError'){
          voiceFail('mic_not_allowed', '麦克风未授权：请在浏览器地址栏/系统隐私设置允许麦克风后重试（也可按 Win+H 用系统语音输入）', true);
        } else if (name === 'NotFoundError' || name === 'DevicesNotFoundError'){
          voiceFail('no_device', '没有检测到麦克风设备（可插入麦克风或按 Win+H 用系统语音输入）', true);
        } else if (name === 'NotReadableError' || name === 'TrackStartError'){
          voiceFail('device_busy', '麦克风被其他程序占用，请关闭占用程序后重试', true);
        } else {
          voiceFail('mic_error', '无法打开麦克风：' + (name || String(err)), true);
        }
      }catch(e3){}
    });
  }
  function voiceStopLocal(auto){
    if (!S.voice.listening || S.voice.engine !== 'local'){
      voiceCleanup();
      S.voice.listening = false;
      setVoiceUi(false);
      return;
    }
    voiceStopTicker();
    var chunks = V.chunks || [];
    var rate = V.srcRate || 48000;
    var t0 = V.t0 || voiceNow();
    voiceCleanup();
    S.voice.listening = false;
    S.voice.phase = 'transcribing';
    setVoiceUi(false);
    var durMs = Math.max(0, voiceNow() - t0);
    var total = 0, i;
    for (i = 0; i < chunks.length; i++) total += chunks[i].length;
    var pcm = new Float32Array(total), off = 0;
    for (i = 0; i < chunks.length; i++){ pcm.set(chunks[i], off); off += chunks[i].length; }
    V.chunks = [];
    if (total < 800 || durMs < 250){
      S.voice.phase = 'idle';
      voiceFail('too_short', '录音太短（不足 0.3 秒），请再点一次语音并说话', false);
      return;
    }
    var res = voiceResample(pcm, rate, VOICE_TARGET_RATE);
    var wav = voiceEncodeWav(res, VOICE_TARGET_RATE);
    if (auto){
      try{ pushEvent('sys', '语音输入：已到最长 ' + VOICE_MAX_SEC + ' 秒，自动停止录音', { which: 'voice', engine: 'local', auto_stop: true }); }catch(eA){}
    }
    voiceTranscribeLocal(wav, { srcRate: rate, durMs: durMs, auto: !!auto });
  }
  function voiceTranscribeLocal(wav, meta){
    meta = meta || {};
    if (V.processing) return;
    V.processing = true;
    S.voice.phase = 'transcribing';
    setVoiceUi(false);
    voiceSetBtnText('识别…');
    var t0 = voiceNow();
    toast('正在识别语音…');
    var b64 = '';
    try{ b64 = voiceBytesToBase64(wav); }catch(e0){
      V.processing = false; S.voice.phase = 'idle'; setVoiceUi(false);
      voiceLocalFailed('encode_failed', '录音编码失败', meta);
      return;
    }
    try{
      pushEvent('sys', '语音输入：本地 ASR 识别中（' + (Math.round(wav.length / 102.4) / 10) + ' KB）',
        { which: 'voice', engine: 'local', bytes: wav.length });
    }catch(e1){}
    var body = { audio_base64: b64, format: 'wav', sample_rate: VOICE_TARGET_RATE, duration_ms: Math.round(meta.durMs || 0), lang: 'zh' };
    postJson(VOICE_API_TRANSCRIBE, body, 24000).then(function(j){
      V.processing = false; S.voice.phase = 'idle'; setVoiceUi(false);
      var elapsed = voiceNow() - t0;
      var txt = String((j && j.text) || '').trim();
      if (j && j.ok && txt){
        voiceDeliver(txt, {
          engine: 'local', via: 'local', lang: String(j.lang || 'zh'),
          elapsed_ms: Number(j.elapsed_ms) || elapsed, duration_ms: Number(j.duration_ms) || Number(meta.durMs) || 0,
          confidence: (j.confidence === undefined ? null : j.confidence)
        });
        return;
      }
      var code = String((j && j.error) || (j && j.ok ? 'no_speech' : 'http_error'));
      var msg = String((j && j.message) || '');
      var _pk = (j && j.peak !== undefined && j.peak !== null && isFinite(Number(j.peak))) ? Number(j.peak) : null;
      var _devLb = voiceDevLabel();
      if (_pk !== null){
        var _pkTxt = String(Math.round(_pk * 1000) / 1000);
        if (_pk < 0.004 && (code === 'no_speech' || code === 'empty_audio' || code === 'asr_failed' || code === 'internal')){
          code = 'mic_silent';
          msg = '当前麦克风几乎没有声音（peak=' + _pkTxt + '，设备：' + _devLb + '）—— 请换一个麦克风设备或检查是否被静音（也可按 Win+H 用系统语音输入）';
        } else {
          msg = (msg ? (msg + ' ') : '') + '（peak=' + _pkTxt + '，设备：' + _devLb + '）';
        }
      } else if (code === 'no_speech' && !msg){
        msg = '没有听清说话内容（设备：' + _devLb + '）—— 可换一个麦克风设备，或按 Win+H 用系统语音输入';
      }
      voiceLocalFailed(code, msg, meta);
    });
  }
  function voiceLocalFailed(code, msg, meta){
    var mode = voiceMode();
    var why = msg || code;
    try{
      pushEvent('sys', '语音输入：本地 ASR 未能识别（' + code + (msg ? ('：' + msg) : '') + '）',
        { which: 'voice', engine: 'local', error: String(code || '') });
    }catch(e0){}
    if (code === 'mic_silent'){ voiceFail(code, why, true); return; }
    if (mode === 'local'){ voiceFail(code, '本地语音识别失败：' + why, true); return; }
    /* auto 回退：① 浏览器语音识别 → ② 系统输入法提示（Win+H） */
    if (voiceApi()){
      toast('本地识别不可用（' + code + '），改用浏览器语音识别…');
      voiceStartBrowser(meta || {});
      return;
    }
    voiceSystemHint('本地 ASR 不可用：' + code);
  }

  /* ---- 浏览器语音识别（回退 ①；沿用原 SpeechRecognition 逻辑，补停止/计时/回退/自动发送） ---- */
  function voiceStartBrowser(meta){
    meta = meta || {};
    var SR = voiceApi();
    if (!SR){ voiceSystemHint('浏览器不支持语音识别'); return; }
    if (S.voice.listening) return;
    try{
      var rec = new SR();
      rec.lang = 'zh-CN';
      rec.interimResults = true;
      rec.continuous = false;
      rec.maxAlternatives = 1;
      var base = String(($('bmAsstInput') && $('bmAsstInput').value) || '');
      var finalTxt = '', lastTxt = '';
      V.t0 = voiceNow();
      V.maxSec = VOICE_MAX_SEC;
      rec.onresult = function(ev){
        var txt = '', fin = '';
        try{
          for (var i = 0; i < ev.results.length; i++){
            var r = ev.results[i];
            if (r && r[0] && r[0].transcript){
              txt += String(r[0].transcript);
              if (r.isFinal) fin += String(r[0].transcript);
            }
          }
        }catch(e0){}
        if (fin) finalTxt = fin;
        if (txt) lastTxt = txt;
        var inp = $('bmAsstInput');
        if (inp && txt){
          inp.value = (base ? (base + ' ') : '') + txt;
          try{ autoGrowInput(); }catch(eG){}
          try{ if (window.__bmConsoleHome && window.__bmConsoleHome.syncInput) window.__bmConsoleHome.syncInput(); }catch(eG2){}
        }
      };
      rec.onerror = function(ev){
        var wasListening = S.voice.listening;
        S.voice.listening = false; S.voice.rec = null; S.voice.engine = ''; S.voice.phase = 'idle';
        voiceStopTicker(); setVoiceUi(false);
        var er = String((ev && ev.error) || 'unknown');
        var tip = (er === 'not-allowed' || er === 'service-not-allowed') ? '语音输入未授权'
          : (er === 'no-speech' ? '没有听到声音' : ('语音输入不可用：' + er));
        try{ pushEvent('sys', '语音输入失败：' + tip, { which: 'voice', engine: 'browser', code: er }); }catch(e2){}
        if (er === 'no-speech'){ toast(tip); return; }
        if (voiceMode() === 'auto' && wasListening) voiceSystemHint('浏览器语音识别失败：' + er);
        else toast(tip);
      };
      rec.onend = function(){
        var wasListening = S.voice.listening;
        S.voice.listening = false; S.voice.rec = null; S.voice.engine = ''; S.voice.phase = 'idle';
        voiceStopTicker(); setVoiceUi(false);
        if (!wasListening) return;
        var use = finalTxt || lastTxt;
        if (!use){ toast('没有听清说话内容'); return; }
        voiceDeliver(use, { engine: 'browser', via: 'browser', base: base, lang: 'zh-CN', elapsed_ms: Math.max(0, voiceNow() - V.t0) });
      };
      S.voice.rec = rec;
      S.voice.engine = 'browser';
      S.voice.listening = true;
      S.voice.phase = 'recording';
      rec.start();
      setVoiceUi(true);
      voiceStopTicker();
      V.ticker = setInterval(voiceTick, 250);
      V.maxTimer = setTimeout(function(){ V.maxTimer = null; try{ if (S.voice.rec) S.voice.rec.stop(); }catch(eMs){} }, VOICE_MAX_SEC * 1000);
      toast('正在听…');
      pushEvent('sys', '语音输入：开始识别（浏览器语音识别）', { which: 'voice', engine: 'browser' });
    }catch(e3){
      S.voice.listening = false; S.voice.rec = null; S.voice.engine = ''; S.voice.phase = 'idle';
      voiceStopTicker(); setVoiceUi(false);
      voiceFail('browser_unavailable', '浏览器语音识别不可用：' + String((e3 && e3.message) || e3), true);
    }
  }

  /* ---- 主入口：#bmAsstVoice 点击（开始/停止）、PiP 语音按钮代理 ---- */
  function onVoice(){
    if (!S.voiceOn){ toast('语音输入已关闭（⚙ 菜单 → 语音输入：开）'); return; }
    if (S.voice.listening){
      if (S.voice.engine === 'local'){ voiceStopLocal(false); return; }
      if (S.voice.rec){ try{ S.voice.rec.stop(); }catch(e1){} return; }
      S.voice.listening = false; S.voice.engine = ''; S.voice.phase = 'idle'; voiceStopTicker(); setVoiceUi(false);
      return;
    }
    if (V.processing){ toast('正在识别上一条语音…'); return; }
    if (V.starting){ toast('正在打开麦克风…'); return; }
    if (V.opening) return;
    var mode = voiceMode();
    if (mode === 'system'){ voiceSystemHint(''); return; }
    if (mode === 'browser'){ voiceStartBrowser({}); return; }
    /* local / auto：先查本地 ASR 就绪（GET /api/voice/status 只查文件/标记，60s 缓存，不加载模型） */
    V.opening = true;
    voiceCapsFetch(false).then(function(caps){
      V.opening = false;
      var mic = voiceMicApi();
      var engine = voicePickEngine(mode, { localReady: !!(caps && caps.ready), browser: !!voiceApi(), mic: mic });
      if (engine === 'local'){ voiceStartLocal(); return; }
      if (engine === 'browser'){ voiceStartBrowser({}); return; }
      if (engine === 'system'){
        voiceSystemHint((caps && !caps.ready) ? ('本地 ASR 不可用：' + String(caps.reason || 'not_ready')) : '');
        return;
      }
      if (mode === 'local'){
        if (!mic){
          try{ focusInputNow(); }catch(eF2){}
          voiceFail('insecure', '当前页面无法使用麦克风（需 http://127.0.0.1 或 https 安全上下文）；请按 Win+H 用系统语音输入（输入框已聚焦）', false);
          return;
        }
        voiceFail('engine_unavailable', '本地 ASR 不可用（' + String((caps && (caps.reason || 'not_ready')) || 'not_ready') + '）；可在 ⚙ 菜单把「语音方式」改为自动或系统输入法', false);
        return;
      }
      voiceSystemHint('当前环境没有可用的语音识别（本地 ASR 未就绪且浏览器不支持语音识别）');
    });
  }

  /* 对外可测 API（假 DOM 测试与真机调试共用；不影响既有 __bmMonWork） */
  window.__bmVoiceInput = {
    version: 'w57-voice-1.0.0',
    toggle: onVoice,
    stop: function(){
      if (!S.voice.listening) return false;
      if (S.voice.engine === 'local'){ voiceStopLocal(false); return true; }
      try{ if (S.voice.rec) S.voice.rec.stop(); }catch(e){}
      return true;
    },
    setMode: function(m){ setVoiceMode(m, false); return S.voiceMode; },
    setAutoSend: function(on){ setVoiceAutoSend(on, false); return S.voiceAutoSend; },
    setEnabled: function(on){ setVoiceEnabled(on, false); return S.voiceOn; },
    /* W60 新增（纯附加，不改变上面既有方法的签名/返回） */
    devices: function(){ return voiceDevRefresh(true); },
    listDevices: function(){ return voiceDevOptions(); },
    setDevice: function(id){ return setVoiceDevice(id, true); },
    cycleDevice: function(dir){ return cycleVoiceDevice(dir); },
    device: function(){
      var _lb = voiceDevLabel();
      return { id: String(S.voiceDev || ''), label: _lb, virtual: voiceDevIsVirtual(_lb), list: voiceDevOptions() };
    },
    state: function(){
      return {
        on: !!S.voiceOn, listening: !!S.voice.listening, engine: S.voice.engine || '', phase: S.voice.phase || 'idle',
        processing: !!V.processing, opening: !!V.opening, starting: !!V.starting,
        mode: voiceMode(), modeLabel: voiceModeLabel(), autoSend: !!S.voiceAutoSend,
        localReady: !!(S.voiceCaps && S.voiceCaps.ready), caps: S.voiceCaps || null, capsAt: S.voiceCapsAt || 0,
        browserSupported: !!voiceApi(), micSupported: voiceMicApi(), maxSec: VOICE_MAX_SEC,
        devId: String(S.voiceDev || ''), devLabel: voiceDevLabel(), devVirtual: voiceDevIsVirtual(voiceDevLabel()),
        level: Number(V.level) || 0, probeMs: VOICE_PROBE_MS, probeFloor: VOICE_PROBE_FLOOR
      };
    },
    pure: { resample: voiceResample, encodeWav: voiceEncodeWav, bytesToBase64: voiceBytesToBase64, pickEngine: voicePickEngine, modes: VOICE_MODES, order: VOICE_MODE_ORDER.slice() },
    _test: {
      deliver: voiceDeliver, systemHint: voiceSystemHint, startBrowser: voiceStartBrowser, startLocal: voiceStartLocal,
      stopLocal: voiceStopLocal, transcribeLocal: voiceTranscribeLocal, localFailed: voiceLocalFailed,
      capsFetch: voiceCapsFetch, tick: voiceTick, fail: voiceFail, settings: function(){ return { mode: S.voiceMode, autoSend: S.voiceAutoSend, voiceOn: S.voiceOn }; },
      setMaxSeconds: function(n){ VOICE_MAX_SEC = Math.max(0.08, Number(n) || 15); return VOICE_MAX_SEC; }
    }
  };
  /* ---------------- 输入框可写/聚焦/自适应（沿用 W50 修复：显式 pointer-events / user-select，按键隔离，自愈） ---------------- */
  function resetOverflowScroll(){
    try{
      var m = $('bmMonConsoleModal');
      var panes = m && m.querySelector('.bm-mc-panes'); if (panes) panes.scrollTop = 0;
      var bd = m && m.querySelector('.bm-mc-body'); if (bd) bd.scrollTop = 0;
      var w = m && m.querySelector('.bm-mc-win'); if (w) w.scrollTop = 0;
      var p = $('bmAsstPane'); if (p) p.scrollTop = 0;
    }catch(e){}
  }
  function ensureInputWritable(){
    var inp = $('bmAsstInput');
    if (!inp) return false;
    try{
      if (inp.disabled) inp.disabled = false;
      if (inp.readOnly) inp.readOnly = false;
      if (inp.hasAttribute('disabled')) inp.removeAttribute('disabled');
      if (inp.hasAttribute('readonly')) inp.removeAttribute('readonly');
      if (inp.tabIndex !== 0) inp.tabIndex = 0;
      var st = inp.style;
      if (st){
        if (st.pointerEvents !== 'auto') st.pointerEvents = 'auto';
        if (st.userSelect !== 'text') st.userSelect = 'text';
      }
    }catch(e0){}
    return true;
  }
  function autoGrowInput(){
    var inp = $('bmAsstInput');
    if (!inp) return;
    try{
      if (inp.style.setProperty){
        inp.style.setProperty('height', 'auto', 'important');
        var sh = Number(inp.scrollHeight) || 0;
        var h = Math.max(22, Math.min(96, sh || 22));
        inp.style.setProperty('height', h + 'px', 'important');
      } else {
        var sh2 = Number(inp.scrollHeight) || 0;
        inp.style.height = 'auto';
        inp.style.height = Math.max(22, Math.min(96, sh2 || 22)) + 'px';
      }
    }catch(e){}
  }
  function focusInputNow(){
    var inp = $('bmAsstInput');
    if (!inp) return false;
    ensureInputWritable();
    try{ inp.focus({ preventScroll: true }); }catch(e0){ try{ inp.focus(); }catch(e1){} }
    resetOverflowScroll();
    try{ autoGrowInput(); }catch(e2){}
    return true;
  }
  function focusInputOnce(){
    setTimeout(function(){
      try{
        if (!isOpen() || S.menuOpen || S.drag) return;
        var m = $('bmMonConsoleModal');
        if (!m) return;
        if (activePaneName(m) !== 'assistant') return;
        focusInputNow();
      }catch(e){}
    }, 70);
  }

  /* ---------------- 窗口几何：位置/大小（拖动 / 右下缩放手柄 / 视口夹取 / LS 记忆） ---------------- */
  function vw(){ return Math.max(320, Number(window.innerWidth) || (document.documentElement && document.documentElement.clientWidth) || 1280); }
  function vh(){ return Math.max(320, Number(window.innerHeight) || (document.documentElement && document.documentElement.clientHeight) || 800); }
  function minW(){ return Math.min(MIN_W, vw() - 8); }
  function minH(){ return Math.min(MIN_H, vh() - 8); }
  function maxW(){ return Math.max(minW(), Math.floor(vw() * 0.95)); }
  function maxH(){ return Math.max(minH(), Math.floor(vh() * 0.92)); }
  function normalizeMode(v){
    v = String(v || '');
    if (v === 'mini' || v === 'small' || v === 'compact' || v === 'pill') return 'mini';
    if (v === 'large' || v === 'big') return 'large';
    if (v === 'standard' || v === 'term' || v === 'normal' || v === 'mid') return 'standard';
    return '';
  }
  function modeLabel(m){ return (m === 'mini') ? '迷你悬浮' : ((m === 'large') ? '大窗' : '标准终端'); }
  function rememberedMode(){
    var v = normalizeMode(safeGet(LS_MODE, '') || '');
    return v || '';
  }
  function defaultGeom(mode){
    var W = vw(), H = vh();
    if (mode === 'large'){
      var w2 = Math.min(LARGE_W, Math.floor(W * 0.96));
      w2 = clampNum(Math.round(w2), minW(), maxW());
      var h2 = Math.min(LARGE_H, Math.floor(H * 0.88));
      h2 = clampNum(Math.round(h2), minH(), maxH());
      return { x: Math.round(Math.max(0, (W - w2) / 2)), y: Math.round(Math.max(0, (H - h2) / 2)), w: Math.round(w2), h: Math.round(h2) };
    }
    if (mode === 'mini'){
      /* 迷你悬浮（默认形态）：约 340×400，默认贴右下角（避开底部播放栏 ~92px），像桌面小助手/悬浮聊天框 */
      var wm = Math.min(MINI_W, Math.floor(W - 16));
      wm = clampNum(Math.round(wm), minW(), maxW());
      var hm = Math.min(MINI_H, Math.floor(H - 16));
      hm = clampNum(Math.round(hm), minH(), maxH());
      var xm = clampNum(Math.round(W - wm - 14), 0, Math.max(0, W - wm));
      var ym = clampNum(Math.round(H - hm - 92), 0, Math.max(0, H - hm));
      return { x: xm, y: ym, w: Math.round(wm), h: Math.round(hm) };
    }
    /* 标准终端：560×460 居中（比旧 980×640 小得多，不挡首页关键操作） */
    var w = Math.min(STD_W, Math.floor(W * 0.94));
    w = clampNum(Math.round(w), minW(), maxW());
    var h = Math.min(STD_H, Math.floor(H * 0.86));
    h = clampNum(Math.round(h), minH(), maxH());
    return { x: Math.round(Math.max(0, (W - w) / 2)), y: Math.round(Math.max(0, (H - h) / 2)), w: Math.round(w), h: Math.round(h) };
  }
  function loadSavedGeom(){
    S.savedPos = {}; S.savedSize = {};
    try{ var p = JSON.parse(safeGet(LS_POS, '') || 'null'); if (p && typeof p === 'object') S.savedPos = p; }catch(e){}
    try{ var z = JSON.parse(safeGet(LS_SIZE, '') || 'null'); if (z && typeof z === 'object') S.savedSize = z; }catch(e2){}
  }
  function geomFor(mode){
    mode = normalizeMode(mode) || 'mini';
    var d = defaultGeom(mode);
    var sp = (S.savedSize && S.savedSize[mode]) || null;
    var pp = (S.savedPos && S.savedPos[mode]) || null;
    var w = (sp && isFinite(Number(sp.w)) && Number(sp.w) > 0) ? Number(sp.w) : d.w;
    var h = (sp && isFinite(Number(sp.h)) && Number(sp.h) > 0) ? Number(sp.h) : d.h;
    w = clampNum(Math.round(w), minW(), maxW());
    h = clampNum(Math.round(h), minH(), maxH());
    var x = (pp && isFinite(Number(pp.x))) ? Number(pp.x) : d.x;
    var y = (pp && isFinite(Number(pp.y))) ? Number(pp.y) : d.y;
    x = clampNum(Math.round(x), 0, Math.max(0, vw() - w));
    y = clampNum(Math.round(y), 0, Math.max(0, vh() - h));
    return { x: x, y: y, w: w, h: h };
  }
  function applyGeometry(mode, g){
    var m = $('bmMonConsoleModal');
    if (!m) return null;
    var win = m.querySelector('.bm-mc-win');
    if (!win) return null;
    mode = normalizeMode(mode) || S.mode;
    g = g || geomFor(mode);
    g = { x: Math.round(g.x), y: Math.round(g.y), w: Math.round(g.w), h: Math.round(g.h) };
    S.geo[mode] = g;
    try{
      win.style.setProperty('--mc-x', g.x + 'px');
      win.style.setProperty('--mc-y', g.y + 'px');
      win.style.setProperty('--mc-w', g.w + 'px');
      win.style.setProperty('--mc-h', g.h + 'px');
    }catch(e){}
    try{ m.setAttribute('data-bm-geo', g.x + ',' + g.y + ',' + g.w + ',' + g.h); }catch(e2){}
    return g;
  }
  function saveGeom(mode){
    var g = S.geo[mode];
    if (!g) return;
    S.savedPos = S.savedPos || {}; S.savedSize = S.savedSize || {};
    S.savedPos[mode] = { x: g.x, y: g.y };
    S.savedSize[mode] = { w: g.w, h: g.h };
    try{ safeSet(LS_POS, JSON.stringify(S.savedPos)); }catch(e){}
    try{ safeSet(LS_SIZE, JSON.stringify(S.savedSize)); }catch(e2){}
  }
  function resetGeometry(){
    S.savedPos = {}; S.savedSize = {};
    try{ localStorage.removeItem(LS_POS); }catch(e){}
    try{ localStorage.removeItem(LS_SIZE); }catch(e2){}
    var g = defaultGeom(S.mode);
    return applyGeometry(S.mode, g);
  }
  function cancelDrag(){
    var s = S.drag;
    if (!s) return;
    if (s.raf) cancelRaf(s.raf);
    S.drag = null;
    try{ var m = $('bmMonConsoleModal'); if (m){ m.classList.remove('bm-mc-dragging'); m.classList.remove('bm-mc-resizing'); } }catch(e){}
  }
  function onWinPointerDown(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (e.button != null && e.button !== 0) return;
    var rz = t.closest('[data-mc-rz]');
    if (rz){ startResize(e, rz.getAttribute('data-mc-rz') || 'se'); return; }
    if (t.closest('#bmMcResize')){ startResize(e, 'se'); return; }
    if (t.closest('.bm-mc-head')){
      if (t.closest('button, select, input, textarea, a, option, #bmMcMenu, #bmMcMenuBtn')) return;
      startDrag(e);
    }
  }
  function onHeadDblClick(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('button, select, input, textarea, a, option, #bmMcMenu, #bmMcMenuBtn')) return;
    if (!t.closest('.bm-mc-title') && !t.closest('.bm-mc-head')) return;
    try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
    toggleMini();
  }
  function startDrag(e){
    var m = $('bmMonConsoleModal');
    var win = m && m.querySelector('.bm-mc-win');
    if (!m || !win) return;
    var mode = S.mode;
    var g = S.geo[mode] || geomFor(mode);
    var head = win.querySelector('.bm-mc-head');
    var st = { kind: 'drag', pid: e.pointerId, sx: e.clientX, sy: e.clientY, ox: g.x, oy: g.y, nx: g.x, ny: g.y, moved: false, mode: mode, raf: 0 };
    S.drag = st;
    closeMenu(false);
    try{ if (head && head.setPointerCapture && e.pointerId != null) head.setPointerCapture(e.pointerId); }catch(e0){}
    try{ e.preventDefault(); }catch(e1){}
    try{ m.classList.add('bm-mc-dragging'); }catch(e2){}
    function move(ev){
      var s = S.drag;
      if (!s || s.kind !== 'drag') return;
      if (s.pid != null && ev.pointerId != null && ev.pointerId !== s.pid) return;
      var dx = ev.clientX - s.sx, dy = ev.clientY - s.sy;
      if (!s.moved && (Math.abs(dx) + Math.abs(dy) < 3)) return;
      s.moved = true;
      var gg = S.geo[s.mode] || geomFor(s.mode);
      s.nx = clampNum(Math.round(s.ox + dx), 0, Math.max(0, vw() - gg.w));
      s.ny = clampNum(Math.round(s.oy + dy), 0, Math.max(0, vh() - gg.h));
      if (s.raf) return;
      s.raf = raf(function(){
        s.raf = 0;
        var cur = S.geo[s.mode] || geomFor(s.mode);
        cur.x = s.nx; cur.y = s.ny;
        applyGeometry(s.mode, cur);
      });
    }
    function up(){
      try{ if (head && head.releasePointerCapture && st.pid != null) head.releasePointerCapture(st.pid); }catch(e0){}
      try{ document.removeEventListener('pointermove', move, true); document.removeEventListener('pointerup', up, true); document.removeEventListener('pointercancel', up, true); }catch(e1){}
      var s = S.drag;
      S.drag = null;
      try{ m.classList.remove('bm-mc-dragging'); }catch(e2){}
      if (s && s.raf){ cancelRaf(s.raf); s.raf = 0; }
      if (s && s.moved){
        var gg = S.geo[s.mode] || geomFor(s.mode);
        gg.x = s.nx; gg.y = s.ny;
        applyGeometry(s.mode, gg);
        saveGeom(s.mode);
        pushEvent('sys', '拖动窗口位置：(' + gg.x + ', ' + gg.y + ') · ' + modeLabel(s.mode), { which: 'win_pos', x: gg.x, y: gg.y, mode: s.mode });
      }
    }
    document.addEventListener('pointermove', move, true);
    document.addEventListener('pointerup', up, true);
    document.addEventListener('pointercancel', up, true);
  }
  function startResize(e, dir){
    var m = $('bmMonConsoleModal');
    var win = m && m.querySelector('.bm-mc-win');
    if (!m || !win) return;
    dir = String(dir || 'se').toLowerCase();
    if (!/^(n|s|e|w|ne|nw|se|sw)$/.test(dir)) dir = 'se';
    var hd = e.target || e.currentTarget;
    try{ hd = (hd && hd.closest && hd.closest('[data-mc-rz]')) || $('bmMcResize'); }catch(eT){ hd = $('bmMcResize'); }
    var mode = S.mode;
    var g = S.geo[mode] || geomFor(mode);
    var st = { kind: 'resize', dir: dir, pid: e.pointerId, sx: e.clientX, sy: e.clientY, ow: g.w, oh: g.h, ox: g.x, oy: g.y, nw: g.w, nh: g.h, nx: g.x, ny: g.y, moved: false, mode: mode, raf: 0 };
    S.drag = st;
    closeMenu(false);
    try{ if (hd && hd.setPointerCapture && e.pointerId != null) hd.setPointerCapture(e.pointerId); }catch(e0){}
    try{ e.preventDefault(); e.stopPropagation(); }catch(e1){}
    try{ m.classList.add('bm-mc-resizing'); }catch(e2){}
    function move(ev){
      var s = S.drag;
      if (!s || s.kind !== 'resize') return;
      if (s.pid != null && ev.pointerId != null && ev.pointerId !== s.pid) return;
      var dx = ev.clientX - s.sx, dy = ev.clientY - s.sy;
      if (!s.moved && (Math.abs(dx) + Math.abs(dy) < 2)) return;
      s.moved = true;
      var W = vw(), H = vh();
      var d = s.dir;
      var w = s.ow, h = s.oh, x = s.ox, y = s.oy;
      if (d.indexOf('e') >= 0) w = s.ow + dx;
      if (d.indexOf('s') >= 0) h = s.oh + dy;
      if (d.indexOf('w') >= 0){ w = s.ow - dx; x = s.ox + dx; }
      if (d.indexOf('n') >= 0){ h = s.oh - dy; y = s.oy + dy; }
      w = clampNum(Math.round(w), minW(), maxW());
      h = clampNum(Math.round(h), minH(), maxH());
      if (d.indexOf('w') >= 0) x = clampNum(Math.round(s.ox + s.ow - w), 0, Math.max(0, W - w));
      else x = clampNum(Math.round(x), 0, Math.max(0, W - w));
      if (d.indexOf('n') >= 0) y = clampNum(Math.round(s.oy + s.oh - h), 0, Math.max(0, H - h));
      else y = clampNum(Math.round(y), 0, Math.max(0, H - h));
      s.nx = x; s.ny = y; s.nw = w; s.nh = h;
      if (s.raf) return;
      s.raf = raf(function(){
        s.raf = 0;
        applyGeometry(s.mode, { x: s.nx, y: s.ny, w: s.nw, h: s.nh });
      });
    }
    function up(){
      try{ if (hd && hd.releasePointerCapture && st.pid != null) hd.releasePointerCapture(st.pid); }catch(e0){}
      try{ document.removeEventListener('pointermove', move, true); document.removeEventListener('pointerup', up, true); document.removeEventListener('pointercancel', up, true); }catch(e1){}
      var s = S.drag;
      S.drag = null;
      try{ m.classList.remove('bm-mc-resizing'); }catch(e2){}
      if (s && s.raf){ cancelRaf(s.raf); s.raf = 0; }
      if (s && s.moved){
        var gg = { x: s.nx, y: s.ny, w: s.nw, h: s.nh };
        applyGeometry(s.mode, gg);
        saveGeom(s.mode);
        pushEvent('sys', '调整窗口大小：' + gg.w + ' × ' + gg.h + ' · ' + modeLabel(s.mode), { which: 'win_size', w: gg.w, h: gg.h, mode: s.mode, dir: s.dir });
      }
    }
    document.addEventListener('pointermove', move, true);
    document.addEventListener('pointerup', up, true);
    document.addEventListener('pointercancel', up, true);
  }

  /* ---------------- W54：⚙ 菜单「外观」区（情绪色映射 / 强度 / 文字反色风格 → __bmConsoleCore.look） ---------------- */
  function coreApi(){ try{ return window.__bmConsoleCore || null; }catch(e){ return null; } }
  function syncLookUi(){
    var menu = $('bmMcMenu'); if (!menu) return;
    var lk = { hue: 'theme', strength: 50, ink: 'auto' };
    try{ var c = coreApi(); if (c && typeof c.look === 'function'){ var x = c.look(); if (x) lk = x; } }catch(e0){}
    var i, on;
    var hs = menu.querySelectorAll ? menu.querySelectorAll('[data-mc-look-hue]') : [];
    for (i = 0; i < hs.length; i++){
      on = hs[i].getAttribute('data-mc-look-hue') === lk.hue;
      if (hs[i].classList) hs[i].classList.toggle('on', on);
      try{ hs[i].setAttribute('aria-pressed', on ? 'true' : 'false'); }catch(e1){}
    }
    var ks = menu.querySelectorAll ? menu.querySelectorAll('[data-mc-look-ink]') : [];
    for (i = 0; i < ks.length; i++){
      on = ks[i].getAttribute('data-mc-look-ink') === lk.ink;
      if (ks[i].classList) ks[i].classList.toggle('on', on);
      try{ ks[i].setAttribute('aria-pressed', on ? 'true' : 'false'); }catch(e2){}
    }
    var rng = $('bmMcLookStrength'), lb = $('bmMcLookStrengthLb');
    if (rng){
      if (String(rng.value) !== String(lk.strength)) rng.value = String(lk.strength);
      rng.disabled = (lk.hue === 'theme');
    }
    if (lb){
      var off = Math.round((Number(lk.strength) - 50) * 3.6);
      lb.textContent = lk.hue === 'shift' ? ('相移 ' + (off > 0 ? '+' : '') + off + '°') : (lk.hue === 'cover' ? ('封面色 ' + lk.strength + '%') : '强度');
    }
  }
  function applyLook(patch){
    try{ var c = coreApi(); if (c && typeof c.setLook === 'function') c.setLook(patch || {}); }catch(e0){}
    try{ syncLookUi(); }catch(e1){}
  }

  /* ---------------- 控制台升级：标题栏按钮 / ⚙ 菜单 / 8 向缩放手柄 / 独立窗按钮（窗口骨架由 console_core.js 构建） ---------------- */
  function ensureUpgraded(){
    var m = $('bmMonConsoleModal');
    if (!m) return false;
    var a = asst();
    try{ if (a && typeof a.inject === 'function') a.inject(); }catch(e0){}
    var hb = m.querySelector('.bm-mc-head-btns');
    if (hb){
      function mkBtn(id, text, title){
        var b = m.querySelector('#' + id);
        if (!b){
          b = document.createElement('button');
          b.type = 'button'; b.className = 'bm-mc-btn bm-mm-btnhead'; b.id = id;
          hb.appendChild(b);
        }
        b.textContent = text;
        b.title = title;
        b.setAttribute('aria-label', title);
        return b;
      }
      mkBtn('bmMcMiniBtn', '迷你', '切换迷你 / 标准（340×400 贴右下角）');
      var sb = mkBtn('bmMcSizeBtn', '放大', '放大到大窗（1180×780）');
      sb.setAttribute('aria-label', sb.title);
      var pb = mkBtn('bmMcPipBtn', '独立窗', '弹出置顶独立窗（不支持时回退浏览器弹窗）');
      pb.setAttribute('aria-pressed', 'false');
      var mb = mkBtn('bmMcMenuBtn', '⚙ 菜单', '菜单：模型 / 日志 / 形态 / 独立窗 / 语音 / 外观');
      mb.setAttribute('aria-haspopup', 'true'); mb.setAttribute('aria-expanded', 'false'); mb.setAttribute('aria-controls', 'bmMcMenu');
      var nb = mkBtn('bmMcMinBtn', '收起', '收起控制台（再点角落「控制台」展开）');
      /* 规范标题栏按钮顺序：迷你 → 大小 → 独立窗 → 菜单 → 收起 → (旧兼容按钮若存在) → × */
      var order = ['bmMcMiniBtn', 'bmMcSizeBtn', 'bmMcPipBtn', 'bmMcMenuBtn', 'bmMcMinBtn'];
      for (var oi = 0; oi < order.length; oi++){
        var ob = m.querySelector('#' + order[oi]);
        if (ob) hb.insertBefore(ob, hb.querySelector('#bmMcClose') || null);
      }
    }
    if (!m.querySelector('#bmMcMenu')){
      var head = m.querySelector('.bm-mc-head');
      if (head){
        var menu = document.createElement('div');
        menu.id = 'bmMcMenu'; menu.className = 'bm-mm'; menu.setAttribute('role', 'menu'); menu.setAttribute('aria-label', '控制台二级菜单');
        menu.innerHTML = '' +
          '<div class="bm-mm-h"><span>控制台菜单</span><span class="bm-mm-sub">操作记入日志</span></div>' +
          '<div class="bm-mm-lb">模型</div>' +
          '<div class="bm-mm-slot" data-mm-slot="bmAsstProv"></div>' +
          '<div class="bm-mm-slot" data-mm-slot="bmAsstAllow"></div>' +
          '<div class="bm-mm-grid">' +
            '<div class="bm-mm-slot" data-mm-slot="bmAsstRefreshProv"></div>' +
            '<div class="bm-mm-slot" data-mm-slot="bmAsstClear"></div>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcMenuRefreshLog" title="重新读取日志与事件">刷新日志</button>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcMenuToggleSize" title="切换窗口形态">切换形态</button>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcMenuPip" title="弹出置顶独立窗">弹出独立窗</button>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcMenuResetWin" title="恢复默认位置与大小">重置窗口</button>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcMenuVoice" title="语音输入开关">语音输入：开</button>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcMenuVoiceSend" title="识别完成后自动发送（关：只填入输入框，等你编辑或按 Enter 发送）">语音自动发送：开</button>' +
            '<button type="button" class="bm-mc-btn sm bm-mm-btn" id="bmMcVoiceMode" title="语音输入方式：自动（本地 ASR→浏览器语音识别→系统输入法提示）/ 仅本地 ASR / 仅浏览器语音识别 / 系统输入法提示">语音方式：自动</button>' +
            '<select class="bm-mm-sel" id="bmMcVoiceDev" title="麦克风设备（疑似虚拟设备会标注；选择存 localStorage bm_mon_voice_dev）" aria-label="麦克风设备" style="width:100%;font:inherit;font-size:12px;padding:3px 4px;border-radius:7px;background:rgba(255,255,255,.08);color:inherit;border:1px solid rgba(255,255,255,.18)"><option value="">系统默认麦克风</option></select>' +
          '</div>' +
          '<div class="bm-mm-lb">外观</div>' +
          '<div class="bm-mm-look" id="bmMcLook">' +
            '<div class="bm-mm-look-row"><span class="bm-mm-look-k">情绪色</span><div class="bm-mm-seg" role="group" aria-label="情绪色映射模式">' +
              '<button type="button" class="bm-mm-segb" data-mc-look-hue="theme" title="跟随当前主题 / 情绪色">跟随主题</button>' +
              '<button type="button" class="bm-mm-segb" data-mc-look-hue="cover" title="跟随封面主色（自动色调）">跟随封面</button>' +
              '<button type="button" class="bm-mm-segb" data-mc-look-hue="shift" title="自定义色相偏移">偏移</button>' +
            '</div></div>' +
            '<div class="bm-mm-look-row"><span class="bm-mm-look-k" id="bmMcLookStrengthLb">强度</span><input type="range" id="bmMcLookStrength" class="bm-mm-rng" min="0" max="100" step="1" value="50" aria-label="情绪色强度 / 色相偏移"></div>' +
            '<div class="bm-mm-look-row"><span class="bm-mm-look-k">文字</span><div class="bm-mm-seg" role="group" aria-label="文字反色风格">' +
              '<button type="button" class="bm-mm-segb" data-mc-look-ink="auto" title="亮色主题深字 / 深色主题浅字">自动反色</button>' +
              '<button type="button" class="bm-mm-segb" data-mc-look-ink="light" title="始终浅色文字">常亮</button>' +
              '<button type="button" class="bm-mm-segb" data-mc-look-ink="dark" title="始终深色文字">常暗</button>' +
            '</div></div>' +
          '</div>' +
          '<div class="bm-mm-tip">模型、允许接管与外观调整都会写入终端日志；外观设置本地保存。</div>';
        head.appendChild(menu);
      }
    }
    /* 把 W51 终端页里的 4 个控件迁进 ⚙ 菜单（事件仍由终端模块在 modal 上委托处理） */
    (function(){
      var menu2 = m.querySelector('#bmMcMenu');
      if (!menu2) return;
      var ids = ['bmAsstProv', 'bmAsstAllow', 'bmAsstRefreshProv', 'bmAsstClear'];
      for (var i = 0; i < ids.length; i++){
        var el = document.getElementById(ids[i]);
        var slot = menu2.querySelector('[data-mm-slot="' + ids[i] + '"]');
        if (el && slot && el.parentNode !== slot){ try{ slot.appendChild(el); }catch(e0){} }
      }
    })();
    try{ syncLookUi(); }catch(eLk0){}
    /* 8 向缩放手柄：右下 #bmMcResize（兼容 id）+ 四边 + 四角 */
    if (!m.querySelector('#bmMcResize')){
      var w0 = m.querySelector('.bm-mc-win');
      if (w0){
        var rz = document.createElement('div');
        rz.id = 'bmMcResize'; rz.className = 'bm-mc-rz bm-mc-rz-se'; rz.setAttribute('data-mc-rz', 'se');
        rz.title = '拖动调整窗口大小（最小 300×180，自动记忆位置与大小）'; rz.setAttribute('aria-hidden', 'true');
        w0.appendChild(rz);
      }
    }
    (function(){
      var w1 = m.querySelector('.bm-mc-win');
      if (!w1) return;
      var hz = [['bmMcResizeN', 'n', 'bm-mc-rz-n'], ['bmMcResizeS', 's', 'bm-mc-rz-s'], ['bmMcResizeE', 'e', 'bm-mc-rz-e'], ['bmMcResizeW', 'w', 'bm-mc-rz-w'], ['bmMcResizeNE', 'ne', 'bm-mc-rz-ne'], ['bmMcResizeNW', 'nw', 'bm-mc-rz-nw'], ['bmMcResizeSW', 'sw', 'bm-mc-rz-sw']];
      for (var i = 0; i < hz.length; i++){
        if (m.querySelector('#' + hz[i][0])) continue;
        var el = document.createElement('div');
        el.id = hz[i][0]; el.className = 'bm-mc-rz ' + hz[i][2]; el.setAttribute('data-mc-rz', hz[i][1]); el.setAttribute('aria-hidden', 'true');
        w1.appendChild(el);
      }
    })();
    bindModal(m);
    S.built = true;
    initVoiceUi();
    syncVoiceMenu();
    ensureInputWritable();
    applyMode(m);
    applyGeometry(S.mode);
    syncView();
    renderStream(true);
    autoGrowInput();
    try{ syncLookUi(); }catch(eLk1){}
    try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.attach === 'function') window.__bmConsoleHome.attach(); }catch(eHm0){}
    try{ if (window.__bmConsoleCore && typeof window.__bmConsoleCore.syncTheme === 'function') window.__bmConsoleCore.syncTheme(true); }catch(eT){}
    return true;
  }

  function bindModal(m){
    if (!m || m.__bmMwBound) return;
    m.__bmMwBound = true;
    m.addEventListener('click', onModalClick, true);
    m.addEventListener('input', onModalInput, true);
    m.addEventListener('pointerdown', onModalPointerDown, true);
    m.addEventListener('mousedown', onModalMouseDown, true);
    m.addEventListener('keydown', onModalKeyDownCapture, true);
    m.addEventListener('focusin', function(){ pinFromInside(); }, true);
    var win = m.querySelector('.bm-mc-win');
    if (win){
      win.addEventListener('pointerdown', onWinPointerDown);
      win.addEventListener('dblclick', onHeadDblClick);
    }
    try{
      if (window.MutationObserver){
        new MutationObserver(function(){ onModalClassChange(); }).observe(m, { attributes: true, attributeFilter: ['class'] });
        var inp = $('bmAsstInput');
        if (inp) new MutationObserver(function(){ ensureInputWritable(); }).observe(inp, { attributes: true, attributeFilter: ['disabled', 'readonly', 'tabindex'] });
      }
    }catch(e){}
  }
  function onModalClassChange(){
    var m = $('bmMonConsoleModal');
    if (!m) return;
    if (!isOpen()){
      S.pinned = false;
      cancelDrag();
      closeMenu(false);
      if (!isLive()) stopStreamPoll();
      syncCornerButtons();
      return;
    }
    syncCornerButtons();
  }

  /* ---------------- 视图 / 形态（mini 迷你悬浮 ↔ standard 标准 ↔ large 大窗；内容始终是唯一终端视图） ---------------- */
  function isOpen(){
    var m = $('bmMonConsoleModal');
    return !!(m && m.classList && m.classList.contains('bm-mc-open'));
  }
  function pipOpen(){
    try{ return !!(window.__bmConsoleCore && typeof window.__bmConsoleCore.isStandaloneOpen === 'function' && window.__bmConsoleCore.isStandaloneOpen()); }catch(e){ return false; }
  }
  function isLive(){ return isOpen() || pipOpen(); }
  function activePaneName(m){
    var p = m && m.querySelector('.bm-mc-pane.on');
    if (p) return String(p.getAttribute('data-mc-pane') || 'assistant');
    return 'assistant';
  }
  function syncView(){
    var m = $('bmMonConsoleModal');
    if (!m) return;
    try{ m.classList.add('bm-view-term'); }catch(e){}
    try{ m.setAttribute('data-bm-view', 'terminal'); }catch(e2){}
    try{ m.setAttribute('aria-label', '控制台'); }catch(e3){}
  }
  function activateAssistantTab(){
    var a = asst();
    if (a && typeof a.activateTab === 'function'){ try{ a.activateTab(); return; }catch(e){} }
    var p = $('bmAsstPane'); if (p) p.classList.add('on');
    syncView();
  }
  function applyMode(m){
    m = m || $('bmMonConsoleModal');
    if (!m) return;
    var mode = normalizeMode(S.mode) || 'mini';
    var isMini = (mode === 'mini'), isLarge = (mode === 'large');
    try{ m.setAttribute('data-bm-size', mode); }catch(e0){}
    try{ m.classList.toggle('bm-mc-mini', isMini); }catch(e1){}
    var tb = m.querySelector('.bm-mc-title b');
    if (tb) tb.textContent = '>_ 控制台';
    var ts = m.querySelector('.bm-mc-title span');
    if (ts) ts.textContent = isMini ? '迷你悬浮' : (isLarge ? '大窗' : '命令 / 日志 / 性能 / 任务');
    var mb = m.querySelector('#bmMcMiniBtn');
    if (mb){
      mb.textContent = isMini ? '展开' : '迷你';
      mb.title = isMini ? '展开为标准终端（560×460）' : '切换迷你悬浮（340×400 贴右下角）';
      mb.setAttribute('aria-label', mb.title);
      mb.classList.toggle('on', isMini);
      mb.setAttribute('aria-pressed', isMini ? 'true' : 'false');
    }
    var sb = m.querySelector('#bmMcSizeBtn');
    if (sb){
      sb.textContent = isLarge ? '标准' : '放大';
      sb.title = isLarge ? '切回标准尺寸（560×460）' : '放大到大窗（1180×780）';
      sb.setAttribute('aria-label', sb.title);
    }
    var nb = m.querySelector('#bmMcMinBtn');
    if (nb){
      nb.textContent = '收起';
      nb.title = '收起控制台（再点角落「控制台」展开）';
      nb.setAttribute('aria-label', nb.title);
    }
    var menuBtn = m.querySelector('#bmMcMenuBtn');
    if (menuBtn) menuBtn.textContent = isMini ? '⚙' : '⚙ 菜单';
    try{ if (window.__bmConsoleCore && typeof window.__bmConsoleCore.refreshPipButton === 'function') window.__bmConsoleCore.refreshPipButton(); }catch(e2){}
    try{ if (window.__bmConsoleCore && typeof window.__bmConsoleCore.syncTheme === 'function') window.__bmConsoleCore.syncTheme(true); }catch(e3){}
    if (S.built) renderStream(false);
    try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.onMode === 'function') window.__bmConsoleHome.onMode(); }catch(eHm2){}
    syncCornerButtons();
  }
  function setMode(mode, opts){
    mode = normalizeMode(mode) || 'mini';
    if (!isOpen()){ openConsole({ mode: mode, pin: true }); return; }
    var prev = normalizeMode(S.mode) || 'mini';
    if (prev === mode){ applyGeometry(mode); return; }
    if (prev !== 'mini') S.prevMode = prev;
    S.mode = mode;
    safeSet(LS_MODE, mode);
    var m = $('bmMonConsoleModal');
    applyMode(m);
    var g = applyGeometry(mode);
    if (!opts || opts.log !== false){
      pushEvent('sys', '切换窗口形态：' + modeLabel(prev) + ' → ' + modeLabel(mode) + '（' + (g ? (g.w + '×' + g.h) : '—') + '）', { which: 'win_mode', from: prev, to: mode });
    }
    renderStream(true);
  }
  function cycleSize(){
    var cur = normalizeMode(S.mode) || 'mini';
    if (cur === 'mini') setMode('standard');
    else if (cur === 'standard') setMode('large');
    else setMode('standard');
  }
  function toggleMini(){
    var cur = normalizeMode(S.mode) || 'mini';
    if (cur === 'mini'){
      var back = normalizeMode(S.prevMode) || 'standard';
      if (back === 'mini') back = 'standard';
      setMode(back);
    } else {
      S.prevMode = cur;
      setMode('mini');
    }
  }

  /* ---------------- 打开 / 关闭（单窗口；默认终端视图；不关其它面板） ---------------- */
  function openConsole(opts){
    opts = opts || {};
    var m = $('bmMonConsoleModal');
    if (!m){
      try{ if (window.__bmConsoleCore && typeof window.__bmConsoleCore.ensureModal === 'function') m = window.__bmConsoleCore.ensureModal(); }catch(eM){}
    }
    if (!m) return;
    try{
      var sp = $('sysSetPop');
      if (sp && !sp.classList.contains('hidden')){
        m._setWasOpen = true;
        sp.classList.add('hidden');
      }
    }catch(e2){}
    try{ if (!m.classList.contains('bm-mc-open')) m.classList.add('bm-mc-open'); }catch(e3){ try{ m.classList.add('bm-mc-open'); }catch(e4){} }
    var mode = normalizeMode(opts.mode) || rememberedMode() || 'mini';
    if (mode !== 'mini') S.prevMode = mode;
    S.mode = mode;
    S.pinned = (opts.pin !== false);
    ensureUpgraded();
    applyMode(m);
    var g = applyGeometry(mode);
    activateAssistantTab();
    syncView();
    syncCornerButtons();
    trackMsgTs();
    loadLogs(false); loadAudit(false); loadUiEvents(false);
    startStreamPoll();
    renderStream(true);
    if (opts.focus !== false && S.pinned) focusInputOnce();
    try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.syncOpen === 'function') window.__bmConsoleHome.syncOpen(); }catch(eHm3){}
    if (S.pinned && opts.log !== false){
      pushEvent('sys', '打开控制台：' + modeLabel(mode) + '（' + (g ? (g.w + '×' + g.h) : '—') + '）' + (opts.via ? (' · ' + opts.via) : ''), { which: 'win_open', mode: mode });
    }
  }
  function closeConsole(opts){
    opts = opts || {};
    var wasOpen = isOpen();
    var m0 = $('bmMonConsoleModal');
    var mode0 = normalizeMode(S.mode) || 'mini';
    closeMenu(false);
    cancelDrag();
    if (wasOpen && opts.log !== false){
      pushEvent('sys', '收起 / 关闭控制台（' + modeLabel(mode0) + '）' + (opts.via ? (' · ' + opts.via) : ''), { which: 'win_close', mode: mode0 });
    }
    try{ if (m0 && m0.classList && m0.classList.contains('bm-mc-open')) m0.classList.remove('bm-mc-open'); }catch(e2){}
    try{
      if (m0 && m0._setWasOpen){
        var sp = $('sysSetPop');
        if (sp) sp.classList.remove('hidden');
        m0._setWasOpen = false;
      }
    }catch(e4){}
    try{
      var ae = document.activeElement;
      if (ae && m0 && m0.contains(ae) && typeof ae.blur === 'function') ae.blur();
    }catch(e3){}
    if (!isLive()) stopStreamPoll();
    try{ if (window.__bmConsoleHome && typeof window.__bmConsoleHome.syncOpen === 'function') window.__bmConsoleHome.syncOpen(); }catch(eHm4){}
    S.pinned = false;
    syncCornerButtons();
  }

  /* ---------------- 角落开关 / 兜底 FAB（点击 = 展开/收起同一个终端控制台窗口） ---------------- */
  function overlayScene(){
    try{
      var fs = $('fxStage'); if (fs && fs.classList.contains('on')) return true;
      var mv = $('mvWin'); if (mv && mv.classList.contains('uk-active')) return true;
    }catch(e){}
    return false;
  }
  function pillUsable(){
    var t = $('bmConsoleToggle');
    if (!t) return false;
    try{
      if (t.closest && t.closest('.bm16-more-panel')) return false;
      var r = t.getBoundingClientRect();
      if (!(r && r.width > 2 && r.height > 2)) return false;
      var cs = window.getComputedStyle ? window.getComputedStyle(t) : null;
      if (cs && (cs.display === 'none' || cs.visibility === 'hidden')) return false;
      return true;
    }catch(e){ return false; }
  }
  function syncCornerButtons(){
    var t = $('bmConsoleToggle'), f = $('bmConsoleFab');
    var open = isOpen();
    if (t){
      t.classList.toggle('on', open);
      t.setAttribute('aria-expanded', open ? 'true' : 'false');
      t.setAttribute('aria-controls', 'bmMonConsoleModal');
      t.title = open ? '收起控制台（再点一下或按 Esc 收起）' : '控制台：点击展开 / 收起（终端：命令 + 操作/事件日志；配色跟随主题）';
      try{ t.setAttribute('aria-label', open ? '收起控制台' : '打开控制台'); }catch(e0){}
    }
    if (f){
      var ov = overlayScene();
      var show = (!pillUsable() || ov);
      f.classList.toggle('show', show);
      f.classList.toggle('on', open);
      f.setAttribute('aria-expanded', open ? 'true' : 'false');
      f.title = open ? '收起控制台' : '控制台（点击展开 / 收起：终端 + 操作/事件日志）';
      try{ f.style.bottom = (ov ? 92 : 106) + 'px'; }catch(e){}
    }
  }
  function bindToggle(b){
    if (!b || b.__bmMwBound) return;
    b.__bmMwBound = true;
    b.addEventListener('click', function(e){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
      var via = b.id === 'bmConsoleFab' ? '角落悬浮按钮' : '角落控制台按钮';
      if (isOpen()){ closeConsole({ via: via }); return; }
      openConsole({ mode: rememberedMode() || 'mini', pin: true, focus: true, via: via });
    }, true);
  }
  function ensureCornerButtons(){
    try{
      if (!$('bmConsoleToggle')){
        var pr = document.querySelector('.playerbar .pb-right');
        if (pr){
          var b = document.createElement('button');
          b.type = 'button'; b.id = 'bmConsoleToggle'; b.className = 'pb-ct-btn';
          b.setAttribute('data-bm16-id', 'bmConsoleToggle');
          b.setAttribute('data-bm16-role', 'console');
          b.setAttribute('aria-expanded', 'false');
          b.setAttribute('aria-controls', 'bmMonConsoleModal');
          b.title = '控制台：点击展开 / 收起（终端：命令 + 操作/事件日志；配色跟随主题）';
          b.setAttribute('aria-label', '打开控制台');
          b.innerHTML = CT_ICON + '<span class="bm-ct-txt">控制台</span>';
          pr.appendChild(b);
        }
      }
    }catch(e){}
    try{
      if (!$('bmConsoleFab')){
        var f = document.createElement('button');
        f.type = 'button'; f.id = 'bmConsoleFab';
        f.title = '控制台（点击展开 / 收起：终端 + 操作/事件日志）';
        f.setAttribute('aria-label', '打开控制台');
        f.setAttribute('aria-expanded', 'false');
        f.setAttribute('aria-controls', 'bmMonConsoleModal');
        f.innerHTML = CT_ICON;
        (document.body || document.documentElement).appendChild(f);
      }
    }catch(e2){}
    bindToggle($('bmConsoleToggle'));
    bindToggle($('bmConsoleFab'));
    syncCornerButtons();
  }
  function pinFromInside(){
    if (!isOpen()) return;
    if (!S.pinned){ S.pinned = true; syncCornerButtons(); }
  }

  /* ---------------- ⚙ 二级菜单 ---------------- */
  function toggleMenu(force){
    var menu = $('bmMcMenu'), btn = $('bmMcMenuBtn');
    if (!menu) return;
    var want = (force === undefined) ? !S.menuOpen : !!force;
    S.menuOpen = want;
    try{ menu.classList.toggle('open', want); }catch(e){}
    if (btn){ btn.classList.toggle('on', want); btn.setAttribute('aria-expanded', want ? 'true' : 'false'); }
    if (want) ensureInputWritable();
  }
  function closeMenu(silent){ if (S.menuOpen) toggleMenu(false); }

  /* ---------------- 控制台内事件 ---------------- */
  function onModalClick(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('#bmMcMenuBtn')){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e1){}
      toggleMenu();
      return;
    }
    if (t.closest('#bmMcMenu')){
      /* 菜单内：终端模块控件（#bmAsstProv/#bmAsstAllow/#bmAsstRefreshProv/#bmAsstClear）由终端模块处理并记日志；这里只处理本模块项 */
      if (t.closest('#bmMcMenuRefreshLog')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e2){}
        refreshRecords(true);
        refreshRecords(true);
        pushEvent('sys', '刷新日志：重新读取运行记录 / 助手审计 / 行为事件', { which: 'refresh_logs' });
        toast('正在刷新…');
        try{ syncPip(); }catch(eR){}
        return;
      }
      if (t.closest('#bmMcMenuToggleSize')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e3){}
        cycleSize();
        return;
      }
      if (t.closest('#bmMcMenuPip')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e6a){}
        closeMenu(false);
        try{ if (window.__bmConsoleCore && typeof window.__bmConsoleCore.toggleStandalone === 'function') window.__bmConsoleCore.toggleStandalone(); }catch(e6b){}
        return;
      }
      if (t.closest('#bmMcMenuResetWin')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e4){}
        var g = resetGeometry();
        pushEvent('sys', '重置窗口位置与大小（' + modeLabel(S.mode) + ' → ' + (g ? (g.x + ',' + g.y + ' · ' + g.w + '×' + g.h) : '默认') + '）', { which: 'win_reset', mode: S.mode });
        toast('已重置窗口');
      }
      if (t.closest('#bmMcMenuVoice')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e5){}
        setVoiceEnabled(!S.voiceOn, true);
        return;
      }
      if (t.closest('#bmMcMenuVoiceSend')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e5s){}
        setVoiceAutoSend(!S.voiceAutoSend, true);
        return;
      }
      if (t.closest('#bmMcVoiceMode')){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e5m){}
        cycleVoiceMode(1);
        return;
      }
      var _lh = t.closest('[data-mc-look-hue]');
      if (_lh){ try{ e.preventDefault(); e.stopPropagation(); }catch(e5a){} applyLook({ hue: _lh.getAttribute('data-mc-look-hue') }); return; }
      var _li = t.closest('[data-mc-look-ink]');
      if (_li){ try{ e.preventDefault(); e.stopPropagation(); }catch(e5b){} applyLook({ ink: _li.getAttribute('data-mc-look-ink') }); return; }
      return;
    }
    if (t.closest('#bmMcMiniBtn')){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e6){}
      toggleMini();
      return;
    }
    if (t.closest('#bmMcSizeBtn')){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e6c){}
      cycleSize();
      return;
    }
    if (t.closest('#bmMcPipBtn')){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e6d){}
      try{ if (window.__bmConsoleCore && typeof window.__bmConsoleCore.toggleStandalone === 'function') window.__bmConsoleCore.toggleStandalone(); }catch(e6e){}
      return;
    }
    if (t.closest('#bmMcMinBtn')){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e7){}
      closeConsole({ via: '收起' });
      return;
    }
    if (t.closest('#bmMcClose')){
      /* × 由 console_core.js 在捕获阶段统一关闭（调用本模块 close({via:'×'}) 记日志），这里不再重复处理 */
      return;
    }
    if (t.closest('#bmRecRefresh')){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e8){}
      refreshRecords(true);
      pushEvent('sys', '刷新日志（终端筛选条）', { which: 'refresh_logs' });
      toast('正在刷新…');
      return;
    }
    var fb = t.closest('[data-rec-cat]');
    if (fb){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e9){}
      S.cat = fb.getAttribute('data-rec-cat') || 'all';
      renderStream(false);
      return;
    }
    if (t.closest('#bmAsstVoice')){ try{ e.stopPropagation(); }catch(e10){} onVoice(); return; }
    var cp = t.closest('[data-rec-copy]');
    if (cp){ copyText(cp.getAttribute('data-rec-copy')); return; }
  }
  function onModalInput(e){
    var t = e.target;
    if (!t) return;
    if (t.id === 'bmAsstInput'){ try{ autoGrowInput(); }catch(e0){} try{ if (window.__bmConsoleHome && window.__bmConsoleHome.syncInput) window.__bmConsoleHome.syncInput(); }catch(e0b){} return; }
    if (t.id === 'bmMcLookStrength'){ applyLook({ strength: Number(t.value) }); return; }
    if (t.id !== 'bmRecSearch') return;
    var v = String(t.value || '');
    if (S.kwDebounce) clearTimeout(S.kwDebounce);
    S.kwDebounce = setTimeout(function(){
      S.kwDebounce = null;
      S.kw = v.trim();
      renderStream(false);
    }, 160);
  }
  function onModalPointerDown(e){
    var t = e.target;
    if (!t || !t.closest) return;
    try{
      if (t.closest('#bmAsstInput')){ ensureInputWritable(); return; }
      if (t.closest('.bm-asst-composer') && !t.closest('button, select, input, textarea, a')){
        if (e.preventDefault) e.preventDefault();
        focusInputNow();
        return;
      }
    }catch(e0){}
  }
  function onModalMouseDown(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest('.bm-asst-composer')) return;
    if (t === $('bmAsstInput') || t.closest('button, select, input, textarea, a')) return;
    try{ e.preventDefault(); }catch(e0){}
    focusInputNow();
  }
  function onModalKeyDownCapture(e){
    var t = e.target;
    if (!t || t.id !== 'bmAsstInput') return;
    var k = e.key;
    if (k === 'Escape' || k === 'Enter' || k === 'Tab') return;
    /* 输入框聚焦时：除 Esc/Enter/Tab 外的按键不再冒泡到应用级快捷键（空格播放/方向键快进/n-p-s-m 等），但保留默认输入行为 */
    try{ e.stopPropagation(); }catch(e0){}
  }
  function bindDocEsc(){
    /* 注册在 window 捕获阶段（早于旧监控窗口的 Esc 关闭）：菜单打开时 Esc 先关菜单，再按才关窗口 */
    window.addEventListener('keydown', function(e){
      if (e.key !== 'Escape' && e.key !== 'Esc' && e.keyCode !== 27) return;
      if (!isOpen()) return;
      var m = $('bmMonConsoleModal');
      var ae = document.activeElement;
      var inside = !!(ae && m && m.contains(ae));
      if (S.menuOpen && inside){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
        if (e.stopImmediatePropagation) { try{ e.stopImmediatePropagation(); }catch(e00){} }
        closeMenu(false);
        return;
      }
      if (!inside) return;
      try{ e.preventDefault(); e.stopPropagation(); }catch(e1){}
      if (e.stopImmediatePropagation) { try{ e.stopImmediatePropagation(); }catch(e11){} }
      closeConsole({ via: 'Esc' });
    }, true);
  }
  function bindDocMenuOutside(){
    document.addEventListener('pointerdown', function(e){
      if (!S.menuOpen) return;
      var t = e.target;
      if (!t || !t.closest) return;
      try{
        if (t.closest('#bmMcMenu') || t.closest('#bmMcMenuBtn')) return;
      }catch(e0){ return; }
      closeMenu(true);
    }, true);
  }

  /* ---------------- 特效 / 外观 / 歌词版式变更 → FX 事件 ---------------- */
  function fxVal(el){
    if (!el) return '';
    try{
      if (el.type === 'checkbox') return el.checked ? '开' : '关';
      var v = el.value;
      if (v == null) return '';
      v = String(v);
      if (v.length > 40) v = v.slice(0, 40) + '…';
      return v;
    }catch(e){ return ''; }
  }
  function fxKeyOf(el){
    if (!el) return '';
    var id = String(el.id || '');
    if (id) return id;
    try{
      var attrs = ['data-w18-f', 'data-w18-hf', 'data-bm-mt', 'data-mt-key', 'data-pa', 'data-wp', 'data-lrng', 'data-key', 'data-w14-act', 'data-w24-key'];
      for (var i = 0; i < attrs.length; i++){ var v = el.getAttribute(attrs[i]); if (v) return attrs[i].replace(/^data-/, '') + ':' + v; }
    }catch(e){}
    return String(el.name || (el.getAttribute && el.getAttribute('aria-label')) || el.tagName || '控件');
  }
  function fxLabel(el){
    var key = fxKeyOf(el);
    if (FX_NAME[key]) return FX_NAME[key];
    var id = String((el && el.id) || '');
    if (id && FX_NAME[id]) return FX_NAME[id];
    return key;
  }
  function rememberFxPrev(e){
    var el = e && e.target;
    if (!el || !el.closest) return;
    try{
      if (el.closest('#bmMonConsoleModal')) return;
      if (!el.closest(SET_ROOT)) return;
      if (el.__bmFxPrev == null) el.__bmFxPrev = fxVal(el);
    }catch(e0){}
  }
  function logSetting(el, verb){
    try{
      var lab = fxLabel(el), val = fxVal(el), key = fxKeyOf(el);
      var from = (el.__bmFxPrev != null) ? String(el.__bmFxPrev) : (fxLast[key] != null ? String(fxLast[key]) : '');
      fxLast[key] = val;
      el.__bmFxPrev = val;
      if (from === val && from !== '') return;
      var kindTxt = (el.type === 'checkbox') ? '开关' : ((el.type === 'range') ? '参数' : '设置');
      var txt = '特效/外观' + kindTxt + '：' + lab + ' ' + (from !== '' ? (from + ' → ' + val) : ('→ ' + val));
      pushEvent('fx', txt, { which: key, from: from, to: val });
    }catch(e1){}
  }
  function onSettingChange(e){
    var el = e && e.target;
    if (!el || !el.closest) return;
    try{
      if (el.closest('#bmMonConsoleModal')) return;
      if (!el.closest(SET_ROOT)) return;
      if (e.type === 'input'){
        if (el.type !== 'range') return;
        var key = fxKeyOf(el);
        if (fxTimers[key]) clearTimeout(fxTimers[key]);
        fxTimers[key] = setTimeout(function(){ fxTimers[key] = null; logSetting(el, '拖动'); }, 380);
        return;
      }
      logSetting(el, '调整');
    }catch(e0){}
  }
  function onDocFxClick(e){
    var t = e && e.target;
    if (!t || !t.closest) return;
    var el = null;
    try{ el = t.closest(FX_CLICK_SEL); }catch(e0){ el = null; }
    if (!el) return;
    try{
      if (el.closest('#bmMonConsoleModal')) return;
      if (el.tagName === 'SELECT' || el.tagName === 'INPUT' || el.tagName === 'TEXTAREA') return;
      var inRoot = !!el.closest(SET_ROOT);
      var direct = (el.id === 'btnCoverStage' || el.id === 'btnFxStageOpen' || el.id === 'btnLyric' || el.id === 'btnLyricHide' || t.closest('#fxStage') || t.closest('#stage'));
      if (!inRoot && !direct) return;
      var act = el.getAttribute('data-w14-act') || el.getAttribute('data-w18-f') || el.getAttribute('data-w18-hf') || el.getAttribute('data-bm22-content') || el.getAttribute('data-w24-skin-mode') || el.getAttribute('data-w24-ghost') || el.getAttribute('data-w24-colorsrc') || el.getAttribute('data-c9-show') || el.getAttribute('data-bm22-act') || '';
      var lab = String(el.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30) || el.id || act;
      pushEvent('fx', '特效/外观操作：' + lab + (act ? ('（' + act + '）') : ''), { which: String(el.id || act || lab), act: String(act) });
    }catch(e1){}
  }
  function wrapLocalStorage(){
    try{
      if (window.__bmMonWorkLsWrapped) return;
      var proto = window.Storage && window.Storage.prototype;
      if (!proto || typeof proto.setItem !== 'function') return;
      var origSet = proto.setItem, origGet = proto.getItem;
      proto.setItem = function(k, v){
        var key = String(k || '');
        var track = false, ov = '';
        try{
          if (this === window.localStorage && LS_FX_RE.test(key) && key.indexOf('bm_mon_console') !== 0 && key.indexOf('bm_assistant') !== 0 && key.indexOf('bm_console') !== 0 && key.indexOf('bm_console_hist') !== 0){
            track = true;
            var raw = origGet ? origGet.call(this, key) : null;
            ov = (raw == null) ? '' : String(raw);
          }
        }catch(e0){ track = false; }
        var r = origSet.apply(this, arguments);
        try{
          if (track){
            var nv = String(v == null ? '' : v);
            var now = Date.now();
            var c = lsLast[key];
            if (ov !== nv && (!c || (now - c.t) > 400 || c.v !== nv)){
              lsLast[key] = { v: nv, t: now };
              var a = ov.length > 48 ? (ov.slice(0, 48) + '…') : ov;
              var b = nv.length > 48 ? (nv.slice(0, 48) + '…') : nv;
              pushEvent('fx', '外观设置保存：' + (FX_NAME[key] || key) + ' ' + (ov !== '' ? (a + ' → ' + b) : ('→ ' + b)), { which: key, from: a, to: b });
            }
          }
        }catch(e1){}
        return r;
      };
      window.__bmMonWorkLsWrapped = true;
    }catch(e2){}
  }

  /* ---------------- 旧入口兼容（所有入口指向同一个控制台窗口；入口创建/改道在 console_core.js） ---------------- */
  function wrapEntries(){
    if (entriesWrapped) return;
    entriesWrapped = true;
    try{
      if (typeof window.__bmOpenMonitorConsole !== 'function'){
        window.__bmOpenMonitorConsole = function(opts){ try{ openConsole((opts && typeof opts === 'object') ? opts : {}); }catch(e){} };
      }
      if (typeof window.__bmCloseMonitorConsole !== 'function'){
        window.__bmCloseMonitorConsole = function(){ try{ closeConsole({ log: false }); }catch(e){} };
      }
    }catch(e1){}
  }
  function bindEntryRedirect(){ /* 由 console_core.js 统一接管入口点击（含 #bmMonConsoleEntrySet/#bmMonConsoleEntryUni/[data-w14-act=monConsole] 等） */ }

  /* ---------------- 独立窗快照 / 同步（独立窗 DOM 由 console_core.js 挂载；这里只供数据与动作） ---------------- */
  function pipSnapshot(){
    var m = $('bmMonConsoleModal');
    var log = $('bmAsstLog');
    var counts = S.counts || countEntries(S.records || []);
    var provMain = $('bmAsstProv');
    var allowEl = $('bmAsstAllow');
    var sendB = $('bmAsstSend'), stopB = $('bmAsstStop');
    return {
      logHtml: log ? String(log.innerHTML || '') : '',
      counts: counts,
      cat: S.cat || 'all',
      kw: S.kw || '',
      countText: ($('bmRecCount') ? String($('bmRecCount').textContent || '') : ''),
      statusText: ($('bmAsstStatus') ? String($('bmAsstStatus').textContent || '') : '就绪'),
      ctxText: ($('bmAsstCtx') ? String($('bmAsstCtx').textContent || '') : ''),
      noteText: ($('bmAsstProvNote') ? String($('bmAsstProvNote').textContent || '') : ''),
      noteCls: ($('bmAsstProvNote') ? String($('bmAsstProvNote').className || '') : ''),
      provHtml: provMain ? String(provMain.innerHTML || '') : '',
      provValue: provMain ? String(provMain.value || '') : '',
      allowOn: !!(allowEl && allowEl.classList && allowEl.classList.contains('on')),
      voiceOn: !!S.voiceOn,
      busy: !!(sendB && sendB.disabled) || !!(stopB && stopB.disabled === false),
      termLines: S.termRendered || 0,
      mode: S.mode
    };
  }
  function syncPip(){
    if (!pipOpen()) return;
    try{
      if (window.__bmConsoleCore && typeof window.__bmConsoleCore.updateStandalone === 'function') window.__bmConsoleCore.updateStandalone(pipSnapshot());
    }catch(e){}
  }
  function pipSend(text){
    var a = asst();
    if (a && typeof a.sendText === 'function'){ try{ return !!a.sendText(text); }catch(e){} }
    if (a && typeof a.send === 'function'){ try{ a.send(String(text || '')); return true; }catch(e2){} }
    return false;
  }
  function pipStop(){
    var a = asst();
    if (a && typeof a.stop === 'function'){ try{ a.stop(); }catch(e){} }
  }
  function pipSetFilter(cat){
    S.cat = String(cat || 'all');
    try{ renderStream(false); }catch(e){}
    try{ syncPip(); }catch(e2){}
  }
  function pipSetKeyword(kw){
    S.kw = String(kw == null ? '' : kw);
    var sInp = $('bmRecSearch');
    if (sInp && String(sInp.value || '') !== S.kw){ try{ sInp.value = S.kw; }catch(e0){} }
    try{ renderStream(false); }catch(e){}
    try{ syncPip(); }catch(e2){}
  }
  function pipRefresh(){
    try{ refreshRecords(true); }catch(e){}
    try{ pushEvent('sys', '刷新日志（独立窗）', { which: 'refresh_logs' }); }catch(e2){}
    try{ syncPip(); }catch(e3){}
  }
  function onThemePalette(p){
    try{ syncPip(); }catch(e){}
  }
  function watchScenes(){
    try{
      if (window.MutationObserver){
        var fs = $('fxStage');
        if (fs) new MutationObserver(syncCornerButtons).observe(fs, { attributes: true, attributeFilter: ['class'] });
        var mv = $('mvWin');
        if (mv) new MutationObserver(syncCornerButtons).observe(mv, { attributes: true, attributeFilter: ['class'] });
        if (document.body) new MutationObserver(syncCornerButtons).observe(document.body, { attributes: true, attributeFilter: ['class'] });
        var pr = document.querySelector('.playerbar .pb-right');
        if (pr) new MutationObserver(function(){ syncCornerButtons(); }).observe(pr, { childList: true });
      }
    }catch(e){}
    try{
      window.addEventListener('resize', function(){
        syncCornerButtons();
        if (isOpen()){ try{ applyGeometry(S.mode); }catch(e0){} }
      }, { passive: true });
    }catch(e2){}
    try{ document.addEventListener('click', function(){ setTimeout(syncCornerButtons, 130); }, true); }catch(e3){}
    setTimeout(syncCornerButtons, 600);
    setTimeout(syncCornerButtons, 1800);
  }
  function onAsstRender(){
    try{
      trackMsgTs();
      renderStream(true);
    }catch(e){}
  }

  /* ---------------- 启动 ---------------- */
  function start(){
    S.voiceOn = (String(safeGet(LS_VOICE, '1') || '1') !== '0');
    S.voiceMode = (function(){ var _vm = String(safeGet(LS_VOICE_MODE, 'auto') || 'auto'); return VOICE_MODES[_vm] ? _vm : 'auto'; })();
    S.voiceAutoSend = (String(safeGet(LS_VOICE_SEND, '1') || '1') !== '0');
    S.voiceDev = String(safeGet(LS_VOICE_DEV, '') || '');
    try{ voiceDevRefresh(true); }catch(eVD0){}
    S.mode = rememberedMode() || 'mini';
    if (S.mode !== 'mini') S.prevMode = S.mode;
    loadSavedGeom();
    loadEventsLS();
    ensureCornerButtons();
    wrapEntries();
    bindEntryRedirect();
    bindDocEsc();
    bindDocMenuOutside();
    watchScenes();
    wrapLocalStorage();
    try{
      document.addEventListener('change', onSettingChange, true);
      document.addEventListener('input', onSettingChange, true);
      document.addEventListener('click', onDocFxClick, true);
      document.addEventListener('pointerdown', rememberFxPrev, true);
      document.addEventListener('focusin', rememberFxPrev, true);
      document.addEventListener('keydown', rememberFxPrev, true);
    }catch(eL){}
    window.__bmMonWorkOnMsgs = function(){ try{ onAsstRender(); }catch(e){} };
    window.__bmMonWorkAfterRender = function(){ try{ ensureInputWritable(); autoGrowInput(); }catch(e){} };
    window.__bmMonWorkSyncView = function(){ try{ syncView(); }catch(e){} };
    window.__bmMonWorkRenderStream = function(force){ try{ renderStream(force !== false); }catch(e){} };
    try{
      if (window.MutationObserver && document.body){
        new MutationObserver(function(){
          var m = $('bmMonConsoleModal');
          if (m && !S.built) { try{ ensureUpgraded(); }catch(eU){} }
        }).observe(document.body, { childList: true });
      }
    }catch(e0){}
    try{
      document.addEventListener('click', function(){
        setTimeout(function(){ ensureCornerButtons(); wrapEntries(); }, 90);
      }, true);
    }catch(e1){}
    setTimeout(function(){ ensureCornerButtons(); wrapEntries(); }, 800);
    setTimeout(function(){ ensureCornerButtons(); wrapEntries(); }, 2400);
    if ($('bmMonConsoleModal')){ try{ ensureUpgraded(); }catch(e2){} }
  }

  /* ---------------- 对外可测 API ---------------- */
  window.__bmMonWorkLog = function(kind, text, meta){ return pushEvent(kind, text, meta); };
  window.__bmConsoleLog = function(kind, text, meta){ return pushEvent(kind, text, meta); };
  window.__bmMonWork = {
    version: VER,
    terminal: true,
    open: function(opts){ try{ openConsole(opts || {}); }catch(e){} },
    close: function(opts){ try{ closeConsole((opts && typeof opts === 'object') ? opts : { log: false }); }catch(e){} },
    toggle: function(){ if (isOpen()) closeConsole(); else openConsole({ mode: rememberedMode() || 'mini', pin: true }); },
    setMode: function(m, o){ try{ setMode(m, o); }catch(e){} },
    cycleSize: function(){ try{ cycleSize(); }catch(e){} },
    toggleMini: function(){ try{ toggleMini(); }catch(e){} },
    openStandalone: function(){ try{ if (window.__bmConsoleCore) window.__bmConsoleCore.openStandalone(); }catch(e){} },
    closeStandalone: function(){ try{ if (window.__bmConsoleCore) window.__bmConsoleCore.closeStandalone('API'); }catch(e){} },
    isOpen: function(){ try{ return isOpen(); }catch(e){ return false; } },
    log: pushEvent,
    events: function(){ return S.events.slice(); },
    geometry: function(){
      var g = S.geo[S.mode] || null;
      return { mode: S.mode, geo: g ? { x: g.x, y: g.y, w: g.w, h: g.h } : null, savedPos: S.savedPos || {}, savedSize: S.savedSize || {}, modes: MODES.slice(), minW: MIN_W, minH: MIN_H };
    },
    defaultGeom: defaultGeom,
    geomFor: geomFor,
    resetGeometry: function(){ try{ return resetGeometry(); }catch(e){ return null; } },
    setMenu: function(on){ try{ toggleMenu(on === undefined ? undefined : !!on); }catch(e){} },
    menuOpen: function(){ return !!S.menuOpen; },
    setRecordFilter: function(c){ S.cat = String(c || 'all'); try{ renderStream(false); }catch(e){} try{ syncPip(); }catch(e2){} },
    setRecordKeyword: function(k){ S.kw = String(k == null ? '' : k); var sInp = $('bmRecSearch'); if (sInp && String(sInp.value || '') !== S.kw){ try{ sInp.value = S.kw; }catch(e0){} } try{ renderStream(false); }catch(e){} try{ syncPip(); }catch(e2){} },
    refresh: function(){ try{ refreshRecords(true); }catch(e){} },
    renderStream: function(force){ try{ renderStream(force !== false); }catch(e){} },
    syncView: function(){ try{ syncView(); }catch(e){} },
    pipSnapshot: pipSnapshot,
    syncPip: function(){ try{ syncPip(); }catch(e){} },
    pipSend: pipSend,
    pipStop: pipStop,
    pipSetFilter: pipSetFilter,
    pipSetKeyword: pipSetKeyword,
    pipRefresh: pipRefresh,
    toast: toast,
    onThemePalette: onThemePalette,
    buildEntriesFrom: buildEntriesFrom,
    filterEntries: filterEntries,
    countEntries: countEntries,
    state: function(){
      var m = $('bmMonConsoleModal'), f = $('bmConsoleFab'), t = $('bmConsoleToggle');
      var a = asst();
      var ens = null;
      try{ if (a && typeof a.ensureState === 'function') ens = a.ensureState(); }catch(e){}
      var g = S.geo[S.mode] || null;
      var logEl = $('bmAsstLog');
      var lines = logEl ? logEl.querySelectorAll('.bm-tl') : [];
      var tail = lines.length ? String(lines[lines.length - 1].textContent || '') : '';
      var bubbles = m ? m.querySelectorAll('#bmAsstPane [class*="bubble"]').length : 0;
      var chatCards = m ? m.querySelectorAll('#bmAsstPane [class*="chat-card"]').length : 0;
      var rzs = m ? m.querySelectorAll('[data-mc-rz]') : [];
      var coreSt = null;
      try{ coreSt = window.__bmConsoleCore ? window.__bmConsoleCore.state() : null; }catch(eC){}
      return {
        version: VER, terminal: true,
        open: isOpen(), mode: S.mode, size: S.mode, mini: S.mode === 'mini', pinned: !!S.pinned,
        modalIsSmall: S.mode === 'mini',
        modalIsLarge: S.mode === 'large',
        dataSize: m ? String(m.getAttribute('data-bm-size') || '') : '',
        view: activePaneName(m),
        termView: !!(m && m.classList.contains('bm-view-term')),
        activePane: activePaneName(m),
        recordsTab: false,
        recordsPane: false,
        tabsCount: m ? m.querySelectorAll('[role="tab"], [role=tab]').length : 0,
        legacyTabs: m ? m.querySelectorAll('table, .bm-mc-foot, [role="tab"], [role=tab]').length : 0,
        assistantTab: false,
        assistantPane: !!$('bmAsstPane'),
        cat: S.cat, kw: S.kw, records: (S.records || []).length,
        termLines: lines.length, termTail: tail.slice(0, 300),
        termText: logEl ? String(logEl.textContent || '').slice(-6000) : '',
        bubbles: bubbles + chatCards,
        logCount: (S.logItems || []).length, auditCount: (S.auditItems || []).length,
        events: (S.events || []).length,
        evLast: S.events.length ? S.events[S.events.length - 1] : null,
        menuOpen: !!S.menuOpen,
        menu: !!$('bmMcMenu'),
        menuItems: { prov: !!$('bmAsstProv'), allow: !!$('bmAsstAllow'), refreshProv: !!$('bmAsstRefreshProv'), clear: !!$('bmAsstClear'), refreshLog: !!$('bmMcMenuRefreshLog'), resetWin: !!$('bmMcMenuResetWin'), toggleSize: !!$('bmMcMenuToggleSize'), pip: !!$('bmMcMenuPip'), voice: !!$('bmMcMenuVoice') },
        look: (function(){ try{ var c = window.__bmConsoleCore; return (c && typeof c.look === 'function') ? c.look() : null; }catch(eLk){ return null; } })(),
        home: (function(){ try{ return (window.__bmConsoleHome && typeof window.__bmConsoleHome.state === 'function') ? window.__bmConsoleHome.state() : null; }catch(eHm){ return null; } })(),
        menuBtn: !!$('bmMcMenuBtn'), minBtn: !!$('bmMcMinBtn'), sizeBtn: !!$('bmMcSizeBtn'), miniBtn: !!$('bmMcMiniBtn'), pipBtn: !!$('bmMcPipBtn'), resize: !!$('bmMcResize'), resizeHandles: rzs.length,
        geo: g ? { x: g.x, y: g.y, w: g.w, h: g.h } : null,
        savedPos: S.savedPos || {}, savedSize: S.savedSize || {},
        standalone: coreSt ? coreSt.standalone : { open: pipOpen(), kind: '', supported: false },
        palette: coreSt ? coreSt.palette : {},
        palKey: coreSt ? coreSt.palKey : '',
        msgs: (a && typeof a.msgs === 'function') ? a.msgs().length : 0,
        ensure: ens,
        voice: { supported: !!voiceApi(), on: !!S.voiceOn, disabled: !!($('bmAsstVoice') && $('bmAsstVoice').disabled), listening: !!S.voice.listening,
          engine: S.voice.engine || '', phase: S.voice.phase || 'idle', mode: voiceMode(), autoSend: !!S.voiceAutoSend,
          processing: !!V.processing, localReady: !!(S.voiceCaps && S.voiceCaps.ready), capsAt: S.voiceCapsAt || 0 },
        smLogOpen: false,
        toggle: !!t, fab: !!f, fabShown: !!(f && f.classList.contains('show')),
        toggleText: t ? String(t.textContent || '') : ''
      };
    }
  };

  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
    else setTimeout(start, 0);
  }catch(e0){ try{ start(); }catch(e1){} }
})();
