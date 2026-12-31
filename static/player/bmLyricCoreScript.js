
/* =========================================================================
 * BmLyricCore —— 全程序唯一歌词播放器内核（Single Source of Truth）
 * 主列表 / 全屏经典 / KTV2 错行双排 / 背景大歌词 / 调节面板预览 全部只是纯渲染视图，
 * 共享唯一时钟、唯一行索引、唯一注音与译文开关、唯一美术变量；每个视图独立 try/catch 隔离。
 * ========================================================================= */
(function(){
  if (window.BmLyricCore) return;

  var IS_WP = !!(window.__WP_MODE__ || /[?&]wp=1\b/.test(location.search));
  var core = {
    active: true,
    version: 1,
    state: {
      key: '', lines: [], time: 0, tLyric: 0, idx: -1, rawIdx: -1, nextIdx: -1,
      curLine: null, nextLine: null, curPhon: '', nextPhon: '', curTr: '', nextTr: '',
      progress: 0, phonOn: false, trOn: false, layoutMode: 'classic',
      creditOn: false, lyricOn: true, curText: '', nextText: '', title: '',
      style: {}
    },
    renderers: {},
    rendererOrder: ['mainListView', 'stageClassicView', 'bgLyricView', 'previewView']
  };
  window.BmLyricCore = core;

  var _inTick = false, _lastTickAt = 0, _tickTimer = null, _worker = null;
  var _lastStyleSig = '', _lastIdxForAnim = -999, _lastBgKey = '';
  var _rootCache = {};
  var _wpClock = { t: 0, at: 0, playing: false, valid: false, lines: null, title: '' };
  var _testVirtualTime = null;
  var _phonListeners = [];

  function $(id){ return document.getElementById(id); }
  function live(el){ return !!(el && el.isConnected); }
  var _idCache = Object.create(null);
  function byId(id){
    // 元素引用缓存：仅缓存仍在文档中的节点，断连即重查（歌单/舞台重建后自动失效，零脏引用）
    var c = _idCache[id];
    if (c && c.isConnected) return c;
    var el = $(id);
    if (!el || !el.isConnected){
      try{ el = document.querySelector('#' + id); }catch(e){ el = null; }
    }
    if (el && el.isConnected){ _idCache[id] = el; return el; }
    return null;
  }
  function bridge(){ return window.__bmLyrBridge || null; }

  function setText(el, v){
    if (!live(el)) return;
    v = String(v == null ? '' : v);
    if (el.textContent !== v) el.textContent = v;
  }
  function setDisp(el, show, important){
    if (!live(el)) return;
    var val = show ? 'block' : 'none';
    var cur = el.style.getPropertyValue('display');
    var pri = el.style.getPropertyPriority('display');
    if (cur !== val || (important && pri !== 'important') || (!important && pri)){
      if (important) el.style.setProperty('display', val, 'important');
      else el.style.setProperty('display', val);
    }
  }
  function setVarOnce(el, name, val){
    if (!live(el)) return;
    var key = (el.id || '_root') + '|' + name;
    if (_rootCache[key] === val) return;
    _rootCache[key] = val;
    el.style.setProperty(name, val);
  }
  function setP(el, pct){
    if (!live(el)) return;
    // 自校验真实内联 --p：既避免重复写，也能在外部改写了 --p 导致缓存失配时自动纠正
    if (el._bmkLastP === pct && el.style.getPropertyValue('--p') === pct) return;
    el._bmkLastP = pct;
    el._lastSweepP = pct;
    el.style.setProperty('--p', pct);
  }

  /* W51 统一歌词服务：唯一「行内容写入器」——全屏经典 / KTV2 / 背景 / 预览 / K歌小窗 / 旧K歌层 全部复用同一函数；
     row = { cur(进度节点), base(底字), fill(扫色层), inner(内描边), phon, tr, phonImp, trImp, textOnlyPhon, textOnlyTr }，
     d = { text, phon, tr, pct } —— 内容全部来自同一份 core.state（computeState）。 */
  function paintRow(row, d){
    if (!row) return;
    d = d || {};
    var txt = String(d.text == null ? '' : d.text);
    setText(row.base, txt);
    if (row.fill) setText(row.fill, txt);
    if (row.inner) setText(row.inner, txt);
    if (row.phon){
      var ph = d.phon ? String(d.phon) : '';
      setText(row.phon, ph);
      if (!row.textOnlyPhon) setDisp(row.phon, !!ph, row.phonImp === true);
    }
    if (row.tr){
      var tr = d.tr ? String(d.tr) : '';
      setText(row.tr, tr);
      if (!row.textOnlyTr) setDisp(row.tr, !!tr, row.trImp === true);
    }
    if (d.pct != null){
      if (row.cur) setP(row.cur, d.pct);
      if (row.fill) setP(row.fill, d.pct);
    }
  }
  core.paintRow = paintRow;
  core.util = { setText: setText, setDisp: setDisp, setP: setP, setVarOnce: setVarOnce, byId: byId, live: live };

  function isCreditObj(o){
    var b = bridge();
    if (b && b.isCredit){ try{ return b.isCredit(o); }catch(e){} }
    if (window.__bmIsCreditLine && o){ try{ return !!window.__bmIsCreditLine(o.text); }catch(e){} }
    return false;
  }
  function cleanTxt(s){
    var b = bridge();
    if (b && b.cleanText){ try{ return b.cleanText(s); }catch(e){} }
    return String(s == null ? '' : s);
  }
  function getKtv2Explicit(){
    try{
      return localStorage.getItem('bm_ktv2_explicit') === '1' || sessionStorage.getItem('bm_ktv2_explicit') === '1';
    }catch(e){ return false; }
  }
  function getLayoutMode(){
    var b = bridge(), c = (b && b.fx) || {};
    return (c.layoutMode === 'ktv2' && getKtv2Explicit()) ? 'ktv2' : 'classic';
  }

  function bmHeardLatSec(){
    try{ return (typeof window.__bmAudioLatency === 'function') ? (Number(window.__bmAudioLatency()) || 0) : 0; }catch(e){ return 0; }
  }
  function computeTime(){
    if (_testVirtualTime != null) return Number(_testVirtualTime) || 0;
    if (IS_WP && _wpClock.valid){
      var nowPerf = performance.now();
      var wt = (_wpClock.playing && nowPerf - _wpClock.at < 2500)
        ? Math.max(0, _wpClock.t + (nowPerf - _wpClock.at) / 1000)
        : Math.max(0, _wpClock.t);
      /* W43-A5 批次1：听感时间 = currentTime − L；LS 关闭时 L=0 */
      return wt - bmHeardLatSec();
    }
    var a = document.getElementById('audio');
    var t = a ? (Number(a.currentTime) || 0) : 0;
    if (window.__bmFxTestT != null && isFinite(Number(window.__bmFxTestT))) t = Number(window.__bmFxTestT);
    /* W43-A5 批次1：__bmFxTestT 注入同样平移（平移量 == L，便于验证 st.tLyric）；LS 关闭时 L=0 */
    return t - bmHeardLatSec();
  }

  function computeProgress(line, tLyric, lines, idx){
    if (!line) return 0;
    var b = bridge();
    if (b && b.revMode) return 1;
    try{
      if (window.__bmTempo && window.__bmTempo.getState){
        var ts = window.__bmTempo.getState();
        if (ts && (ts.reverse || ts.revActive)) return 1;
      }
    }catch(e){}
    var lt = Number(line.t) || 0;
    var nt = (idx + 1 < lines.length) ? Number(lines[idx + 1].t) : NaN;
    var end = (Number(line.end) > lt) ? Number(line.end) : (isFinite(nt) && nt > lt ? nt : lt + 5);
    if (isFinite(nt) && nt > lt + 0.15 && end > nt) end = nt;
    var p = (tLyric - lt) / Math.max(0.3, end - lt);
    if (!isFinite(p)) p = 0;
    return Math.max(0, Math.min(1, p));
  }

  core.computeTime = computeTime;
  core.computeProgress = computeProgress;

  function computePhon(l, rawI){
    if (!state_ref_phon()) return '';
    if (!l || isCreditObj(l)) return '';
    try{ if (window.__bmGetStagePhonForLine){ return String(window.__bmGetStagePhonForLine(l, rawI) || '').trim(); } }catch(e){}
    if (l.phon) return String(l.phon).trim();
    return '';
  }
  function state_ref_phon(){ return core.state.phonOn; }

  function computeTr(idx, l){
    if (!core.state.trOn || idx < 0 || !l) return '';
    try{
      if (window.__bmGetTranslationForLine){
        var s = window.__bmGetTranslationForLine(idx);
        if (s) return String(s).trim();
      }
    }catch(e){}
    if (l.tr) return String(l.tr).trim();
    if (l.trans) return String(l.trans).trim();
    return '';
  }

  function computeStyle(){
    var b = bridge(), c = (b && b.fx) || {};
    var fs = Math.max(12, Math.round(Number(c.fs) || 44));
    var nextFs = Math.max(10, Math.round(Number(c.nextFs) || Math.round(fs * 0.56)));
    var stroke = Math.max(0, Number(c.stroke) || 0);
    var sc = /^#[0-9a-fA-F]{6}$/.test(c.strokeColor || '') ? c.strokeColor : '#0a1020';
    var fm = (b && b.fillMode) || 'accent';
    var fc = (b && b.fillColor) || '';
    var accent = (fm === 'custom' && /^#[0-9a-fA-F]{6}$/.test(fc)) ? fc : (c.accent || '#5ef2ff');
    return {
      fs: fs, nextFs: nextFs, stroke: stroke, strokeColor: sc, accent: accent,
      base: c.baseColor || '#ffffff', next: c.nextColor || '#d4def2',
      phonColor: (document.body.getAttribute('data-lyr-fill') === 'pure' ? accent : 'rgba(225,238,255,.92)'),
      trColor: '#9fe8ff',
      fontFamily: "'Segoe UI','Microsoft YaHei','PingFang SC','Noto Sans CJK SC',sans-serif",
      weight: 900, animMode: (b && b.animMode) || 'fade',
      showNext: c.showNext !== false, showTitle: c.showTitle !== false,
      opacity: (Number(c.opacity) >= 0 ? Number(c.opacity) : 100) / 100
    };
  }

  function applyStyleVars(st){
    var root = document.documentElement;
    if (!root) return;
    var sw = (Math.round(st.stroke * 10) / 10) + 'px';
    setVarOnce(root, '--uni-accent', st.accent);
    setVarOnce(root, '--uni-fs', st.fs + 'px');
    setVarOnce(root, '--uni-next-fs', st.nextFs + 'px');
    setVarOnce(root, '--uni-sw', sw);
    setVarOnce(root, '--uni-sc', st.strokeColor);
    setVarOnce(root, '--uni-phon-color', st.phonColor);
    setVarOnce(root, '--uni-tr-color', st.trColor);
    setVarOnce(root, '--uni-base', st.base);
    setVarOnce(root, '--uni-next', st.next);
    var sig = [st.fs, st.nextFs, st.stroke, st.strokeColor, st.accent, st.base, st.next, st.opacity].join('|');
    if (sig !== _lastStyleSig){
      _lastStyleSig = sig;
      try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(e){}
    }
  }

  function computeState(){
    var st = core.state, b = bridge();
    var a = document.getElementById('audio');
    st.key = (b && b.curKey) || (window.__bmMain && window.__bmMain.curKey) || (IS_WP ? '' : '');
    st.title = (b && b.titleText) ? b.titleText() : '';
    if (IS_WP && _wpClock.title) st.title = _wpClock.title;

    var raw = (b && b.lines) || [];
    if (IS_WP && _wpClock.lines && _wpClock.lines.length){
      // 壁纸端始终使用推送帧里的最新行数组引用（带 phon/end），避免本地旧缓存滞后
      raw = _wpClock.lines;
    }
    st.lines = raw;
    st.time = computeTime();
    var off = (b && typeof b.offsetSec === 'number') ? b.offsetSec : (window.__bmMain ? (Number(window.__bmMain.ktvOffset) || 0) : 0);
    st.tLyric = st.time + (off || 0);

    st.phonOn = !!(b && b.phonOn);
    st.trOn = !!(window.__bmTrState && window.__bmTrState.on);
    st.layoutMode = getLayoutMode();
    st.creditOn = document.body.classList.contains('bm-show-credit');
    st.lyricOn = b && typeof b.lyricShownNow === 'boolean' ? b.lyricShownNow : true;

    var idx = -1, lo = 0, hi = raw.length - 1;
    while (lo <= hi){
      var mid = (lo + hi) >> 1;
      var mt = Number(raw[mid] && raw[mid].t);
      if ((isFinite(mt) ? mt : 0) <= st.tLyric){ idx = mid; lo = mid + 1; } else hi = mid - 1;
    }
    st.rawIdx = idx;

    // 信用行隐藏时统一解析到最近可见非信用行（与原 bmResolveVisibleIdx 同规则：先向后找，再向前找）
    var visIdx = idx;
    if (!st.creditOn && visIdx >= 0 && visIdx < raw.length && isCreditObj(raw[visIdx])){
      var found = -1, j;
      for (j = visIdx + 1; j < raw.length; j++){ if (!isCreditObj(raw[j])){ found = j; break; } }
      if (found < 0){ for (j = visIdx - 1; j >= 0; j--){ if (!isCreditObj(raw[j])){ found = j; break; } } }
      visIdx = found;
    }
    var nextIdx = -1;
    if (visIdx >= 0){
      for (var k = visIdx + 1; k < raw.length; k++){
        if (st.creditOn || !isCreditObj(raw[k])){ nextIdx = k; break; }
      }
    } else if (raw.length){
      for (var k0 = 0; k0 < raw.length; k0++){
        if (st.creditOn || !isCreditObj(raw[k0])){ nextIdx = k0; break; }
      }
    }
    st.idx = visIdx;
    st.nextIdx = nextIdx;
    st.curLine = (visIdx >= 0 && visIdx < raw.length) ? raw[visIdx] : null;
    st.nextLine = (nextIdx >= 0 && nextIdx < raw.length) ? raw[nextIdx] : null;
    st.curText = st.curLine ? cleanTxt(st.curLine.text || '').trim() : '';
    st.nextText = st.nextLine ? cleanTxt(st.nextLine.text || '').trim() : '';
    st.curPhon = computePhon(st.curLine, visIdx);
    st.nextPhon = computePhon(st.nextLine, nextIdx);
    st.curTr = computeTr(visIdx, st.curLine);
    st.nextTr = computeTr(nextIdx, st.nextLine);
    st.progress = computeProgress(st.curLine, st.tLyric, raw, visIdx);
    st.style = computeStyle();
    return st;
  }

  /* ---------------- 视图 1：主列表 #lyricList ---------------- */
  function mainListView(st){
    var b = bridge();
    /* W43-A5 批次1：st.time 已减 L（听感时间），而 updateMainList → updateLyric 会再减一次 L；
       这里加回 L 交回音频原始时钟（updateLyric 内统一 −L 后仍是听感时间），其它 raw currentTime 调用点不受影响 */
    if (b && b.updateMainList){ try{ b.updateMainList(st.time + bmHeardLatSec()); }catch(e){} }
    var box = byId('lyricList');
    if (!box) return;
    var rows = box.querySelectorAll('.lyric-line');
    if (!rows.length) return;
    var pct = (Math.round(st.progress * 1000) / 10).toFixed(1) + '%';
    var m = mainListView;
    // 性能优化：当前行/注音开关/行数/歌词行引用均未变时，非当前行的 cur/sung/--p/_bmkPhOn 不可能变化，
    // 只对当前行写进度即可（原实现每 50ms 甚至更高频遍历全部歌词行做 getAttribute+parseInt+两次 classList.contains）
    var canFast = (m._lastIdx === st.idx && m._lastPhon === st.phonOn && m._lastLen === rows.length && m._lastLines === st.lines && m._curRow && m._curRow.isConnected && m._curRow.parentNode === box);
    if (canFast){
      setP(m._curRow, pct);
      return;
    }
    m._lastIdx = st.idx; m._lastPhon = st.phonOn; m._lastLen = rows.length; m._lastLines = st.lines;
    m._curRow = null;
    for (var i = 0; i < rows.length; i++){
      var row = rows[i];
      if (!row.isConnected) continue;
      var ri = parseInt(row.getAttribute('data-i'), 10);
      if (isNaN(ri)) ri = i;
      var isCur = (ri === st.idx && st.idx >= 0);
      var isSung = (st.idx >= 0 && ri < st.idx);
      if (row.classList.contains('cur') !== isCur) row.classList.toggle('cur', isCur);
      if (row.classList.contains('sung') !== isSung) row.classList.toggle('sung', isSung);
      if (isCur) setP(row, pct);
      else if (isSung) setP(row, '100%');
      else setP(row, '0%');
      // 注音显隐与内容按同一 phonOn 同步（有注音节点时立即刷新；主列表重建由 setSubCfg 负责）
      if (st.idx === ri || st.phonOn !== row._bmkPhOn){
        var phEl = row.querySelector('.uni-phon');
        if (phEl && phEl.isConnected){
          if (ri === st.idx){
            var showPh = !!(st.phonOn && st.curPhon);
            setText(phEl, showPh ? st.curPhon : '');
            setDisp(phEl, showPh, false);
          }
        }
      }
      row._bmkPhOn = st.phonOn;
      if (isCur) m._curRow = row;
    }
  }

  /* ---------------- 视图 2：全屏经典 #fxStageCur / #fxStageNextBlk ---------------- */

  function stageClassicView(st){
    var stage = byId('fxStage');
    // 舞台未打开（且非壁纸端）时不在每拍读写其内部节点；openFxStage 会置 .on，下一拍自动同步
    // W63：K 歌舞台（#mvBody > #fxStage.ktv-lyr-host）复用同一标准实例：宿主在时同样逐拍写入
    var _ktvHost = !!(stage && stage.classList.contains('ktv-lyr-host'));
    if (!IS_WP && stage && !stage.classList.contains('on') && stage.getAttribute('aria-hidden') !== 'false' && !_ktvHost) return;
    var cEl = byId('fxStageCur');
    var nBlk = byId('fxStageNextBlk');
    // W59 唯一实例：经典居中 / KTV MV 双行 共用同一组歌词节点（#fxStageCur + #fxStageNextBlk）与同一份行内容
    // （注音 + 双层渐变扫色 + 译文）；版式只切 #fxStage.bm-ktv2-on 的 CSS 排版，不再隐藏当前节点、不再另建第二套可见 DOM。
    // 旧 #bmKtv2Wrap/#bk2* 兼容占位实例已删除（W59）：不再创建、不再写入，全屏只有 stageClassicView 一个写入者。
    if (stage){
      // W63：K 歌舞台歌词宿主一律走 KTV 两栏版式（纯 CSS #fxStage.bm-ktv2-on）；旧 .bm24-lyrics-box 第二套实例已删
      if (st.layoutMode === 'ktv2' || _ktvHost){ if (!stage.classList.contains('bm-ktv2-on')) stage.classList.add('bm-ktv2-on'); }
      else if (stage.classList.contains('bm-ktv2-on')) stage.classList.remove('bm-ktv2-on');
    }
    if (cEl) setDisp(cEl, true, true);

    var curShow = st.curText || st.title || '';
    var pct = (Math.round(st.progress * 1000) / 10).toFixed(1) + '%';
    var showNext = st.style.showNext !== false;
    /* W51 统一歌词服务：全屏当前句/下一句行内容由唯一行写入器 paintRow 写入（与 K 歌小窗 / #bgLyric / 旧 #ktvLayer 同一函数、同一份 core.state） */
    paintRow({ cur: cEl, base: byId('fxStageBase'), fill: byId('fxStageFill'), inner: byId('fxStageInner'), phon: byId('fxStageCurPhon'), tr: byId('fxStageCurTr'), phonImp: true },
      { text: st.curText || st.title || '', phon: st.phonOn ? st.curPhon : '', tr: st.trOn ? st.curTr : '', pct: pct });
    paintRow({ base: byId('fxStageNext'), phon: byId('fxStageNextPhon'), tr: byId('fxStageNextTr'), phonImp: true },
      { text: st.nextText, phon: (st.phonOn && showNext) ? st.nextPhon : '', tr: (st.trOn && showNext) ? st.nextTr : '' });

    if (nBlk) setDisp(nBlk, showNext, false);
    var tEl = byId('fxStageTitle');
    setText(tEl, st.title);
    setDisp(tEl, st.style.showTitle !== false && !!st.title, false);
    var legacyPh = byId('fxStagePhon');
    if (legacyPh) setDisp(legacyPh, false, true);

    // 换行动效放在最后且独立 try/catch，绝不影响文本、注音与扫色进度写入
    if (st.idx !== _lastIdxForAnim){
      _lastIdxForAnim = st.idx;
      if (stage && (stage.classList.contains('on') || IS_WP) && st.idx >= 0 && window.__bmPlayUniAnim){
        try{ window.__bmPlayUniAnim(cEl, st.style.animMode || 'fade'); }catch(e){}
      }
    }
  }

  /* ---------------- 视图 4：背景大歌词层 #bgLyric（与全屏经典同源同风格） ---------------- */
  function buildBgRichDom(bg){
    bg.classList.add('bg-lyric-rich');
    bg.innerHTML =
      '<div class="bgl-box" id="bgLyrBox">' +
        '<div class="bgl-phon" id="bgLyrCurPhon"></div>' +
        '<div class="bgl-cur" id="bgLyrCur">' +
          '<span class="bgl-b" id="bgLyrBase"></span>' +
          '<span class="bgl-f" id="bgLyrFill" aria-hidden="true"></span>' +
        '</div>' +
        '<div class="bgl-tr" id="bgLyrCurTr"></div>' +
        '<div class="bgl-next" id="bgLyrNext"></div>' +
      '</div>';
    bg._bmRichBuilt = true;
  }
  function bgLyricView(st){
    var bg = byId('bgLyric');
    if (!bg) return;
    var probe = byId('bgLyrCur');
    if (!bg._bmRichBuilt || !probe){
      buildBgRichDom(bg);
      probe = byId('bgLyrCur');
    }
    var curShow = st.curText || st.title || '';
    setText(byId('bgLyrBase'), curShow);
    setText(byId('bgLyrFill'), curShow);

    var ph = st.phonOn ? st.curPhon : '';
    setText(byId('bgLyrCurPhon'), ph);
    setDisp(byId('bgLyrCurPhon'), !!ph, false);

    var tr = st.trOn ? st.curTr : '';
    setText(byId('bgLyrCurTr'), tr);
    setDisp(byId('bgLyrCurTr'), !!tr, false);

    var nxtEl = byId('bgLyrNext');
    setText(nxtEl, st.nextText || '');
    setDisp(nxtEl, !!(st.nextText && st.style.showNext !== false), false);

    var pct = (Math.round(st.progress * 1000) / 10).toFixed(1) + '%';
    setP(probe, pct);
    setP(byId('bgLyrFill'), pct);
    st._bgRenderedText = curShow;
  }

  /* ---------------- 视图 5：歌词调节预览面板 ---------------- */
  function previewView(st){
    var pv = byId('fltPreview');
    if (!pv) return;
    setVarOnce(pv, '--uni-accent', st.style.accent);
    setVarOnce(pv, '--uni-base', st.style.base);
    setVarOnce(pv, '--uni-phon-color', st.style.phonColor);
    setVarOnce(pv, '--uni-tr-color', st.style.trColor);
    setP(pv, (Math.round(st.progress * 1000) / 10).toFixed(1) + '%');
  }

  core.registerRenderer = function(name, fn){
    core.renderers[name] = fn;
  };
  core.unregisterRenderer = function(name){
    delete core.renderers[name];
  };
  core.registerRenderer('mainListView', mainListView);
  core.registerRenderer('stageClassicView', stageClassicView);

  core.registerRenderer('bgLyricView', bgLyricView);
  core.registerRenderer('previewView', previewView);

  function syncPhonCheckboxes(val){
    var ids = ['fltPhonOn', 'lcpPhonOn'];
    for (var i = 0; i < ids.length; i++){
      var el = $(ids[i]);
      if (el && el.checked !== val) el.checked = val;
    }
    try{
      document.querySelectorAll('[data-sub-cfg="phon"]').forEach(function(el){
        if (el.type === 'checkbox' && el.checked !== val) el.checked = val;
        el.classList.toggle('on', val);
      });
      document.querySelectorAll('[data-sub-phon-btn], #btnLyricPhon').forEach(function(b){
        b.classList.toggle('on', val);
        b.setAttribute('aria-pressed', val ? 'true' : 'false');
      });
    }catch(e){}
  }

  var _lastRafAt = 0, _lastFullTickAt = 0, _lastBgStateAt = 0, _rafLoopStarted = false;
  function runTick(force){
    if (_inTick) return;
    var nowMs = performance.now();
    // 非强制 tick 同帧/极近合并：小于 8ms 内重复的非强制请求直接跳过（强制事件与首拍不受影响）
    if (!force && _lastTickAt && (nowMs - _lastTickAt) < 8) return;
    _inTick = true;
    _lastTickAt = nowMs;
    try{
      var st = computeState();
      applyStyleVars(st.style);
      var fns = core.rendererOrder;
      for (var i = 0; i < fns.length; i++){
        var name = fns[i];
        var fn = core.renderers[name];
        if (typeof fn !== 'function') continue;
        try{ fn(st); }catch(e){}
      }
      // 额外动态注册的渲染器也一并安全执行
      for (var k in core.renderers){
        if (Object.prototype.hasOwnProperty.call(core.renderers, k) && fns.indexOf(k) < 0){
          try{ core.renderers[k](st); }catch(e){}
        }
      }
      core.state._tickCount = (core.state._tickCount || 0) + 1;
      core.state._lastTickWall = Date.now();
    }catch(e){
      core.state._lastTickErr = String(e && e.message || e);
    }finally{
      _inTick = false;
    }
  }

  core.tick = function(force){
    if (_inTick) return;
    return runTick(force);
  };

  core.kick = function(force){
    if (_inTick) return;
    // 强制事件（切配置/音频事件/seek 等）保持原语义立即同步执行；
    // 非强制 kick 在前台 rAF 正常驱动时不插队触发整轮 13+ 渲染器（每帧已有轻量进度刷新、每 50ms 整拍同步视图）；
    // 当 rAF 停摆/被遮挡节流（120ms 未跑）时回退立即 tick，保持外部 core.kick/core.tick 接口语义兼容。
    if (force || IS_WP || document.hidden || performance.now() - _lastRafAt > 120){
      try{ runTick(!!force); }catch(e){}
    }
  };

  core.onPhonChanged = function(val){
    var st = core.state;
    st.phonOn = !!val;
    syncPhonCheckboxes(st.phonOn);
    // 立即失效舞台缓存并同一帧重算索引与所有视图（绝不改 idx 规则、绝不停时钟）
    try{ if (bridge() && bridge().fx) _lastStyleSig = ''; }catch(e){}
    for (var i = 0; i < _phonListeners.length; i++){ try{ _phonListeners[i](st.phonOn); }catch(e){} }
    core.kick(true);
  };
  core.onPhonChange = core.onPhonChanged;

  core.setPhonOn = function(v){
    var nv = !!v, b = bridge();
    try{
      if (b && b.setPhonCore) nv = !!b.setPhonCore(nv);
      else{
        // 壁纸独立窗无本地 setSubCfg 用户态时保底更新 LS 键与本地状态
        localStorage.setItem('bm_phonetic_on', nv ? 'true' : 'false');
      }
    }catch(e){}
    try{ localStorage.setItem('bm_phonetic_on', nv ? 'true' : 'false'); }catch(e){}
    // 注意 LS 键真实名称是 'phonetic_on'（LS.set 拼前缀 bm_ 后即为 bm_phonetic_on），上面写入与实际键一致
    core.state.phonOn = nv;
    syncPhonCheckboxes(nv);
    core.kick(true);
    return core.state.phonOn;
  };
  core.togglePhon = function(){ return core.setPhonOn(!core.state.phonOn); };

  core.setTrOn = function(v){
    var ts = window.__bmTrState;
    if (ts){
      ts.on = !!v;
      try{ localStorage.setItem('bm_tr_on', v ? '1' : '0'); }catch(e){}
      try{ if (bridge()){ /* 主列表译文行由 __bmTrRowHtml 在 renderLyric 时生成，触发一次原重绘 */ } }catch(e){}
      try{
        var b = bridge();
        if (b && b.renderLyric) b.renderLyric();
      }catch(e){}
    }
    core.kick(true);
    return !!(ts && ts.on);
  };

  core.setLayoutMode = function(m){
    m = (m === 'ktv2') ? 'ktv2' : 'classic';
    var b = bridge();
    if (b && b.setLayoutCore){
      try{ b.setLayoutCore(m); }catch(e){}
    } else {
      try{
        if (m === 'ktv2') localStorage.setItem('bm_ktv2_explicit', '1');
        else localStorage.setItem('bm_ktv2_explicit', '0');
        if (b && b.fx){ b.fx.layoutMode = m; if (b.LS) b.LS.set('fx_lyr_cfg', b.fx); }
      }catch(e){}
    }
    core.kick(true);
    return core.state.layoutMode;
  };

  core.onWpFrame = function(d){
    if (!d) return;
    var t = Number(d.t);
    if (isFinite(t)){
      _wpClock.t = t;
      _wpClock.at = performance.now();
      _wpClock.playing = !!d.playing;
      _wpClock.valid = true;
    }
    if (Array.isArray(d.lines) && d.lines.length){
      _wpClock.lines = d.lines;
      // 同步本地 lyricData._lines，保证其它读 _lines 的逻辑也拿到最新行
      try{
        var ld = window.__bmMain && window.__bmMain.lyricData;
        if (ld && ld._lines !== d.lines){ try{ ld._lines = d.lines; }catch(e){} }
      }catch(e){}
    }
    if (d.title) _wpClock.title = String(d.title || '');
    if (d.subCfg && typeof d.subCfg.phon === 'boolean') core.state.phonOn = !!d.subCfg.phon;
    core.kick(true);
  };

  core.setVirtualTime = function(t){ _testVirtualTime = (t == null ? null : Number(t)); core.kick(true); };
  core.clearVirtualTime = function(){ _testVirtualTime = null; core.kick(true); };

  core.on = function(evt, cb){
    if (evt === 'phon' && typeof cb === 'function'){ _phonListeners.push(cb); return function(){ var i = _phonListeners.indexOf(cb); if (i >= 0) _phonListeners.splice(i, 1); }; }
    return function(){};
  };

  // 帧内轻量卡拉OK进度推进（纯时间计算 + setP 脏检查写 --p，只在整拍间隔的 rAF 帧执行，不重跑视图/渲染器列表）
  function progressOnlyTick(){
    var st = core.state;
    if (!st || !st.curLine || st.idx < 0 || !st.lines || st.lines[st.idx] !== st.curLine) return;
    var b = bridge();
    var off = (b && typeof b.offsetSec === 'number') ? b.offsetSec : (window.__bmMain ? (Number(window.__bmMain.ktvOffset) || 0) : 0);
    var tLyric = computeTime() + (off || 0);
    var p = computeProgress(st.curLine, tLyric, st.lines, st.idx);
    var pct = (Math.round(p * 1000) / 10).toFixed(1) + '%';
    var stage = byId('fxStage');
    var stageOpen = stage && (IS_WP || stage.classList.contains('on') || stage.getAttribute('aria-hidden') === 'false');
    if (stageOpen){
      // W59 唯一实例扫色写入：经典居中与 KTV MV 双行共用同一组当前句节点（#fxStageCur / #fxStageFill 上的 --p），
      // 两版式扫色进度完全同源同时钟；旧 bk2 占位实例已删除（W59），不再写入。
      setP(byId('fxStageCur'), pct);
      setP(byId('fxStageFill'), pct);
    }
    var bg = byId('bgLyric');
    if (bg && bg._bmRichBuilt){
      setP(byId('bgLyrCur'), pct);
      setP(byId('bgLyrFill'), pct);
    }
    // W63：旧 .bm24-lyr-cur 第二套实例已删除，K 歌舞台歌词由标准实例 stageClassicView 写入；这里只保留旧 #ktvLayer 兼容层进度。
    var mw = byId('mvWin');
    if (mw && !mw.classList.contains('hidden') && !mw.classList.contains('ktv-detached-hide')){
      var lkt = byId('ktvLayer');
      if (lkt && lkt.isConnected && !lkt.classList.contains('hidden') && !lkt.classList.contains('off') && !lkt.classList.contains('mv') && !mw.classList.contains('bm24-on')) setP(lkt, pct);
    }
  }

  // 统一主循环：前台唯一视觉节拍由 rAF 驱动（50ms 整拍按 vsync 整数倍对齐，节拍间 rAF 只做廉价进度推进）；
  // 50ms setInterval 与 Web Worker 心跳只作后台/遮挡兜底，前台不再与 rAF 双时钟交错重复绘制。
  function startLoops(){
    if (_tickTimer) clearInterval(_tickTimer);
    _tickTimer = setInterval(function(){
      if (document.hidden && !IS_WP) return;
      if (!document.hidden && performance.now() - _lastRafAt < 90) return;
      try{ runTick(false); }catch(e){}
    }, 50);
    try{
      var blob = new Blob(['setInterval(function(){ try{ postMessage(1); }catch(e){} }, 50);'], { type: 'application/javascript' });
      _worker = new Worker(URL.createObjectURL(blob));
      _worker.onmessage = function(){
        var now = performance.now();
        if (document.hidden && !IS_WP){
          // 后台隐藏页只低频刷新纯 JS 状态（0 次 DOM 写入），回前台由 visibilitychange 立即强制重绘
          if (now - _lastBgStateAt > 250){
            _lastBgStateAt = now;
            try{ computeState(); }catch(e){}
          }
          return;
        }
        if (now - _lastTickAt > 85){
          try{ runTick(false); }catch(e){}
        }
      };
    }catch(e){ _worker = null; }

    if (!_rafLoopStarted && typeof window.requestAnimationFrame === 'function'){
      _rafLoopStarted = true;
      var onRaf = function(ts){
        try{
          var pnow = performance.now();
          _lastRafAt = pnow;
          if (!document.hidden || IS_WP){
            var now = (typeof ts === 'number' && isFinite(ts)) ? ts : pnow;
            // 48ms 阈值在 60Hz（16.67ms×3=50ms）与 120Hz（8.33ms×6=50ms）网格上都严格落在整 50ms 节拍，不漂移
            if (!_lastFullTickAt || (now - _lastFullTickAt) >= 48){
              _lastFullTickAt = now;
              runTick(false);
            } else {
              progressOnlyTick();
            }
          }
        }catch(e){}
        try{ window.requestAnimationFrame(onRaf); }catch(e){}
      };
      try{ window.requestAnimationFrame(onRaf); }catch(e){}
    }

    var audio = document.getElementById('audio');
    if (audio){
      ['seeking', 'seeked', 'play', 'playing', 'pause', 'ratechange', 'loadedmetadata'].forEach(function(ev){
        audio.addEventListener(ev, function(){ core.kick(true); });
      });
    }
    ['fullscreenchange', 'resize', 'focus'].forEach(function(ev){
      window.addEventListener(ev, function(){ core.kick(true); });
    });
    document.addEventListener('visibilitychange', function(){ core.kick(true); });
  }

  // 覆盖同步按钮态：让 KTV2 面板按钮与当前 layoutMode 保持一致
  setInterval(function(){
    try{
      var k2 = core.state.layoutMode === 'ktv2';
      var b1 = $('fltModeClassic'), b2 = $('fltModeKtv2');
      if (b1) b1.classList.toggle('on', !k2);
      if (b2) b2.classList.toggle('on', k2);
    }catch(e){}
  }, 400);

  startLoops();
  core.tick(true);
})();
