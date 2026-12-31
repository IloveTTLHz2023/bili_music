
/* =========================================================================
 * Wave9-H 前端逻辑：性能与硬件综合控制
 * 幂等：window.__bmPerfHwInit 只初始化一次；不改 /api/perf/* 既有行为，只调用既有接口：
 *   GET/POST /api/perf_cfg、/api/perf/guard、/api/lyric/auto_cfg、/api/cache/info、/api/cache/config、
 *   /api/hw/workflow、/api/hw_info?force=1（手动重测）；以及既有开关 DOM（#pmBar 模式键、#uiTransToggle）。
 * ========================================================================= */
(function(){
  if (window.__bmPerfHwInit) return;
  window.__bmPerfHwInit = true;
  'use strict';

  var TICK_MS = 900;
  var LS_STATE = 'bm_perf_hw_state_v1';
  var LS_KW_GUIDE = 'bm_kw_guide_seen_v1';
  var LS_KW_HIDDEN = 'bm_kw_build_hidden';

  var TIER_LABEL = { auto: '自动（推荐）', eco: '省电低耗', balanced: '均衡流畅', high: '高性能全特效', custom: '自定义' };
  var PRESET_TIER_LABEL = { eco: '省电低耗', balanced: '均衡流畅', high: '高性能全特效' };
  var HW_TYPE_LABEL = {
    nvidia: 'NVIDIA 独显', amd_dgpu: 'AMD 独显', intel_igpu: 'Intel 核显', amd_igpu: 'AMD 核显',
    other: '其它显卡', virtual: '虚拟显示', cpu: '纯 CPU（无独显/核显）'
  };

  /* 三档预设（自动档会按硬件推荐映射到其中之一） */
  var PRESETS = {
    eco: {
      fxMode: 'eco', uiTrans: false, anim: false, homeFx: false, stageFx: false, lyricAnim: false,
      hdrMode: 'auto', hdrGain: 105,
      videoBg: false, stageVideo: false, mediaCache: 0,
      asrMode: 'auto', asrMaxMin: 5, asrAhead: 0,
      autoAlign: false, lyricBudget: 'eco', sidAutoPf: false, sidAutoLyric: false,
      detect: false, accompany: 'auto', coverPrefetch: 0,
      guardOn: true, guardReserve: 40, guardHeavy: true
    },
    balanced: {
      fxMode: 'balanced', uiTrans: true, anim: true, homeFx: true, stageFx: true, lyricAnim: true,
      hdrMode: 'auto', hdrGain: 105,
      videoBg: true, stageVideo: true, mediaCache: 1,
      asrMode: 'auto', asrMaxMin: 15, asrAhead: 8,
      autoAlign: true, lyricBudget: 'balanced', sidAutoPf: true, sidAutoLyric: true,
      detect: true, accompany: 'auto', coverPrefetch: 40,
      guardOn: true, guardReserve: 30, guardHeavy: true
    },
    high: {
      fxMode: 'high', uiTrans: true, anim: true, homeFx: true, stageFx: true, lyricAnim: true,
      hdrMode: 'auto', hdrGain: 105,
      videoBg: true, stageVideo: true, mediaCache: 1,
      asrMode: 'auto', asrMaxMin: 30, asrAhead: 10,
      autoAlign: true, lyricBudget: 'balanced', sidAutoPf: true, sidAutoLyric: true,
      detect: true, accompany: 'auto', coverPrefetch: 60,
      guardOn: true, guardReserve: 30, guardHeavy: true
    }
  };
  /* 旧版内置默认值（用于首次自动档位时判断用户是否已手工改过） */
  var LEGACY_DEFAULTS = {
    fxMode: 'auto', asrMode: 'auto', asrMaxMin: 15, lyricBudget: 'balanced', autoAlign: true,
    asrAhead: 8, mediaCache: 1, guardOn: true, guardReserve: 30, guardHeavy: true,
    uiTrans: true, detect: true, sidAutoPf: true, sidAutoLyric: true, accompany: 'auto',
    hdrMode: 'auto', hdrGain: 105
  };
  var BACKEND_KEYS = ['fxMode', 'asrMode', 'asrMaxMin', 'lyricBudget', 'autoAlign', 'asrAhead', 'mediaCache', 'guardOn', 'guardReserve', 'guardHeavy'];
  var LEGACY_FRONT_KEYS = ['uiTrans', 'detect', 'sidAutoPf', 'sidAutoLyric', 'accompany', 'hdrMode', 'hdrGain'];
  var BODY_KEYS = ['anim', 'homeFx', 'stageFx', 'lyricAnim', 'videoBg', 'stageVideo'];
  var ALL_KEYS = ['fxMode', 'uiTrans', 'anim', 'homeFx', 'stageFx', 'lyricAnim', 'hdrMode', 'hdrGain',
    'videoBg', 'stageVideo', 'mediaCache', 'asrMode', 'asrMaxMin', 'asrAhead', 'autoAlign', 'lyricBudget',
    'sidAutoPf', 'sidAutoLyric', 'detect', 'accompany', 'coverPrefetch', 'guardOn', 'guardReserve', 'guardHeavy'];

  var AUDIT_ROWS = [
    { name: '性能保护 /api/perf/guard（enabled / reserve_pct / heavy_task_pause / sample_interval_sec）', where: 'perf_guard.py + bmPerfGuard 片段', status: 'ok', note: '有效：驱动 body.bm-perf-guard 降载、rAF 限帧与后端后台闸门 block_reason；接口与降载逻辑保留不变，已并入本面板「性能保护」组。' },
    { name: 'fx_mode 特效负载档（auto/eco/balanced/high）', where: '/api/perf_cfg → applyPerfEffective', status: 'ok', note: '有效：控制特效画布分辨率倍率与帧率预算（__PERF_DPR_SCALE__ / __PERF_FPS__）；已并入「特效与动画」。' },
    { name: 'decode_mode 解码方式（auto/hw/sw）', where: '/api/perf_cfg（仅保存与展示）', status: 'bad', note: '无效：后端 ffmpeg/缓存/硬字幕/歌词解码路径均未读取该值（实际按内置默认走）；已标注、不参与自动档位，原保存值保留不删除。' },
    { name: 'asr_threads_override 后台字幕线程覆盖', where: '/api/perf_cfg（仅 hw_detect 展示）', status: 'bad', note: '无效：asr_worker._asr_limits 未读取该值；已标注，后台线程统一由 asr_mode + 硬件自适应决定（原值保留）。' },
    { name: 'asr_mode + asr_max_minutes（AI 字幕后台档位 / 识别时长上限）', where: 'asr_worker._asr_limits()', status: 'ok', note: '有效：实际决定 ASR 线程数、是否低优先级与超长视频跳过上限；已并入「后台字幕处理」。' },
    { name: 'perf_render_hint（壁纸端渲染提示）', where: 'localStorage bm_perf_render_hint', status: 'ok', note: '有效：壁纸端读取 scale/fps；由 fx 档位自动写入，随本面板同步。' },
    { name: 'ui_trans_anim（界面切换过渡动画）', where: '#uiTransToggle / localstorage bm_ui_trans_anim', status: 'ok', note: '有效：由 setUiTransAnim 实际应用；已并入「特效与动画」同步控制（改这里等于点原开关）。' },
    { name: 'hdr_adapt_cfg（Windows HDR 适配）', where: 'localStorage bm_hdr_adapt_cfg + __bmApplyHdrAdapt', status: 'ok', note: '有效：原在旧性能卡片里，已迁入本面板「HDR 适配」组，不再丢失入口。' },
    { name: 'asr_ahead（云字幕 / 队列预生成数量）', where: '/api/cache/config + 前端 asrPrefetchNow', status: 'ok', note: '有效：控制切歌前预取队列数量；后端持久化即时生效，前端变量需刷新页面后按新值执行。' },
    { name: 'auto_pregen（闲时自动预生成字幕）', where: 'smart_lyric cfg / pre_gen', status: 'info', note: '有效：由 play_modes 按「字幕自动生成」总开关自动同步；本面板只显示状态、不单独开关，避免两边打架。' },
    { name: 'budget + auto_align_on_play（智能字幕性能预算 / 播放时自动读歌词打轴）', where: '/api/lyric/auto_cfg（smart_lyric）', status: 'ok', note: '有效：实际控制读歌词/自动打轴/识曲的后台力度；已并入「读歌词」组。' },
    { name: 'sid_auto_pf / sid_auto_lyric（队列听歌识曲预识别 / 识曲自动补词）', where: 'localStorage bm_sid_auto_pf / bm_sid_auto_lyric', status: 'ok', note: '有效：前端队列预识别实际读取；写入后刷新页面生效（面板内有标注）。' },
    { name: 'ktv_audio_pref（K歌默认伴奏方式）', where: 'localStorage bm_ktv_audio_pref', status: 'ok', note: '有效：决定原唱/伴奏切换策略；写入后下次播放或刷新页面生效（面板内有标注）。' },
    { name: 'bm_w4_coverhide_enabled（画面内嵌封面/硬字幕自动检测）', where: 'W4 片段 → /api/playmodes/subtitle_region', status: 'ok', note: '有效：运行时可直接开关（__bmW4CoverHide.setEnabled）；已并入「画面内容检测」。' },
    { name: 'media_autocache（播放自动落盘缓存）', where: '/api/cache/info + /api/cache/config（cache_media.should_autocache）', status: 'ok', note: '有效：控制自动缓存音频/MV；已并入「视频」组。' },
    { name: '旧性能卡片 #perfHwCard / #bmPgCardS', where: '统一面板 + 设置弹窗', status: 'info', note: '入口已隐藏并整合到本面板（DOM 与事件保留，不删数据）；设置弹窗顶部保留摘要卡片一键打开综合面板。' }
  ];

  var state = {
    phase: 'boot', inited: false, loading: false,
    support: { perf: false, guard: false, lyric: false, cache: false, wf: false },
    hw: null, wf: null, cfg: null, eff: null, guard: null, lyricCfg: null, lyricStats: null, cacheCfg: null,
    hwType: 'cpu', hwTier: 'balanced', hwReason: '',
    tier: 'auto', baseTier: 'balanced', items: {}, custom: {},
    subAuto: false, dragging: '', guardDragging: false,
    lastMsg: '', lastMsgOk: true, lastMsgAt: 0,
    firstRun: false, saved: false, hwChanged: false,
    sel: { mode: 'pending', guideVisible: false, buildHidden: false, popOpen: false, helpAdded: false, msg: '', busy: false, forceGuide: false },
    tickTimer: 0, lastPfScan: 0, bootedAt: Date.now()
  };

  /* ---------------- 小工具 ---------------- */
  function byId(id){ return document.getElementById(id); }
  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function clone(o){ return JSON.parse(JSON.stringify(o)); }
  function assign(){
    var o = arguments[0] || {};
    for (var i = 1; i < arguments.length; i++){
      var b = arguments[i];
      if (!b) continue;
      for (var k in b) if (Object.prototype.hasOwnProperty.call(b, k)) o[k] = b[k];
    }
    return o;
  }
  function nowMs(){ return Date.now(); }
  function esc(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
  function toast(msg, ms){
    try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(msg, ms || 2400); return; } }catch(e){}
  }
  function touchPrefs(){ try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){} }
  function lsRaw(k, def){ try{ var v = localStorage.getItem(k); return v == null ? def : v; }catch(e){ return def; } }
  function lsJson(k, def){
    try{
      var raw = localStorage.getItem(k);
      if (raw == null) return def;
      try{ return JSON.parse(raw); }catch(e){ return raw; }
    }catch(e){ return def; }
  }
  function lsSetRaw(k, v){ try{ localStorage.setItem(k, String(v)); }catch(e){} touchPrefs(); }
  function lsSetJson(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} touchPrefs(); }
  function boolVal(v, def){ if (v === undefined || v === null) return def; if (typeof v === 'boolean') return v; if (v === 'true' || v === '1' || v === 1) return true; if (v === 'false' || v === '0' || v === 0) return false; return def; }
  function apiGet(path){
    try{
      return fetch(path, { method: 'GET', cache: 'no-store' }).then(function(r){
        if (!r) return { ok: false, status: 0 };
        return r.json().catch(function(){ return { ok: false, status: r.status }; });
      }).catch(function(){ return { ok: false, network: true }; });
    }catch(e){ return Promise.resolve({ ok: false, network: true }); }
  }
  function apiPost(path, body){
    try{
      return fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}), cache: 'no-store' })
        .then(function(r){
          if (!r) return { ok: false, status: 0 };
          return r.json().catch(function(){ return { ok: false, status: r.status }; });
        }).catch(function(e){ return { ok: false, network: true, error: String(e && e.message || e) }; });
    }catch(e){ return Promise.resolve({ ok: false, network: true, error: String(e) }); }
  }
  function errText(j){
    if (!j) return '无响应';
    if (j.error) return String(j.error).slice(0, 120);
    if (j.network) return '网络错误';
    if (j.status === 404) return '后端未提供该接口（旧版后端，重启应用后生效）';
    return '未知错误';
  }
  function setMsg(text, ok){
    state.lastMsg = String(text || ''); state.lastMsgOk = ok !== false; state.lastMsgAt = nowMs();
    syncStatusLine();
  }

  /* ---------------- 档位 / 硬件检测 ---------------- */
  function presetTierNow(){ return state.tier === 'auto' ? state.hwTier : (state.tier === 'custom' ? state.baseTier : state.tier); }
  function tierLabel(tier, presetTier){
    if (tier === 'auto') return '自动（推荐：' + (PRESET_TIER_LABEL[presetTier] || presetTier) + '）';
    if (tier === 'custom') return '自定义（基于 ' + (PRESET_TIER_LABEL[presetTier] || presetTier) + '）';
    return PRESET_TIER_LABEL[tier] || tier;
  }
  function classifyHw(hw){
    var Type = 'cpu', names = [];
    try{
      var gpus = (hw && Array.isArray(hw.gpus)) ? hw.gpus : [];
      var kinds = {};
      gpus.forEach(function(g){
        var k = String(g && g.kind || 'other');
        kinds[k] = (kinds[k] || 0) + 1;
        if (g && g.name) names.push(String(g.name));
      });
      if (kinds.dgpu_nvidia) Type = 'nvidia';
      else if (kinds.dgpu_amd) Type = 'amd_dgpu';
      else if (kinds.igpu_intel) Type = 'intel_igpu';
      else if (kinds.igpu_amd) Type = 'amd_igpu';
      else if (kinds.other) Type = 'other';
      else Type = 'cpu';
    }catch(e){ Type = 'cpu'; }
    return { type: Type, names: names };
  }
  function recommendTier(type, hw){
    var cores = Number(hw && hw.cpu_cores) || 0;
    var th = Number(hw && hw.cpu_threads) || cores || 0;
    var ram = Number(hw && hw.ram_gb) || 0;
    var t = 'eco', why = '';
    if (type === 'nvidia' || type === 'amd_dgpu'){
      if (th >= 12 && ram >= 16){ t = 'high'; why = '独显 + 高核心/大内存，可开全特效并保留较重后台字幕'; }
      else if (th >= 8 && ram >= 8){ t = 'balanced'; why = '有独显但 CPU/内存一般，建议均衡流畅、后台字幕省电'; }
      else { t = 'eco'; why = '有独显但 CPU/内存偏小，默认省电低耗避免卡顿'; }
    } else if (type === 'intel_igpu' || type === 'amd_igpu'){
      if (cores >= 6 && th >= 8 && ram >= 12){ t = 'balanced'; why = '核显 + 中等以上 CPU/内存，建议均衡（前台特效够用、后台降载）'; }
      else { t = 'eco'; why = '核显且 CPU/内存偏弱，默认省电低耗保证流畅'; }
    } else if (type === 'other'){
      if (th >= 12 && ram >= 16){ t = 'balanced'; why = '显卡能力未知 + 多核大内存，保守按均衡处理'; }
      else { t = 'eco'; why = '显卡能力未知，默认省电低耗'; }
    } else {
      if (th >= 16 && ram >= 16){ t = 'balanced'; why = '纯 CPU（无独显/核显）+ 多核大内存，建议均衡并减少特效与后台占用'; }
      else { t = 'eco'; why = '纯 CPU / 虚拟显示，默认省电低耗，关闭装饰动画与画面检测'; }
    }
    return { tier: t, why: why };
  }
  function computeHw(){
    var hw = state.hw || {};
    var c = classifyHw(hw);
    state.hwType = c.type;
    var rec = recommendTier(c.type, hw);
    state.hwTier = rec.tier;
    var cores = Number(hw.cpu_cores) || 0, th = Number(hw.cpu_threads) || 0, ram = Number(hw.ram_gb) || 0;
    var gpuNames = c.names.length ? c.names.join('、') : '未识别到显卡';
    var wf = state.wf || {};
    var aiSep = '';
    if (wf && wf.ok !== false){
      aiSep = wf.ai_sep_ready ? ('AI 人声分离：已就绪' + (wf.ai_sep_note ? '（' + String(wf.ai_sep_note).slice(0, 60) + '）' : '')) : ('AI 人声分离：未部署（' + String(wf.ai_sep_note || '将回退 B 站伴奏 / 本机消音').slice(0, 60) + '）');
    }
    state.hwReason = '检测到 ' + (HW_TYPE_LABEL[c.type] || c.type) + '（' + gpuNames + '）· ' + cores + ' 核 ' + th + ' 线程 · 内存约 ' + ram + ' GB → 推荐「' + (PRESET_TIER_LABEL[rec.tier] || rec.tier) + '」：' + rec.why;
    state._hwNames = gpuNames;
    state._aiSepText = aiSep;
    return rec;
  }

  /* ---------------- 旧值读取 / 归一化 ---------------- */
  function normalizeItem(key, v){
    switch (key){
      case 'fxMode': return (['auto', 'eco', 'balanced', 'high'].indexOf(v) >= 0) ? v : 'auto';
      case 'asrMode': return (['auto', 'balanced', 'fast'].indexOf(v) >= 0) ? v : 'auto';
      case 'asrMaxMin': var n1 = Number(v); return ([5, 10, 15, 30, 60].indexOf(n1) >= 0) ? n1 : 15;
      case 'lyricBudget': return (['eco', 'balanced', 'fast'].indexOf(v) >= 0) ? v : 'balanced';
      case 'asrAhead': var n2 = Number(v); return ([0, 1, 3, 5, 8, 10, 15, 20, 30].indexOf(n2) >= 0) ? n2 : 8;
      case 'mediaCache': var n3 = Number(v); return ([0, 1, 2].indexOf(n3) >= 0) ? n3 : 1;
      case 'guardReserve': var n4 = Number(v); if (!isFinite(n4)) n4 = 30; return Math.max(0, Math.min(50, Math.round(n4 / 10) * 10));
      case 'accompany': return (['auto', 'bili', 'ai', 'local'].indexOf(v) >= 0) ? v : 'auto';
      case 'coverPrefetch': var n5 = Number(v); return ([0, 24, 60, 120].indexOf(n5) >= 0) ? n5 : 60;
      case 'hdrMode': return v === 'off' ? 'off' : 'auto';
      case 'hdrGain': var n6 = Number(v); if (!isFinite(n6)) n6 = 105; return Math.max(80, Math.min(130, Math.round(n6 / 5) * 5));
      default: return (typeof state.items[key] === 'boolean' || key in { autoAlign: 1, sidAutoPf: 1, sidAutoLyric: 1, detect: 1, uiTrans: 1, anim: 1, homeFx: 1, stageFx: 1, lyricAnim: 1, videoBg: 1, stageVideo: 1, guardOn: 1, guardHeavy: 1 }) ? !!v : v;
    }
  }
  function readBackendValues(){
    var out = {};
    if (state.cfg){
      out.fxMode = normalizeItem('fxMode', state.cfg.fx_mode || 'auto');
      out.asrMode = normalizeItem('asrMode', state.cfg.asr_mode || 'auto');
      out.asrMaxMin = normalizeItem('asrMaxMin', state.cfg.asr_max_minutes != null ? state.cfg.asr_max_minutes : 15);
    }
    if (state.lyricCfg){
      out.lyricBudget = normalizeItem('lyricBudget', state.lyricCfg.budget || 'balanced');
      out.autoAlign = boolVal(state.lyricCfg.auto_align_on_play, true);
    }
    if (state.cacheCfg){
      out.asrAhead = normalizeItem('asrAhead', state.cacheCfg.asr_ahead != null ? state.cacheCfg.asr_ahead : 8);
      out.mediaCache = normalizeItem('mediaCache', state.cacheCfg.media_autocache != null ? state.cacheCfg.media_autocache : 1);
    }
    if (state.guard){
      out.guardOn = boolVal(state.guard.enabled, true);
      out.guardReserve = normalizeItem('guardReserve', state.guard.reserve_pct != null ? state.guard.reserve_pct : 30);
      out.guardHeavy = boolVal(state.guard.heavy_task_pause, true);
    }
    return out;
  }
  function readLegacyFrontendValues(){
    var out = {};
    out.uiTrans = (function(){ var cb = byId('uiTransToggle'); if (cb) return !!cb.checked; return lsJson('bm_ui_trans_anim', true) !== false; })();
    out.detect = lsRaw('bm_w4_coverhide_enabled', '1') !== '0';
    out.sidAutoPf = lsJson('bm_sid_auto_pf', true) !== false;
    out.sidAutoLyric = lsJson('bm_sid_auto_lyric', true) !== false;
    var acc = lsJson('bm_ktv_audio_pref', 'auto');
    out.accompany = (['auto', 'bili', 'ai', 'local'].indexOf(acc) >= 0) ? acc : 'auto';
    var hc = lsJson('bm_hdr_adapt_cfg', null);
    out.hdrMode = (hc && typeof hc === 'object' && hc.mode === 'off') ? 'off' : 'auto';
    out.hdrGain = normalizeItem('hdrGain', hc && typeof hc === 'object' && hc.gain != null ? hc.gain : 105);
    return out;
  }
  function applyUiTrans(on){
    on = !!on;
    try{
      var cb = byId('uiTransToggle');
      if (cb){
        if (!!cb.checked !== on){
          cb.checked = on;
          try{ cb.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
        }
        return;
      }
    }catch(e){}
    lsSetJson('bm_ui_trans_anim', on);
    try{ if (document.body) document.body.classList.toggle('trans-on', on); }catch(e2){}
  }
  function applyDetect(on){
    on = !!on;
    var w4 = null;
    try{ w4 = window.__bmW4CoverHide; }catch(e){}
    if (w4 && typeof w4.setEnabled === 'function'){
      try{ w4.setEnabled(on); }catch(e){}
    }
    try{ localStorage.setItem('bm_w4_coverhide_enabled', on ? '1' : '0'); }catch(e){}
    touchPrefs();
  }
  function applyHdr(){
    var cfg = { mode: state.items.hdrMode === 'off' ? 'off' : 'auto', gain: normalizeItem('hdrGain', state.items.hdrGain) };
    lsSetJson('bm_hdr_adapt_cfg', cfg);
    try{ if (typeof window.__bmApplyHdrAdapt === 'function') window.__bmApplyHdrAdapt(); }catch(e){}
    try{
      var m = byId('pfHdrMode'); if (m) m.value = cfg.mode;
      var g = byId('pfHdrGain'); if (g) g.value = String(cfg.gain);
      var gv = byId('pfHdrGainVal'); if (gv) gv.textContent = cfg.gain + '%';
    }catch(e){}
  }
  function applyBodyClasses(){
    var b = document.body;
    if (!b) return;
    var map = [
      ['bm-ph-anim-off', !state.items.anim],
      ['bm-ph-homefx-off', !state.items.homeFx],
      ['bm-ph-stagefx-off', !state.items.stageFx],
      ['bm-ph-lyricanim-off', !state.items.lyricAnim],
      ['bm-ph-novideobg', !state.items.videoBg],
      ['bm-ph-nostagevideo', !state.items.stageVideo]
    ];
    for (var i = 0; i < map.length; i++){
      var cls = map[i][0], on = !!map[i][1];
      if (b.classList.contains(cls) !== on) b.classList.toggle(cls, on);
    }
    enforceVideoPause();
  }
  function pauseEl(id){
    try{ var v = byId(id); if (v && typeof v.pause === 'function' && !v.paused){ v.pause(); } }catch(e){}
  }
  function enforceVideoPause(){
    if (!state.items.videoBg) pauseEl('bgVideo');
    if (!state.items.stageVideo) pauseEl('fxBgVideo');
  }
  function refreshEffective(){
    var eff = state.eff;
    if (!eff) return;
    var called = false;
    try{
      if (typeof window.applyPerfEffective === 'function'){ window.applyPerfEffective(eff); called = true; }
    }catch(e){}
    try{
      if (!called && typeof applyPerfEffective === 'function'){ applyPerfEffective(eff); called = true; }
    }catch(e2){}
    if (called) return;
    /* 页面内 applyPerfEffective 不在全局作用域时的等价兜底（与 player.html 同公式） */
    try{
      var t = eff.fx_tier || 'balanced';
      var scale = t === 'eco' ? 0.7 : (t === 'balanced' ? 0.88 : 1.0);
      var fps = t === 'eco' ? 30 : (t === 'balanced' ? (window.__WP_MODE__ ? 36 : 45) : (window.__WP_MODE__ ? 40 : 60));
      window.__PERF_DPR_SCALE__ = scale;
      window.__PERF_FPS__ = fps;
      if (!window.__WP_MODE__){
        try{ localStorage.setItem('bm_perf_render_hint', JSON.stringify({ scale: scale, fps: fps, tier: t })); }catch(e3){}
        touchPrefs();
      }
    }catch(e4){}
  }
  function syncHiddenLegacy(){
    try{
      var pf = byId('pfFxMode'); if (pf && state.cfg) pf.value = normalizeItem('fxMode', state.cfg.fx_mode || 'auto');
      var pa = byId('pfAsrMode'); if (pa && state.cfg) pa.value = normalizeItem('asrMode', state.cfg.asr_mode || 'auto');
      var pm = byId('pfAsrMax'); if (pm && state.cfg) pm.value = String(normalizeItem('asrMaxMin', state.cfg.asr_max_minutes != null ? state.cfg.asr_max_minutes : 15));
      var pd = byId('pfDecMode'); if (pd && state.cfg) pd.value = (state.cfg.decode_mode || 'auto');
      var sa = byId('selAsrAhead'); if (sa && state.cacheCfg) sa.value = String(normalizeItem('asrAhead', state.cacheCfg.asr_ahead != null ? state.cacheCfg.asr_ahead : 8));
      var sm = byId('selMediaCache'); if (sm && state.cacheCfg) sm.value = String(normalizeItem('mediaCache', state.cacheCfg.media_autocache != null ? state.cacheCfg.media_autocache : 1));
    }catch(e){}
  }

  /* ---------------- 歌单封面预取（新功能：按面板预算预加载歌单列表封面） ---------------- */
  var coverPf = { enabled: false, budget: 0, done: 0, failed: 0, queue: [], running: false, seen: {}, scanTimer: 0 };
  function coverPfState(){ return { enabled: !!coverPf.enabled, budget: coverPf.budget, done: coverPf.done, failed: coverPf.failed, queued: coverPf.queue.length, running: !!coverPf.running, seen: Object.keys(coverPf.seen).length }; }
  function coverPfConfigure(budget){
    budget = Math.max(0, Number(budget) || 0);
    if (coverPf.budget === budget && coverPf.enabled === (budget > 0)){ scheduleCoverScan(60); return; }
    coverPf.budget = budget;
    coverPf.enabled = budget > 0;
    if (!coverPf.enabled){ coverPf.queue = []; }
    scheduleCoverScan(60);
  }
  function coverPfReset(){
    coverPf.done = 0; coverPf.failed = 0; coverPf.queue = []; coverPf.running = false; coverPf.seen = {};
  }
  function collectCoverUrls(){
    var out = [], seen = {};
    var sel = 'img[loading="lazy"][src], .qrow img[src], .pmm-row img[src], #upNextList img[src], #plmPop img[src], #plmList img[src], .sidebar img[src], .bm9-row img[src], .psq-th[src], .lof-th[src]';
    var imgs = [];
    try{ imgs = document.querySelectorAll(sel); }catch(e){ imgs = []; }
    for (var i = 0; i < imgs.length; i++){
      var img = imgs[i], src = '';
      try{
        if (img.complete && img.naturalWidth > 0) continue;   /* 已由浏览器载入的不重复预取 */
        src = String(img.currentSrc || img.getAttribute('src') || '');
      }catch(e){ src = ''; }
      if (!src || src === 'about:blank') continue;
      if (!/^(https?:)?\/\//i.test(src) && src.charAt(0) !== '/' && src.indexOf('data:image/') !== 0) continue;
      if (seen[src] || out.length >= 60) continue;
      seen[src] = 1; out.push(src);
    }
    return out;
  }
  function scheduleCoverScan(delay){
    if (coverPf.scanTimer) return;
    coverPf.scanTimer = setTimeout(function(){ coverPf.scanTimer = 0; coverScan(); }, Math.max(20, delay || 300));
  }
  function coverScan(){
    if (!coverPf.enabled || document.hidden){ updatePfStatus(); return; }
    state.lastPfScan = nowMs();
    var urls = collectCoverUrls();
    for (var i = 0; i < urls.length; i++){
      var u = urls[i];
      if (coverPf.seen[u]) continue;
      if ((coverPf.done + coverPf.failed + coverPf.queue.length) >= coverPf.budget) break;
      if (coverPf.queue.length >= 16) break;
      coverPf.seen[u] = 1;
      coverPf.queue.push(u);
    }
    coverPump();
    updatePfStatus();
  }
  function coverPump(){
    if (coverPf.running || !coverPf.enabled) return;
    if (!coverPf.queue.length) return;
    if ((coverPf.done + coverPf.failed) >= coverPf.budget){ coverPf.queue = []; return; }
    coverPf.running = true;
    var u = coverPf.queue.shift();
    var im = new Image();
    var finished = false;
    function fin(ok){
      if (finished) return;
      finished = true;
      coverPf.running = false;
      if (ok) coverPf.done++; else { coverPf.failed++; delete coverPf.seen[u]; }
      try{ im.onload = null; im.onerror = null; }catch(e){}
      updatePfStatus();
      setTimeout(coverPump, 50);
    }
    im.onload = function(){ fin(true); };
    im.onerror = function(){ fin(false); };
    try{ im.referrerPolicy = 'no-referrer'; }catch(e){}
    try{ im.src = u; }catch(e){ fin(false); return; }
    setTimeout(function(){ if (!finished){ if (im.complete && im.naturalWidth > 0) fin(true); else fin(false); } }, 6000);
  }

  /* ---------------- 前端项应用 ---------------- */
  function applyFrontendItem(key){
    if (BODY_KEYS.indexOf(key) >= 0){ applyBodyClasses(); return; }
    if (key === 'uiTrans'){ applyUiTrans(state.items.uiTrans); return; }
    if (key === 'detect'){ applyDetect(state.items.detect); return; }
    if (key === 'hdrMode' || key === 'hdrGain'){ applyHdr(); return; }
    if (key === 'sidAutoPf'){ lsSetJson('bm_sid_auto_pf', !!state.items.sidAutoPf); return; }
    if (key === 'sidAutoLyric'){ lsSetJson('bm_sid_auto_lyric', !!state.items.sidAutoLyric); return; }
    if (key === 'accompany'){ lsSetJson('bm_ktv_audio_pref', String(state.items.accompany)); return; }
    if (key === 'coverPrefetch'){ coverPfConfigure(state.items.coverPrefetch); return; }
    if (key === 'asrAhead'){ lsSetJson('bm_asr_ahead', Number(state.items.asrAhead)); return; }
  }
  function applyFrontendAll(){
    applyBodyClasses();
    applyUiTrans(state.items.uiTrans);
    applyDetect(state.items.detect);
    applyHdr();
    lsSetJson('bm_sid_auto_pf', !!state.items.sidAutoPf);
    lsSetJson('bm_sid_auto_lyric', !!state.items.sidAutoLyric);
    lsSetJson('bm_ktv_audio_pref', String(state.items.accompany));
    lsSetJson('bm_asr_ahead', Number(state.items.asrAhead));
    coverPfConfigure(state.items.coverPrefetch);
  }

  /* ---------------- 后端保存 ---------------- */
  function pushKeys(keys){
    var has = function(k){ return keys.indexOf(k) >= 0; };
    if (has('fxMode') || has('asrMode') || has('asrMaxMin')){
      var pp = {};
      if (has('fxMode')) pp.fx_mode = state.items.fxMode;
      if (has('asrMode')) pp.asr_mode = state.items.asrMode;
      if (has('asrMaxMin')) pp.asr_max_minutes = Number(state.items.asrMaxMin);
      apiPost('/api/perf_cfg', pp).then(function(j){
        if (j && j.ok){
          state.cfg = j.cfg || state.cfg; state.eff = j.effective || state.eff;
          if (state.eff && state.eff.hw) state.hw = state.eff.hw;
          refreshEffective(); syncHiddenLegacy();
          setMsg('已保存并立即生效：特效 / 后台字幕设置', true);
        } else {
          setMsg('保存特效/后台字幕失败：' + errText(j), false);
        }
        syncUi();
      });
    }
    if (has('lyricBudget') || has('autoAlign')){
      var lp = {};
      if (has('lyricBudget')) lp.budget = state.items.lyricBudget;
      if (has('autoAlign')) lp.auto_align_on_play = !!state.items.autoAlign;
      apiPost('/api/lyric/auto_cfg', lp).then(function(j){
        if (j && j.ok !== false && (j.cfg || j.ok)){
          if (j.cfg) state.lyricCfg = j.cfg;
          else { state.lyricCfg = assign({}, state.lyricCfg || {}); if (has('lyricBudget')) state.lyricCfg.budget = lp.budget; if (has('autoAlign')) state.lyricCfg.auto_align_on_play = lp.auto_align_on_play; }
          if (j.stats) state.lyricStats = j.stats;
          setMsg('已保存并立即生效：读歌词 / 字幕预算', true);
        } else {
          setMsg('保存读歌词/字幕预算失败：' + errText(j), false);
        }
        syncUi();
      });
    }
    if (has('asrAhead') || has('mediaCache')){
      var cp = {};
      if (has('asrAhead')) cp.asr_ahead = Number(state.items.asrAhead);
      if (has('mediaCache')) cp.media_autocache = Number(state.items.mediaCache);
      if (has('asrAhead')) lsSetJson('bm_asr_ahead', Number(state.items.asrAhead));
      apiPost('/api/cache/config', cp).then(function(j){
        if (j && j.ok !== false){
          state.cacheCfg = assign({}, state.cacheCfg || {}, (j.cfg || cp));
          setMsg('已保存并立即生效：队列预取 / 缓存设置（前端预取下一轮起按新值）', true);
          syncHiddenLegacy();
        } else {
          setMsg('保存队列预取/缓存失败：' + errText(j), false);
        }
        syncUi();
      });
    }
    if (has('guardOn') || has('guardReserve') || has('guardHeavy')){
      var gp = {};
      if (has('guardOn')) gp.enabled = !!state.items.guardOn;
      if (has('guardReserve')) gp.reserve_pct = Number(state.items.guardReserve);
      if (has('guardHeavy')) gp.heavy_task_pause = !!state.items.guardHeavy;
      apiPost('/api/perf/guard', gp).then(function(j){
        if (j && j.ok !== false && typeof j.enabled === 'boolean'){
          state.guard = j;
          setMsg('已保存并立即生效：性能保护', true);
        } else {
          setMsg('保存性能保护失败：' + errText(j), false);
        }
        try{ if (typeof window.__bmPerfGuardRefresh === 'function') window.__bmPerfGuardRefresh(); }catch(e){}
        syncUi();
      });
    }
    /* 前端持久项 */
    if (has('asrAhead')) lsSetJson('bm_asr_ahead', Number(state.items.asrAhead));
    if (has('detect')) applyDetect(state.items.detect);
    if (has('sidAutoPf')) lsSetJson('bm_sid_auto_pf', !!state.items.sidAutoPf);
    if (has('sidAutoLyric')) lsSetJson('bm_sid_auto_lyric', !!state.items.sidAutoLyric);
    if (has('accompany')) lsSetJson('bm_ktv_audio_pref', String(state.items.accompany));
    if (has('uiTrans')) applyUiTrans(state.items.uiTrans);
    if (has('hdrMode') || has('hdrGain')) applyHdr();
    if (has('coverPrefetch')) coverPfConfigure(state.items.coverPrefetch);
    if (keys.some(function(k){ return BODY_KEYS.indexOf(k) >= 0; })) applyBodyClasses();
  }
  function pushAllDiffs(){
    var cur = readBackendValues();
    var keys = [];
    BACKEND_KEYS.forEach(function(k){
      if (cur[k] !== undefined && state.items[k] !== cur[k]) keys.push(k);
    });
    var curF = readLegacyFrontendValues();
    LEGACY_FRONT_KEYS.forEach(function(k){
      if (curF[k] !== undefined && state.items[k] !== curF[k]) keys.push(k);
    });
    if (keys.length) pushKeys(keys);
    return keys;
  }

  /* ---------------- 状态持久化 / 首次自动档位 ---------------- */
  function saveState(){
    lsSetJson(LS_STATE, {
      v: 1, tier: state.tier, baseTier: state.baseTier,
      items: state.items, custom: state.custom,
      hwType: state.hwType, hwTier: state.hwTier, updatedAt: nowMs()
    });
  }
  function reconcileInit(){
    var saved = lsJson(LS_STATE, null);
    var recTier = state.hwTier;
    if (saved && typeof saved === 'object' && saved.v === 1 && saved.items && typeof saved.items === 'object'){
      state.saved = true; state.firstRun = false;
      state.tier = (['auto', 'eco', 'balanced', 'high', 'custom'].indexOf(saved.tier) >= 0) ? saved.tier : 'auto';
      state.baseTier = (['eco', 'balanced', 'high'].indexOf(saved.baseTier) >= 0) ? saved.baseTier : recTier;
      var preset = PRESETS[state.tier === 'auto' ? recTier : state.baseTier];
      state.items = clone(preset);
      ALL_KEYS.forEach(function(k){
        if (saved.items[k] !== undefined) state.items[k] = normalizeItem(k, saved.items[k]);
      });
      state.custom = assign({}, saved.custom || {});
      /* 后端字段以实时后端为准（用户可能在设置弹窗/歌词工具里改过） */
      var cur = readBackendValues();
      var curF = readLegacyFrontendValues();
      BACKEND_KEYS.forEach(function(k){
        if (cur[k] !== undefined){
          state.items[k] = cur[k];
          if (cur[k] !== preset[k]) state.custom[k] = !!state.support[backendSupportOf(k)] || state.custom[k]; else delete state.custom[k];
        }
      });
      LEGACY_FRONT_KEYS.forEach(function(k){
        if (curF[k] !== undefined){
          state.items[k] = curF[k];
          if (curF[k] !== preset[k]) state.custom[k] = true; else delete state.custom[k];
        }
      });
      Object.keys(state.custom).forEach(function(k){ if (!state.custom[k]) delete state.custom[k]; });
      if (Object.keys(state.custom).length === 0){
        if (state.tier === 'custom') state.tier = 'auto';
      } else if (state.tier !== 'custom'){
        if (state.tier === 'auto') state.baseTier = recTier;
        state.tier = 'custom';
      }
      /* 自动档且检测到硬件变化（换电脑/驱动变化）：按新硬件重新套用推荐档位 */
      if (state.tier === 'auto' && saved.hwTier && saved.hwTier !== recTier){
        state.hwChanged = true;
        state.items = clone(PRESETS[recTier]);
        state.custom = {};
        saveState();
        applyFrontendAll();
        pushAllDiffs();
        setMsg('检测到硬件变化：已按新硬件自动切换推荐档位「' + (PRESET_TIER_LABEL[recTier] || recTier) + '」', true);
      } else {
        saveState();
        applyFrontendAll();
        state.lastMsg = ''; state.lastMsgOk = true;
      }
    } else {
      /* 首次使用：按硬件推荐档位给默认；只覆盖仍是旧默认值的项，用户改过的保留并标自定义 */
      state.saved = false; state.firstRun = true;
      state.tier = 'auto'; state.baseTier = recTier;
      state.items = clone(PRESETS[recTier]);
      state.custom = {};
      var cur2 = readBackendValues();
      var curF2 = readLegacyFrontendValues();
      BACKEND_KEYS.forEach(function(k){
        if (cur2[k] === undefined) return;
        if (cur2[k] !== LEGACY_DEFAULTS[k] && cur2[k] !== state.items[k]){
          state.items[k] = cur2[k];
          state.custom[k] = true;
        }
      });
      LEGACY_FRONT_KEYS.forEach(function(k){
        if (curF2[k] === undefined) return;
        if (curF2[k] !== LEGACY_DEFAULTS[k] && curF2[k] !== state.items[k]){
          state.items[k] = curF2[k];
          state.custom[k] = true;
        }
      });
      if (Object.keys(state.custom).length > 0){
        /* 旧设置里用户改过的项被保留：整体标记为「自定义（基于推荐档位）」 */
        state.tier = 'custom'; state.baseTier = recTier;
      }
      saveState();
      applyFrontendAll();
      pushAllDiffs();
      state.lastMsg = '已按硬件自动选择「' + (PRESET_TIER_LABEL[recTier] || recTier) + '」并应用默认'
        + (state.tier === 'custom' ? '（保留了你此前改过的 ' + Object.keys(state.custom).length + ' 项，标为自定义）' : '');
      state.lastMsgOk = true;
    }
    state.phase = 'ready';
    updateLiveTexts();
  }
  function backendSupportOf(k){
    if (k === 'fxMode' || k === 'asrMode' || k === 'asrMaxMin') return 'perf';
    if (k === 'lyricBudget' || k === 'autoAlign') return 'lyric';
    if (k === 'asrAhead' || k === 'mediaCache') return 'cache';
    if (k === 'guardOn' || k === 'guardReserve' || k === 'guardHeavy') return 'guard';
    return 'perf';
  }

  function loadAll(){
    state.loading = true;
    var jobs = [
      apiGet('/api/perf_cfg').then(function(j){
        if (j && j.ok && j.effective){ state.cfg = j.cfg || {}; state.eff = j.effective; state.hw = j.effective.hw || null; state.support.perf = true; }
        else if (j && j.effective){ state.cfg = j.cfg || {}; state.eff = j.effective; state.hw = j.effective.hw || null; state.support.perf = true; }
        else if (j && j.ok && j.cfg){ state.cfg = j.cfg; state.support.perf = true; }
        else state.support.perf = false;
      }),
      apiGet('/api/hw/workflow').then(function(j){
        if (j && j.ok !== false){ state.wf = j; state.support.wf = true; } else { state.wf = null; state.support.wf = false; }
      }),
      apiGet('/api/lyric/auto_cfg').then(function(j){
        if (j && j.ok !== false && j.cfg){ state.lyricCfg = j.cfg; state.lyricStats = j.stats || null; state.support.lyric = true; }
        else state.support.lyric = false;
      }),
      apiGet('/api/cache/info').then(function(j){
        if (j && j.ok !== false && j.cfg){ state.cacheCfg = j.cfg; state.support.cache = true; }
        else state.support.cache = false;
      }),
      apiGet('/api/perf/guard').then(function(j){
        if (j && j.ok !== false && typeof j.enabled === 'boolean'){ state.guard = j; state.support.guard = true; }
        else state.support.guard = false;
      })
    ];
    return Promise.all(jobs).then(function(){
      state.loading = false;
      computeHw();
      if (!state.inited){
        state.inited = true;
        reconcileInit();
      } else {
        /* 已初始化后再次刷新：后端值回填 + 保持当前档位/自定义项 */
        var cur = readBackendValues();
        BACKEND_KEYS.forEach(function(k){ if (cur[k] !== undefined) state.items[k] = cur[k]; });
        var curF = readLegacyFrontendValues();
        LEGACY_FRONT_KEYS.forEach(function(k){ if (curF[k] !== undefined) state.items[k] = curF[k]; });
        saveState();
        applyFrontendAll();
        state.phase = 'ready';
      }
      syncUi();
      return state;
    });
  }

  function reloadAll(opts){
    opts = opts || {};
    state.phase = 'loading';
    syncUi();
    if (opts.forgetFirstRun){ try{ localStorage.removeItem(LS_STATE); state.inited = false; }catch(e){} }
    return loadAll().then(function(){
      syncUi();
      return window.__bmPerfHw.state();
    });
  }
  function reprobeHw(){
    var btn = byId('bmPhReprobe');
    if (btn){ btn.disabled = true; btn.textContent = '检测中…'; }
    apiGet('/api/hw_info?force=1').then(function(j){
      if (j && j.ok && j.effective){
        state.cfg = j.cfg || state.cfg; state.eff = j.effective; state.hw = j.effective.hw || state.hw;
        computeHw(); applyFrontendAll(); refreshEffective(); syncHiddenLegacy();
        setMsg('已重新实测硬件与解码能力：推荐「' + (PRESET_TIER_LABEL[state.hwTier] || state.hwTier) + '」', true);
      } else {
        setMsg('重新检测硬件失败：' + errText(j), false);
      }
      if (btn){ btn.disabled = false; btn.textContent = '重新检测硬件'; }
      syncUi();
    });
  }

  /* ---------------- 档位切换 / 单项微调 ---------------- */
  function applyTier(tier, opts){
    opts = opts || {};
    if (tier !== 'auto' && !PRESETS[tier]) tier = 'auto';
    var recTier = state.hwTier || 'balanced';
    var presetTier = tier === 'auto' ? recTier : tier;
    state.tier = tier;
    state.baseTier = presetTier;
    state.items = clone(PRESETS[presetTier]);
    state.custom = {};
    saveState();
    applyFrontendAll();
    var pushed = pushAllDiffs();
    updateLiveTexts();
    syncUi();
    setMsg('已切换并应用：' + tierLabel(tier, presetTier) + (pushed && pushed.length ? '（保存 ' + pushed.length + ' 项）' : '（与当前一致）'), true);
    if (typeof opts.done === 'function') opts.done();
  }
  function setItem(key, value, opts){
    opts = opts || {};
    if (!(key in state.items)) return;
    value = normalizeItem(key, value);
    if (state.items[key] === value){ syncUi(); return; }
    var presetTier = presetTierNow();
    var preset = PRESETS[presetTier];
    state.items[key] = value;
    if (value !== preset[key]) state.custom[key] = true; else delete state.custom[key];
    if (Object.keys(state.custom).length > 0) state.tier = 'custom';
    else if (state.tier === 'custom') state.tier = 'auto';
    saveState();
    applyFrontendItem(key);
    pushKeys([key]);
    updateLiveTexts();
    syncUi();
  }

  /* ---------------- 字幕自动生成（与页面原有模式开关同源） ---------------- */
  function syncSubtitleFromDom(){
    var bar = byId('pmBar'), on = false;
    if (bar){
      var onb = bar.querySelector('.pm-btn[data-pm-mode].on');
      if (onb) on = onb.getAttribute('data-pm-mode') === 'ktv';
      else on = bar.getAttribute('data-pm-mode') === 'ktv';
      if (!onb && !bar.getAttribute('data-pm-mode') && window.__bmPlayMode === 'ktv') on = true;
    } else if (window.__bmPlayMode === 'ktv') on = true;
    if (on !== state.subAuto){
      state.subAuto = on;
      updateLiveTexts();
    }
  }
  function setSubtitleAuto(on){
    on = !!on;
    var want = on ? 'ktv' : 'normal';
    syncSubtitleFromDom();
    if ((state.subAuto ? 'ktv' : 'normal') === want){ syncUi(); return; }
    var btn = qs('#pmBar .pm-btn[data-pm-mode="' + want + '"]');
    if (btn){
      try{ btn.click(); }catch(e){}
      setTimeout(function(){ syncSubtitleFromDom(); syncUi(); }, 60);
      setTimeout(function(){ syncSubtitleFromDom(); syncUi(); }, 700);
    } else {
      toast('未找到字幕自动生成开关（页面尚未就绪）', 2200);
    }
    syncUi();
  }

  /* ---------------- UI 构建 ---------------- */
  function optList(pairs){ return pairs.map(function(p){ return '<option value="' + p[0] + '">' + p[1] + '</option>'; }).join(''); }
  function selHtml(id, key, pairs){
    return '<select class="bm-ph-sel" id="' + id + '" data-bm-ph-item="' + key + '" aria-label="' + id + '">' + optList(pairs) + '</select>';
  }
  function chkHtml(id, key, label, desc, wide){
    return '<label class="bm-ph-item' + (wide ? ' bm-ph-wide' : '') + '" data-bm-ph-row="' + key + '">'
      + '<span class="bm-ph-l"><b>' + label + '</b>' + (desc ? '<em>' + desc + '</em>' : '') + '</span>'
      + '<input type="checkbox" class="bm-ph-cb" id="' + id + '" data-bm-ph-item="' + key + '">'
      + '</label>';
  }
  function rangeHtml(id, key, min, max, step, label, desc, wide){
    return '<label class="bm-ph-item' + (wide ? ' bm-ph-wide' : '') + '" data-bm-ph-row="' + key + '">'
      + '<span class="bm-ph-l"><b>' + label + '</b>' + (desc ? '<em>' + desc + '</em>' : '') + '</span>'
      + '<span class="bm-ph-range-wrap"><input type="range" class="bm-ph-range" id="' + id + '" data-bm-ph-item="' + key + '" min="' + min + '" max="' + max + '" step="' + step + '"><b class="bm-ph-val" id="' + id + 'Val">—</b></span>'
      + '</label>';
  }
  function selRow(id, key, label, desc, pairs, wide){
    return '<label class="bm-ph-item' + (wide ? ' bm-ph-wide' : '') + '" data-bm-ph-row="' + key + '">'
      + '<span class="bm-ph-l"><b>' + label + '</b>' + (desc ? '<em>' + desc + '</em>' : '') + '</span>'
      + selHtml(id, key, pairs)
      + '</label>';
  }

  function sectionHtml(){
    var h = '';
    h += '<div class="bm-w2-sec-t">⚡ 性能与硬件（综合控制）</div>';
    h += '<div class="bm-w2-sec-b"><div class="bm-ph-root" id="bmPhRoot">';

    /* 硬件卡片 */
    h += '<div class="bm-ph-card bm-ph-hw" id="bmPhHwCard">'
      + '<div class="bm-ph-hw-top">'
      +   '<span class="bm-ph-badge" id="bmPhHwType">检测硬件中…</span>'
      +   '<span class="bm-ph-badge ok" id="bmPhRec">推荐档位：—</span>'
      +   '<span class="bm-ph-badge" id="bmPhGuardBadge">性能保护：—</span>'
      +   '<button type="button" class="bm-ph-mini" id="bmPhReprobe" title="重新实测显卡硬解码与驱动（约几秒，不朗读不弹窗）">重新检测硬件</button>'
      + '</div>'
      + '<div class="bm-ph-hw-text" id="bmPhHwText">正在检测 CPU / 显卡 / 内存与硬解码能力…</div>'
      + '<div class="bm-ph-hw-sub" id="bmPhHwSub"></div>'
      + '<div class="bm-ph-hw-load" id="bmPhLoad">实时负载：—</div>'
      + '</div>';

    /* 总控档位 */
    h += '<div class="bm-ph-card" id="bmPhTierCard">'
      + '<div class="bm-ph-row-title">总控档位 <span class="bm-ph-tip">按硬件给默认；可手动切档，也可在下面逐项微调（改到任一项即变「自定义」）</span></div>'
      + '<div class="bm-ph-tiers" role="group" aria-label="性能总控档位">'
      +   '<button type="button" class="bm-ph-tier" id="bmPhTierAuto" data-bm-ph-tier="auto">自动（推荐）</button>'
      +   '<button type="button" class="bm-ph-tier" id="bmPhTierEco" data-bm-ph-tier="eco">省电低耗</button>'
      +   '<button type="button" class="bm-ph-tier" id="bmPhTierBalanced" data-bm-ph-tier="balanced">均衡流畅</button>'
      +   '<button type="button" class="bm-ph-tier" id="bmPhTierHigh" data-bm-ph-tier="high">高性能全特效</button>'
      + '</div>'
      + '<div class="bm-ph-reason" id="bmPhReason"></div>'
      + '<div class="bm-ph-status" id="bmPhStatus" role="status" aria-live="polite"></div>'
      + '<div class="bm-ph-actions">'
      +   '<button type="button" class="bm-ph-btn" id="bmPhResetTier" title="丢弃手动微调，恢复自动推荐档位">恢复推荐档位</button>'
      +   '<button type="button" class="bm-ph-btn" id="bmPhRefresh" title="重新读取后端当前生效状态（不改设置）">刷新当前状态</button>'
      +   '<span class="bm-ph-custom" id="bmPhCustomTag"></span>'
      + '</div>'
      + '</div>';

    /* G1 特效 / 动画 */
    h += '<div class="bm-ph-group" data-bm-ph-group="fx"><div class="bm-ph-gt">🎨 特效 / 动画 <span class="bm-ph-gtag">前台视觉</span></div><div class="bm-ph-grid">'
      + selRow('bmPhFxMode', 'fxMode', '特效渲染档位', '画布分辨率倍率 / 帧率预算（后端 fx_mode，即时生效）', [['auto', '自动（按硬件）'], ['eco', '省电低耗'], ['balanced', '均衡流畅'], ['high', '高性能全特效']])
      + chkHtml('bmPhUiTrans', 'uiTrans', '界面切换 / 转场动画', '开关与外观设置里的「切换过渡动画」同源')
      + chkHtml('bmPhAnim', 'anim', '装饰动画', '唱片/光环旋转、Logo 流光、脉冲呼吸')
      + chkHtml('bmPhHomeFx', 'homeFx', '首页封面变换 / 环绕频谱特效', '关闭后隐藏首页特效画布')
      + chkHtml('bmPhStageFx', 'stageFx', '全屏舞台特效', '2D/GL/新特效画布；关闭后保留封面/歌词/画面')
      + chkHtml('bmPhLyricAnim', 'lyricAnim', '歌词换句过渡动画', '颜色/字号/透明度渐变；不影响扫色与滚动')
      + selRow('bmPhHdrMode', 'hdrMode', 'Windows HDR 适配', '旧性能卡片迁入，保持原逻辑', [['auto', '自动跟随系统 HDR'], ['off', '关闭 HDR 适配']])
      + rangeHtml('bmPhHdrGain', 'hdrGain', 80, 130, 5, 'HDR 亮度微调', '过曝屏幕可适当调低', false)
      + '</div><div class="bm-ph-st" id="bmPhStFx">—</div></div>';

    /* G2 视频 */
    h += '<div class="bm-ph-group" data-bm-ph-group="video"><div class="bm-ph-gt">🎞 视频 <span class="bm-ph-gtag">背景视频 / 缓存 / 解码</span></div><div class="bm-ph-grid">'
      + chkHtml('bmPhVideoBg', 'videoBg', '首页动态视频背景', '隐藏并暂停 #bgVideo，不改全屏/MV 主画面')
      + chkHtml('bmPhStageVideo', 'stageVideo', '全屏舞台背景视频', '隐藏并暂停 #fxBgVideo 虚化背景层')
      + selRow('bmPhMediaCache', 'mediaCache', '播放自动落盘缓存', '网络/磁盘/后台解码开销', [['0', '关闭自动缓存'], ['1', '只自动缓存音频'], ['2', '音频和 MV 都自动缓存']], true)
      + '</div><div class="bm-ph-st" id="bmPhStVideo">—</div></div>';

    /* G3 后台字幕处理 */
    h += '<div class="bm-ph-group" data-bm-ph-group="sub"><div class="bm-ph-gt">📝 后台字幕处理 <span class="bm-ph-gtag">重负载总控</span></div>'
      + '<div class="bm-ph-grid">'
      + '<label class="bm-ph-item bm-ph-wide" data-bm-ph-row="subAuto"><span class="bm-ph-l"><b>字幕自动生成（后台识别 / 预生成总开关）</b><em>与首页「字幕自动生成」开关同源；关＝省显卡低占用，手动生成字幕仍可用</em></span>'
      + '<span class="bm-ph-subauto"><span class="bm-ph-subpill" id="bmPhSubPill">—</span><input type="checkbox" class="bm-ph-cb" id="bmPhSubAuto" aria-label="字幕自动生成"></span></label>'
      + selRow('bmPhAsrMode', 'asrMode', 'AI 字幕后台档位', '实际决定 ASR 线程数 / 优先级（asr_mode）', [['auto', '智能省电（≤4线程 + 低优先级）'], ['balanced', '均衡（稍快，仍低优先级）'], ['fast', '极速（多线程，高配机建议）']])
      + selRow('bmPhAsrMax', 'asrMaxMin', '单曲识别时长上限', '超长合集自动跳过，防后台吃满 CPU', [['5', '5 分钟'], ['10', '10 分钟'], ['15', '15 分钟'], ['30', '30 分钟'], ['60', '60 分钟']])
      + selRow('bmPhAsrAhead', 'asrAhead', '云字幕 / 歌词队列预取', '切歌前提前备好队列后面几首（刷新页面后前端按新值预取）', [['0', '不预取（关）'], ['1', '提前 1 首'], ['3', '提前 3 首'], ['5', '提前 5 首'], ['8', '提前 8 首'], ['10', '提前 10 首'], ['15', '提前 15 首'], ['20', '提前 20 首'], ['30', '提前 30 首']])
      + '</div><div class="bm-ph-st" id="bmPhStSub">—</div></div>';

    /* G4 读歌词（匹配 / 打轴 / 识曲） */
    h += '<div class="bm-ph-group" data-bm-ph-group="lyric"><div class="bm-ph-gt">🎵 读歌词 <span class="bm-ph-gtag">匹配 · 打轴 · 识曲</span></div><div class="bm-ph-grid">'
      + chkHtml('bmPhAutoAlign', 'autoAlign', '播放时自动读歌词 / 打轴', '后台智能核验本曲歌词、必要时识曲/ASR 重打轴（仅字幕自动生成开时跑重活）', true)
      + selRow('bmPhLyricBudget', 'lyricBudget', '智能字幕性能预算', '识别/对轴的算力力度（smart_lyric budget）', [['eco', '省资源'], ['balanced', '自动均衡'], ['fast', '极速优先']], true)
      + chkHtml('bmPhSidAutoPf', 'sidAutoPf', '队列 BGM 听歌识曲预识别', '写入后刷新页面生效')
      + chkHtml('bmPhSidAutoLyric', 'sidAutoLyric', '识曲后自动补歌词 / 对轴', '写入后刷新页面生效')
      + '</div><div class="bm-ph-st" id="bmPhStLyric">—</div></div>';

    /* G5 画面内容检测 */
    h += '<div class="bm-ph-group" data-bm-ph-group="detect"><div class="bm-ph-gt">🔍 画面内容检测 <span class="bm-ph-gtag">内嵌封面 / 硬字幕避让</span></div><div class="bm-ph-grid">'
      + chkHtml('bmPhDetect', 'detect', '自动检测画面内容（内嵌封面 / 硬字幕）', '抓帧 + 纯 CPU 图像特征（不用 OCR/GPU）；关闭后不再自动检测，手动点封面/避字幕仍可触发', true)
      + '</div><div class="bm-ph-st" id="bmPhStDetect">—</div></div>';

    /* G6 消音（K歌伴奏） */
    h += '<div class="bm-ph-group" data-bm-ph-group="acc"><div class="bm-ph-gt">🎤 消音（K歌伴奏） <span class="bm-ph-gtag">原唱 / 伴奏策略</span></div><div class="bm-ph-grid">'
      + selRow('bmPhAccompany', 'accompany', '默认伴奏方式', '写入后下次播放 / 刷新生效；优先复用本地产物，不重复烧算力', [['auto', '自动（B站原版伴奏优先，失败回退本机消音）'], ['bili', '原版伴奏优先（B站匹配）'], ['ai', 'AI 人声分离优先'], ['local', '本机快速消音（v3）']], true)
      + '</div><div class="bm-ph-st" id="bmPhStAcc">—</div></div>';

    /* G7 歌单封面预取 */
    h += '<div class="bm-ph-group" data-bm-ph-group="pf"><div class="bm-ph-gt">🖼 歌单封面预取 <span class="bm-ph-gtag">滚动更顺滑</span></div><div class="bm-ph-grid">'
      + selRow('bmPhCoverPrefetch', 'coverPrefetch', '歌单封面预取数量上限', '提前在空闲时把列表封面载入浏览器缓存（并发 2、按需扫描，不占常驻 rAF）', [['0', '关闭预取'], ['24', '预取 24 张'], ['60', '预取 60 张（推荐）'], ['120', '预取 120 张']], true)
      + '</div><div class="bm-ph-st" id="bmPhStPf">—</div></div>';

    /* G8 性能保护（既有 perf_guard 整合） */
    h += '<div class="bm-ph-group" data-bm-ph-group="guard"><div class="bm-ph-gt">🛡 性能保护 <span class="bm-ph-gtag">既有 /api/perf/guard 降载</span></div><div class="bm-ph-grid">'
      + chkHtml('bmPhGuardOn', 'guardOn', '启用性能保护', '默认开：锁部分性能给其它程序；关闭即恢复原生帧率与滤镜')
      + rangeHtml('bmPhGuardReserve', 'guardReserve', 0, 50, 10, '为其他程序保留性能', '0~50%，上限 = 100% - 保留', false)
      + chkHtml('bmPhGuardHeavy', 'guardHeavy', '负载高时暂停 / 排队后台 GPU 任务', '字幕/识曲/消音等后台自动任务让路；手动操作不受影响', true)
      + '</div><div class="bm-ph-st" id="bmPhStGuard">—</div></div>';

    /* 旧设置核对 */
    h += '<details class="bm-ph-audit" id="bmPhAuditWrap"><summary>📋 旧性能设置核对（有效已整合 / 无效仅标注；绝不删除用户数据）</summary><div class="bm-ph-audit-list" id="bmPhAudit"></div><div class="bm-ph-audit-foot">说明：这里只做入口整合与状态标注——有效项已并入上方控制；无效项不参与自动档位，原有配置值与 ui_prefs 记录保留不删。</div></details>';

    h += '</div></div>';
    return h;
  }

  function auditHtml(){
    var h = '';
    AUDIT_ROWS.forEach(function(r){
      var tag = r.status === 'ok' ? '✅ 有效 · 已整合' : (r.status === 'bad' ? '⚠️ 无效 · 仅标注' : 'ℹ️ 有效 · 随总开关');
      h += '<div class="bm-ph-audit-row" data-bm-ph-audit="' + (r.status) + '">'
        + '<div class="ar-top"><b>' + esc(r.name) + '</b><span class="ar-tag ' + r.status + '">' + tag + '</span></div>'
        + '<div class="ar-note">来源：' + esc(r.where) + ' · ' + esc(r.note) + '</div>'
        + '</div>';
    });
    return h;
  }

  function ensureSecMounted(){
    var panel = byId('bmW2UnifiedPanel');
    if (!panel) return false;
    var sec = byId('bmPhSec');
    if (!sec){
      sec = document.createElement('div');
      sec.id = 'bmPhSec';
      sec.className = 'bm-w2-sec bm-ph-sec';
      sec.setAttribute('role', 'region');
      sec.setAttribute('aria-label', '性能与硬件综合控制');
      sec.innerHTML = sectionHtml();
      var perfSec = panel.querySelector(':scope > [data-bmw2-sec="perf"]');
      if (perfSec && perfSec.parentNode === panel) panel.insertBefore(sec, perfSec);
      else panel.appendChild(sec);
      bindSecEvents(sec);
      var au = byId('bmPhAudit'); if (au) au.innerHTML = auditHtml();
    }
    return true;
  }
  function bindSecEvents(sec){
    if (!sec || sec.__bmPhBound) return;
    sec.__bmPhBound = true;
    sec.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      var tb = t.closest('[data-bm-ph-tier]');
      if (tb){ e.preventDefault(); applyTier(tb.getAttribute('data-bm-ph-tier')); return; }
      if (t.closest('#bmPhResetTier')){ e.preventDefault(); applyTier('auto'); return; }
      if (t.closest('#bmPhRefresh')){ e.preventDefault(); setMsg('正在重新读取后端当前状态…', true); reloadAll(); return; }
      if (t.closest('#bmPhReprobe')){ e.preventDefault(); reprobeHw(); return; }
    }, false);
    sec.addEventListener('change', function(e){
      var t = e.target;
      if (!t || !t.getAttribute) return;
      if (t.id === 'bmPhSubAuto'){ e.preventDefault(); setSubtitleAuto(!!t.checked); return; }
      var key = t.getAttribute('data-bm-ph-item');
      if (!key) return;
      if (t.type === 'checkbox'){ setItem(key, !!t.checked); return; }
      if (t.tagName === 'SELECT'){ setItem(key, t.value); return; }
      if (t.type === 'range'){
        state.dragging = '';
        state.guardDragging = false;
        setItem(key, Number(t.value));
        return;
      }
    }, false);
    sec.addEventListener('input', function(e){
      var t = e.target;
      if (!t || !t.getAttribute) return;
      var key = t.getAttribute('data-bm-ph-item');
      if (!key) return;
      if (t.type === 'range'){
        state.dragging = key;
        if (key === 'guardReserve') state.guardDragging = true;
        if (key === 'guardReserve'){
          var v = normalizeItem(key, Number(t.value));
          var lab = byId('bmPhGuardReserveVal'); if (lab) lab.textContent = '保留 ' + v + '% · 上限 ' + (100 - v) + '%';
        } else if (key === 'hdrGain'){
          var g = normalizeItem(key, Number(t.value));
          var lab2 = byId('bmPhHdrGainVal'); if (lab2) lab2.textContent = g + '%';
        }
      }
    }, false);
  }

  function summaryCardHtml(){
    return '<div class="bm-ph-sum-top">'
      + '<span class="bm-ph-sum-title">⚡ 性能与硬件（综合）</span>'
      + '<span class="bm-ph-badge ok" id="bmPhSumTier">—</span>'
      + '<span class="bm-ph-badge" id="bmPhSumGuard">—</span>'
      + '</div>'
      + '<div class="bm-ph-sum-txt" id="bmPhSumTxt">正在检测硬件…</div>'
      + '<button type="button" class="bm-ph-btn" id="bmPhOpenPanel">打开「性能与硬件」综合面板</button>';
  }
  function ensureSummaryMounted(){
    var sp = byId('sysSetPop');
    if (!sp) return false;
    if (byId('bmPhSumCard')) return true;
    var card = document.createElement('div');
    card.id = 'bmPhSumCard';
    card.innerHTML = summaryCardHtml();
    var body = sp.querySelector('.set-pop-body');
    if (body && body.firstChild) body.insertBefore(card, body.firstChild);
    else if (body) body.appendChild(card);
    else {
      var anchor = sp.querySelector('.set-pop-sub') || sp.querySelector('.set-pop-title');
      if (anchor && anchor.nextSibling) sp.insertBefore(card, anchor.nextSibling);
      else sp.insertBefore(card, sp.firstChild);
    }
    card.addEventListener('click', function(e){
      var t = e.target;
      if (t && t.closest && t.closest('#bmPhOpenPanel')){ e.preventDefault(); openUnifiedPanel(); }
    }, false);
    return true;
  }
  function openUnifiedPanel(){
    try{
      var sp = byId('sysSetPop');
      if (sp && !sp.classList.contains('hidden')){
        if (typeof window.toggleSettingsPopById === 'function'){ try{ window.toggleSettingsPopById('sysSetPop'); }catch(e){} }
        else sp.classList.add('hidden');
      }
    }catch(e){}
    setTimeout(function(){
      var panel = byId('bmW2UnifiedPanel');
      if (panel && panel.hidden){
        var btn = byId('bmW2UnifiedToggle');
        if (btn) { try{ btn.click(); }catch(e){} } else panel.hidden = false;
      }
      ensureSecMounted();
      var sec = byId('bmPhSec');
      if (sec){
        try{ if (sec.scrollIntoView) sec.scrollIntoView({ block: 'start' }); }catch(e2){}
        sec.classList.add('bm-ph-hl');
        setTimeout(function(){ try{ sec.classList.remove('bm-ph-hl'); }catch(e3){} }, 1500);
      }
      syncUi();
    }, 70);
  }

  /* ---------------- UI 同步 ---------------- */
  function setText(el, txt){
    if (el && el.textContent !== txt) el.textContent = txt;
  }
  function setClass(el, cls){ if (el && el.className !== cls) el.className = cls; }
  function effectiveTierName(){
    if (!state.eff) return '—';
    var t = state.eff.fx_tier || 'balanced';
    return PRESET_TIER_LABEL[t] || t;
  }
  function guardSnapshot(){
    var live = null;
    try{ live = (typeof window.__bmPerfGuardUi === 'object' && window.__bmPerfGuardUi) ? window.__bmPerfGuardUi : null; }catch(e){ live = null; }
    var g = state.guard || {};
    var en = (typeof g.enabled === 'boolean') ? g.enabled : true;
    var reserve = (g.reserve_pct != null) ? Number(g.reserve_pct) : 30;
    var maxp = (g.max_pct != null) ? Number(g.max_pct) : (100 - reserve);
    var label = live && live.label ? live.label : (state.support.guard ? (en ? (g.hot ? '已节流' : (g.state === 'warn' ? '负载偏高' : '正常')) : '已停用') : '未启用');
    var cls = live && live.cls ? live.cls : (!state.support.guard || !en ? 'is-off' : (g.hot ? 'is-hot' : (g.state === 'warn' ? 'is-warn' : 'is-ok')));
    var metrics = live && live.metrics ? live.metrics : ('GPU ' + (g.gpu_available ? fmtPct(g.gpu_pct) : '不可用') + ' · CPU ' + fmtPct(g.cpu_pct) + ' · 内存 ' + fmtPct(g.mem_pct));
    return { enabled: en, reserve: reserve, max: maxp, label: label, cls: cls, metrics: metrics, heavy: (state.guard && typeof state.guard.heavy_task_pause === 'boolean') ? state.guard.heavy_task_pause : true };
  }
  function fmtPct(v){ if (typeof v !== 'number' || !isFinite(v)) return '--%'; return (Math.round(v * 10) / 10) + '%'; }

  function fxStatusText(){
    if (!state.eff) return '特效档：后端未提供 /api/perf_cfg（旧版后端），仅前端降载开关可用';
    var scale = (typeof window.__PERF_DPR_SCALE__ === 'number' && window.__PERF_DPR_SCALE__ > 0) ? window.__PERF_DPR_SCALE__ : (state.eff.fx_tier === 'eco' ? 0.7 : (state.eff.fx_tier === 'balanced' ? 0.88 : 1));
    var fps = Number(window.__PERF_FPS__) || '';
    var g = null; try{ g = (typeof window.__bmPerfGuardGetState === 'function') ? window.__bmPerfGuardGetState() : null; }catch(e){ g = null; }
    var cap = (g && g.supported && g.enabled) ? ('性能保护限帧 ' + g.fpsCap + 'fps' + (g.hot ? '（已节流）' : '')) : '性能保护未限帧';
    return '当前生效：特效档 ' + effectiveTierName() + ' · 画面分辨率 ×' + scale + ' · 特效帧率预算 ' + (fps || '—') + 'fps · ' + cap;
  }
  function videoStatusText(){
    var hw = state.hw || {};
    var hwOk = (hw.hw_decode_ok && hw.hw_decode_ok.length) ? hw.hw_decode_ok.join(' / ') : '无（将回退软件解码）';
    var dec = state.eff ? (state.eff.decode_effective === 'hardware' ? ('后端实测硬解优先（' + state.eff.decode_backend + '）') : '后端软件解码') : '—';
    return '硬解码实测可用：' + hwOk + ' · ' + dec + '（浏览器画面由系统 Edge/ANGLE 自动调度；旧设置「解码方式」无效已标注）';
  }
  function subStatusText(){
    var eff = state.eff || {};
    var th = eff.asr_threads != null ? eff.asr_threads : '—';
    var lp = eff.asr_low_priority ? '低优先级' : '普通优先级';
    var lim = eff.asr_max_minutes != null ? eff.asr_max_minutes : (state.cfg && state.cfg.asr_max_minutes != null ? state.cfg.asr_max_minutes : '—');
    var mode = state.subAuto ? '开' : '关';
    var ap = state.lyricCfg ? (state.lyricCfg.auto_pregen ? '开' : '关') : '—';
    return '当前生效：字幕自动生成 ' + mode + ' · 后台 ' + th + ' 线程（' + lp + '）· 单曲上限 ' + lim + ' 分钟 · 闲时自动预生成 ' + ap + '（跟随总开关，只读）';
  }
  function lyricStatusText(){
    var st = state.lyricStats || {};
    var b = state.lyricCfg ? (state.lyricCfg.budget || 'balanced') : '—';
    var al = state.lyricCfg ? (state.lyricCfg.auto_align_on_play !== false ? '开' : '关') : '—';
    var cnt = (st.cache_count != null) ? st.cache_count : '—';
    var mb = (st.cache_mb != null) ? st.cache_mb : '—';
    var active = st.active_task ? (' · 正在处理：' + String(st.active_task).slice(0, 24)) : '';
    return '歌词/字幕缓存：' + cnt + ' 个（' + mb + ' MB）· 性能预算 ' + b + ' · 播放自动读歌词/打轴 ' + al + active + '（缓存在歌词工具内也可管理）';
  }
  function detectStatusText(){
    var w4 = null; try{ w4 = window.__bmW4CoverHide; }catch(e){ w4 = null; }
    if (w4 && typeof w4.state === 'function'){
      var s = {};
      try{ s = w4.state() || {}; }catch(e){ s = {}; }
      var cacheN = (s.cacheKeys && s.cacheKeys.length) ? s.cacheKeys.length : 0;
      return '检测器：' + (s.enabled ? '已启用' : '已停用') + ' · 本页已请求 ' + (s.reqCount || 0) + ' 次 · 本地缓存 ' + cacheN + ' 条 · 纯 CPU 图像特征（不用 OCR / GPU）';
    }
    return '检测器未加载（W4 片段缺失）：开关仅写入偏好（不报错、不影响播放）';
  }
  function accStatusText(){
    var m = { auto: '自动（B站原版伴奏优先，失败回退本机消音）', bili: '原版伴奏优先（B站匹配）', ai: 'AI 人声分离优先', local: '本机快速消音（v3）' };
    var cur = m[state.items.accompany] || state.items.accompany;
    var ai = state._aiSepText ? (' · ' + state._aiSepText) : '';
    return '当前伴奏策略：' + cur + ai + '（写本地偏好，下次播放/刷新生效）';
  }
  function pfStatusText(){
    var s = coverPfState();
    if (!s.enabled) return '封面预取：已关闭（不预取，省内存与解码；歌单列表仍按需懒加载）';
    return '封面预取：已预取 ' + s.done + ' 张 / 上限 ' + s.budget + ' 张' + (s.failed ? (' · 失败 ' + s.failed) : '') + (s.queued ? (' · 队列 ' + s.queued) : '') + (s.running ? ' · 进行中' : '');
  }
  function guardStatusText(){
    var g = guardSnapshot();
    var stateTxt = !state.support.guard ? '后端未提供 /api/perf/guard（旧版后端，已静默降级）' : g.label;
    return '状态：' + stateTxt + ' · ' + g.metrics + ' · 保留 ' + g.reserve + '% / 上限 ' + g.max + '% · 高负载暂停后台任务：' + (g.heavy ? '开' : '关');
  }
  function updateLiveTexts(){
    updatePfStatus();
    updateLightStatuses();
  }
  function updatePfStatus(){
    var el = byId('bmPhStPf');
    if (el) setText(el, pfStatusText());
  }
  function updateLightStatuses(){
    if (state.phase !== 'ready' && state.phase !== 'loading') return;
    setText(byId('bmPhLoad'), (function(){
      var g = guardSnapshot();
      return '实时负载：' + g.metrics + ' · 性能保护：' + g.label;
    })());
    setText(byId('bmPhStFx'), fxStatusText());
    setText(byId('bmPhStSub'), subStatusText());
    setText(byId('bmPhStDetect'), detectStatusText());
    setText(byId('bmPhStGuard'), guardStatusText());
  }

  function syncStatusLine(){
    var el = byId('bmPhStatus');
    if (!el) return;
    setText(el, state.lastMsg || (state.phase === 'loading' ? '正在读取后端性能配置…' : ''));
    var cls = 'bm-ph-status' + (state.lastMsg && !state.lastMsgOk ? ' err' : '');
    setClass(el, cls);
  }

  function updateSummaryCard(){
    var hw = state.hw || {};
    var presetTier = presetTierNow();
    var g = guardSnapshot();
    var sumTxt = byId('bmPhSumTxt');
    if (sumTxt){
      if (state.hw){
        sumTxt.innerHTML = (HW_TYPE_LABEL[state.hwType] || state.hwType) + ' · ' + (Number(hw.cpu_cores) || 0) + ' 核 ' + (Number(hw.cpu_threads) || 0) + ' 线程 · ' + (Number(hw.ram_gb) || 0) + 'GB'
          + ' → 推荐 <b>' + (PRESET_TIER_LABEL[state.hwTier] || '—') + '</b>；当前：<b>' + esc(tierLabel(state.tier, presetTier)) + '</b>。'
          + '特效/视频/后台字幕/读歌词/画面检测/消音/封面预取/性能保护已统一收纳，点下方按钮打开。';
      } else {
        sumTxt.textContent = '硬件信息暂不可用；可打开综合面板手动切档并逐项微调。';
      }
    }
    var stT = byId('bmPhSumTier');
    if (stT) setText(stT, '当前档位：' + tierLabel(state.tier, presetTier));
    var stG = byId('bmPhSumGuard');
    if (stG){
      setText(stG, '性能保护：' + g.label);
      setClass(stG, 'bm-ph-badge ' + (state.support.guard ? (!g.enabled ? 'off' : (g.label === '已节流' ? 'hot' : (g.label === '负载偏高' ? 'warn' : 'ok'))) : 'off'));
    }
  }
  function syncUi(){
    ensureSecMounted();
    ensureSummaryMounted();
    syncStatusLine();
    if (!byId('bmPhSec') || !byId('bmPhHwText')){
      updateSummaryCard();
      return;
    }
    /* 硬件卡 */
    var hw = state.hw || {};
    var typeLbl = HW_TYPE_LABEL[state.hwType] || state.hwType;
    setText(byId('bmPhHwType'), state.hw ? ('硬件：' + typeLbl) : '硬件检测不可用（旧版后端）');
    setText(byId('bmPhRec'), '推荐档位：' + (PRESET_TIER_LABEL[state.hwTier] || '—'));
    var g = guardSnapshot();
    var gb = byId('bmPhGuardBadge');
    if (gb){
      setClass(gb, 'bm-ph-badge ' + (state.support.guard ? (!g.enabled ? 'off' : (g.label === '已节流' ? 'hot' : (g.label === '负载偏高' ? 'warn' : 'ok'))) : 'off'));
      setText(gb, '性能保护：' + g.label);
    }
    if (state.hw){
      var cores = Number(hw.cpu_cores) || 0, th = Number(hw.cpu_threads) || 0, ram = Number(hw.ram_gb) || 0;
      var gpus = (hw.gpus || []).map(function(x){
        var kl = { dgpu_nvidia: 'NVIDIA独显', dgpu_amd: 'AMD独显', igpu_amd: 'AMD核显', igpu_intel: 'Intel核显', virtual: '虚拟显示', other: '显卡' }[x.kind] || '显卡';
        return esc(x.name || '') + '（' + kl + '）';
      }).join('、') || '未识别到显卡';
      byId('bmPhHwText').innerHTML = 'CPU：<b>' + esc(hw.cpu_name || '未知处理器') + '</b>（' + cores + ' 核 ' + th + ' 线程）· 内存约 <b>' + ram + ' GB</b><br>显卡：' + gpus
        + '<br>实测硬解码通道：<b>' + esc((hw.hw_decode_ok || []).join(' / ') || '无') + '</b> · 当前生效：<b>' + effectiveTierName() + '</b>'
        + ' · AI 字幕后台：<b>' + ((state.eff && state.eff.asr_threads != null) ? state.eff.asr_threads : '—') + ' 线程</b>';
    } else {
      setText(byId('bmPhHwText'), '未取到硬件信息（/api/perf_cfg 或 /api/hw_info 不可用）；可用下方档位手动控制，前端降载项仍生效。');
    }
    setText(byId('bmPhHwSub'), state._aiSepText || '');
    setText(byId('bmPhLoad'), '实时负载：' + g.metrics + ' · 性能保护：' + g.label);

    /* 档位按钮 */
    var tierBtns = document.querySelectorAll('#bmPhSec [data-bm-ph-tier]');
    for (var i = 0; i < tierBtns.length; i++){
      var b = tierBtns[i];
      var on = b.getAttribute('data-bm-ph-tier') === state.tier;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      if (b.getAttribute('aria-pressed') !== (on ? 'true' : 'false')) b.setAttribute('aria-pressed', on ? 'true' : 'false');
    }
    setText(byId('bmPhTierAuto'), '自动（推荐：' + (PRESET_TIER_LABEL[state.hwTier] || '—') + '）');
    var presetTier = presetTierNow();
    setText(byId('bmPhReason'), state.hwReason || '');
    var ct = Object.keys(state.custom);
    setText(byId('bmPhCustomTag'), state.tier === 'custom' ? ('自定义：' + ct.length + ' 项（基于 ' + (PRESET_TIER_LABEL[presetTier] || presetTier) + '）') : '');
    if (state.phase === 'ready'){
      if (state.lastMsg) syncStatusLine();
    } else if (state.phase === 'loading'){
      setText(byId('bmPhStatus'), '正在读取后端性能配置…');
    }

    /* 控件值回填 */
    var ctrls = document.querySelectorAll('#bmPhSec [data-bm-ph-item]');
    for (var j = 0; j < ctrls.length; j++){
      var el = ctrls[j];
      var key = el.getAttribute('data-bm-ph-item');
      if (!(key in state.items)) continue;
      var v = state.items[key];
      if (el.type === 'checkbox'){
        if (el.checked !== !!v) el.checked = !!v;
      } else if (el.tagName === 'SELECT'){
        if (String(el.value) !== String(v)) el.value = String(v);
      } else if (el.type === 'range'){
        if (state.dragging !== key && String(el.value) !== String(v)) el.value = String(v);
      }
      var dis = false;
      var supKey = backendSupportOf(key);
      if (BACKEND_KEYS.indexOf(key) >= 0 && !state.support[supKey]) dis = true;
      if (el.disabled !== dis) el.disabled = dis;
    }
    /* 字幕开关（镜像页面） */
    syncSubtitleFromDom();
    var subCb = byId('bmPhSubAuto');
    if (subCb && subCb.checked !== !!state.subAuto) subCb.checked = !!state.subAuto;
    var pill = byId('bmPhSubPill');
    if (pill){
      var ptxt = '字幕自动生成：' + (state.subAuto ? '开' : '关');
      setText(pill, ptxt);
      setClass(pill, 'bm-ph-subpill' + (state.subAuto ? ' on' : ''));
    }
    /* 值标签 */
    var rv = normalizeItem('guardReserve', state.items.guardReserve);
    setText(byId('bmPhGuardReserveVal'), '保留 ' + rv + '% · 上限 ' + (100 - rv) + '%');
    setText(byId('bmPhHdrGainVal'), normalizeItem('hdrGain', state.items.hdrGain) + '%');
    /* 各组状态 */
    updateLightStatuses();
    setText(byId('bmPhStVideo'), videoStatusText());
    setText(byId('bmPhStLyric'), lyricStatusText());
    setText(byId('bmPhStAcc'), accStatusText());
    setText(byId('bmPhStPf'), pfStatusText());
    /* 摘要卡片 */
    updateSummaryCard();
    /* 暴露只读 UI 快照（测试 / 其它片段） */
    window.__bmPerfHwUi = {
      phase: state.phase, tier: state.tier, baseTier: state.baseTier, hwType: state.hwType, hwTier: state.hwTier,
      custom: Object.keys(state.custom), subAuto: !!state.subAuto, msg: state.lastMsg, msgOk: state.lastMsgOk,
      items: clone(state.items)
    };
  }

  /* ========================================================================
   * 精选生成：幂等补充 / 协调（W9-B mod_kw_redo 存在时复用不重复；缺失时兜底）
   * ======================================================================== */
  function selGuideSeen(){
    var raw = lsRaw(LS_KW_GUIDE, null);
    if (raw == null) return false;
    if (raw === '"1"' || raw === '1' || raw === 'true') return true;
    try{ var v = JSON.parse(raw); return v === '1' || v === 1 || v === true; }catch(e){ return false; }
  }
  function selMarkSeen(){
    /* 与 W9-B 的 lsSet(LS_GUIDE_SEEN, '1') 完全同格式（JSON 字符串 "1"） */
    try{ localStorage.setItem(LS_KW_GUIDE, JSON.stringify('1')); }catch(e){}
    touchPrefs();
  }
  function selBuildHidden(){
    var raw = lsRaw(LS_KW_HIDDEN, null);
    if (raw == null) return false;
    if (raw === '"1"' || raw === '1' || raw === 'true') return true;
    try{ var v = JSON.parse(raw); return v === '1' || v === true; }catch(e){ return false; }
  }
  function selSetHidden(h){
    state.sel.buildHidden = !!h;
    try{ localStorage.setItem(LS_KW_HIDDEN, JSON.stringify(h ? '1' : '0')); }catch(e){}
    touchPrefs();
    applyFallbackHidden();
  }
  function applyFallbackHidden(){
    var b = document.body; if (!b) return;
    var on = state.sel.mode === 'fallback' && !!state.sel.buildHidden;
    if (b.classList.contains('bm-ph-build-hidden') !== on) b.classList.toggle('bm-ph-build-hidden', on);
    var hb = byId('phBuildHideBtn');
    if (hb){
      var txt = state.sel.buildHidden ? '＋ 精选' : '✕ 隐去';
      setText(hb, txt);
      var tip = state.sel.buildHidden ? '恢复显示「一键精选生成」按钮（默认隐藏在这里，不占地方）' : '隐去「一键精选生成」按钮（以后可在同一位置点「＋ 精选」恢复显示）';
      if (hb.title !== tip) hb.title = tip;
      hb.setAttribute('aria-pressed', state.sel.buildHidden ? 'true' : 'false');
    }
  }
  function w9bPresent(){
    try{
      if (window.__bmKwRedo) return true;
      if (byId('kwBuildHideBtn') || byId('kwRedoGuide')) return true;
    }catch(e){}
    return false;
  }
  function teardownFallback(){
    try{
      ['phBuildHideBtn', 'phSelAddBtn', 'phSelPop', 'phBuildGuide'].forEach(function(id){
        var el = byId(id); if (el && el.parentNode) el.parentNode.removeChild(el);
      });
      var dock = byId('bmW2BuildDock');
      if (dock) dock.classList.remove('bm-ph-dock');
      if (document.body) document.body.classList.remove('bm-ph-build-hidden');
    }catch(e){}
    state.sel.popOpen = false; state.sel.guideVisible = false; state.sel.buildHidden = false;
  }
  function selHelpText(){
    return '❓ 怎么用';
  }
  function ensureSelHelp(){
    if (state.sel.mode !== 'w9b-present') return;
    if (state.sel.helpAdded && byId('phSelHelpBtn')) return;
    var card = byId('kwxExtCard');
    if (!card) return;
    if (byId('phSelHelpBtn')){ state.sel.helpAdded = true; return; }
    var title = card.querySelector('.kwx-title');
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'phSelHelpBtn';
    btn.className = 'phsel-help';
    btn.textContent = selHelpText();
    btn.title = '查看首次使用引导（复用 W9-B 的引导弹层，不重复弹一次）';
    btn.addEventListener('click', function(e){
      e.preventDefault(); e.stopPropagation();
      try{ if (window.__bmKwRedo && typeof window.__bmKwRedo.showGuide === 'function') window.__bmKwRedo.showGuide(); }catch(err){}
    });
    if (title) title.appendChild(btn); else card.appendChild(btn);
    state.sel.helpAdded = true;
  }
  function ensureFallbackDock(){
    var dock = byId('bmW2BuildDock');
    if (!dock) return;
    if (!dock.classList.contains('bm-ph-dock')) dock.classList.add('bm-ph-dock');
    if (!byId('phBuildHideBtn')){
      var hb = document.createElement('button');
      hb.type = 'button'; hb.id = 'phBuildHideBtn'; hb.className = 'phsel-btn';
      hb.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); selSetHidden(!state.sel.buildHidden); });
      dock.appendChild(hb);
    }
    if (!byId('phSelAddBtn')){
      var ab = document.createElement('button');
      ab.type = 'button'; ab.id = 'phSelAddBtn'; ab.className = 'phsel-btn';
      ab.textContent = '＋ 自动新增';
      ab.title = '按你的喜好新增 N 首（只追加不覆盖；屏保加歌自动把有歌词/内嵌字幕的同步进 K歌歌单）';
      ab.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); toggleSelPop(); });
      dock.insertBefore(ab, byId('phBuildHideBtn') || null);
    }
    applyFallbackHidden();
  }
  function ensureSelPop(){
    if (byId('phSelPop')) return byId('phSelPop');
    var pop = document.createElement('div');
    pop.id = 'phSelPop';
    pop.setAttribute('role', 'dialog');
    pop.setAttribute('aria-label', '自动新增精选歌曲');
    pop.innerHTML = '<div class="phsel-pop-t">＋ 自动新增（只追加，不覆盖现有歌单）</div>'
      + '<label>目标歌单 <select id="phSelKind"><option value="wallpaper">屏保歌单</option><option value="karaoke">K歌歌单</option></select></label>'
      + '<label>新增数量 <input type="number" id="phSelCount" min="1" max="60" step="1" value="8"> 首</label>'
      + '<label style="justify-content:flex-start;gap:6px"><input type="checkbox" id="phSelNet"> 允许从全网按听歌习惯筛（较慢）</label>'
      + '<div class="phsel-pop-acts"><button type="button" class="primary" id="phSelGo">开始自动新增</button><button type="button" id="phSelClose">取消</button></div>'
      + '<div class="phsel-msg" id="phSelMsg" role="status" aria-live="polite"></div>';
    document.body.appendChild(pop);
    pop.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#phSelClose')){ e.preventDefault(); closeSelPop(); return; }
      if (t.closest('#phSelGo')){ e.preventDefault(); doFallbackAutoAdd(); return; }
    });
    pop.addEventListener('change', function(e){
      var t = e.target;
      if (t && t.id === 'phSelKind'){
        var cnt = byId('phSelCount');
        if (cnt) cnt.value = (t.value === 'karaoke') ? '6' : '8';
      }
    });
    return pop;
  }
  function positionSelPop(){
    var pop = byId('phSelPop'), dock = byId('bmW2BuildDock');
    if (!pop || !dock) return;
    try{
      var r = dock.getBoundingClientRect();
      var w = 292;
      var left = Math.max(8, Math.min((window.innerWidth || 1200) - w - 8, r.left));
      var top = r.bottom + 6;
      if (top + 190 > (window.innerHeight || 800)) top = Math.max(8, r.top - 196);
      pop.style.left = Math.round(left) + 'px';
      pop.style.top = Math.round(top) + 'px';
    }catch(e){}
  }
  function openSelPop(){
    if (state.sel.mode !== 'fallback') return;
    var pop = ensureSelPop();
    pop.classList.add('on');
    state.sel.popOpen = true;
    positionSelPop();
  }
  function closeSelPop(){
    var pop = byId('phSelPop');
    if (pop) pop.classList.remove('on');
    state.sel.popOpen = false;
  }
  function toggleSelPop(){ if (state.sel.popOpen) closeSelPop(); else openSelPop(); }
  function doFallbackAutoAdd(){
    if (state.sel.busy) return;
    var kindEl = byId('phSelKind'), cntEl = byId('phSelCount'), netEl = byId('phSelNet'), msgEl = byId('phSelMsg'), goEl = byId('phSelGo');
    var kind = (kindEl && kindEl.value === 'karaoke') ? 'karaoke' : 'wallpaper';
    var n = Math.max(1, Math.min(60, parseInt((cntEl && cntEl.value) || '8', 10) || 8));
    var net = !!(netEl && netEl.checked);
    var label = kind === 'karaoke' ? 'K歌歌单' : '屏保歌单';
    state.sel.busy = true;
    if (goEl) goEl.disabled = true;
    function show(msg, ok){ if (msgEl){ msgEl.textContent = msg; msgEl.className = 'phsel-msg' + (ok === false ? ' err' : ''); } state.sel.msg = msg; }
    show('正在按喜好筛选并追加到「' + label + '」（只新增，不覆盖现有歌单）' + (net ? '，含全网筛选会稍慢…' : '…'), true);
    apiPost('/api/playmodes/edit', { kind: kind, action: 'auto_add', count: n, network: net }).then(function(r){
      state.sel.busy = false;
      if (goEl) goEl.disabled = false;
      if (r && r.ok){
        var added = Number(r.added || 0) || 0;
        var msg = String(r.msg || '');
        if (!msg) msg = added ? ('已新增 ' + added + ' 首到「' + label + '」（现有歌单全部保留）') : '没有筛到新的合适歌曲（现有歌单保持不变）';
        if (r.mirrored_kara) msg += '；已同步 ' + Number(r.mirrored_kara) + ' 首带歌词/内嵌字幕的进 K歌歌单';
        show(msg + ' · 已永久保存到本地', true);
      } else {
        show('自动新增失败：' + errText(r) + '（若后台尚未更新/重启，重启应用后生效）', false);
      }
    });
  }
  function ensureFallbackGuide(){
    if (state.sel.mode !== 'fallback') return;
    if (state.sel.forceGuide){ state.sel.forceGuide = false; }
    else if (selGuideSeen()){ hideSelGuide(); return; }
    if (byId('phBuildGuide')){ state.sel.guideVisible = true; return; }
    var g = document.createElement('div');
    g.id = 'phBuildGuide';
    g.className = 'on';
    g.setAttribute('role', 'dialog');
    g.setAttribute('aria-label', '首次使用引导：一键精选与自动新增');
    g.innerHTML = '<div class="phsel-gcard">'
      + '<button type="button" class="phsel-gx" id="phgX" title="关闭">×</button>'
      + '<div class="phsel-gtitle">🎬 首次使用：一键精选「屏保歌单」与「K歌歌单」</div>'
      + '<div class="phsel-gbody">'
      +   '<p>「一键精选生成」已收起到<b>屏保歌单 / K歌歌单入口旁</b>的小按钮，随时可<b>隐去</b>；新用户推荐点一次，以后歌不够点<b>「＋ 自动新增 N 首」</b>按喜好继续加。</p>'
      +   '<p>点「去挑选」打开歌单管理：从<b>收藏夹 / 播放列表 / 稍后再看</b>里按听歌习惯筛一批适合屏保与 K 歌的歌；<b>屏保歌单新增会自动把有歌词 / 内嵌字幕的同步进 K歌歌单</b>（K歌歌单 ⊂ 屏保歌单）。需要时可指定数量，从<b>全网按听歌习惯</b>生成。</p>'
      + '</div>'
      + '<div class="phsel-gacts">'
      +   '<button type="button" class="primary" id="phgGo">去挑选（打开歌单管理）</button>'
      +   '<button type="button" id="phgLater">以后再说</button>'
      + '</div>'
      + '<div class="phsel-gtip">仅首次使用提示一次（localStorage 标记），之后不再弹出</div>'
      + '</div>';
    document.body.appendChild(g);
    state.sel.guideVisible = true;
    g.addEventListener('click', function(e){
      var t = e.target;
      if (t === g){ selMarkSeen(); hideSelGuide(); return; }
      if (!t || !t.closest) return;
      if (t.closest('#phgX') || t.closest('#phgLater')){ selMarkSeen(); hideSelGuide(); return; }
      if (t.closest('#phgGo')){
        selMarkSeen(); hideSelGuide();
        var b = byId('pmBtnMgrWall') || byId('pmBtnMgrKara');
        if (b){ try{ b.click(); }catch(e2){} }
        else toast('歌单管理入口尚未就绪，可从左侧「屏保加歌/管理」进入', 2600);
        return;
      }
    }, false);
  }
  function hideSelGuide(){
    var g = byId('phBuildGuide');
    if (g && g.parentNode) g.parentNode.removeChild(g);
    state.sel.guideVisible = false;
  }
  function showSelGuideManual(){
    if (state.sel.mode === 'w9b-present'){ try{ if (window.__bmKwRedo && window.__bmKwRedo.showGuide) window.__bmKwRedo.showGuide(); }catch(e){} return; }
    if (state.sel.mode !== 'fallback'){ determineSelMode(); }
    if (state.sel.mode !== 'fallback') return;
    hideSelGuide();
    state.sel.forceGuide = true;
    ensureFallbackGuide();
  }
  function determineSelMode(){
    if (w9bPresent()){
      if (state.sel.mode !== 'w9b-present'){ teardownFallback(); state.sel.mode = 'w9b-present'; }
      return;
    }
    if (state.sel.mode === 'pending' || state.sel.mode === 'w9b-present'){
      if (state.sel.mode === 'w9b-present') teardownFallback();
      state.sel.mode = 'fallback';
    }
  }
  function ensureSelCompat(){
    if (state.sel.mode === 'pending') determineSelMode();
    else if (state.sel.mode === 'fallback' && w9bPresent()) determineSelMode();
    if (state.sel.mode === 'w9b-present'){ ensureSelHelp(); return; }
    if (state.sel.mode !== 'fallback') return;
    if (!byId('pmBar') || !byId('bmW2BuildDock')) return;
    if (!state.sel.buildHidden) state.sel.buildHidden = selBuildHidden();
    ensureFallbackDock();
    ensureFallbackGuide();
  }

  /* ---------------- 轻量巡检 ---------------- */
  function tick(){
    try{
      ensureSecMounted();
      ensureSummaryMounted();
      ensureSelCompat();
      syncSubtitleFromDom();
      enforceVideoPause();
      if (coverPf.enabled && !document.hidden && (nowMs() - state.lastPfScan) > 2400) scheduleCoverScan(0);
      updateLightStatuses();
      /* 字幕自动生成开关状态变化时刷新镜像 */
      var subCb = byId('bmPhSubAuto');
      if (subCb && subCb.checked !== !!state.subAuto) subCb.checked = !!state.subAuto;
      var pill = byId('bmPhSubPill');
      if (pill){
        var ptxt = '字幕自动生成：' + (state.subAuto ? '开' : '关');
        setText(pill, ptxt);
        setClass(pill, 'bm-ph-subpill' + (state.subAuto ? ' on' : ''));
      }
    }catch(e){}
  }
  function bindGlobal(){
    if (window.__bmPhGlobalBound) return;
    window.__bmPhGlobalBound = true;
    document.addEventListener('scroll', function(){
      if (coverPf.enabled && !document.hidden) scheduleCoverScan(420);
      if (state.sel.popOpen) positionSelPop();
    }, true);
    window.addEventListener('resize', function(){ if (state.sel.popOpen) positionSelPop(); });
    document.addEventListener('click', function(e){
      if (!state.sel.popOpen) return;
      var t = e.target;
      if (t && t.closest && (t.closest('#phSelPop') || t.closest('#phSelAddBtn'))) return;
      closeSelPop();
    }, false);
    document.addEventListener('keydown', function(e){
      if (e && e.key === 'Escape' && state.sel.popOpen) closeSelPop();
    }, false);
  }

  function init(){
    bindGlobal();
    loadAll();
    if (!state.tickTimer) state.tickTimer = setInterval(tick, TICK_MS);
    setTimeout(tick, 200);
    setTimeout(tick, 900);
    setTimeout(tick, 1800);
    setTimeout(tick, 3200);
  }

  /* ---------------- 对外 API（调试 / 测试 / 其它片段衔接） ---------------- */
  window.__bmPerfHw = {
    version: 'w9h-1',
    reload: reloadAll,
    refresh: function(){ return reloadAll(); },
    reprobe: reprobeHw,
    applyTier: function(tier){ applyTier(tier); return window.__bmPerfHw.state(); },
    setItem: function(key, val){ setItem(key, val); return window.__bmPerfHw.state(); },
    setSubtitleAuto: setSubtitleAuto,
    openPanel: openUnifiedPanel,
    closePanel: function(){ var p = byId('bmW2UnifiedPanel'); if (p && !p.hidden){ var b = byId('bmW2UnifiedPanelClose') || byId('bmW2PanelClose'); if (b) b.click(); } },
    audit: function(){ return clone(AUDIT_ROWS); },
    state: function(){
      return {
        phase: state.phase, inited: state.inited, firstRun: state.firstRun, saved: state.saved, hwChanged: state.hwChanged,
        tier: state.tier, baseTier: state.baseTier, hwType: state.hwType, hwTier: state.hwTier,
        tierLabel: tierLabel(state.tier, presetTierNow()), hwReason: state.hwReason,
        items: clone(state.items), custom: Object.keys(state.custom),
        subAuto: !!state.subAuto,
        support: clone(state.support),
        guard: state.guard ? { enabled: state.guard.enabled, reserve_pct: state.guard.reserve_pct, max_pct: state.guard.max_pct, heavy_task_pause: state.guard.heavy_task_pause, hot: state.guard.hot } : null,
        cfg: state.cfg ? { fx_mode: state.cfg.fx_mode, asr_mode: state.cfg.asr_mode, asr_max_minutes: state.cfg.asr_max_minutes } : null,
        eff: state.eff ? { fx_tier: state.eff.fx_tier, asr_threads: state.eff.asr_threads, asr_low_priority: state.eff.asr_low_priority, asr_max_minutes: state.eff.asr_max_minutes, decode_effective: state.eff.decode_effective, decode_backend: state.eff.decode_backend } : null,
        lyricCfg: state.lyricCfg ? clone(state.lyricCfg) : null,
        cacheCfg: state.cacheCfg ? clone(state.cacheCfg) : null,
        coverPrefetch: coverPfState(),
        lastMsg: state.lastMsg, lastMsgOk: state.lastMsgOk,
        perf: { scale: window.__PERF_DPR_SCALE__, fps: window.__PERF_FPS__ },
        bodyClasses: (function(){
          var out = [], b = document.body;
          if (b) ['bm-ph-anim-off', 'bm-ph-homefx-off', 'bm-ph-stagefx-off', 'bm-ph-lyricanim-off', 'bm-ph-novideobg', 'bm-ph-nostagevideo', 'bm-ph-build-hidden'].forEach(function(c){ if (b.classList.contains(c)) out.push(c); });
          return out;
        })(),
        dom: {
          sec: !!byId('bmPhSec'), sumCard: !!byId('bmPhSumCard'), panel: !!byId('bmW2UnifiedPanel'), sysSetPop: !!byId('sysSetPop'),
          oldPerfSecHidden: (function(){ var p = byId('bmW2UnifiedPanel'); if (!p) return null; var el = p.querySelector(':scope > [data-bmw2-sec="perf"]'); return el ? getComputedStyle(el).display === 'none' : null; })(),
          oldGuardSecHidden: (function(){ var el = byId('bmW2PerfGuardSec'); return el ? getComputedStyle(el).display === 'none' : null; })(),
          oldPgCardHidden: (function(){ var el = byId('bmPgCardS'); return el ? getComputedStyle(el).display === 'none' : null; })(),
          oldPerfHwHidden: (function(){ var el = byId('perfHwCard'); return el ? (el.getClientRects().length === 0) : null; })(),
          sumCardVisible: (function(){ var el = byId('bmPhSumCard'); return el ? (el.getClientRects().length > 0) : null; })()
        },
        sel: {
          mode: state.sel.mode, guideVisible: !!byId('phBuildGuide'), guideSeen: selGuideSeen(),
          buildHidden: !!state.sel.buildHidden, popOpen: !!state.sel.popOpen, msg: state.sel.msg, busy: !!state.sel.busy,
          hideBtn: !!byId('phBuildHideBtn'), addBtn: !!byId('phSelAddBtn'), helpBtn: !!byId('phSelHelpBtn'),
          w9b: { present: w9bPresent(), api: !!window.__bmKwRedo, hideBtn: !!byId('kwBuildHideBtn'), guide: !!byId('kwRedoGuide'), extCard: !!byId('kwxExtCard') }
        }
      };
    },
    /* 精选引导/自动新增（兜底或协调） */
    reloadSel: function(){ ensureSelCompat(); return window.__bmPerfHw.state().sel; },
    showSelGuide: showSelGuideManual,
    hideSelGuide: hideSelGuide,
    selMarkSeen: selMarkSeen,
    selSetHidden: selSetHidden,
    openSelPop: openSelPop,
    closeSelPop: closeSelPop,
    autoAdd: doFallbackAutoAdd,
    coverPrefetchState: coverPfState,
    coverPrefetchReset: coverPfReset,
    coverPrefetchScan: function(){ scheduleCoverScan(30); },
    _internals: { PRESETS: PRESETS, LEGACY_DEFAULTS: LEGACY_DEFAULTS, recommendTier: recommendTier, classifyHw: classifyHw, normalizeItem: normalizeItem, tierLabel: tierLabel }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
