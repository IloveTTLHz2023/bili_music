
(function(){
  'use strict';
  if (window.__bmW30BarCtrlInit) return;
  window.__bmW30BarCtrlInit = true;
  function $(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  var LS_HIDDEN = 'bm_w30_bgquick_hidden', LS_AUTOH = 'bm_w30_bar_autohide', LS_BTNS = 'bm_w30_hidden_btns_';
  function lsGet(k){ try{ return localStorage.getItem(k); }catch(e){ return null; } }
  function lsSet(k, v){ try{ localStorage.setItem(k, v); }catch(e){} }
  function lsDel(k){ try{ localStorage.removeItem(k); }catch(e){} }

  function syncCardBlurVar(cb){
    cb = Math.max(0, Math.min(40, Number(cb) || 0));
    var v = cb.toFixed(1) + 'px';
    try{
      document.documentElement.style.setProperty('--bm-w30-card-blur-px', v, 'important');
      document.body.style.setProperty('--bm-w30-card-blur-px', v, 'important');
    }catch(e){}
  }
  window.addEventListener('bm-w1-alpha-applied', function(e){
    if (e && e.detail && e.detail.cardBlur != null) syncCardBlurVar(e.detail.cardBlur);
  });

  /* ---------- 播放栏 bar 自动隐藏（JS 内联 + hover 事件，不依赖 CSS 优先级） ---------- */
  function barsForAutohide(){
    var out = [];
    var f = document.querySelector('footer.playerbar');
    if (f) out.push({ el: f, home: true });
    var fd = document.querySelector('#fxStage .fxs-dock');
    if (fd) out.push({ el: fd, home: false });
    return out;
  }
  function applyBarHiddenVisual(item, hide){
    var el = item.el;
    if (!el) return;
    el.style.setProperty('transition', 'transform .22s ease, opacity .22s ease', 'important');
    if (hide){
      el.style.setProperty('transform', item.home ? 'translateY(calc(100% - 7px))' : 'translate(-50%, calc(100% - 7px))', 'important');
      el.style.setProperty('opacity', '.45', 'important');
      el.style.setProperty('visibility', 'visible', 'important');
    } else {
      el.style.setProperty('transition', 'none', 'important');
      el.style.removeProperty('transform');
      el.style.setProperty('opacity', '1', 'important');
      el.style.removeProperty('visibility');
      void el.offsetWidth;
      el.style.setProperty('transition', 'transform .22s ease, opacity .22s ease', 'important');
    }
  }
  function bindBarHover(item){
    if (!item || !item.el || item.el.__bm30HoverBound) return;
    item.el.__bm30HoverBound = true;
    item.el.addEventListener('mouseenter', function(){
      if (isBarAutoHide()) applyBarHiddenVisual(item, false);
    });
    item.el.addEventListener('mouseleave', function(){
      if (isBarAutoHide()) applyBarHiddenVisual(item, true);
    });
    // 全屏底栏被 fxs-idle 隐藏时也允许移到底部触发显示：底部放一个细触发热区监听鼠标
  }
  function isBarAutoHide(){ return document.body && document.body.classList.contains('bm-w30-bar-autohide'); }
  function refreshAutohideNow(){
    barsForAutohide().forEach(function(it){ bindBarHover(it); applyBarHiddenVisual(it, isBarAutoHide()); });
  }
  function setBarAutoHide(on){
    if (!document.body) return;
    document.body.classList.toggle('bm-w30-bar-autohide', !!on);
    lsSet(LS_AUTOH, on ? '1' : '0');
    var b = $('bmW30AutoHideBarBtn');
    if (b){ b.classList.toggle('on', !!on); b.textContent = '自动隐藏播放栏 bar：' + (on ? '开（鼠标移到最底部弹出）' : '关（点我开启）'); }
    refreshAutohideNow();
  }

  /* ---------- 顶栏胶囊隐藏 -> 原位留 22px 迷你恢复钮（绝不被面板重绘吞掉） ---------- */
  function ensureMiniRestoreBtn(){
    var q = $('bmW27BgQuick');
    if (!q || !q.parentNode) return null;
    var mini = $('bmW30QuickRestoreMini');
    if (!mini){
      mini = document.createElement('button');
      mini.type = 'button'; mini.id = 'bmW30QuickRestoreMini';
      mini.textContent = '◉';
      mini.title = '恢复显示「背景可见」滑条（点击展开完整控件）';
      mini.setAttribute('aria-label', '恢复显示背景可见滑条');
      q.parentNode.insertBefore(mini, q.nextSibling);
      mini.addEventListener('click', function(ev){ ev.preventDefault(); ev.stopPropagation(); setQuickVisible(true); });
    }
    return mini;
  }
  function isQuickHidden(){ return lsGet(LS_HIDDEN) === '1'; }
  function setQuickVisible(vis){
    var q = $('bmW27BgQuick'), mini = ensureMiniRestoreBtn();
    lsSet(LS_HIDDEN, vis ? '0' : '1');
    if (q) q.style.setProperty('display', vis ? '' : 'none', vis ? '' : 'important');
    if (mini) mini.style.setProperty('display', vis ? 'none' : 'inline-flex', 'important');
    if (!vis){
      var pop = $('bmW27BgQuickPop');
      if (pop) pop.classList.remove('on');
      var mb = $('bmW27BgMoreBtn'); if (mb) mb.setAttribute('aria-expanded', 'false');
    }
  }

  /* ---------- 按钮显隐：按场景隐藏 ID 列表写 CSS display:none + bm16 refresh 自动平滑重排 ---------- */
  function getHiddenIds(sc){ try{ return JSON.parse(lsGet(LS_BTNS + sc) || '[]') || []; }catch(e){ return []; } }
  function saveHiddenIds(sc, arr){ if (arr && arr.length) lsSet(LS_BTNS + sc, JSON.stringify(arr)); else lsDel(LS_BTNS + sc); }
  function applyHiddenCss(sc){
    var arr = getHiddenIds(sc);
    var st = $('bmW30HiddenCss_' + sc);
    if (!st){ st = document.createElement('style'); st.id = 'bmW30HiddenCss_' + sc; document.head.appendChild(st); }
    var css = arr.map(function(id){
      return 'html body [data-bm16-root][data-bm16-scene="' + sc + '"] #' + id.replace(/([^\w-])/g, '\\$1') + '{display:none !important}';
    }).join('\n');
    if (st.textContent !== css) st.textContent = css;
    try{ if (window.__bmPlaybar && window.__bmPlaybar.refresh) window.__bmPlaybar.refresh(sc); }catch(e){}
  }
  function sceneTopButtons(sc){
    var root = document.querySelector('[data-bm16-root][data-bm16-scene="' + sc + '"]');
    if (!root) return [];
    var out = [], seen = {};
    // 只取各 zone 的直接子项（顶层布局项），避免嵌套子按钮重复
    var zones = root.querySelectorAll('[data-bm16-zone]');
    for (var z = 0; z < zones.length; z++){
      var kids = zones[z].children;
      for (var i = 0; i < kids.length; i++){
        var el = kids[i];
        if (!el.id || el.classList.contains('bm16-more-btn') || el.id.indexOf('bm16MoreBtn') >= 0) continue;
        if (seen[el.id]) continue;
        seen[el.id] = true;
        out.push(el);
      }
    }
    return out;
  }
  var CN_LABEL = { shuffle:'随机播放', repeat:'循环模式', seekback:'快退', seekfwd:'快进', rate:'倍速', lyric:'歌词', download:'下载', comments:'评论', mute:'静音', volume:'音量', queue:'歌单' };
  function labelFor(el){
    for (var k in CN_LABEL){ if ((el.id || '').toLowerCase().indexOf(k) >= 0) return CN_LABEL[k]; }
    var t = (el.getAttribute('title') || el.getAttribute('aria-label') || el.textContent || '').replace(/\s+/g, '').trim();
    if (/[\u4e00-\u9fff]/.test(t)) return t.slice(0, 8);
    return el.id || '按钮';
  }
  function renderButtonGrid(){
    var grid = $('bmW30BtnGrid'), scSel = $('bmW30BarScene');
    if (!grid || !scSel) return;
    var sc = scSel.value || 'home';
    var hid = getHiddenIds(sc);
    var els = sceneTopButtons(sc);
    grid.innerHTML = '';
    if (!els.length){ grid.innerHTML = '<div class="bm30-mini-tip" style="grid-column:1/-1">该场景播放栏未挂载，切过去后再来勾选</div>'; return; }
    els.forEach(function(el){
      var on = hid.indexOf(el.id) < 0;
      var lab = document.createElement('label');
      lab.title = '取消勾选 = 隐藏此按钮并自动让位（持久记住）；重新勾选恢复';
      lab.innerHTML = '<input type="checkbox"' + (on ? ' checked' : '') + '> <span>' + labelFor(el) + '</span>';
      lab.querySelector('input').addEventListener('change', function(){
        var a = getHiddenIds(sc);
        if (!this.checked){ if (a.indexOf(el.id) < 0) a.push(el.id); }
        else { a = a.filter(function(x){ return x !== el.id; }); }
        saveHiddenIds(sc, a);
        applyHiddenCss(sc);
      });
      grid.appendChild(lab);
    });
  }
  function restoreAllButtons(sc){
    saveHiddenIds(sc, []);
    applyHiddenCss(sc);
    renderButtonGrid();
  }

  function enhancePop(){
    var pop = $('bmW27BgQuickPop');
    if (!pop || pop.__bm30Enhanced) return;
    pop.__bm30Enhanced = true;
    pop.addEventListener('pointerdown', function(ev){ ev.stopPropagation(); }, false);
    pop.addEventListener('click', function(ev){ ev.stopPropagation(); }, false);

    var oa = $('bmW27OpenAlphaBtn');
    var box = document.createElement('div');
    box.id = 'bmW30BarCtrlBox';
    box.innerHTML = '<div class="bm30-sec-title">隐藏 / 显示：按钮与播放栏 bar</div>'
      + '<div class="bm30-scene-row"><span>作用于：</span><select id="bmW30BarScene"><option value="home">首页播放栏</option><option value="fs">全屏播放栏</option><option value="ktv">K歌播放栏</option></select><button type="button" class="bm30-act-btn" id="bmW30ShowAllBtn" style="margin-left:auto">全部显示</button></div>'
      + '<div class="bm30-btn-grid" id="bmW30BtnGrid"></div>'
      + '<div class="bm30-mini-tip">取消勾选即隐藏该按钮、旁边按钮自动平滑让位不占位置（刷新也记住）；想恢复再勾上或点「全部显示」。</div>'
      + '<div class="bm30-row-btns"><button type="button" class="bm30-act-btn" id="bmW30AutoHideBarBtn">自动隐藏播放栏 bar</button></div>'
      + '<div class="bm30-mini-tip">开启后整条底栏平时往下收起只留细边，鼠标移到最底部/细边上整条滑出，移开自动收起。</div>'
      + '<div class="bm30-sec-title">顶栏这个快捷控件</div>'
      + '<div class="bm30-row-btns"><button type="button" class="bm30-act-btn danger" id="bmW30HideQuickBtn">隐藏顶栏这条「背景可见」控件</button></div>'
      + '<div class="bm30-mini-tip">隐藏后原位置只留一个 22px 小圆钮 ◉，点它一下就能恢复这条滑条，不占空间也不怕找不到。</div>';
    if (oa && oa.parentNode === pop) pop.insertBefore(box, oa); else pop.appendChild(box);

    $('bmW30BarScene').addEventListener('change', renderButtonGrid);
    $('bmW30ShowAllBtn').addEventListener('click', function(){ restoreAllButtons($('bmW30BarScene').value || 'home'); });
    $('bmW30AutoHideBarBtn').addEventListener('click', function(){ setBarAutoHide(!isBarAutoHide()); });
    $('bmW30HideQuickBtn').addEventListener('click', function(){ setQuickVisible(false); });
    var mb = $('bmW27BgMoreBtn'), lb = $('bmW27BgLb');
    [mb, lb].forEach(function(b){ if (b) b.addEventListener('click', function(){ setTimeout(renderButtonGrid, 40); }); });
    setBarAutoHide(lsGet(LS_AUTOH) === '1');
    setQuickVisible(!isQuickHidden());
    renderButtonGrid();
  }

  function init(){
    try{ var rootV = getComputedStyle(document.documentElement).getPropertyValue('--pm-card-blur'); var n = parseFloat(rootV); if (isFinite(n)) syncCardBlurVar(n); }catch(e){}
    ['home', 'fs', 'ktv'].forEach(function(sc){ if (getHiddenIds(sc).length) applyHiddenCss(sc); });
    setBarAutoHide(lsGet(LS_AUTOH) === '1');
    setQuickVisible(!isQuickHidden());
    enhancePop();

    var mo = new MutationObserver(function(){
      if ($('bmW27BgQuickPop') && !$('bmW27BgQuickPop').__bm30Enhanced) enhancePop();
      if ($('bmW27BgQuick')) ensureMiniRestoreBtn();
    });
    try{ mo.observe(document.body, { childList: true, subtree: false }); }catch(e){}
    var n = 0, iv = setInterval(function(){
      enhancePop();
      if (lsGet(LS_AUTOH) === '1') refreshAutohideNow();
      if (++n >= 20) clearInterval(iv);
    }, 400);
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init, { once: true });
  else init();
})();
