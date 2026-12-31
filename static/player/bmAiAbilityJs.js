
/* ===== AI 能力面板（设置 S2 新组 ai：本地/在线大模型 · 自动分级配置 · ASR · 重资源开关）=====
 * 设计要点：
 *  - 往 window.__bmS2_DATA.groups 增量 push 一个顶层组 `ai`（同一对象引用）：S2 原生 buildShell 会渲染左导航 / 二级页签 /
 *    区块 / 条目 / 搜索索引 / 预览卡（分组 8/8），无需改 S2 内核、不调用 __bmS2.rebuild()（避免销毁 Phase1/P2 已迁入的真实节点）。
 *  - 若 #bmS2Root 已先建好（本脚本晚于首开设置执行），则按 S2 相同的 DOM 结构把导航钮 + pane 手工补进现有 root。
 *  - 每个条目只负责把动态内容渲染进自己的 .aiab-body（幂等、按 HTML 签名去重）；所有交互走 document 级委托 + data-aiab-* 属性。
 *  - 数据源：GET /api/ai_ability/status（后端 ai_ability_api.py 聚合 ai_capability_gateway.status() + llm_lyric_bridge.providers_status()
 *    + ui_prefs.bm_llm_assist_cfg + 本地模型文件/端口探测）；写操作：POST /api/ai_ability/{prefs,budget,model_action,benchmark}。
 *  - 歌词 LLM 辅助开关直接复用既有 [data-bm-llm-toggle]（bmLlmSwitchJs 的捕获监听 + syncToggles 同步），与 #bmLlmTg / #bmLlmS2Card 同一配置，不另存。
 *  - 无外链、不内联任何 Key；网络失败/后端未接入时显示明确提示，不抛异常。
 */
