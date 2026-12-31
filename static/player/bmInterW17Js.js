
(function(){
  if (window.__bmInterW17Init) return;
  window.__bmInterW17Init = true;
  var VERSION = 'w17-inter-1';

  function $(id){ return document.getElementById(id); }
  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function elem(t){ return (t && t.nodeType === 1) ? t : (t && t.parentElement ? t.parentElement : null); }
  function toast(msg, ms){
    try{
      if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(msg, ms || 2400); return; }
      if (typeof window.toast === 'function'){ window.toast(msg, ms || 2400); return; }
      var el = document.getElementById('toast');
      if (el){ el.textContent = msg; el.classList.add('show'); setTimeout(function(){ el.classList.remove('show'); }, ms || 2400); }
    }catch(e){}
  }
  function stop(e){
    try{ e.preventDefault(); }catch(_e){}
    try{ e.stopPropagation(); }catch(_e2){}
    try{ if (e.stopImmediatePropagation) e.stopImmediatePropagation(); }catch(_e3){}
  }

  /* ======================================================================
     ② 左侧栏「本地歌单」：点名称/整行直接切换并开始播放 + 高亮当前歌单；
        行尾保留独立「管理」按钮进入完整管理页并定位到该歌单。
     ====================================================================== */
  var LPL = (function(){
    var curLpl = '';

    function M(){ return window.__bmMain; }
    function lpLists(){ try{ var l = M() && M().lpLists; return Array.isArray(l) ? l : []; }catch(e){ return []; } }
    function findPl(id){
      if (!id) return null;
      var l = lpLists();
      for (var i = 0; i < l.length; i++){ if (String(l[i] && l[i].id) === String(id)) return l[i]; }
      return null;
    }
    function keysOf(pl){
      var ks = [];
      if (!pl) return ks;
      try{ if (M() && typeof M().registerLocalPlaylistTracks === 'function'){ var rk = M().registerLocalPlaylistTracks(pl); if (rk && rk.length) ks = rk; } }catch(e){}
      if (!ks.length){
        if (Array.isArray(pl.keys) && pl.keys.length) ks = pl.keys.slice();
        else if (Array.isArray(pl.tracks)) ks = pl.tracks.map(function(t){ return typeof t === 'string' ? t : (t && (t.key || t.bvid)); }).filter(Boolean);
      }
      return ks;
    }

    /* 直接切换到该本地歌单并开始播放（与 W9-B 的 ▶ 播放同一套 replaceQueuePlay） */
    function playPl(pl){
      if (!pl){ toast('找不到这个本地歌单'); return false; }
      var M0 = M();
      if (!M0 || typeof M0.replaceQueuePlay !== 'function'){ toast('播放器还在加载，请稍后再试'); return false; }
      var fresh = findPl(pl.id) || pl;
      var keys = keysOf(fresh);
      if (!keys.length){ toast('本地歌单「' + String(fresh.name || '') + '」里还没有可播放的歌曲'); return false; }
      var ok = false;
      try{ ok = M0.replaceQueuePlay(keys, { mode: 'music', lpl: fresh.id }, 0); }catch(e){ ok = false; }
      if (!ok){ toast('本地歌单里的歌曲当前不可播放（可到管理页检查曲目）'); return false; }
      curLpl = String(fresh.id);
      paint();
      try{ toast('已切换到本地歌单「' + String(fresh.name || '') + '」（' + keys.length + ' 首）', 2400); }catch(e2){}
      return true;
    }

    /* 给每行补齐：名称可点样式/角色 + 「管理」按钮 + 当前高亮 */
    function paint(){
      var sec = document.getElementById('bmLocalPlSec');
      if (!sec) return;
      var wraps = qsa('.bm-pl-wrap', sec);
      for (var i = 0; i < wraps.length; i++){
        var w = wraps[i];
        var rep = qs('.bm-pl-rep', w);
        var id = rep ? String(rep.getAttribute('data-bm-rep-id') || '') : '';
        if (!id){
          var mgr0 = qs('.bm-inter-lpl-mgr', w);
          if (mgr0) id = String(mgr0.getAttribute('data-inter-lpl-mgr') || '');
        }
        var nm = qs('.bm-inter-lpl-name', w) || w.firstElementChild;
        if (nm && nm.classList && !nm.classList.contains('bm-inter-lpl-name')){
          nm.classList.add('bm-inter-lpl-name');
          nm.setAttribute('role', 'button');
          if (!nm.getAttribute('tabindex')) nm.setAttribute('tabindex', '0');
          nm.title = '点击直接切换到该本地歌单并开始播放；点「管理」进入完整歌单管理页';
        }
        if (nm && id && nm.getAttribute('data-lpl-id') !== id) nm.setAttribute('data-lpl-id', id);
        var mgr = qs('.bm-inter-lpl-mgr', w);
        if (!mgr && rep && id){
          mgr = document.createElement('button');
          mgr.type = 'button';
          mgr.className = 'bm-inter-lpl-mgr';
          mgr.textContent = '管理';
          mgr.title = '打开完整歌单管理页并选中这个歌单（改名 / 排序 / 加歌 / 删除）';
          w.insertBefore(mgr, rep);
        }
        if (mgr && id && mgr.getAttribute('data-inter-lpl-mgr') !== id) mgr.setAttribute('data-inter-lpl-mgr', id);
        var cur = !!(id && curLpl && String(id) === curLpl);
        if (w.classList.contains('bm-inter-cur') !== cur) w.classList.toggle('bm-inter-cur', cur);
        if (nm){ var ac = cur ? 'true' : 'false'; if (nm.getAttribute('aria-current') !== ac) nm.setAttribute('aria-current', ac); }
      }
    }

    /* 进入完整歌单管理页，切到「本地歌单」并选中指定歌单（保留明确入口） */
    function openMgrFor(id){
      var pop = document.getElementById('plMgrPop');
      var hidden = !pop || pop.classList.contains('hidden');
      if (hidden){
        var btn = document.getElementById('btnPlMgr');
        if (btn) { try{ btn.click(); }catch(e){} }
      }
      var tries = 0;
      (function step(){
        var p = document.getElementById('plMgrPop');
        if (!p || p.classList.contains('hidden')){
          if (tries++ < 8) setTimeout(step, 70);
          return;
        }
        var tab = p.querySelector('[data-plmtab="local"]');
        if (tab && !tab.classList.contains('active')){ try{ tab.click(); }catch(e){} }
        var applied = 0;
        function applySel(){
          var sel = document.getElementById('plmLpSelect');
          if (!sel) return;
          if (sel.value !== id){
            sel.value = id;
            try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e2){}
          }
          applied++;
        }
        setTimeout(applySel, 90);
        setTimeout(applySel, 220);
        setTimeout(applySel, 460);
      })();
    }

    /* 拦截：点名称/整行 → 直接切换播放（先于 W9-B 的旧「打开管理页」监听） */
    window.addEventListener('click', function(e){
      var t = elem(e.target);
      if (!t || !t.closest) return;
      var mgr = t.closest('.bm-inter-lpl-mgr');
      if (mgr){
        stop(e);
        var mid = mgr.getAttribute('data-inter-lpl-mgr') || '';
        if (mid) openMgrFor(mid);
        return;
      }
      var nm = t.closest('.bm-inter-lpl-name');
      if (nm && nm.closest('#bmLocalPlSec')){
        stop(e);
        var id = nm.getAttribute('data-lpl-id') || '';
        var w = nm.closest('.bm-pl-wrap');
        var rep = w && qs('.bm-pl-rep[data-bm-rep-kind="lpl"]', w);
        if (!id && rep) id = rep.getAttribute('data-bm-rep-id') || '';
        var pl = findPl(id);
        if (pl) playPl(pl); else toast('找不到这个本地歌单');
        return;
      }
      /* 完整管理页「本地歌单」里点播放：同步高亮（该路径不经过 replaceQueuePlay） */
      if (t.closest('#plmPaneLocal [data-plml="play"], #plmLpDetail [data-lplplay-idx], #plmLpDetail [data-lpqact="play"]')){
        setTimeout(function(){
          try{
            var sel = document.getElementById('plmLpSelect');
            if (sel && sel.value && findPl(sel.value)){ curLpl = String(sel.value); paint(); }
          }catch(e3){}
        }, 90);
        return;
      }
    }, true);

    /* 键盘：名称是 role=button，Enter/空格触发；并阻止原生「回车刷新页面」抢走 */
    window.addEventListener('keydown', function(e){
      if (!e || (e.key !== 'Enter' && e.key !== ' ' && e.key !== 'Spacebar')) return;
      var t = elem(e.target);
      if (!t || !t.classList || !t.classList.contains('bm-inter-lpl-name')) return;
      stop(e);
      try{ t.click(); }catch(_e){}
    }, true);

    /* 包装 replaceQueuePlay：其他入口（▶ 播放 / 收藏夹 / 播放范围 / 推荐）切换后同步/清除高亮 */
    function hookMain(){
      var M0 = window.__bmMain;
      if (!M0 || typeof M0.replaceQueuePlay !== 'function' || M0.replaceQueuePlay.__bmInterHooked) return;
      var orig = M0.replaceQueuePlay;
      var wrapped = function(keys, ctx, startIdx){
        var r = orig.apply(this, arguments);
        if (r){
          if (ctx && ctx.lpl) curLpl = String(ctx.lpl);
          else if (ctx && (ctx.mode !== undefined || ctx.folder !== undefined)) curLpl = '';
          paint();
        }
        return r;
      };
      wrapped.__bmInterHooked = true;
      try{ M0.replaceQueuePlay = wrapped; }catch(e){ return; }
      try{
        M0.__bmInter = {
          version: VERSION,
          curLpl: function(){ return curLpl; },
          playPl: playPl,
          openMgrFor: openMgrFor,
          paint: paint
        };
      }catch(e2){}
    }

    var sideObs = null;
    function watchSidebar(){
      hookMain();
      paint();
      if (sideObs) return;
      try{
        if (typeof MutationObserver === 'undefined') return;
        var side = document.querySelector('aside.sidebar');
        if (!side) return;
        sideObs = new MutationObserver(function(){
          if (window.__bmInterPaintT) return;
          window.__bmInterPaintT = setTimeout(function(){
            window.__bmInterPaintT = 0;
            try{ hookMain(); paint(); }catch(e){}
          }, 40);
        });
        sideObs.observe(side, { childList: true, subtree: true });
      }catch(e3){}
    }

    function start(){
      watchSidebar();
      [120, 400, 900, 1600, 2600, 4200].forEach(function(t){ setTimeout(function(){ try{ watchSidebar(); }catch(e){} }, t); });
    }
    start();
    setInterval(function(){ try{ hookMain(); paint(); }catch(e){} }, 900);

    return { playPl: playPl, openMgrFor: openMgrFor, paint: paint, curLpl: function(){ return curLpl; }, setCurLpl: function(v){ curLpl = v ? String(v) : ''; paint(); } };
  })();

  /* ======================================================================
     ③ 「加入歌单 ＋」（W9-C 的 data-bm9-plus）：同一按钮第二次点击 → 收起
        说明：W9-C 在 document 捕获阶段调用 onPlusBtn（只会 open 不会 toggle）；
        这里在 window 捕获阶段（更早）识别“同一锚点二次点击”，直接收起并拦截。
     ====================================================================== */
  (function(){
    var anchor = null;
    function popEl(){ return document.getElementById('bmW9AddPop'); }
    function isOpen(){ var p = popEl(); return !!(p && p.classList.contains('open')); }
    function closeIt(){
      try{
        if (window.__bmW9Lists && typeof window.__bmW9Lists.closeAddPop === 'function'){
          window.__bmW9Lists.closeAddPop();
          anchor = null;
          return;
        }
      }catch(e){}
      var p = popEl(); if (p) p.classList.remove('open');
      anchor = null;
    }
    window.addEventListener('click', function(e){
      var t = elem(e.target);
      if (!t || !t.closest) return;
      var btn = t.closest('[data-bm9-plus]');
      if (!btn) return;
      if (isOpen() && anchor === btn){
        stop(e);
        closeIt();
        return;
      }
      /* 交给 W9-C 打开 / 换锚点；事件循环后记录当前锚点，保证下一次点同一按钮能收起 */
      setTimeout(function(){ anchor = isOpen() ? btn : null; }, 0);
      setTimeout(function(){ if (isOpen()) anchor = btn; }, 110);
    }, true);
  })();

  /* ======================================================================
     ④ 全屏弹层宿主迁移：
        原生 requestFullscreen(#fxStage) 后，只有全屏元素内部节点可见/可点。
        把挂在 body 的弹层（W15-E 特效总控 / W16-P ⋯ 更多 / W9-C 加号·排序·列表 /
        歌词工具面板等）搬进当前全屏宿主；退出全屏时还原到原位置。
     ====================================================================== */
  (function(){
    var HOST_IDS = ['bmW15ePanel', 'bmW9AddPop', 'bmW9SfPop', 'bmW9ListPop', 'bmLyricConsolePanel', 'bmSmartLyrPop', 'toast', 'cmToast'];
    var HOST_SELS = ['.bm16-more-panel'];
    var JUST = 0;   // 避免频繁扫描

    function fsHost(){
      try{
        var fe = document.fullscreenElement || document.webkitFullscreenElement;
        if (fe && fe.nodeType === 1 && fe !== document.documentElement && fe !== document.body) return fe;
      }catch(e){}
      return null;
    }
    function bindGuard(el){
      if (!el || el.__bmInterFsGuard) return;
      el.__bmInterFsGuard = true;
      ['click', 'pointerdown', 'mousedown', 'dblclick', 'wheel'].forEach(function(ev){
        el.addEventListener(ev, function(e){ try{ e.stopPropagation(); }catch(_e){} }, false);
      });
    }
    function restore(el){
      var home = el.__bmInterHome, nx = el.__bmInterNext;
      try{
        if (home && home.nodeType === 1 && home !== document.getElementById('fxStage') && home !== document.documentElement){
          if (nx && nx.parentNode === home) home.insertBefore(el, nx);
          else home.appendChild(el);
        } else {
          document.body.appendChild(el);
        }
      }catch(e){ try{ document.body.appendChild(el); }catch(e2){} }
      delete el.__bmInterHome;
      delete el.__bmInterNext;
    }
    function moveToHost(el, host){
      if (!el || el.parentNode === host) return;
      if (!el.__bmInterHome){
        var p = el.parentNode;
        el.__bmInterHome = (p && p.nodeType === 1 && p.id !== 'fxStage') ? p : document.body;
        el.__bmInterNext = (p === el.__bmInterHome) ? el.nextSibling : null;
      }
      try{ host.appendChild(el); }catch(e){ return; }
      bindGuard(el);
    }
    function collect(){
      var els = [];
      for (var i = 0; i < HOST_IDS.length; i++){
        var e = document.getElementById(HOST_IDS[i]);
        if (e) els.push(e);
      }
      for (var j = 0; j < HOST_SELS.length; j++) els = els.concat(qsa(HOST_SELS[j]));
      return els;
    }
    function sync(){
      JUST = 0;
      var host = fsHost();
      var els = collect();
      for (var i = 0; i < els.length; i++){
        var el = els[i];
        if (host){
          if (el.parentNode !== host) moveToHost(el, host);
          else bindGuard(el);
        } else if (el.__bmInterHome || (el.parentNode && el.parentNode.id === 'fxStage')){
          restore(el);
        }
      }
    }
    function schedule(ms){
      if (JUST) return;
      JUST = setTimeout(sync, ms == null ? 60 : ms);
    }
    document.addEventListener('fullscreenchange', function(){ sync(); setTimeout(sync, 120); setTimeout(sync, 420); });
    document.addEventListener('webkitfullscreenchange', function(){ sync(); setTimeout(sync, 120); });
    /* 弹层多在点击后同步/异步挂到 body：点击捕获后延迟扫描一次，立即搬入宿主，避免全屏下第一帧点不到 */
    window.addEventListener('click', function(e){
      var t = elem(e.target);
      if (!t || !t.closest) return;
      if (t.closest('#fxStage, .bm16-more-btn, #bmW15eArtBtn, #bmW15eLookBtn, #bmW15eUkBtn')){ schedule(0); setTimeout(sync, 90); }
    }, true);
    try{
      if (typeof MutationObserver !== 'undefined'){
        new MutationObserver(function(muts){
          for (var i = 0; i < muts.length; i++){
            if (muts[i].addedNodes && muts[i].addedNodes.length){ schedule(20); break; }
            if (muts[i].removedNodes && muts[i].removedNodes.length){ schedule(20); break; }
          }
        }).observe(document.body, { childList: true });
      }
    }catch(e){}
    setInterval(function(){
      try{ if (fsHost() || qsa('.bm-w15e-panel, .bm16-more-panel').length) sync(); }catch(e){}
    }, 650);
    [200, 800, 1800].forEach(function(t){ setTimeout(sync, t); });
    window.__bmInterFsSync = sync;
  })();

  /* ======================================================================
     ⑤ W15-E 全屏特效总控面板：
        (a) 点面板外部关闭（且不把这次点击漏给舞台，避免误触播放/退出）；
        (b) 面板内补齐「毛玻璃模糊度」控制，与旧 #rngFxBgBlur / #rngFxBdBlur 双向同步。
     ====================================================================== */
  (function(){
    function panelOpen(){ var p = document.getElementById('bmW15ePanel'); return !!(p && p.classList.contains('open')); }
    function excluded(t){
      if (!t || !t.closest) return false;
      try{ return !!t.closest('#bmW15ePanel, #bmW15eArtBtn, #bmW15eLookBtn, #bmW15eUkBtn, .bm16-more-panel'); }catch(e){ return false; }
    }
    /* 点面板外部只负责收起面板；不拦截这次点击，点到的其它按钮/舞台照常响应（避免误吞「更多 ⋯」等） */
    window.addEventListener('pointerdown', function(e){
      if (!panelOpen()) return;
      var t = elem(e.target);
      if (!t || !t.closest || excluded(t)) return;
      try{ if (window.__bmW15E && typeof window.__bmW15E.closePanel === 'function') window.__bmW15E.closePanel(); }catch(_e){}
    }, true);

    /* ---------- (b) 毛玻璃模糊度卡片（旧 #fxBlurPop 被 W15-E 隐藏后，统一收进总控面板） ---------- */
    var CARD_ID = 'bmInterBlurCard';
    function ensureBlurCard(){
      var p = document.getElementById('bmW15ePanel');
      if (!p || document.getElementById(CARD_ID)) return;
      var pane = p.querySelector('[data-w15-pane="bg"]') || p.querySelector('[data-w15-pane="stage"]') || p.querySelector('.w15-body');
      if (!pane) return;
      var card = document.createElement('div');
      card.className = 'w15-card';
      card.id = CARD_ID;
      card.innerHTML = ''
        + '<div class="w15-ct">毛玻璃模糊度（全屏背景与衬底）<span class="w15-tag" id="bmInterBlurTag">同步</span></div>'
        + '<div class="w15-row" style="margin-top:0"><span>背景「毛玻璃 MV」模糊</span>'
        +   '<input type="range" id="bmInterRngFxBgBlur" min="0" max="60" step="1" value="16" aria-label="背景毛玻璃模糊">'
        +   '<b id="bmInterValFxBgBlur">16px</b></div>'
        + '<div class="w15-row"><span>衬底「毛玻璃衬底」模糊</span>'
        +   '<input type="range" id="bmInterRngFxBdBlur" min="0" max="48" step="1" value="16" aria-label="衬底毛玻璃模糊">'
        +   '<b id="bmInterValFxBdBlur">16px</b></div>'
        + '<div class="w15-tip">与旧「模糊度」弹窗同一份设置：在「舞台 / 环形」里把舞台背景来源选为「毛玻璃 MV」，或把特效衬底选为「毛玻璃衬底」时立即生效。</div>';
      var tip = pane.querySelector(':scope > .w15-tip');
      if (tip && tip.parentNode === pane) pane.insertBefore(card, tip); else pane.appendChild(card);

      var nBg = document.getElementById('rngFxBgBlur'), nBd = document.getElementById('rngFxBdBlur');
      var sBg = document.getElementById('bmInterRngFxBgBlur'), sBd = document.getElementById('bmInterRngFxBdBlur');
      var vBg = document.getElementById('bmInterValFxBgBlur'), vBd = document.getElementById('bmInterValFxBdBlur');

      function pull(){
        if (nBg && sBg){
          var a = String(nBg.value);
          if (sBg.value !== a) sBg.value = a;
          var ta = Math.round(Number(a) || 0) + 'px';
          if (vBg && vBg.textContent !== ta) vBg.textContent = ta;
        }
        if (nBd && sBd){
          var b = String(nBd.value);
          if (sBd.value !== b) sBd.value = b;
          var tb = Math.round(Number(b) || 0) + 'px';
          if (vBd && vBd.textContent !== tb) vBd.textContent = tb;
        }
      }
      function pushToNative(nativeEl, val){
        if (!nativeEl) return;
        nativeEl.value = String(val);
        try{ nativeEl.dispatchEvent(new Event('input', { bubbles: true })); }catch(e){}
        try{ nativeEl.dispatchEvent(new Event('change', { bubbles: true })); }catch(e2){}
      }
      if (sBg) sBg.addEventListener('input', function(){ pushToNative(nBg, sBg.value); pull(); });
      if (sBd) sBd.addEventListener('input', function(){ pushToNative(nBd, sBd.value); pull(); });
      if (nBg) nBg.addEventListener('input', pull);
      if (nBd) nBd.addEventListener('input', pull);
      /* 旧弹窗里的预设芯片（清透 4 / 适中 16 …）也要同步到新滑条 */
      document.addEventListener('click', function(e){
        var t = elem(e.target);
        if (!t || !t.closest) return;
        if (t.closest('#fxBlurPop [data-bgblur], #fxBlurPop [data-bdblur]')) setTimeout(pull, 60);
      }, true);
      pull();
      card.__bmInterPull = pull;
    }

    function initPanelHooks(){
      var p = document.getElementById('bmW15ePanel');
      if (!p) return;
      ensureBlurCard();
      if (p.__bmInterHooked) return;
      p.__bmInterHooked = true;
      /* 面板每次打开 / syncPanel 重绘选项后，同步一次模糊度数值与卡片 */
      try{
        if (typeof MutationObserver !== 'undefined'){
          new MutationObserver(function(){
            ensureBlurCard();
            var c = document.getElementById(CARD_ID);
            if (c && c.__bmInterPull) c.__bmInterPull();
          }).observe(p, { attributes: true, attributeFilter: ['class'], childList: true, subtree: true });
        }
      }catch(e){}
      /* 旧按钮/入口打开面板后也保证卡片在 */
      ['bmW15eArtBtn', 'bmW15eLookBtn', 'bmW15eUkBtn'].forEach(function(id){
        var b = document.getElementById(id);
        if (b && !b.__bmInterBlurHooked){
          b.__bmInterBlurHooked = true;
          b.addEventListener('click', function(){ setTimeout(function(){ ensureBlurCard(); var c = document.getElementById(CARD_ID); if (c && c.__bmInterPull) c.__bmInterPull(); }, 50); }, false);
        }
      });
    }
    var tm = setInterval(function(){
      try{
        if (document.getElementById('bmW15ePanel')){ initPanelHooks(); }
      }catch(e){}
    }, 500);
    setTimeout(function(){ try{ initPanelHooks(); }catch(e){} }, 400);
    window.__bmInterBlur = { ensure: ensureBlurCard, clearTimer: function(){ clearInterval(tm); } };
  })();

  /* ======================================================================
     ⑥ 其他二级菜单/展开按钮补漏：侧栏「☰ 分类」勾选浮框 → 点外部 / Esc 收起
        （外观/设置/歌词工具/队列/调音/更多 ⋯ 等已由 W9-F 统一切换 + W16-P 自身钩子覆盖）
     ====================================================================== */
  (function(){
    function fbBox(){ return document.getElementById('recThemeFilterBox'); }
    function closeBox(){
      var box = fbBox(); if (!box || box.classList.contains('hidden')) return false;
      box.classList.add('hidden');
      var fb = document.getElementById('btnRecThemeFilter'); if (fb) fb.classList.remove('on');
      return true;
    }
    window.addEventListener('pointerdown', function(e){
      var box = fbBox(); if (!box || box.classList.contains('hidden')) return;
      var t = elem(e.target);
      if (!t || !t.closest) return;
      if (t.closest('#recThemeFilterBox') || t.closest('#btnRecThemeFilter')) return;
      closeBox();
    }, true);
    window.addEventListener('keydown', function(e){
      if (!e || (e.key !== 'Escape' && e.key !== 'Esc')) return;
      if (closeBox()) stop(e);
    }, true);
  })();

  /* ======================================================================
     ⑦ 歌词工具大面板：下沿收在歌词底栏上方，避免盖住触发按钮（第二次点击收不回去）
        W9-F 的 layoutPanel 让高度取 max(歌词区高, 内容高)，内容高时会盖住底栏；
        这里只在超界时把高度钉到「底栏上沿 - 2px」并开启主体滚动。
     ====================================================================== */
  (function(){
    var PANEL = 'bmLyricConsolePanel';
    function panel(){ return document.getElementById(PANEL); }
    function clearFit(el){
      if (!el) return;
      try{
        if (el.classList.contains('bm-inter-lc-fit')){
          el.classList.remove('bm-inter-lc-fit');
          el.classList.remove('bm-utg-lcscroll');
          el.style.removeProperty('height');
        }
      }catch(e){}
    }
    function fit(){
      var el = panel(); if (!el) return false;
      if (!el.classList.contains('bmlt-on')){ clearFit(el); return false; }
      clearFit(el); return false; /* lt-ui：歌词工具改为居中定高弹层(min(900px,94vw)×min(620px,86vh))，不再按歌词区/底栏收缩 */
      var box = document.getElementById('lyricBox'), foot = document.getElementById('lyricFoot');
      if (!box || !foot) return false;
      var br = box.getBoundingClientRect(), fr = foot.getBoundingClientRect();
      if (!(br.height > 60 && fr.height > 6)) return false;
      var top = parseFloat(el.style.getPropertyValue('--bm-utg-lctop'));
      if (!isFinite(top)) top = el.getBoundingClientRect().top;
      var maxH = Math.round(fr.top - 2 - top);
      if (maxH < 180) return false;
      var curH = el.getBoundingClientRect().height;
      if (curH > maxH + 0.5){
        el.style.setProperty('height', maxH + 'px', 'important');
        el.classList.add('bm-utg-lcscroll');
        el.classList.add('bm-inter-lc-fit');
        return true;
      }
      if (el.classList.contains('bm-inter-lc-fit')){
        var hh = Math.round(el.getBoundingClientRect().height);
        if (Math.abs(hh - maxH) > 1) el.style.setProperty('height', maxH + 'px', 'important');
      }
      return false;
    }
    function attach(){
      var el = panel();
      if (!el || el.__bmInterLcObs) return;
      el.__bmInterLcObs = true;
      try{
        new MutationObserver(function(){
          if (el.classList.contains('bmlt-on')){
            fit();
            [20, 90, 170, 300, 460, 720, 1000].forEach(function(t){ setTimeout(fit, t); });
          } else {
            clearFit(el);
          }
        }).observe(el, { attributes: true, attributeFilter: ['class', 'style'] });
      }catch(e){}
    }
    setInterval(function(){
      try{
        attach();
        var el = panel();
        if (el && el.classList.contains('bmlt-on')) fit();
      }catch(e){}
    }, 420);
    setTimeout(function(){ try{ attach(); fit(); }catch(e){} }, 500);
    window.__bmInterLyricFit = { fit: fit, attach: attach };
  })();

  /* 调试/测试接口 */
  window.__bmInterW17 = {
    version: VERSION,
    lpl: LPL,
    fsSync: function(){ try{ if (window.__bmInterFsSync) window.__bmInterFsSync(); }catch(e){} },
    panelOpen: function(){ var p = document.getElementById('bmW15ePanel'); return !!(p && p.classList.contains('open')); },
    blurCard: function(){ return document.getElementById('bmInterBlurCard'); }
  };
})();
