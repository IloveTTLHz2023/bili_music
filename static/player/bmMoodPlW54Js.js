
/* ============================================================================
   W54 情绪歌单可见化（自包含 IIFE，幂等 window.__bmMoodPlaylist；不重写播放器逻辑）
   - create_mood_playlist 返回 ok（无论 apply 是否成功/是否允许接管）→ 立即弹出歌单卡片 #bmMoodPlPanel：
     歌单名 / N 首 / 来源（本地 L · B站搜索 B）/ 汇总摘要 / 每首歌名·来源·UP·时长·入选理由 /
     按钮：▶ 播放全部（替换队列）、＋ 追加队列、💾 保存到歌单库（显示已保存/未保存状态）、队列、关闭；
     同时往控制台终端流打一行 [SYS] 歌单已生成 + 顶部轻提示；
   - 在线 BV（未入库）播放：先 __bmMain.registerOnlineTracks(tracks) 注册进 byKey，再 __bmMain.replaceQueuePlay(keys, null, start)；
   - apply 成功（apply=true / MCP / play_playlist）→ __bmUiBridgeJs.doPlaylistApply 回调 onApplied：状态「已应用 · 正在播放」+ 自动打开歌单面板与底栏「列表 → 当前队列」并提示；
   - 保存到歌单库：POST /api/mood/playlist/save（写 local_playlists.json），失败回退既有 createLocalPlaylist；保存后刷新本地歌单列表；
   - 持久化：localStorage bm_mood_playlists_v54（最近 8 个）；左下角「🎵 歌单」入口 #bmMoodPlEntry 可随时再打开 / 回看 / 播放；
   - 只调既有公开 API：__bmMain.replaceQueuePlay / registerOnlineTracks / __bmQueueDrawer / __bmMonWorkLog / createLocalPlaylist / openPlMgr / loadLocalPlaylists。 */
