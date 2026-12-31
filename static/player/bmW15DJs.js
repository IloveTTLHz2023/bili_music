
(function(){
  if (window.__bmW15DInit) return;
  window.__bmW15DInit = true;
  'use strict';

  /* ======================================================================
   * 一、歌单「厚度」全局自适应（自动读硬件性能挡位 / 手动覆盖 / 持久化）
   * ====================================================================== */
  var LS_D = 'bm_list_density_v1';
  var MIN_S = 0.70, MAX_S = 1.30;
  /* W17：合并后的唯一「列表尺寸」因子 U 范围（= 合并后的视觉缩放倍率；默认仍由挡位取适中值） */
  var U_MIN = 0.70, U_MAX = 2.60;
  var TIER_SCALE = { eco: 0.88, balanced: 1.00, high: 1.10 };
  var TIER_LABEL = { eco: '省电低耗', balanced: '均衡流畅', high: '高性能全特效' };
  var PRESETS = [
    { id: 'compact', label: '紧凑', scale: 0.85 },
    { id: 'normal',  label: '标准', scale: 1.00 },
    { id: 'wide',    label: '宽松', scale: 1.15 }
  ];
  /* W17：合并后的唯一档位（原「歌单厚度」+「队列封面/图标大小」两套档位合一） */
  var UNI_PRESETS = [
    { id: 'compact', label: '紧凑', scale: 0.85 },
    { id: 'normal',  label: '标准', scale: 1.00 },
    { id: 'wide',    label: '宽松', scale: 1.30 },
    { id: 'large',   label: '大',   scale: 1.80 }
  ];
  /* W16-Q：右侧队列封面尺寸/行厚（px = 全局厚度 1.0 时的视觉封面边长，实际 = px × --bm-lsd） */
  var COVER_MIN = 32, COVER_MAX = 104, COVER_BASE = 44;
  var TIER_COVER = { eco: 38, balanced: 42, high: 46 };
  var COVER_PRESETS = [
    { id: 'small', label: '小', px: 36 },
    { id: 'mid',   label: '中', px: 46 },
    { id: 'large', label: '大', px: 72 }
  ];
  var COVER_OTHERS = ['bm9List', 'plmQList', 'plmLpDetail', 'plmQAddRes', 'plmLpAddRes', 'bmeList', 'pmCurList', 'pmRecList', 'pmSearchRes'];
  var ALL_LSD_TARGETS = COVER_OTHERS.concat(['bcpList', 'queueList', 'fxdList', 'kwListKara', 'kwListWall']);

  function clampS(v){
    v = Number(v);
    if (!isFinite(v)) v = 1;
    v = Math.max(MIN_S, Math.min(MAX_S, v));
    return Math.round(v * 100) / 100;
  }
  function clampU(v){
    v = Number(v);
    if (!isFinite(v)) v = 1;
    v = Math.max(U_MIN, Math.min(U_MAX, v));
    return Math.round(v * 1000) / 1000;
  }
  function pct(v){ return Math.round(clampU(v) * 100); }
  function clampC(v){
    v = Number(v);
    if (!isFinite(v)) v = COVER_BASE;
    v = Math.max(COVER_MIN, Math.min(COVER_MAX, v));
    return Math.round(v);
  }

  /* W17 拖动状态：拖动时跳过根节点写变量/属性（避免整页继承失效）、禁过渡/悬停动画、冻结虚拟列表视口高度 */
  var DRAG = { on: false, tm: 0 };

  function readCfg(){
    try{
      var raw = JSON.parse(localStorage.getItem(LS_D) || 'null');
      if (raw && typeof raw === 'object'){
        return {
          mode: raw.mode === 'manual' ? 'manual' : 'auto',
          scale: clampU(raw.scale == null ? 1 : raw.scale),
          coverMode: raw.coverMode === 'manual' ? 'manual' : 'auto',
          cover: clampC(raw.cover == null ? COVER_BASE : raw.cover)
        };
      }
    }catch(e){}
    return { mode: 'auto', scale: 1, coverMode: 'auto', cover: COVER_BASE };
  }
  function saveCfg(cfg){
    try{
      var coverEff = clampC(cfg.cover == null ? COVER_BASE : cfg.cover);
      var lsdEff = cfg.mode === 'manual' ? clampU(cfg.scale == null ? 1 : cfg.scale) : 1;
      var uni = Math.round(clampU(lsdEff * coverEff / COVER_BASE) * 1000) / 1000;
      localStorage.setItem(LS_D, JSON.stringify({
        v: 3,
        mode: cfg.mode === 'manual' ? 'manual' : 'auto',
        scale: Math.round(clampU(cfg.scale == null ? 1 : cfg.scale) * 1000) / 1000,
        coverMode: cfg.coverMode === 'manual' ? 'manual' : 'auto',
        cover: coverEff,
        uni: uni
      }));
    }catch(e){}
  }

  function perfState(){
    try{
      var api = window.__bmPerfHw;
      if (api && typeof api.state === 'function'){ var s = api.state(); if (s && typeof s === 'object') return s; }
    }catch(e){}
    return null;
  }
  function normTier(t){
    t = String(t || '');
    if (t === 'eco' || t === 'low') return 'eco';
    if (t === 'balanced' || t === 'mid' || t === 'medium') return 'balanced';
    if (t === 'high' || t === 'ultra') return 'high';
    return '';
  }
  /* 读硬件性能挡位：W9-H 性能面板就绪后用其硬件推荐档（hwTier）；
     未就绪先读本地已保存状态 / fx 档 / 渲染提示，避免首屏先按兜底档再跳变 */
  function readHwTier(){
    var s = perfState();
    if (s && (s.phase === 'ready' || s.saved || s.firstRun)){
      var t = normTier(s.hwTier) || normTier(s.baseTier) || normTier(s.tier === 'auto' ? '' : s.tier);
      if (!t && s.eff) t = normTier(s.eff.fx_tier);
      if (!t) t = normTier(s.tier === 'custom' ? s.baseTier : s.tier);
      if (t) return t;
    }
    try{
      var raw = JSON.parse(localStorage.getItem('bm_perf_hw_state_v1') || 'null');
      if (raw){
        var t2 = normTier(raw.hwTier) || normTier(raw.baseTier) || normTier(raw.tier);
        if (t2) return t2;
      }
    }catch(e){}
    if (s){
      var t1b = normTier(s.hwTier) || normTier(s.baseTier) || normTier(s.tier === 'auto' ? '' : s.tier);
      if (!t1b && s.eff) t1b = normTier(s.eff.fx_tier);
      if (t1b) return t1b;
    }
    try{
      var h = JSON.parse(localStorage.getItem('bm_perf_render_hint') || 'null');
      var t3 = normTier(h && h.tier);
      if (t3) return t3;
    }catch(e){}
    return 'balanced';
  }

  var CUR = {
    mode: 'auto', scale: 1, effective: 1, tier: 'balanced', tierLabel: TIER_LABEL.balanced,
    coverMode: 'auto', cover: COVER_BASE, coverTierPx: TIER_COVER.balanced,
    coverVisual: 0, rowVisual: 0, qk: 1, qz: 1
  };
  var nudgeTm = 0, qVarsPrimed = false;

  function nudgeLists(delay){
    if (nudgeTm) clearTimeout(nudgeTm);
    var d = (typeof delay === 'number' && delay >= 0) ? delay : 50;
    nudgeTm = setTimeout(function(){
      nudgeTm = 0;
      try{ if (window.__bmW14 && typeof window.__bmW14.refresh === 'function') window.__bmW14.refresh(); }catch(e){}
      try{ if (window.__bmUiPolish && typeof window.__bmUiPolish.syncQueue === 'function') window.__bmUiPolish.syncQueue(); }catch(e){}
    }, d);
  }

  /* ---------- W17 拖动期控制 ---------- */
  function writeRootVars(){
    var root = document.documentElement; if (!root) return;
    var eff = clampU(CUR.effective);
    var effStr = String(eff);
    if (root.style.getPropertyValue('--bm-lsd') !== effStr) root.style.setProperty('--bm-lsd', effStr);
    if (root.getAttribute('data-bm-lsd') !== effStr) root.setAttribute('data-bm-lsd', effStr);
    if (root.getAttribute('data-bm-lsd-mode') !== CUR.mode) root.setAttribute('data-bm-lsd-mode', CUR.mode);
    var effCover = CUR.coverMode === 'manual' ? CUR.cover : (TIER_COVER[CUR.tier] || COVER_BASE);
    var qkStr = String(Math.round((clampC(effCover) / COVER_BASE) * 1000) / 1000);
    if (root.style.getPropertyValue('--bm-qk') !== qkStr) root.style.setProperty('--bm-qk', qkStr);
  }
  function dragBegin(){
    if (!DRAG.on){
      DRAG.on = true;
      try{ document.documentElement.classList.add('bm-q-dragging'); }catch(e){}
    }
    if (DRAG.tm){ clearTimeout(DRAG.tm); DRAG.tm = 0; }
  }
  function dragSettle(ms){
    if (DRAG.tm) clearTimeout(DRAG.tm);
    DRAG.tm = setTimeout(function(){
      DRAG.tm = 0;
      dragEnd();
    }, Math.max(20, ms || 150));
  }
  function dragEnd(){
    if (DRAG.tm){ clearTimeout(DRAG.tm); DRAG.tm = 0; }
    if (!DRAG.on) return;
    DRAG.on = false;
    try{ document.documentElement.classList.remove('bm-q-dragging'); }catch(e){}
    writeRootVars();
    try{ applyQueueVars(); }catch(e){}
    syncDensityUi();
    try{ if (window.__bmW14 && typeof window.__bmW14.refresh === 'function') window.__bmW14.refresh(); }catch(e){}
  }

  /* 队列行内自适应尺寸：由视觉封面 Vc（px）与队列 zoom qz 反推布局 px。
     视觉字号/图标/按钮只做温和自适应（不随 2.5x zoom 线性爆炸），保证卡片宽度不变时文字仍放得下。 */
  function qLayout(Vc, qz){
    function clamp(v, a, b){ return Math.max(a, Math.min(b, v)); }
    var titleV = clamp(11 + (Vc - 36) * 0.11, 12, 20);
    var metaV = clamp(9.5 + (Vc - 36) * 0.075, 10, 15);
    var statsV = clamp(9 + (Vc - 36) * 0.06, 9, 13.5);
    var iconV = statsV * 1.15;
    var abV = clamp(20 + (Vc - 36) * 0.22, 20, 36);
    var abfV = abV * 0.5;
    var gapV = clamp(Vc * 0.17, 6, 14);
    var phV = clamp(Vc * 0.15, 8, 12);
    var aofsV = clamp(2 + (Vc - 36) * 0.02, 2, 4);
    function L(v){ return (Math.round((v / qz) * 100) / 100) + 'px'; }
    return {
      '--bm-qz': String(Math.round(qz * 1000) / 1000),
      '--bm-qcover': COVER_BASE + 'px',
      '--bm-qt': L(titleV),
      '--bm-qm': L(metaV),
      '--bm-qs': L(statsV),
      '--bm-qi': L(iconV),
      '--bm-qab': L(abV),
      '--bm-qabf': L(abfV),
      '--bm-qgap': L(gapV),
      '--bm-qph': L(phV),
      '--bm-qaofs': L(aofsV)
    };
  }

  function applyQDur(){
    var root = document.documentElement; if (!root) return;
    var ms = 400, hms = 200;
    var ease = 'cubic-bezier(.22,.75,.24,1)';
    try{
      var st = motionState();
      if (st.off){ ms = 0; hms = 0; }
      else if (st.reduced){ ms = 300; hms = 110; ease = 'linear'; }
    }catch(e){}
    try{ var ut = readLsVal('bm_ui_trans_anim'); if (ut === false || ut === 'false'){ ms = 0; hms = 0; } }catch(e){}
    var msStr = ms + 'ms', hStr = hms + 'ms';
    if (root.style.getPropertyValue('--bm-qdur') !== msStr) root.style.setProperty('--bm-qdur', msStr);
    if (root.style.getPropertyValue('--bm-qhover-dur') !== hStr) root.style.setProperty('--bm-qhover-dur', hStr);
    if (root.style.getPropertyValue('--bm-qease') !== ease) root.style.setProperty('--bm-qease', ease);
  }

  /* 把队列封面/行厚变量写入 #psqList（自定义属性带 @property 过渡 → 行高/封面/字体/图标/按钮一起平滑变化），
     并把 --bm-qk 同步到统一歌单/本地歌单/搜索等同类行列表。 */
  function applyQueueVars(){
    var lsd = CUR.effective;
    var effCover = CUR.coverMode === 'manual' ? CUR.cover : (TIER_COVER[CUR.tier] || COVER_BASE);
    effCover = clampC(effCover == null ? COVER_BASE : effCover);
    var qk = effCover / COVER_BASE;
    var qz = lsd * qk;
    var Vc = COVER_BASE * qz;
    var root = document.documentElement;
    if (!qVarsPrimed){
      qVarsPrimed = true;
      try{
        if (root && !root.classList.contains('bm-q-noanim')){
          root.classList.add('bm-q-noanim');
          setTimeout(function(){ try{ root.classList.remove('bm-q-noanim'); }catch(e){} }, 460);
        }
      }catch(e){}
    }
    /* 只需写入单一数值 --bm-qz（zoom 与所有派生尺寸由 CSS 公式逐帧计算），CSS 过渡才能单调平滑 */
    var qzStr = String(Math.round(qz * 1000) / 1000);
    var effStr = String(lsd);
    var qkStr = String(Math.round(qk * 1000) / 1000);
    var el = document.getElementById('psqList');
    if (el){
      if (el.style.getPropertyValue('--bm-qz') !== qzStr) el.style.setProperty('--bm-qz', qzStr);
      if (el.style.getPropertyValue('--bm-lsd') !== effStr) el.style.setProperty('--bm-lsd', effStr);
      if (el.getAttribute('data-bm-w16q') !== '1') el.setAttribute('data-bm-w16q', '1');
    }
    /* 只写目标列表元素的内联变量（不再每帧写根节点 --bm-qk，避免整页继承重算）；
       其余列表由 --bm-lsd 驱动，封面行列表再叠乘 --bm-qk；新节点在非拖动期继承根变量 + 巡检补写。 */
    for (var t = 0; t < ALL_LSD_TARGETS.length; t++){
      var id = ALL_LSD_TARGETS[t];
      var e = document.getElementById(id);
      if (!e) continue;
      if (e.style.getPropertyValue('--bm-lsd') !== effStr) e.style.setProperty('--bm-lsd', effStr);
      if (COVER_OTHERS.indexOf(id) >= 0 && e.style.getPropertyValue('--bm-qk') !== qkStr) e.style.setProperty('--bm-qk', qkStr);
    }
    if (root && !DRAG.on && root.style.getPropertyValue('--bm-qk') !== qkStr) root.style.setProperty('--bm-qk', qkStr);
    CUR.cover = effCover;
    CUR.coverTierPx = TIER_COVER[CUR.tier] || COVER_BASE;
    CUR.qk = Math.round(qk * 1000) / 1000;
    CUR.qz = Math.round(qz * 1000) / 1000;
    CUR.coverVisual = Math.round(Vc * 10) / 10;
    CUR.rowVisual = Math.round(58 * qz * 10) / 10;
    applyQDur();
    return CUR;
  }

  function applyDensity(persistCfg, nudgeDelay){
    var cfg = readCfg();
    if (persistCfg){
      cfg = {
        mode: persistCfg.mode === 'manual' ? 'manual' : 'auto',
        scale: clampU(persistCfg.scale == null ? cfg.scale : persistCfg.scale),
        coverMode: persistCfg.coverMode === 'manual' ? 'manual' : (persistCfg.coverMode === 'auto' ? 'auto' : cfg.coverMode),
        cover: clampC(persistCfg.cover == null ? cfg.cover : persistCfg.cover)
      };
    }
    var tier = readHwTier();
    var eff = clampU(cfg.mode === 'manual' ? cfg.scale : TIER_SCALE[tier]);
    CUR.mode = cfg.mode; CUR.scale = cfg.scale; CUR.effective = eff;
    CUR.tier = tier; CUR.tierLabel = TIER_LABEL[tier] || tier;
    CUR.coverMode = cfg.coverMode; CUR.cover = cfg.cover;
    var root = document.documentElement;
    if (root){
      /* 拖动期跳过根节点写入（整页继承失效会拖累字幕/弹幕/所有节点）；松手后再写最终值 */
      var effStr0 = String(eff);
      if (root.getAttribute('data-bm-lsd') === null) root.setAttribute('data-bm-lsd', effStr0);
      if (!DRAG.on){
        if (root.style.getPropertyValue('--bm-lsd') !== effStr0) root.style.setProperty('--bm-lsd', effStr0);
        if (root.getAttribute('data-bm-lsd') !== effStr0) root.setAttribute('data-bm-lsd', effStr0);
        if (root.getAttribute('data-bm-lsd-mode') !== cfg.mode) root.setAttribute('data-bm-lsd-mode', cfg.mode);
      }
    }
    applyQueueVars();
    syncDensityUi();
    /* 拖动中不触发 380ms 延迟的整队列强制重渲染（松手由 dragEnd 低频刷新；避免松手后行节点重挂闪烁） */
    if (nudgeDelay !== -1 && !DRAG.on) nudgeLists(nudgeDelay);
    return CUR;
  }

  function setManual(v){
    var cur = readCfg(); cur.mode = 'manual'; cur.scale = clampS(v);
    saveCfg(cur);
    return applyDensity(cur, 50);
  }
  function setAuto(){
    var cur = readCfg(); cur.mode = 'auto';
    saveCfg(cur);
    return applyDensity(cur, 50);
  }
  function setCoverManual(px){
    var cur = readCfg(); cur.coverMode = 'manual'; cur.cover = clampC(px);
    saveCfg(cur);
    return applyDensity(cur, 380);
  }
  function setCoverAuto(){
    var cur = readCfg(); cur.coverMode = 'auto';
    saveCfg(cur);
    return applyDensity(cur, 380);
  }
  function setCoverPreset(id){
    for (var i = 0; i < COVER_PRESETS.length; i++){ if (COVER_PRESETS[i].id === id) return setCoverManual(COVER_PRESETS[i].px); }
    return CUR;
  }

  /* ---------- W17：合并后的唯一「列表尺寸」设置（scale=U 且 cover=44 → qz=U 且所有列表 zoom=U） ---------- */
  function setUni(v, nudgeDelay){
    var U = clampU(v);
    var cur = readCfg();
    cur.mode = 'manual'; cur.scale = U; cur.coverMode = 'manual'; cur.cover = COVER_BASE;
    saveCfg(cur);
    var nd = (typeof nudgeDelay === 'number') ? nudgeDelay : -1;
    return applyDensity(cur, nd);
  }
  function setUniAuto(){
    var cur = readCfg(); cur.mode = 'auto'; cur.coverMode = 'auto';
    saveCfg(cur);
    return applyDensity(cur, 140);
  }
  function setUniPreset(id){
    for (var i = 0; i < UNI_PRESETS.length; i++){ if (UNI_PRESETS[i].id === id) return setUni(UNI_PRESETS[i].scale); }
    return CUR;
  }

  /* ---------- W17：唯一合并栏「列表尺寸」+ 隐藏的旧控件兼容桥接（不展示、不重复占位） ---------- */
  function barInner(sfx){
    var h = '<span class="bm-ls-grp bm-ls-grp-uni">'
      + '<span class="bm-ls-lab" title="列表尺寸（原「歌单厚度」与「队列封面/图标大小」已合并为同一个调节）：联动当前队列 / 本地歌单 / 统一歌单 / 搜索列表的行高、封面、字号、图标与按钮">↕ 列表尺寸</span>'
      + '<input type="range" class="bm-ls-rng bm-ls-rngU" id="bmUniRange' + sfx + '" min="70" max="260" step="1" value="115" aria-label="列表尺寸（行高、封面、图标、字体联动，70%~260%）" title="左右拖动统一调整所有歌曲列表的行厚、封面/图标大小、字体与按钮（70%~260%；默认适中，喜欢大图可拖到最右）">'
      + '<b class="bm-ls-val" id="bmUniVal' + sfx + '">115%</b>'
      + '<span class="bm-ls-seg">';
    UNI_PRESETS.forEach(function(p){
      h += '<button type="button" class="bm-ls-pb" data-bm-uni-preset="' + p.id + '" title="' + p.label + '（' + Math.round(p.scale * 100) + '%）">' + p.label + '</button>';
    });
    h += '</span>'
      + '<button type="button" class="bm-ls-auto bm-ls-uauto" id="bmUniAuto' + sfx + '" title="按硬件性能挡位自动匹配适中的列表尺寸（省电=紧凑 / 均衡=标准 / 高性能=适中偏大，绝不默认最大）">自动</button>'
      + '<span class="bm-ls-tip" id="bmUniTip' + sfx + '"></span>'
      + '</span>'
      + '<span class="bm-ls-legacy" aria-hidden="true">'
      + '<span class="bm-ls-grp bm-ls-grp-thick">'
      + '<span class="bm-ls-lab" title="全局生效：当前队列 / 本地歌单 / 搜索与UP列表 / K歌与屏保歌单 统一厚度；行高与字号按比例联动">↕ 歌单厚度</span>'
      + '<input type="range" class="bm-ls-rng bm-ls-rng1" id="bmLsRange' + sfx + '" min="70" max="130" step="5" value="100" aria-label="歌单厚度（行高与字号联动）" title="左右拖动调整所有歌单的行高与字号（70%~130%）">'
      + '<b class="bm-ls-val" id="bmLsVal' + sfx + '">100%</b>'
      + '<span class="bm-ls-seg">';
    PRESETS.forEach(function(p){
      h += '<button type="button" class="bm-ls-pb" data-bm-ls-preset="' + p.id + '" title="' + p.label + '（' + Math.round(p.scale * 100) + '%）">' + p.label + '</button>';
    });
    h += '</span>'
      + '<button type="button" class="bm-ls-auto bm-ls-tauto" id="bmLsAuto' + sfx + '" title="按硬件性能挡位自动匹配合适厚度（省电=紧凑 / 均衡=标准 / 高性能=宽松）">自动</button>'
      + '<span class="bm-ls-tip" id="bmLsTip' + sfx + '"></span>'
      + '</span>'
      + '<span class="bm-ls-sep"></span>'
      + '<span class="bm-ls-grp bm-ls-grp-cover">'
      + '<span class="bm-ls-lab" title="右侧当前队列每行封面尺寸与行厚（统一歌单/本地歌单/搜索列表同步缩放）；行内图标、字体、按钮与缺封面占位按比例自适应">▦ 队列封面</span>'
      + '<input type="range" class="bm-ls-rng bm-ls-rng2" id="bmQcRange' + sfx + '" min="32" max="104" step="2" value="44" aria-label="队列封面大小与行厚（32~104px）" title="左右拖动调整右侧队列每行的封面尺寸与行厚（32~104px；行高、字号、图标、按钮一起自适应）">'
      + '<b class="bm-ls-val" id="bmQcVal' + sfx + '">44px</b>'
      + '<span class="bm-ls-seg">';
    COVER_PRESETS.forEach(function(p){
      h += '<button type="button" class="bm-ls-pb" data-bm-qc-preset="' + p.id + '" title="' + p.label + '封面（' + p.px + 'px）">' + p.label + '</button>';
    });
    h += '</span>'
      + '<button type="button" class="bm-ls-auto bm-ls-qauto" id="bmQcAuto' + sfx + '" title="按硬件性能挡位自动匹配合适封面/行厚（省电=小 / 均衡=中 / 高性能=宽松）">自动</button>'
      + '<span class="bm-ls-tip" id="bmQcTip' + sfx + '"></span>'
      + '</span>'
      + '</span>';
    return h;
  }
  function bindBar(root, sfx){
    if (!root || root.__bmLsBound) return;
    root.__bmLsBound = 1;
    function stop(e){ try{ e.stopPropagation(); }catch(_){} }
    ['pointerdown', 'mousedown', 'click', 'dblclick', 'wheel'].forEach(function(ev){ root.addEventListener(ev, stop, false); });
    /* 拖动开始/结束（真实鼠标或键盘/合成 input 都覆盖；合成 input 靠 settle 定时收尾） */
    ['pointerdown', 'mousedown', 'touchstart'].forEach(function(ev){
      root.addEventListener(ev, function(e){
        var t = e.target;
        if (t && t.classList && t.classList.contains('bm-ls-rng')) dragBegin();
      }, true);
    });
    root.addEventListener('input', function(e){
      var t = e.target;
      if (!t || !t.classList) return;
      if (t.classList.contains('bm-ls-rngU')){
        dragBegin();
        setUni(Number(t.value) / 100, -1);
        dragSettle(150);
      } else if (t.classList.contains('bm-ls-rng1')){
        dragBegin();
        setManual(Number(t.value) / 100);
        dragSettle(150);
      } else if (t.classList.contains('bm-ls-rng2')){
        dragBegin();
        setCoverManual(Number(t.value));
        dragSettle(150);
      }
    });
    root.addEventListener('change', function(e){
      var t = e.target;
      if (t && t.classList && t.classList.contains('bm-ls-rng')) dragSettle(30);
    });
    root.addEventListener('click', function(e){
      var t = e.target; if (!t || !t.closest) return;
      var up = t.closest('[data-bm-uni-preset]');
      if (up){ setUniPreset(up.getAttribute('data-bm-uni-preset')); return; }
      if (t.closest('.bm-ls-uauto')){ setUniAuto(); return; }
      var pb = t.closest('[data-bm-ls-preset]');
      if (pb){
        var id = pb.getAttribute('data-bm-ls-preset');
        for (var i = 0; i < PRESETS.length; i++){ if (PRESETS[i].id === id){ setManual(PRESETS[i].scale); break; } }
        return;
      }
      var cp = t.closest('[data-bm-qc-preset]');
      if (cp){ setCoverPreset(cp.getAttribute('data-bm-qc-preset')); return; }
      if (t.closest('.bm-ls-tauto')){ setAuto(); return; }
      if (t.closest('.bm-ls-qauto')){ setCoverAuto(); return; }
    });
  }
  document.addEventListener('pointerup', function(){ if (DRAG.on) dragSettle(30); }, true);
  document.addEventListener('mouseup', function(){ if (DRAG.on) dragSettle(30); }, true);
  document.addEventListener('touchend', function(){ if (DRAG.on) dragSettle(30); }, true);
  document.addEventListener('pointercancel', function(){ if (DRAG.on) dragSettle(30); }, true);
  function syncDensityUi(){
    var p = pct(CUR.effective);
    var cover = clampC(CUR.cover == null ? COVER_BASE : CUR.cover);
    var cv = Math.round(CUR.coverVisual != null ? CUR.coverVisual : cover * CUR.effective);
    var rowv = Math.round(CUR.rowVisual != null ? CUR.rowVisual : 58 * (cover * CUR.effective / COVER_BASE));
    var coverAuto = CUR.coverMode === 'auto';
    var uniU = (CUR.qz != null && isFinite(CUR.qz)) ? CUR.qz : (CUR.effective * cover / COVER_BASE);
    var uniPct = Math.round(clampU(uniU) * 100);
    var uniAuto = (CUR.mode === 'auto' && CUR.coverMode === 'auto');
    ['', '2'].forEach(function(sfx){
      /* W17：合并栏唯一控件同步（滑块 % 与 封面对应视觉 px/行高 px 提示） */
      var ur = document.getElementById('bmUniRange' + sfx);
      if (ur && document.activeElement !== ur) ur.value = String(Math.max(70, Math.min(260, uniPct)));
      var uv = document.getElementById('bmUniVal' + sfx);
      if (uv) uv.textContent = uniPct + '%';
      var ua = document.getElementById('bmUniAuto' + sfx);
      if (ua){
        if (ua.classList.contains('on') !== uniAuto) ua.classList.toggle('on', uniAuto);
        ua.setAttribute('aria-pressed', uniAuto ? 'true' : 'false');
      }
      var utips = document.querySelectorAll('#bmUniTip' + sfx);
      for (var uk = 0; uk < utips.length; uk++){
        var utip = utips[uk];
        var utxt = uniAuto
          ? ('自动·' + (CUR.tierLabel || '均衡') + ' → 封面 ' + cv + 'px · 行 ' + rowv + 'px')
          : ('手动 ' + uniPct + '% · 封面 ' + cv + 'px · 行 ' + rowv + 'px');
        if (utip.textContent !== utxt) utip.textContent = utxt;
      }
      var r = document.getElementById('bmLsRange' + sfx);
      if (r && document.activeElement !== r) r.value = String(p);
      var v = document.getElementById('bmLsVal' + sfx);
      if (v) v.textContent = p + '%';
      var a = document.getElementById('bmLsAuto' + sfx);
      if (a){
        var autoOn = CUR.mode === 'auto';
        if (a.classList.contains('on') !== autoOn) a.classList.toggle('on', autoOn);
        a.setAttribute('aria-pressed', autoOn ? 'true' : 'false');
      }
      var tips = document.querySelectorAll('#bmLsTip' + sfx);
      for (var k = 0; k < tips.length; k++){
        var tip = tips[k];
        var txt = CUR.mode === 'auto'
          ? ('自动·' + (CUR.tierLabel || '均衡') + ' → ' + p + '%')
          : ('手动 ' + p + '%');
        if (tip.textContent !== txt) tip.textContent = txt;
      }
      /* W16-Q：队列封面/行厚控件 */
      var cr = document.getElementById('bmQcRange' + sfx);
      if (cr && document.activeElement !== cr) cr.value = String(cover);
      var cvEl = document.getElementById('bmQcVal' + sfx);
      if (cvEl) cvEl.textContent = cv + 'px';
      var ca = document.getElementById('bmQcAuto' + sfx);
      if (ca){
        if (ca.classList.contains('on') !== coverAuto) ca.classList.toggle('on', coverAuto);
        ca.setAttribute('aria-pressed', coverAuto ? 'true' : 'false');
      }
      var ctips = document.querySelectorAll('#bmQcTip' + sfx);
      for (var c = 0; c < ctips.length; c++){
        var ctip = ctips[c];
        var ctxt = coverAuto
          ? ('自动·' + (CUR.tierLabel || '均衡') + ' → 封面 ' + cv + 'px · 行 ' + rowv + 'px')
          : ('手动 封面 ' + cv + 'px · 行 ' + rowv + 'px');
        if (ctip.textContent !== ctxt) ctip.textContent = ctxt;
      }
      var wrap = (sfx === '') ? document.getElementById('bmLsBar') : document.getElementById('bmLsPop');
      if (wrap){
        wrap.querySelectorAll('[data-bm-uni-preset]').forEach(function(b){
          var uid = b.getAttribute('data-bm-uni-preset');
          var uon = false;
          if (CUR.mode === 'manual'){
            for (var uj = 0; uj < UNI_PRESETS.length; uj++){
              if (UNI_PRESETS[uj].id === uid && Math.abs(UNI_PRESETS[uj].scale - uniU) < 0.006 && coverAuto === false && Math.abs(cover - COVER_BASE) < 0.5) uon = true;
            }
            if (!uon){
              for (var uj2 = 0; uj2 < UNI_PRESETS.length; uj2++){
                if (UNI_PRESETS[uj2].id === uid && Math.abs(UNI_PRESETS[uj2].scale - uniU) < 0.006) uon = true;
              }
            }
          }
          if (b.classList.contains('on') !== uon) b.classList.toggle('on', uon);
        });
        wrap.querySelectorAll('[data-bm-ls-preset]').forEach(function(b){
          var id = b.getAttribute('data-bm-ls-preset');
          var on = false;
          if (CUR.mode === 'manual'){ for (var j = 0; j < PRESETS.length; j++){ if (PRESETS[j].id === id && Math.abs(PRESETS[j].scale - CUR.scale) < 0.001) on = true; } }
          if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        });
        wrap.querySelectorAll('[data-bm-qc-preset]').forEach(function(b){
          var id = b.getAttribute('data-bm-qc-preset');
          var on = false;
          if (CUR.coverMode === 'manual'){ for (var j2 = 0; j2 < COVER_PRESETS.length; j2++){ if (COVER_PRESETS[j2].id === id && Math.abs(COVER_PRESETS[j2].px - cover) < 0.5) on = true; } }
          if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        });
      }
    });
  }

  function ensurePlmBar(){
    var pop = document.getElementById('plMgrPop'); if (!pop) return;
    var bar = document.getElementById('bmLsBar');
    if (!bar){
      bar = document.createElement('div');
      bar.id = 'bmLsBar';
      bar.className = 'bm-ls-bar';
      bar.setAttribute('role', 'group');
      bar.setAttribute('aria-label', '歌单厚度全局调节（行高与字号联动）');
      bar.innerHTML = barInner('');
      pop.appendChild(bar);
      bindBar(bar, '');
    } else if (bar.parentNode !== pop){
      pop.appendChild(bar);
    }
    syncDensityUi();
  }

  var lsPopAnchor = null;
  function ensureLsPop(){
    var pop = document.getElementById('bmLsPop');
    if (pop) return pop;
    pop = document.createElement('div');
    pop.id = 'bmLsPop';
    pop.className = 'bm-ls-pop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', '歌单厚度');
    pop.innerHTML = barInner('2');
    document.body.appendChild(pop);
    bindBar(pop, '2');
    return pop;
  }
  function closeLsPop(){
    var pop = document.getElementById('bmLsPop');
    if (pop) pop.classList.remove('open');
    var b = document.getElementById('psqDensBtn'); if (b) b.classList.remove('on');
    lsPopAnchor = null;
  }
  function openLsPop(anchor){
    var pop = ensureLsPop();
    syncDensityUi();
    pop.classList.add('open');
    var r = anchor ? anchor.getBoundingClientRect() : { left: window.innerWidth - 320, right: window.innerWidth - 10, bottom: 80 };
    var pr = pop.getBoundingClientRect();
    var w = pr.width || 288, h = pr.height || 156;
    var left = Math.max(8, Math.min((window.innerWidth || 1280) - w - 8, r.right - w));
    var top = r.bottom + 8;
    if (top + h > (window.innerHeight || 800) - 8) top = Math.max(8, r.top - h - 8);
    pop.style.left = Math.round(left) + 'px';
    pop.style.top = Math.round(top) + 'px';
    if (anchor && anchor.classList) anchor.classList.add('on');
    lsPopAnchor = anchor || null;
  }
  function toggleLsPop(anchor){
    var pop = document.getElementById('bmLsPop');
    if (pop && pop.classList.contains('open') && lsPopAnchor === anchor){ closeLsPop(); return; }
    openLsPop(anchor);
  }
  function ensurePsqBtn(){
    var head = document.querySelector('#pmStageQueue .psq-head');
    if (!head) return;
    if (document.getElementById('psqDensBtn')) return;
    var b = document.createElement('button');
    b.type = 'button';
    b.id = 'psqDensBtn';
    b.className = 'psq-hbtn bm-ls-headbtn';
    b.textContent = '↕';
    b.title = '歌单厚度：调节所有歌单的行高与字号（全局生效，可自动按硬件匹配）';
    b.setAttribute('aria-label', '歌单厚度');
    var minBtn = document.getElementById('psqMinBtn');
    if (minBtn && minBtn.parentNode === head) head.insertBefore(b, minBtn); else head.appendChild(b);
    b.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      toggleLsPop(b);
    });
  }
  document.addEventListener('pointerdown', function(e){
    var pop = document.getElementById('bmLsPop');
    if (!pop || !pop.classList.contains('open')) return;
    var t = e.target;
    if (t && t.closest && (t.closest('#bmLsPop') || t.closest('#psqDensBtn'))) return;
    closeLsPop();
  }, true);
  document.addEventListener('keydown', function(e){ if (e && e.key === 'Escape') closeLsPop(); }, true);

  window.__bmListDensity = {
    version: 'w17-1',
    min: MIN_S, max: MAX_S,
    uniMin: U_MIN, uniMax: U_MAX,
    coverMin: COVER_MIN, coverMax: COVER_MAX, coverBase: COVER_BASE,
    presets: PRESETS.map(function(p){ return { id: p.id, label: p.label, scale: p.scale }; }),
    uniPresets: UNI_PRESETS.map(function(p){ return { id: p.id, label: p.label, scale: p.scale }; }),
    coverPresets: COVER_PRESETS.map(function(p){ return { id: p.id, label: p.label, px: p.px }; }),
    tierScale: TIER_SCALE,
    tierCover: TIER_COVER,
    get: function(){
      var cov = {
        mode: CUR.coverMode, px: CUR.cover, tierPx: CUR.coverTierPx,
        visual: CUR.coverVisual, rowVisual: CUR.rowVisual, qk: CUR.qk, qz: CUR.qz
      };
      var uniU = (CUR.qz != null && isFinite(CUR.qz)) ? CUR.qz : CUR.effective;
      var uniAuto = (CUR.mode === 'auto' && CUR.coverMode === 'auto');
      return {
        mode: CUR.mode, scale: CUR.scale, effective: CUR.effective, pct: pct(CUR.effective), tier: CUR.tier, tierLabel: CUR.tierLabel,
        coverMode: CUR.coverMode, cover: CUR.cover,
        coverPx: CUR.cover, coverTierPx: CUR.coverTierPx,
        coverVisual: CUR.coverVisual, rowVisual: CUR.rowVisual, qk: CUR.qk, qz: CUR.qz,
        /* W17：合并后的唯一尺寸值 */
        uni: Math.round(uniU * 1000) / 1000, uniPct: Math.round(uniU * 100), uniAuto: uniAuto,
        uniMode: uniAuto ? 'auto' : 'manual',
        uniPresets: UNI_PRESETS.map(function(p){ return { id: p.id, label: p.label, scale: p.scale }; }),
        coverInfo: cov
      };
    },
    set: function(v){ return setManual(v); },
    setAuto: function(){ return setAuto(); },
    setPreset: function(id){
      for (var i = 0; i < PRESETS.length; i++){ if (PRESETS[i].id === id) return setManual(PRESETS[i].scale); }
      return CUR;
    },
    /* W17：合并后的唯一「列表尺寸」设置（0.70~2.60；U=1 时队列视觉封面 44px / 行高 58px） */
    setUni: function(v){ return setUni(v); },
    setUniAuto: function(){ return setUniAuto(); },
    setUniPreset: function(id){ return setUniPreset(id); },
    /* W16-Q 兼容 API：右侧队列封面尺寸 / 行厚（px 为全局厚度 1.0 时的视觉封面边长；范围 32~104） */
    setCover: function(px){ return setCoverManual(px); },
    setCoverAuto: function(){ return setCoverAuto(); },
    setCoverPreset: function(id){ return setCoverPreset(id); },
    applyQueueVars: applyQueueVars,
    refresh: function(){ return applyDensity(null, 50); },
    openPop: function(){ var b = document.getElementById('psqDensBtn'); if (b) openLsPop(b); return true; },
    closePop: closeLsPop,
    _targets: ['#psqList', '#bcpList', '#queueList', '#plmQList', '#plmLpDetail', '#plmQAddRes', '#plmLpAddRes', '#bm9List', '#bmeList', '#fxdList', '#kwListKara', '#kwListWall', '#pmCurList', '#pmRecList', '#pmSearchRes'],
    _coverTargets: COVER_OTHERS
  };

  /* ======================================================================
   * 二、首页歌词换句动效（经 BmLyricCore 追加渲染器接管，只动 .ll-wrap）
   * ====================================================================== */
  var ALIAS = { up: 'fade', zoom: 'fade', zoom_in: 'fade', 'zoom-in': 'fade', neon: 'blur', wave: 'rise', 'char-rise': 'rise', down: 'rise', 'zoom-out': 'rise', 'char-bounce': 'rise', typewriter: 'fade', push_x: 'slide', 'push-x': 'slide', pan: 'slide', flip: 'slide', blur: 'blur', rise: 'rise', fade: 'fade', slide: 'slide', none: 'none', off: 'none' };
  var VALID = { fade: 1, rise: 1, blur: 1, slide: 1, none: 1 };
  var EASE = 'cubic-bezier(.22,.75,.24,1)';
  var EASE_OUT = 'cubic-bezier(.16,1,.3,1)';

  function readLsVal(key){
    try{
      var raw = localStorage.getItem(key);
      if (raw == null || raw === '') return null;
      try{ return JSON.parse(raw); }catch(e){ return String(raw).replace(/^"|"$/g, ''); }
    }catch(e){ return null; }
  }
  function normAnimMode(raw){
    var s = String(raw == null ? '' : raw);
    if (ALIAS[s]) s = ALIAS[s];
    return VALID[s] ? s : 'fade';
  }
  function curAnimMode(){
    var raw = readLsVal('bm_fx_lyric_anim');
    return normAnimMode(raw == null ? 'fade' : raw);
  }
  function curAnimDur(){
    var v = Number(readLsVal('bm_fx_lyric_dur'));
    if (!isFinite(v) || v <= 0) v = 440;
    return Math.max(200, Math.min(1200, v));
  }
  function curAnimStrength(){
    var v = Number(readLsVal('bm_fx_lyric_fx'));
    if (!isFinite(v) || v < 0) v = 60;
    return Math.max(0, Math.min(100, v)) / 100;
  }
  function motionState(){
    try{
      var mt = window.__bmMotionTheme;
      if (mt && typeof mt.resolve === 'function'){
        var r = mt.resolve() || {};
        if (r.effective) return { off: r.effective === 'off', reduced: r.effective === 'reduced' };
      }
    }catch(e){}
    var b = document.body;
    if (b && b.classList){
      if (b.classList.contains('bm-mo-off')) return { off: true, reduced: false };
      return { off: false, reduced: b.classList.contains('bm-mo-reduced') };
    }
    return { off: false, reduced: false };
  }
  function animAllowed(){
    var b = document.body; if (!b || !b.classList) return false;
    if (b.classList.contains('bm-ph-lyricanim-off')) return false;
    if (b.classList.contains('bm-mo-off')) return false;
    if (document.hidden) return false;
    var ut = readLsVal('bm_ui_trans_anim');
    if (ut === false || ut === 'false') return false;
    return true;
  }
  function normMotionBlur(k){ return (6 + 6 * k).toFixed(1); }
  function buildSpec(mode, k, reduced){
    if (reduced){
      return { kf: [{ opacity: 0 }, { opacity: 1 }], ease: EASE };
    }
    if (mode === 'rise'){
      var ry = (24 + 16 * k).toFixed(1);
      return { kf: [
        { opacity: 0, transform: 'translateY(' + ry + 'px) scale(.95)' },
        { opacity: 1, transform: 'translateY(0px) scale(1)' }
      ], ease: EASE_OUT };
    }
    if (mode === 'blur'){
      return { kf: [
        { opacity: 0.12, filter: 'blur(' + normMotionBlur(k) + 'px)', transform: 'scale(1.045)' },
        { opacity: 1, filter: 'blur(0px)', transform: 'scale(1)' }
      ], ease: EASE };
    }
    if (mode === 'slide'){
      var sx = (32 + 24 * k).toFixed(1);
      return { kf: [
        { opacity: 0, transform: 'translateX(' + sx + 'px)' },
        { opacity: 1, transform: 'translateX(0px)' }
      ], ease: EASE_OUT };
    }
    var fy = (8 + 8 * k).toFixed(1);
    return { kf: [
      { opacity: 0, transform: 'translateY(' + fy + 'px)' },
      { opacity: 1, transform: 'translateY(0px)' }
    ], ease: EASE };
  }

  var DBG = { last: null, history: [], count: 0, skipped: '', lastIdx: null };

  function cancelWrapAnims(wrap){
    if (!wrap) return;
    try{ if (wrap.__bmFxAn && wrap.__bmFxAn.cancel){ wrap.__bmFxAn.cancel(); wrap.__bmFxAn = null; } }catch(e){}
    try{ if (wrap.__w15dAn && wrap.__w15dAn.cancel){ wrap.__w15dAn.cancel(); wrap.__w15dAn = null; } }catch(e){}
  }
  function playWrapAnim(wrap, mode, opt){
    if (!wrap || !wrap.animate || !mode || mode === 'none') return null;
    var ms = motionState();
    if (ms.off) return null;
    var reduced = !!(opt && opt.reduced != null ? opt.reduced : ms.reduced);
    var k = (opt && opt.strength != null) ? opt.strength : curAnimStrength();
    var dur = (opt && opt.dur != null) ? opt.dur : curAnimDur();
    if (reduced) dur = Math.min(dur, 280);
    var spec = buildSpec(mode, k, reduced);
    cancelWrapAnims(wrap);
    var a = null;
    try{
      a = wrap.animate(spec.kf, { duration: dur, easing: spec.ease, fill: 'none' });
    }catch(e){ return null; }
    wrap.__w15dAn = a;
    try{ if (a.finished && a.finished.catch) a.finished.catch(function(){}).then(function(){ if (wrap.__w15dAn === a) wrap.__w15dAn = null; }); }catch(e){}
    DBG.last = { mode: mode, dur: dur, reduced: reduced, strength: Math.round(k * 100) / 100, kf: spec.kf, ease: spec.ease, at: Date.now(), target: String(wrap.className || 'll-wrap'), preview: !!(opt && opt.preview) };
    DBG.count++;
    if (DBG.history.length > 24) DBG.history.shift();
    DBG.history.push({ mode: mode, dur: dur, at: DBG.last.at, preview: DBG.last.preview });
    return a;
  }

  var lastIdx = -999, lastKey = '', lastWrap = null;

  function homeAnimView(st){
    if (!st || typeof st !== 'object') return;
    var key = String(st.key == null ? '' : st.key);
    var idx = Number(st.idx);
    if (!isFinite(idx)) idx = -1;
    if (key !== lastKey){
      /* 换歌/重载歌词：只重置基线并清掉残留动画，不播动效 */
      lastKey = key; lastIdx = idx;
      if (lastWrap){ cancelWrapAnims(lastWrap); lastWrap = null; }
      return;
    }
    if (idx === lastIdx) return;
    var prev = lastIdx;
    lastIdx = idx;
    if (prev === -999) return;
    var box = document.getElementById('lyricList');
    if (!box) return;
    var row = box.querySelector('.lyric-line.cur');
    var wrap = row ? (row.querySelector('.ll-wrap') || row) : null;
    /* 无论本片段是否播动效，先取消旧 mainLyricPlayFx 挂在 wrap 上的 WAAPI 动画：
       这样性能面板「歌词换句过渡动画」关闭 / 动效总开关关闭 / 过渡动画关闭时，首页真的完全不动 */
    if (lastWrap && lastWrap !== wrap) cancelWrapAnims(lastWrap);
    if (wrap) cancelWrapAnims(wrap);
    lastWrap = wrap || null;
    if (idx < 0 || !wrap) return;
    if (!animAllowed()){ DBG.skipped = 'guard'; return; }
    var mode = curAnimMode();
    if (mode === 'none'){ DBG.skipped = 'none'; return; }
    if (motionState().off){ DBG.skipped = 'motion-off'; return; }
    var di = row.getAttribute('data-i');
    if (di != null && di !== '' && parseInt(di, 10) !== idx){ DBG.skipped = 'unsync'; return; } /* DOM 与索引不同步（刚重建）时跳过 */
    playWrapAnim(wrap, mode, { preview: false });
  }

  function preview(modeOverride){
    var box = document.getElementById('lyricList');
    if (!box) return false;
    var row = box.querySelector('.lyric-line.cur') || box.querySelector('.lyric-line');
    if (!row) return false;
    var wrap = row.querySelector('.ll-wrap') || row;
    var ms = motionState();
    if (ms.off || !animAllowed()) return false;
    var mode = normAnimMode(modeOverride != null && modeOverride !== '' ? modeOverride : curAnimMode());
    if (mode === 'none') return false;
    return !!playWrapAnim(wrap, mode, { preview: true });
  }

  /* 面板联动：切换下拉 / 点「立即预览」/ 拖动时长与强度 → 首页当前句立即演示 */
  var pvTm = 0;
  document.addEventListener('click', function(e){
    var t = e.target;
    if (t && t.closest && t.closest('#lcpFxPrev')){ setTimeout(function(){ try{ preview(); }catch(_){} }, 0); }
  }, true);
  document.addEventListener('change', function(e){
    var t = e.target;
    if (!t || !t.id) return;
    if (t.id === 'lcpAnimSel' || t.id === 'selFxLyricAnim' || t.id === 'fltAnim'){
      var v = t.value;
      setTimeout(function(){ try{ preview(v); }catch(_){} }, 0);
    }
  }, true);
  document.addEventListener('input', function(e){
    var t = e.target;
    if (!t || !t.id) return;
    if (t.id === 'lcpAnimFx' || t.id === 'lcpAnimDur'){
      if (pvTm) clearTimeout(pvTm);
      pvTm = setTimeout(function(){ pvTm = 0; try{ preview(); }catch(_){} }, 70);
    }
  }, true);

  /* BmLyricCore 追加渲染器（同一时刻只跑一个 tick，无新增 rAF/定时器循环） */
  var coreBound = false;
  function bindCore(){
    if (coreBound) return true;
    var core = window.BmLyricCore;
    if (!core || typeof core.registerRenderer !== 'function') return false;
    core.registerRenderer('w15dHomeAnim', homeAnimView);
    coreBound = true;
    return true;
  }

  /* ======================================================================
   * 三、W17 列表性能：大列表真窗口化（#bm9List / #plmLpDetail）+ 拖动零重排
   * ====================================================================== */
  var BM9_VIRT_MIN = 80, LP_VIRT_MIN = 80;
  var BM9_ROW_H = 70, BM9_OVER = 6;
  var LP_ROW_H = 76, LP_OVER = 8;
  var rawInnerDesc = null;
  try{ rawInnerDesc = Object.getOwnPropertyDescriptor(Element.prototype, 'innerHTML'); }catch(e){}
  function rawSetInner(el, html){ if (rawInnerDesc && rawInnerDesc.set) rawInnerDesc.set.call(el, html); else el.innerHTML = html; }

  var V_BM9 = { el: null, active: false, full: false, items: null, total: 0, start: -1, end: -1, inner: null, rows: null, raf: 0, origHTML: '', version: 0 };
  var V_LP = { el: null, active: false, full: false, header: '', rowsHtml: [], tracks: [], total: 0, start: -1, end: -1, inner: null, rows: null, raf: 0, origHTML: '', version: 0 };

  function vEsc(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
  function vNormCover(u){ u = String(u || ''); if (u.indexOf('//') === 0) u = 'https:' + u; return u; }
  function vFmtN(n){ n = Number(n); if (!isFinite(n) || n < 0) return '--'; if (n >= 1e8) return (n / 1e8).toFixed(2).replace(/\.0+$/, '') + '亿'; if (n >= 1e4) return (n / 1e4).toFixed(1).replace(/\.0$/, '') + '万'; return String(Math.round(n)); }
  function vFmtDur(sec){ sec = Math.max(0, Math.round(Number(sec) || 0)); if (!sec) return '0:00'; var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60; return (h ? h + ':' + ('0' + m).slice(-2) : String(m)) + ':' + ('0' + s).slice(-2); }
  function vLikedMap(){
    var m = {};
    try{
      var arr = (window.__bmW9Lists && typeof window.__bmW9Lists.likedKeys === 'function') ? (window.__bmW9Lists.likedKeys() || []) : [];
      for (var i = 0; i < arr.length; i++){ var k = String(arr[i] == null ? '' : arr[i]); if (k) m[k] = 1; }
    }catch(e){}
    return m;
  }
  function vLikedOn(liked, key, bvid){ return !!(liked && ((key && liked[key]) || (bvid && liked[bvid]))); }
  function vActbarHtml(on){
    return '<span class="bm9-actbar"><button type="button" class="bm9-ab bm9-like' + (on ? ' on' : '') + '" data-bm9-like="1" title="' + (on ? '已喜欢（点击取消喜欢）' : '喜欢：自动加入固定的喜欢歌单') + '">♥</button>'
      + '<button type="button" class="bm9-ab bm9-plus" data-bm9-plus="1" title="加入歌单：K歌 / 屏保 / 本地歌单 / 新建">＋</button></span>';
  }
  function bm9RowHtml(info, idx, liked){
    info = info || {};
    var key = String(info.key || info.bvid || '');
    var bvid = String(info.bvid || key.split('#')[0] || '');
    var cov = vNormCover(info.cover || info.pic || '');
    var th = cov ? '<img class="bm9-th" src="' + vEsc(cov) + '" loading="lazy" decoding="async" referrerpolicy="no-referrer" alt="">' : '<span class="bm9-th bm9-th-ph">♪</span>';
    var parts = [];
    if (info.upper) parts.push(String(info.upper));
    if (info.tname) parts.push(String(info.tname));
    if (info.view != null) parts.push('▶ ' + vFmtN(info.view));
    if (info.duration) parts.push(vFmtDur(info.duration));
    var on = vLikedOn(liked, key, bvid);
    return '<div class="bm9-row" data-bm9-row="unified" data-bm9-key="' + vEsc(key) + '" data-bm9-bvid="' + vEsc(bvid) + '" data-bm9-ord="' + idx + '" data-idx="' + idx + '">'
      + '<span class="bm9-idx">' + (idx + 1) + '</span>' + th
      + '<div class="bm9-info"><div class="bm9-t" title="' + vEsc(info.title || key) + '">' + vEsc(info.title || key) + '</div>'
      + '<div class="bm9-sub">' + vEsc(parts.join(' · ')) + '</div></div>'
      + vActbarHtml(on)
      + '<button type="button" class="bm9-row-btn">▶ 播放</button></div>';
  }
  function bm9Overlay(){
    try{ return (window.__bmW9Lists && window.__bmW9Lists._debug && typeof window.__bmW9Lists._debug.overlay === 'function') ? window.__bmW9Lists._debug.overlay() : null; }catch(e){ return null; }
  }
  function resetBm9Virt(el){
    if (V_BM9.el && (!el || V_BM9.el === el)){
      try{ V_BM9.el.classList.remove('bm17-bm9-virt'); }catch(e){}
    }
    V_BM9.active = false; V_BM9.full = false; V_BM9.start = -1; V_BM9.end = -1;
    if (V_BM9.rows) V_BM9.rows = new Map();
  }
  function handleBm9Set(el, html){
    var ov = bm9Overlay();
    var items = (ov && Array.isArray(ov.items)) ? ov.items : null;
    var sortMode = 'default', filter = '';
    try{
      if (window.__bmW9Lists){
        sortMode = window.__bmW9Lists.getSort ? (window.__bmW9Lists.getSort('unified') || 'default') : 'default';
        filter = window.__bmW9Lists.getFilter ? (window.__bmW9Lists.getFilter('unified') || '') : '';
      }
    }catch(e){}
    if (!items || items.length <= BM9_VIRT_MIN || sortMode !== 'default' || filter || !html || html.indexOf('class="bm9-row"') < 0){
      resetBm9Virt(el);
      rawSetInner(el, html);
      return;
    }
    var prevScroll = 0; try{ prevScroll = el.scrollTop || 0; }catch(e){}
    V_BM9.version++;
    V_BM9.el = el; V_BM9.items = items; V_BM9.total = items.length;
    V_BM9.active = true; V_BM9.full = false; V_BM9.start = -1; V_BM9.end = -1;
    V_BM9.rows = new Map(); V_BM9.origHTML = html;
    try{ el.classList.add('bm17-bm9-virt'); }catch(e){}
    try{ el.scrollTop = 0; }catch(e){}
    rawSetInner(el, '<div class="bm17-vinner" id="bm17Bm9Inner"></div>'
      + '<div class="bm9-note">虚拟滚动：共 ' + items.length + ' 首，仅挂载当前可视行（滚动按需加载封面/行），点「排序/筛选」可切换完整列表</div>');
    V_BM9.inner = el.querySelector('#bm17Bm9Inner') || el.firstChild;
    if (V_BM9.inner) V_BM9.inner.style.height = (items.length * BM9_ROW_H) + 'px';
    bm9BindScroll(el);
    bm9ApplyWindow(el, true);
    if (prevScroll > 0 && V_BM9.version === V_BM9.version){
      var ver = V_BM9.version;
      setTimeout(function(){
        try{
          if (!V_BM9.active || V_BM9.version !== ver) return;
          el.scrollTop = prevScroll;
          bm9ApplyWindow(el, true);
        }catch(e){}
      }, 0);
    }
  }
  function bm9BindScroll(el){
    if (el.__bm17Bm9Scroll) return;
    el.__bm17Bm9Scroll = true;
    el.addEventListener('scroll', function(){
      if (!V_BM9.active || V_BM9.el !== el) return;
      if (V_BM9.raf) return;
      V_BM9.raf = requestAnimationFrame(function(){
        V_BM9.raf = 0;
        try{ bm9ApplyWindow(el); }catch(e){}
      });
    }, { passive: true });
  }
  function bm9ApplyWindow(el, force){
    if (!V_BM9.active || V_BM9.el !== el) return;
    var inner = V_BM9.inner;
    if (!inner || !inner.isConnected) inner = el.querySelector('#bm17Bm9Inner');
    if (!inner) return;
    V_BM9.inner = inner;
    var total = V_BM9.total;
    inner.style.height = (total * BM9_ROW_H) + 'px';
    var viewH = 0;
    try{ viewH = el.clientHeight || Math.round((el.getBoundingClientRect().height || 0) / (parseFloat(getComputedStyle(el).zoom) || 1)); }catch(e){}
    if (!(viewH > 80)) viewH = 420;
    var padTop = 10; /* 与 CSS padding-top 一致 */
    var rel = Math.max(0, (el.scrollTop || 0) - padTop);
    var start = Math.max(0, Math.floor(rel / BM9_ROW_H) - BM9_OVER);
    var end = Math.min(total, Math.ceil((rel + viewH) / BM9_ROW_H) + BM9_OVER + 1);
    if (end <= start) end = Math.min(total, start + 1);
    if (!force && start === V_BM9.start && end === V_BM9.end) return;
    var rows = V_BM9.rows || (V_BM9.rows = new Map());
    rows.forEach(function(node, idx){
      if (idx < start || idx >= end){
        if (node.parentNode === inner) inner.removeChild(node);
        rows.delete(idx);
      }
    });
    var liked = vLikedMap();
    for (var i = start; i < end; i++){
      var row = rows.get(i);
      if (!row){
        var it = V_BM9.items[i] || {};
        var tpl = document.createElement('template');
        tpl.innerHTML = bm9RowHtml(it, i, liked);
        row = tpl.content.firstElementChild;
        if (!row) continue;
        row.__bm9Info = V_BM9.items[i] || null;
        row.style.top = (i * BM9_ROW_H) + 'px';
        rows.set(i, row);
        var nxt = rows.get(i + 1);
        if (nxt && nxt.parentNode === inner) inner.insertBefore(row, nxt);
        else if (i === start || !inner.firstChild) inner.appendChild(row);
        else {
          /* 追加到比它小的最后一个节点之后 */
          var after = null;
          rows.forEach(function(nd, k){ if (k < i && nd.parentNode === inner) after = nd; });
          if (after && after.nextSibling) inner.insertBefore(row, after.nextSibling); else inner.appendChild(row);
        }
      } else {
        row.style.top = (i * BM9_ROW_H) + 'px';
      }
    }
    V_BM9.start = start; V_BM9.end = end;
  }
  function expandBm9Full(){
    if (!V_BM9.active || V_BM9.full || !V_BM9.el) return false;
    V_BM9.full = true; V_BM9.active = false;
    var el = V_BM9.el;
    var items = V_BM9.items || [];
    try{ el.classList.remove('bm17-bm9-virt'); }catch(e){}
    var cap = Math.min(items.length, 300);
    var liked = vLikedMap();
    var h = '';
    for (var i = 0; i < cap; i++) h += bm9RowHtml(items[i], i, liked);
    if (items.length > cap) h += '<div class="bm9-note">仅渲染前 ' + cap + ' 首（共 ' + items.length + ' 首），可用排序/筛选缩小范围</div>';
    rawSetInner(el, h);
    var rows = el.querySelectorAll('.bm9-row');
    for (var j = 0; j < rows.length && j < cap; j++){ rows[j].__bm9Info = items[j]; }
    V_BM9.rows = new Map(); V_BM9.start = -1; V_BM9.end = -1;
    return true;
  }
  function bm9OverlayPlay(startIdx){
    try{
      var items = (V_BM9.items || []).slice();
      var M = window.__bmMain;
      if (!M || typeof M.replaceQueuePlay !== 'function'){ return; }
      var keys = [];
      try{ keys = M.registerOnlineTracks(items) || []; }catch(e){}
      if (!keys.length) keys = items.map(function(x){ return x && (x.key || x.bvid); }).filter(Boolean);
      if (!keys.length){ try{ if (M.toast) M.toast('没有可播放的有效视频'); }catch(e){} return; }
      var start = Math.max(0, Math.min(keys.length - 1, Number(startIdx) || 0));
      try{ M.replaceQueuePlay(keys, null, start); }catch(e){}
      try{ if (M.toast) M.toast('已开始从该列表第 ' + (start + 1) + ' 首播放（共 ' + keys.length + ' 首）'); }catch(e){}
    }catch(e){}
  }
  function bm9OverlayAddQueue(){
    try{
      var items = (V_BM9.items || []).slice();
      var M = window.__bmMain;
      if (!items.length || !M || !M.queue){ try{ if (M && M.toast) M.toast('没有可加入队列的视频'); }catch(e){} return; }
      var keys = [];
      try{ keys = M.registerOnlineTracks(items) || []; }catch(e){}
      if (!keys.length) keys = items.map(function(x){ return x && (x.key || x.bvid); }).filter(Boolean);
      var added = 0;
      for (var i = 0; i < keys.length; i++){ if (keys[i] && M.queue.indexOf(keys[i]) < 0){ M.queue.push(keys[i]); added++; } }
      try{ if (typeof M.renderQueue === 'function') M.renderQueue(); }catch(e){}
      try{ if (M.toast) M.toast('已把 ' + added + ' 首新视频加入当前队列末尾（当前队列共 ' + M.queue.length + ' 首）'); }catch(e){}
      try{ if (window.__bmW14 && typeof window.__bmW14.refresh === 'function') window.__bmW14.refresh(); }catch(e){}
    }catch(e){}
  }

  /* ---------- #plmLpDetail 本地歌单明细：真窗口化 ---------- */
  function resetLpVirt(el){
    if (V_LP.el && (!el || V_LP.el === el)){
      try{ V_LP.el.classList.remove('bm17-lp-virt'); }catch(e){}
    }
    V_LP.active = false; V_LP.full = false; V_LP.start = -1; V_LP.end = -1;
    if (V_LP.rows) V_LP.rows = new Map();
  }
  function lpCurrentTracks(total){
    try{
      var lists = (window.__bmMain && window.__bmMain.lpLists) || [];
      var sel = document.getElementById('plmLpSelect');
      var id = sel ? String(sel.value || '') : '';
      for (var i = 0; i < lists.length; i++){
        if (String(lists[i].id) === id && Array.isArray(lists[i].tracks) && lists[i].tracks.length === total) return lists[i].tracks;
      }
      for (var j = 0; j < lists.length; j++){
        if (Array.isArray(lists[j].tracks) && lists[j].tracks.length === total) return lists[j].tracks;
      }
    }catch(e){}
    return [];
  }
  function handleLpSet(el, html){
    if (!el || !html || html.indexOf('data-lp-row="') < 0){
      resetLpVirt(el);
      rawSetInner(el, html);
      return;
    }
    var MARK = '<div class="plm-row" data-lp-row="';
    var a = html.indexOf(MARK);
    if (a < 0){ resetLpVirt(el); rawSetInner(el, html); return; }
    var header = html.slice(0, a);
    var parts = html.slice(a).split(MARK);
    var rowsArr = [];
    for (var i = 1; i < parts.length; i++) rowsArr.push(MARK + parts[i]);
    var total = rowsArr.length;
    var sortMode = 'default', filter = '';
    try{
      if (window.__bmW9Lists){
        sortMode = window.__bmW9Lists.getSort ? (window.__bmW9Lists.getSort('plm-local') || 'default') : 'default';
        filter = window.__bmW9Lists.getFilter ? (window.__bmW9Lists.getFilter('plm-local') || '') : '';
      }
    }catch(e){}
    if (total <= LP_VIRT_MIN || sortMode !== 'default' || filter){
      resetLpVirt(el);
      rawSetInner(el, html);
      return;
    }
    V_LP.version++;
    V_LP.el = el; V_LP.header = header; V_LP.rowsHtml = rowsArr; V_LP.total = total;
    V_LP.tracks = lpCurrentTracks(total);
    V_LP.active = true; V_LP.full = false; V_LP.start = -1; V_LP.end = -1;
    V_LP.rows = new Map(); V_LP.origHTML = html;
    try{ el.classList.add('bm17-lp-virt'); }catch(e){}
    rawSetInner(el, header + '<div class="bm17-vinner" id="bm17LpInner"></div>');
    V_LP.inner = el.querySelector('#bm17LpInner');
    if (V_LP.inner) V_LP.inner.style.height = (total * LP_ROW_H) + 'px';
    lpBindScroll(el);
    lpApplyWindow(el, true);
  }
  function lpBindScroll(el){
    if (el.__bm17LpScroll) return;
    el.__bm17LpScroll = true;
    el.addEventListener('scroll', function(){
      if (!V_LP.active || V_LP.el !== el) return;
      if (V_LP.raf) return;
      V_LP.raf = requestAnimationFrame(function(){
        V_LP.raf = 0;
        try{ lpApplyWindow(el); }catch(e){}
      });
    }, { passive: true });
  }
  function lpAugmentRow(row, idx, liked){
    var tr = (V_LP.tracks && V_LP.tracks[idx]) || null;
    var key = tr ? String(tr.key || tr.bvid || '') : '';
    var bvid = tr ? String(tr.bvid || key.split('#')[0] || '') : '';
    if (key){
      row.setAttribute('data-bm9-row', 'plm-local');
      row.setAttribute('data-bm9-key', key);
      row.setAttribute('data-bm9-bvid', bvid);
      row.setAttribute('data-bm9-ord', String(idx));
      row.__bm9Info = { __n: true, key: key, bvid: bvid, title: String(tr.title || key), upper: String(tr.upper || ''),
        duration: Number(tr.duration || 0) || 0, cover: String(tr.cover || ''), tname: '', view: null, like: null, coin: null,
        favorite: null, online: null, stat: null, raw: tr };
    }
    var acts = row.querySelector('.plm-acts');
    if (acts && !acts.querySelector('.bm9-actbar')){
      var tmp = document.createElement('template');
      tmp.innerHTML = vActbarHtml(vLikedOn(liked, key, bvid));
      if (tmp.content.firstElementChild) acts.appendChild(tmp.content.firstElementChild);
    }
  }
  function lpApplyWindow(el, force){
    if (!V_LP.active || V_LP.el !== el) return;
    var inner = V_LP.inner;
    if (!inner || !inner.isConnected) inner = el.querySelector('#bm17LpInner');
    if (!inner) return;
    V_LP.inner = inner;
    var total = V_LP.total;
    inner.style.height = (total * LP_ROW_H) + 'px';
    var z = 1; try{ z = parseFloat(getComputedStyle(el).zoom) || 1; }catch(e){}
    var viewH = 0;
    try{ viewH = el.clientHeight || Math.round((el.getBoundingClientRect().height || 0) / (z || 1)); }catch(e){}
    if (!(viewH > 40)) viewH = 360;
    var headerH = 0;
    try{
      var br = el.getBoundingClientRect(), ir = inner.getBoundingClientRect();
      headerH = Math.max(0, (ir.top - br.top) / (z || 1) + (el.scrollTop || 0));
    }catch(e){}
    var rel = Math.max(0, (el.scrollTop || 0) - headerH);
    var start = Math.max(0, Math.floor(rel / LP_ROW_H) - LP_OVER);
    var end = Math.min(total, Math.ceil((rel + viewH) / LP_ROW_H) + LP_OVER + 1);
    if (end <= start) end = Math.min(total, start + 1);
    if (!force && start === V_LP.start && end === V_LP.end) return;
    var rows = V_LP.rows || (V_LP.rows = new Map());
    rows.forEach(function(node, idx){
      if (idx < start || idx >= end){
        if (node.parentNode === inner) inner.removeChild(node);
        rows.delete(idx);
      }
    });
    var liked = vLikedMap();
    for (var i = start; i < end; i++){
      var row = rows.get(i);
      if (!row){
        var chunk = V_LP.rowsHtml[i];
        if (!chunk) continue;
        var tpl = document.createElement('template');
        tpl.innerHTML = chunk;
        row = tpl.content.firstElementChild;
        if (!row) continue;
        row.style.position = 'absolute';
        row.style.top = (i * LP_ROW_H) + 'px';
        lpAugmentRow(row, i, liked);
        rows.set(i, row);
        inner.appendChild(row);
      } else {
        row.style.top = (i * LP_ROW_H) + 'px';
      }
    }
    V_LP.start = start; V_LP.end = end;
  }
  function expandLpFull(){
    if (!V_LP.active || V_LP.full || !V_LP.el) return false;
    V_LP.full = true; V_LP.active = false;
    var el = V_LP.el;
    try{ el.classList.remove('bm17-lp-virt'); }catch(e){}
    rawSetInner(el, V_LP.header + V_LP.rowsHtml.join(''));
    V_LP.rows = new Map(); V_LP.start = -1; V_LP.end = -1;
    return true;
  }

  /* ---------- 排序/筛选切换前展开 + 虚拟模式下接管全量播放/加队列（window 捕获，早于 W9 自身监听） ---------- */
  var vClicksBound = false;
  function bindVirtGlobalEvents(){
    if (vClicksBound) return;
    vClicksBound = true;
    window.addEventListener('click', function(e){
      try{
        var t = e.target; if (!t || !t.closest) return;
        if (t.closest('#bmW9SfPop [data-bm9-sfmode], #bmW9SfPop [data-bm9-sfclr]')){
          try{ expandBm9Full(); }catch(_){}
          try{ expandLpFull(); }catch(_){}
          return;
        }
        if (!V_BM9.active || V_BM9.full || !V_BM9.el || !V_BM9.el.isConnected) return;
        var pop = document.getElementById('bmW9ListPop');
        if (!pop || !pop.classList.contains('open')) return;
        if (t.closest('[data-bm9-like],[data-bm9-plus],.bm9-actbar,.bm9-sf-btn')) return;
        var act = t.closest('#bmW9ListPop [data-bm9-pop-act]');
        if (act){
          var a = act.getAttribute('data-bm9-pop-act');
          if (a === 'playall' || a === 'addq'){
            e.preventDefault(); e.stopPropagation();
            if (e.stopImmediatePropagation) e.stopImmediatePropagation();
            if (a === 'playall') bm9OverlayPlay(0); else bm9OverlayAddQueue();
          }
          return;
        }
        if (t.closest('#bmW9ListPop .bm9-head')) return;
        var row = t.closest('#bm9List .bm9-row');
        if (row && V_BM9.el.contains(row)){
          e.preventDefault(); e.stopPropagation();
          if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          var ord = parseInt(row.getAttribute('data-bm9-ord'), 10);
          if (!isFinite(ord)) ord = parseInt(row.getAttribute('data-idx'), 10) || 0;
          bm9OverlayPlay(ord);
        }
      }catch(err){}
    }, true);
    window.addEventListener('input', function(e){
      try{
        if (e.target && e.target.id === 'bm9SfIn'){
          try{ expandBm9Full(); }catch(_){}
          try{ expandLpFull(); }catch(_){}
        }
      }catch(err){}
    }, true);
    window.addEventListener('keydown', function(e){
      try{
        if (e && e.key === 'Enter' && e.target && e.target.id === 'bm9SfIn'){
          try{ expandBm9Full(); }catch(_){}
          try{ expandLpFull(); }catch(_){}
        }
      }catch(err){}
    }, true);
  }

  /* ---------- 原型级 innerHTML 钩子：在 W9/本地歌单渲染的同一帧接管（不需要等 MutationObserver） ---------- */
  function installInnerHTMLHook(){
    if (window.__bmW17InnerHook) return;
    window.__bmW17InnerHook = true;
    var d = rawInnerDesc;
    if (!d || !d.set) return;
    try{
      Object.defineProperty(Element.prototype, 'innerHTML', {
        configurable: true,
        get: function(){ return d.get.call(this); },
        set: function(v){
          try{
            var s = String(v == null ? '' : v);
            if (this && this.id === 'bm9List' && this.closest && this.closest('#bmW9ListPop')){
              handleBm9Set(this, s);
              return;
            }
            if (this && this.id === 'plmLpDetail'){
              handleLpSet(this, s);
              return;
            }
          }catch(e){}
          d.set.call(this, v);
        }
      });
    }catch(e){}
  }

  /* ---------- 冻结虚拟列表 clientHeight：zoom 变化时不改变 W14/旧队列脚本看到的视口高，避免整窗行节点被反复重挂 ---------- */
  var CH_DESC = null;
  try{ CH_DESC = Object.getOwnPropertyDescriptor(Element.prototype, 'clientHeight'); }catch(e){}
  function updateFrozenHeight(el){
    var st = el && el.__bm17HState; if (!st || !CH_DESC) return;
    if (!st.frozen){
      var real = 0; try{ real = CH_DESC.get.call(el) || 0; }catch(e){}
      if (real > 20) st.frozen = real;
    }
  }
  /* 仅在真实窗口尺寸变化时重新冻结（zoom 改变不更新，否则会被误判为窗口尺寸变化导致整窗重排） */
  function refreezeNodeHeight(el){
    var st = el && el.__bm17HState; if (!st || !CH_DESC) return;
    var real = 0; try{ real = CH_DESC.get.call(el) || 0; }catch(e){}
    if (real > 20) st.frozen = real;
  }
  function freezeNodeHeight(el){
    if (!el || !CH_DESC) return;
    if (!el.__bm17HookedH){
      el.__bm17HookedH = true;
      var st = { frozen: 0, lastVis: 0, lastZoom: 1 };
      el.__bm17HState = st;
      try{
        Object.defineProperty(el, 'clientHeight', {
          configurable: true,
          get: function(){
            if (st.frozen > 0) return st.frozen;
            return CH_DESC.get.call(el);
          }
        });
      }catch(e){ el.__bm17HookedH = false; }
    }
    updateFrozenHeight(el);
  }
  function ensureListPerf(){
    try{ var psq = document.getElementById('psqList'); if (psq) freezeNodeHeight(psq); }catch(e){}
    try{ var pq = document.getElementById('plmQList'); if (pq) freezeNodeHeight(pq); }catch(e){}
  }
  try{
    window.addEventListener('resize', function(){
      setTimeout(function(){
        try{ var psq = document.getElementById('psqList'); if (psq) refreezeNodeHeight(psq); }catch(e){}
        try{ var pq = document.getElementById('plmQList'); if (pq) refreezeNodeHeight(pq); }catch(e){}
        try{ if (window.__bmW14 && typeof window.__bmW14.refresh === 'function') window.__bmW14.refresh(); }catch(e){}
      }, 260);
    });
  }catch(e){}

  window.__bmW17List = {
    version: 'w17-1',
    states: function(){
      return {
        bm9: { active: V_BM9.active, full: V_BM9.full, total: V_BM9.total, start: V_BM9.start, end: V_BM9.end, rows: V_BM9.rows ? V_BM9.rows.size : 0 },
        lp: { active: V_LP.active, full: V_LP.full, total: V_LP.total, start: V_LP.start, end: V_LP.end, rows: V_LP.rows ? V_LP.rows.size : 0 },
        dragging: DRAG.on
      };
    },
    applyWindows: function(){
      try{ if (V_BM9.active && V_BM9.el) bm9ApplyWindow(V_BM9.el, true); }catch(e){}
      try{ if (V_LP.active && V_LP.el) lpApplyWindow(V_LP.el, true); }catch(e){}
      return true;
    },
    expandAll: function(){ expandBm9Full(); expandLpFull(); return true; },
    rowHeights: { bm9: BM9_ROW_H, lp: LP_ROW_H }
  };

  /* ---------- 启动 / 低频巡检（保证节点被重建后自动补回；无帧循环） ---------- */
  var tickTm = 0, patrolN = 0;
  function patrol(){
    patrolN++;
    try{ ensurePlmBar(); }catch(e){}
    try{ ensurePsqBtn(); }catch(e){}
    try{ bindCore(); }catch(e){}
    try{ applyQueueVars(); }catch(e){}
    try{ ensureListPerf(); }catch(e){}
    if ((CUR.mode === 'auto' || CUR.coverMode === 'auto') && (patrolN % 4) === 0){
      var tier = readHwTier();
      if (tier !== CUR.tier){ try{ applyDensity(); }catch(e){} }
    }
  }

  window.__bmW15D = {
    version: 'w16q-1',
    ready: false,
    density: window.__bmListDensity,
    anim: {
      mode: curAnimMode,
      allowed: animAllowed,
      dur: curAnimDur,
      strength: curAnimStrength,
      motion: motionState,
      preview: preview,
      debug: function(){ return DBG; },
      bindCore: bindCore
    }
  };
  window.__bmW16Q = {
    version: 'w16q-1',
    density: window.__bmListDensity,
    cover: function(){ return window.__bmListDensity.get().coverInfo; },
    apply: function(){ return applyQueueVars(); }
  };

  function start(){
    try{ installInnerHTMLHook(); }catch(e){}
    try{ bindVirtGlobalEvents(); }catch(e){}
    try{ bindCore(); }catch(e){}
    try{ ensurePlmBar(); }catch(e){}
    try{ ensurePsqBtn(); }catch(e){}
    try{ applyDensity(); }catch(e){}
    try{ ensureListPerf(); }catch(e){}
    window.__bmW15D.ready = true;
    if (!tickTm) tickTm = setInterval(patrol, 900);
    setTimeout(patrol, 250);
    setTimeout(patrol, 1200);
    setTimeout(function(){ try{ applyDensity(); }catch(e){} try{ ensureListPerf(); }catch(e){} }, 2500);
  }

  /* W17：原型钩子尽早安装（在其余脚本 DOMContentLoaded 首次渲染 #bm9List/#plmLpDetail 之前） */
  try{ installInnerHTMLHook(); }catch(e){}
  try{ bindVirtGlobalEvents(); }catch(e){}
  /* 捕获阶段先冻结 #psqList/#plmQList 视口高：早于 W14/W9 等 DOMContentLoaded 首次虚拟渲染，避免 zoom 后反复整窗重排 */
  try{ document.addEventListener('DOMContentLoaded', function(){ try{ ensureListPerf(); }catch(e){} }, true); }catch(e){}
  try{ ensureListPerf(); }catch(e){}
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
