# -*- coding: utf-8 -*-
"""assistant_console_mvp.py —— 语音/聊天控制台 MVP 后端候选模块（W37 方向 5，候选性质，不接生产）。

定位
----
本模块是独立单文件候选实现（仅用标准库），**不 import 任何播放器模块**，不发起任何网络请求，
不读写磁盘，不修改 ``bili_music/app.py`` / ``player.html``。它只实现「只读工具白名单 + 规则版意图识别 +
二级确认闸门 + 内存审计」这一段纯逻辑，供主代理审计后决定是否挂到生产 ``app.py``。

能力边界（铁律）
----------------
1. 白名单**只**包含 ``能力清单.json``（W32，78 项）里 ``danger == "read"`` 的 29 个工具，已内联为
   常量 :data:`READONLY_TOOLS`（不运行时读 json 文件）。其余 40 个 ``write`` + 9 个 ``destructive``
   （含 ``batch == 9`` 全部 9 项）永不进入分派，消息里出现其名字一律返回
   ``{ok: False, error: "tool_not_allowlisted"}``。
2. 参数也做白名单：只接受该工具在能力清单里声明的参数名；``force/pipe/align/linewise/interrupt/
   replace/all/enforce_lru/undo`` 等危险参数名即使被声明（如 ``settings.hw_info`` 的 ``force``）
   也直接拒绝为 ``param_forbidden``，杜绝 ``GET /api/lyrics/<key>?force=1`` 这类绕过。
3. 本模块**绝不自行发 HTTP**：真正的执行只能来自调用方注入的 ``executor(tool_name, params) -> dict``
   回调；默认 ``None`` 时返回 ``executor_not_configured``。
4. 任何未预期异常都被包成 ``{ok: False, error: "internal_error: <异常类型>"}``，不向调用方抛 traceback。

协议（与 W32 ``console_design.md`` §2/§3 对齐，MVP 最小子集）
-------------------------------------------------------------
- ``handle_chat(body, executor=None) -> dict`` 对应 ``POST /api/assistant/chat``
- ``handle_confirm(token, allow, digest=None) -> dict`` 对应 ``POST /api/assistant/confirm``
- ``get_audit(limit=50) -> list`` 审计日志只读副本（内存，最多保留 ``MAX_AUDIT`` 条）
- ``route(method, path, body) -> dict`` 极薄分发器，便于未来直接挂路由

请求体 ``body``::

    {
      "session_id": "sess_...",          # 可选；出现则必须是 str 且 <= 128 字符
      "message": "看一下 library.get",   # 必填；非空字符串，去空白后 <= 2000 字符
      "params": {"key": "BV..."},        # 可选；dict，仅允许命中工具声明的参数名
      "mode": "auto",                    # 可选；auto | readonly | confirm_only
      "voice": false,                    # 忽略（语音只做输入，文本进同一管线）
      "context": {}                      # 忽略（MVP 不消费）
    }

意图识别（规则版，MVP 明确不含模型）
------------------------------------
- 消息中**精确包含**白名单工具名（区分大小写，最长匹配优先，如 ``monitor.logs`` 不会被误判成
  ``monitor.log``）即命中；多个命中时按出现位置取第一个作为主工具，只执行这一个（其余只记入
  ``matched_tools``），避免单请求多写的歧义。
- 消息中出现任一非白名单工具名（含 ``_dbgproc`` 后门）→ 直接拒绝 ``tool_not_allowlisted``；
  白名单与非白名单同时出现时**拒绝优先**。
- 未命中任何工具名 → ``{ok: True, reply: "暂未理解，可用的只读工具有：…(前 10 个)"}``。

二级确认闸门
------------
``need_confirm = tool["need_confirm"] or (body["mode"] == "confirm_only")``。
当前 29 个只读工具 ``need_confirm`` 全为 ``False``（能力清单事实），因此实际触发确认的路径是
``mode="confirm_only"``（协议 §2.1「只出计划不执行」）；工具级标志保留给未来可能纳入的写工具。
- 待确认时 ``handle_chat`` **不调用 executor**，返回 ``need_confirm=True`` + 一次性 ``confirm_token``
  （``secrets.token_urlsafe(18)``，TTL ``CONFIRM_TTL_SEC=120`` 秒，单次使用，最多同时挂 ``MAX_PENDING`` 条）；
- 之后必须调用 ``handle_confirm(token, allow)``：
  - ``allow=False`` → 丢弃，不执行，审计记 ``confirm_rejected``；
  - ``allow=True`` → 用登记时绑定的 executor 执行（参数与摘要绑定，可传 ``digest`` 校验防篡改）；
  - token 不存在 / 已用过 / 已过期 / 摘要不符 → 分别返回 ``confirm_token_invalid`` /
    ``confirm_token_expired`` / ``confirm_digest_mismatch``，均不执行。

响应外形（简化自 W32 §2.2）::

    {
      "ok": true,
      "reply": "…",
      "tool_calls": [{"id","name","layer","method","path","args","danger","need_confirm",
                      "status","result"}],
      "pending_confirmation": null | {"confirm_token","tool_call_id","tool","params_digest",
                                      "expires_in","summary"},
      "audit_id": "op_…"
    }

顶层 ``ok`` 语义：请求被正确受理并得到结论（含「未命中」「待确认」「已拒绝白名单外」的显式错误码）
时为 ``True``；命中白名单工具但 executor 缺失/异常/返回失败时为 ``False``，且 ``error`` 取
``executor_not_configured`` / ``internal_error: <类型>`` / 执行器返回的 ``error`` 字符串，同时仍附
``tool_calls`` 便于前端展示。

未来挂接点（留给主代理）
------------------------
- ``app.py`` 的 ``do_POST`` / ``do_GET`` 分支处（生产文件，本模块不动）新增::

      POST /api/assistant/chat     -> assistant_console_mvp.route("POST", "/api/assistant/chat", body)
      POST /api/assistant/confirm  -> assistant_console_mvp.route("POST", "/api/assistant/confirm", body)
      GET  /api/assistant/audit    -> assistant_console_mvp.route("GET", "/api/assistant/audit", {"limit": n})

  其中 ``executor`` 需由 ``app.py`` 侧注入一个真实执行器（例如按 :data:`READONLY_TOOLS` 的
  ``method``/``path`` 在白名单内调用同源只读接口，联网类 ``library.search_*``/``pages``/
  ``resolve_link``/``qualities``/``fav_folders``/``karaoke.find_accomp`` 需 8–12s 超时且不重试刷量）。
- **鉴权待补（必须由主代理在接入层补齐）**：本模块刻意不解析 HTTP，因此无法自行做
  ``Origin`` / ``Referer`` 同源校验、CSRF token 校验、仅监听 ``127.0.0.1``（不随 ``#srvLan`` 暴露）；
  ``/api/assistant/*`` 路由挂接时必须在 ``app.py`` 层先校验 ``Origin`` 为同源、要求自定义头或
  CSRF token，并拒绝来自局域网地址的请求。未做这一步前不得暴露该路由。
- 审计落盘（``assistant_ops.jsonl`` / ``POST /api/monitor/op``）与撤销（``POST /api/assistant/undo``）
  不在本候选范围；本模块只做内存审计 :func:`get_audit`。
- 待确认记录当前为进程内内存态（多进程/重启即失效）；生产接入需决定是否持久化。

版本：W37-console-mvp-0.1（2026-12-26）
"""

