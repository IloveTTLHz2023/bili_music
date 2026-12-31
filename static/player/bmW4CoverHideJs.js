
(function(){
  if (window.__bmW4CoverHideInit) return;
  window.__bmW4CoverHideInit = true;

  /* ============================ 常量 ============================ */
  var CACHE_VERSION = 1;                        // 检测结果缓存版本（后端 EMB_CACHE_VERSION 变更时这里同步 +1）
  var LS_CACHE = 'bm_w4_coverhide_cache_v1';    // localStorage 缓存键
  var LS_ENABLED = 'bm_w4_coverhide_enabled';   // 开关（默认开）
  var CONF_GATE = 0.55;                         // 判定隐去的最低置信度阈值
  var POLL_MS = 800;                            // 轮询间隔（<=1000ms，只在曲目/视频变化时触发检测）
  var DEBOUNCE_MS = 380;                        // 变化 -> 抓帧的防抖
  var FRAME_COUNT = 4;                          // 抓帧数（4 个时间点，不打断播放）
  var FRAME_STEP_MS = 300;                      // 相邻抓帧间隔
  var FRAME_W = 480, FRAME_H = 270;             // 与后端解帧尺寸一致
  var JPEG_Q = 0.55;                            // 抓帧 JPEG 质量
  var ANIM_MS = 550;                            // 引去/恢复动画时长（与 CSS 一致）
  var BACK_HOLD_MS = 620;                       // 恢复动画结束后移除 bm-embedded-back
  var CACHE_MAX = 120;                          // 内存/localStorage 最多保留条数
  var CACHE_TTL_MS = 7 * 24 * 3600 * 1000;      // 7 天过期
  var API_PATH = '/api/playmodes/subtitle_region';

  /* ============================ 状态 ============================ */
  var S = {
    enabled: true,
    hidden: false,          // 当前是否处于「已隐去」状态
    kind: 'none',
    confidence: 0,
    box: null,
    lastResult: null,
    lastSource: '',         // 'net' | 'cache' | 'error' | 'reset' | ...
    lastError: '',
    lastDecisionAt: 0,
    lastKey: '',
    lastVSig: '',
    lastSig: '',
    framesLast: 0,
    reqCount: 0,
    cacheHits: 0,
    staleIgnored: 0,
    busy: false,            // 抓帧 + 请求进行中（并发只允许 1 个检测请求）
    inflight: 0,
    maxInflight: 0,
    changeSeq: 0,           // 切歌/换视频/重置时 +1，旧结果到达后忽略
    _timer: 0,
    _pollSoon: 0,
    _inflight: null
  };
  try{ S.enabled = localStorage.getItem(LS_ENABLED) !== '0'; }catch(e){}

  /* ============================ 小工具 ============================ */
  function curKey(){
    try{ var M = window.__bmMain; return String((M && M.curKey) || ''); }catch(e){ return ''; }
  }
  function stageEl(){ return document.getElementById('fxStage'); }

  // 封面容器（覆盖全屏/屏保舞台 + 统一 K 歌窗；#ukCoverBox 即 K 歌舞台封面与律动环容器）
  function targets(){
    var out = [];
    var st = stageEl();
    if (st){
      var cov = st.querySelector('.fxs-cover');
      if (cov) out.push(cov);
    }
    var uk = document.getElementById('ukCoverBox');
    if (uk) out.push(uk);
    return out;
  }

  // 选定当前真正在播的视频：全屏舞台优先 -> K 歌窗 -> 主界面背景 -> 页面其它 video
  // 要求 videoWidth>0 且 readyState>=2（有可绘制帧），纯音频/未加载不参与
  function pickVideo(){
    var st = stageEl();
    var fxV = document.getElementById('fxBgVideo');
    var mvV = document.getElementById('mvVideo');
    var bgV = document.getElementById('bgVideo');
    var mvWin = document.getElementById('mvWin');
    var list = [];
    if (fxV) list.push({ v: fxV, w: (st && st.classList.contains('on')) ? 3.2 : 1.0 });
    if (mvV) list.push({ v: mvV, w: (mvWin && !mvWin.classList.contains('hidden')) ? 2.6 : 0.4 });
    if (bgV) list.push({ v: bgV, w: (document.body && document.body.classList.contains('bg-mv')) ? 2.0 : 0.6 });
    try{
      var all = document.querySelectorAll('video');
      for (var i = 0; i < all.length; i++){
        var v = all[i];
        if (v !== fxV && v !== mvV && v !== bgV) list.push({ v: v, w: 1.2 });
      }
    }catch(e){}
    list.sort(function(a, b){ return b.w - a.w; });
    for (var k = 0; k < list.length; k++){
      var vv = list[k].v;
      try{
        if (vv && vv.videoWidth > 0 && vv.videoHeight > 0 && vv.readyState >= 2) return vv;
      }catch(e){}
    }
    return null;
  }

  function videoSig(v){
    if (!v) return '';
    var src = '';
    try{ src = String(v.currentSrc || v.src || ''); }catch(e){ src = ''; }
    // 本地 blob / 不带信息的 src 再拼上 bvid 等 data 属性，尽量区分「换视频」
    try{
      var extra = String(v.getAttribute('data-bvid') || v.getAttribute('data-key') || '');
      if (extra) src += '#' + extra;
    }catch(e){}
    return src + '|' + (v.videoWidth || 0) + 'x' + (v.videoHeight || 0);
  }

  /* ============================ 缓存（内存 + localStorage，带版本号） ============================ */
  var memCache = null;

  function cacheLoad(){
    if (memCache) return memCache;
    memCache = {};
    try{
      var raw = JSON.parse(localStorage.getItem(LS_CACHE) || 'null');
      if (raw && raw.v === CACHE_VERSION && raw.items && typeof raw.items === 'object'){
        memCache = raw.items;
      }
    }catch(e){ memCache = {}; }
    return memCache;
  }
  function cacheSave(){
    try{
      var items = cacheLoad();
      var keys = Object.keys(items);
      if (keys.length > CACHE_MAX){
        keys.sort(function(a, b){ return (items[a].ts || 0) - (items[b].ts || 0); });
        var drop = keys.slice(0, keys.length - Math.floor(CACHE_MAX * 0.75));
        for (var i = 0; i < drop.length; i++) delete items[drop[i]];
      }
      localStorage.setItem(LS_CACHE, JSON.stringify({ v: CACHE_VERSION, items: items }));
    }catch(e){}
  }
  function cacheGet(k){
    if (!k) return null;
    var items = cacheLoad();
    var ent = items[k];
    if (!ent || ent.v !== CACHE_VERSION) return null;
    if (ent.ts && (Date.now() - ent.ts > CACHE_TTL_MS)){ delete items[k]; cacheSave(); return null; }
    var r = ent.res;
    if (!r || typeof r !== 'object') return null;
    return { found: !!r.found, kind: String(r.kind || 'none'), confidence: Number(r.confidence) || 0, box: r.box || null };
  }
  function cachePut(k, res){
    if (!k || !res) return;
    var items = cacheLoad();
    items[k] = { v: CACHE_VERSION, ts: Date.now(), res: { found: !!res.found, kind: String(res.kind || 'none'), confidence: Number(res.confidence) || 0, box: res.box || null } };
    cacheSave();
  }
  function cacheClear(){
    memCache = {};
    try{ localStorage.removeItem(LS_CACHE); }catch(e){}
  }

  /* ============================ 结果归一化与显隐控制 ============================ */
  function normalizeEmbedded(e){
    var found = !!(e && e.found) && !!e.kind && e.kind !== 'none';
    var conf = Math.max(0, Math.min(1, Number(e && e.confidence) || 0));
    if (conf < CONF_GATE) found = false;
    var box = null;
    if (found && e.box && typeof e.box === 'object'){
      box = { x: Number(e.box.x) || 0, y: Number(e.box.y) || 0, w: Number(e.box.w) || 0, h: Number(e.box.h) || 0 };
    }
    return { found: found, kind: found ? String(e.kind) : 'none', confidence: conf, box: box };
  }

  // 同步 class 到当前所有封面容器（不动任何内联尺寸/定位）
  function ensureClasses(){
    var els = targets();
    for (var i = 0; i < els.length; i++){
      var el = els[i];
      if (S.hidden){
        if (!el.classList.contains('bm-embedded-away')){
          el.classList.remove('bm-embedded-back');
          el.classList.add('bm-embedded-away');
        }
      } else if (el.classList.contains('bm-embedded-away')){
        el.classList.remove('bm-embedded-away');
        el.classList.remove('bm-embedded-back');
      }
    }
  }

  /* 状态切换：动画一次完成（同一帧内切换 class，CSS transition 从当前态平滑过渡） */
  function applyHide(hide, reason){
    hide = !!hide;
    if (hide === S.hidden){
      ensureClasses();
      return;
    }
    S.hidden = hide;
    var els = targets();
    for (var i = 0; i < els.length; i++){
      var el = els[i];
      if (hide){
        el.classList.remove('bm-embedded-back');
        el.classList.add('bm-embedded-away');
      } else {
        // 先移除隐去类，再在同一帧加恢复类：CSS transition 以隐去态为起点反向淡入
        el.classList.remove('bm-embedded-away');
        el.classList.add('bm-embedded-back');
        try{ clearTimeout(el.__w4BackT); }catch(e){}
        el.__w4BackT = setTimeout(function(node){
          return function(){ try{ node.classList.remove('bm-embedded-back'); }catch(e){} };
        }(el), BACK_HOLD_MS);
      }
    }
    S.lastDecisionAt = Date.now();
    S.lastSource = reason || S.lastSource;
  }

  function applyResult(res, reason){
    var found = !!(res && res.found && res.confidence >= CONF_GATE);
    S.lastResult = res;
    S.lastDecisionAt = Date.now();
    S.lastSource = reason || 'result';
    if (found){
      S.kind = String(res.kind || 'none');
      S.confidence = Number(res.confidence) || 0;
      S.box = res.box || null;
    } else {
      S.kind = 'none';
      S.confidence = Number(res && res.confidence) || 0;
      S.box = null;
    }
    applyHide(found, reason);
  }

  /* ============================ 抓帧（离屏 canvas，不打断播放） ============================ */
  var capCanvas = null;
  function grabOneFrame(v){
    try{
      if (!capCanvas){
        capCanvas = document.createElement('canvas');
        capCanvas.width = FRAME_W;
        capCanvas.height = FRAME_H;
      }
      var ctx = capCanvas.getContext('2d');
      if (!ctx) return '';
      ctx.drawImage(v, 0, 0, FRAME_W, FRAME_H);
      var du = capCanvas.toDataURL('image/jpeg', JPEG_Q);
      if (du && du.indexOf('data:image') === 0) return du;
    }catch(e){}
    return '';
  }

  /* 在 4 个时间点（当前 + 之后每 300ms）抓 480x270 低分辨率帧；不 seek、不暂停，
     播放中的视频自然覆盖当前/中间/后段；若视频暂停则 4 帧近似相同，后端仍按多帧一致性判定 */
  function captureFrames(v, token){
    return new Promise(function(resolve){
      var frames = [];
      var shots = 0;
      function step(){
        if (token !== S.changeSeq){ resolve(frames); return; }
        var okV = false;
        try{ okV = !!(v && v.readyState >= 2 && v.videoWidth > 0); }catch(e){ okV = false; }
        if (!okV){ resolve(frames); return; }
        var du = grabOneFrame(v);
        if (du) frames.push(du);
        shots++;
        if (shots >= FRAME_COUNT || frames.length >= FRAME_COUNT){ resolve(frames); return; }
        setTimeout(step, FRAME_STEP_MS);
      }
      step();
    });
  }

  /* ============================ 检测请求（单并发 + 切歌失效） ============================ */
  function requestDetect(force){
    if (!S.enabled) return Promise.resolve(null);
    var key = curKey();
    var v = pickVideo();
    var sourceKey = key ? ('k:' + key + '|v' + CACHE_VERSION)
                        : (v ? ('src:' + videoSig(v) + '|v' + CACHE_VERSION) : '');
    if (!sourceKey){
      S.lastError = 'no-source';
      if (S.hidden) applyHide(false, 'no-source');
      return Promise.resolve(null);
    }
    // 先把「当前曲目/视频签名」记为已处理，避免检测进行中轮询把这次主动检测误判成又一次切歌
    S.lastSig = key + '||' + (v ? videoSig(v) : '');
    S.lastKey = key;
    S.lastVSig = v ? videoSig(v) : '';
    if (!force){
      var hit = cacheGet(sourceKey);
      if (hit){
        S.cacheHits++;
        applyResult(hit, 'cache');
        return Promise.resolve(hit);
      }
    }
    if (!v){
      // 无可用视频（纯音频）：不请求；若之前被隐去则恢复可见
      S.lastError = 'no-video';
      if (S.hidden) applyHide(false, 'no-video');
      return Promise.resolve(null);
    }
    if (S.busy){
      // 并发只允许 1 个检测请求：复用在途 Promise，不叠加新请求
      return S._inflight || Promise.resolve(null);
    }
    S.busy = true;
    S.reqCount++;
    S.inflight++;
    if (S.inflight > S.maxInflight) S.maxInflight = S.inflight;
    var token = S.changeSeq;
    var capKey = key;
    var p = captureFrames(v, token).then(function(frames){
      if (token !== S.changeSeq){ throw { __stale: true, msg: 'song-changed' }; }
      if (!frames || !frames.length){ throw new Error('capture-empty'); }
      S.framesLast = frames.length;
      return fetch(API_PATH, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: key, frames: frames })
      });
    }).then(function(r){
      if (!r || !r.ok) throw new Error('http-' + (r ? r.status : 'x'));
      return r.json();
    }).then(function(j){
      S.inflight = Math.max(0, S.inflight - 1);
      S.busy = false;
      S._inflight = null;
      if (token !== S.changeSeq || capKey !== curKey()){
        // 切歌 / 换视频 / 重置之后到达的旧结果：忽略，并对当前曲目重新检测
        S.staleIgnored++;
        scheduleDetect(160, false);
        return null;
      }
      if (j && j.ok && j.embedded && typeof j.embedded === 'object'){
        var res = normalizeEmbedded(j.embedded);
        cachePut(sourceKey, res);
        S.lastError = '';
        applyResult(res, 'net');
        return res;
      }
      // 后端未提供 embedded 字段或检测失败：按未命中平滑恢复，绝不乱隐去
      S.lastError = (j && (j.error || 'no-embedded')) ? String(j.error || 'no-embedded').slice(0, 120) : 'no-embedded';
      applyResult({ found: false, kind: 'none', confidence: 0, box: null }, 'error');
      return null;
    }).catch(function(err){
      S.inflight = Math.max(0, S.inflight - 1);
      S.busy = false;
      S._inflight = null;
      if (err && err.__stale){
        S.staleIgnored++;
        scheduleDetect(160, false);
        return null;
      }
      S.lastError = String((err && err.message) || err || 'err').slice(0, 120);
      if (token === S.changeSeq && capKey === curKey()){
        applyResult({ found: false, kind: 'none', confidence: 0, box: null }, 'error');
      } else {
        scheduleDetect(160, false);
      }
      return null;
    });
    S._inflight = p;
    return p;
  }

  function scheduleDetect(delay, force){
    try{ clearTimeout(S._timer); }catch(e){}
    S._timer = setTimeout(function(){ requestDetect(!!force); }, Math.max(20, Number(delay) || DEBOUNCE_MS));
  }

  /* ============================ 轮询：只在曲目或视频变化时触发检测 ============================ */
  function poll(){
    if (!S.enabled) return;
    ensureClasses();
    var key = curKey();
    var v = pickVideo();
    var vsig = videoSig(v);
    var sig = key + '||' + vsig;
    if (sig === S.lastSig) return;          // 曲目与视频都没变：什么都不做
    var keyChanged = (key !== S.lastKey);
    var videoChanged = (vsig !== S.lastVSig);
    S.lastSig = sig;
    S.lastKey = key;
    S.lastVSig = vsig;
    if (!keyChanged && !videoChanged) return;
    // 切歌 / 换视频：旧请求结果全部作废
    S.changeSeq++;
    S.kind = 'none'; S.confidence = 0; S.box = null;
    if (!v){
      // 纯音频 / 无视频：不请求，若上一首被隐去则平滑恢复可见
      S.lastError = 'no-video';
      if (S.hidden) applyHide(false, 'no-video');
      return;
    }
    // 先查缓存：命中立即生效（不请求）；否则防抖后检测，检测期间保持当前状态不闪烁
    var srcKey = key ? ('k:' + key + '|v' + CACHE_VERSION) : ('src:' + vsig + '|v' + CACHE_VERSION);
    var hit = cacheGet(srcKey);
    if (hit){
      S.cacheHits++;
      applyResult(hit, 'cache');
      return;
    }
    scheduleDetect(DEBOUNCE_MS, false);
  }

  function pollSoon(delay){
    try{ clearTimeout(S._pollSoon); }catch(e){}
    S._pollSoon = setTimeout(function(){ try{ poll(); }catch(e){} }, delay || 120);
  }

  /* ============================ 事件绑定（无常驻 rAF） ============================ */
  // 1) 轻量轮询：曲目或视频变化才触发检测
  var pollTimer = setInterval(function(){ try{ poll(); }catch(e){} }, POLL_MS);

  // 2) 媒体事件：视频换源/加载完元数据后尽快检查（capture 阶段捕获不冒泡的媒体事件）
  ['loadedmetadata', 'loadeddata', 'emptied', 'canplay'].forEach(function(evt){
    document.addEventListener(evt, function(e){
      try{
        var t = e.target;
        if (t && t.tagName === 'VIDEO') pollSoon(140);
      }catch(err){}
    }, true);
  });

  // 3) 手动点击封面 / 点 K 歌「避字幕」按钮：重新检测（绕过本地缓存，强制抓帧）
  document.addEventListener('click', function(e){
    try{
      var t = e.target && e.target.closest ? e.target.closest('#fxCoverWrap, #ukCoverBox, #ukAvoidBtn') : null;
      if (!t) return;
      if (!S.enabled) return;
      scheduleDetect(160, true);
    }catch(err){}
  }, true);

  /* ============================ 对外测试/调试 API ============================ */
  function videoInfo(){
    var v = pickVideo();
    if (!v) return null;
    var src = '';
    try{ src = String(v.currentSrc || v.src || '').slice(0, 200); }catch(e){}
    return { id: v.id || '', src: src, videoWidth: v.videoWidth, videoHeight: v.videoHeight, readyState: v.readyState };
  }

  window.__bmW4CoverHide = {
    version: 1,
    CONF_GATE: CONF_GATE,
    CACHE_VERSION: CACHE_VERSION,
    ANIM_MS: ANIM_MS,
    POLL_MS: POLL_MS,
    state: function(){
      return {
        enabled: S.enabled,
        hidden: S.hidden,
        kind: S.kind,
        confidence: S.confidence,
        box: S.box,
        lastKey: S.lastKey,
        lastSig: S.lastSig,
        lastSource: S.lastSource,
        lastError: S.lastError,
        lastDecisionAt: S.lastDecisionAt,
        framesLast: S.framesLast,
        reqCount: S.reqCount,
        cacheHits: S.cacheHits,
        staleIgnored: S.staleIgnored,
        busy: S.busy,
        inflight: S.inflight,
        maxInflight: S.maxInflight,
        awayCount: document.querySelectorAll('.bm-embedded-away').length,
        backCount: document.querySelectorAll('.bm-embedded-back').length,
        cacheKeys: Object.keys(cacheLoad()),
        cacheVersion: CACHE_VERSION,
        confGate: CONF_GATE,
        pollMs: POLL_MS,
        animMs: ANIM_MS
      };
    },
    // 立即（或强制绕过缓存）检测当前曲目/视频；返回 Promise<res|null>
    requestDetect: function(force){ return requestDetect(!!force); },
    // 手动轮询一次（测试/调试用）
    poll: function(){ try{ poll(); }catch(e){} },
    // 立即重置：取消挂起检测、忽略旧结果、平滑恢复封面可见（不清缓存）
    reset: function(reason){
      try{ clearTimeout(S._timer); }catch(e){}
      S.changeSeq++;
      S.busy = false;
      S.inflight = 0;
      S._inflight = null;
      S.lastSig = '';
      S.lastKey = '';
      S.lastVSig = '';
      S.kind = 'none';
      S.confidence = 0;
      S.box = null;
      S.lastResult = null;
      applyHide(false, reason || 'reset');
      ensureClasses();
      return this.state();
    },
    setEnabled: function(b){
      S.enabled = !!b;
      try{ localStorage.setItem(LS_ENABLED, S.enabled ? '1' : '0'); }catch(e){}
      if (!S.enabled){
        S.changeSeq++;
        if (S.hidden) applyHide(false, 'disabled');
        ensureClasses();
      } else {
        S.lastSig = '';
        pollSoon(60);
      }
      return S.enabled;
    },
    clearCache: function(){ cacheClear(); return true; },
    getCache: function(){ return JSON.parse(JSON.stringify(cacheLoad())); },
    videoInfo: videoInfo,
    targets: function(){
      return targets().map(function(el){
        return el.id || (el.parentNode && el.parentNode.id) || (el.className || '');
      });
    }
  };
})();
