
(function(){
  if (window.__w79Fix) return;
  window.__w79Fix = { on:true };
  var MODES = ['accent','theme','mood','custom','invert'];
  function syncFill(){
    try{
      var body = document.body; if (!body) return;
      var sel = document.getElementById('fltFillMode');
      var m = (sel && MODES.indexOf(String(sel.value)) >= 0) ? String(sel.value) : (body.dataset.lyrFill || 'accent');
      if (MODES.indexOf(m) < 0) m = 'accent';
      if (body.dataset.lyrFill !== m) body.dataset.lyrFill = m;
      var fc = document.getElementById('fltFillColor') || document.getElementById('lcpFillColor');
      if (fc && /^#[0-9a-fA-F]{6}$/.test(String(fc.value || ''))) document.documentElement.style.setProperty('--bf-c', fc.value);
      if (m !== 'accent'){ if (body.getAttribute('data-lyr-user-color') === '1') body.setAttribute('data-lyr-user-color','0'); }
    }catch(e){}
  }
  document.addEventListener('change', function(e){
    var t=e.target; if(!t||!t.id) return;
    if(t.id==='fltFillMode'||t.id==='lcpFillMode'){ setTimeout(syncFill, 0); setTimeout(syncFill, 120); }
  }, true);
  document.addEventListener('input', function(e){
    var t=e.target; if(!t||!t.id) return;
    if(t.id==='fltFillColor'||t.id==='lcpFillColor'){ setTimeout(syncFill, 0); setTimeout(syncFill, 90); }
  }, true);
  try{
    if (typeof window.applyLyricFillSettings === 'function' && !window.applyLyricFillSettings.__w79){
      var of = window.applyLyricFillSettings;
      var nf = function(){ var r = of.apply(this, arguments); syncFill(); return r; };
      nf.__w79 = true; window.applyLyricFillSettings = nf;
    }
  }catch(e){}
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', syncFill, { once:true }); else syncFill();
  /* 大屏/屏保自动特效预设映射守卫：限制字段到实际支持值，避免错误款式/文案导致封面/特效不显示 */
  function normPreset(p){
    if (!p || typeof p !== 'object') return p;
    try{
      var FX = window.FX_NAMES || {};
      var safeFx = function(v, fb){ v = String(v || ''); if (v && (FX[v] || v === 'off')) return v; try{ if (typeof normalizeFxId === 'function') return normalizeFxId(v || fb); }catch(e){} return fb; };
      var safeStyle = function(v){ v = String(v || 'plain'); return (v === 'vinyl' || v === 'cd') ? v : 'plain'; };
      var safeBg = function(v){ v = String(v || 'mvblur'); return (v === 'mv' || v === 'mvblur' || v === 'solid') ? v : 'mvblur'; };
      var safeLyr = function(v){ v = String(v || 'classic'); return (v === 'classic' || v === 'ktv2' || v === 'bottom' || v === 'right') ? v : 'classic'; };
      if (p.coverStyle != null) p.coverStyle = safeStyle(p.coverStyle);
      if (p.stageBg != null) p.stageBg = safeBg(p.stageBg);
      if (p.lyricMode != null) p.lyricMode = safeLyr(p.lyricMode);
      if (p.ring && typeof p.ring === 'object') p.ring.style = safeFx(p.ring.style, 'mc_ring');
      if (p.bgfx && typeof p.bgfx === 'object') p.bgfx.style = safeFx(p.bgfx.style, 'wmp_bars_waves');
    }catch(e){}
    return p;
  }
  function hookStageAuto(){
    var sa = window.__bmStageAuto; if (!sa || sa.__w79Hooked) return true;
    try{
      var origSet = sa.setPreset, origApply = sa.applyPresetTo;
      if (typeof origSet === 'function'){
        sa.setPreset = function(id, opts){
          try{ if (id && id !== 'auto'){ var ps = sa.getPresets ? sa.getPresets() : null; var p = ps && ps[id]; if (p) normPreset(p); } }catch(e){}
          return origSet.apply(this, arguments);
        };
      }
      if (typeof origApply === 'function'){
        sa.applyPresetTo = function(host, presetOrId){
          if (presetOrId && typeof presetOrId === 'object') normPreset(presetOrId);
          return origApply.apply(this, arguments);
        };
      }
      sa.__w79Hooked = true;
    }catch(e){}
    return true;
  }
  if (!hookStageAuto()){
    var n=0, t=setInterval(function(){ if (hookStageAuto() || ++n > 80) clearInterval(t); }, 250);
  }
})();
