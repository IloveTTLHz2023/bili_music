
/* ============================================================================
   W73 Perf 无损补丁（片段，主代理以 EOF 追加块「script id=w73PerfJs」合入）
   ----------------------------------------------------------------------------
   目标：削减“全局 CSS 变量高频写入 → 整页样式失效 → 强制同步样式重算”的主链路。
   依据（W73 实测，见 out/perf/REPORT.md 与 res_ablate.json）：
     1) 歌词节拍亮度：lyricBeatTick（L8238）以 ~12–15 次/s 在
        document.documentElement 上写 `--bp`。`--bp` 全文件只有 1 条消费规则（L2959）：
          body[data-fill-beat="1"]:not([data-lyr-fill="invert"])
            #lyricList .lyric-line.cur .ll-f,
            #fxStage #fxStageFill,
            #ktvLayer #ktvFill { filter: brightness(calc(1 + var(--bp,0) * var(--beat-k,0.2))) !important }
        写在根节点 → 每次写都让整棵继承树失效（消融实测：仅屏蔽 --bp 根写入，
        RecalcStyle 0.447→0.107 s/5s，Task 1.062→0.706 s/5s）。
        改法：把 `--bp` 的写入从 <html> 重定向到上述 ≤3 个消费元素本身（写在元素上的
        同名自定义属性与会从根继承的值完全一致 → 计算值/亮度公式逐位相同），
        写入频率与数值字符串一律不变。根节点 `--bp` 清空（回退值 0 与原初态一致）。
     2) 自动色相：autoHueSet（L21572）以 ~15Hz（__bmW64Perf.hueMs=66）往 body 内联写
        --bg-a/--bg-b/--fxpk/--fxbl/--hue1/--hue2（另有 --fx-fill-c，L21566）。
        这些是继承变量，整页大量规则引用；并且 --fxpk/--fxbl 的变化还会触发 W9 填色
        脚本（L68600 sig）每拍 modeChanged → getClientRects/getComputedStyle/
        重写内联 background-image/重新测几何 的级联重算。
        消融实测：仅停掉色相写入，RecalcStyle 0.799→0.447 s/5s，且 fxFit 的
        clientWidth 读从 1018 ms（~11ms/次，强制整页重算）降到 ~0.5ms/次。
        改法：在 body.style 上对上述 7 个键做“首尾包络节流”：最小写入间隔
        cfg.hueWriteMs（默认 330ms ≈ 3Hz），期间只保留最新值，到期一次性写最新值，
        停写时尾写保证最终值不丢。色相插值本身按真实 dt 做指数平滑（时间常数 0.28s），
        写入滞后 ≤165ms → 色相轨迹不变、仅量化变粗（大块柔光径向渐变上不可察觉）。
     3) W9 fillLineClipper.refreshAll（L68648）每帧（~60 次/s）对整篇文档执行 4 段复合
        querySelectorAll 选择器，实测 ~0.41ms/次（纯选择器匹配开销 ~25ms/s）。改法：仅对
        该字面量按 id 分域查询等价元素集合（~0.002ms/次），其它选择器原样走原生。
   ----------------------------------------------------------------------------
   红线遵循：不新增常驻 rAF（尾写用一次性 setTimeout，由 W72 定时器调度器托管）、
   不改 DOM 结构、不改 CSS/视觉值、幂等可重放、不污染全局（仅 window.__w73Perf）。
   可调/可关：window.__w73Perf.cfg.hueWriteMs（默认 330，设 0 = 关闭节流）；
             window.__w73Perf.cfg.bpRedirect / hueThrottle / qsaFast = false 关闭对应项；
             window.__w73Perf.disable() 运行时整体还原（A/B 用）。
   ========================================================================== */
