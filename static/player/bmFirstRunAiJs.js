
/* ===== 首启免费 AI 接入引导（独立自包含 IIFE，幂等 window.__bmFirstRunAi；不改既有块）=====
 *  目标：首次使用软件时，30 秒接入一个免费在线大模型（免费 API 优先 / 匿名兜底 / 网页端引导），
 *        让 AI 能力（歌词找词、AI 控制台、接入管理）在「免费额度用不完」的前提下开箱可用。
 *  数据源（全部同源相对路径 → 本机 8766）：
 *    GET  /api/ai_ability/status        → 判定是否需要引导（custom_apis 为空 + 无已配 Key 的付费在线）
 *    POST /api/ai_ability/prefs         → 保存/追加 custom_apis（整表语义；不带 api_key 的旧项由后端保留原 Key）
 *    POST /api/ai_ability/model_action  → {id, action:'test'} 只读 GET /models（4s 超时，不 chat、不烧 token）
 *  本地存储：localStorage['bm_first_run_ai_onboard_v1'] 只在不存在时自动弹；'done'（接入成功）/ 'later'（稍后）/ 'never'（不再提示）都不再自动弹。
 *  安全：Key 只存在输入框（type=password）→ 只 POST 给本机 8766 → 读取后立即清空 value；不写 LS、不进 state、不打印 console。
 */
