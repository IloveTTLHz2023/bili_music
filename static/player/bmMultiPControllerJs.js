
(function(){
  if (window.__bmMultiPInit) return;
  window.__bmMultiPInit = true;

  var DEFAULT_CFG = { mode:'sample', count:3, sampleOrder:'random', skipPlayed:true, continuous:true, markAfterSec:15 };
  var LS_CFG = 'mp_cfg_cache_v1', LS_PLAYED = 'mp_played_cache_v1';
  var cfg = Object.assign({}, DEFAULT_CFG), played = {};
  try{
    var c0 = JSON.parse(localStorage.getItem(LS_CFG) || 'null'); if (c0) cfg = Object.assign({}, DEFAULT_CFG, c0);
    played = JSON.parse(localStorage.getItem(LS_PLAYED) || '{}') || {};
  }catch(e){}

  var saveTimer = 0;
  function persistLocal(){
    try{ localStorage.setItem(LS_CFG, JSON.stringify(cfg)); localStorage.setItem(LS_PLAYED, JSON.stringify(played)); }catch(e){}
    syncMiniSummary();
  }
  function pushServer(extra){
    clearTimeout(saveTimer);
    saveTimer = setTimeout(function(){
      var body = { cfg: cfg };
      if (extra) for (var k in extra) body[k] = extra[k];
      fetch('/api/multi_p/state', { method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body) })
        .then(function(r){ return r.json(); }).then(function(j){
          if (j && j.ok && j.played){
            // 合并服务端最新已播记录，不丢本地刚写入项
            for (var bv in j.played){
              played[bv] = Object.assign({}, played[bv] || {}, j.played[bv]);
            }
            persistLocal();
          }
        }).catch(function(){});
    }, extra ? 0 : 250);
  }

  // 启动拉取服务端持久化状态合并
  fetch('/api/multi_p/state').then(function(r){ return r.json(); }).then(function(j){
    if (j && j.ok){
      cfg = Object.assign({}, DEFAULT_CFG, j.cfg || {});
      var merged = Object.assign({}, j.played || {});
      for (var bv in played){ merged[bv] = Object.assign({}, merged[bv] || {}, played[bv]); }
      played = merged;
      persistLocal();
    }
  }).catch(function(){});

  var pagesProm = {};
  function getPages(bvid){
    bvid = String(bvid || '');
    if (!bvid) return Promise.resolve([]);
    if (!pagesProm[bvid]){
      pagesProm[bvid] = Promise.resolve(window.__epFetchPages ? window.__epFetchPages(bvid) : []).then(function(arr){
        return Array.isArray(arr) ? arr.filter(function(p){ return p && Number(p.page) > 0; }) : [];
      }).catch(function(){ return []; });
    }
    return pagesProm[bvid];
  }

  function shuffleArr(arr){
    var a = arr.slice();
    for (var i = a.length - 1; i > 0; i--){
      var j = Math.floor(Math.random() * (i + 1));
      var t = a[i]; a[i] = a[j]; a[j] = t;
    }
    return a;
  }

  function playedPagesOf(bvid){
    var m = played[bvid] || {}, out = [];
    for (var k in m){ if (m.hasOwnProperty(k)) out.push(parseInt(k, 10)); }
    return out.filter(function(n){ return isFinite(n) && n > 0; });
  }

  function clearPlayedFor(bvid){
    if (bvid){ delete played[bvid]; persistLocal(); pushServer({ resetBvid: bvid }); }
  }

  // 生成某个多P视频本轮要播放的 P 序列（永不含重复页、不崩、不多于总数）
  function buildPlan(bvid, pages, startPage){
    var allNums = pages.map(function(p){ return Number(p.page); }).filter(function(n){ return n > 0; }).sort(function(a,b){return a-b;});
    var total = allNums.length;
    if (!total) return [];
    startPage = Number(startPage) || 0;
    var startValid = allNums.indexOf(startPage) >= 0 ? startPage : 0;

    if (cfg.mode === 'seq_all' || cfg.mode === 'rand_all'){
      // 全部 P 播一遍：有用户指定起始 P 时从它开始按序/乱序绕完一圈，否则从未播的第一个开始
      var pool = cfg.mode === 'seq_all' ? allNums.slice() : shuffleArr(allNums);
      var firstP = startValid;
      if (!firstP){
        if (cfg.skipPlayed){
          var un = allNums.filter(function(n){ return playedPagesOf(bvid).indexOf(n) < 0; });
          firstP = un.length ? un[0] : pool[0];
        } else firstP = pool[0];
      }
      var ordered = [];
      if (cfg.mode === 'seq_all'){
        var si = allNums.indexOf(firstP); if (si < 0) si = 0;
        for (var k = 0; k < total; k++) ordered.push(allNums[(si + k) % total]);
      } else {
        ordered = shuffleArr(allNums.filter(function(n){ return n !== firstP; }));
        ordered.unshift(firstP);
      }
      return ordered;
    }

    // sample 模式：默认随机抽 N 个播完换下一个视频
    var N = Math.max(1, Math.min(50, parseInt(cfg.count, 10) || 3));
    var poolNums = allNums.slice();
    var usedRemainingUnplayed = false;
    if (cfg.skipPlayed){
      var unplayed = allNums.filter(function(n){ return playedPagesOf(bvid).indexOf(n) < 0; });
      // 若用户当前手动点的这个 P 已播过，但它就是用户想听的当前首，把它保留进候选以免排除后下一轮计划混乱
      if (startValid && unplayed.indexOf(startValid) < 0) unplayed.push(startValid);
      unplayed.sort(function(a,b){return a-b;});
      if (unplayed.length > 0){
        poolNums = unplayed;
        if (unplayed.length < N) usedRemainingUnplayed = true;   // 剩余未播不足 N：把剩余未播的播完即可
      } else {
        // 全部 P 都播过一轮了：自动开启新一轮（清该视频已播记忆再抽），绝不死循环或空转
        clearPlayedFor(bvid);
        poolNums = allNums.slice();
      }
    }
    var orderedPool = (cfg.sampleOrder === 'seq') ? poolNums.slice().sort(function(a,b){return a-b;}) : shuffleArr(poolNums);
    var targetLen = usedRemainingUnplayed ? Math.min(N, orderedPool.length) : Math.min(N, orderedPool.length);
    targetLen = Math.max(1, targetLen);

    var plan = [];
    if (startValid){ plan.push(startValid); }
    for (var i = 0; i < orderedPool.length && plan.length < targetLen; i++){
      if (orderedPool[i] !== startValid) plan.push(orderedPool[i]);
    }
    // 极端兜底：若 startValid 是未播池外且 orderedPool 为空（不可能因上面兜底），返回 [startValid || allNums[0]]
    if (!plan.length) plan = [allNums[0]];
    return plan;
  }

  var byPageCache = {};
  function ensurePageItem(bvid, pages, pno, baseIt){
    var p = null;
    for (var i = 0; i < pages.length; i++){ if (Number(pages[i].page) === pno){ p = pages[i]; break; } }
    if (!p) return null;
    var M = window.__bmMain;
    var key = bvid + '#p' + pno;
    var base = baseIt || (M && M.byKey ? M.byKey.get(bvid) : null) || {};
    var fullTitle = base.main_title || (base.title && base.title.indexOf('【P') !== 0 ? base.title : base.title) || p.part || ('P' + pno);
    if (base.main_title) fullTitle = base.main_title;
    else if (base.title) fullTitle = base.title;
    var item = Object.assign({}, base, {
      key: key, bvid: bvid, type: 2, valid: true, page: pno, pages_count: pages.length,
      cid: p.cid || base.cid || 0, part: p.part || ('P' + pno),
      main_title: base.main_title || base.title || '',
      title: (p.part && !/^(?:[Pp]\s*\d+|第\s*\d+\s*[集Pp]?)$/i.test(String(p.part).trim())) ? String(p.part).trim() : fullTitle,
      search_title: base.main_title || base.title || fullTitle,
      duration: p.duration || base.duration || 0, page_duration: p.duration || 0, episode: true
    });
    if (M && M.byKey && M.byKey.set) M.byKey.set(key, item);
    return item;
  }

  var session = null;   // { bvid, plan:[...], curIdx }
  var mpNonMultiCache = {};
  var curTrackKey = '', playAcc = 0, lastTickWall = 0, endedMarkedKey = '';

  function markPlayed(bvid, pno){
    if (!bvid || !pno) return;
    if (!played[bvid]) played[bvid] = {};
    played[bvid][String(pno)] = Math.floor(Date.now() / 1000);
    persistLocal();
    var delta = {}; delta[bvid] = [pno];
    pushServer({ playedDelta: delta });
  }

  function curPageOf(M, ck, it){
    var m = String(ck || '').match(/#p(\d+)$/);
    if (m) return parseInt(m[1], 10) || 1;
    if (it && Number(it.page) > 0) return Number(it.page);
    return 1;
  }

  function syncPlayback(){
    var M = window.__bmMain;
    var a = document.getElementById('audio');
    if (!M || !M.curKey) return;
    var ck = String(M.curKey);
    var it = M.byKey.get(ck) || {};
    var bvid = String(it.bvid || ck.split('#')[0] || '');
    var curP = curPageOf(M, ck, it);

    // 累计当前 P 有效播放时长（暂停时不计）
    var nowW = Date.now();
    if (a && !a.paused && curTrackKey === ck && lastTickWall){
      playAcc += Math.min(2.5, Math.max(0, (nowW - lastTickWall) / 1000));
    }
    lastTickWall = nowW;
    // 自然播完或接近结尾立即记已播
    if (a && ck === curTrackKey && a.duration > 3 && (a.ended || (a.duration - a.currentTime) < 1.5)){
      if (endedMarkedKey !== ck){ endedMarkedKey = ck; markPlayed(bvid, curP); }
    }

    if (ck !== curTrackKey){
      // 切到另一首/另一P：若上一首有效播放时长足够，记为已播
      if (curTrackKey && playAcc >= Math.max(3, Number(cfg.markAfterSec) || 15)){
        var pm = curTrackKey.match(/^(.*?)#p(\d+)$/);
        var prevBv = pm ? pm[1] : curTrackKey.split('#')[0];
        var prevP = pm ? parseInt(pm[2], 10) : (itPrevPage || 1);
        markPlayed(prevBv, prevP);
      }
      curTrackKey = ck; playAcc = 0; endedMarkedKey = '';
      itPrevPage = curP;
    }
    itPrevPage = curP;

    if (!cfg.continuous) return;
    if (window.__bmMultiP._testPlanOnly) return;

    // 查询缓存页数判定是否多P（库内合集条目常只带总时长不带 pages_count，按 bvid 缓存查询一次即可）
    if (mpNonMultiCache[bvid]) return;
    getPages(bvid).then(function(pages){
      if (!pages || pages.length <= 1){ mpNonMultiCache[bvid] = true; return; }
      if (String(M.curKey) !== ck) return;   // 异步回来时已切歌，放弃过期任务

      // 同步当前 item 的分P时长信息（不中断播放）
      var curItObj = ensurePageItem(bvid, pages, curP, it);
      if (curItObj && it.duration !== curItObj.duration){
        it.duration = curItObj.duration; it.page_duration = curItObj.duration; it.page = curP;
        try{ M.renderNow && M.renderNow(); }catch(e){}
      }

      // 会话计划维护
      if (!session || session.bvid !== bvid){
        session = { bvid: bvid, plan: buildPlan(bvid, pages, curP), curIdx: 0 };
        if (session.plan.indexOf(curP) !== session.plan[0]){
          session.plan = [curP].concat(session.plan.filter(function(n){ return n !== curP; }));
        }
        session.curIdx = 0;
      } else {
        var idxInPlan = session.plan.indexOf(curP);
        if (idxInPlan >= 0 && idxInPlan >= session.curIdx){
          session.curIdx = idxInPlan;
        } else {
          // 用户手动点了计划外的某个 P：从该 P 重新规划本视频本轮
          session.plan = buildPlan(bvid, pages, curP);
          if (session.plan.indexOf(curP) !== 0) session.plan = [curP].concat(session.plan.filter(function(n){ return n !== curP; }));
          session.curIdx = 0;
        }
      }

      var qArr = Array.isArray(M.queue) ? M.queue : null;
      if (!qArr || !qArr.length) return;
      var qIdx = (typeof M.qIndex === 'number' && M.qIndex >= 0) ? M.qIndex : qArr.indexOf(ck);
      if (qIdx < 0) qIdx = qArr.length - 1;

      var remPages = session.plan.slice(session.curIdx + 1);
      var nextPKeys = [];
      for (var i = 0; i < remPages.length; i++){
        var itPg = ensurePageItem(bvid, pages, remPages[i], it);
        if (itPg) nextPKeys.push(itPg.key);
      }

      // 尾部保留非本 bvid 的歌（保证抽 N 个 P 播完就跳到下一个不同视频去，不继续把整合集剩余 P 全播了）
      var otherTail = [];
      var seenBase = {};
      for (var j = qIdx + 1; j < qArr.length; j++){
        var k0 = String(qArr[j]);
        var bv0 = k0.split('#')[0];
        if (bv0 === bvid || seenBase[bv0]) continue;
        seenBase[bv0] = true;
        otherTail.push(k0);
      }
      // 尾部其它视频不够时从曲库补一些不同 bvid 的歌，保证后面还有歌接得上、不会卡停
      if (otherTail.length < 8 && M.byKey){
        var candKeys = [];
        var keysAll = Array.from(M.byKey.keys());
        // 随机抽样而不是顺序扫前几个
        for (var s = 0; s < 400 && keysAll.length; s++){
          var rk = keysAll[Math.floor(Math.random() * keysAll.length)];
          var itc = M.byKey.get(rk);
          if (!itc || !itc.bvid || String(itc.bvid) === bvid || seenBase[String(itc.bvid)]) continue;
          if (/#p\d+$/.test(String(rk))) continue;
          seenBase[String(itc.bvid)] = true;
          candKeys.push(String(rk));
          if (candKeys.length >= 24) break;
        }
        otherTail = otherTail.concat(candKeys);
      }

      var desiredTail = nextPKeys.concat(otherTail);
      // 只有计划变化或尾部已经偏离计划（例如刚切歌/刚播完计划内某P）才重排尾部
      var tailOk = true;
      if (desiredTail.length !== (qArr.length - (qIdx + 1))) tailOk = false;
      else {
        for (var t = 0; t < desiredTail.length; t++){
          if (String(qArr[qIdx + 1 + t]) !== String(desiredTail[t])){ tailOk = false; break; }
        }
      }
      if (!tailOk){
        qArr.splice.apply(qArr, [qIdx + 1, qArr.length - (qIdx + 1)].concat(desiredTail));
        try{ M.renderQueue && M.renderQueue(); }catch(e){}
      }
      syncMiniSummary();
    });
  }

  var itPrevPage = 1;
  setInterval(syncPlayback, 700);

  // ---------------- 设置界面 ----------------
  function escH(s){ return String(s==null?'':s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/&gt;/g,'&gt;'); }
  function syncMiniSummary(){
    var el = document.getElementById('mpMiniSummary');
    if (!el) return;
    var modeTxt = cfg.mode === 'sample' ? ('抽 ' + cfg.count + ' 个' + (cfg.sampleOrder === 'seq' ? '按顺序' : '随机') + '播完换下一视频') : (cfg.mode === 'seq_all' ? '按顺序全部播完再换下一视频' : '随机全部播完再换下一视频');
    var info = '当前多P策略：' + modeTxt + (cfg.skipPlayed ? ' · 跳过已播P' : '') + (cfg.continuous ? '' : '（连续播放关）');
    var curBvid = '';
    try{ curBvid = String(window.__bmMain.curKey || '').split('#')[0]; }catch(e){}
    if (curBvid && session && session.bvid === curBvid){
      info += ' · 本视频已记忆 ' + playedPagesOf(curBvid).length + ' 个 P';
    }
    el.textContent = info;
  }

  var modal = null;
  function buildModal(){
    if (modal) return;
    modal = document.createElement('div');
    modal.id = 'mpSettingsModal';
    modal.innerHTML = ''
      + '<div class="mp-card" role="dialog" aria-label="多P视频播放设置">'
      + '<div class="mp-h"><b>多P视频播放设置</b><button type="button" class="mp-x" id="mpCloseX" title="关闭">×</button></div>'
      + '<div class="mp-sub">控制遇到多P视频时怎么挑 P 播放。规则自动与「播放队列」联动：播完当前挑出的 P 就换到下一个不同视频，不会在只播一个 P 后停住。所有设置修改即时自动保存。</div>'
      + '<div class="mp-modes" id="mpModes">'
      +   '<label class="mp-mode" data-m="sample"><input type="radio" name="mpMode" value="sample"><div><b>每次抽几个 P，播完换到下一个视频（默认）</b><span>避免一直听同一合集的同一种风格听腻；默认每次随机抽 3 个 P。</span></div></label>'
      +   '<label class="mp-mode" data-m="seq_all"><input type="radio" name="mpMode" value="seq_all"><div><b>按顺序把本视频的 P 播完再走</b><span>从当前集开始按 P1→P2→P3… 顺序播放（环绕播完一轮全部不同 P）后跳到下一个视频。</span></div></label>'
      +   '<label class="mp-mode" data-m="rand_all"><input type="radio" name="mpMode" value="rand_all"><div><b>随机顺序把本视频的 P 全部播完再走</b><span>本视频里的 P 打乱顺序每个播一次，全部播完后再跳到下一个视频。</span></div></label>'
      + '</div>'
      + '<div class="mp-sec" id="mpSampleSec"><div class="mp-sec-t">抽取数量与顺序（抽几个模式）</div>'
      +   '<div class="mp-cnt-row"><span style="font-size:12.5px;color:#cfe0ff">每次抽</span>'
      +   '<button type="button" class="mp-step" id="mpCntMinus" title="减少 1">−</button>'
      +   '<input type="range" class="mp-rng" id="mpCntRng" min="1" max="20" step="1">'
      +   '<button type="button" class="mp-step" id="mpCntPlus" title="增加 1">+</button>'
      +   '<input type="number" class="mp-num" id="mpCntNum" min="1" max="50" step="1"><span style="font-size:12px;color:#9fb2d4">个 P（1~50）</span></div>'
      +   '<div class="mp-radio-row"><span>抽取顺序：</span><label><input type="radio" name="mpOrder" value="random"> 随机抽</label><label><input type="radio" name="mpOrder" value="seq"> 按 P 序号顺序抽</label></div>'
      + '</div>'
      + '<div class="mp-sec"><div class="mp-sec-t">记忆与连续播放开关</div>'
      +   '<label class="mp-chk"><input type="checkbox" id="mpChkCont"><div>开启多P连续播放<small>播完当前 P 自动接着播计划内的 P（关掉则只按普通队列走，不自动续本视频的其它 P）。</small></div></label>'
      +   '<label class="mp-chk"><input type="checkbox" id="mpChkSkip"><div>下次再遇到这个多P视频时，跳过已播过的 P，优先抽没播过的<small>播放超过设定秒数（默认 15 秒）或自然播完记为「已播 P」。剩余没播过的不足设定个数时，就把剩余没播过的播完再换下一视频；全部播过一轮后自动清零该视频记录开启新一轮，绝不卡死。</small></div></label>'
      + '</div>'
      + '<div class="mp-sec"><div class="mp-sec-t">已播 P 记录管理（播放记录持久化保存在本地）</div>'
      +   '<div id="mpPlayedStat" style="font-size:12px;color:#b9cbef;line-height:1.6"></div>'
      +   '<div class="mp-btns"><button type="button" class="mp-btn warn" id="mpResetCurBtn">清零当前视频已播记录</button>'
      +   '<button type="button" class="mp-btn warn" id="mpClearAllBtn">清空全部已播P记忆</button>'
      +   '<span class="mp-save-note" id="mpSavedNote">已自动保存</span></div>'
      + '</div>'
      + '</div>';
    document.body.appendChild(modal);

    modal.addEventListener('click', function(e){ if (e.target === modal) closeSettings(); });
    modal.querySelector('#mpCloseX').addEventListener('click', closeSettings);

    modal.querySelectorAll('input[name="mpMode"]').forEach(function(r){
      r.addEventListener('change', function(){
        if (!r.checked) return;
        cfg.mode = r.value; persistLocal(); pushServer(); renderModalState();
      });
    });
    modal.querySelectorAll('input[name="mpOrder"]').forEach(function(r){
      r.addEventListener('change', function(){ if (r.checked){ cfg.sampleOrder = r.value; persistLocal(); pushServer(); } });
    });

    function setCount(v){
      v = Math.max(1, Math.min(50, parseInt(v, 10) || 3));
      cfg.count = v;
      modal.querySelector('#mpCntRng').value = String(Math.min(20, v));
      modal.querySelector('#mpCntNum').value = String(v);
      persistLocal(); pushServer();
      session = null; // 下个切歌周期按新数量重算计划
    }
    modal.querySelector('#mpCntMinus').addEventListener('click', function(){ setCount(cfg.count - 1); });
    modal.querySelector('#mpCntPlus').addEventListener('click', function(){ setCount(cfg.count + 1); });
    modal.querySelector('#mpCntRng').addEventListener('input', function(){ setCount(this.value); });
    modal.querySelector('#mpCntNum').addEventListener('change', function(){ setCount(this.value); });

    modal.querySelector('#mpChkCont').addEventListener('change', function(){ cfg.continuous = this.checked; persistLocal(); pushServer(); syncMiniSummary(); });
    modal.querySelector('#mpChkSkip').addEventListener('change', function(){ cfg.skipPlayed = this.checked; persistLocal(); pushServer(); session = null; renderModalState(); });

    modal.querySelector('#mpResetCurBtn').addEventListener('click', function(){
      var bv = String((window.__bmMain.curKey || '').split('#')[0] || (session && session.bvid) || '');
      if (!bv){ setSavedNote('当前没有正在播放的视频'); return; }
      clearPlayedFor(bv); session = null; renderModalState(); setSavedNote('已清零当前视频记录');
    });
    modal.querySelector('#mpClearAllBtn').addEventListener('click', function(){
      played = {}; persistLocal(); pushServer({ clearAll: true }); session = null; renderModalState(); setSavedNote('已清空全部已播P记录');
    });
  }

  function setSavedNote(t){
    var n = modal && modal.querySelector('#mpSavedNote');
    if (!n) return;
    n.textContent = t || '已自动保存';
    clearTimeout(n._tm); n._tm = setTimeout(function(){ n.textContent = '已自动保存'; }, 2200);
  }

  function renderModalState(){
    if (!modal) return;
    modal.querySelectorAll('.mp-mode').forEach(function(el){ el.classList.toggle('on', el.getAttribute('data-m') === cfg.mode); });
    modal.querySelectorAll('input[name="mpMode"]').forEach(function(r){ r.checked = (r.value === cfg.mode); });
    modal.querySelectorAll('input[name="mpOrder"]').forEach(function(r){ r.checked = (r.value === cfg.sampleOrder); });
    modal.querySelector('#mpSampleSec').style.display = (cfg.mode === 'sample') ? '' : 'none';
    modal.querySelector('#mpCntRng').value = String(Math.min(20, cfg.count));
    modal.querySelector('#mpCntNum').value = String(cfg.count);
    modal.querySelector('#mpChkCont').checked = !!cfg.continuous;
    modal.querySelector('#mpChkSkip').checked = !!cfg.skipPlayed;

    var curBv = String((window.__bmMain.curKey || '').split('#')[0] || '');
    var statEl = modal.querySelector('#mpPlayedStat');
    var allBvids = Object.keys(played).length, totalMarks = 0;
    for (var bv in played){ totalMarks += Object.keys(played[bv] || {}).length; }
    var txt = '全部记录：已记忆 ' + allBvids + ' 个多P视频、共 ' + totalMarks + ' 个已播 P 分集。';
    if (curBv){
      var curCnt = playedPagesOf(curBv).length;
      txt += ' 当前视频（' + curBv + '）已记忆播放 ' + curCnt + ' 个 P';
      getPages(curBv).then(function(ps){
        if (ps && ps.length && document.getElementById('mpSettingsModal') && document.getElementById('mpSettingsModal').classList.contains('on')){
          statEl.textContent = txt + '（本视频共 ' + ps.length + ' 个 P，未播 ' + Math.max(0, ps.length - curCnt) + ' 个）。';
        }
      });
    }
    statEl.textContent = txt;
  }

  function openSettings(){
    buildModal(); renderModalState();
    modal.classList.add('on');
  }
  function closeSettings(){ if (modal) modal.classList.remove('on'); }

  var btnSet = document.getElementById('btnMultiPSettings');
  if (btnSet) btnSet.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); openSettings(); });
  setInterval(syncMiniSummary, 2000);

  window.__bmMultiP = {
    openSettings: openSettings,
    closeSettings: closeSettings,
    getCfg: function(){ return JSON.parse(JSON.stringify(cfg)); },
    setCfg: function(patch){
      cfg = Object.assign({}, cfg, patch || {});
      cfg.count = Math.max(1, Math.min(50, parseInt(cfg.count, 10) || 3));
      session = null;
      persistLocal(); pushServer(); renderModalState(); syncMiniSummary();
      return JSON.parse(JSON.stringify(cfg));
    },
    buildPlan: function(bvid, pages, startPage){ return buildPlan(bvid, pages, startPage); },
    getSession: function(){ return session ? JSON.parse(JSON.stringify(session)) : null; },
    getPlayed: function(){ return JSON.parse(JSON.stringify(played)); },
    markPlayedForTest: function(bv, p){ markPlayed(bv, p); },
    resetPlayedForTest: function(bv){ if (bv) clearPlayedFor(bv); else { played = {}; persistLocal(); pushServer({clearAll:true}); } },
    resetSession: function(){ session = null; }
  };
})();
