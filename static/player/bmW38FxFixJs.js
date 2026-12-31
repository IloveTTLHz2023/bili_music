
(function(){
  if (window.__bmW38FxFix) return;
  window.__bmW38FxFix = 1;

  /* 1) 环绕律动默认开启（W36 曾把 mainLayers.ringOn 置 false） */
  try{ if (typeof mainLayers !== 'undefined' && mainLayers) mainLayers.ringOn = true; }catch(e){}

  /* 2) 恢复 fxLoopNeeded 原逻辑（环/背景/舞台特效实时），但不再因 autoHue/lookTheme==='mood' 常驻刷新情绪色 */
  try{
    window.fxLoopNeeded = function(){
      try{
        return !!(mainLayers.ringOn || mainLayers.bgFxOn || fxLayers.ringOn || fxLayers.bgFxOn || fxStageOn);
      }catch(e){ return false; }
    };
  }catch(e){}

  /* 3) 情绪色每首歌只生效一次：moodTick / autoHueTick 仅在换歌后的短窗口内透传执行（平滑过渡），窗口结束自动停写 */
  window.__bmW38MoodBurstUntil = 0;
  try{
    if (typeof window.moodTick === 'function' && !window.moodTick.__bmW38Wrap){
      var _mt = window.moodTick;
      var wmt = function(){
        try{ if (performance.now() < (window.__bmW38MoodBurstUntil || 0) || (window.__bmW47ColorLive && window.__bmW47ColorLive())) return _mt.apply(this, arguments); }catch(e){}
      };
      wmt.__bmW38Wrap = 1;
      window.moodTick = wmt;
    }
  }catch(e){}
  try{
    if (typeof window.autoHueTick === 'function' && !window.autoHueTick.__bmW38Wrap){
      var _at = window.autoHueTick;
      var wat = function(){
        try{ if (performance.now() < (window.__bmW38MoodBurstUntil || 0) || (window.__bmW47ColorLive && window.__bmW47ColorLive())) return _at.apply(this, arguments); }catch(e){}
      };
      wat.__bmW38Wrap = 1;
      window.autoHueTick = wat;
    }
  }catch(e){}

  function burst(ms){
    try{
      window.__bmW38MoodBurstUntil = performance.now() + (ms || 1500);
      if (typeof window.moodVisRefresh === 'function'){ try{ window.moodVisRefresh(); }catch(e){} }
      if (typeof ensureFxLoop === 'function') ensureFxLoop();
    }catch(e){}
  }
  var a = document.getElementById('audio');
  var lastKey = '';
  function onSong(force){
    var k = a ? String(a.currentSrc || a.src || '') : '';
    if (!force && k && k === lastKey) return;
    lastKey = k || lastKey;
    burst(1500);
  }
  if (a){
    ['loadstart', 'loadedmetadata', 'emptied'].forEach(function(ev){
      a.addEventListener(ev, function(){ onSong(false); });
    });
  }
  /* 封面/卡片内图片加载完成后补一次（捕获 img load，仅用于换歌窗口） */
  document.addEventListener('load', function(ev){
    var t = ev && ev.target;
    if (t && t.tagName === 'IMG' && (t.id === 'coverImg' || (t.closest && t.closest('#coverStage, #nowCard, .now-card, #fxStage, #lyricBox')))) burst(1200);
  }, true);

  /* 恢复实时律动循环（环/背景/舞台特效），并给当前曲应用一次情绪色 */
  try{ if (typeof ensureFxLoop === 'function') ensureFxLoop(); }catch(e){}
  onSong(true);
})();
