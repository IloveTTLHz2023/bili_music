
(function(){
  if (window.__bmW9FtInit) return;
  window.__bmW9FtInit = true;

  var PANEL = 'bmLyricConsolePanel';
  var BIG = 'bm-utg-lcbig', SMALL = 'bm-utg-lcsmall', FOLDOFF = 'bm-utg-foldoff', SCROLLC = 'bm-utg-lcscroll', OPENBOX = 'bm-utg-lc-open';

  function $(id){ return document.getElementById(id); }
  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function hide(el){ if (el && el.classList) el.classList.add('hidden'); }
  function isVisible(el){
    if (!el || !el.isConnected) return false;
    if (el.hidden) return false;
    var cs; try{ cs = getComputedStyle(el); }catch(e){ return false; }
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
    var r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  function isLcOpen(){ var p = $(PANEL); return !!(p && p.classList.contains('bmlt-on')); }
  function closeLcPanel(){
    try{ if (window.__bmW2Lyric && typeof window.__bmW2Lyric.close === 'function'){ window.__bmW2Lyric.close(); return true; } }catch(e){}
    var p = $(PANEL);
    if (p){ p.classList.remove('bmlt-on'); p.setAttribute('aria-hidden', 'true'); }
    var b = $('bmLyricConsoleBtn'); if (b) b.setAttribute('aria-expanded', 'false');
    return true;
  }
  function closeSrcPop(){
    try{ if (typeof window.closeLyricSrcPop === 'function'){ window.closeLyricSrcPop(); return; } }catch(e){}
    hide($('lyricSrcPop'));
  }
  /* 歌词底栏的分类弹层（lyricCatPop / lyricSrcPop / dmPop）共用同一套清理 */
  function cleanupLyricFoot(){
    closeSrcPop();
    hide($('dmPop'));
    hide($('lyricCatPop'));
    hide($('subCfgPop'));
    var box = $('lyricBox'); if (box) box.classList.remove('lf-menu-open');
    qsa('#lyricFoot .lf-cat').forEach(function(b){ b.classList.remove('on'); });
  }

  /* ==========================================================================
     ① 统一触发按钮切换：window 捕获阶段统一委托
     - 同一触发按钮再次点击且其弹层已打开 → 收起并拦截原生重复展开；
     - 首次展开完全交给原生逻辑；弹层内部点击完全不受影响；
     - 原生本身已正确 toggle 的：通过一次“受保护的合成点击”让原生自行收起并同步其内部状态；
     - 原生只会打开不会收起的：调用对应收起函数（并同步 active 状态）。
     ========================================================================== */
  var RULES = [
    /* ---- 歌词底栏那一排 ---- */
    { id: 'lyricCat', sel: '#lfcSrc, #lfcFont, #lfcFx, #lfcColor, #lfcPhon',
      open: function(tr){
        var cat = tr.getAttribute('data-lf-cat') || '';
        if (cat === 'src' || tr.id === 'lfcSrc') return isVisible($('lyricSrcPop'));
        var pop = $('lyricCatPop');
        if (!isVisible(pop)) return false;
        return tr.classList.contains('on');   /* 点同一分类再点=收起；点别的分类=切换（交给原生） */
      },
      close: function(tr){
        var cat = tr.getAttribute('data-lf-cat') || '';
        if (cat === 'src' || tr.id === 'lfcSrc'){ cleanupLyricFoot(); return; }
        hide($('lyricCatPop'));
        cleanupLyricFoot();
      } },
    { id: 'lfcDm', sel: '#lfcDm',
      open: function(){ return isVisible($('dmPop')); },
      close: function(){ cleanupLyricFoot(); } },
    { id: 'lfcTr', sel: '#lfcTr',
      open: function(){ return isVisible($('bmTrPop')); } },
    { id: 'lfcAlign', sel: '#lfcAlign',
      open: function(){ var p = $('bmSmartLyrPop'); return !!(p && p.classList.contains('bm-sg-open')); },
      close: function(){
        try{ if (window.__bmSmartLyrUI && typeof window.__bmSmartLyrUI.close === 'function'){ window.__bmSmartLyrUI.close(); return; } }catch(e){}
        var p = $('bmSmartLyrPop');
        if (p){ p.classList.remove('bm-sg-open'); p.setAttribute('aria-hidden', 'true'); }
        var b = $('lfcAlign');
        if (b){ b.classList.remove('bm-sg-btn-on'); b.setAttribute('aria-expanded', 'false'); }
      } },
    { id: 'lfcSongId', sel: '#lfcSongId',
      open: function(){ return isVisible($('songIdPop')); } },
    { id: 'lfcSongRetime', sel: '#lfcSongRetime',
      open: function(){ var m = $('bmSongRetimeMask'); return !!(m && m.classList.contains('on')); },
      close: function(){ var m = $('bmSongRetimeMask'); if (m) m.classList.remove('on'); } },
    { id: 'lyricConsole', sel: '#bmLyricConsoleBtn',
      open: function(){ return isLcOpen(); },
      close: function(){ closeLcPanel(); } },
    { id: 'lyricMore', sel: '#btnLyricMore',
      open: function(){ return isVisible($('lyricMorePop')); } },
    { id: 'subCfg', sel: '#btnSubCfg',
      open: function(){ return isVisible($('subCfgPop')); } },
    { id: 'lyricSrcOpeners', sel: '#btnLyricAlt, #btnMvLyricSrc, #btnStageLyricSrc, #fltOpenLyricSrc',
      open: function(){ return isVisible($('lyricSrcPop')); },
      close: function(){ closeSrcPop(); } },
    { id: 'dmCfg', sel: '#btnDmCfg',
      open: function(){ return isVisible($('dmPop')); },
      close: function(){ hide($('dmPop')); } },

    /* ---- 模式栏 / 统一设置面板 / 顶栏设置 ---- */
    { id: 'unified', sel: '#bmW2UnifiedToggle',
      open: function(){ return isVisible($('bmW2UnifiedPanel')); } },
    { id: 'subSwitch', sel: '#bmW2SubSwitch',
      open: function(){ return isVisible($('bmW2SubFold')); } },
    { id: 'look', sel: '#btnLook',
      open: function(){ return isVisible($('lookPop')) || isVisible($('themePop')) || isVisible($('fontSetPop')); } },
    { id: 'theme', sel: '#btnThemeBtn', open: function(){ return isVisible($('themePop')); } },
    { id: 'font', sel: '#btnFontBtn', open: function(){ return isVisible($('fontSetPop')); } },
    { id: 'sys', sel: '#btnSysBtn', open: function(){ return isVisible($('sysSetPop')); } },

    /* ---- 底栏歌单 / 评论 / 精选 / 投币收藏 / 分享 ---- */
    { id: 'plMgr', sel: '#btnPlMgr, #btnPlMgrM', open: function(){ return isVisible($('plMgrPop')); } },
    /* W35：评论区不再按普通弹层处理（原先悬停已展开时点 #btnComments 会被这里直接当「点触发钮=关闭」关掉，表现为「点开反而关了」）；改由按钮自身开关 + 状态驱动版式协调。 */
    { id: 'build', sel: '#pmBuildBtn',
      open: function(){ var p = $('pmBuildPanel'); return !!(p && p.style.display !== 'none' && isVisible(p)); } },
    { id: 'coin', sel: '#boCoin', open: function(){ return isVisible($('coinPop')); }, close: function(){ hide($('coinPop')); } },
    { id: 'fav', sel: '#boFav', open: function(){ return isVisible($('favPop')); }, close: function(){ hide($('favPop')); } },
    { id: 'share', sel: '#btnShare',
      open: function(){ return isVisible($('sharePop')); },
      close: function(){ try{ if (typeof window.closeShare === 'function'){ window.closeShare(); return; } }catch(e){} hide($('sharePop')); } },

    /* ---- 全屏 / MV 工具菜单 ---- */
    { id: 'mixer', sel: '#btnMixer, #btnMvMixer, #fxsDockMixerBtn', open: function(){ return isVisible($('mixerPop')); } },
    { id: 'fxsSearch', sel: '#fxsSearchBtn', open: function(){ var b = $('fxsSearchBar'); return !!(b && b.classList.contains('open')); } },
    { id: 'fxsQueue', sel: '#fxsQueueBtn', open: function(){ var d = $('fxsDrawer'); return !!(d && d.classList.contains('open')); } },
    { id: 'visualSrc', sel: '#fxsVisualSrcBtn', open: function(){ var p = $('visualSrcPop'); return !!(p && p.style.display !== 'none'); } },
    { id: 'comp', sel: '#btnEpisodeComp, #btnLyricComp',
      open: function(){ return isVisible($('compPop')); },
      close: function(){ hide($('compPop')); hide($('episodePop')); } },
    { id: 'episode', sel: '#btnEpisodePick, #btnMvEp, #fxsDockEpBtn',
      open: function(){ return isVisible($('episodePop')); },
      close: function(){ hide($('episodePop')); } },
    { id: 'accomp', sel: '#btnAccomp, #btnInst, #btnKtvVocal',
      open: function(){ return isVisible($('accompPop')); },
      close: function(){ try{ if (typeof window.closeAccomp === 'function'){ window.closeAccomp(); return; } }catch(e){} hide($('accompPop')); } },
    { id: 'mvQ', sel: '#btnMvQ, #btnMvQueue', open: function(){ var p = $('mvQPop'); return !!(p && !p.classList.contains('hidden')); } },
    { id: 'alpha', sel: '#bmAlphaBtn', open: function(){ var p = $('bmCardAlphaPop'); return !!(p && p.classList.contains('on')); } },
    { id: 'fsLyrTools', sel: '#btnStageLyrToolsBtn', open: function(){ var p = $('fxsLyrTools'); return !!(p && p.classList.contains('open')); } },
    { id: 'fsBlur', sel: '#btnFxBlurPop', open: function(){ return isVisible($('fxBlurPop')); } }
  ];

  var reenter = 0;
  var syncTimer = 0;
  function scheduleSync(ms){
    if (syncTimer) return;
    syncTimer = setTimeout(function(){
      syncTimer = 0;
      try{ syncAria(); }catch(e){}
      try{ tameCopyOther(); }catch(e2){}
    }, (typeof ms === 'number' ? ms : 20));
  }
  function syncAria(){
    for (var i = 0; i < RULES.length; i++){
      var r = RULES[i];
      var els = qsa(r.sel);
      for (var j = 0; j < els.length; j++){
        var el = els[j];
        if (!el || !el.setAttribute) continue;
        var o = false;
        try{ o = !!r.open(el); }catch(e){ o = false; }
        var ae = o ? 'true' : 'false';
        if (el.getAttribute('aria-expanded') !== ae) el.setAttribute('aria-expanded', ae);
        if (el.classList.contains('bm-utg-on') !== o) el.classList.toggle('bm-utg-on', o);
      }
    }
  }
  function nativeToggleOff(el){
    if (!el || !el.dispatchEvent) return false;
    reenter++;
    try{
      /* 用合成 MouseEvent 再走一遍原生点击链（不走 el.click()，避免同一元素 click-in-progress 被忽略） */
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, composed: true, view: window }));
    }catch(e){
      try{ if (typeof el.click === 'function') el.click(); }catch(e2){}
    }finally{ reenter--; }
    return true;
  }
  function findRule(t){
    for (var i = 0; i < RULES.length; i++){
      var r = RULES[i];
      var tr = null;
      try{ tr = t.closest(r.sel); }catch(e){ tr = null; }
      if (tr) return { rule: r, trigger: tr };
    }
    return null;
  }

  window.addEventListener('click', function(e){
    if (reenter) return;
    var t = e.target;
    if (!t || t.nodeType !== 1) t = t && t.parentElement;
    if (!t || !t.closest){ scheduleSync(); return; }
    /* 歌词工具面板打开时点底栏其它按钮：先收起面板，让目标弹层正常显示（不拦截这次点击） */
    if (isLcOpen() && t.closest('#lyricFoot') && !t.closest('#bmLyricConsoleBtn')){
      closeLcPanel();
      scheduleSync(60);
    }
    var hit = findRule(t);
    if (!hit){ scheduleSync(); return; }
    var r = hit.rule, tr = hit.trigger;
    scheduleSync();
    if (r.id === 'lyricConsole') setTimeout(tryAttach, 0);
    var openNow = false;
    try{ openNow = !!r.open(tr); }catch(err){ openNow = false; }
    if (!openNow) return;                        /* 首次展开：保留原生逻辑 */
    var closed = false;
    try{
      if (typeof r.close === 'function'){ r.close(tr); closed = true; }
      else closed = nativeToggleOff(tr);
    }catch(err2){ closed = false; }
    if (closed){
      e.preventDefault();
      e.stopPropagation();
      if (e.stopImmediatePropagation) e.stopImmediatePropagation();
      scheduleSync(30);
      setTimeout(function(){ scheduleSync(20); }, 140);
    }
  }, true);
  window.addEventListener('click', function(){ if (!reenter) scheduleSync(40); }, false);
  window.addEventListener('keydown', function(e){ if (e && e.key === 'Escape') scheduleSync(60); }, true);

  /* ==========================================================================
     ② 歌词工具大面板：覆盖 #lyricBox 区域 / 两列全显 / 无滚动（小屏兜底滚动）
     ========================================================================== */
  var watchedPanel = null, lastOpen = false;
  var panelAttrObs = null, panelObs = null, bodyObs = null;
  var debLay = 0, debCopy = 0;

  function scheduleLayout(ms){
    if (debLay) clearTimeout(debLay);
    debLay = setTimeout(function(){ debLay = 0; try{ layoutPanel(); }catch(e){} }, (typeof ms === 'number' ? ms : 60));
  }
  function scheduleCopy(ms){
    if (debCopy) clearTimeout(debCopy);
    debCopy = setTimeout(function(){ debCopy = 0; try{ tameCopy(); }catch(e){} }, (typeof ms === 'number' ? ms : 60));
  }
  function syncPanelClasses(){
    var p = $(PANEL); if (!p) return false;
    var open = p.classList.contains('bmlt-on');
    if (p.classList.contains(BIG) !== open) p.classList.toggle(BIG, open);
    var box = $('lyricBox');
    if (box && box.classList.contains(OPENBOX) !== open) box.classList.toggle(OPENBOX, open);
    if (!open){
      if (p.classList.contains(SMALL)) p.classList.remove(SMALL);
      if (p.classList.contains(FOLDOFF)) p.classList.remove(FOLDOFF);
      if (p.classList.contains(SCROLLC)) p.classList.remove(SCROLLC);
      p.removeAttribute('data-bm-utg-fold-init');
    }
    return open;
  }
  /* 面板打开后自动把「搜原词 / 改词重打轴」内联区展开一次（一次全显，不用再点二级折叠） */
  function ensureAutoFold(){
    var p = $(PANEL);
    if (!p || !p.classList.contains('bmlt-on')) return;
    if (p.getAttribute('data-bm-utg-fold-init') === '1') return;
    if (p.getAttribute('data-bm-w8-ready') !== '1') return;
    var btn = $('bmLc2RetimeManual'), box = $('bmLc2SrBox');
    if (!btn || !box) return;
    p.setAttribute('data-bm-utg-fold-init', '1');
    if (!box.classList.contains('open')){
      try{ btn.click(); }catch(e){}
    }
  }
  function syncFoldClass(){
    var p = $(PANEL); if (!p || !p.classList.contains('bmlt-on')) return;
    var fold = $('bmLc2SrBox');
    var off = !(fold && fold.classList.contains('open'));
    if (p.classList.contains(FOLDOFF) !== off) p.classList.toggle(FOLDOFF, off);
  }
  function onOpenChange(open){
    var p = $(PANEL); if (!p) return;
    syncPanelClasses();
    if (open){
      p.removeAttribute('data-bm-utg-fold-init');
      ensureAutoFold();
      scheduleCopy(20);
      scheduleLayout(20);
      scheduleLayout(140);
      scheduleLayout(380);
      scheduleLayout(780);
    } else {
      if (debLay){ clearTimeout(debLay); debLay = 0; }
      scheduleSync(30);
    }
  }
  function handlePanelMutation(){
    var p = $(PANEL); if (!p) return;
    if (p.getAttribute('data-bm-w8-ready') !== '1') return;
    var open = syncPanelClasses();
    if (!open) return;
    ensureAutoFold();
    syncFoldClass();
    scheduleCopy(40);
  }
  function attachPanel(){
    var p = $(PANEL); if (!p) return false;
    if (watchedPanel === p) return true;
    if (panelAttrObs){ try{ panelAttrObs.disconnect(); }catch(e){} panelAttrObs = null; }
    if (panelObs){ try{ panelObs.disconnect(); }catch(e){} panelObs = null; }
    watchedPanel = p;
    try{
      panelAttrObs = new MutationObserver(function(){
        var cur = $(PANEL);
        if (cur !== watchedPanel){ attachPanel(); return; }
        var open = !!(cur && cur.classList.contains('bmlt-on'));
        syncPanelClasses();
        if (open !== lastOpen){
          lastOpen = open;
          onOpenChange(open);
        } else if (open){
          handlePanelMutation();
        }
      });
      panelAttrObs.observe(p, { attributes: true, attributeFilter: ['class'] });
    }catch(e){}
    try{
      panelObs = new MutationObserver(function(){
        var cur = $(PANEL);
        if (!cur || cur !== watchedPanel) return;
        if (cur.getAttribute('data-bm-w8-ready') !== '1') return;
        handlePanelMutation();
        scheduleCopy(70);
        scheduleLayout(110);
      });
      panelObs.observe(p, { childList: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }catch(e){}
    lastOpen = !!(p && p.classList.contains('bmlt-on'));
    if (lastOpen) onOpenChange(true);
    return true;
  }
  function tryAttach(){
    if (attachPanel()){
      if (bodyObs){ try{ bodyObs.disconnect(); }catch(e){} bodyObs = null; }
      return true;
    }
    if (!bodyObs){
      try{
        bodyObs = new MutationObserver(function(){ tryAttach(); });
        bodyObs.observe(document.documentElement || document.body, { childList: true, subtree: true });
      }catch(e){}
    }
    return false;
  }

  function layoutPanel(){
    var p = $(PANEL);
    if (!p || !p.classList.contains('bmlt-on')) return null;
    p.classList.add(BIG);
    var vw = window.innerWidth || document.documentElement.clientWidth || 1280;
    var vh = window.innerHeight || document.documentElement.clientHeight || 720;
    var small = vw < 900 || vh < 620;
    if (p.classList.contains(SMALL) !== small) p.classList.toggle(SMALL, small);

    var box = $('lyricBox');
    var r = null;
    if (box){
      var br = box.getBoundingClientRect();
      if (br.width > 60 && br.height > 60){
        r = { left: br.left, top: br.top, width: br.width, height: br.height, right: br.right, bottom: br.bottom };
      }
    }
    if (!r) r = { left: Math.round(vw * 0.12), top: Math.round(vh * 0.12), width: Math.round(vw * 0.76), height: Math.round(vh * 0.7), right: Math.round(vw * 0.88), bottom: Math.round(vh * 0.82) };

    /* 覆盖歌词内容区：下沿止于底栏上沿，底栏那一排按钮保持可点（同一触发按钮可再次点击收起） */
    var coverBottom = r.bottom;
    var foot = $('lyricFoot');
    var footTop = 0;
    if (foot){
      var fr = foot.getBoundingClientRect();
      footTop = fr.top;
      if (fr.height > 6 && fr.top > r.top + 120 && fr.top <= r.bottom + 2) coverBottom = fr.top - 2;
    }
    var coverH = Math.max(200, Math.round(coverBottom - r.top));

    var w, left, top;
    if (small){
      w = Math.max(280, Math.min(vw - 12, 680));
      left = Math.max(6, Math.round((vw - w) / 2));
      top = 6;
    } else {
      w = Math.round(Math.min(700, Math.max(520, r.width)));
      w = Math.max(280, Math.min(w, vw - 16));
      left = Math.round(r.left + (r.width - w) / 2);
      left = Math.max(6, Math.min(Math.max(6, vw - w - 6), left));
      top = Math.max(8, Math.round(r.top));
      if (top > vh - 220) top = Math.max(8, vh - 220);
    }
    p.style.setProperty('--bm-utg-lcw', w + 'px');
    p.style.setProperty('--bm-utg-lcleft', left + 'px');
    p.style.setProperty('--bm-utg-lctop', top + 'px');

    /* 量自然内容高度（先放开高度，避免沿用旧高度测不准） */
    if (!small) p.style.setProperty('--bm-utg-lch', 'auto');
    var head = qs('.bmlt-head', p), cur = qs('.bmlt-cur', p), body = qs('.bmlt-body', p), footEl = qs('.bmlt-foot', p);
    var chrome = 0;
    if (head) chrome += head.offsetHeight;
    if (cur) chrome += cur.offsetHeight;
    if (footEl) chrome += footEl.offsetHeight;
    var bodyNeed = 0;
    if (body){
      bodyNeed = body.scrollHeight || 0;
      var bTop = body.getBoundingClientRect().top;
      var bcs; try{ bcs = getComputedStyle(body); }catch(e){ bcs = null; }
      var padB = bcs ? (parseFloat(bcs.paddingBottom) || 0) : 0;
      var secs = body.querySelectorAll(':scope > .bmlt-sec');
      for (var i = 0; i < secs.length; i++){
        var sr = secs[i].getBoundingClientRect();
        if (sr.height > 0){
          var btm = Math.ceil(sr.bottom - bTop + padB);
          if (btm > bodyNeed) bodyNeed = btm;
        }
      }
    }
    var contentNeed = Math.ceil(chrome + bodyNeed + 4);

    var h, scroll = false;
    if (small){
      h = Math.max(260, Math.min(vh - 12, Math.round(vh - 12)));
      scroll = true;
    } else {
      h = Math.max(coverH, contentNeed);
      h = Math.min(h, Math.max(240, vh - 16));
      if (contentNeed > h + 1) scroll = true;
      top = Math.round(Math.max(8, Math.min(r.top, vh - h - 8)));
    }
    p.style.setProperty('--bm-utg-lch', h + 'px');
    p.style.setProperty('--bm-utg-lctop', top + 'px');
    if (p.classList.contains(SCROLLC) !== scroll) p.classList.toggle(SCROLLC, scroll);
    syncFoldClass();

    var fold = $('bmLc2SrBox');
    p._bmUtgLayout = {
      left: left, top: top, w: w, h: h,
      lyricBox: { left: Math.round(r.left), top: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height) },
      footTop: Math.round(footTop), coverH: coverH, contentNeed: contentNeed,
      small: small, scroll: scroll, foldOpen: !!(fold && fold.classList.contains('open'))
    };
    return p._bmUtgLayout;
  }

  /* ==========================================================================
     ③ 精简啰嗦提示 / 说明文案（保留必要短句；只改仍为原文的节点，幂等）
     ========================================================================== */
  function setTxt(el, txt){
    if (!el) return;
    if (el.textContent !== txt) el.textContent = txt;
  }
  function setAttr(el, name, val){
    if (!el) return;
    if (el.getAttribute(name) !== val) el.setAttribute(name, val);
  }
  function tameCopy(){
    var p = $(PANEL);
    if (p && p.getAttribute('data-bm-w8-ready') === '1'){
      setTxt(p.querySelector('.bmlt-sub'), '找词 · 重打轴 · 生成字幕');
      setTxt(p.querySelector('#bmW5MlSec .bmlt-sec-t'), '多语言歌词');
      setTxt(p.querySelector('#bmW5MlNote'), '有数据时显示 · 偏好存本机');
      var findSub = p.querySelector('[data-bm-lc-sec="find"] .bmlc2-sec-sub');
      setTxt(findSub, '点一行立即应用');
      var retSub = p.querySelector('[data-bm-lc-sec="retime"] .bmlc2-sec-sub');
      setTxt(retSub, '只校准时间');
      var genT = p.querySelector('[data-bm-lc-sec="subtitle"] .bmlt-sec-t span:first-child');
      setTxt(genT, '③ 生成字幕');
      var genSub = p.querySelector('[data-bm-lc-sec="subtitle"] .bmlc2-sec-sub');
      setTxt(genSub, '自动选方案');
      setTxt(p.querySelector('.bmlc2-sr-tip'), '用本曲人声按原词/改词重新配时间');
      setTxt(p.querySelector('.bmlc2-sr-hint'), '可直接修改');
      setTxt(p.querySelector('.bmlt-foot'), '歌词文字与音频不会被修改');
      var q = p.querySelector('#bmLc2Q'); setAttr(q, 'placeholder', '搜歌名 / 歌手（留空按当前曲）');
      var sq = p.querySelector('#bmLc2SrQuery'); setAttr(sq, 'placeholder', '原歌曲名（如：朋友的酒）');
      var ta = p.querySelector('#bmLc2SrText'); setAttr(ta, 'placeholder', '一行一句，可粘贴或修改');
      var stage = p.querySelector('#bmLc2GenStage');
      if (stage && stage.textContent && stage.textContent.indexOf('准备就绪') === 0 && stage.textContent !== '准备就绪'){
        stage.textContent = '准备就绪';
      }
    }
  }
  function tameCopyOther(){
    var up = $('bmW2UnifiedPanel');
    if (up){
      setTxt(up.querySelector('.bm-w2-psub'), '字幕 · K歌 · AI · 性能');
      setTxt(up.querySelector('[data-bmw2-sec="sub"] .bm-w2-hint'), '与首页开关同源同步');
      setTxt(up.querySelector('[data-bmw2-sec="ktv"] .bm-w2-hint'), '打开独立 K 歌窗口');
      setTxt(up.querySelector('[data-bmw2-sec="ai"] .bm-w2-hint'), 'AI 引擎与云字幕设置');
    }
    var sm = $('bmSmartLyrPop');
    if (sm){
      setTxt(sm.querySelector('.bms-sub'), '自动判断词源与对轴方法');
    }
  }

  window.addEventListener('resize', function(){
    if (isLcOpen()) scheduleLayout(80);
    scheduleSync(30);
  }, false);

  /* 调试 / 测试接口 */
  window.__bmW9Ft = {
    version: '1.0.0',
    rules: RULES.map(function(r){ return r.id; }),
    sync: function(){ syncAria(); tameCopyOther(); return true; },
    layout: function(){ return layoutPanel(); },
    isOpen: function(id){
      for (var i = 0; i < RULES.length; i++){
        if (RULES[i].id === id){
          var els = qsa(RULES[i].sel);
          for (var j = 0; j < els.length; j++){
            try{ if (RULES[i].open(els[j])) return true; }catch(e){}
          }
          return false;
        }
      }
      return null;
    },
    getState: function(){
      var p = $(PANEL);
      var pr = p ? p.getBoundingClientRect() : null;
      var lb = $('lyricBox');
      var lbr = lb ? lb.getBoundingClientRect() : null;
      var body = p ? p.querySelector('.bmlt-body') : null;
      return {
        init: !!window.__bmW9FtInit,
        panelOpen: isLcOpen(),
        panelReady: !!(p && p.getAttribute('data-bm-w8-ready') === '1'),
        big: !!(p && p.classList.contains(BIG)),
        small: !!(p && p.classList.contains(SMALL)),
        foldOff: !!(p && p.classList.contains(FOLDOFF)),
        scrollCls: !!(p && p.classList.contains(SCROLLC)),
        panelRect: pr ? { x: Math.round(pr.left), y: Math.round(pr.top), w: Math.round(pr.width), h: Math.round(pr.height), bottom: Math.round(pr.bottom), right: Math.round(pr.right) } : null,
        lyricBoxRect: lbr ? { x: Math.round(lbr.left), y: Math.round(lbr.top), w: Math.round(lbr.width), h: Math.round(lbr.height), bottom: Math.round(lbr.bottom), right: Math.round(lbr.right) } : null,
        bodyScroll: body ? { sh: body.scrollHeight, ch: body.clientHeight } : null,
        layout: p ? (p._bmUtgLayout || null) : null
      };
    }
  };

  /* 启动 */
  syncAria();
  tameCopyOther();
  tryAttach();
  setTimeout(function(){ tryAttach(); scheduleSync(30); }, 400);
  setTimeout(function(){ tryAttach(); tameCopyOther(); }, 1200);
  setTimeout(function(){ tryAttach(); tameCopyOther(); }, 2600);
  setTimeout(tameCopy, 300);
  setTimeout(tameCopy, 1000);
})();
