
/* ===== W48 · AI 能力面板 v2（首屏推荐卡 + 一键部署/测试/应用 + 接入顺序与优先本地 + 三步引导 + 冗余提示折叠）=====
 * 设计要点：
 *  - 追加在 W47 `#bmAiAbilityJs` 之后：不重写 W47，只「原地改数据 + 增量渲染」。
 *  - 组数据：把 `window.__bmAiAbility.group.subs` 由 4 页签精简为 3 页签（rec 推荐与分级 / models 模型接入（本地+在线） / svc 服务与重资源），
 *    S2 内核的 buildShell 直接按新数据渲染（新增 2 个条目 ai-rec / ai-order，共 14 条）；若壳已被先建好，则做 DOM 级兜底重排（fixBuiltDom）。
 *  - 新条目内容由本脚本渲染进自己的 .aiab-body；W47 的 12 个条目照旧由 W47 渲染，互不覆盖。
 *  - 读：GET /api/ai_ability/status（含 recommend / provider_order / control / downloads / notices）。
 *    写：POST /api/ai_ability/deploy_recommended | test_all | prefs{provider_order|prefer_local|apply_recommended|onboarded}。
 *  - 冗余提示折叠：CSS 单行省略 + 点击展开（.aiab2-open）；提示/说明/命令收进 <details>，错误一行显示可展开。
 *  - 无外链、无内联 Key；后端未升级（无 recommend 字段）时显示一行「等待后端」而不是报错。
 */
