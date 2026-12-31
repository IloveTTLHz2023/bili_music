
(function(){
  /* 幂等守卫：片段被反复注入 / 合入页面后只初始化一次 */
  if (window.__bmW10Init) return;
  window.__bmW10Init = true;
  'use strict';

  var VERSION = 'w10-1.0';
  var LS = {
    get: function(k, d){ try{ var v = localStorage.getItem(k); return v == null ? d : JSON.parse(v); }catch(e){ return d; } },
    setRaw: function(k, v){ try{ localStorage.setItem(k, JSON.stringify(v)); }catch(e){} }
  };
  var STATE = {
    ready: false,
    errors: [],
    curCat: 'look',
    panelOpen: false,
    moreOpen: false,
    autoMixFixed: [],
    avatarMode: '',
    layoutOpened: 0,
    lastSyncAt: 0
  };

  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function qsa(sel, root){ try{ return Array.prototype.slice.call((root || document).querySelectorAll(sel)); }catch(e){ return []; } }
  function esc(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
  function logErr(e){ try{ STATE.errors.push(String((e && e.message) || e || 'err')); if (STATE.errors.length > 30) STATE.errors.shift(); }catch(e2){} }

  /* ======================================================================
     A. 取消「每 20 秒自动轮换（auto_mix）」的突兀封面/背景特效切换
     - 已保存的 auto_mix 迁移成固定款（外圈→wmp_bars_waves，背景→ncs_neon），并同步下拉与内存状态；
     - 之后在任何下拉里再选 auto_mix 都会被拦下改成固定款；选项文案不再提示 20 秒轮换。
     ====================================================================== */
  var AUTO_FIX = { ringStyle: 'mc_ring', bgFxStyle: 'ncs_neon', style: 'mc_ring', stage_art: 'mc_ring' };
  function rewriteAutoMixOptionLabels(){
    qsa('select option[value="auto_mix"]').forEach(function(opt){
      var nt = '精选与经典（自动轮换已取消，固定精选款）';
      if (opt.textContent !== nt) opt.textContent = nt;
    });
  }
  function fixAutoMixSelects(){
    qsa('select').forEach(function(sel){
      if (sel.value !== 'auto_mix') return;
      var key = sel.getAttribute('data-lsel') || '';
      var nv = AUTO_FIX[key] || 'wmp_bars_waves';
      sel.value = nv;
      STATE.autoMixFixed.push((sel.id || key || 'select') + ':auto_mix->' + nv);
      try{ sel.dispatchEvent(new Event('change', { bubbles: true })); }catch(e){}
    });
  }
  function migrateAutoMixStorage(){
    ['bm_layers_main', 'bm_layers_fx'].forEach(function(k){
      var o = LS.get(k, null);
      if (!o || typeof o !== 'object') return;
      var changed = false;
      if (o.ringStyle === 'auto_mix'){ o.ringStyle = AUTO_FIX.ringStyle; changed = true; }
      if (o.bgFxStyle === 'auto_mix'){ o.bgFxStyle = AUTO_FIX.bgFxStyle; changed = true; }
      if (changed){ LS.setRaw(k, o); STATE.autoMixFixed.push(k); }
    });
    ['bm_fx_style', 'bm_fx_stage_art'].forEach(function(k){
      var v = LS.get(k, null);
      if (v === 'auto_mix'){ LS.setRaw(k, 'wmp_bars_waves'); STATE.autoMixFixed.push(k); }
    });
    var w2 = LS.get('bm_w2_fx_sel', null);
    if (w2 && typeof w2 === 'object' && w2.style === 'auto_mix'){ w2.style = 'wmp_bars_waves'; LS.setRaw('bm_w2_fx_sel', w2); STATE.autoMixFixed.push('bm_w2_fx_sel'); }
  }
  function bindAutoMixGuard(){
    /* 捕获阶段拦截：任何下拉重新选择 auto_mix 都先改成固定款，再交给原 change 逻辑生效 */
    document.addEventListener('change', function(e){
      var t = e.target;
      if (!t || t.tagName !== 'SELECT' || t.value !== 'auto_mix') return;
      var key = t.getAttribute('data-lsel') || '';
      var nv = AUTO_FIX[key] || 'wmp_bars_waves';
      t.value = nv;
      STATE.autoMixFixed.push((t.id || key || 'select') + ':auto_mix->' + nv);
      try{ if (window.__bmMain && window.__bmMain.toast) window.__bmMain.toast('自动轮换已取消：已固定为单款特效（不再每 20 秒突然切换）', 2400); }catch(e2){}
    }, true);
  }

  /* ======================================================================
     B. 顶栏登录头像修复：真实头像为空 / 加载失败 → 首字母或默认头像兜底
     ====================================================================== */
  function escXml(s){ return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;'); }
  function avatarDataUri(letter, logged){
    var c1 = logged ? '#5ef2ff' : '#7f90b0';
    var c2 = logged ? '#b98bff' : '#48597a';
    var ch = String(letter || '').trim().slice(0, 1).toUpperCase() || 'U';
    var svg = '<svg xmlns="http://www.w3.org/2000/svg" width="48" height="48" viewBox="0 0 48 48">'
      + '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="' + c1 + '"/><stop offset="1" stop-color="' + c2 + '"/></linearGradient></defs>'
      + '<circle cx="24" cy="24" r="24" fill="url(#g)"/>'
      + (logged
        ? '<text x="24" y="32" text-anchor="middle" font-family="Segoe UI,Arial,Microsoft YaHei,sans-serif" font-size="23" font-weight="700" fill="#0a1120">' + escXml(ch) + '</text>'
        : '<circle cx="24" cy="18.5" r="8.2" fill="#0b1020" opacity="0.74"/><path d="M8.2 42.5c1.4-8.8 8-13 15.8-13s14.4 4.2 15.8 13z" fill="#0b1020" opacity="0.74"/>')
      + '</svg>';
    return 'data:image/svg+xml;charset=utf-8,' + encodeURIComponent(svg);
  }
  function syncAvatar(){
    var hb = $('btnHelp'), face = $('helpFace'), icon = $('helpIcon');
    if (!hb || !face) return;
    var logged = hb.classList.contains('logged');
    var labelEl = hb.querySelector('.btn-label');
    var name = labelEl ? String(labelEl.textContent || '').trim() : '';
    var nm = logged ? ((name && name !== '登录 / 账号') ? name : 'U') : '';
    var mm = nm.match(/[A-Za-z0-9\u4e00-\u9fff]/);
    var letter = mm ? mm[0] : (logged ? 'U' : '');
    var src = String(face.getAttribute('src') || '');
    var isData = /^data:image\//.test(src);
    if (face.__bm10LastSrc !== src){
      face.__bm10LastSrc = src;
      if (!isData && src){ try{ delete face.__bm10Err; }catch(e){} face.__bm10Err = false; }
    }
    if (!face.__bm10Bound){
      face.__bm10Bound = true;
      try{
        face.addEventListener('error', function(){
          if (face.dataset && face.dataset.bm10Fb) return;
          face.__bm10Err = true;
          var hb2 = $('btnHelp'), ic2 = $('helpIcon');
          var logged2 = !!(hb2 && hb2.classList.contains('logged'));
          var uri = avatarDataUri(logged2 ? letter : '', logged2);
          face.src = uri;
          if (face.dataset) face.dataset.bm10Fb = logged2 ? 'letter' : 'default';
          face.classList.remove('hidden');
          if (hb2 && !hb2.classList.contains('bm10-has-avatar')) hb2.classList.add('bm10-has-avatar');
          if (ic2) ic2.classList.add('hidden');
          STATE.avatarMode = face.dataset ? face.dataset.bm10Fb : 'fallback';
        });
        face.addEventListener('load', function(){
          if (face.dataset && face.dataset.bm10Fb) return;
          if (face.naturalWidth > 0){
            hb.classList.add('bm10-has-avatar');
            if (icon) icon.classList.add('hidden');
          }
        });
      }catch(e2){}
    }
    var useReal = false;
    if (src && !isData && !face.__bm10Err) useReal = true;
    if (useReal){
      if (face.dataset && face.dataset.bm10Fb) delete face.dataset.bm10Fb;
      STATE.avatarMode = 'remote';
    } else {
      var want = avatarDataUri(logged ? letter : '', logged);
      if (src !== want) face.src = want;
      if (face.dataset) face.dataset.bm10Fb = logged ? 'letter' : 'default';
      STATE.avatarMode = logged ? 'letter' : 'default';
    }
    if (face.classList.contains('hidden')) face.classList.remove('hidden');
    if (!hb.classList.contains('bm10-has-avatar')) hb.classList.add('bm10-has-avatar');
    if (icon && !icon.classList.contains('hidden')) icon.classList.add('hidden');
    var alt = logged ? '已登录头像' : '默认头像';
    if (face.getAttribute('alt') !== alt) face.setAttribute('alt', alt);
  }

  /* ======================================================================
     C. 歌词卡内隐藏的「字幕自动生成」开关（hover 才显现）
     ====================================================================== */
  function currentMode(){
    var bar = $('pmBar');
    if (!bar) return 'normal';
    var m = bar.getAttribute('data-pm-mode') || 'normal';
    if (m === 'ktv') return 'ktv';
    var on = qs('.pm-btn[data-pm-mode].on', bar);
    if (on && on.getAttribute('data-pm-mode') === 'ktv') return 'ktv';
    return m;
  }
  function toggleSubMode(){
    var cur = currentMode();
    var target = cur === 'ktv' ? 'normal' : 'ktv';
    var btn = qs('#pmBar .pm-btn[data-pm-mode="' + target + '"]');
    if (btn){ try{ btn.click(); }catch(e){} }
    setTimeout(syncSubUi, 120);
    setTimeout(syncSubUi, 620);
  }
  function syncSubUi(){
    var mode = currentMode();
    var on = mode === 'ktv';
    var sw = $('bmW10SubHover');
    if (sw){
      var txt = on ? '字幕自动生成：开' : '字幕自动生成：关';
      var tEl = sw.querySelector('#bmW10SubTxt');
      if (tEl && tEl.textContent !== txt) tEl.textContent = txt;
      if (sw.classList.contains('on') !== on) sw.classList.toggle('on', on);
      var exp = on ? 'true' : 'false';
      if (sw.getAttribute('aria-pressed') !== exp) sw.setAttribute('aria-pressed', exp);
      var tip = '字幕自动生成：' + (on ? '开（后台预生成精确字幕，占显卡）' : '关（省显卡低占用）') + '。点一下立即切换；平时隐藏，鼠标移到歌词卡上才出现';
      if (sw.title !== tip) sw.title = tip;
    }
    var mir = qsa('#bmW2UnifiedPanel .bm-w2-sub-mirror button[data-bm-w2-sub]');
    for (var i = 0; i < mir.length; i++){
      var b = mir[i];
      var bon = b.getAttribute('data-bm-w2-sub') === (on ? 'ktv' : 'normal');
      if (b.classList.contains('on') !== bon){ b.classList.toggle('on', bon); b.setAttribute('aria-pressed', bon ? 'true' : 'false'); }
    }
  }
  function ensureSubHover(){
    var lb = $('lyricBox');
    if (!lb) return;
    if (!lb.__bm10HoverBound){
      lb.__bm10HoverBound = true;
      try{
        lb.addEventListener('mouseenter', function(){ lb.classList.add('bm10-lc-hover'); });
        lb.addEventListener('mouseleave', function(){ lb.classList.remove('bm10-lc-hover'); });
        /* 触屏 / 聚焦也能唤出，避免无法 hover 的设备完全找不到 */
        lb.addEventListener('focusin', function(){ lb.classList.add('bm10-lc-hover'); });
        lb.addEventListener('focusout', function(){ lb.classList.remove('bm10-lc-hover'); });
      }catch(e){}
    }
    if ($('bmW10SubHover')) return;
    if (!lb.querySelector('#lyricFoot') && !lb.querySelector('#lyricList')) return;
    var b = document.createElement('button');
    b.type = 'button';
    b.id = 'bmW10SubHover';
    b.className = 'bm-w10-sub-hover';
    b.setAttribute('aria-label', '字幕自动生成开关（悬停歌词卡显示）');
    b.setAttribute('aria-pressed', 'false');
    b.innerHTML = '<span class="w10-sh-dot"></span><span id="bmW10SubTxt">字幕自动生成：关</span><span class="w10-sh-sw" aria-hidden="true"></span>';
    b.addEventListener('click', function(e){ if (e){ e.preventDefault(); e.stopPropagation(); } toggleSubMode(); });
    lb.appendChild(b);
    syncSubUi();
  }

  /* ======================================================================
     D. 卡片右上角隐藏「布局」小按钮 + 原 #bmW9LayoutPop 迁入 Dock
     ====================================================================== */
  function ensureLayoutDock(){
    var ctl = $('bmW6Ctl');
    if (!ctl) return;
    var dock = $('bmW10LayoutDock');
    if (!dock){
      dock = document.createElement('div');
      dock.id = 'bmW10LayoutDock';
      dock.className = 'bm-w10-layout-dock';
      dock.innerHTML = '<button type="button" id="bmW10LayoutBtn" title="卡片布局：显示 / 隐藏卡片（唱片 / 歌词 / 队列）、自动排布、重置布局" aria-label="卡片布局" aria-haspopup="true">▦<span class="w10-caret">▾</span></button>';
      var fs = $('bmW9FsBtn');
      if (fs && fs.parentNode === ctl && fs.nextSibling) ctl.insertBefore(dock, fs.nextSibling);
      else ctl.appendChild(dock);
      bindDockHover(ctl, dock);
    } else if (dock.parentNode !== ctl){
      ctl.appendChild(dock);
    }
    /* 把原布局面板搬进 Dock（仅搬一次；W9-G 不会把它挪回模式栏） */
    var pop = $('bmW9LayoutPop');
    if (pop && pop.parentNode !== dock) dock.appendChild(pop);
    var popInDock = dock.querySelector('#bmW9LayoutPop');
    if (popInDock && popInDock.parentNode !== dock) dock.appendChild(popInDock);
    if (!$('bmW10LayoutBtn')){ /* 极端情况：重补按钮 */
      var b = document.createElement('button');
      b.type = 'button'; b.id = 'bmW10LayoutBtn';
      b.title = '卡片布局：显示 / 隐藏卡片、自动排布、重置布局';
      b.innerHTML = '▦<span class="w10-caret">▾</span>';
      dock.insertBefore(b, dock.firstChild);
    }
  }
  function bindDockHover(ctl, dock){
    if (ctl.__bm10DockHover) return;
    ctl.__bm10DockHover = true;
    var hideT = 0;
    function show(){
      if (hideT){ clearTimeout(hideT); hideT = 0; }
      var d = $('bmW10LayoutDock'); if (d) d.classList.add('w10-show');
    }
    function hide(delay){
      if (hideT) clearTimeout(hideT);
      hideT = setTimeout(function(){
        hideT = 0;
        var d = $('bmW10LayoutDock'); var pop = $('bmW9LayoutPop');
        if (pop && pop.classList.contains('on')) return;
        if (d && d.matches && d.matches(':hover')) { hide(260); return; }
        if (d) d.classList.remove('w10-show');
      }, delay || 220);
    }
    try{
      /* 卡片右上角 130×54 热区：鼠标靠近角落 / 全屏按钮即浮现布局小按钮 */
      ctl.addEventListener('mousemove', function(e){
        var r = ctl.getBoundingClientRect();
        var inCorner = (e.clientX >= r.right - 130) && (e.clientY <= r.top + 54) && (e.clientY >= r.top - 6);
        if (inCorner) show(); else hide(280);
      });
      ctl.addEventListener('mouseleave', function(){ hide(160); });
      ctl.addEventListener('mouseenter', function(){
        var fs = $('bmW9FsBtn');
        if (fs && fs.matches && fs.matches(':hover')) show();
      });
    }catch(e){}
    try{
      dock.addEventListener('mouseenter', show);
      dock.addEventListener('mouseleave', function(){ hide(180); });
      var fsBtn = $('bmW9FsBtn');
      if (fsBtn && !fsBtn.__bm10DockHover){
        fsBtn.__bm10DockHover = true;
        fsBtn.addEventListener('mouseenter', show);
        fsBtn.addEventListener('mouseleave', function(){ hide(180); });
      }
    }catch(e2){}
  }
  function syncLayoutPopBtns(){
    var pop = $('bmW9LayoutPop');
    if (!pop) return;
    var on = pop.classList.contains('on');
    var lbtn = $('bmW10LayoutBtn');
    if (lbtn && (lbtn.classList.contains('on') !== on)) lbtn.classList.toggle('on', on);
    try{ document.body.classList.toggle('bm-w10-layout-open', on); }catch(e0){}
    var showMap = null;
    try{ if (window.__bmW9Card && typeof window.__bmW9Card.getLayout === 'function') showMap = (window.__bmW9Card.getLayout() || {}).show; }catch(e){}
    if (!showMap) return;
    qsa('[data-c9-show]', pop).forEach(function(b){
      var on = !!showMap[b.getAttribute('data-c9-show')];
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
    });
  }
  function openLayoutPop(){
    ensureLayoutDock();
    var dock = $('bmW10LayoutDock');
    var pop = $('bmW9LayoutPop');
    if (dock) dock.classList.add('w10-show');
    if (!pop) return false;
    if (!pop.classList.contains('on')) pop.classList.add('on');
    var btn = $('bmW10LayoutBtn'); if (btn) btn.classList.add('on');
    document.body.classList.add('bm-w10-layout-open');
    syncLayoutPopBtns();
    STATE.layoutOpened++;
    return true;
  }
  function closeLayoutPop(){
    var pop = $('bmW9LayoutPop');
    if (pop && pop.classList.contains('on')){ pop.classList.remove('on'); }
    var btn = $('bmW10LayoutBtn'); if (btn) btn.classList.remove('on');
    document.body.classList.remove('bm-w10-layout-open');
  }
  function toggleLayoutPop(){
    var pop = $('bmW9LayoutPop');
    if (pop && pop.classList.contains('on')){ closeLayoutPop(); return false; }
    return openLayoutPop();
  }

  /* 窗口捕获阶段统一处理角落布局按钮 / 弹层内点击，避免被 W9-G 的「外部点击关闭」抢跑 */
  function bindGlobalClicks(){
    window.addEventListener('click', function(e){
      try{
        var t = e.target;
        if (!t || !t.closest) return;
        if (t.closest('#bmW10LayoutBtn')){
          e.preventDefault(); e.stopPropagation();
          if (e.stopImmediatePropagation) e.stopImmediatePropagation();
          toggleLayoutPop();
          return;
        }
        var pop = $('bmW9LayoutPop');
        if (pop && pop.contains(t)){
          if (t.closest('[data-c9-show]')) return;            /* 交给 W9-G 处理显隐切换 */
          if (t.closest('#bmW9AutoBtn, #bmW9ResetBtn')){ return; } /* 保留各自原监听 */
          e.stopPropagation();
          return;
        }
        if (pop && pop.classList.contains('on')) closeLayoutPop();
      }catch(err){ logErr(err); }
    }, true);
  }

  /* ======================================================================
     E. 过长歌名/歌手名：CSS 平滑左右往返滚动引擎（不重建节点、不抖动）
     ====================================================================== */
  function syncOneMarquee(el){
    if (!el || el.nodeType !== 1) return;
    var tr = el.querySelector('.bm10-mq-track');
    var raw = (tr ? String(tr.textContent || '') : String(el.textContent || '')).replace(/\s+/g, ' ').trim();
    if (!raw || raw === '未在播放' || (el.id === 'pbArtist' && raw === 'B站收藏夹音乐') || raw === '还没有开始播放'){
      if (el.classList.contains('bm10-mq')) el.classList.remove('bm10-mq');
      return;
    }
    var avail = el.clientWidth || 0;
    if (avail < 24) return;   /* 隐藏中（例如歌词卡收起）：保持现状，不做无意义测量 */
    if (!tr){
      tr = document.createElement('span');
      tr.className = 'bm10-mq-track';
      tr.textContent = raw;
      if (el.replaceChildren) el.replaceChildren(tr);
      else { el.textContent = ''; el.appendChild(tr); }
    } else if (tr.textContent !== raw){
      tr.textContent = raw;
    }
    var needW = 0;
    try{ needW = tr.scrollWidth || Math.round(tr.getBoundingClientRect().width) || 0; }catch(e){ needW = 0; }
    var shift = Math.ceil(needW - avail + 4);
    var was = el.classList.contains('bm10-mq');
    var overflow = shift > 3;
    if (was && overflow && shift <= 6) overflow = false;   /* 滞回，避免临界宽度来回抖 */
    if (overflow){
      if (!was) el.classList.add('bm10-mq');
      var sStr = '-' + shift + 'px';
      if (el.__bm10Shift !== sStr){
        el.__bm10Shift = sStr;
        var dur = Math.min(14, Math.max(3.2, 1.6 + shift / 45));
        try{
          el.style.setProperty('--bm10-mq-shift', sStr);
          el.style.setProperty('--bm10-mq-dur', dur.toFixed(2) + 's');
        }catch(e2){}
      }
    } else {
      if (was) el.classList.remove('bm10-mq');
      if (el.__bm10Shift){
        el.__bm10Shift = '';
        try{ el.style.removeProperty('--bm10-mq-shift'); el.style.removeProperty('--bm10-mq-dur'); }catch(e3){}
      }
    }
  }
  function syncMarquee(){
    var pb = $('pbArtist');
    if (pb) syncOneMarquee(pb);
    var list = $('psqList');
    if (list){
      var ts = list.querySelectorAll('.psq-row .psq-t');
      for (var i = 0; i < ts.length; i++) syncOneMarquee(ts[i]);
    }
  }

  /* ======================================================================
     F. 右上角统一「设置中心」大面板
     ====================================================================== */
  function panelHtml(){
    return ''
      + '<div class="w10-sp-head">'
      +   '<div class="w10-sp-mark"><svg class="ic"><use href="#i-gear"></use></svg></div>'
      +   '<div class="w10-sp-titles"><div class="w10-sp-title">设置中心</div>'
      +     '<div class="w10-sp-sub">外观与布局 · 歌词与字幕 · 播放与歌单 · 性能与硬件 · 监控与系统</div></div>'
      +   '<div class="w10-sp-headr">'
      +     '<div class="w10-more-wrap">'
      +       '<button type="button" id="bmW10MoreBtn" class="w10-hbtn" aria-expanded="false" aria-haspopup="true" title="不常用入口：手机访问 / 刷新曲库 / 重置卡片布局">更多 ⋯</button>'
      +       '<div id="bmW10MorePop" class="w10-more-pop" hidden>'
      +         '<button type="button" class="w10-more-item" data-w10-open="share">📱 手机 / 微信访问</button>'
      +         '<button type="button" class="w10-more-item" data-w10-open="reimport">🔄 重新读取全部收藏夹</button>'
      +         '<button type="button" class="w10-more-item" data-w10-open="resetLayout">↺ 重置卡片布局</button>'
      +         '<button type="button" class="w10-more-item" data-w10-open="openLayout">▦ 打开角落布局小面板</button>'
      +       '</div>'
      +     '</div>'
      +     '<button type="button" id="bmW10SetClose" class="w10-xbtn" title="关闭（Esc）" aria-label="关闭设置中心">×</button>'
      +   '</div>'
      + '</div>'
      + '<div class="w10-sp-body">'
      +   '<nav class="w10-nav" role="tablist" aria-label="设置分类">'
      +     '<button type="button" class="w10-navb on" data-w10-cat="look" role="tab" aria-selected="true"><i>🎨</i><span>外观与布局</span><em>主题 · 封面 · 透明度 · 卡片</em></button>'
      +     '<button type="button" class="w10-navb" data-w10-cat="lyric" role="tab" aria-selected="false"><i>🎤</i><span>歌词与字幕</span><em>字幕开关 · 歌词工具 · K 歌 · AI</em></button>'
      +     '<button type="button" class="w10-navb" data-w10-cat="play" role="tab" aria-selected="false"><i>▶</i><span>播放与歌单</span><em>调音台 · 歌单管理 · 下载 · 精选</em></button>'
      +     '<button type="button" class="w10-navb" data-w10-cat="perf" role="tab" aria-selected="false"><i>⚡</i><span>性能与硬件</span><em>硬件档位 · 性能保护 · 降载</em></button>'
      +     '<button type="button" class="w10-navb" data-w10-cat="sys" role="tab" aria-selected="false"><i>📊</i><span>监控与系统</span><em>控制台 · 系统设置 · 账号</em></button>'
      +   '</nav>'
      +   '<div class="w10-panes">'
      +     '<section class="w10-pane on" data-w10-pane="look" role="tabpanel" aria-label="外观与布局">'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>🎨 外观与主题</b><span>打开对应面板即时生效并记忆（原顶栏「外观」已并入此处）</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="themePop">🎨 主题与亮暗</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="lookPop">🖼 画面图层 / 封面 / 特效</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="fontSetPop">🔤 字体与歌词显示</button>'
      +         '</div>'
      +         '<p class="w10-hint">主题配色、亮暗模式、封面样式（纯封面 / 黑胶 / CD）、背景与外圈特效、字体缩放与反色都在对应面板里。</p>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>◐ 透明度与毛玻璃</b><span>封面/卡片背景 · 歌词框 · 按钮 · 文字 四路独立</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn pri" id="bmW10AlphaBtn">◐ 调节透明度与毛玻璃</button>'
      +         '</div>'
      +         '<p class="w10-hint">原模式栏与卡片右上角的「透明度」统一收到这里；滑条、预设（恢复原样 / 微透 / 半透看片 / 只留歌词）与背景模式保持不变。</p>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>▦ 卡片布局与显隐</b><span>唱片 / 歌词 / 队列 最多三张，至少保留一张</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-showbtn on" data-c9-show="ctl">🎤 唱片卡</button>'
      +           '<button type="button" class="w10-showbtn" data-c9-show="lyr">📝 歌词卡</button>'
      +           '<button type="button" class="w10-showbtn on" data-c9-show="que">🎵 队列卡</button>'
      +         '</div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="autoArrange">🧩 自动排布</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="resetLayout">↺ 重置布局</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="openLayout">▦ 打开角落布局小面板</button>'
      +         '</div>'
      +         '<p class="w10-hint">卡片右上角藏着 ▦ 小按钮（鼠标移到卡片右上角 / 全屏按钮旁才出现），可直接开关卡片、自动排布、重置布局。</p>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>🪟 卡片显示辅助</b><span>纯净视图 / 全屏舞台入口仍然保留</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="pureToggle">🪟 切换纯净视图</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="fullstage">⛶ 进入全屏舞台</button>'
      +         '</div>'
      +       '</div>'
      +     '</section>'
      +     '<section class="w10-pane" data-w10-pane="lyric" role="tabpanel" aria-label="歌词与字幕" hidden>'
      +       '<div id="bmW10LyricUniHost" class="w10-unihost"></div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>🎵 歌词工具与字幕</b><span>找歌词 / 换源 · 重新打轴 · 生成字幕 · 多语言歌词</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn pri" data-w10-open="lyricConsole">🎵 打开歌词工具（大面板）</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="lfcAlign">✨ 生成字幕</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="lfcSrc">🔎 歌词源 / 换源</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="lyricCard">📝 显示 / 隐藏歌词卡</button>'
      +         '</div>'
      +         '<p class="w10-hint">字幕自动生成开关：平时藏在歌词卡右上角，鼠标移到歌词卡上才显现；也可直接用上方「字幕自动生成」分区切换（同样会 POST /api/playmodes/mode 并与服务端同步）。</p>'
      +       '</div>'
      +     '</section>'
      +     '<section class="w10-pane" data-w10-pane="play" role="tabpanel" aria-label="播放与歌单" hidden>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>🎚 播放与调音</b><span>调音台 / 音效与底栏倍速（原顶栏「调音台」已并入此处）</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="mixer">🎚 打开调音台与音效</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="rate">⏩ 底栏倍速 / 倒放</button>'
      +         '</div>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>🎵 歌单与队列</b><span>当前队列 · 本地歌单 · 一键精选生成</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn pri" data-w10-open="plmgr">📋 歌单管理（当前队列 / 本地歌单）</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="buildSel">🛠 一键精选生成</button>'
      +         '</div>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>💬 互动与下载</b><span>下载中心 · 评论区入口</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="download">⬇ 统一下载中心</button>'
      +           '<button type="button" class="w10-btn" data-w10-open="comments">💬 打开评论区</button>'
      +         '</div>'
      +       '</div>'
      +     '</section>'
      +     '<section class="w10-pane" data-w10-pane="perf" role="tabpanel" aria-label="性能与硬件" hidden>'
      +       '<div id="bmW10PerfHost" class="w10-perfhost"><div id="bmW10PerfHolder" class="w10-pholder">⚡ 正在载入「性能与硬件」综合面板…</div></div>'
      +     '</section>'
      +     '<section class="w10-pane" data-w10-pane="sys" role="tabpanel" aria-label="监控与系统" hidden>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>&gt;_ 控制台</b><span>终端：命令对话 · 操作记录 · 事件日志 · 工具调用 · 特效设置（配色跟随主题；可迷你悬浮 / 独立窗）</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn pri" data-w10-open="monitor">&gt;_ 打开控制台</button>'
      +         '</div>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>🗂 系统设置</b><span>存储位置 / 播放缓存 / 休息屏保 / 本机识别（原顶栏「设置」）</span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="sysPop">🗂 打开系统设置面板</button>'
      +         '</div>'
      +       '</div>'
      +       '<div class="w10-card">'
      +         '<div class="w10-card-h"><b>👤 账号与曲库</b><span>当前账号：<span class="w10-accname" id="bmW10AccName">—</span></span></div>'
      +         '<div class="w10-btns">'
      +           '<button type="button" class="w10-btn" data-w10-open="account">👤 账号 / 登录管理</button>'
      +         '</div>'
      +       '</div>'
      +     '</section>'
      +   '</div>'
      + '</div>';
  }
  function buildSettingsPanel(){
    if ($('bmW10SetPanel')) return;
    var mask = document.createElement('div');
    mask.id = 'bmW10SetMask';
    mask.className = 'bm-w10-mask';
    mask.hidden = true;
    var panel = document.createElement('div');
    panel.id = 'bmW10SetPanel';
    panel.className = 'bm-w10-set-panel';
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-modal', 'true');
    panel.setAttribute('aria-label', '设置中心');
    panel.hidden = true;
    panel.innerHTML = panelHtml();
    document.body.appendChild(mask);
    document.body.appendChild(panel);

    mask.addEventListener('click', function(){ closeSettings(); });
    panel.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#bmW10SetClose')){ e.preventDefault(); closeSettings(); return; }
      if (t.closest('#bmW10MoreBtn')){ e.preventDefault(); e.stopPropagation(); toggleMore(); return; }
      var cat = t.closest('[data-w10-cat]');
      if (cat){ e.preventDefault(); setCategory(cat.getAttribute('data-w10-cat')); return; }
      var go = t.closest('[data-w10-open]');
      if (go){ e.preventDefault(); e.stopPropagation(); runEntry(go.getAttribute('data-w10-open')); return; }
      if (t.closest('#bmW10AlphaBtn')){ e.preventDefault(); e.stopPropagation(); toggleAlphaProxy(); return; }
      /* 点击其它区域：收起「更多」次级菜单 */
      if (STATE.moreOpen && !t.closest('.w10-more-wrap')) closeMore();
    });
    try{ mask.addEventListener('mousedown', function(e){ e.stopPropagation(); }, true); }catch(e){}
  }
  function ensureSettingsPanel(){
    if (!$('bmW10SetPanel')) buildSettingsPanel();
    var btn = $('bmW10SetBtn');
    if (!btn){
      var actions = qs('.top-actions');
      if (actions){
        btn = document.createElement('button');
        btn.type = 'button';
        btn.id = 'bmW10SetBtn';
        btn.className = 'btn-ghost settings-btn bm-w10-set-btn';
        btn.title = '设置中心：外观与布局 / 歌词与字幕 / 播放与歌单 / 性能与硬件 / 监控与系统';
        btn.setAttribute('aria-haspopup', 'dialog');
        btn.setAttribute('aria-expanded', 'false');
        btn.innerHTML = '<svg class="ic"><use href="#i-gear"></use></svg><span class="btn-label">设置</span>';
        var anchor = $('btnShare') || $('btnHelp');
        if (anchor && anchor.parentNode === actions) actions.insertBefore(btn, anchor);
        else actions.appendChild(btn);
        btn.addEventListener('click', function(e){
          if (e){ e.preventDefault(); e.stopPropagation(); }
          if (STATE.panelOpen) closeSettings(); else openSettings();
        });
      }
    }
  }
  function isCat(c){ return c === 'look' || c === 'lyric' || c === 'play' || c === 'perf' || c === 'sys'; }
  function setCategory(cat){
    if (!isCat(cat)) cat = 'look';
    STATE.curCat = cat;
    var panel = $('bmW10SetPanel'); if (!panel) return;
    qsa('[data-w10-cat]', panel).forEach(function(b){
      var on = b.getAttribute('data-w10-cat') === cat;
      if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    qsa('[data-w10-pane]', panel).forEach(function(p){
      var on = p.getAttribute('data-w10-pane') === cat;
      if (p.hidden === on) p.hidden = !on;
      if (p.classList.contains('on') !== on) p.classList.toggle('on', on);
    });
    closeMore();
    if (cat === 'perf') ensureMoved();
  }
  function openSettings(cat){
    ensureSettingsPanel();
    buildSettingsPanel();
    ensureMoved();
    syncPanel();
    if (isCat(cat)) STATE.curCat = cat;
    setCategory(STATE.curCat);
    var panel = $('bmW10SetPanel'), mask = $('bmW10SetMask');
    if (panel) panel.hidden = false;
    if (mask) mask.hidden = false;
    STATE.panelOpen = true;
    var b = $('bmW10SetBtn');
    if (b){ if (!b.classList.contains('on')) b.classList.add('on'); b.setAttribute('aria-expanded', 'true'); }
    try{ document.body.classList.add('bm-w10-set-open'); }catch(e){}
    setTimeout(function(){ try{ syncPanel(); syncSubUi(); }catch(e2){} }, 60);
    return true;
  }
  function closeSettings(){
    var panel = $('bmW10SetPanel'), mask = $('bmW10SetMask');
    if (panel) panel.hidden = true;
    if (mask) mask.hidden = true;
    STATE.panelOpen = false;
    closeMore();
    var b = $('bmW10SetBtn');
    if (b){ b.classList.remove('on'); b.setAttribute('aria-expanded', 'false'); }
    try{ document.body.classList.remove('bm-w10-set-open'); }catch(e){}
  }
  function openMore(){
    var pop = $('bmW10MorePop'), btn = $('bmW10MoreBtn');
    if (!pop) return;
    pop.hidden = false; STATE.moreOpen = true;
    if (btn){ btn.classList.add('on'); btn.setAttribute('aria-expanded', 'true'); }
  }
  function closeMore(){
    var pop = $('bmW10MorePop'), btn = $('bmW10MoreBtn');
    if (pop && !pop.hidden) pop.hidden = true;
    STATE.moreOpen = false;
    if (btn){ btn.classList.remove('on'); btn.setAttribute('aria-expanded', 'false'); }
  }
  function toggleMore(){ if (STATE.moreOpen) closeMore(); else openMore(); }

  function openOrigPop(id){
    closeSettings();
    setTimeout(function(){
      var p = $(id);
      if (p && !p.classList.contains('hidden')) return;   /* 已经打开就不重复开关 */
      /* 直接点原隐藏按钮（它们各自绑定了原生的打开/切换逻辑，W9-F 也统一了同按钮收起） */
      var map = { lookPop: 'btnLook', themePop: 'btnThemeBtn', fontSetPop: 'btnFontBtn', sysSetPop: 'btnSysBtn' };
      var b = map[id] && $(map[id]);
      if (b){ try{ b.click(); return; }catch(e){} }
      if (typeof window.toggleSettingsPopById === 'function'){ try{ window.toggleSettingsPopById(id); }catch(e2){} }
    }, 50);
  }
  function closeThenClick(id, delay){
    closeSettings();
    setTimeout(function(){
      var b = $(id);
      if (b){ try{ b.click(); }catch(e){} }
    }, delay == null ? 70 : delay);
  }
  function toggleAlphaProxy(){
    /* 原「透明度」面板由 #bmAlphaBtn 的点击监听打开/收起（W9-F 已支持同按钮切换） */
    var b = $('bmAlphaBtn');
    if (b){ try{ b.click(); }catch(e){} }
  }
  function runEntry(kind){
    try{
      switch (kind){
        case 'themePop':
        case 'lookPop':
        case 'fontSetPop': openOrigPop(kind); break;
        case 'sysPop':
        case 'sysSetPop': openOrigPop('sysSetPop'); break;
        case 'mixer': closeThenClick('btnMixer'); break;
        case 'plmgr':
        case 'fullpl': closeThenClick('btnPlMgr'); break;
        case 'download': closeThenClick('btnDlCenter'); break;
        case 'lyricConsole': closeThenClick('bmLyricConsoleBtn', 90); break;
        case 'lfcAlign': closeThenClick('lfcAlign', 90); break;
        case 'lfcSrc': closeThenClick('lfcSrc', 90); break;
        case 'lyricCard': { var lb = $('btnLyricHide'); if (lb) lb.click(); break; }
        case 'comments': if (document.body.classList.contains('cm-open')) closeSettings(); else closeThenClick('btnComments'); break;
        case 'buildSel': closeThenClick('pmBuildBtn'); break;
        case 'account': closeThenClick('btnHelp'); break;
        case 'share': closeThenClick('btnShare'); break;
        case 'reimport': closeThenClick('btnReimport'); break;
        case 'autoArrange': closeMore(); { var ab = $('bmW9AutoBtn'); if (ab) ab.click(); } break;
        case 'resetLayout': closeMore(); { var rb = $('bmW9ResetBtn'); if (rb) rb.click(); } break;
        case 'openLayout': closeSettings(); setTimeout(openLayoutPop, 70); break;
        case 'pureToggle': { var pb = $('bmPureToggleBtn'); if (pb) pb.click(); break; }
        case 'fullstage': closeSettings(); setTimeout(function(){ var fs = $('bmW9FsBtn'); if (fs) fs.click(); }, 80); break;
        case 'monitor': closeSettings(); setTimeout(function(){ var m = $('bmMonConsoleEntryUni') || $('bmMonConsoleEntrySet') || $('btnOpenMonitorFromSet'); if (m) m.click(); }, 80); break;
        case 'rate': closeSettings(); setTimeout(function(){ var pill = $('pbRatePill'); if (pill){ pill.click(); } else { var mod = $('pbRateMod'); if (mod) mod.classList.add('pm-open'); } }, 80); break;
        default: break;
      }
    }catch(e){ logErr(e); }
  }

  /* 关键旧面板节点搬迁：统一设置面板 → 歌词与字幕；性能综合卡片 → 性能与硬件（幂等，W2/W9-H 均不会搬回） */
  function ensureMoved(){
    var uni = $('bmW2UnifiedPanel');
    var lhost = $('bmW10LyricUniHost');
    if (uni && lhost && uni.parentNode !== lhost) lhost.appendChild(uni);
    var ph = $('bmPhSec');
    var phost = $('bmW10PerfHost');
    if (ph && phost && ph.parentNode !== phost) phost.appendChild(ph);
    var holder = $('bmW10PerfHolder');
    if (holder && ph) holder.style.display = 'none';
  }
  function syncPanel(){
    if (!STATE.panelOpen) return;
    /* 卡片显隐按钮高亮 */
    try{
      if (window.__bmW9Card && typeof window.__bmW9Card.getLayout === 'function'){
        var sh = (window.__bmW9Card.getLayout() || {}).show || {};
        qsa('#bmW10SetPanel [data-c9-show]').forEach(function(b){
          var on = !!sh[b.getAttribute('data-c9-show')];
          if (b.classList.contains('on') !== on) b.classList.toggle('on', on);
        });
      }
    }catch(e){}
    /* 账号名 */
    var acc = $('bmW10AccName');
    if (acc){
      var lab = qs('#btnHelp .btn-label');
      var nm = lab ? String(lab.textContent || '').trim() : '';
      if (nm === '登录 / 账号' || !nm) nm = '未登录';
      if (acc.textContent !== nm) acc.textContent = nm;
    }
  }

  /* ======================================================================
     F2. 性能与硬件入口衔接：W9-H 的 __bmPerfHw.openPanel() / 原统一面板打开动作
          → 统一切到设置中心的「性能与硬件」分类（不再打开隐藏的模式栏面板）
     ====================================================================== */
  function hookPerfHwEntry(){
    try{
      var ut = $('bmW2UnifiedToggle');
      if (ut && !ut.__bm10Hook){
        ut.__bm10Hook = true;
        /* 捕获阶段：W9-H 内部 openUnifiedPanel 会 btn.click() 这个隐藏按钮 → 这里改为打开设置中心性能分类 */
        ut.addEventListener('click', function(){
          if (!STATE.panelOpen){
            var sysp = $('sysSetPop');
            if (sysp && !sysp.classList.contains('hidden')){
              var sb = $('btnSysBtn');
              if (sb){ try{ sb.click(); }catch(e){} }
            }
            openSettings('perf');
          }
        }, true);
      }
    }catch(e){}
    try{
      var ph = window.__bmPerfHw;
      if (ph && !ph.__bm10Wrapped){
        ph.__bm10Wrapped = true;
        if (typeof ph.openPanel === 'function'){
          ph.openPanel = function(){
            closeSettings();
            setTimeout(function(){ openSettings('perf'); }, 50);
            return true;
          };
        }
        if (typeof ph.closePanel === 'function'){
          ph.closePanel = function(){
            var p = $('bmW10SetPanel');
            if (p && !p.hidden){ closeSettings(); return true; }
            return false;
          };
        }
      }
    }catch(e2){}
  }

  /* ======================================================================
     G. 左栏旧 K歌/屏保管理块兜底隐藏（W9-B 已隐藏，这里防其它片段盖回）
     ====================================================================== */
  function guardSidebar(){
    var kw = $('kwManageSec');
    if (!kw) return;
    if (!kw.closest || !kw.closest('aside.sidebar')) return;
    var cs;
    try{ cs = getComputedStyle(kw); }catch(e){ return; }
    if (cs && cs.display !== 'none'){
      try{ kw.style.setProperty('display', 'none', 'important'); }catch(e2){ kw.style.display = 'none'; }
    }
  }

  /* ======================================================================
     H. 监听与统一巡检
     ====================================================================== */
  var timers = { mq: 0, avatar: 0, bar: 0 };
  function bindObservers(){
    try{
      var bar = $('pmBar');
      if (bar && typeof MutationObserver !== 'undefined'){
        var obBar = new MutationObserver(function(){ try{ syncSubUi(); }catch(e){} });
        obBar.observe(bar, { attributes: true, attributeFilter: ['data-pm-mode'] });
      }
    }catch(e){}
    try{
      var hb = $('btnHelp');
      if (hb && typeof MutationObserver !== 'undefined'){
        var obHelp = new MutationObserver(function(){
          if (timers.avatar) return;
          timers.avatar = setTimeout(function(){ timers.avatar = 0; try{ syncAvatar(); }catch(e){} }, 30);
        });
        obHelp.observe(hb, { attributes: true, attributeFilter: ['class'], childList: true, subtree: true });
      }
      var face = $('helpFace');
      if (face && typeof MutationObserver !== 'undefined'){
        var obFace = new MutationObserver(function(){
          if (timers.avatar) return;
          timers.avatar = setTimeout(function(){ timers.avatar = 0; try{ syncAvatar(); }catch(e){} }, 30);
        });
        obFace.observe(face, { attributes: true, attributeFilter: ['class', 'src'] });
      }
    }catch(e2){}
    try{
      var list = $('psqList');
      if (list && typeof MutationObserver !== 'undefined'){
        var obPsq = new MutationObserver(function(){
          if (timers.mq) return;
          timers.mq = setTimeout(function(){ timers.mq = 0; try{ syncMarquee(); }catch(e){} }, 70);
        });
        obPsq.observe(list, { childList: true, subtree: true });
      }
    }catch(e3){}
    try{
      var pba = $('pbArtist');
      if (pba && typeof MutationObserver !== 'undefined'){
        var obPb = new MutationObserver(function(){
          if (timers.mq) return;
          timers.mq = setTimeout(function(){ timers.mq = 0; try{ syncMarquee(); }catch(e){} }, 40);
        });
        obPb.observe(pba, { childList: true });
      }
    }catch(e4){}
    /* 整体键盘：Esc 先收「更多」，再关布局面板 / 设置中心 */
    window.addEventListener('keydown', function(e){
      if (!e || (e.key !== 'Escape' && e.key !== 'Esc')) return;
      var pop = $('bmW9LayoutPop');
      if (STATE.panelOpen){
        if (STATE.moreOpen){ closeMore(); e.preventDefault(); e.stopPropagation(); return; }
        closeSettings(); e.preventDefault(); e.stopPropagation();
        return;
      }
      if (pop && pop.classList.contains('on')){ closeLayoutPop(); e.preventDefault(); e.stopPropagation(); return; }
    }, true);
    var rzT = 0;
    window.addEventListener('resize', function(){
      if (rzT) return;
      rzT = setTimeout(function(){ rzT = 0; try{ syncMarquee(); }catch(e){} }, 180);
    });
  }

  function tick(){
    try{
      ensureSettingsPanel();
      ensureLayoutDock();
      ensureSubHover();
      ensureMoved();
      hookPerfHwEntry();
      syncAvatar();
      syncSubUi();
      syncMarquee();
      syncPanel();
      syncLayoutPopBtns();
      guardSidebar();
      STATE.lastSyncAt = Date.now();
    }catch(e){ logErr(e); }
  }

  function boot(){
    rewriteAutoMixOptionLabels();
    migrateAutoMixStorage();
    bindAutoMixGuard();
    ensureSettingsPanel();
    ensureLayoutDock();
    ensureSubHover();
    ensureMoved();
    hookPerfHwEntry();
    bindGlobalClicks();
    bindObservers();
    fixAutoMixSelects();
    rewriteAutoMixOptionLabels();
    syncAvatar();
    syncSubUi();
    syncMarquee();
    guardSidebar();
    STATE.ready = true;
    tick();
  }

  /* 调试 / 测试接口 */
  window.__bmW10 = {
    version: VERSION,
    ready: false,
    openSettings: openSettings,
    closeSettings: closeSettings,
    setCategory: setCategory,
    toggleSettings: function(){ return STATE.panelOpen ? closeSettings() : openSettings(); },
    openLayoutPop: openLayoutPop,
    closeLayoutPop: closeLayoutPop,
    toggleLayoutPop: toggleLayoutPop,
    syncAvatar: syncAvatar,
    syncMarquee: syncMarquee,
    syncSubUi: syncSubUi,
    syncAll: tick,
    toggleSubMode: toggleSubMode,
    getState: function(){
      var panel = $('bmW10SetPanel');
      var sw = $('bmW10SubHover');
      var pop = $('bmW9LayoutPop');
      var face = $('helpFace');
      return {
        ready: !!STATE.ready,
        panelOpen: !!STATE.panelOpen,
        cat: STATE.curCat,
        moreOpen: !!STATE.moreOpen,
        layoutOpen: !!(pop && pop.classList.contains('on')),
        layoutOpened: STATE.layoutOpened,
        autoMixFixed: STATE.autoMixFixed.slice(),
        avatarMode: STATE.avatarMode,
        subTxt: sw ? String((sw.querySelector('#bmW10SubTxt') || {}).textContent || '') : '',
        subOn: !!(sw && sw.classList.contains('on')),
        panelRect: panel ? (function(){ var r = panel.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), right: Math.round(r.right), bottom: Math.round(r.bottom) }; })() : null,
        faceRect: face ? (function(){ var r = face.getBoundingClientRect(); return { x: Math.round(r.left), y: Math.round(r.top), w: Math.round(r.width), h: Math.round(r.height), nw: face.naturalWidth, src: String(face.getAttribute('src') || '').slice(0, 40), hidden: face.classList.contains('hidden') }; })() : null,
        errors: STATE.errors.slice(),
        lastSyncAt: STATE.lastSyncAt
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
