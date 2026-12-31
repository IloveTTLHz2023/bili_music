
(function(){
  if (window.__bmW35Perf) return; window.__bmW35Perf = 1;
  var a = document.getElementById('audio'); if (!a || !document.body) return;
  function set(on){
    var v = on ? '1' : '0';
    if (document.body.getAttribute('data-bm-playing') !== v) document.body.setAttribute('data-bm-playing', v);
  }
  ['play','playing'].forEach(function(ev){ a.addEventListener(ev, function(){ set(true); }); });
  ['pause','ended','emptied','error'].forEach(function(ev){ a.addEventListener(ev, function(){ set(false); }); });
  set(!a.paused);
})();
