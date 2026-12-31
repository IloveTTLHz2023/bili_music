
(function(){
  if (window.__bmW1RateFsInit) return;
  window.__bmW1RateFsInit = true;

  function $(id){ return document.getElementById(id); }
  function setTxt(el, s){
    if (!el) return;
    s = String(s);
    if (el.textContent !== s) el.textContent = s;
  }
  function setCls(el, cls, on){
    if (!el) return;
    on = !!on;
    if (el.classList.contains(cls) !== on) el.classList.toggle(cls, on);
  }
  function setVal(el, v){
    if (!el) return;
    v = String(v);
    if (el.value !== v) el.value = v;
  }
  function setTitle(el, t){
    if (!el) return;
    t = String(t);
    if (el.title !== t) el.title = t;
  }
  function fireRange(r, alsoChange){
    try { r.dispatchEvent(new Event('input', { bubbles: true })); } catch(e){}
    if (alsoChange) { try { r.dispatchEvent(new Event('change', { bubbles: true })); } catch(e){} }
  }
  function paintFill(r){
    if (!r || r.type !== 'range') return;
    var min = parseFloat(r.min), max = parseFloat(r.max), v = parseFloat(r.value);
    if (!isFinite(min) || !isFinite(max) || max <= min || !isFinite(v)) return;
    var pct = Math.max(0, Math.min(100, (v - min) / (max - min) * 100));
    var s = (Math.round(pct * 10) / 10) + '%';
    if (r.style.getPropertyValue('--p') !== s) r.style.setProperty('--p', s);
  }

  // ==================== A. 唯一底栏内联倍速模块 #pbRateMod ====================
  var rateMod = null, pillEl = null, dirBtn = null, rngEl = null, valEl = null, resetBtn = null, pitchBtn = null;
  var chipBtns = [];
  var pinned = false, dragging = false, leaveTimer = 0, clampRaf = 0;

  function tempoApi(){ return window.__bmTempo || null; }

  function getSpeedSafe(){
    var api = tempoApi();
    if (api && api.getState) { try { var st = api.getState(); return Number(st.speed) || 1; } catch(e){} }
    var a = $('audio');
    return (a && isFinite(a.playbackRate) && a.playbackRate > 0) ? a.playbackRate : 1;
  }
  function setSpeedSafe(r){
    r = Number(r);
    if (!isFinite(r)) return;
    r = Math.max(0.25, Math.min(3, Math.round(r * 100) / 100));
    var api = tempoApi();
    if (api && api.setSpeed) { try { api.setSpeed(r); } catch(e){} }
    else { var a = $('audio'); if (a) { try { a.playbackRate = r; a.defaultPlaybackRate = r; } catch(e){} } try { localStorage.setItem('bm_tempo_rate', String(r)); } catch(e){} }
  }
  function setReverseSafe(on){
    var api = tempoApi();
    if (api && api.setReverse) { try { api.setReverse(!!on); } catch(e){} }
  }
  function isReverseSafe(){
    var api = tempoApi();
    if (api && api.getState) { try { var st = api.getState(); return !!(st && st.reverse); } catch(e){} }
    return false;
  }
  function isPitchKeep(){
    try { return localStorage.getItem('bm_tempo_pitch') !== '0'; } catch(e){ return true; }
  }

  function isRateOpen(){ return !!(rateMod && rateMod.classList.contains('pm-open')); }

  function clampBodyHoriz(){
    if (!rateMod || !isRateOpen()) return;
    var body = rateMod.querySelector('.prm-body');
    if (!body) return;
    body.style.marginLeft = '';
    var r = body.getBoundingClientRect();
    if (!r.width) return;
    var vw = window.innerWidth || 1920, d = 0;
    if (r.left < 8) d = 8 - r.left;
    else if (r.right > vw - 8) d = (vw - 8) - r.right;
    if (Math.abs(d) >= 1) body.style.marginLeft = Math.round(d) + 'px';
  }

  function setRateOpen(v){
    if (!rateMod) return;
    v = !!v;
    if (isRateOpen() === v) return;
    if (!v) { clearTimeout(leaveTimer); if (rateMod.style) { var b0 = rateMod.querySelector('.prm-body'); if (b0 && b0.style.marginLeft) b0.style.marginLeft = ''; } }
    setCls(rateMod, 'pm-open', v);
    if (v) {
      if (clampRaf) cancelAnimationFrame(clampRaf);
      clampRaf = requestAnimationFrame(clampBodyHoriz);
    }
  }

  function fmtShortSpeed(sp){
    return String(Math.round((Number(sp) || 1) * 100) / 100) + 'x';
  }

  function syncRateUI(){
    if (!rateMod) return;
    var sp = getSpeedSafe(), rev = isReverseSafe();
    var active = Math.abs(sp - 1) > 0.004 || rev;
    setCls(rateMod, 'pm-active', active);
    setTxt(pillEl, (rev ? '↺ ' : '') + fmtShortSpeed(sp));
    setTitle(pillEl, '当前倍速 ' + sp.toFixed(2) + 'x' + (rev ? '（倒放）' : '（正放）') + '：鼠标移上展开调速条；单击快速循环切换常用倍速');
    setTxt(dirBtn, rev ? '倒放' : '正放');
    setCls(dirBtn, 'rev', rev);
    setTitle(dirBtn, rev ? '当前为倒放（反向），点击切回正放' : '当前为正放，点击切换为倒放（反向播放）');
    setTxt(valEl, sp.toFixed(2) + 'x');
    if (!dragging && document.activeElement !== rngEl) setVal(rngEl, String(sp));
    paintFill(rngEl);
    for (var i = 0; i < chipBtns.length; i++){
      var c = chipBtns[i];
      setCls(c, 'on', Math.abs(Number(c.getAttribute('data-r')) - sp) < 0.02);
    }
    var pk = isPitchKeep();
    setCls(pitchBtn, 'on', pk);
    setTxt(pitchBtn, pk ? '保调' : '变调');
  }

  function scheduleRateClose(ms){
    clearTimeout(leaveTimer);
    leaveTimer = setTimeout(function(){
      if (!pinned && !dragging && rateMod && !rateMod.matches(':hover')) setRateOpen(false);
    }, ms || 320);
  }

  function buildRateModule(){
    var ctrls = document.querySelector('.playerbar .pb-controls');
    if (!ctrls) return false;
    var existing = $('pbRateMod');
    if (existing && existing.getAttribute('data-bm-w1-rate') === '1' && existing.parentNode === ctrls){
      rateMod = existing;
      return true;
    }

    var mod = document.createElement('div');
    mod.id = 'pbRateMod';
    mod.className = 'pb-rate-mod';
    mod.setAttribute('data-bm-w1-rate', '1');
    // 一次性建好内部结构，之后永不 innerHTML 重建，仅按数值变化做最小增量更新
    mod.innerHTML =
      '<button type="button" class="prm-pill" id="pbRatePill">1x</button>' +
      '<div class="prm-body" role="group" aria-label="播放速度与正反调节">' +
        '<div class="prm-row prm-row-main">' +
          '<button type="button" class="prm-dir" id="pbRateDir" title="切换正放 / 倒放">正放</button>' +
          '<input type="range" id="pbRateSlider" data-bm-num-done="1" min="0.25" max="3" step="0.05" value="1" aria-label="播放倍速滑块" title="拖动精细调节播放速度（0.25x ~ 3.0x）">' +
          '<span class="prm-val" id="pbRateVal">1.00x</span>' +
          '<button type="button" class="prm-reset" id="pbRateReset" title="恢复默认播放速度（1.0x 正放、恢复保调）">恢复默认</button>' +
        '</div>' +
        '<div class="prm-row prm-row-sub">' +
          '<div class="prm-chips">' +
            '<button type="button" data-r="0.5" title="0.5 倍速">0.5</button>' +
            '<button type="button" data-r="0.75" title="0.75 倍速">0.75</button>' +
            '<button type="button" data-r="1" title="1.0 原速">1x</button>' +
            '<button type="button" data-r="1.25" title="1.25 倍速">1.25</button>' +
            '<button type="button" data-r="1.5" title="1.5 倍速">1.5</button>' +
            '<button type="button" data-r="2" title="2 倍速">2</button>' +
          '</div>' +
          '<button type="button" class="prm-pitch on" id="pbRatePitch" title="开启：正放变速不改变音调；关闭：变速伴随升降调">保调</button>' +
        '</div>' +
      '</div>';

    // 原子替换旧 #pbRateMod：旧脚本闭包内持有的引用全部成为脱离文档的死节点，
    // 其 300ms setInterval / mouseenter / mouseleave / 事件回调再也不会改动页面上任何可见 DOM。
    if (existing && existing.parentNode){
      existing.parentNode.replaceChild(mod, existing);
    } else {
      var rep = $('btnRepeat');
      if (rep && rep.nextSibling) ctrls.insertBefore(mod, rep.nextSibling);
      else ctrls.appendChild(mod);
    }

    ['btnQRev', 'btnQRate'].forEach(function(id){ var e = $(id); if (e && e.parentNode) e.parentNode.removeChild(e); });

    rateMod = mod;
    pillEl = $('pbRatePill');
    dirBtn = $('pbRateDir');
    rngEl = $('pbRateSlider');
    valEl = $('pbRateVal');
    resetBtn = $('pbRateReset');
    pitchBtn = $('pbRatePitch');
    chipBtns = Array.prototype.slice.call(mod.querySelectorAll('.prm-chips button'));
    if (rngEl) rngEl.setAttribute('data-bm-num-done', '1');

    mod.addEventListener('mouseenter', function(){
      clearTimeout(leaveTimer);
      setRateOpen(true);
    });
    mod.addEventListener('mouseleave', function(){
      scheduleRateClose(320);
    });
    mod.addEventListener('focusin', function(){
      clearTimeout(leaveTimer);
      if (mod.contains(document.activeElement)) setRateOpen(true);
    });

    pillEl.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      var cur = getSpeedSafe();
      var steps = [1, 1.25, 1.5, 2, 0.75, 0.5];
      var next = 1.25;
      for (var i = 0; i < steps.length; i++){
        if (Math.abs(steps[i] - cur) < 0.03) { next = steps[(i + 1) % steps.length]; break; }
      }
      setSpeedSafe(next);
      clearTimeout(leaveTimer);
      setRateOpen(true);
      syncRateUI();
      try { pillEl.blur(); } catch(err){}
    });

    dirBtn.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      setReverseSafe(!isReverseSafe());
      setRateOpen(true);
      syncRateUI();
      setTimeout(syncRateUI, 80);
      setTimeout(syncRateUI, 360);
      try { dirBtn.blur(); } catch(err){}
    });

    chipBtns.forEach(function(c){
      c.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        setSpeedSafe(Number(c.getAttribute('data-r')) || 1);
        setRateOpen(true);
        syncRateUI();
        try { c.blur(); } catch(err){}
      });
    });

    resetBtn.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      setSpeedSafe(1);
      if (isReverseSafe()) setReverseSafe(false);
      if (!isPitchKeep()) {
        var pb = $('btnTempoPitch');
        if (pb) { try { pb.click(); } catch(err){} }
        else { try { localStorage.setItem('bm_tempo_pitch', '1'); } catch(err){} }
      }
      if (rngEl) { rngEl.value = '1'; paintFill(rngEl); }
      setRateOpen(true);
      syncRateUI();
      setTimeout(syncRateUI, 60);
      try { resetBtn.blur(); } catch(err){}
    });

    pitchBtn.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      var pb = $('btnTempoPitch');
      if (pb) { try { pb.click(); } catch(err){} }
      else {
        var np = !isPitchKeep();
        try { localStorage.setItem('bm_tempo_pitch', np ? '1' : '0'); } catch(err){}
        var a = $('audio');
        if (a) { try { a.preservesPitch = np; a.webkitPreservesPitch = np; } catch(err){} }
      }
      syncRateUI();
      try { pitchBtn.blur(); } catch(err){}
    });

    rngEl.addEventListener('pointerdown', function(){
      dragging = true;
      clearTimeout(leaveTimer);
    });
    rngEl.addEventListener('input', function(){
      setSpeedSafe(parseFloat(rngEl.value));
      paintFill(rngEl);
      setTxt(valEl, (parseFloat(rngEl.value) || 1).toFixed(2) + 'x');
      setTxt(pillEl, (isReverseSafe() ? '↺ ' : '') + fmtShortSpeed(parseFloat(rngEl.value) || 1));
    });
    window.addEventListener('pointerup', function(){
      if (!dragging) return;
      dragging = false;
      syncRateUI();
      if (rateMod && !rateMod.matches(':hover')) scheduleRateClose(360);
    });
    rngEl.addEventListener('change', function(){
      setSpeedSafe(parseFloat(rngEl.value));
      paintFill(rngEl);
    });

    var a = $('audio');
    if (a && !a.__bmW1RateBound){
      a.__bmW1RateBound = true;
      a.addEventListener('ratechange', function(){ if (!dragging) syncRateUI(); });
    }

    // 点击模块外部时收起（解除钉住）
    document.addEventListener('click', function(e){
      if (!rateMod) return;
      var t = e.target;
      if (t && t.closest && (t.closest('#pbRateMod') || t.closest('#btnTempoTop'))) return;
      if (pinned || isRateOpen()) { pinned = false; setRateOpen(false); }
    }, false);

    window.addEventListener('resize', function(){ if (isRateOpen()) clampBodyHoriz(); });

    syncRateUI();
    return true;
  }

  // 捕获阶段在 window 拦截 #btnTempoTop：不再触发 #bmTempoBar / S.barOpen，只钉住/展开底栏 #pbRateMod
  window.addEventListener('click', function(e){
    var t = e.target;
    if (!t || !t.closest || !t.closest('#btnTempoTop')) return;
    e.preventDefault();
    e.stopPropagation();
    if (!rateMod) buildRateModule();
    // 未展开 -> 钉住展开；已展开 -> 收起并解除钉住
    if (isRateOpen()) { pinned = false; setRateOpen(false); }
    else { pinned = true; setRateOpen(true); }
    syncRateUI();
  }, true);

  // 旧面板 class 与 S.barOpen 兜底封死（仅在状态异常时写一次，绝不与定时器互相覆盖 style）
  function suppressLegacyTempoUI(){
    var bar = $('bmTempoBar');
    if (bar){
      if (!bar.classList.contains('hidden') || bar.classList.contains('pm-hover-mode')){
        bar.classList.remove('pm-hover-mode');
        bar.classList.add('hidden');
      }
    }
    var bp = $('bmTempoPill');
    if (bp && bp.classList.contains('show')) bp.classList.remove('show');
    var q1 = $('btnQRev'), q2 = $('btnQRate');
    if (q1 && q1.parentNode) q1.parentNode.removeChild(q1);
    if (q2 && q2.parentNode) q2.parentNode.removeChild(q2);
  }

  (function guardLegacyTempo(){
    ['bmTempoBar', 'bmTempoPill'].forEach(function(id){
      var el = $(id);
      if (el && !el.__bmW1Guarded){
        el.__bmW1Guarded = true;
        try {
          var mo = new MutationObserver(function(){ suppressLegacyTempoUI(); });
          mo.observe(el, { attributes: true, attributeFilter: ['class'] });
        } catch(e){}
      }
    });
    suppressLegacyTempoUI();
    try {
      if (window.__bmTempo && window.__bmTempo.getState && window.__bmTempo.getState().barOpen){
        var cb = $('btnTempoClose');
        if (cb) cb.click();
      }
    } catch(e){}
  })();
  setInterval(guardLegacyTempoSafe, 700);
  function guardLegacyTempoSafe(){
    try {
      suppressLegacyTempoUI();
      if (window.__bmTempo && window.__bmTempo.getState && window.__bmTempo.getState().barOpen){
        var cb = $('btnTempoClose');
        if (cb) cb.click();
      }
    } catch(e){}
  }

  // ==================== B. 滑条实时应用保障 + 「恢复默认」精确恢复 ====================
  var PA_DEFAULTS = { cardBg: 100, lyrBg: 100, btnOp: 100, lyrOp: 100, cardBlur: 0, bgBlur: 0 };
  var LRNG_DEFAULTS = { mvBlur: 0, mvAlpha: 90, bgFxAlpha: 70, ringLen: 34 };

  // 捕获阶段同步维护滑轨填色百分比 --p（即使外层 stopPropagation 也不影响视觉反馈）
  document.addEventListener('input', function(e){
    var t = e.target;
    if (!t || t.tagName !== 'INPUT' || t.type !== 'range') return;
    paintFill(t);
    // 透明度面板滑条兜底：若原生 input 处理器被拦截导致引擎状态未更新，则微任务内补应用
    var paKey = t.getAttribute && t.getAttribute('data-pa');
    if (paKey && window.__bmCardAlpha && window.__bmCardAlpha.get){
      var want = parseFloat(t.value);
      if (!isFinite(want)) return;
      setTimeout(function(){
        try {
          var cur = Number(window.__bmCardAlpha.get()[paKey]);
          if (Math.abs(cur - want) > 0.001) window.__bmCardAlpha.set((function(){ var o = {}; o[paKey] = want; return o; })());
          var lbl = t.parentElement && t.parentElement.querySelector('.pa-val');
          var mx = (paKey === 'cardBlur' || paKey === 'bgBlur') ? 40 : 100;
          var applied = Math.max(0, Math.min(mx, Math.round(want)));
          if (lbl && lbl.textContent !== (paKey === 'cardBlur' || paKey === 'bgBlur' ? applied + 'px' : applied + '%')) {
            lbl.textContent = paKey === 'cardBlur' || paKey === 'bgBlur' ? applied + 'px' : applied + '%';
          }
          if (t.value !== String(applied)) t.value = String(applied);
        } catch(err){}
      }, 0);
    }
  }, true);

  function refreshRowWidgets(r){
    if (!r) return;
    paintFill(r);
    try { if (typeof r.__bmBoxSync === 'function') r.__bmBoxSync(); } catch(e){}
  }

  function isKtvHost(){
    try { return !!(window.__bmLyrBridge && window.__bmLyrBridge.isKtvHost && window.__bmLyrBridge.isKtvHost()); } catch(e){ return false; }
  }

  function resetCoverSizeDefault(){
    var def = { auto: true, fs: 280 };
    try { localStorage.setItem('bm_fx_cover_sz', JSON.stringify(def)); } catch(e){}
    try {
      var b = window.__bmLyrBridge;
      if (b && b.fx){
        b.fx.coverFs = 280; b.fx.coverAuto = true;
        if (b.LS && b.LS.set) b.LS.set('fx_lyr_cfg', b.fx);
      }
    } catch(e){}
    var r = $('fltCoverFs'), valEl = $('fltCoverFsV'), autoBtn = $('fltCoverAuto');
    if (r) setVal(r, '280');
    if (valEl) setTxt(valEl, '自动');
    if (autoBtn) { setTxt(autoBtn, '自动大小：开'); setCls(autoBtn, 'on', true); }
    try { if (window.__bmFitFxCover) window.__bmFitFxCover(); } catch(e){}
  }

  function resetLcpFontDefault(which){
    var box = $('lyricBox');
    var b = window.__bmLyrBridge;
    var LS = b && b.LS;
    if (!LS) return;
    if (which === 'cur') LS.set('lyr_main_fs_ov', 0);
    else LS.set('lyr_sub_ratio', 0.74);
    var c = b.fx || { fs: 38 };
    var defCur = Math.max(15, Math.min(40, Math.round(Number(c.fs || 38) * 0.52 * 10) / 10));
    var curSize, ratio;
    if (which === 'cur') {
      curSize = defCur;
      ratio = Math.max(0.2, Math.min(1.5, Number(LS.get('lyr_sub_ratio', 0.74)) || 0.74));
    } else {
      var curCss = parseFloat(box ? getComputedStyle(box).getPropertyValue('--lyr-main-cur') : '') || defCur;
      curSize = curCss;
      ratio = 0.74;
    }
    var nextSize = Math.round(curSize * ratio * 10) / 10;
    if (box) {
      box.style.setProperty('--lyr-sub-tf', String(ratio));
      box.style.setProperty('--lyr-main-cur', curSize + 'px');
      box.style.setProperty('--lyr-main-next', nextSize + 'px');
    }
    var cr = $('lcpCurFs'), nr = $('lcpNextFs');
    if (cr) { setVal(cr, String(curSize)); refreshRowWidgets(cr); }
    if (nr) { setVal(nr, String(nextSize)); refreshRowWidgets(nr); }
    var cbv = $('lcpCurFsV'), nbv = $('lcpNextFsV');
    if (cbv) setTxt(cbv, (Math.round(curSize * 10) / 10) + 'px');
    if (nbv) setTxt(nbv, (Math.round(nextSize * 10) / 10) + 'px');
  }

  // window 捕获阶段统一处理「↺ 恢复默认」按钮：
  // 在到达原 bDef（其 defVal 可能错为 0 或旧静态值）之前拦截，并通过控件原生 input 通路写回引擎与持久化。
  window.addEventListener('click', function(e){
    var t = e.target;
    if (!t || !t.closest) return;
    var bDef = t.closest('.bm-num-def');
    if (!bDef) return;

    // 1) 透明度面板 ↺：原生 HTML 无 value 属性导致旧逻辑恢复成 0%，这里精确恢复默认 100/14/16
    if (bDef.closest('#bmCardAlphaPop')) {
      var rowP = bDef.closest('.pa-row') || bDef.parentElement;
      var rp = rowP ? rowP.querySelector('input[data-pa]') : null;
      if (rp) {
        var pk = rp.getAttribute('data-pa');
        if (PA_DEFAULTS[pk] != null) {
          e.preventDefault(); e.stopPropagation();
          rp.value = String(PA_DEFAULTS[pk]);
          fireRange(rp, true);
          if (window.__bmCardAlpha && window.__bmCardAlpha.set){
            try { var patch = {}; patch[pk] = PA_DEFAULTS[pk]; window.__bmCardAlpha.set(patch); } catch(err){}
          }
          refreshRowWidgets(rp);
        }
      }
      return;
    }

    // 2) 唱片直径 ↺：恢复「自动大小：开」与默认 280（并写持久化，600ms 同步定时器不会还原）
    var rowF = bDef.closest('.flt-row');
    if (rowF) {
      var rf = rowF.querySelector('input[type="range"]');
      if (rf && rf.id === 'fltCoverFs') {
        e.preventDefault(); e.stopPropagation();
        resetCoverSizeDefault();
        refreshRowWidgets(rf);
        return;
      }
      // 3) 字号滑块 ↺：与面板主「恢复默认」的默认预设对齐（fxs 44/24/22，ktv 44/22/24），不再回落到陈旧 38/17
      if (rf && (rf.id === 'fltFs' || rf.id === 'fltNextFs' || rf.id === 'fltTitleFs')) {
        var ktv = isKtvHost();
        var defFs = rf.id === 'fltFs' ? 44 : (rf.id === 'fltNextFs' ? (ktv ? 22 : 24) : (ktv ? 24 : 22));
        e.preventDefault(); e.stopPropagation();
        rf.value = String(defFs);
        fireRange(rf, true);
        refreshRowWidgets(rf);
        return;
      }
    }

    // 4) 主界面歌词快捷菜单（字号大小调整）↺：清掉固定 px 覆盖、恢复默认自动比例，而不是写入固定值
    if (bDef.closest('#lyricCatPop')) {
      var rowL = bDef.closest('.lcp-row') || bDef.parentElement;
      var rl = rowL ? rowL.querySelector('input[type="range"]') : null;
      if (rl && (rl.id === 'lcpCurFs' || rl.id === 'lcpNextFs')) {
        e.preventDefault(); e.stopPropagation();
        resetLcpFontDefault(rl.id === 'lcpCurFs' ? 'cur' : 'next');
        return;
      }
    }

    // 5) 画面图层外观滑块 ↺：与「恢复默认特效」预设保持一致（原 HTML 静态 value 不准，如 mvBlur=28）
    var rowLy = bDef.closest('.lyr-subrow');
    if (rowLy) {
      var rly = rowLy.querySelector('input[data-lrng]');
      if (rly) {
        var lk = rly.getAttribute('data-lrng');
        if (LRNG_DEFAULTS[lk] != null) {
          e.preventDefault(); e.stopPropagation();
          rly.value = String(LRNG_DEFAULTS[lk]);
          fireRange(rly, true);
          refreshRowWidgets(rly);
          return;
        }
      }
    }
  }, true);

  // 全屏歌词调节面板「恢复默认」（#fltReset）：
  // 不阻止原处理器（保留歌词开关状态、配色/描边/布局等原恢复逻辑），随后立即补齐它漏掉的子项并刷新全部控件显示。
  function completeFltPanelReset(){
    var p = $('fxsLyrTools');
    if (!p) return;
    var extra = [
      ['fltInnerStroke', '0'],
      ['fltAnimDur', '440'],
      ['fltAnimFx', '60'],
      ['fltBeatStr', '35']
    ];
    extra.forEach(function(pair){
      var r = $(pair[0]);
      if (!r) return;
      if (Number(r.value) !== Number(pair[1]) || pair[0] === 'fltInnerStroke') {
        r.value = pair[1];
        fireRange(r, true);
      }
      refreshRowWidgets(r);
    });
    resetCoverSizeDefault();
    try {
      var b = window.__bmLyrBridge;
      if (b && b.applyStyle) b.applyStyle(true);
    } catch(e){}
    try { if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); } catch(e){}
    p.querySelectorAll('input[type="range"]').forEach(function(r){ refreshRowWidgets(r); });
  }

  // 注意：#fltReset 的原生 click 处理器调用了 e.stopPropagation()，冒泡阶段永远收不到，
  // 因此这里必须挂在捕获阶段，才能在其后补齐原生逻辑漏掉的子项（内描边/动效/律动/封面）。
  document.addEventListener('click', function(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('#fltReset')) {
      setTimeout(completeFltPanelReset, 0);
      setTimeout(function(){
        // 二次轻量校验：确保滑块数值与徽标同步一致（只补不同步项，不重复触发事件/提示）
        var p = $('fxsLyrTools');
        if (!p) return;
        p.querySelectorAll('input[type="range"]').forEach(function(r){ refreshRowWidgets(r); });
      }, 220);
    }
  }, true);

  // 打开画面/外观/透明度面板时主动重绘一次滑轨填色与滑块值（仅按差异写入）
  document.addEventListener('click', function(e){
    var t = e.target;
    if (!t || !t.closest) return;
    if (t.closest('#btnLook, #btnThemeBtn, #btnFontBtn, #bmAlphaBtn, #btnStageLyrToolsBtn, #btnFxBlurPop, .lf-cat')) {
      setTimeout(function(){
        var sels = ['#lookPop input[type="range"]', '#themePop input[type="range"]', '#fontSetPop input[type="range"]',
                    '#bmCardAlphaPop input[type="range"]', '#fxsLyrTools input[type="range"]', '#lyricCatPop input[type="range"]'];
        sels.forEach(function(sel){
          document.querySelectorAll(sel).forEach(function(r){ refreshRowWidgets(r); });
        });
      }, 60);
    }
  }, false);

  // 轻量低频填色对齐（仅在 --p 数值变化时写 style，不触发任何无谓重绘）
  setInterval(function(){
    var sels = '#pbRateSlider, #lookPop input[type="range"], #themePop input[type="range"], #fontSetPop input[type="range"], #bmCardAlphaPop input[type="range"], #fxsLyrTools input[type="range"], #fxBlurPop input[type="range"], #lyricCatPop input[type="range"]';
    try {
      var all = document.querySelectorAll(sels);
      for (var i = 0; i < all.length; i++) paintFill(all[i]);
    } catch(e){}
  }, 700);

  // 启动：确保 #pbRateMod 立即就位（兼容脚本执行时序）
  if (!buildRateModule()){
    var tries = 0;
    var bootTimer = setInterval(function(){
      tries++;
      if (buildRateModule() || tries > 30) clearInterval(bootTimer);
    }, 200);
  }
})();
