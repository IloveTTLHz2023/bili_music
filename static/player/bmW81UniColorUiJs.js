
(function(){
  if (window.__w81UniColorUi) return;
  window.__w81UniColorUi = { ver: 'w47' };
  function $(id){ return document.getElementById(id); }
  function normHex(h){ return /^#[0-9a-fA-F]{6}$/.test(String(h || '')) ? String(h).toLowerCase() : ''; }
  function hx(c){ return '#' + c.map(function(v){ v = Math.max(0, Math.min(255, Math.round(v))); return ('0' + v.toString(16)).slice(-2); }).join(''); }
  function currentMode(){
    var b = document.body;
    if (window.__bmUniColor && window.__bmUniColor.isCustomOn()) return 'custom';
    if (b && b.getAttribute('data-theme') === 'mood') return 'mood';
    var sel = $('selAutoHue');
    if (sel && String(sel.value) !== '0') return 'auto';
    return 'theme';
  }
  function syncUi(){
    var box = $('w81ColorSec'); if (!box) return;
    var mode = currentMode();
    var chips = box.querySelectorAll('[data-w81-color-mode]');
    for (var i = 0; i < chips.length; i++){
      var on = chips[i].getAttribute('data-w81-color-mode') === mode;
      if (chips[i].classList.contains('on') !== on) chips[i].classList.toggle('on', on);
    }
    var st = (window.__bmUniColor && window.__bmUniColor.state) ? window.__bmUniColor.state() : null;
    if (!st) return;
    var mc = $('w81SwAcc'), m2 = $('w81SwAcc2'), mi = $('w81SwInv');
    var t1 = $('w81SwAccT'), t2 = $('w81SwAcc2T'), t3 = $('w81SwInvT');
    if (mc) mc.style.background = 'rgb(' + st.p.join(',') + ')';
    if (m2) m2.style.background = 'rgb(' + st.b.join(',') + ')';
    if (mi) mi.style.background = 'rgb(' + st.inv.join(',') + ')';
    if (t1) t1.textContent = hx(st.p);
    if (t2) t2.textContent = hx(st.b);
    if (t3) t3.textContent = hx(st.inv);
    var pick = $('w81ColorPick');
    if (pick && document.activeElement !== pick){
      var want = (window.__bmUniColor.isCustomOn && window.__bmUniColor.isCustomOn()) ? window.__bmUniColor.customHex() : hx(st.p);
      if (normHex(want) && String(pick.value).toLowerCase() !== want) pick.value = want;
    }
    var pres = box.querySelectorAll('[data-w81-hex]');
    for (var j = 0; j < pres.length; j++){
      var onp = !!(window.__bmUniColor.isCustomOn && window.__bmUniColor.isCustomOn()) && window.__bmUniColor.customHex() === String(pres[j].getAttribute('data-w81-hex')).toLowerCase();
      if (pres[j].classList.contains('on') !== onp) pres[j].classList.toggle('on', onp);
    }
  }
  function setTheme(v){
    try{
      var chip = document.querySelector('#lookThemeChips [data-theme="' + v + '"]');
      if (chip && typeof chip.click === 'function'){ chip.click(); return true; }
    }catch(e){}
    return false;
  }
  function setAutoHue(on){
    var sel = $('selAutoHue');
    if (!sel) return false;
    var want = on ? '1' : '0';
    if (String(sel.value) !== want){
      sel.value = want;
      try{ sel.dispatchEvent(new Event('change', { bubbles: true })); return true; }catch(e){}
    }
    return false;
  }
  function applyMode(mode){
    var U = window.__bmUniColor; if (!U) return;
    if (mode === 'custom'){
      var cur = U.isCustomOn() ? U.customHex() : hx(U.state().p);
      U.setCustom(cur);
      if (typeof window.applyLook === 'function') window.applyLook();
    } else {
      if (U.isCustomOn()) U.clearCustom();
      if (mode === 'theme'){
        setAutoHue(false);
        if (document.body && document.body.getAttribute('data-theme') === 'mood') setTheme('nebula');
        if (typeof window.applyLook === 'function') window.applyLook();
      } else if (mode === 'mood'){
        setAutoHue(false);
        setTheme('mood');
      } else if (mode === 'auto'){
        if (document.body && document.body.getAttribute('data-theme') === 'mood') setTheme('nebula');
        setAutoHue(true);
        if (typeof window.applyLook === 'function') window.applyLook();
      }
    }
    setTimeout(syncUi, 60); setTimeout(syncUi, 240);
  }
  document.addEventListener('click', function(e){
    var t = e.target && e.target.closest ? e.target : null;
    if (!t || !t.closest || !t.closest('#w81ColorSec')) return;
    var mb = t.closest('[data-w81-color-mode]');
    if (mb){ e.preventDefault(); e.stopPropagation(); applyMode(mb.getAttribute('data-w81-color-mode')); return; }
    var pb = t.closest('[data-w81-hex]');
    if (pb){
      e.preventDefault(); e.stopPropagation();
      var h = normHex(pb.getAttribute('data-w81-hex'));
      if (h && window.__bmUniColor){
        window.__bmUniColor.setCustom(h);
        if (typeof window.applyLook === 'function') window.applyLook();
        setTimeout(syncUi, 60);
      }
      return;
    }
  }, true);
  function onPick(e){
    var t = e.target;
    if (!t || t.id !== 'w81ColorPick') return;
    var h = normHex(t.value);
    if (h && window.__bmUniColor){
      window.__bmUniColor.setCustom(h);
      if (typeof window.applyLook === 'function') window.applyLook();
      if (e.type === 'change') setTimeout(syncUi, 60);
    }
  }
  document.addEventListener('input', onPick);
  document.addEventListener('change', onPick, true);
  if (window.__bmUniColor && window.__bmUniColor.onChange){
    window.__bmUniColor.onChange(function(){ try{ if (window.__w73Appear && window.__w73Appear.isOpen && window.__w73Appear.isOpen()) syncUi(); }catch(e){} });
  }
  setInterval(function(){ try{ if (window.__w73Appear && window.__w73Appear.isOpen && window.__w73Appear.isOpen()) syncUi(); }catch(e){} }, 600);
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', syncUi, { once: true });
  else setTimeout(syncUi, 150);
  window.__w81UniColorUi = { sync: syncUi, mode: currentMode, applyMode: applyMode };
})();