from __future__ import annotations

import copy
import hashlib
import json
import secrets
import threading
import time

__all__ = [
    "MODULE_VERSION",
    "READONLY_TOOLS",
    "WHITELIST_TOOL_NAMES",
    "FORBIDDEN_TOOL_NAMES",
    "FORBIDDEN_PARAM_NAMES",
    "MAX_MESSAGE_LEN",
    "SESSION_ID_MAX_LEN",
    "MAX_PARAMS_KEYS",
    "CONFIRM_TTL_SEC",
    "MAX_PENDING",
    "MAX_AUDIT",
    "handle_chat",
    "handle_confirm",
    "get_audit",
    "route",
    "allowed_tool_names",
    "get_tool",
    "reset_state",
]

MODULE_VERSION = "W37-console-mvp-0.1"
SCHEMA_SOURCE = "wave32_out/console_agent/能力清单.json（version 0.1-draft, 2026-12-26, tool_count=78）"

# ---------------------------------------------------------------- 白名单常量（内联自 能力清单.json）
# 仅 danger == "read" 的 29 项；字段：name / method / path / layer / category / params(声明参数名) /
# need_confirm。能力清单 78 项中 read 29、write 40、destructive 9；batch=9 的 9 项全部为 destructive，
# 因此天然不在本表内。
READONLY_TOOLS = (
    {"name": "library.get", "method": "GET", "path": "/api/library", "layer": "backend", "category": "library", "params": (), "need_confirm": False},
    {"name": "library.search_online", "method": "GET", "path": "/api/search/online", "layer": "backend", "category": "library", "params": ("q", "page"), "need_confirm": False},
    {"name": "library.search_videos", "method": "GET", "path": "/api/search/videos", "layer": "backend", "category": "library", "params": ("q", "pages"), "need_confirm": False},
    {"name": "library.pages", "method": "GET", "path": "/api/pages", "layer": "backend", "category": "library", "params": ("bvid",), "need_confirm": False},
    {"name": "library.resolve_link", "method": "GET", "path": "/api/resolve_link", "layer": "backend", "category": "library", "params": ("url",), "need_confirm": False},
    {"name": "library.qualities", "method": "GET", "path": "/api/qualities/<key>", "layer": "backend", "category": "library", "params": ("key",), "need_confirm": False},
    {"name": "library.fav_folders", "method": "GET", "path": "/api/fav/folders", "layer": "backend", "category": "library", "params": ("key",), "need_confirm": False},
    {"name": "playlist.local_list", "method": "GET", "path": "/api/local_playlists", "layer": "backend", "category": "playlist", "params": (), "need_confirm": False},
    {"name": "playlist.modes_overview", "method": "GET", "path": "/api/playmodes/overview", "layer": "backend", "category": "playlist", "params": (), "need_confirm": False},
    {"name": "playlist.mode_playlist", "method": "POST", "path": "/api/playmodes/playlist", "layer": "backend", "category": "playlist", "params": ("kind",), "need_confirm": False},
    {"name": "lyrics.get", "method": "GET", "path": "/api/lyrics/<key>", "layer": "backend", "category": "lyrics", "params": ("key", "cands", "cand"), "need_confirm": False},
    {"name": "lyrics.trans", "method": "GET", "path": "/api/lyrics_tr/<key>", "layer": "backend", "category": "lyrics", "params": ("key",), "need_confirm": False},
    {"name": "lyrics.smart_gen_status", "method": "GET", "path": "/api/lyric/smart_gen_status", "layer": "backend", "category": "lyrics", "params": ("key",), "need_confirm": False},
    {"name": "lyrics.task_status", "method": "GET", "path": "/api/lyric/task/status", "layer": "backend", "category": "lyrics", "params": ("key",), "need_confirm": False},
    {"name": "lyrics.auto_cfg_get", "method": "GET", "path": "/api/lyric/auto_cfg", "layer": "backend", "category": "lyrics", "params": (), "need_confirm": False},
    {"name": "lyrics.asr_info", "method": "GET", "path": "/api/asr/info", "layer": "backend", "category": "lyrics", "params": (), "need_confirm": False},
    {"name": "karaoke.find_accomp", "method": "GET", "path": "/api/karaoke/find/<key>", "layer": "backend", "category": "karaoke", "params": ("key", "q"), "need_confirm": False},
    {"name": "monitor.overview", "method": "GET", "path": "/api/monitor/overview", "layer": "backend", "category": "monitor", "params": (), "need_confirm": False},
    {"name": "monitor.logs", "method": "GET", "path": "/api/monitor/logs", "layer": "backend", "category": "monitor", "params": ("limit", "kind"), "need_confirm": False},
    {"name": "monitor.log", "method": "GET", "path": "/api/monitor/log", "layer": "backend", "category": "monitor", "params": ("type", "page", "limit", "kw"), "need_confirm": False},
    {"name": "monitor.assets", "method": "GET", "path": "/api/monitor/assets", "layer": "backend", "category": "monitor", "params": ("type", "kw", "limit"), "need_confirm": False},
    {"name": "settings.ui_prefs_get", "method": "GET", "path": "/api/ui_prefs", "layer": "backend", "category": "settings", "params": (), "need_confirm": False},
    {"name": "settings.hw_info", "method": "GET", "path": "/api/hw_info", "layer": "backend", "category": "settings", "params": ("force",), "need_confirm": False},
    {"name": "settings.hw_workflow", "method": "GET", "path": "/api/hw/workflow", "layer": "backend", "category": "settings", "params": (), "need_confirm": False},
    {"name": "settings.perf_guard_get", "method": "GET", "path": "/api/perf/guard", "layer": "backend", "category": "settings", "params": (), "need_confirm": False},
    {"name": "settings.cache_info", "method": "GET", "path": "/api/cache/info", "layer": "backend", "category": "settings", "params": (), "need_confirm": False},
    {"name": "settings.system_idle", "method": "GET", "path": "/api/system_idle", "layer": "backend", "category": "settings", "params": (), "need_confirm": False},
    {"name": "download.status", "method": "GET", "path": "/api/dlpack/status", "layer": "backend", "category": "download", "params": ("id",), "need_confirm": False},
    {"name": "account.profiles_get", "method": "GET", "path": "/api/profiles", "layer": "backend", "category": "account", "params": (), "need_confirm": False},
)

