
/* =========================================================================
 * Wave5 多语言歌词统一补丁（逻辑）
 * 1) 统一模型：优先原文（俄/英/日/中），罗马音/音标取现有字段(phon/phonetics/roma/romaji 等)，
 *    中文翻译取现有译文轨(trState.trans / lyricData.trans / translation / 行内 tr 等)；
 * 2) 俄文缺罗马音时用前端离线西里尔→拉丁转写表生成（纯内存映射，不联网、不跑 GPU/ASR/翻译服务）；
 * 3) 通过 BmLyricCore 追加渲染器，把同一份模型与偏好同步渲染到：首页歌词列表、全屏经典、KTV2 错开双排、
 *    K歌窗口(#ktvLayer)、背景大歌词(#bgLyric)，共享同一份数据与进度（--p），互不同步卡死；
 * 4) 歌词工具入口增加 原文/罗马音/中文对照 三个显隐开关，默认全开（有数据时），偏好存 localStorage(bm_w5_ml_prefs)；
 * 5) 与已有补丁共存：不改写既有 DOM 结构与已有逻辑，只追加节点/属性/末尾 CSS；无新增 rAF 常驻循环，
 *    巡检间隔 700ms 且无变化不写 DOM；注音/对照旧开关双向同步，页面 body 带 bm-perf-guard 属正常保护态。
 * ========================================================================= */
