
/* stageSceneJs: two-interface scene derivation (home fixed; stage shared: ktv/stage/screensaver/desktop/bigscreen_mv).
 * Pure derived attributes + minimal-profile UI hiding; does not change lyrics/audio/either parameter store. */
(function () {
  if (window.__bmStageScene && window.__bmStageScene.__inited) return;
  var doc = document;
  var html = doc.documentElement;
  var body = doc.body || doc.documentElement;
  var last = { view: '', scene: '', ui: '', sig: '' };
  var listeners = [];
  function $(id) { return doc.getElementById(id); }
  function hasCls(el, c) { return !!(el && el.classList && el.classList.contains(c)); }
  function hasFn(name) { try { return typeof window[name] === 'function'; } catch (e) { return false; } }
  function callFn(name, args) { try { if (hasFn(name)) return window[name].apply(window, args || []); } catch (e) {} return undefined; }
  function isVisible(el) {
    if (!el || hasCls(el, 'hidden')) return false;
    try { if (el.getClientRects && el.getClientRects().length) return true; } catch (e) {}
    try { return !!(el.offsetWidth || el.offsetHeight || el.offsetParent); } catch (e) { return false; }
  }
  function derive() {
    // wall paper child process: fixed desktop scene, no interaction
    if (window.__WP_MODE__ || hasCls(body, 'bm-wp-mode')) return { scene: 'desktop', ui: 'minimal' };
    if (hasCls(body, 'screensaver-mode')) return { scene: 'screensaver', ui: 'minimal' };
    try {
      if (window.__screensaverState && window.__screensaverState().active) return { scene: 'screensaver', ui: 'minimal' };
    } catch (e) {}
    var fx = $('fxStage');
    var fxOn = hasCls(fx, 'on');
    if (fxOn) {
      // optional big-screen MV flag; otherwise a full-screen stage
      if (hasCls(body, 'kw-big-wall')) return { scene: 'bigscreen_mv', ui: 'minimal' };
      return { scene: 'stage', ui: 'full' };
    }
    if (hasCls(body, 'bm24-ktv-on')) return { scene: 'ktv', ui: 'full' };
    var mw = $('mvWin');
    if (mw && isVisible(mw) && !hasCls(mw, 'bm24-on') &&
        (hasCls(mw, 'max') || doc.fullscreenElement === mw)) return { scene: 'bigscreen_mv', ui: 'minimal' };
    return { scene: 'home', ui: 'full' };
  }
  function closeMinimalUi() {
    // best-effort close transient panels; CSS is the hard hiding layer
    try {
      var d = $('fxsDrawer'); if (d) d.classList.remove('open');
      var b = $('fxBlurPop'); if (b) b.classList.remove('open');
    } catch (e) {}
    callFn('closeSharedLyrTools', [true]);
    callFn('toggleBlurPop', [false]);
  }
  function emit(info, old) {
    try {
      var ev = new CustomEvent('bm-stage-scene-change', { detail: { view: info.view, scene: info.scene, ui: info.ui, prev: old } });
      window.dispatchEvent(ev);
      try { doc.dispatchEvent(new CustomEvent('bm-stage-scene-change', { detail: ev.detail })); } catch (e2) {}
    } catch (e) {}
    for (var i = 0; i < listeners.length; i++) { try { listeners[i](info, old); } catch (e3) {} }
  }
  function refresh(force) {
    var d = derive();
    var st = { view: d.scene === 'home' ? 'home' : 'stage', scene: d.scene, ui: d.ui };
    var sig = st.view + '|' + st.scene + '|' + st.ui;
    if (!force && sig === last.sig) return st;
    var old = { view: last.view, scene: last.scene, ui: last.ui };
    last = st;
    try {
      html.dataset.bmView = st.view;
      html.dataset.bmScene = st.scene;
      html.dataset.bmStageUi = st.ui;
      if (body && body.dataset) {
        body.dataset.bmStageUi = st.ui;
        body.dataset.bmScene = st.scene;
      }
    } catch (e) {}
    if (st.ui === 'minimal') closeMinimalUi();
    emit(st, old);
    return st;
  }
  function safeEnter(scene) {
    scene = String(scene || '');
    if (window.__WP_MODE__ || hasCls(body, 'bm-wp-mode')) return false;
    if (scene === 'screensaver') { callFn('startRestScreensaver', [true]); }
    else if (scene === 'desktop') { callFn('toggleLiveWallpaper', []); }
    else if (scene === 'bigscreen_mv') { callFn('openFxStage', []); }
    else if (scene === 'stage') { callFn('openFxStage', []); }
    refresh(true);
    return true;
  }
  function safeExit() {
    var cur = derive().scene;
    if (window.__WP_MODE__ || hasCls(body, 'bm-wp-mode')) return false;
    if (cur === 'screensaver') { callFn('stopRestScreensaver', []); }
    else if (cur === 'desktop') { callFn('toggleLiveWallpaper', []); }
    else if (cur === 'bigscreen_mv' || cur === 'stage') { callFn('closeFxStage', []); }
    refresh(true);
    return true;
  }
  function on(fn) {
    if (typeof fn !== 'function') return function () {};
    listeners.push(fn);
    return function () { try { var i = listeners.indexOf(fn); if (i >= 0) listeners.splice(i, 1); } catch (e) {} };
  }
  window.__bmStageScene = {
    __inited: true,
    get: function () { return { view: last.view, scene: last.scene, ui: last.ui }; },
    refresh: refresh,
    enter: safeEnter,
    exit: safeExit,
    on: on
  };
  // initial derive + lightweight observers (no rAF)
  refresh(true);
  if (window.__WP_MODE__) return;
  try {
    var mo = new MutationObserver(function () { refresh(false); });
    if (body) mo.observe(body, { attributes: true, attributeFilter: ['class'] });
    ['fxStage', 'mvWin'].forEach(function (id) { var e = $(id); if (e) try { mo.observe(e, { attributes: true, attributeFilter: ['class', 'style'] }); } catch (x) {} });
    doc.addEventListener('fullscreenchange', function () { refresh(true); });
    window.addEventListener('bm-stage-enter', function (ev) { try { if (ev && ev.detail && ev.detail.scene) safeEnter(ev.detail.scene); } catch (e) {} });
    setInterval(function () { refresh(false); }, 250);
  } catch (e) {}
})();
