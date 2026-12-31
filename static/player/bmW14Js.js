
(function(){
  if (window.__bmW14Init) return;
  window.__bmW14Init = true;
  var VERSION = '1.0';
  var LS_CM = 'bm_w14_cm_layout_v1';
  var LS_STAT = 'bm_w14_stat_cache_v1';
  var LS_STAT_W9 = 'bm_w9_stat_cache_v1';
  var STAT_TTL = 12 * 3600 * 1000;
  var STAT_MAX_CONC = 2;
  var IMG_MAX_CONC = 2;
  var Q_OVERS = 16;      /* 队列虚拟列表上下各预渲染行数（原 6） */
  var P_OVERS = 14;      /* 本地歌单队列虚拟列表上下各缓冲行数（原 7） */
  var AHEAD_ROWS = 12;   /* 滚动预取提前量（行） */
  var CM_MODES = ['side', 'exclusive', 'afterLyr'];
  var CM_LABEL = { side: '并排', exclusive: '独占', afterLyr: '歌词收起后评论展开' };

  /* 记录页面解析阶段（本片段脚本执行时）的原生歌词初始显示状态：
     若用户本次会话默认关歌词（lyricShown=false），即便后续 W6/W9-G 抢先把原生歌词强制打开，
     本片段仍会把「歌词关闭」归一化为卡片工作区的「歌词卡隐藏」态，避免出现两个歌单列表。 */
  var initialLyricShown = null;
  try{ initialLyricShown = (typeof window.__bmLyricGetShown === 'function') ? !!window.__bmLyricGetShown() : null; }catch(e){}
  var bootLyricOffPending = (initialLyricShown === false);

  var state = {
    ready: false,
    mode: 'side',
    errors: [],
    normalizedLyricOff: 0,
    initialLyricOff: bootLyricOffPending,
    lastCurKey: '',
    queue: { rows: 0, start: -1, end: -1, renders: 0, overscan: Q_OVERS },
    plm: { rows: 0, start: -1, end: -1, renders: 0, overscan: P_OVERS, active: false },
    autoComments: false
  };
  function logErr(e){
    try{
      var msg = String((e && e.stack) || e).slice(0, 240);
      if (state.errors.length < 20) state.errors.push(msg);
      (window.__bmW14Errors = window.__bmW14Errors || []).push(msg);
    }catch(e2){}
  }
  function $(id){ return document.getElementById(id); }
  function esc(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
  function fixU(u){ u = String(u || ''); if (u.indexOf('//') === 0) u = 'https:' + u; return u; }
  function fmtDur(sec){
    sec = Math.max(0, Math.round(Number(sec) || 0));
    if (!sec) return '';
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    return h ? (h + ':' + ('0' + m).slice(-2) + ':' + ('0' + s).slice(-2)) : (m + ':' + ('0' + s).slice(-2));
  }
  function fbToast(msg){
    try{
      if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg), 1900); return; }
      if (typeof window.toast === 'function'){ window.toast(String(msg), 1900); return; }
    }catch(e){}
  }
  function safeJsonGet(k, def){ try{ var v = localStorage.getItem(k); return v ? JSON.parse(v) : def; }catch(e){ return def; } }
  function safeJsonSet(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }

  /* ======================================================================
   * A. 全局 /api/stat 缓存层：缓存优先 + 同 bvid 去重 + 网络并发≤2 + 优先队列
   * ====================================================================== */
  var origFetch = window.fetch ? window.fetch.bind(window) : null;
  var statCache = new Map();       /* bvid -> {ts, d} */
  var statFail = new Map();        /* bvid -> ts（60s 短期失败记忆，防风暴） */
  var statInflight = new Map();    /* bvid -> {bvid, pri, seq, waiters:[]} */
  var statQ = [];
  var statActive = 0, statSeq = 0;
  var prioritySet = new Set();
  var statM = { net: 0, cache: 0, dedupe: 0, fail: 0, queued: 0, peak: 0, maxQueue: 0, prefetchReq: 0 };
  var statSaveTm = 0;

  function normBvid(k){ return String(k == null ? '' : k).split('#')[0].trim(); }
  var statLoaded = false;
  function loadStatCache(){
    if (statLoaded) return;
    statLoaded = true;
    try{
      var raw = safeJsonGet(LS_STAT, null);
      var now = Date.now(), n = 0;
      if (raw && raw.items && typeof raw.items === 'object'){
        Object.keys(raw.items).forEach(function(k){
          var it = raw.items[k];
          if (!it || !it.d || !it.ts || now - it.ts > STAT_TTL || n >= 360) return;
          if (!/^BV[0-9A-Za-z]{10}$/.test(k)) return;
          statCache.set(k, { ts: it.ts, d: it.d, raw: true }); n++;
        });
      }
      /* 复用 W9-C 已有的公共统计缓存（同源字段），减少首屏重复请求 */
      var w9 = safeJsonGet(LS_STAT_W9, null);
      if (w9 && typeof w9 === 'object'){
        Object.keys(w9).forEach(function(k){
          if (n >= 360 || statCache.has(k)) return;
          var it = w9[k];
          if (!it || it.s !== 1 || !it.d || !it.ts || now - it.ts > STAT_TTL) return;
          if (!/^BV[0-9A-Za-z]{10}$/.test(k)) return;
          var d = it.d;
          statCache.set(k, { ts: it.ts, d: { ok: true, view: d.view, like: d.like, coin: d.coin, favorite: d.favorite, share: d.share, danmaku: d.danmaku, reply: d.reply, online: d.online, partial: true }, partial: true });
          n++;
        });
      }
    }catch(e){ logErr(e); }
  }
  function saveStatCacheThrottled(){
    if (statSaveTm) return;
    statSaveTm = setTimeout(function(){
      statSaveTm = 0;
      try{
        var arr = [];
        statCache.forEach(function(v, k){ if (v && v.d && !v.partial) arr.push([k, v]); });
        arr.sort(function(a, b){ return (b[1].ts || 0) - (a[1].ts || 0); });
        var out = {}, n = 0;
        for (var i = 0; i < arr.length && n < 320; i++){ out[arr[i][0]] = { ts: arr[i][1].ts, d: arr[i][1].d }; n++; }
        safeJsonSet(LS_STAT, { v: 1, items: out });
      }catch(e){}
    }, 700);
  }
  function sortStatQ(){
    if (statQ.length < 2) return;
    statQ.sort(function(a, b){ return (a.pri - b.pri) || (a.seq - b.seq); });
  }
  function bumpStat(bvid){
    var ent = statInflight.get(bvid);
    if (!ent) return;
    if (ent.pri > 0){ ent.pri = 0; sortStatQ(); }
  }
  function getStat(bvid, pri){
    bvid = normBvid(bvid);
    if (!/^BV[0-9A-Za-z]{10}$/.test(bvid)) return Promise.resolve({ ok: false, error: 'bad_bvid' });
    pri = pri == null ? 1 : pri;
    if (prioritySet.has(bvid)) pri = 0;
    var c = statCache.get(bvid);
    if (c && c.d && (Date.now() - c.ts) < STAT_TTL){
      if (c.partial && pri === 0){ /* 当前曲目若只有 W9-C 部分字段，补拉一次完整数据 */ }
      else { statM.cache++; return Promise.resolve(c.d); }
    }
    var f = statFail.get(bvid);
    if (f && (Date.now() - f) < 60000){ statM.cache++; return Promise.resolve({ ok: false, error: 'stat_cached_fail' }); }
    var inf = statInflight.get(bvid);
    if (inf){
      statM.dedupe++;
      if (pri < inf.pri){ inf.pri = pri; sortStatQ(); }
      return new Promise(function(resolve){ inf.waiters.push(resolve); });
    }
    var entry = { bvid: bvid, pri: pri, seq: ++statSeq, waiters: [] };
    var pr = new Promise(function(resolve){ entry.waiters.push(resolve); });
    statInflight.set(bvid, entry);
    statQ.push(entry);
    statM.queued++;
    if (statQ.length > statM.maxQueue) statM.maxQueue = statQ.length;
    sortStatQ();
    pumpStat();
    return pr;
  }
  function resolveStatWaiters(bvid, d){
    var ent = statInflight.get(bvid);
    if (ent){
      statInflight.delete(bvid);
      for (var i = 0; i < ent.waiters.length; i++){ try{ ent.waiters[i](d); }catch(e){} }
    }
  }
  function pumpStat(){
    while (statActive < STAT_MAX_CONC && statQ.length){
      var ent = statQ.shift();
      if (!statInflight.has(ent.bvid)) continue;
      statActive++; statM.net++;
      if (statActive > statM.peak) statM.peak = statActive;
      (function(e0){
        var p;
        try{ p = origFetch ? origFetch('/api/stat/' + encodeURIComponent(e0.bvid), { method: 'GET', cache: 'no-store' }) : Promise.reject(new Error('no_fetch')); }
        catch(err){ p = Promise.reject(err); }
        Promise.resolve(p).then(function(r){ return r && r.json ? r.json() : null; }).then(function(j){
          if (j && j.ok){
            statCache.set(e0.bvid, { ts: Date.now(), d: j });
            saveStatCacheThrottled();
            resolveStatWaiters(e0.bvid, j);
          } else {
            statFail.set(e0.bvid, Date.now()); statM.fail++;
            resolveStatWaiters(e0.bvid, { ok: false, error: 'stat_fail' });
          }
        }).catch(function(){
          statFail.set(e0.bvid, Date.now()); statM.fail++;
          resolveStatWaiters(e0.bvid, { ok: false, error: 'stat_net' });
        }).then(function(){
          statActive = Math.max(0, statActive - 1);
          pumpStat();
        });
      })(ent);
    }
  }
  function installFetch(){
    if (!origFetch || window.__bmW14FetchInstalled) return;
    window.__bmW14FetchInstalled = true;
    window.fetch = function(input, init){
      try{
        var url = typeof input === 'string' ? input : ((input && input.url) || '');
        var method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
        if (method !== 'GET' || url.indexOf('/api/stat/') < 0) return origFetch(input, init);
        var mm = /\/api\/stat\/([^/?#]+)/.exec(url);
        if (!mm) return origFetch(input, init);
        var bv = decodeURIComponent(mm[1]);
        if (!/^BV[0-9A-Za-z]{10}$/.test(bv)) return origFetch(input, init);
        return getStat(bv, 1).then(function(d){
          return new Response(JSON.stringify(d), { status: 200, headers: { 'Content-Type': 'application/json' } });
        });
      }catch(e){ logErr(e); return origFetch(input, init); }
    };
  }

  /* ======================================================================
   * B. 封面预取（new Image，缓存优先，并发≤2）
   * ====================================================================== */
  var imgCache = new Map();    /* url -> {state:'queued'|'loading'|'ok'|'fail', ts} */
  var imgQHi = [], imgQ = [];
  var imgActive = 0;
  var imgM = { issued: 0, cache: 0, fail: 0, ok: 0, peak: 0 };
  function prefetchCovers(urls, hi){
    if (!urls || !urls.length) return;
    for (var i = 0; i < urls.length; i++){
      var u = fixU(urls[i]);
      if (!u || u.indexOf('data:') === 0) continue;
      var c = imgCache.get(u);
      if (c && (c.state === 'ok' || c.state === 'loading' || c.state === 'queued' || c.state === 'fail')){ imgM.cache++; continue; }
      if (!hi && imgQ.length >= 48) continue;
      imgCache.set(u, { state: 'queued', ts: Date.now() });
      if (hi) imgQHi.push(u); else imgQ.push(u);
    }
    pumpImg();
  }
  function pumpImg(){
    while (imgActive < IMG_MAX_CONC){
      var u = imgQHi.shift() || imgQ.shift();
      if (!u) break;
      var rec = imgCache.get(u);
      if (rec && rec.state === 'ok'){ imgM.cache++; continue; }
      imgActive++; imgM.issued++;
      if (imgActive > imgM.peak) imgM.peak = imgActive;
      (function(url){
        var img = new Image();
        img.decoding = 'async';
        try{ img.referrerPolicy = 'no-referrer'; }catch(e){}
        var done = false;
        function fin(ok){
          if (done) return; done = true;
          var r = imgCache.get(url);
          if (r){ r.state = ok ? 'ok' : 'fail'; r.ts = Date.now(); }
          if (ok) imgM.ok++; else imgM.fail++;
          imgActive = Math.max(0, imgActive - 1);
          pumpImg();
        }
        img.onload = function(){ fin(true); };
        img.onerror = function(){ fin(false); };
        img.src = url;
      })(u);
    }
  }

  /* ======================================================================
   * C. 当前曲目 / 下一首 预取（统计 + 封面），让播放/点赞信息不再比封面慢一拍
   * ====================================================================== */
  var prefM = { nowCalls: 0, statReq: 0, coverReq: 0, aheadReq: 0 };
  function queueInfoList(){
    var M = window.__bmMain;
    if (!M || !Array.isArray(M.queue)) return [];
    var out = [];
    for (var i = 0; i < M.queue.length; i++){
      var raw = M.queue[i];
      var it = (raw && typeof raw === 'object') ? raw : (M.byKey && M.byKey.get ? M.byKey.get(raw) : null);
      if (!it) it = { key: String(raw || '') };
      out.push({ idx: i, key: String(it.key || raw || ''), bvid: normBvid(it.bvid || it.key || raw), cover: fixU(it.cover || it.pic || ''), item: it });
    }
    return out;
  }
  function prefetchNow(force){
    try{
      var M = window.__bmMain;
      if (!M || !M.curKey) return;
      var list = queueInfoList();
      if (!list.length) return;
      var qi = (typeof M.qIndex === 'number' && M.qIndex >= 0 && M.qIndex < list.length) ? M.qIndex : 0;
      var len = list.length;
      var cur = list[qi];
      var want = [];
      function add(pos, pri){ if (pos < 0 || pos >= len) return; var e = list[pos]; if (e && e.bvid) want.push({ e: e, pri: pri }); }
      add(qi, 0);
      for (var k = 1; k <= 4; k++) add((qi + k) % len, k <= 2 ? 0 : 2);
      for (var b = 1; b <= 1; b++) add(qi - b, 2);
      var priSet = new Set();
      want.forEach(function(w){ if (w.pri === 0) priSet.add(w.e.bvid); });
      prioritySet = priSet;
      want.forEach(function(w){ if (w.pri === 0) bumpStat(w.e.bvid); });
      var covs = [], cos = [];
      want.forEach(function(w){
        if (w.e.cover){ if (w.pri === 0) covs.push(w.e.cover); else cos.push(w.e.cover); }
        var c = statCache.get(w.e.bvid);
        if (!c || c.partial || (Date.now() - c.ts) > STAT_TTL){
          statM.prefetchReq++; prefM.statReq++;
          getStat(w.e.bvid, w.pri);
        }
      });
      prefetchCovers(covs, true);
      prefetchCovers(cos, false);
      prefM.nowCalls++;
      prefM.coverReq += covs.length;
    }catch(e){ logErr(e); }
  }

  /* ======================================================================
   * D. 列表统一预取（滚动时向后预取：封面 + 统计；并发/缓存由 A/B 层统一限制）
   * ====================================================================== */
  function prefetchRows(rows, fromIdx, count){
    if (!rows || !rows.length) return 0;
    var covs = [], stats = [], n = 0;
    var start = Math.max(0, fromIdx), end = Math.min(rows.length, start + (count || AHEAD_ROWS));
    for (var i = start; i < end; i++){
      var r = rows[i]; if (!r) continue;
      n++;
      if (r.bvid){
        var c = statCache.get(r.bvid);
        if (!c || c.partial || (Date.now() - c.ts) > STAT_TTL){
          if (!statInflight.has(r.bvid) && statQ.length < 24){
            statM.prefetchReq++; prefM.statReq++; prefM.aheadReq++;
            getStat(r.bvid, 2);
          }
        }
      }
      if (r.cover) covs.push(r.cover);
    }
    if (covs.length) prefetchCovers(covs, false);
    return n;
  }

  /* ======================================================================
   * E. 队列虚拟列表接管（#psqList）：overscan 16 行 + rkey 复用 + 预取
   * ====================================================================== */
  var Q_ROW_H = 58;
  var qListEl = null, qRaf = 0, qSig = '', qLastPrefetchEnd = -1, qRendered = 0;
  function queueTitleFor(it, rawIt, i, M, rawQ){
    var t = it && (it.title || it.name || it.songName || it.main_title);
    if (t && String(t).trim()) return String(t).trim();
    try{ if (window.__bmResolveSongTitle){ var r = window.__bmResolveSongTitle(it || {}, (typeof rawIt === 'string') ? rawIt : (it && it.key)); if (r && String(r).trim()) return String(r).trim(); } }catch(e){}
    var rk = (typeof rawIt === 'string') ? rawIt : String((it && (it.key || it.bvid)) || (rawIt && (rawIt.key || rawIt.bvid)) || '');
    if (!rk && i >= 0 && i < rawQ.length && typeof rawQ[i] === 'string') rk = rawQ[i];
    return rk || ('曲目 #' + (i + 1));
  }
  function qRowHtml(k, key, bvid, it, cur, title, up, durTxt, cov){
    var dur = durTxt ? (' · ' + durTxt) : '';
    return '<span class="psq-idx">' + (cur ? '▶' : (k + 1)) + '</span>'
      + (cov ? '<img class="psq-th" src="' + esc(cov) + '" decoding="async" referrerpolicy="no-referrer" alt="">' : '<span class="psq-th psq-th-ph" aria-hidden="true">♪</span>')
      + '<div class="psq-mid"><div class="psq-t" title="' + esc(title) + '">' + esc(title) + '</div><div class="psq-meta">' + esc(up + dur) + '</div></div>';
  }
  function renderQueue(force){
    try{
      if (!qListEl || !qListEl.isConnected) return;
      var M = window.__bmMain;
      if (!M) return;
      var rawQ = Array.isArray(M.queue) ? M.queue : [];
      var qi = (typeof M.qIndex === 'number') ? M.qIndex : -1;
      var titleEl = $('psqTitle'), subEl = $('psqSub');
      if (titleEl) titleEl.textContent = '当前队列（' + rawQ.length + ' 首）';
      if (!rawQ.length){
        if (force || qSig !== 'empty'){
          qSig = 'empty'; qRendered = 0;
          qListEl.innerHTML = '<div style="padding:16px;color:#b8c7e6;font-size:13px">当前队列为空，点上方「完整歌单」挑选歌曲或在左侧选歌单播放。</div>';
        }
        return;
      }
      var curIt = (qi >= 0 && qi < rawQ.length) ? ((rawQ[qi] && typeof rawQ[qi] === 'object') ? rawQ[qi] : (M.byKey && M.byKey.get(rawQ[qi]))) : null;
      var curTitle = curIt ? queueTitleFor(curIt, rawQ[qi], qi, M, rawQ) : (M.curKey ? String(M.curKey) : '未在播放');
      if (subEl){ subEl.textContent = '正在播：' + curTitle; subEl.title = '正在播放：' + curTitle + '（点击下面任意一首切歌，可滚轮浏览全部队列）'; }
      var viewH = qListEl.clientHeight || 120;
      var stTop = qListEl.scrollTop || 0;
      var spTop = $('psqSpTop'), spBot = $('psqSpBot');
      if (!spTop){
        spTop = document.createElement('div'); spTop.id = 'psqSpTop';
        spTop.style.cssText = 'flex:0 0 auto !important;width:100% !important;padding:0 !important;margin:0 !important;background:transparent !important;border:none !important;';
        qListEl.insertBefore(spTop, qListEl.firstChild);
      }
      if (!spBot){
        spBot = document.createElement('div'); spBot.id = 'psqSpBot';
        spBot.style.cssText = 'flex:0 0 auto !important;width:100% !important;padding:0 !important;margin:0 !important;background:transparent !important;border:none !important;pointer-events:none !important;';
        qListEl.appendChild(spBot);
      }
      var start = Math.max(0, Math.floor(stTop / Q_ROW_H) - Q_OVERS);
      var end = Math.min(rawQ.length, Math.ceil((stTop + viewH) / Q_ROW_H) + Q_OVERS);
      if (end <= start) end = Math.min(rawQ.length, start + 1);
      /* 采样窗口标题参与签名（曲库标题异步补齐后自动刷新） */
      var th = 0;
      for (var s0 = start; s0 < end; s0++){
        var itS = rawQ[s0] && (typeof rawQ[s0] === 'object' ? rawQ[s0] : (M.byKey && M.byKey.get(rawQ[s0])));
        var tt = queueTitleFor(itS, rawQ[s0], s0, M, rawQ);
        th = (th * 31 + tt.length + (tt.charCodeAt(0) || 0)) | 0;
      }
      var sig = rawQ.length + '|' + qi + '|' + start + '|' + end + '|' + Math.round(viewH) + '|' + th;
      if (!force && sig === qSig) return;
      qSig = sig;
      statM.renders = (statM.renders || 0) + 1;
      spTop.style.setProperty('height', (start * Q_ROW_H) + 'px', 'important');
      spBot.style.setProperty('height', Math.max(0, (rawQ.length - end) * Q_ROW_H) + 'px', 'important');

      var oldByKey = new Map();
      var kids = qListEl.children;
      for (var ci = 0; ci < kids.length; ci++){
        var ch = kids[ci];
        if (!ch.classList || !ch.classList.contains('psq-row')) continue;
        var rk0 = ch.getAttribute('data-rkey') || '';
        oldByKey.set(rk0, ch);
      }
      var frag = document.createDocumentFragment();
      var aheadList = [];
      for (var k = start; k < end; k++){
        var rawIt = rawQ[k];
        var it = (rawIt && typeof rawIt === 'object') ? rawIt : (M.byKey && M.byKey.get(rawIt));
        if (!it) it = { key: String(rawIt || ''), bvid: String(rawIt || '').split('#')[0] };
        var cur = (k === qi);
        var title = queueTitleFor(it, rawIt, k, M, rawQ);
        var up = String(it.upper || it.author || it.uploader || '').trim() || '未知UP';
        var durTxt = fmtDur(it.duration || it.dur || it.page_duration || 0);
        var cov = fixU(it.cover || it.pic || '');
        var key = String(it.key || rawIt || k);
        var bvid = normBvid(it.bvid || key);
        var rkey = k + '|' + key;
        var row = oldByKey.get(rkey);
        oldByKey.delete(rkey);
        if (row){
          row.__bm14Owned = true;
          if (row.classList.contains('cur') !== cur) row.classList.toggle('cur', cur);
          if (row.getAttribute('data-qi') !== String(k)) row.setAttribute('data-qi', String(k));
          if (row.getAttribute('data-bm9-key') !== key) row.setAttribute('data-bm9-key', key);
          if (row.getAttribute('data-bm9-bvid') !== bvid){ row.setAttribute('data-bm9-bvid', bvid); row.__bm9Info = null; }
          var wtitle = title + ' - ' + up;
          if (row.title !== wtitle) row.title = wtitle;
          var ix = row.querySelector('.psq-idx');
          var idxTxt = cur ? '▶' : String(k + 1);
          if (ix && ix.textContent !== idxTxt) ix.textContent = idxTxt;
          var tEl = row.querySelector('.psq-t');
          if (tEl && tEl.textContent !== title && !tEl.querySelector('.bm10-mq-track')){
            tEl.textContent = title; tEl.title = title; row.__bm9Info = null;
          }
          var mEl = row.querySelector('.psq-meta');
          var metaTxt = up + (durTxt ? (' · ' + durTxt) : '');
          if (mEl && mEl.textContent !== metaTxt) mEl.textContent = metaTxt;
        } else {
          row = document.createElement('div');
          row.__bm14Owned = true;
          row.className = 'psq-row' + (cur ? ' cur' : '');
          row.setAttribute('data-rkey', rkey);
          row.setAttribute('data-qi', String(k));
          row.setAttribute('data-bm9-row', 'psq');
          row.setAttribute('data-bm9-key', key);
          row.setAttribute('data-bm9-bvid', bvid);
          row.title = title + ' - ' + up;
          row.innerHTML = qRowHtml(k, key, bvid, it, cur, title, up, durTxt, cov);
        }
        frag.appendChild(row);
      }
      oldByKey.forEach(function(ch){ if (ch.parentNode === qListEl) qListEl.removeChild(ch); });
      /* 只保留 spacer 与 .psq-row（清掉空态/旧残留） */
      var kids2 = Array.prototype.slice.call(qListEl.children);
      for (var ci2 = 0; ci2 < kids2.length; ci2++){
        var c2 = kids2[ci2];
        if (c2 === spTop || c2 === spBot) continue;
        if (!c2.classList || !c2.classList.contains('psq-row')) qListEl.removeChild(c2);
      }
      qListEl.insertBefore(frag, spBot);
      qRendered = end - start;
      qListEl.__bm14Expect = { start: start, end: end };
      state.queue = { rows: qRendered, start: start, end: end, renders: (state.queue.renders || 0) + 1, overscan: Q_OVERS, total: rawQ.length };

      /* 预取提前量：窗口之后 AHEAD_ROWS 行的封面 + 统计（低优先级，缓存/去重由 A/B 层限制） */
      if (end > qLastPrefetchEnd - 4 || force){
        qLastPrefetchEnd = end;
        var ahead = [];
        for (var a = end; a < Math.min(rawQ.length, end + AHEAD_ROWS); a++){
          var ra = rawQ[a];
          var ia = (ra && typeof ra === 'object') ? ra : (M.byKey && M.byKey.get(ra));
          if (!ia) continue;
          ahead.push({ bvid: normBvid(ia.bvid || ia.key || ra), cover: fixU(ia.cover || ia.pic || '') });
        }
        prefetchRows(ahead, 0, AHEAD_ROWS);
      }
    }catch(e){ logErr(e); }
  }
  function scheduleQueue(){
    if (qRaf) return;
    qRaf = requestAnimationFrame(function(){ qRaf = 0; try{ renderQueue(false); }catch(e){ logErr(e); } });
  }
  function bindQList(el){
    if (el.__bm14Bound) return;
    el.__bm14Bound = 1;
    el.addEventListener('scroll', scheduleQueue, { passive: true });
    el.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('.bm9-actbar') || t.closest('.bm9-ab')) return;
      var row = t.closest('.psq-row');
      if (!row || !el.contains(row)) return;
      var idx = parseInt(row.getAttribute('data-qi'), 10);
      if (!isFinite(idx)) return;
      try{ if (window.__bmMain && window.__bmMain.playIndex) window.__bmMain.playIndex(idx, true); }catch(err){}
    });
  }
  function ensureQueueVirt(){
    var old = $('psqList');
    if (!old) return false;
    if (old.getAttribute('data-bm14-virt') === 'queue'){
      if (qListEl !== old) qListEl = old;
      bindQList(old);
      return true;
    }
    var nb = document.createElement('div');
    nb.className = old.className || 'psq-list';
    nb.id = 'psqList';
    nb.setAttribute('data-bm14-virt', 'queue');
    /* 阻止旧的原生队列脚本再给本节点绑定它的滚动/点击监听（它仍会用 getElementById 找到本节点，
       每 900ms 尝试按旧窗口重绘；下面的 MutationObserver 会立刻夺回并恢复我们的 16 行 overscan 窗口） */
    nb.__psqScrollBound = true;
    nb.__psqDelegBound = true;
    var oldTop = old.scrollTop || 0;
    if (old.parentNode) old.parentNode.replaceChild(nb, old);
    try{ nb.scrollTop = oldTop; }catch(e){}
    qListEl = nb;
    qSig = ''; qLastPrefetchEnd = -1;
    bindQList(nb);
    renderQueue(true);
    try{
      var moQ = new MutationObserver(function(){
        try{
          if (!nb.isConnected) return;
          if (nb.__bm14Self) return;
          var kidsQ = nb.children, foreign = false, cnt = 0, minQ = 1e9, maxQ = -1;
          for (var iq = 0; iq < kidsQ.length; iq++){
            var cq = kidsQ[iq];
            if (!cq.classList || !cq.classList.contains('psq-row')) continue;
            if (!cq.__bm14Owned){ foreign = true; break; }
            cnt++;
            var qv = parseInt(cq.getAttribute('data-qi'), 10);
            if (isFinite(qv)){ if (qv < minQ) minQ = qv; if (qv > maxQ) maxQ = qv; }
          }
          var ex = nb.__bm14Expect;
          var outOfSync = false;
          if (ex && (cnt !== (ex.end - ex.start) || minQ !== ex.start || maxQ !== (ex.end - 1))) outOfSync = true;
          if (foreign || outOfSync){
            /* 旧的原生队列脚本（900ms 定时器）刚把窗口改回 ±6 行：立刻按我们的 16 行 overscan 重建 */
            nb.__bm14Self = true;
            try{ qSig = ''; renderQueue(true); }finally{ nb.__bm14Self = false; }
          }
        }catch(eq){ logErr(eq); }
      });
      moQ.observe(nb, { childList: true });
    }catch(e){}
    try{
      if (window.__bmUiPolish) window.__bmUiPolish.syncQueue = function(){ renderQueue(true); return true; };
    }catch(e){}
    /* 新节点继承了滚动位置？旧节点已脱离，重新从 0 开始（原行为：初始 0 / 切歌时保持） */
    return true;
  }

  /* ======================================================================
   * F. 本地歌单 / 当前队列虚拟列表接管（#plmQList）：BUF 7→14 + 预取
   * ====================================================================== */
  var P_ROW_H = 70;
  var plmBox = null, plmInner = null, plmRaf = 0, plmSig = '', plmArgs = null, plmNeedJump = true, plmListBound = false, plmLastPrefetchEnd = -1;
  var plmCustomActive = false, plmScrollMem = 0, plmEverShown = false, plmRestoreScroll = 0;
  function isCustomPlm(){
    try{
      var w9 = window.__bmW9Lists;
      if (!w9 || !w9.getSort) return false;
      return w9.getSort('plm-queue') !== 'default' || !!w9.getFilter('plm-queue');
    }catch(e){ return false; }
  }
  function plmVStatsHtml(it, skey, cacheData){
    function fmtN(n){ n = Number(n); if (!isFinite(n)) return ''; n = Number(n); return n >= 1e4 ? (n / 1e4).toFixed(1).replace(/\.0$/, '') + '万' : String(Math.round(n)); }
    var live = cacheData || statCacheFor(skey) || {};
    var st = (it && it.stat) || {};
    var vw = live.view != null ? live.view : (it.view || it.play || st.view || st.play);
    var lk = live.like != null ? live.like : (it.like || st.like);
    var fv = (live.favorite != null ? live.favorite : live.fav) != null ? (live.favorite != null ? live.favorite : live.fav) : (it.favorite || st.favorite);
    var h = '';
    if (vw != null) h += '<span>▶ ' + fmtN(vw) + '</span>';
    if (lk != null) h += '<span>♥ ' + fmtN(lk) + '</span>';
    if (fv != null) h += '<span>★ ' + fmtN(fv) + '</span>';
    return h;
  }
  function statCacheFor(skey){
    var c = statCache.get(skey);
    return (c && c.d && c.d.ok) ? c.d : null;
  }
  function plmRowHtml(idx, key, it, cur, escaper, fmtTime){
    var bvid = normBvid(it.bvid || key);
    var u = fixU(it.cover || it.pic || '');
    var title = it.title || it.bvid || key;
    var up = it.upper || '未知UP';
    var dur = fmtTime ? fmtTime(it.duration || it.dur || 0) : fmtDur(it.duration || 0);
    var th = u ? '<img class="plm-thumb pm-vth" src="' + escaper(u) + '" decoding="async" referrerpolicy="no-referrer" alt="">'
               : '<span class="plm-thumb pm-vth pm-vth-ph">♪</span>';
    var e = escaper || esc;
    return '<span class="plm-idx">' + (cur ? '▶' : (idx + 1)) + '</span>'
      + th
      + '<div class="plm-info" data-plm-play="' + idx + '" title="点击播放这首"><div class="plm-t">' + e(title) + '</div><div class="plm-s">' + e(up) + ' · ' + e(dur) + '</div><div class="plm-mini-stats pm-vstats" data-bm14-vstats="' + e(bvid) + '">' + plmVStatsHtml(it, bvid, null) + '</div></div>'
      + '<div class="plm-acts">'
      + '<button type="button" class="plm-ab" data-plmqact="up" data-i="' + idx + '" title="上移一位">↑</button>'
      + '<button type="button" class="plm-ab" data-plmqact="down" data-i="' + idx + '" title="下移一位">↓</button>'
      + '<button type="button" class="plm-ab" data-plmqact="next" data-i="' + idx + '" title="插播到下一首">插</button>'
      + '<button type="button" class="plm-ab" data-plmqact="save" data-i="' + idx + '" title="存入本地歌单">存</button>'
      + '<button type="button" class="plm-ab" data-plmqact="del" data-i="' + idx + '" title="从队列移除">×</button>'
      + '</div>';
  }
  function bindPlmBox(el){
    if (el.__bm14Bound) return;
    el.__bm14Bound = 1;
    el.addEventListener('scroll', function(){
      plmScrollMem = el.scrollTop || 0;
      if (plmRaf) return;
      plmRaf = requestAnimationFrame(function(){ plmRaf = 0; try{ renderPlmDefault(plmArgs, false); }catch(e){ logErr(e); } });
    }, { passive: true });
  }
  function ensurePlmBox(){
    var cur = $('plmQList');
    if (!cur) return null;
    if (cur === plmBox && cur.isConnected && !cur.classList.contains('pm-vlist-custom')) return plmBox;
    var pop = $('plMgrPop');
    var popVisible = !!(pop && !pop.classList.contains('hidden'));
    var keepScroll = (popVisible && plmEverShown) ? plmScrollMem : 0;
    var nb = document.createElement('div');
    nb.className = 'plm-list pm-virt pm-v14-virt';
    nb.id = 'plmQList';
    nb.setAttribute('data-bm14-virt', 'plm');
    nb.innerHTML = '';
    if (cur.parentNode) cur.parentNode.replaceChild(nb, cur);
    plmBox = nb; plmInner = null; plmSig = ''; plmLastPrefetchEnd = -1;
    /* 新节点内容高度还是 0，直接写 scrollTop 会被夹成 0；先记下，等内容高度建好后再恢复 */
    plmRestoreScroll = keepScroll > 0 ? keepScroll : 0;
    if (keepScroll > 0) plmNeedJump = false;
    bindPlmBox(nb);
    return plmBox;
  }
  function renderPlmDefault(args, force){
    try{
      if (!args || !args.queue) return;
      if (isCustomPlm()) return;
      var curBox0 = $('plmQList');
      if (curBox0 && curBox0.classList.contains('pm-vlist-custom')) return;
      plmArgs = args;
      var pop = $('plMgrPop');
      var hidden = !pop || pop.classList.contains('hidden');
      if (hidden){ plmNeedJump = true; plmEverShown = false; plmScrollMem = 0; plmRestoreScroll = 0; return; }
      plmEverShown = true;
      var box = ensurePlmBox();
      if (!box) return;
      var q = args.queue, by = args.byKey, qf = String(args.filter || '').trim();
      var vis = [];
      for (var i = 0; i < q.length; i++){
        var it = by && by.get ? by.get(q[i]) : null;
        if (!it) continue;
        if (qf && args.match && !args.match(it, qf)) continue;
        vis.push(i);
      }
      if (plmRestoreScroll > 0){
        /* 重建节点后先撑起内容高度，再恢复滚动位置，避免 scrollTop 被夹回 0 导致“跳回顶部” */
        if (!plmInner || !plmInner.isConnected){
          box.innerHTML = '<div class="pm-vinner" id="pmVInner"></div>';
          plmInner = $('pmVInner');
        }
        plmInner.style.height = (vis.length * P_ROW_H) + 'px';
        try{ box.scrollTop = plmRestoreScroll; }catch(e){}
        plmRestoreScroll = 0;
        plmSig = '';
      }
      var viewH = Math.max(box.clientHeight || 0, 360);
      var st = box.scrollTop || 0;
      if (plmNeedJump){
        var curPos = (typeof args.qIndex === 'number') ? vis.indexOf(args.qIndex) : -1;
        if (curPos < 0 && args.curKey){
          for (var j = 0; j < vis.length; j++){ if (q[vis[j]] === args.curKey){ curPos = j; break; } }
        }
        if (curPos >= 0){
          var nRows = Math.max(8, Math.floor(viewH / P_ROW_H));
          box.scrollTop = Math.max(0, curPos - Math.floor(nRows / 2)) * P_ROW_H;
          st = box.scrollTop;
        }
        plmNeedJump = false;
      }
      var start = Math.max(0, Math.floor(st / P_ROW_H) - P_OVERS);
      var end = Math.min(vis.length, Math.ceil((st + viewH) / P_ROW_H) + P_OVERS);
      if (end <= start) end = Math.min(vis.length, start + 1);
      var sig = q.length + '|' + qf + '|' + args.qIndex + '|' + (args.curKey || '') + '|' + vis.length + '|' + start + '|' + end;
      if (!force && sig === plmSig) return;
      plmSig = sig;
      if (!plmInner || !plmInner.isConnected){
        box.innerHTML = '<div class="pm-vinner" id="pmVInner"></div>';
        plmInner = $('pmVInner');
      }
      plmInner.style.height = (vis.length * P_ROW_H) + 'px';
      var oldByKey = new Map();
      var kids = plmInner.children;
      for (var ci = 0; ci < kids.length; ci++){
        var ch = kids[ci];
        var rk0 = ch.getAttribute('data-rkey');
        if (rk0) oldByKey.set(rk0, ch);
      }
      var escaper = args.esc || esc;
      var fmtTime = args.fmtTime || fmtDur;
      var frag = document.createDocumentFragment();
      for (var k = start; k < end; k++){
        var idx = vis[k];
        var it2 = by.get(q[idx]);
        if (!it2) continue;
        var cur2 = (idx === args.qIndex);
        var key = String(q[idx] || it2.key || '');
        var rkey = idx + '|' + key;
        var bv = normBvid(it2.bvid || key);
        var row = oldByKey.get(rkey);
        oldByKey.delete(rkey);
        if (row){
          row.classList.toggle('cur', !!cur2);
          row.style.top = (k * P_ROW_H) + 'px';
          var posEl = row.querySelector('.plm-idx');
          if (posEl){ var pt = cur2 ? '▶' : String(idx + 1); if (posEl.textContent !== pt) posEl.textContent = pt; }
          var vs = row.querySelector('.pm-vstats');
          if (vs){
            var cd = statCacheFor(bv);
            if (cd){ var nh = plmVStatsHtml(it2, bv, cd); if (vs.innerHTML !== nh) vs.innerHTML = nh; }
          }
        } else {
          row = document.createElement('div');
          row.className = 'plm-row pm-vrow' + (cur2 ? ' cur' : '');
          row.setAttribute('data-rkey', rkey);
          row.setAttribute('data-bm9-row', 'plm-queue');
          row.setAttribute('data-bm9-key', key);
          row.setAttribute('data-bm9-bvid', bv);
          row.setAttribute('data-bm9-ord', String(idx));
          row.setAttribute('data-plm-row', String(idx));
          row.setAttribute('data-skey', bv);
          row.style.top = (k * P_ROW_H) + 'px';
          row.innerHTML = plmRowHtml(idx, key, it2, cur2, escaper, fmtTime);
        }
        frag.appendChild(row);
      }
      oldByKey.forEach(function(ch){ if (ch.parentNode === plmInner) plmInner.removeChild(ch); });
      plmInner.appendChild(frag);
      plmCustomActive = false;
      state.plm = { rows: end - start, start: start, end: end, renders: (state.plm.renders || 0) + 1, overscan: P_OVERS, total: vis.length, active: true, custom: false };
      /* 预取窗口之后的封面 + 统计 */
      if (end > plmLastPrefetchEnd - 4 || force){
        plmLastPrefetchEnd = end;
        var ahead = [];
        for (var a = end; a < Math.min(vis.length, end + AHEAD_ROWS); a++){
          var i3 = vis[a], it3 = by.get(q[i3]); if (!it3) continue;
          ahead.push({ bvid: normBvid(it3.bvid || it3.key || q[i3]), cover: fixU(it3.cover || it3.pic || '') });
        }
        prefetchRows(ahead, 0, AHEAD_ROWS);
      }
    }catch(e){ logErr(e); }
  }
  var plmCustomSeen = false;
  function hookPlmVirt(){
    try{
      var w9c = window.__bmPlmVirtRender;
      if (typeof w9c !== 'function' || w9c.__bm14Wrapped) return;
      var wrapped = function(args){
        try{
          if (isCustomPlm()){
            state.plm.active = false;
            state.plm.custom = true;
            plmCustomActive = true;
            plmCustomSeen = true;
            plmSig = '';
            return w9c.apply(this, arguments);
          }
          var f = plmCustomSeen;
          plmCustomSeen = false;
          if (f) plmSig = '';
          renderPlmDefault(args, f);
        }catch(e){ logErr(e); }
      };
      wrapped.__bm14Wrapped = true;
      wrapped.__bm14Orig = w9c;
      window.__bmPlmVirtRender = wrapped;
    }catch(e){ logErr(e); }
  }

  /* ======================================================================
   * G. 统一列表 / K歌 / 屏保：滚动预取提前量（封面 + 统计）
   * ====================================================================== */
  var uniBound = new WeakSet();
  var lastContPrefetch = 0;
  function prefetchFromContainer(el, rowSel, infoFromRow){
    if (!el || !el.isConnected) return 0;
    var cr = el.getBoundingClientRect();
    if (cr.width < 20 || cr.height < 20) return 0;
    var rows = Array.prototype.slice.call(el.querySelectorAll(rowSel));
    if (!rows.length) return 0;
    var last = -1;
    for (var i = 0; i < rows.length; i++){
      var r = rows[i].getBoundingClientRect();
      if (r.bottom > cr.top && r.top < cr.bottom) last = i;
    }
    if (last < 0) last = 0;
    var out = [];
    for (var k = last + 1; k < Math.min(rows.length, last + 1 + AHEAD_ROWS); k++){
      var inf = infoFromRow(rows[k]);
      if (inf && (inf.bvid || inf.cover)) out.push(inf);
    }
    if (out.length) prefetchRows(out, 0, AHEAD_ROWS);
    return out.length;
  }
  function bindScrollPrefetch(el, rowSel, infoFromRow){
    if (!el || uniBound.has(el)) return;
    uniBound.add(el);
    var tm = 0;
    el.addEventListener('scroll', function(){
      if (tm) return;
      tm = setTimeout(function(){
        tm = 0;
        try{ prefetchFromContainer(el, rowSel, infoFromRow); }catch(e){ logErr(e); }
      }, 70);
    }, { passive: true });
  }
  function rowInfoUnified(row){
    if (!row) return null;
    var info = row.__bm9Info || null;
    var bvid = normBvid((info && (info.bvid || info.key)) || row.getAttribute('data-bm9-bvid') || row.getAttribute('data-bm9-key') || '');
    var cover = (info && (info.cover || info.pic)) || '';
    if (!cover){ var img = row.querySelector('img'); if (img) cover = img.getAttribute('src') || ''; }
    return { bvid: bvid, cover: fixU(cover) };
  }
  function rowInfoKw(row){
    if (!row) return null;
    var key = row.getAttribute('data-kw-key') || '';
    var info = row.__bm9Info || null;
    var bvid = normBvid((info && (info.bvid || info.key)) || key);
    var cover = (info && (info.cover || info.pic)) || '';
    if (!cover){ var img = row.querySelector('img'); if (img) cover = img.getAttribute('src') || ''; }
    return { bvid: bvid, cover: fixU(cover) };
  }
  function rowInfoPlm(row){
    if (!row) return null;
    var info = row.__bm9Info || null;
    var bvid = normBvid((info && (info.bvid || info.key)) || row.getAttribute('data-skey') || row.getAttribute('data-bm9-bvid') || row.getAttribute('data-bm9-key') || '');
    var cover = (info && (info.cover || info.pic)) || '';
    if (!cover){ var img = row.querySelector('img'); if (img) cover = img.getAttribute('src') || ''; }
    return { bvid: bvid, cover: fixU(cover) };
  }
  function ensureUnifiedPrefetch(){
    var ov = $('bm9List');
    if (ov) bindScrollPrefetch(ov, '.bm9-row', rowInfoUnified);
    var k1 = $('kwListKara'), k2 = $('kwListWall');
    if (k1) bindScrollPrefetch(k1, '.kw-row', rowInfoKw);
    if (k2) bindScrollPrefetch(k2, '.kw-row', rowInfoKw);
    var pq = $('plmQList');
    if (pq) bindScrollPrefetch(pq, '.plm-row', rowInfoPlm);
  }
  function prefetchContainersPeriodic(){
    var now = Date.now();
    if (now - lastContPrefetch < 900) return;
    lastContPrefetch = now;
    try{ prefetchFromContainer($('bm9List'), '.bm9-row', rowInfoUnified); }catch(e){}
    try{ prefetchFromContainer($('plmQList'), '.plm-row', rowInfoPlm); }catch(e){}
    try{ prefetchFromContainer($('kwListKara'), '.kw-row', rowInfoKw); }catch(e){}
    try{ prefetchFromContainer($('kwListWall'), '.kw-row', rowInfoKw); }catch(e){}
  }

  /* ======================================================================
   * H. 封面卡 / 底栏 ♥喜欢 ＋添加 按钮
   * ====================================================================== */
  function curInfo(){
    var M = window.__bmMain;
    if (!M || !M.curKey) return null;
    var key = String(M.curKey), it = null;
    try{ it = M.byKey && M.byKey.get ? M.byKey.get(key) : null; }catch(e){}
    if (!it) it = { key: key };
    var itKey = String(it.key || key);
    return { key: itKey, bvid: normBvid(it.bvid || itKey), title: String(it.title || it.name || itKey), upper: String(it.upper || it.author || ''), duration: Number(it.duration || 0) || 0, cover: fixU(it.cover || it.pic || '') };
  }
  function isCurLiked(){
    var inf = curInfo(); if (!inf) return false;
    try{
      var w9 = window.__bmW9Lists;
      if (!w9 || !w9.likedKeys) return false;
      var arr = w9.likedKeys() || [];
      for (var i = 0; i < arr.length; i++){
        var x = String(arr[i] || '');
        if (x === inf.key || x === inf.bvid || normBvid(x) === inf.bvid) return true;
      }
    }catch(e){}
    return false;
  }
  function refreshPairState(){
    var on = isCurLiked();
    var btns = document.querySelectorAll('.bm14-pair-btn, .bm14-pb-btn');
    for (var i = 0; i < btns.length; i++){
      var b = btns[i];
      if (b.classList.contains('bm14-like-btn') || b.classList.contains('bm14-pb-like')){
        if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        var pr = on ? 'true' : 'false';
        if (b.getAttribute('aria-pressed') !== pr) b.setAttribute('aria-pressed', pr);
        var tip = on ? '已喜欢（点击取消喜欢）' : '喜欢：自动加入固定的「❤ 我喜欢」本地歌单（复用统一歌单逻辑）';
        if (b.title !== tip) b.title = tip;
      }
    }
  }
  function pairLikeClick(btn, e){
    if (e){ try{ e.preventDefault(); e.stopPropagation(); }catch(err){} }
    var info = curInfo();
    if (!info){ fbToast('先播放一首歌，再点喜欢'); return; }
    var w9 = window.__bmW9Lists;
    if (!w9 || typeof w9.like !== 'function'){ fbToast('统一歌单功能尚未就绪'); return; }
    if (btn && btn.disabled) return;
    if (btn) btn.disabled = true;
    Promise.resolve(w9.like(info)).then(function(){
      if (btn) btn.disabled = false;
      refreshPairState();
    }).catch(function(err){
      if (btn) btn.disabled = false;
      logErr(err);
      refreshPairState();
    });
  }
  function pairPlusClick(btn, e){
    if (e){ try{ e.preventDefault(); e.stopPropagation(); }catch(err){} }
    var info = curInfo();
    if (!info){ fbToast('先播放一首歌，再点添加'); return; }
    var w9 = window.__bmW9Lists;
    if (!w9 || typeof w9.openAddPop !== 'function'){ fbToast('统一歌单功能尚未就绪'); return; }
    try{ w9.openAddPop(btn, info); }catch(err){ logErr(err); }
  }
  function mkPairBtn(btnId, cls, ico, label, title){
    var b = document.createElement('button');
    b.type = 'button'; b.id = btnId; b.className = cls;
    b.title = title;
    b.setAttribute('aria-label', ico + ' ' + label);
    if (cls.indexOf('like') >= 0) b.setAttribute('aria-pressed', 'false');
    b.innerHTML = '<span class="bm14-pair-ico" aria-hidden="true">' + ico + '</span><span class="bm14-pair-label">' + esc(label) + '</span>';
    return b;
  }
  function ensurePairs(){
    /* 1) 封面卡 biliOpsBar 内（收藏按钮所在操作条）：♥ 喜欢 / ＋ 添加（直接作为 grid 子项，第二行各占 2 列） */
    var bar = $('biliOpsBar');
    if (bar && !$('bm14CardLike')){
      var bLike = mkPairBtn('bm14CardLike', 'bo-btn bm14-pair-btn bm14-like-btn', '♥', '喜欢', '喜欢：自动加入固定的「❤ 我喜欢」本地歌单（再次点击取消）');
      var bPlus = mkPairBtn('bm14CardPlus', 'bo-btn bm14-pair-btn bm14-plus-btn', '＋', '添加', '添加到歌单：喜欢 / K歌 / 屏保 / 任意本地歌单 / 新建');
      bLike.addEventListener('click', function(e){ pairLikeClick(bLike, e); });
      bPlus.addEventListener('click', function(e){ pairPlusClick(bPlus, e); });
      bar.appendChild(bLike); bar.appendChild(bPlus);
    }
    /* 2) 底栏左下 pb-left（封面+歌名组） */
    var pbLeft = document.querySelector('.playerbar .pb-left');
    if (pbLeft && !$('bm14PbPair')){
      var pw = document.createElement('span');
      pw.id = 'bm14PbPair';
      pw.className = 'bm14-pb-pair';
      var pLike = mkPairBtn('bm14PbLike', 'bm14-pb-btn bm14-pb-like bm14-like-btn', '♥', '喜欢', '喜欢：自动加入固定的「❤ 我喜欢」本地歌单（再次点击取消）');
      var pPlus = mkPairBtn('bm14PbPlus', 'bm14-pb-btn bm14-pb-plus bm14-plus-btn', '＋', '添加', '添加到歌单：喜欢 / K歌 / 屏保 / 任意本地歌单 / 新建');
      pLike.addEventListener('click', function(e){ pairLikeClick(pLike, e); });
      pPlus.addEventListener('click', function(e){ pairPlusClick(pPlus, e); });
      pw.appendChild(pLike); pw.appendChild(pPlus);
      var meta = pbLeft.querySelector('.pb-meta');
      if (meta && meta.nextSibling) pbLeft.insertBefore(pw, meta.nextSibling);
      else pbLeft.appendChild(pw);
    }
    refreshPairState();
  }
  /* 防止点击按钮冒泡触发卡片 hover/拖动或歌单弹窗外部关闭 */
  document.addEventListener('pointerdown', function(e){
    var t = e.target;
    if (t && t.closest && t.closest('#bm14OpsPair, .bm14-pair-btn, .bm14-pb-btn')){ try{ e.stopPropagation(); }catch(err){} }
  }, true);

  /* ======================================================================
   * I. 歌词/评论版式设置（顶部布局面板）+ 歌词关闭去重
   * ====================================================================== */
  var autoOpened = false, userClosedWhileHidden = false;
  function loadCmlay(){
    var v = safeJsonGet(LS_CM, null);
    var m = (v && v.mode) ? String(v.mode) : 'side';
    if (CM_MODES.indexOf(m) < 0) m = 'side';
    state.mode = m;
    try{ document.body.setAttribute('data-bm14-cmlay', m); }catch(e){}
  }
  function persistCmlay(){
    safeJsonSet(LS_CM, { v: 1, mode: state.mode, ts: Date.now() });
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  }
  function updateCmlayUi(){
    var seg = $('bm14CmlaySeg'); if (!seg) return;
    var btns = seg.querySelectorAll('[data-bm14-cmlay]');
    for (var i = 0; i < btns.length; i++){
      var on = btns[i].getAttribute('data-bm14-cmlay') === state.mode;
      if (btns[i].classList.contains('on') !== on) btns[i].classList.toggle('on', on);
      btns[i].setAttribute('aria-pressed', on ? 'true' : 'false');
    }
  }
  function onCmlayClick(e){
    var t = e.target;
    var b = t && t.closest ? t.closest('[data-bm14-cmlay]') : null;
    if (!b) return;
    if (!b.closest || !b.closest('#bm14CmlaySeg')) return;
    try{ e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation(); }catch(err){}
    setCmlay(b.getAttribute('data-bm14-cmlay'));
  }
  function bindCmlayClick(){
    if (window.__bm14CmlayClickBound) return;
    window.__bm14CmlayClickBound = true;
    /* W10 的窗口捕获点击处理会对弹层内非 [data-c9-show] 的点击 stopPropagation，这里在同一个 window 捕获阶段补一个监听（同节点仍会执行） */
    window.addEventListener('click', onCmlayClick, true);
  }
  function setCmlay(m){
    /* W63：歌曲列表与评论已合并为同一卡片，不再切换「并排/独占/歌词收起后展开」版式 */
    if (window.__bm63TabsActive && window.__bm63TabsActive()){
      try{ fbToast('歌曲列表与评论同框：用卡片头页签或底部「评论」滑动切换，右上「合并/分体」可调', 1800); }catch(e63){}
      try{ var pop63 = $('bmW9LayoutPop'); if (pop63 && pop63.classList.contains('on')) pop63.classList.remove('on'); }catch(e63b){}
      return state.mode;
    }
    if (CM_MODES.indexOf(m) < 0) m = 'side';
    state.mode = m;
    try{ document.body.setAttribute('data-bm14-cmlay', m); }catch(e){}
    /* 切换模式时重置自动打开标记，避免残留 bm14-cm-auto */
    if (autoOpened){ autoOpened = false; }
    userClosedWhileHidden = false;
    persistCmlay();
    updateCmlayUi();
    syncCmlayState();
    /* 选完即收起顶部布局面板（与用户预期一致，也避免面板挡住评论/歌词） */
    try{
      var pop = $('bmW9LayoutPop');
      if (pop && pop.classList.contains('on')) pop.classList.remove('on');
      var lbtn = $('bmW10LayoutBtn'); if (lbtn) lbtn.classList.remove('on');
      document.body.classList.remove('bm-w10-layout-open');
    }catch(e){}
    fbToast('歌词 / 评论版式：' + CM_LABEL[m], 1700);
    return state.mode;
  }
  function ensureCmlayUi(){
    bindCmlayClick();
    var pop = $('bmW9LayoutPop');
    if (!pop || $('bm14CmlaySeg')) { updateCmlayUi(); return; }
    var wrap = document.createElement('div');
    wrap.className = 'bm14-cmseg-wrap';
    wrap.innerHTML = '<div class="c9-pop-title">歌词 / 评论版式</div>'
      + '<div class="bm14-cmseg" id="bm14CmlaySeg" role="group" aria-label="歌词与评论区版式">'
      + '<button type="button" class="c9-btn bm14-cm-btn" data-bm14-cmlay="side" aria-pressed="false" title="并排：歌词与评论同时显示，评论打开时自动均衡三卡宽度">并排</button>'
      + '<button type="button" class="c9-btn bm14-cm-btn" data-bm14-cmlay="exclusive" aria-pressed="false" title="独占：评论打开时歌词卡让位，评论区独占歌词+右卡整片区域；切回队列恢复歌词">独占</button>'
      + '<button type="button" class="c9-btn bm14-cm-btn bm14-cm-wide" data-bm14-cmlay="afterLyr" aria-pressed="false" title="歌词收起后评论展开：歌词卡收起/隐藏时评论区自动在原区域展开；恢复歌词后回到队列卡">歌词收起后评论展开</button>'
      + '</div>';
    pop.appendChild(wrap);
    wrap.addEventListener('click', onCmlayClick, true);
    updateCmlayUi();
  }
  function lyrCardHidden(){
    var lb = $('lyricBox');
    if (!lb) return true;
    if (lb.classList.contains('c9-off') || lb.classList.contains('hidden') || lb.classList.contains('pm-lc-host')) return true;
    return false;
  }
  function syncCmlayState(){
    try{
      /* W63：同卡片标签模式下不再自动展开/收起评论（避免弹来弹去） */
      if (window.__bm63TabsActive && window.__bm63TabsActive()){
        if (autoOpened) autoOpened = false;
        userClosedWhileHidden = false;
        if (document.body && document.body.classList.contains('bm14-cm-auto')) document.body.classList.remove('bm14-cm-auto');
        return;
      }
      var body = document.body;
      var card = document.querySelector('#stage > .now-card');
      var active = !!(card && card.classList.contains('bm-w6-ws'));
      var open = body.classList.contains('cm-open');
      var hidden = lyrCardHidden();
      var M = window.__bmMain;
      var hasCur = !!(M && M.curKey);
      if (state.mode === 'afterLyr' && active){
        if (hidden && hasCur){
          if (!open && !autoOpened && !userClosedWhileHidden){
            autoOpened = true;
            try{ if (window.__bmW9Card && window.__bmW9Card.setTab) window.__bmW9Card.setTab('comments'); }catch(e){}
            open = body.classList.contains('cm-open');
          }
          if (open && !autoOpened && !userClosedWhileHidden) autoOpened = true;
        } else if (!hidden){
          if (autoOpened){
            if (open){
              try{ if (window.__bmW9Card && window.__bmW9Card.setTab) window.__bmW9Card.setTab('queue'); }catch(e){}
            }
            autoOpened = false;
          }
          userClosedWhileHidden = false;
        }
      } else {
        if (autoOpened){
          if (!hidden && open){
            try{ if (window.__bmW9Card && window.__bmW9Card.setTab) window.__bmW9Card.setTab('queue'); }catch(e){}
          }
          autoOpened = false;
        }
        if (!hidden) userClosedWhileHidden = false;
      }
      /* 用户在歌词隐藏时手动关闭了自动展开的评论 → 不立刻重开，直到歌词恢复/切歌 */
      if (autoOpened && !body.classList.contains('cm-open') && state.mode === 'afterLyr' && hidden){
        autoOpened = false; userClosedWhileHidden = true;
      }
      var wantAutoCls = !!(state.mode === 'afterLyr' && body.classList.contains('cm-open') && hidden && active);
      if (body.classList.contains('bm14-cm-auto') !== wantAutoCls) body.classList.toggle('bm14-cm-auto', wantAutoCls);
      state.autoComments = wantAutoCls;
    }catch(e){ logErr(e); }
  }
  function normalizeLyricOff(){
    try{
      if (window.innerWidth <= 820) return false;
      if (window.innerWidth <= 960 && window.innerHeight <= 520) return false;
      if (document.body.classList.contains('screensaver-mode')) return false;
      var card = document.querySelector('#stage > .now-card');
      if (!card) return false;
      var cls = card.classList;
      if (cls.contains('pm-pure-mode') || cls.contains('pm-fold-stage') || cls.contains('pm-lof-on') || cls.contains('pm-fill-right') || cls.contains('bm-clean-on')) return false;
      var lb = $('lyricBox'); if (!lb) return false;
      var b = window.__bmLyrBridge;
      var shown = (b && typeof b.lyricShownNow === 'boolean') ? b.lyricShownNow : (window.__bmLyricGetShown ? !!window.__bmLyricGetShown() : true);
      var nativeOff = (!shown) || lb.classList.contains('hidden') || lb.classList.contains('pm-lc-host');
      var foldedDual = cls.contains('bm-w2-folded') || cls.contains('bm-lc-host-on') || lb.classList.contains('bm-qfill-on');
      var bootPending = bootLyricOffPending && !state.normalizedLyricOff;
      if (!nativeOff && !foldedDual && !bootPending) return false;
      /* 归一化：原生歌词先恢复为「显示」，改由卡片工作区把歌词卡隐藏（只保留唱片卡+队列卡，单一歌单列表） */
      try{ if (typeof window.__bmLyricSetShown === 'function') window.__bmLyricSetShown(true); }catch(e){}
      try{
        lb.classList.remove('hidden', 'pm-lc-host', 'bm-qfill-on', 'lyric-text-only-off');
      }catch(e){}
      try{ cls.remove('bm-lc-host-on', 'bm-w2-folded'); }catch(e){}
      var fp = $('bmCollapseFillPanel'); if (fp) fp.style.display = 'none';
      var c9 = window.__bmW9Card;
      var set = false;
      if (c9 && typeof c9.getLayout === 'function' && typeof c9.setShow === 'function'){
        var L = c9.getLayout();
        if (L && L.show && L.show.lyr !== false){
          c9.setShow({ ctl: L.show.ctl !== false, lyr: false, que: L.show.que !== false });
          set = true;
        }
      }
      try{
        if (!cls.contains('bm-w6-ws') && window.__bmW6Ws){
          if (typeof window.__bmW6Ws._sync === 'function') window.__bmW6Ws._sync();
          else if (typeof window.__bmW6Ws.apply === 'function') window.__bmW6Ws.apply();
        }
      }catch(e){}
      /* 歌词卡被收起的归一化状态下，右侧默认回到「歌单·队列」标签（而不是上次停留的评论标签），
         保证默认关歌词后只有一个可见、可滚的歌单列表；afterLyr 模式由 syncCmlayState 自动展开评论 */
      try{
        if (state.mode !== 'afterLyr' && c9 && typeof c9.getLayout === 'function' && typeof c9.setTab === 'function'){
          var Ltab = c9.getLayout() || {};
          if (Ltab.tab === 'comments'){
            c9.setTab('queue');
            set = true;
          }
        }
      }catch(e){}
      try{ if (window.__bmW9Card && typeof window.__bmW9Card._sync === 'function') window.__bmW9Card._sync(); }catch(e){}
      state.normalizedLyricOff++;
      bootLyricOffPending = false;
      return set;
    }catch(e){ logErr(e); return false; }
  }

  /* ======================================================================
   * J. 巡检 / 启动 / API
   * ====================================================================== */
  function patrol(){
    try{ ensurePairs(); }catch(e){ logErr(e); }
    try{ ensureCmlayUi(); }catch(e){ logErr(e); }
    try{ ensureQueueVirt(); }catch(e){ logErr(e); }
    try{ ensureUnifiedPrefetch(); }catch(e){ logErr(e); }
    try{ prefetchContainersPeriodic(); }catch(e){ logErr(e); }
    try{ hookPlmVirt(); }catch(e){ logErr(e); }
    try{ if (!(window.__bmLyricScope && window.__bmLyricScope.version)) normalizeLyricOff(); }catch(e){ logErr(e); }
    try{ syncCmlayState(); }catch(e){ logErr(e); }
    try{ refreshPairState(); }catch(e){ logErr(e); }
    try{
      var M = window.__bmMain;
      var ck = (M && M.curKey) ? String(M.curKey) : '';
      var nowTs = Date.now();
      if (ck && (ck !== state.lastCurKey || !prefM.nowCalls)){
        state.lastCurKey = ck;
        prefM.lastAt = nowTs;
        prefetchNow();
      } else if (ck && (nowTs - (prefM.lastAt || 0)) > 1800){
        /* 每 ~1.8s 轻量刷新当前/下一首预热（已缓存则零请求、零重复） */
        prefM.lastAt = nowTs;
        prefetchNow();
      }
    }catch(e){ logErr(e); }
    try{ renderQueue(false); }catch(e){ logErr(e); }
    try{ if (plmArgs && plmBox && plmBox.isConnected) renderPlmDefault(plmArgs, false); }catch(e){ logErr(e); }
  }

  function statDebug(){
    return {
      net: statM.net, cache: statM.cache, dedupe: statM.dedupe, fail: statM.fail,
      peak: statM.peak, queue: statQ.length, inflight: statInflight.size, maxQueue: statM.maxQueue,
      cacheSize: statCache.size, concurrencyLimit: STAT_MAX_CONC, prefetchReq: statM.prefetchReq,
      covers: { issued: imgM.issued, ok: imgM.ok, fail: imgM.fail, cache: imgM.cache, peak: imgM.peak, queued: imgQ.length, hiQueued: imgQHi.length, limit: IMG_MAX_CONC },
      prefetchNowCalls: prefM.nowCalls, aheadReq: prefM.aheadReq
    };
  }
  function imgState(u){ var r = imgCache.get(fixU(u)); return r ? r.state : ''; }
  function boot(){
    if (state.ready) return;
    loadCmlay();
    loadStatCache();
    installFetch();
    ensurePairs();
    ensureCmlayUi();
    ensureQueueVirt();
    hookPlmVirt();
    window.__bmW14.ready = true;
    state.ready = true;
    prefetchNow(true);
    patrol();
    if (!window.__bmW14Timer) window.__bmW14Timer = setInterval(function(){ try{ patrol(); }catch(e){ logErr(e); } }, 350);
  }
  window.__bmW14 = {
    version: VERSION,
    ready: false,
    lsKeyCm: LS_CM,
    lsKeyStat: LS_STAT,
    camModes: CM_MODES.slice(),
    getState: function(){
      return {
        ready: state.ready, version: VERSION, mode: state.mode, modeLabel: CM_LABEL[state.mode],
        errors: state.errors.slice(),
        normalizedLyricOff: state.normalizedLyricOff,
        autoComments: state.autoComments,
        overscan: { queueRows: Q_OVERS, plmRows: P_OVERS, aheadRows: AHEAD_ROWS, rowH: Q_ROW_H, plmRowH: P_ROW_H },
        queue: { rows: state.queue.rows || 0, start: state.queue.start, end: state.queue.end, renders: state.queue.renders || 0, total: state.queue.total || 0, virtual: !!(qListEl && qListEl.getAttribute('data-bm14-virt') === 'queue') },
        plm: { rows: state.plm.rows || 0, start: state.plm.start, end: state.plm.end, renders: state.plm.renders || 0, active: !!state.plm.active, custom: !!plmCustomActive, virtual: !!plmBox, sort: (function(){ try{ return window.__bmW9Lists ? window.__bmW9Lists.getSort('plm-queue') : ''; }catch(e){ return ''; } })() },
        pairs: { card: !!$('bm14CardLike') && !!$('bm14CardPlus'), footer: !!$('bm14PbPair'), cardButtons: document.querySelectorAll('.bm14-pair-btn').length, footerButtons: document.querySelectorAll('.bm14-pb-btn').length, locations: (($('bm14CardLike') ? 1 : 0) + ($('bm14PbPair') ? 1 : 0)) },
        liked: isCurLiked(),
        stat: statDebug()
      };
    },
    getCmlay: function(){ return state.mode; },
    setCmlay: setCmlay,
    normalizeLyricOff: normalizeLyricOff,
    prefetchNow: function(){ prefetchNow(true); return true; },
    refresh: function(){ patrol(); return true; },
    statDebug: statDebug,
    getStat: getStat,
    imgState: imgState,
    _debug: {
      queueEl: function(){ return qListEl; },
      plmEl: function(){ return plmBox; },
      rawCache: function(){ return statCache; },
      imgCache: function(){ return imgCache; },
      setOverscan: function(q, p){ if (q > 0) { Q_OVERS = q; state.queue.overscan = q; } if (p > 0) { P_OVERS = p; state.plm.overscan = p; } return true; }
    }
  };
  /* 尽早安装 /api/stat 缓存层（解析阶段即拦截，早于页面 DOMContentLoaded 的首批请求） */
  try{ loadStatCache(); installFetch(); loadCmlay(); }catch(e){ logErr(e); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