(function(){
  'use strict';
  if (window.__bmAiAbility && window.__bmAiAbility.ver) return;
  var VER = 'aiab-1.0';
  var GROUP_ID = 'ai';
  var ITEMS = ['ai-hw', 'ai-budget', 'ai-gw', 'ai-asr-route', 'ai-plan', 'ai-bench', 'ai-local', 'ai-online', 'ai-custom', 'ai-asr', 'ai-stem', 'ai-llm-assist'];
  var GW_SVC_ORDER = ['LYRIC_TEXT', 'ASR', 'PHON_ALIGN', 'LLM_SELECT', 'STEM_SEP', 'LLM_CHAT'];

  var AIAB_GROUP = {
    id: GROUP_ID, t: 'AI 能力', icon: '🧠',
    desc: '本地/在线大模型 · 自动分级配置 · 语音识别 · 重资源功能开关',
    subs: [
      { id: 'ov', t: '自动分级与总览', secs: [
        { id: 'ai-ov-env', t: '当前环境与性能预算', items: [
          { u: 'ai-hw', t: '硬件画像与网络状态', h: '只读探测：CPU / 内存 / 空闲显存 / 外网可达性；决定自动预算推导与本地大模型的显存闸门。', kw: '硬件 配置 CPU 内存 显存 GPU 显卡 网络 在线 离线 硬件画像 自动预算', st: 'live' },
          { u: 'ai-budget', t: '性能预算档位（自动 / 省电 / 标准 / 性能）', h: 'auto 自动按硬件+网络推导；eco 省电 / balanced 标准 / quality 性能 会改变 AI 网关各服务的首选与回退链，以及歌词找词模型的优先顺序。', kw: '预算 省电 标准 性能 balanced eco quality auto 自动分级 档位 显存上限', st: 'live' }
        ] },
        { id: 'ai-ov-gw', t: 'AI 网关自动适配（各服务首选 + 回退链）', items: [
          { u: 'ai-gw', t: 'AI 服务分级链（歌词文本 / ASR / 对齐 / LLM 选词 / 人声分离 / 对话）', h: '来自 ai_capability_gateway.status()：按硬件 + 预算 + 可用性实时计算；每行给出首选、回退链与预期开销档位。', kw: '网关 分级 回退 首选 LYRIC_TEXT ASR PHON_ALIGN LLM_SELECT STEM_SEP LLM_CHAT 链 开销', st: 'live' },
          { u: 'ai-asr-route', t: 'ASR 语种路由（自动首选与实测依据）', h: 'W44 换模实测结论接入：语种 + 预算 + 内存 + 时间戳需求 → 首选 Cohere / FunASR / FireRed / Whisper，并显示依据与回退链。', kw: 'ASR 语种 路由 首选 依据 cohere funasr firered whisper 回退', st: 'live' }
        ] },
        { id: 'ai-ov-plan', t: '场景分级配置方案（场景 × 配置 × 预算 × API × 网络）', items: [
          { u: 'ai-plan', t: '综合配置方案：每个场景用哪个模型 / 预期开销档位', h: '综合硬件、预算档、已打勾模型、已配 API/Key 与网络状态，给出 K 歌 / 首页 / 全屏 / 长混剪 / 批量预生成 / 控制台对话 的选型与开销。', kw: '场景 方案 分级 K歌 首页 全屏 长混剪 批量 预生成 控制台 对话 开销 综合配置 自动模型分级', st: 'live' }
        ] },
        { id: 'ai-ov-bench', t: '首次使用可选性能评测', items: [
          { u: 'ai-bench', t: '性能评测（可选，不自动运行）', h: '首次使用可询问是否跑一轮快速评测；需要真实 ASR 样本，不在服务进程里自动执行 —— 面板给出开关、状态、评测计划与引导。', kw: '性能评测 benchmark 首次 可选 评测 基准 gateway_bench', st: 'live' }
        ] }
      ] },
      { id: 'local', t: '本地大模型', secs: [
        { id: 'ai-local-01', t: '本地大模型（打勾接入 / 状态 / 一键部署卸载 / 测试）', items: [
          { u: 'ai-local', t: '本地大模型列表（Qwen3.5-9B/4B/2B/0.8B、Qwen3-4B、MiniCPM5-2B、Qwen2.5-1.5B、LFM3-1.7B、gemma-4-E2B、Qwen4-35B）', h: '打勾 = 允许歌词桥接接入/自动选型；不打勾 = 不接入。一键部署/卸载只对白名单模型与面板自管端口（18101–18104 / 18201–18204）生效，不能安全操作时给出引导命令。', kw: '本地 大模型 本地模型 llama-server 一键部署 一键卸载 测试连接 Qwen3.5 9B 4B 2B 0.8B Qwen3-4B MiniCPM LFM3 gemma Qwen2.5 1.5B 35B 端口 显卡', st: 'live' }
        ] }
      ] },
      { id: 'online', t: '在线大模型', secs: [
        { id: 'ai-online-01', t: '在线大模型（打勾启用）', items: [
          { u: 'ai-online', t: '在线模型：DeepSeek / Ling / Pollinations 匿名兜底', h: '打勾才允许接入；只显示 Key 是否已配置（不显示明文）与当前可用性；可测试连接（只读 GET /models）。', kw: '在线 大模型 DeepSeek Ling Pollinations 匿名 API Key 打勾 启用 接入', st: 'live' }
        ] },
        { id: 'ai-online-02', t: '标准 OpenAI 兼容 API 接入', items: [
          { u: 'ai-custom', t: '自定义 OpenAI 兼容 API（Base URL / API Key / 模型 / 名称）', h: '保存到后端 ai_ability_prefs.json（不落明文在 HTML，列表只显示掩码）；启用后以 custom_* 注册进歌词桥接；测试只做 GET /models（4s 超时、只读）。', kw: '自定义 OpenAI 兼容 API Base URL Key 模型 接入 标准 API 第三方 自建 中转', st: 'live' }
        ] }
      ] },
      { id: 'svc', t: '服务与重资源', secs: [
        { id: 'ai-svc-asr', t: '语音识别（ASR）模型偏好', items: [
          { u: 'ai-asr', t: 'ASR 模型选择（auto / Cohere Nano / FunASR Nano / FireRed CTC / SenseVoice / faster-whisper）', h: '写入 AI 能力偏好并作用于 ASR 语种路由首选；每个模型附实测定位与指标。当前生产字幕链路仍为 faster-whisper。', kw: 'ASR 语音识别 模型 选择 cohere funasr firered sensevoice whisper 偏好 转写', st: 'live' }
        ] },
        { id: 'ai-svc-heavy', t: '重资源功能开关', items: [
          { u: 'ai-stem', t: '人声分离 / 强消音（Kim_Vocal_2 · 本地 CPU/GPU）', h: '重资源开关：关闭后 AI 网关不再调度本地人声分离（STEM_SEP 三个本地 provider 停用，仅留手动兜底）。', kw: '人声分离 强消音 Kim_Vocal_2 STEM_SEP 重资源 消音 伴奏 开关', st: 'live' },
          { u: 'ai-llm-assist', t: '歌词 LLM 辅助找词（长混剪 / 串烧合集）', h: '与歌词工具 #bmLlmTg、S2 歌词卡 #bmLlmS2Card 是同一配置（bm_llm_assist_cfg，同步 ui_prefs.json）；这里只是同一开关的第三个入口。', kw: '歌词 大模型 辅助 找词 长混剪 串烧 bm_llm_assist_cfg 开关 AI 找词', st: 'live' }
        ] }
      ] }
    ]
  };

  var S = { status: null, at: 0, busy: false, err: '', ttl: 15000, msg: {}, acting: {} };
  var errs = [];
  var tickTimer = null;
  var copied = {};

  function $(s, r){ try{ return (r || document).querySelector(s); }catch(e){ return null; } }
  function byId(i){ try{ return document.getElementById(i); }catch(e){ return null; } }
  function err(m){ try{ errs.push(String(m)); if (errs.length > 30) errs.shift(); }catch(e){} }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]; }); }
  function num(v, d){ var n = parseFloat(v); return isFinite(n) ? n : (d == null ? 0 : d); }
  function fmtMb(mb){ mb = num(mb, 0); return mb >= 1024 ? ((mb / 1024).toFixed(1) + ' GB') : (Math.round(mb) + ' MB'); }
  function toast(msg){
    try{ if (typeof toastSafe === 'function'){ toastSafe(String(msg), 1900); return; } }catch(e){}
    try{ console.log('[AI能力] ' + msg); }catch(e2){}
  }
  function costCls(level){
    var s = String(level || '');
    if (s.indexOf('高') === 0) return 'aiab-cost-3';
    if (s.indexOf('中') === 0) return 'aiab-cost-2';
    if (s.indexOf('低') === 0) return 'aiab-cost-1';
    return '';
  }
  function costRank(level){
    var s = String(level || '');
    if (s.indexOf('高') === 0) return 3;
    if (s.indexOf('中') === 0) return 2;
    return 1;
  }

  /* ---------------- 组注册 / 壳补齐 ---------------- */
  function ensureGroup(){
    var D = window.__bmS2_DATA;
    if (!D || !D.groups) return false;
    for (var i = 0; i < D.groups.length; i++){ if (D.groups[i] && D.groups[i].id === GROUP_ID) return true; }
    D.groups.push(AIAB_GROUP);
    return true;
  }
  function itemCount(g){ var n = 0; (g.subs || []).forEach(function(s){ (s.secs || []).forEach(function(sec){ n += (sec.items || []).length; }); }); return n; }
  function subtabsHtml(g){
    var h = '<div class="bmS2-subtabs" role="tablist" aria-label="' + esc(g.t) + ' 二级页签">';
    (g.subs || []).forEach(function(s, i){
      h += '<button type="button" class="bmS2-subtab' + (i === 0 ? ' on' : '') + '" role="tab" data-bm-s2-subtab="' + esc(s.id) + '" aria-selected="' + (i === 0 ? 'true' : 'false') + '">' + esc(s.t) + '</button>';
    });
    return h + '</div>';
  }
  function navBtnHtml(){
    return '<button type="button" class="bmS2-navb" role="tab" data-bm-s2-nav="' + GROUP_ID + '" aria-selected="false" title="' + esc(AIAB_GROUP.desc) + '">'
      + '<span class="ic">' + esc(AIAB_GROUP.icon) + '</span><span class="lb">' + esc(AIAB_GROUP.t) + '</span><span class="n">' + itemCount(AIAB_GROUP) + '</span></button>';
  }
  function mkItemHtml(it, secId){
    var el = document.createElement('div');
    el.className = 'bmS2-item';
    el.setAttribute('data-bm-s2-uid', it.u);
    el.setAttribute('data-bm-s2-sec', secId);
    el.innerHTML = '<div class="bmS2-it-h"><span class="bmS2-it-t">' + esc(it.t) + '</span><span class="bmS2-badge b-live">真实控件</span></div>'
      + (it.h ? '<div class="bmS2-it-hint">' + esc(it.h) + '</div>' : '');
    return el.outerHTML;
  }
  function paneHtml(){
    var g = AIAB_GROUP, h = '';
    h += '<section class="bmS2-pane" data-bm-s2-pane="' + GROUP_ID + '" role="tabpanel" aria-label="' + esc(g.t) + '">' + subtabsHtml(g) + '<div class="bmS2-subs">';
    (g.subs || []).forEach(function(s, si){
      h += '<div class="bmS2-subpane" data-bm-s2-subpane="' + esc(s.id) + '"' + (si === 0 ? '' : ' hidden') + '>';
      (s.secs || []).forEach(function(sec){
        h += '<section class="bmS2-sec" data-bm-s2-sec="' + esc(sec.id) + '"><div class="bmS2-sech"><span>' + esc(sec.t) + '</span><span class="n">' + (sec.items || []).length + ' 项</span></div><div class="bmS2-items">';
        (sec.items || []).forEach(function(it){ h += mkItemHtml(it, sec.id); });
        h += '</div></section>';
      });
      h += '</div>';
    });
    h += '</div></section>';
    return h;
  }
  function ensureShell(){
    var root = byId('bmS2Root'); if (!root) return false;
    if (root.querySelector('[data-bm-s2-pane="' + GROUP_ID + '"]')) return true;
    var nav = root.querySelector('#bmS2Nav'), panes = root.querySelector('#bmS2Panes');
    try{
      if (nav && !nav.querySelector('[data-bm-s2-nav="' + GROUP_ID + '"]')) nav.insertAdjacentHTML('beforeend', navBtnHtml());
      if (panes) panes.insertAdjacentHTML('beforeend', paneHtml());
    }catch(e){ err('shell:' + (e && e.message || e)); }
    return !!root.querySelector('[data-bm-s2-pane="' + GROUP_ID + '"]');
  }
  function hydrate(){
    var root = byId('bmS2Root'); if (!root) return false;
    var pane = root.querySelector('[data-bm-s2-pane="' + GROUP_ID + '"]'); if (!pane) return false;
    for (var i = 0; i < ITEMS.length; i++){
      var u = ITEMS[i];
      var el = pane.querySelector('.bmS2-item[data-bm-s2-uid="' + u + '"]');
      if (!el) continue;
      if (!el.querySelector('.aiab-body')){
        var b = document.createElement('div');
        b.className = 'aiab-body';
        b.setAttribute('data-aiab-item', u);
        el.appendChild(b);
      }
      el.setAttribute('data-aiab', '1');
    }
    return true;
  }

  /* ---------------- 纯渲染：状态 → HTML ---------------- */
  function chip(k, v, cls){
    return '<span class="aiab-chip' + (cls ? (' ' + cls) : '') + '"><b>' + esc(k) + '</b><i>' + esc(v) + '</i></span>';
  }
  function htmlHw(st){
    var hw = st.hardware || {}, net = st.network || {}, h = '';
    if (!st.gateway || st.gateway.ok === false) return '<div class="aiab-note aiab-warn">AI 网关未加载：' + esc(st.gateway_error || 'ai_capability_gateway 不可用') + '</div>';
    h += '<div class="aiab-chips">';
    h += chip('CPU', String(hw.cpu_name || '未知').slice(0, 46) + ' · ' + (hw.cpu_logical || '?') + ' 线程');
    h += chip('内存', fmtMb(hw.ram_total_mb) + '（当前可用 ' + fmtMb(hw.ram_avail_mb) + '）');
    h += chip('显卡', hw.has_nvidia ? String(hw.gpu_name || 'NVIDIA') : '未检测到 NVIDIA 显卡', hw.has_nvidia ? 'aiab-chip-good' : '');
    h += chip('空闲显存', hw.has_nvidia ? (fmtMb(hw.vram_free_mb) + ' / ' + fmtMb(hw.vram_total_mb) + '（已用 ' + num(hw.vram_pressure_pct, 0) + '%）') : '—（无独显，不启用显存闸门）');
    var ep = net.endpoints || {}, okN = 0, totN = 0;
    for (var k in ep){ if (!Object.prototype.hasOwnProperty.call(ep, k)) continue; totN++; if (ep[k]) okN++; }
    var netTxt = net.online === true ? ('在线 · RTT≈' + (net.rtt_min_ms != null ? (net.rtt_min_ms + 'ms') : '—') + ' · ' + okN + '/' + totN + ' 端点可达')
      : (net.online === false ? ('离线 · ' + okN + '/' + totN + ' 端点可达（在线模型不可用）') : '未探测（探测已关闭或未知）');
    h += chip('网络', netTxt, net.online === true ? 'aiab-chip-good' : (net.online === false ? 'aiab-chip-bad' : ''));
    h += chip('探测来源', String(hw.source || '—'));
    h += '</div>';
    h += '<div class="aiab-mut">硬件与网络由 ai_capability_gateway 只读探测（nvidia-smi 单次调用 + 短超时 TCP 探测，结果缓存）；本面板不会启动推理进程。</div>';
    return h;
  }

  function htmlBudget(st){
    var b = st.budget || {}, cur = b.prefs_override || 'auto', h = '';
    var opts = [['auto', '自动（按硬件+网络推导）'], ['eco', '省电 eco'], ['balanced', '标准 balanced'], ['quality', '性能 quality']];
    h += '<div class="aiab-acts">';
    opts.forEach(function(o){
      h += '<button type="button" class="aiab-btn' + (cur === o[0] ? ' on' : '') + '" data-aiab-budget="' + o[0] + '" aria-pressed="' + (cur === o[0] ? 'true' : 'false') + '">' + esc(o[1]) + '</button>';
    });
    h += '</div>';
    var cap = b.vram_cap_mb || {};
    h += '<div class="aiab-chips">';
    h += chip('当前生效', String(b.resolved || '—') + '（请求 ' + String(b.requested || '—') + '）', 'aiab-chip-good');
    h += chip('空闲显存', fmtMb(b.vram_free_mb));
    h += chip('显存闸门上限', '省电 ' + fmtMb(cap.eco) + ' / 标准 ' + fmtMb(cap.balanced) + ' / 性能 ' + fmtMb(cap.quality));
    h += '</div>';
    h += '<div class="aiab-mut">切换后立即写入本机 ai_capability_gateway 单例（含歌词编排器已缓存的网关实例），并把最小化的 budget_override 写入 gateway_config.json（不写 Key）；网关的 auto 推导会继续按硬件+网络修正。</div>';
    if (b.env_override) h += '<div class="aiab-note aiab-warn">环境变量 AI_GW_BUDGET 已设置：网关加载配置时环境变量优先，重启后可能覆盖面板选择。</div>';
    var lp = st.llm_plan || {};
    h += '<div class="aiab-note"><span class="aiab-k">歌词找词（LLM_SELECT 实际执行）</span>该预算下的顺序：'
      + esc((lp.order || []).slice(0, 6).map(function(r){ return r.id; }).join(' → ') || '—') + '</div>';
    return h;
  }

  function htmlGw(st){
    var svcs = (st.gateway && st.gateway.services) || {}, h = '';
    if (!st.gateway || st.gateway.ok === false) return '<div class="aiab-note aiab-warn">AI 网关不可用，无法计算分级链。</div>';
    h += '<div class="aiab-note">网关按「硬件 + 预算（当前 <b>' + esc((st.gateway.services && st.budget && st.budget.resolved) || '—') + '</b>）+ 可用性」实时计算；本地 LLM 档位（8080/8081）与在线（需 Key）都未就绪时自动落到规则兜底。</div>';
    GW_SVC_ORDER.forEach(function(svc){
      var s = svcs[svc];
      if (!s) return;
      var ch = s.chain || [], prim = s.primary;
      h += '<div class="aiab-gwrow">';
      h += '<div class="aiab-gw-h"><b>' + esc(s.label || svc) + '</b><span class="aiab-tag">' + esc(svc) + '</span></div>';
      if (prim){
        h += '<div class="aiab-gw-p"><span class="aiab-k">首选</span>' + esc(prim.name) + ' <span class="aiab-mut">· ' + esc(prim.cost_level || '') + '</span></div>';
        if (ch.length > 1){
          h += '<div class="aiab-gw-f"><span class="aiab-k">回退</span>' + esc(ch.slice(1, 4).map(function(e){ return e.name; }).join(' → '))
            + (s.chain_total > 4 ? (' …（共 ' + s.chain_total + ' 项）') : '') + '</div>';
        } else {
          h += '<div class="aiab-gw-f"><span class="aiab-k">回退</span>无其它可用提供方</div>';
        }
        if (prim.reason) h += '<div class="aiab-gw-f">' + esc(prim.reason) + '</div>';
      } else {
        h += '<div class="aiab-gw-p aiab-mut">当前无可用提供方（受预算 / 显存闸门 / 网络 / Key / 模型部署限制）</div>';
      }
      h += '</div>';
    });
    return h;
  }

  function htmlAsrRoute(st){
    var a = st.asr_routing || {}, h = '';
    if (!a.primary && !a.chain_ids) return '<div class="aiab-note aiab-mut">网关未返回 ASR 路由信息。</div>';
    h += '<div class="aiab-chips">';
    h += chip('语种', String(a.lang || 'unknown') + (a.lang === 'unknown' ? '（未指定，按未知语种路由）' : ''));
    h += chip('预算', String(a.budget || '—'));
    h += chip('内存档', a.high_ram ? '≥32GB 高内存' : (a.low_spec ? '低配 / 省电' : '常规'));
    h += chip('时间戳需求', a.need_timestamps ? '需要高精度词级时间戳' : '不需要');
    h += '</div>';
    h += '<div class="aiab-gwrow"><div class="aiab-gw-h"><b>当前首选：' + esc(a.primary_name || a.primary || '无') + '</b><span class="aiab-tag">' + esc(a.primary || '') + '</span></div>';
    if (a.reason) h += '<div class="aiab-gw-p">' + esc(a.reason) + '</div>';
    if (a.prefer && a.prefer !== 'auto'){
      h += '<div class="aiab-gw-f"><span class="aiab-k">用户偏好</span>' + esc(a.prefer) + (a.prefer_applied ? '（已锁定为首选）' : '（未部署/不在链内，仍按自动路由）') + (a.prefer_note ? (' · ' + esc(a.prefer_note)) : '') + '</div>';
    }
    if ((a.chain_ids || []).length) h += '<div class="aiab-gw-f"><span class="aiab-k">回退链</span>' + esc(a.chain_ids.slice(0, 8).join(' → ')) + '</div>';
    h += '</div>';
    h += '<div class="aiab-mut">依据来自 W44 换模实测（work/asr_bench/REPORT.md：8 首原混音 + 7 首分离人声）：Cohere 文本 CER 最低、FunASR 中文最强、FireRed 时间戳最准、SenseVoice 最小最快、Whisper 端到端最稳。</div>';
    return h;
  }

  function htmlPlan(st){
    var plan = st.plan || {}, scenes = plan.scenes || [], lp = st.llm_plan || {}, basis = plan.basis || {}, h = '';
    var hw = st.hardware || {};
    h += '<div class="aiab-chips">';
    h += chip('预算档', String(basis.budget || '—') + (basis.budget_requested && basis.budget_requested !== basis.budget ? ('（请求 ' + basis.budget_requested + '）') : ''));
    h += chip('空闲显存', hw.has_nvidia ? fmtMb(basis.vram_free_mb) : '无独显信息');
    h += chip('网络', basis.network_online === true ? '在线' : (basis.network_online === false ? '离线' : '未知'));
    h += chip('已配自定义 API', String(basis.custom_api_count == null ? 0 : basis.custom_api_count) + ' 个');
    h += '</div>';
    h += '<div class="aiab-box"><div class="aiab-note"><span class="aiab-k">歌词找词</span>当前首选 <b>' + esc(lp.primary_label || '无可用大模型') + '</b>'
      + (lp.primary ? ('（' + esc(lp.primary) + '）') : '') + '</div>';
    if (lp.policy) h += '<div class="aiab-mut">' + esc(lp.policy) + '</div>';
    if (lp.note) h += '<div class="aiab-note aiab-warn">' + esc(lp.note) + '</div>';
    h += '</div>';
    if (!scenes.length){ h += '<div class="aiab-note aiab-mut">暂无场景方案（等待网关与桥接状态）。</div>'; return h; }
    scenes.forEach(function(sc){
      h += '<div class="aiab-scene"><div class="aiab-scene-h"><b>' + esc(sc.name) + '</b><span class="aiab-cost ' + costCls(sc.cost) + '">预期开销 ' + esc(sc.cost) + '</span></div>';
      h += '<div class="aiab-mut">' + esc(sc.desc || '') + '</div>';
      (sc.picks || []).forEach(function(p){
        h += '<div class="aiab-pick"><span class="aiab-svc">' + esc(p.svc_label || p.svc) + '</span><span class="aiab-model">' + esc(p.model || '—') + '</span>'
          + '<span class="aiab-cost ' + costCls(p.cost_level) + '">' + esc(p.cost_level || '') + '</span>'
          + (p.note ? ('<div class="aiab-pick-note">' + esc(p.note) + '</div>') : '') + '</div>';
      });
      h += '</div>';
    });
    h += '<div class="aiab-mut">方案由后端 ai_ability_api 按 场景 × 电脑配置 × 预算 × 已打勾模型/已配 API × 网络 实时合成（取自网关真实链与歌词桥接可用性），不是写死的推荐。</div>';
    return h;
  }

  function htmlBench(st){
    var bm = (st.gateway && st.gateway.benchmark) || {}, en = !!(st.prefs && st.prefs.benchmark_offer_enabled), h = '';
    h += '<label class="aiab-ck"><input type="checkbox" data-aiab-pref="benchmark_offer_enabled"' + (en ? ' checked' : '') + '><span>首次使用时提示「可选性能评测」（不会自动运行）</span></label>';
    h += '<div class="aiab-chips">';
    h += chip('评测开关', bm.enabled ? '已启用' : '已停用', bm.enabled ? 'aiab-chip-good' : '');
    h += chip('询问提示（offer）', bm.offer ? '是（还未评测）' : '否');
    h += chip('已有评测结果', bm.has_results ? '是' : '否');
    h += '</div>';
    if ((bm.plan || []).length){
      h += '<div class="aiab-box">' + bm.plan.map(function(l){ return '<div class="aiab-note">' + esc(l) + '</div>'; }).join('') + '</div>';
    }
    if (bm.how) h += '<div class="aiab-mut">接口：' + esc(bm.how) + '</div>';
    if (bm.results_file) h += '<div class="aiab-mut">结果文件：' + esc(bm.results_file) + '</div>';
    h += '<div class="aiab-acts"><button type="button" class="aiab-btn" data-aiab-bench="status">查看评测状态</button><button type="button" class="aiab-btn" data-aiab-bench="run">触发评测（返回引导）</button></div>';
    var m = S.msg['__bench'] || '';
    h += '<div class="aiab-msg' + (/^✗/.test(m) ? ' aiab-msg-bad' : '') + '">' + esc(m) + '</div>';
    h += '<div class="aiab-mut">诚实标注：评测需要真实 ASR 人声样本（推理耗时/RTF/峰值 RSS），服务进程不自动执行；点「触发评测」只返回网关的引导与计划，请在桌面按引导运行。</div>';
    return h;
  }

  function stateLabel(m){
    if (m.state === 'running') return ['运行中', 'aiab-st-running'];
    if (m.state === 'stopped') return ['已部署 · 未运行', 'aiab-st-stopped'];
    if (m.state === 'external') return ['外部网关', 'aiab-st-external'];
    return ['未部署（缺模型文件）', 'aiab-st-missing'];
  }

  function htmlLocal(st){
    var rows = st.local_models || [], dep = st.deploy || {}, h = '';
    if (!rows.length) return '<div class="aiab-note aiab-mut">未读取到本地模型状态（后端 /api/ai_ability/status 未返回 local_models）。</div>';
    h += '<div class="aiab-chips">';
    h += chip('llama-server', dep.llama_exe_exists ? ('就绪 · ' + dep.llama_exe) : ('缺失 · ' + (dep.llama_exe || '—')), dep.llama_exe_exists ? 'aiab-chip-good' : 'aiab-chip-bad');
    h += chip('模型目录', (dep.models_dir_exists ? '已发现 · ' : '未发现 · ') + (dep.models_dir || '—'), dep.models_dir_exists ? 'aiab-chip-good' : 'aiab-chip-bad');
    h += chip('面板自管端口', (dep.managed_ports || []).join(' / '));
    h += '</div>';
    h += '<div class="aiab-note">打勾 = 允许接入歌词找词/选句（llm_lyric_bridge）；不打勾 = 桥接自动选型跳过该模型（手动指定也会判为不可用）。一键部署仅启动白名单模型到面板自管端口（18101–18104 / 18201–18204），并登记 PID；卸载只结束登记过且映像确为 llama-server.exe 的进程。</div>';
    rows.forEach(function(m){
      var pid = m.pid, stl = stateLabel(m), up = !!m.port_up, managed = !!m.managed;
      var acting = S.acting[pid] || '';
      var msg = S.msg[pid] || '';
      var canUndeploy = up || !!m.managed_pid;
      h += '<div class="aiab-row" data-aiab-row="' + esc(pid) + '">';
      h += '<label class="aiab-row-h"><input type="checkbox" data-aiab-local="' + esc(pid) + '"' + (m.enabled ? ' checked' : '') + (m.can_toggle ? '' : ' disabled')
        + ' title="' + (m.can_toggle ? '打勾允许接入歌词桥接' : '该模型未注册到歌词桥接选型，仅可部署/测试端口') + '"><span class="aiab-name">' + esc(m.label || m.alias || pid) + '</span>'
        + '<span class="aiab-st ' + stl[1] + '">' + esc(stl[0]) + '</span>'
        + '<span class="aiab-st">:' + esc(m.port || '—') + '</span>'
        + (m.bridge ? '' : '<span class="aiab-st">未接入桥接</span>')
        + '</label>';
      h += '<div class="aiab-meta">' + esc(m.role || '') + (m.bench ? (' · 实测：' + esc(m.bench)) : '') + '</div>';
      h += '<div class="aiab-meta aiab-mut">文件：' + (m.file ? (esc(m.file) + (m.file_exists ? ('（' + fmtMb(m.file_size_mb) + '）') : '（缺失）')) : '非单文件权重')
        + ' · ' + (up ? '端口在监听' : '端口未监听')
        + (managed ? '' : ' · 外部网关（面板不启停）')
        + (m.managed_pid ? (' · 面板已启动 PID ' + m.managed_pid) : '')
        + (m.note ? (' · ' + esc(m.note)) : '') + '</div>';
      h += '<div class="aiab-acts">';
      if (managed){
        h += '<button type="button" class="aiab-btn aiab-primary' + (acting === 'deploy' ? ' aiab-busy' : '') + '" data-aiab-act="deploy" data-aiab-id="' + esc(pid) + '"' + (up ? ' disabled' : '') + '>' + (up ? '已在运行' : (acting === 'deploy' ? '启动中…' : '一键部署')) + '</button>';
      }
      h += '<button type="button" class="aiab-btn' + (acting === 'undeploy' ? ' aiab-busy' : '') + '" data-aiab-act="undeploy" data-aiab-id="' + esc(pid) + '"' + (canUndeploy ? '' : ' disabled') + '>' + (acting === 'undeploy' ? '停止中…' : '一键卸载') + '</button>';
      h += '<button type="button" class="aiab-btn' + (acting === 'test' ? ' aiab-busy' : '') + '" data-aiab-act="test" data-aiab-id="' + esc(pid) + '">' + (acting === 'test' ? '测试中…' : '测试连接') + '</button>';
      if (m.start_hint){
        h += '<button type="button" class="aiab-btn aiab-ghost" data-aiab-copy="' + esc(pid) + '">' + (copied[pid] ? '已复制 ✓' : '复制启动命令') + '</button>';
        h += '<button type="button" class="aiab-btn aiab-ghost" data-aiab-togglehint="' + esc(pid) + '">查看命令</button>';
      }
      h += '</div>';
      if (m.start_hint) h += '<pre class="aiab-cmd" id="aiabCmd-' + esc(pid) + '" hidden>' + esc(m.start_hint) + '</pre>';
      h += '<div class="aiab-msg' + (/^✗/.test(msg) ? ' aiab-msg-bad' : '') + '" id="aiabMsg-' + esc(pid) + '">' + esc(msg) + '</div>';
      h += '</div>';
    });
    return h;
  }

  function htmlOnline(st){
    var rows = st.online_models || [], h = '';
    if (!rows.length) return '<div class="aiab-note aiab-mut">未读取到在线模型状态。</div>';
    h += '<div class="aiab-note">打勾 = 允许接入歌词桥接（含自动选型与手动指定）；Key 由环境变量或 ~/.workbuddy/models.json 提供，本面板只显示「已配置/未配置」，不显示明文。</div>';
    rows.forEach(function(m){
      var pid = m.id, acting = S.acting[pid] || '', msg = S.msg[pid] || '';
      var keyTxt = m.kind === 'anon' ? '免 Key 匿名接口' : (m.has_key ? 'Key 已配置（不显示明文）' : 'Key 未配置');
      h += '<div class="aiab-row" data-aiab-row="' + esc(pid) + '">';
      h += '<label class="aiab-row-h"><input type="checkbox" data-aiab-online="' + esc(pid) + '"' + (m.enabled ? ' checked' : '') + '><span class="aiab-name">' + esc(m.label || pid) + '</span>'
        + '<span class="aiab-st ' + (m.enabled ? (m.available ? 'aiab-st-available' : 'aiab-st-unavailable') : 'aiab-st-unavailable') + '">' + (m.enabled ? (m.available ? '可用' : '不可用') : '已停用（不接入）') + '</span>'
        + '<span class="aiab-st">' + esc(m.kind === 'anon' ? '匿名兜底' : '在线 API') + '</span></label>';
      h += '<div class="aiab-meta">' + (m.goal ? esc(m.goal) + ' · ' : '') + '模型 ' + esc(m.model || '—') + ' · ' + esc(keyTxt) + '</div>';
      h += '<div class="aiab-meta aiab-mut">' + esc(m.base_url || '') + (m.note ? (' · ' + esc(m.note)) : '') + '</div>';
      h += '<div class="aiab-acts">';
      h += '<button type="button" class="aiab-btn' + (acting === 'test' ? ' aiab-busy' : '') + '" data-aiab-act="test" data-aiab-id="' + esc(pid) + '">' + (acting === 'test' ? '测试中…' : '测试连接（只读 /models）') + '</button>';
      h += '</div>';
      h += '<div class="aiab-msg' + (/^✗/.test(msg) ? ' aiab-msg-bad' : '') + '" id="aiabMsg-' + esc(pid) + '">' + esc(msg) + '</div>';
      h += '</div>';
    });
    return h;
  }

  function htmlCustomForm(){
    var h = '';
    h += '<div class="aiab-form" id="aiabCustomForm">';
    h += '<input type="hidden" id="aiabCustId" value="">';
    h += '<div class="aiab-fgrid">'
      + '<label>名称（显示用）<input class="aiab-inp" id="aiabCustName" maxlength="40" placeholder="例如：自建中转 / SiliconFlow" autocomplete="off" spellcheck="false"></label>'
      + '<label>Base URL（OpenAI 兼容，含 /v1）<input class="aiab-inp" id="aiabCustBase" maxlength="300" placeholder="https://api.example.com/v1" autocomplete="off" spellcheck="false"></label>'
      + '<label>模型名<input class="aiab-inp" id="aiabCustModel" maxlength="80" placeholder="例如：deepseek-ai/DeepSeek-V3" autocomplete="off" spellcheck="false"></label>'
      + '<label>API Key<input class="aiab-inp" id="aiabCustKey" type="password" maxlength="400" placeholder="保存后只显示掩码；编辑时留空 = 保持不变" autocomplete="new-password" spellcheck="false"></label>'
      + '</div>';
    h += '<div class="aiab-acts"><button type="button" class="aiab-btn aiab-primary" data-aiab-cust="save">保存并接入</button>'
      + '<button type="button" class="aiab-btn" data-aiab-cust="clear">清空表单</button>'
      + '<span class="aiab-msg aiab-msg-bad" id="aiabCustMsg"></span></div>';
    h += '<div class="aiab-mut">保存到后端 ai_ability_prefs.json（Key 明文只存在于该本地文件，不回传浏览器/HTML/日志，列表只显示掩码）；启用后以 custom_* 注册进歌词桥接（排在自动顺序末尾）；「测试连接」只做 GET /models（4 秒超时、只读、不发 chat 不烧 token）。</div>';
    h += '</div><div id="aiabCustomList"></div>';
    return h;
  }

  function htmlFor(uid, st){
    if (uid === 'ai-llm-assist') return '';   /* 静态内容，由 hydrate 首渲染 */
    if (!st) return '<div class="aiab-note aiab-mut">正在读取 AI 能力状态…</div>';
    if (st.ok === false) return '<div class="aiab-note aiab-warn">' + esc(st.error || S.err || 'AI 能力后端未接入或返回异常') + '</div>';
    var warn = S.err ? ('<div class="aiab-note aiab-warn">' + esc(S.err) + '</div>') : '';
    if (uid === 'ai-hw') return warn + htmlHw(st);
    if (uid === 'ai-budget') return warn + htmlBudget(st);
    if (uid === 'ai-gw') return warn + htmlGw(st);
    if (uid === 'ai-asr-route') return warn + htmlAsrRoute(st);
    if (uid === 'ai-plan') return warn + htmlPlan(st);
    if (uid === 'ai-bench') return warn + htmlBench(st);
    if (uid === 'ai-local') return warn + htmlLocal(st);
    if (uid === 'ai-online') return warn + htmlOnline(st);
    if (uid === 'ai-custom-list') return warn + htmlCustomList(st);
    if (uid === 'ai-asr') return warn + htmlAsr(st);
    if (uid === 'ai-stem') return warn + htmlStem(st);
    return '';
  }

  function htmlCustomList(st){
    var rows = st.custom_apis || [], h = '';
    if (!rows.length) return '<div class="aiab-note aiab-mut">还没有自定义 API。填入上方表单保存后会出现在这里（可勾选启用 / 测试 / 编辑 / 删除）。</div>';
    rows.forEach(function(c){
      var id = c.id, acting = S.acting[id] || '', msg = S.msg[id] || '';
      h += '<div class="aiab-row" data-aiab-row="' + esc(id) + '">';
      h += '<label class="aiab-row-h"><input type="checkbox" data-aiab-cust-en="' + esc(id) + '"' + (c.enabled ? ' checked' : '') + '><span class="aiab-name">' + esc(c.name || id) + '</span>'
        + '<span class="aiab-st ' + (c.enabled ? (c.available ? 'aiab-st-available' : 'aiab-st-stopped') : 'aiab-st-unavailable') + '">' + (c.enabled ? (c.available ? '可用' : '已启用（未探测）') : '已停用') + '</span>'
        + '<span class="aiab-tag">' + esc(id) + '</span></label>';
      h += '<div class="aiab-meta aiab-mut">' + esc(c.base_url) + ' · 模型 ' + esc(c.model || '—') + ' · Key：' + (c.has_key ? esc(c.key_masked || '已配置') : '未配置') + '</div>';
      h += '<div class="aiab-acts">'
        + '<button type="button" class="aiab-btn' + (acting === 'test' ? ' aiab-busy' : '') + '" data-aiab-cust-test="' + esc(id) + '">' + (acting === 'test' ? '测试中…' : '测试连接') + '</button>'
        + '<button type="button" class="aiab-btn" data-aiab-cust-edit="' + esc(id) + '">编辑</button>'
        + '<button type="button" class="aiab-btn" data-aiab-cust-del="' + esc(id) + '">删除</button></div>';
      h += '<div class="aiab-msg' + (/^✗/.test(msg) ? ' aiab-msg-bad' : '') + '" id="aiabCustMsg-' + esc(id) + '">' + esc(msg) + '</div>';
      h += '</div>';
    });
    return h;
  }

  function htmlAsr(st){
    var rows = st.asr_models || [], cur = (st.prefs && st.prefs.asr_prefer) || 'auto', h = '';
    var ar = st.asr_routing || {};
    h += '<div class="aiab-opts">';
    h += '<button type="button" class="aiab-opt' + (cur === 'auto' ? ' on' : '') + '" data-aiab-asr="auto" aria-pressed="' + (cur === 'auto' ? 'true' : 'false') + '"><b>自动（按语种 + 预算 + 内存路由）</b><span class="aiab-st ' + (cur === 'auto' ? 'aiab-st-available' : '') + '">' + (cur === 'auto' ? '当前选择' : '可选') + '</span>'
      + '<small>当前生效首选：' + esc(ar.primary_name || ar.primary || '—') + (ar.reason ? (' · ' + esc(ar.reason)) : '') + '</small></button>';
    rows.forEach(function(m){
      var on = cur === m.key;
      h += '<button type="button" class="aiab-opt' + (on ? ' on' : '') + '" data-aiab-asr="' + esc(m.key) + '" aria-pressed="' + (on ? 'true' : 'false') + '">'
        + '<b>' + esc(m.label) + '</b>'
        + '<span class="aiab-st ' + (on ? 'aiab-st-available' : (m.installed ? 'aiab-st-stopped' : 'aiab-st-missing')) + '">' + (on ? '当前选择' : (m.installed ? '已部署' : '未部署')) + '</span>'
        + '<small>' + esc(m.pos) + '</small>'
        + '<small class="aiab-mut">实测：CER ' + (m.cer_mix != null ? m.cer_mix : '—') + ' · RTF ' + (m.rtf != null ? m.rtf : '—') + ' · 端到端 ' + (m.e2e_acc != null ? (Math.round(num(m.e2e_acc) * 100) + '%') : '—')
        + ' · MAE ' + (m.mae_ms != null ? (m.mae_ms + 'ms') : '—') + ' · 语种 ' + esc(m.langs || '—') + '</small></button>';
    });
    h += '</div>';
    h += '<div class="aiab-mut">偏好写入 ai_ability_prefs.json，并作用于 AI 网关 ASR 路由的首选锁定（模型未部署或不在当前预算链内时仍按自动路由）；当前生产字幕链路（asr_worker.py）仍是 faster-whisper，接入后此偏好才会改变实际转写模型。</div>';
    return h;
  }

  function htmlStem(st){
    var hv = st.heavy || {}, on = !!hv.stem_sep_enabled, h = '';
    h += '<label class="aiab-ck"><input type="checkbox" data-aiab-pref="stem_sep_enabled"' + (on ? ' checked' : '') + '><span>允许 AI 网关调度本地人声分离 / 强消音（STEM_SEP）</span></label>';
    h += '<div class="aiab-chips">';
    h += chip('开关', on ? '已允许' : '已停用（重资源关闭）', on ? 'aiab-chip-good' : '');
    h += chip('Kim_Vocal_2.onnx', hv.sep_model_exists ? ('已部署 · ' + (hv.sep_model_path || '')) : ('未找到 · ' + (hv.sep_model_path || '—')), hv.sep_model_exists ? 'aiab-chip-good' : 'aiab-chip-bad');
    h += '</div>';
    h += '<div class="aiab-mut">关闭后网关 STEM_SEP 的本地 provider（sep-local-onnx-cpu / sep-local-onnx-gpu / sep-local-pro-gpu）全部停用，仅剩手动上传兜底；K 歌模式的「AI 人声分离 / 本机增强消音」仍由 K 歌自身入口决定（本开关只作用于 AI 网关调度面）。</div>';
    return h;
  }

  function htmlLlmAssist(){
    return '<div class="aiab-llmrow"><span>长混剪 / 串烧合集 · 大模型辅助找词（AI 识别歌词）</span>'
      + '<button type="button" class="bm-llm-tg" data-bm-llm-toggle="1" role="switch" aria-checked="true" title="与歌词工具 #bmLlmTg、S2 歌词卡 #bmLlmS2Card 同一配置"><span class="dot"></span><span class="bm-llm-tgtxt">已开启</span></button></div>'
      + '<div class="bm-llm-s2hint" data-bm-llm-provinfo="1">正在读取可用模型…</div>'
      + '<div class="aiab-mut">与「歌词工具」#bmLlmTg、S2 歌词卡 #bmLlmS2Card 是同一份配置（localStorage bm_llm_assist_cfg，并同步服务端 ui_prefs.json）；本面板只复用同一开关，不另存第二份。</div>'
      + '<div class="aiab-acts"><button type="button" class="aiab-btn" data-aiab-llmtool="1">打开歌词工具</button>'
      + '<button type="button" class="aiab-btn aiab-ghost" data-aiab-refresh="1">重新读取状态</button></div>';
  }

  /* ---------------- 渲染到 DOM ---------------- */
  function renderAll(){
    var root = byId('bmS2Root'); if (!root) return;
    var pane = root.querySelector('[data-bm-s2-pane="' + GROUP_ID + '"]'); if (!pane) return;
    for (var i = 0; i < ITEMS.length; i++){
      var u = ITEMS[i];
      var body = pane.querySelector('.bmS2-item[data-bm-s2-uid="' + u + '"] .aiab-body');
      if (!body) continue;
      try{
        if (u === 'ai-llm-assist'){
          if (!body.__init){ body.innerHTML = htmlLlmAssist(); body.__init = 1; }
          continue;
        }
        if (u === 'ai-custom'){
          if (!body.__init){ body.innerHTML = htmlCustomForm(); body.__init = 1; }
          var list = body.querySelector('#aiabCustomList');
          if (list){ var lh = htmlFor('ai-custom-list', S.status); if (list.__sig !== lh){ list.innerHTML = lh; list.__sig = lh; } }
          continue;
        }
        var h = htmlFor(u, S.status);
        if (body.__sig !== h){ body.innerHTML = h; body.__sig = h; }
      }catch(e){ err('render:' + u + ':' + (e && e.message || e)); }
    }
  }

  /* ---------------- 网络 ---------------- */
  function getJson(url){
    return fetch(url, { cache: 'no-store', credentials: 'same-origin' }).then(function(r){
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    });
  }
  function postJson(url, body){
    try{
      return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }).then(function(r){
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      }).catch(function(e){ return { ok: false, error: '请求失败：' + (e && e.message || e) }; });
    }catch(e){ return Promise.resolve({ ok: false, error: '请求失败：' + (e && e.message || e) }); }
  }

  function refresh(force, probe){
    if (S.busy) return Promise.resolve(S.status);
    if (!force && S.status && S.status.ok !== false && (Date.now() - S.at) < S.ttl) return Promise.resolve(S.status);
    S.busy = true;
    var url = '/api/ai_ability/status' + (probe ? '?refresh=1' : '');
    return getJson(url).then(function(j){
      S.busy = false;
      if (j && j.ok){ S.status = j; S.at = Date.now(); S.err = ''; }
      else { S.err = 'AI 能力状态读取失败：' + ((j && (j.error || j.gateway_error)) || '后端返回 ok=false'); if (!S.status || S.status.ok !== false) S.status = { ok: false, error: S.err }; }
      renderAll();
      return S.status;
    }).catch(function(e){
      S.busy = false;
      S.err = 'AI 能力后端未接入或不可达（GET /api/ai_ability/status）：' + (e && e.message || e);
      S.status = { ok: false, error: S.err };
      renderAll();
      return null;
    });
  }

  function savePrefs(patch, tag){
    var pr = postJson('/api/ai_ability/prefs', patch);
    return pr.then(function(j){
      if (j && j.ok){
        toast('已保存');
        if (S.status && S.status.prefs && j.prefs){
          var merged = {};
          for (var k in S.status.prefs){ if (Object.prototype.hasOwnProperty.call(S.status.prefs, k)) merged[k] = S.status.prefs[k]; }
          for (var k2 in j.prefs){ if (Object.prototype.hasOwnProperty.call(j.prefs, k2)) merged[k2] = j.prefs[k2]; }
          S.status.prefs = merged;
          // 本地开关立即反映，随后整包刷新校准（含桥接可用性重算）
          if (tag === 'local'){
            (S.status.local_models || []).forEach(function(m){ m.enabled = (merged.enabled_local_providers || []).indexOf(m.pid) >= 0; });
          }
          if (tag === 'online'){
            (S.status.online_models || []).forEach(function(m){ m.enabled = (merged.enabled_online_providers || []).indexOf(m.id) >= 0; });
          }
          S.at = 0;
        }
        renderAll();
        refresh(true, false);
      } else {
        toast('保存失败：' + ((j && j.error) || '未知错误'));
        S.err = '保存偏好失败：' + ((j && j.error) || '未知错误');
        renderAll();
        setTimeout(function(){ S.err = ''; refresh(true, false); }, 2500);
      }
      return j;
    });
  }

  function setBudget(k){
    postJson('/api/ai_ability/budget', { budget: k }).then(function(j){
      if (j && j.ok){
        toast('预算档已切换：' + k + '（网关已应用）');
        if (S.status && S.status.prefs) S.status.prefs.budget_override = j.budget_override || k;
        S.at = 0; refresh(true, false);
      } else {
        toast('切换失败：' + ((j && j.error) || '未知错误'));
      }
    });
  }

  function fmtActionResult(j, action){
    if (!j) return '✗ 无响应';
    if (j.ok){
      var t = j.note || (action === 'test' ? '连接正常' : (action === 'deploy' ? '已启动' : '已停止'));
      return '✓ ' + t;
    }
    var parts = ['✗ ' + (j.note || j.error || '操作未完成')];
    if (j.reason) parts.push('原因码：' + j.reason);
    if (j.error && j.note && j.error !== j.note) parts.push(String(j.error));
    if (j.hint) parts.push('已给出引导命令（可「复制启动命令」在桌面执行）');
    return parts.join(' · ');
  }

  function doModelAction(id, action){
    if (!id || !action || S.acting[id]) return;
    S.acting[id] = action;
    S.msg[id] = action === 'deploy' ? '正在启动 llama-server…' : (action === 'undeploy' ? '正在停止…' : '正在测试…');
    renderAll();
    postJson('/api/ai_ability/model_action', { id: id, action: action }).then(function(j){
      S.acting[id] = '';
      S.msg[id] = fmtActionResult(j, action);
      renderAll();
      if (j && j.ok && (action === 'deploy' || action === 'undeploy')){
        setTimeout(function(){ S.at = 0; refresh(true, false); }, 1600);
      }
    });
  }

  function copyText(txt){
    try{
      if (navigator.clipboard && navigator.clipboard.writeText){ return navigator.clipboard.writeText(txt); }
    }catch(e){}
    try{
      var ta = document.createElement('textarea');
      ta.value = txt; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta); ta.select();
      try{ document.execCommand('copy'); }catch(e2){}
      document.body.removeChild(ta);
    }catch(e3){}
    return null;
  }
  function hintOf(pid){
    var rows = (S.status && S.status.local_models) || [];
    for (var i = 0; i < rows.length; i++){ if (rows[i].pid === pid) return rows[i].start_hint || ''; }
    return '';
  }
  function copyHint(pid){
    var hint = hintOf(pid); if (!hint){ toast('该模型没有引导命令'); return; }
    try{ var pr = copyText(hint); if (pr && pr.catch) pr.catch(function(){}); }catch(e){}
    copied[pid] = 1; renderAll(); toast('已复制启动命令');
    setTimeout(function(){ copied[pid] = 0; try{ renderAll(); }catch(e){} }, 1600);
  }
  function toggleHint(pid){
    var el = byId('aiabCmd-' + pid); if (!el) return;
    el.hidden = !el.hidden;
  }

  function benchAction(act){
    S.msg['__bench'] = '请求中…'; renderAll();
    postJson('/api/ai_ability/benchmark', { action: act }).then(function(j){
      if (j && j.ok && j.benchmark){
        var bm = j.benchmark;
        S.msg['__bench'] = '✓ 评测开关：' + (bm.enabled ? '启用' : '停用') + ' · 询问提示：' + (bm.offer ? '是' : '否') + ' · 已有结果：' + (bm.has_results ? '是' : '否') + (bm.results_file ? (' · ' + bm.results_file) : '');
      } else if (j && j.skipped){
        S.msg['__bench'] = '✗ 未执行：' + (j.note || j.reason || '') + (j.hint ? (' · 接口：' + j.hint) : '');
      } else {
        S.msg['__bench'] = '✗ ' + ((j && (j.error || j.note)) || '请求失败');
      }
      renderAll();
    });
  }

  /* ---------------- 自定义 API 表单 ---------------- */
  function custVal(id){ var el = byId(id); return el ? String(el.value || '') : ''; }
  function custSet(id, v){ var el = byId(id); if (el) el.value = v == null ? '' : String(v); }
  function custMsg(m){ var el = byId('aiabCustMsg'); if (el) el.textContent = m || ''; }
  function slugId(name, model, taken){
    var raw = String(name || model || 'api').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_+|_+$/g, '').slice(0, 18) || 'api';
    var base = 'custom_' + raw, id = base, n = 2;
    while (taken.indexOf(id) >= 0){ id = base + '_' + n; n++; }
    return id;
  }
  function custSave(){
    var st = S.status; if (!st || st.ok === false){ custMsg('后端未就绪，无法保存'); return; }
    var id = custVal('aiabCustId').trim();
    var name = custVal('aiabCustName').trim();
    var base = custVal('aiabCustBase').trim().replace(/\/+$/, '');
    var model = custVal('aiabCustModel').trim();
    var key = custVal('aiabCustKey').trim();
    if (!/^https?:\/\/[^\s]+$/i.test(base)){ custMsg('Base URL 需以 http:// 或 https:// 开头且不含空格'); return; }
    if (!model){ custMsg('请填写模型名（如 deepseek-ai/DeepSeek-V3）'); return; }
    var list = (st.custom_apis || []).map(function(c){
      return { id: c.id, name: c.name, base_url: c.base_url, model: c.model, enabled: !!c.enabled, created_at: c.created_at || 0 };
    });
    var ids = list.map(function(c){ return c.id; });
    if (id && ids.indexOf(id) >= 0){
      var it = list[ids.indexOf(id)];
      it.name = name || model; it.base_url = base; it.model = model;
      if (key) it.api_key = key;
    } else {
      var nid = slugId(name, model, ids);
      var item = { id: nid, name: name || model, base_url: base, model: model, enabled: true };
      if (key) item.api_key = key;
      list.push(item);
      id = nid;
    }
    custMsg('保存中…');
    postJson('/api/ai_ability/prefs', { custom_apis: list }).then(function(j){
      if (j && j.ok){
        custMsg('');
        custSet('aiabCustId', ''); custSet('aiabCustName', ''); custSet('aiabCustBase', ''); custSet('aiabCustModel', ''); custSet('aiabCustKey', '');
        S.msg[id] = '✓ 已保存并接入（custom_* 已注册进歌词桥接，排在自动顺序末尾）';
        toast('自定义 API 已保存');
        if (S.status && S.status.prefs && j.prefs) S.status.prefs = j.prefs;
        S.at = 0; refresh(true, false);
      } else {
        custMsg('保存失败：' + ((j && j.error) || '未知错误'));
      }
    });
  }
  function custClear(){
    custSet('aiabCustId', ''); custSet('aiabCustName', ''); custSet('aiabCustBase', ''); custSet('aiabCustModel', ''); custSet('aiabCustKey', '');
    custMsg('已清空（取消编辑）');
  }
  function findCustom(id){
    var rows = (S.status && S.status.custom_apis) || [];
    for (var i = 0; i < rows.length; i++){ if (rows[i].id === id) return rows[i]; }
    return null;
  }
  function custEdit(id){
    var c = findCustom(id); if (!c) return;
    custSet('aiabCustId', c.id); custSet('aiabCustName', c.name || ''); custSet('aiabCustBase', c.base_url || ''); custSet('aiabCustModel', c.model || ''); custSet('aiabCustKey', '');
    custMsg('正在编辑 ' + c.id + '（API Key 留空 = 保持不变）');
    try{ var el = byId('aiabCustBase'); if (el && el.scrollIntoView) el.scrollIntoView({ block: 'center' }); }catch(e){}
  }
  function custDel(id){
    var st = S.status; if (!st || !st.custom_apis) return;
    var list = st.custom_apis.filter(function(c){ return c.id !== id; }).map(function(c){
      return { id: c.id, name: c.name, base_url: c.base_url, model: c.model, enabled: !!c.enabled, created_at: c.created_at || 0 };
    });
    postJson('/api/ai_ability/prefs', { custom_apis: list }).then(function(j){
      if (j && j.ok){ toast('已删除 ' + id); if (S.status && j.prefs) S.status.prefs = j.prefs; S.at = 0; refresh(true, false); }
      else { S.msg[id] = '✗ 删除失败：' + ((j && j.error) || '未知错误'); renderAll(); }
    });
  }
  function custToggle(id, checked){
    var st = S.status; if (!st || !st.custom_apis) return;
    var list = st.custom_apis.map(function(c){
      return { id: c.id, name: c.name, base_url: c.base_url, model: c.model, enabled: (c.id === id ? !!checked : !!c.enabled), created_at: c.created_at || 0 };
    });
    savePrefs({ custom_apis: list }, 'custom');
  }

  /* ---------------- 打勾 → enabled_* 列表 ---------------- */
  function toggleLocal(pid, checked){
    var st = S.status; if (!st) return;
    var all = (st.local_models || []).filter(function(m){ return m.bridge; }).map(function(m){ return m.pid; });
    var cur = (st.prefs && st.prefs.enabled_local_providers) ? st.prefs.enabled_local_providers.slice() : all.slice();
    var i = cur.indexOf(pid);
    if (checked && i < 0) cur.push(pid);
    if (!checked && i >= 0) cur.splice(i, 1);
    var ordered = all.filter(function(x){ return cur.indexOf(x) >= 0; });
    savePrefs({ enabled_local_providers: ordered }, 'local');
  }
  function toggleOnline(pid, checked){
    var st = S.status; if (!st) return;
    var all = (st.online_models || []).map(function(m){ return m.id; });
    var cur = (st.prefs && st.prefs.enabled_online_providers) ? st.prefs.enabled_online_providers.slice() : all.slice();
    var i = cur.indexOf(pid);
    if (checked && i < 0) cur.push(pid);
    if (!checked && i >= 0) cur.splice(i, 1);
    var ordered = all.filter(function(x){ return cur.indexOf(x) >= 0; });
    savePrefs({ enabled_online_providers: ordered }, 'online');
  }
  function togglePref(key, checked){
    var patch = {}; patch[key] = !!checked;
    savePrefs(patch, 'pref');
  }

  /* ---------------- 事件委托 ---------------- */
  function onClick(e){
    var t = e.target; if (!t || !t.closest) return;
    var host = t.closest('#bmS2Root [data-aiab-item]'); if (!host) return;
    var b;
    try{
      if ((b = t.closest('[data-aiab-budget]'))){ e.preventDefault(); setBudget(b.getAttribute('data-aiab-budget')); return; }
      if ((b = t.closest('[data-aiab-act]'))){ e.preventDefault(); doModelAction(b.getAttribute('data-aiab-id'), b.getAttribute('data-aiab-act')); return; }
      if ((b = t.closest('[data-aiab-copy]'))){ e.preventDefault(); copyHint(b.getAttribute('data-aiab-copy')); return; }
      if ((b = t.closest('[data-aiab-togglehint]'))){ e.preventDefault(); toggleHint(b.getAttribute('data-aiab-togglehint')); return; }
      if ((b = t.closest('[data-aiab-asr]'))){ e.preventDefault(); savePrefs({ asr_prefer: b.getAttribute('data-aiab-asr') }, 'asr'); return; }
      if ((b = t.closest('[data-aiab-bench]'))){ e.preventDefault(); benchAction(b.getAttribute('data-aiab-bench')); return; }
      if ((b = t.closest('[data-aiab-cust]'))){ e.preventDefault(); if (b.getAttribute('data-aiab-cust') === 'save') custSave(); else custClear(); return; }
      if ((b = t.closest('[data-aiab-cust-test]'))){ e.preventDefault(); doModelAction(b.getAttribute('data-aiab-cust-test'), 'test'); return; }
      if ((b = t.closest('[data-aiab-cust-edit]'))){ e.preventDefault(); custEdit(b.getAttribute('data-aiab-cust-edit')); return; }
      if ((b = t.closest('[data-aiab-cust-del]'))){ e.preventDefault(); custDel(b.getAttribute('data-aiab-cust-del')); return; }
      if ((b = t.closest('[data-aiab-refresh]'))){ e.preventDefault(); S.at = 0; refresh(true, false); return; }
      if ((b = t.closest('[data-aiab-llmtool]'))){ e.preventDefault(); var lb = byId('bmLyricConsoleBtn'); if (lb) lb.click(); return; }
    }catch(ex){ err('click:' + (ex && ex.message || ex)); }
  }
  function onChange(e){
    var t = e.target; if (!t || !t.closest) return;
    var host = t.closest('#bmS2Root [data-aiab-item]'); if (!host) return;
    try{
      var pid = t.getAttribute && t.getAttribute('data-aiab-local');
      if (pid){ toggleLocal(pid, !!t.checked); return; }
      var oid = t.getAttribute && t.getAttribute('data-aiab-online');
      if (oid){ toggleOnline(oid, !!t.checked); return; }
      var pf = t.getAttribute && t.getAttribute('data-aiab-pref');
      if (pf){ togglePref(pf, !!t.checked); return; }
      var cid = t.getAttribute && t.getAttribute('data-aiab-cust-en');
      if (cid){ custToggle(cid, !!t.checked); return; }
    }catch(ex){ err('change:' + (ex && ex.message || ex)); }
  }

  /* ---------------- 壳钩子 / 自愈 tick ---------------- */
  var lastGroup = '';
  function onS2Change(){
    try{
      ensureGroup();
      var root = byId('bmS2Root'); if (!root) return;
      var api = window.__bmS2;
      if (api && api.state && !api.state().built) return;
      ensureShell();
      hydrate();
      var cur = (api && api.state) ? api.state().group : '';
      if (cur === GROUP_ID || lastGroup === GROUP_ID){
        var need = !S.status || (S.status && S.status.ok === false) || (Date.now() - S.at) > S.ttl;
        if (need) refresh(false, false);
        renderAll();
      }
      lastGroup = cur || lastGroup;
    }catch(e){ err('onS2:' + (e && e.message || e)); }
  }
  function tick(){
    try{
      ensureGroup();
      var api = window.__bmS2; if (!api || !api.state) return;
      var st = api.state();
      if (!st.open) return;
      ensureShell();
      hydrate();
      if (st.group === GROUP_ID){
        if (!S.status && !S.busy) refresh(false, false);
        else if (S.status && S.status.ok !== false && (Date.now() - S.at) > S.ttl && !S.busy) refresh(false, false);
        else renderAll();
      }
      lastGroup = st.group || lastGroup;
    }catch(e){ err('tick:' + (e && e.message || e)); }
  }
  function hookS2(){
    var api = window.__bmS2; if (!api || api.__aiabHooked) return;
    try{ api.__aiabHooked = true; }catch(e){}
    ['open', 'setGroup', 'setSub', 'refresh', 'rebuild'].forEach(function(fn){
      var o = api[fn]; if (typeof o !== 'function') return;
      api[fn] = function(){
        var r = o.apply(this, arguments);
        try{ onS2Change(); }catch(e){}
        return r;
      };
    });
  }

  function start(){
    ensureGroup();
    hookS2();
    try{
      document.addEventListener('click', onClick, false);
      document.addEventListener('change', onChange, false);
    }catch(e){}
    if (!tickTimer){ try{ tickTimer = setInterval(tick, 1000); }catch(e2){} }
    try{ onS2Change(); }catch(e3){}
  }

  window.__bmAiAbility = {
    ver: VER,
    groupId: GROUP_ID,
    items: ITEMS.slice(),
    group: AIAB_GROUP,
    state: function(){
      var D = window.__bmS2_DATA;
      var hasGroup = false;
      if (D && D.groups){ for (var i = 0; i < D.groups.length; i++){ if (D.groups[i] && D.groups[i].id === GROUP_ID) hasGroup = true; } }
      var root = byId('bmS2Root');
      return {
        ver: VER, hasGroup: hasGroup, groupsInData: (D && D.groups) ? D.groups.length : 0,
        hasShell: !!(root && root.querySelector('[data-bm-s2-pane="' + GROUP_ID + '"]')),
        itemsHydrated: root ? root.querySelectorAll('[data-bm-s2-pane="' + GROUP_ID + '"] [data-aiab="1"]').length : 0,
        hasStatus: !!(S.status && S.status.ok !== false), statusAt: S.at, busy: !!S.busy, err: S.err,
        msg: S.msg, errors: errs.slice(-10)
      };
    },
    refresh: function(force, probe){ return refresh(!!force, !!probe); },
    tick: tick,
    htmlFor: function(uid, st){ return htmlFor(uid, st || S.status); },
    _setStatus: function(st){ S.status = st || null; S.at = Date.now(); },
    _post: postJson
  };

  try{ ensureGroup(); hookS2(); }catch(e0){ err('boot:' + (e0 && e0.message || e0)); }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
  else start();
})();
