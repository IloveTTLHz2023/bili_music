
/* ============================================================================
   W50-UIBRIDGE（mod_uibridge_w50.html）MCP / 大模型 → 前端 UI 指令桥 · 前端执行端
   子代理：舞台/美术/MCP 视觉控制。自包含单 script（id="bmUiBridgeJs"），IIFE 幂等（window.__bmUiBridge）。

   做什么：
     1) 轮询 GET /api/ui/commands?after=<seq>&wait=900（页面隐藏时暂停，恢复可见立即续拉；失败指数退避，最长 15s）
     2) 依次执行白名单动作（见下方 exec switch）：只调用播放器既有公开 API / 既有控件 click / 既有 change|input 事件，
        不重写任何播放器逻辑，不直接改用户曲库/账号/记录；不弹浏览器原生对话框
     3) 每个结果 POST /api/ui/command_result（后端写 ui_commands.jsonl 审计），并写入 window.__bmUiBridge.log 环形缓冲 + console.info('[bmUiBridge]', ...)
     4) 心跳 POST /api/ui/state（可见 5s / 隐藏 20s + 每次命令完成后 120ms）：上报当前舞台/歌词/主题/特效/播放/面板状态，供 MCP 只读 ui_get_state / stage_get_state
   安全：白名单动作 + 白名单参数值（后端 ui_bridge_api.py 与 MCP server 双层校验）；未在列表里的 action 直接返回 unsupported_action 不执行。
   幂等/性能：仅 1 个轮询 setTimeout 链 + 1 个心跳 setTimeout 链（均为网络 I/O，无 rAF、无常驻计算）。
   ============================================================================ */