# 非白名单工具名（能力清单里 write 40 + destructive 9 = 49 项），仅用于识别并显式拒绝，绝不进入分派。
FORBIDDEN_TOOL_NAMES = (
    "account.clear_cookie", "account.interact", "download.start", "fx.set_motion_all",
    "karaoke.prepare", "karaoke.strip", "lyrics.asr_start", "lyrics.auto_cfg_set",
    "lyrics.confirm", "lyrics.force_refresh", "lyrics.pipe_generate", "lyrics.prefetch",
    "lyrics.pregen_control", "lyrics.retime_song", "lyrics.smart_gen", "lyrics.task_cancel",
    "lyrics.task_refresh", "monitor.op", "panel.open_lyric_console", "panel.open_monitor_console",
    "perf.set_tier", "player.advance", "player.mute", "player.play_index", "player.shuffle",
    "player.speed", "player.toggle_play", "player.volume", "playlist.create_local",
    "playlist.local_save", "playlist.mode_build", "playlist.mode_recommend", "playlist.mode_set",
    "playlist.play_rec_mode", "playlist.rec_generate", "playlist.replace_queue_play",
    "settings.cache_clear", "settings.desktop_live_start", "settings.migrate_export",
    "settings.perf_guard_set", "settings.server_cfg_set", "settings.ui_prefs_set",
    "ui.hide_playbar_btn", "ui.set_alpha", "ui.set_bg_visibility", "ui.set_list_density",
    "ui.set_lyric_visible", "ui.set_theme", "ui.toggle_bar_autohide",
)

