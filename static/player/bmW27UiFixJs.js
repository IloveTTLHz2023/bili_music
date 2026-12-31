
(function(){
  if (window.__bmW27UiFixInit) return;
  window.__bmW27UiFixInit = true;

  var lock = false, bridgeReady = false;
  var lastW1A = null, lastW1B = null, lastSkA = null, lastSkB = null;

  function $(id){ return document.getElementById(id); }
  function clamp(v, a, b){
    v = Number(v);
    if (!isFinite(v)) v = a;
    return Math.max(a, Math.min(b, v));
  }
  function w1Api(){ return window.__bmW1Alpha || null; }
  function uiApi(){ return window.__bmCardsUIW24 || null; }
  function flushPrefs(){
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(_e1){}
    try{ if (typeof window.__bmFlushUiPrefs === 'function') window.__bmFlushUiPrefs(); }catch(_e2){}
  }
  function bodyZoom(){
    try{ var z = parseFloat(document.body && document.body.style && document.body.style.zoom); if (isFinite(z) && z > 0.2) return z; }catch(_e){}
    return 1;
  }
  function setIfDiff(el, prop, val){
    if (!el || !el.style) return;
    try{ if (el.style.getPropertyValue(prop) !== val) el.style.setProperty(prop, val); }catch(_e){}
  }

  /* ================= 1) 单一透明度合成桥：W1 与 W24 按最近输入源单向同步，双向事件互斥防回环 ================= */
  function readSkEff(api){
    try{
      var sk = api.getSkin() || {}, m = clamp(sk.master, 0, 100) / 100;
      return { sk: sk, m: m, a: sk.ghost ? 0 : clamp(sk.alpha, 0, 1) * m, b: sk.ghost ? 0 : clamp(sk.blur, 0, 40) * m };
    }catch(_e){ return null; }
  }

  window.addEventListener('bm-w1-alpha-applied', function(ev){
    if (!bridgeReady || lock) return;
    var d = (ev && ev.detail) || {};
    var ca = Number(d.cardBg), cb = Number(d.cardBlur);
    if (!isFinite(ca)) return;
    var aCh = (lastW1A == null || Math.abs(ca - lastW1A) > 0.05);
    var bCh = (lastW1B == null || Math.abs(cb - lastW1B) > 0.05);
    lastW1A = ca;
    if (isFinite(cb)) lastW1B = cb;
    if (!aCh && !bCh){ syncVisUi(); return; }

    var api = uiApi();
    if (!api || !api.getSkin || !api.setSkin){ syncVisUi(); return; }
    lock = true;
    try{
      var info = readSkEff(api);
      if (info && !info.sk.ghost){
        var m = info.m, patch = {};
        if (aCh){
          /* W29：只同步 W24 alpha 滑条比例本身，绝不改写用户 master（总强度），杜绝跨模块反写回弹 */
          patch.alpha = clamp(ca / 100, 0, 1);
        }
        if (bCh && isFinite(cb)){
          var cbCl = clamp(cb, 0, 40);
          patch.blur = m > 0.001 ? Math.min(40, cbCl / m) : 0;
        }
        if (Object.keys(patch).length) api.setSkin(patch, { fromInput: false });
        var after = readSkEff(api);
        if (after){ lastSkA = after.a; lastSkB = after.b; }
      }
    }catch(_e){} finally { lock = false; }
    syncVisUi();
  });

  window.addEventListener('bm-w24-skin-applied', function(ev){
    if (!bridgeReady || lock) return;
    var d = (ev && ev.detail) || {};
    var ea = Number(d.alphaEff), eb = Number(d.blurEff);
    if (!isFinite(ea)) return;
    var aCh = (lastSkA == null || Math.abs(ea - lastSkA) > 0.0015);
    var bCh = (lastSkB == null || Math.abs(eb - lastSkB) > 0.05);
    lastSkA = ea;
    if (isFinite(eb)) lastSkB = eb;
    if (d.ghost || (!aCh && !bCh)){ syncVisUi(); return; }

    var w = w1Api();
    if (!w || !w.set || !w.get){ syncVisUi(); return; }
    lock = true;
    try{
      var cur = w.get() || {}, patch = {};
      if (aCh){
        var skRaw = (api && api.getSkin) ? (api.getSkin() || {}) : {};
        var aRaw = isFinite(Number(skRaw.alpha)) ? Number(skRaw.alpha) : ea;
        var target = clamp(Math.round(aRaw * 100), 0, 100);
        if (Number(cur.cardBg) !== target || Number(cur.lyrBg) !== target){
          patch.cardBg = target; patch.lyrBg = target; patch.maxAlpha = 100;
        }
      }
      if (bCh && isFinite(eb)){
        var tb = clamp(Math.round(eb), 0, 40);
        if (Number(cur.cardBlur) !== tb) patch.cardBlur = tb;
      }
      if (Object.keys(patch).length) w.set(patch);
      if (w.getEffective){
        var ef = w.getEffective() || {};
        lastW1A = Number(ef.cardBg);
      }
      if (bCh) lastW1B = Number((w.get() || {}).cardBlur);
    }catch(_e){} finally { lock = false; }
    syncVisUi();
  });

  function startBridge(){
    var w = w1Api(), api = uiApi();
    if (!w || !api || !w.get || !api.getSkin || !api.setSkin) return false;
    if (bridgeReady) return true;
    try{
      var curW1 = w.get() || {}, ef = w.getEffective ? w.getEffective() : { cardBg: Number(curW1.cardBg) || 78 };
      var info = readSkEff(api);
      lastW1A = Number(ef.cardBg);
      lastW1B = Number(curW1.cardBlur);
      lock = true;
      if (info && !info.sk.ghost){
        var m = info.m;
        var targetA = clamp(lastW1A / 100, 0, 1);
        var patch = { alpha: targetA };
        var cb = clamp(Number(curW1.cardBlur), 0, 40);
        patch.blur = m > 0.001 ? Math.min(40, cb / m) : 0;
        api.setSkin(patch, { fromInput: false });
        if (typeof w.apply === 'function') w.apply();
        var after = readSkEff(api);
        if (after){ lastSkA = after.a; lastSkB = after.b; }
      } else if (info){
        lastSkA = info.a; lastSkB = info.b;
      }
      lock = false;
      bridgeReady = true;
      syncVisUi();
      return true;
    }catch(_e){ lock = false; return false; }
  }

  /* ================= 2) 背景可见度主状态：直接读写 W1 有效 cardBg，不写第二套独立持久化状态 ================= */
  function getVis(){
    try{
      var w = w1Api();
      if (w && w.getEffective){
        var ef = w.getEffective() || {};
        if (isFinite(Number(ef.cardBg))) return clamp(Math.round(100 - Number(ef.cardBg)), 0, 100);
      }
    }catch(_e){}
    try{ var r = getComputedStyle(document.documentElement).getPropertyValue('--pm-card-alpha'); if (r) return clamp(Math.round(100 - parseFloat(r) * 100), 0, 100); }catch(_e2){}
    return 22;
  }

  function applyVisibility(v, doFlush){
    v = clamp(Math.round(Number(v)), 0, 100);
    var alphaPct = clamp(100 - v, 0, 100);
    var ui = uiApi();
    try{
      if (ui && typeof ui.getSkin === 'function' && typeof ui.setGhost === 'function'){
        var sk = ui.getSkin() || {};
        if (sk.ghost && v < 100) ui.setGhost(false);
      }
    }catch(_e0){}
    var w = w1Api();
    if (w && typeof w.set === 'function'){
      var patch = { cardBg: alphaPct, lyrBg: alphaPct, maxAlpha: 100 };
      try{ w.set(patch); }catch(_es){}
    }
    try{ document.documentElement.style.setProperty('--bm-w29-panel-k', (alphaPct / 100).toFixed(4), 'important'); }catch(_ep){}
    try{ document.body.style.setProperty('--bm-w29-panel-k', (alphaPct / 100).toFixed(4), 'important'); }catch(_ep2){}
    syncVisUi();
    if (doFlush) flushPrefs();
  }

  function syncVisUi(){
    var v = getVis();
    ['bmW27BgVisRange', 'bmW27FxBgVisRange'].forEach(function(id){
      var r = $(id); if (!r) return;
      if (document.activeElement !== r && r.value !== String(v)) r.value = String(v);
    });
    ['bmW27BgVisVal', 'bmW27FxBgVisVal'].forEach(function(id){
      var b = $(id); if (b && b.textContent !== v + '%') b.textContent = v + '%';
    });
    var w = w1Api(), st = null;
    try{ if (w && w.get) st = w.get() || {}; }catch(_e){}
    if (st){
      var cb = clamp(Math.round(Number(st.cardBlur) || 0), 0, 40);
      var bb = clamp(Math.round(Number(st.bgBlur) || 0), 0, 60);
      var rcb = $('bmW27CardBlurRange'), vcb = $('bmW27CardBlurVal');
      if (rcb && document.activeElement !== rcb && rcb.value !== String(cb)) rcb.value = String(cb);
      if (vcb && vcb.textContent !== cb + 'px') vcb.textContent = cb + 'px';
      var rbb = $('bmW27BgBlurRange'), vbb = $('bmW27BgBlurVal');
      if (rbb && document.activeElement !== rbb && rbb.value !== String(bb)) rbb.value = String(bb);
      if (vbb && vbb.textContent !== bb + 'px') vbb.textContent = bb + 'px';
      var fxS = $('fxStage');
      if (fxS) setIfDiff(fxS, '--fx-bg-blur', bb + 'px');
    }
    /* W29：--bm-ui-card-alpha / --pm-card-alpha 统一由末尾 bmW29UiFixCss 的 !important 变量与唯一 --bm-w29-panel-k 接管，这里不再三方互写 */
  }

  /* ================= 3) 快捷控件 DOM 与弹层定位 ================= */
  function placeBox(box, anchor){
    if (!box) return;
    var z = bodyZoom(), vw = (window.innerWidth || 1200) / z, vh = (window.innerHeight || 800) / z;
    var left = Math.max(10, (vw - 330) / 2), top = 64;
    if (anchor){
      var r = anchor.getBoundingClientRect();
      if (r.width || r.height){ left = r.right / z - 330; top = r.bottom / z + 8; }
    }
    var maxH = Math.max(160, Math.min(460, vh - top - 12));
    box.style.setProperty('max-height', Math.round(maxH) + 'px', 'important');
    var pw = box.offsetWidth || 330, ph = box.offsetHeight || Math.min(maxH, 280);
    left = Math.max(10, Math.min(Math.max(10, vw - pw - 10), left));
    if (top + ph > vh - 12) top = Math.max(10, vh - ph - 12);
    box.style.setProperty('left', Math.round(left) + 'px', 'important');
    box.style.setProperty('top', Math.round(top) + 'px', 'important');
    box.style.setProperty('right', 'auto', 'important');
    box.style.setProperty('bottom', 'auto', 'important');
    box.style.setProperty('transform', 'none', 'important');
  }

  function setQuickPop(on){
    var pop = $('bmW27BgQuickPop'), btn = $('bmW27BgMoreBtn');
    if (!pop) return;
    pop.classList.toggle('on', !!on);
    if (btn) btn.setAttribute('aria-expanded', on ? 'true' : 'false');
    if (on){ syncVisUi(); placeBox(pop, $('bmW27BgQuick')); }
  }
  function toggleQuickPop(){ var p = $('bmW27BgQuickPop'); setQuickPop(!(p && p.classList.contains('on'))); }

  function bindVisRange(r){
    if (!r || r.__bm27VisBound) return;
    r.__bm27VisBound = true;
    r.addEventListener('input', function(){ applyVisibility(r.value, false); });
    r.addEventListener('change', function(){ applyVisibility(r.value, true); });
  }

  function mountTopQuick(){
    var ta = document.querySelector('.topbar .top-actions') || document.querySelector('.top-actions');
    if (!ta || !document.body) return false;
    var q = $('bmW27BgQuick');
    if (!q){
      q = document.createElement('div');
      q.id = 'bmW27BgQuick'; q.className = 'bm27-bg-quick';
      q.innerHTML = '<label class="bm27-bg-lb" id="bmW27BgLb" for="bmW27BgVisRange" title="点击打开毛玻璃与背景可见度详细面板">背景可见</label>'
        + '<input type="range" id="bmW27BgVisRange" min="0" max="100" step="1" value="22" data-bm-num-done="1" aria-label="背景可见度" title="背景可见度：越高越多露出背景画面（面板更透）；越低面板越实（更遮背景）">'
        + '<b id="bmW27BgVisVal">22%</b>'
        + '<button type="button" id="bmW27BgMoreBtn" class="bm27-glass-btn" aria-expanded="false" title="调节背景可见度、卡片毛玻璃与背景模糊">毛玻璃</button>';
      var anchor = $('bmW10SetBtn');
      if (anchor && anchor.parentNode === ta) ta.insertBefore(q, anchor);
      else {
        var help = $('btnHelp');
        if (help && help.parentNode === ta) ta.insertBefore(q, help); else ta.appendChild(q);
      }
    } else {
      var wantAnchor = $('bmW10SetBtn');
      if (wantAnchor && wantAnchor.parentNode === ta && q.nextElementSibling !== wantAnchor){
        try{ ta.insertBefore(q, wantAnchor); }catch(_e){}
      } else if (q.parentNode !== ta){
        try{ ta.appendChild(q); }catch(_e2){}
      }
    }

    var lb = $('bmW27BgLb'), more = $('bmW27BgMoreBtn');
    if (lb && !lb.__bm27Bound){
      lb.__bm27Bound = true;
      lb.addEventListener('click', function(ev){ ev.preventDefault(); ev.stopPropagation(); toggleQuickPop(); });
    }
    if (more && !more.__bm27Bound){
      more.__bm27Bound = true;
      more.addEventListener('click', function(ev){ ev.preventDefault(); ev.stopPropagation(); toggleQuickPop(); });
    }
    bindVisRange($('bmW27BgVisRange'));

    var pop = $('bmW27BgQuickPop');
    if (!pop){
      pop = document.createElement('div');
      pop.id = 'bmW27BgQuickPop'; pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', '背景可见度与毛玻璃调节');
      pop.innerHTML = '<div class="bm27-qp-head"><span class="bm27-qp-title">背景可见度与毛玻璃</span><button type="button" class="bm27-qp-close" id="bmW27BgPopClose" aria-label="关闭">×</button></div>'
        + '<div class="bm27-qp-tip">方向说明：<b>背景可见度越高</b>＝面板越透明、越多露出背后画面；<b>越低</b>＝面板越实、越遮住背景。与卡片「透明度」滑条读写同一状态源，原有四路独立选项全部保留。</div>'
        + '<div class="bm27-qp-presets">'
        + '<button type="button" data-bm27-vis="100">全透看背景</button><button type="button" data-bm27-vis="50">半透平衡</button><button type="button" data-bm27-vis="0">遮实背景</button>'
        + '</div>'
        + '<div class="bm27-qp-row"><span>卡片毛玻璃</span><input type="range" id="bmW27CardBlurRange" min="0" max="40" step="1" value="14" data-bm-num-done="1"><b id="bmW27CardBlurVal">14px</b></div>'
        + '<div class="bm27-qp-row"><span>背景模糊</span><input type="range" id="bmW27BgBlurRange" min="0" max="40" step="1" value="16" data-bm-num-done="1"><b id="bmW27BgBlurVal">16px</b></div>'
        + '<button type="button" class="bm27-qp-open-alpha" id="bmW27OpenAlphaBtn">打开四路独立透明度面板（按钮/文字/歌词背景…）</button>';
      document.body.appendChild(pop);

      var pc = $('bmW27BgPopClose');
      if (pc) pc.addEventListener('click', function(ev){ ev.preventDefault(); ev.stopPropagation(); setQuickPop(false); });
      var presets = pop.querySelectorAll('[data-bm27-vis]');
      for (var i = 0; i < presets.length; i++){
        presets[i].addEventListener('click', function(ev){
          ev.preventDefault(); ev.stopPropagation();
          applyVisibility(Number(this.getAttribute('data-bm27-vis')), true);
        });
      }
      var rcb = $('bmW27CardBlurRange');
      if (rcb) rcb.addEventListener('input', function(){
        var w = w1Api(), v = clamp(Number(rcb.value), 0, 40);
        if (w && w.set) w.set({ cardBlur: Math.round(v) });
        var b = $('bmW27CardBlurVal'); if (b) b.textContent = Math.round(v) + 'px';
      });
      if (rcb) rcb.addEventListener('change', function(){ flushPrefs(); });
      var rbb = $('bmW27BgBlurRange');
      if (rbb) rbb.addEventListener('input', function(){
        var w = w1Api(), v = clamp(Number(rbb.value), 0, 40);
        if (w && w.set) w.set({ bgBlur: Math.round(v) });
        var b = $('bmW27BgBlurVal'); if (b) b.textContent = Math.round(v) + 'px';
      });
      if (rbb) rbb.addEventListener('change', function(){ flushPrefs(); });
      var oa = $('bmW27OpenAlphaBtn');
      if (oa) oa.addEventListener('click', function(ev){
        ev.preventDefault(); ev.stopPropagation();
        setQuickPop(false);
        try{ if (w1Api() && w1Api().openPop) w1Api().openPop(); }catch(_e){}
      });
    }
    return true;
  }

  function mountFxQuick(){
    var bar = $('fxsArtBar');
    if (!bar) return false;
    var fq = $('bmW27FxBgQuick');
    if (!fq){
      fq = document.createElement('span');
      fq.id = 'bmW27FxBgQuick'; fq.className = 'bm27-fx-bg-quick';
      fq.innerHTML = '<label for="bmW27FxBgVisRange" title="背景可见度：越高越多露出背景画面">背景可见</label>'
        + '<input type="range" id="bmW27FxBgVisRange" min="0" max="100" step="1" value="22" data-bm-num-done="1" aria-label="全屏背景可见度">'
        + '<b id="bmW27FxBgVisVal">22%</b>';
      var anchor = $('btnFxBlurPop');
      if (anchor && anchor.parentNode === bar && anchor.nextSibling) bar.insertBefore(fq, anchor.nextSibling);
      else bar.appendChild(fq);
    }
    bindVisRange($('bmW27FxBgVisRange'));
    return true;
  }

  /* ================= 4) 背景无缝模糊衬底层 ================= */
  function ensureUnderlays(){
    var bv = $('bgVideo');
    if (bv && bv.parentNode && !$('bmW27BgUnderlay')){
      var u = document.createElement('div');
      u.id = 'bmW27BgUnderlay'; u.setAttribute('aria-hidden', 'true');
      u.innerHTML = '<img alt="" referrerpolicy="no-referrer">';
      bv.parentNode.insertBefore(u, bv);
    }
    var fv = $('fxBgVideo');
    if (fv && fv.parentNode && !$('bmW27FxBgUnderlay')){
      var fu = document.createElement('div');
      fu.id = 'bmW27FxBgUnderlay'; fu.setAttribute('aria-hidden', 'true');
      fu.innerHTML = '<img alt="" referrerpolicy="no-referrer">';
      fv.parentNode.insertBefore(fu, fv);
    }
    syncUnderlayImgs();
  }
  function coverSrc(){
    var im = $('cover');
    if (im){ var s = im.currentSrc || im.getAttribute('src') || ''; if (s) return s; }
    var fim = $('fxCoverImg');
    if (fim){ var fs = fim.currentSrc || fim.getAttribute('src') || ''; if (fs) return fs; }
    return '';
  }
  function syncUnderlayImgs(){
    var src = coverSrc();
    ['bmW27BgUnderlay', 'bmW27FxBgUnderlay'].forEach(function(id){
      var box = $(id), img = box ? box.querySelector('img') : null;
      if (!img) return;
      if (src){
        if (img.getAttribute('src') !== src) img.setAttribute('src', src);
        if (img.style.display !== 'block') img.style.display = 'block';
      } else {
        if (img.style.display !== 'none') img.style.display = 'none';
      }
    });
  }

  /* ================= 5) 纯音乐按钮状态与单显示容器让位巡检（事件驱动） ================= */
  function syncPureAndMode(){
    var btn = $('bmBgmRhythmBtn');
    if (btn){
      if (!btn.disabled){
        var t = String(btn.textContent || '').trim();
        if (t === '借词打轴' || t === '纯音乐借词打轴') btn.textContent = '借词';
      }
      var isInst = false;
      try{
        var M = window.__bmMain, ld = M && M.lyricData;
        isInst = !!(ld && (ld.instrumental || ld.is_instrumental || ld.source === 'instrumental'));
      }catch(_e){}
      if (btn.classList.contains('bm27-inst-on') !== isInst) btn.classList.toggle('bm27-inst-on', isInst);
    }
    var card = document.querySelector('#stage > .now-card');
    if (card && card.hasAttribute('data-bm-board')){
      var tool = $('bmW18Tool');
      if (tool && tool.style){
        /* 板内交给 data-bm-subbar / data-bm-content 规则控制显隐与位置，清掉 W24 遗留的内联 !important */
        ['display', 'position', 'top', 'left', 'right', 'bottom'].forEach(function(p){
          if (tool.style.getPropertyValue(p)) { try{ tool.style.removeProperty(p); }catch(_e2){} }
        });
      }
    }
  }

  /* ================= 6) 全局保存即时落盘与弹层外部关闭 ================= */
  document.addEventListener('change', function(ev){
    var t = ev && ev.target;
    if (!t || !t.closest) return;
    if (t.closest('#bmW10SetPanel, #bmW22BoardPop') && (t.hasAttribute('data-w24-skin') || t.hasAttribute('data-w24-pc-alpha') || t.hasAttribute('data-w24-pc-blur') || t.hasAttribute('data-w24-pc-color') || t.hasAttribute('data-w24-pc-follow'))){
      setTimeout(flushPrefs, 0);
    }
  }, false);
  document.addEventListener('change', function(ev){
    var t = ev && ev.target;
    if (t && t.closest && t.closest('#bmCardAlphaPop')) setTimeout(flushPrefs, 0);
  }, true);

  document.addEventListener('click', function(ev){
    var p = $('bmW27BgQuickPop');
    if (!p || !p.classList.contains('on')) return;
    var t = ev.target;
    if (t && t.closest && (t.closest('#bmW27BgQuickPop') || t.closest('#bmW27BgQuick'))) return;
    setQuickPop(false);
  }, false);
  document.addEventListener('keydown', function(ev){
    if (ev && ev.key === 'Escape') setQuickPop(false);
  }, true);
  window.addEventListener('resize', function(){
    var p = $('bmW27BgQuickPop');
    if (p && p.classList.contains('on')) placeBox(p, $('bmW27BgQuick'));
  }, { passive: true });

  /* ================= 7) 有限重试启动与轻量事件观察（无常驻轮询） ================= */
  document.addEventListener('load', function(ev){
    var t = ev && ev.target;
    if (t && (t.id === 'cover' || t.id === 'fxCoverImg')) syncUnderlayImgs();
  }, true);
  window.addEventListener('bm-w1-alpha-applied', function(){ syncVisUi(); }, false);
  window.addEventListener('bm-w24-skin-applied', function(){ syncVisUi(); }, false);

  var modeObs = null, coverObs = null, obsBound = false;
  function bindObservers(){
    if (obsBound || typeof MutationObserver === 'undefined') return;
    obsBound = true;
    var tMode = 0, tCov = 0;
    var card = document.querySelector('#stage > .now-card');
    if (card){
      modeObs = new MutationObserver(function(){
        if (tMode) return;
        tMode = setTimeout(function(){ tMode = 0; syncPureAndMode(); }, 40);
      });
      try{ modeObs.observe(card, { attributes: true, attributeFilter: ['data-bm-board'], childList: true }); }catch(_e){}
    }
    var cov = $('cover');
    if (cov){
      coverObs = new MutationObserver(function(){
        if (tCov) return;
        tCov = setTimeout(function(){ tCov = 0; syncUnderlayImgs(); }, 30);
      });
      try{ coverObs.observe(cov, { attributes: true, attributeFilter: ['src'] }); }catch(_e2){}
    }
    var lsrc = $('lyricSrc');
    if (lsrc){
      try{ new MutationObserver(function(){ syncPureAndMode(); }).observe(lsrc, { childList: true, characterData: true, subtree: true }); }catch(_e3){}
    }
  }

  function bootAll(){
    var wReady = startBridge();
    mountTopQuick();
    mountFxQuick();
    ensureUnderlays();
    syncPureAndMode();
    syncVisUi();
    bindObservers();
    return wReady;
  }

  window.__bmW27UiFix = {
    getVisibility: getVis,
    setVisibility: function(v){ applyVisibility(v, true); },
    sync: function(){ startBridge(); mountTopQuick(); mountFxQuick(); ensureUnderlays(); syncPureAndMode(); syncVisUi(); return getVis(); },
    state: function(){ return { bridgeReady: bridgeReady, visibility: getVis(), bgUnderlay: !!$('bmW27BgUnderlay'), fxUnderlay: !!$('bmW27FxBgUnderlay'), topQuick: !!$('bmW27BgQuick'), fxQuick: !!$('bmW27FxBgQuick') }; }
  };

  bootAll();
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ bootAll(); }, { once: true });
  [180, 500, 1200, 2400, 4200].forEach(function(ms){ setTimeout(bootAll, ms); });
})();
