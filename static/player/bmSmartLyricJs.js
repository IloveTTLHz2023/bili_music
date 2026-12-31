
(function(){
  if (window.__bmSmartLyricInit) return;
  window.__bmSmartLyricInit = true;

  var BUDGET_DESC = {
    eco: '省资源模式：后台只慢速处理当前必需的歌词，减少识曲和预生成，尽量不占显卡。',
    balanced: '自动均衡（推荐）：程序根据显卡负载自动在闲时预生成队列字幕，高负载时自动让路。',
    fast: '极速优先：手动点生成时优先调度最高性能预算快速完成当前曲（其它后台任务短暂让路）。'
  };

  function curKeyOf(){
    try{ return (window.__bmMain && window.__bmMain.curKey) || ''; }catch(e){ return ''; }
  }
  function toastSafe(msg, ms){
    try{ if (window.__bmMain && window.__bmMain.toast){ window.__bmMain.toast(msg, ms || 2400); return; } }catch(e){}
    try{ if (typeof window.toast === 'function'){ window.toast(msg, ms || 2400); } }catch(e){}
  }
  function softFadeList(){
    try{
      var el = document.getElementById('lyricList');
      if (!el) return;
      el.classList.remove('bm-soft-swap');
      void el.offsetWidth;
      el.classList.add('bm-soft-swap');
      setTimeout(function(){ try{ el.classList.remove('bm-soft-swap'); }catch(e){} }, 650);
    }catch(e){}
  }

  function fetchJson(url, method, body, timeoutMs){
    return new Promise(function(resolve){
      var ctrl = null, timer = null;
      try{ if (typeof AbortController !== 'undefined') ctrl = new AbortController(); }catch(e){}
      try{ timer = setTimeout(function(){ try{ if (ctrl) ctrl.abort(); }catch(e){} }, timeoutMs || 10000); }catch(e){}
      var opts = { method: method || 'GET', cache: 'no-store' };
      if (ctrl) opts.signal = ctrl.signal;
      if (body !== undefined){
        opts.headers = { 'Content-Type': 'application/json' };
        opts.body = JSON.stringify(body);
      }
      Promise.resolve()
        .then(function(){ return window.fetch(url, opts); })
        .then(function(r){
          var st = r.status;
          return r.text().then(function(txt){
            var j = null;
            try{ j = txt ? JSON.parse(txt) : {}; }catch(e){ j = { raw: txt.slice(0, 160) }; }
            return { status: st, ok: r.ok, data: j || {} };
          }, function(){ return { status: st, ok: r.ok, data: {} }; });
        })
        .then(function(res){ if (timer) clearTimeout(timer); resolve(res); })
        .catch(function(err){
          if (timer) clearTimeout(timer);
          resolve({ status: 0, ok: false, data: { error: (err && err.name === 'AbortError') ? '请求超时，请稍后重试' : ((err && err.message) || '网络请求失败') } });
        });
    });
  }

  /* ================= 性能预算与缓存配置 ================= */
  function setBudgetUI(b){
    if (!BUDGET_DESC[b]) b = 'balanced';
    var btns = document.querySelectorAll('#bmSmartLyrPop [data-bm-budget]');
    for (var i = 0; i < btns.length; i++){
      btns[i].classList.toggle('active', btns[i].getAttribute('data-bm-budget') === b);
    }
    var d = document.getElementById('bmSgBudDesc');
    if (d) d.textContent = BUDGET_DESC[b];
  }

  function applyAutoCfgResp(j){
    if (!j || typeof j !== 'object') return;
    var cfg = (j.cfg && typeof j.cfg === 'object') ? j.cfg : j;
    if (cfg.budget && BUDGET_DESC[cfg.budget]) setBudgetUI(cfg.budget);
    var cb = document.getElementById('bmSgAutoPregen');
    if (cb && typeof cfg.auto_pregen === 'boolean') cb.checked = cfg.auto_pregen;
    var mc = (cfg.max_cache_mb != null) ? Number(cfg.max_cache_mb) : NaN;
    if (isFinite(mc) && mc > 0){
      mc = Math.max(100, Math.min(2000, Math.round(mc)));
      var rng = document.getElementById('bmSgMaxCache');
      if (rng) rng.value = String(mc);
      var lb = document.getElementById('bmSgMaxCacheVal');
      if (lb) lb.textContent = mc + ' MB';
    }
    var st = j.stats || cfg.stats || j.cache || null;
    if (st && typeof st === 'object'){
      var cnt = 0, mb = null;
      ['count', 'cache_count', 'cached_count', 'files', 'n', 'total'].forEach(function(k){
        if (cnt === 0 && st[k] != null && isFinite(Number(st[k]))) cnt = Number(st[k]);
      });
      ['mb', 'cache_mb', 'total_mb', 'size_mb', 'used_mb'].forEach(function(k){
        if (mb === null && st[k] != null && isFinite(Number(st[k]))) mb = Number(st[k]);
      });
      if (mb === null && st.bytes != null && isFinite(Number(st.bytes))) mb = Number(st.bytes) / (1024 * 1024);
      if (mb === null) mb = 0;
      var mbTxt = (Math.round(mb * 10) / 10).toString();
      var cs = document.getElementById('bmSgCacheStats');
      if (cs) cs.textContent = '已有本地字幕缓存 ' + cnt + ' 个（共 ' + mbTxt + ' MB）';
    }
  }

  function loadAutoCfg(){
    fetchJson('/api/lyric/auto_cfg', 'GET', undefined, 8000).then(function(res){
      if (res.status === 404){
        var cs = document.getElementById('bmSgCacheStats');
        if (cs) cs.textContent = '本地字幕缓存自动管理已就绪（配置接口未响应，重启后端后可同步统计）';
        return;
      }
      if (res.data) applyAutoCfgResp(res.data);
    }).catch(function(){});
  }

  function postAutoCfg(patch){
    return fetchJson('/api/lyric/auto_cfg', 'POST', patch, 8000).then(function(res){
      if (res.status === 404){
        toastSafe('配置保存接口暂未就绪（后端未重启），当前页面内已即时生效', 2600);
        return res;
      }
      if (res.data && !res.data.error) applyAutoCfgResp(res.data);
      return res;
    });
  }

  /* ================= 智能生成字幕：进度与 1 秒轮询 ================= */
  var sgOpen = false, sgPop = null;
  var sgJobKey = '', sgPollTimer = null, sgPollSeq = 0, sgDoneTimer = null;
  var sgRunActive = false, sgAppliedSig = '', sgStartTs = 0;
  var sgMaxCacheDeb = null;

  function ensureSmartPop(){
    if (sgPop && document.getElementById('bmSmartLyrPop')) return sgPop;
    var box = document.createElement('div');
    box.id = 'bmSmartLyrPop';
    box.setAttribute('role', 'dialog');
    box.setAttribute('aria-label', '智能生成字幕');
    box.setAttribute('aria-hidden', 'true');
    box.innerHTML =
      '<div class="bms-head"><span class="bms-title">✨ 智能生成字幕</span><button type="button" class="bms-x" id="bmSgClose" title="关闭（Esc）">×</button></div>'
      + '<div class="bms-sub">程序自动判断视频类型、找词与对轴方法，不用手动折腾工具</div>'
      + '<button type="button" class="bms-main-btn" id="bmSgRunBtn">⚡ 一键生成当前歌曲字幕</button>'
      + '<div class="bms-prog" id="bmSgProgArea">'
      +   '<div class="bms-prog-top"><span class="bms-stage" id="bmSgStageTxt">准备就绪，点击下方按钮一键生成</span><b class="bms-pct" id="bmSgPctTxt">0%</b></div>'
      +   '<div class="bms-bar-track"><div class="bms-bar-fill" id="bmSgProgBar"></div></div>'
      +   '<div class="bms-meta"><span class="bms-vtype" id="bmSgTypeTag" style="display:none"></span><span class="bms-note" id="bmSgMethodNote"></span></div>'
      + '</div>'
      + '<div class="bms-err" id="bmSgErrBox" style="display:none"><div class="bms-err-txt" id="bmSgErrTxt"></div><button type="button" class="bms-retry" id="bmSgRetryBtn">重试</button></div>'
      + '<div class="bms-sec">'
      +   '<div class="bms-sec-lb">性能预算 <span class="bms-sec-hint">（默认自动均衡，也可手动指定）</span></div>'
      +   '<div class="bms-seg" role="group" aria-label="性能预算">'
      +     '<button type="button" class="bms-seg-btn" data-bm-budget="eco">省资源</button>'
      +     '<button type="button" class="bms-seg-btn active" data-bm-budget="balanced">自动均衡</button>'
      +     '<button type="button" class="bms-seg-btn" data-bm-budget="fast">极速优先</button>'
      +   '</div>'
      +   '<div class="bms-bud-desc" id="bmSgBudDesc"></div>'
      +   '<div class="bms-cache-stat" id="bmSgCacheStats">已有本地字幕缓存 -- 个（共 -- MB）</div>'
      + '</div>'
      + '<div class="bms-sec bms-cfg-rows">'
      +   '<label class="bms-check-row"><span>闲时自动预生成播放队列字幕</span><input type="checkbox" id="bmSgAutoPregen" checked></label>'
      +   '<div class="bms-slider-row">'
      +     '<div class="bms-slider-top"><span>本地歌词缓存上限</span><b id="bmSgMaxCacheVal">500 MB</b></div>'
      +     '<input type="range" id="bmSgMaxCache" min="100" max="2000" step="50" value="500">'
      +   '</div>'
      + '</div>'
      + '<details class="bms-adv" id="bmSgAdv">'
      +   '<summary>高级手动微调（一般不用动）</summary>'
      +   '<div class="bms-adv-body">'
      +     '<div class="bms-off-line"><span id="bmSgOffTxt">当前偏移 0.00s</span><input type="number" id="bmSgOffNum" step="0.05" min="-1800" max="1800" value="0" title="整体偏移秒数（正数提前、负数延后）"></div>'
      +     '<input type="range" id="bmSgOffRange" min="-10" max="10" step="0.05" value="0">'
      +     '<div class="bms-off-btns">'
      +       '<button type="button" data-sg-off="-0.5">-0.5s</button>'
      +       '<button type="button" data-sg-off="-0.1">-0.1s</button>'
      +       '<button type="button" data-sg-off="0" id="bmSgOffZero">归零</button>'
      +       '<button type="button" data-sg-off="0.1">+0.1s</button>'
      +       '<button type="button" data-sg-off="0.5">+0.5s</button>'
      +     '</div>'
      +     '<div class="bms-adv-tip">正数让歌词提前、负数让歌词延后；修改立即生效并自动保存。一般直接点「一键生成」即可，无需手动调这里。</div>'
      +   '</div>'
      + '</details>';
    document.body.appendChild(box);
    sgPop = box;
    // 阻止全局数值增强器往面板内注入额外数字框与箭头，保持面板紧凑清爽
    ['bmSgMaxCache', 'bmSgOffRange'].forEach(function(rid){
      var r = document.getElementById(rid); if (r) r.dataset.bmNumDone = '1';
    });
    hideSmartError();

    setBudgetUI('balanced');

    document.getElementById('bmSgClose').addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); closeSmartPop(); });
    document.getElementById('bmSgRunBtn').addEventListener('click', function(e){ e.preventDefault(); startSmartGen(); });
    document.getElementById('bmSgRetryBtn').addEventListener('click', function(e){ e.preventDefault(); startSmartGen(); });

    var budBtns = box.querySelectorAll('[data-bm-budget]');
    for (var i = 0; i < budBtns.length; i++){
      budBtns[i].addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        var b = this.getAttribute('data-bm-budget');
        setBudgetUI(b);
        postAutoCfg({ budget: b });
      });
    }

    var ap = document.getElementById('bmSgAutoPregen');
    ap.addEventListener('change', function(){ postAutoCfg({ auto_pregen: !!ap.checked }); });

    var mc = document.getElementById('bmSgMaxCache');
    function sendMaxCache(){
      var v = Math.max(100, Math.min(2000, Number(mc.value) || 500));
      postAutoCfg({ max_cache_mb: v });
    }
    mc.addEventListener('input', function(){
      var v = Math.max(100, Math.min(2000, Number(mc.value) || 500));
      document.getElementById('bmSgMaxCacheVal').textContent = v + ' MB';
      if (sgMaxCacheDeb) clearTimeout(sgMaxCacheDeb);
      sgMaxCacheDeb = setTimeout(sendMaxCache, 300);
    });
    mc.addEventListener('change', function(){
      if (sgMaxCacheDeb){ clearTimeout(sgMaxCacheDeb); sgMaxCacheDeb = null; }
      sendMaxCache();
    });

    box._syncOffUI = syncOffUI;
    function getCurOffVal(){
      try{ return Number(window.BmGetKtvOffset ? window.BmGetKtvOffset() : (window.__bmMain ? window.__bmMain.ktvOffset : 0)) || 0; }catch(e){ return 0; }
    }
    function syncOffUI(){
      var v = Math.round(getCurOffVal() * 100) / 100;
      var t = document.getElementById('bmSgOffTxt'); if (t) t.textContent = '当前偏移 ' + (v > 0 ? '+' : '') + v.toFixed(2) + 's';
      var r = document.getElementById('bmSgOffRange'); if (r && document.activeElement !== r) r.value = String(Math.max(-10, Math.min(10, v)));
      var n = document.getElementById('bmSgOffNum'); if (n && document.activeElement !== n) n.value = String(v);
    }
    function applyOff(v, withToast){
      v = Number(v);
      if (!isFinite(v)) v = 0;
      v = Math.round(Math.max(-1800, Math.min(1800, v)) * 100) / 100;
      try{ if (window.BmSetKtvOffset) window.BmSetKtvOffset(v); }catch(e){}
      syncOffUI();
      if (withToast) toastSafe('歌词整体偏移已设为 ' + (v > 0 ? '+' : '') + v.toFixed(2) + 's', 1800);
    }
    box.querySelectorAll('[data-sg-off]').forEach(function(btn){
      btn.addEventListener('click', function(e){
        e.preventDefault(); e.stopPropagation();
        var d = Number(btn.getAttribute('data-sg-off')) || 0;
        applyOff(d === 0 ? 0 : (getCurOffVal() + d), false);
      });
    });
    document.getElementById('bmSgOffRange').addEventListener('input', function(){ applyOff(this.value, false); });
    document.getElementById('bmSgOffNum').addEventListener('change', function(){ applyOff(this.value, true); });
    document.getElementById('bmSgAdv').addEventListener('toggle', function(){ if (sgOpen) setTimeout(positionSmartPop, 30); });

    box.addEventListener('pointerdown', function(e){ e.stopPropagation(); });
    box.addEventListener('click', function(e){ e.stopPropagation(); });
    return box;
  }

  function setProgressUI(pct, stage, typeLabel, methodNote){
    if (!sgPop) return;
    var p = Number(pct);
    if (!isFinite(p)) p = 0;
    p = Math.max(0, Math.min(100, Math.round(p)));
    var bar = document.getElementById('bmSgProgBar');
    var pctT = document.getElementById('bmSgPctTxt');
    var stT = document.getElementById('bmSgStageTxt');
    var tg = document.getElementById('bmSgTypeTag');
    var mn = document.getElementById('bmSgMethodNote');
    if (bar){ bar.style.setProperty('width', p + '%', 'important'); bar.classList.remove('bm-done'); }
    if (pctT) pctT.textContent = p + '%';
    if (stT && stage != null && stage !== ''){ stT.textContent = String(stage); stT.classList.remove('bm-done'); }
    if (tg){
      if (typeLabel){ tg.textContent = String(typeLabel); tg.style.display = ''; }
      else { tg.style.display = 'none'; tg.textContent = ''; }
    }
    if (mn && methodNote != null) mn.textContent = String(methodNote);
  }

  function setMainBtnBusy(busy){
    var b = document.getElementById('bmSgRunBtn');
    if (!b) return;
    b.disabled = !!busy;
    b.textContent = busy ? '正在智能生成中，请稍候…' : '⚡ 一键生成当前歌曲字幕';
  }

  function showSmartError(msg, showRetry){
    if (!sgPop) ensureSmartPop();
    var eb = document.getElementById('bmSgErrBox');
    var et = document.getElementById('bmSgErrTxt');
    var rb = document.getElementById('bmSgRetryBtn');
    if (eb) eb.style.setProperty('display', 'flex', 'important');
    if (et) et.textContent = String(msg || '生成失败，请重试');
    if (rb) rb.style.display = showRetry === false ? 'none' : '';
  }
  function hideSmartError(){
    var eb = document.getElementById('bmSgErrBox');
    if (eb) eb.style.setProperty('display', 'none', 'important');
  }

  function stopSmartUiPoll(){
    sgPollSeq++;
    if (sgPollTimer){ clearTimeout(sgPollTimer); sgPollTimer = null; }
  }

  var sgCancelGraceTs = 0, sgGraceCount = 0, sgIdleHits = 0, sgLastPct = 0;

  function normalizeLyricRes(raw){
    var r = raw;
    if (r && !Array.isArray(r.lines) && r.lyric && Array.isArray(r.lyric.lines)) r = r.lyric;
    if (r && !Array.isArray(r.lines) && r.result && Array.isArray(r.result.lines)) r = r.result;
    if (r && !Array.isArray(r.lines) && r.data && Array.isArray(r.data.lines)) r = r.data;
    return (r && Array.isArray(r.lines)) ? r : null;
  }

  function isInternalCancelOrYield(j){
    if (!j || typeof j !== 'object') return false;
    if (j.cancelled === true || j.preempted === true) return true;
    var err = String(j.error || '');
    if (!err) return false;
    return /same_key_superseded|unified_smart_gen_force|smart_gen_new_priority|same_key_force_regen|unified_smart_gen_force|task_cancelled|song_id_force_restart|^cancelled$|^canceled$|^preempted$|已取消|已让位|让位跳过/.test(err);
  }

  function emitLyricPreview(k, lines, status, sourceName){
    if (!k || curKeyOf() !== k) return;
    try{
      if (typeof window.__bmSetLyricPreview === 'function'){
        window.__bmSetLyricPreview({ key: k, lines: lines || [], source: sourceName || 'smart_gen', status: status || 'running' });
        return;
      }
    }catch(e0){}
    try{
      var arr = [];
      var rawL = Array.isArray(lines) ? lines : [];
      for (var i = 0; i < rawL.length && arr.length < 500; i++){
        var x = rawL[i];
        if (Array.isArray(x) && x.length >= 2) arr.push([Number(x[0]) || 0, String(x[1] || '')]);
        else if (x && typeof x === 'object') arr.push([Number(x.t) || 0, String(x.text || '')]);
      }
      window.__bmLyricPreview = { key: k, lines: arr, source: String(sourceName || 'smart_gen'), status: status === 'done' ? 'done' : 'running', ts: Date.now() };
      window.dispatchEvent(new CustomEvent('bm-lyric-preview', { detail: window.__bmLyricPreview }));
    }catch(e){}
  }

  function finishUiIdleNoError(stageTxt){
    stopSmartUiPoll();
    sgRunActive = false;
    sgCancelGraceTs = 0;
    sgIdleHits = 0;
    sgLastPct = 0;
    setMainBtnBusy(false);
    hideSmartError();
    if (stageTxt) setProgressUI(0, stageTxt, null, '');
  }

  function showDoneGreen(){
    var bar = document.getElementById('bmSgProgBar'), st = document.getElementById('bmSgStageTxt'), pt = document.getElementById('bmSgPctTxt');
    if (bar){ bar.style.setProperty('width', '100%', 'important'); bar.classList.add('bm-done'); }
    if (st){ st.textContent = '✓ 已完成'; st.classList.add('bm-done'); }
    if (pt) pt.textContent = '100%';
  }

  function handleSmartDone(k, result){
    stopSmartUiPoll();
    sgRunActive = false;
    sgCancelGraceTs = 0;
    sgIdleHits = 0;
    sgLastPct = 0;
    setMainBtnBusy(false);
    if (curKeyOf() !== k){
      return;
    }
    if (result && typeof result === 'object' && (result.cancelled || isInternalCancelOrYield(result))){
      finishUiIdleNoError('旧任务已让位（可重新点击生成）');
      return;
    }
    hideSmartError();
    var res = normalizeLyricRes(result);
    if (result && typeof result === 'object' && (result.instrumental || result.pure_music) && (!res || !res.lines || !res.lines.length)){
      setProgressUI(100, '纯音乐/无人声曲目（已保护不硬配唱词）', '', '');
      showDoneGreen();
      return;
    }
    var n = (res && res.lines) ? res.lines.length : 0;
    var sig = k + '|' + n + '|' + (n ? JSON.stringify(res.lines[0]) + JSON.stringify(res.lines[n - 1]) : 'empty');
    if (sig === sgAppliedSig && curKeyOf() === k){
      setProgressUI(100, '✓ 已完成', null, '');
      showDoneGreen();
      return;
    }

    function markAppliedOk(resObj, lineCnt, sigStr){
      if (curKeyOf() !== k) return;
      sgAppliedSig = sigStr;
      try{ softFadeList(); }catch(e0){}
      try{ if (window.__bmSmartPendingStop) window.__bmSmartPendingStop(); }catch(e1){}
      setProgressUI(100, '字幕已应用，正在收尾…', null, '');
      emitLyricPreview(k, (resObj && resObj.lines) || [], 'done', (resObj && (resObj.source || resObj.source_name)) || 'smart_gen');
      hideSmartError();
      toastSafe('字幕已智能生成并应用（共 ' + lineCnt + ' 句）', 2600);
      if (sgDoneTimer) clearTimeout(sgDoneTimer);
      sgDoneTimer = setTimeout(function(){
        if (curKeyOf() === k) showDoneGreen();
      }, 1200);
    }

    var okApply = false;
    if (n > 0){
      try{
        if (typeof window.__bmApplyLyricRes === 'function') okApply = !!window.__bmApplyLyricRes(res, k);
        else if (window.__bmMain && window.__bmMain.applyLyric){ window.__bmMain.applyLyric(res, k); okApply = true; }
      }catch(e){ okApply = false; }
      if (!okApply && curKeyOf() === k){
        try{
          if (window.__bmMain && window.__bmMain.applyLyric){ window.__bmMain.applyLyric(res, k); okApply = true; }
        }catch(e2){}
      }
    }
    if (okApply){
      markAppliedOk(res, n, sig);
      return;
    }

    // 回退：后端已写好缓存，通过现有 reloadLyric/loadLyric 重新加载；仍无歌词才报「应用失败」
    var M = window.__bmMain || null;
    try{ if (M && M.delLyricCache) M.delLyricCache(k); }catch(e3){}
    var pLoad = null;
    try{
      if (M && M.reloadLyric) pLoad = M.reloadLyric(k, { src: 'auto' });
      else if (typeof window.loadLyric === 'function') pLoad = window.loadLyric(k, { src: 'auto' });
    }catch(e4){}
    Promise.resolve(pLoad).then(function(){
      return new Promise(function(resolve){ setTimeout(resolve, 200); });
    }).then(function(){
      if (curKeyOf() !== k || !sgOpen) return;
      var ldNow = (M && M.lyricData) || null;
      var linesNow = (ldNow && Array.isArray(ldNow.lines) && ldNow.lines.length) ? ldNow.lines : null;
      var domCnt = document.querySelectorAll('#lyricList .lyric-line').length;
      if (linesNow || domCnt > 0){
        var cnt = linesNow ? linesNow.length : domCnt;
        markAppliedOk(linesNow ? ldNow : { lines: [] }, cnt, k + '|fb|' + cnt);
      } else {
        showSmartError(n ? '字幕结果应用失败，请重试一次' : '后端已完成但未返回有效歌词行，请重试或检查音频。', true);
      }
    }).catch(function(){
      if (curKeyOf() === k && sgOpen) showSmartError('字幕结果应用失败，请重试一次', true);
    });
  }

  function applySmartStatusPayload(k, j){
    if (String(k || '') !== String(curKeyOf() || '')){
      finishUiIdleNoError(null);
      return true;
    }
    if (!j || typeof j !== 'object') return false;
    if (j.key && String(j.key) !== String(curKeyOf())){
      finishUiIdleNoError(null);
      return true;
    }
    // 取消/内部让位优先处理：绝不进 j.error 红框，也不当中断新任务的错误
    if (isInternalCancelOrYield(j)){
      var pvC = j.preview_lines || (j.result && j.result.lines) || j.lines || [];
      if (pvC && pvC.length) emitLyricPreview(k, pvC, 'running', 'smart_gen');
      if (j.running){
        setProgressUI(j.pct != null ? j.pct : 10, j.stage || '正在生成中…', j.video_type_label || '', j.method_note || '');
        hideSmartError();
        return false;
      }
      if (sgRunActive){
        if (!sgCancelGraceTs){ sgCancelGraceTs = Date.now(); sgGraceCount = 0; }
        sgGraceCount++;
        hideSmartError();
        setProgressUI(j.pct != null ? j.pct : 10, '旧任务已让位，正在接管新任务…', '', '');
        if (Date.now() - sgCancelGraceTs < 8000 && sgGraceCount < 9) return false;
      }
      finishUiIdleNoError('准备就绪（旧任务已让位）');
      return true;
    }

    sgCancelGraceTs = 0;
    var pct = (j.pct != null ? j.pct : (j.progress != null ? j.progress : 0));
    var pvLines = j.preview_lines || (j.result && j.result.lines) || (j.done === true ? j.lines : null);
    if (pvLines && Array.isArray(pvLines) && pvLines.length){
      emitLyricPreview(k, pvLines, j.done === true ? 'done' : 'running', (j.result && j.result.source) || j.source || 'smart_gen');
    }
    if (j.running === true && pct > 0) sgLastPct = Math.round(Number(pct) || 0);
    setProgressUI(pct, j.stage || j.status_text || (j.done ? '已完成' : ''), j.video_type_label || '', j.method_note || '');
    if (j.error){
      stopSmartUiPoll();
      sgRunActive = false;
      sgIdleHits = 0;
      setMainBtnBusy(false);
      setProgressUI(pct, '生成未完成：' + String(j.error).slice(0, 80), '', '');
      if (sgOpen && curKeyOf() === k) showSmartError(String(j.error) + '（可点「重试」；当前已有歌词不会被清空）', true);
      return true;
    }
    if (j.done === true){
      sgIdleHits = 0;
      var donePayload = j;
      if (j.result && typeof j.result === 'object'){
        if (Array.isArray(j.result.lines) && j.result.lines.length) donePayload = j.result;
        else if (Array.isArray(j.lines) && j.lines.length) donePayload = Object.assign({}, j.result, { lines: j.lines });
      }
      handleSmartDone(k, donePayload);
      return true;
    }
    /* W62：后端已无活跃任务（被清理/让位/异常收尾）却未给 done/error：连续两次即收尾，不再死等 300s 停在最后进度 */
    if (!j.cancelled && j.running !== true){
      sgIdleHits++;
      if (sgIdleHits >= 2){
        stopSmartUiPoll();
        sgRunActive = false;
        sgIdleHits = 0;
        setMainBtnBusy(false);
        var lpS = Math.round(Number(sgLastPct || pct) || 0);
        var whyS = '后台任务已结束但未返回可用歌词（停在 ' + lpS + '%），可能已超时或让位';
        setProgressUI(lpS, '生成未完成：' + whyS, '', '');
        if (sgOpen && curKeyOf() === k) showSmartError(whyS + '；可点「重试」重新生成，当前已有歌词不会被清空', true);
        return true;
      }
      return false;
    }
    sgIdleHits = 0;
    if (!j.cancelled){
      sgRunActive = true;
      setMainBtnBusy(true);
      hideSmartError();
    }
    return false;
  }

  function startSmartUiPoll(k){
    stopSmartUiPoll();
    var mySeq = sgPollSeq;
    sgStartTs = Date.now();
    sgJobKey = k;
    function tick(){
      if (mySeq !== sgPollSeq) return;
      if (curKeyOf() !== k || !sgOpen){
        finishUiIdleNoError(null);
        return;
      }
      fetchJson('/api/lyric/smart_gen_status?key=' + encodeURIComponent(k), 'GET', undefined, 8000).then(function(res){
        if (mySeq !== sgPollSeq) return;
        if (curKeyOf() !== k || !sgOpen){
          finishUiIdleNoError(null);
          return;
        }
        if (res.status === 404){
          stopSmartUiPoll();
          sgRunActive = false;
          setMainBtnBusy(false);
          showSmartError('智能字幕状态接口返回 404：后端尚未加载新接口，请重启后端后再试。', true);
          return;
        }
        var finished = applySmartStatusPayload(k, res.data);
        if (finished) return;
        if (Date.now() - sgStartTs > 300000){
          var lpP = Math.round(Number(sgLastPct || (res.data && res.data.pct)) || 0);
          stopSmartUiPoll();
          sgRunActive = false;
          sgIdleHits = 0;
          setMainBtnBusy(false);
          setProgressUI(lpP, '生成超时：后台超过 5 分钟未返回结果（最后进度 ' + lpP + '%）', '', '');
          if (sgOpen && curKeyOf() === k) showSmartError('后台生成超过 5 分钟仍未完成（最后进度 ' + lpP + '%）；可点「重试」重新生成，当前已有歌词不会被清空。', true);
          return;
        }
        sgPollTimer = setTimeout(tick, 1000);
      }).catch(function(){
        if (mySeq !== sgPollSeq) return;
        if (!sgOpen || curKeyOf() !== k){
          finishUiIdleNoError(null);
          return;
        }
        sgPollTimer = setTimeout(tick, 1500);
      });
    }
    tick();
  }

  function startSmartGen(){
    if (!sgPop) ensureSmartPop();
    var k = curKeyOf();
    if (!k){
      showSmartError('当前还没有正在播放的歌曲，请先播放一首歌再生成字幕。', false);
      return;
    }
    if (sgDoneTimer){ clearTimeout(sgDoneTimer); sgDoneTimer = null; }
    stopSmartUiPoll();
    sgJobKey = k;
    sgAppliedSig = '';
    sgCancelGraceTs = 0;
    sgIdleHits = 0;
    sgLastPct = 0;
    hideSmartError();
    sgRunActive = true;
    setMainBtnBusy(true);
    setProgressUI(2, '正在提交任务，程序自动判断视频类型与最优方案…', '', '');
    emitLyricPreview(k, [], 'running', 'smart_gen');

    fetchJson('/api/lyric/smart_gen', 'POST', { key: k, fast: true, force: true }, 20000).then(function(res){
      if (curKeyOf() !== k){
        sgRunActive = false;
        setMainBtnBusy(false);
        return;
      }
      if (res.status === 404){
        sgRunActive = false; setMainBtnBusy(false);
        if (sgOpen) showSmartError('智能生成接口返回 404：后端还没加载新接口，请重启后端程序后再点「一键生成」。', true);
        return;
      }
      if (res.status === 0){
        sgRunActive = false; setMainBtnBusy(false);
        if (sgOpen) showSmartError('网络请求失败或超时：' + ((res.data && res.data.error) || '') + '（可点下方重试）', true);
        return;
      }
      var j = res.data || {};
      if (j.error && !isInternalCancelOrYield(j) && !j.running && j.state !== 'queued'){
        sgRunActive = false; setMainBtnBusy(false);
        if (sgOpen) showSmartError(String(j.error), true);
        return;
      }
      if (j.done === true && (j.result || (j.lines && j.lines.length))){
        handleSmartDone(k, (j.result && j.result.lines && j.result.lines.length) ? j.result : j);
        return;
      }
      sgRunActive = true;
      if (sgOpen && curKeyOf() === k){
        setMainBtnBusy(true);
        startSmartUiPoll(k);
      } else {
        sgRunActive = false;
        setMainBtnBusy(false);
      }
    });
  }

  function resumeStatusOnOpen(){
    var k = curKeyOf();
    if (!k) return;
    fetchJson('/api/lyric/smart_gen_status?key=' + encodeURIComponent(k), 'GET', undefined, 8000).then(function(res){
      if (!sgOpen || curKeyOf() !== k) return;
      if (res.status !== 200 || !res.data){
        sgRunActive = false; setMainBtnBusy(false);
        return;
      }
      var j = res.data;
      if (j.running && !j.cancelled){
        sgJobKey = k; sgRunActive = true; setMainBtnBusy(true);
        applySmartStatusPayload(k, j);
        if (sgRunActive && sgOpen && curKeyOf() === k) startSmartUiPoll(k);
      } else if (isInternalCancelOrYield(j)){
        finishUiIdleNoError('准备就绪');
      } else if (j.done){
        sgJobKey = k;
        applySmartStatusPayload(k, j);
      } else {
        sgRunActive = false;
        setMainBtnBusy(false);
        hideSmartError();
      }
    });
  }

  function positionSmartPop(){
    if (!sgPop) return;
    try{
      var vw = window.innerWidth || 1280, vh = window.innerHeight || 800;
      var w = Math.min(460, Math.round(vw * 0.92));
      sgPop.style.setProperty('width', w + 'px', 'important');
      sgPop.style.setProperty('max-height', Math.max(160, vh - 20) + 'px', 'important');
      sgPop.style.setProperty('transition', 'none', 'important');
      sgPop.style.setProperty('transform', 'none', 'important');
      sgPop.style.setProperty('left', '10px', 'important');
      sgPop.style.setProperty('top', '10px', 'important');
      void sgPop.offsetHeight;
      var z = 1;
      try{ var bz = parseFloat(document.body.style.zoom); if (isFinite(bz) && bz > 0.2) z = bz; }catch(e){}

      var foot = document.getElementById('lyricFoot');
      var lb = document.getElementById('lyricBox');
      var anchorRect = (foot && foot.getBoundingClientRect().height > 0) ? foot.getBoundingClientRect() : (lb ? lb.getBoundingClientRect() : null);
      var targetLeftScreen = Math.max(12, Math.round((vw - Math.min(w, vw * 0.92)) / 2));
      var targetScreenTop = Math.max(10, Math.round((vh - 540) / 2));

      if (anchorRect){
        var lbR = lb ? lb.getBoundingClientRect() : anchorRect;
        var pr0 = sgPop.getBoundingClientRect();
        var availAbove = anchorRect.top - 10 - 10;
        if (pr0.height > availAbove && availAbove >= 160){
          sgPop.style.setProperty('max-height', Math.round(availAbove / z) + 'px', 'important');
          void sgPop.offsetHeight;
          pr0 = sgPop.getBoundingClientRect();
        } else if (pr0.height > vh - 20){
          sgPop.style.setProperty('max-height', Math.round((vh - 20) / z) + 'px', 'important');
          void sgPop.offsetHeight;
          pr0 = sgPop.getBoundingClientRect();
        }
        targetLeftScreen = Math.round(lbR.left + lbR.width / 2 - pr0.width / 2);
        targetLeftScreen = Math.max(12, Math.min(vw - pr0.width - 12, targetLeftScreen));
        targetScreenTop = Math.round(anchorRect.top - 10 - pr0.height);
        if (targetScreenTop < 10) targetScreenTop = 10;
      }
      var nowR = sgPop.getBoundingClientRect();
      var curLeftCss = parseFloat(sgPop.style.getPropertyValue('left')) || 10;
      var curTopCss = parseFloat(sgPop.style.getPropertyValue('top')) || 10;
      var nl = curLeftCss + (targetLeftScreen - nowR.left) / z;
      var nt = curTopCss + (targetScreenTop - nowR.top) / z;
      sgPop.style.setProperty('left', Math.round(nl) + 'px', 'important');
      sgPop.style.setProperty('top', Math.round(nt) + 'px', 'important');
      sgPop.style.setProperty('right', 'auto', 'important');
      sgPop.style.setProperty('bottom', 'auto', 'important');
      sgPop.style.removeProperty('transform');
      void sgPop.offsetHeight;
      sgPop.style.removeProperty('transition');
    }catch(e){}
  }

  function openSmartPop(){
    ensureSmartPop();
    try{
      var cp = document.getElementById('lyricCatPop'); if (cp) cp.classList.add('hidden');
      var lbox = document.getElementById('lyricBox'); if (lbox) lbox.classList.remove('lf-menu-open');
      if (window.__bmQueueDrawer && window.__bmQueueDrawer.close) window.__bmQueueDrawer.close();
      if (typeof window.closePlMgr === 'function') window.closePlMgr();
    }catch(e){}
    if (document.fullscreenElement && sgPop.parentNode !== document.fullscreenElement){
      try{ document.fullscreenElement.appendChild(sgPop); }catch(e){}
    } else if (!document.fullscreenElement && sgPop.parentNode !== document.body){
      try{ document.body.appendChild(sgPop); }catch(e){}
    }
    sgOpen = true;
    if (sgPop._syncOffUI) sgPop._syncOffUI();
    positionSmartPop();
    try{ void sgPop.offsetWidth; }catch(e){}
    sgPop.classList.add('bm-sg-open');
    sgPop.setAttribute('aria-hidden', 'false');
    var btn = document.getElementById('lfcAlign');
    if (btn){ btn.classList.add('bm-sg-btn-on'); btn.setAttribute('aria-expanded', 'true'); }
    loadAutoCfg();
    resumeStatusOnOpen();
  }

  function closeSmartPop(){
    sgOpen = false;
    stopSmartUiPoll();
    sgRunActive = false;
    setMainBtnBusy(false);
    if (sgPop){
      sgPop.classList.remove('bm-sg-open');
      sgPop.setAttribute('aria-hidden', 'true');
    }
    var btn = document.getElementById('lfcAlign');
    if (btn){ btn.classList.remove('bm-sg-btn-on'); btn.setAttribute('aria-expanded', 'false'); }
  }

  document.addEventListener('click', function(e){
    var t = e.target;
    if (!t || !t.closest) return;
    var ab = t.closest('#lfcAlign');
    if (ab){
      e.preventDefault(); e.stopImmediatePropagation(); e.stopPropagation();
      if (sgOpen) closeSmartPop(); else openSmartPop();
      return;
    }
    if (sgOpen && !t.closest('#bmSmartLyrPop')){
      closeSmartPop();
    }
  }, true);

  document.addEventListener('keydown', function(e){
    if (e.key === 'Escape' && sgOpen && !document.fullscreenElement){
      closeSmartPop(); e.stopPropagation();
    }
  }, true);

  window.addEventListener('resize', function(){ if (sgOpen) positionSmartPop(); });
  document.addEventListener('fullscreenchange', function(){ if (sgOpen) setTimeout(openSmartPop, 60); });

  try{
    var ab0 = document.getElementById('lfcAlign');
    if (ab0){
      ab0.classList.remove('lf-cat');
      ab0.textContent = '生成字幕';
      ab0.title = '智能生成当前歌词字幕：程序自动判断方法，一键完成';
      ab0.setAttribute('aria-expanded', 'false');
    }
  }catch(e){}

  window.__bmSmartLyrUI = {
    open: openSmartPop, close: closeSmartPop, isOpen: function(){ return sgOpen; },
    start: startSmartGen
  };

  /* ================= 切歌 smart_pending 无感自动纠错轮询 ================= */
  var spKey = '', spTimer = null, spCount = 0, spStartTs = 0, spActive = false, spBusy = false;

  function stopSmartPending(){
    if (spTimer){ clearTimeout(spTimer); spTimer = null; }
    spActive = false; spKey = ''; spCount = 0; spBusy = false;
  }
  window.__bmSmartPendingStop = stopSmartPending;

  function applySmartPendingResult(resObj, k){
    if (!k || curKeyOf() !== k) return false;
    var ok = false;
    try{
      if (typeof window.__bmApplyLyricRes === 'function') ok = !!window.__bmApplyLyricRes(resObj, k);
    }catch(e){ ok = false; }
    if (ok) softFadeList();
    return ok;
  }

  function startSmartPending(k){
    stopSmartPending();
    if (!k) return;
    spKey = k; spActive = true; spCount = 0; spStartTs = Date.now();
    scheduleSpTick(3000);
  }
  window.__bmSmartPendingStart = startSmartPending;

  function scheduleSpTick(ms){
    if (!spActive || !spKey) return;
    spTimer = setTimeout(runSpTick, ms);
  }

  function runSpTick(){
    spTimer = null;
    if (!spActive || !spKey || spBusy) return;
    if (curKeyOf() !== spKey){ stopSmartPending(); return; }
    if (spCount >= 13 || (Date.now() - spStartTs) >= 40000){ stopSmartPending(); return; }
    spCount++;
    spBusy = true;
    var k = spKey;
    fetchJson('/api/lyric/smart_gen_status?key=' + encodeURIComponent(k), 'GET', undefined, 8000).then(function(res){
      spBusy = false;
      if (!spActive || spKey !== k || curKeyOf() !== k){
        if (curKeyOf() !== spKey) stopSmartPending();
        return;
      }
      var j = res.data || {};
      if (res.status === 200 && j.done === true){
        var norm = normalizeLyricRes(j.result);
        if (norm && norm.lines && norm.lines.length){
          applySmartPendingResult(norm, k);
          stopSmartPending();
          return;
        }
        fetchJson('/api/lyrics/' + encodeURIComponent(k), 'GET', undefined, 8000).then(function(r2){
          spBusy = false;
          if (!spActive || spKey !== k || curKeyOf() !== k){ stopSmartPending(); return; }
          var jj = r2.data || {};
          if (r2.status === 200 && jj.ok && Array.isArray(jj.lines) && jj.lines.length && jj.smart_pending !== true){
            applySmartPendingResult(jj, k);
            stopSmartPending();
            return;
          }
          scheduleSpTick(3000);
        }).catch(function(){ spBusy = false; if (spActive) scheduleSpTick(3000); });
        return;
      }
      if (res.status === 200 && j.error){ stopSmartPending(); return; }
      scheduleSpTick(3000);
    });
  }

  window.__bmSmartPendingDebug = function(){
    return { active: spActive, key: spKey, count: spCount, hasTimer: !!spTimer };
  };
})();
