
(function(){
'use strict';
if (window.__bmLlmSwitch){ try{ window.__bmLlmSwitch.refresh(); }catch(e0){} return; }
var LS_KEY = 'bm_llm_assist_cfg';
var PROV_TTL_MS = 30000;
var state = { prov: null, provAt: 0, provBusy: false };
var NOTE_ON = '开启后：长混剪 / 串烧合集在「识曲取词失败」或「对齐降级」时自动调用大模型找原词并逐句对齐（每首最多 6 段、墙钟预算 240s）；关闭后完全回退旧逻辑。普通单曲与短多歌混剪分支不走此开关。';
var NOTE_OFF = '已关闭：长混剪 / 串烧合集不再调用大模型，完全走旧逻辑（识曲/对齐失败回退 ASR 原句）。需要 AI 找词时再打开。';

function esc(s){
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
function safeParse(s, def){
  try{ var v = JSON.parse(s); return (v && typeof v === 'object') ? v : def; }catch(e){ return def; }
}
function normCfg(d){
  d = (d && typeof d === 'object') ? d : {};
  var en = (d.enabled === undefined) ? true : (d.enabled === '0' || d.enabled === 'false' ? false : !!d.enabled);
  var prov = String(d.provider == null ? '' : d.provider).trim();
  if (prov.toLowerCase() === 'auto' || prov.toLowerCase() === 'default') prov = '';
  return { enabled: en, provider: prov };
}
function getCfg(){
  try{ return normCfg(safeParse(localStorage.getItem(LS_KEY), {})); }catch(e){ return { enabled: true, provider: '' }; }
}
function saveCfg(cfg){
  cfg = normCfg(cfg);
  var raw = JSON.stringify(cfg);
  try{ localStorage.setItem(LS_KEY, raw); }catch(e){}
  try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  /* 立即落服务端 ui_prefs（长混剪启动时后端从这里读开关；不等 900ms 去抖，避免切换后立刻生成时读到旧值） */
  try{
    var o = {}; o[LS_KEY] = raw;
    var pr = fetch('/api/ui_prefs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ replace: false, prefs: o }), keepalive: true });
    if (pr && pr.catch) pr.catch(function(){});
  }catch(e){}
  refreshAll();
  return cfg;
}

/* ---------------- 模型可用性（只读 /api/lyric/llm_assist/providers，不写任何缓存） ---------------- */
function provList(){
  var j = state.prov;
  var arr = (j && j.providers && j.providers.length) ? j.providers : [];
  var order = (j && j.default_order && j.default_order.length) ? j.default_order : [];
  if (!order.length) return arr;
  var byId = {};
  for (var i = 0; i < arr.length; i++){ byId[arr[i].id] = arr[i]; }
  var out = [];
  for (var k = 0; k < order.length; k++){ if (byId[order[k]]) out.push(byId[order[k]]); }
  for (var m = 0; m < arr.length; m++){ if (order.indexOf(arr[m].id) < 0) out.push(arr[m]); }
  return out;
}
function pickActive(){
  var cfg = getCfg(), list = provList(), i;
  if (cfg.provider){ for (i = 0; i < list.length; i++){ if (list[i].id === cfg.provider) return list[i]; } }
  for (i = 0; i < list.length; i++){ if (list[i].available) return list[i]; }
  return null;
}
function provShort(p){
  if (!p) return '';
  var lb = String(p.label || p.id || '');
  lb = lb.replace(/（[^）]*）/g, '').replace(/\([^)]*\)/g, '').trim();
  return lb || String(p.id || '');
}
function fetchProviders(force){
  var now = Date.now();
  if (!force && state.prov && (now - state.provAt) < PROV_TTL_MS) return;
  if (state.provBusy) return;
  state.provBusy = true;
  try{
    var pr = fetch('/api/lyric/llm_assist/providers', { cache: 'no-store' });
    if (pr && pr.then){
      pr.then(function(r){ return r.json(); }).then(function(j){
        state.provBusy = false; state.prov = (j && typeof j === 'object') ? j : { ok: false }; state.provAt = Date.now();
        syncToggles(); syncModelInfo(); syncFeed();
      }).catch(function(){
        state.provBusy = false; state.prov = { ok: false }; state.provAt = Date.now() - PROV_TTL_MS + 8000;
        syncModelInfo();
      });
    } else { state.provBusy = false; }
  }catch(e){ state.provBusy = false; }
}

/* ---------------- 当前歌词 & 回显文案 ---------------- */
function bridge(){ try{ return window.__bmLyrBridge || null; }catch(e){ return null; } }
function curKey(){
  try{ var b = bridge(); if (b && b.curKey) return String(b.curKey); }catch(e){}
  try{ if (window.__bmMain && window.__bmMain.curKey) return String(window.__bmMain.curKey); }catch(e){}
  return '';
}
function curLyric(){
  try{ var b = bridge(); if (b && b.lyricObj) return b.lyricObj; }catch(e){}
  try{ if (window.__bmMain && window.__bmMain.lyricData) return window.__bmMain.lyricData; }catch(e){}
  return null;
}
function llmInfoOf(ld){
  if (!ld || typeof ld !== 'object') return null;
  return (ld.llm_assist && typeof ld.llm_assist === 'object') ? ld.llm_assist : null;
}
function reasonText(code, a){
  code = String(code || '');
  a = (a && typeof a === 'object') ? a : {};
  var extra = String(a.last_error || '').trim();
  var map = {
    disabled: '开关为关闭状态',
    deps_missing: '后端未接线大模型依赖（llm_assist）',
    trigger_disabled: '对应的兜底触发位被关闭（on_identify_failed / on_align_degraded）',
    insufficient_asr: '本段本机 ASR 粗文本不足 5 行，证据太少未调用大模型',
    budget_exhausted: '本次已达大模型墙钟预算上限（240s）',
    max_segments_reached: '本次已达每首最多介入分段数（6 段）',
    bridge_no_response: '大模型桥接无返回/异常',
    bridge_provider_unavailable: '大模型不可用（本地服务未启动且在线 Key 不可用）',
    bridge_no_asr_cache: '无本机 ASR 粗文本，无法定位原词',
    bridge_missing_api_key: '在线模型未配置 API Key',
    bridge_skill_deps_unavailable: '歌词找词 Skill 依赖未就绪',
    bridge_workflow_exception: '大模型工作流执行异常',
    bridge_no_reliable_candidate: '大模型判断原词候选不可靠，已弃答（宁缺勿编）',
    bridge_no_output: '大模型未产出可用歌词',
    bridge_invalid_item: '曲目信息非法',
    bridge_provider_resolve_error: '模型选择失败',
    bridge_bad_guard: '大模型返回缺少护栏校验结果',
    guard_escape: '大模型输出未通过原文溯源幻觉护栏，已拒绝采用',
    guard_low_accept: '大模型采用行数低于门槛（<2 行），已回退原逻辑',
    empty_in_window: '大模型返回的句子不在本段人声时间窗内，已忽略',
    used: '已采用'
  };
  var base = map[code] || (code ? ('未触发原因：' + code) : '识曲/对齐已通过正常路径，未进入大模型兜底分支');
  if (extra && extra !== code && code.indexOf('bridge_') === 0) base += '（' + extra + '）';
  return base;
}
function feedState(){
  var cfg = getCfg(), ld = curLyric(), key = curKey();
  var sw = '当前开关：' + (cfg.enabled ? '开' : '关');
  if (!key && !ld) return { cls: '', text: '播放一首歌后，这里会显示本次歌词是否用到了大模型（已采用几段 / 模型 / 未触发原因）。' + sw + '。' };
  if (!ld) return { cls: '', text: '歌词尚未加载；' + sw + '。点「重新匹配当前曲」或「生成字幕（智能一键）」用新版重算长混剪即可。' };
  var a = llmInfoOf(ld);
  if (a){
    var n = parseInt(a.segments_assisted != null ? a.segments_assisted : (ld.llm_segments_assisted || 0), 10) || 0;
    var calls = parseInt(a.calls || 0, 10) || 0;
    var used = !!a.used || n > 0 || ld.llm_used === true;
    var mdl = String(a.provider_label || a.model || a.provider || ld.llm_model || '').trim();
    if (used){
      return { cls: 'ok', text: '已采用：大模型辅助找词生效 ' + n + ' 段' + (mdl ? (' · 模型 ' + mdl) : '') + '（桥接调用 ' + calls + ' 次' + (a.wall_sec ? (' / ' + a.wall_sec + 's') : '') + '）。' };
    }
    if (a.enabled === false || a.last_reason === 'disabled'){
      return { cls: 'warn', text: '本次生成时大模型辅助为关闭：未调用（0 段）。' + sw + '；重新匹配或生成后会按新开关执行。' };
    }
    var why = reasonText(a.last_reason, a);
    return { cls: 'warn', text: '本次大模型辅助未介入（0 段' + (calls ? ('，桥接调用 ' + calls + ' 次') : '') + '）：' + why + '。' };
  }
  if (ld.long_mix){
    return { cls: 'warn', text: '当前长混剪歌词来自旧缓存/旧结果，未携带大模型使用记录；' + sw + '。点「重新匹配当前曲」或「生成字幕（智能一键）」用新版重算（会重跑长混剪），生效后这里显示「已采用 N 段 · 模型」。' };
  }
  if (ld.mashup){
    return { cls: 'warn', text: '当前曲走的是「多歌混剪」分支（短/中时长多歌手混剪，<360s 或标题可拆分歌手/歌名），该分支尚未接入大模型找词，所以不会调用（' + sw + '）。' };
  }
  return { cls: '', text: '当前曲不是长混剪/串烧合集（走普通单曲歌词链）：大模型辅助只在长混剪分支的「识曲取词失败 / 对齐降级」兜底时自动介入（' + sw + '）。' };
}
function pillState(){
  var cfg = getCfg(), ld = curLyric();
  if (!ld || !ld.lines || !ld.lines.length) return null;
  var a = llmInfoOf(ld);
  if (a){
    var n = parseInt(a.segments_assisted != null ? a.segments_assisted : (ld.llm_segments_assisted || 0), 10) || 0;
    var used = !!a.used || n > 0 || ld.llm_used === true;
    var mdl = provShort({ label: a.provider_label || a.model || a.provider || '' });
    if (used) return { cls: 'ok', text: 'AI 找词 · ' + (mdl || '大模型') + ' · 采用 ' + n + ' 段', title: '大模型辅助找词已生效：采用 ' + n + ' 段；点击打开歌词工具可关闭或查看详情' };
    if (a.enabled === false || a.last_reason === 'disabled') return { cls: 'off', text: 'AI 找词已关闭', title: '大模型辅助找词开关为关闭；点击打开歌词工具开启' };
    if ((parseInt(a.calls || 0, 10) || 0) > 0) return { cls: 'off', text: 'AI 找词未介入', title: reasonText(a.last_reason, a) + '；点击打开歌词工具查看' };
    return null;
  }
  if (ld.long_mix){
    if (!cfg.enabled) return { cls: 'off', text: 'AI 找词已关闭', title: '点击打开歌词工具开启大模型辅助找词' };
    return { cls: 'off', text: 'AI 找词待重算', title: '当前长混剪结果为旧缓存/旧结果；重新匹配或生成字幕后显示大模型是否介入。点击打开歌词工具' };
  }
  return null;
}

/* ---------------- UI 注入 ---------------- */
function ensurePanelSec(){
  var panel = document.querySelector('#bmLyricConsolePanel');
  if (!panel || panel.getAttribute('data-bm-w8-ready') !== '1') return;
  var body = panel.querySelector('.bmlt-body');
  if (!body || body.querySelector('#bmLlmSec')) return;
  var bmHost = body.querySelector('#bmLtColR') || body; /* lt-ui：右栏首部；旧结构回落 body */
  var sec = document.createElement('section');
  sec.className = 'bmlt-sec bm-llm-sec';
  sec.id = 'bmLlmSec';
  sec.setAttribute('data-bm-lc-sec', 'llm');
  sec.innerHTML = ''
    + '<div class="bmlt-sec-t"><span class="bmlt-llm-ttl">✦ 大模型辅助找词（AI 识别歌词）</span></div>'
    + '<div class="bmlt-llm-tag" id="bmLlmStateTag">读取模型中…</div>'
    + '<div class="bm-llm-row">'
    +   '<button type="button" class="bm-llm-tg" id="bmLlmTg" role="switch" aria-checked="true" title="大模型辅助找词总开关（长混剪/串烧合集生效；关闭后与旧版逻辑完全一致）"><span class="dot"></span><span id="bmLlmTgTxt">已开启</span></button>'
    +   '<select class="bm-llm-sel" id="bmLlmProv" title="指定大模型；默认自动按可用性选择（本地优先，其次在线）"><option value="">自动选择（推荐）</option></select>'
    +   '<button type="button" class="bm-llm-onekey" id="bmLlmOneKey" title="一键选择本地模型并开启：自动选中本地模型、打开大模型辅助找词；本地服务未启动时调用白名单 ensure 启动并轮询就绪状态，不可用时如实提示原因、可重试">⚡ 一键本地模型</button>'
    + '</div>'
    + '<div class="bm-llm-onekey-note" id="bmLlmOneKeyNote"></div>'
    + '<details class="bmlt-llm-fold" id="bmLlmFold"><summary>说明</summary><div class="bm-llm-state" id="bmLlmNote">' + NOTE_ON + '</div></details>'
    + '<div class="bmlc2-status bm-llm-feed" id="bmLlmFeed"></div>';
  if (bmHost.firstChild) bmHost.insertBefore(sec, bmHost.firstChild); else bmHost.appendChild(sec);
  fetchProviders(false);
}
function ensureCurTag(){
  var cur = document.querySelector('#bmLyricConsolePanel .bmlt-cur');
  if (!cur || cur.querySelector('#bmLlmCurTag')) return;
  var sp = document.createElement('span');
  sp.id = 'bmLlmCurTag';
  sp.title = '大模型辅助找词使用情况；点击「✦ 大模型辅助找词」开关可开关或查看原因';
  cur.appendChild(sp);
}
function ensurePill(){
  var lb = document.getElementById('lyricBox');
  if (!lb || document.getElementById('bmLlmPill')) return;
  var el = document.createElement('span');
  el.id = 'bmLlmPill';
  el.setAttribute('role', 'button');
  el.tabIndex = 0;
  lb.appendChild(el);
}
function ensureS2Card(){
  var root = document.getElementById('bmS2Root');
  if (!root) return;
  var pane = root.querySelector('[data-bm-s2-pane="lyric"]');
  if (!pane || pane.querySelector('#bmLlmS2Card')) return;
  var host = pane.querySelector('.bmS2-subs');
  if (!host) return;
  var sec = document.createElement('section');
  sec.className = 'bmS2-sec bm-llm-s2sec';
  sec.id = 'bmLlmS2Card';
  sec.innerHTML = '<div class="bmS2-sech"><span>大模型辅助找词（AI 识别歌词）</span><span class="n">与歌词工具联动</span></div>'
    + '<div class="bm-llm-s2card"><div class="bm-llm-s2row"><span class="bm-llm-s2t">长混剪 / 串烧合集 · 大模型找词</span>'
    + '<button type="button" class="bm-llm-tg" data-bm-llm-toggle="1" role="switch" aria-checked="true"><span class="dot"></span><span class="bm-llm-tgtxt">已开启</span></button></div>'
    + '<div class="bm-llm-s2hint">与「歌词工具」里的开关是同一个配置（本机 bm_llm_assist_cfg，并同步服务端 ui_prefs.json）。开启：长混剪识曲取词失败/对齐降级时自动用大模型找原词；关闭：完全回退旧逻辑。</div>'
    + '<div class="bm-llm-s2hint" data-bm-llm-provinfo="1">正在读取可用模型…</div></div>';
  host.appendChild(sec);
}
function ensureSubCfgRow(){
  var body = document.querySelector('#subCfgPop .subcfg-body');
  if (!body || body.querySelector('#bmLlmSubRow')) return;
  var box = document.createElement('div');
  box.id = 'bmLlmSubRow';
  box.innerHTML = '<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;padding:6px 0">'
    + '<span style="font-size:12px;color:#dbe7fb">大模型辅助找词（长混剪 AI 识别歌词）</span>'
    + '<button type="button" class="bm-llm-tg" data-bm-llm-toggle="1" role="switch" aria-checked="true"><span class="dot"></span><span class="bm-llm-tgtxt">已开启</span></button></div>';
  body.appendChild(box);
}
function syncToggles(){
  var cfg = getCfg();
  var on = !!cfg.enabled;
  var nodes = document.querySelectorAll('#bmLlmTg, [data-bm-llm-toggle]');
  for (var i = 0; i < nodes.length; i++){
    var b = nodes[i];
    if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
    var ar = on ? 'true' : 'false';
    if (b.getAttribute('aria-checked') !== ar) b.setAttribute('aria-checked', ar);
    var txt = b.querySelector('#bmLlmTgTxt') || b.querySelector('.bm-llm-tgtxt');
    var label = on ? '已开启' : '已关闭';
    if (txt && txt.textContent !== label) txt.textContent = label;
  }
  var sel = document.getElementById('bmLlmProv');
  if (sel && document.activeElement !== sel){
    var list = provList(), want = cfg.provider || '';
    var sig = want + '|' + list.map(function(p){ return p.id + ':' + (p.available ? '1' : '0'); }).join(',');
    if (sel.__sig !== sig){
      sel.__sig = sig;
      var h = '<option value="">自动选择（推荐）</option>';
      for (var k = 0; k < list.length; k++){
        var p = list[k];
        h += '<option value="' + esc(p.id) + '">' + esc(p.label || p.id) + (p.available ? ' · 可用' : ' · 不可用') + '</option>';
      }
      sel.innerHTML = h;
    }
    if (sel.value !== want) sel.value = want;
  }
}
function syncModelInfo(){
  var cfg = getCfg();
  var tag = document.getElementById('bmLlmStateTag');
  var note = document.getElementById('bmLlmNote');
  var p = pickActive(), j = state.prov;
  if (tag){
    var t;
    if (!cfg.enabled) t = '当前：已关闭';
    else if (!j) t = '当前：已开启 · 读取模型中…';
    else if (j.ok === false) t = '当前：已开启 · 模型列表读取失败';
    else if (p) t = '当前：已开启 · ' + provShort(p) + (p.kind === 'online' ? '（在线）' : (p.kind === 'anon' ? '（匿名兜底）' : '（本地）')) + (p.available ? '' : '（不可用）');
    else t = '当前：已开启 · 暂无可用模型';
    if (tag.textContent !== t) tag.textContent = t;
  }
  if (note){
    var wantOn = !!cfg.enabled;
    if (note.__on !== wantOn){ note.__on = wantOn; note.textContent = wantOn ? NOTE_ON : NOTE_OFF; }
  }
  var pis = document.querySelectorAll('[data-bm-llm-provinfo]');
  if (pis.length){
    var pi;
    if (!j) pi = '正在读取可用模型…';
    else if (j.ok === false) pi = '模型列表读取失败（/api/lyric/llm_assist/providers 不可用）';
    else if (p) pi = '当前将使用：' + provShort(p) + (p.available ? '（可用）' : '（不可用）') + '；优先本地模型，其次在线 DeepSeek / Ling，最后匿名兜底。';
    else pi = '当前没有可用模型：本地服务未启动且在线 Key 未配置；开关仍会保存，模型恢复后自动生效。';
    for (var i = 0; i < pis.length; i++){ if (pis[i].textContent !== pi) pis[i].textContent = pi; }
  }
}
function syncFeed(){
  var feed = document.getElementById('bmLlmFeed');
  var st = feedState();
  if (feed){
    var sig = st.cls + '|' + st.text;
    if (feed.__sig !== sig){
      feed.__sig = sig;
      feed.className = 'bmlc2-status bm-llm-feed' + (st.cls ? (' ' + st.cls) : '');
      feed.textContent = st.text;
    }
  }
  var tag = document.getElementById('bmLlmCurTag');
  if (tag){
    var ps = pillState();
    var show = !!(ps && ps.text && curLyric());
    var txt = show ? ps.text : '';
    var tcls = show ? (ps.cls === 'ok' ? 'show ok' : 'show') : '';
    var sig2 = show + '|' + txt + '|' + tcls;
    if (tag.__sig !== sig2){
      tag.__sig = sig2;
      tag.textContent = txt;
      tag.className = tcls;
      if (ps && ps.title) tag.title = ps.title;
    }
  }
  var pill = document.getElementById('bmLlmPill');
  if (pill){
    var p2 = pillState();
    if (p2 && p2.text){
      var sig3 = curKey() + '|' + p2.cls + '|' + p2.text;
      if (pill.__sig !== sig3){
        pill.__sig = sig3;
        pill.className = 'show ' + p2.cls;
        pill.textContent = p2.text;
        pill.title = p2.title || p2.text;
        /* W64-P7：首页歌词框右上角的 AI 找词提示不再常驻（原来长混剪/有 llm_assist 记录就一直挂着不消）；
           每次出现/文案变化只显示 3.2s 后自动收起，文案变化或换歌才再次提示；显示期间点击仍可打开歌词工具。 */
        if (pill.__w64HideT) clearTimeout(pill.__w64HideT);
        pill.__w64HideT = setTimeout(function(){ try{ pill.classList.remove('show'); }catch(_e){} }, 3200);
      }
    } else if (pill.__sig !== ''){
      if (pill.__w64HideT){ clearTimeout(pill.__w64HideT); pill.__w64HideT = 0; }
      pill.__sig = ''; pill.className = ''; pill.textContent = ''; pill.title = '';
    }
  }
}
/* ---------------- W63：一键选择本地模型并开启（不伪造成功；不可用给原因+可重试） ---------------- */
var oneKeyBusy = false;
var oneKeyEnsure = null;
function oneKeyNote(cls, text){
  var n = document.getElementById('bmLlmOneKeyNote');
  if (!n) return;
  n.className = 'bm-llm-onekey-note' + (text ? (' show ' + (cls || '')) : '');
  if (text) n.textContent = text;
}
function oneKeyBtnBusy(on){
  var b = document.getElementById('bmLlmOneKey');
  if (!b) return;
  b.disabled = !!on;
  b.textContent = on ? '⏳ 正在启动本地模型…' : '⚡ 一键本地模型';
}
function oneKeyPick(){
  var cfg = getCfg(), list = provList(), locals = [], i;
  for (i = 0; i < list.length; i++){ if (list[i] && list[i].kind === 'local') locals.push(list[i]); }
  if (!locals.length) return { pick: null, locals: locals };
  var pick = null;
  for (i = 0; i < locals.length; i++){ if (locals[i].id === cfg.provider && locals[i].available){ pick = locals[i]; break; } }
  if (!pick){ for (i = 0; i < locals.length; i++){ if (locals[i].id === cfg.provider){ pick = locals[i]; break; } } }
  if (!pick){ for (i = 0; i < locals.length; i++){ if (locals[i].available){ pick = locals[i]; break; } } }
  if (!pick) pick = locals[0];
  return { pick: pick, locals: locals };
}
function oneKeyLocal(){
  if (oneKeyBusy) return;
  if (!state.prov){ fetchProviders(true); oneKeyNote('warn', '正在读取模型列表，请稍候再点「⚡ 一键本地模型」'); return; }
  var r = oneKeyPick(), pick = r.pick;
  if (!pick){ oneKeyNote('bad', '没有白名单本地模型可一键开启（请确认 /api/lyric/llm_assist/providers 可用后重试）'); return; }
  /* 1) 一键选择：本地模型 + 开启辅助找词（与开关/下拉同一配置 bm_llm_assist_cfg，并同步 ui_prefs.json） */
  saveCfg({ enabled: true, provider: pick.id });
  if (pick.available){
    oneKeyNote('ok', '已选择并开启：' + provShort(pick) + '（本地服务在线）');
    try{ if (typeof toastSafe === 'function') toastSafe('已选择本地模型 ' + provShort(pick) + ' 并开启大模型辅助找词', 2200); }catch(e){}
    return;
  }
  /* 2) 本地服务未启动：调用白名单 model_action(ensure) 启动（可能后台加载/下载），随后轮询真实状态；不伪造成功 */
  oneKeyBusy = true; oneKeyEnsure = null; oneKeyBtnBusy(true);
  oneKeyNote('warn', '已选择 ' + provShort(pick) + ' 并开启辅助找词；本地服务未启动，正在请求启动…（首次加载约 5–30 秒）');
  var deadline = Date.now() + 45000;
  try{
    fetch('/api/ai_ability/model_action', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: pick.id, action: 'ensure' })
    }).then(function(res){ return res.json(); }).then(function(j){ oneKeyEnsure = (j && typeof j === 'object') ? j : { ok: false }; })
      .catch(function(e){ oneKeyEnsure = { ok: false, error: String((e && e.message) || e) }; })
      .then(function(){ oneKeyPoll(pick.id, deadline); });
  }catch(e){
    oneKeyEnsure = { ok: false, error: String((e && e.message) || e) };
    oneKeyPoll(pick.id, deadline);
  }
}
function oneKeyPoll(pid, deadline){
  var done = function(j){
    if (j && j.providers){ state.prov = j; state.provAt = Date.now(); }
    try{ syncToggles(); syncModelInfo(); syncFeed(); }catch(e){}
    var list = provList(), hit = null, i;
    for (i = 0; i < list.length; i++){ if (list[i].id === pid) hit = list[i]; }
    if (hit && hit.available){
      oneKeyBusy = false; oneKeyBtnBusy(false);
      oneKeyNote('ok', '本地模型已就绪：' + provShort(hit) + ' · 大模型辅助找词已开启（长混剪识曲失败/对齐降级时自动介入）');
      try{ if (typeof toastSafe === 'function') toastSafe('本地模型已就绪：' + provShort(hit), 2400); }catch(e){}
      return;
    }
    if (Date.now() >= deadline){
      oneKeyBusy = false; oneKeyBtnBusy(false);
      var ens = oneKeyEnsure || {};
      var why = String(ens.note || ens.error || (hit && hit.note) || '本地服务未就绪（等待超时）');
      var hint = String(ens.hint || (hit && hit.start_hint) || '');
      var tail = ens.downloading ? '（模型正在后台下载，完成后可再点一次「⚡ 一键本地模型」）' : '';
      oneKeyNote('bad', '未能启动本地模型：' + why + tail + (hint ? ('；可手动启动：' + hint) : '') + '。可点「⚡ 一键本地模型」重试；当前不会伪造成功。');
      return;
    }
    setTimeout(function(){ oneKeyPoll(pid, deadline); }, 1500);
  };
  var fail = function(){
    if (Date.now() >= deadline){
      oneKeyBusy = false; oneKeyBtnBusy(false);
      oneKeyNote('bad', '本地模型状态查询失败（/api/lyric/llm_assist/providers 不可用）；可点「⚡ 一键本地模型」重试');
      return;
    }
    setTimeout(function(){ oneKeyPoll(pid, deadline); }, 1500);
  };
  try{
    fetch('/api/lyric/llm_assist/providers?probe=1', { cache: 'no-store' })
      .then(function(res){ return res.json(); }).then(done).catch(fail);
  }catch(e){ fail(); }
}
function refreshAll(){
  try{
    ensurePanelSec(); ensureCurTag(); ensurePill(); ensureS2Card(); ensureSubCfgRow();
    syncToggles(); syncModelInfo(); syncFeed();
  }catch(e){}
}
function patrol(){
  try{
    ensurePanelSec(); ensureCurTag(); ensurePill(); ensureS2Card(); ensureSubCfgRow();
    syncToggles(); syncModelInfo(); syncFeed();
  }catch(e){}
}
function openTools(){
  try{ var btn = document.getElementById('bmLyricConsoleBtn'); if (btn){ btn.click(); return; } }catch(e){}
  try{ if (window.__bmW2Lyric && typeof window.__bmW2Lyric.open === 'function') window.__bmW2Lyric.open(); }catch(e){}
}

