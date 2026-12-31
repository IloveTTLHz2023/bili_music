
(function(){
  'use strict';
  if (window.__w72Fix3Init) return;
  window.__w72Fix3Init = true;
  var D = document;
  function $(id){ try{ return D.getElementById(id); }catch(e){ return null; } }
  function on(el, ev, fn, cap){ if (el && el.addEventListener) el.addEventListener(ev, fn, !!cap); }
  function toastSafe(msg, ms){ try{ if (typeof toast === 'function') toast(msg, ms || 2400); }catch(e){} }

  /* ======================================================================
     1) 首页背景视频：UI 默认可见度一次性迁移（仅当可见度仍为 0/极低时）
     ====================================================================== */
  var VIS_KEY = 'w72_home_bg_vis_v1';
  var visTries = 0;
  function tryMigrateBgVis(){
    if (visTries > 14) return;
    try{ if (localStorage.getItem(VIS_KEY)) return; }catch(e){}
    visTries++;
    var api = window.__bmW27UiFix;
    if (!api || typeof api.setVisibility !== 'function' || typeof api.getVisibility !== 'function') return;
    var cur = 0;
    try{ cur = Number(api.getVisibility()); if (!isFinite(cur)) cur = 0; }catch(e){ cur = 0; }
    if (cur > 2){
      try{ localStorage.setItem(VIS_KEY, '1'); }catch(e){}
      return;
    }
    try{ api.setVisibility(45); }catch(e){ return; }
    setTimeout(function(){
      try{
        var now = Number(api.getVisibility());
        if (isFinite(now) && now >= 40){
          try{ localStorage.setItem(VIS_KEY, '1'); }catch(e){}
        }
      }catch(e){}
    }, 140);
  }

  /* ======================================================================
     2) 歌词底栏：新增三个一级菜单 + 弹幕按钮挪入新底栏
     ====================================================================== */
  var PANELS = { look: 'w72LyrLookPanel', gen: 'w72LyrGenPanel', phontr: 'w72LyrPhonTrPanel' };
  var BTNS = { look: 'w72BtnLook', gen: 'w72BtnGen', phontr: 'w72BtnPhonTr' };
  var cur = '';
  var curBtn = null;

  function ensureFoot(){
    var foot = $('lyricFoot');
    if (!foot) return false;
    var box = $('w72FootMain');
    if (!box){
      box = D.createElement('div');
      box.id = 'w72FootMain';
      box.className = 'w72-foot-main';
      box.setAttribute('role', 'group');
      box.setAttribute('aria-label', '歌词工具');
      box.innerHTML =
        '<button type="button" class="lyric-mini w72-fbtn" id="w72BtnLook" data-w72-open="look" aria-haspopup="dialog" aria-expanded="false">歌词外观</button>' +
        '<button type="button" class="lyric-mini w72-fbtn" id="w72BtnGen" data-w72-open="gen" aria-haspopup="dialog" aria-expanded="false">歌词内容生成</button>' +
        '<button type="button" class="lyric-mini w72-fbtn" id="w72BtnPhonTr" data-w72-open="phontr" aria-haspopup="dialog" aria-expanded="false">注音 · 译文</button>';
      foot.appendChild(box);
      var trs = box.querySelectorAll('[data-w72-open]');
      for (var i = 0; i < trs.length; i++){
        (function(b){
          on(b, 'click', function(e){
            try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
            togglePanel(b.getAttribute('data-w72-open'), b);
          });
        })(trs[i]);
      }
    } else if (box.parentNode !== foot){
      foot.appendChild(box);
    }
    /* 弹幕按钮挪入新底栏（节点搬移，原监听与右键快捷开关保留） */
    var dm = $('lfcDm');
    if (dm && dm.parentNode !== box){
      if (dm.classList && !dm.classList.contains('w72-fbtn')) dm.classList.add('w72-fbtn');
      box.appendChild(dm);
    }
    return true;
  }

  function popShell(id, title, bodyHtml){
    var p = $(id);
    if (p) return p;
    p = D.createElement('div');
    p.id = id;
    p.className = 'w72-ui-pop w72-lyr-pop';
    p.setAttribute('role', 'dialog');
    p.setAttribute('aria-modal', 'false');
    p.setAttribute('aria-hidden', 'true');
    p.setAttribute('aria-label', title);
    p.innerHTML =
      '<div class="w72-pop-head"><span class="w72-pop-title">' + title + '</span>' +
      '<button type="button" class="w72-pop-x" data-w72-close="1" aria-label="关闭" title="关闭（Esc）">×</button></div>' +
      '<div class="w72-pop-body">' + bodyHtml + '</div>';
    D.body.appendChild(p);
    on(p, 'click', function(e){ try{ e.stopPropagation(); }catch(_e){} });
    on(p, 'pointerdown', function(e){ try{ e.stopPropagation(); }catch(_e){} });
    var xs = p.querySelectorAll('[data-w72-close]');
    for (var i = 0; i < xs.length; i++){
      on(xs[i], 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        closePanel();
      });
    }
    return p;
  }

  function autoCurKey(){
    try{ return String((window.__bmMain && window.__bmMain.curKey) || ''); }catch(e){ return ''; }
  }
  function autoLyrApi(url, opt){
    return fetch(url, opt || {method:'GET', credentials:'same-origin'}).then(function(r){ return r.json(); });
  }
  function refreshAutoLyrStatus(force, textOverride){
    var st = $('w72AutoLyrStatus');
    var sel = $('w72AutoLyrBudget');
    var S = window.__w72AutoLyrState || (window.__w72AutoLyrState = {lastFetch:0, editing:false, polling:false});
    if (textOverride){ if (st) st.textContent = textOverride; return; }
    var now = Date.now();
    if (!force && now - S.lastFetch < 8000) return;
    S.lastFetch = now;
    var k = autoCurKey();
    autoLyrApi('/api/lyric/auto_policy/status' + (k ? '?key=' + encodeURIComponent(k) : ''))
      .then(function(d){
        if (!d || !d.ok) return;
        if (sel && !S.editing && d.cfg && d.cfg.budget && sel.value !== d.cfg.budget) sel.value = d.cfg.budget;
        var fpSel = $('w72ForceAIProv');
        if (fpSel && !S.provTouched && d.cfg){
          var ov = d.cfg.provider_order_override || [];
          var wantV = (ov.length && ov[0]) ? ov[0] : 'auto';
          if (fpSel.value !== wantV && fpSel.querySelector('option[value="' + wantV + '"]')) fpSel.value = wantV;
        }
        var spBtn = $('w72BtnStartProv');
        if (spBtn && fpSel){
          var isLocalSel = fpSel.selectedOptions && fpSel.selectedOptions[0] && fpSel.selectedOptions[0].getAttribute('data-local') === '1';
          var portOpen = isLocalSel && fpSel.selectedOptions[0].getAttribute('data-open') === '1';
          spBtn.style.display = (isLocalSel && !portOpen) ? '' : 'none';
        }
        if (!S.provOptsLoaded){
          S.provOptsLoaded = true;
          autoLyrApi('/api/lyric/auto_policy/mcp_providers?probe=0').then(function(pr){
            var ps = (pr && pr.providers) || [];
            var byId = {};
            for (var pi = 0; pi < ps.length; pi++) byId[ps[pi].id] = ps[pi];
            if (!fpSel) return;
            var opts = fpSel.querySelectorAll('option[data-local="1"]');
            for (var oi = 0; oi < opts.length; oi++){
              var info = byId[opts[oi].value];
              if (!info) continue;
              opts[oi].setAttribute('data-open', info.local_port_open ? '1' : '0');
              var baseTxt = opts[oi].textContent.split('（端口')[0].replace(/[（(](运行中|未启动)[）)]$/,'');
              opts[oi].textContent = baseTxt + (info.local_port_open ? '（运行中）' : '（未启动）');
            }
            if (fpSel.selectedOptions && fpSel.selectedOptions[0] && fpSel.selectedOptions[0].getAttribute('data-local') === '1'){
              var curOpen = fpSel.selectedOptions[0].getAttribute('data-open') === '1';
              if (spBtn) spBtn.style.display = curOpen ? 'none' : '';
            }
          }).catch(function(){});
        }
        var mp = d.media_policy;
        if (mp){
          var msel = $('w72MediaBudget');
          if (msel && !S.mediaEditing && mp.budget && msel.value !== mp.budget) msel.value = mp.budget;
          var minfo = $('w72MediaBudgetInfo');
          if (minfo){
            var asrL = (mp.asr && mp.asr.label) || '-';
            var sepL = (mp.sep && mp.sep.label) || '-';
            var sepAuto = (mp.sep && mp.sep.auto) ? '低置信自动补强' : '仅手动触发';
            minfo.textContent = '识别：' + asrL + ' ｜ 人声分离：' + sepL + '（' + sepAuto + '）';
            minfo.title = (((mp.asr && mp.asr.reason) || '') + '\n' + ((mp.sep && mp.sep.reason) || '')).trim();
          }
        }
        if (!st || S.polling) return;
        var netMap = {fast:'网络快', ok:'网络正常', slow:'网络较慢', offline:'离线/在线不可用'};
        var chain = (d.preview_chain_when_gate_triggers || []).slice(0, 2).join(' → ') || '纯规则直通';
        var tail = '';
        if (d.key_state){
          if (d.key_state.locked) tail = ' · 当前曲已锁定保护';
          else if (d.key_state.n_lines) tail = ' · 当前曲已有 ' + d.key_state.n_lines + ' 行';
        }
        var ovNow = (fpSel && !/^(auto|local_only|online_first)$/.test(fpSel.value)) ? [fpSel.value] : ((d.cfg && d.cfg.provider_order_override) || []);
        if (ovNow.length){
          var runningNow = d.local_running || [];
          st.textContent = '已指定介入模型：' + ovNow.join(' → ') + (runningNow.indexOf(ovNow[0]) >= 0 ? '（已在线，点生成即用它介入）' : '（未监听端口，可点「启动所选模型」拉起）') + ' · 指定模型时直接介入不受小门控拦截。';
        } else {
          st.textContent = '按需智能策略就绪（仅点「一键智能生成」时执行，不后台覆盖推荐原词）：自动择优模型（链：' + chain + ' · ' + (netMap[d.net_tier] || d.net_tier || '探测中') + tail + '）。';
        }
      }).catch(function(){
        if (st && !S.polling) st.textContent = '策略状态暂不可达，后台仍按原管线继续运行。';
      });
  }
  function jobDoneOk(r){ return !!(r && (r.ok || r.locked || r.manual_preserved)); }
  function pollAutoLyrJob(jobId, key, btn){
    var S = window.__w72AutoLyrState || (window.__w72AutoLyrState = {lastFetch:0});
    if (S.pollTimer) { try{ clearTimeout(S.pollTimer); }catch(e){} }
    S.polling = true;
    var deadline = Date.now() + 175000;
    function finishErr(msg){
      S.polling = false;
      if (btn){ btn.disabled = false; btn.textContent = '一键智能生成'; }
      refreshAutoLyrStatus(true, msg);
      toastSafe(msg, 3000);
    }
    var tick = function(){
      autoLyrApi('/api/lyric/auto_policy/job?job_id=' + encodeURIComponent(jobId))
        .then(function(d){
          var jb = d && d.job;
          if (!d || !d.ok || !jb){ finishErr('查询任务状态失败'); return; }
          if (jb.status === 'running'){
            var pct = jb.progress_pct != null ? jb.progress_pct : 10;
            refreshAutoLyrStatus(true, '正在自适应生成… ' + (jb.progress || '') + '（' + Math.round(pct) + '%）');
            if (Date.now() < deadline){ S.pollTimer = setTimeout(tick, 1200); }
            else finishErr('前台等待超时（后台仍在运行），可稍后打开面板刷新');
            return;
          }
          S.polling = false;
          if (btn){ btn.disabled = false; btn.textContent = '一键智能生成'; }
          var r = jb.result || {};
          if (jobDoneOk(r)){
            refreshAutoLyrStatus(true, (r.message || '已完成') + (r.elapsed_sec != null ? '（耗时 ' + r.elapsed_sec + 's）' : ''));
            toastSafe(r.message || '歌词处理完成', 3200);
            if (key && typeof window.loadLyric === 'function'){
              try{ window.loadLyric(key, {src:'auto'}); }catch(e){}
            }
            S.lastFetch = 0;
          } else {
            var msg = r.message || r.error || '生成未完成';
            refreshAutoLyrStatus(true, msg);
            toastSafe(msg, 3200);
          }
        }).catch(function(){ finishErr('轮询请求异常'); });
    };
    S.pollTimer = setTimeout(tick, 500);
  }

  function ensurePanels(){
    if (!D.body) return;
    /* 歌词外观 */
    var look = popShell('w72LyrLookPanel', '歌词外观',
      '<section class="w72-sec" data-w72-sec="font"><div class="w72-sec-t">字号大小</div><div class="w72-mount" data-w72-mount="font"></div></section>' +
      '<section class="w72-sec" data-w72-sec="fx"><div class="w72-sec-t">换句动效</div><div class="w72-mount" data-w72-mount="fx"></div></section>' +
      '<section class="w72-sec" data-w72-sec="color"><div class="w72-sec-t">颜色与描边</div><div class="w72-mount" data-w72-mount="color"></div></section>' +
      '<div class="w72-pop-foot"><button type="button" class="w72-btn" id="w72BtnHideLyr" title="隐藏首页歌词框（不影响全屏舞台字幕显示）">隐藏歌词</button><span class="w72-foot-note">字号 / 动效 / 配色实时生效并自动保存</span></div>');
    var hideBtn = $('w72BtnHideLyr');
    if (hideBtn && !hideBtn.__w72Bound){
      hideBtn.__w72Bound = true;
      on(hideBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var b = $('btnLyricHide');
        closePanel();
        if (b){ try{ b.click(); }catch(_e2){} }
      });
    }
    /* 歌词内容生成 */
    var gen = popShell('w72LyrGenPanel', '歌词内容生成',
      '<section class="w72-auto-lyr" id="w72AutoLyrBar" style="margin:0 0 10px;padding:9px 10px;border:1px solid rgba(140,190,255,.2);border-radius:10px;background:rgba(50,90,160,.10);">' +
        '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">' +
          '<span style="font-size:12px;font-weight:600;color:#dceaff;">自适应歌词引擎</span>' +
          '<select id="w72AutoLyrBudget" title="自动预算档：极省最少调用模型；自动按电脑与网络择优；质量优先增加复核" style="height:28px;border-radius:8px;border:1px solid rgba(140,190,255,.3);background:rgba(20,30,50,.85);color:#dceaff;font-size:12px;padding:0 6px;">' +
            '<option value="auto">预算：自动（默认）</option>' +
            '<option value="eco">预算：极省</option>' +
            '<option value="balanced">预算：均衡</option>' +
            '<option value="quality">预算：质量优先</option>' +
          '</select>' +
          '<button type="button" class="w72-btn" id="w72BtnAutoLyr" title="按当前电脑与网络的最优策略立即为本曲生成/刷新歌词；已固化或手动对轴歌词自动受保护不覆盖">一键智能生成</button>' +
        '</div>' +
        '<div class="w72-foot-note" id="w72AutoLyrStatus" style="margin-top:6px;line-height:1.5;">默认零操作：后台自动规则直通 + 疑难有限大模型纠偏，无需手动干预。</div>' +
        '<div style="margin-top:8px;padding-top:8px;border-top:1px dashed rgba(255,190,120,.32);">' +
          '<div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">' +
            '<button type="button" class="w72-btn" id="w72BtnForceAI" style="background:linear-gradient(135deg,#d97724,#b45309);color:#fff;font-weight:600;border-color:rgba(255,200,120,.45);" title="绕过规则直通门控：以最高媒体预算做人声分离+ASR，再强制调用大模型找词选句，护栏通过后真实写入并刷新当前歌词（P0 锁定曲不覆盖）">强制使用 AI 生成（最高预算）</button><label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;color:#ffd8a8;white-space:nowrap;" title="勾选：先做 AI 人声分离再识别（更准但更慢）；默认不勾选=直接 ASR，明显更快"><input type="checkbox" id="w72ForceAISep" style="margin:0;accent-color:#f59e0b;"> 人声分离</label>' +
            '<select id="w72ForceAIProv" title="介入的大语言模型：可选预设调用链，也可直接指定单个本地模型（最高 35B）或在线模型。指定后一键智能生成/强制AI均优先使用该模型" style="height:28px;border-radius:8px;border:1px solid rgba(255,190,120,.35);background:rgba(40,24,12,.9);color:#ffe3c2;font-size:12px;padding:0 5px;max-width:100%;">' +
              '<option value="auto">本地特化优先 → 在线兜底</option>' +
              '<option value="local_only">仅本地模型（Spark + MiniCPM）</option>' +
              '<option value="online_first">在线强模型优先（DeepSeek）</option>' +
              '<option value="local_qwen4_35b" data-local="1">指定模型：Qwen4-35B-A3B（35B 最高档 · 8091）</option>' +
              '<option value="local_qwen35_9b" data-local="1">指定模型：Qwen3.5-9B（18104）</option>' +
              '<option value="local_qwen35_4b" data-local="1">指定模型：Qwen3.5-4B（18102）</option>' +
              '<option value="local_qwen3_4b" data-local="1">指定模型：Qwen3-4B（18101）</option>' +
              '<option value="local_qwen35_2b" data-local="1">指定模型：Qwen3.5-2B（18103）</option>' +
              '<option value="local_minicpm5_2b_q8" data-local="1">指定模型：MiniCPM5-2B（18202）</option>' +
              '<option value="local_spark_1_7b" data-local="1">指定模型：Spark-X2.6-1.7B（18205）</option>' +
              '<option value="local_minicpm5_1b_q4" data-local="1">指定模型：MiniCPM5-1B（18206）</option>' +
              '<option value="online_ling">指定在线模型：Ling-3.3-flash</option>' +
              '<option value="online_deepseek">指定在线模型：DeepSeek</option>' +
              '<option value="custom_glm">指定在线模型：GLM-4-Flash</option>' +
            '</select>' +
            '<button type="button" class="w72-btn" id="w72BtnStartProv" style="display:none;height:28px;font-size:12px;" title="启动当前下拉框选中的本地模型服务（调用已有模型部署接口；已在运行则直接返回，不重复拉起）">启动所选模型</button>' +
            '<button type="button" class="w72-btn" id="w72BtnForcePlayLine" style="display:none;" title="跳到本次修正的第一处歌词并播放，直接听效果">播放到首处修正</button>' +
          '</div>' +
          '<div class="w72-foot-note" id="w72ForceAIStatus" style="margin-top:5px;line-height:1.45;color:#ffd8a8;">默认直接 ASR + 大模型找词选句（人声分离改为旁边勾选项，默认不勾以提速）；结果真实写入并立即在上方歌词框呈现。</div>' +
          '<div id="w72ForceAIDiff" style="display:none;margin-top:6px;max-height:200px;overflow:auto;font-size:12px;line-height:1.5;background:rgba(15,23,42,.65);border-radius:8px;padding:7px 8px;"></div>' +
        '</div>' +
      '</section>' +
      '<section class="w72-media-budget" id="w72MediaBudgetBar" style="margin:0 0 10px;padding:9px 10px;border:1px solid rgba(120,215,190,.22);border-radius:10px;background:rgba(40,120,100,.10);">' +
        '<div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">' +
          '<span style="font-size:12px;font-weight:600;color:#d8f5ea;">媒体算力（识别/分离）</span>' +
          '<select id="w72MediaBudget" title="非大语言模型（语音识别 ASR 与人声分离）算力预算：默认自动按显卡/内存/CPU 自动选模型与设备" style="height:28px;border-radius:8px;border:1px solid rgba(120,215,190,.32);background:rgba(18,36,32,.88);color:#dcf7ee;font-size:12px;padding:0 6px;">' +
            '<option value="auto">媒体预算：自动</option>' +
            '<option value="eco">媒体预算：极省 CPU</option>' +
            '<option value="balanced">媒体预算：均衡 GPU</option>' +
            '<option value="quality">媒体预算：质量优先</option>' +
          '</select>' +
          '<button type="button" class="w72-btn" id="w72BtnMediaSep" title="对当前曲目执行人声分离并在纯净人声轨上做语音识别；模型与设备按上方媒体预算自动选择；不覆盖现有歌词">分离人声并识别</button>' +
        '</div>' +
        '<div class="w72-foot-note" id="w72MediaBudgetInfo" style="margin-top:6px;line-height:1.5;">自动按电脑显卡/CPU 择优选择 ASR 模型与分离强度，无需手动选模型。</div>' +
        '<div class="w72-foot-note" id="w72MediaSepStatus" style="margin-top:4px;line-height:1.45;display:none;color:#aee9d2;"></div>' +
      '</section>' +
      '<div class="w72-mount w72-mount-gen" data-w72-mount="gen"></div>' +
      '<div class="w72-gen-extra">' +
        '<button type="button" class="w72-btn" id="w72BtnBorrow" title="纯音乐借词：借用对应原曲歌词文本，按本曲自身节奏打时间轴">借词打轴</button>' +
        '<button type="button" class="w72-btn" id="w72BtnUndo" title="撤销误点固化：恢复到固化前的歌词状态">撤销固化</button>' +
      '</div>');
    var borrowBtn = $('w72BtnBorrow');
    if (borrowBtn && !borrowBtn.__w72Bound){
      borrowBtn.__w72Bound = true;
      on(borrowBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var b = $('bmBgmRhythmBtn');
        closePanel();
        if (b){ try{ b.click(); }catch(_e2){} } else toastSafe('借词打轴组件尚未就绪', 2200);
      });
    }
    var undoBtn = $('w72BtnUndo');
    if (undoBtn && !undoBtn.__w72Bound){
      undoBtn.__w72Bound = true;
      on(undoBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var u = $('w15aUndoConfirm');
        if (!u || !u.classList.contains('show')){ toastSafe('当前歌词未固化，无需撤销', 2200); return; }
        closePanel();
        try{ u.click(); }catch(_e2){}
      });
    }
    /* 自适应歌词一键生成条（默认零操作自动模式 + 一键手动触发） */
    var autoSel = $('w72AutoLyrBudget');
    var autoBtn = $('w72BtnAutoLyr');
    if (autoSel && !autoSel.__w72Bound){
      autoSel.__w72Bound = true;
      on(autoSel, 'change', function(){
        var S = window.__w72AutoLyrState || (window.__w72AutoLyrState = {lastFetch:0});
        S.editing = true;
        autoLyrApi('/api/lyric/auto_policy/config', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({budget: autoSel.value})
        }).then(function(d){
          S.editing = false;
          if (d && d.ok){ toastSafe('歌词生成预算档已保存', 1800); refreshAutoLyrStatus(true); }
          else toastSafe('预算档保存失败，请稍后重试', 2200);
        }).catch(function(){ S.editing = false; toastSafe('预算档保存失败', 2200); });
      });
    }
    var mBudgetSel = $('w72MediaBudget');
    var mSepBtn = $('w72BtnMediaSep');
    if (mBudgetSel && !mBudgetSel.__w72Bound){
      mBudgetSel.__w72Bound = true;
      on(mBudgetSel, 'change', function(){
        var S = window.__w72AutoLyrState || (window.__w72AutoLyrState = {lastFetch:0});
        S.mediaEditing = true;
        autoLyrApi('/api/lyric/auto_policy/media_policy', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({budget: mBudgetSel.value})
        }).then(function(d){
          S.mediaEditing = false;
          if (d && d.ok){
            S.lastFetch = 0;
            toastSafe('媒体算力预算已保存（' + ((d.media_policy && d.media_policy.asr && d.media_policy.asr.label) || d.budget) + '）', 2600);
            refreshAutoLyrStatus(true);
          } else toastSafe('媒体预算保存失败，请稍后重试', 2200);
        }).catch(function(){ S.mediaEditing = false; toastSafe('媒体预算保存失败', 2200); });
      });
    }
    if (mSepBtn && !mSepBtn.__w72Bound){
      mSepBtn.__w72Bound = true;
      on(mSepBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        if (mSepBtn.disabled){ toastSafe('人声分离识别正在进行中，请稍候…', 2000); return; }
        var k = autoCurKey();
        if (!k){ toastSafe('请先选中或播放一首歌', 2200); return; }
        var sstat = $('w72MediaSepStatus');
        mSepBtn.disabled = true;
        mSepBtn.textContent = '分离识别中…';
        if (sstat){
          sstat.style.display = 'block';
          sstat.textContent = '正在自动选模型并分离人声 → 纯净人声识别（约 30~180 秒，长歌首次较慢）…';
        }
        autoLyrApi('/api/lyric/auto_policy/media_sep', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({key: k, force: true})
        }).then(function(d){
          mSepBtn.disabled = false;
          mSepBtn.textContent = '分离人声并识别';
          var ms = (d && d.media_sep) || {};
          var msg = (d && (d.message || d.error)) || '分离人声识别请求异常';
          if (sstat){
            var extra = '';
            if (ms.ok && ms.lines_preview && ms.lines_preview.length){
              extra = '；例：' + ms.lines_preview.slice(0, 2).map(function(x){ return String(x[1] || ''); }).join(' / ');
            }
            sstat.textContent = msg + extra;
          }
          toastSafe(msg, 3600);
          refreshAutoLyrStatus(true);
        }).catch(function(){
          mSepBtn.disabled = false;
          mSepBtn.textContent = '分离人声并识别';
          if (sstat) sstat.textContent = '网络请求失败或超时（后台任务可能仍在收尾，可稍后重试）';
          toastSafe('分离人声识别网络请求失败', 2600);
        });
      });
    }
    if (autoBtn && !autoBtn.__w72Bound){
      autoBtn.__w72Bound = true;
      on(autoBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var S = window.__w72AutoLyrState || (window.__w72AutoLyrState = {lastFetch:0});
        if (S.polling){ toastSafe('正在生成中，请稍候…', 2000); return; }
        var k = autoCurKey();
        if (!k){ toastSafe('请先选中或播放一首歌', 2200); return; }
        autoBtn.disabled = true;
        autoBtn.textContent = '生成中…';
        refreshAutoLyrStatus(true, '正在启动一键自适应生成…');
        autoLyrApi('/api/lyric/auto_policy/one_click', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({key: k, budget: autoSel ? autoSel.value : 'auto'})
        }).then(function(d){
          if (d && d.ok && d.job_id){ pollAutoLyrJob(d.job_id, k, autoBtn); }
          else{
            autoBtn.disabled = false; autoBtn.textContent = '一键智能生成';
            var msg = (d && d.error) ? String(d.error) : '启动失败';
            refreshAutoLyrStatus(true, msg); toastSafe(msg, 2600);
          }
        }).catch(function(){
          autoBtn.disabled = false; autoBtn.textContent = '一键智能生成';
          refreshAutoLyrStatus(true, '网络请求失败，未启动生成'); toastSafe('网络请求失败', 2200);
        });
      });
    }
    /* 强制使用 AI 生成（最高预算全流程）：独立状态机，完成后真实刷新歌词框并可跳转首处修正播放 */
    var forceAIBtn = $('w72BtnForceAI');
    var forceProvSel = $('w72ForceAIProv');
    var forcePlayBtn = $('w72BtnForcePlayLine');
    function faEsc(x){
      return String(x == null ? '' : x).replace(/[&<>"']/g, function(c){
        return {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c];
      });
    }
    function faLineDiffHtml(b, a){
      var i = 0, n = Math.min(b.length, a.length);
      while (i < n && b.charAt(i) === a.charAt(i)) i++;
      var j = 0;
      while (j < (n - i) && b.charAt(b.length - 1 - j) === a.charAt(a.length - 1 - j)) j++;
      var pre = b.slice(0, i), suf = (j > 0 ? b.slice(b.length - j) : '');
      var bm = b.slice(i, b.length - j), am = a.slice(i, a.length - j);
      var left = faEsc(pre) + (bm ? '<span style="color:#ff9b9b;text-decoration:line-through;">' + faEsc(bm) + '</span>' : '') + faEsc(suf);
      var right = faEsc(pre) + (am ? '<span style="color:#7ef0b0;font-weight:600;">' + faEsc(am) + '</span>' : '') + faEsc(suf);
      return {b: left, a: right};
    }
    function faRenderDiff(r){
      var box = $('w72ForceAIDiff');
      if (!box) return;
      var ds = (r && r.diff_samples) || [];
      if (!ds.length){
        box.style.display = 'block';
        box.innerHTML = '<div style="color:#cbd5e1;">本次写回歌词与原词文本逐行一致（共 ' + faEsc(r.n_lines) + ' 行，模型完成了版本/时间轴确认）。</div>';
        return;
      }
      var baseLabel = (Number(r.n_lines_before) > 0) ? '原歌词缓存' : '人声 ASR 识别粗稿';
      var html = '<div style="color:#cbd5e1;margin-bottom:4px;">改前（' + baseLabel + '） → 改后（LLM 命中线上原词）· 节选 ' + ds.length + ' 处差异：</div>';
      for (var i = 0; i < ds.length; i++){
        var d = ds[i];
        var pair = faLineDiffHtml(String(d.before || ''), String(d.after || ''));
        var mm = Math.floor(Number(d.t || 0) / 60), ss = String(Math.floor(Number(d.t || 0) % 60)).padStart(2, '0');
        html += '<div style="margin-bottom:5px;padding-bottom:4px;border-bottom:1px solid rgba(148,163,184,.12);">' +
          '<div style="font-size:11px;color:#94a3b8;">[' + mm + ':' + ss + '] ' + faEsc(d.kind || '') + '</div>' +
          '<div>' + pair.b + '</div>' +
          '<div>' + pair.a + '</div>' +
          '</div>';
      }
      box.style.display = 'block';
      box.innerHTML = html;
    }
    function faResetBtn(){
      var FS = window.__w72ForceAIState || (window.__w72ForceAIState = {polling:false});
      FS.polling = false;
      if (forceAIBtn){ forceAIBtn.disabled = false; forceAIBtn.textContent = '强制使用 AI 生成（最高预算）'; }
    }
    function faPollJob(jobId, key){
      var FS = window.__w72ForceAIState || (window.__w72ForceAIState = {});
      if (FS.pollTimer){ try{ clearTimeout(FS.pollTimer); }catch(e){} }
      FS.polling = true;
      var deadline = Date.now() + 480000;
      var st = $('w72ForceAIStatus');
      var tick = function(){
        autoLyrApi('/api/lyric/auto_policy/force_ai_job?job_id=' + encodeURIComponent(jobId))
          .then(function(d){
            var jb = d && d.job;
            if (!d || !d.ok || !jb){
              faResetBtn();
              if (st) st.textContent = '查询强制 AI 任务状态失败（后台可能仍在收尾）';
              return;
            }
            if (jb.status === 'running'){
              if (st) st.textContent = '强制 AI 进行中：' + (jb.progress || '处理中…') + '（' + Math.round(jb.progress_pct || 0) + '%）';
              if (Date.now() < deadline){
                FS.pollTimer = setTimeout(tick, 1500);
              } else {
                faResetBtn();
                if (st) st.textContent = '前台等待超时，后台任务仍在运行；稍后重新打开面板或重新查询即可查看结果。';
              }
              return;
            }
            faResetBtn();
            var r = jb.result || {};
            if (r.locked){
              if (st) st.textContent = r.message || '该曲歌词已锁定保护，未做覆盖';
              toastSafe('已锁定保护：未覆盖当前歌词', 3200);
              return;
            }
            if (r.written && r.ok){
              try{ if (typeof lyricCache !== 'undefined' && lyricCache && lyricCache.delete) lyricCache.delete(key); }catch(e1){}
              try{ if (typeof lyricSrcPref !== 'undefined' && lyricSrcPref) delete lyricSrcPref[key]; }catch(e2){}
              try{ window.loadLyric(key, {}); }catch(e3){}
              var firstT = (r.diff_samples && r.diff_samples.length) ? Number(r.diff_samples[0].t || 0) : null;
              FS.firstFixT = firstT;
              if (forcePlayBtn && firstT != null){
                forcePlayBtn.style.display = '';
                forcePlayBtn.dataset.key = key;
              }
              var failN = 0;
              if (r.trace && r.trace.llm_attempts){
                for (var i = 0; i < r.trace.llm_attempts.length - 1; i++) failN++;
              }
              if (st){
                st.textContent = r.message + '（耗时 ' + r.elapsed_sec + 's' +
                  (failN > 0 ? '，前 ' + failN + ' 个模型未通过后自动切换' : '') +
                  '；ASR 粗稿 ' + (r.asr_n_lines || 0) + ' 行 → 写回 ' + (r.n_lines || 0) + ' 行）';
              }
              faRenderDiff(r);
              refreshAutoLyrStatus(true);
              toastSafe('AI 已接管并写入歌词（' + (r.llm_provider_label || r.llm_provider_used || '').slice(0, 18) + '）', 3600);
            } else {
              if (st){
                var att = (r.trace && r.trace.llm_attempts) || [];
                var detail = att.slice(0, 3).map(function(a){ return (a.provider || '') + ':' + (a.status || '') + (a.reason ? '(' + a.reason + ')' : ''); }).join('；');
                st.textContent = (r.message || r.error || '强制 AI 未产出可写回歌词') + (detail ? '【' + detail + '】' : '');
              }
              toastSafe(r.message || r.error || '强制 AI 未完成写回', 4200);
            }
          }).catch(function(){
            faResetBtn();
            if (st) st.textContent = '轮询强制 AI 状态网络异常';
          });
      };
      FS.pollTimer = setTimeout(tick, 1000);
    }
    if (forceProvSel && !forceProvSel.__w72Bound){
      forceProvSel.__w72Bound = true;
      on(forceProvSel, 'change', function(){
        var S = window.__w72AutoLyrState || (window.__w72AutoLyrState = {lastFetch:0});
        S.provTouched = true;
        S.provEditing = true;
        var pv = String(forceProvSel.value || 'auto');
        var isPreset = /^(auto|local_only|online_first)$/.test(pv);
        autoLyrApi('/api/lyric/auto_policy/config', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({provider_order_override: isPreset ? [] : [pv]})
        }).then(function(d){
          S.provEditing = false;
          if (d && d.ok){
            try{ if (d.cfg) localStorage.setItem('bm_lyric_auto_cfg', JSON.stringify(d.cfg)); }catch(_ls1){}
            toastSafe(isPreset ? '已恢复自动择优模型链' : '已指定介入模型：' + pv + '（一键生成与强制AI均生效）', 2600);
            refreshAutoLyrStatus(true);
          } else {
            toastSafe('模型选择保存失败：' + ((d && d.error) || ''), 2600);
          }
        }).catch(function(){ S.provEditing = false; toastSafe('模型选择保存网络异常', 2600); });
      });
    }
    var startProvBtn = $('w72BtnStartProv');
    if (startProvBtn && !startProvBtn.__w72Bound){
      startProvBtn.__w72Bound = true;
      on(startProvBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var pv = forceProvSel ? forceProvSel.value : '';
        if (!pv || /^(auto|local_only|online_first)$/.test(pv)) return;
        startProvBtn.disabled = true;
        var oldTxt = startProvBtn.textContent;
        startProvBtn.textContent = '模型启动中…';
        autoLyrApi('/api/lyric/auto_policy/mcp_model_action', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify({id: pv, action: 'ensure'})
        }).then(function(d){
          startProvBtn.disabled = false;
          startProvBtn.textContent = oldTxt;
          if (d && d.ok){
            toastSafe(d.already_running ? '该模型已在运行' : (d.note || '模型服务启动完成'), d.started_via_hint ? 5200 : 2600);
          } else {
            toastSafe('启动未完成：' + ((d && (d.hint || d.note || d.error || d.reason || d.message)) || '请检查模型权重/端口'), 5200);
          }
          refreshAutoLyrStatus(true);
        }).catch(function(){
          startProvBtn.disabled = false;
          startProvBtn.textContent = oldTxt;
          toastSafe('启动请求超时或网络异常（大模型加载较慢，可稍后再看运行状态）', 4000);
          refreshAutoLyrStatus(true);
        });
      });
    }
    if (forceAIBtn && !forceAIBtn.__w72Bound){
      forceAIBtn.__w72Bound = true;
      on(forceAIBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var FS = window.__w72ForceAIState || (window.__w72ForceAIState = {});
        if (FS.polling){ toastSafe('强制 AI 全流程正在运行中，请稍候…', 2200); return; }
        var k = autoCurKey();
        if (!k){ toastSafe('请先选中或播放一首歌', 2200); return; }
        forceAIBtn.disabled = true;
        forceAIBtn.textContent = '强制 AI 生成中…';
        if (forcePlayBtn) forcePlayBtn.style.display = 'none';
        var diffBox = $('w72ForceAIDiff'); if (diffBox) diffBox.style.display = 'none';
        var st = $('w72ForceAIStatus');
        var sepOn = !!(document.getElementById('w72ForceAISep') && document.getElementById('w72ForceAISep').checked);
        if (st) st.textContent = sepOn ? '正在启动强制 AI 全流程（人声分离 → ASR → 大模型找词）…' : '正在启动强制 AI 快速全流程（直接 ASR → 大模型找词，跳过人声分离）…';
        autoLyrApi('/api/lyric/auto_policy/force_ai', {
          method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'},
          body: JSON.stringify((function(){
            var pv = forceProvSel ? forceProvSel.value : 'auto';
            var isPreset = /^(auto|local_only|online_first)$/.test(pv);
            return {
              key: k, media_budget: 'quality',
              use_sep: !!(document.getElementById('w72ForceAISep') && document.getElementById('w72ForceAISep').checked),
              provider_preset: isPreset ? pv : 'auto',
              provider: isPreset ? '' : pv
            };
          })())
        }).then(function(d){
          if (d && d.ok && d.job_id){ faPollJob(d.job_id, k); }
          else{
            faResetBtn();
            var msg = (d && (d.message || d.error)) || '强制 AI 启动失败';
            if (st) st.textContent = msg;
            toastSafe(msg, 3000);
          }
        }).catch(function(){
          faResetBtn();
          if (st) st.textContent = '强制 AI 启动网络请求失败';
          toastSafe('强制 AI 启动网络请求失败', 2600);
        });
      });
    }
    if (forcePlayBtn && !forcePlayBtn.__w72Bound){
      forcePlayBtn.__w72Bound = true;
      on(forcePlayBtn, 'click', function(e){
        try{ e.preventDefault(); e.stopPropagation(); }catch(_e){}
        var FS = window.__w72ForceAIState || {};
        try{
          var a = document.querySelector('audio');
          if (a){
            if (FS.firstFixT != null) a.currentTime = Math.max(0, Number(FS.firstFixT) - 0.3);
            var p = a.play();
            if (p && p.catch) p.catch(function(){});
            toastSafe('已跳转到修正处播放，可直接对照上方歌词听效果', 2800);
          }
        }catch(_e2){}
      });
    }

    /* 注音 · 译文 */
    popShell('w72LyrPhonTrPanel', '注音 · 译文',
      '<section class="w72-sec" data-w72-sec="phon"><div class="w72-sec-t">注音</div><div class="w72-mount" data-w72-mount="phon"></div></section>' +
      '<section class="w72-sec" data-w72-sec="tr"><div class="w72-sec-t">译文对照</div><div class="w72-mount" data-w72-mount="tr"></div></section>');
    /* 面板内容异步变化（内嵌模块晚到/展开）时自动重新贴靠 */
    if (window.ResizeObserver && !window.__w72Fix3Ro){
      try{
        var ro = new ResizeObserver(function(){ schedulePos(); });
        window.__w72Fix3Ro = ro;
        var ids = [PANELS.look, PANELS.gen, PANELS.phontr];
        for (var k = 0; k < ids.length; k++){
          var pp = $(ids[k]);
          if (pp && !pp.__w72Ro){ pp.__w72Ro = true; try{ ro.observe(pp); }catch(_e4){} }
        }
      }catch(_e5){}
    }
  }

  /* 把原 #lyricCatPop 的分类内容（含原监听器）搬到面板 mount 内 */
  function pullCat(cat, srcId, mount){
    if (!mount) return;
    while (mount.firstChild) mount.removeChild(mount.firstChild);
    var src = $(srcId);
    if (!src){ mount.innerHTML = '<div class="w72-miss">该设置模块尚未就绪</div>'; return; }
    try{ src.click(); }catch(e){}
    var pop = $('lyricCatPop');
    if (!pop){ mount.innerHTML = '<div class="w72-miss">该设置模块尚未就绪</div>'; return; }
    while (pop.firstChild) mount.appendChild(pop.firstChild);
    try{ pop.classList.add('hidden'); }catch(_e){}
    var heads = mount.querySelectorAll('.lcp-head');
    for (var i = 0; i < heads.length; i++){
      if (heads[i] && heads[i].parentNode) heads[i].parentNode.removeChild(heads[i]);
    }
    try{
      var olds = D.querySelectorAll('.bm-num-popedit');
      for (var j = 0; j < olds.length; j++){ try{ olds[j].remove(); }catch(_e2){} }
    }catch(_e3){}
  }

  function fillLook(p){
    if (!p) return;
    pullCat('font', 'lfcFont', p.querySelector('[data-w72-mount="font"]'));
    pullCat('fx', 'lfcFx', p.querySelector('[data-w72-mount="fx"]'));
    pullCat('color', 'lfcColor', p.querySelector('[data-w72-mount="color"]'));
  }

  function updateGenExtra(){
    var p = $(PANELS.gen);
    if (!p) return;
    var u = $('w15aUndoConfirm');
    var ob = $('w72BtnUndo');
    if (!ob) return;
    var can = !!(u && u.classList && u.classList.contains('show'));
    ob.disabled = !can;
    if (can) ob.classList.remove('w72-disabled'); else ob.classList.add('w72-disabled');
    ob.title = can ? '撤销误点固化：恢复到固化前的歌词状态' : '当前歌词未固化，无需撤销';
  }

  function fillGen(p){
    if (!p) return;
    var mount = p.querySelector('[data-w72-mount="gen"]');
    if (!mount) return;
    try{
      if (window.__bmW2Lyric && typeof window.__bmW2Lyric.open === 'function') window.__bmW2Lyric.open();
    }catch(e){}
    var cp = $('bmLyricConsolePanel');
    if (cp && cp.parentNode !== mount) mount.appendChild(cp);
    updateGenExtra();
  }

  function fillPhonTr(p){
    if (!p) return;
    var pm = p.querySelector('[data-w72-mount="phon"]');
    if (pm) pullCat('phon', 'lfcPhon', pm);
    var trMount = p.querySelector('[data-w72-mount="tr"]');
    if (!trMount) return;
    var tp = $('bmTrPop');
    if (!tp || tp.classList.contains('hidden')){
      var t = $('lfcTr');
      if (t){ try{ t.click(); }catch(e){} }
    }
    tp = $('bmTrPop');
    if (tp){
      try{ tp.classList.remove('hidden'); }catch(_e){}
      if (tp.parentNode !== trMount) trMount.appendChild(tp);
      pinTrPop(tp, trMount);
    } else {
      trMount.innerHTML = '<div class="w72-miss">译文对照模块尚未就绪</div>';
    }
  }

  /* 页面里「全屏弹层迁移」逻辑会在 600ms 兜底里把非 body 直属的弹层搬回 body；
     这里用不可配置的原始父节点标记，让它稳定留在本面板的 mount 内 */
  function pinTrPop(tp, mount){
    if (!tp || !mount) return;
    try{
      var d1 = Object.getOwnPropertyDescriptor(tp, '_bmOrigParent');
      if (!d1 || d1.configurable){
        Object.defineProperty(tp, '_bmOrigParent', { value: mount, writable: true, configurable: false, enumerable: false });
      }
      var d2 = Object.getOwnPropertyDescriptor(tp, '_bmOrigNext');
      if (!d2 || d2.configurable){
        Object.defineProperty(tp, '_bmOrigNext', { value: null, writable: true, configurable: false, enumerable: false });
      }
    }catch(_e){}
  }

  /* ======================================================================
     3) 面板开合 / 定位 / 统一交互（点一次展开，再点收起；外部点击与 Esc 收起）
     ====================================================================== */
  function viewport(){
    var de = D.documentElement || {};
    return { w: window.innerWidth || de.clientWidth || 1280, h: window.innerHeight || de.clientHeight || 720 };
  }

  function repositionNow(){
    if (!cur) return;
    var p = $(PANELS[cur]);
    if (p) positionPanel(p, curBtn || $(BTNS[cur]));
  }

  function positionPanel(p, btn){
    if (!p) return;
    var vp = viewport();
    var maxH = Math.max(200, Math.min(vp.h - 24, Math.round(vp.h * 0.72)));
    p.style.maxHeight = maxH + 'px';
    /* 用 offsetWidth/offsetHeight 取未变换的布局尺寸（关闭态有 scale/translate） */
    var pw = Math.round(p.offsetWidth) || Math.min(440, vp.w - 20);
    var ph = Math.min(maxH, Math.round(p.offsetHeight) || 300);
    var r = btn ? btn.getBoundingClientRect() : null;
    var left, top;
    if (r && (r.width || r.height)){
      left = r.left + r.width / 2 - pw / 2;
      top = r.top - ph - 10;
      if (top < 10) top = Math.min(r.bottom + 10, Math.max(10, vp.h - ph - 10));
    } else {
      left = (vp.w - pw) / 2;
      top = (vp.h - ph) / 2;
    }
    left = Math.max(10, Math.min(vp.w - pw - 10, left));
    top = Math.max(10, Math.min(vp.h - ph - 10, top));
    p.style.left = Math.round(left) + 'px';
    p.style.top = Math.round(top) + 'px';
  }

  function closePanel(){
    if (!cur) return;
    var name = cur;
    var p = $(PANELS[name]);
    var btn = curBtn || $(BTNS[name]);
    cur = '';
    curBtn = null;
    if (p){ p.classList.remove('w72-open'); p.setAttribute('aria-hidden', 'true'); }
    if (btn){ btn.classList.remove('on'); btn.setAttribute('aria-expanded', 'false'); }
    if (name === 'gen'){
      try{ if (window.__bmW2Lyric && typeof window.__bmW2Lyric.close === 'function') window.__bmW2Lyric.close(); }catch(e){}
    }
    if (name === 'phontr'){
      var tp = $('bmTrPop');
      if (tp){ try{ tp.classList.add('hidden'); }catch(e){} }
    }
  }

  function togglePanel(name, btn){
    if (!name || !PANELS[name]) return;
    if (cur === name){ closePanel(); return; }
    if (cur) closePanel();
    ensurePanels();
    var p = $(PANELS[name]);
    if (!p) return;
    cur = name;
    curBtn = btn || $(BTNS[name]);
    try{
      if (name === 'look') fillLook(p);
      else if (name === 'gen'){ fillGen(p); try{ refreshAutoLyrStatus(false); }catch(_eA){} }
      else if (name === 'phontr') fillPhonTr(p);
    }catch(e){}
    p.classList.add('w72-open');
    p.setAttribute('aria-hidden', 'false');
    if (curBtn){
      curBtn.classList.add('on');
      curBtn.setAttribute('aria-expanded', 'true');
    }
    positionPanel(p, curBtn);
    /* 内嵌模块内容异步补齐会改变面板高度，开合后多轮重新贴靠触发按钮 */
    repositionNow();
    if (window.requestAnimationFrame) requestAnimationFrame(repositionNow);
    var reDs = [60, 160, 320, 520];
    for (var ri = 0; ri < reDs.length; ri++){ setTimeout(repositionNow, reDs[ri]); }
  }

  /* 外部按下 / 点击：只收起自己的面板；相机点击（capture）先于页面内其它处理器 */
  on(D, 'pointerdown', function(e){
    if (!cur) return;
    var t = e && e.target;
    if (!t || !t.closest) return;
    if (t.closest('.w72-ui-pop')) return;
    if (t.closest('[data-w72-open]')) return;
    if (t.closest('#lfcDm')) return;
    closePanel();
  }, true);

  /* Esc：拦截在 window 捕获阶段，避免同时关掉面板内嵌的原生浮层造成状态错位 */
  on(window, 'keydown', function(e){
    if (!e || (e.key !== 'Escape' && e.key !== 'Esc')) return;
    if (cur){
      try{ e.preventDefault(); }catch(_e){}
      try{ e.stopPropagation(); }catch(_e2){}
      closePanel();
      return;
    }
    /* 一级菜单未开时，Esc 也收起底栏的弹幕设置浮层，保持统一收起手感 */
    var dm = $('dmPop');
    if (dm && !dm.classList.contains('hidden')){
      var c = $('dmPopClose');
      if (c){ try{ c.click(); }catch(_e3){} }
    }
  }, true);

  var rafPend = false;
  function schedulePos(){
    if (!cur || rafPend) return;
    rafPend = true;
    var run = function(){
      rafPend = false;
      if (!cur) return;
      var p = $(PANELS[cur]);
      if (p) positionPanel(p, curBtn || $(BTNS[cur]));
    };
    if (window.requestAnimationFrame) requestAnimationFrame(run); else setTimeout(run, 16);
  }
  on(window, 'resize', schedulePos);
  on(window, 'scroll', schedulePos, true);

  /* ======================================================================
     4) 启动（幂等，多轮补齐晚到元素）
     ====================================================================== */
  function boot(){
    try{ ensureFoot(); }catch(e){}
    try{ ensurePanels(); }catch(e){}   /* popShell 已存在时直接返回，不会重建 */
    try{ tryMigrateBgVis(); }catch(e){}
  }
  if (D.body) boot();
  on(D, 'DOMContentLoaded', boot);
  var ticks = [80, 250, 600, 1100, 1800, 2600, 3600, 4800, 6500, 9000];
  for (var ti = 0; ti < ticks.length; ti++){ setTimeout(boot, ticks[ti]); }
  setInterval(function(){
    if (cur === 'gen'){ try{ updateGenExtra(); refreshAutoLyrStatus(false); }catch(e){} }
  }, 900);

  window.__w72Fix3 = {
    open: function(name){ var b = $(BTNS[name]); if (b) b.click(); },
    close: closePanel,
    current: function(){ return cur; },
    isOpen: function(){ return !!cur; },
    panels: PANELS,
    clickAutoLyr: function(){ var b = $('w72BtnAutoLyr'); if (b) b.click(); return !!b; },
    clickForceAI: function(){ var b = $('w72BtnForceAI'); if (b) b.click(); return !!b; },
    refreshAutoLyr: function(force){ refreshAutoLyrStatus(!!force); }
  };
})();

