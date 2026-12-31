
(function(){
  if (window.__bmW26PerfInit) return;
  window.__bmW26PerfInit = true;
  'use strict';

  var stats = { hiddenPauses: 0, hiddenResumes: 0, stagePauses: 0, stageSyncs: 0, lastEvent: '' };

  function isWp(){
    try{ return !!window.__WP_MODE__; }catch(e){ return false; }
  }
  function revOn(){
    try{ return !!(window.__bmRevActive && window.__bmRevActive()); }catch(e){ return false; }
  }
  function fxStageOnNow(){
    var st = document.getElementById('fxStage');
    return !!(st && st.classList.contains('on'));
  }
  function pauseOne(v, tag){
    if (!v || v.paused || v.ended) return false;
    try{
      v.pause();
      v.dataset[tag] = '1';
      return true;
    }catch(e){ return false; }
  }
  function callBaseSync(activeMap){
    // 优先使用本轮在基座提供的统一主时钟对齐函数（自带漂移限速微调与低频硬校正）
    if (typeof window.__bmSyncVideoToAudio === 'function'){
      var ids = ['bgVideo', 'fxBgVideo', 'mvVideo'];
      for (var i = 0; i < ids.length; i++){
        var v = document.getElementById(ids[i]);
        if (v && activeMap[v.id]) window.__bmSyncVideoToAudio(v, { active: true, forceAlign: true });
      }
      return true;
    }
    return false;
  }

  /* 页面切后台 / 最小化：只暂停不可见的装饰与画面 <video> 解码，绝不动正在发声的 <audio>。
     壁纸模式（__WP_MODE__）跳过：WorkerW 桌面嵌入时浏览器可能把壁纸窗报告为 hidden，壁纸 MV 必须继续跑。 */
  function onVisibility(){
    if (isWp()) return;
    if (document.hidden){
      stats.lastEvent = 'hidden-pause';
      var ids = ['bgVideo', 'fxBgVideo', 'mvVideo'];
      for (var i = 0; i < ids.length; i++){
        if (pauseOne(document.getElementById(ids[i]), 'bmW26HiddenPause')) stats.hiddenPauses++;
      }
      return;
    }
    stats.lastEvent = 'visible-resume';
    var stOn = fxStageOnNow();
    var mvWin = document.getElementById('mvWin');
    var mvVisible = !!(mvWin && !mvWin.classList.contains('hidden'));
    var ids2 = ['bgVideo', 'fxBgVideo', 'mvVideo'];
    var activeMap = {};
    for (var j = 0; j < ids2.length; j++){
      var v = document.getElementById(ids2[j]);
      if (!v) continue;
      var wasPaused = false;
      try{ wasPaused = v.dataset.bmW26HiddenPause === '1'; if (wasPaused) delete v.dataset.bmW26HiddenPause; }catch(e){}
      if (v.id === 'bgVideo'){
        var bgWant = false;
        try{ bgWant = !!(bgMode === 'mv' || (typeof mainLayers !== 'undefined' && mainLayers.mvOn)); }catch(e){ bgWant = true; }
        activeMap.bgVideo = !!(bgWant && !stOn);
      } else if (v.id === 'fxBgVideo'){
        activeMap.fxBgVideo = !!stOn;
      } else {
        activeMap.mvVideo = !!(mvVisible && !stOn);
      }
      if (wasPaused) stats.hiddenResumes++;
    }
    if (revOn()) return; // 倒放中由倒放主时钟接管，不在此处拉起正放
    if (callBaseSync(activeMap)) return;
    // 基座补丁未合入时的温和兜底：仅对齐曾被本模块暂停的元素并交给原有刷新函数
    try{
      if (activeMap.bgVideo || activeMap.fxBgVideo){ if (typeof updateBgVideo === 'function') updateBgVideo(); }
      else if (activeMap.mvVideo){ if (typeof mvStep === 'function') mvStep(); }
    }catch(e){}
  }

  /* 全屏舞台开关变化：隐藏/暂停完全被盖住的 #bgVideo 解码（用户看不到它），舞台关闭后交还原生 updateBgVideo 恢复。 */
  function syncStageState(){
    var st = document.getElementById('fxStage');
    var on = !!(st && st.classList.contains('on'));
    var b = document.body;
    if (b){
      var hasCls = b.classList.contains('bm-w26-stage-on');
      if (on !== hasCls){
        if (on) b.classList.add('bm-w26-stage-on'); else b.classList.remove('bm-w26-stage-on');
      }
    }
    if (isWp()) return;
    if (on){
      var bv = document.getElementById('bgVideo');
      if (pauseOne(bv, 'bmW26StagePause')){
        stats.stagePauses++;
        stats.lastEvent = 'stage-cover-pause';
      }
    } else {
      var bv2 = document.getElementById('bgVideo');
      var had = false;
      try{ had = bv2 && bv2.dataset.bmW26StagePause === '1'; if (had) delete bv2.dataset.bmW26StagePause; }catch(e){}
      if (had){
        stats.stageSyncs++;
        stats.lastEvent = 'stage-uncover-sync';
        if (!revOn()){
          try{ if (typeof updateBgVideo === 'function') updateBgVideo(); }catch(e){}
        }
      }
    }
  }

  function bind(){
    try{
      document.addEventListener('visibilitychange', onVisibility, false);
      document.addEventListener('fullscreenchange', function(){ syncStageState(); }, false);
      document.addEventListener('webkitfullscreenchange', function(){ syncStageState(); }, false);
      var st = document.getElementById('fxStage');
      if (st && typeof MutationObserver !== 'undefined'){
        var mo = new MutationObserver(function(){ syncStageState(); });
        mo.observe(st, { attributes: true, attributeFilter: ['class'] }); // 只观察 #fxStage 类名，本模块只写 body 类，绝不自激
        window.__bmW26PerfObserver = mo; // 引用保留，避免被回收；无定时器
      }
      syncStageState();
    }catch(e){}
  }

  window.__bmW26Perf = {
    version: 'w26-perf-1',
    stats: stats,
    state: function(){
      return {
        version: 'w26-perf-1',
        stageClassOn: document.body ? document.body.classList.contains('bm-w26-stage-on') : false,
        hidden: !!document.hidden,
        stats: { hiddenPauses: stats.hiddenPauses, hiddenResumes: stats.hiddenResumes, stagePauses: stats.stagePauses, stageSyncs: stats.stageSyncs, lastEvent: stats.lastEvent }
      };
    }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind, { once: true });
  else bind();
})();
