
(function(){
  if (window.__bmW12LongMixInit) return;
  window.__bmW12LongMixInit = true;

  var INTERVAL_MS = 2500;
  var FIRST_DELAY_MS = 350;
  var MAX_ERR = 4;
  var S = {
    key: '', timer: null, active: false, phase: 'idle',
    version: -1, updating: false, done: false, stableUntil: 0,
    requests: 0, errors: 0, applied: 0, ops: [], lastApply: null,
    lastError: '', stoppedReason: '', hintText: '', hintHideTimer: null,
    waiting: false, fullFallbacks: 0, lastStatusAt: 0
  };

  function $(id){ return document.getElementById(id); }
  function B(){ return window.__bmLyrBridge || null; }
  function M(){ return window.__bmMain || null; }
  function curKeyActual(){
    try{ var b = B(); if (b && b.curKey) return String(b.curKey); }catch(e){}
    try{ var m = M(); if (m && m.curKey) return String(m.curKey); }catch(e){}
    return '';
  }
  function curLyricObj(){
    try{ var b = B(); if (b && b.lyricObj) return b.lyricObj; }catch(e){}
    try{ var m = M(); if (m && m.lyricData) return m.lyricData; }catch(e){}
    return null;
  }
  function escH(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return c === '&' ? '&amp;' : (c === '<' ? '&lt;' : (c === '>' ? '&gt;' : (c === '"' ? '&quot;' : '&#39;')));
    });
  }
  function nowMs(){ try{ return Date.now(); }catch(e){ return 0; } }

  /* ---------------- 轻量提示 ---------------- */
  function setHint(text, kind, hideMs){
    try{
      var box = $('lyricBox');
      if (!box) return;
      var el = $('bmW12LmHint');
      if (!text){
        if (el) el.classList.remove('bm-w12-on');
        S.hintText = '';
        return;
      }
      if (!el){
        el = document.createElement('div');
        el.id = 'bmW12LmHint';
        el.setAttribute('role', 'status');
        el.setAttribute('aria-live', 'polite');
        box.appendChild(el);
      }
      if (el.textContent !== text) el.textContent = text;
      el.classList.toggle('bm-w12-err', kind === 'err');
      el.classList.toggle('bm-w12-done', kind === 'done');
      el.classList.add('bm-w12-on');
      S.hintText = text;
      if (S.hintHideTimer){ clearTimeout(S.hintHideTimer); S.hintHideTimer = null; }
      /* W64-P6：进度类提示（hideMs<=0，原来永不过期）也加 8s 兜底自动收起；轮询每 2.5s 会重新 setHint 刷新计时，
         拼接结束/中断/切后台后最多 8s 自动消失，不再一直挂在首页歌词框右上角。 */
      var _w64HideMs = (hideMs && hideMs > 0) ? hideMs : 8000;
      var tok = text;
      S.hintHideTimer = setTimeout(function(){
        try{
          if (S.hintText === tok){ var e2 = $('bmW12LmHint'); if (e2) e2.classList.remove('bm-w12-on'); S.hintText = ''; }
        }catch(e){}
      }, _w64HideMs);
    }catch(e){}
  }

  function showWaiting(ld){
    try{
      var box = $('lyricList');
      if (!box) return;
      if (box.querySelector('.lyric-line')) return; // 已有首曲歌词绝不覆盖
      var err = (ld && ld.error) ? String(ld.error) : '';
      var html = err
        ? '长视频歌词拼接失败：' + escH(err) + '<div class="asr-hint">可点「生成字幕」重试，或切换其它歌词源</div>'
        : '长视频歌词拼接中…<div class="asr-hint">正在识别第一首，马上先出首曲歌词</div>';
      if (box._w12WaitHtml === html) return;
      box._w12WaitHtml = html;
      box.innerHTML = '<div class="lyric-empty bm-w12-wait">' + html + '</div>';
      S.waiting = !err;
    }catch(e){}
  }
  function clearWaitingFlag(){ S.waiting = false; }

  /* ---------------- 面板/可见性守卫 ---------------- */
  function panelVisible(){
    if (document.visibilityState !== 'visible') return false;
    var b = B();
    try{ if (b && b.lyricShownNow === false) return false; }catch(e){}
    var box = $('lyricBox');
    if (!box) return false;
    if (box.classList.contains('hidden')) return false;
    try{
      var cs = getComputedStyle(box);
      if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
    }catch(e){}
    return true;
  }

  /* ---------------- 轮询控制 ---------------- */
  function stopPolling(reason){
    if (S.timer){ clearTimeout(S.timer); S.timer = null; }
    if (S.active) S.stoppedReason = String(reason || '');
    S.active = false;
    if (reason === 'key_changed' || reason === 'not_long_mix' || reason === 'panel_closed' || reason === 'hidden_page'){
      // 换歌/面板关闭/切源/页面隐藏：隐藏提示，不动已显示歌词
      setHint('', null, 0);
    } else if (reason === 'done' && /拼接中|正在识别/.test(String(S.hintText || ''))){
      /* W64-P6：pollTick 发现 long_mix_done 直接停轮询时（未走 onDone），清掉残留的「拼接中」进度提示 */
      setHint('', null, 0);
    }
  }

  function ensurePolling(key, reason){
    var k = String(key || curKeyActual() || '');
    var ld = curLyricObj();
    if (!k || !ld || !ld.long_mix) return false;
    if (ld.long_mix_done && !ld.updating) { return false; }
    if (S.active && S.key === k){ return true; }
    S.key = k; S.active = true; S.errors = 0; S.lastError = '';
    S.stoppedReason = ''; S.phase = 'polling';
    S.version = (ld.long_mix_version != null) ? Number(ld.long_mix_version) || 0 : -1;
    if (S.timer){ clearTimeout(S.timer); S.timer = null; }
    S.timer = setTimeout(function(){ pollTick(); }, FIRST_DELAY_MS);
    return true;
  }

  function scheduleNext(ms){
    if (!S.active) return;
    if (S.timer){ clearTimeout(S.timer); }
    S.timer = setTimeout(function(){ pollTick(); }, ms);
  }

  function pollTick(){
    S.timer = null;
    if (!S.active) return;
    var key = S.key;
    if (!key || key !== curKeyActual()){ stopPolling('key_changed'); return; }
    var ld = curLyricObj();
    if (!ld || !ld.long_mix){ stopPolling('not_long_mix'); return; }
    if (ld.long_mix_done && !ld.updating){ stopPolling('done'); return; }
    if (document.visibilityState !== 'visible'){ stopPolling('hidden_page'); return; }
    if (!panelVisible()){ stopPolling('panel_closed'); return; }
    S.requests++;
    var since = (S.version != null && S.version >= 0) ? S.version : 0;
    var url = '/api/lyric/long_mix/status?key=' + encodeURIComponent(key) + '&since=' + encodeURIComponent(String(since));
    fetch(url, { cache: 'no-store' }).then(function(r){
      if (!r || !r.ok) throw new Error('HTTP ' + (r ? r.status : 0));
      return r.json();
    }).then(function(st){
      if (!S.active || S.key !== key) return;
      if (curKeyActual() !== key){ stopPolling('key_changed'); return; }
      S.errors = 0;
      S.lastStatusAt = nowMs();
      handleStatus(st, key);
      if (S.active) scheduleNext(INTERVAL_MS);
    }).catch(function(err){
      if (!S.active || S.key !== key) return;
      S.errors++;
      S.lastError = String((err && err.message) || err || 'network');
      var ld2 = curLyricObj();
      var hasLines = !!(ld2 && ((ld2.lines && ld2.lines.length) || (ld2._lines && ld2._lines.length)));
      if (S.errors >= MAX_ERR){
        // 连续失败：停止轮询并降级保留已有歌词，绝不空白
        if (ld2){
          ld2.updating = false; ld2.smart_pending = false;
          ld2.long_mix_error = '状态轮询失败：' + S.lastError;
          if (!ld2.long_mix_done) ld2.long_mix_state = 'error';
        }
        if (hasLines) setHint('歌词拼接进度暂时中断，已保留当前 ' + ((ld2.lines || ld2._lines || []).length) + ' 句', 'err', 7000);
        else { showWaiting({ error: '状态轮询失败，可稍后重试' }); setHint('歌词拼接进度暂时中断', 'err', 7000); }
        S.phase = 'error';
        stopPolling('error');
        return;
      }
      // 单次失败：保留当前歌词，稍后重试
      if (hasLines) setHint('长视频歌词拼接中 ' + ((ld2.lines || ld2._lines || []).length) + ' 句…', null, 0);
      scheduleNext(Math.min(6000, INTERVAL_MS + S.errors * 700));
    });
  }

  /* ---------------- 状态处理 ---------------- */
  function handleStatus(st, key){
    var ld = curLyricObj();
    if (!ld) return;
    if (!st || typeof st !== 'object'){
      S.errors++;
      if (S.errors >= MAX_ERR){ stopPolling('error'); }
      return;
    }
    if (st.key && key && String(st.key) !== String(key)) return;
    var lines = (st.lines && Array.isArray(st.lines)) ? st.lines
      : ((st.result && Array.isArray(st.result.lines)) ? st.result.lines : []);
    var done = !!st.done;
    var err = String(st.error || '');
    var updating = !!(st.updating || st.running) && !done && !err;
    var version = Number(st.version != null ? st.version : (st.long_mix_version || 0)) || 0;
    if (version > 0) S.version = version;
    if (st.stable_until != null) S.stableUntil = Number(st.stable_until) || 0;

    // 1) 有歌词 → 增量应用（不重建面板、不清空首曲）
    if (lines.length){
      applyLinesIncremental(lines, st);
    }

    // 2) 元数据/固化状态同步
    ld.long_mix = true;
    if (version > 0) ld.long_mix_version = version;
    ld.stable_until = S.stableUntil;
    ld.updating = !!updating;
    ld.partial = !!updating;
    ld.long_mix_done = !!(done && !err);
    ld.long_mix_state = String(st.state || (done ? (err ? 'error' : 'done') : 'running'));
    ld.smart_pending = !!updating;
    if (err){ ld.long_mix_error = err; } else if ('long_mix_error' in ld){ try{ delete ld.long_mix_error; }catch(e){ ld.long_mix_error = ''; } }
    if (st.tier) ld.long_mix_tier = st.tier;
    if (st.tier_label) ld.long_mix_tier_label = st.tier_label;
    if (st.stage) ld.long_mix_stage = st.stage;

    var curCount = ((ld.lines && ld.lines.length) || (ld._lines && ld._lines.length) || lines.length || 0);

    if (done){
      S.done = true; S.updating = false;
      if (err && !curCount){
        S.phase = 'error';
        ld.long_mix_done = false;
        showWaiting({ error: err });
        setHint('歌词拼接失败：' + err.slice(0, 42), 'err', 8000);
        stopPolling('error');
        return;
      }
      if (err){
        S.phase = 'error';
        onDone(ld, curCount, err, true);
      } else {
        S.phase = 'done';
        onDone(ld, curCount, '', false);
      }
      stopPolling('done');
      return;
    }
    if (err && !updating){
      S.phase = 'error';
      if (curCount){
        onDone(ld, curCount, err, true);
        stopPolling('error');
        return;
      }
      S.updating = false;
      ld.updating = false; ld.smart_pending = false;
      showWaiting({ error: err });
      setHint('歌词拼接失败：' + err.slice(0, 42), 'err', 8000);
      stopPolling('error');
      return;
    }
    // 进行中
    S.done = false; S.updating = true; S.phase = 'updating';
    if (curCount){
      setHint('长视频歌词拼接中 ' + curCount + ' 句…', null, 0);
      clearWaitingFlag();
    } else {
      showWaiting(ld);
      setHint('长视频歌词拼接中…', null, 0);
    }
    try{ if (window.BmLyricCore && typeof window.BmLyricCore.kick === 'function') window.BmLyricCore.kick(true); }catch(e){}
  }

  function onDone(ld, n, err, degraded){
    // 全量兜底：若因外部重绘导致行数不一致，才做一次全量刷新（正常走增量保持滚动/高亮）
    try{
      var box = $('lyricList');
      var domN = box ? box.querySelectorAll('.lyric-line').length : 0;
      if (ld && ld.lines && ld.lines.length && domN !== ld.lines.length){
        S.fullFallbacks++;
        var b = B();
        if (b && typeof b.renderLyric === 'function') b.renderLyric();
      }
    }catch(e){}
    try{
      var el = $('lyricSrc');
      if (el && ld){
        var srcName = String(ld.source_name || '长视频动态拼接歌词');
        el.textContent = '歌词来源：' + srcName + ' · 已拼接 ' + n + ' 句' + (degraded ? '（降级补齐）' : '（已固化）') + ' ▾';
      }
    }catch(e){}
    setHint((err ? ('长视频歌词拼接完成（部分 ' + n + ' 句）') : ('长视频歌词拼接完成 ' + n + ' 句')), err ? 'err' : 'done', 3600);
    refreshRenderers();
  }

  function refreshRenderers(){
    try{ if (window.__bmW5Multi && typeof window.__bmW5Multi.refresh === 'function') window.__bmW5Multi.refresh(); }catch(e){}
    try{ if (window.BmLyricCore && typeof window.BmLyricCore.kick === 'function') window.BmLyricCore.kick(true); }catch(e){}
  }

  /* ---------------- 增量应用（append / replace_tail） ---------------- */
  function normLines(arr){
    var out = [];
    if (!Array.isArray(arr)) return out;
    for (var i = 0; i < arr.length; i++){
      var x = arr[i];
      if (Array.isArray(x)){
        out.push([Number(x[0]) || 0, String(x[1] == null ? '' : x[1])]);
      } else if (x && typeof x === 'object'){
        out.push([Number(x.t != null ? x.t : x[0]) || 0, String(x.text != null ? x.text : (x[1] == null ? '' : x[1]))]);
      }
    }
    return out;
  }

  function rowHtml(i, lineObj, ld){
    var raw = lineObj && lineObj.text != null ? String(lineObj.text) : '';
    var disp = raw;
    try{ var b = B(); if (b && typeof b.cleanText === 'function') disp = String(b.cleanText(raw) || ''); }catch(e){}
    var txt = escH(disp);
    var isCredit = false;
    try{ isCredit = !!(window.__bmIsCreditLine && window.__bmIsCreditLine(raw)); }catch(e){}
    var ph = (lineObj && lineObj.phon && !isCredit) ? String(lineObj.phon).trim() : '';
    var phonHtml = '<div class="uni-phon fxs-univ-phon"' + (ph ? '' : ' style="display:none"') + '>' + escH(ph) + '</div>';
    var trHtml = '';
    try{ trHtml = (typeof window.__bmTrRowHtml === 'function') ? String(window.__bmTrRowHtml(i, lineObj) || '') : ''; }catch(e){}
    return '<div class="lyric-line bm-uni' + (isCredit ? ' is-credit' : '') + '" data-i="' + i + '">'
      + phonHtml
      + '<span class="ll-wrap uni-lwrap"><span class="ll-b fxs-univ-b">' + txt + '</span><span class="ll-f fxs-univ-f" aria-hidden="true">' + txt + '</span></span>'
      + trHtml
      + '</div>';
  }

  function buildLineObjs(ld, newLines, oldObjs){
    var n = newLines.length;
    var origPh = Array.isArray(ld.phonetics) ? ld.phonetics : null;
    var out = new Array(n);
    for (var i = 0; i < n; i++){
      var t = newLines[i][0], text = newLines[i][1];
      var old = (oldObjs && i < oldObjs.length) ? oldObjs[i] : null;
      var reuse = !!(old && Math.abs((Number(old.t) || 0) - t) < 1e-6 && String(old.text == null ? '' : old.text) === text);
      var obj;
      if (reuse){
        obj = old;
      } else {
        obj = { t: t, text: text, end: 0, phon: '', phonLang: '' };
      }
      var next = newLines[i + 1];
      obj.end = (next && next[0] > t) ? next[0] : (t + 6);
      if (!reuse){
        var pe = (origPh && i < origPh.length) ? origPh[i] : null;
        if (Array.isArray(pe)){ obj.phon = String(pe[0] == null ? '' : pe[0]); obj.phonLang = String(pe[1] || ''); }
        else if (pe != null && pe !== ''){ obj.phon = String(pe); }
      }
      out[i] = obj;
    }
    return out;
  }

  function applyLinesIncremental(rawLines, st){
    var ld = curLyricObj();
    if (!ld) return false;
    var newLines = normLines(rawLines);
    if (!newLines.length) return false;
    var prev = normLines(ld.lines || ld._lines || []);
    var k = 0, mn = Math.min(prev.length, newLines.length);
    while (k < mn && Math.abs(prev[k][0] - newLines[k][0]) < 1e-6 && prev[k][1] === newLines[k][1]) k++;
    var op;
    if (!prev.length) op = 'initial';
    else if (k === prev.length) op = (k === newLines.length) ? 'noop' : 'append';
    else op = 'replace_tail';
    if (op === 'noop'){
      // 行未变化：只更新 _lines 引用（防御外部改动）并返回
      if (ld._lines && ld._lines.length !== newLines.length) ld._lines = buildLineObjs(ld, newLines, ld._lines);
      return false;
    }
    var box = $('lyricList');
    var oldRows = box ? box.querySelectorAll('.lyric-line') : [];

    // 首次出词（或等待占位/外部清空后）：走现有全量渲染入口一次（此前没有可保留的歌词行）
    if (op === 'initial' || !oldRows.length){
      ld.lines = newLines.map(function(x){ return [x[0], x[1]]; });
      var objs = buildLineObjs(ld, newLines, ld._lines || []);
      ld._lines = objs;
      if (Array.isArray(ld.phonetics)){
        var ph = ld.phonetics.slice(0, newLines.length);
        while (ph.length < newLines.length) ph.push(null);
        ld.phonetics = ph;
      }
      ld._ktv = objs.map(function(o){ return Object.assign({}, o); });
      if (!ld.has_time) ld.has_time = true;
      if (!ld.source_name) ld.source_name = '长视频动态拼接歌词';
      try{
        var b = B();
        if (b && typeof b.renderLyric === 'function') b.renderLyric();
      }catch(e){}
      clearWaitingFlag();
      S.applied++;
      S.ops.push(op);
      S.lastApply = { op: op, index: 0, added: newLines.length, total: newLines.length,
                      replace_tail_from: null, version: (st && (st.version || st.long_mix_version)) || 0 };
      refreshRenderers();
      return true;
    }

    // DOM 与数据不同步时，仅做一次一致性全量渲染（极少数外部重绘场景）
    if (oldRows.length !== prev.length){
      S.fullFallbacks++;
      ld.lines = newLines.map(function(x){ return [x[0], x[1]]; });
      ld._lines = buildLineObjs(ld, newLines, ld._lines || []);
      try{ var b2 = B(); if (b2 && typeof b2.renderLyric === 'function') b2.renderLyric(); }catch(e){}
      S.applied++; S.ops.push('resync'); S.lastApply = { op: 'resync', index: 0, added: newLines.length, total: newLines.length, replace_tail_from: null };
      refreshRenderers();
      return true;
    }

    // 增量：替换数据引用（前缀对象复用保持 phon/end 等），DOM 只动尾部
    var oldObjs = ld._lines || [];
    var newObjs = buildLineObjs(ld, newLines, oldObjs);
    var origPh = Array.isArray(ld.phonetics) ? ld.phonetics : null;
    if (origPh){
      var nph = origPh.slice(0, newLines.length);
      while (nph.length < newLines.length) nph.push(null);
      ld.phonetics = nph;
    }
    ld.lines = newLines.map(function(x){ return [x[0], x[1]]; });
    ld._lines = newObjs;
    // KTV/壁纸用的 _ktv 同步（保持同一份行，过滤制作信息）
    try{
      var ktv = [];
      for (var qi = 0; qi < newObjs.length; qi++){
        var o = newObjs[qi];
        var isCr = false;
        try{ isCr = !!(window.__bmIsCreditLine && window.__bmIsCreditLine(o.text)); }catch(e){}
        if (isCr) continue;
        var cp = Object.assign({}, o);
        try{ var bb = B(); if (bb && typeof bb.cleanText === 'function') cp.text = String(bb.cleanText(o.text) || o.text); }catch(e){}
        if (cp.text) ktv.push(cp);
      }
      ld._ktv = ktv.length ? ktv : newObjs.map(function(x){ return Object.assign({}, x); });
    }catch(e){}

    if (op === 'append'){
      var addHtml = '';
      for (var i = prev.length; i < newLines.length; i++) addHtml += rowHtml(i, newObjs[i], ld);
      try{ if (addHtml && box) box.insertAdjacentHTML('beforeend', addHtml); }catch(e){}
      S.lastApply = { op: 'append', index: prev.length, added: newLines.length - prev.length,
                      total: newLines.length, replace_tail_from: null,
                      version: (st && (st.version || st.long_mix_version)) || 0 };
    } else {
      // replace_tail：只删除 index>=k 的尾部行节点，再追加 tail
      var delFrom = k;
      try{
        for (var ri = oldRows.length - 1; ri >= delFrom; ri--){
          if (oldRows[ri] && oldRows[ri].parentNode) oldRows[ri].parentNode.removeChild(oldRows[ri]);
        }
      }catch(e){}
      var tailHtml = '';
      for (var j = k; j < newLines.length; j++) tailHtml += rowHtml(j, newObjs[j], ld);
      try{ if (tailHtml && box) box.insertAdjacentHTML('beforeend', tailHtml); }catch(e){}
      var rtFrom = null;
      try{ rtFrom = prev[k] ? prev[k][0] : (newLines[k] ? newLines[k][0] : null); }catch(e){}
      S.lastApply = { op: 'replace_tail', index: k, added: Math.max(0, newLines.length - k),
                      removed: Math.max(0, prev.length - k), total: newLines.length,
                      replace_tail_from: rtFrom, version: (st && (st.version || st.long_mix_version)) || 0 };
    }
    clearWaitingFlag();

    // 只更新高亮/滚动兜底：append 时新行都在当前行之后，保持当前 .cur / 滚动 / 进度不动；
    // replace_tail 可能删到当前/即将播放的行，才调用现有 updateMainList 重算高亮（idx 未变时内部早退不滚动）。
    try{
      if (op !== 'append'){
        var au = $('audio');
        var tNow = au ? (Number(au.currentTime) || 0) : 0;
        var b3 = B();
        if (b3 && typeof b3.updateMainList === 'function') b3.updateMainList(tNow);
      }
    }catch(e){}
    refreshRenderers();
    S.applied++;
    S.ops.push(op);
    if (S.ops.length > 40) S.ops.shift();
    return true;
  }

  /* ---------------- 兼容现有入口挂钩 ---------------- */
  // 1) loadLyric 成功/等待分支：长混剪响应 smart_pending=true → 由本模块接管轮询（不启动旧的 smart_pending 轮询）
  var origStart = window.__bmSmartPendingStart;
  window.__bmSmartPendingStart = function(k){
    try{
      var ld = curLyricObj();
      var key = String(k || curKeyActual() || '');
      if (ld && ld.long_mix && (!key || key === curKeyActual())){
        if (ld.long_mix_done && !ld.updating){ return; }
        ensurePolling(key, 'loadLyric');
        // loadLyric 等待分支会同步调用 renderLyric(false, '正在后台智能校准…')；
        // 下一拍替换为低调的「长视频歌词拼接中」占位，不空白、不启动 asrAuto
        setTimeout(function(){
          try{
            var l2 = curLyricObj();
            if (!l2 || !l2.long_mix) return;
            if (!(l2.lines && l2.lines.length)){
              if (l2.error && l2.long_mix_state === 'error' && !l2.updating){
                showWaiting({ error: l2.error });
                setHint('歌词拼接失败：' + String(l2.error).slice(0, 42), 'err', 8000);
              } else {
                showWaiting(l2);
                setHint('长视频歌词拼接中…', null, 0);
              }
            } else {
              setHint('长视频歌词拼接中 ' + l2.lines.length + ' 句…', null, 0);
            }
          }catch(e){}
        }, 0);
        return;
      }
    }catch(e){}
    if (typeof origStart === 'function') return origStart.apply(this, arguments);
  };

  // 2) loadLyric 每次开始 / 切歌 / 换源都会调用 __bmSmartPendingStop → 同步停止本模块轮询
  var origStop = window.__bmSmartPendingStop;
  window.__bmSmartPendingStop = function(){
    try{ stopPolling('smart_stop'); }catch(e){}
    if (typeof origStop === 'function') return origStop.apply(this, arguments);
  };

  // 3) 外部通过 __bmApplyLyricRes 应用长混剪结果时（含 W7 歌词热刷新 applyRefreshedLyric）：
  //    - 进行中的长混剪：不整面板重建，改走增量应用；较旧的部分结果直接忽略（不回退、不闪跳）；
  //    - 已完成后收到同/更新版完整结果：交回原入口做一次全量固化刷新；较旧结果忽略；
  //    - 外部应用后若仍在更新则续上轮询。
  var origApply = window.__bmApplyLyricRes;
  if (typeof origApply === 'function'){
    window.__bmApplyLyricRes = function(res, key){
      try{
        var r = res;
        if (r && !Array.isArray(r.lines) && r.lyric && Array.isArray(r.lyric.lines)) r = r.lyric;
        if (r && !Array.isArray(r.lines) && r.result && Array.isArray(r.result.lines)) r = r.result;
        var k = String(key || curKeyActual() || '');
        var ld = curLyricObj();
        if (r && Array.isArray(r.lines) && ld && ld.long_mix && r.long_mix && k === curKeyActual()){
          var pv = Number(r.long_mix_version != null ? r.long_mix_version : (r.version || 0)) || 0;
          var cv = Number(ld.long_mix_version || 0) || 0;
          var curN = (ld.lines && ld.lines.length) || (ld._lines && ld._lines.length) || 0;
          var box = $('lyricList');
          var domN = box ? box.querySelectorAll('.lyric-line').length : 0;
          var isDoneNow = !!(ld.long_mix_done && !ld.updating);
          var pDone = !!(r.done || r.long_mix_done) && !r.updating;
          var stale = (pv > 0 && cv > 0 && pv < cv) || (!pDone && r.lines.length < curN);
          if (stale){
            if (!isDoneNow) ensurePolling(k, 'staleRefresh');
            return true;
          }
          if (domN > 0 && curN > 0 && !isDoneNow && !pDone){
            applyLinesIncremental(r.lines, { version: pv || cv });
            if (pv > cv) ld.long_mix_version = pv;
            if (r.stable_until != null) ld.stable_until = Number(r.stable_until) || 0;
            ensurePolling(k, 'refresh');
            return true;
          }
          // 已完成后收到同/更新版完整结果 → 落到下方原入口做一次全量固化刷新（保留进度）
        }
      }catch(e){}
      var ok = false;
      try{ ok = origApply.apply(this, arguments); }catch(e){ ok = false; }
      try{
        var ld2 = curLyricObj();
        if (ok && ld2 && ld2.long_mix && !(ld2.long_mix_done && !ld2.updating)){
          ensurePolling(key || curKeyActual(), 'applyRes');
        }
      }catch(e){}
      return ok;
    };
  }

  // 4) 页面重新可见 / 用户点开歌词（从隐藏恢复）时续上轮询
  document.addEventListener('visibilitychange', function(){
    try{
      if (document.visibilityState !== 'visible'){
        if (S.active) stopPolling('hidden_page');
        return;
      }
      var ld = curLyricObj();
      var k = curKeyActual();
      if (ld && ld.long_mix && !(ld.long_mix_done && !ld.updating) && panelVisible()){
        ensurePolling(k, 'visible');
      }
    }catch(e){}
  });

  document.addEventListener('click', function(e){
    try{
      var t = e.target;
      var hitToggle = !!(t && t.closest && (t.closest('#btnLyric') || t.closest('#btnLyricHide')));
      var hitBox = !!(t && t.closest && t.closest('#lyricBox'));
      if (hitToggle || hitBox){
        setTimeout(function(){
          try{
            var ld = curLyricObj();
            var k = curKeyActual();
            if (!(ld && ld.long_mix && !(ld.long_mix_done && !ld.updating))) return;
            if (panelVisible()){
              if (!S.active) ensurePolling(k, 'user_show');
            } else if (S.active){
              stopPolling('panel_closed');
            }
          }catch(e2){}
        }, 260);
      }
    }catch(e){}
  }, true);

  // 5) 测试 / 调试 API
  function getState(){
    var ld = curLyricObj();
    return {
      version: '12.0.0',
      key: S.key, active: S.active, phase: S.phase, requests: S.requests, errors: S.errors,
      applied: S.applied, ops: S.ops.slice(), lastApply: S.lastApply ? JSON.parse(JSON.stringify(S.lastApply)) : null,
      versionSeen: S.version, updating: S.updating, done: S.done, stableUntil: S.stableUntil,
      stoppedReason: S.stoppedReason, lastError: S.lastError, hintText: S.hintText,
      waiting: S.waiting, fullFallbacks: S.fullFallbacks, intervalMs: INTERVAL_MS, firstDelayMs: FIRST_DELAY_MS,
      curKey: curKeyActual(),
      lyricLongMix: !!(ld && ld.long_mix), lyricUpdating: !!(ld && ld.updating),
      lyricDone: !!(ld && ld.long_mix_done), linesCount: (ld && ld.lines) ? ld.lines.length : 0
    };
  }

  window.__bmW12LongMix = {
    version: '12.0.0',
    getState: getState,
    isLongMixCurrent: function(){ var ld = curLyricObj(); return !!(ld && ld.long_mix); },
    start: function(k){ return ensurePolling(k || curKeyActual(), 'api'); },
    stop: function(reason){ stopPolling(reason || 'api'); return true; }
  };
})();
