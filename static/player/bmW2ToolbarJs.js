
(function(){
  /* 幂等守卫：合并进页面或被反复注入都只初始化一次 */
  if (window.__bmW2ToolbarInit) return;
  window.__bmW2ToolbarInit = true;
  if (window.__bmW2ToolbarBooted) return;
  window.__bmW2ToolbarBooted = true;

  'use strict';

  var TICK_MS = 700;          // 轻量巡检间隔（≤800ms），无变化时不写任何 DOM/样式
  var ivTimer = 0;
  var observer = null;

  function qs(sel, root){ try{ return (root || document).querySelector(sel); }catch(e){ return null; } }
  function byId(id){ return document.getElementById(id); }

  /* ---------------- 布局：判定当前是否「卡片展开 + 队列紧凑」形态 ---------------- */
  function findCard(){ return qs('#stage > .now-card') || qs('.now-card'); }
  function isCompactQueueLayout(card, sq){
    if (!card || !sq) return false;
    var vw = window.innerWidth || 0, vh = window.innerHeight || 0;
    if (vw <= 820) return false;
    if (vw <= 960 && vh <= 520) return false;
    var cs;
    try{ cs = getComputedStyle(sq); }catch(e){ return false; }
    if (!cs || cs.display === 'none' || cs.visibility === 'hidden') return false;
    if (sq.classList.contains('pm-sq-min')) return false;
    var lb = byId('lyricBox');
    var lbFold = !!(lb && (lb.classList.contains('hidden') || lb.classList.contains('lyric-text-only-off')));
    if (card.classList.contains('pm-pure-mode') || lbFold) return false;
    return true;
  }

  /* 队列要完整显示 3 行所需的精确高度：边框 + 标题栏 + 上内边距 + 3 行 + 2 个行距 + 2px 余量（不露出第 4 行） */
  function measureQueueNeed(sq){
    if (!sq) return 217;
    var head = qs('.psq-head', sq);
    var list = qs('.psq-list', sq) || byId('psqList');
    var headH = head ? head.getBoundingClientRect().height : 38;
    if (!(headH > 5)) headH = 38;
    var pt = 4, rowH = 56, rowMB = 2;
    try{
      if (list){
        var cs = getComputedStyle(list);
        pt = parseFloat(cs.paddingTop); if (!isFinite(pt) || pt < 0) pt = 4;
      }
    }catch(e){}
    var rows = list ? list.querySelectorAll('.psq-row') : [];
    if (rows && rows.length){
      try{
        var r0 = rows[0].getBoundingClientRect();
        if (r0.height > 10) rowH = r0.height;
        var mb = parseFloat(getComputedStyle(rows[0]).marginBottom);
        if (isFinite(mb) && mb >= 0 && mb <= 20) rowMB = mb;
        if (rows.length > 1){
          var r1 = rows[1].getBoundingClientRect();
          var gap = r1.top - r0.bottom;
          if (gap >= 0 && gap <= 12) rowMB = Math.max(rowMB, gap);
        }
      }catch(e2){}
    }
    var border = 1;
    try{
      var scs = getComputedStyle(sq);
      border = (parseFloat(scs.borderTopWidth) || 0) + (parseFloat(scs.borderBottomWidth) || 0);
      if (!(border >= 0 && border <= 8)) border = 1;
    }catch(e3){}
    var need = Math.ceil(border + headH + pt + rowH * 3 + rowMB * 2 + 2);
    return Math.max(120, need);
  }

  function desiredMetrics(card, sq){
    var stage = byId('stage');
    if (!stage || !card || !sq) return null;
    var padBot = 0;
    try{ padBot = parseFloat(getComputedStyle(stage).paddingBottom) || 0; }catch(e){}
    var stRect = stage.getBoundingClientRect();
    var cRect = card.getBoundingClientRect();
    var availInner = Math.max(300, Math.round(stRect.bottom - padBot - cRect.top));
    var need = measureQueueNeed(sq);
    /* 极矮窗口给卡片保留至少 300px，常规高度下完整取 3 行所需高度 */
    var qh = Math.max(198, Math.min(need, Math.max(198, availInner - 300)));
    var cardH = Math.max(280, availInner - qh);   // 卡片与队列板对板无缝隙，总高恰好填满到舞台底边
    return { availInner: availInner, qh: qh, cardH: cardH, need: need };
  }

  /* ---------------- 拦截布局脚本对卡片/队列的固定高度写入（幂等、无抖动） ---------------- */
  function mapLayoutProp(el, prop, val){
    var card = findCard();
    var sq = byId('pmStageQueue');
    if (!card || !sq) return null;
    if (el !== card && el !== sq) return null;
    if (!isCompactQueueLayout(card, sq)) return null;
    var d = desiredMetrics(card, sq);
    if (!d) return null;
    if (el === sq && prop === 'height'){
      var pv = parseFloat(val);
      if (!isFinite(pv) || pv <= 40) return null;              // 收起态(38px)/最小态不拦截
      if (Math.abs(pv - 198) <= 2 || Math.abs(pv - d.qh) <= 60) return d.qh + 'px';
      return null;
    }
    if (el === card && prop === 'height'){
      var ph = parseFloat(val);
      if (!isFinite(ph)) return null;
      /* 布局脚本原文：cardH = availInner - 198 - 10，命中该形态才改成 贴底无缝 的 cardH */
      if (Math.abs(ph - (d.availInner - 208)) <= 3) return d.cardH + 'px';
      return null;
    }
    if (el === card && prop === 'margin-bottom'){
      var pm = parseFloat(val);
      if (isFinite(pm) && Math.abs(pm - 10) <= 1) return '0px'; // 消除卡片与队列间 10px 缝隙
      return null;
    }
    return null;
  }

  function hookStyle(el){
    if (!el || el.__bmW2Hooked) return;
    var st = el.style;
    if (!st || typeof st.setProperty !== 'function') return;
    try{
      var orig = st.setProperty.bind(st);
      st.setProperty = function(prop, val, prio){
        try{
          var mapped = mapLayoutProp(el, prop, val);
          if (mapped !== null){
            if (st.getPropertyValue(prop) === mapped && st.getPropertyPriority(prop) === (prio || '')) return;
            val = mapped;
          }
        }catch(e){}
        return orig(prop, val, prio);
      };
      el.__bmW2Hooked = true;
    }catch(e2){}
  }

  function applyImp(el, prop, val){
    if (!el || !el.style) return;
    if (el.style.getPropertyValue(prop) === val && el.style.getPropertyPriority(prop) === 'important') return;
    try{ el.style.setProperty(prop, val, 'important'); }catch(e){}
  }

  function ensureQueueLayout(){
    var card = findCard();
    var sq = byId('pmStageQueue');
    if (!card || !sq) return;
    hookStyle(card); hookStyle(sq);
    if (!isCompactQueueLayout(card, sq)) return;
    var d = desiredMetrics(card, sq);
    if (!d) return;
    applyImp(sq, 'height', d.qh + 'px');
    applyImp(card, 'margin-bottom', '0px');
    applyImp(card, 'height', d.cardH + 'px');
  }

  /* ---------------- 构建新 UI（只建一次，后续仅检查/纠位） ---------------- */
  function ensureUi(){
    var bar = byId('pmBar');
    if (!bar) return false;
    var pmLeft = qs('.pm-left', bar);
    var pmRight = qs('.pm-right', bar);
    if (!pmLeft || !pmRight) return false;

    /* 1) 统一设置入口按钮 */
    var uBtn = byId('bmW2UnifiedToggle');
    if (!uBtn){
      uBtn = document.createElement('button');
      uBtn.type = 'button';
      uBtn.id = 'bmW2UnifiedToggle';
      uBtn.className = 'bm-w2-unified-toggle';
      uBtn.setAttribute('aria-expanded', 'false');
      uBtn.setAttribute('aria-controls', 'bmW2UnifiedPanel');
      uBtn.title = '展开 / 收起统一设置：字幕自动生成、K歌、AI 引擎、电脑性能与解码';
      uBtn.innerHTML = '<span class="bm-w2-ut-ic">⚙</span><span>模式与设置</span><span class="bm-w2-caret">▾</span>';
      var tag = qs('.pm-tag', pmLeft);
      if (tag && tag.parentNode === pmLeft && tag.nextSibling) pmLeft.insertBefore(uBtn, tag.nextSibling);
      else pmLeft.appendChild(uBtn);
    }

    /* 2) 首页显眼且可收起的字幕自动生成开关（默认收起） */
    var sBtn = byId('bmW2SubSwitch');
    if (!sBtn){
      sBtn = document.createElement('button');
      sBtn.type = 'button';
      sBtn.id = 'bmW2SubSwitch';
      sBtn.className = 'bm-w2-sub-switch';
      sBtn.setAttribute('aria-expanded', 'false');
      sBtn.setAttribute('aria-controls', 'bmW2SubFold');
      sBtn.title = '字幕自动生成开关：点击展开 / 收起「字幕自动生成：关 / 开」；只切换开关显示，不会改变当前模式、歌单或画面';
      sBtn.innerHTML = '<span class="bm-w2-dot"></span><span class="bm-w2-sub-txt" id="bmW2SubTxt">字幕自动生成：关</span><span class="bm-w2-caret">▾</span>';
      pmRight.appendChild(sBtn);
    }
    var fold = byId('bmW2SubFold');
    if (!fold){
      fold = document.createElement('div');
      fold.id = 'bmW2SubFold';
      fold.className = 'bm-w2-sub-fold';
      fold.hidden = true;
      if (sBtn.parentNode === pmRight){
        if (sBtn.nextSibling) pmRight.insertBefore(fold, sBtn.nextSibling);
        else pmRight.appendChild(fold);
      } else pmRight.appendChild(fold);
    }
    if (fold.parentNode !== pmRight){
      if (sBtn.nextSibling) pmRight.insertBefore(fold, sBtn.nextSibling); else pmRight.appendChild(fold);
    }
    /* 原有 .pm-btn[data-pm-mode] 分段整体迁入收起容器（仍位于 #pmBar 内，原事件与选择器全部有效） */
    var seg = qs('.pm-seg', bar);
    if (seg && seg.parentNode !== fold) fold.appendChild(seg);

    /* 3) 统一设置面板（默认隐藏） */
    var panel = byId('bmW2UnifiedPanel');
    if (!panel){
      panel = document.createElement('div');
      panel.id = 'bmW2UnifiedPanel';
      panel.className = 'bm-w2-unified-panel';
      panel.hidden = true;
      panel.setAttribute('role', 'dialog');
      panel.setAttribute('aria-label', '模式与设置：字幕自动生成、K歌、AI 与电脑性能');
      panel.innerHTML = ''
        + '<div class="bm-w2-phead"><span class="bm-w2-ptitle">⚙ 模式与设置</span>'
        + '<span class="bm-w2-psub">字幕自动生成 · K歌 · AI 引擎 · 电脑性能统一收纳（不改当前歌单与画面）</span>'
        + '<button type="button" class="bm-w2-pclose" id="bmW2PanelClose" title="收起面板">×</button></div>'
        + '<div class="bm-w2-sec" data-bmw2-sec="sub"><div class="bm-w2-sec-t">字幕自动生成</div>'
        + '<div class="bm-w2-sec-b"><div class="bm-w2-sub-mirror" role="group" aria-label="字幕自动生成开关">'
        + '<button type="button" data-bm-w2-sub="normal" aria-pressed="true">字幕自动生成：关</button>'
        + '<button type="button" data-bm-w2-sub="ktv" aria-pressed="false">字幕自动生成：开</button>'
        + '</div><span class="bm-w2-hint">关＝省显卡低占用；开＝后台预生成精确歌词字幕。与首页「字幕自动生成」开关同源同步。</span></div></div>'
        + '<div class="bm-w2-sec" data-bmw2-sec="ktv"><div class="bm-w2-sec-t">K 歌</div>'
        + '<div class="bm-w2-sec-b" id="bmW2KtvHost"><span class="bm-w2-hint">原模式栏的 K歌键收纳于此，点击打开独立全功能 K 歌窗口（卡片上的「一键K歌」与左侧「K歌歌单」入口也仍可用）。</span></div></div>'
        + '<div class="bm-w2-sec" data-bmw2-sec="ai"><div class="bm-w2-sec-t">AI 相关</div>'
        + '<div class="bm-w2-sec-b" id="bmW2AiHost"><span class="bm-w2-hint">AI 引擎安装、AI 字幕后台线程与云字幕预生成设置。</span></div></div>'
        + '<div class="bm-w2-sec" data-bmw2-sec="perf"><div class="bm-w2-sec-t">电脑性能与解码</div>'
        + '<div class="bm-w2-sec-b bm-w2-perfhost" id="bmW2PerfHost"></div></div>';
      panel.addEventListener('click', function(e){
        var b = e.target && e.target.closest ? e.target.closest('[data-bm-w2-sub]') : null;
        if (!b) return;
        var m = b.getAttribute('data-bm-w2-sub');
        var orig = qs('#pmBar .pm-btn[data-pm-mode="' + (m === 'ktv' ? 'ktv' : 'normal') + '"]');
        if (orig){ try{ orig.click(); }catch(err){} }
        setTimeout(syncSubState, 120);
        setTimeout(syncSubState, 500);
      });
      bar.appendChild(panel);
    }

    /* 4) 一键精选生成按钮迁到左侧栏（推荐/歌单附近） */
    var side = qs('.sidebar');
    if (side){
      var dock = byId('bmW2BuildDock');
      if (!dock){
        dock = document.createElement('div');
        dock.id = 'bmW2BuildDock';
        dock.className = 'bm-w2-build-dock';
        var tools = qs('.side-tools', side);
        var rec = qs('.side-sec[data-sec="rec"]', side);
        if (tools && tools.parentNode === side && tools.nextSibling) side.insertBefore(dock, tools.nextSibling);
        else if (rec && rec.parentNode === side) side.insertBefore(dock, rec);
        else side.insertBefore(dock, side.firstChild);
      }
      var build = byId('pmBuildBtn');
      if (build && build.parentNode !== dock) dock.appendChild(build);
    }
    return true;
  }

  /* 把 K歌键、AI 引擎按钮、性能卡片迁入统一面板（元素原样搬移，事件监听不丢） */
  function relocate(){
    var panel = byId('bmW2UnifiedPanel');
    if (!panel) return;

    var kara = byId('pmOpenUnifiedKaraBtn');
    var kHost = byId('bmW2KtvHost');
    if (kara && kHost && kara.parentNode !== kHost){
      var kh = qs('.bm-w2-hint', kHost);
      if (kh) kHost.insertBefore(kara, kh); else kHost.appendChild(kara);
    }

    var ai = byId('btnAiPacks');
    var aiHost = byId('bmW2AiHost');
    if (ai && aiHost && ai.parentNode !== aiHost){
      var ah = qs('.bm-w2-hint', aiHost);
      if (ah) aiHost.insertBefore(ai, ah); else aiHost.appendChild(ai);
    }
    if (aiHost && !byId('bmW2MoreAi')){
      var more = document.createElement('button');
      more.type = 'button';
      more.id = 'bmW2MoreAi';
      more.className = 'bm-w2-linkbtn';
      more.textContent = '更多 AI 字幕 / 云字幕预生成设置…';
      more.title = '打开「设置」中的云字幕预生成、本机离线识别与缓存等 AI 相关设置';
      more.addEventListener('click', function(){
        var sys = byId('btnSysBtn');
        if (sys){ try{ sys.click(); }catch(e){} }
        setTimeout(function(){
          var p = byId('sysSetPop');
          if (p && !p.classList.contains('hidden')){
            try{ p.scrollTop = 0; }catch(e2){}
            var t = qs('.aip-sys-entry', p) || qs('.ss-card', p);
            if (t && t.scrollIntoView){ try{ t.scrollIntoView({ block: 'start' }); }catch(e3){} }
          }
        }, 80);
      });
      var ah2 = qs('.bm-w2-hint', aiHost);
      if (ah2) aiHost.insertBefore(more, ah2); else aiHost.appendChild(more);
    }

    var perf = byId('perfHwCard');
    var pHost = byId('bmW2PerfHost');
    if (perf && pHost && perf.parentNode !== pHost) pHost.appendChild(perf);
  }

  /* ---------------- 字幕开关状态同步（只在值变化时写入，避免闪烁） ---------------- */
  function currentMode(){
    var bar = byId('pmBar');
    if (!bar) return 'normal';
    var m = bar.getAttribute('data-pm-mode') || 'normal';
    if (m === 'ktv') return 'ktv';
    var on = qs('.pm-btn[data-pm-mode].on', bar);
    if (on && on.getAttribute('data-pm-mode') === 'ktv') return 'ktv';
    return m;
  }

  function syncSubState(){
    var isOn = currentMode() === 'ktv';
    var txt = isOn ? '字幕自动生成：开' : '字幕自动生成：关';
    var sw = byId('bmW2SubSwitch');
    if (sw){
      if (sw.classList.contains('on') !== isOn) sw.classList.toggle('on', isOn);
      var t = byId('bmW2SubTxt');
      if (t && t.textContent !== txt) t.textContent = txt;
      var tip = '字幕自动生成当前：' + (isOn ? '开（后台预生成精确字幕，占显卡）' : '关（省显卡低占用）') + '。点击展开 / 收起开关，不改变当前模式与歌单';
      if (sw.title !== tip) sw.title = tip;
    }
    var btns = document.querySelectorAll('#bmW2UnifiedPanel .bm-w2-sub-mirror button[data-bm-w2-sub]');
    for (var i = 0; i < btns.length; i++){
      var b = btns[i];
      var on = b.getAttribute('data-bm-w2-sub') === (isOn ? 'ktv' : 'normal');
      if (b.classList.contains('on') !== on){
        b.classList.toggle('on', on);
        b.setAttribute('aria-pressed', on ? 'true' : 'false');
      }
    }
  }

  function setPanelOpen(open){
    var panel = byId('bmW2UnifiedPanel');
    var btn = byId('bmW2UnifiedToggle');
    if (!panel || !btn) return;
    open = !!open;
    if (panel.hidden !== !open) panel.hidden = !open;
    var exp = open ? 'true' : 'false';
    if (btn.getAttribute('aria-expanded') !== exp) btn.setAttribute('aria-expanded', exp);
    if (btn.classList.contains('is-open') !== open) btn.classList.toggle('is-open', open);
    if (open){ relocate(); syncSubState(); }
  }

  function setSubFoldOpen(open){
    var fold = byId('bmW2SubFold');
    var sw = byId('bmW2SubSwitch');
    if (!fold || !sw) return;
    open = !!open;
    if (fold.hidden !== !open) fold.hidden = !open;
    var exp = open ? 'true' : 'false';
    if (sw.getAttribute('aria-expanded') !== exp) sw.setAttribute('aria-expanded', exp);
    if (sw.classList.contains('is-open') !== open) sw.classList.toggle('is-open', open);
  }

  /* ---------------- 全局事件（只绑定一次） ---------------- */
  var bound = false;
  function bindOnce(){
    if (bound) return;
    bound = true;
    document.addEventListener('click', function(e){
      var t = e.target;
      if (!t || !t.closest) return;
      if (t.closest('#bmW2UnifiedToggle')){
        e.preventDefault();
        var p = byId('bmW2UnifiedPanel');
        setPanelOpen(p ? p.hidden : true);
        return;
      }
      if (t.closest('#bmW2PanelClose')){ e.preventDefault(); setPanelOpen(false); return; }
      if (t.closest('#bmW2SubSwitch')){
        e.preventDefault();
        var f = byId('bmW2SubFold');
        setSubFoldOpen(f ? f.hidden : true);
        return;
      }
      if (byId('bmW2UnifiedPanel') && !t.closest('#bmW2UnifiedPanel')) setPanelOpen(false);
      if (byId('bmW2SubFold') && !t.closest('#bmW2SubFold') && !t.closest('#bmW2SubSwitch')) setSubFoldOpen(false);
    }, false);
    document.addEventListener('keydown', function(e){
      if (!e || e.key !== 'Escape') return;
      var p = byId('bmW2UnifiedPanel');
      if (p && !p.hidden) setPanelOpen(false);
      var f = byId('bmW2SubFold');
      if (f && !f.hidden) setSubFoldOpen(false);
    }, false);
    window.addEventListener('resize', function(){
      setTimeout(ensureQueueLayout, 60);
      setTimeout(ensureQueueLayout, 360);
    });
  }

  /* 监听模式栏 data-pm-mode 变化，实时同步首页开关文本与面板镜像按钮（无需轮询模式） */
  function bindModeObserver(){
    if (observer) return;
    var bar = byId('pmBar');
    if (!bar || typeof MutationObserver === 'undefined') return;
    try{
      observer = new MutationObserver(function(){
        ensureUi();
        syncSubState();
      });
      observer.observe(bar, { attributes: true, attributeFilter: ['data-pm-mode'] });
    }catch(e){}
  }

  /* ---------------- 轻量巡检（700ms；无变化不写 DOM） ---------------- */
  function reconcile(){
    try{
      if (!ensureUi()) return;
      relocate();
      var card = findCard();
      var sq = byId('pmStageQueue');
      if (card) hookStyle(card);
      if (sq) hookStyle(sq);
      syncSubState();
      ensureQueueLayout();
    }catch(e){}
  }

  function boot(){
    if (!byId('pmBar')){ setTimeout(boot, 300); return; }
    ensureUi();
    relocate();
    bindOnce();
    bindModeObserver();
    syncSubState();
    ensureQueueLayout();
    /* 主动触发一次整体布局（会在本片段的映射钩子内算出贴底无缝高度） */
    setTimeout(function(){
      try{ if (window.__bmLayoutMain) window.__bmLayoutMain(); }catch(e){}
      ensureQueueLayout();
    }, 120);
    setTimeout(function(){
      try{ if (window.__bmLayoutMain) window.__bmLayoutMain(); }catch(e){}
      ensureQueueLayout();
    }, 700);
    if (!ivTimer) ivTimer = setInterval(reconcile, TICK_MS);
  }

  /* 调试/测试接口 */
  window.__bmW2Toolbar = {
    version: '1.0',
    reconcile: reconcile,
    setPanelOpen: setPanelOpen,
    setSubFoldOpen: setSubFoldOpen,
    measureQueueNeed: function(){ return measureQueueNeed(byId('pmStageQueue')); },
    desiredMetrics: function(){ return desiredMetrics(findCard(), byId('pmStageQueue')); },
    isCompactQueueLayout: function(){ return isCompactQueueLayout(findCard(), byId('pmStageQueue')); },
    tickMs: TICK_MS
  };

  if (document.readyState === 'loading'){
    document.addEventListener('DOMContentLoaded', boot, { once: true });
  } else {
    boot();
  }
})();
