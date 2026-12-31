
(function(){
  if (window.__bmW14SInit) return;
  window.__bmW14SInit = true;
  'use strict';

  var VERSION = 'w14s-1.0';
  var ERRORS = [];
  function logErr(e){ try{ ERRORS.push(String((e && e.message) || e || 'err')); if (ERRORS.length > 30) ERRORS.shift(); }catch(e2){} }

  function $id(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function setTxt(el, txt){ if (el && el.textContent !== txt) el.textContent = txt; }
  function setCls(el, cls, on){ if (el && el.classList.contains(cls) !== !!on) el.classList.toggle(cls, !!on); }
  function esc(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }

  var CATS = [
    { id:'look',    icon:'🎨', name:'外观与布局', desc:'主题 · 封面特效 · 透明度 · 卡片' },
    { id:'lyric',   icon:'🎤', name:'歌词与字幕', desc:'歌词工具 · 字幕 · 歌词显隐 · K歌' },
    { id:'play',    icon:'▶',  name:'播放与歌单', desc:'调音台 · 倍速 · 歌单 · 下载 · 评论' },
    { id:'perf',    icon:'⚡', name:'性能与硬件', desc:'性能档 · 动效开关 · 高级调优' },
    { id:'monitor', icon:'📊', name:'监控与日志', desc:'控制台 · 实时日志 · 错误报告' },
    { id:'system',  icon:'🗂', name:'系统与关于', desc:'存储 · 启动网络 · 屏保 · 缓存 · 转移' }
  ];
  var THEMES = [
    { k:'nebula',  n:'星夜',     c:'linear-gradient(135deg,#0b1830,#2a6fa8)' },
    { k:'sakura',  n:'樱粉',     c:'linear-gradient(135deg,#3a1530,#fb7299)' },
    { k:'ocean',   n:'海盐',     c:'linear-gradient(135deg,#0b2a33,#3be3c8)' },
    { k:'ember',   n:'暖金',     c:'linear-gradient(135deg,#33200b,#ffb347)' },
    { k:'crimson', n:'绯红',     c:'linear-gradient(135deg,#330b14,#ff5f6e)' },
    { k:'mood',    n:'随歌情绪', c:'linear-gradient(135deg,#5ef2ff,#fb7299,#b98bff)' }
  ];
  var FX_KEYS = ['uiTrans', 'anim', 'homeFx', 'stageFx', 'lyricAnim'];
  var RATE_PRESETS = [0.5, 0.75, 1, 1.25, 1.5, 2];

  var state = { open:false, cat:'look', l2:'', built:false };

  /* ===================== 面板 HTML ===================== */
  function themesHtml(){
    return THEMES.map(function(t){
      return '<button type="button" class="w14-theme-dot" data-w14-theme="' + t.k + '" title="主题：' + t.n + '" aria-label="主题：' + t.n + '" style="background:' + t.c + '"></button>';
    }).join('');
  }

  function panelHtml(){
    var nav = CATS.map(function(c, i){
      return '<button type="button" class="w14-navb' + (i === 0 ? ' on' : '') + '" data-w14-cat="' + c.id + '" role="tab" aria-selected="' + (i === 0 ? 'true' : 'false') + '"><i>' + c.icon + '</i><span>' + c.name + '</span><em>' + esc(c.desc) + '</em></button>';
    }).join('');

    var s = '';
    s += '<div class="w14-head">';
    s +=   '<div class="w14-mark">⚙</div>';
    s +=   '<div class="w14-titles"><div class="w14-title">设置中心</div><div class="w14-sub">常用快捷固定在顶部 · 6 大分类 · 最多两层，第二层直接看全不滚动</div></div>';
    s +=   '<button type="button" class="w14-xbtn" id="bmW14Close" title="关闭（Esc）" aria-label="关闭设置中心">×</button>';
    s += '</div>';

    /* ---- 顶部常用快捷栏（外露，不藏进任何子菜单） ---- */
    s += '<div class="w14-quick" id="bmW14Quick" role="region" aria-label="常用快捷">';
    s +=   '<div class="w14-qrow">';
    s +=     '<div class="w14-qgrp" title="歌词字体大小倍率"><span class="w14-qlb">字号</span><button type="button" class="w14-qbtn" data-w14-act="fontDec" aria-label="减小字号">A−</button><b class="w14-qval" id="bmW14FontVal">1.0x</b><button type="button" class="w14-qbtn" data-w14-act="fontInc" aria-label="增大字号">A＋</button></div>';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">歌词</span><button type="button" class="w14-qbtn" data-w14-act="lyricToggle" id="bmW14LyricQ">隐藏歌词</button></div>';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">字幕</span><button type="button" class="w14-qbtn" data-w14-act="subToggle" aria-pressed="false"><i class="w14-dot"></i><span class="w14-sublbl">字幕自动生成：关</span></button></div>';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">动效</span><button type="button" class="w14-qbtn" data-w14-act="fxMaster" id="bmW14FxQ">动效总开关：开</button><button type="button" class="w14-qbtn" data-w14-act="transToggle" id="bmW14TransQ">过渡动画：开</button></div>';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">性能档</span><button type="button" class="w14-tbtn" data-w14-tier="auto">自动</button><button type="button" class="w14-tbtn" data-w14-tier="eco">省电</button><button type="button" class="w14-tbtn" data-w14-tier="balanced">均衡</button><button type="button" class="w14-tbtn" data-w14-tier="high">全特效</button></div>';
    s +=   '</div>';
    s +=   '<div class="w14-qrow">';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">主题</span><span class="w14-themes" id="bmW14Themes">' + themesHtml() + '</span><button type="button" class="w14-qbtn" data-w14-act="lumToggle" id="bmW14LumQ">亮暗：暗色</button></div>';
    s +=     '<div class="w14-qgrp" title="音量"><span class="w14-qlb">音量</span><input type="range" class="w14-vol" id="bmW14Vol" min="0" max="100" step="1" value="80" aria-label="音量"><b class="w14-qval" id="bmW14VolVal">80%</b></div>';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">倍速</span><button type="button" class="w14-qbtn" data-w14-act="rateDown" aria-label="减慢">−</button><b class="w14-qval" id="bmW14RateVal">1.00x</b><button type="button" class="w14-qbtn" data-w14-act="rateUp" aria-label="加快">＋</button><button type="button" class="w14-qbtn" data-w14-act="rateReset">1x</button><button type="button" class="w14-qbtn" data-w14-act="revToggle" id="bmW14RevQ">正放</button></div>';
    s +=     '<div class="w14-qgrp"><span class="w14-qlb">直达</span><button type="button" class="w14-qbtn" data-w14-open="alpha">◐ 透明度</button><button type="button" class="w14-qbtn" data-w14-open="mixer">🎚 调音台</button></div>';
    s +=   '</div>';
    s += '</div>';

    s += '<div class="w14-body">';
    s +=   '<nav class="w14-nav" role="tablist" aria-label="设置分类">' + nav + '</nav>';
    s +=   '<div class="w14-panes">';

    /* ---- 1) 外观与布局 ---- */
    s += '<section class="w14-pane on" data-w14-pane="look" role="tabpanel" aria-label="外观与布局">';
    s +=   '<div class="w14-grid">';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🎨 主题与背景</b><span>配色、亮暗、自动色调、毛玻璃模糊、切换过渡</span></div><div class="w14-btns"><button type="button" class="w14-btn pri" data-w14-open="themePop">🎨 主题与亮暗</button></div><p class="w14-hint">也可直接点顶部快捷栏的 6 个主题圆点和亮暗切换。</p></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🖼 画面图层 / 封面 / 特效</b><span>MV 背景、背景特效、外圈特效、封面样式与开关</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-open="lookPop">🖼 画面图层与特效</button></div><p class="w14-hint">主界面 / 全屏 / 壁纸共用一套外观；面板已加宽，一次看全不滚动。</p></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🔤 字体、缩放与反色</b><span>界面缩放、文字透明度、自动反色、歌词字号/颜色/切句动效</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-open="fontSetPop">🔤 字体与歌词显示</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>◐ 透明度与毛玻璃</b><span>封面/卡片、歌词框、按钮、文字四路独立 + 预设</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-open="alpha">◐ 调节透明度与毛玻璃</button></div></div>';
    s +=     '<div class="w14-card w14-wide"><div class="w14-card-h"><b>▦ 卡片布局与显隐</b><span>唱片 / 歌词 / 队列 最多三张，至少保留一张</span></div><div class="w14-btns"><button type="button" class="w14-showbtn" data-c9-show="ctl">🎤 唱片卡</button><button type="button" class="w14-showbtn" data-c9-show="lyr">📝 歌词卡</button><button type="button" class="w14-showbtn" data-c9-show="que">🎵 队列卡</button><button type="button" class="w14-btn" data-w14-open="autoArrange">🧩 自动排布</button><button type="button" class="w14-btn" data-w14-open="resetLayout">↺ 重置布局</button><button type="button" class="w14-btn" data-w14-open="openLayout">▦ 角落布局小面板</button></div></div>';
    s +=     '<div class="w14-card w14-wide"><div class="w14-card-h"><b>🪟 显示辅助</b><span>纯净视图 / 全屏舞台入口</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-open="pureToggle">🪟 切换纯净视图</button><button type="button" class="w14-btn" data-w14-open="fullstage">⛶ 进入全屏舞台</button></div></div>';
    s +=   '</div>';
    s += '</section>';

    /* ---- 2) 歌词与字幕 ---- */
    s += '<section class="w14-pane" data-w14-pane="lyric" role="tabpanel" aria-label="歌词与字幕" hidden>';
    s +=   '<div class="w14-card w14-wide"><div class="w14-card-h"><b>🎵 歌词工具与字幕</b><span>换源 / 重打轴 / 生成字幕 / 多语言（原文·罗马音·中文对照）都在一个大面板</span></div><div class="w14-btns"><button type="button" class="w14-btn pri" data-w14-open="lyricConsole">🎵 打开歌词工具（大面板）</button><button type="button" class="w14-btn" data-w14-act="genSub">✨ 生成字幕（智能一键）</button><button type="button" class="w14-btn" data-w14-act="openSrc">🔎 歌词源 / 换源</button><button type="button" class="w14-btn" data-w14-act="songId">🎧 听歌识曲</button></div><p class="w14-hint">大面板打开即见全部功能（无滚动）；「生成字幕 / 换源 / 听歌识曲」会直接打开它并定位到对应区域。</p></div>';
    s +=   '<div class="w14-card w14-wide"><div class="w14-card-h"><b>📝 歌词显示与字幕生成</b><span>与顶部快捷栏同源；常用开关不再藏进子菜单</span></div><div class="w14-btns"><button type="button" class="w14-showbtn" data-w14-act="lyricToggle">显示 / 隐藏歌词</button><button type="button" class="w14-showbtn" data-w14-act="subToggle" aria-pressed="false"><i class="w14-dot"></i><span class="w14-sublbl">字幕自动生成：关</span></button><button type="button" class="w14-btn" data-w14-open="fontSetPop">🔤 歌词字号 / 颜色 / 切句动效</button></div><p class="w14-hint">歌词默认显示；隐藏后可从顶部快捷栏或这里随时恢复。字幕自动生成：开＝后台预生成精确字幕，关＝省显卡低占用。</p></div>';
    s +=   '<div class="w14-card w14-wide"><div class="w14-card-h"><b>🎤 K 歌 与 AI 字幕引擎</b><span>独立 K 歌窗口入口 · AI 引擎一键安装（云字幕预生成在「系统与关于」）</span></div><div id="bmW10LyricUniHost" class="w14-unihost"></div></div>';
    s += '</section>';

    /* ---- 3) 播放与歌单 ---- */
    s += '<section class="w14-pane" data-w14-pane="play" role="tabpanel" aria-label="播放与歌单" hidden>';
    s +=   '<div class="w14-grid">';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🎚 调音台与音效</b><span>流行 / 电子 / 二次元 / 古风 / 人声 / 器乐预设，均衡器、混响与压缩</span></div><div class="w14-btns"><button type="button" class="w14-btn pri" data-w14-open="mixer">🎚 打开调音台</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>⏩ 倍速与倒放</b><span>0.25x ~ 3.0x 精调；也可用顶部快捷栏的 − / ＋</span></div><div class="w14-btns" id="bmW14RateChips"><button type="button" class="w14-chip" data-w14-rate="0.5">0.5x</button><button type="button" class="w14-chip" data-w14-rate="0.75">0.75x</button><button type="button" class="w14-chip" data-w14-rate="1">1.0x</button><button type="button" class="w14-chip" data-w14-rate="1.25">1.25x</button><button type="button" class="w14-chip" data-w14-rate="1.5">1.5x</button><button type="button" class="w14-chip" data-w14-rate="2">2.0x</button><button type="button" class="w14-btn" data-w14-act="revToggle">正放 / 倒放</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🎵 歌单与队列</b><span>当前队列、本地歌单、喜欢 / 加号、排序与筛选</span></div><div class="w14-btns"><button type="button" class="w14-btn pri" data-w14-open="plmgr">📋 歌单管理（当前队列 / 本地歌单）</button><button type="button" class="w14-btn" data-w14-open="buildSel">🛠 一键精选生成</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>💬 互动与下载</b><span>统一下载中心（音频 / MV / 歌词字幕 / 弹幕 / 评论）、评论区</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-open="download">⬇ 统一下载中心</button><button type="button" class="w14-btn" data-w14-open="comments">💬 打开评论区</button></div></div>';
    s +=   '</div>';
    s += '</section>';

    /* ---- 4) 性能与硬件 ---- */
    s += '<section class="w14-pane" data-w14-pane="perf" role="tabpanel" aria-label="性能与硬件" hidden>';
    s +=   '<div class="w14-card w14-wide"><div class="w14-card-h"><b>⚡ 性能档位</b><span>按硬件自动推荐；也可手动切档，逐项微调后显示「自定义」</span></div><div class="w14-btns"><button type="button" class="w14-tier" data-w14-tier="auto" id="bmW14TierAuto">自动（推荐）</button><button type="button" class="w14-tier" data-w14-tier="eco">省电低耗</button><button type="button" class="w14-tier" data-w14-tier="balanced">均衡流畅</button><button type="button" class="w14-tier" data-w14-tier="high">高性能全特效</button><span class="w14-status" id="bmW14TierStatus">读取中…</span></div><p class="w14-hint" id="bmW14HwSummary">硬件信息读取中…</p></div>';
    s +=   '<div class="w14-card w14-wide"><div class="w14-card-h"><b>🎬 动效与画面常用开关</b><span>在此直接开关，与外观 / 性能综合面板同源同步；顶部「动效总开关」一键全开/全关前 5 项</span></div><div class="w14-switches" id="bmW14PerfSwitches">'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="uiTrans"><span>界面过渡动画</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="anim"><span>装饰动画（旋转 / 流光 / 呼吸）</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="homeFx"><span>首页封面变换 / 环绕频谱</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="stageFx"><span>全屏舞台特效（2D / GL）</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="lyricAnim"><span>歌词换句过渡动画</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="guardOn"><span>性能保护（默认开）</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="detect"><span>画面内容检测（内嵌封面 / 硬字幕）</span></label>'
        + '<label class="w14-sw"><input type="checkbox" data-w14-perf="autoAlign"><span>播放时自动读歌词 / 打轴</span></label>'
        + '</div></div>';
    s +=   '<div class="w14-card w14-wide"><div class="w14-card-h"><b>🔧 高级调优（第二层）</b><span>不常用细项收在这里，点开即见全部选项、不用滚轮</span></div><div class="w14-btns">'
        + '<button type="button" class="w14-btn" data-w14-l2="perf-hw">🖥 硬件信息与重新检测</button>'
        + '<button type="button" class="w14-btn" data-w14-l2="perf-fx">🎨 特效档位 / HDR 适配</button>'
        + '<button type="button" class="w14-btn" data-w14-l2="perf-video">🎞 视频背景与解码 / 缓存</button>'
        + '<button type="button" class="w14-btn" data-w14-l2="perf-sublyric">📝 后台字幕与读歌词</button>'
        + '<button type="button" class="w14-btn" data-w14-l2="perf-detect">🔍 画面检测 · K歌消音 · 封面预取</button>'
        + '<button type="button" class="w14-btn" data-w14-l2="perf-guard">🛡 性能保护细节</button>'
        + '<button type="button" class="w14-btn" data-w14-l2="sys-sr">🔬 超分辨率与 4K 跑分（进阶）</button>'
        + '</div></div>';
    s += '</section>';

    /* ---- 5) 监控与日志（W52：旧只读监控面板已烧掉，只保留唯一控制台终端入口） ---- */
    s += '<section class="w14-pane" data-w14-pane="monitor" role="tabpanel" aria-label="监控与日志" hidden>';
    s +=   '<div class="w14-grid">';
    s +=     '<div class="w14-card w14-wide"><div class="w14-card-h"><b>&gt;_ 控制台</b><span>终端：命令对话 · 操作记录 · 事件日志 · 工具调用 · 特效设置；配色跟随主题情绪色，可迷你悬浮 / 弹出独立窗</span></div><div class="w14-btns"><button type="button" class="w14-btn pri" data-w14-act="monConsole">&gt;_ 打开控制台</button></div><p class="w14-hint">控制台是唯一的运行 / 日志窗口：旧只读监控面板及其页签已移除；在控制台里用「⚙ 菜单」切换模型 / 允许接管 / 刷新日志 / 清空 / 语音，用「⧉ 独立窗」弹出置顶小窗。</p></div>';
    s +=   '</div>';
    s += '</section>';

    /* ---- 6) 系统与关于 ---- */
    s += '<section class="w14-pane" data-w14-pane="system" role="tabpanel" aria-label="系统与关于" hidden>';
    s +=   '<div class="w14-grid">';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>💾 存储位置与缓存</b><span>总数据文件夹、分类路径、自动缓存档位 / 音质 / 容量 / 清理</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-l2="sys-storage">📁 存储位置</button><button type="button" class="w14-btn" data-w14-l2="sys-cache">🧹 缓存与清理</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🌐 启动与网络</b><span>监听端口、局域网 / 手机访问、自动开浏览器、刷新曲库</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-l2="sys-server">🔌 启动与网络参数</button><button type="button" class="w14-btn" data-w14-open="share">📱 手机 / 微信访问</button><button type="button" class="w14-btn" data-w14-open="reimport">🔄 重新读取收藏夹</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>🖥 屏保与迁移</b><span>休息屏保、电脑桌面壁纸、一键打包换电脑</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-l2="sys-rest">🛌 休息屏保与桌面壁纸</button><button type="button" class="w14-btn" data-w14-l2="sys-migrate">📦 换电脑转移（打包）</button></div></div>';
    s +=     '<div class="w14-card"><div class="w14-card-h"><b>☁ 云字幕与识别（高级）</b><span>切歌自动预生成后续队列歌词、本机离线识别模型</span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-l2="sys-asr">☁ 云字幕预生成 / 离线识别</button></div></div>';
    s +=     '<div class="w14-card w14-wide"><div class="w14-card-h"><b>👤 账号与关于</b><span>当前账号：<span class="w14-accname" id="bmW10AccName">—</span> · 版本：<span id="bmW14VerTxt">—</span></span></div><div class="w14-btns"><button type="button" class="w14-btn" data-w14-open="account">👤 账号 / 登录管理</button></div><p class="w14-hint">桌面版 B 站音乐播放器 · 全部设置保存在本机；换电脑可用「换电脑转移」把程序、外观、曲库与缓存整包带走。</p></div>';
    s +=   '</div>';
    s += '</section>';

    s +=   '</div>';
    s += '</div>';
    return s;
  }

  var L2_PAGES_HTML = ''
    + '<div class="w14-l2-page" data-w14-page="perf" hidden><div id="bmW10PerfHost" class="w14-perfhost"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-storage" hidden><div class="w14-dock" id="bmW14DockStorage"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-cache" hidden><div class="w14-dock" id="bmW14DockCache"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-server" hidden><div class="w14-dock" id="bmW14DockServer"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-rest" hidden><div class="w14-dock" id="bmW14DockRest"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-migrate" hidden><div class="w14-dock" id="bmW14DockMigrate"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-asr" hidden><div class="w14-dock" id="bmW14DockAsr"></div></div>'
    + '<div class="w14-l2-page" data-w14-page="sys-sr" hidden><div class="w14-dock" id="bmW14DockSr"></div></div>';

  var L2_MAP = {
    'perf-hw': { title:'硬件信息与重新检测', sub:'CPU / 显卡 / 内存 / 硬解码能力（不常用）', type:'perf', show:['#bmPhHwCard'] },
    'perf-fx': { title:'特效档位与 HDR 适配', sub:'特效渲染档位、Windows HDR 跟随与亮度微调', type:'perf', show:['[data-bm-ph-group="fx"]'] },
    'perf-video': { title:'视频背景与缓存', sub:'首页 / 全屏动态视频背景、播放自动落盘缓存', type:'perf', show:['[data-bm-ph-group="video"]'] },
    'perf-sublyric': { title:'后台字幕与读歌词', sub:'AI 字幕后台档位、识别时长上限、队列预取、读歌词 / 打轴 / 识曲预识别', type:'perf', show:['[data-bm-ph-group="sub"]', '[data-bm-ph-group="lyric"]'] },
    'perf-detect': { title:'画面检测 · K歌消音 · 封面预取', sub:'内嵌封面 / 硬字幕检测、默认伴奏方式、歌单封面预取上限', type:'perf', show:['[data-bm-ph-group="detect"]', '[data-bm-ph-group="acc"]', '[data-bm-ph-group="pf"]'] },
    'perf-guard': { title:'性能保护细节', sub:'性能保护开关、为其他程序保留性能、负载高时排队后台任务', type:'perf', show:['[data-bm-ph-group="guard"]'] },
    'sys-storage': { title:'存储位置', sub:'总数据文件夹与各类缓存 / 下载路径（每类可单独调整）', type:'sys', dock:'bmW14DockStorage' },
    'sys-cache': { title:'自动缓存与容量', sub:'播放自动落盘缓存、音频 / 视频质量、容量上限与清理', type:'sys', dock:'bmW14DockCache' },
    'sys-server': { title:'启动与网络参数', sub:'监听端口、自动换空闲端口、局域网 / 手机访问、启动自动开浏览器', type:'sys', dock:'bmW14DockServer' },
    'sys-rest': { title:'休息屏保与电脑桌面壁纸', sub:'电脑闲置自动进入屏保画面；也可把屏保铺到桌面图标下层', type:'sys', dock:'bmW14DockRest' },
    'sys-migrate': { title:'换电脑转移（一键打包）', sub:'把程序、外观设置、曲库歌单与缓存文件夹打成文件夹与 zip 放到桌面', type:'sys', dock:'bmW14DockMigrate' },
    'sys-asr': { title:'云字幕预生成与离线识别', sub:'切歌自动预生成后续队列歌词、本机离线识别模型（高级、不常用）', type:'sys', dock:'bmW14DockAsr' },
    'sys-sr': { title:'超分辨率与 4K 跑分（进阶）', sub:'实时超分档位、驱动 RTX 直通、AI 超清片段渲染与 4K 跑分', type:'sys', dock:'bmW14DockSr' }
  };

  /* ===================== 构建 ===================== */
  function ensureL2(){
    var l2 = $id('bmW14L2');
    if (l2) return l2;
    l2 = document.createElement('div');
    l2.id = 'bmW14L2';
    l2.hidden = true;
    l2.setAttribute('role', 'dialog');
    l2.setAttribute('aria-modal', 'true');
    l2.setAttribute('aria-label', '二级面板');
    l2.innerHTML = '<div class="w14-l2-win">'
      + '<div class="w14-l2-head"><div class="w14-l2-titles"><div class="w14-l2-title" id="bmW14L2Title">—</div><div class="w14-l2-sub" id="bmW14L2Sub"></div></div><button type="button" class="w14-xbtn" id="bmW14L2Close" title="关闭二级面板（Esc）" aria-label="关闭二级面板">×</button></div>'
      + '<div class="w14-l2-body" id="bmW14L2Body">' + L2_PAGES_HTML + '</div>'
      + '</div>';
    (document.body || document.documentElement).appendChild(l2);
    l2.addEventListener('click', function(e){
      var t = e.target;
      if (!t) return;
      if (t === l2 || (t.closest && t.closest('#bmW14L2Close'))){ if (e.preventDefault) e.preventDefault(); closeL2(); }
    });
    return l2;
  }

  function build(){
    var panel = $id('bmW10SetPanel');
    if (!panel) return false;
    ensureL2();
    if (panel.getAttribute('data-w14-built') === '1'){ ensureMovedHosts(); relocateLegacy(); return true; }
    panel.setAttribute('data-w14-built', '1');
    panel.setAttribute('aria-label', '设置中心');
    panel.innerHTML = panelHtml();
    state.built = true;
    bindPanel();
    ensureMovedHosts();
    relocateLegacy();
    var btn = $id('bmW10SetBtn');
    if (btn){
      btn.title = '设置中心：常用快捷 / 外观与布局 / 歌词与字幕 / 播放与歌单 / 性能与硬件 / 监控与日志 / 系统与关于';
      btn.setAttribute('aria-haspopup', 'dialog');
    }
    var mask = $id('bmW10SetMask');
    if (mask && !mask.__bmW14Bound){
      mask.__bmW14Bound = true;
      mask.addEventListener('click', function(){ if (state.open) close(); });
    }
    syncAll();
    return true;
  }

  function bindPanel(){
    var panel = $id('bmW10SetPanel');
    if (!panel || panel.__bmW14Bound) return;
    panel.__bmW14Bound = true;
    panel.addEventListener('click', function(e){
      try{
        var t = e.target;
        if (!t || !t.closest) return;
        if (t.closest('#bmW14Close')){ if (e.preventDefault) e.preventDefault(); close(); return; }
        var cat = t.closest('[data-w14-cat]');
        if (cat){ if (e.preventDefault) e.preventDefault(); setCat(cat.getAttribute('data-w14-cat')); return; }
        var l2b = t.closest('[data-w14-l2]');
        if (l2b){ if (e.preventDefault) e.preventDefault(); openL2(l2b.getAttribute('data-w14-l2')); return; }
        var openb = t.closest('[data-w14-open]');
        if (openb){ if (e.preventDefault) e.preventDefault(); openLegacy(openb.getAttribute('data-w14-open')); return; }
        var theme = t.closest('[data-w14-theme]');
        if (theme){ if (e.preventDefault) e.preventDefault(); pickTheme(theme.getAttribute('data-w14-theme')); return; }
        var act = t.closest('[data-w14-act]');
        if (act){ if (e.preventDefault) e.preventDefault(); doAct(act.getAttribute('data-w14-act')); return; }
        var tier = t.closest('[data-w14-tier]');
        if (tier){ if (e.preventDefault) e.preventDefault(); doTier(tier.getAttribute('data-w14-tier')); return; }
        var rate = t.closest('[data-w14-rate]');
        if (rate){ if (e.preventDefault) e.preventDefault(); setRate(parseFloat(rate.getAttribute('data-w14-rate'))); return; }
        var show = t.closest('[data-c9-show]');
        if (show){ if (e.preventDefault) e.preventDefault(); toggleCardShow(show.getAttribute('data-c9-show')); return; }
      }catch(err){ logErr(err); }
    });
    panel.addEventListener('change', function(e){
      try{
        var t = e.target;
        if (!t) return;
        if (t.getAttribute && t.getAttribute('data-w14-perf')){
          setPerfItem(t.getAttribute('data-w14-perf'), !!t.checked);
          syncAll();
          setTimeout(syncAll, 180);
          return;
        }
        if (t.id === 'bmW14Vol'){ applyVolume(t.value); }
      }catch(err){ logErr(err); }
    });
    panel.addEventListener('input', function(e){
      try{
        var t = e.target;
        if (t && t.id === 'bmW14Vol'){ applyVolume(t.value); }
      }catch(err){ logErr(err); }
    });
  }

  /* ===================== 最近旧节点搬迁（sysSetPop 卡片拆到二级页 / 性能面板挂到 #bmW10PerfHost） ===================== */
  function ensureMovedHosts(){
    var uni = $id('bmW2UnifiedPanel'), lh = $id('bmW10LyricUniHost');
    if (uni && lh && uni.parentNode !== lh) lh.appendChild(uni);
    var ph = $id('bmPhSec'), phh = $id('bmW10PerfHost');
    if (ph && phh && ph.parentNode !== phh) phh.appendChild(ph);
  }

  function relocateLegacy(){
    var sp = $id('sysSetPop'); if (!sp) return;
    function toDock(node, dockId){
      var dock = $id(dockId);
      if (!node || !dock) return false;
      if (node.closest && node.closest('#bmS2Root')) return false;
      if (node.parentNode !== dock) dock.appendChild(node);
      return true;
    }
    toDock($id('storagePathsCard'), 'bmW14DockStorage');
    toDock($id('serverCfgCard'), 'bmW14DockServer');
    toDock($id('migrateCard'), 'bmW14DockMigrate');
    toDock($id('srBenchCard'), 'bmW14DockSr');

    /* 休息屏保 / 桌面壁纸卡片（原无 id） */
    var rest = $id('bmW14RestCard');
    if (!rest){
      var selSs = $id('selRestSsMin');
      rest = selSs && selSs.closest ? selSs.closest('.ss-card') : null;
      if (rest) rest.id = 'bmW14RestCard';
    }
    toDock(rest, 'bmW14DockRest');

    /* 云字幕·队列预生成（标题 + 预生成下拉行 + 本机离线识别卡片） */
    var dockAsr = $id('bmW14DockAsr');
    var selAhead = $id('selAsrAhead');
    var asrRow = selAhead && selAhead.closest ? selAhead.closest('.look-row') : null;
    if (dockAsr && asrRow && asrRow.parentNode !== dockAsr){
      var asrTitle = asrRow.previousElementSibling;
      if (asrTitle && String(asrTitle.className || '').indexOf('set-sec-t') >= 0) dockAsr.appendChild(asrTitle);
      dockAsr.appendChild(asrRow);
    }
    var asrText = $id('asrSetupText');
    var asrCard = asrText && asrText.closest ? asrText.closest('.ink-mode-card') : null;
    if (asrCard && dockAsr && asrCard.parentNode !== dockAsr) dockAsr.appendChild(asrCard);

    /* 自动缓存与容量（标题 + 4 行缓存设置，含清理缓存按钮与用量） */
    var dockCache = $id('bmW14DockCache');
    var mediaRow = $id('selMediaCache');
    var firstRow = mediaRow && mediaRow.closest ? mediaRow.closest('.look-row') : null;
    if (dockCache && firstRow && firstRow.parentNode !== dockCache){
      var cacheTitle = firstRow.previousElementSibling;
      if (cacheTitle && String(cacheTitle.className || '').indexOf('set-sec-t') >= 0) dockCache.appendChild(cacheTitle);
      ['selMediaCache', 'selCacheAudioQ', 'selCacheVideoQ', 'selCacheLimit'].forEach(function(id){
        var el = $id(id);
        var r = el && el.closest ? el.closest('.look-row') : null;
        if (r && r.parentNode !== dockCache) dockCache.appendChild(r);
      });
    }
  }

  /* ===================== 开关/状态读取 ===================== */
  function isCat(c){ for (var i = 0; i < CATS.length; i++) if (CATS[i].id === c) return true; return false; }
  function panelEl(){ return $id('bmW10SetPanel'); }
  function l2El(){ return $id('bmW14L2'); }

  function isSubOn(){
    var bar = $id('pmBar');
    if (bar){
      var onb = bar.querySelector('.pm-btn[data-pm-mode].on');
      if (onb) return onb.getAttribute('data-pm-mode') === 'ktv';
      var mode = bar.getAttribute('data-pm-mode');
      if (mode) return mode === 'ktv';
    }
    return window.__bmPlayMode === 'ktv';
  }
  function setSub(want){
    want = !!want;
    if (isSubOn() === want){ syncAll(); return; }
    /* 直接点原模式切换按钮（W7 的 switchMode 会先切 UI 再同步后端），避免 W9-H 镜像状态滞后吞掉首次点击 */
    var b = document.querySelector('#pmBar .pm-btn[data-pm-mode="' + (want ? 'ktv' : 'normal') + '"]');
    if (b){
      try{ b.click(); }catch(e){ logErr(e); }
      syncAll();
      setTimeout(syncAll, 140); setTimeout(syncAll, 480); setTimeout(syncAll, 900);
      return;
    }
    try{
      if (window.__bmPerfHw && typeof window.__bmPerfHw.setSubtitleAuto === 'function'){
        window.__bmPerfHw.setSubtitleAuto(want);
        setTimeout(syncAll, 120); setTimeout(syncAll, 420); setTimeout(syncAll, 900);
        return;
      }
    }catch(e2){}
    try{
      if (window.__bmW10 && typeof window.__bmW10.toggleSubMode === 'function'){
        window.__bmW10.toggleSubMode();
        setTimeout(syncAll, 250);
        return;
      }
    }catch(e3){}
  }

  function isLyricShown(){
    var on = true;
    try{ if (typeof window.__bmLyricGetShown === 'function') on = !!window.__bmLyricGetShown(); }catch(e){}
    if (!on) return false;
    try{
      if (window.__bmW9Card && typeof window.__bmW9Card.getLayout === 'function'){
        var lay = window.__bmW9Card.getLayout() || {};
        if (lay.show && lay.show.lyr === false) return false;
      }
    }catch(e2){}
    return true;
  }
  function setLyricShown(want){
    want = !!want;
    var cur = isLyricShown();
    if (cur === want){ syncAll(); return; }
    /* 告知页面「这是用户主动隐藏/恢复」，避免 2s 歌词自愈循环把刚隐藏的歌词又弹回来 */
    try{ if (typeof window.__bmUserManualHidLyrics === 'function') window.__bmUserManualHidLyrics(!want); }catch(e0){}
    try{
      if (typeof window.__bmLyricSetShown === 'function') window.__bmLyricSetShown(want);
      else { var b = $id('btnLyricHide'); if (b) b.click(); }
    }catch(e){ logErr(e); }
    try{
      if (want && window.__bmW9Card && typeof window.__bmW9Card.getLayout === 'function'){
        var lay = window.__bmW9Card.getLayout() || {};
        if (lay.show && lay.show.lyr === false && typeof window.__bmW9Card.toggleShow === 'function') window.__bmW9Card.toggleShow('lyr');
      }
    }catch(e2){}
    syncAll();
    setTimeout(syncAll, 160);
  }

  function getPerfState(){
    try{ if (window.__bmPerfHw && typeof window.__bmPerfHw.state === 'function') return window.__bmPerfHw.state(); }catch(e){}
    return null;
  }
  var PERF_FALLBACK_IDS = { uiTrans:'uiTransToggle', anim:'bmPhAnim', homeFx:'bmPhHomeFx', stageFx:'bmPhStageFx', lyricAnim:'bmPhLyricAnim', guardOn:'bmPhGuardOn', detect:'bmPhDetect', autoAlign:'bmPhAutoAlign' };
  function perfItemOn(items, key){
    if (items && typeof items[key] === 'boolean') return !!items[key];
    var id = PERF_FALLBACK_IDS[key] || '';
    var cb = id ? $id(id) : null;
    return !!(cb && cb.checked);
  }
  function perfItemVal(items, key){
    if (items && items[key] !== undefined) return items[key];
    var id = PERF_FALLBACK_IDS[key] || '';
    var cb = id ? $id(id) : null;
    return cb ? !!cb.checked : false;
  }
  function setPerfItem(key, val){
    try{
      if (window.__bmPerfHw && typeof window.__bmPerfHw.setItem === 'function'){ window.__bmPerfHw.setItem(key, val); return true; }
    }catch(e){}
    var id = PERF_FALLBACK_IDS[key] || '';
    var cb = id ? $id(id) : null;
    if (cb && cb.type === 'checkbox'){ if (!!cb.checked !== !!val) cb.click(); return true; }
    return false;
  }
  function doTier(tier){
    try{
      if (window.__bmPerfHw && typeof window.__bmPerfHw.applyTier === 'function'){ window.__bmPerfHw.applyTier(tier); syncAll(); setTimeout(syncAll, 260); return; }
    }catch(e){}
    var b = document.querySelector('#bmPhSec [data-bm-ph-tier="' + tier + '"]');
    if (b){ try{ b.click(); }catch(e2){} }
    syncAll(); setTimeout(syncAll, 260);
  }
  function toggleFxMaster(){
    var ps = getPerfState();
    var items = ps && ps.items ? ps.items : null;
    if (!items){ try{ window.__bmPerfHw.reload(); }catch(e){} syncAll(); return; }
    var allOn = FX_KEYS.every(function(k){ return !!items[k]; });
    var want = !allOn;
    FX_KEYS.forEach(function(k){ try{ setPerfItem(k, want); }catch(e){} });
    syncAll();
    setTimeout(syncAll, 200);
  }
  function toggleTrans(){
    var ps = getPerfState();
    var cur = (ps && ps.items && typeof ps.items.uiTrans === 'boolean') ? !!ps.items.uiTrans : !!(($id('uiTransToggle') || {}).checked);
    try{ setPerfItem('uiTrans', !cur); }catch(e){}
    syncAll(); setTimeout(syncAll, 160);
  }

  function pickTheme(k){
    var chip = document.querySelector('#lookThemeChips [data-theme="' + k + '"]');
    if (chip){ try{ chip.click(); }catch(e){} }
    syncAll(); setTimeout(syncAll, 120);
  }
  function toggleLum(){
    var on = null;
    qsa('#lookLumChips [data-lum]').forEach(function(c){ if (c.classList.contains('on')) on = c.getAttribute('data-lum'); });
    var want = on === 'light' ? 'dark' : 'light';
    var chip = document.querySelector('#lookLumChips [data-lum="' + want + '"]');
    if (chip){ try{ chip.click(); }catch(e){} }
    syncAll(); setTimeout(syncAll, 120);
  }

  function getRate(){
    var pill = $id('pbRatePill');
    var m = String(pill ? pill.textContent : '').match(/([0-9]+(?:\.[0-9]+)?)/);
    var r = m ? parseFloat(m[1]) : NaN;
    if (!isFinite(r) || r <= 0){
      var a = $id('audio');
      r = (a && a.playbackRate) ? Number(a.playbackRate) : 1;
      if (!isFinite(r) || r <= 0) r = 1;
    }
    return r;
  }
  function clickRateChip(val){
    var want = Math.round(val * 100) / 100;
    var chips = qsa('#pbRateMod .prm-chips button');
    var best = null, bestD = 1e9;
    chips.forEach(function(b){
      var r = parseFloat(b.getAttribute('data-r'));
      if (!isFinite(r)) return;
      var d = Math.abs(r - want);
      if (d < bestD){ bestD = d; best = b; }
    });
    if (best){ try{ best.click(); return true; }catch(e){} }
    return false;
  }
  function setRate(val){
    if (!isFinite(val) || val <= 0) return;
    if (!clickRateChip(val)){
      var rng = $id('pbRateSlider');
      if (rng){
        rng.value = String(Math.max(0.25, Math.min(3, val)));
        try{ rng.dispatchEvent(new Event('input', { bubbles: true })); rng.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
      }
    }
    syncAll(); setTimeout(syncAll, 160);
  }
  function rateStep(dir){
    var cur = getRate();
    var target = null;
    if (dir > 0){ for (var i = 0; i < RATE_PRESETS.length; i++){ if (RATE_PRESETS[i] > cur + 1e-6){ target = RATE_PRESETS[i]; break; } } if (target == null) target = RATE_PRESETS[RATE_PRESETS.length - 1]; }
    else { for (var j = RATE_PRESETS.length - 1; j >= 0; j--){ if (RATE_PRESETS[j] < cur - 1e-6){ target = RATE_PRESETS[j]; break; } } if (target == null) target = 0.5; }
    setRate(target);
  }
  function toggleRev(){
    var b = $id('pbRateDir');
    if (b){ try{ b.click(); }catch(e){} }
    syncAll(); setTimeout(syncAll, 160);
  }

  function applyVolume(v){
    v = Math.max(0, Math.min(100, Number(v) || 0));
    var vol = $id('vol');
    if (vol){
      var nv = Math.round(v) / 100;
      if (Math.abs((parseFloat(vol.value) || 0) - nv) > 0.001){
        vol.value = String(nv);
        try{ vol.dispatchEvent(new Event('input', { bubbles: true })); }catch(e){}
      }
    }
    setTxt($id('bmW14VolVal'), Math.round(v) + '%');
  }

  function toggleCardShow(id){
    try{
      if (window.__bmW9Card && typeof window.__bmW9Card.toggleShow === 'function'){ window.__bmW9Card.toggleShow(id); syncAll(); return; }
    }catch(e){}
    var b = document.querySelector('#bmW9LayoutPop [data-c9-show="' + id + '"]');
    if (b){ try{ b.click(); }catch(e2){} }
    syncAll();
  }

  /* ===================== 二级面板 ===================== */
  function applyPerfFilter(selectors){
    var root = $id('bmPhRoot'); if (!root) return;
    var kids = Array.prototype.slice.call(root.children);
    kids.forEach(function(k){ try{ if (k.getAttribute && k.getAttribute('data-bm-s2-item')) return; k.style.display = 'none'; }catch(e){} });
    selectors.forEach(function(sel){
      kids.forEach(function(k){
        try{ if (k.matches && k.matches(sel)) k.style.display = ''; }catch(e){}
      });
    });
  }
  function resetPerfFilter(){
    var root = $id('bmPhRoot'); if (!root) return;
    Array.prototype.slice.call(root.children).forEach(function(k){ try{ if (k.getAttribute && k.getAttribute('data-bm-s2-item')) return; k.style.display = ''; }catch(e){} });
  }
  function openL2(page){
    var cfg = L2_MAP[page]; if (!cfg) return false;
    build();
    relocateLegacy(); ensureMovedHosts();
    var l2 = ensureL2(); if (!l2) return false;
    setTxt($id('bmW14L2Title'), cfg.title);
    setTxt($id('bmW14L2Sub'), cfg.sub);
    var target = cfg.type === 'perf' ? 'perf' : page;
    qsa('.w14-l2-page', l2).forEach(function(p){
      p.hidden = p.getAttribute('data-w14-page') !== target;
    });
    if (cfg.type === 'perf'){
      /* 确保 #bmPhSec 已在 #bmW10PerfHost 内，再按分组过滤 */
      ensureMovedHosts();
      applyPerfFilter(cfg.show || []);
    } else {
      resetPerfFilter();
    }
    l2.hidden = false;
    l2.setAttribute('data-w14-page', page);
    l2.setAttribute('data-w14-type', cfg.type || '');
    l2.setAttribute('data-w14-title', cfg.title || '');
    state.l2 = page;
    return true;
  }
  function closeL2(){
    var l2 = l2El();
    if (l2) l2.hidden = true;
    state.l2 = '';
    resetPerfFilter();
  }
  function l2Open(){ var l2 = l2El(); return !!(l2 && !l2.hidden); }

  /* ===================== 打开原有面板 / 独立窗口 ===================== */
  /* 打开外观三件套（原 lookPop / themePop / fontSetPop）：不依赖上次记忆的 look_tab，确保点哪个开哪个 */
  function openAppearance(kind){
    try{
      var el = $id(kind);
      if (el && !el.classList.contains('hidden')) return;
      var direct = { themePop:'btnThemeBtn', fontSetPop:'btnFontBtn' }[kind];
      if (direct){
        var b = $id(direct);
        if (b){
          b.click();
          var el2 = $id(kind);
          if (el2 && !el2.classList.contains('hidden')) return;
        }
      }
      /* lookPop（或直点未生效时）：先点外观按钮打开最近面板，再点可见的「画面图层」页签切换 */
      var lb = $id('btnLook');
      if (lb) lb.click();
      var tries = 0;
      var timer = setInterval(function(){
        tries++;
        try{
          var target = $id(kind);
          if (target && !target.classList.contains('hidden')){ clearInterval(timer); return; }
          var tabs = qsa('.settings-pop:not(.hidden) .appr-tab[data-apprtab="' + kind + '"]');
          if (!tabs.length) tabs = qsa('.appr-tab[data-apprtab="' + kind + '"]');
          if (tabs.length){ try{ tabs[0].click(); }catch(e){} }
        }catch(e){ logErr(e); }
        if (tries >= 12) clearInterval(timer);
      }, 60);
    }catch(e){ logErr(e); }
  }

  function openLyricConsole(follow){
    close();
    setTimeout(function(){
      try{
        var entry = $id('bmLyricConsoleBtn');
        var p = $id('bmLyricConsolePanel');
        var isOn = !!(p && (p.classList.contains('bmlt-on') || getComputedStyle(p).display !== 'none'));
        if (!isOn && entry){ entry.click(); }
        if (follow) setTimeout(function(){ followLyricConsole(follow); }, 240);
      }catch(e){ logErr(e); }
    }, 80);
  }
  function followLyricConsole(what){
    try{
      if (what === 'gen'){ var g = $id('bmLc2Gen'); if (g) g.click(); }
      else if (what === 'sid'){ var s = $id('bmLc2SongId'); if (s) s.click(); }
      else if (what === 'src'){ var q = $id('bmLc2Q'); if (q){ q.focus(); } }
    }catch(e){ logErr(e); }
  }
  function openMonitorModal(tab){
    /* W54：旧独立监控弹窗已不存在 → 统一打开唯一控制台 #bmMonConsoleModal */
    close();
    setTimeout(function(){
      try{
        if (typeof window.__bmOpenMonitorConsole === 'function'){ window.__bmOpenMonitorConsole({ via: '旧监控动作' }); return; }
        if (typeof window.__bmOpenMonitor === 'function'){ window.__bmOpenMonitor(); return; }
      }catch(e){ logErr(e); }
    }, 80);
  }
  function openMonConsole(){
    close();
    setTimeout(function(){
      try{
        if (typeof window.__bmOpenMonitorConsole === 'function'){ window.__bmOpenMonitorConsole(); return; }
        var b = $id('bmMonConsoleEntryUni') || $id('bmMonConsoleEntrySet');
        if (b) b.click();
      }catch(e){ logErr(e); }
    }, 80);
  }

  function openLegacy(kind){
    switch (kind){
      case 'themePop':
      case 'lookPop':
      case 'fontSetPop': {
        close();
        setTimeout(function(){ openAppearance(kind); }, 80);
        break;
      }
      case 'alpha': {
        close();
        setTimeout(function(){
          try{
            var pop = $id('bmCardAlphaPop');
            if (pop && pop.classList.contains('on')) return;
            var b = $id('bmAlphaBtn'); if (b) b.click();
          }catch(e){ logErr(e); }
        }, 80);
        break;
      }
      case 'mixer': {
        close();
        setTimeout(function(){
          try{
            var pop = $id('mixerPop');
            if (pop && !pop.hidden && pop.offsetWidth) return;
            var b = $id('btnMixer'); if (b) b.click();
          }catch(e){ logErr(e); }
        }, 80);
        break;
      }
      case 'plmgr': {
        close();
        setTimeout(function(){
          try{ var p = $id('plMgrPop'); if (p && p.classList.contains('hidden')){ var b = $id('btnPlMgr'); if (b) b.click(); } }catch(e){}
        }, 80);
        break;
      }
      case 'download': close(); setTimeout(function(){ var b = $id('btnDlCenter'); if (b) b.click(); }, 80); break;
      case 'comments': close(); setTimeout(function(){ if (document.body.classList.contains('cm-open')) return; var b = $id('btnComments'); if (b) b.click(); }, 80); break;
      case 'account': close(); setTimeout(function(){ var b = $id('btnHelp'); if (b) b.click(); }, 80); break;
      case 'share': close(); setTimeout(function(){ var b = $id('btnShare'); if (b) b.click(); }, 80); break;
      case 'reimport': close(); setTimeout(function(){ var b = $id('btnReimport'); if (b) b.click(); }, 80); break;
      case 'buildSel': close(); setTimeout(function(){ var b = $id('pmBuildBtn'); if (b) b.click(); }, 80); break;
      case 'aiPacks': close(); setTimeout(function(){ var b = $id('btnAiPacks'); if (b) b.click(); }, 80); break;
      case 'lyricConsole': openLyricConsole(null); break;
      case 'pureToggle': { var pb = $id('bmPureToggleBtn'); if (pb) pb.click(); break; }
      case 'fullstage': close(); setTimeout(function(){ var b = $id('bmW9FsBtn'); if (b) b.click(); }, 90); break;
      case 'autoArrange': {
        try{ if (window.__bmW9Card && typeof window.__bmW9Card.autoArrange === 'function') window.__bmW9Card.autoArrange(); else { var a = $id('bmW9AutoBtn'); if (a) a.click(); } }catch(e){}
        break;
      }
      case 'resetLayout': {
        try{ if (window.__bmW9Card && typeof window.__bmW9Card.reset === 'function') window.__bmW9Card.reset(); else { var r = $id('bmW9ResetBtn'); if (r) r.click(); } }catch(e){}
        break;
      }
      case 'openLayout': {
        close();
        setTimeout(function(){
          try{
            if (window.__bmW10 && typeof window.__bmW10.openLayoutPop === 'function') window.__bmW10.openLayoutPop();
            else { var p = $id('bmW9LayoutPop'); if (p) p.classList.add('on'); }
          }catch(e){ logErr(e); }
        }, 90);
        break;
      }
      default: break;
    }
  }

  function doAct(act){
    try{
      switch (act){
        case 'fontDec': case 'fontInc': {
          var rng = $id('rngLyricScale');
          if (rng){
            var cur = parseFloat(rng.value); if (!isFinite(cur)) cur = 1;
            var nv = cur + (act === 'fontInc' ? 0.1 : -0.1);
            nv = Math.round(Math.max(0.8, Math.min(1.8, nv)) * 10) / 10;
            rng.value = String(nv);
            try{ rng.dispatchEvent(new Event('input', { bubbles: true })); }catch(e){}
            var lv = $id('lvLyricScale'); if (lv) lv.textContent = nv.toFixed(1) + 'x';
          }
          syncAll(); setTimeout(syncAll, 120);
          break;
        }
        case 'lyricToggle': setLyricShown(!isLyricShown()); break;
        case 'subToggle': setSub(!isSubOn()); break;
        case 'fxMaster': toggleFxMaster(); break;
        case 'transToggle': toggleTrans(); break;
        case 'lumToggle': toggleLum(); break;
        case 'rateUp': rateStep(1); break;
        case 'rateDown': rateStep(-1); break;
        case 'rateReset': setRate(1); break;
        case 'revToggle': toggleRev(); break;
        case 'monConsole': openMonConsole(); break;
        case 'monLogs': case 'monOverview': case 'monPregen': case 'monArtifacts': openMonConsole(); break;
        case 'genSub': openLyricConsole('gen'); break;
        case 'openSrc': openLyricConsole('src'); break;
        case 'songId': openLyricConsole('sid'); break;
        default: break;
      }
    }catch(e){ logErr(e); }
  }

  /* ===================== 面板打开/关闭/分类 ===================== */
  function setCat(cat){
    if (!isCat(cat)) cat = 'look';
    state.cat = cat;
    var panel = panelEl(); if (!panel) return;
    qsa('[data-w14-cat]', panel).forEach(function(b){
      var on = b.getAttribute('data-w14-cat') === cat;
      setCls(b, 'on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    qsa('[data-w14-pane]', panel).forEach(function(p){
      var on = p.getAttribute('data-w14-pane') === cat;
      if (p.hidden === on) p.hidden = !on;
      setCls(p, 'on', on);
    });
    syncAll();
    try{ if (window.__bmS2 && typeof window.__bmS2._afterCat === 'function') window.__bmS2._afterCat(cat); }catch(e){ logErr(e); }
  }
  function open(cat){
    build();
    if (isCat(cat)) state.cat = cat;
    var panel = panelEl(), mask = $id('bmW10SetMask');
    if (!panel) return false;
    closeL2();
    setCat(state.cat);
    if (panel.hidden) panel.hidden = false;
    if (mask) mask.hidden = false;
    state.open = true;
    var b = $id('bmW10SetBtn');
    if (b){ setCls(b, 'on', true); b.setAttribute('aria-expanded', 'true'); }
    try{ document.body.classList.add('bm-w14-set-open'); }catch(e){}
    syncAll();
    setTimeout(syncAll, 120);
    try{ if (window.__bmS2 && typeof window.__bmS2._afterOpen === 'function') window.__bmS2._afterOpen(state.cat, cat); }catch(e){ logErr(e); }
    return true;
  }
  function close(){
    closeL2();
    var panel = panelEl(), mask = $id('bmW10SetMask');
    if (panel) panel.hidden = true;
    if (mask) mask.hidden = true;
    state.open = false;
    var b = $id('bmW10SetBtn');
    if (b){ setCls(b, 'on', false); b.setAttribute('aria-expanded', 'false'); }
    try{ document.body.classList.remove('bm-w14-set-open'); }catch(e){}
    try{ if (window.__bmS2 && typeof window.__bmS2._afterClose === 'function') window.__bmS2._afterClose(); }catch(e){ logErr(e); }
  }
  function toggle(){ if (state.open) close(); else open(); return state.open; }

  /* ===================== 同步 UI ===================== */
  function syncQuick(){
    /* 字号 */
    var rng = $id('rngLyricScale');
    var fv = rng ? parseFloat(rng.value) : NaN;
    if (!isFinite(fv)){
      try{ fv = parseFloat(JSON.parse(localStorage.getItem('lyric_scale') || '1')); }catch(e){ fv = 1; }
    }
    if (!isFinite(fv) || fv <= 0) fv = 1;
    setTxt($id('bmW14FontVal'), fv.toFixed(1) + 'x');

    /* 歌词显隐 */
    var shown = isLyricShown();
    var lq = $id('bmW14LyricQ');
    if (lq){ setTxt(lq, shown ? '隐藏歌词' : '显示歌词'); setCls(lq, 'on', shown); }

    /* 字幕自动生成 */
    var sub = isSubOn();
    qsa('[data-w14-act="subToggle"]').forEach(function(b){
      setCls(b, 'on', sub);
      b.setAttribute('aria-pressed', sub ? 'true' : 'false');
      var l = b.querySelector('.w14-sublbl');
      if (l) setTxt(l, '字幕自动生成：' + (sub ? '开' : '关'));
      else setTxt(b, '字幕自动生成：' + (sub ? '开' : '关'));
    });

    /* 性能状态 */
    var ps = getPerfState();
    var items = (ps && ps.items) ? ps.items : null;
    var onN = 0;
    FX_KEYS.forEach(function(k){ if (perfItemOn(items, k)) onN++; });
    var fm = $id('bmW14FxQ');
    if (fm){
      setCls(fm, 'on', onN > 0);
      setTxt(fm, onN >= FX_KEYS.length ? '动效总开关：开' : (onN === 0 ? '动效总开关：关' : '动效总开关：部分 ' + onN + '/' + FX_KEYS.length));
    }
    var tr = $id('bmW14TransQ');
    if (tr){
      var tv = perfItemOn(items, 'uiTrans');
      setCls(tr, 'on', tv);
      setTxt(tr, '过渡动画：' + (tv ? '开' : '关'));
    }
    var tier = ps ? ps.tier : '';
    var baseTier = ps ? ps.baseTier : '';
    qsa('[data-w14-tier]').forEach(function(b){
      var k = b.getAttribute('data-w14-tier');
      var on = (k === tier) || (tier === 'custom' && k === baseTier);
      setCls(b, 'on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
    var ts = $id('bmW14TierStatus');
    if (ts){
      var txt = '读取中…';
      if (ps){
        txt = '当前：' + (ps.tierLabel || tier || '—');
        if (ps.custom && ps.custom.length) txt += ' · 自定义 ' + ps.custom.length + ' 项';
      }
      setTxt(ts, txt);
    }
    var hw = $id('bmW14HwSummary');
    if (hw){
      var hwEl = $id('bmPhHwText');
      var hwTxt = hwEl ? String(hwEl.textContent || '').replace(/\s+/g, ' ').trim() : '';
      if (hwTxt) setTxt(hw, '硬件：' + hwTxt);
      else if (ps && ps.hwReason) setTxt(hw, '硬件：' + ps.hwReason);
    }
    var pend = $id('bmW14PerfSwitches');
    if (pend){
      qsa('[data-w14-perf]', pend).forEach(function(cb){
        var k = cb.getAttribute('data-w14-perf');
        var v = items ? items[k] : undefined;
        if (typeof v === 'boolean'){ if (cb.checked !== v) cb.checked = v; }
        else if (items && v === undefined){
          /* state 未就绪时用 DOM 原控件兜底 */
          var src = $id(PERF_FALLBACK_IDS[k] || '');
          if (src && src.type === 'checkbox' && cb.checked !== !!src.checked) cb.checked = !!src.checked;
        }
      });
    }

    /* 主题圆点与亮暗 */
    var chipOn = '';
    qsa('#lookThemeChips [data-theme]').forEach(function(c){ if (c.classList.contains('on')) chipOn = c.getAttribute('data-theme'); });
    qsa('#bmW14Themes [data-w14-theme]').forEach(function(d){
      setCls(d, 'on', d.getAttribute('data-w14-theme') === chipOn);
    });
    var lumOn = '';
    qsa('#lookLumChips [data-lum]').forEach(function(c){ if (c.classList.contains('on')) lumOn = c.getAttribute('data-lum'); });
    var lumBtn = $id('bmW14LumQ');
    if (lumBtn) setTxt(lumBtn, '亮暗：' + (lumOn === 'light' ? '亮色' : '暗色'));
    if (lumBtn) setCls(lumBtn, 'on', lumOn === 'light');

    /* 音量 */
    var vol = $id('vol');
    var vsl = $id('bmW14Vol');
    if (vol && vsl){
      var pct = Math.round((parseFloat(vol.value) || 0) * 100);
      if (document.activeElement !== vsl){
        if (Math.abs((parseInt(vsl.value, 10) || 0) - pct) > 1) vsl.value = String(pct);
      } else {
        pct = parseInt(vsl.value, 10) || 0;
      }
      setTxt($id('bmW14VolVal'), pct + '%');
    }

    /* 倍速与倒放 */
    var rate = getRate();
    setTxt($id('bmW14RateVal'), rate.toFixed(2) + 'x');
    var revBtn = $id('pbRateDir');
    var revTxt = revBtn ? String(revBtn.textContent || '').trim() : '正放';
    var isRev = /倒/.test(revTxt) || (revBtn && revBtn.classList.contains('rev'));
    var rq = $id('bmW14RevQ'); if (rq) setTxt(rq, isRev ? '倒放' : '正放');
    qsa('#bmW14RateChips [data-w14-rate]').forEach(function(b){
      var rv = parseFloat(b.getAttribute('data-w14-rate'));
      setCls(b, 'on', Math.abs(rv - rate) < 0.03);
    });
    qsa('#bmW14RateChips [data-w14-act="revToggle"]').forEach(function(b){
      setTxt(b, isRev ? '当前：倒放（点切换正放）' : '当前：正放（点切换倒放）');
    });

    /* 账号 / 版本 */
    var acc = $id('bmW10AccName');
    if (acc){
      var lab = document.querySelector('#btnHelp .btn-label');
      var nm = lab ? String(lab.textContent || '').trim() : '';
      if (nm === '登录 / 账号' || !nm) nm = '未登录';
      setTxt(acc, nm);
    }
    var vt = $id('bmW14VerTxt');
    if (vt){
      var vb = $id('srvVerBadge') || $id('appVerBadge');
      var vtxt = vb ? String(vb.textContent || '').trim() : '';
      if (vtxt) setTxt(vt, vtxt);
    }
  }

  function syncCardShow(){
    try{
      if (!window.__bmW9Card || typeof window.__bmW9Card.getLayout !== 'function') return;
      var sh = (window.__bmW9Card.getLayout() || {}).show || {};
      qsa('#bmW10SetPanel [data-c9-show]').forEach(function(b){
        setCls(b, 'on', !!sh[b.getAttribute('data-c9-show')]);
      });
    }catch(e){}
  }

  function syncAll(){
    try{
      if (!state.built) return;
      syncQuick();
      syncCardShow();
    }catch(e){ logErr(e); }
  }

  function tick(){
    try{
      if (!state.built){
        if ($id('bmW10SetPanel')) build();
        else return;
        return;
      }
      ensureMovedHosts();
      relocateLegacy();
      var panel = panelEl();
      if (panel && !panel.hidden && !state.open){
        /* W10 内部 API（如 W9-H 的 openPanel 包装）把面板显示出来时，接管为 v2 打开状态 */
        state.open = true;
        setCat(state.cat);
        var bv = $id('bmW10SetBtn');
        if (bv){ setCls(bv, 'on', true); bv.setAttribute('aria-expanded', 'true'); }
        var mv = $id('bmW10SetMask');
        if (mv) mv.hidden = false;
      }
      if (state.open && panel && panel.hidden){ state.open = false; closeL2(); }
      if (state.open) syncAll();
    }catch(e){ logErr(e); }
  }

  /* ===================== 全局拦截：右上角设置入口 & 旧「更多 AI」入口 ===================== */
  document.addEventListener('click', function(e){
    try{
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#bmW10SetBtn')){
        if (e.preventDefault) e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        try{ e.stopImmediatePropagation(); }catch(e2){}
        toggle();
        return;
      }
      if (t.closest('#bmW2MoreAi')){
        if (e.preventDefault) e.preventDefault();
        if (e.stopPropagation) e.stopPropagation();
        try{ e.stopImmediatePropagation(); }catch(e3){}
        open('system');
        setTimeout(function(){ openL2('sys-asr'); }, 80);
        return;
      }
    }catch(err){ logErr(err); }
  }, true);

  window.addEventListener('keydown', function(e){
    try{
      if (!e || (e.key !== 'Escape' && e.key !== 'Esc')) return;
      if (l2Open()){ closeL2(); if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); return; }
      if (state.open){ close(); if (e.preventDefault) e.preventDefault(); if (e.stopPropagation) e.stopPropagation(); return; }
    }catch(err){ logErr(err); }
  }, true);

  /* ===================== 兼容 W10 对外 API（W9-H 等仍可能调用 openSettings('perf')） ===================== */
  function hookW10Api(){
    try{
      var w10 = window.__bmW10;
      if (!w10 || w10.__bm14Hooked) return;
      w10.__bm14Hooked = true;
      var origGet = (typeof w10.getState === 'function') ? w10.getState.bind(w10) : null;
      w10.openSettings = function(cat){ return open(isCat(cat) ? cat : undefined); };
      w10.closeSettings = function(){ close(); };
      w10.setCategory = function(cat){ if (isCat(cat)) setCat(cat); return state.cat; };
      w10.toggleSettings = function(){ return toggle(); };
      w10.getState = function(){
        var base = {};
        try{ base = origGet ? (origGet() || {}) : {}; }catch(e){ base = {}; }
        base.panelOpen = !!state.open;
        base.cat = state.cat;
        base.moreOpen = false;
        base.l2 = state.l2 || '';
        base.v14s = VERSION;
        return base;
      };
    }catch(e){ logErr(e); }
  }

  function hookSettingsEntry(){
    try{
      var b = $id('bmW10SetBtn');
      if (b){
        b.title = '设置中心：常用快捷 / 外观与布局 / 歌词与字幕 / 播放与歌单 / 性能与硬件 / 监控与日志 / 系统与关于';
        if (b.getAttribute('aria-haspopup') !== 'dialog') b.setAttribute('aria-haspopup', 'dialog');
        if (b.getAttribute('aria-expanded') == null) b.setAttribute('aria-expanded', 'false');
      }
    }catch(e){}
  }

  function boot(){
    try{
      ensureL2();
      build();
      hookW10Api();
      hookSettingsEntry();
      window.__bmW14S.ready = true;
    }catch(e){ logErr(e); }
  }

  /* 调试 / 测试接口 */
  window.__bmW14S = {
    version: VERSION,
    ready: false,
    open: open,
    close: close,
    toggle: toggle,
    setCat: setCat,
    openL2: openL2,
    closeL2: closeL2,
    openLegacy: openLegacy,
    sync: syncAll,
    cats: function(){ return CATS.map(function(c){ return { id:c.id, name:c.name, desc:c.desc }; }); },
    getState: function(){
      var panel = panelEl(), l2 = l2El();
      var pane = panel ? panel.querySelector('.w14-pane:not([hidden])') : null;
      var l2page = l2 ? l2.querySelector('.w14-l2-page:not([hidden])') : null;
      var l2PageId = l2page && l2page.getAttribute ? l2page.getAttribute('data-w14-page') : '';
      function box(el){ if (!el) return null; var r = el.getBoundingClientRect(); return { x:Math.round(r.x), y:Math.round(r.y), w:Math.round(r.width), h:Math.round(r.height) }; }
      return {
        version: VERSION, ready: !!window.__bmW14S.ready,
        open: !!state.open, cat: state.cat, l2: state.l2 || '',
        built: !!state.built,
        panelHidden: panel ? !!panel.hidden : null,
        panelRect: box(panel),
        paneRect: box(pane),
        panesScrollH: panel && panel.querySelector('.w14-panes') ? panel.querySelector('.w14-panes').scrollHeight : 0,
        panesClientH: panel && panel.querySelector('.w14-panes') ? panel.querySelector('.w14-panes').clientHeight : 0,
        l2Hidden: l2 ? !!l2.hidden : null,
        l2Type: l2 ? String(l2.getAttribute('data-w14-type') || '') : '',
        l2Title: l2 ? String(l2.getAttribute('data-w14-title') || '') : '',
        l2Page: l2PageId,
        l2Rect: box(l2 ? l2.querySelector('.w14-l2-win') : null),
        l2BodyScrollH: l2 && $id('bmW14L2Body') ? $id('bmW14L2Body').scrollHeight : 0,
        l2BodyClientH: l2 && $id('bmW14L2Body') ? $id('bmW14L2Body').clientHeight : 0,
        l2PageScrollH: l2page ? l2page.scrollHeight : 0,
        l2PageClientH: l2page ? l2page.clientHeight : 0,
        errors: ERRORS.slice()
      };
    }
  };

  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
  setInterval(tick, 500);
})();
