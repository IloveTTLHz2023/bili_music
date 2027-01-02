
(function(){
  if (window.__bmUnifiedKaraCoreInit) return;
  window.__bmUnifiedKaraCoreInit = true;

  var LS_BG = 'pm_uk_bgmode_v1', LS_RECT = 'pm_uk_rect_v1', LS_AVOID = 'pm_uk_avoid_v1';
  var U = {
    bgMode: 'mv',
    autoAvoid: true,
    showCover: true,
    lyricOn: true,
    hsOn: false,
    delay: 3.5,
    coverPos: { x: 0.025, y: 0.26, s: 0.24 },
    subRegion: null,
    subStatus: '',
    active: false,
    wasActive: false,
    normalizedOnce: false,
    captureBusy: false,
    lastCapKey: '',
    lastCapAt: 0,
    prevAvOffset: 0,
    savedAv: false,
    rect: null
  };
  try{
    var b0 = localStorage.getItem(LS_BG); if (b0 === 'mv' || b0 === 'fxmv' || b0 === 'fx') U.bgMode = b0;
    U.autoAvoid = localStorage.getItem(LS_AVOID) !== '0';
    U.rect = JSON.parse(localStorage.getItem(LS_RECT) || 'null');
  }catch(e){}

  var capCanvas = document.createElement('canvas');
  capCanvas.width = 480; capCanvas.height = 270;

  function winEl(){ return document.getElementById('mvWin'); }
  function bodyEl(){ return document.getElementById('mvBody'); }
  function isUniOpen(){
    var w = winEl(), b = document.getElementById('btnMvKtv');
    return !!(w && !w.classList.contains('hidden') && b && b.textContent.trim() === 'MV');
  }
  function isDetached(){
    return !!(winEl() && winEl().classList.contains('ktv-detached-hide'));
  }

  function ensureDom(){
    var body = bodyEl(), win = winEl();
    if (!body || !win) return false;
    if (!document.getElementById('ukCtrlBar')){
      var bar = document.createElement('div');
      bar.id = 'ukCtrlBar';
      bar.classList.add('uk-mini');
      bar.innerHTML = ''
        + '<button type="button" class="uk-mini-toggle" id="ukMiniToggle" title="展开/收起 K 歌控制台">🎤 K歌控制 ▾</button>'
        + '<span class="uk-fold-part" style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap;justify-content:center">'
        + '<span class="uk-seg" role="group" title="画面来源：可切掉 MV 只留特效与歌词，或 MV+特效">'
        +   '<button type="button" class="uk-b" data-ukbg="mv" title="显示视频原画面（硬字幕画面配歌词或封面避让）">原视频</button>'
        +   '<button type="button" class="uk-b" data-ukbg="fxmv" title="视频画面 + 特效叠加">MV+特效</button>'
        +   '<button type="button" class="uk-b" data-ukbg="fx" title="切掉 MV，只留屏保同款特效、封面与歌词">纯特效</button>'
        + '</span>'
        + '<select class="uk-sel" id="ukFxSel" title="特效样式（与全屏/屏保共用同一个特效引擎和列表，选择立即生效）"></select>'
        + '<button type="button" class="uk-b" id="ukCoverBtn" title="显示/隐藏舞台上的封面与律动环">封面</button>'
        + '<button type="button" class="uk-b" id="ukAvoidBtn" title="自动检测画面硬字幕位置，把封面挪到不挡字幕的位置（封面环绕特效跟着一起移动）">避字幕</button>'
        + '<button type="button" class="uk-b on" id="ukLyricBtn" title="显示/隐藏程序歌词（看画面硬字幕时可关掉程序歌词）">歌词</button>'
        + '<button type="button" class="uk-b" id="ukHsBtn" title="开启/关闭画面提前量（硬字幕提前出现，音频稍后播），只作用在当前 K 歌窗口，不改软件工作模式">提前量</button>'
        + '<span class="uk-lb" id="ukDelayWrap"><input type="range" class="uk-rng" id="ukDelayRng" min="0" max="8" step="0.5" value="3.5"><b id="ukDelayVal" style="font-size:11px;color:#7ef5ff">3.5s</b></span>'
        + '<span class="uk-seg" title="切换原唱或本地预产伴奏（保持当前播放进度不从头重放）">'
        +   '<button type="button" class="uk-b" id="ukOrigBtn">原唱</button>'
        +   '<button type="button" class="uk-b" id="ukAccBtn">伴奏</button>'
        + '</span>'
        + '<span id="ukSubHint"></span>'
        + '</span>';
      body.appendChild(bar);

      bar.querySelector('#ukMiniToggle').addEventListener('click', function(e){
        e.stopPropagation(); bar.classList.toggle('uk-mini');
      });
      bar.querySelectorAll('[data-ukbg]').forEach(function(b){
        b.addEventListener('click', function(e){ e.stopPropagation(); setBgMode(b.getAttribute('data-ukbg')); });
      });
      bar.querySelector('#ukFxSel').addEventListener('focus', refreshFxSelOptions);
      bar.querySelector('#ukFxSel').addEventListener('change', function(){
        applyFxChoice(this.value);
      });
      bar.querySelector('#ukCoverBtn').addEventListener('click', function(){ U.showCover = !U.showCover; syncAll(); });
      bar.querySelector('#ukAvoidBtn').addEventListener('click', function(){
        U.autoAvoid = !U.autoAvoid;
        try{ localStorage.setItem(LS_AVOID, U.autoAvoid ? '1' : '0'); }catch(e){}
        if (U.autoAvoid){ U.lastCapKey = ''; scheduleCapture(200); }
        syncAll();
      });
      bar.querySelector('#ukHsBtn').addEventListener('click', function(){ setHsOn(!U.hsOn); });
      bar.querySelector('#ukLyricBtn').addEventListener('click', function(){ U.lyricOn = !U.lyricOn; applyWinModeVisual(); syncUiText(); });
      var dr = bar.querySelector('#ukDelayRng');
      dr.addEventListener('input', function(){ setDelay(parseFloat(dr.value) || 0); });
      bar.querySelector('#ukOrigBtn').addEventListener('click', function(){ pickSource('orig'); });
      bar.querySelector('#ukAccBtn').addEventListener('click', function(){ pickSource('acc'); });
      bar.addEventListener('click', function(e){ e.stopPropagation(); });
    }
    if (!document.getElementById('ukCoverBox')){
      var cb = document.createElement('div');
      cb.id = 'ukCoverBox';
      cb.innerHTML = '<canvas class="uk-ring" id="ukRingCanvas"></canvas><img class="uk-img" id="ukCoverImg" alt="" decoding="async" referrerpolicy="no-referrer">';
      body.appendChild(cb);
    }
    ensureResizeHandles(win);
    refreshFxSelOptions();
    return true;
  }

  function ensureResizeHandles(win){
    if (win.__ukRhBound) return;
    win.__ukRhBound = true;
    ['e','w','s','sw'].forEach(function(dir){
      var h = document.createElement('div');
      h.className = 'uk-rh uk-rh-' + dir;
      h.title = '拖动调整 K 歌窗口大小';
      win.appendChild(h);
      h.addEventListener('pointerdown', function(e){
        if (!isUniOpen() || win.classList.contains('max')) return;
        e.preventDefault(); e.stopPropagation();
        win.classList.add('uk-resizing');
        var r = win.getBoundingClientRect();
        var sx = e.clientX, sy = e.clientY;
        var start = { l: r.left, t: r.top, w: r.width, h: r.height };
        function mv(ev){
          var dx = ev.clientX - sx, dy = ev.clientY - sy;
          var nl = start.l, nt = start.t, nw = start.w, nh = start.h;
          if (dir.indexOf('e') >= 0) nw = Math.max(360, start.w + dx);
          if (dir.indexOf('w') >= 0){ nw = Math.max(360, start.w - dx); nl = start.l + (start.w - nw); }
          if (dir.indexOf('s') >= 0) nh = Math.max(260, start.h + dy);
          win.style.left = Math.round(nl) + 'px'; win.style.top = Math.round(nt) + 'px';
          win.style.width = Math.round(nw) + 'px'; win.style.height = Math.round(nh) + 'px';
          try{ window.dispatchEvent(new Event('resize')); }catch(e){}
          applyCoverDom();
        }
        function up(){
          win.classList.remove('uk-resizing');
          window.removeEventListener('pointermove', mv);
          window.removeEventListener('pointerup', up);
          saveRect();
        }
        window.addEventListener('pointermove', mv);
        window.addEventListener('pointerup', up);
      });
    });
    // 原生标题栏拖动和原生右下缩放结束后保存位置尺寸
    window.addEventListener('pointerup', function(){
      if (!isUniOpen()) return;
      var win2 = winEl();
      if (win2 && !win2.classList.contains('max')) setTimeout(saveRect, 30);
    });
  }

  function saveRect(){
    var win = winEl();
    if (!win || win.classList.contains('max')) return;
    var r = win.getBoundingClientRect();
    if (r.width < 200 || r.height < 150) return;
    U.rect = { left: Math.round(r.left), top: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) };
    try{ localStorage.setItem(LS_RECT, JSON.stringify(U.rect)); }catch(e){}
  }

  function refreshFxSelOptions(){
    var sel = document.getElementById('ukFxSel');
    var src = document.getElementById('glVizSel');
    if (!sel) return;
    var cur = window.bmGlViz ? (window.bmGlViz.getState().style || 'auto') : (src ? src.value : 'auto');
    if (cur === 'off' && !U.userPickedFx) cur = 'auto';
    if (src && src.options.length){
      var sig = Array.from(src.options).map(function(o){ return o.value; }).join(',');
      if (sel.getAttribute('data-sig') !== sig){
        var onlyWeb = Array.from(src.options).filter(function(o){
          return o.value === 'off' || o.value === 'auto' || (window.bmGlViz && window.bmGlViz.STYLES.indexOf(o.value) >= 0);
        });
        sel.innerHTML = '';
        onlyWeb.forEach(function(o){
          var no = document.createElement('option'); no.value = o.value; no.textContent = o.textContent; sel.appendChild(no);
        });
        sel.setAttribute('data-sig', sig);
      }
    } else if (!sel.options.length){
      sel.innerHTML = '<option value="gl_nebula">星云迷幻</option><option value="gl_tunnel">星环隧道</option><option value="gl_prism_ring">霓虹星环</option><option value="gl_aurora">极光波海</option><option value="auto">自动轮播</option>';
    }
    if (sel.value !== cur && Array.from(sel.options).some(function(o){ return o.value === cur; })) sel.value = cur;
  }

  function applyFxChoice(v){
    U.userPickedFx = true;
    // 全部经由唯一的 glVizSel / bmGlViz 通道，保证全屏与统一 K 歌窗共享同一引擎状态
    if (window.bmGlViz && (v === 'off' || v === 'auto' || window.bmGlViz.STYLES.indexOf(v) >= 0)){
      window.bmGlViz.setStyle(v, true);
    } else {
      var gsel = document.getElementById('glVizSel');
      if (gsel){ gsel.value = v; gsel.dispatchEvent(new Event('change', { bubbles: true })); }
    }
    setTimeout(function(){ syncGlEngine(); refreshFxSelOptions(); }, 30);
  }

  function syncGlEngine(){
    var gl = window.bmGlViz;
    var gc = document.getElementById('bmGlVizCanvas');
    var body = bodyEl(), st = document.getElementById('fxStage');
    if (!gc || !body) return;
    var popUsing = window.__bmUniKaraPopActive;
    var wantOff = (window.bmGlViz && window.bmGlViz.getState().style === 'off' && U.userPickedFx);
    var needInUni = (U.active && !isDetached() && (U.bgMode !== 'mv') && !wantOff) || (popUsing && U.bgMode !== 'mv' && !wantOff);
    if (!needInUni && gl && gl.setHostOverride) gl.setHostOverride(false);
    if (needInUni && gl){
      if (gl.setHostOverride) gl.setHostOverride(true);
      if (gc.parentNode !== body){
        gc.__ukOrigParent = gc.parentNode || st || document.body;
        body.appendChild(gc);
        gc.removeAttribute('data-uk-css');
      }
      if (gc.getAttribute('data-uk-css') !== '1'){
        gc.style.cssText = 'position:absolute!important;left:0;top:0;width:100%;height:100%;pointer-events:none;z-index:2;display:block;';
        gc.setAttribute('data-uk-css', '1');
      } else { gc.style.display = 'block'; }
      var cur = gl.getState().style;
      if (cur === 'off'){
        var m = gl.getManual();
        gl.setStyle(m && m !== 'off' ? m : 'auto', true);
      } else if (!gl.getState().active){
        gl.setStyle(cur || 'auto', true);
      }
      gl.resize();
      gc.style.opacity = (U.bgMode === 'fxmv' && !popUsing) ? '0.62' : '1';
      gc.style.mixBlendMode = (U.bgMode === 'fxmv' && !popUsing) ? 'screen' : 'normal';
      window.__pmUniKaraFxActive = true;
    } else if (gc && gc.parentNode === body){
      if (U.active && U.bgMode !== 'mv'){
        // 用户在特效下拉选了「WebGL关」：保留画布位置但停用绘制
        gc.style.display = 'none';
        if (gl) gl.disable();
        window.__pmUniKaraFxActive = false;
        return;
      }
      // 归还唯一 WebGL 画布到全屏舞台宿主并停止后台绘制
      var back = gc.__ukOrigParent || st || document.body;
      try{ back.appendChild(gc); }catch(e){}
      gc.style.cssText = '';
      gc.removeAttribute('data-uk-css');
      if (gl){ if (gl.setHostOverride) gl.setHostOverride(false); gl.disable(); }
      window.__pmUniKaraFxActive = false;
    }
  }

  function computeCoverPlacement(box, stageW, stageH){
    var A = (stageW && stageH) ? (stageW / stageH) : 1.7;
    var s = 0.24;
    var wFrac = s / A;
    var cand = [
      { x: 0.025, y: 0.24 }, { x: Math.max(0.02, 1 - wFrac - 0.025), y: 0.24 },
      { x: 0.025, y: 0.40 }, { x: Math.max(0.02, 1 - wFrac - 0.025), y: 0.40 },
      { x: 0.5 - wFrac / 2, y: 0.17 }
    ];
    // 若有字幕框且靠顶部中间，适当缩小封面避免挤占
    if (box && box.w > 0.5) s = 0.21;
    wFrac = s / A;
    cand[1].x = Math.max(0.02, 1 - wFrac - 0.025); cand[3].x = cand[1].x; cand[4].x = 0.5 - wFrac/2;
    function overlapArea(a, b){
      var x1 = Math.max(a.x, b.x), y1 = Math.max(a.y, b.y);
      var x2 = Math.min(a.x + a.w, b.x + b.w), y2 = Math.min(a.y + a.h, b.y + b.h);
      return (x2 > x1 && y2 > y1) ? (x2 - x1) * (y2 - y1) : 0;
    }
    // 底部歌词区（歌词在底部）
    var lyricZone = { x: 0, y: 0.62, w: 1, h: 0.38 };
    var best = cand[0], bestCost = 1e9;
    for (var i = 0; i < cand.length; i++){
      var c = cand[i];
      var rect = { x: c.x, y: c.y, w: wFrac, h: s };
      var ovSub = box ? overlapArea(rect, box) : 0;
      var ovLy = overlapArea(rect, lyricZone);
      var cost = ovSub * 120 + ovLy * 40 + i * 0.015;
      if (cost < bestCost){ bestCost = cost; best = c; }
    }
    return { x: best.x, y: best.y, s: s };
  }

  function applyCoverDom(){
    var cb = document.getElementById('ukCoverBox'), body = bodyEl();
    if (!cb || !body) return;
    var show = U.active && U.showCover;
    cb.style.display = show ? 'block' : 'none';
    if (!show) return;
    var w = body.clientWidth || 800, h = body.clientHeight || 500;
    if (U.bgMode === 'fx'){
      var sF = 0.30, A = (w && h) ? (w / h) : 1.7;
      U.coverPos = { x: Math.max(0.03, 0.5 - (sF / A) / 2), y: 0.21, s: sF };
    }
    var side = Math.max(64, Math.min(h * 0.42, U.coverPos.s * h));
    cb.style.left = (U.bgMode === 'fx' ? Math.round((w - side) / 2) : Math.round(U.coverPos.x * w)) + 'px';
    cb.style.top = Math.round(U.coverPos.y * h) + 'px';
    cb.style.width = Math.round(side) + 'px';
    cb.style.height = Math.round(side) + 'px';
    var M = window.__bmMain;
    var it = (M && M.byKey && M.curKey) ? M.byKey.get(M.curKey) : null;
    var u = it ? String(it.cover || it.pic || '') : '';
    if (u.indexOf('//') === 0) u = 'https:' + u;
    var img = document.getElementById('ukCoverImg');
    if (img && u && img.getAttribute('src') !== u) img.src = u;
  }

  // 主窗口封面律动环小画布（仅在统一窗口内嵌可见时绘制；弹出独立窗口时由弹窗自己的 tick 画，绝不双跑）
  var ringSpec = new Uint8Array(128); /* W104：去 ringPhase 纯时间推进（呼吸） */
  function drawRingCanvas(cv){
    if (!cv) return;
    var w = cv.clientWidth || 150, h = cv.clientHeight || 150;
    if (cv.width !== Math.round(w) || cv.height !== Math.round(h)){ cv.width = Math.round(w); cv.height = Math.round(h); }
    var ctx = cv.getContext('2d');
    if (!ctx) return;
    ctx.clearRect(0, 0, cv.width, cv.height);
    var cx = cv.width / 2, cy = cv.height / 2;
    var R0 = Math.min(w, h) * 0.385;
    var N = 64;
    try{
      var b = window.__bmLyrBridge;
      if (b && b.fxAnalyserRef){ b.fxAnalyserRef.getByteFrequencyData(ringSpec); }
    }catch(e){}
    /* W104：K歌小环去呼吸 —— 原来靠 ringPhase 时间推进的旋转 + 正弦环境项 + 原始频谱平滑；
       改为静态几何/静态色相，只吃 ringBeat() 短促敲击包络，无拍点严格静置 */
    var _knock = 0;
    try{
      var _bx = window.__bmCoverFxW21;
      var _rb = (_bx && typeof _bx.ringBeat === 'function') ? _bx.ringBeat() : null;
      if (_rb && _rb.on) _knock = Math.min(1, Math.max(0, _rb.env || 0));
    }catch(_e){}
    for (var i = 0; i < N; i++){
      var a = (i / N) * Math.PI * 2 - Math.PI / 2;
      var bin = Math.floor(2 + (i / N) * 70);
      var v = ((ringSpec[bin] || 40) / 255) * _knock;
      var amb = 0.22 + 0.14 * Math.sin(i * 0.4);
      var amp = Math.max(1.5, (v * 0.8 + amb * 0.4 * _knock) * R0 * 0.38 * (0.35 + 0.65 * _knock) + 1.5 * _knock);
      var x0 = cx + Math.cos(a) * (R0 + 2), y0 = cy + Math.sin(a) * (R0 + 2);
      var x1 = cx + Math.cos(a) * (R0 + 2 + amp), y1 = cy + Math.sin(a) * (R0 + 2 + amp);
      var hue = (i * 3) % 360;
      ctx.strokeStyle = 'hsla(' + hue + ',88%,68%,.88)';
      ctx.lineWidth = Math.max(2, cv.width * 0.012);
      ctx.lineCap = 'round';
      ctx.beginPath(); ctx.moveTo(x0, y0); ctx.lineTo(x1, y1); ctx.stroke();
    }
  }

  setInterval(function(){
    if (U.active && !isDetached() && U.showCover && U.bgMode !== 'mv'){
      drawRingCanvas(document.getElementById('ukRingCanvas'));
    }
  }, 66);

  function captureSubtitleRegion(){
    if (!U.active || !U.autoAvoid || U.captureBusy) return Promise.resolve();
    var v = document.getElementById('mvVideo');
    if (!v || v.readyState < 2 || v.videoWidth < 64) return Promise.resolve();
    var M = window.__bmMain, key = String(M && M.curKey || '');
    var now = Date.now();
    if (U.lastCapKey === key && now - U.lastCapAt < 20000) return Promise.resolve();
    U.captureBusy = true;
    U.subStatus = '正在检测画面字幕…'; syncUiText();
    var frames = [];
    var shots = 0;
    function takeOne(){
      try{
        var ctx = capCanvas.getContext('2d');
        ctx.drawImage(v, 0, 0, capCanvas.width, capCanvas.height);
        frames.push(capCanvas.toDataURL('image/jpeg', 0.72));
      }catch(e){}
      shots++;
      if (shots < 4){ setTimeout(takeOne, 650); return; }
      finishCapture(frames, key, now);
    }
    takeOne();
    return Promise.resolve();
  }

  function finishCapture(frames, key, stamp){
    if (!frames.length){ U.captureBusy = false; U.subStatus = ''; syncUiText(); return; }
    fetch('/api/playmodes/subtitle_region', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: key, frames: frames })
    }).then(function(r){ return r.json(); }).then(function(j){
      U.captureBusy = false;
      if (j && j.ok){
        var reg = j.region || j;
        U.subRegion = reg;
        U.lastCapKey = key; U.lastCapAt = stamp || Date.now();
        var box = (reg && reg.has_subtitle && reg.box) ? reg.box : null;
        U.subStatus = box ? ('字幕位置：' + (reg.zone || '画面') + ' · 已避让') : '未检测到画面硬字幕';
        if (U.autoAvoid && U.bgMode !== 'fx'){
          var b = bodyEl();
          U.coverPos = computeCoverPlacement(box, b ? b.clientWidth : 900, b ? b.clientHeight : 520);
        }
        applyCoverDom();
      } else {
        U.subStatus = '字幕检测：' + ((j && j.error) || '稍后重试');
      }
      syncUiText();
    }).catch(function(){
      U.captureBusy = false; U.subStatus = ''; syncUiText();
    });
  }

  function scheduleCapture(ms){
    setTimeout(function(){ captureSubtitleRegion(); }, ms || 800);
  }

  function setBgMode(m){
    if (['mv','fxmv','fx'].indexOf(m) < 0) return;
    U.bgMode = m;
    try{ localStorage.setItem(LS_BG, m); }catch(e){}
    var b = bodyEl();
    var box = (m !== 'fx' && U.autoAvoid && U.subRegion && U.subRegion.has_subtitle) ? U.subRegion.box : null;
    U.coverPos = computeCoverPlacement(box, b ? b.clientWidth : 900, b ? b.clientHeight : 520);
    if (m !== 'fx' && U.active && U.autoAvoid){ scheduleCapture(500); }
    syncAll();
  }

  function setHsOn(on){
    U.hsOn = !!on;
    var P = window.BmPlayModes;
    if (U.hsOn){
      if (!U.savedAv){
        try{ U.prevAvOffset = window.__getAvOffset ? (Number(window.__getAvOffset()) || 0) : 0; }catch(e){ U.prevAvOffset = 0; }
        U.savedAv = true;
      }
      if (P && P.setUniKaraActive){ P.setUniKaraActive(true); P.setKaraDelay(U.delay, true); P.startKaraEngine(); }
      try{ if (window.__setAvOffset) window.__setAvOffset(U.delay); }catch(e){}
    } else {
      try{ if (P && P.stopKaraEngine) P.stopKaraEngine(); }catch(e){}
      if (P && P.setUniKaraActive){ P.setUniKaraActive(false); }
      if (U.savedAv){ try{ if (window.__setAvOffset) window.__setAvOffset(U.prevAvOffset); }catch(e){} U.savedAv = false; }
      else { try{ if (window.__setAvOffset) window.__setAvOffset(0); }catch(e){} }
    }
    syncUiText();
  }

  function setDelay(v){
    v = Math.max(0, Math.min(8, Math.round(v * 2) / 2));
    U.delay = v;
    var P = window.BmPlayModes;
    if (U.hsOn){
      if (P && P.setKaraDelay) P.setKaraDelay(v, true);
      try{ if (window.__setAvOffset) window.__setAvOffset(v); }catch(e){}
    }
    var dv = document.getElementById('ukDelayVal'); if (dv) dv.textContent = v.toFixed(1) + 's';
  }

  function pickSource(kind){
    var P = window.BmPlayModes;
    if (U.hsOn || kind === 'acc'){
      if (P && P.switchKaraSource){
        var ok = P.switchKaraSource(kind);
        if (!ok && kind === 'acc'){
          // 本地预产伴奏没有时，用原生 K 歌伴奏切换（B站伴奏/消音）
          var b = document.getElementById('btnKtvVocal'); if (b) b.click();
        }
        syncUiText(); return;
      }
    }
    if (kind === 'orig'){
      var a = document.getElementById('audio');
      var M = window.__bmMain, key = M && M.curKey;
      if (a && key){
        var t = a.currentTime || 0, paused = a.paused;
        a.src = '/api/audio/' + encodeURIComponent(key);
        a.addEventListener('loadedmetadata', function(){
          try{ a.currentTime = Math.min(t, (a.duration || t) - 0.1); }catch(e){}
          if (!paused){ var p = a.play(); if (p && p.catch) p.catch(function(){}); }
        }, { once: true });
      }
    }
    syncUiText();
  }

  function syncUiText(){
    var bar = document.getElementById('ukCtrlBar');
    if (bar){
      bar.querySelectorAll('[data-ukbg]').forEach(function(b){ b.classList.toggle('on', b.getAttribute('data-ukbg') === U.bgMode); });
      var cbtn = document.getElementById('ukCoverBtn'); if (cbtn) cbtn.classList.toggle('on', U.showCover);
      var abtn = document.getElementById('ukAvoidBtn'); if (abtn) abtn.classList.toggle('on', U.autoAvoid);
      var lbtn = document.getElementById('ukLyricBtn'); if (lbtn) lbtn.classList.toggle('on', U.lyricOn !== false);
      var hbtn = document.getElementById('ukHsBtn'); if (hbtn) hbtn.classList.toggle('on', U.hsOn);
      var dw = document.getElementById('ukDelayWrap'); if (dw) dw.style.opacity = U.hsOn ? '1' : '.55';
      var dv = document.getElementById('ukDelayVal'); if (dv) dv.textContent = U.delay.toFixed(1) + 's';
      var P = window.BmPlayModes;
      var ks = P && P.karaState ? P.karaState() : null;
      var ob = document.getElementById('ukOrigBtn'), ab = document.getElementById('ukAccBtn');
      var accOn = ks ? !!ks.preferAcc : false;
      if (ob) ob.classList.toggle('on', !accOn);
      if (ab) ab.classList.toggle('on', accOn);
      var sh = document.getElementById('ukSubHint'); if (sh) sh.textContent = U.subStatus || '';
    }
    refreshFxSelOptions();
  }

  function applyWinModeVisual(){
    var w = winEl();
    if (!w) return;
    w.classList.toggle('uk-active', U.active);
    w.classList.toggle('uk-bg-fx', U.active && U.bgMode === 'fx');
    if (U.active) w.classList.add('uk-mv-only-visual');
    var kt = document.getElementById('ktvLayer');
    if (kt){ if (U.active && U.lyricOn === false) kt.style.display = 'none'; else kt.style.removeProperty('display'); }
  }

  function syncAll(){
    ensureDom();
    applyWinModeVisual();
    syncGlEngine();
    applyCoverDom();
    syncUiText();
  }

  function activateUnified(){
    if (U.active && U.normalizedOnce) return;
    if (window.bmGlViz && window.bmGlViz.getManual) U._prevGlManual = window.bmGlViz.getManual();
    U.active = true;
    ensureDom();
    var win = winEl();
    if (win && !U.normalizedOnce){
      U.normalizedOnce = true;
      // 打开统一 K 歌窗口默认是独立可拖拽缩放的浮窗（非铺满大窗），用户可再点「大窗」或「全屏」或「独立窗口」
      if (win.classList.contains('max')){
        var maxB = document.getElementById('btnMvMax'); if (maxB) maxB.click();
      }
      var r = U.rect;
      var W = window.innerWidth || 1280, H = window.innerHeight || 800;
      if (!r || r.w < 320 || r.h < 220) r = { left: Math.round(W * 0.12), top: Math.round(H * 0.10), w: Math.min(1080, Math.round(W * 0.78)), h: Math.min(680, Math.round(H * 0.76)) };
      r.left = Math.max(4, Math.min(W - 120, r.left)); r.top = Math.max(4, Math.min(H - 80, r.top));
      win.style.left = Math.round(r.left) + 'px'; win.style.top = Math.round(r.top) + 'px';
      win.style.width = Math.round(r.w) + 'px'; win.style.height = Math.round(r.h) + 'px';
      try{ window.dispatchEvent(new Event('resize')); }catch(e){}
    }
    // 若正在播的歌来自 K 歌歌单且带预产本地音频，默认开启提前量引擎（不碰软件工作模式）
    if (!U.hsOn){
      try{
        var P = window.BmPlayModes, meta = P && P.getKaraMeta ? P.getKaraMeta() : null;
        if (meta && (meta.accUrl || meta.delay)){ U.delay = Number(meta.delay) || 3.5; setHsOn(true); }
      }catch(e){}
    }
    U.lastCapKey = '';
    syncAll();
    scheduleCapture(1400);
  }

  function deactivateUnified(){
    if (!U.active) return;
    if (window.bmGlViz && window.bmGlViz.setHostOverride) window.bmGlViz.setHostOverride(false);
    // 退出统一 K 歌窗：若 WebGL 是 K 歌临时拉起的（无主页手动选择），停掉并回收到 #fxStage，避免残留画布盖主页
    try{
      if (window.bmGlViz && !window.bmGlViz.getManual()){
        var gcD = document.getElementById('bmGlVizCanvas'), stD = document.getElementById('fxStage');
        if (window.bmGlViz.getState && window.bmGlViz.getState().active && window.bmGlViz.disable) window.bmGlViz.disable();
        if (gcD && stD && !stD.classList.contains('on')) stD.appendChild(gcD);
      }
      if (window.bmGlViz.setManual){
        var pvM = (U._prevGlManual !== undefined) ? U._prevGlManual : null;
        if (pvM !== null){ window.bmGlViz.setStyle(pvM, true); }
        else { window.bmGlViz.setStyle('off', true); window.bmGlViz.setManual(null); }
      }
    }catch(eD){}
    U.active = false;
    U.normalizedOnce = false;
    if (U.hsOn) setHsOn(false);
    window.__bmUniKaraPopActive = false;
    var win = winEl();
    if (win){ win.classList.remove('uk-active', 'uk-bg-fx'); }
    try{ var _kt = document.getElementById('ktvLayer'); if (_kt) _kt.style.removeProperty('display'); }catch(e){}
    syncGlEngine();
    applyCoverDom();
  }

  // 弹窗控制指令（所有状态只存在主窗口这一份，弹窗只是纯渲染视图）
  function handleCmd(msg){
    if (!msg) return;
    if (msg.key === 'bgCycle'){
      var order = ['mv', 'fxmv', 'fx'];
      setBgMode(order[(order.indexOf(U.bgMode) + 1) % order.length]);
    } else if (msg.key === 'bgMode') setBgMode(String(msg.val));
    else if (msg.key === 'hsOn') setHsOn(!U.hsOn);
    else if (msg.key === 'src') pickSource(String(msg.val));
    else if (msg.key === 'delay') setDelay(Number(msg.val) || 0);
    else if (msg.key === 'fx'){
      var gl = window.bmGlViz;
      if (gl){
        var styles = gl.STYLES, cur = gl.getState().currentStyle;
        var nx = styles[(styles.indexOf(cur) + 1) % styles.length];
        applyFxChoice(nx);
      }
    } else if (msg.key === 'cover'){ U.showCover = !U.showCover; syncAll(); }
    setTimeout(function(){
      try{ if (window.ktvPopChanRef) window.ktvPopChanRef.postMessage({}); }catch(e){}
    }, 60);
  }

  // 给弹窗广播用的精简状态（纯数据，全部由唯一状态源生成）
  function getPopState(){
    return {
      bgMode: U.bgMode,
      showCover: U.showCover,
      coverPos: U.coverPos,
      hsOn: U.hsOn,
      delay: U.hsOn ? U.delay : 0,
      fxStyle: (window.bmGlViz ? window.bmGlViz.getState().currentStyle : 'gl_nebula'),
      subStatus: U.subStatus
    };
  }

  setInterval(function(){
    var open = isUniOpen();
    if (open && !U.wasActive){
      U.wasActive = true;
      // 等原生 enterMv 完成后套统一窗口形态
      setTimeout(activateUnified, 40);
    } else if (!open && U.wasActive){
      U.wasActive = false;
      deactivateUnified();
    }
    // 弹出独立窗口活跃期间：标记供唯一 GL 循环持续供帧，并暂停内嵌封面环小画布绘制
    var det = isDetached();
    window.__bmUniKaraPopActive = !!(U.active && det);
    if (open){
      applyWinModeVisual();
      if (U.active && U.bgMode !== 'mv') syncGlEngine();
      if (U.autoAvoid) captureSubtitleRegion();
    }
  }, 500);

  // 「一键精选/其他脚本」或主按钮 K歌入口统一：任何进入 #mvWin KTV 的入口都会走上面的状态同步
  var topKaraBtn = document.getElementById('pmOpenUnifiedKaraBtn');
  if (topKaraBtn) topKaraBtn.addEventListener('click', function(){
    var btnK = document.getElementById('btnKtv');
    if (btnK){ btnK.click(); }
    else { var bmv = document.getElementById('btnMv'); if (bmv) bmv.click(); }
  });

  window.__bmUniKara = {
    open: function(){
      var btnK = document.getElementById('btnKtv');
      if (btnK) btnK.click();
      setTimeout(activateUnified, 120);
    },
    close: function(){
      var b = document.getElementById('btnMvClose'); if (b) b.click();
    },
    setBgMode: setBgMode,
    setHsOn: setHsOn,
    setDelay: setDelay,
    pickSource: pickSource,
    getState: function(){
      return { bgMode: U.bgMode, hsOn: U.hsOn, delay: U.delay, autoAvoid: U.autoAvoid, showCover: U.showCover, active: U.active, coverPos: U.coverPos, subRegion: U.subRegion, subStatus: U.subStatus };
    },
    setCoverPosForTest: function(p){ U.coverPos = p; applyCoverDom(); },
    handleCmd: handleCmd,
    getPopState: getPopState
  };
})();