/* ---------------- 事件（捕获阶段，避免被面板外点关闭/其它监听抢走） ---------------- */
document.addEventListener('click', function(e){
  try{
    var t = e.target;
    if (!t || !t.closest) return;
    var okb = t.closest('#bmLlmOneKey');
    if (okb){ e.preventDefault(); e.stopPropagation(); oneKeyLocal(); return; }
    var tg = t.closest('#bmLlmTg, [data-bm-llm-toggle]');
    if (tg){
      e.preventDefault(); e.stopPropagation();
      var cfg = getCfg(); cfg.enabled = !cfg.enabled; saveCfg(cfg);
      try{ if (typeof toastSafe === 'function') toastSafe(cfg.enabled ? '大模型辅助找词：已开启（长混剪识曲失败/对齐降级时自动介入）' : '大模型辅助找词：已关闭（完全回退旧逻辑）', 2200); }catch(e1){}
      return;
    }
    var pill = t.closest('#bmLlmPill');
    if (pill){ e.preventDefault(); e.stopPropagation(); openTools(); return; }
  }catch(err){}
}, true);
document.addEventListener('change', function(e){
  try{
    var t = e.target;
    if (!t || t.id !== 'bmLlmProv') return;
    var cfg = getCfg(); cfg.provider = String(t.value || '').trim(); saveCfg(cfg);
    try{ if (typeof toastSafe === 'function') toastSafe(cfg.provider ? ('已指定大模型：' + cfg.provider) : '大模型改为自动选择', 1800); }catch(e1){}
  }catch(err){}
}, true);
document.addEventListener('keydown', function(e){
  try{
    if (e.key !== 'Enter' && e.key !== ' ') return;
    var t = e.target;
    if (t && t.id === 'bmLlmPill'){ e.preventDefault(); e.stopPropagation(); openTools(); }
  }catch(err){}
}, true);