(function(){
  if (window.__bmW5MultiInit) return;
  window.__bmW5MultiInit = true;

  var PREF_KEY = 'bm_w5_ml_prefs';
  var PREF_DEFAULT = { orig: true, phon: true, tr: true };
  var RE_KANA = /[\u3040-\u30ff]/;
  var RE_HANGUL = /[\uac00-\ud7a3]/;
  var RE_CYR = /[\u0400-\u04ff]/;
  var RE_HAN = /[\u4e00-\u9fff]/;
  var RE_LAT = /[A-Za-z\u00c0-\u024f]/;
  var RE_TONE = /[āáǎàēéěèīíǐìōóǒòūúǔùǜǚǜ]/i;

  /* 西里尔（俄语/乌克兰语等）→ 拉丁转写表：与后端 phonetics.py 的 _CYR 保持同一套拼写，纯内存映射不联网 */
  var CYR_MAP = {
    'а':'a','б':'b','в':'v','г':'g','д':'d','е':'e','ё':'yo','ж':'zh','з':'z',
    'и':'i','й':'y','к':'k','л':'l','м':'m','н':'n','о':'o','п':'p','р':'r',
    'с':'s','т':'t','у':'u','ф':'f','х':'kh','ц':'ts','ч':'ch','ш':'sh','щ':'shch',
    'ъ':'','ы':'y','ь':'','э':'e','ю':'yu','я':'ya',
    'є':'ye','і':'i','ї':'yi','ґ':'g','ў':'u','ј':'j','љ':'lj','њ':'nj','ћ':'c','ђ':'dj','џ':'dz','ѓ':'gj','ќ':'kj',
    'А':'A','Б':'B','В':'V','Г':'G','Д':'D','Е':'E','Ё':'Yo','Ж':'Zh','З':'Z',
    'И':'I','Й':'Y','К':'K','Л':'L','М':'M','Н':'N','О':'O','П':'P','Р':'R',
    'С':'S','Т':'T','У':'U','Ф':'F','Х':'Kh','Ц':'Ts','Ч':'Ch','Ш':'Sh','Щ':'Shch',
    'Ъ':'','Ы':'Y','Ь':'','Э':'E','Ю':'Yu','Я':'Ya',
    'Є':'Ye','І':'I','Ї':'Yi','Ґ':'G'
  };

  function $(id){ return document.getElementById(id); }
  function rawnum(v){ var n = Number(v); return isFinite(n) ? n : 0; }
  function hasAny(arr){
    if (!arr || !arr.length) return false;
    for (var i = 0; i < arr.length; i++){ if (String(arr[i] == null ? '' : arr[i]).trim()) return true; }
    return false;
  }
  /* 归一化比较：去空白与标点后再比，防止“译文与原文相同”的中文镜像行重复显示 */
  function normCmp(s){
    return String(s == null ? '' : s).replace(/[\s\u3000.,!?;:'"()\[\]{}<>《》「」『』，。！？；：、·—\-_…～~|｜\/\\]/g, '').toLowerCase();
  }

  /* 西里尔 → 拉丁转写（无西里尔字符返回空串，由调用方决定是否回退） */
  function transliterateCyrillic(text){
    var s = String(text == null ? '' : text);
    if (!RE_CYR.test(s)) return '';
    var out = '';
    for (var i = 0; i < s.length; i++){
      var ch = s.charAt(i);
      out += (CYR_MAP[ch] !== undefined ? CYR_MAP[ch] : ch);
    }
    out = out.replace(/[ \t]+/g, ' ').replace(/^\s+|\s+$/g, '');
    return out;
  }
  /* W14-L：前端离线注音兜底（后端 phonetics 缺失时）：希腊/拉丁变音/主要拉丁语种/越南/土耳其/波兰/印尼等 */
  var GREEK_MAP = {'α':'a','β':'v','γ':'g','δ':'d','ε':'e','ζ':'z','η':'i','θ':'th','ι':'i','κ':'k','λ':'l','μ':'m','ν':'n','ξ':'x','ο':'o','π':'p','ρ':'r','σ':'s','ς':'s','τ':'t','υ':'y','φ':'f','χ':'ch','ψ':'ps','ω':'o','Α':'A','Β':'V','Γ':'G','Δ':'D','Ε':'E','Ζ':'Z','Η':'I','Θ':'Th','Ι':'I','Κ':'K','Λ':'L','Μ':'M','Ν':'N','Ξ':'X','Ο':'O','Π':'P','Ρ':'R','Σ':'S','Τ':'T','Υ':'Y','Φ':'F','Χ':'Ch','Ψ':'Ps','Ω':'O'};
  var LAT_SPECIAL = {'ß':'ss','æ':'ae','ø':'oe','œ':'e','ł':'w','đ':'d','ð':'d','þ':'th','ı':'u','ŋ':'ng'};
  /* 去变音符号（组合字符） */
  function stripDia(s){
    var str = String(s == null ? '' : s);
    var out = '';
    for (var i = 0; i < str.length; i++){
      var ch = str.charAt(i);
      if (LAT_SPECIAL[ch] !== undefined){ out += LAT_SPECIAL[ch]; continue; }
      if (LAT_SPECIAL[ch.toLowerCase()] !== undefined && ch !== ch.toLowerCase()){ var rep = LAT_SPECIAL[ch.toLowerCase()]; out += rep.charAt(0).toUpperCase() + rep.slice(1); continue; }
      if (str.normalize){
        var d = ch.normalize('NFD').replace(/[\u0300-\u036f]/g, '');
        out += d || ch;
      } else out += ch;
    }
    return out;
  }
  var LAT_RULES = [
    [/\u00e3/g,'an'],[/\u00f5/g,'on'],[/\u00e7/g,'s'],[/nh/g,'ny'],[/lh/g,'ly'],[/ch/g,'sh'],[/x/g,'sh'],[/j/g,'zh'],[/g(?=[ei])/g,'zh'],[/qu/g,'k'],
    [/\u00f1/g,'ny'],[/ll/g,'y'],[/v/g,'b'],[/z/g,'s'],[/h/g,''],
    [/eau/g,'o'],[/ou/g,'u'],[/oi/g,'wa'],[/ai/g,'e'],[/eu/g,'e'],[/gn/g,'ny'],[/ph/g,'f'],
    [/sch/g,'sh'],[/w/g,'v'],[/v/g,'f'],[/z/g,'ts'],[/ck/g,'k'],
    [/\u00e9/g,'e'],[/\u00e8/g,'e'],[/\u00ea/g,'e'],[/\u00e0/g,'a'],[/\u00f9/g,'u'],[/\u00ee/g,'i'],[/\u00fb/g,'u'],
    [/\u00f6/g,'oe'],[/\u00fc/g,'ue'],[/\u00e4/g,'ae'],[/\u015f/g,'sh'],[/\u011f/g,''],[/\u0131/g,'u'],
    [/\u0105/g,'on'],[/\u0119/g,'en'],[/\u0142/g,'w'],[/\u015b/g,'sh'],[/\u017a/g,'zh'],[/\u017c/g,'zh'],[/\u0107/g,'ch'],[/\u0144/g,'ny'],[/\u00f3/g,'u'],[/sz/g,'sh'],[/cz/g,'ch'],[/rz/g,'zh'],
    [/ij/g,'ei'],[/oe/g,'u'],[/eu/g,'eu'],[/ui/g,'ui'],[/aa/g,'a'],[/ee/g,'e'],[/oo/g,'o'],[/uu/g,'u'],[/g/g,'kh'],
    [/\u00e5/g,'o'],[/\u00e6/g,'ae'],[/\u00f8/g,'oe'],[/j/g,'y'],[/c(?=[ei])/g,'s'],
    [/sy/g,'sh'],[/ng/g,'ng'],[/ny/g,'ny'],[/c/g,'ch'],
    [/\u0111/g,'d']
  ];
  function transliterateAuto(text, lang){
    var s = String(text == null ? '' : text);
    /* W25：英文行(lang='en')与纯 ASCII 文本绝不套用 LAT_RULES 伪造罗马音（避免 eben te fabes kho dofn） */
    if (!s || lang === 'en') return '';
    if (!s || RE_HAN.test(s) && !/[A-Za-z\u00c0-\u024f\u0370-\u03ff\u0400-\u04ff]/.test(s)) return '';
    if (RE_CYR.test(s)) return transliterateCyrillic(s);
    if (/[\u0370-\u03ff]/.test(s)){
      var g = '';
      for (var i = 0; i < s.length; i++){ g += (GREEK_MAP[s.charAt(i)] !== undefined ? GREEK_MAP[s.charAt(i)] : s.charAt(i)); }
      return g.replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
    }
    if (RE_KANA.test(s) || RE_HANGUL.test(s)) return '';
    if (!/[A-Za-z\u00c0-\u024f\u1e00-\u1eff]/.test(s)) return '';
    if (!/[^\x00-\x7f]/.test(s)) return '';
    var low = stripDia(s.toLowerCase());
    for (var r = 0; r < LAT_RULES.length; r++) low = low.replace(LAT_RULES[r][0], LAT_RULES[r][1]);
    low = low.replace(/[^a-z0-9\s',.!?;:\-]/g, '').replace(/[ \t]+/g, ' ').replace(/^\s+|\s+$/g, '');
    if (!low || low === s.toLowerCase()) return '';
    return low;
  }

  function detectLang(text){
    var t = String(text == null ? '' : text);
    if (RE_KANA.test(t)) return 'ja';
    if (RE_HANGUL.test(t)) return 'ko';
    if (RE_CYR.test(t)) return 'ru';
    var han = (t.match(/[\u4e00-\u9fff]/g) || []).length;
    var lat = (t.match(/[A-Za-z\u00c0-\u024f]/g) || []).length;
    if (han >= 2 && han >= Math.max(1, lat / 2)) return 'zh';
    if (lat >= 2) return 'en';
    if (han) return 'zh';
    return 'other';
  }

  function cleanPhon(rawText, rawPhon, lang){
    var ph = String(rawPhon == null ? '' : rawPhon).replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
    if (!ph) return '';
    /* 与 renderLyric 同一防御：含假名的日文行绝不使用中文声调拼音 */
    if (RE_KANA.test(rawText || '') && (lang === 'zh' || RE_TONE.test(ph))) return '';
    return ph;
  }

  /* ---------------- 偏好：默认全开（有数据时），偏好存 localStorage ---------------- */
  function readRaw(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function loadPrefs(){
    var p = { orig: true, phon: true, tr: true };
    try{
      var raw = readRaw(PREF_KEY);
      if (raw){
        var o = JSON.parse(raw);
        if (o && typeof o === 'object'){
          p.orig = o.orig !== false;
          p.phon = o.phon !== false;
          p.tr = o.tr !== false;
          return p;
        }
      }
    }catch(e){}
    /* 没有新偏好时：若旧开关被用户显式关过（localStorage 写入 "false"/"0"）则尊重关闭，否则默认全开 */
    if (readRaw('bm_phonetic_on') === 'false') p.phon = false;
    if (readRaw('bm_tr_on') === '0') p.tr = false;
    return p;
  }
  function savePrefs(){
    try{ localStorage.setItem(PREF_KEY, JSON.stringify({ orig: !!prefs.orig, phon: !!prefs.phon, tr: !!prefs.tr })); }catch(e){}
  }

  var prefs = loadPrefs();
  var trLangSaved = 'zh';
  try{ trLangSaved = localStorage.getItem('bm_w5_ml_lang') || 'zh'; }catch(e){}
  var state = {
    trLang: trLangSaved || 'zh', trFetchedKey: '', trLoading: false,
    modelSeq: 0, model: null, modelLd: null,
    lastMainSig: '', lastLiveSig: '',
    lastLegacyPhon: null, lastLegacyTr: null,
    bootDone: false, coreRegistered: false,
    pendingPhon: false, lastErr: '', patchCount: 0, rowPatchCount: 0,
    uiBooted: false, lastUiSig: ''
  };

  function bridge(){ return window.__bmLyrBridge || null; }
  function curKeyNow(){
    var b = bridge();
    if (b && b.curKey) return String(b.curKey);
    return String((window.__bmMain && window.__bmMain.curKey) || '');
  }
  function lyricObjNow(){
    var b = bridge();
    if (b && b.lyricObj) return b.lyricObj;
    try{ return (window.__bmMain && window.__bmMain.lyricData) || window.lyricData || null; }catch(e){ return null; }
  }

  /* ---------------- 模型构建：每首歌/数据变化只算一次，纯内存 ---------------- */
  function pickTransArray(ld, ts, key, n){
    /* 0) W14-L 多语种翻译（当前选中目标语种非中文时优先） */
    try{
      var mt = window.__bmW5TransLang;
      if (mt && mt.trans && Array.isArray(mt.trans) && mt.trans.length === n && hasAny(mt.trans) && (!mt.key || !key || mt.key === key)){
        if (state.trLang && state.trLang !== 'zh' && mt.lang === state.trLang) return mt.trans;
      }
    }catch(e0){}
    /* 1) 译文轨状态（与当前歌词 key 一致、行数一致、且非全空） */
    if (ts && Array.isArray(ts.trans) && ts.trans.length === n && hasAny(ts.trans)){
      if (!ts.key || !key || ts.key === key) return ts.trans;
    }
    /* 2) 歌词数据自带译文数组（后端 orig_tr_pair / _attach_cached_trans 会附在 res.trans） */
    var cands = [ld && ld.trans, ld && ld.translation, ld && ld.translations, ld && ld.tr];
    for (var i = 0; i < cands.length; i++){
      var arr = cands[i];
      if (Array.isArray(arr) && arr.length === n && hasAny(arr)) return arr;
    }
    return null;
  }

  function buildModel(ld, key){
    var ts = window.__bmTrState || null;
    var rawLines = (Array.isArray(ld.lines) && ld.lines.length) ? ld.lines : (Array.isArray(ld._lines) ? ld._lines : []);
    var n = rawLines.length;
    if (!n) return { lines: [], tag: 'm' + (++state.modelSeq) };
    var phArr = Array.isArray(ld.phonetics) ? ld.phonetics : [];
    var phAligned = (phArr.length === n);
    var transArr = pickTransArray(ld, ts, key, n);
    var autoMap = (ld.__bmW5AutoPhon && typeof ld.__bmW5AutoPhon === 'object') ? ld.__bmW5AutoPhon : {};
    var out = new Array(n);
    for (var i = 0; i < n; i++){
      var rl = rawLines[i];
      var lobj = (Array.isArray(ld._lines) && ld._lines[i]) ? ld._lines[i] : null;
      var isArr = Array.isArray(rl);
      var text = isArr ? String(rl[1] == null ? '' : rl[1]) : String((rl && rl.text != null) ? rl.text : (rl && rl.t != null ? rl.t : ''));
      if (!text && lobj) text = String(lobj.text == null ? '' : lobj.text);
      var extras = (!isArr && rl && typeof rl === 'object') ? rl : {};
      var lextra = (lobj && typeof lobj === 'object') ? lobj : {};
      var pentry = phAligned ? phArr[i] : null;
      var pFromArr = Array.isArray(pentry) ? String(pentry[0] == null ? '' : pentry[0]) : (pentry == null ? '' : String(pentry));
      var pLang = Array.isArray(pentry) ? String(pentry[1] || '') : '';

      var lang = detectLang(text);
      /* W25：注音优先级——行内 phon / 已渲染 l.phon / 后端 phonetics 数组；假名行绝不用英文/拉丁伪注音 */
      var phRaw = extras.phon || extras.phonetic || extras.roma || extras.romaji || extras.roman || extras.pinyin
        || lextra.phon || lextra.phonetic || lextra.roma || lextra.romaji || lextra.roman || pFromArr || '';
      var phon = cleanPhon(text, phRaw, RE_KANA.test(text) ? 'ja' : (pLang || lang));
      var phonAuto = false;
      if (phon && autoMap[i] && phon === autoMap[i]) phonAuto = true;
      if (phonAuto && !RE_KANA.test(text) && !/[^\x00-\x7f]/.test(text)){ phon = ''; phonAuto = false; }
      if (RE_KANA.test(text)){
        lang = 'ja';
        if (!phon){ if (autoMap && autoMap[i]) delete autoMap[i]; phon = ''; phonAuto = false; }
      } else if (!phon && !RE_HAN.test(text) && !RE_HANGUL.test(text)){
        /* 仅俄/希/非纯 ASCII 拉丁变音等缺少后端注音时离线兜底；纯英文 transliterateAuto 返回空 */
        var auto = transliterateAuto(text, lang);
        if (auto){ phon = auto; phonAuto = true; autoMap[i] = auto; if (!lang || lang === 'other' || lang === 'en') lang = RE_CYR.test(text) ? 'ru' : (lang || 'en'); }
      }
      if (phonAuto && !autoMap[i]) autoMap[i] = phon;
      if (!lang || lang === 'other'){ if (phonAuto) lang = RE_CYR.test(text) ? 'ru' : (lang || 'en'); }

      /* 中文翻译（次级对照）：优先译文轨，其次行内 tr/trans/translation/cn 等字段 */
      var tr = '';
      if (transArr) tr = String(transArr[i] == null ? '' : transArr[i]).replace(/^\s+|\s+$/g, '');
      if (!tr){
        var exTr = extras.tr || extras.trans || extras.translation || extras.cn || extras.zh || '';
        if (!exTr && lextra) exTr = lextra.tr || lextra.trans || lextra.translation || lextra.cn || '';
        tr = String(exTr || '').replace(/^\s+|\s+$/g, '');
      }
      /* 译文与原文相同（中文歌常见的镜像译文）不重复显示 */
      if (tr && normCmp(tr) === normCmp(text)) tr = '';

      out[i] = { i: i, text: text, disp: cleanForDisplay(text), lang: lang, phon: phon, phonAuto: phonAuto, tr: tr };
    }
    if (autoMap && Object.keys(autoMap).length) ld.__bmW5AutoPhon = autoMap;
    return { lines: out, tag: 'm' + (++state.modelSeq) };
  }

  function cleanForDisplay(text){
    var b = bridge();
    if (b && typeof b.cleanText === 'function'){ try{ return String(b.cleanText(text) || '').trim(); }catch(e){} }
    return String(text == null ? '' : text).trim();
  }

  /* 把模型结果回填到歌词数据：旧渲染器(renderLyric / __bmGetStagePhonForLine / updateKtv / 壁纸推送) 也拿到同一份注音与译文 */
  function ensureDataAug(ld, model, key){
    var n = model.lines.length;
    if (!n) return;
    var arr = Array.isArray(ld.phonetics) ? ld.phonetics : null;
    var anyPhon = false;
    for (var a = 0; a < n; a++){ if (model.lines[a].phon){ anyPhon = true; break; } }
    var rebuilt = null;
    if (anyPhon && (!arr || arr.length !== n)){
      rebuilt = new Array(n);
      for (var i = 0; i < n; i++){
        var m = model.lines[i];
        rebuilt[i] = m.phon ? [m.phon, m.phonAuto ? 'ru' : (m.lang || '')] : null;
      }
    } else if (arr && arr.length === n){
      var out = arr.slice(), changed = false;
      for (var j = 0; j < n; j++){
        var pj = out[j];
        var pv = Array.isArray(pj) ? String(pj[0] == null ? '' : pj[0]) : (pj == null ? '' : String(pj));
        if (!pv && model.lines[j].phon){ out[j] = [model.lines[j].phon, model.lines[j].phonAuto ? 'ru' : (model.lines[j].lang || '')]; changed = true; }
      }
      if (changed) rebuilt = out;
    }
    if (rebuilt) ld.phonetics = rebuilt;

    /* 行对象直接补 phon，供旧 updateKtv / 壁纸推送 / 其它读 _lines 的逻辑使用 */
    if (Array.isArray(ld._lines)){
      for (var k = 0; k < ld._lines.length && k < n; k++){
        var lo = ld._lines[k], mk = model.lines[k];
        if (!lo || !mk) continue;
        if ((!lo.phon || !String(lo.phon).trim()) && mk.phon){
          lo.phon = mk.phon;
          lo.phonLang = mk.phonAuto ? 'ru' : (mk.lang || '');
        }
      }
    }
    /* 译文轨回填：让 __bmGetTranslationForLine / 核心默认渲染器也能读到同一份译文（不改 trState.on，由偏好同步） */
    var ts = window.__bmTrState || null;
    if (ts){
      var anyTr = false;
      for (var t = 0; t < n; t++){ if (model.lines[t].tr){ anyTr = true; break; } }
      if (anyTr){
        var usable = Array.isArray(ts.trans) && ts.trans.length === n && hasAny(ts.trans) && (!ts.key || !key || ts.key === key);
        if (!usable){
          ts.trans = model.lines.map(function(x){ return x.tr || ''; });
          if (key && (!ts.key || ts.key === key)) ts.key = key;
        }
      }
    }
  }

  function getModel(){
    var ld = lyricObjNow();
    if (!ld) return null;
    var key = curKeyNow();
    var ts = window.__bmTrState || null;
    var rawLines = (Array.isArray(ld.lines) && ld.lines.length) ? ld.lines : (Array.isArray(ld._lines) ? ld._lines : []);
    if (!rawLines.length) return null;
    var firstTxt = Array.isArray(rawLines[0]) ? String(rawLines[0][1] || '') : String((rawLines[0] && rawLines[0].text) || '');
    var last = rawLines[rawLines.length - 1];
    var lastTxt = Array.isArray(last) ? String(last[1] || '') : String((last && last.text) || '');
    var c = state.model;
    var tsRef = ts ? ts.trans : null;
    var tsKey = ts ? (ts.key || '') : '';
    var tsLen = ts && ts.trans ? ts.trans.length : -1;
    var phRef = ld.phonetics || null;
    if (c && c.ld === ld && c.linesRef === rawLines && c.firstTxt === firstTxt && c.lastTxt === lastTxt && c.len === rawLines.length
        && c.phRef === phRef && c.tsRef === tsRef && c.tsKey === tsKey && c.tsLen === tsLen && c.key === key){
      return c;
    }
    var model = buildModel(ld, key);
    model.ld = ld; model.linesRef = rawLines; model.firstTxt = firstTxt; model.lastTxt = lastTxt; model.len = rawLines.length;
    model.key = key; model.tsKey = tsKey; model.tsLen = tsLen;
    ensureDataAug(ld, model, key);
    model.phRef = ld.phonetics || null;
    model.tsRef = ts ? ts.trans : null;
    model.tsLen = ts && ts.trans ? ts.trans.length : -1;
    model.tsKey = ts ? (ts.key || '') : '';
    state.model = model;
    state.modelLd = ld;
    return model;
  }

  /* ---------------- DOM 写入工具：只在内容/显隐真的变化时才写，避免无意义重排 ---------------- */
  function setBlockEl(el, show, text, important){
    if (!el) return;
    var v = String(text == null ? '' : text);
    if (el.textContent !== v) el.textContent = v;
    var wantDisp = show ? 'block' : 'none';
    var pri = important ? 'important' : '';
    var cur = el.style.getPropertyValue('display');
    var curPri = el.style.getPropertyPriority('display');
    if (cur !== wantDisp || curPri !== pri){
      if (important) el.style.setProperty('display', wantDisp, 'important');
      else {
        if (show) el.style.removeProperty('display');
        else el.style.setProperty('display', 'none');
      }
    }
  }
  function setRowTrVisible(el, show){
    if (!el) return;
    if (show){
      if (el.style.getPropertyValue('display') !== '' || el.style.getPropertyPriority('display') !== '') el.style.removeProperty('display');
    } else {
      if (el.style.getPropertyValue('display') !== 'none' || el.style.getPropertyPriority('display') !== 'important') el.style.setProperty('display', 'none', 'important');
    }
  }
  function setTxtOnly(el, v){
    if (!el) return;
    var s = String(v == null ? '' : v);
    if (el.textContent !== s) el.textContent = s;
  }
  function trModeClass(){
    var m = (window.__bmTrState && window.__bmTrState.mode) || 'stack';
    return m === 'inline' ? 'bm-tr-inline' : (m === 'triple' ? 'bm-tr-triple' : 'bm-tr-stack');
  }

  /* ---------------- 视图 0：首页歌词列表 ---------------- */
  function patchMainList(model, mainSig){
    var box = $('lyricList');
    if (!box) return;
    var rows = box.querySelectorAll('.lyric-line');
    if (!rows.length) return;
    for (var i = 0; i < rows.length; i++){
      var row = rows[i];
      var idx = parseInt(row.getAttribute('data-i'), 10);
      if (isNaN(idx)) idx = i;
      var m = model.lines[idx] || null;
      if (!row.classList.contains('bm-ml-row')) row.classList.add('bm-ml-row');
      var langNow = m ? m.lang : 'other';
      if (row.getAttribute('data-bm-ml-lang') !== langNow) row.setAttribute('data-bm-ml-lang', langNow);

      var wrap = row.querySelector('.ll-wrap');
      /* 注音节点：优先复用 renderLyric 生成的 .uni-phon，缺则补建在原文前 */
      var phEl = row.querySelector('.uni-phon');
      if (!phEl){
        phEl = document.createElement('div');
        phEl.className = 'uni-phon fxs-univ-phon bm-w5-ml-phon';
        if (wrap && wrap.parentNode === row) row.insertBefore(phEl, wrap);
        else row.insertBefore(phEl, row.firstChild);
      }
      var phShow = !!(prefs.phon && m && m.phon);
      setBlockEl(phEl, phShow, phShow ? m.phon : '', true);
      if (m && m.phonAuto){ if (phEl.getAttribute('data-bm-ml-auto') !== '1') phEl.setAttribute('data-bm-ml-auto', '1'); }
      else if (phEl.hasAttribute('data-bm-ml-auto')) phEl.removeAttribute('data-bm-ml-auto');

      /* 翻译/对照节点：优先复用 renderLyric 生成的 .bm-lrc-tr，缺则补建在原文后 */
      var trEl = row.querySelector('.bm-lrc-tr');
      var trShow = !!(prefs.tr && m && m.tr);
      if (!trEl && trShow){
        trEl = document.createElement('div');
        trEl.className = 'bm-lrc-tr bm-w5-ml-tr ' + trModeClass();
        if (wrap && wrap.parentNode === row) row.insertBefore(trEl, wrap.nextSibling);
        else row.appendChild(trEl);
      }
      if (trEl){
        if (!trEl.classList.contains('bm-w5-ml-tr')) trEl.classList.add('bm-w5-ml-tr');
        if (trShow){
          /* 并排模式带分隔符，比较时忽略分隔符，避免无谓重写 */
          var curT = String(trEl.textContent || '');
          if (normCmp(curT.replace(/[｜|]/g, '')) !== normCmp(m.tr)) trEl.textContent = m.tr;
        }
        setRowTrVisible(trEl, trShow);
      }
      /* 三行多行模式的额外注音行由旧逻辑生成时，也按同一模型/开关同步 */
      var xph = row.querySelector('.bm-tr-phon-line');
      if (xph){
        if (phShow){ if (xph.textContent !== m.phon) xph.textContent = m.phon; setBlockEl(xph, true, m.phon, true); }
        else setBlockEl(xph, false, '', true);
      }
      row._bmW5Sig = mainSig;
      state.rowPatchCount++;
    }
  }

  /* ---------------- 视图 1/2/3/4：全屏经典 / KTV2 错开 / 背景大歌词 / K歌窗口 ---------------- */
  function updateBodyFlags(){
    var body = document.body;
    if (!body) return;
    var want = (prefs.orig ? 'o' : '-') + (prefs.phon ? 'p' : '-') + (prefs.tr ? 't' : '-');
    if (body.getAttribute('data-bm-ml') !== want) body.setAttribute('data-bm-ml', want);
    var off = !prefs.orig;
    if (body.classList.contains('bm-ml-orig-off') !== off) body.classList.toggle('bm-ml-orig-off', off);
    if (body.classList.contains('bm-ml-phon-off') !== !prefs.phon) body.classList.toggle('bm-ml-phon-off', !prefs.phon);
    if (body.classList.contains('bm-ml-tr-off') !== !prefs.tr) body.classList.toggle('bm-ml-tr-off', !prefs.tr);
  }

  function patchKtvLayer(st, cur, nxt){
    var kt = $('ktvLayer');
    if (!kt) return;
    var showNext = true;
    var b = bridge();
    if (b && b.fx && b.fx.showNext === false) showNext = false;
    if (st && st.style && st.style.showNext === false) showNext = false;
    var curDisp = cur ? cur.disp : '';
    var nxtDisp = nxt ? nxt.disp : '';

    /* 当前句主文字：与首页/全屏使用同一模型文本（若 MV 的 updateKtv 正在写，也保持同一内容） */
    if (cur){
      var baseEl = $('ktvBase'), fillEl = $('ktvFill'), innerEl = $('ktvInner');
      setTxtOnly(baseEl, curDisp);
      setTxtOnly(fillEl, curDisp);
      setTxtOnly(innerEl, curDisp);
    }
    if (nxt && showNext) setTxtOnly($('ktvNext'), nxtDisp);
    else if (!nxt && cur) setTxtOnly($('ktvNext'), '');

    /* 罗马音/音标行（统一由模型决定显隐） */
    var phEl = $('ktvPhon');
    var phShow = !!(cur && prefs.phon && cur.phon);
    if (phEl) setBlockEl(phEl, phShow, phShow ? cur.phon : '', true);

    /* K歌窗口译文行：缺则补建在注音行之后 */
    var trEl = $('bmW5KtvTr');
    if (!trEl){
      trEl = document.createElement('div');
      trEl.id = 'bmW5KtvTr';
      trEl.className = 'bm-w5-ktv-tr fxs-univ-tr';
      if (phEl && phEl.parentNode === kt) kt.insertBefore(trEl, phEl.nextSibling);
      else {
        var curBox = kt.querySelector('.ktv-cur');
        if (curBox && curBox.parentNode === kt) kt.insertBefore(trEl, curBox.nextSibling);
        else kt.appendChild(trEl);
      }
    }
    var trShow = !!(cur && prefs.tr && cur.tr);
    setBlockEl(trEl, trShow, trShow ? cur.tr : '', true);

    /* 进度：与核心状态共用同一份进度（--p），保证各界面同步 */
    if (st && cur){
      var pct = (Math.round(Number(st.progress || 0) * 1000) / 10).toFixed(1) + '%';
      if (kt._w5P !== pct){ kt._w5P = pct; kt.style.setProperty('--p', pct); }
    }
  }

  function patchLive(st, model){
    var curIdx = st ? Number(st.idx) : -1;
    var nxtIdx = st ? Number(st.nextIdx) : -1;
    var cur = (curIdx >= 0 && model.lines[curIdx]) ? model.lines[curIdx] : null;
    var nxt = (nxtIdx >= 0 && model.lines[nxtIdx]) ? model.lines[nxtIdx] : null;
    var b = bridge();
    var showNext = true;
    if (b && b.fx && b.fx.showNext === false) showNext = false;
    if (st && st.style && st.style.showNext === false) showNext = false;
    updateBodyFlags();

    var curPh = (cur && prefs.phon && cur.phon) ? cur.phon : '';
    var curTr = (cur && prefs.tr && cur.tr) ? cur.tr : '';
    var nxtPh = (showNext && nxt && prefs.phon && nxt.phon) ? nxt.phon : '';
    var nxtTr = (showNext && nxt && prefs.tr && nxt.tr) ? nxt.tr : '';

    /* 全屏经典 */
    setBlockEl($('fxStageCurPhon'), !!curPh, curPh, true);
    setBlockEl($('fxStageCurTr'), !!curTr, curTr, true);
    setBlockEl($('fxStageNextPhon'), !!nxtPh, nxtPh, true);
    setBlockEl($('fxStageNextTr'), !!nxtTr, nxtTr, true);
    /* 经典节点在 KTV2/切换排版期间处于隐藏态，也同步写入同一份进度 --p，保证任何时刻各视图进度一致 */
    if (st && cur){
      var pctFx = (Math.round(Number(st.progress || 0) * 1000) / 10).toFixed(1) + '%';
      var fxCurEl = $('fxStageCur'), fxFillEl = $('fxStageFill');
      if (fxCurEl && fxCurEl._w5P !== pctFx){ fxCurEl._w5P = pctFx; fxCurEl.style.setProperty('--p', pctFx); }
      if (fxFillEl && fxFillEl._w5P !== pctFx){ fxFillEl._w5P = pctFx; fxFillEl.style.setProperty('--p', pctFx); }
    }

    /* W60 唯一实例：#bk2* 第二套实例已删除，KTV2 的音标/译文不再单独写一套 DOM——
       可见行只有 #fxStageCur / #fxStageNextBlk，由 stageClassicView 统一写入。 */

    /* 背景大歌词 / 屏保 */
    setBlockEl($('bgLyrCurPhon'), !!curPh, curPh, true);
    setBlockEl($('bgLyrCurTr'), !!curTr, curTr, true);

    /* K歌窗口（MV/K歌） */
    patchKtvLayer(st, cur, nxt);
  }

  function tick(st){
    try{
      if (!state.coreRegistered) tryRegisterCore();
      if (!st) st = (window.BmLyricCore && window.BmLyricCore.state) || null;
      var ld = lyricObjNow();
      var model = getModel();
      if (!model || !model.lines.length){ return; }
      var box = $('lyricList');
      /* 首句数据已到但旧列表还没生成行时，兜底触发一次原渲染（受旧 renderLyric 去重保护） */
      if (box && !box.querySelector('.lyric-line') && !state.fbRender && (Date.now() - (state.fbAt || 0) > 2000)){
        var b = bridge();
        if (b && typeof b.renderLyric === 'function' && ld){
          state.fbRender = ld;
          state.fbAt = Date.now();
          setTimeout(function(){ try{ var b2 = bridge(); if (b2 && b2.renderLyric) b2.renderLyric(); }catch(e){} state.fbRender = null; }, 0);
        }
      }
      var mode = (window.__bmTrState && window.__bmTrState.mode) || 'stack';
      var mainSig = model.tag + '|' + (prefs.orig ? 1 : 0) + (prefs.phon ? 1 : 0) + (prefs.tr ? 1 : 0) + '|' + mode;
      var liveSig = mainSig + '|' + (st ? st.idx : -2) + '|' + (st ? st.nextIdx : -2) + '|' + (st ? st.layoutMode : '') + '|' + (st && st.style ? (st.style.showNext !== false ? 1 : 0) : 1);
      var firstRow = box ? box.firstElementChild : null;
      var mainDirty = (mainSig !== state.lastMainSig) || (firstRow && firstRow._bmW5Sig !== mainSig);
      /* 旧注音/对照开关与偏好短暂不一致时，持续兜底写 DOM，保证全屏/背景不会卡在旧状态 */
      var mismatch = !!(st && (!!st.phonOn !== !!prefs.phon || !!st.trOn !== !!prefs.tr));
      var liveDirty = (liveSig !== state.lastLiveSig) || mainDirty || mismatch;
      if (!mainDirty && !liveDirty) return;
      if (mainDirty){ patchMainList(model, mainSig); state.lastMainSig = mainSig; }
      if (liveDirty){ patchLive(st, model); state.lastLiveSig = liveSig; }
      state.patchCount++;
    }catch(e){ state.lastErr = String((e && e.message) || e); }
  }

  function invalidate(){
    state.lastMainSig = '';
    state.lastLiveSig = '';
    updateBodyFlags();
    try{ if (window.BmLyricCore && typeof window.BmLyricCore.kick === 'function') window.BmLyricCore.kick(true); }catch(e){}
    if (!window.BmLyricCore) { try{ tick(null); }catch(e){} }
  }

  /* ---------------- 与旧开关（注音按钮 / 中文对照）双向同步 ---------------- */
  function setLegacyTrOn(on){
    var ts = window.__bmTrState;
    if (!ts) return;
    on = !!on;
    ts.on = on;
    state.lastLegacyTr = on;
    try{ localStorage.setItem('bm_tr_on', on ? '1' : '0'); }catch(e){}
    try{
      document.body.classList.toggle('bm-tr-on', on);
      var modes = ['stack', 'inline', 'triple'];
      for (var i = 0; i < modes.length; i++){
        var cls = 'bm-tr-mode-' + modes[i];
        var want = on && (ts.mode || 'stack') === modes[i];
        if (document.body.classList.contains(cls) !== want) document.body.classList.toggle(cls, want);
      }
    }catch(e){}
    syncLegacyUi();
  }

  function syncLegacyUi(){
    try{
      var ts = window.__bmTrState;
      var on = !!(ts && ts.on);
      var btn = $('lfcTr');
      if (btn){
        if (btn.classList.contains('on') !== on) btn.classList.toggle('on', on);
        if (btn.getAttribute('aria-pressed') !== (on ? 'true' : 'false')) btn.setAttribute('aria-pressed', on ? 'true' : 'false');
      }
      var ck = $('bmTrOn');
      if (ck && ck.checked !== on) ck.checked = on;
    }catch(e){}
  }

  function syncLegacy(onlyKey){
    var b = bridge();
    var ts = window.__bmTrState || null;
    if ((!onlyKey || onlyKey === 'phon') && b){
      if (prefs.phon !== !!b.phonOn){
        if (prefs.phon){
          if (!state.pendingPhon){
            state.pendingPhon = true;
            /* 延迟到当前 tick 之外调用旧 setPhon(true)，避免主列表重建与本次遍历冲突 */
            setTimeout(function(){
              state.pendingPhon = false;
              try{
                var b2 = bridge();
                if (b2 && prefs.phon && !b2.phonOn){ b2.setPhon(true); state.lastLegacyPhon = true; }
              }catch(e){}
              invalidate();
            }, 0);
          }
        } else {
          try{ b.setPhon(false); state.lastLegacyPhon = false; }catch(e){}
        }
      }
    }
    if ((!onlyKey || onlyKey === 'tr') && ts){
      if (prefs.tr !== !!ts.on) setLegacyTrOn(prefs.tr);
    }
  }

  function setPref(key, val, opt){
    opt = opt || {};
    if (key !== 'orig' && key !== 'phon' && key !== 'tr') return;
    val = !!val;
    if (prefs[key] === val) return;
    prefs[key] = val;
    savePrefs();
    updateUi();
    if (!opt.fromLegacy) syncLegacy(key);
    if (key === 'orig') updateBodyFlags();
    invalidate();
  }

  function applyPrefsPatch(patch, opt){
    if (!patch || typeof patch !== 'object') return;
    var changed = false;
    var keys = ['orig', 'phon', 'tr'];
    for (var i = 0; i < keys.length; i++){
      var k = keys[i];
      if (typeof patch[k] === 'boolean' && prefs[k] !== patch[k]){ prefs[k] = patch[k]; changed = true; }
    }
    if (!changed) return;
    savePrefs();
    updateUi();
    if (!(opt && opt.fromLegacy)) syncLegacy();
    updateBodyFlags();
    invalidate();
  }

  function reloadPrefs(){
    prefs = loadPrefs();
    state.lastLegacyPhon = null;
    state.lastLegacyTr = null;
    updateUi();
    syncLegacy();
    updateBodyFlags();
    invalidate();
    return { orig: prefs.orig, phon: prefs.phon, tr: prefs.tr };
  }

  /* ---------------- 歌词工具入口的显隐开关 UI（巡检发现面板后注入，已注入不重复写） ---------------- */
  function chipHtml(k, idAttr){
    return '<button type="button" class="bm-w5-ml-chip" data-bm-ml="' + k + '"' + (idAttr ? ' id="' + idAttr + '"' : '') + ' aria-pressed="true">' + mlLabel(k, true) + '</button>';
  }
  var ML_BASE_LABEL = { orig: '原文', phon: '罗马音', tr: '中文对照' };
  function mlLabel(k, on){ return ML_BASE_LABEL[k] + ' ' + (on ? '开' : '关'); }

  function ensureUi(){
    /* 1) 歌词工具控制台（主入口）：放在面板 body 顶部 */
    var lcBody = document.querySelector('#bmLyricConsolePanel .bmlt-body');
    if (lcBody && !lcBody.querySelector('.bm-w5-ml-box')){
      var sec = document.createElement('section');
      sec.className = 'bmlt-sec bm-w5-ml-box';
      sec.setAttribute('data-bm-lc-sec', 'multi');
      sec.id = 'bmW5MlSec';
      sec.innerHTML = '<div class="bmlt-sec-t">多语言歌词显示（原文 / 罗马音 / 多语种对照）</div>'
        + '<div class="bm-w5-ml-chips">' + chipHtml('orig', 'bmW5MlOrig') + chipHtml('phon', 'bmW5MlPhon') + chipHtml('tr', 'bmW5MlTr') + '</div>'
        + '<div class="bm-w5-ml-langrow" style="display:flex;align-items:center;gap:6px;margin:2px 0 4px;font-size:11px;color:#8ea5cc">对照语种 <select id="bmW5MlLang" style="flex:1 1 auto;min-width:0;height:24px;border-radius:7px;background:rgba(9,14,26,.86);color:#eef4ff;border:1px solid rgba(140,175,235,.28);font-size:11px">'
        + '<option value="zh">中文（默认）</option><option value="en">English</option><option value="ja">日本語</option><option value="ko">한국어</option><option value="ru">Русский</option><option value="es">Español</option><option value="fr">Français</option><option value="de">Deutsch</option><option value="pt">Português</option><option value="it">Italiano</option><option value="vi">Tiếng Việt</option><option value="id">Bahasa Indonesia</option><option value="tr">Türkçe</option><option value="th">ไทย</option><option value="ar">العربية</option></select>'
        + '</div>'
        + '<div class="bmlt-hint bm-w5-ml-note" id="bmW5MlNote">默认全开（有数据时）：原文优先，罗马音/音标在上，所选语种译文作次级对照；多语种由后端多翻译员生成并缓存备案；偏好保存在本机。</div>';
      if (lcBody.firstChild) lcBody.insertBefore(sec, lcBody.firstChild); else lcBody.appendChild(sec);
    }
    var langSel = $('bmW5MlLang');
    if (langSel && !langSel.__bmW5Bound){
      langSel.__bmW5Bound = true;
      try{ langSel.value = state.trLang || 'zh'; }catch(e0){}
      langSel.addEventListener('change', function(){
        var lg = String(langSel.value || 'zh');
        state.trLang = lg; state.trFetchedKey = ''; state.trLoading = false;
        try{ localStorage.setItem('bm_w5_ml_lang', lg); }catch(e1){}
        window.__bmW5TransLang = { key: curKeyNow(), lang: 'zh', trans: null };
        fetchMlTrans(lg, true);
      });
    }
    /* 2) 通用字幕与注音设置弹窗 */
    var subBody = document.querySelector('#subCfgPop .subcfg-body');
    if (subBody && !subBody.querySelector('.bm-w5-ml-box')){
      var box = document.createElement('div');
      box.className = 'bm-w5-ml-box';
      box.innerHTML = '<div class="subcfg-title">多语言歌词显示</div><div class="bm-w5-ml-chips">'
        + chipHtml('orig') + chipHtml('phon') + chipHtml('tr') + '</div>'
        + '<div class="bm-w5-ml-note">原文 / 罗马音 / 中文对照显隐；默认全开，偏好本机保存。</div>';
      subBody.appendChild(box);
    }
    /* 3) 中外歌词对照弹窗 */
    var trPop = $('bmTrPop');
    if (trPop && !trPop.querySelector('.bm-w5-ml-box')){
      var tb = document.createElement('div');
      tb.className = 'bm-w5-ml-box';
      tb.innerHTML = '<div class="bm-w5-ml-title">多语言显示（原文 / 罗马音 / 中文翻译）</div><div class="bm-w5-ml-chips">'
        + chipHtml('orig') + chipHtml('phon') + chipHtml('tr') + '</div>';
      var reloadBtn = trPop.querySelector('.bmtr-reload');
      if (reloadBtn && reloadBtn.parentNode === trPop) trPop.insertBefore(tb, reloadBtn);
      else trPop.appendChild(tb);
    }
    updateUi();
  }

  function fetchMlTrans(lang, force){
    var key = curKeyNow();
    lang = String(lang || state.trLang || 'zh');
    if (!key || lang === 'zh'){ window.__bmW5TransLang = { key: key, lang: 'zh', trans: null }; invalidate(); return; }
    if (!force && state.trFetchedKey === (key + '|' + lang)) return;
    if (state.trLoading) return;
    state.trLoading = true;
    try{
      fetch('/api/lyrics_tr/' + encodeURIComponent(key) + '?lang=' + encodeURIComponent(lang) + (force ? '&force=1' : ''), { cache: 'no-store' })
        .then(function(r){ return r.json(); })
        .then(function(j){
          state.trLoading = false;
          if (curKeyNow() !== key || state.trLang !== lang) return;
          var arr = (j && j.ok && Array.isArray(j.trans)) ? j.trans : null;
          state.trFetchedKey = key + '|' + lang;
          window.__bmW5TransLang = { key: key, lang: lang, trans: arr, src: (j && j.src) || '', src_lang: (j && j.src_lang) || '' };
          invalidate();
        })
        .catch(function(){ state.trLoading = false; });
    }catch(e){ state.trLoading = false; }
  }

  function updateUi(){
    try{
      var list = document.querySelectorAll('[data-bm-ml]');
      for (var i = 0; i < list.length; i++){
        var b = list[i];
        var k = b.getAttribute('data-bm-ml');
        if (k !== 'orig' && k !== 'phon' && k !== 'tr') continue;
        var on = !!prefs[k];
        if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        if (b.getAttribute('aria-pressed') !== (on ? 'true' : 'false')) b.setAttribute('aria-pressed', on ? 'true' : 'false');
        var lb = mlLabel(k, on);
        if (b.textContent !== lb) b.textContent = lb;
      }
    }catch(e){}
  }

  /* 点击开关（捕获阶段先处理，避免被面板外点关闭/其它监听抢走） */
  document.addEventListener('click', function(e){
    try{
      var t = e.target;
      var b = t && t.closest ? t.closest('[data-bm-ml]') : null;
      if (!b) return;
      var k = b.getAttribute('data-bm-ml');
      if (k !== 'orig' && k !== 'phon' && k !== 'tr') return;
      e.preventDefault();
      e.stopPropagation();
      setPref(k, !prefs[k]);
    }catch(err){}
  }, true);

  /* ---------------- 注册到统一歌词内核（追加渲染器，不改核心） ---------------- */
  function tryRegisterCore(){
    var core = window.BmLyricCore;
    if (!core || typeof core.registerRenderer !== 'function') return false;
    if (state.coreRegistered) return true;
    if (core.renderers && core.renderers.w5MultiLangView){ state.coreRegistered = true; return true; }
    core.registerRenderer('w5MultiLangView', function(st){ tick(st); });
    state.coreRegistered = true;
    try{
      if (typeof core.on === 'function'){
        core.on('phon', function(v){
          state.lastLegacyPhon = !!v;
          if (prefs.phon !== !!v) setPref('phon', !!v, { fromLegacy: true });
          else { updateUi(); invalidate(); }
        });
      }
    }catch(e){}
    return true;
  }

  /* ---------------- 巡检（700ms）：注入开关 UI、同步旧开关变化、兜底注册/启动同步；无变化不写 DOM ---------------- */
  function patrol(){
    try{
      ensureUi();
      syncLegacyUi();
      if (!state.coreRegistered) tryRegisterCore();
      var b = bridge();
      if (b){
        var lp = !!b.phonOn;
        if (state.lastLegacyPhon === null) state.lastLegacyPhon = lp;
        else if (lp !== state.lastLegacyPhon){
          state.lastLegacyPhon = lp;
          /* 用户点了旧的注音按钮：同步到新偏好，保持全屏/背景/首页一致 */
          if (prefs.phon !== lp) setPref('phon', lp, { fromLegacy: true });
        }
        if (!state.bootDone){
          state.bootDone = true;
          syncLegacy();
          updateBodyFlags();
        }
      }
      var ts = window.__bmTrState;
      if (ts){
        var lt = !!ts.on;
        if (state.lastLegacyTr === null) state.lastLegacyTr = lt;
        else if (lt !== state.lastLegacyTr){
          state.lastLegacyTr = lt;
          /* 用户点了旧的中文对照开关：同步到新偏好 */
          if (prefs.tr !== lt) setPref('tr', lt, { fromLegacy: true });
        }
      }
      /* W14-L：多语种对照按当前曲目懒加载（中文为默认走旧译文轨，零额外请求） */
      if (state.trLang && state.trLang !== 'zh' && prefs.tr){
        var _k = curKeyNow();
        if (_k && state.trFetchedKey !== (_k + '|' + state.trLang)) fetchMlTrans(state.trLang, false);
      }
      /* 核心未就绪时也尝试直接渲染一次 */
      if (!window.BmLyricCore) tick(null);
    }catch(e){ state.lastErr = String((e && e.message) || e); }
  }

  updateBodyFlags();
  ensureUi();
  tryRegisterCore();
  /* 首次同步与渲染放到微任务/定时器，确保不阻塞页面首屏脚本 */
  setTimeout(function(){ patrol(); invalidate(); }, 60);
  setInterval(function(){ try{ patrol(); }catch(e){} }, 700);

  /* ---------------- 测试 / 调试 API ---------------- */
  window.__bmW5Multi = {
    version: '5.0.0',
    getPrefs: function(){ return { orig: !!prefs.orig, phon: !!prefs.phon, tr: !!prefs.tr }; },
    setPref: function(k, v){ setPref(k, !!v); return window.__bmW5Multi.getPrefs(); },
    setPrefs: function(p){ applyPrefsPatch(p); return window.__bmW5Multi.getPrefs(); },
    toggle: function(k){ setPref(k, !prefs[k]); return !!prefs[k]; },
    reloadPrefs: reloadPrefs,
    getModel: function(){
      var m = getModel();
      if (!m) return [];
      return m.lines.map(function(x){ return { i: x.i, text: x.text, disp: x.disp, lang: x.lang, phon: x.phon, phonAuto: !!x.phonAuto, tr: x.tr }; });
    },
    transliterate: transliterateCyrillic,
    transliterateAuto: transliterateAuto,
    setTransLang: function(lang){ state.trLang = String(lang || 'zh'); state.trFetchedKey = ''; try{ localStorage.setItem('bm_w5_ml_lang', state.trLang); }catch(e){} fetchMlTrans(state.trLang, true); return state.trLang; },
    getTransLang: function(){ return state.trLang; },
    detectLang: detectLang,
    trModeClass: trModeClass,
    refresh: function(){ invalidate(); return true; },
    getState: function(){
      return {
        init: !!window.__bmW5MultiInit,
        prefs: { orig: !!prefs.orig, phon: !!prefs.phon, tr: !!prefs.tr },
        key: curKeyNow(), hasModel: !!(state.model && state.model.lines && state.model.lines.length),
        modelTag: state.model ? state.model.tag : '',
        coreRegistered: !!state.coreRegistered,
        patchCount: state.patchCount, rowPatchCount: state.rowPatchCount,
        lastErr: state.lastErr, uiSec: !!$('bmW5MlSec'),
        bodyFlag: document.body ? document.body.getAttribute('data-bm-ml') : ''
      };
    }
  };
})();