# batch=9（destructive）9 项单独列出，便于审计核对「永不进入分派」。
BATCH9_DESTRUCTIVE_NAMES = (
    "lyrics.force_refresh", "lyrics.task_refresh", "settings.ui_prefs_set", "settings.cache_clear",
    "settings.server_cfg_set", "settings.desktop_live_start", "settings.migrate_export",
    "account.interact", "account.clear_cookie",
)

# 参数名黑名单：即使工具声明了这些参数（如 settings.hw_info 的 force）也一律拒绝。
# 对应 console_design.md §3「参数级升级闸门」与「禁止 ?force=1 / ?pipe=1 绕过」。
FORBIDDEN_PARAM_NAMES = frozenset({
    "force", "pipe", "align", "linewise", "interrupt", "replace", "all", "enforce_lru", "undo",
})

# 额外后门词：不在能力清单内但必须显式拒绝（W32 红线：_dbgproc 连清单都不收）。
_BACKDOOR_TOKENS = ("_dbgproc",)

MAX_MESSAGE_LEN = 2000
SESSION_ID_MAX_LEN = 128
MAX_PARAMS_KEYS = 16
CONFIRM_TTL_SEC = 120
MAX_PENDING = 64
MAX_AUDIT = 500
_MESSAGE_PREVIEW_LEN = 60
_ALLOWED_MODES = ("auto", "readonly", "confirm_only")

WHITELIST_TOOL_NAMES = tuple(t["name"] for t in READONLY_TOOLS)
_WL_SET = frozenset(WHITELIST_TOOL_NAMES)
_FORB_SET = frozenset(FORBIDDEN_TOOL_NAMES)
_TOOL_INDEX = {t["name"]: t for t in READONLY_TOOLS}
_ALL_TOOL_NAMES_DESC = tuple(
    sorted(_WL_SET | _FORB_SET, key=lambda n: (-len(n), n))
)

# ---------------------------------------------------------------- 进程内状态（线程安全）
_LOCK = threading.RLock()
_PENDING = {}          # token -> 待确认记录
_PENDING_ORDER = []    # token 插入顺序，用于淘汰
_AUDIT = []            # 审计条目（时间顺序，旧 -> 新）


# ---------------------------------------------------------------- 小工具函数
def _now():
    return time.time()


def _iso(ts):
    try:
        return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts))
    except Exception:
        return ""


def _new_id(prefix):
    return "%s_%s" % (prefix, secrets.token_hex(8))


def _canonical(obj):
    """稳定序列化（用于摘要），不依赖 key 顺序。"""
    try:
        return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    except Exception:
        return repr(obj)


def _digest(tool_name, params):
    return hashlib.sha256(_canonical({"tool": tool_name, "params": params}).encode("utf-8")).hexdigest()[:24]


def _fail(error, **extra):
    out = {"ok": False, "error": error}
    out.update(extra)
    return out


def _audit_append(entry):
    with _LOCK:
        _AUDIT.append(entry)
        overflow = len(_AUDIT) - MAX_AUDIT
        if overflow > 0:
            del _AUDIT[:overflow]


def _make_audit(audit_id, session_id, mode, message, tool, params, outcome, ok, error=None,
                tool_call_id=None, extra=None):
    now = _now()
    msg_len = len(message) if isinstance(message, str) else 0
    preview = message[:_MESSAGE_PREVIEW_LEN] if isinstance(message, str) else ""
    params_keys = []
    if isinstance(params, dict):
        try:
            params_keys = sorted(str(k) for k in params.keys())
        except Exception:
            params_keys = []
    entry = {
        "audit_id": audit_id,
        "ts": now,
        "ts_iso": _iso(now),
        "session_id": session_id if isinstance(session_id, str) else "",
        "mode": mode if isinstance(mode, str) else "",
        "tool": tool,
        "params_keys": params_keys,
        "params_digest": _digest(tool, params) if tool and isinstance(params, dict) else None,
        "message_len": msg_len,
        "message_preview": preview,
        "outcome": outcome,
        "ok": bool(ok),
        "error": error,
        "tool_call_id": tool_call_id,
    }
    if extra:
        entry.update(extra)
    entry["audit_id"] = audit_id
    return entry