(function(){
  'use strict';
  if (window.__w73Perf && window.__w73Perf.installed) return;
  var VERSION = 'w73-perf-1';
  var P = window.__w73Perf = {
    version: VERSION,
    installed: true,
    cfg: { bpRedirect: true, hueThrottle: true, hueWriteMs: 330, qsaFast: true },
    stats: { bpRedirected: 0, bpElementWrites: 0, bpQueries: 0, hueDeferred: 0, hueFlushes: 0, hueWrites: 0, hueImmediateRemoves: 0, qsaFast: 0, qsaPass: 0 },
    notes: [],
    disable: null
  };
  function nowMs(){ try{ return (window.performance && performance.now) ? performance.now() : Date.now(); }catch(e){ return Date.now(); } }
  function bump(k, n){ P.stats[k] = (P.stats[k] || 0) + (n == null ? 1 : n); }

  var undo = [];

  /* ------------------------------------------------------------------------
     1) --bp：根节点写入 → 重定向到消费元素（值、频率完全不变）
     ------------------------------------------------------------------------ */
  (function patchBeatVar(){
    try{
      var de = document.documentElement;
      if (!de || !de.style) return;
      var hs = de.style;
      var origSP = hs.setProperty, origRP = hs.removeProperty;
      if (typeof origSP !== 'function' || typeof origRP !== 'function') return;
      var lastBp = '0.000';
      function applyBpTargets(v, remove){
        var ts = [];
        try{
          var list = P._fastCurFills ? P._fastCurFills() : document.querySelectorAll('#lyricList .lyric-line.cur .ll-f');
          for (var i = 0; i < list.length; i++) ts.push(list[i]);
        }catch(e){}
        try{ var a = document.getElementById('fxStageFill'); if (a) ts.push(a); }catch(e){}
        try{ var b = document.getElementById('ktvFill'); if (b) ts.push(b); }catch(e){}
        bump('bpQueries', ts.length);
        for (var j = 0; j < ts.length; j++){
          var st = ts[j].style;
          if (!st) continue;
          try{
            if (remove){ if (st.getPropertyValue('--bp') !== '') { st.removeProperty('--bp'); } }
            else if (st.getPropertyValue('--bp') !== v){ st.setProperty('--bp', v); bump('bpElementWrites'); }
          }catch(e2){}
        }
        return ts.length;
      }
      function sp(name, value, priority){
        if (name === '--bp' && P.cfg.bpRedirect){
          var v = (value == null) ? '' : String(value);
          lastBp = v;
          applyBpTargets(v, false);
          bump('bpRedirected');
          return undefined;
        }
        return origSP.call(this, name, value, priority);
      }
      function rp(name){
        if (name === '--bp' && P.cfg.bpRedirect){
          lastBp = '0';
          applyBpTargets('', true);
          bump('bpRedirected');
          return '0';
        }
        return origRP.call(this, name);
      }
      // 安装前根节点上可能已有 --bp（lyricBeatTick 已经写过）：清掉，消费元素回退到 0（与初始态一致）
      try{ origRP.call(hs, '--bp'); }catch(e0){}
      Object.defineProperty(hs, 'setProperty', { configurable: true, writable: true, value: sp });
      Object.defineProperty(hs, 'removeProperty', { configurable: true, writable: true, value: rp });
      undo.push(function(){ try{ delete hs.setProperty; delete hs.removeProperty; }catch(e){} try{ origRP.call(hs, '--bp'); }catch(e){} });
      P._bp = { last: function(){ return lastBp; }, applyTargets: applyBpTargets };
      P.notes.push('bp redirect installed');
    }catch(e){ P.notes.push('bp redirect failed: ' + (e && e.message || e)); }
  })();

  /* ------------------------------------------------------------------------
     2) 自动色相继承变量：body.style 写入首尾包络节流（保留最新值 + 尾写）
     ------------------------------------------------------------------------ */
  (function patchHueWrites(){
    try{
      var body = document.body;
      if (!body || !body.style) return;
      var bs = body.style;
      var origSP = bs.setProperty, origRP = bs.removeProperty;
      if (typeof origSP !== 'function' || typeof origRP !== 'function') return;
      var KEYS = { '--bg-a': 1, '--bg-b': 1, '--fxpk': 1, '--fxbl': 1, '--hue1': 1, '--hue2': 1, '--fx-fill-c': 1 };
      var pending = Object.create(null);
      var pendingN = 0, timer = 0, lastFlush = 0, stopped = false;
      function flush(){
        if (timer){ try{ clearTimeout(timer); }catch(e){} timer = 0; }
        if (stopped) return;
        lastFlush = nowMs();
        for (var k in pending){
          var it = pending[k]; delete pending[k];
          try{
            // 值与当前内联值相同则跳过（幂等去重：空闲/收敛后 autoHueSet 的 lerp 几乎不再变化，避免无意义写触发重算）
            if (!it[1] && bs.getPropertyValue(k) === it[0]) continue;
            origSP.call(bs, k, it[0], it[1]); bump('hueWrites');
          }catch(e){}
        }
        pendingN = 0;
        bump('hueFlushes');
      }
      function schedule(){
        if (timer || stopped) return;
        var ms = Number(P.cfg.hueWriteMs) || 0;
        var wait = Math.max(0, ms - (nowMs() - lastFlush));
        try{ timer = setTimeout(function(){ timer = 0; flush(); }, wait); }catch(e){ flush(); }
      }
      function sp(name, value, priority){
        if (!P.cfg.hueThrottle || !KEYS[name]) return origSP.call(this, name, value, priority);
        var v = (value == null) ? '' : String(value);
        if (!(name in pending)) pendingN++;
        pending[name] = [v, priority];
        bump('hueDeferred');
        var ms = Number(P.cfg.hueWriteMs) || 0;
        if (ms <= 0){ flush(); return undefined; }
        if (nowMs() - lastFlush >= ms) flush();
        else schedule();
        return undefined;
      }
      function rp(name){
        if (KEYS[name]){
          if (name in pending){ delete pending[name]; pendingN = Math.max(0, pendingN - 1); }
          // 删除必须立即生效（autoHueReset：取消 hue-on，不能等尾写/被 pending 回写）
          if (timer && !pendingN){ try{ clearTimeout(timer); }catch(e){} timer = 0; }
          bump('hueImmediateRemoves');
        }
        return origRP.call(this, name);
      }
      Object.defineProperty(bs, 'setProperty', { configurable: true, writable: true, value: sp });
      Object.defineProperty(bs, 'removeProperty', { configurable: true, writable: true, value: rp });
      P._hue = {
        pendingCount: function(){ return pendingN; },
        pendingKeys: function(){ var o = []; for (var k in pending) o.push(k); return o; },
        flush: flush
      };
      undo.push(function(){ stopped = true; try{ if (timer) clearTimeout(timer); }catch(e){} timer = 0; try{ flush(); }catch(e){} try{ delete bs.setProperty; delete bs.removeProperty; }catch(e){} });
      P.notes.push('hue throttle installed');
    }catch(e){ P.notes.push('hue throttle failed: ' + (e && e.message || e)); }
  })();

  /* ------------------------------------------------------------------------
     3) W9 fillLineClipper.refreshAll（L68648）：整文档复合选择器 → 按 id 分域等价快路径
        refreshAll 由歌词 --p 写入触发的 MutationObserver 每帧调度（~60 次/s），每次执行
          document.querySelectorAll('#lyricList .lyric-line.cur .ll-f,#fxStage #fxStageFill,#ktvLayer .ktv-fill,#bgLyric .bgl-f')
        微基准（300 次）：整文档匹配 123.6ms（~0.41ms/次）vs 按 id 分域 0.7ms（~0.002ms/次）。
        只对这 1 个规范化字面量做快路径：按 id 取容器后在容器内查后代（与 #id 后代选择器语义一致），
        结果元素集合相同（顺序按选择器分段排列；refreshAll 仅对每个 fill 独立调用 applyFill，与顺序无关），
        返回带 item() 的类数组（refreshAll 仅用 length / 下标）。其它任何选择器原样走原生。
     ------------------------------------------------------------------------ */
  (function patchQsaFast(){
    try{
      var proto = window.Document && Document.prototype;
      if (!proto || typeof proto.querySelectorAll !== 'function') return;
      var origQSA = proto.querySelectorAll;
      var NORM = '#lyricList .lyric-line.cur .ll-f,#fxStage #fxStageFill,#ktvLayer .ktv-fill,#bgLyric .bgl-f';
      function normSel(s){
        return String(s).replace(/\s+/g, ' ').replace(/\s*,\s*/g, ',').replace(/^\s+|\s+$/g, '');
      }
      function curFills(){
        var out = [];
        var ll = document.getElementById('lyricList');
        if (ll){ var a = ll.querySelectorAll('.lyric-line.cur .ll-f'); for (var i = 0; i < a.length; i++) out.push(a[i]); }
        return out;
      }
      P._fastCurFills = curFills;
      function fastAll(){
        var out = [];
        var i, a;
        var ll = document.getElementById('lyricList');
        if (ll){ a = ll.querySelectorAll('.lyric-line.cur .ll-f'); for (i = 0; i < a.length; i++) out.push(a[i]); }
        var fs = document.getElementById('fxStage');
        if (fs){ a = fs.querySelectorAll('#fxStageFill'); for (i = 0; i < a.length; i++) out.push(a[i]); }
        var kl = document.getElementById('ktvLayer');
        if (kl){ a = kl.querySelectorAll('.ktv-fill'); for (i = 0; i < a.length; i++) out.push(a[i]); }
        var bl = document.getElementById('bgLyric');
        if (bl){ a = bl.querySelectorAll('.bgl-f'); for (i = 0; i < a.length; i++) out.push(a[i]); }
        out.item = function(n){ return this[n] || null; };
        return out;
      }
      function qsa(sel){
        if (P.cfg.qsaFast && this === document && typeof sel === 'string' && sel.length > 40
            && sel.indexOf('.ll-f') >= 0 && sel.indexOf('.bgl-f') >= 0 && sel.indexOf('.ktv-fill') >= 0
            && normSel(sel) === NORM){
          bump('qsaFast');
          try{ return fastAll(); }catch(e0){ /* 异常回退原生 */ }
        }
        bump('qsaPass');
        return origQSA.apply(this, arguments);
      }
      Object.defineProperty(proto, 'querySelectorAll', { configurable: true, writable: true, value: qsa });
      undo.push(function(){ try{ delete proto.querySelectorAll; }catch(e){} try{ if (proto.querySelectorAll !== origQSA) proto.querySelectorAll = origQSA; }catch(e){} });
      P.notes.push('w9 qsa fastpath installed');
    }catch(e){ P.notes.push('w9 qsa fastpath failed: ' + (e && e.message || e)); }
  })();

  P.disable = function(){
    P.cfg.bpRedirect = false; P.cfg.hueThrottle = false; P.cfg.qsaFast = false;
    for (var i = undo.length - 1; i >= 0; i--){ try{ undo[i](); }catch(e){} }
    P.installed = false;
    return 'disabled';
  };
  P.statsNow = function(){
    return {
      bpRedirected: P.stats.bpRedirected, bpElementWrites: P.stats.bpElementWrites,
      hueDeferred: P.stats.hueDeferred, hueFlushes: P.stats.hueFlushes, hueWrites: P.stats.hueWrites,
      hueImmediateRemoves: P.stats.hueImmediateRemoves,
      qsaFast: P.stats.qsaFast, qsaPass: P.stats.qsaPass,
      pending: P._hue ? P._hue.pendingCount() : 0,
      rootBpInline: document.documentElement.style.getPropertyValue('--bp')
    };
  };
})();
