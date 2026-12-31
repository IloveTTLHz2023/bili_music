
(function(){
  if (window.__bmBgmRhythmBtnInit) return;
  window.__bmBgmRhythmBtnInit = true;
  var busy = false, pickPop = null, pickKey = '', pickOldTxt = '借词';

  function escH(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }

  function closePicker(){
    if (pickPop && pickPop.parentNode){ try{ pickPop.parentNode.removeChild(pickPop); }catch(e){} }
    pickPop = null;
    window.__bmBgmCandState = { open: false, key: '', count: 0 };
  }

  function resetBtn(btn, txt){
    busy = false;
    if (btn){ btn.disabled = false; if (txt != null) btn.textContent = txt; }
  }

  function applyGenerated(j, key){
    try{ if (window.__bmMain && window.__bmMain.delLyricCache) window.__bmMain.delLyricCache(key); }catch(_e0){}
    if (key !== ((window.__bmMain && window.__bmMain.curKey) || '')) return;
    var applied = false;
    try{
      if (typeof window.__bmApplyLyricRes === 'function') applied = !!window.__bmApplyLyricRes(j, key);
      else if (window.__bmMain && window.__bmMain.applyLyric){ window.__bmMain.applyLyric(j, key); applied = true; }
    }catch(_e1){}
    try{ if (window.__bmSetLyricPreview) window.__bmSetLyricPreview({ key: key, lines: j.lines || [], source: j.source || 'bgm_rhythm_lyric', status: 'done' }); }catch(_e2){}
    if (!applied){
      try{ if (window.__bmMain && window.__bmMain.reloadLyric) window.__bmMain.reloadLyric(key, { src: 'auto' }); }catch(_e3){}
    }
  }

  function runGenerate(key, candId, explicitPick){
    if (busy) return;
    busy = true;
    var btn = document.getElementById('bmBgmRhythmBtn');
    var oldTxt = pickOldTxt || (btn ? btn.textContent : '借词');
    if (btn){ btn.textContent = '打轴中…'; btn.disabled = true; btn.title = ''; }
    var url = '/api/lyrics/' + encodeURIComponent(key) + '?bgm_rhythm=1&force=1';
    if (candId){
      url += '&cand_id=' + encodeURIComponent(candId);
      if (explicitPick) url += '&cand_manual=1';
    }
    fetch(url, { method: 'GET', cache: 'no-store' })
      .then(function(r){ return r.json(); })
      .then(function(j){
        if (key !== ((window.__bmMain && window.__bmMain.curKey) || '')){
          busy = false;
          return;
        }
        if (j && j.lines && j.lines.length){
          applyGenerated(j, key);
          if (btn){ btn.textContent = '已打节奏'; btn.title = String(j.notice || j.align_note || '已按本曲节奏打轴'); }
          setTimeout(function(){
            if (btn && btn.textContent === '已打节奏'){ btn.textContent = oldTxt; }
            if (!busy && btn && btn.textContent !== oldTxt) btn.textContent = oldTxt;
          }, 2000);
        } else {
          var errMsg = (j && (j.error || j.notice)) ? String(j.error || j.notice) : '未匹配到可用原词版本，已保持纯音乐保护';
          if (btn){ btn.textContent = '未找到原词'; btn.title = errMsg; }
          try{ if (window.__bmMain && window.__bmMain.toast) window.__bmMain.toast(errMsg, 3600); }catch(_e4){}
          setTimeout(function(){
            if (btn && btn.textContent === '未找到原词'){ btn.textContent = oldTxt; }
            if (!busy && btn && btn.textContent !== oldTxt) btn.textContent = oldTxt;
          }, 2400);
        }
      })
      .catch(function(){
        if (btn){ btn.textContent = '打轴失败'; btn.title = '请求原词打轴接口失败，请确认后端已重启'; }
        setTimeout(function(){
          if (btn && btn.textContent === '打轴失败') btn.textContent = oldTxt;
        }, 2000);
      })
      .finally(function(){ busy = false; if (btn) btn.disabled = false; });
  }

  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }

  function placePicker(){
    if (!pickPop) return;
    var z = 1;
    try{ var bz = parseFloat(document.body && document.body.style && document.body.style.zoom); if (isFinite(bz) && bz > 0.2) z = bz; }catch(_ez){}
    var vw = (window.innerWidth || 1200) / z, vh = (window.innerHeight || 800) / z;
    var topSafe = 12, bottomSafe = vh - 12;
    try{
      var tb = document.querySelector('.topbar'), tr = tb ? tb.getBoundingClientRect() : null;
      if (tr && tr.height > 10 && tr.bottom / z < vh * 0.3) topSafe = Math.max(topSafe, tr.bottom / z + 8);
      var pb = document.querySelector('footer.playerbar, .playerbar'), pr = pb ? pb.getBoundingClientRect() : null;
      if (pr && pr.height > 10) bottomSafe = Math.min(bottomSafe, pr.top / z - 10);
    }catch(_ep){}
    var availH = Math.max(120, bottomSafe - topSafe);
    var w = clamp(vw - 24, 230, 440);
    var maxH = Math.max(120, Math.min(520, availH));
    pickPop.style.setProperty('width', Math.round(w) + 'px', 'important');
    pickPop.style.setProperty('max-height', Math.round(maxH) + 'px', 'important');
    var pw = pickPop.offsetWidth || w, ph = pickPop.offsetHeight || maxH;
    var left = Math.round(clamp((vw - pw) / 2, 10, Math.max(10, vw - pw - 10)));
    var top = Math.round(Math.max(topSafe, Math.min(bottomSafe - ph, (topSafe + bottomSafe - ph) / 2)));
    pickPop.style.setProperty('left', left + 'px', 'important');
    pickPop.style.setProperty('top', top + 'px', 'important');
    pickPop.style.setProperty('right', 'auto', 'important');
    pickPop.style.setProperty('bottom', 'auto', 'important');
    pickPop.style.setProperty('transform', 'none', 'important');
  }

  function openPicker(key, cands){
    closePicker();
    pickKey = key;
    pickPop = document.createElement('div');
    pickPop.id = 'bmBgmCandPop';
    pickPop.setAttribute('role', 'dialog');
    pickPop.setAttribute('aria-label', '选择借词原词版本');
    pickPop.style.cssText = 'position:fixed;left:12px;top:12px;z-index:158500;box-sizing:border-box;'
      + 'display:flex;flex-direction:column;overflow:hidden;background:rgba(22,28,42,0.98);color:#f2f6ff;'
      + 'border:1px solid rgba(130,180,255,0.45);border-radius:12px;padding:0;box-shadow:0 12px 40px rgba(0,0,0,0.55);';
    var html = '<div style="flex:none;display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px 12px;background:rgba(255,255,255,.035);border-bottom:1px solid rgba(255,255,255,.08)">'
      + '<b style="font-size:13px;line-height:1.35;min-width:0;white-space:normal">选择借词原词版本（只借文本，按本曲节奏打轴）</b>'
      + '<button type="button" id="bmBgmCandClose" aria-label="关闭借词候选" style="flex:none;width:28px;height:28px;padding:0;border-radius:6px;background:rgba(255,255,255,.06);border:1px solid rgba(255,255,255,.14);color:#d5e2f8;font-size:18px;line-height:1;cursor:pointer">×</button></div>'
      + '<div class="bm27-bgm-pop-body" style="flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden;padding:10px 12px 12px;overscroll-behavior:contain">'
      + '<div style="font-size:11.5px;color:#aebad6;margin-bottom:8px;line-height:1.45">日文原版、英文版等任意语言版本都可手动选择；选哪版就把哪版原词排布到本纯音乐节奏上。点弹层外部或按 Esc 可收起。</div>'
      + '<button type="button" id="bmBgmCandDefault" style="width:100%;box-sizing:border-box;text-align:left;margin-bottom:8px;padding:8px 10px;border-radius:8px;border:1px solid rgba(130,200,255,0.5);background:rgba(40,80,130,0.35);color:#eaf4ff;cursor:pointer;font-size:12.5px;white-space:normal;line-height:1.4">默认推荐（自动匹配原版）<span style="opacity:.78;font-size:11.5px">（排除英文错版）</span></button>'
      + '<div id="bmBgmCandList" style="min-width:0">';
    for (var i = 0; i < cands.length; i++){
      var c = cands[i] || {};
      var sub = (c.singer ? escH(c.singer) + ' · ' : '') + (c.lines_count || 0) + ' 句'
        + (c.preview_first ? ' · ' + escH(c.preview_first) : '');
      html += '<button type="button" class="bm-bgm-cand-item" data-cand-id="' + escH(c.id) + '" '
        + 'style="display:block;width:100%;box-sizing:border-box;text-align:left;margin-bottom:6px;padding:8px 10px;border-radius:8px;border:1px solid rgba(255,255,255,0.14);background:rgba(255,255,255,0.06);color:#f2f6ff;cursor:pointer;white-space:normal;word-break:break-word;overflow-wrap:anywhere">'
        + '<div style="font-size:12.5px;font-weight:600;line-height:1.35">' + escH(c.label || c.id) + '</div>'
        + '<div style="font-size:11px;color:#b9c5de;margin-top:3px;line-height:1.35">' + sub + '</div></button>';
    }
    html += '</div></div>';
    pickPop.innerHTML = html;
    document.body.appendChild(pickPop);
    placePicker();
    window.__bmBgmCandState = { open: true, key: key, count: cands.length };

    document.getElementById('bmBgmCandClose').addEventListener('click', function(ev){
      ev.preventDefault(); ev.stopPropagation(); closePicker();
    });
    document.getElementById('bmBgmCandDefault').addEventListener('click', function(ev){
      ev.preventDefault(); ev.stopPropagation(); closePicker(); runGenerate(key, '', false);
    });
    var items = pickPop.querySelectorAll('[data-cand-id]');
    for (var k = 0; k < items.length; k++){
      items[k].addEventListener('click', function(ev){
        ev.preventDefault(); ev.stopPropagation();
        var cid = this.getAttribute('data-cand-id') || '';
        closePicker();
        if (cid) runGenerate(key, cid, true);
      });
    }
  }

  document.addEventListener('click', function(ev){
    var t = ev && ev.target && ev.target.closest ? ev.target.closest('#bmBgmRhythmBtn') : null;
    if (!t) return;
    if (busy){ ev.preventDefault(); ev.stopPropagation(); return; }
    ev.preventDefault();
    ev.stopPropagation();
    var key = (window.__bmMain && window.__bmMain.curKey) || '';
    if (!key) return;
    if (pickPop){ closePicker(); return; }
    busy = true;
    pickOldTxt = '借词';
    t.textContent = '查候选…';
    t.disabled = true;
    fetch('/api/lyric/bgm_rhythm_candidates?key=' + encodeURIComponent(key), { method: 'GET', cache: 'no-store' })
      .then(function(r){ return r.json(); })
      .then(function(j){
        var cands = (j && j.ok && Array.isArray(j.candidates)) ? j.candidates : [];
        busy = false;
        t.disabled = false;
        t.textContent = pickOldTxt;
        if (key !== ((window.__bmMain && window.__bmMain.curKey) || '')) return;
        if (!cands.length){
          runGenerate(key, '', false);
        } else if (cands.length === 1){
          runGenerate(key, cands[0].is_jp ? '' : cands[0].id, false);
        } else {
          openPicker(key, cands);
        }
      })
      .catch(function(){
        busy = false;
        t.disabled = false;
        t.textContent = pickOldTxt;
        if (key === ((window.__bmMain && window.__bmMain.curKey) || '')) runGenerate(key, '', false);
      });
  }, false);

  document.addEventListener('click', function(ev){
    if (!pickPop) return;
    var t = ev && ev.target;
    if (t && t.closest && (t.closest('#bmBgmCandPop') || t.closest('#bmBgmRhythmBtn'))) return;
    closePicker();
  }, false);
  document.addEventListener('keydown', function(ev){
    if (pickPop && ev && ev.key === 'Escape'){
      ev.preventDefault();
      try{ ev.stopImmediatePropagation(); }catch(_e){}
      closePicker();
    }
  }, true);
  window.addEventListener('resize', function(){ if (pickPop) placePicker(); }, { passive: true });
})();
