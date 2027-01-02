
(function(){
  'use strict';
  if (window.__bmKtvW24Init || window.__bmKtvW24PopInit) return;

  var VERSION = 'w24ktv-1';
  var LS_OFF = 'bm_ktv_mobile_off';
  var LS_LYR = 'bm_ktv_stage_lyr_v1';
  var CH_W24 = 'bm_ktv_w24_v1';
  var CH_NATIVE = 'bm_ktv_pop_ch_1';
  var RING_DUP = { mc_ring:1, ncs_neon:1, orbit_burst:1, luma_web:1, ncs_prism:1, spiral_tower:1, v1_ripple_orbs:1, luma_ice:1, luma_cyan:1, luma_violet:1, avee_mirror:1, audio_smooth:1, raiden_storm:1 };

  function isPopContext(){
    try{
      if (document.documentElement && document.documentElement.getAttribute('data-bm24-popdoc') === '1') return true;
      if (document.getElementById('mvWin') && document.getElementById('audio')) return false;
      if (/\/ktv_pop\/?$/.test(String(location.pathname || ''))) return true;
      if (window.name === 'bm_ktv_pop_win') return true;
    }catch(e){}
    return false;
  }

  /* ======================= 共享小工具与共享视图 ======================= */
  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"]/g, function(c){ return ({ '&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;' })[c]; });
  }
  function clamp(v, a, b){ v = Number(v); if (!isFinite(v)) v = a; return Math.max(a, Math.min(b, v)); }
  function fmtT(s){ s = Math.max(0, Math.floor(Number(s) || 0)); return Math.floor(s / 60) + ':' + ('0' + (s % 60)).slice(-2); }
  function lsGetRaw(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function lsSetRaw(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
  function mobileEnabled(){
    return lsGetRaw(LS_OFF) !== '1';
  }
  function readLyricPref(){
    try{
      var api = window.__bmLyricScope;
      if (api && typeof api.get === 'function'){
        var v = api.get('ktv');
        if (typeof v === 'boolean') return v;
      }
    }catch(e){}
    var raw = lsGetRaw(LS_LYR);
    if (raw == null || raw === '') return true;
    try{ var j = JSON.parse(raw); if (typeof j === 'boolean') return j; if (j && typeof j.on === 'boolean') return j.on; }catch(e){}
    return raw !== '0' && raw !== 'false' && raw !== 'off';
  }
  function setTxt(el, s){ if (el && el.textContent !== s) el.textContent = s; }
  function setOn(el, on){ if (el && el.classList.contains('on') !== !!on) el.classList.toggle('on', !!on); }

  /* 组件主体：内嵌与独立窗共用完全相同的结构 / class / data 属性 */
  function componentHtml(mode){
    var isPop = (mode === 'pop');
    var lpats = [
      ['netease', '网易云'], ['kugou', '酷狗'], ['kuwo', '酷我'], ['migu', '咪咕'],
      ['bilibili', 'B站字幕'], ['lrclib', 'LRCLIB'], ['bcut', '云字幕'], ['asr', '本机识别']
    ];
    var platHtml = lpats.map(function(p){
      var on = p[0] !== 'lrclib';
      return '<label class="bm24-plat-lb"><input type="checkbox" data-bm24-lplat="' + p[0] + '"' + (on ? ' checked' : '') + '> ' + p[1] + '</label>';
    }).join('');
    return ''
      + '<div id="bmKtv24Root" class="bm24-root" data-bm24-mode="' + (isPop ? 'pop' : 'embed') + '" data-bm24-lyrmode="stack" data-bm24-lyrfx="fade" style="--bm24-lyr-cy:56%">'
      +   '<div class="bm24-topbar" data-bm24-ui="topbar">'
      +     '<button type="button" class="bm24-iconbtn" data-bm24-act="exitEmbed" title="退出 K 歌，回到首页">‹ 退出</button>'
      +     '<button type="button" class="bm24-iconbtn" data-bm24-act="retract" data-bm24-poponly="1" title="收回主窗口继续唱">↩ 收回</button>'
      +     '<div class="bm24-track-meta"><div class="bm24-track-title" data-bm24-title>未在播放</div><div class="bm24-track-sub" data-bm24-sub>K 歌舞台</div></div>'
      +     '<div class="bm24-top-actions">'
      +       '<button type="button" class="bm24-pill on" id="bm24LyricBtn" data-bm24-act="lyric" aria-pressed="true" title="只开关当前 K 歌舞台歌词，不影响首页或全屏歌词">歌词 开</button>'
      +       '<button type="button" class="bm24-pill" data-bm24-act="lyricSrc" title="歌词源平台与换源（酷我/酷狗/网易云/B站等）">歌词源</button>'
      +       '<button type="button" class="bm24-pill" data-bm24-act="fullscreen" title="浏览器全屏切换">⛶</button>'
      +       '<button type="button" class="bm24-pill" data-bm24-act="popout" data-bm24-poponly-hide="1" title="打开同一组件的独立窗口">独立窗</button>'
      +       '<button type="button" class="bm24-pill" data-bm24-act="fsStage" data-bm24-poponly-hide="1" title="打开全屏舞台（共享同一特效与背景资源）">全屏舞台</button>'
      +       '<button type="button" class="bm24-pill" data-bm24-act="exitPopKtv" data-bm24-poponly="1" title="主窗口退出 K 歌并关闭此窗口">退出 K 歌</button>'
      +     '</div>'
      +   '</div>'
      +   '<!-- W63：旧 K 歌歌词第二套实例 .bm24-lyrics-box（m2/m1/cur/p1/p2）已整体删除；K 歌舞台歌词改由全屏经典标准实例 #fxStageText 接管 -->'
      +   '<div class="bm24-sheet-mask" data-bm24-act="closeSheet"></div>'
      +   '<section class="bm24-sheet" id="bmKtv24Sheet" role="dialog" aria-label="K 歌底部面板" aria-hidden="true">'
      +     '<div class="bm24-sheet-grab"></div>'
      +     '<div class="bm24-sheet-head">'
      +       '<div class="bm24-sheet-tabs" role="tablist">'
      +         '<button type="button" role="tab" data-bm24-tab="order">点歌·已点</button>'
      +         '<button type="button" role="tab" data-bm24-tab="lyric">歌词</button>'
      +         '<button type="button" role="tab" data-bm24-tab="accomp">伴奏</button>'
      +         '<button type="button" role="tab" data-bm24-tab="fx">特效自动</button>'
      +         '<button type="button" role="tab" data-bm24-tab="mix">调音音效</button>'
      +         '<button type="button" role="tab" data-bm24-tab="look">更多外观</button>'
      +       '</div>'
      +       '<button type="button" class="bm24-sheet-x" data-bm24-act="closeSheet" title="收起抽屉">×</button>'
      +     '</div>'
      +     '<div class="bm24-sheet-body">'
      /* ---- 点歌 + 已点合并 + 歌单操控栏 ---- */
      +       '<div class="bm24-pane" data-bm24-pane="order">'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🔍 搜歌点唱（点唱立即播 / +待播 加入队列尾）</span><span>支持本地与 B 站全站</span></div>'
      +           '<div class="bm24-search-bar">'
      +             '<select class="bm24-sel" data-bm24-search-scope title="搜索范围"><option value="local">本地曲库</option><option value="online">B站全站</option></select>'
      +             '<input type="search" data-bm24-search-input placeholder="搜歌名 / UP主 点歌…" autocomplete="off">'
      +             '<button type="button" class="bm24-btn pri" data-bm24-act="search">搜索</button>'
      +           '</div>'
      +           '<div class="bm24-search-status" data-bm24-search-status>输入关键词搜索；「点唱」立即唱，「+待播」排入已点尾部</div>'
      +           '<div class="bm24-list" data-bm24-search-list style="max-height:230px;overflow-y:auto"></div>'
      +         '</div>'
      +         '<div class="bm24-sec" data-bm24-pl-bar>'
      +           '<div class="bm24-sec-t"><span>🎼 歌单操控栏（本地歌单 / 收藏夹 / K歌歌单 / 屏保歌单）</span><span>一键切单或整单待播</span></div>'
      +           '<div class="bm24-row" style="margin:4px 0">'
      +             '<select class="bm24-sel" data-bm24-pl-sel style="flex:1;min-width:160px" title="选择歌单"><option value="">选择歌单…</option></select>'
      +             '<button type="button" class="bm24-btn pri" data-bm24-act="plPlay">播放此歌单</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-act="plAppend">整单加待播</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-act="plRefresh" title="重新拉取歌单内容">刷新</button>'
      +           '</div>'
      +           '<div class="bm24-row" style="margin:4px 0">'
      +             '<button type="button" class="bm24-btn" data-bm24-act="plAddCur">＋ 当前曲加入此单</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-act="plRemoveCur">－ 当前曲移出此单</button>'
      +           '</div>'
      +           '<div class="bm24-search-status" data-bm24-pl-status>选择歌单后点「播放此歌单」立即按单演唱，也可对单内单曲点唱或加待播</div>'
      +           '<div class="bm24-list" data-bm24-pl-list style="max-height:210px;overflow-y:auto"></div>'
      +         '</div>'
      +         '<div class="bm24-sec" id="bmKtv24QueueSec" style="margin-bottom:0">'
      +           '<div class="bm24-sec-t"><span data-bm24-queue-summary>已点队列 0 首</span><span class="bm24-row" style="margin:0"><button type="button" class="bm24-btn" data-bm24-act="restart">重唱</button><button type="button" class="bm24-btn" data-bm24-act="ktvSkip">切歌</button></span></div>'
      +           '<div class="bm24-search-bar" style="margin-top:6px"><input type="search" data-bm24-qfilter placeholder="在已点列表中筛选…" autocomplete="off"></div>'
      +           '<div class="bm24-list" data-bm24-queue-list style="max-height:250px;overflow-y:auto"></div>'
      +         '</div>'
      +       '</div>'
      /* ---- 歌词模式 / 位置 / 特效 / 换源 ---- */
      +       '<div class="bm24-pane" data-bm24-pane="lyric">'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🎤 歌词排布与位置</span><span>底栏也有快捷版式循环钮</span></div>'
      +           '<div class="bm24-row"><span style="width:66px;color:#a9bce0">排布模式</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-lmode="stack">上下滚动（默认）</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lmode="lr">左右错开</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lmode="fill">占满画面</button>'
      +           '</div>'
      +           '<div class="bm24-row"><span style="width:66px;color:#a9bce0">垂直位置</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-lcy="30">靠上</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lcy="52">居中</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lcy="74">靠下</button>'
      +           '</div>'
      +           '<div class="bm24-rng-row"><span>中心高度</span><input type="range" data-bm24-lyr-pos min="16" max="84" step="1" value="56"><b data-bm24-lyr-pos-v>56%</b></div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>✨ 切句变化特效与文字</span><span>注音 / 繁简 / 反色差值</span></div>'
      +           '<div class="bm24-row"><span style="width:66px;color:#a9bce0">切句动效</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-lfx="fade">柔和淡入</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lfx="pop">弹跳动效</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lfx="glow">霓虹辉光</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-lfx="none">无特效</button>'
      +           '</div>'
      +           '<div class="bm24-row">'
      +             '<button type="button" class="bm24-btn" data-bm24-act="phon" data-bm24-phon-btn="1">注音</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-act="trad" data-bm24-trad-btn="1" title="歌词繁简转换">繁 / 简</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-act="contrastToggle" data-bm24-contrast-btn="1" title="切换字幕反色差值 / 主题高对比">反色差值：关</button>'
      +           '</div>'
      +           '<div class="bm24-rng-row"><span>歌词字号</span><input type="range" data-bm24-lyr-scale min="70" max="150" step="5" value="100"><b data-bm24-lyr-scale-v>100%</b></div>'
      +           '<div class="bm24-rng-row"><span>字幕偏移</span><input type="range" data-bm24-offset min="-10" max="10" step="0.05" value="0"><b data-bm24-offset-v>0.00s</b></div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🌐 歌词源平台（换源 / 换版本）</span><span>先勾选平台再探测</span></div>'
      +           '<div class="bm24-row" style="gap:6px">' + platHtml + '</div>'
      +           '<div class="bm24-search-bar" style="margin-top:8px">'
      +             '<input type="search" class="bm24-sel" data-bm24-lsrc-q placeholder="自定义关键词（留空按当前歌名搜索）" style="height:34px;background:rgba(5,9,18,.8)" autocomplete="off">'
      +             '<button type="button" class="bm24-btn pri" data-bm24-act="lyricSrcProbe">探测 / 搜索歌词源</button>'
      +           '</div>'
      +           '<div class="bm24-search-status" data-bm24-lsrc-status>提示：B站伴奏与歌词源平台搜索均需联网；点击右侧「使用」立即切换该源歌词</div>'
      +           '<div class="bm24-list" data-bm24-lsrc-list></div>'
      +           '<div class="bm24-list" data-bm24-lcand-list style="margin-top:6px"></div>'
      +         '</div>'
      +       '</div>'
      /* ---- 伴奏与原唱（B站伴奏列表挑选） ---- */
      +       '<div class="bm24-pane" data-bm24-pane="accomp">'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🎵 原唱 / 消音伴奏</span><span data-bm24-acc-status>当前：原唱</span></div>'
      +           '<div class="bm24-seg" role="group" aria-label="原唱与伴奏切换">'
      +             '<button type="button" class="bm24-segbtn on" data-bm24-accomp="orig">原唱</button>'
      +             '<button type="button" class="bm24-segbtn" data-bm24-accomp="local">消音伴奏</button>'
      +             '<button type="button" class="bm24-segbtn" data-bm24-act="accompAutoBili" title="自动搜索并匹配 B 站原版伴奏">自动匹配B站伴奏</button>'
      +           '</div>'
      +           '<div class="bm24-row" style="flex-wrap:wrap;gap:8px;margin:8px 0;padding:8px 10px;border-radius:8px;background:rgba(255,255,255,.04)">'
      +             '<label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-size:13px;color:#e8eefc"><input type="checkbox" data-ktv-auto-accomp> 进入 K 歌自动换伴奏</label>'
      +             '<label style="display:flex;align-items:center;gap:6px;cursor:pointer;font-size:13px;color:#e8eefc"><input type="checkbox" data-ktv-voice-prompt> 伴奏切换语音提示</label>'
      +             '<div class="bm24-tip" style="width:100%;margin:0">自动换伴奏默认关：进 K 歌保持原唱，伴奏后台备好并预载到隐藏声轨。开启后（或手动点伴奏）按当前进度做 800ms 等功率交叉淡入淡出，不重载 MV 画面、不回退进度。</div>'
      +           '</div>'
      +           '<div class="bm24-tip">下方列表「用作伴奏」会把所选 B 站视频音频设为当前曲伴奏替换 MV 声轨（不动队列、不改歌词）；「新歌播放」则作为一首新曲插播。倒放说明：原生反转音频+画面倒序，跨域音频受限时自动回退正放。</div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🔎 B站伴奏库 · 手动挑伴奏</span><span>逐条试听替换</span></div>'
      +           '<div class="bm24-search-bar">'
      +             '<input type="search" class="bm24-sel" data-bm24-acc-q placeholder="输入伴奏关键词（如：歌名 钢琴伴奏）" style="height:34px;background:rgba(5,9,18,.8)" autocomplete="off">'
      +             '<button type="button" class="bm24-btn pri" data-bm24-act="accompSearch">搜伴奏</button>'
      +           '</div>'
      +           '<div class="bm24-row" style="gap:6px;margin:6px 0">'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-acc-suffix=" 伴奏">歌名+伴奏</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-acc-suffix=" 钢琴伴奏">钢琴伴奏</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-acc-suffix=" 吉他伴奏">吉他伴奏</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-acc-suffix=" 消音伴奏">消音伴奏</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-acc-suffix=" 纯音乐">纯音乐</button>'
      +           '</div>'
      +           '<div class="bm24-search-status" data-bm24-acc-list-status>点「搜伴奏」或快捷词查找伴奏</div>'
      +           '<div class="bm24-list" data-bm24-acc-list style="max-height:290px;overflow-y:auto"></div>'
      +         '</div>'
      +       '</div>'
      /* ---- 特效自动挡 ---- */
      +       '<div class="bm24-pane" data-bm24-pane="fx">'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🎛 舞台特效自动挡</span><span>复用舞台自动策略（圆环/方环镶嵌自动生效）</span></div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">自动总开关</span><button type="button" class="bm24-btn pri" data-bm24-act="layoutAutoToggle" data-bm24-fx-lauto="1">自动布局：开</button></div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">自动强度</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-inten="0">低 · 收敛</button>'
      +             '<button type="button" class="bm24-btn on" data-bm24-inten="1">标准</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-inten="2">高 · 丰富</button>'
      +           '</div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">子项自动</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-pauto="ring">环绕自动</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-pauto="bgfx">背景自动</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-pauto="cover">封面自动</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-pauto="lyric">歌词自动</button>'
      +           '</div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">环绕开关</span><button type="button" class="bm24-btn" data-bm24-act="ringToggle" data-bm24-fx-ringon="1">环绕：开</button></div>'
      +           '<div class="bm24-rng-row"><span>环绕长度</span><input type="range" data-bm24-ring-len min="12" max="90" step="1" value="36"><b data-bm24-ring-len-v>36</b></div>'
      +           '<div class="bm24-rng-row"><span>背景强度</span><input type="range" data-bm24-fx-bg-alpha min="10" max="100" step="1" value="62"><b data-bm24-fx-bg-alpha-v>62%</b></div>'
      +         '</div>'
      +       '</div>'
      /* ---- 调音与速度倒放 ---- */
      +       '<div class="bm24-pane" data-bm24-pane="mix">'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>🎚 调音台 · 均衡预设</span><span>复用原调音台引擎</span></div>'
      +           '<div class="bm24-grid5" data-bm24-mix-presets></div>'
      +           '<div class="bm24-eq-grid" data-bm24-mix-bands style="margin-top:9px"></div>'
      +           '<div class="bm24-rng-row"><span>前置增益</span><input type="range" data-bm24-eq-pre min="-10" max="6" step="0.5" value="0"><b data-bm24-eq-pre-v>0dB</b></div>'
      +           '<div class="bm24-row"><label><input type="checkbox" data-bm24-eq-comp> 防爆音压缩</label><button type="button" class="bm24-btn" data-bm24-act="mixerReset">重置为原声</button></div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>速度与倒放（0.25× – 4×）</span><span data-bm24-tempo-state>1.00×</span></div>'
      +           '<div class="bm24-rng-row"><span>播放速度</span><input type="range" data-bm24-speed-rng min="0.25" max="4" step="0.05" value="1"><b data-bm24-speed-rng-v>1.00×</b></div>'
      +           '<div class="bm24-tempo-row" style="justify-content:flex-start;margin:6px 0">'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="0.8">0.8×</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="0.9">0.9×</button>'
      +             '<button type="button" class="bm24-mini-chip on" data-bm24-speed="1">1.0×</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="1.1">1.1×</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="1.25">1.25×</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="1.5">1.5×</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="2">2.0×</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-speed="3.5">3.5×</button>'
      +             '<button type="button" class="bm24-mini-chip on" data-bm24-act="pitchKeep" title="保调：变速不改音高">保调</button>'
      +             '<button type="button" class="bm24-mini-chip" data-bm24-act="reverseToggle" data-bm24-rev-btn="1" title="倒放：原生反转音频+画面倒序；跨域音频解码受限时自动回退正放">倒放</button>'
      +           '</div>'
      +           '<div class="bm24-row"><button type="button" class="bm24-btn" data-bm24-act="tempoReset">恢复 1.0× 正放</button><span class="bm24-tip" style="margin:0">倒放为原生 PCM 反转与画面步进倒放；若音频跨域无法解码会自动回正放。</span></div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>声源与音量细节</span></div>'
      +           '<div class="bm24-row"><label>伴奏偏好 <select class="bm24-sel" data-bm24-acc-pref><option value="auto">原版伴奏优先</option><option value="bili">B站伴奏优先</option><option value="ai">AI 人声分离</option><option value="local">本地快速消音</option></select></label>'
      +           '<label>画面视频 <select class="bm24-sel" data-bm24-mv-pref><option value="orig">原视频</option><option value="accomp">伴奏视频</option></select></label></div>'
      +           '<div class="bm24-rng-row"><span>音量</span><input type="range" data-bm24-vol min="0" max="100" step="1" value="80"><b data-bm24-vol-v>80%</b></div>'
      +         '</div>'
      +       '</div>'
      /* ---- 外观与封面 ---- */
      +       '<div class="bm24-pane" data-bm24-pane="look">'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>封面样式（直接拖动封面移动，拖右下角圆柄缩放）</span><span data-bm24-cov-label>跟随全屏</span></div>'
      +           '<div class="bm24-grid5">'
      +             '<button type="button" class="bm24-btn" data-bm24-covstyle="plain">纯封面</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-covstyle="vinyl">黑胶唱片</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-covstyle="cd">CD 镜面</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-covstyle="pulse">律动光环</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-covstyle="auto">跟随全屏</button>'
      +           '</div>'
      +           '<div class="bm24-row"><button type="button" class="bm24-btn on" data-bm24-act="coverShowToggle">封面：显示</button><button type="button" class="bm24-btn" data-bm24-act="ktvCovReset">封面位置复位</button></div>'
      +           '<div class="bm24-rng-row"><span>封面大小</span><input type="range" data-bm24-cov-size min="8" max="50" step="1" value="20"><b data-bm24-cov-size-v>20%</b></div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>舞台背景与背景特效（K歌 / 全屏同一源）</span><span>单实例渲染</span></div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">背景画面</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-stagebg="mv">清晰 MV</button>'
      +             '<button type="button" class="bm24-btn on" data-bm24-stagebg="mvblur">毛玻璃 MV</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-stagebg="solid">纯特效底</button>'
      +           '</div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">背景特效</span>'
      +             '<button type="button" class="bm24-btn" data-bm24-bgon="1">开启</button>'
      +             '<button type="button" class="bm24-btn" data-bm24-bgon="0">关闭</button>'
      +             '<select class="bm24-sel" data-bm24-bg-style style="flex:1;min-width:140px"></select>'
      +           '</div>'
      +           '<div class="bm24-rng-row"><span>背景强度</span><input type="range" data-bm24-bg-alpha min="10" max="100" step="1" value="62"><b data-bm24-bg-alpha-v>62%</b></div>'
      +           '<div class="bm24-row"><span style="width:74px;color:#a9bce0">舞台特效</span><select class="bm24-sel" data-bm24-stage-style style="flex:1;min-width:160px"></select></div>'
      +         '</div>'
      +         '<div class="bm24-sec"><div class="bm24-sec-t"><span>视频与音频清晰度</span><span>歌词设置在「歌词」页</span></div>'
      +           '<div class="bm24-row"><label>视频清晰度 <select class="bm24-sel" data-bm24-q-sel="v"></select></label><label>音频清晰度 <select class="bm24-sel" data-bm24-q-sel="a"></select></label></div>'
      +         '</div>'
      +       '</div>'
      +     '</div>'
      +   '</section>'
      + '</div>';
  }

  /* 歌词渲染（W51 统一歌词服务）：旧独立实现（自算行索引/进度/译文/繁简/注音/空行占位）已整体删除。
     主窗 K 歌小窗由 BmLyricCore 唯一 state + core.paintRow 经 __bmLyricService.paintKtv 写入；
     独立窗由 __bmLyricService.paintPop 消费主窗推送的同一份 core 快照（msg.lyr）。本函数仅作兼容壳。 */
  function renderLyricView(root, lines, tSec, offsetSec, progOverride, lyricOn){
    try{
      var svc = window.__bmLyricService;
      if (svc && typeof svc.paintCompat === 'function') return svc.paintCompat(root, lines, tSec, offsetSec, progOverride, lyricOn);
    }catch(e){}
    return { idx: -1, curText: '' };
  }

  function computeCoverGeom(w, h){
    w = Math.max(280, Number(w) || 1280); h = Math.max(380, Number(h) || 760);
    var narrow = w < 640;
    var topBase = narrow ? 86 : 64;
    var d = Math.round(clamp(Math.min(w * (narrow ? 0.30 : 0.22), h * 0.20), narrow ? 76 : 96, 198));
    var top = Math.round(topBase + Math.max(0, (h - 720) * 0.04));
    var x = Math.round((w - d) / 2);
    return { left: x, top: top, w: d, h: d, x: +(x / w).toFixed(4), y: +(top / h).toFixed(4), size: +(d / h).toFixed(4), bottomPx: top + d + 12 };
  }

  function mixHtmlPresets(){
    var list = [];
    try{
      var bs = document.querySelectorAll('#mixerPop .mxr-preset[data-pid]');
      for (var i = 0; i < bs.length; i++){
        var pid = bs[i].getAttribute('data-pid'); if (!pid || pid === 'custom') continue;
        var b = bs[i].querySelector('b');
        list.push({ pid: pid, name: b ? b.textContent : pid, on: bs[i].classList.contains('on') });
      }
    }catch(e){}
    if (!list.length) list = [{ pid:'off', name:'原声直通' }, { pid:'pop', name:'流行均衡' }, { pid:'vocal', name:'人声靠前' }, { pid:'live', name:'现场环绕' }];
    return list;
  }

  function bindSharedEvents(root, ctx){
    if (!root || root.__bm24Bound) return;
    root.__bm24Bound = true;
    function viewRoot(){
      if (ctx && ctx.getRoot){ try{ var vr = ctx.getRoot(); if (vr) return vr; }catch(e){} }
      return root;
    }
    function localAct(act, val){
      if (ctx.onAction) ctx.onAction(act, val || {});
    }
    function localLyricUi(patch){
      if (ctx.onLocalLyricUi) ctx.onLocalLyricUi(patch);
    }
    function selectedPlats(vr){
      var arr = [];
      vr.querySelectorAll('[data-bm24-lplat]:checked').forEach(function(c){ arr.push(c.getAttribute('data-bm24-lplat')); });
      if (!arr.length) vr.querySelectorAll('[data-bm24-lplat]').forEach(function(c){ if (c.checked) arr.push(c.getAttribute('data-bm24-lplat')); });
      return arr;
    }
    root.addEventListener('click', function(e){
      var t = e.target && e.target.closest ? e.target.closest('button, [data-bm24-lyr], [data-bm24-act], [data-bm24-qplay], [data-bm24-playkey], [data-bm24-addkey]') : null;
      if (!t || !root.contains(t)) return;
      try{ e.stopPropagation(); }catch(_){}
      var vr = viewRoot();
      var act = t.getAttribute('data-bm24-act');
      if (act){
        if (act === 'search'){
          var inp = vr.querySelector('[data-bm24-search-input]'), sc = vr.querySelector('[data-bm24-search-scope]');
          localAct('search', { q: inp ? inp.value : '', scope: sc ? sc.value : 'local' });
        } else if (act === 'lyricSrcProbe'){
          var lq = vr.querySelector('[data-bm24-lsrc-q]');
          localAct('lyricSrcProbe', { q: lq ? lq.value : '', plats: selectedPlats(vr) });
        } else if (act === 'accompSearch'){
          var aq = vr.querySelector('[data-bm24-acc-q]');
          localAct('accompSearch', { q: aq ? aq.value : '' });
        } else localAct(act, { key: t.getAttribute('data-bm24-key') || '' });
        return;
      }
      var nav = t.getAttribute('data-bm24-nav');
      if (nav){ ctx.toggleSheet(nav); return; }
      var tab = t.getAttribute('data-bm24-tab');
      if (tab){ ctx.openSheet(tab); return; }
      var acc = t.getAttribute('data-bm24-accomp');
      if (acc){ localAct('accomp', { kind: acc }); return; }
      var au = t.getAttribute('data-bm24-acc-use');
      if (au !== null && au !== ''){ localAct('accompUse', { index: parseInt(au, 10) }); return; }
      var ap = t.getAttribute('data-bm24-acc-play');
      if (ap !== null && ap !== ''){ localAct('accompPlayIdx', { index: parseInt(ap, 10) }); return; }
      var asuf = t.getAttribute('data-bm24-acc-suffix');
      if (asuf !== null && asuf !== ''){
        var tTitle = '';
        try{ tTitle = (vr.querySelector('[data-bm24-title]') || {}).textContent || ''; }catch(_t){}
        tTitle = String(tTitle || '').replace(/[【\[（(][^\]】）)]*[】\]）)]/g, ' ').replace(/伴奏|karaoke|instrumental/gi, ' ').replace(/\s+/g, ' ').trim();
        var chipQ = (tTitle || '') + asuf;
        var aqInp = vr.querySelector('[data-bm24-acc-q]'); if (aqInp) aqInp.value = chipQ;
        localAct('accompSearch', { q: chipQ });
        return;
      }
      var sp = t.getAttribute('data-bm24-speed');
      if (sp !== null && sp !== ''){ localAct('speed', { val: Number(sp) }); return; }
      var cs = t.getAttribute('data-bm24-covstyle');
      if (cs){ localAct('coverStyle', { val: cs }); return; }
      var bo = t.getAttribute('data-bm24-bgon');
      if (bo !== null && bo !== ''){ localAct('bgOn', { val: bo === '1' }); return; }
      var sb = t.getAttribute('data-bm24-stagebg');
      if (sb){ localAct('stageBg', { val: sb }); return; }
      var lm = t.getAttribute('data-bm24-lmode');
      if (lm){ localLyricUi({ mode: lm }); return; }
      var lcy = t.getAttribute('data-bm24-lcy');
      if (lcy){ localLyricUi({ cy: Number(lcy) }); return; }
      var lfx = t.getAttribute('data-bm24-lfx');
      if (lfx){ localLyricUi({ fx: lfx }); return; }
      var iten = t.getAttribute('data-bm24-inten');
      if (iten !== null && iten !== ''){ localAct('intensitySet', { val: Number(iten) }); return; }
      var pau = t.getAttribute('data-bm24-pauto');
      if (pau){ localAct('partAutoToggle', { part: pau }); return; }
      var ps = t.getAttribute('data-bm24-pick-src');
      if (ps){
        localAct('pickLyricSource', { src: ps, ht: t.getAttribute('data-ht') === '1', q: t.getAttribute('data-q') || '' });
        return;
      }
      var csSrc = t.getAttribute('data-bm24-cands-src');
      if (csSrc){ localAct('lyricCands', { src: csSrc }); return; }
      var pc = t.getAttribute('data-bm24-pick-cand');
      if (pc){
        localAct('pickLyricCandidate', {
          src: t.getAttribute('data-cand-src') || '', cid: t.getAttribute('data-cand-id') || '',
          title: t.getAttribute('data-cand-title') || '', timeOk: t.getAttribute('data-cand-ht') || '1'
        });
        return;
      }
      var ak = t.getAttribute('data-bm24-addkey');
      if (ak){ localAct('addKey', { key: ak }); return; }
      var prk = t.getAttribute('data-bm24-pl-rmkey');
      if (prk){ localAct('plRemoveKey', { key: prk }); return; }
      var qact = t.getAttribute('data-bm24-qact');
      if (qact){ localAct('queueAct', { act: qact, i: parseInt(t.getAttribute('data-bm24-qi'), 10) }); return; }
      var qp = t.getAttribute('data-bm24-qplay');
      if (qp !== null && qp !== ''){
        /* 点击行内按钮不触发行点播（行按钮均已在上方分支拦截并 return） */
        localAct('queuePlay', { i: parseInt(qp, 10) }); return;
      }
      var pk = t.getAttribute('data-bm24-playkey');
      if (pk){ localAct('playKey', { key: pk }); return; }
      var mp = t.getAttribute('data-bm24-mix-pid');
      if (mp){ localAct('mixerPreset', { pid: mp }); return; }
      if (t.hasAttribute('data-bm24-lyr')){
        var tv = t.getAttribute('data-t');
        if (tv !== '' && isFinite(Number(tv))) localAct('seek', { val: Number(tv) });
      }
    });
    root.addEventListener('keydown', function(e){
      if (e.key === 'Enter' && e.target){
        if (e.target.hasAttribute('data-bm24-search-input')){
          e.preventDefault();
          var vr = viewRoot(), sc = vr.querySelector('[data-bm24-search-scope]');
          localAct('search', { q: e.target.value, scope: sc ? sc.value : 'local' });
        } else if (e.target.hasAttribute('data-bm24-acc-q')){
          e.preventDefault(); localAct('accompSearch', { q: e.target.value });
        } else if (e.target.hasAttribute('data-bm24-lsrc-q')){
          e.preventDefault(); localAct('lyricSrcProbe', { q: e.target.value, plats: selectedPlats(viewRoot()) });
        }
      }
    });
    root.addEventListener('change', function(e){
      var t = e.target; if (!t || !root.contains(t)) return;
      try{ e.stopPropagation(); }catch(_){}
      if (t.hasAttribute('data-bm24-search-scope')){
        localAct('searchScope', { scope: t.value });
        return;
      }
      if (t.hasAttribute('data-bm24-pl-sel')){ localAct('plSelect', { v: t.value }); return; }
      if (t.hasAttribute('data-bm24-lplat')){ localAct('lplatChange', { plat: t.getAttribute('data-bm24-lplat'), on: !!t.checked }); return; }
      if (t.hasAttribute('data-bm24-bg-style')){ localAct('bgStyle', { val: t.value }); return; }
      if (t.hasAttribute('data-bm24-stage-style')){ localAct('stageStyle', { val: t.value }); return; }
      if (t.hasAttribute('data-bm24-eq-comp')){ localAct('mixerComp', { val: !!t.checked }); return; }
      if (t.hasAttribute('data-ktv-auto-accomp')){ localAct('ktvAutoAccompSet', { on: !!t.checked }); return; }
      if (t.hasAttribute('data-ktv-voice-prompt')){ localAct('ktvVoicePromptSet', { on: !!t.checked }); return; }
      if (t.hasAttribute('data-bm24-acc-pref')){ localAct('accPref', { val: t.value }); return; }
      if (t.hasAttribute('data-bm24-mv-pref')){ localAct('mvPref', { val: t.value }); return; }
      if (t.hasAttribute('data-bm24-q-sel')){ localAct('quality', { which: t.getAttribute('data-bm24-q-sel'), val: t.value }); return; }
      if (t.hasAttribute('data-bm24-offset')){ localAct('offset', { val: Number(t.value), commit: true }); return; }
      if (t.hasAttribute('data-bm24-speed-rng')){ localAct('speed', { val: Number(t.value) }); return; }
      if (t.hasAttribute('data-bm24-cov-size')){ localAct('ktvCoverSize', { val: Number(t.value), commit: true }); return; }
    });
    root.addEventListener('input', function(e){
      var t = e.target; if (!t || !root.contains(t)) return;
      if (t.hasAttribute('data-bm24-search-input')){ ctx.onSearchInput(t.value); return; }
      if (t.hasAttribute('data-bm24-qfilter')){ ctx.onQueueFilter(t.value); return; }
      if (t.hasAttribute('data-bm24-lyr-pos')){
        var pv = viewRoot().querySelector('[data-bm24-lyr-pos-v]'); if (pv) pv.textContent = t.value + '%';
        localLyricUi({ cy: Number(t.value) });
        return;
      }
      if (t.hasAttribute('data-bm24-cov-size')){
        var csv = viewRoot().querySelector('[data-bm24-cov-size-v]'); if (csv) csv.textContent = t.value + '%';
        ctx.throttledAction('ktvCoverSize', { val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-ring-len')){
        var rlv = viewRoot().querySelector('[data-bm24-ring-len-v]'); if (rlv) rlv.textContent = t.value;
        ctx.throttledAction('ringLen', { val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-bg-alpha') || t.hasAttribute('data-bm24-fx-bg-alpha')){
        var vr1 = viewRoot();
        vr1.querySelectorAll('[data-bm24-bg-alpha-v], [data-bm24-fx-bg-alpha-v]').forEach(function(el){ el.textContent = t.value + '%'; });
        ctx.throttledAction('bgAlpha', { val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-speed-rng')){
        var srv = viewRoot().querySelector('[data-bm24-speed-rng-v]'); if (srv) srv.textContent = Number(t.value).toFixed(2) + '×';
        ctx.throttledAction('speed', { val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-lyr-scale')){
        var v2 = viewRoot().querySelector('[data-bm24-lyr-scale-v]'); if (v2) v2.textContent = t.value + '%';
        ctx.throttledAction('lyrScale', { val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-offset')){
        var v3 = viewRoot().querySelector('[data-bm24-offset-v]'); if (v3) v3.textContent = (Number(t.value) >= 0 ? '+' : '') + Number(t.value).toFixed(2) + 's';
        ctx.throttledAction('offset', { val: Number(t.value), commit: false }); return;
      }
      if (t.hasAttribute('data-bm24-eq-band')){
        var b = t.parentNode ? t.parentNode.querySelector('b') : null;
        if (b) b.textContent = (Number(t.value) > 0 ? '+' : '') + t.value + 'dB';
        localAct('mixerBand', { i: parseInt(t.getAttribute('data-bm24-eq-band'), 10), val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-eq-pre')){
        var pv2 = viewRoot().querySelector('[data-bm24-eq-pre-v]'); if (pv2) pv2.textContent = (Number(t.value) > 0 ? '+' : '') + t.value + 'dB';
        localAct('mixerPre', { val: Number(t.value) }); return;
      }
      if (t.hasAttribute('data-bm24-vol')){
        var vv = viewRoot().querySelector('[data-bm24-vol-v]'); if (vv) vv.textContent = t.value + '%';
        ctx.throttledAction('vol', { val: Number(t.value) / 100 }); return;
      }
    });
  }

  function fillSelectOptions(sel, items, curVal){
    if (!sel) return;
    var sig = items.map(function(x){ return x.v + ':' + x.t; }).join('|');
    if (sel.getAttribute('data-sig') !== sig){
      sel.setAttribute('data-sig', sig);
      sel.innerHTML = items.map(function(x){ return '<option value="' + esc(x.v) + '">' + esc(x.t) + '</option>'; }).join('');
    }
    if (curVal != null && document.activeElement !== sel){
      var found = items.some(function(x){ return String(x.v) === String(curVal); });
      if (found) sel.value = String(curVal);
    }
  }

  /* 把歌词模式/中心 Y/切句特效应用到组件根节点（主窗与独立窗同一函数） */
  function applyLyricUiDom(root, o){
    if (!root) return;
    var mode = (o.lyrMode || o.mode || 'stack');
    if (['stack', 'lr', 'fill'].indexOf(mode) < 0) mode = 'stack';
    var fx = (o.lyrFx || o.fx || 'fade');
    if (['fade', 'pop', 'glow', 'none'].indexOf(fx) < 0) fx = 'fade';
    var cy = Number(o.lyrCy != null ? o.lyrCy : (o.cy != null ? o.cy : 56));
    if (!isFinite(cy)) cy = 56;
    cy = clamp(cy, 16, 84);
    if (mode === 'fill') cy = clamp(cy, 40, 60);
    root.setAttribute('data-bm24-lyrmode', mode);
    root.setAttribute('data-bm24-lyrfx', fx);
    if (root.style.getPropertyValue('--bm24-lyr-cy') !== (cy + '%')) root.style.setProperty('--bm24-lyr-cy', cy + '%');
    root.querySelectorAll('[data-bm24-lmode]').forEach(function(b){ setOn(b, b.getAttribute('data-bm24-lmode') === mode); });
    root.querySelectorAll('[data-bm24-lfx]').forEach(function(b){ setOn(b, b.getAttribute('data-bm24-lfx') === fx); });
    root.querySelectorAll('[data-bm24-lcy]').forEach(function(b){ setOn(b, Math.abs(Number(b.getAttribute('data-bm24-lcy')) - cy) <= 4); });
    var lp = root.querySelector('[data-bm24-lyr-pos]'); if (lp && document.activeElement !== lp) lp.value = String(cy);
    var lpv = root.querySelector('[data-bm24-lyr-pos-v]'); if (lpv) setTxt(lpv, Math.round(cy) + '%');
    root.querySelectorAll('[data-bm24-dock-lmode]').forEach(function(b){
      setOn(b, mode !== 'stack');
      setTxt(b, '版式·' + (mode === 'lr' ? '错' : (mode === 'fill' ? '满' : '滚')));
    });
  }

  /* 自建统一底栏（挂在 #kv14Dock 内，主窗与独立窗完全一致） */
  var DOCK_BAR_HTML = ''
    + '<button type="button" class="bm24-dbtn bm24-dplay" data-bm24-act="prev" title="上一首">⏮</button>'
    + '<button type="button" class="bm24-dbtn bm24-dplay main" data-bm24-act="playToggle" title="播放 / 暂停"><span data-bm24-playicon>▶</span></button>'
    + '<button type="button" class="bm24-dbtn bm24-dplay" data-bm24-act="next" title="下一首">⏭</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-nav="order" title="点歌搜索、歌单与已点队列">点歌<em class="bm24-mini-badge" data-bm24-qcount>0</em></button>'
    + '<button type="button" class="bm24-dbtn on" data-bm24-act="lyric" data-bm24-dock-lyr="1" title="开关 K 歌歌词（不影响首页/全屏）">歌词</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-act="phon" data-bm24-dock-phon="1" title="注音开关">注音</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-act="trad" data-bm24-dock-trad="1" title="繁简转换（歌词简繁体互换）">繁简</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-act="lyricSrc" title="歌词源平台换源（网易云/酷狗/酷我/咪咕等）">歌词源</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-act="lyricModeCycle" data-bm24-dock-lmode="1" title="循环切换歌词排布：上下滚动 / 左右错开 / 占满画面">版式·滚</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-accomp="orig" title="切回原唱人声">原唱</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-accomp="local" title="本地消音伴奏">消音</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-act="openAccomp" title="打开 B 站伴奏列表手动挑选伴奏">B站伴奏</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-nav="mix" title="调音台、均衡、速度与倒放">调音</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-nav="fx" title="特效自动挡与环绕/背景调节">特效</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-nav="look" title="封面样式/大小、舞台背景与外观">外观</button>'
    + '<button type="button" class="bm24-dbtn" data-bm24-act="barPin" data-bm24-bar-pin-btn="1" title="钉住底栏常显 / 取消钉住自动隐藏">📌</button>';

  function ensureDockBar(dock){
    if (!dock) return null;
    var bar = dock.querySelector('#bmKtv24DockBar');
    if (!bar){
      bar = document.createElement('div');
      bar.id = 'bmKtv24DockBar';
      bar.className = 'bm24-dock-bar';
      bar.innerHTML = DOCK_BAR_HTML;
    }
    var prog = dock.querySelector('#kv14Prog');
    if (prog && bar.previousSibling !== prog) dock.insertBefore(bar, prog.nextSibling);
    else if (!prog && bar.parentNode !== dock) dock.appendChild(bar);
    return bar;
  }

  function ensureBarHot(winEl){
    if (!winEl) return null;
    var hot = winEl.querySelector('#bmKtv24BarHot');
    if (!hot){
      hot = document.createElement('div');
      hot.id = 'bmKtv24BarHot';
      hot.className = 'bm24-bar-hot';
      winEl.appendChild(hot);
    }
    return hot;
  }

  /* 底栏自动隐藏/悬停热区：零常驻定时器，仅离开悬停时一次性 setTimeout 延迟收起 */
  function installBarAutoHide(winEl, dockEl, stObj, ctx){
    if (!winEl || !dockEl || winEl.__bm24BarAutoBound) return;
    winEl.__bm24BarAutoBound = true;
    var hot = ensureBarHot(winEl);
    function clearHide(){ if (stObj.barTimer){ try{ clearTimeout(stObj.barTimer); }catch(e){} stObj.barTimer = 0; } }
    function applyCls(){
      if (winEl.classList.contains('bm24-bar-show') !== !!stObj.barShow) winEl.classList.toggle('bm24-bar-show', !!stObj.barShow);
      if (winEl.classList.contains('bm24-bar-pin') !== !!stObj.barPin) winEl.classList.toggle('bm24-bar-pin', !!stObj.barPin);
      if (winEl.classList.contains('bm24-bar-hover') !== !!stObj.barHover) winEl.classList.toggle('bm24-bar-hover', !!stObj.barHover);
    }
    function show(){
      clearHide(); stObj.barShow = true; applyCls();
    }
    function schedule(delay){
      clearHide();
      if (stObj.barPin || stObj.sheetOpen){ show(); return; }
      stObj.barTimer = setTimeout(function(){
        stObj.barTimer = 0;
        if (!stObj.barHover && !stObj.barPin && !stObj.sheetOpen){ stObj.barShow = false; applyCls(); }
      }, Math.max(80, delay == null ? 780 : delay));
    }
    stObj._barShowFn = show; stObj._barScheduleFn = schedule; stObj._barApplyFn = applyCls;
    if (hot){
      hot.addEventListener('pointerenter', function(){ stObj.barHover = true; show(); });
      hot.addEventListener('pointerleave', function(){ stObj.barHover = false; schedule(650); });
    }
    dockEl.addEventListener('pointerenter', function(){ stObj.barHover = true; show(); });
    dockEl.addEventListener('pointerleave', function(e){
      var rt = e.relatedTarget;
      if (rt && rt.closest && rt.closest('#bmKtv24BarHot')) return;
      stObj.barHover = false; schedule(720);
    });
    winEl.addEventListener('pointermove', function(e){
      try{
        var r = winEl.getBoundingClientRect();
        if (!r || r.height < 20) return;
        var near = (r.bottom - e.clientY) <= 112;
        if (near !== !!stObj._barNear){
          stObj._barNear = near;
          if (near) show();
          else if (!stObj.barHover) schedule(820);
        }
      }catch(err){}
    }, { passive: true });
    applyCls();
  }

  function syncDockBarWidgets(winEl, barEl, s){
    if (winEl){
      if (winEl.classList.contains('bm24-bar-pin') !== !!s.barPin) winEl.classList.toggle('bm24-bar-pin', !!s.barPin);
      if (s.barPin && !winEl.classList.contains('bm24-bar-show')) winEl.classList.add('bm24-bar-show');
      winEl.classList.toggle('bm24-cov-off', s.coverShow === false);
    }
    if (!barEl) return;
    barEl.querySelectorAll('[data-bm24-qcount]').forEach(function(b){ setTxt(b, String(s.qLen != null ? s.qLen : 0)); });
    barEl.querySelectorAll('[data-bm24-playicon]').forEach(function(el){ setTxt(el, s.playing ? '❚❚' : '▶'); });
    barEl.querySelectorAll('[data-bm24-dock-lyr]').forEach(function(b){ setOn(b, !!s.lyricOn); });
    barEl.querySelectorAll('[data-bm24-dock-phon]').forEach(function(b){ setOn(b, !!s.phonOn); });
    barEl.querySelectorAll('[data-bm24-dock-trad]').forEach(function(b){ setOn(b, !!s.tradOn); });
    barEl.querySelectorAll('[data-bm24-bar-pin-btn]').forEach(function(b){ setOn(b, !!s.barPin); b.title = s.barPin ? '已钉住底栏（点击取消钉住，恢复自动隐藏）' : '钉住底栏常显'; });
    barEl.querySelectorAll('[data-bm24-accomp]').forEach(function(b){
      var k = b.getAttribute('data-bm24-accomp'), mk = s.accKind === 'bili_pick' ? 'bili' : (s.accKind || 'orig');
      setOn(b, k === mk || (k === 'local' && mk === 'bili' && s.accPreferLocal));
    });
    barEl.querySelectorAll('[data-bm24-nav]').forEach(function(b){ setOn(b, !!s.sheetOpen && b.getAttribute('data-bm24-nav') === s.sheetTab); });
  }

  function renderAccompListDom(root, ac){
    if (!root || !ac) return;
    var st = root.querySelector('[data-bm24-acc-list-status]');
    var list = root.querySelector('[data-bm24-acc-list]');
    if (st){
      var msg = ac.busy ? ('正在搜索「' + (ac.q || '') + '」伴奏…')
        : (ac.error ? ('伴奏搜索失败：' + ac.error + '（可换关键词重试，或用上方「自动匹配B站伴奏」）')
        : (ac.items && ac.items.length ? ('「' + (ac.q || '') + '」共 ' + ac.items.length + ' 条 · 点「用作伴奏」替换当前曲声轨（不动队列与歌词）') : (ac.q ? '没有找到「' + ac.q + '」相关伴奏，换个关键词试试' : '点「搜伴奏」或上方快捷词查找当前曲的 B 站伴奏')));
      setTxt(st, msg);
    }
    if (!list) return;
    var items = ac.items || [];
    var sig = String(ac.v || 0) + '|' + items.length + '|' + (ac.busy ? 1 : 0) + '|' + (items[0] ? items[0].bvid : '') + '|' + (items.length ? items[items.length - 1].bvid : '');
    if (list.getAttribute('data-sig') === sig) return;
    list.setAttribute('data-sig', sig);
    list.innerHTML = items.map(function(it, i){
      if (!it) return '';
      var cov = String(it.cover || ''); if (cov.indexOf('//') === 0) cov = 'https:' + cov;
      return '<div class="bm24-item' + (it.current ? ' cur' : '') + '">'
        + (cov ? '<img class="bm24-th" src="' + esc(cov) + '" referrerpolicy="no-referrer" alt="">' : '<span class="bm24-th bm24-th-ph">♫</span>')
        + '<div class="bm24-it-mid"><div class="bm24-it-t">' + (it.hit ? '✓ ' : '') + esc(it.title || it.bvid || '') + '</div>'
        + '<div class="bm24-it-s">' + esc(it.upper || '') + ' · ' + fmtT(it.duration) + (it.bvid ? ' · ' + esc(it.bvid) : '') + '</div></div>'
        + '<div class="bm24-acc-item-btns">'
        +   '<button type="button" class="bm24-qbtn bm24-btn on" data-bm24-acc-use="' + i + '" title="将此视频音频作为当前曲伴奏（不动队列与歌词）">用作伴奏</button>'
        +   '<button type="button" class="bm24-qbtn" data-bm24-acc-play="' + i + '" title="作为一首新歌点唱">新歌播放</button>'
        + '</div></div>';
    }).join('');
    if (!items.length && !ac.busy) list.innerHTML = '';
  }

  function renderLyricSrcDom(root, ls){
    if (!root || !ls) return;
    var st = root.querySelector('[data-bm24-lsrc-status]');
    var list = root.querySelector('[data-bm24-lsrc-list]');
    var clist = root.querySelector('[data-bm24-lcand-list]');
    if (st){
      var msg = ls.busy ? ('正在探测歌词平台「' + (ls.q || '') + '」…')
        : (ls.error ? ('歌词源探测失败：' + ls.error + '（可检查网络后重试）')
        : ((ls.sources && ls.sources.length) ? ('「' + (ls.q || '当前曲') + '」探测完成 · 绿点带时间轴，黄点纯文本/时间轴存疑，灰点未命中 · 点击「使用」换源') : '勾选上方平台后点「探测 / 搜索歌词源」查看各平台可用歌词（含酷狗/酷我/咪咕/网易云等）'));
      setTxt(st, msg);
    }
    if (list){
      var sources = ls.sources || [];
      var sig = String(ls.v || 0) + '|' + sources.length + '|' + (ls.curSource || '') + '|' + (ls.candsSrc || '');
      if (list.getAttribute('data-sig') !== sig){
        list.setAttribute('data-sig', sig);
        list.innerHTML = sources.map(function(s0){
          if (!s0) return '';
          var dot = !s0.ok ? '#667788' : (!s0.has_time ? '#f5b83d' : '#4ade80');
          var meta = s0.ok ? (s0.count + ' 行' + (s0.has_time ? ' · 带时间轴' : ' · 纯文本')) : (s0.generating ? '云识别生成中' : '未命中');
          var sub = (s0.reason ? s0.reason + ' · ' : '') + (s0.match || '');
          return '<div class="bm24-item' + (s0.cur ? ' cur' : '') + '" style="cursor:default">'
            + '<div class="bm24-it-mid"><div class="bm24-it-t"><span class="bm24-lsrc-dot" style="background:' + dot + '"></span>' + esc(s0.name || s0.id) + (s0.cur ? ' · 当前源' : '') + '</div>'
            + '<div class="bm24-it-s">' + esc(sub || meta) + '</div></div>'
            + '<div class="bm24-it-acts">'
            +   '<button type="button" class="bm24-qbtn" data-bm24-cands-src="' + esc(s0.id) + '" title="查看该平台匹配到的其它版本歌词">换版本</button>'
            +   '<button type="button" class="bm24-qbtn bm24-btn on" data-bm24-pick-src="' + esc(s0.id) + '" data-ht="' + (s0.has_time ? '1' : '0') + '" data-q="' + esc(ls.qUsed || '') + '">使用</button>'
            + '</div></div>';
        }).join('');
      }
    }
    if (clist){
      var cs = ls.cands || [];
      var csig = String(ls.candsV || 0) + '|' + cs.length + '|' + (ls.candsSrc || '');
      if (clist.getAttribute('data-sig') !== csig){
        clist.setAttribute('data-sig', csig);
        if (!cs.length){ clist.innerHTML = ls.candsSrc ? '<div class="bm24-search-status">该平台未找到更多候选版本</div>' : ''; }
        else {
          clist.innerHTML = '<div class="bm24-sec-t" style="margin:4px 0"><span>「' + esc(ls.candsSrc) + '」候选版本（点选自动对轴）</span></div>'
            + cs.map(function(c){
              return '<div class="bm24-item" style="cursor:default"><div class="bm24-it-mid"><div class="bm24-it-t">' + esc(c.title || c.id) + '</div>'
                + '<div class="bm24-it-s">' + (c.count || '') + ' 行 · ' + (c.time_ok === false ? '时间轴可能不准' : '时间轴正常') + (c.lang ? ' · ' + esc(c.lang) : '') + '</div></div>'
                + '<div class="bm24-it-acts"><button type="button" class="bm24-qbtn bm24-btn on" data-bm24-pick-cand="1" data-cand-src="' + esc(ls.candsSrc) + '" data-cand-id="' + esc(c.id) + '" data-cand-title="' + esc(c.title || '') + '" data-cand-ht="' + (c.time_ok === false ? '0' : '1') + '">选用此版本</button></div></div>';
            }).join('');
        }
      }
    }
  }

  function renderPlBarDom(root, pl){
    if (!root || !pl) return;
    var sel = root.querySelector('[data-bm24-pl-sel]');
    var opts = pl.options || [];
    if (sel){
      var sig = opts.map(function(o){ return o.v + ':' + o.t; }).join('|');
      if (sel.getAttribute('data-sig') !== sig){
        sel.setAttribute('data-sig', sig);
        sel.innerHTML = '<option value="">选择歌单…（共 ' + opts.length + ' 个）</option>' + opts.map(function(o){ return '<option value="' + esc(o.v) + '">' + esc(o.t) + '</option>'; }).join('');
      }
      if (document.activeElement !== sel) sel.value = String(pl.sel || '');
    }
    var st = root.querySelector('[data-bm24-pl-status]');
    if (st) setTxt(st, pl.status || (pl.sel ? '正在准备歌单…' : '选择歌单后点「播放此歌单」立即按单演唱，也可对单内单曲点唱或加待播'));
    var list = root.querySelector('[data-bm24-pl-list]');
    if (list){
      var items = pl.items || [];
      var lsig = String(pl.v || 0) + '|' + (pl.sel || '') + '|' + items.length + '|' + (items[0] ? items[0].key : '');
      if (list.getAttribute('data-sig') !== lsig){
        list.setAttribute('data-sig', lsig);
        var canRm = pl.kind === 'lpl' || pl.kind === 'pm';
        list.innerHTML = items.map(function(it){
          if (!it) return '';
          return '<div class="bm24-item" style="cursor:default">'
            + '<div class="bm24-it-mid"><div class="bm24-it-t">' + esc(it.title || it.key) + '</div><div class="bm24-it-s">' + esc(it.upper || '') + ' · ' + fmtT(it.duration) + '</div></div>'
            + '<div class="bm24-it-acts">'
            +   '<button type="button" class="bm24-qbtn bm24-btn on" data-bm24-playkey="' + esc(it.key) + '">点唱</button>'
            +   '<button type="button" class="bm24-qbtn" data-bm24-addkey="' + esc(it.key) + '">+待播</button>'
            +   (canRm ? '<button type="button" class="bm24-qbtn del" data-bm24-pl-rmkey="' + esc(it.key) + '" title="从该歌单移出此曲（不影响当前队列）">移出</button>' : '')
            + '</div></div>';
        }).join('');
      }
    }
  }

  function syncExtendedWidgets(root, s){
    if (!root) return;
    applyLyricUiDom(root, s);
    root.querySelectorAll('[data-bm24-phon-btn], [data-bm24-dock-phon]').forEach(function(b){ setOn(b, !!s.phonOn); });
    root.querySelectorAll('[data-bm24-trad-btn], [data-bm24-dock-trad]').forEach(function(b){ setOn(b, !!s.tradOn); setTxt(b, s.tradOn ? '简 → 繁' : '繁 → 简'); });
    root.querySelectorAll('[data-bm24-contrast-btn]').forEach(function(b){ setOn(b, !!s.contrast); setTxt(b, s.contrast ? '反色差值：开' : '反色差值：关'); });
    var fa = s.fxAuto || {};
    var laB = root.querySelector('[data-bm24-fx-lauto]');
    if (laB){ setOn(laB, fa.layoutAuto !== false); setTxt(laB, fa.layoutAuto === false ? '自动布局：关（手动控制）' : '自动布局：开'); }
    root.querySelectorAll('[data-bm24-inten]').forEach(function(b){ setOn(b, Number(b.getAttribute('data-bm24-inten')) === (fa.intensity != null ? fa.intensity : 1)); });
    root.querySelectorAll('[data-bm24-pauto]').forEach(function(b){
      var p = b.getAttribute('data-bm24-pauto'), pa = fa.partAuto || {};
      setOn(b, pa[p] !== false); b.textContent = ({ ring: '环绕自动', bgfx: '背景自动', cover: '封面自动', lyric: '歌词自动' }[p] || p) + (pa[p] !== false ? '：开' : '：关');
    });
    var rOnB = root.querySelector('[data-bm24-fx-ringon]');
    if (rOnB){ setOn(rOnB, fa.ringOn !== false); setTxt(rOnB, fa.ringOn === false ? '环绕：关' : '环绕：开'); }
    var rl = root.querySelector('[data-bm24-ring-len]');
    if (rl && document.activeElement !== rl && fa.ringLen != null) rl.value = String(fa.ringLen);
    var rlv = root.querySelector('[data-bm24-ring-len-v]'); if (rlv && fa.ringLen != null) setTxt(rlv, String(fa.ringLen));
    var fba = root.querySelector('[data-bm24-fx-bg-alpha]');
    if (fba && document.activeElement !== fba && s.bgAlpha != null) fba.value = String(Math.round(s.bgAlpha));
    var fbav = root.querySelector('[data-bm24-fx-bg-alpha-v]'); if (fbav && s.bgAlpha != null) setTxt(fbav, Math.round(s.bgAlpha) + '%');

    // 速度与倒放回显
    var spd = Number(s.speed) || 1;
    var srng = root.querySelector('[data-bm24-speed-rng]'); if (srng && document.activeElement !== srng) srng.value = String(spd);
    var srv = root.querySelector('[data-bm24-speed-rng-v]'); if (srv) setTxt(srv, spd.toFixed(2) + '×');
    var tState = root.querySelector('[data-bm24-tempo-state]'); if (tState) setTxt(tState, spd.toFixed(2) + '× · ' + (s.pitchKeep ? '保调' : '变调') + (s.reverse ? ' · 倒放中' : ''));
    root.querySelectorAll('[data-bm24-rev-btn]').forEach(function(b){ setOn(b, !!s.reverse); setTxt(b, s.reverse ? '倒放：开' : '倒放'); });

    // 封面大小回显
    var covPct = Math.round((s.ktvCov && s.ktvCov.size ? Number(s.ktvCov.size) : 0.2) * 100);
    var csz = root.querySelector('[data-bm24-cov-size]'); if (csz && document.activeElement !== csz) csz.value = String(clamp(covPct, 8, 50));
    var cszv = root.querySelector('[data-bm24-cov-size-v]'); if (cszv) setTxt(cszv, covPct + '%');

    // 伴奏列表 / 歌词源 / 歌单栏
    renderAccompListDom(root, s.accomp || { v:0, items:[] });
    renderLyricSrcDom(root, s.lyricSrc || { v:0, sources:[] });
    renderPlBarDom(root, s.plBar || { v:0, options:[] });
    // 歌词源平台勾选状态
    var plats = (s.lyricSrc && s.lyricSrc.plats) || [];
    if (plats.length){
      root.querySelectorAll('[data-bm24-lplat]').forEach(function(cb){
        var p = cb.getAttribute('data-bm24-lplat');
        var want = plats.indexOf(p) >= 0;
        if (cb.checked !== want) cb.checked = want;
      });
    }
    // 搜索范围与关键词同步（不抢输入焦点）
    var scSel = root.querySelector('[data-bm24-search-scope]');
    if (scSel && s.orderScope && document.activeElement !== scSel) scSel.value = s.orderScope;
  }

  /* 外观抽屉的状态回显（纯读取 snapshot / 本地状态，不改业务状态） */
  function syncDrawerWidgets(root, s){
    if (!root || !root.classList.contains('bm24-sheet-open')) return;
    root.querySelectorAll('[data-bm24-covstyle]').forEach(function(b){
      var v = b.getAttribute('data-bm24-covstyle');
      setOn(b, v === 'auto' ? !!s.covFollow : s.coverMode === v);
    });
    var covBtn = root.querySelector('[data-bm24-act="coverShowToggle"]');
    if (covBtn){ setTxt(covBtn, s.coverShow ? '封面：显示' : '封面：隐藏'); setOn(covBtn, !!s.coverShow); }
    var cl = root.querySelector('[data-bm24-cov-label]'); if (cl) setTxt(cl, s.covFollow ? '跟随全屏统一封面' : ('手动：' + (s.coverMode || 'plain')));
    root.querySelectorAll('[data-bm24-stagebg]').forEach(function(b){ setOn(b, b.getAttribute('data-bm24-stagebg') === s.stageBg); });
    root.querySelectorAll('[data-bm24-bgon]').forEach(function(b){ setOn(b, (b.getAttribute('data-bm24-bgon') === '1') === !!s.bgOn); });
    fillSelectOptions(root.querySelector('[data-bm24-bg-style]'), s.bgStyleOptions || [{ v:'wmp_bars_waves', t:'WMP 条形与波形' }], s.bgStyle);
    fillSelectOptions(root.querySelector('[data-bm24-stage-style]'), s.stageOptions || [{ v:'off', t:'关闭' }], s.stageStyle);
    var ba = root.querySelector('[data-bm24-bg-alpha]'); if (ba && document.activeElement !== ba) ba.value = String(s.bgAlpha || 62);
    var bav = root.querySelector('[data-bm24-bg-alpha-v]'); if (bav) bav.textContent = Math.round(s.bgAlpha || 62) + '%';
    var ls = root.querySelector('[data-bm24-lyr-scale]'); if (ls && document.activeElement !== ls) ls.value = String(Math.round((s.lyrScale || 1) * 100));
    var lsv = root.querySelector('[data-bm24-lyr-scale-v]'); if (lsv) lsv.textContent = Math.round((s.lyrScale || 1) * 100) + '%';
    var of = root.querySelector('[data-bm24-offset]'); if (of && document.activeElement !== of) of.value = String(Number(s.offset) || 0);
    var ofv = root.querySelector('[data-bm24-offset-v]'); if (ofv) ofv.textContent = ((Number(s.offset) || 0) >= 0 ? '+' : '') + (Number(s.offset) || 0).toFixed(2) + 's';
    fillSelectOptions(root.querySelector('[data-bm24-q-sel="v"]'), s.qvOptions || [{ v:'auto', t:'自动' }], s.qv || 'auto');
    fillSelectOptions(root.querySelector('[data-bm24-q-sel="a"]'), s.qaOptions || [{ v:'auto', t:'自动' }], s.qa || 'auto');

    // 调音台镜像：回显真实调音台控件状态
    var mp = s.mixer || { preset:'off', bands:[0,0,0,0,0,0,0,0,0,0], pre:0, comp:true };
    var pwrap = root.querySelector('[data-bm24-mix-presets]');
    if (pwrap){
      var psig = JSON.stringify(mixHtmlPresets().map(function(x){ return [x.pid, x.name]; })) + '|' + mp.preset;
      if (pwrap.getAttribute('data-sig') !== psig){
        pwrap.setAttribute('data-sig', psig);
        pwrap.innerHTML = mixHtmlPresets().map(function(p){ return '<button type="button" class="bm24-btn' + (p.pid === mp.preset ? ' on' : '') + '" data-bm24-mix-pid="' + esc(p.pid) + '">' + esc(p.name) + '</button>'; }).join('');
      } else {
        pwrap.querySelectorAll('[data-bm24-mix-pid]').forEach(function(b){ setOn(b, b.getAttribute('data-bm24-mix-pid') === mp.preset); });
      }
    }
    var bwrap = root.querySelector('[data-bm24-mix-bands]');
    if (bwrap){
      if (!bwrap.children.length){
        var labels = ['45Hz','100Hz','200Hz','400Hz','800Hz','1.6k','3.2k','6k','10k','14k'], h = '';
        for (var i = 0; i < 10; i++) h += '<div class="bm24-eq-item"><div><span>' + labels[i] + '</span><b>0dB</b></div><input type="range" min="-12" max="12" step="0.5" value="0" data-bm24-eq-band="' + i + '"></div>';
        bwrap.innerHTML = h;
      }
      bwrap.querySelectorAll('[data-bm24-eq-band]').forEach(function(inp){
        var idx = parseInt(inp.getAttribute('data-bm24-eq-band'), 10), val = Number((mp.bands || [])[idx]) || 0;
        if (document.activeElement !== inp) inp.value = String(val);
        var bb = inp.parentNode ? inp.parentNode.querySelector('b') : null;
        if (bb) bb.textContent = (val > 0 ? '+' : '') + val + 'dB';
      });
    }
    var pre = root.querySelector('[data-bm24-eq-pre]'); if (pre && document.activeElement !== pre) pre.value = String(mp.pre || 0);
    var prev = root.querySelector('[data-bm24-eq-pre-v]'); if (prev) prev.textContent = ((mp.pre || 0) > 0 ? '+' : '') + (mp.pre || 0) + 'dB';
    var comp = root.querySelector('[data-bm24-eq-comp]'); if (comp) comp.checked = mp.comp !== false;
    var ts = root.querySelector('[data-bm24-tempo-state]'); if (ts) setTxt(ts, (Number(s.speed) || 1).toFixed(2) + '× · ' + (s.pitchKeep ? '保调' : '变调'));
    var ap = root.querySelector('[data-bm24-acc-pref]'); if (ap && document.activeElement !== ap && s.accPref) ap.value = s.accPref;
    var mvp = root.querySelector('[data-bm24-mv-pref]'); if (mvp && document.activeElement !== mvp && s.mvPref) mvp.value = s.mvPref;
    var vol = root.querySelector('[data-bm24-vol]'); if (vol && document.activeElement !== vol) vol.value = String(Math.round((s.volume != null ? s.volume : 0.8) * 100));
    var volv = root.querySelector('[data-bm24-vol-v]'); if (volv) volv.textContent = Math.round((s.volume != null ? s.volume : 0.8) * 100) + '%';
    syncExtendedWidgets(root, s);
  }

  function renderQueueListDom(root, items, qIndex, filter, sigExtra){
    var list = root.querySelector('[data-bm24-queue-list]');
    var sum = root.querySelector('[data-bm24-queue-summary]');
    if (sum) setTxt(sum, '已点队列 ' + items.length + ' 首' + (qIndex >= 0 ? ' · 正在第 ' + (qIndex + 1) + ' 首' : ''));
    if (!list) return;
    var toks = String(filter || '').trim().toLowerCase().split(/\s+/).filter(Boolean);
    var keysJoin = '';
    for (var k0 = 0; k0 < items.length; k0++) keysJoin += (items[k0] && items[k0].key || '') + ',';
    var sig = qIndex + '|' + items.length + '|' + (sigExtra || '') + '|' + (filter || '') + '|' + keysJoin.length + '|' + keysJoin.slice(0, 400);
    if (list.getAttribute('data-sig') === sig) return;
    var shown = 0, html = '';
    for (var i = 0; i < items.length; i++){
      var it = items[i]; if (!it) continue;
      if (toks.length){
        var hay = ((it.title || '') + ' ' + (it.upper || '')).toLowerCase();
        if (!toks.every(function(tk){ return hay.indexOf(tk) >= 0; })) continue;
      }
      if (shown++ >= 300) break;
      var cur = i === qIndex;
      html += '<div class="bm24-item' + (cur ? ' cur' : '') + '" data-bm24-qplay="' + i + '">'
        + (it.cover ? '<img class="bm24-th" src="' + esc(it.cover) + '" referrerpolicy="no-referrer" alt="">' : '<span class="bm24-th bm24-th-ph">♪</span>')
        + '<div class="bm24-it-mid"><div class="bm24-it-t">' + (cur ? '▶ ' : '') + esc(it.title || it.key) + '</div><div class="bm24-it-s">' + esc(it.upper || '未知UP') + ' · ' + fmtT(it.duration) + '</div></div>'
        + '<div class="bm24-it-acts">'
        +   '<button type="button" class="bm24-qbtn" data-bm24-qact="up" data-bm24-qi="' + i + '" title="上移">↑</button>'
        +   '<button type="button" class="bm24-qbtn" data-bm24-qact="down" data-bm24-qi="' + i + '" title="下移">↓</button>'
        +   '<button type="button" class="bm24-qbtn" data-bm24-qact="next" data-bm24-qi="' + i + '" title="插播到下一首（置顶待唱）">插</button>'
        +   '<button type="button" class="bm24-qbtn del" data-bm24-qact="del" data-bm24-qi="' + i + '" title="从列表移除">×</button>'
        + '</div></div>';
    }
    if (!html) html = '<div class="bm24-empty">' + (items.length ? '没有匹配筛选的已点歌曲' : '当前已点队列是空的，直接在上方搜索「点唱」或「+待播」吧') + '</div>';
    list.setAttribute('data-sig', sig);
    list.innerHTML = html;
  }

  function renderSearchListDom(root, search, orderQuery){
    var st = root.querySelector('[data-bm24-search-status]');
    var list = root.querySelector('[data-bm24-search-list]');
    if (st){
      var msg = search.busy ? '正在搜索「' + (search.q || orderQuery || '') + '」…'
        : (search.q ? ('「' + search.q + '」找到 ' + (search.items || []).length + ' 首 · 点右侧「点唱」立即切歌') : '点击歌曲「点唱」立即切歌（保留当前队列，新曲插到下一首位置播放）');
      if (search.error) msg = '搜索失败：' + search.error;
      setTxt(st, msg);
    }
    if (!list) return;
    var items = search.items || [];
    var sig = String(search.v || 0) + '|' + items.length;
    if (list.getAttribute('data-sig') === sig) return;
    list.setAttribute('data-sig', sig);
    var html = items.map(function(it){
      if (!it || !it.key) return '';
      var cv = String(it.cover || ''); if (cv.indexOf('//') === 0) cv = 'https:' + cv;
      return '<div class="bm24-item">'
        + (cv ? '<img class="bm24-th" src="' + esc(cv) + '" referrerpolicy="no-referrer" alt="">' : '<span class="bm24-th bm24-th-ph">♪</span>')
        + '<div class="bm24-it-mid"><div class="bm24-it-t">' + esc(it.title || it.key) + '</div><div class="bm24-it-s">' + esc(it.upper || '') + ' · ' + fmtT(it.duration) + '</div></div>'
        + '<div class="bm24-it-acts">'
        +   '<button type="button" class="bm24-qbtn" style="min-height:28px;padding:0 9px" data-bm24-addkey="' + esc(it.key) + '" title="加入已点队列尾部，不打断当前歌曲">+待播</button>'
        +   '<button type="button" class="bm24-qbtn pri bm24-btn on" style="min-height:28px;padding:0 10px" data-bm24-playkey="' + esc(it.key) + '" title="立即点唱此曲">点唱</button>'
        + '</div></div>';
    }).join('');
    if (!html) html = '<div class="bm24-empty">没有搜到歌曲，换个关键词或切到「B站全站」试试</div>';
    list.innerHTML = html;
  }

  /* ======================= 弹出窗口（独立视图）运行时：主窗同一份代码内分支 ======================= */
  function bootPopRuntime(win, doc){
    if (win.__bmKtvW24Pop) return;
    var ERR = [];
    function logE(e){ try{ ERR.push(String((e && e.stack) || e).slice(0, 260)); if (ERR.length > 20) ERR.shift(); }catch(_){} }
    var POP_ID = 'p_' + Math.random().toString(36).slice(2, 9);
    var P = {
      mode: 'pop', version: VERSION, bootedOk: false, errors: ERR,
      lyricOn: readLyricPref(), sheetOpen: false, sheetTab: 'order',
      time: 0, dur: 0, playing: false, at: Date.now(), offset: 0, lines: [], lyrKey: '',
      queueItems: [], qIndex: -1, qSig: '', search: { v:0, items:[] }, lastSearchV: 0,
      orderQuery: '', orderScope: 'local', qFilter: '',
      snap: {}, native: {}, coverMode: 'plain', coverShow: true, covFollow: true,
      bgOn: false, bgStyle: 'wmp_bars_waves', bgAlpha: 62, bgStyleOptions: [], stageOptions: [], stageStyle: 'off', stageBg: 'mvblur',
      lyrScale: 1, mixer: null, speed: 1, pitchKeep: true, reverse: false, volume: 0.8, coverGeom: null,
      ktvCov: null, _localCovDrag: false, _covDragEndedAt: 0, _covD: null,
      barShow: true, barPin: lsGetRaw('bm_ktv_w26_bar_pin') === '1', barHover: false, barTimer: 0,
      lyrMode: 'stack', lyrCy: 56, lyrFx: 'fade', phonOn: false, tradOn: false, contrast: false, fxAuto: {},
      accomp: { v:0, q:'', items:[] }, lyricSrc: { v:0, sources:[], plats:[] }, plBar: { v:0, options:[] },
      timer: 0, tickN: 0, lastSnapAt: 0, nativeAt: 0, mirrorFrames: 0, sentBye: false, pendingAcc: '', pendingAccAt: 0
    };
    try{
      var lp0 = JSON.parse(lsGetRaw('bm_ktv_w26_lyric') || 'null');
      if (lp0){ if (lp0.mode) P.lyrMode = lp0.mode; if (lp0.cy != null) P.lyrCy = Number(lp0.cy); if (lp0.fx) P.lyrFx = lp0.fx; }
      var kg0 = JSON.parse(lsGetRaw('bm_ktv_w26_covgeom') || 'null');
      if (kg0 && kg0.size) P.ktvCov = kg0;
    }catch(e){}
    var ch = null, chn = null;
    try{ ch = new BroadcastChannel(CH_W24); }catch(e){}
    try{ chn = new BroadcastChannel(CH_NATIVE); }catch(e){}
    function postW(o){ try{ if (ch){ o.from = POP_ID; ch.postMessage(o); } }catch(e){} }
    function postN(o){ try{ if (chn) chn.postMessage(o); }catch(e){} }
    function sendCmd(action, val){ postW({ t:'w24cmd', action: action, val: val || {} }); }
    function viewRoot(){ return doc.getElementById('bmKtv24Root'); }

    function buildSharedCtx(){
      var thrMap = {}, thrT = 0;
      return {
        getRoot: viewRoot,
        onAction: onUiAction,
        toggleSheet: function(tab){ tab = (tab === 'queue' ? 'order' : tab); if (P.sheetOpen && P.sheetTab === tab) closeSheet(); else openSheet(tab); },
        openSheet: openSheet,
        onLocalLyricUi: function(patch){
          if (patch.mode) P.lyrMode = patch.mode;
          if (patch.cy != null) P.lyrCy = clamp(patch.cy, 16, 84);
          if (patch.fx) P.lyrFx = patch.fx;
          applyLyricUiDom(viewRoot(), P);
          try{ lsSetRaw('bm_ktv_w26_lyric', JSON.stringify({ mode: P.lyrMode, cy: P.lyrCy, fx: P.lyrFx })); }catch(e){}
          if (P._lyrUiT) clearTimeout(P._lyrUiT);
          P._lyrUiT = setTimeout(function(){ P._lyrUiT = 0; sendCmd('lyricUi', { mode: P.lyrMode, cy: P.lyrCy, fx: P.lyrFx }); }, 60);
        },
        onSearchInput: function(v){
          P.orderQuery = v;
          var root = viewRoot(), sc = root && root.querySelector('[data-bm24-search-scope]');
          var scope = sc ? sc.value : P.orderScope;
          if (scope !== 'local') return;
          if (P._sT) clearTimeout(P._sT);
          P._sT = setTimeout(function(){ sendCmd('search', { q: v, scope: 'local' }); }, 140);
        },
        onQueueFilter: function(v){ P.qFilter = v; renderQueueListDom(viewRoot(), P.queueItems, P.qIndex, v, P.qSig); },
        throttledAction: function(a, v){
          thrMap[a] = v;
          if (thrT) return;
          thrT = setTimeout(function(){ thrT = 0; var m = thrMap; thrMap = {}; Object.keys(m).forEach(function(k){ sendCmd(k, m[k]); }); }, 90);
        }
      };
    }

    function buildDom(){
      doc.body.className = 'bm24-pop-body';
      doc.body.innerHTML = ''
        + '<div id="mvWin" class="mv-win uk-active bm24-on">'
        +   '<div id="stage" class="bm24-pop-stage mv-body" data-stagebg="mvblur">'
        +     '<div class="bm24-pop-coverbg" data-bm24-coverbg></div>'
        +     '<canvas id="bm24PopVideoCv" class="bm24-pop-vcv" aria-hidden="true"></canvas>'
        +     '<canvas id="bm24PopBgCv" class="bm24-pop-bcv" aria-hidden="true"></canvas>'
        +     '<div class="bm24-scrim"></div>'
        +     '<div id="ukCoverBox" data-uk-style="plain"><canvas id="bm24PopRingCv" aria-hidden="true"></canvas><div id="bm24PopDisc" class="uk-disc cover-wrap m-plain" role="button" title="点一下切换封面样式（拖动可移动位置）"><img id="bm24PopCoverImg" class="uk-img" alt="" decoding="async" referrerpolicy="no-referrer"></div><div class="bm24-cov-rs" title="拖动调整封面大小"></div></div>'
        +     componentHtml('pop')
        +   '</div>'
        +   '<div id="kv14Dock" class="bm24-pop-dock" data-bm24-ui="transport">'
        +     '<div id="kv14Prog"><span class="kv14-tm" id="kv14CurT">0:00</span><div id="kv14ProgBar"><div id="kv14ProgFill"></div></div><span class="kv14-tm" id="kv14DurT">0:00</span></div>'
        +     '<div class="kv14-row"><div class="kv14-left"></div><div class="kv14-center">'
        +       '<button type="button" class="kv14-nav" id="kv14Prev">⏮</button>'
        +       '<button type="button" class="kv14-play" id="kv14Play">▶</button>'
        +       '<button type="button" class="kv14-nav" id="kv14Next">⏭</button>'
        +     '</div><div class="kv14-right"></div></div>'
        +   '</div>'
        + '</div>';
      var root = viewRoot();
      var ctx = buildSharedCtx();
      P._sharedCtx = ctx;
      bindSharedEvents(root, ctx);
      var dockEl = doc.getElementById('kv14Dock');
      var bar = ensureDockBar(dockEl);
      bindSharedEvents(bar, ctx);
      var winEl = doc.getElementById('mvWin');
      installBarAutoHide(winEl, dockEl, P, {});
      P.barShow = true; if (P._barShowFn) P._barShowFn();
      if (dockEl) dockEl.addEventListener('click', function(e){
        var t = e.target && e.target.closest ? e.target.closest('#kv14Prev, #kv14Play, #kv14Next') : null;
        if (!t) return;
        e.preventDefault(); e.stopPropagation();
        if (t.id === 'kv14Prev') sendCmd('prev', {});
        else if (t.id === 'kv14Next') sendCmd('next', {});
        else sendCmd('playToggle', {});
      });
      var prog = doc.getElementById('kv14Prog');
      if (prog) prog.addEventListener('click', function(e){
        e.stopPropagation();
        var d = Number(P.dur || (P.snap && P.snap.dur) || 0); if (!(d > 0)) return;
        var r = prog.getBoundingClientRect();
        var ratio = clamp((e.clientX - r.left - 42) / Math.max(20, r.width - 84), 0, 1);
        sendCmd('seek', { val: ratio * d });
      });
      var disc = doc.getElementById('bm24PopDisc');
      if (disc) disc.addEventListener('click', function(e){
        e.stopPropagation();
        if (Date.now() - (P._covDragEndedAt || 0) < 350) return;
        sendCmd('coverCycle', {});
      });
      doc.addEventListener('click', function(e){
        if (Date.now() - (P._covDragEndedAt || 0) < 350 && e.target && e.target.closest && e.target.closest('#ukCoverBox')){
          e.preventDefault(); e.stopPropagation();
        }
      }, true);
      bindPopCoverGestures();
      doc.addEventListener('keydown', function(e){
        if (e.key === 'Escape' || e.key === 'Esc'){
          if (P.sheetOpen){ e.preventDefault(); e.stopPropagation(); closeSheet(); return; }
          return;
        }
        var tag = e.target && e.target.tagName;
        if (e.key === ' ' && tag !== 'INPUT' && tag !== 'SELECT' && tag !== 'BUTTON'){ e.preventDefault(); sendCmd('playToggle', {}); }
      }, true);
    }

    /* 独立窗封面拖动与角柄缩放：本地即时跟手，松手 sendCmd 给主窗持久化与广播 */
    function bindPopCoverGestures(){
      doc.addEventListener('pointerdown', function(e){
        if (e.button != null && e.button !== 0) return;
        var box = e.target && e.target.closest ? e.target.closest('#ukCoverBox') : null;
        if (!box || box.parentNode !== doc.getElementById('stage')) return;
        if (e.target.closest('button, input, select, .bm24-root')) return;
        if (P.coverShow === false) return;
        var stage = doc.getElementById('stage');
        var w = stage.clientWidth || win.innerWidth || 1280, h = stage.clientHeight || win.innerHeight || 720;
        var bl = box.offsetLeft, bt = box.offsetTop, bw = box.offsetWidth || 150;
        P._covD = { mode: e.target.closest('.bm24-cov-rs') ? 'resize' : 'move', pid: (e.pointerId != null ? e.pointerId : 1), sx: e.clientX, sy: e.clientY, left: bl, top: bt, side: bw, w: w, h: h, active: false };
      }, true);
      doc.addEventListener('pointermove', function(e){
        var d = P._covD; if (!d) return;
        if (e.pointerId != null && e.pointerId !== d.pid) return;
        var dx = e.clientX - d.sx, dy = e.clientY - d.sy;
        if (!d.active){
          if (dx * dx + dy * dy < 36) return;
          d.active = true;
          P._localCovDrag = true;
          var wEl0 = doc.getElementById('mvWin'); if (wEl0) wEl0.classList.add('bm24-cov-dragging');
        }
        var left = d.left, top = d.top, side = d.side;
        if (d.mode === 'resize'){
          side = clamp(d.side + Math.max(dx, dy), 48, Math.min(d.w, d.h) * 0.62);
          left = d.left + d.side / 2 - side / 2; top = d.top + d.side / 2 - side / 2;
          left = clamp(left, 0, Math.max(0, d.w - side)); top = clamp(top, 0, Math.max(0, d.h - side));
        } else {
          left = clamp(d.left + dx, 0, Math.max(0, d.w - d.side)); top = clamp(d.top + dy, 0, Math.max(0, d.h - d.side));
        }
        P.ktvCov = { x: left / d.w, y: top / d.h, size: side / d.h, manual: true };
        if (!d.raf){
          d.raf = win.requestAnimationFrame(function(){
            d.raf = 0;
            if (P._covD !== d) return;
            applyCoverMode();
          });
        }
      }, false);
      function up(e){
        if (!P._covD) return;
        var d0 = P._covD, was = d0.active;
        if (d0.raf){ try{ win.cancelAnimationFrame(d0.raf); }catch(_e){} d0.raf = 0; }
        if (was) applyCoverMode();
        P._covD = null;
        var wEl = doc.getElementById('mvWin'); if (wEl) wEl.classList.remove('bm24-cov-dragging');
        if (was && P.ktvCov){
          P._covDragEndedAt = Date.now();
          try{ lsSetRaw('bm_ktv_w26_covgeom', JSON.stringify(P.ktvCov)); }catch(_e){}
          try{ if (window.__bmW14K && window.__bmW14K.setCover) window.__bmW14K.setCover({ x: P.ktvCov.x, y: P.ktvCov.y, size: P.ktvCov.size, manual: true }); }catch(e){}
          sendCmd('ktvCoverSet', { x: P.ktvCov.x, y: P.ktvCov.y, size: P.ktvCov.size, manual: true });
          setTimeout(function(){ P._localCovDrag = false; }, 120);
        }
      }
      doc.addEventListener('pointerup', up, false);
      doc.addEventListener('pointercancel', up, false);
      win.addEventListener('blur', function(){ P._covD = null; P._localCovDrag = false; var wEl = doc.getElementById('mvWin'); if (wEl) wEl.classList.remove('bm24-cov-dragging'); });
    }

    function openSheet(tab){
      tab = (tab === 'queue') ? 'order' : (tab || 'order');
      if (['order', 'lyric', 'accomp', 'fx', 'mix', 'look'].indexOf(tab) < 0) tab = 'order';
      P.sheetOpen = true; P.sheetTab = tab;
      var root = viewRoot();
      if (root){
        root.classList.add('bm24-sheet-open');
        var sh = doc.getElementById('bmKtv24Sheet'); if (sh) sh.setAttribute('aria-hidden', 'false');
        root.querySelectorAll('[data-bm24-tab]').forEach(function(b){ setOn(b, b.getAttribute('data-bm24-tab') === tab); b.setAttribute('aria-selected', b.getAttribute('data-bm24-tab') === tab ? 'true' : 'false'); });
        root.querySelectorAll('[data-bm24-pane]').forEach(function(p){ p.classList.toggle('on', p.getAttribute('data-bm24-pane') === tab); });
        root.querySelectorAll('[data-bm24-nav]').forEach(function(b){ setOn(b, b.getAttribute('data-bm24-nav') === tab); });
      }
      if (P._barShowFn) P._barShowFn();
      refreshLists();
      postW({ t: 'w24hello', want: tab });
      if (tab === 'accomp' && (!P.accomp || (!P.accomp.q && !P.accomp.items.length))) sendCmd('accompAutoLoad', {});
      if (tab === 'order' && (!P.plBar || !(P.plBar.options || []).length)) sendCmd('plRefreshOpts', {});
    }
    function closeSheet(){
      P.sheetOpen = false;
      var root = viewRoot();
      if (root){
        root.classList.remove('bm24-sheet-open');
        var sh = doc.getElementById('bmKtv24Sheet'); if (sh) sh.setAttribute('aria-hidden', 'true');
        root.querySelectorAll('[data-bm24-nav]').forEach(function(b){ setOn(b, false); });
      }
      if (P._barScheduleFn) P._barScheduleFn(500);
    }
    function refreshLists(){
      var root = viewRoot(); if (!root) return;
      if (P.sheetOpen){
        renderQueueListDom(root, P.queueItems, P.qIndex, P.qFilter, P.qSig);
        renderSearchListDom(root, P.search, P.orderQuery);
      }
      syncExtendedWidgets(root, curUiState());
      syncDrawerWidgets(root, curUiState());
    }
    function curUiState(){
      var s = P.snap || {};
      return {
        coverMode: P.coverMode, covFollow: P.covFollow, coverShow: P.coverShow,
        bgOn: P.bgOn, bgStyle: P.bgStyle, bgAlpha: P.bgAlpha, stageBg: P.stageBg, stageStyle: P.stageStyle,
        bgStyleOptions: P.bgStyleOptions, stageOptions: P.stageOptions, lyrScale: P.lyrScale, offset: P.offset,
        qvOptions: (s.qvOptions) || [], qaOptions: (s.qaOptions) || [],
        qv: s.qv || 'auto', qa: s.qa || 'auto',
        mixer: P.mixer, speed: P.speed, pitchKeep: P.pitchKeep, reverse: P.reverse, volume: P.volume,
        accPref: s.accPref || 'auto', mvPref: s.mvPref || 'orig',
        lyrMode: P.lyrMode, lyrCy: P.lyrCy, lyrFx: P.lyrFx,
        phonOn: P.phonOn, tradOn: P.tradOn, contrast: P.contrast, fxAuto: P.fxAuto,
        ktvCov: P.ktvCov, accomp: P.accomp, lyricSrc: P.lyricSrc, plBar: P.plBar,
        orderScope: s.orderScope || P.orderScope, orderQuery: P.orderQuery
      };
    }

    function onUiAction(act, val){
      if (act === 'closeSheet'){ closeSheet(); return; }
      if (act === 'lyric'){
        P.lyricOn = !P.lyricOn;
        var root0 = viewRoot(); if (root0) root0.classList.toggle('bm24-lyrics-off', !P.lyricOn);
        syncHeader(); sendCmd('lyric', { on: P.lyricOn });
        return;
      }
      if (act === 'fullscreen'){
        try{ if (!doc.fullscreenElement){ if (doc.documentElement.requestFullscreen) doc.documentElement.requestFullscreen().catch(function(){}); } else if (doc.exitFullscreen) doc.exitFullscreen().catch(function(){}); }catch(e){}
        return;
      }
      if (act === 'retract'){
        sendCmd('retract', {}); postN({ t: 'cmd', cmd: 'dockBack' });
        setTimeout(function(){ try{ win.close(); }catch(e){} }, 140);
        return;
      }
      if (act === 'exitPopKtv' || act === 'exitEmbed'){
        sendCmd('exitKtv', {}); postN({ t: 'bye' });
        setTimeout(function(){ try{ win.close(); }catch(e){} }, 140);
        return;
      }
      if (act === 'barPin'){
        P.barPin = !P.barPin;
        try{ lsSetRaw('bm_ktv_w26_bar_pin', P.barPin ? '1' : '0'); }catch(e){}
        if (P.barPin){ P.barShow = true; if (P._barShowFn) P._barShowFn(); } else if (P._barScheduleFn) P._barScheduleFn(400);
        syncHeader();
        sendCmd('barPin', { on: P.barPin });
        return;
      }
      if (act === 'barPinFromMain'){ return; }
      if (act === 'lyricModeCycle'){
        var order = ['stack', 'lr', 'fill'], ni = (order.indexOf(P.lyrMode) + 1) % order.length;
        P.lyrMode = order[ni];
        applyLyricUiDom(viewRoot(), P);
        sendCmd('lyricUi', { mode: P.lyrMode });
        syncHeader();
        return;
      }
      if (act === 'openAccomp'){ openSheet('accomp'); return; }
      if (act === 'lyricSrc'){ openSheet('lyric'); sendCmd('lyricSrcProbe', {}); return; }
      if (act === 'accomp'){ P.pendingAcc = val.kind; P.pendingAccAt = Date.now(); syncHeader(); }
      if (act === 'coverStyle' && val.val !== 'auto'){
        var r = viewRoot(); if (r) r.setAttribute('data-bm24-opt', val.val);
      }
      sendCmd(act, val);
      setTimeout(refreshLists, 120);
    }

    function applyCoverMode(){
      var disc = doc.getElementById('bm24PopDisc'), box = doc.getElementById('ukCoverBox'), stage = doc.getElementById('stage');
      if (!disc || !box || !stage) return;
      ['plain', 'vinyl', 'cd', 'pulse'].forEach(function(m){ disc.classList.toggle('m-' + m, m === P.coverMode); });
      disc.classList.toggle('spinning', !!(P.snap.playing != null ? P.snap.playing : P.playing));
      box.setAttribute('data-uk-style', P.coverMode);
      var show = P.coverShow !== false;
      var wEl = doc.getElementById('mvWin');
      if (wEl) wEl.classList.toggle('bm24-cov-off', !show);
      stage.classList.toggle('bm24-cov-off', !show);
      var w = stage.clientWidth || win.innerWidth || 1280, h = stage.clientHeight || win.innerHeight || 700;
      var left, top, side;
      if (P.ktvCov && isFinite(Number(P.ktvCov.size))){
        side = clamp(Number(P.ktvCov.size) * h, 48, Math.min(w, h) * 0.62);
        left = clamp(Number(P.ktvCov.x) * w, 0, Math.max(0, w - side));
        top = clamp(Number(P.ktvCov.y) * h, 0, Math.max(0, h - side));
      } else {
        var g = computeCoverGeom(w, h); left = g.left; top = g.top; side = g.w;
      }
      left = Math.round(left); top = Math.round(top); side = Math.round(side);
      box.style.setProperty('display', show ? 'block' : 'none', 'important');
      /* 封面位置/尺寸统一走原生 __bmW14K 几何管线（保留平滑 FLIP 与滑条同步）；仅拖拽中临时跟手 */
      if (P._covD && P._covD.active){
        box.style.setProperty('left', left + 'px', 'important');
        box.style.setProperty('top', top + 'px', 'important');
        box.style.setProperty('width', side + 'px', 'important');
        box.style.setProperty('height', side + 'px', 'important');
      } else {
        try{ if (window.__bmW14K && window.__bmW14K.syncCover) window.__bmW14K.syncCover(); }catch(e){}
      }
      if (!box.querySelector('.bm24-cov-rs')){
        var rs = doc.createElement('div'); rs.className = 'bm24-cov-rs'; rs.title = '拖动调整封面大小'; box.appendChild(rs);
      }
      var root = viewRoot(); if (root) root.style.setProperty('--bm24-cov-bottom', (top + side + 12) + 'px');
    }

    function syncHeader(){
      var s = P.snap || {};
      var title = s.title || (P.native && P.native.title) || '未在播放';
      var upper = s.upper || (P.native && P.native.upper) || '';
      var root = viewRoot();
      setTxt(doc.querySelector('[data-bm24-title]'), title);
      setTxt(doc.querySelector('[data-bm24-sub]'), (upper ? upper + ' · ' : '') + '独立 K 歌舞台（与主窗同源控制）');
      var stg = doc.getElementById('stage'); if (stg) stg.setAttribute('data-stagebg', P.stageBg || 'mvblur');
      var cb = doc.querySelector('[data-bm24-coverbg]');
      var cov = s.cover || (P.native && P.native.cover) || '';
      if (cb){ var cu = String(cov || ''); if (cu.indexOf('//') === 0) cu = 'https:' + cu; var bgCss = cu ? 'url("' + cu.replace(/"/g, '') + '")' : ''; if (cb.style.backgroundImage !== bgCss) cb.style.backgroundImage = bgCss; }
      var ci = doc.getElementById('bm24PopCoverImg'); if (ci && cu){ var cu2 = cu.indexOf('//') === 0 ? 'https:' + cu : cu; if (ci.getAttribute('src') !== cu2) ci.setAttribute('src', cu2); }
      applyCoverMode();
      if (root){
        applyLyricUiDom(root, P);
        root.setAttribute('data-bm24-show-phon', s.phonOn ? '1' : '0');
        root.classList.toggle('bm24-lyrics-off', !P.lyricOn);
      }
      var lb = doc.getElementById('bm24LyricBtn');
      if (lb){ setTxt(lb, P.lyricOn ? '歌词 开' : '歌词 关'); setOn(lb, P.lyricOn); lb.setAttribute('aria-pressed', P.lyricOn ? 'true' : 'false'); }
      var kind = s.accKind || s.accomp || (P.native && P.native.accomp) || 'orig';
      var mapKind = (kind === 'bili_pick') ? 'bili' : kind;
      var busy = !!(s.busy || (P.native && P.native.busy));
      doc.querySelectorAll('[data-bm24-accomp]').forEach(function(b){
        var k = b.getAttribute('data-bm24-accomp');
        setOn(b, k === mapKind && !(P.pendingAcc && Date.now() - P.pendingAccAt < 1500 && k !== P.pendingAcc));
        b.classList.toggle('bm24-busy', busy && !!P.pendingAcc && b.getAttribute('data-bm24-accomp') === P.pendingAcc);
      });
      var as = doc.querySelector('[data-bm24-acc-status]');
      var accName = mapKind === 'bili' ? 'B站伴奏' : (mapKind === 'local' ? '消音伴奏' : '原唱');
      setTxt(as, busy ? (P.pendingAcc === 'bili' ? '正在搜索 B 站原版伴奏…' : '正在准备伴奏…') : ('当前：' + accName));
      doc.querySelectorAll('[data-bm24-speed]').forEach(function(b){ setOn(b, Math.abs(Number(b.getAttribute('data-bm24-speed')) - P.speed) < 0.01); });
      var kp = root && root.querySelector('[data-bm24-act="pitchKeep"]'); if (kp){ setOn(kp, !!P.pitchKeep); setTxt(kp, P.pitchKeep ? '保调' : '变调'); }
      doc.querySelectorAll('[data-bm24-qcount]').forEach(function(b){ setTxt(b, String(s.qLen != null ? s.qLen : P.queueItems.length)); });
      syncDockBarWidgets(doc.getElementById('mvWin'), doc.getElementById('bmKtv24DockBar'), {
        barPin: P.barPin, coverShow: P.coverShow, qLen: (s.qLen != null ? s.qLen : P.queueItems.length),
        playing: (P.playing || s.playing), lyricOn: P.lyricOn, phonOn: s.phonOn, tradOn: P.tradOn,
        accKind: kind, sheetOpen: P.sheetOpen, sheetTab: P.sheetTab
      });
      if (P.sheetOpen) syncExtendedWidgets(root, curUiState());
    }

    function applyW24Snap(m){
      if (!m || m.t !== 'w24snap') return;
      P.snap = m; P.lastSnapAt = Date.now();
      P.coverMode = m.coverMode || 'plain';
      P.coverShow = m.coverShow !== false;
      P.covFollow = m.covFollow !== false;
      P.bgOn = !!m.bgOn; P.bgStyle = m.bgStyle || 'wmp_bars_waves'; P.bgAlpha = Number(m.bgAlpha) || 62;
      P.stageBg = m.stageBg || 'mvblur'; P.stageStyle = m.stageStyle || 'off';
      P.bgStyleOptions = m.bgStyleOptions || P.bgStyleOptions;
      P.stageOptions = m.stageOptions || P.stageOptions;
      P.lyrScale = Number(m.lyrScale) || 1;
      P.speed = Number(m.speed) || 1; P.pitchKeep = m.pitchKeep !== false;
      P.reverse = !!m.reverse;
      P.mixer = m.mixer || P.mixer; P.volume = m.volume != null ? m.volume : P.volume;
      if (m.lyrics && Array.isArray(m.lyrics)) P.lines = m.lyrics;
      if (m.lyr && typeof m.lyr === 'object') P.lyr = m.lyr;   /* W51：主窗 BmLyricCore 唯一 state 派生的 K 歌行内容（文本/注音/译文/进度/侧行） */
      if (m.time != null && (!P.nativeAt || performance.now() - P.nativeAt > 900)){
        P.time = Number(m.time) || 0; P.playing = !!m.playing; if (m.dur) P.dur = Number(m.dur) || P.dur; P.at = performance.now();
      }
      if (m.lyricOn !== undefined) P.lyricOn = !!m.lyricOn;
      if (m.offset != null) P.offset = Number(m.offset) || 0;
      if (m.queueItems) { P.queueItems = m.queueItems; P.qSig = m.qSig || ''; }
      if (m.qIndex != null) P.qIndex = m.qIndex;
      if (m.search && m.search.v !== P.lastSearchV){ P.lastSearchV = m.search.v; P.search = m.search; }
      if (m.ktvCov && !P._localCovDrag) P.ktvCov = m.ktvCov;
      if (m.lyrMode) P.lyrMode = m.lyrMode;
      if (m.lyrCy != null) P.lyrCy = Number(m.lyrCy);
      if (m.lyrFx) P.lyrFx = m.lyrFx;
      if (typeof m.barPin === 'boolean'){ P.barPin = m.barPin; if (P._barApplyFn) P._barApplyFn(); }
      P.tradOn = !!m.tradOn; P.contrast = !!m.contrast;
      if (m.fxAuto) P.fxAuto = m.fxAuto;
      if (m.accomp) P.accomp = m.accomp;
      if (m.lyricSrc) P.lyricSrc = m.lyricSrc;
      if (m.plBar) P.plBar = m.plBar;
      syncHeader();
      if (P.sheetOpen) refreshLists();
    }

    function applyNativeState(m){
      if (!m || m.t !== 'state') return;
      P.native = m;
      P.time = Number(m.time) || 0; P.dur = Number(m.dur) || 0; P.playing = !!m.playing; P.at = performance.now(); P.nativeAt = P.at;
      if (m.subCfg && m.subCfg.offset != null && (!P.snap || m.offset == null)) P.offset = Number(m.subCfg.offset) || 0;
      if (m.lyricChanged && Array.isArray(m.lyrics)) P.lines = m.lyrics;
      syncHeader();
    }

    /* 从主窗口唯一主源复制画面（drawImage 镜像，不建解码器、不建特效实例、不开帧循环） */
    function drawFit(ctx, src, cw, ch, coverFit){
      var sw = src.width || src.videoWidth || 0, sh = src.height || src.videoHeight || 0;
      if (sw < 2 || sh < 2) return false;
      if (!coverFit){ ctx.drawImage(src, 0, 0, sw, sh, 0, 0, cw, ch); return true; }
      var sr = sw / sh, dr = cw / Math.max(1, ch), sx = 0, sy = 0, dw = sw, dh = sh;
      if (sr > dr){ dw = sh * dr; sx = (sw - dw) / 2; } else { dh = sw / dr; sy = (sh - dh) / 2; }
      ctx.drawImage(src, sx, sy, dw, dh, 0, 0, cw, ch);
      return true;
    }
    /* W52-FX-RING：独立窗贴合封面环 —— 与主窗 drawRing/drawStageFx 同一口径：方/圆角方封面画圆角方环、黑胶/CD/律动画圆环；
       环心=封面盒中心，内沿=封面边界外扩 gap。canvas CSS 盒 = 封面盒 170%（left/top:-35%;width/height:170%），与主窗 #coverFx 同口径。 */
    function popRingRadiusFn(half, gap, isCircle, cornerR){
      if (isCircle){ var rc0 = half + gap; var fc = function(){ return rc0; }; fc.maxBase = rc0; return fc; }
      var A = half + gap, R = Math.max(0, Math.min(A, cornerR + gap)), C = A - R;
      var f = function(a){
        if (C <= 0.01) return A;
        var ca = Math.cos(a), sa = Math.sin(a), dx = Math.abs(ca), dy = Math.abs(sa);
        var tv = dx > 1e-6 ? A / dx : 1e9, th = dy > 1e-6 ? A / dy : 1e9;
        var tt = Math.min(tv, th), hit = (tv <= th) ? tt * dy : tt * dx;
        if (hit <= C) return tt;
        var dot = C * (dx + dy);
        return dot + Math.sqrt(Math.max(0, dot * dot - (2 * C * C - R * R)));
      };
      f.maxBase = Math.SQRT2 * C + R;
      return f;
    }
    function drawPopRing(ctx, rs, sideCss, disc, t){
      ctx.clearRect(0, 0, rs, rs);
      var k = rs / Math.max(1, sideCss * 1.7);            /* 画布 px / CSS px（canvas CSS 盒 = 封面盒 170%） */
      var cx = rs * 0.5, cy = rs * 0.5, half = sideCss * 0.5 * k;
      var isC = disc.classList.contains('m-vinyl') || disc.classList.contains('m-cd') || disc.classList.contains('m-pulse');
      var cornerCss = 18;
      try{ var br = parseFloat(getComputedStyle(disc).borderTopLeftRadius); if (isFinite(br)) cornerCss = br; }catch(_e){}
      var rFn = popRingRadiusFn(half, 7 * k, isC, isC ? half : cornerCss * k);
      var maxOut = rs * 0.5 - 2 * k;                     /* 画布内收束：方环四角也不裁出 170% 框 */
      var maxBase = rFn.maxBase || rFn(0);
      var room = Math.max(8 * k, maxOut - maxBase - 4 * k);
      /* W104：独立 KTV 窗环去呼吸 —— 原 pulse/L/amp/外圈半径全是 sin(t) 纯时间函数，
         视频一播就恒速胀缩。改为静态几何 + 只吃主窗 ringBeat() 短促敲击包络，无拍点严格静置。 */
      var _knock = 0;
      try{
        var _op = (win.opener && !win.opener.closed) ? win.opener : null;
        var _bx = _op ? _op.__bmCoverFxW21 : window.__bmCoverFxW21;
        var _rb = (_bx && typeof _bx.ringBeat === 'function') ? _bx.ringBeat() : null;
        if (_rb && _rb.on) _knock = Math.min(1, Math.max(0, _rb.env || 0));
      }catch(_e){}
      var pulse = _knock;
      var L = Math.min((10 + 8 * pulse) * k, Math.max(8 * k, room * 0.55));
      var N = isC ? 96 : 132;
      var grad = ctx.createLinearGradient(cx - half, cy - half, cx + half, cy + half);
      grad.addColorStop(0, '#ff3d8b'); grad.addColorStop(0.5, '#b06bff'); grad.addColorStop(1, '#2fe3ff');
      ctx.save();
      ctx.lineCap = 'round';
      ctx.strokeStyle = grad;
      ctx.lineWidth = Math.max(2, 2.4 * k);
      ctx.beginPath();
      for (var i = 0; i < N; i++){
        var a = (i / N) * Math.PI * 2 - Math.PI / 2;
        var u = i < N / 2 ? i / (N / 2) : (N - i) / (N / 2);
        var amp = (0.55 + 0.45 * Math.abs(Math.sin(u * Math.PI * 3))) * (0.45 + 0.55 * pulse) + 0.25 * pulse; /* W104：去 sin(...+t*1.6) 时间行波 */
        var r0 = rFn(a) + 2 * k, r1 = Math.min(r0 + L * amp, maxOut);
        var ca = Math.cos(a), sa = Math.sin(a);
        ctx.moveTo(cx + ca * r0, cy + sa * r0);
        ctx.lineTo(cx + ca * r1, cy + sa * r1);
      }
      ctx.stroke();
      ctx.globalAlpha = 0.5;
      ctx.lineWidth = Math.max(1.2, 1.6 * k);
      ctx.beginPath();
      for (var j = 0; j <= 180; j++){
        var a2 = (j / 180) * Math.PI * 2;
        var rr = Math.min(rFn(a2) + L * 1.6 + 3 * k, maxOut);
        var x2 = cx + Math.cos(a2) * rr, y2 = cy + Math.sin(a2) * rr;
        if (!j) ctx.moveTo(x2, y2); else ctx.lineTo(x2, y2);
      }
      ctx.closePath(); ctx.stroke();
      ctx.restore();
    }
    function mirrorPixels(){
      var od = null;
      try{ od = (win.opener && !win.opener.closed) ? win.opener.document : null; }catch(e){ od = null; }
      var stg = doc.getElementById('stage'); if (!stg) return;
      var cw = Math.min(1280, Math.max(2, stg.clientWidth || win.innerWidth || 960));
      var chh = Math.min(800, Math.max(2, stg.clientHeight || 600));
      function fitCanvas(id, w0, h0){
        var cv = doc.getElementById(id); if (!cv) return null;
        var w = w0 || cw, h = h0 || chh;
        if (cv.width !== w || cv.height !== h){ cv.width = w; cv.height = h; cv.__empty = false; }
        return cv;
      }
      /* mvblur 下视频镜像画布会被 CSS blur(24px) 整屏模糊：镜像到 ≤480px 低分辨率画布再由合成器放大，
         去掉每次重绘都要整屏重模糊的大头像素成本（画面本来就是模糊背景，观感一致） */
      var vw = cw, vh = chh;
      if (P.stageBg === 'mvblur'){ var vsc = Math.min(1, 480 / Math.max(cw, chh)); vw = Math.max(2, Math.round(cw * vsc)); vh = Math.max(2, Math.round(chh * vsc)); }
      var vc = fitCanvas('bm24PopVideoCv', vw, vh);
      if (vc){
        var ctx = vc.getContext('2d');
        var vcw = vc.width, vch = vc.height;
        if (P.stageBg === 'solid'){ if (!vc.__empty){ ctx.clearRect(0, 0, vcw, vch); vc.__empty = true; } }
        else if (od){
          try{
            var v = od.getElementById('mvVideo');
            ctx.clearRect(0, 0, vcw, vch);
            if (v && v.readyState >= 2 && v.videoWidth > 0){ drawFit(ctx, v, vcw, vch, true); vc.__empty = false; P.mirrorFrames++; }
            else vc.__empty = true;
          }catch(e){}
        }
      }
      var bus = null, bs = null, masterBg = null, masterRing = null;
      try{
        if (win.opener && !win.opener.closed){ bus = win.opener.__bmRenderBus; if (bus){ bs = bus.getState(); masterBg = bus.getMaster('bg'); masterRing = bus.getMaster('ring'); } }
      }catch(e){}
      var bc = fitCanvas('bm24PopBgCv');
      if (bc){
        var bctx = bc.getContext('2d');
        var bgOk = !!(bs && bs.bgActive && masterBg);
        if (bgOk){
          try{
            bctx.clearRect(0, 0, cw, chh);
            bctx.save(); bctx.globalAlpha = 1; drawFit(bctx, masterBg, cw, chh, false); bctx.restore();
            bc.__empty = false; P.mirrorFrames++;
          }catch(e){}
        } else if (!bc.__empty){ bctx.clearRect(0, 0, cw, chh); bc.__empty = true; }
      }
      var rc = doc.getElementById('bm24PopRingCv');
      if (rc){
        /* W52-FX-RING：独立窗环本地按本窗封面盒真实几何/形态绘制（不再镜像主窗整幅环帧 → 半径/形状与本窗封面严格对齐）。 */
        var rOk = !!(bs && bs.ringActive);
        var rBoxEl = doc.getElementById('ukCoverBox'), rDiscEl = doc.getElementById('bm24PopDisc');
        if (!rOk || P.coverShow === false || !rBoxEl || !rDiscEl){
          if (!rc.__empty){ var rctx0 = rc.getContext('2d'); if (rctx0) rctx0.clearRect(0, 0, rc.width, rc.height); rc.__empty = true; }
        } else {
          var sideCss = rBoxEl.clientWidth || rDiscEl.clientWidth || 160;
          /* 32px 量化：拖拽缩放封面时不再逐像素重建画布缓冲（CSS 等比拉伸吸收 ≤3% 重采样） */
          var rs = Math.max(96, Math.min(1024, Math.round((sideCss * 1.7) / 32) * 32));
          if (rc.width !== rs || rc.height !== rs){ rc.width = rs; rc.height = rs; }
          var rctx = rc.getContext('2d');
          if (rctx){
            try{
              var rT = (Number(P.time) || 0) + ((P.playing || (P.snap && P.snap.playing)) ? (performance.now() - (P.at || performance.now())) / 1000 : 0);
              drawPopRing(rctx, rs, sideCss, rDiscEl, rT);
              rc.__empty = false; P.mirrorFrames++;
            }catch(e){}
          }
        }
      }
    }

    function tick(){
      try{
        var t = P.time + (P.playing ? (performance.now() - P.at) / 1000 : 0);
        if (P.dur > 0 && t > P.dur) t = P.dur;
        var root = viewRoot();
        /* W51 统一歌词服务：独立窗只渲染主窗推送的 core 快照（P.lyr / P.lines），不再自算索引/译文/繁简 */
        var _lsv = window.__bmLyricService;
        if (_lsv && typeof _lsv.paintPop === 'function') _lsv.paintPop(root, P, t);
        else renderLyricView(root, P.lines, t, P.offset, null, P.lyricOn);
        var tc = doc.getElementById('kv14CurT'), td = doc.getElementById('kv14DurT'), tf = doc.getElementById('kv14ProgFill');
        setTxt(tc, fmtT(t)); setTxt(td, fmtT(P.dur));
        if (tf) tf.style.width = (P.dur > 0 ? clamp(t / P.dur, 0, 1) * 100 : 0).toFixed(2) + '%';
        var ip = doc.querySelector('[data-bm24-playicon]'); if (ip) setTxt(ip, (P.playing || P.snap.playing) ? '❚❚' : '▶');
        mirrorPixels();
        P.tickN++;
        if (P.tickN % 9 === 0){
          postN({ t: 'ping' });
          postW({ t: 'w24ping' });
          if (Date.now() - P.lastSnapAt > 2500) postW({ t: 'w24hello' });
        }
        if (P.pendingAcc && Date.now() - P.pendingAccAt > 2500) P.pendingAcc = '';
      }catch(e){ logE(e); }
    }

    function byeOnce(){
      if (P.sentBye) return; P.sentBye = true;
      try{ postN({ t: 'bye' }); }catch(e){}
      try{ postW({ t: 'w24bye' }); }catch(e){}
    }

    try{ buildDom(); }catch(e){ logE(e); }
    if (chn) chn.onmessage = function(e){ var d = e && e.data; if (d && d.t === 'state') applyNativeState(d); };
    if (ch) ch.onmessage = function(e){ var d = e && e.data; if (d && d.t === 'w24snap') applyW24Snap(d); };
    try{ win.addEventListener('beforeunload', byeOnce); }catch(e){}
    try{ win.addEventListener('pagehide', byeOnce); }catch(e){}
    P.timer = win.setInterval(tick, 90);
    postW({ t: 'w24hello' });
    postN({ t: 'hello' });
    setTimeout(function(){ postW({ t: 'w24hello' }); postN({ t: 'hello' }); }, 280);

    win.__bmKtvW24Pop = {
      mode: 'pop', version: VERSION, bootedOk: true, errors: ERR,
      openSheet: openSheet, closeSheet: closeSheet,
      setLyric: function(on){ P.lyricOn = !!on; sendCmd('lyric', { on: !!on }); syncHeader(); },
      state: function(){
        return {
          mode: 'pop', bootedOk: P.bootedOk, lyricOn: P.lyricOn, sheetOpen: P.sheetOpen, sheetTab: P.sheetTab,
          audioElements: doc.querySelectorAll('audio').length, videoElements: doc.querySelectorAll('video').length,
          linesCount: P.lines.length, playing: !!(P.playing || P.snap.playing), title: (P.snap && P.snap.title) || '',
          mirrorFrames: P.mirrorFrames, timerCount: P.timer ? 1 : 0, snapsAt: P.lastSnapAt, coverMode: P.coverMode,
          barPin: P.barPin, lyrMode: P.lyrMode, errors: ERR.slice()
        };
      }
    };
    win.__bmKtvW24PopInit = true;
    win.__bmKtvW24 = win.__bmKtvW24Pop;
    P.bootedOk = true;
    tick();
  }

  if (isPopContext()){
    if (document.readyState === 'loading' && !document.body) document.addEventListener('DOMContentLoaded', function(){ bootPopRuntime(window, document); }, { once: true });
    else bootPopRuntime(window, document);
    return;
  }

  /* ======================= 主窗口补丁 ======================= */
  if (window.__bmKtvW24) return;
  window.__bmKtvW24Init = true;

  var ERRORS = [];
  function logErr(e){ try{ ERRORS.push(String((e && e.stack) || e).slice(0, 300)); if (ERRORS.length > 30) ERRORS.shift(); }catch(_){} }
  function $(id){ return document.getElementById(id); }
  function qsa(s, r){ return Array.prototype.slice.call((r || document).querySelectorAll(s)); }

  var S = {
    active: false, lyricOn: readLyricPref(), coverShow: true, covFollow: true, lyrScale: 1,
    sheetOpen: false, sheetTab: 'order',
    lastTrackKey: '', coverPrev: null, coverGeomSig: '', uBgPrev: null,
    glMoved: false, glPrevStyle: null, glOrigParent: null,
    bgSlotReg: false, bgSlotEl: null,
    popWinRef: null, popHelloAt: 0, popPushT: 0, lastPopPushAt: 0,
    lastQSigSent: '', lastSearchSentV: -1, lastSnapUiSig: '',
    searchState: { v: 1, q: '', scope: 'local', busy: false, items: [] },
    orderQuery: '', orderScope: 'local', qFilter: '', lastSearchInputAt: 0,
    routeDirty: true, lastRouteAt: 0, lastRouteSig: '', suppressUntil: 0,
    accAsked: '', accAskedAt: 0, pitchKeepFallback: true,
    mainTimer: 0, observer: null, fsObserver: null, syncT: 0, switchingUntil: 0,
    bgManualOn: false, bgPriorityManual: false, stageManualGl: false,
    openHooked: false, closedExplicitAt: 0, startedAt: Date.now(),
    ktvCov: { manual: false, x: 0.4, y: 0.09, size: 0.18 },
    _covDrag: null, covSuppressClickUntil: 0, speedOver3: 0, speedUi: 1,
    barShow: true, barPin: false, barHover: false, barTimer: 0,
    lyrMode: 'stack', lyrCy: 56, lyrFx: 'fade',
    accompState: { v: 1, q: '', busy: false, error: '', items: [] },
    lyricSrcState: { v: 1, q: '', qUsed: '', busy: false, error: '', plats: ['netease', 'kugou', 'kuwo', 'migu', 'bilibili', 'lrclib'], sources: [], curSource: '', cands: [], candsSrc: '', candsV: 0 },
    plBar: { sel: '', kind: '', options: [], items: [], status: '', busy: false, v: 1 }
  };

  function M(){ try{ return window.__bmMain || null; }catch(e){ return null; } }
  function curKeySafe(){
    try{ if (typeof curKey !== 'undefined' && curKey) return String(curKey); }catch(e){}
    try{ var m = M(); return m && m.curKey ? String(m.curKey) : ''; }catch(e){ return ''; }
  }
  function nativeKtvOpen(){
    try{
      if (typeof mvOpen !== 'undefined' && typeof mvKtv !== 'undefined') return !!(mvOpen && mvKtv);
    }catch(e){}
    var w = $('mvWin'), b = $('btnMvKtv');
    return !!(w && !w.classList.contains('hidden') && b && String(b.textContent || '').trim() === 'MV');
  }
  function audioEl(){ return $('audio'); }
  function readStageBg(){
    var s = $('fxBgModeSel'); var v = s ? String(s.value || '') : '';
    if (v === 'mv' || v === 'mvblur' || v === 'solid') return v;
    try{ var l = JSON.parse(lsGetRaw('bm_layers_fx') || 'null'); if (l && l.mvOn === false) return 'solid'; if (l && l.mvMode === 'mv') return 'mv'; }catch(e){}
    return 'mvblur';
  }
  function bgOptions(){
    var out = [], sel = $('fxBgArtSel');
    if (sel) Array.prototype.forEach.call(sel.options || [], function(o){
      var v = String(o.value || '');
      if (!v || v === 'off' || v === 'auto_mix' || RING_DUP[v]) return;
      out.push({ v: v, t: o.textContent || v });
    });
    if (!out.length) out = [{ v:'wmp_bars_waves', t:'条形波形 · 经典均衡柱' }, { v:'wmp_mystify', t:'魔幻水母 · 霓虹多边形' }, { v:'wmp_aurora', t:'极光丝带 · 3D 扭转' }];
    return out;
  }
  function stageOptions(){
    var out = [{ v:'off', t:'关闭舞台 / 外圈特效' }], seen = { off: 1 };
    var w18 = $('bmW18FxBody') && $('bmW18FxBody').querySelector('select[data-w18-f="stage"]');
    if (w18 && w18.options && w18.options.length){
      Array.prototype.forEach.call(w18.options, function(o){
        var v = String(o.value || ''); if (!v || seen[v]) return; seen[v] = 1;
        out.push({ v: v, t: o.textContent || v });
      });
      return out;
    }
    var gs = $('glVizSel'), rs = $('fxStageArtSel');
    if (gs) Array.prototype.forEach.call(gs.options || [], function(o){ var v = String(o.value || ''); if (!v || seen[v] || v === 'auto') return; if (!/^gl_/.test(v) && v !== 'off') return; seen[v] = 1; out.push({ v: v, t: o.textContent || v }); });
    if (rs) Array.prototype.forEach.call(rs.options || [], function(o){ var v = String(o.value || ''); if (!v || seen[v]) return; seen[v] = 1; out.push({ v: v, t: o.textContent || v }); });
    return out;
  }
  function selectBrief(sel){
    var out = [];
    if (!sel || !sel.options) return out;
    Array.prototype.forEach.call(sel.options, function(o){ out.push({ v: String(o.value), t: o.textContent || o.value }); });
    return out.slice(0, 60);
  }
  function fxEffective(){
    var eff = { bgOn: false, bgStyle: 'wmp_bars_waves', bgAlpha: 62, stage: 'off', coverStyle: 'plain', coverShow: true, stageBg: readStageBg() };
    try{
      var api = window.__bmFxCtlW18;
      if (api && api._booted && api.state){
        var st = api.state();
        if (st && st.effective){
          var e = st.effective;
          if (typeof e.bgOn === 'boolean') eff.bgOn = e.bgOn;
          if (e.bgStyle) eff.bgStyle = String(e.bgStyle);
          if (e.bgAlpha != null) eff.bgAlpha = Number(e.bgAlpha);
          if (e.stage != null) eff.stage = String(e.stage);
          if (e.coverStyle) eff.coverStyle = String(e.coverStyle);
          if (typeof e.coverShow === 'boolean') eff.coverShow = e.coverShow;
          if (e.stageBg) eff.stageBg = String(e.stageBg);
        }
      }
    }catch(e){}
    // 与真实图层下拉 / localStorage 校准（W18 DOM 缓存滞后时以当前控件为准）
    try{
      var l = JSON.parse(lsGetRaw('bm_layers_fx') || 'null') || {};
      var bgs = $('fxBgArtSel'), bgt = document.querySelector('#fxsArtBar [data-fxtg="bgFxOn"]');
      if (bgs && bgs.value && bgs.value !== 'off') eff.bgStyle = String(bgs.value);
      else if (l.bgFxStyle) eff.bgStyle = String(l.bgFxStyle);
      if (bgt && bgt.classList) eff.bgOn = bgt.classList.contains('on');
      else if (typeof l.bgFxOn === 'boolean') eff.bgOn = l.bgFxOn;
      if (l.bgFxAlpha != null) eff.bgAlpha = Number(l.bgFxAlpha);
      var stgSel = $('fxStageArtSel'), w2 = window.__bmW2Fx && window.__bmW2Fx.getState ? window.__bmW2Fx.getState() : null;
      if (w2 && w2.mode === 'gl' && w2.style && w2.style !== 'off') eff.stage = String(w2.style);
      else if (stgSel && stgSel.value && (!w2 || w2.mode !== 'gl')) eff.stage = String(stgSel.value);
      else if (l.ringOn === false) eff.stage = 'off';
      eff.stageBg = readStageBg();
    }catch(e){}
    return eff;
  }
  function accKind(){
    try{
      var b = $('btnKtvVocal'), s = b ? String(b.textContent || '') : '';
      if (s.indexOf('自选') >= 0) return 'bili_pick';
      if (s.indexOf('B站') >= 0) return 'bili';
      if (s.indexOf('消音') >= 0) return 'local';
      if (s.indexOf('原唱') >= 0) return 'orig';
    }catch(e){}
    return 'orig';
  }

  /* 主脚本在 IIFE 闭包内：applyMainLayers/applyFxLayers 不挂 window，通过既有 __bmLyrBridge.pmSetVisual 桥触发其原函数 */
  function applyLayersBothBridge(){
    try{
      var B = window.__bmLyrBridge;
      if (B && typeof B.pmSetVisual === 'function'){
        var l = JSON.parse(lsGetRaw('bm_layers_fx') || 'null') || {};
        var mvOn = l.mvOn !== false, mvMode = l.mvMode || 'mvblur';
        B.pmSetVisual({ mainMv: mvOn, fxMv: mvOn, blur: mvMode === 'mvblur' });
        return true;
      }
    }catch(e){ logErr(e); }
    return false;
  }

  /* 队列操作：借助 #queueList 原生 data-qact 事件委托调用闭包内 hpQueueRowAction（上移/下移/插播/删除原函数） */
  function queueRowActionBridge(act, i){
    try{
      if (typeof window.hpQueueRowAction === 'function'){ window.hpQueueRowAction(act, i); return true; }
    }catch(e){ logErr(e); }
    var ql = $('queueList');
    if (!ql) return false;
    var h = $('bm24QProxy');
    if (!h || h.parentNode !== ql){
      h = document.createElement('div');
      h.id = 'bm24QProxy'; h.style.display = 'none';
      ql.appendChild(h);
    }
    var b = h.querySelector('button[data-qact]');
    if (!b){ b = document.createElement('button'); b.type = 'button'; h.appendChild(b); }
    b.setAttribute('data-qact', String(act || 'up'));
    b.setAttribute('data-qi', String(i));
    b.click();
    return true;
  }

  function nativePopByeBridge(){
    try{
      if (typeof BroadcastChannel === 'undefined') return;
      var ch = new BroadcastChannel(CH_NATIVE);
      ch.postMessage({ t: 'bye' });
      setTimeout(function(){ try{ ch.close(); }catch(e){} }, 150);
    }catch(e){}
  }
  function isBusyAcc(){ try{ if (window.__instPendingKind) return true; if (typeof instBusy !== 'undefined') return !!instBusy; }catch(e){} return false; }

  function mixerSnapshot(){
    var pop = $('mixerPop'), out = { preset: 'off', bands: [0,0,0,0,0,0,0,0,0,0], pre: 0, comp: true };
    if (!pop) return out;
    try{
      var on = pop.querySelector('.mxr-preset.on[data-pid]');
      if (on) out.preset = on.getAttribute('data-pid') || 'off';
      for (var i = 0; i < 10; i++){ var inp = pop.querySelector('input[data-bi="' + i + '"]'); out.bands[i] = inp ? Number(inp.value) : 0; }
      var pre = $('mxrPre'); if (pre) out.pre = Number(pre.value) || 0;
      var cp = $('mxrComp'); if (cp) out.comp = !!cp.checked;
    }catch(e){}
    return out;
  }

  function buildW18Ctl(kind, val){
    var body = $('bmW18FxBody');
    if (!body || !window.__bmFxCtlW18 || !window.__bmFxCtlW18._booted) return false;
    if (kind === 'bgOnClick'){
      var b = body.querySelector('[data-w18-f="bgOn"][data-v="' + (val ? '1' : '0') + '"]');
      if (b){ b.click(); return true; }
      return false;
    }
    if (kind === 'set'){
      var els = qsa('[data-w18-f="' + val.f + '"]', body);
      var el = null;
      for (var i = 0; i < els.length; i++){ if (els[i].tagName === 'INPUT' || els[i].tagName === 'SELECT'){ el = els[i]; break; } }
      if (!el) return false;
      el.value = String(val.value);
      if (el.tagName === 'INPUT') el.dispatchEvent(new Event('input', { bubbles: true }));
      el.dispatchEvent(new Event('change', { bubbles: true }));
      return true;
    }
    return false;
  }

  function isGlStyle(v){ v = String(v || ''); return v.indexOf('gl_') === 0 || (window.bmGlViz && window.bmGlViz.STYLES && window.bmGlViz.STYLES.indexOf(v) >= 0); }
  function fsStageOn(){ var st = $('fxStage'); return !!(st && st.classList.contains('on')); }

  /* 解除 W2 对 2D 背景画布的压制（走原 #fxBgArtSel change 管线，非环形去重款才清） */
  function clearW2BgSuppression(style){
    style = String(style || 'wmp_bars_waves');
    if (RING_DUP[style]) return false;
    var st = $('fxStage'), w2 = window.__bmW2Fx && window.__bmW2Fx.getState ? window.__bmW2Fx.getState() : null;
    var need = (st && st.classList.contains('w2-hide-bg2d')) || (w2 && w2.suppressBg);
    var sel = $('fxBgArtSel');
    if (need && sel){
      try{
        if (sel.value !== style) sel.value = style;
        sel.dispatchEvent(new Event('change', { bubbles: true }));
      }catch(e){}
    }
    // 若仍有残留类（非环形去重款、背景开启时）同步摘掉，避免 W21 opacity:0!important 隐藏
    if (st && st.classList.contains('w2-hide-bg2d') && (!w2 || !w2.suppressBg)) st.classList.remove('w2-hide-bg2d');
    return true;
  }

  /* 统一主源路由：只移动既有主画布宿主 + 调既有图层函数，绝不新建渲染器 */
  function routeUnifiedMasters(force){
    var now = Date.now();
    if (!force && now - S.lastRouteAt < 420) return false;
    S.lastRouteAt = now; S.routeDirty = false;
    var acted = false;
    var eff = fxEffective();
    var stgOn = fsStageOn();
    var gl = window.bmGlViz || null, gs = null;
    try{ gs = gl && gl.getState ? gl.getState() : null; }catch(e){}
    var w2 = window.__bmW2Fx || null, w2s = null;
    try{ w2s = w2 && w2.getState ? w2.getState() : null; }catch(e){}

    // 规则 1：非 GL 舞台款且统一背景特效开启 → 背景特效作为唯一背景主源，关掉旧 KTV 自动拉起的 GL
    if (eff.bgOn && !isGlStyle(eff.stage) && gs && gs.active){
      try{
        acted = true;
        if (gl.setHostOverride) gl.setHostOverride(false);
        var nonGlTarget = (!isGlStyle(eff.stage) && eff.stage) ? eff.stage : 'off';
        if (w2 && w2s && w2s.mode === 'gl' && w2.select){ w2.select(nonGlTarget); }
        else if (gl.setStyle){ gl.setStyle('off', true); }
        gs = gl.getState ? gl.getState() : gs;
      }catch(e){ logErr(e); }
    }

    // 规则 2：W2 保存了 GL 舞台款但 GL 未激活（例如关 KTV 后宿主丢失）→ 经 W2 官方 select 恢复
    var wantGl = isGlStyle(eff.stage) && !(eff.bgOn && S.bgManualOn && !S.stageManualGl);
    if (wantGl && gs && (!gs.active || (w2s && w2s.mode !== 'gl' && S.stageManualGl))){
      try{ acted = true; if (w2 && w2.select && (!w2s || w2s.style !== eff.stage || w2s.mode !== 'gl')) w2.select(eff.stage); else if (gl.setStyle) gl.setStyle(eff.stage, true); }catch(e){}
    }

    // 规则 3：放置唯一 GL 画布到当前可见舞台宿主（修复 GL 画布困在隐藏 #mvWin / #mvBody 导致全屏无特效）
    var gc = $('bmGlVizCanvas');
    try{ gs = gl && gl.getState ? gl.getState() : gs; }catch(e){}
    if (gc && gs && gs.active && gs.style !== 'off'){
      var targetHost = stgOn ? $('fxStage') : (S.active && !detachedHide() ? $('mvBody') : document.body);
      if (targetHost && gc.parentNode !== targetHost){
        acted = true;
        if (!S.glMoved){ S.glPrevStyle = gc.getAttribute('style'); S.glOrigParent = gc.parentNode; S.glMoved = true; }
        try{ targetHost.appendChild(gc); }catch(e){}
      }
      if (targetHost){
        if (targetHost.id === 'mvBody'){
          if (gc.style.getPropertyValue('opacity') !== '0.9') gc.style.setProperty('opacity', eff.bgOn ? '0.72' : '0.92');
          gc.style.setProperty('display', 'block');
        } else {
          if (gc.getAttribute('data-w24-glstyle') !== '1'){ gc.setAttribute('data-w24-glstyle', '1'); }
          gc.style.position = 'absolute'; gc.style.left = '0'; gc.style.top = '0';
          gc.style.width = '100%'; gc.style.height = '100%';
          gc.style.zIndex = targetHost.id === 'fxStage' ? '2' : '1';
          gc.style.display = 'block'; gc.style.pointerEvents = 'none';
          if (targetHost.id !== 'fxStage'){ gc.style.position = 'fixed'; gc.style.width = '100vw'; gc.style.height = '100vh'; }
        }
        var fst = $('fxStage'); if (fst && fst.classList.contains('w2-hide-gl') && stgOn) fst.classList.remove('w2-hide-gl');
      }
    }

    // 规则 4：2D 背景特效在主窗/全屏同时生效（同步 body.bg-fx 供 W16-R homeBgOn 判定 + 清 W2 suppressBg）
    var bgActive2D = !!(eff.bgOn && !(gs && gs.active));
    var bgSig = [eff.bgOn, eff.bgStyle, eff.bgAlpha, stgOn, bgActive2D, document.body.classList.contains('bg-fx'), w2s ? w2s.suppressBg : '', $('fxStage') ? $('fxStage').classList.contains('w2-hide-bg2d') : ''].join('|');
    if (eff.bgOn && (!S._lastBodyBgSig || S._lastBodyBgSig !== bgSig)){
      acted = true;
      S._lastBodyBgSig = bgSig;
      applyLayersBothBridge();
      clearW2BgSuppression(eff.bgStyle);
    } else if (!eff.bgOn && S._lastBodyBgSig !== 'off'){
      S._lastBodyBgSig = 'off';
      applyLayersBothBridge();
      acted = true;
    }
    // KTV 内部背景槽：若 GL 画布本身已在 #mvBody 直接显示为主画布，则隐藏镜像槽避免重复拷贝
    var slot = S.bgSlotEl;
    if (slot){
      var directGlInBody = !!(gc && gs && gs.active && gc.parentNode === $('mvBody') && !stgOn);
      var wantVis = directGlInBody ? 'hidden' : 'visible';
      if (slot.style.visibility !== wantVis) slot.style.visibility = wantVis;
    }
    if (acted || force){ try{ if (window.__bmRenderBus && window.__bmRenderBus.refresh) window.__bmRenderBus.refresh(); }catch(e){} }
    return acted;
  }

  function detachedHide(){ var w = $('mvWin'); return !!(w && w.classList.contains('ktv-detached-hide')); }

  function ensureKtvStageDom(){
    var win = $('mvWin'), body = $('mvBody'); if (!win || !body) return null;
    var root = $('bmKtv24Root');
    if (!root || !root.isConnected){
      var tmp = document.createElement('div'); tmp.innerHTML = componentHtml('embed');
      root = tmp.firstChild;
      body.appendChild(root);
      bindRootMain(root);
    }
    if (root.parentNode !== body) body.appendChild(root);
    /* 确保底栏与热区挂在 #kv14Dock / #mvWin 内，并与共享 ctx 绑定 */
    var kd = $('kv14Dock');
    if (kd){
      if (kd.parentNode !== win){ try{ win.insertBefore(kd, $('mvResize') || null); }catch(e){} }
      var bar = ensureDockBar(kd);
      if (bar && !bar.__bm24Bound && S._mainSharedCtx) bindSharedEvents(bar, S._mainSharedCtx);
      installBarAutoHide(win, kd, S, {});
    }
    ensureBarHot(win);
    bindKtvCovGestures(win);
    if (S.active){
      if (!S.bgSlotEl || !S.bgSlotEl.isConnected){
        var cv = document.createElement('canvas');
        cv.id = 'bmKtv24BgSlot'; cv.className = 'bm24-bg-slot'; cv.setAttribute('aria-hidden', 'true');
        body.insertBefore(cv, body.firstChild);
        S.bgSlotEl = cv;
      }
      if (!S.bgSlotReg && window.__bmRenderBus && window.__bmRenderBus.registerSlot){
        try{ S._slotUnreg = window.__bmRenderBus.registerSlot('bg', S.bgSlotEl); S.bgSlotReg = true; }catch(e){}
      }
    }
    return root;
  }

  function setImpK(el, prop, val){
    if (!el || !el.style) return;
    try{ if (el.style.getPropertyValue(prop) !== val || el.style.getPropertyPriority(prop) !== 'important') el.style.setProperty(prop, val, 'important'); }catch(e){}
  }

  function applyKtvCovBoxDom(left, top, side){
    var cb = $('ukCoverBox'); if (!cb) return;
    var L = Math.round(left), T = Math.round(top), SD = Math.round(side);
    setImpK(cb, 'display', 'block');
    setImpK(cb, 'left', L + 'px');
    setImpK(cb, 'top', T + 'px');
    setImpK(cb, 'width', SD + 'px');
    setImpK(cb, 'height', SD + 'px');
    setImpK(cb, 'transform', 'none');
    setImpK(cb, 'translate', 'none');
    setImpK(cb, 'scale', '1');
    if (!cb.__bm24Rs || !cb.__bm24Rs.isConnected){
      var rs = cb.querySelector('.bm24-cov-rs');
      if (!rs){ rs = document.createElement('div'); rs.className = 'bm24-cov-rs'; rs.title = '拖动调整封面大小'; cb.appendChild(rs); }
      cb.__bm24Rs = rs;
    }
    /* 同步 W16-P FLIP 布局缓存：直接写本次几何，不再在指针/帧回调里读 offset* 触发强制同步布局 */
    try{ cb.__bm16LastRect = { x: L, y: T, w: SD, h: SD }; }catch(e){}
  }

  function computeKtvCovBox(){
    var body = $('mvBody'); if (!body) return null;
    var w = body.clientWidth || window.innerWidth || 1280, h = body.clientHeight || Math.max(420, (window.innerHeight || 800) - 86);
    var kc = S.ktvCov || {};
    if (!kc.manual || kc.x == null){
      var g = computeCoverGeom(w, h);
      return { w: w, h: h, left: g.left, top: g.top, side: g.w, x: g.x, y: g.y, size: g.size, manual: false };
    }
    var side = clamp(Number(kc.size) * h, 48, Math.min(w, h) * 0.62);
    var left = clamp(Number(kc.x) * w, 0, Math.max(0, w - side));
    var top = clamp(Number(kc.y) * h, 0, Math.max(0, h - side));
    return { w: w, h: h, left: left, top: top, side: side, x: left / w, y: top / h, size: side / h, manual: true };
  }

  function pushCovToW14K(geom){
    if (!geom) return;
    try{
      /* show 恒传 true：保持核心 U.showCover=true 不动点，避免 W14K syncCoreCover 反复点击 #ukCoverBtn 造成闪烁 */
      if (window.__bmW14K && window.__bmW14K.setCover) window.__bmW14K.setCover({ manual: true, show: true, x: geom.x, y: geom.y, size: geom.size });
    }catch(e){}
  }

  function applyCoverLayout(force){
    /* 封面拖拽中：几何以拖拽帧（applyKtvCovBoxDom）为准，跳过 350ms 巡检回写旧几何造成回弹/二次 FLIP */
    if (S._covDrag && S._covDrag.active) return;
    /* 单一事实源：原生 __bmW14K 的 S.cover 才是封面几何权威；被动布局刷新只读不写，绝不把 W24 缓存旧值推回去触发二次 FLIP 回弹 */
    var k = window.__bmW14K || null;
    if (k && k.getCover){
      var gc = k.getCover();
      if (gc && isFinite(Number(gc.size))){
        S.ktvCov = { manual: !!gc.manual, x: gc.x, y: gc.y, size: gc.size };
      }
      try{ if (k.syncCover) k.syncCover(); }catch(e){}
      var geom = computeKtvCovBox();
      if (geom){
        var root = $('bmKtv24Root');
        if (root) root.style.setProperty('--bm24-cov-bottom', Math.round(geom.top + geom.side + 12) + 'px');
        S.coverGeomSig = [S.ktvCov.manual ? 1 : 0, Math.round(geom.left), Math.round(geom.top), Math.round(geom.side), S.coverShow ? 1 : 0].join('|');
      }
    }
    var winEl = $('mvWin');
    if (winEl) winEl.classList.toggle('bm24-cov-off', S.coverShow === false);
  }

  function saveKtvCov(){
    try{ lsSetRaw('bm_ktv_w26_covgeom', JSON.stringify(S.ktvCov)); }catch(e){}
  }

  function bindKtvCovGestures(win){
    if (!win || win.__bm24CovDragBound) return;
    win.__bm24CovDragBound = true;
    win.addEventListener('pointerdown', function(e){
      try{
        if (!S.active || !mobileEnabled()) return;
        if (e.button != null && e.button !== 0) return;
        if (S.coverShow === false) return;
        var box = e.target && e.target.closest ? e.target.closest('#ukCoverBox') : null;
        if (!box) return;
        if (e.target.closest('button, input, select, .bm24-root, #bmKtv24DockBar')) return;
        var geom = computeKtvCovBox(); if (!geom) return;
        S._covDrag = { mode: (e.target.closest('.bm24-cov-rs') ? 'resize' : 'move'), pid: (e.pointerId != null ? e.pointerId : 1), sx: e.clientX, sy: e.clientY, left: geom.left, top: geom.top, side: geom.side, w: geom.w, h: geom.h, active: false, lastSet: 0 };
      }catch(err){}
    }, true);
    document.addEventListener('pointermove', function(e){
      var d = S._covDrag; if (!d) return;
      try{
        if (e.pointerId != null && e.pointerId !== d.pid) return;
        var dx = e.clientX - d.sx, dy = e.clientY - d.sy;
        if (!d.active){
          if (dx * dx + dy * dy < 36) return;
          d.active = true;
          S.ktvCov.manual = true;
          if (win) win.classList.add('bm24-cov-dragging');
          try{ var uw = $('bm16UkCoverWrap'); if (uw && uw.getAnimations) uw.getAnimations().forEach(function(a){ try{ a.cancel(); }catch(_c){} }); }catch(_a){}
        }
        var left = d.left, top = d.top, side = d.side;
        if (d.mode === 'resize'){
          side = clamp(d.side + Math.max(dx, dy), 48, Math.min(d.w, d.h) * 0.62);
          left = d.left + d.side / 2 - side / 2; top = d.top + d.side / 2 - side / 2;
          left = clamp(left, 0, Math.max(0, d.w - side)); top = clamp(top, 0, Math.max(0, d.h - side));
        } else {
          left = clamp(d.left + dx, 0, Math.max(0, d.w - d.side)); top = clamp(d.top + dy, 0, Math.max(0, d.h - d.side));
        }
        /* 指针事件合并到每帧一次写入（rAF）：拖拽/缩放不再每个 pointermove 都触发布局与 W14K 全量同步 */
        d.pend = { left: left, top: top, side: side };
        if (!d.raf){
          d.raf = requestAnimationFrame(function(){
            d.raf = 0;
            if (S._covDrag !== d || !d.pend) return;
            var q = d.pend; d.pend = null;
            applyKtvCovBoxDom(q.left, q.top, q.side);
            S.ktvCov = { manual: true, x: +(q.left / d.w).toFixed(4), y: +(q.top / d.h).toFixed(4), size: +(q.side / d.h).toFixed(4) };
            var nowT = Date.now();
            if (nowT - (d.lastSet || 0) >= 140){ d.lastSet = nowT; pushCovToW14K({ x: S.ktvCov.x, y: S.ktvCov.y, size: S.ktvCov.size }); }
          });
        }
      }catch(err){}
    }, true);
    function endCovDrag(){
      var d = S._covDrag; if (!d) return;
      S._covDrag = null;
      if (d.raf){ try{ cancelAnimationFrame(d.raf); }catch(e){} d.raf = 0; }
      if (d.pend){
        /* 收尾帧：把最后一次指针位置落盘，避免丢掉最后一帧几何 */
        try{
          var q = d.pend; d.pend = null;
          applyKtvCovBoxDom(q.left, q.top, q.side);
          S.ktvCov = { manual: true, x: +(q.left / d.w).toFixed(4), y: +(q.top / d.h).toFixed(4), size: +(q.side / d.h).toFixed(4) };
        }catch(e){}
      }
      var w = $('mvWin'); if (w) w.classList.remove('bm24-cov-dragging');
      if (d.active){
        S.covSuppressClickUntil = Date.now() + 350;
        try{ if (window.__bmW14K && window.__bmW14K.setCover && S.ktvCov) window.__bmW14K.setCover({ x: S.ktvCov.x, y: S.ktvCov.y, size: S.ktvCov.size, manual: true }); }catch(e){}
        saveKtvCov();
        S.coverGeomSig = '';
        applyCoverLayout(true);
        pushW24Snapshot(true);
      }
    }
    document.addEventListener('pointerup', endCovDrag, false);
    document.addEventListener('pointercancel', endCovDrag, false);
    window.addEventListener('blur', endCovDrag);
    win.addEventListener('click', function(e){
      if (Date.now() < (S.covSuppressClickUntil || 0)){
        try{ e.preventDefault(); e.stopImmediatePropagation(); }catch(err){}
      }
    }, true);
  }

  function setKtvCoverSizeMain(pct, commit){
    var sz = clamp((Number(pct) || 20) / 100, 0.06, 0.8);
    try{
      if (window.__bmW14K && window.__bmW14K.setCover){
        window.__bmW14K.setCover({ size: sz, manual: true });
        var gc = window.__bmW14K.getCover ? window.__bmW14K.getCover() : null;
        if (gc) S.ktvCov = { manual: true, x: gc.x, y: gc.y, size: gc.size };
      }
    }catch(e){}
    try{ if (window.__bmW14K && window.__bmW14K.syncCover) window.__bmW14K.syncCover(); }catch(e){}
    if (commit){ saveKtvCov(); pushW24Snapshot(true); }
  }

  function applyLyricStyleVars(root, st){
    if (!root || !st || !st.style) return;
    var s = st.style;
    /* W52：K 歌与全屏共用同一组 --uni-* token（#fxStage 上由 __bmApplyUniLyricVars 写，这里写 K 歌 root，pop 由 paintPop 写） */
    var sw = (Math.round(Math.max(0, Number(s.stroke) || 0) * 10) / 10) + 'px';
    var nsw = (Math.round(Math.max(0, Number(s.stroke) || 0) * 0.55 * 10) / 10) + 'px';
    try{
      root.style.setProperty('--uni-base', s.base || '#ffffff');
      root.style.setProperty('--uni-accent', s.accent || '#5ef2ff');
      root.style.setProperty('--uni-next', s.next || '#d4def2');
      root.style.setProperty('--uni-sw', sw);
      root.style.setProperty('--uni-sc', s.strokeColor || '#0a1020');
      root.style.setProperty('--uni-nsw', nsw);
      root.style.setProperty('--uni-phon-color', s.phonColor || 'rgba(225,238,255,.92)');
      root.style.setProperty('--uni-tr-color', s.trColor || '#9fe8ff');
    }catch(e0){}
    /* 旧 --bm24-* token 与 --uni-* 保持同值（兼容旧断言/旧引用，不再作为独立视觉来源） */
    if (s.accent) root.style.setProperty('--bm24-accent', s.accent);
    if (s.base) root.style.setProperty('--bm24-base', s.base);
    root.style.setProperty('--bm24-sw', sw);
    if (s.strokeColor) root.style.setProperty('--bm24-sc', s.strokeColor);
    root.setAttribute('data-bm24-show-phon', st.phonOn ? '1' : '0');
    root.style.setProperty('--bm24-lfs', (S.lyrScale || 1).toFixed(3));
    try{
      var kt = $('ktvLayer');
      var ff = kt ? getComputedStyle(kt).getPropertyValue('--ktv-font') : '';
      if (ff) root.style.setProperty('--bm24-font', ff);
    }catch(e){}
  }

  function mainCoreView(st){
    if (!S.active || !mobileEnabled()) return;
    var root = $('bmKtv24Root'); if (!root || !root.isConnected) return;
    applyLyricStyleVars(root, st);
    if (detachedHide() || stgHiddenUnderFs()){
      return; // 独立窗歌词由主窗同一 core 快照推送，这里不写隐藏 DOM
    }
    var lo = S.lyricOn;
    try{ var la = window.__bmLyricScope; if (la && typeof la.get === 'function'){ var gv = la.get('ktv'); if (typeof gv === 'boolean'){ lo = gv; S.lyricOn = gv; } } }catch(e){}
    /* W51 统一歌词服务：K 歌小窗不再是独立渲染实例——文本/注音/译文/繁简/进度全部来自 BmLyricCore 唯一 state，
       由与全屏经典/首页同一个行写入器 core.paintRow 写进 .bm24-*（.bm24-lyrics-box 仅作 K 歌版式容器）。 */
    var _svc = window.__bmLyricService;
    if (_svc && typeof _svc.paintKtv === 'function'){
      _svc.paintKtv(st, root, lo);
    } else {
      renderLyricView(root, st.lines || [], st.time, 0, st.progress, lo);
    }
    /* 独立窗在线时：行索引一变立刻推同一份 core 快照（不新建任何定时器，复用既有 schedulePopPush） */
    if (st.idx !== S.lastCoreLyricIdx){
      S.lastCoreLyricIdx = st.idx;
      try{ if (S.popHelloAt && Date.now() - S.popHelloAt < 4200) schedulePopPush(0); }catch(e){}
    }
  }
  function stgHiddenUnderFs(){ return fsStageOn() && $('mvWin') && $('mvWin').classList.contains('bm24-under-fs'); }

  function registerLyricRenderer(){
    var c = window.BmLyricCore;
    if (c && typeof c.registerRenderer === 'function' && !window.__bmKtvW24LyrReg){
      window.__bmKtvW24LyrReg = true;
      try{ c.registerRenderer('bmKtvW24MobileView', mainCoreView); }catch(e){ logErr(e); }
    }
  }

  function buildMainSnapshot(forceFull){
    var m = M(), q = [], qi = -1, qlen = 0;
    var key = curKeySafe(), it = null, cover = '';
    try{
      if (m){
        qi = m.qIndex; qlen = (m.queue || []).length;
        var arr = m.queue || [];
        for (var i = 0; i < Math.min(arr.length, 500); i++){
          var x = m.byKey.get(arr[i]);
          if (x) q.push({ key: x.key, title: x.title || x.key, upper: x.upper || '', duration: Number(x.duration) || 0, cover: x.cover || x.pic || '' });
        }
        it = key && m.byKey.get(key);
      }
      if (it) cover = it.cover || it.pic || '';
    }catch(e){}
    var qSig = qlen + '|' + qi + '|' + (m && m.queue ? m.queue.slice(0, 160).join(',') : '');
    var eff = fxEffective();
    var a = audioEl();
    var playing = !!(a && !a.paused && !a.ended);
    var tempo = { speed: 1 };
    try{ if (window.__bmTempo && window.__bmTempo.getState) tempo = window.__bmTempo.getState() || tempo; }catch(e){}
    var pk = true;
    try{ pk = localStorage.getItem('bm_tempo_pitch') !== '0'; }catch(e){}
    var w18st = window.__bmKtvW18 && window.__bmKtvW18.state ? window.__bmKtvW18.state() : null;
    var mode = w18st ? w18st.mode : (eff.coverStyle || 'plain');
    var w18Pref = w18st ? w18st.pref : '';
    var svol = 0.8; try{ svol = a ? Number(a.volume) : 0.8; }catch(e){}
    var off = 0; try{ off = Number(m && m.ktvOffset) || 0; }catch(e){}
    var selSa = $('selKtvAudio'), selSm = $('selKtvMv');
    var phonOn = false; try{ phonOn = !!(window.BmLyricCore && window.BmLyricCore.state && window.BmLyricCore.state.phonOn); }catch(e){}
    var msg = {
      t: 'w24snap', from: 'main', ts: Date.now(),
      key: key, title: (it && it.title) || '', upper: (it && it.upper) || '', cover: cover, phonOn: phonOn,
      playing: playing, dur: Number(a && a.duration) || 0, time: Number(a && a.currentTime) || 0,
      accKind: accKind(), accText: ($('btnKtvVocal') ? $('btnKtvVocal').textContent.trim() : ''), busy: isBusyAcc(),
      qLen: qlen, qIndex: qi, qSig: qSig, lyricOn: S.lyricOn, offset: off,
      coverMode: mode || 'plain', covFollow: !w18Pref, coverShow: S.coverShow,
      bgOn: !!eff.bgOn, bgStyle: eff.bgStyle, bgAlpha: eff.bgAlpha, stageStyle: eff.stage, stageBg: eff.stageBg,
      bgStyleOptions: bgOptions(), stageOptions: stageOptions(), lyrScale: S.lyrScale,
      speed: Number(tempo.speed) || 1, pitchKeep: pk, volume: svol, mixer: mixerSnapshot(),
      accPref: selSa ? selSa.value : 'auto', mvPref: selSm ? selSm.value : 'orig',
      qv: ($('selMvQ') || {}).value || 'auto', qa: ($('selMvA') || {}).value || 'auto',
      qvOptions: selectBrief($('selMvQ')), qaOptions: selectBrief($('selMvA'))
    };
    try{
      var ld = window.__bmMain && window.__bmMain.lyricData, L = (ld && (ld._ktv || ld._lines)) || [];
      var _lu = window.__bmLyricUnified || null;
      var lSig = key + ':' + L.length + ':' + (L[0] ? L[0].t : 0) + ':' + (L[L.length - 1] ? L[L.length - 1].t : 0) + ':' + (_lu && _lu.getState().trad ? 't' : 's') + ':' + (_lu && _lu.getState().tr ? 'tr' : 'ntr');
      if (forceFull || lSig !== S.lastLyrSigSent){
        var _raw = (ld && ld._lines) || [], _tMap = {}, _trArr = null;
        try{ for (var _ri = 0; _ri < _raw.length; _ri++){ var _rt = Number(_raw[_ri].t) || 0; if (!(_rt in _tMap)) _tMap[_rt] = _ri; } }catch(e0){}
        try{ var _ts = window.__bmTrState; if (_ts && _ts.on && Array.isArray(_ts.trans) && _ts.key === key) _trArr = _ts.trans; }catch(e1){}
        var _conv = function(s){ try{ return (window.__bmLyricUnified && window.__bmLyricUnified.convText) ? String(window.__bmLyricUnified.convText(String(s == null ? '' : s))) : String(s == null ? '' : s); }catch(e2){ return String(s == null ? '' : s); } };
        msg.lyrics = L.slice(0, 1200).map(function(l, j){
          var oi = (L === _raw) ? j : _tMap[Number(l.t) || 0];
          var trS = (_trArr && oi != null && oi >= 0 && oi < _trArr.length) ? String(_trArr[oi] == null ? '' : _trArr[oi]).trim() : '';
          return { t: Number(l.t) || 0, end: Number(l.end) || 0, text: _conv(l.text || ''), phon: l.phon ? String(l.phon) : '', tr: trS };
        });
        S.lastLyrSigSent = lSig;
      }
    }catch(e){}
    try{
      /* W51 统一歌词服务：把主窗 BmLyricCore 唯一 state 派生的 K 歌行内容推给独立窗（文本/注音/译文/进度/侧行），
         独立窗纯渲染同一份内容，不再自算索引/译文/繁简。 */
      var _cs = (window.BmLyricCore && window.BmLyricCore.state) || null;
      if (_cs){
        var _cl = Array.isArray(_cs.lines) ? _cs.lines : [];
        var _ci = Number(_cs.idx); if (!isFinite(_ci)) _ci = -1;
        var _cn = Number(_cs.nextIdx); if (!isFinite(_cn)) _cn = -1;
        var _sideTx = {}, _sideT = {}, _cb = window.__bmLyrBridge;
        var _mkSide = function(k, i){
          var l = (i >= 0 && i < _cl.length) ? _cl[i] : null;
          _sideTx[k] = l ? String((_cb && _cb.cleanText ? _cb.cleanText(l.text || '') : (l.text || '')) || '').trim() : '';
          _sideT[k] = l ? String(Number(l.t) || 0) : '';
        };
        _mkSide('m2', _ci - 2); _mkSide('m1', _ci - 1);
        _mkSide('p2', _cn >= 0 ? _cn + 1 : (_ci >= 0 ? _ci + 2 : -1));
        _sideTx.p1 = _cn >= 0 ? String(_cs.nextText || '') : '';
        _sideT.p1 = (_cn >= 0) ? String(Number(_cl[_cn] && _cl[_cn].t) || 0) : '';
        var _dur = 0, _curT = 0;
        if (_ci >= 0 && _cs.curLine){
          var _lt = Number(_cs.curLine.t) || 0, _nt = (_ci + 1 < _cl.length) ? Number(_cl[_ci + 1].t) : NaN;
          var _end = Number(_cs.curLine.end) > _lt ? Number(_cs.curLine.end) : (isFinite(_nt) && _nt > _lt ? _nt : _lt + 5);
          if (isFinite(_nt) && _nt > _lt + 0.15 && _end > _nt) _end = _nt;
          _curT = _lt; _dur = Math.max(0.3, _end - _lt);
        }
        var _au = document.getElementById('audio');
        var _hasCur = (_ci >= 0 && _ci < _cl.length);
        var _stv = _cs.style || {}, _stk = Math.max(0, Number(_stv.stroke) || 0);
        msg.lyr = {
          idx: _ci, nextIdx: _cn, progress: Number(_cs.progress) || 0, dur: _dur, curT: _curT,
          curText: _hasCur ? String(_cs.curText || '') : '',
          curPhon: _cs.phonOn ? String(_cs.curPhon || '') : '',
          curTr: _cs.trOn ? String(_cs.curTr || '') : '',
          side: _sideTx, sideT: _sideT,
          playing: !!(_au && !_au.paused && !_au.ended), at: Date.now(),
          /* W52：独立窗与主窗/全屏共用同一组 --uni-* 视觉 token（来自 core.style） */
          style: { base: _stv.base || '', accent: _stv.accent || '', next: _stv.next || '', sw: (Math.round(_stk * 10) / 10) + 'px', sc: _stv.strokeColor || '', nsw: (Math.round(_stk * 0.55 * 10) / 10) + 'px', phonColor: _stv.phonColor || '', trColor: _stv.trColor || '' }
        };
      }
    }catch(e){}
    if (forceFull || S.lastSearchSentV !== S.searchState.v){ msg.search = S.searchState; S.lastSearchSentV = S.searchState.v; }
    if (forceFull || qSig !== S.lastQSigSent){ msg.queueItems = q; S.lastQSigSent = qSig; }
    try{
      var lsGetJ = function(k, d){ try{ var v = lsGetRaw(k); return v == null ? d : JSON.parse(v); }catch(e){ return d; } };
      var tradOn = lsGetJ('bm_ktv_trad', false) === true;
      var subC = lsGetJ('bm_sub_contrast', 'theme');
      var saSt = null; try{ if (window.__bmStageAuto && window.__bmStageAuto.get) saSt = window.__bmStageAuto.get(); }catch(e){}
      var ringSel = $('fxStageArtSel');
      msg.lyrMode = S.lyrMode; msg.lyrCy = S.lyrCy; msg.lyrFx = S.lyrFx;
      msg.barPin = !!S.barPin; msg.ktvCov = S.ktvCov ? { x: S.ktvCov.x, y: S.ktvCov.y, size: S.ktvCov.size, manual: !!S.ktvCov.manual } : null;
      msg.speed = (S.speedOver3 > 3 ? S.speedOver3 : (Number(tempo.speed) || 1));
      msg.reverse = !!(tempo.reverse);
      msg.phonOn = phonOn; msg.tradOn = tradOn; msg.contrast = (subC === 'invert');
      msg.accKind = accKind();
      msg.fxAuto = {
        layoutAuto: saSt ? saSt.layoutAuto !== false : true,
        intensity: saSt ? Number(saSt.intensity) || 0 : 1,
        partAuto: (saSt && saSt.partAuto) || { ring:true, bgfx:true, cover:true, lyric:true },
        ringOn: !!(ringSel && ringSel.value && ringSel.value !== 'off'),
        ringLen: (function(){ var r = document.querySelector('#layerPanelMount [data-lrng="ringLen"][data-lscope="fx"]'); return r && r.value ? Number(r.value) : 36; })()
      };
      msg.accomp = { v: S.accompState.v, q: S.accompState.q, busy: !!S.accompState.busy, error: S.accompState.error || '', items: (S.accompState.items || []).slice(0, 40) };
      msg.lyricSrc = S.lyricSrcState;
      msg.plBar = S.plBar;
      msg.orderScope = S.orderScope;
    }catch(e){}
    return msg;
  }

  var chW24 = null;
  function initChannel(){
    if (chW24 || typeof BroadcastChannel === 'undefined') return;
    try{ chW24 = new BroadcastChannel(CH_W24); chW24.onmessage = onW24Msg; }catch(e){ chW24 = null; }
  }
  function pushW24Snapshot(full){
    if (!chW24) return;
    var msg;
    try{ msg = buildMainSnapshot(!!full); }catch(e){ logErr(e); msg = { t:'w24snap', from:'main', lyricOn:S.lyricOn }; }
    try{ chW24.postMessage(msg); }catch(e){ logErr(e); }
  }

  function schedulePopPush(delay){
    if (S.popPushT) return;
    S.popPushT = setTimeout(function(){
      S.popPushT = 0; S.lastPopPushAt = Date.now();
      pushW24Snapshot(true);
    }, typeof delay === 'number' ? delay : 90);
  }

  function onW24Msg(e){
    var m = e && e.data; if (!m || !m.t) return;
    try{
      if (m.t === 'w24hello' || m.t === 'w24ping'){
        S.popHelloAt = Date.now();
        if (m.t === 'w24hello'){
          try{ if (typeof ensureKtvPopBridge === 'function') ensureKtvPopBridge(); }catch(_){}
          pushW24Snapshot(true);
          try{ if (typeof pushKtvPopState === 'function') pushKtvPopState(true); }catch(_){}
        }
        return;
      }
      if (m.t === 'w24bye'){
        S.popHelloAt = 0;
        nativePopByeBridge();
        var wb = $('mvWin'); if (wb && wb.classList.contains('ktv-detached-hide')) wb.classList.remove('ktv-detached-hide');
        return;
      }
      if (m.t === 'w24cmd'){
        S.popHelloAt = Date.now();
        runMainAction(String(m.action || ''), m.val || {});
        pushW24Snapshot(true);
        schedulePopPush(220);
      }
    }catch(err){ logErr(err); }
  }

  /* 原生 / 同一组件的伴奏切换链路：点 #accompPop 真实 [data-acpmode] 按钮（W19 修好的链路），忙时排队 */
  function switchAccompMain(kind){
    kind = (kind === 'local' || kind === 'bili') ? kind : 'orig';
    S.accAsked = kind; S.accAskedAt = Date.now();
    var tries = 0;
    function fire(){
      try{
        if (window.__instPendingKind && tries++ < 120){ setTimeout(fire, 300); return; }
        var btn = document.querySelector('#accompPop [data-acpmode="' + kind + '"]');
        if (btn) btn.click();
        else if (kind === 'orig' && typeof useOriginalVocal === 'function') useOriginalVocal();
        else if (kind === 'local' && typeof useLocalStripInst === 'function') useLocalStripInst();
        else if (kind === 'bili' && typeof useBiliInstAuto === 'function') useBiliInstAuto();
        var p = $('accompPop'); if (p) p.classList.add('hidden');
        syncMainChrome(); pushW24Snapshot(true);
        setTimeout(function(){ syncMainChrome(); schedulePopPush(20); }, 450);
        setTimeout(function(){ syncMainChrome(); schedulePopPush(20); }, 1300);
      }catch(e){ logErr(e); }
    }
    fire();
  }

  function setLyricScopeMain(on, fromEvent){
    S.lyricOn = !!on;
    if (!fromEvent){
      var api = null;
      try{ api = window.__bmLyricScope || null; }catch(e){}
      if (api && typeof api.set === 'function'){
        try{ api.set('ktv', S.lyricOn); }catch(e){ logErr(e); }
      } else {
        lsSetRaw(LS_LYR, JSON.stringify(S.lyricOn));
      }
    }
    var root = $('bmKtv24Root'); if (root) root.classList.toggle('bm24-lyrics-off', !S.lyricOn);
    var lb = $('bm24LyricBtn'); if (lb){ setTxt(lb, S.lyricOn ? '歌词 开' : '歌词 关'); setOn(lb, S.lyricOn); lb.setAttribute('aria-pressed', S.lyricOn ? 'true' : 'false'); }
    try{ if (window.BmLyricCore) window.BmLyricCore.kick(true); }catch(e){}
    schedulePopPush(20);
  }

  function setUnifiedBgOnMain(on){
    on = !!on;
    S.bgManualOn = on; S.bgPriorityManual = on;
    var did = buildW18Ctl('bgOnClick', on);
    var eff0 = fxEffective();
    if (!did || eff0.bgOn !== on){
      var ft = document.querySelector('#fxsArtBar [data-fxtg="bgFxOn"]');
      if (ft && ft.classList.contains('on') !== on) { try{ ft.click(); }catch(e){} }
    }
    var style = fxEffective().bgStyle || 'wmp_bars_waves';
    if (on && RING_DUP[style]){ style = 'wmp_bars_waves'; setUnifiedBgStyleMain(style, true); }
    applyLayersBothBridge();
    if (on) clearW2BgSuppression(style);
    S.routeDirty = true; S.lastRouteAt = 0;
    setTimeout(function(){ routeUnifiedMasters(true); syncMainChrome(); pushW24Snapshot(true); }, 40);
    setTimeout(function(){ routeUnifiedMasters(true); pushW24Snapshot(true); }, 300);
  }

  function setUnifiedBgStyleMain(style, fromAuto){
    style = String(style || 'wmp_bars_waves');
    if (!style || style === 'off') style = 'wmp_bars_waves';
    S.bgManualOn = true; if (!fromAuto) S.bgPriorityManual = true;
    var did = buildW18Ctl('set', { f: 'bgStyle', value: style });
    if (!did){
      var sel = $('fxBgArtSel');
      if (sel){ sel.value = style; try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){} }
    }
    applyLayersBothBridge();
    clearW2BgSuppression(style);
    S.routeDirty = true; S.lastRouteAt = 0;
    setTimeout(function(){ routeUnifiedMasters(true); syncMainChrome(); pushW24Snapshot(true); }, 50);
  }

  /* 超 3× 倍速实例级 playbackRate 守护：原生 tempo 的 ratechange 回写 ≤3 时在本 setter 内被拦截（零循环、不改源文件） */
  function ensureAudioRateHook(){
    var a = audioEl(); if (!a || a.__bm24RateHook) return true;
    try{
      var desc = Object.getOwnPropertyDescriptor(window.HTMLMediaElement.prototype, 'playbackRate');
      if (!desc || !desc.set || !desc.get) return false;
      Object.defineProperty(a, 'playbackRate', {
        configurable: true,
        get: function(){ return desc.get.call(a); },
        set: function(v){
          v = Number(v);
          if (S.speedOver3 > 3){
            if (Math.abs(v - S.speedOver3) < 0.001) desc.set.call(a, S.speedOver3);
            return;   /* tempo setSpeed/ratechange 试图回写 ≤3 时直接忽略 */
          }
          desc.set.call(a, v);
        }
      });
      a.__bm24RateHook = true;
      /* 用户在原生调速面板手动改倍速时解除 >3 保持锁 */
      document.addEventListener('input', function(e){
        if (e && e.isTrusted && e.target && e.target.id === 'tempoRange'){ S.speedOver3 = 0; S.speedUi = Number(e.target.value) || 1; }
      }, true);
      document.addEventListener('click', function(e){
        if (e && e.isTrusted && e.target && e.target.closest && e.target.closest('.tp-chip')){ S.speedOver3 = 0; S.speedUi = 0; }
      }, true);
      return true;
    }catch(e){ return false; }
  }

  function applyVideoRateDirect(v){
    ['mvVideo', 'bgVideo', 'fxBgVideo'].forEach(function(id){
      var ve = $(id); if (!ve) return;
      try{ ve.defaultPlaybackRate = v > 3 ? v : (v || 1); ve.playbackRate = v > 3 ? v : (v || 1); }catch(e){}
    });
    try{ document.querySelectorAll('#fxStage video').forEach(function(ve){ try{ ve.playbackRate = v; }catch(e){} }); }catch(e){}
  }

  function setSpeedMain(val){
    var v = clamp(Number(val) || 1, 0.25, 4);
    var tp = window.__bmTempo, a = audioEl();
    var st = (tp && tp.getState) ? (tp.getState() || {}) : {};
    if (st.reverse || st.revActive){
      /* 倒放由原生 PCM sourceNode.playbackRate 驱动（原生上限 3×），如实回显实际倍速 */
      S.speedOver3 = 0;
      var vr = clamp(v, 0.25, 3);
      if (tp && tp.setSpeed) tp.setSpeed(vr); else if (a) a.playbackRate = vr;
      S.speedUi = vr;
    } else if (v > 3){
      if (tp && tp.setSpeed) tp.setSpeed(3); else if (a) a.playbackRate = 3;
      S.speedUi = v;
      if (ensureAudioRateHook()){
        S.speedOver3 = v;
        try{ a.defaultPlaybackRate = v; a.playbackRate = v; }catch(e){}
        applyVideoRateDirect(v);
      } else {
        S.speedUi = 3;
      }
    } else {
      S.speedOver3 = 0;
      S.speedUi = v;
      if (tp && tp.setSpeed) tp.setSpeed(v); else if (a) a.playbackRate = v;
      applyVideoRateDirect(v);
    }
    syncMainChrome(); schedulePopPush(40);
  }

  function toggleReverseMain(){
    var tp = window.__bmTempo;
    S.speedOver3 = 0;
    try{
      if (tp && tp.setReverse){
        var st = tp.getState ? tp.getState() : {};
        tp.setReverse(!st.reverse);
      } else if ($('tpDirRev')) $('tpDirRev').click();
    }catch(e){ logErr(e); }
    setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 120);
  }

  function resetTempoMain(){
    S.speedOver3 = 0; S.speedUi = 1;
    if (window.__bmTempo && window.__bmTempo.setSpeed) window.__bmTempo.setSpeed(1);
    if (window.__bmTempo && window.__bmTempo.setReverse){ try{ if (window.__bmTempo.getState().reverse) window.__bmTempo.setReverse(false); }catch(e){} }
    applyVideoRateDirect(1);
    if ($('btnTempoPitch') && lsGetRaw('bm_tempo_pitch') === '0') $('btnTempoPitch').click();
    syncMainChrome(); pushW24Snapshot(true);
  }

  function setRingLenMain(len){
    len = Math.round(clamp(Number(len) || 36, 12, 90));
    var did = buildW18Ctl('set', { f: 'ringLen', value: len });
    if (!did){
      var r = document.querySelector('#layerPanelMount [data-lrng="ringLen"][data-lscope="fx"]') || document.querySelector('[data-lrng="ringLen"][data-lscope="fx"]');
      if (r){ r.value = String(len); r.dispatchEvent(new Event('input', { bubbles: true })); r.dispatchEvent(new Event('change', { bubbles: true })); }
    }
    schedulePopPush(80);
  }

  function setRingOnMain(){
    var sel = $('fxStageArtSel');
    if (!sel) return;
    var curOn = !!(sel.value && sel.value !== 'off');
    if (curOn){ S._lastRingStyle = sel.value; sel.value = 'off'; }
    else { sel.value = S._lastRingStyle || 'mc_ring'; }
    try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
    S.routeDirty = true; S.lastRouteAt = 0;
    setTimeout(function(){ routeUnifiedMasters(true); syncMainChrome(); pushW24Snapshot(true); }, 80);
  }

  function appendKeysMain(keys){
    var m = M(); if (!m || !m.queue) return 0;
    var added = 0, q = m.queue;
    (keys || []).forEach(function(k){
      if (!k) return;
      try{ if (m.byKey && !m.byKey.get(k) && S.itemCache && S.itemCache[k] && m.registerOnlineTracks){ m.registerOnlineTracks([S.itemCache[k]]); } }catch(e){}
      q.push(k); added++;
    });
    try{ if (m.renderQueue) m.renderQueue(); }catch(e){}
    try{ if (typeof window.saveState === 'function') window.saveState(); }catch(e){}
    syncMainChrome(); pushW24Snapshot(true);
    return added;
  }

  function defaultAccompCore(){
    try{ if (typeof acpCoreTitle === 'function'){ var s0 = acpCoreTitle(); if (s0) return s0; } }catch(e){}
    var m = M(), it = null, k = curKeySafe();
    try{ if (m && k) it = m.byKey.get(k); }catch(e){}
    return String((it && it.title) || k || '').replace(/[【\[（(][^\]】）)]*[】\]）)]/g, ' ').trim() || '伴奏';
  }

  var accSeq = 0;
  function fetchAccompListMain(q, isAutoDefault){
    var m = M(), key = curKeySafe();
    q = String(q == null ? '' : q).trim();
    var displayQ = q || (defaultAccompCore() + ' 伴奏');
    var mySeq = ++accSeq;
    S.accompState = { v: (S.accompState.v || 0) + 1, q: displayQ, busy: true, error: '', items: S.accompState.items || [] };
    renderMainLists(true); pushW24Snapshot(true);
    function finish(items, err){
      if (mySeq !== accSeq) return;
      items = (items || []).filter(function(x){ return x && x.bvid; }).slice(0, 40);
      S.accompState = { v: S.accompState.v + 1, q: displayQ, busy: false, error: err || '', items: items };
      try{ var ck = curKeySafe(); S.accompState.key = ck; }catch(e){}
      renderMainLists(true); pushW24Snapshot(true); schedulePopPush(60);
    }
    if (isAutoDefault || (!q && key)){
      fetch('/api/karaoke/find/' + encodeURIComponent(key || curKeySafe()), { cache: 'no-store' })
        .then(function(r){ return r.json(); })
        .then(function(j){
          if (j && j.ok && Array.isArray(j.results) && j.results.length){
            finish(j.results.map(function(x){ return { bvid: String(x.bvid || ''), key: String(x.bvid || ''), title: String(x.title || ''), cover: String(x.cover || ''), upper: String(x.upper || ''), duration: Number(x.duration) || 0 }; }), '');
          } else throw new Error((j && j.error) || '无结果');
        })
        .catch(function(){
          /* 回退全站关键词搜索 */
          doOnlineAccSearch(q || (defaultAccompCore() + ' 伴奏'), finish);
        });
      return;
    }
    doOnlineAccSearch(q, finish);
  }

  function doOnlineAccSearch(q, cb){
    var p = null;
    try{ if (typeof hpOnlineSearch === 'function') p = hpOnlineSearch(q); }catch(e){}
    if (!p) p = fetch('/api/search/online?q=' + encodeURIComponent(q), { cache: 'no-store' }).then(function(r){ return r.json(); });
    Promise.resolve(p).then(function(d){
      var vids = (d && d.videos) || [];
      cb(vids.map(function(v){
        var b = String((v && (v.bvid || v.key)) || '');
        return { bvid: b, key: b, title: String((v && v.title) || b), cover: String((v && (v.cover || v.pic)) || ''), upper: String((v && (v.upper || v.author)) || ''), duration: Number(v && v.duration) || 0, hit: /伴奏|纯伴奏|消音|instrumental|karaoke/i.test(String(v && v.title || '')) };
      }), '');
    }).catch(function(err){ cb([], String((err && err.message) || err || '网络错误').slice(0, 80)); });
  }

  function accompUseMain(idx){
    var it = S.accompState.items[idx];
    if (!it || !it.bvid) return;
    try{
      if (typeof window.usePickedBiliInst === 'function') window.usePickedBiliInst(it);
      else if (typeof usePickedBiliInst === 'function') usePickedBiliInst(it);
      S.accAsked = 'bili'; S.accAskedAt = Date.now();
      try{ var ap = $('accompPop'); if (ap) ap.classList.add('hidden'); }catch(e){}
    }catch(e){ logErr(e); }
    setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 120);
    setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 800);
  }

  function accompPlayIdxMain(idx){
    var it = S.accompState.items[idx]; if (!it || !it.bvid) return;
    var m = M(), key = String(it.bvid);
    try{
      if (m && m.registerOnlineTracks){
        var ks = m.registerOnlineTracks([{ key: it.bvid, bvid: it.bvid, title: it.title || it.bvid, cover: it.cover || '', upper: it.upper || '', duration: Number(it.duration) || 0, type: 2, online: true }]);
        if (ks && ks[0]) key = ks[0];
      }
      if (S.itemCache) S.itemCache[key] = it;
    }catch(e){}
    playKeyMain(key);
  }

  /* 歌词源平台探测与换源（复用原生 switchLyricSource / pickLyricCandidate） */
  function defaultLyricPlats(){
    var arr = [];
    try{ document.querySelectorAll('.lp-plat:checked').forEach(function(c){ if (c.value) arr.push(c.value); }); }catch(e){}
    if (arr.length) return arr;
    return (S.lyricSrcState && S.lyricSrcState.plats && S.lyricSrcState.plats.length) ? S.lyricSrcState.plats.slice() : ['netease', 'kugou', 'kuwo', 'migu', 'bilibili'];
  }

  function saveLPlatsMain(){
    try{ lsSetRaw('bm_ktv_w26_lplats', JSON.stringify(S.lyricSrcState.plats)); }catch(e){}
  }

  var lsSeq = 0;
  function fetchLyricSourcesMain(q, plats){
    var key = curKeySafe();
    if (plats && plats.length){ S.lyricSrcState.plats = plats.slice(); saveLPlatsMain(); }
    var usePlats = (S.lyricSrcState.plats && S.lyricSrcState.plats.length) ? S.lyricSrcState.plats : defaultLyricPlats();
    q = String(q || '').trim();
    var mySeq = ++lsSeq;
    var curSrc = '';
    try{ curSrc = (window.__bmMain && window.__bmMain.lyricData && window.__bmMain.lyricData.source) || ''; }catch(e){}
    S.lyricSrcState.v++; S.lyricSrcState.q = q; S.lyricSrcState.busy = true; S.lyricSrcState.error = ''; S.lyricSrcState.curSource = curSrc;
    S.lyricSrcState.qUsed = q || ''; S.lyricSrcState.sources = []; S.lyricSrcState.cands = []; S.lyricSrcState.candsSrc = '';
    renderMainLists(true); pushW24Snapshot(true);
    if (!key){ S.lyricSrcState.busy = false; S.lyricSrcState.error = '请先播放一首歌曲'; renderMainLists(true); pushW24Snapshot(true); return; }
    var got = {}, doneN = 0;
    function normOne(s0){ return { id: s0.id, name: s0.name || s0.id, ok: !!s0.ok, count: Number(s0.count) || 0, has_time: !!s0.has_time, match: String(s0.match || ''), reason: String(s0.reason || ''), generating: !!s0.generating, plain: !!s0.plain, cur: s0.id === curSrc }; }
    function pushPartial(){
      if (mySeq !== lsSeq) return;
      var arr = [];
      usePlats.forEach(function(pid){ if (got[pid]) arr.push(normOne(got[pid])); });
      S.lyricSrcState.sources = arr;
      S.lyricSrcState.busy = doneN < usePlats.length;
      if (doneN >= usePlats.length){ S.lyricSrcState.qUsed = q || ''; }
      S.lyricSrcState.v++;
      renderMainLists(true); pushW24Snapshot(true);
    }
    usePlats.forEach(function(pid){
      var url = '/api/lyrics/' + encodeURIComponent(key) + '?src=' + encodeURIComponent(pid) + '&probe=1' + (q ? '&q=' + encodeURIComponent(q) : '');
      fetch(url, { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
        if (mySeq !== lsSeq) return;
        got[pid] = (j && Array.isArray(j.sources) && j.sources[0]) ? j.sources[0] : { id: pid, ok: false, reason: (j && j.error) || '未搜到' };
        doneN++; pushPartial();
      }).catch(function(err){
        if (mySeq !== lsSeq) return;
        got[pid] = { id: pid, ok: false, reason: String((err && err.message) || '网络错误') };
        doneN++; pushPartial();
      });
    });
  }

  function pickLyricSourceMain(val){
    var src = String(val.src || ''), ht = (val.ht === true || val.ht === '1'), q = String(val.q || '');
    if (!src) return;
    try{
      if (typeof switchLyricSource === 'function') switchLyricSource(src, ht, q);
      else if (typeof window.switchLyricSource === 'function') window.switchLyricSource(src, ht, q);
    }catch(e){ logErr(e); }
    setTimeout(function(){ pushW24Snapshot(true); try{ if (window.BmLyricCore) BmLyricCore.kick(true); }catch(e){} }, 600);
    setTimeout(function(){ pushW24Snapshot(true); }, 1800);
  }

  function fetchLyricCandsMain(src){
    var key = curKeySafe(); if (!key || !src) return;
    var qUsed = S.lyricSrcState.qUsed || S.lyricSrcState.q || '';
    var url = '/api/lyrics/' + encodeURIComponent(key) + '?cands=' + encodeURIComponent(src) + (qUsed ? '&q=' + encodeURIComponent(qUsed) : '');
    fetch(url, { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){
      S.lyricSrcState.candsSrc = src;
      S.lyricSrcState.cands = ((j && j.candidates) || []).slice(0, 30).map(function(c){ return { id: c.id, title: c.title || '', count: c.count || 0, time_ok: c.time_ok !== false, lang: c.lang || '' }; });
      S.lyricSrcState.candsV = (S.lyricSrcState.candsV || 0) + 1;
      renderMainLists(true); pushW24Snapshot(true);
    }).catch(function(){ S.lyricSrcState.cands = []; S.lyricSrcState.candsSrc = src; S.lyricSrcState.candsV = (S.lyricSrcState.candsV || 0) + 1; renderMainLists(true); pushW24Snapshot(true); });
  }

  /* ===================== 歌单操控栏（收藏夹 / 本地歌单 / K歌歌单 / 屏保歌单 / 主题） ===================== */
  function plOptionsMain(){
    var m = M(), opts = [];
    if (!m) return opts;
    try{
      (m.lpLists || []).forEach(function(pl){ if (pl && pl.id) opts.push({ v: 'lpl:' + pl.id, kind: 'lpl', id: String(pl.id), t: '本地歌单 · ' + (pl.name || '未命名') + '（' + ((pl.tracks || []).length) + '首）' }); });
    }catch(e){}
    try{
      (m.folders || []).forEach(function(f){ if (f && f.id != null) opts.push({ v: 'folder:' + f.id, kind: 'folder', id: String(f.id), t: '收藏夹 · ' + (f.name || f.title || f.id) }); });
    }catch(e){}
    try{
      (m.genThemes || []).slice(0, 12).forEach(function(g){
        var gid = g && (g.id || g.key || g.mode);
        if (gid != null && gid !== '') opts.push({ v: 'gen:' + gid, kind: 'gen', id: String(gid), t: '主题歌单 · ' + (g.name || g.title || gid) });
      });
    }catch(e){}
    opts.push({ v: 'pm:karaoke', kind: 'pm', id: 'karaoke', pmKind: 'karaoke', t: 'K歌歌单（内置免字幕精选）' });
    opts.push({ v: 'pm:wallpaper', kind: 'pm', id: 'wallpaper', pmKind: 'wallpaper', t: '屏保歌单（内置精选）' });
    return opts;
  }

  function findPlOptMain(v){
    var opts = S.plBar.options || [];
    for (var i = 0; i < opts.length; i++) if (opts[i].v === v) return opts[i];
    return null;
  }

  function itemsFromKeysMain(keys, maxN){
    var m = M(), out = [];
    keys = keys || [];
    for (var i = 0; i < Math.min(keys.length, maxN || 100); i++){
      var k = keys[i], it = null;
      try{ it = m && m.byKey ? m.byKey.get(k) : null; }catch(e){}
      if (it) out.push({ key: it.key || k, title: it.title || k, upper: it.upper || '', cover: it.cover || it.pic || '', duration: Number(it.duration) || 0 });
    }
    return out;
  }

  function resolvePlKeysMain(opt, forceFetch){
    if (!opt) return Promise.resolve({ keys: [], ctx: null, items: null });
    var m = M();
    if (opt.kind === 'lpl'){
      var pl = null; (m && m.lpLists || []).forEach(function(p){ if (String(p.id) === String(opt.id)) pl = p; });
      var keys = [];
      if (pl){
        try{ if (m.registerLocalPlaylistTracks) m.registerLocalPlaylistTracks(pl); }catch(e){}
        (pl.tracks || []).forEach(function(t){ var k = String(t && (t.key || t.bvid) || ''); if (k) keys.push(k); });
      }
      return Promise.resolve({ keys: keys, ctx: { mode: 'music', lpl: pl ? pl.id : '' }, items: null });
    }
    if (opt.kind === 'folder' || opt.kind === 'gen'){
      var ks = [];
      try{ ks = m.getPlaylistKeys(opt.kind, opt.id) || []; }catch(e){}
      return Promise.resolve({ keys: ks, ctx: opt.kind === 'folder' ? { mode: 'music', folder: String(opt.id) } : null, items: null });
    }
    /* PM 歌单：本地服务接口读取并注册曲目 */
    if (forceFetch || !S.plCache) S.plCache = S.plCache || {};
    if (!forceFetch && S.plCache[opt.v]) return Promise.resolve({ keys: S.plCache[opt.v].keys, ctx: null, items: S.plCache[opt.v].items });
    return fetch('/api/playmodes/playlist', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: opt.id }), cache: 'no-store' })
      .then(function(r){ return r.json(); })
      .then(function(j){
        var items = (j && j.items) || [];
        var keys = [];
        try{ if (m && m.registerOnlineTracks) keys = m.registerOnlineTracks(items) || []; }catch(e){}
        if (!keys.length) keys = items.map(function(x){ return String(x && (x.key || x.bvid) || ''); }).filter(Boolean);
        S.plCache[opt.v] = { keys: keys, items: items };
        return { keys: keys, ctx: null, items: items };
      });
  }

  function selectPlaylistMain(v, forceFetch){
    v = String(v || '');
    S.plBar.options = plOptionsMain();
    S.plBar.sel = v;
    var opt = findPlOptMain(v);
    S.plBar.kind = opt ? opt.kind : '';
    S.plBar.v = (S.plBar.v || 0) + 1;
    if (!opt){ S.plBar.items = []; S.plBar.status = '请先选择一个歌单'; renderMainLists(true); pushW24Snapshot(true); return; }
    S.plBar.busy = true; S.plBar.status = '正在读取「' + opt.t + '」…';
    renderMainLists(true); pushW24Snapshot(true);
    resolvePlKeysMain(opt, forceFetch).then(function(r){
      S.plBar.busy = false;
      S.plBar.items = itemsFromKeysMain(r.keys, 120);
      S.plBar.status = '「' + opt.t + '」共 ' + r.keys.length + ' 首' + (r.keys.length ? '' : '（空歌单，可用上方按钮把当前曲加入）');
      S.plBar.v = (S.plBar.v || 0) + 1;
      renderMainLists(true); pushW24Snapshot(true);
    }).catch(function(err){
      S.plBar.busy = false; S.plBar.status = '歌单读取失败：' + String((err && err.message) || err || '网络错误').slice(0, 60);
      renderMainLists(true); pushW24Snapshot(true);
    });
  }

  function withSelectedPlMain(fn){
    var v = S.plBar.sel;
    if (!v){ try{ if (typeof toast === 'function') toast('请先在歌单下拉框选择一个歌单', 2000); }catch(e){} return; }
    var opt = findPlOptMain(v); if (!opt) return;
    resolvePlKeysMain(opt, false).then(function(r){ fn(opt, r.keys || [], r.ctx); }).catch(function(e){ logErr(e); });
  }

  function trackObjOfKeyMain(key){
    var m = M(), it = null;
    try{ if (m && m.byKey) it = m.byKey.get(key); }catch(e){}
    if (!it) return null;
    return { key: it.key || key, bvid: it.bvid || it.key || key, aid: Number(it.aid || 0) || 0, title: String(it.title || key), cover: String(it.cover || it.pic || ''), upper: String(it.upper || ''), duration: Number(it.duration) || 0, type: it.type || 2 };
  }

  function saveLpListsMain(){
    var m = M();
    try{
      if (typeof window.saveLocalPlaylists === 'function') window.saveLocalPlaylists();
      else {
        lsSetRaw('bm_local_playlists', JSON.stringify(m ? m.lpLists : []));
        fetch('/api/local_playlists', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ lists: m ? m.lpLists : [] }) });
      }
    }catch(e){}
  }

  function toastMain(msg){
    try{ if (typeof toast === 'function') toast(msg, 2200); }catch(e){}
  }

  function plAddCurMain(){
    var key = curKeySafe(); if (!key){ toastMain('当前没有正在播放的歌曲'); return; }
    withSelectedPlMain(function(opt, keys){
      if (opt.kind === 'lpl'){
        var pl = null; ((M() && M().lpLists) || []).forEach(function(p){ if (String(p.id) === String(opt.id)) pl = p; });
        if (!pl){ toastMain('未找到该本地歌单'); return; }
        pl.tracks = pl.tracks || [];
        if (pl.tracks.some(function(t){ return String(t && (t.key || t.bvid)) === String(key); })){ toastMain('这首歌已在该歌单中'); return; }
        var tObj = trackObjOfKeyMain(key); if (tObj) pl.tracks.push(tObj);
        pl.updatedAt = Date.now();
        saveLpListsMain();
        toastMain('已把当前曲加入「' + opt.t + '」');
        selectPlaylistMain(opt.v, false); S.plBar.options = plOptionsMain();
      } else if (opt.kind === 'pm'){
        var obj = trackObjOfKeyMain(key); if (!obj){ toastMain('当前曲目信息不完整'); return; }
        fetch('/api/playmodes/edit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: opt.id, action: 'add_items', items: [obj] }), cache: 'no-store' })
          .then(function(r){ return r.json(); })
          .then(function(j){
            toastMain(j && j.ok !== false ? ('已加入' + (opt.id === 'karaoke' ? 'K歌歌单' : '屏保歌单')) : ('加入失败：' + ((j && j.error) || '')));
            S.plCache && delete S.plCache[opt.v];
            selectPlaylistMain(opt.v, true);
          }).catch(function(e){ toastMain('加入失败：网络错误'); });
      } else {
        toastMain('收藏夹/主题歌单请用原生收藏管理；「＋当前曲加入此单」支持本地歌单与 K 歌/屏保歌单');
      }
    });
  }

  function plRemoveKeyMain(k){
    var key = String(k || curKeySafe() || ''); if (!key) return;
    withSelectedPlMain(function(opt){
      if (opt.kind === 'lpl'){
        var pl = null; ((M() && M().lpLists) || []).forEach(function(p){ if (String(p.id) === String(opt.id)) pl = p; });
        if (!pl) return;
        pl.tracks = (pl.tracks || []).filter(function(t){ return String(t && (t.key || t.bvid)) !== String(key); });
        pl.updatedAt = Date.now();
        saveLpListsMain();
        toastMain('已从「' + (pl.name || '') + '」移出');
        S.plBar.options = plOptionsMain();
        selectPlaylistMain(opt.v, false);
      } else if (opt.kind === 'pm'){
        fetch('/api/playmodes/edit', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind: opt.id, action: 'remove', key: key }), cache: 'no-store' })
          .then(function(r){ return r.json(); })
          .then(function(j){
            toastMain(j && j.ok !== false ? '已从歌单移出（当前播放队列不受影响）' : ('移出失败：' + ((j && j.error) || '')));
            S.plCache && delete S.plCache[opt.v];
            selectPlaylistMain(opt.v, true);
          }).catch(function(){ toastMain('移出失败：网络错误'); });
      } else {
        toastMain('收藏夹移除请在原生收藏夹管理中操作（避免误删你的账号收藏）');
      }
    });
  }

  function setLyricUiMain(patch){
    if (!patch) return;
    if (patch.mode && ['stack', 'lr', 'fill'].indexOf(patch.mode) >= 0) S.lyrMode = patch.mode;
    if (patch.cy != null && isFinite(Number(patch.cy))) S.lyrCy = clamp(Number(patch.cy), 16, 84);
    if (patch.fx && ['fade', 'pop', 'glow', 'none'].indexOf(patch.fx) >= 0) S.lyrFx = patch.fx;
    try{ lsSetRaw('bm_ktv_w26_lyric', JSON.stringify({ mode: S.lyrMode, cy: S.lyrCy, fx: S.lyrFx })); }catch(e){}
    var root = $('bmKtv24Root');
    if (root) applyLyricUiDom(root, { lyrMode: S.lyrMode, lyrCy: S.lyrCy, lyrFx: S.lyrFx });
    schedulePopPush(40);
  }

  function runMainAction(action, val){
    val = val || {};
    try{
      S.actionLog = S.actionLog || [];
      S.actionLog.push({ a: action, v: val.kind || val.val || val.key || val.pid || (val.i != null ? val.i : ''), t: Date.now() });
      if (S.actionLog.length > 30) S.actionLog.shift();
    }catch(e){}
    var a = audioEl(), m = M();
    try{
      switch(action){
        case 'playToggle': {
          var pbtn = ($('kv14Dock') && $('kv14Play')) || $('btnPlay');
          if (typeof window.togglePlay === 'function') window.togglePlay(); else if (pbtn) pbtn.click();
          setTimeout(syncMainChrome, 40); schedulePopPush(60); break;
        }
        case 'prev': case 'next': {
          S.switchingUntil = Date.now() + 1000;
          var navB = (action === 'next' ? $('kv14Next') : $('kv14Prev')) || (action === 'next' ? $('btnNext') : $('btnPrev'));
          if (typeof window.advance === 'function') window.advance(action === 'next' ? 1 : -1);
          else if (navB) navB.click();
          setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 140); break;
        }
        case 'restart': { var rB = $('kv14Restart') || $('btnKtvRestart'); if (typeof window.ktvRestart === 'function') window.ktvRestart(); else if (rB) rB.click(); schedulePopPush(60); break; }
        case 'ktvSkip': {
          S.switchingUntil = Date.now() + 1000;
          var sB = $('kv14Skip') || $('btnKtvNext'); if (typeof window.ktvSkip === 'function') window.ktvSkip(); else if (sB) sB.click();
          setTimeout(function(){ pushW24Snapshot(true); }, 150); break;
        }
        case 'seek':
          if (a){ try{ a.currentTime = clamp(val.val, 0, isFinite(a.duration) && a.duration > 0 ? a.duration : 86400); }catch(e){} }
          try{ if (window.BmLyricCore) window.BmLyricCore.kick(true); }catch(e){}
          schedulePopPush(30); break;
        case 'accomp': switchAccompMain(val.kind || 'orig'); break;
        case 'lyric': setLyricScopeMain(typeof val.on === 'boolean' ? val.on : !S.lyricOn); break;
        case 'speed':
          setSpeedMain(val.val); break;
        case 'pitchKeep':
          if ($('btnTempoPitch')) $('btnTempoPitch').click(); else S.pitchKeepFallback = !S.pitchKeepFallback;
          setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 60); break;
        case 'tempoReset':
          resetTempoMain(); break;
        case 'coverStyle':
          if (val.val === 'auto') S.covFollow = true; else S.covFollow = false;
          if (window.__bmKtvW18 && window.__bmKtvW18.setStyle) window.__bmKtvW18.setStyle(val.val === 'auto' ? 'auto' : val.val, true);
          /* 切样式不重置用户摆好的位置 */
          applyCoverLayout(false); syncMainChrome(); pushW24Snapshot(true); break;
        case 'coverCycle':
          if (window.__bmKtvW18 && window.__bmKtvW18.cycleStyle) window.__bmKtvW18.cycleStyle();
          applyCoverLayout(false); syncMainChrome(); pushW24Snapshot(true); break;
        case 'coverShowToggle': case 'coverShow':
          S.coverShow = action === 'coverShow' ? (typeof val.val === 'boolean' ? val.val : val.val === '1') : !S.coverShow;
          S.coverGeomSig = ''; applyCoverLayout(true); syncMainChrome(); pushW24Snapshot(true); break;
        case 'bgOn': setUnifiedBgOnMain(val.val); break;
        case 'bgStyle': setUnifiedBgStyleMain(val.val); break;
        case 'bgAlpha': buildW18Ctl('set', { f: 'bgAlpha', value: clamp(val.val, 10, 100) }); S.routeDirty = true; schedulePopPush(100); break;
        case 'stageStyle': {
          S.stageManualGl = isGlStyle(val.val); S.bgPriorityManual = false; S.bgManualOn = false;
          var did = buildW18Ctl('set', { f: 'stage', value: String(val.val || 'off') });
          if (!did && window.__bmW2Fx && window.__bmW2Fx.select) window.__bmW2Fx.select(String(val.val || 'off'));
          S.routeDirty = true; S.lastRouteAt = 0;
          setTimeout(function(){ routeUnifiedMasters(true); syncMainChrome(); pushW24Snapshot(true); }, 60);
          break;
        }
        case 'stageBg': {
          var didB = buildW18Ctl('set', { f: 'stageBg', value: String(val.val || 'mvblur') });
          if (!didB){ var bs = $('fxBgModeSel'); if (bs){ bs.value = val.val; bs.dispatchEvent(new Event('change', { bubbles: true })); } }
          applyLayersBothBridge();
          S.routeDirty = true; S.lastRouteAt = 0;
          setTimeout(function(){ routeUnifiedMasters(true); syncMainChrome(); pushW24Snapshot(true); }, 40);
          break;
        }
        case 'lyrScale':
          S.lyrScale = clamp(val.val || 100, 70, 150) / 100;
          if (window.__bmKtvW18 && window.__bmKtvW18.applyLyrScale) window.__bmKtvW18.applyLyrScale(Math.round(S.lyrScale * 100));
          var r0 = $('bmKtv24Root'); if (r0) r0.style.setProperty('--bm24-lfs', S.lyrScale.toFixed(3));
          schedulePopPush(80); break;
        case 'offset': {
          var rng = $('rngKtvOffset');
          if (rng){ rng.value = String(Number(val.val) || 0); rng.dispatchEvent(new Event('input', { bubbles: true })); if (val.commit) rng.dispatchEvent(new Event('change', { bubbles: true })); }
          else if (window.__bmLyrBridge && window.__bmLyrBridge.setKtvOffset) window.__bmLyrBridge.setKtvOffset(Number(val.val) || 0);
          schedulePopPush(40); break;
        }
        case 'phon':
          try{ if (window.__bmLyrBridge && window.__bmLyrBridge.setPhon){ var onNow = window.BmLyricCore ? !!window.BmLyricCore.state.phonOn : false; window.__bmLyrBridge.setPhon(!onNow); } }catch(e){}
          if (window.BmLyricCore) window.BmLyricCore.kick(true);
          syncMainChrome(); pushW24Snapshot(true); break;
        case 'trad':
          if ($('btnKtvScript')) $('btnKtvScript').click();
          try{ if (window.BmLyricCore) window.BmLyricCore.kick(true); }catch(e){}
          pushW24Snapshot(true); break;
        case 'quality': {
          var sel = val.which === 'a' ? $('selMvA') : $('selMvQ');
          if (sel){ sel.value = String(val.val); sel.dispatchEvent(new Event('change', { bubbles: true })); }
          var qp = $('mvQPop'); if (qp) qp.classList.add('hidden');
          pushW24Snapshot(true); break;
        }
        case 'mixerPreset': {
          var realB = document.querySelector('#mixerPop .mxr-preset[data-pid="' + String(val.pid || 'off').replace(/"/g, '') + '"]');
          if (realB) realB.click();
          var mp = $('mixerPop'); if (mp) mp.classList.add('hidden');
          pushW24Snapshot(true); break;
        }
        case 'mixerBand': {
          var ri = document.querySelector('#mixerPop input[data-bi="' + clamp(val.i, 0, 9) + '"]');
          if (ri){ ri.value = String(val.val); ri.dispatchEvent(new Event('input', { bubbles: true })); }
          var mp2 = $('mixerPop'); if (mp2) mp2.classList.add('hidden');
          schedulePopPush(40); break;
        }
        case 'mixerPre':
          if ($('mxrPre')){ $('mxrPre').value = String(val.val); $('mxrPre').dispatchEvent(new Event('input', { bubbles: true })); }
          schedulePopPush(40); break;
        case 'mixerComp':
          if ($('mxrComp')){ $('mxrComp').checked = !!val.val; $('mxrComp').dispatchEvent(new Event('change', { bubbles: true })); }
          pushW24Snapshot(true); break;
        case 'mixerReset':
          if ($('mxrReset')) $('mxrReset').click();
          pushW24Snapshot(true); break;
        case 'ktvAutoAccompSet':
          if (typeof window.setKtvAutoSwitchAccomp === 'function') window.setKtvAutoSwitchAccomp(!!val.on, { fromUi: true });
          pushW24Snapshot(true); break;
        case 'ktvVoicePromptSet':
          if (typeof window.setKtvVoicePrompt === 'function') window.setKtvVoicePrompt(!!val.on);
          pushW24Snapshot(true); break;
        case 'accPref':
          if ($('selKtvAudio')){ $('selKtvAudio').value = String(val.val || 'auto'); $('selKtvAudio').dispatchEvent(new Event('change', { bubbles: true })); }
          pushW24Snapshot(true); break;
        case 'mvPref':
          if ($('selKtvMv')){ $('selKtvMv').value = String(val.val || 'orig'); $('selKtvMv').dispatchEvent(new Event('change', { bubbles: true })); }
          pushW24Snapshot(true); break;
        case 'vol':
          var volEl = $('vol');
          if (volEl){ volEl.value = String(clamp(val.val, 0, 1)); volEl.dispatchEvent(new Event('input', { bubbles: true })); }
          else if (a) a.volume = clamp(val.val, 0, 1);
          schedulePopPush(60); break;
        case 'queuePlay':
          S.switchingUntil = Date.now() + 1200;
          if (m && m.playIndex) m.playIndex(parseInt(val.i, 10), true);
          setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 120); break;
        case 'queueAct':
          try{ queueRowActionBridge(String(val.act || ''), parseInt(val.i, 10)); }catch(e){ logErr(e); }
          syncMainChrome(); pushW24Snapshot(true); break;
        case 'playKey':
          playKeyMain(String(val.key || '')); break;
        case 'search':
          performSearchMain(val.q != null ? String(val.q) : '', String(val.scope || S.orderScope || 'local')); break;
        case 'searchScope':
          S.orderScope = val.scope === 'online' ? 'online' : 'local';
          if (S.orderQuery || S.orderScope === 'local') performSearchMain(S.orderQuery, S.orderScope);
          break;
        case 'lyricSrc':
          openMainSheet('lyric');
          fetchLyricSourcesMain('', val.plats || null);
          break;
        case 'openAccomp':
          openMainSheet('accomp'); break;
        case 'openFx':
          openMainSheet('fx'); break;
        case 'lyricUi':
          setLyricUiMain(val); pushW24Snapshot(true); break;
        case 'lyricModeCycle': {
          var lmArr = ['stack', 'lr', 'fill'], lmIdx = (lmArr.indexOf(S.lyrMode) + 1) % lmArr.length;
          setLyricUiMain({ mode: lmArr[lmIdx] }); pushW24Snapshot(true); break;
        }
        case 'contrastToggle': {
          try{
            var curInv = false, lsb = window.__bmLyrBridge && window.__bmLyrBridge.LS;
            if (lsb) curInv = (lsb.get('sub_contrast', 'theme') === 'invert');
            else curInv = (localStorage.getItem('bm_sub_contrast') === '"invert"');
            if (typeof setSubCfg === 'function') setSubCfg('contrast', curInv ? 'theme' : 'invert', false);
            else if (typeof window.setSubCfg === 'function') window.setSubCfg('contrast', curInv ? 'theme' : 'invert', false);
          }catch(e){ logErr(e); }
          syncMainChrome(); pushW24Snapshot(true); break;
        }
        case 'barPin': {
          S.barPin = (typeof val.on === 'boolean') ? val.on : !S.barPin;
          lsSetRaw('bm_ktv_w26_bar_pin', S.barPin ? '1' : '0');
          if (S.barPin && S._barShowFn) S._barShowFn();
          else if (S._barScheduleFn) S._barScheduleFn(450);
          syncMainChrome(); pushW24Snapshot(true); break;
        }
        case 'reverseToggle': toggleReverseMain(); break;
        case 'accompAutoBili':
          switchAccompMain('bili'); break;
        case 'accompAutoLoad':
          if (curKeySafe() && (S._accompAutoForKey !== curKeySafe() || !(S.accompState.items || []).length)){
            S._accompAutoForKey = curKeySafe();
            fetchAccompListMain('', true);
          } else { renderMainLists(true); pushW24Snapshot(true); }
          break;
        case 'accompSearch': fetchAccompListMain(val.q != null ? String(val.q) : '', false); break;
        case 'accompUse': accompUseMain(parseInt(val.index, 10) || 0); break;
        case 'accompPlayIdx': accompPlayIdxMain(parseInt(val.index, 10) || 0); break;
        case 'addKey': {
          var akKey = String(val.key || '');
          if (akKey){
            var mA = M();
            try{ if (mA && mA.byKey && !mA.byKey.get(akKey) && S.itemCache && S.itemCache[akKey]) mA.registerOnlineTracks([S.itemCache[akKey]]); }catch(e){}
            var cntA = appendKeysMain([akKey]);
            if (cntA) toastMain('已加入待播队列：' + String((mA && mA.byKey.get(akKey) || {}).title || akKey).slice(0, 20));
          }
          break;
        }
        case 'plRefreshOpts': {
          S.plBar.options = plOptionsMain(); S.plBar.v = (S.plBar.v || 0) + 1;
          renderMainLists(true); pushW24Snapshot(true); break;
        }
        case 'plSelect': selectPlaylistMain(String(val.v || ''), false); break;
        case 'plRefresh':
          S.plBar.options = plOptionsMain();
          if (S.plBar.sel) selectPlaylistMain(S.plBar.sel, true); else { renderMainLists(true); pushW24Snapshot(true); }
          break;
        case 'plPlay':
          withSelectedPlMain(function(opt, keys, ctx){
            if (!keys.length){ toastMain('该歌单暂无可播放曲目'); return; }
            var mP = M(); S.switchingUntil = Date.now() + 1600;
            try{ if (mP && mP.replaceQueuePlay) mP.replaceQueuePlay(keys, ctx || null, 0); }catch(e){ logErr(e); }
            toastMain('开始播放歌单（' + keys.length + ' 首）');
            setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 200);
          });
          break;
        case 'plAppend':
          withSelectedPlMain(function(opt, keys){
            if (!keys.length){ toastMain('该歌单为空'); return; }
            var n = appendKeysMain(keys);
            toastMain('已把歌单 ' + n + ' 首加入待播队列尾部');
          });
          break;
        case 'plAddCur': plAddCurMain(); break;
        case 'plRemoveCur': plRemoveKeyMain(curKeySafe()); break;
        case 'plRemoveKey': plRemoveKeyMain(String(val.key || '')); break;
        case 'ktvCoverSet': {
          if (val && isFinite(Number(val.x)) && isFinite(Number(val.y)) && isFinite(Number(val.size))){
            S.ktvCov = { manual: val.manual !== false, x: Number(val.x), y: Number(val.y), size: Number(val.size) };
            try{ if (window.__bmW14K && window.__bmW14K.setCover) window.__bmW14K.setCover({ x: S.ktvCov.x, y: S.ktvCov.y, size: S.ktvCov.size, manual: true }); }catch(e){}
            S.coverGeomSig = ''; applyCoverLayout(true); saveKtvCov();
            pushW24Snapshot(true);
          }
          break;
        }
        case 'ktvCoverSize': setKtvCoverSizeMain(val.val, val.commit); break;
        case 'ktvCovReset':
          S.ktvCov = { manual: false }; S.coverGeomSig = ''; applyCoverLayout(true); saveKtvCov(); pushW24Snapshot(true); break;
        case 'layoutAutoToggle': {
          var saA = window.__bmStageAuto;
          if (saA && saA.setLayoutAuto){
            var curLa = true; try{ curLa = saA.get().layoutAuto !== false; }catch(e){}
            saA.setLayoutAuto(!curLa);
          }
          setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 80); break;
        }
        case 'intensitySet': {
          if (window.__bmStageAuto && window.__bmStageAuto.setIntensity) window.__bmStageAuto.setIntensity(clamp(val.val, 0, 2));
          setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 80); break;
        }
        case 'partAutoToggle': {
          var pKey = String(val.part || 'ring');
          var saP = window.__bmStageAuto;
          if (saP && saP.setPartAuto){
            var curPA = true; try{ curPA = saP.getPartAuto(pKey) !== false; }catch(e){}
            saP.setPartAuto(pKey, !curPA);
          }
          setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 80); break;
        }
        case 'ringToggle': setRingOnMain(); break;
        case 'ringLen': setRingLenMain(val.val); break;
        case 'lyricSrcProbe': fetchLyricSourcesMain(val.q != null ? String(val.q) : '', val.plats || null); break;
        case 'lplatChange': {
          var lpPlat = String(val.plat || ''), lpOn = !!val.on;
          var arrP = (S.lyricSrcState.plats || []).slice(), ixP = arrP.indexOf(lpPlat);
          if (lpOn && ixP < 0) arrP.push(lpPlat);
          if (!lpOn && ixP >= 0) arrP.splice(ixP, 1);
          S.lyricSrcState.plats = arrP; S.lyricSrcState.v++; saveLPlatsMain();
          try{ var cbP = document.querySelector('.lp-plat[value="' + lpPlat.replace(/"/g, '') + '"]'); if (cbP) cbP.checked = lpOn; }catch(e){}
          renderMainLists(true); pushW24Snapshot(true); break;
        }
        case 'pickLyricSource': pickLyricSourceMain(val); break;
        case 'lyricCands': fetchLyricCandsMain(String(val.src || '')); break;
        case 'pickLyricCandidate': {
          try{
            if (typeof pickLyricCandidate === 'function') pickLyricCandidate(String(val.src || ''), String(val.cid || ''), String(val.title || ''), String(val.timeOk == null ? '1' : val.timeOk));
            else if (typeof window.pickLyricCandidate === 'function') window.pickLyricCandidate(String(val.src || ''), String(val.cid || ''), String(val.title || ''), String(val.timeOk == null ? '1' : val.timeOk));
          }catch(e){ logErr(e); }
          setTimeout(function(){ pushW24Snapshot(true); }, 800); break;
        }
        case 'retract':
          redockMain(); pushW24Snapshot(true); break;
        case 'exitKtv':
          redockMain();
          if ($('btnMvClose')) $('btnMvClose').click();
          setTimeout(function(){ deactivateMain('exit-remote'); }, 30); break;
      }
    }catch(e){ logErr(e); }
  }

  function playKeyMain(key){
    var m = M(); if (!m || !key) return;
    try{
      S.itemCache = S.itemCache || {};
      var it = (m.byKey && m.byKey.get(key)) || S.itemCache[key] || null;
      if (!it && m.registerOnlineTracks){ m.registerOnlineTracks([{ key: key, bvid: key, title: key, type: 2 }]); it = m.byKey.get(key); }
      if (!it) return;
      S.switchingUntil = Date.now() + 1500;
      // 优先走原生的「点歌插到下一首并立即播放」公开函数 BmPlayAdhoc（内部保留原队列、原队列函数 playIndex）
      if (window.BmPlayAdhoc && String(it.bvid || key) === String(it.key || key)){
        var played = window.BmPlayAdhoc({ key: it.key || key, bvid: it.bvid || key, title: it.title || key, upper: it.upper || '', cover: it.cover || '', duration: Number(it.duration) || 0, type: 2, valid: true });
        if (!played){ var qi0 = (m.queue || []).indexOf(key); if (qi0 >= 0 && m.playIndex) m.playIndex(qi0, true); }
      } else {
        var q = Array.prototype.slice.call(m.queue || []);
        var qi = Number(m.qIndex) || 0, exist = q.indexOf(key), target;
        if (exist >= 0){ m.playIndex(exist, true); }
        else {
          target = Math.min(q.length, Math.max(0, qi + 1)); q.splice(target, 0, key);
          if (m.replaceQueuePlay) m.replaceQueuePlay(q, null, target);
        }
      }
      try{ if (typeof toast === 'function') toast('已点唱：' + String(it.title || key).slice(0, 24), 1800); }catch(e){}
      setTimeout(function(){ pushW24Snapshot(true); }, 160);
      setTimeout(function(){ syncMainChrome(); pushW24Snapshot(true); }, 700);
    }catch(e){ logErr(e); }
  }

  var searchSeq = 0;
  function performSearchMain(q, scope){
    var m = M();
    S.itemCache = S.itemCache || {};
    q = String(q || '').trim(); scope = scope === 'online' ? 'online' : 'local';
    S.orderQuery = q; S.orderScope = scope;
    var mySeq = ++searchSeq;
    S.searchState = { v: (S.searchState.v || 0) + 1, q: q, scope: scope, busy: scope === 'online', items: S.searchState.items || [] };
    renderMainLists(true);
    pushW24Snapshot(true);
    if (scope === 'online'){
      if (!q){ S.searchState = { v: S.searchState.v + 1, q: '', scope: 'online', busy: false, items: [] }; renderMainLists(true); pushW24Snapshot(true); return; }
      var p = null;
      try{ if (typeof hpOnlineSearch === 'function') p = hpOnlineSearch(q); }catch(e){}
      if (!p) p = fetch('/api/search/online?q=' + encodeURIComponent(q), { cache: 'no-store' }).then(function(r){ return r.json(); }).then(function(j){ return { videos: (j && j.videos) || [] }; });
      Promise.resolve(p).then(function(d){
        if (mySeq !== searchSeq) return;
        var vids = (d && d.videos) || [], keys = [], m = M();
        try{ if (m && m.registerOnlineTracks) keys = m.registerOnlineTracks(vids) || []; }catch(e){}
        var items = [];
        vids.forEach(function(v, i){
          var k = keys[i] || (v && (v.key || v.bvid)); if (!k) return;
          var it = null; try{ it = m && m.byKey.get(k); }catch(e){}
          items.push({ key: k, title: (it && it.title) || v.title || k, upper: (it && it.upper) || v.upper || v.author || '', cover: (it && it.cover) || v.cover || v.pic || '', duration: Number((it && it.duration) || v.duration) || 0 });
        });
        items.slice(0, 80).forEach(function(it){ S.itemCache[it.key] = it; });
        S.searchState = { v: S.searchState.v + 1, q: q, scope: 'online', busy: false, items: items.slice(0, 80) };
        renderMainLists(true); pushW24Snapshot(true);
      }).catch(function(err){
        if (mySeq !== searchSeq) return;
        S.searchState = { v: S.searchState.v + 1, q: q, scope: 'online', busy: false, items: [], error: String((err && err.message) || err || '网络错误').slice(0, 80) };
        renderMainLists(true); pushW24Snapshot(true);
      });
      return;
    }
    var toks = q.toLowerCase().split(/\s+/).filter(Boolean), items = [];
    try{
      if (m && m.byKey){
        m.byKey.forEach(function(it){
          if (!it || !it.key || it.valid === false || items.length >= 120) return;
          var hay = ((it.title || '') + ' ' + (it.upper || '') + ' ' + (it.tname || '')).toLowerCase();
          for (var j = 0; j < toks.length; j++) if (hay.indexOf(toks[j]) < 0) return;
          var itemObj = { key: it.key, title: it.title || it.key, upper: it.upper || '', cover: it.cover || it.pic || '', duration: Number(it.duration) || 0 };
          S.itemCache[it.key] = it;
          items.push(itemObj);
        });
      }
    }catch(e){ logErr(e); }
    S.searchState = { v: S.searchState.v + 1, q: q, scope: 'local', busy: false, items: items };
    renderMainLists(true); pushW24Snapshot(true);
  }

  function renderMainLists(force){
    var root = $('bmKtv24Root'); if (!root) return;
    if (force) root.querySelectorAll('[data-bm24-queue-list], [data-bm24-search-list], [data-bm24-acc-list], [data-bm24-lsrc-list], [data-bm24-lcand-list], [data-bm24-pl-list]').forEach(function(el){ el.removeAttribute('data-sig'); });
    var m = M(), items = [];
    try{
      if (m){ var q = m.queue || []; for (var i = 0; i < Math.min(q.length, 500); i++){ var it = m.byKey.get(q[i]); if (it) items.push({ key: it.key, title: it.title, upper: it.upper, duration: it.duration, cover: it.cover || it.pic || '' }); } }
    }catch(e){}
    renderQueueListDom(root, items, m ? m.qIndex : -1, S.qFilter, curKeySafe());
    renderSearchListDom(root, S.searchState, S.orderQuery);
    renderAccompListDom(root, S.accompState);
    renderLyricSrcDom(root, S.lyricSrcState);
    renderPlBarDom(root, S.plBar);
  }

  function syncMainChrome(){
    var root = $('bmKtv24Root'); if (!root || !S.active) return;
    var m = M(), key = curKeySafe(), it = null;
    try{ if (m && key) it = m.byKey.get(key); }catch(e){}
    setTxt(root.querySelector('[data-bm24-title]'), (it && it.title) || key || '未在播放');
    var kind = accKind(), mapped = kind === 'bili_pick' ? 'bili' : kind, busy = isBusyAcc();
    setTxt(root.querySelector('[data-bm24-sub]'), ((it && it.upper) ? it.upper + ' · ' : '') + (busy ? '伴奏准备中…' : '移动端 K 歌单舞台'));
    root.querySelectorAll('[data-bm24-accomp]').forEach(function(b){
      var k = b.getAttribute('data-bm24-accomp');
      setOn(b, k === mapped);
      b.classList.toggle('bm24-busy', busy && (S.accAsked || mapped) === k);
    });
    var as = root.querySelector('[data-bm24-acc-status]');
    var names = { orig: '原唱人声', local: '本机消音伴奏', bili: 'B站原版伴奏' };
    var statusTxt = busy
      ? ((S.accAsked || window.__instPendingKind) === 'bili' ? '正在搜索 B 站原版伴奏…' : '正在准备本机消音伴奏…')
      : ('当前：' + (names[mapped] || '原唱人声') + (mapped === 'bili' && Date.now() - S.accAskedAt < 6000 && S.accAsked === 'bili' ? ' ✓' : ''));
    setTxt(as, statusTxt);

    var speed = 1;
    try{ if (window.__bmTempo && window.__bmTempo.getState) speed = Number(window.__bmTempo.getState().speed) || 1; }catch(e){}
    var pk = true; try{ pk = lsGetRaw('bm_tempo_pitch') !== '0'; }catch(e){}
    root.querySelectorAll('[data-bm24-speed]').forEach(function(b){ setOn(b, Math.abs(Number(b.getAttribute('data-bm24-speed')) - speed) < 0.01); });
    var kp = root.querySelector('[data-bm24-act="pitchKeep"]'); if (kp){ setOn(kp, pk); setTxt(kp, pk ? '保调' : '变调'); }

    var qcount = 0; try{ qcount = m && m.queue ? m.queue.length : 0; }catch(e){}
    root.querySelectorAll('[data-bm24-qcount]').forEach(function(b){ setTxt(b, String(qcount)); });

    var lb = $('bm24LyricBtn');
    if (lb){ setTxt(lb, S.lyricOn ? '歌词 开' : '歌词 关'); setOn(lb, S.lyricOn); lb.setAttribute('aria-pressed', S.lyricOn ? 'true' : 'false'); }
    try{
      var la = window.__bmLyricScope;
      if (la && typeof la.get === 'function'){
        var lv = la.get('ktv');
        if (typeof lv === 'boolean' && lv !== S.lyricOn) S.lyricOn = lv;
      }
    }catch(e){}
    root.classList.toggle('bm24-lyrics-off', !S.lyricOn);
    if (lb){ setTxt(lb, S.lyricOn ? '歌词 开' : '歌词 关'); setOn(lb, S.lyricOn); lb.setAttribute('aria-pressed', S.lyricOn ? 'true' : 'false'); }

    var w18st = window.__bmKtvW18 && window.__bmKtvW18.state ? window.__bmKtvW18.state() : null;
    S.covFollow = !(w18st && w18st.pref);
    var eff = fxEffective();
    syncDrawerWidgets(root, {
      coverMode: (w18st && w18st.mode) || eff.coverStyle || 'plain', covFollow: S.covFollow, coverShow: S.coverShow,
      bgOn: eff.bgOn, bgStyle: eff.bgStyle, bgAlpha: eff.bgAlpha, stageBg: eff.stageBg, stageStyle: eff.stage,
      bgStyleOptions: bgOptions(), stageOptions: stageOptions(), lyrScale: S.lyrScale,
      offset: (function(){ try{ return Number(window.__bmMain.ktvOffset) || 0; }catch(e){ return 0; } })(),
      qvOptions: selectBrief($('selMvQ')), qaOptions: selectBrief($('selMvA')),
      qv: ($('selMvQ') || {}).value || 'auto', qa: ($('selMvA') || {}).value || 'auto',
      mixer: mixerSnapshot(), speed: (S.speedOver3 > 3 ? S.speedOver3 : speed), pitchKeep: pk,
      reverse: (function(){ try{ return !!(window.__bmTempo && window.__bmTempo.getState().reverse); }catch(e){ return false; } })(),
      accPref: ($('selKtvAudio') || {}).value || 'auto', mvPref: ($('selKtvMv') || {}).value || 'orig',
      volume: (function(){ var a = audioEl(); return a ? Number(a.volume) : 0.8; })(),
      lyrMode: S.lyrMode, lyrCy: S.lyrCy, lyrFx: S.lyrFx, ktvCov: S.ktvCov,
      phonOn: !!(window.BmLyricCore && window.BmLyricCore.state && window.BmLyricCore.state.phonOn),
      tradOn: (function(){ try{ var L = window.__bmLyrBridge && window.__bmLyrBridge.LS; return L ? !!L.get('ktv_trad', false) : false; }catch(e){ return false; } })(),
      contrast: (function(){ try{ var L2 = window.__bmLyrBridge && window.__bmLyrBridge.LS; return L2 ? (L2.get('sub_contrast', 'theme') === 'invert') : false; }catch(e){ return false; } })(),
      fxAuto: (function(){
        var out = { layoutAuto: true, intensity: 1, partAuto: { ring:true, bgfx:true, cover:true, lyric:true }, ringOn: true, ringLen: 36 };
        try{
          var sa = window.__bmStageAuto;
          if (sa){
            var gst = sa.get();
            out.layoutAuto = gst.layoutAuto !== false;
            out.intensity = sa.getIntensity ? Number(sa.getIntensity()) : Number(gst.intensity || 1);
            out.partAuto = sa.getPartAuto ? sa.getPartAuto() : (gst.partAuto || out.partAuto);
          }
          var rs = $('fxStageArtSel'); out.ringOn = !!(rs && rs.value && rs.value !== 'off');
          var rr = document.querySelector('#layerPanelMount [data-lrng="ringLen"][data-lscope="fx"]'); if (rr && rr.value) out.ringLen = Number(rr.value);
        }catch(e){}
        return out;
      })(),
      accomp: S.accompState, lyricSrc: S.lyricSrcState, plBar: S.plBar, orderScope: S.orderScope
    });
    applyLyricUiDom(root, { lyrMode: S.lyrMode, lyrCy: S.lyrCy, lyrFx: S.lyrFx });
    var winEl = $('mvWin');
    if (winEl) winEl.classList.toggle('bm24-cov-off', S.coverShow === false);
    syncDockBarWidgets(winEl, $('bmKtv24DockBar'), {
      barPin: S.barPin, coverShow: S.coverShow, qLen: qcount,
      playing: (function(){ var a = audioEl(); return !!(a && !a.paused && !a.ended); })(),
      lyricOn: S.lyricOn,
      phonOn: !!(window.BmLyricCore && window.BmLyricCore.state && window.BmLyricCore.state.phonOn),
      tradOn: (function(){ try{ var L3 = window.__bmLyrBridge && window.__bmLyrBridge.LS; return L3 ? !!L3.get('ktv_trad', false) : false; }catch(e){ return false; } })(),
      accKind: accKind(), sheetOpen: S.sheetOpen, sheetTab: S.sheetTab
    });
  }

  function openMainSheet(tab, scrollToQ){
    if (tab === 'queue'){ tab = 'order'; scrollToQ = true; }
    tab = ['order', 'lyric', 'accomp', 'fx', 'mix', 'look'].indexOf(tab) >= 0 ? tab : 'order';
    var root = ensureKtvStageDom(); if (!root) return;
    S.sheetOpen = true; S.sheetTab = tab;
    root.classList.add('bm24-sheet-open');
    var sh = root.querySelector('#bmKtv24Sheet'); if (sh) sh.setAttribute('aria-hidden', 'false');
    qsa('[data-bm24-tab]', root).forEach(function(b){ setOn(b, b.getAttribute('data-bm24-tab') === tab); b.setAttribute('aria-selected', b.getAttribute('data-bm24-tab') === tab ? 'true' : 'false'); });
    qsa('[data-bm24-pane]', root).forEach(function(p){ p.classList.toggle('on', p.getAttribute('data-bm24-pane') === tab); });
    qsa('[data-bm24-nav]', root).forEach(function(b){ setOn(b, b.getAttribute('data-bm24-nav') === tab); });
    if (S._barShowFn) S._barShowFn();
    if (tab === 'order'){
      S.plBar.options = plOptionsMain(); S.plBar.v = (S.plBar.v || 0) + 1;
      if (S.searchState.scope !== S.orderScope || (!S.searchState.items.length && S.orderQuery)){
        performSearchMain(S.orderQuery, S.orderScope);
      }
    }
    if (tab === 'accomp' && !(S.accompState.items || []).length && !S.accompState.busy){
      S._accompAutoForKey = curKeySafe();
      fetchAccompListMain('', true);
    }
    renderMainLists(true); syncMainChrome();
    if (scrollToQ){
      setTimeout(function(){ try{ var qs = $('bmKtv24QueueSec'); if (qs) qs.scrollIntoView({ block: 'nearest', behavior: 'smooth' }); }catch(e){} }, 60);
    }
    pushW24Snapshot(false);
    if (window.__bmPlaybar && window.__bmPlaybar.closeMore) window.__bmPlaybar.closeMore();
  }

  function closeMainSheet(){
    S.sheetOpen = false;
    var root = $('bmKtv24Root');
    if (root){
      root.classList.remove('bm24-sheet-open');
      var sh = root.querySelector('#bmKtv24Sheet'); if (sh) sh.setAttribute('aria-hidden', 'true');
      qsa('[data-bm24-nav]', root).forEach(function(b){ setOn(b, false); });
    }
    if (S._barScheduleFn) S._barScheduleFn(520);
  }

  function bindRootMain(root){
    if (root.__bm24MainBound) return;
    root.__bm24MainBound = true;
    var thrT = 0, thrMap = {};
    var mainCtx = {
      getRoot: function(){ return $('bmKtv24Root'); },
      onLocalLyricUi: function(patch){ setLyricUiMain(patch); },
      onAction: function(act, val){
        if (act === 'closeSheet'){ closeMainSheet(); return; }
        if (act === 'exitEmbed'){ runMainAction('exitKtv', {}); return; }
        if (act === 'popout'){ openUnifiedPopMain(); return; }
        if (act === 'fsStage'){
          closeMainSheet();
          try{ if (window.__bmMain && window.__bmMain.openStage) window.__bmMain.openStage(); else if (typeof openFxStage === 'function') openFxStage(); }catch(e){ logErr(e); }
          S.routeDirty = true; setTimeout(function(){ syncSession(); routeUnifiedMasters(true); }, 100);
          return;
        }
        if (act === 'fullscreen'){
          try{ var w = $('mvWin'); if (!document.fullscreenElement){ if (w && w.requestFullscreen) w.requestFullscreen().catch(function(){}); } else if (document.exitFullscreen) document.exitFullscreen(); }catch(e){}
          return;
        }
        if (act === 'openAccomp'){ openMainSheet('accomp'); return; }
        if (act === 'openFx'){ openMainSheet('fx'); return; }
        runMainAction(act, val);
      },
      toggleSheet: function(tab){ if (S.sheetOpen && S.sheetTab === tab) closeMainSheet(); else openMainSheet(tab); },
      openSheet: openMainSheet,
      onSearchInput: function(v){
        S.orderQuery = v;
        if (S.orderScope !== 'local') return;
        if (thrT) clearTimeout(thrT);
        thrT = setTimeout(function(){ thrT = 0; performSearchMain(S.orderQuery, 'local'); }, 120);
      },
      onQueueFilter: function(v){ S.qFilter = v; renderMainLists(true); },
      throttledAction: function(a, v){
        thrMap[a] = v;
        if (thrT) return;
        thrT = setTimeout(function(){ thrT = 0; var m = thrMap; thrMap = {}; Object.keys(m).forEach(function(k){ runMainAction(k, m[k]); }); }, 90);
      }
    };
    S._mainSharedCtx = mainCtx;
    bindSharedEvents(root, mainCtx);
    var barM = ensureDockBar($('kv14Dock'));
    if (barM) bindSharedEvents(barM, mainCtx);
  }

  function openUnifiedPopMain(){
    try{
      initChannel();
      if (typeof window.openKtvPopWindow === 'function') window.openKtvPopWindow();
      else if ($('btnKtvPopOut')) $('btnKtvPopOut').click();
      setTimeout(function(){ pushW24Snapshot(true); pushNativeFull(); }, 200);
      setTimeout(function(){ pushW24Snapshot(true); pushNativeFull(); }, 800);
    }catch(e){ logErr(e); }
  }
  function pushNativeFull(){ try{ if (typeof pushKtvPopState === 'function') pushKtvPopState(true); }catch(e){} }

  function redockMain(){
    try{ if (typeof window.ktvPopSetDetached === 'function') window.ktvPopSetDetached(false); }catch(e){}
    nativePopByeBridge();
    var w = $('mvWin'); if (w && w.classList.contains('ktv-detached-hide')) w.classList.remove('ktv-detached-hide');
    try{ window.focus(); }catch(e){}
    syncSession();
  }

  function restoreGlIfMoved(){
    if (!S.glMoved) return;
    var gc = $('bmGlVizCanvas');
    S.glMoved = false;
    try{
      if (window.bmGlViz && window.bmGlViz.setHostOverride) window.bmGlViz.setHostOverride(false);
      if (gc){
        if (S.glPrevStyle != null) gc.setAttribute('style', S.glPrevStyle || '');
        else gc.removeAttribute('style');
        gc.removeAttribute('data-w24-glstyle');
        var st = $('fxStage');
        var wantParent = (st && st.classList.contains('on')) ? st : document.body;
        if (gc.parentNode !== wantParent) wantParent.appendChild(gc);
      }
    }catch(e){ logErr(e); }
    S.glPrevStyle = null; S.glOrigParent = null;
  }

  function deactivateMain(reason){
    if (!S.active) return;
    S.active = false; S.sheetOpen = false;
    var win = $('mvWin');
    if (win){
      win.classList.remove('bm24-on', 'bm24-sheet-open', 'bm24-under-fs', 'bm24-lyrics-off', 'bm24-cov-off', 'bm24-cov-dragging', 'bm24-bar-show', 'bm24-bar-pin', 'bm24-bar-hover');
      win.removeAttribute('data-stagebg');
      if (win.classList.contains('ktv-detached-hide')){
        nativePopByeBridge();
        try{ if (typeof window.ktvPopSetDetached === 'function') window.ktvPopSetDetached(false); }catch(e){}
        win.classList.remove('ktv-detached-hide');
      }
    }
    document.body.classList.remove('bm24-ktv-on');
    restoreGlIfMoved();
    if (S.bgSlotEl){
      try{
        if (window.__bmRenderBus && window.__bmRenderBus.unregisterSlot) window.__bmRenderBus.unregisterSlot(S.bgSlotEl);
        else if (S._slotUnreg) S._slotUnreg();
        if (S.bgSlotEl.parentNode) S.bgSlotEl.parentNode.removeChild(S.bgSlotEl);
      }catch(e){}
      S.bgSlotEl = null; S.bgSlotReg = false; S._slotUnreg = null;
    }
    try{ var oldRoot = $('bmKtv24Root'); if (oldRoot && oldRoot.parentNode) oldRoot.parentNode.removeChild(oldRoot); }catch(e){}
    try{ var qp = $('bm24QProxy'); if (qp && qp.parentNode) qp.parentNode.removeChild(qp); }catch(e){}
    try{ var bh = $('bmKtv24BarHot'); if (bh && bh.parentNode) bh.parentNode.removeChild(bh); }catch(e){}
    try{ if (S.barTimer){ clearTimeout(S.barTimer); S.barTimer = 0; } S._covDrag = null; S.barHover = false; S.barShow = true; }catch(e){}
    // 还原进入前的封面位置/手动开关偏好（不残留内联 important 覆盖）
    try{
      if (window.__bmW14K && S.coverPrev){
        window.__bmW14K.setCover(S.coverPrev);
        if (window.__bmW14K.setManual && typeof S.coverPrev.manual === 'boolean') window.__bmW14K.setManual(S.coverPrev.manual);
      }
    }catch(e){}
    try{ if (window.__bmKtvW18 && window.__bmKtvW18._tick) window.__bmKtvW18._tick(); }catch(e){}
    try{
      if (window.__bmUniKara && S.uBgPrev && window.__bmUniKara.getState().bgMode !== S.uBgPrev) window.__bmUniKara.setBgMode(S.uBgPrev);
    }catch(e){}
    S.uBgPrev = null; S.coverPrev = null; S.coverGeomSig = '';
    try{ if (window.__bmRenderBus && window.__bmRenderBus.refresh) window.__bmRenderBus.refresh(); }catch(e){}
    pushW24Snapshot(true);
  }

  function activateMain(){
    if (S.active || !mobileEnabled()) return;
    if (!nativeKtvOpen()) return;
    var win = $('mvWin'); if (!win) return;
    S.active = true;
    S.lastTrackKey = curKeySafe();
    try{ if (window.__bmW14K && window.__bmW14K.getCover) S.coverPrev = window.__bmW14K.getCover(); }catch(e){}
    try{
      if (window.__bmUniKara && window.__bmUniKara.getState){
        S.uBgPrev = window.__bmUniKara.getState().bgMode || 'mv';
        if (S.uBgPrev !== 'mv' || !$('ukCoverBox')) window.__bmUniKara.setBgMode('mv');
      }
    }catch(e){}
    if (!$('ukCoverBox')){ try{ if (window.__bmUniKara && window.__bmUniKara.setBgMode) window.__bmUniKara.setBgMode('mv'); }catch(e){} }

    win.classList.add('bm24-on');
    try{ if (window.__bmKtvW18 && window.__bmKtvW18._tick) window.__bmKtvW18._tick(); }catch(e){}
    document.body.classList.add('bm24-ktv-on');
    var root = ensureKtvStageDom();
    var eff = fxEffective();
    win.setAttribute('data-stagebg', eff.stageBg || 'mvblur');

    try{ if (window.__bmPlaybar){ window.__bmPlaybar.mount($('kv14Dock'), { scene: 'ktv' }); window.__bmPlaybar.closeMore(); } }catch(e){}
    try{ var kdA = $('kv14Dock'); if (kdA){ var bA = ensureDockBar(kdA); if (bA && S._mainSharedCtx) bindSharedEvents(bA, S._mainSharedCtx); installBarAutoHide(win, kdA, S, {}); } }catch(e){}
    try{ ensureBarHot(win); bindKtvCovGestures(win); }catch(e){}
    try{ if (S._barShowFn) S._barShowFn(); }catch(e){}
    try{ if (window.__bmW14K && window.__bmW14K.closeSheet) window.__bmW14K.closeSheet(); }catch(e){}
    closeLegacyFloating();
    if (window.__bmFxCtlW18 && window.__bmFxCtlW18.closeFx){ try{ window.__bmFxCtlW18.closeFx(); }catch(e){} }

    S.coverGeomSig = '';
    applyCoverLayout(true);
    setLyricScopeMain(S.lyricOn, true);
    openMainSheetSilenceReset();
    routeUnifiedMasters(true);
    syncMainChrome();
    try{ if (window.BmLyricCore) window.BmLyricCore.kick(true); }catch(e){}
    if (window.__bmRenderBus && window.__bmRenderBus.refresh){ try{ window.__bmRenderBus.refresh(); }catch(e){} }
    setTimeout(function(){ if (S.active){ applyCoverLayout(true); routeUnifiedMasters(true); syncMainChrome(); } }, 260);
    schedulePopPush(80);
  }
  function openMainSheetSilenceReset(){
    var root = $('bmKtv24Root'); if (!root) return;
    S.sheetOpen = false;
    root.classList.remove('bm24-sheet-open');
    var sh = root.querySelector('#bmKtv24Sheet'); if (sh) sh.setAttribute('aria-hidden', 'true');
  }
  function closeLegacyFloating(){
    ['accompPop', 'instMenu', 'mvQPop'].forEach(function(id){ var el = $(id); if (el) el.classList.add('hidden'); });
    var sh = $('kv14Sheet'); if (sh) sh.classList.remove('kv14-open');
    try{ if (window.__bmToggleMixer) window.__bmToggleMixer(false); }catch(e){}
    var mp = $('mixerPop'); if (mp) mp.classList.add('hidden');
  }

  function syncSession(){
    var enabled = mobileEnabled();
    var open = false;
    try{ open = nativeKtvOpen(); }catch(e){}
    if (!enabled){
      if (S.active) deactivateMain('fallback-off');
      return;
    }
    if (open && !S.active){ S.closedExplicitAt = 0; activateMain(); return; }
    if (!open && S.active){
      // playIndex 切歌会先 mvCloseCore 再 60ms 后 enterMv(true)：若曲目已变，保持会话 0 闪退
      var ck = curKeySafe();
      if (Date.now() < (S.switchingUntil || 0) || (ck && ck !== S.lastTrackKey && Date.now() - S.closedExplicitAt > 600)){
        S.lastTrackKey = ck;
        S.lastRouteAt = 0;
        schedulePopPush(150);
        return;
      }
      deactivateMain('native-closed'); return;
    }
    if (!S.active){
      if (S.routeDirty && Date.now() - S.lastRouteAt > 650) routeUnifiedMasters(false);
      return;
    }

    // 会话活跃期间：全屏舞台打开时把新 K 歌滑到全屏下层（不退出 K 歌会话），共享同一主源
    var win = $('mvWin');
    if (win){
      var under = fsStageOn();
      if (win.classList.contains('bm24-under-fs') !== under) win.classList.toggle('bm24-under-fs', under);
      var eff = fxEffective();
      var bgv = eff.stageBg || 'mvblur';
      if (win.getAttribute('data-stagebg') !== bgv) win.setAttribute('data-stagebg', bgv);
      var root = $('bmKtv24Root');
      if (root && root.parentNode !== $('mvBody')) ensureKtvStageDom();
      if (root && (!S.bgSlotEl || !S.bgSlotEl.isConnected)) ensureKtvStageDom();
      // W14/W16-P 若重建了 kv14Dock，确保仍挂载且播放键居中、旧按钮隐藏
      var kd = $('kv14Dock');
      if (kd && kd.parentNode !== win){ win.insertBefore(kd, $('mvResize') || null); }
      if (kd){ var kdBar = kd.querySelector('#bmKtv24DockBar'); if (!kdBar){ kdBar = ensureDockBar(kd); if (kdBar && S._mainSharedCtx) bindSharedEvents(kdBar, S._mainSharedCtx); } }
      if (!$('bmKtv24BarHot')) ensureBarHot(win);
      try{ if (window.__bmPlaybar && window.__bmPlaybar.closeMore && window.__bmPlaybar.getState){ var stp = window.__bmPlaybar.getState().ktv; if (stp && stp.moreOpen) window.__bmPlaybar.closeMore(); } }catch(e){}
    }
    // 时间轴 lyric 兜底（BmLyricCore 缺席时）
    if (!window.BmLyricCore){
      var root2 = $('bmKtv24Root'), a = audioEl(), lines = [];
      try{ lines = (window.__bmLyrBridge && window.__bmLyrBridge.lines) || []; }catch(e){}
      if (root2 && a && !detachedHide() && !stgHiddenUnderFs()) renderLyricView(root2, lines, Number(a.currentTime) || 0, 0, null, S.lyricOn);
    }
    applyCoverLayout(false);
    routeUnifiedMasters(false);
    syncMainChrome();

    // 独立窗口存活与重连：心跳过期且窗口句柄已关闭 → 自动收回内嵌
    var popAlive = (Date.now() - S.popHelloAt < 4200);
    if (S.popWinRef && !S.popWinRef.closed) popAlive = true;
    if (popAlive){
      if (Date.now() - S.lastPopPushAt > 650){ S.lastPopPushAt = Date.now(); pushW24Snapshot(false); }
    } else if (detachedHide()){
      nativePopByeBridge();
      try{ if (typeof window.ktvPopSetDetached === 'function') window.ktvPopSetDetached(false); }catch(e){}
      if (win) win.classList.remove('ktv-detached-hide');
    }
  }

  /* 包装 window.open：独立窗直接写同一套 W24 文档（拦截旧 buildKtvPopHtml，避免旧脚本/旧 rAF/旧 video 执行） */
  function buildPopShellHtml(){
    var cssEl = $('bmKtvW24Css'), jsEl = $('bmKtvW24Js');
    var cssTxt = cssEl ? cssEl.textContent : '';
    var jsTxt = jsEl ? jsEl.textContent : '';
    cssTxt = cssTxt.replace(/<\/style/gi, '<\\' + '/style');
    jsTxt = jsTxt.replace(/<\/script/gi, '<\\' + '/script');
    /* W44：把统一 K 歌歌词引擎（样式 + 脚本）一并写入独立窗，独立窗与主窗共用同一版式/切换形式 */
    var k44c = document.getElementById('bmW44KtvLyricCss'), k44j = document.getElementById('bmW44KtvLyricJs');
    var k44cTxt = k44c ? String(k44c.textContent || '').replace(/<\/style/gi, '<\\' + '/style') : '';
    var k44jTxt = k44j ? String(k44j.textContent || '').replace(/<\/script/gi, '<\\' + '/script') : '';
    /* LyricUnified Phase1：统一歌词 store + 切换形式/K歌译文行样式一并写入独立窗（与主窗共用同一逻辑与 LS） */
    var lucEl = document.getElementById('bmLyricUnifiedCss'), lujEl = document.getElementById('bmLyricUnifiedJs');
    var lucTxt = lucEl ? String(lucEl.textContent || '').replace(/<\/style/gi, '<\\' + '/style') : '';
    var lujTxt = lujEl ? String(lujEl.textContent || '').replace(/<\/script/gi, '<\\' + '/script') : '';
    /* W51 统一歌词服务：把服务层样式/脚本一并写入独立窗（独立窗与主窗共用同一行写入器 paintBm24Rows / core.paintRow） */
    var lsvcEl = document.getElementById('bmLyricServiceCss'), lsvjEl = document.getElementById('bmLyricServiceJs');
    var lscTxt = lsvcEl ? String(lsvcEl.textContent || '').replace(/<\/style/gi, '<\\' + '/style') : '';
    var lsjTxt = lsvjEl ? String(lsvjEl.textContent || '').replace(/<\/script/gi, '<\\' + '/script') : '';
    /* W62：K 歌独立窗（pop）与主窗共用同一套手动歌词颜色：读取主窗 W62 样式块与标记脚本，随壳一起写入 pop */
    var w62cEl = document.getElementById('bmW62LyrColorCss');
    var w62cTxt = w62cEl ? String(w62cEl.textContent || '') : '';
    var w62jEl = document.getElementById('bmW62PopMarkerJsSrc');
    var w62jTxt = w62jEl ? String(w62jEl.textContent || '') : '';
    var base = location.origin + '/';
    return '<!doctype html><html lang="zh-CN" data-bm24-popdoc="1"><head><meta charset="utf-8">'
      + '<base href="' + esc(base) + '"><meta name="viewport" content="width=device-width,initial-scale=1">'
      + '<title>K 歌舞台</title><style id="bmKtvW24Css">' + cssTxt + '</style>'
      + (k44cTxt ? '<style id="bmW44KtvLyricCss">' + k44cTxt + '</style>' : '')
      + (lucTxt ? '<style id="bmLyricUnifiedCss">' + lucTxt + '</style>' : '')
      + (lscTxt ? '<style id="bmLyricServiceCss">' + lscTxt + '</style>' : '')
      + (w62cTxt ? '<style id="bmW62LyrColorCss">' + w62cTxt + '</style>' : '')
      + '</head><body class="bm24-pop-body">'
      /* W63：独立窗内置全屏经典标准实例节点（与主窗 #fxStageText 完全同一组 id/类）；旧 .bm24-lyrics-box 已删 */
      + '<div id="fxStage" class="ktv-lyr-host bm-ktv2-on" aria-hidden="true"><div class="fxs-text" id="fxStageText">'
      + '<div class="fxs-title" id="fxStageTitle"></div>'
      + '<div class="fxs-cur bm-uni-cur" id="fxStageCur"><div class="fxs-univ-phon" id="fxStageCurPhon"></div><span class="fxs-univ-textwrap"><span class="fxs-lr-base fxs-univ-b" id="fxStageBase"></span><span class="fxs-lr-fill fxs-univ-f" id="fxStageFill" aria-hidden="true"></span><span class="fxs-lr-istroke uni-istroke" id="fxStageInner" aria-hidden="true"></span></span><div class="fxs-univ-tr" id="fxStageCurTr"></div></div>'
      + '<div class="fxs-next-blk" id="fxStageNextBlk"><div class="fxs-univ-phon" id="fxStageNextPhon"></div><div class="fxs-next" id="fxStageNext"></div><div class="fxs-univ-tr" id="fxStageNextTr"></div></div>'
      + '</div></div>'
      + '<scr' + 'ipt id="bmKtvW24Js">' + jsTxt + '</scr' + 'ipt>'
      + (k44jTxt ? '<scr' + 'ipt id="bmW44KtvLyricJs">' + k44jTxt + '</scr' + 'ipt>' : '')
      + (lujTxt ? '<scr' + 'ipt id="bmLyricUnifiedJs">' + lujTxt + '</scr' + 'ipt>' : '')
      + (lsjTxt ? '<scr' + 'ipt id="bmLyricServiceJs">' + lsjTxt + '</scr' + 'ipt>' : '')
      + (w62jTxt ? '<scr' + 'ipt id="bmW62PopMarkerJs">' + w62jTxt + '</scr' + 'ipt>' : '')
      + '</body></html>';
  }

  function preparePopupWindow(w){
    if (!w) return w;
    try{
      if (w.__bmKtvW24ShellDone) return w;
      w.__bmKtvW24ShellDone = true;
      var html = buildPopShellHtml();
      w.document.open();
      // 绕开旧 write 包装差异：先直接写我们的干净壳；W22 的 enhance 检查旧标题串，不会命中本壳
      var ow = null;
      try{ ow = w.document.write; }catch(e){}
      w.document.write(html);
      w.document.close();
      try{
        if (!w.__bmKtvW24Pop){
          var s = w.document.createElement('script');
          s.textContent = jsInlineOnly();
          (w.document.body || w.document.documentElement).appendChild(s);
        }
      }catch(e2){ logErr(e2); }
      // 防止外部再次 document.write 旧模板覆盖新界面
      if (!w.document.__bm24WriteGuard){
        try{
          w.document.__bm24WriteGuard = true;
          var origWrite = w.document.write.bind(w.document);
          w.document.write = function(str){
            if (!w.__bm24InternalWrite && String(str || '').indexOf('popFxCanvas') >= 0) str = html;
            w.__bm24InternalWrite = true;
            try{ return origWrite(str); }finally{ w.__bm24InternalWrite = false; }
          };
        }catch(e3){}
      }
    }catch(e){ logErr(e); }
    return w;
  }
  function jsInlineOnly(){
    var jsEl = $('bmKtvW24Js');
    var t = jsEl ? jsEl.textContent : '';
    return t.replace(/<\/script/gi, '<\\' + '/script');
  }

  function hookWindowOpen(){
    if (window.open && window.open.__bmKtvW24Wrap) return;
    var origOpen = window.open;
    if (typeof origOpen !== 'function') return;
    function wrappedOpen(url, name, feats){
      var isPop = (name === 'bm_ktv_pop_win') || /ktv_pop/.test(String(url || ''));
      if (isPop && mobileEnabled()){
        try{
          var w = origOpen.call(window, 'about:blank', 'bm_ktv_pop_win', feats || 'popup=yes,width=1280,height=820,resizable=yes,scrollbars=no');
          if (!w) return w;
          S.popWinRef = w; S.popHelloAt = Date.now() + 3000; initChannel();
          return preparePopupWindow(w);
        }catch(e){ logErr(e); }
      }
      return origOpen.apply(window, arguments);
    }
    wrappedOpen.__bmKtvW24Wrap = true;
    try{ window.open = wrappedOpen; S.openHooked = true; }catch(e){ logErr(e); }
  }

  /* 拦截旧 K 歌二级按钮与旧歌词开关（window 捕获，先于 W22 document 捕获执行，避免任何首页歌词串扰） */
  function bindGlobalGuards(){
    window.addEventListener('click', function(e){
      if (!mobileEnabled()) return;
      var t = e.target; if (!t || !t.closest) return;
      // 明确退出入口：标记显式退出，防止切歌宽限误判
      if (t.closest('#btnMvClose, #btnKtvExit')){ S.closedExplicitAt = Date.now(); setTimeout(function(){ syncSession(); }, 30); return; }
      if (!S.active || !nativeKtvOpen()) return;

      var oldLyr = t.closest('#btnKtvLyric, #kv14Lyric, #ukLyricBtn, #w22KtvLyrBtn, #w22PopLyricBtn');
      if (oldLyr){
        // 有 P0 __bmLyricScope 时完全交给 P0（含其 INTERNAL_CLICK 不动点同步点击）；无 P0 才在本组件拦截防 W22 串首页
        if (window.__bmLyricScope) return;
        e.preventDefault(); e.stopImmediatePropagation();
        if (e.isTrusted) setLyricScopeMain(!S.lyricOn);
        return;
      }
      var inOldKtv = !!t.closest('#mvWin');
      if (!inOldKtv) return;
      if (t.closest('#kv14SheetBtn')){ e.preventDefault(); e.stopImmediatePropagation(); if (S.sheetOpen && S.sheetTab === 'look') closeMainSheet(); else openMainSheet('look'); return; }
      if (t.closest('#kv14Cover')){ e.preventDefault(); e.stopImmediatePropagation(); openMainSheet('look'); return; }
      if (t.closest('#kv14Mixer')){ e.preventDefault(); e.stopImmediatePropagation(); openMainSheet('mix'); return; }
      if (t.closest('#kv14List')){ e.preventDefault(); e.stopImmediatePropagation(); openMainSheet('order', true); return; }
      if (t.closest('#kv14Qual')){ e.preventDefault(); e.stopImmediatePropagation(); openMainSheet('look'); return; }
      if (t.closest('#kv14Ep')){ e.preventDefault(); e.stopImmediatePropagation(); openMainSheet('order', true); return; }
      if (t.closest('#kv14Pop')){ e.preventDefault(); e.stopImmediatePropagation(); openUnifiedPopMain(); return; }
      if (t.closest('#btnKtvVocal, #btnInst') && t.closest('#mvWin')){ e.preventDefault(); e.stopImmediatePropagation(); openMainSheet('accomp'); return; }
      if (t.closest('#btnMvKtv')){
        // 「MV / K歌」切换：切到 MV 模式时干净退出新壳
        S.closedExplicitAt = Date.now();
        setTimeout(function(){ if (!nativeKtvOpen()) deactivateMain('to-mv'); }, 20);
      }
    }, true);

    window.addEventListener('keydown', function(e){
      if (!S.active || !mobileEnabled()) return;
      if ((e.key === 'Escape' || e.key === 'Esc') && S.sheetOpen){
        e.preventDefault(); e.stopImmediatePropagation(); closeMainSheet();
      }
    }, true);

    // 歌词作用域事件 / 跨页存储同步（只读关联合法 scope=ktv，不碰首页）
    window.addEventListener('lyrSetForScope', function(e){
      var d = e && e.detail || {};
      var scope = d.scope || d.target || d.name;
      if (scope !== 'ktv') return;
      var on = (typeof d.on === 'boolean') ? d.on : (typeof d.enabled === 'boolean' ? d.enabled : d.value);
      if (typeof on === 'boolean') setLyricScopeMain(on, false);
    });
    window.addEventListener('storage', function(e){
      if (e && e.key === LS_LYR && !window.__bmLyricScope){ S.lyricOn = readLyricPref(); setLyricScopeMain(S.lyricOn, true); }
    });
    window.addEventListener('bm-fxctl-change', function(){ S.routeDirty = true; if (S.active) setTimeout(syncMainChrome, 60); });
    window.addEventListener('resize', function(){ if (S.active) applyCoverLayout(true); });
    var a = audioEl();
    if (a) ['play', 'pause', 'ended', 'loadedmetadata', 'emptied'].forEach(function(ev){ a.addEventListener(ev, function(){ if (S.active){ syncMainChrome(); schedulePopPush(30); } }); });
  }

  function bootMain(){
    if (window.__bmKtvW24) return;
    loadLocalUiPrefs();
    try{ if (window.__bmLyricScope && typeof window.__bmLyricScope.get === 'function'){ var iv = window.__bmLyricScope.get('ktv'); if (typeof iv === 'boolean') S.lyricOn = iv; } }catch(e){}
    initChannel();
    bindGlobalGuards();
    hookWindowOpen();
    registerLyricRenderer();

    try{
      var w = $('mvWin');
      if (w && window.MutationObserver){
        S.observer = new MutationObserver(function(){ if (S.syncT) return; S.syncT = setTimeout(function(){ S.syncT = 0; syncSession(); }, 16); });
        S.observer.observe(w, { attributes: true, attributeFilter: ['class'] });
      }
      var st = $('fxStage');
      if (st && window.MutationObserver){
        S.fsObserver = new MutationObserver(function(){ S.routeDirty = true; if (S.syncT) return; S.syncT = setTimeout(function(){ S.syncT = 0; syncSession(); }, 40); });
        S.fsObserver.observe(st, { attributes: true, attributeFilter: ['class'] });
      }
    }catch(e){ logErr(e); }

    S.mainTimer = setInterval(function(){ try{ syncSession(); }catch(e){ logErr(e); } }, 350);
    syncSession();
    setTimeout(function(){ try{ syncSession(); routeUnifiedMasters(true); }catch(e){} }, 600);

    window.__bmKtvW24 = {
      version: VERSION,
      pushSnapshot: function(){ try{ schedulePopPush(20); }catch(e){} },
      open: function(){ var b = $('btnKtv'); if (b) b.click(); },
      exit: function(){ runMainAction('exitKtv', {}); },
      openSheet: openMainSheet,
      closeSheet: closeMainSheet,
      openPop: openUnifiedPopMain,
      setLyric: function(on){ setLyricScopeMain(!!on); },
      getLyric: function(){ return !!S.lyricOn; },
      setCoverStyle: function(m){ runMainAction('coverStyle', { val: m }); },
      switchAccomp: function(k){ runMainAction('accomp', { kind: k }); },
      search: function(q, scope){ performSearchMain(q, scope || 'local'); },
      setMobileEnabled: function(on){
        if (on) { try{ localStorage.removeItem(LS_OFF); }catch(e){} }
        else {
          lsSetRaw(LS_OFF, '1');
          try{ if (S.popWinRef && !S.popWinRef.closed) S.popWinRef.close(); }catch(e){}
          redockMain();
        }
        syncSession();
        return mobileEnabled();
      },
      routeFx: function(){ S.lastRouteAt = 0; return routeUnifiedMasters(true); },
      snapshot: function(){ return buildMainSnapshot(true); },
      state: function(){
        var root = $('bmKtv24Root'), win = $('mvWin'), st = $('fxStage');
        function disp(el){ try{ return el ? getComputedStyle(el).display : 'no-el'; }catch(e){ return 'err'; } }
        return {
          version: VERSION, enabled: mobileEnabled(), active: S.active,
          mode: (root && root.getAttribute('data-bm24-mode')) || 'embed',
          nativeKtv: nativeKtvOpen(), detached: detachedHide(), underFs: !!(win && win.classList.contains('bm24-under-fs')),
          lyricOn: S.lyricOn, lyricScopeApi: !!(window.__bmLyricScope && typeof window.__bmLyricScope.set === 'function'), sheetOpen: S.sheetOpen, sheetTab: S.sheetTab,
          coverShow: S.coverShow, lyrScale: S.lyrScale,
          rootInDom: !!root, rootVisible: !!(root && !root.classList.contains('hidden') && getComputedStyle(root).display !== 'none'),
          kv14DockDisplay: disp($('kv14Dock')),
          legacyVisible: {
            mvBar: disp($('mvBar')), ktvLayer: disp($('ktvLayer')), ukCtrlBar: disp($('ukCtrlBar')),
            kv14Sheet: disp($('kv14Sheet')), kv14QualPanel: disp($('kv14QualPanel')),
            accompPop: $('accompPop') ? !$('accompPop').classList.contains('hidden') && disp($('accompPop')) !== 'none' : false,
            mixerPop: $('mixerPop') ? !$('mixerPop').classList.contains('hidden') && disp($('mixerPop')) !== 'none' : false
          },
          fsStageOn: fsStageOn(), fxStageClass: st ? st.className : '',
          bgMaster: (window.__bmRenderBus && window.__bmRenderBus.getMaster('bg') || {}).id || '',
          popAlive: (Date.now() - S.popHelloAt < 4200) || !!(S.popWinRef && !S.popWinRef.closed),
          popRefOpen: !!(S.popWinRef && !S.popWinRef.closed),
          mainTimers: S.mainTimer ? 1 : 0, rafLoopsAdded: 0, recentActions: (S.actionLog || []).slice(-12),
          frag: { css: document.querySelectorAll('#bmKtvW24Css').length, js: document.querySelectorAll('#bmKtvW24Js').length },
          errors: ERRORS.slice()
        };
      }
    };
  }

  function loadLocalUiPrefs(){
    try{
      if (window.__bmKtvW18 && window.__bmKtvW18.state) S.lyrScale = Number(window.__bmKtvW18.state().lyrScale) || 1;
      if (window.__bmW14K && window.__bmW14K.getCover) S.coverShow = true; /* W26 用自有 opacity 层控制显隐，核心保持开 */
    }catch(e){}
    try{
      var lp = JSON.parse(lsGetRaw('bm_ktv_w26_lyric') || 'null');
      if (lp){ if (lp.mode) S.lyrMode = lp.mode; if (lp.cy != null) S.lyrCy = clamp(Number(lp.cy), 16, 84); if (lp.fx) S.lyrFx = lp.fx; }
      var kg = JSON.parse(lsGetRaw('bm_ktv_w26_covgeom') || 'null');
      if (kg && isFinite(Number(kg.size))) S.ktvCov = { manual: !!kg.manual, x: Number(kg.x), y: Number(kg.y), size: Number(kg.size) };
      S.barPin = lsGetRaw('bm_ktv_w26_bar_pin') === '1';
      var lpl = JSON.parse(lsGetRaw('bm_ktv_w26_lplats') || 'null');
      if (Array.isArray(lpl) && lpl.length) S.lyricSrcState.plats = lpl;
    }catch(e){}
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', function(){ setTimeout(bootMain, 0); }, { once: true });
  else setTimeout(bootMain, 0);
})();
