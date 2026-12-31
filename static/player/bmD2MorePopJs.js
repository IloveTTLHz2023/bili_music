
/* ===== D2-final：「更多」弹层轻量行为（幂等 IIFE，不改既有函数体）=====
   1) 点 #lyricMorePop 内任意按钮后自动收起（window 捕获阶段，不影响按钮自身动作）
   2) #btnLyricMore 的 aria-expanded 与弹层可见态同步（MutationObserver + 主动同步）
   3) Esc 关闭弹层 */
(function(){
  if (window.__bmD2MorePop && window.__bmD2MorePop.ver >= 1) return;
  function moreBtn(){ return document.getElementById('btnLyricMore'); }
  function popEl(){ return document.getElementById('lyricMorePop'); }
  function isOpen(p){ return !!(p && p.classList && !p.classList.contains('hidden')); }
  function syncAria(){
    var m = moreBtn(), p = popEl();
    if (!m) return;
    var v = isOpen(p) ? 'true' : 'false';
    if (m.getAttribute('aria-expanded') !== v) m.setAttribute('aria-expanded', v);
  }
  function closePop(){
    var p = popEl();
    if (p && p.classList && !p.classList.contains('hidden')) p.classList.add('hidden');
    syncAria();
  }
  var obs = null, watched = null;
  function bindObs(){
    if (typeof MutationObserver !== 'function') return;
    var p = popEl();
    if (!p || p === watched) return;
    try{ if (obs) obs.disconnect(); }catch(e){}
    watched = p;
    try{
      obs = new MutationObserver(function(){ syncAria(); });
      obs.observe(p, { attributes: true, attributeFilter: ['class'] });
    }catch(e){ obs = null; }
  }
  window.addEventListener('click', function(e){
    var t = e.target;
    if (t && t.nodeType !== 1) t = t.parentElement;
    if (!t || !t.closest) return;
    if (t.closest('#lyricMorePop')) closePop();
    bindObs();
  }, true);
  window.addEventListener('keydown', function(e){
    if (!e) return;
    var k = e.key;
    if (k !== 'Escape' && k !== 'Esc' && e.keyCode !== 27) return;
    if (isOpen(popEl())) closePop();
  }, true);
  bindObs();
  syncAria();
  window.__bmD2MorePop = {
    ver: 1,
    close: closePop,
    sync: syncAria,
    isOpen: function(){ return isOpen(popEl()); }
  };
})();
