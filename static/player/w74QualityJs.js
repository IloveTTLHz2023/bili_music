
(function(){
  if (window.__w74Quality && window.__w74Quality.__inited) return;
  var API = '/api/lyric/auto_policy/quality_prefs';
  var DEFAULT = {v:1, mode:'auto', scenes:{daily_listen:{mode:'auto'}, karaoke:{mode:'auto'}, display:{mode:'auto', pregen:true}},
    allow_online_api:false, allow_heavy_in_game:false, game_mode:false, allow_background_upgrade:true, subtitle_service_mode:'visible_only'};
  var MODES = ['auto','fast','enhanced','full','max'];
  var SUBS = ['off','visible_only','always'];
  var SCENES = ['daily_listen','karaoke','display'];
  var MODE_LABEL = {auto:'自动（按场景）', fast:'快速（0模型）', enhanced:'增强（小模型1次）', full:'完整（4B/3B 分窗）', max:'最高（在线API/9B）'};
  var SUB_LABEL = {off:'关闭（完全不生成/不显示）', visible_only:'仅可见时（后台/最小化关闭）', always:'常驻（隐藏时也预生成）'};
  var SCENE_LABEL = {daily_listen:'日常听歌', karaoke:'K歌', display:'展示（屏保/桌面/大屏MV）'};
  var state = {prefs:null, scene:'daily_listen', saving:false, source:'', migrated:false, schema:null};
  function clone(o){ try{return JSON.parse(JSON.stringify(o));}catch(e){return cloneObj(o);} }
  function cloneObj(o){ if(!o||typeof o!=='object') return o; if(Array.isArray(o)) return o.map(cloneObj); var r={}; for(var k in o){ if(Object.prototype.hasOwnProperty.call(o,k)) r[k]=cloneObj(o[k]); } return r; }
  function norm(raw){
    var d = clone(DEFAULT);
    if(!raw || typeof raw !== 'object') return d;
    if(MODES.indexOf(String(raw.mode||'').toLowerCase())>=0) d.mode = String(raw.mode).toLowerCase();
    if(raw.scenes && typeof raw.scenes==='object'){
      SCENES.forEach(function(s){
        var it=raw.scenes[s];
        if(it && typeof it==='object'){
          if(MODES.indexOf(String(it.mode||'').toLowerCase())>=0) d.scenes[s].mode = String(it.mode).toLowerCase();
          if(s==='display' && typeof it.pregen==='boolean') d.scenes.display.pregen = it.pregen;
        }
      });
    }
    ['allow_online_api','allow_heavy_in_game','game_mode','allow_background_upgrade'].forEach(function(k){
      if(typeof raw[k]==='boolean') d[k]=raw[k];
    });
    if(SUBS.indexOf(String(raw.subtitle_service_mode||'').toLowerCase())>=0) d.subtitle_service_mode = String(raw.subtitle_service_mode).toLowerCase();
    return d;
  }
  function patch(cur, field, value, scene){
    var n = norm(cur);
    if(field==='mode' || field==='subtitle_service_mode' || field==='allow_online_api' || field==='allow_heavy_in_game' || field==='allow_background_upgrade') n[field]=value;
    if(field==='scene_mode' && SCENES.indexOf(scene)>=0) n.scenes[scene].mode=value;
    if(field==='display_pregen') n.scenes.display.pregen=!!value;
    if(field==='game_mode') n.game_mode = !!value;
    return norm(n);
  }
  function qs(sel, root){ return (root||document).querySelector(sel); }
  function mk(tag, attrs, text){ var e=document.createElement(tag); if(attrs){for(var k in attrs){ if(k==='className') e.className=attrs[k]; else if(k==='dataset'){for(var dk in attrs[k]) e.dataset[dk]=attrs[k][dk];} else e.setAttribute(k, attrs[k]); }} if(text!=null) e.textContent=text; return e; }
  function msg(t){
    var m=qs('#w74QMsg'); if(m) m.textContent=t||'';
    if(typeof window.toastMsg==='function'){ try{ window.toastMsg(t, 1800); }catch(e){} }
  }
  function ensure(){
    if(document.getElementById('w74QualityPop')) return;
    var pop = mk('div',{id:'w74QualityPop'}); pop.hidden=true;
    pop.innerHTML =
      '<div class="w74-h"><span>歌词质量 / 字幕服务 / 游戏</span><button type="button" class="w74-x" id="w74QX" title="关闭">×</button></div>'+
      '<div class="w74-row"><label>质量档位<span class="w74-sub">日常便宜快速；K歌/展示自动更高档</span></label><select id="w74QMode"></select></div>'+
      '<div class="w74-row"><label>场景（编辑）<span class="w74-sub">只切换下面场景档位的编辑对象</span></label><select id="w74QScene"></select></div>'+
      '<div class="w74-row"><label>当前场景档位<span class="w74-sub">可分场景覆盖全局档位</span></label><select id="w74QSceneMode"></select></div>'+
      '<div class="w74-row" id="w74QPregenRow"><label>展示场景预生成<span class="w74-sub">屏保/桌面/大屏MV 提前缓存一次</span></label><input type="checkbox" id="w74QPregen"></div>'+
      '<div class="w74-row"><label>字幕服务<span class="w74-sub">off 完全关闭（不生成/不预取/不显示）</span></label><select id="w74QSub"></select></div>'+
      '<div class="w74-row"><label>游戏模式（限制重流程）<span class="w74-sub">开=游戏/开黑时只走 fast，不跑重流程；关=允许重流程</span></label><input type="checkbox" id="w74QGame"></div>'+
      '<div class="w74-row"><label>空闲后台升级<span class="w74-sub">日常 enhanced 空闲时后台升 full，不阻塞播放</span></label><input type="checkbox" id="w74QBg"></div>'+
      '<div class="w74-row"><label>允许在线 API（max档）<span class="w74-sub">默认关；需已配置官方 API key</span></label><input type="checkbox" id="w74QOnline"></div>'+
      '<div class="w74-msg" id="w74QMsg"></div>'+
      '<div class="w74-actions"><button type="button" class="w74-b" id="w74QReset">恢复默认</button><button type="button" class="w74-b" id="w74QClose">关闭</button></div>';
    document.body.appendChild(pop);
    function opts(sel, vals, labels){ sel.innerHTML=''; vals.forEach(function(v){ var o=mk('option',{value:v},labels[v]||v); sel.appendChild(o); }); }
    opts(qs('#w74QMode'), MODES, MODE_LABEL);
    opts(qs('#w74QSub'), SUBS, SUB_LABEL);
    opts(qs('#w74QScene'), SCENES, SCENE_LABEL);
    opts(qs('#w74QSceneMode'), MODES, MODE_LABEL);
    qs('#w74QX').onclick = close; qs('#w74QClose').onclick = close;
    qs('#w74QReset').onclick = function(){ post({reset:true}); };
    qs('#w74QMode').onchange = function(){ fire('mode', this.value); };
    qs('#w74QSub').onchange = function(){ fire('subtitle_service_mode', this.value); };
    qs('#w74QScene').onchange = function(){ state.scene=this.value; render(); };
    qs('#w74QSceneMode').onchange = function(){ fire('scene_mode', this.value, state.scene); };
    qs('#w74QPregen').onchange = function(){ fire('display_pregen', !!this.checked); };
    qs('#w74QGame').onchange = function(){ fire('game_mode', !!this.checked); };
    qs('#w74QBg').onchange = function(){ fire('allow_background_upgrade', !!this.checked); };
    qs('#w74QOnline').onchange = function(){ fire('allow_online_api', !!this.checked); };
  }
  function render(){
    ensure(); var p = state.prefs || norm(null);
    qs('#w74QMode').value = p.mode;
    qs('#w74QScene').value = state.scene;
    qs('#w74QSceneMode').value = (p.scenes[state.scene] && p.scenes[state.scene].mode) || 'auto';
    qs('#w74QPregenRow').style.display = state.scene==='display' ? '' : 'none';
    qs('#w74QPregen').checked = !!(p.scenes.display && p.scenes.display.pregen);
    qs('#w74QSub').value = p.subtitle_service_mode;
    qs('#w74QGame').checked = !!p.game_mode;
    qs('#w74QBg').checked = !!p.allow_background_upgrade;
    qs('#w74QOnline').checked = !!p.allow_online_api;
    qs('#w74QMsg').textContent = state.saving ? '保存中…' : (state.migrated ? '当前按旧预算显示建议档位；修改保存后生效' : '');
  }
  function fire(field, value, scene){
    if(state.saving) return;
    var next = patch(state.prefs || norm(null), field, value, scene);
    var prev = state.prefs;
    state.prefs = next; state.saving = true; render();
    fetch(API, {method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'}, body:JSON.stringify({prefs:next})})
      .then(function(r){ return r.json(); })
      .then(function(d){
        state.saving = false;
        if(d && d.ok && d.prefs){ state.prefs = norm(d.prefs); state.migrated=false; render(); msg('质量档位已保存'); }
        else { state.prefs = prev; render(); msg('保存失败：' + ((d&&d.error)||'未知错误')); }
      }).catch(function(e){ state.saving=false; state.prefs=prev; render(); msg('保存失败：网络/服务不可用'); });
  }
  function post(body){
    state.saving = true; render();
    fetch(API,{method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)})
      .then(function(r){ return r.json(); })
      .then(function(d){ state.saving=false; if(d&&d.ok&&d.prefs){ state.prefs=norm(d.prefs); state.migrated=false; render(); msg('已恢复默认'); } else { render(); msg('操作失败：'+((d&&d.error)||'未知错误')); } })
      .catch(function(){ state.saving=false; render(); msg('网络/服务不可用'); });
  }
  function load(){
    return fetch(API, {credentials:'same-origin'}).then(function(r){ return r.json(); }).then(function(d){
      if(!d || !d.ok) throw new Error((d&&d.error)||'load_failed');
      state.prefs = norm(d.prefs || d.defaults); state.source = d.source||''; state.migrated = !!d.migrated; state.schema = d.schema||null;
      render(); return d;
    });
  }
  function open(){
    ensure(); var pop=document.getElementById('w74QualityPop'); if(!pop) return;
    pop.hidden=false; document.body.classList.add('bm-w74-q-open');
    if(!state.prefs){ msg('读取中…'); load().catch(function(e){ msg('读取失败：'+String(e&&e.message||e)); }); } else render();
  }
  function close(){
    var pop=document.getElementById('w74QualityPop'); if(pop) pop.hidden=true;
    document.body.classList.remove('bm-w74-q-open');
  }
  function toggle(){ var pop=document.getElementById('w74QualityPop'); if(pop && !pop.hidden) close(); else open(); }
  function mountBtn(){
    if(document.getElementById('w74QualityBtn')) return;
    var actions = document.querySelector('.top-actions'); if(!actions) return;
    var b = mk('button',{id:'w74QualityBtn', className:'btn-ghost w74-qbtn', type:'button', title:'质量档位 / 字幕服务 / 游戏开关'},'画质/游戏');
    b.onclick = toggle;
    var anchor = document.getElementById('w73AppearBtn');
    if(anchor && anchor.parentNode===actions){ actions.insertBefore(b, anchor.nextSibling); } else { actions.appendChild(b); }
  }
  document.addEventListener('keydown', function(e){ if(e && e.key==='Escape'){ var pop=document.getElementById('w74QualityPop'); if(pop && !pop.hidden) close(); } });
  try{ mountBtn(); }catch(e){}
  try{ setInterval(mountBtn, 1000); }catch(e){}
  window.__w74Quality = {__inited:true, open:open, close:close, toggle:toggle, load:load, state:state, norm:norm, patch:patch, render:render};
})();

