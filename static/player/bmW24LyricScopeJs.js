
(function(){
  'use strict';
  if (window.__bmLyricScope && window.__bmLyricScope.version === 'w24-1') return;

  var VERSION = 'w24-1';
  var KEYS = {
    home: 'bm_w24_lyr_home_on',
    fs: 'bm_w24_lyr_fs_on',
    ktv: 'bm_w24_lyr_ktv_on',
    ktvPop: 'bm_w24_lyr_ktv_pop_on'
  };
  var STAGES = ['home', 'fs', 'ktv', 'ktvPop'];
  var DBG = {
    homeSet: 0, fsSet: 0, ktvSet: 0, popSet: 0,
    guardClean: 0, guardSync: 0, w22Neutralize: 0, w22ReNeutralize: 0,
    externalHomeAdopt: 0, fxExternalSync: 0, mpDockMounts: 0,
    lastSrc: 'init'
  };

  /* ---------------- 基础工具 ---------------- */
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qa(sel, r){ try{ return Array.prototype.slice.call((r || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function setCls(el, c, on){
    if (!el || !el.classList) return false;
    on = !!on;
    if (el.classList.contains(c) !== on){ try{ el.classList.toggle(c, on); return true; }catch(e){} }
    return false;
  }
  function setText(el, t){ if (el && el.textContent !== t){ try{ el.textContent = t; return true; }catch(e){} } return false; }
  function lsRaw(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function lsSetRaw(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
  function lsDelRaw(k){ try{ localStorage.removeItem(k); }catch(e){} }
  function lsBool(k, def){
    var r = lsRaw(k);
    if (r == null || r === '') return def;
    if (r === 'true' || r === '1') return true;
    if (r === 'false' || r === '0') return false;
    try{ var v = JSON.parse(r); if (typeof v === 'boolean') return v; }catch(e){}
    return def;
  }
  function lsSaveBool(k, v){ lsSetRaw(k, v ? 'true' : 'false'); }   /* 直写 LS：不触发 __bmUiPrefsTouch */
  function normStage(s){
    s = String(s || '');
    if (STAGES.indexOf(s) >= 0) return s;
    if (s === 'fullscreen' || s === 'stage') return 'fs';
    if (s === 'ktv_pop' || s === 'pop' || s === 'popup') return 'ktvPop';
    return '';
  }
  function stackStr(){
    try{ return String(new Error().stack || '').slice(0, 1600); }catch(e){ return ''; }
  }
  function microtask(fn){
    try{ if (typeof queueMicrotask === 'function'){ queueMicrotask(fn); return; } }catch(e){}
    try{ Promise.resolve().then(fn); }catch(e){}
  }
  function stopEv(e){
    try{ e.preventDefault(); }catch(_){}
    try{ e.stopImmediatePropagation(); }catch(_){}
    try{ e.stopPropagation(); }catch(_){}
  }

  /* 捕获原生定时器（供有限次启动对齐定时器使用，不受过滤器影响） */
  var rawSetTimeout = window.setTimeout.bind(window);

  /* ---------------- 原函数引用（包装前捕获） ---------------- */
  var w22api = window.__bmW22LyricUI || null;
  var w22SetLyricsOrig = w22api && typeof w22api.setLyrics === 'function' ? w22api.setLyrics : null;
  var w22LyricsOnOrig = w22api && typeof w22api.lyricsOn === 'function' ? w22api.lyricsOn : null;
  var bridge = window.__bmLyrBridge || null;
  var LSobj = bridge && bridge.LS ? bridge.LS : null;
  var origLSSet = LSobj && LSobj.set ? LSobj.set : null;
  var origCoreSetLyric = bridge && typeof bridge.setLyricShownCore === 'function' ? bridge.setLyricShownCore.bind(bridge) : null;
  var origBridgeApplyStyle = bridge && typeof bridge.applyStyle === 'function' ? bridge.applyStyle.bind(bridge) : null;

  var w9 = window.__bmW9Card || null;
  var nativeW9SetShow = w9 && typeof w9.setShow === 'function' ? w9.setShow : null;
  var nativeW9GetState = w9 && typeof w9.getState === 'function' ? w9.getState : null;
  var nativeW9GetLayout = w9 && typeof w9.getLayout === 'function' ? w9.getLayout : null;

  /* 状态容器 */
  var S = { home: true, fs: true, ktv: true, ktvPop: true };
  var _fxBacking = (bridge && bridge.fx) ? (bridge.fx.on !== false) : true;

  /* 内部控制标志 */
  var NEUTRALIZING = false;
  var INTERNAL_CLICK = 0;
  var INTERNAL_HOME = 0;
  var INTERNAL_FX = 0;
  var INTERNAL_NATIVE = 0;
  var SETTING = {};

  /* ============================================================
     A) 原生首页 lyricShown 真值维持（只允许为 true）
     ============================================================ */
  function setNativeLyricTrueQuiet(){
    try{
      if (!origCoreSetLyric) return;
      if (bridge && bridge.lyricShownNow === false){
        INTERNAL_NATIVE++;
        try{ origCoreSetLyric(true); }finally{ INTERNAL_NATIVE--; }
      } else {
        /* 双保险：去掉原生隐藏类，不触碰 show.lyr */
        var lb = $('lyricBox');
        if (lb && (lb.classList.contains('hidden') || lb.classList.contains('lyric-text-only-off'))){
          INTERNAL_NATIVE++;
          try{ origCoreSetLyric(true); }finally{ INTERNAL_NATIVE--; }
        }
      }
    }catch(e){}
    try{
      if (lsRaw('bm_lyric_hidden') !== 'false') lsSetRaw('bm_lyric_hidden', 'false');
      if (sessionStorage.getItem('bm_lyric_hid_sess') !== '0') sessionStorage.setItem('bm_lyric_hid_sess', '0');
    }catch(e){}
  }

  /* ============================================================
     B) W22 全局总开关中性化（隔离事务，快照恢复一切非 W22 副作用）
     ============================================================ */
  function neutralizeW22(src){
    if (!w22SetLyricsOrig) return true;
    if (NEUTRALIZING) return false;
    NEUTRALIZING = true;
    DBG.w22Neutralize++;
    DBG.lastSrc = String(src || 'neutralize');

    var fxObj = bridge && bridge.fx ? bridge.fx : null;
    var fxOnSnap = fxObj ? fxObj.on : _fxBacking;
    var fxLsSnap = lsRaw('bm_fx_lyr_cfg');
    var kt = $('ktvLayer'), kb = $('btnKtvLyric'), kvB = $('kv14Lyric'), mw = $('mvWin'), fxSt = $('fxStage');
    var snap = {
      ktCls: kt ? kt.className : '', ktSt: kt ? kt.getAttribute('style') : null,
      kbCls: kb ? kb.className : '', kbTxt: kb ? kb.textContent : '',
      kvCls: kvB ? kvB.className : '',
      mwFxOff: mw ? mw.classList.contains('fxs-lyrics-off') : false,
      fxStOff: fxSt ? fxSt.classList.contains('fxs-lyrics-off') : false,
      lsKtvOn: lsRaw('bm_ktv_lyric_on'), lsKv14: lsRaw('bm_kv14_kara_v1'),
      lsW15Man: lsRaw('bm_w15e_autopreset_manual_v1'),
      lsLyrHid: lsRaw('bm_lyric_hidden'), ssLyrHid: null
    };
    try{ snap.ssLyrHid = sessionStorage.getItem('bm_lyric_hid_sess'); }catch(e){}

    var w15Obj = window.__bmW15E || null, w15SetMan = w15Obj && w15Obj.setManual;
    function restoreLs(k, v){ if (v == null) lsDelRaw(k); else lsSetRaw(k, v); }

    try{
      if (w15Obj && typeof w15SetMan === 'function') w15Obj.setManual = function(){ return true; };
      if (LSobj && origLSSet){
        LSobj.set = function(k){
          if (k === 'fx_lyr_cfg' || k === 'lyric_hidden' || k === 'ktv_lyric_on' || k === 'lyric_color') return;
          return origLSSet.apply(this, arguments);
        };
      }
      try{ w22SetLyricsOrig(true); }catch(e){}
    }catch(e){
    } finally {
      try{
        if (w15Obj && w15SetMan) w15Obj.setManual = w15SetMan;
        if (LSobj && origLSSet) LSobj.set = origLSSet;
        restoreLs('bm_fx_lyr_cfg', fxLsSnap);
        restoreLs('bm_ktv_lyric_on', snap.lsKtvOn);
        restoreLs('bm_kv14_kara_v1', snap.lsKv14);
        restoreLs('bm_w15e_autopreset_manual_v1', snap.lsW15Man);
        restoreLs('bm_lyric_hidden', snap.lsLyrHid);
        try{ if (snap.ssLyrHid == null) sessionStorage.removeItem('bm_lyric_hid_sess'); else sessionStorage.setItem('bm_lyric_hid_sess', snap.ssLyrHid); }catch(e){}
        if (fxObj){ try{ fxObj.on = fxOnSnap; }catch(e){} }
        if (fxObj && bridge && bridge.fx && bridge.fx !== fxObj){ bridge.fx.on = fxOnSnap; }
        if (kt){ kt.className = snap.ktCls; if (snap.ktSt == null) kt.removeAttribute('style'); else kt.setAttribute('style', snap.ktSt); }
        if (kb){ kb.className = snap.kbCls; kb.textContent = snap.kbTxt; }
        if (kvB) kvB.className = snap.kvCls;
        if (mw) setCls(mw, 'fxs-lyrics-off', snap.mwFxOff);
        if (fxSt) setCls(fxSt, 'fxs-lyrics-off', snap.fxStOff);
      }catch(e2){}
      NEUTRALIZING = false;
    }
    try{ if (document.body) document.body.classList.remove('w22-all-lyr-off'); }catch(e){}
    /* 同步 W22 LS 键固定为 true（与闭包一致，杜绝下次解析期读到 false 先排 60ms 定时器） */
    lsSetRaw('bm_w22_lyr_on', 'true');
    return true;
  }

  function checkW22ClosureMicrotask(){
    microtask(function(){
      try{
        if (NEUTRALIZING) return;
        if (w22LyricsOnOrig && w22LyricsOnOrig() !== true){
          DBG.w22ReNeutralize++;
          neutralizeW22('closure-repair');
          installLSSetDedupe();
          applyAllScopes('closure-repair', { quietKtv: false });
        }
      }catch(e){}
    });
  }

  /* ---------------- Storage.prototype.setItem 守卫（仅针对 bm_w22_lyr_on 的 false 回写） ---------------- */
  (function wrapStorageSetItem(){
    try{
      var proto = Storage.prototype;
      if (!proto || !proto.setItem || proto.setItem.__w24Ls) return;
      var orig = proto.setItem;
      var w = function(k, v){
        try{
          if (this === localStorage && String(k) === 'bm_w22_lyr_on'){
            var on = (String(v) === 'true' || String(v) === '1' || v === true);
            if (!on){
              checkW22ClosureMicrotask();
              return orig.call(this, k, 'true');
            }
          }
        }catch(e){}
        return orig.apply(this, arguments);
      };
      w.__w24Ls = true;
      proto.setItem = w;
    }catch(e){}
  })();

  /* ---------------- setTimeout 过滤器：精准吞掉 W22 全局化开关定时器 ---------------- */
  (function wrapSetTimeout(){
    try{
      var orig = window.setTimeout;
      if (!orig || orig.__w24Ls) return;
      var w = function(fn, ms){
        try{
          if (typeof fn === 'function' && (ms === 24 || ms === 40 || ms === 60)){
            var s = String(fn);
            if (s.indexOf('adoptFromToggle') >= 0 || s.indexOf('setAllLyrics') >= 0) return 0;
          }
        }catch(e){}
        return orig.apply(this, arguments);
      };
      w.__w24Ls = true;
      window.setTimeout = w;
    }catch(e){}
  })();

  /* ---------------- LS.set 去重 + 禁止 lyric_hidden=true（值未变不触发 ui_prefs 同步） ---------------- */
  function installLSSetDedupe(){
    try{
      if (!LSobj || !origLSSet || LSobj.set === origLSSet) return;
      if (LSobj.set && LSobj.set.__w24Ls) return;
      var w = function(k, v){
        try{
          if (k === 'lyric_hidden'){ if (v) return; }
          var s = JSON.stringify(v);
          if (localStorage.getItem('bm_' + k) === s) return;   /* 值未变：零写入、零服务端推送 */
          return origLSSet.call(this, k, v);
        }catch(e){ return origLSSet.apply(this, arguments); }
      };
      w.__w24Ls = true;
      LSobj.set = w;
    }catch(e){}
  }

  /* ============================================================
     C) fs 舞台状态：fxsLyrCfg.on 访问器（单一事实源 _fxBacking）+ fxs-lyrics-off 守卫
     ============================================================ */
  function fxOnGet(){ return _fxBacking; }
  function fxOnSet(v){
    var nv = !!v;
    if (nv === _fxBacking) return;
    if (INTERNAL_FX > 0 || NEUTRALIZING){ _fxBacking = nv; return; }
    var st = stackStr();
    if (st.indexOf('setAllLyrics') >= 0 || st.indexOf('adoptFromToggle') >= 0 || st.indexOf('syncOnUi') >= 0) return;
    /* 其余原生舞台写入（lyrSetOn / W15 手动锁 / W21 舞台避让）同步进入 _fsBacking 并同步类，保持单一事实源不发散 */
    _fxBacking = nv;
    S.fs = nv;
    lsSaveBool(KEYS.fs, nv);
    applyFsDomOnly();
    DBG.fxExternalSync++;
    syncFsToolButtons();
  }
  function armFxAccessor(){
    try{
      if (!bridge || !bridge.fx) return;
      var obj = bridge.fx;
      var d = Object.getOwnPropertyDescriptor(obj, 'on');
      if (d && d.get === fxOnGet && d.set === fxOnSet) return;
      var cur = obj.on !== false;
      /* 首次以桥接当前 on 初始化 backing；重挂对象（如重置样式）沿用已有 backing */
      if (!_fxAccessorInstalledOnce){ _fxBacking = cur; _fxAccessorInstalledOnce = true; }
      Object.defineProperty(obj, 'on', { configurable: true, enumerable: true, get: fxOnGet, set: fxOnSet });
    }catch(e){}
  }
  var _fxAccessorInstalledOnce = false;

  function applyFsDomOnly(){
    armFxAccessor();
    var st = $('fxStage');
    if (st) setCls(st, 'fxs-lyrics-off', !_fxBacking);
  }
  function syncFsToolButtons(){
    var on = !!_fxBacking;
    try{
      var t1 = $('fltToggleOn');
      if (t1 && !isKtvWindowActive()){
        setText(t1, on ? '关闭歌词' : '开启歌词');
        setCls(t1, 'off-danger', on); setCls(t1, 'on', !on);
      }
      var t2 = $('fxsLyrBtn');
      if (t2 && !isKtvWindowActive()){
        setText(t2, on ? '歌词' : '歌词关');
        setCls(t2, 'on', on);
      }
    }catch(e){}
  }
  function applyFsScope(on, opts){
    opts = opts || {};
    on = !!on;
    S.fs = on; _fxBacking = on;
    lsSaveBool(KEYS.fs, on);
    armFxAccessor();
    INTERNAL_FX++;
    try{ if (bridge && bridge.fx) bridge.fx.on = on; }finally{ INTERNAL_FX--; }
    /* 同步原生序列化键供原生 loadLyrCfg 读取（不触发 ui_prefs） */
    try{
      if (bridge && bridge.fx) lsSetRaw('bm_fx_lyr_cfg', JSON.stringify(bridge.fx));
    }catch(e){}
    applyFsDomOnly();
    try{ if (origBridgeApplyStyle) origBridgeApplyStyle(false); }finally{}
    applyFsDomOnly();   /* applyStyle 内部以 c.on（即 _fsBacking）设置类，再确认一次幂等 */
    syncFsToolButtons();
    if (!opts.quiet) DBG.fsSet++;
    DBG.lastSrc = opts.src || 'api:fs';
    return S.fs;
  }

  /* ============================================================
     D) ktv 舞台：原生四状态不动点 + 淡出视觉类（绝不触碰首页与 fs 键）
     ============================================================ */
  function isKtvWindowActive(){
    try{
      var b = document.body;
      if (b && b.classList.contains('kw-big-kara')) return true;
      var w = $('mvWin');
      if (!w || w.classList.contains('hidden')) return false;
      var kb = $('btnMvKtv');
      if (w.classList.contains('uk-active') || w.classList.contains('kv14-on')) return true;
      if (kb && String(kb.textContent || '').trim() === 'MV') return true;
      if (bridge && bridge.isKtvHost && bridge.isKtvHost()) return true;
    }catch(e){}
    return false;
  }
  function isFsStageActive(){
    try{
      if (isKtvWindowActive()) return false;
      var fx = $('fxStage');
      if (fx && (fx.classList.contains('on') || fx.classList.contains('fxs-on'))) return true;
      var b = document.body;
      if (b && (b.classList.contains('screensaver-mode') || b.classList.contains('bm-wp-mode'))) return true;
    }catch(e){}
    return false;
  }
  function activeSharedStage(){
    if (isKtvWindowActive()) return 'ktv';
    if (isFsStageActive()) return 'fs';
    return 'home';
  }

  function controlledClick(el){
    if (!el || typeof el.dispatchEvent !== 'function') return false;
    INTERNAL_CLICK++;
    try{
      /* 必须用 dispatchEvent 合成 MouseEvent，而非 el.click()：按 HTML 规范 el.click() 有 click-in-progress 标志，
         当用户正点击 kv14Lyric/btnKtvLyric（原生 click 派发尚未返回）时同步再调它的 el.click() 会被浏览器静默忽略，
         导致只执行一半状态写入（W9-F player.html:62240 亦采用同一规避手法）。dispatchEvent 不受该标志抑制。 */
      el.dispatchEvent(new MouseEvent('click', { bubbles: true, cancelable: true, composed: true, view: window }));
    }catch(e){}finally{ INTERNAL_CLICK--; }
    return true;
  }

  var ktvFixedBusy = false;
  function ktvMatchesTarget(on){
    var kb = $('btnKtvLyric'), ukL = $('ukLyricBtn'), kt = $('ktvLayer');
    if (kb && kb.classList.contains('on') !== on) return false;
    if (kt && kt.classList.contains('off') !== (!on)) return false;
    if (ukL && ukL.classList.contains('on') !== on) return false;
    try{
      if (window.__bmW14K && window.__bmW14K.state){
        var pref = window.__bmW14K.state().lyricPref;
        if (pref === 'on' || pref === 'off'){ if ((pref === 'on') !== on) return false; }
      }
    }catch(e){}
    return true;
  }
  function syncKtvFixedPoint(on){
    if (ktvFixedBusy) return;
    ktvFixedBusy = true;
    try{
      /* 有界收敛循环：每轮先纯读校验不动点，不一致才按序对齐；最多 4 轮（正常 1~2 轮），稳态零点击零写入 */
      for (var pass = 0; pass < 4; pass++){
        if (ktvMatchesTarget(on)) break;
        var kb = $('btnKtvLyric'), ukL = $('ukLyricBtn'), kvBtn = $('kv14Lyric'), kt = $('ktvLayer');
        /* 1) 原生 ktvLyricOn（反映到 #btnKtvLyric.on 与 #ktvLayer.off） */
        if (kb && kb.classList.contains('on') !== on) controlledClick(kb);
        /* 2) 统一 K 歌控制台 U.lyricOn（500ms applyWinModeVisual 用它写 #ktvLayer display） */
        if (ukL && ukL.classList.contains('on') !== on) controlledClick(ukL);
        /* 3) W14-K 私有 S.lyricPref（200ms tick ensureLyricOn 依据它决定自动重开或早退） */
        var pref = null;
        try{ if (window.__bmW14K && window.__bmW14K.state) pref = window.__bmW14K.state().lyricPref; }catch(e){}
        if (kvBtn && (pref === 'on' || pref === 'off') && (pref === 'on') !== on){
          /* 令 kv14Lyric 处理器算出 curOn = !on，从而精确调用私有 setLyricPref(on)；其内部补点由下一轮有界校验重新对齐 */
          if (kt) kt.classList.toggle('off', on);
          controlledClick(kvBtn);
        }
      }
    }catch(e){
    } finally {
      ktvFixedBusy = false;
    }
  }

  function applyKtvDomVisual(){
    var on = !!S.ktv;
    var kt = $('ktvLayer'), kvBtn = $('kv14Lyric'), w22b = $('w22KtvLyrBtn');
    if (document.body) setCls(document.body, 'bm-w24-ktv-lyr-off', !on);
    if (kt){ setCls(kt, 'bm-w24-ktv-lyr-off', !on); setCls(kt, 'off', !on); }
    if (on){
      var mw = $('mvWin');
      if (mw) setCls(mw, 'fxs-lyrics-off', false);
    }
    if (kvBtn) setCls(kvBtn, 'on', on);
    var ukB = $('ukLyricBtn'); if (ukB) setCls(ukB, 'on', on);
    if (w22b){
      setText(w22b, on ? '歌词：开' : '歌词：关');
      setCls(w22b, 'on', on);
    }
    /* 同步 K 歌歌词面板按钮文案（仅当其属于 K 歌宿主时） */
    try{
      if (isKtvWindowActive()){
        var flt = $('fltToggleOn'); if (flt){ setText(flt, on ? '关闭歌词' : '开启歌词'); setCls(flt, 'off-danger', on); setCls(flt, 'on', !on); }
        var fxb = $('fxsLyrBtn'); if (fxb){ setText(fxb, on ? '歌词' : '歌词关'); setCls(fxb, 'on', on); }
      }
    }catch(e){}
  }

  function applyKtvScope(on, opts){
    opts = opts || {};
    on = !!on;
    var changed = (S.ktv !== on);
    S.ktv = on;
    lsSaveBool(KEYS.ktv, on);
    if (!opts.skipFixedPoint) syncKtvFixedPoint(on);
    applyKtvDomVisual();
    if (!opts.quiet && (changed || opts.forceCount)) DBG.ktvSet++;
    DBG.lastSrc = opts.src || 'api:ktv';
    return S.ktv;
  }

  /* ============================================================
     E) ktvPop 舞台：独立 LS 键 + 独立 BroadcastChannel 消息类型 + 弹窗注入
     ============================================================ */
  var popCh = null;
  function ensurePopChannel(){
    if (popCh || typeof BroadcastChannel === 'undefined') return popCh;
    try{
      popCh = new BroadcastChannel('bm_ktv_pop_ch_1');
      popCh.onmessage = function(ev){
        var m = ev && ev.data;
        if (!m || m.t !== 'w24lyric') return;
        try{
          if (m.stage !== 'ktvPop' && m.stage !== 'get') return;
          if (m.from === 'popup'){
            if (typeof m.on === 'boolean' && m.on !== S.ktvPop) setKtvPopScope(m.on, { src: 'popup', broadcast: false });
          } else if (m.stage === 'ktvPop' && typeof m.on === 'boolean'){
            /* 其它主窗页签同步（同窗口不接收自己消息） */
            if (m.on !== S.ktvPop){ S.ktvPop = m.on; lsSaveBool(KEYS.ktvPop, S.ktvPop); }
          }
        }catch(e){}
      };
    }catch(e){ popCh = null; }
    return popCh;
  }
  function broadcastPopState(){
    try{
      var ch = ensurePopChannel();
      if (ch) ch.postMessage({ t: 'w24lyric', stage: 'ktvPop', on: !!S.ktvPop, from: 'main' });
    }catch(e){}
  }
  function setKtvPopScope(on, opts){
    opts = opts || {};
    S.ktvPop = !!on;
    lsSaveBool(KEYS.ktvPop, S.ktvPop);
    if (opts.broadcast !== false) broadcastPopState();
    if (!opts.quiet) DBG.popSet++;
    DBG.lastSrc = opts.src || 'api:ktvPop';
    return S.ktvPop;
  }

  var POP_W24_CSS = '<style id="w24PopLyricCss">'
    + 'html body.bm-w24-pop-lyr-off #stage .l-line, html body.bm-w24-pop-lyr-off #stage .l-cur, html body.bm-w24-pop-lyr-off #lCurPhon{'
    + '  opacity:0 !important; visibility:hidden !important; pointer-events:none !important;'
    + '  transition:opacity .2s ease, visibility 0s linear .2s !important; }'
    + 'html body.bm-w24-pop-lyr-on #stage .l-line, html body.bm-w24-pop-lyr-on #stage .l-cur{ visibility:visible !important; }'
    + '</style>';
  var POP_W24_JS = '<scr' + 'ipt id="w24PopLyricJs">(function(){'
    + 'if (window.__bmLyricPopScope){ return; }'
    + 'var LS_KEY = "bm_w24_lyr_ktv_pop_on";'
    + 'function lsGet(){ try{ var v=localStorage.getItem(LS_KEY); if(v===null) return true; return v==="false"||v==="0"?false:true; }catch(e){ return true; } }'
    + 'function lsSet(v){ try{ localStorage.setItem(LS_KEY, v?"true":"false"); }catch(e){} }'
    + 'var on = lsGet(), ch = null;'
    + 'try{ ch = new BroadcastChannel("bm_ktv_pop_ch_1"); }catch(e){}'
    + 'function apply(v){'
    + '  on = !!v; lsSet(on);'
    + '  var b = document.body; if (!b) return;'
    + '  b.classList.remove("w22-lyr-off");'
    + '  b.classList.toggle("bm-w24-pop-lyr-off", !on);'
    + '  b.classList.toggle("bm-w24-pop-lyr-on", on);'
    + '  var btn = document.getElementById("w22PopLyricBtn");'
    + '  if (btn){ var t = on ? "歌词：开" : "歌词：关"; if (btn.textContent !== t) btn.textContent = t; btn.classList.toggle("w22-off", !on); }'
    + '}'
    + 'function setPop(v, tellMain){'
    + '  apply(v);'
    + '  if (tellMain && ch){ try{ ch.postMessage({ t:"w24lyric", stage:"ktvPop", on:!!v, from:"popup" }); }catch(e){} }'
    + '  return on;'
    + '}'
    + 'if (ch){ ch.onmessage = function(e){ var d = e && e.data; if (!d) return;'
    + '  if (d.t === "w24lyric" && d.stage === "ktvPop" && typeof d.on === "boolean"){ if (!!d.on !== on) apply(d.on); }'
    + '}; }'
    + 'window.addEventListener("click", function(e){'
    + '  var t = e.target && e.target.closest ? e.target.closest("#w22PopLyricBtn, [data-bm-lyric-toggle]") : null;'
    + '  if (!t) return;'
    + '  if (t.id !== "w22PopLyricBtn" && String(t.getAttribute("data-bm-lyric-toggle") || "ktvPop") !== "ktvPop") return;'
    + '  try{ e.preventDefault(); e.stopImmediatePropagation(); e.stopPropagation(); }catch(_){}'
    + '  setPop(!on, true);'
    + '}, true);'
    + 'document.addEventListener("DOMContentLoaded", function(){ apply(lsGet()); try{ if (ch) ch.postMessage({ t:"w24lyric", stage:"ktvPop", on:on, from:"popup" }); }catch(e){} });'
    + 'setTimeout(function(){'
    + '  apply(lsGet());'
    + '  var btn = document.getElementById("w22PopLyricBtn");'
    + '  if (btn && typeof MutationObserver !== "undefined" && !btn.__w24PopMo){'
    + '    btn.__w24PopMo = 1;'
    + '    new MutationObserver(function(){ var want = on ? "歌词：开" : "歌词：关"; if (btn.textContent !== want) btn.textContent = want; }).observe(btn, { childList:true, characterData:true, subtree:true });'
    + '  }'
    + '}, 0);'
    + 'apply(lsGet());'
    + 'window.__bmLyricPopScope = { version:"w24-1", get:function(){ return on; }, set:function(v){ return setPop(!!v, true); }, toggle:function(){ return setPop(!on, true); } };'
    + '})();<\/script>';

  function enhancePopupHtmlW24(html){
    try{
      html = String(html || '');
      if (html.indexOf('w24PopLyricJs') >= 0) return html;
      var pos = html.lastIndexOf('</body>');
      var inj = POP_W24_CSS + '\n' + POP_W24_JS + '\n';
      if (pos >= 0) return html.slice(0, pos) + inj + html.slice(pos);
      return html + inj;
    }catch(e){ return html; }
  }

  /* 包装 window.open（外层链），在 W22 注入之后再追加 W24 弹窗隔离脚本 */
  (function wrapWindowOpen(){
    try{
      if (typeof window.open !== 'function' || window.open.__w24Ls) return;
      var origOpen = window.open;
      var w = function(url, name, feats){
        var win = origOpen.apply(this, arguments);
        try{
          if (win && /bm_ktv_pop_win/.test(String(name || ''))){
            var doc = win.document;
            if (doc && !doc.__w24PopDocHooked){
              doc.__w24PopDocHooked = true;
              var prevWrite = doc.write;
              doc.write = function(s){
                var out = String(s == null ? '' : s);
                out = enhancePopupHtmlW24(out);
                return prevWrite.call(this, out);
              };
            }
          }
        }catch(e){}
        return win;
      };
      w.__w24Ls = true;
      window.open = w;
    }catch(e){}
  })();

  /* 同源新弹窗首次打开时主动推送一次（popup DOMContentLoaded 也会主动上报并拉取） */
  window.addEventListener('storage', function(e){
    try{
      if (e && e.key === KEYS.ktvPop && e.newValue != null){
        var v = lsBool(KEYS.ktvPop, true);
        if (v !== S.ktvPop) S.ktvPop = v;
      }
    }catch(err){}
  });

  /* ============================================================
     F) 首页舞台（home）：原生 lyricShown 恒 true + W9/board 工作区显隐
     ============================================================ */
  function boardGridMounted(){
    try{
      var B = window.__bmBoard;
      if (!B || !B.isEnabled || !B.isEnabled()) return false;
      if (typeof B.stateSnapshot !== 'function') return false;
      var sn = B.stateSnapshot();
      return !!(sn && sn.active);
    }catch(e){ return false; }
  }
  function boardHasLyric(){
    try{
      var sn = window.__bmBoard.stateSnapshot();
      if (!sn) return true;
      var ord = sn.order || [], n = (typeof sn.n === 'number' && sn.n > 0) ? sn.n : ord.length;
      return ord.slice(0, n).indexOf('lyric') >= 0;
    }catch(e){ return true; }
  }
  function w9NativeShowLyr(){
    try{
      if (nativeW9GetLayout){ var L = nativeW9GetLayout(); if (L && L.show) return L.show.lyr !== false; }
      if (nativeW9GetState){
        var st = nativeW9GetState(), c = document.querySelector('#stage > .now-card');
        var mk = (c && c.classList.contains('bm-w6-port')) ? 'port' : 'land';
        if (st && st[mk] && st[mk].show) return st[mk].show.lyr !== false;
      }
    }catch(e){}
    return true;
  }

  function applyHomeUi(){
    var on = !!S.home;
    setCls(document.body, 'bm-w24-home-lyr-off', !on);
    var lb = $('lyricBox');
    if (lb) setCls(lb, 'bm-w24-home-off', !on);
    var b = $('btnLyric');
    if (b){
      setCls(b, 'on', on);
      try{ if (b.getAttribute('aria-pressed') !== (on ? 'true' : 'false')) b.setAttribute('aria-pressed', on ? 'true' : 'false'); }catch(e){}
      var lbl = b.querySelector('.btn-label');
      if (!lbl){
        var spans = b.querySelectorAll('span');
        if (spans.length) lbl = spans[spans.length - 1];
      }
      if (lbl) setText(lbl, on ? '隐藏歌词' : '显示歌词');
      else if (!b.querySelector('svg')) setText(b, on ? '隐藏歌词' : '显示歌词');
    }
    var bb = $('btnBarLyric');
    if (bb){
      setCls(bb, 'on', on);
      setText(bb, on ? '歌词开' : '歌词关');
    }
    qa('[data-w14-act="lyricToggle"]').forEach(function(el){
      if (el.id === 'btnLyric') return;
      setText(el, on ? '隐藏歌词' : '显示歌词');
      setCls(el, 'on', on);
    });
    qa('[data-c9-show="lyr"]').forEach(function(el){ setCls(el, 'on', on); });
  }

  function cleanForbiddenHomeClasses(){
    var lb = $('lyricBox');
    var c = document.querySelector('#stage > .now-card');
    var changed = false;
    var hadHostHide = !!(lb && (lb.classList.contains('pm-lc-host') || lb.classList.contains('hidden')));
    if (lb){
      ['hidden', 'pm-lc-host', 'lyric-text-only-off', 'bm-qfill-on', 'bm-lc-bg-clear'].forEach(function(k){
        if (lb.classList.contains(k)){ lb.classList.remove(k); changed = true; }
      });
      var st = lb.style;
      /* 清掉脏状态期间 syncDom/pm-lc-host 写入的内联 display:flex !important；高度仅在宿主接管态残留时清理 */
      if (st){
        try{
          if (st.getPropertyValue('display') && st.getPropertyPriority('display') === 'important') st.removeProperty('display');
          if (hadHostHide && st.getPropertyValue('height')) st.removeProperty('height');
        }catch(e){}
      }
      var fp = $('bmCollapseFillPanel');
      if (fp && fp.style.display !== 'none' && !lb.classList.contains('bm-qfill-on')) fp.style.display = 'none';
      var bgp = lb.querySelector('#bmCleanBgPill');
      if (bgp && bgp.style.display !== 'none') bgp.style.display = 'none';
    }
    if (c && c.classList.contains('bm-lc-host-on')){ c.classList.remove('bm-lc-host-on'); changed = true; }
    /* 确保原生 lyricShown 闭包为 true（同步执行） */
    setNativeLyricTrueQuiet();
    if (changed) DBG.guardClean++;
    return changed;
  }

  function applyHomeScope(on, opts){
    opts = opts || {};
    on = !!on;
    S.home = on;
    lsSaveBool(KEYS.home, on);
    INTERNAL_HOME++;
    try{
      cleanForbiddenHomeClasses();
      /* 1) 工作区布局显隐：board 网格已挂载用 __bmBoard.setPanel；否则用原生 W9 setShow */
      var bmMounted = boardGridMounted();
      if (bmMounted && window.__bmBoard && typeof window.__bmBoard.setPanel === 'function'){
        var has = boardHasLyric();
        if (has !== on){ try{ window.__bmBoard.setPanel('lyric', on); }catch(e){} }
        var lb0 = $('lyricBox'); if (lb0) setCls(lb0, 'w22-off', !on);
      } else {
        var cur = w9NativeShowLyr();
        if (cur !== on && nativeW9SetShow && w9){
          try{ nativeW9SetShow.call(w9, { lyr: on }); }catch(e){}
        } else if (nativeW9SetShow && w9){
          /* 另一方向（land/port）可能仍是旧值；同步当前 mode 键值由 setShow 幂等处理 */
          if (cur !== on){ try{ nativeW9SetShow.call(w9, { lyr: on }); }catch(e){} }
        }
        var lb = $('lyricBox');
        if (lb) setCls(lb, 'c9-off', !on);
      }
      /* 若 W6 工作区因脏类退出且视口为桌面工作区，交还 W6 自检一次（有限节流，非轮询） */
      var c = document.querySelector('#stage > .now-card');
      if (c && !c.classList.contains('bm-w6-ws') && (window.innerWidth || 1280) > 820 && !c.classList.contains('pm-pure-mode') && !c.classList.contains('bm-clean-on')){
        var nowT = Date.now();
        if (!applyHomeScope._lastW6Sync || nowT - applyHomeScope._lastW6Sync > 600){
          applyHomeScope._lastW6Sync = nowT;
          try{ if (window.__bmW6Ws && window.__bmW6Ws._sync) window.__bmW6Ws._sync(); }catch(e){}
        }
      }
    }finally{
      INTERNAL_HOME--;
    }
    applyHomeUi();
    if (!opts.quiet) DBG.homeSet++;
    DBG.lastSrc = opts.src || 'api:home';
    return S.home;
  }

  /* 对齐函数：仅在状态不一致时写布局（稳态纯读零写入） */
  var lastAlignAt = 0;
  function ensureHomeLayoutAligned(){
    var nowT = Date.now();
    if (nowT - lastAlignAt < 100) return;
    lastAlignAt = nowT;
    try{
      /* W35：评论区列（单独一列/分一半）展开期间歌词卡让位是版式预期，不再被首页守护强行 setPanel('lyric', true) 拉回成三列 */
      if (document.body && document.body.classList.contains('cm-open')) return;
      if (boardGridMounted()){
        if (boardHasLyric() !== S.home && window.__bmBoard && window.__bmBoard.setPanel){
          window.__bmBoard.setPanel('lyric', S.home);
        }
      } else if (w9NativeShowLyr() !== S.home && nativeW9SetShow && w9){
        nativeW9SetShow.call(w9, { lyr: S.home });
      }
    }catch(e){}
  }

  function applyAllScopes(src, opts){
    opts = opts || {};
    applyHomeScope(S.home, { quiet: true, src: src });
    applyFsScope(S.fs, { quiet: true, src: src });
    applyKtvScope(S.ktv, { quiet: true, src: src, skipFixedPoint: !!opts.quietKtv });
    applyKtvDomVisual();
    return true;
  }

  /* ============================================================
     G) 统一对外 helper（供 K 歌重做代理与新 UI 直接调用）
     ============================================================ */
  var API = {
    version: VERSION,
    stages: STAGES.slice(),
    keys: {
      home: KEYS.home, fs: KEYS.fs, ktv: KEYS.ktv, ktvPop: KEYS.ktvPop
    },
    get: function(stage){
      var s = normStage(stage);
      if (!s) return null;
      return !!S[s];
    },
    set: function(stage, on, opts){
      var s = normStage(stage);
      if (!s) return false;
      opts = opts || {};
      on = !!on;
      if (s === 'home') return applyHomeScope(on, { src: opts.src || 'api' });
      if (s === 'fs') return applyFsScope(on, { src: opts.src || 'api' });
      if (s === 'ktv') return applyKtvScope(on, { src: opts.src || 'api' });
      if (s === 'ktvPop') return setKtvPopScope(on, { src: opts.src || 'api' });
      return false;
    },
    toggle: function(stage, opts){
      var s = normStage(stage);
      if (!s) return false;
      return API.set(s, !S[s], opts || {});
    },
    syncUi: function(){
      applyHomeUi(); applyKtvDomVisual(); syncFsToolButtons(); return true;
    },
    enhancePopupHtml: enhancePopupHtmlW24,
    debug: function(){
      return {
        version: VERSION,
        states: { home: S.home, fs: S.fs, ktv: S.ktv, ktvPop: S.ktvPop },
        keysSaved: {
          home: lsBool(KEYS.home, null), fs: lsBool(KEYS.fs, null), ktv: lsBool(KEYS.ktv, null), ktvPop: lsBool(KEYS.ktvPop, null)
        },
        nativeLyricShown: bridge ? bridge.lyricShownNow : null,
        fxBacking: _fxBacking,
        counts: {
          homeSet: DBG.homeSet, fsSet: DBG.fsSet, ktvSet: DBG.ktvSet, popSet: DBG.popSet,
          guardClean: DBG.guardClean, w22Neutralize: DBG.w22Neutralize, w22ReNeutralize: DBG.w22ReNeutralize,
          externalHomeAdopt: DBG.externalHomeAdopt, fxExternalSync: DBG.fxExternalSync, mpDockMounts: DBG.mpDockMounts
        },
        lastSrc: DBG.lastSrc
      };
    }
  };
  window.__bmLyricScope = API;

  /* 包装 __bmW22LyricUI.setLyrics，让外部旧调用也不再触发全舞台联动 */
  try{
    if (w22api && w22SetLyricsOrig){
      w22api.setLyrics = function(v, stage){
        var stg = normStage(stage) || activeSharedStage();
        return API.set(stg, !!v, { src: 'w22api:setLyrics' });
      };
      w22api.lyricsOn = function(){ return API.get(activeSharedStage()); };
    }
  }catch(e){}

  /* 包装 bridge.setLyricShownCore 与 window.__bmLyricSetShown：阻断一切原生隐藏回路 */
  (function wrapNativeSetters(){
    function router(v){
      if (INTERNAL_NATIVE > 0 || NEUTRALIZING){
        if (origCoreSetLyric) return origCoreSetLyric(v);
        return bridge ? bridge.lyricShownNow : true;
      }
      if (bridge && bridge.lyricShownNow === false) setNativeLyricTrueQuiet();
      var st = stackStr();
      if (st.indexOf('setLyrShownSession') >= 0 || st.indexOf('engageLyricOverride') >= 0 || st.indexOf('restoreLyricOverride') >= 0){
        /* 工作模式会话覆盖：只给首页歌词框加视觉遮罩类，不改布局/持久化标志 */
        setCls($('lyricBox'), 'bm-w24-mode-veil', !v);
        return bridge ? bridge.lyricShownNow : true;
      }
      setCls($('lyricBox'), 'bm-w24-mode-veil', false);
      /* 其它任何旧代码（巡检/自愈/自动重开/重打轴后强开）只确保原生 lyricShown=true，不改首页 show.lyr */
      setNativeLyricTrueQuiet();
      return bridge ? bridge.lyricShownNow : true;
    }
    try{ window.__bmLyricSetShown = router; }catch(e){}
    try{ if (bridge) bridge.setLyricShownCore = router; }catch(e){}
  })();

  /* LS.set 与 W15E 手动锁守卫 */
  installLSSetDedupe();
  (function guardW15Manual(){
    try{
      var w15 = window.__bmW15E;
      if (!w15 || typeof w15.setManual !== 'function' || w15.setManual.__w24Ls) return;
      var orig = w15.setManual;
      var w = function(part, patch){
        try{
          if (part === 'lyric' && !NEUTRALIZING){
            var st = stackStr();
            if (st.indexOf('setAllLyrics') >= 0 || st.indexOf('syncW15Manual') >= 0) return true;
          }
        }catch(e){}
        return orig.apply(this, arguments);
      };
      w.__w24Ls = true;
      w15.setManual = w;
    }catch(e){}
  })();

  /* W15E applyLyricHide / W21 setLyricEngine 直接改 B.fx.on 时已被 fxsLyrCfg.on 访问器同步；
     同时包装 bridge.applyStyle 以在 #fltReset 替换 fxsLyrCfg 对象后自动重装 on 访问器 */
  try{
    if (bridge && origBridgeApplyStyle && !bridge.applyStyle.__w24Ls){
      var w = function(){
        armFxAccessor();
        var r = origBridgeApplyStyle.apply(this, arguments);
        applyFsDomOnly();
        return r;
      };
      w.__w24Ls = true;
      bridge.applyStyle = w;
    }
  }catch(e){}

  /* ============================================================
     H) 事件拦截（window 捕获阶段：先于 document 捕获的 W22/W9/W18 监听器与目标监听器）
     ============================================================ */
  var KTV_TOGGLE_SEL = '#kv14Lyric, #btnKtvLyric, #ukLyricBtn, #w22KtvLyrBtn';
  var HOME_TOGGLE_SEL = '#btnLyric, #btnLyricHide, #btnBarLyric, [data-w14-act="lyricToggle"], [data-c9-show="lyr"]';
  var HOME_RESTORE_SEL = '#bmLyricRestorePill, #bcpExpandLyricBtn, #bmCleanBgPill, #lofRestoreLyric, .pm-lc-restore';

  function onScopeClickCapture(e){
    if (INTERNAL_CLICK > 0) return;
    var t = e && e.target;
    if (!t || !t.closest) return;
    try{
      var custom = t.closest('[data-bm-lyric-toggle]');
      if (custom){
        var stgC = normStage(custom.getAttribute('data-bm-lyric-toggle') || '') || normStage(custom.getAttribute('data-bm-lyric-stage') || '') || activeSharedStage();
        stopEv(e);
        API.toggle(stgC, { src: 'data-toggle:' + stgC });
        return;
      }
      var k = t.closest(KTV_TOGGLE_SEL);
      if (k){
        stopEv(e);
        if (NEUTRALIZING) return;
        /* 旧巡检（W14-K ensureLyricOn 200ms tick）与旧总开关（W22 setKtvVisual/setAllLyrics/setLyricPref）发出的程序化 .click()
           只吞掉不切换，绝不把它们当成用户开关去翻转舞台（否则会引发 200ms 自动点→翻转→再点循环）。 */
        if (!e.isTrusted){
          var stK = stackStr();
          if (stK.indexOf('ensureLyricOn') >= 0 || stK.indexOf('setKtvVisual') >= 0 || stK.indexOf('setAllLyrics') >= 0
              || stK.indexOf('adoptFromToggle') >= 0){
            return;
          }
        }
        API.toggle('ktv', { src: 'btn:' + (k.id || 'ktv') + (e.isTrusted ? ':trusted' : ':dom') });
        return;
      }
      var hr = t.closest(HOME_RESTORE_SEL);
      if (hr){
        stopEv(e);
        if (NEUTRALIZING) return;
        API.set('home', true, { src: 'restore:' + (hr.id || 'home') });
        return;
      }
      var h = t.closest(HOME_TOGGLE_SEL);
      if (h){
        stopEv(e);
        if (NEUTRALIZING) return;
        API.toggle('home', { src: 'btn:' + (h.id || h.getAttribute('data-c9-show') || 'home') });
        return;
      }
      var sh = t.closest('#fltToggleOn, #fxsLyrBtn');
      if (sh){
        stopEv(e);
        if (NEUTRALIZING) return;
        var stg;
        var pnl = sh.closest ? sh.closest('#fxsLyrTools') : null;
        if (pnl && (pnl.getAttribute('data-w22-inktv') === '1' || sh.closest('#mvWin'))) stg = 'ktv';
        else stg = activeSharedStage();
        API.toggle(stg, { src: 'shared:' + sh.id + '->' + stg });
        if (stg === 'fs') syncFsToolButtons();
        return;
      }
      /* 点击 #fltReset 后原生会重建 fxsLyrCfg 对象：下一拍重装访问器并恢复 fs 开关状态 */
      if (t.closest('#fltReset')){
        rawSetTimeout(function(){ armFxAccessor(); applyFsDomOnly(); }, 0);
      }
    }catch(err){}
  }
  window.addEventListener('click', onScopeClickCapture, true);

  window.addEventListener('dblclick', function(e){
    if (INTERNAL_CLICK > 0 || NEUTRALIZING) return;
    var t = e && e.target;
    if (!t || !t.closest) return;
    try{
      if (t.closest('#fxStageText')){
        var stg = document.body && document.body.classList.contains('kw-big-kara') ? 'ktv' : 'fs';
        stopEv(e);
        API.toggle(stg, { src: 'dbl:fxStageText' });
        return;
      }
      if (t.closest('#ktvLayer .ktv-cur, #ktvNext, #ktvPhon')){
        stopEv(e);
        API.toggle('ktv', { src: 'dbl:ktvLayer' });
      }
    }catch(err){}
  }, true);

  window.addEventListener('keydown', function(e){
    if (NEUTRALIZING || !e || (e.key !== 'y' && e.key !== 'Y')) return;
    if (e.ctrlKey || e.metaKey || e.altKey || e.repeat) return;
    var tg = e.target;
    if (tg && ((tg.tagName && /^(INPUT|TEXTAREA|SELECT)$/.test(tg.tagName)) || tg.isContentEditable)) return;
    stopEv(e);
    var stg = activeSharedStage();
    API.toggle(stg, { src: 'key:Y->' + stg });
  }, true);

  /* ============================================================
     I) MutationObserver 守卫（幂等、仅值变才写、微任务合并，绘制前收敛）
     ============================================================ */
  var moHome = null, moBody = null, moFx = null, moKtv = null, moBarLyr = null, moW22KtvBtn = null, moCard = null;
  var homeGuardPending = false, bodyGuardPending = false, fxGuardPending = false, ktvGuardPending = false, barGuardPending = false, w22BtnGuardPending = false;

  function scheduleHomeGuard(){
    if (homeGuardPending) return;
    homeGuardPending = true;
    microtask(function(){
      homeGuardPending = false;
      try{
        cleanForbiddenHomeClasses();
        var lb = $('lyricBox');
        var c = document.querySelector('#stage > .now-card');
        /* 卡片残留折叠类清理（原生折叠来源已断根，类存在即清一次，由 W2/W6 各自幂等跟随） */
        if (c && c.classList.contains('bm-w2-folded') && lb && !lb.classList.contains('hidden')){
          c.classList.remove('bm-w2-folded');
        }
        /* 外部布局面板（如 board 面板 / 其它入口直接改 show.lyr / board order）-> 同步 S.home 与标签，零布局写 */
        if (lb){
          var bmM = boardGridMounted();
          var externalOff = bmM ? lb.classList.contains('w22-off') : lb.classList.contains('c9-off');
          var expectedOff = !S.home;
          /* W35：评论区列/分半版式展开或还原期间，歌词卡让位是评论版式的临时占位，不是用户关掉了首页歌词；此时不采纳 externalOff，避免把 S.home 写成 false（既污染偏好，又会在关闭评论还原时被 ensureHomeLayoutAligned 反手 setPanel('lyric', false) 把歌词卡删掉、分半/三列版式塌成 [cover,queue]） */
          var __w35cmTmp = !!(window.__bm35CmRestoring || (document.body && (document.body.classList.contains('cm-open') || document.body.classList.contains('bm26-cm-docked-col'))));
          if (!__w35cmTmp && externalOff !== expectedOff){
            S.home = !externalOff;
            lsSaveBool(KEYS.home, S.home);
            INTERNAL_HOME++;
            try{ applyHomeUi(); }finally{ INTERNAL_HOME--; }
            DBG.externalHomeAdopt++;
          }
        }
        /* 若桌面工作区应有的 bm-w6-ws 被旧脚本摘掉且无模式类阻挡，节流交还 W6 自检 */
        if (c && !c.classList.contains('bm-w6-ws') && (window.innerWidth || 1280) > 820
            && !c.classList.contains('pm-pure-mode') && !c.classList.contains('pm-fold-stage')
            && !c.classList.contains('bm-clean-on') && !c.classList.contains('bm-lc-host-on') && !c.classList.contains('bm-w2-folded')){
          var nowT = Date.now();
          if (!scheduleHomeGuard._lastW6 || nowT - scheduleHomeGuard._lastW6 > 800){
            scheduleHomeGuard._lastW6 = nowT;
            try{ if (window.__bmW6Ws && window.__bmW6Ws._sync) window.__bmW6Ws._sync(); }catch(e){}
          }
        }
      }catch(e){}
    });
  }

  function bindHomeObserver(){
    if (typeof MutationObserver === 'undefined') return;
    var lb = $('lyricBox');
    if (lb && (!moHome || moHome.__target !== lb)){
      if (moHome) try{ moHome.disconnect(); }catch(e){}
      moHome = new MutationObserver(scheduleHomeGuard);
      moHome.__target = lb;
      moHome.observe(lb, { attributes: true, attributeFilter: ['class'] });
    }
    var c = document.querySelector('#stage > .now-card');
    if (c && (!moCard || moCard.__target !== c)){
      if (moCard) try{ moCard.disconnect(); }catch(e){}
      moCard = new MutationObserver(function(){
        scheduleHomeGuard();
        /* bm-w6-port 切换或工作区重挂后，对齐当前方向 show.lyr */
        ensureHomeLayoutAligned();
      });
      moCard.__target = c;
      moCard.observe(c, { attributes: true, attributeFilter: ['class', 'data-bm-board'] });
    }
  }

  function startObservers(){
    if (typeof MutationObserver === 'undefined') return;
    bindHomeObserver();

    if (document.body && !moBody){
      moBody = new MutationObserver(function(){
        if (bodyGuardPending) return;
        bodyGuardPending = true;
        microtask(function(){
          bodyGuardPending = false;
          try{
            if (document.body.classList.contains('w22-all-lyr-off')){
              document.body.classList.remove('w22-all-lyr-off');
              DBG.guardClean++;
            }
          }catch(e){}
        });
      });
      moBody.observe(document.body, { attributes: true, attributeFilter: ['class'] });
    }

    /* 注意：不安装 #fxStage class MutationObserver 强写 fxs-lyrics-off——
       W21/W22 也监听该类，双向 MO 强写会造成微任务死循环（饿死事件循环）。
       fs 显隐统一由 _fxBacking 驱动，在 applyFsScope 与 fxsLyrCfg.on 访问器中同步落类。 */

    var kt = $('ktvLayer');
    if (kt && !moKtv){
      moKtv = new MutationObserver(function(){
        if (ktvGuardPending) return;
        ktvGuardPending = true;
        microtask(function(){
          ktvGuardPending = false;
          try{
            var want = !S.ktv;
            if (kt.classList.contains('bm-w24-ktv-lyr-off') !== want) kt.classList.toggle('bm-w24-ktv-lyr-off', want);
            if (kt.classList.contains('off') !== want) kt.classList.toggle('off', want);
            if (document.body.classList.contains('bm-w24-ktv-lyr-off') !== want) document.body.classList.toggle('bm-w24-ktv-lyr-off', want);
          }catch(e){}
        });
      });
      moKtv.observe(kt, { attributes: true, attributeFilter: ['class'] });
    }

    var bb = $('btnBarLyric');
    if (bb && !moBarLyr){
      moBarLyr = new MutationObserver(function(){
        if (barGuardPending) return;
        barGuardPending = true;
        microtask(function(){
          barGuardPending = false;
          try{
            var want = S.home ? '歌词开' : '歌词关';
            if (bb.textContent !== want) bb.textContent = want;
            setCls(bb, 'on', S.home);
          }catch(e){}
        });
      });
      moBarLyr.observe(bb, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }

    var w22b = $('w22KtvLyrBtn');
    if (w22b && !moW22KtvBtn){
      moW22KtvBtn = new MutationObserver(function(){
        if (w22BtnGuardPending) return;
        w22BtnGuardPending = true;
        microtask(function(){
          w22BtnGuardPending = false;
          try{
            var wantT = S.ktv ? '歌词：开' : '歌词：关';
            if (w22b.textContent !== wantT) w22b.textContent = wantT;
            setCls(w22b, 'on', S.ktv);
          }catch(e){}
        });
      });
      moW22KtvBtn.observe(w22b, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ['class'] });
    }
  }

  /* ============================================================
     J) 多P两个二级菜单按钮迁移到底部播放栏独立次级行
     ============================================================ */
  var MP_IDS = ['btnEpisodePick', 'bmW1MpBtn'];
  function ensureMpDock(){
    try{
      var footer = document.querySelector('footer.playerbar');
      if (!footer || !document.body) return false;
      var dock = $('bmW24MpDock');
      if (!dock){
        dock = document.createElement('div');
        dock.id = 'bmW24MpDock';
        dock.setAttribute('role', 'group');
        dock.setAttribute('aria-label', '多P播放控制');
        dock.setAttribute('data-w24-mp-dock', '1');
      }
      var changed = false;
      if (dock.parentNode !== footer){ footer.appendChild(dock); changed = true; }
      for (var i = 0; i < MP_IDS.length; i++){
        var b = $(MP_IDS[i]);
        if (b && b.parentNode !== dock){
          /* 若曾被外部挪入 more-panel 或卡片，统一收回独立播放栏行；保留原节点与原事件 */
          dock.appendChild(b); changed = true;
        }
      }
      /* 确保不被 W16-P 当作 zone 子项收纳（仅首次或被动过后处理，稳态零写入） */
      MP_IDS.forEach(function(id){
        var el = $(id);
        if (el && !el.__w24MpDockClean){
          try{ el.removeAttribute('data-bm16-item'); el.removeAttribute('data-bm16-id'); }catch(e){}
          ['bm16-item', 'bm16-adopted', 'bm16-in-more'].forEach(function(c){ if (el.classList.contains(c)) el.classList.remove(c); });
          if (el.__bm16Item){ try{ el.__bm16Item = false; }catch(e){} }
          el.style.removeProperty('left'); el.style.removeProperty('top');
          el.__w24MpDockClean = true;
        }
      });
      if (changed){
        DBG.mpDockMounts++;
        /* 立即让 layoutMain 读取新的 footer 高度并收缩 #stage（原生 1.2s 巡检也会幂等保持） */
        try{ if (typeof window.__bmLayoutMain === 'function') window.__bmLayoutMain(); }catch(e){}
      }
      return dock.children.length >= 1;
    }catch(e){ return false; }
  }

  /* 若用户在底部播放栏内用「更多」等外部脚本操作时误碰，周期有限自检由下面的有限一次性定时器承担；
     另外用 footer 直属子节点观察保证 dock 一旦被搬动立即归位（值变才写、不会自触发循环） */
  (function watchFooterDock(){
    try{
      if (typeof MutationObserver === 'undefined') return;
      var ft = document.querySelector('footer.playerbar');
      if (!ft) return;
      var pending = false;
      new MutationObserver(function(){
        if (pending) return;
        pending = true;
        microtask(function(){
          pending = false;
          try{
            var dock = $('bmW24MpDock'), ft2 = document.querySelector('footer.playerbar');
            if (!ft2) return;
            var bad = !dock || dock.parentNode !== ft2 || ($('btnEpisodePick') && $('btnEpisodePick').parentNode !== dock) || ($('bmW1MpBtn') && $('bmW1MpBtn').parentNode !== dock);
            if (bad) ensureMpDock();
          }catch(e){}
        });
      }).observe(ft, { childList: true });
    }catch(e){}
  })();

  /* ============================================================
     K) 启动序列（同步主步骤 + 有限一次性收敛定时器）
     ============================================================ */
  (function computeInitialStates(){
    var hasHomeKey = lsRaw(KEYS.home) != null;
    var hasFsKey = lsRaw(KEYS.fs) != null;
    var hasKtvKey = lsRaw(KEYS.ktv) != null;
    var hasPopKey = lsRaw(KEYS.ktvPop) != null;

    var w22Off = lsBool('bm_w22_lyr_on', true) === false;
    var lsHid = lsBool('bm_lyric_hidden', false) === true;
    var ssHid = false;
    try{ ssHid = sessionStorage.getItem('bm_lyric_hid_sess') === '1'; }catch(e){}
    var crossDirty = w22Off || lsHid || ssHid;

    var ktvPrefOff = false, ktvOnLs = lsBool('bm_ktv_lyric_on', true) !== false;
    try{ var kv = JSON.parse(lsRaw('bm_kv14_kara_v1') || 'null'); if (kv && kv.lyricPref === 'off') ktvPrefOff = true; }catch(e){}

    if (hasHomeKey) S.home = lsBool(KEYS.home, true);
    else if (crossDirty) S.home = true;                     /* 脏串台：首页恢复原本可见布局 */
    else S.home = w9NativeShowLyr();                         /* 干净环境：尊重原生工作区显隐 */

    if (hasKtvKey) S.ktv = lsBool(KEYS.ktv, true);
    else if (ktvPrefOff || !ktvOnLs) S.ktv = false;         /* K 歌关闭状态留在 K 歌自身键 */
    else if (w22Off) S.ktv = false;
    else S.ktv = true;

    if (hasFsKey) S.fs = lsBool(KEYS.fs, true);
    else if (w22Off) S.fs = true;                           /* 全局脏关闭不传染 fs */
    else S.fs = (bridge && bridge.fx) ? (bridge.fx.on !== false) : true;

    S.ktvPop = hasPopKey ? lsBool(KEYS.ktvPop, true) : true;

    lsSaveBool(KEYS.home, S.home); lsSaveBool(KEYS.fs, S.fs); lsSaveBool(KEYS.ktv, S.ktv); lsSaveBool(KEYS.ktvPop, S.ktvPop);

    /* 在 board loadState 之前同步修好 bm_board_v1 里 lyric 面板成员关系（若有），避免 board 首轮挂载后又重排 */
    try{
      var bRaw = lsRaw('bm_board_v1');
      if (bRaw){
        var bj = JSON.parse(bRaw);
        if (bj && typeof bj === 'object'){
          var tplByN = { 1: 'single', 2: 'duo-h', 3: 'trio-col', 4: 'grid2x2' };
          var changedB = false;
          ['land', 'port'].forEach(function(k){
            var st = bj[k]; if (!st || typeof st !== 'object') return;
            var ord = Object.prototype.toString.call(st.order) === '[object Array]' ? st.order.slice() : ['cover', 'lyric', 'queue'];
            var idx = ord.indexOf('lyric');
            if (S.home && idx < 0){
              ord.splice(Math.min(1, ord.length), 0, 'lyric');
              if (ord.length > 4) ord = ord.slice(0, 4);
              changedB = true;
            } else if (!S.home && idx >= 0){
              ord.splice(idx, 1); changedB = true;
            }
            if (changedB){
              st.order = ord;
              st.n = ord.length || 1;
              if (!st.n || ord.length === 0){ st.order = ['cover']; st.n = 1; }
              if (tplByN[st.n] && st.tpl !== tplByN[st.n]) st.tpl = tplByN[st.n];
            }
          });
          if (changedB) lsSetRaw('bm_board_v1', JSON.stringify(bj));
        }
      }
    }catch(e){}
  })();

  /* 第 1 步：先装点击盾牌与定时器过滤（上面函数定义已挂），在事务内中性化 W22 LYR_ON 闭包 */
  neutralizeW22('boot-init');
  installLSSetDedupe();

  /* 第 2 步：消耗 W14 一次性 bootLyricOffPending（沙箱内令 setShow/setTab/_sync 空转，零布局副作用） */
  (function consumeW14BootPending(){
    try{
      var w14 = window.__bmW14;
      if (!w14 || typeof w14.normalizeLyricOff !== 'function') return;
      var stW9 = window.__bmW9Card || w9;
      var bakSetShow = stW9 && stW9.setShow, bakSetTab = stW9 && stW9.setTab, bakSync = stW9 && stW9._sync;
      var w6 = window.__bmW6Ws || null, bakW6 = w6 && w6._sync;
      var bakLyricSet = window.__bmLyricSetShown;
      try{
        if (stW9){ stW9.setShow = function(){}; stW9.setTab = function(){}; stW9._sync = function(){}; }
        if (w6){ w6._sync = function(){}; }
        window.__bmLyricSetShown = function(){ return true; };
        w14.normalizeLyricOff();
      }finally{
        if (stW9){ stW9.setShow = bakSetShow; stW9.setTab = bakSetTab; stW9._sync = bakSync; }
        if (w6){ w6._sync = bakW6; }
        window.__bmLyricSetShown = bakLyricSet;
      }
    }catch(e){}
  })();

  /* 第 3 步：初始全量幂等应用（在首帧绘制前） */
  applyAllScopes('boot', { quietKtv: false });
  armFxAccessor();

  /* 第 4 步：观察者 + 有限启动定时器 + 生命周期事件（无常驻轮询） */
  startObservers();
  ensureMpDock();

  function ensureAllAligned(src){
    try{
      bindHomeObserver();
      armFxAccessor();
      cleanForbiddenHomeClasses();
      ensureHomeLayoutAligned();
      applyFsDomOnly();
      applyKtvDomVisual();
      applyHomeUi();
      ensureMpDock();
    }catch(e){}
  }

  var BOOT_TIMES = [120, 450, 1000, 2000, 3400];
  for (var i = 0; i < BOOT_TIMES.length; i++){
    rawSetTimeout(function(){ ensureAllAligned('boot-t'); }, BOOT_TIMES[i]);
  }
  /* 广播一次 ktvPop 初始状态（延迟到弹窗频道就绪） */
  rawSetTimeout(function(){ try{ broadcastPopState(); }catch(e){} }, 300);

  document.addEventListener('DOMContentLoaded', function(){
    ensureAllAligned('domcontentloaded');
    startObservers();
  }, { once: true });
  window.addEventListener('load', function(){
    ensureAllAligned('load');
    startObservers();
  }, { once: true });

  /* 暴露测试/诊断只读入口 */
  window.__bmLyricScope._ensureMpDock = ensureMpDock;
  window.__bmLyricScope._neutralizeW22 = neutralizeW22;
})();
