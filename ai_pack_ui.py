#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AI 一键安装中心与算力任务浮窗的前端片段（由主代理注入 player.html）。

导出：
  AI_PACK_UI_SNIPPET: str
  PERF_UI_SNIPPET: str
两者均为完整的 <style>...</style><script>(function(){...})();</script> 原生 JS，不依赖 player.html 闭包变量。
"""

AI_PACK_UI_SNIPPET = r'''<style>
#btnAiPacks{position:relative}
#btnAiPacks .aip-ic{font-size:15px;line-height:1}
#btnAiPacks .aip-dot{position:absolute;top:4px;right:4px;width:7px;height:7px;border-radius:50%;background:#34d399;box-shadow:0 0 6px #34d399;display:none}
@media (max-width:1100px){
  #btnAiPacks{width:34px !important;min-width:34px !important;height:34px !important;padding:0 !important;justify-content:center !important}
  #btnAiPacks .aip-lbl{display:none !important}
}
#aipModalMask{position:fixed;inset:0;background:rgba(8,10,18,.62);backdrop-filter:blur(4px);-webkit-backdrop-filter:blur(4px);z-index:10000;display:none;align-items:center;justify-content:center;padding:12px}
#aipModalMask.show{display:flex}
#aipModalBox{width:min(860px,94vw);max-height:84vh;background:var(--bg-panel,#1a1d28);color:var(--text,#e8ebf5);border:1px solid rgba(255,255,255,.12);border-radius:16px;box-shadow:0 24px 70px rgba(0,0,0,.55);display:flex;flex-direction:column;overflow:hidden}
.aip-head{display:flex;align-items:center;justify-content:space-between;gap:12px;padding:15px 20px 12px;border-bottom:1px solid rgba(255,255,255,.08)}
.aip-head h3{margin:0;font-size:17px;font-weight:700;display:flex;align-items:center;gap:8px}
.aip-close{border:none;background:rgba(255,255,255,.08);color:inherit;width:30px;height:30px;border-radius:50%;font-size:19px;line-height:1;cursor:pointer;flex:none}
.aip-close:hover{background:rgba(255,255,255,.18)}
.aip-sub{padding:11px 20px;background:rgba(127,140,255,.07);border-bottom:1px solid rgba(255,255,255,.06);font-size:12.5px;line-height:1.7;color:var(--text-2,#b8bfd4)}
.aip-sub b{color:var(--text-strong,#fff)}
.aip-body{overflow-y:auto;padding:14px 20px 20px;-webkit-overflow-scrolling:touch}
.aip-sec-title{font-size:13px;font-weight:700;opacity:.85;margin:10px 0 10px;display:flex;align-items:center;gap:8px}
.aip-sec-title::after{content:'';flex:1;height:1px;background:rgba(255,255,255,.08)}
.aip-card{background:rgba(255,255,255,.04);border:1px solid rgba(255,255,255,.09);border-radius:12px;padding:13px 15px;margin-bottom:11px;transition:border-color .2s}
.aip-card.aip-running{border-color:rgba(108,140,255,.55);background:rgba(108,140,255,.07)}
.aip-ct{display:flex;flex-wrap:wrap;align-items:center;gap:7px}
.aip-ct b{font-size:14.5px;margin-right:4px}
.aip-badge{display:inline-block;font-size:11px;line-height:1;padding:4px 8px;border-radius:99px;background:rgba(255,255,255,.09);color:#d5dbef}
.aip-badge.tier{background:rgba(110,140,255,.2);color:#aebeff}
.aip-badge.inst{background:rgba(52,211,153,.18);color:#6ee7b7}
.aip-badge.rec{background:rgba(251,191,36,.18);color:#fcd34d;font-weight:600}
.aip-rec{margin:7px 0 0;font-size:12px;color:#fcd34d}
.aip-desc{margin:7px 0 4px;font-size:12.5px;line-height:1.6;color:var(--text-2,#b9c0d4)}
.aip-meta{font-size:11.5px;color:var(--text-3,#8d96b0);margin-bottom:10px}
.aip-ops{display:flex;flex-wrap:wrap;align-items:center;gap:10px}
.aip-btn{border:1px solid rgba(120,150,255,.45);background:linear-gradient(135deg,#5865f2,#7c5cf0);color:#fff;border-radius:8px;padding:7px 16px;font-size:12.5px;font-weight:600;cursor:pointer}
.aip-btn:hover{filter:brightness(1.1)}
.aip-btn:disabled{opacity:.6;cursor:default;filter:none}
.aip-btn.sec{background:rgba(255,255,255,.08);border-color:rgba(255,255,255,.18);color:inherit;font-weight:500;padding:5px 11px;font-size:12px}
.aip-btn.use{background:rgba(255,255,255,.1);border-color:rgba(255,255,255,.25)}
.aip-btn.ok{background:rgba(52,211,153,.18);border-color:rgba(52,211,153,.4);color:#6ee7b7;cursor:default}
.aip-ready{color:#6ee7b7;font-size:12.5px;line-height:1.5}
.aip-err{color:#f87171;font-size:12px;line-height:1.5;margin-bottom:8px;word-break:break-all}
.aip-pwrap{margin:8px 0 10px}
.aip-pinfo{display:flex;justify-content:space-between;flex-wrap:wrap;gap:6px;font-size:12px;color:#b8c4ff;margin-bottom:5px}
.aip-pbar{height:7px;border-radius:99px;background:rgba(255,255,255,.1);overflow:hidden}
.aip-pfill{height:100%;border-radius:99px;background:linear-gradient(90deg,#60a5fa,#a78bfa);transition:width .3s ease}
.aip-empty{padding:30px;text-align:center;color:#9aa3bd;font-size:13px}
.aip-warn{margin:8px 0 10px;padding:8px 11px;border-radius:8px;background:rgba(251,191,36,.11);border:1px solid rgba(251,191,36,.32);color:#fcd34d;font-size:12px;line-height:1.6;word-break:break-word}
.aip-topwarn{margin:0 0 12px;padding:9px 12px;border-radius:10px;background:rgba(251,191,36,.09);border:1px solid rgba(251,191,36,.26);color:#fcd34d;font-size:12px;line-height:1.6}
.aip-badge.fit-excellent{background:rgba(52,211,153,.16);color:#6ee7b7}
.aip-badge.fit-good{background:rgba(96,165,250,.18);color:#93c5fd}
.aip-badge.fit-fair{background:rgba(251,191,36,.16);color:#fcd34d}
.aip-badge.fit-poor{background:rgba(248,113,113,.16);color:#fca5a5}
.aip-badge.act-sep{background:rgba(167,139,250,.2);color:#c4b5fd}
.aip-hwline{font-size:12px;color:#c9d2ec;line-height:1.65}
.aip-hwline b{color:#eef2ff;font-weight:600}
.aip-sub .aip-btn{margin-left:6px;padding:3px 10px;font-size:11.5px}
.aip-basecard{border-color:rgba(96,165,250,.26);background:rgba(96,165,250,.05)}
.aip-kv{font-size:11.5px;color:#9fb0d4;margin-bottom:9px}
</style>
<script>
(function(){
  if(window.__bmAiPackUiLoaded) return;
  window.__bmAiPackUiLoaded = true;

  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function toast(msg){
    try{ if(typeof window.toast === 'function'){ window.toast(msg, 3200); return; } }catch(e){}
    try{ if(window.__bmMain && typeof window.__bmMain.toast === 'function'){ window.__bmMain.toast(msg, 3200); return; } }catch(e){}
    try{ console.log('[AI引擎]', msg); }catch(e){}
  }
  function apiGet(url){
    return fetch(url, {cache:'no-store'}).then(function(r){ return r.json(); });
  }
  function apiPost(url, body){
    return fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body||{})}).then(function(r){ return r.json(); });
  }

  var modalMask = null, bodyEl = null, subEl = null, pollTimer = null, closedPollTimer = null;
  var lastData = null, lastSetup = null, busyIds = {};

  function modelLabel(id){
    if(id === 'turbo') return 'Large-v3-Turbo（最强多语种）';
    if(id === 'medium') return 'Medium 均衡模型';
    return '标准 Small（内置）';
  }
  function isAsrInUse(p, active){
    var m = {'whisper-small':'small','whisper-turbo':'turbo','whisper-medium':'medium'};
    return active && m[p.id] === active;
  }
  function fitBadgeHtml(p){
    var map = {
      excellent:'fit-excellent', good:'fit-good', fair:'fit-fair', poor:'fit-poor'
    };
    var code = p.hw_fit || '';
    var txt = p.hw_fit_label || ({excellent:'本机非常适合', good:'本机适合', fair:'可用（较慢）', poor:'本机不推荐'}[code] || '');
    if(!txt) return '';
    return '<span class="aip-badge ' + (map[code] || 'fit-good') + '">' + esc(txt) + '</span>';
  }

  function ensureModal(){
    if(modalMask && document.body.contains(modalMask)) return modalMask;
    modalMask = document.createElement('div');
    modalMask.id = 'aipModalMask';
    modalMask.innerHTML =
      '<div id="aipModalBox" role="dialog" aria-modal="true" aria-label="AI 引擎一键安装">' +
        '<div class="aip-head"><h3>✨ AI 引擎一键安装</h3><button type="button" class="aip-close" id="aipCloseBtn" title="关闭 (Esc)">×</button></div>' +
        '<div class="aip-sub" id="aipSubBar">正在读取本机硬件与组件状态…</div>' +
        '<div class="aip-body" id="aipBody"><div class="aip-empty">正在加载…</div></div>' +
      '</div>';
    document.body.appendChild(modalMask);
    bodyEl = modalMask.querySelector('#aipBody');
    subEl = modalMask.querySelector('#aipSubBar');
    modalMask.querySelector('#aipCloseBtn').addEventListener('click', closeModal);
    modalMask.addEventListener('click', function(e){ if(e.target === modalMask) closeModal(); });

    bodyEl.addEventListener('click', function(e){
      var b = e.target && e.target.closest ? e.target.closest('[data-aip-act]') : null;
      if(!b) return;
      var act = b.getAttribute('data-aip-act');
      var id = b.getAttribute('data-id') || '';
      if(act === 'install') doInstall(id, b);
      else if(act === 'use') doUse(id, b);
      else if(act === 'asr_setup_install') doAsrSetupInstall(b, false);
      else if(act === 'asr_setup_reinstall') doAsrSetupInstall(b, true);
    });
    subEl.addEventListener('click', function(e){
      var b = e.target && e.target.closest ? e.target.closest('[data-aip-act="use"]') : null;
      if(!b) return;
      doUse(b.getAttribute('data-id') || 'whisper-small', b);
    });
    return modalMask;
  }

  function renderSubBar(data){
    var active = data.asr_model_active || 'small';
    var h = data.hw || null;
    var sub = '';
    if(h && (h.gpu_name || h.summary || typeof h.has_cuda === 'boolean')){
      var dot = h.has_cuda ? '🟢' : (h.has_nvidia ? '🟡' : '⚪');
      var acc = h.acc_text || (h.has_cuda ? 'CUDA 加速可用' : 'CPU 推理');
      sub += '<div class="aip-hwline">' + dot + ' 显卡：<b>' + esc(h.gpu_name || data.gpu_name || '未识别显卡') + '</b> · ' + esc(acc) + '</div>';
      var cpuTxt = h.cpu_cores_text || (h.cpu_threads ? (h.cpu_threads + ' 线程') : '');
      var parts = [];
      if(cpuTxt) parts.push('CPU：' + cpuTxt);
      if(typeof h.ram_gb === 'number' && isFinite(h.ram_gb) && h.ram_gb > 0) parts.push('内存 ' + h.ram_gb.toFixed(1) + ' GB');
      if(typeof h.free_disk_gb === 'number' && isFinite(h.free_disk_gb)) parts.push('数据盘剩余 ' + h.free_disk_gb.toFixed(1) + ' GB');
      if(parts.length) sub += '<div class="aip-hwline">' + esc(parts.join(' · ')) + '</div>';
      var devMap = {cuda:'GPU (CUDA)', dml:'DirectML', cpu:'CPU'};
      var sepDev = devMap[h.sep_device] || (h.has_cuda ? 'GPU (CUDA)' : 'CPU');
      var rtNote = h.sep_runtime_ready ? (h.sep_runtime_mode === 'venv' ? '本机环境已就绪' : '便携环境已就绪') : (data.sep_backend_ready ? '运行环境已就绪' : '运行环境未安装（点分离包自动部署）');
      sub += '<div class="aip-hwline">AI 人声分离计算设备：' + esc(sepDev) + ' · ' + esc(rtNote) + '</div>';
    } else {
      sub += data.gpu ? ('🟢 NVIDIA GPU 已启用加速：' + esc(data.gpu_name || 'NVIDIA 显卡')) : '⚪ 未检测到 NVIDIA GPU，将使用 CPU 推理（推荐极速档）';
    }
    sub += '<div style="margin-top:3px">当前歌词识别模型：<b>' + esc(modelLabel(active)) + '</b> ✓ 使用中';
    if(active !== 'small'){
      sub += '<button type="button" class="aip-btn sec" data-aip-act="use" data-id="whisper-small">切回内置 Small</button>';
    }
    sub += '</div>';
    subEl.innerHTML = sub;
  }

  function renderAsrSetupCard(st){
    st = st || {};
    var stState = st.state || (st.ready ? 'done' : 'idle');
    var running = (stState === 'downloading');
    var ready = (typeof st.ready === 'boolean') ? st.ready : !!(st.model_ready && st.runtime_ready);
    var card = '';
    var badges = '<span class="aip-badge tier">基础运行环境</span><span class="aip-badge">faster-whisper 运行库</span><span class="aip-badge">Small 模型</span>';
    if(ready) badges += '<span class="aip-badge inst">已安装 ✓</span>';
    card += '<div class="aip-ct"><b>本地离线识别基础组件</b>' + badges + '</div>';
    card += '<p class="aip-desc">本地离线语音识别（打轴 / 无字幕兜底）所需的运行库与内置 Small 模型。隔离安装到数据目录，不污染系统 Python，无需手动配置环境。</p>';
    card += '<div class="aip-kv">运行库：' + (st.runtime_ready ? '已就绪' : '未安装') + ' · Small 模型：' + (st.model_ready ? '已就绪' : '未安装') + ' · 模型约 ' + esc(st.model_mb || 461.2) + ' MB（不含依赖运行库）</div>';

    if(running){
      var pct = Math.max(0, Math.min(100, Number(st.percent) || 0));
      var doneB = Number(st.done_bytes) || 0, totB = Number(st.total_bytes) || 0;
      var right = '';
      if(totB > 0) right = (doneB / 1048576).toFixed(1) + ' / ' + (totB / 1048576).toFixed(1) + ' MB';
      var stageLabel = st.stage === 'runtime' ? '安装运行库' : (st.stage === 'model' ? '下载模型' : '部署中');
      var txt = st.detail || stageLabel || '正在部署…';
      card += '<div class="aip-pwrap">' +
        '<div class="aip-pinfo"><span>' + esc(txt) + '</span><span>' + pct.toFixed(0) + '%' + (right ? (' · ' + esc(right)) : '') + '</span></div>' +
        '<div class="aip-pbar"><div class="aip-pfill" style="width:' + pct + '%"></div></div></div>';
    } else {
      if(stState === 'error' && st.error){
        card += '<div class="aip-err">安装出错：' + esc(st.error) + '</div>';
      }
      if(!ready){
        card += '<div class="aip-ops"><button type="button" class="aip-btn" data-aip-act="asr_setup_install">' + (stState === 'error' ? '重试安装' : '一键安装') + '</button></div>';
      } else {
        card += '<div class="aip-ops"><span class="aip-ready">✓ 已就绪 · 本地离线字幕与打轴可直接使用</span>' +
          '<button type="button" class="aip-btn sec" data-aip-act="asr_setup_reinstall">重新安装</button></div>';
      }
    }
    return '<div class="aip-card aip-basecard' + (running ? ' aip-running' : '') + '">' + card + '</div>';
  }

  function render(data, setupSt){
    if(!bodyEl || !subEl) return;
    if(!data || data.ok === false){
      bodyEl.innerHTML = '<div class="aip-empty">获取组件状态失败：' + esc((data && data.error) || '网络错误') + '（稍后自动重试）</div>';
      return;
    }
    lastData = data;
    if(setupSt) lastSetup = setupSt;
    var active = data.asr_model_active || 'small';
    renderSubBar(data);

    var packs = Array.isArray(data.packs) ? data.packs : [];
    var setupRunning = !!(lastSetup && lastSetup.state === 'downloading');
    var anyRunning = setupRunning;
    var asrHtml = '', sepHtml = '';
    packs.forEach(function(p){
      var isRunning = !!p.installing || p.state === 'running';
      if(isRunning) anyRunning = true;
      var card = '';
      var badges = '';
      if(p.tier) badges += '<span class="aip-badge tier">' + esc(p.tier) + '</span>';
      if(p.recommended) badges += '<span class="aip-badge rec">⭐ 本机推荐</span>';
      badges += fitBadgeHtml(p);
      if(Array.isArray(p.badges)){
        p.badges.forEach(function(b){ if(b && b !== p.tier) badges += '<span class="aip-badge">' + esc(b) + '</span>'; });
      }
      if(p.installed) badges += '<span class="aip-badge inst">已安装 ✓</span>';
      if(p.kind === 'sep' && data.active_sep && data.active_sep === p.id) badges += '<span class="aip-badge act-sep">当前默认分离</span>';

      card += '<div class="aip-ct"><b>' + esc(p.title) + '</b>' + badges + '</div>';
      if(p.recommended && p.rec_reason) card += '<div class="aip-rec">推荐理由：' + esc(p.rec_reason) + '</div>';
      card += '<p class="aip-desc">' + esc(p.desc || '') + '</p>';
      if(p.warn_msg) card += '<div class="aip-warn">⚠ ' + esc(p.warn_msg) + '</div>';
      card += '<div class="aip-meta">预计占用/下载：约 ' + esc(p.size_mb || 0) + ' MB' + (p.kind === 'asr' ? ' · 模型越大精度越高，下次打轴/识别自动生效' : ' · 首次含分离运行环境，分离结果自动缓存') + '</div>';

      if(isRunning){
        var pct = Math.max(0, Math.min(100, Number(p.pct || 0)));
        var sp = Number(p.speed_mbps || 0);
        var dl = Number(p.downloaded_mb || 0), tot = Number(p.total_mb || 0);
        var right = '';
        if(dl > 0 || tot > 0){
          right = (dl.toFixed(1)) + (tot > 0 ? (' / ' + tot.toFixed(0)) : '') + ' MB';
          if(sp > 0) right += ' · ' + sp.toFixed(1) + ' MB/s';
        }
        card += '<div class="aip-pwrap">' +
          '<div class="aip-pinfo"><span>' + esc(p.stage || '安装中…') + '</span><span>' + pct.toFixed(0) + '%' + (right ? (' · ' + esc(right)) : '') + '</span></div>' +
          '<div class="aip-pbar"><div class="aip-pfill" style="width:' + pct + '%"></div></div></div>';
      } else {
        if(p.state === 'error' && p.error){
          card += '<div class="aip-err">安装出错：' + esc(p.error) + '</div>';
        }
        if(p.kind === 'asr'){
          if(!p.installed){
            card += '<div class="aip-ops"><button type="button" class="aip-btn" data-aip-act="install" data-id="' + esc(p.id) + '">' + (p.state === 'error' ? '重试安装' : '一键安装') + '</button></div>';
          } else if(isAsrInUse(p, active) || p.in_use){
            card += '<div class="aip-ops"><button type="button" class="aip-btn ok" disabled>✓ 使用中</button></div>';
          } else {
            card += '<div class="aip-ops"><button type="button" class="aip-btn use" data-aip-act="use" data-id="' + esc(p.id) + '">使用此模型</button></div>';
          }
        } else {
          if(!p.installed){
            card += '<div class="aip-ops"><button type="button" class="aip-btn" data-aip-act="install" data-id="' + esc(p.id) + '">' + (p.state === 'error' ? '重试安装' : '一键安装') + '</button></div>';
          } else {
            card += '<div class="aip-ops"><span class="aip-ready">✓ 已就绪 · 在 K歌模式音源下拉框选择『AI 人声分离』即可使用</span>';
            if(data.active_sep && data.active_sep !== p.id){
              card += '<button type="button" class="aip-btn sec" data-aip-act="use" data-id="' + esc(p.id) + '">设为默认消音模型</button>';
            }
            card += '</div>';
          }
        }
      }
      card = '<div class="aip-card' + (isRunning ? ' aip-running' : '') + '">' + card + '</div>';
      if(p.kind === 'asr') asrHtml += card; else sepHtml += card;
    });

    var html = '';
    if(data.warn_msg) html += '<div class="aip-topwarn">⚠ ' + esc(data.warn_msg) + '</div>';
    html += '<div class="aip-sec-title">基础运行组件（本地字幕 / 离线打轴兜底）</div>' + renderAsrSetupCard(lastSetup);
    if(asrHtml) html += '<div class="aip-sec-title">歌词识别模型（日语/多语种识别更准、更快）</div>' + asrHtml;
    if(sepHtml) html += '<div class="aip-sec-title">AI 人声分离（生成干净伴奏，K 歌专用）</div>' + sepHtml;
    bodyEl.innerHTML = html || '<div class="aip-empty">暂无可用组件</div>';
    updateDot(anyRunning);
  }

  function updateDot(on){
    var d = document.querySelector('#btnAiPacks .aip-dot');
    if(d) d.style.display = on ? 'block' : 'none';
  }

  function fetchList(){
    return Promise.all([
      apiGet('/api/ai_packs').catch(function(){ return null; }),
      apiGet('/api/asr/setup/status').catch(function(){ return null; })
    ]).then(function(res){
      var d = res[0], st = res[1];
      if(st) lastSetup = st;
      var open = modalMask && modalMask.classList.contains('show');
      if(open) render(d, lastSetup);
      else {
        var running = !!(d && Array.isArray(d.packs) && d.packs.some(function(p){ return p.installing || p.state === 'running'; }));
        if(lastSetup && lastSetup.state === 'downloading') running = true;
        updateDot(running);
      }
      return d;
    }).catch(function(){});
  }

  function pollLoop(){
    if(pollTimer){ clearTimeout(pollTimer); pollTimer = null; }
    if(!(modalMask && modalMask.classList.contains('show'))) return;
    fetchList().then(function(){
      if(modalMask && modalMask.classList.contains('show')){
        pollTimer = setTimeout(pollLoop, 1000);
      }
    });
  }

  function closedTick(){
    if(modalMask && modalMask.classList.contains('show')) return;
    if(!document.hidden) fetchList();
    closedPollTimer = setTimeout(closedTick, 6000);
  }

  function openModal(){
    ensureModal();
    modalMask.classList.add('show');
    if(closedPollTimer){ clearTimeout(closedPollTimer); closedPollTimer = null; }
    pollLoop();
  }

  function closeModal(){
    if(modalMask) modalMask.classList.remove('show');
    if(pollTimer){ clearTimeout(pollTimer); pollTimer = null; }
    if(closedPollTimer){ clearTimeout(closedPollTimer); closedPollTimer = null; }
    closedPollTimer = setTimeout(closedTick, 1500);
  }

  function doInstall(id, btn){
    if(!id || busyIds[id]) return;
    busyIds[id] = true;
    if(btn){ btn.disabled = true; btn.textContent = '正在启动…'; }
    apiPost('/api/ai_packs/install', {id:id}).then(function(r){
      busyIds[id] = false;
      if(r && r.ok === false){
        toast('安装启动失败：' + (r.error || '未知错误'));
      } else {
        toast('已开始安装 AI 组件，进度见弹窗卡片');
      }
      fetchList();
    }).catch(function(e){
      busyIds[id] = false;
      toast('请求失败：' + (e && e.message ? e.message : e));
      fetchList();
    });
  }

  function doAsrSetupInstall(btn, force){
    if(busyIds['__asr_setup__']) return;
    if(lastSetup && lastSetup.state === 'downloading') return;
    busyIds['__asr_setup__'] = true;
    if(btn){ btn.disabled = true; btn.textContent = '正在启动…'; }
    apiPost('/api/asr/setup/download', {force: !!force}).then(function(r){
      busyIds['__asr_setup__'] = false;
      if(r && r.ok === false){
        toast('启动失败：' + (r.error || '未知错误'));
      } else {
        toast('已开始部署本地离线识别基础组件，进度见上方卡片');
        if(r && typeof r === 'object' && r.state) lastSetup = r;
      }
      fetchList();
    }).catch(function(e){
      busyIds['__asr_setup__'] = false;
      toast('请求失败：' + (e && e.message ? e.message : e));
      fetchList();
    });
  }

  function doUse(id, btn){
    if(!id) return;
    if(btn) btn.disabled = true;
    apiPost('/api/ai_packs/use', {id:id}).then(function(r){
      if(r && r.ok){
        toast(r.msg || '已切换，下次识别 / 分离生效');
      } else {
        toast('切换失败：' + ((r && r.error) || '未知错误'));
      }
      fetchList();
    }).catch(function(e){
      toast('切换请求失败');
      fetchList();
    });
  }

  document.addEventListener('keydown', function(e){
    if(e.key === 'Escape' && modalMask && modalMask.classList.contains('show')){
      e.preventDefault();
      closeModal();
    }
  }, true);

  function injectButton(){
    if(document.getElementById('btnAiPacks')) return true;
    var ta = document.querySelector('.top-actions') || document.querySelector('.topbar .top-actions');
    if(!ta || !document.body) return false;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'btnAiPacks';
    btn.className = 'btn-ghost settings-btn';
    btn.title = 'AI 引擎一键安装（日语识别增强 / AI 人声分离）';
    btn.innerHTML = '<span class="aip-dot"></span><span class="aip-ic">✨</span><span class="btn-label aip-lbl">AI引擎</span>';
    btn.addEventListener('click', function(e){ e.preventDefault(); e.stopPropagation(); openModal(); });
    ta.insertBefore(btn, ta.firstChild);
    return true;
  }

  function injectSettingsEntry(){
    try{
      var pops = document.querySelectorAll('.settings-pop');
      pops.forEach(function(p){
        if(p.classList.contains('hidden') || p.offsetParent === null) return;
        if(p.querySelector('.aip-sys-entry')) return;
        var row = document.createElement('div');
        row.className = 'look-row aip-sys-entry';
        row.style.display = 'flex';
        row.style.alignItems = 'center';
        row.style.justifyContent = 'space-between';
        row.style.gap = '10px';
        row.style.padding = '8px 0';
        row.innerHTML = '<span>AI 识别与分离引擎</span><button type="button" class="btn-ghost" style="padding:5px 12px;font-size:12px">✨ AI 引擎一键安装</button>';
        row.querySelector('button').addEventListener('click', function(ev){ ev.preventDefault(); openModal(); });
        p.appendChild(row);
      });
    }catch(e){}
  }

  var tries = 0;
  var iv = setInterval(function(){
    tries++;
    var ok = injectButton();
    if(ok || tries > 40) clearInterval(iv);
  }, 400);
  document.addEventListener('click', function(){
    setTimeout(injectSettingsEntry, 120);
  }, true);

  function initUi(){
    try{ ensureModal(); }catch(e){}
    injectButton();
  }

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', function(){ initUi(); closedTick(); });
  } else {
    initUi();
    setTimeout(closedTick, 1500);
  }
})();
</script>'''


PERF_UI_SNIPPET = r'''<style>
#bmPerfCard{
  position:fixed;left:14px;right:auto;bottom:96px;z-index:85;
  width:min(360px,92vw);max-width:360px;
  background:rgba(24,27,38,.86);backdrop-filter:blur(12px);-webkit-backdrop-filter:blur(12px);
  color:#e8ecf8;border:1px solid rgba(255,255,255,.14);border-radius:13px;
  box-shadow:0 10px 34px rgba(0,0,0,.42);padding:10px 12px;display:none;
  font-size:12px;line-height:1.45;
}
#bmPerfCard.bm-show{display:block}
.bmp-head{display:flex;align-items:center;justify-content:space-between;gap:8px}
.bmp-title{font-weight:700;font-size:12.5px;color:#f1f4ff}
.bmp-hw{font-size:11px;color:#9fa9c6;margin-top:2px;min-height:0}
.bmp-btns{display:flex;gap:5px;flex:none}
.bmp-ib{width:22px;height:22px;border:none;border-radius:6px;background:rgba(255,255,255,.09);color:#d7def5;cursor:pointer;font-size:13px;line-height:1;display:flex;align-items:center;justify-content:center}
.bmp-ib:hover{background:rgba(255,255,255,.2)}
.bmp-list{margin-top:7px;max-height:46vh;overflow-y:auto}
.bmp-t{padding:6px 0;border-top:1px solid rgba(255,255,255,.06)}
.bmp-t:first-child{border-top:none;padding-top:2px}
.bmp-r1{display:flex;align-items:center;gap:6px;min-width:0}
.bmp-tag{flex:none;font-size:10px;line-height:1;padding:3px 6px;border-radius:5px;font-weight:600}
.bmp-tag.align{background:rgba(96,165,250,.22);color:#93c5fd}
.bmp-tag.comp{background:rgba(167,139,250,.22);color:#c4b5fd}
.bmp-tag.songid{background:rgba(34,211,238,.2);color:#67e8f9}
.bmp-tag.sep{background:rgba(244,114,182,.2);color:#f9a8d4}
.bmp-tag.install{background:rgba(52,211,153,.2);color:#6ee7b7}
.bmp-name{font-weight:600;color:#eef2ff;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0;flex:1}
.bmp-stage{color:#aab5d3;font-size:11px;margin-top:2px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.bmp-bar{height:5px;border-radius:99px;background:rgba(255,255,255,.1);margin:5px 0 4px;overflow:hidden}
.bmp-fill{height:100%;border-radius:99px;background:linear-gradient(90deg,#38bdf8,#818cf8);transition:width .35s ease}
.bmp-fill.done{background:linear-gradient(90deg,#34d399,#6ee7b7)}
.bmp-foot{display:flex;justify-content:space-between;gap:6px;font-size:10.5px;color:#9aa5c2;flex-wrap:wrap}
.bmp-done-txt{color:#6ee7b7;font-weight:600}
#bmPerfMini{
  position:fixed;left:14px;bottom:96px;z-index:85;display:none;
  max-width:min(340px,88vw);padding:6px 13px;border-radius:99px;
  background:rgba(30,35,52,.88);backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px);
  color:#dbe6ff;border:1px solid rgba(129,140,248,.45);font-size:11.5px;cursor:pointer;
  box-shadow:0 6px 20px rgba(0,0,0,.35);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;
}
#bmPerfMini.bm-show{display:block}
</style>
<script>
(function(){
  if(window.__bmPerfUiLoaded) return;
  window.__bmPerfUiLoaded = true;

  var card = null, mini = null, listEl = null, hwEl = null, titleEl = null;
  var collapsed = false, closedByUser = false;
  var lastTasks = {}, doneCache = {};
  var timer = null;

  function esc(s){ return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]; }); }
  function isNum(v){
    if(v === null || v === undefined || v === '' || typeof v === 'boolean') return false;
    var n = Number(v);
    return isFinite(n);
  }
  function fmtSec(s){
    s = Math.max(0, Math.round(Number(s) || 0));
    if(s >= 3600) return Math.floor(s/3600) + 'h' + Math.floor((s%3600)/60) + 'm';
    if(s >= 60) return Math.floor(s/60) + 'm' + (s%60) + 's';
    return s + 's';
  }

  function ensureDom(){
    if(card && document.body.contains(card) && mini && document.body.contains(mini)) return;
    card = document.createElement('div');
    card.id = 'bmPerfCard';
    card.innerHTML =
      '<div class="bmp-head">' +
        '<div style="min-width:0"><div class="bmp-title" id="bmpTitle">⚡ 性能与任务进度</div><div class="bmp-hw" id="bmpHw"></div></div>' +
        '<div class="bmp-btns"><button type="button" class="bmp-ib" id="bmpFold" title="折叠为小胶囊">—</button><button type="button" class="bmp-ib" id="bmpClose" title="关闭本次显示">×</button></div>' +
      '</div>' +
      '<div class="bmp-list" id="bmpList"></div>';
    document.body.appendChild(card);
    mini = document.createElement('div');
    mini.id = 'bmPerfMini';
    mini.title = '点击展开任务进度详情';
    document.body.appendChild(mini);

    titleEl = card.querySelector('#bmpTitle');
    hwEl = card.querySelector('#bmpHw');
    listEl = card.querySelector('#bmpList');

    card.querySelector('#bmpFold').addEventListener('click', function(e){
      e.stopPropagation();
      collapsed = true;
      renderLast();
    });
    card.querySelector('#bmpClose').addEventListener('click', function(e){
      e.stopPropagation();
      closedByUser = true;
      renderLast();
    });
    mini.addEventListener('click', function(){
      collapsed = false;
      closedByUser = false;
      renderLast();
    });
  }

  var lastPayload = null;
  function renderLast(){
    if(!lastPayload) return;
    render(lastPayload);
  }

  function kindInfo(k){
    var map = {
      align:['align','打轴'], comp:['comp','串烧'], songid:['songid','识曲'],
      sep:['sep','消音'], install:['install','安装']
    };
    return map[k] || ['install', (k || '任务').slice(0, 4)];
  }

  function render(d){
    ensureDom();
    if(document.body.classList.contains('screensaver-mode')){
      card.classList.remove('bm-show');
      mini.classList.remove('bm-show');
      return;
    }
    var raw = (d && Array.isArray(d.tasks)) ? d.tasks : [];
    var now = Date.now();

    // 将上一轮正在运行、本轮消失的任务短暂保留 2 秒显示完成态
    var curKeys = {};
    raw.forEach(function(t){ curKeys[String(t.key || '') + '|' + String(t.kind || '')] = true; });
    Object.keys(lastTasks).forEach(function(k){
      var prev = lastTasks[k];
      if(!curKeys[k] && prev){
        doneCache[k] = {
          obj: prev, until: now + 2000
        };
      }
    });
    var merged = raw.map(function(t){ return t; });
    Object.keys(doneCache).forEach(function(k){
      var ent = doneCache[k];
      if(ent.until < now){ delete doneCache[k]; return; }
      if(curKeys[k]){ delete doneCache[k]; return; }
      var t = Object.assign({}, ent.obj, {state:'done', pct:100, stage:'已完成', eta:null});
      t._fromCache = true;
      merged.push(t);
    });

    var curMap = {};
    raw.forEach(function(t){ curMap[String(t.key || '') + '|' + String(t.kind || '')] = t; });
    lastTasks = curMap;

    if(merged.length === 0){
      closedByUser = false;
      card.classList.remove('bm-show');
      mini.classList.remove('bm-show');
      return;
    }
    if(closedByUser){
      card.classList.remove('bm-show');
      mini.classList.remove('bm-show');
      return;
    }

    var s = (d && d.sys && typeof d.sys === 'object') ? d.sys : {};
    var hwParts = [];
    if(isNum(s.cpu_pct)) hwParts.push('CPU ' + Math.round(Number(s.cpu_pct)) + '%');
    if(isNum(s.mem_used_mb)) hwParts.push('内存 ' + Math.round(Number(s.mem_used_mb)) + ' MB');
    if(isNum(s.gpu_pct)) hwParts.push('GPU ' + Math.round(Number(s.gpu_pct)) + '%');
    if(isNum(s.gpu_mem_mb)) hwParts.push('显存 ' + Math.round(Number(s.gpu_mem_mb)) + ' MB');
    if(s.gpu_name && !isNum(s.gpu_pct)) hwParts.push(String(s.gpu_name) + '（占用率不可用）');
    hwEl.textContent = hwParts.join(' · ') || '系统负载指标暂不可用';
    titleEl.textContent = '⚡ 性能与任务进度 (' + merged.length + ')';

    // 折叠胶囊显示第一个任务
    if(merged.length > 0){
      var f = merged[0];
      mini.textContent = '⚡ ' + (f.name || f.kind_name || '任务') + ' ' + Math.round(Number(f.pct) || 0) + '%';
    }

    if(collapsed){
      card.classList.remove('bm-show');
      mini.classList.add('bm-show');
      return;
    }
    mini.classList.remove('bm-show');
    card.classList.add('bm-show');

    var html = '';
    merged.slice(0, 8).forEach(function(t){
      var ki = kindInfo(t.kind);
      var extra = (t.extra && typeof t.extra === 'object') ? t.extra : {};
      var pct = Math.max(0, Math.min(100, Number(t.pct) || 0));
      var isDone = (t.state === 'done');
      var stage = t.stage || (isDone ? '已完成' : '');
      html += '<div class="bmp-t">';
      html += '<div class="bmp-r1"><span class="bmp-tag ' + ki[0] + '">' + esc(ki[1]) + '</span><span class="bmp-name" title="' + esc(t.name || '') + '">' + esc(t.name || t.key || '任务') + '</span></div>';
      if(stage) html += '<div class="bmp-stage" title="' + esc(stage) + '">' + esc(stage) + '</div>';
      html += '<div class="bmp-bar"><div class="bmp-fill' + (isDone ? ' done' : '') + '" style="width:' + pct.toFixed(1) + '%"></div></div>';

      var footL = '', footR = '';
      if(isDone){
        var tel = (t.elapsed != null) ? fmtSec(t.elapsed) : '';
        footL = '<span class="bmp-done-txt">✓ 完成' + (tel ? (' · 耗时 ' + tel) : '') + '</span>';
      } else {
        footL = (t.elapsed != null) ? ('已用 ' + fmtSec(t.elapsed)) : '';
        if(t.eta != null && Number(t.eta) > 0) footR = '预计剩余 ' + fmtSec(t.eta);
        else footR = pct.toFixed(0) + '%';
      }
      var dev = t.device || extra.device;
      var sp = Number(t.speed_mbps || extra.speed_mbps || 0);
      if(!isFinite(sp) || sp < 0) sp = 0;
      var tags = [];
      if(dev) tags.push(String(dev).toUpperCase() === 'CUDA' ? 'GPU' : String(dev).toUpperCase());
      if(sp > 0) tags.push(sp.toFixed(1) + ' MB/s');
      var dmb = (t.downloaded_mb != null ? t.downloaded_mb : extra.downloaded_mb);
      var tmb = (t.total_mb != null ? t.total_mb : extra.total_mb);
      if(!sp && isNum(dmb) && isNum(tmb) && Number(dmb) > 0 && Number(tmb) > 0) tags.push(Math.round(Number(dmb)) + '/' + Math.round(Number(tmb)) + ' MB');
      if(tags.length) footL = (footL ? (esc(footL) + ' · ') : '') + esc(tags.join(' · '));
      else footL = esc(footL);

      html += '<div class="bmp-foot"><span>' + footL + '</span><span>' + esc(footR) + '</span></div></div>';
    });
    if(merged.length > 8) html += '<div style="text-align:center;color:#8f99b8;font-size:11px;padding-top:4px">还有 ' + (merged.length - 8) + ' 个任务进行中…</div>';
    listEl.innerHTML = html;
  }

  function schedule(ms){
    if(timer) clearTimeout(timer);
    timer = setTimeout(tick, ms);
  }

  function tick(){
    var url = '/api/perf/tasks';
    fetch(url, {cache:'no-store'}).then(function(r){ return r.json(); }).then(function(d){
      lastPayload = d;
      try{ render(d); }catch(e){}
      var hasTasks = d && Array.isArray(d.tasks) && d.tasks.length > 0;
      var delay = hasTasks ? 1500 : 5000;
      if(document.hidden) delay = 8000;
      schedule(delay);
    }).catch(function(){
      schedule(document.hidden ? 12000 : 8000);
    });
  }

  if(document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', function(){ schedule(1200); });
  } else {
    schedule(1200);
  }
})();
</script>'''
