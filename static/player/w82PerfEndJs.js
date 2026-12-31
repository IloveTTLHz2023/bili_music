
(function(){
  if (window.__w82PerfEnd) return; window.__w82PerfEnd = true;
  function killGlow(){
    try{
      document.getAnimations().forEach(function(a){
        if (a.animationName === 'bmW23GlowBreath'){ try{ a.cancel(); }catch(e){} }
      });
    }catch(e){}
  }
  setTimeout(killGlow, 800); setTimeout(killGlow, 2200);
  document.addEventListener('visibilitychange', function(){ if (!document.hidden) setTimeout(killGlow, 300); });
})();