window.__bmLlmSwitch = {
  version: 'w44.3',
  LS_KEY: LS_KEY,
  NOTE_ON: NOTE_ON,
  NOTE_OFF: NOTE_OFF,
  getCfg: getCfg,
  setEnabled: function(on){ var c = getCfg(); c.enabled = !!on; return saveCfg(c); },
  setProvider: function(pid){ var c = getCfg(); c.provider = String(pid || '').trim(); return saveCfg(c); },
  oneKeyLocal: oneKeyLocal,
  oneKeyNote: oneKeyNote,
  providers: function(){ return state.prov; },
  refreshProviders: function(){ fetchProviders(true); },
  reasonText: reasonText,
  feedState: feedState,
  pillState: pillState,
  refresh: refreshAll,
  patrol: patrol,
  state: function(){
    var p = pickActive();
    return {
      cfg: getCfg(),
      providersLoaded: !!state.prov,
      active: p ? { id: p.id, label: p.label, available: !!p.available, kind: p.kind } : null,
      feed: feedState(),
      pill: pillState(),
      hasPanelSec: !!document.getElementById('bmLlmSec'),
      hasS2Card: !!document.getElementById('bmLlmS2Card'),
      hasPill: !!document.getElementById('bmLlmPill')
    };
  }
};

try{
  ensurePill();
  refreshAll();
  fetchProviders(false);
  setInterval(patrol, 800);
}catch(e){}
})();
