
(function(){
  if (window.__bmStageGenre && window.__bmStageGenre.version) return;
  'use strict';
  var VERSION = 'stage-genre-1.0.0';
  var LS_KEY = 'bm_stageauto_genre_v1';
  var RULES = {"version":"stage-genre-1.0.0","lsKey":"bm_stageauto_genre_v1","defaultEnabled":true,"threshold":2.0,"lowConfidence":0.6,"fieldWeights":{"title":1.5,"tname":1.0,"upper":0.8,"desc":0.5,"folder":0.6},"priority":["duet","ktv","edm","guofeng","rap","instrumental","quiet","longmix"],"hardBlockProfiles":["embedded_disc","embedded_square","embedded_visualizer","lowfi","mv_caption","mv_caption_top"],"stages":{"mv_clean":"MV 本位 · 克制字","gmv_badge":"GMV 角标 · 一侧律动","ktv_stage":"K歌主场 · 大字外置封面","stagger_lr":"左右错开 · 对称分岔","immersive_ring":"沉浸大封面 · 强外延律动","minimal_side":"极简分置 · 左封面右歌词"},"genres":[{"id":"duet","label":"对唱/合唱","stage":"stagger_lr","intensity":"标准（1 档自动强度不变）","beat":"中（0.52）","keywords":[["对唱",3],["合唱",3],["错行",3],["错开",3],["一左一右",3],["重唱",2],["男女声",2]],"tune":{"ringStrength":0.52,"ringLen":28,"bgfxAlpha":30},"desc":"左右分岔大字对称错位，上句左半区/下句右半区，适合对唱与合唱"},{"id":"ktv","label":"K歌/翻唱/KTV","stage":"ktv_stage","intensity":"标准（1 档）","beat":"中（0.58）","keywords":[["ktv",3],["卡拉ok",3],["karaoke",3],["伴奏",3],["伴唱",2],["翻唱",2],["全民k歌",3],["清唱",2],["升1key",2],["升key",2],["歌回",1]],"tune":{"lyricFontScale":1.28,"ringStrength":0.58,"bgfxAlpha":36},"desc":"大字居中 K 歌歌词为视觉中心，封面外置侧下角 + 柔和律动"},{"id":"edm","label":"电音/舞曲/DJ","stage":"stagger_lr","intensity":"标准（1 档）· 律动偏强","beat":"强（0.72）","keywords":[["电音",3],["edm",3],["dj",3],["remix",3],["混音",2],["phonk",3],["funk",3],["放克",3],["disco",2],["house",2],["techno",2],["dubstep",3],["电子音乐",3],["舞曲",3],["蹦迪",3],["慢摇",2],["打碟",2],["嗨曲",2],["montagem",3],["小曲",2],["重低音",2],["bounce",2],["巴西funk",3]],"tune":{"coverStyle":"vinyl","ringStrength":0.72,"ringLen":32,"bgfxAlpha":42,"lyricFontScale":1.0},"desc":"唱片封面 + 强环绕霓虹 + 大幅错开歌词，适合 DJ/Remix/Phonk/FUNK 舞曲"},{"id":"guofeng","label":"古风/国风/戏腔","stage":"minimal_side","intensity":"标准（1 档）· 低律动","beat":"低（0.30）","keywords":[["古风",3],["国风",3],["戏腔",3],["戏歌",3],["仙侠",3],["武侠",3],["京剧",3],["昆曲",3],["汉服",2],["民乐",2],["琵琶",2],["古筝",2],["二胡",2],["唢呐",2],["水墨",2],["明月",2],["诗仙",2],["江湖",2],["长安",1],["洛阳",1],["江南",1],["红尘",1],["相思",1],["倾城",1],["山河",1],["故人",1],["天涯",1]],"tune":{"ringStrength":0.18,"ringLen":20,"bgfxAlpha":20,"bgfxStyle":"wmp_mystify","lyricFontScale":1.12},"desc":"极简留白水墨感：左中号封面 + 右侧歌词栏，弱背景、关环绕，沉稳低律动"},{"id":"rap","label":"说唱/嘻哈/高燃","stage":"ktv_stage","intensity":"标准（1 档）· 律动偏强","beat":"强（0.66）","keywords":[["说唱",3],["rap",3],["rapper",3],["嘻哈",3],["hiphop",3],["hip-hop",3],["快嘴",3],["freestyle",3],["新说唱",3],["押韵",2],["diss",2],["高燃",2],["燃向",2],["硬核",2],["进行曲",2],["史诗",2],["激昂",2],["战歌",2]],"tune":{"coverStyle":"plain","ringStrength":0.66,"ringLen":30,"bgfxAlpha":40,"lyricFontScale":1.24},"desc":"高对比大字歌词快切跟词，强环绕 + 侧位外置封面"},{"id":"instrumental","label":"纯音乐/钢琴/器乐","stage":"immersive_ring","intensity":"标准（1 档）· 慢律动","beat":"慢（0.55）","keywords":[["纯音乐",3],["钢琴曲",3],["轻音乐",3],["器乐",3],["无人声",3],["演奏",3],["钢琴",2],["交响",2],["古典",2],["协奏曲",2],["奏鸣曲",2],["乐器",2],["bgm",2],["背景音乐",2],["原声带",1],["ost",1],["纯享",1],["电吉他",1]],"tune":{"coverStyle":"vinyl","ringStrength":0.55,"ringLen":36,"bgfxAlpha":36,"lyricFontScale":0.94},"desc":"黑胶大封面居中偏上 + 慢律动外延 + 背景流光，歌词收敛为小字不抢主体"},{"id":"quiet","label":"民谣/抒情/安静","stage":"mv_clean","intensity":"标准（1 档）· 低律动","beat":"低（0.26）","keywords":[["民谣",3],["抒情",3],["伤感",3],["助眠",3],["入睡",2],["治愈",2],["安静",2],["慢歌",2],["情歌",2],["温柔",2],["晚安",2],["缓慢",1],["温柔版",2]],"tune":{"ringStrength":0.26,"ringLen":20,"bgfxOn":false,"lyricFontScale":0.98,"stageBg":"mv"},"desc":"干净 MV 画面优先：角落小封面 + 底部单行柔和歌词，弱律动不抢戏"},{"id":"longmix","label":"长混剪/串烧/合集","stage":"mv_clean","intensity":"标准（1 档）· 低律动","beat":"低（0.24）","keywords":[["合集",2],["串烧",2],["轮番轰炸",3],["一小时",3],["1小时",3],["完整版合集",3],["混剪",2],["gmv",2],["amv",2],["mad",2],["洗脑循环",2],["循环",1],["歌单",1]],"ctx":{"minDurationSec":600,"durationWeight":3},"tune":{"ringStrength":0.24,"ringLen":20,"bgfxOn":false,"lyricFontScale":0.96,"stageBg":"mv"},"desc":"长时混剪/串烧默认干净 MV 本位 + 弱动效，久看不累眼（按段重判为后续扩展）"}]};
  var STAGES = RULES.stages || {};
  var GENRE_BY_ID = {};
  for (var gi = 0; gi < RULES.genres.length; gi++) GENRE_BY_ID[RULES.genres[gi].id] = RULES.genres[gi];
  var last = null;
  function clone(o){ try{ return JSON.parse(JSON.stringify(o)); }catch(e){ return null; } }
  function r2(v){ return Math.round(Number(v) * 100) / 100; }
  function norm(s){ return String(s == null ? '' : s).toLowerCase(); }
  function isAsciiAlnum(ch){ return !!ch && /[a-z0-9]/.test(ch); }
  /* 纯 ASCII 字母数字关键词按词边界匹配（避免 rap 命中 Rapid、dj 命中 adjust）；含中文/符号按子串匹配。与 genre_engine.match_kw 同算法 */
  function matchKw(text, kw){
    var k = norm(kw);
    if (!k) return false;
    if (!/^[a-z0-9]+$/.test(k)) return text.indexOf(k) >= 0;
    var start = 0, n = k.length, i;
    while (true){
      i = text.indexOf(k, start);
      if (i < 0) return false;
      var before = i > 0 ? text.charAt(i - 1) : '';
      var after = (i + n) < text.length ? text.charAt(i + n) : '';
      if (!isAsciiAlnum(before) && !isAsciiAlnum(after)) return true;
      start = i + 1;
    }
  }
  function loadCfg(){
    var d = { enabled: RULES.defaultEnabled !== false, allowLLM: false, overrides: {} };
    var raw = null;
    try{ raw = localStorage.getItem(LS_KEY); }catch(e){ raw = null; }
    if (raw){
      var o = null;
      try{ o = JSON.parse(raw); }catch(e2){ o = null; }
      if (o && typeof o === 'object'){
        if (typeof o.enabled === 'boolean') d.enabled = o.enabled;
        if (typeof o.allowLLM === 'boolean') d.allowLLM = o.allowLLM;
        if (o.overrides && typeof o.overrides === 'object'){
          var ov = {};
          for (var k in o.overrides){
            if (!o.overrides.hasOwnProperty(k)) continue;
            var gid = String(k), stg = String(o.overrides[k] == null ? '' : o.overrides[k]);
            if (GENRE_BY_ID[gid] && STAGES[stg]) ov[gid] = stg;
          }
          d.overrides = ov;
        }
      }
    }
    return d;
  }
  function saveCfg(c){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ enabled: !!c.enabled, allowLLM: !!c.allowLLM, overrides: c.overrides || {}, v: VERSION, at: Date.now() })); }catch(e){}
    return c;
  }
  /* 当前曲目信息：优先 __bmMain.byKey（title/tname/upper/desc/folder_name/duration），回退 scene.title/duration */
  function trackInfo(scene){
    var out = { key: '', title: '', upper: '', tname: '', desc: '', folder: '', duration: 0 };
    var key = String((scene && scene.key) || '');
    out.key = key;
    if (scene){ out.title = String(scene.title || ''); out.duration = Number(scene.duration) || 0; }
    try{
      var M = window.__bmMain;
      var m = (M && M.byKey && key) ? M.byKey.get(key) : null;
      if (m){
        out.title = String(m.title || out.title || '');
        out.upper = String(m.upper || '');
        out.tname = String(m.tname || m.tname_v2 || '');
        out.desc = String(m.desc || '').slice(0, 260);
        out.folder = String(m.folder_name || '');
        if (!(Number(out.duration) > 0)) out.duration = Number(m.duration) || 0;
      }
    }catch(e){}
    return out;
  }
  /* 规则打分分类：字段权重 × 关键词权重；同分按 RULES.priority 先者优先；低于 threshold → default（沿用画面识别） */
  function classify(track, ctx){
    var t = track || {};
    ctx = ctx || {};
    var fw = RULES.fieldWeights || {};
    var fields = [
      ['title', norm(t.title), Number(fw.title) || 1],
      ['tname', norm(t.tname), Number(fw.tname) || 1],
      ['upper', norm(t.upper), Number(fw.upper) || 1],
      ['desc', norm(String(t.desc || '').slice(0, 260)), Number(fw.desc) || 1],
      ['folder', norm(t.folder), Number(fw.folder) || 1]
    ];
    var dur = Number(ctx.duration != null ? ctx.duration : t.duration) || 0;
    var scores = {}, hits = {};
    for (var i = 0; i < RULES.genres.length; i++){
      var g = RULES.genres[i], sc = 0, hs = [];
      for (var fi = 0; fi < fields.length; fi++){
        var fn = fields[fi][0], txt = fields[fi][1], w = fields[fi][2];
        if (!txt) continue;
        for (var ki = 0; ki < g.keywords.length; ki++){
          var kw = g.keywords[ki][0], kwW = g.keywords[ki][1];
          if (matchKw(txt, kw)){
            var add = kwW * w;
            sc += add;
            hs.push(fn + '命中「' + kw + '」+' + r2(add));
          }
        }
      }
      var cx = g.ctx || {};
      if (cx.minDurationSec && dur >= cx.minDurationSec){
        var da = cx.durationWeight || 3;
        sc += da;
        hs.push('时长 ' + Math.round(dur) + 's ≥ ' + cx.minDurationSec + 's +' + da);
      }
      scores[g.id] = r2(sc);
      hits[g.id] = hs;
    }
    var best = '', bestSc = 0;
    for (var pi = 0; pi < RULES.priority.length; pi++){
      var id = RULES.priority[pi], s2 = Number(scores[id] || 0);
      if (s2 > bestSc + 1e-9){ bestSc = s2; best = id; }
    }
    if (!best || bestSc < (Number(RULES.threshold) || 2)){
      return { genre: 'default', label: '未识别（沿用画面识别）', stage: '', stageLabel: '', confidence: 0.2, scores: scores, reasons: [], lowConfidence: true, hits: hits };
    }
    var bg = GENRE_BY_ID[best];
    var conf = Math.min(0.98, 0.45 + 0.08 * bestSc);
    return { genre: best, label: bg.label, stage: bg.stage, stageLabel: STAGES[bg.stage] || bg.stage, confidence: r2(conf), scores: scores, reasons: (hits[best] || []).slice(0, 5), lowConfidence: conf < (Number(RULES.lowConfidence) || 0.6), hits: hits };
  }
  /* 自动舞台入口（由 decideFromScene 调用）：手动预设已在外部短路；硬场景约束优先于风格；返回 {applied, genre, stage, confidence, reasons, blockedBy, llmSuggested...} */
  function pick(scene, ctx){
    ctx = ctx || {};
    var cfg = loadCfg();
    var wp = String(ctx.wp || (scene && scene.w21Profile) || '');
    var baseId = String(ctx.baseId || '');
    var track = trackInfo(scene);
    var cls = classify(track, { duration: scene ? scene.duration : track.duration });
    var blocked = (cls.stage && RULES.hardBlockProfiles && RULES.hardBlockProfiles.indexOf(wp) >= 0) ? wp : '';
    var out = {
      version: VERSION, enabled: !!cfg.enabled, allowLLM: !!cfg.allowLLM, key: track.key, title: track.title || '',
      wp: wp, baseId: baseId, genre: cls.genre, label: cls.label, stage: cls.stage, stageLabel: cls.stageLabel,
      confidence: cls.confidence, reasons: cls.reasons, scores: cls.scores, applied: false, blockedBy: blocked,
      lowConfidence: !!cls.lowConfidence, llmSuggested: false, why: '', at: Date.now()
    };
    if (!cfg.enabled){ out.why = 'disabled'; last = out; return out; }
    if (!cls.stage){
      out.why = 'no-rule-match';
      if (cfg.allowLLM && out.lowConfidence){ out.llmSuggested = true; out.llmNote = '低置信（未命中任何风格关键词）且 allowLLM=true：可由本地小模型（Spark-1.7B / 2B）复核风格并缓存；默认不调用，零成本'; }
      last = out; return out;
    }
    if (blocked){ out.why = 'hard-scene-constraint'; last = out; return out; }
    var stg = cls.stage;
    if (cfg.overrides && cfg.overrides[cls.genre] && STAGES[cfg.overrides[cls.genre]]) stg = cfg.overrides[cls.genre];
    out.stage = stg; out.stageLabel = STAGES[stg] || stg; out.applied = true;
    out.llmSuggested = !!(cfg.allowLLM && out.lowConfidence);
    if (cfg.allowLLM && out.lowConfidence) out.llmNote = '低置信且 allowLLM=true：可由本地小模型（Spark-1.7B / 2B）复核风格并缓存；默认不调用，零成本';
    last = out;
    return out;
  }
  /* 预设微调：pre 阶段改封面/歌词字号/环绕/背景；post 阶段（自动分支之后）只落低律动（bgfxOff / 环绕强度），不推翻硬场景否决 */
  function tune(p, g, phase){
    if (!p || !g || !g.genre) return p;
    var bg = GENRE_BY_ID[g.genre];
    if (!bg || !bg.tune) return p;
    var t = bg.tune;
    if (phase === 'post'){
      if (t.bgfxOn === false && p.bgfx) p.bgfx.on = false;
      if (p.ring){
        if (typeof t.ringStrength === 'number') p.ring.strength = t.ringStrength;
        if (typeof t.ringLen === 'number') p.ring.len = t.ringLen;
      }
      return p;
    }
    if (t.coverStyle) p.coverStyle = t.coverStyle;
    if (t.ringOn === false && p.ring) p.ring.on = false;
    if (typeof t.ringStrength === 'number' && p.ring) p.ring.strength = t.ringStrength;
    if (typeof t.ringLen === 'number' && p.ring) p.ring.len = t.ringLen;
    if (t.bgfxOn === false && p.bgfx) p.bgfx.on = false;
    if (typeof t.bgfxAlpha === 'number' && p.bgfx) p.bgfx.alpha = t.bgfxAlpha;
    if (t.bgfxStyle && p.bgfx) p.bgfx.style = t.bgfxStyle;
    if (typeof t.lyricFontScale === 'number' && p.lyricFont) p.lyricFont.scale = t.lyricFontScale;
    if (t.stageBg && p) p.stageBg = t.stageBg;
    return p;
  }
  function getLast(){ return last ? clone(last) : null; }
  function getConfig(){ var c = loadCfg(); return { enabled: !!c.enabled, allowLLM: !!c.allowLLM, overrides: clone(c.overrides) || {}, lsKey: LS_KEY, version: VERSION }; }
  function setConfig(patch){
    var c = loadCfg();
    patch = (patch && typeof patch === 'object') ? patch : {};
    if (typeof patch.enabled === 'boolean') c.enabled = patch.enabled;
    if (typeof patch.allowLLM === 'boolean') c.allowLLM = patch.allowLLM;
    if (patch.reset_overrides === true || patch.overrides === null) c.overrides = {};
    if (patch.overrides && typeof patch.overrides === 'object'){
      var ov = c.overrides || {};
      for (var k in patch.overrides){
        if (!patch.overrides.hasOwnProperty(k)) continue;
        var gid = String(k), raw = patch.overrides[k], stg = String(raw == null ? '' : raw);
        if (!GENRE_BY_ID[gid]) continue;
        if (stg === '' || stg === 'auto' || stg === 'reset' || stg === 'default') delete ov[gid];
        else if (STAGES[stg]) ov[gid] = stg;
      }
      c.overrides = ov;
    }
    saveCfg(c);
    try{ var chk = document.getElementById('bmStageGenreChk'); if (chk) chk.checked = !!c.enabled; }catch(e){}
    return getConfig();
  }
  function isEnabled(){ return !!loadCfg().enabled; }
  function setEnabled(on){ return !!setConfig({ enabled: !!on }).enabled; }
  function getStageDecision(){
    try{ if (window.__bmStageAuto && typeof window.__bmStageAuto.getStageDecision === 'function') return window.__bmStageAuto.getStageDecision(); }catch(e){}
    var g = getLast() || {};
    return { style: g.genre || '', styleLabel: g.label || '', layout: g.stage || '', layoutLabel: g.stageLabel || '', w21Profile: g.wp || '', confidence: g.confidence || 0,
      reasons: g.reasons || [], applied: !!g.applied, blockedBy: g.blockedBy || '', enabled: !!g.enabled, lowConfidence: !!g.lowConfidence,
      llmSuggested: !!g.llmSuggested, genreStages: g.stage || '', key: g.key || '', title: g.title || '', manualPreset: '' };
  }
  window.__bmStageGenre = {
    version: VERSION, lsKey: LS_KEY, rules: RULES, genres: RULES.priority.slice(), stages: STAGES, hardBlockProfiles: (RULES.hardBlockProfiles || []).slice(),
    classify: classify, pick: pick, tune: tune, trackInfo: trackInfo, matchKw: matchKw,
    getLast: getLast, getStageDecision: getStageDecision,
    getConfig: getConfig, setConfig: setConfig, isEnabled: isEnabled, setEnabled: setEnabled,
    _setLast: function(v){ last = v ? clone(v) : null; return getLast(); }
  };
  try{ var chk0 = document.getElementById('bmStageGenreChk'); if (chk0) chk0.checked = isEnabled(); }catch(e){}
})();
