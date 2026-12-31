
/* W51-STAGEAVOID · 画面优先的自动舞台决策（自包含 IIFE，幂等 window.__bmStageAvoid）
   目标：先判断画面本身是否已有歌词/律动/美术是否已足够 —— 够就不叠加；素或加了更好看才加；曲风只作辅助（决定要加后挑舞台/强度）；叠加时自动避让。
   低成本：不常驻 rAF/定时器；每首仅 1 次轻量抽帧（最多 4 帧 × 64×36 离屏 canvas，<2ms/帧），失败（跨域/无画面）自动降级为只用既有检测特征。 */
(function(){
  if (window.__bmStageAvoid && window.__bmStageAvoid.version) return;
  'use strict';
  var VERSION = 'stage-avoid-1.0.0';
  var LS_KEY = 'bm_stageauto_avoid_v1';
  var PROBE = { W: 64, H: 36, samples: 4, gapMs: 240, retryMs: 900, maxRetries: 4, maxKeys: 12 };
  var DEFAULTS = { enabled: true, forceEnhance: false, sensitivity: 0.5, probe: true, allowLLM: false, voteWindow: 5, voteNeed: 3, minHoldMs: 1600 };

  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function r2(v){ return Math.round(num(v, 0) * 100) / 100; }
  function r3(v){ return Math.round(num(v, 0) * 1000) / 1000; }
  function norm(v, a, b){ if (!(b > a)) return 0; return clamp((num(v, a) - a) / (b - a), 0, 1); }
  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return null; } }
  function byId(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  var _nowFn = null;
  function tnow(){ try{ return _nowFn ? Number(_nowFn()) : Date.now(); }catch(e){ return Date.now(); } }

  var ZONE_ZH = { bottom: '底部', top: '顶部', middle: '中部', left: '左侧', right: '右侧' };
  var EMB_ZH = { disc: '唱片/CD', square_cover: '方形封面', visualizer: '频谱/律动', person: '人物', avatar: '头像' };
  var GRADE_ZH = { plain: '素', mid: '中等', rich: '丰富' };
  /* 抽帧文本带（艺术字/书法/描边/竖排）对应的归一化区域框 */
  var TEXT_BANDS = {
    bottom: { x: 0.08, y: 0.72, w: 0.84, h: 0.25 },
    top: { x: 0.08, y: 0.02, w: 0.84, h: 0.16 },
    middle: { x: 0.10, y: 0.36, w: 0.80, h: 0.30 },
    left: { x: 0.00, y: 0.10, w: 0.22, h: 0.80 },
    right: { x: 0.78, y: 0.10, w: 0.22, h: 0.80 }
  };

  /* ===================== 配置（LS bm_stageauto_avoid_v1，默认开；总开关/始终增强/灵敏度/抽帧/allowLLM） ===================== */
  function sanitizeCfg(raw){
    var d = {};
    for (var k in DEFAULTS){ if (DEFAULTS.hasOwnProperty(k)) d[k] = DEFAULTS[k]; }
    if (raw && typeof raw === 'object'){
      if (typeof raw.enabled === 'boolean') d.enabled = raw.enabled;
      if (typeof raw.forceEnhance === 'boolean') d.forceEnhance = raw.forceEnhance;
      if (typeof raw.probe === 'boolean') d.probe = raw.probe;
      if (typeof raw.allowLLM === 'boolean') d.allowLLM = raw.allowLLM;
      if (raw.sensitivity != null && isFinite(Number(raw.sensitivity))) d.sensitivity = clamp(Number(raw.sensitivity), 0, 1);
      if (raw.voteWindow != null && isFinite(Number(raw.voteWindow))) d.voteWindow = clamp(Math.round(Number(raw.voteWindow)), 3, 9);
      if (raw.voteNeed != null && isFinite(Number(raw.voteNeed))) d.voteNeed = clamp(Math.round(Number(raw.voteNeed)), 2, 9);
      if (raw.minHoldMs != null && isFinite(Number(raw.minHoldMs))) d.minHoldMs = clamp(Math.round(Number(raw.minHoldMs)), 0, 20000);
      if (d.voteNeed > d.voteWindow) d.voteNeed = d.voteWindow;
    }
    return d;
  }
  function loadCfg(){
    var raw = null;
    try{ raw = JSON.parse(localStorage.getItem(LS_KEY) || 'null'); }catch(e){ raw = null; }
    return sanitizeCfg(raw);
  }
  function saveCfg(c){
    try{
      localStorage.setItem(LS_KEY, JSON.stringify({
        enabled: !!c.enabled, forceEnhance: !!c.forceEnhance, sensitivity: num(c.sensitivity, 0.5), probe: !!c.probe,
        allowLLM: !!c.allowLLM, voteWindow: num(c.voteWindow, 5), voteNeed: num(c.voteNeed, 3), minHoldMs: num(c.minHoldMs, 1600),
        v: VERSION, at: Date.now()
      }));
    }catch(e){}
    return c;
  }

  /* ===================== 单帧像素统计（纯函数，供真抽帧与离线单测共用） =====================
     输入 RGBA 像素（64×36 降采样）；输出亮度均值/方差、饱和度、色差、全图与五条带（下/上/中/左/右）的归一化边缘强度。 */
  function statsOfPixels(data, w, h){
    w = Math.max(2, Math.round(num(w, 0))); h = Math.max(2, Math.round(num(h, 0)));
    var n = w * h;
    if (!data || data.length < n * 4) return null;
    var L = new Float32Array(n);
    var sumL = 0, sumSat = 0, sumChroma = 0, cnt = 0;
    for (var i = 0; i < n; i++){
      var r = data[i * 4], g = data[i * 4 + 1], b = data[i * 4 + 2];
      var l = 0.299 * r + 0.587 * g + 0.114 * b;
      L[i] = l; sumL += l;
      var mx = r > g ? (r > b ? r : b) : (g > b ? g : b);
      var mn = r < g ? (r < b ? r : b) : (g < b ? g : b);
      var ch = mx - mn;
      sumChroma += ch;
      if (mx > 8) sumSat += ch / mx;
      cnt++;
    }
    var lumaMean = sumL / n;
    var vsum = 0;
    for (var j = 0; j < n; j++){ var dl = L[j] - lumaMean; vsum += dl * dl; }
    var lumaStd = Math.sqrt(vsum / n);
    var satMean = sumSat / Math.max(1, cnt);
    var colorVar = sumChroma / Math.max(1, cnt) / 255;
    var yB0 = Math.floor(h * 0.72), yT1 = Math.max(1, Math.floor(h * 0.18) + 1);
    var yM0 = Math.floor(h * 0.34), yM1 = Math.max(yM0 + 1, Math.floor(h * 0.66));
    var xL1 = Math.max(1, Math.floor(w * 0.22) + 1), xR0 = Math.floor(w * 0.78);
    var aAll = 0, cAll = 0, aB = 0, cB = 0, aT = 0, cT = 0, aM = 0, cM = 0, aL = 0, cL = 0, aR = 0, cR = 0;
    for (var y = 0; y < h; y++){
      for (var x = 0; x < w; x++){
        var k = y * w + x;
        var gx = (x + 1 < w) ? Math.abs(L[k + 1] - L[k]) : 0;
        var gy = (y + 1 < h) ? Math.abs(L[k + w] - L[k]) : 0;
        var gr = (gx + gy) * 0.5;
        aAll += gr; cAll++;
        if (y >= yB0){ aB += gr; cB++; }
        if (y < yT1){ aT += gr; cT++; }
        if (y >= yM0 && y < yM1){ aM += gr; cM++; }
        if (x < xL1){ aL += gr; cL++; }
        if (x >= xR0){ aR += gr; cR++; }
      }
    }
    var lq = new Uint8Array(n);
    for (var q = 0; q < n; q++) lq[q] = Math.max(0, Math.min(255, Math.round(L[q])));
    return {
      w: w, h: h, lumaMean: r2(lumaMean), lumaStd: r2(lumaStd), satMean: r3(satMean), colorVar: r3(colorVar),
      edgeAll: r3(aAll / Math.max(1, cAll) / 255), edgeBottom: r3(aB / Math.max(1, cB) / 255), edgeTop: r3(aT / Math.max(1, cT) / 255),
      edgeMid: r3(aM / Math.max(1, cM) / 255), edgeLeft: r3(aL / Math.max(1, cL) / 255), edgeRight: r3(aR / Math.max(1, cR) / 255),
      luma: lq
    };
  }

  /* ===================== 多帧聚合（纯函数）：动态（律动/转场/高饱和）、画面丰富度（busy）、艺术字幕带 ===================== */
  function aggregateFrames(frames, opts){
    opts = opts || {};
    var fs = [];
    for (var i = 0; i < (frames || []).length; i++){ if (frames[i] && isFinite(Number(frames[i].lumaMean))) fs.push(frames[i]); }
    if (!fs.length) return { v: VERSION, available: false, frames: 0, failed: true };
    var keys = ['lumaMean', 'lumaStd', 'satMean', 'colorVar', 'edgeAll', 'edgeBottom', 'edgeTop', 'edgeMid', 'edgeLeft', 'edgeRight'];
    var avg = {};
    for (var ki = 0; ki < keys.length; ki++){
      var s = 0; for (var fi = 0; fi < fs.length; fi++) s += num(fs[fi][keys[ki]], 0);
      avg[keys[ki]] = s / fs.length;
    }
    var motion = null, cutRate = 0;
    if (fs.length >= 2){
      var msum = 0, pairs = 0, cuts = 0;
      for (var a = 1; a < fs.length; a++){
        var p0 = fs[a - 1].luma, p1 = fs[a].luma;
        if (p0 && p1 && p0.length === p1.length && p0.length > 0){
          var d = 0; for (var q = 0; q < p0.length; q++) d += Math.abs(p1[q] - p0[q]);
          var dm = d / p0.length / 255;
          msum += dm; pairs++; if (dm > 0.20) cuts++;
        }
      }
      if (pairs > 0){ motion = msum / pairs; cutRate = cuts / pairs; }
    }
    var sens = clamp(num(opts.sensitivity, 0.5), 0, 1);
    var thr = clamp(0.085 - 0.065 * sens, 0.02, 0.09);
    var bands = [
      { zone: 'bottom', v: avg.edgeBottom, vert: false },
      { zone: 'top', v: avg.edgeTop, vert: false },
      { zone: 'middle', v: avg.edgeMid, vert: false },
      { zone: 'left', v: avg.edgeLeft, vert: true },
      { zone: 'right', v: avg.edgeRight, vert: true }
    ];
    var bestBand = null;
    for (var bi = 0; bi < bands.length; bi++){
      var bd = bands[bi];
      var keyE = bd.zone === 'middle' ? 'edgeMid' : ('edge' + bd.zone.charAt(0).toUpperCase() + bd.zone.slice(1));
      var bthr = bd.vert ? thr * 1.2 : thr;
      var persist = 0;
      for (var fj = 0; fj < fs.length; fj++){ if (num(fs[fj][keyE], 0) >= bthr) persist++; }
      persist = fs.length ? persist / fs.length : 0;
      var ratio = bd.v / (avg.edgeAll + 0.006);
      var minRatio = bd.vert ? 1.35 : 1.12;
      var cand = (persist >= 0.6 && bd.v >= bthr && ratio >= minRatio);
      var conf = cand ? clamp(0.50 + 0.22 * norm(bd.v, bthr, bthr + 0.07) + 0.14 * norm(ratio, 1.1, 1.9), 0, 0.86) : 0;
      if (cand && (!bestBand || conf > bestBand.conf)) bestBand = { found: true, zone: bd.zone, conf: r2(conf), edge: r3(bd.v), persist: r2(persist), ratio: r2(ratio), vertical: !!bd.vert, thr: r3(bthr) };
    }
    var bandText = bestBand || { found: false, zone: 'bottom', conf: 0, edge: 0, persist: 0, ratio: 0, vertical: false, thr: r3(thr) };
    var sat01 = norm(avg.satMean, 0.16, 0.55), cv01 = norm(avg.colorVar, 0.10, 0.42);
    var mot01 = (motion == null) ? null : norm(motion, 0.018, 0.11);
    var dynamicScore = (mot01 == null) ? clamp(0.30 * sat01 + 0.20 * cv01, 0, 0.5) : clamp(0.50 * mot01 + 0.30 * sat01 + 0.20 * cv01, 0, 1);
    var busyScore = clamp(0.38 * norm(avg.edgeAll, 0.030, 0.105) + 0.22 * norm(avg.lumaStd / 255, 0.11, 0.30) + 0.22 * sat01 + 0.18 * (mot01 == null ? 0 : mot01), 0, 1);
    return {
      v: VERSION, available: true, failed: false, frames: fs.length, at: Date.now(), w: fs[0].w || 0, h: fs[0].h || 0,
      lumaMean: r2(avg.lumaMean), lumaStd: r2(avg.lumaStd), satMean: r3(avg.satMean), colorVar: r3(avg.colorVar),
      edgeAll: r3(avg.edgeAll), edgeBottom: r3(avg.edgeBottom), edgeTop: r3(avg.edgeTop), edgeMid: r3(avg.edgeMid), edgeLeft: r3(avg.edgeLeft), edgeRight: r3(avg.edgeRight),
      motion: motion == null ? null : r3(motion), cutRate: r2(cutRate),
      dynamicScore: r3(dynamicScore), busyScore: r3(busyScore),
      bandText: bandText, textBox: bandText.found && TEXT_BANDS[bandText.zone] ? clone(TEXT_BANDS[bandText.zone]) : null,
      sensitivity: sens, thr: r3(thr)
    };
  }

  /* ===================== 原始丰度评估（纯函数）：已有歌词 / 已有律动 / 是否花 / rich|mid|plain ===================== */
  function evalRaw(inp){
    inp = inp || {};
    var fs = inp.fs || {};
    var wp = String(inp.wp || '');
    var title = String(inp.title || '');
    var pr = (inp.probe && inp.probe.available) ? inp.probe : null;
    var probeStatus = inp.probeStatus || (pr ? 'ready' : 'pending');
    var hs = !!(fs.hasSub && num(fs.subConf, 0) >= 0.5);
    var hsConf = hs ? clamp(num(fs.subConf, 0), 0, 1) : 0;
    var hsZone = String(fs.zone || 'bottom');
    var embFound = !!fs.embFound;
    var embKind = embFound ? String(fs.embKind || 'none') : 'none';
    var embConf = embFound ? clamp(num(fs.embConf, 0), 0, 1) : 0;
    var embHard = embFound && embConf >= 0.55 && (embKind === 'disc' || embKind === 'square_cover' || embKind === 'visualizer');
    var embPerson = embFound && embConf >= 0.55 && (embKind === 'person' || embKind === 'avatar');
    var lowRes = !!inp.lowRes || (num(inp.videoW, 0) > 0 && num(inp.videoH, 0) > 0 && (num(inp.videoW, 0) < 480 || num(inp.videoH, 0) < 360));
    var vertical = inp.vertical != null ? !!inp.vertical : (num(inp.aspect, 16 / 9) < 1.05);
    var pm = String(inp.pm || 'normal');
    var quietMode = (pm === 'wallpaper' || pm === 'karaoke_hardsub') || !!inp.screensaver;
    var ktv = (pm === 'ktv');
    var hard = {
      embed: embHard || wp === 'embedded_disc' || wp === 'embedded_square' || wp === 'embedded_visualizer',
      low: lowRes || wp === 'lowfi',
      vertical: vertical,
      quietMode: quietMode,
      ktv: ktv,
      motionOff: !!inp.motionOff
    };
    var hardNone = !!(hard.embed || hard.low || hard.quietMode);

    /* 已有歌词：硬字幕（已有检测）优先；否则用抽帧「艺术字/书法/描边/竖排带」补漏（R5） */
    var hasLyrics = hs, lyricConf = hsConf, lyricSource = hs ? 'hardsub' : 'none', lyricZone = hs ? hsZone : 'bottom', lyricBox = null;
    if (pr && pr.bandText && pr.bandText.found){
      var bc = clamp(num(pr.bandText.conf, 0), 0, 1);
      if (!hs || (hsConf < 0.62 && bc >= 0.52 && bc > hsConf)){
        hasLyrics = true; lyricSource = 'art-text'; lyricZone = pr.bandText.zone || 'bottom';
        lyricConf = Math.max(lyricConf, bc);
        lyricBox = (pr.textBox ? clone(pr.textBox) : (TEXT_BANDS[lyricZone] ? clone(TEXT_BANDS[lyricZone]) : null));
      }
    }
    /* 已有律动：内嵌频谱，或抽帧动态/高饱和（含转场/快切） */
    var rhythmScore = 0, rhythmSource = 'none';
    if (embHard && embKind === 'visualizer'){ rhythmScore = 0.62 + 0.33 * norm(embConf, 0.55, 0.95); rhythmSource = 'visualizer'; }
    var dyn = pr ? clamp(num(pr.dynamicScore, 0), 0, 1) : 0;
    if (pr && dyn > rhythmScore){ rhythmScore = dyn; rhythmSource = (dyn >= 0.55) ? 'visual-dynamic' : 'none'; }
    var hasRhythm = rhythmScore >= 0.55 || (embHard && embKind === 'visualizer');
    if (rhythmSource === 'visual-dynamic' && !hasRhythm) rhythmSource = 'none';
    var busyScore = pr ? clamp(num(pr.busyScore, 0), 0, 1) : 0;
    var busy = !!pr && busyScore >= 0.55;

    /* 丰度评分 0..1：内嵌硬元素 .25 / 人物 .08 / 歌词 .30·conf / 画面动态与丰富 .55（busy .30 + 动态 .25）/ GMV 标题 .04 */
    var score = 0;
    if (embHard) score += 0.25;
    else if (embPerson) score += 0.08;
    if (hasLyrics) score += 0.30 * clamp(lyricConf, 0, 1);
    if (pr) score += 0.30 * busyScore + 0.25 * dyn;
    if (/(GMV|AMV|MAD|混剪|卡点|高燃|燃向|踩点)/i.test(title)) score += 0.04;
    score = clamp(score, 0, 1);
    var grade = (score >= 0.55 || (busy && hasRhythm)) ? 'rich' : ((score <= 0.26) ? 'plain' : 'mid');
    return {
      v: VERSION, key: String(inp.key || ''), title: title, wp: wp, probeStatus: probeStatus,
      richness: grade, richnessScore: r3(score),
      hasLyrics: hasLyrics, lyricConf: r2(lyricConf), lyricSource: lyricSource, lyricZone: lyricZone, lyricBox: lyricBox,
      hasRhythm: hasRhythm, rhythmScore: r3(rhythmScore), rhythmSource: rhythmSource,
      busy: busy, busyScore: r2(busyScore), dynamicScore: r2(dyn),
      hasEmbedded: embHard ? embKind : (embPerson ? (embKind || 'person') : 'none'), embHard: embHard, embPerson: embPerson,
      probeAvailable: !!pr, hard: hard, hardNone: hardNone
    };
  }

  /* ===================== 动作决策（纯函数）：none=不叠加 / light=轻量增强 / full=增强 ===================== */
  function decideAction(raw, cfg){
    raw = raw || {};
    cfg = (cfg && typeof cfg === 'object') ? cfg : loadCfg();
    var hard = raw.hard || {};
    if (raw.hardNone){
      var why = hard.embed ? 'hard-embed' : (hard.low ? 'hard-lowres' : 'hard-playmode');
      return { action: 'none', actionReason: why };
    }
    if (cfg.forceEnhance) return { action: 'full', actionReason: 'force-enhance' };
    if (hard.ktv){
      if (raw.richness === 'rich' || raw.hasLyrics || raw.busy || raw.hasRhythm) return { action: 'light', actionReason: 'ktv-rich-or-lyrics' };
      return { action: 'full', actionReason: 'ktv-plain' };
    }
    if (raw.richness === 'rich') return { action: 'none', actionReason: 'rich' };
    if (raw.hasLyrics && (raw.hasRhythm || raw.busy)) return { action: 'none', actionReason: raw.hasRhythm ? 'lyrics+rhythm' : 'lyrics+busy' };
    if (raw.hasRhythm && raw.busy) return { action: 'none', actionReason: 'rhythm+busy' };
    if (raw.richness === 'plain' && !raw.hasLyrics && !raw.hasRhythm) return { action: 'full', actionReason: 'plain' };
    return { action: 'light', actionReason: 'mid' };
  }

  /* ===================== 多帧/多次投票 + 滞回：同一曲稳定，切歌/换场景重置；新抽帧落地一次直接采纳 ===================== */
  var VS = {}, VORDER = [];
  function voteState(key){
    var st = VS[key];
    if (!st){
      st = VS[key] = { key: key, votes: [], stable: '', stableAt: 0, probeSettled: false, lyricSticky: false, lyricMiss: 0, flips: 0 };
      VORDER.push(key);
      while (VORDER.length > 10){ var old = VORDER.shift(); if (old !== key) delete VS[old]; }
    }
    return st;
  }
  function vote(key, raw, opts){
    opts = opts || {};
    var cfg = opts.cfg || loadCfg();
    var st = voteState(String(key || ''));
    var t = tnow();
    var g = raw.richness;
    var probeJustSettled = false;
    if (raw.probeAvailable && !st.probeSettled){ st.probeSettled = true; probeJustSettled = true; }
    var changed = false, pending = false, count = 0;
    var win = Math.max(3, Math.round(num(cfg.voteWindow, 5)));
    var need = Math.min(win, Math.max(2, Math.round(num(cfg.voteNeed, 3))));
    if (!st.stable || probeJustSettled){
      st.stable = g; st.stableAt = t; st.votes = [g]; changed = true;
    } else if (g === st.stable){
      st.votes.push(g); while (st.votes.length > win) st.votes.shift();
    } else {
      st.votes.push(g); while (st.votes.length > win) st.votes.shift();
      for (var i = 0; i < st.votes.length; i++){ if (st.votes[i] === g) count++; }
      var holdMs = (opts.minHoldMs != null) ? num(opts.minHoldMs, 0) : num(cfg.minHoldMs, 1600);
      var holdOk = (opts.ignoreHold === true) || ((t - st.stableAt) >= holdMs);
      if (count >= need && holdOk){ st.stable = g; st.stableAt = t; st.votes = [g]; st.flips++; changed = true; count = 1; }
      else pending = true;
    }
    /* 歌词滞回：一次漏检不立刻关（连续 2 次才清） */
    if (raw.hasLyrics){ st.lyricSticky = true; st.lyricMiss = 0; }
    else { st.lyricMiss = (st.lyricMiss || 0) + 1; if (st.lyricMiss >= 2) st.lyricSticky = false; }
    return { stable: st.stable, changed: changed, pending: pending, votes: st.votes.slice(), count: count, flips: st.flips, lyricSticky: st.lyricSticky, probeSettled: st.probeSettled };
  }

  var probeByKey = {}, probeOrder = [];
  var probing = { key: '', session: 0, timer: 0 };
  var last = null;

  function setProbeRec(key, rec){
    if (!key || !rec) return;
    probeByKey[key] = rec;
    var idx = probeOrder.indexOf(key);
    if (idx >= 0) probeOrder.splice(idx, 1);
    probeOrder.push(key);
    while (probeOrder.length > PROBE.maxKeys){ var old = probeOrder.shift(); if (old !== key) delete probeByKey[old]; }
  }
  function stopProbeTimer(){ if (probing.timer){ try{ clearTimeout(probing.timer); }catch(e){} probing.timer = 0; } }
  function pickProbeVideo(){
    try{
      var ids = ['fxBgVideo', 'mvVideo', 'bgVideo'], fallback = null;
      for (var i = 0; i < ids.length; i++){
        var v = byId(ids[i]);
        if (!v || !(v.readyState >= 2) || !(v.videoWidth > 0) || !(v.videoHeight > 0)) continue;
        if (!fallback) fallback = v;
        if (!v.paused && !v.ended && v.currentTime > 0) return v;
      }
      return fallback;
    }catch(e){ return null; }
  }
  function currentMainKey(){
    try{ return String((window.__bmMain && window.__bmMain.curKey) || ''); }catch(e){ return ''; }
  }
  var _probeCanvas = null;
  function sampleVideoFrame(v){
    try{
      if (!_probeCanvas){ _probeCanvas = document.createElement('canvas'); _probeCanvas.width = PROBE.W; _probeCanvas.height = PROBE.H; }
      var ctx = _probeCanvas.getContext('2d', { willReadFrequently: true });
      if (!ctx) return null;
      ctx.drawImage(v, 0, 0, PROBE.W, PROBE.H);
      var img = ctx.getImageData(0, 0, PROBE.W, PROBE.H);
      if (!img || !img.data) return null;
      return statsOfPixels(img.data, PROBE.W, PROBE.H);
    }catch(e){ return null; }
  }
  function reapplyCurrent(){
    try{
      if (window.__bmStageAuto && typeof window.__bmStageAuto.reapply === 'function' && window.__bmStageAuto.get && !window.__bmStageAuto.get().manualPreset) window.__bmStageAuto.reapply();
    }catch(e){}
  }
  /* 轻量抽帧：每首最多 4 帧（间隔 240ms，只在播放中；暂停则单帧）；无画面/跨域 tainted/隐藏页自动降级；有界重试 4 次 */
  function ensureProbe(scene){
    try{
      var cfg = loadCfg();
      if (!cfg.enabled || cfg.probe === false) return false;
      if (typeof document === 'undefined') return false;
      var key = String((scene && scene.key) || '');
      if (!key || !scene || scene.hasVideo === false) return false;
      var rec = probeByKey[key];
      if (rec && (rec.available || rec.failed)) return false;
      if (probing.key === key) return false;
      if (document.hidden) return false;
      var v = pickProbeVideo();
      if (!v){
        var tries = (rec && rec.waitTries) || 0;
        if (tries >= PROBE.maxRetries){
          setProbeRec(key, { v: VERSION, available: false, failed: true, status: 'unavailable', frames: 0, at: Date.now() });
          reapplyCurrent();
          return false;
        }
        setProbeRec(key, { v: VERSION, available: false, status: 'wait', waitTries: tries + 1, frames: 0, at: Date.now() });
        probing.key = key; probing.session++;
        var sid0 = probing.session;
        stopProbeTimer();
        probing.timer = setTimeout(function(){
          probing.timer = 0;
          if (probing.session !== sid0) return;
          probing.key = '';
          var k2 = currentMainKey() || key;
          try{ ensureProbe(Object.assign({}, scene, { key: k2 })); }catch(e){}
        }, PROBE.retryMs);
        return false;
      }
      probing.key = key; probing.session++;
      var sid = probing.session, frames = [], n = PROBE.samples;
      stopProbeTimer();
      function finish(){
        if (probing.session !== sid) return;
        probing.key = '';
        if (!frames.length){
          setProbeRec(key, { v: VERSION, available: false, failed: true, status: 'unavailable', frames: 0, at: Date.now() });
          reapplyCurrent();
          return;
        }
        var sum = aggregateFrames(frames, { sensitivity: cfg.sensitivity });
        sum.key = key; sum.sampledAt = Date.now(); sum.failed = false;
        setProbeRec(key, sum);
        reapplyCurrent();
      }
      function step(){
        if (probing.session !== sid) return;
        var mk = currentMainKey();
        if (mk && mk !== key){ probing.session++; probing.key = ''; probing.timer = 0; return; }
        var st = sampleVideoFrame(v);
        if (st) frames.push(st);
        if (!st && !frames.length){ finish(); return; }
        if (frames.length >= n || !v || v.paused || v.ended || v.readyState < 2){ finish(); return; }
        probing.timer = setTimeout(step, PROBE.gapMs);
      }
      step();
      return true;
    }catch(e){ return false; }
  }

  function buildReason(raw, stableGrade, act, probeStatus){
    var parts = [];
    if (raw.hasLyrics) parts.push((raw.lyricSource === 'art-text' ? '画面疑似艺术字/大字幕' : '画面硬字幕') + '（' + Math.round(raw.lyricConf * 100) + '%' + (raw.lyricZone ? '·' + (ZONE_ZH[raw.lyricZone] || raw.lyricZone) : '') + '）');
    if (raw.hasRhythm) parts.push(raw.rhythmSource === 'visualizer' ? '画面内嵌频谱/律动' : '画面自身动态/高饱和律动');
    if (raw.hasEmbedded && raw.hasEmbedded !== 'none') parts.push('画面内嵌' + (EMB_ZH[raw.hasEmbedded] || raw.hasEmbedded));
    if (raw.probeAvailable){
      if (raw.busy) parts.push('画面元素/细节丰富');
      if (!raw.hasLyrics && !raw.hasRhythm) parts.push('动态 ' + Math.round(raw.dynamicScore * 100) + '% · 丰富 ' + Math.round(raw.busyScore * 100) + '%');
    } else if (probeStatus === 'pending') parts.push('抽帧分析中，先按已有检测');
    else if (probeStatus === 'unavailable') parts.push('抽帧不可用，仅按已有检测');
    else if (probeStatus === 'off') parts.push('抽帧关闭，仅按已有检测');
    if (!parts.length) parts.push('无歌词 · 无内嵌律动 · 低动态');
    var summary = '画面' + (GRADE_ZH[stableGrade] || stableGrade || '') + '（' + parts.join(' · ') + '）';
    return { summary: summary, reasons: ['丰度评估：' + summary + ' → 动作 ' + act.action + '（' + act.actionReason + '）'] };
  }

  /* ===================== 评估入口（decideFromScene 调用）：特征 + 抽帧 + 投票滞回 → 动作 ===================== */
  function assess(scene, ctx){
    ctx = ctx || {};
    scene = scene || {};
    var cfg = loadCfg();
    var key = String(scene.key || ctx.key || '');
    var probeRec = key ? probeByKey[key] : null;
    var pr = (cfg.probe !== false && probeRec && probeRec.available) ? probeRec : null;
    var probeStatus = (cfg.probe === false) ? 'off' : (pr ? 'ready' : ((probeRec && probeRec.failed) ? 'unavailable' : 'pending'));
    if (scene.hasVideo === false) probeStatus = 'off';
    var pm = (ctx.pm != null) ? ctx.pm : (function(){ try{ return (typeof window !== 'undefined' && window.__bmPlayMode) || 'normal'; }catch(e){ return 'normal'; } })();
    var scr = ctx.screensaver;
    if (scr == null){
      try{
        var b = (typeof document !== 'undefined') ? document.body : null;
        scr = !!((typeof window !== 'undefined' && window.__WP_MODE__) || (b && b.classList && (b.classList.contains('screensaver-mode') || b.classList.contains('bm-wp-mode'))));
      }catch(e){ scr = false; }
    }
    var raw = evalRaw({
      key: key, title: scene.title, hasVideo: scene.hasVideo, aspect: scene.aspect, videoW: scene.videoW, videoH: scene.videoH,
      lowRes: scene.lowRes, vertical: scene.vertical, wp: ctx.wp || scene.w21Profile || '', fs: scene.fs || {},
      probe: pr, probeStatus: probeStatus, pm: pm, screensaver: scr, motionOff: ctx.motionOff
    });
    var vs = null, stableGrade = raw.richness;
    if (cfg.enabled){
      vs = vote(key, raw, { cfg: cfg });
      stableGrade = vs.stable || raw.richness;
    }
    var hasLyrics = raw.hasLyrics || !!(vs && vs.lyricSticky);
    var lyricConf = raw.hasLyrics ? raw.lyricConf : (hasLyrics ? Math.max(raw.lyricConf, 0.46) : raw.lyricConf);
    var merged = clone(raw) || raw;
    merged.richness = stableGrade;
    merged.hasLyrics = hasLyrics;
    merged.lyricConf = r2(lyricConf);
    var act = decideAction(merged, cfg);
    if (!cfg.enabled) act = raw.hardNone ? { action: 'none', actionReason: 'hard-constraint' } : { action: 'full', actionReason: 'avoid-disabled' };
    var rsn = buildReason(merged, stableGrade, act, probeStatus);
    var out = merged;
    out.version = VERSION; out.enabled = !!cfg.enabled; out.forceEnhance = !!cfg.forceEnhance; out.allowLLM = !!cfg.allowLLM; out.sensitivity = cfg.sensitivity;
    out.action = act.action; out.actionReason = act.actionReason;
    out.richnessLabel = GRADE_ZH[stableGrade] || stableGrade;
    out.summary = rsn.summary; out.reasons = rsn.reasons;
    out.extraLyricBoxes = (raw.hasLyrics && raw.lyricBox && raw.lyricSource === 'art-text') ? [{ zone: raw.lyricZone, box: raw.lyricBox, conf: raw.lyricConf }] : [];
    out.votes = vs ? { stable: vs.stable, pending: vs.pending, changed: vs.changed, flips: vs.flips, list: vs.votes, count: vs.count, probeSettled: vs.probeSettled } : null;
    out.probe = pr ? { available: true, frames: pr.frames, motion: pr.motion, cutRate: pr.cutRate, dynamicScore: pr.dynamicScore, busyScore: pr.busyScore, satMean: pr.satMean, edgeAll: pr.edgeAll, lumaStd: pr.lumaStd, bandText: pr.bandText, sensitivity: pr.sensitivity } : { available: false, status: probeStatus };
    out.probeStatus = probeStatus;
    out.confidence = r2(pr ? ((raw.hard.low || raw.hard.embed || raw.hasLyrics) ? 0.86 : 0.82) : ((raw.hasLyrics || raw.embHard) ? 0.78 : 0.56));
    out.llmSuggested = !!(cfg.allowLLM && out.action === 'full' && !raw.hasLyrics && !raw.hasRhythm && stableGrade === 'plain' && (probeStatus !== 'ready' || out.confidence < 0.6));
    out.at = Date.now();
    last = out;
    return out;
  }

  /* ===================== 供 decideFromScene 的落地面（纯函数，可离线测） ===================== */
  /* 曲风只决定「加什么」：画面已足够（action=none）时不换舞台、不加特效 */
  function gateGenre(gp, R, opts){
    if (!gp) return gp;
    if (R && R.action === 'none' && gp.applied){
      gp.applied = false; gp.blockedBy = 'richness'; gp.why = 'art-enough';
    }
    return gp;
  }
  /* action=none：不叠加——关环绕/背景，封面收小到角落，底部单行小字；四类硬场景（内嵌三件/低清）保留原硬否决语义；自带歌词高置信时隐藏程序歌词 */
  function applyEnoughVeto(p, R, opts){
    if (!p) return p;
    opts = opts || {};
    var Rr = R || {};
    var keepEmbed = !!(Rr.hard && Rr.hard.embed) || Rr.hasEmbedded === 'disc' || Rr.hasEmbedded === 'square_cover' || Rr.hasEmbedded === 'visualizer';
    var keepLow = !!(Rr.hard && Rr.hard.low);
    if (p.ring){ p.ring.on = false; p.ring.strength = 0; }
    if (p.bgfx){ p.bgfx.on = false; }
    if (Rr.hasLyrics && num(Rr.lyricConf, 0) >= 0.72) p.lyricShow = false;
    if (!keepEmbed && !keepLow){
      p.coverShow = true;
      p.coverStyle = 'plain';
      p.coverSize = Math.min(num(p.coverSize, 0.135), 0.135);
      if (!p.coverPos || p.coverPos.zone === 'center' || p.coverPos.zone === 'left_side' || p.coverPos.zone === 'right_side'){
        p.coverPos = { zone: 'left_top', left: 0.034, top: 0.11 };
      }
      p.lyricMode = 'bottom';
      p.stageBg = 'mv';
      if (p.lyricFont) p.lyricFont = { tier: 'normal', scale: Math.min(num(p.lyricFont.scale, 1), 1.0) };
    }
    return p;
  }
  /* action=light：轻量增强——弱环绕（audio_smooth、len≤22、strength≤0.36）、关背景、封面收角（≤0.15 非黑胶不居中）、不大字（ktv2/右侧分栏→classic）；K歌模式保留大字但仍关背景/限环 */
  function applyLightTrim(p, R, opts){
    if (!p) return p;
    opts = opts || {};
    var hardKtv = !!opts.hardKtv;
    var Rr = R || {};
    if (Rr.hasLyrics && num(Rr.lyricConf, 0) >= 0.72) p.lyricShow = false;
    if (p.bgfx) p.bgfx.on = false;
    if (p.stageBg === 'mvblur' && !hardKtv) p.stageBg = 'mv';
    if (p.ring && p.ring.on){
      if (!hardKtv) p.ring.style = 'audio_smooth';
      else if (p.ring.style !== 'audio_smooth' && p.ring.style !== 'mc_ring') p.ring.style = 'mc_ring';
      p.ring.len = clamp(Math.round(num(p.ring.len, 22)), 18, hardKtv ? 26 : 22);
      p.ring.strength = Math.min(num(p.ring.strength, 0.3), hardKtv ? 0.5 : 0.36);
    }
    if (!hardKtv){
      p.coverSize = Math.min(num(p.coverSize, 0.15), 0.15);
      if (p.coverStyle === 'vinyl') p.coverStyle = 'plain';
      if (!p.coverPos || p.coverPos.zone === 'center' || p.coverPos.zone === 'left_side' || p.coverPos.zone === 'right_side'){
        p.coverPos = { zone: 'left_top', left: 0.034, top: 0.11 };
      }
      if (p.lyricMode === 'ktv2' || p.lyricMode === 'right') p.lyricMode = 'classic';
      if (p.lyricFont) p.lyricFont = { tier: 'normal', scale: Math.min(num(p.lyricFont.scale, 1), 1.06) };
    }
    return p;
  }

  /* 竖屏安全（横竖屏硬规则）：不居中大封面、不用左右错开大字 ktv2、封面≤0.18、环长≤24、背景 α≤34 */
  function applyVerticalFit(p, R){
    if (!p) return p;
    if (p.coverPos && p.coverPos.zone === 'center') p.coverPos = { zone: 'left_top', left: 0.034, top: 0.11 };
    p.coverSize = Math.min(num(p.coverSize, 0.18), 0.18);
    if (p.lyricMode === 'ktv2') p.lyricMode = 'classic';
    if (p.ring && p.ring.on){
      if (p.ring.style !== 'audio_smooth' && p.ring.style !== 'mc_ring') p.ring.style = 'mc_ring';
      p.ring.len = Math.min(num(p.ring.len, 24), 24);
    }
    if (p.bgfx && p.bgfx.on) p.bgfx.alpha = Math.min(num(p.bgfx.alpha, 30), 34);
    return p;
  }

  /* ===================== 配置 / UI 同步 / 调试接口 ===================== */
  function getConfig(){
    var c = loadCfg();
    return { enabled: !!c.enabled, forceEnhance: !!c.forceEnhance, sensitivity: c.sensitivity, probe: !!c.probe, allowLLM: !!c.allowLLM, voteWindow: c.voteWindow, voteNeed: c.voteNeed, minHoldMs: c.minHoldMs, lsKey: LS_KEY, version: VERSION };
  }
  function syncUi(){
    try{
      var c = loadCfg();
      var a = byId('bmStageAvoidChk'), f = byId('bmStageAvoidForceChk'), s = byId('bmStageAvoidSens');
      if (a) a.checked = !!c.enabled;
      if (f) f.checked = !!c.forceEnhance;
      if (s && s.options){
        var best = '0.5', bd = 9;
        for (var i = 0; i < s.options.length; i++){ var d = Math.abs(Number(s.options[i].value) - Number(c.sensitivity)); if (d < bd){ bd = d; best = s.options[i].value; } }
        if (s.value !== best) s.value = best;
      }
    }catch(e){}
  }
  function setConfig(patch){
    patch = (patch && typeof patch === 'object') ? patch : {};
    var c = patch.reset === true ? sanitizeCfg(null) : loadCfg();
    var m = {}; for (var k in c){ if (c.hasOwnProperty(k)) m[k] = c[k]; }
    for (var pk in patch){ if (patch.hasOwnProperty(pk) && DEFAULTS.hasOwnProperty(pk)) m[pk] = patch[pk]; }
    c = sanitizeCfg(m);
    saveCfg(c);
    if (patch.resetVotes === true || patch.reset === true){ VS = {}; VORDER = []; }
    if (patch.resetProbes === true){ probeByKey = {}; probeOrder = []; }
    syncUi();
    return getConfig();
  }
  function isEnabled(){ return !!loadCfg().enabled; }
  function setEnabled(on){ return !!setConfig({ enabled: !!on }).enabled; }
  function getLast(){ return last ? clone(last) : null; }
  function getVoteState(key){ var st = VS[String(key || '')]; return st ? clone({ stable: st.stable, votes: st.votes, flips: st.flips, lyricSticky: st.lyricSticky, probeSettled: st.probeSettled, stableAt: st.stableAt }) : null; }

  window.__bmStageAvoid = {
    version: VERSION, lsKey: LS_KEY, defaults: clone(DEFAULTS), probeCfg: clone(PROBE), textBands: clone(TEXT_BANDS),
    getConfig: getConfig, setConfig: setConfig, isEnabled: isEnabled, setEnabled: setEnabled,
    statsOfPixels: statsOfPixels, aggregateFrames: aggregateFrames, evalRaw: evalRaw, decideAction: decideAction,
    vote: vote, assess: assess, gateGenre: gateGenre, applyEnoughVeto: applyEnoughVeto, applyLightTrim: applyLightTrim, applyVerticalFit: applyVerticalFit,
    ensureProbe: ensureProbe, getLast: getLast, getVoteState: getVoteState, syncUi: syncUi,
    _setProbe: function(key, probe){ setProbeRec(String(key || ''), probe); return probeByKey[String(key || '')] || null; },
    _getProbe: function(key){ return probeByKey[String(key || '')] ? clone(probeByKey[String(key || '')]) : null; },
    _clearProbes: function(){ probeByKey = {}; probeOrder = []; },
    _resetVotes: function(key){ if (key == null){ VS = {}; VORDER = []; } else { delete VS[String(key)]; } },
    _setClock: function(fn){ _nowFn = (typeof fn === 'function') ? fn : null; return !!_nowFn; }
  };
  try{ syncUi(); }catch(e){}
})();