# ---------------------------------------------------------------- 只读查询辅助
def allowed_tool_names():
    """返回 29 个白名单工具名的元组（副本语义，不可变）。"""
    try:
        return tuple(WHITELIST_TOOL_NAMES)
    except Exception:
        return ()


def get_tool(name):
    """按名字取白名单工具定义副本；不在白名单返回 ``None``（非白名单名永远查不到）。"""
    try:
        if not isinstance(name, str):
            return None
        t = _TOOL_INDEX.get(name)
        if t is None:
            return None
        out = dict(t)
        out["params"] = tuple(t["params"])
        return out
    except Exception:
        return None


def get_audit(limit=50):
    """返回最近 ``limit`` 条审计记录的深拷贝（时间顺序：旧 -> 新）。

    - ``limit`` 非 int / bool / 负数按默认 50 处理；上限 ``MAX_AUDIT``；``limit == 0`` 返回空列表。
    - 记录只含工具名、参数键名/摘要、消息截断预览（<=60 字）与结果码；不写 Cookie、密码、
      完整 token、歌词全文。任何异常都吞掉并返回 ``[]``（读审计不得反向影响调用方）。
    """
    try:
        if isinstance(limit, bool) or not isinstance(limit, int):
            limit = 50
        if limit < 0:
            return []
        limit = min(limit, MAX_AUDIT)
        with _LOCK:
            if limit == 0:
                return []
            return copy.deepcopy(list(_AUDIT[-limit:]))
    except Exception:
        return []


def reset_state():
    """清空内存审计与待确认记录（仅测试 / 模块热重载使用，非业务接口）。"""
    with _LOCK:
        _PENDING.clear()
        del _PENDING_ORDER[:]
        del _AUDIT[:]
    return {"ok": True}


# ---------------------------------------------------------------- 意图识别（规则版）
def _match_tool_names(message):
    """在 message 中查找工具名；最长匹配优先，已匹配区间打掩码避免 ``monitor.log`` 误吞 ``monitor.logs``。

    返回按出现位置升序的列表 ``[{"pos": int, "name": str, "allowlisted": bool}, ...]``。
    """
    hits = []
    masked = message
    for name in _ALL_TOOL_NAMES_DESC:
        start = 0
        while True:
            i = masked.find(name, start)
            if i < 0:
                break
            hits.append({"pos": i, "name": name, "allowlisted": name in _WL_SET})
            masked = masked[:i] + ("\x00" * len(name)) + masked[i + len(name):]
            start = i + len(name)
    low = message.lower()
    for tok in _BACKDOOR_TOKENS:
        j = low.find(tok)
        if j >= 0:
            hits.append({"pos": j, "name": tok, "allowlisted": False})
    hits.sort(key=lambda h: (h["pos"], -len(h["name"])))
    return hits


def _validate_params(tool, params):
    """参数白名单校验；返回 ``None`` 表示通过，否则返回错误码字符串。"""
    declared = set(tool["params"])
    for k in params.keys():
        if not isinstance(k, str):
            return "param_not_allowlisted"
        if k in FORBIDDEN_PARAM_NAMES:
            return "param_forbidden"
        if k not in declared:
            return "param_not_allowlisted"
    return None


def _unmatched_reply():
    first10 = "、".join(WHITELIST_TOOL_NAMES[:10])
    return ("暂未理解，可用的只读工具有：%s 等共 %d 个；请在消息中写出完整工具名（如 library.get）。"
            % (first10, len(WHITELIST_TOOL_NAMES)))


def _build_call(call_id, tool, params, status, result, need_confirm):
    return {
        "id": call_id,
        "name": tool["name"],
        "layer": tool["layer"],
        "method": tool["method"],
        "path": tool["path"],
        "args": copy.deepcopy(params),
        "danger": "read",
        "need_confirm": bool(need_confirm),
        "status": status,
        "result": copy.deepcopy(result) if result is not None else None,
    }


def _run_executor(executor, tool, params):
    """调用注入的 executor；绝不自行发请求。返回 ``(ok: bool, result: dict)``。"""
    name = tool["name"]
    if executor is None:
        return False, {"ok": False, "error": "executor_not_configured"}
    try:
        raw = executor(name, copy.deepcopy(params))
    except Exception as exc:  # 执行器内部异常必须包住，不外泄 traceback
        return False, {"ok": False, "error": "internal_error: %s" % type(exc).__name__}
    if not isinstance(raw, dict):
        return False, {"ok": False, "error": "executor_bad_return"}
    result = copy.deepcopy(raw)
    if result.get("ok") is True:
        return True, result
    err = result.get("error")
    if not isinstance(err, str) or not err:
        result["error"] = "tool_execution_failed"
    return False, result