(function(){
  if (window.__bmUiBridge && window.__bmUiBridge.version) return;
  'use strict';
  var VERSION = 'ui-bridge-fe-1.1.0';
  var API = '/api/ui';
  var SESSION = 'tab-' + Math.random().toString(36).slice(2, 8);
  var SEQ_KEY = 'bm_uibridge_cursor_v1';
  var POLL_WAIT_MS = 900;
  var POLL_GAP_MS = 80;
  var HEARTBEAT_MS = 5000;
  var HEARTBEAT_HIDDEN_MS = 20000;
  var PRESETS = ['auto', 'mv_clean', 'gmv_badge', 'ktv_stage', 'stagger_lr', 'immersive_ring', 'minimal_side'];
  var THEMES = ['nebula', 'sakura', 'ocean', 'ember', 'crimson', 'mood'];
  var st = { cursor: 0, booted: false, fetching: false, failCount: 0, lastError: '', execCount: 0, lastAt: 0, lastResult: null, logs: [], pollTimer: 0, hbTimer: 0 };
  try{ st.cursor = Number(sessionStorage.getItem(SEQ_KEY) || 0) || 0; }catch(e){ st.cursor = 0; }

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qs(sel){ try{ return document.querySelector(sel); }catch(e){ return null; } }
  function nowMs(){ return Date.now(); }
  function r2(v){ v = Number(v); return isFinite(v) ? Math.round(v * 100) / 100 : 0; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function asClipped(v, n){ return String(v == null ? '' : v).slice(0, n || 120); }
  function fire(el, type){ if (!el) return false; try{ el.dispatchEvent(new Event(type, { bubbles: true })); return true; }catch(e){ return false; } }
  function clickEl(el){ if (!el) return false; try{ el.click(); return true; }catch(e){ return false; } }
  function fail(code, extra){
    var o = { ok: false, error: String(code || 'failed') };
    if (extra) o.result = extra;
    return o;
  }
  function saveCursor(){ try{ sessionStorage.setItem(SEQ_KEY, String(st.cursor || 0)); }catch(e){} }

  /* ---------------- 控件操作小工具（复用既有控件自己的 change/input 监听） ---------------- */
  function setSelect(sel, val, allowed){
    var el = qs(sel);
    if (!el) return { ok: false, error: 'control_not_found', detail: sel };
    var v = String(val);
    if (allowed && allowed.indexOf(v) < 0) return { ok: false, error: 'invalid_value', detail: sel, allowed: allowed };
    el.value = v;
    if (String(el.value) !== v) return { ok: false, error: 'value_not_accepted', detail: sel, value: v };
    fire(el, 'change');
    return { ok: true, value: String(el.value) };
  }
  function setCheckbox(sel, val){
    var el = qs(sel);
    if (!el) return { ok: false, error: 'control_not_found', detail: sel };
    el.checked = !!val;
    fire(el, 'change');
    return { ok: true, checked: !!el.checked };
  }
  function setRange(sel, val, evt){
    var el = qs(sel);
    if (!el) return { ok: false, error: 'control_not_found', detail: sel };
    el.value = String(val);
    fire(el, evt || 'input');
    return { ok: true, value: Number(el.value) };
  }
  function audioEl(){ return $('audio'); }

  /* ---------------- 状态采集（供 MCP ui_get_state / stage_get_state 只读缓存） ---------------- */
  function lyricShownNow(){
    try{ if (window.__bmLyrBridge && typeof window.__bmLyrBridge.lyricShownNow === 'boolean') return window.__bmLyrBridge.lyricShownNow; }catch(e){}
    try{ if (typeof window.__bmLyricGetShown === 'function') return !!window.__bmLyricGetShown(); }catch(e){}
    return null;
  }
  function collectState(){
    var M = window.__bmMain || null;
    var sa = window.__bmStageAuto || null;
    var au = audioEl();
    var curKey = '';
    try{ curKey = String((M && M.curKey) || ''); }catch(e){}
    var title = '', upper = '';
    try{ var it = (M && M.byKey && curKey) ? M.byKey.get(curKey) : null; if (it){ title = String(it.title || ''); upper = String(it.upper || ''); } }catch(e){}
    var stage = null;
    try{
      if (sa && typeof sa.get === 'function'){
        var g = sa.get() || {};
        stage = {
          ready: !!g.ready, preset: g.preset || '', presetLabel: g.presetLabel || '', mode: g.mode || '', w21Profile: g.w21Profile || '',
          auto: !!g.auto, layoutAuto: !!g.layoutAuto, avoidOn: !!g.avoidOn, intensity: g.intensity, manualPreset: g.manualPreset || '',
          cover: g.cover ? { show: !!g.cover.show, style: g.cover.style || '', zone: g.cover.zone || '', size: r2(g.cover.size), left: r2(g.cover.left), top: r2(g.cover.top) } : null,
          ring: g.ring ? { on: !!g.ring.on, style: g.ring.style || '', len: g.ring.len } : null,
          bgfx: g.bgfx ? { on: !!g.bgfx.on, style: g.bgfx.style || '', alpha: g.bgfx.alpha } : null,
          lyric: g.lyric ? { show: !!g.lyric.show, mode: g.lyric.mode || '', fsPx: g.lyric.fsPx, scale: g.lyric.scale } : null,
          reasons: (g.reasons || []).slice(0, 6), avoidReasons: (g.avoidReasons || []).slice(0, 4)
        };
      }
      if (sa && typeof sa.getStageDecision === 'function'){
        var d = sa.getStageDecision() || {};
        stage = stage || {};
        stage.decision = { style: d.style || '', styleLabel: d.styleLabel || '', layout: d.layout || '', layoutLabel: d.layoutLabel || '', w21Profile: d.w21Profile || '',
          confidence: d.confidence || 0, applied: !!d.applied, blockedBy: d.blockedBy || '', enabled: !!d.enabled, lowConfidence: !!d.lowConfidence,
          llmSuggested: !!d.llmSuggested, genreStages: d.genreStages || '', reasons: (d.reasons || []).slice(0, 6) };
      }
    }catch(e){ stage = stage || null; }
    var lyric = null;
    try{
      var kl = window.__bmKtvLyric, lu = window.__bmLyricUnified;
      var ks = (kl && typeof kl.state === 'function') ? kl.state() : null;
      var us = (lu && typeof lu.getState === 'function') ? lu.getState() : null;
      var rng = $('rngLyricScale');
      lyric = { layout: ks ? (ks.layout || '') : '', switchMode: ks ? (ks.switch || '') : '', fontScale: rng ? Number(rng.value) : null,
        phonetic: us ? !!us.phon : null, translate: us ? !!us.tr : null, trad: us ? !!us.trad : null, shown: lyricShownNow() };
    }catch(e){ lyric = null; }
    var ui = null;
    try{
      var selBg = $('selBgMode'), selCv = $('selCoverMode'), selFx = $('selFxCoverMode'), rngBlur = $('rngBgBlur'), trCk = $('uiTransToggle');
      var mt = window.__bmMotionTheme;
      var bodyEl = document.body || null;
      ui = {
        theme: bodyEl ? String(bodyEl.getAttribute('data-theme') || '') : '',
        lum: bodyEl ? String(bodyEl.getAttribute('data-lum') || '') : '',
        bg_mode: selBg ? String(selBg.value) : '', cover_mode: selCv ? String(selCv.value) : '', fx_cover_mode: selFx ? String(selFx.value) : '',
        bg_blur: rngBlur ? Number(rngBlur.value) : null,
        motion: (mt && typeof mt.state === 'function') ? String((mt.state() || {}).motion || '') : '',
        ui_trans_anim: trCk ? !!trCk.checked : null
      };
    }catch(e){ ui = null; }
    var effects = null;
    try{
      var bx = window.__bmCoverFxW21, db = window.__bmDmBridge;
      var bs = (bx && typeof bx.get === 'function') ? bx.get() : null;
      effects = { beat: bs ? { enabled: !!bs.enabled, strength: bs.strength, mode: bs.mode || '', scene: bs.scene || '' } : null,
        danmaku: (db && db.cfg) ? !!db.cfg.on : null, dm_zone: (db && db.zone) || '' };
    }catch(e){ effects = null; }
    var panels = {};
    try{
      var s2 = window.__bmS2; panels.settings = !!(s2 && typeof s2.state === 'function' && (s2.state() || {}).open);
      try{ if (window.__bmW21Auto && typeof window.__bmW21Auto.get === 'function'){ var w21 = window.__bmW21Auto.get(); panels.stage_auto = !!(w21 && w21.popOpen === true); } }catch(e2){}
      var lcp = $('bmLyricConsolePanel'); panels.lyric_console = !!(lcp && lcp.classList && lcp.classList.contains('bmlt-on'));
      var fc = window.__bmFxCtlW18;
      if (fc && typeof fc.panelState === 'function'){ var fps = fc.panelState() || {}; panels.fx_control = !!(fps.open || fps.visible); }
      var mon = $('bmMonConsoleModal');
      panels.monitor = !!(mon && mon.classList && (mon.classList.contains('bm-mc-open') || mon.classList.contains('on') || mon.classList.contains('open') || mon.classList.contains('show')));
      panels.mixer = !!(function(){ var mp = $('mixerPop'); return mp && mp.classList && (mp.classList.contains('on') || mp.classList.contains('open')); })();
    }catch(e){}
    return {
      ts: nowMs(), page: { hidden: !!document.hidden, visibility: String(document.visibilityState || ''), path: asClipped((location && location.pathname) || '', 60) },
      playing: au ? !au.paused : null, paused: au ? !!au.paused : null, pos: au ? r2(au.currentTime) : null,
      duration: au && isFinite(au.duration) ? r2(au.duration) : null, volume: au ? r2(au.volume) : null, muted: au ? !!au.muted : null,
      cur_key: asClipped(curKey, 80), title: asClipped(title, 120), upper: asClipped(upper, 60),
      stage: stage, lyric: lyric, ui: ui, effects: effects, panels: panels,
      bridge: { version: VERSION, session: SESSION, cursor: st.cursor, exec_count: st.execCount, last_error: st.lastError }
    };
  }

  /* ---------------- 动作执行（白名单；只调既有 API / 既有控件） ---------------- */
  function doStageSetLayout(a){
    var sa = window.__bmStageAuto;
    if (!sa || typeof sa.setPreset !== 'function') return fail('stage_auto_unavailable');
    var preset = String(a.preset || 'auto');
    if (PRESETS.indexOf(preset) < 0) return fail('unknown_preset', { allowed: PRESETS });
    var r = sa.setPreset(preset, { manual: true });
    if (r && r.ok === false) return fail(r.error || 'set_preset_failed', r);
    var now = (typeof sa.get === 'function') ? (sa.get() || {}) : {};
    return { ok: true, result: { requested: preset, preset: now.preset || (r && r.preset) || '', presetLabel: now.presetLabel || '', manualPreset: now.manualPreset || '', auto: !!now.auto, transitionId: (r && r.transitionId) || 0 } };
  }
  function doStageAutoSet(a){
    var sa = window.__bmStageAuto;
    if (!sa) return fail('stage_auto_unavailable');
    var out = {}, did = [];
    if (typeof a.layout_auto === 'boolean' && typeof sa.setLayoutAuto === 'function'){ out.layout_auto = !!sa.setLayoutAuto(a.layout_auto); did.push('layout_auto'); }
    if (a.intensity != null && typeof sa.setIntensity === 'function'){ out.intensity = sa.setIntensity(Number(a.intensity)); did.push('intensity'); }
    if (typeof a.avoid === 'boolean' && typeof sa.setAvoid === 'function'){ out.avoid = !!sa.setAvoid(a.avoid); did.push('avoid'); }
    if (a.part_auto && typeof a.part_auto === 'object' && typeof sa.setPartAuto === 'function'){
      var parts = ['ring', 'bgfx', 'cover', 'lyric'];
      for (var i = 0; i < parts.length; i++){
        var pk = parts[i];
        if (typeof a.part_auto[pk] === 'boolean'){ out['part_auto_' + pk] = !!sa.setPartAuto(pk, a.part_auto[pk]); did.push('part_auto.' + pk); }
      }
    }
    var genreCfg = {}, genreDid = false;
    if (typeof a.genre_enabled === 'boolean'){ genreCfg.enabled = a.genre_enabled; genreDid = true; }
    if (typeof a.genre_allow_llm === 'boolean'){ genreCfg.allowLLM = a.genre_allow_llm; genreDid = true; }
    if (a.genre_overrides && typeof a.genre_overrides === 'object'){ genreCfg.overrides = a.genre_overrides; genreDid = true; }
    if (genreDid){
      if (!window.__bmStageGenre || typeof window.__bmStageGenre.setConfig !== 'function') return fail('stage_genre_unavailable');
      out.genre = window.__bmStageGenre.setConfig(genreCfg);
      did.push('genre');
      try{ if (typeof sa.reapply === 'function' && !sa.get().manualPreset) sa.reapply(); }catch(e){}
    }
    if (!did.length) return fail('no_stage_args', { allowed: ['layout_auto', 'intensity', 'avoid', 'part_auto', 'genre_enabled', 'genre_allow_llm', 'genre_overrides'] });
    try{ out.decision = (typeof sa.getStageDecision === 'function') ? sa.getStageDecision() : null; }catch(e){}
    return { ok: true, result: out };
  }
  function doStageGenreConfig(a){
    var g = window.__bmStageGenre;
    if (!g || typeof g.setConfig !== 'function') return fail('stage_genre_unavailable');
    var patch = {};
    if (typeof a.enabled === 'boolean') patch.enabled = a.enabled;
    if (typeof a.allow_llm === 'boolean') patch.allowLLM = a.allow_llm;
    if (a.reset_overrides === true) patch.reset_overrides = true;
    else if (a.overrides && typeof a.overrides === 'object') patch.overrides = a.overrides;
    if (!Object.keys(patch).length) return fail('no_genre_args', { allowed: ['enabled', 'allow_llm', 'overrides', 'reset_overrides'] });
    var cfg = g.setConfig(patch);
    var sa = window.__bmStageAuto;
    try{ if (sa && typeof sa.reapply === 'function' && sa.get && !sa.get().manualPreset) sa.reapply(); }catch(e){}
    return { ok: true, result: { config: cfg, decision: (sa && typeof sa.getStageDecision === 'function') ? sa.getStageDecision() : null } };
  }
  function doLyricStyleSet(a){
    var out = {}, errs = [], did = [];
    if (a.layout != null && a.layout !== ''){
      var kl = window.__bmKtvLyric;
      if (!kl || typeof kl.setLayout !== 'function') errs.push('ktv_lyric_unavailable');
      else { try{ kl.setLayout(String(a.layout)); out.layout = String(a.layout); did.push('layout'); }catch(e){ errs.push('layout_failed'); } }
    }
    if (a['switch'] != null && a['switch'] !== ''){
      var ks = window.__bmKtvLyric;
      if (!ks || typeof ks.setSwitch !== 'function') errs.push('ktv_lyric_unavailable');
      else { try{ ks.setSwitch(String(a['switch'])); out['switch'] = String(a['switch']); did.push('switch'); }catch(e2){ errs.push('switch_failed'); } }
    }
    var lu = window.__bmLyricUnified;
    var umap = [['phonetic', 'phon'], ['translate', 'tr'], ['trad', 'trad']];
    for (var i = 0; i < umap.length; i++){
      var ak = umap[i][0], uk = umap[i][1];
      if (typeof a[ak] === 'boolean'){
        if (!lu || typeof lu.set !== 'function'){ errs.push('lyric_unified_unavailable'); continue; }
        try{ lu.set(uk, a[ak]); out[ak] = a[ak]; did.push(ak); }catch(e3){ errs.push(ak + '_failed'); }
      }
    }
    if (a.font_scale != null && a.font_scale !== ''){
      var fs = Math.round(clamp(a.font_scale, 0.8, 1.8) * 10) / 10;
      var r = setRange('#rngLyricScale', fs, 'input');
      if (r.ok){ out.font_scale = r.value; did.push('font_scale'); } else errs.push('font_scale:' + r.error);
    }
    if (typeof a.hidden === 'boolean'){
      var wantShow = !a.hidden;
      var curShow = lyricShownNow();
      if (curShow === null){ errs.push('lyric_toggle_unavailable'); }
      else if (curShow === wantShow){ out.hidden = a.hidden; did.push('hidden'); }
      else {
        var tg = qs('[data-w14-act="lyricToggle"]');
        if (tg && clickEl(tg)){ out.hidden = a.hidden; did.push('hidden'); }
        else errs.push('lyric_toggle_not_found');
      }
    }
    if (!did.length && !errs.length) return fail('no_lyric_args', { allowed: ['layout', 'switch', 'phonetic', 'translate', 'trad', 'font_scale', 'hidden'] });
    if (errs.length && !did.length) return fail('lyric_style_failed', { errors: errs });
    return { ok: true, result: { applied: out, errors: errs } };
  }
  function doUiSetTheme(a){
    var out = {}, did = [];
    if (a.theme != null && a.theme !== ''){
      var th = String(a.theme);
      if (THEMES.indexOf(th) < 0) return fail('unknown_theme', { allowed: THEMES });
      var chip = qs('#lookThemeChips [data-theme="' + th + '"]');
      if (chip && clickEl(chip)){ out.theme = th; did.push('theme'); }
      else return fail('theme_control_not_found');
    }
    if (a.lum != null && a.lum !== ''){
      var lm = String(a.lum);
      if (lm !== 'dark' && lm !== 'light') return fail('unknown_lum', { allowed: ['dark', 'light'] });
      var lc = qs('#lookLumChips [data-lum="' + lm + '"]');
      if (lc && clickEl(lc)){ out.lum = lm; did.push('lum'); }
      else return fail('lum_control_not_found');
    }
    if (!did.length) return fail('no_theme_args', { allowed: ['theme', 'lum'] });
    var bodyEl = document.body;
    out.now = { theme: bodyEl ? String(bodyEl.getAttribute('data-theme') || '') : '', lum: bodyEl ? String(bodyEl.getAttribute('data-lum') || '') : '' };
    return { ok: true, result: out };
  }
  var UI_APPEAR = {
    cover_mode: { sel: '#selCoverMode', vals: ['plain', 'vinyl', 'cd', 'pulse'] },
    fx_cover_mode: { sel: '#selFxCoverMode', vals: ['mv', 'plain', 'vinyl', 'cd', 'pulse'] },
    bg_mode: { sel: '#selBgMode', vals: ['default', 'mv', 'fx', 'lyric'] },
    fx_bg_mode: { sel: '#selFxBg', vals: ['solid', 'mv', 'mvblur', 'wallpaper'] },
    auto_hue: { sel: '#selAutoHue', vals: ['0', '1'] },
    lyric_fill_mode: { sel: '#fltFillMode', vals: ['accent', 'theme', 'mood', 'custom', 'invert'] },
    lyric_anim: { sel: '#selFxLyricAnim', vals: ['fade', 'none', 'rise', 'blur', 'slide'] },
    bg_blur: { range: '#rngBgBlur', min: 0, max: 60, step: 1 },
    ui_trans_anim: { cb: '#uiTransToggle' },
    motion: { motionVals: ['auto', 'on', 'reduced', 'off'] },
    /* W52 深层设置：全部映射既有控件 / 既有公开 API；键与范围由后端 ui_bridge_api.APPEAR_VALUES 同规则校验 */
    auto_volume: { autoVol: true },
    lyric_stroke: { range: '#fltStroke', min: 0, max: 20, step: 0.5 },
    lyric_opacity: { range: '#fltOpacity', min: 10, max: 100, step: 5 },
    lyric_pos: { range: '#fltPos', min: 0, max: 85, step: 1 },
    lyric_font: { sel: '#selKtvFont', vals: ['ktv', 'hei', 'kai', 'li', 'yuan', 'song'] },
    ui_zoom: { range: '#rngUiZoom', min: 0.8, max: 1.3, step: 0.05 },
    ui_opacity: { range: '#rngUiOpacity', min: 0.5, max: 1, step: 0.05 },
    /* W54：真实 MV 画面入口（首页 MV 视频小窗）+ 首页/全屏共用的界面面板不透明度 */
    mv_window: { mvWin: true },
    ui_panel_opacity: { panelOpacity: true, min: 0, max: 100, step: 5 }
  };
  function doUiSetAppearance(a){
    var k = String(a.key || ''), v = a.value;
    var spec = UI_APPEAR[k];
    if (!spec) return fail('unknown_appearance_key', { allowed: Object.keys(UI_APPEAR) });
    if (spec.autoVol){
      /* W52：自动音量（响度平衡）→ 既有公开 API window.__bmAutoVol.setOn */
      var av = window.__bmAutoVol;
      if (!av || typeof av.setOn !== 'function') return fail('autovol_unavailable');
      var wantAv = (v === true || v === '1' || v === 1 || v === 'true' || v === 'on');
      av.setOn(wantAv);
      var avs = (typeof av.state === 'function') ? (av.state() || {}) : {};
      return { ok: true, result: { key: k, on: !!avs.on, auto_volume: !!avs.on } };
    }
    if (spec.mvWin){
      /* W54：首页 MV 视频小窗（容器 #mvWin）。打开：#btnMv → enterMv(false)；关闭：#btnMvClose → exitMv()（#btnMv 只负责打开，不会关） */
      var mvBtn = $('btnMv'), mvBox = $('mvWin'), mvCloseBtn = $('btnMvClose');
      if (!mvBtn || !mvBox) return fail('mv_window_unavailable');
      var wantMv = !(v === false || v === '0' || v === 0 || v === 'false' || v === 'off');
      var wasMv = !mvBox.classList.contains('hidden');
      if (wasMv !== wantMv){
        if (wantMv) clickEl(mvBtn);
        else if (mvCloseBtn) clickEl(mvCloseBtn);
      }
      var nowMv = !mvBox.classList.contains('hidden');
      if (wantMv && !nowMv) return fail('mv_window_not_opened', { hint: '当前没有正在播放的歌曲，MV 小窗打不开' });
      if (!wantMv && nowMv) return fail('mv_window_not_closed', { detail: 'close_control_missing_or_failed' });
      return { ok: true, result: { key: k, mv_window: nowMv, changed: wasMv !== nowMv } };
    }
    if (spec.panelOpacity){
      /* W54：界面面板不透明度 0~100（越低越透明）。首页顶栏「背景可见」与全屏「背景可见」同一状态源：
         __bmW27UiFix.setVisibility(100-不透明度) → __bmW1Alpha.set({cardBg,lyrBg}) + --bm-w29-panel-k（W29 统一变量） */
      if (v === '' || v == null || !isFinite(Number(v))) return fail('invalid_value', { key: k, min: spec.min, max: spec.max });
      var opRaw = Number(v);
      var opV = Math.round(Math.max(spec.min, Math.min(spec.max, Math.round(opRaw / spec.step) * spec.step)) * 100) / 100;
      var vis = Math.max(0, Math.min(100, 100 - opV));
      var w27 = window.__bmW27UiFix, w1 = window.__bmW1Alpha, via = '', applied = null;
      if (w27 && typeof w27.setVisibility === 'function'){ try{ w27.setVisibility(vis); via = 'w27'; }catch(e0){} }
      if (!via && w1 && typeof w1.set === 'function'){ try{ w1.set({ cardBg: opV, lyrBg: opV, maxAlpha: 100 }); via = 'w1'; }catch(e2){} }
      if (!via) return fail('panel_opacity_unavailable');
      if (w1 && typeof w1.getEffective === 'function'){ try{ var ef0 = w1.getEffective() || {}; if (isFinite(Number(ef0.cardBg))) applied = Number(ef0.cardBg); }catch(e3){} }
      var effOp = (applied == null ? opV : applied);
      return { ok: true, result: { key: k, ui_panel_opacity: effOp, bg_visibility: Math.max(0, Math.min(100, 100 - effOp)), via: via } };
    }
    if (spec.sel){
      var sv;
      if (spec.vals === UI_APPEAR.auto_hue.vals){ sv = (v === true || v === '1' || v === 1) ? '1' : '0'; }
      else sv = String(v);
      var rs1 = setSelect(spec.sel, sv, spec.vals);
      return rs1.ok ? { ok: true, result: rs1 } : rs1;
    }
    if (spec.range){
      if (!isFinite(Number(v))) return fail('invalid_value', { key: k });
      var nv = clamp(Math.round(Number(v) / spec.step) * spec.step, spec.min, spec.max);
      nv = Math.round(nv * 1000) / 1000;
      var rs2 = setRange(spec.range, nv, 'input');
      return rs2.ok ? { ok: true, result: rs2 } : rs2;
    }
    if (spec.cb){
      if (v === '1' || v === 1 || v === 'true' || v === 'on') v = true;
      var rs3 = setCheckbox(spec.cb, !!v);
      return rs3.ok ? { ok: true, result: rs3 } : rs3;
    }
    if (spec.motionVals){
      var mt = window.__bmMotionTheme;
      if (!mt || typeof mt.setMotion !== 'function') return fail('motion_theme_unavailable');
      var mv = String(v);
      if (spec.motionVals.indexOf(mv) < 0) return fail('invalid_value', { allowed: spec.motionVals });
      mt.setMotion(mv);
      return { ok: true, result: { motion: mv } };
    }
    return fail('unknown_appearance_key', { allowed: Object.keys(UI_APPEAR) });
  }
  function doEffectSet(a){
    var name = String(a.name || '');
    var on = (typeof a.on === 'boolean') ? a.on : null;
    if (name === 'beat_shake' || name === 'beat_auto'){
      var bx = window.__bmCoverFxW21;
      if (!bx || typeof bx.set !== 'function') return fail('cover_fx_unavailable');
      if (name === 'beat_auto'){
        if (!on) return fail('missing_on', { allowed: ['on'] });
        var autoRes = { enabled: !!on };
        if (a.value != null) autoRes.strength = clamp(a.value, 0, 1);
        var stAuto = (typeof bx.setAuto === 'function') ? bx.setAuto(autoRes) : null;
        return { ok: true, result: { name: name, beat: stAuto ? { enabled: !!stAuto.enabled, strength: stAuto.strength, mode: stAuto.mode, scene: stAuto.scene } : autoRes } };
      }
      var scene = (a.scene === 'home') ? 'home' : 'fs';
      var patch = { scene: scene };
      if (on !== null) patch.enabled = on;
      if (a.value != null) patch.strength = clamp(a.value, 0, 1);
      if (on === null && a.value == null){ try{ var cur = bx.get() || {}; patch.enabled = !cur.enabled; }catch(e){ patch.enabled = true; } }
      var stt = bx.set(patch) || {};
      return { ok: true, result: { name: name, scene: stt.scene || scene, enabled: !!stt.enabled, strength: stt.strength, mode: stt.mode || '' } };
    }
    if (name === 'ring'){
      var w15 = window.__bmW15E;
      if (!w15 || typeof w15.setManual !== 'function' || typeof w15.applyManualPart !== 'function') return fail('w15e_unavailable');
      var rv = (a.value != null) ? String(a.value) : '';
      if (on === false || rv === 'off'){ w15.setManual('ring', { value: 'off' }); w15.applyManualPart('ring'); return { ok: true, result: { name: name, ring: 'off', manual: true } }; }
      if (rv === 'auto'){ if (typeof w15.resetManual === 'function') w15.resetManual('ring'); return { ok: true, result: { name: name, ring: 'auto', manual: false } }; }
      var style = rv || 'mc_ring';
      if (!/^[a-zA-Z0-9_]{1,32}$/.test(style)) return fail('invalid_value', { name: name });
      w15.setManual('ring', { value: style });
      w15.applyManualPart('ring');
      return { ok: true, result: { name: name, ring: style, manual: true } };
    }
    if (name === 'bgfx'){
      var w2 = window.__bmW15E;
      if (!w2 || typeof w2.setManual !== 'function' || typeof w2.applyManualPart !== 'function') return fail('w15e_unavailable');
      var bp = { enabled: (on === null ? true : on) };
      if (a.value != null){
        var bs2 = String(a.value);
        if (!/^[a-zA-Z0-9_]{1,32}$/.test(bs2)) return fail('invalid_value', { name: name });
        bp.style = bs2;
      }
      if (a.alpha != null) bp.alpha = clamp(a.alpha, 10, 100);
      w2.setManual('bgfx', bp);
      w2.applyManualPart('bgfx');
      return { ok: true, result: { name: name, bgfx: bp, manual: true } };
    }
    if (name === 'danmaku'){
      var db = window.__bmDmBridge;
      if (!db || typeof db.toggle !== 'function') return fail('danmaku_bridge_unavailable');
      db.toggle(on === null ? undefined : on);
      return { ok: true, result: { name: name, on: !!(db.cfg && db.cfg.on) } };
    }
    if (name === 'danmaku_zone'){
      var db2 = window.__bmDmBridge;
      var z = String(a.value || '');
      if (!db2 || typeof db2.setZone !== 'function') return fail('danmaku_bridge_unavailable');
      if (['band', 'stage', 'off'].indexOf(z) < 0) return fail('invalid_value', { allowed: ['band', 'stage', 'off'] });
      db2.setZone(z);
      return { ok: true, result: { name: name, zone: db2.zone } };
    }
    return fail('unknown_effect', { allowed: ['beat_shake', 'beat_auto', 'ring', 'bgfx', 'danmaku', 'danmaku_zone'] });
  }
  function readLsJson(key, dflt){ try{ var raw = localStorage.getItem(key); if (raw == null) return dflt; return JSON.parse(raw); }catch(e){ return dflt; } }
  function doPlayControl(a){
    var act = String(a.action || ''), au = audioEl(), out = { action: act };
    if (act === 'play' || act === 'pause' || act === 'toggle'){
      if (!au) return fail('audio_unavailable');
      if (act === 'play' && !au.paused) return { ok: true, result: { action: act, playing: true, noop: true } };
      if (act === 'pause' && au.paused) return { ok: true, result: { action: act, playing: false, noop: true } };
      if (!clickEl($('btnPlay'))) return fail('play_button_not_found');
      out.playing = !au.paused;
      return { ok: true, result: out };
    }
    if (act === 'next'){ if (!clickEl($('btnNext'))) return fail('next_button_not_found'); out.step = '+1'; return { ok: true, result: out }; }
    if (act === 'prev'){ if (!clickEl($('btnPrev'))) return fail('prev_button_not_found'); out.step = '-1'; return { ok: true, result: out }; }
    if (act === 'seek'){
      if (!au) return fail('audio_unavailable');
      var sec = Number(a.value);
      if (!isFinite(sec)) return fail('invalid_value', { detail: 'seek 需秒数' });
      var dur = isFinite(au.duration) && au.duration > 0 ? au.duration : 0;
      au.currentTime = clamp(sec, 0, dur > 0 ? Math.max(0, dur - 0.2) : sec);
      out.pos = r2(au.currentTime);
      return { ok: true, result: out };
    }
    if (act === 'volume'){
      if (!au) return fail('audio_unavailable');
      var v = Number(a.value);
      if (!isFinite(v)) return fail('invalid_value', { detail: 'volume 需 0~1' });
      var s = setRange('#vol', clamp(v, 0, 1), 'input');
      if (!s.ok) return fail('volume_control_not_found');
      out.volume = r2(au.volume);
      return { ok: true, result: out };
    }
    if (act === 'mute'){
      if (!au) return fail('audio_unavailable');
      if (typeof a.value === 'boolean' && au.muted !== a.value){ if (!clickEl($('btnMute'))) return fail('mute_button_not_found'); }
      else if (typeof a.value !== 'boolean'){ if (!clickEl($('btnMute'))) return fail('mute_button_not_found'); }
      out.muted = !!au.muted;
      return { ok: true, result: out };
    }
    if (act === 'shuffle'){
      var sb = $('btnShuffle');
      if (!sb) return fail('shuffle_button_not_found');
      if (typeof a.value === 'boolean'){
        var onNow = sb.classList.contains('on');
        if (onNow !== a.value) clickEl(sb);
      } else clickEl(sb);
      out.shuffle = sb.classList.contains('on');
      return { ok: true, result: out };
    }
    if (act === 'repeat'){
      var rb = $('btnRepeat');
      if (!rb) return fail('repeat_button_not_found');
      var want = (a.value != null && a.value !== '') ? String(a.value) : '';
      if (want && ['all', 'one', 'off'].indexOf(want) < 0) return fail('invalid_value', { allowed: ['all', 'one', 'off'] });
      if (want){
        for (var i = 0; i < 3; i++){
          var cur = String(readLsJson('bm_repeat', ''));
          cur = cur.replace(/^"|"$/g, '');
          if (cur === want) break;
          clickEl(rb);
        }
      } else clickEl(rb);
      var after = String(readLsJson('bm_repeat', '')).replace(/^"|"$/g, '');
      out.repeat = after;
      return { ok: true, result: out };
    }
    return fail('unknown_play_action', { allowed: ['play', 'pause', 'toggle', 'next', 'prev', 'seek', 'volume', 'mute', 'shuffle', 'repeat'] });
  }
  /* W60：search_and_play 的在线兜底小工具（仅本文件内使用）
     - saScoreText：在线结果按标题/UP 打分，沿用本地匹配的打分口径（精确 100 / 包含 80+ / 分词命中 10+）
     - saSug：把候选裁成 {key,bvid,title,upper,duration,score,source} 供 suggestions 回给助手
     - saPlay：只播 1 首（replaceQueuePlay → playIndex 兜底），与改组内既有播放方式一致
     - saOnlineSearch：优先复用页面既有 hpOnlineSearch，没有就直连 GET /api/search/online（只读），6 秒超时优雅降级 */
  var SA_ONLINE_TIMEOUT_MS = 6000;
  function saScoreText(q, title, upper){
    var ql = String(q == null ? '' : q).toLowerCase();
    var t = String(title == null ? '' : title).toLowerCase();
    var u = String(upper == null ? '' : upper).toLowerCase();
    if (!ql) return 0;
    if (t === ql) return 100;
    var s = 0;
    if (t.indexOf(ql) >= 0) s = 80 + Math.min(15, ql.length);
    else {
      if (u && ql.indexOf(u) >= 0 && u.length >= 2) s = 30;
      var toks = ql.split(/[\s《》「」『』【】\[\]()（）{}·\-_\/|,，.。!！?？~～"“”'‘’]+/).filter(function(x){ return x && x.length >= 2; });
      var hit = 0;
      for (var i = 0; i < toks.length; i++){ var tk = toks[i]; if (t.indexOf(tk) >= 0 || (u && u.indexOf(tk) >= 0)) hit++; }
      if (toks.length && hit) s = Math.max(s, 20 * hit / toks.length + 10);
    }
    return s;
  }
  function saSug(list, src){
    var out = [];
    (list || []).slice(0, 5).forEach(function(x){
      if (!x) return;
      var k = String(x.key || x.bvid || '');
      if (!k) return;
      out.push({ key: k, bvid: String(x.bvid || k), title: String(x.title || k).slice(0, 80), upper: String(x.upper || '').slice(0, 40),
        duration: Number(x.duration) || 0, score: Math.round((Number(x.score) || 0) * 10) / 10, source: src || 'bili' });
    });
    return out;
  }
  function saPlay(M, keyTry){
    var played = false, err = '';
    try{
      if (typeof M.replaceQueuePlay === 'function') played = !!M.replaceQueuePlay([keyTry], null, 0);
      if (!played && typeof M.playIndex === 'function'){
        var idx = (M.queue || []).indexOf(keyTry);
        played = idx >= 0 && !!M.playIndex(idx, true);
      }
    }catch(e){ err = String(e && e.message || e); }
    return { played: played, err: err };
  }
  function saOnlineSearch(q){
    var p = null;
    try{ if (typeof hpOnlineSearch === 'function') p = hpOnlineSearch(q); }catch(e0){ p = null; }
    if (!p){
      p = fetch('/api/search/online?q=' + encodeURIComponent(q), { cache: 'no-store' })
        .then(function(r){ return r.json(); });
    }
    var timer = 0;
    var guard = new Promise(function(res){
      timer = setTimeout(function(){ res({ __timeout: true }); }, SA_ONLINE_TIMEOUT_MS);
    });
    return Promise.race([Promise.resolve(p).catch(function(e){ return { __error: String(e && e.message || e || 'search_failed') }; }), guard]).then(function(d){
      try{ if (timer) clearTimeout(timer); }catch(e1){}
      if (d && d.__timeout) return { items: [], error: 'online_search_timeout' };
      if (d && d.__error) return { items: [], error: 'online_search_failed: ' + String(d.__error).slice(0, 60) };
      var vids = (d && d.videos) || [], items = [];
      for (var i = 0; i < vids.length && items.length < 12; i++){
        var v = vids[i] || {};
        var b = String(v.bvid || v.key || '').trim();
        if (!b) continue;
        items.push({ key: b, bvid: b, aid: Number(v.aid) || 0, title: String(v.title || b), cover: String(v.cover || v.pic || ''),
          upper: String(v.upper || v.author || ''), duration: Number(v.duration) || 0, type: 2, online: true });
      }
      return { items: items, error: '' };
    });
  }
  function doSearchAndPlay(a){
    var M = window.__bmMain;
    if (!M || !M.byKey) return fail('main_api_unavailable');
    var q = String(a.query == null ? '' : a.query).trim();
    var key = String(a.key == null ? '' : a.key).trim();
    var byKey = M.byKey, it = null, how = '', cands = [];
    if (key && byKey.has(key)){ it = byKey.get(key); how = 'key'; }
    if (!it && q){
      var ql = q.toLowerCase();
      var toks = ql.split(/[\s《》「」『』【】\[\]()（）{}·\-_/|,，.。!！?？~～"“”'‘’]+/).filter(function(x){ return x && x.length >= 2; });
      byKey.forEach(function(v, k){
        if (!v || typeof v !== 'object') return;
        var t = String(v.title || '').toLowerCase(), u = String(v.upper || '').toLowerCase();
        var s = 0;
        if (t === ql) s = 100;
        else if (t.indexOf(ql) >= 0) s = 80 + Math.min(15, ql.length);
        else {
          if (u && ql.indexOf(u) >= 0 && u.length >= 2) s = Math.max(s, 30);
          var hit = 0;
          for (var i = 0; i < toks.length; i++){ var tk = toks[i]; if (t.indexOf(tk) >= 0 || (u && u.indexOf(tk) >= 0)) hit++; }
          if (toks.length && hit){ s = Math.max(s, 20 * hit / toks.length + 10); }
        }
        if (s > 0) cands.push({ key: k, title: String(v.title || '').slice(0, 80), upper: String(v.upper || '').slice(0, 40), score: Math.round(s * 10) / 10 });
      });
      if (cands.length){
        cands.sort(function(x, y){ return y.score - x.score; });
        if (cands[0].score >= 10){ it = byKey.get(cands[0].key); how = (cands[0].score >= 80 ? 'title_exact_or_partial' : 'title_fuzzy'); }
      }
    }
    if (it){
      var keyFinal = String(it.key || (cands[0] && cands[0].key) || key);
      var played = false, err = '';
      try{
        if (typeof M.replaceQueuePlay === 'function') played = !!M.replaceQueuePlay([keyFinal], null, 0);
        if (!played && typeof M.playIndex === 'function'){
          var idx = (M.queue || []).indexOf(keyFinal);
          played = idx >= 0 && !!M.playIndex(idx, true);
        }
      }catch(e){ err = String(e && e.message || e); }
      if (!played) return fail('not_playable', { key: keyFinal, title: it.title || '', detail: err, suggestions: cands.slice(1, 5) });
      return { ok: true, result: { key: keyFinal, title: String(it.title || '').slice(0, 120), upper: String(it.upper || '').slice(0, 40), matchedBy: how, playing: true, alternatives: cands.slice(1, 5) } };
    }
    if (!q && !key) return fail('missing_query_or_key');
    /* ---- W60 在线兜底：只有本地曲库没命中才联网；只播 1 首、只注册进内存曲库（不写收藏夹） ---- */
    if (key && /^BV[0-9A-Za-z]{8,}$/.test(key) && typeof M.registerOnlineTracks === 'function'){
      var regKey = [];
      try{ regKey = M.registerOnlineTracks([{ key: key, bvid: key, title: key, type: 2, online: true }]) || []; }catch(eRK){ regKey = []; }
      var kReg = String(regKey[0] || '');
      if (kReg && byKey.has(kReg)){
        var rk = saPlay(M, kReg);
        if (rk.played){
          var itk = byKey.get(kReg) || {};
          return { ok: true, result: { key: kReg, title: String(itk.title || '').slice(0, 120), upper: String(itk.upper || '').slice(0, 40),
            matchedBy: 'key_online_registered', source: 'bili', playing: true, alternatives: saSug(cands, 'local') } };
        }
      }
    }
    if (!q) return fail('not_found', { query: q, key: key, suggestions: saSug(cands, 'local') });
    return saOnlineSearch(q).then(function(os){
      var online = (os && os.items) || [], ranked = [], i;
      for (i = 0; i < online.length; i++){
        var ov = online[i];
        ranked.push({ key: ov.key, bvid: ov.bvid, aid: ov.aid, title: ov.title, upper: ov.upper, duration: ov.duration, cover: ov.cover,
          type: 2, online: true, score: saScoreText(q, ov.title, ov.upper) });
      }
      ranked.sort(function(x, y){ return y.score - x.score; });
      var best = ranked.length ? ranked[0] : null;
      /* 在线结果必须真的和用户说的歌名相关（score>=10）才播，避免为了「有结果」而播错版本 */
      if (!best || best.score < 10 || typeof M.registerOnlineTracks !== 'function'){
        var miss = { query: q, key: key, suggestions: saSug(ranked), online_count: online.length };
        if (os && os.error) miss.online_error = os.error;
        else if (!online.length) miss.online_empty = true;
        return fail('not_found', miss);
      }
      var reg = [];
      try{ reg = M.registerOnlineTracks([best]) || []; }catch(eRG){ reg = []; }
      var kBest = String(reg[0] || '');
      if (!kBest || !byKey.has(kBest)) return fail('not_found', { query: q, key: key, suggestions: saSug(ranked), detail: 'online_register_failed' });
      var rb = saPlay(M, kBest);
      if (!rb.played) return fail('not_playable', { key: kBest, title: String(best.title || '').slice(0, 80), source: 'bili', detail: rb.err, suggestions: saSug(ranked.slice(1)) });
      var itb = byKey.get(kBest) || {};
      return { ok: true, result: { key: kBest, title: String(itb.title || best.title || '').slice(0, 120), upper: String(itb.upper || best.upper || '').slice(0, 40),
        matchedBy: 'online_search', source: 'bili', online: true, playing: true, online_count: online.length, alternatives: saSug(ranked.slice(1)) } };
    }).catch(function(eON){
      return fail('not_found', { query: q, key: key, suggestions: saSug(cands, 'local'),
        online_error: 'online_search_failed: ' + String(eON && eON.message || eON).slice(0, 60) });
    });
  }
  /* W52：歌单应用到播放队列（替换队列并从第 1 首开始播放）——只调既有公开 API __bmMain.replaceQueuePlay(keys, null, 0)
     W54：支持 tracks（未入库的在线 BV 先经 __bmMain.registerOnlineTracks 注册进 byKey）、append=true 追加到队尾、start 起始序号；
     成功后回调 window.__bmMoodPlaylist.onApplied（歌单卡片置「已应用 · 正在播放」+ 自动打开歌单卡片与底栏「列表 → 当前队列」+ 提示） */
  function doPlaylistApply(a){
    var M = window.__bmMain;
    if (!M || !M.byKey || typeof M.replaceQueuePlay !== 'function') return fail('main_api_unavailable');
    a = (a && typeof a === 'object') ? a : {};
    var tracks = (a.tracks && typeof a.tracks === 'object' && a.tracks.length) ? a.tracks : [];
    var registered = [];
    if (tracks.length && typeof M.registerOnlineTracks === 'function'){
      try{ registered = M.registerOnlineTracks(tracks) || []; }catch(eReg){ registered = []; }
    }
    var raw = (a.keys && a.keys.length) ? a.keys : registered;
    if (!raw || !raw.length) return fail('missing_keys', { allowed: ['keys', 'tracks', 'name', 'append', 'start'] });
    var keys = [], missing = [];
    for (var i = 0; i < raw.length && keys.length < 50; i++){
      var k = String(raw[i] == null ? '' : raw[i]).trim();
      if (!k) continue;
      if (M.byKey.has(k)){ if (keys.indexOf(k) < 0) keys.push(k); }
      else missing.push(k);
    }
    if (!keys.length) return fail('keys_not_in_library', { missing: missing.slice(0, 8), registered: registered.length });
    var name = String(a.name || '').slice(0, 40);
    var out = { applied: keys.length, skipped: missing.length, name: name, curKey: '', title: '', append: a.append === true, start: 0, source: {} };
    try{
      for (var s = 0; s < keys.length; s++){
        var itv = M.byKey.get(keys[s]);
        var sd = (itv && (itv.source === 'online' || itv.online || itv.adhoc)) ? 'bili' : 'local';
        out.source[sd] = (out.source[sd] || 0) + 1;
      }
    }catch(eSrc){}
    var ok = false, err = '', added = 0;
    if (a.append === true){
      try{
        if (typeof window.fxsAppendMany === 'function'){
          added = Number(window.fxsAppendMany(tracks.length ? tracks : keys.map(function(kk){ return M.byKey.get(kk); }))) || 0;
          ok = true;
        }
      }catch(eApp){ err = String(eApp && eApp.message || eApp); }
      if (!ok){
        try{
          var q = M.queue || [];
          for (var j = 0; j < keys.length; j++){ if (q.indexOf(keys[j]) < 0){ q.push(keys[j]); added++; } }
          if (typeof M.renderQueue === 'function') M.renderQueue();
          if (typeof M.renderNow === 'function') M.renderNow();
          ok = true;
        }catch(eApp2){ err = String(eApp2 && eApp2.message || eApp2); }
      }
      out.added = added;
      out.applied = 0;
      if (ok){
        try{ out.curKey = String(M.curKey || ''); }catch(eC0){}
        try{ var cit = M.byKey.get(out.curKey); if (cit) out.title = String(cit.title || '').slice(0, 80); }catch(eC1){}
        try{ if (window.__bmMoodPlaylist && typeof window.__bmMoodPlaylist.onApplied === 'function') out.ui = window.__bmMoodPlaylist.onApplied(a, out, { append: true }); }catch(eH0){}
      }
    } else {
      var start = Number(a.start || 0);
      if (!isFinite(start) || start < 0 || start >= keys.length) start = 0;
      try{ ok = !!M.replaceQueuePlay(keys, null, start); }catch(e){ err = String(e && e.message || e); }
      if (ok){
        out.start = start;
        try{ out.applied = (M.queue || []).length || keys.length; }catch(e2){}
        try{ out.curKey = String((M && M.curKey) || ''); }catch(e3){}
        try{ var it = M.byKey.get(out.curKey); if (it) out.title = String(it.title || '').slice(0, 80); }catch(e4){}
        try{ if (window.__bmMoodPlaylist && typeof window.__bmMoodPlaylist.onApplied === 'function') out.ui = window.__bmMoodPlaylist.onApplied(a, out, { replace: true }); }catch(eH1){}
      }
    }
    if (!ok) return fail('queue_apply_failed', { detail: err, missing: missing.slice(0, 8) });
    try{ console.info('[bmUiBridge] playlist_apply ' + (out.append ? 'append' : 'replace') + ' ok: ' + keys.length + ' 首' + (name ? (' 「' + name + '」') : '')); }catch(eLog){}
    return { ok: true, result: out };
  }
  /* W54：保存歌单到本地歌单库（复用播放器既有 createLocalPlaylist → LS + POST /api/local_playlists；已加载本地歌单才写，避免覆盖） */
  function doPlaylistSave(a){
    a = (a && typeof a === 'object') ? a : {};
    var M = window.__bmMain;
    var rawTracks = (a.tracks && typeof a.tracks === 'object' && a.tracks.length) ? a.tracks : [];
    var rawKeys = (a.keys && a.keys.length) ? a.keys : [];
    var name = String(a.name || '情绪歌单').slice(0, 60) || '情绪歌单';
    var trs = [], i;
    function pushTrack(t){
      var k = String((t && (t.key || t.bvid)) || '').trim();
      if (!k || trs.length >= 50) return;
      for (var x = 0; x < trs.length; x++){ if (trs[x].key === k) return; }
      trs.push({ key: k, bvid: String(t.bvid || k), aid: Number(t.aid || 0) || 0, title: String(t.title || k).slice(0, 200), cover: String(t.cover || '').slice(0, 500), upper: String(t.upper || '').slice(0, 100), duration: Number(t.duration || 0) || 0 });
    }
    for (i = 0; i < rawTracks.length; i++) pushTrack(rawTracks[i]);
    if (!trs.length && rawKeys.length && M && M.byKey){
      for (i = 0; i < rawKeys.length; i++){
        var kk = String(rawKeys[i] || '').trim(); if (!kk) continue;
        var it = M.byKey.get(kk) || { key: kk, title: kk };
        pushTrack({ key: kk, bvid: it.bvid || kk, aid: it.aid, title: it.title, cover: it.cover, upper: it.upper, duration: it.duration });
      }
    }
    if (!trs.length) return fail('missing_keys', { allowed: ['name', 'tracks', 'keys'] });
    if (typeof createLocalPlaylist !== 'function') return fail('local_playlist_store_unavailable');
    var loaded = true;
    try{ loaded = (typeof lpLoaded === 'undefined') ? true : !!lpLoaded; }catch(eL){ loaded = true; }
    if (!loaded){ try{ if (typeof loadLocalPlaylists === 'function') loadLocalPlaylists(false); }catch(eL2){} return fail('local_playlists_not_loaded', { hint: '本地歌单尚未加载完成，请稍后重试' }); }
    if (typeof M.registerOnlineTracks === 'function'){ try{ M.registerOnlineTracks(trs); }catch(eR){} }
    var saved = null, err = '';
    try{ saved = createLocalPlaylist(name, trs); }catch(eC){ saved = null; err = String(eC && eC.message || eC); }
    if (!saved) return fail('save_failed', { detail: err, name: name, count: trs.length });
    var out = { saved: true, id: String(saved.id || ''), name: String(saved.name || name), count: (saved.tracks || trs).length, via: 'local_playlist_store' };
    try{ if (typeof openPlMgr === 'function') openPlMgr('local'); }catch(eO){}
    try{ if (typeof plmSelId !== 'undefined' && saved.id) plmSelId = String(saved.id); if (typeof renderPlMgr === 'function') renderPlMgr(); }catch(eP){}
    try{ if (window.__bmMoodPlaylist && typeof window.__bmMoodPlaylist.onSaved === 'function') out.ui = window.__bmMoodPlaylist.onSaved(out, trs); }catch(eH){}
    try{ if (window.__bmMonWorkLog) window.__bmMonWorkLog('sys', '歌单已保存到本地歌单库：「' + out.name + '」' + out.count + ' 首（底栏「列表 → 本地歌单」可回看）', { which: 'ui_playlist_save', id: out.id, name: out.name, count: out.count }); }catch(eLog){}
    return { ok: true, result: out };
  }
  /* W54：打开底栏「列表」面板并定位标签（local 本地歌单，可带 id 选中；queue 当前队列） */
  function doPlaylistOpen(a){
    a = (a && typeof a === 'object') ? a : {};
    var tab = String(a.tab || 'local').toLowerCase() === 'queue' ? 'queue' : 'local';
    var pid = String(a.id || '').slice(0, 60);
    var opened = false;
    try{ if (typeof openPlMgr === 'function'){ openPlMgr(tab); opened = true; } }catch(eO){ opened = false; }
    if (!opened){ try{ var b = $('btnPlMgr'); if (b){ b.click(); opened = true; } }catch(eB){} }
    if (opened && tab === 'local'){
      try{
        if (pid){ try{ if (typeof plmSelId !== 'undefined') plmSelId = pid; }catch(eP0){} }
        if (typeof loadLocalPlaylists === 'function'){
          var pr = loadLocalPlaylists(true);
          if (pr && typeof pr.then === 'function'){ pr.then(function(){ try{ if (typeof renderPlMgr === 'function') renderPlMgr(); }catch(eR2){} }); }
        }
        try{ if (typeof renderPlMgr === 'function') renderPlMgr(); }catch(eR3){}
      }catch(eR){}
    }
    var pop = $('plMgrPop');
    var isOpen = !!(pop && pop.classList && !pop.classList.contains('hidden'));
    if (!opened && !isOpen) return fail('open_panel_failed', { tab: tab });
    return { ok: true, result: { open: isOpen || opened, tab: tab, id: pid } };
  }
  function doOpenPanel(a){
    var panel = String(a.panel || '');
    var open = (a.open === false || a.open === 'false') ? false : true;
    if (panel === 'settings'){
      var s2 = window.__bmS2;
      if (!s2) return fail('settings_panel_unavailable');
      if (open){ var g = a.group ? String(a.group) : 'appearance'; try{ s2.open(g); }catch(e){ s2.open(); } return { ok: true, result: { panel: panel, open: !!(s2.state && s2.state().open) } }; }
      s2.close();
      return { ok: true, result: { panel: panel, open: false } };
    }
    if (panel === 'stage_auto'){
      var sa = window.__bmStageAuto;
      if (!sa) return fail('stage_auto_unavailable');
      if (open){ try{ sa.openPanel(); }catch(e){ return fail('open_failed'); } return { ok: true, result: { panel: panel, open: true } }; }
      try{ if (window.__bmW21Auto && typeof window.__bmW21Auto.close === 'function') window.__bmW21Auto.close(); }catch(e2){}
      return { ok: true, result: { panel: panel, open: false } };
    }
    if (panel === 'fx_control'){
      var fc = window.__bmFxCtlW18;
      if (!fc) return fail('fx_control_unavailable');
      if (open){ if (typeof fc.openFx === 'function') fc.openFx(); } else { if (typeof fc.closeFx === 'function') fc.closeFx(); }
      return { ok: true, result: { panel: panel, open: open } };
    }
    if (panel === 'mixer'){
      if (open){ if (typeof window.__bmOpenMixer === 'function') window.__bmOpenMixer(); else if (typeof window.__bmToggleMixer === 'function') window.__bmToggleMixer(true); }
      else { if (typeof window.__bmToggleMixer === 'function') window.__bmToggleMixer(false); }
      return { ok: true, result: { panel: panel, open: open } };
    }
    if (panel === 'monitor'){
      if (!open) return fail('panel_close_not_supported', { panel: panel });
      if (typeof window.__bmOpenMonitorConsole === 'function'){ window.__bmOpenMonitorConsole({ via: 'MCP ui_open_panel' }); return { ok: true, result: { panel: panel, open: true } }; }
      if (typeof window.__bmOpenMonitor === 'function'){ window.__bmOpenMonitor(); return { ok: true, result: { panel: panel, open: true } }; }
      return fail('monitor_unavailable');
    }
    if (panel === 'lyric_console' || panel === 'look' || panel === 'gen' || panel === 'phontr'){
      var target = (panel === 'lyric_console') ? 'gen' : panel;
      var w72 = window.__w72Fix3;
      if (w72 && typeof w72.open === 'function' && typeof w72.current === 'function'){
        try{
          if (open){
            if (w72.current() !== target) w72.open(target);
          } else {
            if (w72.current() === target) w72.close();
            if (panel === 'lyric_console' && window.__bmW2Lyric && typeof window.__bmW2Lyric.close === 'function') window.__bmW2Lyric.close();
          }
          var curNow = w72.current();
          return { ok: true, result: { panel: panel, resolved_panel: target, open: (curNow === target), current_panel: curNow || null } };
        }catch(eW){}
      }
      var idMap = { look: 'w72BtnLook', gen: 'w72BtnGen', phontr: 'w72BtnPhonTr' };
      var b2 = $(idMap[target]);
      if (!b2) return fail('w72_panel_unavailable', { panel: panel, resolved_panel: target });
      var exp = String(b2.getAttribute('aria-expanded') || '').toLowerCase() === 'true';
      if (exp !== open) clickEl(b2);
      return { ok: true, result: { panel: panel, resolved_panel: target, open: open, fallback: 'button_click' } };
    }
    return fail('unknown_panel', { allowed: ['settings', 'stage_auto', 'fx_control', 'mixer', 'monitor', 'lyric_console', 'look', 'gen', 'phontr'] });
  }

  function exec(action, a){
    a = (a && typeof a === 'object') ? a : {};
    switch (String(action || '')){
      case 'stage_set_layout': return doStageSetLayout(a);
      case 'stage_auto_set': return doStageAutoSet(a);
      case 'stage_genre_config': return doStageGenreConfig(a);
      case 'lyric_style_set': return doLyricStyleSet(a);
      case 'ui_set_theme': return doUiSetTheme(a);
      case 'ui_set_appearance': return doUiSetAppearance(a);
      case 'effect_set': return doEffectSet(a);
      case 'play_control': return doPlayControl(a);
      case 'search_and_play': return doSearchAndPlay(a);
      case 'playlist_apply': return doPlaylistApply(a);
      case 'playlist_save': return doPlaylistSave(a);
      case 'playlist_open': return doPlaylistOpen(a);
      case 'ui_open_panel': return doOpenPanel(a);
      default: return fail('unsupported_action', { action: asClipped(action, 40) });
    }
  }

  /* 报告页/外部同源跳转：#play=<key>&t=<sec>&gen=1 直接在本播放器播放、跳转秒数并打开生成面板 */
  var __hashPlayState = { lastHash: '', tries: 0 };
  function handleHashPlay(){
    try{
      var h = String(location.hash || '');
      if (!h || h === __hashPlayState.lastHash) return;
      var m = /(?:^#|[&#])play=([^&]+)/.exec(h);
      if (!m) return;
      if (!window.__bmMain || !window.__bmMain.byKey){
        if (__hashPlayState.tries < 15){
          __hashPlayState.tries += 1;
          setTimeout(handleHashPlay, 1000);
        }
        return;
      }
      __hashPlayState.lastHash = h;
      __hashPlayState.tries = 0;
      var key = decodeURIComponent(m[1] || '');
      var tm = /[&#]t=([0-9.]+)/.exec(h);
      var tsec = tm ? Number(tm[1]) : NaN;
      var wantGen = /[&#]gen=1/.test(h);
      if (!key) return;
      var res = exec('search_and_play', { key: key });
      var seekLater = function(){
        if (isFinite(tsec) && tsec >= 0){
          setTimeout(function(){ try{ doPlayControl({ action: 'seek', value: tsec }); }catch(_e){} }, 2600);
        }
      };
      if (res && typeof res.then === 'function') res.then(seekLater, seekLater);
      else seekLater();
      if (wantGen){
        setTimeout(function(){ try{ doOpenPanel({ panel: 'gen', open: true }); }catch(_e2){} }, 1200);
      }
    }catch(e){}
  }
  window.addEventListener('hashchange', handleHashPlay);
  setTimeout(handleHashPlay, 1200);

  /* ---------------- 传输：结果回写 / 状态心跳 / 指令轮询 ---------------- */
  function postJson(path, body){
    try{
      return fetch(API + path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}), cache: 'no-store' })
        .then(function(r){ return r.json(); })
        .catch(function(e){ st.lastError = 'post_fail:' + String(e && e.message || e).slice(0, 80); return null; });
    }catch(e){ st.lastError = 'post_throw'; return Promise.resolve(null); }
  }
  function logRow(cmd, res, elapsed){
    var row = { ts: nowMs(), id: String((cmd && cmd.id) || ''), action: String((cmd && cmd.action) || ''),
      args: asClipped(JSON.stringify((cmd && cmd.args) || {}), 180), ok: !!(res && res.ok),
      error: asClipped((res && res.error) || '', 120), elapsed_ms: elapsed,
      result: asClipped(JSON.stringify((res && res.result) || null), 240) };
    st.logs.push(row);
    if (st.logs.length > 80) st.logs.shift();
    st.lastResult = row; st.lastAt = row.ts;
    try{ console.info('[bmUiBridge] ' + (row.ok ? 'OK ' : 'FAIL ') + '#' + row.id + ' ' + row.action + ' ' + row.args + ' -> ' + (row.ok ? row.result : row.error) + ' (' + elapsed + 'ms)'); }catch(e){}
  }
  function heartbeat(){
    try{ if (st.booted) postJson('/state', collectState()); }catch(e){}
    scheduleHeartbeat();
  }
  function scheduleHeartbeat(){
    try{ if (st.hbTimer) clearTimeout(st.hbTimer); }catch(e){}
    st.hbTimer = setTimeout(heartbeat, document.hidden ? HEARTBEAT_HIDDEN_MS : HEARTBEAT_MS);
  }
  function heartbeatSoon(){
    try{ if (st.hbTimer) clearTimeout(st.hbTimer); }catch(e){}
    st.hbTimer = setTimeout(heartbeat, 120);
  }
  function schedulePoll(ms){
    try{ if (st.pollTimer) clearTimeout(st.pollTimer); }catch(e){}
    st.pollTimer = setTimeout(pollOnce, Math.max(30, ms || POLL_GAP_MS));
  }
  function runOne(cmd){
    var t0 = nowMs();
    var action = String((cmd && cmd.action) || '');
    var args = (cmd && cmd.args && typeof cmd.args === 'object') ? cmd.args : {};
    var res;
    try{ res = exec(action, args); }catch(e){ res = { ok: false, error: 'exec_exception: ' + String(e && e.message || e).slice(0, 80) }; }
    if (res && typeof res.then === 'function'){
      /* W60：动作允许返回 Promise（search_and_play 的在线兜底搜索是异步的）→ 等真实结果再回写，绝不提前判失败 */
      return res.then(function(r){ return finishOne(cmd, action, r, t0); },
                      function(e2){ return finishOne(cmd, action, { ok: false, error: 'exec_exception: ' + String(e2 && e2.message || e2).slice(0, 80) }, t0); });
    }
    return finishOne(cmd, action, res, t0);
  }
  function finishOne(cmd, action, res, t0){
    if (res && typeof res.then === 'function') res = { ok: false, error: 'exec_bad_result' };
    if (!res || typeof res !== 'object') res = { ok: false, error: 'exec_empty_result' };
    var elapsed = nowMs() - t0;
    st.execCount++;
    logRow(cmd, res, elapsed);
    var body = { id: String((cmd && cmd.id) || ''), seq: (cmd && cmd.seq != null) ? cmd.seq : null, action: action,
      ok: !!res.ok, error: asClipped(res.error || '', 160), elapsed_ms: elapsed, result: res.result === undefined ? null : res.result };
    return postJson('/command_result', body).then(function(){ heartbeatSoon(); return res; });
  }
  function pollOnce(){
    if (!st.booted || st.fetching) return;
    if (document.hidden){ schedulePoll(1500); return; }
    st.fetching = true;
    var url = API + '/commands?after=' + encodeURIComponent(String(st.cursor || 0)) + '&wait=' + POLL_WAIT_MS + '&session=' + encodeURIComponent(SESSION);
    fetch(url, { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
      st.fetching = false;
      if (!j || j.ok !== true){
        st.failCount++; st.lastError = 'poll_bad:' + String((j && j.error) || 'no_ok').slice(0, 60);
        schedulePoll(Math.min(15000, 1200 * Math.pow(2, Math.min(4, st.failCount))));
        return;
      }
      st.failCount = 0; st.lastError = '';
      if (j.reset === true && typeof j.cursor === 'number'){ st.cursor = j.cursor; saveCursor(); }
      var cmds = (j.commands && j.commands.length) ? j.commands : [];
      if (!cmds.length){ schedulePoll(POLL_GAP_MS); return; }
      var chain = Promise.resolve();
      cmds.forEach(function(cmd){ chain = chain.then(function(){ return runOne(cmd); }); });
      chain.then(function(){
        if (typeof j.cursor === 'number' && j.cursor > st.cursor){ st.cursor = j.cursor; saveCursor(); }
        schedulePoll(POLL_GAP_MS);
      });
    }).catch(function(e){
      st.fetching = false; st.failCount++; st.lastError = 'poll_fail:' + String(e && e.message || e).slice(0, 60);
      schedulePoll(Math.min(15000, 1200 * Math.pow(2, Math.min(4, st.failCount))));
    });
  }
  function boot(){
    if (st.booted) return;
    if (!/^https?:$/.test(String((location && location.protocol) || ''))) return;
    st.booted = true;
    setTimeout(function(){ heartbeat(); }, 1800);
    setTimeout(function(){ schedulePoll(100); }, 1200);
    try{
      document.addEventListener('visibilitychange', function(){
        if (document.hidden){ schedulePoll(1500); return; }
        try{ if (st.pollTimer) clearTimeout(st.pollTimer); }catch(e){}
        schedulePoll(60); heartbeatSoon();
      });
    }catch(e){}
  }

  var api = {
    version: VERSION, session: SESSION,
    get state(){ return { cursor: st.cursor, booted: st.booted, fetching: st.fetching, exec_count: st.execCount, last_error: st.lastError, last_at: st.lastAt, last_result: st.lastResult }; },
    log: function(){ return st.logs.slice(); },
    lastResult: function(){ return st.lastResult; },
    collectState: collectState,
    exec: exec,
    refreshState: function(){ heartbeatSoon(); return true; },
    _runOne: runOne
  };
  window.__bmUiBridge = api;
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();

