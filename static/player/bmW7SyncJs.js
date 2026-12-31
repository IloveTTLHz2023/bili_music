
/* =========================================================================
 * Wave7 状态同步补丁（逻辑，IIFE 幂等：window.__bmW7SyncInit）
 *
 * 一、字幕自动生成开关 / 模式 UI 权威同步
 *   页面加载、visibilitychange 变可见、window focus、以及可见状态下每 15 秒
 *   轻量 GET /api/playmodes/overview（document.hidden 时停发/停表），比较后端
 *   mode 与当前 UI（#pmBar[data-pm-mode]、.pm-btn[data-pm-mode].on、#bmW2SubTxt、
 *   #bmW2SubSwitch、#bmW2UnifiedPanel 镜像按钮、#pmStatus），不一致时按服务端
 *   修正展示状态与文案，并同步 window.__bmPlayMode / BmPlayModes.mode / lastPolicyNote。
 *   只改展示状态，不替换用户歌单、不重载页面、不自动切歌；bmW2Toolbar 的
 *   syncSubState 监听 #pmBar[data-pm-mode]，本补丁通过更新该属性驱动它，
 *   并同步写同值文案，避免互相覆盖。
 *   点击切换（原 .pm-btn[data-pm-mode] 与 #bmW2UnifiedPanel 镜像按钮，或外部调用
 *   BmPlayModes.switchMode）后做两次 GET 核对：POST 失败/未生效时按后端状态回滚并 toast。
 *
 * 二、歌词缓存热更新
 *   页面可见且存在当前 key 时每 8 秒 GET /api/lyrics/<key>（404 时退回 bvid/去 #pN），
 *   只比较 ts / lyric_ver / lines.length；缓存版本变化且当前来源非用户手动指定
 *   （lyricSrcPref[key] 非 auto、非 manual_aligned）时，通过现有 applyLyric /
 *   __bmApplyLyricRes 喂给现有歌词渲染核心，并 kick 首页/全屏/KTV2/K歌窗口/背景/多语言视图；
 *   当前播放时间与选中行保持不跳回 0；ts 未变化不写任何 DOM；换歌清空签名；
 *   记住当前曲目 lyricsFetchedTs 避免重复刷新。失败全程静默，不影响播放。
 * ========================================================================= */
