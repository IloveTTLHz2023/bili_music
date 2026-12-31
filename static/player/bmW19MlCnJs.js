
/* =========================================================================
 * Wave19/W20 · 语种自动适配多语言（逻辑）
 *
 * W20 用户更正（中文歌注音规则）：
 *   「拼音作为美观我还是需要的，就是注音这个东西。不要让它自动关闭，反正就是把这个东西做成选项嘛，
 *     你不能说让人没法操作了。」
 *   → 中文歌不再自动关闭拼音/注音：自动逻辑对中文歌只负责关闭「多余外文译文」；
 *     注音通道对中文歌保持用户设置（有拼音数据时默认开启 = 保持原有美观拼音；无拼音数据时不强开也不关），
 *     用户手动关/开注音在任何歌上都会生效并可持久化，切歌/刷新/自动校验都不会把它改回去。
 *
 * 目标 / 设计：
 *  A. 按当前歌词（优先）与歌名（兜底）语种自动决定多语言显示：
 *     - 中文原词 → 仅关闭多余外文译文；拼音/注音保留（desired.phon = 有拼音数据?true:不触碰）；
 *     - 日/韩/俄/英/其他语种 → 启用对应注音（有注音数据时）与译文对照；
 *     - 纯音乐/纯伴奏提示 → 保持既有状态不改；
 *     - 切歌/换歌词/换歌名时自动重新判定并复用既有 W5+W16-R 单内核渲染路径刷新。
 *  B. 手动覆盖优先且持久化（localStorage: bm_mlcn_prefs）：
 *     - 用户点任何注音/对照/多语种开关（首页底栏、歌词工具、全屏、K歌按钮、设置、弹窗芯片、
 *       对照语种选择）时记录该通道的手动选择，下一首不被自动覆盖；
 *     - 配置区提供「语种自动：开/关 / 恢复自动判断」按钮与状态胶囊：
 *       自动模式中文歌显示「自动（中文仅关译文 · 注音保留）」；手动时显示「手动（…）」或「… · 注音手动：开」。
 *  C. 配置入口补齐与状态一致：
 *     - 歌词工具多语言区缺失的「对照语种」下拉（#bmW5MlLang）自动补齐并绑定；
 *     - 在歌词工具多语言区、字幕注音弹窗、中外对照弹窗注入同一套自动/手动状态与恢复自动入口；
 *     - 歌词工具「注音」分类页、全屏歌词设置页的注音行旁同步显示自动/手动状态；
 *     - 注音按钮/复选框/内核状态由既有 setSubCfg(onPhonChanged) 与 __bmTrState 统一同步，
 *       本片段只做兜底同步，绝不另造第二套渲染/时钟，也不禁用/置灰任何注音入口。
 *  D. 兼容：不新增 rAF；仅 1 个 450ms 轻量巡检（无变化不写 DOM）+ 事件驱动重算；
 *     不改后端、不改 player.html 既有片段、不写用户数据；重复合入由窗口标志幂等保护。
 * ========================================================================= */
