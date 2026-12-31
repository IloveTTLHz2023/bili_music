
/* ============================================================================
   W64 情绪歌单左栏入口（自包含 IIFE，幂等 window.__bmMoodPlRail；不重写播放器逻辑）
   W60 原职责保留：入口 = 左侧「推荐」栏 #moodList 下方一行「＋ 情绪歌单」→ POST /api/mood/playlist →
     左栏就地多一行（最多 3 行，行内展开/播放/追加/保存/隐藏）；停用 W54 独立面板（API 保持可用）；
     每日推荐按自然日自愈。
   W64 修复（用户反馈：老出「亢奋」/ 点几次都一样 / 不能手动选情绪 / 没听过的与收藏夹）：
     1) 不再用前端写死的 8 个情绪 + 固定从第 0 个（高燃向→解析成「亢奋」）开始：情绪清单从后端 /api/mood/ping
        （mood_playlist_api.MOOD_PROFILES，15 个）动态读取；默认「自动」→ 后端按口味画像 + 时段 + 随机选，并避开上次；
     2) 入口旁新增小齿轮按钮 ⚙ → 小 popover #bmMoodPlSetPop：
          情绪/场景（自动 或 手动指定后端情绪）、只推没听过的、排除收藏夹、让大模型参与选择、重新生成要不同；
        设置存 localStorage['bm_mood_pl_settings_v64'] 并跟随既有 __bmUiPrefsTouch() 落盘 ui_prefs（下次沿用）；
     3) 每次点生成：body 带 nonce（时间戳+随机）+ exclude_keys（上一份的 keys）+ fresh，后端按 nonce 打乱同分段、
        轮换搜索词、把上一份的 key 排到后面 → 同参数重新点也不一样；unplayed / exclude_favorites / use_llm 真实下发；
     4) 保留 window.__bmMoodPlaylist / #bmMoodPlRail / 只读边界（只调既有 /api/mood/* 公开接口，不写曲库/收藏夹/历史）。 */