(function(){
  if (window.__bmW7SyncInit) return;
  window.__bmW7SyncInit = true;
  'use strict';

  var MODE_MS = 15000;      // 模式权威同步间隔（仅页面可见时）
  var LYRIC_MS = 8000;      // 歌词缓存轻量核对间隔（仅页面可见且有 curKey 时）
  var OVERVIEW_URL = '/api/playmodes/overview';
  var VALID_MODES = { normal: 1, wallpaper: 1, karaoke_hardsub: 1, ktv: 1 };

  var STATUS_ON = '字幕自动生成：已开启 · 后台自动生成与预取精确字幕（占用显卡）';
  var STATUS_OFF = '字幕自动生成：已关闭 · 后台暂停高负载字幕识别（省显卡）';

  var state = {
    serverMode: '',
    lastOverview: null,
    lastOverviewAt: 0,
    overviewCount: 0,
    overviewSkippedHidden: 0,
    overviewInflight: null,
    syncCount: 0,
    rollbackCount: 0,
    lastSyncAt: 0,
    lastSyncReasons: [],
    modeTimer: 0,
    clickTimer: 0,
    pendingClick: null,
    lyricTimer: 0,
    lyricKey: '',
    lyricSig: '',
    lyricTs: null,
    lyricVer: null,
    lyricWeak: false,
    lyricInflight: null,
    lyricCheckCount: 0,
    lyricApplyCount: 0,
    lyricFallbackCount: 0,
    lyricSkipReason: '',
    lastLyricCheckAt: 0,
    lastLyricApplyAt: 0,
    lastAction: '',
    lastError: ''
  };

  /* ---------------- 基础工具 ---------------- */
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qsa(sel){
    try{ return Array.prototype.slice.call(document.querySelectorAll(sel)); }catch(e){ return []; }
  }
  function normMode(m){
    m = String(m || '');
    return VALID_MODES[m] ? m : 'normal';
  }
  function serverModeOf(d){
    if (!d || typeof d !== 'object') return '';
    var m = d.mode || (d.current && d.current.mode) || '';
    if (VALID_MODES[m]) return m;
    if (d.subtitle_policy && d.subtitle_policy.bg_auto_gen === true) return 'ktv';
    return 'normal';
  }
  function toggleOnOf(mode){ return mode === 'ktv'; }
  function subTxt(toggleOn){ return '字幕自动生成：' + (toggleOn ? '开' : '关'); }
  function modeLabel(mode){
    if (mode === 'ktv') return '开（歌词K歌 · 后台自动字幕）';
    if (mode === 'normal') return '关（自由听歌 · 后台暂停字幕）';
    if (mode === 'wallpaper') return '屏保歌单';
    if (mode === 'karaoke_hardsub') return '硬字幕K歌';
    return String(mode || '');
  }
  function statusTone(txt){
    txt = String(txt || '');
    if (/已开启|火力全开|字幕自动生成：开/.test(txt)) return 'on';
    if (/已关闭|暂停|自由听歌|字幕自动生成：关/.test(txt)) return 'off';
    return '';
  }
  function canonicalStatus(mode){
    if (mode === 'ktv') return STATUS_ON;
    if (mode === 'wallpaper') return '纯享视觉模式 · 已暂停高负载字幕 · 当前歌单不变';
    if (mode === 'karaoke_hardsub') return '当前歌单照常播放（K 歌窗口可单独打开）';
    return STATUS_OFF;
  }
  function showToast(msg){
    try{
      if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(msg, 3000); return; }
    }catch(e){}
    try{ console.log('[W7Sync]', msg); }catch(e){}
  }

  /* ---------------- 模式 UI 快照与比对 ---------------- */
  function uiSnapshot(){
    var bar = $('pmBar');
    var onBtn = bar ? bar.querySelector('.pm-btn[data-pm-mode].on') : null;
    var subEl = $('bmW2SubTxt');
    var sw = $('bmW2SubSwitch');
    var panel = $('bmW2UnifiedPanel');
    var mirOn = panel ? panel.querySelector('.bm-w2-sub-mirror button[data-bm-w2-sub].on') : null;
    var stEl = $('pmStatus');
    var stTxt = stEl ? String(stEl.textContent || '') : '';
    return {
      barMode: bar ? String(bar.getAttribute('data-pm-mode') || '') : '',
      btnOn: onBtn ? String(onBtn.getAttribute('data-pm-mode') || '') : '',
      subTxt: subEl ? String(subEl.textContent || '') : '',
      hasSubEl: !!subEl,
      hasSwitch: !!sw,
      swOn: !!(sw && sw.classList.contains('on')),
      hasMirror: !!panel,
      mirOn: mirOn ? String(mirOn.getAttribute('data-bm-w2-sub') || '') : '',
      status: stTxt,
      statusTone: statusTone(stTxt)
    };
  }

  /* 返回与后端不一致的原因列表；空数组 = UI 已如实反映服务端 */
  function diffReasons(serverMode){
    var expBtn = serverMode === 'ktv' ? 'ktv' : 'normal';
    var expOn = toggleOnOf(serverMode);
    var ui = uiSnapshot();
    var out = [];
    if (ui.barMode !== serverMode) out.push('bar:' + ui.barMode + '->' + serverMode);
    if (ui.btnOn !== expBtn) out.push('btn:' + ui.btnOn + '->' + expBtn);
    if (ui.hasSubEl && ui.subTxt !== subTxt(expOn)) out.push('subtxt:' + ui.subTxt + '->' + subTxt(expOn));
    if (ui.hasSwitch && ui.swOn !== expOn) out.push('switch:' + ui.swOn + '->' + expOn);
    if (ui.hasMirror && ui.mirOn !== expBtn) out.push('mirror:' + ui.mirOn + '->' + expBtn);
    if (serverMode === 'ktv' || serverMode === 'normal'){
      var wantTone = serverMode === 'ktv' ? 'on' : 'off';
      if (ui.statusTone !== wantTone) out.push('status:' + (ui.statusTone || 'unknown') + '->' + wantTone);
    }
    return out;
  }

  /* 按服务端模式修正展示状态与文案（只改展示，不动歌单/播放/页面） */
  function applyServerMode(serverMode, d){
    serverMode = normMode(serverMode);
    var expBtn = serverMode === 'ktv' ? 'ktv' : 'normal';
    var expOn = toggleOnOf(serverMode);
    var ui = uiSnapshot();

    var bar = $('pmBar');
    if (bar && bar.getAttribute('data-pm-mode') !== serverMode) bar.setAttribute('data-pm-mode', serverMode);
    qsa('#pmBar .pm-btn[data-pm-mode]').forEach(function(btn){
      var on = btn.getAttribute('data-pm-mode') === expBtn;
      if (btn.classList.contains('on') !== on) btn.classList.toggle('on', on);
      if (btn.getAttribute('aria-pressed') !== (on ? 'true' : 'false')) btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    try{ if (document.body) document.body.classList.toggle('pm-hardsub-on', serverMode === 'karaoke_hardsub'); }catch(e){}
    try{ window.__bmPlayMode = serverMode; }catch(e){}
    try{
      var pm = window.BmPlayModes;
      if (pm && typeof pm === 'object'){
        // 同步模块内部状态，避免 getMode()/后续巡检继续使用旧模式
        pm.mode = serverMode;
        if (d && d.subtitle_policy && d.subtitle_policy.note) pm.lastPolicyNote = String(d.subtitle_policy.note);
        if (d) pm.lastOverview = d;
      }
    }catch(e){}

    // 状态文案：#pmStatus（按语义判断是否需要替换，避免覆盖同义的瞬时文案）
    var stEl = $('pmStatus');
    if (stEl){
      var toneNow = statusTone(stEl.textContent);
      var needStatus = false;
      if (serverMode === 'ktv' || serverMode === 'normal'){
        needStatus = toneNow !== (serverMode === 'ktv' ? 'on' : 'off');
      } else {
        needStatus = ui.barMode !== serverMode || !String(stEl.textContent || '').trim();
      }
      if (needStatus){
        var want = canonicalStatus(serverMode);
        stEl.textContent = want;
        stEl.title = want;
      }
    }

    // 首页「字幕自动生成」开关（与 bmW2Toolbar syncSubState 完全同格式；toolbar 随 data-pm-mode 属性变化还会幂等再写一次同值）
    var sw = $('bmW2SubSwitch');
    if (sw){
      if (sw.classList.contains('on') !== expOn) sw.classList.toggle('on', expOn);
      var tip = '字幕自动生成当前：' + (expOn ? '开（后台预生成精确字幕，占显卡）' : '关（省显卡低占用）') + '。点击展开 / 收起开关，不改变当前模式与歌单';
      if (sw.title !== tip) sw.title = tip;
    }
    var subEl = $('bmW2SubTxt');
    if (subEl){
      var sTxt = subTxt(expOn);
      if (subEl.textContent !== sTxt) subEl.textContent = sTxt;
    }

    // 统一设置面板镜像按钮（不触碰其点击监听，只同步高亮/aria）
    qsa('#bmW2UnifiedPanel .bm-w2-sub-mirror button[data-bm-w2-sub]').forEach(function(b){
      var on = b.getAttribute('data-bm-w2-sub') === expBtn;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      if (b.getAttribute('aria-pressed') !== (on ? 'true' : 'false')) b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });

    // 一键精选面板里的字幕策略备注（有服务端 note 时同步）
    var pn = $('pmPolicyNote');
    var note = (d && d.subtitle_policy && d.subtitle_policy.note) ? String(d.subtitle_policy.note) : '';
    if (pn && note && pn.textContent !== note) pn.textContent = note;
  }

  /* ---------------- 权威 GET /api/playmodes/overview（可见时才发） ---------------- */
  function fetchOverview(force){
    if (document.hidden){
      state.overviewSkippedHidden++;
      return Promise.resolve({ hidden: true, skipped: true });
    }
    if (state.overviewInflight && !force) return state.overviewInflight;
    state.overviewCount++;
    state.lastOverviewAt = Date.now();
    var p;
    try{
      p = fetch(OVERVIEW_URL, { method: 'GET', cache: 'no-store' });
    }catch(e){
      state.lastError = String((e && e.message) || e);
      return Promise.resolve(null);
    }
    var wrapped = p.then(function(r){
      return r.json().catch(function(){ return null; });
    }).then(function(d){
      if (!d || d.ok === false) return d || null;
      var serverMode = serverModeOf(d);
      if (!serverMode) return d;
      state.lastOverview = d;
      state.serverMode = serverMode;
      var reasons = diffReasons(serverMode);
      if (reasons.length){
        var before = uiSnapshot().barMode;
        applyServerMode(serverMode, d);
        state.lastSyncAt = Date.now();
        state.lastSyncReasons = reasons;
        state.syncCount++;
        state.lastAction = 'mode_sync:' + before + '->' + serverMode;
      }
      return d;
    }).catch(function(){ return null; });
    if (!force){
      state.overviewInflight = wrapped;
      wrapped.then(function(){ if (state.overviewInflight === wrapped) state.overviewInflight = null; },
                   function(){ if (state.overviewInflight === wrapped) state.overviewInflight = null; });
    }
    return wrapped;
  }

  /* ---------------- 定时器与事件（隐藏停表，可见恢复） ---------------- */
  function stopModeTimer(){
    if (state.modeTimer){ clearInterval(state.modeTimer); state.modeTimer = 0; }
  }
  function startModeTimer(){
    stopModeTimer();
    if (document.hidden) return;
    state.modeTimer = setInterval(function(){
      try{
        if (document.hidden){ stopModeTimer(); return; }
        fetchOverview(false);
      }catch(e){ state.lastError = String((e && e.message) || e); }
    }, MODE_MS);
  }
  function onVisibilityChange(){
    if (document.hidden){ stopModeTimer(); return; }
    fetchOverview(false);
    startModeTimer();
  }
  function onWindowFocus(){
    if (document.hidden){ state.overviewSkippedHidden++; return; }
    if (!state.modeTimer) startModeTimer();
    // 焦点事件可能密集触发：900ms 内已拉过就不再重复请求
    if (Date.now() - state.lastOverviewAt < 900) return;
    fetchOverview(false);
  }

  /* ---------------- 点击切换核对：POST 失败/未生效时回滚并 toast ---------------- */
  function scheduleClickVerify(delay){
    if (state.clickTimer){ clearTimeout(state.clickTimer); state.clickTimer = 0; }
    state.clickTimer = setTimeout(function(){
      state.clickTimer = 0;
      try{ verifyPendingClick(); }catch(e){ state.lastError = String((e && e.message) || e); }
    }, delay);
  }
  function noteModeClick(req){
    req = normMode(req);
    state.pendingClick = { mode: req, t: Date.now(), tries: 0 };
    scheduleClickVerify(900);
  }
  function verifyPendingClick(){
    var p = state.pendingClick;
    if (!p) return;
    if (Date.now() - p.t > 8000){ state.pendingClick = null; return; }
    if (document.hidden) return;
    fetchOverview(true).then(function(d){
      var cur = state.pendingClick;
      if (!cur || cur.t !== p.t) return;
      if (!d || d.ok === false || d.hidden) return;
      var serverMode = serverModeOf(d);
      if (!serverMode) return;
      if (serverMode === cur.mode){ state.pendingClick = null; return; }
      cur.tries++;
      if (cur.tries < 2){ scheduleClickVerify(1000); return; }
      // 多次核对仍与请求模式不一致：POST 失败/被拒绝/未落地，按服务端真实模式回滚
      applyServerMode(serverMode, d);
      state.lastAction = 'click_failed_rollback:' + cur.mode + '->' + serverMode;
      state.rollbackCount++;
      state.pendingClick = null;
      showToast('切换未生效：服务端仍为' + modeLabel(serverMode) + '，已按后端状态恢复显示');
    }).catch(function(){});
  }

  /* ---------------- 歌词缓存热更新 ---------------- */
  function mainObj(){ return window.__bmMain || null; }
  function curKeyNow(){
    try{ var M = mainObj(); if (M && M.curKey) return String(M.curKey); }catch(e){}
    try{ var b = window.__bmLyrBridge; if (b && b.curKey) return String(b.curKey); }catch(e){}
    return '';
  }
  function altKeyFor(key){
    var alt = '';
    try{
      var M = mainObj();
      var it = (M && M.byKey && M.byKey.get) ? M.byKey.get(key) : null;
      if (it && it.bvid) alt = String(it.bvid);
    }catch(e){}
    if (!alt && key && key.indexOf('#') >= 0) alt = key.split('#')[0];
    if (alt === key) alt = '';
    return alt;
  }
  function currentLyricObj(){
    try{ var M = mainObj(); return M ? M.lyricData : null; }catch(e){ return null; }
  }
  function linesLenOf(obj){
    try{
      if (!obj) return 0;
      if (Array.isArray(obj.lines)) return obj.lines.length;
      if (Array.isArray(obj._lines)) return obj._lines.length;
      return 0;
    }catch(e){ return 0; }
  }
  /* 只取 ts / lyric_ver / lines.length 三个轻量字段做版本签名 */
  function sigFields(o){
    if (!o || typeof o !== 'object') return { ts: '', ver: '', len: 0 };
    return {
      ts: (o.ts != null) ? String(o.ts) : '',
      ver: (o.lyric_ver != null) ? String(o.lyric_ver) : '',
      len: linesLenOf(o)
    };
  }
  function sigJoin(f){ return f.ts + '|' + f.ver + '|' + f.len; }
  function sigOf(o){ return sigJoin(sigFields(o)); }

  /* 当前来源是否被用户手动指定 / 手动校对锁定
     说明：页面的 lyricSrcPref 在主播放器 IIFE 内部（非 window 属性），跨脚本无法直接读到，
     因此这里综合：① 若将来暴露到全局则直接读；② 歌词数据上的 manual_aligned / manual_preserved 标记；
     ③ 本会话内捕获到的用户「歌词源」弹窗手动点选（manualPickKeys，换歌自动隔离 key）。 */
  var manualPickKeys = {};
  function isManualLocked(key){
    try{
      if (typeof lyricSrcPref !== 'undefined' && lyricSrcPref && lyricSrcPref[key] && lyricSrcPref[key] !== 'auto'){
        return 'srcpref:' + String(lyricSrcPref[key]);
      }
    }catch(e){}
    try{
      if (manualPickKeys && manualPickKeys[key]) return String(manualPickKeys[key]);
    }catch(e){}
    try{
      var ld = currentLyricObj();
      if (ld && (ld.manual_q || ld.manual_search)) return 'manual_q';
      if (ld && ld.manual_aligned === true) return 'manual_aligned';
      if (ld && ld.manual_preserved === true) return 'manual_preserved';
      if (ld && ld.source === 'asr_local') return 'asr_local';
    }catch(e){}
    return '';
  }

  function lyricFetch(key){
    var url = '/api/lyrics/' + encodeURIComponent(key);
    try{
      return fetch(url, { method: 'GET', cache: 'no-store' }).then(function(r){
        return r.json().catch(function(){ return null; }).then(function(j){ return { status: r.status, json: j }; });
      }).catch(function(){ return { status: 0, json: null }; });
    }catch(e){
      return Promise.resolve({ status: 0, json: null });
    }
  }

  /* 把后端修正后的歌词喂给现有歌词渲染核心：不重置播放时间/选中行，各视图一起刷新 */
  function applyRefreshedLyric(d, key){
    var M = mainObj();
    if (!M || curKeyNow() !== key) return false;
    if (isManualLocked(key)) return false;
    var prevOff = 0;
    try{ prevOff = Number(M.ktvOffset) || 0; }catch(e){}
    var payload = d;
    try{ payload = JSON.parse(JSON.stringify(d)); }catch(e){ payload = d; }
    var ok = false;
    try{
      // 复用页面官方桥（内部即 __bmMain.applyLyric：绝不碰 audio 进度，只重绘歌词并回填当前位置）
      if (typeof window.__bmApplyLyricRes === 'function') ok = !!window.__bmApplyLyricRes(payload, key);
    }catch(e){ ok = false; }
    if (!ok){
      try{ if (typeof M.applyLyric === 'function'){ M.applyLyric(payload, key); ok = true; } }catch(e){ ok = false; }
    }
    if (!ok) return false;

    // applyLyric 内部会 setKtvOffset(0) 归零对轴偏移：恢复用户本曲既有偏移，避免播放感知跳变
    if (prevOff){
      try{
        var b = window.__bmLyrBridge;
        if (b && typeof b.setKtvOffset === 'function') b.setKtvOffset(prevOff);
        else if (typeof window.BmSetKtvOffset === 'function') window.BmSetKtvOffset(prevOff);
      }catch(e){}
    }

    // 行数变化时让中文译文轨按新歌词重新拉取（不阻塞、不改动用户开关）
    try{
      var ts = window.__bmTrState;
      var n = Array.isArray(payload.lines) ? payload.lines.length : 0;
      if (ts && ts.on && Array.isArray(ts.trans) && ts.trans.length !== n){
        ts.trans = null;
        if (typeof window.__bmTrFetch === 'function') window.__bmTrFetch(key, false);
      }
    }catch(e){}

    // 驱动各视图立即按新数据重算：多语言/罗马音视图 + 统一核心(首页/全屏/KTV2/背景) + K歌窗口
    try{ if (window.__bmW5Multi && typeof window.__bmW5Multi.refresh === 'function') window.__bmW5Multi.refresh(); }catch(e){}
    try{ if (window.BmLyricCore && typeof window.BmLyricCore.kick === 'function') window.BmLyricCore.kick(true); }catch(e){}
    try{
      if (typeof window.__bmKtv2Update === 'function' && (!window.__bmKtv2ActiveCheck || window.__bmKtv2ActiveCheck())){
        window.__bmKtv2Update();
      }
    }catch(e){}
    try{ if (window.__bmKtv2 && typeof window.__bmKtv2.update === 'function') window.__bmKtv2.update(); }catch(e){}
    try{ if (typeof window.updateKtv === 'function') window.updateKtv(); }catch(e){}

    state.lyricApplyCount++;
    state.lastLyricApplyAt = Date.now();
    state.lastAction = 'lyric_refresh:' + key + ':' + (payload.ts != null ? payload.ts : '') + ':' + (Array.isArray(payload.lines) ? payload.lines.length : 0);
    return true;
  }

  /* 每 8 秒轻量核对一次 /api/lyrics/<key>；只有版本签名变化才刷新 */
  function lyricCheck(force){
    if (document.hidden) return Promise.resolve({ hidden: true });
    if (state.lyricInflight && !force) return state.lyricInflight;
    var key = curKeyNow();
    if (!key) return Promise.resolve({ key: '', skip: 'nokey' });
    if (state.lyricKey !== key){
      // 换歌：清空上一首的签名/基线/已记 ts，避免把上一首的结果误套到新歌
      state.lyricKey = key;
      state.lyricSig = '';
      state.lyricTs = null;
      state.lyricVer = null;
      state.lyricWeak = false;
      state.lyricSkipReason = '';
    }
    state.lyricCheckCount++;
    state.lastLyricCheckAt = Date.now();

    var p = lyricFetch(key).then(function(res){
      // 404 / 曲目不存在：退回 bvid 或去掉 #pN 后缀再试一次
      var j = res && res.json;
      var notFound = res && (res.status === 404 || (j && j.ok === false && /曲目不存在/.test(String(j.error || ''))));
      if (notFound){
        var alt = altKeyFor(key);
        if (alt && alt !== key){
          state.lyricFallbackCount++;
          return lyricFetch(alt).then(function(r2){
            return { status: r2.status, json: r2.json, usedKey: alt };
          });
        }
      }
      return { status: res && res.status, json: j, usedKey: key };
    }).then(function(res){
      var d = res && res.json;
      if (!d || d.ok === false || !Array.isArray(d.lines) || !d.lines.length) return { skip: 'badresp' };
      if (d.smart_pending === true && !d.lines.length) return { skip: 'pending' };
      if (curKeyNow() !== key) return { skip: 'keychanged' };

      var f = sigFields(d);
      var curSig = sigJoin(f);
      var rawTs = (d.ts != null) ? d.ts : null;
      var rawVer = (d.lyric_ver != null) ? d.lyric_ver : null;
      var ld = currentLyricObj();
      var base = sigFields(ld);

      // 首次：以当前正在显示的歌词响应作为基线（后台修正后 ts/lyric_ver/行数才会不同）
      if (!state.lyricSig){
        if (!ld || !base.len) return { skip: 'nolyric', sig: curSig };
        state.lyricSig = sigJoin(base);
        state.lyricWeak = !(base.ts || base.ver);
      }

      if (curSig === state.lyricSig){
        if (state.lyricWeak && f.ts){
          state.lyricSig = curSig;
          state.lyricWeak = false;
          state.lyricTs = rawTs;
          state.lyricVer = rawVer;
        }
        return { same: true, sig: curSig };
      }

      // 基线较弱（当前显示歌词无 ts/lyric_ver）且行数一致：仅补记签名，不写 DOM
      if (state.lyricWeak && f.len === base.len){
        state.lyricSig = curSig;
        state.lyricWeak = false;
        state.lyricTs = rawTs;
        state.lyricVer = rawVer;
        return { adopted: true, sig: curSig };
      }

      // 用户本会话手动换源 / 手动校对锁定：不覆盖，但记住新签名避免每轮重复判定
      var lock = isManualLocked(key);
      if (lock){
        state.lyricSkipReason = lock;
        state.lyricSig = curSig;
        state.lyricTs = rawTs;
        state.lyricVer = rawVer;
        return { locked: lock, sig: curSig };
      }

      // 版本变化：热更新歌词（失败静默）
      var applied = applyRefreshedLyric(d, key);
      if (applied){
        state.lyricSig = curSig;
        state.lyricTs = rawTs;
        state.lyricVer = rawVer;
        return { applied: true, sig: curSig, len: f.len };
      }
      return { applyFailed: true, sig: curSig };
    }).catch(function(){ return { error: true }; });

    state.lyricInflight = p;
    p.then(function(){ if (state.lyricInflight === p) state.lyricInflight = null; },
           function(){ if (state.lyricInflight === p) state.lyricInflight = null; });
    return p;
  }

  function startLyricTimer(){
    if (state.lyricTimer) clearInterval(state.lyricTimer);
    state.lyricTimer = setInterval(function(){
      try{
        if (document.hidden) return;
        lyricCheck(false);
      }catch(e){ state.lastError = String((e && e.message) || e); }
    }, LYRIC_MS);
  }

  /* ---------------- 事件绑定（只绑定一次） ---------------- */
  document.addEventListener('visibilitychange', function(){
    try{ onVisibilityChange(); }catch(e){ state.lastError = String((e && e.message) || e); }
  });
  window.addEventListener('focus', function(){
    try{ onWindowFocus(); }catch(e){ state.lastError = String((e && e.message) || e); }
  });
  window.addEventListener('pageshow', function(){
    try{ if (!document.hidden) onWindowFocus(); }catch(e){}
  });

  // 捕获阶段先记录点击意图（早于 BmPlayModes / bmW2Toolbar 的点击处理）
  document.addEventListener('click', function(e){
    try{
      var t = e.target;
      if (!t || !t.closest) return;
      // 用户手动点选「歌词源」弹窗里的候选/平台行：本会话内锁定该 key，后续自动热更新不再覆盖
      if (t.closest('#lyricSrcPop') && (t.closest('[data-cand-id]') || t.closest('[data-src]') || t.closest('.lsp-row'))){
        var mk = curKeyNow();
        if (mk) manualPickKeys[mk] = 'user_pick_src';
        return;
      }
      var btn = t.closest('#pmBar .pm-btn[data-pm-mode]') || t.closest('#bmW2UnifiedPanel [data-bm-w2-sub]');
      if (!btn) return;
      var req = btn.getAttribute('data-pm-mode') || btn.getAttribute('data-bm-w2-sub');
      if (req !== 'normal' && req !== 'ktv') return;
      noteModeClick(req);
    }catch(err){ state.lastError = String((err && err.message) || err); }
  }, true);

  // 外部代码直接调用 BmPlayModes.switchMode 时同样纳入核对（内部按钮点击不经过此包装，由上面的点击监听覆盖）
  try{
    var pmObj = window.BmPlayModes;
    if (pmObj && typeof pmObj.switchMode === 'function' && !pmObj.__bmW7Wrapped){
      var origSwitch = pmObj.switchMode;
      pmObj.switchMode = function(mode, opts){
        try{ if (mode === 'normal' || mode === 'ktv') noteModeClick(mode); }catch(e){}
        return origSwitch.apply(pmObj, arguments);
      };
      pmObj.__bmW7Wrapped = true;
    }
  }catch(e){}

  /* ---------------- 启动 ---------------- */
  function boot(){
    try{ startModeTimer(); }catch(e){ state.lastError = String((e && e.message) || e); }
    try{ startLyricTimer(); }catch(e){ state.lastError = String((e && e.message) || e); }
    // 页面加载后立即做一次权威同步（放到定时器里，不阻塞首屏脚本）
    setTimeout(function(){
      try{ if (!document.hidden) fetchOverview(false); }catch(e){ state.lastError = String((e && e.message) || e); }
    }, 60);
    setTimeout(function(){
      try{ if (!document.hidden) lyricCheck(false); }catch(e){ state.lastError = String((e && e.message) || e); }
    }, 1500);
  }
  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }

  /* ---------------- 测试 / 调试接口 ---------------- */
  window.__bmW7Sync = {
    version: '7.0.0',
    intervals: { modeMs: MODE_MS, lyricMs: LYRIC_MS },
    checkModes: function(){ return fetchOverview(true); },
    checkLyrics: function(){ return lyricCheck(true); },
    syncNow: function(){ return fetchOverview(true); },
    getState: function(){
      var ui = uiSnapshot();
      var key = curKeyNow();
      return {
        init: !!window.__bmW7SyncInit,
        serverMode: state.serverMode || '',
        ui: ui,
        modeTimerActive: !!state.modeTimer,
        lyricTimerActive: !!state.lyricTimer,
        overviewCount: state.overviewCount,
        overviewSkippedHidden: state.overviewSkippedHidden,
        syncCount: state.syncCount,
        rollbackCount: state.rollbackCount,
        lastSyncAt: state.lastSyncAt,
        lastSyncReasons: state.lastSyncReasons.slice(),
        lastOverviewAt: state.lastOverviewAt,
        key: key,
        lyricKey: state.lyricKey || '',
        lyricSig: state.lyricSig || '',
        lyricTs: state.lyricTs,
        lyricVer: state.lyricVer,
        lyricsFetchedTs: state.lyricTs,
        lyricCheckCount: state.lyricCheckCount,
        lyricApplyCount: state.lyricApplyCount,
        lyricFallbackCount: state.lyricFallbackCount,
        lyricSkipReason: state.lyricSkipReason || '',
        lastLyricCheckAt: state.lastLyricCheckAt,
        lastLyricApplyAt: state.lastLyricApplyAt,
        pendingClick: state.pendingClick ? { mode: state.pendingClick.mode, tries: state.pendingClick.tries } : null,
        lastAction: state.lastAction || '',
        lastError: state.lastError || ''
      };
    }
  };
})();
