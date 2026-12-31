
(function(){
  if (window.__bmW9FxRestoreInit) return;
  window.__bmW9FxRestoreInit = true;

  /* ==========================================================================
     一、rAF“单泵多路”修复（核心）：解决 bmPerfGuard 全局槽位串行导致其它循环 0fps
     --------------------------------------------------------------------------
     原理：
       - 保留既有 perfRAF / perfCAF 作为唯一“向浏览器申请帧”的通道（它负责 30fps / hot 24fps 限帧）；
       - 但只向它提交 1 个泵回调（pump），页面里所有 requestAnimationFrame(cb) 都先进入本地队列；
       - 每次泵被放行时，把队列里的回调全部以同一个时间戳执行一遍（同一帧语义，与原生 rAF 一致）；
       - 回调里再排队的回调进入下一帧队列；因此 N 个循环各自都能跑满保护允许的帧率，不再互相饿死。
       - 防抖/降帧完全交给 perfRAF 自身（保护开启时泵每 ~33ms 被放行一次 = 30fps，hot ~42ms = 24fps，
         关闭保护时 perfRAF 直接透传原生帧率 = 60fps）。
     ========================================================================== */
  (function installRafPump(){
    var prevRAF = (typeof window.requestAnimationFrame === 'function') ? window.requestAnimationFrame.bind(window) : null;
    var prevCAF = (typeof window.cancelAnimationFrame === 'function') ? window.cancelAnimationFrame.bind(window) : null;
    if (!prevRAF) return;
    var pending = Object.create(null);
    var seq = 0x7e0000001;          // 自用 id 段：避开原生小整数 id 与 bmPerfGuard 的 810000001+ 段
    var pumpQueued = false, pumpId = 0, lastPass = 0, pumpCount = 0, fallbackTimer = 0, deferTimer = 0;

    function nowOf(ts){
      return (typeof ts === 'number' && isFinite(ts)) ? ts : ((window.performance && performance.now) ? performance.now() : Date.now());
    }
    /* 兼容兜底限帧：正常情况下 perfRAF 已限帧；这里读取性能保护约定（仅当 body 带保护类时生效），
       防止某些环境下 perfRAF 被关闭/替换后本泵无上限刷帧。 */
    function capMs(){
      // W27 节拍均匀化：泵自身不再按 33/42ms 二次硬抽帧（PerfGuard 已由 __PERF_FPS__ 约束重型画布重绘），
      // 返回 0 让 rAF 回调按浏览器原生 vsync 节拍均匀交付，消除 33/50ms 间隔抖动。
      return 0;
    }
    function schedulePump(){
      if (pumpQueued) return;
      pumpQueued = true;
      /* W27 节拍均匀化：直接在 rAF 回调内同步向 prevRAF（透传原生 rAF）登记下一帧泵。
         原生 rAF 语义保证回调内新登记的回调一律在“下一帧”以同一时间戳执行（不会同帧死循环），
         去掉原 setTimeout(0) 宏任务延迟后不再错过 vsync 登记窗口，帧间隔严格均匀。 */
      try{
        pumpId = prevRAF(pump);
      }catch(e){
        pumpQueued = false;
        if (!fallbackTimer){
          fallbackTimer = setTimeout(function(){ fallbackTimer = 0; pump(performance.now()); }, 16);
        }
      }
    }
    function pump(ts){
      pumpQueued = false; pumpId = 0;
      var now = nowOf(ts);
      // W27：不再二次跳过泵帧，保证同一批次回调共享同一 vsync 时间戳 now，动画相位按真实 dt 推进
      lastPass = now;
      pumpCount++;
      /* 快照并交换队列：回调内新排队的回调落到下一帧，避免同帧死循环 */
      var batch = pending;
      pending = Object.create(null);
      var firstErr = null, ran = 0;
      for (var id in batch){
        var e = batch[id];
        if (!e || e.cancelled) continue;
        e.done = true;
        ran++;
        try{ e.cb(now); }catch(err){ if (!firstErr) firstErr = err; }
      }
      window.__bmW9RafPump = { pumps: pumpCount, last: now, lastBatch: ran, queued: countPending() };
      /* 与原生 rAF 一致：回调异常异步抛出，不吞错误，也不影响其它循环 */
      if (firstErr){ setTimeout(function(){ throw firstErr; }, 0); }
      if (countPending() > 0) schedulePump();
    }
    function countPending(){
      var n = 0;
      for (var k in pending){ if (pending[k] && !pending[k].cancelled) n++; }
      return n;
    }
    function myRAF(cb){
      if (typeof cb !== 'function') return prevRAF(cb);
      var id = seq++;
      pending[id] = { cb: cb, cancelled: false, done: false };
      schedulePump();
      return id;
    }
    function myCAF(id){
      if (pending[id] !== undefined){
        pending[id].cancelled = true;
        delete pending[id];
        return;
      }
      /* 非本泵 id（例如片段安装前已排队的 perf/原生 id）：原样转交 */
      if (prevCAF){ try{ prevCAF(id); }catch(e){} }
    }
    try{
      window.requestAnimationFrame = myRAF;
      window.cancelAnimationFrame = myCAF;
      window.__bmW9RafPumpInstalled = true;
      document.addEventListener('visibilitychange', function(){
        if (!document.hidden && countPending() > 0) schedulePump();
      });
    }catch(e){}
  })();

  /* ==========================================================================
     二、首页歌词滚动兜底（首屏 / 卡片工作区 / 任何 rAF 异常时的自愈）
     --------------------------------------------------------------------------
     rAF 泵修好后平滑滚动本已恢复；此处只在“高亮句已切换 ≥900ms、滚动条连续 ≥800ms 完全没动、
     用户近期也没手动滚过、且当前句仍明显偏离可视区中心”时，才直接定位一次（约 400ms 检查一次，开销极低）。
     ========================================================================== */
  (function lyricScrollGuard(){
    var lastIdx = '', lastChangeAt = 0, lastTop = -1, lastTopChangeAt = 0, userAt = 0;
    function onUser(e){
      try{
        var t = e && e.target;
        if (!t || !t.closest) return;
        if (t.closest('#lyricList') || t.closest('#lyricBox')) userAt = Date.now();
      }catch(err){}
    }
    ['wheel', 'touchstart', 'mousedown', 'pointerdown', 'keydown'].forEach(function(ev){
      try{ document.addEventListener(ev, onUser, true); }catch(e){}
    });
    function tick(){
      try{
        var box = document.getElementById('lyricList');
        if (!box || !box.getClientRects || !box.getClientRects().length) return;
        var cs = getComputedStyle(box);
        if (cs.display === 'none' || cs.visibility === 'hidden') return;
        var cur = box.querySelector('.lyric-line.cur');
        if (!cur || !cur.getClientRects || !cur.getClientRects().length) return;
        var idx = String(cur.getAttribute('data-i') || '');
        var now = Date.now();
        var top = box.scrollTop;
        if (idx !== lastIdx){
          lastIdx = idx; lastChangeAt = now; lastTop = top; lastTopChangeAt = now;
          return;
        }
        if (lastTop !== top){ lastTop = top; lastTopChangeAt = now; }
        if (now - userAt < 2800) return;          // 用户刚手动滚过，尊重用户
        if (now - lastChangeAt < 900) return;     // 换句后给平滑滚动留足时间
        if (now - lastTopChangeAt < 800) return;  // 滚动条还在动（平滑平移进行中）
        var br = box.getBoundingClientRect(), er = cur.getBoundingClientRect();
        if (br.height < 20 || er.height < 2) return;
        var curTopInContent = (er.top - br.top) + box.scrollTop;
        var maxTop = Math.max(0, box.scrollHeight - box.clientHeight);
        var target = Math.max(0, Math.min(maxTop, curTopInContent - (box.clientHeight - er.height) / 2));
        var err = Math.abs(box.scrollTop - target);
        if (err > Math.max(24, box.clientHeight * 0.12)){
          box.scrollTop = target;
          lastTop = box.scrollTop; lastTopChangeAt = Date.now();
        }
      }catch(e){}
    }
    setInterval(tick, 400);
  })();

  /* ==========================================================================
     三、歌词填色层“逐行 polygon 裁切”（首页当前句 / 全屏经典 / KTV2 双排 / K 歌窗 / 背景大歌词）
     --------------------------------------------------------------------------
     为什么：原进度用整块元素宽度的 inset/gradient 横向裁切，遇到自动换行的长句时，
     第二行左侧会再次被染色（颜色进度与阅读顺序错位），看起来像“填色和文字没对齐/偏开”。
     做法：
       1) 用填充层自身文本的 Range.getClientRects() 得到逐行矩形（与填充字形完全同源，绝不偏位）；
       2) 把 --p（0~100%）换算成“整句总字宽”的阅读进度，定位到当前行与行内 x 位置；
       3) 写入 clip-path: polygon(...)：当前行之前整行全亮 + 当前行从行首到 x，之后不亮；
       4) 若 CSS 自带的 background-image 仍含 --p 透明截止（默认主题高亮色等），
          改写成 0%~100% 的连续渐变/纯色，进度完全交给 polygon，颜色不再被二次截断。
     ========================================================================== */
  (function fillLineClipper(){
    /* 只处理“当前正在显示进度”的填充层；已唱完(sung)行 CSS 里 --p=100% 已是整块全亮，无需逐个重算 */
    var SEL = [
      '#lyricList .lyric-line.cur .ll-f',
      '#fxStage #fxStageFill',

      '#ktvLayer .ktv-fill',
      '#bgLyric .bgl-f'
    ].join(',');

    function num(v, dft){ var n = parseFloat(v); return isFinite(n) ? n : dft; }

    /* 把带透明截止的 background-image 改为 0%~100% 连续版本（保留首尾不透明色，去掉 --p 透明段） */
    function colorizeBackground(fill, cs){
      var bg = String(cs.backgroundImage || 'none');
      if (bg === 'none' || bg.indexOf('gradient') < 0) return;   // 反色模式：纯白字 + difference，不需要改背景
      /* W62：用户手动选过歌词颜色（#pickLyricColor / #bm25-lyric-color-proxy → body[data-lyr-user-color="1"]，
         --lyr-color = 手动色）时，填充层渐变必须写成“引用变量”的形式。
         原因：本函数下面把首尾色抽成固定 rgb 写进内联 !important（player.html:67014），内联 !important 高于
         任何样式表 !important，W60 的 bmW60LyrFixCss（137066-137071）压不过它；一旦写成固定色，改色后
         该行（含已唱行）永远停在旧色快照。写成 var(--lyr-color) 后颜色随 body 上的 --lyr-color 实时生效，
         进度仍由本脚本的 polygon 裁切，扫色/遮罩/降频一律不动。 */
      try{
        var _ub = document.body;
        if (_ub && _ub.getAttribute('data-lyr-user-color') === '1' && /^#[0-9a-fA-F]{6}$/.test(_ub.style.getPropertyValue('--lyr-color') || '')){
          var _want = 'linear-gradient(90deg, var(--lyr-color) 0%, var(--lyr-color) 100%)';
          if (fill.style.getPropertyValue('background-image') !== _want || fill.style.getPropertyPriority('background-image') !== 'important'){
            fill.style.setProperty('background-image', _want, 'important');
            fill.style.setProperty('-webkit-background-clip', 'text', 'important');
            fill.style.setProperty('background-clip', 'text', 'important');
            fill.__bmW9BgSet = true;
          }
          return;
        }
      }catch(eM){}
      var low = bg.toLowerCase();
      if (low.indexOf('rgba(0, 0, 0, 0)') < 0 && low.indexOf('transparent') < 0) return; // custom/theme 已是完整渐变
      var cols = bg.match(/rgba?\([^)]*\)/g) || [];
      var opaque = [];
      for (var i = 0; i < cols.length; i++){
        var mm = cols[i].match(/rgba?\(\s*([\d.]+)[,\s]+([\d.]+)[,\s]+([\d.]+)(?:[,\s\/]+([\d.]+%?))?\s*\)/i);
        if (!mm) continue;
        var aRaw = mm[4];
        var alpha = (aRaw == null || aRaw === '') ? 1 : (aRaw.indexOf('%') >= 0 ? parseFloat(aRaw) / 100 : parseFloat(aRaw));
        if (isFinite(alpha) && alpha > 0.01) opaque.push(cols[i]);
      }
      if (!opaque.length) return;
      var c0 = opaque[0], c1 = opaque[opaque.length - 1];
      var want = 'linear-gradient(90deg, ' + c0 + ' 0%, ' + c1 + ' 100%)';
      if (fill.style.getPropertyValue('background-image') !== want || fill.style.getPropertyPriority('background-image') !== 'important'){
        fill.style.setProperty('background-image', want, 'important');
        fill.style.setProperty('-webkit-background-clip', 'text', 'important');
        fill.style.setProperty('background-clip', 'text', 'important');
        fill.__bmW9BgSet = true;
      }
    }

    /* 读取内联 --p（沿祖先链最多 5 层内联 style 查找，不调用 getComputedStyle） */
    function readInlineP(fill){
      var el = fill;
      for (var i = 0; i < 5 && el && el.style; i++){
        var v = el.style.getPropertyValue('--p');
        if (v) return v;
        el = el.parentElement;
      }
      return '';
    }

    /* 离线量取逐行文字矩形并缓存（只在换行文本/模式变化/窗口尺寸变化/低频兜底时执行，绝不在每个进度帧执行） */
    function measureGeo(fill){
      var W = fill.offsetWidth, H = fill.offsetHeight;
      if (W < 2 || H < 2) return null;
      var fr = fill.getBoundingClientRect();
      var sx = fr.width > 0 ? (fr.width / W) : 1;
      var sy = fr.height > 0 ? (fr.height / H) : 1;
      var lines = [];
      try{
        var range = document.createRange();
        range.selectNodeContents(fill);
        var rects = range.getClientRects();
        for (var i = 0; i < rects.length; i++){
          var r = rects[i];
          if (!r || r.width < 0.5 || r.height < 0.5) continue;
          var lx0 = (r.left - fr.left) / sx, lx1 = (r.right - fr.left) / sx;
          var ly0 = (r.top - fr.top) / sy, ly1 = (r.bottom - fr.top) / sy;
          var merged = false;
          for (var k = 0; k < lines.length; k++){
            var ln = lines[k];
            var oy = Math.min(ln.b, ly1) - Math.max(ln.t, ly0);
            if (oy > Math.min(ln.b - ln.t, ly1 - ly0) * 0.5){
              ln.l = Math.min(ln.l, lx0); ln.r = Math.max(ln.r, lx1);
              ln.t = Math.min(ln.t, ly0); ln.b = Math.max(ln.b, ly1);
              merged = true; break;
            }
          }
          if (!merged) lines.push({ l: lx0, r: lx1, t: ly0, b: ly1 });
        }
      }catch(e){ return null; }
      if (!lines.length) return null;
      lines.sort(function(a, b){ return a.t - b.t; });
      var total = 0;
      for (var j = 0; j < lines.length; j++) total += Math.max(0, lines[j].r - lines[j].l);
      if (total < 1) return null;
      return { W: W, H: H, lines: lines, total: total, at: performance.now() };
    }

    /* 纯函数：由缓存几何 + pct 计算 polygon（与原逐行裁切公式完全一致，0 次布局读取） */
    function polyFromGeo(geo, pct){
      var W = geo.W, H = geo.H, lines = geo.lines, total = geo.total;
      if (pct >= 99.6) return 'polygon(-2px -2px, ' + (W + 2) + 'px -2px, ' + (W + 2) + 'px ' + (H + 2) + 'px, -2px ' + (H + 2) + 'px)';
      if (pct <= 0.05) return 'polygon(0px 0px, 0px 0px, 0px 0px)';
      var target = (pct / 100) * total;
      var cum = 0, ci = lines.length - 1, xk = lines[lines.length - 1].r;
      for (var m = 0; m < lines.length; m++){
        var w = Math.max(0, lines[m].r - lines[m].l);
        if (target <= cum + w + 0.01){ ci = m; xk = lines[m].l + Math.max(0, target - cum); break; }
        cum += w;
      }
      var cur = lines[ci];
      var top = Math.max(-2, cur.t - 2);
      var bot = Math.min(H + 2, cur.b + 2);
      var xx = Math.max(0, Math.min(W, xk + 1));
      return 'polygon(-2px -2px, ' + (W + 2) + 'px -2px, ' + (W + 2) + 'px ' + top.toFixed(1) + 'px, '
           + xx.toFixed(1) + 'px ' + top.toFixed(1) + 'px, ' + xx.toFixed(1) + 'px ' + bot.toFixed(1) + 'px, -2px ' + bot.toFixed(1) + 'px)';
    }

    function computePolyCached(fill, pct, needMeasure){
      var geo = fill.__bmW9Geo;
      if (needMeasure || !geo){
        var fresh = measureGeo(fill);
        if (fresh){ geo = fresh; fill.__bmW9Geo = fresh; }
        else if (!geo) return null;
      }
      return polyFromGeo(geo, pct);
    }

    function applyFill(fill, forceGeo){
      forceGeo = !!forceGeo;
      if (!fill || !fill.isConnected) return;
      var pctRaw = readInlineP(fill);
      if (!pctRaw) return;                       // 没有进度变量（如“下一句预览”填充层）→ 保持原样
      var pct = num(pctRaw, NaN);
      if (!isFinite(pct)) return;
      pct = Math.max(0, Math.min(100, pct));

      var body = document.body;
      var docSt = document.documentElement.style, bodySt = body.style;
      // 廉价模式签名：只读 DOM 属性与内/外联变量来源节点的内联样式（html 与 body），不做 getComputedStyle
      var sig = [
        body.className || '', body.getAttribute('data-lyr-fill') || '', body.getAttribute('data-font-ink') || '',
        body.getAttribute('data-lyr-sweep') || '', body.getAttribute('data-fill-beat') || '',
        /* W62：手动歌词颜色（data-lyr-user-color / --lyr-color）纳入刷新签名。
           否则改色不触发 modeChanged → colorizeBackground 不重跑 → 内联 background-image !important
           永远停在旧色快照，W60 的样式表规则被内联 !important 压死 → 手动色不生效。 */
        body.getAttribute('data-lyr-user-color') || '', (bodySt.getPropertyValue('--lyr-color') || ''),
        fill.className || '',
        (docSt.getPropertyValue('--uni-accent') || bodySt.getPropertyValue('--uni-accent') || ''),
        (docSt.getPropertyValue('--bf-c') || bodySt.getPropertyValue('--bf-c') || ''),
        (docSt.getPropertyValue('--fxpk') || bodySt.getPropertyValue('--fxpk') || ''),
        (docSt.getPropertyValue('--fxbl') || bodySt.getPropertyValue('--fxbl') || '')
      ].join('|');

      var txt = fill.textContent || '';
      var txtChanged = (fill.__bmW9Txt !== txt);
      if (txtChanged){ fill.__bmW9Txt = txt; fill.__bmW9Geo = null; fill.__bmW9Poly = null; }
      var modeChanged = (fill.__bmW9ModeSig !== sig);
      var now = performance.now();
      var geoAge = fill.__bmW9Geo ? (now - (fill.__bmW9Geo.at || 0)) : 999999;

      /* 热路径早退：模式/文本/几何未变且进度变化不足 0.08% 时，0 次 getComputedStyle、0 次布局读取、0 次 DOM 写入 */
      if (!forceGeo && !modeChanged && !txtChanged && fill.__bmW9Geo && fill.__bmW9Poly != null
          && fill.__bmW9LastPct != null && Math.abs(pct - fill.__bmW9LastPct) < 0.08 && geoAge < 900){
        return;
      }

      if (modeChanged || !fill.__bmW9Poly){
        if (fill.getClientRects().length === 0){ fill.__bmW9Poly = null; return; }
        var cs = getComputedStyle(fill);
        if (cs.display === 'none' || cs.visibility === 'hidden'){ fill.__bmW9Poly = null; return; }
        if (modeChanged){
          fill.__bmW9ModeSig = sig;
          if (fill.__bmW9BgSet){
            fill.style.removeProperty('background-image');
            fill.style.removeProperty('-webkit-background-clip');
            fill.style.removeProperty('background-clip');
            fill.__bmW9BgSet = false;
            cs = getComputedStyle(fill);
          }
          fill.__bmW9Poly = '';
          fill.__bmW9Geo = null;
        }
        colorizeBackground(fill, cs);
      }

      var needMeasure = !!(forceGeo || txtChanged || modeChanged || !fill.__bmW9Geo || geoAge >= 900 || pct <= 0.05 || pct >= 99.6);
      var poly = computePolyCached(fill, pct, needMeasure);
      fill.__bmW9LastPct = pct;
      if (!poly) return;
      if (fill.__bmW9Poly === poly){
        fill.__bmW9CssText = fill.style.cssText;
        return;
      }
      fill.__bmW9Poly = poly;
      fill.style.setProperty('clip-path', poly, 'important');
      fill.style.setProperty('-webkit-clip-path', poly, 'important');
      // 记录写入后的内联样式快照，供 MutationObserver 识别并忽略本脚本自身写入（斩断自触发循环）
      fill.__bmW9CssText = fill.style.cssText;
    }

    var queued = false, forceGeoNext = false;
    function refreshAll(){
      queued = false;
      var forceGeo = forceGeoNext;
      forceGeoNext = false;
      try{
        var fills = document.querySelectorAll(SEL);
        for (var i = 0; i < fills.length; i++){ try{ applyFill(fills[i], forceGeo); }catch(e){} }
      }catch(e){}
    }
    function schedule(){
      if (queued) return;
      queued = true;
      // 合并进 rAF 主帧节拍（替代原 35ms setTimeout 定时器乱序插帧），保证在浏览器绘制前同帧完成裁切
      try{ window.requestAnimationFrame(function(){ refreshAll(); }); }
      catch(e){ setTimeout(refreshAll, 35); }
    }
    function scheduleGeo(){ forceGeoNext = true; schedule(); }

    /* 监听：歌词行/舞台的 style(--p)、class(cur/sung)、文本变化都会触发（节流 35ms） */
    try{
      var mo = new MutationObserver(function(muts){
        for (var i = 0; i < muts.length; i++){
          var m = muts[i];
          if (m && m.type === 'attributes' && m.attributeName === 'style'){
            var t = m.target;
            if (t && t.__bmW9CssText !== undefined && t.style && t.style.cssText === t.__bmW9CssText) continue;
          }
          schedule();
          return;
        }
      });
      var roots = ['lyricList', 'fxStageCur', 'fxStageNextBlk', 'ktvLayer', 'bgLyric'];
      roots.forEach(function(id){
        var el = document.getElementById(id);
        if (el) mo.observe(el, { attributes: true, attributeFilter: ['style', 'class'], childList: true, subtree: true, characterData: true });
      });
      /* 舞台 / 歌词容器如果还没建好（懒创建），DOM 就绪后补挂 */
      var moLate = setInterval(function(){
        roots.forEach(function(id){
          var el = document.getElementById(id);
          if (el && !el.__bmW9Obs){ try{ el.__bmW9Obs = 1; mo.observe(el, { attributes: true, attributeFilter: ['style', 'class'], childList: true, subtree: true, characterData: true }); }catch(e){} }
        });
        if (roots.every(function(id){ var el = document.getElementById(id); return !el || el.__bmW9Obs; })) clearInterval(moLate);
      }, 1200);
      setTimeout(function(){ clearInterval(moLate); }, 120000);
    }catch(e){}

    window.addEventListener('resize', scheduleGeo);
    document.addEventListener('fullscreenchange', scheduleGeo);
    document.addEventListener('visibilitychange', schedule);
    /* 低频兜底（每 500ms）：布局变化（卡片工作区拖拽/折叠/换容器）后也能自动校正 */
    setInterval(refreshAll, 500);
    setTimeout(refreshAll, 60);
    setTimeout(refreshAll, 600);

    /* 暴露给测试/其它补丁 */
    window.__bmW9Fx = window.__bmW9Fx || {};
    window.__bmW9Fx.refreshFills = refreshAll;
  })();

  /* ==========================================================================
     四、全屏舞台防重叠：背景特效里的“环形/居中款”直接镜像成外圈特效（围绕封面画）
     --------------------------------------------------------------------------
     现象：全屏时外圈特效关着，从「背景特效」下拉选 ncs_neon / audio_smooth 等环形款，
     drawFxBgArt 会在画面正中（与封面同中心）另画一套环，与封面重叠、圆心还偏上。
     处理：这类款式在全屏（#fxStage.on）一律改走外圈特效通道（W2FxFix 已有去重逻辑会隐藏背景画布），
     与“外圈特效几何围绕封面”保持一致；在首页仍保持用户选择（首页 #bgFx 是整屏背景，不与封面重叠）。
     ========================================================================== */
  (function stageBgOverlapFix(){
    var RING_BG = {
      mc_ring: 1, ncs_neon: 1, orbit_burst: 1, luma_web: 1, ncs_prism: 1, spiral_tower: 1,
      v1_ripple_orbs: 1, luma_ice: 1, luma_cyan: 1, luma_violet: 1, avee_mirror: 1, audio_smooth: 1
    };
    /* force=true：用户刚在“背景特效”下拉里选了环形款（全屏时直接改走外圈通道）
       force=false：仅在进入全屏时做一次纠偏，且只有外圈当前关闭时才接管（不抢用户已选的外圈款式） */
    function mirrorIfNeeded(force){
      try{
        var st = document.getElementById('fxStage');
        if (!st || !st.classList.contains('on')) return;
        var bgSel = document.getElementById('fxBgArtSel');
        var ringSel = document.getElementById('fxStageArtSel');
        if (!bgSel || !ringSel) return;
        var v = bgSel.value || '';
        if (!RING_BG[v]) return;
        if (!force && ringSel.value && ringSel.value !== 'off') return;
        if (ringSel.value === v) return;
        ringSel.value = v;
        ringSel.dispatchEvent(new Event('change', { bubbles: true }));
      }catch(e){}
    }
    /* 绑定在元素自身 change 上，晚于 W2FxFix 的同元素监听器注册 → 先让它跑完，再由本逻辑纠偏 */
    function bind(){
      var bgSel = document.getElementById('fxBgArtSel');
      if (!bgSel || bgSel.__bmW9Bound) return;
      bgSel.__bmW9Bound = true;
      bgSel.addEventListener('change', function(){
        var st = document.getElementById('fxStage');
        var on = !!(st && st.classList.contains('on'));
        setTimeout(function(){ mirrorIfNeeded(on); }, 0);
      });
    }
    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind);
    else bind();
    setTimeout(bind, 800);
    /* 进入全屏时检查一次（例如首页选了环形背景款后再进全屏） */
    try{
      var stEl = document.getElementById('fxStage');
      if (stEl){
        var mo = new MutationObserver(function(){
          if (stEl.classList.contains('on')) setTimeout(function(){ mirrorIfNeeded(false); }, 260);
        });
        mo.observe(stEl, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){}
  })();

  /* ==========================================================================
     五、GL 画布层级归位：bmGlViz 激活时会把 #bmGlVizCanvas 追加到舞台末尾（盖住封面/歌词）
     —— 这里把它移回 .fxs-cover 之前（仍在 .fxs-bg 背景视频之后），配合 CSS z-index:0 让它成为背景层。
     ========================================================================== */
  (function glLayerOrder(){
    function fix(){
      try{
        var st = document.getElementById('fxStage');
        if (!st || !st.classList.contains('on')) return;
        var gl = document.getElementById('bmGlVizCanvas');
        if (!gl || gl.parentElement !== st) return;
        var cov = st.querySelector('.fxs-cover');
        if (!cov || cov.parentElement !== st) return;
        /* cov 在 gl 之前 → gl 排到了封面/歌词后面，需要移回封面之前 */
        if (gl.compareDocumentPosition(cov) & 2){
          st.insertBefore(gl, cov);
        }
      }catch(e){}
    }
    /* 舞台打开/关闭、切 GL 特效、窗口变化时都可能被 bmGlViz 重新 appendChild，这里低频兜底归位 */
    setInterval(fix, 650);
    document.addEventListener('click', function(){ setTimeout(fix, 80); }, true);
    document.addEventListener('change', function(){ setTimeout(fix, 120); }, true);
  })();

  /* ================= 对外只读状态（测试/排障用，不参与渲染） ================= */
  window.__bmW9Fx = window.__bmW9Fx || {};
  window.__bmW9Fx.version = 'w9a-1';
  window.__bmW9Fx.getState = function(){
    return {
      rafPump: window.__bmW9RafPump || null,
      rafPumpInstalled: !!window.__bmW9RafPumpInstalled,
      perf: window.__bmPerfGuardState || null,
      bodyCls: (document.body && document.body.className) || ''
    };
  };
})();
