
/* ===== W73-Infer · 设置 → AI 页「大模型推理方式 + 一键部署最小环境」卡片（自包含 IIFE，幂等）=====
 * 位置：挂载在 #bmS2Root [data-bm-s2-pane="ai"] 的滚动根 .bm61-root 末尾（W61 重绘会被清掉，MutationObserver 自动补挂）。
 * 接口（均为 lyric_auto_api.py 真实路由）：
 *   GET  /api/lyric/auto_policy/model_tier/state   → inference{choice,effective,label,note,options[],gpus,has_cuda,has_amd_gpu}
 *   GET  /api/lyric/auto_policy/model_tier/env     → ready/executables/model_dirs/steps/manual
 *   POST /api/lyric/auto_policy/model_tier/infer_backend {backend: auto|cpu|rocm|cuda}
 *   POST /api/lyric/auto_policy/model_tier/deploy  {action:'deploy_env'} → 轮询 GET /model_tier/job?job_id=
 * 回滚：window.__BM_W73_INFER = false → 不挂载；window.__w73Infer 为测试钩子。
 */
(function(){
  'use strict';
  if (window.__w73Infer && window.__w73Infer.ver) return;
  if (window.__BM_W73_INFER === false || window.__BM_W73_INFER === 0 || window.__BM_W73_INFER === '0' || window.__BM_W73_INFER === 'false') return;
  var VER = 'w73-infer-1.0';
  var BASE = '/api/lyric/auto_policy/model_tier';
  var CARD_ID = 'w73InferCard';
  var S = { loaded:false, loading:false, busy:false, st:null, env:null, job:null, jobRunning:false, pollTimer:null, msg:'', msgCls:'', guide:false, err:'' };
  var observer = null, moTimer = null;

  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c]; }); }

  function jget(url){
    return fetch(url, { cache: 'no-store', credentials: 'same-origin' }).then(function(r){
      if (!r || !r.ok) return { ok: false, error: 'http_' + (r ? r.status : 0) };
      return r.json().catch(function(){ return { ok: false, error: 'bad_json' }; });
    }).catch(function(e){ return { ok: false, error: String((e && e.message) || e || 'network') }; });
  }
  function jpost(url, body){
    return fetch(url, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) })
      .then(function(r){
        if (!r || !r.ok) return { ok: false, error: 'http_' + (r ? r.status : 0) };
        return r.json().catch(function(){ return { ok: false, error: 'bad_json' }; });
      }).catch(function(e){ return { ok: false, error: String((e && e.message) || e || 'network') }; });
  }

  function fallbackOpts(){
    return [
      { key: 'auto', label: '自动（有显卡用显卡）', available: true, reason: '', desc: '默认：有可用显卡时自动在显卡上推理（CUDA 优先，其次 ROCm），没有显卡时自动用 CPU' },
      { key: 'cuda', label: 'CUDA（NVIDIA 显卡）', available: false, reason: '正在读取硬件信息…', desc: '强制用 NVIDIA 显卡（CUDA）推理' },
      { key: 'rocm', label: 'ROCm（AMD 显卡）', available: false, reason: '正在读取硬件信息…', desc: '强制用 AMD 显卡（ROCm/HIP）推理' },
      { key: 'cpu', label: 'CPU（纯处理器）', available: true, reason: '', desc: '强制用 CPU 推理，不占用显卡' }
    ];
  }

  function loadAll(){
    if (S.loading) return Promise.resolve();
    S.loading = true;
    return Promise.all([
      jget(BASE + '/state'),
      jget(BASE + '/env')
    ]).then(function(arr){
      var st = arr[0] || {}, env = arr[1] || {};
      if (st && st.inference) S.st = st;
      if (env && (env.ok !== false) && (env.steps || env.executables)) S.env = env;
      else if (st && st.env) S.env = S.env || st.env;
      S.err = (st && st.ok === false) ? String(st.error || 'state_error') : ((env && env.ok === false) ? String(env.error || 'env_error') : '');
      S.loaded = true; S.loading = false;
      render();
    }).catch(function(e){
      S.loading = false; S.err = String((e && e.message) || e); S.loaded = true; render();
    });
  }

  function setMsg(m, cls){ S.msg = String(m || ''); S.msgCls = cls || ''; render(); }

  function setBackend(val){
    if (S.busy) return Promise.resolve();
    var v = String(val || 'auto');
    S.busy = true;
    /* 乐观更新：下拉立刻显示所选值，避免等待期间跳回旧值 */
    if (S.st && S.st.inference) S.st.inference.choice = v;
    S.msg = '正在保存推理方式…'; S.msgCls = '';
    render();
    return jpost(BASE + '/infer_backend', { backend: v }).then(function(r){
      S.busy = false;
      if (r && r.inference) { S.st = S.st || {}; S.st.inference = r.inference; }
      if (r && r.ok !== false) {
        S.msg = r.message || '已保存'; S.msgCls = 'ok';
        render();
      } else {
        S.msg = (r && (r.message || r.error)) || '保存失败'; S.msgCls = 'bad';
        if (!r || !r.inference) return loadAll().then(function(){ render(); });
        render();
      }
    });
  }

  function pollJob(){
    if (S.pollTimer) { clearTimeout(S.pollTimer); S.pollTimer = null; }
    if (!S.job || !S.job.job_id) { S.jobRunning = false; render(); return; }
    jget(BASE + '/job?job_id=' + encodeURIComponent(S.job.job_id)).then(function(r){
      var j = (r && r.job) || null;
      if (j) {
        S.job = j;
        S.jobRunning = (j.status === 'running');
        if (j.status === 'done') {
          S.msg = '最小运行环境部署完成：' + String((j.result && j.result.message) || j.step || '');
          S.msgCls = 'ok';
        } else if (j.status === 'error') {
          S.msg = '部署未完成：' + String((j.result && j.result.message) || j.step || '');
          S.msgCls = 'bad';
        }
        render();
        if (S.jobRunning) {
          S.pollTimer = setTimeout(pollJob, 900);
        } else {
          loadAll();
        }
      } else {
        S.pollTimer = setTimeout(pollJob, 1200);
      }
    });
  }

  function deployEnv(){
    if (S.busy || S.jobRunning) return Promise.resolve();
    S.busy = true; S.msg = '正在提交「一键部署最小环境」…'; S.msgCls = ''; render();
    return jpost(BASE + '/deploy', { action: 'deploy_env' }).then(function(r){
      S.busy = false;
      if (!r || r.ok === false) {
        S.msg = (r && (r.message || r.error)) || '提交失败'; S.msgCls = 'bad'; render();
        return;
      }
      if (r.inference && S.st) S.st.inference = r.inference;
      S.job = { job_id: r.job_id, status: r.status || 'running', pct: 1, step: r.already_running ? '已有环境部署任务在运行，继续等待…' : '已提交，检查运行环境中…' };
      S.jobRunning = true;
      S.msg = ''; S.msgCls = '';
      render();
      S.pollTimer = setTimeout(pollJob, 600);
    });
  }

  function render(){
    var card = document.getElementById(CARD_ID); if (!card) return;
    if (S.rendering) return;
    var inf = (S.st && S.st.inference) || null;
    var env = S.env || (S.st && S.st.env) || null;
    var opts = (inf && inf.options && inf.options.length) ? inf.options : fallbackOpts();
    var cur = (inf && inf.choice) || 'auto';
    var effLabel = (inf && inf.label) || '读取中…';
    var h = '';

    /* 头部 */
    h += '<div class="w73if-h"><b class="w73if-title">大模型推理方式</b>';
    h += '<span class="w73if-pill ' + (inf ? ((inf.effective === 'cuda' || inf.effective === 'rocm') ? 'ok' : '') : '') + '" data-w73if="effpill">当前：' + esc(effLabel) + '</span>';
    if (env) h += '<span class="w73if-pill ' + (env.ready ? 'ok' : 'bad') + '" data-w73if="envpill">' + (env.ready ? '运行环境就绪' : '未找到 llama-server 运行时') + '</span>';
    h += '<span class="w73if-grow"></span>';
    h += '<button type="button" class="w73if-btn sm" data-w73if-act="refresh"' + (S.busy ? ' disabled' : '') + '>刷新</button></div>';

    /* 下拉 */
    h += '<div class="w73if-row"><span class="w73if-lb">推理方式</span>';
    h += '<select id="w73InferSel" data-w73if="sel" aria-label="大模型推理方式"' + (S.busy ? ' disabled' : '') + '>';
    for (var i = 0; i < opts.length; i++) {
      var o = opts[i] || {};
      var lab = String(o.label || o.key || '');
      if (o.available === false) lab += '（不可用）';
      h += '<option value="' + esc(o.key) + '"' + (o.key === cur ? ' selected' : '') + (o.available === false ? ' disabled' : '') + ' title="' + esc(o.available === false ? (o.reason || '不可用') : (o.desc || '')) + '">' + esc(lab) + '</option>';
    }
    h += '</select>';
    h += '<button type="button" class="w73if-btn pri" data-w73if-act="deploy_env"' + ((S.busy || S.jobRunning) ? ' disabled' : '') + '>' + (S.jobRunning ? '部署中…' : '一键部署最小环境') + '</button>';
    h += '<button type="button" class="w73if-btn' + (S.guide ? ' on' : '') + '" data-w73if-act="guide" aria-expanded="' + (S.guide ? 'true' : 'false') + '">' + (S.guide ? '部署指引 ▴' : '部署指引 ▾') + '</button>';
    h += '</div>';

    /* 当前选中项说明 / 不可用原因 */
    var selO = null;
    for (var k = 0; k < opts.length; k++) { if (opts[k] && opts[k].key === cur) { selO = opts[k]; break; } }
    if (selO) {
      h += '<div class="w73if-st" data-w73if="seldesc">' + esc(selO.available === false ? ('不可用原因：' + (selO.reason || '未知')) : (selO.desc || '')) + '</div>';
    }
    if (inf && inf.note) h += '<div class="w73if-st warn" data-w73if="note">' + esc(inf.note) + '</div>';
    for (var u = 0; u < opts.length; u++) {
      var uo = opts[u];
      if (uo && uo.key !== 'auto' && uo.available === false) {
        h += '<div class="w73if-st warn" data-w73if="unavail-' + esc(uo.key) + '">' + esc(String(uo.label || uo.key)) + ' 不可用：' + esc(uo.reason || '未检测到对应运行环境') + '</div>';
      }
    }

    /* 硬件 / 实际后端说明 */
    var gpus = (inf && inf.gpus && inf.gpus.length) ? inf.gpus.slice() : [];
    h += '<div class="w73if-st" data-w73if="effline">' + (inf
      ? ('有显卡时默认在显卡上推理（CUDA 优先，其次 ROCm）；没有可用显卡时自动用 CPU。')
      : (S.err ? ('后端接口不可用：' + esc(S.err)) : '正在读取推理后端与硬件信息…')) + '</div>';
    if (gpus.length) h += '<div class="w73if-kv" data-w73if="gpus"><span>检测到显卡：</span><code>' + esc(gpus.join(' ｜ ')) + '</code></div>';
    if (inf && CARD_HAS_EXE(inf)) {
      var ex = null, oo = opts;
      for (var a = 0; a < oo.length; a++) { if (oo[a] && oo[a].key === cur && oo[a].exe) ex = oo[a].exe; }
      if (ex) h += '<div class="w73if-kv"><span>对应运行时：</span><code>' + esc(ex) + '</code></div>';
    }

    /* 任务进度 */
    if (S.job) {
      var jp = Math.max(0, Math.min(100, parseInt(S.job.pct, 10) || 0));
      h += '<div class="w73if-bar" data-w73if="jobbar"><i style="width:' + (S.jobRunning ? Math.max(4, jp) : 100) + '%"></i></div>';
      h += '<div class="w73if-st' + (S.job.status === 'done' ? ' ok' : (S.job.status === 'error' ? ' bad' : '')) + '" data-w73if="jobstep">' + esc(String(S.job.status || '') === 'running' ? (jp + '% · ' + (S.job.step || '部署中…')) : (S.job.step || '')) + '</div>';
    }

    /* 操作结果提示 */
    if (S.msg) h += '<div class="w73if-st ' + esc(S.msgCls || '') + '" data-w73if="msg">' + esc(S.msg) + '</div>';

    /* 部署指引 */
    if (S.guide) {
      var steps = (env && env.steps && env.steps.length) ? env.steps : [
        '点「一键部署最小环境」：自动检查/创建模型目录，下载并解压最小 llama.cpp 推理运行时（有 NVIDIA 显卡优先 CUDA 版，失败或没有显卡则用 CPU 版）。',
        '在「推理方式」下拉框选择：自动（默认，有显卡就用显卡）/ CPU / ROCm / CUDA。',
        '再点模型档位的「一键部署」：缺权重时自动从多个下载渠道依次尝试，某渠道失败自动换下一个，全部失败或启动失败会自动降级到本机可用档位。'
      ];
      h += '<div class="w73if-guide" data-w73if="guidance"><b>部署指引</b><ol>';
      for (var s = 0; s < steps.length; s++) h += '<li>' + esc(String(steps[s] || '').replace(/^\s*\d+\s*[.、]\s*/, '')) + '</li>';
      h += '</ol>';
      var man = (env && env.manual) || {};
      if (man.llama_cpp) {
        var lk = String(man.llama_cpp || '').trim();
        var lm = lk.match(/https?:\/\/[^\s\uff09)]+/);
        if (lm) lk = lm[0];
        h += '<div>手动下载 llama.cpp 运行时：<a href="' + esc(lk) + '" target="_blank" rel="noopener">' + esc(lk) + '</a> ' + esc(man.llama_cpp_note || '') + '</div>';
      }
      var dirs = (env && env.model_dirs) || [];
      if (dirs.length) {
        var dtxt = [];
        for (var d = 0; d < dirs.length; d++) dtxt.push(String(dirs[d].path || '') + (dirs[d].exists ? '（已存在）' : '（将自动创建）'));
        h += '<div class="w73if-kv"><span>模型目录：</span><code>' + esc(dtxt.join(' ｜ ')) + '</code></div>';
      }
      var exs = (env && env.executables) || {};
      h += '<div class="w73if-kv"><span>运行时路径：</span><code>CUDA ' + esc(exs.cuda || '（未找到）') + ' ｜ ROCm ' + esc(exs.rocm || '（未找到）') + ' ｜ CPU ' + esc(exs.cpu || '（未找到）') + '</code></div>';
      if (env && env.download_channels && env.download_channels.length) h += '<div class="w73if-kv"><span>权重下载通道：</span><code>' + esc(env.download_channels.join(' → ')) + '</code></div>';
      h += '</div>';
    }

    S.rendering = true;
    try { card.innerHTML = h; } finally { S.rendering = false; }
  }
  function CARD_HAS_EXE(_inf){ return true; }

  /* 事件委托（卡片创建一次绑定一次） */
  function bindCard(card){
    if (card.__w73ifBound) return;
    card.__w73ifBound = 1;
    card.addEventListener('change', function(ev){
      var t = ev.target;
      if (!t || t.id !== 'w73InferSel') return;
      var v = String(t.value || 'auto');
      setBackend(v).then(function(){
        if (!S.msg || S.msgCls === 'bad') return;
        /* 保持下拉框显示服务端返回的 choice */
        render();
      });
    });
    card.addEventListener('click', function(ev){
      var t = ev.target;
      var btn = t && t.closest ? t.closest('[data-w73if-act]') : null;
      if (!btn) return;
      var act = btn.getAttribute('data-w73if-act');
      if (act === 'refresh') { S.msg = ''; S.msgCls = ''; loadAll(); }
      else if (act === 'deploy_env') { deployEnv(); }
      else if (act === 'guide') {
        S.guide = !S.guide; render();
        if (S.guide && !S.env) loadAll();
      }
    });
  }

  function findPane(){ return document.querySelector('#bmS2Root [data-bm-s2-pane="ai"]'); }

  function mount(){
    if (window.__BM_W73_INFER === false) return null;
    var pane = findPane(); if (!pane) return null;
    var card = document.getElementById(CARD_ID);
    /* 直接挂在 AI pane 末尾（.bm61-root 是同 pane 内独立滚动区）：W61 每次重绘只写 .bm61-root.innerHTML，不会清掉本卡片，避免闪断 */
    var host = pane;
    if (card && card.parentNode === host) { bindCard(card); return card; }
    if (!card) {
      card = document.createElement('div');
      card.id = CARD_ID; card.className = 'w73if-card'; card.setAttribute('data-w73-infer', '1');
    }
    host.appendChild(card);
    bindCard(card);
    render();
    if (!S.loaded && !S.loading) loadAll();
    return card;
  }

  function scheduleMount(){
    if (moTimer) return;
    moTimer = setTimeout(function(){ moTimer = null; try { mount(); } catch(e){} }, 120);
  }

  function startObserver(){
    try {
      var root = document.getElementById('bmS2Root') || document.body;
      if (!root || !window.MutationObserver) return;
      observer = new MutationObserver(function(muts){
        for (var i = 0; i < muts.length; i++) {
          var m = muts[i];
          var ok = false;
          if (m.type === 'childList') {
            for (var j = 0; j < m.addedNodes.length; j++) {
              var n = m.addedNodes[j];
              if (n && n.nodeType === 1 && n.id !== CARD_ID) { ok = true; break; }
            }
          }
          if (ok) { scheduleMount(); break; }
        }
        /* 不论何种变更，只要卡片消失就补挂 */
        if (!document.getElementById(CARD_ID)) scheduleMount();
      });
      observer.observe(root, { childList: true, subtree: true });
    } catch(e){}
  }

  window.__w73Infer = {
    ver: VER,
    mount: mount,
    refresh: loadAll,
    state: function(){ return { loaded: S.loaded, loading: S.loading, busy: S.busy, env: S.env, job: S.job, jobRunning: S.jobRunning, msg: S.msg, msgCls: S.msgCls, guide: S.guide, err: S.err, inference: (S.st && S.st.inference) || null }; },
    setBackend: setBackend,
    deployEnv: deployEnv,
    _loadAll: loadAll
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', function(){ startObserver(); scheduleMount(); });
  } else {
    startObserver(); scheduleMount();
  }
  setTimeout(function(){ try { mount(); } catch(e){} }, 800);
  setTimeout(function(){ try { mount(); } catch(e){} }, 2500);
})();
