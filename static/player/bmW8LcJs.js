
(function(){
  if (window.__bmW8LcInit) return;
  window.__bmW8LcInit = true;

  var PANEL_ID = 'bmLyricConsolePanel';
  var ENTRY_ID = 'bmLyricConsoleBtn';
  var PLATS = [
    ['bilibili', 'B站字幕'], ['bcut', 'B站云字幕'], ['bitran', 'B站AI翻译'],
    ['netease', '网易云'], ['lrclib', 'LRCLIB'], ['kugou', '酷狗'],
    ['kuwo', '酷我'], ['migu', '咪咕'], ['asr', '本机识别']
  ];
  var BUDGET_DESC = {
    eco: '省资源：后台只做最低限度处理，尽量不占显卡。',
    balanced: '自动均衡（推荐）：程序根据显卡负载自动调度，高负载时自动让路。',
    fast: '极速优先：手动生成时优先分配最高性能预算，尽快完成当前曲。'
  };
  var BUDGET_LABEL = { eco: '省资源', balanced: '自动均衡', fast: '极速优先' };

  function $(id){ return document.getElementById(id); }
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function main(){ return window.__bmMain || null; }
  function curKey(){
    try{ var m = main(); return (m && m.curKey) || ''; }catch(e){ return ''; }
  }
  function getLyricObj(){
    try{
      var b = window.__bmLyrBridge;
      if (b && b.lyricObj) return b.lyricObj;
    }catch(e){}
    try{ var m = main(); return (m && m.lyricData) || null; }catch(e2){ return null; }
  }
  function isPanelOpen(){
    var p = $(PANEL_ID);
    return !!(p && p.classList && p.classList.contains('bmlt-on'));
  }
  function toastSafe(msg, ms){
    try{
      if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(msg, ms || 2400); return; }
    }catch(e){}
    try{ if (typeof window.toast === 'function') window.toast(msg, ms || 2400); }catch(e2){}
  }
  function fmtSec(sec){
    if (sec == null || !isFinite(Number(sec))) return '--:--';
    var n = Math.max(0, Math.round(Number(sec)));
    return Math.floor(n / 60) + ':' + String(n % 60).padStart(2, '0');
  }
  function setStatusEl(id, text, tone){
    var el = $(id);
    if (!el) return;
    el.textContent = text == null ? '' : String(text);
    el.className = 'bmlc2-status' + (tone ? (' ' + tone) : '');
  }
  function setSrcStatus(t, tone){ setStatusEl('bmLc2SrcStatus', t, tone); }
  function setRetimeStatus(t, tone){ setStatusEl('bmLc2RetimeStatus', t, tone); }
  function setSrStatus(t, tone){ setStatusEl('bmLc2SrStatus', t, tone); }
  function setSidStatus(t, tone){ setStatusEl('bmLc2SidStatus', t, tone); }

  var state = {
    panelOpen: false,
    platOn: null,
    platDeb: null,
    srcReq: '',
    srcCache: null,
    srcData: null,
    srcQ: '',
    srcBusy: '',
    candOpen: '',
    candCache: {},
    rematchBusy: false,
    retimeBusy: false,
    srBusy: false,
    cfgLoaded: false,
    budget: 'balanced'
  };
  var sg = { key: '', running: false, appliedSig: '', timer: null, seq: 0, startTs: 0, lastPct: 0, idleHits: 0 };
  var sid = { key: '', active: false, timer: null, seq: 0 };
  var bodyMo = null;

  /* ==================== 平台多选（与旧 .lp-plat 保持同一份勾选值） ==================== */
  function readPlatChecked(v){
    var cb = document.querySelector('.lp-plat[value="' + v + '"]');
    return cb ? !!cb.checked : true;
  }
  function initPlatState(){
    state.platOn = {};
    for (var i = 0; i < PLATS.length; i++){
      state.platOn[PLATS[i][0]] = readPlatChecked(PLATS[i][0]);
    }
  }
  function checkedPlatforms(){
    var out = [];
    for (var i = 0; i < PLATS.length; i++){
      var id = PLATS[i][0];
      var on = (state.platOn && typeof state.platOn[id] === 'boolean') ? state.platOn[id] : readPlatChecked(id);
      if (on) out.push(id);
    }
    return out;
  }
  function syncPlatChips(){
    var box = $('bmLc2Plats');
    if (!box) return;
    var chips = box.querySelectorAll('.bmlc2-chip[data-plat]');
    for (var i = 0; i < chips.length; i++){
      var v = chips[i].getAttribute('data-plat');
      var on = !!(state.platOn && state.platOn[v]);
      chips[i].classList.toggle('on', on);
      chips[i].setAttribute('aria-pressed', on ? 'true' : 'false');
      // 同步旧隐藏复选框的值（不派发 change，避免触发旧逻辑打开 lyricSrcPop）
      var cb = document.querySelector('.lp-plat[value="' + v + '"]');
      if (cb && !!cb.checked !== on) cb.checked = on;
    }
  }
  function scheduleProbe(){
    if (state.platDeb) clearTimeout(state.platDeb);
    state.platDeb = setTimeout(function(){
      state.platDeb = null;
      var q = ($('bmLc2Q') && $('bmLc2Q').value || '').trim();
      probeSources(q, { force: true });
    }, 200);
  }

  /* ==================== ① 找歌词 / 换源：内联结果列表 ==================== */
  function looksBadTimeline(j){
    if (!j) return false;
    var pairs = extractPairs(j);
    if (pairs.length < 4) return false;
    if (j.time_ok === false) return true;
    var firstT = pairs[0][0], lastT = pairs[pairs.length - 1][0];
    var span = lastT - firstT;
    var dur = Number(j.part_duration || j.duration || 0);
    if (span < 8 || (dur > 40 && span < dur * 0.22)) return true;
    return false;
  }
  function extractPairs(ld){
    var raw = (ld && ((ld._lines && ld._lines.length) ? ld._lines : ld.lines)) || [];
    var pairs = [];
    for (var i = 0; i < raw.length; i++){
      var l = raw[i]; if (!l) continue;
      var t = (typeof l.t !== 'undefined') ? Number(l.t) : Number(l[0]);
      var txt = (typeof l.text !== 'undefined') ? String(l.text || '').trim() : String(l[1] || '').trim();
      if (isFinite(t) && txt) pairs.push([t, txt]);
    }
    return pairs;
  }
  function lyricLineTexts(ld){
    var texts = [];
    var raw = (ld && ((ld.lines && ld.lines.length) ? ld.lines : ld._lines)) || [];
    for (var i = 0; i < raw.length; i++){
      var x = raw[i]; if (!x) continue;
      var tx = Array.isArray(x) ? String(x[1] == null ? '' : x[1]) : String(x.text == null ? '' : x.text);
      tx = tx.trim();
      if (tx) texts.push(tx);
    }
    return texts;
  }
  function applyLyricResult(j, key){
    if (!j) return false;
    try{ var m0 = main(); if (m0 && m0.delLyricCache) m0.delLyricCache(key); }catch(e){}
    var ok = false;
    try{
      if (typeof window.__bmApplyLyricRes === 'function') ok = !!window.__bmApplyLyricRes(j, key);
    }catch(e2){ ok = false; }
    if (!ok){
      try{
        var m = main();
        if (m && typeof m.applyLyric === 'function'){ m.applyLyric(j, key); ok = true; }
      }catch(e3){ ok = false; }
    }
    try{ if (window.__bmW5Multi && typeof window.__bmW5Multi.refresh === 'function') window.__bmW5Multi.refresh(); }catch(e4){}
    try{ if (typeof window.__bmRefreshLyric === 'function') window.__bmRefreshLyric(); }catch(e5){}
    try{ var m2 = main(); if (m2 && typeof m2.renderNow === 'function') m2.renderNow(); }catch(e6){}
    return ok;
  }
  function updateCurSrc(){
    sgSetSrcInfo();
    var el = $('bmLcCurSrc');
    if (!el) return;
    var ld = getLyricObj() || {};
    var t = '';
    if (ld && (ld.source_name || ld.source)){
      t = String(ld.source_name || ld.source || '') + (ld.match ? (' · ' + String(ld.match)) : '');
    }
    if (!t){
      var srcEl = $('lyricSrc');
      var raw = srcEl ? String(srcEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
      if (raw) t = raw.replace(/^歌词来源：/, '').replace(/\s*▾.*$/, '').replace(/\s*·\s*按选定文本.*$/, '');
    }
    el.textContent = t || '未知（尚未匹配歌词）';
    try{
      if (el.title !== el.textContent) el.title = el.textContent;
      var bar = el.parentNode;
      if (bar && bar.setAttribute) bar.title = '当前歌词：' + el.textContent;
    }catch(e0){}
  }
  function sourceRowHtml(s, isCur){
    var isBcut = s.id === 'bcut';
    var dot = isBcut ? (s.generating ? '#f5b83d' : '#23ade5') : (!s.ok ? '#667788' : (!s.has_time || s.time_ok === false) ? '#f5b83d' : '#4ade80');
    var cls = 'bmlc2-srow' + (isCur ? ' cur' : '') + ((!s.ok && !isBcut) ? ' bad' : '');
    var cnt = '';
    var actBtn = '';
    if (s.ok){
      if (s.has_time === false) cnt = (Number(s.count) || 0) + ' 行纯文本';
      else cnt = (Number(s.count) || 0) + ' 行';
    } else if (isBcut){
      cnt = s.generating ? '生成中…' : '';
      if (!s.generating) actBtn = '<button type="button" class="bmlc2-btn sm bmlc2-go" data-gen-src="bcut" title="点我实时生成：必剪云端识别，约十几秒">实时生成</button>';
    } else {
      cnt = '未命中';
    }
    var meta2 = '';
    if (s.ok && s.has_time !== false){
      if (s.lyric_span != null && isFinite(Number(s.lyric_span))) meta2 += '长 ' + fmtSec(s.lyric_span);
      if (s.coverage != null && isFinite(Number(s.coverage))){
        meta2 += (meta2 ? ' · ' : '') + '覆盖 ' + Math.round(Number(s.coverage) * 100) + '%';
      }
      if (s.last_time != null && isFinite(Number(s.last_time))){
        meta2 += (meta2 ? ' · ' : '') + '末行 ' + fmtSec(s.last_time);
      }
    }
    var sub = s.ok
      ? ((s.reason ? s.reason + ' · ' : '') + (s.match || ''))
      : (isBcut ? (s.generating ? (s.reason || '云端识别中') : '必剪云端识别 · 约十几秒') : (s.reason || '未搜到'));
    if (sub && meta2) sub += ' · ' + meta2; else if (meta2) sub = meta2;
    var libPid = (s.id === 'netease' || s.id === 'kugou' || s.id === 'kuwo' || s.id === 'migu' || s.id === 'lrclib');
    var canVer = libPid || (s.ok && !s.plain && s.id !== 'asr' && s.id !== 'bilibili' && !isBcut);
    var tagWarn = '';
    if (s.ok && (!s.has_time || s.time_ok === false)) tagWarn = '<span class="bmlc2-tag warn">' + (s.has_time === false ? '纯文本' : '轴可能不准') + '</span>';
    var verBtn = canVer ? '<button type="button" class="bmlc2-btn sm bmlc2-ver" data-ver-src="' + esc(s.id) + '" title="查看该平台匹配到的全部候选版本，点选使用">换版本</button>' : '';
    var right = (cnt ? '<span class="bmlc2-cnt">' + esc(cnt) + '</span>' : '') + (verBtn || actBtn);
    return ''
      + '<div class="' + cls + '" data-src="' + esc(s.id) + '" data-ht="' + (s.ok && s.has_time !== false ? '1' : '0') + '" data-ok="' + (s.ok ? '1' : '0') + '">'
      +   '<span class="bmlc2-dot" style="background:' + dot + '"></span>'
      +   '<div class="bmlc2-sinfo">'
      +     '<div class="bmlc2-sname"><span class="bmlc2-snm">' + esc(s.name || s.id) + '</span>'
      +       (isCur ? '<span class="bmlc2-tag cur">当前</span>' : '') + tagWarn
      +     '</div>'
      +     '<div class="bmlc2-smeta" title="' + esc(sub || '') + '">' + esc(sub || '') + '</div>'
      +   '</div>'
      +   '<div class="bmlc2-sright"' + (right ? '' : ' hidden') + '>' + right + '</div>'
      + '</div>';
  }
  function renderSources(sources, q){
    var box = $('bmLc2SrcList');
    if (!box) return;
    var openCands = null;
    try{ openCands = box.querySelector('.bmlc2-cands'); }catch(_oc0){}
    state.srcData = sources || [];
    state.srcQ = q || '';
    var ld = getLyricObj() || {};
    var curSrc = ld.source || '';
    if (!sources || !sources.length){
      box.innerHTML = '<div class="bmlc2-empty">没有找到可用歌词源，可换关键词再搜，或直接点下方「生成字幕（智能一键）」。</div>';
      return;
    }
    var html = '';
    for (var i = 0; i < sources.length; i++){
      var s = sources[i];
      var isCur = (s.id === curSrc);
      html += sourceRowHtml(s, isCur);
    }
    box.innerHTML = html;
    if (openCands && state.candOpen) placeOpenCands(openCands);
  }
  function findSourceInState(srcId){
    var arr = state.srcData || [];
    for (var i = 0; i < arr.length; i++){ if (arr[i] && arr[i].id === srcId) return arr[i]; }
    return null;
  }
  function probeSources(q, opts){
    opts = opts || {};
    var key = curKey();
    var box = $('bmLc2SrcList');
    if (!key){
      setSrcStatus('先播放一首歌再搜索或换歌词源', 'err');
      if (box) box.innerHTML = '<div class="bmlc2-empty">播放一首歌后，这里会列出各平台匹配到的歌词版本。</div>';
      return;
    }
    var checked = checkedPlatforms();
    if (!checked.length){
      setSrcStatus('请至少勾选一个歌词平台', 'err');
      return;
    }
    q = String(q || '').trim();
    var sig = key + '|' + q + '|' + checked.join(',');
    var now = Date.now();
    if (!opts.force && state.srcCache && state.srcCache.sig === sig && now - state.srcCache.at < 60000 && state.srcCache.data){
      state.srcData = state.srcCache.data;
      state.srcQ = q;
      renderSources(state.srcData, q);
      setSrcStatus('点一行立即应用；同一源有多个版本时可点「换版本」在线挑选', '');
      return;
    }
    state.srcReq = sig;
    state.srcQ = q;
    state.srcData = [];
    /* W79-LyrTool：保留 state.candOpen，重探测时已展开的候选版本框不丢失 */
    try{ var _hq = $('lyricSrcQ'); if (_hq && String(_hq.value || '').trim() !== q) _hq.value = q; }catch(e0){}
    setSrcStatus('正在并行探测 ' + checked.length + ' 个歌词源，先出先显示…', 'work');
    if (box) box.innerHTML = '';
    var results = Object.create(null);
    var done = 0;
    function platName(pid){
      for (var k = 0; k < PLATS.length; k++) if (PLATS[k][0] === pid) return PLATS[k][1];
      return pid;
    }
    // 复用已有 sourceRowHtml 与 PLATS 排序：已到的显示真实结果，未到的显示原序占位
    function renderNow(){
      if (state.srcReq !== sig) return;
      var arr = [], html = '';
      var ld = getLyricObj() || {}, curSrc = ld.source || '';
      var openCands = null;
      try{ openCands = box ? box.querySelector('.bmlc2-cands') : null; }catch(_oc){}
      for (var pi = 0; pi < PLATS.length; pi++){
        var pid = PLATS[pi][0];
        if (checked.indexOf(pid) < 0) continue;
        if (!results[pid]) continue;
        var s = results[pid];
        arr.push(s);
        html += sourceRowHtml(s, s.id === curSrc);
      }
      state.srcData = arr;
      if (box) box.innerHTML = html;
      if (box && state.candOpen){
        placeOpenCands(openCands, box);
      }
      setSrcStatus(done >= checked.length
        ? ('已探测 ' + done + ' 个平台，点一行立即应用')
        : ('已显示 ' + done + '/' + checked.length + ' 个平台，其余仍在探测…'), done >= checked.length ? '' : 'work');
    }
    renderNow();
    for (var ci = 0; ci < checked.length; ci++){
      (function(pid){
        var url = '/api/lyrics/' + encodeURIComponent(key) + '?src=' + encodeURIComponent(pid) + '&probe=1' + (q ? '&q=' + encodeURIComponent(q) : '');
        fetch(url, { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
          if (state.srcReq !== sig) return;
          var one = (j && Array.isArray(j.sources) && j.sources[0]) ? j.sources[0] : null;
          results[pid] = one || { id:pid, name:platName(pid), ok:false, reason:(j && j.error) || '未搜到' };
          done++;
          renderNow();
        }).catch(function(e){
          if (state.srcReq !== sig) return;
          results[pid] = { id:pid, name:platName(pid), ok:false, reason:(e && e.message) || '网络错误' };
          done++;
          renderNow();
        });
      })(checked[ci]);
    }
  }
  async function autoRetimeAfterPick(key, j, srcId){
    var pairs = extractPairs(j);
    if (pairs.length < 4) return;
    setSrcStatus('已应用歌词，时间轴可能不准：正在按原文重打轴…', 'work');
    try{
      var r = await fetch('/api/lyrics/retime_text', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: key, lines: pairs, source: j.source || srcId || '', match: j.match || '' })
      });
      var rj = await r.json();
      if (rj && rj.ok && rj.lines && rj.lines.length){
        applyLyricResult(rj, key);
        updateCurSrc();
        setSrcStatus('已应用并自动重打轴：' + rj.lines.length + ' 句' + (rj.match ? '（' + rj.match + '）' : ''), 'ok');
        state.srcCache = null;
        if (state.srcData) renderSources(state.srcData, state.srcQ);
      } else {
        setSrcStatus('已应用歌词；自动重打轴未完成：' + ((rj && rj.error) || '人声锚点不足'), 'err');
      }
    }catch(e){
      setSrcStatus('已应用歌词；自动重打轴请求失败：' + ((e && e.message) || '网络错误'), 'err');
    }
  }
  async function pickSource(srcId){
    if (state.srcBusy) return;
    var key = curKey();
    if (!key){ setSrcStatus('先播放一首歌再换歌词源', 'err'); return; }
    var s = findSourceInState(srcId) || { id: srcId, name: srcId };
    if (!s.ok && (srcId === 'netease' || srcId === 'kugou' || srcId === 'kuwo' || srcId === 'migu' || srcId === 'lrclib')){
      var r0 = null;
      try{ r0 = document.querySelector('#bmLc2SrcList .bmlc2-srow[data-src="' + srcId + '"]'); }catch(_r0){}
      if (r0) toggleCands(srcId, r0);
      else setSrcStatus('「' + (s.name || srcId) + '」未直接命中首选，点右侧「换版本」搜索该平台候选版本', '');
      return;
    }
    // W52：本机识别无字幕时直接启动本机全 ASR（未部署离线组件时由 asrManual 引导下载部署）
    if (srcId === 'asr' && (!s.ok || s.has_time === false)){
      setSrcStatus('正在启动本机全 ASR 识别（首次使用会引导下载离线组件）…', 'work');
      try{
        if (window.__bmMain && typeof window.__bmMain.asrManual === 'function'){ window.__bmMain.asrManual(); }
        else setSrcStatus('本机识别入口不可用，请刷新页面后重试', 'err');
      }catch(e){ setSrcStatus('启动本机识别失败：' + ((e && e.message) || '未知'), 'err'); }
      return;
    }
    // W52：B站云字幕未生成时直接发起在线云识别（必剪云端），完成后自动应用并刷新本面板
    if (srcId === 'bcut' && !s.ok){
      setSrcStatus('正在启动 B站云字幕在线识别（必剪云端，约十几秒）…', 'work');
      try{
        if (window.__bmMain && typeof window.__bmMain.bcutGenerate === 'function'){ window.__bmMain.bcutGenerate(key, false); }
        else setSrcStatus('云字幕入口不可用，请刷新页面后重试', 'err');
      }catch(e){ setSrcStatus('启动云字幕失败：' + ((e && e.message) || '未知'), 'err'); }
      return;
    }
    var q = state.srcQ || '';
    state.srcBusy = srcId;
    var row = null;
    try{ row = document.querySelector('#bmLc2SrcList .bmlc2-srow[data-src="' + srcId + '"]'); }catch(e0){}
    if (row) row.classList.add('loading');
    setSrcStatus('正在应用「' + (s.name || srcId) + '」歌词…', 'work');
    try{
      var url = '/api/lyrics/' + encodeURIComponent(key) + '?src=' + encodeURIComponent(srcId) + '&force=1' + (q ? '&q=' + encodeURIComponent(q) : '');
      var r = await fetch(url, { cache: 'no-store' });
      var j = await r.json();
      if (j && j.ok && j.lines && j.lines.length){
        if (q) j.manual_q = q;
        var applied = applyLyricResult(j, key);
        // 与首页歌词控制统一：记住本次手动选源/关键词 + 手动锁定（防止自动热同步/体检用自动歌名覆盖）
        try{ if (q){ lyricSrcPref[key] = srcId; lyricQPref[key] = q; } else { delete lyricSrcPref[key]; lyricQPref[key] = ''; } }catch(e1){}
        updateCurSrc();
        state.srcCache = null;
        if (!applied){
          setSrcStatus('歌词已取回但应用失败，请重试', 'err');
        } else if (j.has_time === false){
          setSrcStatus('已应用「' + (j.source_name || s.name || srcId) + '」：' + j.lines.length + ' 句（纯文本无时间轴，可在下方「按当前歌词重打轴」）', 'ok');
          renderSources(state.srcData || [], state.srcQ);
        } else {
          setSrcStatus('已应用「' + (j.source_name || s.name || srcId) + '」：' + j.lines.length + ' 句' + (j.match ? '（' + j.match + '）' : ''), 'ok');
          renderSources(state.srcData || [], state.srcQ);
          if (srcId !== 'asr' && /^(netease|kugou|kuwo|migu|lrclib|bitran)$/.test(srcId) && (looksBadTimeline(j))){
            await autoRetimeAfterPick(key, j, srcId);
          }
        }
      } else {
        setSrcStatus('该源无法应用：' + ((j && j.error) || '未返回歌词行') + '，可换一个源或换关键词再搜', 'err');
        if (row) row.classList.remove('loading');
      }
    }catch(e){
      setSrcStatus('切换歌词源失败：' + ((e && e.message) || '网络错误'), 'err');
      if (row) row.classList.remove('loading');
    }finally{
      state.srcBusy = '';
      if (row) row.classList.remove('loading');
    }
  }
  async function toggleCands(srcId, rowEl){
    if (!srcId || !rowEl) return;
    // 再点一次同一源 → 收起
    if (state.candOpen === srcId){
      var oldOpen = document.querySelector('#bmLc2SrcList .bmlc2-cands');
      if (oldOpen && oldOpen.parentNode) oldOpen.parentNode.removeChild(oldOpen);
      state.candOpen = '';
      return;
    }
    // 关掉其它已展开的候选
    var prev = document.querySelector('#bmLc2SrcList .bmlc2-cands');
    if (prev && prev.parentNode) prev.parentNode.removeChild(prev);
    state.candOpen = srcId;
    var key = curKey();
    if (!key){ setSrcStatus('先播放一首歌再挑选歌词版本', 'err'); state.candOpen = ''; return; }
    var cq = String(state.srcQ || '').trim();
    var ckey = key + '|' + srcId + '|' + cq;
    var data = state.candCache[ckey];
    if (!data){
      rowEl.classList.add('loading');
      try{
        var r = await fetch('/api/lyrics/' + encodeURIComponent(key) + '?cands=' + encodeURIComponent(srcId) + (cq ? '&q=' + encodeURIComponent(cq) : ''), { cache: 'no-store' });
        data = await r.json();
        state.candCache[ckey] = data;
      }catch(e){
        data = { ok: false, error: (e && e.message) || '网络错误', candidates: [] };
      }
      rowEl.classList.remove('loading');
    }
    if (state.candOpen !== srcId) return;
    var block = buildCandsBlock(srcId, data, cq);
    if (block && rowEl.parentNode) rowEl.parentNode.insertBefore(block, rowEl.nextSibling);
  }
  function buildCandsBlock(srcId, data, cq){
    var block = document.createElement('div');
    block.className = 'bmlc2-cands';
    block.setAttribute('data-cands-for', srcId);
    var cs = (data && data.candidates) || [];
    if (data && data.ok === false){
      block.innerHTML = '<div class="bmlc2-cand-tip err">获取版本失败：' + esc(data.error || '网络错误') + '</div>';
    } else if (!cs.length){
      block.innerHTML = '<div class="bmlc2-cand-tip">这个源没有找到其它可用版本</div>';
    } else {
      var curCid = '';
      try{ var ld = getLyricObj(); curCid = (ld && ld.candidate) || ''; }catch(e2){}
      var html = '<div class="bmlc2-cand-tip">' + esc(srcId) + (cq ? (' 按「' + esc(cq) + '」') : '') + ' 匹配到 ' + cs.length + ' 个版本，点一个立即使用'
        + (data.prefer_lang ? ('（已按「' + esc(data.prefer_lang) + '」语种排前）') : '') + '：</div>';
      for (var i = 0; i < cs.length; i++){
        var c = cs[i] || {};
        var tags = '';
        if (c.lang_pref) tags += '<span class="c-tag ja">' + esc(c.lang || '') + '</span>';
        if (!c.time_ok) tags += '<span class="c-tag">轴可能不准</span>';
        else if (c.reason) tags += '<span class="c-tag">' + esc(c.reason) + '</span>';
        html += '<div class="bmlc2-cand' + (c.id === curCid ? ' on' : '') + '" data-cand-src="' + esc(srcId) + '" data-cand-id="' + esc(c.id) + '" data-cand-title="' + esc(c.title) + '" data-cand-time-ok="' + (c.time_ok ? '1' : '0') + '">'
          + '<span class="c-t">' + esc(c.title || c.id) + '</span>' + tags
          + '<span class="c-d">' + (c.duration ? fmtSec(c.duration) + ' · ' : '') + (c.count != null ? (Number(c.count) || 0) + '行' : '') + '</span></div>';
      }
      block.innerHTML = html;
    }
    return block;
  }
  function placeOpenCands(existing, boxEl){
    var box = boxEl || $('bmLc2SrcList');
    if (!box || !state.candOpen) return;
    var srcId = state.candOpen, hostRow = null;
    try{ hostRow = box.querySelector('.bmlc2-srow[data-src="' + srcId + '"]'); }catch(_hr){}
    if (!hostRow) return;
    var block = (existing && existing.getAttribute('data-cands-for') === srcId) ? existing : box.querySelector('.bmlc2-cands[data-cands-for="' + srcId + '"]');
    if (!block){
      var cq = String(state.srcQ || '').trim();
      var data = state.candCache[curKey() + '|' + srcId + '|' + cq];
      if (!data) return;
      block = buildCandsBlock(srcId, data, cq);
    }
    if (block.parentNode !== box || block.previousElementSibling !== hostRow){
      box.insertBefore(block, hostRow.nextSibling);
    }
  }
  async function pickCandidate(srcId, cid, title, timeOk){
    if (!cid) return;
    var key = curKey();
    if (!key){ setSrcStatus('先播放一首歌再选择版本', 'err'); return; }
    setSrcStatus('正在切换版本：' + (title || cid) + '…', 'work');
    try{
      var cq = String(state.srcQ || '').trim();
      var r = await fetch('/api/lyrics/' + encodeURIComponent(key) + '?src=' + encodeURIComponent(srcId) + '&cand=' + encodeURIComponent(cid) + (cq ? '&q=' + encodeURIComponent(cq) : ''), { cache: 'no-store' });
      var j = await r.json();
      if (j && j.ok && j.lines && j.lines.length){
        if (cq) j.manual_q = cq;
        var applied = applyLyricResult(j, key);
        try{ if (cq){ lyricSrcPref[key] = srcId; lyricQPref[key] = cq; } }catch(e1){}
        updateCurSrc();
        state.srcCache = null;
        var nm = j.match || title || cid;
        if (!applied){
          setSrcStatus('版本已取回但应用失败，请重试', 'err');
        } else if (timeOk === '0' || looksBadTimeline(j)){
          if (!/^asr/.test(j.source || '')){
            renderSources(state.srcData || [], state.srcQ);
            await autoRetimeAfterPick(key, j, srcId);
          } else {
            setSrcStatus('已切换版本：' + nm + '（' + j.lines.length + ' 句；时间轴仍需手动对轴）', 'ok');
            renderSources(state.srcData || [], state.srcQ);
          }
        } else {
          setSrcStatus('已切换版本：' + nm + '（' + j.lines.length + ' 句）', 'ok');
          renderSources(state.srcData || [], state.srcQ);
          toastSafe('已应用：' + nm, 2200);
        }
      } else {
        setSrcStatus('切换版本失败：' + ((j && j.error) || '该版本无法加载'), 'err');
      }
    }catch(e){
      setSrcStatus('切换版本失败：' + ((e && e.message) || '网络错误'), 'err');
    }
  }
  async function onRematch(){
    var m = main();
    var key = m && m.curKey;
    if (!key){ setSrcStatus('先播放一首歌再重新匹配', 'err'); return; }
    if (state.rematchBusy) return;
    state.rematchBusy = true;
    var btn = $('bmLc2Rematch');
    if (btn){ btn.disabled = true; btn.classList.add('busy'); }
    setSrcStatus('正在重新匹配当前曲歌词…', 'work');
    try{
      if (m && typeof m.reloadLyric === 'function') await m.reloadLyric(key, { force: true });
      var ld = getLyricObj() || {};
      var n = (ld.lines && ld.lines.length) || 0;
      updateCurSrc();
      if (n){
        setSrcStatus('已重新匹配：' + n + ' 句' + (ld.match ? '（' + ld.match + '）' : '') + (ld.source_name ? ' · ' + ld.source_name : ''), 'ok');
      } else {
        setSrcStatus('重新匹配完成，但未拿到可用歌词（可搜索其它来源或生成字幕）', 'err');
      }
      state.srcCache = null;
      state.candCache = {};
      if (state.srcData) renderSources(state.srcData, state.srcQ);
    }catch(e){
      setSrcStatus('重新匹配失败：' + ((e && e.message) || '网络错误'), 'err');
    }finally{
      state.rematchBusy = false;
      if (btn){ btn.disabled = false; btn.classList.remove('busy'); }
    }
  }

  /* ==================== 听歌识曲：面板内联进度/结果（绝不打开 songIdPop） ==================== */
  function sidStopPoll(){
    sid.seq++;
    if (sid.timer){ clearTimeout(sid.timer); sid.timer = null; }
  }
  function sidShowResult(r){
    var parts = [];
    if (r.title) parts.push('《' + r.title + '》');
    if (r.artist) parts.push(String(r.artist));
    if (r.origin_text) parts.push('出处：' + String(r.origin_text));
    if (r.lyric_applied) parts.push('已匹配歌词' + (r.lyric_match ? '：' + r.lyric_match : ''));
    setSidStatus('识曲完成：' + parts.join(' · '), 'ok');
  }
  function sidPoll(key, my){
    if (my !== sid.seq) return;
    if (!isPanelOpen() || curKey() !== key){ sid.timer = null; return; }
    fetch('/api/song_id/status?keys=' + encodeURIComponent(key), { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
      if (my !== sid.seq) return;
      if (!isPanelOpen() || curKey() !== key){ sid.timer = null; return; }
      var r = (j && j.results) ? j.results[key] : null;
      if (r){
        if (r.state === 'done' && r.title){ sidShowResult(r); sid.active = false; return; }
        if (r.state === 'not_found'){ setSidStatus('未识别到已知曲目' + (r.error ? '：' + r.error : ''), 'err'); sid.active = false; return; }
        if (r.state === 'error'){ setSidStatus('识曲失败：' + (r.error || r.stage || '未知错误'), 'err'); sid.active = false; return; }
        if (r.state && r.state !== 'idle'){
          var pos = (r.state === 'queued' && r.position) ? ('（第 ' + r.position + ' 位）') : '';
          var pt = r.partial_title || r.title || '';
          var pa = r.partial_artist || r.artist || '';
          setSidStatus((r.stage || '正在识曲…') + pos + (pt ? ('：' + pt + (pa ? ' - ' + pa : '')) : ''), 'work');
        }
      }
      sid.timer = setTimeout(function(){ sidPoll(key, my); }, 1200);
    }).catch(function(){
      if (my !== sid.seq) return;
      if (!isPanelOpen() || curKey() !== key){ sid.timer = null; return; }
      sid.timer = setTimeout(function(){ sidPoll(key, my); }, 1600);
    });
  }
  function sidStart(){
    var key = curKey();
    if (!key){ setSidStatus('先播放一首歌再听歌识曲', 'err'); return; }
    sidStopPoll();
    var my = sid.seq;
    sid.key = key; sid.active = true;
    var btn = $('bmLc2SongId');
    if (btn){ btn.disabled = true; btn.classList.add('busy'); }
    setSidStatus('正在听歌识曲（Shazam 音频指纹，约 5~20 秒）…', 'work');
    fetch('/api/song_id/' + encodeURIComponent(key), {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ force: false, auto_lyric: true })
    }).then(function(r){ return r.json(); }).then(function(r){
      if (my !== sid.seq) return;
      if (btn){ btn.disabled = false; btn.classList.remove('busy'); }
      if (r && r.need_setup){
        setSidStatus('首次使用需安装识曲组件（约 1MB），正在安装…', 'work');
        fetch('/api/song_id/setup', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
          .then(function(x){ return x.json(); })
          .then(function(){ if (my !== sid.seq) return; setSidStatus('识曲组件安装中，稍后再点「听歌识曲」重试', 'work'); })
          .catch(function(){ if (my !== sid.seq) return; setSidStatus('识曲组件安装失败，请稍后重试', 'err'); });
        return;
      }
      if (r && r.error && r.state === 'error'){ setSidStatus('识曲失败：' + r.error, 'err'); sid.active = false; return; }
      if (r && r.state === 'done' && r.title){ sidShowResult(r); sid.active = false; return; }
      if (r && r.state === 'not_found'){ setSidStatus('未识别到已知曲目' + (r.error ? '：' + r.error : ''), 'err'); sid.active = false; return; }
      sidPoll(key, my);
    }).catch(function(e){
      if (my !== sid.seq) return;
      if (btn){ btn.disabled = false; btn.classList.remove('busy'); }
      setSidStatus('识曲请求失败：' + ((e && e.message) || '网络错误'), 'err');
      sid.active = false;
    });
  }

  /* ==================== ② 重新打轴（纯内联） ==================== */
  function guessSongName(){
    try{
      var m = main(), it = (m && m.byKey && m.curKey) ? m.byKey.get(m.curKey) : null;
      var t = (it && it.title) || '';
      if (!t){ var el = document.getElementById('nowTitle'); if (el) t = String(el.textContent || ''); }
      t = t.replace(/\s+/g, ' ').trim();
      var mm = t.match(/《([^》]{2,30})》/);
      if (mm) return mm[1].trim();
      try{
        var ld = window.__bmLyrBridge && window.__bmLyrBridge.lyricObj;
        if (ld && ld.match && (String(ld.source_name || '').indexOf('识曲') >= 0 || (ld.match && !/雪风|Remix/i.test(String(ld.match).slice(0, 3)) && ld.source_name && ld.source_name.indexOf('识曲') >= 0))){
          var part = String(ld.match).split(/\s*[-—–]\s*/)[0].replace(/[（(【\[].*?[）)】\]]/g, '').trim();
          if (part.length >= 2) return part.slice(0, 24);
        }
      }catch(e0){}
      t = t.replace(/[【\[（(].*?[】\]）)]/g, ' ').replace(/\b(Remix|DJ版|完整版|原唱|翻唱)\b/gi, ' ').replace(/\s+/g, ' ').trim();
      return t.slice(0, 20);
    }catch(e){ return ''; }
  }
  async function onRetimeNow(){
    if (state.retimeBusy) return;
    var key = curKey();
    if (!key){ setRetimeStatus('先播放一首歌再重打轴', 'err'); return; }
    var ld = getLyricObj() || {};
    var pairs = extractPairs(ld);
    if (pairs.length < 4){ setRetimeStatus('当前没有可重打轴的歌词文本（至少需要 4 句），请先找歌词或换源', 'err'); return; }
    state.retimeBusy = true;
    var btn = $('bmLc2RetimeNow');
    if (btn){ btn.disabled = true; btn.classList.add('busy'); btn.textContent = '重打轴中…'; }
    setRetimeStatus('重打轴中…（保留原词，按本曲人声重新对轴）', 'work');
    try{
      var r = await fetch('/api/lyrics/retime_text', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: key, lines: pairs, source: ld.source || '', match: ld.match || '' })
      });
      var j = await r.json();
      if (j && j.ok && j.lines && j.lines.length){
        var applied = applyLyricResult(j, key);
        updateCurSrc();
        var note = String(j.align_note || '').replace(/^按选定文本重打轴（\d+\s*句，原文未改）：?/, '');
        if (applied){
          setRetimeStatus('完成：' + j.lines.length + ' 句' + (note ? '（' + note + '）' : '') + '，已应用到当前歌词', 'ok');
          toastSafe('已按当前歌词重打轴（共 ' + j.lines.length + ' 句）', 3000);
        } else {
          setRetimeStatus('重打轴后端已完成（' + j.lines.length + ' 句），但应用到歌词失败，请重试', 'err');
        }
      } else {
        setRetimeStatus('重打轴失败：' + ((j && j.error) || '人声锚点不足或未知原因'), 'err');
      }
    }catch(e){
      setRetimeStatus('重打轴请求失败：' + ((e && e.message) || '网络错误'), 'err');
    }finally{
      state.retimeBusy = false;
      if (btn){ btn.disabled = false; btn.classList.remove('busy'); btn.textContent = '按当前歌词重打轴'; }
    }
  }
  function setSrBusy(b){
    state.srBusy = !!b;
    ['bmLc2SrFind', 'bmLc2SrRun'].forEach(function(id){
      var el = $(id);
      if (el) el.disabled = !!b;
    });
  }
  function toggleManualFold(force){
    var box = $('bmLc2SrBox'), btn = $('bmLc2RetimeManual');
    if (!box) return;
    var want = (typeof force === 'boolean') ? force : !box.classList.contains('open');
    box.classList.toggle('open', want);
    if (btn){
      btn.setAttribute('aria-expanded', want ? 'true' : 'false');
      btn.classList.toggle('on', want);
    }
    if (want){
      var q = $('bmLc2SrQuery');
      if (q && (!String(q.value || '').trim() || q.getAttribute('data-auto') === '1')){
        q.value = guessSongName();
        q.setAttribute('data-auto', '1');
      }
      var body = document.querySelector('#bmLyricConsolePanel .bmlt-body');
      if (body){
        setTimeout(function(){
          try{ body.scrollTop = Math.max(0, box.offsetTop - 130); }catch(e){}
        }, 260);
      }
    }
  }
  async function onSrFind(){
    if (state.srBusy) return;
    var q = $('bmLc2SrQuery') ? String($('bmLc2SrQuery').value || '').trim() : '';
    if (!q){ setSrStatus('请先输入歌名', 'err'); return; }
    var key = curKey();
    setSrBusy(true);
    setSrStatus('正在曲库里找《' + q + '》原词…', 'work');
    try{
      var r = await fetch('/api/lyrics/retime_song', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ preview_only: true, key: key, song_query: q })
      });
      var j = await r.json();
      if (j && j.ok){
        var ta = $('bmLc2SrText');
        if (ta) ta.value = j.lrc_text || '';
        setSrStatus('已找到：' + (j.match || q) + '（共 ' + (j.count || 0) + ' 句），确认或修改文本后点「开始重打轴」', 'ok');
      } else {
        setSrStatus('未找到：' + ((j && j.error) || '无结果') + '；可点「填入当前歌词」或手动粘贴', 'err');
      }
    }catch(e){
      setSrStatus('查找失败：' + ((e && e.message) || '网络错误'), 'err');
    }finally{
      setSrBusy(false);
    }
  }
  function onSrUseCur(){
    var ld = getLyricObj() || {};
    var texts = lyricLineTexts(ld);
    if (!texts.length){
      try{
        var rowEls = document.querySelectorAll('#lyricList .lyric-line');
        for (var i = 0; i < rowEls.length; i++){
          var wrap = rowEls[i].querySelector('.ll-b') || rowEls[i].querySelector('.ll-wrap') || rowEls[i];
          var t = String(wrap.textContent || '').trim();
          if (t) texts.push(t);
        }
      }catch(e){}
    }
    if (!texts.length){ setSrStatus('当前没有可读取的歌词文字', 'err'); return; }
    var ta = $('bmLc2SrText');
    if (ta) ta.value = texts.join('\n');
    setSrStatus('已填入当前 ' + texts.length + ' 句歌词文字，点「开始重打轴」按本曲人声重新配时间', 'ok');
  }
  async function onSrRun(){
    if (state.srBusy) return;
    var key = curKey();
    if (!key){ setSrStatus('请先播放要处理的那首歌', 'err'); return; }
    var q = $('bmLc2SrQuery') ? String($('bmLc2SrQuery').value || '').trim() : '';
    var txt = $('bmLc2SrText') ? String($('bmLc2SrText').value || '').trim() : '';
    var lines = txt.split(/\n+/).filter(function(x){ return !!x.trim(); });
    if (lines.length < 4){ setSrStatus('有效歌词至少需要 4 行（可先点「查找原词预览」或「填入当前歌词」）', 'err'); return; }
    setSrBusy(true);
    setSrStatus('正在为本曲建立人声锚点并给原词重打轴（不请求听歌识曲）…', 'work');
    try{
      var r = await fetch('/api/lyrics/retime_song', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key: key, song_query: q, lrc_text: txt })
      });
      var j = await r.json();
      if (j && j.ok && j.lines && j.lines.length){
        var applied = applyLyricResult(j, key);
        updateCurSrc();
        try{
          var lb = document.getElementById('lyricBox');
          if (lb && (lb.classList.contains('hidden') || lb.classList.contains('pm-lc-host')) && window.__bmLyricSetShown) window.__bmLyricSetShown(true);
        }catch(e0){}
        setSrStatus('打轴完成（' + (j.count || j.lines.length) + ' 句）' + (j.align_note ? '：' + j.align_note : '') + (applied ? '，已应用到当前歌词' : '（应用失败，请重试）'), applied ? 'ok' : 'err');
        toastSafe('已用《' + (q || '原词') + '》原词重新打好时间轴', 3200);
      } else {
        setSrStatus('打轴未完成：' + ((j && j.error) || '未知错误'), 'err');
      }
    }catch(e){
      setSrStatus('请求失败：' + ((e && e.message) || '网络错误'), 'err');
    }finally{
      setSrBusy(false);
    }
  }

  /* ==================== ③ 生成字幕（智能一键，内联进度） ==================== */
  function sgSetProgress(pct, stage, typeLabel, methodNote){
    var p = Number(pct);
    if (!isFinite(p)) p = 0;
    p = Math.max(0, Math.min(100, Math.round(p)));
    var bar = $('bmLc2GenBar');
    if (bar) bar.style.width = p + '%';
    var pt = $('bmLc2GenPct');
    if (pt) pt.textContent = p + '%';
    if (stage != null && stage !== ''){
      var st = $('bmLc2GenStage');
      if (st) st.textContent = String(stage);
    }
    var tg = $('bmLc2GenType');
    if (tg && typeLabel !== undefined){
      if (typeLabel){ tg.textContent = String(typeLabel); tg.style.display = ''; }
      else { tg.textContent = ''; tg.style.display = 'none'; }
    }
    if (methodNote !== undefined){ var mn = $('bmLc2GenNote'); if (mn) mn.textContent = String(methodNote); }
    sg.lastPct = p;
  }
  function sgSetBusy(b){
    var b1 = $('bmLc2Gen');
    if (!b1) return;
    b1.disabled = !!b;
    b1.classList.toggle('busy', !!b);
    b1.textContent = b ? '正在智能生成中，请稍候…' : '生成字幕（智能一键）';
  }
  function sgShowErr(msg, retry){
    var eb = $('bmLc2GenErr');
    if (eb) eb.classList.remove('hidden');
    var et = $('bmLc2GenErrTxt');
    if (et) et.textContent = String(msg || '生成失败，请重试');
    var rb = $('bmLc2GenRetry');
    if (rb) rb.style.display = (retry === false ? 'none' : '');
  }
  function sgHideErr(){
    var eb = $('bmLc2GenErr');
    if (eb) eb.classList.add('hidden');
  }
  function sgSetSummary(t){
    var s = $('bmLc2GenSummary');
    if (!s) return;
    s.textContent = t || '';
    s.style.display = t ? '' : 'none';
  }
  /* ===== W37-LC-BADGE-BEGIN 只读展示：当前歌词来源 / 行数 / 更新时间 / 低置信提示 =====
     约束：只读 getLyricObj() 与 smart_gen_status 返回对象；不 fetch、不写缓存、不改任何原函数体。
     sgApplyStatusPayload / sgHandleDone 原文一字不动，仅在其外层包一层做展示刷新。 */
  function sgIsLowConf(x){
    try{
      if (!x || typeof x !== 'object') return false;
      if (x.low_confidence === true) return true;
      if (x.result && typeof x.result === 'object' && x.result.low_confidence === true) return true;
      if (String(x.stage || '').indexOf('低置信') >= 0) return true;
    }catch(e){}
    return false;
  }
  function sgFmtTs(sec){
    try{
      var n = Number(sec);
      if (!isFinite(n) || n <= 1e9) return '';
      var d = new Date(n * 1000);
      if (isNaN(d.getTime())) return '';
      function p2(v){ return (v < 10 ? '0' : '') + v; }
      return d.getFullYear() + '-' + p2(d.getMonth() + 1) + '-' + p2(d.getDate()) + ' ' + p2(d.getHours()) + ':' + p2(d.getMinutes());
    }catch(e){ return ''; }
  }
  function sgSetSrcInfo(low){
    var el = null;
    try{ el = $('bmLc2SrcInfo'); }catch(e0){ el = null; }
    if (!el) return;
    try{
      if (low === undefined || low === null) low = (sg && sg.lowKey === curKey()) ? !!sg.lowConf : false;
      var ld = getLyricObj() || {};
      var src = String(ld.source_name || ld.source || '').replace(/\s+/g, ' ').trim();
      var n = (ld.lines && ld.lines.length) ? ld.lines.length : ((ld._lines && ld._lines.length) ? ld._lines.length : 0);
      var parts = [];
      if (src) parts.push('来源：' + src);
      if (n) parts.push(n + ' 句');
      var when = sgFmtTs(ld.updated_at || ld.ts || 0);
      if (!when && sg && sg.doneKey === curKey() && sg.doneSrc && sg.doneSrc === src) when = sgFmtTs(sg.doneTs || 0);
      if (when) parts.push('更新于 ' + when);
      el.textContent = '';
      if (parts.length) el.appendChild(document.createTextNode(parts.join(' · ')));
      if (low === true){
        if (parts.length) el.appendChild(document.createTextNode(' · '));
        var sp = document.createElement('span');
        sp.className = 'bmlc2-lci-warn';
        sp.textContent = '低置信，仅预览';
        el.appendChild(sp);
      }
      el.style.display = (parts.length || low === true) ? '' : 'none';
    }catch(e){}
  }
  function sgLowRunId(k){ return String(k || '') + '|' + String((sg && sg.startTs) || 0); }
  var sgApplyStatusPayloadBase = sgApplyStatusPayload;
  sgApplyStatusPayload = function(k, j){
    var lowNow = sgIsLowConf(j);
    var runId = sgLowRunId(k);
    sg.lowConf = lowNow; sg.lowKey = k; sg.lowRun = runId;
    if (j && j.done === true && !j.error && Number(j.finished) > 1e9){
      sg.doneTs = Number(j.finished); sg.doneKey = k;
      sg.doneSrc = String((j.result && (j.result.source_name || j.result.source)) || j.source_name || j.source || '').replace(/\s+/g, ' ').trim();
    }
    else if (!(j && j.done === true) && sg.doneKey === k){ sg.doneTs = 0; sg.doneKey = ''; sg.doneSrc = ''; }
    var ret = sgApplyStatusPayloadBase(k, j);
    if (curKey() === k) sgSetSrcInfo((sg.lowRun === runId) ? !!sg.lowConf : lowNow);
    return ret;
  };
  var sgHandleDoneBase = sgHandleDone;
  sgHandleDone = function(k, result){
    var runId = sgLowRunId(k);
    var lowDone = sgIsLowConf(result) || (sg.lowRun === runId && !!sg.lowConf);
    sg.lowConf = lowDone; sg.lowKey = k; sg.lowRun = runId;
    var ret = sgHandleDoneBase(k, result);
    if (curKey() === k) sgSetSrcInfo(lowDone);
    return ret;
  };
  /* ===== W37-LC-BADGE-END ===== */
  function sgStopPoll(){
    sg.seq++;
    if (sg.timer){ clearTimeout(sg.timer); sg.timer = null; }
  }
  function sgSoftFadeList(){
    try{
      var el = document.getElementById('lyricList');
      if (!el) return;
      el.classList.remove('bm-soft-swap');
      void el.offsetWidth;
      el.classList.add('bm-soft-swap');
      setTimeout(function(){ try{ el.classList.remove('bm-soft-swap'); }catch(e){} }, 650);
    }catch(e){}
  }
  function normalizeLyricRes(raw){
    var r = raw;
    if (r && !Array.isArray(r.lines) && r.lyric && Array.isArray(r.lyric.lines)) r = r.lyric;
    if (r && !Array.isArray(r.lines) && r.result && Array.isArray(r.result.lines)) r = r.result;
    return (r && Array.isArray(r.lines)) ? r : null;
  }
  function sgHandleDone(k, result){
    sgStopPoll();
    sg.running = false;
    sgSetBusy(false);
    sgHideErr();
    var res = normalizeLyricRes(result);
    var n = (res && res.lines) ? res.lines.length : 0;
    var sig = k + '|' + n + '|' + (n ? JSON.stringify(res.lines[0]) + JSON.stringify(res.lines[n - 1]) : 'empty');
    if (sig === sg.appliedSig && curKey() === k){
      sgSetProgress(100, '✓ 已完成');
      sgSetSummary('已完成 ' + n + ' 句（已应用到当前歌词）');
      return;
    }
    if (curKey() !== k){
      sgSetProgress(100, '字幕已在后台生成（切回原曲自动生效）');
      sgSetSummary(n ? ('已完成 ' + n + ' 句（当前歌曲已切换）') : '');
      return;
    }
    if (!n){
      sgShowErr('后端已完成但未返回有效歌词行，请重试或检查音频。', true);
      return;
    }
    var okApply = applyLyricResult(res, k);
    if (okApply){
      sg.appliedSig = sig;
      sgSoftFadeList();
      try{ if (window.__bmSmartPendingStop) window.__bmSmartPendingStop(); }catch(e0){}
      updateCurSrc();
      sgSetProgress(100, '✓ 已完成');
      sgSetSummary('已完成 ' + n + ' 句，已应用到当前歌词');
      toastSafe('字幕已智能生成并应用（共 ' + n + ' 句）', 2600);
    } else {
      sgSetProgress(100, '生成完成，但应用失败');
      sgSetSummary('已完成 ' + n + ' 句，但应用到歌词失败');
      sgShowErr('字幕结果应用失败，请重试一次', true);
    }
  }
  function sgApplyStatusPayload(k, j){
    if (!j || typeof j !== 'object') return false;
    if (j.key && String(j.key) !== String(k)) return false;
    var pct = (j.pct != null ? j.pct : (j.progress != null ? j.progress : 0));
    var typeLabel = (j.video_type_label !== undefined) ? (j.video_type_label || '') : undefined;
    var methodNote = (j.method_note !== undefined) ? (j.method_note || '') : undefined;
    var prevPct = sg.lastPct || 0;
    var isCancel = (j.cancelled === true || j.preempted === true);
    /* W62：取消/让位是终态但不是错误。此前这里只认 error/done，取消后轮询空转，
       进度条与按钮永远停在最后一次进度（如 32%「多平台曲库检索并择优…」）。 */
    if (isCancel && j.running !== true){
      sgStopPoll();
      sg.running = false;
      sg.idleHits = 0;
      sgSetBusy(false);
      sgHideErr();
      sgSetProgress(0, '旧任务已让位，可重新点击「生成字幕」');
      sgSetSummary('上一次生成已被新的操作/切歌让位（停在 ' + prevPct + '%），当前已有歌词未被改动');
      return true;
    }
    if (isCancel && j.running === true){
      sg.idleHits = 0;
      sgSetProgress(pct, j.stage || '旧任务已让位，正在接管新任务…', typeLabel, methodNote);
      return false;
    }
    /* W62：后端已无活跃任务（被清理/让位/异常收尾）却没给 done/error：连续两次即收尾，绝不死等 300s；
       第一次只累加计数、保留最后真实进度（不让 idle 的 pct=0 把 32% 抹成 0%）。 */
    if (j.running !== true && j.done !== true && !j.error){
      sg.idleHits = (sg.idleHits || 0) + 1;
      if (sg.idleHits >= 2){
        sgStopPoll();
        sg.running = false;
        sgSetBusy(false);
        var lpI = prevPct || pct || 0;
        var whyI = '后台任务已结束但未返回可用歌词（停在 ' + lpI + '%），可能已超时或让位';
        sgSetProgress(lpI, '生成未完成：' + whyI);
        sgShowErr(whyI + '；可点「重试」重新生成，当前已有歌词不会被清空', true);
        return true;
      }
      return false;
    }
    sgSetProgress(pct, j.stage || j.status_text || '', typeLabel, methodNote);
    if (j.error){
      sgStopPoll();
      sg.running = false;
      sg.idleHits = 0;
      sgSetBusy(false);
      sgSetProgress(pct || prevPct || 0, '生成未完成：' + String(j.error).slice(0, 80));
      sgShowErr(String(j.error) + '（可点「重试」；当前已有歌词不会被清空）', true);
      return true;
    }
    if (j.done === true){
      sg.idleHits = 0;
      var result = (j.result != null) ? j.result : j;
      sgHandleDone(k, result);
      return true;
    }
    sg.idleHits = 0;
    return false;
  }
  function sgStartPoll(k){
    sgStopPoll();
    var mySeq = sg.seq;
    sg.startTs = Date.now();
    function tick(){
      if (mySeq !== sg.seq) return;
      if (curKey() !== k){
        /* W62：切歌后旧任务轮询立即复位，不再把「正在智能生成中…」的 busy 状态带到新曲 */
        sgStopPoll();
        sg.running = false;
        sg.key = '';
        sg.idleHits = 0;
        sgSetBusy(false);
        sgHideErr();
        return;
      }
      if (!isPanelOpen()){ sg.timer = null; return; }
      var ctrl = null;
      try{ if (typeof AbortController !== 'undefined') ctrl = new AbortController(); }catch(e0){ ctrl = null; }
      var toT = ctrl ? setTimeout(function(){ try{ ctrl.abort(); }catch(e1){} }, 9000) : null;
      fetch('/api/lyric/smart_gen_status?key=' + encodeURIComponent(k), { cache: 'no-store', signal: ctrl ? ctrl.signal : undefined }).then(function(r){
        if (toT) clearTimeout(toT);
        return r.json().then(function(d){ return { status: r.status, data: d }; }, function(){ return { status: r.status, data: {} }; });
      }).then(function(res){
        if (mySeq !== sg.seq) return;
        if (curKey() !== k){
          sgStopPoll();
          sg.running = false;
          sg.key = '';
          sg.idleHits = 0;
          sgSetBusy(false);
          sgHideErr();
          return;
        }
        if (!isPanelOpen()){ sg.timer = null; return; }
        if (res.status === 404){
          sgStopPoll();
          sg.running = false;
          sgSetBusy(false);
          sgShowErr('智能字幕状态接口返回 404：后端尚未加载新接口，请重启后端后再试。', true);
          return;
        }
        var finished = sgApplyStatusPayload(k, res.data);
        if (finished) return;
        if (Date.now() - sg.startTs > 300000){
          sgStopPoll();
          sg.running = false;
          sgSetBusy(false);
          var lpTo = sg.lastPct || 0;
          sgSetProgress(lpTo, '生成超时：后台超过 5 分钟未返回结果（最后进度 ' + lpTo + '%）');
          sgShowErr('后台生成超过 5 分钟仍未完成（最后进度 ' + lpTo + '%）；可点「重试」重新生成，当前已有歌词不会被清空。', true);
          return;
        }
        sg.timer = setTimeout(tick, 700);
      }).catch(function(){
        if (toT) clearTimeout(toT);
        if (mySeq !== sg.seq) return;
        if (curKey() !== k){
          sgStopPoll();
          sg.running = false;
          sg.key = '';
          sg.idleHits = 0;
          sgSetBusy(false);
          return;
        }
        if (!isPanelOpen()){ sg.timer = null; return; }
        sg.timer = setTimeout(tick, 900);
      });
    }
    tick();
  }
  function sgStart(){
    var k = curKey();
    if (!k){
      sgShowErr('当前还没有正在播放的歌曲，请先播放一首歌再生成字幕。', false);
      return;
    }
    sgStopPoll();
    var mySeq = sg.seq;
    sg.key = k;
    sg.running = true;
    sg.idleHits = 0;
    sg.appliedSig = '';
    sg.startTs = Date.now();
    sgHideErr();
    sgSetSummary('');
    sgSetBusy(true);
    sgSetProgress(2, '正在提交任务，程序自动判断视频类型与最优方案…', '', '');
    /* W62：POST 加 20s 超时（此前后端若在找曲目/读配置处卡住，按钮会永远停在「正在智能生成中…」2%） */
    var ctrl = null;
    try{ if (typeof AbortController !== 'undefined') ctrl = new AbortController(); }catch(e0){ ctrl = null; }
    var toT = ctrl ? setTimeout(function(){ try{ ctrl.abort(); }catch(e1){} }, 20000) : null;
    fetch('/api/lyric/smart_gen', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ key: k, fast: true, force: true }),
      signal: ctrl ? ctrl.signal : undefined
    }).then(function(r){
      if (toT) clearTimeout(toT);
      return r.json().then(function(d){ return { status: r.status, data: d }; }, function(){ return { status: r.status, data: {} }; });
    }).then(function(res){
      if (mySeq !== sg.seq) return;
      if (!isPanelOpen()) return; // 面板已关：后台继续，再次打开时恢复状态
      if (res.status === 404){
        sg.running = false; sgSetBusy(false);
        sgShowErr('智能生成接口返回 404：后端还没加载新接口，请重启后端程序后再点。', true);
        return;
      }
      var j = res.data || {};
      if (j.error && !j.running && j.state !== 'queued'){
        sg.running = false; sgSetBusy(false);
        sgShowErr(String(j.error) + '（可点「重试」；当前已有歌词不会被清空）', true);
        return;
      }
      if (j.done === true && j.result){
        sgHandleDone(k, j.result);
        return;
      }
      if (curKey() === k) sgStartPoll(k);
    }).catch(function(e){
      if (toT) clearTimeout(toT);
      if (mySeq !== sg.seq) return;
      if (!isPanelOpen()) return;
      sg.running = false; sgSetBusy(false);
      var em = (e && e.name === 'AbortError') ? '提交任务超时（20 秒无响应）' : ('网络请求失败或超时：' + ((e && e.message) || '网络错误'));
      sgShowErr(em + '（可点「重试」）', true);
    });
  }
  function sgResumeOnOpen(){
    var k = curKey();
    if (!k) return;
    /* W62：上次面板关闭/切歌留下的 busy 状态若属于别的曲，先清掉，避免新曲一打开就永远「正在智能生成中…」 */
    if (sg.running && sg.key && sg.key !== k){
      sg.running = false;
      sg.key = '';
      sg.idleHits = 0;
      sgSetBusy(false);
      sgHideErr();
    }
    if (sg.running && sg.key === k){
      sgSetBusy(true);
      sgStartPoll(k);
      return;
    }
    fetch('/api/lyric/smart_gen_status?key=' + encodeURIComponent(k), { cache: 'no-store' }).then(function(r){
      return r.json().then(function(d){ return { status: r.status, data: d }; }, function(){ return { status: r.status, data: {} }; });
    }).then(function(res){
      if (!isPanelOpen() || curKey() !== k) return;
      if (res.status !== 200 || !res.data) return;
      var j = res.data;
      if (j.running){
        sg.key = k; sg.running = true; sg.idleHits = 0;
        sgSetBusy(true);
        sgApplyStatusPayload(k, j);
        sgStartPoll(k);
      } else if (j.done === true || j.error || j.cancelled === true || j.preempted === true){
        sg.key = k;
        sgApplyStatusPayload(k, j);
      } else {
        /* W62：后端无该曲活跃任务（已收尾/已过期）→ 回到就绪态，按钮不再卡在「正在智能生成中…」 */
        sg.running = false;
        sg.key = '';
        sg.idleHits = 0;
        sgSetBusy(false);
        sgHideErr();
      }
    }).catch(function(){});
  }
  function setBudgetUI(b, msg){
    if (!BUDGET_DESC[b]) b = 'balanced';
    var btns = document.querySelectorAll('#bmLc2BudSeg [data-bmlc-budget]');
    for (var i = 0; i < btns.length; i++){
      btns[i].classList.toggle('active', btns[i].getAttribute('data-bmlc-budget') === b);
    }
    var d = $('bmLc2BudDesc');
    if (d) d.textContent = BUDGET_DESC[b];
    var m = $('bmLc2BudMsg');
    if (m){
      if (msg){
        m.textContent = msg;
        m.className = 'bmlc2-budmsg' + (msg.indexOf('失败') >= 0 ? ' err' : '');
      } else {
        m.textContent = '';
        m.className = 'bmlc2-budmsg';
      }
    }
    state.budget = b;
  }
  function loadAutoCfgOnce(){
    if (state.cfgLoaded) return;
    state.cfgLoaded = true;
    fetch('/api/lyric/auto_cfg', { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
      if (!j || typeof j !== 'object') return;
      var cfg = (j.cfg && typeof j.cfg === 'object') ? j.cfg : j;
      if (cfg.budget && BUDGET_DESC[cfg.budget]) setBudgetUI(cfg.budget);
    }).catch(function(){});
  }
  function pickBudget(b){
    if (!BUDGET_DESC[b]) return;
    setBudgetUI(b, '正在保存性能预算…');
    fetch('/api/lyric/auto_cfg', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ budget: b })
    }).then(function(r){
      return r.json().then(function(d){ return { status: r.status, data: d }; }, function(){ return { status: r.status, data: {} }; });
    }).then(function(res){
      if (res.status === 404){
        setBudgetUI(b, '配置接口尚未就绪（重启后端后可保存），当前界面已生效');
        return;
      }
      var d = res.data || {};
      if (d.error){ setBudgetUI(b, '保存失败：' + d.error); return; }
      var cfg = (d.cfg && typeof d.cfg === 'object') ? d.cfg : d;
      if (cfg.budget && BUDGET_DESC[cfg.budget]) setBudgetUI(cfg.budget, '已保存：' + BUDGET_LABEL[cfg.budget]);
      else setBudgetUI(b, '已保存：' + BUDGET_LABEL[b]);
    }).catch(function(e){
      setBudgetUI(b, '保存失败：' + ((e && e.message) || '网络错误'));
    });
  }
  function syncMlChipLabels(p){
    var map = [['orig', '原文', 'bmW5MlOrig'], ['phon', '罗马音', 'bmW5MlPhon'], ['tr', '中文对照', 'bmW5MlTr']];
    for (var i = 0; i < map.length; i++){
      var el = $(map[i][2]);
      if (!el) continue;
      var on = !!p[map[i][0]];
      el.classList.toggle('on', on);
      el.setAttribute('aria-pressed', on ? 'true' : 'false');
      el.textContent = map[i][1] + ' ' + (on ? '开' : '关');
    }
  }

  /* ==================== 面板结构 ==================== */
  function panelHtml(){
    var platsHtml = '';
    for (var i = 0; i < PLATS.length; i++){
      platsHtml += '<button type="button" class="bmlc2-chip" data-plat="' + PLATS[i][0] + '" aria-pressed="false">' + esc(PLATS[i][1]) + '</button>';
    }
    return ''
      + '<div class="bmlt-head">'
      +   '<span class="bmlt-title">歌词工具</span>'
      +   '<span class="bmlt-sub">找词 · 换源 · 重打轴 · 生成字幕</span>'
      +   '<button type="button" class="bmlt-x" id="bmLcClose" title="关闭（Esc）" aria-label="关闭歌词工具">×</button>'
      + '</div>'
      + '<div class="bmlt-cur"><span class="bmlt-cur-t">当前歌词：<b id="bmLcCurSrc">—</b></span></div>'
      + '<div class="bmlt-acts">'
      +   '<button type="button" class="bmlc2-btn bmlt-act primary" id="bmLc2SongId" title="听歌识曲：识别视频真实 BGM、动画 OP/ED 出处（面板内显示进度与结果）">🎧 听歌识曲</button>'
      +   '<button type="button" class="bmlc2-btn bmlt-act" id="bmLc2Rematch" title="丢弃当前歌词缓存，重新自动匹配本曲歌词">🔄 重新匹配当前曲</button>'
      +   '<span class="bmlt-cap" id="bmLtCap" title="当前曲">当前曲</span>'
      + '</div>'
      + '<div class="bmlt-body">'
      +   '<div class="bmlt-col bmlt-col-l" id="bmLtColL">'
      +     '<section class="bmlt-sec" data-bm-lc-sec="find">'
      +       '<div class="bmlt-sec-t"><span>① 歌词来源</span><span class="bmlc2-sec-sub">点一行立即应用</span></div>'
      +       '<div class="bmlc2-chips" id="bmLc2Plats" role="group" aria-label="歌词平台">' + platsHtml + '</div>'
      +       '<div class="bmlc2-search">'
      +         '<input type="search" class="bmlc2-inp" id="bmLc2Q" placeholder="歌名 / 歌手关键词（留空按当前曲名）" autocomplete="off">'
      +         '<button type="button" class="bmlc2-btn primary" id="bmLc2Search">搜索</button>'
      +       '</div>'
      +       '<div class="bmlc2-status" id="bmLc2SrcStatus"></div>'
      +       '<div class="bmlc2-status" id="bmLc2SidStatus"></div>'
      +       '<div class="bmlc2-srclist" id="bmLc2SrcList"></div>'
      +     '</section>'
      +     '<section class="bmlt-sec" data-bm-lc-sec="subtitle">'
      +       '<div class="bmlt-sec-t"><span>③ 生成字幕（智能一键）</span><span class="bmlc2-sec-sub">自动判断方案</span></div>'
      +       '<div class="bmlc2-actrow">'
      +         '<button type="button" class="bmlc2-btn primary" id="bmLc2Gen" title="智能生成当前歌词字幕：程序自动判断原词对轴 / 听写 / 云字幕，一键完成">生成字幕（智能一键）</button>'
      +       '</div>'
      +       '<div class="bmlc2-prog" id="bmLc2GenProg">'
      +         '<div class="bmlc2-prog-top"><span class="bmlc2-stage" id="bmLc2GenStage">准备就绪，点击上方按钮一键生成</span><b class="bmlc2-pct" id="bmLc2GenPct">0%</b></div>'
      +         '<div class="bmlc2-bar-track"><div class="bmlc2-bar-fill" id="bmLc2GenBar"></div></div>'
      +         '<div class="bmlc2-note" id="bmLc2GenNote"></div>'
      +         '<div class="bmlc2-gentags"><span class="bmlc2-gentype" id="bmLc2GenType" style="display:none"></span></div>'
      +         '<div class="bmlc2-gen-sum" id="bmLc2GenSummary" style="display:none"></div>'
      +         '<div class="bmlc2-gen-src" id="bmLc2SrcInfo" style="display:none"></div>'
      +       '</div>'
      +       '<div class="bmlc2-err hidden" id="bmLc2GenErr"><span class="bmlc2-err-txt" id="bmLc2GenErrTxt"></span><button type="button" class="bmlc2-btn sm" id="bmLc2GenRetry">重试</button></div>'
      +       '<div class="bmlc2-budget">'
      +         '<span class="bmlc2-budget-lb">性能预算</span>'
      +         '<div class="bmlc2-seg" id="bmLc2BudSeg" role="group" aria-label="性能预算">'
      +           '<button type="button" class="bmlc2-seg-btn" data-bmlc-budget="eco">省资源</button>'
      +           '<button type="button" class="bmlc2-seg-btn active" data-bmlc-budget="balanced">自动均衡</button>'
      +           '<button type="button" class="bmlc2-seg-btn" data-bmlc-budget="fast">极速优先</button>'
      +         '</div>'
      +       '</div>'
      +       '<div class="bmlc2-buddesc" id="bmLc2BudDesc">' + esc(BUDGET_DESC.balanced) + '</div>'
      +       '<div class="bmlc2-budmsg" id="bmLc2BudMsg"></div>'
      +     '</section>'
      +   '</div>'
      +   '<div class="bmlt-col bmlt-col-r" id="bmLtColR">'
      +     '<section class="bmlt-sec" data-bm-lc-sec="retime">'
      +       '<div class="bmlt-sec-t"><span>② 重新打轴</span><span class="bmlc2-sec-sub">只校准时间，不改歌词文字</span></div>'
      +       '<div class="bmlc2-actrow">'
      +         '<button type="button" class="bmlc2-btn warn" id="bmLc2RetimeNow" title="保留当前歌词文字不变，按本曲人声重新对齐时间轴（纯 CPU，不跑语音识别）">按当前歌词重打轴</button>'
      +         '<button type="button" class="bmlc2-btn warn" id="bmLc2RetimeManual" aria-expanded="false" title="按歌名搜原词或手动修改歌词后，再用本曲人声重新打轴">搜原词 / 改词重打轴…</button>'
      +       '</div>'
      +       '<div class="bmlc2-status" id="bmLc2RetimeStatus"></div>'
      +       '<div class="bmlc2-fold" id="bmLc2SrBox">'
      +         '<div class="bmlc2-fold-in">'
      +           '<div class="bmlc2-srbox">'
      +             '<div class="bmlc2-sr-tip">适合「歌词内容对、时间轴不对」：不请求听歌识曲，直接搜原词或改词后用本曲人声重新配时间，文字一字不改。</div>'
      +             '<div class="bmlc2-search">'
      +               '<input type="text" class="bmlc2-inp" id="bmLc2SrQuery" placeholder="输入原歌曲名，例如：朋友的酒" autocomplete="off">'
      +               '<button type="button" class="bmlc2-btn" id="bmLc2SrFind">查找原词预览</button>'
      +             '</div>'
      +             '<div class="bmlc2-sr-tools">'
      +               '<button type="button" class="bmlc2-btn sm" id="bmLc2SrUseCur">填入当前歌词</button>'
      +               '<span class="bmlc2-sr-hint">下方文本可直接修改（二创改词也能改完再对轴）</span>'
      +             '</div>'
      +             '<textarea class="bmlc2-ta" id="bmLc2SrText" spellcheck="false" placeholder="点击「查找原词预览」自动填入原词，或手动粘贴歌词（一行一句）"></textarea>'
      +             '<div class="bmlc2-status" id="bmLc2SrStatus"></div>'
      +             '<div class="bmlc2-sr-foot"><button type="button" class="bmlc2-btn primary" id="bmLc2SrRun">开始重打轴</button></div>'
      +           '</div>'
      +         '</div>'
      +       '</div>'
      +     '</section>'
      +     '<section class="bmlt-sec bm-w5-ml-box" data-bm-lc-sec="multi" id="bmW5MlSec">'
      +       '<div class="bmlt-sec-t">多语言歌词显示（原文 / 罗马音 / 中文对照）</div>'
      +       '<div class="bm-w5-ml-chips">'
      +         '<button type="button" class="bm-w5-ml-chip" data-bm-ml="orig" id="bmW5MlOrig" aria-pressed="true">原文 开</button>'
      +         '<button type="button" class="bm-w5-ml-chip" data-bm-ml="phon" id="bmW5MlPhon" aria-pressed="true">罗马音 开</button>'
      +         '<button type="button" class="bm-w5-ml-chip" data-bm-ml="tr" id="bmW5MlTr" aria-pressed="true">中文对照 开</button>'
      +       '</div>'
      +       '<div class="bmlt-hint bm-w5-ml-note" id="bmW5MlNote">默认全开（有数据时）：原文优先，罗马音/音标在上，中文译文作次级对照；俄文缺罗马音时自动离线转写；偏好保存在本机。</div>'
      +     '</section>'
      +   '</div>'
      + '</div>'
      + '<div class="bmlt-foot">所有操作都在本面板内完成，不再弹出二级窗口；歌词文字与音频不会被修改，生成过程可随时关闭面板。</div>';
  }

  function bindEvents(panel){
    var closeBtn = $('bmLcClose');
    if (closeBtn){
      closeBtn.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        try{
          if (window.__bmW2Lyric && typeof window.__bmW2Lyric.close === 'function'){ window.__bmW2Lyric.close(); return; }
        }catch(err){}
        panel.classList.remove('bmlt-on');
        panel.setAttribute('aria-hidden', 'true');
        var eb = $(ENTRY_ID); if (eb) eb.setAttribute('aria-expanded', 'false');
      });
    }
    var platsBox = $('bmLc2Plats');
    if (platsBox){
      platsBox.addEventListener('click', function(e){
        var chip = e.target && e.target.closest ? e.target.closest('.bmlc2-chip[data-plat]') : null;
        if (!chip) return;
        e.preventDefault(); e.stopPropagation();
        var v = chip.getAttribute('data-plat');
        if (!v) return;
        state.platOn[v] = !state.platOn[v];
        syncPlatChips();
        scheduleProbe();
      });
    }
    var qInp = $('bmLc2Q');
    if (qInp){
      qInp.addEventListener('keydown', function(e){
        if (e.key === 'Enter'){
          e.preventDefault(); e.stopPropagation();
          probeSources(String(qInp.value || '').trim(), { force: true });
        }
      });
    }
    var searchBtn = $('bmLc2Search');
    if (searchBtn){
      searchBtn.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        probeSources(String(qInp ? qInp.value : '').trim(), { force: true });
      });
    }
    var rematchBtn = $('bmLc2Rematch');
    if (rematchBtn){
      rematchBtn.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); onRematch(); });
    }
    var songIdBtn = $('bmLc2SongId');
    if (songIdBtn){
      songIdBtn.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); sidStart(); });
    }
    var listBox = $('bmLc2SrcList');
    if (listBox){
      listBox.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        var ver = e.target && e.target.closest ? e.target.closest('[data-ver-src]') : null;
        if (ver){
          var rowEl = ver.closest('.bmlc2-srow');
          toggleCands(ver.getAttribute('data-ver-src'), rowEl);
          return;
        }
        var candEl = e.target && e.target.closest ? e.target.closest('.bmlc2-cand') : null;
        if (candEl){
          pickCandidate(candEl.getAttribute('data-cand-src'), candEl.getAttribute('data-cand-id'), candEl.getAttribute('data-cand-title') || '', candEl.getAttribute('data-cand-time-ok') || '1');
          return;
        }
        var row = e.target && e.target.closest ? e.target.closest('.bmlc2-srow') : null;
        if (row){
          if (state.srcBusy) return;
          pickSource(row.getAttribute('data-src'));
        }
      });
    }
    var retimeNow = $('bmLc2RetimeNow');
    if (retimeNow){
      retimeNow.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); onRetimeNow(); });
    }
    var retimeManual = $('bmLc2RetimeManual');
    if (retimeManual){
      retimeManual.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); toggleManualFold(); });
    }
    var srQuery = $('bmLc2SrQuery');
    if (srQuery){
      srQuery.addEventListener('input', function(){ srQuery.setAttribute('data-auto', '0'); });
      srQuery.addEventListener('keydown', function(e){
        if (e.key === 'Enter'){ e.preventDefault(); e.stopPropagation(); onSrFind(); }
      });
    }
    var srFind = $('bmLc2SrFind');
    if (srFind) srFind.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); onSrFind(); });
    var srUseCur = $('bmLc2SrUseCur');
    if (srUseCur) srUseCur.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); onSrUseCur(); });
    var srRun = $('bmLc2SrRun');
    if (srRun) srRun.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); onSrRun(); });
    var genBtn = $('bmLc2Gen');
    if (genBtn) genBtn.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); sgStart(); });
    var genRetry = $('bmLc2GenRetry');
    if (genRetry) genRetry.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); sgStart(); });
    var budSeg = $('bmLc2BudSeg');
    if (budSeg){
      budSeg.addEventListener('click', function(e){
        var b = e.target && e.target.closest ? e.target.closest('[data-bmlc-budget]') : null;
        if (!b) return;
        e.preventDefault(); e.stopPropagation();
        pickBudget(b.getAttribute('data-bmlc-budget'));
      });
    }
  }

  function onPanelOpened(){
    state.panelOpen = true;
    updateCurSrc();
    try{
      var wp = (window.__bmW5Multi && typeof window.__bmW5Multi.getPrefs === 'function') ? window.__bmW5Multi.getPrefs() : null;
      if (wp) syncMlChipLabels(wp);
    }catch(e0){}
    try{
      var q = ($('bmLc2Q') && $('bmLc2Q').value || '').trim();
      probeSources(q, {});
    }catch(e1){}
    loadAutoCfgOnce();
    sgResumeOnOpen();
  }
  function onPanelClosed(){
    state.panelOpen = false;
    sgStopPoll();      // 关闭面板立即停止轮询（保留 sg.running，再次打开可恢复）
    sidStopPoll();
    sid.active = false;
  }
  function onPanelClassChange(panel){
    var openNow = panel.classList.contains('bmlt-on');
    if (openNow && !state.panelOpen) onPanelOpened();
    else if (!openNow && state.panelOpen) onPanelClosed();
  }

  function enhance(panel){
    if (!panel || panel.getAttribute('data-bm-w8-ready') === '1') return false;
    panel.setAttribute('data-bm-w8-ready', '1');
    panel.innerHTML = panelHtml();
    initPlatState();
    syncPlatChips();
    var sq = $('bmLc2SrQuery');
    if (sq){ sq.value = guessSongName(); sq.setAttribute('data-auto', '1'); }
    bindEvents(panel);
    updateCurSrc();
    try{ setBudgetUI('balanced'); }catch(e0){}
    try{
      if (panel._bmW8Mo) panel._bmW8Mo.disconnect();
      panel._bmW8Mo = new MutationObserver(function(){ onPanelClassChange(panel); });
      panel._bmW8Mo.observe(panel, { attributes: true, attributeFilter: ['class'] });
    }catch(e1){}
    state.panelOpen = panel.classList.contains('bmlt-on');
    if (state.panelOpen) onPanelOpened();
    // 内容替换后通知原定位逻辑按新高度重新计算（只触发 resize 监听，不打开任何弹层）
    try{
      requestAnimationFrame(function(){
        try{ window.dispatchEvent(new Event('resize')); }catch(e){}
      });
    }catch(e2){
      setTimeout(function(){ try{ window.dispatchEvent(new Event('resize')); }catch(e){} }, 40);
    }
    if (bodyMo){ try{ bodyMo.disconnect(); }catch(e3){} bodyMo = null; }
    return true;
  }

  function scanForPanel(){
    var p = $(PANEL_ID);
    if (p && p.getAttribute('data-bm-w8-ready') !== '1'){
      try{ return enhance(p); }catch(e){ return false; }
    }
    return false;
  }

  if (!scanForPanel()){
    try{
      bodyMo = new MutationObserver(function(){
        var p = $(PANEL_ID);
        if (p && p.getAttribute('data-bm-w8-ready') !== '1'){
          try{ enhance(p); }catch(e){}
        }
      });
      bodyMo.observe(document.body, { childList: true, subtree: true });
    }catch(e){}
    setTimeout(scanForPanel, 400);
    setTimeout(scanForPanel, 1200);
    setTimeout(scanForPanel, 2600);
  }

  /* ==================== 调试 / 测试接口 ==================== */
  window.__bmW8Lc = {
    version: '8.0.0',
    ids: {
      panel: PANEL_ID, entry: ENTRY_ID,
      plats: 'bmLc2Plats', query: 'bmLc2Q', srcList: 'bmLc2SrcList', srcStatus: 'bmLc2SrcStatus',
      retimeNow: 'bmLc2RetimeNow', retimeManual: 'bmLc2RetimeManual', srBox: 'bmLc2SrBox',
      gen: 'bmLc2Gen', genStage: 'bmLc2GenStage', genPct: 'bmLc2GenPct', genBar: 'bmLc2GenBar'
    },
    probe: function(q){ probeSources(q || '', { force: true }); },
    refresh: function(){ updateCurSrc(); },
    closeFold: function(){ toggleManualFold(false); },
    getState: function(){
      var p = $(PANEL_ID);
      return {
        init: !!window.__bmW8LcInit,
        ready: !!(p && p.getAttribute('data-bm-w8-ready') === '1'),
        panelOpen: isPanelOpen(),
        key: curKey(),
        plats: checkedPlatforms(),
        srcData: (state.srcData || []).map(function(x){ return x.id; }),
        srcQuery: state.srcQ,
        candOpen: state.candOpen,
        retimeBusy: state.retimeBusy,
        srBusy: state.srBusy,
        budget: state.budget,
        sg: { key: sg.key, running: sg.running, pct: sg.lastPct, appliedSig: sg.appliedSig, hasTimer: !!sg.timer },
        sid: { key: sid.key, active: !!sid.active, hasTimer: !!sid.timer }
      };
    }
  };
})();