(function(){
  if (window.__bmW19MlCnInit) return;
  window.__bmW19MlCnInit = true;

  var VERSION = '20.0.0';
  var STORE_KEY = 'bm_mlcn_prefs';
  var LANG_LABEL = { zh:'中文', ja:'日文', ko:'韩文', ru:'俄文', en:'英文', other:'其他语种' };
  var LANG_OPTS = [['zh','中文（默认）'],['en','English'],['ja','日本語'],['ko','한국어'],['ru','Русский'],['es','Español'],['fr','Français'],['de','Deutsch'],['pt','Português'],['it','Italiano'],['vi','Tiếng Việt'],['id','Bahasa Indonesia'],['tr','Türkçe'],['th','ไทย'],['ar','العربية']];

  var RE_KANA = /[\u3040-\u30ff\u31f0-\u31ff]/;
  var RE_HANGUL = /[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f]/;
  var RE_CYR = /[\u0400-\u04ff]/;
  var RE_HAN = /[\u4e00-\u9fff\u3400-\u4dbf]/;
  var RE_LETTER = /[\u3040-\u30ff\u31f0-\u31ff\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f\u0400-\u04ff\u0370-\u03ff\u4e00-\u9fff\u3400-\u4dbfA-Za-z\u00c0-\u024f]/;
  var RE_CREDIT = /^\s*[（(\[【]?\s*(作词|作詞|作曲|编曲|編曲|填词|填詞|制作人|製作人|监制|監製|混音|母带|母帶|录音|錄音|吉他|贝斯|貝斯|鼓|键盘|鍵盤|和声|和聲|弦乐|弦樂|出品|发行|發行|企划|企劃|统筹|統籌|原唱|演唱|翻唱|策划|策劃|制作|製作|producer|produced|composed|arranged|lyric|lyrics|written|mixed|mastered|recorded)\s*[)）\]】]?\s*[:：\/]/i;
  var RE_INST = /^\s*[（(\[【]?\s*(纯音乐|純音樂|纯伴奏|伴奏|请欣赏|請欣賞|音乐|音樂|instrumental|inst\.?|music|间奏|間奏|前奏|尾奏|solo)\s*[)）\]】]?\s*[。.!！~～]*\s*$/i;

  var state = {
    auto: true,
    manual: { phon: null, tr: null },
    lastSeen: { phon: false, tr: false },
    userUntil: { phon: 0, tr: 0 },
    applying: false,
    applyingUntil: 0,
    lastKey: '', lastLdObj: null, ldKey: '',
    keyChangedAt: Date.now(), startAt: Date.now(), ldChangedAt: 0,
    ctx: null, det: null, detSig: '',
    applyTimer: 0, titleTimer: 0, verifyTimers: [],
    lastUiSig: '', lastErr: '', muteToastUntil: 0,
    ready: false
  };

  /* ---------------- 基础工具 ---------------- */
  function $(id){ return document.getElementById(id); }
  function curKeyNow(){
    try{ var b = window.__bmLyrBridge; if (b && b.curKey) return String(b.curKey); }catch(e){}
    try{ return String((window.__bmMain && window.__bmMain.curKey) || ''); }catch(e){ return ''; }
  }
  function lyricObjNow(){
    try{ var b = window.__bmLyrBridge; if (b && b.lyricObj) return b.lyricObj; }catch(e){}
    try{ return (window.__bmMain && window.__bmMain.lyricData) || null; }catch(e){ return null; }
  }
  function titleNow(){
    try{ var b = window.__bmLyrBridge; if (b && typeof b.titleText === 'function'){ var t = b.titleText(); if (t) return String(t); } }catch(e){}
    return '';
  }
  function curPhon(){
    try{ var b = window.__bmLyrBridge; if (b) return !!b.phonOn; }catch(e){}
    try{ return !!(window.BmLyricCore && window.BmLyricCore.state && window.BmLyricCore.state.phonOn); }catch(e){ return false; }
  }
  function curTr(){
    try{ return !!(window.__bmTrState && window.__bmTrState.on); }catch(e){ return false; }
  }

  /* ---------------- 偏好持久化（自动/手动） ---------------- */
  function loadSaved(){
    try{
      var raw = localStorage.getItem(STORE_KEY);
      if (!raw) return;
      var o = JSON.parse(raw);
      if (!o || typeof o !== 'object') return;
      if (typeof o.auto === 'boolean') state.auto = o.auto;
      if (o.manual && typeof o.manual === 'object'){
        state.manual.phon = (typeof o.manual.phon === 'boolean') ? o.manual.phon : null;
        state.manual.tr = (typeof o.manual.tr === 'boolean') ? o.manual.tr : null;
      }
    }catch(e){}
  }
  function save(){
    try{
      localStorage.setItem(STORE_KEY, JSON.stringify({
        v: 1, auto: !!state.auto,
        manual: { phon: state.manual.phon, tr: state.manual.tr }
      }));
    }catch(e){}
  }
  function setManual(ch, val){
    var nv = !!val;
    state.manual[ch] = nv;
    save();
    state.detSig = '';
    updateUi();
  }

  /* ---------------- 歌词行读取（只读 W5 统一模型；无则退回桥接行数组） ---------------- */
  function readLyricLines(){
    try{
      if (window.__bmW5Multi && typeof window.__bmW5Multi.getModel === 'function'){
        var m = window.__bmW5Multi.getModel();
        if (m && m.length){
          var out = new Array(m.length);
          for (var i = 0; i < m.length; i++){
            var x = m[i] || {};
            out[i] = { text: String(x.text == null ? '' : x.text), phon: String(x.phon == null ? '' : x.phon).trim(), tr: String(x.tr == null ? '' : x.tr).trim() };
          }
          return out;
        }
      }
    }catch(e){}
    try{
      var b = window.__bmLyrBridge || null;
      var raw = (b && b.lines) || [];
      var res = [];
      for (var k = 0; k < raw.length; k++){
        var r = raw[k];
        var t = Array.isArray(r) ? String(r[1] == null ? '' : r[1]) : String((r && (r.text != null ? r.text : r.t)) || '');
        var ph = (!Array.isArray(r) && r) ? String(r.phon || '') : '';
        var tr = (!Array.isArray(r) && r) ? String(r.tr || r.trans || r.translation || '') : '';
        res.push({ text: t, phon: String(ph).trim(), tr: String(tr).trim() });
      }
      return res;
    }catch(e){ return []; }
  }

  /* ---------------- 语种判定 ---------------- */
  function detectTextLang(texts){
    var s = Array.isArray(texts) ? texts.join('\n') : String(texts == null ? '' : texts);
    var kana = 0, hangul = 0, cyr = 0, han = 0, lat = 0, greek = 0;
    for (var i = 0; i < s.length; i++){
      var c = s.charCodeAt(i);
      if ((c >= 0x3040 && c <= 0x30ff) || (c >= 0x31f0 && c <= 0x31ff)) kana++;
      else if ((c >= 0xac00 && c <= 0xd7a3) || (c >= 0x1100 && c <= 0x11ff) || (c >= 0x3130 && c <= 0x318f)) hangul++;
      else if (c >= 0x0400 && c <= 0x04ff) cyr++;
      else if ((c >= 0x4e00 && c <= 0x9fff) || (c >= 0x3400 && c <= 0x4dbf)) han++;
      else if ((c >= 0x41 && c <= 0x5a) || (c >= 0x61 && c <= 0x7a) || (c >= 0x00c0 && c <= 0x024f)) lat++;
      else if (c >= 0x0370 && c <= 0x03ff) greek++;
    }
    /* 日文：只要有假名且占比不过低（兼顾汉字较多的歌词）；韩文：谚文为主；俄文：西里尔为主；中文：汉字≥拉丁一半 */
    if (kana > 0 && kana >= han * 0.06) return 'ja';
    if (hangul > 0 && hangul >= (han + lat) * 0.12) return 'ko';
    if (cyr > 0 && cyr >= lat * 0.5) return 'ru';
    if (han >= 4 && han >= lat * 0.5) return 'zh';
    if (lat >= 4) return 'en';
    if (han >= 1) return 'zh';
    if (kana > 0) return 'ja';
    if (hangul > 0) return 'ko';
    if (cyr > 0) return 'ru';
    if (greek > 0) return 'other';
    return 'other';
  }
  function titleHint(title){
    var t = String(title || '');
    if (!t) return '';
    if (RE_KANA.test(t)) return 'ja';
    if (RE_HANGUL.test(t)) return 'ko';
    if (RE_CYR.test(t)) return 'ru';
    if (RE_HAN.test(t)) return 'zh';
    if (/[A-Za-z\u00c0-\u024f]{2,}/.test(t)) return 'en';
    return '';
  }

  function isCreditText(t){ return RE_CREDIT.test(String(t || '')); }
  function isInstrumentalText(t){
    var s = String(t || '').replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
    if (!s) return false;
    if (RE_INST.test(s)) return true;
    /* 常见纯音乐提示行：「纯音乐，请欣赏」「纯伴奏 请欣赏」「请欣赏」等短句 */
    if (s.length <= 24 && /^(纯音乐|純音樂|纯伴奏|純伴奏|请欣赏|請欣賞|伴奏音乐|instrumental)/i.test(s)) return true;
    if (s.length <= 16 && /(纯音乐|純音樂|请欣赏|請欣賞|instrumental)/i.test(s)) return true;
    return false;
  }
  function desiredFor(lang, hasPhon){
    if (lang === 'zh'){
      /* Wave20 更正：中文歌不再自动关闭拼音/注音。
         自动逻辑对中文歌只管「多余外文译文」→ 关闭；注音保持用户设置：
         有拼音数据时默认保持/开启（拼音作为美观保留），无拼音数据时返回 null（不触碰，不强开也不自动关）。
         用户手动关（manual.phon=false）仍优先，任何情况下都不会被自动改写。 */
      return { phon: hasPhon ? true : null, tr: false };
    }
    if (!lang) return null;
    /* 日/韩/俄/英/其他语种：有注音数据才开注音，避免“注音开但无内容”的半开态；译文开启以触发既有拉取 */
    return { phon: !!hasPhon, tr: true };
  }

  function decide(ctx){
    var lines = (ctx && ctx.lines) || [];
    var content = [];
    var allInst = lines.length > 0;
    for (var i = 0; i < lines.length; i++){
      var raw = String(lines[i] && lines[i].text != null ? lines[i].text : '');
      var t = raw.replace(/\s+/g, ' ').replace(/^\s+|\s+$/g, '');
      if (!t) continue;
      if (isCreditText(t)) continue;
      if (allInst && !isInstrumentalText(t)) allInst = false;
      if (!RE_LETTER.test(t)) continue;
      content.push({ text: t, phon: String(lines[i].phon || '').trim(), tr: String(lines[i].tr || '').trim() });
    }
    if (!lines.length || !content.length){
      if (allInst) return { lang: '', hasLyrics: false, instrumental: true, hasPhon: false, hasTr: false, desired: null, source: 'instrumental' };
      var th = titleHint(ctx && ctx.title);
      if (th) return { lang: th, hasLyrics: false, instrumental: false, hasPhon: false, hasTr: false, desired: desiredFor(th, true), source: 'title' };
      return { lang: '', hasLyrics: false, instrumental: false, hasPhon: false, hasTr: false, desired: null, source: 'none' };
    }
    for (var k = 0; k < content.length; k++){
      if (!isInstrumentalText(content[k].text)) break;
      if (k === content.length - 1) return { lang: '', hasLyrics: false, instrumental: true, hasPhon: false, hasTr: false, desired: null, source: 'instrumental' };
    }
    var texts = [];
    var hasPhon = false, hasTr = false;
    for (var j = 0; j < content.length; j++){
      texts.push(content[j].text);
      if (content[j].phon) hasPhon = true;
      if (content[j].tr) hasTr = true;
    }
    var lang = detectTextLang(texts);
    var th2 = titleHint(ctx && ctx.title);
    /* 仅当“歌词看似中文但歌名明确是日/韩/俄文”时以歌名为准（如整首几乎全汉字的日文歌）；英文歌名不推翻中文歌词 */
    if (th2 && lang === 'zh' && (th2 === 'ja' || th2 === 'ko' || th2 === 'ru')) lang = th2;
    if (lang === 'other' && th2) lang = th2;
    return { lang: lang, hasLyrics: true, instrumental: false, hasPhon: hasPhon, hasTr: hasTr, desired: desiredFor(lang, hasPhon), source: 'lyrics' };
  }

  function autoBaseLabel(det){
    if (!det) return '自动（等待歌词）';
    if (det.instrumental) return '自动（纯音乐保持）';
    if (det.source === 'none') return '自动（等待歌词）';
    /* 中文歌：只自动关闭多余外文译文，拼音注音保留（用户设置/默认开启），不再显示“中文关闭” */
    if (det.lang === 'zh') return '自动（中文仅关译文 · 注音保留）';
    if (det.lang){
      var lbl = LANG_LABEL[det.lang] || '其他语种';
      if (det.desired && (det.desired.phon || det.desired.tr)) return '自动（' + lbl + '开启）';
      return '自动（' + lbl + '·暂无注音译文）';
    }
    return '自动（等待歌词）';
  }
  function statusText(det){
    if (!state.auto){
      var s0 = '手动（自动判断已关闭）';
      var p0 = [];
      if (state.manual.phon !== null) p0.push('注音：' + (state.manual.phon ? '开' : '关'));
      if (state.manual.tr !== null) p0.push('译文：' + (state.manual.tr ? '开' : '关'));
      if (p0.length) s0 += ' · ' + p0.join(' · ');
      return s0;
    }
    if (state.manual.phon !== null && state.manual.tr !== null){
      return '手动（注音：' + (state.manual.phon ? '开' : '关') + ' · 译文：' + (state.manual.tr ? '开' : '关') + '）';
    }
    var base = autoBaseLabel(det);
    if (state.manual.phon !== null) base += ' · 注音手动：' + (state.manual.phon ? '开' : '关');
    if (state.manual.tr !== null) base += ' · 译文手动：' + (state.manual.tr ? '开' : '关');
    return base;
  }

  /* ---------------- 应用（复用既有 W5 + 旧状态 + W16-R 内核同步链路） ---------------- */
  function muteToastGuard(){
    try{
      if (Date.now() > state.muteToastUntil) return;
      var el = $('toast');
      if (el && el.classList && el.classList.contains('show')){
        var tx = String(el.textContent || '');
        if (/注音已(开启|关闭)（全界面同步）/.test(tx)){ el.classList.remove('show'); el.textContent = ''; }
      }
    }catch(e){}
  }
  function syncPhonControls(v){
    v = !!v;
    try{
      var stb = $('btnStagePhon');
      if (stb){ stb.classList.toggle('on', v); var tx = v ? '注音：开' : '注音：关'; if (stb.textContent !== tx) stb.textContent = tx; }
      var pb = $('btnLyricPhon');
      if (pb){ pb.classList.toggle('on', v); var t2 = v ? '注音 开' : '注音'; if (pb.textContent !== t2) pb.textContent = t2; }
      var kp = $('btnKtvPhon'); if (kp) kp.classList.toggle('on', v);
      var po = $('fltPhonOn'); if (po && po.checked !== v) po.checked = v;
      var lc = $('lcpPhonOn'); if (lc && lc.checked !== v) lc.checked = v;
      var qs = document.querySelectorAll('[data-sub-cfg="phon"]');
      for (var i = 0; i < qs.length; i++){
        if (qs[i].type === 'checkbox' && qs[i].checked !== v) qs[i].checked = v;
        qs[i].classList.toggle('on', v);
      }
      var bs = document.querySelectorAll('[data-sub-phon-btn]');
      for (var j = 0; j < bs.length; j++){
        bs[j].classList.toggle('on', v);
        bs[j].setAttribute('aria-pressed', v ? 'true' : 'false');
        var lb = bs[j].getAttribute('data-sub-phon-label');
        if (lb) bs[j].textContent = lb.replace('{s}', v ? '开' : '关');
      }
      var lf = $('lfcPhon'); if (lf) lf.classList.toggle('has-on', v);
    }catch(e){}
  }
  function syncTrControls(v){
    v = !!v;
    try{
      var ck = $('bmTrOn'); if (ck && ck.checked !== v) ck.checked = v;
      var b = $('lfcTr'); if (b){ b.classList.toggle('on', v); b.setAttribute('aria-pressed', v ? 'true' : 'false'); }
      if (document.body) document.body.classList.toggle('bm-tr-on', v);
    }catch(e){}
  }
  function setPhonState(v){
    v = !!v;
    var prevApplying = state.applying;
    state.applying = true;
    try{
      /* 1) W5 多语言偏好（负责 body 标记与各视图补丁） */
      try{
        if (window.__bmW5Multi && typeof window.__bmW5Multi.getPrefs === 'function' && typeof window.__bmW5Multi.setPref === 'function'){
          var p = window.__bmW5Multi.getPrefs();
          if (p && p.phon !== v) window.__bmW5Multi.setPref('phon', v);
        }
      }catch(e){}
      /* 2) 旧注音状态（闭包 phoneticOn / localStorage bm_phonetic_on / 所有按钮与内核） */
      if (curPhon() !== v){
        try{
          if (window.__bmLyrBridge && typeof window.__bmLyrBridge.setPhon === 'function') window.__bmLyrBridge.setPhon(v);
          else if (window.BmLyricCore && typeof window.BmLyricCore.setPhonOn === 'function') window.BmLyricCore.setPhonOn(v);
        }catch(e){}
      }
      /* 3) 内核状态对齐 */
      try{
        if (window.BmLyricCore && window.BmLyricCore.state && !!window.BmLyricCore.state.phonOn !== v && typeof window.BmLyricCore.onPhonChanged === 'function'){
          window.BmLyricCore.onPhonChanged(v);
        }
      }catch(e){}
    } finally { state.applying = prevApplying; }
    syncPhonControls(v);
  }
  function setTrState(v){
    v = !!v;
    var prevApplying = state.applying;
    state.applying = true;
    try{
      /* 1) W5 多语言偏好 */
      try{
        if (window.__bmW5Multi && typeof window.__bmW5Multi.getPrefs === 'function' && typeof window.__bmW5Multi.setPref === 'function'){
          var p = window.__bmW5Multi.getPrefs();
          if (p && p.tr !== v) window.__bmW5Multi.setPref('tr', v);
        }
      }catch(e){}
      /* 2) 旧对照状态（__bmTrState.on / localStorage bm_tr_on / 与 W5 同步） */
      var ts = window.__bmTrState;
      if (ts && !!ts.on !== v){
        try{
          if (typeof window.__bmTrSetOn === 'function') window.__bmTrSetOn(v);
          else if (window.BmLyricCore && typeof window.BmLyricCore.setTrOn === 'function') window.BmLyricCore.setTrOn(v);
          else { ts.on = v; try{ localStorage.setItem('bm_tr_on', v ? '1' : '0'); }catch(e){} }
        }catch(e){}
      }
      /* 3) 外语歌开启译文但尚未拉取时，触发既有译文拉取（中文歌不会走到这里） */
      if (v){
        try{
          var k = curKeyNow();
          var ts2 = window.__bmTrState;
          if (k && typeof window.__bmTrFetch === 'function' && ts2){
            var have = Array.isArray(ts2.trans) && ts2.trans.length && ts2.key === k;
            if (!have && !ts2.loading) window.__bmTrFetch(k, false);
          }
        }catch(e){}
      }
    } finally { state.applying = prevApplying; }
    syncTrControls(v);
  }
  function refreshW5(){
    try{ if (window.__bmW5Multi && typeof window.__bmW5Multi.refresh === 'function') window.__bmW5Multi.refresh(); }catch(e){}
    try{ if (window.BmLyricCore && typeof window.BmLyricCore.kick === 'function') window.BmLyricCore.kick(true); }catch(e){}
  }

  function readCurrent(){
    var key = curKeyNow();
    var ld = lyricObjNow();
    var title = titleNow();
    var usable = !!(ld && (state.ldKey === key || !key || (ld.key && ld.key === key)));
    var lines = usable ? readLyricLines() : [];
    var ctx = { key: key, title: title, lines: lines, hasLines: lines.length > 0 };
    return { ctx: ctx, det: decide(ctx) };
  }

  function runApply(){
    state.applyTimer = 0;
    try{
      var cur = readCurrent();
      state.ctx = cur.ctx; state.det = cur.det;
      var det = cur.det;
      var wantP = null, wantT = null;
      if (state.auto){
        if (det.desired){
          wantP = state.manual.phon === null ? det.desired.phon : state.manual.phon;
          wantT = state.manual.tr === null ? det.desired.tr : state.manual.tr;
        } else {
          wantP = state.manual.phon; wantT = state.manual.tr;
        }
      } else {
        wantP = state.manual.phon; wantT = state.manual.tr;
      }
      var did = false;
      var prevApplying = state.applying;
      state.applying = true;
      try{
        if (wantP !== null && curPhon() !== wantP){ setPhonState(wantP); did = true; }
        if (wantT !== null && curTr() !== wantT){ setTrState(wantT); did = true; }
      } finally { state.applying = prevApplying; }
      state.lastSeen.phon = curPhon();
      state.lastSeen.tr = curTr();
      if (did){
        state.applyingUntil = Date.now() + 1200;
        state.muteToastUntil = Date.now() + 1500;
        setTimeout(muteToastGuard, 0);
        setTimeout(muteToastGuard, 80);
        refreshW5();
        scheduleVerify();
      }
      updateUi();
    }catch(e){ state.lastErr = String((e && e.message) || e); }
  }
  function scheduleApply(delay){
    if (state.applyTimer) return;
    state.applyTimer = setTimeout(runApply, (delay == null ? 0 : delay));
  }
  function scheduleVerify(){
    for (var i = 0; i < state.verifyTimers.length; i++){ try{ clearTimeout(state.verifyTimers[i]); }catch(e){} }
    state.verifyTimers = [];
    [180, 760].forEach(function(ms){
      state.verifyTimers.push(setTimeout(verifyOnce, ms));
    });
  }
  function verifyOnce(){
    try{
      if (!state.ready) return;
      if (Date.now() < state.userUntil.phon || Date.now() < state.userUntil.tr) return;
      var cur = readCurrent();
      state.ctx = cur.ctx; state.det = cur.det;
      var det = cur.det;
      var wantP = state.manual.phon, wantT = state.manual.tr;
      if (state.auto && det.desired){
        if (wantP === null) wantP = det.desired.phon;
        if (wantT === null) wantT = det.desired.tr;
      }
      var fixP = (wantP !== null && curPhon() !== wantP);
      var fixT = (wantT !== null && curTr() !== wantT);
      if (fixP || fixT){
        var prevApplying = state.applying;
        state.applying = true;
        try{
          if (fixP) setPhonState(wantP);
          if (fixT) setTrState(wantT);
        } finally { state.applying = prevApplying; }
        state.lastSeen.phon = curPhon();
        state.lastSeen.tr = curTr();
        state.applyingUntil = Date.now() + 500;
        refreshW5();
      }
      updateUi();
    }catch(e){ state.lastErr = String((e && e.message) || e); }
  }

  /* ---------------- 状态差异：区分用户手动 / 自动应用 / 外部（旧逻辑）变更 ---------------- */
  function syncFromExternal(now){
    var need = false;
    var p = curPhon();
    if (p !== state.lastSeen.phon){
      state.lastSeen.phon = p;
      if (now < state.userUntil.phon){ setManual('phon', p); }
      else if (now < state.applyingUntil){ /* 本模块自动应用，忽略 */ }
      else if (state.manual.phon !== null){ if (p !== state.manual.phon) need = true; }
      else if (state.auto) need = true;
      else setManual('phon', p);
    }
    var t = curTr();
    if (t !== state.lastSeen.tr){
      state.lastSeen.tr = t;
      if (now < state.userUntil.tr){ setManual('tr', t); }
      else if (now < state.applyingUntil){ }
      else if (state.manual.tr !== null){ if (t !== state.manual.tr) need = true; }
      else if (state.auto) need = true;
      else setManual('tr', t);
    }
    if (need) scheduleApply(20);
  }
  function markUser(ch){
    if (ch !== 'phon' && ch !== 'tr') return;
    state.userUntil[ch] = Date.now() + 1200;
  }

  /* ---------------- 用户手动覆盖入口（DOM 捕获 + 公开 API 包装） ---------------- */
  function toggleAuto(){
    var anyManual = (state.manual.phon !== null || state.manual.tr !== null);
    if (state.auto && !anyManual){
      /* 关闭自动：以当前实际状态作为手动选择并持久化 */
      state.auto = false;
      state.manual.phon = curPhon();
      state.manual.tr = curTr();
    } else {
      /* 恢复自动判断（自动开着但部分手动时，第一次点击即清除手动覆盖） */
      state.auto = true;
      state.manual.phon = null;
      state.manual.tr = null;
    }
    save();
    state.detSig = '';
    state.lastUiSig = '';
    updateUi();
    if (state.auto) scheduleApply(0);
  }
  function bindDom(){
    try{
      window.addEventListener('click', function(e){
        try{
          var t = e.target;
          if (!t || !t.closest) return;
          if (t.closest('[data-bm-mlcn-auto]')){
            e.preventDefault(); e.stopPropagation();
            toggleAuto();
            return;
          }
          if (t.closest('#lfcPhon')){
            /* 打开歌词工具「注音」分类页后尽快补上状态胶囊 */
            setTimeout(ensureUi, 40);
            setTimeout(ensureUi, 180);
            return;
          }
          if (t.closest('#btnStagePhon,#btnLyricPhon,#btnKtvPhon,#btnPhonToggle,[data-sub-phon-btn],[data-bm-ml="phon"]')) markUser('phon');
          if (t.closest('#bmTrOrigMain')){ markUser('tr'); markUser('phon'); }
          else if (t.closest('[data-bm-ml="tr"],#bmTrOrigUndo')) markUser('tr');
          if (t.closest('#btnStageLyrToolsBtn,#btnSubCfg')){ setTimeout(ensureUi, 120); setTimeout(ensureUi, 420); }
        }catch(err){}
      }, true);
      window.addEventListener('change', function(e){
        try{
          var t = e.target;
          if (!t || !t.matches) return;
          if (t.matches('#fltPhonOn,#lcpPhonOn,[data-sub-cfg="phon"]')) markUser('phon');
          if (t.matches('#bmTrOn')){
            markUser('tr');
            if (window.__bmTrState && window.__bmTrState.mode === 'triple') markUser('phon');
          }
          if (t.matches('input[name="bmTrMode"]') && t.value === 'triple') markUser('phon');
          if (t.matches('#bmW5MlLang')){ /* 语种选择在 ensureLangRow 的 change 里记手动；这里兜底 */ }
        }catch(err){}
      }, true);
    }catch(e){}
  }
  function wrapApis(){
    try{
      var w5 = window.__bmW5Multi;
      if (w5 && !w5.__bmW19Wrapped){
        w5.__bmW19Wrapped = true;
        ['setPref', 'toggle'].forEach(function(fn){
          var orig = w5[fn];
          if (typeof orig === 'function'){
            w5[fn] = function(k, v){
              if (!state.applying && (k === 'phon' || k === 'tr')) markUser(k);
              return orig.apply(this, arguments);
            };
          }
        });
        var origSetPrefs = w5.setPrefs;
        if (typeof origSetPrefs === 'function'){
          w5.setPrefs = function(p){
            if (!state.applying && p && typeof p === 'object'){
              if (typeof p.phon === 'boolean') markUser('phon');
              if (typeof p.tr === 'boolean') markUser('tr');
            }
            return origSetPrefs.apply(this, arguments);
          };
        }
      }
    }catch(e){}
    try{
      var core = window.BmLyricCore;
      if (core && !core.__bmW19Wrapped){
        core.__bmW19Wrapped = true;
        ['setPhonOn', 'togglePhon'].forEach(function(fn){
          var orig = core[fn];
          if (typeof orig === 'function'){
            core[fn] = function(){ if (!state.applying) markUser('phon'); return orig.apply(this, arguments); };
          }
        });
        var origST = core.setTrOn;
        if (typeof origST === 'function'){
          core.setTrOn = function(){ if (!state.applying) markUser('tr'); return origST.apply(this, arguments); };
        }
      }
    }catch(e){}
  }

  /* ---------------- 配置区 UI：自动/手动状态 + 恢复自动 + 补齐对照语种入口 ---------------- */
  function ensureAutoBox(box){
    if (!box) return;
    var boxEl = box.querySelector('.bm-mlcn-box');
    if (boxEl) return;
    boxEl = document.createElement('div');
    boxEl.className = 'bm-mlcn-box';
    boxEl.setAttribute('data-bm-mlcn-box', '1');
    boxEl.innerHTML = '<button type="button" class="bm-w5-ml-chip bm-mlcn-auto-chip" data-bm-mlcn-auto="1" data-mlcn-auto="1" aria-pressed="true" title="按当前歌词/歌名语种自动管理多语言：中文歌仅关闭多余外文译文，拼音注音保留用户设置（默认开启）；日/韩/俄/英等自动开启注音与译文；手动点过注音或对照后，点此可恢复自动判断">语种自动：开</button>'
      + '<span class="bm-mlcn-state" data-bm-mlcn-state="1" data-mlcn-mode="auto">自动（等待歌词）</span>';
    box.appendChild(boxEl);
    state.lastUiSig = '';
  }
  function ensureLangRow(sec){
    if (!sec) return;
    var sel = sec.querySelector('#bmW5MlLang');
    if (!sel){
      var opts = '';
      for (var i = 0; i < LANG_OPTS.length; i++) opts += '<option value="' + LANG_OPTS[i][0] + '">' + LANG_OPTS[i][1] + '</option>';
      var row = document.createElement('div');
      row.className = 'bm-w5-ml-langrow bm-mlcn-langrow';
      row.innerHTML = '<span>对照语种</span><select id="bmW5MlLang" aria-label="多语言对照目标语种">' + opts + '</select>';
      var note = sec.querySelector('#bmW5MlNote');
      if (note && note.parentNode === sec) sec.insertBefore(row, note);
      else sec.appendChild(row);
      sel = row.querySelector('#bmW5MlLang');
    }
    if (!sel) return;
    var saved = 'zh';
    try{ saved = localStorage.getItem('bm_w5_ml_lang') || 'zh'; }catch(e){}
    if (document.activeElement !== sel && sel.value !== saved){
      try{ sel.value = saved; }catch(e){}
    }
    if (!sel.__bmMlcnBound){
      sel.__bmMlcnBound = true;
      sel.addEventListener('change', function(){
        var lg = String(sel.value || 'zh');
        try{ localStorage.setItem('bm_w5_ml_lang', lg); }catch(e){}
        if (!sel.__bmW5Bound){
          try{
            if (window.__bmW5Multi && typeof window.__bmW5Multi.setTransLang === 'function') window.__bmW5Multi.setTransLang(lg);
            else window.__bmW5TransLang = { key: curKeyNow(), lang: 'zh', trans: null };
          }catch(e){}
        }
        /* 主动选择非中文对照语种=希望显示译文：记为译文手动开启并立即生效；选回中文默认不强行开 */
        if (lg !== 'zh'){
          state.manual.tr = true;
          save();
          state.userUntil.tr = Date.now() + 1500;
          scheduleApply(0);
        }
        state.detSig = '';
        updateUi();
      });
    }
  }
  function ensureInlineState(){
    try{
      var lcp = $('lcpPhonOn');
      if (lcp){
        var row = lcp.closest ? lcp.closest('.lcp-row') : null;
        if (row && !row.querySelector('[data-bm-mlcn-state]')){
          var sp = document.createElement('span');
          sp.className = 'bm-mlcn-state bm-mlcn-inline';
          sp.setAttribute('data-bm-mlcn-state', '1');
          sp.textContent = '自动（等待歌词）';
          row.appendChild(sp);
          state.lastUiSig = '';
        }
      }
      var flt = $('fltPhonOn');
      if (flt){
        var frow = flt.closest ? flt.closest('.flt-row') : null;
        if (frow && !frow.querySelector('[data-bm-mlcn-state]')){
          var sp2 = document.createElement('span');
          sp2.className = 'bm-mlcn-state bm-mlcn-inline';
          sp2.setAttribute('data-bm-mlcn-state', '1');
          sp2.textContent = '自动（等待歌词）';
          frow.appendChild(sp2);
          state.lastUiSig = '';
        }
      }
    }catch(e){}
  }
  function ensureUi(){
    try{
      var boxes = document.querySelectorAll('#bmLyricConsolePanel .bm-w5-ml-box, #subCfgPop .bm-w5-ml-box, #bmTrPop .bm-w5-ml-box');
      for (var i = 0; i < boxes.length; i++) ensureAutoBox(boxes[i]);
      var sec = $('bmW5MlSec');
      if (sec) ensureLangRow(sec);
      ensureInlineState();
      updateUi();
    }catch(e){}
  }

  function updateUi(){
    try{
      var det = state.det || null;
      var text = statusText(det);
      var anyManual = (state.manual.phon !== null || state.manual.tr !== null);
      var mode = !state.auto ? 'manual' : (anyManual ? 'mixed' : 'auto');
      var autoTxt = state.auto ? (anyManual ? '恢复自动判断' : '语种自动：开') : '语种自动：关';
      state.lastUiSig = [text, autoTxt, mode, det ? (det.lang || '') : ''].join('|');
      updateButtonTitles(det, text, mode);
      var states = document.querySelectorAll('[data-bm-mlcn-state]');
      for (var i = 0; i < states.length; i++){
        var el = states[i];
        if (el.textContent !== text) el.textContent = text;
        el.setAttribute('data-mlcn-mode', mode);
        if (det && det.lang) el.setAttribute('data-mlcn-lang', det.lang); else el.removeAttribute('data-mlcn-lang');
        var tip = text + (anyManual && state.auto ? '（点击上方按钮恢复自动判断）' : '');
        if (el.title !== tip) el.title = tip;
      }
      var autos = document.querySelectorAll('[data-bm-mlcn-auto]');
      for (var j = 0; j < autos.length; j++){
        var b = autos[j];
        b.classList.toggle('on', !!state.auto);
        b.setAttribute('aria-pressed', state.auto ? 'true' : 'false');
        b.setAttribute('data-mlcn-auto', state.auto ? '1' : '0');
        if (b.textContent !== autoTxt) b.textContent = autoTxt;
        var bt = state.auto ? (anyManual ? '已手动覆盖部分通道，点击清除手动并恢复自动判断' : '自动判断已开启（中文歌仅关闭多余外文译文，拼音注音保留用户设置；日/韩/俄/英等自动开启注音与译文），点击可切换为手动') : '自动判断已关闭，点击恢复按语种自动判断';
        if (b.title !== bt) b.title = bt;
      }
      if (document.body){
        if (document.body.getAttribute('data-bm-mlcn-lang') !== (det && det.lang ? det.lang : '')) document.body.setAttribute('data-bm-mlcn-lang', det && det.lang ? det.lang : '');
        if (document.body.getAttribute('data-bm-mlcn-mode') !== mode) document.body.setAttribute('data-bm-mlcn-mode', mode);
      }
    }catch(e){}
  }
  function updateButtonTitles(det, text, mode){
    try{
      var st = $('btnStagePhon');
      if (st){
        var t = '开关罗马音注音（主界面/K歌/全屏/壁纸同步） · ' + text;
        if (st.title !== t) st.title = t;
        if (st.getAttribute('data-mlcn-mode') !== mode) st.setAttribute('data-mlcn-mode', mode);
        var lg = det && det.lang ? det.lang : '';
        if (lg){ if (st.getAttribute('data-mlcn-lang') !== lg) st.setAttribute('data-mlcn-lang', lg); }
        else if (st.hasAttribute('data-mlcn-lang')) st.removeAttribute('data-mlcn-lang');
      }
      var lp = $('btnLyricPhon');
      if (lp){ var t2 = '注音开关 · ' + text; if (lp.title !== t2) lp.title = t2; }
      var kp = $('btnKtvPhon');
      if (kp){ var t3 = '显示 / 隐藏 K 歌注音 · ' + text; if (kp.title !== t3) kp.title = t3; }
    }catch(e){}
  }

  /* ---------------- 轻量巡检（唯一 450ms 定时器；无变化不写 DOM） ---------------- */
  function patrol(){
    try{
      var now = Date.now();
      muteToastGuard();
      if (!state.wrappedDone){ wrapApis(); state.wrappedDone = true; }
      ensureUi();
      syncFromExternal(now);
      var key = curKeyNow(), ld = lyricObjNow(), title = titleNow();
      if (ld !== state.lastLdObj){ state.lastLdObj = ld; state.ldKey = key; state.ldChangedAt = now; }
      if (key !== state.lastKey){ state.lastKey = key; state.keyChangedAt = now; }
      var cur = readCurrent();
      state.ctx = cur.ctx; state.det = cur.det;
      var det = cur.det;
      var modeP = state.manual.phon === null ? '-' : (state.manual.phon ? '1' : '0');
      var modeT = state.manual.tr === null ? '-' : (state.manual.tr ? '1' : '0');
      var sig = [key, state.ldKey === key ? '1' : '0', cur.ctx.hasLines ? '1' : '0', title || '',
        det.lang, det.instrumental ? '1' : '0', det.hasPhon ? '1' : '0', det.hasTr ? '1' : '0', det.source,
        state.auto ? '1' : '0', modeP, modeT].join('|');
      if (sig !== state.detSig){
        state.detSig = sig;
        if (!cur.ctx.hasLines && title && (now - Math.max(state.keyChangedAt, state.startAt) < 480)){
          /* 刚切歌、歌词还没到：先按歌名兜底但延迟半秒，避免被本地化中文歌名瞬间误判而闪烁 */
          if (state.titleTimer) clearTimeout(state.titleTimer);
          state.titleTimer = setTimeout(function(){ state.titleTimer = 0; scheduleApply(0); }, 500);
        } else {
          if (cur.ctx.hasLines && state.titleTimer){ clearTimeout(state.titleTimer); state.titleTimer = 0; }
          scheduleApply(0);
        }
      }
      updateUi();
    }catch(e){ state.lastErr = String((e && e.message) || e); }
  }

  /* ---------------- 启动 ---------------- */
  loadSaved();
  try{
    state.lastSeen.phon = curPhon();
    state.lastSeen.tr = curTr();
    state.lastKey = curKeyNow();
    state.lastLdObj = lyricObjNow();
    state.ldKey = state.lastKey;
  }catch(e){}
  state.ready = true;
  wrapApis();
  state.wrappedDone = true;
  bindDom();
  updateUi();
  ensureUi();
  setTimeout(function(){ try{ patrol(); }catch(e){} scheduleApply(0); }, 90);
  setTimeout(function(){ try{ patrol(); }catch(e){} }, 380);
  setInterval(function(){ try{ patrol(); }catch(e){} }, 450);

  /* ---------------- 调试 / 测试 API ---------------- */
  window.__bmW19MlCn = {
    version: VERSION,
    getState: function(){
      var det = state.det || null;
      var w5p = null;
      try{ if (window.__bmW5Multi && window.__bmW5Multi.getPrefs) w5p = window.__bmW5Multi.getPrefs(); }catch(e){}
      return {
        init: true,
        auto: !!state.auto,
        manual: { phon: state.manual.phon, tr: state.manual.tr },
        lang: det ? (det.lang || '') : '',
        instrumental: !!(det && det.instrumental),
        hasLyrics: !!(det && det.hasLyrics),
        hasPhon: !!(det && det.hasPhon),
        hasTr: !!(det && det.hasTr),
        /* phon 允许 null：中文歌且无拼音数据时表示“注音通道不自动触碰（不强制开也不自动关）” */
        desired: det && det.desired ? { phon: det.desired.phon === null ? null : !!det.desired.phon, tr: !!det.desired.tr } : null,
        source: det ? (det.source || '') : '',
        statusText: statusText(det),
        mode: !state.auto ? 'manual' : ((state.manual.phon !== null || state.manual.tr !== null) ? 'mixed' : 'auto'),
        key: curKeyNow(),
        current: {
          phon: curPhon(), tr: curTr(),
          w5: w5p,
          corePhon: !!(window.BmLyricCore && window.BmLyricCore.state && window.BmLyricCore.state.phonOn),
          coreTrOn: !!(window.BmLyricCore && window.BmLyricCore.state && window.BmLyricCore.state.trOn),
          localPhon: (function(){ try{ return localStorage.getItem('bm_phonetic_on'); }catch(e){ return null; } })(),
          localTr: (function(){ try{ return localStorage.getItem('bm_tr_on'); }catch(e){ return null; } })()
        },
        lastErr: state.lastErr
      };
    },
    getSaved: function(){ try{ return JSON.parse(localStorage.getItem(STORE_KEY) || 'null'); }catch(e){ return null; } },
    toggleAuto: function(){ toggleAuto(); return window.__bmW19MlCn.getState(); },
    setAuto: function(on){
      state.auto = !!on;
      if (!state.auto){ state.manual.phon = curPhon(); state.manual.tr = curTr(); }
      else { state.manual.phon = null; state.manual.tr = null; }
      save(); state.lastUiSig = ''; state.detSig = '';
      updateUi(); scheduleApply(0);
      return window.__bmW19MlCn.getState();
    },
    detectTextLang: detectTextLang,
    titleHint: titleHint,
    decide: function(texts, opt){
      opt = opt || {};
      var arr = [];
      (texts || []).forEach(function(t){
        if (typeof t === 'string') arr.push({ text: t, phon: opt.phon ? 'p' : '', tr: opt.tr ? 't' : '' });
        else if (t && typeof t === 'object') arr.push(t);
      });
      return decide({ lines: arr, title: opt.title || '' });
    },
    refresh: function(){ state.detSig = ''; scheduleApply(0); return true; },
    patrol: function(){ try{ patrol(); }catch(e){} return true; },
    markUser: markUser
  };
})();
