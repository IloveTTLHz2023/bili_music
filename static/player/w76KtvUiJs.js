
(function(){
  if (window.__w76KtvUi && window.__w76KtvUi.__inited) return;
  var STATE = { mode: 'ktv', lastTick: 0 };
  function $(id){ return document.getElementById(id); }
  function ensureFade(){
    var el = $('w76ArtFade'); if (el) return el;
    el = document.createElement('div'); el.id = 'w76ArtFade'; document.body.appendChild(el); return el;
  }
  function artFade(){
    try{
      if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
      var el = ensureFade();
      el.style.transition = 'none'; el.style.opacity = '0.34';
      requestAnimationFrame(function(){
        requestAnimationFrame(function(){ el.style.transition = 'opacity .62s ease'; el.style.opacity = '0'; });
      });
    }catch(e){}
  }
  function ensureBar(){
    var win = $('mvWin'); if (!win) return null;
    var bar = $('w76KtvModeBar');
    if (!bar){
      bar = document.createElement('div'); bar.id = 'w76KtvModeBar';
      bar.innerHTML =
        '<span class="w76-t">K歌画面</span>' +
        '<button type="button" class="w76-kb on" id="w76ModeKtv" data-w76-mode="ktv" title="K歌模式：保留工具栏、字幕时间与伴奏控制">K歌模式</button>' +
        '<button type="button" class="w76-kb" id="w76ModeSs" data-w76-mode="ss" title="屏保模式：隐藏工具栏，只保留画面与歌词">屏保模式</button>' +
        '<span class="w76-sep"></span>' +
        '<button type="button" class="w76-kb acc" id="w76Accomp" title="打开伴奏 / 去人声背景（复用现有伴奏面板）">去人声伴奏</button>' +
        '<span class="w76-sep"></span>' +
        '<button type="button" class="w76-kb" id="w76SubMinus" title="字幕时间提前 0.1 秒">字幕 -0.1</button>' +
        '<button type="button" class="w76-kb" id="w76SubPlus" title="字幕时间延后 0.1 秒">字幕 +0.1</button>';
      win.insertBefore(bar, win.firstChild);
      bar.addEventListener('click', function(ev){
        var b = ev.target && ev.target.closest ? ev.target.closest('button') : null; if (!b) return;
        var id = b.id;
        if (id === 'w76ModeKtv') { setMode('ktv'); ev.preventDefault(); ev.stopPropagation(); return; }
        if (id === 'w76ModeSs') { setMode('ss'); ev.preventDefault(); ev.stopPropagation(); return; }
        if (id === 'w76Accomp'){
          ev.preventDefault(); ev.stopPropagation();
          try{
            var vb = $('btnKtvVocal');
            if (vb) { vb.click(); } else if (typeof window.openMainSheet === 'function') { window.openMainSheet('accomp'); }
          }catch(e){}
          return;
        }
        if (id === 'w76SubMinus' || id === 'w76SubPlus'){
          ev.preventDefault(); ev.stopPropagation(); nudgeSub(id === 'w76SubMinus' ? -0.1 : 0.1); return;
        }
      }, true);
    }
    return bar;
  }
  function setMode(m){
    var win = $('mvWin'); if (!win) return;
    STATE.mode = (m === 'ss' ? 'ss' : 'ktv');
    win.classList.toggle('w76-ss-mode', STATE.mode === 'ss');
    var bK = $('w76ModeKtv'), bS = $('w76ModeSs');
    if (bK) bK.classList.toggle('on', STATE.mode === 'ktv');
    if (bS) bS.classList.toggle('on', STATE.mode === 'ss');
    artFade();
  }
  function nudgeSub(delta){
    try{
      var rng = $('rngKtvOffset'); if (!rng) return;
      var v = Number(rng.value || 0) + Number(delta || 0);
      v = Math.max(Number(rng.min || -10), Math.min(Number(rng.max || 10), Math.round(v * 100) / 100));
      rng.value = String(v);
      rng.dispatchEvent(new Event('input', { bubbles: true }));
      rng.dispatchEvent(new Event('change', { bubbles: true }));
    }catch(e){}
  }
  function hideExtraEntries(){
    try{ document.body.classList.add('w76-hide-extra');
         document.body.style.setProperty('transition', '--bm-accent 1.8s linear, --bm-accent-2 1.8s linear, --bm-accent-inv 1.8s linear, --bm-accent-3 1.8s linear, --pink 1.8s linear, --pink-soft 1.8s linear, --pink-deep 1.8s linear, --blue 1.8s linear, --blue-soft 1.8s linear, --green 1.8s linear, --green-soft 1.8s linear, --bg 1.8s linear, --bg-a 1.8s linear, --bg-b 1.8s linear, --bar-a 1.8s linear, --bar-b 1.8s linear, --bar-c 1.8s linear, --side-bg 1.8s linear, --card-a 1.8s linear, --card-b 1.8s linear, --fxpk 1.8s linear, --fxbl 1.8s linear, --hue1 1.8s linear, --hue2 1.8s linear, --fx-fill-c 1.8s linear', 'important'); }catch(e0){}
    try{ var mv = $('btnMv'); if (mv) mv.style.setProperty('display','none','important');
         var bf = $('btnBigFxStage'); if (bf) bf.style.setProperty('display','none','important');
         var mk = $('btnMvKtv'); if (mk) mk.style.setProperty('display','none','important');
         var po = $('btnKtvPopOut'); if (po) po.style.setProperty('display','none','important');
         var mf = $('btnMvFull'); if (mf) mf.style.setProperty('display','none','important'); }catch(e){}
  }
  function ensure(){
    var win = $('mvWin'); if (!win) return;
    hideExtraEntries();
    ensureBar();
    if (win.classList.contains('w76-ss-mode')) setMode('ss'); else setMode(STATE.mode);
  }
  function hook(){
    try{
      document.addEventListener('bm-stage-scene-change', function(){ artFade(); }, true);
      var win = $('mvWin');
      if (win && window.MutationObserver){
        new MutationObserver(function(){ artFade(); }).observe(win, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){}
  }
  try{ ensure(); }catch(e){}
  try{ hook(); }catch(e){}
  try{ setInterval(ensure, 900); }catch(e){}
  window.__w76KtvUi = {
    __inited: true,
    get mode(){ return STATE.mode; },
    setMode: setMode,
    nudgeSub: nudgeSub,
    openAccomp: function(){ var b = $('w76Accomp'); if (b) b.click(); },
    open: function(){ var b = $('btnKtv'); if (b) b.click(); }
  };
})();

