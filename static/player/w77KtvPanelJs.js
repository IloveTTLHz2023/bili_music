
/* W77 下一阶段 K 歌面板逻辑（幂等；只追加；复用 W76 模式条 / W24 #bmKtv24Sheet / StageAuto / W73 / W18，不另造状态键）
 * - 模式条加「K歌面板」入口：打开/收起 W24 K 歌底部面板（点歌·歌词·伴奏·特效自动·调音·外观）
 * - 在 W24 K 歌面板「特效自动」页顶部插入「K歌自动画面 · 自动封面 · 特效自动挡」一组：
 *   自动画面风格（StageAuto 场景预设）、自动封面 / 自动选背景 / 特效自动挡（StageAuto/W18 现有 API）、按画面重判、完整外观（W73）
 * - 所有状态只走现有 API：__bmStageAuto（bm_stageauto_w24_v1）/ __bmFxCtlW18 / __w73Appear；绝不写 layers_main / bm_layers_main
 * - 给可见 K 歌歌词层译文节点补 bm-w5-ktv-tr 语义类（W24 下真实译文/注音节点为 #fxStageCurTr/#fxStageCurPhon 等）
 */
(function(){
  if (window.__w77KtvPanel && window.__w77KtvPanel.__inited) return;
  var VERSION = 'w77-1';
  var TABS = ['order', 'lyric', 'accomp', 'fx', 'mix', 'look'];
  var PRESET_FALLBACK = ['mv_clean', 'gmv_badge', 'ktv_stage', 'stagger_lr', 'immersive_ring', 'minimal_side'];
  var S = { lastTab: 'fx', ticking: false, moTimer: 0 };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function sa(){ try{ return window.__bmStageAuto || null; }catch(e){ return null; } }
  function w24(){ try{ return window.__bmKtvW24 || null; }catch(e){ return null; } }
  function w18(){ try{ return window.__bmFxCtlW18 || null; }catch(e){ return null; } }
  function win(){ return $('mvWin'); }
  function setTxt(el, s){ if (el && el.textContent !== s) el.textContent = s; }
  function setBtn(id, text, on){
    var b = $(id); if (!b) return;
    if (b.textContent !== text) b.textContent = text;
    if (b.classList.contains('on') !== !!on) b.classList.toggle('on', !!on);
    try{ b.setAttribute('aria-pressed', on ? 'true' : 'false'); }catch(e){}
  }

  /* ===================== 1) 模式条入口：K歌面板 ===================== */
  function sheetOpen(){
    var r = $('bmKtv24Root');
    return !!(r && r.classList.contains('bm24-sheet-open'));
  }
  function syncPanelBtn(){
    var b = $('w77KtvPanelBtn'); if (!b) return;
    var on = sheetOpen();
    if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
    try{ b.setAttribute('aria-pressed', on ? 'true' : 'false'); }catch(e){}
  }
  function ensureBarBtn(){
    var bar = $('w76KtvModeBar'); if (!bar) return null;
    var old = $('w77KtvPanelBtn'); if (old && old.parentNode === bar) return old;
    var sep = document.createElement('span'); sep.className = 'w76-sep'; sep.id = 'w77KpSep';
    var b = document.createElement('button');
    b.type = 'button'; b.id = 'w77KtvPanelBtn'; b.className = 'w76-kb w77-kp';
    b.title = '打开 / 收起 K歌面板（点歌 · 歌词 · 伴奏 · 自动画面与封面 · 调音 · 外观）';
    b.textContent = 'K歌面板';
    b.addEventListener('click', function(ev){
      ev.preventDefault(); ev.stopPropagation();
      togglePanel();
    }, true);
    bar.appendChild(sep); bar.appendChild(b);
    return b;
  }
  function togglePanel(){
    if (sheetOpen()){ closePanel(); return false; }
    return !!openPanel(S.lastTab);
  }
  function openPanel(tab){
    var w = w24();
    if (tab && TABS.indexOf(tab) < 0) tab = null;
    if (!tab) tab = TABS.indexOf(S.lastTab) >= 0 ? S.lastTab : 'fx';
    if (w && typeof w.openSheet === 'function'){
      try{ w.openSheet(tab); }catch(e){}
      S.lastTab = tab;
    } else {
      /* 无 W24 时退回旧「K歌高级」工具条（不重写 #mvTools，仅取消隐藏） */
      var mt = $('mvTools'); if (mt) mt.classList.remove('hidden');
      var mp = $('mvToolsPill'); if (mp) mp.style.display = 'inline-flex';
    }
    ensureAutoGroup(); syncAutoGroup(); syncPanelBtn();
    return sheetOpen();
  }
  function closePanel(){
    var w = w24();
    try{
      if (w && typeof w.closeSheet === 'function') w.closeSheet();
      else { var r = $('bmKtv24Root'); if (r) r.classList.remove('bm24-sheet-open'); }
    }catch(e){}
    syncPanelBtn();
    return sheetOpen();
  }

  /* ===================== 2) K 歌面板内：自动画面 / 自动封面 / 特效自动挡（一组） ===================== */
  function bindClick(id, fn){
    var b = $(id); if (!b || b.__w77Bound) return;
    b.__w77Bound = true;
    b.addEventListener('click', function(ev){ ev.preventDefault(); ev.stopPropagation(); try{ fn(); }catch(e){} });
  }
  function ensureAutoGroup(){
    var pane = document.querySelector('#bmKtv24Sheet [data-bm24-pane="fx"]');
    if (!pane) return null;
    var fxSec = pane.querySelector('.bm24-sec');
    if (fxSec && !fxSec.id) fxSec.id = 'w77AutoFxSec';
    var g = $('w77AutoGroup');
    if (g && g.parentNode === pane) return g;
    if (g && g.parentNode) g.parentNode.removeChild(g);
    g = document.createElement('div');
    g.id = 'w77AutoGroup'; g.className = 'bm24-sec w77-auto-grp';
    g.innerHTML =
      '<div class="bm24-sec-t"><span>K歌自动画面 · 自动封面 · 特效自动挡</span><span>复用 StageAuto · 仅作用 K歌/舞台</span></div>' +
      '<div class="w77-row"><span class="w77-lb">自动画面风格</span>' +
        '<select class="bm24-sel w77-sel" id="w77AutoStyleSel" aria-label="K歌自动画面风格" title="复用 StageAuto 场景预设：自动推荐或指定画面风格（只作用 K歌/舞台）"></select>' +
      '</div>' +
      '<div class="w77-row">' +
        '<button type="button" class="bm24-btn" id="w77AutoCoverBtn" aria-pressed="false" title="切换 StageAuto 自动封面托管（自动避让 / 自动隐藏判断）">自动封面：—</button>' +
        '<button type="button" class="bm24-btn" id="w77AutoBgBtn" aria-pressed="false" title="切换 StageAuto 自动背景托管（按场景自动选背景 / 背景特效）">自动选背景：—</button>' +
        '<button type="button" class="bm24-btn" id="w77AutoAllBtn" aria-pressed="false" title="特效自动挡总开关（复用 W18 / StageAuto 自动挡，不改首页手动特效）">特效自动挡：—</button>' +
      '</div>' +
      '<div class="w77-row">' +
        '<button type="button" class="bm24-btn" id="w77AutoReapply" title="按当前画面特征立即重新判定并应用（StageAuto.direct）">按画面重判</button>' +
        '<button type="button" class="bm24-btn" id="w77OpenW73" title="打开完整外观面板（K歌范围：舞台 / 环形 / 背景 / 歌词 / 封面）">完整外观…</button>' +
        '<span class="w77-stat" id="w77AutoStat">读取中…</span>' +
      '</div>' +
      '<div class="w77-tip">自动封面 / 自动选背景 / 自动环绕 / 自动歌词、自动布局与强度滑杆由下方「舞台特效自动挡」同一组提供；自动换伴奏、消音（去人声）与自动生成去人声见「伴奏」页。本组只写 StageAuto（K歌/舞台域），不改首页 layers_main。</div>';
    pane.insertBefore(g, pane.firstChild);
    var sel = $('w77AutoStyleSel');
    if (sel){
      fillAutoStyleOptions();
      sel.addEventListener('change', function(ev){
        try{ ev.stopPropagation(); }catch(e){}
        var v = String(sel.value || 'auto');
        applyAutoStyle(v === 'auto' ? '' : v);
        syncAutoGroup();
      });
    }
    bindClick('w77AutoCoverBtn', function(){ flipPartAuto('cover'); });
    bindClick('w77AutoBgBtn', function(){ flipPartAuto('bgfx'); });
    bindClick('w77AutoAllBtn', function(){ toggleMasterAuto(); });
    bindClick('w77AutoReapply', function(){
      var s = sa(); if (s){
        try{ if (typeof s.direct === 'function') s.direct(); else if (typeof s.reapply === 'function') s.reapply(); }catch(e){}
      }
      syncAutoGroup();
    });
    bindClick('w77OpenW73', function(){
      try{
        if (window.__w73Appear && typeof window.__w73Appear.open === 'function'){ window.__w73Appear.open('fx', 'ktv'); return; }
        var s = sa(); if (s && typeof s.openPanel === 'function') s.openPanel();
      }catch(e){}
    });
    return g;
  }
  function fillAutoStyleOptions(force){
    var sel = $('w77AutoStyleSel'); if (!sel) return;
    if (sel.__w77Filled && !force) return;
    var s = sa(); var list = [];
    var presets = (s && s.presets && s.presets.length) ? s.presets : null;
    if (presets){
      var tb = s.presetTable || {};
      list.push({ v: 'auto', t: '自动推荐（按画面特征）' });
      for (var i = 0; i < presets.length; i++){
        var id = presets[i], p = tb[id] || {};
        var label = p.short || p.label || id;
        list.push({ v: id, t: String(label) });
      }
      sel.__w77Filled = 'full';
    } else {
      list.push({ v: 'auto', t: '自动推荐（按画面特征）' });
      for (var j = 0; j < PRESET_FALLBACK.length; j++) list.push({ v: PRESET_FALLBACK[j], t: PRESET_FALLBACK[j] });
      sel.__w77Filled = 'fallback';
    }
    sel.innerHTML = '';
    for (var k = 0; k < list.length; k++){
      var o = document.createElement('option'); o.value = list[k].v; o.textContent = list[k].t; sel.appendChild(o);
    }
  }
  function applyAutoStyle(v){
    var s = sa(); if (!s || typeof s.setPreset !== 'function') return false;
    try{ s.setPreset(v || 'auto'); }catch(e){ return false; }
    return true;
  }
  function partAutoOn(part){
    var s = sa(); if (!s) return true;
    try{
      if (typeof s.getPartAuto === 'function') return s.getPartAuto(part) !== false;
      var st = typeof s.get === 'function' ? s.get() : null;
      if (st && st.partAuto && typeof st.partAuto[part] === 'boolean') return st.partAuto[part];
    }catch(e){}
    return true;
  }
  function flipPartAuto(part){
    var s = sa(); if (!s || typeof s.setPartAuto !== 'function') return false;
    var cur = partAutoOn(part);
    try{ s.setPartAuto(part, !cur); }catch(e){ return false; }
    return true;
  }
  function masterAutoOn(){
    var x = w18();
    if (x && typeof x.isAuto === 'function'){ try{ return !!x.isAuto(); }catch(e){} }
    return partAutoOn('ring') && partAutoOn('bgfx') && partAutoOn('cover') && partAutoOn('lyric');
  }
  function toggleMasterAuto(){
    var on = !masterAutoOn();
    var x = w18();
    if (x && typeof x.setAuto === 'function'){ try{ x.setAuto(on); }catch(e){} }
    else { var s = sa(); if (s && typeof s.setAllPartAuto === 'function'){ try{ s.setAllPartAuto(on); }catch(e){} } }
    syncAutoGroup();
    return masterAutoOn();
  }
  function intenLabel(n){ n = Number(n); return n === 0 ? '低' : (n === 2 ? '高' : '标准'); }
  function syncAutoGroup(){
    var sel = $('w77AutoStyleSel'); if (!sel) return;
    var s = sa();
    if (!s){ setTxt($('w77AutoStat'), '等待 StageAuto 就绪…'); return; }
    if (sel.__w77Filled !== 'full') fillAutoStyleOptions(true);
    var st = null, dec = null;
    try{ st = (typeof s.get === 'function') ? s.get() : null; }catch(e){}
    try{ dec = (typeof s.getStageDecision === 'function') ? s.getStageDecision() : null; }catch(e){}
    var mp = (st && st.manualPreset) || '';
    if (document.activeElement !== sel){
      var want = mp || 'auto';
      if (sel.value !== want) sel.value = want;
    }
    var covOn = partAutoOn('cover'), bgOn = partAutoOn('bgfx');
    setBtn('w77AutoCoverBtn', '自动封面：' + (covOn ? '开' : '关'), covOn);
    setBtn('w77AutoBgBtn', '自动选背景：' + (bgOn ? '开' : '关'), bgOn);
    var mOn = masterAutoOn();
    setBtn('w77AutoAllBtn', '特效自动挡：' + (mOn ? '开' : '关'), mOn);
    var style = (dec && dec.styleLabel) ? dec.styleLabel : ((dec && dec.style) || '—');
    var layout = (dec && (dec.layoutLabel || dec.presetLabel)) ? (dec.layoutLabel || dec.presetLabel) : ((st && st.presetLabel) || '—');
    var inten = (st && st.intensity != null) ? st.intensity : 1;
    setTxt($('w77AutoStat'),
      '当前：' + style + ' · 布局：' + layout + ' · 强度：' + intenLabel(inten) +
      ' · 托管：封面' + (covOn ? '自动' : '手动') + '/背景' + (bgOn ? '自动' : '手动') +
      (mp ? ' · 指定风格' : ' · 自动推荐'));
    sel.setAttribute('data-w77-style', mp || 'auto');
  }

  /* ===================== 3) 歌词层语义类 + 屏保收敛 ===================== */
  function ensureLyricHooks(){
    try{
      var ids = ['fxStageCurTr', 'fxStageNextTr'];
      for (var i = 0; i < ids.length; i++){
        var el = $(ids[i]);
        if (el && !el.classList.contains('bm-w5-ktv-tr')) el.classList.add('bm-w5-ktv-tr');
      }
    }catch(e){}
  }
  function ensureSs(){
    var w = win(); if (!w) return;
    if (w.classList.contains('w76-ss-mode') && sheetOpen()){
      try{ var api = w24(); if (api && typeof api.closeSheet === 'function') api.closeSheet(); }catch(e){}
    }
  }

  /* ===================== 4) 巡检 / 钩子 ===================== */
  function tick(){
    if (S.ticking) return; S.ticking = true;
    try{
      ensureBarBtn();
      ensureLyricHooks();
      ensureSs();
      syncPanelBtn();
      if (sheetOpen()){
        ensureAutoGroup(); syncAutoGroup();
        try{
          var w = w24(), st = (w && typeof w.state === 'function') ? w.state() : null;
          if (st && TABS.indexOf(st.sheetTab) >= 0) S.lastTab = st.sheetTab;
        }catch(e1){}
      }
    }catch(e){}
    S.ticking = false;
  }
  function hook(){
    try{
      document.addEventListener('click', function(ev){
        var t = ev.target; if (!t || !t.closest) return;
        if (t.closest('#bmKtv24Sheet .bm24-sheet-x') || t.closest('#bmKtv24Sheet .bm24-sheet-mask')){
          setTimeout(syncPanelBtn, 0);
        } else if (t.closest('#bmKtv24Sheet [data-bm24-nav], #bmKtv24Sheet [data-bm24-tab], #kv14SheetBtn, #kv14Cover, #kv14Mixer')){
          setTimeout(function(){ ensureAutoGroup(); syncAutoGroup(); syncPanelBtn(); }, 60);
        }
      }, true);
      window.addEventListener('bm25-partauto-change', function(){ try{ syncAutoGroup(); }catch(e){} }, true);
      window.addEventListener('bm25-intensity-change', function(){ try{ syncAutoGroup(); }catch(e){} }, true);
      if (window.MutationObserver){
        var mo = new MutationObserver(function(){
          if (S.moTimer) return;
          S.moTimer = setTimeout(function(){ S.moTimer = 0; try{ ensureAutoGroup(); syncAutoGroup(); syncPanelBtn(); }catch(e){} }, 60);
        });
        var targets = [$('mvBody'), $('mvWin')];
        for (var i = 0; i < targets.length; i++){
          if (targets[i]){ try{ mo.observe(targets[i], { childList: true }); }catch(e){} }
        }
        var sheet = $('bmKtv24Sheet');
        if (sheet){ try{ mo.observe(sheet, { childList: true, subtree: true }); }catch(e){} }
      }
    }catch(e){}
  }

  try{ ensureBarBtn(); }catch(e){}
  try{ ensureLyricHooks(); }catch(e){}
  try{ hook(); }catch(e){}
  try{ setInterval(tick, 800); }catch(e){}
  try{ tick(); }catch(e){}

  window.__w77KtvPanel = {
    __inited: true, version: VERSION,
    openPanel: function(tab){
      if (!tab && sheetOpen()) return true;
      return !!openPanel(tab || S.lastTab || 'fx');
    },
    closePanel: closePanel,
    toggle: togglePanel,
    openAccomp: function(){ return !!openPanel('accomp'); },
    setAutoStyle: function(v){ var ok = applyAutoStyle(v); syncAutoGroup(); return ok; },
    flipPartAuto: function(part){ var ok = flipPartAuto(part); syncAutoGroup(); return ok; },
    toggleMasterAuto: function(){ return toggleMasterAuto(); },
    tick: tick,
    state: function(){
      var s = sa(), st = null, dec = null, pa = null;
      try{ st = s && s.get ? s.get() : null; }catch(e){}
      try{ dec = s && s.getStageDecision ? s.getStageDecision() : null; }catch(e){}
      try{ pa = s && s.getPartAuto ? s.getPartAuto() : null; }catch(e){}
      var sel = $('w77AutoStyleSel');
      return {
        version: VERSION,
        panelOpen: sheetOpen(), sheetTab: (function(){ try{ var w = w24(); var x = w && w.state ? w.state() : null; return x ? x.sheetTab : ''; }catch(e){ return ''; } })(),
        groupExists: !!$('w77AutoGroup'),
        autoStyle: sel ? sel.value : '',
        autoStyleOptions: sel ? sel.options.length : 0,
        stageAutoReady: !!(s && typeof s.setPreset === 'function'),
        manualPreset: (st && st.manualPreset) || '',
        partAuto: pa || {},
        masterAuto: masterAutoOn(),
        layoutAuto: st ? st.layoutAuto !== false : null,
        intensity: st ? st.intensity : null,
        statText: ($('w77AutoStat') || {}).textContent || '',
        coverBtn: ($('w77AutoCoverBtn') || {}).textContent || '',
        bgBtn: ($('w77AutoBgBtn') || {}).textContent || '',
        allBtn: ($('w77AutoAllBtn') || {}).textContent || '',
        trClassed: !!($('fxStageCurTr') && $('fxStageCurTr').classList.contains('bm-w5-ktv-tr')),
        mode: (window.__w76KtvUi && window.__w76KtvUi.mode) || '',
        barBtn: !!$('w77KtvPanelBtn')
      };
    },
    _ensure: function(){ ensureAutoGroup(); syncAutoGroup(); ensureLyricHooks(); syncPanelBtn(); }
  };
})();