(function(){
  'use strict';
  if (window.__bmMoodPlaylist && window.__bmMoodPlaylist.version) return;
  var VER = 'w54-mood-playlist-ui-1.0.0';
  var LS_KEY = 'bm_mood_playlists_v54';
  var MAX_KEEP = 8;
  var TOOLS = { create_mood_playlist: 1, play_playlist: 1 };
  var S = { list: [], curId: '', open: false, booted: false, built: false, toastT: 0 };
  var els = {};

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return { '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' }[c];
    });
  }
  function clip(s, n){ s = String(s == null ? '' : s); return s.length > n ? (s.slice(0, n) + '…') : s; }
  function makeId(){ return 'mp_' + Date.now().toString(36) + '_' + Math.random().toString(36).slice(2, 6); }
  function pad2(x){ return (Number(x) < 10 ? '0' : '') + Number(x); }
  function fmtClock(ts){
    ts = Number(ts) || 0;
    if (!ts) return '';
    var d = new Date(ts);
    return pad2(d.getHours()) + ':' + pad2(d.getMinutes());
  }
  function fmtDur(sec){
    sec = Number(sec || 0);
    if (!isFinite(sec) || sec <= 0) return '';
    var m = Math.floor(sec / 60), s = Math.floor(sec % 60);
    return m + ':' + (s < 10 ? '0' : '') + s;
  }
  function logEvent(text, meta){
    try{ if (typeof window.__bmMonWorkLog === 'function') window.__bmMonWorkLog('sys', String(text || ''), meta || null); }catch(e){}
  }

  /* ---------------- 数据结构归一 ---------------- */
  function normItems(raw, max){
    var out = [];
    raw = Array.isArray(raw) ? raw : [];
    for (var i = 0; i < raw.length && out.length < (max || 30); i++){
      var x = raw[i] || {};
      var k = String(x.key || x.bvid || '').trim();
      if (!k) continue;
      var src = (x.source === 'bili' || x.online === true) ? 'bili' : 'local';
      out.push({
        key: k.slice(0, 80), title: String(x.title || k).slice(0, 140), upper: String(x.upper || '').slice(0, 60),
        dur: String(x.duration_text || fmtDur(x.duration) || '').slice(0, 16), duration: Number(x.duration || 0) || 0,
        aid: Number(x.aid || 0) || 0, cover: String(x.cover || '').slice(0, 500), src: src,
        reason: String(x.reason || '').slice(0, 150), played: !!x.played, ai: !!(x.is_ai_cover || x.ai),
        query: String(x.query || '').slice(0, 30), play: Number(x.play || 0) || 0
      });
    }
    return out;
  }
  function keysOf(items){
    var ks = [];
    for (var i = 0; i < items.length; i++){ if (items[i] && items[i].key && ks.indexOf(items[i].key) < 0) ks.push(items[i].key); }
    return ks.slice(0, 50);
  }
  function tracksOf(items){
    var out = [];
    for (var i = 0; i < items.length && out.length < 50; i++){
      var x = items[i] || {};
      if (!x.key) continue;
      out.push({ key: String(x.key), bvid: String(x.key), aid: Number(x.aid || 0) || 0, title: String(x.title || x.key).slice(0, 200), cover: String(x.cover || '').slice(0, 500), upper: String(x.upper || '').slice(0, 100), duration: Number(x.duration || 0) || 0 });
    }
    return out;
  }
  function buildRecord(r, args){
    args = (args && typeof args === 'object') ? args : {};
    r = (r && typeof r === 'object') ? r : {};
    var it = (r.interpreted && typeof r.interpreted === 'object') ? r.interpreted : {};
    var items = normItems(r.playlist, 30);
    var keys = keysOf(items);
    var tracks = tracksOf(items);
    var count = (typeof r.count === 'number') ? r.count : items.length;
    var requested = (r.requested != null) ? Number(r.requested) : (it.limit != null ? Number(it.limit) : null);
    var ar = (r.apply_result && typeof r.apply_result === 'object') ? r.apply_result : null;
    var arres = (ar && ar.result && typeof ar.result === 'object') ? ar.result : {};
    var applied = (r.applied === true) || !!(ar && ar.ok === true);
    var applyReq = (args.apply === true) || (args.replace_queue === true) || !!(ar && (ar.ok || ar.error));
    var status = count > 0 ? (applied ? 'applied' : (applyReq ? 'denied' : 'generated')) : 'empty';
    var nm = String(r.name || r.title || ('情绪歌单·' + (it.mood || it.artist || '猜你喜欢'))).slice(0, 44);
    var sv = (r.saved && typeof r.saved === 'object') ? r.saved : {};
    var lp = (r.library_playlist && typeof r.library_playlist === 'object') ? r.library_playlist : {};
    var bs = (r.bili_search && typeof r.bili_search === 'object') ? r.bili_search : null;
    var ts = (r.taste && typeof r.taste === 'object') ? r.taste : null;
    var rec = {
      id: makeId(), ts: Date.now(), name: nm,
      mood: String(it.mood || '').slice(0, 30), artist: String(it.artist || '').slice(0, 30), source: String(it.source_text || '').slice(0, 200),
      count: count, requested: requested, summary: String(r.summary_text || '').slice(0, 260),
      notes: Array.isArray(r.notes) ? r.notes.slice(0, 8).map(function(x){ return String(x).slice(0, 260); }) : [],
      items: items, tracks: tracks, keys: keys, status: status, apply_requested: applyReq,
      applied_count: applied ? (Number(arres.applied || (ar && ar.applied_count)) || keys.length) : 0,
      curKey: String(arres.curKey || (ar && ar.curKey) || (applied ? (keys[0] || '') : '')),
      title: String(arres.title || (ar && ar.title) || (applied && items[0] ? items[0].title : '')),
      executed: !!(ar && ar.executed === true),
      saved: !!(sv.ok === true || lp.saved === true), saved_id: String(sv.id || lp.id || ''), saved_via: (sv.ok === true ? 'create_mood_playlist' : ''), saving: false,
      sources: (r.sources && typeof r.sources === 'object') ? { local: Number(r.sources.local || 0) || 0, bili: Number(r.sources.bili || 0) || 0 } : null,
      bili: bs ? { ok: !!bs.ok, queries: Array.isArray(bs.queries) ? bs.queries.slice(0, 4).map(String) : [], fetched: Number(bs.fetched || 0) || 0, used: Number(bs.used || 0) || 0, errors: Array.isArray(bs.errors) ? bs.errors.slice(0, 2).map(String) : [] } : null,
      taste: ts ? { available: !!ts.available, headline: String(ts.headline || '').slice(0, 160) } : null,
      provisional: false, toasted: false, appended: false, append_count: 0
    };
    if (count > 0 && !rec.items.length) rec.status = 'empty';
    return rec;
  }
  function sanitizeRecord(r){
    if (!r || typeof r !== 'object') return null;
    var items = normItems(r.items, 30);
    var keys = Array.isArray(r.keys) ? r.keys.filter(Boolean).map(String).slice(0, 50) : keysOf(items);
    var tracks = tracksOf(items);
    var count = Number(r.count || items.length) || 0;
    var status = String(r.status || (count > 0 ? 'generated' : 'empty'));
    if (status !== 'empty' && !items.length) status = 'empty';
    var bs = (r.bili && typeof r.bili === 'object') ? r.bili : null;
    var ts = (r.taste && typeof r.taste === 'object') ? r.taste : null;
    return {
      id: String(r.id || makeId()), ts: Number(r.ts) || Date.now(), name: String(r.name || '情绪歌单').slice(0, 44),
      mood: String(r.mood || '').slice(0, 30), artist: String(r.artist || '').slice(0, 30), source: String(r.source || '').slice(0, 200),
      count: count, requested: (r.requested == null ? null : Number(r.requested)), summary: String(r.summary || '').slice(0, 260),
      notes: Array.isArray(r.notes) ? r.notes.slice(0, 8).map(function(x){ return String(x).slice(0, 260); }) : [],
      items: items, tracks: tracks, keys: keys, status: status, apply_requested: !!r.apply_requested,
      applied_count: Number(r.applied_count || 0) || 0, curKey: String(r.curKey || ''), title: String(r.title || ''),
      executed: !!r.executed, saved: !!r.saved, saved_id: String(r.saved_id || ''), saved_via: String(r.saved_via || ''), saving: false,
      sources: (r.sources && typeof r.sources === 'object') ? { local: Number(r.sources.local || 0) || 0, bili: Number(r.sources.bili || 0) || 0 } : null,
      bili: bs ? { ok: !!bs.ok, queries: Array.isArray(bs.queries) ? bs.queries.slice(0, 4).map(String) : [], fetched: Number(bs.fetched || 0) || 0, used: Number(bs.used || 0) || 0, errors: Array.isArray(bs.errors) ? bs.errors.slice(0, 2).map(String) : [] } : null,
      taste: ts ? { available: !!ts.available, headline: String(ts.headline || '').slice(0, 160) } : null,
      provisional: false, toasted: true, appended: !!r.appended, append_count: Number(r.append_count || 0) || 0
    };
  }
  function loadLS(){
    S.list = []; S.curId = '';
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (!raw) return;
      var j = JSON.parse(raw);
      var arr = (j && Array.isArray(j.items)) ? j.items : [];
      for (var i = 0; i < arr.length && S.list.length < MAX_KEEP; i++){
        var rec = sanitizeRecord(arr[i]);
        if (rec) S.list.push(rec);
      }
      S.curId = (S.list[0] && S.list[0].id) || '';
    }catch(e){ S.list = []; S.curId = ''; }
  }
  function saveLS(){
    try{
      var out = [];
      for (var i = 0; i < S.list.length && i < MAX_KEEP; i++){
        var r = S.list[i] || {};
        out.push({ id: r.id, ts: r.ts, name: r.name, mood: r.mood, artist: r.artist, source: clip(r.source || '', 200),
          count: r.count, requested: r.requested, summary: clip(r.summary || '', 260), notes: (r.notes || []).slice(0, 8),
          items: (r.items || []).slice(0, 30), keys: (r.keys || []).slice(0, 50), status: r.status,
          apply_requested: !!r.apply_requested, applied_count: r.applied_count || 0, curKey: r.curKey || '', title: r.title || '',
          executed: !!r.executed, saved: !!r.saved, saved_id: r.saved_id || '', saved_via: r.saved_via || '',
          sources: r.sources || null, bili: r.bili || null, taste: r.taste || null, appended: !!r.appended, append_count: r.append_count || 0 });
      }
      localStorage.setItem(LS_KEY, JSON.stringify({ v: 54, at: Date.now(), items: out }));
    }catch(e){}
  }

  /* ---------------- DOM ---------------- */
  function panelHtml(){
    return '<div class="bm-mpl-head">' +
        '<div class="bm-mpl-title"><span class="bm-mpl-eic">🎵</span><b>情绪歌单</b><span class="bm-mpl-sub" id="bmMoodPlSub">生成即显示 · 可回看</span></div>' +
        '<div class="bm-mpl-headr">' +
          '<select id="bmMoodPlSel" class="bm-mpl-sel" title="切换最近生成的情绪歌单" aria-label="历史情绪歌单"></select>' +
          '<button type="button" class="bm-mpl-x" id="bmMoodPlClose" data-mpl-act="close" title="关闭歌单卡片" aria-label="关闭歌单卡片">×</button>' +
        '</div>' +
      '</div>' +
      '<div class="bm-mpl-body" id="bmMoodPlBody">' +
        '<div class="bm-mpl-titlerow"><b class="bm-mpl-name" id="bmMoodPlName">—</b><span class="bm-mpl-badges" id="bmMoodPlBadges"></span></div>' +
        '<div class="bm-mpl-summary" id="bmMoodPlSummary"></div>' +
        '<div class="bm-mpl-hint" id="bmMoodPlHint"></div>' +
        '<div class="bm-mpl-actions" id="bmMoodPlActions">' +
          '<button type="button" class="bm-mpl-btn pri" id="bmMoodPlPlayAll" data-mpl-act="playall" title="用这份歌单替换当前播放队列并从第 1 首开始播放（未入库的在线 BV 会先注册再播放）">▶ 播放全部（替换队列）</button>' +
          '<button type="button" class="bm-mpl-btn" id="bmMoodPlAppend" data-mpl-act="append" title="把这份歌单追加到当前队列末尾（不打断正在播放）">＋ 追加队列</button>' +
          '<button type="button" class="bm-mpl-btn save" id="bmMoodPlSave" data-mpl-act="save" title="保存到本地歌单库（底栏「列表 → 本地歌单」可回看）">💾 保存到歌单库</button>' +
          '<button type="button" class="bm-mpl-btn" id="bmMoodPlQueue" data-mpl-act="queue" title="打开播放器底栏「列表」面板查看当前队列">队列</button>' +
          '<button type="button" class="bm-mpl-btn ghost" id="bmMoodPlCloseBtn" data-mpl-act="close" title="关闭歌单卡片（左下「🎵 歌单」入口还在）">关闭</button>' +
        '</div>' +
        '<ol class="bm-mpl-list" id="bmMoodPlList"></ol>' +
        '<div class="bm-mpl-notes" id="bmMoodPlNotes"></div>' +
      '</div>';
  }
  function ensureDom(){
    if (S.built && els.panel && els.entry) return true;
    var root = document.body || document.documentElement;
    if (!root) return false;
    var entry = $('bmMoodPlEntry');
    if (!entry){
      entry = document.createElement('button');
      entry.type = 'button'; entry.id = 'bmMoodPlEntry'; entry.className = 'bm-mpl-entry';
      entry.setAttribute('aria-controls', 'bmMoodPlPanel');
      entry.innerHTML = '<span class="bm-mpl-eic">🎵</span><span>歌单</span><b id="bmMoodPlEntryN">0</b>';
      entry.addEventListener('click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
        togglePanel();
      }, true);
      root.appendChild(entry);
    }
    var panel = $('bmMoodPlPanel');
    if (!panel){
      panel = document.createElement('div');
      panel.id = 'bmMoodPlPanel'; panel.className = 'bm-mpl-panel';
      panel.setAttribute('role', 'dialog'); panel.setAttribute('aria-label', '情绪歌单');
      panel.innerHTML = panelHtml();
      panel.addEventListener('click', onPanelClick, false);
      panel.addEventListener('change', function(e){
        var t = e.target;
        if (t && t.id === 'bmMoodPlSel'){ setCur(String(t.value || '')); }
      }, false);
      root.appendChild(panel);
    }
    var toastEl = $('bmMoodPlToast');
    if (!toastEl){
      toastEl = document.createElement('div');
      toastEl.id = 'bmMoodPlToast'; toastEl.className = 'bm-mpl-toast';
      toastEl.setAttribute('role', 'status'); toastEl.setAttribute('aria-live', 'polite');
      root.appendChild(toastEl);
    }
    els = { entry: entry, entryN: $('bmMoodPlEntryN'), panel: panel, sel: $('bmMoodPlSel'), sub: $('bmMoodPlSub'), body: $('bmMoodPlBody'),
      name: $('bmMoodPlName'), badges: $('bmMoodPlBadges'), summary: $('bmMoodPlSummary'), hint: $('bmMoodPlHint'),
      actions: $('bmMoodPlActions'), playAll: $('bmMoodPlPlayAll'), append: $('bmMoodPlAppend'), saveBtn: $('bmMoodPlSave'),
      queueBtn: $('bmMoodPlQueue'), list: $('bmMoodPlList'), notes: $('bmMoodPlNotes'), toast: toastEl };
    S.built = !!(els.panel && els.entry);
    return S.built;
  }
  function cur(){
    if (!S.list.length) return null;
    for (var i = 0; i < S.list.length; i++){ if (S.list[i].id === S.curId) return S.list[i]; }
    S.curId = S.list[0].id;
    return S.list[0];
  }
  function countsOf(rec){
    var nL = 0, nB = 0, i;
    if (rec && rec.sources){ nL = Number(rec.sources.local || 0) || 0; nB = Number(rec.sources.bili || 0) || 0; }
    else if (rec && rec.items){ for (i = 0; i < rec.items.length; i++){ if (rec.items[i] && rec.items[i].src === 'bili') nB++; else nL++; } }
    return { local: nL, bili: nB };
  }
  function badgeHtml(rec){
    var h = '';
    if (rec.status === 'empty'){
      h += '<span class="bm-mpl-badge err">未找到匹配曲目</span>';
      return h;
    }
    var c = countsOf(rec);
    h += '<span class="bm-mpl-badge ok">' + esc(rec.count) + ' 首</span>';
    if (rec.requested != null && Number(rec.requested) !== Number(rec.count)) h += '<span class="bm-mpl-badge warn">请求最多 ' + esc(rec.requested) + ' 首</span>';
    if (c.bili > 0) h += '<span class="bm-mpl-badge src-bili">本地 ' + esc(c.local) + ' · B站搜索 ' + esc(c.bili) + '</span>';
    else if (c.local > 0) h += '<span class="bm-mpl-badge">本地 ' + esc(c.local) + ' 首</span>';
    if (rec.saved) h += '<span class="bm-mpl-badge ok">已存本地歌单库</span>';
    else h += '<span class="bm-mpl-badge">未保存</span>';
    if (rec.status === 'applied') h += '<span class="bm-mpl-badge ok">' + (rec.executed ? '已应用 · 正在播放' : '已应用 · 正在应用…') + '</span>';
    else if (rec.status === 'denied') h += '<span class="bm-mpl-badge warn">未应用</span>';
    else h += '<span class="bm-mpl-badge">已生成 · 未应用</span>';
    if (rec.appended) h += '<span class="bm-mpl-badge ok">已追加队列' + (rec.append_count ? (' +' + esc(rec.append_count)) : '') + '</span>';
    return h;
  }
  function render(){
    if (!ensureDom()) return;
    var rec = cur();
    var sel = els.sel;
    if (sel){
      var opts = '';
      for (var i = 0; i < S.list.length; i++){
        var r = S.list[i];
        opts += '<option value="' + esc(r.id) + '">' + esc(clip(r.name, 22) + ' · ' + (r.status === 'empty' ? '未匹配' : (r.count + ' 首')) + (r.saved ? ' · 已保存' : '') + ' · ' + fmtClock(r.ts)) + '</option>';
      }
      sel.innerHTML = opts;
      try{ sel.value = S.curId; }catch(e0){}
      sel.style.display = S.list.length > 1 ? '' : 'none';
    }
    if (els.sub) els.sub.textContent = S.list.length > 1 ? ('最近 ' + S.list.length + ' 个 · 可切换') : '生成即显示 · 可回看';
    if (!rec){
      if (els.name) els.name.textContent = '暂无情绪歌单';
      if (els.badges) els.badges.innerHTML = '';
      if (els.summary) els.summary.textContent = '在控制台输入「你喜欢什么歌给我来个20首」之类的话，AI 生成歌单后会立刻显示在这里。';
      if (els.hint){ els.hint.textContent = ''; els.hint.className = 'bm-mpl-hint'; }
      if (els.actions) els.actions.style.display = 'none';
      if (els.list){ els.list.innerHTML = ''; els.list.style.display = 'none'; }
      if (els.notes) els.notes.innerHTML = '';
      updateEntry();
      return;
    }
    var empty = (rec.status === 'empty') || !rec.items || !rec.items.length;
    var cc = countsOf(rec);
    if (els.name) els.name.textContent = rec.name || '情绪歌单';
    if (els.badges) els.badges.innerHTML = badgeHtml(rec);
    if (els.summary){
      els.summary.textContent = rec.summary || (empty ? ('未找到匹配曲目（请求最多 ' + (rec.requested == null ? '—' : rec.requested) + ' 首）')
        : ('命中 ' + rec.count + ' 首（本地 ' + cc.local + ' · B站搜索 ' + cc.bili + '）' + (rec.requested != null ? ('（请求最多 ' + rec.requested + ' 首）') : '')));
    }
    var hint = '', hcls = '';
    if (empty){
      hcls = 'warn';
      hint = '未找到匹配的曲目（请求最多 ' + (rec.requested == null ? '—' : rec.requested) + ' 首）' +
        (rec.notes && rec.notes[0] ? ('：' + rec.notes[0]) : '') + '。可换更宽的条件（如去掉「没听过的」/「AI 翻唱」）或点「队列」查看当前队列。';
    } else if (rec.status === 'applied'){
      hcls = 'ok';
      hint = (rec.executed ? ('已替换播放队列并从第 ' + ((Number(rec.start || 0) || 0) + 1) + ' 首开始播放') : '歌单已提交应用（替换队列并播放首曲）') +
        (rec.title ? ('：正在播放《' + rec.title + '》') : '') + ' · 可点底栏「列表」查看当前队列。';
    } else if (rec.appended){
      hcls = 'ok';
      hint = '已追加 ' + (rec.append_count || 0) + ' 首到当前队列末尾（不打断当前播放）' +
        (rec.status === 'denied' ? '；未开启「允许 AI 执行操作」故未自动替换队列，也可点「播放全部（替换队列）」。' : ' — 也可点「播放全部（替换队列）」。');
    } else if (rec.status === 'denied'){
      hcls = 'warn';
      hint = '未开启「允许 AI 执行操作」：歌单已生成但未应用到播放队列 — 点「播放全部（替换队列）」由你直接生效（不经过 AI）。';
    } else {
      hint = '歌单已生成（本地 ' + cc.local + ' 首 · B站搜索 ' + cc.bili + ' 首' + (rec.requested != null && Number(rec.requested) !== Number(rec.count) ? ('，请求最多 ' + rec.requested + ' 首') : '') + '）— 点「播放全部（替换队列）」「追加队列」或「保存到歌单库」。';
    }
    if (els.hint){ els.hint.textContent = hint; els.hint.className = 'bm-mpl-hint' + (hcls ? (' ' + hcls) : ''); }
    if (els.actions) els.actions.style.display = '';
    if (els.playAll){
      els.playAll.disabled = empty;
      els.playAll.textContent = rec.status === 'denied' ? '⚡ 应用并播放（替换队列）' : '▶ 播放全部（替换队列）';
      els.playAll.title = rec.status === 'denied' ? '未开启「允许 AI 接管操作」：点击后由你直接替换播放队列并播放（不经过 AI）' : '用这份歌单替换当前播放队列并从第 1 首开始播放';
    }
    if (els.append) els.append.disabled = empty;
    if (els.saveBtn){
      els.saveBtn.disabled = empty || !!rec.saved || !!rec.saving;
      els.saveBtn.textContent = rec.saving ? '保存中…' : (rec.saved ? '✓ 已保存到歌单库' : '💾 保存到歌单库');
      els.saveBtn.title = rec.saved ? ('已保存到本地歌单库' + (rec.saved_id ? ('（' + rec.saved_id + '）') : '') + ' · 底栏「列表 → 本地歌单」可回看') : '保存到本地歌单库（底栏「列表 → 本地歌单」可回看）';
      els.saveBtn.className = 'bm-mpl-btn save' + (rec.saved ? ' saved' : '');
    }
    var lh = '';
    if (!empty){
      for (var j = 0; j < rec.items.length; j++){
        var it = rec.items[j] || {};
        var playing = (rec.status === 'applied' && rec.curKey && String(it.key) === String(rec.curKey));
        var meta = '';
        if (it.upper) meta += 'UP ' + esc(it.upper) + ' · ';
        meta += '<span class="bm-mpl-key">' + esc(it.key) + '</span>';
        if (it.play >= 10000) meta += ' · ' + esc((it.play / 10000).toFixed(1)) + ' 万播放';
        if (it.query) meta += ' · 搜索「' + esc(it.query) + '」';
        lh += '<li class="bm-mpl-row' + (playing ? ' cur' : '') + '" data-mpl-i="' + j + '" title="点击从这首开始播放（替换队列）">' +
            '<span class="bm-mpl-idx">' + (playing ? '▶' : (j + 1)) + '</span>' +
            '<div class="bm-mpl-main">' +
              '<div class="bm-mpl-t"><span class="bm-mpl-song">' + esc(it.title || it.key) + '</span>' +
                (playing ? '<span class="bm-mpl-now">正在播放</span>' : '') +
                (it.src === 'bili' ? '<span class="bm-mpl-tag src-bili">B站搜索</span>' : '<span class="bm-mpl-tag src-local">本地</span>') +
                (it.ai ? '<span class="bm-mpl-tag ai">AI翻唱</span>' : '') +
                (it.played ? '<span class="bm-mpl-tag">听过</span>' : '<span class="bm-mpl-tag new">没听过</span>') +
                '<span class="bm-mpl-dur">' + esc(it.dur || '') + '</span></div>' +
              '<div class="bm-mpl-meta">' + meta + '</div>' +
              (it.reason ? ('<div class="bm-mpl-rsn">入选理由：' + esc(it.reason) + '</div>') : '') +
            '</div>' +
          '</li>';
      }
    }
    if (els.list){ els.list.innerHTML = lh; els.list.style.display = lh ? '' : 'none'; }
    var nh = '';
    if (rec.notes && rec.notes.length){
      nh += '<div class="bm-mpl-notesh">说明 / 口径</div>';
      for (var k = 0; k < rec.notes.length; k++) nh += '<div class="bm-mpl-note">· ' + esc(rec.notes[k]) + '</div>';
    }
    if (els.notes) els.notes.innerHTML = nh;
    if (els.body){ try{ els.body.scrollTop = 0; }catch(e1){} }
    updateEntry();
  }
  function updateEntry(){
    if (!S.built || !els.entry) return;
    var has = S.list.length > 0;
    els.entry.classList.toggle('show', has);
    els.entry.classList.toggle('on', !!S.open);
    if (els.panel) els.panel.classList.toggle('on', !!S.open);
    if (els.entryN) els.entryN.textContent = String(S.list.length);
    var latest = S.list[0];
    els.entry.title = has ? ('最近：' + latest.name + ' · ' + (latest.status === 'empty' ? '未匹配' : (latest.count + ' 首')) + (latest.saved ? ' · 已存歌单库' : '') + '（点击打开 / 收起情绪歌单卡片）') : '情绪歌单';
    els.entry.setAttribute('aria-expanded', S.open ? 'true' : 'false');
  }
  function toast(msg, cls){
    if (!ensureDom()) return;
    var el = els.toast;
    if (!el) return;
    el.textContent = String(msg || '');
    el.className = 'bm-mpl-toast show' + (cls ? (' ' + cls) : '');
    if (S.toastT) clearTimeout(S.toastT);
    S.toastT = setTimeout(function(){ try{ el.className = 'bm-mpl-toast'; }catch(e){} }, 3600);
  }

  /* ---------------- 打开 / 关闭 / 切换 ---------------- */
  function openPanel(id){
    ensureDom();
    if (id) S.curId = String(id);
    if (!S.curId && S.list.length) S.curId = S.list[0].id;
    S.open = true;
    render();
    return true;
  }
  function closePanel(){ S.open = false; updateEntry(); return true; }
  function togglePanel(){ if (S.open) closePanel(); else openPanel(); return S.open; }
  function setCur(id){ if (!id) return; S.curId = String(id); render(); }

  /* ---------------- 队列 / 本地歌单面板 ---------------- */
  function openQueueDrawer(){
    try{
      if (window.__bmQueueDrawer && typeof window.__bmQueueDrawer.open === 'function'){
        window.__bmQueueDrawer.open();
        return !!(window.__bmQueueDrawer.isOpen ? window.__bmQueueDrawer.isOpen() : true);
      }
    }catch(e){}
    try{ if (typeof openPlMgr === 'function'){ openPlMgr('queue'); return true; } }catch(e1){}
    try{ var b = document.getElementById('btnPlMgr'); if (b){ b.click(); return true; } }catch(e2){}
    return false;
  }
  function reloadLocalPlaylists(){
    try{
      if (typeof loadLocalPlaylists === 'function'){
        var p = loadLocalPlaylists(true);
        if (p && typeof p.then === 'function'){
          p.then(function(){ try{ if (typeof syncPlmBadges === 'function') syncPlmBadges(); if (typeof renderPlmLocal === 'function' && typeof plmOpen !== 'undefined' && plmOpen) renderPlmLocal(); }catch(e1){} });
        }
      }
    }catch(e){}
  }
  function openLocalPlaylistPanel(id){
    try{
      if (typeof openPlMgr === 'function'){ openPlMgr('local'); }
      else { var b = document.getElementById('btnPlMgr'); if (b) b.click(); }
      if (id){ try{ if (typeof plmSelId !== 'undefined') plmSelId = String(id); }catch(e0){} }
      reloadLocalPlaylists();
      try{ if (typeof renderPlMgr === 'function') renderPlMgr(); }catch(e1){}
      return true;
    }catch(e){ return false; }
  }

  /* ---------------- 播放 / 追加 / 保存（用户点击触发；只调既有公开 API） ---------------- */
  function playRecord(rec, startIdx){
    if (!rec) return false;
    var M = window.__bmMain;
    if (!M || typeof M.replaceQueuePlay !== 'function'){ toast('播放器尚未就绪，请稍后再试', 'bad'); return false; }
    var tracks = (rec.tracks && rec.tracks.length) ? rec.tracks : tracksOf(rec.items || []);
    if (!tracks.length){ toast('歌单为空，无法播放', 'warn'); return false; }
    if (typeof M.registerOnlineTracks === 'function'){ try{ M.registerOnlineTracks(tracks); }catch(eR){} }
    var keys = [];
    for (var i = 0; i < (rec.keys || []).length; i++){ var k = rec.keys[i]; if (M.byKey && M.byKey.has(k)) keys.push(k); }
    if (!keys.length){ toast('这些曲目暂不可播放（曲库/在线曲目注册失败）', 'bad'); return false; }
    var start = Math.max(0, Math.min(keys.length - 1, Number(startIdx) || 0));
    var ok = false, err = '';
    try{ ok = !!M.replaceQueuePlay(keys, null, start); }catch(e){ err = String(e && e.message || e); }
    if (!ok){ toast('替换播放队列失败' + (err ? ('：' + err) : ''), 'bad'); return false; }
    var curKey = String((M && M.curKey) || keys[start] || '');
    var title = '';
    try{ var it = M.byKey && M.byKey.get ? M.byKey.get(curKey) : null; if (it) title = String(it.title || ''); }catch(e1){}
    if (!title) title = (rec.items && rec.items[start] && rec.items[start].title) || '';
    rec.status = 'applied'; rec.apply_requested = true; rec.applied_count = keys.length;
    rec.curKey = curKey; rec.title = title; rec.executed = true; rec.appended = false; rec.start = start;
    saveLS();
    var qOpen = openQueueDrawer();
    render();
    toast('正在播放歌单「' + rec.name + '」· ' + keys.length + ' 首' + (title ? (' · 第 ' + (start + 1) + ' 首《' + clip(title, 22) + '》') : ''), 'ok');
    logEvent('用户点击播放歌单：「' + rec.name + '」' + keys.length + ' 首已替换播放队列并从第 ' + (start + 1) + ' 首开始播放' + (title ? ('《' + clip(title, 40) + '》') : '') + (qOpen ? ' · 已打开底栏「列表 → 当前队列」面板' : ''), { which: 'mood_playlist_play', id: rec.id, name: rec.name, count: keys.length, via: 'panel_button' });
    return true;
  }
  function appendRecord(rec){
    if (!rec) return 0;
    var M = window.__bmMain;
    if (!M || !M.queue){ toast('播放器尚未就绪，请稍后再试', 'bad'); return 0; }
    var tracks = (rec.tracks && rec.tracks.length) ? rec.tracks : tracksOf(rec.items || []);
    if (!tracks.length){ toast('歌单为空，无法追加', 'warn'); return 0; }
    if (!M.queue.length && typeof M.replaceQueuePlay === 'function'){ try{ playRecord(rec, 0); return tracks.length; }catch(e0){} }
    var added = 0;
    try{
      if (typeof M.registerOnlineTracks === 'function'){ M.registerOnlineTracks(tracks); }
      if (typeof window.fxsAppendMany === 'function'){
        added = Number(window.fxsAppendMany(tracks)) || 0;
      } else {
        var q = M.queue;
        for (var i = 0; i < tracks.length; i++){
          var k = tracks[i].key;
          if (k && q.indexOf(k) < 0 && M.byKey && M.byKey.has(k)){ q.push(k); added++; }
        }
        if (typeof M.renderQueue === 'function') M.renderQueue();
        if (typeof M.renderNow === 'function') M.renderNow();
      }
    }catch(e1){}
    rec.appended = true; rec.append_count = added;
    saveLS();
    var qOpen = openQueueDrawer();
    toast(added ? ('已把 ' + added + ' 首追加到当前队列末尾（队列共 ' + (M.queue || []).length + ' 首）') : ('这些曲目已经在当前队列中（队列共 ' + (M.queue || []).length + ' 首）'), 'ok');
    logEvent('歌单追加到队列：「' + rec.name + '」新增 ' + added + ' 首，当前队列共 ' + (M.queue || []).length + ' 首' + (qOpen ? ' · 已打开底栏「列表 → 当前队列」面板' : ''), { which: 'mood_playlist_append', id: rec.id, name: rec.name, added: added, queue_len: (M.queue || []).length });
    render();
    return added;
  }
  function saveRecord(rec){
    if (!rec) return Promise.resolve(false);
    if (rec.saved){ toast('已在本地歌单库：「' + rec.name + '」', 'ok'); return Promise.resolve(true); }
    if (rec.saving) return Promise.resolve(false);
    var tracks = (rec.tracks && rec.tracks.length) ? rec.tracks : tracksOf(rec.items || []);
    if (!tracks.length){ toast('歌单为空，无法保存', 'warn'); return Promise.resolve(false); }
    rec.saving = true; render();
    logEvent('正在保存歌单到本地歌单库：「' + rec.name + '」' + rec.count + ' 首…', { which: 'mood_playlist_save_start', id: rec.id, name: rec.name });
    function done(ok, id, via, err){
      rec.saving = false;
      if (ok){
        rec.saved = true; rec.saved_id = String(id || ''); rec.saved_via = via || '';
        saveLS(); render();
        toast('已保存到本地歌单库：「' + rec.name + '」· 底栏「列表 → 本地歌单」可回看/播放', 'ok');
        logEvent('歌单已保存到本地歌单库：「' + rec.name + '」' + tracks.length + ' 首' + (rec.saved_id ? ('（id=' + rec.saved_id + '）') : '') + ' · 底栏「列表 → 本地歌单」可查看', { which: 'mood_playlist_save', id: rec.id, name: rec.name, count: tracks.length, saved_id: rec.saved_id, via: rec.saved_via });
        reloadLocalPlaylists();
        return true;
      }
      /* 回退：播放器既有本地歌单存储 createLocalPlaylist（写 LS + /api/local_playlists） */
      try{
        if (typeof createLocalPlaylist === 'function' && (typeof lpLoaded === 'undefined' || lpLoaded)){
          var pl = createLocalPlaylist(rec.name, tracks);
          if (pl && pl.id){
            rec.saved = true; rec.saved_id = String(pl.id); rec.saved_via = 'createLocalPlaylist';
            saveLS(); render();
            toast('已保存到本地歌单库：「' + rec.name + '」', 'ok');
            logEvent('歌单已保存到本地歌单「' + rec.name + '」' + tracks.length + ' 首（播放器本地歌单库）', { which: 'mood_playlist_save', id: rec.id, name: rec.name, count: tracks.length, saved_id: rec.saved_id, via: rec.saved_via });
            return true;
          }
        }
      }catch(eFb){}
      render();
      toast('保存到本地歌单库失败：' + String((err && err.error) || '接口不可用'), 'bad');
      logEvent('保存歌单到本地歌单库失败：「' + rec.name + '」' + String((err && err.error) || '接口不可用'), { which: 'mood_playlist_save_fail', id: rec.id, name: rec.name });
      return false;
    }
    var post;
    try{
      post = fetch('/api/mood/playlist/save', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name: rec.name, tracks: tracks }), cache: 'no-store' })
        .then(function(r){ return r.json(); }).catch(function(e){ return { ok: false, error: 'network_error' }; });
    }catch(e0){ post = Promise.resolve({ ok: false, error: 'fetch_unavailable' }); }
    return post.then(function(j){
      if (j && j.ok === true){ return done(true, j.id, (j.updated ? 'api_update' : 'api'), null); }
      return done(false, '', '', j || {});
    });
  }
  function onPanelClick(e){
    var t = e.target;
    if (!t || !t.closest) return;
    var b = null;
    try{ b = t.closest('[data-mpl-act]'); }catch(e0){ b = null; }
    if (b){
      var act = b.getAttribute('data-mpl-act');
      try{ e.preventDefault(); e.stopPropagation(); }catch(e1){}
      if (act === 'close'){ closePanel(); return; }
      var rec = cur();
      if (act === 'playall'){ playRecord(rec, 0); return; }
      if (act === 'append'){ appendRecord(rec); return; }
      if (act === 'save'){ saveRecord(rec); return; }
      if (act === 'queue'){ openQueueDrawer(); return; }
      return;
    }
    var row = null;
    try{ row = t.closest('.bm-mpl-row[data-mpl-i]'); }catch(e2){ row = null; }
    if (row){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e3){}
      var r2 = cur();
      if (r2) playRecord(r2, Number(row.getAttribute('data-mpl-i')) || 0);
    }
  }

  /* ---------------- 来源 1：assistant 消息里的 create_mood_playlist / play_playlist 结果 ---------------- */
  function findByKeys(keys, skipProvisional){
    for (var i = 0; i < S.list.length; i++){
      var r = S.list[i];
      if (skipProvisional && r.provisional) continue;
      if (!r.keys || r.keys.length !== keys.length) continue;
      var same = true;
      for (var j = 0; j < keys.length; j++){ if (String(r.keys[j]) !== String(keys[j])){ same = false; break; } }
      if (same) return r;
    }
    return null;
  }
  function findProvisional(keys, name){
    var now = Date.now();
    for (var i = 0; i < S.list.length; i++){
      var r = S.list[i];
      if (!r.provisional) continue;
      if ((now - (Number(r.ts) || 0)) > 30000) continue;
      if (name && r.name === name) return r;
      var same = r.keys && r.keys.length === keys.length && keys.length > 0;
      for (var j = 0; same && j < keys.length; j++){ if (String(r.keys[j]) !== String(keys[j])) same = false; }
      if (same) return r;
    }
    return null;
  }
  function recordFromKeys(keys, tracks, name){
    var M = window.__bmMain, byT = {}, items = [];
    for (var t = 0; t < (tracks || []).length; t++){ var tr = tracks[t] || {}; if (tr.key) byT[String(tr.key)] = tr; }
    for (var i = 0; i < keys.length; i++){
      var k = keys[i], it = null, tr = byT[k] || null;
      try{ it = (M && M.byKey && typeof M.byKey.get === 'function') ? M.byKey.get(k) : null; }catch(e){ it = null; }
      var isOnline = (it && (it.source === 'online' || it.online || it.adhoc)) || (tr && (tr.online || tr.source === 'online'));
      var title = String((it && it.title) || (tr && tr.title) || k);
      var dur = Number((it && it.duration) || (tr && tr.duration) || 0) || 0;
      items.push({ key: String(k), title: title.slice(0, 140), upper: String((it && it.upper) || (tr && tr.upper) || '').slice(0, 60),
        dur: fmtDur(dur), duration: dur, aid: 0, cover: String((it && it.cover) || (tr && tr.cover) || ''), src: isOnline ? 'bili' : 'local',
        reason: '由 UI 指令桥 playlist_apply 应用（来自 MCP / AI 助手 play_playlist）', played: false, ai: false, query: '', play: 0 });
    }
    return { id: makeId(), ts: Date.now(), name: String(name || '情绪歌单').slice(0, 44), mood: '', artist: '', source: '',
      count: items.length, requested: null, summary: '已应用 ' + items.length + ' 首到播放队列（替换队列并播放首曲）',
      notes: ['由 UI 指令桥动作 playlist_apply 应用（可能来自 MCP / AI 助手 play_playlist）'], items: items, tracks: tracksOf(items), keys: keys.slice(),
      status: 'applied', apply_requested: true, applied_count: items.length, curKey: keys[0] || '', title: items[0] ? items[0].title : '',
      executed: true, saved: false, saved_id: '', saved_via: '', saving: false, sources: null, bili: null, taste: null, provisional: true, toasted: false, appended: false, append_count: 0 };
  }
  function ingest(r, args){
    if (!ensureDom()) return null;
    var rec = buildRecord(r, args);
    var prov = findProvisional(rec.keys, rec.name);
    if (prov){
      var keepId = prov.id, keepTs = prov.ts;
      S.list = S.list.filter(function(x){ return x.id !== prov.id; });
      rec.id = keepId; rec.ts = keepTs; rec.provisional = false;
      if (prov.status === 'applied'){
        rec.status = 'applied'; rec.apply_requested = true; rec.executed = true;
        rec.applied_count = prov.applied_count || rec.applied_count || rec.count;
        rec.curKey = prov.curKey || rec.curKey || (rec.keys[0] || '');
        rec.title = prov.title || rec.title;
      }
      if (prov.saved){ rec.saved = true; rec.saved_id = prov.saved_id || rec.saved_id; }
    }
    S.list.unshift(rec);
    if (S.list.length > MAX_KEEP) S.list.length = MAX_KEEP;
    S.curId = rec.id;
    saveLS();
    openPanel(rec.id);
    /* 终端流 + toast */
    var line = '';
    if (rec.status === 'empty'){
      var rsn = (rec.notes && rec.notes[0]) || '没有任何候选同时满足条件';
      line = '未找到匹配曲目（请求最多 ' + (rec.requested == null ? '—' : rec.requested) + ' 首）：' + clip(rsn, 120) + ' · 歌单卡片已打开';
    } else {
      var c2 = countsOf(rec);
      line = '歌单已生成：' + rec.count + ' 首（本地 ' + c2.local + ' · B站搜索 ' + c2.bili + '）· 「' + rec.name + '」';
      if (rec.saved) line += ' · 已存本地歌单库' + (rec.saved_id ? ('（' + rec.saved_id + '）') : '');
      else line += ' · 未保存到歌单库';
      if (rec.status === 'applied') line += (rec.executed ? (' · 已应用并正在播放《' + clip(rec.title || '…', 30) + '》') : ' · 正在应用（替换队列并播放首曲）…');
      else if (rec.status === 'denied') line += ' · 未应用（未开启「允许 AI 接管操作」，可在歌单卡片点「播放全部」）';
      else line += ' · 未应用（可点「播放全部（替换队列）」）';
      line += ' · 歌单卡片已打开（左下「🎵 歌单」入口可再打开）';
    }
    logEvent(line, { which: 'mood_playlist_ingest', id: rec.id, name: rec.name, count: rec.count, requested: rec.requested, status: rec.status, saved: !!rec.saved, sources: countsOf(rec) });
    if (rec.status === 'empty') toast('未找到匹配曲目（请求最多 ' + (rec.requested == null ? '—' : rec.requested) + ' 首）· 歌单卡片已给出原因', 'warn');
    else if (rec.status === 'applied') toast('已生成歌单「' + rec.name + '」· ' + rec.count + ' 首' + (rec.saved ? ' · 已存歌单库' : '') + ' · ' + (rec.executed ? '正在播放' : '正在应用…'), 'ok');
    else if (rec.status === 'denied') toast('歌单「' + rec.name + '」已生成 · ' + rec.count + ' 首' + (rec.saved ? ' · 已存歌单库' : '') + ' · 未应用：未开启允许 AI 执行操作', 'warn');
    else toast('已生成歌单「' + rec.name + '」· ' + rec.count + ' 首（本地 ' + c2.local + ' · B站 ' + c2.bili + '）' + (rec.saved ? ' · 已存歌单库' : '') + ' · 见歌单卡片', 'ok');
    return rec;
  }
  function scanPlayPlaylist(a){
    var r = a && a.result;
    if (!r || r.ok !== true) return 0;
    var pl = (r.playlist && typeof r.playlist === 'object') ? r.playlist : {};
    var pid = String(pl.id || '').slice(0, 60), pname = String(pl.name || '').slice(0, 44);
    var rec = null, i;
    for (i = 0; i < S.list.length; i++){ if (pid && S.list[i].saved_id === pid && S.list[i].saved_id){ rec = S.list[i]; break; } }
    if (!rec && pname){ for (i = 0; i < S.list.length; i++){ if (S.list[i].name === pname){ rec = S.list[i]; break; } } }
    if (!rec && !pid && !pname && S.list.length) rec = S.list[0];
    if (!rec) return 0;
    var res = (r.result && typeof r.result === 'object') ? r.result : {};
    var append = r.append === true || pl.append === true;
    S.curId = rec.id;
    if (append){ rec.appended = true; rec.append_count = Number(res.applied || 0) || Number(pl.count || 0) || 0; }
    else {
      rec.status = 'applied'; rec.apply_requested = true; rec.executed = true;
      rec.applied_count = Number(res.applied || pl.count || rec.applied_count || rec.count) || rec.count;
      rec.curKey = String(res.curKey || rec.curKey || rec.keys[0] || '');
      rec.title = String(res.title || rec.title || '');
    }
    saveLS(); render();
    return 1;
  }
  function scan(){
    try{
      var A = window.__bmAssistant;
      if (!A || typeof A.msgs !== 'function') return 0;
      var msgs = A.msgs() || [], n = 0;
      for (var i = 0; i < msgs.length; i++){
        var m = msgs[i] || {};
        if (m.role !== 'assistant') continue;
        var acts = m.actions || [];
        for (var j = 0; j < acts.length; j++){
          var a = acts[j] || {};
          var tool = String(a.tool || '');
          if (!TOOLS[tool]) continue;
          if (a.__bmMoodPlDone) continue;
          if (!a.result || typeof a.result !== 'object') continue;
          a.__bmMoodPlDone = true;
          if (a.result.ok !== true) continue;
          try{
            if (tool === 'create_mood_playlist'){ ingest(a.result, a.args || {}); n++; }
            else if (tool === 'play_playlist'){ n += scanPlayPlaylist(a); }
          }catch(e0){}
        }
      }
      return n;
    }catch(e){ return 0; }
  }

  /* ---------------- 来源 2：UI 指令桥 playlist_apply 执行成功（apply=true / MCP / play_playlist） ---------------- */
  function onApplied(a, out, opts){
    if (!ensureDom()) return { ok: false, panel_opened: false };
    a = a || {}; out = out || {}; opts = opts || {};
    var keys = [], raw = Array.isArray(a.keys) ? a.keys : [];
    for (var i = 0; i < raw.length && keys.length < 50; i++){
      var k = String(raw[i] == null ? '' : raw[i]).trim();
      if (k && keys.indexOf(k) < 0) keys.push(k);
    }
    var name = String(a.name || out.name || '').slice(0, 40) || '情绪歌单';
    var rec = findByKeys(keys, false);
    if (!rec && keys.length){
      rec = recordFromKeys(keys, Array.isArray(a.tracks) ? a.tracks : [], name);
      S.list.unshift(rec);
      if (S.list.length > MAX_KEEP) S.list.length = MAX_KEEP;
    }
    if (rec){
      rec.provisional = false;
      if (opts.append){
        rec.appended = true; rec.append_count = Number(out.added || 0) || 0;
        if (out.curKey) rec.curKey = String(out.curKey);
        if (out.title) rec.title = String(out.title);
      } else {
        rec.status = 'applied'; rec.apply_requested = true; rec.executed = true;
        rec.applied_count = Number(out.applied || rec.applied_count || keys.length) || keys.length;
        rec.curKey = String(out.curKey || rec.curKey || keys[0] || '');
        rec.title = String(out.title || rec.title || '');
        rec.start = Number(out.start || 0) || 0;
        if (rec.name === '情绪歌单' && name) rec.name = name;
        if (!rec.summary) rec.summary = '已应用 ' + rec.applied_count + ' 首到播放队列（替换队列并播放首曲）';
      }
      S.curId = rec.id;
      saveLS();
    }
    if (opts.append){
      openQueueDrawer();
      if (rec) openPanel(rec.id);
      toast('已追加 ' + (Number(out.added || 0) || 0) + ' 首到当前队列' + (rec ? (' · 歌单「' + rec.name + '」') : ''), 'ok');
      logEvent('歌单已追加到队列' + (rec ? ('：「' + rec.name + '」') : '') + ' 新增 ' + (Number(out.added || 0) || 0) + ' 首 · 歌单卡片已打开', { which: 'mood_playlist_applied', mode: 'append', id: rec ? rec.id : '', name: rec ? rec.name : name, added: Number(out.added || 0) || 0 });
      return { ok: true, panel_opened: true, id: rec ? rec.id : '', queue_opened: true };
    }
    var qOpen = openQueueDrawer();
    if (rec) openPanel(rec.id);
    toast('歌单已切到播放队列' + (rec ? ('：「' + rec.name + '」' + (rec.applied_count || rec.count) + ' 首') : '') + (rec && rec.title ? (' · 正在播放《' + clip(rec.title, 20) + '》') : ''), 'ok');
    logEvent('歌单已应用' + (rec ? ('：「' + rec.name + '」') : '') + ' ' + (Number(out.applied || keys.length) || keys.length) + ' 首已替换播放队列并播放首曲' + (rec && rec.title ? ('《' + clip(rec.title, 40) + '》') : '') + ' · 歌单卡片已打开' + (qOpen ? '、底栏「列表 → 当前队列」面板已打开' : ''), { which: 'mood_playlist_applied', id: rec ? rec.id : '', name: rec ? rec.name : name, applied: Number(out.applied || keys.length) || keys.length, panel_opened: true, queue_opened: qOpen });
    return { ok: true, panel_opened: true, id: rec ? rec.id : '', queue_opened: qOpen };
  }
  /* 来源 3：UI 指令桥 playlist_save 执行成功（MCP / 外部调用保存后同步卡片状态） */
  function onSaved(out, tracks){
    out = out || {};
    var name = String(out.name || '').slice(0, 44);
    for (var i = 0; i < S.list.length; i++){
      var r = S.list[i];
      if ((r.name === name) || (out.id && r.id === out.id)){
        r.saved = true; r.saved_id = String(out.id || r.saved_id || ''); r.saved_via = 'ui_bridge';
        saveLS(); render();
        return { ok: true, id: r.id, saved: true };
      }
    }
    return { ok: true, id: '', saved: false };
  }

  /* ---------------- 挂钩：assistant 每次 renderAll → __bmMonWorkOnMsgs ---------------- */
  function hook(){
    try{
      var curFn = window.__bmMonWorkOnMsgs;
      if (curFn && curFn.__bmMplWrapped) return;
      if (typeof curFn === 'function'){
        var w = function(){ try{ scan(); }catch(e){} return curFn.apply(this, arguments); };
        w.__bmMplWrapped = true;
        window.__bmMonWorkOnMsgs = w;
        return;
      }
      var orig = null;
      var w2 = function(){ try{ scan(); }catch(e){} return (typeof orig === 'function') ? orig.apply(this, arguments) : undefined; };
      w2.__bmMplWrapped = true;
      Object.defineProperty(window, '__bmMonWorkOnMsgs', {
        configurable: true, enumerable: true,
        get: function(){ return w2; },
        set: function(fn){ orig = fn; }
      });
    }catch(e){}
  }
  function start(){
    if (S.booted) return;
    S.booted = true;
    loadLS();
    ensureDom();
    hook();
    scan();
    updateEntry();
    setTimeout(function(){ try{ hook(); scan(); updateEntry(); }catch(e0){} }, 500);
    setTimeout(function(){ try{ hook(); scan(); updateEntry(); }catch(e1){} }, 1800);
    setTimeout(function(){ try{ hook(); scan(); updateEntry(); }catch(e2){} }, 3600);
  }

  window.__bmMoodPlaylist = {
    version: VER,
    scan: scan,
    ingest: function(result, args){ return ingest(result, args || {}); },
    onApplied: onApplied,
    onSaved: onSaved,
    open: function(id){ return openPanel(id || S.curId); },
    close: closePanel,
    toggle: togglePanel,
    isOpen: function(){ return !!S.open; },
    list: function(){ return S.list.slice(); },
    current: function(){ var r = cur(); return r ? JSON.parse(JSON.stringify(r)) : null; },
    play: function(i){ return playRecord(cur(), i || 0); },
    append: function(){ return appendRecord(cur()); },
    save: function(){ return saveRecord(cur()); },
    openQueue: openQueueDrawer,
    openLocal: function(){ var r = cur(); return openLocalPlaylistPanel(r ? r.saved_id : ''); },
    toast: toast,
    clear: function(){ S.list = []; S.curId = ''; saveLS(); render(); updateEntry(); return true; },
    _state: function(){ return { open: !!S.open, curId: S.curId, count: S.list.length, built: !!S.built, booted: !!S.booted }; }
  };

  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
    else start();
  }catch(e){ try{ start(); }catch(e2){} }
})();
