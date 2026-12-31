
/* W75：播放队列预生成预热接线（EOF IIFE，幂等，无 rAF，无音频/播放副作用）
 * 数据源只读 window.__bmMain 的 curKey / queue / qIndex / byKey；来源不可靠时退化为仅当前曲。
 * 仅在“当前曲或后 ahead 首（默认 3，可含回绕）”或可见性变化、首次就绪、手动 flush() 时，
 * 经 >=800ms 去抖后 POST /api/pregen/sync；相同载荷指纹不重复发送；失败静默并退避重试。
 * 不调用 /api/pregen/control，不写播放器状态，不触发播放。
 *
 * 可选配置（须在本脚本执行前设置）：
 *   window.__bmPregenSyncOpts = { ahead: 3, debounceMs: 900, intervalMs: 800,
 *                                 retryMs: 15000, includeVisible: true }
 * 只读诊断/测试接口：window.__bmPregenSync = { state, buildPayload, last, flush }
 */
(function(){
  'use strict';
  var W = (typeof window !== 'undefined') ? window : null;
  if (!W) return;
  try { if (W.__bmPregenSync && W.__bmPregenSync.__inited) return; } catch(e0){}

  var ENDPOINT = '/api/pregen/sync';
  var TITLE_MAX = 160;
  var KEY_MAX = 512;

  function pickInt(v, def, min, max){
    var n = Number(v);
    if (!isFinite(n)) return def;
    n = Math.floor(n);
    if (n < min) n = min;
    if (n > max) n = max;
    return n;
  }

  var rawOpts = {};
  try {
    if (W.__bmPregenSyncOpts && typeof W.__bmPregenSyncOpts === 'object') rawOpts = W.__bmPregenSyncOpts;
  } catch(e1){ rawOpts = {}; }
  var AHEAD = pickInt(rawOpts.ahead, 3, 0, 10);
  var DEBOUNCE_MS = pickInt(rawOpts.debounceMs, 900, 800, 10000);
  var INTERVAL_MS = pickInt(rawOpts.intervalMs, 800, 400, 5000);
  var RETRY_MS = pickInt(rawOpts.retryMs, 15000, 3000, 300000);
  var INCLUDE_VISIBLE = rawOpts.includeVisible !== false;

  /* ---------------- 内部状态 ---------------- */
  var timer = null;        // 去抖定时器
  var pollTimer = null;    // 轻量轮询（仅比较几个 key，无 DOM 写入）
  var pending = null;      // {fp, payload, at, force, resolvers[]}
  var inFlight = null;     // {fp, resolvers[], at}
  var queued = null;       // 串行等待中的最新载荷（覆盖旧 queued）
  var lastAttempt = null;  // 最近一次发送记录
  var lastOkFp = '';       // 最近一次成功的载荷指纹

  function unref(t){
    try { if (t && typeof t.unref === 'function') t.unref(); } catch(e){}
    return t;
  }

  function cleanKey(v){
    if (typeof v !== 'string') return '';
    var s = v.replace(/^\s+|\s+$/g, '');
    if (!s || s.length > KEY_MAX) return '';
    return s;
  }

  function readMain(){
    try { return W.__bmMain || null; } catch(e){ return null; }
  }

  function readTitle(byKey, key){
    try {
      if (!byKey || typeof byKey.get !== 'function') return '';
      var it = byKey.get(key);
      if (!it || typeof it !== 'object') return '';
      if (typeof it.title !== 'string') return '';
      var t = it.title.replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
      if (!t) return '';
      return t.length > TITLE_MAX ? t.slice(0, TITLE_MAX) : t;
    } catch(e){ return ''; }
  }

  /* 只读构造载荷；任何来源异常返回 null。返回 {keys,titles,current_key,visible?}。 */
  function buildPayload(){
    var M = readMain();
    if (!M) return null;

    var cur = '';
    try { cur = cleanKey(M.curKey); } catch(e){ return null; }
    if (!cur) return null;

    var keys = [cur];
    var queue = null, qIndex = -1, byKey = null;
    try { queue = M.queue; } catch(e){ queue = null; }
    try { qIndex = M.qIndex; } catch(e){ qIndex = -1; }
    try { byKey = M.byKey; } catch(e){ byKey = null; }
    var hasByKey = !!(byKey && typeof byKey.has === 'function' && typeof byKey.get === 'function');

    if (AHEAD > 0 && Object.prototype.toString.call(queue) === '[object Array]' && queue.length){
      var L = queue.length;
      var idx = -1;
      if (typeof qIndex === 'number' && isFinite(qIndex) && Math.floor(qIndex) === qIndex && qIndex >= 0 && qIndex < L && queue[qIndex] === cur){
        idx = qIndex;
      } else {
        for (var j = 0; j < L; j++){
          if (queue[j] === cur){ idx = j; break; }
        }
      }
      if (idx >= 0){
        for (var step = 1; step <= AHEAD; step++){
          var k = cleanKey(queue[(idx + step) % L]);
          if (!k) continue;
          if (hasByKey && !byKey.has(k)) continue;   // 队列里的失效/未登记条目：不预取、不猜
          if (keys.indexOf(k) < 0) keys.push(k);    // 去重（短队列回绕时自然合并）
        }
      }
      /* idx < 0（当前曲不在队列）时不追加任何后续曲：退化为仅当前曲 */
    }

    var titles = {};
    for (var n = 0; n < keys.length; n++){
      var tt = readTitle(byKey, keys[n]);
      if (tt) titles[keys[n]] = tt;
    }

    var payload = { keys: keys, titles: titles, current_key: cur };
    if (INCLUDE_VISIBLE){
      var vis = true;
      try {
        if (typeof document !== 'undefined' && typeof document.hidden === 'boolean') vis = !document.hidden;
      } catch(e2){ vis = true; }
      payload.visible = vis;
    }
    return payload;
  }

  function copyPayload(p){
    if (!p) return null;
    var titles = {};
    for (var k in p.titles){
      if (Object.prototype.hasOwnProperty.call(p.titles, k)) titles[k] = p.titles[k];
    }
    var o = { keys: p.keys.slice(), titles: titles, current_key: p.current_key };
    if (typeof p.visible === 'boolean') o.visible = p.visible;
    return o;
  }

  function snapAttempt(rec){
    if (!rec) return null;
    return {
      status: rec.status, ok: !!rec.ok, httpStatus: rec.httpStatus || 0,
      error: rec.error || '', at: rec.at || 0, fp: rec.fp || '',
      forced: !!rec.forced, payload: copyPayload(rec.payload)
    };
  }

  function resolveList(list, result){
    if (!list || !list.length) return;
    for (var i = 0; i < list.length; i++){
      try { list[i](result); } catch(e){}
    }
  }

  function attachResolver(target, resolver){
    if (!resolver || !target) return;
    if (!target.resolvers) target.resolvers = [];
    target.resolvers.push(resolver);
  }

  function cancelTimer(){
    if (timer != null){
      try { clearTimeout(timer); } catch(e){}
      timer = null;
    }
  }

  function dropPending(reason){
    cancelTimer();
    if (pending){
      var rs = pending.resolvers;
      pending = null;
      resolveList(rs, { ok: false, reason: reason });
    }
  }

  function dropQueued(reason){
    if (queued){
      var rs = queued.resolvers;
      queued = null;
      resolveList(rs, { ok: false, reason: reason });
    }
  }

  function finishRecord(rec, ok, http, err){
    rec.status = ok ? 'ok' : 'error';
    rec.ok = !!ok;
    rec.httpStatus = http || 0;
    rec.error = err || '';
    rec.at = Date.now();
    if (ok) lastOkFp = rec.fp;
  }

  /* 串行发送：同一时刻至多一个 fetch；期间到来的最新载荷进入 queued，旧 queued 被覆盖。 */
  function dispatch(p){
    if (inFlight){
      if (queued && queued.fp === p.fp){
        queued.resolvers = (p.resolvers || []).concat(queued.resolvers || []);
        return;
      }
      dropQueued('superseded');
      queued = p;
      return;
    }

    var rec = {
      fp: p.fp, payload: copyPayload(p.payload), status: 'sending', ok: false,
      httpStatus: 0, error: '', at: Date.now(), forced: !!p.force
    };
    lastAttempt = rec;
    inFlight = { fp: p.fp, resolvers: p.resolvers || [], at: Date.now() };

    var fetchFn = null;
    try { fetchFn = (typeof W.fetch === 'function') ? W.fetch.bind(W) : null; } catch(e){ fetchFn = null; }

    var pr;
    try {
      if (!fetchFn) throw new Error('fetch_unavailable');
      pr = fetchFn(ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(p.payload),
        credentials: 'same-origin',
        cache: 'no-store',
        keepalive: true
      });
    } catch(err){
      pr = Promise.reject(err);
    }

    Promise.resolve(pr).then(function(res){
      var http = (res && typeof res.status === 'number') ? res.status : 0;
      var httpOk = (http >= 200 && http < 300);
      if (res && res.ok === false) httpOk = false;
      var bodyP;
      if (res && typeof res.json === 'function'){
        bodyP = res.json().catch(function(){ return null; });
      } else if (res && typeof res.text === 'function'){
        bodyP = res.text().catch(function(){ return ''; }).then(function(txt){
          if (typeof txt === 'string' && txt){
            try { return JSON.parse(txt); } catch(e){ return null; }
          }
          return null;
        });
      } else {
        bodyP = Promise.resolve(null);
      }
      return bodyP.then(function(j){
        var ok = httpOk && (!j || j.ok !== false);
        if (ok){
          finishRecord(rec, true, http, '');
        } else {
          var msg = '';
          if (!httpOk) msg = 'http_' + http;
          if (j && j.error) msg += (msg ? ':' : '') + String(j.error).slice(0, 80);
          if (!msg) msg = 'response_not_ok';
          finishRecord(rec, false, http, msg);
        }
      });
    }).catch(function(err){
      finishRecord(rec, false, 0, String((err && err.message) || err || 'network_error').slice(0, 120));
    }).then(function(){
      var result = { ok: !!rec.ok, fp: rec.fp, httpStatus: rec.httpStatus, error: rec.error, at: rec.at };
      var resolvers = (inFlight && inFlight.fp === p.fp) ? inFlight.resolvers : (p.resolvers || []);
      inFlight = null;
      resolveList(resolvers, result);
      if (queued){
        var next = queued;
        queued = null;
        try { dispatch(next); } catch(e){}
      }
    });
  }

  /* 核心调度：force=false 时靠 lastOkFp / 退避跳过重复；force=true 用于手动刷新。 */
  function requestSend(force, resolver){
    var payload;
    try { payload = buildPayload(); } catch(e){ payload = null; }
    if (!payload){
      dropPending('no_payload');
      dropQueued('no_payload');
      if (resolver){ try { resolver({ ok: false, reason: 'no_payload' }); } catch(e){} }
      return { scheduled: false, reason: 'no_payload' };
    }

    var fp;
    try { fp = JSON.stringify(payload); } catch(e){
      if (resolver){ try { resolver({ ok: false, reason: 'exception' }); } catch(e2){} }
      return { scheduled: false, reason: 'exception' };
    }
    var now = Date.now();

    /* 当前期望载荷变了：旧 pending / queued 均作废，避免旧指纹在新状态后发出。 */
    if (pending && pending.fp !== fp) dropPending('superseded');
    if (queued && queued.fp !== fp) dropQueued('superseded');

    if (pending && pending.fp === fp){
      attachResolver(pending, resolver);
      return { scheduled: false, reason: 'pending', fp: fp };
    }
    if (inFlight && inFlight.fp === fp){
      attachResolver(inFlight, resolver);
      return { scheduled: false, reason: 'in_flight', fp: fp };
    }
    if (queued && queued.fp === fp){
      attachResolver(queued, resolver);
      return { scheduled: false, reason: 'queued', fp: fp };
    }

    if (!force){
      if (fp === lastOkFp) return { scheduled: false, reason: 'unchanged', fp: fp };
      if (lastAttempt && lastAttempt.fp === fp && lastAttempt.status === 'error' && (now - lastAttempt.at) < RETRY_MS){
        return { scheduled: false, reason: 'backoff', fp: fp };
      }
    }

    pending = { fp: fp, payload: payload, at: now, force: !!force, resolvers: resolver ? [resolver] : [] };
    cancelTimer();
    timer = unref(setTimeout(function(){
      timer = null;
      var p = pending;
      pending = null;
      if (p){
        try { dispatch(p); } catch(e){ resolveList(p.resolvers, { ok: false, reason: 'exception' }); }
      }
    }, DEBOUNCE_MS));
    return { scheduled: true, fp: fp };
  }

  function tick(){
    try { requestSend(false, null); } catch(e){}
  }

  /* 手动刷新 / 测试用：强制发送当前载荷（仍走去抖），返回 Promise 在请求落定后 resolve。 */
  function flush(){
    return new Promise(function(resolve){
      try {
        requestSend(true, resolve);
      } catch(e){
        try { resolve({ ok: false, reason: 'exception', error: String((e && e.message) || e).slice(0, 80) }); } catch(e2){}
      }
    });
  }

  function stateSnapshot(){
    var p = pending ? { fp: pending.fp, keys: pending.payload.keys.slice(), at: pending.at, force: !!pending.force } : null;
    var inf = inFlight ? { fp: inFlight.fp, keys: (lastAttempt && lastAttempt.fp === inFlight.fp) ? lastAttempt.payload.keys.slice() : [] } : null;
    var q = queued ? { fp: queued.fp, keys: queued.payload.keys.slice() } : null;
    return {
      inited: true, endpoint: ENDPOINT,
      ahead: AHEAD, debounceMs: DEBOUNCE_MS, intervalMs: INTERVAL_MS, retryMs: RETRY_MS, includeVisible: INCLUDE_VISIBLE,
      pending: p, inFlight: inf, queued: q,
      timerArmed: timer != null, pollArmed: pollTimer != null,
      lastOkFp: lastOkFp, last: snapAttempt(lastAttempt)
    };
  }

  /* ---------------- 事件：轻量轮询 + 切歌/队列变化兜底 ---------------- */
  function isSyncTrigger(target){
    try {
      if (!target || typeof target.closest !== 'function') return false;
      return !!target.closest('#w75PregenSyncBtn,[data-bm-pregen-sync],[data-w75-pregen-sync]');
    } catch(e){ return false; }
  }

  function onClick(e){
    try {
      if (e && isSyncTrigger(e.target)) flush();
    } catch(err){}
  }

  function bindEvents(){
    try {
      if (typeof document !== 'undefined' && document.addEventListener){
        document.addEventListener('visibilitychange', tick, { passive: true });
      }
    } catch(e){}
    try {
      var audioEl = (typeof document !== 'undefined' && document.getElementById) ? document.getElementById('audio') : null;
      if (audioEl && audioEl.addEventListener){
        var evs = ['loadstart', 'loadedmetadata', 'playing', 'emptied'];
        for (var i = 0; i < evs.length; i++){
          try { audioEl.addEventListener(evs[i], tick, { passive: true }); } catch(e2){}
        }
      }
    } catch(e){}
    try {
      if (typeof W.addEventListener === 'function'){
        W.addEventListener('bm-playmode-change', tick, { passive: true });
        W.addEventListener('pageshow', tick, { passive: true });
        W.addEventListener('focus', tick, { passive: true });
      }
    } catch(e){}
    try {
      if (typeof document !== 'undefined' && document.addEventListener){
        document.addEventListener('click', onClick, true);
      }
    } catch(e){}
  }

  /* ---------------- 只读诊断接口 ---------------- */
  var api = {};
  Object.defineProperty(api, '__inited', { value: true, enumerable: false });
  Object.defineProperty(api, 'state', {
    enumerable: true,
    get: function(){ try { return stateSnapshot(); } catch(e){ return null; } }
  });
  Object.defineProperty(api, 'last', {
    enumerable: true,
    get: function(){ try { return snapAttempt(lastAttempt); } catch(e){ return null; } }
  });
  Object.defineProperty(api, 'buildPayload', {
    enumerable: true,
    value: function(){ try { return buildPayload(); } catch(e){ return null; } }
  });
  Object.defineProperty(api, 'flush', {
    enumerable: true,
    value: function(){ return flush(); }
  });
  try { Object.freeze(api); } catch(e){}

  try { W.__bmPregenSync = api; } catch(e){ return; }

  try { bindEvents(); } catch(e){}
  try {
    if (typeof setInterval === 'function'){
      pollTimer = unref(setInterval(tick, INTERVAL_MS));
    }
  } catch(e){ pollTimer = null; }

  /* 首次就绪也走去抖；若 __bmMain 尚未加载则等轮询/事件。 */
  tick();
})();

