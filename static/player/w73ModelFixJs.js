
/* W73 ModelFix（只追加、不删生产 DOM、可重复加载）：
 * 1) 「⚡ 一键本地模型」点击改由本片段接管：仍按原规则选择本地模型并保存 bm_llm_assist_cfg，
 *    但拿到 /api/ai_ability/model_action(ensure) 响应后立即判定——
 *    进程已退出(code≠null)/明确失败 → 立刻停止并给出真实原因（不再空转 45 秒）；
 *    模型未下载 → 如实提示后台下载；就绪 → 正常提示；只有真正“加载中”才轮询。
 *    若本次失败是“当前播放器进程无法创建任何子进程”（沙箱/权限限制，实测 /api/_ping1 返回 rc=5），
 *    直接给出可执行建议（用桌面「启动B站音乐播放器.bat」重启播放器），不伪造成功。
 * 2) 包装 window.fetch：对 POST /api/ai_ability/model_action 与 /api/ai_ability/deploy_recommended 的响应做“诚实化”修正——
 *    后端 _do_deploy 在子进程秒退时仍返回 {ok:true, exited:5, running:false}，原 UI 会显示成「✓ 进程已退出…」（假成功）；
 *    现在统一改成 ok:false / reason:'child_exited' + 真实原因说明，使 AI 档位面板 / 模型接入面板 / 一键部署同样如实报错。
 */
