
(function(){
  'use strict';
  if (window.__bmCoverFxW21 && window.__bmCoverFxW21.version) return;

  /* ======================================================================
   * 0. 配置 / 持久化
   * ====================================================================== */
  var VERSION = 'w21cf-1';
  var LS_KEY = 'bm_coverfx_w21_v1';
  var DEFAULTS = {
    v: 1,
    /* 动词打词 */
    shake: {
      mode: 'off',         /* W25 默认关闭（用户手动开启或高档自动温和联动） */
      strength: 1.0,       /* 0 ~ 2（1=标准） */
      maxScale: 0.055,     /* 最大缩放增量（1 → 1.055） */
      maxRotate: 1.5,      /* 最大旋转（度） */
      maxShift: 1.8,       /* 最大位移（px） */
      baseAmp: 0.36,       /* 连续能量分量 */
      pulseAmp: 0.66,      /* 拍点脉冲分量 */
      onsetRatio: 1.22,    /* 起拍阈值：低频 > 均值×ratio */
      onsetFloor: 0.10,    /* 起拍最低低频能量 */
      decay: 0.86          /* 脉冲每帧衰减 */
    },
    /* 外延律动联动 */
    fx: { pulse: true, pulseAmt: 0.022 },
    /* 自动判定（迟滞 + 平滑，防自动切换闪烁） */
    auto: {
      evalMs: 800,
      lowGain: 0.42, midGain: 0.74, highGain: 1.0,
      lowE: 0.16, highE: 0.34,
      silentE: 0.035, silentHits: 4, wakeE: 0.09,
      smooth: 0.28
    },
    /* 封面显示兜底 */
    fix: {
      retryDelays: [140, 380],
      watchdogMs: 2600,
      eagerSel: '#bm9List, #plmLpDetail, #psqList, #plmQList',
      enableRetry: true,
      enableWatchdog: true,
      enableEager: true
    }
  };

  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return o; } }
  function clamp(v, a, b, d){ v = Number(v); return isFinite(v) ? Math.min(b, Math.max(a, v)) : d; }
  function merge(dst, src){
    if (!src || typeof src !== 'object') return dst;
    Object.keys(src).forEach(function(k){
      var v = src[k];
      if (v && typeof v === 'object' && !Array.isArray(v) && dst[k] && typeof dst[k] === 'object' && !Array.isArray(dst[k])) merge(dst[k], v);
      else if (v !== undefined) dst[k] = v;
    });
    return dst;
  }
  function loadCfg(){
    var c = clone(DEFAULTS);
    try{
      var raw = localStorage.getItem(LS_KEY);
      if (raw){ var j = JSON.parse(raw); if (j && typeof j === 'object') merge(c, j); }
    }catch(e){}
    sanitize(c);
    return c;
  }
  function sanitize(c){
    var s = c.shake || (c.shake = clone(DEFAULTS.shake));
    if (['auto', 'on', 'off'].indexOf(s.mode) < 0) s.mode = 'auto';
    s.strength = Math.round(clamp(s.strength, 0, 2, 1) * 100) / 100;
    s.maxScale = clamp(s.maxScale, 0, 0.14, 0.055);
    s.maxRotate = clamp(s.maxRotate, 0, 4, 1.5);
    s.maxShift = clamp(s.maxShift, 0, 5, 1.8);
    s.baseAmp = clamp(s.baseAmp, 0, 1.5, 0.36);
    s.pulseAmp = clamp(s.pulseAmp, 0, 1.5, 0.66);
    s.onsetRatio = clamp(s.onsetRatio, 1.05, 2.0, 1.22);
    s.onsetFloor = clamp(s.onsetFloor, 0.02, 0.6, 0.10);
    s.decay = clamp(s.decay, 0.6, 0.97, 0.86);
    var f = c.fx || (c.fx = clone(DEFAULTS.fx));
    f.pulse = f.pulse !== false;
    f.pulseAmt = clamp(f.pulseAmt, 0, 0.08, 0.022);
    var a = c.auto || (c.auto = clone(DEFAULTS.auto));
    a.evalMs = Math.round(clamp(a.evalMs, 300, 3000, 800));
    a.lowGain = clamp(a.lowGain, 0, 1, 0.42);
    a.midGain = clamp(a.midGain, 0, 1, 0.74);
    a.highGain = clamp(a.highGain, 0, 1, 1.0);
    a.lowE = clamp(a.lowE, 0.02, 0.6, 0.16);
    a.highE = clamp(a.highE, a.lowE + 0.02, 0.9, 0.34);
    a.silentE = clamp(a.silentE, 0.005, 0.2, 0.035);
    a.silentHits = Math.round(clamp(a.silentHits, 1, 20, 4));
    a.wakeE = clamp(a.wakeE, a.silentE + 0.01, 0.5, 0.09);
    a.smooth = clamp(a.smooth, 0.05, 1, 0.28);
    var x = c.fix || (c.fix = clone(DEFAULTS.fix));
    if (!Array.isArray(x.retryDelays)) x.retryDelays = [140, 380];
    x.retryDelays = x.retryDelays.slice(0, 3).map(function(n){ return Math.round(clamp(n, 50, 3000, 200)); });
    x.watchdogMs = Math.round(clamp(x.watchdogMs, 800, 8000, 2600));
    x.enableRetry = x.enableRetry !== false;
    x.enableWatchdog = x.enableWatchdog !== false;
    x.enableEager = x.enableEager !== false;
  }
  function saveCfg(){ try{ localStorage.setItem(LS_KEY, JSON.stringify(C)); }catch(e){} }

  var C = loadCfg();
  var DBG = {
    frames: 0, onsets: 0, lastPulse: 0, lastAmp: 0, lastGain: 0, autoGain: 0, target: 'mid',
    reason: 'init', energy: 0, bass: 0, avg: 0, silentStreak: 0,
    imgScanned: 0, imgRetries: 0, imgPlaceholders: 0, imgOk: 0, stuckFixed: 0, eagerSet: 0,
    errors: []
  };
  function logErr(e){ try{ if (DBG.errors.length < 30) DBG.errors.push(String((e && e.stack) || e).slice(0, 260)); }catch(_){} }

  /* ======================================================================
   * 1. 封面显示兜底
   * ====================================================================== */
  var COVER_RE = /cover|thumb|psq-th|bm9-th|plm-thumb|bcp-th|sid-cover|lof-th|pm-q-th|pm-lc-qth|pm-lc-cover|pmm-th|bme-th|uk-img|fxCover|fxsNowCover|qrow|pm-vth|pm-cover/i;
  var COVER_HOST_RE = /(^|\.)(hdslb|bilibili)\.com$/i;
  var SLOT_IDS = ['cover', 'pbCover', 'fxCoverImg', 'fxsNowCover', 'ukCoverImg', 'popCoverImg', 'pmCoverBtnImg'];
  function isCoverImg(img){
    if (!img || img.tagName !== 'IMG') return false;
    if (img.id && SLOT_IDS.indexOf(img.id) >= 0) return true;
    var cls = typeof img.className === 'string' ? img.className : '';
    if (COVER_RE.test(cls)) return true;
    try{
      if (img.closest && img.closest('#coverStage, #psqList, #bm9List, #plmLpDetail, #plmQList, #bmCollapseFillPanel, #upNextList, .qrow, #fxdList, #kwListKara, #kwListWall, #ukCoverBox, .fxs-now, #bmW9ListPop')) return true;
    }catch(e){}
    return false;
  }
  function absUrl(u){ try{ return new URL(u, location.href).href; }catch(e){ return String(u || ''); } }
  function normalizeCoverUrl(u){
    u = String(u || '').trim();
    if (!u || u.indexOf('data:') === 0 || u.indexOf('blob:') === 0) return u;
    if (u.indexOf('//') === 0) u = 'https:' + u;
    return u;
  }
  function swapScheme(u){
    try{
      var x = new URL(u, location.href);
      if (COVER_HOST_RE.test(x.hostname)){
        x.protocol = (x.protocol === 'http:') ? 'https:' : 'http:';
        return x.href;
      }
    }catch(e){}
    return '';
  }
  function withBust(u, n){
    try{
      var x = new URL(u, location.href);
      x.searchParams.set('bm21r', String(n));
      return x.href;
    }catch(e){
      return u + (u.indexOf('?') < 0 ? '?' : '&') + 'bm21r=' + n;
    }
  }
  var PLACEHOLDER = 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 160 160">' +
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#22324f"/><stop offset="0.55" stop-color="#3a2b4d"/><stop offset="1" stop-color="#4b2b3d"/></linearGradient></defs>' +
    '<rect width="160" height="160" fill="url(#g)"/>' +
    '<circle cx="80" cy="80" r="34" fill="none" stroke="rgba(255,255,255,.20)" stroke-width="2"/>' +
    '<path d="M92 58v38a10 10 0 1 1-8-9.8V66l-24 6v26a10 10 0 1 1-8-9.8V64z" fill="rgba(255,255,255,.62)"/>' +
    '</svg>');

  function hardenImg(img){
    if (!img || img.tagName !== 'IMG') return;
    try{
      if (!img.getAttribute('referrerpolicy')) img.setAttribute('referrerpolicy', 'no-referrer');
      var raw = img.getAttribute('src') || '';
      if (raw && raw.indexOf('//') === 0 && raw.indexOf('data:') !== 0){
        var norm = normalizeCoverUrl(raw);
        if (norm && norm !== raw) { img.__bm21Self = absUrl(norm); img.setAttribute('src', norm); return; }
      }
      DBG.imgScanned++;
      if (isCoverImg(img) && img.complete && img.naturalWidth > 0 && !img.__bm21Counted){ img.__bm21Counted = 1; DBG.imgOk++; }
    }catch(e){ logErr(e); }
  }
  function scanImgs(root){
    try{
      if (!root) return;
      if (root.tagName === 'IMG'){ hardenImg(root); return; }
      if (!root.querySelectorAll) return;
      var list = root.querySelectorAll('img');
      for (var i = 0; i < list.length; i++) hardenImg(list[i]);
    }catch(e){ logErr(e); }
  }

  /* 图片错误重试 / 占位（只处理封面类图；头像/表情等仍由原逻辑处理） */
  function handleImgError(e){
    var img = e && e.target;
    if (!img || img.tagName !== 'IMG') return;
    if (img.__bm21Ph) return;
    var cur = img.currentSrc || img.src || '';
    if (!cur || cur.indexOf('data:') === 0 || cur.indexOf('blob:') === 0) return;
    if (!isCoverImg(img)) return;
    if (!C.fix.enableRetry){ return; }
    /* 新图（相对于上一次处理）→ 重置计数 */
    if (img.__bm21Last && absUrl(img.__bm21Last) !== absUrl(cur)) { img.__bm21Try = 0; }
    if (!img.__bm21Last || absUrl(img.__bm21Last) !== absUrl(cur)){
      if (!img.__bm21Try) img.__bm21Base = cur;
    }
    var n = img.__bm21Try || 0;
    img.__bm21Last = cur;
    var tryLimit = Math.max(1, C.fix.retryDelays.length);
    if (n >= tryLimit){
      /* 放弃：用占位图，绝不显示破图标/白块 */
      img.__bm21Ph = 1;
      img.classList.add('bm21-img-ph');
      img.classList.remove('bm21-img-retry');
      DBG.imgPlaceholders++;
      try{ img.removeAttribute('srcset'); }catch(_e){}
      try{ img.setAttribute('data-bm21-ph', '1'); }catch(_e3){}
      try{ img.__bm21Self = absUrl(PLACEHOLDER); }catch(_e4){}
      try{ img.src = PLACEHOLDER; }catch(_e2){}
      try{ img.__bm21Self = absUrl(PLACEHOLDER); }catch(_e5){}
      img.dispatchEvent(new CustomEvent('bm21-img-placeholder', { bubbles: true }));
      return;
    }
    var base = img.__bm21Base || cur;
    var next = '';
    if (n === 0){
      /* 第一次：确保 no-referrer 后再试（换 https 或加 cache-bust 绕过 403 缓存） */
      try{ img.setAttribute('referrerpolicy', 'no-referrer'); img.referrerPolicy = 'no-referrer'; }catch(_e4){}
      next = swapScheme(base);
      if (!next || absUrl(next) === absUrl(base)) next = withBust(base, 1);
    } else {
      /* 第二次：换协议（http↔https）再试；若本来就是相对路径则换参数 */
      next = swapScheme(base);
      if (next && absUrl(next) !== absUrl(base)) next = withBust(next, 2);
      else next = withBust(base, 2 + n);
    }
    img.__bm21Try = n + 1;
    img.__bm21Last = next;
    img.__bm21Self = absUrl(next);
    DBG.imgRetries++;
    img.classList.add('bm21-img-retry');
    var delay = C.fix.retryDelays[n] || 300;
    setTimeout(function(){
      try{
        if (img.__bm21Ph) return;
        img.src = next;
      }catch(_e5){}
    }, delay);
  }
  function handleImgLoad(e){
    var img = e && e.target;
    if (!img || img.tagName !== 'IMG') return;
    if (img.__bm21Ph){
      /* 占位图也在 load 里；保留占位标记，不计入成功 */
      return;
    }
    if (isCoverImg(img)){
      img.classList.remove('bm21-img-retry');
      img.__bm21Try = 0;
      if (img.naturalWidth > 0 && !img.__bm21Counted){ img.__bm21Counted = 1; DBG.imgOk++; }
    }
  }

  /* W16-P 残影 opacity 卡死自愈：仅处理 6 个主封面位，且无挂起/运行中动画时才恢复 */
  function applyWatchdog(){
    var fixed = 0;
    for (var i = 0; i < SLOT_IDS.length; i++){
      var img = document.getElementById(SLOT_IDS[i]);
      if (!img || img.tagName !== 'IMG') continue;
      try{
        if (img.__bm21Ph) continue;
        if (!(img.complete && img.naturalWidth > 0)) continue;
        if (img.__bm16Pending) continue;
        if (img.__bm16Anim) continue;
        if (img.__bm16FxOverlay) continue;
        var runningAnim = false;
        if (img.getAnimations){
          var ans = img.getAnimations();
          for (var k = 0; k < ans.length; k++){ if (ans[k] && ans[k].playState === 'running'){ runningAnim = true; break; } }
        }
        if (runningAnim) continue;
        var cs = getComputedStyle(img);
        if (cs.opacity === '0' || img.style.getPropertyValue('opacity') === '0'){
          if (img.style.getPropertyValue('opacity')) img.style.removeProperty('opacity');
          if (img.style.getPropertyValue('transition') === 'none') img.style.removeProperty('transition');
          if (img.__bm16FxOverlay) { try{ if (img.__bm16FxOverlay.g && img.__bm16FxOverlay.g.parentNode) img.__bm16FxOverlay.g.parentNode.removeChild(img.__bm16FxOverlay.g); }catch(_e){} img.__bm16FxOverlay = null; }
          fixed++;
        }
      }catch(e){ logErr(e); }
    }
    /* 主封面被 m-cover-off 误伤：首页仍遵用户设置；KTV/全屏由 CSS 兜底（这里补 inline 清理） */
    DBG.stuckFixed += fixed;
    return fixed;
  }

  /* 虚拟列表可视行：把可视范围内的 lazy 封面立即 eager，避免快速滚动时懒加载空窗 */
  var eagerTimer = 0;
  function scheduleEager(){
    if (!C.fix.enableEager || eagerTimer) return;
    eagerTimer = setTimeout(function(){ eagerTimer = 0; eagerVisible(); }, 90);
  }
  function eagerVisible(){
    try{
      var boxes = document.querySelectorAll(C.fix.eagerSel);
      var vh = window.innerHeight || 900, n = 0;
      for (var i = 0; i < boxes.length; i++){
        var box = boxes[i];
        if (!box || !box.getClientRects || !box.getClientRects().length) continue;
        var imgs = box.querySelectorAll('img[loading="lazy"]');
        for (var j = 0; j < imgs.length && n < 80; j++){
          var im = imgs[j];
          var r = im.getBoundingClientRect();
          if (r.width < 1 && r.height < 1) continue;
          if (r.bottom < -160 || r.top > vh + 160) continue;
          im.loading = 'eager';
          n++; DBG.eagerSet++;
        }
      }
    }catch(e){ logErr(e); }
  }

  /* DOM 观察：新增图片/新行 → 补 no-referrer、重置重试状态、触发可视行 eager */
  var scanTimer = 0, pendingNodes = [];
  function flushScan(){
    scanTimer = 0;
    try{
      var nodes = pendingNodes; pendingNodes = [];
      for (var i = 0; i < nodes.length; i++){ try{ scanImgs(nodes[i]); }catch(_e){} }
      scheduleEager();
    }catch(e){ logErr(e); }
    scheduleWatchdog();
  }
  function queueScan(nodes){
    for (var i = 0; i < nodes.length; i++){ if (nodes[i]) pendingNodes.push(nodes[i]); }
    if (pendingNodes.length > 200) pendingNodes = pendingNodes.slice(-200);
    if (!scanTimer) scanTimer = setTimeout(flushScan, 110);
  }
  var wdTimer = 0;
  function scheduleWatchdog(){
    if (!C.fix.enableWatchdog || wdTimer) return;
    wdTimer = setTimeout(function(){ wdTimer = 0; try{ applyWatchdog(); }catch(e){ logErr(e); } }, C.fix.watchdogMs);
  }
  function installDomObservers(){
    try{
      var mo = new MutationObserver(function(muts){
        var added = [];
        for (var i = 0; i < muts.length; i++){
          var m = muts[i];
          if (m.type === 'childList'){
            for (var j = 0; j < m.addedNodes.length; j++){ if (m.addedNodes[j] && m.addedNodes[j].nodeType === 1) added.push(m.addedNodes[j]); }
          } else if (m.type === 'attributes' && m.target && m.target.tagName === 'IMG'){
            var im = m.target;
            if (m.attributeName === 'src'){
              var now = absUrl(im.getAttribute('src') || '');
              var isPh = (im.getAttribute('data-bm21-ph') === '1') && /^data:image\/svg/i.test(now);
              if (isPh){
                im.__bm21Self = now;
                continue;
              }
              if (now && now !== im.__bm21Self){
                im.__bm21Try = 0; im.__bm21Ph = 0; im.__bm21Last = ''; im.__bm21Base = '';
                try{ im.classList.remove('bm21-img-ph', 'bm21-img-retry'); }catch(_e){}
                try{ im.removeAttribute('data-bm21-ph'); }catch(_e0){}
              }
              im.__bm21Self = '';
              hardenImg(im);
              scheduleWatchdog();
            } else if (m.attributeName === 'srcset' || m.attributeName === 'data-src'){
              hardenImg(im);
            }
          }
        }
        if (added.length) queueScan(added);
      });
      mo.observe(document.documentElement, { childList: true, subtree: true, attributes: true, attributeFilter: ['src', 'srcset', 'data-src'] });
    }catch(e){ logErr(e); }
    try{
      window.addEventListener('error', handleImgError, true);
      window.addEventListener('load', function(e){
        var t = e && e.target;
        if (t && t.tagName === 'IMG'){ handleImgLoad(e); if (isCoverImg(t)) scheduleWatchdog(); }
      }, true);
      document.addEventListener('scroll', function(e){
        var t = e && e.target;
        if (t && t !== document && t.closest && t.closest && t.closest(C.fix.eagerSel)) scheduleEager();
      }, true);
    }catch(e){ logErr(e); }
  }

  /* ======================================================================
   * 2. 动次打次（W25 重做：底鼓能量冲击单向包络 · 主渲染帧钩子驱动 · 默认关闭）
   *    - 不自开帧循环：挂接 BmLyricCore 既有渲染回调（全屏由主渲染帧 fxFrame 内同步触发，首页走内核既有节拍 tick）
   *    - 多频带谱通量：复用共享 analyser/fxBins 缓冲读取 45~135Hz 底鼓带 + 140~450Hz 打击泛音带正增量谱通量与 AGC 自适应归一
   *    - 单向包络：底鼓突增触发一次正向冲击，按毫秒 dt 指数衰减回 0；冷却 ≥180ms；无正负翻转、无 sin 横摆
   *    - 几何零干扰：外层封面盒与外延浮层的 transform/scale/translate 一律不碰；只写 plain 内层 img 微缩放与容器亮度
   * ====================================================================== */
  var LS_BEAT_KEY = 'bm_w25_beatfx';   /* 键名保持不变：用户既有开关/强度设置继续有效 */
  var BEAT_VERSION = 'w60-beat-3';
  var COOLDOWN_MS = 185;          /* 拍点最小间隔兜底（毫秒）；实际节奏以本曲估算周期为准 */
  var SPRING_K = 540;             /* 历史常量保留（外部调试脚本会读） */
  var SPRING_D = 16.5;            /* 历史常量保留 */
  var MAX_BRIGHT_DELTA = 0.14;    /* 辉光合成层 opacity 上限（不再写 filter，见 writeGlow） */
  /* ===== W60：响度区间 + 节拍对齐 参数 ===== */
  var SMP_MS = 50;                /* 音频特征采样周期：50ms 窗（20Hz），不再逐帧读 analyser */
  var LOUD_HIST = 400;            /* 响度环形缓冲：400 窗 = 20s（本曲动态范围统计窗口） */
  var PCT_MS = 500;               /* p10/p50/p95 分位刷新间隔 */
  var BPM_MIN = 70, BPM_MAX = 190;/* 拍点周期可信范围 */
  var ONSET_HIST = 16;            /* 低频能量历史：16 x 50ms = 0.8s 环形缓冲 */
  var RISE_HIST = 100;            /* W89：宽带谱通量 rise 环形缓冲 100 x 50ms = 5s（供自相关估计周期） */
  var RISE_WIN = 24;              /* W89：阈值统计窗：最近 24 个 rise = 1.2s */
  var ONSET_K = 0.7;              /* W89：rise 阈值 = median + ONSET_K*1.4826*MAD */
  var ONSET_FLOOR = 0.006;        /* W89：rise 阈值绝对下限（安静段不误触） */
  var PULSE_ATTACK_MS = 18;       /* 脉冲起音（快） */
  var PULSE_DECAY_MS = 190;       /* 脉冲衰减（缓，指数收敛回基线） */

  function defScenePref(){ return { enabled: false, strength: 0.4, userOff: false }; }
  function loadBeat(){
    var b = { syncScenes: false, mode: 'tempo', home: defScenePref(), fs: defScenePref() };
    try{
      var raw = localStorage.getItem(LS_BEAT_KEY);
      if (raw){
        var j = JSON.parse(raw);
        if (j && typeof j === 'object'){
          if (j.syncScenes === true) b.syncScenes = true;
          if (j.mode === 'audio') b.mode = 'audio'; else if (j.mode === 'tempo') b.mode = 'tempo';
          if (j.home && typeof j.home === 'object'){
            b.home.enabled = !!j.home.enabled;
            if (j.home.strength != null) b.home.strength = clamp(j.home.strength, 0, 1, 0.4);
            b.home.userOff = !!j.home.userOff;
          }
          if (j.fs && typeof j.fs === 'object'){
            b.fs.enabled = !!j.fs.enabled;
            if (j.fs.strength != null) b.fs.strength = clamp(j.fs.strength, 0, 1, 0.4);
            b.fs.userOff = !!j.fs.userOff;
          } else if (typeof j.enabled === 'boolean'){
            /* 旧版 v1 配置迁移：只迁到全屏手动参数，首页默认保持关（互不污染） */
            b.fs.enabled = !!j.enabled;
            b.fs.userOff = j.enabled ? false : !!j.userOff;
            if (j.strength != null) b.fs.strength = clamp(j.strength, 0, 1, 0.4);
          }
        }
      }
    }catch(e){}
    return b;
  }
  var B = loadBeat();
  /* W88 修复：测试/注入钩子对象 T 曾丢失声明 —— isPlaying() / readSharedBass() / _test.* 引用 T 直接抛
     ReferenceError，导致节拍引擎每帧在 try/catch 里静默失败（封面动次打次与 ringBeat 包络永远为 0，开关无效果）。
     这里的 T 只作可选取值容器：playing=null 走真实 audio 元素判断；analyserFn/energy=null 走真实 analyser。 */
  var T = { playing: null, analyserFn: null, energy: null };
  /* 共享自动挡联动倾向（自动强度档位全站共享一个；手动开关/强度默认按空间各自独立） */
  var autoBeat = { on: false, strength: 0.42, level: 1 };

  function saveBeat(){
    try{
      localStorage.setItem(LS_BEAT_KEY, JSON.stringify({
        v: 2, syncScenes: !!B.syncScenes, mode: (B.mode === 'audio' ? 'audio' : 'tempo'),
        home: { enabled: !!B.home.enabled, strength: Math.round(B.home.strength * 1000) / 1000, userOff: !!B.home.userOff },
        fs: { enabled: !!B.fs.enabled, strength: Math.round(B.fs.strength * 1000) / 1000, userOff: !!B.fs.userOff }
      }));
    }catch(e){}
  }
  function scenePrefsFor(k){ return (B.syncScenes || k !== 'home') ? B.fs : B.home; }
  function effectiveEnabledFor(k){
    var p = scenePrefsFor(k);
    if (p.enabled) return true;
    if (p.userOff) return false;
    return !!autoBeat.on;
  }
  function effStrengthFor(k){
    var p = scenePrefsFor(k);
    if (p.enabled) return clamp(p.strength, 0, 1, 0.4);
    return clamp(autoBeat.strength, 0, 1, 0.42);
  }
  function ampMultiplier(s){ return Math.round((0.6 + clamp(s, 0, 1, 0.4) * 1.4) * 1000) / 1000; }  /* 0.6x ~ 2.0x */

  var RA = {
    lastTs: 0, lastOnsetTs: -1000000, avg: 0, prevKick: 0,
    env: 0, vel: 0, impulse: 0, onsetAt: 0, pulse: 0, lastPeak: 0,
    shakeStart: -1000000, shakeAmp: 0,
    frame: 0, lastAmp: 0, lastGain: 1,
    activeVisual: false, frameCbAttached: false,
    filterBackup: [], scaleBackup: [], trBackup: [], trsBackup: [], binBuf: null, curTargetEl: null, selfScaleEl: null,
    /* W63：translate 基值缓存（抖动只能叠加在封面定位基值上，不能把基值覆盖成 0） */
    selfTrEl: null, baseTrEl: null, baseTrAt: 0, baseTx: 0, baseTy: 0,
    peakLevel: 0.006, prevBins: null, lastFluxAt: -1, frameTs: 0, smpLogicTs: 0,
    rafId: 0, rafLastAt: 0, rafFrames: 0,
    /* ===== W60 新增：响度区间 / 拍点 / 单脉冲包络 / 辉光合成层 ===== */
    tdBuf: null, loud: null, loudIdx: 0, loudN: 0, loudRel: 0,
    p10: 0, p50: 0, p95: 0, pctAt: 0, smpAtW: 0,
    lowHist: null, lowIdx: 0, lowN: 0, fluxEma: 0, fluxVar: 0, lastOnsetW: -1e9, lastLow: 0,
    wideBuf: null, wideIdx: 0, wideN: 0, riseRing: null, riseIdx: 0, riseN: 0,
    period: 0, beatAt: -1e9, bpm: 0, ghostCount: 0, idleWritten: false,
    pulseAt: 0, pulsePeak: 0,
    glowEl: null, glowOwner: null, lastGlowW: -1,
    /* ===== W91：每帧开销收敛 + 节拍来源双模式（audio / tempo） ===== */
    scAt: 0, scVal: null, lastNeedAudio: null, audioChkAt: 0,
    acfBest: 0, acfCnt: 0,
    tempoLocked: false, tempoNextSec: -1, tempoPeriod: 0, tSongKey: '', tLastCt: -1, tLastTs: 0,
    oni: null, oniIdx: 0, oniN: 0, tEstPrev: 0, tEstAgree: 0, tEstAt: 0, tempoEstR: 0
  };

  function motionPref(){
    try{
      var raw = localStorage.getItem('bm_motion_theme_v1');
      if (raw){ var j = JSON.parse(raw); if (j && j.motion) return String(j.motion); }
    }catch(e){}
    return 'auto';
  }
  function hwTierLow(){
    try{
      var raw = localStorage.getItem('bm_perf_render_hint');
      if (raw){ var j = JSON.parse(raw); if (j && j.tier === 'eco') return true; }
    }catch(e){}
    try{
      var b = document.body;
      if (b && (b.classList.contains('bm-ph-anim-off') || b.classList.contains('bm-ph-homefx-off'))) return true;
    }catch(e){}
    return false;
  }
  function motionAllowedRaw(){
    try{
      var b = document.body;
      if (b && (b.classList.contains('bm-mo-off') || b.classList.contains('bm-ph-anim-off'))) return false;
      /* 优先跟随页面统一动效总开关：on/reduced 允许（reduced 由包络幅度自然收敛），off 关闭 */
      var mt = window.__bmMotionTheme;
      if (mt && typeof mt.state === 'function'){
        var mts = mt.state() || {};
        if (mts.effective === 'off') return false;
        if (mts.effective === 'on' || mts.effective === 'reduced') return !hwTierLow();
      }
    }catch(e){}
    var mp = motionPref();
    if (mp === 'off') return false;
    if (mp !== 'on'){
      try{ if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return false; }catch(e){}
    }
    if (hwTierLow()) return false;
    return true;
  }
  function motionAllowed(){
    // 性能缓存（300ms）：原实现每次 onFrame 做 2 次 localStorage.getItem + 2 次 JSON.parse + 新建 matchMedia 对象，同步 IPC 开销大；
    // bm-mo-off / bm-ph-anim-off 类关闭仍即时生效不走缓存，保证动效总开关关闭零延迟响应
    try{
      var b = document.body;
      if (b && (b.classList.contains('bm-mo-off') || b.classList.contains('bm-ph-anim-off'))) return false;
      var nw = (window.performance && performance.now) ? performance.now() : Date.now();
      if (RA.moCacheAt && nw - RA.moCacheAt < 300) return !!RA.moCacheVal;
      var v = motionAllowedRaw();
      RA.moCacheAt = nw; RA.moCacheVal = v;
      return v;
    }catch(e){ return motionAllowedRaw(); }
  }
  function isPlaying(){
    if (T.playing !== null) return !!T.playing;
    try{
      var a = document.getElementById('audio');
      if (!a || a.paused || a.ended) return false;
      if (a.readyState !== undefined && a.readyState < 2) return false;
      return true;
    }catch(e){ return false; }
  }

  /* ======================================================================
   * W60 · 音频特征（20Hz）：短窗 RMS 响度区间 + 低频带能量拍点
   * ----------------------------------------------------------------------
   * 旧实现根因（原 94348~94430）：
   *   ① 每个 rAF 帧都读频谱（60Hz）再算「绝对 dB 正增量」门限：
   *      rawGate=(rawFlux-0.004)/0.012、noiseFloor=max(0.20, avg*0.55)；
   *      门限是绝对量，安静段的底噪被 AGC（peakLevel 2.8s 指数回落）放大后依然越线，
   *      于是越线时刻与幅度都随机 -> 用户所说「随响度不规则震颤」。
   *   ② 强度直通当帧 kick（scaleInc=env*0.088、brightDelta=env*0.16），
   *      主歌与副歌没有区分，安静段落也按绝对响度乱闪。
   * 新实现：
   *   - 只按 50ms 窗采样；RMS 取 analyser 时域数据（fftSize=1024 约 21ms），
   *     没有时域数据时才用频谱均值兜底；
   *   - 保留最近 20s 的 400 个窗值，每 500ms 求 p10/p50/p95，把当前响度映射成
   *     「本曲自身的相对位置」0~1（最安静的 10% 区间 = 0，最响的 5% 区间 = 1）；
   *   - 拍点用 40~160Hz 低频能量的正增量对 0.8s 历史均值/标准差做自适应阈值，
   *     再叠加本地极大与最小间隔判定（不再依赖绝对 dB 量级）。
   * ====================================================================== */
  function b60BandMean(bins, i0, i1){
    if (!bins || !bins.length) return 0;
    var a = Math.max(0, i0 | 0), b = Math.min(bins.length - 1, i1 | 0), s = 0, n = 0;
    for (var i = a; i <= b; i++){ s += bins[i] || 0; n++; }
    return n ? s / (n * 255) : 0;
  }
  function b60LowBand(bins, an){
    if (!bins || bins.length < 4) return 0;
    var sr = 48000;
    try{ if (an && an.context && an.context.sampleRate) sr = an.context.sampleRate; }catch(e0){}
    var n = bins.length;
    var binHz = sr / Math.max(1, n * 2);
    /* W89：按真实频率取 40~160Hz 覆盖到的全部 bin（192k/1024 时 binHz=187.5 -> bins 0..1；
       旧写法只取 bin1 单点，低频读数几乎恒定 0.8+ 无动态） */
    var k0 = Math.max(0, Math.floor(40 / binHz));
    var k1 = Math.min(n - 1, Math.max(k0, Math.round(160 / binHz)));
    return b60BandMean(bins, k0, k1);
  }
  /* W89：宽带能量均值（40Hz~3kHz，0~1）。192k/1024 时 bin 很宽（187.5Hz），拍点检测改用宽带 rise 更稳 */
  function b60WideBand(bins, an){
    if (!bins || bins.length < 4) return 0;
    var sr = 48000;
    try{ if (an && an.context && an.context.sampleRate) sr = an.context.sampleRate; }catch(e0){}
    var n = bins.length;
    var binHz = sr / Math.max(1, n * 2);
    var k0 = Math.max(0, Math.floor(40 / binHz));
    var k1 = Math.min(n - 1, Math.max(k0, Math.round(3000 / binHz)));
    return b60BandMean(bins, k0, k1);
  }
  function b60RmsTd(an){
    if (!an || typeof an.getByteTimeDomainData !== 'function') return -1;
    var n = 1024;
    try{ n = an.fftSize || 1024; }catch(e0){ n = 1024; }
    if (!RA.tdBuf || RA.tdBuf.length !== n) RA.tdBuf = new Uint8Array(n);
    try{ an.getByteTimeDomainData(RA.tdBuf); }catch(e1){ return -1; }
    var sum = 0, buf = RA.tdBuf;
    for (var i = 0; i < n; i++){ var d = (buf[i] - 128) / 128; sum += d * d; }
    return Math.sqrt(sum / Math.max(1, n));
  }
  /* W60 纯函数区开始（validate.py 原样抠出本段在 node 沙箱跑断言） */
  function b60PushLoud(rms, nowMs){
    if (!RA.loud){ RA.loud = new Float32Array(LOUD_HIST); RA.loudIdx = 0; RA.loudN = 0; }
    RA.loud[RA.loudIdx] = rms;
    RA.loudIdx = (RA.loudIdx + 1) % LOUD_HIST;
    if (RA.loudN < LOUD_HIST) RA.loudN++;
    if (!RA.pctAt || (nowMs - RA.pctAt) >= PCT_MS){ RA.pctAt = nowMs; b60Percentiles(); }
  }
  function b60Percentiles(){
    var n = RA.loudN || 0;
    if (n < 8) return;                      /* 预热不足：沿用上一次分位，开局不抖 */
    var arr = [];
    for (var i = 0; i < n; i++) arr.push(RA.loud[i]);
    arr.sort(function(a, b){ return a - b; });
    RA.p10 = arr[Math.max(0, Math.min(n - 1, Math.floor(n * 0.10)))];
    RA.p50 = arr[Math.max(0, Math.min(n - 1, Math.floor(n * 0.50)))];
    RA.p95 = arr[Math.max(0, Math.min(n - 1, Math.floor(n * 0.95)))];
  }
  /* 相对响度：0 = 本曲最安静的 10% 区间，1 = 最响的 5% 区间 */
  function b60RelLoud(rms){
    var span = RA.p95 - RA.p10;
    if (!(span > 0.0008)) span = Math.max(0.02, RA.p50 * 0.6);   /* 动态范围极小的曲子按中位量级兜底 */
    var rel = (rms - RA.p10) / span;
    if (!isFinite(rel)) rel = 0;
    return clamp(rel, 0, 1, 0);
  }
  /* 单次脉冲峰值：安静段约 0.30，副歌约 1.00（相对响度映射，不再跟绝对音量） */
  function b60PeakFor(relLoud){
    return clamp(0.30 + clamp(relLoud, 0, 1, 0) * 0.70, 0.12, 1, 0.30);
  }
  /* 拍点检测（W89 重构）：宽带（40Hz~3kHz）能量相对「近 150ms 谷底」的突增 rise，
     对最近 1.2s 的 rise 做稳健标准化（median + k*MAD）开阈值。返回 >0 即本窗命中。
     旧法（低带单点 - 0.8s 均值，对 0.8s 历史均值/标准差自适应）在 192k 下 low 只有 1 个宽 bin，
     真实歌曲几乎恒定 0.8+：实测触发率仅 1.0/s（真实拍频 ~2/s），与参考拍网格 F1 0.28；
     新法同一批真实数据离线回放 F1 0.50、触发率 2.4/s。wide 缺省时退化为 low（T.energy 测试钩子）。 */
  function b60DetectOnset(low, nowMs, wide){
    var sig = (typeof wide === 'number' && isFinite(wide)) ? wide : low;
    if (!RA.wideBuf){ RA.wideBuf = new Float32Array(4); RA.wideIdx = 0; RA.wideN = 0; }
    if (!RA.riseRing){ RA.riseRing = new Float32Array(RISE_HIST); RA.riseIdx = 0; RA.riseN = 0; }
    var wb = RA.wideBuf, i;
    wb[RA.wideIdx] = sig;
    RA.wideIdx = (RA.wideIdx + 1) % 4;
    if (RA.wideN < 4) RA.wideN++;
    var mn = sig;
    for (i = 0; i < RA.wideN; i++){ if (wb[i] < mn) mn = wb[i]; }
    var rise = sig - mn;                                  /* 相对近 200ms 谷底的上升量 */
    var rr = RA.riseRing, n = RA.riseN;
    RA.lastLow = low;
    if (n < 12 || low < 0.030){                            /* 预热 0.6s / 静音段：只记账不判拍 */
      rr[RA.riseIdx] = rise; RA.riseIdx = (RA.riseIdx + 1) % RISE_HIST;
      if (RA.riseN < RISE_HIST) RA.riseN++;
      return 0;
    }
    /* 最近 RISE_WIN(24) 个历史 rise 的 median 与 MAD（不含当前样本） */
    var m = Math.min(n, RISE_WIN), tmp = [], j;
    for (j = 0; j < m; j++) tmp.push(rr[(RA.riseIdx - 1 - j + RISE_HIST * 2) % RISE_HIST]);
    tmp.sort(function(a, b){ return a - b; });
    var med = tmp[m >> 1];
    for (j = 0; j < m; j++) tmp[j] = Math.abs(tmp[j] - med);
    tmp.sort(function(a, b){ return a - b; });
    var mad = tmp[m >> 1];
    var thr = med + ONSET_K * 1.4826 * mad + ONSET_FLOOR;
    rr[RA.riseIdx] = rise; RA.riseIdx = (RA.riseIdx + 1) % RISE_HIST;
    if (RA.riseN < RISE_HIST) RA.riseN++;
    RA.acfCnt = (RA.acfCnt || 0) + 1;
    if ((RA.acfCnt % 20) === 0) b60UpdatePeriod();         /* 每 20 个样本(1s)用自相关更新一次周期 */
    if (rise < thr) return 0;
    if ((nowMs - RA.lastOnsetW) < 170) return 0;           /* 同一拍不重复触发（固定 170ms 不应期） */
    RA.lastOnsetW = nowMs;
    return rise;
  }
  /* W89：周期估计改为 rise 序列自相关（最近 5s 的 100 个 50ms 样本，lag 0.30~0.90s = 70~200BPM）。
     比「相邻 onset 间隔 EMA」稳：漏拍/双拍不会把周期带偏，网格补拍才能贴住真实拍点。 */
  function b60AcfPeriod(){
    var n = Math.min(RA.riseN, RISE_HIST);
    if (n < 60){ RA.acfBest = 0; return 0; }
    var seg = new Float32Array(n), k, idx = (RA.riseIdx - n + RISE_HIST * 2) % RISE_HIST;
    var mean = 0;
    for (k = 0; k < n; k++){ seg[k] = RA.riseRing[(idx + k) % RISE_HIST]; mean += seg[k]; }
    mean /= n;
    var vsum = 0;
    for (k = 0; k < n; k++){ seg[k] -= mean; vsum += seg[k] * seg[k]; }
    if (vsum <= 1e-9) return 0;
    var lo = 6, hi = 18, bestLag = 0, bestV = 0, vals = [];
    for (var lag = lo; lag <= hi; lag++){
      var s = 0;
      for (k = 0; k + lag < n; k++) s += seg[k] * seg[k + lag];
      var v = s / vsum;
      vals[lag] = v;
      if (v > bestV){ bestV = v; bestLag = lag; }
    }
    RA.acfBest = bestV || 0;
    if (bestV < 0.18 || !bestLag) return 0;
    var va = vals[bestLag - 1] !== undefined ? vals[bestLag - 1] : bestV;
    var vc = vals[bestLag + 1] !== undefined ? vals[bestLag + 1] : bestV;
    var den = va - 2 * bestV + vc;
    var delta = Math.abs(den) > 1e-9 ? 0.5 * (va - vc) / den : 0;
    delta = Math.max(-0.5, Math.min(0.5, delta));
    return (bestLag + delta) * SMP_MS;                     /* W89：RA.period 统一用毫秒（与 60000/bpm 一致） */
  }
  function b60UpdatePeriod(){
    var np = b60AcfPeriod();
    if (np > 0){
      RA.period = RA.period > 0 ? RA.period * 0.5 + np * 0.5 : np;
      RA.bpm = Math.round(60000 / RA.period);
    }
    return RA.period;
  }
  /* ===== W91：节拍来源双模式 =====
     audio：实时跟低音/全频谱（W89 宽带 rise + 自相关网格补拍，每 50ms 读一次 analyser）
     tempo：先用同一套检测学 3~8s 识别本曲 BPM/相位（识别期同时按 onset 出拍，不空窗），锁定后按
            「歌曲播放时间」固定周期出拍——锁定期完全不读 analyser（零 FFT 读取），每曲只识别一次；
            换曲 / 拖动进度 / 暂停恢复跳变会自动重新识别。 */
  function tempoMode(){ return B.mode === 'audio' ? 'audio' : 'tempo'; }
  function tempoResetLearn(){
    RA.riseN = 0; RA.riseIdx = 0; RA.wideN = 0; RA.wideIdx = 0; RA.acfCnt = 0; RA.acfBest = 0; RA.lastOnsetW = -1e9;
    RA.period = 0; RA.beatAt = -1e9; RA.bpm = 0; RA.ghostCount = 0;
    RA.oniN = 0; RA.oniIdx = 0; RA.tEstPrev = 0; RA.tEstAgree = 0; RA.tEstAt = 0; RA.tempoEstR = 0;
    RA.tempoBestR = 0; RA.tempoBestP = 0; RA.tempoBestAt = 0; RA.pllAt = 0;
  }
  function tempoUnlock(){
    RA.tempoLocked = false; RA.tempoNextSec = -1; RA.ghostCount = 0;
  }
  /* W91 tempo 周期估计：用已检出的 onset 时刻间隔（IOI）中位数，并把「半拍/双拍/漏拍」折叠回 70~180BPM。
     比整段 rise 自相关更抗 3/2 附点或小节重音（实测 ACF 曾把 115BPM 曲估成 76BPM）。 */
  function tempoEstimate(){
    /* 相位相干：对候选周期 p（0.28~0.92s）求 onset 时刻（秒）的圆周相位矢量长度 R；
       节拍越准 onsets 越集中到同一相位 → R 越大。半拍/双拍通过 70~180BPM 折叠归一。
       24 个 onset 只需 ~160×24 次三角，约每 0.35s 调一次，开销可忽略。 */
    var n = Math.min(RA.oniN || 0, 24);
    if (n < 8) return 0;
    var arr = [], i, idx0 = (RA.oniIdx - n + 24 * 8) % 24;
    for (i = 0; i < n; i++) arr.push(RA.oni[(idx0 + i) % 24] / 1000);
    if (arr[n - 1] - arr[0] < 4) return 0;
    var bestP = 0, bestR = 0, p, TWO_PI = Math.PI * 2;
    for (p = 0.28; p <= 0.9201; p += 0.004){
      var cx = 0, sy = 0;
      for (i = 0; i < n; i++){
        var a = ((arr[i] % p) / p) * TWO_PI;
        cx += Math.cos(a); sy += Math.sin(a);
      }
      var R = Math.sqrt(cx * cx + sy * sy) / n;
      if (R > bestR){ bestR = R; bestP = p; }
    }
    RA.tempoEstR = bestR;
    if (bestR > (RA.tempoBestR || 0)){ RA.tempoBestR = bestR; RA.tempoBestP = bestP; RA.tempoBestAt = RA.tEstAt || 0; }
    if (!bestP || bestR < 0.36) return 0;
    /* W94：「动次打次」拍带折叠——8 分音符/半拍结构折叠回 75~140BPM 的拍带（视觉体感为准） */
    var bpm = 60 / bestP;
    while (bpm < 75) bpm *= 2;
    while (bpm > 140) bpm /= 2;
    return 60000 / bpm;
  }

  function tempoSongInfo(){
    try{
      var a = document.getElementById('audio');
      if (!a) return null;
      var ct = Number(a.currentTime);
      if (!isFinite(ct)) return null;
      return { ct: ct, key: String(a.currentSrc || a.src || '') };
    }catch(e){ return null; }
  }
  /* W89：周期改由 b60UpdatePeriod（rise 自相关）维护；保留函数名供旧调用兼容，不再用相邻间隔 EMA 覆盖周期 */
  function b60BeatOnset(nowMs){
    RA.beatAt = nowMs;
    RA.bpm = RA.period > 0 ? Math.round(60000 / RA.period) : 0;
    RA.ghostCount = 0;
    return RA.bpm;
  }
  /* 单脉冲包络：18ms 快起 + 指数缓落，全程 >=0，无符号翻转、无逐帧随机项 */
  function b60EnvAt(u, peak){
    if (!(u >= 0) || !(peak > 0)) return 0;
    if (u >= 900) return 0;
    var e = u <= PULSE_ATTACK_MS ? (u / PULSE_ATTACK_MS)
                                 : Math.exp(-(u - PULSE_ATTACK_MS) / (PULSE_DECAY_MS / 3.6));
    e *= peak;
    return e < 0.002 ? 0 : e;
  }
  /* W60 纯函数区结束 */
  function readSharedBass(nowMs){
    if (T.energy){
      /* 测试注入钩子：仍走同一套拍点检测，保证离线脚本验证的是线上同一条路径 */
      var tLow = clamp(T.energy.low != null ? T.energy.low : T.energy.bass, 0, 1, 0);
      var tOn = (T.energy.onset != null) ? (Number(T.energy.onset) || 0) : (b60DetectOnset(tLow, nowMs) > 0 ? 1 : 0);
      return {
        low: tLow,
        energy: clamp(T.energy.energy != null ? T.energy.energy : tLow, 0, 1, 0),
        loudRel: clamp(T.energy.loudRel != null ? T.energy.loudRel : tLow, 0, 1, 0),
        onset: tOn, rms: 0, fresh: true, dtMs: SMP_MS, src: 'test'
      };
    }
    var an = null, fbins = null, bins = null;
    try{
      var Bref = window.__bmLyrBridge;
      an = Bref && Bref.fxAnalyserRef;
      fbins = Bref && Bref.fxBinsRef;
    }catch(e0){}
    var low = 0, energy = 0, rms = -1, onset = 0, fresh = false, wide = 0;
    try{
      if (T.analyserFn){
        var nFn = (an && an.frequencyBinCount) || (fbins && fbins.length) || 512;
        if (!RA.binBuf || RA.binBuf.length !== nFn) RA.binBuf = new Uint8Array(nFn);
        var fnBins = T.analyserFn(RA.binBuf);
        bins = (fnBins && fnBins.length) ? fnBins : RA.binBuf;
      } else if (isPlaying() && an && typeof an.getByteFrequencyData === 'function'){
        var nAn = an.frequencyBinCount || 64;
        if (!RA.binBuf || RA.binBuf.length !== nAn) RA.binBuf = new Uint8Array(nAn);
        an.getByteFrequencyData(RA.binBuf);
        bins = RA.binBuf;
      } else if (isPlaying() && fbins && fbins.length >= 4){
        bins = fbins;
      }
      if (bins && bins.length >= 4 && isPlaying()){
        fresh = true;
        energy = b60BandMean(bins, 0, Math.min(32, bins.length - 1));
        low = b60LowBand(bins, an);
        wide = b60WideBand(bins, an);
        rms = b60RmsTd(an);
      }
    }catch(e1){}
    if (!(rms >= 0)) rms = Math.max(0, energy * 0.55);     /* 无时域数据：用频谱均值近似响度 */
    if (fresh){
      b60PushLoud(rms, nowMs);
      RA.loudRel = b60RelLoud(rms);
      onset = b60DetectOnset(low, nowMs, wide);
    }
    return { low: clamp(low, 0, 1, 0), energy: clamp(energy, 0, 1, 0), wide: clamp(wide, 0, 1, 0), loudRel: RA.loudRel, onset: onset, rms: rms, fresh: fresh, dtMs: SMP_MS, src: 'w60' };
  }

  function isVisibleEl(el){
    if (!el) return false;
    try{
      // 可见性结果按元素缓存 250ms（WeakMap 不阻碍元素回收）；每 250ms 最多一次 getClientRects+一次 getComputedStyle（一次读三个属性）
      if (!RA.visMap && typeof WeakMap !== 'undefined') RA.visMap = new WeakMap();
      var nowMs = (window.performance && performance.now) ? performance.now() : Date.now();
      if (RA.visMap){
        var ent = RA.visMap.get(el);
        if (ent && nowMs - ent.t < 250) return ent.v;
      }
      var ok = false;
      if (el.getClientRects && el.getClientRects().length){
        var cs = getComputedStyle(el);
        ok = cs.display !== 'none' && cs.visibility !== 'hidden' && parseFloat(cs.opacity || '1') > 0.05;
      }
      if (RA.visMap) RA.visMap.set(el, { t: nowMs, v: ok });
      return ok;
    }catch(e){ return false; }
  }

  /* 大屏 K 歌（#mvWin.bm24-on 整屏盖住首页）激活且未进入全屏舞台时，首页封面被遮挡不可见：
     节拍包络不应继续每帧改写被遮挡的 #coverWrap（白耗 rAF + 每帧强制样式重算/滤镜重栅格）。 */
  function ktvStageCoversHome(){
    try{
      var fst = document.getElementById('fxStage');
      if (fst && fst.classList.contains('on')) return false;
      var w = document.getElementById('mvWin');
      return !!(w && w.classList.contains('bm24-on') && !w.classList.contains('hidden') && !w.classList.contains('ktv-detached-hide'));
    }catch(e){ return false; }
  }
  /* 当前作用的场景与封面盒：全屏开着作用全屏封面，否则作用首页封面 */
  function sceneTargets(){
    var out = { key: 'home', home: false, fs: false, ktv: false, wrap: null, scaleEl: null };
    try{
      var fsStage = document.getElementById('fxStage');
      if (fsStage && fsStage.classList.contains('on')){
        var fw = document.getElementById('fxCoverWrap');
        if (fw && isVisibleEl(fw)){ out.fs = true; out.key = 'fs'; out.wrap = fw; }
      }
      if (!out.fs && ktvStageCoversHome()){
        /* Phase1：大屏 K 歌激活时，节拍包络改作用于可见的 K 歌封面（#ukCoverBox > .uk-disc），
           与全屏共用同一能量总线 readSharedBass / 同一强度档 scenePrefsFor('ktv')→fs 偏好；
           仍绝不驱动被遮挡的首页 #coverWrap。 */
        var kbox = document.getElementById('ukCoverBox');
        var kdisc = kbox ? kbox.querySelector('.uk-disc') : null;
        if (kdisc && isVisibleEl(kdisc)){ out.ktv = true; out.key = 'ktv'; out.wrap = kdisc; }
      }
      if (!out.fs && !out.ktv && !ktvStageCoversHome()){
        var cw = document.getElementById('coverWrap');
        if (isVisibleEl(cw)){ out.home = true; out.key = 'home'; out.wrap = cw; }
      }
      if (out.wrap) out.scaleEl = pickScaleEl(out.wrap);
    }catch(e){}
    return out;
  }
  /* W91：场景目标缓存 120ms——把每帧 1~2 次 sceneTargets（getElementById + isVisibleEl）降为 ~8 次/秒；
     全屏/K歌/首页切换过渡动画 ~200ms，120ms 足够跟手；resetVisual 会清缓存。 */
  function sceneTargetsCached(){
    var nw = (window.performance && performance.now) ? performance.now() : Date.now();
    if (RA.scVal && RA.scAt && (nw - RA.scAt) < 120) return RA.scVal;
    RA.scVal = sceneTargets();
    RA.scAt = nw;
    return RA.scVal;
  }

  /* 选择写独立 CSS scale 属性的元素：优先封面盒自身（独立 scale 与自转 transform 并行合成，不盖黑胶/CD 自转） */
  function pickScaleEl(wrap){
    if (!wrap) return null;
    /* W42：本模块已以 important 接管该元素时保持同一目标，避免每帧在 wrap 与内层 img 之间来回切换 */
    if (RA.selfScaleEl === wrap) return wrap;
    if (wrap.style.getPropertyPriority('scale') !== 'important') return wrap;
    try{
      var img = wrap.querySelector('img');
      if (img && img.style.getPropertyPriority('scale') !== 'important') return img;
    }catch(e){}
    return wrap;
  }

  function _pushBackup(arr, el, prop){
    for (var i = 0; i < arr.length; i++) if (arr[i].el === el){ arr[i].touched = true; return arr[i]; }
    var rec = { el: el, val: el.style.getPropertyValue(prop), pri: el.style.getPropertyPriority(prop), touched: true };
    arr.push(rec);
    return rec;
  }
  function restoreOneProp(arr, prop){
    for (var i = 0; i < arr.length; i++){
      var b = arr[i]; if (!b.el) continue;
      try{
        if (b.val) b.el.style.setProperty(prop, b.val, b.pri || '');
        else b.el.style.removeProperty(prop);
      }catch(e){}
    }
    arr.length = 0;
  }

  function restoreImgBackup(){ try{ var olds = document.querySelectorAll('.bm21-beat-img'); for (var i = 0; i < olds.length; i++){ olds[i].classList.remove('bm21-beat-img'); } }catch(e){} }

  /* W60 · 辉光合成层（替代每帧写 filter） -------------------------------------
     旧实现 setFilterBrightness 每帧写 brightness()/contrast()（还带 important）：
     filter 改值会让整块封面层重新栅格化 —— 这是「画面卡顿、跟不上节拍」的主因
     （每帧一次大图层重绘，与限帧叠加后包络上屏被推迟）。
     新实现：在封面盒内一次性追加绝对定位辉光层（pointer-events:none / will-change:opacity），
     之后每帧只写它的 opacity -> 纯合成器动画，不触发布局/重绘。
     同时彻底不写 filter，也就不会再压掉别处的 hover 滤镜/特效滤镜。 */
  var GLOW_BG = 'radial-gradient(closest-side, rgba(255,255,255,.92), rgba(255,255,255,.34) 58%, rgba(255,255,255,0) 100%)';
  function ensureGlowLayer(wrap){
    if (!wrap) return null;
    if (RA.glowEl && RA.glowOwner === wrap && RA.glowEl.parentNode === wrap) return RA.glowEl;
    var el = RA.glowEl;
    try{
      if (!el){ el = document.createElement('div'); el.className = 'bm60-beat-glow'; el.setAttribute('aria-hidden', 'true'); }
      if (el.parentNode && el.parentNode !== wrap) el.parentNode.removeChild(el);
      if (el.parentNode !== wrap) wrap.appendChild(el);
    }catch(e){ RA.glowEl = null; RA.glowOwner = null; return null; }
    var st = el.style;
    st.position = 'absolute'; st.left = '0'; st.top = '0'; st.width = '100%'; st.height = '100%';
    st.borderRadius = 'inherit'; st.pointerEvents = 'none'; st.zIndex = '1';
    st.background = GLOW_BG; st.willChange = 'opacity'; st.opacity = '0';
    st.transition = 'none'; st.contain = 'paint';
    RA.glowEl = el; RA.glowOwner = wrap; RA.lastGlowW = 0;
    return el;
  }
  function writeGlow(wrap, glow){
    var el = ensureGlowLayer(wrap);
    if (!el){ RA.lastGlowW = -1; return; }
    var v = clamp(glow, 0, MAX_BRIGHT_DELTA, 0);
    if (v < 0.004) v = 0;
    var last = RA.lastGlowW < 0 ? 0 : RA.lastGlowW;
    if (Math.abs(v - last) < 0.008) return;                 /* 量化：避免无意义写入 */
    RA.lastGlowW = v;
    el.style.setProperty('opacity', v.toFixed(3), 'important');
  }

  function resetVisual(){
    restoreImgBackup();
    restoreOneProp(RA.trsBackup, 'transition');
    restoreOneProp(RA.filterBackup, 'filter');   /* 历史 filter 写入的回滚（W60 已不再写 filter） */
    restoreOneProp(RA.scaleBackup, 'scale');
    restoreOneProp(RA.trBackup, 'translate');
    try{ document.documentElement.classList.remove('bm21-beat-on'); }catch(e){}
    if (RA.glowEl){ try{ RA.glowEl.style.setProperty('opacity', '0', 'important'); }catch(e){} }
    RA.lastGlowW = 0;
    RA.activeVisual = false;
    RA.curTargetEl = null;
    RA.selfScaleEl = null;
    RA.selfTrEl = null; RA.baseTrEl = null; RA.baseTrAt = 0; RA.baseTx = 0; RA.baseTy = 0;
    RA.baseScaleEl = null; RA.baseScaleAt = 0; RA.baseScaleVal = 0;
    RA.env = 0; RA.pulse = 0; RA.pulseAt = 0; RA.pulsePeak = 0; RA.idleWritten = false;
    // 重置/关闭时清空缓存，确保下次启用、手动切 class（m-plain/m-vinyl/m-cd）或测试 step 立即读取最新可见性与动效开关
    RA.visMap = null; RA.moCacheAt = 0; RA.smpAt = 0;
    RA.scAt = 0; RA.scVal = null;
  }

  /* 生成只让 scale / translate / filter 零时长即时跟随包络、同时保留封面 opacity / transform / border-radius 等位移显隐过渡的 transition 串。
     原实现直接写 transition: none !important，把 #coverWrap/#fxCoverWrap 上样式表里的 transform/opacity 过渡全部掐掉，
     导致播放中自动排版/拖动/切样式时封面位置、透明度、圆角「瞬移」或抽搐；这里只把包络驱动的属性设为 0s，且每次激活只写一次。 */
  function _beatTransitionFor(el){
    var keep = [];
    try{
      var cs = getComputedStyle(el);
      var props = String(cs.transitionProperty || '').split(',');
      var durs = String(cs.transitionDuration || '0s').split(',');
      var ems = String(cs.transitionTimingFunction || 'ease').split(',');
      var dels = String(cs.transitionDelay || '0s').split(',');
      for (var i = 0; i < props.length; i++){
        var p = props[i].trim();
        if (!p || p === 'none' || p === 'scale' || p === 'translate' || p === 'filter' || p === 'all') continue;
        var d = (durs[i] || durs[0] || '0s').trim(), tm = (ems[i] || ems[0] || 'ease').trim(), dl = (dels[i] || dels[0] || '0s').trim();
        keep.push(p + ' ' + d + ' ' + tm + ' ' + dl);
      }
    }catch(e){}
    var joined = keep.join(' ');
    if (joined.indexOf('opacity') < 0) keep.unshift('opacity .3s ease 0s');
    if (joined.indexOf('transform') < 0) keep.push('transform .2s ease 0s');
    if (joined.indexOf('border-radius') < 0) keep.push('border-radius .3s ease 0s');
    keep.push('scale 0s linear 0s', 'translate 0s linear 0s', 'filter 0s linear 0s');
    return keep.join(', ');
  }

  /* 唯一写入点：scale（合成器属性）+ translate（合成器属性）+ 辉光层 opacity。
     不再每帧写 filter / box-shadow / transition；所有幅度都来自同一个包络 RA.env，
     避免与 A4 抖动、hover 缩放等其它写入者各自直写、互相打架。 */
  function writeEnvelopeVisual(scaleInc, dx, dy, glow, scOpt){
    var sc = scOpt || sceneTargetsCached();
    if (!sc.wrap){ resetVisual(); return; }
    var el = sc.scaleEl || sc.wrap;
    /* 切换目标元素时先清理旧元素残留 */
    if (RA.curTargetEl && RA.curTargetEl !== el){
      restoreOneProp(RA.trsBackup, 'transition');
      restoreOneProp(RA.scaleBackup, 'scale');
      restoreOneProp(RA.trBackup, 'translate');
      RA.lastGlowW = -1;
      RA.selfTrEl = null; RA.baseTrEl = null; RA.baseTrAt = 0; RA.baseTx = 0; RA.baseTy = 0;
    }
    RA.curTargetEl = el;
    _pushBackup(RA.trsBackup, el, 'transition');
    if (el.style.getPropertyPriority('transition') !== 'important'){
      el.style.setProperty('transition', _beatTransitionFor(el), 'important');   /* 每次激活只写一次 */
    }
    _pushBackup(RA.scaleBackup, el, 'scale');
    _pushBackup(RA.trBackup, el, 'translate');
    /* 基础 scale：缓存 700ms。旧实现 250ms 且每帧 removeProperty + getComputedStyle（强制同步样式重算），
       改为只在包络激活期间低频刷新，静止时完全不读样式。 */
    var nowS = (window.performance && performance.now) ? performance.now() : Date.now();
    var baseScale = 1;
    if (RA.baseScaleEl === el && RA.baseScaleVal > 0 && (nowS - (RA.baseScaleAt || 0)) < 700){
      baseScale = RA.baseScaleVal;
    } else {
      var hadOwnScale = (RA.selfScaleEl === el && el.style.getPropertyPriority('scale') === 'important');
      if (hadOwnScale) el.style.removeProperty('scale');
      try{
        var pfScale = parseFloat(String(getComputedStyle(el).scale || ''));
        if (isFinite(pfScale) && pfScale > 0) baseScale = pfScale;
      }catch(e){}
      RA.baseScaleEl = el; RA.baseScaleAt = nowS; RA.baseScaleVal = baseScale;
    }
    var sv = (baseScale * (1 + scaleInc)).toFixed(4);
    if (el.style.getPropertyValue('scale') !== sv || el.style.getPropertyPriority('scale') !== 'important'){
      el.style.setProperty('scale', sv, 'important');
    }
    RA.selfScaleEl = el;
    /* W63：全屏 #fxCoverWrap 的 translate 可能是 W15-E 封面方案的定位基值（--w15-cv-tx/ty），
       拍点抖动只能叠加在基值上；旧写法直接写 dx dy 会把基值覆盖成 0，一有节拍封面就跳回默认位。 */
    var btx = 0, bty = 0;
    if (RA.baseTrEl === el && (nowS - (RA.baseTrAt || 0)) < 700){
      btx = RA.baseTx || 0; bty = RA.baseTy || 0;
    } else {
      var hadOwnTr = (RA.selfTrEl === el && el.style.getPropertyPriority('translate') === 'important');
      if (hadOwnTr) el.style.removeProperty('translate');
      try{
        var csTr = String(getComputedStyle(el).translate || 'none').trim();
        if (csTr && csTr !== 'none'){
          var tp = csTr.split(/\s+/);
          var tx0 = parseFloat(tp[0]), ty0 = tp.length > 1 ? parseFloat(tp[1]) : 0;
          if (isFinite(tx0)) btx = tx0;
          if (isFinite(ty0)) bty = ty0;
        }
      }catch(e){}
      RA.baseTrEl = el; RA.baseTrAt = nowS; RA.baseTx = btx; RA.baseTy = bty;
    }
    if (Math.abs(dx) > 0.05 || Math.abs(dy) > 0.05){
      var tv = (btx + dx).toFixed(2) + 'px ' + (bty + dy).toFixed(2) + 'px';
      if (el.style.getPropertyValue('translate') !== tv || el.style.getPropertyPriority('translate') !== 'important'){
        el.style.setProperty('translate', tv, 'important');
      }
      RA.selfTrEl = el;
    } else {
      var ob = '';
      for (var i = 0; i < RA.trBackup.length; i++) if (RA.trBackup[i].el === el) ob = RA.trBackup[i].val;
      if (el.style.getPropertyValue('translate') !== ob || (ob && el.style.getPropertyPriority('translate') !== 'important')){
        if (ob) el.style.setProperty('translate', ob); else el.style.removeProperty('translate');
      }
      RA.selfTrEl = null;
    }
    writeGlow(sc.wrap, glow);
    if (!RA.activeVisual){
      document.documentElement.classList.add('bm21-beat-on');
      RA.activeVisual = true;
    }
  }

  function startPulse(ts, peak){
    RA.pulseAt = ts;
    RA.pulsePeak = Math.max(clamp(peak, 0.12, 1, 0.3), RA.env * 0.9);   /* 叠加时不塌陷 */
    RA.lastPeak = RA.pulsePeak;
    RA.lastOnsetTs = ts;
    RA.idleWritten = false;
    DBG.onsets++;
  }

  function onFrame(ts, frameData){
    ts = (typeof ts === 'number' && isFinite(ts)) ? ts : (window.performance && performance.now ? performance.now() : Date.now());
    if (RA.lastTs && ts - RA.lastTs < 8) return;
    RA.lastTs = ts;
    RA.frame++; DBG.frames++;

    var sc0 = sceneTargetsCached();
    var sk = sc0.key || 'home';
    var decOn = effectiveEnabledFor(sk);
    var mode = tempoMode();
    var song = (mode === 'tempo') ? tempoSongInfo() : null;
    /* W91 tempo：换曲 / 拖动进度 / 暂停恢复跳变 → 重新识别本曲 BPM 与相位 */
    if (song){
      if (RA.tSongKey && song.key && song.key !== RA.tSongKey){ tempoResetLearn(); tempoUnlock(); }
      if (song.key) RA.tSongKey = song.key;
      if (RA.tLastTs > 0){
        var dtsT = ts - RA.tLastTs, dctT = song.ct - RA.tLastCt;
        if (dtsT > 0 && dtsT < 2500 && Math.abs(dctT - dtsT / 1000) > 0.35){ tempoResetLearn(); tempoUnlock(); }
      }
      RA.tLastCt = song.ct; RA.tLastTs = ts;
      if (RA.tempoLocked && RA.tempoNextSec > 0 && ((song.ct - RA.tempoNextSec) > 1.5 || (song.ct - RA.tempoNextSec) < -3.5)){ tempoResetLearn(); tempoUnlock(); }
    }
    var tempoLocked = (mode === 'tempo' && RA.tempoLocked && !!song);
    try{
      /* 需要共享分析器时才置位：tempo 锁定后不再读 analyser（省掉每 50ms 一次频谱读取） */
      var _need = (decOn && !document.hidden);   /* W94：锁定后仍需 100ms 级 PLL 校准读取 */
      if (RA.lastNeedAudio !== _need){ RA.lastNeedAudio = _need; window.__bmBeatNeedAudio = !!_need; }
      if (_need){
        var _lb = window.__bmLyrBridge;
        if (!(_lb && _lb.fxAnalyserRef) || (ts - (RA.audioChkAt || 0)) > 1000){
          RA.audioChkAt = ts;
          if (_lb && typeof _lb.ensureFxAudioExt === 'function') _lb.ensureFxAudioExt();
        }
      }
    }catch(eK){}
    var mo = motionAllowed();
    var playing = isPlaying();
    var hidden = false;
    try{ hidden = !!document.hidden; }catch(e){}

    if (!decOn || !mo || !playing || hidden){
      DBG.reason = !decOn ? 'off' : (!mo ? 'motion-off' : (!playing ? 'paused' : 'hidden'));
      /* tempo 模式暂停/隐藏时保留已识别的 BPM 与相位锚点（同一首歌恢复后接着打拍）；关开关或非 tempo 照旧清零 */
      if (!(mode === 'tempo' && RA.tempoLocked && decOn && playing)){ RA.period = 0; RA.bpm = 0; RA.beatAt = -1e9; RA.ghostCount = 0; }
      RA.pulseAt = 0; RA.pulsePeak = 0; RA.env = 0; RA.pulse = 0;
      DBG.pulse = 0; DBG.env = 0;
      if (RA.activeVisual) resetVisual();
      return;
    }

    RA.frameTs = ts;
    /* ---- 1) 采样 / 出拍 ---- */
    var smp = null;
    if (tempoLocked){
      /* tempo 锁定：按歌曲播放时间固定周期出拍，不读 analyser */
      var stepT = (RA.tempoPeriod > 0 ? RA.tempoPeriod : RA.period) / 1000;
      if (!(stepT > 0.09)) stepT = 0.5;
      if (RA.tempoNextSec <= 0) RA.tempoNextSec = song.ct + stepT;
      var peakT = b60PeakFor(clamp(RA.loudRel || 0.55, 0.30, 1));
      var guardT = 0;
      while (song.ct >= RA.tempoNextSec && guardT < 2){
        RA.beatAt = ts;
        startPulse(ts, peakT);
        RA.tempoNextSec += stepT;
        guardT++;
      }
      if (RA.tempoNextSec < song.ct - stepT * 2) RA.tempoNextSec = song.ct + stepT;
      /* W94 PLL：锁定后每 100ms 读一次频谱只跑 onset 检测（不触发视觉脉冲），用真实 onset
         对 song 轴网格做相位/周期微调（相位 0.25、周期 0.03，限 ±0.3 拍），防 5% 级初估误差长期漂移 */
      if (!RA.pllAt || (ts - RA.pllAt) >= 100){
        RA.pllAt = ts;
        try{
          var sP = readSharedBass(ts);
          if (sP && sP.onset > 0 && stepT > 0){
            var latS = 0;
            try{ latS = beatLatencyMs() / 1000; }catch(eL){}
            var onCt = song.ct - latS;
            var eP = (onCt - RA.tempoNextSec) % stepT;
            if (eP > stepT / 2) eP -= stepT;
            if (eP < -stepT / 2) eP += stepT;
            if (Math.abs(eP) <= stepT * 0.3){
              RA.tempoNextSec += eP * 0.25;
              RA.tempoPeriod = Math.min(900, Math.max(300, RA.tempoPeriod * (1 + (eP / stepT) * 0.03)));
              RA.period = RA.tempoPeriod;
            }
          }
        }catch(ePLL){}
      }
    } else if (frameData && (typeof frameData.low === 'number' || typeof frameData.bass === 'number')){
      var fLow = clamp(frameData.low != null ? frameData.low : frameData.bass, 0, 1, 0);
      smp = {
        low: fLow,
        energy: clamp(frameData.energy != null ? frameData.energy : fLow, 0, 1, 0),
        loudRel: clamp(frameData.loudRel != null ? frameData.loudRel : fLow, 0, 1, 0),
        onset: (frameData.onset != null) ? (Number(frameData.onset) || 0) : (b60DetectOnset(fLow, ts) > 0 ? 1 : 0),
        fresh: frameData.fresh !== false,
        dtMs: SMP_MS
      };
      RA.smpAtW = ts;
    } else if (!RA.smpAtW || (ts - RA.smpAtW) >= SMP_MS){
      RA.smpAtW = ts;
      smp = readSharedBass(ts);
    }
    var relLoud = smp ? clamp(smp.loudRel, 0, 1, 0) : RA.loudRel;
    if (smp && smp.fresh !== false) RA.loudRel = relLoud;

    var curStrength = effStrengthFor(sk);
    var gain = ampMultiplier(curStrength);
    RA.lastGain = gain;

    /* ---- 2) 拍点（audio 模式 / tempo 识别期）：命中即脉冲；漏检按自相关周期网格补拍 ---- */
    if (!tempoLocked){
      var tooQuiet = relLoud < 0.12;          /* 本曲最安静的一档：只有极弱包络，不乱抖 */
      if (smp && smp.onset > 0 && !tooQuiet){
        /* 同相位吸附：离已学周期网格 <0.35 拍则对齐网格，否则以本拍为新相位 */
        if (RA.period > 0 && RA.beatAt > -1e8){
          var kk = Math.round((ts - RA.beatAt) / RA.period);
          var adj = RA.beatAt + kk * RA.period;
          RA.beatAt = (Math.abs(ts - adj) > RA.period * 0.35) ? ts : adj;
        } else {
          RA.beatAt = ts;
        }
        RA.ghostCount = 0;
        RA.bpm = RA.period > 0 ? Math.round(60000 / RA.period) : 0;
        if (!RA.oni) RA.oni = new Float32Array(24);
        RA.oni[RA.oniIdx % 24] = ts; RA.oniIdx = (RA.oniIdx + 1) % 24; if (RA.oniN < 24) RA.oniN++;
        startPulse(ts, b60PeakFor(relLoud));
      } else if (RA.period > 0 && RA.beatAt > -1e8 && !tooQuiet){
        if (ts >= RA.beatAt + RA.period * 0.92){
          if (RA.ghostCount < 2 && ts <= RA.beatAt + RA.period * 1.6){
            RA.ghostCount++;
            RA.beatAt = RA.beatAt + RA.period;              /* 网格相位推进，不跟漏检的 ts 漂 */
            startPulse(RA.beatAt, b60PeakFor(relLoud) * 0.45);
          } else {
            RA.period = 0; RA.bpm = 0;                     /* 连续丢拍：停下重新学习 */
          }
        }
      } else if (RA.period === 0 && (ts - RA.beatAt) > 2500){
        RA.beatAt = -1e9;
      }
      /* tempo 模式：相位相干估计（每 0.35s 一次）连续 2 次一致（±6%）即锁定固定节拍；相位锚定到最近一次 onset */
      if (mode === 'tempo' && !RA.tempoLocked && song && RA.beatAt > -1e8 && (!RA.tEstAt || (ts - RA.tEstAt) >= 350)){
        RA.tEstAt = ts;
        var estP = tempoEstimate();
        if (estP > 0){
          if (RA.tEstPrev > 0 && Math.abs(estP - RA.tEstPrev) <= RA.tEstPrev * 0.06) RA.tEstAgree++; else RA.tEstAgree = 0;
          RA.tEstPrev = estP;
          if (RA.tEstAgree >= 1){
            RA.tempoLocked = true; RA.tempoPeriod = estP; RA.period = estP; RA.bpm = Math.round(60000 / estP);
            RA.ghostCount = 0;
            var aheadT = (ts - RA.beatAt) / 1000;
            if (!(aheadT >= 0) || aheadT > 2 * estP / 1000) aheadT = 0;
            RA.tempoNextSec = song.ct - aheadT + estP / 1000;
          }
        } else { RA.tEstAgree = 0; RA.tEstPrev = 0; }
        /* W94 兜底：学习 20s 仍未锁（节拍不规整的歌），用历史最优相位相干候选强制锁定——
           固定节拍哪怕不完美也好过永远按实时频谱乱动；锁后 PLL 会继续微调。 */
        if (!RA.tempoLocked && (RA.tempoBestAt || 0) > 0 && (ts - RA.tempoBestAt) >= 20000 && (RA.tempoBestR || 0) >= 0.30){
          var fbP = RA.tempoBestP;
          var bpmF = 60 / fbP;
          while (bpmF < 75) bpmF *= 2;
          while (bpmF > 140) bpmF /= 2;
          fbP = 60000 / bpmF;
          RA.tempoLocked = true; RA.tempoPeriod = fbP; RA.period = fbP; RA.bpm = Math.round(60000 / fbP);
          RA.ghostCount = 0;
          var aheadF = (ts - RA.beatAt) / 1000;
          if (!(aheadF >= 0) || aheadF > 2 * fbP / 1000) aheadF = 0;
          RA.tempoNextSec = song.ct - aheadF + fbP / 1000;
        }
      }
    }

    /* ---- 3) 固定包络：快起 + 缓落，收敛回基线；无符号翻转、无逐帧随机 ---- */
    RA.env = b60EnvAt(ts - RA.pulseAt, RA.pulsePeak);
    RA.pulse = RA.env;
    if (smp){ DBG.bass = smp.low; DBG.energy = smp.energy; }
    DBG.lastPulse = RA.env; DBG.env = RA.env; DBG.lastGain = gain;
    DBG.loud = relLoud; DBG.bpm = RA.bpm;

    if (RA.env <= 0.0005){
      /* 拍点之间写回基线一次后保持静止。旧实现在这里 resetVisual：
         每拍都摘/挂 .bm21-beat-on 并还原 transition = 每拍两次强制样式重算。 */
      if (RA.activeVisual && !RA.idleWritten){
        writeEnvelopeVisual(0, 0, 0, 0, sc0);
        RA.idleWritten = true;
      }
      DBG.reason = (scenePrefsFor(sk).enabled ? 'manual-on' : 'auto-link') + '@' + sk;
      return;
    }
    /* W88：恢复「动次打次」封面拍点写入（W46 曾把唯一写入行注释 → 开关无论开关都无效果）。
       只写合成器属性：scale（拍点胀缩）+ translate（拍桌震颤）+ 独立辉光层 opacity；
       不写 filter / box-shadow、不新增 rAF / 定时器 / 守护。plain / vinyl / cd 三形态统一生效：
       scale / translate 是独立 CSS 属性，与 vinylspin 的 transform:rotate 并行合成，不会盖掉唱片/CD 自转。 */
    var scaleCap = 0.10 + 0.06 * gain;   /* W94：封顶随强度增益扩展，0.6x→0.136 / 1.16x→0.17 / 2.0x→0.22 */
    var scaleInc = Math.min(scaleCap, RA.env * 0.105 * gain);
    var glow = Math.min(MAX_BRIGHT_DELTA * (0.6 + 0.4 * gain), RA.env * 0.16 * gain);   /* W94：辉光上限随增益扩展 */
    /* 舞动：与拍点同相的平滑横摆（一拍走完一个 sin 周期），不是随机抖动 */
    var sway = 0;
    if (RA.period > 0){
      var ph = ((ts - RA.beatAt) / RA.period) * Math.PI * 2;
      sway = Math.sin(ph) * 0.9 * RA.env * Math.min(1.6, gain);
    }
    /* W88 拍桌震颤：拍点起算 300ms 内的高频衰减抖动（手敲桌面感，23~25Hz 衰减），纯 translate 合成属性。
       幅度 = RA.env × min(1.6, gain) × 时间衰减，相位从本拍脉冲起点 RA.pulseAt 起算，无随机项、无独立节拍器。 */
    var jx = sway, jy = 0;
    var ju = ts - RA.pulseAt;
    if (ju >= 0 && ju < 300 && RA.env > 0.0005){
      var jsh = RA.env * Math.min(1.6, gain) * (1 - ju / 300);
      var jw = ju * 0.16;
      jx += Math.sin(jw) * 3.4 * jsh;
      jy += -Math.cos(jw) * 2.0 * jsh;
    }
    writeEnvelopeVisual(scaleInc, jx, jy, glow, sc0);
    RA.idleWritten = false;
    DBG.reason = (scenePrefsFor(sk).enabled ? 'manual-on' : 'auto-link') + '@' + sk;
  }

  function autoDecision(){
    var sc = sceneTargets(), k = sc.key || 'home';
    var on = effectiveEnabledFor(k), mo = motionAllowed(), pl = isPlaying();
    var p = scenePrefsFor(k);
    return {
      userMode: p.enabled ? 'on' : (p.userOff ? 'off' : 'auto'), scene: k,
      mode: on ? (mo && pl ? 'on' : 'idle') : 'off', enabled: on, playing: pl, motion: mo,
      strength: effStrengthFor(k), amp: ampMultiplier(effStrengthFor(k)),
      autoOn: !!autoBeat.on, autoLevel: autoBeat.level, userOff: !!p.userOff,
      reason: !on ? (p.userOff ? 'user-off-scene' : 'default-off') : (!mo ? 'motion-off' : (!pl ? 'idle' : (p.enabled ? 'manual-on' : 'auto-link')))
    };
  }

  /* W43-A5 批次1：音频输出延迟 L（毫秒）—— analyser 采到的是「即将出声」的数据，视觉应晚 L 上屏；
     LS 开关 bm_w42_latency_on='0' 时 __bmAudioLatency() 返回 0，等价原逻辑 */
  function beatLatencyMs(){
    try{
      var L = (typeof window.__bmAudioLatency === 'function') ? (Number(window.__bmAudioLatency()) || 0) : 0;
      return (isFinite(L) && L > 0) ? L * 1000 : 0;
    }catch(e){ return 0; }
  }
  /* W43-A5 批次2：封面节拍引擎 20Hz→rAF（仅 effectiveEnabledFor() 且 isPlaying() 时自建 rAF 循环）；
     registerRenderer('bmCoverFxW21Beat', beatRenderer) 保留为兜底与旧路径；LS 开关 bm_w42_beat_raf='0' 时回旧路径 */
  function beatRafSwitchOn(){
    try{
      var raw = localStorage.getItem('bm_w42_beat_raf');
      if (raw == null) return true;
      var s = String(raw).trim();
      if (!s) return true;
      return !(s === '0' || s === 'false' || s === 'off' || s === '"0"');
    }catch(e){ return true; }
  }
  function beatRafNow(){ return (window.performance && performance.now) ? performance.now() : Date.now(); }
  function beatRafShouldRun(){
    try{
      if (!beatRafSwitchOn()) return false;
      if (!isPlaying()) return false;
      /* Phase1：K 歌盖住首页时不再一律停摆——sceneTargets 返回 'ktv'（可见的 #ukCoverBox > .uk-disc）时
         按其节拍开关（scenePrefsFor('ktv')→fs）决定 rAF；被遮挡的首页封面仍绝不进入目标，
         目标不可见或开关关闭时返回 false，由内核 50ms 兜底衰减还原。 */
      var sc = sceneTargetsCached();
      if (!sc.wrap) return false;
      return !!effectiveEnabledFor(sc.key || 'home');
    }catch(e){ return false; }
  }
  function beatRafSchedule(){
    if (RA.rafId) return;
    if (window.__bmAnim && window.__bmAnim.register){
      RA.rafId = 1;
      /* W91：复用 __bmAnim 的唯一主 rAF（不新建 rAF / 定时器）；hz:60 把引擎帧率封顶 60fps（120Hz 屏隔帧跑），
         不挂 when（tick 自判后返回 false 自动停表，省掉每帧一次重复的 shouldRun 求值） */
      window.__bmAnim.register('w21Beat', beatRafTick, { priority: 70, hz: 60 });
      return;
    }
    if (typeof window.requestAnimationFrame !== 'function') return;
    try{ RA.rafId = window.requestAnimationFrame(beatRafTick); }catch(e){ RA.rafId = 0; }
  }
  function beatRafTick(){
    RA.rafId = 0;
    if (!beatRafShouldRun()){
      /* 关闭/暂停/关开关：立即停表，由内核回调（beatRenderer）兜底衰减与还原 */
      RA.rafLastAt = 0;
      return false;
    }
    var now = beatRafNow();
    RA.rafLastAt = now;
    RA.rafFrames = (RA.rafFrames || 0) + 1;
    try{ onFrame(now + beatLatencyMs(), null); }catch(e){ logErr(e); }
    if (window.__bmAnim && window.__bmAnim.isRegistered && window.__bmAnim.isRegistered('w21Beat')){ RA.rafId = 1; return true; }
    if (beatRafShouldRun()){ beatRafSchedule(); return true; }
    return false;
  }
  /* W89 修复：attachFrameDriver 里 registerRenderer('bmCoverFxW21Beat', beatRenderer) 引用了本文件从未定义的
     beatRenderer → ReferenceError 被 try/catch 吞掉，主渲染帧兜底从未挂上；同时 beatRafSchedule() 全文件没有调用点，
     导致真实播放里引擎 frames 恒为 0（面板开了动次打次也没反应）。这里补上 beatRenderer：先唤醒 __bmAnim rAF 路径，
     未唤醒成功时以 ≥40ms 节流走 onFrame 兜底（与 onFrame 内部 SMP_MS=50ms 采样同频，不新增定时器/rAF）。
     W91：__bmAnim 的 w21Beat 已注册时直接让位（避免主帧每帧再做一次 shouldRun / 双驱动检查）。 */
  function beatRenderer(){
    try{
      var A = window.__bmAnim;
      if (A && typeof A.isRegistered === 'function' && A.isRegistered('w21Beat')) return;
      beatRafSchedule();
      if (!beatRafShouldRun()) return;
      var now = beatRafNow();
      if (RA.fbLastAt && (now - RA.fbLastAt) < 40) return;
      RA.fbLastAt = now;
      onFrame(now + beatLatencyMs(), null);
    }catch(e){ logErr(e); }
  }
  function attachFrameDriver(){
    if (RA.frameCbAttached) return true;
    try{
      var core = window.BmLyricCore;
      if (core && typeof core.registerRenderer === 'function'){
        core.registerRenderer('bmCoverFxW21Beat', beatRenderer);   /* 保留：rAF 开启时自动让位，rAF 停摆/关闭时走本 50ms 兜底 */
        RA.frameCbAttached = true;
        return true;
      }
    }catch(e){ logErr(e); }
    return false;
  }
  function cleanupLegacyOverlayState(){
    try{ document.documentElement.classList.remove('bm21-shake-on', 'bm21-ringpulse'); }catch(e){}
  }

  /* ======================================================================
   * 3. 对外 API（兼容旧 set/get/setAuto，新增 scene 作用域与参数共享接口）
   * ====================================================================== */
  function round4(v){ v = Number(v); return isFinite(v) ? Math.round(v * 10000) / 10000 : 0; }
  function readVars(){
    var st = document.documentElement.style, o = {};
    ['--bm21-s', '--bm21-r', '--bm21-x', '--bm21-y', '--bm21-rs', '--bm21-ox', '--bm21-oy'].forEach(function(k){ o[k] = st.getPropertyValue(k); });
    return o;
  }
  function state(){
    var dec = autoDecision(), sc = sceneTargets();
    return {
      version: BEAT_VERSION, enabled: dec.enabled, manualEnabled: !!scenePrefsFor(dec.scene).enabled, autoOn: !!autoBeat.on,
      userOff: !!scenePrefsFor(dec.scene).userOff, mode: dec.userMode, effective: dec.mode, reason: dec.reason,
      motion: dec.motion, playing: dec.playing, strength: Math.round(dec.strength * 1000) / 1000, amp: dec.amp,
      gain: round4(RA.lastGain), pulse: round4(RA.pulse), env: round4(RA.env), bass: round4(DBG.bass),
      loud: round4(RA.loudRel), bpm: RA.bpm, period: Math.round(RA.period || 0), engine: 'w60',
      loudPct: { p10: round4(RA.p10), p50: round4(RA.p50), p95: round4(RA.p95) },
      cooldownMs: COOLDOWN_MS, running: !!(RA.frameCbAttached && dec.enabled && dec.playing && dec.motion),
      frames: DBG.frames, onsets: DBG.onsets, shakeOn: RA.activeVisual, ringPulse: false,
      driver: (RA.rafId || (RA.rafLastAt && beatRafNow() - RA.rafLastAt < 40)) ? 'rAF-self' : (RA.frameCbAttached ? 'bmLyricCore-mainframe' : 'external-onFrame'),
      scene: { key: sc.key, home: sc.home, fs: sc.fs, wrap: sc.wrap ? (sc.wrap.id || 'wrap') : '' },
      syncScenes: B.syncScenes, homePref: B.home, fsPref: B.fs, beatMode: tempoMode(), tempoLocked: !!RA.tempoLocked, tempoBpm: (RA.tempoLocked && RA.tempoPeriod > 0) ? Math.round(60000 / RA.tempoPeriod) : 0, tempoEstR: round4(RA.tempoEstR || 0), acfBest: round4(RA.acfBest),
      vars: readVars(), fix: { ok: true }
    };
  }
  function emitBeatChange(){
    try{
      window.dispatchEvent(new CustomEvent('bm21-coverfx-change', { detail: { state: state() } }));
      window.dispatchEvent(new CustomEvent('bm25-beatfx-change', { detail: { state: state() } }));
    }catch(e){}
  }

  function setPublic(patch){
    if (!patch || typeof patch !== 'object') return getPublic();
    var isAuto = !!patch._auto || !!patch.autoManaged;
    if (isAuto){ setAutoInternal(patch); return getPublic(); }
    if ('syncScenes' in patch) B.syncScenes = !!patch.syncScenes;
    if ('mode' in patch || 'beatMode' in patch){
      var mm = ('mode' in patch) ? patch.mode : patch.beatMode;
      var nm = (mm === 'audio') ? 'audio' : 'tempo';
      if (nm !== (B.mode === 'audio' ? 'audio' : 'tempo')){ B.mode = nm; tempoResetLearn(); tempoUnlock(); RA.lastNeedAudio = null; }
    }
    var sk = patch.scene === 'home' ? 'home' : (patch.scene === 'fs' ? 'fs' : (B.syncScenes ? 'fs' : null));
    var targets = B.syncScenes ? ['home', 'fs'] : (sk ? [sk] : ['fs']);   /* 共享模式两边同步写相同值；独立模式只写指定空间（未指定 scene 旧调用写 fs） */
    for (var i = 0; i < targets.length; i++){
      var p = B[targets[i]];
      if ('enabled' in patch){
        p.enabled = !!patch.enabled;
        p.userOff = !patch.enabled;
      }
      if ('strength' in patch) p.strength = clamp(patch.strength, 0, 1, 0.4);
      else if ('amp' in patch) p.strength = clamp((Number(patch.amp) - 0.6) / 1.4, 0, 1, 0.4);
      if (patch.shake && typeof patch.shake === 'object'){
        if (patch.shake.mode === 'off'){ p.enabled = false; p.userOff = true; }
        else if (patch.shake.mode === 'on'){ p.enabled = true; p.userOff = false; }
      }
    }
    if (patch.fix && typeof patch.fix === 'object'){
      try{ merge(C, { fix: patch.fix }); sanitize(C); saveCfg(); }catch(e){}
    }
    saveBeat();
    var curK = sceneTargets().key || 'fs';
    if (!effectiveEnabledFor(curK)){ RA.env = 0; RA.vel = 0; resetVisual(); }
    try{ beatRafSchedule(); }catch(e){}   /* W89：开启/调强度后立刻唤醒 rAF 驱动（when 门控，未播放时不耗帧） */
    emitBeatChange();
    return getPublic();
  }

  function setAutoInternal(opts){
    opts = opts || {};
    if ('enabled' in opts) autoBeat.on = !!opts.enabled;
    if ('strength' in opts) autoBeat.strength = clamp(opts.strength, 0, 1, 0.42);
    if ('level' in opts) autoBeat.level = Number(opts.level) || 1;
    /* 平滑交给下一帧弹簧自然衰减，不硬切 */
  }
  function setAuto(opts){ setAutoInternal(opts); return getPublic(); }

  function getPublic(){
    var sk = sceneTargets().key || 'home';
    var p = scenePrefsFor(sk);
    var effS = effStrengthFor(sk);
    return {
      enabled: effectiveEnabledFor(sk), manualEnabled: !!p.enabled, strength: Math.round(effS * 1000) / 1000, amp: ampMultiplier(effS),
      userOff: !!p.userOff, autoOn: !!autoBeat.on, scene: sk,
      mode: p.enabled ? 'on' : (p.userOff ? 'off' : 'auto'), beatMode: tempoMode(), tempoLocked: !!RA.tempoLocked,
      shake: { mode: effectiveEnabledFor(sk) ? 'on' : 'off', strength: ampMultiplier(effS) },
      syncScenes: B.syncScenes, fix: getLegacyCfg().fix, fx: { pulse: false, pulseAmt: 0 }, v: 1
    };
  }
  function getScenePrefs(scene){
    var k = scene === 'home' ? 'home' : 'fs';
    var p = B[k];   /* 返回该空间自身的手动偏好（不受 syncScenes 合并值掩盖） */
    return {
      enabled: effectiveEnabledFor(k), manualEnabled: !!p.enabled, userOff: !!p.userOff,
      strength: Math.round(p.strength * 1000) / 1000, effStrength: effStrengthFor(k),
      autoOn: !!autoBeat.on, syncScenes: B.syncScenes
    };
  }
  function setScenePrefs(scene, patch){
    var p2 = {}, src = patch || {};
    for (var k in src) if (src.hasOwnProperty(k)) p2[k] = src[k];
    p2.scene = (scene === 'home') ? 'home' : 'fs';
    return setPublic(p2);
  }
  function getLegacyCfg(){ return clone(C); }

  function resetCfg(sec){
    if (!sec || sec === 'shake'){
      B.home = defScenePref(); B.fs = defScenePref();
      autoBeat.on = false; autoBeat.strength = 0.42; autoBeat.level = 1;
      saveBeat(); RA.env = 0; RA.vel = 0; resetVisual();
    }
    try{ C = clone(DEFAULTS); sanitize(C); saveCfg(); }catch(e){}
    emitBeatChange();
    return getPublic();
  }

  function setCover(patch){
    try{
      if (window.__bmFxRenderW18 && typeof window.__bmFxRenderW18.set === 'function') return window.__bmFxRenderW18.set({ cv: patch || {} });
    }catch(e){ logErr(e); }
    return null;
  }

  var driverRetryTimer = 0;
  /* W91：把「节拍来源」登记进 __bmParams（适配器参数：读写都经 W21 自身存储/状态） */
  function registerBeatParams(){
    try{
      var P = window.__bmParams;
      if (!P || typeof P.register !== 'function' || typeof P.has !== 'function' || P.has('beatMode')) return;
      P.register({
        id: 'beatMode', adapter: true, type: 'str', values: ['audio', 'tempo'], def: 'tempo', scope: 'global', label: '动次打次节拍来源',
        get: function(){ return tempoMode(); },
        set: function(v){ setPublic({ mode: v === 'audio' ? 'audio' : 'tempo' }); return true; }
      });
    }catch(e){}
  }
  function installBeatEvents(){
    try{
      var kick = function(){ try{ beatRafSchedule(); }catch(e){} };
      window.addEventListener('bm25-beatfx-change', function(){ kick(); /* 面板改动：唤醒驱动 */ });
      document.addEventListener('play', kick, true);
      document.addEventListener('playing', kick, true);
      document.addEventListener('pause', function(){
        /* 暂停不立即硬切：由回调按毫秒包络自然归零 */
      }, true);
      window.addEventListener('storage', function(ev){
        try{
          if (ev && ev.key === LS_BEAT_KEY && ev.newValue){
            B = loadBeat();   /* W89：旧代码写 B.enabled 是 v1 字段，v2 下会抛错；改为整份重载 */
            if (!effectiveEnabledFor(sceneTargets().key || 'home')) resetVisual();
            kick();
          }
          if (ev && ev.key === 'bm_motion_theme_v1' && !motionAllowed()){ resetVisual(); }
        }catch(e){}
      });
    }catch(e){ logErr(e); }
    try{
      var mo = new MutationObserver(function(){
        if (!motionAllowed()){ RA.env = 0; resetVisual(); }
      });
      if (document.body) mo.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    }catch(e){ logErr(e); }
  }

  function init(){
    try{ if (!localStorage.getItem(LS_BEAT_KEY)) saveBeat(); }catch(e){}
    cleanupLegacyOverlayState();
    resetVisual();
    try{
      if (!document.querySelector('meta[name="referrer"]')){
        var m = document.createElement('meta'); m.name = 'referrer'; m.content = 'no-referrer';
        (document.head || document.documentElement).insertBefore(m, (document.head || document.documentElement).firstChild);
      }
    }catch(e){ logErr(e); }
    scanImgs(document);
    installDomObservers();
    installBeatEvents();
    registerBeatParams();
    attachFrameDriver();
    try{ beatRafSchedule(); }catch(e){}   /* W89：注册 __bmAnim rAF 路径（when 门控） */
    if (!RA.frameCbAttached && !driverRetryTimer){
      var tries = 0;
      driverRetryTimer = setInterval(function(){
        tries++;
        if (attachFrameDriver() || tries >= 30){ clearInterval(driverRetryTimer); driverRetryTimer = 0; }
      }, 200);
    }
    try{ setTimeout(function(){ try{ scanImgs(document); scheduleWatchdog(); }catch(_e){} }, 900); }catch(e){}
    try{ setTimeout(function(){ try{ scanImgs(document); applyWatchdog(); scheduleEager(); }catch(_e){} }, 2200); }catch(e){}
  }

  /* W63 统一环绕节奏：把封面节拍包络（RA.env / 本拍起点 RA.pulseAt / 低频 DBG.bass）暴露给环绕渲染器，
     让 fxShowStep / drawRingOn 与封面用同一套拍点包络，不再在环里另写一套阈值与冷却。 */
  function ringBeat(){
    var sk = sceneTargets().key || 'home';
    return { on: !!effectiveEnabledFor(sk), env: RA.env, pulseAt: RA.pulseAt, low: DBG.bass, loudRel: RA.loudRel, gain: RA.lastGain, period: RA.period };
  }

  window.__bmCoverFxW21 = {
    version: BEAT_VERSION,
    storageKey: LS_BEAT_KEY,
    get: getPublic,
    set: setPublic,
    setAuto: setAuto,
    getMode: tempoMode,
    setMode: function(m){ setPublic({ mode: m === 'audio' ? 'audio' : 'tempo' }); return tempoMode(); },
    ringBeat: ringBeat,
    onFrame: onFrame,
    isEnabled: function(){ return effectiveEnabledFor(sceneTargets().key || 'home'); },
    getCfg: getLegacyCfg,
    setCfg: function(patch){
      /* 旧配置接口兼容：默认走同一新开关（支持 {enabled,strength} 或 {shake:{...}}），fix 段照常持久化 */
      return setPublic(patch);
    },
    reset: resetCfg,
    state: state,
    autoDecision: autoDecision,
    refresh: function(){ try{ scanImgs(document); scheduleEager(); applyWatchdog(); }catch(e){} cleanupLegacyOverlayState(); return state(); },
    setCover: setCover,
    setScenePrefs: setScenePrefs,
    getScenePrefs: getScenePrefs,
    setSyncScenes: function(v){ B.syncScenes = !!v; saveBeat(); emitBeatChange(); return B.syncScenes; },
    getSyncScenes: function(){ return B.syncScenes; },
    policySupport: { note: '共享1个引擎/1套底鼓包络算法/共享自动强度档位；手动开关与强度默认按首页与全屏各自独立（可开 syncScenes 共享）', autoStyleKeys: ['intensity'], shakeFields: ['enabled', 'strength', 'scene', 'syncScenes'] },
    _test: {
      setPlaying: function(v){ T.playing = (v === null || v === undefined) ? null : !!v; },
      setAnalyser: function(fn){ T.analyserFn = (typeof fn === 'function') ? fn : null; },
      setEnergy: function(b, e){ T.energy = (b === null || b === undefined) ? null : { bass: Number(b) || 0, energy: Number(e == null ? b : e) || 0 }; },
      resetRuntime: function(){
        RA.env = 0; RA.pulse = 0; RA.avg = 0; RA.prevKick = 0; RA.lastOnsetTs = -1000000; RA.lastTs = 0; RA.lastPeak = 0;
        RA.peakLevel = 0.006; RA.lastFluxAt = -1; RA.frameTs = 0; DBG.frames = 0; DBG.onsets = 0;
        /* W60：清空响度区间/拍点历史，换曲或重跑离线脚本时从头学习本曲动态范围 */
        RA.loud = null; RA.loudN = 0; RA.loudIdx = 0; RA.pctAt = 0;
        RA.p10 = 0; RA.p50 = 0; RA.p95 = 0; RA.loudRel = 0; RA.smpAtW = 0;
        RA.lowHist = null; RA.lowN = 0; RA.lowIdx = 0; RA.fluxEma = 0; RA.fluxVar = 0; RA.lastOnsetW = -1e9;
        RA.wideBuf = null; RA.wideIdx = 0; RA.wideN = 0; RA.riseRing = null; RA.riseIdx = 0; RA.riseN = 0;
        RA.period = 0; RA.beatAt = -1e9; RA.bpm = 0; RA.ghostCount = 0;
        RA.pulseAt = 0; RA.pulsePeak = 0; RA.idleWritten = false;
        RA.acfBest = 0; RA.acfCnt = 0; RA.tempoLocked = false; RA.tempoNextSec = -1; RA.tempoPeriod = 0;
        RA.tSongKey = ''; RA.tLastCt = -1; RA.tLastTs = 0; RA.scAt = 0; RA.scVal = null; RA.lastNeedAudio = null; RA.audioChkAt = 0;
        RA.oniN = 0; RA.oniIdx = 0; RA.tEstPrev = 0; RA.tEstAgree = 0; RA.tEstAt = 0; RA.tempoEstR = 0;
        RA.tempoBestR = 0; RA.tempoBestP = 0; RA.tempoBestAt = 0; RA.pllAt = 0;
        resetVisual();
      },
      step: function(ts, kickVal){ if (kickVal != null) T.energy = { bass: Number(kickVal) || 0, energy: Number(kickVal) || 0 }; onFrame(ts, kickVal != null ? { bass: Number(kickVal) || 0, energy: Number(kickVal) || 0, fresh: true } : null); return state(); },
      classify: function(meanE){ return meanE < 0.05 ? 'silent' : (meanE < 0.2 ? 'low' : (meanE < 0.4 ? 'mid' : 'high')); },
      targetGain: function(){ return 1; },
      applyWatchdog: applyWatchdog,
      clearPolicy: function(){},
      eagerVisible: eagerVisible,
      readVars: readVars,
      sceneTargets: sceneTargets
    },
    debug: function(){ var p = getPublic(); return { cfg: p, beat: p, dbg: clone(DBG), ra: { env: RA.env, pulse: RA.pulse, avg: RA.avg, lastOnsetTs: RA.lastOnsetTs, frame: RA.frame, activeVisual: RA.activeVisual, driverAttached: RA.frameCbAttached, rafLive: !!RA.rafId, rafLastAt: RA.rafLastAt, rafFrames: RA.rafFrames || 0 }, state: state(), errors: DBG.errors.slice() } }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