# ---------------------------------------------------------------- 待确认记录
def _prune_pending_locked(now):
    dead = [tok for tok, rec in _PENDING.items() if rec["expires_at"] < now]
    for tok in dead:
        _PENDING.pop(tok, None)
        try:
            _PENDING_ORDER.remove(tok)
        except ValueError:
            pass
    while len(_PENDING_ORDER) > MAX_PENDING:
        old = _PENDING_ORDER.pop(0)
        _PENDING.pop(old, None)


# ---------------------------------------------------------------- POST /api/assistant/chat
def handle_chat(body, executor=None):
    """处理 ``POST /api/assistant/chat``（见模块 docstring 的协议说明）。

    :param body: 请求 JSON 反序列化后的 dict。
    :param executor: 可注入执行器 ``executor(tool_name: str, params: dict) -> {"ok": bool, ...}``；
        默认 ``None`` 时命中工具会返回 ``executor_not_configured``，本函数绝不发任何网络请求。
    :return: 可直接 JSON 序列化的 dict。
    """
    try:
        return _handle_chat(body, executor)
    except Exception as exc:
        return {"ok": False, "error": "internal_error: %s" % type(exc).__name__}


def _handle_chat(body, executor):
    if executor is not None and not callable(executor):
        return _fail("invalid_executor")
    if not isinstance(body, dict):
        return _fail("invalid_body")

    # ---- 入参校验 ----
    message = body.get("message")
    if not isinstance(message, str):
        return _fail("invalid_message")
    message = message.strip()
    if not message:
        return _fail("invalid_message")
    if len(message) > MAX_MESSAGE_LEN:
        return _fail("message_too_long", max_len=MAX_MESSAGE_LEN)

    raw_sid = body.get("session_id", "")
    if raw_sid is None:
        raw_sid = ""
    if not isinstance(raw_sid, str):
        return _fail("invalid_session_id")
    session_id = raw_sid.strip()
    if len(session_id) > SESSION_ID_MAX_LEN:
        return _fail("invalid_session_id")

    raw_mode = body.get("mode", "auto")
    if raw_mode is None or raw_mode == "":
        raw_mode = "auto"
    if not isinstance(raw_mode, str) or raw_mode not in _ALLOWED_MODES:
        return _fail("invalid_mode", allowed_modes=list(_ALLOWED_MODES))
    mode = raw_mode

    raw_params = body.get("params")
    if raw_params is None:
        params = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        return _fail("invalid_params")
    if len(params) > MAX_PARAMS_KEYS:
        return _fail("too_many_params", max_keys=MAX_PARAMS_KEYS)
    for k in params.keys():
        if not isinstance(k, str):
            return _fail("invalid_params")

    audit_id = _new_id("op")

    # ---- 规则版意图识别 ----
    hits = _match_tool_names(message)
    matched_tools = [h["name"] for h in hits]
    blocked = [h["name"] for h in hits if not h["allowlisted"]]

    if blocked:
        # 拒绝优先：消息里只要出现任何非白名单工具名 / 后门词就整条拒绝
        entry = _make_audit(audit_id, session_id, mode, message, blocked[0], params,
                            "denied_tool_not_allowlisted", False, "tool_not_allowlisted",
                            extra={"denied_tools": list(blocked)})
        _audit_append(entry)
        return _fail("tool_not_allowlisted", tool=blocked[0], denied_tools=blocked,
                     audit_id=audit_id, tool_calls=[], pending_confirmation=None)

    if not hits:
        entry = _make_audit(audit_id, session_id, mode, message, None, params,
                            "unmatched", True, None)
        _audit_append(entry)
        return {"ok": True, "reply": _unmatched_reply(), "tool_calls": [],
                "pending_confirmation": None, "audit_id": audit_id,
                "matched_tools": []}

    tool = _TOOL_INDEX[hits[0]["name"]]

    # ---- 参数白名单校验 ----
    perr = _validate_params(tool, params)
    if perr is not None:
        entry = _make_audit(audit_id, session_id, mode, message, tool["name"], params,
                            "denied_" + perr, False, perr)
        _audit_append(entry)
        return _fail(perr, tool=tool["name"], audit_id=audit_id, tool_calls=[],
                     pending_confirmation=None)

    call_id = _new_id("tc")
    need_confirm = bool(tool["need_confirm"]) or (mode == "confirm_only")

    # ---- 二级确认闸门：待确认只登记，不执行 ----
    if need_confirm:
        token = "cfm_" + secrets.token_urlsafe(18)
        now = _now()
        pdigest = _digest(tool["name"], params)
        record = {
            "confirm_token": token,
            "tool_call_id": call_id,
            "session_id": session_id,
            "tool": tool["name"],
            "params": copy.deepcopy(params),
            "params_digest": pdigest,
            "mode": mode,
            "executor": executor,
            "created_at": now,
            "expires_at": now + CONFIRM_TTL_SEC,
            "audit_id": audit_id,
            "message_digest": hashlib.sha256(message.encode("utf-8")).hexdigest()[:16],
        }
        with _LOCK:
            _prune_pending_locked(now)
            _PENDING[token] = record
            _PENDING_ORDER.append(token)

        entry = _make_audit(audit_id, session_id, mode, message, tool["name"], params,
                            "pending_confirm", True, None, tool_call_id=call_id)
        _audit_append(entry)
        summary = ("工具 %s（%s %s，只读）需二次确认后才会执行；%d 秒内有效，单次使用。"
                   % (tool["name"], tool["method"], tool["path"], CONFIRM_TTL_SEC))
        call = _build_call(call_id, tool, params, "pending_confirm", None, True)
        return {
            "ok": True,
            "need_confirm": True,
            "confirm_token": token,
            "reply": "已识别工具 %s，等待二次确认，尚未执行。" % tool["name"],
            "tool_calls": [call],
            "pending_confirmation": {
                "confirm_token": token,
                "tool_call_id": call_id,
                "tool": tool["name"],
                "params_digest": pdigest,
                "expires_in": CONFIRM_TTL_SEC,
                "summary": summary,
            },
            "audit_id": audit_id,
            "matched_tools": matched_tools,
        }

    # ---- 直接执行（只读、无需确认）----
    ok, result = _run_executor(executor, tool, params)
    status = "executed" if ok else "failed"
    call = _build_call(call_id, tool, params, status, result, False)
    if ok:
        entry = _make_audit(audit_id, session_id, mode, message, tool["name"], params,
                            "executed", True, None, tool_call_id=call_id)
        _audit_append(entry)
        return {
            "ok": True,
            "reply": "已执行只读工具 %s（%s %s）。" % (tool["name"], tool["method"], tool["path"]),
            "tool_calls": [call],
            "pending_confirmation": None,
            "audit_id": audit_id,
            "matched_tools": matched_tools,
        }

    err = result.get("error") or "tool_execution_failed"
    outcome = "executor_error" if str(err).startswith("internal_error:") else (
        "executor_not_configured" if err == "executor_not_configured" else "failed")
    entry = _make_audit(audit_id, session_id, mode, message, tool["name"], params,
                        outcome, False, str(err), tool_call_id=call_id)
    _audit_append(entry)
    reply = "已识别只读工具 %s，但未执行成功：%s" % (tool["name"], err)
    if err == "executor_not_configured":
        reply = "已识别只读工具 %s，但执行器尚未配置（executor_not_configured），未执行。" % tool["name"]
    return {
        "ok": False,
        "error": str(err),
        "reply": reply,
        "tool_calls": [call],
        "pending_confirmation": None,
        "audit_id": audit_id,
        "matched_tools": matched_tools,
    }


