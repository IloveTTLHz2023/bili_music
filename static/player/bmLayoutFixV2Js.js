
(function(){
  if (window.__bmLayoutFixV2Init) return;
  window.__bmLayoutFixV2Init = true;

  // 通用静音兜底（不影响任何用户音频逻辑，仅本页辅助保护交给播放器自身；此处不强制改用户静音设置）
  function lsGet(k, def){
    try{ const v = localStorage.getItem(k); return v === null ? def : JSON.parse(v); }catch(e){ return def; }
  }
  function lsSet(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }

  // ---------- A1 当前歌单折叠条 ----------
  const upWrap = document.querySelector('#stage > .upnext');
  let upBarEl = null;
  function upIsOpen(){
    try{ return sessionStorage.getItem('bm_upnext_open') === '1'; }catch(e){ return false; }
  }
  function renderUpBar(){
    if (!upWrap) return;
    let bar = upWrap.querySelector(':scope > .bm-up-bar');
    if (!bar){
      bar = document.createElement('div');
      bar.className = 'bm-up-bar';
      bar.innerHTML = '<span class="bm-up-title"></span><span class="bm-up-sub"></span><button type="button" class="bm-up-toggle"></button>';
      upWrap.insertBefore(bar, upWrap.firstChild);
      bar.addEventListener('click', function(e){
        e.stopPropagation();
        const open = !upIsOpen();
        try{ sessionStorage.setItem('bm_upnext_open', open ? '1' : '0'); }catch(e){}
        applyUpFold();
        if (window.__bmLayoutMain) setTimeout(window.__bmLayoutMain, 20);
      });
    }
    upBarEl = bar;
    applyUpFold();
  }
  function applyUpFold(){
    if (window.__bmUpnextApply){ try{ window.__bmUpnextApply(); }catch(e){} }
  }
  renderUpBar();
  ['tabQueue', 'tabHistory'].forEach(id => { const b = document.getElementById(id); if (b) b.addEventListener('click', () => setTimeout(applyUpFold, 60)); });
  setInterval(applyUpFold, 1500);
  window.addEventListener('resize', applyUpFold);

  // ---------- A3 歌词设置面板：封面/唱片大小滑块 + 自动大小开关 ----------
  function saveCoverCfg(cfg){
    try{ localStorage.setItem('bm_fx_cover_sz', JSON.stringify(cfg)); }catch(e){}
    try{
      const b = window.__bmLyrBridge;
      if (b && b.fx){
        b.fx.coverFs = cfg.fs; b.fx.coverAuto = cfg.auto;
        if (b.LS && b.LS.set) b.LS.set('fx_lyr_cfg', b.fx);
        else localStorage.setItem('bm_fx_lyr_cfg', JSON.stringify(b.fx));
      }
    }catch(e){}
  }
  function buildCoverPanelUi(){
    const pane = document.querySelector('[data-flt-pane="layout"]');
    if (!pane || document.getElementById('fltCoverFs')) return;
    const sec = document.createElement('div');
    sec.className = 'flt-sec';
    sec.textContent = '封面 / 唱片大小';
    const grid = document.createElement('div');
    grid.className = 'flt-grid';
    grid.id = 'fltCoverBox';
    grid.innerHTML =
      '<div class="flt-row"><span class="lb">唱片直径</span><input type="range" class="rng" id="fltCoverFs" min="120" max="560" step="5" value="280"><b class="flt-num" id="fltCoverFsV" style="cursor:default;width:48px">自动</b></div>' +
      '<div class="flt-row"><span class="lb"></span><button type="button" class="flt-btn on" id="fltCoverAuto" style="flex:none;min-width:112px">自动大小：开</button><span class="flt-tip-mini">关歌词自动放大居中</span></div>';
    // 放在「位置与对齐」section 之前，紧接字号组
    const secs = pane.querySelectorAll('.flt-sec');
    let anchorNode = null;
    secs.forEach(s => { if (s.textContent.indexOf('位置') >= 0 && !anchorNode) anchorNode = s; });
    if (anchorNode){ pane.insertBefore(sec, anchorNode); pane.insertBefore(grid, anchorNode); }
    else { pane.appendChild(sec); pane.appendChild(grid); }

    const rng = document.getElementById('fltCoverFs');
    const valEl = document.getElementById('fltCoverFsV');
    const autoBtn = document.getElementById('fltCoverAuto');
    function syncUi(){
      const cfg = (window.__bmReadCoverCfg ? window.__bmReadCoverCfg() : { auto:true, fs:280 });
      if (document.activeElement !== rng) rng.value = String(cfg.fs);
      valEl.textContent = cfg.auto ? '自动' : (cfg.fs + 'px');
      autoBtn.textContent = cfg.auto ? '自动大小：开' : '自动大小：关';
      autoBtn.classList.toggle('on', cfg.auto);
      return cfg;
    }
    rng.addEventListener('input', function(){
      const fs = Math.max(120, Math.min(560, Number(rng.value) || 280));
      // 拖动滑块时关闭自动模式，立即按设定 px 生效
      const cfg = { auto:false, fs:fs };
      saveCoverCfg(cfg);
      syncUi();
      if (window.__bmFitFxCover) window.__bmFitFxCover();
    });
    autoBtn.addEventListener('click', function(e){
      e.stopPropagation();
      const cur = (window.__bmReadCoverCfg ? window.__bmReadCoverCfg() : { auto:true, fs:280 });
      const cfg = { auto: !cur.auto, fs: cur.fs };
      saveCoverCfg(cfg);
      syncUi();
      if (window.__bmFitFxCover) window.__bmFitFxCover();
    });
    syncUi();
    setInterval(() => { if (document.getElementById('fxsLyrTools') && document.getElementById('fxsLyrTools').classList.contains('open')) syncUi(); }, 600);
  }
  buildCoverPanelUi();
  setTimeout(buildCoverPanelUi, 800);

  // B3 字号滑块立即生效增强：确保 custom=true，并在 KTV2 激活时同步刷新双排字号
  ['fltFs', 'fltNextFs'].forEach(function(id){
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener('input', function(){
      try{
        const b = window.__bmLyrBridge;
        const cfg = (b && !b.isKtvHost()) ? b.fx : (b ? b.ktv : null);
        if (cfg){ cfg[id === 'fltFs' ? 'fs' : 'nextFs'] = Number(el.value); cfg.custom = true; }
        if (window.__bmKtv2ActiveCheck && window.__bmKtv2ActiveCheck() && window.__bmKtv2Update) window.__bmKtv2Update();
        if (window.__bmFitFxCover) setTimeout(window.__bmFitFxCover, 30);
      }catch(e){}
    });
  });
  // 经典/双排按钮点击后确保经典恢复正确显示
  ['fltModeClassic', 'fltModeKtv2'].forEach(function(id){
    const b = document.getElementById(id);
    if (b) b.addEventListener('click', function(){ setTimeout(function(){ if (window.__bmFitFxCover) window.__bmFitFxCover(); }, 60); });
  });

  // ================= D2 信用行偏好与辅助 =================
  window.__bmIsCreditLine = function(t){
    return /^\s*(作词|作曲|编曲|制作人|监制|混音|录音|母带|吉他|贝斯|鼓|键盘|和声|OP|SP|企划)\s*[:：]/i.test(String(t || ''));
  };
  function creditApplyBody(){
    let show = false;
    try{ show = localStorage.getItem('bm_show_credit_lines') === '1'; }catch(e){}
    document.body.classList.toggle('bm-show-credit', show);
    return show;
  }
  creditApplyBody();
  window.__bmApplyCreditPref = function(){
    creditApplyBody();
    if (window.__bmLyrBridge){ try{ window.__bmLyrBridge.renderLyric(); }catch(e){} }
  };

  // ================= F2 弹幕默认开启自愈 + 用户显式关闭记忆 + 右键快捷开关 =================
  try{
    const db = window.__bmDmBridge;
    if (db && db.cfg){
      const explicitOff = localStorage.getItem('bm_dm_off_explicit') === '1';
      if (explicitOff && db.cfg.on){
        // 用户显式关过弹幕：以 bm_dm_off_explicit 为准，覆盖 ui_prefs.json 可能恢复的旧 on:true
        db.cfg.on = false;
        db.save(); db.refresh();
      } else if (!explicitOff && !db.cfg.on){
        db.cfg.on = true;
        if (db.cfg.main === false) db.cfg.main = true;
        db.save(); db.refresh();
      }
      db.layout(); db.refresh();
    }
    const dmOnCk = document.getElementById('dmOn');
    if (dmOnCk) dmOnCk.addEventListener('change', function(){
      try{ localStorage.setItem('bm_dm_off_explicit', dmOnCk.checked ? '0' : '1'); }catch(e){}
      if (window.__bmDmBridge){ setTimeout(() => { window.__bmDmBridge.layout(); }, 30); }
    });
    const lfcDmBtn = document.getElementById('lfcDm');
    if (lfcDmBtn){
      lfcDmBtn.addEventListener('contextmenu', function(e){
        e.preventDefault(); e.stopPropagation();
        const db2 = window.__bmDmBridge;
        if (!db2) return;
        const willOn = !(db2.cfg.on && db2.cfg.main !== false);
        db2.cfg.main = true;
        db2.toggle(willOn);
        try{ localStorage.setItem('bm_dm_off_explicit', willOn ? '0' : '1'); }catch(e){}
        if (window.__bmMain && window.__bmMain.toast) window.__bmMain.toast(willOn ? '弹幕已开启' : '弹幕已关闭', 1600);
      }, true);
    }
  }catch(e){}

  // ================= G 对照（中文译文/外文对照） =================
  const trNoTrMsg = '暂未找到官方/平台中文翻译轨，可尝试在歌词源切换网易云后再点重新拉取';
  const trState = {
    on: false, mode: 'stack', key: '', trans: null, src: '', loading: false, err: '', seq: 0
  };
  try{ trState.on = localStorage.getItem('bm_tr_on') === '1'; }catch(e){}
  try{
    const m = localStorage.getItem('bm_tr_mode') || 'stack';
    if (['stack', 'inline', 'triple'].indexOf(m) >= 0) trState.mode = m;
  }catch(e){}
  window.__bmTrState = trState;

  function trEsc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function trCurKey(){ return (window.__bmMain && window.__bmMain.curKey) || ''; }

  function trApplyBody(){
    document.body.classList.toggle('bm-tr-on', trState.on);
    document.body.classList.remove('bm-tr-mode-stack', 'bm-tr-mode-inline', 'bm-tr-mode-triple');
    if (trState.on) document.body.classList.add('bm-tr-mode-' + trState.mode);
    const b = document.getElementById('lfcTr');
    if (b){ b.classList.toggle('on', trState.on); b.setAttribute('aria-pressed', trState.on ? 'true' : 'false'); }
  }

  // 供 renderLyric 在行内末尾（.ll-wrap 之后、</div> 之前）调用；data-i 与原始 lines 下标严格一致
  window.__bmTrRowHtml = function(i, l){
    if (!trState.on) return '';
    if (trState.key !== trCurKey()) return '';
    if (!trState.trans || i < 0 || i >= trState.trans.length) return '';
    const s = String(trState.trans[i] == null ? '' : trState.trans[i]).trim();
    if (!s) return '';
    const phonOnNow = !!(window.__bmLyrBridge && window.__bmLyrBridge.phonOn);
    let extraPhon = '';
    if (trState.mode === 'triple' && !phonOnNow && l && l.phon){
      extraPhon = '<div class="bm-tr-phon-line">' + trEsc(l.phon) + '</div>';
    }
    const cls = trState.mode === 'inline' ? 'bm-tr-inline' : (trState.mode === 'triple' ? 'bm-tr-triple' : 'bm-tr-stack');
    const bodyHtml = (trState.mode === 'inline' ? '<span class="bm-tr-sep"> ｜ </span>' : '') + trEsc(s);
    return extraPhon + '<div class="bm-lrc-tr ' + cls + '">' + bodyHtml + '</div>';
  };

  let trPopEl = null;
  function trSyncStatus(){
    if (!trPopEl) return;
    const stEl = trPopEl.querySelector('#bmTrStatus');
    const rl = trPopEl.querySelector('#bmTrReload');
    if (rl) rl.disabled = !!trState.loading;
    if (!stEl) return;
    if (!trState.key){ stEl.textContent = '播放歌曲后可拉取对应中文译文。'; return; }
    if (trState.loading){ stEl.textContent = '正在拉取当前歌曲中文译文…'; return; }
    if (trState.err){ stEl.textContent = trState.err; return; }
    if (trState.trans && trState.trans.length){
      stEl.textContent = '已载入 ' + trState.trans.length + ' 行译文' + (trState.src ? (' · 来源：' + trState.src) : '') + (trState.on ? '' : '（勾选上方「显示中文对照」即可显示）');
    } else {
      stEl.textContent = '点击「重新拉取译文」获取当前歌曲的中文对照译文。';
    }
  }

  async function trFetch(key, force){
    key = String(key || trCurKey() || '');
    if (!key){ trSyncStatus(); return; }
    if (trState.key !== key){ trState.key = key; trState.trans = null; trState.err = ''; trState.src = ''; }
    const seq = ++trState.seq;
    trState.loading = true; trState.err = '';
    trSyncStatus();
    let j = null, failed = false;
    try{
      const url = '/api/lyrics_tr/' + encodeURIComponent(key) + (force ? ('?force=1&_=' + Date.now()) : '');
      const r = await fetch(url, { cache: force ? 'no-store' : 'default' });
      if (r.ok) j = await r.json();
      else failed = true;
    }catch(e){ failed = true; }
    if (seq !== trState.seq || key !== trCurKey()) return;
    trState.loading = false;
    const arr = (j && j.ok && Array.isArray(j.trans)) ? j.trans : null;
    const hasAny = !!(arr && arr.some(x => String(x == null ? '' : x).trim()));
    if (hasAny){
      trState.trans = arr.map(x => String(x == null ? '' : x));
      trState.src = String(j.src || '');
      trState.err = '';
    } else {
      trState.trans = null; trState.src = '';
      trState.err = trNoTrMsg;
    }
    trSyncStatus();
    if (window.__bmRefreshLyric){ try{ window.__bmRefreshLyric(); }catch(e){} }
    if (force && window.__bmMain && window.__bmMain.toast){
      window.__bmMain.toast(trState.err ? trState.err : ('已拉取 ' + trState.trans.length + ' 行译文'), 3000);
    }
  }

  function trRefreshNow(){
    if (window.__bmRefreshLyric){ try{ window.__bmRefreshLyric(); }catch(e){} }
  }

  function trSetOn(on){
    trState.on = !!on;
    try{ localStorage.setItem('bm_tr_on', trState.on ? '1' : '0'); }catch(e){}
    if (trState.on && trState.mode === 'triple' && window.__bmLyrBridge){
      try{ if (!window.__bmLyrBridge.phonOn) window.__bmLyrBridge.setPhon(true); }catch(e){}
    }
    trApplyBody();
    const ck = trPopEl && trPopEl.querySelector('#bmTrOn');
    if (ck) ck.checked = trState.on;
    if (trState.on){
      trRefreshNow();
      trFetch(trCurKey(), false);
    } else {
      trRefreshNow();
      trSyncStatus();
    }
  }

  function trSetMode(m){
    if (['stack', 'inline', 'triple'].indexOf(m) < 0) return;
    trState.mode = m;
    try{ localStorage.setItem('bm_tr_mode', m); }catch(e){}
    if (m === 'triple' && trState.on && window.__bmLyrBridge){
      // 三行多行：自动开启注音，保证原词/注音/译文三层同时显示
      try{ if (!window.__bmLyrBridge.phonOn) window.__bmLyrBridge.setPhon(true); }catch(e){}
    }
    trApplyBody();
    if (trPopEl){ trPopEl.querySelectorAll('input[name="bmTrMode"]').forEach(r => { r.checked = (r.value === m); }); }
    trRefreshNow();
    trSyncStatus();
  }
  window.__bmTrSetOn = trSetOn;
  window.__bmTrSetMode = trSetMode;
  window.__bmTrFetch = trFetch;

  function positionTrPop(){
    if (!trPopEl || trPopEl.classList.contains('hidden')) return;
    const btn = document.getElementById('lfcTr');
    const r = btn ? btn.getBoundingClientRect() : { left: window.innerWidth / 2, right: window.innerWidth / 2, top: 120, bottom: 150 };
    const vw = window.innerWidth, vh = window.innerHeight;
    trPopEl.style.left = '0px'; trPopEl.style.top = '0px'; trPopEl.style.maxHeight = '80vh';
    const pr = trPopEl.getBoundingClientRect();
    const w = Math.min(pr.width || 344, vw - 20), h = Math.min(pr.height || 260, vh - 80);
    let left = r.right - w;
    left = Math.max(8, Math.min(Math.max(8, vw - w - 8), left));
    const above = r.top - h - 8;
    let top = (above >= 56) ? above : (r.bottom + 8);
    if (top + h > vh - 8) top = Math.max(56, vh - h - 8);
    trPopEl.style.left = Math.round(left) + 'px';
    trPopEl.style.top = Math.round(top) + 'px';
  }

  function ensureTrPop(){
    if (trPopEl || document.getElementById('bmTrPop')){ trPopEl = trPopEl || document.getElementById('bmTrPop'); return trPopEl; }
    const pop = document.createElement('div');
    pop.id = 'bmTrPop'; pop.className = 'hidden';
    pop.setAttribute('role', 'dialog'); pop.setAttribute('aria-label', '歌词对照设置');
    pop.innerHTML =
      '<div class="bmtr-head"><span>中外歌词对照</span><button type="button" class="bmtr-x" id="bmTrClose" title="关闭">×</button></div>' +
      '<label class="bmtr-on-row"><input type="checkbox" id="bmTrOn"> 显示中文对照</label>' +
      '<div class="bmtr-sec-lb">排版方式</div>' +
      '<div class="bmtr-modes">' +
        '<label><input type="radio" name="bmTrMode" value="stack"> 上下两行</label>' +
        '<label><input type="radio" name="bmTrMode" value="inline"> 并排一行</label>' +
        '<label><input type="radio" name="bmTrMode" value="triple"> 三行多行</label>' +
      '</div>' +
      '<button type="button" class="bmtr-reload" id="bmTrReload">重新拉取译文</button>' +
      '<button type="button" class="bmtr-reload" id="bmTrOrigMain" style="margin-top:6px;background:rgba(91,209,255,.18);border-color:rgba(91,209,255,.45)" title="外语歌（如俄语）匹配成中文翻译时：换成外文原词为主，保留当前准确时间轴，自动显示罗马注音，中文放进对照行">原词+注音为主（中文作对照）</button>' +
      '<button type="button" class="bmtr-reload" id="bmTrOrigUndo" style="margin-top:6px;display:none;background:rgba(255,196,107,.14);border-color:rgba(255,196,107,.4)">恢复之前的歌词</button>' +
      '<div class="bmtr-status" id="bmTrStatus"></div>';
    document.body.appendChild(pop);
    trPopEl = pop;

    pop.querySelector('#bmTrOn').addEventListener('change', function(e){ trSetOn(e.target.checked); });
    pop.querySelectorAll('input[name="bmTrMode"]').forEach(r => {
      r.addEventListener('change', function(){ if (r.checked) trSetMode(r.value); });
    });
    pop.querySelector('#bmTrReload').addEventListener('click', function(e){
      e.stopPropagation();
      // 若用户点重新拉取时开关未开，保持其勾选状态只刷新数据；开关开着则立即更新显示
      trFetch(trCurKey(), true);
    });
    let origTrBusy = false;
    function curSongTitleForTr(){
      try{ const M = window.__bmMain, it = M && M.byKey && M.curKey ? M.byKey.get(M.curKey) : null; if (it && it.title) return String(it.title); }catch(e){}
      try{ const el = document.getElementById('nowTitle'); if (el && el.textContent) return String(el.textContent); }catch(e){}
      return '';
    }
    async function origTrReloadLyric(key){
      // src='auto' 但不传 force：后端 smart_lyric 直接秒回刚写好的 manual_aligned 缓存；M.reloadLyric 会跳过前端 lyricCache（因带 src）
      var M = window.__bmMain;
      if (M && M.reloadLyric) await M.reloadLyric(key, { src: 'auto' });
    }
    pop.querySelector('#bmTrOrigMain').addEventListener('click', async function(e){
      e.stopPropagation();
      if (origTrBusy) return;
      const key = trCurKey();
      if (!key){ toast('先播放一首歌再操作', 2200); return; }
      origTrBusy = true;
      const btn = pop.querySelector('#bmTrOrigMain');
      btn.disabled = true; btn.textContent = '正在搜原词并沿当前时间轴配对…';
      try{
        const r = await fetch('/api/lyrics/orig_tr', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ key: key, title: curSongTitleForTr() }) });
        const j = await r.json();
        if (j && j.ok){
          await origTrReloadLyric(key);
          try{ var _lb0 = document.getElementById('lyricBox'); if (_lb0 && (_lb0.classList.contains('hidden') || _lb0.classList.contains('lyric-text-only-off') || _lb0.classList.contains('pm-lc-host'))){ var _bl = document.getElementById('btnLyric'); if (_bl) _bl.click(); } }catch(e0){}
          try{ if (window.__bmLyrBridge && window.__bmLyrBridge.setPhon) window.__bmLyrBridge.setPhon(true); }catch(err){}
          if (typeof window.__bmTrSetMode === 'function') window.__bmTrSetMode('stack');
          await window.__bmTrFetch(key, false);
          if (typeof window.__bmTrSetOn === 'function') window.__bmTrSetOn(true);
          const u0 = pop.querySelector('#bmTrOrigUndo'); if (u0) u0.style.display = '';
          toast('已切换为外文原词 + 罗马注音为主，中文在对照行显示', 3600);
        } else {
          toast('未能重建原词：' + ((j && j.error) || '未找到合适原词'), 3600);
        }
      }catch(err){
        toast('操作失败：' + (err && err.message || '网络错误'), 3000);
      }finally{
        origTrBusy = false; btn.disabled = false; btn.textContent = '原词+注音为主（中文作对照）';
      }
    });
    pop.querySelector('#bmTrOrigUndo').addEventListener('click', async function(e){
      e.stopPropagation();
      if (origTrBusy) return;
      const key = trCurKey(); if (!key) return;
      origTrBusy = true;
      const btn = pop.querySelector('#bmTrOrigUndo'); btn.disabled = true; btn.textContent = '正在恢复…';
      try{
        const r = await fetch('/api/lyrics/orig_tr', { method:'POST', headers:{'Content-Type':'application/json'}, body: JSON.stringify({ key: key, undo: true }) });
        const j = await r.json();
        if (j && j.ok){
          await origTrReloadLyric(key);
          if (window.__bmTrState){ window.__bmTrState.trans = null; window.__bmTrState.src = ''; }
          if (typeof window.__bmTrSetOn === 'function') window.__bmTrSetOn(false);
          btn.style.display = 'none';
          toast('已恢复之前的歌词', 2500);
        } else { toast('恢复失败：' + ((j && j.error) || '无备份'), 3000); }
      }catch(err){ toast('恢复失败', 2500); }
      finally{ origTrBusy = false; btn.disabled = false; btn.textContent = '恢复之前的歌词'; }
    });
    pop.querySelector('#bmTrClose').addEventListener('click', function(e){ e.stopPropagation(); pop.classList.add('hidden'); });
    pop.addEventListener('click', e => e.stopPropagation());
    pop.addEventListener('pointerdown', e => e.stopPropagation());
    return pop;
  }

  function toggleTrPop(){
    const pop = ensureTrPop();
    const willOpen = pop.classList.contains('hidden');
    if (!willOpen){ pop.classList.add('hidden'); return; }
    // 收起其它底栏分类弹窗避免叠在一起
    const cp = document.getElementById('lyricCatPop'); if (cp) cp.classList.add('hidden');
    pop.classList.remove('hidden');
    pop.querySelector('#bmTrOn').checked = trState.on;
    pop.querySelectorAll('input[name="bmTrMode"]').forEach(r => { r.checked = (r.value === trState.mode); });
    trSyncStatus();
    positionTrPop();
    if (trState.on && !trState.trans && !trState.loading && !trState.err) trFetch(trCurKey(), false);
  }

  trApplyBody();
  const lfcTrBtn = document.getElementById('lfcTr');
  if (lfcTrBtn) lfcTrBtn.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); toggleTrPop(); });
  document.addEventListener('pointerdown', function(e){
    if (trPopEl && !trPopEl.classList.contains('hidden') && !(e.target && e.target.closest && e.target.closest('#bmTrPop, #lfcTr'))) trPopEl.classList.add('hidden');
  });
  document.addEventListener('keydown', function(e){ if (e.key === 'Escape' && trPopEl) trPopEl.classList.add('hidden'); });
  window.addEventListener('resize', positionTrPop);
  // 已开启过「原词+中译」的歌曲加载后自动呈现罗马注音与中文对照（每次换到该曲只自动开一次，不强行改用户后续手动关闭）
  let origTrAutoKey = '';
  setInterval(function(){
    try{
      const k = trCurKey();
      const ld = (window.__bmLyrBridge && window.__bmLyrBridge.lyricObj) ? window.__bmLyrBridge.lyricObj : null;
      const isPair = !!(ld && ld.orig_tr_pair && (window.__bmMain ? window.__bmMain.curKey : k) === (ld.key || (window.__bmMain ? window.__bmMain.curKey : k)));
      if (trPopEl){
        const ub = trPopEl.querySelector('#bmTrOrigUndo');
        if (ub) ub.style.display = isPair ? '' : 'none';
      }
      if (isPair && k && origTrAutoKey !== k){
        origTrAutoKey = k;
        try{ if (window.__bmLyrBridge && window.__bmLyrBridge.setPhon) window.__bmLyrBridge.setPhon(true); }catch(e){}
        if (Array.isArray(ld.trans) && ld.trans.length){
          trState.trans = ld.trans.map(x => String(x == null ? '' : x));
          trState.key = k; trState.src = ld.source_name || '原曲中文对照';
        }
        // 默认上下两行（俄文主行+罗马注音，下方中文对照）；用户可在「对照」面板里自行切换三行多行
        trSetMode('stack');
        if (!trState.on) trSetOn(true);
        else { trApplyBody(); trRefreshNow(); }
      }
    }catch(e){}
  }, 1000);

  // 初始化按当前状态拉取（仅开关开启时），并监听切歌自动按新 key 拉取
  trState.key = trCurKey();
  if (trState.on && trState.key) setTimeout(function(){ trFetch(trState.key, false); }, 600);
  setInterval(function(){
    try{
      const k = trCurKey();
      if (k !== trState.key){
        trState.key = k; trState.trans = null; trState.src = ''; trState.err = '';
        trState.seq++;
        if (trState.on && k) trFetch(k, false);
        else { trSyncStatus(); trRefreshNow(); }
      }
    }catch(e){}
  }, 800);

  // @@BM_V2_JS_END
})();