(function(){
  'use strict';
  if (window.__bmAiPanelV2 && window.__bmAiPanelV2.ver) return;
  var VER = 'aiab-v2.0';
  var A = window.__bmAiAbility;
  if (!A || !A.group || !A.group.subs) return;
  var G = A.group;
  var OLD_ITEMS = (A.items || []).slice();
  var V2_ITEMS = ['ai-rec', 'ai-order'];
  var LS_GUIDE = 'bm_aiab_v2_guide';

  var S = { status: null, at: 0, busy: false, err: '', msg: {}, act: {}, orderEdit: null };
  var errs = [];
  var guide = { done: {}, closed: false };
  var timer = null;

  function $(s, r){ try{ return (r || document).querySelector(s); }catch(e){ return null; } }
  function byId(i){ try{ return document.getElementById(i); }catch(e){ return null; } }
  function err(m){ try{ errs.push(String(m)); if (errs.length > 30) errs.shift(); }catch(e){} }
  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]; }); }
  function num(v, d){ var n = parseFloat(v); return isFinite(n) ? n : (d == null ? 0 : d); }
  function fmtMb(mb){ mb = num(mb, 0); return mb >= 1024 ? ((mb / 1024).toFixed(1) + ' GB') : (Math.round(mb) + ' MB'); }
  function toast(msg){
    try{ if (typeof toastSafe === 'function'){ toastSafe(String(msg), 1900); return; } }catch(e){}
    try{ console.log('[AI能力v2] ' + msg); }catch(e2){}
  }
  function pill(txt, cls){ return '<span class="aiab2-pill' + (cls ? (' ' + cls) : '') + '">' + esc(txt) + '</span>'; }
  function kindLabel(k){ return k === 'local' ? '本地' : (k === 'anon' ? '匿名兜底' : (k === 'online' ? '在线 API' : (k ? String(k) : '模型'))); }

  /* ---------------- 组数据：4 页签 → 3 页签（新增 2 条目） ---------------- */
  var oldMap = {};
  (G.subs || []).forEach(function(s){ (s.secs || []).forEach(function(sec){ (sec.items || []).forEach(function(it){ if (it && it.u) oldMap[it.u] = it; }); }); });
  function pick(u){ return oldMap[u] || { u: u, t: u, h: '', kw: '', st: 'live' }; }
  var NEW_ITEMS = {
    'ai-rec': { u: 'ai-rec', t: '你的电脑 → 推荐模型组合（一键部署 / 一键测试 / 一键应用）',
      h: '按 CPU / 内存 / 显存 / 网络 / 已配 Key 自动选型：每种类型只选 1 个最合适的模型（主找词 LLM / 轻量兜底 / 控制台轻量 / ASR / 向量·重排 / 人声分离）。',
      kw: '推荐 一键部署 一键测试 一键应用 推荐组合 模型 自动 首屏 引导 配置 下载 安装 电脑配置 省token 显存', st: 'live' },
    'ai-order': { u: 'ai-order', t: '大模型接入顺序 · 优先本地模型（省在线费用）',
      h: '上移 / 下移 / 置顶调整歌词找词与对话的模型优先顺序（写 ai_ability_prefs.json 的 provider_order → 覆盖桥接 AUTO_ORDER）；「优先本地模型」= 本地 9B/4B/2B 前置 + 屏蔽付费在线 LLM（DeepSeek/Ling），再点一次恢复。',
      kw: '顺序 优先 本地 在线 屏蔽 费用 DeepSeek Ling 置顶 上移 下移 provider_order 优先本地 模型顺序 降级', st: 'live' }
  };
  function defineGroup(){
    G.t = 'AI 能力';
    G.desc = '推荐方案一键部署 · 接入顺序与优先本地 · 按需自动加载 · 服务与重资源';
    var onlineIt = pick('ai-online');
    try{ onlineIt.t = '在线模型：DeepSeek / Ling / Pollinations 匿名兜底（勾选启用 · 取消屏蔽）'; onlineIt.kw = ((onlineIt.kw || '') + ' 屏蔽 启用 取消 禁用').trim(); }catch(e){}
    G.subs = [
      { id: 'rec', t: '推荐与分级', secs: [
        { id: 'ai-rec-main', t: '推荐方案（一键部署 / 一键测试 / 一键应用）', items: [ NEW_ITEMS['ai-rec'], NEW_ITEMS['ai-order'] ] },
        { id: 'ai-rec-env', t: '电脑画像与性能预算', items: [ pick('ai-hw'), pick('ai-budget') ] },
        { id: 'ai-rec-gw', t: '自动分级（网关链 · ASR 路由 · 场景方案）', items: [ pick('ai-gw'), pick('ai-asr-route'), pick('ai-plan') ] }
      ] },
      { id: 'models', t: '模型接入（本地+在线）', secs: [
        { id: 'ai-local-01', t: '本地大模型（打勾接入 / 状态 / 一键部署卸载 / 测试）', items: [ pick('ai-local') ] },
        { id: 'ai-online-01', t: '在线大模型（勾选启用 / 取消屏蔽）', items: [ onlineIt ] },
        { id: 'ai-online-02', t: '标准 OpenAI 兼容 API 接入', items: [ pick('ai-custom') ] }
      ] },
      { id: 'svc', t: '服务与重资源', secs: [
        { id: 'ai-svc-asr', t: '语音识别（ASR）模型偏好', items: [ pick('ai-asr') ] },
        { id: 'ai-svc-heavy', t: '重资源功能开关', items: [ pick('ai-stem'), pick('ai-llm-assist') ] },
        { id: 'ai-svc-bench', t: '首次使用可选性能评测', items: [ pick('ai-bench') ] }
      ] }
    ];
  }

  /* ---------------- 引导状态（localStorage；服务端另记 onboarded） ---------------- */
  function loadGuide(){
    try{
      var raw = localStorage.getItem(LS_GUIDE);
      var d = raw ? JSON.parse(raw) : null;
      if (d && typeof d === 'object'){
        guide.done = (d.done && typeof d.done === 'object') ? d.done : {};
        guide.closed = !!d.closed;
      }
    }catch(e){}
  }
  function saveGuide(){ try{ localStorage.setItem(LS_GUIDE, JSON.stringify({ done: guide.done || {}, closed: !!guide.closed })); }catch(e){} }
  function hasDone(){ for (var k in (guide.done || {})){ if (Object.prototype.hasOwnProperty.call(guide.done, k) && guide.done[k]) return true; } return false; }
  function isFirstRun(){ var ctl = (S.status && S.status.control) || {}; return ctl.first_run === true; }
  function guideVisible(){
    if (guide.closed) return false;
    var ctl = (S.status && S.status.control) || {};
    if (ctl.onboarded === true && !hasDone()) return false;
    return true;
  }
  function markStep(n){ if (!n) return; guide.done = guide.done || {}; guide.done[n] = true; saveGuide(); ensureGuide(); }

  /* ---------------- 壳：DOM 级兜底重排 / 新条目挂载 / 引导条 / 区块小注 ---------------- */
  function fixBuiltDom(){
    var root = byId('bmS2Root'); if (!root) return false;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane) return false;
    if (pane.querySelector('[data-bm-s2-subpane="rec"]')) return true;
    try{
      var subO = pane.querySelector('[data-bm-s2-subpane="ov"]');
      var subL = pane.querySelector('[data-bm-s2-subpane="local"]');
      var subOn = pane.querySelector('[data-bm-s2-subpane="online"]');
      if (!subO || !subL || !subOn) return false;
      subO.setAttribute('data-bm-s2-subpane', 'rec');
      var tabO = pane.querySelector('[data-bm-s2-subtab="ov"]');
      if (tabO){ tabO.setAttribute('data-bm-s2-subtab', 'rec'); tabO.textContent = '推荐与分级'; }
      var tabL = pane.querySelector('[data-bm-s2-subtab="local"]'); if (tabL) tabL.textContent = '模型接入（本地+在线）';
      var tabOn = pane.querySelector('[data-bm-s2-subtab="online"]'); if (tabOn && tabOn.parentNode) tabOn.parentNode.removeChild(tabOn);
      Array.prototype.slice.call(subOn.querySelectorAll('.bmS2-sec')).forEach(function(sec){ subL.appendChild(sec); });
      if (subOn.parentNode) subOn.parentNode.removeChild(subOn);
      var itemsWrap = subO.querySelector('.bmS2-items');
      if (itemsWrap){
        for (var i = V2_ITEMS.length - 1; i >= 0; i--){
          var u = V2_ITEMS[i];
          var el = document.createElement('div');
          el.className = 'bmS2-item';
          el.setAttribute('data-bm-s2-uid', u);
          el.setAttribute('data-bm-s2-sec', 'ai-rec-main');
          el.innerHTML = '<div class="bmS2-it-h"><span class="bmS2-it-t">' + esc(NEW_ITEMS[u].t) + '</span><span class="bmS2-badge b-live">真实控件</span></div><div class="bmS2-it-hint">' + esc(NEW_ITEMS[u].h) + '</div>';
          itemsWrap.insertBefore(el, itemsWrap.firstChild);
        }
      }
      return true;
    }catch(e){ err('fixDom:' + (e && e.message || e)); return false; }
  }
  function hydrateV2(){
    var root = byId('bmS2Root'); if (!root) return;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane) return;
    V2_ITEMS.forEach(function(u){
      var el = pane.querySelector('.bmS2-item[data-bm-s2-uid="' + u + '"]'); if (!el) return;
      if (!el.querySelector('.aiab-body')){
        var b = document.createElement('div');
        b.className = 'aiab-body';
        b.setAttribute('data-aiab-item', u);
        el.appendChild(b);
      }
      el.setAttribute('data-aiab', '1');
    });
  }
  function htmlGuide(){
    var d = guide.done || {};
    var steps = [
      ['1', '看推荐方案 · 决定本地或在线 API'],
      ['2', '一键部署推荐组合（或配置在线 Key）'],
      ['3', '运行一键测试确认可用']
    ];
    var h = '<div class="aiab2-guide" id="aiab2Guide">';
    h += '<div class="aiab2-guide-h"><b>三步完成 AI 配置</b><span class="aiab2-guide-sub">' + (isFirstRun() ? '首次使用引导 · ' : '') + '点步骤可打勾 · 可随时关闭</span>'
      + '<button type="button" class="aiab2-x" data-aiab2="guide-close">不再提示</button></div>';
    h += '<div class="aiab2-steps">';
    steps.forEach(function(s){
      h += '<button type="button" class="aiab2-step' + (d[s[0]] ? ' done' : '') + '" data-aiab2="guide-step" data-step="' + s[0] + '"><i>' + s[0] + '</i><span>' + esc(s[1]) + '</span></button>';
    });
    h += '</div><div class="aiab2-guide-acts">'
      + '<button type="button" class="aiab2-btn" data-aiab2="goto" data-goto="local">⚡ 一键配置本地模型</button>'
      + '<button type="button" class="aiab2-btn" data-aiab2="goto" data-goto="online">🔑 配置在线 API</button>'
      + '</div></div>';
    return h;
  }
  function ensureGuide(){
    var root = byId('bmS2Root'); if (!root) return;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane) return;
    var g = byId('aiab2Guide');
    if (!guideVisible()){
      if (g && g.parentNode) g.parentNode.removeChild(g);
      return;
    }
    var h = htmlGuide();
    if (!g){
      var st = pane.querySelector('.bmS2-subtabs');
      if (st && st.insertAdjacentHTML) st.insertAdjacentHTML('afterend', h);
      else if (pane.insertAdjacentHTML) pane.insertAdjacentHTML('afterbegin', h);
      g = byId('aiab2Guide');
      if (g) g.__h = h;
    } else if (g.__h !== h){
      try{ g.outerHTML = h; }catch(e){}
      var g2 = byId('aiab2Guide');
      if (g2) g2.__h = h;
    }
  }
  function ensureSechints(){
    var root = byId('bmS2Root'); if (!root) return;
    var map = {
      'ai-online-01': '勾选 = 启用接入；取消 = 屏蔽（不影响其它在线模型）。DeepSeek / Ling 为付费在线 —— 想省费用可开启「优先本地模型」一次性屏蔽。',
      'ai-local-01': '勾选 = 允许接入歌词找词/选句；未启动的本地模型会在需要时自动加载（auto_start_local）。'
    };
    Object.keys(map).forEach(function(sec){
      var hd = root.querySelector('[data-bm-s2-pane="ai"] [data-bm-s2-sec="' + sec + '"] .bmS2-sech');
      if (!hd || hd.querySelector('.aiab2-sechint')) return;
      var sp = document.createElement('span');
      sp.className = 'aiab2-sechint';
      sp.textContent = map[sec];
      hd.appendChild(sp);
    });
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
  function refresh(force){
    if (S.busy) return Promise.resolve(S.status);
    if (!force && S.status && S.status.ok !== false && (Date.now() - S.at) < 12000) return Promise.resolve(S.status);
    S.busy = true;
    return getJson('/api/ai_ability/status').then(function(j){
      S.busy = false;
      if (j && j.ok){ S.status = j; S.at = Date.now(); S.err = ''; }
      else {
        S.err = '状态读取失败：' + ((j && (j.error || j.gateway_error)) || '后端返回 ok=false');
        if (!S.status || S.status.ok !== false) S.status = { ok: false, error: S.err };
      }
      draw();
      return S.status;
    }).catch(function(e){
      S.busy = false;
      S.err = 'AI 能力后端不可达：' + (e && e.message || e);
      S.status = { ok: false, error: S.err };
      draw();
      return null;
    });
  }

  /* ---------------- 纯渲染：状态 → HTML（可用 node 直接测） ---------------- */
  function renderMsgLines(arr){
    if (!arr || !arr.length) return '';
    var h = '<div class="aiab2-res">';
    arr.forEach(function(x){
      if (!x) return;
      var c = String(x.c || ''), t = String(x.t == null ? '' : x.t);
      h += '<div class="ln' + (c ? (' ' + c) : '') + '">' + esc(t) + '</div>';
    });
    return h + '</div>';
  }
  function slotRow(name, sub, t, dlMap){
    if (!t || !t.id) return '<div class="aiab2-slot"><span class="aiab2-slot-name">' + esc(name) + '</span>' + pill('本档不需要', 'mute') + '</div>';
    var stt;
    if (t.exists) stt = pill('已就绪', 'ok');
    else if (dlMap && dlMap[t.id] && dlMap[t.id].downloadable) stt = pill('需下载 ' + fmtMb(t.size_mb) + '（可自动）', 'warn');
    else stt = pill('缺文件 ' + fmtMb(t.size_mb) + '（需手动）', 'bad');
    return '<div class="aiab2-slot"><span class="aiab2-slot-name">' + esc(name) + '</span><b>' + esc(t.label || t.id) + '</b>' + stt
      + pill(':' + (t.port || '—'), 'mute')
      + '<span class="aiab2-why">' + esc(sub + ' · ' + (t.reason || '')) + '</span></div>';
  }
  function downloadsHtml(st){
    var d = (st && st.downloads) || {}, tasks = d.tasks || [];
    if (!tasks.length) return '';
    var h = '<div class="aiab2-slots">';
    tasks.slice(0, 4).forEach(function(t){
      var stt = String(t.status || ''), cls = '';
      var txt = '';
      if (stt === 'done'){ cls = 'ok'; txt = '已完成'; }
      else if (stt === 'error'){ cls = 'bad'; txt = '失败：' + (t.error || ''); }
      else if (stt === 'interrupted'){ cls = 'warn'; txt = '被服务重启中断 → 重新点「一键部署」'; }
      else { cls = 'warn'; txt = '下载中 ' + (t.percent || 0) + '%（' + fmtMb((t.bytes_done || 0) / 1048576) + ' / ' + fmtMb((t.bytes_total || 0) / 1048576) + '）'; }
      h += '<div class="aiab2-slot"><span class="aiab2-slot-name">下载</span><b>' + esc(t.file || t.id) + '</b>' + pill(txt, cls) + '</div>';
    });
    return h + '</div>';
  }
  function htmlRec(st){
    if (!st) return '<div class="aiab-note aiab-mut">正在读取推荐数据…</div>';
    if (st.ok === false) return '<div class="aiab-note aiab-warn">' + esc(st.error || S.err || '后端不可达') + '</div>';
    var rec = st.recommend || null, ctl = st.control || {}, busyAct = S.act || {};
    var h = '<div class="aiab2-rec">';
    if (!rec || rec.ok === false || !rec.recommended){
      h += '<div class="aiab2-rec-hd"><span class="aiab2-k">推荐</span><b class="aiab2-tier">等待后端</b></div>';
      h += '<div class="aiab2-sum">' + esc((rec && rec.error) || '后端未返回 recommend（需把 ai_ability_api.py 更新为 aiab-2.0 并重启服务）') + '</div>';
      h += renderMsgLines(S.msg['__rec']);
      h += '</div>';
      return h;
    }
    var rr = rec.recommended || {}, basis = rec.basis || {};
    var dlMap = {};
    (rec.missing_downloads || []).forEach(function(m){ if (m && m.id) dlMap[m.id] = m; });
    var md = rec.missing_downloads || [];
    // 头部：画像 + 状态
    h += '<div class="aiab2-rec-hd"><span class="aiab2-k">你的电脑</span><b class="aiab2-tier">' + esc(rec.tier_label || rec.tier || '') + '</b>'
      + pill(ctl.prefer_local ? '优先本地：已开启' : '优先本地：未开启', ctl.prefer_local ? 'ok' : 'mute')
      + pill(ctl.auto_start_local === false ? '按需自动加载：关' : '按需自动加载：开', ctl.auto_start_local === false ? 'warn' : 'ok')
      + pill(ctl.prefer_local ? '付费在线已屏蔽' : '在线仅作兜底', ctl.prefer_local ? 'ok' : 'mute')
      + '</div>';
    h += '<div class="aiab2-sum">' + esc(rec.summary || '') + '</div>';
    // 每类型只选 1 个
    h += '<div class="aiab2-slots">'
      + slotRow('主找词 LLM', '歌词找词 / 选句 / 填词', rr.llm, dlMap)
      + slotRow('轻量兜底', '批量 / 低负载时', rr.llm_mini, dlMap)
      + slotRow('控制台', 'AI 控制台 / 管软件（省 token）', rr.control, dlMap);
    var asr = rr.asr || {};
    h += '<div class="aiab2-slot"><span class="aiab2-slot-name">语音识别 ASR</span><b>' + esc(asr.label || '—') + '</b>'
      + (asr.id ? pill(asr.installed ? '已部署' : '未部署', asr.installed ? 'ok' : 'bad') : pill('无', 'warn'))
      + '<span class="aiab2-why">' + esc(asr.reason || '') + '</span></div>';
    var emb = rr.embed || {}, rrk = rr.rerank || {}, sep = rr.stem_sep || {};
    h += '<div class="aiab2-slot"><span class="aiab2-slot-name">可选 / 重资源</span>'
      + pill('向量 ' + (emb.present ? '已在本机' : '未装') + '（预留）', 'mute')
      + pill('重排 ' + (rrk.present ? '已在本机' : '未装') + '（预留）', 'mute')
      + pill('人声分离 ' + (sep.exists ? (sep.recommended_enabled ? '建议开' : '建议关') : '未找到 Kim_Vocal_2'), sep.exists ? (sep.recommended_enabled ? 'ok' : 'warn') : 'mute')
      + '<span class="aiab2-why">' + esc('向量/重排已在本机但未接入网关（可选预留，不参与一键部署）。' + (rec.role_note || '')) + '</span></div>';
    h += '</div>';
    // 三个大按钮
    h += '<div class="aiab2-bigbtns">'
      + '<button type="button" class="aiab2-big primary' + (busyAct.deploy ? ' busy' : '') + '" data-aiab2="deploy"' + (busyAct.deploy ? ' disabled' : '') + '>' + (busyAct.deploy ? '正在部署…' : '⚡ 一键部署推荐组合') + '</button>'
      + '<button type="button" class="aiab2-big' + (busyAct.test ? ' busy' : '') + '" data-aiab2="test"' + (busyAct.test ? ' disabled' : '') + '>' + (busyAct.test ? '正在测试…' : '▶ 一键测试') + '</button>'
      + '<button type="button" class="aiab2-big' + (busyAct.apply ? ' busy' : '') + '" data-aiab2="apply"' + (busyAct.apply ? ' disabled' : '') + '>' + (busyAct.apply ? '正在应用…' : '✓ 一键应用推荐配置') + '</button>'
      + '</div>';
    // 结果（一行一条；失败/提示可点开）
    h += renderMsgLines(S.msg['__rec']);
    // 下载进度
    h += downloadsHtml(st);
    // 折叠：提示与判定依据
    var notices = st.notices || [];
    h += '<details class="aiab2-fold"><summary>ⓘ 提示（' + notices.length + ' 条）' + (md.length ? (' · 需补模型 ' + md.length + ' 个') : '') + ' · 判定依据</summary>';
    notices.forEach(function(n){ h += '<div class="ln">· ' + esc(n) + '</div>'; });
    (rec.warnings || []).forEach(function(w){ h += '<div class="ln">· [注意] ' + esc(w) + '</div>'; });
    h += '<div class="ln">· 判定依据：tier=' + esc(rec.tier || '') + ' · CPU ' + esc(basis.cpu_logical || '?') + ' 线程 · 内存 ' + esc(basis.ram_gb || '?') + 'GB · 显存 ' + esc(basis.vram_gb || 0) + 'GB（空闲 ' + esc(basis.vram_free_gb || 0) + 'GB）· 网络 ' + esc(String(basis.network_online)) + ' · 在线 Key：' + ((rec.online && rec.online.has_online_key) ? '有' : '无') + '</div>';
    h += '</details>';
    if (md.length){
      h += '<details class="aiab2-fold"><summary>⬇ 需补模型 / 手动下载命令（' + md.length + '）</summary>';
      md.forEach(function(m){
        h += '<div class="ln' + (m.downloadable ? '' : ' warn') + '">· ' + esc(m.label || m.id) + '（' + esc(fmtMb(m.size_mb)) + '）'
          + (m.downloadable ? '：一键部署会后台下载（已登记校验过的源）' : '：本机无已验证下载源 → 请手动放置')
          + '<br><code>' + esc(m.hint || '') + '</code></div>';
      });
      h += '</details>';
    }
    h += '</div>';
    return h;
  }

  function provMap(st){
    var m = {};
    ((st && st.bridge && st.bridge.providers) || []).forEach(function(p){ if (p && p.id) m[p.id] = p; });
    return m;
  }
  function localMap(st){
    var m = {};
    ((st && st.local_models) || []).forEach(function(x){ if (x && x.pid) m[x.pid] = x; });
    return m;
  }
  function currentOrder(){
    if (S.orderEdit && S.orderEdit.length) return S.orderEdit.slice();
    var st = S.status || {}, po = st.provider_order || {};
    return (po.effective || po.default || []).slice();
  }
  function htmlOrder(st){
    if (!st) return '<div class="aiab-note aiab-mut">正在读取接入顺序…</div>';
    if (st.ok === false) return '<div class="aiab-note aiab-warn">' + esc(st.error || S.err || '后端不可达') + '</div>';
    var po = st.provider_order || {}, ctl = st.control || {}, pm = provMap(st), lm = localMap(st);
    var order = (S.orderEdit && S.orderEdit.length) ? S.orderEdit.slice() : (po.effective || po.default || []).slice();
    var prefer = !!ctl.prefer_local;
    var h = '<div class="aiab2-rec">';
    h += '<div class="aiab2-prefrow' + (prefer ? ' on' : '') + '"><div style="flex:1 1 auto;min-width:0">'
      + '<b>优先本地模型（省在线费用）</b>'
      + '<div class="aiab2-sub">' + (prefer
          ? '已开启：本地 9B/4B/2B 排最前 + 付费在线 LLM（DeepSeek / Ling）已屏蔽用于歌词找词；再点一次恢复原顺序与原在线启用状态。'
          : '未开启：当前按下方顺序选型，本地不可用时会走在线模型（DeepSeek / Ling 可能产生 token 费用）。点右侧开关一键切到本地优先并屏蔽付费在线。')
      + '</div></div>'
      + '<button type="button" class="aiab2-switch' + (prefer ? ' on' : '') + '" role="switch" aria-checked="' + (prefer ? 'true' : 'false') + '" data-aiab2="preferlocal"' + (S.act.prefer ? ' disabled' : '') + '><span class="dot"></span><span>' + (prefer ? '已开启' : '未开启') + '</span></button></div>';
    if (!order.length){
      h += '<div class="aiab-note aiab-mut">暂无接入顺序（等待桥接 providers）。</div>';
    }
    h += '<div class="aiab2-ordlist">';
    order.forEach(function(id, i){
      var p = pm[id] || {}, l = lm[id] || {};
      var kind = p.kind || (l.pid ? 'local' : '');
      var enabled = (p.enabled !== undefined) ? !!p.enabled : !!l.enabled;
      var avail = !!p.available;
      var isAnon = (kind === 'anon'), isLocal = (kind === 'local');
      var statusPill;
      if (isLocal) statusPill = l.port_up ? pill('运行中', 'ok') : (enabled ? pill('未加载（需要时自动加载）', 'warn') : pill('已停用', 'mute'));
      else if (isAnon) statusPill = enabled ? pill('可用（兜底）', 'ok') : pill('已停用', 'mute');
      else statusPill = !enabled ? pill('已屏蔽', 'mute') : (avail ? pill('可用', 'ok') : pill('不可用（缺 Key/离线）', 'bad'));
      h += '<div class="aiab2-ord" data-oid="' + esc(id) + '">'
        + '<span class="aiab2-ord-n">' + (i + 1) + '</span>'
        + '<span class="aiab2-ord-name">' + esc(p.label || l.label || id) + '</span>'
        + pill(kindLabel(kind), 'mute')
        + (enabled ? pill('已启用', 'ok') : pill('未启用（跳过）', 'mute'))
        + statusPill
        + '<span class="aiab2-ord-acts">'
        + '<button type="button" title="置顶" data-aiab2="ord-top" data-oid="' + esc(id) + '"' + (i === 0 ? ' disabled' : '') + '>⤒</button>'
        + '<button type="button" title="上移" data-aiab2="ord-up" data-oid="' + esc(id) + '"' + (i === 0 ? ' disabled' : '') + '>↑</button>'
        + '<button type="button" title="下移" data-aiab2="ord-down" data-oid="' + esc(id) + '"' + (i >= order.length - 1 ? ' disabled' : '') + '>↓</button>'
        + '</span></div>';
    });
    h += '</div>';
    h += '<div class="aiab2-ordfoot"><button type="button" class="aiab2-btn" data-aiab2="order-reset"' + (S.act.order ? ' disabled' : '') + '>恢复默认顺序</button>'
      + '<span class="aiab2-sub">来源：' + esc(po.source || '默认') + ' · 改动立即生效（写 ai_ability_prefs.json 的 provider_order → 覆盖桥接 AUTO_ORDER；未启用的模型自动跳过）</span></div>';
    h += renderMsgLines(S.msg['__order']);
    h += '</div>';
    return h;
  }

  /* ---------------- 渲染到 DOM ---------------- */
  function draw(){
    var root = byId('bmS2Root'); if (!root) return;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane) return;
    if (!pane.querySelector('.bmS2-item[data-bm-s2-uid="ai-rec"]')) return;
    ensureGuide();
    ensureSechints();
    V2_ITEMS.forEach(function(u){
      var body = pane.querySelector('.bmS2-item[data-bm-s2-uid="' + u + '"] .aiab-body');
      if (!body) return;
      var h = '';
      try{ h = (u === 'ai-rec') ? htmlRec(S.status) : htmlOrder(S.status); }
      catch(e){ err('draw:' + u + ':' + (e && e.message || e)); return; }
      if (body.__sig !== h){ body.innerHTML = h; body.__sig = h; }
    });
  }

  /* ---------------- 动作 ---------------- */
  function actDeploy(){
    if (S.act.deploy) return;
    S.act.deploy = true;
    S.msg['__rec'] = [{ c: 'mut', t: '正在部署推荐组合：已下载的跳过；缺失且在白名单的 → 后台下载；其余给手动引导…' }];
    draw();
    postJson('/api/ai_ability/deploy_recommended', {}).then(function(j){
      S.act.deploy = false;
      var lines = [];
      if (!j || j.ok === false){
        S.msg['__rec'] = [{ c: 'bad', t: '部署失败：' + ((j && (j.error || j.note)) || '无响应') }];
        draw();
        return;
      }
      (j.started || []).forEach(function(s){
        lines.push({ c: s.ok ? 'ok' : 'bad', t: (s.ok ? '✓ 已启动 ' : '✗ 启动失败 ') + (s.label || s.id) + '：' + (s.ok ? ('端口 ' + s.port + ' · ' + (s.note || '已启动')) : ((s.reason || '') + ' · ' + (s.note || '') + (s.hint ? ' · 引导命令见下方/「模型接入」可复制' : ''))) });
      });
      (j.skipped || []).forEach(function(s){ lines.push({ c: 'mut', t: '· ' + (s.label || s.id) + '：' + (s.note || '已就绪') }); });
      (j.downloads || []).forEach(function(d){ lines.push({ c: 'warn', t: '⬇ 后台下载已启动：' + (d.label || d.id) + '（' + ((d.task && d.task.file) || '') + '，进度随时间刷新）' }); });
      (j.manual || []).forEach(function(m){ lines.push({ c: 'warn', t: '! 需手动处理：' + (m.label || m.id) + ' — ' + (m.reason || '') + '；命令见下方「需补模型」折叠区' }); });
      (j.warnings || []).forEach(function(w){ lines.push({ c: 'warn', t: '! ' + w }); });
      lines.push({ c: 'ok', t: '✓ ' + (j.note || '已处理') });
      S.msg['__rec'] = lines;
      markStep('2');
      S.at = 0; S.orderEdit = null;
      refresh(true).then(function(){ draw(); });
    });
  }
  function actTest(){
    if (S.act.test) return;
    S.act.test = true;
    S.msg['__rec'] = [{ c: 'mut', t: '正在运行一键测试（只读探测，不 chat / 不烧 token）…' }];
    draw();
    postJson('/api/ai_ability/test_all', {}).then(function(j){
      S.act.test = false;
      var lines = [];
      if (!j || j.ok === undefined){
        S.msg['__rec'] = [{ c: 'bad', t: '测试失败：' + ((j && (j.error || j.note)) || '无响应') }];
        draw();
        return;
      }
      (j.checks || []).forEach(function(c){
        var mark = c.level === 'ok' ? '✓' : (c.level === 'warn' ? '·' : '✗');
        lines.push({ c: c.level === 'ok' ? 'ok' : (c.level === 'warn' ? 'mut' : 'bad'), t: mark + ' [' + (c.kind || '') + '] ' + (c.label || c.id) + '：' + (c.note || '') });
      });
      var sm = j.summary || {};
      lines.push({ c: (sm.fail ? 'warn' : 'ok'), t: (j.note || ('测试完成：' + (sm.pass || 0) + ' 通过 / ' + (sm.warn || 0) + ' 提示 / ' + (sm.fail || 0) + ' 失败')) });
      S.msg['__rec'] = lines;
      markStep('3');
      S.at = 0;
      refresh(true).then(function(){ draw(); });
    });
  }
  function actApply(){
    if (S.act.apply) return;
    S.act.apply = true;
    S.msg['__rec'] = [{ c: 'mut', t: '正在应用推荐配置（启用推荐模型 + 写入顺序 / ASR / 人声分离）…' }];
    draw();
    postJson('/api/ai_ability/prefs', { apply_recommended: true }).then(function(j){
      S.act.apply = false;
      if (j && j.ok){
        var ap = j.applied || {};
        S.msg['__rec'] = [
          { c: 'ok', t: '✓ 已应用推荐配置：启用本地 ' + ((ap.enabled_local_providers || []).join(' / ') || '（无）') + '；顺序已写入 provider_order' },
          { c: 'mut', t: 'ASR 偏好 → ' + (ap.asr_prefer || 'auto') + ' · 人声分离 → ' + (ap.stem_sep_enabled ? '开' : '关') + ' · 优先本地 → ' + (ap.prefer_local ? '开（付费在线已屏蔽）' : '关') }
        ];
        toast('已应用推荐配置');
        if (S.status && j.prefs) S.status.prefs = j.prefs;
        S.at = 0; S.orderEdit = null;
        refresh(true).then(function(){ draw(); });
      } else {
        S.msg['__rec'] = [{ c: 'bad', t: '应用失败：' + ((j && j.error) || '未知错误') }];
        draw();
      }
    });
  }
  function actPreferLocal(){
    var cur = !!(S.status && S.status.control && S.status.control.prefer_local);
    if (S.act.prefer) return;
    S.act.prefer = true;
    S.act.order = false;
    draw();
    postJson('/api/ai_ability/prefs', { prefer_local: !cur }).then(function(j){
      S.act.prefer = false;
      if (j && j.ok){
        toast(!cur ? '已开启：优先本地 + 屏蔽付费在线 LLM' : '已关闭：恢复原顺序与在线启用');
        if (S.status && j.prefs) S.status.prefs = j.prefs;
        S.at = 0; S.orderEdit = null;
        refresh(true).then(function(){ draw(); });
      } else {
        toast('切换失败：' + ((j && j.error) || '未知错误'));
        draw();
      }
    });
  }
  function moveOrder(id, mode){
    var order = currentOrder();
    var i = order.indexOf(id);
    if (i < 0) return;
    var j = i;
    if (mode === 'top') j = 0;
    else if (mode === 'up') j = i - 1;
    else if (mode === 'down') j = i + 1;
    if (j < 0 || j >= order.length || j === i) return;
    order.splice(i, 1);
    order.splice(j, 0, id);
    S.orderEdit = order;
    S.act.order = true;
    S.msg['__order'] = [{ c: 'mut', t: '正在保存顺序…' }];
    draw();
    postJson('/api/ai_ability/prefs', { provider_order: order }).then(function(r){
      S.act.order = false;
      if (r && r.ok){
        S.msg['__order'] = [{ c: 'ok', t: '✓ 已保存顺序（立即生效：桥接按 provider_order 选型）' }];
        if (S.status && r.prefs) S.status.prefs = r.prefs;
        S.at = 0; S.orderEdit = null;
        refresh(true).then(function(){ draw(); setTimeout(function(){ S.msg['__order'] = []; try{ draw(); }catch(e){} }, 1600); });
      } else {
        S.orderEdit = null;
        S.msg['__order'] = [{ c: 'bad', t: '✗ 保存失败：' + ((r && r.error) || '未知错误') }];
        draw();
      }
    });
  }
  function resetOrder(){
    if (S.act.order) return;
    S.act.order = true;
    S.msg['__order'] = [{ c: 'mut', t: '正在恢复默认顺序…' }];
    draw();
    postJson('/api/ai_ability/prefs', { provider_order: null }).then(function(j){
      S.act.order = false;
      if (j && j.ok){
        S.msg['__order'] = [{ c: 'ok', t: '✓ 已恢复默认顺序（桥接 AUTO_ORDER）' }];
        S.orderEdit = null; S.at = 0;
        refresh(true).then(function(){ draw(); setTimeout(function(){ S.msg['__order'] = []; try{ draw(); }catch(e){} }, 1600); });
      } else {
        S.msg['__order'] = [{ c: 'bad', t: '✗ 恢复失败：' + ((j && j.error) || '未知错误') }];
        draw();
      }
    });
  }
  function closeGuide(){
    guide.closed = true;
    saveGuide();
    ensureGuide();
    postJson('/api/ai_ability/prefs', { onboarded: true }).then(function(j){
      if (j && j.ok && S.status && S.status.control) S.status.control.onboarded = true;
    });
  }
  function toggleStep(n){ if (!n) return; if (guide.done && guide.done[n]) delete guide.done[n]; else markStep(n); }
  function scrollToItem(uid){
    setTimeout(function(){
      try{
        var el = document.querySelector('#bmS2Root .bmS2-item[data-bm-s2-uid="' + uid + '"]');
        if (el && el.scrollIntoView){ try{ el.scrollIntoView({ block: 'center' }); }catch(e){} }
        if (el){ el.classList.add('bmS2-flash'); setTimeout(function(){ try{ el.classList.remove('bmS2-flash'); }catch(e){} }, 1300); }
      }catch(e){}
    }, 40);
  }
  function goto(where){
    try{
      var api = window.__bmS2;
      if (where === 'online'){ if (api && api.setSub) api.setSub('models'); scrollToItem('ai-online'); }
      else if (where === 'local'){ if (api && api.setSub) api.setSub('models'); scrollToItem('ai-local'); }
      else { if (api && api.setSub) api.setSub('rec'); scrollToItem('ai-rec'); }
    }catch(e){}
  }

  /* ---------------- 事件 ---------------- */
  function onClick(e){
    var t = e.target; if (!t || !t.closest) return;
    var b;
    try{
      if ((b = t.closest('[data-aiab2]'))){
        var act = b.getAttribute('data-aiab2');
        if (act === 'deploy'){ e.preventDefault(); actDeploy(); return; }
        if (act === 'test'){ e.preventDefault(); actTest(); return; }
        if (act === 'apply'){ e.preventDefault(); actApply(); return; }
        if (act === 'preferlocal'){ e.preventDefault(); actPreferLocal(); return; }
        if (act === 'ord-top' || act === 'ord-up' || act === 'ord-down'){ e.preventDefault(); moveOrder(b.getAttribute('data-oid'), act === 'ord-top' ? 'top' : (act === 'ord-up' ? 'up' : 'down')); return; }
        if (act === 'order-reset'){ e.preventDefault(); resetOrder(); return; }
        if (act === 'guide-close'){ e.preventDefault(); closeGuide(); return; }
        if (act === 'guide-step'){ e.preventDefault(); toggleStep(b.getAttribute('data-step')); return; }
        if (act === 'goto'){ e.preventDefault(); goto(b.getAttribute('data-goto')); return; }
        return;
      }
      if (t.closest('button, input, select, textarea, a, label')) return;
      var host = t.closest('#bmS2Root [data-bm-s2-pane="ai"]'); if (!host) return;
      var cl = t.closest('.bmS2-it-hint, .aiab-mut, .aiab-note.aiab-warn, .aiab-msg');
      if (cl) cl.classList.toggle('aiab2-open');
    }catch(ex){ err('click:' + (ex && ex.message || ex)); }
  }

  /* ---------------- 主循环 / 钩子 ---------------- */
  function tick(){
    try{
      var api = window.__bmS2; if (!api || !api.state) return;
      var st = api.state(); if (!st.open) return;
      var root = byId('bmS2Root'); if (!root) return;
      fixBuiltDom();
      hydrateV2();
      if (st.group === 'ai'){
        var need = !S.status || (S.status && S.status.ok === false) || (Date.now() - S.at) > 12000;
        if (need && !S.busy) refresh(false); else draw();
      }
    }catch(e){ err('tick:' + (e && e.message || e)); }
  }
  function hookS2(){
    var api = window.__bmS2; if (!api || api.__aiab2Hooked) return;
    try{ api.__aiab2Hooked = true; }catch(e){}
    ['open', 'setGroup', 'setSub', 'refresh'].forEach(function(fn){
      var o = api[fn]; if (typeof o !== 'function') return;
      api[fn] = function(){
        var r = o.apply(this, arguments);
        try{ setTimeout(tick, 30); }catch(e){}
        return r;
      };
    });
  }

  function boot(){
    try{ loadGuide(); }catch(e){}
    try{ defineGroup(); }catch(e){ err('define:' + (e && e.message || e)); }
    if (typeof document === 'undefined' || !document.addEventListener) return;
    try{ hookS2(); }catch(e){}
    document.addEventListener('click', onClick, false);
    if (!timer && typeof setInterval === 'function') timer = setInterval(tick, 900);
    try{ fixBuiltDom(); }catch(e){}
    try{ tick(); }catch(e){}
  }
  boot();

  window.__bmAiPanelV2 = {
    ver: VER,
    groupId: 'ai',
    items: V2_ITEMS.concat(OLD_ITEMS),
    htmlRec: function(st){ return htmlRec(st || S.status); },
    htmlOrder: function(st){ return htmlOrder(st || S.status); },
    state: function(){
      var root = byId('bmS2Root');
      var pane = root ? root.querySelector('[data-bm-s2-pane="ai"]') : null;
      return {
        ver: VER,
        hasGroup: !!(G && G.subs && G.subs.length === 3),
        subs: ((G && G.subs) || []).map(function(s){ return s ? s.id : ''; }),
        itemsCount: ((G && G.subs) || []).reduce(function(n, s){ return n + ((s.secs || []).reduce(function(m, sec){ return m + (sec.items || []).length; }, 0)); }, 0),
        hasRecBody: !!(pane && pane.querySelector('.bmS2-item[data-bm-s2-uid="ai-rec"] .aiab-body')),
        hasOrderBody: !!(pane && pane.querySelector('.bmS2-item[data-bm-s2-uid="ai-order"] .aiab-body')),
        hasGuide: !!(pane && pane.querySelector('.aiab2-guide')),
        guide: { done: guide.done || {}, closed: !!guide.closed, visible: guideVisible() },
        hasStatus: !!(S.status && S.status.ok !== false), statusAt: S.at, busy: !!S.busy, err: S.err,
        msg: S.msg, act: S.act, errors: errs.slice(-10)
      };
    },
    refresh: function(force){ return refresh(!!force); },
    tick: tick,
    order: currentOrder,
    _setStatus: function(st, at){ S.status = st || null; S.at = at || Date.now(); },
    _setGuide: function(g){ guide.done = (g && g.done) || {}; guide.closed = !!(g && g.closed); }
  };
})();
