
(function(){
  if (window.__bmAutoStyleW21Init) return;
  window.__bmAutoStyleW21Init = true;
  'use strict';

  var VERSION = 'w21a-1';
  var LS_KEY = 'bm_autostyle_w21_v1';
  var ERR = [];

  /* ============================================================
     0) 小工具
     ============================================================ */
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function now(){ try{ return performance.now(); }catch(e){ return Date.now(); } }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function logErr(e){ try{ var s = String((e && e.message) || e || 'err'); ERR.push(s); if (ERR.length > 30) ERR.shift(); }catch(_e){} }
  function safeJson(s, d){ try{ var v = JSON.parse(s); return v == null ? d : v; }catch(e){ return d; } }
  function body(){ return document.body; }
  function stageEl(){ return $('fxStage'); }

  /* ============================================================
     1) 美术方案表（每档明确：封面 / 外延律动 / 背景特效 / 歌词 / 舞台背景）
     ============================================================ */
  var RING_DUP = {
    mc_ring: 1, ncs_neon: 1, orbit_burst: 1, luma_web: 1, ncs_prism: 1, spiral_tower: 1,
    v1_ripple_orbs: 1, luma_ice: 1, luma_cyan: 1, luma_violet: 1, avee_mirror: 1, audio_smooth: 1, raiden_storm: 1
  };
  function cv(mode, left, top, size){
    if (mode === 'hide') return { mode:'hide', show:false, left:0.03, top:0.12, size:0.20, align:'left', avoidSubtitle:true, hideForEmbedded:true };
    if (mode === 'default') return { mode:'default', show:true, left:0.03, top:0.72, size:0.24, align:'left', avoidSubtitle:false, hideForEmbedded:false };
    return { mode:'corner', show:true, left:left, top:top, size:size, align:'left', avoidSubtitle:false, hideForEmbedded:false };
  }
  var PROFILES = {
    /* 纯 MV 音乐视频：MV 画面本位；外延律动收在左下角贴封面，不满屏特效 */
    mv: {
      label:'纯 MV 音乐视频 · 清晰画面 + 一侧外延律动', short:'MV 音乐视频', tone:'mv',
      stage:'mc_ring', ringLen:26, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:45, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('corner', 0.03, 0.68, 0.20),
      lyric:{ mode:'show', anim:'fade' }
    },
    /* GMV / 混剪：关掉满屏特效，角落小封面 + 歌词，明确「这是音乐视频」 */
    gmv: {
      label:'GMV / 混剪画面 · 音乐视频标识（小封面 + 歌词）', short:'GMV/混剪', tone:'gmv',
      stage:'off', ringLen:20, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('corner', 0.03, 0.70, 0.17),
      lyric:{ mode:'show', anim:'fade' }
    },
    /* 硬字幕（底部）：保字轻特效；歌词显隐按置信度在 classify 里细分 */
    mv_caption: {
      label:'硬字幕音乐视频 · 保字轻特效', short:'硬字幕 MV', tone:'hardsub',
      stage:'audio_smooth', ringLen:20, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('corner', 0.03, 0.12, 0.17),
      lyric:{ mode:'show', anim:'fade' }
    },
    /* 硬字幕（非底部，如顶部标题/水印）：不隐藏歌词，不挡封面 */
    mv_caption_top: {
      label:'硬字幕音乐视频（顶部/非歌词区字幕）· 歌词照常显示', short:'硬字幕 MV', tone:'hardsub',
      stage:'audio_smooth', ringLen:20, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('corner', 0.03, 0.70, 0.17),
      lyric:{ mode:'show', anim:'fade' }
    },
    embedded_disc: {
      label:'画面自带唱片 · 程序封面/外延退让', short:'画面自带唱片', tone:'embedded_disc',
      stage:'off', ringLen:20, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('hide'),
      lyric:{ mode:'show', anim:'fade' }
    },
    embedded_square: {
      label:'画面自带专辑封面 · 程序封面退让 + 轻背景', short:'画面自带封面', tone:'embedded_square',
      stage:'off', ringLen:20, stageBg:'mv',
      bgfx:{ on:true, style:'wmp_bars_waves', alpha:36, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('hide'),
      lyric:{ mode:'show', anim:'fade' }
    },
    embedded_person: {
      label:'画面有人像 · 角落小封面 + 柔和外延', short:'画面有人像', tone:'embedded_person',
      stage:'audio_smooth', ringLen:22, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('corner', 0.032, 0.12, 0.16),
      lyric:{ mode:'show', anim:'fade' }
    },
    embedded_visualizer: {
      label:'画面自带频谱 · 关闭叠加频谱与程序封面', short:'画面自带频谱', tone:'embedded_visualizer',
      stage:'off', ringLen:20, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('hide'),
      lyric:{ mode:'show', anim:'fade' }
    },
    portrait: {
      label:'竖屏 MV · 角落小封面 + 轻外延', short:'竖屏 MV', tone:'portrait',
      stage:'ncs_neon', ringLen:24, stageBg:'mv',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('corner', 0.032, 0.12, 0.16),
      lyric:{ mode:'show', anim:'fade' }
    },
    audio: {
      label:'纯音乐 / 无画面 · 封面 + 外延律动 + 背景为主场', short:'纯音乐', tone:'audio',
      stage:'mc_ring', ringLen:34, stageBg:'mv',
      bgfx:{ on:true, style:'wmp_bars_waves', alpha:50, blend:'screen' },
      coverFrame:{ on:true, style:'vinyl' },
      cover: cv('default'),
      lyric:{ mode:'show', anim:'fade' }
    },
    lowfi: {
      label:'低画质 MV · 纯封面 + 歌词（不加特效抢画面）', short:'低画质 MV', tone:'lowfi',
      stage:'off', ringLen:20, stageBg:'solid',
      bgfx:{ on:false, style:'wmp_bars_waves', alpha:40, blend:'screen' },
      coverFrame:{ on:true, style:'plain' },
      cover: cv('default'),
      lyric:{ mode:'show', anim:'fade' }
    }
  };
  var PROFILE_KEYS = Object.keys(PROFILES);
  var SUB_MODE_HIDE_CONF = 0.78;
  var SUB_MODE_AVOID_CONF = 0.62;
  var EMB_MODE_CONF = 0.62;
  var BOTTOM_ZONES = { bottom:1, bottom_left:1, bottom_right:1, '':1 };
  var GMV_RE = /(GMV|AMV|MAD|混剪|卡点|高燃|燃向|踩点|剪辑向)/i;

  function cloneProfile(key){
    var src = PROFILES[key]; if (!src) return null;
    var p = safeJson(JSON.stringify(src), null);
    p.profile = key;
    return p;
  }

  /* ============================================================
     2) 纯函数：画面特征 → 美术方案（可离线测试）
        chunk: W15-E normalized features {region, embedded, placement} 或 API 原始 JSON
        meta : {hasVideo:true|false, videoW, videoH, aspect, duration, title}
        prev : 当前已提交的 profile（用于滞回阈值：离开比进入更宽松）
     ============================================================ */
  function classify(raw, meta, prev){
    meta = meta || {};
    prev = String(prev || '');
    var src = (raw && typeof raw === 'object') ? raw : {};
    var reg = (src.region && typeof src.region === 'object') ? src.region : null;
    var emb = (src.embedded && typeof src.embedded === 'object') ? src.embedded : null;
    var hasVideo = meta.hasVideo !== false;
    var reasons = [];
    var out = { valid:false, profile:'', label:'', short:'', tone:'', strong:false, reasons:reasons, aspect:16/9, vertical:false, features:{} };
    var copyFed = {};
    ['key','fp','id'].forEach(function(k){ if (meta[k] != null) copyFed[k] = meta[k]; });

    /* ---- 纯音乐 / 无画面 ---- */
    if (!hasVideo){
      var pA = cloneProfile('audio'); if (!pA) return out;
      pA.valid = true; pA.strong = true;
      pA.reasons = ['当前没有 MV 画面（纯音频 / 视频未就绪）：封面 + 外延律动 + 背景特效作为音乐视觉主场', '程序歌词默认保持显示'];
      pA.features = { hasVideo:false };
      pA.aspect = 16/9; pA.vertical = false;
      for (var ka in copyFed) pA[ka] = copyFed[ka];
      return pA;
    }

    /* ---- 特征可用性 ---- */
    var regOk = !!(reg && reg.ok !== false && (reg.has_subtitle !== undefined || reg.box !== undefined));
    var embOk = !!(emb && emb.ok !== false && emb.found !== undefined);
    if (!regOk && !embOk){
      out.reasons.push('没有可用的画面特征（保留当前美术方案，不做无依据切换）');
      return out;
    }

    var videoW = num(meta.videoW, 0), videoH = num(meta.videoH, 0);
    var aspect = num(meta.aspect, 0);
    if (!(aspect > 0.05)){
      if (videoW > 0 && videoH > 0) aspect = videoW / videoH;
      else if (reg && num(reg.aspect, 0) > 0.05) aspect = num(reg.aspect, 16/9);
      else aspect = (src.meta && num(src.meta.aspect, 0) > 0.05) ? num(src.meta.aspect, 16/9) : 16/9;
    }
    var vertical = aspect < 1.05;
    var duration = num(meta.duration, 0);
    var title = String(meta.title || '');
    var lowRes = videoW > 0 && videoH > 0 && (videoW < 480 || videoH < 360);

    var prevEmbedded = prev.indexOf('embedded_') === 0;
    var prevCaption = (prev === 'mv_caption' || prev === 'mv_caption_top');

    /* ---- 硬字幕（带滞回：离开阈值 0.42 < 进入 0.62；已在 caption 时进入阈值放宽到 0.50） ---- */
    var subConf = regOk ? num(reg.confidence, 0) : 0;
    var hasSubRaw = !!(regOk && reg.has_subtitle);
    var zone = String((reg && reg.zone) || 'bottom').toLowerCase();
    var subEnter = prevCaption ? 0.50 : SUB_MODE_AVOID_CONF;
    var subOn = hasSubRaw && subConf >= subEnter;
    if (!subOn && prevCaption && hasSubRaw && subConf >= 0.42) subOn = true;

    /* ---- 内嵌元素（带滞回：离开 0.42 < 进入 0.62；已在 embedded 时 0.50） ---- */
    var embKind = (emb && emb.found && emb.kind && emb.kind !== 'none') ? String(emb.kind) : 'none';
    var embConf = (emb && emb.found) ? num(emb.confidence, 0) : 0;
    var embEnter = prevEmbedded ? 0.50 : EMB_MODE_CONF;
    var embOn = embKind !== 'none' && embConf >= embEnter;
    if (!embOn && prevEmbedded && embKind !== 'none' && embConf >= 0.42) embOn = true;

    var key = '', lyricMode = 'show', strong = false;

    if (embOn){
      var ek = embKind;
      if (ek === 'disc') key = 'embedded_disc';
      else if (ek === 'square_cover') key = 'embedded_square';
      else if (ek === 'visualizer') key = 'embedded_visualizer';
      else key = 'embedded_person';
      strong = embConf >= 0.84;
      reasons.push('检出画面自带元素：' + (ek === 'disc' ? '圆形唱片/CD' : ek === 'square_cover' ? '方形专辑封面' : ek === 'visualizer' ? '频谱柱' : ek === 'avatar' ? '人像' : ek) + '（置信度 ' + Math.round(embConf * 100) + '%）');
      if (key === 'embedded_disc' || key === 'embedded_square' || key === 'embedded_visualizer'){
        reasons.push('画面已有自己的封面 / 频谱 → 程序封面、外延律动与叠加频谱主动退让，不抢画面');
      } else {
        reasons.push('画面主体是人像 → 程序封面缩为角落小标 + 柔和外延，避免遮挡');
      }
      if (subOn && !!BOTTOM_ZONES[zone]){
        lyricMode = (subConf >= SUB_MODE_HIDE_CONF) ? 'hide' : 'avoid';
        reasons.push('但画面同时检出底部硬字幕（' + zone + '，置信度 ' + Math.round(subConf * 100) + '%）→ 画面已有歌词，程序歌词' + (lyricMode === 'hide' ? '淡出隐藏，避免两套歌词重叠' : '上移避让，不压硬字幕'));
      } else {
        reasons.push('画面自带的是封面/频谱而非歌词 → 程序歌词保持显示');
      }
    } else if (subOn){
      var bottom = !!BOTTOM_ZONES[zone];
      if (bottom){
        key = 'mv_caption';
        if (subConf >= SUB_MODE_HIDE_CONF){
          lyricMode = 'hide';
          reasons.push('检出底部硬字幕（' + zone + '，置信度 ' + Math.round(subConf * 100) + '%）且置信度高 → 很像画面自带歌词：程序歌词淡出隐藏，避免两套歌词重叠');
        } else {
          lyricMode = 'avoid';
          reasons.push('检出底部硬字幕（' + zone + '，置信度 ' + Math.round(subConf * 100) + '%）：中等置信，无法确认就是歌词 → 程序歌词不隐藏，改为整体上移避让');
        }
      } else {
        key = 'mv_caption_top';
        lyricMode = 'show';
        reasons.push('检出非底部硬字幕（' + zone + '，置信度 ' + Math.round(subConf * 100) + '%）→ 与底部程序歌词不冲突，歌词照常显示（不再一刀切隐藏）');
      }
      reasons.push('硬字幕画面以「保字」为先：清晰 MV 背景 + 极轻外延律动，不开满屏背景特效');
      strong = subConf >= 0.86;
    } else if (!regOk && embOk && !embOn){
      /* 只有内嵌检测结果（没有硬字幕区域）：按纯 MV 处理 */
      key = lowRes ? 'lowfi' : (vertical ? 'portrait' : (GMV_RE.test(title) ? 'gmv' : 'mv'));
      reasons.push('本次只返回内嵌元素检测（未检出内嵌元素），按画面比例/分辨率/标题选择方案');
    } else if (lowRes){
      key = 'lowfi';
      strong = true;
      reasons.push('画面分辨率较低（' + videoW + '×' + videoH + '）→ 关闭特效与增强，保留封面与歌词，避免压缩噪点被特效放大');
    } else if (vertical){
      key = 'portrait';
      reasons.push('竖屏 / 窄比例画面（宽高比 ' + aspect.toFixed(2) + '）→ 角落小封面 + 轻外延，把竖向主体留出来');
    } else if (GMV_RE.test(title)){
      key = 'gmv';
      reasons.push('标题更像 GMV / 混剪（' + title.slice(0, 24) + '）→ 关掉满屏特效与环形，只保留角落小封面 + 歌词，明确这是音乐视频而不是纯 GMV');
    } else {
      key = 'mv';
      reasons.push('未检出硬字幕与内嵌元素（画面 ' + (videoW > 0 ? videoW + '×' + videoH : aspect.toFixed(2)) + '）→ 纯 MV 音乐视频：MV 画面本位，外延律动收在封面一侧，不满屏特效');
    }

    var p = cloneProfile(key); if (!p) return out;
    p.valid = true;
    p.lyric.mode = lyricMode;
    p.strong = strong;
    p.aspect = aspect; p.vertical = vertical;
    p.reasons = reasons.concat(p.reasons || []);
    if (key === 'mv' || key === 'gmv'){
      if (!p.reasons.some(function(s){ return s.indexOf('歌词') >= 0; })) p.reasons.push('程序歌词保持显示（音乐视频以歌词 + 画面为主）');
    }
    if (key === 'mv_caption' || key === 'mv_caption_top'){
      p.reasons.push('封面缩到角落/避开字幕带，不与硬字幕争位置');
    }
    p.features = { hasSub:subOn, subConf:subConf, zone:zone, embKind:(embOn ? embKind : 'none'), embConf:embConf, aspect:aspect, vertical:vertical, videoW:videoW, videoH:videoH, duration:duration, lowRes:lowRes };
    for (var kb in copyFed) p[kb] = copyFed[kb];
    return p;
  }

  /* ============================================================
     3) 状态
     ============================================================ */
  var C = {
    curKey: '', curKeyAt: 0, noVideoSince: 0, lastAudioKey: '',
    lastFeatureRef: null, lastId: '', lastSeenApplyTs: 0, lastSig: '',
    commit: null, pending: null, lastCommitAt: 0, minHold: 2200,
    lastPlan: null, lastPreset: null, lastApplyRes: null, lastTrigger: '',
    wantLyricHidden: null, lastSeenFxOn: null, forcedShowSong: '', userLyricClickUntil: 0,
    autoWasOff: false, lastAutoHid: false,
    settings: { userLyricOn: true, autoHideLyric: true },
    diag: { noStrip: false },
    stats: {
      applies: 0, commits: 0, sameProfile: 0, deferred: 0, lyricGuard: 0, w2BgStrip: 0, w2RingStrip: 0,
      blankNeutralized: 0, lastError: '', errors: 0, directs: 0, watches: 0, popOpens: 0
    },
    inWatch: false, dirTimer: 0, ready: false
  };

  function loadSettings(){
    var raw = safeJson((function(){ try{ return localStorage.getItem(LS_KEY); }catch(e){ return null; } })(), null);
    if (raw && typeof raw === 'object'){
      if (raw.userLyricOn === false) C.settings.userLyricOn = false;
      if (raw.autoHideLyric === false) C.settings.autoHideLyric = false;
    }
  }
  function saveSettings(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ v:1, userLyricOn: !!C.settings.userLyricOn, autoHideLyric: !!C.settings.autoHideLyric })); }catch(e){}
  }

  /* ============================================================
     4) 与既有模块的状态读取
     ============================================================ */
  function w15(){ return window.__bmW15E || null; }
  function W15S(){ try{ return (w15() && w15()._S) || null; }catch(e){ return null; } }
  function D(){ try{ var w = w15(); return (w && typeof w._D === 'function') ? w._D() : null; }catch(e){ return null; } }
  function manualPart(name){ var d = D(); return !!(d && d[name] && d[name].on); }
  function autoOff(){
    try{ if (window.__bmFxCtlW18 && typeof window.__bmFxCtlW18.isAuto === 'function'){ if (window.__bmFxCtlW18.isAuto() === false) return true; } }catch(e){}
    try{ var w = w15(); if (w && typeof w.prefs === 'function'){ var p = w.prefs(); if (p && p.enabled === false) return true; } }catch(e){}
    return false;
  }
  function curKeyFromMain(){ try{ var M = window.__bmMain; return String((M && M.curKey) || ''); }catch(e){ return ''; } }
  function lyricClassNow(){ var st = stageEl(); return !!(st && st.classList.contains('fxs-lyrics-off')); }

  /* 目标歌词显隐：null = 由页面/手动决定（W21 不托管） */
  function effLyricHidden(plan){
    if (autoOff()) return null;
    if (manualPart('lyric')) return null;
    if (C.settings.userLyricOn === false) return true;              // 用户自己关掉歌词
    if (C.forcedShowSong && C.forcedShowSong === C.curKey) return false; // 本曲内用户手动打开过
    var mode = (plan && plan.lyric && plan.lyric.mode) || 'show';
    return (mode === 'hide') && (C.settings.autoHideLyric !== false);
  }

  /* 自动隐藏不污染用户偏好：B.fx.on 需要随当前显隐变化（供页面样式函数用），但落盘恢复用户原值 */
  function persistLyricPref(){
    try{
      var B = window.__bmLyrBridge;
      if (B && B.fx && B.LS && typeof B.LS.set === 'function'){
        var pref = !!C.settings.userLyricOn;
        if (!!B.fx.on !== pref){
          var copy = {}; for (var k in B.fx) copy[k] = B.fx[k];
          copy.on = pref;
          B.LS.set('fx_lyr_cfg', copy);
        }
      }
    }catch(e){}
  }
  function setLyricEngine(hidden){
    try{
      var st = stageEl(), B = window.__bmLyrBridge;
      if (st && st.classList.contains('fxs-lyrics-off') !== !!hidden) st.classList.toggle('fxs-lyrics-off', !!hidden);
      if (B && B.fx && (!!B.fx.on === !!hidden)) B.fx.on = !hidden;
      C.lastSeenFxOn = (B && B.fx) ? !!B.fx.on : C.lastSeenFxOn;
      persistLyricPref();
    }catch(e){ logErr(e); }
  }
  function syncUserLyricFromBridge(){
    try{
      var d = D(), B = window.__bmLyrBridge;
      if (d && d.lyric && d.lyric.on){
        /* 自动关掉时 fxcontrol 会把「当时被自动隐藏的状态」固化成手动锁：那不是用户的歌词偏好，不覆盖 userLyricOn */
        if (!autoOff() || now() < C.userLyricClickUntil){
          var pref = !d.lyric.hide;
          if (pref !== C.settings.userLyricOn){ C.settings.userLyricOn = pref; saveSettings(); }
        }
        C.lastSeenFxOn = (B && B.fx) ? !!B.fx.on : C.lastSeenFxOn;
        return;
      }
      if (B && B.fx){
        var on = !!B.fx.on;
        /* 只有在用户刚点过/按过歌词开关的时间窗内，B.fx.on 的变化才算「用户偏好」；
           否则是 W15-E 自动方案或我们自己的显隐切换，不能当成用户想关歌词 */
        if (C.lastSeenFxOn !== null && on !== C.lastSeenFxOn && now() < C.userLyricClickUntil){
          if (on !== C.settings.userLyricOn){ C.settings.userLyricOn = on; saveSettings(); }
          C.forcedShowSong = on ? C.curKey : '';
        }
        C.lastSeenFxOn = on;
      }
    }catch(e){}
  }

  /* ============================================================
     5) 防闪烁 ①：歌词显隐 paint-before-commit 守卫 + 舞台类名护栏
     ============================================================ */
  var stageMo = null;
  function shouldShowStageBg(){
    try{
      var st = stageEl(); if (!st || !st.classList.contains('on')) return false;
      if (st.classList.contains('w2-custom-fx')) return false;
      var W2 = (window.__bmW2Fx && window.__bmW2Fx.getState) ? window.__bmW2Fx.getState() : null;
      if (W2 && W2.mode === 'gl' && W2.style && W2.style !== 'off') return false;
      if (body() && body().classList.contains('bm-bus-gl-master')) return false;
      var l = safeJson((function(){ try{ return localStorage.getItem('bm_layers_fx'); }catch(e){ return null; } })(), null) || {};
      if (l.bgFxOn !== true) return false;
      var sel = $('fxBgArtSel');
      var style = (sel && sel.value) ? String(sel.value) : String(l.bgFxStyle || '');
      if (!style || style === 'off') return false;
      if (RING_DUP[style]) return false;
      return true;
    }catch(e){ return false; }
  }
  function shouldShowStageRing(){
    try{
      var st = stageEl(); if (!st || !st.classList.contains('on')) return false;
      if (st.classList.contains('w2-custom-fx')) return false;
      if (body() && body().classList.contains('bm-bus-gl-master')) return false;
      var W2 = (window.__bmW2Fx && window.__bmW2Fx.getState) ? window.__bmW2Fx.getState() : null;
      if (!W2 || W2.mode !== '2d' || !W2.style || W2.style === 'off' || W2.style === W2.newFx) return false;
      var l = safeJson((function(){ try{ return localStorage.getItem('bm_layers_fx'); }catch(e){ return null; } })(), null) || {};
      if (l.ringOn === false) return false;
      return true;
    }catch(e){ return false; }
  }
  function onStageMutation(){
    var st = stageEl(); if (!st) return;
    try{
      /* 5.1 歌词显隐守卫：W15-E v1 先应用的错误显隐在微任务内纠正（浏览器尚未绘制） */
      var w = C.wantLyricHidden;
      if (w !== null && w !== undefined && now() >= C.userLyricClickUntil && !autoOff() && !manualPart('lyric')){
        if (st.classList.contains('fxs-lyrics-off') !== w){
          setLyricEngine(w);
          C.stats.lyricGuard++;
        }
      }
      /* 5.2 W2 ↔ W16 拉锯：w2-hide-bg2d（每 900ms 被 W2 加回、下一帧被 W16 移除）→ 同微任务内摘掉，零帧闪烁 */
      if (C.diag.noStrip !== true && st.classList.contains('w2-hide-bg2d') && shouldShowStageBg()){
        st.classList.remove('w2-hide-bg2d');
        C.stats.w2BgStrip++;
      }
      if (C.diag.noStrip !== true && st.classList.contains('w2-hide-ring2d') && shouldShowStageRing()){
        st.classList.remove('w2-hide-ring2d');
        C.stats.w2RingStrip++;
      }
    }catch(e){ logErr(e); }
  }
  function bindStageObserver(){
    var st = stageEl(); if (!st || stageMo) return;
    try{
      stageMo = new MutationObserver(function(){ onStageMutation(); });
      stageMo.observe(st, { attributes:true, attributeFilter:['class'] });
    }catch(e){ logErr(e); }
  }

  /* ============================================================
     6) 防闪烁 ②：中和 W2 checkCanvasAlive 的环心空白误判
        （外延环被放大到半径 > 90px 后，环心 180×180 采样区本来就是空的 → W2 每 3.6s 判空一次、
          连续两次就 reassertRing：清空画布 + 重新派发 change + 弹 toast → 周期性闪烁）
     ============================================================ */
  var origGID = null;
  function installBlankNeutralizer(){
    if (origGID || !window.CanvasRenderingContext2D || !CanvasRenderingContext2D.prototype.getImageData) return;
    origGID = CanvasRenderingContext2D.prototype.getImageData;
    try{
      CanvasRenderingContext2D.prototype.getImageData = function(sx, sy, sw, sh){
        var img = origGID.apply(this, arguments);
        try{
          var cvEl = this.canvas;
          if (cvEl && cvEl.id === 'fxCanvas' && sw <= 260 && sh <= 260){
            var bus = window.__bmRenderBus;
            var bs = (bus && bus.getState) ? bus.getState() : null;
            if (bs && bs.ringActive && bs.ringMaster === 'fxCanvas' && !bus.paused){
              var d = img.data, non = 0;
              for (var i = 3; i < d.length; i += 16){ if (d[i] > 6){ non++; if (non > 8) break; } }
              if (non <= 8){
                /* 总线确认正在绘制主环：给采样区补一点可见 alpha，仅用于阻止误判清屏 */
                var lim = Math.min(d.length, 256);
                for (var j = 3; j < lim; j += 4) d[j] = 220;
                C.stats.blankNeutralized++;
              }
            }
          }
        }catch(e){}
        return img;
      };
    }catch(e){ logErr(e); }
  }

  /* ============================================================
     7) 自动导演：特征 → 方案（滞回 + 冷却 + 同曲二次确认）→ 通过 W15-E 公开 applyPreset 应用
     ============================================================ */
  function buildMeta(S, key){
    var meta = { key: key, hasVideo: true };
    var fp = String((S && S.curFp) || '');
    var m = /^(\d+)x(\d+)\|([\d.]+)s\|/.exec(fp);
    if (m){ meta.videoW = Number(m[1]) || 0; meta.videoH = Number(m[2]) || 0; meta.duration = Number(m[3]) || 0; }
    if (!meta.videoW || !meta.videoH){
      try{
        var vs = document.querySelectorAll('video');
        for (var i = 0; i < vs.length; i++){
          var v = vs[i];
          if (v && v.videoWidth > 0 && v.videoHeight > 0){ meta.videoW = v.videoWidth; meta.videoH = v.videoHeight; if (!meta.duration) meta.duration = Number(v.duration) || 0; break; }
        }
      }catch(e){}
    }
    if (meta.videoW > 0 && meta.videoH > 0) meta.aspect = meta.videoW / meta.videoH;
    try{
      var M = window.__bmMain; var it = (M && M.byKey && M.byKey.get) ? M.byKey.get(key) : null;
      if (it){ meta.title = String(it.title || ''); if (!meta.duration) meta.duration = Number(it.duration) || 0; }
    }catch(e){}
    if (!meta.aspect && S && S.lastFeature && S.lastFeature.region && num(S.lastFeature.region.aspect, 0) > 0.05) meta.aspect = num(S.lastFeature.region.aspect, 16/9);
    return meta;
  }

  function toW15Preset(plan, wantHidden){
    var hide = (wantHidden === null || wantHidden === undefined) ? !!(plan && plan.lyric && plan.lyric.mode === 'hide') : !!wantHidden;
    return {
      valid: true, version: 1, tone: plan.tone || plan.profile, label: plan.label || '',
      reasons: (plan.reasons || []).slice(),
      stage: plan.stage, ringLen: plan.ringLen, stageBg: plan.stageBg,
      bgfx: { on: !!plan.bgfx.on, style: plan.bgfx.style || 'wmp_bars_waves', alpha: plan.bgfx.alpha || 50, blend: plan.bgfx.blend || 'screen' },
      lyric: { hide: hide, anim: (plan.lyric && plan.lyric.anim) || 'fade' },
      coverFrame: { on: plan.coverFrame.on !== false, style: plan.coverFrame.style || 'plain' },
      cover: plan.cover,
      aspect: plan.aspect || (16/9), vertical: !!plan.vertical,
      features: plan.features || {},
      profile: plan.profile, w21: 1
    };
  }

  function refreshWant(){
    var plan = (C.commit && C.lastPlan) ? C.lastPlan : null;
    var w = effLyricHidden(plan);
    C.wantLyricHidden = w;
    if (w !== null && now() >= C.userLyricClickUntil){ try{ if (lyricClassNow() !== w) setLyricEngine(w); }catch(e){} }
    /* 避让类 */
    try{
      var avoid = !!(plan && plan.lyric && plan.lyric.mode === 'avoid') && w !== true && !manualPart('lyric') && !autoOff();
      if (body() && body().classList.contains('bm-w21-lyr-avoid') !== avoid) body().classList.toggle('bm-w21-lyr-avoid', avoid);
    }catch(e){}
    return w;
  }

  function scheduleRetry(ms){
    try{ clearTimeout(C.dirTimer); }catch(e){}
    C.dirTimer = setTimeout(function(){ C.dirTimer = 0; try{ direct('retry'); }catch(e){} }, Math.max(80, Math.min(ms || 300, 4500)));
  }

  function planSig(p){
    if (!p) return '';
    var b = p.bgfx || {}, c = p.cover || {}, cf = p.coverFrame || {}, l = p.lyric || {};
    return [p.stage, p.ringLen, p.stageBg, b.on ? 1 : 0, b.style || '', b.alpha || 0,
      cf.on === false ? 0 : 1, cf.style || '', c.mode || '', c.left, c.top, c.size, l.mode || '', l.anim || ''].join('/');
  }
  function consider(cand, t){
    var cur = C.commit;
    if (!cur){
      C.commit = cand; C.lastCommitAt = t; C.pending = null; C.stats.commits++;
      return { commit:true, reason:'first:' + cand.profile };
    }
    if (cand.profile === cur.profile && planSig(cand) === planSig(cur)){
      C.stats.sameProfile++;
      return { commit:false, reason:'same-profile' };
    }
    if (!C.pending || C.pending.profile !== cand.profile){
      C.pending = { profile: cand.profile, n: 1, firstAt: t };
    } else {
      C.pending.n++;
    }
    var holdLeft = (C.lastCommitAt + C.minHold) - t;
    var sameSong = !!(cand.id && cur.id && cand.id === cur.id);
    var confirmOk = !!cand.strong || (sameSong ? C.pending.n >= 2 : true);
    if (!confirmOk){ C.stats.deferred++; return { commit:false, reason:'need-confirm' }; }
    if (holdLeft > 0){ C.stats.deferred++; scheduleRetry(holdLeft + 40); return { commit:false, reason:'hold' }; }
    var prev = cur.profile;
    C.commit = cand; C.lastCommitAt = t; C.pending = null; C.stats.commits++;
    return { commit:true, reason:'switch:' + prev + '->' + cand.profile };
  }

  function applyPlan(plan, trigger){
    var w = w15(); if (!w || typeof w.applyPreset !== 'function') return false;
    C.lastPlan = plan;
    var want = effLyricHidden(plan);
    C.wantLyricHidden = want;
    C.lastAutoHid = (want === true && C.settings.userLyricOn !== false);
    var preset = toW15Preset(plan, want);
    C.lastPreset = preset;
    var res = null;
    try{ body().classList.add('bm-w21-snap'); }catch(e){}
    try{
      res = w.applyPreset(preset, { source:'w21-auto', key: C.curKey, fp: (W15S() && W15S().curFp) || '' });
    }catch(e){ C.stats.errors++; C.stats.lastError = 'apply:' + String(e && e.message || e); }
    C.lastApplyRes = res || null;
    C.stats.applies++;
    try{
      if (want !== null && want !== undefined && lyricClassNow() !== want) setLyricEngine(want);
      if (C.settings.userLyricOn) persistLyricPref();
    }catch(e){}
    try{
      var avoid = !!(plan.lyric && plan.lyric.mode === 'avoid' && want !== true && !manualPart('lyric'));
      if (body().classList.contains('bm-w21-lyr-avoid') !== avoid) body().classList.toggle('bm-w21-lyr-avoid', avoid);
    }catch(e){}
    setTimeout(function(){ try{ body().classList.remove('bm-w21-snap'); }catch(e){} }, 150);
    try{ var S = W15S(); C.lastSeenApplyTs = (S && S.lastApply) ? (S.lastApply.ts || 0) : 0; }catch(e){}
    updateChip();
    if (popOpen()) renderPop();
    return true;
  }

  function onAutoOff(){
    try{ document.body.classList.remove('bm-w21-lyr-avoid'); }catch(e){}
    C.wantLyricHidden = null;
    if (C.lastAutoHid && C.settings.userLyricOn !== false){
      /* 关闭自动总开关时，把「自动隐藏」还原为用户偏好（显示），并释放这项手动锁（fxcontrol 会从 D 反同步 ul） */
      try{
        var w = w15(), S = W15S();
        if (w){
          if (S && S.lastPreset && S.lastPreset.lyric) S.lastPreset.lyric.hide = false;
          try{ w.setManual('lyric', { hide:false }); w.applyManualPart('lyric'); }catch(e){}
          try{ w.resetManual('lyric'); }catch(e){}
        }
      }catch(e){}
    }
    C.lastAutoHid = false;
    updateChip();
  }

  function direct(trigger){
    C.stats.directs++; C.lastTrigger = trigger || '';
    try{
      var w = w15(), S = W15S();
      if (!w || !S) return { ok:false, reason:'no-w15e' };
      var key = String(S.curKey || curKeyFromMain() || '');
      var id = String(S.curId || '');
      var status = String(S.curStatus || '');
      if (key !== C.curKey){ C.curKey = key; C.curKeyAt = now(); C.noVideoSince = 0; C.pending = null; C.forcedShowSong = ''; C.lastAudioKey = ''; }

      if (autoOff()){
        if (!C.autoWasOff){ C.autoWasOff = true; onAutoOff(); }
        return { ok:false, reason:'auto-off' };
      }
      if (C.autoWasOff){ C.autoWasOff = false; C.lastFeatureRef = null; C.lastId = ''; C.dirty = true; }
      if (manualPart('lyric')) C.wantLyricHidden = null;

      /* 外部（W15-E 自己 / 其它片段）刚重新套用过自动方案 → 以 W21 方案覆盖回来 */
      var la = S.lastApply || null;
      var laTs = la ? (la.ts || 0) : 0;
      var laSrc = la ? String(la.source || '') : '';
      var applyChanged = !!(laTs && laTs !== C.lastSeenApplyTs && laSrc !== 'w21-auto');
      if (applyChanged) C.lastSeenApplyTs = laTs;

      var cand = null, recompute = false;
      if (id && (status === 'ok' || status === 'cached') && S.lastFeature){
        recompute = (S.lastFeature !== C.lastFeatureRef) || (id !== C.lastId) || trigger === 'force' || !!C.dirty;
        if (recompute){
          C.lastFeatureRef = S.lastFeature; C.lastId = id; C.dirty = false;
          var meta = buildMeta(S, key);
          cand = classify(S.lastFeature, meta, C.commit ? C.commit.profile : '');
          cand.id = id; cand.key = key; cand.fp = String(S.curFp || '');
        }
      } else if (!id && key){
        if (!C.noVideoSince) C.noVideoSince = now();
        if ((now() - C.noVideoSince) >= 2200 && C.lastAudioKey !== key){
          C.lastAudioKey = key;
          var meta2 = { hasVideo:false, key:key, id:'audio:' + key, fp:'' };
          cand = classify(null, meta2, C.commit ? C.commit.profile : '');
          cand.id = 'audio:' + key; cand.key = key; cand.fp = '';
        } else {
          scheduleRetry(2260 - (now() - C.noVideoSince));
          refreshWant();
          return { ok:true, reason:'audio-wait' };
        }
      }

      if (cand){
        if (!cand.valid){ refreshWant(); return { ok:true, reason:'invalid-feature' }; }
        var r = consider(cand, now());
        if (r.commit){ applyPlan(cand, trigger); return { ok:true, commit:true, reason:r.reason }; }
        if (applyChanged && C.commit){
          /* v1 套用在我们之后：立刻把 W21 方案重新压回去（同一微任务内，无感） */
          applyPlan(C.commit, 'reapply');
          return { ok:true, commit:false, reason:'reapply' };
        }
        refreshWant();
        return { ok:true, commit:false, reason:r.reason || '' };
      }

      if (applyChanged && C.commit && (!id || C.commit.id === id)){
        applyPlan(C.commit, 'reapply');
        return { ok:true, commit:false, reason:'reapply' };
      }
      refreshWant();
      return { ok:true, reason:'no-change' };
    }catch(e){
      C.stats.errors++; C.stats.lastError = String(e && e.message || e); logErr(e);
      return { ok:false, reason:'err' };
    }
  }

  /* ============================================================
     8) 轻量观察（320ms；只读 4 个字段，无 rAF）：曲目/特征/自动方案/手动锁变化 → direct()
     ============================================================ */
  var watchTimer = 0;
  function watch(){
    if (C.inWatch) return;
    C.inWatch = true;
    try{
      C.stats.watches++;
      syncUserLyricFromBridge();
      var S = W15S(); if (!S){ C.inWatch = false; return; }
      var key = String(S.curKey || curKeyFromMain() || '');
      var id = String(S.curId || '');
      var status = String(S.curStatus || '');
      var la = S.lastApply || null;
      var laTs = la ? (la.ts || 0) : 0;
      var laSrc = la ? String(la.source || '') : '';
      var off = autoOff();
      var sig = [key, id, status, S.lastFeature === C.lastFeatureRef ? 's' : 'n', laTs, laSrc, off ? '1' : '0', manualPart('lyric') ? '1' : '0', C.settings.userLyricOn ? '1' : '0', C.settings.autoHideLyric ? '1' : '0'].join('|');
      if (sig !== C.lastSig){
        C.lastSig = sig;
        direct(off ? 'auto-off' : 'watch');
      } else if (C.commit){
        /* 稳态：仅在避让类/歌词与期望不一致时极轻纠正（不写 DOM 当值相同） */
        var w = effLyricHidden(C.lastPlan);
        if (w !== C.wantLyricHidden) C.wantLyricHidden = w;
      }
    }catch(e){ logErr(e); }
    C.inWatch = false;
  }
  /* ============================================================
     9) 界面：顶栏胶囊 + 面板头部入口 → #bmW21AutoPop（判定说明 + 逐项手动覆盖）
     ============================================================ */
  function shortOf(profile){
    var p = PROFILES[profile]; return p ? p.short : '识别中';
  }
  function profDesc(profile, plan){
    var p = PROFILES[profile]; if (!p) return '—';
    var bits = [];
    bits.push(p.cover.mode === 'hide' ? '封面隐藏' : (p.cover.mode === 'default' ? '封面居中原尺寸' : '角落小封面 ' + Math.round(p.cover.size * 100) + '%'));
    bits.push(p.stage === 'off' ? '外延律动关' : ('外延律动 ' + (p.stage === 'audio_smooth' ? '柔和' : p.stage === 'ncs_neon' ? '霓虹' : '经典') + ' · 长度' + p.ringLen));
    bits.push(p.bgfx.on ? ('背景特效 ' + p.bgfx.alpha + '%') : '背景特效关');
    var lm = plan && plan.lyric ? plan.lyric.mode : p.lyric.mode;
    bits.push(lm === 'hide' ? '歌词自动隐藏(高置信)' : lm === 'avoid' ? '歌词上移避让' : '歌词显示');
    return bits.join(' · ');
  }
  function ensureChip(){
    try{
      if (!$('bmW21AutoChip')){
        var host = document.querySelector('#pmBar .pm-right') || $('pmBar');
        if (host){
          var b = document.createElement('button');
          b.type = 'button'; b.id = 'bmW21AutoChip'; b.className = 'bm-w21-chip';
          b.setAttribute('data-w21-act', 'open');
          b.title = '自动美术风格：查看当前判定与依据 / 逐项手动覆盖';
          b.textContent = '🎨 自动风格：识别中';
          host.appendChild(b);
        }
      }
      if (!$('bmW21AutoHeadBtn')){
        var head = document.querySelector('#bmW18FxPanel .w18-head');
        if (head){
          var hb = document.createElement('button');
          hb.type = 'button'; hb.id = 'bmW21AutoHeadBtn'; hb.className = 'bm-w21-chip';
          hb.setAttribute('data-w21-act', 'open');
          hb.title = '自动美术风格：查看当前判定与依据';
          hb.textContent = '🎨 自动风格';
          var x = head.querySelector('[data-w18-close="fx"], [data-w19-close]');
          if (x && x.parentNode === head) head.insertBefore(hb, x); else head.appendChild(hb);
        }
      }
    }catch(e){}
  }
  function updateChip(){
    try{
      ensureChip();
      var off = autoOff();
      var pr = (C.commit && C.commit.profile) || '';
      var txt = '🎨 自动风格：' + (off ? '已关闭' : (pr ? shortOf(pr) : '识别中'));
      ['bmW21AutoChip', 'bmW21AutoHeadBtn'].forEach(function(id){
        var el = $(id); if (!el) return;
        if (id === 'bmW21AutoHeadBtn') txt = '🎨 自动风格' + (off ? '·关' : (pr ? '·' + shortOf(pr) : ''));
        if (el.textContent !== txt) el.textContent = txt;
        var a = off ? '0' : '1';
        if (el.getAttribute('data-auto') !== a) el.setAttribute('data-auto', a);
        var pf = pr || '';
        if (el.getAttribute('data-profile') !== pf) el.setAttribute('data-profile', pf);
      });
    }catch(e){}
  }
  function popOpen(){ var p = $('bmW21AutoPop'); return !!(p && p.classList.contains('open')); }
  function ensurePop(){
    if ($('bmW21AutoPop')) return $('bmW21AutoPop');
    var p = document.createElement('div');
    p.id = 'bmW21AutoPop'; p.className = 'w21-ui'; p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', '自动美术风格判定');
    p.setAttribute('aria-hidden', 'true');
    body().appendChild(p);
    ['click', 'pointerdown', 'mousedown', 'dblclick', 'wheel', 'touchstart'].forEach(function(ev){
      p.addEventListener(ev, function(e){ try{ e.stopPropagation(); }catch(_e){} }, false);
    });
    p.addEventListener('click', onPopClick);
    p.addEventListener('change', onPopChange);
    return p;
  }
  function partState(part){
    var d = D() || {};
    if (part === 'cover') return { locked: !!(d.cover && d.cover.on), value: (d.cover && d.cover.show === false) ? 'hide' : 'show' };
    if (part === 'ring') return { locked: !!(d.ring && d.ring.on), value: (d.ring && d.ring.value === 'off') ? 'off' : 'on' };
    if (part === 'bgfx') return { locked: !!(d.bgfx && d.bgfx.on), value: (d.bgfx && d.bgfx.enabled === false) ? 'off' : 'on' };
    if (part === 'lyric') return { locked: !!(d.lyric && d.lyric.on), value: (d.lyric && d.lyric.hide) ? 'hide' : 'show' };
    return { locked:false, value:'' };
  }
  function rowHtml(part, name, curTxt, opts){
    var st = partState(part);
    var seg = opts.map(function(o){
      var on = (st.locked ? (st.value === o[1]) : (o[1] === 'auto'));
      return '<button type="button" data-w21-act="' + (o[1] === 'auto' ? 'part-auto' : 'part-set') + '" data-w21-part="' + part + '" data-w21-val="' + o[1] + '" class="' + (on ? 'on' : '') + '">' + o[0] + '</button>';
    }).join('');
    return '<div class="w21-row"><span class="w21-name">' + name + '</span><span class="w21-cur" title="' + curTxt + '">' + curTxt + '</span><span class="w21-seg">' + seg + '</span></div>';
  }
  function renderPop(){
    var pop = ensurePop(); if (!pop) return;
    var off = autoOff();
    var plan = C.lastPlan || (C.commit ? C.commit : null);
    var pr = plan ? plan.profile : '';
    var P = pr ? PROFILES[pr] : null;
    var st = popOpen ? '' : '';
    var reasons = (plan && plan.reasons) ? plan.reasons : [];
    var h = '';
    h += '<div class="w21-head"><strong>🎨 系统自动美术风格</strong><span class="w21-state">' + (off ? '按系统偏好自动调整：已关闭（全部按手动）' : '按系统偏好自动调整：开') + '</span><button type="button" class="w21-x" data-w21-act="close" title="收起（Esc）" aria-label="收起自动风格面板">×</button></div>';
    h += '<div class="w21-card"><div class="w21-ct">当前判定 <span class="w21-tag' + (off ? ' off' : '') + '">' + (off ? '自动已关' : (C.commit ? (C.lastTrigger === 'reapply' ? '已校正' : '已生效') : '识别中')) + '</span>' + (plan && plan.strong ? '<span class="w21-tag">高置信</span>' : '') + '</div>';
    h += '<div class="w21-prof">' + (P ? P.label : '等待画面特征 / 播放歌曲…') + '</div>';
    if (reasons.length) h += '<ul class="w21-reasons">' + reasons.map(function(s){ return '<li>' + escHtml(s) + '</li>'; }).join('') + '</ul>';
    else h += '<div class="w21-tip">播放带画面的视频时用纯 CPU 特征（硬字幕区域 / 内嵌唱片·人像·频谱·封面 / 宽高比 / 分辨率 / 标题）判定；纯音乐则按「封面 + 外延律动」处理。判定带滞回与 2.2s 冷却，不会反复横跳。</div>';
    h += '</div>';
    h += '<div class="w21-card"><div class="w21-ct">分项手动覆盖（手动锁永远优先于自动）</div>';
    h += rowHtml('cover', '封面', plan ? (plan.cover.mode === 'hide' ? '自动：隐藏' : plan.cover.mode === 'default' ? '自动：居中默认' : '自动：角落小封面') : '自动', [['自动','auto'],['显示','show'],['隐藏','hide']]);
    h += rowHtml('ring', '外延律动', plan ? (plan.stage === 'off' ? '自动：关' : '自动：' + plan.stage + ' · ' + plan.ringLen) : '自动', [['自动','auto'],['开','on'],['关','off']]);
    h += rowHtml('bgfx', '背景特效', plan ? (plan.bgfx.on ? '自动：开 ' + plan.bgfx.alpha + '%' : '自动：关') : '自动', [['自动','auto'],['开','on'],['关','off']]);
    h += rowHtml('lyric', '程序歌词', plan ? (plan.lyric.mode === 'hide' ? '自动：高置信硬字幕歌词→淡出隐藏' : plan.lyric.mode === 'avoid' ? '自动：上移避让（保持显示）' : '自动：显示') : '自动', [['自动','auto'],['显示','show'],['隐藏','hide']]);
    h += '<label class="w21-chk"><input type="checkbox" id="bmW21AutoHideChk"' + (C.settings.autoHideLyric !== false ? ' checked' : '') + '> 底部高置信（≥78%）硬字幕歌词出现时自动淡出程序歌词（中置信只上移避让，不隐藏）</label>';
    h += '<div class="w21-actions"><button type="button" class="w21-btn ' + (off ? '' : 'pink') + '" data-w21-act="toggle-auto" data-on="' + (off ? '0' : '1') + '">按系统偏好自动调整：' + (off ? '关' : '开') + '</button><button type="button" class="w21-btn ghost" data-w21-act="reset-all">恢复自动（清除手动锁定）</button></div>';
    h += '</div>';
    h += '<div class="w21-card"><div class="w21-ct">自动策略说明</div><div class="w21-tip">· 有 MV 时以画面为本：清晰 MV 背景，外延律动只收在封面一侧的小角落，不满屏铺特效，让人一眼看出这是音乐视频；<br>· 画面自带唱片 / 专辑封面 / 频谱 → 程序封面与外延律动主动退让；<br>· 硬字幕：只保字、不开满屏特效；底部且高置信才隐藏程序歌词，中置信仅上移避让，顶部字幕不隐藏歌词；<br>· 纯音乐 / 无画面 → 封面 + 外延律动 + 背景特效才是主场；<br>· 自动切换去掉了整层闪动动画，并消除 900ms 的图层拉锯与节流误判，切歌/切方案不再闪烁；<br>· 任何一项手动设置后，自动不再覆盖它；关闭总开关会把当前状态固化为手动。</div></div>';
    pop.innerHTML = h;
  }
  function escHtml(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[c]; }); }
  function openPop(){
    var pop = ensurePop(); if (!pop) return false;
    if (popOpen()){ renderPop(); return true; }
    C.stats.popOpens++;
    renderPop();
    pop.classList.add('open'); pop.setAttribute('aria-hidden', 'false');
    return true;
  }
  function closePop(){ var p = $('bmW21AutoPop'); if (p){ p.classList.remove('open'); p.setAttribute('aria-hidden', 'true'); } return true; }
  function togglePop(){ return popOpen() ? closePop() : openPop(); }
  function toggleAuto(){
    var on = !autoOff();
    try{ if (window.__bmFxCtlW18 && typeof window.__bmFxCtlW18.setAuto === 'function'){ window.__bmFxCtlW18.setAuto(!on); return true; } }catch(e){}
    try{ var cb = $('bmW15eAutoOn'); if (cb && cb.checked !== !on){ cb.click(); return true; } }catch(e){}
    return false;
  }
  function resetAll(){
    try{ if (window.__bmFxCtlW18 && typeof window.__bmFxCtlW18.resetAllLocks === 'function'){ window.__bmFxCtlW18.resetAllLocks(); return true; } }catch(e){}
    try{ var w = w15(); if (w && w.resetAllManual){ w.resetAllManual(); return true; } }catch(e){}
    return false;
  }
  function setPart(part, val){
    var w = w15(); if (!w || typeof w.setManual !== 'function') return false;
    var plan = C.lastPlan || C.commit || null;
    try{
      if (part === 'cover'){
        var d = D(); var cur = (d && d.cover) ? d.cover : { x:0.03, y:0.68, size:0.20 };
        var pShow = plan && plan.cover && plan.cover.mode !== 'hide';
        w.setManual('cover', { show: val === 'show', x: (plan && plan.cover && plan.cover.show ? clamp(plan.cover.left, 0, 1) : cur.x), y: (plan && plan.cover && plan.cover.show ? clamp(plan.cover.top, 0, 1) : cur.y), size: (plan && plan.cover && plan.cover.show ? clamp(plan.cover.size, 0.08, 0.75) : cur.size) });
        return true;
      }
      if (part === 'ring'){
        var v = (val === 'on') ? ((plan && plan.stage && plan.stage !== 'off') ? plan.stage : 'mc_ring') : 'off';
        w.setManual('ring', { value: v });
        return true;
      }
      if (part === 'bgfx'){
        var b = (plan && plan.bgfx) ? plan.bgfx : { style:'wmp_bars_waves', alpha:50 };
        w.setManual('bgfx', { enabled: val === 'on', style: b.style || 'wmp_bars_waves', alpha: b.alpha || 50, blend: b.blend || 'screen' });
        return true;
      }
      if (part === 'lyric'){
        w.setManual('lyric', { hide: val === 'hide' });
        C.wantLyricHidden = null;
        return true;
      }
    }catch(e){ logErr(e); }
    return false;
  }
  function onPopClick(e){
    var t = e.target && e.target.closest ? e.target.closest('[data-w21-act]') : null;
    if (!t) return;
    try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
    var act = t.getAttribute('data-w21-act');
    if (act === 'open'){ togglePop(); return; }
    if (act === 'close'){ closePop(); return; }
    if (act === 'toggle-auto'){ toggleAuto(); setTimeout(function(){ direct('force'); renderPop(); updateChip(); }, 80); renderPop(); return; }
    if (act === 'reset-all'){ resetAll(); setTimeout(function(){ direct('force'); renderPop(); updateChip(); }, 120); renderPop(); return; }
    if (act === 'part-auto'){
      var p1 = t.getAttribute('data-w21-part');
      try{ if (w15() && w15().resetManual) w15().resetManual(p1); }catch(_e2){}
      if (p1 === 'lyric') C.wantLyricHidden = null;
      setTimeout(function(){ try{ direct('force'); }catch(_e3){} renderPop(); updateChip(); }, 40);
      renderPop(); return;
    }
    if (act === 'part-set'){
      var p2 = t.getAttribute('data-w21-part'), v2 = t.getAttribute('data-w21-val');
      setPart(p2, v2);
      setTimeout(function(){ try{ direct('force'); }catch(_e4){} renderPop(); updateChip(); }, 40);
      renderPop(); return;
    }
  }
  function onPopChange(e){
    var t = e.target;
    if (t && t.id === 'bmW21AutoHideChk'){
      C.settings.autoHideLyric = !!t.checked; saveSettings();
      try{ direct('force'); }catch(_e){}
      renderPop();
    }
  }
  function bindGlobalUi(){
    try{
      document.addEventListener('click', function(e){
        var t = e.target && e.target.closest ? e.target.closest('#bmW21AutoChip, #bmW21AutoHeadBtn, [data-w21-open]') : null;
        if (!t) return;
        try{ e.preventDefault(); }catch(_e){}
        togglePop();
      }, true);
      window.addEventListener('keydown', function(e){
        if (!popOpen()) return;
        if (e.key === 'Escape' || e.key === 'Esc'){
          try{ e.preventDefault(); e.stopPropagation(); if (e.stopImmediatePropagation) e.stopImmediatePropagation(); }catch(_e){}
          closePop();
        }
      }, true);
      document.addEventListener('pointerdown', function(e){
        if (!popOpen()) return;
        var t = e.target;
        if (t && t.closest && (t.closest('#bmW21AutoPop') || t.closest('#bmW21AutoChip') || t.closest('#bmW21AutoHeadBtn'))) return;
        closePop();
      }, true);
      /* 用户手动点歌词按钮/面板项：记录点击窗口（避免守卫误判为自动切换）并同步用户歌词偏好 */
      document.addEventListener('click', function(e){
        var t = e.target && e.target.closest ? e.target.closest('#fxsLyrBtn, #fltToggleOn, #bmW15eKeepLyric, [data-w15-lyric], [data-w18-f="lyricMode"], #btnLyric, #btnLyricHide, #btnBarLyric, [data-w21-lyric]') : null;
        if (!t) return;
        C.userLyricClickUntil = now() + 900;
        setTimeout(function(){ try{ syncUserLyricFromBridge(); refreshWant(); updateChip(); if (popOpen()) renderPop(); }catch(_e){} }, 90);
      }, true);
      document.addEventListener('keydown', function(e){
        try{
          if (!e || (e.key !== 'y' && e.key !== 'Y')) return;
          var t = e.target;
          if (t && /INPUT|TEXTAREA|SELECT/.test(t.tagName || '')) return;
          C.userLyricClickUntil = now() + 900;
          setTimeout(function(){ try{ syncUserLyricFromBridge(); refreshWant(); updateChip(); if (popOpen()) renderPop(); }catch(_e){} }, 90);
        }catch(_e){}
      }, true);
    }catch(e){ logErr(e); }
  }

  /* 监听 /api/playmodes/subtitle_region 响应：W15-E 的 v1 方案落地后，立刻在下一拍（绘制前）按 W21 判定覆盖 */
  function installFetchSnoop(){
    if (window.__bmW15E) return; /* W25 去冗余 fetch 包装层：由 W15-E/W24 与 W21 watch 对账 */
    try{
      if (typeof window.fetch !== 'function' || window.fetch.__w21snoop) return;
      var prev = window.fetch;
      var wrapped = function(input, init){
        var p = prev.apply(this, arguments);
        try{
          var url = String((input && input.url) || input || '');
          if (url.indexOf('/api/playmodes/subtitle_region') >= 0 && p && typeof p.then === 'function'){
            p.then(function(resp){
              try{
                if (resp && typeof resp.clone === 'function'){
                  resp.clone().json().then(function(){ setTimeout(function(){ try{ direct('fetch'); }catch(e){} }, 0); }).catch(function(){});
                }
              }catch(e){}
            }).catch(function(){});
          }
        }catch(e){}
        return p;
      };
      wrapped.__w21snoop = true;
      window.fetch = wrapped;
    }catch(e){}
  }

  /* ============================================================
     10) 初始化 / 对外 API
     ============================================================ */
  function init(){
    if (C.ready) return;
    installFetchSnoop();
    loadSettings();
    /* 推断用户歌词偏好：W15-E 手动锁里若明确「强制隐藏」才算用户想关；其它情况（含上次会话被自动隐藏写坏的 LS）按用户想开处理 */
    try{
      var d = D();
      if (d && d.lyric && d.lyric.on) C.settings.userLyricOn = !d.lyric.hide;
      var raw = safeJson((function(){ try{ return localStorage.getItem(LS_KEY); }catch(e){ return null; } })(), null);
      if (!raw || raw.userLyricOn === undefined){
        /* 没有本片段记录：按上面推断值落一次盘 */
        saveSettings();
      }
    }catch(e){}
    try{
      var B = window.__bmLyrBridge;
      if (B && B.fx){
        /* 若是旧会话被自动隐藏写坏（非手动锁 + fxsLyrCfg.on=false）→ 恢复为用户偏好 */
        if (!manualPart('lyric') && C.settings.userLyricOn && B.fx.on === false){ B.fx.on = true; }
        C.lastSeenFxOn = !!B.fx.on;
      }
    }catch(e){}
    bindStageObserver();
    installBlankNeutralizer();
    bindGlobalUi();
    C.wantLyricHidden = effLyricHidden(null);   // 启动即进入守卫态：任何 v1 自动显隐在微任务内被纠正
    C.ready = true;
    ensureChip();
    updateChip();
    direct('init');
    try{ watchTimer = setInterval(function(){ try{ watch(); }catch(e){} }, 320); }catch(e){}
    setTimeout(function(){ try{ ensureChip(); updateChip(); }catch(e){} }, 500);
    setTimeout(function(){ try{ ensureChip(); updateChip(); direct('late'); }catch(e){} }, 1800);
  }

  function getState(){
    var plan = C.lastPlan || C.commit || null;
    var off = autoOff();
    return {
      version: VERSION, ready: C.ready,
      auto: !off,
      curKey: C.curKey,
      profile: (C.commit && C.commit.profile) || '',
      short: (C.commit && C.commit.profile) ? shortOf(C.commit.profile) : '',
      label: (plan && plan.label) || '',
      reasons: (plan && plan.reasons) ? plan.reasons.slice() : [],
      plan: plan ? {
        profile: plan.profile, stage: plan.stage, ringLen: plan.ringLen, stageBg: plan.stageBg,
        bgfx: plan.bgfx, coverFrame: plan.coverFrame, cover: plan.cover, lyric: plan.lyric,
        strong: !!plan.strong, aspect: plan.aspect, vertical: !!plan.vertical
      } : null,
      commitAt: C.lastCommitAt, pending: C.pending ? { profile: C.pending.profile, n: C.pending.n } : null,
      wantLyricHidden: C.wantLyricHidden,
      userLyricOn: C.settings.userLyricOn !== false,
      autoHideLyric: C.settings.autoHideLyric !== false,
      manualLyric: manualPart('lyric'),
      manual: (function(){ var d = D() || {}; var o = {}; Object.keys(d).forEach(function(k){ o[k] = !!(d[k] && d[k].on); }); return o; })(),
      forcedShowSong: C.forcedShowSong || '',
      lastAutoHid: !!C.lastAutoHid,
      lastTrigger: C.lastTrigger || '',
      lastApply: C.lastApplyRes ? safeJson(JSON.stringify(C.lastApplyRes), null) : null,
      lastPlanClass: plan ? profDesc(plan.profile, plan) : '',
      minHold: C.minHold
    };
  }

  window.__bmW21Auto = {
    version: VERSION,
    get ready(){ return C.ready; },
    classify: classify,
    profiles: PROFILE_KEYS.slice(),
    profileTable: (function(){ var o = {}; PROFILE_KEYS.forEach(function(k){ o[k] = safeJson(JSON.stringify(PROFILES[k]), null); }); return o; })(),
    get: getState,
    getStats: function(){
      var s = safeJson(JSON.stringify(C.stats), {}); s.errors = ERR.slice(); s.popOpen = popOpen();
      return s;
    },
    direct: function(trigger){ return direct(trigger || 'manual'); },
    open: openPop, close: closePop, toggle: togglePop,
    toggleAuto: toggleAuto, resetAll: resetAll, setPart: setPart,
    setAutoHideLyric: function(on){ C.settings.autoHideLyric = !!on; saveSettings(); direct('force'); renderPop(); return true; },
    _setStrip: function(on){ C.diag.noStrip = (on === false); return true; },
    _setMinHold: function(ms){ C.minHold = Math.max(200, num(ms, 2200)); return C.minHold; },
    _reset: function(){ C.commit = null; C.pending = null; C.lastCommitAt = 0; C.lastFeatureRef = null; C.lastId = ''; C.lastSig = ''; C.lastSeenApplyTs = 0; C.dirty = true; C.curKey = ''; C.noVideoSince = 0; C.lastAudioKey = ''; C.forcedShowSong = ''; C.lastAutoHid = false; C.lastPlan = null; C.lastPreset = null; try{ clearTimeout(C.dirTimer); }catch(e){} C.wantLyricHidden = effLyricHidden(null); try{ body().classList.remove('bm-w21-lyr-avoid'); }catch(e){} updateChip(); if (popOpen()) renderPop(); return true; },
    _forceRefresh: function(){ C.lastFeatureRef = null; C.lastId = ''; C.lastSig = ''; return direct('force'); },
    _errors: ERR
  };

  function boot(){
    try{ init(); }catch(e){ logErr(e); C.stats.lastError = 'init:' + String(e && e.message || e); }
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
  /* 依赖（W15-E / renderBus）若稍晚就绪：最多 40 次 × 150ms 等待后重试初始化 */
  var bootTry = 0;
  var bootTimer = setInterval(function(){
    bootTry++;
    if (C.ready && window.__bmW15E && window.__bmRenderBus){ clearInterval(bootTimer); return; }
    if (!C.ready || !window.__bmW15E){
      if (window.__bmW15E && window.__bmRenderBus){ try{ if (!C.ready) init(); }catch(e){} }
      if (bootTry > 40) clearInterval(bootTimer);
    }
  }, 150);
})();
