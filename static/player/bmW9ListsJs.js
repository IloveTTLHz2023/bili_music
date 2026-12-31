
(function(){
  if (window.__bmW9ListsInit) return;
  window.__bmW9ListsInit = true;
  'use strict';

  /* ======================================================================
   * 0. 基础工具
   * ====================================================================== */
  var VERSION = '1.0';
  var LIKED_NAME = '❤ 我喜欢';
  var LIKED_FIXED = 'liked';
  var STAT_CONC = 2;        // 并发上限
  var STAT_BATCH = 8;       // 每轮批上限
  var STAT_BUDGET = 40;     // 单个列表视图自动懒加载预算，绝不一次性请求整张歌单
  var STAT_TTL = 12 * 3600 * 1000;
  var LS_STAT = 'bm_w9_stat_cache_v1';
  var LS_SORT = 'bm_w9_lists_sort_v1';
  var OV_CAP = 300;         // 统一弹层单次渲染上限
  var LIST_CAP = 200;       // 队列自定义渲染上限
  var KW_CAP = 150;         // K歌/屏保自定义渲染上限

  function $(id){ return document.getElementById(id); }
  function esc(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
  function normTitle(s){ return String(s == null ? '' : s).replace(/\s+/g, ' ').trim().toLowerCase(); }
  function normBvid(k){ return String(k == null ? '' : k).split('#')[0].trim(); }
  function fmtN(n){
    n = Number(n);
    if (!isFinite(n) || n < 0) return '--';
    if (n >= 1e8) return (n / 1e8).toFixed(2).replace(/\.0+$/, '') + '亿';
    if (n >= 1e4) return (n / 1e4).toFixed(1).replace(/\.0$/, '') + '万';
    return String(Math.round(n));
  }
  function fmtDur(sec){
    sec = Math.max(0, Math.round(Number(sec) || 0));
    if (!sec) return '0:00';
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return (h ? h + ':' + ('0' + m).slice(-2) : String(m)) + ':' + ('0' + s).slice(-2);
  }
  function normCover(u){
    u = String(u || '');
    if (u.indexOf('//') === 0) u = 'https:' + u;
    return u;
  }
  function toast(msg, ms){
    try{
      if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg), ms || 2300); return; }
      if (typeof window.toast === 'function'){ window.toast(String(msg), ms || 2300); return; }
    }catch(e){}
  }
  function isVisible(el){
    try{
      if (!el || !el.getClientRects) return false;
      if (!el.isConnected) return false;
      return el.getClientRects().length > 0 && (el.offsetWidth > 0 || el.offsetHeight > 0);
    }catch(e){ return false; }
  }
  function hashStr(s){
    s = String(s || '');
    var h = 5381;
    for (var i = 0; i < s.length; i++){ h = ((h << 5) + h + s.charCodeAt(i)) | 0; }
    return (h >>> 0).toString(36);
  }
  function safeJsonGet(k, def){ try{ var v = localStorage.getItem(k); return v ? JSON.parse(v) : def; }catch(e){ return def; } }
  function safeJsonSet(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }
  function logErr(e){
    try{
      var arr = window.__bmW9Errors = window.__bmW9Errors || [];
      if (arr.length < 24) arr.push(String((e && e.stack) || e).slice(0, 260));
    }catch(e2){}
  }

  /* ======================================================================
   * 1. 排序模式 / 持久化
   * ====================================================================== */
  var SORT_MODES = [
    { id:'default', label:'默认顺序', short:'默认', icon:'≡' },
    { id:'like',    label:'点赞最高', short:'点赞', icon:'♥' },
    { id:'triple',  label:'三连最高', short:'三连', icon:'✦' },
    { id:'coin',    label:'投币最高', short:'投币', icon:'●' },
    { id:'fav',     label:'收藏最高', short:'收藏', icon:'★' },
    { id:'view',    label:'播放量',   short:'播放', icon:'▶' },
    { id:'online',  label:'正在看',   short:'在看', icon:'◉' }
  ];
  var SORT_LABEL = {}, SORT_ICON = {}, SORT_METRICS = {};
  SORT_MODES.forEach(function(m){ SORT_LABEL[m.id] = m.label; SORT_ICON[m.id] = m.icon; if (m.id !== 'default') SORT_METRICS[m.id] = true; });
  function isStatMode(mode){ return !!SORT_METRICS[mode]; }

  var S = {
    sort: {},
    filter: {},
    selfMutating: false
  };
  (function loadSort(){
    var saved = safeJsonGet(LS_SORT, null);
    if (saved && typeof saved === 'object'){
      Object.keys(saved).forEach(function(k){ if (SORT_LABEL[saved[k]]) S.sort[k] = saved[k]; });
    }
  })();
  function persistSort(){ try{ safeJsonSet(LS_SORT, S.sort); }catch(e){} }
  function getSort(surfId){ return S.sort[surfId] || 'default'; }
  function getFilter(surfId){ return S.filter[surfId] || ''; }
  function parseFilter(txt){ return String(txt || '').trim().toLowerCase().split(/\s+/).filter(Boolean); }

  /* ======================================================================
   * 2. 懒加载统计层（/api/stat/<bvid>，缓存 + 并发≤2 + 批≤8 + 失败占位）
   * ====================================================================== */
  var statMem = new Map();          // bvid -> {status:'ok'|'fail', data, ts}
  var pendingKeys = new Set();      // 已入队/请求中的 bvid
  var statQ = [];                   // 等待队列
  var statInflight = 0;
  var statRoundIssued = 0;
  var statRoundTimer = 0;
  var statSaveTm = 0;
  var statVer = 0;
  var statApplyTm = 0;
  var reqStats = { issued: 0, ok: 0, fail: 0, maxInflight: 0, maxRound: 0, rounds: 0 };

  function normStat(j){
    function num(v){ var n = Number(v); return isFinite(n) ? n : 0; }
    var online = (j && j.online != null && j.online !== '') ? Number(j.online) : null;
    if (online != null && !isFinite(online)) online = null;
    return {
      view: num(j && j.view), like: num(j && j.like), coin: num(j && j.coin),
      favorite: num(j && j.favorite != null ? j.favorite : (j && j.fav)), share: num(j && j.share),
      danmaku: num(j && j.danmaku), reply: num(j && j.reply),
      online: online, my_like: !!(j && j.my_like), my_coin: num(j && j.my_coin), my_fav: !!(j && j.my_fav)
    };
  }
  function loadStatCache(){
    var raw = safeJsonGet(LS_STAT, null);
    if (!raw || typeof raw !== 'object') return;
    var now = Date.now(), n = 0;
    Object.keys(raw).forEach(function(k){
      var it = raw[k];
      if (!it || !it.ts || now - it.ts > STAT_TTL) return;
      if (n >= 500) return;
      n++;
      if (it.s === 1 && it.d) statMem.set(k, { status:'ok', data: it.d, ts: it.ts });
      else if (it.s === 2) statMem.set(k, { status:'fail', ts: it.ts });
    });
  }
  function saveStatCacheThrottled(){
    if (statSaveTm) return;
    statSaveTm = setTimeout(function(){
      statSaveTm = 0;
      try{
        var out = {}, n = 0;
        statMem.forEach(function(v, k){
          if (n >= 400) return;
          n++;
          if (v.status === 'ok') out[k] = { s: 1, ts: v.ts, d: v.data };
          else out[k] = { s: 2, ts: v.ts };
        });
        safeJsonSet(LS_STAT, out);
      }catch(e){}
    }, 600);
  }

  function requestStats(keys){
    var added = 0;
    (keys || []).forEach(function(k){
      k = normBvid(k);
      if (!k || statMem.has(k) || pendingKeys.has(k)) return;
      pendingKeys.add(k); statQ.push(k); added++;
    });
    if (added) pumpStats();
  }
  function scheduleRoundEnd(){
    if (statRoundTimer) return;
    statRoundTimer = setTimeout(function(){
      statRoundTimer = 0;
      statRoundIssued = 0;
      reqStats.rounds++;
      pumpStats();
    }, 70);
  }
  function pumpStats(){
    if (statRoundTimer) return;
    while (statInflight < STAT_CONC && statQ.length && statRoundIssued < STAT_BATCH){
      var k = statQ.shift();
      if (statMem.has(k)){ pendingKeys.delete(k); continue; }
      statInflight++; statRoundIssued++;
      reqStats.issued++;
      if (statInflight > reqStats.maxInflight) reqStats.maxInflight = statInflight;
      if (statRoundIssued > reqStats.maxRound) reqStats.maxRound = statRoundIssued;
      issueStat(k);
    }
    if (statInflight === 0){
      if (statQ.length) scheduleRoundEnd();
      else statRoundIssued = 0;
    }
  }
  function issueStat(k){
    var pr;
    try{
      pr = fetch('/api/stat/' + encodeURIComponent(k), { method:'GET', cache:'no-store' });
    }catch(e){
      pr = Promise.reject(e);
    }
    Promise.resolve(pr)
      .then(function(r){ return r.json(); })
      .then(function(j){
        if (j && j.ok){ statMem.set(k, { status:'ok', data: normStat(j), ts: Date.now() }); reqStats.ok++; }
        else { statMem.set(k, { status:'fail', ts: Date.now() }); reqStats.fail++; }
      })
      .catch(function(){
        statMem.set(k, { status:'fail', ts: Date.now() }); reqStats.fail++;
      })
      .then(function(){
        statInflight--; pendingKeys.delete(k);
        saveStatCacheThrottled();
        notifyStat();
        pumpStats();
      });
  }
  function notifyStat(){
    if (statApplyTm) { statVer++; return; }
    statVer++;
    statApplyTm = setTimeout(function(){
      statApplyTm = 0;
      for (var id in SURFS){
        if (!Object.prototype.hasOwnProperty.call(SURFS, id)) continue;
        try{
          var surf = SURFS[id];
          if (isStatMode(getSort(id))) applySurface(surf, true);
        }catch(e){ logErr(e); }
      }
    }, 45);
  }
  function numOrNull(obj, names){
    if (!obj) return null;
    for (var i = 0; i < names.length; i++){
      var v = obj[names[i]];
      if (v != null && v !== '' && isFinite(Number(v))) return Number(v);
    }
    return null;
  }
  function metricFromItem(info, mode){
    if (!info) return null;
    function field(names){
      var v = numOrNull(info, names);
      if (v == null && info.stat) v = numOrNull(info.stat, names);
      if (v == null && info.raw) v = numOrNull(info.raw, names);
      if (v == null && info.raw && info.raw.stat) v = numOrNull(info.raw.stat, names);
      return v;
    }
    if (mode === 'like') return field(['like', 'likes']);
    if (mode === 'coin') return field(['coin', 'coins']);
    if (mode === 'fav') return field(['favorite', 'fav', 'favorites']);
    if (mode === 'view') return field(['view', 'play', 'plays']);
    if (mode === 'online') return field(['online', 'watching']);
    if (mode === 'triple'){
      var lk = field(['like', 'likes']), cn = field(['coin', 'coins']), fv = field(['favorite', 'fav', 'favorites']);
      if (lk == null && cn == null && fv == null) return null;
      var sh = field(['share', 'shares']) || 0;
      return (lk || 0) + (cn || 0) * 2 + (fv || 0) * 3 + sh;
    }
    return null;
  }
  function metricFromStat(data, mode){
    if (!data) return null;
    if (mode === 'like') return data.like;
    if (mode === 'coin') return data.coin;
    if (mode === 'fav') return data.favorite;
    if (mode === 'view') return data.view;
    if (mode === 'online') return data.online != null ? data.online : null;
    if (mode === 'triple') return (data.like || 0) + (data.coin || 0) * 2 + (data.favorite || 0) * 3 + (data.share || 0);
    return null;
  }
  function getMetricForSurf(surf, info, mode, visible){
    if (!info) return { state:'none' };
    var key = info.key || info.bvid || '';
    var bvid = normBvid(info.bvid || key);
    if (!bvid) return { state:'none' };
    var c = statMem.get(bvid);
    if (c && c.status === 'ok'){
      var v = metricFromStat(c.data, mode);
      return v == null ? { state:'fail' } : { state:'ok', value:v };
    }
    if (c && c.status === 'fail') return { state:'fail' };
    var ev = metricFromItem(info, mode);
    if (ev != null) return { state:'ok', value:ev, pre:true };
    if (pendingKeys.has(bvid)) return { state:'loading' };
    if (visible && surf && surf.reqKeys && surf.reqKeys.size < STAT_BUDGET){
      surf.reqKeys.add(bvid);
      requestStats([bvid]);
      return { state:'loading' };
    }
    return { state:'none' };
  }
  function statDebug(){
    return {
      issued: reqStats.issued, ok: reqStats.ok, fail: reqStats.fail,
      maxInflight: reqStats.maxInflight, maxRound: reqStats.maxRound, rounds: reqStats.rounds,
      concLimit: STAT_CONC, batchLimit: STAT_BATCH, budget: STAT_BUDGET,
      queued: statQ.length, pending: pendingKeys.size, cache: statMem.size, ver: statVer
    };
  }

  /* ======================================================================
   * 3. 视频信息统一规整 / 标题索引（供仅能读到 DOM 标题的列表反查 BV 号）
   * ====================================================================== */
  var fetchTitleIndex = new Map();     // 规范标题 -> 归一化 info
  var localTitleMap = null, localTitleTs = 0, localTitleSize = -1;
  var byBvidMap = null, byBvidTs = 0, byBvidSize = -1;

  function normItem(raw){
    if (!raw || typeof raw !== 'object') return null;
    if (raw.__n && raw.key && raw.title) return raw;
    var key = String(raw.key || raw.bvid || '').trim();
    var bvid = String(raw.bvid || '').trim();
    if (key && !bvid) bvid = key.split('#')[0];
    if (!key && bvid) key = bvid;
    var extra = null;
    if (key || bvid){ try{ extra = findItemByKey(key) || findItemByKey(bvid); }catch(e){} }
    var title = String(raw.title || raw.name || '').trim() || (extra ? String(extra.title || '').trim() : '');
    var upper = String(raw.upper || raw.author || raw.uploader || '').trim() || (extra ? String(extra.upper || extra.author || '').trim() : '');
    var duration = 0;
    var dv = raw.duration != null ? raw.duration : (raw.dur != null ? raw.dur : (extra ? (extra.duration != null ? extra.duration : extra.dur) : 0));
    duration = Number(dv) || 0;
    var cover = normCover(raw.cover || raw.pic || (extra ? (extra.cover || extra.pic || '') : '') || '');
    var aid = Number(raw.aid || (extra && extra.aid) || 0) || 0;
    var mid = Number(raw.mid || (extra && extra.mid) || 0) || 0;
    var tname = String(raw.tname || raw.typename || (extra && (extra.tname || extra.typename)) || '');
    var view = numOrNull(raw, ['view', 'play', 'plays']);
    if (view == null && extra) view = numOrNull(extra, ['view', 'play', 'plays']);
    var like = numOrNull(raw, ['like', 'likes']); if (like == null && extra) like = numOrNull(extra, ['like']);
    var coin = numOrNull(raw, ['coin', 'coins']); if (coin == null && extra) coin = numOrNull(extra, ['coin']);
    var fav = numOrNull(raw, ['favorite', 'fav', 'favorites']); if (fav == null && extra) fav = numOrNull(extra, ['favorite', 'fav']);
    var online = numOrNull(raw, ['online', 'watching']); if (online == null && extra) online = numOrNull(extra, ['online', 'watching']);
    var stat = raw.stat || (extra && extra.stat) || null;
    return {
      __n: true, key: key, bvid: bvid, aid: aid, title: title || key || bvid, upper: upper,
      duration: duration, cover: cover, mid: mid, tname: tname,
      view: view, like: like, coin: coin, favorite: fav, online: online, stat: stat,
      raw: raw
    };
  }

  function rebuildBvidMap(){
    var M = window.__bmMain;
    byBvidMap = new Map(); byBvidTs = Date.now();
    if (!M || !M.byKey){ byBvidSize = -1; return; }
    byBvidSize = M.byKey.size;
    try{
      M.byKey.forEach(function(it, k){
        if (!it) return;
        var bv = String(it.bvid || String(it.key || k || '').split('#')[0] || '').trim();
        if (bv && !byBvidMap.has(bv)) byBvidMap.set(bv, it);
      });
    }catch(e){}
  }
  function findItemByKey(key){
    var M = window.__bmMain;
    if (!M || !M.byKey || !key) return null;
    try{
      var it = M.byKey.get(key);
      if (it) return it;
      var bv = normBvid(key);
      if (!bv) return null;
      var direct = M.byKey.get(bv);
      if (direct) return direct;
      var now = Date.now();
      if (!byBvidMap || now - byBvidTs > 4000 || byBvidSize !== M.byKey.size) rebuildBvidMap();
      return byBvidMap.get(bv) || null;
    }catch(e){ return null; }
  }
  function ensureLocalTitleMap(){
    var M = window.__bmMain;
    if (!M || !M.byKey) return;
    var now = Date.now();
    if (localTitleMap && now - localTitleTs < 4000 && localTitleSize === M.byKey.size) return;
    localTitleMap = new Map(); localTitleTs = now; localTitleSize = M.byKey.size;
    try{
      M.byKey.forEach(function(it){
        if (!it || !it.title) return;
        var nt = normTitle(it.title);
        if (nt && !localTitleMap.has(nt)) localTitleMap.set(nt, it);
      });
    }catch(e){}
  }
  function titleLookup(title){
    var nt = normTitle(title);
    if (!nt) return null;
    if (fetchTitleIndex.has(nt)) return fetchTitleIndex.get(nt);
    ensureLocalTitleMap();
    if (localTitleMap && localTitleMap.has(nt)) return localTitleMap.get(nt);
    return null;
  }
  function rememberItemRaw(x){
    if (!x || typeof x !== 'object') return false;
    var title = String(x.title || x.name || '').trim();
    var key = String(x.key || x.bvid || '').trim();
    if (!title || !key) return false;
    var nt = normTitle(title);
    if (!nt) return false;
    if (fetchTitleIndex.has(nt)) return false;
    var info = normItem(x);
    if (!info) return false;
    fetchTitleIndex.set(nt, info);
    return true;
  }
  function indexPayload(j){
    if (!j || typeof j !== 'object') return;
    var arr = [];
    try{
      ['items', 'videos', 'recent', 'top_tracks', 'ups'].forEach(function(k){
        if (Array.isArray(j[k])) j[k].forEach(function(x){ if (x && typeof x === 'object') arr.push(x); });
      });
      if (Array.isArray(j.lists)){
        j.lists.forEach(function(pl){ if (pl && Array.isArray(pl.tracks)) pl.tracks.forEach(function(t){ if (t && typeof t === 'object') arr.push(t); }); });
      }
      if (j.item && typeof j.item === 'object') arr.push(j.item);
    }catch(e){ return; }
    var added = 0;
    arr.forEach(function(x){ try{ if (rememberItemRaw(x)) added++; }catch(e){} });
    if (added) scheduleScan();
  }
  function installFetchIndex(){
    var orig = window.fetch;
    if (typeof orig !== 'function' || orig.__bm9Wrapped) return;
    var wrapped = function(input, init){
      var p = orig.apply(this, arguments);
      try{
        var url = String((input && input.url) || input || '');
        var want = /\/api\/playmodes\/playlist/.test(url) || /\/api\/playmodes\/recommend/.test(url) ||
                   /\/api\/playlog\b/.test(url) || /\/api\/search\/(online|videos|up_videos)/.test(url) ||
                   /\/api\/local_playlists\b/.test(url) || /\/api\/playmodes\/edit\b/.test(url);
        if (want && p && typeof p.then === 'function'){
          p.then(function(r){
            try{ r.clone().json().then(function(j){ try{ indexPayload(j); }catch(e){} }).catch(function(){}); }catch(e){}
          }).catch(function(){});
        }
      }catch(e){}
      return p;
    };
    wrapped.__bm9Wrapped = true;
    try{ window.fetch = wrapped; }catch(e){}
  }

  /* ======================================================================
   * 4. 本地歌单 / 喜欢歌单 / K歌·屏保 统一保存与添加逻辑（全部复用现有底层函数与接口）
   * ====================================================================== */
  var likedKeys = new Set();
  var likedSyncing = null;

  function getLpLists(){
    try{ if (window.__bmMain && Array.isArray(window.__bmMain.lpLists)) return window.__bmMain.lpLists; }catch(e){}
    try{ if (typeof lpLists !== 'undefined' && Array.isArray(lpLists)) return lpLists; }catch(e2){}
    return [];
  }
  var lpLoadDone = false, lpLoadP = null;
  function clickElSafe(el){
    try{ if (el && typeof el.click === 'function'){ el.click(); return true; } }catch(e){}
    return false;
  }
  function refreshLocalUi(){
    try{
      var pop = $('plMgrPop');
      if (!pop || pop.classList.contains('hidden')) return;
      var pane = $('plmPaneLocal');
      if (!pane || pane.classList.contains('hidden')) return;
      var tab = pop.querySelector('[data-plmtab="local"]');
      if (tab) clickElSafe(tab);
    }catch(e){}
  }
  function kickPlmQueueRender(){
    try{
      var pop = $('plMgrPop');
      if (!pop || pop.classList.contains('hidden')) return;
      var pane = $('plmPaneQueue');
      if (!pane || pane.classList.contains('hidden')) return;
      var tab = pop.querySelector('[data-plmtab="queue"]');
      if (tab) clickElSafe(tab);
    }catch(e){}
  }
  function loadLp(){
    var lists = getLpLists();
    if (lpLoadDone || lists.length > 0){ lpLoadDone = true; return Promise.resolve(lists); }
    if (lpLoadP) return lpLoadP;
    lpLoadP = fetch('/api/local_playlists', { cache:'no-store' })
      .then(function(r){ return r.json(); })
      .then(function(j){
        var cur = getLpLists();
        var incoming = (j && Array.isArray(j.lists)) ? j.lists : [];
        incoming.forEach(function(pl){
          if (pl && pl.id && !cur.some(function(x){ return x && x.id === pl.id; })) cur.push(pl);
        });
        lpLoadDone = true; lpLoadP = null;
        return cur;
      })
      .catch(function(){ lpLoadDone = true; lpLoadP = null; return getLpLists(); });
    return lpLoadP;
  }
  function lpFindSafe(id){
    if (!id) return null;
    var lists = getLpLists();
    for (var i = 0; i < lists.length; i++){ if (lists[i] && lists[i].id === id) return lists[i]; }
    return null;
  }
  function findLikedPl(){
    var lists = getLpLists();
    for (var i = 0; i < lists.length; i++){ var p = lists[i]; if (p && p.bmFixed === LIKED_FIXED) return p; }
    for (var j = 0; j < lists.length; j++){ var p2 = lists[j]; if (p2 && p2.name === LIKED_NAME) return p2; }
    return null;
  }
  function saveLpNow(){
    var lists = getLpLists();
    var handled = false;
    try{
      if (typeof window.saveLocalPlaylists === 'function'){ window.saveLocalPlaylists(); handled = true; }
    }catch(e){}
    if (!handled){
      try{ localStorage.setItem('bm_local_playlists', JSON.stringify(lists)); }catch(e2){}
      try{
        fetch('/api/local_playlists', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ lists: lists }), cache: 'no-store'
        }).catch(function(){});
      }catch(e3){}
    }
    refreshLocalUi();
    return true;
  }
  function addLpTracksSafe(pl, tracks){
    try{ if (typeof window.lpAddTracksTo === 'function') return Number(window.lpAddTracksTo(pl, tracks)) || 0; }catch(e){}
    if (!pl) return 0;
    if (!Array.isArray(pl.tracks)) pl.tracks = [];
    var seen = new Set(pl.tracks.map(function(t){ return String(t && t.key); }));
    var added = 0;
    (tracks || []).forEach(function(t){
      if (!t) return;
      var key = String(t.key || t.bvid || '').trim();
      var bvid = String(t.bvid || key.split('#')[0]).trim();
      if (!key || !bvid || seen.has(key)) return;
      seen.add(key);
      pl.tracks.push({ key:key, bvid:bvid, aid:Number(t.aid) || 0, title:String(t.title || key), cover:String(t.cover || ''), upper:String(t.upper || ''), duration:Number(t.duration) || 0 });
      added++;
    });
    if (added){ pl.updatedAt = Date.now(); saveLpNow(); }
    return added;
  }
  function createLpSafe(name, tracks){
    try{
      if (typeof window.createLocalPlaylist === 'function'){
        var pl = window.createLocalPlaylist(name, tracks || []);
        if (pl) return pl;
      }
    }catch(e){}
    var lists = getLpLists();
    var now = Date.now();
    var np = { id: 'lp_' + now.toString(36) + '_' + Math.random().toString(36).slice(2, 7), name: String(name || '本地歌单').slice(0, 60), createdAt: now, updatedAt: now, tracks: [] };
    lists.unshift(np);
    addLpTracksSafe(np, tracks || []);
    saveLpNow();
    return np;
  }

  async function ensureLikedPlaylist(){
    await loadLp();
    var pl = findLikedPl();
    if (!pl){
      pl = createLpSafe(LIKED_NAME, []);
      if (pl && !pl.bmFixed){
        try{ pl.bmFixed = LIKED_FIXED; saveLpNow(); }catch(e){}
      }
      return pl;
    }
    if (!pl.bmFixed){
      try{ pl.bmFixed = LIKED_FIXED; saveLpNow(); }catch(e){}
    }
    return pl;
  }
  async function syncLikedState(){
    if (likedSyncing) return likedSyncing;
    likedSyncing = (async function(){
      try{
        await loadLp();
        var pl = findLikedPl();
        var next = new Set();
        if (pl && Array.isArray(pl.tracks)){
          pl.tracks.forEach(function(t){
            if (!t) return;
            if (t.key) next.add(String(t.key));
            var bv = normBvid(t.bvid || t.key);
            if (bv) next.add(bv);
          });
        }
        likedKeys = next;
        syncLikedButtons();
      }catch(e){ logErr(e); }
      likedSyncing = null;
    })();
    return likedSyncing;
  }
  function isLikedInfo(info){
    if (!info) return false;
    var key = String(info.key || '');
    var bv = normBvid(info.bvid || key);
    return !!((key && likedKeys.has(key)) || (bv && likedKeys.has(bv)));
  }
  function syncLikedButtons(){
    try{
      var btns = document.querySelectorAll('[data-bm9-like]');
      for (var i = 0; i < btns.length; i++){
        var b = btns[i];
        var row = b.closest ? b.closest('[data-bm9-row]') : null;
        if (!row) continue;
        var key = row.getAttribute('data-bm9-key') || '';
        var bv = normBvid(row.getAttribute('data-bm9-bvid') || key);
        var on = !!((key && likedKeys.has(key)) || (bv && likedKeys.has(bv)));
        if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        var tip = on ? '已喜欢（点击取消喜欢）' : '喜欢：自动加入固定的「' + LIKED_NAME + '」歌单';
        if (b.title !== tip) b.title = tip;
      }
    }catch(e){ logErr(e); }
  }
  async function toggleLike(info, forceAdd){
    var t = normItem(info);
    if (!t || !(t.key || t.bvid)) return { ok:false, error:'缺少视频信息，无法加入喜欢歌单', msg:'缺少视频信息，无法加入喜欢歌单' };
    if (!t.key) t.key = t.bvid;
    if (!t.bvid) t.bvid = normBvid(t.key);
    var pl = await ensureLikedPlaylist();
    if (!pl) return { ok:false, error:'喜欢歌单创建失败', msg:'喜欢歌单创建失败' };
    if (!Array.isArray(pl.tracks)) pl.tracks = [];
    var idx = -1;
    for (var i = 0; i < pl.tracks.length; i++){
      var x = pl.tracks[i];
      if (!x) continue;
      if (String(x.key) === String(t.key) || (x.bvid && t.bvid && String(x.bvid) === String(t.bvid))){ idx = i; break; }
    }
    var res;
    if (idx >= 0 && !forceAdd){
      pl.tracks.splice(idx, 1);
      pl.updatedAt = Date.now();
      saveLpNow();
      res = { ok:true, added:false, liked:false, removed:true, playlist:pl.name, playlistId:pl.id, msg:'已取消喜欢' };
    } else if (idx < 0){
      var n = addLpTracksSafe(pl, [t]);
      res = { ok:true, added:n > 0, liked:true, playlist:pl.name, playlistId:pl.id, msg: n > 0 ? ('已加入喜欢歌单「' + pl.name + '」') : '这首歌已在喜欢歌单里了' };
    } else {
      res = { ok:true, added:false, liked:true, playlist:pl.name, playlistId:pl.id, msg:'已在喜欢歌单里了' };
    }
    await syncLikedState();
    scheduleScan();
    toast(res.msg);
    return res;
  }
  async function addToLocal(plId, track){
    await loadLp();
    var pl = lpFindSafe(plId);
    if (!pl) return { ok:false, error:'歌单不存在', msg:'歌单不存在' };
    var n = addLpTracksSafe(pl, [track]);
    await syncLikedState();
    scheduleScan();
    var msg = n > 0 ? ('已加入本地歌单「' + pl.name + '」') : ('这首歌已在「' + pl.name + '」里了');
    toast(msg);
    return { ok:true, added:n > 0, playlist:pl.name, playlistId:pl.id, msg:msg };
  }
  function kwCacheInvalidate(kind){
    try{ kwCache[kind] = null; kwCacheSig[kind] = ''; }catch(e){}
  }
  async function addToKw(kind, track){
    kind = (kind === 'wallpaper') ? 'wallpaper' : 'karaoke';
    var label = kind === 'karaoke' ? 'K歌歌单' : '屏保歌单';
    if (!track || !(track.key || track.bvid)) return { ok:false, error:'缺少视频信息', msg:'缺少视频信息' };
    var body = {
      kind: kind, action: 'add_items',
      items: [{
        key: track.key || track.bvid, bvid: track.bvid || normBvid(track.key), aid: Number(track.aid) || 0,
        title: track.title || track.key, upper: track.upper || '', duration: Number(track.duration) || 0, cover: track.cover || ''
      }]
    };
    try{
      var r = await fetch('/api/playmodes/edit', { method:'POST', headers:{ 'Content-Type':'application/json' }, body: JSON.stringify(body), cache:'no-store' });
      var j = await r.json().catch(function(){ return {}; });
      if (j && j.ok !== false && r.ok !== false){
        kwCacheInvalidate(kind);
        try{ if (window.__bmW3Kw && typeof window.__bmW3Kw.refresh === 'function') window.__bmW3Kw.refresh(); }catch(e){}
        setTimeout(function(){ scheduleScan(); }, 90);
        var msg = (j && j.msg) || ('已加入' + label);
        toast(msg);
        return { ok:true, added: j.added !== 0, kind:kind, msg:msg, response:j };
      }
      var err = (j && (j.error || j.msg)) || '加入失败';
      toast('加入' + label + '失败：' + err);
      return { ok:false, error:err, msg:err };
    }catch(e){
      var er = '网络异常：' + ((e && e.message) || e);
      toast('加入' + label + '失败：' + er);
      return { ok:false, error:er, msg:er };
    }
  }
  async function doAdd(info, target){
    var t = normItem(info);
    if (!t || !(t.bvid || t.key)) return { ok:false, error:'缺少视频信息，无法加入歌单', msg:'缺少视频信息，无法加入歌单' };
    var track = { key:t.key || t.bvid, bvid:t.bvid || normBvid(t.key), aid:t.aid || 0, title:t.title || t.key, cover:t.cover || '', upper:t.upper || '', duration:t.duration || 0 };
    if (target === 'liked') return toggleLike(t, true);
    if (target === 'karaoke' || target === 'wallpaper') return addToKw(target, track);
    if (target && target.indexOf('lp:') === 0) return addToLocal(target.slice(3), track);
    if (target === '__new__') return { ok:true, needName:true };
    return { ok:false, error:'未知目标', msg:'未知目标' };
  }
  async function createAndAddNew(name){
    var t = (ADDPOP && ADDPOP.info) ? normItem(ADDPOP.info) : null;
    if (!t || !(t.bvid || t.key)) return { ok:false, error:'缺少视频信息', msg:'缺少视频信息' };
    var nm = String(name || '').trim();
    if (!nm){ toast('请输入新歌单名称'); return { ok:false, error:'名称不能为空', msg:'名称不能为空' }; }
    await loadLp();
    var pl = createLpSafe(nm, [t]);
    await syncLikedState();
    scheduleScan();
    var msg = '已新建歌单「' + String(pl.name || nm) + '」并加入《' + String(t.title || '').slice(0, 16) + '》';
    toast(msg);
    return { ok:true, added:true, playlist: pl.name, playlistId: pl.id, msg:msg };
  }

  /* ======================================================================
   * 5. 统一列表表面（Surface）注册 + 行增强 + 排序/筛选应用
   * ====================================================================== */
  var SURFS = {};
  var scanTimer = 0;
  var mo = null;
  var lastPlmQArgs = null;
  var plmOrigBox = null;
  var lastKwActive = 'karaoke';
  var kwCache = { karaoke: null, wallpaper: null };
  var kwCacheSig = { karaoke: '', wallpaper: '' };
  var kwLoading = { karaoke: null, wallpaper: null };
  var kwRestoring = false;

  function getSearchInsts(){
    try{ if (typeof hpSearchInsts !== 'undefined' && hpSearchInsts) return hpSearchInsts; }catch(e){}
    return [];
  }
  function getActiveTab(){
    try{
      var th = $('tabHistory');
      if (th && th.classList.contains('active')) return 'history';
      var tq = $('tabQueue');
      if (tq && tq.classList.contains('active')) return 'queue';
    }catch(e){}
    try{ if (typeof activeTab !== 'undefined' && activeTab) return String(activeTab); }catch(e2){}
    return 'queue';
  }
  function getPlmQSearchArr(){
    try{ if (typeof plmQSearchArr !== 'undefined' && plmQSearchArr) return plmQSearchArr; }catch(e){}
    return [];
  }
  function getPlmLpSearchArr(){
    try{ if (typeof plmLpSearchArr !== 'undefined' && plmLpSearchArr) return plmLpSearchArr; }catch(e){}
    return [];
  }
  function getLocalPl(){
    var id = '';
    try{ if (typeof plmSelId !== 'undefined' && plmSelId) id = String(plmSelId); }catch(e){}
    var sel = $('plmLpSelect');
    if (!id && sel && sel.value) id = sel.value;
    var pl = id ? lpFindSafe(id) : null;
    if (!pl) pl = getLpLists()[0] || null;
    return pl;
  }
  function kwActiveKind(){
    try{
      var W3 = window.__bmW3Kw;
      if (W3 && typeof W3.state === 'function'){
        var st = W3.state();
        if (st && st.activeKind) return st.activeKind === 'wallpaper' ? 'wallpaper' : 'karaoke';
      }
    }catch(e){}
    var pw = $('kwPaneWall');
    if (pw && !pw.hidden) return 'wallpaper';
    return 'karaoke';
  }
  function kwActiveSurface(){ return kwActiveKind() === 'wallpaper' ? 'kw-wall' : 'kw-kara'; }
  function queueActiveSurface(){ return getActiveTab() === 'history' ? 'history-main' : 'queue-main'; }

  function statSel(sel){ return function(row){ try{ return row.querySelector(sel); }catch(e){ return null; } }; }
  function insertInto(sel){
    return function(row, bar){
      var box = row.querySelector(sel);
      if (box) box.appendChild(bar); else row.appendChild(bar);
    };
  }

  function domFields(row, surf){
    var tEl = row.querySelector(surf.titleSel || '.bm9-t');
    var sEl = row.querySelector(surf.subSel || '.bm9-sub');
    var title = tEl ? String(tEl.textContent || '').trim() : '';
    var sub = sEl ? String(sEl.textContent || '').trim() : '';
    if (sEl && sEl.querySelector('.bm9-stat')){
      try{
        var cl = sEl.cloneNode(true);
        var stn = cl.querySelector('.bm9-stat');
        if (stn && stn.parentNode) stn.parentNode.removeChild(stn);
        sub = String(cl.textContent || '').trim();
      }catch(e){}
    }
    var upper = '', dur = 0;
    var parts = sub.split(/[·|]/);
    var p0 = (parts[0] || '').trim();
    if (p0) upper = p0;
    var dm = sub.match(/(\d{1,2}:\d{2}(?::\d{2})?)/);
    if (dm){
      var seg = dm[1].split(':').map(Number);
      dur = seg.length === 3 ? seg[0] * 3600 + seg[1] * 60 + seg[2] : seg[0] * 60 + seg[1];
    }
    var img = row.querySelector('img');
    var cover = img ? String(img.getAttribute('src') || '') : '';
    return { title:title, upper:upper, duration:dur, cover:cover };
  }
  function infoFromDom(surf, row){
    var d = domFields(row, surf);
    if (!d.title) return null;
    var found = null;
    try{ found = titleLookup(d.title); }catch(e){}
    if (found){
      var info = normItem(found);
      if (info){
        if (!info.title) info.title = d.title;
        if (!info.upper) info.upper = d.upper;
        if (!info.duration) info.duration = d.duration;
        if (!info.cover) info.cover = d.cover;
        if (!info.key && d.bvid) info.key = d.bvid;
        return info;
      }
    }
    return { title:d.title, upper:d.upper, duration:d.duration, cover:d.cover };
  }
  function searchInstFor(kind){
    var boxId = kind === 'top' ? 'topSearchDrop' : 'fxsSearchRes';
    var insts = getSearchInsts();
    for (var i = 0; i < insts.length; i++){
      var x = insts[i];
      if (x && x.box && x.box.id === boxId) return x;
    }
    for (var j = 0; j < insts.length; j++){
      var y = insts[j];
      if (y && ((kind === 'dock' && y.isDock) || (kind === 'top' && !y.isDock && (y.kind || 'top') === 'top'))) return y;
    }
    return null;
  }
  function searchItemOf(row, kind){
    var inst = searchInstFor(kind);
    var idx = parseInt(row.getAttribute('data-i'), 10);
    var cmd = row.getAttribute('data-cmd') || '';
    if (inst && inst.st && isFinite(idx)){
      var v = null;
      if (cmd === 'playrow') v = (inst.st.videos || [])[idx];
      else if (cmd === 'lplayrow') v = (inst.st.localItems || [])[idx];
      if (v) return v;
    }
    return infoFromDom(SURFS[kind === 'top' ? 'search-top' : 'search-dock'], row);
  }

  function buildSurfaces(){
    /* ---- 搜索栏结果（顶栏 + 全屏 Dock 小搜索栏） ---- */
    SURFS['search-top'] = {
      id:'search-top', label:'顶栏搜索结果', sortable:true,
      root:function(){ return $('topSearchDrop'); }, rowSel:'.sr-row',
      titleSel:'.sr-t', subSel:'.sr-s',
      itemOf:function(row){ return searchItemOf(row, 'top'); },
      statHost:statSel('.sr-s'), insertActions:insertInto('.sr-acts')
    };
    SURFS['search-dock'] = {
      id:'search-dock', label:'全屏搜索栏结果', sortable:true,
      root:function(){ return $('fxsSearchRes'); }, rowSel:'.sr-row',
      titleSel:'.sr-t', subSel:'.sr-s',
      itemOf:function(row){ return searchItemOf(row, 'dock'); },
      statHost:statSel('.sr-s'), insertActions:insertInto('.sr-acts')
    };

    /* ---- UP 主 / 分区弹窗（旧弹窗兜底增强；主入口已路由到统一弹层） ---- */
    SURFS['up-exp'] = {
      id:'up-exp', label:'UP主/分区弹窗', sortable:true,
      root:function(){ return $('bmMetaExpPop'); }, rowSel:'.bme-row',
      titleSel:'.bme-t', subSel:'.bme-s',
      itemOf:function(row){
        var bv = row.getAttribute('data-bv') || '';
        var d = domFields(row, SURFS['up-exp']);
        var base = bv ? (findItemByKey(bv) || null) : null;
        var raw = {};
        if (base){ for (var k in base){ if (Object.prototype.hasOwnProperty.call(base, k)) raw[k] = base[k]; } }
        raw.title = raw.title || d.title || '';
        raw.upper = raw.upper || d.upper || '';
        raw.duration = raw.duration || d.duration || 0;
        raw.cover = raw.cover || d.cover || '';
        raw.bvid = bv || raw.bvid || '';
        raw.key = raw.key || raw.bvid;
        return raw;
      },
      statHost:statSel('.bme-s'),
      insertActions:function(row, bar){
        var b = row.querySelector('.bme-row-btn');
        if (b && b.parentNode === row) row.insertBefore(bar, b); else row.appendChild(bar);
      }
    };

    /* ---- 播放列表管理面板：当前队列（虚拟列表增强 + 排序筛选时接管） ---- */
    SURFS['plm-queue'] = {
      id:'plm-queue', label:'当前队列', sortable:true,
      root:function(){ return $('plmQList'); }, rowSel:'.plm-row.pm-vrow',
      titleSel:'.plm-t', subSel:'.plm-s',
      itemOf:function(row){
        var rk = row.getAttribute('data-rkey') || '';
        var key = rk.indexOf('|') >= 0 ? rk.slice(rk.indexOf('|') + 1) : '';
        if (!key) key = row.getAttribute('data-skey') || '';
        var it = null;
        try{ if (lastPlmQArgs && lastPlmQArgs.byKey){
          it = lastPlmQArgs.byKey.get(key);
          if (!it){ var bv = normBvid(key); lastPlmQArgs.byKey.forEach(function(o, k){ if (!it && o && (o.bvid === bv || String(k).split('#')[0] === bv)) it = o; }); }
        } }catch(e){}
        if (!it) it = findItemByKey(key);
        if (it){ var raw = {}; for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; } raw.key = key || it.key; if (!raw.bvid) raw.bvid = normBvid(raw.key); return raw; }
        return infoFromDom(SURFS['plm-queue'], row);
      },
      statHost:statSel('.plm-s'), insertActions:insertInto('.plm-acts')
    };

    /* ---- 播放列表管理面板：本地歌单明细 ---- */
    SURFS['plm-local'] = {
      id:'plm-local', label:'本地歌单', sortable:true,
      root:function(){ return $('plmLpDetail'); }, rowSel:'.plm-row[data-lp-row]',
      titleSel:'.plm-t', subSel:'.plm-s',
      itemOf:function(row){
        var pl = getLocalPl();
        var i = parseInt(row.getAttribute('data-lp-row'), 10);
        if (pl && Array.isArray(pl.tracks) && isFinite(i) && pl.tracks[i]){
          var t = pl.tracks[i];
          return { key:t.key, bvid:t.bvid || normBvid(t.key), aid:t.aid || 0, title:t.title || t.key, upper:t.upper || '', duration:t.duration || 0, cover:t.cover || '' };
        }
        return infoFromDom(SURFS['plm-local'], row);
      },
      statHost:statSel('.plm-s'), insertActions:insertInto('.plm-acts')
    };

    /* ---- 播放列表管理面板：搜索加歌结果（小列表，仅统一动作簇） ---- */
    SURFS['plm-addq'] = {
      id:'plm-addq', label:'队列加歌搜索', sortable:false, actions:true,
      root:function(){ return $('plmQAddRes'); }, rowSel:'.plm-row',
      titleSel:'.plm-t', subSel:'.plm-s',
      itemOf:function(row){
        var b = row.querySelector('[data-qa-add],[data-qa-next]');
        var attr = b ? (b.getAttribute('data-qa-add') || b.getAttribute('data-qa-next')) : '';
        var idx = parseInt(attr, 10);
        var arr = getPlmQSearchArr();
        if (isFinite(idx) && arr[idx]) return arr[idx];
        return infoFromDom(SURFS['plm-addq'], row);
      },
      statHost:statSel('.plm-s'), insertActions:insertInto('.plm-acts')
    };
    SURFS['plm-addlp'] = {
      id:'plm-addlp', label:'本地歌单加歌搜索', sortable:false, actions:true,
      root:function(){ return $('plmLpAddRes'); }, rowSel:'.plm-row',
      titleSel:'.plm-t', subSel:'.plm-s',
      itemOf:function(row){
        var b = row.querySelector('[data-la-add]');
        var idx = parseInt(b ? b.getAttribute('data-la-add') : '', 10);
        var arr = getPlmLpSearchArr();
        if (isFinite(idx) && arr[idx]) return arr[idx];
        return infoFromDom(SURFS['plm-addlp'], row);
      },
      statHost:statSel('.plm-s'), insertActions:insertInto('.plm-acts')
    };

    /* ---- 主界面队列 / 最近播放历史（.upnext 被某些布局隐藏时也能正常工作） ---- */
    SURFS['queue-main'] = {
      id:'queue-main', label:'当前歌单', sortable:true,
      root:function(){ return $('queueList'); }, rowSel:'.qrow[data-i]',
      titleSel:'.qtitle', subSel:'.qsub',
      itemOf:function(row){
        var i = parseInt(row.getAttribute('data-i'), 10);
        var M = window.__bmMain;
        var q = M && M.queue;
        var key = (q && isFinite(i)) ? q[i] : '';
        var it = key ? findItemByKey(key) : null;
        if (it){ var raw = {}; for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; } raw.key = key || it.key; return raw; }
        return infoFromDom(SURFS['queue-main'], row);
      },
      statHost:statSel('.qsub'), insertActions:insertInto('.q-acts')
    };
    SURFS['history-main'] = {
      id:'history-main', label:'最近播放', sortable:true,
      root:function(){ return $('queueList'); }, rowSel:'.qrow[data-key]',
      titleSel:'.qtitle', subSel:'.qsub',
      itemOf:function(row){
        var key = row.getAttribute('data-key') || '';
        var it = key ? findItemByKey(key) : null;
        if (it){ var raw = {}; for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; } raw.key = key || it.key; return raw; }
        return infoFromDom(SURFS['history-main'], row);
      },
      statHost:statSel('.qsub'), insertActions:function(row, bar){ row.appendChild(bar); }
    };

    /* ---- 全屏播放列表抽屉 ---- */
    SURFS['fxd'] = {
      id:'fxd', label:'全屏播放列表', sortable:true,
      root:function(){ return $('fxdList'); }, rowSel:'.fxd-row',
      titleSel:'.fxd-t', subSel:'.fxd-s',
      itemOf:function(row){
        var qi = parseInt(row.getAttribute('data-qi'), 10);
        var M = window.__bmMain;
        var q = M && M.queue;
        var key = (q && isFinite(qi)) ? q[qi] : '';
        var it = key ? findItemByKey(key) : null;
        if (it){ var raw = {}; for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; } raw.key = key || it.key; return raw; }
        return infoFromDom(SURFS['fxd'], row);
      },
      statHost:statSel('.fxd-s'), insertActions:insertInto('.fxd-acts')
    };

    /* ---- 全屏/模式内嵌队列（虚拟窗口，只追加统一动作簇） ---- */
    SURFS['psq'] = {
      id:'psq', label:'模式队列', sortable:false, actions:true,
      root:function(){ return $('psqList'); }, rowSel:'.psq-row',
      titleSel:'.psq-t', subSel:'.psq-meta',
      itemOf:function(row){
        var rk = row.getAttribute('data-rkey') || '';
        var key = rk.indexOf('|') >= 0 ? rk.slice(rk.indexOf('|') + 1) : '';
        var it = key ? findItemByKey(key) : null;
        if (it){ var raw = {}; for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; } raw.key = key || it.key; return raw; }
        return infoFromDom(SURFS['psq'], row);
      },
      statHost:statSel('.psq-meta'), insertActions:function(row, bar){ row.appendChild(bar); }
    };

    /* ---- K歌 / 屏保歌单（侧栏管理区；排序/筛选激活时接管为完整统一列表） ---- */
    SURFS['kw-kara'] = {
      id:'kw-kara', label:'K歌歌单', sortable:true,
      root:function(){ return $('kwListKara'); }, rowSel:'.kw-row',
      titleSel:'.kw-t', subSel:'.kw-s',
      itemOf:function(row){ return kwItemOf(row, 'karaoke'); },
      statHost:statSel('.kw-s'),
      insertActions:function(row, bar){ var x = row.querySelector('.kw-x'); if (x && x.parentNode === row) row.insertBefore(bar, x); else row.appendChild(bar); }
    };
    SURFS['kw-wall'] = {
      id:'kw-wall', label:'屏保歌单', sortable:true,
      root:function(){ return $('kwListWall'); }, rowSel:'.kw-row',
      titleSel:'.kw-t', subSel:'.kw-s',
      itemOf:function(row){ return kwItemOf(row, 'wallpaper'); },
      statHost:statSel('.kw-s'),
      insertActions:function(row, bar){ var x = row.querySelector('.kw-x'); if (x && x.parentNode === row) row.insertBefore(bar, x); else row.appendChild(bar); }
    };

    /* ---- 歌单管理弹窗内：联想推荐 / 搜索候选 / 当前歌单曲目 ---- */
    SURFS['pm-rec'] = {
      id:'pm-rec', label:'联想推荐', sortable:true,
      root:function(){ return $('pmRecList'); }, rowSel:'.pmm-row',
      titleSel:'.pmm-t', subSel:'.pmm-s',
      itemOf:function(row){ return infoFromDom(SURFS['pm-rec'], row); },
      statHost:statSel('.pmm-s'), insertActions:insertInto('.pmm-acts')
    };
    SURFS['pm-search'] = {
      id:'pm-search', label:'搜索候选', sortable:true,
      root:function(){ return $('pmSearchRes'); }, rowSel:'.pmm-row',
      titleSel:'.pmm-t', subSel:'.pmm-s',
      itemOf:function(row){ return infoFromDom(SURFS['pm-search'], row); },
      statHost:statSel('.pmm-s'), insertActions:insertInto('.pmm-acts')
    };
    SURFS['pm-cur'] = {
      id:'pm-cur', label:'歌单曲目', sortable:true,
      root:function(){ return $('pmCurList'); }, rowSel:'.pmm-row',
      titleSel:'.pmm-t', subSel:'.pmm-s',
      itemOf:function(row){ return infoFromDom(SURFS['pm-cur'], row); },
      statHost:statSel('.pmm-s'), insertActions:insertInto('.pmm-acts')
    };

    /* ---- 足迹：最近常听 / 最常听 Top（快照/历史） ---- */
    SURFS['fp-recent'] = {
      id:'fp-recent', label:'最近常听', sortable:true,
      root:function(){ return $('fpRecentRows'); }, rowSel:'.fp-row',
      titleSel:'.fp-t', subSel:'.fp-u',
      itemOf:function(row){ return infoFromDom(SURFS['fp-recent'], row); },
      statHost:statSel('.fp-u'), insertActions:function(row, bar){ row.appendChild(bar); }
    };
    SURFS['fp-top'] = {
      id:'fp-top', label:'最常听Top', sortable:true,
      root:function(){ return $('fpTopTracksBox'); }, rowSel:'.fp-row',
      titleSel:'.fp-t', subSel:'.fp-u',
      itemOf:function(row){ return infoFromDom(SURFS['fp-top'], row); },
      statHost:statSel('.fp-u'), insertActions:function(row, bar){ row.appendChild(bar); }
    };

    /* ---- 唯一统一弹层 ---- */
    SURFS['unified'] = {
      id:'unified', label:'统一列表', sortable:true,
      root:function(){ return $('bm9List'); }, rowSel:'.bm9-row',
      titleSel:'.bm9-t', subSel:'.bm9-sub',
      itemOf:function(row){ return row.__bm9Info || null; },
      statHost:statSel('.bm9-sub'),
      insertActions:function(row, bar){ var b = row.querySelector('.bm9-row-btn'); if (b && b.parentNode === row) row.insertBefore(bar, b); else row.appendChild(bar); }
    };
  }
  function kwItemOf(row, kind){
    var key = row.getAttribute('data-kw-key') || '';
    var it = null;
    try{
      var W3 = window.__bmW3Kw;
      var items = (W3 && typeof W3.getItems === 'function') ? (W3.getItems(kind) || []) : [];
      for (var i = 0; i < items.length; i++){ if (String(items[i] && items[i].key) === key){ it = items[i]; break; } }
    }catch(e){}
    if (!it && kwCache[kind] && Array.isArray(kwCache[kind].items)){
      var arr = kwCache[kind].items;
      for (var j = 0; j < arr.length; j++){ if (String(arr[j] && (arr[j].key || arr[j].bvid)) === key){ it = arr[j]; break; } }
    }
    if (!it) it = findItemByKey(key);
    if (it){
      var raw = {};
      for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; }
      raw.key = String(raw.key || key);
      if (!raw.bvid) raw.bvid = normBvid(raw.key);
      return raw;
    }
    return infoFromDom(SURFS['kw-' + (kind === 'wallpaper' ? 'wall' : 'kara')], row);
  }

  /* ---------------- 行增强：动作簇 / 统计占位 ---------------- */
  function ensureActions(surf, row, info){
    if (surf.actions === false) return;
    var bar = row.querySelector('.bm9-actbar');
    if (!bar){
      bar = document.createElement('span');
      bar.className = 'bm9-actbar';
      bar.innerHTML = '<button type="button" class="bm9-ab bm9-like" data-bm9-like="1" title="喜欢：自动加入固定的喜欢歌单">♥</button>'
        + '<button type="button" class="bm9-ab bm9-plus" data-bm9-plus="1" title="加入歌单：K歌 / 屏保 / 本地歌单 / 新建">＋</button>';
      try{ surf.insertActions(row, bar); }catch(e){ row.appendChild(bar); }
    }
    updateLikeBtn(row, bar);
  }
  function updateLikeBtn(row, bar){
    var b = bar ? bar.querySelector('.bm9-like') : (row ? row.querySelector('.bm9-like') : null);
    if (!b) return;
    var key = row.getAttribute('data-bm9-key') || '';
    var bv = normBvid(row.getAttribute('data-bm9-bvid') || key);
    var on = !!((key && likedKeys.has(key)) || (bv && likedKeys.has(bv)));
    if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
    var tip = on ? '已喜欢（点击取消喜欢）' : '喜欢：自动加入固定的「' + LIKED_NAME + '」歌单';
    if (b.title !== tip) b.title = tip;
    var pb = bar ? bar.querySelector('.bm9-plus') : null;
    if (pb && !pb.title) pb.title = '加入歌单：K歌 / 屏保 / 本地歌单 / 新建';
  }
  function annotateRow(surf, row, domIdx){
    var info = row.__bm9Info || null;
    if (!info && typeof surf.itemOf === 'function'){
      try{ info = surf.itemOf(row, surf); }catch(e){ info = null; }
    }
    if (info && !info.__n){ try{ info = normItem(info); }catch(e){} }
    if (info) row.__bm9Info = info; else row.__bm9Info = null;
    row.setAttribute('data-bm9-row', surf.id);
    if (!row.hasAttribute('data-bm9-ord')) row.setAttribute('data-bm9-ord', String(domIdx));
    if (info){
      var key = String(info.key || info.bvid || '');
      var bv = String(info.bvid || normBvid(key));
      row.setAttribute('data-bm9-key', key);
      row.setAttribute('data-bm9-bvid', bv);
    } else {
      if (!row.hasAttribute('data-bm9-key')) row.setAttribute('data-bm9-key', '');
      if (!row.hasAttribute('data-bm9-bvid')) row.setAttribute('data-bm9-bvid', '');
    }
    if (!row.classList.contains('bm9-rowx')) row.classList.add('bm9-rowx');
    ensureActions(surf, row, info);
  }
  function retryRowInfo(surf, row){
    if (typeof surf.itemOf !== 'function') return;
    var info = null;
    try{ info = surf.itemOf(row, surf); }catch(e){ info = null; }
    if (!info) return;
    if (!info.__n){ try{ info = normItem(info); }catch(e){} }
    if (!info) return;
    row.__bm9Info = info;
    var key = String(info.key || info.bvid || '');
    if (!key) return;
    row.setAttribute('data-bm9-key', key);
    row.setAttribute('data-bm9-bvid', String(info.bvid || normBvid(key)));
    ensureActions(surf, row, info);
    var bar = row.querySelector('.bm9-actbar');
    if (bar) updateLikeBtn(row, bar);
  }
  function updateRowStat(surf, row, metric, mode){
    var host = null;
    if (typeof surf.statHost === 'function'){ try{ host = surf.statHost(row); }catch(e){ host = null; } }
    if (!host) return;
    var el = host.querySelector('.bm9-stat');
    if (!isStatMode(mode)){
      if (el) el.style.display = 'none';
      return;
    }
    if (!el){
      el = document.createElement('span');
      el.className = 'bm9-stat';
      el.textContent = '…';
      host.appendChild(el);
    }
    var state = metric ? metric.state : 'none';
    var txt, cls, tip;
    if (state === 'ok'){
      txt = SORT_ICON[mode] + ' ' + fmtN(metric.value);
      cls = 'ok'; tip = SORT_LABEL[mode] + '：' + metric.value;
    } else if (state === 'loading'){
      txt = '…'; cls = 'loading'; tip = '正在按需加载统计（/api/stat 懒加载）…';
    } else if (state === 'fail'){
      txt = '—'; cls = 'fail'; tip = '统计加载失败（失败占位）';
    } else {
      txt = '—'; cls = 'fail'; tip = '暂未加载统计（超出自动懒加载预算或缺少 BV 号，占位）';
    }
    var st = txt + '|' + cls;
    if (el.getAttribute('data-bm9-st') !== st){
      el.setAttribute('data-bm9-st', st);
      el.textContent = txt;
      el.title = tip;
    }
    var cn = 'bm9-stat ' + cls;
    if (el.className !== cn) el.className = cn;
    if (el.style.display === 'none') el.style.display = '';
  }

  /* ---------------- 通用 DOM 表面应用：注解 + 筛选 + 排序 + 统计占位 ---------------- */
  function getRows(surf, root){
    var list = [];
    if (!root || !root.querySelectorAll) return list;
    var nodes = root.querySelectorAll(surf.rowSel);
    for (var i = 0; i < nodes.length; i++) list.push(nodes[i]);
    return list;
  }
  function hashRows(rows){
    var h = 5381;
    for (var i = 0; i < rows.length; i++){
      var k = rows[i].getAttribute('data-bm9-key') || '';
      for (var j = 0; j < k.length; j++) h = ((h << 5) + h + k.charCodeAt(j)) | 0;
      h = ((h << 5) + h + 124) | 0;
    }
    return (h >>> 0).toString(36);
  }
  function makeSig(surf, rows, mode, filter, statKey){
    return surf.id + '|' + rows.length + '|' + hashRows(rows) + '|' + mode + '|' + filter + '|' + statKey;
  }
  function computeSig(surf, root, mode, filter, statKey){
    var rows = getRows(surf, root);
    return makeSig(surf, rows, mode, filter, statKey);
  }
  function toggleRowHidden(row, hide){
    if (hide){
      if (row.style.getPropertyValue('display') !== 'none' || row.style.getPropertyPriority('display') !== 'important'){
        row.style.setProperty('display', 'none', 'important');
      }
      if (!row.classList.contains('bm9-hidden')) row.classList.add('bm9-hidden');
    } else {
      if (row.style.getPropertyValue('display') === 'none' && row.style.getPropertyPriority('display') === 'important'){
        row.style.removeProperty('display');
      }
      if (row.classList.contains('bm9-hidden')) row.classList.remove('bm9-hidden');
    }
  }
  function rowHay(row){
    var info = row.__bm9Info || null;
    if (info && (info.title || info.upper || info.tname)){
      return ((info.title || '') + ' ' + (info.upper || '') + ' ' + (info.tname || '')).toLowerCase();
    }
    return String(row.textContent || '').toLowerCase();
  }
  function matchRow(row, toks){
    if (!toks || !toks.length) return true;
    var hay = rowHay(row);
    for (var i = 0; i < toks.length; i++){ if (hay.indexOf(toks[i]) < 0) return false; }
    return true;
  }
  function reorderRows(sorted){
    if (!sorted || sorted.length < 2) return;
    var parent = sorted[0].parentNode;
    if (!parent) return;
    for (var i = 1; i < sorted.length; i++){ if (sorted[i].parentNode !== parent) return; }
    var cur = [];
    var ch = parent.children;
    for (var c = 0; c < ch.length; c++){ if (sorted.indexOf(ch[c]) >= 0) cur.push(ch[c]); }
    if (cur.length === sorted.length){
      var same = true;
      for (var s = 0; s < sorted.length; s++){ if (cur[s] !== sorted[s]){ same = false; break; } }
      if (same) return;
    }
    var lastDom = cur[cur.length - 1] || sorted[sorted.length - 1];
    var anchor = lastDom.nextSibling;
    for (var k = 0; k < sorted.length; k++){
      parent.insertBefore(sorted[k], anchor);
    }
  }
  function computeMetrics(surf, rows, mode){
    var root = null;
    try{ root = typeof surf.root === 'function' ? surf.root() : surf.root; }catch(e){}
    var visible = isVisible(root);
    if (!surf.reqKeys) surf.reqKeys = new Set();
    var present = {};
    rows.forEach(function(r){
      var info = r.__bm9Info || {};
      var bv = normBvid(info.bvid || info.key || '');
      if (bv) present[bv] = 1;
    });
    var drop = [];
    surf.reqKeys.forEach(function(bv){ if (!present[bv]) drop.push(bv); });
    drop.forEach(function(bv){ surf.reqKeys.delete(bv); });
    var map = new Map();
    rows.forEach(function(r){
      map.set(r, getMetricForSurf(surf, r.__bm9Info, mode, visible));
    });
    return map;
  }
  function genericApply(surf, force){
    var root = null;
    try{ root = typeof surf.root === 'function' ? surf.root() : surf.root; }catch(e){ root = null; }
    if (!root || !root.isConnected) return false;
    var rows = getRows(surf, root);
    if (!rows.length){
      surf.sig = '';
      ensureBar(surf);
      return false;
    }
    var mode = getSort(surf.id), filter = getFilter(surf.id);
    var statKey = isStatMode(mode) ? statVer : 0;
    var needAnn = false;
    for (var i = 0; i < rows.length; i++){
      var rr = rows[i];
      if (rr.getAttribute('data-bm9-row') !== surf.id){ needAnn = true; break; }
      if (!rr.getAttribute('data-bm9-key') && (rr.__bm9Try || 0) < 6){ needAnn = true; break; }
    }
    var sig = makeSig(surf, rows, mode, filter, statKey);
    if (!force && !needAnn && sig === surf.sig){ ensureBar(surf); return false; }
    S.selfMutating = true;
    try{
      for (var j = 0; j < rows.length; j++){
        var row = rows[j];
        if (row.getAttribute('data-bm9-row') !== surf.id){
          annotateRow(surf, row, j);
        } else {
          if (!row.getAttribute('data-bm9-key') && (row.__bm9Try || 0) < 6){
            row.__bm9Try = (row.__bm9Try || 0) + 1;
            retryRowInfo(surf, row);
          } else if (!row.getAttribute('data-bm9-key')) {
            retryRowInfo(surf, row);
          }
          ensureActions(surf, row, row.__bm9Info);
          if (!row.hasAttribute('data-bm9-ord')) row.setAttribute('data-bm9-ord', String(j));
        }
      }
      var metricMap = null;
      if (isStatMode(mode)) metricMap = computeMetrics(surf, rows, mode);
      var toks = parseFilter(filter);
      for (var k = 0; k < rows.length; k++){
        var row2 = rows[k];
        if (surf.sortable !== false){
          toggleRowHidden(row2, !matchRow(row2, toks));
        }
        if (metricMap) updateRowStat(surf, row2, metricMap.get(row2), mode);
        else updateRowStat(surf, row2, null, 'default');
      }
      if (surf.sortable !== false){
        var ordOf = function(el){ var n = parseInt(el.getAttribute('data-bm9-ord'), 10); return isFinite(n) ? n : 0; };
        var sorted = rows.slice();
        if (mode !== 'default' && metricMap){
          sorted.sort(function(a, b){
            var ma = metricMap.get(a), mb = metricMap.get(b);
            var va = (ma && ma.state === 'ok') ? ma.value : null;
            var vb = (mb && mb.state === 'ok') ? mb.value : null;
            if (va != null && vb != null && va !== vb) return vb - va;
            if (va != null && vb == null) return -1;
            if (va == null && vb != null) return 1;
            return ordOf(a) - ordOf(b);
          });
        } else {
          sorted.sort(function(a, b){ return ordOf(a) - ordOf(b); });
        }
        reorderRows(sorted);
      }
      surf.sig = computeSig(surf, root, mode, filter, statKey);
    } finally {
      S.selfMutating = false;
      flushObserver();
    }
    ensureBar(surf);
    if (surf.id === 'unified') updateOverlayMeta();
    if (surf.id === 'plm-local' || surf.id === 'queue-main' || surf.id === 'history-main' || surf.id === 'fxd') updateSharedChip();
    return true;
  }

  /* ---------------- plm 当前队列：默认虚拟列表 + 排序/筛选时接管为统一列表 ---------------- */
  function isCustomQueue(){ return getSort('plm-queue') !== 'default' || !!getFilter('plm-queue'); }
  function plmRowHtml(entry, idxLabel, cur, total){
    var info = entry.info, key = entry.key, bvid = info.bvid || normBvid(key);
    var u = normCover(info.cover);
    var th = u ? '<img class="plm-thumb pm-vth" src="' + esc(u) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="">'
               : '<span class="plm-thumb pm-vth pm-vth-ph">♪</span>';
    var sub = esc(info.upper || '未知UP') + ' · ' + esc(fmtDur(info.duration || 0));
    return '<div class="plm-row bm9-rowx bm9-qrow' + (cur ? ' cur' : '') + '" data-bm9-row="plm-queue" data-bm9-key="' + esc(key) + '" data-bm9-bvid="' + esc(bvid) + '" data-bm9-ord="' + entry.idx + '" data-rkey="' + entry.idx + '|' + esc(key) + '" data-skey="' + esc(bvid) + '" data-plm-row="' + entry.idx + '">'
      + '<span class="plm-idx">' + (cur ? '▶' : (idxLabel + 1)) + '</span>'
      + th
      + '<div class="plm-info" data-plm-play="' + entry.idx + '" title="点击播放这首"><div class="plm-t">' + esc(info.title || key) + '</div><div class="plm-s">' + sub + '<span class="bm9-stat" style="display:none"></span></div></div>'
      + '<div class="plm-acts">'
      + '<button type="button" class="plm-ab" data-plmqact="up" data-i="' + entry.idx + '" title="上移一位">↑</button>'
      + '<button type="button" class="plm-ab" data-plmqact="down" data-i="' + entry.idx + '" title="下移一位">↓</button>'
      + '<button type="button" class="plm-ab" data-plmqact="next" data-i="' + entry.idx + '" title="插播到下一首">插</button>'
      + '<button type="button" class="plm-ab" data-plmqact="save" data-i="' + entry.idx + '" title="存入本地歌单">存</button>'
      + '<button type="button" class="plm-ab" data-plmqact="del" data-i="' + entry.idx + '" title="从队列移除">×</button>'
      + '<span class="bm9-actbar"><button type="button" class="bm9-ab bm9-like" data-bm9-like="1" title="喜欢">♥</button><button type="button" class="bm9-ab bm9-plus" data-bm9-plus="1" title="加入歌单">＋</button></span>'
      + '</div></div>';
  }
  function restorePlmBox(){
    var box = $('plmQList');
    if (plmOrigBox && box && box !== plmOrigBox){
      /* 原虚拟列表元素与滚动监听保持完整：只把自定义克隆节点换回原节点（旧行先保留，随后强制重绘刷新） */
      if (box.parentNode) box.parentNode.replaceChild(plmOrigBox, box);
      plmOrigBox.classList.remove('pm-vlist-custom');
      plmOrigBox.removeAttribute('data-bm9-qsig');
      return plmOrigBox;
    }
    if (box && box.classList.contains('pm-vlist-custom')){
      box.classList.remove('pm-vlist-custom');
      box.removeAttribute('data-bm9-qsig');
    }
    return box;
  }
  function forceVirtRender(orig, args){
    var box = $('plmQList');
    var top = 0;
    if (box){
      top = box.scrollTop || 0;
      try{ box.scrollTop = 70 + ((Date.now() % 5) + 1) * 70; }catch(e){}
    }
    var r = orig.apply(null, args);
    if (box){
      try{ box.scrollTop = top; box.dispatchEvent(new Event('scroll')); }catch(e2){}
      setTimeout(function(){
        try{
          if (!box.isConnected) return;
          if (!box.querySelector('.pm-vrow')){ box.scrollTop = top + 210; box.dispatchEvent(new Event('scroll')); }
        }catch(e3){}
      }, 130);
    }
    return r;
  }
  function renderPlmQCustom(args, force){
    var surf = SURFS['plm-queue'];
    var box = $('plmQList');
    if (!box || !args) { return; }
    if (!box.classList.contains('pm-vlist-custom')){
      if (!plmOrigBox) plmOrigBox = box;
      var nb = box.cloneNode(false);
      nb.className = 'plm-list pm-vlist-custom';
      nb.removeAttribute('data-pm-built');
      nb.removeAttribute('data-bm9-qsig');
      nb.innerHTML = '';
      if (box.parentNode) box.parentNode.replaceChild(nb, box);
      box = nb;
    }
    var mode = getSort('plm-queue'), filter = getFilter('plm-queue');
    var statKey = isStatMode(mode) ? statVer : 0;
    var q = args.queue || [];
    var sig = 'c|' + mode + '|' + filter + '|' + statKey + '|' + q.length + '|' + (args.qIndex) + '|' + (args.curKey || '');
    if (!force && box.getAttribute('data-bm9-qsig') === sig){
      ensureBar(surf);
      return;
    }
    S.selfMutating = true;
    try{
      box.classList.remove('pm-virt');
      box.classList.add('pm-vlist-custom');
      box.removeAttribute('data-pm-built');
      var by = args.byKey;
      var entries = [];
      for (var i = 0; i < q.length; i++){
        var it = null;
        try{ it = by && by.get ? by.get(q[i]) : null; }catch(e){}
        if (!it) it = findItemByKey(q[i]);
        if (!it) continue;
        var raw = {};
        for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; }
        raw.key = q[i];
        if (!raw.bvid) raw.bvid = normBvid(q[i]);
        var info = normItem(raw);
        if (!info) continue;
        var cur = (i === args.qIndex) || (args.curKey && q[i] === args.curKey);
        entries.push({ idx:i, key:String(q[i]), info:info, cur:!!cur, ord:i });
      }
      var toks = parseFilter(filter);
      if (toks.length){
        entries = entries.filter(function(e){
          var hay = ((e.info.title || '') + ' ' + (e.info.upper || '') + ' ' + (e.info.tname || '') + ' ' + e.key).toLowerCase();
          for (var x = 0; x < toks.length; x++){ if (hay.indexOf(toks[x]) < 0) return false; }
          return true;
        });
      }
      var visible = isVisible(box);
      if (isStatMode(mode)){
        var present = {};
        entries.forEach(function(e){ var bv = normBvid(e.info.bvid || e.info.key); if (bv) present[bv] = 1; });
        if (!surf.reqKeys) surf.reqKeys = new Set();
        var drop = []; surf.reqKeys.forEach(function(bv){ if (!present[bv]) drop.push(bv); }); drop.forEach(function(bv){ surf.reqKeys.delete(bv); });
        entries.forEach(function(e){ e.metric = getMetricForSurf(surf, e.info, mode, visible); });
        entries.sort(function(a, b){
          var va = (a.metric && a.metric.state === 'ok') ? a.metric.value : null;
          var vb = (b.metric && b.metric.state === 'ok') ? b.metric.value : null;
          if (va != null && vb != null && va !== vb) return vb - va;
          if (va != null && vb == null) return -1;
          if (va == null && vb != null) return 1;
          return a.ord - b.ord;
        });
      }
      var total = entries.length;
      var list = entries.slice(0, LIST_CAP);
      var h = '';
      for (var n = 0; n < list.length; n++){
        var e2 = list[n];
        var label = e2.cur ? -1 : n;
        h += '<div class="plm-row bm9-rowx bm9-qrow' + (e2.cur ? ' cur' : '') + '" data-bm9-row="plm-queue" data-bm9-key="' + esc(e2.key) + '" data-bm9-bvid="' + esc(e2.info.bvid || normBvid(e2.key)) + '" data-bm9-ord="' + e2.idx + '" data-rkey="' + e2.idx + '|' + esc(e2.key) + '" data-skey="' + esc(e2.info.bvid || normBvid(e2.key)) + '" data-plm-row="' + e2.idx + '">'
          + '<span class="plm-idx">' + (e2.cur ? '▶' : (n + 1)) + '</span>'
          + (normCover(e2.info.cover) ? '<img class="plm-thumb pm-vth" src="' + esc(normCover(e2.info.cover)) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="">' : '<span class="plm-thumb pm-vth pm-vth-ph">♪</span>')
          + '<div class="plm-info" data-plm-play="' + e2.idx + '" title="点击播放这首"><div class="plm-t">' + esc(e2.info.title || e2.key) + '</div><div class="plm-s">' + esc(e2.info.upper || '未知UP') + ' · ' + esc(fmtDur(e2.info.duration || 0)) + '<span class="bm9-stat" style="display:none"></span></div></div>'
          + '<div class="plm-acts">'
          + '<button type="button" class="plm-ab" data-plmqact="up" data-i="' + e2.idx + '" title="上移一位">↑</button>'
          + '<button type="button" class="plm-ab" data-plmqact="down" data-i="' + e2.idx + '" title="下移一位">↓</button>'
          + '<button type="button" class="plm-ab" data-plmqact="next" data-i="' + e2.idx + '" title="插播到下一首">插</button>'
          + '<button type="button" class="plm-ab" data-plmqact="save" data-i="' + e2.idx + '" title="存入本地歌单">存</button>'
          + '<button type="button" class="plm-ab" data-plmqact="del" data-i="' + e2.idx + '" title="从队列移除">×</button>'
          + '<span class="bm9-actbar"><button type="button" class="bm9-ab bm9-like" data-bm9-like="1" title="喜欢">♥</button><button type="button" class="bm9-ab bm9-plus" data-bm9-plus="1" title="加入歌单">＋</button></span>'
          + '</div></div>';
      }
      if (!list.length) h = '<div class="plm-empty">没有符合筛选条件的曲目。</div>';
      else if (total > list.length) h += '<div class="bm9-vnote">仅显示前 ' + list.length + ' 首（共匹配 ' + total + ' 首），可用排序/筛选缩小范围</div>';
      box.innerHTML = h;
      var rowEls = box.querySelectorAll('.plm-row.bm9-qrow');
      for (var r = 0; r < rowEls.length && r < list.length; r++){
        var row = rowEls[r], e3 = list[r];
        row.__bm9Info = e3.info;
        updateLikeBtn(row, row.querySelector('.bm9-actbar'));
        if (isStatMode(mode)) updateRowStat(surf, row, e3.metric, mode);
      }
      box.setAttribute('data-bm9-qsig', sig);
      var qn = $('plmQueueN'); if (qn) qn.textContent = String(q.length);
    } finally {
      S.selfMutating = false;
      flushObserver();
    }
    ensureBar(surf);
    updateSharedChip();
  }
  function refreshPlmQueue(){
    var surf = SURFS['plm-queue'];
    if (!isCustomQueue()){
      var box = restorePlmBox();
      surf.sig = '';
      try{ if (typeof window.renderPlmQueue === 'function') window.renderPlmQueue(); }catch(e){ logErr(e); }
      kickPlmQueueRender();
      if (box && !box.querySelector('.pm-vrow')){ applySurface(surf, true); }
      return;
    }
    if (lastPlmQArgs){ renderPlmQCustom(lastPlmQArgs, true); }
    else ensureBar(surf);
  }
  function hookVirtQueue(){
    var orig = window.__bmPlmVirtRender;
    if (typeof orig !== 'function' || orig.__bm9Wrapped) return;
    var wrapped = function(args){
      if (args) lastPlmQArgs = args;
      if (isCustomQueue()){
        try{ renderPlmQCustom(lastPlmQArgs, false); }catch(e){ logErr(e); }
        return;
      }
      restorePlmBox();
      var r = forceVirtRender(orig, arguments);
      try{
        var s = SURFS['plm-queue'];
        s.sig = '';
        applySurface(s, true);
      }catch(e){ logErr(e); }
      setTimeout(function(){
        try{
          if (isCustomQueue()) return;
          var s2 = SURFS['plm-queue'];
          s2.sig = '';
          applySurface(s2, true);
        }catch(e2){}
      }, 220);
      return r;
    };
    wrapped.__bm9Wrapped = true;
    try{ window.__bmPlmVirtRender = wrapped; }catch(e){}
  }

  /* ---------------- K歌 / 屏保：默认行增强 + 排序/筛选时接管完整列表 ---------------- */
  function hookW3(){
    var W3 = window.__bmW3Kw;
    if (!W3 || W3.__bm9Hooked) return;
    W3.__bm9Hooked = true;
    try{
      var origSet = W3.setItems;
      if (typeof origSet === 'function'){
        W3.setItems = function(kind, items, opts){
          if (!kwRestoring){ kwCacheInvalidate(kind); }
          return origSet.apply(this, arguments);
        };
      }
      var origSwitch = W3.switchKind;
      if (typeof origSwitch === 'function'){
        W3.switchKind = function(kind){
          lastKwActive = (String(kind) === 'wallpaper') ? 'wallpaper' : 'karaoke';
          var r = origSwitch.apply(this, arguments);
          setTimeout(function(){ try{ scanAll(false); }catch(e){} }, 35);
          return r;
        };
      }
      var origRefresh = W3.refresh;
      if (typeof origRefresh === 'function'){
        W3.refresh = function(){
          kwCacheInvalidate('karaoke'); kwCacheInvalidate('wallpaper');
          var p = origRefresh.apply(this, arguments);
          setTimeout(function(){ try{ scanAll(false); }catch(e){} }, 600);
          return p;
        };
      }
    }catch(e){ logErr(e); }
  }
  function kwItemsOfKind(kind){
    var W3 = window.__bmW3Kw;
    var items = [];
    if (W3 && typeof W3.getItems === 'function'){ try{ items = W3.getItems(kind) || []; }catch(e){ items = []; } }
    return items;
  }
  function restoreKwList(kind, box){
    if (!box) return;
    box.removeAttribute('data-bm9-kwcustom');
    box.removeAttribute('data-bm9-kwsig');
    box.classList.remove('bm9-kw-custom');
    var W3 = window.__bmW3Kw;
    if (W3 && typeof W3.setItems === 'function' && typeof W3.getItems === 'function'){
      kwRestoring = true;
      try{ W3.setItems(kind, W3.getItems(kind) || []); }catch(e){ logErr(e); }
      kwRestoring = false;
    } else {
      S.selfMutating = true;
      try{ box.innerHTML = ''; } finally { S.selfMutating = false; flushObserver(); }
    }
  }
  function kwFetchItems(kind){
    if (kwCache[kind] && Array.isArray(kwCache[kind].items)) return Promise.resolve(kwCache[kind].items);
    if (kwLoading[kind]) return kwLoading[kind];
    var pr;
    try{
      pr = fetch('/api/playmodes/playlist', { method:'POST', headers:{ 'Content-Type':'application/json' }, body: JSON.stringify({ kind: kind }), cache:'no-store' });
    }catch(e){ pr = Promise.reject(e); }
    kwLoading[kind] = Promise.resolve(pr)
      .then(function(r){ return r.json().catch(function(){ return {}; }); })
      .then(function(j){
        if (j && j.ok !== false && Array.isArray(j.items)) return j.items;
        return kwItemsOfKind(kind);
      })
      .catch(function(){ return kwItemsOfKind(kind); })
      .then(function(items){
        items = Array.isArray(items) ? items : [];
        kwCache[kind] = { items: items, ts: Date.now() };
        kwLoading[kind] = null;
        return items;
      });
    return kwLoading[kind];
  }
  function kwRowHtml(surf, entry, idx){
    var info = entry.info;
    var metaParts = [];
    if (info.upper) metaParts.push(String(info.upper).slice(0, 16));
    if (info.duration) metaParts.push(fmtDur(info.duration));
    if (entry.extra) metaParts.push(String(entry.extra).slice(0, 22));
    return '<div class="kw-row bm9-rowx" role="listitem" data-bm9-row="' + surf.id + '" data-bm9-key="' + esc(info.key) + '" data-bm9-bvid="' + esc(info.bvid || normBvid(info.key)) + '" data-bm9-ord="' + idx + '" data-kw-row="' + idx + '" data-kw-key="' + esc(info.key) + '">'
      + '<span class="kw-idx">' + (idx + 1) + '</span>'
      + '<span class="kw-info"><span class="kw-t" title="' + esc(info.title || info.key) + '">' + esc(info.title || info.key) + '</span>'
      + '<span class="kw-s">' + (esc(metaParts.join(' · ')) || '&nbsp;') + '<span class="bm9-stat" style="display:none"></span></span></span>'
      + '<span class="bm9-actbar"><button type="button" class="bm9-ab bm9-like" data-bm9-like="1" title="喜欢">♥</button><button type="button" class="bm9-ab bm9-plus" data-bm9-plus="1" title="加入歌单">＋</button></span>'
      + '<button type="button" class="kw-x" data-kw-remove="' + esc(info.key) + '" title="从歌单移除这首（不删除本地音频文件）">移除</button>'
      + '</div>';
  }
  function renderKwCustom(surf, kind, box, force){
    var mode = getSort(surf.id), filter = getFilter(surf.id);
    var cached = kwCache[kind];
    if (!cached || !Array.isArray(cached.items)){
      kwFetchItems(kind).then(function(){ scheduleScan(); }).catch(function(){ scheduleScan(); });
      if (box.getAttribute('data-bm9-kwcustom') !== '1'){
        S.selfMutating = true;
        try{ box.innerHTML = '<div class="kw-empty">正在按需读取完整歌单…</div>'; box.setAttribute('data-bm9-kwcustom', '1'); } finally { S.selfMutating = false; flushObserver(); }
      }
      return;
    }
    var rawItems = cached.items;
    var keySig = hashStr(rawItems.map(function(x){ return String(x && (x.key || x.bvid) || ''); }).join(','));
    var statKey = isStatMode(mode) ? statVer : 0;
    var sig = 'kw|' + kind + '|' + mode + '|' + filter + '|' + statKey + '|' + rawItems.length + '|' + keySig;
    if (!force && box.classList.contains('bm9-kw-custom') && box.getAttribute('data-bm9-kwcustom') === '1' && box.getAttribute('data-bm9-kwsig') === sig){
      var curRows = box.querySelectorAll('.kw-row');
      var expRows = parseInt(box.getAttribute('data-bm9-kwcount') || '-1', 10);
      var okRows = (curRows.length === expRows);
      if (okRows){
        for (var qc = 0; qc < curRows.length; qc++){
          if (curRows[qc].getAttribute('data-bm9-row') !== surf.id){ okRows = false; break; }
        }
      }
      if (okRows){ ensureBar(surf); return; }
    }
    var entries = [];
    rawItems.forEach(function(it, i){
      if (!it || typeof it !== 'object') return;
      var raw = {};
      for (var k in it){ if (Object.prototype.hasOwnProperty.call(it, k)) raw[k] = it[k]; }
      var info = normItem(raw);
      if (!info || !(info.key || info.bvid)) return;
      entries.push({ info:info, ord:i, extra: it.reason || '' });
    });
    var toks = parseFilter(filter);
    if (toks.length){
      entries = entries.filter(function(e){
        var hay = ((e.info.title || '') + ' ' + (e.info.upper || '') + ' ' + (e.info.tname || '') + ' ' + e.extra).toLowerCase();
        for (var x = 0; x < toks.length; x++){ if (hay.indexOf(toks[x]) < 0) return false; }
        return true;
      });
    }
    var visible = isVisible(box);
    if (isStatMode(mode)){
      var present = {};
      entries.forEach(function(e){ var bv = normBvid(e.info.bvid || e.info.key); if (bv) present[bv] = 1; });
      if (!surf.reqKeys) surf.reqKeys = new Set();
      var drop = []; surf.reqKeys.forEach(function(bv){ if (!present[bv]) drop.push(bv); }); drop.forEach(function(bv){ surf.reqKeys.delete(bv); });
      entries.forEach(function(e){ e.metric = getMetricForSurf(surf, e.info, mode, visible); });
      entries.sort(function(a, b){
        var va = (a.metric && a.metric.state === 'ok') ? a.metric.value : null;
        var vb = (b.metric && b.metric.state === 'ok') ? b.metric.value : null;
        if (va != null && vb != null && va !== vb) return vb - va;
        if (va != null && vb == null) return -1;
        if (va == null && vb != null) return 1;
        return a.ord - b.ord;
      });
    }
    var total = entries.length;
    var list = entries.slice(0, KW_CAP);
    S.selfMutating = true;
    try{
      box.classList.add('bm9-kw-custom');
      box.setAttribute('data-bm9-kwcustom', '1');
      var h = '';
      for (var i = 0; i < list.length; i++) h += kwRowHtml(surf, list[i], i);
      if (!list.length) h = '<div class="kw-empty">' + (total === 0 && rawItems.length === 0 ? '歌单现在没有条目。' : '没有符合筛选条件的曲目。') + '</div>';
      else if (total > list.length) h += '<div class="bm9-vnote">仅显示前 ' + list.length + ' 首（共 ' + total + ' 首）</div>';
      box.innerHTML = h;
      var rowEls = box.querySelectorAll('.kw-row');
      for (var r = 0; r < rowEls.length && r < list.length; r++){
        var row = rowEls[r], e = list[r];
        row.__bm9Info = e.info;
        updateLikeBtn(row, row.querySelector('.bm9-actbar'));
        if (isStatMode(mode)) updateRowStat(surf, row, e.metric, mode);
      }
      box.setAttribute('data-bm9-kwsig', sig);
      box.setAttribute('data-bm9-kwcount', String(list.length));
    } finally {
      S.selfMutating = false;
      flushObserver();
    }
    ensureBar(surf);
    updateSharedChip();
  }
  function applyKwSurface(surf, force){
    var kind = surf.id === 'kw-kara' ? 'karaoke' : 'wallpaper';
    var box = $(kind === 'karaoke' ? 'kwListKara' : 'kwListWall');
    if (!box || !box.isConnected) return false;
    var active = kwActiveKind() === kind;
    var customReq = getSort(surf.id) !== 'default' || !!getFilter(surf.id);
    if (customReq && active){ renderKwCustom(surf, kind, box, force); return true; }
    if (box.getAttribute('data-bm9-kwcustom') === '1'){ restoreKwList(kind, box); return true; }
    return genericApply(surf, force);
  }
  function applySurface(surf, force){
    if (!surf) return false;
    try{
      if (surf.id === 'plm-queue'){
        if (isCustomQueue()){
          if (lastPlmQArgs){ renderPlmQCustom(lastPlmQArgs, force); }
          else { ensureBar(surf); }
          return true;
        }
        return genericApply(surf, force);
      }
      if (surf.id === 'kw-kara' || surf.id === 'kw-wall') return applyKwSurface(surf, force);
      return genericApply(surf, force);
    }catch(e){ logErr(e); return false; }
  }

  /* ======================================================================
   * 6. 低调排序/筛选入口（每张列表一个小胶囊 + 隐藏弹出层；共享栏用于队列与K歌区）
   * ====================================================================== */
  function makeBar(token){
    var bar = document.createElement('span');
    bar.className = 'bm9-bar';
    bar.setAttribute('data-bm9-bar', token);
    bar.innerHTML = '<button type="button" class="bm9-sf-btn" data-bm9-sf="' + esc(token) + '" title="排序 / 筛选">⇅ 排序/筛选</button>';
    return bar;
  }
  function surfaceLabel(surfId){
    var s = SURFS[surfId];
    if (s && s.label) return s.label;
    if (surfId === 'unified') return '统一列表';
    return surfId;
  }
  function applyChip(btn, surfId){
    if (!btn) return;
    var mode = getSort(surfId), filter = getFilter(surfId);
    var label = SORT_LABEL[mode] || '默认顺序';
    var txt = (mode === 'default' && !filter) ? '⇅ 排序/筛选' : ('⇅ ' + label + (filter ? ' · 筛' : ''));
    if (btn.textContent !== txt) btn.textContent = txt;
    var on = (mode !== 'default' || !!filter);
    if (btn.classList.contains('on') !== on) btn.classList.toggle('on', on);
    var tip = '排序 / 筛选（当前：' + label + (filter ? '，筛选「' + filter + '」' : '') + '）';
    if (btn.title !== tip) btn.title = tip;
  }
  function ensureBar(surf){
    if (!surf || surf.sortable === false) return;
    var id = surf.id;
    if (id === 'unified'){
      var hb = $('bm9Bar-unified');
      var hbtn = hb && hb.querySelector('.bm9-sf-btn');
      if (hbtn) applyChip(hbtn, 'unified');
      return;
    }
    if (id === 'queue-main' || id === 'history-main'){
      var qb = $('bm9QueueBar');
      var qbtn = qb && qb.querySelector('.bm9-sf-btn');
      if (qbtn) applyChip(qbtn, queueActiveSurface());
      return;
    }
    if (id === 'kw-kara' || id === 'kw-wall'){
      var kb = $('bm9KwBar');
      var kbtn = kb && kb.querySelector('.bm9-sf-btn');
      if (kbtn) applyChip(kbtn, kwActiveSurface());
      return;
    }
    var host = null, mode = 'append';
    if (id === 'search-top' || id === 'search-dock'){
      var sroot = $(id === 'search-top' ? 'topSearchDrop' : 'fxsSearchRes');
      host = sroot && sroot.querySelector('.sr-head');
      mode = 'searchHead';
    } else if (id === 'up-exp'){
      host = document.querySelector('#bmMetaExpPop .bme-head');
      mode = 'beforeClose';
    } else if (id === 'plm-queue'){
      host = document.querySelector('#plmPaneQueue .plm-toolbar');
    } else if (id === 'plm-local'){
      host = document.querySelector('#plmPaneLocal .plm-toolbar');
    } else if (id === 'fxd'){
      host = document.querySelector('#fxsDrawer .fxd-head');
      mode = 'fxdHead';
    } else if (id === 'pm-rec'){ host = $('pmRecList'); mode = 'beforeRoot'; }
    else if (id === 'pm-search'){ host = $('pmSearchRes'); mode = 'beforeRoot'; }
    else if (id === 'pm-cur'){ host = $('pmCurList'); mode = 'beforeRoot'; }
    else if (id === 'fp-recent'){ host = $('fpRecentRows'); mode = 'beforeRoot'; }
    else if (id === 'fp-top'){ host = $('fpTopTracksBox'); mode = 'beforeRoot'; }
    else return;
    if (!host) return;
    var barId = 'bm9Bar-' + id;
    var bar = document.getElementById(barId);
    if (!bar || !bar.isConnected){
      bar = makeBar(id);
      bar.id = barId;
      if (mode === 'searchHead'){
        var cb = host.querySelector('[data-cmd="close"]');
        if (cb && cb.parentNode === host) host.insertBefore(bar, cb); else host.appendChild(bar);
      } else if (mode === 'beforeClose'){
        var x = $('bmeClose');
        if (x && x.parentNode === host) host.insertBefore(bar, x); else host.appendChild(bar);
      } else if (mode === 'fxdHead'){
        var sh = $('fxdShuffle');
        if (sh && sh.parentNode === host) host.insertBefore(bar, sh); else host.appendChild(bar);
      } else if (mode === 'beforeRoot'){
        if (host.parentNode) host.parentNode.insertBefore(bar, host); else return;
      } else {
        host.appendChild(bar);
      }
    }
    var btn = bar.querySelector('.bm9-sf-btn');
    if (btn) applyChip(btn, id);
  }
  function ensureSharedBars(){
    /* K歌 / 屏保区：放在标签行下方，只一枚低调胶囊，控制当前激活的 K歌/屏保歌单 */
    var sec = $('kwManageSec');
    if (sec){
      var kb = $('bm9KwBar');
      if (!kb){
        var anchor = sec.querySelector('.kw-tabs');
        var body = sec.querySelector('.side-body');
        kb = makeBar('kw-active');
        kb.id = 'bm9KwBar';
        if (anchor && anchor.parentNode){ anchor.insertAdjacentElement('afterend', kb); }
        else if (body){ body.insertBefore(kb, body.firstChild); }
        else { sec.appendChild(kb); }
      }
      var kbtn = kb.querySelector('.bm9-sf-btn');
      if (kbtn) applyChip(kbtn, kwActiveSurface());
    } else {
      var oldK = $('bm9KwBar');
      if (oldK && oldK.parentNode) oldK.parentNode.removeChild(oldK);
    }
    /* 主界面队列/最近播放：.upnext-head 里一枚胶囊，随当前 Tab 切换表面 */
    var upnext = document.querySelector('.upnext-head');
    if (upnext){
      var qb = $('bm9QueueBar');
      if (!qb){
        qb = makeBar('queue-active');
        qb.id = 'bm9QueueBar';
        upnext.appendChild(qb);
      }
      var qbtn = qb.querySelector('.bm9-sf-btn');
      if (qbtn) applyChip(qbtn, queueActiveSurface());
    }
  }
  function updateSharedChip(){
    var qb = $('bm9QueueBar');
    if (qb){ var qbtn = qb.querySelector('.bm9-sf-btn'); if (qbtn) applyChip(qbtn, queueActiveSurface()); }
    var kb = $('bm9KwBar');
    if (kb){ var kbtn = kb.querySelector('.bm9-sf-btn'); if (kbtn) applyChip(kbtn, kwActiveSurface()); }
  }
  function updateAllChips(){
    try{
      var btns = document.querySelectorAll('.bm9-sf-btn');
      for (var i = 0; i < btns.length; i++){
        var b = btns[i];
        var token = b.getAttribute('data-bm9-sf') || '';
        var sid = token === 'kw-active' ? kwActiveSurface() : (token === 'queue-active' ? queueActiveSurface() : token);
        if (SURFS[sid]) applyChip(b, sid);
      }
    }catch(e){ logErr(e); }
  }

  /* ======================================================================
   * 7. 排序/筛选弹出层（隐藏菜单，不占版面）
   * ====================================================================== */
  var sfPop = null;
  var sfPopSurf = '';
  var sfInpTm = 0;
  function ensureSfPop(){
    if (sfPop) return sfPop;
    var pop = document.createElement('div');
    pop.id = 'bmW9SfPop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', '排序与筛选');
    document.body.appendChild(pop);
    ['pointerdown', 'mousedown', 'click', 'keydown', 'input', 'contextmenu'].forEach(function(ev){
      pop.addEventListener(ev, function(e){ e.stopPropagation(); }, false);
    });
    pop.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('[data-bm9-sfclose]')){ closeSfPop(); return; }
      if (t.closest('[data-bm9-sfclr]')){
        var inp = pop.querySelector('#bm9SfIn');
        if (inp){ inp.value = ''; inp.focus(); }
        if (sfPopSurf) setFilter(sfPopSurf, '');
        return;
      }
      var op = t.closest('[data-bm9-sfmode]');
      if (op){
        var m = op.getAttribute('data-bm9-sfmode');
        if (sfPopSurf){ setSort(sfPopSurf, m); renderSfPop(); }
        return;
      }
    });
    pop.addEventListener('input', function(e){
      if (!e.target || e.target.id !== 'bm9SfIn') return;
      var v = e.target.value;
      clearTimeout(sfInpTm);
      sfInpTm = setTimeout(function(){ if (sfPopSurf) setFilter(sfPopSurf, v); }, 140);
    });
    pop.addEventListener('keydown', function(e){
      if (e.key === 'Enter'){
        e.preventDefault();
        var inp = pop.querySelector('#bm9SfIn');
        if (inp && sfPopSurf) setFilter(sfPopSurf, inp.value);
      } else if (e.key === 'Escape'){
        e.preventDefault();
        closeSfPop();
      }
    });
    sfPop = pop;
    return pop;
  }
  function renderSfPop(){
    if (!sfPop || !sfPopSurf) return;
    var surfId = sfPopSurf;
    var mode = getSort(surfId), filter = getFilter(surfId);
    var h = '<div class="bm9-sf-h"><span>排序 / 筛选 · <b>' + esc(surfaceLabel(surfId)) + '</b></span><button type="button" class="bm9-sf-x" data-bm9-sfclose="1" title="关闭">×</button></div>'
      + '<div class="bm9-sf-qrow"><input type="text" class="bm9-sf-in" id="bm9SfIn" placeholder="筛选歌名 / UP主…" value="' + esc(filter) + '" autocomplete="off" spellcheck="false"><button type="button" class="bm9-sf-qclr" data-bm9-sfclr="1" title="清空筛选">清</button></div>'
      + '<div class="bm9-sf-opts">';
    SORT_MODES.forEach(function(m){
      var on = m.id === mode;
      h += '<button type="button" class="bm9-sf-opt' + (on ? ' on' : '') + '" data-bm9-sfmode="' + m.id + '" title="' + esc(m.label) + '">'
        + '<span class="bm9-sf-ico">' + (m.icon || '≡') + '</span><span>' + esc(m.label) + '</span>' + (on ? '<span class="bm9-sf-chk">✓</span>' : '') + '</button>';
    });
    h += '</div><div class="bm9-sf-tip">统计按需懒加载 /api/stat（并发≤2、每批≤8、单列表预算 ' + STAT_BUDGET + ' 首，失败显示占位 —），绝不一次性请求整张歌单。</div>';
    sfPop.innerHTML = h;
  }
  function positionFixedPop(pop, anchor, width, maxH){
    if (!pop || !anchor) return;
    var r = anchor.getBoundingClientRect();
    var vw = window.innerWidth || 1440, vh = window.innerHeight || 900;
    var w = Math.min(width || pop.offsetWidth || 240, vw - 16);
    var h = Math.min(pop.offsetHeight || 240, maxH || vh - 24);
    var left = r.left;
    if (left + w > vw - 8) left = vw - w - 8;
    if (left < 8) left = 8;
    var top = r.bottom + 6;
    if (top + h > vh - 8) top = Math.max(8, r.top - h - 6);
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
  }
  function openSfPop(surfId, anchor){
    if (!SURFS[surfId]) return;
    closeAddPop();
    var pop = ensureSfPop();
    sfPopSurf = surfId;
    renderSfPop();
    pop.classList.add('open');
    positionFixedPop(pop, anchor, 232, 430);
    pop.style.width = '232px';
  }
  function closeSfPop(){
    if (!sfPop) return;
    sfPop.classList.remove('open');
    sfPopSurf = '';
  }
  function onSfBtn(btn){
    if (!btn) return;
    var token = btn.getAttribute('data-bm9-sf') || '';
    var sid = token === 'kw-active' ? kwActiveSurface() : (token === 'queue-active' ? queueActiveSurface() : token);
    if (!SURFS[sid]) return;
    if (sfPop && sfPop.classList.contains('open') && sfPopSurf === sid){
      closeSfPop();
      return;
    }
    openSfPop(sid, btn);
  }
  function refreshSurface(surfId){
    var surf = SURFS[surfId];
    if (!surf) return;
    surf.sig = '';
    if (surfId === 'plm-queue') refreshPlmQueue();
    else applySurface(surf, true);
    updateAllChips();
    if (surfId === 'unified') updateOverlayMeta();
    scheduleScan();
  }
  function setSort(surfId, mode){
    if (!SURFS[surfId]) return false;
    if (!SORT_LABEL[mode]) mode = 'default';
    S.sort[surfId] = mode;
    persistSort();
    refreshSurface(surfId);
    if (sfPop && sfPop.classList.contains('open') && sfPopSurf === surfId) renderSfPop();
    return true;
  }
  function setFilter(surfId, text){
    if (!SURFS[surfId]) return false;
    var v = String(text == null ? '' : text);
    if (getFilter(surfId) === v) return true;
    S.filter[surfId] = v;
    refreshSurface(surfId);
    if (sfPop && sfPop.classList.contains('open') && sfPopSurf === surfId){
      var inp = sfPop.querySelector('#bm9SfIn');
      if (inp && inp.value !== v) inp.value = v;
    }
    return true;
  }
  function resetSurface(surfId){
    if (!SURFS[surfId]) return false;
    S.sort[surfId] = 'default';
    S.filter[surfId] = '';
    persistSort();
    refreshSurface(surfId);
    if (sfPop && sfPop.classList.contains('open') && sfPopSurf === surfId) renderSfPop();
    return true;
  }

  /* ======================================================================
   * 8. 加号：加入歌单菜单（喜欢 / K歌 / 屏保 / 任意本地歌单 / 新建）
   * ====================================================================== */
  var addPop = null;
  var ADDPOP = null; // { info, anchor, awaitingNew }
  function ensureAddPop(){
    if (addPop) return addPop;
    var pop = document.createElement('div');
    pop.id = 'bmW9AddPop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', '加入歌单');
    document.body.appendChild(pop);
    ['pointerdown', 'mousedown', 'click', 'keydown', 'input', 'contextmenu'].forEach(function(ev){
      pop.addEventListener(ev, function(e){ e.stopPropagation(); }, false);
    });
    pop.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest || !ADDPOP) return;
      if (t.closest('[data-bm9-add-close]')){ closeAddPop(); return; }
      if (t.closest('[data-bm9-add-new-cancel]')){ ADDPOP.awaitingNew = false; renderAddPop(); return; }
      if (t.closest('[data-bm9-add-new-ok]')){
        var inp = pop.querySelector('#bm9AddNewIn');
        var nm = inp ? inp.value : '';
        var info0 = ADDPOP.info;
        if (!String(nm || '').trim()){ toast('请输入新歌单名称'); if (inp) inp.focus(); return; }
        createAndAddNew(nm).then(function(res){
          if (res && res.ok) closeAddPop();
          else if (res && res.error) toast(res.error);
        }).catch(function(err){ toast('新建歌单失败：' + ((err && err.message) || err)); });
        return;
      }
      var item = t.closest('[data-bm9-target]');
      if (item){
        var target = item.getAttribute('data-bm9-target');
        if (target === '__new__'){
          ADDPOP.awaitingNew = true;
          renderAddPop();
          setTimeout(function(){ var i2 = pop.querySelector('#bm9AddNewIn'); if (i2){ try{ i2.focus(); }catch(e2){} } }, 20);
          return;
        }
        var info = ADDPOP.info;
        if (!info || !(info.bvid || info.key)){ toast('缺少视频信息，无法加入歌单'); return; }
        doAdd(info, target).then(function(res){
          if (res && res.ok) closeAddPop();
          else if (res && (res.error || res.msg)) toast(res.error || res.msg);
        }).catch(function(err){ toast('加入失败：' + ((err && err.message) || err)); });
        return;
      }
    });
    pop.addEventListener('keydown', function(e){
      if (e.target && e.target.id === 'bm9AddNewIn' && e.key === 'Enter'){
        e.preventDefault();
        var ok = pop.querySelector('[data-bm9-add-new-ok]');
        if (ok) ok.click();
      } else if (e.key === 'Escape'){
        e.preventDefault();
        if (ADDPOP && ADDPOP.awaitingNew){ ADDPOP.awaitingNew = false; renderAddPop(); }
        else closeAddPop();
      }
    });
    addPop = pop;
    return pop;
  }
  function kwCountLabel(kind){
    try{
      var W3 = window.__bmW3Kw;
      if (W3 && typeof W3.state === 'function'){
        var st = W3.state();
        if (st && st[kind] && st[kind].count != null) return Number(st[kind].count) + ' 首';
      }
    }catch(e){}
    return '';
  }
  function addItemHtml(target, ico, name, desc, badge){
    return '<button type="button" class="bm9-add-item" data-bm9-target="' + esc(target) + '" title="' + esc(name) + '">'
      + '<span class="bm9-add-ic">' + ico + '</span>'
      + '<span class="bm9-add-info"><span class="bm9-add-n">' + esc(name) + '</span><span class="bm9-add-d">' + esc(desc) + '</span></span>'
      + (badge ? '<span class="bm9-add-badge">' + esc(badge) + '</span>' : '')
      + '</button>';
  }
  function renderAddPop(){
    if (!addPop || !ADDPOP) return;
    var info = ADDPOP.info || {};
    var title = String(info.title || info.key || info.bvid || '未识别视频');
    var h = '<div class="bm9-add-h"><span>加入歌单</span><button type="button" class="bm9-add-x" data-bm9-add-close="1" title="关闭">×</button></div>'
      + '<div class="bm9-add-cur"><span class="bm9-add-ct" title="' + esc(title) + '">' + esc(title.slice(0, 46)) + '</span>'
      + (info.upper ? '<span class="bm9-add-cu">' + esc(info.upper) + '</span>' : '') + '</div>';
    if (ADDPOP.awaitingNew){
      h += '<div class="bm9-add-newbox"><input type="text" class="bm9-add-newin" id="bm9AddNewIn" placeholder="输入新歌单名称…" maxlength="60" autocomplete="off" spellcheck="false">'
        + '<div class="bm9-add-newbtns"><button type="button" class="bm9-add-ok" data-bm9-add-new-ok="1">创建并加入</button><button type="button" class="bm9-add-cancel" data-bm9-add-new-cancel="1">返回歌单列表</button></div></div>';
    } else {
      h += '<div class="bm9-add-list">';
      h += addItemHtml('liked', '♥', '喜欢歌单', '固定的「' + LIKED_NAME + '」本地歌单 · 自动加入', isLikedInfo(info) ? '已喜欢' : '一键喜欢');
      h += addItemHtml('karaoke', '🎤', 'K歌歌单', '加入 K歌歌单（复用本地歌单统一添加逻辑）', kwCountLabel('karaoke'));
      h += addItemHtml('wallpaper', '✨', '屏保歌单', '加入 屏保歌单（复用本地歌单统一添加逻辑）', kwCountLabel('wallpaper'));
      var lists = getLpLists();
      for (var i = 0; i < lists.length; i++){
        var pl = lists[i];
        if (!pl || !pl.id) continue;
        if (pl.bmFixed === LIKED_FIXED || pl.name === LIKED_NAME) continue;
        var cnt = Array.isArray(pl.tracks) ? pl.tracks.length : 0;
        h += addItemHtml('lp:' + pl.id, '📁', pl.name || '未命名歌单', '本地歌单 · ' + cnt + ' 首', '');
      }
      h += '<div class="bm9-add-sep"></div>';
      h += addItemHtml('__new__', '＋', '新建歌单并加入…', '创建一个新的本地歌单，把这首歌放进去', '');
      h += '</div>';
    }
    addPop.innerHTML = h;
  }
  function openAddPop(btn, info){
    closeSfPop();
    var pop = ensureAddPop();
    var inf = normItem(info);
    if (!inf){ inf = info || {}; }
    ADDPOP = { info: inf, anchor: btn, awaitingNew: false };
    renderAddPop();
    pop.classList.add('open');
    pop.style.width = '272px';
    positionFixedPop(pop, btn, 272, 460);
  }
  function closeAddPop(){
    if (addPop) addPop.classList.remove('open');
    ADDPOP = null;
  }
  function rowInfoFromBtn(btn){
    var row = btn && btn.closest ? btn.closest('[data-bm9-row]') : null;
    if (!row) return null;
    var info = row.__bm9Info || null;
    if (!info || !(info.key || info.bvid)){
      var k = row.getAttribute('data-bm9-key') || '';
      var bv = row.getAttribute('data-bm9-bvid') || normBvid(k);
      var d = domFields(row, { titleSel:'.bm9-t,.plm-t,.sr-t,.bme-t,.qtitle,.fxd-t,.psq-t,.kw-t,.pmm-t,.fp-t', subSel:'.bm9-sub,.plm-s,.sr-s,.bme-s,.qsub,.fxd-s,.psq-meta,.kw-s,.pmm-s,.fp-u' });
      if (!k && !bv && d.title){
        var found = null;
        try{ found = titleLookup(d.title); }catch(e){}
        if (found){
          var finfo = normItem(found);
          if (finfo && (finfo.key || finfo.bvid)){
            info = finfo;
            row.__bm9Info = info;
            row.setAttribute('data-bm9-key', String(info.key || info.bvid));
            row.setAttribute('data-bm9-bvid', String(info.bvid || normBvid(info.key)));
            k = String(info.key || info.bvid); bv = String(info.bvid || normBvid(k));
          }
        }
      }
      if (!info && (k || bv)){
        info = { key: k || bv, bvid: bv, title: d.title || k || bv, upper: d.upper || '', duration: d.duration || 0, cover: d.cover || '' };
        try{ info = normItem(info); }catch(e){}
      }
    }
    return info || null;
  }
  function onLikeBtn(btn){
    var info = rowInfoFromBtn(btn);
    if (!info || !(info.bvid || info.key)){ toast('缺少该视频的 BV 号，暂不能加入喜欢歌单'); return; }
    toggleLike(info, false).catch(function(err){ toast('喜欢失败：' + ((err && err.message) || err)); });
  }
  function onPlusBtn(btn){
    var info = rowInfoFromBtn(btn);
    if (!info || !(info.bvid || info.key)){ toast('缺少该视频的 BV 号，暂不能加入歌单'); return; }
    openAddPop(btn, info);
  }

  /* ======================================================================
   * 9. 唯一统一列表弹层（UP 主投稿 / 分区推荐 / 任意歌单统一展示）
   * ====================================================================== */
  var OV = null;
  function overlayRowHtml(info, idx){
    var cov = normCover(info.cover);
    var th = cov ? '<img class="bm9-th" src="' + esc(cov) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="">' : '<span class="bm9-th bm9-th-ph">♪</span>';
    var parts = [];
    if (info.upper) parts.push(String(info.upper));
    if (info.tname) parts.push(String(info.tname));
    if (info.view != null) parts.push('▶ ' + fmtN(info.view));
    if (info.duration) parts.push(fmtDur(info.duration));
    return '<div class="bm9-row" data-bm9-row="unified" data-bm9-key="' + esc(info.key || info.bvid) + '" data-bm9-bvid="' + esc(info.bvid || normBvid(info.key)) + '" data-bm9-ord="' + idx + '" data-idx="' + idx + '">'
      + '<span class="bm9-idx">' + (idx + 1) + '</span>' + th
      + '<div class="bm9-info"><div class="bm9-t" title="' + esc(info.title || info.key) + '">' + esc(info.title || info.key) + '</div>'
      + '<div class="bm9-sub">' + esc(parts.join(' · ')) + '</div></div>'
      + '<button type="button" class="bm9-row-btn">▶ 播放</button></div>';
  }
  function ensureOverlay(){
    var p = $('bmW9ListPop');
    if (p) return p;
    p = document.createElement('div');
    p.id = 'bmW9ListPop';
    p.setAttribute('role', 'dialog');
    p.setAttribute('aria-label', '统一歌单/视频列表');
    p.innerHTML = '<div class="bm9-head">'
      + '<div class="bm9-head-main"><div class="bm9-title" id="bm9Title">歌单列表</div><div class="bm9-sub" id="bm9Sub"></div></div>'
      + '<span class="bm9-bar" data-bm9-bar="unified" id="bm9Bar-unified"><button type="button" class="bm9-sf-btn" data-bm9-sf="unified" title="排序 / 筛选">⇅ 排序/筛选</button></span>'
      + '<button type="button" class="bm9-hbtn pri" data-bm9-pop-act="playall" title="从当前排序/筛选后的第一首开始播放">▶ 播放全部</button>'
      + '<button type="button" class="bm9-hbtn" data-bm9-pop-act="addq" title="把当前列表追加到播放队列末尾，不打断当前播放">＋ 加入队列</button>'
      + '<button type="button" class="bm9-hbtn" id="bm9More" data-bm9-pop-act="more" title="加载更多">加载更多</button>'
      + '<button type="button" class="bm9-hbtn" data-bm9-pop-act="close" title="关闭（Esc）">关闭 ×</button>'
      + '</div>'
      + '<div class="bm9-list" id="bm9List"></div>'
      + '<div class="bm9-foot" id="bm9Foot">所有列表共用同一渲染 / 排序筛选 / 喜欢 / 加号引擎 · 同一时间仅展开一个列表弹层</div>';
    document.body.appendChild(p);
    var list = $('bm9List');
    list.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('[data-bm9-like],[data-bm9-plus],.bm9-sf-btn')) return;
      var row = t.closest('.bm9-row');
      if (!row || !list.contains(row)) return;
      playOverlayFromRow(row);
    });
    return p;
  }
  function addOverlayItems(ov, arr){
    if (!ov || !Array.isArray(arr)) return 0;
    var seen = {};
    ov.items.forEach(function(x){
      if (!x) return;
      if (x.key) seen['k:' + String(x.key)] = 1;
      if (x.bvid) seen['b:' + String(x.bvid)] = 1;
    });
    var added = 0;
    arr.forEach(function(v){
      if (!v || typeof v !== 'object') return;
      var info = normItem(v);
      if (!info || !(info.key || info.bvid)) return;
      var k = String(info.key || info.bvid), bv = String(info.bvid || '');
      if (seen['k:' + k] || (bv && seen['b:' + bv])) return;
      seen['k:' + k] = 1; if (bv) seen['b:' + bv] = 1;
      ov.items.push(info);
      added++;
    });
    return added;
  }
  function updateOverlayMeta(){
    var ov = OV;
    var p = $('bmW9ListPop');
    if (!p) return;
    var tEl = $('bm9Title'), sEl = $('bm9Sub'), fEl = $('bm9Foot'), mEl = $('bm9More');
    if (!ov){
      if (mEl) mEl.disabled = true;
      return;
    }
    if (tEl && tEl.textContent !== ov.title) tEl.textContent = ov.title || '歌单列表';
    var sub = ov.subtitle || ('共 ' + ov.items.length + ' 个视频');
    if (ov.loading) sub += ' · 正在加载…';
    if (sEl && sEl.textContent !== sub) sEl.textContent = sub;
    var visible = overlayOrderedItems().length;
    var mode = getSort('unified'), filter = getFilter('unified');
    var parts = ['共 ' + ov.items.length + ' 首'];
    if (filter) parts.push('筛选后显示 ' + visible + ' 首');
    parts.push('排序：' + (SORT_LABEL[mode] || '默认顺序'));
    parts.push(filter ? ('筛选「' + filter + '」') : '未筛选');
    parts.push('同一时间仅一个列表弹层');
    if (fEl) fEl.textContent = parts.join(' · ');
    if (mEl){
      var canMore = !!ov.canMore && !ov.loading;
      if (ov.up && (ov.up.done || ov.up.pages >= 4)) canMore = false;
      if (ov.cat && ov.cat.done) canMore = false;
      mEl.disabled = !canMore;
      mEl.style.display = ov.canMore ? '' : 'none';
    }
    var btn = $('bm9Bar-unified') && $('bm9Bar-unified').querySelector('.bm9-sf-btn');
    if (btn) applyChip(btn, 'unified');
  }
  function renderOverlay(force){
    var ov = OV;
    var p = ensureOverlay();
    if (!ov) return;
    var list = $('bm9List');
    if (!list) return;
    var html = '';
    var cap = Math.min(ov.items.length, OV_CAP);
    if (!ov.items.length){
      html = '<div class="bm9-empty">' + (ov.loading ? '正在加载…' : '暂无视频数据') + '</div>';
    } else {
      for (var i = 0; i < cap; i++) html += overlayRowHtml(ov.items[i], i);
      if (ov.items.length > cap) html += '<div class="bm9-note">仅渲染前 ' + cap + ' 首（共 ' + ov.items.length + ' 首），可用排序/筛选缩小范围</div>';
    }
    S.selfMutating = true;
    try{
      list.innerHTML = html;
      var rowEls = list.querySelectorAll('.bm9-row');
      for (var j = 0; j < rowEls.length && j < ov.items.length; j++){
        rowEls[j].__bm9Info = ov.items[j];
      }
    } finally {
      S.selfMutating = false;
      flushObserver();
    }
    applySurface(SURFS['unified'], true);
    updateOverlayMeta();
  }
  function overlayOrderedItems(){
    var list = $('bm9List');
    var out = [];
    if (!list) return out;
    var rows = list.querySelectorAll('.bm9-row');
    for (var i = 0; i < rows.length; i++){
      var r = rows[i];
      if (r.classList.contains('bm9-hidden')) continue;
      if (r.style.getPropertyValue('display') === 'none') continue;
      if (r.__bm9Info) out.push(r.__bm9Info);
    }
    return out;
  }
  function overlayPlay(startIdx){
    var M = window.__bmMain;
    if (!M || typeof M.replaceQueuePlay !== 'function'){ toast('播放器桥接未就绪'); return; }
    var list = overlayOrderedItems();
    if (!list.length){ toast('没有可播放的有效视频'); return; }
    var keys = [];
    try{ keys = M.registerOnlineTracks(list) || []; }catch(e){}
    if (!keys.length) keys = list.map(function(x){ return x.key || x.bvid; }).filter(Boolean);
    if (!keys.length){ toast('没有可播放的有效视频'); return; }
    var start = Math.max(0, Math.min(keys.length - 1, Number(startIdx) || 0));
    try{
      M.replaceQueuePlay(keys, null, start);
      toast('已开始从该列表第 ' + (start + 1) + ' 首播放（共 ' + keys.length + ' 首）');
    }catch(err){ toast('播放启动失败：' + String((err && err.message) || err)); }
  }
  function playOverlayFromRow(row){
    var key = row.getAttribute('data-bm9-key') || '';
    var list = overlayOrderedItems();
    var start = 0;
    for (var i = 0; i < list.length; i++){
      if (String(list[i].key || list[i].bvid) === key){ start = i; break; }
    }
    overlayPlay(start);
  }
  function overlayAddQueue(){
    var M = window.__bmMain;
    var list = overlayOrderedItems();
    if (!list.length || !M || !M.queue){ toast('没有可加入队列的视频'); return; }
    var keys = [];
    try{ keys = M.registerOnlineTracks(list) || []; }catch(e){}
    var added = 0;
    for (var i = 0; i < keys.length; i++){
      if (keys[i] && M.queue.indexOf(keys[i]) < 0){ M.queue.push(keys[i]); added++; }
    }
    try{ if (typeof M.renderQueue === 'function') M.renderQueue(); }catch(e){}
    toast('已把 ' + added + ' 首新视频加入当前队列末尾（当前队列共 ' + M.queue.length + ' 首）');
  }
  function closeUnified(){
    var p = $('bmW9ListPop');
    if (p) p.classList.remove('open');
    popWasOpen['bmW9ListPop'] = false;
    closeAddPop();
    closeSfPop();
  }
  function isOverlayOpen(){
    var p = $('bmW9ListPop');
    return !!(p && p.classList.contains('open'));
  }
  function openUnified(opts){
    opts = opts || {};
    closeOthers('bmW9ListPop');
    var p = ensureOverlay();
    OV = {
      title: opts.title || '歌单列表',
      subtitle: opts.subtitle || '',
      items: [],
      loading: !!opts.loading,
      canMore: !!opts.canMore || typeof opts.loadMore === 'function',
      loadMore: typeof opts.loadMore === 'function' ? opts.loadMore : null,
      kind: opts.kind || 'custom',
      up: null, cat: null
    };
    if (Array.isArray(opts.items)) addOverlayItems(OV, opts.items);
    p.classList.add('open');
    popWasOpen['bmW9ListPop'] = true;
    renderOverlay(true);
    return true;
  }
  function onOverlayAct(act){
    var ov = OV;
    if (!ov) return;
    if (act === 'close'){ closeUnified(); return; }
    if (act === 'playall'){ overlayPlay(0); return; }
    if (act === 'addq'){ overlayAddQueue(); return; }
    if (act === 'more'){
      if (ov.loading) return;
      if (ov.kind === 'up'){ loadUpMore(); return; }
      if (ov.kind === 'cat'){ loadCatMore(); return; }
      if (typeof ov.loadMore === 'function'){
        ov.loading = true;
        updateOverlayMeta();
        var r;
        try{ r = ov.loadMore(ov); }catch(e){ r = false; }
        Promise.resolve(r).then(function(res){
          if (res === false || res === 'done') ov.canMore = false;
        }).catch(function(){}).then(function(){
          ov.loading = false;
          if (OV === ov) renderOverlay(true);
        });
      }
    }
  }

  /* ======================================================================
   * 10. UP 主投稿 / 分区推荐：统一查询与加载更多（完全复用既有接口与口径）
   * ====================================================================== */
  function currentBrief(){
    var M = window.__bmMain;
    if (!M || !M.curKey || !M.curKey) return null;
    var it = null;
    try{ it = M.byKey ? M.byKey.get(M.curKey) : null; }catch(e){}
    if (!it && M.byKey){
      var bv = normBvid(M.curKey);
      try{ M.byKey.forEach(function(o, k){ if (!it && o && (o.bvid === bv || normBvid(k) === bv)) it = o; }); }catch(e2){}
    }
    if (!it) return null;
    var up = String(it.upper || it.author || '').trim();
    var cat = String(it.tname || it.typename || '').trim();
    if (!cat && typeof window.catLabel === 'function'){ try{ cat = String(window.catLabel(it) || '').split('·').pop().trim(); }catch(e3){} }
    if (!cat) cat = '音乐';
    return { key: String(M.curKey), item: it, upper: up, mid: Number(it.mid) || 0, cat: cat };
  }
  async function resolveUpMid(upName, hintMid){
    if (Number(hintMid) > 0) return Number(hintMid);
    try{
      var M = window.__bmMain, found = 0;
      if (M && M.byKey){
        M.byKey.forEach(function(o){ if (!found && o && (o.upper === upName || o.author === upName) && Number(o.mid) > 0) found = Number(o.mid); });
      }
      if (found) return found;
    }catch(e){}
    try{
      var j = await (await fetch('/api/search/online?q=' + encodeURIComponent(upName) + '&page=1', { cache:'no-store' })).json();
      var ups = (j && j.ups) || [];
      for (var i = 0; i < ups.length; i++){
        if (ups[i] && ups[i].uname === upName && Number(ups[i].mid) > 0) return Number(ups[i].mid);
      }
    }catch(e2){}
    return 0;
  }
  async function loadUpMore(){
    var ov = OV;
    if (!ov || ov.kind !== 'up' || !ov.up || ov.loading || ov.up.done) return;
    ov.loading = true;
    updateOverlayMeta();
    try{
      if (!ov.up.mid) ov.up.mid = await resolveUpMid(ov.up.upName, ov.up.mid);
      if (!ov.up.mid){
        var jv = await (await fetch('/api/search/videos?q=' + encodeURIComponent(ov.up.upName) + '&pages=2', { cache:'no-store' })).json();
        var arr = (jv && jv.items) || [];
        var exact = arr.filter(function(x){ return x && x.upper === ov.up.upName; });
        var useArr = exact.length ? exact : arr;
        addOverlayItems(ov, useArr);
        ov.up.done = true;
        ov.title = 'UP 主：' + ov.up.upName + ' 的相关视频';
        ov.subtitle = '通过昵称搜索整理的投稿列表 · 共 ' + ov.items.length + ' 个';
      } else {
        var target = ov.up.pages + 1;
        var u = '/api/search/up_videos?mid=' + encodeURIComponent(ov.up.mid) + '&pages=' + target + '&uname=' + encodeURIComponent(ov.up.upName);
        var j = await (await fetch(u, { cache:'no-store' })).json();
        if (!j || !j.ok || !Array.isArray(j.items) || !j.items.length){
          if (target === 1) ov.subtitle = '未拉到该 UP 主的投稿：' + ((j && j.error) || '暂无公开投稿');
          ov.up.done = true;
        } else {
          var added = addOverlayItems(ov, j.items);
          ov.up.pages = target;
          if (target >= 4 || added === 0) ov.up.done = true;
          ov.title = 'UP 主：' + ov.up.upName + ' 的全部视频';
          ov.subtitle = '已加载 ' + ov.items.length + ' 个投稿（UP 主 mid：' + ov.up.mid + '）';
        }
      }
    }catch(err){
      ov.subtitle = '加载失败：' + String((err && err.message) || err);
      ov.up.done = true;
    }
    ov.loading = false;
    if (OV === ov) renderOverlay(true);
  }
  async function loadCatMore(){
    var ov = OV;
    if (!ov || ov.kind !== 'cat' || !ov.cat || ov.loading || ov.cat.done) return;
    ov.loading = true;
    updateOverlayMeta();
    try{
      var target = ov.cat.page + 1;
      var j = await (await fetch('/api/search/online?q=' + encodeURIComponent(ov.cat.kw) + '&page=' + target, { cache:'no-store' })).json();
      var vids = (j && j.videos) || [];
      if (!vids.length && target === 1){
        try{
          var j2 = await (await fetch('/api/search/videos?q=' + encodeURIComponent(ov.cat.kw) + '&pages=1', { cache:'no-store' })).json();
          vids = (j2 && j2.items) || [];
        }catch(e2){}
      }
      var added = addOverlayItems(ov, vids);
      if (!vids.length || added === 0) ov.cat.done = true;
      else ov.cat.page = target;
      ov.title = '分区推荐：' + ov.cat.kw;
      ov.subtitle = '按「' + ov.cat.kw + '」分类自动搜索出的相关推荐 · 已加载 ' + ov.items.length + ' 个';
    }catch(err){
      ov.subtitle = '加载失败：' + String((err && err.message) || err);
      ov.cat.done = true;
    }
    ov.loading = false;
    if (OV === ov) renderOverlay(true);
  }
  function openUpExplore(upName, mid){
    upName = String(upName || '').trim();
    if (!upName){ toast('没有可用的 UP 主信息'); return false; }
    closeOthers('bmW9ListPop');
    var p = ensureOverlay();
    OV = { title:'UP 主：' + upName + ' 的全部视频', subtitle:'正在加载 UP 主投稿…', items:[], loading:true, canMore:true, kind:'up', up:{ upName:upName, mid:Number(mid) || 0, pages:0, done:false } };
    p.classList.add('open');
    popWasOpen['bmW9ListPop'] = true;
    renderOverlay(true);
    OV.loading = false;
    loadUpMore();
    return true;
  }
  function openCatExplore(catKw){
    catKw = String(catKw || '').trim();
    if (!catKw){ toast('没有可用的分区信息'); return false; }
    closeOthers('bmW9ListPop');
    var p = ensureOverlay();
    OV = { title:'分区推荐：' + catKw, subtitle:'正在搜索相关推荐视频…', items:[], loading:true, canMore:true, kind:'cat', cat:{ kw:catKw, page:0, done:false } };
    p.classList.add('open');
    popWasOpen['bmW9ListPop'] = true;
    renderOverlay(true);
    OV.loading = false;
    loadCatMore();
    return true;
  }
  function openUpFromCurrent(){
    var c = currentBrief();
    if (!c || !c.upper){ toast('当前没有可展开的 UP 主信息'); return false; }
    return openUpExplore(c.upper, c.mid);
  }
  function openCatFromCurrent(){
    var c = currentBrief();
    if (!c){ toast('当前没有可展开的分区信息'); return false; }
    return openCatExplore(c.cat);
  }
  function hookOpeners(){
    try{
      var op = window.openPlMgr;
      if (typeof op === 'function' && !op.__bm9Wrapped){
        var w = function(){ closeOthers('plMgrPop'); return op.apply(this, arguments); };
        w.__bm9Wrapped = true;
        window.openPlMgr = w;
      }
    }catch(e){}
    try{
      var ofp = window.openFpModal;
      if (typeof ofp === 'function' && !ofp.__bm9Wrapped){
        var w2 = function(){ closeOthers('fpModal'); return ofp.apply(this, arguments); };
        w2.__bm9Wrapped = true;
        window.openFpModal = w2;
      }
    }catch(e){}
    try{
      if (window.__bmOpenUpExplore !== openUpFromCurrent){ window.__bmOpenUpExplore = function(){ return openUpFromCurrent(); }; }
      if (window.__bmOpenCatExplore !== openCatFromCurrent){ window.__bmOpenCatExplore = function(){ return openCatFromCurrent(); }; }
    }catch(e){}
  }

  /* ======================================================================
   * 11. 唯一列表弹层协调：同一时间屏幕上只允许展开一个歌单/列表弹层
   * ====================================================================== */
  var POPUPS = [
    { id:'bmW9ListPop', isOpen:isOverlayOpen, close:function(){ closeUnified(); } },
    { id:'bmMetaExpPop', isOpen:function(){ var e = $('bmMetaExpPop'); return !!(e && e.classList.contains('open')); }, close:function(){ var e = $('bmMetaExpPop'); if (e) e.classList.remove('open'); } },
    { id:'plMgrPop', isOpen:function(){ var e = $('plMgrPop'); return !!(e && !e.classList.contains('hidden')); }, close:function(){
        try{
          if (typeof window.closePlMgr === 'function'){ window.closePlMgr(); return; }
        }catch(err){}
        var btn = $('btnPlmClose');
        if (btn && typeof btn.click === 'function'){ try{ btn.click(); }catch(err2){} }
        var e = $('plMgrPop');
        if (e && !e.classList.contains('hidden')) e.classList.add('hidden');
      } },
    { id:'pmScopeMgrModal', isOpen:function(){ var e = $('pmScopeMgrModal'); return !!(e && e.classList.contains('on')); }, close:function(){
        var e = $('pmScopeMgrModal'); if (!e) return;
        var x = $('pmMgrClose');
        if (x && typeof x.click === 'function'){ try{ x.click(); }catch(err){} }
        if (e.classList.contains('on')) e.classList.remove('on');
        try{ document.body.classList.remove('bm-pl-open'); }catch(err){}
      } },
    { id:'topSearchDrop', isOpen:function(){ var e = $('topSearchDrop'); return !!(e && !e.classList.contains('hidden')); }, close:function(){
        var e = $('topSearchDrop'); if (e) e.classList.add('hidden');
      } },
    { id:'fxsSearchRes', isOpen:function(){ var e = $('fxsSearchRes'); return !!(e && e.classList.contains('open')); }, close:function(){
        try{ var x = $('fxsSearchClose'); if (x && typeof x.click === 'function') x.click(); }catch(err){}
        var e = $('fxsSearchRes'); if (e) e.classList.remove('open');
      } },
    { id:'fpModal', isOpen:function(){ var e = $('fpModal'); return !!(e && !e.classList.contains('hidden')); }, close:function(){
        var e = $('fpModal'); if (e) e.classList.add('hidden');
      } }
  ];
  var popWasOpen = {};
  var popObserversAttached = new WeakSet();
  function closeOthers(keepId){
    for (var i = 0; i < POPUPS.length; i++){
      var p = POPUPS[i];
      if (!p || p.id === keepId) continue;
      try{
        if (p.isOpen()){
          p.close();
          popWasOpen[p.id] = false;
        }
      }catch(e){}
    }
    try{
      if (keepId !== 'bmW9AddPop' && keepId !== 'bmW9SfPop'){
        if (typeof window.closeRtFavPop === 'function'){ var el = $('rtFavPop'); if (el && !el.classList.contains('hidden')) window.closeRtFavPop(); }
      }
    }catch(e2){}
  }
  function listOpenPopups(){
    var out = [];
    for (var i = 0; i < POPUPS.length; i++){
      try{ if (POPUPS[i].isOpen()) out.push(POPUPS[i].id); }catch(e){}
    }
    return out;
  }
  function onPopupMut(id){
    var p = null;
    for (var i = 0; i < POPUPS.length; i++){ if (POPUPS[i].id === id){ p = POPUPS[i]; break; } }
    if (!p) return;
    var now = false;
    try{ now = !!p.isOpen(); }catch(e){}
    var was = !!popWasOpen[id];
    popWasOpen[id] = now;
    if (now && !was){
      closeOthers(id);
      scheduleScan();
    }
  }
  function attachPopupObservers(){
    for (var i = 0; i < POPUPS.length; i++){
      var p = POPUPS[i];
      var el = document.getElementById(p.id);
      if (!el || popObserversAttached.has(el)) continue;
      popObserversAttached.add(el);
      (function(pp, elm){
        try{
          var ob = new MutationObserver(function(){ onPopupMut(pp.id); });
          ob.observe(elm, { attributes:true, attributeFilter:['class'] });
          elm.__bm9PopOb = ob;
        }catch(e){}
        try{
          var open = !!pp.isOpen();
          popWasOpen[pp.id] = open;
          if (open && pp.id !== 'bmW9ListPop'){
            closeOthers(pp.id);
            scheduleScan();
          }
        }catch(e2){}
      })(p, el);
    }
  }

  /* ======================================================================
   * 12. DOM 变化监听 / 定时巡检 / 全局事件
   * ====================================================================== */
  function flushObserver(){
    try{ if (mo) mo.takeRecords(); }catch(e){}
  }
  function scheduleScan(){
    if (scanTimer) return;
    scanTimer = setTimeout(function(){
      scanTimer = 0;
      try{ scanAll(false); }catch(e){ logErr(e); }
    }, 80);
  }
  function scanAll(force){
    try{ hookVirtQueue(); }catch(e){}
    try{ hookW3(); hookOpeners(); }catch(e){}
    try{
      var act = kwActiveKind();
      if (act !== lastKwActive) lastKwActive = act;
    }catch(e){}
    try{ ensureSharedBars(); }catch(e){ logErr(e); }
    for (var id in SURFS){
      if (!Object.prototype.hasOwnProperty.call(SURFS, id)) continue;
      try{ applySurface(SURFS[id], !!force); }catch(e){ logErr(e); }
    }
    try{ attachPopupObservers(); }catch(e){}
  }
  function onDocClickCapture(e){
    try{
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#bmW9AddPop') || t.closest('#bmW9SfPop')) return;
      var likeBtn = t.closest('[data-bm9-like]');
      if (likeBtn){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        onLikeBtn(likeBtn);
        return;
      }
      var plusBtn = t.closest('[data-bm9-plus]');
      if (plusBtn){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        onPlusBtn(plusBtn);
        return;
      }
      var sfBtn = t.closest('.bm9-sf-btn');
      if (sfBtn){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        onSfBtn(sfBtn);
        return;
      }
      var popAct = t.closest('[data-bm9-pop-act]');
      if (popAct && popAct.closest('#bmW9ListPop')){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        onOverlayAct(popAct.getAttribute('data-bm9-pop-act'));
        return;
      }
      var quick = t.closest('#bmQuickUp, #bmQuickCat');
      if (quick){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        if (quick.id === 'bmQuickUp') openUpFromCurrent(); else openCatFromCurrent();
        return;
      }
      if (addPop && addPop.classList.contains('open') && !addPop.contains(t)) closeAddPop();
      if (sfPop && sfPop.classList.contains('open') && !sfPop.contains(t)) closeSfPop();
    }catch(err){ logErr(err); }
  }
  function onDocPointerDownCapture(e){
    try{
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('[data-bm9-like],[data-bm9-plus],.bm9-sf-btn,#bmW9ListPop [data-bm9-pop-act],#bmQuickUp,#bmQuickCat')){
        e.stopPropagation();
        return;
      }
      if ((addPop && addPop.contains(t)) || (sfPop && sfPop.contains(t))) return;
      if (addPop && addPop.classList.contains('open')) closeAddPop();
      if (sfPop && sfPop.classList.contains('open')) closeSfPop();
    }catch(err){ logErr(err); }
  }
  function onKeyDownCapture(e){
    try{
      if (e.key !== 'Escape') return;
      if (addPop && addPop.classList.contains('open')){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        if (ADDPOP && ADDPOP.awaitingNew){ ADDPOP.awaitingNew = false; renderAddPop(); }
        else closeAddPop();
        return;
      }
      if (sfPop && sfPop.classList.contains('open')){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        closeSfPop();
        return;
      }
      if (isOverlayOpen()){
        e.preventDefault(); e.stopPropagation();
        if (e.stopImmediatePropagation) e.stopImmediatePropagation();
        closeUnified();
        return;
      }
    }catch(err){ logErr(err); }
  }
  function onKwRemoveClick(e){
    try{
      var t = e.target;
      if (!t || !t.closest) return;
      var rm = t.closest('#kwManageSec [data-kw-remove]');
      if (!rm) return;
      var key = rm.getAttribute('data-kw-remove');
      var kind = kwActiveKind();
      var c = kwCache[kind];
      if (c && Array.isArray(c.items)){
        var before = c.items.length;
        c.items = c.items.filter(function(x){ return String(x && (x.key || x.bvid)) !== key; });
        if (c.items.length < before){
          kwCacheSig[kind] = '';
          setTimeout(function(){ kwCacheInvalidate(kind); scheduleScan(); }, 1400);
          scheduleScan();
        }
      }
    }catch(err){ logErr(err); }
  }

  /* ======================================================================
   * 13. 对外 API（调试 / 测试 / 其他片段衔接）
   * ====================================================================== */
  function surfaceState(surfId){
    var surf = SURFS[surfId];
    if (!surf) return null;
    var rows = [];
    try{
      var root = typeof surf.root === 'function' ? surf.root() : surf.root;
      if (root) rows = Array.prototype.slice.call(root.querySelectorAll(surf.rowSel));
    }catch(e){}
    var visible = 0, withActions = 0, withLike = 0, withPlus = 0, withStat = 0;
    rows.forEach(function(r){
      var hidden = r.classList.contains('bm9-hidden') || r.style.getPropertyValue('display') === 'none';
      if (!hidden) visible++;
      if (r.querySelector('.bm9-actbar')) withActions++;
      if (r.querySelector('.bm9-like')) withLike++;
      if (r.querySelector('.bm9-plus')) withPlus++;
      var st = r.querySelector('.bm9-stat');
      if (st && st.style.display !== 'none') withStat++;
    });
    var token = (surfId === 'kw-kara' || surfId === 'kw-wall') ? 'kw-active' : ((surfId === 'queue-main' || surfId === 'history-main') ? 'queue-active' : surfId);
    var customFlag = false;
    if (surfId === 'plm-queue'){
      customFlag = isCustomQueue();
    } else if (surfId === 'kw-kara' || surfId === 'kw-wall'){
      var kwb = $(surfId === 'kw-kara' ? 'kwListKara' : 'kwListWall');
      customFlag = !!(kwb && kwb.getAttribute('data-bm9-kwcustom') === '1');
    }
    return {
      id: surfId, label: surf.label || '', sort: getSort(surfId), filter: getFilter(surfId),
      rows: rows.length, visible: visible, withActions: withActions, withLike: withLike, withPlus: withPlus, withStat: withStat,
      bar: !!document.querySelector('.bm9-bar[data-bm9-bar="' + token + '"]'),
      custom: customFlag
    };
  }
  function surfaceItems(surfId){
    var out = [];
    if (surfId === 'plm-queue' && isCustomQueue()){
      var box = $('plmQList');
      if (box){ box.querySelectorAll('.plm-row.bm9-qrow').forEach(function(r){ if (r.__bm9Info) out.push(r.__bm9Info); }); }
      return out;
    }
    var surf = SURFS[surfId];
    if (!surf) return out;
    var root = null;
    try{ root = typeof surf.root === 'function' ? surf.root() : surf.root; }catch(e){}
    if (!root) return out;
    var rows = root.querySelectorAll(surf.rowSel);
    for (var i = 0; i < rows.length; i++){
      var r = rows[i];
      if (r.classList.contains('bm9-hidden') || r.style.getPropertyValue('display') === 'none') continue;
      if (r.__bm9Info) out.push(r.__bm9Info);
      else out.push({ key: r.getAttribute('data-bm9-key') || '', bvid: r.getAttribute('data-bm9-bvid') || '', title: String(r.textContent || '').slice(0, 40) });
    }
    return out;
  }
  function addTargets(){
    var out = [
      { id:'liked', type:'liked', name:'喜欢歌单', desc:'固定「' + LIKED_NAME + '」' },
      { id:'karaoke', type:'kw', name:'K歌歌单' },
      { id:'wallpaper', type:'kw', name:'屏保歌单' }
    ];
    var lists = getLpLists();
    for (var i = 0; i < lists.length; i++){
      var pl = lists[i];
      if (!pl || !pl.id) continue;
      if (pl.bmFixed === LIKED_FIXED || pl.name === LIKED_NAME) continue;
      out.push({ id:'lp:' + pl.id, type:'local', name:pl.name, count: Array.isArray(pl.tracks) ? pl.tracks.length : 0 });
    }
    out.push({ id:'__new__', type:'new', name:'新建歌单并加入…' });
    return out;
  }

  window.__bmW9Lists = {
    version: VERSION,
    sortModes: SORT_MODES.map(function(m){ return { id:m.id, label:m.label }; }),
    limits: { concurrency: STAT_CONC, batch: STAT_BATCH, budget: STAT_BUDGET },
    surfaces: function(){
      var out = [];
      for (var id in SURFS){ if (Object.prototype.hasOwnProperty.call(SURFS, id)) out.push(id); }
      return out;
    },
    state: surfaceState,
    items: surfaceItems,
    applyAll: function(){ scanAll(true); return true; },
    enhanceAll: function(){ scanAll(true); return true; },
    getSort: getSort,
    getFilter: getFilter,
    setSort: setSort,
    setFilter: setFilter,
    reset: resetSurface,
    open: openUnified,
    openUp: openUpExplore,
    openCat: openCatExplore,
    openUpFromCurrent: openUpFromCurrent,
    openCatFromCurrent: openCatFromCurrent,
    close: closeUnified,
    isOpen: isOverlayOpen,
    openPopups: listOpenPopups,
    closeOthers: function(keepId){ closeOthers(keepId); return listOpenPopups(); },
    closePopovers: function(){ closeAddPop(); closeSfPop(); return true; },
    targets: addTargets,
    like: function(info, force){ return toggleLike(info, !!force); },
    unlike: function(info){
      var t = normItem(info);
      if (!t) return Promise.resolve({ ok:false, error:'缺少视频信息' });
      if (!isLikedInfo(t)) return Promise.resolve({ ok:true, removed:false, msg:'未在喜欢歌单' });
      return toggleLike(t, false);
    },
    add: doAdd,
    addToKw: addToKw,
    createAndAdd: createAndAddNew,
    ensureLiked: ensureLikedPlaylist,
    likedKeys: function(){ return Array.from(likedKeys); },
    syncLiked: syncLikedState,
    stat: function(key){
      var bv = normBvid(key);
      var c = statMem.get(bv);
      return c ? { status: c.status, data: c.data || null, ts: c.ts } : null;
    },
    statDebug: statDebug,
    requestStats: requestStats,
    openAddPop: function(btn, info){ openAddPop(btn, info); return true; },
    closeAddPop: closeAddPop,
    _debug: {
      overlay: function(){ return OV; },
      lastPlmQArgs: function(){ return lastPlmQArgs; },
      errors: function(){ return (window.__bmW9Errors || []).slice(); }
    }
  };

  /* ======================================================================
   * 14. 启动
   * ====================================================================== */
  function boot(){
    try{ installFetchIndex(); loadStatCache(); }catch(e){ logErr(e); }
    try{
      mo = new MutationObserver(function(){
        if (S.selfMutating) return;
        scheduleScan();
      });
      mo.observe(document.body, { childList:true, subtree:true });
    }catch(e){ logErr(e); }
    try{
      document.addEventListener('click', onDocClickCapture, true);
      document.addEventListener('pointerdown', onDocPointerDownCapture, true);
      document.addEventListener('mousedown', onDocPointerDownCapture, true);
      document.addEventListener('keydown', onKeyDownCapture, true);
      document.addEventListener('click', onKwRemoveClick, false);
    }catch(e){ logErr(e); }
    try{ hookVirtQueue(); hookW3(); hookOpeners(); ensureSharedBars(); }catch(e){ logErr(e); }
    try{ buildSurfaces(); }catch(e){ logErr(e); }
    scanAll(true);
    syncLikedState().catch(function(){});
    setTimeout(function(){ try{ scanAll(true); }catch(e){} }, 450);
    setTimeout(function(){ try{ scanAll(true); }catch(e){} }, 1400);
    setTimeout(function(){ try{ scanAll(true); }catch(e){} }, 2600);
    if (!S.scanIv){
      S.scanIv = setInterval(function(){
        try{ scanAll(false); }catch(e){ logErr(e); }
      }, 900);
    }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
