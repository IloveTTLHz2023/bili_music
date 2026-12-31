
/* =========================================================================
 * BmPlayModes —— 主页播放模式（自由听歌 / 屏保歌单 / 硬字幕K歌 / 歌词K歌）、
 * 一键精选面板、会话级歌词默认隐藏、免字幕硬字幕 K歌音画错时与原唱/伴奏无缝切换引擎。
 * 所有程序歌词显隐联动均通过会话级钩子与 BmLyricCore 同步，绝不污染 localStorage 永久偏好。
 * ========================================================================= */
(function(){
  if (window.BmPlayModes) return;

  var IS_WP = !!(window.__WP_MODE__ || /[?&]wp=1\b/.test(location.search));
  var VALID_MODES = { normal: 1, wallpaper: 1, karaoke_hardsub: 1, ktv: 1 };
  window.__pmKaraMeta = window.__pmKaraMeta || {};

  var pm = {
    mode: window.__bmPlayMode || 'normal',
    switchSeq: 0,
    panelOpen: false,
    pollTimer: null,
    jobDoneReads: 0,
    lastJobState: 'idle',
    pendingAutoLoad: null,   // 'wallpaper' | 'karaoke_hardsub' 歌单未生成时自动 build 完成后自动载入播放
    autoBuildInflight: false,
    customDelay: null,       // 会话内用户自定义提前量（拖过滑块后切歌保持）
    preferAcc: false,        // 会话内用户偏好原唱/伴奏
    lastPolicyNote: '非 K歌模式已暂停后台高负载自动字幕，省显卡'
  };
  try{ pm.preferAcc = sessionStorage.getItem('pm_kara_prefer_acc') === '1'; }catch(e){}
  window.__bmPlayMode = pm.mode;

  var lyrOv = { active: false, savedShown: null, suppressedByUser: false, reason: '' };

  function $(id){ return document.getElementById(id); }
  function bm(){ return window.__bmMain || null; }
  function lbridge(){ return window.__bmLyrBridge || null; }
  function toast(msg, ms){
    try{ if (window.__bmMain && window.__bmMain.toast){ window.__bmMain.toast(msg, ms || 2800); return; } }catch(e){}
    try{ console.log('[BmPlayModes]', msg); }catch(e){}
  }

  function withPreservedHiddenLs(fn){
    var key = 'bm_lyric_hidden', raw = null;
    try{ raw = localStorage.getItem(key); }catch(e){}
    try{ fn(); }finally{
      try{
        if (raw === null) localStorage.removeItem(key);
        else localStorage.setItem(key, raw);
      }catch(e){}
    }
  }
  function setLyrShownSession(on){
    var b = lbridge();
    withPreservedHiddenLs(function(){
      if (b && b.setLyricShownCore) b.setLyricShownCore(!!on);
      else if (window.__bmLyricSetShown) window.__bmLyricSetShown(!!on);
    });
    if (window.BmLyricCore) { try{ window.BmLyricCore.kick(true); }catch(e){} }
  }

  function applyOverrideClasses(hidden){
    var st = $('fxStage');
    if (st) st.classList.toggle('pm-lyrics-off', !!hidden);
    if (document.body) document.body.classList.toggle('pm-mode-lyric-off', !!hidden);
  }

  function engageLyricOverride(reason){
    var b = lbridge();
    if (!lyrOv.active){
      lyrOv.active = true;
      lyrOv.savedShown = b ? !!b.lyricShownNow : true;
    }
    lyrOv.reason = reason || '';
    lyrOv.suppressedByUser = false;
    setLyrShownSession(false);
    applyOverrideClasses(true);
  }

  function restoreLyricOverride(){
    if (!lyrOv.active) return;
    var restore = (lyrOv.savedShown != null) ? !!lyrOv.savedShown : true;
    lyrOv.active = false; lyrOv.savedShown = null; lyrOv.suppressedByUser = false;
    setLyrShownSession(restore);
    applyOverrideClasses(false);
  }

  function markUserManualLyricToggle(){
    if (!lyrOv.active) return;
    var b = lbridge();
    var shown = b ? !!b.lyricShownNow : false;
    if (shown){
      // 用户手动把歌词打开：尊重用户本次恢复，停止本次会话的自动隐藏；舞台与 KTV 歌词同步解除会话隐藏
      lyrOv.suppressedByUser = true;
      applyOverrideClasses(false);
      if (window.BmLyricCore) { try{ window.BmLyricCore.kick(true); }catch(e){} }
    } else {
      applyOverrideClasses(true);
    }
  }

  /* ---------------- 网络请求封装（所有失败都防御性兜底，不抛未捕获异常） ---------------- */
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

  /* ---------------- 模式条与面板 UI ---------------- */
  function setActiveBtn(mode){
    pm.mode = VALID_MODES[mode] ? mode : 'normal';
    window.__bmPlayMode = pm.mode;
    var bar = $('pmBar');
    if (bar) bar.setAttribute('data-pm-mode', pm.mode);
    document.querySelectorAll('#pmBar .pm-btn[data-pm-mode]').forEach(function(btn){
      var on = btn.getAttribute('data-pm-mode') === (pm.mode === 'ktv' ? 'ktv' : 'normal');
      btn.classList.toggle('on', on);
      btn.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    document.body.classList.toggle('pm-hardsub-on', pm.mode === 'karaoke_hardsub');
  }

  function setStatus(txt){
    var el = $('pmStatus');
    if (el){ el.textContent = txt; el.title = txt; }
  }

  function accompKindLabel(kind, meta){
    var k = String(kind || '').toLowerCase();
    if (!kind){
      if (meta && !meta.accUrl) return '未预产伴奏';
      return '本地预存伴奏';
    }
    if (k.indexOf('v3') >= 0 || k.indexOf('uvr') >= 0 || k.indexOf('bs') >= 0) return '本地V3消音伴奏';
    if (k.indexOf('ai') >= 0 || k.indexOf('demucs') >= 0 || k.indexOf('sep') >= 0 || k.indexOf('vocal') >= 0 || k.indexOf('spleeter') >= 0 || k.indexOf('rvc') >= 0) return '本地AI消音伴奏';
    if (k.indexOf('orig') >= 0 || k.indexOf('inst') >= 0 || k.indexOf('off') >= 0 || k.indexOf('raw') >= 0 || k.indexOf('clean') >= 0) return '本地原版伴奏';
    return String(kind).indexOf('本地') === 0 ? String(kind) : ('本地伴奏 · ' + String(kind));
  }

  function renderOverviewMeta(d){
    if (!d || typeof d !== 'object') return;
    pm.lastOverview = d;
    var wall = (d.wall_playlist && typeof d.wall_playlist.count === 'number') ? d.wall_playlist.count : (d.wall_playlist && Array.isArray(d.wall_playlist.items) ? d.wall_playlist.items.length : 0);
    var kara = (d.kara_playlist && typeof d.kara_playlist.count === 'number') ? d.kara_playlist.count : (d.kara_playlist && Array.isArray(d.kara_playlist.items) ? d.kara_playlist.items.length : 0);
    var ready = 0;
    if (d.kara_playlist && d.kara_playlist.ready_count != null) ready = Number(d.kara_playlist.ready_count) || 0;
    var job = d.job || null;
    if (job){
      if (job.wall_count != null && Number(job.wall_count) >= 0 && job.wall_count > wall) wall = Number(job.wall_count);
      if (job.kara_count != null) kara = Number(job.kara_count) || kara;
      if (job.ready_count != null) ready = Number(job.ready_count) || ready;
      renderJob(job, { wall: wall, kara: kara, ready: ready });
    } else {
      renderCounts(wall, kara, ready);
    }
    var note = (d.subtitle_policy && d.subtitle_policy.note) ? String(d.subtitle_policy.note) : '';
    var bgAuto = d.subtitle_policy ? d.subtitle_policy.bg_auto_gen : undefined;
    if (!note){
      note = (bgAuto === false || (bgAuto === undefined && pm.mode !== 'ktv'))
        ? '当前字幕策略：后台已暂停高负载自动字幕（省显卡）'
        : '当前字幕策略：后台字幕预生成火力全开（歌词K歌）';
    }
    pm.lastPolicyNote = note;
    var pn = $('pmPolicyNote');
    if (pn) pn.textContent = note;
  }

  function renderCounts(wall, kara, ready){
    var w = $('pmWallCount'), k = $('pmKaraCount'), r = $('pmReadyCount');
    if (w) w.textContent = '屏保歌单：' + (Number(wall) || 0) + ' 首';
    if (k) k.textContent = '硬字幕K歌：' + (Number(kara) || 0) + ' 首';
    if (r) r.textContent = '本地音频就绪：' + (Number(ready) || 0);
  }

  function renderJob(job, counts){
    job = job || {};
    var state = String(job.state || 'idle');
    var pct = Math.max(0, Math.min(100, Number(job.pct) || 0));
    var fill = $('pmProgFill'), pctEl = $('pmPctTxt'), stEl = $('pmStageTxt'), curEl = $('pmCurTitle'), badge = $('pmJobBadge');
    if (fill) fill.style.width = pct.toFixed(1) + '%';
    if (pctEl) pctEl.textContent = Math.round(pct) + '%';
    if (stEl) stEl.textContent = String(job.stage || (state === 'done' ? '已完成' : (state === 'running' ? '正在生成' : '空闲')));
    if (curEl){
      var curTxt = job.cur_title ? ('正在处理：' + String(job.cur_title)) : (job.message ? String(job.message) : '');
      curEl.textContent = curTxt || '按你的听歌喜好自动挑选「屏保歌单」与「带硬字幕 K歌歌单」，并预存本地原唱/伴奏，之后零额外开销运行。';
      curEl.title = curEl.textContent;
    }
    if (badge){
      var label = '空闲', cls = 'pmb-badge idle';
      if (state === 'running'){ label = '生成中'; cls = 'pmb-badge running'; }
      else if (state === 'done'){ label = '已完成'; cls = 'pmb-badge done'; }
      else if (state === 'error'){ label = '生成失败'; cls = 'pmb-badge error'; }
      badge.textContent = label;
      badge.className = cls;
    }
    if (counts) renderCounts(counts.wall, counts.kara, counts.ready);
  }

  /* ---------------- 轮询（仅面板打开或任务运行/等待自动载入时运行，done 读满 2 次或关面板即停） ---------------- */
  function stopPoll(){
    if (pm.pollTimer){ clearTimeout(pm.pollTimer); pm.pollTimer = null; }
  }
  function shouldKeepPolling(){
    if (pm.panelOpen) return true;
    if (pm.pendingAutoLoad) return true;
    if (pm.autoBuildInflight) return true;
    if (pm.lastJobState === 'running') return true;
    return false;
  }
  function schedulePoll(ms){
    stopPoll();
    if (!shouldKeepPolling()) return;
    pm.pollTimer = setTimeout(pollOverviewOnce, ms || 1500);
  }
  function pollOverviewOnce(){
    pm.pollTimer = null;
    apiGet('/api/playmodes/overview').then(function(d){
      if (d && d.ok !== false){
        renderOverviewMeta(d);
        var j = d.job || {};
        var js = String(j.state || 'idle');
        if (js === 'running'){
          pm.lastJobState = 'running';
          pm.jobDoneReads = 0;
        } else if (js === 'done'){
          pm.lastJobState = 'done';
          pm.jobDoneReads++;
          if (pm.pendingAutoLoad){
            var target = pm.pendingAutoLoad;
            pm.pendingAutoLoad = null;
            stopPoll();
            toast(target === 'wallpaper' ? '屏保歌单已生成完成，正在自动载入播放…' : '硬字幕K歌歌单已生成完成，正在自动载入…', 2600);
            if (pm.mode === target){
              loadPlaylistAndPlay(target, true);
            }
            return;
          }
          if (pm.jobDoneReads >= 2){
            stopPoll();
            return;
          }
        } else if (js === 'error'){
          pm.lastJobState = 'error';
          pm.jobDoneReads++;
          var wasPending = pm.pendingAutoLoad;
          pm.pendingAutoLoad = null;
          if (wasPending) toast('歌单自动生成遇到问题：' + String(j.message || j.stage || '请稍后重试'), 3600);
          if (pm.jobDoneReads >= 2 && !pm.panelOpen){ stopPoll(); return; }
          if (pm.jobDoneReads >= 2){ stopPoll(); return; }
        } else {
          pm.lastJobState = js || 'idle';
        }
      }
      if (shouldKeepPolling()) schedulePoll(1500);
    });
  }
  function startPolling(){
    if (pm.pollTimer) return;
    pm.jobDoneReads = 0;
    pollOverviewOnce();
  }

  function openBuildPanel(open){
    pm.panelOpen = !!open;
    var p = $('pmBuildPanel');
    if (p) p.style.display = pm.panelOpen ? 'block' : 'none';
    if (pm.panelOpen) startPolling();
    else if (!pm.pendingAutoLoad) stopPoll();
  }

  function triggerBuild(silentPanel){
    if (!silentPanel) openBuildPanel(true);
    pm.jobDoneReads = 0;
    pm.lastJobState = 'running';
    return apiPost('/api/playmodes/build', {}).then(function(j){
      pm.autoBuildInflight = false;
      if (j && j.job) renderJob(j.job, null);
      pm.lastJobState = (j && j.job && j.job.state) || 'running';
      startPolling();
      return j;
    });
  }

  /* ---------------- 歌单写入 byKey 与队列播放 ---------------- */
  function isPlayableItem(it){
    return !!(it && it.bvid && it.type === 2 && it.valid !== false);
  }

  function ingestPlaylist(items, kind){
    var m = bm();
    if (!m || !m.byKey || !Array.isArray(items)) return [];
    var byKey = m.byKey, keys = [];
    items.forEach(function(it){
      if (!it || typeof it !== 'object') return;
      var key = String(it.key || it.bvid || '');
      if (!key) return;
      var bvid = String(it.bvid || (/^BV[0-9A-Za-z]{10}/.test(key) ? key : key));
      var ex = byKey.get(key) || {};
      var cover = it.cover || it.pic || ex.cover || ex.pic || '';
      var merged = Object.assign({}, ex, it, {
        key: key,
        bvid: bvid,
        type: (it.type != null ? it.type : (ex.type != null ? ex.type : 2)),
        valid: (it.valid != null ? it.valid : (ex.valid != null ? ex.valid : true)),
        title: it.title || ex.title || key,
        duration: Number(it.duration || ex.duration) || 0,
        upper: it.upper || ex.upper || '',
        cover: cover,
        pic: cover,
        picUrl: it.picUrl || cover
      });
      if (kind === 'karaoke'){
        var delay = Number(it.delay_offset_sec);
        if (!isFinite(delay)) delay = 3.5;
        var km = {
          delay: Math.max(0, Math.min(8, delay)),
          origUrl: String(it.orig_audio_url || ''),
          accUrl: String(it.accomp_audio_url || ''),
          accompKind: String(it.accomp_kind || ''),
          title: merged.title,
          bvid: bvid
        };
        merged._karaMeta = km;
        window.__pmKaraMeta[key] = km;
      }
      byKey.set(key, merged);
      // 二次确认通过原播放器 playable 判定（bvid + type===2 + valid!==false）
      if (isPlayableItem(merged) && keys.indexOf(key) < 0) keys.push(key);
    });
    return keys;
  }

  function setVisualBvidFree(){
    try{ window.__visualBvidOverride = ''; }catch(e){}
    try{
      var vsBtn = $('fxsVisualSrcBtn');
      if (vsBtn && vsBtn.textContent !== '画面源') vsBtn.textContent = '画面源';
    }catch(e){}
  }

  function loadPlaylistAndPlay(targetMode, afterBuild){
    var kind = targetMode === 'wallpaper' ? 'wallpaper' : 'karaoke';
    var ctxName = targetMode === 'wallpaper' ? 'wallpaper' : 'karaoke_hardsub';
    var label = targetMode === 'wallpaper' ? '屏保歌单' : '硬字幕K歌';
    setStatus(targetMode === 'wallpaper' ? '屏保歌单 · 正在载入精选歌单…' : '硬字幕K歌 · 正在载入免字幕歌单…');

    return apiPost('/api/playmodes/playlist', { kind: kind }).then(function(j){
      if (j && j.ok && Array.isArray(j.items) && j.items.length){
        var keys = ingestPlaylist(j.items, kind);
        var m = bm();
        if (keys.length && m && m.replaceQueuePlay){
          setVisualBvidFree();
          var okPlay = m.replaceQueuePlay(keys, ctxName, 0);
          if (okPlay === false && m.curKey){
            // 若队列替换因故未立即生效也保持状态可读
          }
          if (targetMode === 'wallpaper'){
            try{
              var b = lbridge();
              if (b && b.pmSetVisual) b.pmSetVisual({ mainMv: true, fxMv: true, blur: false, coverOff: true, bgFxOff: true });
            }catch(e){}
            if (m.openStage){
              try{
                var stBefore = $('fxStage');
                pm._openedStageByUs = !(stBefore && stBefore.classList.contains('on'));
                m.openStage();
              }catch(e){}
            }
            syncStageBodyClass();
            setStatus('屏保歌单 · ' + keys.length + ' 首 · 已暂停后台字幕省显卡 · 已按模式隐藏程序歌词');
            if (!afterBuild) toast('已进入屏保歌单（' + keys.length + ' 首）· 纯享 MV 与炫酷特效，程序歌词已默认隐藏', 3000);
          } else {
            prepareKaraMvWindow();
            showKaraHardsubBar(true);
            startKaraEngine();
            setStatus('硬字幕K歌 · ' + keys.length + ' 首 · 画面歌词已提前 · 0 字幕生成开销');
            if (!afterBuild) toast('已进入硬字幕K歌（' + keys.length + ' 首）· 画面提前 ' + currentDelay().toFixed(1) + ' 秒，程序字幕已关闭', 3200);
          }
          if (window.BmLyricCore){ try{ window.BmLyricCore.kick(true); }catch(e){} }
          dispatchModeEvent();
          return true;
        }
      }
      // 歌单未生成：自动触发一次一键生成并轮询到完成后自动重新拉取播放
      if (!pm.pendingAutoLoad && pm.mode === targetMode){
        toast(label + '还没生成，正在为你自动生成…', 3200);
        setStatus(label + ' · 还没生成，正在后台自动生成…（完成后自动播放）');
        openBuildPanel(true);
        pm.pendingAutoLoad = targetMode;
        pm.autoBuildInflight = true;
        triggerBuild(true);
      } else if (!afterBuild){
        toast(label + '暂时为空，请稍后重试或点「一键精选生成」', 2800);
      }
      return false;
    });
  }

  function prepareKaraMvWindow(){
    try{ setVisualBvidFree(); }catch(e){}
    try{
      var b = lbridge();
      var st = $('fxStage');
      var stageOn = st && st.classList.contains('on');
      if (stageOn){
        if (b && b.pmSetVisual) b.pmSetVisual({ fxMv: true, blur: false, coverOff: true });
        syncStageBodyClass();
        return;
      }
      // 主页：打开普通 MV 窗（enterMv(false)，不触发 KTV 消音/字幕生成！），让自带硬字幕画面成为主角
      var mvWin = $('mvWin');
      var mvClosed = !mvWin || mvWin.classList.contains('hidden');
      if (mvClosed){
        var btnMv = $('btnMv');
        if (btnMv) btnMv.click();
      }
      setTimeout(function(){
        try{
          var w = $('mvWin');
          if (window.innerWidth > 820 && w && !w.classList.contains('hidden') && !w.classList.contains('max')){
            var bMax = $('btnMvMax');
            if (bMax) bMax.click();
          }
          if (window.BmLyricCore) window.BmLyricCore.kick(true);
        }catch(e){}
      }, 160);
    }catch(e){}
  }

  function syncStageBodyClass(){
    var st = $('fxStage');
    document.body.classList.toggle('pm-fxstage-on', !!(st && st.classList.contains('on')));
  }

  function dispatchModeEvent(){
    try{ window.dispatchEvent(new CustomEvent('bm-playmode-change', { detail: { mode: pm.mode } })); }catch(e){}
  }

  /* ---------------- 提前排好下一批歌队列（直接复用原播放器实时 queue 数组） ---------------- */
  function prefillUpcomingQueue(){
    var m = bm();
    if (!m || !Array.isArray(m.queue)) return { total: 0, added: 0 };
    var q = m.queue;
    var qi = (typeof m.qIndex === 'number') ? m.qIndex : 0;
    var remainSeq = Math.max(0, q.length - (qi + 1));
    var added = 0;
    if (q.length > 0 && (remainSeq < 8 || q.length < 18)){
      var pool = [];
      try{ if (m.getPlaylistKeys) pool = m.getPlaylistKeys('mode', 'music') || []; }catch(e){}
      if (!pool || !pool.length){ try{ pool = m.getPlaylistKeys('music') || []; }catch(e){} }
      var have = new Set(q.map(String));
      var cand = [];
      (pool || []).forEach(function(k){
        k = String(k || '');
        if (!k || have.has(k)) return;
        var it = m.byKey && m.byKey.get ? m.byKey.get(k) : null;
        if (it && it.bvid && it.valid !== false && (it.type == null || it.type === 2)){
          have.add(k); cand.push(k);
        }
      });
      // 随机打散候选顺序，避免每次预排顺序刻板
      for (var i = cand.length - 1; i > 0; i--){
        var j = Math.floor(Math.random() * (i + 1)), t = cand[i]; cand[i] = cand[j]; cand[j] = t;
      }
      var take = cand.slice(0, 24);
      if (take.length){
        Array.prototype.push.apply(q, take);
        added = take.length;
      }
    }
    return { total: q.length, added: added, remainSeq: remainSeq };
  }

  /* ---------------- 免字幕 K歌音画错时与原唱/伴奏切换引擎 ---------------- */
  var kara = {
    active: false,
    timer: null,
    activeKey: '',
    delay: 3.5,
    prevAvOffset: 0,
    prevAvSaved: false,
    loadToken: 0,
    switchingUntil: 0,
    listenersBound: false
  };
  kara.currentDelay = function(){
    return kara.delay;
  };

  function currentMeta(key){
    var k = String(key || (bm() && bm().curKey) || '');
    if (!k) return null;
    if (window.__pmKaraMeta && window.__pmKaraMeta[k]) return window.__pmKaraMeta[k];
    var m = bm();
    var it = (m && m.byKey && m.byKey.get) ? m.byKey.get(k) : null;
    return (it && it._karaMeta) ? it._karaMeta : null;
  }

  function currentDelay(){
    return kara.delay;
  }

  function origFallbackUrl(meta, key){
    if (meta && meta.origUrl) return meta.origUrl;
    var bv = (meta && meta.bvid) || key || '';
    return '/api/audio/' + encodeURIComponent(String(bv));
  }

  function desiredAudioUrl(meta, key){
    if (pm.preferAcc && meta && meta.accUrl) return meta.accUrl;
    return origFallbackUrl(meta, key);
  }

  function audioEl(){ return document.getElementById('audio'); }

  function applyAudioSrcKeepTime(url, t, wasPaused){
    var a = audioEl();
    if (!a || !url) return;
    var token = ++kara.loadToken;
    kara.switchingUntil = Date.now() + 2500;
    a.setAttribute('data-pm-kara-src', url);
    a.preload = 'auto';
    var done = false;
    function onReady(){
      if (done || token !== kara.loadToken) return;
      done = true;
      try{
        var dur = Number(a.duration);
        var target = Math.max(0, Number(t) || 0);
        if (isFinite(dur) && dur > 0.3) target = Math.min(target, Math.max(0, dur - 0.25));
        a.currentTime = target;
        kara.lastRestore = { fromT: t, targetT: target, actualT: a.currentTime, ts: Date.now() };
      }catch(e){}
      if (!wasPaused){ try{ var p = a.play(); if (p && p.catch) p.catch(function(){}); }catch(e){} }
      syncKaraVideos(true);
      updateKaraBarUi();
    }
    a.addEventListener('loadedmetadata', onReady, { once: true });
    a.src = url;  // 后端 URL 已完成编码，直接赋值不二次 encode
    try{ a.load(); }catch(e){}
    if (a.readyState >= 1){ setTimeout(onReady, 0); }
    setTimeout(onReady, 2800);
  }

  function activeVideoEls(){
    var ids = ['mvVideo', 'fxBgVideo', 'bgVideo'];
    var out = [];
    for (var i = 0; i < ids.length; i++){
      var v = $(ids[i]);
      if (v && v.tagName === 'VIDEO') out.push(v);
    }
    return out;
  }

  function syncKaraVideos(force){
    var a = audioEl();
    if (!a) return;
    var t = Number(a.currentTime) || 0;
    var wantT = t + kara.delay;
    var vs = activeVideoEls();
    var fxOn = (typeof fxStageOn !== 'undefined' && fxStageOn);
    var revOn = false;
    try{ revOn = !!(window.__bmRevActive && window.__bmRevActive()); }catch(e){}
    var pageHid = false;
    try{ pageHid = !!document.hidden; }catch(e){}
    for (var i = 0; i < vs.length; i++){
      var v = vs[i];
      if (!v) continue;
      v.muted = true;
      // 只让当前前台场景真正用到的视频层解码播放：原实现每 500ms 把 mvVideo/fxBgVideo/bgVideo 三个全部 play()，
      // 即使 MV 小窗关着、背景 MV 没开、或全屏舞台已盖住小窗也一起解码，既抢 CPU 又互相顶掉播放状态。
      var elWant = true;
      if (v.id === 'mvVideo'){ elWant = ((typeof mvOpen === 'undefined') || !!mvOpen) && !fxOn; }
      else if (v.id === 'fxBgVideo'){ elWant = !!fxOn && (typeof fxStageEffBg !== 'function' || fxStageEffBg() !== 'solid'); }
      else if (v.id === 'bgVideo'){ elWant = (typeof bgMode !== 'undefined' && bgMode === 'mv') && !fxOn; }
      if (!elWant || revOn || pageHid){
        if (!v.paused){ try{ v.pause(); }catch(e){} }
        continue;
      }
      /* W72-Fix3：首页待机（音频暂停/结束）时 bgVideo 作为环境背景静音自播，不随音频暂停、不按音频时钟 seek */
      var _w72amb = false;
      if (v.id === 'bgVideo' && (a.paused || a.ended)){
        try{ _w72amb = !!(window.__w72BgAmbientOk && window.__w72BgAmbientOk(v)); }catch(_e){ _w72amb = false; }
      }
      if (_w72amb){
        try{ if (v.style.getPropertyValue('visibility') === 'hidden') v.style.removeProperty('visibility'); }catch(_e2){}
        if (v.paused){ try{ var _pr = v.play(); if (_pr && _pr.catch) _pr.catch(function(){}); }catch(_e3){} }
        continue;
      }
      if (v.playbackRate !== a.playbackRate){ try{ v.playbackRate = a.playbackRate; }catch(e){} }
      // 只处理已加载时间轴的视频，避免 InvalidStateError
      if (v.readyState >= 1){
        var dur = (isFinite(v.duration) && v.duration > 0) ? v.duration : 99999;
        var want = Math.min(Math.max(0, dur - 0.05), Math.max(0, wantT));
        if (!v.seeking && (force || Math.abs((Number(v.currentTime) || 0) - want) > 0.45)){
          try{ v.currentTime = want; }catch(e){}
        }
      }
      if (!a.paused && !a.ended){
        if (v.paused){ try{ var pr = v.play(); if (pr && pr.catch) pr.catch(function(){}); }catch(e){} }
      } else if (!v.paused){
        try{ v.pause(); }catch(e){}
      }
    }
  }

  // 捕获阶段拦截本引擎本地音频 src 失败时的 error 事件，防止原播放器 onTrackError 误跳下一首，并优雅回退
  function onKaraMediaErrorCapture(e){
    if (!kara.active) return;
    if (!e || e.target !== audioEl()) return;
    var a = audioEl();
    var curSrc = String(a.getAttribute('data-pm-kara-src') || '');
    var srcAttr = String(a.getAttribute('src') || a.src || '');
    if (curSrc.indexOf('/api/playmodes/audio/') < 0 && srcAttr.indexOf('/api/playmodes/audio/') < 0) return;
    try{ e.stopImmediatePropagation(); }catch(e2){}
    var meta = currentMeta(kara.activeKey);
    var t = Number(a.currentTime) || 0, wp = a.paused;
    var failToken = ++kara.loadToken;
    setTimeout(function(){
      if (!kara.active || failToken !== kara.loadToken) return;
      if (pm.preferAcc && meta && meta.accUrl){
        pm.preferAcc = false;
        try{ sessionStorage.setItem('pm_kara_prefer_acc', '0'); }catch(e3){}
        toast('本曲本地伴奏暂不可用，已自动切回原唱', 2400);
        applyAudioSrcKeepTime(origFallbackUrl(meta, kara.activeKey), t, wp);
      } else {
        toast('本地原唱音频暂不可用，已回退在线原曲流继续播放', 2400);
        applyAudioSrcKeepTime('/api/audio/' + encodeURIComponent(meta && meta.bvid || kara.activeKey), t, wp);
      }
    }, 60);
  }

  function onAudioSeeking(){ if (kara.active) syncKaraVideos(true); }
  function onAudioPlay(){ if (kara.active) syncKaraVideos(true); }
  function onAudioPause(){ if (kara.active) activeVideoEls().forEach(function(v){ try{ if (!v.paused) v.pause(); }catch(e){} }); }
  function onAudioRate(){ if (kara.active) activeVideoEls().forEach(function(v){ try{ v.playbackRate = audioEl().playbackRate; }catch(e){} }); }
  function onAudioEmptied(){
    if (!kara.active) return;
    // 外部切歌导致主 audio 被清空：立刻让错时引擎接管到本地音源（在下一轮微任务执行，避开 playIndex 连续赋值）
    var myTok = kara.loadToken;
    setTimeout(function(){ if (kara.active) tickKaraEngine(); }, 20);
  }

  function onKaraTrackChange(ck){
    kara.activeKey = ck;
    var meta = currentMeta(ck);
    if (!meta){ stopKaraEngine(); return; }
    kara.delay = (pm.customDelay != null) ? pm.customDelay : (meta.delay != null ? Number(meta.delay) : 3.5);
    kara.delay = Math.max(0, Math.min(8, Math.round(kara.delay * 2) / 2));
    try{ if (window.__setAvOffset) window.__setAvOffset(kara.delay); }catch(e){}
    setVisualBvidFree();
    var url = desiredAudioUrl(meta, ck);
    applyAudioSrcKeepTime(url, 0, false);
    setKaraSliderValue(kara.delay);
    updateKaraBarUi();
  }

  function tickKaraEngine(){
    if (!kara.active) return;
    if ((pm.mode !== 'karaoke_hardsub' && !kara.uniActive) || IS_WP){ stopKaraEngine(); return; }
    var m = bm(), a = audioEl();
    if (!m || !a){ return; }
    var ck = String(m.curKey || '');
    if (!ck) return;
    if (ck !== kara.activeKey){
      onKaraTrackChange(ck);
      return;
    }
    var meta = currentMeta(ck);
    if (!meta){ stopKaraEngine(); return; }

    // 音源防覆盖：若主播放器把主 audio.src 改回了在线默认流，纠正回本曲本地原唱/伴奏并保持时间
    if (Date.now() > kara.switchingUntil){
      var wantUrl = desiredAudioUrl(meta, ck);
      var mark = String(a.getAttribute('data-pm-kara-src') || '');
      var srcAttr = String(a.getAttribute('src') || '');
      var match = (mark === wantUrl) && (srcAttr === '' || sameMediaPath(srcAttr, wantUrl) || srcAttr.indexOf('blob:') === 0);
      if (mark !== wantUrl || !match){
        // 若用户手动点了伴奏按钮但 localStorage src 已是 blob（测试重定向）时不误判；mark 不一致才接管
        if (mark !== wantUrl || (srcAttr && srcAttr.indexOf('/api/audio/') === 0)){
          applyAudioSrcKeepTime(wantUrl, Number(a.currentTime) || 0, a.paused);
          return;
        }
      }
    }
    syncKaraVideos(false);
  }

  function sameMediaPath(u1, u2){
    try{ return new URL(u1, location.href).pathname === new URL(u2, location.href).pathname; }catch(e){ return u1 === u2; }
  }

  function startKaraEngine(){
    if (IS_WP || (pm.mode !== 'karaoke_hardsub' && !kara.uniActive)) return false;
    var a = audioEl();
    if (!a) return false;
    if (!kara.prevAvSaved){
      try{ kara.prevAvOffset = (window.__getAvOffset ? (Number(window.__getAvOffset()) || 0) : 0); }catch(e){ kara.prevAvOffset = 0; }
      kara.prevAvSaved = true;
    }
    stopKaraTimerOnly();

    kara.active = true;
    if (!kara.listenersBound){
      a.addEventListener('seeking', onAudioSeeking);
      a.addEventListener('play', onAudioPlay);
      a.addEventListener('playing', onAudioPlay);
      a.addEventListener('pause', onAudioPause);
      a.addEventListener('ratechange', onAudioRate);
      a.addEventListener('emptied', onAudioEmptied);
      window.addEventListener('error', onKaraMediaErrorCapture, true);
      kara.listenersBound = true;
    }

    kara.activeKey = '';
    onKaraTrackChange(String(bm() && bm().curKey || ''));
    if (kara.active){
      kara.timer = setInterval(tickKaraEngine, 500);
      // 页面隐藏时降低为低频心跳省资源，仍不丢同步
    }
    return kara.active;
  }

  function stopKaraTimerOnly(){
    if (kara.timer){ clearInterval(kara.timer); kara.timer = null; }
  }

  function stopKaraEngine(){
    stopKaraTimerOnly();
    kara.loadToken++;
    kara.active = false;
    var a = audioEl();
    if (kara.listenersBound && a){
      a.removeEventListener('seeking', onAudioSeeking);
      a.removeEventListener('play', onAudioPlay);
      a.removeEventListener('playing', onAudioPlay);
      a.removeEventListener('pause', onAudioPause);
      a.removeEventListener('ratechange', onAudioRate);
      a.removeEventListener('emptied', onAudioEmptied);
      window.removeEventListener('error', onKaraMediaErrorCapture, true);
      kara.listenersBound = false;
    }
    if (kara.prevAvSaved){
      try{ if (window.__setAvOffset) window.__setAvOffset(kara.prevAvOffset); }catch(e){}
      kara.prevAvSaved = false;
    }
    return true;
  }

  function switchKaraSource(kind){
    kind = (kind === 'acc') ? 'acc' : 'orig';
    var ck = kara.activeKey || (bm() && bm().curKey) || '';
    var meta = currentMeta(ck);
    if (kind === 'acc' && (!meta || !meta.accUrl)){
      toast('这首歌还没预产本地伴奏，可在「一键精选生成」里预产，或切「歌词K歌」模式', 3600);
      return false;
    }
    var a = audioEl();
    if (!a) return false;
    if (pm.preferAcc === (kind === 'acc') && kara.active){
      updateKaraBarUi();
      return true;
    }
    pm.preferAcc = (kind === 'acc');
    try{ sessionStorage.setItem('pm_kara_prefer_acc', pm.preferAcc ? '1' : '0'); }catch(e){}
    var t = Number(a.currentTime) || 0;
    var wasPaused = a.paused;
    var url = (kind === 'acc' && meta.accUrl) ? meta.accUrl : origFallbackUrl(meta, ck);
    updateKaraBarUi();
    applyAudioSrcKeepTime(url, t, wasPaused);
    syncKaraVideos(true);
    return true;
  }

  function setKaraDelay(val, fromUser){
    var v = Number(val);
    if (!isFinite(v)) v = 3.5;
    v = Math.max(0, Math.min(8, Math.round(v * 2) / 2));
    if (fromUser !== false) pm.customDelay = v;
    kara.delay = v;
    try{ if (window.__setAvOffset) window.__setAvOffset(v); }catch(e){}
    syncKaraVideos(true);
    setKaraSliderValue(v);
    updateKaraBarUi();
    return v;
  }

  function setKaraSliderValue(v){
    var r = $('khsDelayRange'), b = $('khsDelayVal');
    if (r && document.activeElement !== r) r.value = String(v);
    else if (r && Number(r.value) !== v) r.value = String(v);
    if (b) b.textContent = Number(v).toFixed(1) + 's';
  }

  function showKaraHardsubBar(show){
    var bar = $('karaHardsubBar');
    if (!bar) return;
    bar.style.display = show ? 'flex' : 'none';
    if (show) updateKaraBarUi();
  }

  function updateKaraBarUi(){
    var bo = $('khsOrigBtn'), ba = $('khsAccBtn');
    if (bo) bo.classList.toggle('on', !pm.preferAcc);
    if (ba) ba.classList.toggle('on', !!pm.preferAcc);
    var meta = currentMeta(kara.activeKey || (bm() && bm().curKey));
    var lbl = $('khsAccKind');
    if (lbl){
      var txt = pm.preferAcc ? accompKindLabel(meta && meta.accompKind, meta) : ('伴奏源：' + accompKindLabel(meta && meta.accompKind, meta));
      lbl.textContent = txt;
      lbl.title = meta && meta.accUrl ? ('本地伴奏文件已就绪 · ' + (meta.accompKind || '')) : '本地伴奏尚未预产（当前播放原唱）';
    }
    setKaraSliderValue(kara.delay);
  }

  function ensureKaraBarDom(){
    if ($('karaHardsubBar')) return;
    var bar = document.createElement('div');
    bar.id = 'karaHardsubBar';
    bar.className = 'khs-bar';
    bar.setAttribute('role', 'region');
    bar.setAttribute('aria-label', '免字幕K歌控制台');
    bar.innerHTML =
      '<div class="khs-top">' +
        '<span class="khs-badge"><i></i>画面歌词已提前 · 程序字幕已关闭（0 生成开销）</span>' +
        '<div class="khs-top-btns">' +
          '<button type="button" id="khsFold" class="khs-mini-btn" title="收起/展开控制台">收起</button>' +
          '<button type="button" id="khsExit" class="khs-mini-btn exit" title="切回歌词K歌（火力全开精确字幕）">切回歌词K歌</button>' +
        '</div>' +
      '</div>' +
      '<div class="khs-controls" id="khsControls">' +
        '<div class="khs-seg" role="group" aria-label="原唱伴奏切换">' +
          '<button type="button" id="khsOrigBtn" class="khs-src-btn on" data-khs-src="orig">原唱</button>' +
          '<button type="button" id="khsAccBtn" class="khs-src-btn" data-khs-src="acc">伴奏</button>' +
        '</div>' +
        '<div class="khs-delay">' +
          '<span class="khs-dl-lb">提前量</span>' +
          '<input type="range" id="khsDelayRange" min="0" max="8" step="0.5" value="3.5">' +
          '<b id="khsDelayVal">3.5s</b>' +
        '</div>' +
        '<span class="khs-acc-kind" id="khsAccKind">本地预存伴奏</span>' +
      '</div>';
    document.body.appendChild(bar);

    $('khsOrigBtn').addEventListener('click', function(){ switchKaraSource('orig'); });
    $('khsAccBtn').addEventListener('click', function(){ switchKaraSource('acc'); });
    $('khsDelayRange').addEventListener('input', function(e){ setKaraDelay(e.target.value, true); });
    $('khsDelayRange').addEventListener('change', function(e){ setKaraDelay(e.target.value, true); });
    $('khsFold').addEventListener('click', function(){
      var c = $('khsControls');
      if (!c) return;
      var hidden = c.style.display === 'none';
      c.style.display = hidden ? '' : 'none';
      $('khsFold').textContent = hidden ? '收起' : '展开';
    });
    $('khsExit').addEventListener('click', function(){
      switchMode('ktv');
    });
  }

  /* ---------------- 4 种模式切换主流程 ---------------- */
  function switchMode(mode, opts){
    if (!VALID_MODES[mode]) mode = 'normal';
    opts = opts || {};
    var seq = ++pm.switchSeq;
    setActiveBtn(mode);

    // 先通知后端字幕预算策略（本地 mock 或新后端生效；旧后端未上线时静默容错不影响前端体验）
    return apiPost('/api/playmodes/mode', { mode: mode }).then(function(mres){
      if (seq !== pm.switchSeq) return false;
      if (mres && mres.subtitle_policy && mres.subtitle_policy.note) pm.lastPolicyNote = String(mres.subtitle_policy.note);
      return applyLocalMode(mode, seq, opts, mres);
    });
  }

  function applyLocalMode(mode, seq, opts, mres){
    var m = bm();
    if (mode === 'normal'){
      if (pm._openedStageByUs){ pm._openedStageByUs = false; try{ if (lbridge() && lbridge().closeStageCore) lbridge().closeStageCore(); }catch(e){} }
      stopKaraEngine();
      showKaraHardsubBar(false);
      restoreLyricOverride();
      var pre = prefillUpcomingQueue();
      var baseTxt = '字幕自动生成：已关闭 · 后台暂停高负载字幕识别（省显卡）';
      setStatus(baseTxt);
      var pn = $('pmPolicyNote');
      if (pn) pn.textContent = pm.lastPolicyNote || '字幕自动生成已关闭：后台不自动跑 GPU 字幕，手动点「生成字幕」仍可用';
      if (!opts.silent){
        toast('字幕自动生成已关闭 · 后台暂停字幕识别省显卡', 2600);
      }
      if (window.BmLyricCore){ try{ window.BmLyricCore.kick(true); }catch(e){} }
      dispatchModeEvent();
      return true;
    }

    if (mode === 'ktv'){
      stopKaraEngine();
      showKaraHardsubBar(false);
      restoreLyricOverride();
      setLyrShownSession(true);
      applyOverrideClasses(false);
      setStatus('字幕自动生成：已开启 · 后台自动生成与预取精确字幕（占用显卡）');
      var pn2 = $('pmPolicyNote');
      if (pn2) pn2.textContent = pm.lastPolicyNote || '字幕自动生成已开启：后台按队列提前备好精确歌词字幕';
      if (!opts.silent) toast('字幕自动生成已开启 · 后台将提前备好后续歌曲的精确字幕（占用显卡）', 3000);
      if (window.BmLyricCore){ try{ window.BmLyricCore.kick(true); }catch(e){} }
      dispatchModeEvent();
      return true;
    }

    // wallpaper 与 karaoke_hardsub 都默认不开程序歌词
    stopKaraEngine();
    showKaraHardsubBar(false);
    if (mode === 'wallpaper'){
      // 纯视觉工作模式：只改画面视觉，绝不替换用户当前歌单/队列
      engageLyricOverride('纯享视觉模式已隐藏程序歌词（只改显示，不动当前歌单）');
      setVisualBvidFree();
      try{
        var b = lbridge();
        if (b && b.pmSetVisual) b.pmSetVisual({ mainMv: false, fxMv: false, blur: false, coverOff: false, bgFxOff: false });
      }catch(e){}
      setStatus('纯享视觉模式 · 已暂停高负载字幕 · 当前歌单保持不变');
      if (!opts.silent) toast('已切到纯享视觉工作模式 · 当前播放歌单不变', 2600);
      if (window.BmLyricCore){ try{ window.BmLyricCore.kick(true); }catch(e){} }
      dispatchModeEvent();
      syncStageBodyClass();
      return true;
    }

    if (mode === 'karaoke_hardsub'){
      // 硬字幕错时也作为当前队列上的引擎功能开启，绝不自动替换歌单
      kara.delay = (pm.customDelay != null) ? pm.customDelay : 3.5;
      setKaraSliderValue(kara.delay);
      prepareKaraMvWindow();
      showKaraHardsubBar(true);
      startKaraEngine();
      setStatus('硬字幕 K歌引擎 · 当前歌曲画面提前 ' + currentDelay().toFixed(1) + ' 秒（歌单不变）');
      dispatchModeEvent();
      return Promise.resolve(true);
    }
    return Promise.resolve(false);
  }

  /* ---------------- 事件绑定与初始化 ---------------- */
  function bindEvents(){
    document.querySelectorAll('#pmBar .pm-btn[data-pm-mode]').forEach(function(btn){
      btn.addEventListener('click', function(){
        var m = btn.getAttribute('data-pm-mode');
        if (m) switchMode(m, { fromClick: true });
      });
    });
    var bb = $('pmBuildBtn');
    if (bb) bb.addEventListener('click', function(){
      var willOpen = !pm.panelOpen;
      openBuildPanel(willOpen);
      if (willOpen){
        // 打开面板同时立即触发一次一键精选生成任务（若任务未在运行）
        if (pm.lastJobState !== 'running'){
          pm.autoBuildInflight = true;
          triggerBuild(true);
        }
      }
    });
    var bClose = $('pmBuildClose');
    if (bClose) bClose.addEventListener('click', function(){ openBuildPanel(false); });
    var bNow = $('pmBuildNow');
    if (bNow) bNow.addEventListener('click', function(){
      pm.autoBuildInflight = true;
      triggerBuild(true).then(function(){
        pm.autoBuildInflight = false;
      });
    });

    // 用户手动点击界面歌词显隐按钮时，尊重用户选择并解除模式会话的强制隐藏
    document.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      var btn = t.closest('#btnLyric, #btnLyricHide, #fltToggleOn');
      if (btn){
        setTimeout(markUserManualLyricToggle, 0);
      }
      // 全屏舞台双击歌词区域恢复歌词时也解除会话隐藏
      var fxT = t.closest('#fxStageText');
      if (fxT && lyrOv.active){
        setTimeout(markUserManualLyricToggle, 30);
      }
    }, true);
    document.addEventListener('dblclick', function(e){
      if (e.target && e.target.closest && e.target.closest('#fxStage')){
        setTimeout(markUserManualLyricToggle, 40);
      }
    }, true);

    // 监听自动屏保（screensaver-mode）与全屏舞台 class 变化：同步舞台浮条位置与自动屏保无歌词策略
    var bodyObs = new MutationObserver(function(){
      syncStageBodyClass();
      var autoSs = document.body.classList.contains('screensaver-mode');
      if (autoSs && pm.mode !== 'karaoke_hardsub' && pm.mode !== 'wallpaper'){
        if (!lyrOv.active) engageLyricOverride('已按自动屏保状态隐藏程序歌词（纯享视觉）');
      } else if (!autoSs && lyrOv.active && pm.mode !== 'wallpaper' && pm.mode !== 'karaoke_hardsub'){
        /* W50：ktv（字幕自动生成开）与 normal 一样恢复歌词；只有 wallpaper / karaoke_hardsub 才保持纯享隐藏 */
        if (lyrOv.reason && lyrOv.reason.indexOf('自动屏保') >= 0) restoreLyricOverride();
      }
    });
    if (document.body) bodyObs.observe(document.body, { attributes: true, attributeFilter: ['class'] });

    if (IS_WP || document.body.classList.contains('bm-wp-mode')){
      engageLyricOverride('桌面壁纸默认不开程序歌词（纯享视觉）');
    }
  }

  pm.switchMode = switchMode;
  pm.stopKaraEngine = stopKaraEngine;
  pm.startKaraEngine = startKaraEngine;
  pm.switchKaraSource = switchKaraSource;
  pm.setKaraDelay = setKaraDelay;
  pm.karaState = function(){
    return {
      active: kara.active, activeKey: kara.activeKey, delay: kara.delay,
      preferAcc: pm.preferAcc, customDelay: pm.customDelay, mode: pm.mode,
      barVisible: !!(($('karaHardsubBar') && getComputedStyle($('karaHardsubBar')).display !== 'none')),
      lyricOverrideActive: lyrOv.active
    };
  };
  pm.getMode = function(){ return pm.mode; };
  pm.setUniKaraActive = function(on){
    kara.uniActive = !!on;
    if (on){ if (kara.prevAvSaved === undefined) kara.prevAvSaved = false; }
    else if (kara.active) stopKaraEngine();
  };
  pm.getKaraMeta = function(k){ try{ return currentMeta(k || (bm() && bm().curKey)); }catch(e){ return null; } };
  pm.getPrimaryVideo = function(){
    var st = $('fxStage');
    if (st && st.classList.contains('on')){
      var fv = $('fxBgVideo');
      if (fv && fv.readyState >= 1) return fv;
      if (fv) return fv;
    }
    var mw = $('mvWin'), mv = $('mvVideo');
    if (mw && !mw.classList.contains('hidden') && mv) return mv;
    var bv = $('bgVideo');
    if (bv && bv.readyState >= 1) return bv;
    return mv || fv || bv || null;
  };
  pm.getLastRestore = function(){ return kara.lastRestore || null; };
  pm.restoreLyricOverride = restoreLyricOverride;
  pm.engageLyricOverride = engageLyricOverride;
  window.BmPlayModes = pm;

  ensureKaraBarDom();
  if (!IS_WP){
    bindEvents();
    // 启动时一次只读 GET 拉取后端当前模式与歌单概况（不常驻轮询，不改后端状态）
    apiGet('/api/playmodes/overview').then(function(d){
      if (d && d.ok !== false && d){
        if (d.subtitle_policy && d.subtitle_policy.note) pm.lastPolicyNote = String(d.subtitle_policy.note);
        renderOverviewMeta(d);
        if (d.kara_playlist && Array.isArray(d.kara_playlist.items)){
          d.kara_playlist.items.forEach(function(it){
            if (it && it.key){
              var delay = Number(it.delay_offset_sec);
              window.__pmKaraMeta[String(it.key)] = {
                delay: isFinite(delay) ? Math.max(0, Math.min(8, delay)) : 3.5,
                origUrl: String(it.orig_audio_url || ''), accUrl: String(it.accomp_audio_url || ''),
                accompKind: String(it.accomp_kind || ''), title: String(it.title || it.key || '')
              };
            }
          });
        }
        var bmMode = (d.mode && VALID_MODES[d.mode]) ? d.mode : '';
        if (bmMode && bmMode !== pm.mode){
          // 页面刷新后后端已是特殊模式：同步按钮高亮与策略，但不强行打断用户当前播放重新排歌
          setActiveBtn(bmMode);
          if (bmMode === 'normal') setStatus('自由听歌 · 后台已暂停高负载自动字幕（省显卡）');
          else if (bmMode === 'wallpaper'){
            engageLyricOverride('已按模式隐藏程序歌词（纯享 MV 与炫酷视觉）');
            setStatus('纯享视觉模式 · 已暂停高负载字幕 · 当前歌单不变');
            dispatchModeEvent();
          } else if (bmMode === 'karaoke_hardsub'){
            // 刷新页面不自动弹出硬字幕 K 歌界面或强开引擎，K 歌统一由独立 K 歌窗口手动打开
            setStatus('当前歌单照常播放（K 歌窗口可单独打开）');
            dispatchModeEvent();
          } else if (bmMode === 'ktv'){
            setStatus('歌词K歌 · 火力全开精确字幕（后台预生成与字幕预取已开启）');
            dispatchModeEvent();
          }
        }
      }
    });
  }
})();