# ---------------------------------------------------------------- POST /api/assistant/confirm
def handle_confirm(token, allow, digest=None):
    """处理二次确认：只有 ``allow is True`` 且 token 有效时才真正调用登记时绑定的 executor。

    :param token: ``handle_chat`` 返回的一次性 ``confirm_token``。
    :param allow: 必须为 bool；``False`` 表示拒绝（丢弃、不执行、审计记 ``confirm_rejected``）。
    :param digest: 可选；若传入则必须等于待确认记录的 ``params_digest``，否则 ``confirm_digest_mismatch``
        （防参数篡改；不传则跳过该额外校验）。
    :return: dict；token 无效/过期/被拒/执行失败均为 ``ok=False`` 的显式错误，绝不抛异常。
    """
    try:
        return _handle_confirm(token, allow, digest)
    except Exception as exc:
        return {"ok": False, "error": "internal_error: %s" % type(exc).__name__}


def _handle_confirm(token, allow, digest):
    if not isinstance(token, str) or not token.strip():
        return _fail("confirm_token_invalid")
    token = token.strip()
    if not isinstance(allow, bool):
        return _fail("invalid_decision")

    now = _now()
    with _LOCK:
        # 注意：此处不先 prune 过期单，否则「过期」会被误报为「无效」；过期在下方显式判断并消费。
        record = _PENDING.get(token)
        if record is not None and not (digest is not None and digest != record["params_digest"]):
            _PENDING.pop(token, None)
            try:
                _PENDING_ORDER.remove(token)
            except ValueError:
                pass

    if record is None:
        aid = _new_id("op")
        _audit_append(_make_audit(aid, "", "", "", None, {}, "confirm_invalid", False,
                                  "confirm_token_invalid"))
        return _fail("confirm_token_invalid", audit_id=aid)

    tool_name = record["tool"]
    params = record["params"]
    tool = _TOOL_INDEX.get(tool_name)
    if tool is None:  # 理论不可达：登记时已校验白名单
        aid = _new_id("op")
        _audit_append(_make_audit(aid, record["session_id"], record["mode"], "", tool_name, params,
                                  "denied_tool_not_allowlisted", False, "tool_not_allowlisted"))
        return _fail("tool_not_allowlisted", tool=tool_name, audit_id=aid)

    session_id = record["session_id"]
    mode = record["mode"]
    call_id = record["tool_call_id"]
    origin_audit = record["audit_id"]

    # 摘要不符（token 未消费，可重试带正确摘要）
    if digest is not None and digest != record["params_digest"]:
        aid = _new_id("op")
        _audit_append(_make_audit(aid, session_id, mode, "", tool_name, params,
                                  "confirm_digest_mismatch", False, "confirm_digest_mismatch",
                                  tool_call_id=call_id, extra={"origin_audit_id": origin_audit}))
        return _fail("confirm_digest_mismatch", tool=tool_name, audit_id=aid)

    # 过期
    if now > record["expires_at"]:
        aid = _new_id("op")
        _audit_append(_make_audit(aid, session_id, mode, "", tool_name, params,
                                  "confirm_expired", False, "confirm_token_expired",
                                  tool_call_id=call_id, extra={"origin_audit_id": origin_audit}))
        return _fail("confirm_token_expired", tool=tool_name, audit_id=aid)

    # 拒绝：丢弃，不执行
    if not allow:
        aid = _new_id("op")
        _audit_append(_make_audit(aid, session_id, mode, "", tool_name, params,
                                  "confirm_rejected", True, None, tool_call_id=call_id,
                                  extra={"origin_audit_id": origin_audit}))
        return {
            "ok": True,
            "confirmed": False,
            "executed": False,
            "reply": "已拒绝执行 %s，未调用执行器。" % tool_name,
            "tool_calls": [_build_call(call_id, tool, params, "rejected", None, True)],
            "audit_id": aid,
            "origin_audit_id": origin_audit,
        }

    # 确认执行：使用登记时绑定的 executor
    ok, result = _run_executor(record.get("executor"), tool, params)
    aid = _new_id("op")
    if ok:
        call = _build_call(call_id, tool, params, "executed", result, True)
        _audit_append(_make_audit(aid, session_id, mode, "", tool_name, params,
                                  "confirm_executed", True, None, tool_call_id=call_id,
                                  extra={"origin_audit_id": origin_audit}))
        return {
            "ok": True,
            "confirmed": True,
            "executed": True,
            "reply": "已确认并执行只读工具 %s（%s %s）。" % (tool_name, tool["method"], tool["path"]),
            "tool_calls": [call],
            "audit_id": aid,
            "origin_audit_id": origin_audit,
        }

    err = str(result.get("error") or "tool_execution_failed")
    outcome = "confirm_executor_error" if err.startswith("internal_error:") else (
        "confirm_executor_not_configured" if err == "executor_not_configured" else "confirm_failed")
    call = _build_call(call_id, tool, params, "failed", result, True)
    _audit_append(_make_audit(aid, session_id, mode, "", tool_name, params,
                              outcome, False, err, tool_call_id=call_id,
                              extra={"origin_audit_id": origin_audit}))
    return {
        "ok": False,
        "error": err,
        "confirmed": True,
        "executed": False,
        "reply": "已确认但执行未成功：%s" % err,
        "tool_calls": [call],
        "audit_id": aid,
        "origin_audit_id": origin_audit,
    }


