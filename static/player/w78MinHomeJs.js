
(function(){
  if (window.__w78MinHome) return;
  window.__w78MinHome = { on:true };
  function init(){
    document.body.classList.add('w78-min-home');
    var acts = document.querySelector('#stage .now-card .now-actions');
    if (!acts) return false;
    var bf = document.getElementById('btnBigFxStage');
    if (bf){
      var sp = bf.querySelector('span'); if (sp) sp.textContent = '屏保听歌';
      bf.title = '打开全屏屏保听歌（封面 + 律动 + 歌词）';
    }
    var mv = document.getElementById('btnMv');
    if (mv){ mv.classList.add('hidden'); mv.style.setProperty('display','none','important'); }
    var d = document.getElementById('w78DeskBtn');
    if (!d){
      d = document.createElement('button');
      d.id = 'w78DeskBtn'; d.type = 'button'; d.className = 'btn-ghost';
      d.title = '把屏保画面设为电脑桌面壁纸';
      d.innerHTML = '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="13" rx="2"/><path d="M8 21h8M12 17v4"/></svg><span>桌面背景</span>';
      d.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        var old = document.getElementById('btnLiveWpToggle');
        if (old && typeof old.click === 'function') old.click();
        else if (typeof toggleLiveWallpaper === 'function') toggleLiveWallpaper();
      });
      acts.appendChild(d);
    }
    return true;
  }
  if (!init()){
    var n = 0, t = setInterval(function(){ if (init() || ++n > 40) clearInterval(t); }, 250);
  }
})();
