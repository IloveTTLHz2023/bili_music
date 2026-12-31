
/* W49 情绪色低频调度器：每 1s 检查一次；换歌立即更新一次，平时每 minMs（默认 10000ms）才更新一次。
   不新增常驻 rAF（走 W72 定时泵），不挂 fxLoop；CSS @property transition 负责 1.8s 平滑色阶过渡。 */
(function(){
  if (window.__bmW49ColorPerf && window.__bmW49ColorPerf.installed) return;
  var lsMs = 0;
  try{ var raw = localStorage.getItem('bm_color_update_ms'); if (raw != null && raw !== '') lsMs = Number(raw); }catch(e){}
  var perf = window.__bmW49ColorPerf = {
    installed: true,
    minMs: (isFinite(lsMs) && lsMs >= 1000) ? lsMs : 10000,
    setMinMs: function(ms){ ms = Number(ms); if (isFinite(ms) && ms >= 0){ perf.minMs = ms; try{ localStorage.setItem('bm_color_update_ms', String(ms)); }catch(e){} } return perf.minMs; },
    lastKey: '',
    ticks: 0, kicks: 0, updates: 0,
    _lastStateRef: ''
  };
  function nowMs(){ try{ return performance.now(); }catch(e){ return Date.now(); } }
  function curKey(){
    try{ return String((window.__bmMain && window.__bmMain.curKey) || (typeof curKey !== 'undefined' ? curKey : '') || ''); }catch(e){ return ''; }
  }
  function runTick(force){
    if (!window.__bmUniColor || !window.__bmUniColor.colorLive || !window.__bmUniColor.colorLive()) return;
    var b = document.body;
    var isMood = !!(b && b.getAttribute('data-theme') === 'mood');
    var t = nowMs();
    if (isMood){
      var _mt49 = window.__bm49MoodTick || window.moodTick;
      if (typeof _mt49 === 'function'){ _mt49(t, !!force); perf.ticks++; }
    } else {
      var _at49 = window.__bm49AutoHueTick || window.autoHueTick;
      if (typeof _at49 === 'function'){
        if (force) window.__bmW49ForceOnce = true;
        _at49(t);
        window.__bmW49ForceOnce = false;
        perf.ticks++;
      }
    }
    try{
      var st = window.__bmUniColor.state();
      var sig = st ? (st.p.join(',') + '|' + st.b.join(',') + '|' + (st.custom ? 1 : 0)) : '';
      if (sig && sig !== perf._lastStateRef){ perf._lastStateRef = sig; perf.updates++; }
    }catch(e){}
  }
  function loop(){
    try{
      var k = curKey();
      var changed = false;
      if (k && k !== perf.lastKey){
        changed = !!perf.lastKey || perf.lastKey === '';
        perf.lastKey = k;
        if (changed){ perf.kicks++; runTick(true); return; }
      }
      runTick(false);
    }catch(e){}
  }
  try{ window.setInterval(loop, 1000); }catch(e){}
  try{
    var a = document.getElementById('audio');
    if (a){
      ['loadstart', 'loadedmetadata'].forEach(function(ev){
        a.addEventListener(ev, function(){ try{ setTimeout(function(){ perf.kicks++; runTick(true); }, 80); }catch(e){} });
      });
    }
  }catch(e){}
  try{ if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(loop, 300); }, { once: true }); else setTimeout(loop, 300); }catch(e){}
})();
