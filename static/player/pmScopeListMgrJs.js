
(function(){
  if (window.__pmScopeListMgrInit) return;
  window.__pmScopeListMgrInit = true;

  function esc(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;'); }
  function fixU(u){ u = String(u||''); return u.indexOf('//') === 0 ? ('https:' + u) : u; }
  function fmtDur(sec){
    sec = Math.max(0, Math.round(Number(sec)||0));
    var m = Math.floor(sec/60), s = sec%60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }
  async function api(path, method, body){
    var opt = { method: method || 'GET', cache: 'no-store' };
    if (body !== undefined){ opt.headers = {'Content-Type':'application/json'}; opt.body = JSON.stringify(body); }
    var r = await fetch(path, opt);
    return await r.json();
  }

  // 歌单缓存（wallpaper / karaoke）与左侧「播放范围」联动
  var cache = { wall: [], kara: [] };
  var recSeed = 3;
  var curKind = 'kara'; // 'kara' | 'wall'

  function kindParam(k){ return k === 'kara' ? 'karaoke' : 'wallpaper'; }
  function kindLabel(k){ return k === 'kara' ? 'K歌歌单' : '屏保歌单'; }

  function normalizeForQueue(it){
    if (!it) return null;
    var key = String(it.key || it.bvid || '');
    if (!key) return null;
    var bvid = it.bvid || key;
    var M = window.__bmMain;
    if (!M || !M.byKey) return null;
    var ex = M.byKey.get(key) || {};
    var merged = Object.assign({}, ex, it, {
      key: key, bvid: bvid, type: it.type || 2, valid: it.valid !== false,
      cover: it.cover || it.pic || ex.cover || '', pic: it.pic || it.cover || ex.pic || '',
      duration: Number(it.duration) || Number(ex.duration) || 0
    });
    if (it.orig_audio_url || it.accomp_audio_url){
      merged._karaMeta = { delay: Number(it.delay_offset_sec)||3.5, origUrl: it.orig_audio_url||'', accUrl: it.accomp_audio_url||'', accompKind: it.accomp_kind||'', title: merged.title, bvid: bvid };
    }
    M.byKey.set(key, merged);
    return merged;
  }

  async function refreshLists(silent){
    try{
      var rw = await api('/api/playmodes/playlist', 'POST', { kind: 'wallpaper' });
      if (rw && rw.ok && Array.isArray(rw.items)) cache.wall = rw.items;
      var rk = await api('/api/playmodes/playlist', 'POST', { kind: 'karaoke' });
      if (rk && rk.ok && Array.isArray(rk.items)) cache.kara = rk.items;
    }catch(e){}
    var cw = document.getElementById('cntPmWall'), ck = document.getElementById('cntPmKara');
    if (cw) cw.textContent = String(cache.wall.length);
    if (ck) ck.textContent = String(cache.kara.length);
  }

  // 供闭包 getTracks() 与侧栏 getPlaylistKeys 调用
  window.__bmPmScopeGetItems = function(viewMode){
    var arr = viewMode === 'pmkara' ? cache.kara : cache.wall;
    var out = [];
    (arr || []).forEach(function(it){ var m = normalizeForQueue(it); if (m) out.push(m); });
    return out;
  };

  // 左侧「播放范围」#modeList 里插入两个原生选项 + 管理入口按钮
  function injectSidebar(){
    var ml = document.getElementById('modeList');
    if (!ml) return;
    if (!document.querySelector('#modeList [data-mode="pmkara"]')){
      var b1 = document.createElement('button');
      b1.type = 'button'; b1.className = 'mode-btn'; b1.setAttribute('data-mode', 'pmkara');
      b1.title = 'K歌歌单（作为当前播放范围使用，可点管理往里加歌）';
      b1.innerHTML = '<span>🎤 K歌歌单</span><b id="cntPmKara">' + cache.kara.length + '</b>';
      ml.appendChild(b1);
      var b2 = document.createElement('button');
      b2.type = 'button'; b2.className = 'mode-btn'; b2.setAttribute('data-mode', 'pmwall');
      b2.title = '屏保歌单（作为当前播放范围使用，可点管理往里加歌）';
      b2.innerHTML = '<span>✨ 屏保歌单</span><b id="cntPmWall">' + cache.wall.length + '</b>';
      ml.appendChild(b2);
      // 点行时保证缓存里有曲目（后台若更新过）
      b1.addEventListener('click', function(){ refreshLists(true); });
      b2.addEventListener('click', function(){ refreshLists(true); });
    }
    if (!document.getElementById('pmScopeToolRow')){
      var row = document.createElement('div');
      row.id = 'pmScopeToolRow';
      row.innerHTML = '<button type="button" class="pst-btn" id="pmBtnMgrKara" title="往 K歌歌单加歌、清空或重新生成">🎤 K歌加歌/管理</button>'
        + '<button type="button" class="pst-btn" id="pmBtnMgrWall" title="往屏保歌单加歌、清空或重新生成">✨ 屏保加歌/管理</button>';
      ml.insertAdjacentElement('afterend', row);
      document.getElementById('pmBtnMgrKara').addEventListener('click', function(e){ e.stopPropagation(); openMgr('kara'); });
      document.getElementById('pmBtnMgrWall').addEventListener('click', function(e){ e.stopPropagation(); openMgr('wall'); });
    }
  }

  // ---------- 管理弹窗 ----------
  function buildModal(){
    if (document.getElementById('pmScopeMgrModal')) return;
    var box = document.createElement('div');
    box.id = 'pmScopeMgrModal';
    box.innerHTML = ''
      + '<div class="pm-mgr-card" role="dialog" aria-label="K歌与屏保歌单管理">'
      + '  <div class="pm-mgr-head">'
      + '    <span class="pm-mgr-title">🎛 歌单管理</span>'
      + '    <div class="pm-mgr-tabs">'
      + '      <button type="button" class="pm-mgr-tab" id="pmTabKara">🎤 K歌歌单</button>'
      + '      <button type="button" class="pm-mgr-tab" id="pmTabWall">✨ 屏保歌单</button>'
      + '    </div>'
      + '    <button type="button" class="pm-mgr-x" id="pmMgrClose" title="关闭">×</button>'
      + '  </div>'
      + '  <div class="pm-mgr-body">'
      + '    <div class="pmm-ops">'
      + '      <button type="button" class="pmm-btn primary" id="pmOpPlay">▶ 立即播放此歌单</button>'
      + '      <button type="button" class="pmm-btn blue" id="pmOpSetScope">设为当前播放范围</button>'
      + '      <button type="button" class="pmm-btn" id="pmOpAddCur">＋ 加入当前正在播放的歌</button>'
      + '      <span style="flex:1"></span>'
      + '      <button type="button" class="pmm-btn blue" id="pmOpRegen" title="按下方勾选的来源范围重新生成这个歌单">🔄 重新生成</button>'
      + '      <button type="button" class="pmm-btn danger" id="pmOpClear" title="清空歌单列表（不删除本地已保存的音频文件）">🗑 清空歌单</button>'
      + '    </div>'
      + '    <div class="pmm-toast-inline" id="pmOpMsg"></div>'
      + '    <div class="pmm-card">'
      + '      <div class="pmm-card-t"><span>🎯 自动生成的来源范围（勾选后点上方「重新生成」按此范围挑选）</span><span style="font-weight:400;font-size:11px;color:#8fa8d4">括号内为本地当前收录的候选数量</span></div>'
      + '      <div class="pmm-src-grid" id="pmSrcGrid"></div>'
      + '    </div>'
      + '    <div class="pmm-grid-2">'
      + '      <div class="pmm-card">'
      + '        <div class="pmm-card-t"><span>🔍 加歌：搜索曲库或 B站，点「＋ 加入」</span></div>'
      + '        <div class="pmm-add-bar">'
      + '          <input type="text" class="pmm-in" id="pmAddKw" placeholder="输入歌名 / UP主…" autocomplete="off">'
      + '          <button type="button" class="pmm-btn" id="pmSearchLocal">搜本地</button>'
      + '          <button type="button" class="pmm-btn blue" id="pmSearchBili">在线搜</button>'
      + '        </div>'
      + '        <div class="pmm-list" id="pmSearchRes"><div class="pmm-s" style="padding:6px">在这里搜到想听的歌，点右侧「＋ 加入」即可加到当前歌单。</div></div>'
      + '      </div>'
      + '      <div class="pmm-card">'
      + '        <div class="pmm-card-t"><span>✨ 按你的播放喜好联想推荐</span><button type="button" class="pmm-btn" id="pmRecMore" style="padding:3px 9px;font-size:11.5px">换一批联想</button></div>'
      + '        <div class="pmm-list" id="pmRecList"><div class="pmm-s" style="padding:6px">正在按你的口味推荐…</div></div>'
      + '      </div>'
      + '    </div>'
      + '    <div class="pmm-card" style="flex:1 0 auto">'
      + '      <div class="pmm-card-t"><span id="pmCurListTitle">当前歌单曲目</span><span style="font-weight:400;font-size:11.5px;color:#9eb2d8">可以上下调顺序、单曲播放或移除；修改自动保存到本地</span></div>'
      + '      <div class="pmm-list pmm-cur-list" id="pmCurList"></div>'
      + '    </div>'
      + '  </div>'
      + '</div>';
    document.body.appendChild(box);

    document.getElementById('pmMgrClose').addEventListener('click', closeMgr);
    box.addEventListener('click', function(e){ if (e.target === box) closeMgr(); });
    document.addEventListener('keydown', function(e){
      if (e.key === 'Escape' && box.classList.contains('on')) closeMgr();
    });
    document.getElementById('pmTabKara').addEventListener('click', function(){ switchKind('kara'); });
    document.getElementById('pmTabWall').addEventListener('click', function(){ switchKind('wall'); });

    document.getElementById('pmOpPlay').addEventListener('click', playThisList);
    document.getElementById('pmOpSetScope').addEventListener('click', setAsScope);
    document.getElementById('pmOpAddCur').addEventListener('click', addCurrentTrack);
    document.getElementById('pmOpClear').addEventListener('click', onClearClick);
    document.getElementById('pmOpRegen').addEventListener('click', onRegenClick);

    document.getElementById('pmSearchLocal').addEventListener('click', function(){ doSearch(false); });
    document.getElementById('pmSearchBili').addEventListener('click', function(){ doSearch(true); });
    document.getElementById('pmAddKw').addEventListener('keydown', function(e){
      if (e.key === 'Enter'){ e.preventDefault(); doSearch(true); }
    });
    document.getElementById('pmRecMore').addEventListener('click', function(){ loadRecommend(++recSeed); });
  }

  function msg(t, ok){ var el = document.getElementById('pmOpMsg'); if (el){ el.textContent = t || ''; el.style.color = ok === false ? '#ff9ea6' : '#7ef0bc'; } }

  function renderSrcGrid(sources, counts){
    var labels = { history:'播放记录', like:'点赞', fav:'收藏', coin:'投币', triple:'一键三连', watchlater:'稍后再看', recommend:'喜好联想' };
    var g = document.getElementById('pmSrcGrid');
    g.innerHTML = Object.keys(labels).map(function(k){
      var cntTxt = (counts && counts[k] != null) ? (' (' + counts[k] + ')') : '';
      var checked = sources[k] !== false ? ' checked' : '';
      return '<label class="pmm-src-lab"><input type="checkbox" data-psrc="' + k + '"' + checked + '><span>' + labels[k] + '</span><span class="pmm-src-cnt">' + cntTxt + '</span></label>';
    }).join('');
    g.querySelectorAll('input[data-psrc]').forEach(function(ch){
      ch.addEventListener('change', async function(){
        var next = {};
        g.querySelectorAll('input[data-psrc]').forEach(function(c2){ next[c2.getAttribute('data-psrc')] = c2.checked; });
        try{
          var r = await api('/api/playmodes/sources', 'POST', { sources: next });
          if (r && r.ok) renderSrcGrid(r.sources, r.counts);
        }catch(e){}
      });
    });
  }

  async function loadSources(){
    try{
      var r = await api('/api/playmodes/sources', 'GET');
      if (r && r.ok) renderSrcGrid(r.sources, r.counts);
    }catch(e){}
  }

  function renderModalLists(){
    var items = curKind === 'kara' ? cache.kara : cache.wall;
    document.getElementById('pmTabKara').classList.toggle('active', curKind === 'kara');
    document.getElementById('pmTabWall').classList.toggle('active', curKind === 'wall');
    document.getElementById('pmTabKara').textContent = '🎤 K歌歌单 (' + cache.kara.length + ')';
    document.getElementById('pmTabWall').textContent = '✨ 屏保歌单 (' + cache.wall.length + ')';
    document.getElementById('pmCurListTitle').textContent = '当前歌单曲目（' + kindLabel(curKind) + ' · ' + items.length + ' 首）';

    var box = document.getElementById('pmCurList');
    if (!items.length){
      box.innerHTML = '<div class="pmm-s" style="padding:10px">歌单现在是空的。用上方「搜索加歌」「加入当前正在播放的歌」或「联想推荐」往里面加歌，或点「重新生成」自动挑选。</div>';
      return;
    }
    var M = window.__bmMain;
    var curKey = M && M.curKey;
    box.innerHTML = items.map(function(it, i){
      var cov = fixU(it.cover || it.pic || '');
      var isCur = curKey && String(it.key) === String(curKey);
      var stateHtml = '';
      if (curKind === 'kara'){
        if (it.assets_ready || (it.accomp_audio_path && it.orig_audio_path)){
          stateHtml = ' <span class="pmm-tag-ready">本地音频✓</span>';
        } else {
          stateHtml = ' <span class="pmm-tag-not">未预产伴奏</span>';
        }
      }
      return '<div class="pmm-row' + (isCur ? ' cur' : '') + '">'
        + '<img class="pmm-th" src="' + esc(cov) + '" loading="lazy" referrerpolicy="no-referrer">'
        + '<div class="pmm-info"><div class="pmm-t" title="' + esc(it.title) + '">' + esc(it.title) + '</div>'
        + '<div class="pmm-s">' + esc(it.upper || '') + ' · ' + fmtDur(it.duration) + stateHtml + '</div></div>'
        + '<div class="pmm-acts">'
        + (curKind === 'kara' && !(it.assets_ready) ? '<button type="button" class="pmm-ab" data-pmprep="' + i + '" title="为这首预产本地原唱与伴奏音频">补产</button>' : '')
        + '<button type="button" class="pmm-ab" data-pmup="' + i + '" title="上移一位">↑</button>'
        + '<button type="button" class="pmm-ab" data-pmdn="' + i + '" title="下移一位">↓</button>'
        + '<button type="button" class="pmm-ab" data-pmplay="' + i + '" title="从这首开始播放此歌单">▶</button>'
        + '<button type="button" class="pmm-ab" data-pmdel="' + i + '" title="从歌单移除（不删除本地音频）">×</button>'
        + '</div></div>';
    }).join('');

    box.querySelectorAll('[data-pmup]').forEach(function(b){ b.onclick = function(){ doEdit('move', { key: items[+b.getAttribute('data-pmup')].key, dir: -1 }); }; });
    box.querySelectorAll('[data-pmdn]').forEach(function(b){ b.onclick = function(){ doEdit('move', { key: items[+b.getAttribute('data-pmdn')].key, dir: 1 }); }; });
    box.querySelectorAll('[data-pmdel]').forEach(function(b){ b.onclick = function(){ doEdit('remove', { key: items[+b.getAttribute('data-pmdel')].key }); }; });
    box.querySelectorAll('[data-pmplay]').forEach(function(b){
      b.onclick = function(){
        var idx = +b.getAttribute('data-pmplay');
        playListFrom(idx);
      };
    });
    box.querySelectorAll('[data-pmprep]').forEach(function(b){
      b.onclick = async function(){
        var key = items[+b.getAttribute('data-pmprep')].key;
        b.textContent = '…'; b.disabled = true;
        msg('正在为这首预产本地原唱与伴奏音频（只拉几MB音频，不下视频）…');
        await doEdit('prepare_one', { key: key });
        msg('本地音频处理完成');
      };
    });
  }

  async function doEdit(action, extra){
    var body = Object.assign({ kind: kindParam(curKind), action: action }, extra || {});
    try{
      var r = await api('/api/playmodes/edit', 'POST', body);
      if (r && r.ok){
        var items = r.items || [];
        if (curKind === 'kara') cache.kara = items; else cache.wall = items;
        var cw = document.getElementById('cntPmWall'), ck = document.getElementById('cntPmKara');
        if (cw) cw.textContent = String(cache.wall.length);
        if (ck) ck.textContent = String(cache.kara.length);
        renderModalLists();
        if (r.msg) msg(r.msg, true);
        return r;
      } else {
        msg((r && r.error) || '操作失败', false);
      }
    }catch(e){ msg('网络请求失败：' + (e && e.message ? e.message : ''), false); }
    return null;
  }

  function playListFrom(startIdx){
    var items = curKind === 'kara' ? cache.kara : cache.wall;
    var keys = items.map(function(it){ var m = normalizeForQueue(it); return m ? m.key : null; }).filter(Boolean);
    if (!keys.length){ msg('歌单是空的，先往里面加几首歌吧', false); return; }
    var M = window.__bmMain;
    if (M && M.replaceQueuePlay){
      try{ M.replaceQueuePlay(keys, kindLabel(curKind), startIdx || 0); msg('已开始播放「' + kindLabel(curKind) + '」（共 ' + keys.length + ' 首）'); }catch(e){ msg('启动播放失败', false); }
    }
  }
  function playThisList(){ playListFrom(0); }

  function setAsScope(){
    var mode = curKind === 'kara' ? 'pmkara' : 'pmwall';
    var b = document.querySelector('#modeList .mode-btn[data-mode="' + mode + '"]');
    if (b) b.click();
    msg('已将「' + kindLabel(curKind) + '」设为当前播放范围（当前播放未中断，点主卡片「开始随机播放」即可切过去）');
  }

  function addCurrentTrack(){
    var M = window.__bmMain;
    var ck = M && M.curKey;
    var it = ck && M.byKey ? M.byKey.get(ck) : null;
    if (!it){ msg('当前还没有正在播放的歌曲，先播放一首再点这里', false); return; }
    doEdit('add_items', { items: [{ bvid: it.bvid || it.key, key: it.key || it.bvid, title: it.title, upper: it.upper, duration: it.duration, cover: it.cover || it.pic }] });
  }

  var clearArmed = false, clearTimer = 0;
  function onClearClick(){
    var b = document.getElementById('pmOpClear');
    if (!clearArmed){
      clearArmed = true;
      b.classList.add('confirm'); b.textContent = '⚠ 再点一次确认清空';
      clearTimeout(clearTimer);
      clearTimer = setTimeout(function(){ clearArmed = false; b.classList.remove('confirm'); b.textContent = '🗑 清空歌单'; }, 3200);
      return;
    }
    clearArmed = false; clearTimeout(clearTimer);
    b.classList.remove('confirm'); b.textContent = '🗑 清空歌单';
    doEdit('clear', {});
  }

  var regenTimer = 0;
  async function onRegenClick(){
    var b = document.getElementById('pmOpRegen');
    b.disabled = true; b.textContent = '生成中…';
    msg('正在按勾选来源范围重新生成「' + kindLabel(curKind) + '」…');
    var r = await doEdit('regen', { count: curKind === 'kara' ? 16 : 32 });
    b.disabled = false; b.textContent = '🔄 重新生成';
    if (r && r.bg_filling){
      // K歌后台在补齐本地音频：8 秒后静默拉一次最新列表刷新「本地音频✓」标签
      clearTimeout(regenTimer);
      regenTimer = setTimeout(function(){
        var box = document.getElementById('pmScopeMgrModal');
        if (box && box.classList.contains('on') && curKind === 'kara') refreshLists(true).then(function(){ renderModalLists(); });
      }, 9000);
    }
  }

  async function addOneFromBtn(btn, item){
    btn.disabled = true; btn.textContent = '…';
    var r = await doEdit('add_items', { items: [item] });
    if (r && r.ok){
      if (r.added > 0){ btn.classList.add('added'); btn.textContent = '✓ 已加'; }
      else { btn.classList.add('added'); btn.textContent = '已在歌单'; }
    } else {
      btn.disabled = false; btn.textContent = '＋ 加入';
    }
  }

  function bindAddBtns(container, arr){
    container.querySelectorAll('[data-pmadd]').forEach(function(btn){
      btn.addEventListener('click', function(){
        var it = arr[+btn.getAttribute('data-pmadd')];
        if (it) addOneFromBtn(btn, it);
      });
    });
  }

  function renderCandidateList(boxId, arr, withReason){
    var box = document.getElementById(boxId);
    if (!arr || !arr.length){ box.innerHTML = '<div class="pmm-s" style="padding:6px">没找到匹配的歌曲，换个关键词试试。</div>'; return; }
    box.innerHTML = arr.map(function(it, i){
      return '<div class="pmm-row">'
        + '<img class="pmm-th" src="' + esc(fixU(it.cover || it.pic || '')) + '" loading="lazy" referrerpolicy="no-referrer">'
        + '<div class="pmm-info"><div class="pmm-t" title="' + esc(it.title) + '">' + esc(it.title) + '</div>'
        + '<div class="pmm-s">' + esc(it.upper || it.author || '') + ' · ' + fmtDur(it.duration) + (withReason && it.reason ? ' · ' + esc(it.reason) : '') + '</div></div>'
        + '<div class="pmm-acts"><button type="button" class="pmm-ab" data-pmadd="' + i + '">＋ 加入</button></div></div>';
    }).join('');
    bindAddBtns(box, arr);
  }

  function doSearch(online){
    var kw = (document.getElementById('pmAddKw').value || '').trim();
    if (!kw){ msg('先输入要搜索的歌名或 UP主', false); return; }
    if (!online){
      var M = window.__bmMain;
      var all = M && M.byKey ? Array.from(M.byKey.values()) : [];
      var q = kw.toLowerCase();
      var arr = all.filter(function(it){
        return it && (it.bvid || it.key) && (((it.title || '').toLowerCase().indexOf(q) >= 0) || ((it.upper || '').toLowerCase().indexOf(q) >= 0));
      }).slice(0, 25).map(function(it){
        return { key: it.key || it.bvid, bvid: it.bvid || it.key, title: it.title, upper: it.upper, duration: it.duration, cover: it.cover || it.pic };
      });
      renderCandidateList('pmSearchRes', arr, false);
      msg('本地曲库找到 ' + arr.length + ' 首，点「＋ 加入」加进歌单');
    } else {
      document.getElementById('pmSearchRes').innerHTML = '<div class="pmm-s" style="padding:6px">正在 B站在线搜索「' + esc(kw) + '」…</div>';
      fetch('/api/search/videos?q=' + encodeURIComponent(kw) + '&pages=1', { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
        var list = (j && (j.items || j.videos)) || [];
        var arr = list.slice(0, 25).map(function(v){
          var b = v.bvid || v.key || '';
          return { key: b, bvid: b, title: v.title || v.name || '', upper: v.upper || v.author || '', duration: v.duration, cover: v.cover || v.pic || '' };
        }).filter(function(x){ return x.bvid; });
        renderCandidateList('pmSearchRes', arr, false);
        msg('B站搜到 ' + arr.length + ' 个相关视频，点「＋ 加入」加进歌单');
      }).catch(function(){ msg('在线搜索暂时失败，请稍后再试', false); });
    }
  }

  async function loadRecommend(seed){
    var box = document.getElementById('pmRecList');
    box.innerHTML = '<div class="pmm-s" style="padding:6px">正在根据你的听歌喜好联想推荐…</div>';
    try{
      var r = await api('/api/playmodes/recommend', 'POST', { kind: kindParam(curKind), limit: 8, seed: seed });
      if (r && r.ok) renderCandidateList('pmRecList', r.items || [], true);
      else box.innerHTML = '<div class="pmm-s" style="padding:6px">暂时没有更多推荐，点「换一批联想」再试。</div>';
    }catch(e){ box.innerHTML = '<div class="pmm-s" style="padding:6px">推荐加载失败，可点「换一批联想」重试。</div>'; }
  }

  function switchKind(k){
    curKind = k;
    clearArmed = false;
    var cb = document.getElementById('pmOpClear'); cb.classList.remove('confirm'); cb.textContent = '🗑 清空歌单';
    renderModalLists();
    loadRecommend(++recSeed);
  }

  function openMgr(k){
    buildModal();
    curKind = k || 'kara';
    recSeed = (Date.now() % 997) + 1;
    var box = document.getElementById('pmScopeMgrModal');
    box.classList.add('on');
    document.body.classList.add('bm-pl-open'); // 复用弹幕隐藏样式，防弹幕干扰
    renderModalLists();
    loadSources();
    refreshLists(true).then(function(){ renderModalLists(); });
    loadRecommend(recSeed);
  }
  function closeMgr(){
    var box = document.getElementById('pmScopeMgrModal');
    if (box) box.classList.remove('on');
    document.body.classList.remove('bm-pl-open');
    refreshLists(true);
  }

  // 启动注入与定时同步左侧行首数
  setTimeout(function(){ injectSidebar(); refreshLists(true); }, 1200);
  setTimeout(function(){ injectSidebar(); refreshLists(true); }, 3200);
  setInterval(injectSidebar, 3000);
  setInterval(function(){ refreshLists(true); }, 25000);
})();
