
(function(){
  /* 幂等守卫：合并进页面 / 被反复注入都只初始化一次 */
  if (window.__bmKwRedoInit) return;
  window.__bmKwRedoInit = true;
  'use strict';

  var TICK_MS = 900;
  var LS_BUILD_HIDDEN = 'bm_kw_build_hidden';
  var LS_GUIDE_SEEN = 'bm_kw_guide_seen_v1';
  var LS_SCOPE_CACHE = 'bm_kw_scope_cache_v1';
  var LS_LAST_SCOPE = 'bm_kw_last_scope_v1';   // 上次选中的歌单播放范围（与本地歌单一样持久记忆）
  var KINDS = ['wallpaper', 'karaoke'];
  var CLEAR_HL_MS = 2600;

  function $(id){ return document.getElementById(id); }
  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function esc(s){
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function toast(msg, ms){
    try{ if (window.__bmMain && window.__bmMain.toast){ window.__bmMain.toast(msg, ms || 2600); return; } }catch(e){}
  }
  function kindLabel(kind){ return kind === 'karaoke' ? 'K歌歌单' : '屏保歌单'; }

  function lsGet(key, def){
    try{
      var raw = localStorage.getItem(key);
      if (raw == null) return def;
      try{ return JSON.parse(raw); }catch(e){ return raw; }
    }catch(e){ return def; }
  }
  function lsSet(key, val){
    try{ localStorage.setItem(key, JSON.stringify(val)); }catch(e){}
  }

  function apiGet(path){
    return fetch(path, { method: 'GET', cache: 'no-store' }).then(function(r){
      return r.json().catch(function(){ return { ok: false, status: r.status }; });
    }).catch(function(){ return { ok: false, network: true }; });
  }
  function apiPost(path, body){
    return fetch(path, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
      cache: 'no-store'
    }).then(function(r){
      return r.json().catch(function(){ return { ok: false, status: r.status }; });
    }).catch(function(){ return { ok: false, network: true }; });
  }

  function mkScope(){ return { items: [], loaded: false, updatedAt: 0 }; }

  var state = {
    bootedAt: Date.now(),
    mounted: false,
    scope: { wallpaper: mkScope(), karaoke: mkScope() },
    overview: null,
    prefs: null,
    buildHidden: false,
    guideSeen: false,
    busy: false,
    extBuilt: false,
    prefSaveTimer: 0,
    savedMode: '',
    restoreCancelled: false,
    restoreTries: 0,
    lastRestoreClick: 0,
    hlTimer: 0,
    lastScope: '',
    timer: 0
  };

  /* ============================================================
   * 一、两个歌单的本地永久缓存（与本地歌单同一套：后端 JSON + localStorage 兜底）
   * ============================================================ */
  function loadScopeLocal(){
    var d = lsGet(LS_SCOPE_CACHE, null);
    if (!d || typeof d !== 'object') return;
    KINDS.forEach(function(kind){
      var src = d[kind];
      if (src && Array.isArray(src.items) && src.items.length){
        state.scope[kind].items = src.items;
        state.scope[kind].loaded = true;
        state.scope[kind].updatedAt = Number(src.updatedAt) || 0;
      }
    });
  }
  function persistScopeLocal(){
    var out = {};
    KINDS.forEach(function(kind){
      var s = state.scope[kind];
      out[kind] = { updatedAt: s.updatedAt || Date.now(), items: s.items || [] };
    });
    lsSet(LS_SCOPE_CACHE, out);
  }

  function refreshScope(kinds){
    var list = (kinds && kinds.length) ? kinds : KINDS.slice();
    return Promise.all(list.map(function(kind){
      return apiPost('/api/playmodes/playlist', { kind: kind }).then(function(r){
        if (r && r.ok && Array.isArray(r.items)){
          var sc = state.scope[kind];
          sc.items = r.items;
          sc.loaded = true;
          sc.updatedAt = Number(r.updated_at) ? Math.round(Number(r.updated_at) * 1000) : Date.now();
          if (r.kw_prefs && typeof r.kw_prefs === 'object') state.prefs = r.kw_prefs;
        }
      }).catch(function(){});
    })).then(function(){
      persistScopeLocal();
      applyScopeCounts();
      syncPrefsToCard();
    });
  }

  function applyScopeCounts(){
    var ck = $('cntPmKara'), cw = $('cntPmWall');
    if (ck && state.scope.karaoke.loaded){
      var tk = String(state.scope.karaoke.items.length);
      if (ck.textContent !== tk) ck.textContent = tk;
    }
    if (cw && state.scope.wallpaper.loaded){
      var tw = String(state.scope.wallpaper.items.length);
      if (cw.textContent !== tw) cw.textContent = tw;
    }
  }

  /* 把持久化歌单条目整理成播放器队列可用对象（与原生 __bmPmScopeGetItems 行为一致） */
  function normalizeScopeItems(kind, items){
    var M = window.__bmMain;
    if (!M || !M.byKey) return [];
    var out = [];
    (items || []).forEach(function(it){
      if (!it || typeof it !== 'object') return;
      var key = String(it.key || it.bvid || '');
      if (!key) return;
      var bvid = String(it.bvid || key);
      var ex = M.byKey.get(key) || {};
      var merged = Object.assign({}, ex, it, {
        key: key, bvid: bvid, type: it.type || 2, valid: it.valid !== false,
        cover: it.cover || it.pic || ex.cover || '', pic: it.pic || it.cover || ex.pic || '',
        duration: Number(it.duration) || Number(ex.duration) || 0
      });
      if (it.orig_audio_url || it.accomp_audio_url || it._karaMeta){
        var delay = Number(it.delay_offset_sec);
        if (!isFinite(delay)) delay = 3.5;
        merged._karaMeta = {
          delay: Math.max(0, Math.min(8, delay)),
          origUrl: String(it.orig_audio_url || ''),
          accUrl: String(it.accomp_audio_url || ''),
          accompKind: String(it.accomp_kind || ''),
          title: merged.title, bvid: bvid
        };
        window.__pmKaraMeta = window.__pmKaraMeta || {};
        window.__pmKaraMeta[key] = merged._karaMeta;
      }
      try{ M.byKey.set(key, merged); }catch(e){}
      out.push(merged);
    });
    return out;
  }

  /* 接管播放范围读取：优先用我们持久化/实时同步的列表（与本地歌单同一份数据），失败回退原生缓存 */
  var origGetScope = (typeof window.__bmPmScopeGetItems === 'function') ? window.__bmPmScopeGetItems : null;
  window.__bmPmScopeGetItems = function(viewMode){
    var kind = viewMode === 'pmkara' ? 'karaoke' : 'wallpaper';
    var sc = state.scope[kind];
    if (sc && sc.loaded){
      return normalizeScopeItems(kind, sc.items);
    }
    if (origGetScope){
      try{ return origGetScope(viewMode) || []; }catch(e){ return []; }
    }
    return [];
  };

  /* ============================================================
   * 二、布局：隐藏 W3 左栏挂件 / 恢复原入口 / 迁移精选按钮 / 隐去开关
   * ============================================================ */
  function hideW3Section(){
    var sec = $('kwManageSec');
    if (!sec) return;
    /* 标记折叠让 W3 不再为「展开状态」轮询概览；DOM 留着避免 W3 巡检反复重建 */
    if (!sec.classList.contains('folded')) sec.classList.add('folded');
    var t = sec.querySelector('button.side-title');
    if (t && t.getAttribute('aria-expanded') !== 'false') t.setAttribute('aria-expanded', 'false');
  }

  function ensureBuildDock(){
    var row = $('pmScopeToolRow');
    var dock = $('bmW2BuildDock');
    if (!row || !dock) return;
    if (dock.previousElementSibling !== row){
      try{ row.insertAdjacentElement('afterend', dock); }catch(e){ try{ row.parentNode.insertBefore(dock, row.nextSibling); }catch(e2){} }
    }
    if (!$('kwBuildHideBtn')){
      var hb = document.createElement('button');
      hb.type = 'button';
      hb.id = 'kwBuildHideBtn';
      hb.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        setBuildHidden(!state.buildHidden, false);
      });
      dock.appendChild(hb);
    }
    applyBuildHiddenUi();
  }

  function applyBuildHiddenUi(){
    var body = document.body;
    if (!body) return;
    if (body.classList.contains('kw-build-hidden') !== !!state.buildHidden) body.classList.toggle('kw-build-hidden', !!state.buildHidden);
    var hb = $('kwBuildHideBtn');
    if (hb){
      var txt = state.buildHidden ? '＋ 精选' : '✕ 隐去';
      if (hb.textContent !== txt) hb.textContent = txt;
      var tip = state.buildHidden
        ? '恢复显示「一键精选生成」按钮（默认隐藏在这里，不占地方）'
        : '隐去「一键精选生成」按钮（以后可在同一位置点「＋ 精选」恢复显示）';
      if (hb.title !== tip) hb.title = tip;
      hb.setAttribute('aria-pressed', state.buildHidden ? 'true' : 'false');
    }
    var bb = $('pmBuildBtn');
    if (bb){
      var btip = '首次使用可点一次：自动按喜好挑屏保歌单与硬字幕 K歌歌单并预存本地音频；以后歌不够可在大界面里点「自动新增 N 首」';
      if (bb.title !== btip) bb.title = btip;
    }
  }

  function setBuildHidden(hidden, silent){
    state.buildHidden = !!hidden;
    lsSet(LS_BUILD_HIDDEN, state.buildHidden ? '1' : '0');
    applyBuildHiddenUi();
    if (!silent) toast(state.buildHidden ? '已隐去「一键精选生成」按钮（点「＋ 精选」可恢复）' : '已恢复显示「一键精选生成」按钮', 2200);
  }

  /* ============================================================
   * 三、点选歌单切换大屏显示逻辑（屏保/默认不显示歌词，K歌显示 K歌大字）
   * ============================================================ */
  function activeScope(){
    var b = qs('#modeList .mode-btn.active');
    return b ? String(b.getAttribute('data-mode') || '') : '';
  }
  function applyDisplayMode(force){
    var mode = activeScope();
    if (!force && mode === state.lastScope) return;
    state.lastScope = mode;
    var body = document.body;
    if (!body) return;
    var wall = (mode === 'pmwall');
    var kara = (mode === 'pmkara');
    if (body.classList.contains('kw-big-wall') !== wall) body.classList.toggle('kw-big-wall', wall);
    if (body.classList.contains('kw-big-kara') !== kara) body.classList.toggle('kw-big-kara', kara);
  }

  /* ============================================================
   * 四、选中记忆：与本地歌单一样记住上次选中的播放范围（pmkara / pmwall），刷新后恢复
   * ============================================================ */
  function maybeRestoreScope(){
    if (state.restoreCancelled || !state.savedMode) return;
    if (Date.now() - state.bootedAt > 30000){ state.restoreCancelled = true; return; }
    var btn = qs('#modeList .mode-btn[data-mode="' + state.savedMode + '"]');
    if (!btn) return;
    if (btn.classList.contains('active')) return;
    if (state.restoreTries >= 8) return;
    if (Date.now() - (state.lastRestoreClick || 0) < 700) return;
    /* 曲库异步载入完成后原生 restoreSavedState 会把非内置播放范围重置为 music，
       这里持续跟随恢复（用户手动点其它范围时 restoreCancelled 会终止重试） */
    state.restoreTries++;
    state.lastRestoreClick = Date.now();
    try{ btn.click(); }catch(e){}
    setTimeout(function(){ applyDisplayMode(true); }, 30);
  }

  /* ============================================================
   * 五、原大界面（#pmScopeMgrModal）扩展卡片：自动新增 N 首 / 子集自动同步 / 数量与来源
   * ============================================================ */
  function modalKind(){
    var k = $('pmTabKara');
    if (k && k.classList.contains('active')) return 'karaoke';
    var w = $('pmTabWall');
    if (w && w.classList.contains('active')) return 'wallpaper';
    return 'wallpaper';
  }

  function extCardHtml(){
    return ''
      + '<div class="kwx-card" id="kwxExtCard">'
      +   '<div class="kwx-title"><span>🧩 永久歌单 · 自动新增（只追加，不覆盖现有条目）</span><span class="kwx-sub">与本地歌单同一套本地永久保存</span></div>'
      +   '<div class="kwx-note">这两个歌单像本地歌单一样<b>永久保存在本地</b>，不会每次刷新一批，以后可直接从列表里挑。只有点「自动新增」或「重新生成」才会改动列表；「重新生成」会重挑整表，平时补歌请用「自动新增」。</div>'
      +   '<div class="kwx-row">'
      +     '<label class="kwx-lab">新增数量 <input type="number" id="kwxCount" class="kwx-num" min="1" max="60" step="1" value="8"> 首</label>'
      +     '<label class="kwx-lab" title="勾选后会额外按你的听歌习惯从全网搜索新歌（较慢，需联网）"><input type="checkbox" id="kwxNet"> 允许从全网按听歌习惯筛（较慢）</label>'
      +   '</div>'
      +   '<div class="kwx-row">'
      +     '<button type="button" class="pmm-btn primary" id="kwxAutoAdd" title="按下方勾选的来源范围与你的听歌喜好，筛选新歌追加进当前歌单；不会清空或替换已有歌曲">＋ 自动新增 N 首</button>'
      +     '<button type="button" class="pmm-btn blue" id="kwxOneClick" title="从收藏夹 / 播放列表 / 稍后再看按喜好快速挑一批（只追加不覆盖）">🧭 从收藏夹/歌单/稍后再看挑 24 首</button>'
      +   '</div>'
      +   '<div class="kwx-msg" id="kwxMsg" role="status" aria-live="polite"></div>'
      +   '<div class="kwx-row kwx-sub">'
      +     '<label class="kwx-lab" title="K歌歌单是屏保歌单的子集：屏保加歌时，带歌词 / 内嵌字幕证据的会自动同步进 K歌歌单"><input type="checkbox" id="kwxMirror" checked> 屏保歌单加歌时，自动把有歌词 / 内嵌字幕的同步进 K歌歌单</label>'
      +   '</div>'
      +   '<div class="kwx-row kwx-sub">'
      +     '<label class="kwx-lab">K歌自动新增默认数量 <input type="number" id="kwxKaraN" class="kwx-num" min="1" max="60" step="1" value="6"> 首</label>'
      +     '<span class="kwx-hint">来源范围＝下方「自动生成的来源范围」勾选（收藏夹 / 播放列表 / 稍后再看 / 喜好联想）；勾选上方「允许全网」会按听歌习惯从全网筛新歌再加入。K歌歌单的歌都适合屏保，但屏保歌单不一定都适合K歌。</span>'
      +   '</div>'
      + '</div>';
  }

  function ensureModalExt(){
    var box = $('pmScopeMgrModal');
    if (!box){ state.extBuilt = false; return; }
    if ($('kwxExtCard')){ state.extBuilt = true; syncPrefsToCard(); return; }
    var body = qs('.pm-mgr-body', box);
    if (!body) return;
    var wrap = document.createElement('div');
    wrap.innerHTML = extCardHtml();
    var card = wrap.firstElementChild;
    /* 插到「自动生成的来源范围」卡片之后（来源勾选就在它上方，自动新增按钮紧跟其后） */
    var srcGrid = $('pmSrcGrid');
    var srcCard = srcGrid ? srcGrid.closest('.pmm-card') : null;
    if (srcCard && srcCard.parentNode === body) srcCard.insertAdjacentElement('afterend', card);
    else body.insertBefore(card, body.firstChild);

    var autoBtn = $('kwxAutoAdd', card);
    if (autoBtn) autoBtn.addEventListener('click', function(e){ e.preventDefault(); onAutoAdd(0); });
    var oneBtn = $('kwxOneClick', card);
    if (oneBtn) oneBtn.addEventListener('click', function(e){ e.preventDefault(); onAutoAdd(24); });
    var mirror = $('kwxMirror', card);
    if (mirror) mirror.addEventListener('change', function(){ savePrefsFromCard(); });
    var karaN = $('kwxKaraN', card);
    if (karaN) karaN.addEventListener('change', function(){ savePrefsFromCard(); });
    var cnt = $('kwxCount', card);
    if (cnt) cnt.addEventListener('change', function(){ savePrefsFromCard(); });
    state.extBuilt = true;
    syncPrefsToCard();
  }

  function extMsg(text, ok){
    var el = $('kwxMsg');
    if (!el) return;
    el.textContent = text || '';
    var isErr = (ok === false);
    if (el.classList.contains('err') !== isErr) el.classList.toggle('err', isErr);
  }

  function syncPrefsToCard(){
    var p = state.prefs || {};
    var mirror = $('kwxMirror');
    if (mirror && document.activeElement !== mirror) mirror.checked = (p.auto_mirror_kara !== false);
    var karaN = $('kwxKaraN');
    if (karaN && document.activeElement !== karaN){
      var kn = Number(p.kara_auto_count) || 6;
      if (String(kn) !== karaN.value) karaN.value = String(kn);
    }
    var cnt = $('kwxCount');
    if (cnt && document.activeElement !== cnt){
      var want = (modalKind() === 'karaoke') ? (Number(p.kara_auto_count) || 6) : (Number(p.wall_auto_count) || 8);
      if (String(want) !== cnt.value) cnt.value = String(want);
    }
    var net = $('kwxNet');
    if (net && document.activeElement !== net && state.prefs){
      var wantNet = !!p.kara_auto_network;
      if (net.checked !== wantNet) net.checked = wantNet;
    }
    var autoBtn = $('kwxAutoAdd');
    if (autoBtn && !state.busy){
      var nShow = Math.max(1, Math.min(60, parseInt((cnt && cnt.value) || '8', 10) || 8));
      var label = '＋ 自动新增 ' + nShow + ' 首';
      if (autoBtn.textContent !== label) autoBtn.textContent = label;
    }
  }

  function savePrefsFromCard(){
    var mirror = $('kwxMirror'), karaN = $('kwxKaraN'), cnt = $('kwxCount'), net = $('kwxNet');
    var kind = modalKind();
    var patch = {
      auto_mirror_kara: mirror ? !!mirror.checked : true,
      kara_auto_count: Math.max(1, Math.min(60, parseInt((karaN && karaN.value) || '6', 10) || 6)),
      kara_auto_network: net ? !!net.checked : false
    };
    var curN = Math.max(1, Math.min(60, parseInt((cnt && cnt.value) || '8', 10) || 8));
    if (kind === 'karaoke') patch.kara_auto_count = curN; else patch.wall_auto_count = curN;
    state.prefs = Object.assign({}, state.prefs || {}, patch);
    clearTimeout(state.prefSaveTimer);
    state.prefSaveTimer = setTimeout(function(){
      apiPost('/api/playmodes/edit', { kind: 'wallpaper', action: 'set_prefs', prefs: patch }).then(function(r){
        if (r && r.ok && r.kw_prefs) state.prefs = r.kw_prefs;
      });
    }, 160);
  }

  function reopenModal(kind){
    var id = kind === 'karaoke' ? 'pmBtnMgrKara' : 'pmBtnMgrWall';
    var b = $(id);
    if (b){ try{ b.click(); }catch(e){} }
  }

  function onAutoAdd(fixedCount){
    if (state.busy) return;
    var kind = modalKind();
    var label = kindLabel(kind);
    var cntEl = $('kwxCount');
    var n = (fixedCount && fixedCount > 0) ? fixedCount : (parseInt((cntEl && cntEl.value) || '8', 10) || 8);
    n = Math.max(1, Math.min(60, n));
    var netEl = $('kwxNet');
    var net = !!(netEl && netEl.checked);
    var btn = $('kwxAutoAdd');
    state.busy = true;
    if (btn){ btn.disabled = true; }
    extMsg('正在按你的喜好与来源范围挑选新歌并追加到「' + label + '」（只新增，不会覆盖现有歌单）' + (net ? '，含全网筛选会稍慢…' : '…'), true);
    if (cntEl && 'value' in cntEl) savePrefsFromCard();
    apiPost('/api/playmodes/edit', { kind: kind, action: 'auto_add', count: n, network: net }).then(function(r){
      state.busy = false;
      if (btn){ btn.disabled = false; }
      if (r && r.ok){
        var added = Number(r.added || 0) || 0;
        var msg = String(r.msg || '');
        if (!msg) msg = added ? ('已新增 ' + added + ' 首到「' + label + '」（现有歌单全部保留）') : '没有筛到新的合适歌曲（现有歌单保持不变）';
        if (r.mirrored_kara) msg += '；已同步 ' + Number(r.mirrored_kara) + ' 首带歌词/内嵌字幕的进 K歌歌单';
        extMsg(msg + ' · 已永久保存到本地，可在下方列表继续挑', true);
        refreshScope().then(function(){ reopenModal(kind); });
      } else {
        extMsg('自动新增失败：' + String((r && (r.error || (r.network ? '网络错误' : '未知错误'))) || '未知错误') + '（若后台尚未更新/重启，重启应用后生效）', false);
      }
    });
  }

  /* ============================================================
   * 六、首次使用一次性引导（仅新用户：两个歌单都不存在时）
   * ============================================================ */
  function markGuideSeen(){
    state.guideSeen = true;
    lsSet(LS_GUIDE_SEEN, '1');
  }
  function hideGuide(){
    var g = $('kwRedoGuide');
    if (g && g.parentNode) g.parentNode.removeChild(g);
  }
  function showGuide(){
    if ($('kwRedoGuide')) return true;
    var g = document.createElement('div');
    g.id = 'kwRedoGuide';
    g.className = 'on';
    g.setAttribute('role', 'dialog');
    g.setAttribute('aria-label', '首次使用引导：挑选屏保 / K歌歌单');
    g.innerHTML = ''
      + '<div class="kwg-card">'
      +   '<button type="button" class="kwg-x" id="kwgX" title="关闭">×</button>'
      +   '<div class="kwg-title">🎬 首次使用：一键挑选「屏保歌单」与「K歌歌单」</div>'
      +   '<div class="kwg-body">'
      +     '<p>这两个歌单本质上是<b>「带特殊功能的本地歌单」</b>：和本地歌单一样<b>永久保存在本地</b>，以后 K歌 / 放屏保时直接从里面挑，<b>不会每次随机刷新覆盖</b>。</p>'
      +     '<p>点下面按钮会打开歌单管理大界面：先看「来源范围」（收藏夹 / 播放列表 / 稍后再看 / 喜好联想），再点<b>「自动新增 N 首」</b>按你的听歌习惯筛一批适合屏保的；其中带歌词 / 内嵌字幕的会<b>自动同步进 K歌歌单</b>。以后歌不够随时可再点自动新增。</p>'
      +   '</div>'
      +   '<div class="kwg-acts">'
      +     '<button type="button" class="kwg-btn primary" id="kwgGo">去挑选（打开歌单管理大界面）</button>'
      +     '<button type="button" class="kwg-btn" id="kwgLater">以后再说</button>'
      +   '</div>'
      +   '<div class="kwg-tip">仅首次使用提示一次，之后不再弹出</div>'
      + '</div>';
    document.body.appendChild(g);
    g.addEventListener('click', function(e){
      if (e.target === g){ markGuideSeen(); hideGuide(); return; }
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#kwgX') || t.closest('#kwgLater')){ markGuideSeen(); hideGuide(); return; }
      if (t.closest('#kwgGo')){
        markGuideSeen(); hideGuide();
        var b = $('pmBtnMgrWall') || $('pmBtnMgrKara');
        if (b){ try{ b.click(); }catch(e2){} }
        setTimeout(function(){
          ensureModalExt();
          var card = $('kwxExtCard');
          if (card){ card.classList.add('kwx-hl'); clearTimeout(state.hlTimer); state.hlTimer = setTimeout(function(){ try{ card.classList.remove('kwx-hl'); }catch(e3){} }, CLEAR_HL_MS); }
        }, 60);
        return;
      }
    }, false);
    return true;
  }
  function checkFirstRun(){
    if (state.guideSeen) return;
    var d = state.overview;
    if (!d) return;
    var w = d.wall_playlist || {}, k = d.kara_playlist || {};
    var wc = Number(w.count || 0) || 0, kc = Number(k.count || 0) || 0;
    /* 已有歌单文件或已有歌（老用户）就不打扰 */
    if (w.exists || k.exists || wc > 0 || kc > 0){ return; }
    showGuide();
  }

  /* ============================================================
   * 七、概览读取（只读 GET）：prefs + 首次引导判定 + 数量
   * ============================================================ */
  function refreshOverview(){
    return apiGet('/api/playmodes/overview').then(function(d){
      if (!d || d.ok === false) return d;
      state.overview = d;
      if (d.kw_prefs && typeof d.kw_prefs === 'object') state.prefs = d.kw_prefs;
      syncPrefsToCard();
      checkFirstRun();
      return d;
    });
  }

  /* ============================================================
   * 八、事件：点歌单切换显示逻辑 / 点管理入口后注入扩展卡片 / 选范围后刷新列表
   * ============================================================ */
  function bindGlobalEvents(){
    if (window.__bmKwRedoEvBound) return;
    window.__bmKwRedoEvBound = true;

    document.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      /* 点「K歌歌单 / 屏保歌单」行：立刻切换大屏显示逻辑，并刷新该歌单最新列表 */
      var mb = t.closest('#modeList .mode-btn');
      if (mb){
        var dm = String(mb.getAttribute('data-mode') || '');
        if (dm === 'pmkara' || dm === 'pmwall'){
          /* 选中记录统一走本地持久保存（不依赖原生 state 的 mode 字段，后者刷新时会被重置） */
          if (lsGet(LS_LAST_SCOPE, '') !== dm) lsSet(LS_LAST_SCOPE, dm);
          setTimeout(applyDisplayMode, 0);
          var kind = dm === 'pmkara' ? 'karaoke' : 'wallpaper';
          setTimeout(function(){ refreshScope([kind]); }, 60);
        } else {
          try{ localStorage.removeItem(LS_LAST_SCOPE); }catch(e0){}
          if (state.savedMode) state.restoreCancelled = true;
        }
        return;
      }
      /* 原「加歌/管理」入口每次点击都会打开/重开大界面；随后确保扩展卡片注入 */
      var mgr = t.closest('#pmBtnMgrKara, #pmBtnMgrWall');
      if (mgr){
        setTimeout(function(){ ensureModalExt(); syncPrefsToCard(); }, 30);
        return;
      }
      /* 大界面 Tab 切换：同步数量输入框默认值 */
      if (t.closest('#pmTabKara, #pmTabWall')){
        setTimeout(function(){ ensureModalExt(); syncPrefsToCard(); }, 30);
        return;
      }
      /* 大界面里的原生编辑按钮（加入/移除/上下移/清空/补产等）：稍后刷新我们的持久化缓存 */
      if (t.closest('#pmScopeMgrModal .pmm-btn, #pmScopeMgrModal .pmm-ab')){
        if (!t.closest('#kwxExtCard')) setTimeout(function(){ refreshScope(); }, 700);
        return;
      }
    }, true);

    /* 大界面内输入框修改数量后记住默认数量 */
    document.addEventListener('change', function(e){
      var t = e.target;
      if (!t || !t.id) return;
      if (t.id === 'kwxCount' || t.id === 'kwxMirror' || t.id === 'kwxKaraN' || t.id === 'kwxNet'){
        if (t.id === 'kwxNet'){ state.prefs = Object.assign({}, state.prefs || {}, { kara_auto_network: !!t.checked }); }
        savePrefsFromCard();
      }
    }, true);
  }

  /* ============================================================
   * 九、轻量巡检（900ms，无变化不写 DOM；无逐帧循环）
   * ============================================================ */
  function reconcile(){
    try{
      hideW3Section();
      ensureBuildDock();
      ensureModalExt();
      applyDisplayMode(false);
      maybeRestoreScope();
      applyScopeCounts();
    }catch(e){}
  }

  function boot(){
    /* 读取本地持久化偏好与歌单缓存 */
    var bh = lsGet(LS_BUILD_HIDDEN, '0');
    state.buildHidden = (bh === '1' || bh === true || bh === 'true');
    state.guideSeen = (lsGet(LS_GUIDE_SEEN, '0') === '1');
    var lastScope = lsGet(LS_LAST_SCOPE, '');
    if (lastScope === 'pmkara' || lastScope === 'pmwall'){
      state.savedMode = lastScope;
    } else {
      try{
        var sm = JSON.parse(localStorage.getItem('bm_mode'));
        if (sm === 'pmkara' || sm === 'pmwall') state.savedMode = sm;
      }catch(e){
        try{ var raw = localStorage.getItem('bm_mode'); if (raw === 'pmkara' || raw === 'pmwall') state.savedMode = raw; }catch(e2){}
      }
    }
    loadScopeLocal();
    bindGlobalEvents();
    reconcile();
    refreshOverview();
    refreshScope();
    if (!state.timer) state.timer = setInterval(reconcile, TICK_MS);
  }

  /* ============================================================
   * 十、对外 API（调试 / 测试 / 其它片段衔接）
   * ============================================================ */
  window.__bmKwRedo = {
    version: '1.0',
    tickMs: TICK_MS,
    refreshOverview: refreshOverview,
    refreshScope: refreshScope,
    openManager: function(kind){
      var b = $(kind === 'karaoke' ? 'pmBtnMgrKara' : 'pmBtnMgrWall');
      if (b){ try{ b.click(); }catch(e){} }
      return !!b;
    },
    autoAdd: onAutoAdd,
    setBuildHidden: setBuildHidden,
    showGuide: showGuide,
    hideGuide: hideGuide,
    state: function(){
      return {
        mounted: state.mounted,
        buildHidden: !!state.buildHidden,
        guideSeen: !!state.guideSeen,
        prefs: state.prefs,
        savedMode: state.savedMode,
        restoreTries: state.restoreTries,
        restoreCancelled: !!state.restoreCancelled,
        lastScope: state.lastScope,
        activeScope: activeScope(),
        bodyBigWall: document.body.classList.contains('kw-big-wall'),
        bodyBigKara: document.body.classList.contains('kw-big-kara'),
        extBuilt: !!$('kwxExtCard'),
        guideVisible: !!$('kwRedoGuide'),
        counters: {
          kara: (state.scope.karaoke.loaded ? state.scope.karaoke.items.length : null),
          wall: (state.scope.wallpaper.loaded ? state.scope.wallpaper.items.length : null)
        }
      };
    }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