(function(){
'use strict';
try{
  if (window.__w73ModelFix && window.__w73ModelFix.ver) return;
}catch(e0){ return; }

var VER = 'w73.1';
var LS_KEY = 'bm_llm_assist_cfg';
var BTN_IDLE_TXT = '⚡ 一键本地模型';
var BTN_BUSY_TXT = '⏳ 正在启动本地模型…';
var busy = false;

function provShort(p){
  if (!p) return '';
  var lb = String(p.label || p.id || '');
  lb = lb.replace(/（[^）]*）/g, '').replace(/\([^)]*\)/g, '').trim();
  return lb || String(p.id || '');
}
function oneLine(s, n){
  s = String(s == null ? '' : s).replace(/\s+/g, ' ').trim();
  n = n || 150;
  return s.length > n ? (s.slice(0, n - 1) + '…') : s;
}
function setNote(cls, text){
  try{
    var sw = window.__bmLlmSwitch;
    if (sw && typeof sw.oneKeyNote === 'function'){ sw.oneKeyNote(cls, text); return; }
  }catch(e){}
  var n = document.getElementById('bmLlmOneKeyNote');
  if (!n) return;
  n.className = 'bm-llm-onekey-note' + (text ? (' show ' + (cls || '')) : '');
  if (text) n.textContent = text;
}
function setBtn(on, txt){
  var b = document.getElementById('bmLlmOneKey');
  if (!b) return;
  try{ b.disabled = !!on; }catch(e){}
  try{ b.textContent = txt || (on ? BTN_BUSY_TXT : BTN_IDLE_TXT); }catch(e){}
}
function toast(msg, ms){
  try{ if (typeof toastSafe === 'function') toastSafe(msg, ms || 2200); }catch(e){}
}
function syncModule(){
  try{
    var sw = window.__bmLlmSwitch;
    if (!sw) return;
    if (typeof sw.refreshProviders === 'function') sw.refreshProviders();
    if (typeof sw.refresh === 'function') sw.refresh();
  }catch(e){}
}

/* ---------------- 子进程能力探测（只读 GET /api/_ping1：后端跑 ffmpeg -version，返回 {rc}） ---------------- */
var _cap = { t: 0, rc: null, exc: '' };
function probeChild(){
  return new Promise(function(resolve){
    var now = Date.now();
    if (_cap.t && (now - _cap.t) < 20000){ resolve(_cap); return; }
    var done = false;
    function fin(v){ if (done) return; done = true; _cap = v; try{ resolve(v); }catch(e){} }
    setTimeout(function(){ fin({ t: Date.now(), rc: null, exc: 'timeout' }); }, 4000);
    try{
      fetch('/api/_ping1', { cache: 'no-store' }).then(function(r){
        if (!r || r.ok === false) throw new Error('http ' + (r && r.status));
        return r.json();
      }).then(function(j){
        var rc = (j && typeof j.rc !== 'undefined') ? j.rc : null;
        fin({ t: Date.now(), rc: rc, exc: (j && j.exc) ? String(j.exc).slice(0, 120) : '' });
      }).catch(function(){
        fin({ t: Date.now(), rc: null, exc: 'probe_failed' });
      });
    }catch(e){ fin({ t: Date.now(), rc: null, exc: 'probe_exc' }); }
  });
}
function childBlocked(cap){ return !!(cap && cap.rc === 5); }
function blockedHint(cap){
  if (!childBlocked(cap)) return '';
  return '当前播放器进程无法创建任何子进程（沙箱/权限限制：实测 ffmpeg、cmd 同样立即以退出码 5 结束）→ 请用桌面「启动B站音乐播放器.bat」重新启动播放器后再试；llama-server.exe 与模型文件均正常，无需重装';
}
function exitNote(j, cap){
  var code = (j && j.exited != null) ? j.exited : '?';
  var hint = oneLine((j && j.hint) || '', 150);
  var base = 'llama-server 启动后立即退出（退出码 ' + code + '），本地服务未运行';
  var b = blockedHint(cap);
  if (b) return base + '：' + b + (hint ? ('；也可手动启动：' + hint) : '');
  var log = String((j && j.log) || '');
  return base + (log ? ('；日志：' + log) : '') + (hint ? ('；可手动启动：' + hint) : '');
}

/* ---------------- fetch 包装：把“假成功”的部署响应改成如实失败 ---------------- */
function actNeedsDiag(j){
  try{
    if (j.ok === true && (j.action === 'deploy' || j.action === 'ensure') && j.exited != null &&
        !j.running && !j.ready && !j.already_running) return true;
    if (j.ok === false && j.reason === 'spawn_failed') return true;
  }catch(e){}
  return false;
}
function recNeedsDiag(j){
  try{
    var st = j.started || [];
    for (var i = 0; i < st.length; i++){
      var s = st[i];
      if (s && s.ok && !s.running && !s.already_running && String(s.note || '').indexOf('进程已退出') >= 0) return true;
    }
  }catch(e){}
  return false;
}
function normAct(j, cap){
  if (j.ok === true && j.exited != null && !j.running && !j.ready && !j.already_running){
    var note = exitNote(j, cap);
    j.ok = false; j.reason = 'child_exited'; j.w73 = 1;
    j.note = note; j.error = note;
    if (j.hint) j.manual_required = true;
    return j;
  }
  if (j.ok === false && j.reason === 'spawn_failed'){
    var extra = blockedHint(cap);
    if (extra) j.note = (j.note ? (String(j.note).replace(/[；;。.\s]+$/, '') + '；') : '') + extra;
    return j;
  }
  return j;
}
function normRec(j, cap){
  var st = j.started || [], changed = false, first = '';
  for (var i = 0; i < st.length; i++){
    var s = st[i];
    if (!s || !s.ok || s.running || s.already_running) continue;
    var nt = String(s.note || '');
    if (nt.indexOf('进程已退出') < 0) continue;
    var m = /code=([^）)\s,;]+)/.exec(nt);
    var code = m ? m[1] : '?';
    var note = exitNote({ exited: code, hint: s.hint || '' }, cap);
    s.ok = false; s.reason = 'child_exited'; s.note = note; s.w73 = 1;
    if (!first) first = note;
    changed = true;
  }
  if (!changed) return j;
  var okn = 0, failn = 0, alrn = 0;
  for (var k = 0; k < st.length; k++){
    var x = st[k] || {};
    if (x.ok){ if (x.already_running) alrn++; else okn++; } else failn++;
  }
  var seg = '启动 ' + okn + ' 个模型' + (failn ? ('（失败 ' + failn + '）') : '') + (alrn ? ('，' + alrn + ' 个已在运行（无需重复启动）') : '');
  var n0 = String(j.note || '');
  if (/启动 \d+ 个模型/.test(n0)){
    j.note = n0.replace(/启动 \d+ 个模型(（失败 \d+）)?(，\d+ 个已在运行（无需重复启动）)?/, seg);
  } else {
    j.note = seg + (n0 ? (' · ' + n0) : '');
  }
  if (first) j.note = String(j.note || '') + '；启动失败原因：' + first;
  return j;
}
function rebuild(res, j){
  try{
    return new Response(JSON.stringify(j), {
      status: (res && res.status) || 200,
      statusText: (res && res.statusText) || 'OK',
      headers: { 'Content-Type': 'application/json; charset=utf-8' }
    });
  }catch(e){ return res; }
}
function jsonOf(res){
  try{ return res.clone().json().catch(function(){ return null; }); }catch(e){ return Promise.resolve(null); }
}
function installFetch(){
  if (!window.fetch || window.fetch.__w73Wrap) return;
  var orig = window.fetch;
  var wrapped = function(input, init){
    var url = '', method = 'GET';
    try{
      url = (typeof input === 'string') ? input : String((input && input.url) || '');
      method = String((init && init.method) || (input && input.method) || 'GET').toUpperCase();
    }catch(e){}
    var p = orig.apply(this, arguments);
    try{
      var isAct = /\/api\/ai_ability\/model_action(?:[?#]|$)/.test(url);
      var isRec = !isAct && /\/api\/ai_ability\/deploy_recommended(?:[?#]|$)/.test(url);
      if (method === 'POST' && (isAct || isRec)){
        return p.then(function(res){
          if (!res || res.ok === false) return res;
          return jsonOf(res).then(function(j){
            if (!j || typeof j !== 'object') return res;
            var need = isAct ? actNeedsDiag(j) : recNeedsDiag(j);
            if (!need) return res;
            return probeChild().then(function(cap){
              try{
                if (isAct) normAct(j, cap); else normRec(j, cap);
                return rebuild(res, j);
              }catch(e){ return res; }
            });
          }).catch(function(){ return res; });
        });
      }
    }catch(e){}
    return p;
  };
  wrapped.__w73Wrap = true;
  try{ window.fetch = wrapped; }catch(e){}
}

/* ---------------- 一键本地模型：接管点击后的完整流程 ---------------- */
function providersOf(j){
  var arr = (j && j.providers && j.providers.length) ? j.providers : [];
  var order = (j && j.default_order && j.default_order.length) ? j.default_order : [];
  if (!order.length) return arr.slice();
  var byId = {}, out = [], i;
  for (i = 0; i < arr.length; i++) byId[arr[i].id] = arr[i];
  for (i = 0; i < order.length; i++){ if (byId[order[i]]) out.push(byId[order[i]]); }
  for (i = 0; i < arr.length; i++){ if (order.indexOf(arr[i].id) < 0) out.push(arr[i]); }
  return out;
}
function getCfg(){
  try{
    var d = JSON.parse(localStorage.getItem(LS_KEY) || '{}') || {};
    var en = (d.enabled === undefined) ? true : (d.enabled === '0' || d.enabled === 'false' ? false : !!d.enabled);
    var prov = String(d.provider == null ? '' : d.provider).trim();
    if (prov.toLowerCase() === 'auto' || prov.toLowerCase() === 'default') prov = '';
    return { enabled: en, provider: prov };
  }catch(e){ return { enabled: true, provider: '' }; }
}
function pickLocal(cfg, list){
  var locals = [], i;
  for (i = 0; i < list.length; i++){ if (list[i] && list[i].kind === 'local') locals.push(list[i]); }
  if (!locals.length) return null;
  var pick = null;
  for (i = 0; i < locals.length; i++){ if (locals[i].id === cfg.provider && locals[i].available){ pick = locals[i]; break; } }
  if (!pick){ for (i = 0; i < locals.length; i++){ if (locals[i].id === cfg.provider){ pick = locals[i]; break; } } }
  if (!pick){ for (i = 0; i < locals.length; i++){ if (locals[i].available){ pick = locals[i]; break; } } }
  if (!pick) pick = locals[0];
  return pick;
}
/* 与原 saveCfg 同一份配置：localStorage bm_llm_assist_cfg + 立即 POST /api/ui_prefs(replace:false) + 去抖全量同步 */
function saveCfg(enabled, provider){
  var raw = JSON.stringify({ enabled: !!enabled, provider: String(provider || '') });
  try{ localStorage.setItem(LS_KEY, raw); }catch(e){}
  try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  try{
    var o = {}; o[LS_KEY] = raw;
    var pr = fetch('/api/ui_prefs', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ replace: false, prefs: o }), keepalive: true });
    if (pr && pr.catch) pr.catch(function(){});
  }catch(e){}
  try{ var sw = window.__bmLlmSwitch; if (sw && typeof sw.refresh === 'function') sw.refresh(); }catch(e){}
  return raw;
}

function finishFail(pick, ens, hit){
  busy = false;
  setBtn(false);
  var nm = provShort(pick);
  ens = (ens && typeof ens === 'object') ? ens : {};
  var why = String(ens.note || ens.error || (hit && hit.note) || '本地服务未就绪（等待超时）');
  var hint = oneLine(ens.hint || (hit && hit.start_hint) || '', 150);
  var tail = ens.downloading ? '（模型正在后台下载，完成后可再点一次「⚡ 一键本地模型」）' : '';
  var hintPart = '';
  if (hint && why.indexOf(hint) < 0 && why.indexOf('可手动启动') < 0 && why.indexOf('也可手动启动') < 0){
    hintPart = '；可手动启动：' + hint;
  }
  setNote('bad', '未能启动本地模型（' + nm + '）：' + why + tail + hintPart + '。可点「⚡ 一键本地模型」重试；当前不会伪造成功。');
  syncModule();
}
function poll(pick, ens, deadline){
  var tick = function(){
    var fail = function(){
      if (Date.now() >= deadline){
        busy = false; setBtn(false);
        setNote('bad', '本地模型状态查询失败（/api/lyric/llm_assist/providers 不可用）；可点「⚡ 一键本地模型」重试');
        return;
      }
      setTimeout(tick, 1500);
    };
    try{
      fetch('/api/lyric/llm_assist/providers?probe=1', { cache: 'no-store' })
        .then(function(r){ return r.json(); }).then(function(j){
          var list = providersOf(j), hit = null, i;
          for (i = 0; i < list.length; i++){ if (list[i] && list[i].id === pick.id) hit = list[i]; }
          if (hit && hit.available){
            busy = false; setBtn(false);
            var nm = provShort(hit);
            setNote('ok', '本地模型已就绪：' + nm + ' · 大模型辅助找词已开启（长混剪识曲失败/对齐降级时自动介入）');
            toast('本地模型已就绪：' + nm, 2400);
            syncModule();
            return;
          }
          if (Date.now() >= deadline){ finishFail(pick, ens, hit); return; }
          setTimeout(tick, 1500);
        }).catch(fail);
    }catch(e){ fail(); }
  };
  tick();
}
function afterEnsure(pick, ens, deadline){
  if (!ens || typeof ens !== 'object') ens = { ok: false, error: 'model_action 无响应' };
  if (ens.ok === false){
    if (ens.reason === 'port_busy' || ens.already_running){
      poll(pick, ens, Math.min(deadline, Date.now() + 8000));
      return;
    }
    finishFail(pick, ens, null);
    return;
  }
  if (ens.downloading){
    busy = false; setBtn(false);
    var t = ens.task || {};
    var pct = (t.percent != null) ? ('（' + t.percent + '%）') : '';
    setNote('warn', '已选择 ' + provShort(pick) + ' 并开启辅助找词；模型尚未下载，已开始后台下载' + pct + '。下载完成前无法启动本地服务，完成后请再点「⚡ 一键本地模型」；当前不会伪造成功。');
    syncModule();
    return;
  }
  if (ens.exited != null && !ens.running && !ens.ready && !ens.already_running){
    finishFail(pick, ens, null);
    return;
  }
  var shortDl = (ens.already_running || ens.running || ens.ready || ens.reason === 'port_busy');
  poll(pick, ens, shortDl ? Math.min(deadline, Date.now() + 8000) : deadline);
}
function startFlow(pj){
  var cfg = getCfg();
  var pick = pickLocal(cfg, providersOf(pj));
  if (!pick){
    busy = false; setBtn(false);
    setNote('bad', '没有白名单本地模型可一键开启（/api/lyric/llm_assist/providers 未返回本地模型）；请稍后重试');
    return;
  }
  saveCfg(true, pick.id);
  var nm = provShort(pick);
  if (pick.available){
    busy = false; setBtn(false);
    setNote('ok', '已选择并开启：' + nm + '（本地服务在线）');
    toast('已选择本地模型 ' + nm + ' 并开启大模型辅助找词', 2200);
    syncModule();
    return;
  }
  setBtn(true, BTN_BUSY_TXT);
  setNote('warn', '已选择 ' + nm + ' 并开启辅助找词；本地服务未启动，正在请求启动…（首次加载约 5–30 秒）');
  var deadline = Date.now() + 45000;
  var ens = null;
  try{
    fetch('/api/ai_ability/model_action', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: pick.id, action: 'ensure' })
    }).then(function(r){
      if (!r || r.ok === false) throw new Error('HTTP ' + (r && r.status));
      return r.json();
    }).then(function(o){
      ens = (o && typeof o === 'object') ? o : { ok: false, error: 'model_action 返回格式异常' };
    }).catch(function(e){
      ens = { ok: false, error: '请求启动失败：' + String((e && e.message) || e) };
    }).then(function(){
      try{ afterEnsure(pick, ens, deadline); }
      catch(e2){ busy = false; setBtn(false); setNote('bad', '一键启动处理异常：' + String((e2 && e2.message) || e2).slice(0, 120) + '；可重试'); }
    });
  }catch(e){
    busy = false; setBtn(false);
    setNote('bad', '请求启动失败：' + String((e && e.message) || e).slice(0, 120) + '；可点「⚡ 一键本地模型」重试');
  }
}
function providersFail(){
  busy = false; setBtn(false);
  setNote('bad', '一键启动失败：读取模型列表失败（/api/lyric/llm_assist/providers 不可用）；可稍后重试');
}
function oneKey(){
  if (busy) return;
  var b = document.getElementById('bmLlmOneKey');
  if (b && b.disabled) return;
  busy = true;
  setBtn(true, '⏳ 正在读取模型列表…');
  setNote('warn', '正在读取模型列表并选择本地模型…');
  var flow = function(pj){
    if (!pj || typeof pj !== 'object' || pj.ok === false){ providersFail(); return; }
    try{ startFlow(pj); }
    catch(e){
      busy = false; setBtn(false);
      setNote('bad', '一键启动处理异常：' + String((e && e.message) || e).slice(0, 120) + '；可重试');
    }
  };
  try{
    fetch('/api/lyric/llm_assist/providers', { cache: 'no-store' })
      .then(function(r){ return r.json(); })
      .then(flow)
      .catch(providersFail);
  }catch(e){ providersFail(); }
}

/* 捕获阶段拦截点击（window 捕获先于原 bmLlmSwitchJs 的 document 捕获；阻止其重复执行 oneKeyLocal） */
window.addEventListener('click', function(e){
  try{
    var t = e.target;
    if (!t || !t.closest) return;
    if (!t.closest('#bmLlmOneKey')) return;
    e.preventDefault();
    e.stopPropagation();
    if (e.stopImmediatePropagation) e.stopImmediatePropagation();
    oneKey();
  }catch(err){}
}, true);

installFetch();

window.__w73ModelFix = {
  ver: VER,
  oneKey: oneKey,
  probeChild: probeChild,
  childBlocked: childBlocked,
  exitNote: exitNote,
  provShort: provShort,
  isBusy: function(){ return !!busy; }
};
try{ if (window.__bmLlmSwitch && typeof window.__bmLlmSwitch.refresh === 'function') window.__bmLlmSwitch.refresh(); }catch(e){}
})();
