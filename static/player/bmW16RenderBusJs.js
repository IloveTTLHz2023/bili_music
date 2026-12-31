
(function(){
  'use strict';
  if (window.__bmRenderBus && window.__bmRenderBus.version) return;
  var VERSION = 'w16r-1';

  /* ======================= 工具 ======================= */
  function $(id){ return document.getElementById(id); }
  function nowMs(){ try{ return performance.now(); }catch(e){ return Date.now(); } }
  function body(){ return document.body; }
  function lsGet(key){
    try{ var v = localStorage.getItem('bm_' + key); return v == null ? null : JSON.parse(v); }catch(e){ return null; }
  }
  function readLayers(kind){
    var v = lsGet(kind === 'fx' ? 'layers_fx' : 'layers_main');
    return (v && typeof v === 'object') ? v : null;
  }
  function getRect(el){ try{ var r = el.getBoundingClientRect(); return (r && r.width > 0 && r.height > 0) ? r : null; }catch(e){ return null; } }
  function isElVisible(el){
    if (!el || !el.isConnected) return false;
    var cs; try{ cs = getComputedStyle(el); }catch(e){ return false; }
    if (cs.display === 'none' || cs.visibility === 'hidden' || cs.visibility === 'collapse') return false;
    if (parseFloat(cs.opacity || '1') <= 0.01) return false;
    var r = getRect(el);
    if (!r || r.width < 2 || r.height < 2) return false;
    return true;
  }
  function isStageOn(){
    var st = $('fxStage');
    if (!st) return false;
    if (st.classList.contains('on')) return true;
    try{ if (st.getAttribute('aria-hidden') === 'false') return true; }catch(e){}
    return false;
  }
  function effMotion(){
    try{ return body().getAttribute('data-bm-motion') || 'on'; }catch(e){ return 'on'; }
  }
  function perfFlags(){
    var b = body();
    return {
      guard: !!(b && b.classList.contains('bm-perf-guard')),
      hot: !!(b && b.classList.contains('bm-perf-hot')),
      offline: !!(b && (b.classList.contains('bm-ph-anim-off') || b.classList.contains('bm-ph-homefx-off') || b.classList.contains('bm-ph-stagefx-off')))
    };
  }
  function normUrl(u){
    u = String(u || '');
    var qi = u.indexOf('?');
    var base = qi >= 0 ? u.slice(0, qi) : u;
    return base;
  }

  /* ======================= 资源登记表 ======================= */
  var R = {
    bg: { masterId: '', master: null, active: false, driver: '', style: '', renders: 0, copies: 0, slots: [] },
    ring: { masterId: '', master: null, active: false, driver: '', style: '', renders: 0, copies: 0, slots: [] },
    spectrum: { analyser: false, frames: 0, lastHash: 0, lastAt: 0, source: 'fxAnalyser/fxBins', note: '' },
    lyric: { core: false, wrapped: false, ticks: 0, state: null, slots: 0, lastAt: 0, skipped: 0 },
    cover: { src: '', key: '', title: '', updates: 0, slots: 0, synced: 0, lastCheck: 0 },
    video: { master: '', leases: [], groups: [], mirrors: {}, lastCheck: 0, pausedDup: 0, lastNote: '' },
    audio: { master: 'audio', elements: 0, contexts: 0, src: '', lastCheck: 0 }
  };
  var counters = {
    ticks: 0, fxRuns: 0, glDraws: 0, customRuns: 0, skippedTicks: 0, lastTickMs: 0,
    lastKickAt: 0, pausedRender: 0
  };
  var gate = {
    installed: false,
    blocked: { fxFrame: 0, glRaf: 0, custom: 0, lyricPanelFx: 0 },
    captured: { fxFrame: null, custom: null }
  };
  var state = {
    currentDriver: 'paused',
    stageOn: false, glActive: false, customActive: false,
    bgActive: false, ringActive: false,
    pauseReason: '', effMotion: 'on', perf: { guard: true, hot: false, fpsCap: 30 },
    lastRenderTs: 0, lastGlStyle: '', lastStatsAt: 0,
    debugPause: false, lastError: ''
  };
  var fpsWin = { t0: nowMs(), n: 0, fps: 0 };
  var sunk = new Set();

  /* ======================= 1) rAF 门闸 + 旧渲染循环接管 ======================= */
  function cbKind(cb){
    var name = '', src = '';
    try{ name = cb.name || ''; }catch(e){}
    try{ src = Function.prototype.toString.call(cb); }catch(e){}
    if (name === 'fxFrame' || /function\s+fxFrame\s*\(/.test(src)) return 'fxFrame';
    if (name === 'rafLoop' && /state\.rafId\s*=\s*0/.test(src)) return 'glRaf';
    if (/drawCustom\s*\(/.test(src) && /requestAnimationFrame\s*\(/.test(src)) return 'custom';
    if (/drawSoftRing\s*\(/.test(src) && /requestAnimationFrame\s*\(/.test(src)) return 'lyricPanelFx';
    return '';
  }
  var prevRAF = window.requestAnimationFrame ? window.requestAnimationFrame.bind(window) : null;
  var prevCAF = window.cancelAnimationFrame ? window.cancelAnimationFrame.bind(window) : null;
  var fakeIds = Object.create(null);
  var fakeSeq = 0x16160001;
  function fakeSchedule(){
    var id = fakeSeq++;
    fakeIds[id] = 1;
    return id;
  }
  function isFakeId(id){ return !!(fakeIds[id]); }
  function installGate(){
    if (gate.installed || !prevRAF) return;
    gate.installed = true;
    try{
      window.requestAnimationFrame = function(cb){
        if (typeof cb !== 'function') return prevRAF(cb);
        var kind = cbKind(cb);
        if (kind){
          gate.blocked[kind] = (gate.blocked[kind] || 0) + 1;
          if (kind === 'fxFrame') gate.captured.fxFrame = cb;
          else if (kind === 'custom') gate.captured.custom = cb;
          // 返回假 id：调用方（fxFrame/rafLoop/custom loop）以为已排队，实际不占用浏览器 rAF，
          // 改由总线统一帧循环按场景唤起；不会重复重绘，也不会出现“停帧”。
          return fakeSchedule();
        }
        return prevRAF(cb);
      };
      window.cancelAnimationFrame = function(id){
        if (isFakeId(id)){ try{ delete fakeIds[id]; }catch(e){} return; }
        if (prevCAF) return prevCAF(id);
      };
    }catch(e){ state.lastError = 'gate:' + String(e && e.message || e); }
  }

  /* ======================= 2) 画布沉槽（让旧重复绘制器失效但保留调用兼容） ======================= */
  var MASTER_CANVAS_IDS = { bgFx: 1, coverFx: 1, fxCanvas: 1, fxBgArtCanvas: 1, w2FxCanvas: 1, bmGlVizCanvas: 1 };
  function isMasterCandidate(el){ return !!(el && el.id && MASTER_CANVAS_IDS[el.id]); }
  function getRealCtx(el){
    if (!el) return null;
    if (el.__bmBusCtx) return el.__bmBusCtx;
    if (el.__bmBusSink) return null;
    try{ return el.getContext('2d'); }catch(e){ return null; }
  }
  function installSink(el){
    if (!el || el.__bmBusSink) return el && el.__bmBusCtx;
    if (isMasterCandidate(el)) return getRealCtx(el);
    var real = null;
    try{ real = el.getContext('2d'); }catch(e){}
    if (!real) return null;
    el.__bmBusCtx = real;
    el.__bmBusSink = true;
    try{ sunk.add(el); }catch(e){}
    var noop = function(){ return undefined; };
    var sink;
    try{
      sink = new Proxy(real, {
        get: function(t, prop){
          if (prop === 'canvas') return el;
          if (prop === '__bmBusSink') return true;
          var v;
          try{ v = t[prop]; }catch(e){ return noop; }
          if (typeof v === 'function') return noop;
          return v;
        },
        set: function(){ return true; }
      });
    }catch(e){
      // 极端环境无 Proxy：退回对象壳
      sink = { canvas: el, clearRect: noop, fillRect: noop, beginPath: noop, moveTo: noop, lineTo: noop, arc: noop, stroke: noop, fill: noop, save: noop, restore: noop, setTransform: noop, drawImage: noop };
    }
    try{ el.getContext = function(type){ if (String(type).indexOf('2d') === 0) return sink; return real; }; }catch(e){}
    return real;
  }
  function clearReal(cv){
    if (!cv) return;
    var ctx = getRealCtx(cv);
    if (!ctx) return;
    try{
      ctx.save(); ctx.setTransform(1, 0, 0, 1, 0, 0); ctx.globalAlpha = 1; ctx.clearRect(0, 0, cv.width, cv.height); ctx.restore();
    }catch(e){}
  }

  /* ======================= 3) 槽位发现与镜像复制 ======================= */
  var customSlots = []; // {kind, el}
  var COVER_SEL = '#cover, #fxCoverImg, #ukCoverImg, .pm-lc-cover-img, #popCoverImg, [data-bm-bus-cover]';
  var SLOT_SEL = {
    bg: '#bgFx, #fxBgArtCanvas, canvas[data-bm-bus-slot="bg"]',
    ring: '#coverFx, #fxCanvas, #w2FxCanvas, #ukRingCanvas, .p-fx canvas, .pm-lc-cover-cv, canvas[data-bm-bus-slot="ring"]'
  };
  function collectSlots(kind){
    var out = [];
    var seen = new Set();
    var sel = SLOT_SEL[kind];
    var list = [];
    try{ list = Array.prototype.slice.call(document.querySelectorAll(sel)); }catch(e){ list = []; }
    for (var i = 0; i < list.length; i++){
      var el = list[i];
      if (!el || el.tagName !== 'CANVAS' || seen.has(el)) continue;
      seen.add(el);
      out.push(el);
    }
    for (var j = 0; j < customSlots.length; j++){
      var s = customSlots[j];
      if (s && s.kind === kind && s.el && !seen.has(s.el)){ seen.add(s.el); out.push(s.el); }
    }
    // 非主画布一律装沉槽（重复绘制器全部失效）
    for (var k = 0; k < out.length; k++){
      if (!isMasterCandidate(out[k])) installSink(out[k]);
    }
    return out;
  }
  var dprCap = 1.25;
  function slotPixelSize(el, master){
    var r = getRect(el) || { width: 0, height: 0 };
    var dpr = Math.min(window.devicePixelRatio || 1, dprCap);
    // 与主画布同像素密度（同尺寸槽 1:1 复制，不同尺寸槽按同密度缩放 → 像素/样式完全一致）
    var scale = dpr;
    try{
      var mr = master ? getRect(master) : null;
      if (mr && mr.width > 2 && master.width > 2){
        var ms = master.width / mr.width;
        if (ms > 0.25 && ms < 4) scale = ms;
      }
    }catch(e){}
    // W25-FX1：宽/高共用单一等比系数 fit，不再分别用 1920/1080 截断（保持 pw/ph == 槽位 CSS rect 比例）
    var pw0 = Math.max(2, r.width * scale), ph0 = Math.max(2, r.height * scale);
    var fit = Math.min(1, 1920 / pw0, 1080 / ph0);
    if (!(fit > 0)) fit = 1;
    var pw = Math.max(2, Math.round(pw0 * fit));
    var ph = Math.max(2, Math.round(ph0 * fit));
    return { pw: pw, ph: ph, rect: r };
  }
  function blitToSlot(master, el, kind, lowPerf, visKnown){
    if (!master || !el || el === master) return false;
    if (!isMasterCandidate(el) && !el.__bmBusCtx) installSink(el);
    if (visKnown === false) return false;
    if (visKnown !== true && !isElVisible(el)) return false; // 调用方已确认可见时直接复用，省掉重复 getComputedStyle+rect
    // 全屏舞台打开时，首页画布在舞台后面，不必再复制（切回首页 fxFrame 会重绘主画布）
    if (state.stageOn && (el.id === 'bgFx' || el.id === 'coverFx')) return false;
    if (!state.stageOn && (el.id === 'fxCanvas' || el.id === 'fxBgArtCanvas' || el.id === 'w2FxCanvas')) return false;
    var ctx = getRealCtx(el);
    if (!ctx) return false;
    var ss = slotPixelSize(el, master);
    var pw = ss.pw, ph = ss.ph;
    if (el.width !== pw || el.height !== ph){ el.width = pw; el.height = ph; }
    var mw = master.width || 0, mh = master.height || 0;
    if (mw < 2 || mh < 2) return false;
    try{
      ctx.save();
      ctx.setTransform(1, 0, 0, 1, 0, 0);
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = 'source-over';
      ctx.clearRect(0, 0, pw, ph);
      if (kind === 'ring'){
        // W25-FX1：环形镜像去掉 0.28 阈值特判，统一始终等比居中；比例已一致时即 0 偏移整幅直画、不拉伸
        var rSc = Math.min(pw / mw, ph / mh);
        var rDw = mw * rSc, rDh = mh * rSc;
        var rDx = (pw - rDw) * 0.5, rDy = (ph - rDh) * 0.5;
        if (Math.abs(rDx) < 0.01 && Math.abs(rDy) < 0.01 && Math.abs(rDw - pw) < 0.01 && Math.abs(rDh - ph) < 0.01){
          ctx.drawImage(master, 0, 0, mw, mh, 0, 0, pw, ph);
        } else {
          ctx.drawImage(master, 0, 0, mw, mh, rDx, rDy, rDw, rDh);
        }
      } else {
        ctx.drawImage(master, 0, 0, mw, mh, 0, 0, pw, ph);
      }
      ctx.restore();
    }catch(e){ return false; }
    return true;
  }

  /* ======================= 4) 频谱（唯一取流） ======================= */
  function ensureAnalyser(){
    try{
      var B = window.__bmLyrBridge;
      if (!B) return false;
      if (B.fxAnalyserRef) return true;
      // 需要时才建立唯一 AudioContext/analyser（页面内 ensureAudioFx 自带单例保护）
      var prevForce = window.__bmEqForceAudio;
      window.__bmEqForceAudio = true;
      try{ if (B.ensureFxAudioExt) B.ensureFxAudioExt(); }catch(e){}
      window.__bmEqForceAudio = prevForce;
      return !!B.fxAnalyserRef;
    }catch(e){ return false; }
  }
  function hashBins(bins, n){
    if (!bins || !bins.length) return 0;
    var len = Math.min(n || 24, bins.length), h = 2166136261;
    for (var i = 0; i < len; i++){ h ^= bins[i]; h = Math.imul(h, 16777619); }
    return (h >>> 0);
  }
  function sampleSpectrum(){
    try{
      var B = window.__bmLyrBridge;
      var an = B && B.fxAnalyserRef;
      var bins = B && B.fxBinsRef;
      R.spectrum.analyser = !!an;
      if (an && bins){
        R.spectrum.frames++;
        if ((R.spectrum.frames & 3) === 0){
          R.spectrum.lastHash = hashBins(bins, 24);
          R.spectrum.lastAt = nowMs();
          R.spectrum.note = 'single fxAnalyser -> bg + ring';
        }
      }
    }catch(e){}
  }

  /* ======================= 5) 歌词：唯一内核 + 镜像分发 ======================= */
  function initLyric(){
    var core = window.BmLyricCore;
    if (!core) return;
    R.lyric.core = true;
    if (!R.lyric.wrapped && typeof core.tick === 'function'){
      var origTick = core.tick.bind(core);
      var lastCall = 0;
      core.tick = function(force){
        var t = nowMs();
        // 合并重复 tick：50ms 定时器 + fxFrame 每帧 kick + 音频事件，同帧/过近调用合并（强制事件除外）
        // 窗口从 28ms 调到 45ms：避免 fxFrame 以约33ms间隔反复触发内核整轮计算（原设计为 50ms/20Hz），让节拍与歌词回调间隔均匀
        if (!force && lastCall && (t - lastCall) < 45){ R.lyric.skipped++; return undefined; }
        lastCall = t;
        return origTick(force);
      };
      R.lyric.wrapped = true;
      core.__bmBusWrapped = true;
    }
    if (!R.lyric.registered && typeof core.registerRenderer === 'function'){
      core.registerRenderer('w16BusLyricMirror', function(st){
        R.lyric.ticks++;
        R.lyric.lastAt = nowMs();
        R.lyric.state = {
          key: st.key || '', idx: st.idx, rawIdx: st.rawIdx, t: Math.round((st.time || 0) * 100) / 100,
          tLyric: Math.round((st.tLyric || 0) * 100) / 100, progress: Math.round((st.progress || 0) * 1000) / 1000,
          cur: st.curText || '', next: st.nextText || ''
        };
        // 镜像槽：与主歌词同源同帧状态（不重建节点，只同步文本/进度）
        var nodes = [];
        try{ nodes = document.querySelectorAll('[data-bm-bus-lyric-slot]'); }catch(e){}
        R.lyric.slots = nodes.length;
        if (nodes.length){
          var pct = (Math.round((st.progress || 0) * 1000) / 10).toFixed(1) + '%';
          for (var i = 0; i < nodes.length; i++){
            var el = nodes[i];
            if (!el) continue;
            var part = el.getAttribute('data-bm-bus-lyric-part') || 'cur';
            var txt = part === 'next' ? (st.nextText || '') : (part === 'both' ? ((st.curText || '') + (st.nextText ? ' / ' + st.nextText : '')) : (st.curText || ''));
            if (el.textContent !== txt) el.textContent = txt;
            var pv = (el.getAttribute('data-bm-bus-lyric-progress') === '1') ? pct : null;
            if (pv && el.style.getPropertyValue('--p') !== pv) el.style.setProperty('--p', pv);
          }
        }
      });
      R.lyric.registered = true;
    }
  }

  /* ======================= 6) 封面：唯一数据源 + 多位置镜像 ======================= */
  function currentCoverInfo(){
    try{
      var M = window.__bmMain;
      if (!M || !M.curKey) return { src: '', key: '', title: '' };
      var key = String(M.curKey || '');
      var it = (M.byKey && M.byKey.get) ? M.byKey.get(key) : null;
      var u = it ? String(it.cover || it.pic || '') : '';
      if (u.indexOf('//') === 0) u = 'https:' + u;
      return { src: u, key: key, title: it ? String(it.title || '') : '' };
    }catch(e){ return { src: '', key: '', title: '' }; }
  }
  function syncCover(t){
    if (t - R.cover.lastCheck < 280) return;
    R.cover.lastCheck = t;
    var info = currentCoverInfo();
    if (!info.src){
      // 封面缺失时继续使用 img 上已有 src（若有）作为主数据，避免把界面清空
      if (R.cover.src) info.src = R.cover.src;
      else return;
    }
    if (info.src !== R.cover.src || info.key !== R.cover.key){
      R.cover.src = info.src; R.cover.key = info.key; R.cover.title = info.title;
      R.cover.updates++;
    }
    var imgs = [];
    try{ imgs = Array.prototype.slice.call(document.querySelectorAll(COVER_SEL)); }catch(e){ imgs = []; }
    var synced = 0, total = 0;
    for (var i = 0; i < imgs.length; i++){
      var img = imgs[i];
      if (!img || img.tagName !== 'IMG') continue;
      total++;
      // 首页 #cover 与全屏 #fxCoverImg 可独立存在，但共用同一封面数据（同一 URL）
      if (!img.getAttribute('src')) img.setAttribute('src', R.cover.src);
      else if (img.getAttribute('src') !== R.cover.src){ img.setAttribute('src', R.cover.src); }
      if (img.getAttribute('src') === R.cover.src) synced++;
    }
    R.cover.slots = total; R.cover.synced = synced;
  }

  /* ======================= 7) 音频 / 视频单源租约 ======================= */
  function syncAudio(t){
    if (t - R.audio.lastCheck < 900) return;
    R.audio.lastCheck = t;
    var els = [];
    try{ els = Array.prototype.slice.call(document.querySelectorAll('audio')); }catch(e){}
    R.audio.elements = els.length;
    var master = $('audio');
    R.audio.master = master ? 'audio' : '';
    var other = 0;
    for (var i = 0; i < els.length; i++){
      var a = els[i];
      if (master && a === master) continue;
      // 非主音频：若被页面意外播放/拉流，暂停并清源，保证全页只有一个音频源
      if (a.getAttribute('src') || a.srcObject || !a.paused){
        other++;
        try{ a.pause(); }catch(e){}
        try{ if (a.removeAttribute) a.removeAttribute('src'); }catch(e){}
        try{ a.load(); }catch(e){}
      }
    }
    R.audio.extraPaused = other;
    if (master){ R.audio.src = master.currentSrc || master.getAttribute('src') || ''; }
    R.audio.contexts = window.__bmAudioCtx ? 1 : 0;
  }
  function videoPriority(id){
    if (id === 'mvVideo') return 3;
    if (id === 'fxBgVideo') return 2;
    if (id === 'bgVideo') return 1;
    return 0;
  }
  function ensureVideoMirror(v){
    var cv = v.__bmBusMirror;
    if (!cv){
      cv = document.createElement('canvas');
      cv.className = 'bm-bus-video-mirror';
      cv.setAttribute('data-bm-bus-slot', 'video');
      cv.style.position = 'absolute';
      cv.style.pointerEvents = 'none';
      cv.style.zIndex = '1';
      try{ v.parentNode && v.parentNode.insertBefore(cv, v.nextSibling); }catch(e){}
      v.__bmBusMirror = cv;
    }
    var vr = getRect(v); var pr = v.parentNode ? getRect(v.parentNode) : null;
    var cs; try{ cs = getComputedStyle(v); }catch(e){ cs = null; }
    if (vr){
      cv.style.left = (vr.left - (pr ? pr.left : 0)) + 'px';
      cv.style.top = (vr.top - (pr ? pr.top : 0)) + 'px';
      cv.style.width = vr.width + 'px'; cv.style.height = vr.height + 'px';
      if (cs){ cv.style.objectFit = cs.objectFit || 'contain'; cv.style.filter = cs.filter || ''; cv.style.opacity = '0'; }
      cv.style.display = 'block';
    }
    return cv;
  }
  function dropVideoMirror(v){
    var cv = v && v.__bmBusMirror;
    if (cv){ try{ cv.parentNode && cv.parentNode.removeChild(cv); }catch(e){} v.__bmBusMirror = null; }
  }
  function syncVideoLease(t){
    if (t - R.video.lastCheck < 1000) return; // 仅做状态登记与历史镜像清理，1s 一次即可（不再每 350ms 扫描打断播放）
    R.video.lastCheck = t;
    // 原实现严重破坏音画同步与 CPU：
    //   1) 每 350ms 按固定优先级把次要 <video> pause()，下一轮因 v.paused 跳过分组，清理段又调用 old.el.play() 拉起
    //      → 造成 350~700ms 周期的 pause→play 振荡，解码器反复 preroll 停顿，屏幕背景/舞台视频不断掉拍落后音频并卡顿；
    //   2) 优先级写死 mvVideo(3) > fxBgVideo(2) > bgVideo(1)，全屏舞台开着时小窗 mvVideo 被当主源、全屏 fxBgVideo 反而被暂停；
    //   3) 镜像画布 ensureVideoMirror 设置 opacity:'0'（根本看不见），却每轮做 rect/getComputedStyle 读取并增删 DOM 画布。
    // 修复原则：音视频画面统一由 bmSyncVideoToAudio / wpSyncBgVideo / syncKaraVideos 对齐同一 #audio 时钟，租约不再 pause 任何正在播的画面、
    // 也绝不在清理时调用 play()；只登记同源统计并清理历史遗留镜像画布（清理镜像只删 canvas，不碰视频 play/pause 状态）。
    var oldMirrors = R.video.mirrors || {};
    Object.keys(oldMirrors).forEach(function(id){
      var old = oldMirrors[id];
      if (old && old.el){ try{ dropVideoMirror(old.el); }catch(e){} }
    });
    var list = [];
    try{ list = Array.prototype.slice.call(document.querySelectorAll('video')); }catch(e){}
    var groups = {};
    for (var i = 0; i < list.length; i++){
      var v = list[i];
      if (!v || !v.id) continue;
      if (v.id === 'srLiveVideo' || v.id === 'srAbVideo' || v.id === 'popMvVideo') continue;
      var src = v.currentSrc || v.getAttribute('src') || '';
      if (!src && !v.srcObject) continue;
      if (v.paused || v.ended) continue; // 只读 paused 标志，不调 getComputedStyle / getBoundingClientRect
      var key = v.srcObject ? ('obj:' + v.id) : normUrl(src);
      (groups[key] = groups[key] || []).push(v);
    }
    var leases = [];
    Object.keys(groups).forEach(function(key){
      var arr = groups[key];
      arr.sort(function(a, b){ return videoPriority(b.id) - videoPriority(a.id); }); // 只按 id 优先级排序做记录，不读 DOM 几何
      leases.push({ key: key, master: arr[0] ? arr[0].id : '', count: arr.length });
    });
    R.video.groups = leases;
    R.video.leases = Object.keys(groups).length;
    R.video.mirrors = {};
    R.video.master = leases.length ? leases[0].master : '';
    R.video.lastNote = '同源多路画面由统一主时钟对齐，租约不打断播放';
  }
  function drawVideoMirrors(){
    var ids = Object.keys(R.video.mirrors || {});
    for (var i = 0; i < ids.length; i++){
      var m = R.video.mirrors[ids[i]];
      if (!m || !m.cv || !m.master) continue;
      if (!isElVisible(m.cv)) continue;
      var pw = Math.max(2, Math.round(m.cv.clientWidth || 0)), ph = Math.max(2, Math.round(m.cv.clientHeight || 0));
      if (m.cv.width !== pw || m.cv.height !== ph){ m.cv.width = pw; m.cv.height = ph; }
      try{
        var vw = m.master.videoWidth || 0, vh = m.master.videoHeight || 0;
        if (!vw || !vh) continue;
        var ctx = m.cv.getContext('2d');
        if (!ctx) continue;
        ctx.clearRect(0, 0, pw, ph);
        var sc = Math.min(pw / vw, ph / vh), dw = vw * sc, dh = vh * sc;
        ctx.drawImage(m.master, (pw - dw) / 2, (ph - dh) / 2, dw, dh);
      }catch(e){}
    }
  }

  /* ======================= 8) 总线帧循环 ======================= */
  function computePause(t){
    if (state.debugPause) return 'debug';
    try{ if (document.hidden) return 'hidden'; }catch(e){}
    state.effMotion = effMotion();
    if (state.effMotion === 'off') return 'motion-off';
    if (state.perf.offline) return 'perf-offline';
    return '';
  }
  function computeFps(){
    var b = body();
    var hot = !!(b && b.classList.contains('bm-perf-hot'));
    var guard = !!(b && b.classList.contains('bm-perf-guard'));
    var motion = state.effMotion;
    var base = Number(window.__PERF_FPS__) || 60;
    try{ if (window.__bmAnim && typeof window.__bmAnim.fxFps === 'function'){ var _af = window.__bmAnim.fxFps(); if (_af > 0) base = _af; } }catch(e){}
    if (!isFinite(base) || base <= 0 || base > 240) base = 60;
    if (hot) base = Math.min(base, 20);
    else if (motion === 'reduced') base = Math.min(base, 24);
    else if (guard) base = Math.min(base, 30);
    return Math.max(8, Math.round(base));
  }
  function detectGl(){
    var gv = window.bmGlViz;
    var gs = null;
    try{ gs = gv && gv.getState ? gv.getState() : null; }catch(e){}
    var cv = $('bmGlVizCanvas');
    var vis = isElVisible(cv);
    var active = !!(gs && gs.active && gs.style !== 'off' && vis);
    return { gs: gs, cv: cv, active: active };
  }
  var layerCache = { at: 0, fx: {}, main: {}, bgStyleSel: '', ringStyleSel: '' };
  // 与页面 W2 片段一致：这些“环形/居中款”作为背景时会与外圈重复，页面压制背景是合理的
  var RING_DUP_STYLES = {
    mc_ring: 1, ncs_neon: 1, orbit_burst: 1, luma_web: 1, ncs_prism: 1,
    spiral_tower: 1, v1_ripple_orbs: 1, luma_ice: 1, luma_cyan: 1, luma_violet: 1,
    avee_mirror: 1, audio_smooth: 1, gpt_holo_core: 1, luma_squircle: 1, raiden_storm: 1
  };
  function detectLayers(){
    var t = nowMs();
    if (!layerCache.at || t - layerCache.at > 260){
      layerCache.at = t;
      layerCache.fx = readLayers('fx') || {};
      layerCache.main = readLayers('main') || {};
      var bgS = $('fxBgArtSel'), rS = $('fxStageArtSel');
      layerCache.bgStyleSel = bgS ? String(bgS.value || '') : '';
      layerCache.ringStyleSel = rS ? String(rS.value || '') : '';
    }
    var stageOn = isStageOn();
    var fx = layerCache.fx, mn = layerCache.main;
    var homeBgOn = !!(body() && body().classList.contains('bg-fx'));
    var homeRingOn = (typeof mn.ringOn === 'boolean') ? mn.ringOn : (lsGet('fx_style') !== 'off');
    var stageBgOn = (typeof fx.bgFxOn === 'boolean') ? fx.bgFxOn : false;
    var stageRingOn = (typeof fx.ringOn === 'boolean') ? fx.ringOn : (lsGet('fx_stage_art') !== 'off');
    var bgStyle, ringStyle;
    if (stageOn){
      bgStyle = layerCache.bgStyleSel || fx.bgFxStyle || '';
      ringStyle = layerCache.ringStyleSel || fx.ringStyle || '';
    } else {
      bgStyle = layerCache.bgStyleSel || mn.bgFxStyle || fx.bgFxStyle || '';
      ringStyle = layerCache.ringStyleSel || mn.ringStyle || fx.ringStyle || '';
    }
    var st = $('fxStage');
    var staleHideBg = false;
    if (st){
      if (st.classList.contains('w2-hide-ring2d') || st.classList.contains('w2-custom-fx')) stageRingOn = false;
      if (st.classList.contains('w2-hide-bg2d')){
        // W2 的空白抽检误判/压制时：只要图层确实开启且不是“环形重复款”，总线判定背景应显示，
        // 并在渲染时清掉过期的 w2-hide-bg2d，保证背景/环绕各只有一份且都在画。
        if (stageBgOn && bgStyle && !RING_DUP_STYLES[bgStyle] && !st.classList.contains('w2-custom-fx')){
          staleHideBg = true;
        } else {
          stageBgOn = false;
        }
      }
    }
    return {
      stageOn: stageOn, homeBgOn: homeBgOn, homeRingOn: homeRingOn,
      stageBgOn: stageBgOn, stageRingOn: stageRingOn,
      bgStyle: bgStyle, ringStyle: ringStyle,
      staleHideBg: staleHideBg,
      layersFx: fx, layersMain: mn
    };
  }

  function renderTick(ts){
    var t0 = nowMs();
    var perf = perfFlags();
    state.perf = { guard: perf.guard, hot: perf.hot, fpsCap: computeFps() };

    // —— 先做轻量维护（封面/音频/视频租约），即使暂停也保持数据一致
    syncCover(t0);
    syncAudio(t0);
    syncVideoLease(t0);
    if (Object.keys(R.video.mirrors || {}).length) drawVideoMirrors();

    // —— 暂停判定：隐藏/后台、动效总开关 off、测试暂停
    var reason = computePause(t0);
    state.pauseReason = reason;
    if (reason){
      counters.pausedRender++;
      // 暂停时不调用任何渲染器（fxFrame/GL/自定义全停），当前帧保留；不再 N 份重绘
      state.currentDriver = 'paused';
      try{ body().classList.remove('bm-bus-gl-master'); }catch(e){}
      return;
    }

    // —— 帧率控制（性能保护/精简动效自动降帧）
    var fps = state.perf.fpsCap;
    var gap = 1000 / Math.max(8, fps);
    if (state.lastRenderTs && (t0 - state.lastRenderTs) < (gap - 1.2)){
      counters.skippedTicks++;
      return;
    }
    state.lastRenderTs = t0;

    // —— 场景与驱动判定
    var gl = detectGl();
    var stageOn = isStageOn();
    var stageEl = $('fxStage');
    var customActive = !!(stageOn && stageEl && stageEl.classList.contains('w2-custom-fx'));
    // GL 激活优先作为唯一背景主实例；2D 停画，避免两套叠加/两份重绘
    var glActive = !!(gl.active && !customActive);
    var ly = detectLayers();
    state.stageOn = stageOn;
    state.glActive = glActive;
    state.customActive = customActive;

    var lowPerf = perf.hot || state.effMotion === 'reduced' || fps <= 24;

    // —— 1) 资源活动状态预判（唯一实例判定，用于精确计数主渲染次数）
    var bgActive0, ringActive0;
    if (glActive){ bgActive0 = true; ringActive0 = false; }
    else if (customActive){ bgActive0 = false; ringActive0 = true; }
    else {
      bgActive0 = stageOn ? !!ly.stageBgOn : !!ly.homeBgOn;
      ringActive0 = stageOn ? !!ly.stageRingOn : !!ly.homeRingOn;
    }

    // —— 2) 驱动唯一特效渲染源（每帧只允许一个主渲染器工作）
    var bgMaster = null, ringMaster = null;
    if (glActive){
      // 唯一 GL 主渲染：由总线每帧同步画一次（其自身 rafLoop 已被门闸阻断）
      state.currentDriver = 'gl';
      try{
        var gs = gl.gs;
        var styleNow = (gs && gs.style && gs.style !== 'auto') ? (gs.currentStyle || gs.style) : '';
        if (window.bmGlViz && window.bmGlViz.drawNow){
          if (styleNow) window.bmGlViz.drawNow(styleNow); else window.bmGlViz.drawNow();
        }
        counters.glDraws++;
      }catch(e){ state.lastError = 'gl:' + String(e && e.message || e); }
      bgMaster = gl.cv; R.bg.masterId = 'bmGlVizCanvas'; R.bg.driver = 'gl';
      R.bg.style = (gl.gs && (gl.gs.currentStyle || gl.gs.style)) || '';
      R.bg.renders++;
      R.ring.masterId = ''; R.ring.master = null; R.ring.driver = ''; R.ring.active = false;
    } else if (customActive){
      // 唯一 W2 轻量特效（整屏涟漪环）：由总线唤起，自循环已阻断
      state.currentDriver = 'custom';
      if (gate.captured.custom){
        try{ gate.captured.custom(ts); counters.customRuns++; }catch(e){ state.lastError = 'custom:' + String(e && e.message || e); }
      }
      ringMaster = $('w2FxCanvas');
      R.ring.masterId = 'w2FxCanvas'; R.ring.driver = 'custom'; R.ring.style = 'w2_light_rings';
      R.ring.renders++;
      R.bg.masterId = ''; R.bg.master = null; R.bg.driver = ''; R.bg.active = false;
    } else {
      // 唯一 2D 主渲染：唤起 fxFrame 一次（它内部只画当前场景的主画布：1 背景 + 1 环绕）
      state.currentDriver = '2d';
      var didRunFx = false;
      if (gate.captured.fxFrame){
        try{ gate.captured.fxFrame(ts); counters.fxRuns++; didRunFx = true; }catch(e){ state.lastError = 'fx:' + String(e && e.message || e); }
      } else if (t0 - counters.lastKickAt > 700){
        counters.lastKickAt = t0;
        try{ if (window.__bmLyrBridge && window.__bmLyrBridge.resumeFx2DExt) window.__bmLyrBridge.resumeFx2DExt(); }catch(e){}
      }
      var bgId = stageOn ? 'fxBgArtCanvas' : 'bgFx';
      var ringId = stageOn ? 'fxCanvas' : 'coverFx';
      bgMaster = $(bgId); ringMaster = $(ringId);
      R.bg.masterId = bgId; R.bg.driver = '2d'; R.bg.style = ly.bgStyle || '';
      R.ring.masterId = ringId; R.ring.driver = '2d'; R.ring.style = ly.ringStyle || '';
      if (didRunFx){ if (bgActive0) R.bg.renders++; if (ringActive0) R.ring.renders++; }
    }
    R.bg.master = bgMaster || null;
    R.ring.master = ringMaster || null;

    // —— 2b) 资源活动状态落库
    var bgActive = bgActive0, ringActive = ringActive0;
    state.bgActive = bgActive;
    state.ringActive = ringActive;
    R.bg.active = bgActive;
    R.ring.active = ringActive;

    // 标记 body 类：GL 唯一主实例时隐藏 2D 主画布（不再两套叠加）
    try{ body().classList.toggle('bm-bus-gl-master', glActive); }catch(e){}
    // 修正 W2 误判压制：2D 非环形背景款被误加 w2-hide-bg2d 时恢复显示（只清过期类，不改用户层开关）
    if (!glActive && !customActive && stageOn && ly.staleHideBg){
      try{
        var stElH = $('fxStage');
        if (stElH && stElH.classList.contains('w2-hide-bg2d')) stElH.classList.remove('w2-hide-bg2d');
      }catch(e){}
    }

    // —— 3) 频谱取样（唯一取流；背景/环绕已在上面共用）
    ensureAnalyser();
    // 取流发生在被唤起的渲染器内部（getByteFrequencyData 只调用一次/帧）；这里只记录哈希
    sampleSpectrum();

    // —— 4) 背景/环绕镜像：槽位列表 250ms 缓存（不再每帧全文档 querySelectorAll + installSink 扫描），
    //        非 blit 帧复用可见性缓存，镜像 blit 限频约 30fps（全帧 drawImage 复制带宽减半以上）；
    //        图层关闭时只在需要时 clear 一次并打标，不再每帧重复 clearRect 一堆空画布。
    var slotScanOk = !!(state._slotCacheAt && (t0 - state._slotCacheAt) < 250 && state._slotCacheBg && state._slotCacheRing && state._slotVisMap);
    if (!slotScanOk){
      var nb = collectSlots('bg'), nr = collectSlots('ring'), vm = new Map();
      state._slotCacheBg = nb; state._slotCacheRing = nr; state._slotVisMap = vm; state._slotCacheAt = t0;
    }
    var bgSlots = state._slotCacheBg || [], ringSlots = state._slotCacheRing || [];
    var visMap = state._slotVisMap || (state._slotVisMap = new Map());
    var canBlit = !state.lastBlitTs || (t0 - state.lastBlitTs) >= 34;
    if (canBlit) state.lastBlitTs = t0;
    var bgCopies = 0, ringCopies = 0;
    var bgSlotInfo = [], ringSlotInfo = [];
    for (var i = 0; i < bgSlots.length; i++){
      var el = bgSlots[i];
      var isMaster = !!bgMaster && el === bgMaster;
      var vis = (canBlit || !visMap.has(el)) ? isElVisible(el) : visMap.get(el);
      visMap.set(el, vis);
      if (bgActive && bgMaster){
        if (isMaster){ /* 主实例：fxFrame/GL 已绘制，不再复制 */ }
        else if (canBlit && vis && blitToSlot(bgMaster, el, 'bg', lowPerf, vis)){ bgCopies++; el.__bmBusClearedAt = 0; }
        bgSlotInfo.push({ id: el.id || ('slot' + i), master: isMaster, visible: vis, w: el.width, h: el.height });
      } else {
        if (vis && !isMaster && !el.__bmBusClearedAt){ clearReal(el); el.__bmBusClearedAt = 1; }
        bgSlotInfo.push({ id: el.id || ('slot' + i), master: isMaster, visible: vis, w: el.width, h: el.height });
      }
    }
    for (var j = 0; j < ringSlots.length; j++){
      var rel = ringSlots[j];
      var rIsMaster = !!ringMaster && rel === ringMaster;
      var rVis = (canBlit || !visMap.has(rel)) ? isElVisible(rel) : visMap.get(rel);
      visMap.set(rel, rVis);
      if (ringActive && ringMaster){
        if (rIsMaster){ /* 主实例已绘制 */ }
        else if (canBlit && rVis && blitToSlot(ringMaster, rel, 'ring', lowPerf, rVis)){ ringCopies++; rel.__bmBusClearedAt = 0; }
        ringSlotInfo.push({ id: rel.id || rel.className || ('rslot' + j), master: rIsMaster, visible: rVis, w: rel.width, h: rel.height });
      } else {
        if (rVis && !rIsMaster && !rel.__bmBusClearedAt){ clearReal(rel); rel.__bmBusClearedAt = 1; }
        ringSlotInfo.push({ id: rel.id || rel.className || ('rslot' + j), master: rIsMaster, visible: rVis, w: rel.width, h: rel.height });
      }
    }
    R.bg.slots = bgSlotInfo; R.ring.slots = ringSlotInfo;
    counters.bgCopies = bgCopies; counters.ringCopies = ringCopies;
    R.bg.copies += bgCopies; R.ring.copies += ringCopies;

    // —— 5) 帧计数 / 最近耗时
    counters.ticks++;
    fpsWin.n++;
    if (t0 - fpsWin.t0 >= 1000){
      fpsWin.fps = Math.round(fpsWin.n * 1000 / (t0 - fpsWin.t0));
      fpsWin.n = 0; fpsWin.t0 = t0;
    }
    counters.lastTickMs = Math.round((nowMs() - t0) * 100) / 100;
  }

  var busRunning = false;
  var tickScheduled = false;
  var busHooked = false;
  /* W47：渲染总线（驱动 fxFrame/GL/custom 唯一主渲染）挂到 W72 帧泵，与定时任务共用同一条 rAF，
     不再单独开常驻 rAF；无帧钩子环境（旧浏览器/单测）自动退回原 prevRAF 路径。 */
  function busW72Hook(ts){
    if (!busRunning) return;
    if (document.hidden && !window.__bmUniKaraPopActive) return;
    try{
      renderTick(typeof ts === 'number' ? ts : nowMs());
    }catch(e){
      state.lastError = 'tick:' + String(e && e.stack || e);
      counters.lastTickMs = 0;
      try{ if (window.__errs) window.__errs.push('bus:' + String(e && e.message || e)); }catch(e2){}
    }
  }
  function scheduleTick(){
    if (tickScheduled || !busRunning) return;
    tickScheduled = true;
    try{
      var g = window.__w72TimerGov;
      if (g && typeof g.addFrameHook === 'function'){
        if (g.addFrameHook(busW72Hook)){ busHooked = true; return; }
      }
      prevRAF(busTick);
    }catch(e){ tickScheduled = false; }
  }
  function busTick(ts){
    tickScheduled = false;
    if (!busRunning) return;
    try{
      renderTick(typeof ts === 'number' ? ts : nowMs());
    }catch(e){
      state.lastError = 'tick:' + String(e && e.stack || e);
      counters.lastTickMs = 0;
      try{ if (window.__errs) window.__errs.push('bus:' + String(e && e.message || e)); }catch(e2){}
    }
    if (busRunning) scheduleTick();
  }
  function startBus(){
    if (busRunning) return;
    busRunning = true;
    state.lastRenderTs = 0;
    tickScheduled = false;
    scheduleTick();
  }
  function stopBus(){
    busRunning = false;
    try{
      var g = window.__w72TimerGov;
      if (busHooked && g && typeof g.removeFrameHook === 'function') g.removeFrameHook(busW72Hook);
    }catch(e){}
    busHooked = false; tickScheduled = false;
  }

  /* ======================= 9) 初始化 ======================= */
  function init(){
    installGate();
    // 预装沉槽：#ukRingCanvas 等可能已存在，动态创建的由 collectSlots 兜底
    try{ installSink($('ukRingCanvas')); }catch(e){}
    // 歌词内核
    initLyric();
    // 若 fxFrame 当前未运行：触发一次 ensureFxLoop，它的下一次 rAF 会被门闸捕获
    if (!gate.captured.fxFrame){
      try{ if (window.__bmLyrBridge && window.__bmLyrBridge.resumeFx2DExt) window.__bmLyrBridge.resumeFx2DExt(); }catch(e){}
    }
    // 首帧兜底：部分页面 load 时特效未启动，稍后再踢一次（只踢一次，不建常驻定时器）
    try{
      setTimeout(function(){
        if (!gate.captured.fxFrame){
          try{ if (window.__bmLyrBridge && window.__bmLyrBridge.resumeFx2DExt) window.__bmLyrBridge.resumeFx2DExt(); }catch(e){}
        }
        ensureAnalyser();
        startBus();
      }, 60);
    }catch(e){ startBus(); }
    startBus();
  }

  /* ======================= 10) 对外 API ======================= */
  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return o; } }
  var bus = {
    version: VERSION,
    owner: 'bmRenderBus',
    get ready(){ return true; },
    get paused(){ return !!state.pauseReason; },
    getState: function(){
      return {
        version: VERSION, driver: state.currentDriver, paused: state.pauseReason || '',
        stageOn: state.stageOn, glActive: state.glActive, customActive: state.customActive,
        bgActive: state.bgActive, ringActive: state.ringActive,
        bgMaster: R.bg.masterId || '', ringMaster: R.ring.masterId || '',
        bgStyle: R.bg.style || '', ringStyle: R.ring.style || '',
        fpsCap: state.perf.fpsCap || 0, effMotion: state.effMotion,
        capturedFxFrame: !!gate.captured.fxFrame, capturedCustom: !!gate.captured.custom,
        lastError: state.lastError || ''
      };
    },
    getStats: function(){
      var st = clone(state);
      return {
        version: VERSION, now: Date.now(),
        running: busRunning, paused: state.pauseReason || '', driver: state.currentDriver,
        motion: state.effMotion, perf: clone(state.perf),
        frames: counters.ticks, skippedTicks: counters.skippedTicks, renderFps: fpsWin.fps,
        lastTickMs: counters.lastTickMs,
        effects: {
          activeBgInstances: glActiveCount(),
          activeRingInstances: ringActiveCount(),
          effectRaf: (busRunning && !state.pauseReason) ? 1 : 0,
          bgActive: !!state.bgActive, ringActive: !!state.ringActive,
          glActive: !!state.glActive, customActive: !!state.customActive, stageOn: !!state.stageOn,
          bgMaster: R.bg.masterId || null, ringMaster: R.ring.masterId || null,
          bgStyle: R.bg.style || '', ringStyle: R.ring.style || ''
        },
        renders: {
          fxRuns: counters.fxRuns, glDraws: counters.glDraws, customRuns: counters.customRuns,
          bgMasterRenders: R.bg.renders, ringMasterRenders: R.ring.renders,
          bgCopies: counters.bgCopies, ringCopies: counters.ringCopies
        },
        legacy: {
          blockedRaf: clone(gate.blocked),
          captured: { fxFrame: !!gate.captured.fxFrame, custom: !!gate.captured.custom },
          sunkCanvasCount: sunk.size,
          sunkCanvases: (function(){ var a = []; sunk.forEach(function(el){ a.push(el.id || el.className || 'canvas'); }); return a; })(),
          neutralizedTimers: ['ukRingCanvas 66ms 绘制器已沉槽（定时器空转 0 绘制）'],
          addedTimers: 0
        },
        resources: {
          bg: clone(R.bg), ring: clone(R.ring), spectrum: clone(R.spectrum),
          lyric: clone(R.lyric), cover: clone(R.cover), audio: clone(R.audio),
          video: { master: R.video.master, leases: clone(R.video.groups), pausedDup: R.video.pausedDup, note: R.video.lastNote, mirrors: Object.keys(R.video.mirrors || {}) }
        },
        gl: (function(){ try{ return window.bmGlViz ? window.bmGlViz.getState() : null; }catch(e){ return null; } })()
      };
    },
    /* 注册一个镜像显示位（背景/环绕/歌词/封面）；返回注销函数 */
    registerSlot: function(kind, el, opts){
      kind = String(kind || '');
      opts = opts || {};
      if (!el) return function(){};
      if (kind === 'lyric'){
        el.setAttribute('data-bm-bus-lyric-slot', '1');
        if (opts.part) el.setAttribute('data-bm-bus-lyric-part', opts.part);
        if (opts.progress) el.setAttribute('data-bm-bus-lyric-progress', '1');
        return function(){ try{ el.removeAttribute('data-bm-bus-lyric-slot'); }catch(e){} };
      }
      if (kind === 'cover'){
        el.setAttribute('data-bm-bus-cover', '1');
        return function(){ try{ el.removeAttribute('data-bm-bus-cover'); }catch(e){} };
      }
      if (kind === 'bg' || kind === 'ring'){
        if (el.tagName === 'CANVAS'){
          el.setAttribute('data-bm-bus-slot', kind);
          el.classList.add('bm-bus-mirror');
          if (!isMasterCandidate(el)) installSink(el);
          try{ el.__bmBusCtx = el.__bmBusCtx || null; }catch(e){}
        }
        customSlots.push({ kind: kind, el: el });
        return function(){
          try{ el.removeAttribute('data-bm-bus-slot'); }catch(e){}
          customSlots = customSlots.filter(function(s){ return s.el !== el; });
        };
      }
      return function(){};
    },
    unregisterSlot: function(el){
      customSlots = customSlots.filter(function(s){ return s.el !== el; });
      try{ if (el){ el.removeAttribute('data-bm-bus-slot'); el.removeAttribute('data-bm-bus-lyric-slot'); el.removeAttribute('data-bm-bus-cover'); } }catch(e){}
    },
    getMaster: function(kind){ return kind === 'bg' ? (R.bg.master || null) : (kind === 'ring' ? (R.ring.master || null) : null); },
    getSlots: function(kind){ return kind === 'bg' ? R.bg.slots.slice() : (kind === 'ring' ? R.ring.slots.slice() : []); },
    getLyricState: function(){ return clone(R.lyric.state); },
    getCoverState: function(){ return clone(R.cover); },
    getSpectrumHash: function(){ return R.spectrum.lastHash; },
    refresh: function(){
      if (!gate.captured.fxFrame){ try{ if (window.__bmLyrBridge && window.__bmLyrBridge.resumeFx2DExt) window.__bmLyrBridge.resumeFx2DExt(); }catch(e){} }
      ensureAnalyser();
      R.cover.lastCheck = 0; R.audio.lastCheck = 0; R.video.lastCheck = 0;
      state.lastRenderTs = 0;
      scheduleTick();
      return true;
    },
    /* 仅调试/测试：手动暂停（模拟后台） */
    setPausedForTest: function(on){ state.debugPause = !!on; if (!on){ state.lastRenderTs = 0; scheduleTick(); } return true; },
    stop: function(){ stopBus(); return true; },
    start: function(){ startBus(); return true; }
  };
  function glActiveCount(){ return (state.glActive ? 1 : 0); }
  function ringActiveCount(){
    if (state.customActive) return 1;
    if (state.glActive) return 0; // GL 单画布即唯一主特效，不再另画环绕
    return (state.ringActive ? 1 : 0);
  }
  // 同步更新 effects.activeBgInstances（避免 getStats 里字段固定）
  var _origGetStats = bus.getStats;
  bus.getStats = function(){
    var s = _origGetStats();
    s.effects.activeBgInstances = state.glActive ? 1 : ((state.bgActive && state.currentDriver === '2d') ? 1 : 0);
    s.effects.activeRingInstances = ringActiveCount();
    return s;
  };

  window.__bmRenderBus = bus;
  try{
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
    else init();
  }catch(e){
    state.lastError = 'init:' + String(e && e.message || e);
    try{ window.__bmRenderBusError = state.lastError; }catch(e2){}
  }
})();
