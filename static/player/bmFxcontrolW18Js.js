
(function(){
  if (window.__bmFxCtlW18Init) return;
  window.__bmFxCtlW18Init = true;
  'use strict';

  var VERSION = 'w18-1.0-w25fx2';
  var LS_KEY = 'bm_w18_fxctl_v1';
  var PARTS = ['ring', 'ringLen', 'bgfx', 'stageBg', 'backdrop', 'coverFrame', 'lyric', 'lyricAnim', 'cover'];
  var ERRORS = [];
  function logErr(e){ try{ ERRORS.push(String((e && e.message) || e || 'err')); if (ERRORS.length > 30) ERRORS.shift(); }catch(_e){} }

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.min(b, Math.max(a, v)); }
  function num(v, d){ v = Number(v); return isFinite(v) ? v : d; }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;' })[c]; }); }

  var W = { auto: true, ul: {}, open: false, setTab: 'fx', fxView: 'stage', _syncing: false, _inMaster: false, _syncT: 0, _setOpen: false, _lockT: {}, _booted: false, _started: false };

  function W15E(){ try{ return window.__bmW15E || null; }catch(e){ return null; } }
  function toast(msg){
    try{ if (window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(String(msg), 1700); return; } }catch(e){}
    try{ if (typeof window.toast === 'function'){ window.toast(String(msg), 1700); return; } }catch(e2){}
  }

  /* ============================ 本地持久化（总开关 + 用户手动锁集合） ============================ */
  function saveLS(){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ v: 1, auto: !!W.auto, ul: W.ul || {} })); }catch(e){}
  }
  function loadLS(){
    var raw = null, has = false;
    try{ raw = JSON.parse(localStorage.getItem(LS_KEY) || 'null'); has = !!raw; }catch(e){ raw = null; }
    if (raw && typeof raw === 'object'){
      W.auto = raw.auto !== false;
      W.ul = (raw.ul && typeof raw.ul === 'object') ? raw.ul : {};
    } else {
      W.auto = true; W.ul = {};
      var w = W15E();
      if (w){ try{ W.auto = !!w.prefs().enabled; }catch(e){} }
      saveLS();
    }
    // 清洗：ul 只允许 PARTS
    var clean = {};
    PARTS.forEach(function(p){ if (W.ul && W.ul[p]) clean[p] = 1; });
    W.ul = clean;
  }
  function markUl(part){ if (!part) return; if (!W.ul[part]){ W.ul[part] = 1; saveLS(); } }

  /* ============================ 设置面板 HTML（极简：3 页签 + 顶部外露条） ============================ */
  var THEMES = [
    { k:'nebula',  n:'星夜',     c:'linear-gradient(135deg,#0b1830,#2a6fa8)' },
    { k:'sakura',  n:'樱粉',     c:'linear-gradient(135deg,#3a1530,#fb7299)' },
    { k:'ocean',   n:'海盐',     c:'linear-gradient(135deg,#0b2a33,#3be3c8)' },
    { k:'ember',   n:'暖金',     c:'linear-gradient(135deg,#33200b,#ffb347)' },
    { k:'crimson', n:'绯红',     c:'linear-gradient(135deg,#330b14,#ff5f6e)' },
    { k:'mood',    n:'随歌情绪', c:'linear-gradient(135deg,#5ef2ff,#fb7299,#b98bff)' }
  ];
  function themeDotsHtml(){
    return THEMES.map(function(t){
      return '<button type="button" class="w18-theme-dot" data-w14-theme="' + t.k + '" title="主题：' + t.n + '" aria-label="主题：' + t.n + '" style="background:' + t.c + '"></button>';
    }).join('');
  }

  /* 首页特效纯手动区：直接读写 mainLayers / bm_layers_main 与 applyScopeLayers('main')，不碰 D 手动锁与自动系统 */
  function homeControlsHtml(){
    return ''
      + '<div class="w18-hero">'
      +   '<span class="w18-hero-tip">首页特效 · 独立全手动（只写 bm_layers_main，与全屏舞台/自动挡完全隔离）</span>'
      + '</div>'
      + '<div class="w18-fx-grid">'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">首页环绕律动 <span class="w18-tag man">手动 · 首页</span></div>'
      +     '<div class="w18-row"><span>环绕开关</span><div class="w18-seg"><button type="button" data-w18-hf="ringOn" data-v="1">开</button><button type="button" data-w18-hf="ringOn" data-v="0">关</button></div></div>'
      +     '<div class="w18-row"><span>环绕样式</span><select data-w18-hf="ringStyle" data-lsel="ringStyle" data-lscope="main" aria-label="首页环绕律动样式"></select></div>'
      +     '<div class="w18-row"><span>律动长度</span><input type="range" data-w18-hf="ringLen" data-lrng="ringLen" data-lscope="main" min="12" max="90" step="1" aria-label="首页律动长度"><b data-w18-hout="ringLen">36</b></div>'
      +     '<div class="w18-tip">首页环绕独立于全屏环绕：开关与样式只作用于首页封面外圈与外延浮层。</div>'
      +   '</section>'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">首页背景特效 <span class="w18-tag man">手动 · 首页</span></div>'
      +     '<div class="w18-row"><span>背景开关</span><div class="w18-seg"><button type="button" data-w18-hf="bgFxOn" data-v="1">开</button><button type="button" data-w18-hf="bgFxOn" data-v="0">关</button></div></div>'
      +     '<div class="w18-row"><span>背景样式</span><select data-w18-hf="bgFxStyle" data-lsel="bgFxStyle" data-lscope="main" aria-label="首页背景特效样式"></select></div>'
      +     '<div class="w18-row"><span>不透明度</span><input type="range" data-w18-hf="bgFxAlpha" data-lrng="bgFxAlpha" data-lscope="main" min="10" max="100" step="1" aria-label="首页背景特效不透明度"><b data-w18-hout="bgFxAlpha">65%</b></div>'
      +     '<div class="w18-row"><span>融合方式</span><select data-w18-hf="bgBlend" data-lsel="bgBlend" data-lscope="main" aria-label="首页背景特效融合方式"></select></div>'
      +     '<div class="w18-tip">首页背景画布位于底层 UI 之下，不会挡住卡片按钮与文字；只由你在这里手动开关。</div>'
      +   '</section>'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">首页封面 <span class="w18-tag man">手动 · 首页</span></div>'
      +     '<div class="w18-row"><span>封面显隐</span><div class="w18-seg"><button type="button" data-w18-hf="coverOn" data-v="1">显示</button><button type="button" data-w18-hf="coverOn" data-v="0">隐藏</button></div></div>'
      +     '<div class="w18-row"><span>封面样式</span><select data-w18-hf="coverStyle" data-lsel="coverStyle" data-lscope="main" aria-label="首页封面样式"><option value="plain">纯封面方形</option><option value="vinyl">黑胶唱片</option><option value="cd">CD 镜面</option></select></div>'
      +     '<div class="w18-tip">直接复用首页图层状态 mainLayers 与 applyScopeLayers(\'main\')：不写全屏手动锁 D，也不触发自动化重算。</div>'
      +     '<div class="w18-beatbox" data-w18-beatbox="home">'
      +       '<div class="w18-bt">首页动次打次（底鼓弹动 + 震动 + 光影）</div>'
      +       '<div class="w18-row"><span>首页开关</span><div class="w18-seg"><button type="button" data-w18-hf="beatOn" data-v="1">开</button><button type="button" data-w18-hf="beatOn" data-v="0">关</button></div></div>'
      +       '<div class="w18-row"><span>首页强度</span><input type="range" data-w18-hf="beatStrength" min="0" max="100" step="1" aria-label="首页动次打次强度"><b data-w18-hout="beatHomeAmp">1.00x</b></div>'
      +       '<div class="w18-row"><span>参数共享</span><div class="w18-seg"><button type="button" data-w18-hf="beatSync" data-v="1">与全屏共享</button><button type="button" data-w18-hf="beatSync" data-v="0">各自独立</button></div></div>'
      +       '<div class="w18-tip" data-w18-hout="beatHomeTip">引擎/包络算法与自动强度档位全站共享 1 套；手动参数默认首页与全屏各自独立。</div>'
      +     '</div>'
      +   '</section>'
      + '</div>';
  }

  function fxControlsHtml(){
    /* W41-FXCLEAN：重排为「一行状态条 + 5 卡（封面|背景 / 动次打次|环绕 / 歌词通栏）」。data-w18-f / data-v / data-w18-out / data-w18-tag /
       data-w18-view / data-w18-viewpane / data-w18-partbody 的名称与取值全部沿用旧版；仅移除全屏面板里的「参数共享 beatSync」两条按钮。
       本 HTML 同时供 #bmW18FxBody（特效面板 / KTV 镜像克隆）与 #bmW18SetFx（W22 设置面板）使用，新类 fx2-* 仅在 #bmW18FxPanel.bm-fx-v2 下生效。 */
    return ''
      + '<div class="w18-scopebar fx2-scopebar">'
      +   '<div class="w18-seg" role="tablist" aria-label="特效控制作用域">'
      +     '<button type="button" data-w18-view="stage" class="on" role="tab" aria-selected="true">全屏舞台</button>'
      +     '<button type="button" data-w18-view="home" role="tab" aria-selected="false">首页</button>'
      +   '</div>'
      +   '<span class="w18-hero-tip" data-w18-out="scopeTip">全屏舞台视图：环绕律动与背景特效可分别切换自动 / 手动。</span>'
      + '</div>'
      + '<div data-w18-viewpane="stage" class="fx2-pane fx2-pane-stage">'
      + '<div class="w18-hero fx2-status">'
      +   '<button type="button" class="w18-master fx2-master" data-w18-f="auto" aria-pressed="true" title="总开关：批量把所有子项切到跟随自动或手动（各子项仍可单独切回自动）"><span>按系统偏好自动调整</span><b>开</b></button>'
      +   '<span class="w18-hero-tip fx2-status-tip" data-w18-out="autoTip">开：自动调整未手动锁定的子项；环绕与背景也可在下方单独切换自动/手动。</span>'
      +   '<button type="button" class="w18-mini fx2-reset" data-w18-f="resetAll" title="恢复自动：清除全部手动锁定并恢复自动调整">恢复自动</button>'
      + '</div>'
      + '<div class="w18-fx-grid fx2-grid">'
      +   '<section class="w18-card fx2-card-cover">'
      +     '<div class="w18-ct"><span class="fx2-ct-t">封面 / 唱片</span><span class="w18-tag" data-w18-tag="cover">自动</span></div>'
      +     '<div class="w18-row"><span>显示封面</span><div class="w18-seg fx2-seg-on"><button type="button" data-w18-f="coverShow" data-v="1">显示</button><button type="button" data-w18-f="coverShow" data-v="0">隐藏</button></div></div>'
      +     '<div class="w18-row"><span>封面样式</span><div class="w18-seg"><button type="button" data-w18-f="coverStyle" data-v="plain">方形</button><button type="button" data-w18-f="coverStyle" data-v="vinyl">黑胶唱片</button><button type="button" data-w18-f="coverStyle" data-v="cd">CD 镜面</button></div></div>'
      +     '<div class="w18-row"><span>大小</span><input type="range" data-w18-f="coverSize" min="8" max="60" step="1" aria-label="封面大小"><b data-w18-out="coverSize">24%</b></div>'
      +     '<div class="w18-row"><span>横向位置</span><input type="range" data-w18-f="coverX" min="0" max="100" step="1" aria-label="封面横向位置"><b data-w18-out="coverX">3%</b></div>'
      +     '<div class="w18-row"><span>纵向位置</span><input type="range" data-w18-f="coverY" min="0" max="100" step="1" aria-label="封面纵向位置"><b data-w18-out="coverY">72%</b></div>'
      +     '<div class="w18-chips"><span class="w18-clb">快捷位置</span><button type="button" data-w18-f="coverPos" data-v="tl">左上</button><button type="button" data-w18-f="coverPos" data-v="tr">右上</button><button type="button" data-w18-f="coverPos" data-v="bl">左下</button><button type="button" data-w18-f="coverPos" data-v="br">右下</button><button type="button" data-w18-f="coverPos" data-v="center">居中</button></div>'
      +   '</section>'
      +   '<section class="w18-card fx2-card-bg">'
      +     '<div class="w18-ct"><span class="fx2-ct-t">背景特效</span><span class="w18-tag" data-w18-tag="bgPart">自动</span></div>'
      +     '<div class="w18-subctl"><span>背景特效模式</span><div class="w18-seg"><button type="button" data-w18-f="partAutoBg" data-v="1">自动</button><button type="button" data-w18-f="partAutoBg" data-v="0">手动</button></div></div>'
      +     '<div data-w18-partbody="bgfx" data-w18-autolock="1">'
      +       '<div class="w18-row"><span>背景特效</span><div class="w18-seg fx2-seg-on"><button type="button" data-w18-f="bgOn" data-v="1">开</button><button type="button" data-w18-f="bgOn" data-v="0">关</button></div></div>'
      +       '<div class="w18-row"><span>特效款式</span><select data-w18-f="bgStyle" aria-label="背景特效款式"></select></div>'
      +       '<div class="w18-row"><span>不透明度</span><input type="range" data-w18-f="bgAlpha" min="10" max="100" step="1" aria-label="背景特效不透明度"><b data-w18-out="bgAlpha">62%</b></div>'
      +       '<div class="w18-row"><span>舞台背景</span><select data-w18-f="stageBg" aria-label="舞台背景来源"><option value="solid">主题渐变</option><option value="mvblur">毛玻璃 MV</option><option value="mv">清晰 MV</option></select></div>'
      +       '<div class="w18-row"><span>特效衬底</span><select data-w18-f="backdrop" aria-label="特效衬底"><option value="clear">透明无底</option><option value="glass">毛玻璃衬底</option><option value="dim">深色衬底</option></select></div>'
      +     '</div>'
      +     '<div class="w18-tip" data-w18-out="bgModeTip">自动挡控制中：背景特效独立跟随场景，不受环绕手动挡影响。</div>'
      +   '</section>'
      +   '<section class="w18-card fx2-card-beat">'
      +     '<div class="w18-ct"><span class="fx2-ct-t">动次打次</span></div>'
      +     '<div class="w18-row"><span>节拍弹动</span><div class="w18-seg fx2-seg-on"><button type="button" data-w18-f="beatOn" data-v="1">开</button><button type="button" data-w18-f="beatOn" data-v="0">关</button></div></div>'
      +     '<div class="w18-row"><span>节拍强度</span><input type="range" data-w18-f="beatStrength" min="0" max="100" step="1" aria-label="动次打次强度"><b data-w18-out="beatStrengthAmp">1.00x</b></div>'
      +     '<div class="w18-row"><span>自动强度</span><div class="w18-seg"><button type="button" data-w18-f="intensity" data-v="0">低（收敛）</button><button type="button" data-w18-f="intensity" data-v="1">标准</button><button type="button" data-w18-f="intensity" data-v="2">高（丰富）</button></div></div>'
      +     '<div class="w18-tip" data-w18-out="beatTip">默认关闭 · 手动开启后随底鼓轻弹。</div>'
      +   '</section>'
      +   '<section class="w18-card fx2-card-ring">'
      +     '<div class="w18-ct"><span class="fx2-ct-t">环绕律动</span><span class="w18-tag" data-w18-tag="ringPart">自动</span></div>'
      +     '<div class="w18-subctl"><span>环绕律动模式</span><div class="w18-seg"><button type="button" data-w18-f="partAutoRing" data-v="1">自动</button><button type="button" data-w18-f="partAutoRing" data-v="0">手动</button></div></div>'
      +     '<div data-w18-partbody="ring" data-w18-autolock="1">'
      +       '<div class="w18-row"><span>环绕款式</span><select data-w18-f="stage" aria-label="舞台环形特效款式"></select></div>'
      +       '<div class="w18-row"><span>律动长度</span><input type="range" data-w18-f="ringLen" min="12" max="90" step="1" aria-label="律动长度"><b data-w18-out="ringLen">36</b></div>'
      +     '</div>'
      +     '<div class="w18-tip" data-w18-out="ringModeTip">自动挡控制中：按画面自动选择环绕与律动。</div>'
      +   '</section>'
      +   '<section class="w18-card fx2-card-lyric">'
      +     '<div class="w18-ct"><span class="fx2-ct-t">歌词行为 / 模糊度</span><span class="w18-tag" data-w18-tag="lyric">自动</span></div>'
      +     '<div class="fx2-rows">'
      +     '<div class="w18-row"><span>程序歌词</span><div class="w18-seg"><button type="button" data-w18-f="lyricMode" data-v="auto">跟随自动</button><button type="button" data-w18-f="lyricMode" data-v="show">显示</button><button type="button" data-w18-f="lyricMode" data-v="hide">隐藏</button></div></div>'
      +     '<div class="w18-row"><span>换句动效</span><select data-w18-f="lyricAnim" aria-label="歌词换句动效"></select></div>'
      +     '<div class="w18-row"><span>背景模糊</span><input type="range" data-w18-f="blurBg" min="0" max="60" step="1" aria-label="背景毛玻璃模糊"><b data-w18-out="blurBg">16px</b></div>'
      +     '<div class="w18-row"><span>衬底模糊</span><input type="range" data-w18-f="blurBd" min="0" max="48" step="1" aria-label="衬底毛玻璃模糊"><b data-w18-out="blurBd">16px</b></div>'
      +     '</div>'
      +     '<div class="w18-tip fx2-tip-lyric">封面、环绕、背景与模糊度只作用于全屏舞台；首页特效请在桌面面板切到「首页」视图单独调整。</div>'
      +   '</section>'
      + '</div>'
      + '</div>'
      + '<div data-w18-viewpane="home" style="display:none">' + homeControlsHtml() + '</div>';
  }

  function setFxView(v){
    W.fxView = (v === 'home') ? 'home' : 'stage';
    try{ refreshFxUI(); }catch(e){}
    return W.fxView;
  }

  function playHtml(){
    return ''
      + '<div class="w18-grid2">'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">播放</div>'
      +     '<div class="w18-row"><span>倍速</span><div class="w18-seg" id="bmW14RateChips"><button type="button" data-w14-rate="0.5">0.5x</button><button type="button" data-w14-rate="0.75">0.75x</button><button type="button" data-w14-rate="1">1x</button><button type="button" data-w14-rate="1.25">1.25x</button><button type="button" data-w14-rate="1.5">1.5x</button><button type="button" data-w14-rate="2">2x</button></div><b class="w18-val" id="bmW14RateVal">1.00x</b></div>'
      +     '<div class="w18-row"><span>倒放</span><button type="button" class="w18-btn" data-w14-act="revToggle" id="bmW14RevQ">正放</button></div>'
      +     '<div class="w18-btns"><button type="button" class="w18-btn pri" data-w14-open="mixer">🎚 调音台</button><button type="button" class="w18-btn" data-w14-open="plmgr">📋 歌单管理</button><button type="button" class="w18-btn" data-w14-open="download">⬇ 下载中心</button><button type="button" class="w18-btn" data-w14-open="comments">💬 评论区</button></div>'
      +   '</section>'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">歌词与字幕</div>'
      +     '<div class="w18-row"><span>字幕自动生成</span><button type="button" class="w18-btn" data-w14-act="subToggle" aria-pressed="false"><i class="w18-dot"></i><span class="w14-sublbl">字幕自动生成：关</span></button></div>'
      +     '<div class="w18-row"><span>歌词工具</span><div class="w18-btns"><button type="button" class="w18-btn pri" data-w14-open="lyricConsole">🎵 打开歌词工具</button><button type="button" class="w18-btn" data-w14-act="genSub">✨ 生成字幕</button><button type="button" class="w18-btn" data-w14-act="openSrc">🔎 换源</button><button type="button" class="w18-btn" data-w14-act="songId">🎧 听歌识曲</button></div></div>'
      +     '<div class="w18-row"><span>歌词外观</span><button type="button" class="w18-btn" data-w14-open="fontSetPop">🔤 字体 / 颜色 / 切句动效</button></div>'
      +   '</section>'
      + '</div>';
  }

  function sysHtml(){
    return ''
      + '<div class="w18-grid3">'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">性能与硬件</div>'
      +     '<div class="w18-btns"><button type="button" class="w18-btn" data-w14-tier="auto">自动</button><button type="button" class="w18-btn" data-w14-tier="eco">省电</button><button type="button" class="w18-btn" data-w14-tier="balanced">均衡</button><button type="button" class="w18-btn" data-w14-tier="high">全特效</button></div>'
      +     '<div class="w18-tip" id="bmW14TierStatus">当前：读取中…</div>'
      +     '<div class="w18-tip" id="bmW14HwSummary" style="opacity:.82"></div>'
      +   '</section>'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">动效开关</div>'
      +     '<div class="w18-switches" id="bmW14PerfSwitches">'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="uiTrans"><span>界面过渡动画</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="anim"><span>装饰动画</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="homeFx"><span>首页封面变换 / 环绕</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="stageFx"><span>全屏舞台特效</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="lyricAnim"><span>歌词换句过渡</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="guardOn"><span>性能保护</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="detect"><span>画面内容检测</span></label>'
      +       '<label class="w18-sw"><input type="checkbox" data-w14-perf="autoAlign"><span>自动读歌词 / 打轴</span></label>'
      +     '</div>'
      +   '</section>'
      +   '<section class="w18-card">'
      +     '<div class="w18-ct">卡片布局</div>'
      +     '<div class="w18-seg w18-showbtns"><button type="button" data-c9-show="ctl">🎤 唱片卡</button><button type="button" data-c9-show="lyr">📝 歌词卡</button><button type="button" data-c9-show="que">🎵 队列卡</button></div>'
      +     '<div class="w18-btns" style="margin-top:6px"><button type="button" class="w18-btn" data-w14-open="autoArrange">自动排布</button><button type="button" class="w18-btn" data-w14-open="resetLayout">重置布局</button><button type="button" class="w18-btn" data-w14-open="openLayout">角落布局</button></div>'
      +   '</section>'
      + '</div>'
      + '<section class="w18-card w18-more">'
      +   '<div class="w18-ct">更多设置（二级面板，点开即用）</div>'
      +   '<div class="w18-btns">'
      +     '<button type="button" class="w18-btn" data-w14-open="alpha">◐ 透明度与毛玻璃</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="themePop">🎨 主题背景</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="fontSetPop">🔤 字体与歌词显示</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-storage">📁 存储位置</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-cache">🧹 缓存与清理</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-server">🔌 启动与网络</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-rest">🛌 屏保与壁纸</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-asr">☁ 云字幕与识别</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-migrate">📦 换电脑转移</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="sys-sr">🔬 超分与 4K 跑分</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="perf-hw">🖥 硬件信息</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="perf-fx">🎨 特效档位 / HDR</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="perf-video">🎞 视频背景 / 缓存</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="perf-sublyric">📝 后台字幕 / 读歌词</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="perf-detect">🔍 画面检测等</button>'
      +     '<button type="button" class="w18-btn" data-w14-l2="perf-guard">🛡 性能保护细节</button>'
      +     '<button type="button" class="w18-btn" data-w14-act="monConsole">&gt;_ 控制台</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="account">👤 账号</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="share">📱 手机访问</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="reimport">🔄 刷新曲库</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="fullstage">⛶ 全屏舞台</button>'
      +     '<button type="button" class="w18-btn" data-w14-open="pureToggle">🪟 纯净视图</button>'
      +   '</div>'
      + '</section>';
  }

  function settingsHtml(){
    return ''
      + '<div class="w18-ui w18-set-wrap">'
      +   '<div class="w18-head">'
      +     '<span class="w18-mark">⚙</span><strong>设置</strong>'
      +     '<span class="w18-sub">常用项直接外露 · 单面板 3 页签 · 最多两层</span>'
      +     '<button type="button" class="w18-x" id="bmW18SetClose" title="关闭（Esc）" aria-label="关闭设置">×</button>'
      +   '</div>'
      +   '<div class="w18-quick" role="region" aria-label="常用快捷">'
      +     '<div class="w18-qgrp" title="主题配色"><span class="w18-qlb">主题</span><span class="w18-themes" id="bmW14Themes">' + themeDotsHtml() + '</span><button type="button" class="w18-qbtn" data-w14-act="lumToggle" id="bmW14LumQ">亮暗：暗色</button></div>'
      +     '<div class="w18-qgrp" title="音量"><span class="w18-qlb">音量</span><input type="range" class="w18-vol" id="bmW14Vol" min="0" max="100" step="1" value="80" aria-label="音量"><b class="w18-qval" id="bmW14VolVal">80%</b></div>'
      +     '<div class="w18-qgrp" title="歌词字号倍率"><span class="w18-qlb">字号</span><button type="button" class="w18-qbtn" data-w14-act="fontDec" aria-label="减小歌词字号">A−</button><b class="w18-qval" id="bmW14FontVal">1.0x</b><button type="button" class="w18-qbtn" data-w14-act="fontInc" aria-label="增大歌词字号">A＋</button></div>'
      +     '<div class="w18-qgrp"><button type="button" class="w18-qbtn" data-w14-act="lyricToggle" id="bmW14LyricQ">隐藏歌词</button></div>'
      +     '<div class="w18-qgrp"><span class="w18-qlb">动效</span><button type="button" class="w18-qbtn" data-w14-act="fxMaster" id="bmW14FxQ">动效总开关：开</button><button type="button" class="w18-qbtn" data-w14-act="transToggle" id="bmW14TransQ">过渡动画：开</button></div>'
      +   '</div>'
      +   '<div class="w18-tabs" role="tablist">'
      +     '<button type="button" class="w18-tab on" data-w18-tab="fx" role="tab" aria-selected="true">画面与特效</button>'
      +     '<button type="button" class="w18-tab" data-w18-tab="play" role="tab" aria-selected="false">播放与歌词</button>'
      +     '<button type="button" class="w18-tab" data-w18-tab="sys" role="tab" aria-selected="false">性能与系统</button>'
      +   '</div>'
      +   '<div class="w18-panes">'
      +     '<section class="w18-pane on" data-w18-pane="fx" role="tabpanel" aria-label="画面与特效"><div id="bmW18SetFx">' + fxControlsHtml() + '</div></section>'
      +     '<section class="w18-pane" data-w18-pane="play" role="tabpanel" aria-label="播放与歌词">' + playHtml() + '</section>'
      +     '<section class="w18-pane" data-w18-pane="sys" role="tabpanel" aria-label="性能与系统">' + sysHtml() + '</section>'
      +   '</div>'
      + '</div>';
  }

  function buildSettingsUI(){
    var panel = $('bmW10SetPanel');
    if (!panel) return false;
    if (panel.getAttribute('data-w14-built') !== '1') return false;
    if (panel.getAttribute('data-w18-set') === '1' && panel.querySelector('.w18-set-wrap')) return true;
    panel.classList.add('w18-set');
    panel.setAttribute('data-w18-set', '1');
    panel.innerHTML = settingsHtml();
    setSetTab(W.setTab || 'fx');
    return true;
  }

  function setSetTab(tab){
    if (['fx', 'play', 'sys'].indexOf(tab) < 0) tab = 'fx';
    W.setTab = tab;
    var panel = $('bmW10SetPanel'); if (!panel) return;
    qsa('[data-w18-tab]', panel).forEach(function(b){
      var on = b.getAttribute('data-w18-tab') === tab;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    qsa('[data-w18-pane]', panel).forEach(function(p){
      var on = p.getAttribute('data-w18-pane') === tab;
      if (p.classList.contains('on') !== on) p.classList.toggle('on', on);
    });
  }

  /* ============================ 手动特效 / 封面面板 ============================ */
  function buildFxPanel(){
    if ($('bmW18FxPanel')) return $('bmW18FxPanel');
    var p = document.createElement('div');
    p.id = 'bmW18FxPanel';
    p.className = 'w18-ui w18-fx-panel bm-fx-v2';
    p.setAttribute('role', 'dialog');
    p.setAttribute('aria-label', '手动特效与封面控制');
    p.setAttribute('aria-hidden', 'true');
    p.innerHTML = ''
      + '<div class="w18-head"><strong>🎛 手动特效与封面</strong><span class="w18-sub" data-w18-out="hdrState">自动调整：开</span><button type="button" class="w18-x" data-w18-close="fx" title="收起（Esc）" aria-label="关闭手动特效面板">×</button></div>'
      + '<div class="w18-body" id="bmW18FxBody">' + fxControlsHtml() + '</div>';
    document.body.appendChild(p);
    ['click', 'pointerdown', 'mousedown', 'dblclick', 'wheel', 'touchstart'].forEach(function(ev){
      p.addEventListener(ev, function(e){ try{ e.stopPropagation(); }catch(_e){} }, false);
    });
    return p;
  }

  function closeLegacyPops(){
    try{ if (typeof window.closeAllSettingsPops === 'function') window.closeAllSettingsPops(); }catch(e){}
    ['lookPop', 'themePop', 'fontSetPop', 'sysSetPop'].forEach(function(id){ var el = $(id); if (el) el.classList.add('hidden'); });
    var ap = $('bmCardAlphaPop'); if (ap) ap.classList.remove('on');
    ['mixerPop', 'plMgrPop', 'fxBlurPop'].forEach(function(id){ var el = $(id); if (el) el.classList.add('hidden'); });
    var lt = $('fxsLyrTools'); if (lt) lt.classList.remove('open');
    try{ qsa('.bm16-more-panel.open').forEach(function(el){ el.classList.remove('open'); }); }catch(e){}
    try{ var lay = $('bmW9LayoutPop'); if (lay && lay.classList.contains('on')) lay.classList.remove('on'); }catch(e){}
  }
  function closeW15e(){ try{ if (window.__bmW15E && typeof window.__bmW15E.closePanel === 'function') window.__bmW15E.closePanel(); }catch(e){} }
  function closeSettingsPanel(){ try{ if (window.__bmW14S && typeof window.__bmW14S.close === 'function') window.__bmW14S.close(); }catch(e){} }
  function closeL2(){ try{ if (window.__bmW14S && typeof window.__bmW14S.closeL2 === 'function') window.__bmW14S.closeL2(); }catch(e){} }

  function closeOthersForFx(){
    closeW15e();
    closeSettingsPanel();   // 内部同时关闭二级面板
    closeLegacyPops();
  }
  function closeOthersForSet(){
    closeFx(true);
    closeW15e();
    closeLegacyPops();
  }
  function onSettingsOpened(){
    closeFx(true);
    closeW15e();
    closeL2();
    closeLegacyPops();
  }

  function fsEl(){ try{ return document.fullscreenElement || document.webkitFullscreenElement || null; }catch(e){ return null; } }
  function hostSync(){
    try{
      var p = $('bmW18FxPanel'); if (!p) return;
      var fe = fsEl();
      var host = (fe && fe !== document.documentElement && fe !== document.body) ? fe : document.body;
      if (p.parentNode !== host){ host.appendChild(p); }
    }catch(e){}
  }

  function openFx(opts){
    buildFxPanel();
    var p = $('bmW18FxPanel'); if (!p) return false;
    /* W41-FXCLEAN：按打开来源切换「全屏精简版」/「桌面完整版」。opts.fromFs=true → 加 bm-fx-fs（隐藏作用域页签、首页视图与首页专属注入项）；
       无参调用（W19 openUnifiedPanel、W22 openLegacy('lookPop')、toggleFx 等）一律按桌面模式，保持桌面原有全部功能。 */
    try{
      var fromFs = !!(opts && opts.fromFs);
      p.classList.add('bm-fx-v2');
      p.classList.toggle('bm-fx-fs', fromFs);
      if (fromFs && W.fxView !== 'stage') W.fxView = 'stage';
    }catch(_e){}
    closeOthersForFx();
    W.open = true;
    p.classList.add('open');
    p.setAttribute('aria-hidden', 'false');
    try{ var tb = $('bmW18FxTopBtn'); if (tb) tb.classList.add('on'); var bb = $('bmW18FxBarBtn'); if (bb) bb.classList.add('on'); }catch(e){}
    hostSync();
    refreshFxUI();
    return true;
  }
  function closeFx(){
    var p = $('bmW18FxPanel');
    var was = !!W.open;
    W.open = false;
    if (p){ p.classList.remove('open'); p.classList.remove('bm-fx-fs'); p.setAttribute('aria-hidden', 'true'); }
    try{ var tb = $('bmW18FxTopBtn'); if (tb) tb.classList.remove('on'); var bb = $('bmW18FxBarBtn'); if (bb) bb.classList.remove('on'); }catch(e){}
    return was;
  }
  function toggleFx(opts){ return W.open ? closeFx() : openFx(opts); }

  /* ============================ 入口按钮 ============================ */
  function ensureTopBtn(){
    if ($('bmW18FxTopBtn')) return;
    var actions = document.querySelector('.top-actions'); if (!actions) return;
    var b = document.createElement('button');
    b.type = 'button'; b.id = 'bmW18FxTopBtn'; b.className = 'btn-ghost bm-w18-topfx';
    b.title = '手动特效与封面控制（桌面 / 全屏通用）：封面显隐与样式、舞台 / 环形 / 背景特效、歌词行为、模糊度、按系统偏好自动调整总开关';
    b.setAttribute('aria-haspopup', 'dialog');
    b.innerHTML = '<span class="bm-w18-topfx-ic">🎛</span><span class="bm-w18-topfx-lb">特效·封面</span>';
    var anchor = $('bmW10SetBtn');
    if (anchor && anchor.parentNode === actions) actions.insertBefore(b, anchor);
    else actions.insertBefore(b, actions.firstChild);
  }
  function ensureBarBtn(){
    var bar = $('fxsArtBar'); if (!bar) return;
    if ($('bmW18FxBarBtn')) return;
    var b = document.createElement('button');
    b.type = 'button'; b.id = 'bmW18FxBarBtn'; b.className = 'fxs-tgl bm-w18-entry';
    b.title = '手动特效与封面控制：封面显隐 / 样式 / 位置、舞台 / 环形 / 背景特效、歌词行为、模糊度、按系统偏好自动调整总开关';
    b.innerHTML = '<span style="margin-right:4px">🎛</span><span>手动特效</span>';
    var art = $('bmW15eArtBtn');
    if (art && art.parentNode === bar && art.nextSibling) bar.insertBefore(b, art.nextSibling);
    else bar.insertBefore(b, bar.firstChild);
  }
  function ensureEntries(){ ensureTopBtn(); ensureBarBtn(); }

  /* ============================ 状态读取 ============================ */
  function stageRect(){
    var st = $('fxStage');
    try{ var r = st ? st.getBoundingClientRect() : null; if (r && r.width > 4 && r.height > 4) return { width: r.width, height: r.height }; }catch(e){}
    return { width: window.innerWidth || 1280, height: window.innerHeight || 720 };
  }
  function coverEffective(){
    var w = W15E();
    if (!w) return { show: true, x: 0.03, y: 0.72, size: 0.24, manual: false };
    var d = {}, dom = {}, st = {};
    try{ d = w.manual() || {}; }catch(e){}
    try{ dom = w.dom() || {}; }catch(e){}
    try{ st = w.state() || {}; }catch(e){}
    if (d.cover && d.cover.on){
      return { show: !!d.cover.show, x: clamp(d.cover.x, 0, 1), y: clamp(d.cover.y, 0, 1), size: clamp(d.cover.size, 0.08, 0.75), manual: true };
    }
    var cp = (st.cover && st.cover.plan) || {};
    var mode = (st.cover && st.cover.mode) || 'default';
    var show = !(cp.show === false || mode === 'hide' || cp.hideForEmbedded === true);
    if (dom.coverOn === false) show = false;
    var size = clamp(num(cp.size, 0.24), 0.08, 0.75);
    var x, y;
    if (mode === 'default' || !cp.mode){
      var r = stageRect();
      var hN = size * r.width / Math.max(1, r.height);
      x = clamp((1 - size) / 2, 0, 1);
      y = clamp(0.5 - hN / 2, 0.02, 0.85);
    } else {
      x = clamp(num(cp.left != null ? cp.left : cp.x, 0.03), 0, 1);
      y = clamp(num(cp.top != null ? cp.top : cp.y, 0.72), 0, 1);
    }
    return { show: show, x: x, y: y, size: size, manual: false };
  }

  function effectiveAll(){
    var w = W15E();
    var out = {
      auto: !!W.auto, cover: { show: true, x: 0.03, y: 0.72, size: 0.24 },
      coverStyle: 'plain', coverShow: true, stage: 'off', ringLen: 36,
      bgOn: false, bgStyle: 'wmp_bars_waves', bgAlpha: 62, stageBg: 'mv', backdrop: 'clear',
      lyricMode: 'auto', lyricHidden: false, lyricAnim: 'fade', blurBg: 16, blurBd: 16, beatStrength: 33
    };
    var d = {}, dom = {}, st = {};
    if (w){
      try{ d = w.manual() || {}; }catch(e){}
      try{ dom = w.dom() || {}; }catch(e){}
      try{ st = w.state() || {}; }catch(e){}
    }
    out.cover = coverEffective();
    if (d.coverFrame && d.coverFrame.on) out.coverStyle = (d.coverFrame.show === false) ? '' : (d.coverFrame.style || 'plain');
    else out.coverStyle = (dom.coverOn === false) ? '' : (dom.coverStyle || 'plain');
    out.coverShow = !!(out.cover.show && out.coverStyle);
    out.stage = (d.ring && d.ring.on) ? (d.ring.value || 'off') : (dom.stage || 'off');
    out.ringLen = Math.round(clamp((d.ringLen && d.ringLen.on) ? d.ringLen.value : num(dom.ringLen, 36), 12, 90));
    out.bgOn = (d.bgfx && d.bgfx.on) ? (d.bgfx.enabled !== false) : !!dom.bgFxOn;
    out.bgStyle = (d.bgfx && d.bgfx.on) ? (d.bgfx.style || 'wmp_bars_waves') : (dom.bgFxStyle || 'wmp_bars_waves');
    out.bgAlpha = Math.round(clamp((d.bgfx && d.bgfx.on) ? d.bgfx.alpha : num(dom.bgFxAlpha, 62), 10, 100));
    out.stageBg = (d.stageBg && d.stageBg.on) ? (d.stageBg.value || 'mvblur') : (dom.stageBg || 'mvblur');
    out.backdrop = (d.backdrop && d.backdrop.on) ? (d.backdrop.value || 'clear') : (dom.backdrop || 'clear');
    out.lyricMode = (d.lyric && d.lyric.on) ? (d.lyric.hide ? 'hide' : 'show') : 'auto';
    out.lyricHidden = !!(st.lyrics && st.lyrics.any);
    out.lyricAnim = (d.lyricAnim && d.lyricAnim.on) ? (d.lyricAnim.value || 'fade') : (dom.lyricAnim || 'fade');
    var nb = $('rngFxBgBlur'), nd = $('rngFxBdBlur');
    if (nb) out.blurBg = Math.round(clamp(nb.value, 0, 60));
    if (nd) out.blurBd = Math.round(clamp(nd.value, 0, 48));
    try{ var bs = beatStateSafe(); if (bs.strength != null) out.beatStrength = Math.round(clamp(Number(bs.strength), 0, 1) * 100); }catch(e){}
    return out;
  }

  /* ============================ 下拉选项（来自既有下拉，保持完全一致） ============================ */
  var BG_FALLBACK = [
    ['wmp_bars_waves', '条形波形 · 经典均衡柱'], ['audio_smooth', '极光声波 · 平滑曲线'],
    ['v1_fuzz_gold', '绒毛光球 · 暖金黄'], ['v2_ridge', '声波山脊 · 平行竖线'], ['wmp_mystify', '魔幻水母 · 霓虹多边形'],
    ['ncs_neon', '霓虹圆环 · 纯净光刃'], ['luma_ice', '流光球 · 冰蓝']
  ];
  var LA_FALLBACK = [['fade', '柔和淡入（默认）'], ['none', '无动效直切'], ['rise', '轻盈上浮'], ['blur', '柔焦转清'], ['up', '上下平移']];
  /* 环绕/律动/圆形跟随白名单（RING_LIKE ∪ FX_SHOW_STYLES ∪ audio_smooth）：剔除 gl_* 与全屏视觉属性款 */
  var RING_STAGE_WHITE = {
    mc_ring: 1, ncs_neon: 1, avee_mirror: 1, audio_smooth: 1, orbit_burst: 1,
    luma_web: 1, ncs_prism: 1, spiral_tower: 1, v1_ripple_orbs: 1,
    luma_ice: 1, luma_cyan: 1, luma_violet: 1, raiden_storm: 1
  };
  var RING_STAGE_FALLBACK_NAMES = {
    raiden_storm: '雷罚 · 紫电战曲',
    mc_ring: '节拍光环 · 经典光柱', ncs_neon: '霓虹圆环 · 纯净光刃',
    avee_mirror: '镜像频谱 · 双侧律动', audio_smooth: '极光声波 · 平滑曲线',
    orbit_burst: '星环绽放 · 粒子轨道', luma_web: '细密经纬 · 蛛网光环', ncs_prism: '锐利星环 · 刻度光环',
    spiral_tower: '盘旋声波 · 螺旋环塔', v1_ripple_orbs: '同心涟漪 · 波纹圆池', luma_ice: '流光球 · 冰蓝',
    luma_cyan: '流光球 · 青碧', luma_violet: '流光球 · 星紫'
  };
  function stageOptions(){
    var list = [{ v: 'off', t: '关闭（无环形特效）' }], seen = { off: 1 }, found = {};
    /* 只过滤 W18 面板列表，绝不删改原生 #fxStageArtSel 的 option（保护 normalizeStageId 校验） */
    var s2 = $('fxStageArtSel');
    if (s2){
      Array.prototype.forEach.call(s2.options, function(o){
        var v = o.value;
        if (!v || !RING_STAGE_WHITE[v] || seen[v]) return;
        seen[v] = 1; found[v] = 1;
        list.push({ v: v, t: String(o.textContent || v).trim() });
      });
    }
    for (var k in RING_STAGE_WHITE){
      if (RING_STAGE_WHITE.hasOwnProperty(k) && !found[k] && !seen[k]){
        seen[k] = 1; list.push({ v: k, t: RING_STAGE_FALLBACK_NAMES[k] || k });
      }
    }
    return list;
  }
  function homeRingOptions(curStyle){
    var base = stageOptions(), out = [], seen = {};
    for (var i = 0; i < base.length; i++){ if (base[i].v !== 'off'){ out.push(base[i]); seen[base[i].v] = 1; } }
    if (curStyle && !seen[curStyle]) out.push({ v: String(curStyle), t: String(curStyle) + '（当前款）' });
    return out;
  }
  function bgBlendOptions(){
    var out = [], seen = {}, s = document.querySelector('#layerPanelMount [data-lsel="bgBlend"][data-lscope="fx"]');
    if (s) Array.prototype.forEach.call(s.options, function(o){ if (o.value && !seen[o.value]){ seen[o.value] = 1; out.push({ v: o.value, t: String(o.textContent || o.value).trim() }); } });
    if (!out.length) out = [{ v: 'screen', t: '滤色融合（screen）' }, { v: 'lighter', t: '线性加亮（lighter）' }, { v: 'overlay', t: '叠加融合（overlay）' }, { v: 'normal', t: '普通透明（normal）' }];
    return out;
  }
  function partAutoState(){
    var pa = { ring: true, bgfx: true, cover: true, lyric: true };
    try{
      var sa = window.__bmStageAuto;
      if (sa){
        if (typeof sa.getPartAuto === 'function'){ var r = sa.getPartAuto(); if (r && typeof r === 'object'){ for (var k in pa) if (typeof r[k] === 'boolean') pa[k] = r[k]; } }
        else if (typeof sa.get === 'function'){ var st = sa.get(); if (st && st.partAuto){ for (var k2 in pa) if (typeof st.partAuto[k2] === 'boolean') pa[k2] = st.partAuto[k2]; } }
      }
    }catch(e){}
    return pa;
  }
  function curIntensityVal(){
    try{
      var sa = window.__bmStageAuto;
      if (sa){
        if (typeof sa.getIntensity === 'function') return clamp(Math.round(Number(sa.getIntensity())), 0, 2);
        if (typeof sa.get === 'function'){ var st = sa.get(); if (st && st.intensity != null) return clamp(Math.round(Number(st.intensity)), 0, 2); }
      }
    }catch(e){}
    return 1;
  }
  function beatStateSafe(){
    try{ var bx = window.__bmCoverFxW21; if (bx && typeof bx.get === 'function') return bx.get() || {}; }catch(e){}
    return {};
  }

  function bgOptions(){
    var list = [], seen = {}, s = $('fxBgArtSel');
    if (s){
      Array.prototype.forEach.call(s.options, function(o){
        var v = o.value; if (!v || v === 'off' || seen[v]) return; seen[v] = 1;
        list.push({ v: v, t: String(o.textContent || v).trim() });
      });
    }
    if (!list.length) BG_FALLBACK.forEach(function(it){ list.push({ v: it[0], t: it[1] }); });
    return list;
  }
  function laOptions(){
    var list = [], seen = {}, s = $('selFxLyricAnim') || $('fltAnim');
    if (s && s.options && s.options.length > 1){
      Array.prototype.forEach.call(s.options, function(o){
        var v = o.value; if (!v || seen[v]) return; seen[v] = 1;
        list.push({ v: v, t: String(o.textContent || v).trim() });
      });
    }
    if (!list.length) LA_FALLBACK.forEach(function(it){ list.push({ v: it[0], t: it[1] }); });
    return list;
  }
  function buildOptions(sel, list){
    var sig = list.map(function(it){ return it.v + ':' + it.t; }).join('|');
    if (sel.__w18sig === sig) return;
    sel.__w18sig = sig;
    sel.innerHTML = list.map(function(it){ return '<option value="' + esc(it.v) + '">' + esc(it.t) + '</option>'; }).join('');
  }
  function setSelectVal(sel, v){
    var s = String(v == null ? '' : v), hit = false;
    for (var i = 0; i < sel.options.length; i++){ if (sel.options[i].value === s){ hit = true; break; } }
    if (!hit && sel.options.length) s = sel.options[0].value;
    if (sel.value !== s) sel.value = s;
  }

  /* ============================ UI 刷新 ============================ */
  function readHomeLayers(){
    try{ if (typeof mainLayers !== 'undefined' && mainLayers) return mainLayers; }catch(e){}
    try{ var j = JSON.parse(localStorage.getItem('bm_layers_main') || '{}'); return (j && typeof j === 'object') ? j : {}; }catch(e){ return {}; }
  }
  function refreshHomeUi(root){
    var ml = readHomeLayers();
    var rOpts = homeRingOptions(ml.ringStyle), bgOpts = bgOptions(), blendOpts = bgBlendOptions();
    qsa('[data-w18-hf="ringStyle"]', root).forEach(function(sel){ buildOptions(sel, rOpts); setSelectVal(sel, ml.ringStyle || 'mc_ring'); });
    qsa('[data-w18-hf="bgFxStyle"]', root).forEach(function(sel){ buildOptions(sel, bgOpts); setSelectVal(sel, ml.bgFxStyle || 'wmp_bars_waves'); });
    qsa('[data-w18-hf="bgBlend"]', root).forEach(function(sel){ buildOptions(sel, blendOpts); setSelectVal(sel, ml.bgBlend || 'screen'); });
    qsa('[data-w18-hf="coverStyle"]', root).forEach(function(sel){ setSelectVal(sel, ml.coverStyle || 'plain'); });
    qsa('[data-w18-hf="ringLen"]', root).forEach(function(r){ var v = String(Math.round(clamp(num(ml.ringLen, 36), 12, 90))); if (document.activeElement !== r && r.value !== v) r.value = v; });
    qsa('[data-w18-hf="beatStrength"]', root).forEach(function(r){ try{ var hp3 = window.__bmCoverFxW21.getScenePrefs('home'); var v = String(Math.round(hp3.strength * 100)); if (document.activeElement !== r && r.value !== v) r.value = v; }catch(e){} });
    qsa('[data-w18-hf="bgFxAlpha"]', root).forEach(function(r){ var v = String(Math.round(clamp(num(ml.bgFxAlpha, 65), 10, 100))); if (document.activeElement !== r && r.value !== v) r.value = v; });
    qsa('[data-w18-hf]', root).forEach(function(el){
      var f = el.getAttribute('data-w18-hf'), v = el.getAttribute('data-v');
      if (el.tagName !== 'BUTTON') return;
      var on = false;
      if (f === 'ringOn') on = (v === '1') === !!ml.ringOn;
      else if (f === 'bgFxOn') on = (v === '1') === !!ml.bgFxOn;
      else if (f === 'coverOn') on = (v === '1') === (ml.coverOn !== false);
      else if (f === 'beatOn'){ try{ var hp0 = window.__bmCoverFxW21.getScenePrefs('home'); on = (v === '1') === (!!hp0.enabled || (v === '0' && !!hp0.userOff)); if (!hp0.enabled && !hp0.userOff) on = false; }catch(e){ on = false; } }
      else if (f === 'beatSync'){ try{ on = (v === '1') === !!window.__bmCoverFxW21.getSyncScenes(); }catch(e){} }
      el.classList.toggle('on', on);
    });
    qsa('[data-w18-hout]', root).forEach(function(el){
      var k = el.getAttribute('data-w18-hout'), txt = '';
      if (k === 'ringLen') txt = String(Math.round(clamp(num(ml.ringLen, 36), 12, 90)));
      else if (k === 'bgFxAlpha') txt = Math.round(clamp(num(ml.bgFxAlpha, 65), 10, 100)) + '%';
      else if (k === 'beatHomeAmp'){ try{ var hp1 = window.__bmCoverFxW21.getScenePrefs('home'); txt = (0.6 + hp1.strength * 1.4).toFixed(2) + 'x'; }catch(e){} }
      else if (k === 'beatHomeTip'){ try{ var hp2 = window.__bmCoverFxW21.getScenePrefs('home'); txt = hp2.syncScenes ? '当前：首页与全屏共用同一组手动开关/强度；自动挡强度档位仍共享。' : '当前：首页独立手动参数（全屏怎么调不影响这里）；想一起调可点「与全屏共享」。'; }catch(e){} }
      if (txt && el.textContent !== txt) el.textContent = txt;
    });
  }

  function refreshFxUI(){
    var eff = effectiveAll();
    var d = {}; try{ var w0 = W15E(); if (w0) d = w0.manual() || {}; }catch(e){}
    var coverManual = !!((d.cover && d.cover.on) || (d.coverFrame && d.coverFrame.on));
    var fxManual = !!((d.ring && d.ring.on) || (d.ringLen && d.ringLen.on) || (d.bgfx && d.bgfx.on) || (d.stageBg && d.stageBg.on) || (d.backdrop && d.backdrop.on));
    var lyricManual = !!((d.lyric && d.lyric.on) || (d.lyricAnim && d.lyricAnim.on));
    var pa = partAutoState();
    var ringAuto = pa.ring !== false, bgAuto = pa.bgfx !== false;
    var bs = beatStateSafe();
    var beatOn = !!bs.enabled;
    var beatAmp = (bs.amp != null && isFinite(Number(bs.amp))) ? Number(bs.amp) : (0.5 + clamp(num(bs.strength, 0.333), 0, 1) * 1.5);
    var inten = curIntensityVal();
    var roots = [];
    var fxBody = $('bmW18FxBody'); if (fxBody) roots.push(fxBody);
    var setFx = $('bmW18SetFx'); if (setFx && (!fxBody || !setFx.contains(fxBody))) roots.push(setFx);
    var stOpts = stageOptions(), bgOpts = bgOptions(), laOpts = laOptions();

    roots.forEach(function(root){
      qsa('[data-w18-f="beatStrength"]', root).forEach(function(r){ if (document.activeElement !== r){ var sv = String(Math.round(clamp(num(bs.strength, 0.4), 0, 1) * 100)); if (r.value !== sv) r.value = sv; } });
      /* 视图切换：只切本地显示，不动任何业务状态 */
      qsa('[data-w18-view]', root).forEach(function(b){
        var on = b.getAttribute('data-w18-view') === (W.fxView || 'stage');
        if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        b.setAttribute('aria-selected', on ? 'true' : 'false');
      });
      qsa('[data-w18-viewpane]', root).forEach(function(p){
        var on = p.getAttribute('data-w18-viewpane') === (W.fxView || 'stage');
        var disp = on ? '' : 'none';
        if (p.style.display !== disp) p.style.display = disp;
      });

      qsa('[data-w18-f="stage"]', root).forEach(function(sel){ buildOptions(sel, stOpts); setSelectVal(sel, eff.stage); });
      qsa('[data-w18-f="bgStyle"]', root).forEach(function(sel){ buildOptions(sel, bgOpts); setSelectVal(sel, eff.bgStyle); });
      qsa('[data-w18-f="lyricAnim"]', root).forEach(function(sel){ buildOptions(sel, laOpts); setSelectVal(sel, eff.lyricAnim); });

      qsa('[data-w18-f]', root).forEach(function(el){
        var f = el.getAttribute('data-w18-f'), v = el.getAttribute('data-v');
        var tag = el.tagName;
        if (tag === 'INPUT'){
          var iv = eff[f];
          if (iv != null && el.type === 'range'){
            if (document.activeElement !== el && String(el.value) !== String(iv)) el.value = String(iv);
          }
          return;
        }
        if (tag === 'SELECT') return;
        if (f === 'auto'){
          if (el.classList.contains('on') !== !!W.auto) el.classList.toggle('on', !!W.auto);
          var ap = W.auto ? 'true' : 'false';
          if (el.getAttribute('aria-pressed') !== ap) el.setAttribute('aria-pressed', ap);
          var bb = el.querySelector('b');
          if (bb){ var tt = W.auto ? '开' : '关'; if (bb.textContent !== tt) bb.textContent = tt; }
          return;
        }
        if (f === 'coverShow'){ var on1 = (v === '1') === !!eff.coverShow; if (el.classList.contains('on') !== on1) el.classList.toggle('on', on1); return; }
        if (f === 'coverStyle'){ var on2 = String(eff.coverStyle) === v; if (el.classList.contains('on') !== on2) el.classList.toggle('on', on2); return; }
        if (f === 'bgOn'){ var on3 = (v === '1') === !!eff.bgOn; if (el.classList.contains('on') !== on3) el.classList.toggle('on', on3); return; }
        if (f === 'lyricMode'){ var on4 = eff.lyricMode === v; if (el.classList.contains('on') !== on4) el.classList.toggle('on', on4); return; }
        if (f === 'partAutoRing'){ var pr = (v === '1') === ringAuto; if (el.classList.contains('on') !== pr) el.classList.toggle('on', pr); return; }
        if (f === 'partAutoBg'){ var pb = (v === '1') === bgAuto; if (el.classList.contains('on') !== pb) el.classList.toggle('on', pb); return; }
        if (f === 'beatOn'){ var bo = (v === '1') === beatOn; if (el.classList.contains('on') !== bo) el.classList.toggle('on', bo); return; }
        if (f === 'beatSync'){ var sy = false; try{ sy = (v === '1') === !!window.__bmCoverFxW21.getSyncScenes(); }catch(e){} if (el.classList.contains('on') !== sy) el.classList.toggle('on', sy); return; }
        if (f === 'intensity'){ var io = Number(v) === inten; if (el.classList.contains('on') !== io) el.classList.toggle('on', io); el.setAttribute('aria-pressed', io ? 'true' : 'false'); return; }
      });

      /* 环绕 / 背景各自的自动-手动子面板：自动时禁用滑条/下拉并标注「自动挡控制中」 */
      qsa('[data-w18-partbody]', root).forEach(function(bodyEl){
        var pk = bodyEl.getAttribute('data-w18-partbody');
        var isAuto = (pk === 'ring') ? ringAuto : bgAuto;
        var lockAttr = isAuto ? '1' : '0';
        if (bodyEl.getAttribute('data-w18-autolock') !== lockAttr) bodyEl.setAttribute('data-w18-autolock', lockAttr);
        qsa('input, select, button', bodyEl).forEach(function(c){ if (!!c.disabled !== isAuto) c.disabled = isAuto; });
      });

      var outs = {
        coverSize: Math.round(clamp(eff.cover.size, 0.08, 0.6) * 100) + '%',
        coverX: Math.round(clamp(eff.cover.x, 0, 1) * 100) + '%',
        coverY: Math.round(clamp(eff.cover.y, 0, 1) * 100) + '%',
        ringLen: String(eff.ringLen),
        bgAlpha: eff.bgAlpha + '%',
        blurBg: eff.blurBg + 'px',
        blurBd: eff.blurBd + 'px',
        beatStrengthAmp: beatAmp.toFixed(2) + 'x',
        beatTip: beatOn ? ('已开启 · 底鼓冲击轻弹（当前 ' + beatAmp.toFixed(2) + 'x），可随时关闭。') : '默认关闭 · 手动开启后随底鼓轻弹；高强度自动挡仅在未手动关时温和开启。',
        ringModeTip: ringAuto ? '自动挡控制中：环绕按场景自动切换（滑条已锁定；切「手动」可独立微调）。' : '手动挡：环绕调整只作用于环绕，不影响背景特效自动挡。',
        bgModeTip: bgAuto ? '自动挡控制中：背景特效按场景自动切换，不受环绕手动挡影响。' : '手动挡：背景特效按你的设置保持，不影响环绕律动自动挡。',
        scopeTip: (W.fxView === 'home') ? '首页视图：纯手动直写首页图层，不碰全屏手动锁与自动挡。' : '全屏舞台视图：环绕律动与背景特效可分别切换自动 / 手动。',
        hdrState: W.auto ? '自动调整：开' : '自动调整：关（批量手动，可单选自动）',
        autoTip: W.auto
          ? '开：自动子项按场景推荐运行；环绕 / 背景可在下方各自单独切自动或手动。'
          : '批量手动中：你仍可把环绕或背景其中一项单独切回「自动」。'
      };
      qsa('[data-w18-out]', root).forEach(function(el){
        var k = el.getAttribute('data-w18-out'), val = outs[k];
        if (val != null && el.textContent !== val) el.textContent = val;
      });
      var tags = {
        cover: coverManual || !W.auto,
        fx: fxManual || !W.auto,
        ringPart: !ringAuto,
        bgPart: !bgAuto,
        lyric: lyricManual || !W.auto
      };
      qsa('[data-w18-tag]', root).forEach(function(el){
        var k = el.getAttribute('data-w18-tag');
        if (!(k in tags)) return;
        var man = !!tags[k];
        el.classList.toggle('man', man);
        el.classList.toggle('off', false);
        var txt = man ? '手动' : '自动';
        if (el.textContent !== txt) el.textContent = txt;
      });
      refreshHomeUi(root);
    });

    try{
      var b = document.body;
      if (b){
        if (b.classList.contains('bm-w18-auto-on') !== !!W.auto) b.classList.toggle('bm-w18-auto-on', !!W.auto);
        if (b.classList.contains('bm-w18-auto-off') !== !W.auto) b.classList.toggle('bm-w18-auto-off', !W.auto);
        if (b.getAttribute('data-bm-w18-auto') !== (W.auto ? '1' : '0')) b.setAttribute('data-bm-w18-auto', W.auto ? '1' : '0');
        var th = b.getAttribute('data-theme') || '';
        if (th){
          qsa('#bmW14Themes [data-w14-theme]').forEach(function(x){
            var on = x.getAttribute('data-w14-theme') === th;
            if (x.classList.contains('on') !== on) x.classList.toggle('on', on);
          });
        }
      }
    }catch(e){}
  }

  /* 首页手动控件写入：只改 mainLayers 并走 applyScopeLayers('main')，不碰 D 锁、不 emitChange 触发自动 */
  function handleHomeField(el){
    if (!el) return;
    var f = el.getAttribute('data-w18-hf'), v = el.getAttribute('data-v');
    if (f === 'beatOn' || f === 'beatStrength' || f === 'beatSync'){
      try{
        var bxh = window.__bmCoverFxW21;
        if (bxh && f === 'beatOn') bxh.set({ scene: 'home', enabled: v === '1' });
        else if (bxh && f === 'beatStrength') bxh.set({ scene: 'home', strength: clamp(num(el.value, 40), 0, 100) / 100 });
        else if (bxh && f === 'beatSync') bxh.set({ syncScenes: v === '1' });
      }catch(e){ logErr(e); }
      try{ var fbr = $('bmW18FxBody'); if (fbr) refreshHomeUi(fbr); }catch(e){}
      try{ refreshFxUI(); }catch(e){}
      return;
    }
    var ml = readHomeLayers();
    if (!ml || typeof ml !== 'object') return;
    if (f === 'ringOn') ml.ringOn = (v === '1');
    else if (f === 'ringStyle'){ ml.ringStyle = String(el.value || 'mc_ring'); if (ml.ringStyle !== 'off') ml.ringOn = true; }
    else if (f === 'ringLen') ml.ringLen = Math.round(clamp(num(el.value, 36), 12, 90));
    else if (f === 'bgFxOn') ml.bgFxOn = (v === '1');
    else if (f === 'bgFxStyle') ml.bgFxStyle = String(el.value || 'wmp_bars_waves');
    else if (f === 'bgFxAlpha') ml.bgFxAlpha = Math.round(clamp(num(el.value, 65), 10, 100));
    else if (f === 'bgBlend') ml.bgBlend = String(el.value || 'screen');
    else if (f === 'coverOn') ml.coverOn = (v === '1');
    else if (f === 'coverStyle'){ ml.coverStyle = String(el.value || 'plain'); ml.coverOn = true; }
    else return;

    try{ localStorage.setItem('bm_layers_main', JSON.stringify(ml)); }catch(e){}
    try{
      if (typeof applyScopeLayers === 'function') applyScopeLayers('main');
      else {
        if (typeof applyMainLayers === 'function') applyMainLayers();
        if (typeof syncLayerPanelUi === 'function') syncLayerPanelUi();
      }
    }catch(e){ logErr(e); }
    /* W63 统一环绕开关：首页面板手动改环绕 → 同步到全屏（fxLayers） */
    if (f === 'ringOn' || f === 'ringStyle' || f === 'ringLen') syncRingPrefs('main');
    try{ if (window.__bmFxRenderW18 && typeof window.__bmFxRenderW18.refresh === 'function') window.__bmFxRenderW18.refresh(); }catch(e){}
    try{
      var roots = [], fb = $('bmW18FxBody'), sf = $('bmW18SetFx');
      if (fb) roots.push(fb); if (sf && !sf.contains(fb)) roots.push(sf);
      for (var i = 0; i < roots.length; i++) refreshHomeUi(roots[i]);
    }catch(e){}
  }

  /* ============================ 总开关：按系统偏好自动调整 ============================ */
  function writeW15ePref(on){
    var cb = $('bmW15eAutoOn'); if (!cb) return false;
    if (!!cb.checked !== !!on){
      cb.checked = !!on;
      try{ cb.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
    }
    return true;
  }
  function writeW4(on){
    try{
      var w4 = window.__bmW4CoverHide;
      if (w4 && typeof w4.setEnabled === 'function' && typeof w4.state === 'function'){
        if (!!w4.state().enabled !== !!on) w4.setEnabled(!!on);
      }
    }catch(e){}
  }

  function snapshotForOff(){
    var w = W15E(), out = {};
    if (!w) return out;
    var d = {}, dom = {}, st = {};
    try{ d = w.manual() || {}; }catch(e){}
    try{ dom = w.dom() || {}; }catch(e){}
    try{ st = w.state() || {}; }catch(e){}
    var ce = coverEffective();
    out.ring = { value: (d.ring && d.ring.on) ? (d.ring.value || 'off') : (dom.stage || 'off') };
    out.ringLen = { value: Math.round(clamp((d.ringLen && d.ringLen.on) ? d.ringLen.value : num(dom.ringLen, 36), 12, 90)) };
    out.bgfx = {
      enabled: (d.bgfx && d.bgfx.on) ? (d.bgfx.enabled !== false) : !!dom.bgFxOn,
      style: (d.bgfx && d.bgfx.on) ? (d.bgfx.style || 'wmp_bars_waves') : (dom.bgFxStyle || 'wmp_bars_waves'),
      alpha: Math.round(clamp((d.bgfx && d.bgfx.on) ? d.bgfx.alpha : num(dom.bgFxAlpha, 62), 10, 100)),
      blend: (d.bgfx && d.bgfx.on) ? (d.bgfx.blend || 'screen') : (dom.bgBlend || 'screen')
    };
    out.stageBg = { value: (d.stageBg && d.stageBg.on) ? (d.stageBg.value || 'mvblur') : (dom.stageBg || 'mvblur') };
    out.backdrop = { value: (d.backdrop && d.backdrop.on) ? (d.backdrop.value || 'clear') : (dom.backdrop || 'clear') };
    out.lyricAnim = { value: (d.lyricAnim && d.lyricAnim.on) ? (d.lyricAnim.value || 'fade') : (dom.lyricAnim || 'fade') };
    out.lyric = { hide: (d.lyric && d.lyric.on) ? !!d.lyric.hide : !!(st.lyrics && st.lyrics.any) };
    if (d.coverFrame && d.coverFrame.on) out.coverFrame = { show: d.coverFrame.show !== false, style: d.coverFrame.style || 'plain' };
    else out.coverFrame = { show: dom.coverOn !== false, style: dom.coverStyle || 'plain' };
    if (d.cover && d.cover.on){
      out.cover = { show: !!d.cover.show, x: clamp(d.cover.x, 0, 1), y: clamp(d.cover.y, 0, 1), size: clamp(d.cover.size, 0.08, 0.75) };
    } else {
      var show = !!ce.show;
      if (!show && dom.coverOn !== false) show = true;   // 被自动隐藏 → 关自动后显现封面
      if (dom.coverOn === false || out.coverFrame.show === false) show = false;
      out.cover = { show: show, x: clamp(ce.x, 0, 1), y: clamp(ce.y, 0, 1), size: clamp(ce.size, 0.08, 0.75) };
    }
    return out;
  }

  function setMaster(on, opts){
    on = !!on; opts = opts || {};
    if (W._inMaster) return false;
    /* 按子项 partAuto 托管时：总开关只作「批量设置全部子项自动/手动」的快捷方式，不再给 9 个 PARTS 全打快照锁 */
    var sa = window.__bmStageAuto;
    if (sa && typeof sa.setAllPartAuto === 'function'){
      W._inMaster = true;
      try{
        sa.setAllPartAuto(on);
        W.auto = on; saveLS();
        writeW15ePref(on);
        writeW4(on);
      }finally{ W._inMaster = false; }
      emitChange();
      scheduleSyncUI();
      return true;
    }
    if (W.auto === on && !opts.force){ scheduleSyncUI(); return true; }
    W._inMaster = true;
    try{
      var w = W15E();
      if (!on){
        if (w){
          var snap = snapshotForOff();
          PARTS.forEach(function(p){
            var src = snap[p] || {}, patch = {};
            Object.keys(src).forEach(function(k){ patch[k] = src[k]; });
            patch.on = true;
            try{ w.setManual(p, patch); }catch(e){ logErr(e); }
          });
        }
        W.auto = false; saveLS();
        writeW15ePref(false);
        writeW4(false);
        if (w){
          PARTS.forEach(function(p){ try{ w.applyManualPart(p); }catch(e){} });
          try{ w._forgetCurrent(); }catch(e){}
        }
      } else {
        var saved = {};
        try{ saved = w ? (w.manual() || {}) : {}; }catch(e){ saved = {}; }
        var ul = {}; PARTS.forEach(function(p){ if (W.ul[p]) ul[p] = 1; });
        if (w){ try{ w.resetManual('all'); }catch(e){} }
        W.auto = true; saveLS();
        writeW15ePref(true);
        writeW4(true);
        if (w){
          try{ w._forgetCurrent(); w._tick(); }catch(e){ logErr(e); }
          PARTS.forEach(function(p){
            if (!ul[p]) return;
            var sp = saved[p] || {}, patch = {};
            Object.keys(sp).forEach(function(k){ if (k !== 'on') patch[k] = sp[k]; });
            patch.on = true;
            try{ w.setManual(p, patch); }catch(e){}
          });
          PARTS.forEach(function(p){ if (ul[p]){ try{ w.applyManualPart(p); }catch(e){} } });
        }
      }
    } finally { W._inMaster = false; }
    emitChange();
    scheduleSyncUI();
    return true;
  }

  function resetAllLocks(){
    var w = W15E();
    if (W._inMaster) return false;
    W._inMaster = true;
    try{
      W.ul = {};
      if (!W.auto){ W.auto = true; saveLS(); writeW15ePref(true); writeW4(true); }
      if (w){ try{ w.resetAllManual(); }catch(e){ logErr(e); } }
      // 没有任何自动方案可套用时，清掉之前手动留下的隐藏类，保证封面可见
      try{
        var hasP = false; try{ hasP = !!(w && w.state && w.state().lastPreset && w.state().lastPreset.valid); }catch(e){}
        if (!hasP){
          document.body.classList.remove('bm-w15e-cover-hide', 'bm-w15e-cover-force');
          var cov = document.querySelector('#fxStage .fxs-cover');
          if (cov){
            cov.classList.remove('bm-w15e-cv-manual', 'bm-w15e-cv-auto');
            var wr = cov.querySelector('.cover-wrap');
            if (wr){ wr.style.removeProperty('--w15-cv-tx'); wr.style.removeProperty('--w15-cv-ty'); wr.style.removeProperty('--w15-cv-sc'); }
          }
        }
      }catch(e){}
    } finally { W._inMaster = false; }
    saveLS();
    toast('已清除手动锁定，恢复自动');
    emitChange();
    scheduleSyncUI();
    return true;
  }

  function syncUlFromD(){
    var w = W15E(); if (!w || W._inMaster) return;
    var d; try{ d = w.manual(); }catch(e){ return; }
    if (!d) return;
    var ch = false;
    PARTS.forEach(function(p){
      var on = !!(d[p] && d[p].on);
      if (on && !W.ul[p]){ W.ul[p] = 1; ch = true; }
      else if (!on && W.ul[p]){ delete W.ul[p]; ch = true; }
    });
    if (ch) saveLS();
  }

  function reconcileAuto(){
    if (W._inMaster) return;
    var w = W15E(); if (!w) return;
    /* 按子项托管开启后：450ms 周期对账绝不因 prefs.enabled 不同而调用 setMaster(false) 把全部子项打成手动快照锁 */
    if (window.__bmStageAuto && typeof window.__bmStageAuto.setPartAuto === 'function'){
      try{
        var pNow = !!w.prefs().enabled;
        if (pNow !== !!W.auto){ W.auto = pNow; saveLS(); }
      }catch(e){}
      return;
    }
    var pref;
    try{ pref = !!w.prefs().enabled; }catch(e){ return; }
    if (pref !== !!W.auto){
      if (pref) setMaster(true); else setMaster(false);
    }
    try{
      var w4 = window.__bmW4CoverHide;
      if (w4 && typeof w4.setEnabled === 'function' && typeof w4.state === 'function'){
        if (!!w4.state().enabled !== !!W.auto) w4.setEnabled(!!W.auto);
      }
    }catch(e){}
  }

  /* ============================ 手动操作（都走 __bmW15E 的持久化手动锁 + 原生控件） ============================ */
  function ensureCoverManual(){
    var w = W15E(); if (!w) return null;
    var d; try{ d = w.manual(); }catch(e){ return null; }
    if (d && d.cover && d.cover.on) return d.cover;
    var ce = coverEffective();
    try{ w.setManual('cover', { on: true, show: ce.show, x: ce.x, y: ce.y, size: ce.size }); }catch(e){}
    try{ d = w.manual(); }catch(e2){ return null; }
    return d.cover;
  }
  function setCoverShow(show){
    show = !!show;
    var w = W15E(); if (!w) return;
    markUl('cover');
    var cur = ensureCoverManual(); if (!cur) return;
    try{
      w.setManual('cover', { on: true, show: show, x: cur.x, y: cur.y, size: cur.size });
      if (show){
        var d = w.manual();
        if (!d.coverFrame || !d.coverFrame.on || d.coverFrame.show === false){
          var style = (d.coverFrame && ['plain', 'vinyl', 'cd'].indexOf(d.coverFrame.style) >= 0) ? d.coverFrame.style : 'plain';
          w.setManual('coverFrame', { on: true, show: true, style: style });
          w.applyManualPart('coverFrame');
          markUl('coverFrame');
        }
      }
      w.applyManualPart('cover');
    }catch(e){ logErr(e); }
    toast(show ? '封面：手动显示' : '封面：手动隐藏');
    emitChange(); scheduleSyncUI();
  }
  function setCoverStyle(style){
    if (['plain', 'vinyl', 'cd'].indexOf(style) < 0) return;
    var w = W15E(); if (!w) return;
    /* 切换封面样式只锁 coverFrame，绝不把当前自动方案的封面位置/尺寸（可能是小角标 size）顺手锁成手动 */
    markUl('coverFrame');
    try{
      w.setManual('coverFrame', { on: true, show: true, style: style });
      w.applyManualPart('coverFrame');
    }catch(e){ logErr(e); }
    toast('封面样式：手动切换（' + (style === 'plain' ? '方形' : (style === 'vinyl' ? '黑胶唱片' : 'CD 镜面')) + '）');
    emitChange(); scheduleSyncUI();
  }
  function setCoverField(key, val){
    var w = W15E(); if (!w) return;
    markUl('cover');
    var cur = ensureCoverManual(); if (!cur) return;
    var patch = { on: true, show: cur.show, x: cur.x, y: cur.y, size: cur.size };
    if (key === 'size'){
      /* 中心锚点反算：改大小保持封面视觉中心不动，再换算回 D.cover 的左上角归一化 x/y */
      patch.size = clamp(val, 0.08, 0.75);
      var r = stageRect(), W = Math.max(1, r.width), H = Math.max(1, r.height);
      var cxN = null, cyN = null;
      try{
        var st = $('fxStage'), cov = st && st.querySelector('.fxs-cover');
        if (st && cov){
          var sr = st.getBoundingClientRect(), cr = cov.getBoundingClientRect();
          if (sr.width > 10 && cr.width > 4){
            cxN = (cr.left + cr.width / 2 - sr.left) / sr.width;
            cyN = (cr.top + cr.height / 2 - sr.top) / sr.height;
          }
        }
      }catch(e){}
      if (cxN == null || cyN == null){
        var sideOld = Math.max(36, Math.min(Math.min(W, H) * 0.92, num(cur.size, 0.24) * W));
        cxN = num(cur.x, 0.03) + sideOld / (2 * W);
        cyN = num(cur.y, 0.72) + sideOld / (2 * H);
      }
      var sideNew = Math.max(36, Math.min(Math.min(W, H) * 0.92, patch.size * W));
      var wN = sideNew / W, hN = sideNew / H;
      patch.x = clamp(cxN - wN / 2, 0, Math.max(0, 1 - wN));
      patch.y = clamp(cyN - hN / 2, 0, Math.max(0, 1 - hN));
    }
    else if (key === 'x') patch.x = clamp(val, 0, 1);
    else if (key === 'y') patch.y = clamp(val, 0, 1);
    else if (key === 'show') patch.show = !!val;
    try{ w.setManual('cover', patch); w.applyManualPart('cover'); }catch(e){ logErr(e); }
    try{
      var sa = window.__bmStageAuto;
      if (sa){ if (typeof sa.syncCoverNow === 'function') sa.syncCoverNow(); if (typeof sa.avoidManualCover === 'function') sa.avoidManualCover(); }
    }catch(e){}
    emitChange(); scheduleSyncUI();
  }
  function setCoverPos(name){
    var w = W15E(); if (!w) return;
    markUl('cover');
    var cur = ensureCoverManual(); if (!cur) return;
    var r = stageRect();
    var size = clamp(num(cur.size, 0.24), 0.08, 0.6);
    var hN = size * r.width / Math.max(1, r.height);
    var g = 0.032, mTop = 0.12;
    var left = g, top = mTop;
    if (name === 'tl'){ left = g; top = mTop; }
    else if (name === 'tr'){ left = 1 - size - g; top = mTop; }
    else if (name === 'bl'){ left = g; top = Math.max(0.05, 1 - hN - 0.08); }
    else if (name === 'br'){ left = 1 - size - g; top = Math.max(0.05, 1 - hN - 0.08); }
    else if (name === 'center'){ left = Math.max(0.01, (1 - size) / 2); top = Math.max(0.08, Math.min(0.45, 0.5 - hN / 2)); }
    left = clamp(left, 0.008, Math.max(0.008, 1 - size - 0.008));
    top = clamp(top, 0.02, Math.max(0.02, 1 - hN - 0.02));
    try{
      w.setManual('cover', { on: true, show: true, x: left, y: top, size: size });
      w.applyManualPart('cover');
    }catch(e){ logErr(e); }
    try{
      var sa = window.__bmStageAuto;
      if (sa){ if (typeof sa.syncCoverNow === 'function') sa.syncCoverNow(); if (typeof sa.avoidManualCover === 'function') sa.avoidManualCover(); }
    }catch(e){}
    toast('封面位置：手动定位（自动避让可见歌词）');
    emitChange(); scheduleSyncUI();
  }
  function setStage(v){
    var w = W15E(); if (!w) return;
    markUl('ring');
    try{ w.setManual('ring', { on: true, value: String(v || 'off') }); w.applyManualPart('ring'); }catch(e){ logErr(e); }
    emitChange(); scheduleSyncUI();
  }
  function setRingLen(n){
    var w = W15E(); if (!w) return;
    markUl('ringLen');
    try{ w.setManual('ringLen', { on: true, value: Math.round(clamp(n, 12, 90)) }); w.applyManualPart('ringLen'); }catch(e){ logErr(e); }
    emitChange(); scheduleSyncUI();
  }
  function ensureBgfxManual(){
    var w = W15E(); if (!w) return null;
    var d; try{ d = w.manual(); }catch(e){ return null; }
    if (d && d.bgfx && d.bgfx.on) return d.bgfx;
    var dom = {}; try{ dom = w.dom() || {}; }catch(e){}
    try{ w.setManual('bgfx', { on: true, enabled: !!dom.bgFxOn, style: dom.bgFxStyle || 'wmp_bars_waves', alpha: Math.round(clamp(num(dom.bgFxAlpha, 62), 10, 100)), blend: dom.bgBlend || 'screen' }); }catch(e){}
    try{ d = w.manual(); }catch(e2){ return null; }
    return d.bgfx;
  }
  function setBgFxPatch(patch){
    var w = W15E(); if (!w) return;
    markUl('bgfx');
    var cur = ensureBgfxManual(); if (!cur) return;
    var p = { on: true, enabled: cur.enabled !== false, style: cur.style || 'wmp_bars_waves', alpha: Math.round(clamp(num(cur.alpha, 62), 10, 100)), blend: cur.blend || 'screen' };
    Object.keys(patch).forEach(function(k){ p[k] = patch[k]; });
    try{ w.setManual('bgfx', p); w.applyManualPart('bgfx'); }catch(e){ logErr(e); }
    emitChange(); scheduleSyncUI();
  }
  function setStageBg(v){
    var w = W15E(); if (!w) return;
    markUl('stageBg');
    try{ w.setManual('stageBg', { on: true, value: v }); w.applyManualPart('stageBg'); }catch(e){ logErr(e); }
    emitChange(); scheduleSyncUI();
  }
  function setBackdrop(v){
    var w = W15E(); if (!w) return;
    markUl('backdrop');
    try{ w.setManual('backdrop', { on: true, value: v }); w.applyManualPart('backdrop'); }catch(e){ logErr(e); }
    emitChange(); scheduleSyncUI();
  }
  function setLyricMode(mode){
    var w = W15E(); if (!w) return;
    if (mode === 'auto'){
      delete W.ul.lyric; saveLS();
      try{ w.resetManual('lyric'); }catch(e){ logErr(e); }
      toast('程序歌词：跟随自动方案');
    } else {
      markUl('lyric');
      var hide = (mode === 'hide');
      try{ w.setManual('lyric', { on: true, hide: hide }); w.applyManualPart('lyric'); }catch(e){ logErr(e); }
      toast(hide ? '程序歌词：手动隐藏' : '程序歌词：手动显示');
    }
    emitChange(); scheduleSyncUI();
  }
  function setLyricAnim(v){
    var w = W15E(); if (!w) return;
    markUl('lyricAnim');
    try{ w.setManual('lyricAnim', { on: true, value: v }); w.applyManualPart('lyricAnim'); }catch(e){ logErr(e); }
    emitChange(); scheduleSyncUI();
  }
  function setBlur(which, val){
    var el = (which === 'bd') ? $('rngFxBdBlur') : $('rngFxBgBlur');
    if (!el) return;
    var v = Math.round(clamp(val, 0, which === 'bd' ? 48 : 60));
    el.value = String(v);
    try{ el.dispatchEvent(new Event('input', { bubbles: true })); }catch(e){}
    try{ el.dispatchEvent(new Event('change', { bubbles: true })); }catch(e2){}
    scheduleSyncUI();
  }

  /* ============================ 旧控件 / 旧面板的手动改动 → 写入持久化手动锁 ============================ */
  function legacyPart(el){
    if (!el || !el.matches) return '';
    try{ if (el.getAttribute('data-lscope') === 'main') return ''; }catch(e0){}
    try{
      if (el.matches('#fxStageArtSel, #glVizSel')) return 'ring';
      if (el.matches('#fxBgArtSel, [data-lsel="bgFxStyle"], [data-lsel="bgBlend"], [data-lrng="bgFxAlpha"]')) return 'bgfx';
      if (el.matches('#fxBgModeSel, #selBgMode')) return 'stageBg';
      if (el.matches('#fxFxBackdropSel')) return 'backdrop';
      if (el.matches('#fxStageCoverSel, #selFxCoverMode')) return 'coverFrame';
      if (el.matches('#selFxLyricAnim, #fltAnim')) return 'lyricAnim';
      if (el.matches('[data-lrng="ringLen"]')) return 'ringLen';
    }catch(e){}
    return '';
  }
  function applyCoverOnly(w){ try{ if (w && w.applyManualPart) w.applyManualPart('cover'); }catch(e){} }

  function lockLegacyPart(part, el){
    markUl(part);
    clearTimeout(W._lockT[part]);
    W._lockT[part] = setTimeout(function(){
      var w = W15E(); if (!w) return;
      try{
        var dom = w.dom() || {};
        if (part === 'ring'){
          w.setManual('ring', { on: true, value: dom.stage || 'off' });
        } else if (part === 'ringLen'){
          w.setManual('ringLen', { on: true, value: Math.round(clamp(num(dom.ringLen, 36), 12, 90)) });
        } else if (part === 'bgfx'){
          w.setManual('bgfx', { on: true, enabled: !!dom.bgFxOn, style: dom.bgFxStyle || 'wmp_bars_waves', alpha: Math.round(clamp(num(dom.bgFxAlpha, 62), 10, 100)), blend: dom.bgBlend || 'screen' });
        } else if (part === 'stageBg'){
          w.setManual('stageBg', { on: true, value: dom.stageBg || 'mvblur' });
        } else if (part === 'backdrop'){
          w.setManual('backdrop', { on: true, value: dom.backdrop || 'clear' });
        } else if (part === 'lyricAnim'){
          w.setManual('lyricAnim', { on: true, value: dom.lyricAnim || 'fade' });
        } else if (part === 'coverFrame'){
          var v = el && el.value ? String(el.value) : '';
          if (!v) v = (dom.coverOn !== false) ? (dom.coverStyle || 'plain') : 'mv';
          var show = (v === 'plain' || v === 'vinyl' || v === 'cd');
          var style = (v === 'vinyl' || v === 'cd') ? v : 'plain';
          /* 旧下拉切封面样式仅锁 coverFrame，保留封面自动位置/尺寸不被误锁 */
          w.setManual('coverFrame', { on: true, show: show, style: style });
        }
      }catch(e){ logErr(e); }
      emitChange(); scheduleSyncUI();
    }, 0);
  }

  function w15Part(t){
    if (t.closest('#bmW15eStageSel')) return 'ring';
    if (t.closest('#bmW15eRingLen')) return 'ringLen';
    if (t.closest('#bmW15eStageBgSel')) return 'stageBg';
    if (t.closest('#bmW15eBackdropSel')) return 'backdrop';
    if (t.closest('#bmW15eBgOn, #bmW15eBgSel, #bmW15eBgBlend, #bmW15eBgAlpha')) return 'bgfx';
    if (t.closest('#bmW15eKeepLyric')) return 'lyric';
    if (t.closest('#bmW15eLyricAnimSel')) return 'lyricAnim';
    if (t.closest('#bmW15eCoverFrameSel')) return 'coverFrame';
    if (t.closest('#bmW15eCoverShow, #bmW15eCoverSize, #bmW15eCoverX, #bmW15eCoverY, [data-w15-cvpreset]')) return 'cover';
    return '';
  }
  function onW15eInteract(t){
    if (!t || !t.closest) return;
    if (t.closest('#bmW15eAutoOn')) return;
    if (t.closest('#bmW15eFootReset, #bmW15eResetAll')){ W.ul = {}; saveLS(); emitChange(); scheduleSyncUI(); return; }
    var rst = t.closest('[data-w15-reset]');
    if (rst){
      var rp = rst.getAttribute('data-w15-reset');
      if (rp === 'all') W.ul = {}; else if (rp) delete W.ul[rp];
      saveLS(); emitChange(); scheduleSyncUI(); return;
    }
    var lseg = t.closest('[data-w15-lyric]');
    if (lseg){
      if (lseg.getAttribute('data-w15-lyric') === 'auto') delete W.ul.lyric; else W.ul.lyric = 1;
      saveLS(); emitChange(); scheduleSyncUI(); return;
    }
    var part = w15Part(t);
    if (part){ W.ul[part] = 1; saveLS(); emitChange(); }
    scheduleSyncUI();
  }

  function onTrustedClick(t){
    if (t.closest('#bmW15ePanel')){ onW15eInteract(t); return; }
    if (t.closest('#fxsLyrBtn, #fltToggleOn')){ markUl('lyric'); emitChange(); scheduleSyncUI(); return; }
    if (t.closest('#fxsArtBar [data-fxtg="bgFxOn"]')){ markUl('bgfx'); setTimeout(function(){ lockLegacyPart('bgfx', null); }, 30); return; }
    if (t.closest('#fxsArtBar [data-fxtg="ringOn"], #fxsArtBar #btnFxArtNext')){ markUl('ring'); setTimeout(function(){ lockLegacyPart('ring', null); }, 30); return; }
    if (t.closest('#fxBlurPop [data-bgblur], #fxBlurPop [data-bdblur]')){ scheduleSyncUI(); return; }
  }
  function onTrustedEdit(t){
    if (!t || !t.closest) return;
    if (t.closest('#bmW18FxPanel, #bmW18SetFx')) return;
    if (t.closest('#bmW15ePanel')){ onW15eInteract(t); return; }
    var tag = t.tagName;
    if (tag === 'SELECT' || tag === 'INPUT'){
      var part = legacyPart(t);
      if (part) lockLegacyPart(part, t);
      else if (t.id === 'rngFxBgBlur' || t.id === 'rngFxBdBlur') scheduleSyncUI();
    }
  }

  /* ============================ 面板点击 / 编辑处理 ============================ */
  function handleFxClick(el){
    var f = el.getAttribute('data-w18-f'), v = el.getAttribute('data-v');
    if (f === 'auto'){ setMaster(!W.auto); return; }
    if (f === 'resetAll'){ resetAllLocks(); return; }
    if (f === 'coverShow'){ setCoverShow(v === '1'); return; }
    if (f === 'coverStyle'){ setCoverStyle(v); return; }
    if (f === 'coverPos'){ setCoverPos(v); return; }
    if (f === 'bgOn'){ setBgFxPatch({ enabled: v === '1' }); return; }
    if (f === 'lyricMode'){ setLyricMode(v); return; }
    if (f === 'partAutoRing' || f === 'partAutoBg'){
      var pk = (f === 'partAutoRing') ? 'ring' : 'bgfx';
      try{ if (window.__bmStageAuto && window.__bmStageAuto.setPartAuto) window.__bmStageAuto.setPartAuto(pk, v === '1'); }catch(e){ logErr(e); }
      scheduleSyncUI(); refreshFxUI();
      return;
    }
    if (f === 'beatOn' || f === 'beatSync'){
      try{
        if (window.__bmCoverFxW21 && window.__bmCoverFxW21.set){
          if (f === 'beatOn') window.__bmCoverFxW21.set({ scene: 'fs', enabled: v === '1' });
          else window.__bmCoverFxW21.set({ syncScenes: v === '1' });
        }
      }catch(e){ logErr(e); }
      refreshFxUI();
      return;
    }
    if (f === 'intensity'){
      try{ if (window.__bmStageAuto && window.__bmStageAuto.setIntensity) window.__bmStageAuto.setIntensity(Number(v)); }catch(e){ logErr(e); }
      refreshFxUI();
      return;
    }
  }
  function handleFxEdit(el, e){
    var f = el.getAttribute('data-w18-f');
    var tag = el.tagName;
    if (tag === 'INPUT'){
      if (e.type !== 'input' && e.type !== 'change') return;
      if (f === 'coverSize') setCoverField('size', num(el.value, 24) / 100);
      else if (f === 'coverX') setCoverField('x', num(el.value, 3) / 100);
      else if (f === 'coverY') setCoverField('y', num(el.value, 72) / 100);
      else if (f === 'ringLen') setRingLen(num(el.value, 36));
      else if (f === 'bgAlpha'){ setBgFxPatch({ enabled: true, alpha: Math.round(clamp(num(el.value, 62), 10, 100)) }); }
      else if (f === 'blurBg') setBlur('bg', num(el.value, 16));
      else if (f === 'blurBd') setBlur('bd', num(el.value, 16));
      else if (f === 'beatStrength'){
        try{ if (window.__bmCoverFxW21 && window.__bmCoverFxW21.set) window.__bmCoverFxW21.set({ scene: 'fs', strength: clamp(num(el.value, 40), 0, 100) / 100 }); }catch(e){ logErr(e); }
        scheduleSyncUI();
      }
      return;
    }
    if (tag === 'SELECT'){
      if (e.type !== 'change') return;
      if (f === 'stage') setStage(el.value);
      else if (f === 'bgStyle') setBgFxPatch({ enabled: true, style: el.value });
      else if (f === 'stageBg') setStageBg(el.value);
      else if (f === 'backdrop') setBackdrop(el.value);
      else if (f === 'lyricAnim') setLyricAnim(el.value);
    }
  }

  /* ============================ 全局事件 ============================ */
  function onWinClick(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      // 旧设置入口：放行给 W14s 打开，但打开前先收起其它面板（单实例）
      if (t.closest('#bmW10SetBtn')){
        var sp = $('bmW10SetPanel');
        if (sp && sp.hidden) closeOthersForSet();
        return;
      }
      // 手动特效面板入口（桌面顶栏 / 全屏工具条 / 任意 [data-w18-open-fx]）
      if (t.closest('#bmW18FxTopBtn, #bmW18FxBarBtn, [data-w18-open-fx]')){
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
        if (W.open){ closeFx(); return; }
        /* W41-FXCLEAN：来源判定 —— 全屏工具条按钮 / W22 全屏紧凑条 / 任何位于 #fxStage 内的入口（含 W19 重定向成 data-w18-open-fx 的旧全屏按钮）
           或原生全屏正托管 #fxStage 时，按「全屏精简版」打开；桌面顶栏 #bmW18FxTopBtn 等其余入口仍为桌面完整版。 */
        var _fxFsSrc = false;
        try{
          var _fxStageEl = $('fxStage');
          _fxFsSrc = !!(t.closest('#bmW18FxBarBtn, #bmW22FsBtn, #bmW22Quick') || (_fxStageEl && _fxStageEl.contains(t)));
          if (!_fxFsSrc){ var _fsNow = fsEl(); _fxFsSrc = !!(_fsNow && _fsNow === _fxStageEl); }
        }catch(_fxSrcErr){}
        openFx({ fromFs: _fxFsSrc });
        return;
      }
      if (t.closest('#bmW18FxPanel [data-w18-close="fx"]')){
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
        closeFx(); return;
      }
      // 设置面板：关闭按钮 / 页签 / 内置手动特效控件
      if (t.closest('#bmW10SetPanel.w18-set #bmW18SetClose')){
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
        closeSettingsPanel(); return;
      }
      var tab = t.closest('#bmW10SetPanel.w18-set [data-w18-tab]');
      if (tab){
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
        setSetTab(tab.getAttribute('data-w18-tab')); return;
      }
      var vbtn = t.closest('#bmW18FxBody [data-w18-view], #bmW18SetFx [data-w18-view]');
      if (vbtn){
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
        setFxView(vbtn.getAttribute('data-w18-view'));
        return;
      }
      var hbtn = t.closest('#bmW18FxBody [data-w18-hf], #bmW18SetFx [data-w18-hf]');
      if (hbtn){
        if (hbtn.tagName !== 'INPUT' && hbtn.tagName !== 'SELECT'){
          e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
          handleHomeField(hbtn);
        }
        return;
      }
      var fxel = t.closest('#bmW18FxBody [data-w18-f], #bmW18SetFx [data-w18-f]');
      if (fxel){
        /* 下拉 / 滑条保留原生交互（点击打开下拉、拖动），不能用点击拦截 */
        var xtag = fxel.tagName;
        if (xtag === 'INPUT' || xtag === 'SELECT' || xtag === 'OPTION') return;
        e.preventDefault(); e.stopPropagation(); try{ e.stopImmediatePropagation(); }catch(_e){}
        handleFxClick(fxel); return;
      }
      if (e.isTrusted) onTrustedClick(t);
    }catch(err){ logErr(err); }
  }
  function onWinChange(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      var he1 = t.closest('#bmW18FxBody [data-w18-hf], #bmW18SetFx [data-w18-hf]');
      if (he1){ handleHomeField(he1); return; }
      var fxel = t.closest('#bmW18FxBody [data-w18-f], #bmW18SetFx [data-w18-f]');
      if (fxel){ handleFxEdit(fxel, e); return; }
      if (e.isTrusted) onTrustedEdit(t);
    }catch(err){ logErr(err); }
  }
  function onWinInput(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      var he2 = t.closest('#bmW18FxBody [data-w18-hf], #bmW18SetFx [data-w18-hf]');
      if (he2){ handleHomeField(he2); return; }
      var fxel = t.closest('#bmW18FxBody [data-w18-f], #bmW18SetFx [data-w18-f]');
      if (fxel){ handleFxEdit(fxel, e); return; }
      if (e.isTrusted) onTrustedEdit(t);
    }catch(err){ logErr(err); }
  }
  function onWinKeydown(e){
    try{
      if (!W.open) return;
      if (e.key !== 'Escape' && e.key !== 'Esc') return;
      e.preventDefault(); try{ e.stopPropagation(); e.stopImmediatePropagation(); }catch(_e){}
      closeFx();
    }catch(err){ logErr(err); }
  }
  function onDocPointerDown(e){
    try{
      if (!W.open) return;
      var t = e.target; if (!t || !t.closest) return;
      var p = $('bmW18FxPanel'); if (!p) return;
      if (p.contains(t)) return;
      if (t.closest('#bmW18FxTopBtn, #bmW18FxBarBtn, [data-w18-open-fx]')) return;
      closeFx();
    }catch(err){ logErr(err); }
  }
  function onFsChange(){
    setTimeout(hostSync, 0);
    setTimeout(hostSync, 100);
  }

  function bindGlobal(){
    window.addEventListener('click', onWinClick, true);
    window.addEventListener('change', onWinChange, true);
    window.addEventListener('input', onWinInput, true);
    window.addEventListener('keydown', onWinKeydown, true);
    document.addEventListener('pointerdown', onDocPointerDown, true);
    document.addEventListener('fullscreenchange', onFsChange);
    document.addEventListener('webkitfullscreenchange', onFsChange);
    try{
      window.addEventListener('bm25-partauto-change', function(){ scheduleSyncUI(); });
      window.addEventListener('bm25-intensity-change', function(){ scheduleSyncUI(); });
      window.addEventListener('bm25-beatfx-change', function(){ scheduleSyncUI(); });
    }catch(e){}
  }

  function hookWrappers(){
    try{
      var w14 = window.__bmW14S;
      if (w14 && typeof w14.open === 'function' && !w14.__bmW18Hooked){
        w14.__bmW18Hooked = true;
        var o14 = w14.open;
        w14.open = function(){
          try{ closeOthersForSet(); }catch(e){}
          var r = o14.apply(this, arguments);
          try{ onSettingsOpened(); }catch(e){}
          return r;
        };
      }
      var w10 = window.__bmW10;
      if (w10 && typeof w10.openSettings === 'function' && !w10.__bmW18Hooked){
        w10.__bmW18Hooked = true;
        var o10 = w10.openSettings;
        w10.openSettings = function(){
          try{ closeOthersForSet(); }catch(e){}
          var r = o10.apply(this, arguments);
          try{ onSettingsOpened(); }catch(e){}
          return r;
        };
      }
    }catch(e){ logErr(e); }
  }

  /* ============================ 周期同步（轻量，无 rAF） ============================ */
  function scheduleSyncUI(){
    if (W._syncT) return;
    W._syncT = setTimeout(function(){ W._syncT = 0; try{ syncAllUI(); }catch(e){ logErr(e); } }, 30);
  }
  function syncAllUI(){
    if (W._syncing) return;
    W._syncing = true;
    try{
      var setPanel = $('bmW10SetPanel');
      var setOpen = !!(setPanel && !setPanel.hidden);
      if (setOpen && !W._setOpen){ W._setOpen = true; onSettingsOpened(); }
      else if (!setOpen && W._setOpen){ W._setOpen = false; }

      var w15p = $('bmW15ePanel');
      if (w15p && w15p.classList.contains('open') && W.open) closeFx();

      var l2 = $('bmW14L2');
      if (l2 && !l2.hidden && W.open) closeFx();

      ensureEntries();
      hostSync();
      reconcileAuto();
      if (W.auto) syncUlFromD();

      if (W.open || setOpen) refreshFxUI();
    }catch(e){ logErr(e); }
    W._syncing = false;
  }

  function emitChange(){
    try{
      if (typeof window.CustomEvent === 'function'){
        window.dispatchEvent(new CustomEvent('bm-fxctl-change', { detail: apiState() }));
      }
    }catch(e){}
  }

  function apiState(){
    var eff = {}, d = {}, locks = {};
    try{ eff = effectiveAll(); }catch(e){}
    try{ var w = W15E(); if (w) d = w.manual() || {}; }catch(e){}
    PARTS.forEach(function(p){ locks[p] = !!(d[p] && d[p].on); });
    var ul = {}; PARTS.forEach(function(p){ if (W.ul && W.ul[p]) ul[p] = 1; });
    return {
      version: VERSION,
      auto: !!W.auto,
      view: W.fxView || 'stage',
      partAuto: partAutoState(),
      userLocks: ul,
      locks: locks,
      fxOpen: !!W.open,
      settingsOpen: !!(function(){ var p = $('bmW10SetPanel'); return p && !p.hidden; })(),
      w15eOpen: !!(function(){ var p = $('bmW15ePanel'); return p && p.classList.contains('open'); })(),
      effective: eff,
      w4: (function(){ try{ return !!window.__bmW4CoverHide.state().enabled; }catch(e){ return null; } })(),
      w15ePref: (function(){ try{ return !!window.__bmW15E.prefs().enabled; }catch(e){ return null; } })(),
      panelCount: {
        fx: document.querySelectorAll('#bmW18FxPanel').length,
        w15e: document.querySelectorAll('#bmW15ePanel').length,
        settings: document.querySelectorAll('#bmW10SetPanel').length,
        l2: document.querySelectorAll('#bmW14L2').length
      },
      errors: ERRORS.slice()
    };
  }

  function boxOf(el){
    if (!el) return null;
    var r = el.getBoundingClientRect(), cs = getComputedStyle(el);
    return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height),
      disp: cs.display, vis: cs.visibility, op: cs.opacity, pe: cs.pointerEvents,
      cls: String(el.className || '').slice(0, 140), parent: (el.parentNode && el.parentNode.id) || (el.parentNode && el.parentNode.tagName) || '' };
  }
  function panelState(){
    var fx = $('bmW18FxPanel'), sp = $('bmW10SetPanel');
    var panes = sp ? sp.querySelector('.w18-panes') : null;
    var fxBody = fx ? fx.querySelector('.w18-body') : null;
    var w15 = $('bmW15ePanel'), l2 = $('bmW14L2');
    return {
      fx: boxOf(fx),
      fxOpen: !!(fx && fx.classList.contains('open')),
      fxParent: fx && fx.parentNode ? ((fx.parentNode === document.body) ? 'body' : (fx.parentNode.id || fx.parentNode.tagName)) : '',
      fxScroll: fxBody ? { sh: fxBody.scrollHeight, ch: fxBody.clientHeight } : null,
      set: boxOf(sp),
      setOpen: !!(sp && !sp.hidden),
      setBuilt: !!(sp && sp.getAttribute('data-w18-set') === '1'),
      setPanesScroll: panes ? { sh: panes.scrollHeight, ch: panes.clientHeight } : null,
      setTab: W.setTab,
      fxCount: document.querySelectorAll('#bmW18FxPanel').length,
      w15eOpen: !!(w15 && w15.classList.contains('open')),
      l2Open: !!(l2 && !l2.hidden),
      masterButtons: qsa('#bmW18FxBody [data-w18-f="auto"], #bmW18SetFx [data-w18-f="auto"]').map(function(b){
        return { on: b.classList.contains('on'), text: String(b.textContent || '').trim(), pressed: b.getAttribute('aria-pressed') };
      })
    };
  }

  /* ============================ 启动 ============================ */
  function init(){
    if (W._booted) return;
    W._booted = true;
    W.ul = {}; W.auto = true;
    loadLS();
    buildFxPanel();
    buildSettingsUI();
    ensureEntries();
    if (W.auto){
      writeW15ePref(true);
      writeW4(true);
      syncUlFromD();
    } else {
      setMaster(false, { force: true });
    }
    hookWrappers();
    bindGlobal();
    refreshFxUI();
    syncAllUI();
    setInterval(function(){ try{ syncAllUI(); }catch(e){ logErr(e); } }, 450);
    window.__bmFxCtlW18 = {
      version: VERSION,
      isAuto: function(){ return !!W.auto; },
      setAuto: function(on){ return setMaster(!!on, { force: true }); },
      state: apiState,
      openFx: openFx,
      closeFx: function(){ return closeFx(); },
      toggleFx: toggleFx,
      openSettings: function(){ try{ if (window.__bmW14S && window.__bmW14S.open) return window.__bmW14S.open(); }catch(e){} return false; },
      closeSettings: function(){ closeSettingsPanel(); return true; },
      setSetTab: setSetTab,
      panelState: panelState,
      resetAllLocks: resetAllLocks,
      markUserLock: markUl,
      setUserLock: function(part, on){ if (!part) return false; if (on) W.ul[part] = 1; else delete W.ul[part]; saveLS(); scheduleSyncUI(); return true; },
      setPartAuto: function(part, on){ try{ return (window.__bmStageAuto && window.__bmStageAuto.setPartAuto) ? window.__bmStageAuto.setPartAuto(part, on) : false; }catch(e){ return false; } },
      setView: function(v){ return setFxView(v); },
      getView: function(){ return W.fxView || 'stage'; },
      stageOptions: function(){ return stageOptions(); },
      _booted: true
    };
    emitChange();
  }

  function boot(){
    if (window.__bmFxCtlW18Init !== true) return;
    var panel = $('bmW10SetPanel');
    if (!window.__bmW15E || !panel || panel.getAttribute('data-w14-built') !== '1'){
      if ((W._bootTries = (W._bootTries || 0) + 1) < 200) setTimeout(boot, 40);
      return;
    }
    try{ init(); }catch(e){ logErr(e); }
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(boot, 0); }, { once: true });
  else setTimeout(boot, 0);
})();