(function(){
  'use strict';
  if (window.__bmFirstRunAi && window.__bmFirstRunAi.ver) return;

  var VER = 'fra-1.0';
  var LS_KEY = 'bm_first_run_ai_onboard_v1';
  var AUTO_DELAY_MS = 1800;        // 首次满足条件后延迟出现（等页面/播放稳定）
  var STATUS_TIMEOUT_MS = 8000;
  var FETCH_TIMEOUT_MS = 15000;
  var TEST_TIMEOUT_MS = 12000;
  var ANON_ID = 'online_pollinations_anon';
  var RE_ID = /^custom_[a-z0-9_]{2,28}$/;
  var RE_BASE = /^https?:\/\/[^\s]+$/i;

  /* ---------------- 通道定义（3 个免费通道；GLM 已从免费清单移除，用户自配 custom_glm 仍保留可用；网页端只做折叠引导，不算通道卡片） ---------------- */
  var CHANNELS = {
    modelscope: {
      key: 'modelscope', kind: 'custom', id: 'custom_modelscope', short: '魔搭 ModelScope',
      name: '魔搭 ModelScope（免费）',
      base_url: 'https://api-inference.modelscope.cn/v1', model: 'deepseek-ai/DeepSeek-V4-Flash-0731',
      link: 'https://modelscope.cn/my/myaccesstoken',
      okLine: '✅ 魔搭 ModelScope 已接入，可去 AI 能力 / 控制台使用'
    },
    siliconflow: {
      key: 'siliconflow', kind: 'custom', id: 'custom_siliconflow', short: '硅基流动',
      name: '硅基流动免费模型',
      base_url: 'https://api.siliconflow.cn/v1', model: 'Qwen/Qwen3-8B',
      link: 'https://cloud.siliconflow.cn/account/ak',
      okLine: '✅ 硅基流动已接入，可去 AI 能力 / 控制台使用'
    },
    anon: {
      key: 'anon', kind: 'anon', id: ANON_ID, short: '匿名免费 Pollinations',
      name: 'Pollinations 匿名兜底',
      okLine: '✅ 匿名兜底已启用（Pollinations 内置，免注册），可去 AI 能力 / 控制台使用'
    }
  };
  var CHAN_ORDER = ['modelscope', 'siliconflow', 'anon'];

  function esc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, function(c){
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }
  function cleanBase(u){ return String(u == null ? '' : u).trim().replace(/\/+$/, ''); }

  /* ---------------- 纯函数（无 DOM / 无网络；供 DOM 流程与离线单测共用） ---------------- */
  var pure = {
    LS_KEY: LS_KEY,
    ANON_ID: ANON_ID,
    channels: CHANNELS,
    chanOrder: CHAN_ORDER.slice(),

    /** 是否「尚未配置任何可用在线 AI」→ 需要首启引导（以后台 GET /api/ai_ability/status 为准）。 */
    diagnoseStatus: function(st){
      if (!st || typeof st !== 'object' || st.ok === false) return { ok: false, show: false, reason: 'backend_unavailable', customs: 0, keyed: 0 };
      if (!Array.isArray(st.custom_apis)) return { ok: false, show: false, reason: 'no_custom_field', customs: 0, keyed: 0 };
      var nCustom = st.custom_apis.length, keyed = 0;
      (st.online_models || []).forEach(function(m){
        if (m && m.id !== ANON_ID && m.has_key === true && m.enabled !== false) keyed++;
      });
      if (nCustom > 0) return { ok: true, show: false, reason: 'has_custom_api', customs: nCustom, keyed: keyed };
      if (keyed > 0) return { ok: true, show: false, reason: 'has_keyed_online', customs: 0, keyed: keyed };
      return { ok: true, show: true, reason: 'no_online_ai', customs: 0, keyed: 0 };
    },

    /** 首次启动是否自动弹：LS 上没有任何记录（done/later/never 都算有记录 → 不再自动弹），且诊断结论 show。 */
    shouldAutoShow: function(lsVal, st){
      if (lsVal !== null && lsVal !== undefined && String(lsVal) !== '') return false;
      return !!pure.diagnoseStatus(st).show;
    },

    /** status.custom_apis（掩码版）→ 可整表回传的列表：不携带任何 key 字段（同 id 空 Key 由后端保留原值）。 */
    baseList: function(st){
      var out = [];
      ((st && st.custom_apis) || []).forEach(function(c){
        if (!c || !RE_ID.test(String(c.id || ''))) return;
        out.push({
          id: String(c.id), name: String(c.name || ''), base_url: String(c.base_url || ''), model: String(c.model || ''),
          enabled: c.enabled !== false, created_at: Number(c.created_at) || 0
        });
      });
      return out;
    },

    /** 为新条目选 id：同 id 且同 base_url → 复用（更新）；否则被占用 → 追加 _2/_3…（总长 ≤ 35）。 */
    pickId: function(baseId, baseUrl, existing){
      var b = String(baseId || 'custom_api');
      if (!RE_ID.test(b)) b = 'custom_api';
      var nb = cleanBase(baseUrl).toLowerCase();
      var byId = {};
      (existing || []).forEach(function(c){ if (c && c.id) byId[c.id] = c; });
      if (!byId[b]) return { id: b, reuse: false };
      if (nb && cleanBase(byId[b].base_url).toLowerCase() === nb) return { id: b, reuse: true };
      for (var n = 2; n <= 20; n++){
        var cand = b + '_' + n;
        if (cand.length <= 35 && !byId[cand]) return { id: cand, reuse: false };
      }
      return null;
    },

    /** 构造 POST /api/ai_ability/prefs 的 custom_apis 整表：旧项原样保留（不带 Key）+ 新增/更新本通道条目（带 Key）。 */
    buildSaveList: function(st, chan, vals, now){
      if (!chan || chan.kind !== 'custom') return { ok: false, error: '该通道不需要填写 Key' };
      vals = vals || {};
      var key = String(vals.key == null ? '' : vals.key).trim();
      var model = String(vals.model == null ? '' : vals.model).trim().slice(0, 80) || String(chan.model || '');
      var base = cleanBase(vals.base == null || vals.base === '' ? chan.base_url : vals.base).slice(0, 300);
      if (!RE_BASE.test(base)) return { ok: false, error: 'Base URL 需以 http:// 或 https:// 开头且不含空格' };
      if (!model) return { ok: false, error: '请填写模型名' };
      if (!key) return { ok: false, error: '请先粘贴 API Key' };
      if (key.length > 400) return { ok: false, error: 'API Key 太长（超过 400 字符），请确认粘贴的是 Key 本身' };
      var existing = pure.baseList(st);
      var pick = pure.pickId(chan.id, base, existing);
      if (!pick) return { ok: false, error: '自定义 API 数量已满（最多 16 个），请先到 AI 能力 → 模型接入 清理' };
      var list = existing.map(function(c){
        return { id: c.id, name: c.name, base_url: c.base_url, model: c.model, enabled: c.enabled, created_at: c.created_at };
      });
      var name = String(chan.name || model).slice(0, 40);
      var hit = -1;
      for (var i = 0; i < list.length; i++){ if (list[i].id === pick.id) hit = i; }
      if (hit >= 0){
        list[hit].name = name;
        list[hit].base_url = base;
        list[hit].model = model;
        list[hit].enabled = true;
        list[hit].api_key = key;
      } else {
        list.push({
          id: pick.id, name: name, base_url: base, model: model, enabled: true,
          created_at: Math.round(Number(now) || 0) / 1000, api_key: key
        });
      }
      if (list.length > 16) return { ok: false, error: '自定义 API 已达上限 16 个，请先到 AI 能力 → 模型接入 清理' };
      return { ok: true, id: pick.id, reuse: !!pick.reuse, list: list, channel: String(chan.key || '') };
    },

    /** 匿名兜底：仅当 enabled_online_providers 是明确列表且不含匿名 → 追加；null/未提供 = 已允许全部，无需写。 */
    buildAnonPrefs: function(st){
      var prefs = (st && st.prefs) || {};
      var en = prefs.enabled_online_providers;
      if (en === null || en === undefined || !Array.isArray(en)) return null;
      if (en.indexOf(ANON_ID) >= 0) return null;
      return { enabled_online_providers: en.concat([ANON_ID]) };
    },

    /** 测试/保存结果 → 展示分类（成功/失败一行 + 可展开详情；只取安全字段，绝不回显 Key）。 */
    classifyTest: function(j, chan){
      var c = chan || {};
      var isAnon = c.kind === 'anon';
      if (!j || typeof j !== 'object'){
        return { ok: false, line: (isAnon ? '❌ 匿名兜底启用失败：' : '❌ 测试未通过：') + '请求失败（无响应）', note: '', detail: '' };
      }
      var det = [];
      ['id', 'action', 'has_key', 'http_ok', 'http_status', 'models_count', 'reason', 'error', 'note'].forEach(function(k){
        if (j[k] !== undefined && j[k] !== null && j[k] !== '') det.push(k + '=' + String(j[k]));
      });
      if (Array.isArray(j.models_sample) && j.models_sample.length) det.push('models_sample=' + j.models_sample.slice(0, 5).join(','));
      var detail = det.join('\n');
      var note = String(j.note || j.error || '');
      if (j.ok === true){
        return { ok: true, line: String(c.okLine || '✅ 已接入，可去 AI 能力 / 控制台使用'), note: note, detail: detail };
      }
      var why = note || ('原因：' + String(j.reason || 'unknown'));
      if (why.length > 180) why = why.slice(0, 180) + '…';
      return { ok: false, line: (isAnon ? '❌ 匿名兜底启用失败：' : '❌ 测试未通过：') + why, note: '', detail: detail };
    },

    /** 顶部「当前已配置」一句话（不展示 Key/掩码）。 */
    configuredNames: function(st){
      var rows = [];
      ((st && st.custom_apis) || []).forEach(function(c){ rows.push(String(c.name || c.id || '自定义 API')); });
      return rows;
    }
  };

  /* ---------------- 运行时状态（绝不保存 Key） ---------------- */
  var S = { open: false, mode: '', chan: 'modelscope', step: 1, done: false, busy: false, res: null, webOpen: false };
  var errs = [];
  var ui = { root: null, built: false, lastFocus: null };
  var statusCache = { st: null, at: 0 };
  var auto = { phase: 'idle', tries: 0, nextAt: 0, inflight: false };
  var timer = null, mo = null, lastMoTick = 0;

  function err(m){ try{ errs.push(String(m)); if (errs.length > 30) errs.shift(); }catch(e){} }
  function byId(id){ try{ return document.getElementById(id); }catch(e){ return null; } }
  function qs(sel, r){ try{ return (r || ui.root || document).querySelector(sel); }catch(e){ return null; } }
  function qsa(sel, r){
    try{ return Array.prototype.slice.call((r || ui.root || document).querySelectorAll(sel)); }catch(e){ return []; }
  }
  function lsGet(){ try{ var v = localStorage.getItem(LS_KEY); return (v === null || v === '') ? null : String(v); }catch(e){ return null; } }
  function lsSet(v){ try{ localStorage.setItem(LS_KEY, String(v)); }catch(e){} }

  /* ---------------- 网络（只发同源相对路径 /api/... → 本机 8766；统一超时 + 不抛异常） ---------------- */
  function fetchJson(url, opt, ms){
    opt = opt || {};
    var ctrl = null;
    try{ if (typeof AbortController === 'function') ctrl = new AbortController(); }catch(e0){}
    if (ctrl) opt.signal = ctrl.signal;
    opt.cache = 'no-store';
    opt.credentials = 'same-origin';
    var timerTo = null;
    var p = fetch(url, opt).then(function(r){
      if (!r || !r.ok) throw new Error('HTTP ' + (r && r.status));
      return r.json();
    });
    var to = new Promise(function(res, rej){
      timerTo = setTimeout(function(){
        try{ if (ctrl) ctrl.abort(); }catch(e1){}
        rej(new Error('timeout'));
      }, ms || FETCH_TIMEOUT_MS);
    });
    return Promise.race([p, to]).then(function(j){
      clearTimeout(timerTo); return j;
    }, function(e){
      clearTimeout(timerTo);
      return { ok: false, error: ((e && e.message === 'timeout') ? '请求超时' : ('请求失败：' + (e && e.message || e))) };
    });
  }
  function getStatus(force){
    if (!force && statusCache.st && (Date.now() - statusCache.at) < 8000) return Promise.resolve(statusCache.st);
    return fetchJson('/api/ai_ability/status', { method: 'GET' }, STATUS_TIMEOUT_MS).then(function(j){
      if (j && j.ok !== false && typeof j === 'object'){ statusCache.st = j; statusCache.at = Date.now(); }
      return j;
    });
  }
  function postJson(url, body, ms){
    return fetchJson(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body || {}) }, ms || FETCH_TIMEOUT_MS);
  }

  /* ---------------- 弹层 HTML（一次性构建；无外链脚本/样式；链接新窗口打开） ---------------- */
  function formPane(chKey, linkText, keyPh, hint, btnLabel){
    var c = CHANNELS[chKey];
    return ''
      + '<section class="bmFra-pane' + (chKey === CHAN_ORDER[0] ? ' on' : '') + '" data-fra-pane="' + chKey + '" role="tabpanel" aria-label="' + esc(c.short) + '">'
      +   '<div class="bmFra-note">① 打开 <a href="' + esc(c.link) + '" target="_blank" rel="noopener noreferrer">' + esc(linkText) + '</a>（新窗口）领取免费 Key → ② 粘贴到下面 → ③ 点「' + esc(btnLabel) + '」。</div>'
      +   '<label class="bmFra-fld"><span>API Key</span><input type="password" autocomplete="off" autocapitalize="off" spellcheck="false" data-fra-in="key" placeholder="' + esc(keyPh) + '"></label>'
      +   '<label class="bmFra-fld"><span>模型名</span><input type="text" autocomplete="off" spellcheck="false" data-fra-in="model" value="' + esc(c.model) + '"></label>'
      +   '<label class="bmFra-fld"><span>Base URL</span><input type="text" autocomplete="off" spellcheck="false" data-fra-in="base" value="' + esc(c.base_url) + '"></label>'
      +   '<div class="bmFra-acts"><button type="button" class="bmFra-btn pri" data-fra="save" data-ch="' + chKey + '">' + esc(btnLabel) + '</button>'
      +     '<button type="button" class="bmFra-btn ghost" data-fra="clear" data-ch="' + chKey + '">清空 Key</button></div>'
      +   '<div class="bmFra-hint">' + hint + '</div>'
      + '</section>';
  }

  function htmlRoot(){
    var h = '';
    h += '<div class="bmFra-mask" data-fra="mask" aria-hidden="true"></div>';
    h += '<div class="bmFra-card" role="document" tabindex="-1" data-fra="card">';
    h += '<div class="bmFra-hd"><div class="bmFra-ttl" id="bmFraTitle">🔑 30 秒接入免费 AI（够日常听歌 / 找词 / 控制台用）</div>'
      + '<button type="button" class="bmFra-x" data-fra="x" title="关闭（Esc）" aria-label="关闭">×</button></div>';
    h += '<div class="bmFra-steps" aria-label="两步">'
      + '<div class="bmFra-step on" data-fra-step="1"><i>1</i><span>选一个免费通道</span></div>'
      + '<div class="bmFra-step" data-fra-step="2"><i>2</i><span>粘贴 Key / 一键匿名 → 测试连接 → 完成</span></div>'
      + '</div>';
    h += '<div class="bmFra-cur" id="bmFraCur" hidden></div>';
    h += '<div class="bmFra-grid" role="tablist" aria-label="免费通道（3 个）">'
      + '<button type="button" class="bmFra-ch on" role="tab" aria-selected="true" data-fra-ch="modelscope">'
      +   '<span class="bmFra-ch-t">魔搭 ModelScope <b class="bmFra-badge">推荐</b></span>'
      +   '<span class="bmFra-ch-s">每日登录领 200 魔粒 · 用访问令牌当 Key</span>'
      + '</button>'
      + '<button type="button" class="bmFra-ch" role="tab" aria-selected="false" data-fra-ch="siliconflow">'
      +   '<span class="bmFra-ch-t">硅基流动 SiliconFlow</span>'
      +   '<span class="bmFra-ch-s">定价页标「免费」的模型 0 元 · 需实名认证</span>'
      + '</button>'
      + '<button type="button" class="bmFra-ch" role="tab" aria-selected="false" data-fra-ch="anon">'
      +   '<span class="bmFra-ch-t">匿名免费（Pollinations）<b class="bmFra-badge g">免注册</b></span>'
      +   '<span class="bmFra-ch-s">一键启用内置兜底 · 每网络约 45 秒 1 次，仅兜底</span>'
      + '</button>'
      + '</div>';
    h += '<div class="bmFra-body">';
    h += formPane('modelscope', '魔搭 · 访问令牌（Access Token）', '粘贴访问令牌（只发给本机 8766）',
      '模型名以平台控制台 / 令牌页为准（可改）；每日登录领 200 魔粒（绑阿里云 +50），按次扣 0.5–2 魔粒；需注册 + 邮箱 + 绑实名阿里云。',
      '保存并测试');
    h += formPane('siliconflow', '硅基流动 · API 密钥', '粘贴 API Key（只发给本机 8766）',
      '模型名以定价页标「免费」的清单为准（可改）；需注册 + 实名认证；免费模型清单会变，若失效换清单里的免费模型名即可。',
      '保存并测试');
    h += '<section class="bmFra-pane" data-fra-pane="anon" role="tabpanel" aria-label="匿名免费 Pollinations">'
      +   '<div class="bmFra-note">不想注册？一键启用<b>内置匿名兜底</b>（Pollinations，免 Key、免注册）：只用作最后兜底，<b>同一网络约 45 秒只能 1 次</b>，高峰可能限流/排队（返回 402 FREE_LIMIT 时等 45 秒再试）。</div>'
      +   '<div class="bmFra-note">不会改动你已保存的自定义 API；只是确保「在线大模型」里的「Pollinations 匿名文本（免 Key 兜底）」启用，再调用后端测试一次（只读，不发起对话）。</div>'
      +   '<div class="bmFra-acts"><button type="button" class="bmFra-btn pri" data-fra="anon">使用匿名兜底（一键启用并测试）</button></div>'
      +   '<div class="bmFra-hint">适合偶尔 / 短任务；批量找词请用上面的免费 Key 通道（更稳、更快）。</div>'
      + '</section>';
    h += '</div>';
    h += '<div class="bmFra-res" id="bmFraRes" role="status" aria-live="polite"></div>';
    h += '<div class="bmFra-donebar" id="bmFraDoneBar" hidden><button type="button" class="bmFra-btn ok" data-fra="done">完成</button>'
      + '<span class="bmFra-hint">已接入；可在 AI 能力 / AI 控制台直接使用，以后可在 设置 → 🧠 AI 能力 → 模型接入 修改。</span></div>';
    h += '<div class="bmFra-web">'
      + '<button type="button" class="bmFra-webtn" data-fra="webtoggle" aria-expanded="false">▸ 免费网页端（进阶 / 不稳定）：千问网页版（已实装，可登录接入）—— 点开看操作引导</button>'
      + '<div class="bmFra-webpanel" id="bmFraWebPanel" hidden>'
      +   '<div><b>现状：</b>千问网页端桥已实装：到「设置 → 🧠 AI 能力 → 模型接入」最上面的「🌐 千问网页端」卡片点「打开登录窗口」，用你自己的账号登录后会自动接入（custom_qianwen_web / qwen-web）；下面是操作要点。</div>'
      +   '<ol>'
      +     '<li><b>千问（qianwen.com）</b>：实测唯一「未登录也能答一次」的站点，但第 2 次就会弹滑块验证；建议在专用窗口登录一次后再用。</li>'
      +     '<li><b>DeepSeek / Kimi / 豆包 / 元宝</b>：未登录发消息都会弹登录墙，必须先用自己的账号登录一次。</li>'
      +     '<li><b>验证码 / 重新登录</b>：会话过期或触发风控时，需你在专用窗口里手动完成滑块 / 登录，程序不会绕过。</li>'
      +     '<li><b>接入信息（登录后自动写入）</b>：Base URL <code>http://127.0.0.1:18300/v1</code> · 模型名 <code>qwen-web</code> · API Key 占位 <code>local-web</code> · provider <code>custom_qianwen_web</code>。</li>'
      +   '</ol>'
      +   '<div class="bmFra-warn">⚠️ 风险：网页端自动化可能违反各站点用户协议，存在验证码、限流、封号、页面改版后失效、回答慢 / 不可控等风险，不能保证长期可用；只建议当低优先级备用，日常请用上面 3 个免费 API / 匿名通道。</div>'
      +   '<div class="bmFra-acts"><button type="button" class="bmFra-btn ghost" data-fra="webok">我知道了，先不用</button></div>'
      + '</div>'
      + '</div>';
    h += '<div class="bmFra-ft">'
      + '<span class="bmFra-ft-note">不配置也能用（部分功能走规则 / 匿名兜底）；以后可在 设置 → 🧠 AI 能力 → 模型接入 修改。</span>'
      + '<span class="bmFra-ft-btns"><button type="button" class="bmFra-btn ghost" data-fra="later" title="先关掉；本浏览器之后不再自动弹出（仍可在 设置 → AI 能力 顶部手动打开）">稍后</button>'
      + '<button type="button" class="bmFra-btn ghost" data-fra="never" title="本浏览器不再自动弹出（仍可在 设置 → AI 能力 顶部手动打开）">不再提示</button></span>'
      + '</div>';
    h += '</div>';
    return h;
  }

  function htmlEntry(){
    return '<div class="bmFra-entry" id="bmFraEntry">'
      + '<button type="button" class="bmFra-entry-btn" data-bm-fra-open="1" title="30 秒接入免费 AI：魔搭 / 硅基流动 / 匿名兜底">🔑 免费 AI 一键接入向导</button>'
      + '<span class="bmFra-entry-sub">选一个免费通道（魔搭 / 硅基流动 / 匿名兜底），粘贴 Key 或一键匿名即可；日常听歌 / 找词 / 控制台的额度用不完。</span>'
      + '</div>';
  }

  /* ---------------- 渲染同步（全部 null 安全：DOM 未解析/被移除时不抛错） ---------------- */
  function ensureRoot(){
    if (ui.root && ui.built) return ui.root;
    if (typeof document === 'undefined' || !document.createElement) return null;
    var old = byId('bmFraRoot');
    if (old && old.parentNode && old.parentNode.removeChild){ try{ old.parentNode.removeChild(old); }catch(e0){} }
    var div = document.createElement('div');
    div.id = 'bmFraRoot';
    div.className = 'bmFra';
    div.hidden = true;
    div.setAttribute('role', 'dialog');
    div.setAttribute('aria-modal', 'true');
    div.setAttribute('aria-labelledby', 'bmFraTitle');
    div.innerHTML = htmlRoot();
    var host = document.body || document.documentElement;
    if (host && host.appendChild) host.appendChild(div);
    ui.root = div; ui.built = true;
    return div;
  }

  function renderCur(){
    var el = byId('bmFraCur'); if (!el) return;
    var names = pure.configuredNames(statusCache.st);
    if (names.length){
      el.hidden = false;
      el.textContent = '当前已配置：' + names.slice(0, 4).join('、') + (names.length > 4 ? (' 等 ' + names.length + ' 个') : '') + '（已有配置不会被覆盖；可在下方继续添加其它通道）';
    } else {
      el.hidden = true; el.textContent = '';
    }
  }

  function syncSteps(){
    var r = ui.root; if (!r) return;
    function apply(el, n, on, done){
      if (!el) return;
      if (el.classList){ el.classList.toggle('on', !!on); el.classList.toggle('done', !!done); }
      var i = qs('i', el); if (i) i.textContent = done ? '✓' : String(n);
    }
    apply(qs('[data-fra-step="1"]', r), 1, true, !!S.done);
    apply(qs('[data-fra-step="2"]', r), 2, S.step >= 2 || !!S.done, !!S.done);
  }

  function syncChans(){
    var r = ui.root; if (!r) return;
    qsa('[data-fra-ch]', r).forEach(function(b){
      var on = b.getAttribute('data-fra-ch') === S.chan;
      if (b.classList) b.classList.toggle('on', on);
      b.setAttribute('aria-selected', on ? 'true' : 'false');
    });
    qsa('[data-fra-pane]', r).forEach(function(p){
      var on = p.getAttribute('data-fra-pane') === S.chan;
      if (p.classList) p.classList.toggle('on', on);
      p.hidden = !on;
    });
  }

  function clearRes(){
    S.res = null;
    var el = byId('bmFraRes'); if (!el) return;
    el.className = 'bmFra-res';
    el.innerHTML = '';
  }

  function setRes(kind, line, note, detail){
    S.res = { kind: kind || 'wait', line: String(line || ''), note: String(note || ''), detail: String(detail || '') };
    var el = byId('bmFraRes'); if (!el) return;
    el.className = 'bmFra-res show ' + (kind || 'wait');
    el.innerHTML = '<div class="bmFra-res-l">' + esc(S.res.line) + '</div>'
      + (S.res.note ? ('<div class="bmFra-res-n">' + esc(S.res.note) + '</div>') : '')
      + (S.res.detail ? ('<details class="bmFra-det"><summary>详情</summary><pre>' + esc(S.res.detail) + '</pre></details>') : '');
  }

  function syncDone(){
    var bar = byId('bmFraDoneBar'); if (!bar) return;
    bar.hidden = !S.done;
  }

  function clearDone(){
    if (!S.done) return;
    S.done = false; syncSteps(); syncDone();
  }

  function setBusy(b){
    S.busy = !!b;
    var r = ui.root; if (!r) return;
    qsa('[data-fra="save"],[data-fra="anon"],[data-fra="done"],[data-fra="clear"],[data-fra="later"],[data-fra="never"]', r).forEach(function(x){
      if (x) x.disabled = !!b;
    });
  }

  function clearKeys(){
    qsa('input[type="password"], [data-fra-in="key"]', ui.root).forEach(function(el){ if (el) el.value = ''; });
  }

  function toggleWeb(force){
    S.webOpen = (force === undefined || force === null) ? !S.webOpen : !!force;
    var p = byId('bmFraWebPanel'); if (p) p.hidden = !S.webOpen;
    var b = ui.root ? qs('[data-fra="webtoggle"]', ui.root) : null;
    if (b){
      b.setAttribute('aria-expanded', S.webOpen ? 'true' : 'false');
      b.textContent = (S.webOpen ? '▾ ' : '▸ ') + '免费网页端（进阶 / 不稳定）：千问网页版等 —— 点开看操作引导';
    }
  }

  function refreshPanels(){
    try{ if (window.__bmAiPanelV2 && typeof window.__bmAiPanelV2.refresh === 'function') window.__bmAiPanelV2.refresh(true); }catch(e){}
  }

  /* ---------------- 打开 / 关闭 ---------------- */
  function openModal(mode){
    if (ui.root && !ui.root.parentNode){ ui.root = null; ui.built = false; }   // 根节点被外部移除时重建
    var r = ensureRoot(); if (!r) return false;
    S.open = true;
    S.mode = String(mode || 'manual');
    S.done = false; S.busy = false; S.step = 1; S.webOpen = false;
    try{ ui.lastFocus = (typeof document !== 'undefined') ? (document.activeElement || null) : null; }catch(e0){}
    r.hidden = false;
    clearRes(); clearKeys(); toggleWeb(false); renderCur();
    syncChans(); syncSteps(); syncDone();
    try{
      var tgt = qs('[data-fra-pane].on [data-fra-in="key"]', r) || qs('[data-fra="card"]', r);
      if (tgt && tgt.focus) tgt.focus();
    }catch(e1){}
    getStatus(false).then(function(st){ if (st && st.ok !== false) renderCur(); });
    return true;
  }

  function closeModal(reason){
    reason = String(reason || 'x');
    if (reason === 'later') lsSet('later');
    else if (reason === 'never') lsSet('never');
    else if (reason === 'done') lsSet('done');
    S.open = false; S.busy = false;
    var r = ui.root || byId('bmFraRoot');
    if (r) r.hidden = true;
    clearKeys();
    try{
      if (document.activeElement && document.activeElement.blur && r && r.contains && r.contains(document.activeElement)) document.activeElement.blur();
    }catch(e0){}
    try{ if (ui.lastFocus && ui.lastFocus.focus) ui.lastFocus.focus(); }catch(e1){}
    return lsGet();
  }

  function selectChan(k){
    if (!CHANNELS[k]) return;
    if (S.busy) return;
    if (S.chan !== k && S.done){ S.done = false; syncDone(); }
    S.chan = k; S.step = 2;
    if (S.res && S.res.kind !== 'ok') clearRes();
    syncChans(); syncSteps();
    try{
      var inp = qs('[data-fra-pane="' + k + '"] [data-fra-in="key"]', ui.root);
      if (inp && inp.focus) inp.focus();
    }catch(e){}
  }

  function readForm(ch){
    function v(name){
      var el = qs('[data-fra-pane="' + ch + '"] [data-fra-in="' + name + '"]', ui.root);
      return (el && typeof el.value === 'string') ? el.value : '';
    }
    return { key: v('key'), model: v('model'), base: v('base') };
  }
  function clearKeyInput(ch){
    var el = qs('[data-fra-pane="' + ch + '"] [data-fra-in="key"]', ui.root);
    if (el) el.value = '';
  }

  /* ---------------- 流程 A：免费 API（保存 custom_apis → 测试连接 → 成功写 LS） ---------------- */
  function flowSave(chKey, vals){
    var chan = CHANNELS[chKey];
    if (!chan || chan.kind !== 'custom') return Promise.resolve({ ok: false, error: 'bad_channel' });
    if (S.busy) return Promise.resolve({ ok: false, error: 'busy' });
    vals = vals || {};
    S.busy = true; S.chan = chKey; S.step = 2;
    setBusy(true); syncChans(); syncSteps(); S.done = false; syncDone();
    setRes('wait', '① 正在保存到本机…');
    return getStatus(false).then(function(st){
      if (!st || st.ok === false){
        setBusy(false);
        var e = (st && st.error) || '读取 AI 能力状态失败（后端未就绪？）';
        setRes('bad', '❌ 保存失败：' + e, 'Key 未被发送。请确认软件服务已启动后重试。');
        return { ok: false, error: e };
      }
      var built = pure.buildSaveList(st, chan, vals, Date.now());
      if (!built.ok){
        setBusy(false);
        setRes('bad', '❌ ' + built.error, '未发送任何数据。');
        return { ok: false, error: built.error };
      }
      // 注意：built.list 是整表（旧项不带 api_key → 后端按 id 保留原 Key；新项/更新项带本次粘贴的 Key）
      return postJson('/api/ai_ability/prefs', { custom_apis: built.list }).then(function(j){
        if (!j || j.ok === false){
          setBusy(false);
          var e2 = (j && (j.error || j.note)) || '无响应';
          setRes('bad', '❌ 保存失败：' + e2, 'Key 未生效；请检查本机服务后重试。');
          return { ok: false, error: e2 };
        }
        // 保存成功 → 缓存作废并在后台刷新（不阻塞测试）；再调后端只读测试
        statusCache.st = null; statusCache.at = 0;
        try{ getStatus(true).then(function(s){ if (s && s.ok !== false) renderCur(); }); }catch(eS){}
        setRes('wait', '② 已保存，正在测试连接（只读 GET /models，不消耗 token）…');
        return postJson('/api/ai_ability/model_action', { id: built.id, action: 'test' }, TEST_TIMEOUT_MS).then(function(t){
          setBusy(false);
          var c = pure.classifyTest(t, chan);
          if (c.ok){
            S.done = true; S.step = 2; syncSteps(); syncDone(); lsSet('done');
            setRes('ok', c.line, c.note, c.detail);
            renderCur(); refreshPanels();
          } else {
            syncDone();
            setRes('bad', c.line, 'Key 已保存到本机（' + built.id + '），但测试未通过。可修正后重试，或换一个通道；以后可在 设置 → 🧠 AI 能力 → 模型接入 修改 / 删除。', c.detail);
          }
          return { ok: !!c.ok, id: built.id, line: c.line, test: t };
        });
      });
    });
  }

  /* ---------------- 流程 B：匿名兜底（确保内置 online_pollinations_anon 启用 → 测试一次 → 成功写 LS） ---------------- */
  function flowAnon(){
    if (S.busy) return Promise.resolve({ ok: false, error: 'busy' });
    S.busy = true; S.chan = 'anon'; S.step = 2;
    setBusy(true); syncChans(); syncSteps(); S.done = false; syncDone();
    setRes('wait', '正在启用内置匿名兜底（Pollinations）…');
    return getStatus(false).then(function(st){
      if (!st || st.ok === false){
        setBusy(false);
        var e = (st && st.error) || '读取 AI 能力状态失败（后端未就绪？）';
        setRes('bad', '❌ 匿名兜底启用失败：' + e, '');
        return { ok: false, error: e };
      }
      var patch = pure.buildAnonPrefs(st);
      var step = patch ? postJson('/api/ai_ability/prefs', patch) : Promise.resolve({ ok: true, skipped: true });
      return step.then(function(pj){
        if (!pj || pj.ok === false){
          setBusy(false);
          var e2 = (pj && (pj.error || pj.note)) || '无响应';
          setRes('bad', '❌ 匿名兜底启用失败：' + e2, '');
          return { ok: false, error: e2 };
        }
        statusCache.st = null; statusCache.at = 0;
        try{ getStatus(true).then(function(s){ if (s && s.ok !== false) renderCur(); }); }catch(eS){}
        setRes('wait', '已启用，正在测试匿名兜底（只读检查，不发起对话）…');
        return postJson('/api/ai_ability/model_action', { id: ANON_ID, action: 'test' }, TEST_TIMEOUT_MS).then(function(t){
          setBusy(false);
          var c = pure.classifyTest(t, CHANNELS.anon);
          if (c.ok){
            S.done = true; S.step = 2; syncSteps(); syncDone(); lsSet('done');
            setRes('ok', c.line, '免 Key 匿名公共接口：不做在线探测；同一网络约 45 秒 1 次，仅作兜底。', c.detail);
            refreshPanels();
          } else {
            syncDone();
            setRes('bad', c.line, '匿名兜底是内置能力；若后端桥接未就绪可稍后重试，或改用上面的免费 Key 通道（更稳）。', c.detail);
          }
          return { ok: !!c.ok, id: ANON_ID, line: c.line, test: t };
        });
      });
    });
  }

  /* ---------------- 常驻入口：设置 → AI 能力 顶部 一行按钮；AI 控制台空状态引导卡 链接 ---------------- */
  function ensureEntry(){
    var root = byId('bmS2Root'); if (!root || !root.querySelector) return;
    var pane = root.querySelector('[data-bm-s2-pane="ai"]'); if (!pane || !pane.querySelector) return;
    if (pane.querySelector('#bmFraEntry')) return;
    var st = pane.querySelector('.bmS2-subtabs');
    try{
      if (st && st.insertAdjacentHTML) st.insertAdjacentHTML('afterend', htmlEntry());
      else if (pane.insertAdjacentHTML) pane.insertAdjacentHTML('afterbegin', htmlEntry());
    }catch(e){ err('entry:' + (e && e.message || e)); }
  }

  function ensureConsoleLink(){
    var g = byId('bmAsstGuide'); if (!g || !g.querySelector) return;
    var hd = g.querySelector('.bm-asst-guide-h'); if (!hd) return;
    if (hd.querySelector('[data-bm-fra-open]')) return;
    var b = null;
    try{
      b = document.createElement('button');
      b.type = 'button';
      b.className = 'bm-asst-btn sm bmFra-asstlink';
      b.setAttribute('data-bm-fra-open', '1');
      b.setAttribute('title', '首次使用？30 秒接入一个免费 AI（魔搭 / 硅基流动 / 匿名兜底）');
      b.textContent = '🔑 接入免费 AI';
    }catch(e){ return; }
    try{
      var anchor = g.querySelector('#bmAsstGuideOk');
      if (anchor && anchor.parentNode === hd && hd.insertBefore) hd.insertBefore(b, anchor);
      else if (hd.appendChild) hd.appendChild(b);
    }catch(e2){ err('asst:' + (e2 && e2.message || e2)); }
  }

  /* ---------------- 首次启动自动触发（延迟 + 以后台 status 为准 + 失败重试） ---------------- */
  function maybeAuto(){
    if (auto.phase === 'done' || auto.inflight) return;
    if (S.open){ auto.phase = 'done'; return; }        // 已手动打开 → 不再自动弹
    if (lsGet() !== null){ auto.phase = 'done'; return; }
    var now = Date.now();
    if (now < auto.nextAt) return;
    if (auto.phase === 'idle'){ auto.phase = 'armed'; auto.nextAt = now + AUTO_DELAY_MS; return; }
    if (auto.tries >= 4){ auto.phase = 'done'; return; }
    auto.inflight = true;
    getStatus(true).then(function(st){
      auto.inflight = false;
      if (auto.phase === 'done') return;
      if (!st || st.ok === false){
        auto.tries++;
        auto.nextAt = Date.now() + 12000;             // 后端可能还在启动：12s 后再试（最多 4 次）
        if (auto.tries >= 4) auto.phase = 'done';
        return;
      }
      var d = pure.diagnoseStatus(st);
      auto.phase = 'done';
      if (lsGet() !== null || S.open) return;
      if (d.show) openModal('auto');
    });
  }

  /* ---------------- 事件委托 ---------------- */
  function onClick(e){
    var t = e && e.target; if (!t || !t.closest) return;
    var b;
    try{
      if ((b = t.closest('[data-bm-fra-open]'))){
        try{ e.preventDefault(); }catch(e0){}
        if (!S.open) openModal('manual');
        return;
      }
      var r = ui.root;
      if (!S.open || !r || !r.contains || !r.contains(t)) return;
      if ((b = t.closest('[data-fra-ch]'))){ e.preventDefault(); selectChan(b.getAttribute('data-fra-ch')); return; }
      if ((b = t.closest('[data-fra="mask"]'))){ e.preventDefault(); closeModal('mask'); return; }
      if ((b = t.closest('[data-fra="x"]'))){ e.preventDefault(); closeModal('x'); return; }
      if ((b = t.closest('[data-fra="later"]'))){ e.preventDefault(); closeModal('later'); return; }
      if ((b = t.closest('[data-fra="never"]'))){ e.preventDefault(); closeModal('never'); return; }
      if ((b = t.closest('[data-fra="done"]'))){ e.preventDefault(); closeModal('done'); return; }
      if ((b = t.closest('[data-fra="save"]'))){
        e.preventDefault();
        var ch = b.getAttribute('data-ch') || S.chan;
        var vals = readForm(ch);
        clearKeyInput(ch);                                // 读取后立刻清空输入框（Key 不留在页面）
        clearDone();
        flowSave(ch, vals);
        return;
      }
      if ((b = t.closest('[data-fra="anon"]'))){ e.preventDefault(); clearDone(); flowAnon(); return; }
      if ((b = t.closest('[data-fra="clear"]'))){ e.preventDefault(); clearKeyInput(b.getAttribute('data-ch') || S.chan); clearRes(); return; }
      if ((b = t.closest('[data-fra="webtoggle"]'))){ e.preventDefault(); toggleWeb(); return; }
      if ((b = t.closest('[data-fra="webok"]'))){
        e.preventDefault(); toggleWeb(false);
        clearRes();
        setRes('wait', '好的，先不用网页端；选上面任意一个免费通道即可（推荐魔搭 ModelScope）。');
        return;
      }
    }catch(ex){ err('click:' + (ex && ex.message || ex)); }
  }

  function onKey(e){
    if (!S.open || !e) return;
    var k = e.key;
    if (k === 'Escape' || k === 'Esc' || e.keyCode === 27){
      try{ e.preventDefault(); e.stopPropagation(); }catch(e0){}
      closeModal('esc');
    }
  }

  /* ---------------- 主循环 / 启动 ---------------- */
  function tick(){
    try{ ensureEntry(); }catch(e0){ err('tickE:' + (e0 && e0.message || e0)); }
    try{ ensureConsoleLink(); }catch(e1){ err('tickC:' + (e1 && e1.message || e1)); }
    try{ maybeAuto(); }catch(e2){ err('tickA:' + (e2 && e2.message || e2)); }
  }

  function boot(){
    if (typeof document === 'undefined' || !document.addEventListener) return;
    try{ ensureRoot(); }catch(e0){ err('root:' + (e0 && e0.message || e0)); }
    document.addEventListener('click', onClick, false);
    document.addEventListener('keydown', onKey, true);
    try{
      if (typeof MutationObserver === 'function' && document.body){
        mo = new MutationObserver(function(){
          var now = Date.now();
          if (now - lastMoTick < 250) return;             // 节流：播放时 DOM 变动频繁
          lastMoTick = now;
          try{ tick(); }catch(e){ }
        });
        mo.observe(document.body, { childList: true, subtree: true });
      }
    }catch(e1){}
    if (!timer && typeof setInterval === 'function') timer = setInterval(tick, 900);
    try{ tick(); }catch(e2){ err('boot:' + (e2 && e2.message || e2)); }
  }
  boot();

  /* ---------------- 对外接口（含离线测试入口） ---------------- */
  window.__bmFirstRunAi = {
    ver: VER,
    lsKey: LS_KEY,
    channels: CHANNELS,
    pure: pure,
    open: function(mode){ return openModal(mode || 'manual'); },
    close: closeModal,
    select: selectChan,
    save: flowSave,
    useAnon: flowAnon,
    toggleWeb: toggleWeb,
    tick: tick,
    state: function(){
      var hasEntry = false;
      try{
        var p = document.querySelector('#bmS2Root [data-bm-s2-pane="ai"]');
        hasEntry = !!(p && p.querySelector('#bmFraEntry'));
      }catch(e0){}
      return {
        ver: VER, open: !!S.open, mode: S.mode, chan: S.chan, step: S.step, done: !!S.done, busy: !!S.busy,
        res: S.res, webOpen: !!S.webOpen, ls: lsGet(),
        auto: { phase: auto.phase, tries: auto.tries, nextAt: auto.nextAt, inflight: !!auto.inflight },
        hasRoot: !!(ui.root && ui.root.id === 'bmFraRoot'), hasEntry: hasEntry,
        errors: errs.slice(-10)
      };
    },
    nextAutoAt: function(){ return auto.nextAt; },
    _autoKick: function(){ auto.phase = 'idle'; auto.tries = 0; auto.nextAt = 0; auto.inflight = false; maybeAuto(); return auto.nextAt; },
    _setStatus: function(st){ statusCache.st = st || null; statusCache.at = Date.now(); },
    _resetAuto: function(){ auto.phase = 'idle'; auto.tries = 0; auto.nextAt = 0; auto.inflight = false; }
  };
})();
