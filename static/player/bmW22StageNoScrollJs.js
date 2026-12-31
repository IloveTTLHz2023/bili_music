
(function(){
  if (window.__bmW22StageNoScroll) return;
  window.__bmW22StageNoScroll = 1;
  function guard(){
    var st = document.getElementById('fxStage');
    if (!st || st.__bmNoScrollBound) return;
    st.__bmNoScrollBound = true;
    var busy = false;
    st.addEventListener('scroll', function(){
      if (busy || (st.scrollTop === 0 && st.scrollLeft === 0)) return;
      busy = true;
      st.scrollTop = 0; st.scrollLeft = 0;
      busy = false;
    }, { passive: true });
  }
  guard();
  document.addEventListener('DOMContentLoaded', guard, { once: true });
  setTimeout(guard, 500);
  setTimeout(guard, 2000);
})();
