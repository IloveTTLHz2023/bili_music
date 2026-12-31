
(function(){
  if (window.__bmW15eInit) return;
  window.__bmW15eInit = true;

  /* ============================ 常量 ============================ */
  var VERSION = 'w15e-1';
  var PRESET_VERSION = 1;
  var CACHE_VERSION = 1;
  var LS_CACHE = 'bm_w15e_autopreset_cache_v1';
  var LS_PREFS = 'bm_w15e_autopreset_prefs_v1';
  var LS_MANUAL = 'bm_w15e_autopreset_manual_v1';
  var API = '/api/playmodes/subtitle_region';
  var FRAME_COUNT = 4, FRAME_STEP_MS = 300, FRAME_W = 480, FRAME_H = 270, JPEG_Q = 0.55;
  var CACHE_MAX = 160, CACHE_TTL_MS = 14 * 24 * 3600 * 1000;
  var TICK_MS = 900;
  var POLL_MS = 900;
  var ANIM_FX_MS = 560, ANIM_CV_MS = 520, ANIM_LYR_MS = 500;
  var STAGE_NAMES = {
    off: '关闭',
    raiden_storm: '雷罚 · 紫电战曲',
    mc_ring: '节拍光环 · 经典光柱',
    ncs_neon: '霓虹圆环 · 纯净光刃',
    avee_mirror: '镜像频谱 · 双侧律动',
    audio_smooth: '极光声波 · 平滑曲线',
    orbit_burst: '星环绽放 · 粒子轨道',
    wmp_bars_waves: '条形波形 · 经典均衡柱',
    wmp_mystify: '魔幻水母 · 霓虹多边形',
    wmp_aurora: '极光丝带 · 3D 扭转',
    v1_kaleido: '六瓣万花筒 · 折叠流体',
    v2_ridge: '声波山脊 · 平行竖线',
    v2_smoke: '冰蓝烟雾 · 丝线团',
    luma_web: '细密经纬 · 蛛网光环',
    gl_nebula: 'WebGL · 星云迷幻',
    gl_tunnel: 'WebGL · 星环隧道',
    gl_prism_ring: 'WebGL · 霓虹星环',
    gl_aurora: 'WebGL · 极光波海'
  };
  var BG_NAMES_FALLBACK = {
    wmp_bars_waves: '条形波形 · 经典均衡柱', audio_smooth: '极光声波 · 平滑曲线',
    v1_fuzz_gold: '绒毛光球 · 暖金黄', v2_ridge: '声波山脊 · 平行竖线', wmp_mystify: '魔幻水母 · 霓虹多边形',
    ncs_neon: '霓虹圆环 · 纯净光刃', luma_ice: '流光球 · 冰蓝'
  };
  var ZONE_TEXT = { bottom: '底部', top: '顶部', top_left: '左上', top_right: '右上', middle: '画面中部', bottom_left: '左下', bottom_right: '右下' };
  var KIND_TEXT = { disc: '圆形唱片 / CD', avatar: '人头像 / 人像', visualizer: '频谱柱', square_cover: '方形专辑封面' };
  var STAGE_BG_TEXT = { solid: '主题渐变', mvblur: '毛玻璃 MV', mv: '清晰 MV' };
  var BACKDROP_TEXT = { clear: '透明无底', glass: '毛玻璃衬底', dim: '深色衬底' };
  var COVER_STYLE_TEXT = { plain: '纯封面方形', vinyl: '黑胶唱片', cd: 'CD 镜面' };
  var LYRIC_ANIM_FALLBACK = [['fade', '柔和淡入（默认）'], ['none', '无动效直切'], ['rise', '轻盈上浮'], ['blur', '柔焦转清'], ['up', '上下平移']];
  var LYRIC_ANIM_TEXT = { fade: '柔和淡入', none: '无动效直切', rise: '轻盈上浮', blur: '柔焦转清', up: '上下平移', zoom: '缩放淡入', slide: '横向滑入', glow: '辉光闪入', bounce: '弹跳', flip: '翻转', elastic: '回弹', drop: '下坠', curtain: '帷幕', type: '打字机', wave: '波纹', fadeUp: '上浮淡入' };
  var PARTS = ['ring', 'ringLen', 'bgfx', 'stageBg', 'backdrop', 'coverFrame', 'lyric', 'lyricAnim', 'cover'];
  var PART_TEXT = { ring: '舞台 / 环形特效', ringLen: '律动长度', bgfx: '背景特效', stageBg: '舞台背景来源', backdrop: '特效衬底', coverFrame: '封面外框', lyric: '程序歌词显隐', lyricAnim: '歌词切句动效', cover: '封面显示 / 大小 / 位置' };

  /* ============================ 小工具 ============================ */
  function $(id){ return document.getElementById(id); }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[c]; }); }
  function safeJson(s, d){ try{ var v = JSON.parse(s); return v == null ? d : v; }catch(e){ return d; } }
  function logErr(e){ try{ if (window.console && console.warn) console.warn('[W15E]', e && e.message || e); }catch(_e){} }
  function hashStr(s){
    s = String(s || ''); var h = 5381;
    for (var i = 0; i < s.length; i++){ h = ((h << 5) + h + s.charCodeAt(i)) | 0; }
    return Math.abs(h).toString(36);
  }

  /* ============================ 默认状态 ============================ */
  function defaultManual(){
    return {
      ring: { on:false, value:'mc_ring' },
      ringLen: { on:false, value:36 },
      bgfx: { on:false, enabled:true, style:'wmp_bars_waves', alpha:62, blend:'screen' },
      stageBg: { on:false, value:'mv' },
      backdrop: { on:false, value:'clear' },
      coverFrame: { on:false, show:true, style:'plain' },
      cover: { on:false, show:true, x:0.03, y:0.72, size:0.24 },
      lyric: { on:false, hide:false },
      lyricAnim: { on:false, value:'fade' }
    };
  }
  var prefs = { enabled:true, autoHideLyric:true };
  var D = defaultManual();

  var S = {
    curKey:'', curFp:'', curId:'', curStatus:'idle', curSource:'', curError:'',
    lastFeature:null, lastPreset:null, lastApply:null, lastDetectResult:null,
    lyricHide:false, coverMode:'default', coverPlan:null, coverTf:null, coverHide:false,
    pending:null, busy:false, _runP:null, _detectTimer:0, _fxAnimT:0, _lyrAnimT:0, _cvAnimT:0,
    _resizeT:0, _obsT:0,
    testSource:null,
    panelOpen:false, tab:'auto', pauseTick:false, _cvFixT:0,
    stats:{ detected:0, cacheHits:0, applies:0, skipped:0, detectReq:0, ownReq:0, cacheWrites:0, errors:0 }
  };

  /* ============================ 本地持久化（prefs / manual / cache） ============================ */
  function loadPrefs(){
    var raw = safeJson((function(){ try{ return localStorage.getItem(LS_PREFS); }catch(e){ return null; } })(), null);
    prefs = { enabled:true, autoHideLyric:true };
    if (raw && typeof raw === 'object'){
      if (raw.enabled === false) prefs.enabled = false;
      if (raw.autoHideLyric === false) prefs.autoHideLyric = false;
    }
  }
  function savePrefs(){ try{ localStorage.setItem(LS_PREFS, JSON.stringify({ v:1, enabled:!!prefs.enabled, autoHideLyric:!!prefs.autoHideLyric })); }catch(e){} }
  function loadManual(){
    D = defaultManual();
    var raw = safeJson((function(){ try{ return localStorage.getItem(LS_MANUAL); }catch(e){ return null; } })(), null);
    if (!raw || typeof raw !== 'object') return;
    PARTS.forEach(function(part){
      var src = raw[part]; if (!src || typeof src !== 'object') return;
      if (src.on === true) D[part].on = true;
      Object.keys(D[part]).forEach(function(k){
        if (k === 'on') return;
        if (typeof src[k] === typeof D[part][k] && src[k] != null) D[part][k] = src[k];
      });
    });
  }
  function saveManual(){ try{ localStorage.setItem(LS_MANUAL, JSON.stringify(Object.assign({ v:1 }, D))); }catch(e){} }

  var memCache = null;
  function cacheRead(){
    if (memCache) return memCache;
    memCache = {};
    var raw = safeJson((function(){ try{ return localStorage.getItem(LS_CACHE); }catch(e){ return null; } })(), null);
    if (raw && raw.v === CACHE_VERSION && raw.items && typeof raw.items === 'object') memCache = raw.items;
    return memCache;
  }
  function cacheWrite(){
    try{
      var items = cacheRead();
      var keys = Object.keys(items);
      if (keys.length > CACHE_MAX){
        keys.sort(function(a, b){ return (items[a].ts || 0) - (items[b].ts || 0); });
        var drop = keys.slice(0, keys.length - Math.floor(CACHE_MAX * 0.75));
        for (var i = 0; i < drop.length; i++) delete items[drop[i]];
      }
      localStorage.setItem(LS_CACHE, JSON.stringify({ v: CACHE_VERSION, items: items }));
    }catch(e){}
  }
  function cacheIdOf(key, fp){ return String(key || '') + '||' + String(fp || ''); }
  function cacheGet(id){
    if (!id) return null;
    var items = cacheRead();
    var ent = items[id];
    if (!ent || !ent.preset) return null;
    if (ent.ts && (Date.now() - ent.ts > CACHE_TTL_MS)){ delete items[id]; cacheWrite(); return null; }
    return ent;
  }
  function cachePut(id, entry){
    if (!id || !entry) return false;
    var items = cacheRead();
    items[id] = entry;
    S.stats.cacheWrites++;
    cacheWrite();
    return true;
  }
  function cacheClear(){
    memCache = {};
    try{ localStorage.removeItem(LS_CACHE); }catch(e){}
    return true;
  }

  /* ============================ 复用主页面既有能力（主脚本在 IIFE 内，经 DOM 真实控件 / window 桥驱动） ============================ */
  function fire(el, type){ if (!el) return false; try{ el.dispatchEvent(new Event(type, { bubbles:true })); return true; }catch(e){ return false; } }
  function lpSel(sel){ try{ return document.querySelector('#layerPanelMount ' + sel) || document.querySelector(sel); }catch(e){ return null; } }
  function bgFxOnNow(){
    try{
      var b = document.querySelector('#fxsArtBar [data-fxtg="bgFxOn"]');
      if (b) return b.classList.contains('on');
      var c = $('lc_fx_bgfx');
      if (c) return !c.classList.contains('is-off');
    }catch(e){}
    return false;
  }
  function ringLenNow(){ try{ var r = lpSel('[data-lrng="ringLen"][data-lscope="fx"]'); if (r && r.value !== '') return Number(r.value) || 36; }catch(e){} return 36; }
  function bgStyleNow(){ try{ var s = $('fxBgArtSel'); if (s && s.value && s.value !== 'off') return s.value; }catch(e){} return 'wmp_bars_waves'; }
  function bgAlphaNow(){ try{ var r = lpSel('[data-lrng="bgFxAlpha"][data-lscope="fx"]'); if (r && r.value !== '') return Number(r.value) || 62; }catch(e){} return 62; }
  function bgBlendNow(){ try{ var s = lpSel('[data-lsel="bgBlend"][data-lscope="fx"]'); if (s && s.value) return s.value; }catch(e){} return 'screen'; }
  function stageBgNow(){ try{ var s = $('fxBgModeSel'); var v = s ? String(s.value || '') : ''; if (v === 'mv' || v === 'mvblur' || v === 'solid') return v; }catch(e){} return 'mv'; }
  function backdropNow(){ try{ var s = $('fxFxBackdropSel'); if (s && s.value) return s.value; }catch(e){} return 'clear'; }
  function coverOnNow(){ try{ var st = $('fxStage'); if (st) return !(st.classList.contains('fxs-cover-off') || st.classList.contains('fxs-no-cover')); }catch(e){} return true; }
  function coverStyleNow(){
    try{
      var fw = $('fxCoverWrap');
      if (fw){
        if (fw.classList.contains('m-vinyl')) return 'vinyl';
        if (fw.classList.contains('m-cd')) return 'cd';
        if (fw.classList.contains('m-plain')) return 'plain';
      }
      var s = $('fxStageCoverSel');
      if (s && ['plain', 'vinyl', 'cd'].indexOf(s.value) >= 0) return s.value;
    }catch(e){}
    return 'plain';
  }
  function toastSafe(msg, ms){
    try{
      if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg), ms || 1800); return; }
    }catch(e){}
    try{ if (typeof toast === 'function'){ toast(String(msg), ms || 1800); return; } }catch(e){}
  }
  function curKeySafe(){ try{ var M = window.__bmMain; return String((M && M.curKey) || ''); }catch(e){ return ''; } }

  /* ============================ 画面源 / 指纹 ============================ */
  function videoReady(v){
    try{
      if (!v) return false;
      if (v.__w15eVirtual) return true;
      return !!(v.readyState >= 2 && v.videoWidth > 0 && v.videoHeight > 0);
    }catch(e){ return false; }
  }
  function pickVideo(){
    if (S.testSource && S.testSource.videoEl) return S.testSource.videoEl;
    var st = $('fxStage'), fxV = $('fxBgVideo'), mvV = $('mvVideo'), bgV = $('bgVideo'), mvWin = $('mvWin');
    var list = [];
    if (fxV) list.push({ v: fxV, w: (st && st.classList.contains('on')) ? 3.2 : 1.0 });
    if (mvV) list.push({ v: mvV, w: (mvWin && !mvWin.classList.contains('hidden')) ? 2.6 : 0.4 });
    if (bgV) list.push({ v: bgV, w: (document.body && document.body.classList.contains('bg-mv')) ? 2.0 : 0.6 });
    try{
      var all = document.querySelectorAll('video');
      for (var i = 0; i < all.length; i++){
        var v = all[i];
        if (v !== fxV && v !== mvV && v !== bgV) list.push({ v: v, w: 1.2 });
      }
    }catch(e){}
    list.sort(function(a, b){ return b.w - a.w; });
    for (var k = 0; k < list.length; k++){
      if (videoReady(list[k].v)) return list[k].v;
    }
    return null;
  }
  function computeFp(key, v){
    key = String(key || '');
    if (!videoReady(v)) return '';
    var w = Number(v.videoWidth) || 0, h = Number(v.videoHeight) || 0;
    var dur = 0; try{ dur = Number(v.duration) || 0; }catch(e){}
    var src = ''; try{ src = String(v.currentSrc || v.src || ''); }catch(e){}
    src = src.split('?')[0].split('#')[0];
    if (/^blob:/i.test(src)) src = 'blob';
    if (src.length > 120) src = src.slice(-120);
    return [w + 'x' + h, (Math.round(dur * 10) / 10) + 's', 'h' + hashStr(src)].join('|');
  }
  function currentSource(){
    if (S.testSource && (S.testSource.key || S.testSource.videoEl)){
      var k0 = S.testSource.key != null ? String(S.testSource.key) : curKeySafe();
      var v0 = S.testSource.videoEl || null;
      var f0 = S.testSource.fp || computeFp(k0, v0) || 'test-fp';
      return { key: k0, fp: f0, id: cacheIdOf(k0, f0), v: v0 };
    }
    var key = curKeySafe(); var v = pickVideo();
    if (!videoReady(v)) return { key: key, fp: '', id: '', v: null };
    var fp = computeFp(key, v);
    return { key: key, fp: fp, id: cacheIdOf(key, fp), v: v };
  }

  /* ============================ 特征归一化 & 预设推导（纯函数，离线可测） ============================ */
  function normalizeFeatures(j){
    j = j || {};
    var reg = (j.region && typeof j.region === 'object') ? j.region : null;
    var emb = (j.embedded && typeof j.embedded === 'object') ? j.embedded : null;
    var pl = (j.placement && typeof j.placement === 'object') ? j.placement : null;
    var ok = !!(j.ok !== false && (reg || emb || j.has_subtitle !== undefined || j.found !== undefined));
    if (!reg && j.has_subtitle !== undefined) reg = { ok:true, has_subtitle:!!j.has_subtitle, confidence:j.confidence, box:j.box || null, zone:j.zone || null, aspect:j.aspect };
    if (!emb && j.found !== undefined) emb = { ok:true, found:!!j.found, kind:j.kind || 'none', confidence:j.confidence || 0, box:j.box || null, area_ratio:j.area_ratio || 0 };
    return {
      ok: ok, region: reg, embedded: emb, placement: pl,
      engine: String(j.engine || 'cpu'),
      archive_hit: !!j.archive_hit, cached: !!j.cached
    };
  }
  function compactFeatures(ft){
    ft = ft || {};
    var reg = ft.region || {}, emb = ft.embedded || {};
    return {
      ok: !!ft.ok,
      region: ft.region ? { ok: reg.ok !== false, has_subtitle: !!reg.has_subtitle, confidence: num(reg.confidence, 0), zone: reg.zone || null, box: reg.box || null, aspect: num(reg.aspect, 16 / 9) } : null,
      embedded: ft.embedded ? { ok: emb.ok !== false, found: !!emb.found, kind: emb.kind || 'none', confidence: num(emb.confidence, 0), box: emb.box || null, area_ratio: num(emb.area_ratio, 0) } : null,
      placement: ft.placement ? { x: num(ft.placement.x, 0.03), y: num(ft.placement.y, 0.72), size: num(ft.placement.size, 0.24), align: ft.placement.align || 'left' } : null
    };
  }
  function zoneLabel(z){ return ZONE_TEXT[z] || '画面文字区'; }
  function kindLabel(k){ return KIND_TEXT[k] || k || '未知元素'; }
  function stageLabel(id){
    if (STAGE_NAMES[id]) return STAGE_NAMES[id];
    try{
      var s = $('fxStageArtSel');
      if (s){ var o = s.querySelector('option[value="' + String(id).replace(/"/g, '\\"') + '"]'); if (o) return o.textContent; }
      var g = $('glVizSel');
      if (g){ var o2 = g.querySelector('option[value="' + String(id).replace(/"/g, '\\"') + '"]'); if (o2) return o2.textContent; }
    }catch(e){}
    return id || '关闭';
  }
  function bgLabel(id){
    try{
      var s = $('fxBgArtSel');
      if (s){ var o = s.querySelector('option[value="' + String(id).replace(/"/g, '\\"') + '"]'); if (o) return o.textContent; }
    }catch(e){}
    return BG_NAMES_FALLBACK[id] || id || '';
  }
  function featureText(ft){
    ft = ft || {};
    var reg = ft.region, emb = ft.embedded, parts = [];
    if (reg && reg.ok !== false){
      if (reg.has_subtitle) parts.push('硬字幕：' + zoneLabel(reg.zone) + ' · 置信度 ' + Math.round(num(reg.confidence, 0) * 100) + '%');
      else parts.push('硬字幕：未检出（置信度 ' + Math.round(num(reg.confidence, 0) * 100) + '%）');
    }
    if (emb && emb.ok !== false){
      if (emb.found) parts.push('内嵌画面元素：' + kindLabel(emb.kind) + ' · 置信度 ' + Math.round(num(emb.confidence, 0) * 100) + '%');
      else parts.push('内嵌画面元素：未检出');
    }
    if (!parts.length) parts.push('无可用画面特征');
    var aspect = (reg && reg.aspect) || (ft.meta && ft.meta.aspect);
    if (aspect && isFinite(Number(aspect))) parts.push('宽高比 ' + Number(aspect).toFixed(2));
    parts.push('引擎：纯 CPU / 无 OCR');
    return parts.join(' ｜ ');
  }
  function coverAvoidFromPlacement(pl, reg, aspect){
    var size = num(pl && pl.size, 0.24);
    size = clamp(size, 0.12, 0.40);
    var align = (pl && (pl.align === 'left' || pl.align === 'right' || pl.align === 'center')) ? pl.align : 'left';
    var x = num(pl && pl.x, 0.03);
    var hN = size / Math.max(0.2, aspect);   // 封面高度占画面高的比例（aspect = 画面宽/高）
    var y = num(pl && pl.y, clamp(1 - hN - 0.07, 0.08, 0.78));
    var left;
    if (align === 'right') left = x - size;
    else if (align === 'center') left = x - size * 0.5;
    else left = x;
    left = clamp(left, 0.008, Math.max(0.008, 1 - size - 0.008));
    y = clamp(y, 0.02, Math.max(0.02, 1 - hN - 0.02));
    return { mode:'avoid', show:true, left:left, top:y, size:size, align:align, avoidSubtitle:true, hideForEmbedded:false };
  }
  function coverCornerForZone(zone, aspect, size){
    // 注意：此处 aspect = 舞台高 / 宽（H/W），封面高度占画面高的比例 = size / aspect
    size = clamp(size || 0.2, 0.12, 0.34);
    var hN = size / Math.max(0.2, aspect);
    var mSide = 0.032, mTop = 0.12;
    var left = mSide, top = mTop;
    if (zone === 'bottom' || zone === 'bottom_left' || zone === 'bottom_right'){ top = mTop; left = (zone === 'bottom_right') ? (1 - size - mSide) : mSide; }
    else if (zone === 'top' || zone === 'top_left' || zone === 'top_right'){ top = Math.max(0.08, 1 - hN - 0.10); left = (zone === 'top_right') ? (1 - size - mSide) : mSide; }
    else if (zone === 'middle'){ top = 0.12; left = mSide; }
    else if (zone === 'top_left'){ top = 0.12; left = mSide; }
    left = clamp(left, 0.01, Math.max(0.01, 1 - size - 0.01));
    top = clamp(top, 0.03, Math.max(0.03, 1 - hN - 0.02));
    return { mode:'corner', show:true, left:left, top:top, size:size, align:'left', avoidSubtitle:false, hideForEmbedded:false };
  }

  /**
   * 纯函数：画面特征 -> 综合显示方案。不读 DOM / 不写缓存，可在离线测试里直接调用。
   * ft 结构 = /api/playmodes/subtitle_region 返回的 {region, placement, embedded}（hardsub_region.py 特征）
   * opts = { autoHideLyric:true }
   */
  function presetFromFeatures(ft, opts){
    opts = opts || {};
    var autoHideLyric = opts.autoHideLyric !== false;
    if (!ft || typeof ft !== 'object') return { valid:false, version:PRESET_VERSION, label:'无画面特征', reasons:['未获得可用于判断的画面特征'] };
    var reg = (ft.region && typeof ft.region === 'object') ? ft.region : null;
    var emb = (ft.embedded && typeof ft.embedded === 'object') ? ft.embedded : null;
    var pl = (ft.placement && typeof ft.placement === 'object') ? ft.placement : null;
    var okReg = !!(reg && reg.ok !== false && (reg.has_subtitle !== undefined || reg.box !== undefined));
    var okEmb = !!(emb && emb.ok !== false && emb.found !== undefined);
    if (!okReg && !okEmb) return { valid:false, version:PRESET_VERSION, label:'无画面特征', reasons:['后端未返回硬字幕 / 内嵌画面特征（保留当前设置）'] };

    var hasSub = !!(reg && reg.ok !== false && reg.has_subtitle && num(reg.confidence, 0) >= 0.5);
    var zone = hasSub ? String(reg.zone || 'bottom') : '';
    var subConf = hasSub ? num(reg.confidence, 0) : 0;
    var embFound = !!(emb && emb.ok !== false && emb.found && emb.kind && emb.kind !== 'none' && num(emb.confidence, 0) >= 0.55);
    var kind = embFound ? String(emb.kind) : 'none';
    var embConf = embFound ? num(emb.confidence, 0) : 0;
    var aspect = num((ft.meta && ft.meta.aspect) || (reg && reg.aspect) || (ft.aspect) || 16 / 9, 16 / 9);
    if (!isFinite(aspect) || aspect <= 0.05) aspect = 16 / 9;
    var vertical = aspect < 1.1;
    var reasons = [];
    var P = {
      valid: true, version: PRESET_VERSION, tone:'', label:'', reasons: reasons,
      stage:'mc_ring', ringLen:36, stageBg:'mv',
      bgfx:{ on:true, style:'wmp_bars_waves', alpha:62, blend:'screen' },
      lyric:{ hide:false, anim:'fade' },
      coverFrame:{ on:true, style:'plain' },
      cover:{ mode:'default', show:true, left:0.03, top:0.72, size:0.24, align:'left', avoidSubtitle:false, hideForEmbedded:false },
      aspect: aspect, vertical: vertical,
      features:{ hasSub:hasSub, subConf:subConf, zone:zone, embKind:kind, embConf:embConf, aspect:aspect }
    };

    if (hasSub){
      P.tone = 'hardsub';
      P.label = '硬字幕画面 · 避让保字方案';
      reasons.push('检出画面自带硬字幕（' + zoneLabel(zone) + '，置信度 ' + Math.round(subConf * 100) + '%）');
      if (autoHideLyric){
        P.lyric.hide = true;
        reasons.push('画面自带歌词 / 字幕 → 自动隐藏程序歌词（可在面板「强制保持歌词打开」）');
      } else {
        P.lyric.hide = false;
        reasons.push('「自动隐藏程序歌词」已关闭 → 程序歌词保持显示');
      }
      P.lyric.anim = autoHideLyric ? 'none' : 'fade';
      P.stage = 'audio_smooth';
      P.ringLen = 30;
      P.stageBg = 'mv';
      P.bgfx = { on:false, style:'wmp_bars_waves', alpha:45, blend:'screen' };
      P.coverFrame = { on:true, style:'plain' };
      if (embFound){
        reasons.push('同时检出内嵌画面元素（' + kindLabel(kind) + '，置信度 ' + Math.round(embConf * 100) + '%）→ 程序封面自动隐藏');
        P.cover = { mode:'hide', show:false, left:0.03, top:0.12, size:0.22, align:'left', avoidSubtitle:true, hideForEmbedded:true };
        P.stage = 'off';
        P.bgfx = { on:false, style:'wmp_bars_waves', alpha:45, blend:'screen' };
      } else {
        var cv = coverAvoidFromPlacement(pl, reg, aspect);
        cv.size = clamp(cv.size || 0.24, 0.16, 0.32);
        P.cover = cv;
        reasons.push('封面自动避让字幕区（' + (cv.align === 'right' ? '右侧' : (cv.align === 'center' ? '居中' : '左侧')) + '，约 ' + Math.round(cv.size * 100) + '% 画面宽）');
      }
      P.coverFrame.style = 'plain';
      return P;
    }

    if (embFound){
      P.tone = 'embedded_' + kind;
      P.stageBg = 'mv';
      P.coverFrame = { on:true, style:'plain' };
      P.lyric = { hide:false, anim:'fade' };
      reasons.push('检出画面内嵌元素：' + kindLabel(kind) + '（置信度 ' + Math.round(embConf * 100) + '%）');
      if (kind === 'disc' || kind === 'square_cover'){
        P.label = (kind === 'disc' ? '画面自带唱片' : '画面自带专辑封面') + ' · 隐藏程序封面';
        P.stage = 'off'; P.ringLen = 30;
        P.bgfx = (kind === 'square_cover') ? { on:true, style:'wmp_bars_waves', alpha:42, blend:'screen' } : { on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' };
        P.cover = { mode:'hide', show:false, left:0.03, top:0.12, size:0.2, align:'left', avoidSubtitle:false, hideForEmbedded:true };
        reasons.push('程序封面 / 外圈自动隐藏，避免与画面自带' + (kind === 'disc' ? '唱片' : '封面图') + '重叠');
      } else if (kind === 'visualizer'){
        P.label = '画面自带频谱 · 关闭叠加频谱';
        P.stage = 'off'; P.ringLen = 30;
        P.bgfx = { on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' };
        P.cover = { mode:'hide', show:false, left:0.03, top:0.12, size:0.2, align:'left', avoidSubtitle:false, hideForEmbedded:true };
        reasons.push('关闭我们的背景 / 环形频谱，避免两套频谱叠加；程序封面自动隐藏');
      } else {
        P.label = '画面已有人像 · 角落小封面方案';
        P.stage = 'audio_smooth'; P.ringLen = 30;
        P.bgfx = { on:false, style:'wmp_bars_waves', alpha:45, blend:'screen' };
        P.cover = { mode:'corner', show:true, left:0.032, top:0.12, size:0.18, align:'left', avoidSubtitle:false, hideForEmbedded:false };
        reasons.push('画面已有人像：改角落小封面 + 柔和声波，避免遮挡主体');
      }
      return P;
    }

    if (vertical){
      P.tone = 'portrait';
      P.label = '竖屏 MV · 轻特效方案';
      reasons.push('画面为竖屏 / 窄比例（宽高比 ' + aspect.toFixed(2) + '），未检出硬字幕与内嵌元素');
      P.stage = 'ncs_neon'; P.ringLen = 32;
      P.stageBg = 'mv';
      P.bgfx = { on:false, style:'wmp_bars_waves', alpha:45, blend:'screen' };
      P.coverFrame = { on:true, style:'plain' };
      P.cover = { mode:'corner', show:true, left:0.032, top:0.12, size:0.18, align:'left', avoidSubtitle:false, hideForEmbedded:false };
      P.lyric = { hide:false, anim:'fade' };
      reasons.push('封面缩为角落小尺寸，把竖向画面主体留出来');
      return P;
    }

    P.tone = 'plain';
    P.label = '纯 MV 画面 · 完整舞台方案';
    reasons.push('未检出硬字幕与内嵌唱片 / 人像 / 频谱 / 封面元素（宽高比 ' + aspect.toFixed(2) + '）');
    P.stage = 'mc_ring'; P.ringLen = 38;
    P.stageBg = 'mv';
    P.bgfx = { on:true, style:'wmp_bars_waves', alpha:60, blend:'screen' };
    P.coverFrame = { on:true, style:'vinyl' };
    P.cover = { mode:'default', show:true, left:0.03, top:0.72, size:0.24, align:'left', avoidSubtitle:false, hideForEmbedded:false };
    P.lyric = { hide:false, anim:'fade' };
    reasons.push('启用完整舞台方案：环形律动 + 背景特效 + 清晰视频舞台 + 黑胶封面外框');
    return P;
  }

  /* ============================ 应用（只改非手动的功能） ============================ */
  function hasOption(sel, v){
    try{ return !!(sel && v && sel.querySelector && sel.querySelector('option[value="' + String(v).replace(/"/g, '\\"') + '"]')); }catch(e){ return false; }
  }
  function normalizeStageId(v){
    v = String(v || 'off');
    if (v === 'off' || v === 'auto') return v;
    if (STAGE_NAMES[v]) return v;
    if (hasOption($('fxStageArtSel'), v) || hasOption($('glVizSel'), v)) return v;
    return 'off';
  }
  function stageNow(){
    try{
      var W2 = window.__bmW2Fx;
      if (W2 && typeof W2.getState === 'function'){
        var s = W2.getState();
        if (s && s.mode === 'off') return 'off';
        if (s && s.style) return s.style;
      }
    }catch(e){}
    try{
      var g = $('glVizSel');
      if (g && g.value && g.value !== 'off' && /^gl_/.test(g.value)) return g.value;
      var sel = $('fxStageArtSel');
      return sel ? (sel.value || 'off') : 'off';
    }catch(e){ return 'off'; }
  }
  function applyStage(style){
    style = normalizeStageId(style);
    var cur = stageNow();
    if (cur === style) return false;
    var W2 = window.__bmW2Fx;
    if (W2 && typeof W2.select === 'function'){
      try{ W2.select(style); return true; }catch(e){}
    }
    var g = $('glVizSel');
    if ((/^gl_/.test(style) || style === 'auto') && g){
      g.value = style;
      try{ g.dispatchEvent(new Event('change', { bubbles:true })); return true; }catch(e){}
    }
    var sel = $('fxStageArtSel');
    if (sel){
      sel.value = style;
      try{ sel.dispatchEvent(new Event('change', { bubbles:true })); return true; }catch(e){}
    }
    return false;
  }
  function applyRingLen(len){
    len = Math.round(clamp(len, 12, 90));
    var r = lpSel('[data-lrng="ringLen"][data-lscope="fx"]');
    if (!r) return false;
    if (Number(r.value) === len) return false;
    r.value = String(len);
    fire(r, 'input');
    return true;
  }
  function applyBgFx(cfg){
    cfg = cfg || {};
    var wantOn = (typeof cfg.enabled === 'boolean') ? cfg.enabled : !!cfg.on;
    var wantStyle = String(cfg.style || 'wmp_bars_waves');
    var wantAlpha = cfg.alpha != null ? Math.round(clamp(cfg.alpha, 10, 100)) : null;
    var wantBlend = String(cfg.blend || 'screen');
    var diff = false;
    // 背景特效款式：经外观面板隐藏的图层控件（lookPop 委托事件）写入 fxLayers，不会误开开关
    var stSel = lpSel('[data-lsel="bgFxStyle"][data-lscope="fx"]');
    if (!stSel){
      stSel = $('fxBgArtSel');
      if (wantOn && stSel && stSel.value !== wantStyle){ stSel.value = wantStyle; fire(stSel, 'change'); return true; }
    }
    if (stSel && stSel.value !== wantStyle && wantStyle){ stSel.value = wantStyle; fire(stSel, 'change'); diff = true; }
    if (wantAlpha != null){
      var a = lpSel('[data-lrng="bgFxAlpha"][data-lscope="fx"]');
      if (a && Number(a.value) !== wantAlpha){ a.value = String(wantAlpha); fire(a, 'input'); diff = true; }
    }
    if (wantBlend){
      var b = lpSel('[data-lsel="bgBlend"][data-lscope="fx"]');
      if (b && b.value !== wantBlend){ b.value = wantBlend; fire(b, 'change'); diff = true; }
    }
    if (bgFxOnNow() !== wantOn){
      var tg = $('lton_fx_bgfx');
      if (tg){ try{ tg.click(); diff = true; }catch(e){} }
      else {
        var ft = document.querySelector('#fxsArtBar [data-fxtg="bgFxOn"]');
        if (ft){ try{ ft.click(); diff = true; }catch(e){} }
      }
    }
    return diff;
  }
  function applyStageBgSelect(v){
    v = (v === 'mv' || v === 'mvblur' || v === 'solid') ? v : 'mvblur';
    var s = $('fxBgModeSel');
    if (!s) return false;
    if (s.value === v) return false;
    s.value = v;
    fire(s, 'change');
    return true;
  }
  function applyBackdrop(v){
    v = (v === 'glass' || v === 'dim' || v === 'clear') ? v : 'clear';
    var s = $('fxFxBackdropSel');
    if (!s) return false;
    if (s.value === v) return false;
    s.value = v;
    fire(s, 'change');
    return true;
  }
  function applyCoverFrame(cfg){
    cfg = (typeof cfg === 'string') ? { on: true, show: true, style: cfg } : (cfg || {});
    var show = cfg.show !== false && cfg.on !== false;
    var style = ['plain', 'vinyl', 'cd'].indexOf(cfg.style) >= 0 ? cfg.style : 'plain';
    var curOn = coverOnNow(), curStyle = coverStyleNow();
    if (show){
      /* W25-FX1：用户选择 plain/vinyl/cd 显示态，统一清理三套残留隐藏态；
         只把 D.cover.show 置 true 并 saveManual，绝不改 D.cover.on（手动位置锁状态）或 x/y/size。 */
      try{ document.body.classList.remove('bm-w15e-cover-hide', 'bm-w18-cv-hide'); }catch(e0){}
      try{
        var stEl = $('fxStage');
        if (stEl) stEl.classList.remove('bm-w24-cover-hidden', 'fxs-cover-off', 'fxs-no-cover');
      }catch(e1){}
      try{
        S.coverHide = false;
        if (S.coverMode === 'hide') S.coverMode = 'default';
        if (S.coverPlan){ S.coverPlan.show = true; if (S.coverPlan.mode === 'hide') S.coverPlan.mode = 'default'; }
        if (D.cover && D.cover.show === false){
          D.cover.show = true;
          saveManual();
        }
        var r18 = window.__bmFxRenderW18;
        if (r18 && typeof r18.get === 'function' && typeof r18.set === 'function'){
          var c18 = (r18.get() || {}).cv || {};
          if (c18.show === false) r18.set({ cv: { show: true } });
        }
      }catch(e2){}
    }
    if (curOn === show && (!show || curStyle === style)){
      /* 幂等：已是目标显示态时不重复 fire change（避免多余 fitFxs/FLIP），上方已完成隐藏类兜底清理 */
      var sel0 = $('fxStageCoverSel') || $('selFxCoverMode');
      if (sel0 && sel0.value !== (show ? style : 'mv')) sel0.value = show ? style : 'mv';
      return false;
    }
    var sel = $('fxStageCoverSel') || $('selFxCoverMode');
    if (!sel) return false;
    sel.value = show ? style : 'mv';
    fire(sel, 'change');
    if (show){
      /* change 管线若触发过几何/显隐重算，末尾再兜底确保本次显示态不被残留类盖掉 */
      try{
        document.body.classList.remove('bm-w15e-cover-hide');
        var stAfter = $('fxStage');
        if (stAfter) stAfter.classList.remove('bm-w24-cover-hidden', 'fxs-cover-off', 'fxs-no-cover');
      }catch(e3){}
    }
    return true;
  }
  function lyricAnimNow(){
    try{
      var B = window.__bmLyrBridge;
      if (B && B.animMode) return String(B.animMode);
    }catch(e){}
    var sel = $('selFxLyricAnim');
    return (sel && sel.value) ? String(sel.value) : 'fade';
  }
  function applyLyricAnim(v){
    v = String(v || 'fade');
    if (lyricAnimNow() === v) return false;
    var done = false;
    ['selFxLyricAnim', 'fltAnim'].forEach(function(id){
      var el = $(id);
      if (el && el.value !== v){ el.value = v; fire(el, 'change'); done = true; }
    });
    return done;
  }
  // 程序歌词自动隐藏的作用域：全屏舞台 / 屏保 / 壁纸（叠加在 MV 画面上的程序歌词）。
  // 首页歌词卡仍由原生歌词按钮与卡片工作区布局控制，K 歌窗口歌词按 W14-K 保持显示，不在此处强改。
  function lyricHiddenNow(){
    var stageHidden = false, cfgOff = false;
    try{ var st = $('fxStage'); stageHidden = !!(st && st.classList.contains('fxs-lyrics-off')); }catch(e){}
    try{ var B = window.__bmLyrBridge; if (B && B.fx) cfgOff = (B.fx.on === false); }catch(e){}
    return { stageHidden: stageHidden, cfgOff: cfgOff, any: stageHidden || cfgOff };
  }
  function ensureStageSoft(){
    try{
      var st = $('fxStage');
      if (st && !st.classList.contains('bm-w15e-soft')) st.classList.add('bm-w15e-soft');
    }catch(e){}
  }
  function applyLyricHide(hide){
    hide = !!hide;
    var before = lyricHiddenNow();
    try{
      var B = window.__bmLyrBridge;
      if (B && B.fx){
        if (!!B.fx.on === hide){
          B.fx.on = !hide;
          try{ if (typeof B.LS !== 'undefined' && B.LS && typeof B.LS.set === 'function') B.LS.set('fx_lyr_cfg', B.fx); }catch(e){}
          try{ if (typeof B.applyStyle === 'function') B.applyStyle(true); }catch(e){}
          try{ if (typeof B.syncStage === 'function') B.syncStage(); }catch(e){}
        }
        var st = $('fxStage');
        if (st && st.classList.contains('fxs-lyrics-off') !== hide) st.classList.toggle('fxs-lyrics-off', hide);
      } else {
        var st2 = $('fxStage');
        if (st2) st2.classList.toggle('fxs-lyrics-off', hide);
        var btn = $('fxsLyrBtn');
        if (btn && btn.classList.contains('on') === hide){ try{ btn.click(); }catch(e){} }
      }
    }catch(e){}
    ensureStageSoft();
    S.lyricHide = hide;
    var after = lyricHiddenNow();
    return (before.any !== after.any) || (before.stageHidden !== after.stageHidden);
  }

  /* ============================ 封面显示 / 避让 / 大小 / 位置 ============================ */
  function stageEl(){ return $('fxStage'); }
  function getCoverEls(){
    var st = stageEl(); if (!st) return null;
    var cov = st.querySelector('.fxs-cover'); if (!cov) return null;
    var wrap = cov.querySelector('.cover-wrap') || cov.firstElementChild;
    return { st: st, cov: cov, wrap: wrap };
  }
  function readStageRect(st){
    try{
      var r = st ? st.getBoundingClientRect() : null;
      if (r && r.width > 4 && r.height > 4) return { left:r.left, top:r.top, width:r.width, height:r.height };
    }catch(e){}
    return { left:0, top:0, width: window.innerWidth || 1280, height: window.innerHeight || 720 };
  }
  function computeCoverTf(els, target){
    var st = els.st, cov = els.cov;
    var sr = readStageRect(st);
    var cr = { left:0, top:0, width:0, height:0 };
    try{ cr = cov.getBoundingClientRect(); }catch(e){}
    var baseW = cr.width, baseH = cr.height, baseCx, baseCy;
    if (baseW < 8 || baseH < 8){
      baseW = baseH = Math.min(420, Math.max(200, Math.min(sr.width * 0.34, sr.height * 0.38)));
      baseCx = sr.width * 0.5; baseCy = sr.height * 0.42;
    } else {
      baseCx = cr.left - sr.left + cr.width * 0.5;
      baseCy = cr.top - sr.top + cr.height * 0.5;
    }
    var sizeN = clamp(target.size, 0.08, 0.75);
    var side = clamp(sizeN * sr.width, 36, Math.min(sr.width, sr.height) * 0.92);
    var dx = clamp(target.left, 0, 1) * sr.width + side * 0.5;
    var dy = clamp(target.top, 0, 1) * sr.height + side * 0.5;
    dx = Math.max(side * 0.5, Math.min(sr.width - side * 0.5, dx));
    dy = Math.max(side * 0.5, Math.min(sr.height - side * 0.5, dy));
    return {
      tx: Math.round((dx - baseCx) * 10) / 10,
      ty: Math.round((dy - baseCy) * 10) / 10,
      sc: Math.round((side / Math.max(1, baseW)) * 1000) / 1000,
      side: Math.round(side), baseW: Math.round(baseW),
      dx: Math.round(dx), dy: Math.round(dy),
      sr: { w: Math.round(sr.width), h: Math.round(sr.height) }
    };
  }
  function applyCoverPlan(plan, opts){
    opts = opts || {};
    plan = plan || {};
    S.coverPlan = plan;
    var mode = plan.mode || 'default';
    var show = plan.show !== false && mode !== 'hide' && !plan.hideForEmbedded;
    var els = getCoverEls();
    if (!show){
      document.body.classList.remove('bm-w15e-cover-force');
      if (els && els.wrap){
        els.wrap.style.removeProperty('--w15-cv-tx'); els.wrap.style.removeProperty('--w15-cv-ty'); els.wrap.style.removeProperty('--w15-cv-sc');
      }
      if (els && els.cov) els.cov.classList.remove('bm-w15e-cv-auto', 'bm-w15e-cv-manual');
      document.body.classList.add('bm-w15e-cover-hide');
      S.coverMode = 'hide'; S.coverTf = null; S.coverHide = true;
      // W25-FX1：方案/自动隐藏只写运行时 S 与 body 类，绝不改 D.coverFrame.show 并 saveManual() 污染持久化手动锁
      if (!opts.noAnim && !opts.silent) animateCoverSwitch();
      return true;
    }
    if (mode === 'default'){
      document.body.classList.remove('bm-w15e-cover-hide', 'bm-w15e-cover-force');
      if (els && els.wrap){
        els.wrap.style.removeProperty('--w15-cv-tx'); els.wrap.style.removeProperty('--w15-cv-ty'); els.wrap.style.removeProperty('--w15-cv-sc');
      }
      if (els && els.cov) els.cov.classList.remove('bm-w15e-cv-auto', 'bm-w15e-cv-manual');
      S.coverMode = 'default'; S.coverTf = null; S.coverHide = false;
      return true;
    }
    if (!els || !els.cov || !els.wrap) return false;
    document.body.classList.remove('bm-w15e-cover-hide');
    if (opts.manual){
      // 手动「显示封面」必须压过封面外框里选过的「不显示封面」
      var cfSel = $('fxStageCoverSel') || $('selFxCoverMode');
      if (!coverOnNow() && cfSel){
        var stW = (D.coverFrame && ['plain', 'vinyl', 'cd'].indexOf(D.coverFrame.style) >= 0) ? D.coverFrame.style : 'plain';
        cfSel.value = stW;
        fire(cfSel, 'change');
      }
      if (D.coverFrame && D.coverFrame.on && !D.coverFrame.show){ D.coverFrame.show = true; saveManual(); }
    }
    document.body.classList.add('bm-w15e-cover-force');
    els.cov.classList.toggle('bm-w15e-cv-manual', !!opts.manual);
    els.cov.classList.toggle('bm-w15e-cv-auto', !opts.manual);
    var target = {
      left: plan.left != null ? plan.left : (plan.x != null ? plan.x : 0.03),
      top: plan.top != null ? plan.top : (plan.y != null ? plan.y : 0.72),
      size: plan.size != null ? plan.size : 0.24
    };
    var tf = computeCoverTf(els, target);
    if (!tf) return false;
    var w = els.wrap;
    var nx = tf.tx + 'px', ny = tf.ty + 'px', ns = String(tf.sc);
    if (w.style.getPropertyValue('--w15-cv-tx') !== nx) w.style.setProperty('--w15-cv-tx', nx);
    if (w.style.getPropertyValue('--w15-cv-ty') !== ny) w.style.setProperty('--w15-cv-ty', ny);
    if (w.style.getPropertyValue('--w15-cv-sc') !== ns) w.style.setProperty('--w15-cv-sc', ns);
    S.coverMode = mode; S.coverTf = tf; S.coverHide = false; S.coverPlan = plan;
    if (!opts.noAnim) animateCoverSwitch();
    // 封面刚由隐藏 / 关闭恢复时，bmW2FxFix 的居中锁定会在下一拍才重算基准尺寸；
    // 这里 180ms 后（一次性 setTimeout，非 rAF）按最终基准再校正一次位移 / 缩放。
    clearTimeout(S._cvFixT);
    S._cvFixT = setTimeout(function(){
      try{
        if (S.coverMode === 'default' || S.coverMode === 'hide' || S.coverHide) return;
        if (document.body.classList.contains('bm-w15e-cover-hide')) return;
        var e2 = getCoverEls(); if (!e2 || !e2.wrap || !e2.cov) return;
        var plan2 = D.cover.on ? manualCoverPlan() : S.coverPlan;
        if (!plan2 || plan2.mode === 'default' || plan2.show === false) return;
        var t2 = computeCoverTf(e2, {
          left: plan2.left != null ? plan2.left : (plan2.x != null ? plan2.x : 0.03),
          top: plan2.top != null ? plan2.top : (plan2.y != null ? plan2.y : 0.72),
          size: plan2.size != null ? plan2.size : 0.24
        });
        if (!t2) return;
        var nx2 = t2.tx + 'px', ny2 = t2.ty + 'px', ns2 = String(t2.sc);
        if (e2.wrap.style.getPropertyValue('--w15-cv-tx') !== nx2) e2.wrap.style.setProperty('--w15-cv-tx', nx2);
        if (e2.wrap.style.getPropertyValue('--w15-cv-ty') !== ny2) e2.wrap.style.setProperty('--w15-cv-ty', ny2);
        if (e2.wrap.style.getPropertyValue('--w15-cv-sc') !== ns2) e2.wrap.style.setProperty('--w15-cv-sc', ns2);
        S.coverTf = t2;
        syncPanel();
      }catch(e){}
    }, 180);
    return true;
  }
  function manualCoverPlan(){
    return { mode:'manual', show: !!D.cover.show, left: clamp(D.cover.x, 0, 1), top: clamp(D.cover.y, 0, 1), size: clamp(D.cover.size, 0.08, 0.75) };
  }
  function applyManualCoverSilent(){ return applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:true, silent:true }); }

  function motionOff(){
    try{
      var b = document.body;
      return !!(b && (b.classList.contains('bm-mo-off') || b.getAttribute('data-bm-motion') === 'off'));
    }catch(e){ return false; }
  }
  function animateFxSwap(){
    var st = stageEl(); if (!st || motionOff()) return false;
    st.classList.remove('bm-w15e-fx-swap');
    try{ void st.offsetWidth; }catch(e){}
    st.classList.add('bm-w15e-fx-swap');
    clearTimeout(S._fxAnimT);
    S._fxAnimT = setTimeout(function(){ try{ st.classList.remove('bm-w15e-fx-swap'); }catch(e){} }, ANIM_FX_MS);
    return true;
  }
  function animateLyricSwap(){
    var st = stageEl(); if (!st || motionOff()) return false;
    st.classList.remove('bm-w15e-lyr-swap');
    try{ void st.offsetWidth; }catch(e){}
    st.classList.add('bm-w15e-lyr-swap');
    clearTimeout(S._lyrAnimT);
    S._lyrAnimT = setTimeout(function(){ try{ st.classList.remove('bm-w15e-lyr-swap'); }catch(e){} }, ANIM_LYR_MS);
    return true;
  }
  function animateCoverSwitch(){
    var els = getCoverEls(); if (!els || !els.cov || motionOff()) return false;
    els.cov.classList.remove('bm-w15e-cv-anim');
    try{ void els.cov.offsetWidth; }catch(e){}
    els.cov.classList.add('bm-w15e-cv-anim');
    clearTimeout(S._cvAnimT);
    S._cvAnimT = setTimeout(function(){ try{ els.cov.classList.remove('bm-w15e-cv-anim'); }catch(e){} }, ANIM_CV_MS);
    return true;
  }

  /* ============================ 预设应用：手动优先 ============================ */
  function applyPreset(preset, meta){
    meta = meta || {};
    if (!preset || !preset.valid) return { ok:false, reason:'invalid-preset', changed:[], skipped:[] };
    S.lastPreset = preset;
    var changed = [], skipped = [];
    if (D.ring.on) skipped.push('ring');
    else { try{ if (applyStage(preset.stage)) changed.push('ring'); }catch(e){ logErr(e); } }
    if (D.ringLen.on) skipped.push('ringLen');
    else { try{ if (applyRingLen(preset.ringLen != null ? preset.ringLen : 36)) changed.push('ringLen'); }catch(e){} }
    if (D.bgfx.on) skipped.push('bgfx');
    else { try{ if (applyBgFx(preset.bgfx)) changed.push('bgfx'); }catch(e){} }
    if (D.stageBg.on) skipped.push('stageBg');
    else { try{ if (applyStageBgSelect(preset.stageBg || 'mvblur')) changed.push('stageBg'); }catch(e){} }
    if (D.coverFrame.on) skipped.push('coverFrame');
    else { try{ if (applyCoverFrame(preset.coverFrame || { on:true, style:'plain' })) changed.push('coverFrame'); }catch(e){} }
    if (D.lyricAnim.on) skipped.push('lyricAnim');
    else { try{ if (applyLyricAnim(preset.lyric && preset.lyric.anim ? preset.lyric.anim : 'fade')) changed.push('lyricAnim'); }catch(e){} }
    if (D.lyric.on) skipped.push('lyric');
    else {
      try{
        var wantHide = !!(preset.lyric && preset.lyric.hide) && !!prefs.autoHideLyric;
        var beforeLy = lyricHiddenNow();
        if (beforeLy.any !== wantHide || S.lyricHide !== wantHide){
          applyLyricHide(wantHide);
          changed.push('lyric');
        }
      }catch(e){ logErr(e); }
    }
    if (D.cover.on) skipped.push('cover');
    else {
      try{
        var bm = S.coverMode, bt = S.coverTf ? JSON.stringify(S.coverTf) : '';
        applyCoverPlan(preset.cover || { mode:'default', show:true }, { manual:false, noAnim:false });
        var am = S.coverMode, at = S.coverTf ? JSON.stringify(S.coverTf) : '';
        if (bm !== am || bt !== at) changed.push('cover');
      }catch(e){ logErr(e); }
    }
    if (D.cover.on){
      try{ applyManualCoverSilent(); }catch(e){}
    }
    if (changed.indexOf('ring') >= 0 || changed.indexOf('bgfx') >= 0 || changed.indexOf('stageBg') >= 0 || changed.indexOf('coverFrame') >= 0){
      animateFxSwap();
    }
    if (changed.indexOf('lyric') >= 0 || changed.indexOf('lyricAnim') >= 0) animateLyricSwap();
    S.stats.applies++;
    S.stats.skipped += skipped.length;
    S.lastApply = { source: meta.source || 'auto', key: meta.key || S.curKey, fp: meta.fp || S.curFp, ts: Date.now(), changed: changed.slice(), skipped: skipped.slice() };
    syncPanel();
    return { ok:true, changed: changed, skipped: skipped };
  }
  function setManual(part, patch){
    if (!D[part]) return false;
    D[part].on = true;
    if (patch) Object.keys(patch).forEach(function(k){ if (k !== 'on') D[part][k] = patch[k]; });
    saveManual();
    return true;
  }
  function resetManual(part){
    if (part === 'all'){ D = defaultManual(); saveManual(); return true; }
    if (D[part]){ D[part].on = false; saveManual(); return true; }
    return false;
  }
  function applyManualPart(part){
    try{
      if (part === 'ring') applyStage(normalizeStageId(D.ring.value));
      else if (part === 'ringLen') applyRingLen(D.ringLen.value);
      else if (part === 'bgfx') applyBgFx(D.bgfx);
      else if (part === 'stageBg') applyStageBgSelect(D.stageBg.value);
      else if (part === 'backdrop') applyBackdrop(D.backdrop.value);
      else if (part === 'coverFrame') applyCoverFrame(D.coverFrame);
      else if (part === 'lyric') applyLyricHide(!!D.lyric.hide);
      else if (part === 'lyricAnim') applyLyricAnim(D.lyricAnim.value);
      else if (part === 'cover') applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:false });
    }catch(e){ logErr(e); }
  }
  function reapplyManualAll(){
    PARTS.forEach(function(p){ if (D[p] && D[p].on) applyManualPart(p); });
  }
  function resetAllManual(){
    D = defaultManual();
    saveManual();
    if (S.lastPreset && S.lastPreset.valid){
      applyPreset(S.lastPreset, { source:'reset-auto', key:S.curKey, fp:S.curFp });
    }
    syncPanel();
  }

  /* ============================ 检测流程（复用 /api/playmodes/subtitle_region 纯 CPU 特征） ============================ */
  var capCanvas = null;
  function grabOneFrame(v){
    try{
      if (!capCanvas){ capCanvas = document.createElement('canvas'); capCanvas.width = FRAME_W; capCanvas.height = FRAME_H; }
      var ctx = capCanvas.getContext('2d'); if (!ctx) return '';
      ctx.drawImage(v, 0, 0, FRAME_W, FRAME_H);
      var du = capCanvas.toDataURL('image/jpeg', JPEG_Q);
      return (du && du.indexOf('data:image') === 0) ? du : '';
    }catch(e){ return ''; }
  }
  function captureFrames(v){
    return new Promise(function(resolve){
      var frames = [], shots = 0;
      function step(){
        try{
          if (!videoReady(v)){ resolve(frames); return; }
          var du = grabOneFrame(v);
          if (du) frames.push(du);
        }catch(e){}
        shots++;
        if (shots >= FRAME_COUNT || frames.length >= FRAME_COUNT){ resolve(frames); return; }
        setTimeout(step, FRAME_STEP_MS);
      }
      step();
    });
  }
  var origFetch = (typeof window.fetch === 'function') ? window.fetch.bind(window) : null;

  function finishPendingIf(ident){
    if (S.pending && (!ident || S.pending.id === ident)){
      S.pending = null;
      S.busy = false;
      clearTimeout(S._detectTimer);
    }
  }
  function handleDetected(j, key, fp, src){
    var ft = normalizeFeatures(j);
    var preset = presetFromFeatures(ft, { autoHideLyric: prefs.autoHideLyric });
    var id = cacheIdOf(key, fp);
    if (S.pending && S.pending.id === id) S.pending.got = true;
    if (!preset.valid){
      S.curStatus = 'nofeat';
      S.curError = '后端未返回可用画面特征（保留当前设置）';
      S.lastDetectResult = { ok:false, error:S.curError };
      syncPanel();
      return S.lastDetectResult;
    }
    var entry = { id:id, key:key, fp:fp, ts:Date.now(), pv:PRESET_VERSION, features:compactFeatures(ft), preset:preset };
    cachePut(id, entry);
    S.stats.detected++;
    S.lastFeature = ft; S.lastPreset = preset;
    S.lastDetectResult = { ok:true, id:id, preset:preset };
    var cur = currentSource();
    if (S.testSource || !cur.id || cur.id === id || (S.pending && S.pending.id === id)){
      S.curKey = key; S.curFp = fp; S.curId = id; S.curStatus = 'ok'; S.curSource = src; S.curError = '';
      applyPreset(preset, { source: src, key: key, fp: fp });
    }
    syncPanel();
    return S.lastDetectResult;
  }
  function ownDetect(key, fp, v, force){
    return new Promise(function(resolve){
      if (!videoReady(v)){ S.lastDetectResult = { ok:false, error:'no-video' }; resolve(S.lastDetectResult); return; }
      var framesP;
      if (S.testSource && Array.isArray(S.testSource.frames) && S.testSource.frames.length) framesP = Promise.resolve(S.testSource.frames.slice());
      else framesP = captureFrames(v);
      framesP.then(function(frames){
        if (!frames || !frames.length){ S.lastDetectResult = { ok:false, error:'capture-empty' }; resolve(S.lastDetectResult); return; }
        if (!origFetch){ S.lastDetectResult = { ok:false, error:'no-fetch' }; resolve(S.lastDetectResult); return; }
        S.stats.ownReq++;
        var body = { key: key, frames: frames };
        if (force){ body.force = true; body.manual = true; }
        return origFetch(API, { method:'POST', headers:{ 'Content-Type':'application/json' }, body: JSON.stringify(body) })
          .then(function(r){
            if (!r || !r.ok) throw new Error('http-' + (r ? r.status : 'x'));
            return r.json();
          })
          .then(function(j){
            if (S.pending && S.pending.id === cacheIdOf(key, fp)) S.pending.got = true;
            if (j && j.ok && (j.region || j.embedded)){
              resolve(handleDetected(j, key, fp, force ? 'redetect' : 'own'));
            } else {
              S.curStatus = 'nofeat';
              S.curError = String((j && (j.error || 'no-features')) || 'no-features').slice(0, 120);
              S.lastDetectResult = { ok:false, error:S.curError };
              syncPanel();
              resolve(S.lastDetectResult);
            }
          });
      }).catch(function(e){
        S.curStatus = 'error';
        S.curError = String((e && e.message) || e || 'error').slice(0, 120);
        S.stats.errors++;
        S.lastDetectResult = { ok:false, error:S.curError };
        syncPanel();
        resolve(S.lastDetectResult);
      });
    });
  }
  function runDetect(src, force){
    if (!src || !src.id || !videoReady(src.v)){ S.lastDetectResult = { ok:false, error:'no-video' }; return Promise.resolve(S.lastDetectResult); }
    if (S.busy) return S._runP || Promise.resolve({ ok:false, busy:true });
    S.busy = true;
    S.stats.detectReq++;
    var ident = src.id;
    S.pending = { id:ident, key:src.key, fp:src.fp, at:Date.now(), got:false, force:!!force };
    clearTimeout(S._detectTimer);
    S._detectTimer = setTimeout(function(){
      if (S.pending && S.pending.id === ident && !S.pending.got){
        S.pending = null; S.busy = false;
        S.curStatus = 'timeout'; S.curError = '检测超时（保留当前设置，可点「重新识别」）';
        syncPanel();
      }
    }, 26000);
    var p;
    if (force){
      p = ownDetect(src.key, src.fp, src.v, true);
    } else {
      var W4 = window.__bmW4CoverHide;
      var useW4 = false;
      if (W4 && typeof W4.requestDetect === 'function'){
        try{
          var wst = (typeof W4.state === 'function') ? W4.state() : null;
          if (!wst || wst.enabled !== false) useW4 = true;
        }catch(e){}
      }
      if (useW4){
        p = Promise.resolve().then(function(){ return W4.requestDetect(false); }).then(function(){
          return new Promise(function(resolve){
            setTimeout(function(){
              if (S.pending && S.pending.id === ident && !S.pending.got){
                ownDetect(src.key, src.fp, src.v, false).then(resolve);
              } else {
                resolve(S.lastDetectResult || null);
              }
            }, 60);
          });
        }).catch(function(){ return ownDetect(src.key, src.fp, src.v, false); });
      } else {
        p = ownDetect(src.key, src.fp, src.v, false);
      }
    }
    S._runP = Promise.resolve(p).then(function(r){
      finishPendingIf(ident);
      return r;
    }, function(e){
      finishPendingIf(ident);
      S.curStatus = 'error'; S.curError = String((e && e.message) || e).slice(0, 120);
      syncPanel();
      return { ok:false, error:S.curError };
    });
    return S._runP;
  }
  function detectNow(force){
    var src = currentSource();
    if (!src || !src.id || !videoReady(src.v)){
      S.curStatus = 'no-video'; S.curError = '当前没有可识别的视频画面（纯音频不识别）';
      syncPanel();
      return Promise.resolve({ ok:false, error:'no-video' });
    }
    S.curKey = src.key; S.curFp = src.fp; S.curId = src.id;
    S.curStatus = 'detecting'; S.curSource = ''; S.curError = '';
    syncPanel();
    return runDetect(src, !!force).then(function(res){ syncPanel(); return res; });
  }
  function useCache(key, fp){
    var id = cacheIdOf(key, fp);
    var e = cacheGet(id);
    if (!e) return { hit:false, id:id };
    S.curKey = String(key || ''); S.curFp = String(fp || ''); S.curId = id;
    S.curStatus = 'cached'; S.curSource = 'cache'; S.curError = '';
    S.lastFeature = e.features; S.lastPreset = e.preset;
    S.stats.cacheHits++;
    applyPreset(e.preset, { source:'cache', key:key, fp:fp });
    syncPanel();
    return { hit:true, id:id, preset:e.preset };
  }
  function feedFeatures(raw, opts){
    opts = opts || {};
    var ft = normalizeFeatures(raw);
    var key = opts.key != null ? String(opts.key) : (currentSource().key || curKeySafe());
    var fp = opts.fp != null ? String(opts.fp) : ((currentSource() && currentSource().fp) || computeFp(key, pickVideo()));
    if (!fp) fp = 'mock-fp';
    var id = cacheIdOf(key, fp);
    var preset = presetFromFeatures(ft, { autoHideLyric: prefs.autoHideLyric });
    if (!preset.valid) return { ok:false, error:'no-features' };
    var entry = { id:id, key:key, fp:fp, ts:Date.now(), pv:PRESET_VERSION, features:compactFeatures(ft), preset:preset };
    cachePut(id, entry);
    S.stats.detected++;
    S.lastFeature = ft; S.lastPreset = preset;
    S.curKey = key; S.curFp = fp; S.curId = id;
    S.curStatus = 'ok'; S.curSource = opts.source || 'mock'; S.curError = '';
    var applied = applyPreset(preset, { source: opts.source || 'mock', key: key, fp: fp });
    syncPanel();
    return { ok:true, id:id, key:key, fp:fp, preset:preset, applied:applied };
  }

  /* ============================ 轮询（只在曲目/视频变化时触发；无 rAF） ============================ */
  function reapplyCoverIfNeeded(){
    var st = stageEl(); if (!st || !st.classList.contains('on')) return;
    if (!S.coverPlan) return;
    if (S.coverMode === 'default' || S.coverMode === 'hide') return;
    var sr = readStageRect(st);
    var prev = S.coverTf && S.coverTf.sr;
    if (!prev || prev.w !== Math.round(sr.width) || prev.h !== Math.round(sr.height)){
      if (D.cover.on) applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:true, silent:true });
      else applyCoverPlan(S.coverPlan, { manual:false, noAnim:true, silent:true });
    }
  }
  function tick(){
    try{
      if (S.pauseTick) return;
      ensureStageSoft();
      ensureEntries();
      if (S.panelOpen) syncPanel();
      ensureStageObserver();
      if (!prefs.enabled) return;
      var src = currentSource();
      if (!src || !src.fp){
        if (S.curStatus !== 'no-video' && S.curStatus !== 'idle'){ S.curStatus = 'no-video'; }
        if (S.curId){ S.curId = ''; S.curFp = ''; S.curKey = src ? src.key : ''; }
        return;
      }
      if (src.id === S.curId){ reapplyCoverIfNeeded(); return; }
      S.curKey = src.key; S.curFp = src.fp; S.curId = src.id; S.curError = '';
      var hit = cacheGet(src.id);
      if (hit){ useCache(src.key, src.fp); return; }
      S.curStatus = 'detecting'; S.curSource = 'pending'; S.curError = '';
      syncPanel();
      runDetect(src, false).then(function(){ syncPanel(); });
    }catch(e){ S.stats.errors++; logErr(e); }
  }
  function onDetectJson(j){
    try{
      if (!j || j.ok === false || (!j.region && !j.embedded)) return;
      var pend = S.pending;
      if (pend && !pend.got && pend.id){
        pend.got = true;
        handleDetected(j, pend.key, pend.fp, 'w4-snoop');
        return;
      }
      var src = currentSource();
      if (!src || !src.id) return;
      if (cacheGet(src.id)) return; // 已有缓存：不重复计算
      handleDetected(j, src.key, src.fp, 'snoop');
    }catch(e){ S.stats.errors++; logErr(e); }
  }
  // 监听 W4 的检测请求响应（复用同一请求，避免重复抓帧 / 重复 CPU 分析）
  try{
    if (typeof window.fetch === 'function'){
      var _w15eFetch = window.fetch;
      window.fetch = function(input, init){
        var url = '', method = 'GET';
        try{ url = String((input && input.url) || input || ''); }catch(e){}
        try{ method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase(); }catch(e){}
        var pr = _w15eFetch.apply(this, arguments);
        if (method === 'POST' && url.indexOf(API) >= 0 && pr && typeof pr.then === 'function'){
          try{
            pr.then(function(resp){
              try{
                if (resp && resp.ok && typeof resp.clone === 'function'){
                  resp.clone().json().then(function(j){ try{ onDetectJson(j); }catch(e){} }).catch(function(){});
                }
              }catch(e){}
            }).catch(function(){});
          }catch(e){}
        }
        return pr;
      };
    }
  }catch(e){}

  /* ============================ 统一特效总控面板 ============================ */
  function panelHtml(){
    var stageOpts = '<option value="off">关闭（无舞台 / 环形特效）</option>'
      + '<optgroup label="WebGL 舞台视觉特效"><option value="gl_nebula">WebGL · 星云迷幻</option><option value="gl_tunnel">WebGL · 星环隧道</option><option value="gl_prism_ring">WebGL · 霓虹星环</option><option value="gl_aurora">WebGL · 极光波海</option></optgroup>'
      + '<optgroup label="2D 舞台 / 环形律动特效 · 雷罚战曲 · 节拍史诗（新增）"><option value="raiden_storm">雷罚 · 紫电战曲</option></optgroup>'
      + '<optgroup label="环形律动 · 贴封面节拍光环"><option value="mc_ring">节拍光环 · 经典光柱</option><option value="ncs_neon">霓虹圆环 · 纯净光刃</option><option value="orbit_burst">星环绽放 · 粒子轨道</option><option value="ncs_prism">锐利星环 · 刻度光环</option><option value="luma_squircle">圆角方环 · 流光边框</option><option value="luma_web">细密经纬 · 蛛网光环</option><option value="spiral_tower">盘旋声波 · 螺旋环塔</option><option value="v1_ripple_orbs">同心涟漪 · 波纹圆池</option><option value="v2_needles">圆盘光针 · 放射刻度</option></optgroup>'
      + '<optgroup label="频谱波形 · 随歌起伏"><option value="wmp_bars_waves">条形波形 · 经典均衡柱</option><option value="avee_mirror">镜像频谱 · 双侧律动</option><option value="audio_smooth">极光声波 · 平滑曲线</option><option value="v2_ridge">声波山脊 · 平行竖线</option><option value="v1_mirror_wave">镜像山形波群 · 紫色底</option><option value="terrain_gold">频谱山脉 · 暖金</option><option value="terrain_cyan">频谱山脉 · 冰蓝</option><option value="wmp_musical">彩虹谱带 · 音乐色彩</option></optgroup>'
      + '<optgroup label="能量粒子 · 光效爆发"><option value="wmp_battery">弹跳光球 · 电池网格</option><option value="v2_fountain">金色喷泉 · 粒子能量塔</option><option value="v2_beams">放射激光 · 透视光箭</option><option value="gpt_holo_core">全息能量核 · 3D 粒子球</option><option value="gpt_silk_swarm">流光丝缎 · 粒子群</option><option value="v1_boids_trail">彗星粒子 · 拖尾星轨</option><option value="v1_fuzz_green">绒毛光球 · 荧光绿</option><option value="v1_fuzz_gold">绒毛光球 · 暖金黄</option><option value="v2_smoke">冰蓝烟雾 · 丝线团</option><option value="luma_ice">流光球 · 冰蓝</option><option value="luma_cyan">流光球 · 青碧</option><option value="luma_violet">流光球 · 星紫</option></optgroup>'
      + '<optgroup label="流光丝带 · 极光隧道"><option value="wmp_aurora">极光丝带 · 3D 扭转</option><option value="wmp_dusk">暮色软管 · 发光管流</option><option value="wmp_spirit">精灵光丝 · 花环</option><option value="wmp_ambience">幻彩液态 · 云涡</option><option value="v1_ribbon_tunnel">光绸隧道 · 蓝绿汇聚</option><option value="gpt_iris_fluid">虹彩等离子 · 流光幕</option><option value="gpt_ribbon_warp">赛博星门 · 穿越飞掠</option><option value="web_cyan">丝网漏斗 · 冰青</option><option value="web_amber">丝网漏斗 · 琥珀金</option></optgroup>'
      + '<optgroup label="万花筒 · 对称几何"><option value="v1_kaleido">六瓣万花筒 · 折叠流体</option><option value="v1_kaleido6">八瓣旋镜 · 对称万花筒</option><option value="wmp_kaleido_fb">万花筒 · 幻彩反馈</option><option value="wmp_alchemy">炼金棱镜 · 3D 旋转万花筒</option><option value="wmp_hypnotic">催眠螺旋 · 涡带</option><option value="v1_mesh_3d">3D 经纬网格 · 扭转</option><option value="v1_prism_butterfly">棱镜蝶翼 · 对称彩纹</option><option value="wmp_mystify">魔幻水母 · 霓虹多边形</option></optgroup>';
    return '<div class="w15-head">'
      + '<strong>🎛 全屏特效总控</strong>'
      + '<span class="w15-sub" id="bmW15eHeadSub">自动画面方案 + 舞台 / 环形 / 背景 / 歌词 / 封面外框统一入口</span>'
      + '<span class="w15-badge" id="bmW15eAutoBadge">自动方案：开</span>'
      + '<button type="button" class="w15-x" id="bmW15eClose" title="收起特效总控（Esc）">×</button>'
      + '</div>'
      + '<div class="w15-tabs" role="tablist">'
      + '<button type="button" class="w15-tab on" data-w15-tab="auto">自动方案</button>'
      + '<button type="button" class="w15-tab" data-w15-tab="stage">舞台 / 环形</button>'
      + '<button type="button" class="w15-tab" data-w15-tab="bg">背景特效</button>'
      + '<button type="button" class="w15-tab" data-w15-tab="lyric">歌词</button>'
      + '<button type="button" class="w15-tab" data-w15-tab="cover">封面与外框</button>'
      + '</div>'
      + '<div class="w15-body">'
      /* ---- 自动方案 ---- */
      + '<section class="w15-pane on" data-w15-pane="auto">'
      +   '<div class="w15-card"><div class="w15-row" style="margin-top:0;gap:10px"><span class="w15-dot" id="bmW15eDot"></span><div class="w15-auto-status" id="bmW15eAutoStatus">等待播放视频</div><span class="w15-tag" id="bmW15eAutoSrcTag">空闲</span></div>'
      +     '<div class="w15-state" id="bmW15eFeatBox" style="margin-top:6px">尚无画面特征：播放带画面的视频后，会用纯 CPU（numpy + 缩略帧）分析硬字幕区域与内嵌唱片 / 人像 / 频谱 / 封面元素，严禁 OCR。</div></div>'
      +   '<div class="w15-card"><div class="w15-ct">综合显示方案 <span class="w15-tag" id="bmW15ePlanTag">预设 v1</span></div>'
      +     '<div class="w15-kvlist" id="bmW15ePlanSummary"><div class="w15-none">尚未生成方案：识别完成后自动套用并按视频缓存。</div></div>'
      +     '<div class="w15-tip" id="bmW15ePlanReasons"></div></div>'
      +   '<div class="w15-card"><div class="w15-ct">手动覆盖（优先于自动方案）<span class="w15-tag off" id="bmW15eManualTag">全部跟随自动</span></div>'
      +     '<div class="w15-chips" id="bmW15eManualChips"><span class="w15-none">当前没有任何手动覆盖：自动方案可自由调整每一项。</span></div></div>'
      +   '<div class="w15-card" style="margin-top:auto"><div class="w15-actions-row">'
      +     '<label class="w15-ck"><input type="checkbox" id="bmW15eAutoOn" checked> 启用自动画面方案（按视频自动套用并缓存）</label>'
      +     '<span class="w15-state" id="bmW15eCacheStat" style="flex:1;min-width:120px;text-align:right">缓存 0 个视频</span>'
      +     '<button type="button" class="w15-btn ghost" id="bmW15eRedetect">重新识别</button>'
      +     '<button type="button" class="w15-btn ghost" id="bmW15eClearCache">清缓存并重检</button>'
      +     '<button type="button" class="w15-btn pink" id="bmW15eResetAll">恢复自动（清除手动）</button>'
      +   '</div></div>'
      + '</section>'
      /* ---- 舞台 / 环形 ---- */
      + '<section class="w15-pane" data-w15-pane="stage">'
      +   '<div class="w15-grid2">'
      +     '<div class="w15-card"><div class="w15-ct">舞台 / 环形特效 <span class="w15-tag" id="bmW15eStageTag">自动</span></div>'
      +       '<div class="w15-row" style="margin-top:0"><span>特效款式</span><select class="w15-sel" id="bmW15eStageSel">' + stageOpts + '</select></div>'
      +       '<div class="w15-row"><span>律动长度</span><input type="range" id="bmW15eRingLen" min="12" max="90" step="1" value="36"><b id="bmW15eRingLenV">36</b></div>'
      +       '<div class="w15-tip">一个选择同时控制全屏舞台的环形 / 律动特效与首页封面外沿律动（2D 与 WebGL 共用同一引擎），原来分散在 4 个下拉里的重复入口已收敛到这里。</div>'
      +     '</div>'
      +     '<div class="w15-card"><div class="w15-ct">舞台背景与衬底 <span class="w15-tag" id="bmW15eStageBgTag">自动</span></div>'
      +       '<div class="w15-row" style="margin-top:0"><span>舞台背景来源</span><select class="w15-sel" id="bmW15eStageBgSel"><option value="solid">主题渐变</option><option value="mvblur">毛玻璃 MV</option><option value="mv">清晰 MV</option></select></div>'
      +       '<div class="w15-row"><span>特效衬底</span><select class="w15-sel" id="bmW15eBackdropSel"><option value="clear">透明无底</option><option value="glass">毛玻璃衬底</option><option value="dim">深色衬底</option></select></div>'
      +       '<div class="w15-tip">「毛玻璃 MV / 清晰 MV」决定全屏舞台后面放什么；「特效衬底」决定特效层下面是否垫玻璃 / 深色。</div>'
      +     '</div>'
      +   '</div>'
      +   '<div class="w15-card w15-state-card"><span class="w15-state" id="bmW15eStageState">—</span><button type="button" class="w15-mini" data-w15-reset="ring">舞台 / 环形恢复自动</button><button type="button" class="w15-mini" data-w15-reset="ringLen">律动长度恢复自动</button></div>'
      +   '<div class="w15-card"><div class="w15-ct">预览</div><div class="w15-tip" style="margin-top:0">切换特效时，全屏舞台的环形 / 背景画布会以统一的 360ms 缓进缓出（淡入 + 微微放大）过渡；关闭动效总开关后自动不做动画，也不新增任何常驻 rAF。</div></div>'
      + '</section>'
      /* ---- 背景特效 ---- */
      + '<section class="w15-pane" data-w15-pane="bg">'
      +   '<div class="w15-card"><div class="w15-ct">背景特效（首页背景与全屏舞台共用，唯一调节入口）<span class="w15-tag" id="bmW15eBgTag">自动</span></div>'
      +     '<div class="w15-row" style="margin-top:0"><span>背景特效</span><button type="button" class="w15-btn on" id="bmW15eBgOn">开启中</button><span class="w15-tip" style="margin:0;flex:1">原来的「背景特效款式」在舞台工具条和外观面板各有一个框，现已合并为下面这一个。</span></div>'
      +     '<div class="w15-row"><span>特效款式</span><select class="w15-sel" id="bmW15eBgSel"></select></div>'
      +     '<div class="w15-row"><span>不透明度</span><input type="range" id="bmW15eBgAlpha" min="10" max="100" step="1" value="62"><b id="bmW15eBgAlphaV">62%</b></div>'
      +     '<div class="w15-row"><span>MV 融合方式</span><select class="w15-sel" id="bmW15eBgBlend"><option value="screen">滤色（screen，推荐）</option><option value="lighten">变亮融合（只保留比 MV 亮的流光）</option><option value="overlay">柔光融合（强化 MV 明暗层次）</option><option value="difference">反色差值（特效处 MV 反色）</option><option value="exclusion">柔和反色</option><option value="normal">普通透明（不反色不滤色）</option></select></div>'
      +   '</div>'
      +   '<div class="w15-card w15-state-card"><span class="w15-state" id="bmW15eBgState">—</span><button type="button" class="w15-mini" data-w15-reset="bgfx">背景特效恢复自动</button><button type="button" class="w15-mini" data-w15-reset="stageBg">舞台背景恢复自动</button></div>'
      +   '<div class="w15-tip">背景特效开启后与「舞台 / 环形特效」是两条独立通道；若选了同一类环形款式，引擎会自动去重只保留一条圆环，避免重复叠加。</div>'
      + '</section>'
      /* ---- 歌词 ---- */
      + '<section class="w15-pane" data-w15-pane="lyric">'
      +   '<div class="w15-grid2">'
      +     '<div class="w15-card"><div class="w15-ct">程序歌词显隐（手动优先）<span class="w15-tag" id="bmW15eLyricTag">自动</span></div>'
      +       '<div class="w15-row" style="margin-top:0"><span>程序歌词</span><span class="w15-seg" id="bmW15eLyricSeg">'
      +         '<button type="button" data-w15-lyric="auto">跟随自动</button><button type="button" data-w15-lyric="show">强制显示</button><button type="button" data-w15-lyric="hide">强制隐藏</button></span></div>'
      +       '<div class="w15-row"><span>自动隐藏</span><label class="w15-ck"><input type="checkbox" id="bmW15eAutoHideLyric" checked> 画面自带歌词 / 字幕时自动隐藏程序歌词</label></div>'
      +       '<div class="w15-actions-row" style="margin-top:8px"><button type="button" class="w15-btn pink" id="bmW15eKeepLyric">强制保持歌词打开</button><span class="w15-tip" style="margin:0;flex:1">点一下即记为手动：之后自动方案不再关闭程序歌词。作用范围为叠加在 MV 上的全屏 / 屏保 / 壁纸程序歌词；首页歌词卡与 K 歌歌词仍由各自开关控制。</span></div>'
      +     '</div>'
      +     '<div class="w15-card"><div class="w15-ct">歌词切句动效 <span class="w15-tag" id="bmW15eLyricAnimTag">自动</span></div>'
      +       '<div class="w15-row" style="margin-top:0"><span>换句动效</span><select class="w15-sel" id="bmW15eLyricAnimSel"></select></div>'
      +       '<div class="w15-tip">全界面统一：主界面歌词、全屏舞台、K 歌弹窗、桌面壁纸同步生效。更细的字号 / 颜色 / 位置仍在「歌词设置」面板（悬停歌词 → 歌词设置）。</div>'
      +     '</div>'
      +   '</div>'
      +   '<div class="w15-card w15-state-card"><span class="w15-state" id="bmW15eLyricState">—</span><button type="button" class="w15-mini" data-w15-reset="lyric">歌词显隐恢复自动</button><button type="button" class="w15-mini" data-w15-reset="lyricAnim">切句动效恢复自动</button></div>'
      + '</section>'
      /* ---- 封面与外框 ---- */
      + '<section class="w15-pane" data-w15-pane="cover">'
      +   '<div class="w15-card"><div class="w15-ct">封面外框特效 <span class="w15-tag" id="bmW15eCoverFrameTag">自动</span></div>'
      +     '<div class="w15-row" style="margin-top:0"><span>外框样式</span><select class="w15-sel" id="bmW15eCoverFrameSel"><option value="plain">纯封面方形</option><option value="vinyl">黑胶唱片（圆形外框）</option><option value="cd">CD 镜面（圆环外框）</option><option value="off">不显示封面</option></select></div>'
      +     '<div class="w15-tip">「封面外沿 / 外圈律动」与舞台环形特效共用同一引擎（在「舞台 / 环形」页选择）；这里统一选择外框造型与是否显示封面。</div></div>'
      +   '<div class="w15-card"><div class="w15-ct">封面显示 / 大小 / 位置（手动设置强制覆盖自动避让与自动隐藏）<span class="w15-tag" id="bmW15eCoverTag">自动</span></div>'
      +     '<div class="w15-row" style="margin-top:0"><span>显示封面</span><label class="w15-ck"><input type="checkbox" id="bmW15eCoverShow" checked> 在全屏 / 屏保显示封面</label><button type="button" class="w15-mini" data-w15-reset="cover">封面恢复自动</button></div>'
      +     '<div class="w15-grid3" style="margin-top:8px">'
      +       '<div class="w15-row" style="margin-top:0"><span>大小</span><input type="range" id="bmW15eCoverSize" min="8" max="60" step="1" value="24"><b id="bmW15eCoverSizeV">24%</b></div>'
      +       '<div class="w15-row" style="margin-top:0"><span>横向位置</span><input type="range" id="bmW15eCoverX" min="0" max="100" step="1" value="3"><b id="bmW15eCoverXV">3%</b></div>'
      +       '<div class="w15-row" style="margin-top:0"><span>纵向位置</span><input type="range" id="bmW15eCoverY" min="0" max="100" step="1" value="72"><b id="bmW15eCoverYV">72%</b></div>'
      +     '</div>'
      +     '<div class="w15-cvpresets"><button type="button" class="w15-mini" data-w15-cvpreset="tl">左上</button><button type="button" class="w15-mini" data-w15-cvpreset="tr">右上</button><button type="button" class="w15-mini" data-w15-cvpreset="bl">左下</button><button type="button" class="w15-mini" data-w15-cvpreset="br">右下</button><button type="button" class="w15-mini" data-w15-cvpreset="center">居中</button><button type="button" class="w15-mini" data-w15-cvpreset="avoid">贴字幕避让位</button></div>'
      +   '</div>'
      +   '<div class="w15-card w15-state-card"><span class="w15-state" id="bmW15eCoverState">—</span></div>'
      + '</section>'
      + '</div>'
      + '<div class="w15-foot"><span class="w15-tip" id="bmW15eFootTip">所有改动即时生效并写入本地；手动设置后自动方案不再覆盖该项。动效统一缓进缓出，无常驻 rAF。</span>'
      +   '<div class="w15-actions-row"><button type="button" class="w15-btn ghost" id="bmW15eFootReset">恢复自动方案</button><button type="button" class="w15-btn" id="bmW15eFootClose">关闭</button></div></div>';
  }

  function buildPanel(){
    if ($('bmW15ePanel')) return $('bmW15ePanel');
    var p = document.createElement('div');
    p.id = 'bmW15ePanel';
    p.className = 'bm-w15e-panel';
    p.setAttribute('role', 'dialog');
    p.setAttribute('aria-label', '全屏特效总控');
    p.setAttribute('aria-hidden', 'true');
    p.innerHTML = panelHtml();
    document.body.appendChild(p);
    ['click', 'pointerdown', 'mousedown', 'dblclick'].forEach(function(ev){
      p.addEventListener(ev, function(e){ e.stopPropagation(); });
    });
    p.addEventListener('change', onPanelChange);
    p.addEventListener('input', onPanelInput);
    p.addEventListener('click', onPanelClick);
    p.addEventListener('keydown', function(e){ if (e.key === 'Escape'){ e.stopPropagation(); closePanel(); } });
    return p;
  }
  function refreshPanelOptions(){
    // 舞台下拉：保持默认选项，若页面特效列表里有更多选项可保留（当前已覆盖常用 2D / WebGL）
    var bgSel = $('bmW15eBgSel');
    if (bgSel && !bgSel.getAttribute('data-built')){
      var src = $('fxBgArtSel');
      var html = '';
      var seen = {};
      if (src && src.options && src.options.length){
        Array.prototype.forEach.call(src.options, function(o){
          if (!o.value || o.value === 'off' || seen[o.value]) return;
          seen[o.value] = 1;
          html += '<option value="' + esc(o.value) + '">' + esc(o.textContent || o.value) + '</option>';
        });
      }
      if (!html){
        Object.keys(BG_NAMES_FALLBACK).forEach(function(k){ html += '<option value="' + esc(k) + '">' + esc(BG_NAMES_FALLBACK[k]) + '</option>'; });
      }
      bgSel.innerHTML = html;
      bgSel.setAttribute('data-built', '1');
    }
    var laSel = $('bmW15eLyricAnimSel');
    if (laSel && !laSel.getAttribute('data-built')){
      var lsrc = $('selFxLyricAnim') || $('fltAnim');
      var h2 = '', seen2 = {};
      if (lsrc && lsrc.options && lsrc.options.length > 1){
        Array.prototype.forEach.call(lsrc.options, function(o){
          if (!o.value || seen2[o.value]) return;
          seen2[o.value] = 1;
          h2 += '<option value="' + esc(o.value) + '">' + esc(o.textContent || o.value) + '</option>';
        });
      }
      if (!h2) LYRIC_ANIM_FALLBACK.forEach(function(it){ h2 += '<option value="' + esc(it[0]) + '">' + esc(it[1]) + '</option>'; });
      laSel.innerHTML = h2;
      laSel.setAttribute('data-built', '1');
    }
    // 补全舞台下拉里页面已有的 2D 款式（如 W2 新增的 w2_light_rings）
    var stSel = $('bmW15eStageSel');
    if (stSel){
      var exist = {};
      Array.prototype.forEach.call(stSel.options, function(o){ exist[o.value] = 1; });
      var p2d = $('fxStageArtSel');
      if (p2d && p2d.options && p2d.options.length){
        var grp = stSel.querySelector('optgroup[label^="2D 舞台"]');
        Array.prototype.forEach.call(p2d.options, function(o){
          if (!o.value || o.value === 'off' || exist[o.value] || !o.value) return;
          if (STAGE_NAMES[o.value]) return;
          exist[o.value] = 1;
          if (grp){ var op = document.createElement('option'); op.value = o.value; op.textContent = o.textContent || o.value; grp.appendChild(op); }
        });
      }
    }
  }

  /* ---- 面板事件 ---- */
  function stopEv(e){ try{ e.stopPropagation(); }catch(_e){} }
  function onPanelClick(e){
    var t = e.target;
    if (!t || !t.closest) return;
    var tabBtn = t.closest('[data-w15-tab]');
    if (tabBtn){ stopEv(e); switchTab(tabBtn.getAttribute('data-w15-tab')); return; }
    if (t.closest('#bmW15eClose') || t.closest('#bmW15eFootClose')){ stopEv(e); closePanel(); return; }
    var rst = t.closest('[data-w15-reset]');
    if (rst){
      stopEv(e);
      var part = rst.getAttribute('data-w15-reset');
      resetManual(part);
      if (S.lastPreset && S.lastPreset.valid){
        applyPreset(S.lastPreset, { source:'reset-auto', key:S.curKey, fp:S.curFp });
      } else { syncPanel(); }
      toastSafe('已恢复自动：' + (PART_TEXT[part] || part));
      return;
    }
    if (t.closest('#bmW15eFootReset') || t.closest('#bmW15eResetAll')){
      stopEv(e);
      resetAllManual();
      toastSafe('已清除全部手动覆盖，恢复自动画面方案');
      return;
    }
    if (t.closest('#bmW15eRedetect')){
      stopEv(e);
      toastSafe('正在重新识别画面特征（纯 CPU，无 OCR）…', 1500);
      detectNow(false);
      return;
    }
    if (t.closest('#bmW15eClearCache')){
      stopEv(e);
      clearCacheAndRedetect();
      return;
    }
    if (t.closest('#bmW15eKeepLyric')){
      stopEv(e);
      setManual('lyric', { hide:false });
      applyLyricHide(false);
      animateLyricSwap();
      syncPanel();
      toastSafe('已强制保持程序歌词打开（自动方案不再关闭歌词）', 2000);
      return;
    }
    var lseg = t.closest('[data-w15-lyric]');
    if (lseg){
      stopEv(e);
      var v = lseg.getAttribute('data-w15-lyric');
      if (v === 'auto'){
        resetManual('lyric');
        if (S.lastPreset && S.lastPreset.valid){ var hide = !!(S.lastPreset.lyric && S.lastPreset.lyric.hide) && !!prefs.autoHideLyric; applyLyricHide(hide); }
        toastSafe('歌词显隐：跟随自动方案');
      } else {
        var h = (v === 'hide');
        setManual('lyric', { hide:h });
        applyLyricHide(h);
        animateLyricSwap();
        toastSafe(h ? '歌词：手动强制隐藏（自动方案不再改动）' : '歌词：手动强制显示（自动方案不再改动）');
      }
      syncPanel();
      return;
    }
    var cvp = t.closest('[data-w15-cvpreset]');
    if (cvp){
      stopEv(e);
      var name = cvp.getAttribute('data-w15-cvpreset');
      var pos;
      if (name === 'avoid'){
        pos = null;
        if (S.lastPreset && S.lastPreset.valid && S.lastPreset.cover && S.lastPreset.cover.mode !== 'default' && S.lastPreset.cover.mode !== 'hide'){
          pos = { left: S.lastPreset.cover.left, top: S.lastPreset.cover.top, size: S.lastPreset.cover.size };
        }
        if (!pos){
          var z = (S.lastFeature && S.lastFeature.region && S.lastFeature.region.zone) || 'bottom';
          var st = stageEl(); var sr = readStageRect(st);
          var p0 = coverCornerForZone(z, sr.height / Math.max(1, sr.width), D.cover.size || 0.24);
          pos = { left: p0.left, top: p0.top, size: p0.size };
        }
      } else {
        pos = coverPresetPos(name);
      }
      setManual('cover', { show:true, x: pos.left, y: pos.top, size: pos.size });
      applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:false });
      syncPanel();
      toastSafe('封面已手动定位（自动方案不再移动封面）');
      return;
    }
    if (t.closest('#bmW15eBgOn')){
      stopEv(e);
      var next = !D.bgfx.enabled;
      setManual('bgfx', { enabled: next });
      applyBgFx(D.bgfx);
      animateFxSwap();
      syncPanel();
      toastSafe(next ? '背景特效：手动开启' : '背景特效：手动关闭');
      return;
    }
  }
  function onPanelChange(e){
    var t = e.target; if (!t || !t.id) return;
    stopEv(e);
    if (t.id === 'bmW15eAutoOn'){
      prefs.enabled = !!t.checked; savePrefs();
      if (prefs.enabled){ S.curId = ''; S.curFp = ''; }
      syncPanel();
      return;
    }
    if (t.id === 'bmW15eStageSel'){
      setManual('ring', { value: t.value });
      applyStage(t.value);
      animateFxSwap(); syncPanel();
      return;
    }
    if (t.id === 'bmW15eStageBgSel'){
      setManual('stageBg', { value: t.value });
      applyStageBgSelect(t.value);
      animateFxSwap(); syncPanel();
      return;
    }
    if (t.id === 'bmW15eBackdropSel'){
      D.backdrop = D.backdrop || { on:false, value:'clear' };
      D.backdrop.on = true; D.backdrop.value = t.value; saveManual();
      applyBackdrop(t.value); syncPanel();
      return;
    }
    if (t.id === 'bmW15eBgSel'){
      setManual('bgfx', { style: t.value, enabled: true });
      applyBgFx(D.bgfx);
      animateFxSwap(); syncPanel();
      return;
    }
    if (t.id === 'bmW15eBgBlend'){
      setManual('bgfx', { blend: t.value });
      applyBgFx(D.bgfx); syncPanel();
      return;
    }
    if (t.id === 'bmW15eAutoHideLyric'){
      prefs.autoHideLyric = !!t.checked; savePrefs();
      if (S.lastFeature && !D.lyric.on){
        // 按新开关重新推导当前方案的歌词部分
        var p = presetFromFeatures(S.lastFeature, { autoHideLyric: prefs.autoHideLyric });
        if (p && p.valid){ S.lastPreset = p; applyLyricHide(!!(p.lyric && p.lyric.hide) && !!prefs.autoHideLyric); animateLyricSwap(); }
      }
      syncPanel();
      return;
    }
    if (t.id === 'bmW15eLyricAnimSel'){
      setManual('lyricAnim', { value: t.value });
      applyLyricAnim(t.value);
      animateLyricSwap(); syncPanel();
      return;
    }
    if (t.id === 'bmW15eCoverFrameSel'){
      var v = t.value;
      if (v === 'off') setManual('coverFrame', { show:false, style:'plain' });
      else setManual('coverFrame', { show:true, style: v });
      applyCoverFrame(D.coverFrame);
      animateFxSwap(); syncPanel();
      return;
    }
    if (t.id === 'bmW15eCoverShow'){
      setManual('cover', { show: !!t.checked });
      applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:false });
      syncPanel();
      return;
    }
  }
  function onPanelInput(e){
    var t = e.target; if (!t || !t.id) return;
    if (t.id === 'bmW15eRingLen'){
      var n = Math.round(clamp(t.value, 12, 90));
      var lab = $('bmW15eRingLenV'); if (lab) lab.textContent = String(n);
      setManual('ringLen', { value: n });
      applyRingLen(n);
      return;
    }
    if (t.id === 'bmW15eBgAlpha'){
      var a = Math.round(clamp(t.value, 10, 100));
      var la = $('bmW15eBgAlphaV'); if (la) la.textContent = a + '%';
      setManual('bgfx', { alpha: a });
      applyBgFx(D.bgfx);
      return;
    }
    if (t.id === 'bmW15eCoverSize'){
      var s = Math.round(clamp(t.value, 8, 60));
      var ls = $('bmW15eCoverSizeV'); if (ls) ls.textContent = s + '%';
      setManual('cover', { size: s / 100 });
      applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:true, silent:true });
      return;
    }
    if (t.id === 'bmW15eCoverX'){
      var x = Math.round(clamp(t.value, 0, 100));
      var lx = $('bmW15eCoverXV'); if (lx) lx.textContent = x + '%';
      setManual('cover', { x: x / 100 });
      applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:true, silent:true });
      return;
    }
    if (t.id === 'bmW15eCoverY'){
      var y = Math.round(clamp(t.value, 0, 100));
      var ly = $('bmW15eCoverYV'); if (ly) ly.textContent = y + '%';
      setManual('cover', { y: y / 100 });
      applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:true, silent:true });
      return;
    }
  }
  function coverPresetPos(name){
    var st = stageEl(); var sr = readStageRect(st);
    var aspect = sr.height / Math.max(1, sr.width);
    var size = clamp((D.cover && D.cover.size) || 0.24, 0.08, 0.6);
    var hN = size / Math.max(0.2, aspect);   // aspect = 舞台高/宽；封面高度占画面高的比例 = size / aspect
    var g = 0.032, mTop = 0.12;
    var o = { size: size, left: g, top: mTop };
    if (name === 'tl'){ o.left = g; o.top = mTop; }
    else if (name === 'tr'){ o.left = 1 - size - g; o.top = mTop; }
    else if (name === 'bl'){ o.left = g; o.top = Math.max(0.05, 1 - hN - 0.08); }
    else if (name === 'br'){ o.left = 1 - size - g; o.top = Math.max(0.05, 1 - hN - 0.08); }
    else if (name === 'center'){ o.left = Math.max(0.01, (1 - size) / 2); o.top = Math.max(0.08, Math.min(0.42, 0.5 - hN / 2)); }
    o.left = clamp(o.left, 0.008, Math.max(0.008, 1 - size - 0.008));
    o.top = clamp(o.top, 0.02, Math.max(0.02, 1 - hN - 0.02));
    return o;
  }
  function switchTab(tab){
    S.tab = tab || 'auto';
    var p = $('bmW15ePanel'); if (!p) return;
    p.querySelectorAll('[data-w15-tab]').forEach(function(b){ b.classList.toggle('on', b.getAttribute('data-w15-tab') === S.tab); });
    p.querySelectorAll('[data-w15-pane]').forEach(function(s){ s.classList.toggle('on', s.getAttribute('data-w15-pane') === S.tab); });
    syncPanel();
  }

  /* ---- 面板同步 ---- */
  var _syncBusy = false;
  function setSelectVal(sel, v){
    if (!sel) return;
    var s = String(v == null ? '' : v);
    var found = false;
    for (var i = 0; i < sel.options.length; i++){ if (sel.options[i].value === s){ found = true; break; } }
    if (!found && sel.options.length){ s = sel.options[0].value; }
    if (sel.value !== s) sel.value = s;
  }
  function tagEl(id, mode, text){
    var el = $(id); if (!el) return;
    el.classList.remove('man', 'off');
    if (mode === 'manual') el.classList.add('man');
    else if (mode === 'off') el.classList.add('off');
    if (text) el.textContent = text;
  }
  function summarizePreset(p){
    if (!p || !p.valid) return [];
    var rows = [];
    rows.push(['舞台 / 环形', stageLabel(p.stage)]);
    rows.push(['舞台背景', STAGE_BG_TEXT[p.stageBg] || p.stageBg || '—']);
    rows.push(['背景特效', (p.bgfx && p.bgfx.on) ? (bgLabel(p.bgfx.style) + ' · ' + (p.bgfx.alpha || 60) + '%') : '关闭']);
    rows.push(['歌词', p.lyric && p.lyric.hide ? '自动隐藏程序歌词（画面自带字幕）' : ('显示 · 切句 ' + (LYRIC_ANIM_TEXT[p.lyric && p.lyric.anim] || (p.lyric && p.lyric.anim) || 'fade'))]);
    rows.push(['封面外框', p.coverFrame && p.coverFrame.on === false ? '不显示封面' : ('样式：' + (COVER_STYLE_TEXT[p.coverFrame && p.coverFrame.style] || '纯封面方形'))]);
    var cv = p.cover || {};
    var cvTxt;
    if (cv.show === false || cv.mode === 'hide') cvTxt = '自动隐藏（画面已有内嵌元素）';
    else if (cv.mode === 'default') cvTxt = '居中默认';
    else {
      var where = cv.mode === 'corner' ? '角落小封面' : (cv.align === 'right' ? '右侧避让' : (cv.align === 'center' ? '居中避让' : '左侧避让'));
      cvTxt = where + ' · 约 ' + Math.round(num(cv.size, 0.24) * 100) + '% 画面宽';
    }
    rows.push(['封面避让 / 显示', cvTxt]);
    rows.push(['律动长度', String(p.ringLen != null ? p.ringLen : 36)]);
    rows.push(['识别依据', p.label || '—']);
    return rows;
  }
  function statusText(){
    switch (S.curStatus){
      case 'detecting': return '正在按纯 CPU 画面特征识别（numpy 笔画 / 内嵌元素启发式，无 OCR）…';
      case 'ok': return '已按画面特征套用自动方案（来源：' + (S.curSource === 'w4-snoop' ? '画面识别（复用 W4 请求）' : S.curSource === 'own' ? '画面识别（本模块抓帧）' : S.curSource === 'redetect' ? '清缓存重检' : S.curSource === 'snoop' ? '画面识别响应' : S.curSource || '画面识别') + '）';
      case 'cached': return '命中本地缓存：同一视频直接套用预设方案，未重新分析';
      case 'timeout': return '识别超时，已保留当前设置（可点「重新识别」）';
      case 'error': return '识别失败：' + (S.curError || '未知错误') + '（已保留当前设置）';
      case 'nofeat': return '未取得可用画面特征（' + (S.curError || 'no-features') + '），保留当前设置';
      case 'no-video': return '当前没有可识别的视频画面（纯音频不识别，保留当前设置）';
      default: return '等待播放视频：识别后自动生成综合显示方案并按视频缓存';
    }
  }
  function manualChipsHtml(){
    var out = [];
    PARTS.forEach(function(part){
      if (!D[part] || !D[part].on) return;
      var val = '';
      if (part === 'ring') val = stageLabel(D.ring.value);
      else if (part === 'ringLen') val = D.ringLen.value + 'px';
      else if (part === 'bgfx') val = (D.bgfx.enabled ? bgLabel(D.bgfx.style) + ' · ' + D.bgfx.alpha + '%' : '关闭');
      else if (part === 'stageBg') val = STAGE_BG_TEXT[D.stageBg.value] || D.stageBg.value;
      else if (part === 'backdrop') val = BACKDROP_TEXT[D.backdrop.value] || D.backdrop.value;
      else if (part === 'coverFrame') val = D.coverFrame.show ? (COVER_STYLE_TEXT[D.coverFrame.style] || D.coverFrame.style) : '不显示封面';
      else if (part === 'lyric') val = D.lyric.hide ? '强制隐藏' : '强制显示';
      else if (part === 'lyricAnim') val = LYRIC_ANIM_TEXT[D.lyricAnim.value] || D.lyricAnim.value;
      else if (part === 'cover') val = (D.cover.show ? '显示 ' : '隐藏 ') + Math.round(D.cover.size * 100) + '% @ (' + Math.round(D.cover.x * 100) + '%, ' + Math.round(D.cover.y * 100) + '%)';
      out.push('<span class="w15-chip" data-w15-chip="' + esc(part) + '">' + esc(PART_TEXT[part] || part) + '：' + esc(val) + '<button type="button" data-w15-reset="' + esc(part) + '" title="恢复自动">×</button></span>');
    });
    return out.join('');
  }
  function syncPanel(){
    if (_syncBusy) return;
    var p = $('bmW15ePanel'); if (!p) return;
    _syncBusy = true;
    try{
      refreshPanelOptions();
      // 头部 / 状态
      var badge = $('bmW15eAutoBadge');
      if (badge){ badge.textContent = prefs.enabled ? '自动方案：开' : '自动方案：关'; badge.classList.toggle('off', !prefs.enabled); }
      var dot = $('bmW15eDot');
      if (dot){
        dot.className = 'w15-dot' + (S.curStatus === 'ok' || S.curStatus === 'cached' ? ' ok' : (S.curStatus === 'detecting' ? ' busy' : ((S.curStatus === 'error' || S.curStatus === 'timeout' || S.curStatus === 'nofeat' || S.curStatus === 'no-video') ? ' warn' : '')));
      }
      var ast = $('bmW15eAutoStatus'); if (ast) ast.textContent = statusText();
      var asrc = $('bmW15eAutoSrcTag');
      if (asrc){
        var stMap = { idle:'空闲', detecting:'识别中', ok:'已套用', cached:'缓存命中', timeout:'超时', error:'失败', nofeat:'无特征', 'no-video':'无视频' };
        var mt = stMap[S.curStatus] || S.curStatus;
        asrc.textContent = mt;
        asrc.classList.remove('man', 'off');
        if (S.curStatus === 'ok' || S.curStatus === 'cached') asrc.classList.add('man');
        if (S.curStatus === 'timeout' || S.curStatus === 'error' || S.curStatus === 'nofeat' || S.curStatus === 'no-video') asrc.classList.add('off');
      }
      var fb = $('bmW15eFeatBox');
      if (fb){
        var parts = [];
        if (S.curKey) parts.push('视频 key：' + S.curKey);
        if (S.curFp) parts.push('指纹：' + S.curFp);
        if (S.lastFeature) parts.push(featureText(S.lastFeature));
        if (!parts.length) parts.push('尚无画面特征：播放带画面的视频后，会用纯 CPU（numpy + 缩略帧）分析硬字幕区域与内嵌唱片 / 人像 / 频谱 / 封面元素，严禁 OCR。');
        fb.textContent = parts.join(' ｜ ');
      }
      var planBtn = $('bmW15ePlanTag');
      if (planBtn){ planBtn.textContent = S.lastPreset && S.lastPreset.label ? ('当前：' + S.lastPreset.label) : '预设 v' + PRESET_VERSION; planBtn.classList.toggle('off', !(S.lastPreset && S.lastPreset.valid)); planBtn.classList.toggle('man', !!(S.lastApply && S.lastApply.source === 'cache')); }
      var ps = $('bmW15ePlanSummary');
      if (ps){
        var rows = summarizePreset(S.lastPreset);
        ps.innerHTML = rows.length ? rows.map(function(r){ return '<div class="w15-kv"><i>' + esc(r[0]) + '</i><b title="' + esc(r[1]) + '">' + esc(r[1]) + '</b></div>'; }).join('') : '<div class="w15-none">尚未生成方案：识别完成后自动套用并按视频缓存。</div>';
      }
      var pr = $('bmW15ePlanReasons');
      if (pr){ pr.textContent = (S.lastPreset && S.lastPreset.reasons && S.lastPreset.reasons.length) ? ('推导依据：' + S.lastPreset.reasons.join('；')) : ''; }
      var chips = manualChipsHtml();
      var mc = $('bmW15eManualChips');
      if (mc) mc.innerHTML = chips || '<span class="w15-none">当前没有任何手动覆盖：自动方案可自由调整每一项。</span>';
      var nMan = PARTS.filter(function(x){ return D[x] && D[x].on; }).length;
      var mt2 = $('bmW15eManualTag');
      if (mt2){ mt2.textContent = nMan ? ('手动覆盖 ' + nMan + ' 项') : '全部跟随自动'; mt2.classList.toggle('man', nMan > 0); mt2.classList.toggle('off', !nMan); }
      var ao = $('bmW15eAutoOn'); if (ao && ao.checked !== !!prefs.enabled) ao.checked = !!prefs.enabled;
      var ah = $('bmW15eAutoHideLyric'); if (ah && ah.checked !== !!prefs.autoHideLyric) ah.checked = !!prefs.autoHideLyric;
      var cs = $('bmW15eCacheStat');
      if (cs){ cs.textContent = '缓存 ' + Object.keys(cacheRead()).length + ' 个视频 · 命中 ' + S.stats.cacheHits + ' 次 · 识别 ' + S.stats.detected + ' 次'; }

      // 舞台 / 环形
      var curStage = stageNow();
      var stShow = D.ring.on ? D.ring.value : curStage;
      var stSel = $('bmW15eStageSel'); setSelectVal(stSel, stShow);
      tagEl('bmW15eStageTag', D.ring.on ? 'manual' : 'auto', D.ring.on ? '手动' : '自动');
      var rl = D.ringLen.on ? D.ringLen.value : ringLenNow();
      var rEl = $('bmW15eRingLen'); if (rEl && document.activeElement !== rEl) rEl.value = String(Math.round(clamp(rl, 12, 90)));
      var rlab = $('bmW15eRingLenV'); if (rlab) rlab.textContent = String(Math.round(clamp(rl, 12, 90)));
      var bgShow = D.stageBg.on ? D.stageBg.value : stageBgNow();
      setSelectVal($('bmW15eStageBgSel'), bgShow);
      tagEl('bmW15eStageBgTag', D.stageBg.on ? 'manual' : 'auto', D.stageBg.on ? '手动' : '自动');
      var bdSel = $('bmW15eBackdropSel');
      if (bdSel){
        var bdVal = D.backdrop.on ? D.backdrop.value : backdropNow();
        if (bdSel.value !== bdVal) bdSel.value = bdVal;
      }
      var stageState = $('bmW15eStageState');
      if (stageState){
        stageState.innerHTML = '当前舞台 / 环形：<b>' + esc(stageLabel(stShow)) + '</b> · 律动长度 <b>' + Math.round(clamp(rl, 12, 90)) + 'px</b> · '
          + (D.ring.on ? '<span class="man">手动</span>' : '<span class="ok">自动</span>')
          + ' ｜ 首页封面外沿律动与全屏舞台共用这一套引擎';
      }

      // 背景特效
      var bgOn = D.bgfx.on ? !!D.bgfx.enabled : bgFxOnNow();
      var bgStyle = D.bgfx.on ? D.bgfx.style : bgStyleNow();
      var bgAlpha = D.bgfx.on ? D.bgfx.alpha : bgAlphaNow();
      var bgBlend = D.bgfx.on ? D.bgfx.blend : bgBlendNow();
      var bOn = $('bmW15eBgOn');
      if (bOn){ bOn.classList.toggle('on', bgOn); bOn.textContent = bgOn ? '开启中' : '已关闭'; }
      setSelectVal($('bmW15eBgSel'), bgStyle);
      var ba = $('bmW15eBgAlpha'); if (ba && document.activeElement !== ba) ba.value = String(Math.round(clamp(bgAlpha, 10, 100)));
      var bal = $('bmW15eBgAlphaV'); if (bal) bal.textContent = Math.round(clamp(bgAlpha, 10, 100)) + '%';
      setSelectVal($('bmW15eBgBlend'), bgBlend);
      tagEl('bmW15eBgTag', D.bgfx.on ? 'manual' : 'auto', D.bgfx.on ? '手动' : '自动');
      var bgState = $('bmW15eBgState');
      if (bgState){
        bgState.innerHTML = '当前背景特效：<b>' + (bgOn ? esc(bgLabel(bgStyle)) + ' · 不透明度 ' + Math.round(clamp(bgAlpha, 10, 100)) + '%' : '关闭') + '</b> · 舞台背景 <b>' + esc(STAGE_BG_TEXT[bgShow] || bgShow) + '</b> · '
          + (D.bgfx.on || D.stageBg.on ? '<span class="man">手动</span>' : '<span class="ok">自动</span>');
      }

      // 歌词
      var lh = lyricHiddenNow();
      var lmode = D.lyric.on ? (D.lyric.hide ? 'hide' : 'show') : 'auto';
      p.querySelectorAll('[data-w15-lyric]').forEach(function(b){ b.classList.toggle('on', b.getAttribute('data-w15-lyric') === lmode); });
      tagEl('bmW15eLyricTag', D.lyric.on ? 'manual' : 'auto', D.lyric.on ? (D.lyric.hide ? '手动隐藏' : '手动显示') : '自动');
      var laNow = lyricAnimNow();
      var laShow = D.lyricAnim.on ? D.lyricAnim.value : laNow;
      setSelectVal($('bmW15eLyricAnimSel'), laShow);
      tagEl('bmW15eLyricAnimTag', D.lyricAnim.on ? 'manual' : 'auto', D.lyricAnim.on ? '手动' : '自动');
      var lState = $('bmW15eLyricState');
      if (lState){
        var autoHide = !!(S.lastPreset && S.lastPreset.lyric && S.lastPreset.lyric.hide);
        var nowTxt = lh.any ? '已隐藏（全屏舞台 / 屏保 / 壁纸）' : '显示中（全屏舞台 / 屏保 / 壁纸）';
        var planTxt;
        if (D.lyric.on) planTxt = '<span class="man">手动强制' + (D.lyric.hide ? '隐藏' : '显示') + '</span>（自动方案不再修改歌词显隐）';
        else if (autoHide && prefs.autoHideLyric) planTxt = '<span class="ok">自动</span>：画面自带歌词 / 字幕 → 隐藏程序歌词';
        else planTxt = '<span class="ok">自动</span>：保持程序歌词显示' + (autoHide ? '（自动隐藏开关已关）' : '');
        lState.innerHTML = '当前全屏程序歌词：<b>' + nowTxt + '</b> · ' + planTxt + ' ｜ 切句动效：<b>' + esc(LYRIC_ANIM_TEXT[laShow] || laShow) + '</b>' + (D.lyricAnim.on ? ' <span class="man">手动</span>' : ' <span class="ok">自动</span>');
      }

      // 封面与外框
      var cfShow, cfVal;
      if (D.coverFrame.on){ cfShow = !!D.coverFrame.show; cfVal = cfShow ? (['plain', 'vinyl', 'cd'].indexOf(D.coverFrame.style) >= 0 ? D.coverFrame.style : 'plain') : 'off'; }
      else { cfShow = coverOnNow(); cfVal = cfShow ? coverStyleNow() : 'off'; }
      setSelectVal($('bmW15eCoverFrameSel'), cfVal);
      tagEl('bmW15eCoverFrameTag', D.coverFrame.on ? 'manual' : 'auto', D.coverFrame.on ? '手动' : '自动');
      var cvShow, cvSize, cvX, cvY;
      if (D.cover.on){ cvShow = !!D.cover.show; cvSize = D.cover.size; cvX = D.cover.x; cvY = D.cover.y; }
      else {
        var cp = S.coverPlan || {};
        cvShow = !(cp.show === false || cp.mode === 'hide' || S.coverMode === 'hide');
        cvSize = num(cp.size, 0.24); cvX = num(cp.left != null ? cp.left : cp.x, 0.03); cvY = num(cp.top != null ? cp.top : cp.y, 0.72);
        if (cp.mode === 'default' || !S.coverPlan){ cvSize = 0.24; cvX = 0.5; cvY = 0.42; }
      }
      var cShow = $('bmW15eCoverShow'); if (cShow && cShow.checked !== !!cvShow) cShow.checked = !!cvShow;
      var cSz = $('bmW15eCoverSize'); var szPct = Math.round(clamp(cvSize, 0.08, 0.6) * 100); if (cSz && document.activeElement !== cSz) cSz.value = String(szPct);
      var cSzV = $('bmW15eCoverSizeV'); if (cSzV) cSzV.textContent = szPct + '%';
      var cX = $('bmW15eCoverX'); var xPct = Math.round(clamp(cvX, 0, 1) * 100); if (cX && document.activeElement !== cX) cX.value = String(xPct);
      var cXV = $('bmW15eCoverXV'); if (cXV) cXV.textContent = xPct + '%';
      var cY = $('bmW15eCoverY'); var yPct = Math.round(clamp(cvY, 0, 1) * 100); if (cY && document.activeElement !== cY) cY.value = String(yPct);
      var cYV = $('bmW15eCoverYV'); if (cYV) cYV.textContent = yPct + '%';
      tagEl('bmW15eCoverTag', D.cover.on ? 'manual' : 'auto', D.cover.on ? '手动' : '自动');
      var cvState = $('bmW15eCoverState');
      if (cvState){
        var desc;
        if (D.cover.on){
          desc = '手动覆盖：' + (D.cover.show ? ('显示 · 大小 ' + Math.round(D.cover.size * 100) + '% 画面宽 · 位置 (' + Math.round(D.cover.x * 100) + '%, ' + Math.round(D.cover.y * 100) + '%)') : '隐藏封面') + '（自动避让 / 自动隐藏不再生效）';
        } else if (S.coverMode === 'hide'){
          desc = '自动方案：画面已有内嵌唱片 / 封面 / 频谱 → 自动隐藏程序封面';
        } else if (S.coverMode === 'avoid'){
          desc = '自动方案：封面避让画面硬字幕（' + (S.coverPlan && S.coverPlan.align === 'right' ? '右侧' : (S.coverPlan && S.coverPlan.align === 'center' ? '居中' : '左侧')) + ' · 约 ' + Math.round(num(S.coverPlan && S.coverPlan.size, 0.24) * 100) + '% 画面宽）';
        } else if (S.coverMode === 'corner'){
          desc = '自动方案：角落小封面 · 约 ' + Math.round(num(S.coverPlan && S.coverPlan.size, 0.2) * 100) + '% 画面宽';
        } else {
          desc = '自动方案：跟随全屏舞台默认居中（无避让 / 不隐藏）';
        }
        cvState.innerHTML = '<b>' + esc(desc) + '</b>' + (D.cover.on ? ' <span class="man">手动优先</span>' : ' <span class="ok">自动</span>');
      }
    }catch(e){ logErr(e); }
    finally{ _syncBusy = false; }
  }

  function openPanel(tab){
    try{ buildPanel(); }catch(e){ logErr(e); }
    var p = $('bmW15ePanel'); if (!p) return false;
    S.panelOpen = true;
    closeOldPopups();
    if (tab && tab !== S.tab) S.tab = tab;
    p.classList.add('open');
    p.setAttribute('aria-hidden', 'false');
    ensureStageSoft();
    refreshPanelOptions();
    switchTab(S.tab || 'auto');
    var btn = $('bmW15eArtBtn'); if (btn) btn.classList.add('on');
    return true;
  }
  function closePanel(){
    S.panelOpen = false;
    var p = $('bmW15ePanel'); if (p){ p.classList.remove('open'); p.setAttribute('aria-hidden', 'true'); }
    var btn = $('bmW15eArtBtn'); if (btn) btn.classList.remove('on');
    return true;
  }
  function togglePanel(){ return S.panelOpen ? closePanel() : openPanel(); }
  function closeOldPopups(){
    try{ var bp = $('fxBlurPop'); if (bp){ bp.classList.add('hidden'); var bb = $('btnFxBlurPop'); if (bb) bb.classList.remove('on'); } }catch(e){}
    try{ if (typeof closeGsMenu === 'function') closeGsMenu(); }catch(e){}
    try{ if (typeof closeAllSettingsPops === 'function') closeAllSettingsPops(); }catch(e){}
    try{ var lp = $('lookPop'); if (lp) lp.classList.add('hidden'); }catch(e){}
    try{ var dr = $('fxsDrawer'); if (dr && dr.classList.contains('open')){ var qb = $('fxsQueueBtn'); if (qb) qb.click(); else dr.classList.remove('open'); } }catch(e){}
    try{ if (typeof closeSharedLyrTools === 'function') closeSharedLyrTools(true); else { var lt = $('fxsLyrTools'); if (lt) lt.classList.remove('open'); } }catch(e){}
  }

  /* ============================ 入口按钮 / 观察器 ============================ */
  function ensureArtBtn(){
    if ($('bmW15eArtBtn')) return;
    var bar = $('fxsArtBar'); if (!bar) return;
    var b = document.createElement('button');
    b.type = 'button'; b.id = 'bmW15eArtBtn'; b.className = 'fxs-tgl bm-w15e-entry';
    b.title = '全屏特效总控：自动画面方案 + 舞台 / 环形 / 背景 / 歌词 / 封面外框（唯一整合入口）';
    b.innerHTML = '<span class="bm-w15e-entry-ic" style="margin-right:4px">🎛</span><span>特效总控</span>';
    b.addEventListener('click', function(e){ e.stopPropagation(); e.preventDefault(); togglePanel(); });
    ['pointerdown', 'mousedown', 'dblclick'].forEach(function(ev){ b.addEventListener(ev, function(e){ e.stopPropagation(); }); });
    bar.insertBefore(b, bar.firstChild);
  }
  function ensureLookNote(){
    var mount = $('layerPanelMount'), pop = $('lookPop');
    if (!mount || !pop) return;
    if (mount.querySelector('.bm-w15e-looknote')) return;
    var note = document.createElement('div');
    note.className = 'bm-w15e-looknote';
    note.innerHTML = '<div>🎛 舞台特效 / 背景特效 / 环形律动 / 歌词显隐与动效 / 封面外框与封面显示位置，已全部整合到统一的「全屏特效总控」单层面板；原来这里重复的特效下拉已移除，只保留这一个入口。</div>'
      + '<div style="color:#8ea1c0;font-size:11.5px">自动画面方案会按每个视频的画面特征（硬字幕 / 内嵌唱片 / 人像 / 频谱 / 封面）生成并缓存；手动设置优先于自动判断。</div>'
      + '<button type="button" class="w15-btn" id="bmW15eLookBtn">打开全屏特效总控</button>';
    mount.insertBefore(note, mount.firstChild);
    var b = note.querySelector('#bmW15eLookBtn');
    if (b) b.addEventListener('click', function(e){ e.stopPropagation(); e.preventDefault(); openPanel('auto'); });
  }
  function ensureUkBtn(){
    var uk = $('ukFxSel'); if (!uk || !uk.parentNode) return;
    if ($('bmW15eUkBtn')) return;
    var b = document.createElement('button');
    b.type = 'button'; b.id = 'bmW15eUkBtn'; b.className = 'uk-b';
    b.title = '打开全屏特效总控（舞台 / 环形 / 背景 / 歌词 / 封面外框 / 自动画面方案）';
    b.textContent = '🎛 特效总控';
    b.addEventListener('click', function(e){ e.stopPropagation(); e.preventDefault(); togglePanel(); });
    b.addEventListener('pointerdown', function(e){ e.stopPropagation(); });
    uk.parentNode.insertBefore(b, uk);
  }
  function hideLegacyLyricAnimRow(){
    try{
      var el = $('selFxLyricAnim');
      if (!el) return;
      var row = el.closest('.look-row') || el.closest('.set-row') || el.closest('.w14-row') || el.closest('label');
      if (row && row.style.display !== 'none'){ row.style.display = 'none'; row.setAttribute('data-bm-w15e-hidden', '1'); }
    }catch(e){}
  }
  function ensureEntries(){
    ensureArtBtn();
    ensureLookNote();
    ensureUkBtn();
    hideLegacyLyricAnimRow();
  }
  function ensureStageObserver(){
    if (ensureStageObserver._done) return;
    var st = stageEl(); if (!st) return;
    ensureStageObserver._done = true;
    try{
      var mo = new MutationObserver(function(){
        if (S._obsT) return;
        S._obsT = setTimeout(function(){
          S._obsT = 0;
          try{
            ensureStageSoft();
            if (st.classList.contains('on') && S.coverPlan && S.coverMode !== 'default' && S.coverMode !== 'hide'){
              if (D.cover.on) applyCoverPlan(manualCoverPlan(), { manual:true, noAnim:true, silent:true });
              else applyCoverPlan(S.coverPlan, { manual:false, noAnim:true, silent:true });
            }
          }catch(e){}
        }, 110);
      });
      mo.observe(st, { attributes:true, attributeFilter:['class'] });
    }catch(e){}
    try{
      window.addEventListener('resize', function(){
        clearTimeout(S._resizeT);
        S._resizeT = setTimeout(function(){ try{ reapplyCoverIfNeeded(); }catch(e){} }, 180);
      });
    }catch(e){}
  }

  /* ============================ 手动操作（原生歌词按钮也算手动覆盖） ============================ */
  document.addEventListener('click', function(e){
    try{
      var t = e.target && e.target.closest ? e.target.closest('#fxsLyrBtn, #fltToggleOn') : null;
      if (!t) return;
      setTimeout(function(){
        try{
          var h = lyricHiddenNow();
          D.lyric.on = true; D.lyric.hide = !!h.stageHidden;
          saveManual(); syncPanel();
        }catch(err){}
      }, 80);
    }catch(err){}
  }, true);

  /* ============================ Esc / 外部点击 ============================ */
  try{
    window.addEventListener('keydown', function(e){
      if (!S.panelOpen) return;
      if (e.key === 'Escape' || e.key === 'Esc'){
        try{ e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation(); }catch(_e){}
        closePanel();
      }
    }, true);
  }catch(e){}

  /* ============================ 调试 / 测试 API ============================ */
  function domState(){
    var w2 = null;
    try{ w2 = (window.__bmW2Fx && window.__bmW2Fx.getState) ? window.__bmW2Fx.getState() : null; }catch(e){}
    var st = stageEl();
    return {
      stage: stageNow(), w2: w2,
      bgFxOn: bgFxOnNow(), bgFxStyle: bgStyleNow(), bgFxAlpha: bgAlphaNow(), bgBlend: bgBlendNow(),
      ringLen: ringLenNow(), coverOn: coverOnNow(), coverStyle: coverStyleNow(),
      stageBg: stageBgNow(), backdrop: backdropNow(), lyricAnim: lyricAnimNow(),
      bodyCls: document.body ? String(document.body.className || '') : '',
      stageCls: st ? String(st.className || '') : ''
    };
  }
  function snapshot(){
    var lh = lyricHiddenNow();
    return {
      version: VERSION, presetVersion: PRESET_VERSION, cacheVersion: CACHE_VERSION,
      curKey: S.curKey, curFp: S.curFp, curId: S.curId, status: S.curStatus, source: S.curSource, error: S.curError,
      busy: !!S.busy, pending: S.pending ? { id:S.pending.id, got:!!S.pending.got, force:!!S.pending.force } : null,
      lastApply: S.lastApply ? JSON.parse(JSON.stringify(S.lastApply)) : null,
      lastPreset: S.lastPreset ? JSON.parse(JSON.stringify(S.lastPreset)) : null,
      lastFeature: S.lastFeature ? JSON.parse(JSON.stringify(S.lastFeature)) : null,
      prefs: JSON.parse(JSON.stringify(prefs)),
      manual: JSON.parse(JSON.stringify(D)),
      stats: JSON.parse(JSON.stringify(S.stats)),
      lyrics: lh,
      cover: { mode:S.coverMode, hide:!!S.coverHide, tf:S.coverTf ? JSON.parse(JSON.stringify(S.coverTf)) : null, plan:S.coverPlan ? JSON.parse(JSON.stringify(S.coverPlan)) : null },
      panelOpen: !!S.panelOpen, tab: S.tab,
      cacheKeys: Object.keys(cacheRead()),
      stageNow: stageNow(),
      bodyClasses: document.body ? String(document.body.className || '') : '',
      motionOff: motionOff(),
      testSource: S.testSource ? { key:S.testSource.key || '', fp:S.testSource.fp || '', virtual: !!S.testSource.videoEl } : null
    };
  }
  function clearCacheAndRedetect(){
    cacheClear();
    try{ var W4 = window.__bmW4CoverHide; if (W4 && typeof W4.clearCache === 'function') W4.clearCache(); }catch(e){}
    var cur = currentSource();
    if (cur && cur.v){
      S.curId = cur.id; S.curKey = cur.key; S.curFp = cur.fp;
      S.curStatus = 'detecting'; S.curSource = ''; S.curError = '';
      syncPanel();
      toastSafe('已清除画面识别缓存，正在重新分析（纯 CPU，无 OCR）…', 1800);
      return runDetect(cur, true).then(function(r){ syncPanel(); return r; });
    }
    S.curStatus = 'no-video'; S.curError = '已清除缓存；当前没有可识别视频，下次播放时会重新分析';
    syncPanel();
    toastSafe('已清除画面识别缓存，下次播放该视频时会重新分析', 1800);
    return Promise.resolve({ ok:false, error:'no-video', cleared:true });
  }
  function transformCoverPoint(tx, ty, sc){
    var els = getCoverEls(); if (!els || !els.cov) return null;
    var sr = readStageRect(els.st);
    var cr = els.cov.getBoundingClientRect();
    // 外层 rect 是 W2 锁定的基准居中位置；内层 translate/scale 后的视觉中心与边长
    var baseCx = cr.left - sr.left + cr.width * 0.5, baseCy = cr.top - sr.top + cr.height * 0.5;
    var cx = baseCx + (Number(tx) || 0), cy = baseCy + (Number(ty) || 0);
    var side = (cr.width || 0) * (Number(sc) || 1);
    return { cx:cx, cy:cy, side:side, left:cx - side / 2, top:cy - side / 2, right:cx + side / 2, bottom:cy + side / 2, stageW:sr.width, stageH:sr.height };
  }

  window.__bmW15E = {
    version: VERSION, PRESET_VERSION: PRESET_VERSION, CACHE_VERSION: CACHE_VERSION,
    presetFromFeatures: presetFromFeatures,
    normalizeFeatures: normalizeFeatures,
    state: snapshot,
    prefs: function(){ return JSON.parse(JSON.stringify(prefs)); },
    manual: function(){ return JSON.parse(JSON.stringify(D)); },
    getCache: function(){ return JSON.parse(JSON.stringify(cacheRead())); },
    cacheId: cacheIdOf,
    fingerprint: function(){ return currentSource().fp || ''; },
    currentSource: function(){ var s = currentSource(); return { key:s.key, fp:s.fp, id:s.id, hasVideo: videoReady(s.v) }; },
    // 离线 / 测试入口：直接喂特征 JSON（等同后端 /api/playmodes/subtitle_region 的返回）
    feedDetectJson: function(json, opts){ return feedFeatures(json, opts || {}); },
    applyFeatures: function(raw, opts){ return feedFeatures(raw, opts || {}); },
    useCache: useCache,
    applyPreset: function(p, meta){ return applyPreset(p, meta || {}); },
    detectNow: detectNow,
    clearCache: cacheClear,
    clearCacheAndRedetect: clearCacheAndRedetect,
    setManual: function(part, patch){ var ok = setManual(part, patch || {}); if (ok){ if (patch && typeof patch.on === 'undefined' && part !== 'backdrop') applyManualPart(part); syncPanel(); } return ok; },
    resetManual: function(part){ resetManual(part || 'all'); if (part && S.lastPreset && S.lastPreset.valid && part !== 'all'){ applyPreset(S.lastPreset, { source:'reset-auto', key:S.curKey, fp:S.curFp }); } syncPanel(); return true; },
    applyManualPart: applyManualPart,
    resetAllManual: resetAllManual,
    togglePanel: togglePanel, openPanel: openPanel, closePanel: closePanel,
    panelState: function(){
      var p = $('bmW15ePanel');
      if (!p) return { exists:false, open:false };
      var r = p.getBoundingClientRect();
      var cs = getComputedStyle(p);
      var body = p.querySelector('.w15-body');
      return {
        exists:true, count: document.querySelectorAll('#bmW15ePanel').length, open: p.classList.contains('open'),
        hidden: p.getAttribute('aria-hidden') === 'true',
        opacity: cs.opacity, visibility: cs.visibility, rect:{ x:Math.round(r.left), y:Math.round(r.top), w:Math.round(r.width), h:Math.round(r.height) },
        bodyScroll: body ? { sh: body.scrollHeight, ch: body.clientHeight } : null,
        tab: S.tab,
        visiblePane: (p.querySelector('[data-w15-pane].on') || {}).getAttribute ? p.querySelector('[data-w15-pane].on').getAttribute('data-w15-pane') : ''
      };
    },
    coverPoint: function(){ var t = S.coverTf || {}; return transformCoverPoint(t.tx, t.ty, t.sc); },
    _S: S,
    _D: function(){ return D; },
    _tick: tick,
    _reloadPrefs: function(){ loadPrefs(); loadManual(); syncPanel(); return { prefs: JSON.parse(JSON.stringify(prefs)), manual: JSON.parse(JSON.stringify(D)) }; },
    _setTestSource: function(src){ S.testSource = src || null; S.curId=''; S.curFp=''; S.curKey=''; return true; },
    _forgetCurrent: function(){ S.curId=''; S.curFp=''; S.curKey=''; S.curStatus='idle'; S.pending=null; S.busy=false; S._runP=null; clearTimeout(S._detectTimer); return true; },
    _resetStats: function(){ Object.keys(S.stats).forEach(function(k){ S.stats[k] = 0; }); return true; },
    _pause: function(v){ S.pauseTick = !!v; return S.pauseTick; },
    dom: domState,
    lyricAnimNow: lyricAnimNow,
    backdropNow: backdropNow,
    _clearLocalStorage: function(){ try{ localStorage.removeItem(LS_CACHE); localStorage.removeItem(LS_PREFS); localStorage.removeItem(LS_MANUAL); }catch(e){} memCache = {}; prefs = { enabled:true, autoHideLyric:true }; D = defaultManual(); return true; },
    _closeOldPopups: closeOldPopups,
    _ensureEntries: ensureEntries,
    _anim: { fxSwap: animateFxSwap, lyricSwap: animateLyricSwap, coverSwitch: animateCoverSwitch }
  };

  /* ============================ 初始化 ============================ */
  function init(){
    loadPrefs();
    loadManual();
    try{ buildPanel(); }catch(e){ logErr(e); }
    ensureEntries();
    ensureStageSoft();
    ensureStageObserver();
    try{ window.addEventListener('resize', function(){ clearTimeout(S._resizeT); S._resizeT = setTimeout(function(){ try{ reapplyCoverIfNeeded(); }catch(e){} }, 180); }); }catch(e){}
    // 原生 / 其它脚本改动图层时保持面板与手动态同步
    document.addEventListener('change', function(e){
      try{
        var t = e.target;
        if (!t || !t.id) return;
        if (['fxStageArtSel', 'fxBgArtSel', 'fxBgModeSel', 'glVizSel', 'selFxLyricAnim', 'fltAnim', 'selBgMode'].indexOf(t.id) >= 0){
          if (S.panelOpen) setTimeout(syncPanel, 30);
        }
      }catch(err){}
    }, true);
    setInterval(tick, TICK_MS);
    // 进入全屏舞台时再补一次同步
    try{
      var st = stageEl();
      if (st) st.addEventListener('click', function(){ if (S.panelOpen) setTimeout(syncPanel, 40); });
    }catch(e){}
    setTimeout(function(){ try{ ensureEntries(); syncPanel(); }catch(e){} }, 900);
    setTimeout(function(){ try{ ensureEntries(); syncPanel(); }catch(e){} }, 2200);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