# ---------------------------------------------------------------- 极薄路由分发器（未来挂接用）
def route(method, path, body, executor=None):
    """把 ``(method, path, body)`` 分发到本模块的处理函数；不做任何 HTTP / 鉴权 / Origin 校验。

    支持：
      - ``POST /api/assistant/chat``     -> :func:`handle_chat`
      - ``POST /api/assistant/confirm``  -> :func:`handle_confirm`（body: confirm_token/confirm_id, allow, digest）
      - ``GET  /api/assistant/audit``    -> :func:`get_audit`（body: {"limit": n}）

    注意：生产挂接时 ``Origin``/CSRF/监听地址校验必须在 ``app.py`` 层先做，本函数只做路由。
    """
    try:
        m = (method or "").upper() if isinstance(method, str) else ""
        p = path if isinstance(path, str) else ""
        if "?" in p:
            p = p.split("?", 1)[0]
        p = p.rstrip("/") or "/"
        payload = body if isinstance(body, dict) else {}
        if m == "POST" and p == "/api/assistant/chat":
            return handle_chat(payload, executor=executor)
        if m == "POST" and p == "/api/assistant/confirm":
            token = payload.get("confirm_token", payload.get("confirm_id"))
            allow = payload.get("allow")
            if allow is None:
                dec = payload.get("decision")
                if dec in ("approve", "allow", True):
                    allow = True
                elif dec in ("reject", "deny", False):
                    allow = False
            return handle_confirm(token, allow, digest=payload.get("digest"))
        if m == "GET" and p == "/api/assistant/audit":
            limit = payload.get("limit", 50)
            return {"ok": True, "audit": get_audit(limit)}
        return _fail("not_found", method=m, path=p)
    except Exception as exc:
        return {"ok": False, "error": "internal_error: %s" % type(exc).__name__}
