
(function(){
  /* 幂等守卫：合并进页面或被反复注入都只初始化一次 */
  if (window.__bmW3KwInit) return;
  window.__bmW3KwInit = true;
  'use strict';

  /* 性能约束：单一定时巡检 800ms（≤800ms），无变化不写 DOM；无逐帧循环 / 无重特效 */
  var TICK_MS = 800;
  var KW_CHUNK = 10;            // 列表每次仅渲染 10 行，其余由滚动按需追加（懒渲染）
  var KIND_KARA = 'karaoke';
  var KIND_WALL = 'wallpaper';
  var KINDS = [KIND_KARA, KIND_WALL];
  var CLEAR_ARM_MS = 3200;

  function $(id){ return document.getElementById(id); }
  function esc(s){
    return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }
  function setTxt(el, txt){ if (el && el.textContent !== txt) el.textContent = txt; }
  function toast(msg, ms){
    try{ if (window.__bmMain && window.__bmMain.toast){ window.__bmMain.toast(msg, ms || 2400); return; } }catch(e){}
  }
  function kindLabel(kind){ return kind === KIND_KARA ? 'K歌歌单' : '屏保歌单'; }
  function mkKind(){
    return { items: [], count: null, ready: 0, rendered: 0, total: 0, fullLoaded: false, loadingFull: false, touched: false, ovSig: '' };
  }

  var state = {
    mounted: false,
    overviewLoaded: false,
    loading: false,
    activeKind: KIND_KARA,
    kinds: { karaoke: mkKind(), wallpaper: mkKind() },
    job: null,
    jobSig: '',
    lastOverviewAt: 0,
    clearArmedUntil: 0,
    busy: false,
    msg: '',
    msgOk: true,
    timer: 0
  };

  /* ---------------- 网络封装：读 GET；写只走既有 /api/playmodes/edit、/api/playmodes/build ---------------- */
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

  /* ---------------- 数据规整 ---------------- */
  function normalizeItems(list){
    var out = [];
    (list || []).forEach(function(it){
      if (!it || typeof it !== 'object') return;
      var key = String(it.key || it.bvid || '').trim();
      if (!key) return;
      var off = null;
      if (it.offset != null && isFinite(Number(it.offset))) off = Number(it.offset);
      else if (it.delay_offset_sec != null && isFinite(Number(it.delay_offset_sec))) off = Number(it.delay_offset_sec);
      out.push({
        key: key,
        bvid: String(it.bvid || key.split('#')[0]),
        title: String(it.title || it.name || key),
        upper: String(it.upper || it.author || ''),
        duration: Number(it.duration) || 0,
        cover: String(it.cover || it.pic || ''),
        reason: String(it.reason || ''),
        offset: off,
        accomp_kind: String(it.accomp_kind || ''),
        assets_ready: (it.assets_ready === true ? true : (it.assets_ready === false ? false : null))
      });
    });
    return out;
  }

  /* ---------------- 侧栏 DOM ---------------- */
  function buildSection(){
    var sec = document.createElement('section');
    sec.className = 'side-sec kw-sec';
    sec.id = 'kwManageSec';
    sec.setAttribute('data-sec', 'kwm');
    sec.innerHTML = ''
      + '<button class="side-title" type="button" data-fold="kwm" aria-expanded="true" title="展开 / 收起 K歌与屏保歌单管理（只操作本地歌单条目）">'
      +   '<span class="st-l"><svg class="ic caret"><use href="#i-caret"></use></svg><span>🎤 K歌 / ✨ 屏保歌单</span></span>'
      +   '<span class="st-r" id="kwHeadBadge">K 0 · 屏 0</span>'
      + '</button>'
      + '<div class="side-body" id="kwManageBody">'
      +   '<div class="kw-tabs" role="tablist" aria-label="切换要查看的歌单列表（只切列表，不切工作模式）">'
      +     '<button type="button" class="kw-tab on" id="kwTabKara" data-kw-kind="karaoke" role="tab" aria-selected="true" title="只切换下方列表内容为 K歌歌单，不改变工作模式 / 播放范围">🎤 K歌歌单 <b id="kwCntKara">0</b></button>'
      +     '<button type="button" class="kw-tab" id="kwTabWall" data-kw-kind="wallpaper" role="tab" aria-selected="false" title="只切换下方列表内容为 屏保歌单，不改变工作模式 / 播放范围">✨ 屏保歌单 <b id="kwCntWall">0</b></button>'
      +   '</div>'
      +   '<div class="kw-note">本地歌单操作：切换标签<b>只看列表、不改变工作模式 / 字幕开关</b>；加歌 / 移除 / 清空只改本地歌单条目。</div>'
      +   '<div class="kw-ops">'
      +     '<button type="button" class="kw-btn primary" id="kwAddCur" data-kw-op="add" title="把当前正在播放的歌曲加入当前标签对应的歌单">＋ 加当前歌</button>'
      +     '<button type="button" class="kw-btn blue" id="kwRegen" data-kw-op="regen" title="调用后端现有歌单生成接口，按已选来源范围重新挑选当前歌单">🔄 重新生成</button>'
      +     '<button type="button" class="kw-btn danger" id="kwClear" data-kw-op="clear" title="清空当前歌单列表（只清空条目，不删除本地音频文件；需再点一次确认）">🗑 清空</button>'
      +   '</div>'
      +   '<div class="kw-ops">'
      +     '<button type="button" class="kw-btn" id="kwBuild" data-kw-op="build" title="复用左侧「一键精选生成」：自动挑选屏保歌单与 K歌歌单并预产本地原唱/伴奏">🛠 自动精选</button>'
      +     '<button type="button" class="kw-btn" id="kwOpenFull" data-kw-op="full" title="打开完整歌单管理（搜索加歌、联想推荐、来源范围与排序）">📋 完整管理…</button>'
      +     '<span class="kw-job" id="kwJob" title="一键精选后台任务状态">精选任务：读取中…</span>'
      +   '</div>'
      +   '<div class="kw-msg" id="kwMsg" role="status" aria-live="polite"></div>'
      +   '<div class="kw-pane" id="kwPaneKara" data-kw-pane="karaoke">'
      +     '<div class="kw-list" id="kwListKara" role="list" tabindex="0" aria-label="K歌歌单条目"></div>'
      +     '<div class="kw-foot" id="kwFootKara"></div>'
      +   '</div>'
      +   '<div class="kw-pane" id="kwPaneWall" data-kw-pane="wallpaper" hidden>'
      +     '<div class="kw-list" id="kwListWall" role="list" tabindex="0" aria-label="屏保歌单条目"></div>'
      +     '<div class="kw-foot" id="kwFootWall"></div>'
      +   '</div>'
      + '</div>';
    return sec;
  }

  function listEl(kind){ return $(kind === KIND_KARA ? 'kwListKara' : 'kwListWall'); }
  function footEl(kind){ return $(kind === KIND_KARA ? 'kwFootKara' : 'kwFootWall'); }
  function paneEl(kind){ return $(kind === KIND_KARA ? 'kwPaneKara' : 'kwPaneWall'); }

  var boundSec = null;
  function bindSection(sec){
    if (boundSec === sec) return;
    boundSec = sec;
    sec.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      var tab = t.closest('[data-kw-kind]');
      if (tab && sec.contains(tab)){ switchKind(tab.getAttribute('data-kw-kind')); return; }
      var rm = t.closest('[data-kw-remove]');
      if (rm && sec.contains(rm)){ e.preventDefault(); onRemove(rm.getAttribute('data-kw-remove')); return; }
      var op = t.closest('[data-kw-op]');
      if (op && sec.contains(op)){
        e.preventDefault();
        var a = op.getAttribute('data-kw-op');
        if (a === 'add') onAddCur();
        else if (a === 'regen') onRegen();
        else if (a === 'clear') onClearClick();
        else if (a === 'build') onBuild();
        else if (a === 'full') onOpenFull();
        return;
      }
      var ti = t.closest('button.side-title');
      if (ti && sec.contains(ti)){
        // 原生侧栏折叠监听在 aside.sidebar 上，等它切完 folded 类后同步渲染 / 拉取完整列表
        setTimeout(onFoldChanged, 0);
      }
    }, false);
    KINDS.forEach(function(kind){
      var el = listEl(kind);
      if (el && !el.__kwScrollBound){
        el.__kwScrollBound = true;
        el.addEventListener('scroll', function(){
          if (!el.isConnected) return;
          if (el.scrollTop + el.clientHeight >= el.scrollHeight - 24) appendChunk(kind, KW_CHUNK);
        }, { passive: true });
      }
    });
  }

  function isExpanded(){
    var sec = $('kwManageSec');
    return !!(sec && !sec.classList.contains('folded'));
  }

  function mount(){
    if ($('kwManageSec')) { state.mounted = true; bindSection($('kwManageSec')); return true; }
    var side = document.querySelector('aside.sidebar') || document.querySelector('.sidebar');
    if (!side) return false;
    var sec = buildSection();
    var modeSec = side.querySelector('.side-sec[data-sec="mode"]');
    if (modeSec && modeSec.parentNode === side) modeSec.insertAdjacentElement('afterend', sec);
    else {
      var fp = side.querySelector('.side-sec[data-sec="footprint"]');
      if (fp && fp.parentNode === side) side.insertBefore(sec, fp);
      else side.appendChild(sec);
    }
    state.mounted = true;
    bindSection(sec);
    applyActive();
    updateCountsUI();
    KINDS.forEach(function(kind){ updateFoot(kind); });
    if (isExpanded()) loadFull(state.activeKind);
    return true;
  }

  /* ---------------- 懒渲染列表 ---------------- */
  function rowMeta(it, kind){
    var parts = [];
    if (it.upper) parts.push(String(it.upper).slice(0, 14));
    var d = fmtDur(it.duration);
    if (d) parts.push(d);
    if (kind === KIND_KARA){
      if (it.offset != null && isFinite(Number(it.offset))) parts.push('提前 ' + Number(it.offset).toFixed(1) + 's');
      if (it.assets_ready === true) parts.push('本地音频✓');
      else if (it.assets_ready === false) parts.push('伴奏待补产');
      else if (it.accomp_kind && it.accomp_kind !== 'none') parts.push('伴奏已就绪');
      else if (it.accomp_kind === 'none') parts.push('伴奏待补产');
    } else if (it.reason){
      parts.push(String(it.reason).slice(0, 22));
    }
    return parts.join(' · ');
  }
  function fmtDur(sec){
    sec = Math.max(0, Math.round(Number(sec) || 0));
    if (!sec) return '';
    var h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h > 0) return h + ':' + (m < 10 ? '0' : '') + m + ':' + (s < 10 ? '0' : '') + s;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  function rowsHtml(kind, start, end){
    var items = state.kinds[kind].items;
    var html = '';
    for (var i = start; i < end; i++){
      var it = items[i];
      if (!it) continue;
      var key = esc(it.key);
      var title = esc(it.title || it.key);
      var meta = esc(rowMeta(it, kind));
      html += '<div class="kw-row" role="listitem" data-kw-row="' + i + '" data-kw-key="' + key + '">'
        + '<span class="kw-idx">' + (i + 1) + '</span>'
        + '<span class="kw-info"><span class="kw-t" title="' + title + '">' + title + '</span>'
        + '<span class="kw-s">' + (meta || '&nbsp;') + '</span></span>'
        + '<button type="button" class="kw-x" data-kw-remove="' + key + '" title="从歌单移除这首（不删除本地音频文件）">移除</button>'
        + '</div>';
    }
    return html;
  }

  function appendChunk(kind, n){
    var k = state.kinds[kind];
    var el = listEl(kind);
    if (!el) return 0;
    if (!k.items.length){
      if (k.rendered !== 0 || !el.__kwEmptyShown){
        el.innerHTML = '<div class="kw-empty">' + (k.count > 0
          ? ('服务端歌单有 ' + k.count + ' 首，滚动或展开后会按需载入列表。')
          : '歌单现在没有条目。可点「＋ 加当前歌」把正在播放的歌加进来，或点「🛠 自动精选」自动挑选。') + '</div>';
        el.__kwEmptyShown = true;
      }
      k.rendered = 0;
      updateFoot(kind);
      return 0;
    }
    if (k.rendered >= k.items.length){ updateFoot(kind); return 0; }
    var start = k.rendered;
    var end = Math.min(k.items.length, start + Math.max(1, n || KW_CHUNK));
    var html = rowsHtml(kind, start, end);
    if (html){
      el.insertAdjacentHTML('beforeend', html);
      el.__kwEmptyShown = false;
    }
    k.rendered = end;
    updateFoot(kind);
    return end - start;
  }

  function resetRender(kind){
    var k = state.kinds[kind];
    var el = listEl(kind);
    k.rendered = 0;
    if (el){ el.innerHTML = ''; el.__kwEmptyShown = false; el.scrollTop = 0; }
    appendChunk(kind, KW_CHUNK);
    updateFoot(kind);
  }

  function updateFoot(kind){
    var k = state.kinds[kind];
    var el = footEl(kind);
    if (!el) return;
    var cnt = (k.count != null ? k.count : k.items.length);
    var s;
    if (!k.items.length){
      s = cnt > 0 ? ('列表待载入（服务器共 ' + cnt + ' 首）') : '歌单为空';
    } else {
      s = '已渲染 ' + k.rendered + ' / 共 ' + cnt + ' 首';
      if (k.rendered < k.items.length) s += ' · 向下滚动自动加载更多';
      else if (cnt > k.items.length) s += ' · 完整列表展开 / 切换时按需拉取';
    }
    setTxt(el, s);
  }

  function updateCountsUI(){
    var ck = state.kinds[KIND_KARA].count != null ? state.kinds[KIND_KARA].count : state.kinds[KIND_KARA].items.length;
    var cw = state.kinds[KIND_WALL].count != null ? state.kinds[KIND_WALL].count : state.kinds[KIND_WALL].items.length;
    setTxt($('kwCntKara'), String(ck));
    setTxt($('kwCntWall'), String(cw));
    setTxt($('kwHeadBadge'), 'K ' + ck + ' · 屏 ' + cw);
  }

  function applyActive(){
    var kind = state.activeKind;
    ['kwTabKara', 'kwTabWall'].forEach(function(id){
      var b = $(id); if (!b) return;
      var on = b.getAttribute('data-kw-kind') === kind;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      var ap = on ? 'true' : 'false';
      if (b.getAttribute('aria-selected') !== ap) b.setAttribute('aria-selected', ap);
    });
    KINDS.forEach(function(k){
      var p = paneEl(k); if (!p) return;
      var hide = k !== kind;
      if (p.hidden !== hide) p.hidden = hide;
    });
    var add = $('kwAddCur');
    if (add){
      var tip = '把当前正在播放的歌曲加入「' + kindLabel(kind) + '」';
      if (add.title !== tip) add.title = tip;
    }
  }

  function switchKind(kind){
    if (kind !== KIND_KARA && kind !== KIND_WALL) return;
    if (state.activeKind === kind) return;
    /* 只切列表内容：不动 data-pm-mode、不动字幕开关、不改任何后端模式字段 */
    state.activeKind = kind;
    applyActive();
    var k = state.kinds[kind];
    if (!k.fullLoaded && !k.loadingFull) loadFull(kind);
    if (!k.rendered && k.items.length) resetRender(kind);
  }

  function onFoldChanged(){
    if (!isExpanded()) return;
    KINDS.forEach(function(kind){
      var k = state.kinds[kind];
      if (k.items.length && !k.rendered) resetRender(kind);
    });
    var k = state.kinds[state.activeKind];
    if (!k.fullLoaded && !k.loadingFull) loadFull(state.activeKind);
  }

  /* ---------------- 写操作：全部走既有后端接口；绝不碰 mode ---------------- */
  function setMsg(text, ok){
    ok = (ok !== false);
    if (state.msg === text && state.msgOk === ok) return;
    state.msg = text; state.msgOk = ok;
    var el = $('kwMsg');
    if (!el) return;
    el.textContent = text || '';
    el.classList.toggle('err', !ok);
  }

  function setItems(kind, items, opts){
    if (kind !== KIND_KARA && kind !== KIND_WALL) return;
    opts = opts || {};
    var k = state.kinds[kind];
    k.items = normalizeItems(items);
    k.total = k.items.length;
    if (opts.count != null) k.count = Number(opts.count) || 0;
    if (opts.full === true) k.fullLoaded = true;
    if (opts.full === false) k.fullLoaded = false;
    if (opts.touched != null) k.touched = !!opts.touched;
    if (k.count == null) k.count = k.items.length;
    resetRender(kind);
    updateCountsUI();
  }

  function loadFull(kind){
    var k = state.kinds[kind];
    if (!k || k.fullLoaded || k.loadingFull) return;
    k.loadingFull = true;
    apiPost('/api/playmodes/playlist', { kind: kind }).then(function(r){
      k.loadingFull = false;
      if (!r || r.ok === false) return;
      if (Array.isArray(r.items) && r.items.length){
        k.fullLoaded = true;
        k.touched = false;
        k.items = normalizeItems(r.items);
        k.total = k.items.length;
        k.count = r.count != null ? (Number(r.count) || k.items.length) : k.items.length;
        resetRender(kind);
        updateCountsUI();
      }
    });
  }

  function loadOverview(silent){
    if (state.loading) return;
    state.loading = true;
    apiGet('/api/playmodes/overview').then(function(d){
      state.loading = false;
      state.lastOverviewAt = Date.now();
      if (!d || d.ok === false){
        if (!silent) setMsg('读取歌单概览失败：' + String((d && d.error) || '网络错误'), false);
        return;
      }
      state.overviewLoaded = true;
      applyOverview(d, silent);
    });
  }

  function applyOverview(d, silent){
    /* 工作模式只读展示，不写回：overview.mode / bg_auto_gen 由 toolbar 的单一开关控制 */
    renderJob(d.job);
    [{ kind: KIND_WALL, src: d.wall_playlist }, { kind: KIND_KARA, src: d.kara_playlist }].forEach(function(pair){
      var kind = pair.kind, src = pair.src;
      if (!src || typeof src !== 'object') return;
      var k = state.kinds[kind];
      var cnt = Number(src.count);
      if (isFinite(cnt) && cnt >= 0 && k.count !== cnt){ k.count = cnt; }
      if (kind === KIND_KARA && src.ready_count != null) k.ready = Number(src.ready_count) || 0;
      if (Array.isArray(src.items)){
        var sig = kind + '|' + (isFinite(cnt) ? cnt : src.items.length) + '|' + src.items.map(function(x){ return String(x && x.key || ''); }).join(',');
        // 已拉取完整列表或用户本地改过：不让概览的前 8 条覆盖当前列表
        if (!k.fullLoaded && !k.touched && sig !== k.ovSig){
          k.ovSig = sig;
          var keepCount = isFinite(cnt) ? cnt : src.items.length;
          k.items = normalizeItems(src.items);
          k.total = k.items.length;
          k.count = keepCount;
          if (state.mounted) resetRender(kind);
        }
      }
    });
    updateCountsUI();
  }

  function renderJob(job){
    var j = job || {};
    var st = String(j.state || 'idle');
    var pct = Math.round(Number(j.pct) || 0);
    var sig = [st, pct, String(j.stage || ''), String(j.wall_count || ''), String(j.kara_count || ''), String(j.ready_count || '')].join('|');
    if (sig === state.jobSig) return;
    state.jobSig = sig;
    state.job = j;
    var el = $('kwJob');
    if (!el) return;
    var txt, cls = 'kw-job';
    if (st === 'running'){
      txt = '精选任务：' + pct + '% ' + String(j.stage || '进行中');
      cls += ' running';
    } else if (st === 'done'){
      txt = '精选任务：已完成（屏保 ' + (Number(j.wall_count) || 0) + ' · K歌 ' + (Number(j.kara_count) || 0) + '）';
      cls += ' done';
    } else if (st === 'error'){
      txt = '精选任务：失败';
      cls += ' error';
    } else {
      txt = '精选任务：空闲';
    }
    el.textContent = txt;
    el.title = String(j.stage || txt) + (j.message ? ' · ' + String(j.message) : '');
    el.className = cls;
  }

  function currentTrack(){
    var M = window.__bmMain;
    var ck = M && M.curKey;
    if (!ck) return null;
    var it = (M.byKey && M.byKey.get) ? M.byKey.get(ck) : null;
    var title = it && (it.title || it.name) ? String(it.title || it.name) : '';
    if (!title){ var nt = $('nowTitle'); if (nt && nt.textContent && nt.textContent.indexOf('还没有') < 0) title = String(nt.textContent).trim(); }
    var key = String((it && it.key) || ck);
    return {
      key: key,
      bvid: String((it && it.bvid) || key.split('#')[0]),
      title: title || key,
      upper: String((it && (it.upper || it.author)) || ''),
      duration: Number((it && it.duration) || 0) || 0,
      cover: String((it && (it.cover || it.pic)) || '')
    };
  }

  function onAddCur(){
    if (state.busy) return;
    var kind = state.activeKind;
    var label = kindLabel(kind);
    var cur = currentTrack();
    if (!cur){
      setMsg('当前还没有正在播放的歌曲，先播放一首再点「加当前歌」', false);
      toast('请先播放一首歌再点「加当前歌」', 2200);
      return;
    }
    state.busy = true;
    setMsg('正在把《' + String(cur.title).slice(0, 20) + '》加入「' + label + '」…', true);
    apiPost('/api/playmodes/edit', { kind: kind, action: 'add_items', items: [cur] }).then(function(r){
      state.busy = false;
      if (r && r.ok){
        var k = state.kinds[kind];
        k.touched = true;
        var added = false;
        if (Array.isArray(r.items)){
          added = r.added !== 0;
          k.fullLoaded = true;
          k.items = normalizeItems(r.items);
          k.count = k.items.length;
          k.total = k.items.length;
          resetRender(kind);
        } else {
          var exists = k.items.some(function(x){ return String(x.key) === String(cur.key); });
          if (r.added === 0 || exists){
            added = false;
          } else {
            k.items.push(cur);
            k.total = k.items.length;
            k.count = Math.max(0, (k.count != null ? k.count : k.items.length - 1)) + 1;
            updateFoot(kind);
            added = true;
          }
        }
        updateCountsUI();
        if (r.msg) setMsg(String(r.msg), true);
        else if (added) setMsg('已把《' + String(cur.title).slice(0, 20) + '》加入「' + label + '」', true);
        else setMsg('《' + String(cur.title).slice(0, 20) + '》已在「' + label + '」中（未重复添加）', true);
      } else {
        setMsg('加入失败：' + String((r && (r.error || (r.network ? '网络错误' : '未知错误'))) || '未知错误'), false);
      }
    });
  }

  function onRemove(key){
    if (!key) return;
    var kind = state.activeKind;
    var label = kindLabel(kind);
    var k = state.kinds[kind];
    var idx = -1;
    for (var i = 0; i < k.items.length; i++){ if (String(k.items[i].key) === String(key)){ idx = i; break; } }
    var title = idx >= 0 ? String(k.items[idx].title || key) : String(key);
    setMsg('正在从「' + label + '」移除《' + title.slice(0, 20) + '》…', true);
    apiPost('/api/playmodes/edit', { kind: kind, action: 'remove', key: key }).then(function(r){
      if (r && r.ok){
        k.touched = true;
        if (Array.isArray(r.items)){
          k.fullLoaded = true;
          k.items = normalizeItems(r.items);
          k.count = k.items.length;
          k.total = k.items.length;
        } else {
          var before = k.items.length;
          k.items = k.items.filter(function(x){ return String(x.key) !== String(key); });
          k.total = k.items.length;
          if (k.items.length < before) k.count = Math.max(0, (k.count != null ? k.count : before + 1) - 1);
        }
        resetRender(kind);
        updateCountsUI();
        setMsg(r.msg || ('已从「' + label + '」移除《' + title.slice(0, 20) + '》（本地音频文件未删除）'), true);
      } else {
        setMsg('移除失败：' + String((r && (r.error || (r.network ? '网络错误' : '未知错误'))) || '未知错误'), false);
      }
    });
  }

  function updateClearBtn(){
    var b = $('kwClear');
    if (!b) return;
    var armed = !!state.clearArmedUntil && Date.now() < state.clearArmedUntil;
    setTxt(b, armed ? '⚠ 再点一次确认清空' : '🗑 清空');
    if (b.classList.contains('confirm') !== armed) b.classList.toggle('confirm', armed);
    var tip = armed ? '再点一次确认清空当前歌单列表（不删除本地音频文件）' : '清空当前歌单列表（只清空条目，不删除本地音频文件；需再点一次确认）';
    if (b.title !== tip) b.title = tip;
  }
  function disarmClear(silent){
    if (!state.clearArmedUntil) return;
    state.clearArmedUntil = 0;
    updateClearBtn();
    if (silent !== true && state.msgOk) return;
  }
  function onClearClick(){
    var kind = state.activeKind;
    var label = kindLabel(kind);
    if (state.clearArmedUntil && Date.now() < state.clearArmedUntil){
      state.clearArmedUntil = 0;
      updateClearBtn();
      doClear(kind, label);
      return;
    }
    state.clearArmedUntil = Date.now() + CLEAR_ARM_MS;
    updateClearBtn();
    setMsg('再点一次「⚠ 再点一次确认清空」才会清空「' + label + '」列表（只清空条目，不删除本地音频文件）', true);
  }
  function doClear(kind, label){
    setMsg('正在清空「' + label + '」列表…', true);
    apiPost('/api/playmodes/edit', { kind: kind, action: 'clear' }).then(function(r){
      var k = state.kinds[kind];
      if (r && r.ok){
        k.touched = true;
        if (Array.isArray(r.items)){
          k.fullLoaded = true;
          k.items = normalizeItems(r.items);
          k.count = k.items.length;
        } else {
          k.items = [];
          k.count = 0;
        }
        k.total = k.items.length;
        resetRender(kind);
        updateCountsUI();
        setMsg(r.msg || ('「' + label + '」已清空（本地音频文件未删除）'), true);
      } else {
        setMsg('清空失败：' + String((r && (r.error || (r.network ? '网络错误' : '未知错误'))) || '未知错误'), false);
      }
    });
  }

  function onRegen(){
    if (state.busy) return;
    var kind = state.activeKind;
    var label = kindLabel(kind);
    var k = state.kinds[kind];
    var btn = $('kwRegen');
    state.busy = true;
    if (btn){ btn.disabled = true; setTxt(btn, '生成中…'); }
    setMsg('正在重新生成「' + label + '」…（后端按来源范围挑选，可能稍慢，期间可继续听歌）', true);
    apiPost('/api/playmodes/edit', { kind: kind, action: 'regen', count: kind === KIND_KARA ? 16 : 32 }).then(function(r){
      state.busy = false;
      if (btn){ btn.disabled = false; setTxt(btn, '🔄 重新生成'); }
      if (r && r.ok){
        if (Array.isArray(r.items)){
          k.touched = true;
          k.fullLoaded = true;
          k.items = normalizeItems(r.items);
          k.count = k.items.length;
          k.total = k.items.length;
          resetRender(kind);
          updateCountsUI();
        } else {
          // 后端未随响应返回条目（或测试拦截）：刷新概览取最新状态
          k.touched = false;
          k.ovSig = '';
          loadOverview(true);
        }
        setMsg(r.msg || ('「' + label + '」已重新生成'), true);
      } else {
        setMsg('重新生成失败：' + String((r && (r.error || (r.network ? '网络错误' : '未知错误'))) || '未知错误'), false);
      }
    });
  }

  function onBuild(){
    /* 复用现有「一键精选生成」入口（#pmBuildBtn 的监听会打开 #pmBuildPanel 并调用 /api/playmodes/build），不重复实现任务引擎 */
    var b = $('pmBuildBtn');
    if (b && typeof b.click === 'function'){
      try{ b.click(); }catch(e){}
      setMsg('已调用「一键精选生成」：正在自动挑选屏保歌单与 K歌歌单并预产本地音频（进度见上方精选面板与右侧任务状态）', true);
      setTimeout(function(){ loadOverview(true); }, 350);
    } else {
      if (state.busy) return;
      state.busy = true;
      apiPost('/api/playmodes/build', {}).then(function(r){
        state.busy = false;
        setMsg(r && r.ok ? '已启动一键精选生成任务' : ('启动失败：' + String((r && r.error) || '未知错误')), !!(r && r.ok));
        setTimeout(function(){ loadOverview(true); }, 350);
      });
    }
  }

  function onOpenFull(){
    /* 旧「K歌加歌/管理 / 屏保加歌/管理」按钮的完整管理弹窗保留，统一从本区「完整管理…」进入 */
    var id = state.activeKind === KIND_KARA ? 'pmBtnMgrKara' : 'pmBtnMgrWall';
    var b = $(id);
    if (!b){
      setMsg('完整管理面板暂不可用（未找到原有入口）', false);
      return;
    }
    try{ b.click(); }catch(e){}
  }

  /* ---------------- 统一 K 歌窗口入口：任何入口都不应被屏保层盖住（窗口实体仍是唯一 #mvWin） ---------------- */
  function bindWindowCapture(){
    if (window.__bmW3KwCapBound) return;
    window.__bmW3KwCapBound = true;
    window.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      var k = t.closest('#btnKtv, #pmOpenUnifiedKaraBtn');
      if (!k) return;
      // 只做屏保遮挡状态复位；原生 #btnKtv -> enterMv(true) / 面板按钮 -> openKtvReliable 逻辑全部保留
      try{ if (document.body.classList.contains('screensaver-mode')) document.body.classList.remove('screensaver-mode'); }catch(e2){}
    }, true);
  }

  /* ---------------- 统一设置面板里的 K歌 区：补一条收敛说明（仅在缺失时写一次） ---------------- */
  function ensurePanelNote(){
    var host = $('bmW2KtvHost');
    if (!host) return;
    if ($('kwPanelSyncNote')) return;
    var note = document.createElement('span');
    note.id = 'kwPanelSyncNote';
    note.textContent = 'K歌窗口入口已统一：主卡片「一键 K歌」为唯一可见入口；此处原按钮仅在未选歌时兜底显示，打开的都是同一个可拖拽缩放的大窗。';
    host.appendChild(note);
  }

  /* ---------------- 轻量巡检（800ms）：无变化不写 DOM ---------------- */
  function reconcile(){
    try{
      if (!$('kwManageSec')){ mount(); return; }
      ensurePanelNote();
      if (!state.overviewLoaded && !state.loading){ loadOverview(false); return; }
      if (state.clearArmedUntil && Date.now() >= state.clearArmedUntil) disarmClear(true);
      if (isExpanded() && !state.loading){
        var st = state.job ? String(state.job.state || '') : '';
        if (st === 'running' && Date.now() - state.lastOverviewAt >= TICK_MS - 30) loadOverview(true);
      }
    }catch(e){}
  }

  function boot(){
    bindWindowCapture();
    mount();
    loadOverview(false);
    if (!state.timer) state.timer = setInterval(reconcile, TICK_MS);
  }

  /* ---------------- 对外 API（调试 / 测试 / 其他片段衔接） ---------------- */
  window.__bmW3Kw = {
    version: '1.0',
    tickMs: TICK_MS,
    chunk: KW_CHUNK,
    refresh: function(){ return loadOverview(false); },
    loadFull: loadFull,
    setItems: setItems,
    getItems: function(kind){ return (state.kinds[kind] && state.kinds[kind].items || []).slice(); },
    setOpen: function(open){
      var sec = $('kwManageSec');
      if (!sec) return false;
      var folded = sec.classList.contains('folded');
      var wantOpen = !!open;
      if (wantOpen === !folded) return true;
      var t = sec.querySelector('button.side-title');
      if (t){ try{ t.click(); }catch(e){} }
      setTimeout(onFoldChanged, 0);
      return true;
    },
    switchKind: switchKind,
    openFullManager: onOpenFull,
    state: function(){
      var out = { mounted: state.mounted, activeKind: state.activeKind, expanded: isExpanded(), overviewLoaded: state.overviewLoaded,
        job: state.job ? { state: state.job.state, pct: state.job.pct } : null, msg: state.msg, clearArmed: !!(state.clearArmedUntil && Date.now() < state.clearArmedUntil) };
      KINDS.forEach(function(kind){
        var k = state.kinds[kind];
        out[kind] = { count: k.count, ready: k.ready, itemsLen: k.items.length, total: k.total, rendered: k.rendered, fullLoaded: k.fullLoaded, touched: k.touched };
      });
      return out;
    }
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot, { once: true });
  else boot();
})();
