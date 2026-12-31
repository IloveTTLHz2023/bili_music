
(function(){
  'use strict';
  if (window.__bmKtvW18Init) return;
  window.__bmKtvW18Init = true;

  var VERSION = 'w18k-1';
  var TICK_MS = 250;
  var MODES = ['plain', 'vinyl', 'cd', 'pulse'];
  var NAMES = { plain: '纯封面（方/圆角）', vinyl: '黑胶唱片（旋转）', cd: 'CD 镜面（旋转）', pulse: '律动光环' };
  var LS_STYLE = 'bm_kv18_cov_style';   // ''/缺省 = 跟随全屏统一封面样式；否则 plain/vinyl/cd/pulse
  var LS_LFS = 'bm_kv18_lyr_scale';     // 歌词字号乘数（70~150 → 0.7~1.5）

  var S = {
    pref: '',
    lyrScale: 1,
    mode: '',
    dragging: '',
    ringMoved: false,
    lastFollow: '',
    lastFs: null,
    sheetBound: false
  };

  function $(id){ return document.getElementById(id); }
  function clamp(v, a, b){ var n = Number(v); if (!isFinite(n)) n = a; return Math.max(a, Math.min(b, n)); }
  function on(t, fn, opt){
    try{ if (t && !t.__bmKtvW18On){ t.__bmKtvW18On = true; t.addEventListener('click', fn); } }catch(e){}
  }

  /* ---------------- 本地偏好（仅 UI 偏好，与现有片段同策略；测试用独立 profile） ---------------- */
  function loadPrefs(){
    try{
      var st = localStorage.getItem(LS_STYLE);
      if (st === 'plain' || st === 'vinyl' || st === 'cd' || st === 'pulse') S.pref = st;
      else if (st === 'auto') S.pref = '';
      var sc = Number(localStorage.getItem(LS_LFS));
      if (isFinite(sc) && sc >= 0.7 && sc <= 1.5) S.lyrScale = sc;
    }catch(e){}
  }
  function savePrefs(){
    try{
      if (S.pref) localStorage.setItem(LS_STYLE, S.pref);
      else localStorage.setItem(LS_STYLE, 'auto');
      localStorage.setItem(LS_LFS, String(S.lyrScale));
    }catch(e){}
  }

  /* ---------------- K 歌窗口是否打开（与 W14-K 同源判定） ---------------- */
  function isKtvOpen(){
    try{
      var win = $('mvWin');
      if (!win || win.classList.contains('hidden')) return false;
      if (win.classList.contains('ktv-detached-hide')) return false;
      var b = $('btnMvKtv');
      if (b) return String(b.textContent || '').trim() === 'MV';
      return win.classList.contains('uk-active');
    }catch(e){ return false; }
  }

  /* ---------------- 封面盘：把 #ukCoverImg 收进 .uk-disc.cover-wrap（复用统一封面类） ---------------- */
  function ensureDisc(){
    var box = $('ukCoverBox'), img = $('ukCoverImg');
    if (!box || !img) return null;
    var disc = box.querySelector(':scope > .uk-disc') || box.querySelector('.uk-disc');
    if (!disc){
      disc = document.createElement('div');
      disc.className = 'uk-disc cover-wrap m-plain';
      disc.setAttribute('role', 'button');
      disc.setAttribute('aria-label', 'K 歌封面样式');
      disc.title = '点一下切换封面样式：纯封面 → 黑胶唱片 → CD 镜面 → 律动光环';
      var ring = box.querySelector('.uk-ring');
      if (ring && ring.parentNode === box) box.insertBefore(disc, ring.nextSibling);
      else box.appendChild(disc);
      disc.addEventListener('click', function(e){
        try{ e.stopPropagation(); }catch(_){}
        cycleStyle();
      });
      disc.addEventListener('pointerdown', function(e){ try{ e.stopPropagation(); }catch(_){} });
    }
    if (img.parentNode !== disc){
      try{ disc.appendChild(img); }catch(e){}
    }
    if (img.getAttribute('draggable') !== 'false') img.setAttribute('draggable', 'false');
    return disc;
  }

  /* ---------------- 封面样式解析 / 应用 ---------------- */
  function unifiedCoverSel(){
    return $('fxStageCoverSel') || $('selFxCoverMode') || null;
  }
  function resolveMode(){
    /* W46 统一：大屏（全屏 #fxCoverSel/#selFxCoverMode）的统一封面选择器是唯一事实源；
       K 歌手动 pref(bm_kv18_cov_style) 仅在同文档拿不到全屏选择器时兜底。
       原实现 pref 优先 → 用户此前单击 K 歌封面留下的 'vinyl' 永久压过全屏 'plain'（一个信封一个唱片），
       且全屏再改形态时 K 歌不再跟随。 */
    var sel = unifiedCoverSel();
    if (sel){
      var v = String(sel.value || '');
      if (v === 'mv' || !v) v = 'plain';
      if (v === 'pulse') return 'pulse';
      if (MODES.indexOf(v) >= 0) return v;
    }
    if (S.pref && MODES.indexOf(S.pref) >= 0) return S.pref;
    return 'plain';
  }
  function audioPlaying(){
    try{ var a = $('audio'); return !!(a && !a.paused && !a.ended); }catch(e){ return false; }
  }
  function applyStyle(force){
    var disc = ensureDisc();
    if (!disc) return;
    var mode = resolveMode();
    if (mode !== S.mode || force){
      S.mode = mode;
      var box = $('ukCoverBox');
      for (var i = 0; i < MODES.length; i++){
        var m = MODES[i];
        disc.classList.toggle('m-' + m, m === mode);
      }
      disc.setAttribute('data-uk-style', mode);
      if (box) box.setAttribute('data-uk-style', mode);
      syncStyleUi();
    }
    var playing = audioPlaying();
    if (disc.classList.contains('spinning') !== playing) disc.classList.toggle('spinning', playing);
  }
  function setStyle(mode, silent){
    if (mode === 'auto' || !mode){
      S.pref = '';
    } else if (MODES.indexOf(mode) >= 0){
      S.pref = mode;
    } else return S.mode;
    savePrefs();
    /* W46 统一：K 歌单击切形态（A1）同步写回大屏统一选择器，两端形态/特效一致；
       选择「跟随全屏(auto)」只清 K 歌 pref、不改全屏选择。 */
    try{
      var _sel = unifiedCoverSel();
      if (_sel && S.pref && MODES.indexOf(S.pref) >= 0 && String(_sel.value || '') !== S.pref){
        var _has = false, _opts = _sel.options || [];
        for (var _i = 0; _i < _opts.length; _i++){ if (String(_opts[_i].value) === S.pref){ _has = true; break; } }
        if (_has){ _sel.value = S.pref; _sel.dispatchEvent(new Event('change', { bubbles: true })); }
      }
    }catch(_e){}
    applyStyle(true);
    if (!silent){ try{ if (typeof toast === 'function') toast('K 歌封面：' + (S.pref ? NAMES[S.pref] : '跟随全屏统一封面样式'), 1400); }catch(e){} }
    return S.mode;
  }
  function cycleStyle(){
    var cur = resolveMode();
    var nx = MODES[(MODES.indexOf(cur) + 1) % MODES.length];
    return setStyle(nx, false);
  }

  /* ---------------- 律动环宿主：把唯一主画布 #coverFx 临时挂到 K 歌封面容器 ---------------- */
  function stageOn(){
    var st = $('fxStage');
    if (!st) return false;
    if (st.classList.contains('on')) return true;
    try{ return st.getAttribute('aria-hidden') === 'false'; }catch(e){ return false; }
  }
  function ensureRingHost(){
    var fx = $('coverFx');
    if (!fx) return;
    var box = $('ukCoverBox');
    var home = $('coverStage');
    var win = $('mvWin');
    var want = !!(box && win && isKtvOpen() && !stageOn() && !win.classList.contains('ktv-detached-hide'));
    if (want){
      if (fx.parentNode !== box){
        var disc = box.querySelector(':scope > .uk-disc') || box.querySelector('.uk-disc');
        try{
          if (disc && disc.parentNode === box) box.insertBefore(fx, disc);
          else box.appendChild(fx);
          S.ringMoved = true;
        }catch(e){}
      }
    } else if (fx.parentNode && fx.parentNode.id === 'ukCoverBox'){
      try{
        if (home){
          if (home.firstChild) home.insertBefore(fx, home.firstChild);
          else home.appendChild(fx);
        } else document.body.appendChild(fx);
        S.ringMoved = false;
      }catch(e){}
    }
  }

  /* ---------------- K 歌抽屉内补齐手动控制：封面样式 + 统一特效总控入口 + 歌词字号 ---------------- */
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' })[c]; }); }
  function injectSheetUi(){
    var sh = $('kv14Sheet');
    if (!sh) return;
    // 1) 封面 tab：封面样式组
    var coverPane = sh.querySelector('.kv14-pane[data-kvpane="cover"]');
    if (coverPane && !$('kv18StyleGrp')){
      var g = document.createElement('div');
      g.id = 'kv18StyleGrp';
      g.className = 'kv18-grp';
      g.innerHTML = ''
        + '<b>封面样式（与主界面 / 全屏统一封面系统同一套：纯封面 / 黑胶唱片 / CD 镜面 / 律动光环，外框形状随封面形状）</b>'
        + '<div class="kv14-line kv18-styles">'
        +   '<button type="button" class="kv14-b kv18-sbtn" data-kv18-style="plain" title="方形/圆角纯封面">纯封面</button>'
        +   '<button type="button" class="kv14-b kv18-sbtn" data-kv18-style="vinyl" title="黑胶唱片（播放时旋转）">黑胶唱片</button>'
        +   '<button type="button" class="kv14-b kv18-sbtn" data-kv18-style="cd" title="CD 镜面（播放时旋转 + 彩虹反光）">CD 镜面</button>'
        +   '<button type="button" class="kv14-b kv18-sbtn" data-kv18-style="pulse" title="隐藏封面，只留圆形律动光晕">律动光环</button>'
        +   '<button type="button" class="kv14-b kv18-follow" id="kv18FollowBtn" title="不单独指定，跟随全屏/统一封面样式设置">跟随全屏</button>'
        + '</div>'
        + '<div class="kv14-tip" id="kv18StyleTip">—</div>'
        + '<div class="kv14-line" style="margin-top:6px">'
        +   '<button type="button" class="kv14-b" id="kv18OpenPanel" title="打开统一特效总控：特效 / 封面外框 / 封面显示与位置 / 歌词 / 自动方案">🎛 打开统一特效总控</button>'
        + '</div>';
      coverPane.insertBefore(g, coverPane.firstChild);
    }
    // 2) 画面与字幕 tab：歌词字号乘数
    var lookPane = sh.querySelector('.kv14-pane[data-kvpane="look"]');
    if (lookPane && !$('kv18LyrGrp')){
      var lg = document.createElement('div');
      lg.id = 'kv18LyrGrp';
      lg.className = 'kv18-grp';
      lg.innerHTML = ''
        + '<b>歌词字号（K 歌窗内手动缩放，乘在自动字号上）</b>'
        + '<div class="kv14-row2"><span>字号</span>'
        +   '<input type="range" id="kv18LyrSize" min="70" max="150" step="5" value="' + Math.round(S.lyrScale * 100) + '">'
        +   '<b id="kv18LyrSizeV">' + Math.round(S.lyrScale * 100) + '%</b></div>'
        + '<div class="kv14-line" style="margin-top:6px">'
        +   '<button type="button" class="kv14-b" id="kv18LyrReset">恢复自动字号</button>'
        + '</div>';
      lookPane.insertBefore(lg, lookPane.firstChild);
    }
    if (!S.sheetBound && !sh.__bmKtvW18Bound){
      sh.__bmKtvW18Bound = true;
      S.sheetBound = true;
      sh.addEventListener('click', function(e){
        var t = e.target;
        if (!t || !t.closest) return;
        var sb = t.closest('[data-kv18-style]');
        if (sb){ try{ e.stopPropagation(); }catch(_){} setStyle(sb.getAttribute('data-kv18-style')); return; }
        var fb = t.closest('#kv18FollowBtn');
        if (fb){ try{ e.stopPropagation(); }catch(_){} setStyle('auto'); return; }
        var op = t.closest('#kv18OpenPanel');
        if (op){ try{ e.stopPropagation(); }catch(_){} openEffectsPanel(); return; }
        var lr = t.closest('#kv18LyrReset');
        if (lr){ try{ e.stopPropagation(); }catch(_){} applyLyrScale(100); return; }
      });
      sh.addEventListener('input', function(e){
        var t = e.target;
        if (t && t.id === 'kv18LyrSize'){ try{ e.stopPropagation(); }catch(_){} applyLyrScale(Number(t.value)); }
      });
      sh.addEventListener('change', function(e){
        var t = e.target;
        if (t && t.id === 'kv18LyrSize'){ try{ e.stopPropagation(); }catch(_){} applyLyrScale(Number(t.value)); }
      });
    }
  }
  function openEffectsPanel(){
    try{
      if (window.__bmW15E && typeof window.__bmW15E.openPanel === 'function'){ window.__bmW15E.openPanel('auto'); return true; }
    }catch(e){}
    try{ var b = $('bmW15eUkBtn'); if (b){ b.click(); return true; } }catch(e2){}
    return false;
  }
  function syncStyleUi(){
    var tip = $('kv18StyleTip');
    var follow = $('kv18FollowBtn');
    var btns = document.querySelectorAll('#kv14Sheet [data-kv18-style]');
    var cur = S.mode || resolveMode();
    for (var i = 0; i < btns.length; i++){
      var on = btns[i].getAttribute('data-kv18-style') === cur && !!S.pref;
      if (btns[i].classList.contains('on') !== on) btns[i].classList.toggle('on', on);
    }
    if (follow && follow.classList.contains('on') !== !S.pref) follow.classList.toggle('on', !S.pref);
    if (tip){
      var u = unifiedCoverSel();
      var uv = u ? String(u.value || '') : '';
      var txt = S.pref
        ? ('当前：手动指定「' + (NAMES[cur] || cur) + '」（点「跟随全屏」可恢复跟随统一封面样式）')
        : ('当前：跟随全屏统一封面样式（' + (NAMES[cur] || cur) + (uv ? ' · 全屏选择：' + uv : '') + '）');
      if (tip.textContent !== txt) tip.textContent = txt;
    }
  }
  function applyLyrScale(v){
    S.lyrScale = clamp(Number(v) || 100, 70, 150) / 100;
    savePrefs();
    var kt = $('ktvLayer');
    if (kt){
      if (Math.abs(S.lyrScale - 1) < 0.001){
        if (kt.style.getPropertyValue('--kv18-lfs')) kt.style.removeProperty('--kv18-lfs');
      } else {
        kt.style.setProperty('--kv18-lfs', S.lyrScale.toFixed(2));
      }
    }
    var r = $('kv18LyrSize'), lab = $('kv18LyrSizeV');
    var pct = Math.round(S.lyrScale * 100);
    if (r && Number(r.value) !== pct) r.value = String(pct);
    if (lab) lab.textContent = pct + '%';
  }
  /* 把字号乘数落到 K 歌歌词层（乘在自动字号 --ktv-fs 上，不覆盖它，与全局自定义歌词字号兼容） */
  function injectLyricScaleCss(){
    if ($('bmKtvW18ScaleCss')) return;
    var st = document.createElement('style');
    st.id = 'bmKtvW18ScaleCss';
    st.textContent = 'html body #mvWin #ktvLayer{ font-size: calc(var(--ktv-fs, 44px) * var(--kv18-lfs, 1)) !important; }';
    (document.head || document.documentElement).appendChild(st);
  }

  /* ---------------- 拖拽 / 缩放：类名 + 冻结字号/进度 + 暂停 FLIP ---------------- */
  function snapshotFreeze(){
    var win = $('mvWin'), kt = $('ktvLayer');
    if (!win || !kt) return;
    try{
      var fs = getComputedStyle(kt).fontSize || '';
      if (fs) win.style.setProperty('--uk-fs-freeze', fs);
      var p = getComputedStyle(kt).getPropertyValue('--p');
      if (!p) p = kt.style.getPropertyValue('--p');
      p = String(p || '').trim() || '0%';
      win.style.setProperty('--uk-p-freeze', p);
    }catch(e){}
  }
  function disableFlip(){
    var box = $('ukCoverBox'), wrap = $('bm16UkCoverWrap');
    try{
      if (box && box.__bm16Wrapped){ box.__w18FlipWas = true; box.__bm16Wrapped = false; }
      if (wrap && typeof wrap.getAnimations === 'function'){
        wrap.getAnimations().forEach(function(a){ try{ a.cancel(); }catch(_){} });
      }
    }catch(e){}
  }
  function restoreFlip(){
    var box = $('ukCoverBox');
    try{
      if (box && box.__w18FlipWas){
        box.__w18FlipWas = false;
        box.__bm16LastRect = null;
        box.__bm16Wrapped = true;
      }
    }catch(e){}
  }
  function beginGesture(kind){
    var win = $('mvWin');
    if (!win) return;
    if (S.dragging === kind) return;
    S.dragging = kind;
    win.classList.add(kind);
    snapshotFreeze();
    disableFlip();
  }
  function onDown(e){
    try{
      if (!e) return;
      if (e.pointerType === 'mouse' && e.button !== 0) return;
      var t = e.target;
      if (!t || !t.closest) return;
      var win = $('mvWin');
      if (!win || win.classList.contains('hidden')) return;
      if (t.closest('#mvResize, .uk-rh')){ beginGesture('uk-resizing'); }
      else if (t.closest('#mvBar') && !t.closest('button,select,label,input,a')){ beginGesture('uk-dragging'); }
    }catch(err){}
  }
  function finishGesture(){
    var win = $('mvWin');
    S.dragging = '';
    if (win){
      win.classList.remove('uk-dragging', 'uk-resizing');
      win.style.removeProperty('--uk-fs-freeze');
      win.style.removeProperty('--uk-p-freeze');
    }
    restoreFlip();
  }
  var upTimer = 0;
  function onUp(){
    if (upTimer) clearTimeout(upTimer);
    // 让核心自己的 pointerup（保存 rect / 清理 uk-resizing）先跑完，再统一收尾
    upTimer = setTimeout(function(){ upTimer = 0; try{ finishGesture(); }catch(e){} }, 0);
  }
  function bindGestures(){
    // 只在启动时绑定一次（不可在首次 pointerup 里移除，否则后续拖拽再也收不到 up）
    window.addEventListener('pointerdown', onDown, true);
    window.addEventListener('pointerup', onUp, true);
    window.addEventListener('pointercancel', onUp, true);
    window.addEventListener('blur', onUp, true);
  }

  /* ---------------- 统一封面样式变化时同步（跟随全屏模式） ---------------- */
  function bindUnifiedSync(){
    var ids = ['fxStageCoverSel', 'selFxCoverMode'];
    ids.forEach(function(id){
      var el = $(id);
      if (el && !el.__bmKtvW18Sync){
        el.__bmKtvW18Sync = true;
        el.addEventListener('change', function(){
          if (!S.pref) applyStyle(true);
        });
      }
    });
  }

  /* ---------------- 轻量巡检（250ms，无变化不写 DOM；无 rAF） ---------------- */
  function tick(){
    try{
      ensureDisc();
      injectSheetUi();
      ensureRingHost();
      applyStyle(false);
      var win = $('mvWin');
      if (win && (win.classList.contains('uk-dragging') || win.classList.contains('uk-resizing'))){
        if (!win.style.getPropertyValue('--uk-fs-freeze')){ snapshotFreeze(); disableFlip(); }
      } else if (S.dragging){
        // 核心 uk-rh 已先松手/类被移除：补一次收尾
        finishGesture();
      }
      if (S.lyrScale !== 1){
        var kt = $('ktvLayer');
        if (kt && !kt.style.getPropertyValue('--kv18-lfs')) kt.style.setProperty('--kv18-lfs', S.lyrScale.toFixed(2));
      }
      bindUnifiedSync();
    }catch(e){}
  }

  /* ---------------- 启动 ---------------- */
  loadPrefs();
  injectLyricScaleCss();
  applyLyrScale(Math.round(S.lyrScale * 100));
  ensureDisc();
  bindGestures();
  bindUnifiedSync();
  setInterval(tick, TICK_MS);
  tick();

  window.__bmKtvW18 = {
    version: VERSION,
    state: function(){
      var disc = document.querySelector('#ukCoverBox > .uk-disc');
      var fx = $('coverFx');
      var win = $('mvWin');
      return {
        version: VERSION,
        ktv: isKtvOpen(),
        pref: S.pref,
        mode: S.mode || resolveMode(),
        disc: !!disc,
        discCls: disc ? disc.className : '',
        spinning: !!(disc && disc.classList.contains('spinning')),
        ringHost: fx && fx.parentNode ? (fx.parentNode.id || fx.parentNode.className) : '',
        ringMoved: !!S.ringMoved,
        dragging: S.dragging,
        winCls: win ? win.className : '',
        lyrScale: S.lyrScale
      };
    },
    setStyle: setStyle,
    cycleStyle: cycleStyle,
    openPanel: openEffectsPanel,
    applyLyrScale: applyLyrScale,
    _tick: tick
  };
})();
