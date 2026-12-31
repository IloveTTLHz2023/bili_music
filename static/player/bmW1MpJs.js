
(function(){
  if (window.__bmW1MpInit) return;
  window.__bmW1MpInit = true;

  var LS_PLAYED = 'bm_mp_played_v1';
  var LS_CFG = 'bm_mp_cfg_v1';
  var LS_LEGACY_PLAYED = 'mp_played_cache_v1';
  var MODES = ['random3', 'randomAll', 'seqAll', 'customN'];
  var DEFAULT_CFG = { mode:'random3', count:5, skipPlayed:true, markAfterSec:15 };
  var MODE_TEXT = { random3:'随机3P（播完换视频）', randomAll:'随机顺序播完全部 P', seqAll:'按顺序播完所有 P', customN:'只播指定个数 N' };

  var cfg = loadCfg();
  var playedStore = loadPlayedStore();
  var legacyCacheRaw = null, legacyCacheObj = {};
  var pagesCache = {}, pagesProm = {}, pagesFailAt = {};
  var session = null;              // { bvid, plan:[page...], curIdx, round, ts }
  var pendingExpected = null;      // { key, bvid, curIdx }
  var manualPagePick = null;       // { bvid, page, ts }
  var lastSeenKey = '__bm_w1_init__', trackSeq = 0;
  var lastAdvKey = '', lastAdvAt = 0;
  var retryMap = {};
  var popOpen = false, popEl = null, capsuleEl = null, lastAnchorEl = null;
  var inited = false, boundAudio = null;

  var oldMp = window.__bmMultiP || null;
  var origMarkPlayedForTest = oldMp && typeof oldMp.markPlayedForTest === 'function' ? oldMp.markPlayedForTest : null;
  var origResetPlayedForTest = oldMp && typeof oldMp.resetPlayedForTest === 'function' ? oldMp.resetPlayedForTest : null;
  var origSetCfg = oldMp && typeof oldMp.setCfg === 'function' ? oldMp.setCfg : null;

  var prog = { key:'', bvid:'', pno:0, acc:0, lastWall:0, lastMediaT:0, marked:false };

  function clampInt(v, lo, hi, dft){
    v = parseInt(v, 10);
    if (!isFinite(v)) v = dft;
    return Math.max(lo, Math.min(hi, v));
  }
  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return null; } }
  function shuffleArr(arr){
    var a = arr.slice();
    for (var i = a.length - 1; i > 0; i--){
      var j = Math.floor(Math.random() * (i + 1));
      var t = a[i]; a[i] = a[j]; a[j] = t;
    }
    return a;
  }

  function normalizeMode(m, hasCustomCount){
    if (m === 'random3' || m === 'randomAll' || m === 'seqAll' || m === 'customN') return m;
    if (m === 'seq_all') return 'seqAll';
    if (m === 'rand_all') return 'randomAll';
    if (m === 'sample') return hasCustomCount ? 'customN' : 'random3';
    return '';
  }

  function loadCfg(){
    var out = Object.assign({}, DEFAULT_CFG), raw = null;
    try{ raw = JSON.parse(localStorage.getItem(LS_CFG) || 'null'); }catch(e){}
    if (raw && typeof raw === 'object'){
      var m = normalizeMode(raw.mode, Number(raw.count) !== 3 && raw.count != null);
      if (m) out.mode = m;
      if (raw.count != null) out.count = clampInt(raw.count, 1, 20, DEFAULT_CFG.count);
      if (typeof raw.skipPlayed === 'boolean') out.skipPlayed = raw.skipPlayed;
      if (raw.markAfterSec != null) out.markAfterSec = clampInt(raw.markAfterSec, 3, 120, 15);
    }
    return out;
  }

  function saveCfg(){
    try{ localStorage.setItem(LS_CFG, JSON.stringify(cfg)); }catch(e){}
  }

  function sanitizeEntry(v){
    var e = { pages:{}, updatedAt:Date.now(), round:1, lastPlan:[] };
    if (v && typeof v === 'object'){
      var src = (v.pages && typeof v.pages === 'object') ? v.pages : v;
      for (var k in src){
        if (!Object.prototype.hasOwnProperty.call(src, k)) continue;
        if (k === 'updatedAt' || k === 'round' || k === 'lastPlan') continue;
        var n = parseInt(k, 10);
        if (isFinite(n) && n > 0) e.pages[String(n)] = src[k] || Date.now();
      }
      if (Number(v.updatedAt) > 0) e.updatedAt = Number(v.updatedAt);
      if (Number(v.round) >= 1) e.round = Math.floor(Number(v.round));
      if (Array.isArray(v.lastPlan)) e.lastPlan = v.lastPlan.map(function(x){ return parseInt(x, 10); }).filter(function(n){ return isFinite(n) && n > 0; });
    }
    return e;
  }

  function loadPlayedStore(){
    var raw = {}, out = {};
    try{ raw = JSON.parse(localStorage.getItem(LS_PLAYED) || '{}') || {}; }catch(e){ raw = {}; }
    if (raw && typeof raw === 'object'){
      for (var bv in raw){ if (Object.prototype.hasOwnProperty.call(raw, bv) && raw[bv]) out[bv] = sanitizeEntry(raw[bv]); }
    }
    return out;
  }

  function savePlayed(){
    try{ localStorage.setItem(LS_PLAYED, JSON.stringify(playedStore)); }catch(e){}
  }

  function ensureEntry(bvid){
    bvid = String(bvid || '').split('#')[0];
    if (!playedStore[bvid]) playedStore[bvid] = { pages:{}, updatedAt:Date.now(), round:1, lastPlan:[] };
    if (!playedStore[bvid].pages) playedStore[bvid].pages = {};
    if (!(playedStore[bvid].round >= 1)) playedStore[bvid].round = 1;
    if (!Array.isArray(playedStore[bvid].lastPlan)) playedStore[bvid].lastPlan = [];
    return playedStore[bvid];
  }

  function getLegacyMap(){
    var raw = '';
    try{ raw = localStorage.getItem(LS_LEGACY_PLAYED) || '{}'; }catch(e){ raw = '{}'; }
    if (raw !== legacyCacheRaw){
      legacyCacheRaw = raw;
      try{ legacyCacheObj = JSON.parse(raw) || {}; }catch(e){ legacyCacheObj = {}; }
    }
    return legacyCacheObj || {};
  }

  function playedPagesOf(bvid, allNums){
    bvid = String(bvid || '').split('#')[0];
    if (!bvid) return [];
    var set = {}, e = playedStore[bvid], leg = getLegacyMap()[bvid], k, n, out = [];
    if (e && e.pages){
      for (k in e.pages){ if (Object.prototype.hasOwnProperty.call(e.pages, k)){ n = parseInt(k, 10); if (isFinite(n) && n > 0) set[n] = true; } }
    }
    if (leg && typeof leg === 'object'){
      for (k in leg){
        if (!Object.prototype.hasOwnProperty.call(leg, k) || k === 'pages' || k === 'updatedAt' || k === 'round') continue;
        n = parseInt(k, 10); if (isFinite(n) && n > 0) set[n] = true;
      }
      if (leg.pages && typeof leg.pages === 'object'){
        for (k in leg.pages){ n = parseInt(k, 10); if (isFinite(n) && n > 0) set[n] = true; }
      }
    }
    for (k in set){
      n = parseInt(k, 10);
      if (!allNums || allNums.indexOf(n) >= 0) out.push(n);
    }
    out.sort(function(a,b){ return a - b; });
    return out;
  }

  function legacyHasAny(bvid){
    var leg = getLegacyMap()[bvid];
    if (!leg || typeof leg !== 'object') return false;
    for (var k in leg){ if (Object.prototype.hasOwnProperty.call(leg, k) && parseInt(k, 10) > 0) return true; }
    return false;
  }

  function persistStoreNow(){
    savePlayed();
  }

  function resetNewRound(bvid){
    var e = ensureEntry(bvid);
    var prevBatch = e.lastPlan && e.lastPlan.length ? e.lastPlan.slice() : Object.keys(e.pages).map(function(x){ return parseInt(x, 10); });
    var hadMarks = Object.keys(e.pages).length > 0 || legacyHasAny(bvid);
    if (hadMarks) e.round = Math.max(1, Number(e.round) || 1) + 1;
    else e.round = Math.max(1, Number(e.round) || 1);
    e.pages = {};
    e.updatedAt = Date.now();
    persistStoreNow();
    // 同步清掉旧版记录，避免合并读取旧记录时把新一轮又判成「全已播」
    try{
      var leg = JSON.parse(localStorage.getItem(LS_LEGACY_PLAYED) || '{}') || {};
      if (Object.prototype.hasOwnProperty.call(leg, bvid)){ delete leg[bvid]; localStorage.setItem(LS_LEGACY_PLAYED, JSON.stringify(leg)); }
      legacyCacheRaw = null;
    }catch(err){}
    if (origResetPlayedForTest){
      try{ origResetPlayedForTest(bvid); legacyCacheRaw = null; }catch(err2){}
    }
    return prevBatch;
  }

  function rememberLastPlan(bvid, plan){
    var e = ensureEntry(bvid);
    e.lastPlan = plan.slice();
    e.updatedAt = Date.now();
    persistStoreNow();
  }

  function getRoundOf(bvid){
    var e = playedStore[String(bvid || '').split('#')[0]];
    return e && Number(e.round) >= 1 ? Math.floor(Number(e.round)) : 1;
  }

  function normalizeAllNums(pages){
    var map = {}, out = [];
    if (!Array.isArray(pages)) return out;
    for (var i = 0; i < pages.length; i++){
      var p = pages[i];
      var n = (p && typeof p === 'object') ? Number(p.page) : Number(p);
      if (isFinite(n) && n > 0){ n = Math.floor(n); if (!map[n]){ map[n] = true; out.push(n); } }
    }
    out.sort(function(a,b){ return a - b; });
    return out;
  }

  function sessionTargetLen(total){
    if (total <= 0) return 0;
    if (cfg.mode === 'randomAll' || cfg.mode === 'seqAll') return total;
    if (cfg.mode === 'customN') return Math.max(1, Math.min(clampInt(cfg.count, 1, 20, 5), total));
    return Math.max(1, Math.min(3, total));
  }

  function buildPlan(bvid, pages, startPage){
    bvid = String(bvid || '').split('#')[0];
    var allNums = normalizeAllNums(pages), total = allNums.length;
    if (!total) return [];
    var skip = !!cfg.skipPlayed;
    var start = parseInt(startPage, 10); if (!isFinite(start) || start < 0) start = 0;
    var startIdx = allNums.indexOf(start);
    var playedArr = playedPagesOf(bvid, allNums);
    var playedMap = {};
    playedArr.forEach(function(n){ playedMap[n] = true; });
    var un = allNums.filter(function(n){ return !playedMap[n]; });

    if (cfg.mode === 'seqAll'){
      var si = startIdx >= 0 ? startIdx : (skip && un.length ? allNums.indexOf(un[0]) : 0);
      if (si < 0) si = 0;
      if (skip && !un.length && playedArr.length){
        resetNewRound(bvid);
      }
      var seq = [];
      for (var k = 0; k < total; k++) seq.push(allNums[(si + k) % total]);
      rememberLastPlan(bvid, seq);
      return seq;
    }

    if (cfg.mode === 'randomAll'){
      var ordAll;
      if (skip && un.length){
        ordAll = shuffleArr(un).concat(shuffleArr(playedArr));
      } else if (skip && !un.length && playedArr.length){
        resetNewRound(bvid);
        ordAll = shuffleArr(allNums);
      } else {
        ordAll = shuffleArr(allNums);
      }
      rememberLastPlan(bvid, ordAll);
      return ordAll;
    }

    var target = sessionTargetLen(total), plan = [];
    if (!skip){
      plan = shuffleArr(allNums).slice(0, target);
    } else if (un.length >= target){
      plan = shuffleArr(un).slice(0, target);
    } else {
      // 未播不足目标个数（含 0）：先保留剩余未播，开启新一轮清空已播标记再补抽凑满 target
      var remUn = shuffleArr(un);
      var prevBatch = resetNewRound(bvid);
      var inPlan = {};
      remUn.forEach(function(n){ inPlan[n] = true; });
      var fresh = [], older = [];
      for (var i = 0; i < allNums.length; i++){
        var n2 = allNums[i];
        if (inPlan[n2]) continue;
        if (prevBatch.indexOf(n2) >= 0) older.push(n2); else fresh.push(n2);
      }
      plan = remUn.concat(shuffleArr(fresh), shuffleArr(older)).slice(0, target);
    }
    if (plan.length < target){
      var have = {};
      plan.forEach(function(n){ have[n] = true; });
      for (var j = 0; j < allNums.length && plan.length < target; j++){
        if (!have[allNums[j]]){ plan.push(allNums[j]); have[allNums[j]] = true; }
      }
    }
    rememberLastPlan(bvid, plan);
    return plan;
  }

  function makeSessionObj(bvid, pages, curP, forceCurrentFirst){
    var allNums = normalizeAllNums(pages), total = allNums.length;
    if (!total) return { bvid:bvid, plan:[], curIdx:0, round:getRoundOf(bvid), ts:Date.now() };
    curP = Number(curP) || 0;
    if (allNums.indexOf(curP) < 0) curP = allNums[0];
    if (!forceCurrentFirst){
      var fresh = buildPlan(bvid, pages, 0);
      return { bvid:bvid, plan:fresh.length ? fresh : [curP], curIdx:0, round:getRoundOf(bvid), ts:Date.now() };
    }
    if (cfg.mode === 'seqAll'){
      var seq = buildPlan(bvid, pages, curP);
      return { bvid:bvid, plan:seq, curIdx:0, round:getRoundOf(bvid), ts:Date.now() };
    }
    var target = sessionTargetLen(total);
    var rest = buildPlan(bvid, pages, 0).filter(function(n){ return n !== curP; });
    var plan = [curP].concat(rest).slice(0, target);
    if (plan.length < target){
      for (var i = 0; i < allNums.length && plan.length < target; i++){
        if (plan.indexOf(allNums[i]) < 0) plan.push(allNums[i]);
      }
    }
    return { bvid:bvid, plan:plan, curIdx:0, round:getRoundOf(bvid), ts:Date.now() };
  }

  function markPagePlayed(bvid, pno, syncLegacy){
    bvid = String(bvid || '').split('#')[0];
    pno = parseInt(pno, 10);
    if (!bvid || !isFinite(pno) || pno <= 0) return false;
    var e = ensureEntry(bvid);
    e.pages[String(pno)] = Date.now();
    e.updatedAt = Date.now();
    savePlayed();
    if (syncLegacy !== false && origMarkPlayedForTest){
      try{ origMarkPlayedForTest(bvid, pno); legacyCacheRaw = null; }catch(err){}
    }
    renderPopState();
    return true;
  }

  function clearPlayedFor(bvid){
    bvid = String(bvid || '').split('#')[0];
    if (!bvid) return false;
    playedStore[bvid] = { pages:{}, updatedAt:Date.now(), round:1, lastPlan:[] };
    savePlayed();
    try{
      var leg = JSON.parse(localStorage.getItem(LS_LEGACY_PLAYED) || '{}') || {};
      if (Object.prototype.hasOwnProperty.call(leg, bvid)){ delete leg[bvid]; localStorage.setItem(LS_LEGACY_PLAYED, JSON.stringify(leg)); }
      legacyCacheRaw = null;
    }catch(e){}
    if (origResetPlayedForTest){
      try{ origResetPlayedForTest(bvid); legacyCacheRaw = null; }catch(e2){}
    }
    // 当前正播放该 BV 时平滑重建计划，不打断当前这一 P
    var M = window.__bmMain, curB = curBvidOf(M && M.curKey);
    if (session && session.bvid === bvid && curB === bvid && pagesCache[bvid]){
      session = makeSessionObj(bvid, pagesCache[bvid], pageOfCurTrack(), true);
    }
    renderPopState();
    return true;
  }

  function getPages(bvid){
    bvid = String(bvid || '').split('#')[0];
    if (!bvid) return Promise.resolve([]);
    if (pagesCache[bvid] && pagesCache[bvid].length) return Promise.resolve(pagesCache[bvid]);
    if (pagesProm[bvid]) return pagesProm[bvid];
    if (pagesFailAt[bvid] && Date.now() - pagesFailAt[bvid] < 15000) return Promise.resolve([]);
    pagesProm[bvid] = fetch('/api/pages?bvid=' + encodeURIComponent(bvid), { cache:'no-store' })
      .then(function(r){ return r.json(); })
      .then(function(j){
        var arr = (j && j.ok && Array.isArray(j.pages)) ? j.pages.filter(function(p){ return p && Number(p.page) > 0; }) : [];
        delete pagesProm[bvid];
        if (arr.length){ pagesCache[bvid] = arr; }
        else pagesFailAt[bvid] = Date.now();
        return arr;
      }).catch(function(){
        delete pagesProm[bvid];
        pagesFailAt[bvid] = Date.now();
        return [];
      });
    return pagesProm[bvid];
  }

  function getM(){ return window.__bmMain || null; }
  function getAudio(){ return document.getElementById('audio'); }

  function bvidOfKey(ck, M){
    if (!ck) return '';
    if (M && M.byKey){ var it = M.byKey.get(String(ck)); if (it && it.bvid) return String(it.bvid).split('#')[0]; }
    return String(ck).split('#')[0];
  }
  function curBvidOf(ck){ return bvidOfKey(ck, getM()); }
  function pageOfCurTrack(){
    var M = getM(), ck = M ? String(M.curKey || '') : '';
    return pageOfKey(ck, M);
  }
  function pageOfKey(ck, M){
    var m = String(ck || '').match(/#p(\d+)$/i);
    if (m) return parseInt(m[1], 10) || 1;
    return 1;
  }
  function keyForPage(bvid, pno){ return Number(pno) === 1 ? bvid : bvid + '#p' + pno; }

  function ensurePageItem(bvid, pages, pno, baseIt){
    bvid = String(bvid || '').split('#')[0];
    pno = Number(pno) || 1;
    var p = null;
    if (Array.isArray(pages)){
      for (var i = 0; i < pages.length; i++){
        var pp = pages[i], pn = (pp && typeof pp === 'object') ? Number(pp.page) : Number(pp);
        if (pn === pno){ p = (pp && typeof pp === 'object') ? pp : { page:pn }; break; }
      }
    }
    if (!p) return null;
    var M = getM();
    if (!M || !M.byKey) return null;
    var base = baseIt || M.byKey.get(bvid) || {};
    var mainTitle = base.main_title || base.title || p.part || (bvid + ' P' + pno);
    var partS = String(p.part || ('P' + pno));
    var showTitle = partS;
    if (/^(?:[Pp]\s*\d+|第\s*\d+\s*[集Pp]?)$/i.test(partS)) showTitle = (pno === 1 ? mainTitle : mainTitle + '（P' + pno + '）');
    var key = keyForPage(bvid, pno);
    var item = Object.assign({}, base, {
      key: key, bvid: bvid, type: 2, valid: true,
      page: pno, pages_count: pages.length,
      cid: p.cid || base.cid || 0,
      part: partS,
      main_title: mainTitle,
      title: showTitle || mainTitle,
      search_title: mainTitle,
      duration: Number(p.duration) || Number(base.duration) || 0,
      page_duration: Number(p.duration) || 0,
      episode: true
    });
    M.byKey.set(key, item);
    return item;
  }

  function getCurQueueIndex(q){
    var M = getM();
    var idx = q.indexOf(String(M.curKey || ''));
    if (idx >= 0) return idx;
    if (typeof M.qIndex === 'number' && M.qIndex >= 0 && M.qIndex < q.length) return M.qIndex;
    return 0;
  }

  function renderQueueSafe(){
    var M = getM();
    try{ if (M && typeof M.renderQueue === 'function') M.renderQueue(); }catch(e){}
  }

  function callPlayIndex(qIdx, expectedKey){
    var M = getM();
    if (!M || typeof M.playIndex !== 'function') return;
    pendingExpected = { key: expectedKey };
    try{ M.playIndex(qIdx, true); }catch(e){}
    onCurKeySync('playIndex');
  }

  function scheduleVerify(expectedKey, bvid, curIdx){
    setTimeout(function(){
      try{
        var M = getM();
        if (!M || String(M.curKey || '') === expectedKey) return;
        if (String(M.curKey || '').split('#')[0] !== bvid){
          // 已被其它逻辑切到别的 BV，放弃本次校验重试
          return;
        }
        if (!session || session.bvid !== bvid || session.curIdx !== curIdx) return;
        var keyId = expectedKey + ':' + curIdx;
        var now = Date.now();
        if (retryMap[keyId] && now - retryMap[keyId].t < 5000 && retryMap[keyId].n >= 2) return;
        retryMap[keyId] = { t: now, n: ((retryMap[keyId] && now - retryMap[keyId].t < 5000) ? retryMap[keyId].n : 0) + 1 };
        playPlanIndex(curIdx, pagesCache[bvid]);
      }catch(e){}
    }, 260);
  }

  function playPlanIndex(idx, pages){
    var M = getM();
    if (!M || !session || !Array.isArray(session.plan)) return false;
    pages = pages || pagesCache[session.bvid];
    if (!pages || !pages.length || idx < 0 || idx >= session.plan.length) return false;
    var bvid = session.bvid, pno = session.plan[idx];
    session.curIdx = idx;
    var key = keyForPage(bvid, pno);
    var curIt = (M.byKey && M.byKey.get(M.curKey)) || (M.byKey && M.byKey.get(bvid)) || {};
    ensurePageItem(bvid, pages, pno, curIt);
    var q = M.queue;
    if (!Array.isArray(q)) return false;
    var curQi = getCurQueueIndex(q);
    var found = q.indexOf(key);
    if (found < 0){
      var insertAt = Math.min(q.length, Math.max(0, curQi + 1));
      q.splice(insertAt, 0, key);
      found = insertAt;
      renderQueueSafe();
    }
    callPlayIndex(found, key);
    scheduleVerify(key, bvid, idx);
    renderPopState();
    return String(M.curKey || '') === key;
  }

  function canonicalizeCurrentInQueue(q, bvid, pages, pos){
    var M = getM(), changed = false;
    if (pos < 0 || pos >= q.length) return pos;
    if (q[pos] !== bvid){
      ensurePageItem(bvid, pages, 1, M.byKey.get(q[pos]));
      q[pos] = bvid;
      changed = true;
    }
    for (var i = q.length - 1; i >= 0; i--){
      if (i === pos) continue;
      var k = String(q[i]);
      if (k === bvid || (k.indexOf(bvid + '#p') === 0 && /#p\d+$/i.test(k))){
        q.splice(i, 1);
        if (i < pos) pos--;
        changed = true;
      }
    }
    if (changed) renderQueueSafe();
    return pos;
  }

  function switchNextDifferentBv(curBvid, pages){
    var M = getM(), q = M && M.queue;
    if (!Array.isArray(q)) return false;
    var ck = String(M.curKey || ''), pos = getCurQueueIndex(q);
    var qIdxDirect = q.indexOf(ck);
    if (qIdxDirect >= 0) pos = qIdxDirect;
    pos = canonicalizeCurrentInQueue(q, curBvid, pages, pos);

    var chosen = -1, chosenBv = '';
    for (var step = 1; step <= q.length; step++){
      var idx = (pos + step) % q.length;
      var k = String(q[idx]), it = M.byKey.get(k);
      if (!it) continue;
      var bv = String((it && it.bvid) || k.split('#')[0] || '').split('#')[0];
      if (!bv || bv === curBvid) continue;
      chosen = idx; chosenBv = bv; break;
    }

    if (chosen < 0){
      // 队列里没有其它 BV：开启新一轮继续当前 BV，保证队列不断流不卡死
      var np = buildPlan(curBvid, pages, 0);
      session = { bvid:curBvid, plan:np.length ? np : [pageOfKey(ck, M)], curIdx:0, round:getRoundOf(curBvid), ts:Date.now() };
      return playPlanIndex(0, pages);
    }

    var nPages = pagesCache[chosenBv];
    if (nPages && nPages.length > 1){
      var nPlan = buildPlan(chosenBv, nPages, 0);
      if (!nPlan.length) nPlan = [pageOfKey(String(q[chosen]), M)];
      var firstP = nPlan[0], fkey = keyForPage(chosenBv, firstP);
      ensurePageItem(chosenBv, nPages, firstP, M.byKey.get(q[chosen]));
      if (q[chosen] !== fkey){
        q.splice(chosen, 0, fkey);
        renderQueueSafe();
      }
      session = { bvid:chosenBv, plan:nPlan, curIdx:0, round:getRoundOf(chosenBv), ts:Date.now() };
      callPlayIndex(chosen, fkey);
      renderPopState();
      return String(bvidOfKey(M.curKey, M)) === chosenBv;
    }

    session = null;
    callPlayIndex(chosen, String(q[chosen]));
    getPages(chosenBv);
    renderPopState();
    return String(bvidOfKey(M.curKey, M)) === chosenBv;
  }

  function advanceCurrent(reason){
    var M = getM();
    if (!M || !M.curKey) return false;
    var ck = String(M.curKey), now = Date.now();
    if (lastAdvKey === ck && now - lastAdvAt < 120) return true;
    var bvid = bvidOfKey(ck, M), curP = pageOfKey(ck, M);
    var pages = pagesCache[bvid];
    if (!pages){
      getPages(bvid).then(function(ps){
        if (String(M.curKey || '') === ck && ps && ps.length > 1) advanceCurrent(reason || 'async');
      });
      return false;
    }
    if (pages.length <= 1) return false;

    lastAdvKey = ck; lastAdvAt = now;
    markPagePlayed(bvid, curP, true);
    prog.marked = true;

    if (!session || session.bvid !== bvid){
      session = makeSessionObj(bvid, pages, curP, true);
    } else if (session.plan[session.curIdx] !== curP){
      var ix = session.plan.indexOf(curP);
      if (ix >= 0) session.curIdx = ix;
      else session = makeSessionObj(bvid, pages, curP, true);
    }

    var nextIdx = session.curIdx + 1;
    if (nextIdx < session.plan.length){
      playPlanIndex(nextIdx, pages);
    } else {
      switchNextDifferentBv(bvid, pages);
    }
    renderPopState();
    return true;
  }

  function onEndedCapture(e){
    var a = getAudio();
    if (!a || e.target !== a) return;
    var M = getM();
    if (!M || !M.curKey) return;
    var bvid = bvidOfKey(M.curKey, M);
    var pages = pagesCache[bvid];
    if (!pages || pages.length <= 1){
      if (bvid) getPages(bvid);
      return; // 非多P或分P列表尚未拿到：不拦截原生播完逻辑
    }
    // window 捕获阶段优先拦截：阻止原生 repeat/advance 与旧 ended 监听再次切歌
    if (e.cancelable) e.preventDefault();
    e.stopImmediatePropagation();
    advanceCurrent('ended');
  }

  function resetProg(ck, bvid, pno){
    var a = getAudio();
    prog.key = ck; prog.bvid = bvid || ''; prog.pno = pno || 0;
    prog.acc = 0; prog.marked = false;
    prog.lastWall = Date.now(); prog.lastMediaT = a ? (Number(a.currentTime) || 0) : 0;
  }

  function flushProgIfEnough(){
    if (prog.key && !prog.marked && prog.bvid && prog.pno && prog.acc >= (Number(cfg.markAfterSec) || 15)){
      prog.marked = true;
      markPagePlayed(prog.bvid, prog.pno, true);
    }
  }

  function tickProgress(){
    var M = getM(), a = getAudio();
    if (!M || !prog.key || String(M.curKey || '') !== prog.key){ return; }
    var now = Date.now(), wallDt = Math.max(0, (now - prog.lastWall) / 1000);
    var curT = a ? (Number(a.currentTime) || 0) : 0, mediaDt = curT - prog.lastMediaT;
    if (a && !a.paused){
      prog.acc += Math.min(1.5, wallDt);
    } else if (mediaDt > 0 && mediaDt < 2){
      prog.acc += mediaDt;
    }
    if (a && a.duration > 3 && (a.ended || (a.duration - a.currentTime) < 1.5)) prog.acc = Math.max(prog.acc, Number(cfg.markAfterSec) || 15);
    prog.lastWall = now; prog.lastMediaT = curT;
    if (!prog.marked && prog.acc >= (Number(cfg.markAfterSec) || 15)) flushProgIfEnough();
  }

  function handleLoadedCurKey(ck, bvid, curP, pages){
    if (!pages || pages.length <= 1){
      if (session && session.bvid === bvid) session = null;
      renderPopState(); layoutCapsule();
      return;
    }
    var M = getM();
    ensurePageItem(bvid, pages, curP, (M && M.byKey && M.byKey.get(ck)) || null);

    var picked = (manualPagePick && manualPagePick.bvid === bvid && manualPagePick.page === curP && Date.now() - manualPagePick.ts < 6000);
    if (picked) manualPagePick = null;
    var explicitHash = /#p\d+$/i.test(ck);

    if (picked || explicitHash){
      session = makeSessionObj(bvid, pages, curP, true);
      renderPopState();
      return;
    }

    if (session && session.bvid === bvid){
      // 同一 BV 内非本模块计划的 curKey 变化：视为用户手动切到该 P，从该 P 重建计划
      session = makeSessionObj(bvid, pages, curP, true);
      renderPopState();
      return;
    }

    // 轮到新的多 P 视频（队列默认键）：按当前策略抽新计划并从计划首 P 开始播
    var fresh = buildPlan(bvid, pages, 0);
    if (!fresh.length) fresh = [curP];
    session = { bvid:bvid, plan:fresh, curIdx:0, round:getRoundOf(bvid), ts:Date.now() };
    if (fresh[0] !== curP){
      playPlanIndex(0, pages);
    } else {
      renderPopState();
    }
  }

  function onCurKeySync(reason){
    var M = getM();
    if (!M) return false;
    var ck = String(M.curKey || '');
    if (ck === lastSeenKey) return false;
    flushProgIfEnough();
    lastSeenKey = ck;
    trackSeq++;
    var seq = trackSeq;
    var bvid = bvidOfKey(ck, M), curP = pageOfKey(ck, M);
    resetProg(ck, bvid, curP);

    if (!ck){
      session = null; pendingExpected = null;
      renderPopState(); layoutCapsule();
      return true;
    }

    if (pendingExpected && pendingExpected.key === ck && session && session.bvid === bvid && session.plan[session.curIdx] === curP){
      pendingExpected = null;
      if (pagesCache[bvid]) ensurePageItem(bvid, pagesCache[bvid], curP, M.byKey.get(ck));
      renderPopState();
      return true;
    }

    pendingExpected = null;
    getPages(bvid).then(function(pages){
      if (seq !== trackSeq || String(M.curKey || '') !== ck) return;
      handleLoadedCurKey(ck, bvid, curP, pages);
    });
    layoutCapsule();
    return true;
  }

  function setCfg(patch){
    patch = patch || {};
    if (patch.mode != null){
      var hasCustomCnt = patch.count != null && Number(patch.count) !== 3;
      var m = normalizeMode(String(patch.mode), hasCustomCnt);
      if (m) cfg.mode = m;
    }
    if (patch.customN != null && typeof patch.customN !== 'boolean'){
      cfg.count = clampInt(patch.customN, 1, 20, cfg.count);
      cfg.mode = 'customN';
    } else if (patch.n != null && patch.count == null){
      cfg.count = clampInt(patch.n, 1, 20, cfg.count);
    } else if (patch.count != null){
      cfg.count = clampInt(patch.count, 1, 20, cfg.count);
    }
    if (patch.skipPlayed != null) cfg.skipPlayed = (patch.skipPlayed === true || patch.skipPlayed === 'true' || patch.skipPlayed === 1 || patch.skipPlayed === '1');
    if (patch.markAfterSec != null) cfg.markAfterSec = clampInt(patch.markAfterSec, 3, 120, cfg.markAfterSec);
    saveCfg();

    // 同步旧版 cfg（仅持久化/旧摘要展示用；旧计划逻辑已被 _testPlanOnly 停用）
    if (origSetCfg){
      try{
        var legacyMode = cfg.mode === 'seqAll' ? 'seq_all' : (cfg.mode === 'randomAll' ? 'rand_all' : 'sample');
        var legacyCount = cfg.mode === 'random3' ? 3 : cfg.count;
        origSetCfg({ mode:legacyMode, count:legacyCount, skipPlayed:!!cfg.skipPlayed, continuous:true, markAfterSec:cfg.markAfterSec });
      }catch(e){}
    }

    // 设置变更：保留当前正在播的 P 平滑重建本会话计划，下一次换 P 立即按新规则走
    var M = getM(), ck = M ? String(M.curKey || '') : '', bv = bvidOfKey(ck, M);
    if (bv && pagesCache[bv] && pagesCache[bv].length > 1){
      session = makeSessionObj(bv, pagesCache[bv], pageOfKey(ck, M), true);
    } else {
      session = null;
    }
    renderModalInputs();
    renderPopState();
    return getCfg();
  }

  function getCfg(){ return clone(cfg); }

  // ---------------- UI：小胶囊 + 紧凑弹层 ----------------
  function ensureUi(){
    if (!capsuleEl || !capsuleEl.parentNode){
      capsuleEl = document.createElement('button');
      capsuleEl.type = 'button';
      capsuleEl.id = 'bmW1MpBtn';
      capsuleEl.className = 'bm-w1mp-pill';
      capsuleEl.textContent = '多P策略';
      capsuleEl.title = '多P视频播放策略：随机3P换视频 / 跳过已播P / 本轮进度';
      document.body.appendChild(capsuleEl);
    }
    if (!popEl || !popEl.parentNode){
      popEl = document.createElement('div');
      popEl.id = 'bmW1MpPop';
      popEl.className = 'bm-w1mp-pop';
      popEl.setAttribute('role', 'dialog');
      popEl.setAttribute('aria-label', '多P播放策略');
      popEl.innerHTML = ''
        + '<div class="w1-h"><b>多P播放策略</b><button type="button" class="w1-x" id="bmW1MpClose" title="关闭">×</button></div>'
        + '<div class="w1-modes" id="bmW1MpModes">'
        +   '<label class="w1-mode" data-m="random3"><input type="radio" name="bmW1MpMode" value="random3">随机3P(默认)</label>'
        +   '<label class="w1-mode" data-m="randomAll"><input type="radio" name="bmW1MpMode" value="randomAll">随机全部</label>'
        +   '<label class="w1-mode" data-m="seqAll"><input type="radio" name="bmW1MpMode" value="seqAll">顺序全部</label>'
        +   '<label class="w1-mode" data-m="customN"><input type="radio" name="bmW1MpMode" value="customN">只播N个</label>'
        + '</div>'
        + '<div class="w1-nrow" id="bmW1MpNRow"><span>个数 N：</span><input type="number" class="w1-ninp" id="bmW1MpCount" min="1" max="20" step="1"><span class="w1-muted">1~20（仅「只播N个」）</span></div>'
        + '<label class="w1-skip"><input type="checkbox" id="bmW1MpSkip"><div>再遇时跳过已播 P，优先未播<small>播放满 15 秒或自然播完记已播；未播不足自动开新一轮</small></div></label>'
        + '<div class="w1-stat">'
        +   '<div class="w1-stat-top"><span class="w1-prog" id="bmW1MpProgress">已播 0/0 P</span><span class="w1-round" id="bmW1MpRound">第 1 轮</span></div>'
        +   '<div class="w1-bvid" id="bmW1MpCurBvid">当前无多P视频</div>'
        +   '<div class="w1-plan" id="bmW1MpPlanLine"></div>'
        + '</div>'
        + '<div class="w1-foot"><button type="button" class="w1-clear" id="bmW1MpClearBtn">清空此 BV 已播记录</button><span class="w1-msg" id="bmW1MpMsg"></span></div>';
      document.body.appendChild(popEl);

      popEl.querySelector('#bmW1MpClose').addEventListener('click', function(e){ e.stopPropagation(); closePop(); });
      popEl.querySelectorAll('input[name="bmW1MpMode"]').forEach(function(r){
        r.addEventListener('change', function(){
          if (r.checked) setCfg({ mode: r.value });
        });
      });
      popEl.querySelector('#bmW1MpCount').addEventListener('change', function(){
        var v = clampInt(this.value, 1, 20, cfg.count);
        setCfg({ mode:'customN', count:v });
        this.value = String(v);
      });
      popEl.querySelector('#bmW1MpSkip').addEventListener('change', function(){
        setCfg({ skipPlayed: !!this.checked });
      });
      popEl.querySelector('#bmW1MpClearBtn').addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        var M = getM(), bv = curBvidOf(M && M.curKey) || (session && session.bvid) || '';
        var msg = popEl.querySelector('#bmW1MpMsg');
        if (!bv){ msg.textContent = '当前无 BV'; return; }
        clearPlayedFor(bv);
        renderPopState();
        msg.textContent = '已清空';
        clearTimeout(msg._tm);
        msg._tm = setTimeout(function(){ if (msg) msg.textContent = ''; }, 2200);
      });
    }
    renderModalInputs();
  }

  function renderModalInputs(){
    if (!popEl) return;
    popEl.querySelectorAll('.w1-mode').forEach(function(el){
      var m = el.getAttribute('data-m');
      el.classList.toggle('on', m === cfg.mode);
    });
    popEl.querySelectorAll('input[name="bmW1MpMode"]').forEach(function(r){ r.checked = (r.value === cfg.mode); });
    var nInp = popEl.querySelector('#bmW1MpCount');
    if (document.activeElement !== nInp) nInp.value = String(cfg.count);
    popEl.querySelector('#bmW1MpNRow').classList.toggle('on', cfg.mode === 'customN');
    popEl.querySelector('#bmW1MpSkip').checked = !!cfg.skipPlayed;
  }

  function renderPopState(){
    renderModalInputs();
    if (!popEl) return;
    var M = getM(), ck = M ? String(M.curKey || '') : '', bv = bvidOfKey(ck, M);
    var showBv = bv || (session && session.bvid) || '';
    var pages = showBv ? pagesCache[showBv] : null;
    var total = pages ? normalizeAllNums(pages).length : (pages && pages.length) || 0;
    var allNums = pages ? normalizeAllNums(pages) : null;
    var pCnt = showBv ? playedPagesOf(showBv, allNums).length : 0;
    popEl.querySelector('#bmW1MpProgress').textContent = '已播 ' + pCnt + '/' + total + ' P';
    popEl.querySelector('#bmW1MpRound').textContent = '第 ' + getRoundOf(showBv) + ' 轮' + (cfg.skipPlayed ? '' : ' · 不过滤');
    var bvEl = popEl.querySelector('#bmW1MpCurBvid');
    bvEl.textContent = showBv ? ('当前 BV：' + showBv + (cfg.skipPlayed ? ' · 优先未播' : ' · 不按已播过滤')) : '当前无多P视频';
    var planEl = popEl.querySelector('#bmW1MpPlanLine');
    if (session && showBv && session.bvid === showBv && session.plan && session.plan.length){
      var ps = session.plan.map(function(p){ return 'P' + p; }).join(' → ');
      planEl.textContent = '本轮计划(' + (session.curIdx + 1) + '/' + session.plan.length + ')：' + ps;
    } else {
      planEl.textContent = MODE_TEXT[cfg.mode] || '';
    }
  }

  function positionPop(anchor){
    if (!popEl) return;
    var a = anchor || lastAnchorEl || document.getElementById('bmW1MpBtn') || document.getElementById('btnEpisodePick');
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
    var w = popEl.offsetWidth || 310, h = popEl.offsetHeight || 360;
    var left = Math.round((vw - w) / 2), top = 90;
    if (a && a.getBoundingClientRect){
      var r = a.getBoundingClientRect();
      if (r.width || r.height){
        left = Math.round(r.left);
        top = Math.round(r.bottom + 6);
        if (top + h > vh - 8) top = Math.max(8, Math.round(r.top - h - 6));
      }
    }
    left = Math.max(8, Math.min(Math.max(8, vw - w - 8), left));
    top = Math.max(8, Math.min(Math.max(8, vh - h - 8), top));
    popEl.style.left = left + 'px';
    popEl.style.top = top + 'px';
  }

  function openPop(anchor){
    ensureUi();
    lastAnchorEl = anchor || lastAnchorEl || document.getElementById('bmW1MpBtn');
    popOpen = true;
    popEl.classList.add('on');
    if (capsuleEl) capsuleEl.classList.add('on');
    renderPopState();
    positionPop(lastAnchorEl);
    var M = getM(), bv = curBvidOf(M && M.curKey);
    if (bv) getPages(bv).then(function(){ renderPopState(); positionPop(lastAnchorEl); });
  }

  function closePop(){
    popOpen = false;
    if (popEl) popEl.classList.remove('on');
    if (capsuleEl) capsuleEl.classList.remove('on');
  }

  function layoutCapsule(){
    if (!capsuleEl) return;
    var ep = document.getElementById('btnEpisodePick');
    var M = getM(), bv = curBvidOf(M && M.curKey);
    var cached = bv ? pagesCache[bv] : null;
    var knownSingle = cached && cached.length <= 1 && cached.length > 0;
    var epVis = false;
    if (ep && !ep.classList.contains('hidden')){
      try{ epVis = window.getComputedStyle(ep).display !== 'none'; }catch(e){ epVis = true; }
    }
    var show = !knownSingle && (epVis || (cached && cached.length > 1));
    if (!show){ capsuleEl.style.display = 'none'; return; }
    var r = ep ? ep.getBoundingClientRect() : null;
    var left, top;
    if (r && r.width > 0){
      left = r.right + 6; top = r.top + (r.height - 24) / 2;
    } else {
      var nt = document.getElementById('nowTitle') || document.getElementById('stage');
      var r2 = nt && nt.getBoundingClientRect ? nt.getBoundingClientRect() : { left:80, bottom:120 };
      left = r2.left; top = (r2.bottom || r2.top || 100) + 4;
    }
    var vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
    left = Math.max(6, Math.min(Math.max(6, vw - 82), left));
    top = Math.max(6, Math.min(Math.max(6, vh - 28), top));
    capsuleEl.style.left = Math.round(left + (window.scrollX || 0)) + 'px';
    capsuleEl.style.top = Math.round(top + (window.scrollY || 0)) + 'px';
    capsuleEl.style.display = 'inline-flex';
  }

  function onWinClickCapture(e){
    var t = e.target;
    if (!t || !t.closest) return;
    var pill = t.closest('#bmW1MpBtn');
    if (pill){
      e.preventDefault(); e.stopImmediatePropagation();
      ensureUi();
      if (popOpen) closePop(); else openPop(capsuleEl);
      return;
    }
    var legacySetBtn = t.closest('#btnMultiPSettings');
    if (legacySetBtn){
      e.preventDefault(); e.stopImmediatePropagation();
      openPop(legacySetBtn);
      return;
    }
    if (t.closest('#bmW1MpPop')) return; // 弹层内部操作交给各控件自身事件

    var row = t.closest('#episodePop .ep-row[data-ep-page], .ep-row[data-ep-page]');
    if (row){
      var M = getM(), bv = curBvidOf(M && M.curKey);
      var pg = parseInt(row.getAttribute('data-ep-page'), 10);
      if (bv && pg > 0) manualPagePick = { bvid:bv, page:pg, ts:Date.now() };
      return; // 不阻止选集自身切换
    }

    if (t.closest('#btnNext')){
      var M2 = getM(), ck2 = M2 && String(M2.curKey || ''), bv2 = bvidOfKey(ck2, M2);
      if (bv2 && pagesCache[bv2] && pagesCache[bv2].length > 1){
        e.preventDefault(); e.stopImmediatePropagation();
        advanceCurrent('btnNext');
        return;
      }
    }

    if (popOpen && !(t.closest && t.closest('#btnMultiPSettings'))) closePop();
  }

  function onKeydownCapture(e){
    if (e.key === 'Escape' && popOpen) closePop();
  }

  function bindAudioIfNeeded(){
    var a = getAudio();
    if (!a || a === boundAudio) return;
    boundAudio = a;
    a.addEventListener('timeupdate', tickProgress);
    a.addEventListener('play', function(){ prog.lastWall = Date.now(); });
    a.addEventListener('pause', tickProgress);
    a.addEventListener('loadstart', function(){ onCurKeySync('loadstart'); });
  }

  function installApi(){
    if (oldMp){ try{ oldMp._testPlanOnly = true; }catch(e){} }

    var M = getM();
    if (M && typeof M.playIndex === 'function' && !M.playIndex.__bmW1MpWrapped){
      var rawPlay = M.playIndex;
      var wrapped = function(i, p){
        var r = rawPlay.apply(this, arguments);
        try{ onCurKeySync('M.playIndex'); }catch(e){}
        return r;
      };
      wrapped.__bmW1MpWrapped = true;
      M.playIndex = wrapped;
    }

    var facade = {
      openSettings: function(){ openPop(document.getElementById('btnMultiPSettings') || document.getElementById('bmW1MpBtn')); },
      closeSettings: closePop,
      getCfg: getCfg,
      setCfg: setCfg,
      buildPlan: function(bvid, pages, startPage){ return buildPlan(bvid, pages, startPage); },
      getSession: function(){ return session ? clone(session) : null; },
      getPlayed: function(){
        var out = {};
        for (var bv in playedStore){
          if (!Object.prototype.hasOwnProperty.call(playedStore, bv)) continue;
          var pg = {}, src = playedStore[bv].pages || {};
          for (var k in src){ if (Object.prototype.hasOwnProperty.call(src, k)) pg[k] = src[k]; }
          out[bv] = pg;
        }
        return out;
      },
      getPlayedStore: function(){ return clone(playedStore) || {}; },
      getPlayedPages: function(bv){ return playedPagesOf(bv, null); },
      markPlayedForTest: function(bv, p){ return markPagePlayed(bv, p, true); },
      resetPlayedForTest: function(bv){
        if (bv){ clearPlayedFor(bv); return; }
        playedStore = {}; savePlayed();
        try{ localStorage.removeItem(LS_LEGACY_PLAYED); }catch(e){}
        legacyCacheRaw = null;
        session = null;
        renderPopState();
      },
      resetSession: function(){
        session = null; lastSeenKey = '__reset__' + Date.now();
        onCurKeySync('resetSession');
      },
      ensurePageItem: ensurePageItem
    };
    try{
      Object.defineProperty(facade, '_testPlanOnly', { configurable:false, get:function(){ return true; }, set:function(){} });
      Object.defineProperty(facade, 'cfg', { configurable:true, get:getCfg, set:function(v){ setCfg(v); } });
    }catch(e){
      facade._testPlanOnly = true;
    }
    window.__bmMultiP = facade;

    window.__bmW1Mp = {
      getCfg: getCfg,
      setCfg: setCfg,
      buildPlan: facade.buildPlan,
      getSession: facade.getSession,
      getPlayedStore: facade.getPlayedStore,
      getPlayedPages: facade.getPlayedPages,
      markPlayed: markPagePlayed,
      clearPlayed: clearPlayedFor,
      ensurePageItem: ensurePageItem,
      openSettings: facade.openSettings,
      closeSettings: closePop,
      getPages: getPages,
      next: function(){ return advanceCurrent('api'); },
      playPage: function(bv, pno){
        bv = String(bv || '').split('#')[0]; pno = parseInt(pno, 10) || 1;
        var M2 = getM();
        if (!bv || !M2) return Promise.resolve(false);
        manualPagePick = { bvid:bv, page:pno, ts:Date.now() };
        return getPages(bv).then(function(pages){
          var it = ensurePageItem(bv, pages, pno, M2.byKey.get(bv) || {}) || { bvid:bv, key:keyForPage(bv, pno), page:pno, type:2, valid:true };
          M2.byKey.set(it.key, it);
          var key = it.key, q = M2.queue, idx = q.indexOf(key);
          if (idx < 0){ var at = Math.min(q.length, Math.max(0, getCurQueueIndex(q) + 1)); q.splice(at, 0, key); idx = at; renderQueueSafe(); }
          callPlayIndex(idx, key);
          return true;
        });
      },
      tick: function(){
        onCurKeySync('api-tick');
        tickProgress();
        layoutCapsule();
        if (popOpen) renderPopState();
        return new Promise(function(resolve){ setTimeout(function(){ resolve(stateSnapshot()); }, 30); });
      },
      simulateEnded: function(){
        var a = getAudio();
        if (a) a.dispatchEvent(new Event('ended', { bubbles:true, cancelable:true }));
        return stateSnapshot();
      },
      addPlaySeconds: function(s){ prog.acc += Number(s) || 0; tickProgress(); },
      state: stateSnapshot
    };
  }

  function stateSnapshot(){
    var M = getM(), ck = M ? String(M.curKey || '') : '', bv = bvidOfKey(ck, M);
    var pages = pagesCache[bv] || null;
    var allNums = pages ? normalizeAllNums(pages) : [];
    return {
      curKey: ck,
      bvid: bv,
      curP: ck ? pageOfKey(ck, M) : 0,
      qIndex: M ? M.qIndex : -1,
      queueLen: M && Array.isArray(M.queue) ? M.queue.length : 0,
      session: session ? clone(session) : null,
      cfg: getCfg(),
      round: getRoundOf(bv),
      playedPages: bv ? playedPagesOf(bv, allNums.length ? allNums : null) : [],
      totalPages: allNums.length,
      popOpen: popOpen,
      capsuleVisible: !!(capsuleEl && getComputedStyle(capsuleEl).display !== 'none')
    };
  }

  function init(){
    if (inited) return;
    inited = true;
    if (!window.__bmMain || !document.body){
      setTimeout(init, 100);
      return;
    }
    try{ var oldModal = document.getElementById('mpSettingsModal'); if (oldModal) oldModal.classList.remove('on'); }catch(e){}
    if (oldMp){ try{ oldMp._testPlanOnly = true; }catch(e){} }

    installApi();
    ensureUi();

    window.addEventListener('ended', onEndedCapture, true);
    window.addEventListener('click', onWinClickCapture, true);
    window.addEventListener('keydown', onKeydownCapture, true);
    window.addEventListener('resize', layoutCapsule, { passive:true });
    window.addEventListener('scroll', layoutCapsule, { passive:true, capture:true });

    bindAudioIfNeeded();
    onCurKeySync('init');
    layoutCapsule();

    setInterval(function(){
      try{
        bindAudioIfNeeded();
        onCurKeySync('tick');
        tickProgress();
        layoutCapsule();
        if (popOpen){
          var cbv = curBvidOf(window.__bmMain && window.__bmMain.curKey);
          if (cbv && !pagesCache[cbv]) getPages(cb);
          renderPopState();
        }
      }catch(e){}
    }, 300);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
