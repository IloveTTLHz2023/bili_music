
(function(){
  if (window.__bmW22SettingsInit) return;
  window.__bmW22SettingsInit = true;
  'use strict';

  var VERSION = 'w22-1.0';
  var TABS = ['fx', 'lyric', 'play', 'perf', 'sys'];
  var TAB_LABEL = { fx: '画面', lyric: '歌词', play: '播放与队列', perf: '性能与监控', sys: '系统与账号' };
  var CAT2TAB = { look: 'fx', fx: 'fx', lyric: 'lyric', play: 'play', perf: 'perf', monitor: 'perf', sys: 'sys', system: 'sys' };
  var ERRORS = [];
  function logErr(e){ try{ ERRORS.push(String((e && e.message) || e || 'err').slice(0, 220)); if (ERRORS.length > 30) ERRORS.shift(); }catch(_e){} }
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function toast(msg){
    try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg), 1600); return; } }catch(e){}
    try{ if (typeof window.toast === 'function'){ window.toast(String(msg), 1600); return; } }catch(e2){}
  }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function lsGet(k, d){
    try{
      var b = window.__bmLyrBridge, L = b && b.LS;
      if (L) return L.get(k, d);
      var raw = localStorage.getItem('bm_' + k);
      return raw == null ? d : JSON.parse(raw);
    }catch(e){ return d; }
  }
  function lsSet(k, v){
    try{
      var b = window.__bmLyrBridge, L = b && b.LS;
      if (L){ L.set(k, v); return; }
      localStorage.setItem('bm_' + k, JSON.stringify(v));
    }catch(e){}
  }
  function setCls(el, c, on){ if (el && el.classList && el.classList.contains(c) !== !!on){ try{ el.classList.toggle(c, !!on); }catch(e){} } }
  function setVar(el, k, v){ if (el && el.style && el.style.getPropertyValue(k) !== v){ try{ el.style.setProperty(k, v); }catch(e){} } }
  function delVar(el, k){ if (el && el.style && el.style.getPropertyValue(k) !== ''){ try{ el.style.removeProperty(k); }catch(e){} } }

  var W = { _booted: false, _tries: 0, _focusT: 0 };
  var lastTab = 'fx';

  /* ============================ 1) 模板 HTML（所有 id 字面量全局唯一） ============================ */
  function themeDotsHtml(){
    var THEMES = [
      ['nebula', '星夜', 'linear-gradient(135deg,#0b1830,#2a6fa8)'],
      ['sakura', '樱粉', 'linear-gradient(135deg,#3a1530,#fb7299)'],
      ['ocean', '海盐', 'linear-gradient(135deg,#0b2a33,#3be3c8)'],
      ['ember', '暖金', 'linear-gradient(135deg,#33200b,#ffb347)'],
      ['crimson', '绯红', 'linear-gradient(135deg,#330b14,#ff5f6e)'],
      ['mood', '随歌情绪', 'linear-gradient(135deg,#5ef2ff,#fb7299,#b98bff)']
    ];
    return THEMES.map(function(t){
      return '<button type="button" class="w18-theme-dot" data-w14-theme="' + t[0] + '" title="主题：' + t[1] + '" aria-label="主题：' + t[1] + '" style="background:' + t[2] + '"></button>';
    }).join('');
  }

  function fontOptsHtml(){
    var F = [
      ['sys', '系统黑体'], ['yahei', '微软雅黑'], ['song', '宋体'], ['kai', '楷体'],
      ['yuan', '圆体'], ['li', '隶书'], ['ping', '苹方']
    ];
    return F.map(function(f){ return '<option value="' + f[0] + '">' + f[1] + '</option>'; }).join('');
  }
  function ffSel(scene){
    return '<select data-bm25-ff="' + scene + '" aria-label="场景字体族">' + fontOptsHtml() + '</select>';
  }
  function fontRow(scene, label, sw, colorInp, extra){
    return '<div class="bm25-font-row" data-bm25-scene="' + scene + '">'
      + '<span class="bm25-fscene">' + label + '</span>'
      + '<div>' + ffSel(scene) + '</div>'
      + '<div class="bm25-sz-box"><input type="range" data-bm25-fs="' + scene + '" ' + sw + '><b class="bm25-fval" data-bm25-fsv="' + scene + '"></b></div>'
      + '<div>' + (colorInp || '<span class="bm25-fnote">—</span>') + (extra || '') + '</div>'
      + '</div>';
  }
  function strokeBox(scene){
    return '<div class="bm25-sw-box"><input type="range" data-bm25-sw="' + scene + '" min="0" max="12" step="0.5" title="描边粗细（px）"><input type="color" data-bm25-sc="' + scene + '" title="描边颜色"><b class="bm25-swv" data-bm25-swv="' + scene + '"></b></div>';
  }

  function paneFx(){
    var fsRow = fontRow('fs', '全屏歌词', 'min="20" max="110" step="1" value="38"', strokeBox('fs'), '<div class="bm25-fsub">全屏字号请去全屏舞台「歌词设置」</div>')
      .replace('class="bm25-font-row"', 'class="bm25-font-row bm26-xspace-hide"');
    return ''
      + '<section class="w18-pane on" data-w22-pane="fx" data-w18-pane="fx" role="tabpanel" aria-label="画面">'
      +   '<div class="w18-grid2">'
      +     '<section class="w18-card" id="w22CardTheme">'
      +       '<div class="w18-ct">统一外观 · 透明度 · 渐变强度<span class="bm26-scope-pill">全站面板与列表</span></div>'
      +       '<div id="bmW25UiSkinHostFx"></div>'
      +       '<details class="bm25-more" style="margin-top:6px"><summary>主题自动配色与背景视频模糊（2 项）</summary><div class="w22-moved" id="w22MovedRows"></div></details>'
      +       '<details class="bm25-more"><summary>高级透明度上限与原四路透明度面板（5 项）</summary>'
      +         '<div class="w22-row"><span>最大背景不透明度上限</span><input type="range" data-bm25-w1rng="maxAlpha" min="0" max="100" step="1" style="flex:1;accent-color:#5ef2ff"><b class="w18-val" data-bm25-w1val="maxAlpha">100%</b></div>'
      +         '<div class="w22-row"><span>文字可读性下限</span><input type="range" data-bm25-w1rng="minText" min="0" max="100" step="1" style="flex:1;accent-color:#5ef2ff"><b class="w18-val" data-bm25-w1val="minText">0%</b></div>'
      +         '<div class="w22-row"><span>纯色遮罩浓度</span><input type="range" data-bm25-w1rng="maskAlpha" min="0" max="100" step="1" style="flex:1;accent-color:#5ef2ff"><b class="w18-val" data-bm25-w1val="maskAlpha">0%</b></div>'
      +         '<div class="w22-row"><span>背景模式</span><div class="w18-btns"><button type="button" class="w18-btn" data-bm25-w1mode="glass">毛玻璃</button><button type="button" class="w18-btn" data-bm25-w1mode="solid">纯色</button><button type="button" class="w18-btn" data-bm25-w1mode="both">玻璃+纯色</button></div></div>'
      +         '<div class="w22-row"><span>原四路独立与预设弹层</span><button type="button" class="w18-btn w22-go" data-w14-open="alpha">打开原透明度面板 →</button></div>'
      +       '</details>'
      +       '<div class="w22-row" style="margin-top:6px"><span>首页布局模板 / 槽位 / 评论版式</span><button type="button" class="w18-btn pri" data-w24-open-uni="1">首页布局与模板 →</button></div>'
      +     '</section>'
      +     '<section class="w18-card" id="bmW26UiFontSkinCard">'
      +       '<div class="w18-ct">字体外观与文字皮肤<span class="bm26-scope-pill home">不含全屏歌词字号</span></div>'
      +       '<div class="w18-tip" style="margin:4px 0 6px">界面文字、首页歌词、K 歌歌词、播放栏标题、弹幕与终端字体在这里单独或联动设置。</div>'
      +       '<details class="bm25-more" style="margin-top:4px"><summary>展开字体族 / 字号 / 描边 / 终端等宽字体设置</summary>'
      +         '<div id="bm25-font-unified-card">'
      +           '<div class="bm25-font-top">'
      +             '<div class="bm25-ftop-item"><label class="bm25-fchk"><input type="checkbox" id="bm25-font-link-family" checked>统一字体族（界面/歌词字族联动）</label><select id="bm25-font-family" aria-label="全局字体族">' + fontOptsHtml() + '</select></div>'
      +             '<div class="bm25-ftop-item"><label class="bm25-fchk"><input type="checkbox" id="bm25-font-link-stroke" checked>统一描边颜色</label><input type="color" id="bm25-font-stroke-color" value="#0a1020" aria-label="全局描边颜色"></div>'
      +             '<div class="bm25-ftop-item"><label class="bm25-fchk"><input type="checkbox" id="bm25-font-link-size">字号倍率联动（不含全屏歌词）</label><input type="range" class="bm25-fg-scl" id="bm25-font-global-scale" min="60" max="180" step="5" value="100" aria-label="全局字号倍率"><b class="bm25-fval" id="bm25-font-global-scale-val">100%</b></div>'
      +           '</div>'
      +           '<div class="bm25-font-row bm25-font-head"><span>场景</span><span>字体族</span><span>字号 / 缩放</span><span>描边 / 说明</span></div>'
      +           fontRow('ui', 'UI 界面文字', 'min="80" max="130" step="5" value="100"', '<span class="bm25-fnote">小字免描边（阴影可读）</span>', '')
      +           fontRow('home', '首页歌词', 'min="12" max="60" step="1" value="20"', strokeBox('home'), '')
      +           fsRow
      +           '<div class="bm25-font-row" data-bm25-scene="ktv">'
      +             '<span class="bm25-fscene">K 歌歌词</span>'
      +             '<div><select data-bm25-ff="ktv" aria-label="K歌字体族"><option value="ktv">KTV 琥珀</option><option value="hei">黑体</option><option value="kai">楷体</option><option value="li">隶书</option><option value="yuan">圆体</option><option value="song">宋体</option></select></div>'
      +             '<div class="bm25-sz-box"><input type="range" data-bm25-fs="ktv" min="20" max="100" step="1" value="38"><b class="bm25-fval" data-bm25-fsv="ktv">38px</b></div>'
      +             '<div>' + strokeBox('ktv') + '</div>'
      +           '</div>'
      +           fontRow('pb', '播放栏/标题', 'min="11" max="24" step="1" value="14"', '<span class="bm25-fnote">底栏对比色免描边</span>', '')
      +           '<div class="bm25-font-row" data-bm25-scene="dm">'
      +             '<span class="bm25-fscene">弹幕</span><span class="bm25-fnote">画布原生字形</span>'
      +             '<div class="bm25-sz-box"><input type="range" data-bm25-fs="dm" min="0.6" max="1.6" step="0.05" value="1"><b class="bm25-fval" data-bm25-fsv="dm">1.0x</b></div>'
      +             '<div><div class="bm25-sw-box"><span class="bm25-fnote">不透明</span><input type="range" data-bm25-dmop="1" min="0.2" max="1" step="0.05" value="0.9" aria-label="弹幕不透明度"><b class="bm25-swv" data-bm25-dmopv="1">90%</b></div></div>'
      +           '</div>'
      +           '<div class="bm25-font-row"><span class="bm25-fscene">终端监控</span>'
      +             '<div><select id="bm25-term-font-sel" aria-label="终端等宽字体"><option value="consolas">Consolas</option><option value="cascadia">Cascadia Mono</option><option value="jetbrains">JetBrains Mono</option></select></div>'
      +             '<span class="bm25-fnote">等宽固定，随卡片缩放</span><div class="bm25-fsub">进度条 [████] 需等宽对齐，不参与比例字体</div></div>'
      +           '<div class="bm25-fsub" style="margin-top:6px">提示：未调整前不会覆写当前字体配置；改动后立即生效并自动记住。全屏歌词字号与换句动效只在全屏舞台左上角「歌词设置」调整（原全屏字号行已在页内隐藏保留，不再跨空间重复）。</div>'
      +         '</div>'
      +       '</details>'
      +       '<div class="w18-tip" style="margin-top:6px">全屏歌词外观不在此跨空间串改：进入全屏舞台后点左上角「歌词设置」调全屏字号与换句动效。</div>'
      +     '</section>'
      +   '</div>'
      +   '<details class="bm25-more bm26-page-fold"><summary>舞台 / 首页 画面特效（封面样式、环绕律动、背景特效 —— 展开后页内分空间调）</summary>'
      +     '<div id="bmW18SetFx">'
      +       '<button type="button" class="w22-mirror-auto" data-w18-f="auto" aria-hidden="true" tabindex="-1" style="display:none"><span>按系统偏好自动调整</span><b>开</b></button>'
      +     '</div>'
      +   '</details>'
      + '</section>';
  }

  function paneLyric(){
    return ''
      + '<section class="w18-pane" data-w22-pane="lyric" data-w18-pane="lyric" role="tabpanel" aria-label="歌词">'
      +   '<div class="w18-grid2">'
      +     '<section class="w18-card" id="bmW26UiLyricGenCard">'
      +       '<div class="w18-ct">智能生成当前曲歌词<span class="bm26-scope-pill">只显当前曲</span></div>'
      +       '<button type="button" class="w18-btn pri" id="bmW26UiGenInlineBtn" data-w14-act="genSub" title="在当前页直接生成当前曲歌词，不关闭设置面板；识别出的每句歌词与时间轴实时打印在下方">⚡ 智能一键生成当前曲歌词</button>'
      +       '<div id="bmW26UiGenStateLine">空闲 · 点上方一键生成，识别出的歌词与时间轴实时显示在下方</div>'
      +       '<div id="bmW26LyricPreviewBox" role="region" aria-label="当前曲识别歌词与时间轴预览">'
      +         '<div class="bm26-lp-head"><strong>当前曲识别歌词与时间轴</strong><span id="bmW26UiLyricPreviewStatus">待识别当前曲</span></div>'
      +         '<div id="bmW26UiLyricPreviewList"><div class="bm26-lp-empty">正在识别当前曲歌词…（尚未生成或识别时，点上方「智能一键生成当前曲歌词」）</div></div>'
      +       '</div>'
      +     '</section>'
      +     '<section class="w18-card" id="w22CardFont">'
      +       '<div class="w18-ct">首页歌词字号 · 注音 · 颜色<span class="bm26-scope-pill home">字号仅首页</span></div>'
      +       '<div class="w22-row"><span>字号倍率（顶栏 A−/A＋ 调）</span><b class="w18-val" data-w22-mir="fontVal" style="min-width:40px;text-align:right;margin-left:auto">1.0x</b><span class="bm26-inline-note" style="margin:0">仅首页</span></div>'
      +       '<div class="w22-row"><span>首页正文字号</span><input type="range" class="bm26-mini-rng" id="bmW26UiHomeLyrFs" min="12" max="60" step="1" value="20" aria-label="首页歌词正文字号"><b class="w18-val" id="bmW26UiHomeLyrFsVal">20px</b></div>'
      +       '<div class="w22-row" title="注音开关与注音字号为主界面 / K歌 / 全屏共享设置"><span>注音（全端同步）</span><label class="w18-sw" style="margin-left:auto"><input type="checkbox" data-sub-cfg="phon"><span>开</span></label><input type="range" class="bm26-mini-rng" data-sub-cfg="phonScale" min="0.8" max="1.6" step="0.1" value="1" style="max-width:100px" aria-label="注音字号倍率"><b class="w18-val" data-sub-val="phonScale" style="min-width:34px">1.0x</b></div>'
      +       '<div class="w22-row"><span>歌词自定义颜色</span><input type="color" id="bm25-lyric-color-proxy" value="#ffffff" aria-label="歌词颜色" style="width:34px;height:24px;background:none;border:1px solid rgba(140,190,255,.3);border-radius:5px;padding:0"><button type="button" class="w18-btn w22-go" data-w14-open="fontSetPop" title="打开原字体外观层 2 面板（描边 / 填充 / 反色 / 导入字体）">字体与反色细节 →</button></div>'
      +       '<div class="bm26-inline-note">范围：倍率与 px 正文字号只改首页歌词框；注音设置按原生规则全端同步。全屏歌词字号请去全屏舞台「歌词设置」。</div>'
      +     '</section>'
      +     '<section class="w18-card" id="bmW26UiLyricSrcCard">'
      +       '<div class="w18-ct">找词换源 · 重打轴 · 识曲候选</div>'
      +       '<div class="w22-row"><span>歌词工具台（多语言 / 重打轴）</span><button type="button" class="w18-btn pri w22-go" data-w14-open="lyricConsole">打开歌词工具台 →</button></div>'
      +       '<div class="w22-row"><span>搜词换源 / 识曲候选</span><div class="w18-btns"><button type="button" class="w18-btn" data-w14-act="openSrc" title="打开歌词工具台并定位搜索框，手动搜词换源（工具台内确认）">🔎 手动搜词换源</button><button type="button" class="w18-btn" data-w14-act="songId" title="打开歌词工具台识曲区，识别原曲与歌词候选由你确认后采用">🎧 听歌识曲候选</button></div></div>'
      +       '<div class="w22-row"><span>字幕自动生成（后台）</span><button type="button" class="w18-btn" data-w14-act="subToggle" aria-pressed="false"><i class="w18-dot"></i><span class="w14-sublbl">字幕自动生成：关</span></button></div>'
      +       '<div class="bm26-inline-note">重打轴在工具台内可选「按当前歌词重打轴」或「搜原词重打轴」；识曲先列原曲与歌词候选，点选确认后才应用，不盲目盖掉当前字幕。</div>'
      +     '</section>'
      +     '<section class="w18-card" id="w22CardLyricShow">'
      +       '<div class="w18-ct">首页歌词显隐与歌词框<span class="bm26-scope-pill home">仅首页歌词框</span></div>'
      +       '<div class="w22-row"><span>首页歌词显隐</span><button type="button" class="w18-btn" data-w14-act="lyricToggle" data-w22-mir="lyricQ" title="只控制首页歌词卡显示/隐藏，不影响全屏舞台字幕">隐藏歌词</button></div>'
      +       '<div class="w22-row"><span>经典歌词框高度</span><input type="range" id="w22LyricBoxH" min="96" max="520" step="4" aria-label="歌词框高度"><b class="w18-val" id="w22LyricBoxHVal">280px</b></div>'
      +       '<div class="w18-btns" style="margin-top:6px"><button type="button" class="w18-btn" data-w22-act="lyricHReset" title="恢复经典歌词框高度 280px">默认高度</button><button type="button" class="w18-btn" data-w22-act="lyricPosReset" title="复位首页歌词框拖动偏移位置">复位位置</button><button type="button" class="w18-btn" data-w22-act="lyricSizeReset" title="清除角柄单独尺寸，恢复自适应">复位尺寸</button></div>'
      +       '<div class="bm26-inline-note">字体与描边外观已归「画面 → 字体外观与文字皮肤」 <button type="button" class="w18-btn" data-bm26-gotab="fx" style="height:22px;padding:0 7px;font-size:11px">去字体外观 →</button></div>'
      +     '</section>'
      +   '</div>'
      + '</section>';
  }

  function panePlay(){
    return ''
      + '<section class="w18-pane" data-w22-pane="play" data-w18-pane="play" role="tabpanel" aria-label="播放与队列">'
      +   '<div class="w18-grid2">'
      +     '<section class="w18-card" id="w22CardPlay">'
      +       '<div class="w18-ct">播放速度与调音</div>'
      +       '<div class="w18-row"><span>倍速</span><div class="w18-seg" id="bmW14RateChips"><button type="button" data-w14-rate="0.5">0.5x</button><button type="button" data-w14-rate="0.75">0.75x</button><button type="button" data-w14-rate="1">1x</button><button type="button" data-w14-rate="1.25">1.25x</button><button type="button" data-w14-rate="1.5">1.5x</button><button type="button" data-w14-rate="2">2x</button></div><b class="w18-val" id="bmW14RateVal">1.00x</b></div>'
      +       '<div class="w18-row"><span>倒放状态（点击切换）</span><button type="button" class="w18-btn" data-w14-act="revToggle" id="bmW14RevQ" title="切换正放 / 倒放；按钮文字为当前播放状态">正放</button><span class="bm26-inline-note" style="margin:0">当前状态</span></div>'
      +       '<div class="w22-row"><span>调音台（均衡器 / 混响 / 压缩）</span><button type="button" class="w18-btn pri w22-go" data-w14-open="mixer">打开调音台 →</button></div>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">播放栏与界面缩放</div>'
      +       '<div class="w22-row"><span>整体界面缩放</span><input type="range" id="bm25-ui-zoom-proxy" min="0.8" max="1.3" step="0.05" value="1" style="flex:1;accent-color:#5ef2ff"><b class="w18-val" id="bm25-ui-zoom-val">100%</b></div>'
      +       '<div class="bm25-pb-lb">底栏按钮显示 / 收进「⋯」（勾＝直接显示在底栏）</div><div class="bm25-pb-items-box" id="bm25-pb-items-box"></div>'
      +       '<div class="w18-tip">全屏舞台与纯净视图入口统一归到「系统与账号 → 视图与布局」，此处不再重复。</div>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">队列 / 歌单</div>'
      +       '<div class="w22-row"><span>歌单管理（当前队列 / 本地歌单）</span><button type="button" class="w18-btn pri w22-go" data-w14-open="plmgr">打开歌单管理 →</button></div>'
      +       '<div class="w22-row"><span>列表尺寸（行高/封面联动）</span><input type="range" id="bm25-list-size-proxy" min="70" max="260" step="1" value="115" style="flex:1;accent-color:#5ef2ff"><b class="w18-val" id="bm25-list-size-val">115%</b></div>'
      +       '<details class="bm25-more"><summary>更多列表与精选操作（2 项）</summary>'
      +         '<div class="w22-row"><span>旧列表厚度微调面板</span><button type="button" class="w18-btn w22-go" data-w22-click="#psqDensBtn">打开列表外观 →</button></div>'
      +         '<div class="w22-row"><span>一键精选生成歌单</span><button type="button" class="w18-btn w22-go" data-w14-open="buildSel">开始 / 查看进度 →</button></div>'
      +       '</details>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">评论与下载</div>'
      +       '<div class="w22-row"><span>评论区（与歌曲列表同框横向滑动）</span><button type="button" class="w18-btn w22-go" data-w14-open="comments">💬 打开评论区</button></div>'
      +       '<div class="w22-row"><span>歌曲列表 + 评论同框方式</span><div class="w18-btns"><button type="button" class="w18-btn" data-bm64-mode="merged" title="合并一块：同一个方块内左右滑动切换">合并一块</button><button type="button" class="w18-btn" data-bm64-mode="split" title="分体覆盖：评论块滑入盖住旁边方块">分体覆盖</button></div></div>'
      +       '<div class="w22-row"><span>下载歌曲 / 封面 / 歌词 / 弹幕</span><button type="button" class="w18-btn w22-go" data-w14-open="download">⬇ 下载中心</button></div>'
      +     '</section>'
      +   '</div>'
      + '</section>';
  }

  function panePerf(){
    return ''
      + '<section class="w18-pane" data-w22-pane="perf" data-w18-pane="perf" role="tabpanel" aria-label="性能与监控">'
      +   '<div class="w18-grid2">'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">性能档位</div>'
      +       '<div class="w18-btns"><button type="button" class="w18-btn" data-w14-tier="auto">自动</button><button type="button" class="w18-btn" data-w14-tier="eco">省电</button><button type="button" class="w18-btn" data-w14-tier="balanced">均衡</button><button type="button" class="w18-btn" data-w14-tier="high">全特效</button></div>'
      +       '<div class="w18-tip" id="bmW14TierStatus">当前：读取中…</div>'
      +       '<div class="w18-tip" id="bmW14HwSummary" style="opacity:.82"></div>'
      +       '<div class="bm25-l2-chips"><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="perf-hw" aria-pressed="false">硬件信息与重检测</button><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="perf-fx" aria-pressed="false">特效档位 / HDR</button></div>'
      +       '<div class="bm25-inline-mount" id="bm25-perf-tier-inline"></div>'
      +       '<details class="bm25-more"><summary>兼容旧版二级浮窗入口（2 项）</summary>'
      +         '<div class="w22-row"><span>硬件信息与重新检测（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="perf-hw">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>特效档位与 HDR 适配（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="perf-fx">浮窗打开 →</button></div>'
      +       '</details>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">动效 / 后台重活开关</div>'
      +       '<div class="w18-switches" id="bmW14PerfSwitches">'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="uiTrans"><span>界面过渡动画</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="anim"><span>装饰动画</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="homeFx"><span>首页封面变换 / 环绕</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="stageFx"><span>全屏舞台特效</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="lyricAnim"><span>歌词换句过渡</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="guardOn"><span>性能保护</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="detect"><span>画面内容检测</span></label>'
      +         '<label class="w18-sw"><input type="checkbox" data-w14-perf="autoAlign"><span>自动读歌词 / 打轴</span></label>'
      +       '</div>'
      +       '<div class="w18-tip">8 项与上方性能档位同源（唯一事实源）；一级页直接开关，无需再进二级浮窗。</div>'
      +     '</section>'
      +     '<section class="w18-card" style="grid-column:1 / -1">'
      +       '<div class="w18-ct">进阶参数（页内直接调，不弹二级窗）</div>'
      +       '<div class="bm25-l2-chips">'
      +         '<button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="perf-sublyric" aria-pressed="false">后台字幕与读歌词</button>'
      +         '<button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="perf-detect" aria-pressed="false">画面检测 / 消音 / 预取</button>'
      +         '<button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="perf-video" aria-pressed="false">视频背景与缓存</button>'
      +         '<button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="perf-guard" aria-pressed="false">性能保护细节</button>'
      +         '<button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-sr" aria-pressed="false">超分辨率与 4K 跑分</button>'
      +       '</div>'
      +       '<div class="bm25-inline-mount" id="bm25-perf-inline-mount"></div>'
      +       '<details class="bm25-more"><summary>兼容旧版二级浮窗入口（5 项）</summary>'
      +         '<div class="w22-row"><span>后台字幕 / 读歌词（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="perf-sublyric">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>画面检测 · K歌消音 · 封面预取（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="perf-detect">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>视频背景与缓存（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="perf-video">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>性能保护细节（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="perf-guard">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>超分辨率与 4K 跑分（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-sr">浮窗打开 →</button></div>'
      +       '</details>'
      +     '</section>'
      +     '<section class="w18-card" id="w22CardMon" style="grid-column:1 / -1">'
      +       '<div class="w18-ct">控制台</div>'
      +       '<div class="w22-row"><span>控制台（终端 / 命令对话 / 日志 / 工具 / 特效；性能监控与 AI 任务进度在控制台首页）</span><button type="button" class="w18-btn pri w22-go" data-w14-act="monConsole">&gt;_ 打开控制台 →</button></div>'
      +       '<div class="w18-tip">唯一入口：打开控制台窗口 #bmMonConsoleModal（旧监控台与名称/预设入口已移除）。</div>'
      +     '</section>'
      +   '</div>'
      + '</section>';
  }

  function paneSys(){
    return ''
      + '<section class="w18-pane" data-w22-pane="sys" data-w18-pane="sys" role="tabpanel" aria-label="系统与账号">'
      +   '<div class="w18-grid2">'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">账号与访问</div>'
      +       '<div class="w22-row"><span>账号：<span id="bmW10AccName">—</span></span><button type="button" class="w18-btn w22-go" data-w14-open="account">登录 / 切换账号 →</button></div>'
      +       '<div class="w22-row"><span>手机 / 微信扫码访问</span><button type="button" class="w18-btn w22-go" data-w14-open="share">📱 手机访问 →</button></div>'
      +       '<div class="w22-row"><span>刷新曲库（重新读取收藏夹）</span><button type="button" class="w18-btn w22-go" data-w14-open="reimport">🔄 重新读取 →</button></div>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">存储与缓存</div>'
      +       '<div class="bm25-cache-grid">'
      +         '<label class="bm25-cache-item"><span>播放自动缓存</span><select id="bm25-proxy-selMediaCache" data-bm25-proxy-sel="selMediaCache"></select></label>'
      +         '<label class="bm25-cache-item"><span>缓存音频质量</span><select id="bm25-proxy-selCacheAudioQ" data-bm25-proxy-sel="selCacheAudioQ"></select></label>'
      +         '<label class="bm25-cache-item"><span>缓存视频质量</span><select id="bm25-proxy-selCacheVideoQ" data-bm25-proxy-sel="selCacheVideoQ"></select></label>'
      +         '<label class="bm25-cache-item"><span>缓存容量上限</span><select id="bm25-proxy-selCacheLimit" data-bm25-proxy-sel="selCacheLimit"></select></label>'
      +       '</div>'
      +       '<div class="bm25-l2-chips"><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-storage" aria-pressed="false">存储位置</button><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-cache" aria-pressed="false">缓存清理与路径</button><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-migrate" aria-pressed="false">换电脑一键转移</button></div>'
      +       '<div class="bm25-inline-mount" id="bm25-sys-cache-inline-mount"></div>'
      +       '<details class="bm25-more"><summary>兼容旧版二级浮窗入口（3 项）</summary>'
      +         '<div class="w22-row"><span>存储位置（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-storage">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>缓存与清理（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-cache">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>换电脑转移（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-migrate">浮窗打开 →</button></div>'
      +       '</details>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">启动 / 屏保 / 云字幕</div>'
      +       '<div class="bm25-l2-chips"><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-server" aria-pressed="false">启动与网络参数</button><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-rest" aria-pressed="false">休息屏保与壁纸</button><button type="button" class="w18-btn bm25-l2-chip" data-bm25-l2="sys-asr" aria-pressed="false">云字幕与离线模型</button></div>'
      +       '<div class="bm25-inline-mount" id="bm25-sys-boot-inline-mount"></div>'
      +       '<details class="bm25-more"><summary>兼容旧版二级浮窗入口（3 项）</summary>'
      +         '<div class="w22-row"><span>启动与网络参数（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-server">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>休息屏保与桌面壁纸（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-rest">浮窗打开 →</button></div>'
      +         '<div class="w22-row"><span>云字幕与离线识别（浮窗）</span><button type="button" class="w18-btn w22-go" data-w14-l2="sys-asr">浮窗打开 →</button></div>'
      +       '</details>'
      +     '</section>'
      +     '<section class="w18-card">'
      +       '<div class="w18-ct">视图与布局</div>'
      +       '<div class="w22-row"><span>原生卡片显隐</span><div class="w18-seg"><button type="button" data-c9-show="ctl">唱片卡</button><button type="button" data-c9-show="lyr">歌词卡</button><button type="button" data-c9-show="que">队列卡</button></div></div>'
      +       '<div class="w22-row"><span>布局模板 / 槽位 / 列宽</span><button type="button" class="w18-btn pri w22-go" data-w14-open="openLayout">打开统一布局面板 →</button></div>'
      +       '<details class="bm25-more"><summary>排布重置、全屏舞台与纯净视图（4 项）</summary>'
      +         '<div class="w18-btns" style="margin-top:6px"><button type="button" class="w18-btn" data-w14-open="autoArrange">自动排布</button><button type="button" class="w18-btn" data-w14-open="resetLayout">重置布局</button><button type="button" class="w18-btn" data-w14-open="fullstage">⛶ 全屏舞台</button><button type="button" class="w18-btn" data-w14-open="pureToggle">🪟 纯净视图</button></div>'
      +       '</details>'
      +       '<div class="w18-tip">版本 <span id="bmW14VerTxt">—</span> · 本机离线优先 · 全部设置保存在这台电脑</div>'
      +     '</section>'
      +   '</div>'
      + '</section>';
  }

  function settingsHtml(){
    return ''
      + '<div class="w18-ui w18-set-wrap">'
      +   '<div class="w18-head">'
      +     '<span class="w18-mark">⚙</span><strong>设置</strong>'
      +     '<span class="w18-sub">常用直调 · 低频折叠 · 子分类页内展开不弹窗</span>'
      +     '<button type="button" class="w18-x" id="bmW18SetClose" title="关闭（Esc）" aria-label="关闭设置">×</button>'
      +   '</div>'
      +   '<div class="w18-quick" role="region" aria-label="常用快捷">'
      +     '<div class="w18-qgrp" title="主题配色"><span class="w18-qlb">主题</span><span class="w18-themes" id="bmW14Themes">' + themeDotsHtml() + '</span><button type="button" class="w18-qbtn" data-w14-act="lumToggle" id="bmW14LumQ">亮暗：暗色</button></div>'
      +     '<div class="w18-qgrp" title="音量"><span class="w18-qlb">音量</span><input type="range" class="w18-vol" id="bmW14Vol" min="0" max="100" step="1" value="80" aria-label="音量"><b class="w18-qval" id="bmW14VolVal">80%</b></div>'
      +     '<div class="w18-qgrp" title="首页歌词字号倍率（仅首页歌词框，不影响全屏字幕）"><span class="w18-qlb">首页字号</span><button type="button" class="w18-qbtn" data-w14-act="fontDec" aria-label="减小首页歌词字号" title="减小首页歌词字号倍率">A−</button><b class="w18-qval" id="bmW14FontVal">1.0x</b><button type="button" class="w18-qbtn" data-w14-act="fontInc" aria-label="增大首页歌词字号" title="增大首页歌词字号倍率">A＋</button></div>'
      +     '<div class="w18-qgrp" title="首页歌词显隐（只控首页歌词框，不影响全屏舞台字幕）"><span class="w18-qlb">首页歌词</span><button type="button" class="w18-qbtn" data-w14-act="lyricToggle" id="bmW14LyricQ" title="切换首页歌词显隐（不影响全屏字幕）">隐藏歌词</button></div>'
      +     '<div class="w18-qgrp"><span class="w18-qlb">动效</span><button type="button" class="w18-qbtn" data-w14-act="fxMaster" id="bmW14FxQ">动效总开关：开</button><button type="button" class="w18-qbtn" data-w14-act="transToggle" id="bmW14TransQ">过渡动画：开</button></div>'
      +   '</div>'
      +   '<div class="w18-tabs" role="tablist" aria-label="设置分类">'
      +     '<button type="button" class="w18-tab on" data-w22-tab="fx" data-w18-tab="fx" role="tab" aria-selected="true">画面</button>'
      +     '<button type="button" class="w18-tab" data-w22-tab="lyric" role="tab" aria-selected="false">歌词</button>'
      +     '<button type="button" class="w18-tab" data-w22-tab="play" data-w18-tab="play" role="tab" aria-selected="false">播放与队列</button>'
      +     '<button type="button" class="w18-tab" data-w22-tab="perf" role="tab" aria-selected="false">性能与监控</button>'
      +     '<button type="button" class="w18-tab" data-w22-tab="sys" data-w18-tab="sys" role="tab" aria-selected="false">系统与账号</button>'
      +   '</div>'
      +   '<div class="w18-panes">'
      +     paneFx() + paneLyric() + panePlay() + panePerf() + paneSys()
      +   '</div>'
      + '</div>';
  }

  /* ============================ 2) 页签 / 路由 / 与布局面板互斥 ============================ */
  function closeLayoutPopIfOpen(){
    try{
      if (window.__bmCardsUIW24 && typeof window.__bmCardsUIW24.closePanel === 'function'){ window.__bmCardsUIW24.closePanel(); return; }
      if (window.__bmBoard && typeof window.__bmBoard.closePanel === 'function') window.__bmBoard.closePanel();
      var pop = $('bmW22BoardPop'); if (pop) pop.classList.remove('on');
    }catch(e){}
  }
  function curTab(){
    var panel = $('bmW10SetPanel');
    var p = panel ? panel.querySelector('.w18-pane.on') : null;
    if (!p) return 'fx';
    return p.getAttribute('data-w22-pane') || p.getAttribute('data-w18-pane') || 'fx';
  }
  function syncTabButtons(tab){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    qsa('[data-w22-tab]', panel).forEach(function(b){
      var on = b.getAttribute('data-w22-tab') === tab;
      setCls(b, 'on', on);
      var ap = on ? 'true' : 'false';
      if (b.getAttribute('aria-selected') !== ap) b.setAttribute('aria-selected', ap);
    });
  }
  function showTab(tab, opts){
    opts = opts || {};
    if (TABS.indexOf(tab) < 0) tab = 'fx';
    /* 切离内嵌 L2 所在页签时先归还容器到原 L2 位置 */
    if (inlineL2 && inlineL2.mountEl){
      var op = inlineL2.mountEl.closest ? inlineL2.mountEl.closest('[data-w22-pane]') : null;
      var otab = op ? op.getAttribute('data-w22-pane') : '';
      if (otab !== tab) restoreInlineL2();
    }
    lastTab = tab;
    var panel = $('bmW10SetPanel'); if (!panel) return;
    syncTabButtons(tab);
    qsa('[data-w18-pane], [data-w22-pane]', panel).forEach(function(p){
      var ptab = p.getAttribute('data-w22-pane') || p.getAttribute('data-w18-pane');
      setCls(p, 'on', ptab === tab);
    });
    if (tab === 'lyric'){
      try{ ensureLyricPreviewHooks(); ensureGenProgressHooks(); syncGenProgressUi(); renderLyricPreview(); syncHomeFsSlider(); }catch(_sly){}
    } else if (tab === 'fx'){
      try{ tidyFxHostScope(); }catch(_sfx){}
    }
    try{ if (window.__bmS2 && typeof window.__bmS2._afterOldTab === 'function') window.__bmS2._afterOldTab(tab); }catch(_s2){}
    if (opts.focus) focusEl(opts.focus);
  }
  function focusEl(sel){
    var panel = $('bmW10SetPanel'); if (!panel || !sel) return;
    var el = null; try{ el = panel.querySelector(sel); }catch(e){}
    if (!el) return;
    var det = el.closest ? el.closest('details') : null;
    while (det){ det.open = true; det = det.parentElement ? det.parentElement.closest('details') : null; }
    try{ el.scrollIntoView({ block: 'nearest' }); }catch(_e){}
    el.classList.add('w22-focus');
    clearTimeout(W._focusT);
    W._focusT = setTimeout(function(){ try{ el.classList.remove('w22-focus'); }catch(e){} }, 1800);
  }
  function l2Tab(page){
    var p = String(page || '');
    if (/^perf-/.test(p)) return 'perf';
    if (/^sys-/.test(p)) return 'sys';
    return '';
  }
  function onOpenRouted(cat){
    var t = (cat && CAT2TAB[cat]) || lastTab || 'fx';
    closeLayoutPopIfOpen();
    ensurePanelReady();
    showTab(t);
    if (cat === 'monitor') focusEl('#w22CardMon');
  }
  function openSetAt(tab, focus){
    closeLayoutPopIfOpen();
    var panel = $('bmW10SetPanel'); if (!panel) return;
    if (panel.hidden){
      try{ if (window.__bmW14S && typeof window.__bmW14S.open === 'function') window.__bmW14S.open(); }catch(e){ logErr(e); }
    }
    closeLayoutPopIfOpen();
    ensurePanelReady();
    showTab(tab || lastTab || 'fx', focus ? { focus: focus } : null);
  }

  /* ============================ 3) 单一 DOM 宿主 / 自动音量 / 镜像 ============================ */
  function syncBodyHost(){
    try{
      var body = $('bmW18FxBody'), fx = $('bmW18FxPanel'), setFx = $('bmW18SetFx');
      if (!body || !fx || !setFx) return;
      var fxOpen = fx.classList.contains('open');
      if (fxOpen){
        if (body.parentNode !== fx) fx.appendChild(body);
      } else {
        if (body.parentNode !== setFx) setFx.appendChild(body);
      }
    }catch(e){ logErr(e); }
  }
  function ensureAutoVol(){
    try{
      if (document.getElementById('avQuickGrp') && document.getElementById('avSetRow')) return;
      var av = window.__bmAutoVol;
      if (av && typeof av._applyStored === 'function'){ av._applyStored(); return; }
    }catch(e){ logErr(e); }
  }
  function syncMirrors(){
    try{
      var panel = $('bmW10SetPanel'); if (!panel) return;
      var srcLy = $('bmW14LyricQ');
      if (srcLy){
        var txt = String(srcLy.textContent || '').trim(), onL = srcLy.classList.contains('on');
        qsa('[data-w22-mir="lyricQ"]', panel).forEach(function(b){
          if (b.textContent !== txt) b.textContent = txt;
          setCls(b, 'on', onL);
        });
      }
      var srcFv = $('bmW14FontVal');
      if (srcFv){
        var fv = String(srcFv.textContent || '').trim();
        qsa('[data-w22-mir="fontVal"]', panel).forEach(function(el){ if (el.textContent !== fv) el.textContent = fv; });
      }
    }catch(e){ logErr(e); }
  }

  /* ============================ 4) 歌词框高度与主题背景行 ============================ */
  function getLyricH(){
    var v = Number(lsGet('lyric_box_h', 0)) || 0;
    return (v >= 96 && v <= 520) ? Math.round(v) : 280;
  }
  function setLyricH(h, save){
    h = Math.max(96, Math.min(520, Math.round(Number(h) || 280)));
    try{ document.documentElement.style.setProperty('--lyric-h', h + 'px'); }catch(e){}
    if (save) lsSet('lyric_box_h', h);
    var s = $('w22LyricBoxH'), v = $('w22LyricBoxHVal');
    if (s && document.activeElement !== s && String(s.value) !== String(h)) s.value = String(h);
    if (v && v.textContent !== (h + 'px')) v.textContent = h + 'px';
    return h;
  }
  function moveThemeRows(){
    var host = $('w22MovedRows'); if (!host) return;
    ['selAutoHue', 'rngBgBlur'].forEach(function(id){
      var el = $(id); if (!el || !el.closest) return;
      var row = el.closest('.look-row');
      if (row && row.parentNode !== host) host.appendChild(row);
    });
    var r2 = $('rngBgBlur'), row2 = (r2 && r2.closest) ? r2.closest('.look-row') : null;
    if (row2){ var sp = row2.querySelector('span'); if (sp && sp.textContent !== '背景视频模糊') sp.textContent = '背景视频模糊'; }
    if (!host.children.length){
      host.innerHTML = '<div class="w18-tip">背景色调与背景视频模糊由系统主题值源驱动（若主题面板未就绪稍候自动归入）。</div>';
    }
  }
  function normalizeL2(){
    try{
      var host = $('bmW10PerfHost'), ph = $('bmPhSec');
      if (host && ph && ph.parentNode !== host) host.appendChild(ph);
    }catch(e){ logErr(e); }
  }

  /* ============================ 5) 页内内嵌 L2 子分类（移动整个父容器，免疫 tick 抢回） ============================ */
  var L2_META = {
    'perf-hw': { type: 'perf', show: ['#bmPhHwCard'] },
    'perf-fx': { type: 'perf', show: ['[data-bm-ph-group="fx"]'] },
    'perf-video': { type: 'perf', show: ['[data-bm-ph-group="video"]'] },
    'perf-sublyric': { type: 'perf', show: ['[data-bm-ph-group="sub"]', '[data-bm-ph-group="lyric"]'] },
    'perf-detect': { type: 'perf', show: ['[data-bm-ph-group="detect"]', '[data-bm-ph-group="acc"]', '[data-bm-ph-group="pf"]'] },
    'perf-guard': { type: 'perf', show: ['[data-bm-ph-group="guard"]'] },
    'sys-storage': { type: 'sys', dock: 'bmW14DockStorage' },
    'sys-cache': { type: 'sys', dock: 'bmW14DockCache' },
    'sys-server': { type: 'sys', dock: 'bmW14DockServer' },
    'sys-rest': { type: 'sys', dock: 'bmW14DockRest' },
    'sys-migrate': { type: 'sys', dock: 'bmW14DockMigrate' },
    'sys-asr': { type: 'sys', dock: 'bmW14DockAsr' },
    'sys-sr': { type: 'sys', dock: 'bmW14DockSr' }
  };
  var inlineL2 = null;

  function applyInlinePerfFilter(selectors){
    var root = $('bmPhRoot'); if (!root) return;
    var kids = Array.prototype.slice.call(root.children);
    kids.forEach(function(k){
      var ok = false;
      (selectors || []).forEach(function(sel){ try{ if (k.matches && k.matches(sel)) ok = true; }catch(e){} });
      try{ k.style.display = ok ? '' : 'none'; }catch(e){}
    });
  }
  function resetInlinePerfFilter(){
    var root = $('bmPhRoot'); if (!root) return;
    Array.prototype.slice.call(root.children).forEach(function(k){ try{ k.style.display = ''; }catch(e){} });
  }
  function syncInlineChips(){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    var cur = inlineL2 ? inlineL2.page : '';
    qsa('[data-bm25-l2]', panel).forEach(function(b){
      var on = b.getAttribute('data-bm25-l2') === cur && cur !== '';
      setCls(b, 'on', on);
      var ap = on ? 'true' : 'false';
      if (b.getAttribute('aria-pressed') !== ap) b.setAttribute('aria-pressed', ap);
    });
  }
  function restoreInlineL2(){
    if (!inlineL2) return false;
    var st = inlineL2;
    inlineL2 = null;
    try{ if (st.mo) st.mo.disconnect(); }catch(_){}
    var node = st.node, p = st.parent, next = st.next;
    if (node){
      try{
        if (p){
          if (next && next.parentNode === p) p.insertBefore(node, next);
          else p.appendChild(node);
        }
      }catch(e){ logErr(e); }
    }
    resetInlinePerfFilter();
    if (st.mountEl){
      setCls(st.mountEl, 'bm25-inline-perf', false);
      setCls(st.mountEl, 'bm25-inline-sys', false);
    }
    syncInlineChips();
    return true;
  }
  function mountInlineL2(page, mountEl){
    var meta = L2_META[page];
    if (!meta || !mountEl) return false;
    var l2pop = $('bmW14L2');
    if (l2pop && !l2pop.hidden){
      try{ if (window.__bmW14S && window.__bmW14S.closeL2) window.__bmW14S.closeL2(); }catch(e){}
    }
    /* 先触发一次原 L2 数据装载归位（在移动前确保 dock 内卡片齐全） */
    restoreInlineL2();
    var node = (meta.type === 'perf') ? $('bmW10PerfHost') : $(meta.dock);
    if (!node){
      try{ if (window.__bmW14S && window.__bmW14S.openL2) return window.__bmW14S.openL2(page); }catch(e){}
      return false;
    }
    if (meta.type === 'perf'){
      var ph = $('bmPhSec');
      if (ph && ph.parentNode !== node) node.appendChild(ph);
    }
    var parent = node.parentNode, next = node.nextSibling;
    mountEl.appendChild(node);
    setCls(mountEl, 'bm25-inline-perf', meta.type === 'perf');
    setCls(mountEl, 'bm25-inline-sys', meta.type === 'sys');
    if (meta.type === 'perf') applyInlinePerfFilter(meta.show);
    else resetInlinePerfFilter();

    var st = { page: page, node: node, parent: parent, next: next, mountEl: mountEl, mountId: mountEl.id || '', mo: null };
    inlineL2 = st;
    if (typeof MutationObserver !== 'undefined'){
      try{
        st.mo = new MutationObserver(function(){
          if (!inlineL2 || inlineL2 !== st) return;
          if (node.parentNode !== mountEl){
            /* 若外部 openL2 已打开二级浮窗，则只清内嵌状态不抢节点；否则放回挂载容器 */
            var l2 = $('bmW14L2');
            if ((l2 && !l2.hidden) || (node.parentNode && l2 && l2.contains(node.parentNode))) restoreInlineL2();
            else if (node.isConnected === false || !mountEl.contains(node)){
              try{ mountEl.appendChild(node); }catch(_){}
            }
          }
        });
        st.mo.observe(mountEl, { childList: true });
      }catch(e){}
    }
    syncInlineChips();
    try{ mountEl.scrollIntoView({ block: 'nearest' }); }catch(e){}
    return true;
  }

  /* ============================ 6) 统一字体设置宽卡逻辑 ============================ */
  var FONT_STACKS = {
    sys: '"Segoe UI","Microsoft YaHei","PingFang SC",system-ui,sans-serif',
    yahei: '"Microsoft YaHei","微软雅黑","PingFang SC",sans-serif',
    song: '"SimSun","STSong","宋体","Songti SC",serif',
    kai: '"KaiTi","STKaiti","楷体",serif',
    yuan: '"YouYuan","幼圆","Microsoft YaHei",sans-serif',
    li: '"LiSu","隶书","STLiti","KaiTi",serif',
    ping: '"PingFang SC","苹方-简","Hiragino Sans GB","Microsoft YaHei",sans-serif'
  };
  var TERM_STACKS = {
    consolas: 'Consolas, "Cascadia Mono", "Courier New", monospace',
    cascadia: '"Cascadia Mono", Consolas, "Courier New", monospace',
    jetbrains: '"JetBrains Mono", Consolas, "Cascadia Mono", monospace'
  };
  var FS_KEY = 'bm_w25_ui_font_v1';
  var FS_ST = {
    customized: false, linkFamily: true, linkStroke: true, linkSize: false,
    family: 'sys', strokeColor: '#0a1020', globalScale: 100, termFont: 'consolas', pbFs: 14,
    sceneFamily: { ui: 'sys', home: 'sys', fs: 'sys', ktv: 'ktv', pb: 'sys' },
    baseLinkSnap: null
  };
  (function loadFontState(){
    try{
      var raw = localStorage.getItem(FS_KEY);
      if (!raw) return;
      var j = JSON.parse(raw);
      if (!j || typeof j !== 'object') return;
      if (typeof j.customized === 'boolean') FS_ST.customized = j.customized;
      if (typeof j.linkFamily === 'boolean') FS_ST.linkFamily = j.linkFamily;
      if (typeof j.linkStroke === 'boolean') FS_ST.linkStroke = j.linkStroke;
      if (typeof j.linkSize === 'boolean') FS_ST.linkSize = j.linkSize;
      if (FONT_STACKS[j.family]) FS_ST.family = j.family;
      if (typeof j.strokeColor === 'string' && /^#[0-9a-f]{6}$/i.test(j.strokeColor)) FS_ST.strokeColor = j.strokeColor;
      if (j.globalScale != null) FS_ST.globalScale = clamp(j.globalScale, 60, 180);
      if (j.pbFs != null) FS_ST.pbFs = clamp(j.pbFs, 10, 32);
      if (TERM_STACKS[j.termFont]) FS_ST.termFont = j.termFont;
      if (j.sceneFamily && typeof j.sceneFamily === 'object'){
        ['ui', 'home', 'fs', 'pb'].forEach(function(k){ if (FONT_STACKS[j.sceneFamily[k]]) FS_ST.sceneFamily[k] = j.sceneFamily[k]; });
      }
      if (j.baseLinkSnap && typeof j.baseLinkSnap === 'object') FS_ST.baseLinkSnap = j.baseLinkSnap;
    }catch(e){}
  })();
  function saveFontState(){
    try{ localStorage.setItem(FS_KEY, JSON.stringify(FS_ST)); }catch(e){}
  }
  function fontStyleEl(){
    var st = $('bm25-font-custom-css');
    if (!st){
      st = document.createElement('style');
      st.id = 'bm25-font-custom-css';
      (document.body || document.head || document.documentElement).appendChild(st);
    }
    return st;
  }
  function readUiZoom(){
    var r = $('rngUiZoom');
    return r ? clamp(r.value, 0.6, 1.6) : 1;
  }
  function readHomeBaseFs(){
    var box = $('lyricBox'), cur = 0;
    try{ if (box) cur = parseFloat(getComputedStyle(box).getPropertyValue('--lyr-main-cur')) || 0; }catch(e){}
    if (!(cur > 0)){
      var b = window.__bmLyrBridge;
      if (b && b.LS) cur = Number(b.LS.get('lyr_main_fs_ov', 0)) || 0;
    }
    if (!(cur > 0)){ var b2 = window.__bmLyrBridge; cur = (b2 && b2.fx && Number(b2.fx.fs) * 0.52) || 20; }
    return Math.round(clamp(cur, 8, 120));
  }
  function readFsFs(){ var b = window.__bmLyrBridge; return Math.round(clamp(Number(b && b.fx && b.fx.fs) || 38, 14, 160)); }
  function readKtvFs(){
    var b = window.__bmLyrBridge, v = Number(b && b.ktv && b.ktv.fs) || 0;
    if (!(v > 0)){ try{ var kt = $('ktvLayer'); v = kt ? parseFloat(getComputedStyle(kt).getPropertyValue('--ktv-fs')) : 0; }catch(e){} }
    return Math.round(clamp(v || 38, 12, 140));
  }
  function readPbFs(){
    if (FS_ST.customized && FS_ST.pbFs) return FS_ST.pbFs;
    try{
      var p = $('pbTitle');
      if (p){ var cs = parseFloat(getComputedStyle(p).fontSize); if (cs > 6 && cs < 40) return Math.round(cs); }
    }catch(e){}
    return FS_ST.pbFs || 14;
  }
  function readDmFont(){ var r = $('dmFont'); return r ? clamp(r.value, 0.6, 1.6) : 1; }
  function readDmOp(){ var r = $('dmOpacity'); return r ? clamp(r.value, 0.2, 1) : 0.9; }

  var fontProxyBusy = 0;
  function dispatchInputOn(el){
    if (!el) return;
    fontProxyBusy++;
    try{ el.dispatchEvent(new Event('input', { bubbles: true })); }catch(e){}
    fontProxyBusy--;
  }
  function refreshHomeLyrStyle(){
    var b = window.__bmLyrBridge; if (!b || !b.fx) return;
    try{ b.LS.set('fx_lyr_cfg', b.fx); }catch(_){}
    try{ if (typeof applyMainLyrStyle === 'function') applyMainLyrStyle(); }catch(_){}
    try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(_){}
  }
  function refreshFsLyrStyle(){
    var b = window.__bmLyrBridge; if (!b || !b.fx) return;
    b.fx.custom = true;
    try{ b.LS.set('fx_lyr_cfg', b.fx); }catch(_){}
    if (!b.isKtvHost || !b.isKtvHost()){
      try{ b.applyStyle(true); }catch(_){}
    } else {
      try{
        if (typeof applyLyricStroke === 'function'){
          applyLyricStroke($('fxStageBase'), b.fx);
          applyLyricStroke($('fxStageFill'), b.fx);
          applyLyricStroke($('fxStageNext'), b.fx, 0.62);
        }
      }catch(_){}
      try{ if (window.__bmApplyUniLyricVars) window.__bmApplyUniLyricVars(); }catch(_){}
    }
  }
  function refreshKtvLyrStyle(){
    var b = window.__bmLyrBridge; if (!b || !b.ktv) return;
    b.ktv.custom = true;
    try{ b.LS.set('ktv_lyr_style', b.ktv); }catch(_){}
    var kt = $('ktvLayer');
    if (kt && b.ktv.fs){
      try{ kt.dataset.hpCustomFs = '1'; kt.style.setProperty('--ktv-fs', Math.round(b.ktv.fs) + 'px', 'important'); }catch(_){}
    }
    if (b.isKtvHost && b.isKtvHost()){
      try{ b.applyStyle(true); }catch(_){}
    } else {
      try{
        if (typeof applyLyricStroke === 'function'){
          applyLyricStroke($('ktvBase'), b.ktv);
          applyLyricStroke($('ktvFill'), b.ktv);
          applyLyricStroke($('ktvNext'), b.ktv);
        }
      }catch(_){}
    }
  }
  function setSizeOnScene(scene, val){
    var b = window.__bmLyrBridge;
    if (scene === 'ui'){
      var r = $('rngUiZoom'), z = clamp(val, 0.6, 1.6);
      if (r){ r.value = String(Math.round(z * 100) / 100); dispatchInputOn(r); }
      return;
    }
    if (scene === 'home'){
      if (b && b.LS){ b.LS.set('lyr_main_fs_ov', clamp(Math.round(val), 8, 120)); refreshHomeLyrStyle(); }
      return;
    }
    if (scene === 'fs'){
      if (b && b.fx){ b.fx.fs = clamp(Math.round(val), 14, 160); refreshFsLyrStyle(); }
      return;
    }
    if (scene === 'ktv'){
      if (b && b.ktv){ b.ktv.fs = clamp(Math.round(val), 12, 140); refreshKtvLyrStyle(); }
      return;
    }
    if (scene === 'pb'){
      var px = Math.round(clamp(val, 10, 32));
      FS_ST.pbFs = px;
      setVar(document.documentElement, '--bm25-pb-title-fs', px + 'px');
      return;
    }
    if (scene === 'dm'){
      var dr = $('dmFont'), v = clamp(Number(val).toFixed(2), 0.6, 1.6);
      if (dr){ dr.value = String(v); dispatchInputOn(dr); }
    }
  }
  function currentSizeOnScene(scene){
    if (scene === 'ui') return readUiZoom();
    if (scene === 'home') return readHomeBaseFs();
    if (scene === 'fs') return readFsFs();
    if (scene === 'ktv') return readKtvFs();
    if (scene === 'pb') return readPbFs();
    if (scene === 'dm') return readDmFont();
    return 1;
  }
  function applyGlobalLinkScale(){
    if (!FS_ST.linkSize || !FS_ST.baseLinkSnap) return;
    var k = FS_ST.globalScale / 100, s = FS_ST.baseLinkSnap;
    if (s.uiZoom != null) setSizeOnScene('ui', s.uiZoom * k);
    if (s.homeFs != null) setSizeOnScene('home', Math.round(s.homeFs * k));
    if (s.ktvFs != null) setSizeOnScene('ktv', Math.round(s.ktvFs * k));
    if (s.pbFs != null) setSizeOnScene('pb', Math.round(s.pbFs * k));
  }

  function applyFamilyRules(){
    var stEl = fontStyleEl(), b = window.__bmLyrBridge, kt = $('ktvLayer');
    var root = document.documentElement;
    if (!FS_ST.customized){
      stEl.textContent = '';
      document.body.classList.remove('bm25-font-link-ui');
      return;
    }
    if (FS_ST.linkFamily){
      var g = FONT_STACKS[FS_ST.family] || FONT_STACKS.sys;
      setVar(root, '--bm-font-ui', g);
      setVar(root, '--bm-font-lyr', g);
      document.body.classList.add('bm25-font-link-ui');
      var ktvCss = 'html body #ktvLayer, html body #ktvLayer .ktv-base, html body #ktvLayer .ktv-fill, html body #ktvLayer #ktvInner, html body #ktvLayer .ktv-next, html body #ktvLayer .bm-w5-ktv-tr{ --ktv-font:' + g + ' !important; }';
      if (kt) kt.style.setProperty('--ktv-font', g, 'important');
      var css = ktvCss;
      css += '#bmW15Body#bmW15Body#bmW15Body, #bmW15Body#bmW15Body#bmW15Body *{ font-family:' + (TERM_STACKS[FS_ST.termFont] || TERM_STACKS.consolas) + ' !important; }';
      stEl.textContent = css;
      return;
    }
    /* 关闭字体族联动：清全局变量，恢复原 KTV 字体（原生 selKtvFont 机制），各场景单独写 CSS 覆盖 */
    delVar(root, '--bm-font-ui');
    delVar(root, '--bm-font-lyr');
    document.body.classList.remove('bm25-font-link-ui');
    if (kt) kt.style.removeProperty('--ktv-font');
    var ksel = $('selKtvFont');
    if (ksel){
      /* #selKtvFont 值从未被联动改动（联动只覆盖 CSS 变量），直接触发 change 恢复原 KTV 字体 */
      FS_ST.sceneFamily.ktv = ksel.value;
      fontProxyBusy++;
      try{ ksel.dispatchEvent(new Event('change', { bubbles: true })); }catch(_){}
      fontProxyBusy--;
    }

    var css2 = '';
    var uSt = FONT_STACKS[FS_ST.sceneFamily.ui];
    if (uSt){
      css2 += 'html body button, html body select, html body input, html body .topbar, html body footer.playerbar, html body #bmW10SetPanel, html body .side-sec{ font-family:' + uSt + ' !important; }\n';
    }
    var hSt = FONT_STACKS[FS_ST.sceneFamily.home];
    if (hSt){
      /* 首页三层（底字 / 扫色 / 内描边）同族同权重，防三层错位重影 */
      css2 += 'html body #stage#stage#stage#stage#lyricBox .lyric-line, html body #stage#stage#stage#stage#lyricBox .ll-b, html body #stage#stage#stage#stage#lyricBox .ll-f, html body #stage#stage#stage#stage#lyricBox .ll-istroke, html body #stage#stage#stage#stage#lyricBox .bm-lrc-tr{ font-family:' + hSt + ' !important; }\n';
    }
    var fSt = FONT_STACKS[FS_ST.sceneFamily.fs];
    if (fSt){
      css2 += 'html body #fxStage#fxStage#fxStage .fxs-univ-b, html body #fxStage#fxStage#fxStage .fxs-univ-f, html body #fxStage#fxStage#fxStage #fxStageText, html body #fxStage#fxStage#fxStage #fxStageCur, html body #fxStage#fxStage#fxStage .fxs-univ-tr{ font-family:' + fSt + ' !important; }\n';
    }
    var pSt = FONT_STACKS[FS_ST.sceneFamily.pb];
    if (pSt){
      css2 += 'html body footer.playerbar #pbTitle#pbTitle#pbTitle, html body footer.playerbar #pbArtist#pbArtist#pbArtist, html body footer.playerbar .pb-meta{ font-family:' + pSt + ' !important; }\n';
    }
    var termSt = TERM_STACKS[FS_ST.termFont] || TERM_STACKS.consolas;
    css2 += '#bmW15Body#bmW15Body#bmW15Body, #bmW15Body#bmW15Body#bmW15Body *{ font-family:' + termSt + ' !important; }';
    stEl.textContent = css2;
  }

  function applyStrokeColorAll(col){
    if (!/^#[0-9a-f]{6}$/i.test(col)) return;
    var b = window.__bmLyrBridge; if (!b) return;
    FS_ST.strokeColor = col;
    if (b.fx){ b.fx.strokeColor = col; b.fx.custom = true; refreshHomeLyrStyle(); refreshFsLyrStyle(); }
    if (b.ktv){ b.ktv.strokeColor = col; b.ktv.custom = true; refreshKtvLyrStyle(); }
  }
  function setStrokeOnScene(scene, sw, sc){
    var b = window.__bmLyrBridge; if (!b) return;
    if (scene === 'home' || scene === 'fs'){
      if (!b.fx) return;
      if (sw != null) b.fx.stroke = clamp(sw, 0, 40);
      if (sc){ b.fx.strokeColor = sc; }
      b.fx.custom = true;
      refreshHomeLyrStyle(); refreshFsLyrStyle();
      if (scene === 'home'){ /* 与全屏同源，refresh 两者已完成同步 */ }
      if (FS_ST.linkStroke && sc){
        FS_ST.strokeColor = sc;
        if (b.ktv){ b.ktv.strokeColor = sc; b.ktv.custom = true; refreshKtvLyrStyle(); }
      }
      return;
    }
    if (scene === 'ktv'){
      if (!b.ktv) return;
      if (sw != null) b.ktv.stroke = clamp(sw, 0, 40);
      if (sc) b.ktv.strokeColor = sc;
      b.ktv.custom = true;
      refreshKtvLyrStyle();
      if (FS_ST.linkStroke && sc){
        FS_ST.strokeColor = sc;
        if (b.fx){ b.fx.strokeColor = sc; b.fx.custom = true; refreshHomeLyrStyle(); refreshFsLyrStyle(); }
      }
    }
  }
  function applyTermFont(){
    setVar(document.documentElement, '--bm25-term-font', TERM_STACKS[FS_ST.termFont] || TERM_STACKS.consolas);
  }

  function syncFontUi(){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    var b = window.__bmLyrBridge;
    function setChk(id, v){ var el = $(id); if (el && el.checked !== !!v) el.checked = !!v; }
    function setVal(el, v){ if (el && document.activeElement !== el && String(el.value) !== String(v)) el.value = String(v); }
    function setTxt(id, t){ var el = (typeof id === 'string') ? $(id) : id; if (el && el.textContent !== t) el.textContent = t; }

    setChk('bm25-font-link-family', FS_ST.linkFamily);
    setChk('bm25-font-link-stroke', FS_ST.linkStroke);
    setChk('bm25-font-link-size', FS_ST.linkSize);
    setVal($('bm25-font-family'), FS_ST.family);
    var scCol = (b && b.fx && b.fx.strokeColor && /^#[0-9a-f]{6}$/i.test(b.fx.strokeColor)) ? b.fx.strokeColor : FS_ST.strokeColor;
    if (FS_ST.customized && FS_ST.linkStroke) scCol = FS_ST.strokeColor;
    setVal($('bm25-font-stroke-color'), scCol);
    setVal($('bm25-font-global-scale'), FS_ST.globalScale);
    setTxt('bm25-font-global-scale-val', FS_ST.globalScale + '%');
    setVal($('bm25-term-font-sel'), FS_ST.termFont);

    var ksel = $('selKtvFont');
    if (ksel && !FS_ST.sceneFamily.ktv) FS_ST.sceneFamily.ktv = ksel.value;
    var fselEls = qsa('[data-bm25-ff]', panel);
    fselEls.forEach(function(sel){
      var sc = sel.getAttribute('data-bm25-ff');
      if (sc === 'ktv'){
        sel.disabled = !!FS_ST.linkFamily;
        if (ksel) setVal(sel, FS_ST.linkFamily ? (sel.value || ksel.value) : ksel.value);
        else setVal(sel, FS_ST.sceneFamily.ktv || 'ktv');
      } else {
        sel.disabled = !!FS_ST.linkFamily;
        setVal(sel, FS_ST.sceneFamily[sc] || 'sys');
      }
    });

    /* 计算各场景显示字号 */
    var disp = {
      ui: Math.round((FS_ST.linkSize && FS_ST.baseLinkSnap && FS_ST.baseLinkSnap.uiZoom ? FS_ST.baseLinkSnap.uiZoom * FS_ST.globalScale / 100 : readUiZoom()) * 100) + '%',
      home: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? FS_ST.baseLinkSnap.homeFs * FS_ST.globalScale / 100 : readHomeBaseFs()) + 'px',
      fs: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? FS_ST.baseLinkSnap.fsFs * FS_ST.globalScale / 100 : readFsFs()) + 'px',
      ktv: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? FS_ST.baseLinkSnap.ktvFs * FS_ST.globalScale / 100 : readKtvFs()) + 'px',
      pb: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? FS_ST.baseLinkSnap.pbFs * FS_ST.globalScale / 100 : readPbFs()) + 'px',
      dm: (FS_ST.linkSize ? 0 : readDmFont()).toFixed(2)
    };
    if (FS_ST.linkSize && FS_ST.baseLinkSnap && FS_ST.baseLinkSnap.dmFont != null) disp.dm = (FS_ST.baseLinkSnap.dmFont * FS_ST.globalScale / 100).toFixed(2);
    disp.dm = Number(disp.dm).toFixed(2).replace(/0$/, '') + 'x';

    var rawSz = {
      ui: Math.round(clamp(FS_ST.linkSize && FS_ST.baseLinkSnap ? FS_ST.baseLinkSnap.uiZoom * FS_ST.globalScale / 100 : readUiZoom(), 0.8, 1.3) * 100),
      home: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? clamp(FS_ST.baseLinkSnap.homeFs * FS_ST.globalScale / 100, 12, 60) : readHomeBaseFs()),
      fs: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? clamp(FS_ST.baseLinkSnap.fsFs * FS_ST.globalScale / 100, 20, 110) : readFsFs()),
      ktv: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? clamp(FS_ST.baseLinkSnap.ktvFs * FS_ST.globalScale / 100, 20, 100) : readKtvFs()),
      pb: Math.round(FS_ST.linkSize && FS_ST.baseLinkSnap ? clamp(FS_ST.baseLinkSnap.pbFs * FS_ST.globalScale / 100, 11, 24) : readPbFs()),
      dm: FS_ST.linkSize && FS_ST.baseLinkSnap ? clamp(FS_ST.baseLinkSnap.dmFont * FS_ST.globalScale / 100, 0.6, 1.6) : readDmFont()
    };
    ['ui', 'home', 'fs', 'ktv', 'pb', 'dm'].forEach(function(sc){
      qsa('[data-bm25-fs="' + sc + '"]', panel).forEach(function(r){
        if (r.disabled !== !!FS_ST.linkSize) r.disabled = !!FS_ST.linkSize;
        setVal(r, rawSz[sc]);
      });
      qsa('[data-bm25-fsv="' + sc + '"]', panel).forEach(function(lb){ setTxt(lb, disp[sc]); });
    });

    var fxSw = b && b.fx ? clamp(Number(b.fx.stroke) || 0, 0, 12) : 2;
    var fxSc = (b && b.fx && b.fx.strokeColor) ? b.fx.strokeColor : '#0a1020';
    var ktSw = b && b.ktv ? clamp(Number(b.ktv.stroke) || 0, 0, 12) : 2;
    var ktSc = (b && b.ktv && b.ktv.strokeColor) ? b.ktv.strokeColor : scCol;
    if (FS_ST.customized && FS_ST.linkStroke){ fxSc = scCol; ktSc = scCol; }
    var swVals = { home: fxSw, fs: fxSw, ktv: ktSw }, scVals = { home: fxSc, fs: fxSc, ktv: ktSc };
    ['home', 'fs', 'ktv'].forEach(function(sc){
      qsa('[data-bm25-sw="' + sc + '"]', panel).forEach(function(r){ setVal(r, swVals[sc]); });
      qsa('[data-bm25-sc="' + sc + '"]', panel).forEach(function(r){ setVal(r, scVals[sc]); });
      qsa('[data-bm25-swv="' + sc + '"]', panel).forEach(function(lb){ setTxt(lb, Number(swVals[sc]).toFixed(1).replace(/\.0$/, '') + 'px'); });
    });
    var dop = readDmOp();
    qsa('[data-bm25-dmop]', panel).forEach(function(r){ setVal(r, dop); });
    qsa('[data-bm25-dmopv]', panel).forEach(function(lb){ setTxt(lb, Math.round(dop * 100) + '%'); });
  }

  function ensureFontCard(){
    try{
      /* 同步弹幕颜色、UI 缩放等其它代理控件（顺带统一维护） */
      var lc = $('pickLyricColor'), lcp = $('bm25-lyric-color-proxy');
      if (lc && lcp && document.activeElement !== lcp && /^#[0-9a-f]{6}$/i.test(lc.value) && lcp.value !== lc.value) lcp.value = lc.value;
      syncFontUi();
    }catch(e){ logErr(e); }
  }
  function fontUserTouched(){ FS_ST.customized = true; saveFontState(); }
  function applySavedFontOnBoot(){
    if (!FS_ST.customized) return;
    /* 已有持久化用户自定义时才在启动时重放（首次未定制绝不覆写用户现有配置） */
    try{
      applyFamilyRules();
      applyTermFont();
      if (!FS_ST.linkSize && FS_ST.pbFs) setSizeOnScene('pb', FS_ST.pbFs);
      if (FS_ST.linkStroke) applyStrokeColorAll(FS_ST.strokeColor);
      if (FS_ST.linkSize){
        if (!FS_ST.baseLinkSnap){
          FS_ST.baseLinkSnap = { uiZoom: readUiZoom(), homeFs: readHomeBaseFs(), fsFs: readFsFs(), ktvFs: readKtvFs(), pbFs: readPbFs(), dmFont: readDmFont() };
        }
        applyGlobalLinkScale();
      }
      /* 重放行级字号与 KTV 描边持久值从当前控件位置读（存储里未单列的基准按 FS_ST 显示值初始化） */
      if (FS_ST.sceneFamily.ktv){
        var ks = $('selKtvFont');
        if (ks && ks.value !== FS_ST.sceneFamily.ktv && !FS_ST.linkFamily){ ks.value = FS_ST.sceneFamily.ktv; }
      }
      syncFontUi();
    }catch(e){ logErr(e); }
  }

  function handleFontInput(t){
    if (t.id === 'bm25-font-global-scale'){
      fontUserTouched(); FS_ST.globalScale = clamp(Number(t.value), 60, 180);
      if (FS_ST.linkSize) applyGlobalLinkScale();
      saveFontState(); syncFontUi(); return true;
    }
    if (t.id === 'bm25-font-stroke-color'){
      fontUserTouched(); FS_ST.strokeColor = t.value; saveFontState();
      if (FS_ST.linkStroke) applyStrokeColorAll(t.value);
      else {
        var b0 = window.__bmLyrBridge;
        if (b0 && b0.fx){ b0.fx.strokeColor = t.value; b0.fx.custom = true; refreshHomeLyrStyle(); refreshFsLyrStyle(); }
      }
      syncFontUi(); return true;
    }
    var fsKey = t.getAttribute('data-bm25-fs');
    if (fsKey){
      fontUserTouched();
      setSizeOnScene(fsKey, Number(t.value));
      saveFontState();
      syncFontUi();
      return true;
    }
    var swKey = t.getAttribute('data-bm25-sw');
    if (swKey){ fontUserTouched(); setStrokeOnScene(swKey, Number(t.value), null); syncFontUi(); saveFontState(); return true; }
    var scKey = t.getAttribute('data-bm25-sc');
    if (scKey){ fontUserTouched(); setStrokeOnScene(scKey, null, t.value); syncFontUi(); saveFontState(); return true; }
    if (t.getAttribute('data-bm25-dmop')){
      var op = $('dmOpacity');
      if (op){ op.value = String(t.value); dispatchInputOn(op); }
      syncFontUi();
      return true;
    }
    if (t.getAttribute('data-bm25-w1rng')){
      var wk = t.getAttribute('data-bm25-w1rng'), w1 = window.__bmW1Alpha;
      if (w1 && w1.set){ var p = {}; p[wk] = Number(t.value); w1.set(p); }
      qsa('[data-bm25-w1val="' + wk + '"]').forEach(function(b){ b.textContent = t.value + '%'; });
      return true;
    }
    return false;
  }

  function handleFontChange(t){
    if (t.id === 'bm25-font-link-family'){
      fontUserTouched(); FS_ST.linkFamily = !!t.checked; saveFontState(); applyFamilyRules(); syncFontUi(); return true;
    }
    if (t.id === 'bm25-font-family'){
      fontUserTouched(); FS_ST.family = FONT_STACKS[t.value] ? t.value : 'sys';
      if (FS_ST.linkFamily){ saveFontState(); applyFamilyRules(); }
      else { FS_ST.sceneFamily = { ui: FS_ST.family, home: FS_ST.family, fs: FS_ST.family, ktv: FS_ST.sceneFamily.ktv, pb: FS_ST.family }; saveFontState(); applyFamilyRules(); }
      syncFontUi(); return true;
    }
    if (t.id === 'bm25-font-link-stroke'){
      fontUserTouched(); FS_ST.linkStroke = !!t.checked; saveFontState();
      if (FS_ST.linkStroke){ var c = $('bm25-font-stroke-color'); applyStrokeColorAll(c ? c.value : FS_ST.strokeColor); }
      syncFontUi(); return true;
    }
    if (t.id === 'bm25-font-stroke-color'){
      fontUserTouched(); FS_ST.strokeColor = t.value; saveFontState();
      if (FS_ST.linkStroke) applyStrokeColorAll(t.value);
      else {
        var b = window.__bmLyrBridge;
        if (b && b.fx){ b.fx.strokeColor = t.value; b.fx.custom = true; refreshHomeLyrStyle(); refreshFsLyrStyle(); }
      }
      syncFontUi(); return true;
    }
    if (t.id === 'bm25-font-link-size'){
      fontUserTouched(); FS_ST.linkSize = !!t.checked;
      if (FS_ST.linkSize){
        FS_ST.baseLinkSnap = { uiZoom: readUiZoom(), homeFs: readHomeBaseFs(), fsFs: readFsFs(), ktvFs: readKtvFs(), pbFs: readPbFs(), dmFont: readDmFont() };
        applyGlobalLinkScale();
      } else if (FS_ST.baseLinkSnap){
        var s = FS_ST.baseLinkSnap;
        setSizeOnScene('ui', s.uiZoom); setSizeOnScene('home', s.homeFs);
        setSizeOnScene('ktv', s.ktvFs); setSizeOnScene('pb', s.pbFs); setSizeOnScene('dm', s.dmFont);
      }
      saveFontState(); syncFontUi(); return true;
    }
    if (t.id === 'bm25-font-global-scale'){
      fontUserTouched(); FS_ST.globalScale = clamp(Number(t.value), 60, 180);
      if (FS_ST.linkSize) applyGlobalLinkScale();
      saveFontState(); syncFontUi(); return true;
    }
    if (t.id === 'bm25-term-font-sel'){
      fontUserTouched(); FS_ST.termFont = TERM_STACKS[t.value] ? t.value : 'consolas';
      applyTermFont(); saveFontState(); syncFontUi(); return true;
    }
    var ff = t.getAttribute('data-bm25-ff');
    if (ff){
      fontUserTouched();
      if (ff === 'ktv'){
        FS_ST.sceneFamily.ktv = t.value;
        var ks = $('selKtvFont');
        if (ks && !FS_ST.linkFamily){ ks.value = t.value; fontProxyBusy++; try{ ks.dispatchEvent(new Event('change', { bubbles: true })); }catch(_){} fontProxyBusy--; }
      } else {
        FS_ST.sceneFamily[ff] = FONT_STACKS[t.value] ? t.value : 'sys';
        if (FS_ST.linkFamily){ FS_ST.family = FS_ST.sceneFamily[ff]; applyFamilyRules(); }
        else applyFamilyRules();
      }
      saveFontState(); syncFontUi(); return true;
    }
    if (t.getAttribute('data-bm25-w1mode')) return false;
    return false;
  }

  /* ============================ 7) 缓存下拉代理 / 播放栏按钮收纳 / 其他代理 ============================ */
  var CACHE_PROXY_IDS = ['selMediaCache', 'selCacheAudioQ', 'selCacheVideoQ', 'selCacheLimit'];
  function syncCacheProxies(){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    CACHE_PROXY_IDS.forEach(function(oid){
      var orig = $(oid), sel = panel.querySelector('[data-bm25-proxy-sel="' + oid + '"]');
      if (!orig || !sel) return;
      var opts = Array.prototype.slice.call(orig.options || []);
      var sig = opts.map(function(o){ return o.value + '=' + o.textContent; }).join('|');
      if (sel.__bm25OptSig !== sig){
        sel.innerHTML = '';
        opts.forEach(function(o){
          var no = document.createElement('option');
          no.value = o.value; no.textContent = o.textContent;
          sel.appendChild(no);
        });
        sel.__bm25OptSig = sig;
      }
      if (document.activeElement !== sel && sel.value !== orig.value) sel.value = orig.value;
    });
  }
  var PB_ROLE_LABEL = { like: '喜欢', plus: '添加', playlist: '歌单', cover: '封面', meta: '歌名', pair: '喜欢/添加' };
  function syncPlaybarItems(){
    var box = $('bm25-pb-items-box'); if (!box) return;
    var pb = window.__bmPlaybar;
    if (!pb || !pb.getState){ if (!box.children.length) box.innerHTML = '<span class="w18-tip">播放栏组件未就绪</span>'; return; }
    var st = pb.getState(), items = (st && st.home && st.home.items) || [];
    var list = items.filter(function(it){ return it && !it.lock && !it.isMoreBtn; });
    var sig = list.map(function(it){ return it.id + ':' + (it.forceMore ? 1 : 0) + ':' + (it.inMore ? 1 : 0); }).join('|');
    if (box.__bm25Sig === sig) return;
    box.__bm25Sig = sig;
    box.innerHTML = '';
    list.forEach(function(it){
      var el = $(it.id);
      var name = '';
      if (el){
        var lb = el.querySelector && el.querySelector('.btn-label');
        name = lb ? lb.textContent : (el.getAttribute('aria-label') || '');
      }
      name = String(name || PB_ROLE_LABEL[it.role] || it.role || it.id || '').trim().slice(0, 10);
      var lab = document.createElement('label');
      lab.className = 'bm25-pb-it';
      lab.title = it.inMore ? '当前被收进「⋯」菜单；勾选后放回底栏直显' : '当前直显在底栏；取消勾选则收进「⋯」菜单';
      var cb = document.createElement('input');
      cb.type = 'checkbox';
      cb.checked = !it.forceMore;
      cb.setAttribute('data-bm25-pbitem', it.id);
      lab.appendChild(cb);
      lab.appendChild(document.createTextNode(name));
      box.appendChild(lab);
    });
  }
  function syncUiZoomProxy(){
    var p = $('bm25-ui-zoom-proxy'), v = $('bm25-ui-zoom-val');
    var z = readUiZoom();
    if (p && document.activeElement !== p) p.value = String(Math.round(z * 100) / 100);
    if (v) v.textContent = Math.round(z * 100) + '%';
  }
  function findUniRange(){
    return document.querySelector('#bmLsBar [id^="bmUniRange"]') || document.querySelector('#bmLsPop [id^="bmUniRange"]') || document.querySelector('[id^="bmUniRange"]');
  }
  function syncListSizeProxy(){
    var r = findUniRange(), p = $('bm25-list-size-proxy'), v = $('bm25-list-size-val');
    if (!r || !p) return;
    var val = parseInt(r.value, 10) || 115;
    if (document.activeElement !== p) p.value = String(val);
    if (v) v.textContent = val + '%';
  }
  function syncW1Adv(){
    var w1 = window.__bmW1Alpha; if (!w1 || !w1.get) return;
    var g = w1.get() || {}, panel = $('bmW10SetPanel'); if (!panel) return;
    ['maxAlpha', 'minText', 'maskAlpha'].forEach(function(k){
      if (g[k] == null) return;
      var v = String(Math.round(Number(g[k]) || 0));
      qsa('[data-bm25-w1rng="' + k + '"]', panel).forEach(function(r){ if (document.activeElement !== r && r.value !== v) r.value = v; });
      qsa('[data-bm25-w1val="' + k + '"]', panel).forEach(function(b){ if (b.textContent !== v + '%') b.textContent = v + '%'; });
    });
    qsa('[data-bm25-w1mode]', panel).forEach(function(b){ setCls(b, 'on', b.getAttribute('data-bm25-w1mode') === g.mode); });
  }

  /* ============================ 8) 事件绑定与动作 ============================ */
  function doW22Act(act){
    if (act === 'monOpen'){
      try{
        if (typeof window.__bmOpenMonitor === 'function'){ window.__bmOpenMonitor(); toast('控制台：已展开'); return; }
        if (typeof window.__bmOpenMonitorConsole === 'function'){ window.__bmOpenMonitorConsole({ via: '控制台入口' }); return; }
      }catch(e){ logErr(e); }
      var r = $('bmMonConsoleEntryUni') || $('bmMonConsoleEntrySet'); if (r){ try{ r.click(); }catch(e2){} }
      return;
    }
    if (act === 'lyricHReset'){ setLyricH(280, true); toast('歌词框高度：已恢复默认 280px'); return; }
    if (act === 'lyricPosReset'){
      try{
        if (window.__bmCardsUIW24 && window.__bmCardsUIW24.resetLyrPos) window.__bmCardsUIW24.resetLyrPos();
        else if (window.__bmW22LyricUI && window.__bmW22LyricUI.resetPos) window.__bmW22LyricUI.resetPos(false);
      }catch(e){ logErr(e); }
      return;
    }
    if (act === 'lyricSizeReset'){
      try{
        if (window.__bmCardsUIW24 && window.__bmCardsUIW24.resetCardSizes) window.__bmCardsUIW24.resetCardSizes();
        else if (window.__bmW22LyricUI && window.__bmW22LyricUI.resetSize) window.__bmW22LyricUI.resetSize(false);
      }catch(e){ logErr(e); }
      toast('歌词框尺寸已恢复自适应', 1500);
      return;
    }
  }
  function openFontPop(){
    try{ if (window.__bmW14S && typeof window.__bmW14S.close === 'function') window.__bmW14S.close(); }catch(e){ logErr(e); }
    setTimeout(function(){
      try{
        if (typeof window.openSettingsPop === 'function') window.openSettingsPop('fontSetPop');
        else if (typeof window.toggleSettingsPopById === 'function') window.toggleSettingsPopById('fontSetPop');
        else { var p = $('fontSetPop'); if (p) p.classList.remove('hidden'); }
      }catch(e2){ logErr(e2); }
    }, 90);
  }

  function setMonTitleFromSettings(val){
    /* W54：旧监控台已删除，不再读写旧状态键；名称仅转交控制台状态（可选） */
    val = String(val || '').trim().slice(0, 24);
    if (!val) return;
    if (window.__bmCardsUIW24 && typeof window.__bmCardsUIW24.setMonTitle === 'function'){
      try{ window.__bmCardsUIW24.setMonTitle(val); }catch(e){}
    }
  }


  /* ============================ 8.6) W26-UIX：内嵌当前曲时间轴预览 / 生成进度镜像 / 范围收口 ============================ */
  var LP_SIG = '';
  function curSongKey(){
    try{ return (window.__bmMain && window.__bmMain.curKey) ? String(window.__bmMain.curKey) : ''; }catch(e){ return ''; }
  }
  function pad2(n){ n = Math.floor(Number(n) || 0); return n < 10 ? ('0' + n) : String(n); }
  function fmtPreviewTime(sec){
    var t = Number(sec); if (!isFinite(t) || t < 0) t = 0;
    var cs = Math.round(t * 100), m = Math.floor(cs / 6000), rem = cs % 6000;
    return pad2(m) + ':' + pad2(Math.floor(rem / 100)) + '.' + pad2(rem % 100);
  }
  function setPreviewEmpty(list, txt){
    if (!list) return;
    var old = list.querySelector('.bm26-lp-empty');
    if (list.children.length === 1 && old && old.textContent === txt) return;
    list.innerHTML = '';
    var d = document.createElement('div');
    d.className = 'bm26-lp-empty'; d.textContent = txt;
    list.appendChild(d);
  }
  function renderLyricPreview(d){
    var box = $('bmW26LyricPreviewBox'), list = $('bmW26UiLyricPreviewList'), stEl = $('bmW26UiLyricPreviewStatus');
    if (!box || !list || !stEl) return;
    if (d === undefined){ try{ d = window.__bmLyricPreview; }catch(e){ d = null; } }
    var ck = curSongKey();
    var valid = !!(d && typeof d === 'object' && d.key && ck && String(d.key) === String(ck) && Object.prototype.toString.call(d.lines) === '[object Array]');
    if (!valid){
      var sig0 = 'EMPTY|' + ck + '|' + ((d && d.key) ? 'other' : 'none');
      if (sig0 !== LP_SIG){
        LP_SIG = sig0;
        setPreviewEmpty(list, '正在识别当前曲歌词…（点击上方「智能一键生成当前曲歌词」立即开始）');
        var t0 = (d && d.key && ck && String(d.key) !== String(ck)) ? '已切歌 · 等待当前曲歌词' : '仅显示当前曲';
        if (stEl.textContent !== t0) stEl.textContent = t0;
        stEl.title = ck ? ('当前曲键：' + ck) : '当前未播放歌曲';
      }
      return;
    }
    var lines = d.lines || [], src = String(d.source || ''), status = d.status === 'running' ? 'running' : 'done';
    /* 轻量精确签名：仅在内容变化时重建列表 DOM */
    var parts = new Array(lines.length);
    for (var i = 0; i < lines.length; i++){
      var ln = lines[i] || [];
      parts[i] = Number(ln[0]).toFixed(2) + '\u0001' + String(ln[1] == null ? '' : ln[1]);
    }
    var sig = ck + '|' + status + '|' + src + '|' + parts.join('\u0002');
    if (sig === LP_SIG) return;
    LP_SIG = sig;
    var stTxt = status === 'running' ? ('识别中 · ' + lines.length + ' 句') : ((src ? src + ' · ' : '已就绪 · ') + lines.length + ' 句');
    if (stEl.textContent !== stTxt) stEl.textContent = stTxt;
    stEl.title = '当前曲键：' + ck + (src ? (' · 来源：' + src) : '');
    if (!lines.length){
      setPreviewEmpty(list, status === 'running' ? '正在识别当前曲歌词与时间轴…' : '当前曲暂未识别到带时间轴的歌词行，可点上方按钮重试或到歌词工具台手动换源。');
      return;
    }
    var frag = document.createDocumentFragment(), maxN = Math.min(lines.length, 800);
    for (var j = 0; j < maxN; j++){
      var row = document.createElement('div'); row.className = 'bm26-lp-row';
      var tEl = document.createElement('span'); tEl.className = 'bm26-lp-t';
      var xEl = document.createElement('span'); xEl.className = 'bm26-lp-x';
      var item = lines[j] || [];
      tEl.textContent = fmtPreviewTime(item[0]);
      xEl.textContent = String(item[1] == null ? '' : item[1]);
      row.appendChild(tEl); row.appendChild(xEl);
      frag.appendChild(row);
    }
    list.innerHTML = '';
    list.appendChild(frag);
    /* 识别进行中自动跟随最新打印行（仅事件触发，不轮询） */
    if (status === 'running'){ try{ list.scrollTop = list.scrollHeight; }catch(e){} }
  }

  function ensureLyricPreviewHooks(){
    if (ensureLyricPreviewHooks.done) return;
    ensureLyricPreviewHooks.done = true;
    try{ window.addEventListener('bm-lyric-preview', function(e){ try{ renderLyricPreview(e ? e.detail : undefined); }catch(_e){} }, false); }catch(e){ logErr(e); }
    /* 切歌事件驱动重读：标题变化 / 媒体重新载入与清空时立刻按 curKey 校验，旧曲残句立即清空 */
    try{
      var nt = $('nowTitle');
      if (nt && typeof MutationObserver !== 'undefined'){
        new MutationObserver(function(){ try{ renderLyricPreview(); }catch(_e2){} })
          .observe(nt, { childList: true, characterData: true, subtree: true });
      }
    }catch(e2){}
    try{
      document.addEventListener('loadedmetadata', function(){ try{ renderLyricPreview(); }catch(_e3){} }, true);
      document.addEventListener('emptied', function(){ try{ renderLyricPreview(); }catch(_e4){} }, true);
    }catch(e3){}
    renderLyricPreview();
  }

  function syncGenProgressUi(){
    var stEl = $('bmW26UiGenStateLine'), btn = $('bmW26UiGenInlineBtn');
    if (!stEl && !btn) return;
    var sgTxtEl = $('bmSgStageTxt'), sgPctEl = $('bmSgPctTxt'), sgBtn = $('bmSgRunBtn');
    var lcStageEl = $('bmLc2GenStage'), lcPctEl = $('bmLc2GenPct'), lcBtn = $('bmLc2Gen');
    var sgTxt = sgTxtEl ? String(sgTxtEl.textContent || '').trim() : '';
    var sgPct = sgPctEl ? String(sgPctEl.textContent || '').trim() : '';
    var lcTxt = lcStageEl ? String(lcStageEl.textContent || '').trim() : '';
    var lcPct = lcPctEl ? String(lcPctEl.textContent || '').trim() : '';
    var sgBusy = !!(sgBtn && (sgBtn.disabled || /正在智能生成/.test(sgBtn.textContent || '')));
    var lcBusy = !!(lcBtn && lcBtn.disabled);
    var busy = sgBusy || lcBusy;
    var idleTxt = '空闲 · 点上方一键生成，识别出的歌词与时间轴实时显示在下方';
    var isIdleMsg = function(t){ return !t || /^(准备就绪|点击下方按钮一键生成)/.test(t); };
    var line = idleTxt;
    if (busy){
      var useLc = lcBusy && !!lcTxt;
      var st = (useLc ? lcTxt : (sgTxt || lcTxt)) || '正在处理';
      var pc = (useLc ? lcPct : (sgPct || lcPct)) || '';
      line = '正在生成 · ' + st + (pc && pc.indexOf('%') >= 0 ? (' · ' + pc) : '');
    } else {
      var last = (sgTxt && !isIdleMsg(sgTxt)) ? sgTxt : ((lcTxt && !isIdleMsg(lcTxt)) ? lcTxt : '');
      if (last) line = '状态 · ' + last + ((sgPct && sgPct === '100%') ? ' · 100%' : '');
    }
    if (stEl){
      if (stEl.textContent !== line) stEl.textContent = line;
      if (stEl.title !== line) stEl.title = line;
    }
    if (btn){
      setCls(btn, 'bm26-busy', busy);
      var bt = busy ? '⏳ 正在智能生成当前曲歌词…（实时进度见下方）' : '⚡ 智能一键生成当前曲歌词';
      if (btn.textContent !== bt) btn.textContent = bt;
    }
  }

  function ensureGenProgressHooks(){
    if (typeof MutationObserver === 'undefined') return;
    var ids = ['bmSgStageTxt', 'bmSgPctTxt', 'bmSgRunBtn', 'bmLc2GenStage', 'bmLc2GenPct', 'bmLc2Gen'];
    ids.forEach(function(id){
      var el = $(id);
      if (!el || el.__bm26GenObs) return;
      try{
        el.__bm26GenObs = true;
        new MutationObserver(function(){ try{ syncGenProgressUi(); }catch(_e){} })
          .observe(el, { childList: true, characterData: true, subtree: true, attributes: true, attributeFilter: ['disabled'] });
      }catch(e){}
    });
    syncGenProgressUi();
  }

  function startInlineGen(){
    if (!curSongKey()){ toast('请先播放一首歌曲，再生成当前曲歌词'); return; }
    ensureLyricPreviewHooks();
    /* 同步清空上一首残句（若当前曲还没有预览结果） */
    renderLyricPreview();
    try{
      if (window.__bmSmartLyrUI && typeof window.__bmSmartLyrUI.start === 'function'){
        window.__bmSmartLyrUI.start();
      } else {
        var r = $('bmSgRunBtn'), g = $('bmLc2Gen');
        if (r) r.click(); else if (g) g.click(); else { toast('智能歌词模块尚未就绪，请稍后再试'); return; }
      }
      toast('已开始为当前曲智能生成歌词，进度与时间轴见下方预览', 1800);
    }catch(e){ logErr(e); }
    setTimeout(function(){ try{ ensureGenProgressHooks(); syncGenProgressUi(); }catch(_e){} }, 120);
    setTimeout(function(){ try{ ensureGenProgressHooks(); syncGenProgressUi(); }catch(_e2){} }, 450);
  }

  function syncHomeFsSlider(){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    var r = $('bmW26UiHomeLyrFs'), vEl = $('bmW26UiHomeLyrFsVal');
    var cur = readHomeBaseFs();
    if (r && document.activeElement !== r) r.value = String(clamp(Math.round(cur), 12, 60));
    if (vEl && document.activeElement !== r) vEl.textContent = Math.round(cur) + 'px';
    /* 注音滑条与开关初值同步（原生 data-sub-cfg 委托负责后续写入与全端同步） */
    var pr = panel.querySelector('[data-sub-cfg="phonScale"]');
    var pc = panel.querySelector('[data-sub-cfg="phon"]');
    try{
      var pvv = lsGet('phon_scale', 1);
      if (pr && document.activeElement !== pr && pvv != null) pr.value = String(pvv);
      qsa('[data-sub-val="phonScale"]', panel).forEach(function(b){ b.textContent = (Number(pvv) || 1).toFixed(1) + 'x'; });
      if (pc){ if (typeof subCfg === 'function') pc.checked = !!subCfg().phon; else pc.checked = !!lsGet('phon_on', false); }
    }catch(e){}
  }

  function tidyFxHostScope(){
    var host = $('bmW18SetFx'); if (!host) return;
    qsa('[data-w18-f="lyricMode"], [data-w18-f="lyricAnim"]', host).forEach(function(ctrl){
      var row = ctrl.closest ? ctrl.closest('.w18-row') : null;
      if (row) setCls(row, 'bm26-xspace-hide', true);
    });
    /* 在被精简的歌词行原卡内放一条明确指引（节点隐藏保留在 DOM，不破坏 W18 状态绑定） */
    var animSel = host.querySelector('[data-w18-f="lyricAnim"]');
    var animCard = (animSel && animSel.closest) ? animSel.closest('.w18-card') : null;
    if (animCard && !animCard.querySelector('.bm26-fxscope-note')){
      var note = document.createElement('div');
      note.className = 'w18-tip bm26-fxscope-note';
      note.textContent = '全屏歌词的显隐与换句动效只在全屏舞台左上角「歌词设置」中调整（仅控全屏字幕，不串首页）；本卡保留背景与衬底模糊。';
      animCard.appendChild(note);
    }
    if (!host.querySelector('.bm26-fxscope-bar-note')){
      var bar = document.createElement('div');
      bar.className = 'w18-tip bm26-fxscope-bar-note';
      bar.textContent = '作用范围：下方切换「全屏舞台 / 首页」分别调节对应空间的封面、环绕律动与背景特效（互不串写）；全屏歌词本身请进全屏舞台「歌词设置」调。';
      var fb = $('bmW18FxBody');
      if (fb && fb.parentNode === host) host.insertBefore(bar, fb); else host.insertBefore(bar, host.firstChild);
    }
    if (!host.__bm26TidyObs && typeof MutationObserver !== 'undefined'){
      try{
        host.__bm26TidyObs = true;
        new MutationObserver(function(){ try{ tidyFxHostScope(); }catch(_e){} })
          .observe(host, { childList: true, subtree: true });
      }catch(e){}
    }
  }

  function bindPanelEvents(){
    var panel = $('bmW10SetPanel'); if (!panel || panel.__bmW22Bound) return;
    panel.__bmW22Bound = true;

    /* 捕获阶段：原字体弹层接管 + 内嵌 L2 归还（不阻止原 [data-w14-l2] 开浮窗） */
    panel.addEventListener('click', function(e){
      try{
        var t = e.target; if (!t || !t.closest) return;
        if (t.closest('#bmW26UiGenInlineBtn')){
          e.preventDefault(); e.stopPropagation();
          try{ e.stopImmediatePropagation(); }catch(_gi){}
          startInlineGen();
          return;
        }
        var goTabBtn = t.closest('[data-bm26-gotab]');
        if (goTabBtn){
          e.preventDefault(); e.stopPropagation();
          try{ e.stopImmediatePropagation(); }catch(_gt){}
          var gtTab = goTabBtn.getAttribute('data-bm26-gotab');
          openSetAt(gtTab === 'fx' ? 'fx' : 'lyric', gtTab === 'fx' ? '#bm25-font-unified-card' : null);
          try{ if (gtTab === 'fx' && window.__bmS2 && window.__bmS2.state && window.__bmS2.state().built){ window.__bmS2.setGroup('appearance'); window.__bmS2.setSub('text'); } }catch(_s2g){}
          return;
        }
        if (t.closest('[data-w14-open="fontSetPop"]')){
          e.preventDefault(); e.stopPropagation();
          try{ e.stopImmediatePropagation(); }catch(_e){}
          openFontPop();
          return;
        }
        if (t.closest('[data-w14-l2]')) restoreInlineL2();
      }catch(err){ logErr(err); }
    }, true);

    /* 页签与 data-w22-* 在 bubble 阶段（data-w18-tab 三个键由 W18 捕获 + 我们的 setSetTab 包装协同） */
    panel.addEventListener('click', function(e){
      try{
        var t = e.target; if (!t || !t.closest) return;
        var l2chip = t.closest('[data-bm25-l2]');
        if (l2chip){
          e.preventDefault();
          var pg = l2chip.getAttribute('data-bm25-l2');
          if (inlineL2 && inlineL2.page === pg){ restoreInlineL2(); return; }
          var card = l2chip.closest ? l2chip.closest('.w18-card') : null;
          var mount = card ? card.querySelector('.bm25-inline-mount') : null;
          if (!mount) mount = $('bm25-perf-inline-mount');
          mountInlineL2(pg, mount);
          return;
        }
        var tb = t.closest('[data-w22-tab]');
        if (tb){
          if (tb.hasAttribute('data-w18-tab')) return;
          e.preventDefault();
          showTab(tb.getAttribute('data-w22-tab'));
          return;
        }
        var clk = t.closest('[data-w22-click]');
        if (clk){
          e.preventDefault();
          var sel = clk.getAttribute('data-w22-click'), el = null;
          try{ el = document.querySelector(sel); }catch(_e){}
          if (el){ try{ el.click(); }catch(_e2){} }
          return;
        }
        var w1mode = t.closest('[data-bm25-w1mode]');
        if (w1mode){
          e.preventDefault();
          try{ if (window.__bmW1Alpha) window.__bmW1Alpha.setMode(w1mode.getAttribute('data-bm25-w1mode')); }catch(_e3){}
          syncW1Adv();
          return;
        }
        var act = t.closest('[data-w22-act]');
        if (act){ e.preventDefault(); doW22Act(act.getAttribute('data-w22-act')); return; }
      }catch(err){ logErr(err); }
    });

    panel.addEventListener('input', function(e){
      try{
        var t = e.target; if (!t) return;
        if (t.id === 'w22LyricBoxH'){ setLyricH(t.value, true); return; }
        if (t.id === 'bmW26UiHomeLyrFs'){ setSizeOnScene('home', Number(t.value)); var hv = $('bmW26UiHomeLyrFsVal'); if (hv) hv.textContent = Math.round(clamp(Number(t.value), 12, 60)) + 'px'; return; }
        if (handleFontInput(t)) return;
        if (t.id === 'bm25-ui-zoom-proxy'){
          var r = $('rngUiZoom');
          if (r){ r.value = String(t.value); dispatchInputOn(r); }
          var v = $('bm25-ui-zoom-val'); if (v) v.textContent = Math.round(Number(t.value) * 100) + '%';
          return;
        }
        if (t.id === 'bm25-lyric-color-proxy'){
          var lc = $('pickLyricColor');
          if (lc){ lc.value = String(t.value); dispatchInputOn(lc); }
          return;
        }
        if (t.id === 'bm25-list-size-proxy'){
          var ur = findUniRange();
          if (ur){
            ur.value = String(t.value);
            fontProxyBusy++;
            try{ ur.dispatchEvent(new Event('input', { bubbles: true })); }catch(_){}
            fontProxyBusy--;
          }
          var lv = $('bm25-list-size-val'); if (lv) lv.textContent = t.value + '%';
          return;
        }
      }catch(err){ logErr(err); }
    });
    panel.addEventListener('change', function(e){
      try{
        var t = e.target; if (!t) return;
        if (t.id === 'w22LyricBoxH'){ setLyricH(t.value, true); return; }
        if (handleFontChange(t)) return;
        var psel = t.getAttribute && t.getAttribute('data-bm25-proxy-sel');
        if (psel){
          var orig = $(psel);
          if (orig){
            orig.value = String(t.value);
            fontProxyBusy++;
            try{ orig.dispatchEvent(new Event('change', { bubbles: true })); orig.dispatchEvent(new Event('input', { bubbles: true })); }catch(_){}
            fontProxyBusy--;
          }
          return;
        }
        var pbid = t.getAttribute && t.getAttribute('data-bm25-pbitem');
        if (pbid){
          var pb = window.__bmPlaybar;
          if (pb && pb.setItemVisible){
            pb.setItemVisible('home', pbid, !!t.checked);
            if (pb.refresh) pb.refresh('home');
          }
          var box = $('bm25-pb-items-box'); if (box) box.__bm25Sig = '';
          setTimeout(syncPlaybarItems, 60);
          return;
        }
        if (t.id === 'bm25-list-size-proxy'){
          var ur2 = findUniRange();
          if (ur2){ ur2.value = String(t.value); try{ ur2.dispatchEvent(new Event('change', { bubbles: true })); }catch(_){} }
          return;
        }

      }catch(err){ logErr(err); }
    });
    /* W54：旧监控台旧入口/预设输入已移除，原 keydown / focusout 监听一并删除 */
  }

  function ensurePanelReady(){
    try{
      syncBodyHost();
      ensureAutoVol();
      syncMirrors();
      ensureLegacyRedirects();
      moveThemeRows();
      var h = getLyricH();
      var s = $('w22LyricBoxH'); if (s && document.activeElement !== s) s.value = String(h);
      var v = $('w22LyricBoxHVal'); if (v) v.textContent = h + 'px';
      var host = $('bmW25UiSkinHostFx');
      if (host && host.getAttribute('data-mounted') !== '1' && window.__bmCardsUIW24 && typeof window.__bmCardsUIW24.mountSkinControls === 'function'){
        window.__bmCardsUIW24.mountSkinControls(host);
      }
      syncCacheProxies();
      syncPlaybarItems();
      syncUiZoomProxy();
      syncListSizeProxy();
      syncW1Adv();
      ensureFontCard();
      /* W54：旧监控台旧入口/预设输入已移除（统一为唯一控制台） */
      try{
        tidyFxHostScope();
        syncHomeFsSlider();
        ensureLyricPreviewHooks();
        ensureGenProgressHooks();
        syncGenProgressUi();
        renderLyricPreview();
        if (window.__bmCardsUIW24 && typeof window.__bmCardsUIW24.syncCmModeUi === 'function') window.__bmCardsUIW24.syncCmModeUi();
      }catch(_w26e){ logErr(_w26e); }
    }catch(e){ logErr(e); }
  }
  function onPanelHidden(){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    if (!panel.hidden){
      closeLayoutPopIfOpen();
      ensurePanelReady();
      showTab(lastTab || 'fx');
    } else {
      restoreInlineL2();
      syncBodyHost();
    }
  }

  function legacyRedirectsDone(){
    return ['bmW15eArtBtn', 'bmW15eUkBtn', 'bmW15eLookBtn'].every(function(id){
      var b = $(id); return b && b.getAttribute('data-w18-open-fx') === '1';
    });
  }
  function ensureLegacyRedirects(){
    ['bmW15eArtBtn', 'bmW15eUkBtn', 'bmW15eLookBtn'].forEach(function(id){
      var b = $(id);
      if (b && b.getAttribute('data-w18-open-fx') !== '1'){
        try{ b.setAttribute('data-w18-open-fx', '1'); b.setAttribute('title', '打开统一特效·封面面板（首页/全屏/K歌/MV/独立窗口同一套）'); }catch(e){}
      }
    });
  }
  function watchLegacyRedirects(){
    try{
      if (legacyRedirectsDone() || !document.body) return;
      var mo = new MutationObserver(function(){
        try{
          ensureLegacyRedirects();
          if (legacyRedirectsDone()) mo.disconnect();
        }catch(e){ logErr(e); }
      });
      mo.observe(document.body, { childList: true, subtree: true });
    }catch(e){ logErr(e); }
  }
  function hookW15eEntries(){
    var api = window.__bmW15E;
    if (api && !api.__bmW22Hooked && typeof api._ensureEntries === 'function'){
      api.__bmW22Hooked = true;
      var fn = api._ensureEntries;
      api._ensureEntries = function(){
        var r = fn.apply(this, arguments);
        try{ ensureLegacyRedirects(); }catch(e){ logErr(e); }
        return r;
      };
    }
  }
  function bindObservers(){
    var panel = $('bmW10SetPanel'); if (!panel) return;
    try{
      new MutationObserver(function(){ try{ onPanelHidden(); }catch(e){ logErr(e); } })
        .observe(panel, { attributes: true, attributeFilter: ['hidden'] });
    }catch(e){ logErr(e); }
    var fx = $('bmW18FxPanel');
    if (fx){
      try{
        new MutationObserver(function(){ try{ syncBodyHost(); }catch(e){ logErr(e); } })
          .observe(fx, { attributes: true, attributeFilter: ['class'] });
      }catch(e){ logErr(e); }
    }
    var tabsEl = panel.querySelector('.w18-tabs');
    if (tabsEl){
      try{
        new MutationObserver(function(){
          try{
            var t = curTab();
            if (inlineL2 && inlineL2.mountEl){
              var op = inlineL2.mountEl.closest ? inlineL2.mountEl.closest('[data-w22-pane]') : null;
              var otab = op ? op.getAttribute('data-w22-pane') : '';
              if (otab && otab !== t) restoreInlineL2();
            }
            if (TABS.indexOf(t) >= 0) lastTab = t;
            syncTabButtons(t);
          }catch(e){ logErr(e); }
        }).observe(tabsEl, { attributes: true, subtree: true, attributeFilter: ['class'] });
      }catch(e){ logErr(e); }
    }
    var quick = panel.querySelector('.w18-quick');
    if (quick){
      try{
        new MutationObserver(function(){ try{ syncMirrors(); }catch(e){ logErr(e); } })
          .observe(quick, { subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ['class'] });
      }catch(e){ logErr(e); }
    }
    /* 原控件变化时同步代理显示（事件驱动，不轮询） */
    document.addEventListener('input', function(e){
      if (fontProxyBusy) return;
      var t = e.target;
      if (t && t.id === 'rngUiZoom'){ syncUiZoomProxy(); syncFontUi(); }
    }, false);
    document.addEventListener('change', function(e){
      if (fontProxyBusy) return;
      var t = e.target;
      if (t && t.id === 'selKtvFont' && !FS_ST.linkFamily) syncFontUi();
    }, false);
  }

  /* ============================ 9) 旧入口 API 包装 ============================ */
  function hookApis(){
    var w14 = window.__bmW14S;
    if (w14 && !w14.__bmW22Hooked){
      w14.__bmW22Hooked = true;
      if (typeof w14.open === 'function'){
        var oOpen = w14.open;
        w14.open = function(cat){
          restoreInlineL2();
          var r = oOpen.apply(this, arguments);
          try{ onOpenRouted(cat); }catch(e){ logErr(e); }
          return r;
        };
      }
      if (typeof w14.setCat === 'function'){
        var oSetCat = w14.setCat;
        w14.setCat = function(cat){
          try{ var t = CAT2TAB[cat]; if (t) showTab(t); }catch(e){ logErr(e); }
          return oSetCat.apply(this, arguments);
        };
      }
      if (typeof w14.openL2 === 'function'){
        var oL2 = w14.openL2;
        w14.openL2 = function(page){
          /* 任何 openL2 调用（含测试与外部代码）前先精确归还内嵌节点 */
          restoreInlineL2();
          var args = Array.prototype.slice.call(arguments), self = this;
          try{
            var t = l2Tab(page);
            if (t){
              var panel = $('bmW10SetPanel');
              if (panel && panel.hidden){ try{ w14.open(); }catch(e){} }
              ensurePanelReady();
              showTab(t);
              var api1 = window.__bmFxCtlW18;
              if (api1 && typeof api1.isAuto === 'function' && typeof api1.setAuto === 'function'){
                try{ api1.setAuto(api1.isAuto()); }catch(e2){}
              }
              setTimeout(function(){ restoreInlineL2(); try{ oL2.apply(self, args); }catch(e3){ logErr(e3); } }, 80);
              return true;
            }
          }catch(e){ logErr(e); }
          return oL2.apply(self, args);
        };
      }
      if (typeof w14.openLegacy === 'function'){
        var oLegacy = w14.openLegacy;
        w14.openLegacy = function(kind){
          try{
            if (kind === 'lookPop'){
              var api0 = window.__bmFxCtlW18;
              if (api0 && typeof api0.openFx === 'function'){ api0.openFx(); return; }
            }
            if (kind === 'themePop'){ openSetAt('fx', '#w22CardTheme'); return; }
            if (kind === 'fontSetPop'){ openFontPop(); return; }
          }catch(e){ logErr(e); }
          return oLegacy.apply(this, arguments);
        };
      }
    }
    var w10 = window.__bmW10;
    if (w10 && !w10.__bmW22Hooked){
      w10.__bmW22Hooked = true;
      if (typeof w10.openSettings === 'function'){
        var o10 = w10.openSettings;
        w10.openSettings = function(cat){
          restoreInlineL2();
          var r = o10.apply(this, arguments);
          try{ onOpenRouted(cat); }catch(e){ logErr(e); }
          return r;
        };
      }
    }
    var api = window.__bmFxCtlW18;
    if (api && !api.__bmW22Hooked){
      api.__bmW22Hooked = true;
      var oTab = api.setSetTab;
      if (typeof oTab === 'function'){
        api.setSetTab = function(t){
          if (TABS.indexOf(t) >= 0 && t !== 'fx' && t !== 'play' && t !== 'sys'){ showTab(t); return true; }
          var r = oTab.apply(this, arguments);
          try{ if (TABS.indexOf(t) >= 0) showTab(t); }catch(e){ logErr(e); }
          return r;
        };
      }
      var oPS = api.panelState;
      if (typeof oPS === 'function'){
        api.panelState = function(){
          var r = oPS.apply(this, arguments) || {};
          try{
            r.tab = curTab(); r.tabLabel = TAB_LABEL[curTab()] || ''; r.tabs = TABS.slice();
            r.w22 = w22Debug();
          }catch(e){ logErr(e); }
          return r;
        };
      }
    }
  }

  function bindLegacyBtn(id, tab, focus){
    var b = $(id); if (!b || b.__bmW22Bound) return;
    b.__bmW22Bound = true;
    b.addEventListener('click', function(e){
      try{ e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){} }catch(_e2){}
      openSetAt(tab || lastTab || 'fx', focus);
    }, true);
  }
  function wrapLegacyButtons(){
    bindLegacyBtn('btnLook', 'fx', null);
    bindLegacyBtn('btnThemeBtn', 'fx', '#w22CardTheme');
    bindLegacyBtn('btnFontBtn', 'lyric', '#w22CardFont');
    bindLegacyBtn('btnSysBtn', null, null);
  }

  /* ============================ 10) 调试 / 测试接口 ============================ */
  function w22Debug(){
    var panel = $('bmW10SetPanel'), fx = $('bmW18FxPanel'), body = $('bmW18FxBody'), setFx = $('bmW18SetFx');
    var panes = panel ? panel.querySelector('.w18-panes') : null;
    var active = panel ? panel.querySelector('.w18-pane.on') : null;
    return {
      booted: !!W._booted, version: VERSION,
      tab: curTab(), lastTab: lastTab, tabLabel: TAB_LABEL[curTab()] || '',
      setOpen: !!(panel && !panel.hidden), fxOpen: !!(fx && fx.classList.contains('open')),
      bodyParent: (body && body.parentNode) ? (body.parentNode.id || body.parentNode.tagName || '') : '',
      bodyInSettings: !!(body && setFx && setFx.contains(body)),
      fxBodyCount: document.querySelectorAll('#bmW18FxBody').length,
      setFxCount: document.querySelectorAll('#bmW18SetFx').length,
      tabs: panel ? qsa('[data-w22-tab]', panel).length : 0,
      legacyTabs: panel ? qsa('[data-w18-tab]', panel).length : 0,
      panes: panel ? qsa('[data-w22-pane]', panel).length : 0,
      activeCards: active ? qsa('.w18-card', active).length : 0,
      moreCards: panel ? qsa('.w18-more', panel).length : 0,
      fxControlsInSettings: panel ? qsa('#bmW18SetFx [data-w18-f]', panel).length : 0,
      l2Btns: panel ? qsa('[data-w14-l2]', panel).map(function(b){ return b.getAttribute('data-w14-l2'); }) : [],
      inlineL2: inlineL2 ? inlineL2.page : '',
      paneScroll: panes ? { sh: panes.scrollHeight, ch: panes.clientHeight } : null,
      activeScroll: active ? { sh: active.scrollHeight, ch: active.clientHeight } : null,
      avQuick: !!$('avQuickGrp'), avRow: !!$('avSetRow'), avSetBtn: !!$('avSetBtn'),
      lyricH: getLyricH(),
      movedRows: (function(){ var m = $('w22MovedRows'); return m ? m.children.length : 0; })(),
      errors: ERRORS.slice()
    };
  }

  /* ============================ 11) 启动 ============================ */
  function init(){
    if (W._booted) return true;
    var panel = $('bmW10SetPanel'), api = window.__bmFxCtlW18;
    if (!panel || !api || !api._booted || panel.getAttribute('data-w18-set') !== '1') return false;
    if (!$('bmW18FxPanel') || !$('bmW18FxBody')) return false;
    W._booted = true;

    panel.classList.add('w22-set', 'bm25-set');
    panel.setAttribute('data-w14-built', '1');
    panel.innerHTML = settingsHtml();

    syncBodyHost();
    ensurePanelReady();
    hookW15eEntries();
    watchLegacyRedirects();
    normalizeL2();
    moveThemeRows();
    bindPanelEvents();
    bindObservers();
    hookApis();
    wrapLegacyButtons();
    showTab(lastTab);
    syncMirrors();
    setLyricH(getLyricH(), false);
    applySavedFontOnBoot();
    if (FS_ST.customized) ensureFontCard();

    window.__bmW22 = {
      version: VERSION,
      ready: true,
      tabs: TABS.slice(),
      labels: TAB_LABEL,
      open: function(tab, focus){ openSetAt(tab || lastTab || 'fx', focus); return true; },
      openSettingsAt: function(tab, focus){ openSetAt(tab, focus); return true; },
      openL2: function(page){
        try{
          restoreInlineL2();
          var t = l2Tab(page);
          if (t){ openSetAt(t); }
          if (page && window.__bmW14S && typeof window.__bmW14S.openL2 === 'function') return window.__bmW14S.openL2(page);
        }catch(e){ logErr(e); }
        return false;
      },
      showTab: showTab,
      curTab: curTab,
      route: onOpenRouted,
      syncBodyHost: syncBodyHost,
      restoreInlineL2: restoreInlineL2,
      mountInlineL2: mountInlineL2,
      state: w22Debug,
      errors: function(){ return ERRORS.slice(); }
    };
    return true;
  }

  function boot(){
    if (W._booted) return;
    var ok = false;
    try{ ok = init(); }catch(e){ logErr(e); }
    if (!ok && (++W._tries) < 240) setTimeout(boot, 40);
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once: true });
  else setTimeout(boot, 0);
})();
