
/* ===== W61 · 设置 AI 页重做（档位 bar + 每档卡片 + 真实接口 + 降级；自包含 IIFE，幂等 window.__bmAi61）=====
 * 兼容：不删旧 AI 条目、不改既有 id —— 只给 [data-bm-s2-pane="ai"] 加 .bm61-on 在主视图隐藏旧列表（DOM 保留），
 *       页脚「旧版详细设置」(.bm61-legacy-open) 可原样展开旧 W47/W48/W54/W56 面板；旧入口 / 搜索命中仍可用。
 * 数据源（全部真实接口，失败降级，不编造数字）：
 *   GET  /api/hardware · /api/models/catalog · /api/models/status · /api/ai_ability/status · /api/degrade/policy
 *   POST /api/ai/route（路由预览）· /api/ai_ability/prefs（切档 / 插件）· /api/ai_ability/model_action（ensure|deploy|test）
 *        /api/ai_ability/deploy_recommended（一键部署当前档）· /api/assistant/ensure_provider（旧后端 ensure 回退）
 * 复用 window.__bmAiTierW56.api 的纯函数（buildPlanFromContract 等）；不可用时回退 /api/ai_ability/status.ai_tier。
 * 回滚开关：window.__BM_W61_AIUI = false/0 → IIFE 直接 return（旧 AI 面板原样显示）。
 * 测试钩子：window.__bmAi61 = { ver, html, htmlBar, htmlDetail, api:{...}, state, refresh, applyRes, preview, tick } */
