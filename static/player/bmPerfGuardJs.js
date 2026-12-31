
/* ================= 性能保护 / 性能上限锁 前端逻辑 =================
   - 轮询 GET /api/perf/guard（每 8s；页面隐藏停止，恢复可见立即拉；404 静默降级）；
   - 按状态切换 body.bm-perf-guard / body.bm-perf-hot；
   - JS 侧降载（不改功能、不破坏已合入的特效/UI 修复）：
       1) 通过访问器给 window.__PERF_FPS__ 加上限（既有 fxFrame / 超分 renderFrame 循环读它）；
       2) 包装 requestAnimationFrame：保护开启时全局抽帧到约 30fps，节流态约 24fps，关闭后立即恢复原生帧率；
   - 在 #bmW2UnifiedPanel 与 #sysSetPop 注入「性能保护」小区：开关 + 0~50% 保留滑条 + 实时负载/状态；
   - 改动 POST /api/perf/guard；不常驻 rAF，不修改 player.html 其他逻辑。 */
(function(){
  if (window.__bmW4PerfInit) return;
  window.__bmW4PerfInit = true;

  var POLL_MS = 8000;
  var DEFAULT_RESERVE = 30;
  var state = {
    supported: true,
    enabled: true,      // 默认启用：首屏即处于保护态，避免先高负载再降载
    reserve_pct: DEFAULT_RESERVE,
    max_pct: 100 - DEFAULT_RESERVE,
    gpu_pct: null,
    cpu_pct: null,
    mem_pct: null,
    gpu_available: false,
    hot: false,
    backendState: 'normal',
    updated_at: 0,
    fpsCap: 30,
    rafCapMs: 33,
    dragging: false,
    lastPost: null,
    lastFetch: 0
  };
  var pollTimer = null;
  var fetching = false;
  var postDebounce = null;

  function clampReserve(v){
    var n = Number(v);
    if (!isFinite(n)) return DEFAULT_RESERVE;
    if (n < 0) n = 0;
    if (n > 50) n = 50;
    return Math.round(n);
  }
  function fmtPct(v){
    if (typeof v !== 'number' || !isFinite(v)) return '--%';
    return (Math.round(v * 10) / 10) + '%';
  }

  /* ---------------- 1) 帧率上限注入：window.__PERF_FPS__ 访问器 ---------------- */
  var rawFps = Number(window.__PERF_FPS__) || 0;
  function installFpsHook(){
    try{
      var d = Object.getOwnPropertyDescriptor(window, '__PERF_FPS__');
      if (d && d.configurable === false) return false;
      Object.defineProperty(window, '__PERF_FPS__', {
        configurable: true,
        enumerable: true,
        get: function(){
          var cap = state.fpsCap || 0;
          if (!cap) return rawFps;
          if (!rawFps) return cap;
          return rawFps > cap ? cap : rawFps;
        },
        set: function(v){ rawFps = Number(v) || 0; }
      });
      return true;
    }catch(e){ return false; }
  }

  /* ---------------- 2) requestAnimationFrame 全局抽帧（保留 cancel 语义，关闭即恢复） ---------------- */
  var nativeRAF = window.requestAnimationFrame ? window.requestAnimationFrame.bind(window) : null;
  var nativeCAF = window.cancelAnimationFrame ? window.cancelAnimationFrame.bind(window) : null;
  var rafPending = {};
  var rafSeq = 810000001;
  // 性能修复：原实现用一个全局 rafLastRun 给所有 rAF 循环共用，导致先注册的 lyricSweepRafStep 每 33ms 抢走唯一名额，
  // busTick(首页律动/舞台特效)、dmStep(弹幕)、mvTick(MV同步与KTV字幕) 被反复推迟、饿死或间隔忽快忽慢；
  // 改为按回调函数引用各自独立计时（WeakMap 不阻碍 GC）：每条 rAF 链各自均匀限帧，互不干扰、零跨环饥饿。
  var rafCbLastRun = (typeof WeakMap !== 'undefined') ? new WeakMap() : null;
  var rafLastRunFallback = 0;

  function scheduleThrottled(sid){
    var e = rafPending[sid];
    if (!e || e.cancelled || !nativeRAF) return;
    try{
      e.nid = nativeRAF(function(ts){
        var cur = rafPending[sid];
        if (!cur || cur.cancelled) return;
        var now = (typeof ts === 'number') ? ts : ((window.performance && performance.now) ? performance.now() : Date.now());
        var cap = state.rafCapMs || 0;
        var last = rafCbLastRun ? (rafCbLastRun.get(cur.cb) || 0) : rafLastRunFallback;
        if (cap && last && (now - last) < (cap - 0.5)){
          // 本回调链间隔不足：下一帧再试（不丢回调、不影响其它 rAF 回调链）
          scheduleThrottled(sid);
          return;
        }
        delete rafPending[sid];
        // W27 节拍均匀化：相位累积推进基准时间（滞后超 2.5 周期才对齐当前时间），避免 now-last 重置导致的间隔漂移与倍增
        var nextBase = (cap && last && now - last < cap * 2.5) ? (last + cap) : now;
        if (rafCbLastRun) rafCbLastRun.set(cur.cb, nextBase); else rafLastRunFallback = nextBase;
        try{ cur.cb(now); }catch(err){
          // 保持与原生 rAF 回调抛错一致：异步抛出，不吞真实错误
          setTimeout(function(){ throw err; }, 0);
        }
      });
    }catch(e2){ delete rafPending[sid]; }
  }
  function perfRAF(cb){
    if (!nativeRAF) return 0;
    if (!state.rafCapMs) return nativeRAF(cb);
    var sid = rafSeq++;
    rafPending[sid] = { cb: cb, nid: 0, cancelled: false };
    scheduleThrottled(sid);
    return sid;
  }
  function perfCAF(id){
    var e = rafPending[id];
    if (e){
      e.cancelled = true;
      try{ if (e.nid && nativeCAF) nativeCAF(e.nid); }catch(e2){}
      delete rafPending[id];
      return;
    }
    if (nativeCAF) { try{ nativeCAF(id); }catch(e3){} }
  }
  function installRafHook(){
    try{
      if (window.__bmW4PerfRafHooked) return;
      window.requestAnimationFrame = perfRAF;
      if (nativeCAF) window.cancelAnimationFrame = perfCAF;
      window.__bmW4PerfRafHooked = true;
    }catch(e){}
  }

  /* ---------------- 3) 状态 → body 类 / 帧率上限 ---------------- */
  function applyBodyClasses(){
    try{
      var b = document.body;
      var on = !!(state.supported && state.enabled);
      var hot = !!(on && state.hot);
      if (b){
        if (b.classList.contains('bm-perf-guard') !== on) b.classList.toggle('bm-perf-guard', on);
        if (b.classList.contains('bm-perf-hot') !== hot) b.classList.toggle('bm-perf-hot', hot);
      }
      window.__bmPerfGuardState = {
        supported: !!state.supported,
        enabled: !!state.enabled,
        hot: !!state.hot,
        reserve_pct: state.reserve_pct,
        max_pct: state.max_pct,
        state: state.backendState,
        gpu_pct: state.gpu_pct,
        cpu_pct: state.cpu_pct,
        mem_pct: state.mem_pct,
        gpu_available: !!state.gpu_available,
        fpsCap: state.fpsCap,
        rafCapMs: state.rafCapMs,
        updated_at: state.updated_at
      };
    }catch(e){}
  }
  function applyThrottle(){
    var on = !!(state.supported && state.enabled);
    var hot = !!(on && state.hot);
    var fpsCap = on ? (hot ? 24 : 30) : 0;
    state.fpsCap = fpsCap;
    // W27 节拍均匀化：取消全局 requestAnimationFrame 硬抽帧（原 33ms/42ms 截帧在 60Hz 屏上产生 33/50/66ms 跳变，
    // hot 24fps 时 42ms 阈值在 60Hz 整数帧网格上必然落到 50ms=20fps），DOM/transform 动画改由原生 rAF 均匀驱动。
    // 重型画布特效仍通过 __PERF_FPS__（fpsCap=30/24）限制重绘预算，body.bm-perf-guard 滤镜降载与后台重型任务暂停保持不变。
    state.rafCapMs = 0;
  }
  function applyState(j){
    if (!j || typeof j !== 'object') return;
    if (typeof j.enabled === 'boolean') state.enabled = j.enabled;
    // 拖动滑条期间不让轮询/延迟回包把正在拖的值回写覆盖，避免滑条跳动
    if (!state.dragging){
      if (typeof j.reserve_pct === 'number' && isFinite(j.reserve_pct)) state.reserve_pct = clampReserve(j.reserve_pct);
      state.max_pct = (typeof j.max_pct === 'number' && isFinite(j.max_pct)) ? j.max_pct : (100 - state.reserve_pct);
    }
    if ('gpu_pct' in j) state.gpu_pct = (typeof j.gpu_pct === 'number' && isFinite(j.gpu_pct)) ? j.gpu_pct : null;
    if ('cpu_pct' in j) state.cpu_pct = (typeof j.cpu_pct === 'number' && isFinite(j.cpu_pct)) ? j.cpu_pct : null;
    if ('mem_pct' in j) state.mem_pct = (typeof j.mem_pct === 'number' && isFinite(j.mem_pct)) ? j.mem_pct : null;
    if (typeof j.gpu_available === 'boolean') state.gpu_available = j.gpu_available;
    if (typeof j.hot === 'boolean') state.hot = j.hot;
    state.backendState = String(j.state || (state.hot ? 'hot' : 'normal'));
    state.updated_at = Number(j.updated_at) || 0;
    state.lastFetch = Date.now();
    applyThrottle();
    applyBodyClasses();  // body 类 + 帧率上限一起写入 __bmPerfGuardState
    syncUi();
  }
  function onUnsupported(){
    // 旧版后端无 /api/perf/guard：静默降级，移除保护态并停止轮询（不报错、不影响播放）
    state.supported = false;
    state.enabled = false;
    state.hot = false;
    state.backendState = 'disabled';
    clearPoll();
    applyThrottle();
    applyBodyClasses();
    syncUi();
  }
  function onBackendError(){
    // 5xx / 网络抖动：保持现状等下一轮，不改变当前保护态
  }

  /* ---------------- 4) 轮询 GET /api/perf/guard ---------------- */
  function clearPoll(){
    if (pollTimer){ clearTimeout(pollTimer); pollTimer = null; }
  }
  function fetchNow(){
    if (!state.supported) return;
    if (fetching) return;
    if (typeof window.fetch !== 'function') return;
    fetching = true;
    var p;
    try{
      p = window.fetch('/api/perf/guard', { cache: 'no-store' });
    }catch(e){ fetching = false; return; }
    Promise.resolve(p).then(function(r){
      if (!r){ fetching = false; return null; }
      if (r.status === 404){ fetching = false; onUnsupported(); return null; }
      if (r.ok === false && typeof r.status === 'number' && r.status >= 400){
        fetching = false; onBackendError(); return null;
      }
      return Promise.resolve(r.json()).then(function(j){
        fetching = false;
        return j;
      });
    }).then(function(j){
      if (!j || typeof j !== 'object') return;
      if (j.ok === false) return;  // 后端明确报错：静默保留现状
      applyState(j);
    }).catch(function(){
      fetching = false;
      onBackendError();
    });
  }
  function schedulePoll(){
    clearPoll();
    if (!state.supported || document.hidden) return;
    pollTimer = setTimeout(function(){
      pollTimer = null;
      if (!state.supported || document.hidden) return;
      fetchNow();
      schedulePoll();
    }, POLL_MS);
  }
  function startPolling(){
    fetchNow();
    schedulePoll();
  }
  document.addEventListener('visibilitychange', function(){
    if (document.hidden){
      // 页面隐藏：停止轮询，避免后台无效请求
      clearPoll();
    } else if (state.supported){
      // 恢复可见：立即拉一次并重启 8s 周期
      fetchNow();
      schedulePoll();
    }
  }, false);

  /* ---------------- 5) POST 保存配置（开关 / 滑条） ---------------- */
  function postGuard(payload){
    state.lastPost = payload;
    try{
      if (typeof window.fetch !== 'function') return;
      window.fetch('/api/perf/guard', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(payload)
      }).then(function(r){
        if (!r) return null;
        return Promise.resolve(r.json()).then(function(j){ return j; });
      }).then(function(j){
        if (!j || typeof j !== 'object') return;
        if (j.ok === false){
          // 校验失败：回滚显示（下一次轮询对齐后端真实值）
          syncUi();
          return;
        }
        // 后端返回完整状态时立即采用；仅 {ok:true} 时保留本地乐观状态，稍后拉一次对齐
        if (typeof j.enabled === 'boolean' || typeof j.reserve_pct === 'number' || typeof j.hot === 'boolean'){
          applyState(j);
        }
        setTimeout(function(){ fetchNow(); }, 450);
      }).catch(function(){
        setTimeout(function(){ fetchNow(); }, 450);
      });
    }catch(e){}
  }
  function onToggle(){
    if (!state.supported) return;
    var next = !state.enabled;
    state.enabled = next;
    applyThrottle();
    applyBodyClasses();
    syncUi();
    postGuard({ enabled: next });
  }
  function onReserveCommit(v){
    var rv = clampReserve(v);
    state.reserve_pct = rv;
    state.max_pct = 100 - rv;
    state.pendingReserve = null;
    state.dragging = false;
    if (postDebounce){ clearTimeout(postDebounce); postDebounce = null; }
    applyThrottle();
    applyBodyClasses();
    syncUi();
    postGuard({ reserve_pct: rv });
  }
  function onReserveInput(v){
    var rv = clampReserve(v);
    state.reserve_pct = rv;
    state.max_pct = 100 - rv;
    state.pendingReserve = rv;
    state.dragging = true;
    applyBodyClasses();
    syncUi();
    // 拖动过程中防抖保存：350ms 无新输入才 POST（change 时会立即保存并取消本定时器）
    if (postDebounce) clearTimeout(postDebounce);
    postDebounce = setTimeout(function(){
      postDebounce = null;
      if (!state.supported) return;
      var pv = (state.pendingReserve != null) ? state.pendingReserve : state.reserve_pct;
      state.pendingReserve = null;
      state.dragging = false;
      postGuard({ reserve_pct: pv });
    }, 350);
  }

  /* ---------------- 6) 设置小区注入（统一设置面板 + 设置弹窗） ---------------- */
  function cardHtml(kind, hideTitle){
    var sfx = kind;
    return ''
      + '<div class="bm-pg-row">'
      +   (hideTitle ? '' : '<span class="bm-pg-title">🛡 性能保护</span>')
      +   '<span class="bm-pg-state is-ok" data-bm-pg-state><span class="bm-pg-dot"></span><span data-bm-pg-state-txt>正常</span></span>'
      +   '<button type="button" class="bm-pg-sw" id="bmPgSw' + sfx + '" data-bm-pg-sw role="switch" aria-checked="true" title="启用 / 停用性能保护（默认开启：锁定约 30% 性能留给其它程序）"><span class="bm-pg-swd"></span><span data-bm-pg-sw-txt>性能保护：开</span></button>'
      + '</div>'
      + '<div class="bm-pg-slider-row">'
      +   '<label for="bmPgRange' + sfx + '">为其他程序保留性能</label>'
      +   '<input type="range" class="bm-pg-range" id="bmPgRange' + sfx + '" data-bm-pg-range min="0" max="50" step="10" value="30" list="bmPgTicks' + sfx + '" aria-label="为其他程序保留性能百分比">'
      +   '<datalist id="bmPgTicks' + sfx + '"><option value="0"></option><option value="10"></option><option value="20"></option><option value="30"></option><option value="40"></option><option value="50"></option></datalist>'
      +   '<b class="bm-pg-val" data-bm-pg-val>保留 30% · 上限 70%</b>'
      + '</div>'
      + '<div class="bm-pg-ticks" aria-hidden="true"><span>0%</span><span>10%</span><span>20%</span><span>30%</span><span>40%</span><span>50%</span></div>'
      + '<div class="bm-pg-metrics" data-bm-pg-metrics>GPU --% · CPU --% · 内存 --%</div>'
      + '<div class="bm-pg-hint" data-bm-pg-hint>默认开启：关闭高开销模糊/大半径滤镜并降低特效帧率，给其它程序保留性能；负载连续超过上限会自动节流，后台 GPU 字幕/识曲/消音任务排队让路（手工操作不受影响）。</div>';
  }
  function bindCard(card){
    if (!card || card.__bmPgBound) return;
    card.__bmPgBound = true;
    card.addEventListener('click', function(e){
      var t = e.target;
      var sw = t && t.closest ? t.closest('[data-bm-pg-sw]') : null;
      if (sw){
        e.preventDefault();
        e.stopPropagation();
        if (sw.disabled) return;
        onToggle();
      }
    }, false);
    card.addEventListener('input', function(e){
      var t = e.target;
      if (t && t.matches && t.matches('[data-bm-pg-range]')){
        onReserveInput(t.value);
      }
    }, false);
    card.addEventListener('change', function(e){
      var t = e.target;
      if (t && t.matches && t.matches('[data-bm-pg-range]')){
        onReserveCommit(t.value);
      }
    }, false);
  }
  function ensureEntries(){
    try{
      var uni = document.getElementById('bmW2UnifiedPanel');
      if (uni && !document.getElementById('bmW2PerfGuardSec')){
        var sec = document.createElement('div');
        sec.id = 'bmW2PerfGuardSec';
        sec.className = 'bm-w2-sec bm-pg-sec';
        sec.innerHTML = '<div class="bm-w2-sec-t">🛡 性能保护</div>'
          + '<div class="bm-w2-sec-b"><div class="bm-pg-card" id="bmPgCardU" data-bm-pg-card="U">' + cardHtml('U', true) + '</div></div>';
        uni.appendChild(sec);
      }
      var sp = document.getElementById('sysSetPop');
      if (sp && !document.getElementById('bmPgCardS')){
        var card = document.createElement('div');
        card.id = 'bmPgCardS';
        card.className = 'ss-card bm-pg-card bm-pg-setcard';
        card.setAttribute('data-bm-pg-card', 'S');
        card.innerHTML = cardHtml('S', false);
        var anchor = sp.querySelector('.set-pop-sub') || sp.querySelector('.set-pop-title');
        if (anchor && anchor.nextSibling) sp.insertBefore(card, anchor.nextSibling);
        else sp.insertBefore(card, sp.firstChild);
      }
    }catch(e){}
    var cards = document.querySelectorAll('[data-bm-pg-card]');
    for (var i = 0; i < cards.length; i++) bindCard(cards[i]);
    syncUi();
  }
  function watchHosts(){
    var okU = !!(document.getElementById('bmW2UnifiedPanel') && document.getElementById('bmW2PerfGuardSec'));
    var okS = !!(document.getElementById('sysSetPop') && document.getElementById('bmPgCardS'));
    if (okU && okS) return;
    if (window.__bmW4PerfObserver || typeof MutationObserver === 'undefined') return;
    try{
      var ob = new MutationObserver(function(){
        try{
          ensureEntries();
          var a = !!(document.getElementById('bmW2UnifiedPanel') && document.getElementById('bmW2PerfGuardSec'));
          var b = !!(document.getElementById('sysSetPop') && document.getElementById('bmPgCardS'));
          if (a && b){ ob.disconnect(); window.__bmW4PerfObserver = null; }
        }catch(e){}
      });
      ob.observe(document.documentElement || document.body, { childList: true, subtree: true });
      window.__bmW4PerfObserver = ob;
    }catch(e){}
  }

  /* ---------------- 7) UI 同步（只在值变化时写 DOM，避免闪烁；不常驻 rAF） ---------------- */
  function stateLabel(){
    if (!state.supported) return '未启用';
    if (!state.enabled) return '已停用';
    if (state.hot || state.backendState === 'hot') return '已节流';
    if (state.backendState === 'warn') return '负载偏高';
    return '正常';
  }
  function stateClass(){
    if (!state.supported || !state.enabled) return 'is-off';
    if (state.hot || state.backendState === 'hot') return 'is-hot';
    if (state.backendState === 'warn') return 'is-warn';
    return 'is-ok';
  }
  function metricsText(){
    var g = state.gpu_available ? fmtPct(state.gpu_pct) : '不可用';
    return 'GPU ' + g + ' · CPU ' + fmtPct(state.cpu_pct) + ' · 内存 ' + fmtPct(state.mem_pct);
  }
  function setText(el, txt){
    if (el && el.textContent !== txt) el.textContent = txt;
  }
  function syncUi(){
    var cards = document.querySelectorAll('[data-bm-pg-card]');
    var label = stateLabel();
    var scls = stateClass();
    var reserve = clampReserve(state.reserve_pct);
    var maxp = 100 - reserve;
    var swOn = !!(state.supported && state.enabled);
    var swTxt = '性能保护：' + (state.supported ? (state.enabled ? '开' : '关') : '未启用');
    var valTxt = '保留 ' + reserve + '% · 上限 ' + maxp + '%';
    var mtxt = metricsText();
    var hint = state.supported
      ? '默认开启：关闭高开销模糊/大半径滤镜并降低特效帧率，给其它程序保留性能；负载连续超过上限会自动节流，后台 GPU 字幕/识曲/消音任务排队让路（手工操作不受影响）。'
      : '后端未提供 /api/perf/guard 接口（旧版后端），性能保护已静默降级，不影响正常播放。';
    for (var i = 0; i < cards.length; i++){
      var c = cards[i];
      var sw = c.querySelector('[data-bm-pg-sw]');
      if (sw){
        var chk = swOn ? 'true' : 'false';
        if (sw.getAttribute('aria-checked') !== chk) sw.setAttribute('aria-checked', chk);
        var wantDisabled = !state.supported;
        if (!!sw.disabled !== wantDisabled) sw.disabled = wantDisabled;
        setText(sw.querySelector('[data-bm-pg-sw-txt]'), swTxt);
      }
      var st = c.querySelector('[data-bm-pg-state]');
      if (st){
        if (st.className !== ('bm-pg-state ' + scls)){
          st.className = 'bm-pg-state ' + scls;
        }
        setText(st.querySelector('[data-bm-pg-state-txt]'), label);
      }
      var rng = c.querySelector('[data-bm-pg-range]');
      if (rng){
        var wantRngDisabled = !state.supported;
        if (!!rng.disabled !== wantRngDisabled) rng.disabled = wantRngDisabled;
        if (!state.dragging && String(rng.value) !== String(reserve)) rng.value = String(reserve);
      }
      setText(c.querySelector('[data-bm-pg-val]'), valTxt);
      setText(c.querySelector('[data-bm-pg-metrics]'), mtxt);
      setText(c.querySelector('[data-bm-pg-hint]'), hint);
    }
    window.__bmPerfGuardUi = { label: label, cls: scls, reserve: reserve, max: maxp, metrics: mtxt, supported: !!state.supported };
  }

  /* ---------------- 8) 启动 ---------------- */
  function boot(){
    try{
      installFpsHook();
      installRafHook();
      ensureEntries();
      watchHosts();
      // 默认开启 → 先切换保护态与帧率上限，再拉取后端真实配置
      applyThrottle();
      applyBodyClasses();
      syncUi();
      startPolling();
      // 统一设置面板/设置弹窗可能在稍后才被创建：做少量延时补注入（不使用常驻 rAF）
      setTimeout(ensureEntries, 300);
      setTimeout(ensureEntries, 1200);
    }catch(e){}
  }
  if (document.body) boot();
  else if (document.readyState === 'loading' || document.readyState === 'interactive'){
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    setTimeout(boot, 0);
  }

  // 调试/自动化测试入口（只读状态 + 手动触发一次拉取；404 降级后也允许手动重试）
  window.__bmPerfGuardRefresh = function(){
    if (!state.supported){
      state.supported = true;
      startPolling();
      return;
    }
    fetchNow();
  };
  window.__bmPerfGuardGetState = function(){
    return {
      supported: state.supported, enabled: state.enabled, reserve_pct: state.reserve_pct,
      max_pct: state.max_pct, hot: state.hot, backendState: state.backendState,
      fpsCap: state.fpsCap, rafCapMs: state.rafCapMs, lastPost: state.lastPost,
      polling: !!pollTimer
    };
  };
})();
