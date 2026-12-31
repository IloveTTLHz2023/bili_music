/* W89 参数注册表（设置重做 S2 的第一步：数据层单一真源）
 * 目标：把「同一个意思存了几处」收口到一张表里：
 *   - 唯一写入口：__bmParams.set(id, val) → 写主键 + 写旧键（双写一个版本周期）+ 触发既有 ui_prefs 同步
 *   - 唯一真源：读主键 → 没读到时按 legacy[] 顺序兜底 → 再没有给默认值
 *   - 显式作用域：scope = global | scoped | mirror（本表全部登记元数据，供后续 UI 与审计）
 *   - 互斥组：group + groupOn，用于审计「同组多个处于激活态」的冲突
 * 约束：不建 DOM、不建定时器、不建 rAF、不新建网络请求；只读/写 localStorage 并复用既有 window.__bmUiPrefsTouch。
 */
(function(){
  'use strict';
  if (window.__bmParams && window.__bmParams.__ver) return;

  var VER = 'w89-params-1';
  var DEFS = {};
  var ORDER = [];
  var GROUPS = {};
  var MIGRATED = 0;
  var TYPES = { bool1: 1, num: 1, str: 1, json: 1 };

  function rawGet(k){
    try{ return localStorage.getItem(k); }catch(e){ return null; }
  }
  function rawSet(k, v){
    try{
      if (v == null) localStorage.removeItem(k);
      else localStorage.setItem(k, v);
      return true;
    }catch(e){ return false; }
  }
  function touchPrefs(){
    try{ if (typeof window.__bmUiPrefsTouch === 'function') window.__bmUiPrefsTouch(); }catch(e){}
  }
  function parse(spec, raw){
    if (raw == null) return undefined;
    if (spec.type === 'bool1'){
      return raw === '1' || raw === 'true' || raw === '{"on":true}';
    }
    if (spec.type === 'str'){
      var s = raw;
      try{ var j = JSON.parse(raw); if (typeof j === 'string') s = j; }catch(e){}
      return s;
    }
    if (spec.type === 'num'){
      var n = Number(raw);
      if (!isFinite(n)){
        try{ n = Number(JSON.parse(raw)); }catch(e){ n = NaN; }
      }
      return isFinite(n) ? n : undefined;
    }
    try{ return JSON.parse(raw); }catch(e){ return raw; }
  }
  function serialize(spec, val){
    if (spec.type === 'bool1') return val ? '1' : '0';
    if (spec.type === 'str') return String(val);
    if (spec.type === 'num') return String(Number(val));
    return JSON.stringify(val);
  }
  function valid(spec, val){
    if (val === undefined) return false;
    if (spec.type === 'bool1') return true;
    if (spec.type === 'num'){
      if (typeof val !== 'number' || !isFinite(val)) return false;
      if (spec.min != null && val < spec.min) return false;
      if (spec.max != null && val > spec.max) return false;
      return true;
    }
    if (spec.type === 'str'){
      if (typeof val !== 'string') return false;
      if (spec.values && spec.values.indexOf(val) < 0) return false;
      return true;
    }
    return true;
  }
  function normalize(spec, val){
    if (spec.type === 'bool1') return !!val;
    if (spec.type === 'num'){
      var n = Number(val);
      if (!isFinite(n)) return undefined;
      if (spec.min != null) n = Math.max(spec.min, n);
      if (spec.max != null) n = Math.min(spec.max, n);
      return n;
    }
    if (spec.type === 'str'){
      var s = String(val);
      if (spec.values && spec.values.indexOf(s) < 0) return undefined;
      return s;
    }
    return val;
  }

  function register(spec){
    /* 适配器型参数：spec.get()/spec.set(v) 由拥有该状态的模块提供（如 W73 的场景图层），本表不碰存储、只做校验/归一/审计入口 */
    if (spec && typeof spec.get === 'function' && typeof spec.set === 'function' && !spec.key){ spec.adapter = true; spec.key = null; }
    if (!spec || !spec.id || (!spec.key && !spec.adapter)) return false;
    if (!TYPES[spec.type]) spec.type = 'str';
    if (!(spec.legacy instanceof Array)) spec.legacy = [];
    if (spec.scope !== 'scoped' && spec.scope !== 'mirror') spec.scope = 'global';
    spec.legacy = spec.legacy.filter(function(k){ return k && k !== spec.key; });
    if (!DEFS[spec.id]) ORDER.push(spec.id);
    DEFS[spec.id] = spec;
    return true;
  }
  function get(id){
    var spec = DEFS[id];
    if (!spec) return undefined;
    if (spec.adapter){
      try{
        var av = spec.get();
        if (av !== undefined && valid(spec, av)) return av;
      }catch(e){}
      return spec.def;
    }
    var raw = rawGet(spec.key);
    if (raw != null){
      var v = parse(spec, raw);
      if (valid(spec, v)) return v;
    }
    for (var i = 0; i < spec.legacy.length; i++){
      var lr = rawGet(spec.legacy[i]);
      if (lr != null){
        var lv = parse(spec, lr);
        if (valid(spec, lv)) return lv;
      }
    }
    return spec.def;
  }
  function set(id, val){
    var spec = DEFS[id];
    if (!spec) return false;
    var nv = normalize(spec, val);
    if (nv === undefined || !valid(spec, nv)) return false;
    if (spec.adapter){
      var aok = false;
      try{ aok = spec.set(nv) !== false; }catch(e){ aok = false; }
      if (aok) touchPrefs();
      return aok;
    }
    var s = serialize(spec, nv);
    var ok = rawSet(spec.key, s);
    for (var i = 0; i < spec.legacy.length; i++) rawSet(spec.legacy[i], s);
    touchPrefs();
    return ok;
  }
  function clear(id){
    var spec = DEFS[id];
    if (!spec) return false;
    if (spec.adapter) return false;   /* 适配器参数无自有存储，不清 */
    rawSet(spec.key, null);
    for (var i = 0; i < spec.legacy.length; i++) rawSet(spec.legacy[i], null);
    touchPrefs();
    return true;
  }
  function migrate(){
    var changed = 0;
    for (var i = 0; i < ORDER.length; i++){
      var spec = DEFS[ORDER[i]];
      if (spec.adapter) continue;
      if (rawGet(spec.key) != null) continue;
      for (var j = 0; j < spec.legacy.length; j++){
        var lr = rawGet(spec.legacy[j]);
        if (lr == null) continue;
        var lv = parse(spec, lr);
        if (!valid(spec, lv)) continue;
        if (rawSet(spec.key, serialize(spec, lv))) changed++;
        break;
      }
    }
    if (changed) touchPrefs();
    return changed;
  }
  function group(gid, cfg){
    if (!gid) return null;
    if (cfg) GROUPS[gid] = cfg;
    return GROUPS[gid] || null;
  }
  function audit(){
    var conflicts = [];
    for (var i = 0; i < ORDER.length; i++){
      var spec = DEFS[ORDER[i]];
      if (spec.adapter){
        try{
          var av = spec.get();
          if (av !== undefined && !valid(spec, av)) conflicts.push({ id: spec.id, type: 'invalid', adapter: true, value: String(av).slice(0, 80) });
        }catch(e){ conflicts.push({ id: spec.id, type: 'invalid', adapter: true, value: 'throw' }); }
        continue;
      }
      var cRaw = rawGet(spec.key);
      var cVal = cRaw != null ? parse(spec, cRaw) : undefined;
      var cValid = cRaw != null && valid(spec, cVal);
      if (cRaw != null && !cValid){
        conflicts.push({ id: spec.id, type: 'invalid', key: spec.key, raw: String(cRaw).slice(0, 80) });
      }
      for (var j = 0; j < spec.legacy.length; j++){
        var lk = spec.legacy[j];
        var lRaw = rawGet(lk);
        if (lRaw == null) continue;
        var lVal = parse(spec, lRaw);
        if (!valid(spec, lVal)) continue;
        if (cRaw == null){
          conflicts.push({ id: spec.id, type: 'legacy-only', legacyKey: lk, legacy: lVal });
        } else if (cValid && serialize(spec, cVal) !== serialize(spec, lVal)){
          conflicts.push({ id: spec.id, type: 'legacy-diverge', legacyKey: lk, canonical: cVal, legacy: lVal });
        }
      }
    }
    Object.keys(GROUPS).forEach(function(gid){
      var g = GROUPS[gid];
      if (!g || g.mode !== 'single' || !(g.ids instanceof Array)) return;
      var on = [];
      g.ids.forEach(function(id){
        var spec = DEFS[id];
        if (!spec) return;
        var v = get(id);
        var active = (spec.groupOn != null) ? (v === spec.groupOn) : !!v;
        if (active) on.push(id);
      });
      if (on.length > 1) conflicts.push({ group: gid, type: 'group-multi', active: on });
    });
    return { ver: VER, ts: Date.now(), total: ORDER.length, migrated: MIGRATED, ok: conflicts.length === 0, conflicts: conflicts };
  }
  function list(){
    return ORDER.map(function(id){
      var spec = DEFS[id];
      return { id: id, key: spec.key, legacy: spec.legacy.slice(), scope: spec.scope, type: spec.type, def: spec.def, adapter: !!spec.adapter, label: spec.label || id };
    });
  }

  /* ---------------- 已登记参数（低风险、非外观域优先；外观域留待 T1-S3 统一接入） ---------------- */
  register({ id: 'autoVol', key: 'bm_autovol_v1', type: 'bool1', def: false, scope: 'global', label: '自动音量' });
  register({ id: 'dmzone', key: 'bm_uni_dm_zone_v1', legacy: ['uni_dm_zone_v1'], type: 'str', values: ['band', 'stage', 'off'], def: 'band', scope: 'global', label: '弹幕显示区' });
  register({ id: 'pmpure', key: 'bm_pm_pure_card_v1', legacy: ['pm_pure_card_v1'], type: 'bool1', def: false, scope: 'global', label: '纯净卡片' });
  register({ id: 'pmscale', key: 'bm_pm_card_scale_v1', legacy: ['pm_card_scale_v1'], type: 'num', min: 0.6, max: 1.4, def: 1, scope: 'global', label: '卡片缩放' });
  register({ id: 'lyricBoxH', key: 'bm_lyric_box_h', legacy: ['lyric_box_h'], type: 'num', min: 0, max: 520, def: 0, scope: 'global', label: '歌词框高度(0=自动)' });
  register({ id: 'ktvAccomp', key: 'bm_ktv_accomp_pref', legacy: ['bm_ktv_audio_pref', 'bm_accomp_pref'], type: 'str', values: ['auto', 'bili', 'ai', 'local'], def: 'auto', scope: 'global', label: 'K歌默认唱什么' });
  register({ id: 'ktvMv', key: 'bm_ktv_mv_pref', legacy: [], type: 'str', def: 'auto', scope: 'global', label: 'K歌画面来源' });

  MIGRATED = migrate();

  window.__bmParams = {
    __ver: VER,
    register: register,
    get: get,
    set: set,
    clear: clear,
    migrate: migrate,
    audit: audit,
    list: list,
    group: group,
    has: function(id){ return !!DEFS[id]; },
    keyOf: function(id){ return DEFS[id] ? DEFS[id].key : null; }
  };
})();
