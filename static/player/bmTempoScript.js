
(function(){
  if (window.__bmTempoInit) return;
  window.__bmTempoInit = true;

  const audio = document.getElementById('audio');
  if (!audio) return;
  const proto = HTMLMediaElement.prototype;
  const dCur = Object.getOwnPropertyDescriptor(proto, 'currentTime');
  const dPaused = Object.getOwnPropertyDescriptor(proto, 'paused');
  const dEnded = Object.getOwnPropertyDescriptor(proto, 'ended');
  const natPlay = audio.play.bind(audio);
  const natPause = audio.pause.bind(audio);

  const LS_RATE = 'bm_tempo_rate', LS_PITCH = 'bm_tempo_pitch';
  const savedRate = Number(localStorage.getItem(LS_RATE));
  const S = {
    speed: (isFinite(savedRate) && savedRate >= 0.25 && savedRate <= 3) ? Math.round(savedRate * 100) / 100 : 1,
    reverse: false,            // 每次打开页面默认正放，避免下次进来误以为音乐坏了
    pitchKeep: localStorage.getItem(LS_PITCH) !== '0',
    barOpen: false,            // 默认隐藏倍速条，点顶栏「倍速」再展开
    // 倒放内部状态
    revActive: false,
    revPlaying: false,
    pos: 0,
    dur: 0,
    outCtx: null,
    ownCtx: null,
    revBuf: null,
    revBufUrl: '',
    decodePromise: null,
    decodeSeq: 0,
    srcNode: null,
    revGain: null,
    anchorPos: 0,
    anchorCtxT: 0,
    tickTimer: null,
    lastEmitT: 0,
    loadedKey: ''
  };
  window.__bmTempoReserve = 0;
  // 供基座与各模块零分配查询倒放状态与倒放主时钟位置（避免每帧 getState() 构造对象）
  window.__bmRevActive = function(){ try{ return !!S.revActive; }catch(e){ return false; } };
  window.__bmTempoRevPos = function(){ try{ syncPosFromClock(); return S.pos || 0; }catch(e){ return S.pos || 0; } };

  // ---------- UI 构建 ----------
  const bar = document.createElement('div');
  bar.id = 'bmTempoBar';
  bar.innerHTML =
    '<span class="tp-title">播放节奏</span>' +
    '<div class="tp-dir-seg"><button type="button" class="tp-dir-btn on-fwd" id="tpDirFwd">正放</button><button type="button" class="tp-dir-btn" id="tpDirRev">倒放</button></div>' +
    '<div class="tp-chips" id="tpChips">' +
      [0.5, 0.75, 1, 1.25, 1.5, 2].map(function(r){ return '<button type="button" class="tp-chip" data-rate="' + r + '">' + r + 'x</button>'; }).join('') +
    '</div>' +
    '<input type="range" id="tempoRange" min="0.25" max="3" step="0.05" value="' + S.speed + '" title="拖动精细调节播放速度（0.25x ~ 3.0x）">' +
    '<span id="tempoNum">1.00x</span>' +
    '<button type="button" class="tp-mini-btn on" id="btnTempoPitch" title="开启：正放变速不改变音调（倒放为磁带反转原声音高）；关闭：速度变化伴随升降调">保调</button>' +
    '<button type="button" class="tp-mini-btn" id="btnTempoReset" title="恢复 1.0x 正放">1.0x</button>' +
    '<button type="button" class="tp-icon-close" id="btnTempoClose" title="收起倍速条">×</button>';
  document.body.appendChild(bar);

  const pill = document.createElement('button');
  pill.type = 'button';
  pill.id = 'bmTempoPill';
  pill.title = '点击展开播放速度调节条';
  document.body.appendChild(pill);

  // 顶栏入口（与调音台等按钮一致）
  const topActions = document.querySelector('.topbar .top-actions');
  let btnTop = document.getElementById('btnTempoTop');
  if (!btnTop && topActions){
    btnTop = document.createElement('button');
    btnTop.type = 'button';
    btnTop.className = 'btn-ghost settings-btn';
    btnTop.id = 'btnTempoTop';
    btnTop.title = '播放速度与倒放调节';
    btnTop.innerHTML = '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="5 4 15 12 5 20 5 4"/><polygon points="13 4 23 12 13 20 13 4" style="fill:none"/></svg><span class="btn-label">倍速</span>';
    const anchor = document.getElementById('btnMixer') || document.getElementById('btnLook');
    if (anchor && anchor.parentElement === topActions) anchor.insertAdjacentElement('afterend', btnTop);
    else topActions.prepend(btnTop);
  }
  if (btnTop) btnTop.addEventListener('click', function(){
    S.barOpen = !S.barOpen;
    renderTempoUI();
    syncBarPos();
    try{ window.dispatchEvent(new Event('resize')); }catch(e){}
  });

  // ---------- 工具 ----------
  function toastMsg(msg, ms){
    try{ if (typeof toast === 'function'){ toast(msg, ms || 2200); return; } }catch(e){}
  }
  function targetCtx(){
    if (window.__bmAudioCtx) return window.__bmAudioCtx;
    if (!S.ownCtx){
      try{
        const AC = window.AudioContext || window.webkitAudioContext;
        S.ownCtx = new AC();
      }catch(e){}
    }
    return S.ownCtx;
  }
  function outTargetNode(ctx){
    try{
      if (window.__bmEqInput) return window.__bmEqInput;
      if (typeof fxAnalyser !== 'undefined' && fxAnalyser) return fxAnalyser;
    }catch(e){}
    return ctx.destination;
  }
  function ensureGain(ctx){
    if (S.revGain && S.revGainCtx === ctx) return S.revGain;
    try{ if (S.revGain) S.revGain.disconnect(); }catch(e){}
    const g = ctx.createGain();
    g.gain.value = audio.muted ? 0 : (audio.volume != null ? audio.volume : 1);
    S.revGain = g;
    S.revGainCtx = ctx;
    return g;
  }
  function emitTimeUpdate(){
    try{ audio.dispatchEvent(new Event('timeupdate')); }catch(e){}
  }
  function refreshPlayIcon(){
    try{ if (typeof renderPlayState === 'function') renderPlayState(); }catch(e){}
  }

  // ---------- 正放倍速 ----------
  function applyForwardRate(){
    try{ audio.defaultPlaybackRate = S.speed; }catch(e){}
    try{ audio.playbackRate = S.speed; }catch(e){}
    try{ audio.preservesPitch = S.pitchKeep; audio.webkitPreservesPitch = S.pitchKeep; }catch(e){}
    if (!S.revActive) applyVideoRates();
  }
  function getTargetVideos(){
    const list = [];
    ['bgVideo', 'mvVideo', 'fxBgVideo'].forEach(function(id){ const v = document.getElementById(id); if (v) list.push(v); });
    try{ document.querySelectorAll('#fxStage video').forEach(function(v){ if (list.indexOf(v) < 0) list.push(v); }); }catch(e){}
    return list;
  }
  function applyVideoRates(){
    getTargetVideos().forEach(function(v){
      try{ v.playbackRate = S.speed; }catch(e){}
    });
  }
  getTargetVideos().forEach(function(v){
    v.addEventListener('loadedmetadata', function(){ if (!S.revActive) { try{ v.playbackRate = S.speed; }catch(e){} } });
  });

  // ---------- 倒放 PCM 解码与缓存 ----------
  function ensureReversedBuffer(){
    const url = audio.currentSrc || audio.src || '';
    if (S.revBuf && S.revBufUrl === url) return Promise.resolve(S.revBuf);
    if (S.decodePromise && S.decodeUrl === url) return S.decodePromise;
    const seq = ++S.decodeSeq;
    S.decodePromise = (async function(){
      if (!url) throw new Error('无音频地址');
      const resp = await fetch(url, { credentials: 'same-origin' });
      if (!resp.ok) throw new Error('音频获取失败 ' + resp.status);
      const ab = await resp.arrayBuffer();
      const ctx = targetCtx();
      if (!ctx) throw new Error('AudioContext 不可用');
      if (ctx.state === 'suspended'){ try{ await ctx.resume(); }catch(e){} }
      const buf = await ctx.decodeAudioData(ab);
      // 生成反转声道缓冲（新 ctx 采样率一致时可直接复用）
      const rev = ctx.createBuffer(buf.numberOfChannels, buf.length, buf.sampleRate);
      for (let ch = 0; ch < buf.numberOfChannels; ch++){
        const srcD = buf.getChannelData(ch);
        const dstD = rev.getChannelData(ch);
        const n = srcD.length;
        for (let i = 0; i < n; i++) dstD[i] = srcD[n - 1 - i];
      }
      if (seq !== S.decodeSeq || !S.revActive) throw new Error('已取消');
      S.revBuf = rev;
      S.revBufUrl = url;
      S.dur = rev.duration || S.dur || audio.duration || 0;
      return rev;
    })();
    S.decodeUrl = url;
    try {
      return S.decodePromise.then(function(b){ S.decodePromise = null; return b; }, function(err){ S.decodePromise = null; throw err; });
    } catch(e){
      S.decodePromise = null;
      throw e;
    }
  }

  function syncPosFromClock(){
    if (S.revActive && S.revPlaying && S.outCtx){
      const el = (S.outCtx.currentTime - S.anchorCtxT) * S.speed;
      S.pos = S.anchorPos - el;
    }
  }

  function stopRevSource(){
    S.decodeSeq++; // 使挂起的解码回调不再强起旧 source（ensure 里 seq 校验改由下方独立 gen 管）
    if (S.srcNode){
      try{ S.srcNode.onended = null; }catch(e){}
      try{ S.srcNode.stop(); }catch(e){}
      try{ S.srcNode.disconnect(); }catch(e){}
      S.srcNode = null;
    }
    S.revPlaying = false;
    if (S.tickTimer){ clearInterval(S.tickTimer); S.tickTimer = null; }
  }

  // stopRevSource 不递增 decodeSeq（解码需保持有效），单独用 srcGen 区分声源实例
  let srcGen = 0;
  let playOpSeq = 0;
  function stopSourceOnly(){
    playOpSeq++;
    srcGen++;
    if (S.srcNode){
      try{ S.srcNode.onended = null; }catch(e){}
      try{ S.srcNode.stop(); }catch(e){}
      try{ S.srcNode.disconnect(); }catch(e){}
      S.srcNode = null;
    }
    S.revPlaying = false;
    if (S.tickTimer){ clearInterval(S.tickTimer); S.tickTimer = null; }
  }

  function startReversePlayback(){
    if (!S.revActive) return Promise.resolve(false);
    const ctx = targetCtx();
    if (!ctx) return Promise.resolve(false);
    S.outCtx = ctx;
    if (ctx.state === 'suspended'){ try{ ctx.resume(); }catch(e){} }
    syncPosFromClock();
    stopSourceOnly();
    const op = playOpSeq;
    return ensureReversedBuffer().then(function(buf){
      if (op !== playOpSeq || !S.revActive) return false;
      const dur = buf.duration || S.dur;
      S.dur = dur;
      if (S.pos <= 0.04) S.pos = dur - 0.03;
      if (S.pos > dur - 0.02) S.pos = Math.max(0.05, dur - 0.05);
      const offsetInRev = Math.max(0, Math.min(buf.duration - 0.01, buf.duration - S.pos));
      const node = ctx.createBufferSource();
      node.buffer = buf;
      node.playbackRate.value = S.speed;
      const g = ensureGain(ctx);
      g.gain.setTargetAtTime(audio.muted ? 0 : audio.volume, ctx.currentTime, 0.02);
      node.connect(g);
      g.connect(outTargetNode(ctx));
      const myGen = srcGen;
      S.anchorPos = S.pos;
      S.anchorCtxT = ctx.currentTime;
      try{ getTargetVideos().forEach(function(v0){ if (v0) v0.__bmRevSeekAt = 0; }); }catch(e){} // 每次倒放起播清零 seek 节流，立即对齐主时钟
      S.srcNode = node;
      S.revPlaying = true;
      S.revShouldResume = true;
      clearTimeout(S.reloadGuardTimer);
      setTimeout(function(){ S.reloadingSrc = false; }, 250);
      node.onended = function(){
        if (myGen !== srcGen || !S.revActive || !S.revPlaying) return;
        // 非手动停止的自然结束（到达反转缓冲末尾，即歌曲开头）
        S.pos = 0;
        stopSourceOnly();
        S.pos = 0;
        emitTimeUpdate();
        try{ audio.dispatchEvent(new Event('pause')); }catch(e){}
        refreshPlayIcon();
        toastMsg('已倒放至歌曲开头', 2000);
      };
      node.start(0, offsetInRev);
      S.tickTimer = setInterval(revTick, 40);
      emitTimeUpdate();
      try{ audio.dispatchEvent(new Event('play')); }catch(e){}
      refreshPlayIcon();
      return true;
    }).catch(function(err){
      if (op !== playOpSeq || !S.revActive || String(err && err.message) === '已取消') return false;
      S.revPlaying = false;
      console.warn('[bmTempo] reverse prepare failed:', err);
      try{ window.__bmRevErr = String(err && (err.stack || err.message) || err); }catch(e){}
      toastMsg('倒放音频准备失败（跨域或解码限制），已切回正放', 3200);
      setReverse(false, true);
      return false;
    });
  }

  function revTick(){
    if (!S.revActive || !S.revPlaying || !S.outCtx) return;
    syncPosFromClock();
    if (S.revGain && S.outCtx){
      const wantG = audio.muted ? 0 : audio.volume;
      if (Math.abs(S.revGain.gain.value - wantG) > 0.015){
        try{ S.revGain.gain.setTargetAtTime(wantG, S.outCtx.currentTime, 0.03); }catch(e){}
      }
    }
    if (S.pos <= 0.02){
      stopSourceOnly();
      S.pos = 0;
      emitTimeUpdate();
      try{ audio.dispatchEvent(new Event('pause')); }catch(e){}
      refreshPlayIcon();
      toastMsg('已倒放至歌曲开头', 2000);
      return;
    }
    const now = performance.now();
    if (now - S.lastEmitT >= 75){ S.lastEmitT = now; emitTimeUpdate(); }
  }

  function pauseReverse(){
    if (S.reloadingSrc && S.pendingReload) return;
    syncPosFromClock();
    stopSourceOnly();
    emitTimeUpdate();
    try{ audio.dispatchEvent(new Event('pause')); }catch(e){}
    refreshPlayIcon();
  }

  function seekReverse(t){
    const dur = S.dur || audio.duration || 0;
    t = Number(t) || 0;
    t = Math.max(0, dur > 0 ? Math.min(dur - 0.03, t) : t);
    const shouldPlay = S.revShouldResume || S.revPlaying;
    stopSourceOnly();
    S.pos = t;
    S.anchorPos = t;
    S.revShouldResume = shouldPlay;
    if (shouldPlay){
      // 解码中或播放中 seek：以最新位置挂接起播，多次连拖自动收敛到最后位置
      startReversePlayback();
    } else {
      emitTimeUpdate();
    }
  }

  function setReverse(on, silent){
    on = !!on;
    if (on === S.reverse && on === S.revActive) { renderTempoUI(); return; }
    S.reverse = on;
    if (on){
      const curT = dCur.get.call(audio) || 0;
      const dur = audio.duration || 0;
      // 若当前在歌曲前 5 秒，直接从曲末开始倒放，避免刚点倒放 1 秒就到头
      S.pos = (curT < 5 && dur > 10) ? (dur - 0.1) : curT;
      S.dur = dur;
      S.loadedKey = (window.__bmMain && window.__bmMain.curKey) || '';
      S.revActive = true;
      S.revPlaying = false;
      S.revShouldResume = true;
      S.reloadingSrc = false;
      natPause();
      S.revBuf = null; S.revBufUrl = '';
      renderTempoUI();
      applyVideoReverseState();
      toastMsg('已进入倒放：歌声反转，歌词与画面同步倒序', silent ? 1 : 2600);
      startReversePlayback().then(function(ok){
        if (ok) toastMsg('倒放播放中 · ' + S.speed.toFixed(2) + 'x', 1800);
      });
    } else {
      S.decodeSeq++;
      S.reloadingSrc = false;
      S.revShouldResume = false;
      clearTimeout(S.reloadTimer); clearTimeout(S.reloadGuardTimer);
      syncPosFromClock();
      S.revActive = false;
      stopSourceOnly();
      S.revBuf = null; S.revBufUrl = '';
      applyForwardRate();
      const targetPos = Math.max(0, S.pos || 0);
      try{ dCur.set.call(audio, targetPos); }catch(e){}
      vPosMap = new WeakMap();
      getTargetVideos().forEach(function(v0){ if (v0) v0.__bmRevSeekAt = 0; });
      // 恢复视频正放
      getTargetVideos().forEach(function(v){
        try{ if (v.id === 'bgVideo' && v.getAttribute('src')) v.play().catch(function(){}); }catch(e){}
      });
      renderTempoUI();
      natPlay().catch(function(){});
      if (!silent) toastMsg('已切回正放 · ' + S.speed.toFixed(2) + 'x', 1800);
      emitTimeUpdate();
    }
    syncBarPos();
  }

  function setSpeed(r){
    r = Number(r);
    if (!isFinite(r)) return;
    r = Math.max(0.25, Math.min(3, Math.round(r * 100) / 100));
    if (S.revActive && S.revPlaying) syncPosFromClock();
    S.speed = r;
    try{ localStorage.setItem(LS_RATE, String(r)); }catch(e){}
    if (S.revActive){
      if (S.srcNode && S.revPlaying){
        try{ S.srcNode.playbackRate.setTargetAtTime(r, S.outCtx.currentTime, 0.04); }catch(e){}
        S.anchorPos = S.pos;
        S.anchorCtxT = S.outCtx.currentTime;
      }
    } else {
      applyForwardRate();
    }
    renderTempoUI();
  }

  // ---------- 视频倒放步进（与倒放音频共用同一 AudioContext 主时钟 S.pos，不再各自积分） ----------
  let vPosMap = new WeakMap();
  setInterval(function(){
    if (!S.revActive) return;
    // 直接读取音频倒放的真实主时钟位置 S.pos（由 S.outCtx.currentTime 推算），主线程卡顿后视频自动追上音频而不累积丢时
    try{ syncPosFromClock(); }catch(e){}
    const masterPos = Math.max(0, Number(S.pos) || 0);
    const av = (typeof window.__getAvOffset === 'function') ? (Number(window.__getAvOffset()) || 0) : 0;
    const vids = getTargetVideos();
    const now = performance.now();
    for (let i = 0; i < vids.length; i++){
      const v = vids[i];
      if (!v || !v.currentSrc || v.readyState < 1) continue;
      if (!v.paused){ try{ v.pause(); }catch(e){} }
      if (!S.revPlaying) continue;
      const d = v.duration;
      let target = masterPos + av;
      target = (isFinite(d) && d > 0.5) ? Math.max(0, Math.min(d - 0.05, target)) : Math.max(0, target);
      vPosMap.set(v, target);
      // 自适应防 seek 风暴：上一次 seek 未完成（v.seeking）或距上次下发 <120ms 时跳过；
      // HTML5 <video> 倒放只能 seek 到关键帧再解到目标帧，90ms 强 seek 会让解码器队列积压导致画面落后音频数秒。
      // 现在解码器空下来才下发下一帧目标，且目标永远取最新主时钟 S.pos，因此音画始终保持贴合。
      if (v.seeking || v.readyState < 2) continue;
      const lastS = v.__bmRevSeekAt || 0;
      if (now - lastS < 120) continue;
      if (Math.abs((v.currentTime || 0) - target) < 0.04 && now - lastS < 600) continue;
      v.__bmRevSeekAt = now;
      try{ v.currentTime = target; }catch(e){}
    }
  }, 60);
  // 阻止页面自身在倒放期间把背景/MV/全屏视频重新 play 成正放（补齐 fxBgVideo）
  ['bgVideo', 'mvVideo', 'fxBgVideo'].forEach(function(id){
    const v = document.getElementById(id);
    if (v) v.addEventListener('play', function(){ if (S.revActive){ try{ v.pause(); }catch(e){} } });
  });
  function applyVideoReverseState(){
    if (!S.revActive){ applyVideoRates(); return; }
    getTargetVideos().forEach(function(v){
      if (v && !v.paused){ try{ v.pause(); }catch(e){} }
      if (v) v.__bmRevSeekAt = 0;
      try{ v.playbackRate = S.speed; }catch(e){}
    });
  }

  // ---------- 接管 audio 实例级时间/播放接口（正放时完全透传原生行为） ----------
  Object.defineProperty(audio, 'currentTime', {
    configurable: true,
    get: function(){ return S.revActive ? Math.max(0, S.pos) : dCur.get.call(audio); },
    set: function(v){ if (S.revActive) seekReverse(v); else { try{ dCur.set.call(audio, v); }catch(e){} } }
  });
  Object.defineProperty(audio, 'paused', {
    configurable: true,
    get: function(){ return S.revActive ? !S.revPlaying : dPaused.get.call(audio); }
  });
  Object.defineProperty(audio, 'ended', {
    configurable: true,
    get: function(){ return S.revActive ? (!S.revPlaying && S.pos <= 0.03) : dEnded.get.call(audio); }
  });
  audio.play = function(){
    if (S.revActive){ S.revShouldResume = true; return startReversePlayback().then(function(){ return undefined; }); }
    applyForwardRate();
    return natPlay();
  };
  audio.pause = function(){
    if (S.revActive){ pauseReverse(); return; }
    return natPause();
  };

  // 切歌 / 切原唱伴奏 / 改清晰度导致 audio 重新 load 时，自动为新音源重备倒放并保持位置或从曲末起
  audio.addEventListener('loadstart', function(){
    if (!S.revActive) return;
    S.decodeSeq++;
    const keepPos = S.pos;
    const oldKey = S.loadedKey;
    S.reloadingSrc = true;
    stopSourceOnly();
    S.revBuf = null; S.revBufUrl = '';
    S.decodePromise = null;
    S.pendingReload = { pos: keepPos, oldKey: oldKey };
    clearTimeout(S.reloadTimer);
    clearTimeout(S.reloadGuardTimer);
    S.reloadGuardTimer = setTimeout(function(){ S.reloadingSrc = false; }, 12000);
  });
  audio.addEventListener('loadedmetadata', function(){
    if (!S.revActive){ applyForwardRate(); return; }
    const newKey = (window.__bmMain && window.__bmMain.curKey) || '';
    S.dur = audio.duration || S.dur;
    S.loadedKey = newKey;
    const pr = S.pendingReload;
    S.pendingReload = null;
    if (pr && pr.oldKey && pr.oldKey !== newKey){
      // 切了新歌：从曲末往回倒放（留 2s 余量避免时长四舍五入立刻触底）
      S.pos = Math.max(0, S.dur - 2);
    } else if (pr){
      S.pos = Math.max(0, Math.min((S.dur || pr.pos) - 0.1, pr.pos));
    }
    clearTimeout(S.reloadTimer);
    S.reloadTimer = setTimeout(function(){
      if (!S.revActive) return;
      if (!S.revShouldResume){ S.reloadingSrc = false; return; }
      startReversePlayback().then(function(){
        setTimeout(function(){ S.reloadingSrc = false; }, 300);
      }, function(){ S.reloadingSrc = false; });
    }, 220);
  });
  audio.addEventListener('volumechange', function(){
    if (S.revGain && S.outCtx){
      try{ S.revGain.gain.setTargetAtTime(audio.muted ? 0 : audio.volume, S.outCtx.currentTime, 0.03); }catch(e){}
    }
  });
  audio.addEventListener('ratechange', function(){
    if (!S.revActive) applyForwardRate();
  });

  // ---------- UI 事件与渲染 ----------
  document.getElementById('tpDirFwd').addEventListener('click', function(){ setReverse(false); });
  document.getElementById('tpDirRev').addEventListener('click', function(){ setReverse(true); });
  document.getElementById('tpChips').addEventListener('click', function(e){
    const b = e.target.closest('.tp-chip');
    if (b) setSpeed(Number(b.getAttribute('data-rate')));
  });
  const rng = document.getElementById('tempoRange');
  rng.addEventListener('input', function(){ setSpeed(Number(rng.value)); });
  document.getElementById('btnTempoPitch').addEventListener('click', function(){
    S.pitchKeep = !S.pitchKeep;
    try{ localStorage.setItem(LS_PITCH, S.pitchKeep ? '1' : '0'); }catch(e){}
    applyForwardRate();
    renderTempoUI();
    toastMsg(S.pitchKeep ? '已开启保调：正放变速不变音调' : '已关闭保调：变速将同时改变音调', 2000);
  });
  document.getElementById('btnTempoReset').addEventListener('click', function(){
    S.pitchKeep = true;
    try{ localStorage.setItem(LS_PITCH, '1'); }catch(e){}
    applyForwardRate();
    setSpeed(1);
    if (S.reverse) setReverse(false);
  });
  document.getElementById('btnTempoClose').addEventListener('click', function(){
    S.barOpen = false;
    renderTempoUI();
    syncBarPos();
    try{ window.dispatchEvent(new Event('resize')); }catch(e){}
  });
  pill.addEventListener('click', function(){
    S.barOpen = true;
    renderTempoUI();
    syncBarPos();
    try{ window.dispatchEvent(new Event('resize')); }catch(e){}
  });

  function renderTempoUI(){
    document.getElementById('tpDirFwd').classList.toggle('on-fwd', !S.reverse);
    document.getElementById('tpDirRev').classList.toggle('on-rev', S.reverse);
    const chips = bar.querySelectorAll('.tp-chip');
    chips.forEach(function(c){
      const r = Number(c.getAttribute('data-rate'));
      c.classList.toggle('on', Math.abs(r - S.speed) < 0.005);
    });
    if (document.activeElement !== rng) rng.value = S.speed;
    document.getElementById('tempoNum').textContent = S.speed.toFixed(2) + 'x';
    document.getElementById('btnTempoPitch').classList.toggle('on', S.pitchKeep);
    document.getElementById('btnTempoPitch').textContent = S.pitchKeep ? '保调' : '变调';
    bar.classList.toggle('hidden', !S.barOpen);
    pill.classList.toggle('show', false);   // 不显示底部悬浮胶囊，统一由顶栏倍速按钮开启
    pill.classList.toggle('rev', S.reverse);
    pill.textContent = (S.reverse ? '↺ 倒放 ' : '⚡ ') + S.speed.toFixed(2) + 'x';
    if (btnTop){
      btnTop.classList.toggle('on', S.speed !== 1 || S.reverse);
      const lbl = btnTop.querySelector('.btn-label');
      if (lbl) lbl.textContent = S.reverse ? ('倒放' + S.speed.toFixed(2).replace(/0$/, '') + 'x') : (S.speed !== 1 ? S.speed.toFixed(2).replace(/0$/, '') + 'x' : '倍速');
    }
    syncBarPos();
  }

  function syncBarPos(){
    try{ if (bar && bar.classList.contains('pm-hover-mode')) return; }catch(e0){}
    try{
      const pb = document.querySelector('.playerbar');
      const vh = window.innerHeight;
      const pbTop = pb ? pb.getBoundingClientRect().top : (vh - 96);
      const gapBottom = Math.max(0, vh - pbTop + 2);
      bar.style.bottom = gapBottom + 'px';
      pill.style.bottom = gapBottom + 'px';
      // 水平居中到舞台中心（桌面），移动端居中视口
      const st = document.getElementById('stage');
      let cx = window.innerWidth / 2;
      if (st && window.innerWidth > 820){ const r = st.getBoundingClientRect(); cx = r.left + r.width / 2; }
      bar.style.left = cx + 'px';
      pill.style.left = cx + 'px';
      const h = S.barOpen ? bar.getBoundingClientRect().height : 24;
      const reserve = 0;   // 倍速条悬浮在底栏上方，不占布局预留高度，消除侧栏下方露底缝隙
      if (Math.abs((window.__bmTempoReserve || 0) - reserve) > 1){
        window.__bmTempoReserve = reserve;
      }
    }catch(e){}
  }

  // 初始化应用保存的正放速度
  applyForwardRate();
  renderTempoUI();
  syncBarPos();
  setInterval(syncBarPos, 450);
  window.addEventListener('resize', syncBarPos);

  // 调试与自动化验证接口
  window.__bmTempo = {
    setSpeed: setSpeed,
    setReverse: setReverse,
    getState: function(){
      if (S.revActive && S.revPlaying && S.outCtx) syncPosFromClock();
      return {
        speed: S.speed, reverse: S.reverse, revActive: S.revActive, revPlaying: S.revPlaying,
        pos: S.revActive ? S.pos : dCur.get.call(audio),
        audioNativeTime: dCur.get.call(audio), audioPausedNative: dPaused.get.call(audio),
        audioPausedReported: audio.paused, dur: S.dur || audio.duration || 0,
        hasBuf: !!S.revBuf, bufDur: S.revBuf ? S.revBuf.duration : 0,
        barOpen: S.barOpen, reserve: window.__bmTempoReserve
      };
    }
  };
})();