(function(){
  'use strict';
  if (window.__bmMoodPlRail && window.__bmMoodPlRail.version) return;
  var VER = 'w64-mood-rail-1.1.0';
  var HIDE_KEY = 'bm_mood_rail_hidden_v60';
  var SET_KEY = 'bm_mood_pl_settings_v64';
  var DEF_SET = { mood_id: '', unplayed: true, exclude_favorites: true, use_llm: true, fresh: true };
  var S = { mounted: false, busy: false, hidden: {}, open: {}, sig: '', lastKick: 0,
            set: { mood_id: '', unplayed: true, exclude_favorites: true, use_llm: true, fresh: true },
            setSaved: false, setOpen: false, moods: [], tags: [], genSeq: 0, pingTries: 0 };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function pad2(x){ return (Number(x) < 10 ? '0' : '') + Number(x); }
  function todayStr(){ var d = new Date(); return d.getFullYear() + '-' + pad2(d.getMonth() + 1) + '-' + pad2(d.getDate()); }
  function mp(){ try{ return window.__bmMoodPlaylist || null; }catch(e){ return null; } }
  function recs(){ var P = mp(); try{ return (P && typeof P.list === 'function' && P.list()) || []; }catch(e){ return []; } }
  function lib(){ try{ return (typeof LIB !== 'undefined' && LIB) ? LIB : null; }catch(e){ return null; } }
  function rec(){ var L = lib(); return (L && L.recommend) || {}; }
  function toast(msg, cls){
    var P = mp();
    try{ if (P && typeof P.toast === 'function'){ P.toast(msg, cls); return; } }catch(e){}
    try{ if (typeof window.toast === 'function') window.toast(String(msg || ''), 2600); }catch(e1){}
  }
  function loadHidden(){
    try{ var j = JSON.parse(localStorage.getItem(HIDE_KEY) || '{}'); S.hidden = (j && typeof j === 'object') ? j : {}; }
    catch(e){ S.hidden = {}; }
  }
  function saveHidden(){ try{ localStorage.setItem(HIDE_KEY, JSON.stringify(S.hidden)); }catch(e){} }

  /* ---------------- W64 设置：读取 / 保存（localStorage + ui_prefs 同步） ---------------- */
  function loadSet(){
    var d = { mood_id: DEF_SET.mood_id, unplayed: DEF_SET.unplayed, exclude_favorites: DEF_SET.exclude_favorites, use_llm: DEF_SET.use_llm, fresh: DEF_SET.fresh };
    try{
      var raw = localStorage.getItem(SET_KEY);
      if (raw){
        var j = JSON.parse(raw);
        if (j && typeof j === 'object'){
          if (typeof j.mood_id === 'string') d.mood_id = j.mood_id;
          for (var k in DEF_SET){ if (k !== 'mood_id' && typeof j[k] === 'boolean') d[k] = j[k]; }
          S.setSaved = true;
        }
      }
    }catch(e){}
    S.set = d;
  }
  function saveSet(){
    try{ localStorage.setItem(SET_KEY, JSON.stringify(S.set)); }catch(e){}
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e1){}
  }
  function hasMood(id){
    for (var i = 0; i < S.moods.length; i++){ if (S.moods[i] && S.moods[i].id === id) return true; }
    return false;
  }
  function moodLabel(id){
    for (var i = 0; i < S.moods.length; i++){ if (S.moods[i] && S.moods[i].id === id) return String(S.moods[i].label || id); }
    return String(id || '');
  }

  /* ---------------- 挂载：放在左侧「推荐」栏 #moodList 的后面（父节点不被 innerHTML 重写） ---------------- */
  function mount(){
    var rail = $('bmMoodPlRail');
    if (rail) return true;
    var ml = $('moodList');
    var host = (ml && ml.parentNode) ? ml.parentNode : null;
    if (!host) return false;
    rail = document.createElement('div');
    rail.id = 'bmMoodPlRail';
    rail.setAttribute('role', 'group');
    rail.setAttribute('aria-label', '情绪歌单');
    rail.addEventListener('click', onClick, false);
    host.insertBefore(rail, ml.nextSibling);
    return true;
  }

  /* ---------------- 渲染（左栏行） ---------------- */
  function sigOf(list){
    var a = [];
    for (var i = 0; i < list.length && i < 3; i++){
      var r = list[i] || {};
      a.push([r.id, r.name, r.count, r.status, r.saved ? 1 : 0, (r.items || []).length].join(':'));
    }
    return a.join('|') + '#' + (S.busy ? 1 : 0) + '#' + (S.setOpen ? 1 : 0) + '#' + Object.keys(S.open).sort().join(',') + '#' + Object.keys(S.hidden).sort().join(',');
  }
  function rowHtml(r){
    var on = !!S.open[r.id];
    var empty = r.status === 'empty';
    var h = '<div class="w60-row' + (on ? ' on' : '') + '" data-w60-row="' + esc(r.id) + '">'
      + '<button type="button" class="w60-main" data-w60-act="play" data-w60-id="' + esc(r.id) + '" title="点击播放这份情绪歌单（替换当前队列）">'
      + '<span class="w60-ic">🎵</span><span class="w60-nm">' + esc(r.name || '情绪歌单') + '</span>'
      + '<b class="w60-cnt">' + esc(empty ? 0 : (r.count || 0)) + '</b>'
      + (r.saved ? '<span class="w60-tag ok">已存</span>' : '')
      + (r.status === 'applied' ? '<span class="w60-tag cur">在播</span>' : '')
      + '</button>'
      + '<div class="w60-acts">'
      + '<button type="button" class="w60-b" data-w60-act="append" data-w60-id="' + esc(r.id) + '" title="追加到当前队列末尾（不打断正在播放）"' + (empty ? ' disabled' : '') + '>＋</button>'
      + '<button type="button" class="w60-b" data-w60-act="save" data-w60-id="' + esc(r.id) + '" title="保存到本地歌单库（底栏「列表 → 本地歌单」可回看）"' + (empty || r.saved ? ' disabled' : '') + '>' + (r.saved ? '✓' : '💾') + '</button>'
      + '<button type="button" class="w60-b" data-w60-act="expand" data-w60-id="' + esc(r.id) + '" title="展开 / 收起曲目">' + (on ? '▾' : '▸') + '</button>'
      + '<button type="button" class="w60-b del" data-w60-act="hide" data-w60-id="' + esc(r.id) + '" title="从左侧隐藏这一行（不删除歌单本身）">✕</button>'
      + '</div></div>';
    if (on){
      var its = r.items || [];
      h += '<ul class="w60-songs">';
      for (var k = 0; k < its.length && k < 30; k++){
        var it = its[k] || {};
        h += '<li><button type="button" data-w60-act="play-at" data-w60-id="' + esc(r.id) + '" data-w60-i="' + k + '" title="从这首开始播放">'
          + '<span class="w60-i">' + (k + 1) + '</span><span class="w60-t">' + esc(it.title || it.key || '') + '</span>'
          + (it.src === 'bili' ? '<span class="w60-tag">B站</span>' : '') + '</button></li>';
      }
      if (!its.length) h += '<li class="w60-empty">这份歌单没有可用曲目（可点「＋」重新生成）</li>';
      h += '</ul>';
    }
    return h;
  }
  function render(){
    if (!mount()) return false;
    var rail = $('bmMoodPlRail'); if (!rail) return false;
    var list = recs(), h = '', shown = 0, i, r;
    h += '<div class="w64-addrow">'
      + '<button type="button" class="w60-add' + (S.busy ? ' busy' : '') + '" data-w60-act="add"'
      + ' title="点一下生成一份情绪歌单（本地曲库 + 你常听的 + B站搜索）；点右侧 ⚙ 可设情绪/只推没听过的/排除收藏夹/大模型参与/换一批">'
      + '<span>' + (S.busy ? '⏳' : '＋') + '</span><span>' + (S.busy ? '正在生成情绪歌单…' : '情绪歌单') + '</span></button>'
      + '<button type="button" class="w64-gear' + (S.setOpen ? ' on' : '') + '" data-w60-act="settings" aria-haspopup="true" aria-expanded="' + (S.setOpen ? 'true' : 'false') + '"'
      + ' title="情绪歌单设置：情绪/场景（自动或手动）· 只推没听过的 · 排除收藏夹 · 让大模型参与选择 · 重新生成要不同">⚙</button>'
      + '</div>';
    for (i = 0; i < list.length && shown < 3; i++){
      r = list[i]; if (!r || !r.id || S.hidden[r.id]) continue;
      h += rowHtml(r); shown++;
    }
    if (!shown && !S.busy){
      h += '<div class="w60-tip">还没有情绪歌单：点上面的「＋ 情绪歌单」生成一份；AI 生成的歌单也会出现在这里。</div>';
    }
    rail.innerHTML = h;
    try{ renderPop(); }catch(e0){}
    S.sig = sigOf(list);
    return true;
  }

  /* ---------------- W64 小设置 popover（#bmMoodPlSetPop，挂在 body，fixed 紧贴 ⚙） ---------------- */
  function ensurePop(){
    var el = $('bmMoodPlSetPop');
    if (el) return el;
    var root = document.body || document.documentElement;
    if (!root) return null;
    el = document.createElement('div');
    el.id = 'bmMoodPlSetPop';
    el.setAttribute('role', 'dialog');
    el.setAttribute('aria-label', '情绪歌单设置');
    el.addEventListener('click', onPopClick, false);
    el.addEventListener('change', onSetChange, false);
    root.appendChild(el);
    return el;
  }
  function popHtml(){
    var s = S.set, m = S.moods || [], i, x;
    var opts = '<option value=""' + (!s.mood_id ? ' selected' : '') + '>自动（按口味 / 时段 / 轮换）</option>';
    for (i = 0; i < m.length; i++){
      x = m[i] || {};
      opts += '<option value="' + esc(x.id) + '"' + (s.mood_id === x.id ? ' selected' : '') + '>' + esc(x.label || x.id) + '</option>';
    }
    function chk(k, label, tip){
      return '<label class="w64-chk" title="' + esc(tip || '') + '"><input type="checkbox" data-w64-set="' + k + '"' + (s[k] ? ' checked' : '') + '><span>' + esc(label) + '</span></label>';
    }
    var h = '<div class="w64-pop-h"><b>情绪歌单设置</b><button type="button" class="w64-pop-x" data-w64-act="close" title="收起设置" aria-label="收起设置">×</button></div>';
    h += '<label class="w64-row"><span class="w64-k">情绪 / 场景</span>'
      + '<select class="w64-sel" id="bmMoodPlSetMood" data-w64-set="mood_id" title="手动指定情绪/场景；选「自动」= 由后端按你的口味画像 + 当前时段轮换选择（不会固定出某一个）">' + opts + '</select></label>';
    if (!m.length) h += '<div class="w64-note">情绪清单加载中/后端未提供（GET /api/mood/ping）；选「自动」仍可用，稍后自动重试。</div>';
    h += chk('unplayed', '只推没听过的', '开启：排除 play_history.db 里有播放记录的曲（没听过的才要）');
    h += chk('exclude_favorites', '排除收藏夹', '开启：优先只用 B 站搜到的「不在收藏夹（曲库）里」的新歌；搜不到时才回退本地');
    h += chk('use_llm', '让大模型参与选择', '开：大模型帮你选情绪/标签/搜索词（不可用时自动降级并在提示里说明）；关：系统只按行为标签 + 口味画像全网筛选');
    h += chk('fresh', '重新生成要不同', '开启：每次点生成都换一批（带 nonce、排除上一份、轮换搜索词）');
    var sum = '当前：情绪=' + (s.mood_id ? moodLabel(s.mood_id) : '自动')
      + ' · 没听过=' + (s.unplayed ? '开' : '关')
      + ' · 排除收藏夹=' + (s.exclude_favorites ? '开' : '关')
      + ' · 大模型=' + (s.use_llm ? '开' : '关')
      + ' · 换一批=' + (s.fresh ? '开' : '关');
    h += '<div class="w64-note" id="bmMoodPlSetSum">' + esc(sum) + '</div>';
    h += '<div class="w64-note">设置自动保存（localStorage + 界面偏好 ui_prefs），下次沿用。' + (S.tags.length ? ('后端支持 ' + m.length + ' 种情绪 / ' + S.tags.length + ' 个标签。') : '') + '</div>';
    return h;
  }
  function placePop(){
    var el = $('bmMoodPlSetPop'); var g = null;
    try{ g = document.querySelector('#bmMoodPlRail .w64-gear'); }catch(e){ g = null; }
    if (!el || !g || !g.getBoundingClientRect) return;
    try{
      var r = g.getBoundingClientRect();
      var vw = window.innerWidth || document.documentElement.clientWidth || 1024;
      var vh = window.innerHeight || document.documentElement.clientHeight || 768;
      var w = el.offsetWidth || 272, h = el.offsetHeight || 280;
      var left = r.right + 8;
      if (left + w > vw - 8) left = r.left - w - 8;
      if (left < 8) left = 8;
      if (left + w > vw - 8) left = Math.max(8, vw - w - 8);
      var top = r.top;
      if (top + h > vh - 8) top = vh - h - 8;
      if (top < 8) top = 8;
      el.style.left = Math.round(left) + 'px';
      el.style.top = Math.round(top) + 'px';
    }catch(e1){}
  }
  function renderPop(){
    var el = ensurePop(); if (!el) return;
    var want = !!S.setOpen;
    el.classList.toggle('on', want);
    if (want){ el.innerHTML = popHtml(); placePop(); }
    else if (el.getAttribute('data-filled') === '1'){ el.innerHTML = ''; el.setAttribute('data-filled', '0'); }
    if (want) el.setAttribute('data-filled', '1');
  }
  function onPopClick(e){
    var b = null;
    try{ b = e.target && e.target.closest ? e.target.closest('[data-w64-act]') : null; }catch(e0){ b = null; }
    if (!b) return;
    var act = String(b.getAttribute('data-w64-act') || '');
    if (act === 'close'){ try{ e.preventDefault(); e.stopPropagation(); }catch(e1){} S.setOpen = false; render(); }
  }
  function onSetChange(e){
    var t = e.target;
    if (!t || !t.getAttribute) return;
    var k = t.getAttribute('data-w64-set');
    if (!k) return;
    if (k === 'mood_id') S.set.mood_id = String(t.value || '');
    else if (k in DEF_SET) S.set[k] = !!t.checked;
    S.setSaved = true;
    saveSet();
    render();
  }
  function onDocClick(e){
    if (!S.setOpen) return;
    var t = e.target;
    try{
      if (t && t.closest && (t.closest('#bmMoodPlSetPop') || t.closest('#bmMoodPlRail .w64-gear'))) return;
    }catch(e0){}
    setTimeout(function(){ if (S.setOpen){ S.setOpen = false; render(); } }, 0);
  }
  function onKeyDown(e){
    if (!S.setOpen) return;
    if (e && (e.key === 'Escape' || e.keyCode === 27)){ S.setOpen = false; render(); }
  }

  /* ---------------- W64 情绪清单：从后端 /api/mood/ping 动态取（不写死一套情绪） ---------------- */
  function fetchCatalog(){
    S.pingTries++;
    try{
      fetch('/api/mood/ping', { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
        if (!j || j.ok !== true) return;
        if (Array.isArray(j.moods) && j.moods.length) S.moods = j.moods;
        if (Array.isArray(j.mood_tags)) S.tags = j.mood_tags;
        if (!S.setSaved && j.mood_defaults && typeof j.mood_defaults === 'object'){
          var d = j.mood_defaults;
          if (typeof d.mood_id === 'string') S.set.mood_id = d.mood_id;
          for (var k in DEF_SET){ if (k !== 'mood_id' && typeof d[k] === 'boolean') S.set[k] = d[k]; }
        }
        if (S.set.mood_id && S.moods.length && !hasMood(S.set.mood_id)) S.set.mood_id = '';
        try{ render(); }catch(e0){}
      }).catch(function(){});
    }catch(e1){}
  }

  /* ---------------- 每日推荐：按本地自然日自愈 + 左栏数量/标题同步（W60 原逻辑不变） ---------------- */
  function dailyStale(R){
    var t = todayStr();
    return (!R.date || String(R.date) !== t || !((R.daily || []).length));
  }
  function syncDaily(){
    var R = rec(), t = todayStr(), cnt = (R.daily || []).length, stale = dailyStale(R);
    var cd = $('cntDaily'); if (cd) cd.textContent = String(cnt);
    var rd = $('recDate');
    if (rd){
      rd.textContent = R.pending ? '生成中…' : (R.date ? String(R.date).slice(5) + (stale ? ' ·待更新' : '') : '待生成');
      rd.title = R.date
        ? ('每日推荐：' + R.date + ' · ' + cnt + ' 首' + (stale ? ('（今天 ' + t + '，跨日自动刷新中）') : '（今天已更新）'))
        : ('今天 ' + t + ' 的推荐还没生成（打开页面会自动补）');
    }
    var db = document.querySelector('#recList [data-mode="daily"]');
    if (db){
      db.title = '每日推荐 · ' + (R.date || '未生成') + ' · ' + cnt + ' 首'
        + (stale ? '（跨日待刷新，正在自动更新）' : '（今天已更新，点击播放）');
      db.classList.toggle('w60-stale', !!stale);
    }
    return stale;
  }
  function tick(){
    try{ syncDaily(); }catch(e){}
    try{ var s = sigOf(recs()); if (s !== S.sig) render(); }catch(e1){}
    try{ if (!S.moods.length && S.pingTries < 12) fetchCatalog(); }catch(e2){}
    var R = rec(), now = Date.now();
    var need = dailyStale(R) || R.pending === true;
    if (!document.hidden && need && (now - S.lastKick) > 25000){
      S.lastKick = now;
      try{ if (typeof window.refreshLibrary === 'function') window.refreshLibrary(); }catch(e3){}
    }
  }

  /* ---------------- W64 生成：手动/自动情绪 + 没听过 + 排除收藏夹 + 大模型开关 + 每次不同(nonce/排除上一份) ---------------- */
  function newNonce(){
    S.genSeq++;
    return String(Date.now()) + '-' + Math.random().toString(36).slice(2, 8) + '-' + S.genSeq;
  }
  function lastRec(){
    var c = null;
    try{ var P = mp(); if (P && typeof P.current === 'function') c = P.current(); }catch(e){ c = null; }
    if (!c || !(c.keys && c.keys.length)){ var l = recs(); if (l.length) c = l[0]; }
    return c || null;
  }
  function buildBody(){
    var set = S.set, last = lastRec(), lastKeys = [];
    if (set.fresh && last && last.keys && last.keys.length) lastKeys = last.keys.slice(0, 50);
    return {
      mood: '',
      mood_id: set.mood_id || '',
      auto_mood: !set.mood_id,
      limit: 20,
      apply: false,
      save_to_library: false,
      use_bili_search: true,
      taste: true,
      unplayed: set.unplayed ? true : null,
      exclude_favorites: !!set.exclude_favorites,
      use_llm: !!set.use_llm,
      fresh: !!set.fresh,
      nonce: newNonce(),
      exclude_keys: lastKeys
    };
  }
  function modeText(j){
    try{
      var im = (j && j.interpreted && j.interpreted.mood) ? String(j.interpreted.mood) : '';
      var ll = (j && j.llm && typeof j.llm === 'object') ? j.llm : null;
      if (ll && ll.used) return ' · 大模型参与' + (im ? ('·' + im) : '');
      if (ll && ll.requested) return ' · 系统行为标签' + (im ? ('·' + im) : '') + '（大模型未参与：' + String(ll.error || '不可用').slice(0, 36) + '）';
      return ' · 系统行为标签' + (im ? ('·' + im) : '');
    }catch(e){ return ''; }
  }
  function generate(){
    if (S.busy) return false;
    S.busy = true; render();
    var body = buildBody();
    function done(j){
      S.busy = false;
      var P = mp();
      if (!j || j.ok !== true){
        render();
        toast('生成情绪歌单失败：' + ((j && (j.error || j.hint)) || '接口不可用'), 'bad');
        return;
      }
      try{ if (P && typeof P.ingest === 'function') P.ingest(j, {}); }catch(e){}
      var c = null; try{ c = (P && typeof P.current === 'function') ? P.current() : null; }catch(e2){}
      if (c && c.id) S.open[c.id] = true;
      render(); syncDaily();
      toast('已生成情绪歌单「' + String(j.name || '') + '」· ' + (Number(j.count) || 0) + ' 首' + modeText(j) + '（左栏新增一行，可播放/入队/保存）', 'ok');
    }
    try{
      fetch('/api/mood/playlist', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body), cache: 'no-store'
      }).then(function(r){ return r.json(); }).then(done).catch(function(){ done({ ok: false, error: 'network_error' }); });
    }catch(e3){ done({ ok: false, error: 'network_error' }); }
    return true;
  }

  /* ---------------- 交互（左栏 rail 内） ---------------- */
  function onClick(e){
    var b = null;
    try{ b = e.target && e.target.closest ? e.target.closest('[data-w60-act]') : null; }catch(e0){ b = null; }
    if (!b) return;
    var act = String(b.getAttribute('data-w60-act') || '');
    var id = String(b.getAttribute('data-w60-id') || '');
    try{ e.preventDefault(); e.stopPropagation(); }catch(e1){}
    if (act === 'add'){ generate(); return; }
    if (act === 'settings'){ S.setOpen = !S.setOpen; render(); return; }
    var P = mp(); if (!P) return;
    if (act === 'expand'){ S.open[id] = !S.open[id]; render(); return; }
    if (act === 'hide'){ S.hidden[id] = 1; saveHidden(); render(); return; }
    if (act === 'play' || act === 'play-at'){
      var i = act === 'play-at' ? (Number(b.getAttribute('data-w60-i')) || 0) : 0;
      S.open[id] = true;
      try{ P.open(id); }catch(e2){}
      try{ P.play(i); }catch(e3){}
      render();
      return;
    }
    if (act === 'append'){ try{ P.open(id); P.append(); }catch(e4){} render(); return; }
    if (act === 'save'){ try{ P.open(id); P.save(); }catch(e5){} setTimeout(render, 600); return; }
  }

  /* ---------------- 接管 __bmMoodPlaylist 的打开/关闭（面板不再弹；API 保持可用） ---------------- */
  function hookApi(){
    var P = mp(); if (!P) return false;
    if (P.__w60Rail) return true;
    var oOpen = P.open, oClose = P.close;
    P.open = function(id){
      var ok = null;
      try{ ok = oOpen.apply(P, arguments); }catch(e){}
      var rid = String(id || '');
      if (!rid){ try{ var c = (typeof P.current === 'function') ? P.current() : null; rid = String((c && c.id) || ''); }catch(e1){} }
      if (rid) S.open[rid] = true;
      try{ render(); }catch(e2){}
      return ok === undefined ? true : ok;
    };
    P.toggle = function(){
      var c = null; try{ c = (typeof P.current === 'function') ? P.current() : null; }catch(e){}
      var rid = String((c && c.id) || '');
      if (!rid) return false;
      S.open[rid] = !S.open[rid];
      try{ render(); }catch(e1){}
      return !!S.open[rid];
    };
    P.close = function(){
      S.open = {};
      try{ oClose.apply(P, arguments); }catch(e){}
      try{ render(); }catch(e1){}
      return true;
    };
    P.rail = { render: render, daily: syncDaily, version: VER };
    P.__w60Rail = true;
    return true;
  }

  window.__bmMoodPlRail = {
    version: VER,
    render: render,
    daily: syncDaily,
    generate: generate,
    today: todayStr,
    openSettings: function(open){ S.setOpen = (open === false) ? false : true; render(); return S.setOpen; },
    settings: function(){ return { mood_id: S.set.mood_id, unplayed: !!S.set.unplayed, exclude_favorites: !!S.set.exclude_favorites, use_llm: !!S.set.use_llm, fresh: !!S.set.fresh }; },
    setSettings: function(patch){
      patch = (patch && typeof patch === 'object') ? patch : {};
      if (typeof patch.mood_id === 'string') S.set.mood_id = patch.mood_id;
      for (var k in DEF_SET){ if (k !== 'mood_id' && typeof patch[k] === 'boolean') S.set[k] = patch[k]; }
      S.setSaved = true; saveSet(); render();
      return window.__bmMoodPlRail.settings();
    },
    _buildBody: buildBody,
    _state: function(){
      return { mounted: !!$('bmMoodPlRail'), busy: !!S.busy, rows: recs().length,
               hidden: Object.keys(S.hidden).length, moodIdx: S.genSeq, genSeq: S.genSeq,
               setOpen: !!S.setOpen, moods: S.moods.length, tags: S.tags.length,
               settings: window.__bmMoodPlRail.settings(),
               stale: dailyStale(rec()), today: todayStr() };
    }
  };

  function boot(){
    loadHidden();
    loadSet();
    try{ ensurePop(); }catch(eP){}
    try{ hookApi(); }catch(e){}
    try{ mount(); render(); syncDaily(); }catch(e1){}
    try{ fetchCatalog(); }catch(e2){}
    S.lastKick = Date.now();   /* 首屏 refreshLibrary 已由播放器自己发过，避免立刻重复 */
    try{ document.addEventListener('click', onDocClick, true); }catch(e3){}
    try{ document.addEventListener('keydown', onKeyDown, false); }catch(e4){}
    try{ window.addEventListener('resize', function(){ if (S.setOpen) placePop(); }); }catch(e5){}
    setInterval(function(){ try{ tick(); }catch(e){ } }, 15000);
    document.addEventListener('visibilitychange', function(){ if (!document.hidden){ try{ tick(); }catch(e){} } });
    window.addEventListener('focus', function(){ try{ tick(); }catch(e){} });
    var tries = 0;
    var t = setInterval(function(){
      tries++;
      try{ hookApi(); mount(); render(); syncDaily(); }catch(e){}
      if (tries > 40) clearInterval(t);
    }, 500);
  }

  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
    else boot();
  }catch(e){ try{ boot(); }catch(e2){} }
})();
