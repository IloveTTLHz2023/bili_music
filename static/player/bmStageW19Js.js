
(function(){
  'use strict';
  if (window.__bmStageW19) return;
  var VERSION = 'w19s-1';
  var ERRORS = [];
  function logErr(e){ try{ ERRORS.push(String((e && e.stack) || e).slice(0, 300)); if (ERRORS.length > 30) ERRORS.shift(); }catch(_){} }
  function $(id){ return document.getElementById(id); }
  function qsa(sel, root){ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }
  function on(t, ev, fn, opt){ try{ t.addEventListener(ev, fn, opt || false); }catch(e){ logErr(e); } }
  var CH19 = 'bm_stage_w19_v1';
  var ch19 = null;
  try{ ch19 = new BroadcastChannel(CH19); }catch(e){ ch19 = null; }

  /* ======================= 1) 统一面板（单一入口 / 单一事实源） ======================= */
  function openUnifiedPanel(){
    try{ if (window.__bmFxCtlW18 && typeof window.__bmFxCtlW18.openFx === 'function') return !!window.__bmFxCtlW18.openFx(); }catch(e){ logErr(e); }
    try{ if (window.__bmW15E && typeof window.__bmW15E.openPanel === 'function'){ window.__bmW15E.openPanel('auto'); return true; } }catch(e2){ logErr(e2); }
    return false;
  }
  function markRedirect(el){
    if (!el) return;
    try{
      if (el.getAttribute('data-w18-open-fx') !== '1') el.setAttribute('data-w18-open-fx', '1');
      el.setAttribute('title', '打开统一特效·封面面板（首页/全屏/K歌/MV/独立窗口同一套）');
    }catch(e){}
  }
  function ensureMvEntry(){
    if ($('mv19FxBtn')) return;
    var actions = document.querySelector('#mvBar .mv-bar-actions');
    if (!actions) return;
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'mv-btn'; b.id = 'mv19FxBtn';
    b.setAttribute('data-w18-open-fx', '1');
    b.setAttribute('title', '统一特效·封面面板（与首页/全屏/K歌/独立窗口同一套）');
    b.textContent = '🎛 特效';
    var ref = $('btnMvMax') || $('btnMvFull') || actions.firstChild;
    try{ if (ref && ref.parentNode === actions) actions.insertBefore(b, ref); else actions.appendChild(b); }catch(e){ actions.appendChild(b); }
  }
  /* 统一面板入口放在 K歌设置抽屉头部（不往 #kv14Dock 塞新按钮：W16-P 底栏布局会因多一个子项把「独立」挤进更多菜单） */
  function ensureKtvSheetEntry(){
    if ($('kv19FxBtn')) return;
    var head = document.querySelector('#kv14Sheet .kv14-shead');
    if (!head) return;
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'kv14-tab bm-w19-sheet-fx'; b.id = 'kv19FxBtn';
    b.setAttribute('data-w18-open-fx', '1');
    b.setAttribute('title', '统一特效·封面面板（与首页/全屏/MV/独立窗口同一套）');
    b.textContent = '🎛 特效';
    var close = head.querySelector('#kv14SheetClose');
    try{ if (close && close.parentNode === head) head.insertBefore(b, close); else head.appendChild(b); }catch(e){ head.appendChild(b); }
  }
  function markKv18Entry(){
    var op = $('kv18OpenPanel');
    if (!op) return;
    markRedirect(op);
    try{
      var t = '🎛 打开统一特效·封面面板';
      if (op.textContent !== t) op.textContent = t;
    }catch(e){}
  }
  function ensureEntries(){
    try{
      ensureMvEntry();
      ensureKtvSheetEntry();
      markKv18Entry();
      // 旧 W15-E 入口统一重定向到 W18 统一面板（避免多套开关/多套面板并存）
      markRedirect($('bmW15eArtBtn'));
      markRedirect($('bmW15eUkBtn'));
      markRedirect($('bmW15eLookBtn'));
    }catch(e){ logErr(e); }
  }

  /* ======================= 2) K歌独立窗口整合（主窗口侧） ======================= */
  var popWin = null, popAttached = false, popWaitTries = 0;

  function collectCtl(){
    var body = $('bmW18FxBody');
    if (!body) return null;
    var btn = {}, val = {}, txt = {};
    qsa('[data-w18-f]', body).forEach(function(el){
      var f = el.getAttribute('data-w18-f');
      if (el.tagName === 'BUTTON'){ btn[f + '|' + (el.getAttribute('data-v') || '')] = el.classList.contains('on'); }
      else if (el.tagName === 'SELECT' || el.tagName === 'INPUT'){ val[f] = el.value; }
    });
    qsa('[data-w18-out]', body).forEach(function(el){ txt[el.getAttribute('data-w18-out')] = el.textContent; });
    var hdr = document.querySelector('#bmW18FxPanel [data-w18-out="hdrState"]');
    if (hdr) txt.hdrState = hdr.textContent;
    // 语义状态覆盖（W18 面板关闭时 DOM 高亮可能滞后；统一面板/独立窗口都以 effective 为准）
    try{
      var ctlApi = window.__bmFxCtlW18;
      if (ctlApi && ctlApi.state){
        var st = ctlApi.state(), eff = st.effective || {};
        var auto = ctlApi.isAuto ? !!ctlApi.isAuto() : !!st.auto;
        btn['auto|'] = auto;
        btn['coverShow|1'] = !!eff.coverShow; btn['coverShow|0'] = !eff.coverShow;
        ['plain', 'vinyl', 'cd', 'pulse'].forEach(function(m){ btn['coverStyle|' + m] = String(eff.coverStyle) === m; });
        btn['bgOn|1'] = !!eff.bgOn; btn['bgOn|0'] = !eff.bgOn;
        btn['lyricMode|auto'] = eff.lyricMode === 'auto'; btn['lyricMode|show'] = eff.lyricMode === 'show'; btn['lyricMode|hide'] = eff.lyricMode === 'hide';
        if (txt) txt.hdrState = auto ? '自动调整：开' : '自动调整：关（全部手动）';
      }
    }catch(e){}
    return { btn: btn, val: val, txt: txt };
  }
  function accKindFromDom(){
    var bt = $('btnKtvVocal');
    var s = bt ? String(bt.textContent || '') : '';
    if (s.indexOf('自选') >= 0) return 'bili_pick';
    if (s.indexOf('B站') >= 0) return 'bili';
    if (s.indexOf('消音') >= 0) return 'local';
    if (s.indexOf('原唱') >= 0) return 'orig';
    return '';
  }
  function coverModeFromDom(){
    try{
      var disc = document.querySelector('#ukCoverBox .uk-disc') || document.querySelector('#ukCoverBox > .cover-wrap');
      if (disc){
        var cl = String(disc.className || '');
        var m = cl.match(/\bm-(plain|vinyl|cd|pulse)\b/);
        if (m) return m[1];
      }
      var sel = $('fxStageCoverSel');
      var v = sel ? String(sel.value || '') : '';
      if (v === 'vinyl' || v === 'cd' || v === 'pulse') return v;
      return 'plain';
    }catch(e){ return 'plain'; }
  }
  function popSnapshot(){
    var uk = {}; try{ uk = (window.__bmUniKara && window.__bmUniKara.getPopState) ? window.__bmUniKara.getPopState() : {}; }catch(e){}
    var playing = false; try{ var a = $('audio'); playing = !!(a && !a.paused && !a.ended); }catch(e){}
    var auto = false; try{ auto = !!(window.__bmFxCtlW18 && window.__bmFxCtlW18.isAuto && window.__bmFxCtlW18.isAuto()); }catch(e){}
    var ctl = null; try{ ctl = collectCtl(); }catch(e){}
    return {
      t: 'snap', v: 1, ts: Date.now(),
      mode: coverModeFromDom(), playing: playing,
      uk: uk || {},
      busy: !!window.__instPendingKind,
      accKind: accKindFromDom(),
      accText: (function(){ var b = $('btnKtvVocal'); return b ? String(b.textContent || '').trim() : ''; })(),
      auto: auto, ctl: ctl
    };
  }
  function pushSnapshot(){
    if (!ch19) return false;
    try{
      if (!popWin || popWin.closed) return false;
      ch19.postMessage(popSnapshot());
      return true;
    }catch(e){ logErr(e); return false; }
  }
  /* 独立窗口的「B站伴奏/本机消音/原唱」统一走到主窗口真实控件（switchAccompKind 单一实现）；忙时排队不丢弃 */
  function requestAccomp(kind){
    kind = String(kind || 'bili');
    var mode = (kind === 'bili' || kind === 'bili_pick') ? 'bili' : (kind === 'local' ? 'local' : 'orig');
    var btn = document.querySelector('#accompPop [data-acpmode="' + mode + '"]');
    if (!btn) return false;
    var tries = 0;
    (function fire(){
      try{
        if (window.__instPendingKind){ if (tries++ < 120) setTimeout(fire, 300); return; }
        btn.click();
        setTimeout(pushSnapshot, 120);
        setTimeout(pushSnapshot, 700);
      }catch(e){ logErr(e); }
    })();
    return true;
  }
  /* 独立窗口面板镜像：把控件操作代理到主窗口 #bmW18FxBody 的真实控件（W18 单一路径） */
  function applyCtlFromPopup(msg){
    var body = $('bmW18FxBody');
    if (!body || !msg) return false;
    var f = String(msg.f || ''); if (!f) return false;
    var els = [];
    try{ els = qsa('[data-w18-f="' + f.replace(/"/g, '') + '"]', body); }catch(e){ return false; }
    if (!els.length) return false;
    if (msg.kind === 'click'){
      var el = null;
      if (msg.v !== undefined && msg.v !== null && msg.v !== ''){
        el = els.filter(function(e){ return String(e.getAttribute('data-v') || '') === String(msg.v); })[0] || null;
      }
      if (!el) el = els[0];
      try{ el.click(); }catch(e2){ logErr(e2); return false; }
      return true;
    }
    if (msg.kind === 'set'){
      var c = els.filter(function(e){ return e.tagName === 'SELECT' || e.tagName === 'INPUT'; })[0];
      if (!c) return false;
      try{
        c.value = String(msg.val);
        if (c.tagName === 'INPUT' && c.type === 'range'){
          c.dispatchEvent(new Event('input', { bubbles: true }));
          c.dispatchEvent(new Event('change', { bubbles: true }));
        } else {
          c.dispatchEvent(new Event('change', { bubbles: true }));
        }
      }catch(e3){ logErr(e3); return false; }
      return true;
    }
    return false;
  }
  function ensureCcBinding(){
    if (!ch19) return;
    try{ ch19.onmessage = function(e){ onPopupMsg(e && e.data); }; }catch(e){ logErr(e); }
  }
  function onPopupMsg(m){
    try{
      if (!m || !m.t) return;
      if (m.t === 'w19hello'){ pushSnapshot(); return; }
      if (m.t === 'w19ctl'){ applyCtlFromPopup(m); setTimeout(pushSnapshot, 30); setTimeout(pushSnapshot, 260); return; }
      if (m.t === 'w19cmd'){
        if (m.cmd === 'accomp'){ requestAccomp(m.val); return; }
        if (m.cmd === 'bili'){ requestAccomp('bili'); return; }
        if (m.cmd === 'openFx'){ openUnifiedPanel(); return; }
        return;
      }
      if (m.t === 'w19ping'){ pushSnapshot(); return; }
    }catch(e){ logErr(e); }
  }

  /* 独立窗口注入：等 document.write/close 完成后把 W19 pop runtime + 统一面板 CSS 注入独立窗口 */
  function injectPopup(w){
    try{
      if (!w || w.closed || w.__bmW19Pop) return false;
      var d = null; try{ d = w.document; }catch(e){ return false; }
      if (!d || !d.body) return false;
      if (!d.getElementById('popFxCanvas') || !d.getElementById('stage')) return false;
      if (w.__bmW19Pop) return false;
      // 复用主窗口 W18 面板 CSS（同一套面板外观）
      try{
        var cssSrc = document.getElementById('bmFxcontrolW18Css');
        if (cssSrc && !d.getElementById('bmFxcontrolW18Css')){
          var cl = cssSrc.cloneNode(true); cl.id = 'bmFxcontrolW18Css';
          (d.head || d.documentElement).appendChild(cl);
        }
        /* W41-FXCLEAN：连带克隆新版重排样式表（bmFxcleanW41Css），克隆面板以 bm-fx-v2 bm-fx-fs 复用同一套全屏精简布局 */
        var cssSrc2 = document.getElementById('bmFxcleanW41Css');
        if (cssSrc2 && !d.getElementById('bmFxcleanW41Css')){
          var cl2 = cssSrc2.cloneNode(true); cl2.id = 'bmFxcleanW41Css';
          (d.head || d.documentElement).appendChild(cl2);
        }
      }catch(e2){ logErr(e2); }
      var s = d.createElement('script');
      s.id = 'bmW19PopJs';
      s.textContent = '(' + popRuntime.toString() + ')(window, document);';
      (d.body || d.documentElement).appendChild(s);
      var ok = !!w.__bmW19Pop;
      if (ok) popAttached = true;
      return ok;
    }catch(e){ logErr(e); return false; }
  }
  function attachPopup(w){
    if (!w) return;
    popWin = w; popAttached = false; popWaitTries = 0;
    // 1) 在 openKtvPopWindow 调用 document.open()/write()/close() 时，close 之后立刻注入（同步，最早时机）
    try{
      var d0 = w.document;
      if (d0 && !d0.__w19CloseHooked){
        d0.__w19CloseHooked = true;
        var oc = d0.close;
        d0.close = function(){
          var r = null;
          try{ r = oc.apply(d0, arguments); }catch(e){ logErr(e); }
          try{ injectPopup(w); }catch(e2){ logErr(e2); }
          return r;
        };
      }
    }catch(e){}
    // 2) 兜底：短暂轮询（仅 3s，成功后立即停止；不是常驻定时器）
    var t = setInterval(function(){
      try{
        if (!w || w.closed){ clearInterval(t); return; }
        if (w.__bmW19Pop || injectPopup(w)){ clearInterval(t); return; }
        if (++popWaitTries > 40) clearInterval(t);
      }catch(e){ try{ clearInterval(t); }catch(_){} }
    }, 120);
    // 3) 状态事件触发同步（无新增长驻定时器）
    setTimeout(pushSnapshot, 150);
    setTimeout(pushSnapshot, 600);
  }
  function hookOpen(){
    if (window.__bmStageW19OpenHooked) return;
    window.__bmStageW19OpenHooked = true;
    try{
      var orig = window.open;
      if (typeof orig !== 'function') return;
      window.open = function(url, name){
        var w = orig.apply(window, arguments);
        try{
          if (w && (name === 'bm_ktv_pop_win' || String(url || '').indexOf('ktv_pop') >= 0)) attachPopup(w);
        }catch(e){ logErr(e); }
        return w;
      };
    }catch(e){ logErr(e); }
  }

  /* ======================= 3) 主窗口内监听：状态变化即推送独立窗口 ======================= */
  function bindMainEvents(){
    try{
      on(window, 'bm-fxctl-change', function(){ pushSnapshot(); });
      var a = $('audio');
      if (a){
        ['play', 'pause', 'ended', 'loadedmetadata', 'emptied'].forEach(function(ev){ on(a, ev, function(){ pushSnapshot(); }); });
      }
      on(document, 'change', function(e){
        var t = e.target;
        if (t && (t.id === 'fxStageCoverSel' || t.id === 'ukFxSel' || t.id === 'selCoverMode')) setTimeout(pushSnapshot, 120);
      });
      on(document, 'click', function(e){
        var t = e.target;
        if (t && t.closest && t.closest('[data-kv18-style], #kv18FollowBtn, #fxStageCoverSel, #accomPop [data-acpmode], #instMenu [data-im]')) setTimeout(pushSnapshot, 180);
      });
    }catch(e){ logErr(e); }
  }
  /* 主窗口里的 B 站伴奏按钮：忙时排队重试（旧逻辑会静默 return 导致“点了没反应”） */
  function bindBiliQueue(){
    if (window.__bmStageW19BiliHooked) return;
    window.__bmStageW19BiliHooked = true;
    on(window, 'click', function(e){
      try{
        var t = e.target; if (!t || !t.closest) return;
        var mb = t.closest('#accompPop [data-acpmode="bili"], #instMenu [data-im="bili"]');
        if (!mb) return;
        if (!window.__instPendingKind) return;
        var tries = 0;
        (function retry(){
          if (!window.__instPendingKind){ try{ mb.click(); }catch(_){} return; }
          if (tries++ < 120) setTimeout(retry, 300);
        })();
      }catch(err){ logErr(err); }
    }, true);
  }

  /* ======================= 4) 独立窗口 runtime（在弹窗文档里运行） ======================= */
  function popRuntime(win, doc){
    if (win.__bmW19Pop) return;
    var P = win.__bmW19Pop = { v: 'w19s-1', booted: false, errors: [], ch: null, last: null, accAsked: '', accAskedAt: 0, ringMirror: false, bgMirror: false, ctlSent: 0 };
    var op = win.opener;
    function $(id){ return doc.getElementById(id); }
    function qsa(sel, root){ return Array.prototype.slice.call((root || doc).querySelectorAll(sel)); }
    function logE(e){ try{ P.errors.push(String((e && e.stack) || e).slice(0, 220)); if (P.errors.length > 20) P.errors.shift(); }catch(_){} }
    try{ P.ch = new BroadcastChannel('bm_stage_w19_v1'); }catch(e){ P.ch = null; }
    function post(msg){ try{ if (P.ch) P.ch.postMessage(msg); }catch(e){} }
    function addCss(){
      if ($('bmStageW19PopCss')) return;
      var st = doc.createElement('style'); st.id = 'bmStageW19PopCss';
      st.textContent = ''
        + '#w19PopAccStatus{font-size:11.5px;color:#ffd3e1;margin-left:6px;white-space:nowrap;font-weight:700;max-width:240px;overflow:hidden;text-overflow:ellipsis;display:inline-block;vertical-align:middle}'
        + '#popCoverBox.cover-wrap{overflow:visible!important;border-radius:16px;transition:border-radius .3s ease,box-shadow .3s ease,background .3s ease}'
        + '#popCoverBox.cover-wrap > img#popCoverImg{position:absolute;inset:0;width:100%;height:100%;border-radius:inherit;transition:width .32s ease,height .32s ease,left .32s ease,top .32s ease,border-radius .32s ease,opacity .25s ease,box-shadow .32s ease;transform-origin:50% 50%}'
        + '#popCoverBox.m-plain{border-radius:16px;box-shadow:0 10px 30px rgba(0,0,0,.55),0 0 0 3px rgba(255,255,255,.09)}'
        + '#popCoverBox.m-plain > img#popCoverImg{width:100%;height:100%;border-radius:16px}'
        + '#popCoverBox.m-vinyl{border-radius:50%;background:repeating-radial-gradient(circle at 50% 50%,#111 0 2px,#1c1c1c 2px 4px);box-shadow:0 12px 34px rgba(0,0,0,.62),0 0 0 3px rgba(255,255,255,.08)}'
        + '#popCoverBox.m-vinyl > img#popCoverImg{left:20%;top:20%;width:60%;height:60%;border-radius:50%}'
        + '#popCoverBox.m-cd{border-radius:50%;background:conic-gradient(from 20deg,#7fd7ff,#c9a6ff,#ffb3d1,#ffe7a1,#8affd4,#7fd7ff);box-shadow:0 12px 34px rgba(0,0,0,.58),0 0 0 3px rgba(255,255,255,.12)}'
        + '#popCoverBox.m-cd > img#popCoverImg{left:0;top:0;width:100%;height:100%;border-radius:50%}'
        + '#popCoverBox.m-cd::before{content:"";position:absolute;inset:0;border-radius:50%;background:conic-gradient(from 0deg,rgba(255,255,255,0),rgba(255,255,255,.38),rgba(255,255,255,0) 38%,rgba(255,160,210,.34),rgba(255,255,255,0) 72%);mix-blend-mode:screen;pointer-events:none;z-index:2;animation:w19cdspin 9s linear infinite}'
        + '#popCoverBox.m-pulse{border-radius:50%;background:transparent;box-shadow:none}'
        + '#popCoverBox.m-pulse > img#popCoverImg{opacity:0}'
        + '#popCoverBox.m-pulse::after{content:"";position:absolute;left:-9%;top:-9%;width:118%;height:118%;border-radius:50%;border:2px solid rgba(251,114,153,.62);box-shadow:0 0 26px rgba(251,114,153,.58),inset 0 0 22px rgba(94,242,255,.28);pointer-events:none;animation:w19pulse 2.2s ease-in-out infinite}'
        + '@keyframes w19spin{to{transform:rotate(360deg)}}'
        + '@keyframes w19cdspin{to{transform:rotate(360deg)}}'
        + '@keyframes w19pulse{0%,100%{transform:scale(.92);opacity:.62}50%{transform:scale(1.06);opacity:1}}'
        + '#popCoverBox.spinning > img#popCoverImg{animation:w19spin 16s linear infinite}'
        + 'body.bm-mo-off #popCoverBox, body.bm-mo-off #popCoverBox *{animation:none!important;transition:none!important}';
      (doc.head || doc.documentElement).appendChild(st);
    }

    /* ---- 统一面板镜像（克隆主窗口 #bmW18FxBody 的同一套控件；操作代理回主窗口真实控件） ---- */
    function buildPanel(){
      if ($('bmW18FxPanel')) return true;
      var bodyMain = null; try{ bodyMain = op && op.document && op.document.getElementById('bmW18FxBody'); }catch(e){}
      if (!bodyMain) return false;
      var p = doc.createElement('div');
      p.id = 'bmW18FxPanel'; p.className = 'w18-ui w18-fx-panel bm-fx-v2 bm-fx-fs';
      p.setAttribute('role', 'dialog'); p.setAttribute('aria-label', '手动特效与封面控制（与主界面统一）'); p.setAttribute('aria-hidden', 'true');
      p.innerHTML = '<div class="w18-head"><strong>🎛 手动特效与封面</strong><span class="w18-sub" data-w18-out="hdrState">自动调整：开</span><button type="button" class="w18-x" data-w19-close="1" title="收起（Esc）" aria-label="关闭手动特效面板">×</button></div>'
        + '<div class="w18-body" id="bmW18FxBody">' + bodyMain.innerHTML + '</div>';
      (doc.body || doc.documentElement).appendChild(p);
      return true;
    }
    function openPopFx(){
      if (!($('bmW18FxPanel') || buildPanel())) return false;
      var p = $('bmW18FxPanel'); if (!p) return false;
      p.classList.add('open'); p.setAttribute('aria-hidden', 'false');
      post({ t: 'w19hello' });
      return true;
    }
    function closePopFx(){
      var p = $('bmW18FxPanel');
      if (p){ p.classList.remove('open'); p.setAttribute('aria-hidden', 'true'); }
    }
    function keyOf(el){ return String(el.getAttribute('data-w18-f') || ''); }
    function onPanelClick(e){
      var t = e.target; if (!t || !t.closest) return false;
      if (t.closest('[data-w19-close]')){ e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){} closePopFx(); return true; }
      var el = t.closest('#bmW18FxPanel [data-w18-f]');
      if (!el) return false;
      if (el.tagName === 'INPUT' || el.tagName === 'SELECT' || el.tagName === 'OPTION') return false; // 原生交互
      e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){}
      P.ctlSent++;
      post({ t: 'w19ctl', kind: 'click', f: keyOf(el), v: el.getAttribute('data-v') || '' });
      return true;
    }
    function onPanelEdit(e){
      var t = e.target; if (!t || !t.closest) return false;
      var el = t.closest('#bmW18FxPanel [data-w18-f]');
      if (!el) return false;
      if (el.tagName !== 'SELECT' && el.tagName !== 'INPUT') return false;
      P.ctlSent++;
      post({ t: 'w19ctl', kind: 'set', f: keyOf(el), val: el.value });
      // 本地即时显示滑条数值（主窗口回传后以主窗口状态为准）
      var out = $('bmW18FxPanel').querySelector('[data-w18-out="' + keyOf(el) + '"]');
      if (out){ try{ out.textContent = el.value + (out.textContent.indexOf('px') >= 0 ? 'px' : (out.textContent.indexOf('%') >= 0 ? '%' : '')); }catch(_){} }
      return true;
    }
    function applyCtl(ctl){
      if (!ctl) return;
      var p = $('bmW18FxPanel'); if (!p) return;
      var body = $('bmW18FxBody'); if (!body) return;
      // 按钮状态
      qsa('[data-w18-f]', body).forEach(function(el){
        var f = el.getAttribute('data-w18-f');
        if (el.tagName === 'BUTTON'){
          var k = f + '|' + (el.getAttribute('data-v') || '');
          if (ctl.btn && (k in ctl.btn)){
            var on = !!ctl.btn[k];
            if (el.classList.contains('on') !== on) el.classList.toggle('on', on);
            if (el.hasAttribute('aria-pressed')) el.setAttribute('aria-pressed', on ? 'true' : 'false');
            if (f === 'auto'){
              var bEl = el.querySelector('b'); if (bEl) bEl.textContent = on ? '开' : '关';
            }
          }
        } else if (el.tagName === 'SELECT' || el.tagName === 'INPUT'){
          if (ctl.val && (f in ctl.val)){
            if (doc.activeElement !== el && el.value !== String(ctl.val[f])) el.value = String(ctl.val[f]);
          }
        }
      });
      // 数值/标签
      if (ctl.txt){
        qsa('[data-w18-out]', body).forEach(function(el){
          var k = el.getAttribute('data-w18-out');
          if (k in ctl.txt && el.textContent !== ctl.txt[k]) el.textContent = ctl.txt[k];
        });
        var hs = p.querySelector('[data-w18-out="hdrState"]');
        if (hs && ctl.txt.hdrState && hs.textContent !== ctl.txt.hdrState) hs.textContent = ctl.txt.hdrState;
      }
    }
    function applyCover(mode, playing){
      var box = $('popCoverBox'); if (!box) return;
      if (!box.classList.contains('cover-wrap')) box.classList.add('cover-wrap', 'uk-disc');
      mode = mode || 'plain';
      ['plain', 'vinyl', 'cd', 'pulse'].forEach(function(m){ box.classList.toggle('m-' + m, m === mode); });
      box.classList.toggle('spinning', !!playing);
      P.mode = mode;
    }
    function accName(k){ return k === 'bili' ? 'B站伴奏' : (k === 'bili_pick' ? '自选B站伴奏' : (k === 'local' ? '本机消音' : (k === 'orig' ? '原唱' : '原唱'))); }
    function applyAcc(m){
      var kind = m.accKind || '';
      var btns = qsa('.acc[data-acc]');
      btns.forEach(function(b){
        var a = b.getAttribute('data-acc');
        var map = (kind === 'bili_pick') ? 'bili' : kind;
        var on = (a === map);
        if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      });
      var st = $('w19PopAccStatus'); if (!st) return;
      var txt;
      if (m.busy){
        txt = (P.accAsked === 'bili' || !P.accAsked) ? '正在搜索 B 站原版伴奏…' : '正在准备伴奏…';
      } else if (P.accAsked && Date.now() - P.accAskedAt < 7000){
        if (P.accAsked === 'bili'){
          txt = (kind === 'bili') ? '已切到 B 站原版伴奏 ✓' : ('未匹配到 B 站伴奏，已回退：' + accName(kind));
        } else {
          txt = '已切换：' + accName(kind);
        }
      } else {
        if (P.accAsked && Date.now() - P.accAskedAt >= 7000) P.accAsked = '';
        txt = '当前：' + accName(kind);
      }
      if (st.textContent !== txt) st.textContent = txt;
    }
    function applySnap(m){
      if (!m || m.t !== 'snap') return;
      P.last = m;
      try{ applyCover(m.mode, m.playing); }catch(e){ logE(e); }
      try{ applyCtl(m.ctl); }catch(e2){ logE(e2); }
      try{ applyAcc(m); }catch(e3){ logE(e3); }
      P.snaps = (P.snaps || 0) + 1;
    }

    /* ---- 渲染镜像：复用主窗口唯一渲染总线的主画布（不新增 rAF、不重复渲染） ---- */
    function busMaster(kind){
      var o = win.opener; if (!o) return undefined;
      var bus = o.__bmRenderBus;
      if (!bus) return undefined; // 无总线：沿用弹窗旧绘制
      try{
        var st = bus.getState ? bus.getState() : null;
        if (st){
          if (kind === 'ring' && !st.ringActive) return null;
          if (kind === 'bg' && !st.bgActive) return null;
        }
        var m = bus.getMaster ? bus.getMaster(kind) : null;
        if (m && m.tagName === 'CANVAS' && m.width > 2 && m.height > 2) return m;
        return null;
      }catch(e){ return null; }
    }
    function drawMaster(ctx, cv, kind){
      var m = busMaster(kind);
      if (m === undefined) return false; // 无法访问总线 → 旧逻辑继续绘制
      if (m){
        try{ ctx.drawImage(m, 0, 0, m.width, m.height, 0, 0, cv.width, cv.height); }catch(e){ logE(e); }
      }
      return true; // 已按统一状态处理（无主画布=统一状态为关，不画旧彩虹环/旧 GL）
    }
    function proxyCanvas(cv, kind){
      if (!cv || cv.__w19Proxy) return;
      cv.__w19Proxy = true;
      var realGet = cv.getContext.bind(cv);
      cv.getContext = function(type){
        if (String(type || '').indexOf('2d') < 0) return realGet(type);
        if (cv.__w19Ctx) return cv.__w19Ctx;
        var ctx = realGet('2d');
        var suppress = false;
        if (kind === 'ring'){
          var px = {
            clearRect: function(x, y, w, h){
              try{ ctx.clearRect(x, y, w, h); }catch(_){}
              var handled = false;
              try{ handled = drawMaster(ctx, cv, 'ring'); }catch(e){ logE(e); }
              suppress = !!handled;
              P.ringMirror = !!handled;
            },
            stroke: function(){ if (!suppress) return ctx.stroke.apply(ctx, arguments); },
            fill: function(){ if (!suppress) return ctx.fill.apply(ctx, arguments); },
            beginPath: function(){ if (!suppress) return ctx.beginPath.apply(ctx, arguments); },
            closePath: function(){ if (!suppress) return ctx.closePath.apply(ctx, arguments); },
            moveTo: function(){ if (!suppress) return ctx.moveTo.apply(ctx, arguments); },
            lineTo: function(){ if (!suppress) return ctx.lineTo.apply(ctx, arguments); },
            arc: function(){ if (!suppress) return ctx.arc.apply(ctx, arguments); }
          };
          cv.__w19Ctx = makeProxy(ctx, px);
          return cv.__w19Ctx;
        }
        // 背景/特效画布：拦截页面原本的 drawImage(主窗口 GL 画布) → 改画当前统一主画布（GL / 2D / W2 自定义同一主源）
        var px2 = {
          drawImage: function(){
            var handled = false;
            try{ handled = drawMaster(ctx, cv, 'bg'); }catch(e){ logE(e); }
            if (!handled){
              // 兜底：沿用页面原参数（主窗口 GL 画布）
              return ctx.drawImage.apply(ctx, arguments);
            }
            P.bgMirror = true;
          }
        };
        cv.__w19Ctx = makeProxy(ctx, px2);
        return cv.__w19Ctx;
      };
    }
    function makeProxy(ctx, over){
      try{
        return new Proxy(ctx, {
          get: function(t, k){
            if (Object.prototype.hasOwnProperty.call(over, k)) return over[k];
            var v = t[k];
            return (typeof v === 'function') ? v.bind(t) : v;
          },
          set: function(t, k, v){ try{ t[k] = v; }catch(e){} return true; }
        });
      }catch(e){
        // 极旧内核不支持 Proxy：直接把覆写方法挂到 ctx（仅本画布上下文实例）
        try{ Object.keys(over).forEach(function(k){ ctx[k] = over[k]; }); }catch(_){}
        return ctx;
      }
    }

    /* ---- 直达操作：B站伴奏/原唱/本机消音、旧「特效」按钮改为打开统一面板 ---- */
    function interceptClicks(){
      doc.addEventListener('click', function(e){
        var t = e.target; if (!t || !t.closest) return;
        var b = t.closest('.acc[data-acc]');
        if (b){
          e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){}
          var kind = String(b.getAttribute('data-acc') || 'bili');
          P.accAsked = (kind === 'bili') ? 'bili' : kind;
          P.accAskedAt = Date.now();
          var st = $('w19PopAccStatus'); if (st) st.textContent = (kind === 'bili') ? '正在搜索 B 站原版伴奏…' : '正在切换伴奏…';
          if (b.classList.contains('on') !== true) { /* 等主窗口确认后再高亮 */ }
          post({ t: 'w19cmd', cmd: 'accomp', val: kind });
          return;
        }
        if (t.closest('#btnUkFx')){ // 原「特效：自动」循环选择与统一面板重复 → 改为打开统一面板
          e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){}
          openPopFx();
          return;
        }
        if (onPanelClick(e)) return;
      }, true);
      doc.addEventListener('change', function(e){ try{ onPanelEdit(e); }catch(err){ logE(err); } }, true);
      doc.addEventListener('input', function(e){ var t = e.target; if (t && t.type === 'range') { try{ onPanelEdit(e); }catch(err){ logE(err); } } }, true);
      doc.addEventListener('pointerdown', function(e){
        try{
          var p = $('bmW18FxPanel'); if (!p || !p.classList.contains('open')) return;
          var t = e.target; if (!t || !t.closest) return;
          if (p.contains(t)) return;
          if (t.closest('#btnUkFx')) return;
          closePopFx();
        }catch(e2){}
      }, true);
      doc.addEventListener('keydown', function(e){
        try{
          if ((e.key === 'Escape' || e.key === 'Esc') && $('bmW18FxPanel') && $('bmW18FxPanel').classList.contains('open')){
            e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){}
            closePopFx();
          }
        }catch(e3){}
      }, true);
    }
    function boot(){
      if (P.booted) return;
      P.booted = true;
      try{
        addCss();
        // 把独立窗口里旧的重复控件改成统一入口（同一套面板/同一份状态）
        var bf = $('btnUkFx');
        if (bf){
          var LBL = '🎛 特效·封面';
          bf.textContent = LBL; bf.title = '打开统一特效·封面面板（与主界面/全屏/K歌/MV同一套设置）';
          // 旧推送会周期性把按钮文案改回「特效：xxx」；用 MutationObserver 固定为统一入口文案（幂等，值不同才写）
          try{
            var mo = new MutationObserver(function(){
              if (bf.textContent !== LBL) bf.textContent = LBL;
              if (bf.title !== '打开统一特效·封面面板（与主界面/全屏/K歌/MV同一套设置）') bf.title = '打开统一特效·封面面板（与主界面/全屏/K歌/MV同一套设置）';
            });
            mo.observe(bf, { childList: true, characterData: true, subtree: true });
          }catch(eMo){}
        }
        // 伴奏状态条
        var ctrls = doc.querySelector('.ctrls'); var ab = ctrls ? ctrls.querySelector('.acc[data-acc="bili"]') : null;
        if (ab && ab.parentNode && !$('w19PopAccStatus')){
          var sp = doc.createElement('span'); sp.id = 'w19PopAccStatus'; sp.textContent = '';
          ab.parentNode.insertBefore(sp, ab.nextSibling);
        }
        interceptClicks();
        proxyCanvas($('popRingCanvas'), 'ring');
        proxyCanvas($('popFxCanvas'), 'bg');
        try{ buildPanel(); }catch(e0){}
        if (P.ch) P.ch.onmessage = function(e){ applySnap(e && e.data); };
        post({ t: 'w19hello' });
        // 轻量对账：独立窗口存在期间 800ms 拉一次主窗口统一状态（弹窗关闭即销毁；非 rAF）
        P.timer = win.setInterval(function(){ post({ t: 'w19hello' }); }, 800);
        win.addEventListener('beforeunload', function(){ try{ clearInterval(P.timer); }catch(_){} });
        P.bootedOk = true;
      }catch(e){ logE(e); }
    }
    if (doc.readyState === 'loading') doc.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once: true });
    else setTimeout(boot, 0);
  }

  /* ======================= 5) 启动 ======================= */
  function bindFallbackOpen(){
    // 若 W18 fxcontrol 未就绪：保证 [data-w18-open-fx] 仍能打开统一面板（W18 存在时它在捕获阶段先处理并拦截）
    on(window, 'click', function(e){
      try{
        if (window.__bmFxCtlW18) return;
        var t = e.target; if (!t || !t.closest) return;
        if (!t.closest('[data-w18-open-fx]')) return;
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_){}
        if (window.__bmW15E && window.__bmW15E.openPanel) window.__bmW15E.openPanel('auto');
      }catch(err){ logErr(err); }
    }, true);
  }
  var bootTimer = null;
  function observeMv(){
    try{
      var win = $('mvWin');
      if (!win || !window.MutationObserver) return;
      var mo = new MutationObserver(function(){ try{ ensureEntries(); }catch(e){} });
      mo.observe(win, { childList: true, subtree: true });
    }catch(e){ logErr(e); }
  }
  function boot(){
    ensureEntries();
    ensureCcBinding();
    hookOpen();
    bindMainEvents();
    bindBiliQueue();
    bindFallbackOpen();
    observeMv();
    // 页面其它片段 / 延迟创建的入口：只在关键节点出现后补一次（短轮询，最多 ~6s，成功后停止；非长驻）
    var tries = 0;
    bootTimer = setInterval(function(){
      try{
        ensureEntries();
        if (($('kv14Dock') && $('kv19FxBtn') && $('kv18OpenPanel') && $('bmW18FxTopBtn')) || ++tries > 60){ clearInterval(bootTimer); bootTimer = null; }
      }catch(e){ try{ clearInterval(bootTimer); }catch(_){} bootTimer = null; }
    }, 100);
  }
  on(window, 'bm-fxctl-change', function(){ try{ ensureEntries(); }catch(e){} });
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once: true });
  else setTimeout(boot, 0);

  window.__bmStageW19 = {
    version: VERSION,
    openFx: openUnifiedPanel,
    ensureEntries: ensureEntries,
    requestAccomp: requestAccomp,
    snapshot: popSnapshot,
    pushSnapshot: pushSnapshot,
    state: function(){
      function disp(id){ try{ var e = $(id); return e ? getComputedStyle(e).display : null; }catch(e){ return null; } }
      var pop = null;
      try{
        if (popWin && !popWin.closed){
          var pw = popWin.__bmW19Pop || null;
          pop = { open: true, attached: !!(popAttached || pw), booted: !!(pw && pw.bootedOk), snaps: pw ? (pw.snaps || 0) : 0, mode: pw ? pw.mode : '', ringMirror: !!(pw && pw.ringMirror), bgMirror: !!(pw && pw.bgMirror), ctlSent: pw ? pw.ctlSent : 0, errors: pw ? (pw.errors || []).slice(0, 10) : [], panelOpen: !!(pw && popWin.document.getElementById('bmW18FxPanel') && popWin.document.getElementById('bmW18FxPanel').classList.contains('open')), panel: !!pw, accStatus: pw ? ((popWin.document.getElementById('w19PopAccStatus') || {}).textContent || '') : '' };
        } else pop = { open: false, attached: false };
      }catch(e){ pop = { open: true, attached: false, err: String(e).slice(0, 80) }; }
      return {
        version: VERSION,
        frag: { css: document.querySelectorAll('#bmStageW19Css').length, js: document.querySelectorAll('#bmStageW19Js').length },
        entries: {
          homeTop: !!$('bmW18FxTopBtn'), fsBar: !!$('bmW18FxBarBtn'),
          ktvDock: !!$('kv19FxBtn'), ktvSheet: !!$('kv18OpenPanel'), mv: !!$('mv19FxBtn'),
          oldArt: !!$('bmW15eArtBtn'), oldUk: !!$('bmW15eUkBtn'), oldLook: !!$('bmW15eLookBtn'),
          popOutTitle: !!$('btnKtvPopOut'), kv14Pop: !!$('kv14Pop')
        },
        display: {
          popOutTitleInKtv: (document.querySelector('#mvWin.uk-active') && $('btnKtvPopOut')) ? disp('btnKtvPopOut') : null,
          kv14PopInKtv: (document.querySelector('#mvWin.uk-active') && $('kv14Pop')) ? disp('kv14Pop') : null,
          ukFxSelInSheet: (document.querySelector('#mvWin.uk-active') && $('ukFxSel')) ? disp('ukFxSel') : null,
          oldArt: disp('bmW15eArtBtn'), oldUk: disp('bmW15eUkBtn'),
          mv19InMv: ($('mvWin') && !$('mvWin').classList.contains('uk-active')) ? disp('mv19FxBtn') : null
        },
        redirects: {
          kv18: !!($('kv18OpenPanel') && $('kv18OpenPanel').getAttribute('data-w18-open-fx') === '1'),
          oldArt: !!($('bmW15eArtBtn') && $('bmW15eArtBtn').getAttribute('data-w18-open-fx') === '1'),
          oldUk: !!($('bmW15eUkBtn') && $('bmW15eUkBtn').getAttribute('data-w18-open-fx') === '1')
        },
        mainTimers: bootTimer ? 1 : 0,
        popup: pop,
        errors: ERRORS.slice()
      };
    }
  };
})();