(function(){
  'use strict';
  if (window.__bmAi61 && window.__bmAi61.ver) return;
  var VER = 'w61-aiui-1.0';
  if (window.__BM_W61_AIUI === false || window.__BM_W61_AIUI === 0 || window.__BM_W61_AIUI === '0' || window.__BM_W61_AIUI === 'false') return;
  var ROOT_ID = 'bmAi61Root';
  var LS_KEY = 'bm_ai_tier_w56_v1';
  var GATEWAY_CMD_DEFAULT = 'python D:\\AI\\ctl\\ai_ctl.py start';
  var TTL = 6000, ROUTE_TTL = 30000;

  var Q = { plan: null, raw: null, src: '', at: 0, busy: false, fetching: false,
            preview: 0, previewLocked: 0, msg: '', msgCls: '',
            dragging: false, drag: null, lastPtrUp: 0,
            adv: false, legacy: false, act: {}, ensured: {},
            err: '', deg: null, degErr: '', route: null, routeAt: 0, routeErr: '',
            dlTimer: null, lastLs: '' };
  var errs = [];

  function $(s, r){ try{ return (r || document).querySelector(s); }catch(e){ return null; } }
  function byId(i){ try{ return document.getElementById(i); }catch(e){ return null; } }
  function err(m){ try{ errs.push(String(m)); if (errs.length > 30) errs.shift(); }catch(e){} }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]; }); }
  function num(v, d){ var n = parseFloat(v); return isFinite(n) ? n : (d == null ? 0 : d); }
  function fmtG(v){ var s = num(v).toFixed(1); return s.slice(-2) === '.0' ? s.slice(0, -2) : s; }
  function fmtMB(gb){ return fmtG(gb) + ' GB'; }
  function fmtSz(v){ var s = num(v).toFixed(2); s = s.replace(/0+$/, '').replace(/\.$/, ''); return s; }
  function fmtMB2(gb){ return fmtSz(gb) + ' GB'; }
  function clip(s, n){ s = String(s == null ? '' : s); return s.length > n ? (s.slice(0, n - 1) + '…') : s; }
  function fmtTime(ts){ try{ if (!ts) return '—'; var d = new Date(ts * 1000); function p(n){ return n < 10 ? ('0' + n) : ('' + n); } return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds()); }catch(e){ return '—'; } }
  function toast(m){ try{ if (typeof toastSafe === 'function'){ toastSafe(String(m), 1900); return; } }catch(e){} try{ console.log('[AI档位] ' + m); }catch(e2){} }
  function W56api(){ try{ return (window.__bmAiTierW56 && window.__bmAiTierW56.api) || null; }catch(e){ return null; } }
  function gatewayCmd(){ try{ return (window.__bmAiTierW56 && window.__bmAiTierW56.gatewayCmd) || GATEWAY_CMD_DEFAULT; }catch(e){ return GATEWAY_CMD_DEFAULT; } }

  var ST_CLS = { running: 'ok', downloaded: 'warn', not_downloaded: 'warn', missing: 'bad', need_gateway: 'warn', locked: 'mute' };
  var ST_IC = { running: '▶', downloaded: '◐', not_downloaded: '↓', missing: '○', need_gateway: '⇄', locked: '🔒' };
  var BN_LABEL = { ram: '缺内存', vram: '缺显存', disk: '缺磁盘', gateway: '网关离线', license: '许可证未接受' };
  function stateCls(st){ return ST_CLS[st] || 'mute'; }
  function stateIc(st){ return ST_IC[st] || '○'; }
  function bnLabel(bn){ return BN_LABEL[String(bn || '')] || (bn ? String(bn) : ''); }

  /* ---------------- 档位访问 / 上限（与 W56 同口径） ---------------- */
  function tiersOf(plan){ return (plan && plan.tiers) || []; }
  function tierAt(plan, no){ var arr = tiersOf(plan), n = parseInt(no, 10); for (var i = 0; i < arr.length; i++){ if (parseInt(arr[i].no, 10) === n) return arr[i]; } return arr[0] || null; }
  function tierOf(plan, tid){ var arr = tiersOf(plan); for (var i = 0; i < arr.length; i++){ if (arr[i] && arr[i].tier === tid) return arr[i]; } return null; }
  function maxReach(plan){ var n = parseInt(plan && plan.max_no, 10); if (!isFinite(n) || n < 0) return -1; return Math.max(0, Math.min(3, n)); }
  function curIdxOf(plan){ var n = parseInt(plan && plan.current_no, 10); if (!isFinite(n) || n < 0) n = 0; return Math.max(0, Math.min(3, n)); }
  function clampIdx(plan, raw){
    var n = parseInt(raw, 10); if (!isFinite(n)) n = curIdxOf(plan);
    n = Math.max(0, Math.min(3, n));
    var mx = maxReach(plan);
    if (mx < 0) return { no: 0, was: n, clamped: true, reason: (tierAt(plan, n) || {}).lock_reason || '当前硬件未达任何主档预算' };
    if (n > mx) return { no: mx, was: n, clamped: true, reason: (tierAt(plan, n) || {}).lock_reason || ('第 ' + n + ' 档超出本机硬件上限') };
    return { no: n, was: n, clamped: false, reason: '' };
  }

  /* ---------------- 能力标签（来自 catalog.capabilities / caps） ---------------- */
  var CAP_LABELS = { console_route: '对话 / MCP', lyric_select: '歌词找词', lyric_align: '字幕打轴', fuzzy_intent: '控制台意图',
                     readonly_qa: '仅只读问答', longmix_judge: '长混剪仲裁', gateway: '网关托管', json: 'JSON 输出',
                     lyric_proofread: '歌词校对', long_context: '长上下文', multimodal: '多模态', vision: '视觉', lyric_rerank: '找词重排' };
  var CAT4 = [
    ['对话', function(a){ return a.indexOf('console_route') >= 0 || a.indexOf('readonly_qa') >= 0; }],
    ['歌词', function(a){ return a.indexOf('lyric_select') >= 0 || a.indexOf('lyric_align') >= 0 || a.indexOf('lyric_proofread') >= 0; }],
    ['字幕', function(a, c){ return a.indexOf('lyric_align') >= 0 || !!c.workflow; }],
    ['控制台', function(a){ return a.indexOf('console_route') >= 0 || a.indexOf('fuzzy_intent') >= 0; }]
  ];
  function catTier(tid){
    var cat = Q.raw && Q.raw.cat; var arr = (cat && cat.tiers) || [];
    for (var i = 0; i < arr.length; i++){ if (arr[i] && String(arr[i].tier) === String(tid)) return arr[i]; }
    return null;
  }
  function capsOf(t){
    var ct = catTier(t.tier);
    if (ct && ct.caps && typeof ct.caps === 'object') return ct.caps;
    return (t && t.caps) || {};
  }
  function capListOf(t){
    var ct = catTier(t.tier);
    var a = (ct && ct.capabilities && ct.capabilities.length) ? ct.capabilities : ((t && t.capabilities) || []);
    return (a && a.slice) ? a.slice() : [];
  }
  function htmlCaps(t){
    var c = capsOf(t), arr = capListOf(t), h = '<div class="bm61-caps" data-ai61-caps="1">';
    CAT4.forEach(function(x){
      var on = false; try{ on = !!x[1](arr, c); }catch(e){}
      h += '<span class="bm61-cap' + (on ? '' : ' off') + '" title="' + esc(on ? ('契约声明支持：' + x[0]) : ('契约未声明：' + x[0])) + '">' + (on ? '✓ ' : '— ') + esc(x[0]) + '</span>';
    });
    var seen = {};
    arr.forEach(function(k){
      if (['console_route', 'lyric_select', 'lyric_align', 'fuzzy_intent'].indexOf(k) >= 0) return;
      if (seen[k]) return; seen[k] = 1;
      h += '<span class="bm61-cap" title="契约能力标识 ' + esc(k) + '">' + esc(CAP_LABELS[k] || k) + '</span>';
    });
    return h + '</div>';
  }

  /* ---------------- 计划构建（契约优先 → status.ai_tier 降级） ---------------- */
  function buildPlan(hw, cat, st, ab, deg){
    var api = W56api();
    var gotContract = !!(hw && cat && st && hw.ok !== false && cat.ok !== false && st.ok !== false && (cat.tiers || []).length);
    if (gotContract && api && typeof api.buildPlanFromContract === 'function'){
      try{ return { plan: api.buildPlanFromContract(hw, cat, st, (ab && ab.ok !== false) ? ab : null), src: 'contract' }; }
      catch(e){ err('plan:' + (e && e.message || e)); }
    }
    if (ab && ab.ok && ab.ai_tier && ab.ai_tier.ok) return { plan: ab.ai_tier, src: 'fallback' };
    return { plan: null, src: '' };
  }

  /* ---------------- 纯渲染 ---------------- */
  function htmlKpi(cls, k, v, sub, attr){
    return '<div class="bm61-kpi ' + cls + '" data-ai61-kpi="' + esc(attr) + '"><span>' + esc(k) + '</span><b title="' + esc(v) + '">' + esc(v) + '</b><i title="' + esc(sub) + '">' + esc(sub) + '</i></div>';
  }
  function htmlSummary(plan){
    var rec = tierOf(plan, plan.recommended) || tiersOf(plan)[0] || {};
    var cur = tierOf(plan, plan.current) || tiersOf(plan)[0] || {};
    var gw = tierOf(plan, 't3') || {};
    var hw = plan.hardware || {};
    var gwOn = !!(gw.reachable || hw.gateway_up);
    var h = '<div class="bm61-sum" data-ai61-sum="1">';
    h += htmlKpi('rec', '自动推荐档', (plan.recommended || '—') + ' · ' + (rec.name || ''), (((rec.model || {}).name) || '') + ' · ' + (rec.state_label || ''), 'rec');
    h += htmlKpi('cur', '当前实际档', (plan.current || '—') + ' · ' + (cur.name || ''), (((cur.model || {}).name) || '') + ' · ' + (cur.state_label || ''), 'cur');
    h += htmlKpi('gw' + (gwOn ? ' on' : ''), '网关档', 't3 · ' + (gw.short || gw.name || '千问四 A35B'), (gwOn ? '网关在线 / 可达' : '网关离线（8091 未监听）') + ' · ' + (gw.state_label || ''), 'gw');
    return h + '</div>';
  }
  function htmlNote(plan){
    var hw = plan.hardware || {};
    var h = '<div class="bm61-note" data-ai61-note="1">';
    h += '<span><b>硬件：</b>内存 ' + esc(fmtG(hw.ram_avail_gb) + '/' + fmtG(hw.ram_total_gb) + ' GB（可用/总）') + ' · '
      + (hw.has_gpu ? ('显存 ' + esc(fmtG(hw.vram_free_gb) + '/' + fmtG(hw.vram_total_gb) + ' GB') + (hw.gpu_name ? ('（' + esc(hw.gpu_name) + '）') : '')) : '无独显')
      + ' · 模型盘可用 ' + (num(hw.disk_free_gb, -1) >= 0 ? (esc(fmtG(hw.disk_free_gb)) + ' GB') : '未知') + ' · 8091 网关' + (hw.gateway_up ? '在线' : '离线') + '</span>';
    h += '<span><b>推荐依据：</b>' + esc(plan.recommended_reason || '—') + '</span>';
    if (plan.user_locked && plan.user_locked_note) h += '<span class="warn">' + esc(plan.user_locked_note) + '</span>';
    if (Q.deg){
      var lv = Q.deg.level != null ? String(Q.deg.level) : '';
      h += '<span data-ai61-deg="' + esc(lv) + '"><b>降级策略：</b>' + esc((lv || Q.deg.level_label || '—') + ' · ' + (Q.deg.allow_ai ? '允许 AI 介入' : '禁用 AI 介入') + (Q.deg.level_name ? ('（' + Q.deg.level_name + '）') : '')) + '</span>';
    } else {
      h += '<span data-ai61-deg=""><b>降级策略：</b>' + esc(Q.degErr || '未读取（/api/degrade/policy 不可用）') + '</span>';
    }
    if (Q.route){
      h += '<span data-ai61-route="1"><b>网关路由：</b>' + esc((Q.route.tier || '—') + ' · ' + (Q.route.provider_id || '—')) + ((Q.route.fallback || []).length ? (' · 回退 ' + esc(Q.route.fallback.join(' → '))) : '') + '</span>';
    } else {
      h += '<span data-ai61-route=""><b>网关路由：</b>' + esc(Q.routeErr ? ('不可用（' + Q.routeErr + '）') : '未读取（/api/ai/route）') + '</span>';
    }
    return h + '</div>';
  }
  function htmlBar(plan, pv){
    var arr = tiersOf(plan), mx = maxReach(plan), cur = curIdxOf(plan);
    pv = parseInt(pv, 10); if (!isFinite(pv)) pv = cur; pv = Math.max(0, Math.min(3, pv));
    var mt = mx >= 0 ? (tierAt(plan, mx) || {}) : null;
    var h = '<div class="bm61-barwrap" data-ai61-barwrap="1">';
    h += '<div class="bm61-bhd"><b>档位条</b><span>拖动 / 点击 / ←→ 选档；最多拉到本机硬件上限（最高可达：' + esc(mt ? ((mt.tier || '') + ' ' + (mt.name || '')) : '无（4 档均不可达）') + '）</span></div>';
    h += '<div class="bm61-bar" data-ai61-bar="1" role="slider" tabindex="0" aria-label="AI 档位条（4 档：t0 极低配 / t1 标准 / t2 高配 / t3 网关档）" aria-valuemin="0" aria-valuemax="' + esc(mx) + '" aria-valuenow="' + esc(pv) + '">';
    h += '<div class="bm61-line"><div class="bm61-fill" data-ai61-fill="1" style="width:' + (pv / 3 * 100).toFixed(2) + '%"></div>'
      + (mx >= 0 && mx < 3 ? ('<div class="bm61-capmark" title="本机硬件上限：' + esc(mt.tier || '') + '" style="left:' + (mx / 3 * 100).toFixed(2) + '%"></div>') : '') + '</div>';
    h += '<div class="bm61-stops">';
    arr.forEach(function(t){
      var no = parseInt(t.no, 10), m = t.model || {}, b = t.budget || {};
      var cls = 'bm61-stop' + (t.locked ? ' locked' : ' ok') + (t.current ? ' cur' : '') + (t.recommended ? ' rec' : '') + (no === pv ? ' pv' : '');
      var tip = t.locked ? ('🔒 ' + t.tier + ' ' + (t.name || '') + '：' + (bnLabel(t.bottleneck) || '不可达') + ' — ' + (t.lock_reason || ''))
                         : (t.tier + ' ' + (t.name || '') + '：' + (t.state_label || '') + '（点选切换）');
      var md = (m.name || '') + (num(m.size_gb) > 0 ? (' · ' + fmtG(m.size_gb) + ' GB') : '');
      var bd = t.tier === 't3' ? '网关托管 · 不占本机' : ('内存 ' + fmtG(b.min_ram_gb) + ' · 显存 ' + fmtG(b.min_vram_gb) + ' · 盘 ' + fmtG(b.disk_gb) + 'G');
      var stTxt = t.locked ? ('🔒 ' + (bnLabel(t.bottleneck) || '不可达')) : (stateIc(t.state) + ' ' + (t.state_label || ''));
      h += '<button type="button" class="' + cls + '" data-ai61-stop="' + esc(no) + '" data-ai61-tier="' + esc(t.tier) + '" aria-label="' + esc(t.tier + ' ' + (t.name || '')) + '" title="' + esc(tip) + '">'
        + '<span class="bm61-dot">' + (t.locked ? '🔒' : (no === cur ? '●' : '')) + '</span>'
        + '<span class="bm61-stop-no">' + esc(t.tier) + (t.recommended ? ' · 推荐' : '') + '</span>'
        + '<span class="bm61-stop-nm">' + esc(t.short || t.name || '') + '</span>'
        + '<span class="bm61-stop-md">' + esc(md) + '</span>'
        + '<span class="bm61-stop-bd">' + esc(bd) + '</span>'
        + '<span class="bm61-stop-st">' + esc(stTxt) + '</span>'
        + '</button>';
    });
    h += '</div></div>';
    return h + '</div>';
  }
  function htmlModel(t){
    var m = t.model || {}, parts = [];
    parts.push('<b>' + esc(m.name || t.model_id || '') + '</b>');
    if (m.params) parts.push(esc(m.params));
    if (m.quant) parts.push(esc(m.quant));
    if (num(m.size_gb) > 0) parts.push(esc(fmtMB(m.size_gb)));
    parts.push(esc(m.source_label || (m.source === 'external_gateway' ? '外部网关' : '本地 llama-server')));
    if (m.port) parts.push('端口 :' + esc(m.port));
    if (m.license) parts.push('许可证 ' + esc(m.license));
    return '<div class="bm61-model" data-ai61-model="1">' + parts.join(' · ') + '</div>';
  }
  function cell(k, v, s){ return '<div class="bm61-b"><span>' + esc(k) + '</span><b>' + esc(v) + '</b>' + (s ? ('<i>' + esc(s) + '</i>') : '') + '</div>'; }
  function htmlBudget(t){
    var b = t.budget || {}, m = t.model || {}, h = '<div class="bm61-bud" data-ai61-bud="1">';
    if (t.tier === 't3'){
      h += cell('内存', '本机 0 GB', '网关 / 高配门槛 ≥ ' + fmtG(num(b.min_ram_gb) || num(b.min_total_ram_gb)) + ' GB');
      h += cell('显存', '本机 0 GB', '高配门槛 ≥ ' + fmtG(b.min_vram_gb) + ' GB');
      h += cell('磁盘', '本机 0 GB', '网关机权重 ≈' + fmtG(Math.max(num(b.disk_gb), 20)) + ' GB');
    } else {
      h += cell('内存', '需可用 ' + fmtG(b.min_ram_gb) + ' GB', '总 ≥' + fmtG(b.min_total_ram_gb) + ' · 推荐 ' + fmtG(b.rec_ram_gb) + ' GB');
      h += cell('显存', '≥ ' + fmtG(b.min_vram_gb) + ' GB', (t.via === 'gpu' ? '当前走 GPU 路径' : (t.via === 'cpu' ? '当前走 CPU 路径' : '未达门槛')));
      h += cell('磁盘', fmtG(b.disk_gb) + ' GB', (num(m.size_gb) > 0 ? ('权重 ' + fmtMB(m.size_gb)) : ''));
    }
    if (b.context || m.context) h += cell('上下文', String(b.context || m.context) + ' tokens', '后端 ' + ((b.backend || m.backend || []).join(' / ') || '—'));
    if (b.speed || m.speed) h += cell('速度', clip(b.speed || m.speed, 26), '');
    return h + '</div>';
  }
  function htmlLock(t){
    var hw = (Q.plan && Q.plan.hardware) || {}, n = t.need || {}, b = t.budget || {};
    var h = '<div class="bm61-lock" data-ai61-lock="1">🔒 <b>不可达 · 瓶颈：' + esc(bnLabel(t.bottleneck) || '硬件不足') + '</b>：' + esc(t.lock_reason || '');
    h += '<br>需要：可用内存 ≥' + esc(fmtG(n.ram_gb || t.need_ram_gb || 0)) + ' GB · 显存 ≥' + esc(fmtG(n.vram_gb || t.need_vram_gb || 0)) + ' GB · 磁盘 ' + esc(fmtG(n.disk_gb || t.need_disk_gb || b.disk_gb || 0)) + ' GB';
    h += '<br>当前：可用内存 ' + esc(fmtG(hw.ram_avail_gb)) + ' GB（总 ' + esc(fmtG(hw.ram_total_gb)) + ' GB）· '
      + (hw.has_gpu ? ('显存 ' + esc(fmtG(hw.vram_total_gb)) + ' GB（空闲 ' + esc(fmtG(hw.vram_free_gb)) + ' GB）') : '无独显')
      + ' · 模型盘可用 ' + (num(hw.disk_free_gb, -1) >= 0 ? (esc(fmtG(hw.disk_free_gb)) + ' GB') : '未知');
    if (t.upgrade_tip) h += '<br>升级：' + esc(t.upgrade_tip);
    if (t.online_alt) h += '<br>在线替代：' + esc(t.online_alt);
    return h + '</div>';
  }
  function htmlPre(t){
    var hw = (Q.plan && Q.plan.hardware) || {}, dl = t.download || {}, m = t.model || {};
    if (t.tier === 't3'){
      return '<div class="bm61-pre" data-ai61-pre="1"><div><b>部署前检查</b>：网关托管 · 本机不下载 / 不占本地磁盘 / 不启停该进程 · 由 8091 网关（<code>' + esc(gatewayCmd()) + '</code>）管理 · 许可证：' + esc(m.license || '见网关模型卡') + '</div></div>';
    }
    var freeGb = num(hw.disk_free_gb, -1);
    var needGb = num(dl.bytes) > 0 ? (num(dl.bytes) / 1073741824) : num(m.size_gb);
    var diskOk = freeGb < 0 || freeGb >= needGb + 0.5;
    var sha = String(dl.sha256 || '');
    var h = '<div class="bm61-pre" data-ai61-pre="1">';
    h += '<div><b>白名单</b>：' + (dl.whitelisted ? ('<span class="ok">✓ ' + esc(dl.host || '已登记源') + '</span>' + (dl.repo ? (' · ' + esc(dl.repo)) : '')) : '<span class="warn">✗ 未登记已验证下载源 → 需手动放置权重</span>')
      + ' · <b>哈希</b>：' + (sha ? ('sha256 ' + esc(sha.slice(0, 16)) + '…') : '未登记') + ' · <b>许可证</b>：' + esc(m.license || dl.license || '—') + '</div>';
    h += '<div><b>磁盘检查</b>：需 ' + esc(fmtG(needGb + 0.5)) + ' GB（权重 ' + esc(fmtG(needGb)) + ' GB + 余量 0.5 GB）/ 模型盘可用 '
      + (freeGb >= 0 ? (esc(fmtG(freeGb)) + ' GB ' + (diskOk ? '<span class="ok">✓ 足够</span>' : '<span class="bad">✗ 不足</span>')) : '未知')
      + ' · <b>失败回滚</b>：sha256 / 字节校验失败 → 丢弃 .part 临时文件，不改动已有权重与偏好</div>';
    return h + '</div>';
  }
  function htmlActs(t){
    var pid = t.model_id || '', h = '', act = Q.act || {};
    if (t.locked){
      return '<button type="button" class="bm61-btn" disabled>🔒 当前硬件不可达（不可选）</button>';
    }
    if (t.state === 'running'){
      h += '<button type="button" class="bm61-btn" disabled>✓ 运行中</button>';
    } else if (t.state === 'downloaded'){
      h += '<button type="button" class="bm61-btn pri" data-ai61-act="deploy" data-ai61-pid="' + esc(pid) + '"' + (act[pid] ? ' disabled' : '') + '>' + (act[pid] === 'deploy' ? '正在启动…' : '一键启动') + '</button>';
    } else if (t.state === 'not_downloaded'){
      h += '<button type="button" class="bm61-btn pri" data-ai61-act="ensure" data-ai61-pid="' + esc(pid) + '"' + (act[pid] ? ' disabled' : '') + '>' + (act[pid] === 'ensure' ? '正在提交…' : ('一键部署（' + fmtMB(num(t.model && t.model.size_gb)) + '）')) + '</button>';
      if (t.download && t.download.hint) h += '<button type="button" class="bm61-btn" data-ai61-act="copydl" data-ai61-tier="' + esc(t.tier) + '">复制下载命令</button>';
    } else if (t.state === 'missing'){
      h += '<button type="button" class="bm61-btn" disabled>需手动放置权重</button>';
      if (t.download && t.download.hint) h += '<button type="button" class="bm61-btn" data-ai61-act="copydl" data-ai61-tier="' + esc(t.tier) + '">复制下载命令</button>';
    } else if (t.state === 'need_gateway'){
      h += '<button type="button" class="bm61-btn pri" data-ai61-act="copygw">复制 8091 网关启动命令</button>';
    }
    if (pid && t.tier !== 't3' && t.state !== 'not_downloaded' && t.state !== 'missing'){
      h += '<button type="button" class="bm61-btn" data-ai61-act="test" data-ai61-pid="' + esc(pid) + '"' + (act[pid] ? ' disabled' : '') + '>' + (act[pid] === 'test' ? '测试中…' : '测试连接') + '</button>';
    }
    if (!(t.current && Q.plan && Q.plan.selected === t.tier)){
      h += '<button type="button" class="bm61-btn' + (t.current ? '' : ' pri') + '" data-ai61-act="use" data-ai61-tier="' + esc(t.tier) + '"' + (Q.busy ? ' disabled' : '') + '>' + (t.current ? '固定用此档' : ('使用 ' + esc(t.tier))) + '</button>';
    }
    return h;
  }
  function htmlDetail(t, ui){
    ui = ui || {};
    if (!t) return '<div class="bm61-detail"><div class="bm61-msg mut">暂无档位数据</div></div>';
    var m = t.model || {}, c = capsOf(t), role = t.role || m.role || '';
    var pv = parseInt(ui.preview, 10);
    var h = '<div class="bm61-detail' + (t.locked ? ' locked' : '') + '" data-ai61-detail="' + esc(t.tier) + '" data-ai61-locked="' + (t.locked ? '1' : '0') + '">';
    h += '<div class="bm61-d-hd"><span class="bm61-tag">' + esc(t.tier) + '</span><b class="bm61-d-name">' + esc(t.title || t.name || '') + '</b>'
      + '<span class="bm61-pill ' + stateCls(t.state) + '" data-ai61-state="' + esc(t.state || '') + '">' + esc(t.state_label || t.state || '') + '</span>'
      + (t.recommended ? '<span class="bm61-pill ok">自动推荐</span>' : '')
      + (t.current ? '<span class="bm61-pill info">当前实际档</span>' : '')
      + (t.selected ? '<span class="bm61-pill ok">已固定</span>' : '')
      + (t.locked ? '<span class="bm61-pill mute">🔒 锁定（' + esc(bnLabel(t.bottleneck)) + '）</span>' : '')
      + (ui.previewLocked ? '<span class="bm61-pill warn">仅预览锁定原因（未保存）</span>'
          : ((isFinite(pv) && pv !== curIdxOf(Q.plan)) ? '<span class="bm61-pill warn">预览中（未保存）</span>' : ''))
      + '</div>';
    h += htmlModel(t);
    if (role) h += '<div class="bm61-role">' + esc(role) + '</div>';
    h += htmlCaps(t);
    if (c.workflow) h += '<div class="bm61-work" title="' + esc(c.workflow) + '"><b>字幕 / 歌词工作流：</b>' + esc(clip(c.workflow, 118)) + '</div>';
    h += htmlBudget(t);
    h += t.locked ? htmlLock(t) : htmlPre(t);
    h += '<div class="bm61-acts">' + htmlActs(t) + '</div>';
    h += '<div class="bm61-msg' + (ui.msgCls ? (' ' + esc(ui.msgCls)) : '') + '" data-ai61-msg="1">' + esc(ui.msg || '') + '</div>';
    return h + '</div>';
  }
  function htmlTierCard(t){
    var m = t.model || {}, c = capsOf(t), role = t.role || m.role || '';
    var h = '<div class="bm61-tcard' + (t.current ? ' cur' : '') + (t.locked ? ' locked' : '') + '" data-ai61-card="' + esc(t.tier) + '" data-ai61-locked="' + (t.locked ? '1' : '0') + '">';
    h += '<div class="bm61-d-hd"><span class="bm61-tag">' + esc(t.tier) + '</span><b class="bm61-d-name">' + esc(t.title || t.name || '') + '</b>'
      + '<span class="bm61-pill ' + stateCls(t.state) + '">' + esc(t.state_label || t.state || '') + '</span>'
      + (t.recommended ? '<span class="bm61-pill ok">自动推荐</span>' : '')
      + (t.current ? '<span class="bm61-pill info">当前实际档</span>' : '')
      + (t.selected ? '<span class="bm61-pill ok">已固定</span>' : '')
      + (t.locked ? '<span class="bm61-pill mute">🔒 锁定（' + esc(bnLabel(t.bottleneck)) + '）</span>' : '')
      + '</div>';
    h += htmlModel(t);
    if (role) h += '<div class="bm61-role">' + esc(role) + '</div>';
    h += htmlCaps(t);
    if (c.workflow) h += '<div class="bm61-work"><b>字幕 / 歌词工作流：</b>' + esc(c.workflow) + '</div>';
    if (c.console) h += '<div class="bm61-work"><b>对话 / 控制台：</b>' + esc(c.console) + '</div>';
    h += htmlBudget(t);
    h += t.locked ? htmlLock(t) : htmlPre(t);
    h += '<div class="bm61-acts">' + htmlActs(t) + '</div>';
    return h + '</div>';
  }
  function htmlAllTiers(plan){
    var arr = tiersOf(plan), h = '<div class="bm61-sec" data-ai61-alltiers="1"><div class="bm61-sech"><span>全部档位（4 档完整信息）</span><span class="n">高级模式</span></div>';
    arr.forEach(function(t){ h += htmlTierCard(t); });
    return h + '</div>';
  }
  function htmlPlugins(plan){
    var list = plan.plugins || [];
    var h = '<div class="bm61-sec" data-ai61-plugsec="1"><div class="bm61-sech"><span>插件（实验 / 可选 · 不进默认路由）</span><span class="n">' + list.length + ' 个</span></div>';
    list.forEach(function(p){
      h += '<div class="bm61-plug' + (p.enabled ? ' on' : '') + '" data-ai61-plug="' + esc(p.id) + '">';
      h += '<div class="bm61-plug-h"><b>' + esc(p.label || p.name || '') + '</b><span class="bm61-plug-id">' + esc(p.id) + '</span>'
        + '<span class="bm61-pill warn">' + esc(p.tag || '实验 / 可选') + '</span>'
        + '<span class="bm61-pill ' + stateCls(p.state) + '">' + esc(p.state_label || p.state || '') + '</span>'
        + (p.enabled ? '<span class="bm61-pill ok">已启用（仅记偏好）</span>' : '')
        + '<span class="bm61-grow"></span>'
        + '<button type="button" class="bm61-btn sm' + (p.enabled ? '' : ' pri') + '" data-ai61-act="plug" data-ai61-plug="' + esc(p.id) + '"' + (Q.busy ? ' disabled' : '') + '>' + (p.enabled ? '停用' : '启用（实验）') + '</button></div>';
      h += '<div class="bm61-plug-m">' + esc((p.role || '') + ' · ' + (p.params || '') + ' · ' + (p.quant || '') + ' · ' + fmtMB2(p.size_gb) + ' · 许可证 ' + (p.license || '—') + ' · 端口 :' + (p.port || '—')) + '</div>';
      if (p.note) h += '<div class="bm61-plug-n">' + esc(p.note) + '</div>';
      h += '</div>';
    });
    return h + '</div>';
  }
  function htmlInfo(plan){
    var mon = plan.monitor || {}, cur = tierOf(plan, plan.current) || {};
    var h = '<div class="bm61-sec" data-ai61-info="1"><div class="bm61-sech"><span>路由 / 降级 / 监控（真实接口）</span></div><div class="bm61-kv">';
    h += '<div><b>当前档监控：</b>' + esc((mon.label || '—') + ' · ' + (mon.state_label || '—') + ' · 端口 :' + (mon.port || '—') + ' ' + (mon.port_up ? '在监听' : '未监听') + ' · 预计速度 ' + (mon.est_latency || '—')) + '</div>';
    if (Q.route){
      h += '<div><b>POST /api/ai/route：</b>provider_id=' + esc(Q.route.provider_id || '—') + ' · tier=' + esc(Q.route.tier || '—') + ' · 回退：' + esc((Q.route.fallback || []).join(' → ') || '无') + ' · 原因：' + esc(Q.route.reason || '') + '</div>';
    } else {
      h += '<div><b>POST /api/ai/route：</b>' + esc(Q.routeErr ? ('不可用（' + Q.routeErr + '）') : '未读取') + '</div>';
    }
    if (Q.deg){
      h += '<div><b>GET /api/degrade/policy：</b>level=' + esc(Q.deg.level || '—') + ' · allow_ai=' + esc(Q.deg.allow_ai ? 'true' : 'false') + ' · task=' + esc(Q.deg.task || '—') + (Q.deg.level_label ? (' · ' + esc(Q.deg.level_label)) : '') + ((Q.deg.reasons || []).length ? (' · 原因：' + esc(Q.deg.reasons.slice(0, 2).join('；'))) : '') + '</div>';
    } else {
      h += '<div><b>GET /api/degrade/policy：</b>' + esc(Q.degErr || '不可用') + '</div>';
    }
    h += '<div><b>真实运行预算公式：</b>当前档 ' + esc(((cur.budget || {}).formula) || '—') + '</div>';
    return h + '</div></div>';
  }
  function htmlFoot(plan){
    var h = '<div class="bm61-foot" data-ai61-foot="1"><div class="bm61-foot-acts">';
    h += '<button type="button" class="bm61-btn" data-ai61-act="auto"' + (Q.busy ? ' disabled' : '') + '>恢复自动推荐（' + esc(plan.recommended || '') + '）</button>';
    h += '<button type="button" class="bm61-btn pri" data-ai61-act="quickdeploy"' + (Q.busy ? ' disabled' : '') + '>一键部署当前档</button>';
    h += '<button type="button" class="bm61-btn" data-ai61-act="refresh">重新读取状态</button>';
    h += '<button type="button" class="bm61-btn' + (Q.adv ? ' on' : '') + '" data-ai61-act="adv" aria-expanded="' + (Q.adv ? 'true' : 'false') + '">' + (Q.adv ? '收起高级模式 ▴' : '高级模式 ▾') + '</button>';
    h += '<button type="button" class="bm61-btn' + (Q.legacy ? ' on' : '') + '" data-ai61-act="legacy" aria-expanded="' + (Q.legacy ? 'true' : 'false') + '">' + (Q.legacy ? '收起旧版详细设置 ▴' : '旧版详细设置 ▾') + '</button>';
    h += '</div>';
    var srcTxt = Q.src === 'contract' ? '契约 API（GET /api/hardware · /api/models/catalog · /api/models/status · /api/ai_ability/status）'
      : (Q.src === 'fallback' ? '降级：GET /api/ai_ability/status.ai_tier（契约接口未就绪）' : '不可用');
    h += '<div class="bm61-src-line" data-ai61-src="' + esc(Q.src || '') + '">数据源：' + esc(srcTxt) + ' · 降级策略：GET /api/degrade/policy · 路由：POST /api/ai/route · 保存：POST /api/ai_ability/prefs（ai_tier / ai_plugins）· 上次本机保存：' + esc(Q.lastLs || '—') + '</div>';
    return h + '</div>';
  }
  function htmlHead(){
    var h = '<div class="bm61-head"><b class="bm61-title">AI 能力 · 档位与模型</b><span class="bm61-sub">按本机硬件自动推荐 · 拖动档位条选档（最多拉到硬件上限）</span><span class="bm61-grow"></span>';
    h += '<span class="bm61-src ' + (Q.src === 'contract' ? 'ok' : (Q.src === 'fallback' ? 'warn' : '')) + '" data-ai61-srctag="1">' + esc(Q.src === 'contract' ? '契约接口' : (Q.src === 'fallback' ? '降级数据' : (Q.err ? '不可用' : '读取中'))) + '</span>';
    h += '<button type="button" class="bm61-btn sm" data-ai61-act="refresh">刷新</button></div>';
    return h;
  }
  function html(plan, ui){
    ui = ui || {};
    if (!plan || plan.ok === false){
      return htmlHead()
        + '<div class="bm61-err" data-ai61-err="1">档位数据不可用：' + esc((plan && plan.error) || Q.err || '后端未返回档位数据（/api/hardware、/api/models/catalog、/api/models/status、/api/ai_ability/status 均失败）') + '</div>'
        + '<div class="bm61-src-line">不显示编造数字：请确认后端已启动且 W56 契约接口可用，然后点「刷新 / 重试」。</div>';
    }
    var pv = parseInt(ui.preview, 10); if (!isFinite(pv)) pv = curIdxOf(plan);
    pv = Math.max(0, Math.min(3, pv));
    var t = tierAt(plan, pv) || tierAt(plan, curIdxOf(plan));
    var h = htmlHead() + htmlSummary(plan) + htmlNote(plan) + htmlBar(plan, pv) + htmlDetail(t, ui);
    if (Q.adv || ui.adv === true) h += '<div class="bm61-adv" data-ai61-adv="1">' + htmlAllTiers(plan) + htmlPlugins(plan) + htmlInfo(plan) + '</div>';
    h += htmlFoot(plan);
    return h;
  }
  function htmlLoading(){
    return htmlHead() + '<div class="bm61-err">正在读取 /api/hardware · /api/models/catalog · /api/models/status · /api/degrade/policy …</div>';
  }

  /* ---------------- 挂载 ---------------- */
  function ensureRoot(){
    var root = byId('bmS2Root'); if (!root) return null;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane) return null;
    var el = pane.querySelector('#' + ROOT_ID);
    if (!el){
      el = document.createElement('div');
      el.id = ROOT_ID; el.className = 'bm61-root'; el.setAttribute('data-ai61-root', '1');
      pane.insertBefore(el, pane.firstChild);
    }
    if (!pane.classList.contains('bm61-on')) pane.classList.add('bm61-on');
    if (Q.legacy){ if (!pane.classList.contains('bm61-legacy-open')) pane.classList.add('bm61-legacy-open'); }
    else if (pane.classList.contains('bm61-legacy-open')) pane.classList.remove('bm61-legacy-open');
    return el;
  }
  function uiState(){ return { preview: Q.preview, previewLocked: Q.previewLocked, msg: Q.msg, msgCls: Q.msgCls }; }
  function renderDom(force){
    var el = ensureRoot(); if (!el) return;
    try{ if (!Q.lastLs){ var raw = localStorage.getItem(LS_KEY); if (raw){ var d = JSON.parse(raw); if (d && d.ai_tier) Q.lastLs = String(d.ai_tier) + (d.at ? (' @ ' + fmtTime(d.at / 1000)) : ''); } } }catch(e){}
    var h;
    if (!Q.plan) h = Q.err ? html(null, {}) : htmlLoading();
    else h = html(Q.plan, uiState());
    if (!force && el.__sig === h) return;
    el.__sig = h;
    el.innerHTML = h;
    try{ var bar = el.querySelector('[data-ai61-bar]'); if (bar && Q.dragging) bar.classList.add('drag'); }catch(e2){}
  }

  /* ---------------- 网络 ---------------- */
  function getJson(url){
    try{
      return fetch(url, { cache: 'no-store', credentials: 'same-origin' }).then(function(r){
        if (!r || !r.ok) return null;
        return r.json().then(function(j){ return j; }, function(){ return null; });
      }).catch(function(){ return null; });
    }catch(e){ return Promise.resolve(null); }
  }
  function postJson(url, body){
    try{
      return fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }).then(function(r){
        if (!r || !r.ok) return { ok: false, error: 'HTTP ' + (r ? r.status : '?') };
        return r.json().catch(function(){ return { ok: false, error: 'bad_json' }; });
      }).catch(function(e){ return { ok: false, error: '请求失败：' + (e && e.message || e) }; });
    }catch(e){ return Promise.resolve({ ok: false, error: '请求失败：' + (e && e.message || e) }); }
  }
  function routePreview(){
    if (!Q.plan) return Promise.resolve(null);
    var gw = !!(Q.plan.hardware && Q.plan.hardware.gateway_up);
    var body = { task: 'console_route', need_json: true, need_vision: false, lang: 'auto', context_tokens: 4096, speed_pref: 'balanced', budget: 'auto', allow_gateway: gw };
    Q.routeAt = Date.now();
    return postJson('/api/ai/route', body).then(function(r){
      if (r && r.ok){
        Q.route = { provider_id: r.provider_id || '', tier: r.tier || '', tier_label: r.tier_label || '',
                    fallback: (r.fallback || []).map(function(x){ return (x && x.tier) || x; }), reason: r.reason || '' };
        Q.routeErr = '';
      } else {
        Q.route = null; Q.routeErr = (r && (r.error || r.note)) || '无响应';
      }
      renderDom(true);
      return Q.route;
    });
  }
  function dlOf(status, pid){
    var tasks = ((status && status.downloads && status.downloads.tasks) || []);
    for (var i = 0; i < tasks.length; i++){ var t = tasks[i] || {}; if (t.pid_id === pid && t.status !== 'done') return t; }
    return null;
  }
  function autoEnsureAfterDownload(st){
    if (window.__bmAiTierW56 && window.__bmAiTierW56.ver) return; // W56 块已负责下载完成后自动启动，避免重复 POST
    if (!Q.plan) return;
    var tasks = ((st && st.downloads && st.downloads.tasks) || []);
    tasks.forEach(function(t){
      if (!t || t.status !== 'done' || !t.pid_id) return;
      var arr = tiersOf(Q.plan), hit = null;
      for (var i = 0; i < arr.length; i++){ if (arr[i].model_id === t.pid_id || arr[i].pid === t.pid_id) hit = arr[i]; }
      if (!hit || Q.ensured[hit.model_id]) return;
      Q.ensured[hit.model_id] = 1;
      Q.msg = '⬇ ' + (t.file || hit.model_id) + ' 下载并校验完成 → 正在自动启动…'; Q.msgCls = 'ok'; renderDom(true);
      postJson('/api/ai_ability/model_action', { id: hit.model_id, action: 'ensure' }).then(function(j){
        Q.msg = (j && j.ok ? '✓ ' : '✗ ') + '下载完成，启动结果：' + ((j && (j.note || j.error)) || '无响应'); Q.msgCls = (j && j.ok ? 'ok' : 'bad');
        Q.at = 0; fetchAll(true);
      });
    });
  }
  function applyRes(res){
    res = res || [];
    var hw = res[0], cat = res[1], st = res[2], ab = res[3], deg = res[4];
    Q.at = Date.now();
    Q.raw = { hw: hw, cat: cat, st: st, ab: ab, deg: deg };
    var r = buildPlan(hw, cat, st, ab, deg);
    Q.plan = r.plan; Q.src = r.src;
    if (deg && deg.ok !== false){ Q.deg = deg; Q.degErr = ''; }
    else { Q.deg = null; Q.degErr = '不可用（' + ((deg && (deg.error || deg.note)) || '无响应') + '）'; }
    if (Q.plan){
      Q.err = '';
      if (!Q.dragging && !Q.previewLocked) Q.preview = curIdxOf(Q.plan);
      if (Q.previewLocked){
        var pt = tierAt(Q.plan, Q.preview);
        if (!pt || !pt.locked) Q.previewLocked = 0; // 硬件变化后该档已可达 → 退出「仅预览锁定」态
      }
      var cap = Math.max(maxReach(Q.plan), 0);
      if (!Q.previewLocked && Q.preview > cap) Q.preview = cap;
      autoEnsureAfterDownload(ab);
      if (!Q.route || (Date.now() - Q.routeAt) > ROUTE_TTL) routePreview();
    } else if (!Q.err){
      Q.err = '档位数据不可用：契约 API（/api/hardware、/api/models/catalog、/api/models/status）与 /api/ai_ability/status.ai_tier 均未返回';
    }
    renderDom(true);
  }
  function fetchAll(force){
    if (Q.fetching) return;
    if (!force && Q.plan && (Date.now() - Q.at) < TTL){ renderDom(); return; }
    Q.fetching = true;
    Promise.all([
      getJson('/api/hardware'),
      getJson('/api/models/catalog'),
      getJson('/api/models/status'),
      getJson('/api/ai_ability/status'),
      getJson('/api/degrade/policy')
    ]).then(function(res){
      Q.fetching = false;
      applyRes(res);
    }, function(e){
      Q.fetching = false;
      Q.err = 'AI 档位数据读取失败：' + (e && e.message || e);
      Q.at = Date.now();
      renderDom(true);
    });
  }

  /* ---------------- 动作 ---------------- */
  function syncOld(){
    try{ if (window.__bmAiAbility && window.__bmAiAbility.refresh) window.__bmAiAbility.refresh(true, false); }catch(e){}
    try{ if (window.__bmAiPanelV2 && window.__bmAiPanelV2.refresh) window.__bmAiPanelV2.refresh(true); }catch(e2){}
  }
  function lsSave(tierId){
    try{ localStorage.setItem(LS_KEY, JSON.stringify({ ai_tier: tierId, at: Date.now() })); Q.lastLs = tierId + ' @ ' + fmtTime(Date.now() / 1000); }catch(e){}
  }
  function commitTier(tierId){
    if (Q.busy || !Q.plan) return;
    Q.busy = true; Q.msg = '正在保存 ' + tierId + '…'; Q.msgCls = 'mut'; renderDom(true);
    postJson('/api/ai_ability/prefs', { ai_tier: tierId }).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        lsSave(tierId);
        var t = tierId === 'auto' ? (tierOf(Q.plan, Q.plan.recommended) || {}) : (tierOf(Q.plan, tierId) || {});
        var extra = '';
        if (t.state === 'not_downloaded') extra = ' · 模型未部署：可点「一键部署」';
        else if (t.state === 'downloaded') extra = ' · 模型已下载未启动：可点「一键启动」';
        else if (t.state === 'need_gateway') extra = ' · 需 8091 网关在线（或用在线替代）';
        Q.msg = tierId === 'auto' ? '✓ 已恢复自动推荐（按当前硬件自动选档）'
          : ('✓ 已保存档位 ' + tierId + '（' + (t.name || tierId) + ' · ' + (((t.model || {}).name) || '') + '）' + extra);
        Q.msgCls = 'ok';
        toast(tierId === 'auto' ? 'AI 档位：已恢复自动推荐' : ('AI 档位已切换：' + tierId));
        Q.previewLocked = 0; Q.preview = t.no != null ? parseInt(t.no, 10) : curIdxOf(Q.plan);
        Q.at = 0; Q.route = null; Q.routeAt = 0;
        fetchAll(true);
        syncOld();
      } else {
        Q.msg = '✗ 保存失败：' + ((j && (j.error || j.note)) || '未知错误') + (j && j.max_label ? ('（最高可达 ' + j.max_label + '）') : '');
        Q.msgCls = 'bad'; toast('保存档位失败'); Q.previewLocked = 0; Q.at = 0;
        fetchAll(true);
      }
    });
  }
  function commitPlugins(list){
    if (Q.busy || !Q.plan) return;
    Q.busy = true; Q.msg = '正在保存插件偏好…'; Q.msgCls = 'mut'; renderDom(true);
    postJson('/api/ai_ability/prefs', { ai_plugins: list }).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        Q.msg = '✓ 已保存插件偏好（ai_plugins=' + (list.length ? list.join(', ') : '无') + '）· 插件不进默认路由，仅记偏好由能力路由按任务显式启用';
        Q.msgCls = 'ok'; Q.at = 0; fetchAll(true);
      } else {
        Q.msg = '✗ 插件偏好保存失败：' + ((j && (j.error || j.note)) || '未知错误'); Q.msgCls = 'bad'; renderDom(true);
      }
    });
  }
  function fmtAct(j, act){
    if (!j) return { msg: '✗ 无响应', cls: 'bad' };
    if (j.ok){
      if (j.downloading) return { msg: '⬇ 已启动后台下载：' + (j.note || '（白名单校验源，不阻塞 UI；进度自动刷新）'), cls: 'ok' };
      return { msg: '✓ ' + (j.note || (act === 'test' ? '连接正常' : (act === 'deploy' ? '已启动' : (act === 'ensure' ? '已就绪' : '完成')))), cls: 'ok' };
    }
    var parts = ['✗ ' + (j.note || j.error || '操作未完成')];
    if (j.reason && j.reason !== 'bad_action') parts.push('原因码：' + j.reason);
    if (j.hint && j.manual_required) parts.push('已给出引导命令（可用「复制下载命令」在桌面执行）');
    return { msg: parts.join(' · '), cls: 'warn' };
  }
  function startDLPoll(){
    if (Q.dlTimer) return;
    var t0 = Date.now();
    Q.dlTimer = setInterval(function(){
      if (Date.now() - t0 > 180000 || !Q.plan){ try{ clearInterval(Q.dlTimer); }catch(e){} Q.dlTimer = null; return; }
      Q.at = 0; fetchAll(true);
      var arr = tiersOf(Q.plan), anyDl = false;
      var stt = (Q.raw && Q.raw.ab) || null;
      for (var i = 0; i < arr.length; i++){ if (dlOf(stt, arr[i].model_id)) anyDl = true; }
      if (!anyDl && Date.now() - t0 > 2500){ try{ clearInterval(Q.dlTimer); }catch(e2){} Q.dlTimer = null; }
    }, 1300);
  }
  function startModel(pid, action){
    if (!pid || Q.act[pid]) return;
    Q.act[pid] = action;
    Q.msg = (action === 'test' ? '正在测试连接…' : (action === 'deploy' ? '正在启动模型…' : '正在确保模型可用（磁盘检查 → 缺文件后台下载；已下载 → 启动）…'));
    Q.msgCls = 'mut'; renderDom(true);
    postJson('/api/ai_ability/model_action', { id: pid, action: action }).then(function(j){
      Q.act[pid] = '';
      if (j && j.reason === 'bad_action'){
        postJson('/api/assistant/ensure_provider', { provider: pid }).then(function(j2){
          var r = (j2 && j2.ok) ? { msg: '✓ 已请求启动（旧后端无 ensure，已回退 /api/assistant/ensure_provider）：' + (j2.note || j2.state || 'starting'), cls: 'ok' }
            : { msg: '✗ 该模型未部署且当前后端无 ensure：请复制下载命令放置权重后再启动 · ' + ((j2 && (j2.error || j2.note)) || ''), cls: 'warn' };
          Q.msg = r.msg; Q.msgCls = r.cls;
          if (j2 && j2.ok){ Q.at = 0; fetchAll(true); } else renderDom(true);
        });
        return;
      }
      var r = fmtAct(j, action);
      Q.msg = r.msg; Q.msgCls = r.cls;
      if (j && j.ok && action === 'ensure' && j.downloading) startDLPoll();
      if (j && j.ok && (action === 'deploy' || action === 'ensure')){ Q.at = 0; fetchAll(true); } else renderDom(true);
    });
  }
  function doQuickDeploy(){
    if (Q.busy || !Q.plan) return;
    Q.busy = true; Q.msg = '正在提交「一键部署当前档」（deploy_recommended：白名单后台下载 / 启动，不阻塞）…'; Q.msgCls = 'mut'; renderDom(true);
    postJson('/api/ai_ability/deploy_recommended', { start: 'primary', allow_download: true }).then(function(j){
      Q.busy = false;
      if (j && j.ok){
        var dls = j.downloads || [];
        Q.msg = '✓ ' + (j.note || '已提交部署') + (dls.length ? (' · 后台下载 ' + dls.length + ' 项（进度自动刷新）') : '');
        Q.msgCls = 'ok';
        if (dls.length) startDLPoll();
        Q.at = 0; fetchAll(true);
      } else {
        Q.msg = '✗ 一键部署失败：' + ((j && (j.error || j.note)) || '未知错误'); Q.msgCls = 'bad'; renderDom(true);
      }
    });
  }
  function copyText(txt){
    try{ if (navigator.clipboard && navigator.clipboard.writeText){ return navigator.clipboard.writeText(txt); } }catch(e){}
    try{
      var ta = document.createElement('textarea'); ta.value = txt; ta.style.position = 'fixed'; ta.style.left = '-9999px';
      document.body.appendChild(ta); ta.select(); try{ document.execCommand('copy'); }catch(e2){}
      document.body.removeChild(ta);
    }catch(e3){}
    return null;
  }
  function doAct(act, el){
    var tid = el ? (el.getAttribute('data-ai61-tier') || '') : '';
    var pid = el ? (el.getAttribute('data-ai61-pid') || '') : '';
    var plg = el ? (el.getAttribute('data-ai61-plug') || '') : '';
    if (act === 'refresh'){ Q.at = 0; Q.routeAt = 0; Q.route = null; fetchAll(true); return; }
    if (act === 'adv'){ Q.adv = !Q.adv; renderDom(true); return; }
    if (act === 'legacy'){ Q.legacy = !Q.legacy; ensureRoot(); renderDom(true); return; }
    if (act === 'auto'){ commitTier('auto'); return; }
    if (act === 'use'){ var tt = tierOf(Q.plan, tid); if (tt && !tt.locked) commitTier(tt.tier); return; }
    if (act === 'plug'){
      if (!Q.plan) return;
      var cur = (Q.plan.selected_plugins || []).slice();
      var i = cur.indexOf(plg); if (i >= 0) cur.splice(i, 1); else cur.push(plg);
      commitPlugins(cur); return;
    }
    if (act === 'quickdeploy'){ doQuickDeploy(); return; }
    if (act === 'copygw'){
      var cmd = gatewayCmd();
      copyText(cmd);
      Q.msg = '已复制：' + cmd + '（在桌面终端执行后回点「重新读取状态」）'; Q.msgCls = 'ok'; renderDom(true); return;
    }
    if (act === 'copydl'){
      var t2 = tierOf(Q.plan, tid) || tierOf(Q.plan, Q.plan.current) || {};
      var hint = (t2.download && t2.download.hint) || '';
      if (hint){ copyText(hint); Q.msg = '已复制下载命令（curl -C - 可断点续传；放好权重后回点「一键启动」）'; Q.msgCls = 'ok'; }
      else { Q.msg = '该档没有下载引导命令（外部网关模型请复制网关启动命令）'; Q.msgCls = 'warn'; }
      renderDom(true); return;
    }
    if (act === 'deploy'){ startModel(pid, 'deploy'); return; }
    if (act === 'ensure'){ startModel(pid, 'ensure'); return; }
    if (act === 'test'){ startModel(pid, 'test'); return; }
  }
  function tapStop(idx){
    if (!Q.plan || !isFinite(idx)) return;
    var t = tierAt(Q.plan, idx); if (!t) return;
    if (t.locked){
      Q.preview = idx; Q.previewLocked = 1;
      Q.msg = '🔒 ' + t.tier + '「' + (t.name || '') + '」不可用（瓶颈：' + (bnLabel(t.bottleneck) || '硬件不足') + '）：' + (t.lock_reason || '') + '（锁定档不保存、不改当前档）';
      Q.msgCls = 'warn';
      renderDom(true); return;
    }
    Q.preview = idx; Q.previewLocked = 0; Q.msg = ''; Q.msgCls = '';
    if (t.current && Q.plan.selected === t.tier){
      Q.msg = '已是当前档位（' + t.tier + ' · ' + (t.name || '') + '）'; Q.msgCls = 'mut'; renderDom(true); return;
    }
    commitTier(t.tier);
  }

  /* ---------------- 事件（只处理本页根容器内控件） ---------------- */
  function hostOf(t){ try{ return t && t.closest ? t.closest('#bmS2Root [data-bm-s2-pane="ai"].bm61-on') : null; }catch(e){ return null; } }
  function onClick(e){
    var t = e.target; if (!t || !t.closest) return;
    if (!hostOf(t)) return;
    try{
      var b = t.closest('[data-ai61-act]');
      if (b){ e.preventDefault(); doAct(b.getAttribute('data-ai61-act'), b); return; }
      var s = t.closest('[data-ai61-stop]');
      if (s){
        e.preventDefault();
        if (Date.now() - (Q.lastPtrUp || 0) < 600) return; // 指针 tap 已处理，避免重复提交
        tapStop(parseInt(s.getAttribute('data-ai61-stop'), 10)); return;
      }
    }catch(ex){ err('click:' + (ex && ex.message || ex)); }
  }
  function onHitClick(e){
    try{
      var t = e.target; if (!t || !t.closest) return;
      var hit = t.closest('[data-bm-s2-hit]'); if (!hit) return;
      var p = String(hit.getAttribute('data-bm-s2-hit') || '').split('|');
      if (p[0] !== 'ai') return;
      if (p[2] === 'ai-tier'){
        Q.legacy = false; ensureRoot(); renderDom(true);
        var el0 = byId(ROOT_ID); if (el0 && el0.scrollIntoView){ try{ el0.scrollIntoView({ block: 'start' }); }catch(e1){} }
        return;
      }
      Q.legacy = true; ensureRoot(); renderDom(true);
    }catch(ex){ err('hit:' + (ex && ex.message || ex)); }
  }
  function curBar(){
    var el = byId(ROOT_ID);
    return (el && el.querySelector) ? el.querySelector('[data-ai61-bar]') : null;
  }
  function idxFromX(bar, x){
    var r; try{ r = bar.getBoundingClientRect(); }catch(e){ return Q.preview || 0; }
    if (!r || !r.width) return Q.preview || 0;
    var pct = (x - r.left) / r.width;
    var idx = Math.round((pct - 0.125) / 0.25);
    return Math.max(0, Math.min(3, idx));
  }
  function onPointerDown(e){
    var t = e.target; if (!t || !t.closest) return;
    if (!hostOf(t)) return;
    var bar = t.closest('[data-ai61-bar]'); if (!bar) return;
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    if (!Q.plan) return;
    Q.dragging = true;
    Q.drag = { startX: e.clientX, moved: false, was: Q.preview, lastIdx: Q.preview, lastMsg: '' };
    try{ bar.classList.add('drag'); }catch(ex){}
    try{ e.preventDefault(); }catch(ex2){}
  }
  function onPointerMove(e){
    if (!Q.dragging || !Q.drag || !Q.plan) return;
    var dx = Math.abs(e.clientX - Q.drag.startX);
    if (dx > 4) Q.drag.moved = true;
    if (!Q.drag.moved) return;
    var bar = curBar(); if (!bar) return;
    var idx = idxFromX(bar, e.clientX);
    var mx = maxReach(Q.plan);
    var att = tierAt(Q.plan, idx) || {};
    if (mx < 0 || idx > mx){
      var to = Math.max(0, mx);
      var mt = tierAt(Q.plan, to) || {};
      var msg = '🔒 ' + (att.tier || ('第 ' + idx + ' 档')) + '（' + (att.name || '') + '）超出本机硬件上限：' + (att.lock_reason || bnLabel(att.bottleneck) || '不可达') + ' → 已停在最高可达 ' + (mt.tier || '') + '（' + (mt.name || '') + '）';
      if (Q.drag.lastIdx !== to || Q.drag.lastMsg !== msg){
        Q.drag.lastIdx = to; Q.drag.lastMsg = msg;
        Q.preview = to; Q.previewLocked = 0; Q.msg = msg; Q.msgCls = 'warn';
        renderDom(true);
      }
    } else if (Q.preview !== idx || Q.msg){
      Q.preview = idx; Q.previewLocked = 0; Q.msg = ''; Q.msgCls = '';
      renderDom(true);
    }
  }
  function onPointerUp(e){
    if (!Q.dragging || !Q.drag) return;
    var d = Q.drag; Q.dragging = false; Q.drag = null; Q.lastPtrUp = Date.now();
    if (!Q.plan) { renderDom(true); return; }
    if (d.moved){
      var mx = maxReach(Q.plan);
      if (mx < 0){ renderDom(true); return; }
      var idx = Math.max(0, Math.min(mx, parseInt(Q.preview, 10) || 0));
      var t = tierAt(Q.plan, idx) || {};
      if (!t.tier){ renderDom(true); return; }
      if (t.current && Q.plan.selected === t.tier){ Q.msg = '已是当前档位（' + t.tier + ' · ' + (t.name || '') + '）'; Q.msgCls = 'mut'; renderDom(true); return; }
      commitTier(t.tier);
      return;
    }
    var bar = curBar();
    if (bar) tapStop(idxFromX(bar, e.clientX)); else renderDom(true);
  }
  function onKeyDown(e){
    if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
    var t = e.target; if (!t || !t.closest) return;
    if (!hostOf(t)) return;
    var bar = t.closest('[data-ai61-bar]'); if (!bar || !Q.plan) return;
    e.preventDefault();
    var cur = parseInt(Q.preview, 10) || 0;
    var next = Math.max(0, Math.min(3, cur + (e.key === 'ArrowRight' ? 1 : -1)));
    if (next !== cur) tapStop(next);
  }

  /* ---------------- 主循环 ---------------- */
  function tick(){
    try{
      var api = window.__bmS2; if (!api || !api.state) return;
      var st = api.state(); if (!st.open || st.group !== 'ai') return;
      var el = ensureRoot(); if (!el) return;
      if (!Q.plan && !Q.fetching) fetchAll(true);
      else if (!Q.fetching && (Date.now() - Q.at) > TTL) fetchAll(true);
      else renderDom();
    }catch(e){ err('tick:' + (e && e.message || e)); }
  }
  function hookS2(){
    var api = window.__bmS2; if (!api || api.__bm61Hooked) return;
    try{ api.__bm61Hooked = true; }catch(e){}
    ['open', 'setGroup', 'setSub', 'refresh', 'rebuild'].forEach(function(fn){
      var o = api[fn]; if (typeof o !== 'function') return;
      api[fn] = function(){
        var r = o.apply(this, arguments);
        try{ tick(); }catch(e){}
        return r;
      };
    });
  }
  function boot(){
    try{ hookS2(); }catch(e){}
    try{ ensureRoot(); }catch(e2){}
    if (typeof document !== 'undefined' && document.addEventListener){
      try{
        document.addEventListener('click', onClick, false);
        document.addEventListener('click', onHitClick, true);
        document.addEventListener('pointerdown', onPointerDown, false);
        document.addEventListener('pointermove', onPointerMove, false);
        document.addEventListener('pointerup', onPointerUp, false);
        document.addEventListener('pointercancel', onPointerUp, false);
        document.addEventListener('keydown', onKeyDown, false);
      }catch(e3){}
    }
    try{ if (typeof setInterval === 'function'){ setInterval(tick, 1000); setTimeout(tick, 400); } }catch(e4){}
  }

  window.__bmAi61 = {
    ver: VER, rootId: ROOT_ID, lsKey: LS_KEY,
    html: function(plan, ui){ return html(plan, ui); },
    htmlBar: function(plan, pv){ return htmlBar(plan, pv); },
    htmlDetail: function(plan, no, ui){ return htmlDetail(tierAt(plan, no), ui || {}); },
    htmlAllTiers: function(plan){ return htmlAllTiers(plan); },
    api: {
      buildPlan: buildPlan, tiersOf: tiersOf, tierAt: tierAt, tierOf: tierOf,
      maxReach: maxReach, curIdxOf: curIdxOf, clampIdx: clampIdx,
      capsOf: capsOf, capListOf: capListOf, bnLabel: bnLabel, fmtG: fmtG, clip: clip,
      savePatch: function(t){ return { ai_tier: t }; }, pluginPatch: function(l){ return { ai_plugins: l }; },
      gatewayCmd: gatewayCmd, routeBody: function(plan){ var gw = !!(plan && plan.hardware && plan.hardware.gateway_up); return { task: 'console_route', need_json: true, need_vision: false, lang: 'auto', context_tokens: 4096, speed_pref: 'balanced', budget: 'auto', allow_gateway: gw }; }
    },
    state: function(){
      var root = byId('bmS2Root');
      var pane = root ? root.querySelector('[data-bm-s2-pane="ai"]') : null;
      return { ver: VER, src: Q.src, hasPlan: !!(Q.plan && Q.plan.ok !== false),
        current: Q.plan ? Q.plan.current : '', recommended: Q.plan ? Q.plan.recommended : '',
        currentNo: Q.plan ? curIdxOf(Q.plan) : 0, maxNo: Q.plan ? maxReach(Q.plan) : -1,
        preview: Q.preview, previewLocked: Q.previewLocked, msg: Q.msg, msgCls: Q.msgCls, busy: Q.busy,
        adv: Q.adv, legacy: Q.legacy,
        route: Q.route, routeErr: Q.routeErr, deg: Q.deg ? { level: Q.deg.level, allow_ai: Q.deg.allow_ai } : null,
        err: Q.err, fetching: Q.fetching,
        mounted: !!(pane && pane.classList.contains('bm61-on') && pane.querySelector('#' + ROOT_ID)),
        hasItem: !!(pane && pane.querySelector('#' + ROOT_ID)),
        errors: errs.slice(-10) };
    },
    refresh: function(force){ Q.at = 0; Q.routeAt = 0; Q.route = null; return fetchAll(!!force); },
    applyRes: function(res){ applyRes(res || []); },
    preview: function(no){ if (!Q.plan) return; var c = clampIdx(Q.plan, no); Q.preview = c.no; Q.previewLocked = c.clamped ? 1 : 0; renderDom(true); },
    commit: function(tierId){ commitTier(tierId || 'auto'); },
    tapStop: tapStop,
    tick: tick,
    _reset: function(){ Q.plan = null; Q.raw = null; Q.src = ''; Q.at = 0; Q.busy = false; Q.fetching = false; Q.preview = 0; Q.previewLocked = 0; Q.msg = ''; Q.msgCls = ''; Q.dragging = false; Q.drag = null; Q.adv = false; Q.legacy = false; Q.act = {}; Q.ensured = {}; Q.err = ''; Q.deg = null; Q.degErr = ''; Q.route = null; Q.routeAt = 0; Q.routeErr = ''; Q.lastLs = ''; }
  };

  boot();
})();
