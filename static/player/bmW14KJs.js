
(function(){
  if (window.__bmW14KInit) return;
  window.__bmW14KInit = true;

  var LS_KEY = 'bm_kv14_kara_v1';
  var TICK_MS = 200;
  var DEF_COVER = { manual: true, show: true, x: 0.03, y: 0.26, size: 0.24 };

  var S = {
    active: false,
    cover: { manual: true, show: true, x: 0.03, y: 0.26, size: 0.24 },
    lyricPref: 'on',           // 'on' | 'off'（只记录用户在本 K 歌界面显式选择）
    sheetOpen: false, sheetTab: 'kara',
    qualKey: '', qualTried: {}, qualTryAt: 0,
    epHomeParent: null,
    autoAvoidBefore: false,
    w4WasEnabled: false,
    popHome: {},              // 被临时搬进 K 歌窗的原宿主（配合 W3 弹层挂载表，防 500ms 巡检来回搬导致闪烁）
    lastSig: '', lastCoverSig: '', lastStatus: '',
    playIcon: '', progPct: '', curTxt: '', durTxt: '',
    sheetMounted: false,
    _busy: false
  };

  function $(id){ return document.getElementById(id); }
  function clamp(v, a, b){ return Math.max(a, Math.min(b, v)); }
  function num(v, d){ var n = Number(v); return isFinite(n) ? n : d; }
  function curKey(){
    try{ return String((window.__bmMain && window.__bmMain.curKey) || ''); }catch(e){ return ''; }
  }
  function curTrack(){
    try{
      var M = window.__bmMain; var k = M && M.curKey;
      return (k && M.byKey && M.byKey.get(k)) || null;
    }catch(e){ return null; }
  }
  function fmtT(s){
    s = Math.max(0, Math.floor(Number(s) || 0));
    return Math.floor(s / 60) + ':' + ('0' + (s % 60)).slice(-2);
  }
  function clickEl(id){ var el = $(id); if (el){ try{ el.click(); }catch(e){} } }

  /* ---------------- 状态持久化 ---------------- */
  function loadS(){
    try{
      var o = JSON.parse(localStorage.getItem(LS_KEY) || 'null');
      if (o && typeof o === 'object'){
        if (o.cover && typeof o.cover === 'object'){
          S.cover.manual = o.cover.manual !== false;
          S.cover.show = o.cover.show !== false;
          S.cover.x = clamp(num(o.cover.x, DEF_COVER.x), 0, 1);
          S.cover.y = clamp(num(o.cover.y, DEF_COVER.y), 0, 0.95);
          S.cover.size = clamp(num(o.cover.size, DEF_COVER.size), 0.08, 0.80);
        }
        if (o.lyricPref === 'off' || o.lyricPref === 'on') S.lyricPref = o.lyricPref;
      }
    }catch(e){}
  }
  function saveS(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ v: 1, cover: S.cover, lyricPref: S.lyricPref })); }catch(e){}
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  }

  /* ---------------- 判定 K 歌窗口是否打开（与核心 isUniOpen 同源） ---------------- */
  function isKaraOpen(){
    var win = $('mvWin'); if (!win || win.classList.contains('hidden')) return false;
    var b = $('btnMvKtv');
    return !!(b && String(b.textContent || '').trim() === 'MV');
  }

  /* ---------------- 构建 DOM（幂等） ---------------- */
  function buildDom(){
    var win = $('mvWin'); if (!win) return;
    if (!$('kv14Dock')){
      var dock = document.createElement('div');
      dock.id = 'kv14Dock';
      dock.innerHTML = ''
        + '<div id="kv14Prog"><span class="kv14-tm" id="kv14CurT">0:00</span>'
        +   '<div id="kv14ProgBar" title="点击/拖动跳到对应时间"><div id="kv14ProgFill"></div></div>'
        +   '<span class="kv14-tm dur" id="kv14DurT">0:00</span></div>'
        + '<div class="kv14-row">'
        +   '<div class="kv14-side kv14-left">'
        +     '<button type="button" class="kv14-b" id="kv14Restart" title="从头开始唱">重唱</button>'
        +     '<button type="button" class="kv14-b" id="kv14Skip" title="切到下一首并继续 K 歌">切歌</button>'
        +     '<button type="button" class="kv14-b on" id="kv14Lyric" title="显示 / 隐藏程序歌词（只作用当前 K 歌窗）">歌词</button>'
        +     '<button type="button" class="kv14-b" id="kv14Cover" title="封面：显示开关 / 大小 / 位置 / 强制手动覆盖自动判断">封面</button>'
        +     '<button type="button" class="kv14-b" id="kv14SheetBtn" title="K 歌设置：提前量、时间轴、伴奏、画面与字幕">设置</button>'
        +   '</div>'
        +   '<div class="kv14-center">'
        +     '<button type="button" class="kv14-nav" id="kv14Prev" title="上一首"><svg class="ic"><use href="#i-prev"></use></svg></button>'
        +     '<button type="button" class="kv14-play" id="kv14Play" title="播放 / 暂停（空格）"><svg class="ic"><use href="#i-play"></use></svg></button>'
        +     '<button type="button" class="kv14-nav" id="kv14Next" title="下一首"><svg class="ic"><use href="#i-next"></use></svg></button>'
        +   '</div>'
        +   '<div class="kv14-side kv14-right">'
        +     '<button type="button" class="kv14-b kv14-mix bm-mixer-btn" id="kv14Mixer" title="调音台（窗内打开）">调音</button>'
        +     '<button type="button" class="kv14-b" id="kv14Qual" title="视频 / 音频清晰度">清晰度</button>'
        +     '<button type="button" class="kv14-b" id="kv14List" title="播放列表（可筛选）">列表</button>'
        +     '<button type="button" class="kv14-b" id="kv14Ep" title="选集 / 分P（可筛选）">选集</button>'
        +     '<button type="button" class="kv14-b" id="kv14Pop" title="弹到独立窗口">独立</button>'
        +   '</div>'
        + '</div>';
      var rz = $('mvResize');
      if (rz && rz.parentNode === win) win.insertBefore(dock, rz); else win.appendChild(dock);
    }
    if (!$('kv14Sheet')){
      var sh = document.createElement('div');
      sh.id = 'kv14Sheet';
      sh.innerHTML = ''
        + '<div class="kv14-shead">'
        +   '<button type="button" class="kv14-tab on" data-kvtab="kara">K歌专用</button>'
        +   '<button type="button" class="kv14-tab" data-kvtab="look">画面与字幕</button>'
        +   '<button type="button" class="kv14-tab" data-kvtab="cover">封面</button>'
        +   '<span class="kv14-sp"></span>'
        +   '<button type="button" class="kv14-x" id="kv14SheetClose" title="收起">×</button>'
        + '</div>'
        + '<div class="kv14-sbody">'
        +   '<div class="kv14-pane on" data-kvpane="kara">'
        +     '<div class="kv14-grp"><b>画面来源 · 特效 · 提前量 · 原唱/伴奏（复用现有控件）</b><div class="kv14-line" id="kv14MountUk"></div></div>'
        +     '<div class="kv14-grp"><b>时间轴调整（字幕提前 / 延后，只作用当前 K 歌窗口）</b><div class="kv14-line" id="kv14MountOffset"></div></div>'
        +     '<div class="kv14-grp"><b>伴奏与画面来源</b><div class="kv14-line">'
        +       '<label class="mv-lab">伴奏来源 <select class="mv-sel" id="kv14AccompSel">'
        +         '<option value="auto">原版伴奏优先（推荐）</option>'
        +         '<option value="ai">AI 人声分离（最干净）</option>'
        +         '<option value="local">本地快速消音（保音质v3）</option>'
        +         '<option value="bili">B站伴奏优先</option>'
        +       '</select></label>'
        +       '<span id="kv14MountMv" style="display:inline-flex;align-items:center;gap:6px"></span>'
        +       '<span id="kv14MountKtvBtns" style="display:inline-flex;align-items:center;gap:6px;flex-wrap:wrap"></span>'
        +     '</div></div>'
        +   '</div>'
        +   '<div class="kv14-pane" data-kvpane="look">'
        +     '<div class="kv14-grp"><b>歌词显示与透明度</b><div class="kv14-line" id="kv14MountLook1"></div></div>'
        +     '<div class="kv14-grp"><b>字体 · 繁体 · 注音 · 弹幕 · 歌词源 · 下载</b><div class="kv14-line" id="kv14MountLook2"></div></div>'
        +   '</div>'
        +   '<div class="kv14-pane" data-kvpane="cover">'
        +     '<div class="kv14-grp"><b>封面显示（手动设置优先于自动识别 / 自动避让 / 自动隐藏）</b>'
        +       '<div class="kv14-line">'
        +         '<label class="kv14-ck"><input type="checkbox" id="kv14CoverShow" checked> 显示封面</label>'
        +         '<label class="kv14-ck"><input type="checkbox" id="kv14CoverManual" checked> 强制手动覆盖（忽略自动判断）</label>'
        +       '</div>'
        +       '<div class="kv14-row2"><span>大小</span><input type="range" id="kv14CoverSize" min="8" max="80" step="1" value="24"><b id="kv14CoverSizeV">24%</b></div>'
        +       '<div class="kv14-row2"><span>水平位置</span><input type="range" id="kv14CoverX" min="0" max="100" step="0.5" value="3"><b id="kv14CoverXV">3%</b></div>'
        +       '<div class="kv14-row2"><span>垂直位置</span><input type="range" id="kv14CoverY" min="0" max="90" step="0.5" value="26"><b id="kv14CoverYV">26%</b></div>'
        +       '<div class="kv14-line" style="margin-top:8px">'
        +         '<button type="button" class="kv14-b" data-kvcoverpreset="tl">左上</button>'
        +         '<button type="button" class="kv14-b" data-kvcoverpreset="tr">右上</button>'
        +         '<button type="button" class="kv14-b" data-kvcoverpreset="bl">左下</button>'
        +         '<button type="button" class="kv14-b" data-kvcoverpreset="br">右下</button>'
        +         '<button type="button" class="kv14-b" data-kvcoverpreset="center">居中</button>'
        +         '<button type="button" class="kv14-b" id="kv14CoverReset">恢复默认</button>'
        +       '</div>'
        +       '<div class="kv14-tip" id="kv14CoverStatus">—</div>'
        +     '</div>'
        +   '</div>'
        + '</div>';
      win.appendChild(sh);
    }
    if (!$('kv14QualPanel')){
      var qp = document.createElement('div');
      qp.id = 'kv14QualPanel';
      qp.className = 'hidden';
      qp.innerHTML = ''
        + '<div class="kv14-qt"><span>清晰度设置</span><button type="button" class="kv14-qx" id="kv14QualClose" title="关闭">×</button></div>'
        + '<div class="kv14-qrow"><span>视频清晰度</span><span id="kv14QSlotV"></span></div>'
        + '<div class="kv14-qrow"><span>音频清晰度</span><span id="kv14QSlotA"></span></div>'
        + '<div id="kv14QSlotTip"></div>';
      win.appendChild(qp);
    }
  }

  /* ---------------- 复用节点搬移（带 parent 检查，幂等） ---------------- */
  function mount(el, hostId){
    var h = $(hostId);
    if (el && h && el.parentNode !== h) h.appendChild(el);
  }
  function mountSheet(){
    var win = $('mvWin'); if (!win) return;
    // 1) 核心 K 歌控制台 #ukCtrlBar → 「K歌专用」
    var bar = $('ukCtrlBar');
    if (bar){
      mount(bar, 'kv14MountUk');
      if (bar.classList.contains('uk-mini')) bar.classList.remove('uk-mini');
    }
    // 2) 时间轴滑块
    var rng = $('rngKtvOffset');
    if (rng){
      var wrap = rng.closest ? (rng.closest('label') || rng.closest('.mv-lab')) : null;
      mount(wrap || rng, 'kv14MountOffset');
    }
    // 3) K 歌专用按钮（重唱 / 切歌 / 原唱伴奏 / 退出 K 歌）
    ['btnKtvRestart', 'btnKtvNext', 'btnKtvVocal', 'btnKtvExit'].forEach(function(id){ mount($(id), 'kv14MountKtvBtns'); });
    var exitB = $('btnKtvExit'); if (exitB && exitB.style.display === 'none') exitB.style.removeProperty('display');
    // 4) 画面来源（原视频 / 伴奏视频）
    var mvSel = $('selKtvMv');
    if (mvSel) mount(mvSel.closest ? (mvSel.closest('label') || mvSel) : mvSel, 'kv14MountMv');
    // 5) 歌词显示与外观
    var opRng = $('rngKtvOpacity');
    if (opRng) mount(opRng.closest ? (opRng.closest('label') || opRng) : opRng, 'kv14MountLook1');
    ['btnKtvScript', 'btnKtvLyric'].forEach(function(id){ mount($(id), 'kv14MountLook1'); });
    var fontSel = $('selKtvFont');
    if (fontSel) mount(fontSel.closest ? (fontSel.closest('label') || fontSel) : fontSel, 'kv14MountLook2');
    ['btnKtvPhon', 'btnMvLyricSrc', 'btnDmToggle', 'btnDmCfg', 'btnDlMv'].forEach(function(id){ mount($(id), 'kv14MountLook2'); });
    // 6) 清晰度下拉 → 窗内清晰度面板
    var selV = $('selMvQ'), selA = $('selMvA'), tip = $('mvQTip');
    if (S.active && selV && selA && $('kv14QSlotV')){
      mount(selV, 'kv14QSlotV'); mount(selA, 'kv14QSlotA'); if (tip) mount(tip, 'kv14QSlotTip');
    }
    S.sheetMounted = true;
  }
  function restoreQualNodes(){
    var pop = $('mvQPop'); if (!pop) return;
    ['selMvQ', 'selMvA', 'mvQTip'].forEach(function(id){
      var el = $(id);
      if (el && el.parentNode !== pop && $('kv14QualPanel') && $('kv14QualPanel').contains(el)) pop.appendChild(el);
    });
  }

  /* ---------------- 封面：手动接管 #ukCoverBox（复用现有封面/律动环容器） ---------------- */
  function setImp(el, prop, val){
    if (!el) return;
    if (el.style.getPropertyValue(prop) !== val || el.style.getPropertyPriority(prop) !== 'important'){
      el.style.setProperty(prop, val, 'important');
    }
  }
  function suppressW4(on){
    var W4 = window.__bmW4CoverHide;
    if (!W4 || typeof W4.setEnabled !== 'function' || typeof W4.state !== 'function') return;
    var en = false;
    try{ en = !!W4.state().enabled; }catch(e){ return; }
    if (on && en){ S.w4WasEnabled = true; try{ W4.setEnabled(false); }catch(e){} }
    else if (!on && S.w4WasEnabled){ S.w4WasEnabled = false; try{ W4.setEnabled(true); }catch(e){} }
  }
  function coverSig(){
    var b = $('mvBody');
    return [b ? b.clientWidth : 0, b ? b.clientHeight : 0, S.cover.manual ? 1 : 0, S.cover.show ? 1 : 0,
      S.cover.x, S.cover.y, S.cover.size, curKey()].join('|');
  }
  function applyCover(force){
    var cb = $('ukCoverBox'), body = $('mvBody'), win = $('mvWin');
    if (!cb || !body || !win) return;
    if (!S.cover.manual){
      if (win.classList.contains('kv14-cover-manual') || force){
        ['display','left','top','width','height','opacity','visibility','translate','scale','transform','animation','transition'].forEach(function(p){ cb.style.removeProperty(p); });
        win.classList.remove('kv14-cover-manual');
        S.lastCoverSig = '';
      }
      return;
    }
    // 注意：核心 applyCoverDom 会用普通内联样式覆盖，可能把我们的 !important 优先级冲掉；
    // 因此这里每次都做幂等校验（setImp 只在值/优先级不同时写入），保证 200ms 内立刻恢复且不产生多余 DOM 变更
    S.lastCoverSig = coverSig();
    win.classList.add('kv14-cover-manual');
    if (cb.classList.contains('bm-embedded-away')) cb.classList.remove('bm-embedded-away');
    if (cb.classList.contains('bm-embedded-back')) cb.classList.remove('bm-embedded-back');

    var w = body.clientWidth || 800, h = body.clientHeight || 500;
    var size = clamp(S.cover.size, 0.08, 0.80);
    var side = Math.max(40, Math.min(w, h, size * h));
    var left = clamp(S.cover.x * w, 0, Math.max(0, w - side));
    var top = clamp(S.cover.y * h, 0, Math.max(0, h - side));
    setImp(cb, 'display', S.cover.show ? 'block' : 'none');
    setImp(cb, 'left', Math.round(left) + 'px');
    setImp(cb, 'top', Math.round(top) + 'px');
    setImp(cb, 'width', Math.round(side) + 'px');
    setImp(cb, 'height', Math.round(side) + 'px');
    setImp(cb, 'opacity', '1');
    setImp(cb, 'visibility', 'visible');
    setImp(cb, 'transform', 'none');
    setImp(cb, 'translate', 'none');
    setImp(cb, 'scale', '1');
    setImp(cb, 'animation', 'none');
    setImp(cb, 'transition', 'none');

    // 封面图：与核心一致（cover || pic），// 开头补 https:
    var it = curTrack();
    var u = it ? String(it.cover || it.pic || '') : '';
    if (u.indexOf('//') === 0) u = 'https:' + u;
    var img = $('ukCoverImg');
    if (img && u && img.getAttribute('src') !== u) img.src = u;
  }
  // 把封面状态同步给核心（自动避让 / 封面开关），保证独立窗口 getPopState 一致
  function syncCoreCover(){
    if (!S.cover.manual) return;
    var uk = window.__bmUniKara;
    if (!uk || typeof uk.getState !== 'function') return;
    var st = null;
    try{ st = uk.getState(); }catch(e){ st = null; }
    if (!st || !st.active) return;
    if (st.autoAvoid){ var ab = $('ukAvoidBtn'); if (ab && !S._busy){ try{ ab.click(); }catch(e){} } }
    if (!!st.showCover !== !!S.cover.show){ var cbBtn = $('ukCoverBtn'); if (cbBtn && !S._busy){ try{ cbBtn.click(); }catch(e){} } }
  }
  function restoreAutoAvoid(){
    if (!S.autoAvoidBefore) return;
    var uk = window.__bmUniKara;
    if (!uk || typeof uk.getState !== 'function') return;
    var st = null; try{ st = uk.getState(); }catch(e){ st = null; }
    if (st && st.active && !st.autoAvoid){ var ab = $('ukAvoidBtn'); if (ab) try{ ab.click(); }catch(e){} }
  }

  /* ---------------- 歌词：K 歌窗口必须正常显示程序歌词 ---------------- */
  function ensureLyricOn(){
    var kt = $('ktvLayer'); if (!kt) return;
    if (S.lyricPref === 'off') return;
    if (kt.classList.contains('off')){
      var b = $('btnKtvLyric');
      if (b){ try{ b.click(); }catch(e){} }   // 原生开关：同时把 bm_ktv_lyric_on 写回 true
    }
    var ukL = $('ukLyricBtn');
    if (ukL && !ukL.classList.contains('on')){ try{ ukL.click(); }catch(e){} }
    if (kt.style.display === 'none') kt.style.removeProperty('display');
    // 与首页歌词隐藏标记解耦：K 歌窗内不隐藏 (hp-shared-host.fxs-lyrics-off 兜底)
    var win = $('mvWin');
    if (win && win.classList.contains('fxs-lyrics-off')) win.classList.remove('fxs-lyrics-off');
  }
  function setLyricPref(on){
    S.lyricPref = on ? 'on' : 'off';
    saveS();
    var kt = $('ktvLayer');
    var curOn = !!(kt && !kt.classList.contains('off'));
    if (curOn !== !!on){ var b = $('btnKtvLyric'); if (b) b.click(); }
    var ukL = $('ukLyricBtn');
    if (ukL){ var uOn = ukL.classList.contains('on'); if (uOn !== !!on) ukL.click(); }
    if (on && kt && kt.style.display === 'none') kt.style.removeProperty('display');
    syncDockState();
  }

  /* ---------------- 窗内弹层：调音台 / 列表 / 选集 / 清晰度 ---------------- */
  // 让 W3 的弹层挂载巡检（每 500ms placePopup）把这两个弹层的“家”认成 K 歌窗，避免来回搬动闪烁
  function claimPopup(el, id){
    if (!el) return;
    var win = $('mvWin'); if (!win) return;
    claimFsClean(el, win);
    var W = window.__bmW3Fs && window.__bmW3Fs.state;
    if (!W || !W.popupHome) return;
    if (!S.popHome[id]){
      S.popHome[id] = W.popupHome.get(el) || el._bmW3Home || { parent: el.parentNode || document.body, next: null };
    }
    W.popupHome.set(el, { parent: win, next: null });
    try{ el._bmW3Home = { parent: win, next: null }; }catch(e){}
  }
  // 另一个弹层巡检 bmFsCleanP1Js（每 600ms syncFsPopups → restorePopupHome）会把不在 body 的弹窗搬回原父节点。
  // 这里给它一个不可删除的「假原父节点」，appendChild 在 K 歌窗开启时是幂等空操作（不会搬动 → 0 闪烁），
  // 退出 K 歌后该假原父节点自动把弹窗放回 body，保持原生行为。
  function claimFsClean(el, win){
    if (!el || el.__kv14FsClaimed) return;
    try{
      var proxy = {
        nodeType: 1,
        appendChild: function(node){
          if (S.active){ if (node.parentNode !== win) win.appendChild(node); }
          else if (node.parentNode !== document.body) document.body.appendChild(node);
          return node;
        },
        insertBefore: function(node){ return proxy.appendChild(node); }
      };
      Object.defineProperty(el, '_bmOrigParent', { value: proxy, configurable: false, writable: false, enumerable: false });
      Object.defineProperty(el, '_bmOrigNext', { value: null, configurable: false, writable: false, enumerable: false });
      el.__kv14FsClaimed = true;
    }catch(e){}
  }
  function releasePopup(el, id){
    if (!el) return;
    var home = S.popHome[id];
    if (!home) return;
    var W = window.__bmW3Fs && window.__bmW3Fs.state;
    if (W && W.popupHome){ try{ W.popupHome.set(el, home); }catch(e){} }
    try{ el._bmW3Home = home; }catch(e){}
    try{
      if (el.parentNode !== home.parent){
        if (home.next && home.next.parentNode === home.parent) home.parent.insertBefore(el, home.next);
        else home.parent.appendChild(el);
      }
    }catch(e2){ try{ document.body.appendChild(el); }catch(e3){} }
    delete S.popHome[id];
  }
  function hostMixer(){
    var pop = $('mixerPop'), win = $('mvWin');
    if (!pop || !win) return;
    var open = !pop.classList.contains('hidden');
    if (open && S.active){
      claimPopup(pop, 'mixerPop');
      if (pop.parentNode !== win) win.appendChild(pop);
      if (!pop.classList.contains('kv14-embed')) pop.classList.add('kv14-embed');
      // 不主动增删 bm-w3-fs-pop：W3 每 500ms 巡检会按自身状态设置它，这里靠更高优先级 CSS 统一两种状态，避免 class 抖动
    } else {
      // K 歌窗开启期间：关闭后的调音台留在窗内（隐藏），不来回搬动；退出 K 歌时才归位
      if (!S.active){
        if (S.popHome.mixerPop) releasePopup(pop, 'mixerPop');
        else if (pop.parentNode === win) document.body.appendChild(pop);
      }
      if (pop.classList.contains('kv14-embed')) pop.classList.remove('kv14-embed');
    }
  }
  function hostDrawer(){
    var d = $('fxsDrawer'), win = $('mvWin');
    if (!d || !win) return;
    if (S.active){ if (d.parentNode !== win) win.appendChild(d); }
    else if (d.parentNode === win){ var fx = $('fxStage'); if (fx) fx.appendChild(d); else document.body.appendChild(d); }
  }
  function hostEpisode(){
    var ep = $('episodePop'), win = $('mvWin');
    if (!ep || !win) return;
    if (S.active){
      if (S.epHomeParent === null) S.epHomeParent = ep.parentNode || document.body;
      claimPopup(ep, 'episodePop');
      if (ep.parentNode !== win) win.appendChild(ep);
      if (!ep.classList.contains('kv14-embed')) ep.classList.add('kv14-embed');
    } else if (ep.parentNode === win){
      (S.epHomeParent || document.body).appendChild(ep);
      ep.classList.remove('kv14-embed');
    }
  }
  function toggleMixer(){
    var pop = $('mixerPop');
    if (!pop) return;
    S._busy = true;
    try{
      if (typeof window.__bmToggleMixer === 'function') window.__bmToggleMixer();
      else if (typeof window.__bmOpenMixer === 'function') window.__bmOpenMixer();
      else clickEl('btnMvMixer');
    }catch(e){}
    S._busy = false;
    hostMixer();
    syncDockState();
  }
  function showQual(){
    var p = $('kv14QualPanel'); if (!p) return;
    if (p.classList.contains('hidden')){
      p.classList.remove('hidden');
      ensureQualLoaded();
    }
    syncDockState();
  }
  function hideQual(){
    var p = $('kv14QualPanel'); if (p && !p.classList.contains('hidden')) p.classList.add('hidden');
    var b = $('kv14Qual'); if (b) b.classList.remove('on');
  }
  function toggleQual(){ var p = $('kv14QualPanel'); if (!p) return; if (p.classList.contains('hidden')) showQual(); else hideQual(); }
  function ensureQualLoaded(){
    var selV = $('selMvQ'); if (!selV) return;
    var key = curKey();
    var loaded = selV.options.length > 1;
    if (loaded) return;
    var now = Date.now();
    if (S.qualTried[key] && now - S.qualTried[key] < 8000) return;
    S.qualTried[key] = now;
    var btn = $('btnMvQ');
    if (btn){
      try{ btn.click(); }catch(e){}          // 原生：请求并渲染到已搬进本面板的 #selMvQ/#selMvA
      var pop = $('mvQPop'); if (pop) pop.classList.add('hidden');
    }
  }
  function toggleList(){
    var d = $('fxsDrawer'); if (!d) return;
    if (!S.active) return;
    hostDrawer();
    var btn = $('fxsQueueBtn');
    if (d.classList.contains('open')){
      if (btn) try{ btn.click(); }catch(e){} else d.classList.remove('open');
    } else {
      if (S.sheetOpen) closeSheet();
      hideQual();
      if (btn) try{ btn.click(); }catch(e){} else d.classList.add('open');
    }
    syncDockState();
  }
  function toggleEp(){
    var ep = $('episodePop'); if (!ep || !S.active) return;
    if (!ep.classList.contains('hidden')){
      var c = $('btnEpisodeClose'); if (c) try{ c.click(); }catch(e){} else ep.classList.add('hidden');
      syncDockState();
      return;
    }
    if (S.sheetOpen) closeSheet();
    hideQual();
    hostEpisode();
    var key = curKey(), bvid = key.split('#')[0];
    // 同一 BV 已有缓存：直接复用缓存重绘（不重新请求、不显示占位“正在读取”，零闪烁）
    if (ep._pages && ep._pages.length && ep._kvBvid === bvid && window.__epOpen){
      var m = /#p(\d+)$/.exec(key);
      ep._curPage = m ? (parseInt(m[1], 10) || 1) : 1;
      var it = curTrack();
      var tt = $('episodeTitle');
      if (tt) tt.textContent = '选集（共 ' + ep._pages.length + ' 集）· ' + ((it && (it.main_title || it.title)) || '');
      var emp = $('episodeEmpty'); if (emp) emp.style.display = 'none';
      ep.classList.remove('hidden');
      hostEpisode();
      var inp = $('episodeFilter');
      if (inp){ inp.value = ''; try{ inp.dispatchEvent(new Event('input', { bubbles: true })); }catch(e){} }
      syncDockState();
      return;
    }
    if (typeof window.__epOpen === 'function'){
      var r = null;
      try{ r = window.__epOpen(); }catch(e){}
      if (r && typeof r.then === 'function') r.then(function(){ ep._kvBvid = bvid; hostEpisode(); }).catch(function(){});
      hostEpisode();
      setTimeout(hostEpisode, 60);
      setTimeout(hostEpisode, 200);
    }
    syncDockState();
  }

  /* ---------------- 设置抽屉 ---------------- */
  function switchTab(tab){
    S.sheetTab = tab;
    var sh = $('kv14Sheet'); if (!sh) return;
    sh.querySelectorAll('[data-kvtab]').forEach(function(b){ b.classList.toggle('on', b.getAttribute('data-kvtab') === tab); });
    sh.querySelectorAll('[data-kvpane]').forEach(function(p){ p.classList.toggle('on', p.getAttribute('data-kvpane') === tab); });
  }
  function openSheet(tab){
    var sh = $('kv14Sheet'); if (!sh) return;
    hideQual();
    if (tab) switchTab(tab);
    sh.classList.add('kv14-open');
    S.sheetOpen = true;
    syncDockState();
  }
  function closeSheet(){
    var sh = $('kv14Sheet'); if (sh) sh.classList.remove('kv14-open');
    S.sheetOpen = false;
    syncDockState();
  }

  /* ---------------- 封面控件 <-> UI ---------------- */
  function coverPctX(){ return Math.round(S.cover.x * 200) / 2; }
  function coverPctY(){ return Math.round(S.cover.y * 200) / 2; }
  function syncCoverUi(){
    var shw = $('kv14CoverShow'), man = $('kv14CoverManual');
    if (shw) shw.checked = !!S.cover.show;
    if (man) man.checked = !!S.cover.manual;
    var sz = $('kv14CoverSize'), x = $('kv14CoverX'), y = $('kv14CoverY');
    if (sz) sz.value = String(Math.round(S.cover.size * 100));
    if (x) x.value = String(coverPctX());
    if (y) y.value = String(coverPctY());
    var sv = $('kv14CoverSizeV'), xv = $('kv14CoverXV'), yv = $('kv14CoverYV');
    if (sv) sv.textContent = Math.round(S.cover.size * 100) + '%';
    if (xv) xv.textContent = coverPctX() + '%';
    if (yv) yv.textContent = coverPctY() + '%';
  }
  function syncCoverStatus(){
    var el = $('kv14CoverStatus'); if (!el) return;
    var txt = '';
    if (!S.cover.manual){
      txt = '当前：自动模式（跟随画面硬字幕/内嵌封面自动避让与隐藏，与全屏舞台一致）';
    } else {
      var sub = '';
      try{
        var uk = window.__bmUniKara;
        var st = uk && uk.getState ? uk.getState() : null;
        sub = (st && st.subStatus) ? String(st.subStatus) : '';
      }catch(e){}
      var w4 = false;
      try{ w4 = !!(window.__bmW4CoverHide && window.__bmW4CoverHide.state && window.__bmW4CoverHide.state().hidden); }catch(e){}
      txt = '当前：强制手动（已覆盖自动识别' + (sub ? ' · ' + sub : '') + (w4 ? ' · 自动隐藏判断已忽略' : '') + '）';
      if (!S.cover.show) txt += ' · 封面已隐藏';
    }
    if (txt !== S.lastStatus){ S.lastStatus = txt; el.textContent = txt; }
  }
  function markCoverManual(){
    if (!S.cover.manual){ S.cover.manual = true; syncCoverUi(); }
  }
  function applyCoverPreset(name){
    var b = $('mvBody'); var w = (b && b.clientWidth) || 800, h = (b && b.clientHeight) || 500;
    var size = clamp(S.cover.size, 0.08, 0.80);
    var A = w / Math.max(1, h);
    var wFrac = size / A, hFrac = size;
    var gx = 0.025, gy = 0.03;
    if (name === 'tl'){ S.cover.x = gx; S.cover.y = gy; }
    else if (name === 'tr'){ S.cover.x = Math.max(0, 1 - wFrac - gx); S.cover.y = gy; }
    else if (name === 'bl'){ S.cover.x = gx; S.cover.y = Math.max(0, 1 - hFrac - gy); }
    else if (name === 'br'){ S.cover.x = Math.max(0, 1 - wFrac - gx); S.cover.y = Math.max(0, 1 - hFrac - gy); }
    else if (name === 'center'){ S.cover.x = Math.max(0, 0.5 - wFrac / 2); S.cover.y = Math.max(0, 0.5 - hFrac / 2); }
    S.cover.manual = true; S.cover.show = true;
    saveS(); syncCoverUi();
    if (S.active){ suppressW4(true); syncCoreCover(); applyCover(true); }
    syncCoverStatus();
  }
  function onManualChange(on){
    S.cover.manual = !!on;
    saveS();
    if (S.active){
      if (S.cover.manual){
        // 进入手动：记录并关闭核心自动避让；暂停 W4 自动隐藏
        try{ var uk = window.__bmUniKara; var st = uk && uk.getState ? uk.getState() : null; if (st) S.autoAvoidBefore = !!st.autoAvoid; }catch(e){}
        suppressW4(true);
        S.lastCoverSig = '';
        applyCover(true);
        syncCoreCover();
      } else {
        suppressW4(false);
        restoreAutoAvoid();
        applyCover(true);   // 移除内联覆盖，交还原生自动逻辑
      }
    }
    syncCoverUi(); syncCoverStatus();
  }

  /* ---------------- 其它控件同步 ---------------- */
  function syncAccompSel(){
    var src = $('selKtvAudio'), mine = $('kv14AccompSel');
    if (src && mine && mine.value !== src.value) mine.value = src.value;
  }
  function syncPlayBtn(){
    var a = $('audio'); if (!a) return;
    var paused = !!a.paused || !!a.ended;
    var want = paused ? 'i-play' : 'i-pause';
    if (want !== S.playIcon){
      S.playIcon = want;
      var use = document.querySelector('#kv14Play use');
      if (use) use.setAttribute('href', '#' + want);
      var pb = $('kv14Play'); if (pb) pb.title = paused ? '播放（空格）' : '暂停（空格）';
    }
  }
  function syncProgress(){
    var a = $('audio'); if (!a) return;
    var dur = Number(a.duration); if (!isFinite(dur) || dur < 0) dur = 0;
    var cur = Number(a.currentTime) || 0;
    var ratio = dur > 0 ? clamp(cur / dur, 0, 1) : 0;
    var pct = (Math.round(ratio * 1000) / 10).toFixed(1);
    var fill = $('kv14ProgFill');
    if (fill && pct !== S.progPct){ S.progPct = pct; fill.style.width = pct + '%'; }
    var ct = fmtT(cur), dt = fmtT(dur);
    var ctEl = $('kv14CurT'), dtEl = $('kv14DurT');
    if (ctEl && ct !== S.curTxt){ S.curTxt = ct; ctEl.textContent = ct; }
    if (dtEl && dt !== S.durTxt){ S.durTxt = dt; dtEl.textContent = dt; }
  }
  function syncDockState(){
    if (!S.active) return;
    var kt = $('ktvLayer');
    var lyricOn = !!(kt && !kt.classList.contains('off')) && S.lyricPref !== 'off';
    var b = $('kv14Lyric'); if (b) b.classList.toggle('on', lyricOn);
    var mp = $('mixerPop'); var mOn = !!(mp && !mp.classList.contains('hidden'));
    b = $('kv14Mixer'); if (b) b.classList.toggle('on', mOn);
    var d = $('fxsDrawer'); var lOn = !!(d && d.classList.contains('open'));
    b = $('kv14List'); if (b) b.classList.toggle('on', lOn);
    var qp = $('kv14QualPanel'); var qOn = !!(qp && !qp.classList.contains('hidden'));
    b = $('kv14Qual'); if (b) b.classList.toggle('on', qOn);
    var ep = $('episodePop'); var eOn = !!(ep && !ep.classList.contains('hidden'));
    b = $('kv14Ep'); if (b) b.classList.toggle('on', eOn);
    b = $('kv14SheetBtn'); if (b) b.classList.toggle('on', S.sheetOpen);
    b = $('kv14Cover'); if (b) b.classList.toggle('on', S.sheetOpen && S.sheetTab === 'cover');
  }

  /* ---------------- 激活 / 退出（K 歌窗口开合） ---------------- */
  function activate(){
    if (S.active) return;
    var win = $('mvWin'); if (!win) return;
    S.active = true;
    win.classList.add('kv14-on');
    if (win.classList.contains('ktv-adv-open')) win.classList.remove('ktv-adv-open');
    buildDom();
    mountSheet();
    setTimeout(mountSheet, 120);
    setTimeout(mountSheet, 500);
    // 封面手动模式：接管并禁用自动隐藏/避让
    var st = null;
    try{ var uk = window.__bmUniKara; st = uk && uk.getState ? uk.getState() : null; }catch(e){}
    S.autoAvoidBefore = !!(st && st.autoAvoid);
    if (S.cover.manual) suppressW4(true);
    syncCoreCover();          // 先关闭核心自动避让
    suppressW4(S.cover.manual);
    S.lastCoverSig = ''; S.lastStatus = '';
    applyCover(true);
    ensureLyricOn();
    syncControlsUi();
    syncDockState();
    // 清晰度：进入 K 歌时页面已预取；若未取到，稍后点一次原生入口（不反复）
    S.qualKey = curKey();
    setTimeout(function(){
      if (!S.active) return;
      var sel = $('selMvQ');
      if (sel && sel.options.length <= 1) ensureQualLoaded();
    }, 900);
  }
  function deactivate(){
    if (!S.active) return;
    S.active = false;
    var win = $('mvWin');
    if (win) win.classList.remove('kv14-on', 'kv14-cover-manual');
    closeSheet();
    hideQual();
    // 归位外部组件
    var ep = $('episodePop');
    if (ep){
      if (!ep.classList.contains('hidden')){ var c = $('btnEpisodeClose'); if (c) try{ c.click(); }catch(e){} }
      ep.classList.remove('kv14-embed');
      releasePopup(ep, 'episodePop');
    }
    var mp = $('mixerPop');
    if (mp){
      if (!mp.classList.contains('hidden')){ try{ if (typeof window.__bmToggleMixer === 'function') window.__bmToggleMixer(false); }catch(e){} }
      mp.classList.remove('kv14-embed');
      releasePopup(mp, 'mixerPop');
    }
    var d = $('fxsDrawer');
    if (d && d.parentNode === win){
      if (d.classList.contains('open')){ var qb = $('fxsQueueBtn'); if (qb) try{ qb.click(); }catch(e){} else d.classList.remove('open'); }
      var fx = $('fxStage'); if (fx) fx.appendChild(d); else document.body.appendChild(d);
    }
    restoreQualNodes();
    // 还原封面：移除内联覆盖，恢复 W4 与自动避让
    var cb = $('ukCoverBox');
    if (cb){
      ['display','left','top','width','height','opacity','visibility','translate','scale','transform','animation','transition'].forEach(function(p){ cb.style.removeProperty(p); });
    }
    if (S.cover.manual){
      suppressW4(false);
      restoreAutoAvoid();
    }
    S.lastCoverSig = ''; S.lastStatus = ''; S.playIcon = ''; S.progPct = ''; S.curTxt = ''; S.durTxt = '';
  }
  function syncControlsUi(){
    syncCoverUi(); syncCoverStatus(); syncAccompSel(); syncPlayBtn(); syncProgress();
    var rng = $('rngKtvOffset'), dv = $('ukDelayRng'), dvv = $('ukDelayVal');
    if (rng && dv && dv.value && !rng.value){}
  }

  /* ---------------- 独立窗口状态桥（统一封面/歌词逻辑） ---------------- */
  function installPopBridge(){
    var uk = window.__bmUniKara;
    if (!uk || uk.__kv14Wrapped) return;
    uk.__kv14Wrapped = true;
    var og = uk.getPopState;
    uk.getPopState = function(){
      var s = og ? og.apply(this, arguments) : {};
      if (!s || typeof s !== 'object') s = {};
      if (S.active && S.cover.manual){
        s.showCover = !!S.cover.show;
        s.coverPos = { x: S.cover.x, y: S.cover.y, s: S.cover.size };
      }
      return s;
    };
    var oh = uk.handleCmd;
    uk.handleCmd = function(msg){
      var r = oh ? oh.apply(this, arguments) : undefined;
      if (msg && msg.key === 'cover'){
        if (S.cover.manual){
          S.cover.show = !S.cover.show;
          saveS(); syncCoverUi();
        }
        try{ applyCover(true); syncCoverStatus(); }catch(e){}
      }
      return r;
    };
  }

  /* ---------------- 事件绑定（一次性） ---------------- */
  function bindUi(){
    var on = function(id, fn){
      var el = $(id);
      if (el && !el.__kv14Bound){ el.__kv14Bound = true; el.addEventListener('click', function(e){ try{ e.stopPropagation(); }catch(_){} fn(e); }); }
    };
    on('kv14Play', function(){
      // 复用原生播放逻辑（与主界面/全屏/独立窗口同一份）
      if (typeof window.__bmToggleMixer === 'function'){} // noop
      clickEl('btnMvPlay');
      setTimeout(syncPlayBtn, 60);
      setTimeout(syncPlayBtn, 260);
    });
    on('kv14Prev', function(){ clickEl('btnPrev'); });
    on('kv14Next', function(){ clickEl('btnNext'); });
    on('kv14Restart', function(){ clickEl('btnKtvRestart'); });
    on('kv14Skip', function(){ clickEl('btnKtvNext'); });
    on('kv14Lyric', function(){
      var kt = $('ktvLayer');
      var curOn = !!(kt && !kt.classList.contains('off'));
      setLyricPref(!curOn);
    });
    on('kv14Cover', function(){ if (S.sheetOpen && S.sheetTab === 'cover') closeSheet(); else openSheet('cover'); });
    on('kv14SheetBtn', function(){ if (S.sheetOpen && S.sheetTab === 'kara') closeSheet(); else openSheet('kara'); });
    on('kv14Mixer', function(){ toggleMixer(); });
    on('kv14Qual', function(){ toggleQual(); });
    on('kv14List', function(){ toggleList(); });
    on('kv14Ep', function(){ toggleEp(); });
    on('kv14Pop', function(){ clickEl('btnKtvPopOut'); });
    on('kv14SheetClose', function(){ closeSheet(); });
    on('kv14QualClose', function(){ hideQual(); });
    on('kv14CoverReset', function(){
      S.cover = { manual: DEF_COVER.manual, show: DEF_COVER.show, x: DEF_COVER.x, y: DEF_COVER.y, size: DEF_COVER.size };
      saveS(); syncCoverUi(); S.lastCoverSig = '';
      if (S.active){ suppressW4(true); syncCoreCover(); applyCover(true); }
      syncCoverStatus();
    });
    // 封面位置预设按钮（在抽屉内，直接被已有 stopPropagation 拦住，必须直接绑定）
    document.querySelectorAll('[data-kvcoverpreset]').forEach(function(b){
      if (b.__kv14Bound) return;
      b.__kv14Bound = true;
      b.addEventListener('click', function(e){
        try{ e.stopPropagation(); }catch(_){}
        applyCoverPreset(b.getAttribute('data-kvcoverpreset'));
      });
    });

    // 抽屉标签
    var sh = $('kv14Sheet');
    if (sh && !sh.__kv14Bound){
      sh.__kv14Bound = true;
      sh.addEventListener('click', function(e){
        var t = e.target && e.target.closest ? e.target.closest('[data-kvtab]') : null;
        if (t){ switchTab(t.getAttribute('data-kvtab')); syncDockState(); }
      });
      sh.addEventListener('click', function(e){ try{ e.stopPropagation(); }catch(_){} });
    }
    // 进度条点击 / 拖动
    var bar = $('kv14ProgBar');
    if (bar && !bar.__kv14Bound){
      bar.__kv14Bound = true;
      var seekTo = function(ev){
        var a = $('audio'); if (!a) return;
        var dur = Number(a.duration); if (!isFinite(dur) || dur <= 0) return;
        var r = bar.getBoundingClientRect();
        var ratio = clamp((ev.clientX - r.left) / Math.max(1, r.width), 0, 1);
        try{ a.currentTime = ratio * dur; }catch(e){}
        S.progPct = ''; syncProgress();
      };
      bar.addEventListener('click', seekTo);
      bar.addEventListener('pointerdown', function(e){
        try{ bar.setPointerCapture(e.pointerId); }catch(_){}
        seekTo(e);
        var mv = function(ev){ seekTo(ev); };
        var up = function(){ bar.removeEventListener('pointermove', mv); bar.removeEventListener('pointerup', up); };
        bar.addEventListener('pointermove', mv);
        bar.addEventListener('pointerup', up);
      });
    }
    // 封面控件
    var bindCk = function(id, ev, fn){
      var el = $(id);
      if (el && !el.__kv14Bound){ el.__kv14Bound = true; el.addEventListener(ev, fn); }
    };
    bindCk('kv14CoverShow', 'change', function(){
      S.cover.show = !!this.checked;
      markCoverManual();
      saveS(); syncCoverUi(); applyCover(true); syncCoreCover(); syncCoverStatus();
    });
    bindCk('kv14CoverManual', 'change', function(){ onManualChange(!!this.checked); });
    var bindRng = function(id, apply){
      var el = $(id);
      if (el && !el.__kv14Bound){
        el.__kv14Bound = true;
        var h = function(){ var _v = Number(el.value); markCoverManual(); apply(_v); saveS(); syncCoverUi(); applyCover(true); syncCoverStatus(); };
        el.addEventListener('input', h);
        el.addEventListener('change', h);
      }
    };
    bindRng('kv14CoverSize', function(v){ S.cover.size = clamp((Number(v) || 24) / 100, 0.08, 0.80); });
    bindRng('kv14CoverX', function(v){ S.cover.x = clamp((Number(v) || 0) / 100, 0, 1); });
    bindRng('kv14CoverY', function(v){ S.cover.y = clamp((Number(v) || 0) / 100, 0, 0.95); });
    // 伴奏来源同步（与原生 #selKtvAudio 双向）
    var acc = $('kv14AccompSel');
    if (acc && !acc.__kv14Bound){
      acc.__kv14Bound = true;
      acc.addEventListener('change', function(){
        var src = $('selKtvAudio'); if (!src) return;
        src.value = acc.value;
        try{ src.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
      });
    }
    var accSrc = $('selKtvAudio');
    if (accSrc && !accSrc.__kv14SyncBound){
      accSrc.__kv14SyncBound = true;
      accSrc.addEventListener('change', function(){ syncAccompSel(); });
    }
    // 点击 K 歌窗其它区域：收起抽屉 / 清晰度面板
    var win = $('mvWin');
    if (win && !win.__kv14ClickBound){
      win.__kv14ClickBound = true;
      win.addEventListener('click', function(e){
        if (!S.active) return;
        var t = e.target;
        if (!t || !t.closest) return;
        if (S.sheetOpen && !t.closest('#kv14Sheet') && !t.closest('#kv14Dock')) closeSheet();
        if (!t.closest('#kv14QualPanel') && !t.closest('#kv14Qual')) hideQual();
      });
    }
    document.addEventListener('click', function(e){
      if (!S.active) return;
      var t = e.target;
      if (t && t.closest && (t.closest('#mvWin') || t.closest('#kv14Sheet') || t.closest('#kv14Dock') || t.closest('#fxsDrawer') || t.closest('#episodePop') || t.closest('#mixerPop'))) return;
      if (S.sheetOpen) closeSheet();
      hideQual();
    }, false);
    // 窗口尺寸变化：重算封面（防抖，无 rAF 循环）
    var rzT = 0;
    window.addEventListener('resize', function(){
      if (!S.active) return;
      clearTimeout(rzT);
      rzT = setTimeout(function(){ S.lastCoverSig = ''; applyCover(true); }, 80);
    });
    // 包装 __epOpen：确保打开后仍内嵌在 K 歌窗且无全屏类
    var origEp = window.__epOpen;
    if (typeof origEp === 'function' && !origEp.__kv14Wrapped){
      var wrapped = function(){
        var r = origEp.apply(this, arguments);
        try{ hostEpisode(); }catch(e){}
        return r;
      };
      wrapped.__kv14Wrapped = true;
      window.__epOpen = wrapped;
    }
  }

  /* ---------------- 定时巡检（200ms，无变化不写 DOM） ---------------- */
  function tick(){
    var open = false;
    try{ open = isKaraOpen(); }catch(e){ open = false; }
    if (open && !S.active) activate();
    else if (!open && S.active) deactivate();
    if (!S.active) return;
    try{
      hostDrawer();
      hostMixer();
      if ($('episodePop') && (!$('episodePop').classList.contains('hidden') || $('episodePop').parentNode !== $('mvWin'))) hostEpisode();
      mountSheet();
      syncCoreCover();
      ensureLyricOn();
      applyCover(false);
      syncPlayBtn();
      syncProgress();
      syncDockState();
      syncAccompSel();
      syncCoverStatus();
    }catch(e){}
  }

  /* ---------------- 启动 ---------------- */
  loadS();
  buildDom();
  bindUi();
  installPopBridge();
  // 核心对象可能晚一步（片段在主脚本之后，已存在；保险再装一次）
  setTimeout(installPopBridge, 600);
  setTimeout(function(){
    try{ syncControlsUi(); }catch(e){}
  }, 300);
  setInterval(tick, TICK_MS);
  tick();

  window.__bmW14K = {
    version: '14K',
    state: function(){
      return {
        active: S.active, cover: JSON.parse(JSON.stringify(S.cover)), lyricPref: S.lyricPref,
        sheetOpen: S.sheetOpen, sheetTab: S.sheetTab, qualKey: S.qualKey,
        w4WasEnabled: S.w4WasEnabled, autoAvoidBefore: S.autoAvoidBefore,
        dock: !!$('kv14Dock'), sheet: !!$('kv14Sheet'), qual: !!$('kv14QualPanel')
      };
    },
    getCover: function(){ return JSON.parse(JSON.stringify(S.cover)); },
    setCover: function(p){
      if (!p || typeof p !== 'object') return this.getCover();
      if (typeof p.manual === 'boolean') S.cover.manual = p.manual;
      if (typeof p.show === 'boolean') S.cover.show = p.show;
      if (p.x != null) S.cover.x = clamp(num(p.x, S.cover.x), 0, 1);
      if (p.y != null) S.cover.y = clamp(num(p.y, S.cover.y), 0, 0.95);
      if (p.size != null) S.cover.size = clamp(num(p.size, S.cover.size), 0.08, 0.80);
      saveS(); syncCoverUi();
      if (S.active){ applyCover(true); syncCoreCover(); }
      syncCoverStatus();
      return this.getCover();
    },
    setManual: function(on){ onManualChange(!!on); return this.getCover(); },
    openSheet: openSheet,
    closeSheet: closeSheet,
    syncCover: function(){ S.lastCoverSig = ''; applyCover(true); return true; },
    popState: function(){ try{ return window.__bmUniKara ? window.__bmUniKara.getPopState() : null; }catch(e){ return null; } },
    defaults: function(){ return JSON.parse(JSON.stringify(DEF_COVER)); }
  };
})();
