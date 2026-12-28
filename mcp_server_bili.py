# -*- coding: utf-8 -*-
"""弹幕唱K社播放器 · MCP Server（stdio，纯标准库）

把播放器后端（默认 http://127.0.0.1:8766）的只读查询、日志/播放历史分析、
歌词工具、AI 能力/模型管理、以及受控写操作，暴露成 MCP 工具（共 43 个，含歌词自适应策略状态/预算与指定本地或在线模型参与），
让 Claude Desktop / Cursor / Cherry Studio / 自研 agent 等任何 MCP 客户端都能调用。

协议：MCP over stdio（JSON-RPC 2.0）
  - 默认 newline-delimited JSON（一行一条）；同时兼容 Content-Length 头帧（LSP 风格），
    回复沿用请求所用的帧格式。
  - 方法：initialize / notifications/initialized / ping / tools/list / tools/call /
          resources/list / resources/templates/list / prompts/list
  - 未知方法 -> -32601；未知工具 -> -32602；坏 JSON -> -32700；内部异常 -> -32603。
  - 日志只写 stderr，stdout 仅用于协议消息。

环境变量：
  BM_BILI_API          后端地址，默认 http://127.0.0.1:8766
  BM_MCP_ALLOW_WRITE   写操作总开关：1/true/yes/on 允许；默认 0（所有写工具返回 denied_need_allow_control）
  BM_MCP_TIMEOUT       单次 HTTP 超时秒，默认 20（部分重接口单独放宽）
  BM_MCP_ALLOW_UI      UI 指令（舞台/视觉/播放控制 10 个写工具）总闸：默认开；=0/false/off 时返回 denied_ui_disabled 且不触网
  BM_MCP_STATUS_TTL    ai_ability/status 等慢接口缓存秒数，默认 12
  BM_MCP_DEBUG         1 时把调试信息写 stderr

安全边界：
  - 只读工具只调后端只读 GET 或 `/api/assistant/action` 的只读工具（审计+脱敏），不直接读 library.json / lyrics/。
  - 写工具必须：环境 BM_MCP_ALLOW_WRITE=1 或 --allow-write（服务器端开关；模型传入的 confirm 不作数）；否则不执行、返回 denied_need_allow_control。
  - 写操作只走既有后端 API（/api/lyric/*、/api/ui_prefs、/api/ai_ability/*、/api/assistant/*），不直接改用户文件。
  - 不读取/不回传任何 API Key、Cookie；日志与偏好做脱敏与白名单。

用法：
  python -X utf8 mcp_server_bili.py                 # stdio MCP server
  python -X utf8 mcp_server_bili.py --selftest      # 离线自检（不联网）
  python -X utf8 mcp_server_bili.py --list-tools    # 打印工具名与读写级别
  python -X utf8 mcp_server_bili.py --help
"""
import argparse
import io
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

VERSION = "bili-music-mcp-1.5.0"  # W73：MCP 适配 W72 UI/自适应歌词工作流（指定本地或在线模型真实参与、P0 锁保护、proofread 支持写回、W72 面板）
SERVER_NAME = "bili-music-mcp"
DEFAULT_API = "http://127.0.0.1:8766"
SUPPORTED_PROTOCOLS = ("2024-11-05", "2025-03-26", "2025-06-18")
BUDGETS = ("auto", "eco", "balanced", "quality")

_API_BASE = [None]
_ALLOW_WRITE_FLAG = [False]
_LOG_LOCK = threading.Lock()
_CACHE = {}
_CACHE_LOCK = threading.RLock()
_BAD_JSON = object()


def _log(msg):
    try:
        with _LOG_LOCK:
            sys.stderr.write("[mcp-bili] %s\n" % str(msg)[:600])
            sys.stderr.flush()
    except Exception:
        pass


def _dbg(msg):
    if str(os.environ.get("BM_MCP_DEBUG", "")).strip().lower() in ("1", "true", "yes", "on"):
        _log(msg)


def _api_base():
    if _API_BASE[0]:
        return _API_BASE[0].rstrip("/")
    return (os.environ.get("BM_BILI_API") or DEFAULT_API).strip().rstrip("/")


def _timeout(default=20.0):
    try:
        v = float(os.environ.get("BM_MCP_TIMEOUT") or default)
        return max(1.0, min(300.0, v))
    except Exception:
        return float(default)


def _ttl():
    try:
        return max(0.0, float(os.environ.get("BM_MCP_STATUS_TTL") or 12))
    except Exception:
        return 12.0


# ---------------------------------------------------------------------------
# 0. 脱敏 / 小工具
# ---------------------------------------------------------------------------
_SENS_RE = (
    (re.compile(r"(?i)bearer\s+[A-Za-z0-9._\-]{8,}"), "Bearer [已脱敏]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "[key已脱敏]"),
    (re.compile(r"(?i)\b(sessdata|bili_jct|dedeuserid|dedeuserid__ckmd5|buvid3|b_nut|sid|authorization|api[_-]?key|access[_-]?token|refresh[_-]?token|token|secret|cookie|password)\b\s*[:=]\s*[^;\s,}&]+"), r"\1=[已脱敏]"),
)
_KEY_RE = re.compile(r"^[0-9A-Za-z_\-]{1,64}$")


def _censor(text, maxlen=240):
    s = text if isinstance(text, str) else ("" if text is None else str(text))
    for pat, rep in _SENS_RE:
        s = pat.sub(rep, s)
    s = s.replace("\r", " ").replace("\n", " ").strip()
    if maxlen and len(s) > maxlen:
        s = s[:maxlen] + "…"
    return s


def _safe_key(v):
    s = str(v or "").strip()
    if not s or len(s) > 80:
        return ""
    if not re.match(r"^[0-9A-Za-z_#\-\.]+$", s):
        return ""
    return s


def _clamp(v, lo, hi, default):
    try:
        n = int(float(v))
    except Exception:
        return default
    return max(lo, min(hi, n))


def _clampf(v, lo, hi, default):
    try:
        n = float(v)
    except Exception:
        return default
    return max(lo, min(hi, n))


def _as_bool(v, default=False):
    if isinstance(v, bool):
        return v
    if v is None:
        return default
    s = str(v).strip().lower()
    if s in ("1", "true", "yes", "on"):
        return True
    if s in ("0", "false", "no", "off"):
        return False
    return default


def _json_or_raw(s):
    try:
        return json.loads(s)
    except Exception:
        return s


def _trim(obj, depth=0, max_str=220):
    """把后端返回裁成有界摘要：长列表只留长度+前 3 条，长字符串截断并脱敏。"""
    if depth > 3:
        return "…"
    if isinstance(obj, dict):
        out = {}
        for i, (k, v) in enumerate(obj.items()):
            if i >= 40:
                out["_more_keys"] = len(obj) - 40
                break
            out[str(k)[:60]] = _trim(v, depth + 1, max_str)
        return out
    if isinstance(obj, (list, tuple)):
        arr = list(obj[:3])
        res = {"_len": len(obj), "sample": [_trim(x, depth + 1, max_str) for x in arr]}
        return res
    if isinstance(obj, str):
        return _censor(obj, max_str)
    if isinstance(obj, (int, float, bool)) or obj is None:
        return obj
    return _censor(str(obj), max_str)


def _cached(key, ttl, fn):
    now = time.time()
    with _CACHE_LOCK:
        ent = _CACHE.get(key)
        if ent and ttl > 0 and (now - ent[0]) < ttl:
            return ent[1]
    val = fn()
    if isinstance(val, dict) and val.get("ok") is True and ttl > 0:
        with _CACHE_LOCK:
            _CACHE[key] = (now, val)
    return val


def _cache_drop(prefix=""):
    with _CACHE_LOCK:
        for k in list(_CACHE.keys()):
            if not prefix or k.startswith(prefix):
                _CACHE.pop(k, None)


# ---------------------------------------------------------------------------
# 1. HTTP 客户端（仅本机后端；超时可配）
# ---------------------------------------------------------------------------
def _http_json(method, path, body=None, timeout=None):
    url = _api_base() + path
    to = float(timeout or _timeout())
    data = None
    headers = {"Accept": "application/json", "User-Agent": "bm-mcp/" + VERSION}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=to) as r:
            raw = r.read()
            status = int(getattr(r, "status", 200) or 200)
        elapsed = round(time.time() - t0, 3)
        try:
            obj = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            return {"ok": False, "_transport_error": False, "error": "non_json_response", "http_status": status,
                    "elapsed_ms": int(elapsed * 1000), "body_preview": _censor(raw[:200].decode("utf-8", "replace"), 160)}
        if not isinstance(obj, dict):
            return {"ok": False, "_transport_error": False, "error": "unexpected_response_type", "http_status": status,
                    "elapsed_ms": int(elapsed * 1000)}
        obj["_elapsed_ms"] = int(elapsed * 1000)
        if status >= 400 and "ok" not in obj:
            obj["ok"] = False
            obj.setdefault("error", "http_%d" % status)
        return obj
    except urllib.error.HTTPError as e:
        return {"ok": False, "_transport_error": False, "error": "http_error_%s" % e.code, "http_status": int(e.code),
                "elapsed_ms": int((time.time() - t0) * 1000)}
    except Exception as e:
        return {"ok": False, "_transport_error": True, "error": "backend_unreachable: %s: %s" % (type(e).__name__, str(e)[:120]),
                "hint": "请确认「弹幕唱K社播放器」后端在 %s 运行（或设置 BM_BILI_API）" % _api_base(),
                "elapsed_ms": int((time.time() - t0) * 1000)}


def _get(path, timeout=None):
    return _http_json("GET", path, None, timeout)


def _post(path, body, timeout=None):
    return _http_json("POST", path, body if isinstance(body, dict) else {}, timeout)


def _is_transport_err(r):
    return isinstance(r, dict) and r.get("_transport_error") is True


def _err(msg, **kw):
    out = {"ok": False, "error": str(msg)[:200]}
    out.update(kw)
    return out


# ---------------------------------------------------------------------------
# 2. 后端小封装
# ---------------------------------------------------------------------------
def _last_played():
    """最近一次播放（后端无前端上下文时，用监控日志的 play 事件推断「刚在听什么」）。"""
    r = _get("/api/monitor/log?type=play&page=1&limit=1", 8)
    if _is_transport_err(r) or r.get("ok") is not True:
        return {}
    items = r.get("items") or r.get("logs") or []
    if not items:
        return {}
    it = items[0] if isinstance(items[0], dict) else {}
    title = str(it.get("title") or "")
    if not title:
        nm = str(it.get("name") or "")
        title = nm.split("·", 1)[1].strip() if "·" in nm else nm
    return {"key": _safe_key(it.get("key") or ""), "title": _censor(title, 120), "time": str(it.get("time") or ""),
            "ts": it.get("ts"), "status": str(it.get("status") or "")}


def _assistant_action(tool, args=None, allow_control=False, provider=None, timeout=30):
    body = {"tool": tool, "args": args if isinstance(args, dict) else {}, "allow_control": bool(allow_control)}
    if provider:
        body["provider"] = str(provider)
    r = _post("/api/assistant/action", body, timeout)
    return r


def _first_action(resp):
    acts = resp.get("actions") if isinstance(resp, dict) else None
    if isinstance(acts, list) and acts and isinstance(acts[0], dict):
        return acts[0]
    return {}


def _task_brief(key=None):
    path = "/api/lyric/task/status" + ("?key=" + urllib.parse.quote(key) if key else "")
    r = _get(path, 10)
    if _is_transport_err(r) or r.get("ok") is False:
        return {"ok": False, "error": r.get("error")}
    gg = r.get("gpu_guard") if isinstance(r.get("gpu_guard"), dict) else {}
    out = {
        "ok": True,
        "active_tasks": r.get("active_tasks") or [],
        "cancelling_tasks": r.get("cancelling_tasks") or [],
        "smart_running": r.get("smart_running") or [],
        "manual_running": r.get("manual_running") or [],
        "fg_running": r.get("fg_running") or [],
        "current_play_key": r.get("current_play_key") or "",
        "cloud_queue_len": r.get("cloud_queue_len"),
        "song_id_queue_len": r.get("song_id_queue_len"),
        "gpu_guard": {"enabled": gg.get("enabled"), "active_task": gg.get("active_task"), "queued": gg.get("queued"),
                      "yielding": gg.get("yielding"), "cooling": gg.get("cooling")},
    }
    rj = r.get("refresh_job")
    if isinstance(rj, dict) and rj:
        out["refresh_job"] = {"state": rj.get("state"), "stage": rj.get("stage"), "task_id": rj.get("task_id"),
                              "started": rj.get("started"), "finished": rj.get("finished"), "path_id": rj.get("path_id"),
                              "error": _censor(rj.get("error") or "", 120) if rj.get("error") else ""}
    return out


def _ai_status(refresh=False):
    ttl = _ttl()

    def fetch():
        return _get("/api/ai_ability/status" + ("?refresh=1" if refresh else ""), 35)

    if refresh:
        _cache_drop("ai_status")
    r = _cached("ai_status", ttl, fetch)
    return r


def _cached_peek(prefix):
    with _CACHE_LOCK:
        for k, v in _CACHE.items():
            if k.startswith(prefix):
                return v[1]
    return None


def _known_provider_ids():
    st = _ai_status()
    ids = []
    if isinstance(st, dict) and st.get("ok") is True:
        for m in (st.get("local_models") or []):
            if isinstance(m, dict) and m.get("pid"):
                ids.append(str(m["pid"]))
        for m in (st.get("online_models") or []):
            if isinstance(m, dict) and m.get("id"):
                ids.append(str(m["id"]))
        for m in (st.get("custom_apis") or []):
            if isinstance(m, dict) and m.get("id"):
                ids.append(str(m["id"]))
    return ids


# ---------------------------------------------------------------------------
# 3. 写操作闸门
# ---------------------------------------------------------------------------
def _env_allow_write():
    return str(os.environ.get("BM_MCP_ALLOW_WRITE", "")).strip().lower() in ("1", "true", "yes", "on")


def _write_allowed(args):
    # 安全修复（W50）：写权限只由服务器端开关（环境变量 / --allow-write 启动参数）决定；
    # 模型通过 tools/call 参数自行传入的 confirm:true 一律不作数（防止 LLM 绕过只读授权）。
    return bool(_env_allow_write() or _ALLOW_WRITE_FLAG[0])


def _denied(tool):
    return {
        "ok": False, "error": "denied_need_allow_control", "executed": False, "tool": tool,
        "hint": "写操作未执行（未改变任何状态）。需要用户/宿主显式开启：环境变量 BM_MCP_ALLOW_WRITE=1 或启动参数 --allow-write（模型传入的 confirm 不作数）。",
        "accepted": ["BM_MCP_ALLOW_WRITE=1", "--allow-write"],
    }


def _gate(tool, args):
    if _write_allowed(args):
        return None
    return _denied(tool)


# ---------------------------------------------------------------------------
# 4. 工具实现 · 只读
# ---------------------------------------------------------------------------
def tool_app_status(args):
    ver = _get("/api/version", 6)
    if _is_transport_err(ver):
        return ver
    ov = _get("/api/monitor/overview", 12)
    ac = _get("/api/lyric/auto_cfg", 10)
    pm = _get("/api/playmodes/overview", 10)
    idle = _get("/api/system_idle", 6)
    lp = _last_played()
    out = {
        "ok": True,
        "backend": {"base": _api_base(), "reachable": True},
        "app": {"version": ver.get("version"), "port": ver.get("port")},
        "last_played": lp or None,
    }
    if ov.get("ok") is True:
        sysd = ov.get("sys") or {}
        stats = ov.get("stats") or {}
        gg = ov.get("gpu_guard") or {}
        pre = ov.get("pregen") or {}
        out["monitor"] = {
            "sys": {k: sysd.get(k) for k in ("cpu_pct", "gpu_pct", "gpu_mem_mb", "mem_used_mb", "mem_total_mb", "gpu_name")},
            "stats": {k: stats.get(k) for k in ("lyric_count", "strip_count", "songid_count", "translation_count",
                                                "log_count", "media_count", "media_mb", "download_count", "download_mb")},
            "gpu_guard": {k: gg.get(k) for k in ("enabled", "active_task", "queued", "yielding", "cooling")},
            "pregen": {"enabled": pre.get("enabled"), "state": pre.get("state"),
                       "queue_len": len(pre.get("queue") or []), "done_today_len": len(pre.get("done_today") or [])},
        }
    else:
        out["monitor"] = {"ok": False, "error": ov.get("error")}
    if ac.get("ok") is True:
        st = ac.get("stats") or {}
        out["lyric"] = {"cfg": ac.get("cfg"), "cache_count": st.get("cache_count"), "cache_mb": st.get("cache_mb"),
                        "active_task": st.get("active_task")}
    else:
        out["lyric"] = {"ok": False, "error": ac.get("error")}
    if pm.get("ok") is not False and isinstance(pm.get("current"), dict):
        out["playmode"] = {"mode": pm.get("mode"), "label": pm["current"].get("label"), "desc": pm["current"].get("desc")}
    if idle.get("ok") is True:
        out["idle_ms"] = idle.get("idle_ms")
    out["note"] = "app_status 聚合 version / monitor overview / 歌词缓存统计 / 播放模式 / 最近播放；均为只读。"
    return out


def tool_get_now_playing(args):
    lp = _last_played()
    key = _safe_key(args.get("key")) or (lp.get("key") or "")
    r = _assistant_action("get_now_playing", {"key": key} if key else {}, allow_control=False, timeout=20)
    if _is_transport_err(r):
        return r
    one = _first_action(r)
    res = one.get("result") if isinstance(one.get("result"), dict) else {}
    np = res.get("now_playing") if isinstance(res.get("now_playing"), dict) else {}
    out = {
        "ok": bool(res.get("ok", r.get("ok"))),
        "key": key,
        "title": np.get("title") or lp.get("title") or "",
        "upper": np.get("upper") or "",
        "duration_sec": np.get("duration_sec") or 0,
        "playing": np.get("playing"),
        "position_sec": np.get("position_sec"),
        "lyric": np.get("lyric") or None,
        "last_played": lp or None,
        "source": res.get("source") or "",
        "note": "后端拿不到前端播放进度：key/title 来自最近一次播放记录（或入参 key）+ library.json 元数据；playing/position 只有在请求体带前端 context 时才有值。",
        "audit_id": r.get("audit_id"),
    }
    if key:
        out["task"] = _task_brief(key)
    return out


def tool_get_play_history(args):
    limit = _clamp(args.get("limit"), 1, 100, 20)
    q = "?limit=%d" % limit
    yr = args.get("year")
    if yr not in (None, ""):
        try:
            q += "&year=%d" % int(yr)
        except Exception:
            pass
    r = _get("/api/playlog" + q, 15)
    if _is_transport_err(r) or r.get("ok") is not True:
        return _err(r.get("error") or "playlog_unavailable", detail=_trim(r))
    hour = r.get("hour_dist") or []
    timed = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts) / 1000.0)) if ts else ""
    return {
        "ok": True,
        "year": r.get("year"),
        "all_plays": r.get("all_plays"),
        "year_plays": r.get("year_plays"),
        "distinct_tracks": r.get("distinct_tracks"),
        "distinct_uppers": r.get("distinct_uppers"),
        "interactions": r.get("interactions"),
        "first_at": timed(r.get("first_ts")),
        "last_at": timed(r.get("last_ts")),
        "hour_dist": hour,
        "peak_hours": sorted([{"hour": i, "plays": c} for i, c in enumerate(hour) if c], key=lambda x: -x["plays"])[:4],
        "top_tracks": [{"title": _censor(t.get("title"), 60), "upper": _censor(t.get("upper"), 30), "plays": t.get("plays"),
                        "dur": t.get("dur"), "bvid": t.get("bvid"), "last_at": timed(t.get("last_ts"))}
                       for t in (r.get("top_tracks") or [])[:limit]],
        "top_uppers": [{"upper": _censor(u.get("upper"), 30), "plays": u.get("plays")} for u in (r.get("top_uppers") or [])[:10]],
        "recent": [{"title": _censor(t.get("title"), 60), "upper": _censor(t.get("upper"), 30), "ts": t.get("ts"),
                    "bvid": t.get("bvid"), "plays": t.get("plays"), "src": t.get("src")} for t in (r.get("recent") or [])[:limit]],
        "note": "来自 play_history.db（只读）/api/playlog 汇总；不修改任何播放数据。",
    }


def tool_get_lyric(args):
    key = _safe_key(args.get("key"))
    lp = {}
    if not key:
        lp = _last_played()
        key = lp.get("key") or ""
    if not key:
        return _err("missing_key", hint="未指定 key 且没有最近播放记录可推断；请传 key（如 BV 号）")
    r = _assistant_action("get_lyric_status", {"key": key}, allow_control=False, timeout=20)
    if _is_transport_err(r):
        return r
    one = _first_action(r)
    res = one.get("result") if isinstance(one.get("result"), dict) else {}
    out = {
        "ok": bool(res.get("ok", False)) and one.get("status") == "ok",
        "key": key,
        "exists": bool(res.get("exists")),
        "lines_count": res.get("lines_count"),
        "first_line": res.get("first_line") or "",
        "last_line": res.get("last_line") or "",
        "has_time": res.get("has_time"),
        "source": res.get("source") or "",
        "match": res.get("match") or "",
        "size_bytes": res.get("size_bytes"),
        "note": res.get("note") or "",
        "audit_id": r.get("audit_id"),
    }
    if res.get("error"):
        out["error"] = res.get("error")
        out["ok"] = False
    if args.get("include_task", True) is not False:
        out["task"] = _task_brief(key)
    if args.get("include_gen_status") is True:
        gs = _get("/api/lyric/smart_gen_status?key=" + urllib.parse.quote(key), 10)
        if gs.get("ok") is True:
            out["gen_status"] = {k: gs.get(k) for k in ("running", "done", "cancelled", "stage", "pct", "lines_count", "error", "method_note")}
        else:
            out["gen_status"] = {"ok": False, "error": gs.get("error")}
    return out


def tool_get_recent_logs(args):
    limit = _clamp(args.get("limit"), 1, 50, 15)
    a = {"limit": limit}
    kind = str(args.get("kind") or "").strip().lower()[:60]
    if kind and re.match(r"^[a-z0-9_,]+$", kind):
        a["kind"] = kind
    kw = _censor(args.get("kw") or "", 40)
    if kw:
        a["kw"] = kw
    r = _assistant_action("get_recent_logs", a, allow_control=False, timeout=20)
    if _is_transport_err(r):
        return r
    one = _first_action(r)
    res = one.get("result") if isinstance(one.get("result"), dict) else {}
    if not res.get("ok"):
        return _err(res.get("error") or "logs_unavailable", detail=_trim(res), audit_id=r.get("audit_id"))
    return {"ok": True, "count": res.get("count"), "kind": res.get("kind"), "kw": res.get("kw"),
            "items": res.get("items") or [], "source": res.get("source") or "moni_log.query_logs",
            "audit_id": r.get("audit_id"), "note": "经 assistant_api 脱敏；只读。"}


_PREF_PLAIN = (
    "bm_theme", "bm_mode", "bm_look_tab", "bm_bg_mode", "bm_cover_mode", "bm_lyric_scale", "bm_lyric_hidden",
    "bm_lyric_bar_mode", "bm_ktv_lyric_on", "bm_phonetic_on", "bm_tr_on", "bm_tr_mode", "bm_repeat", "bm_shuffle",
    "bm_volume", "bm_ktv_offset", "bm_av_offset", "bm_show_credit_lines", "bm_lyric_color", "bm_lyr_fill_mode",
    "bm_font_ink_mode", "bm_auto_hue", "bm_live_wp_scope", "bm_sid_auto_lyric", "bm_sid_auto_pf",
)


def tool_get_ui_prefs_summary(args):
    r = _get("/api/ui_prefs", 12)
    if _is_transport_err(r) or r.get("ok") is not True or not isinstance(r.get("prefs"), dict):
        return _err(r.get("error") or "ui_prefs_unavailable")
    prefs = r["prefs"]
    out = {}
    for k in _PREF_PLAIN:
        if k in prefs:
            v = _json_or_raw(prefs.get(k))
            out[k] = _censor(v, 80) if isinstance(v, str) else v
    adv = {}

    def _sub(src_key, keys):
        if src_key not in prefs:
            return None
        d = _json_or_raw(prefs.get(src_key))
        if isinstance(d, dict):
            return {k: d.get(k) for k in keys if k in d}
        return None

    adv["ktv_lyric_style"] = _sub("bm_ktv_lyr_style", ("align", "fs", "showNext", "nextFs", "posV", "opacity", "stroke"))
    adv["stage_lyric_cfg"] = _sub("bm_fx_lyr_cfg", ("on", "layoutMode", "align", "fs", "showNext", "showTitle", "posV"))
    adv["llm_assist_cfg"] = _sub("bm_llm_assist_cfg", ("enabled", "provider"))
    adv["beatfx"] = _sub("bm_w25_beatfx", ("home", "fs", "syncScenes"))
    adv["stage_auto"] = _sub("bm_stageauto_w24_v1", ("layoutAuto", "avoidOn", "intensity"))
    adv["list_density"] = _sub("bm_list_density_v1", ("mode", "scale", "coverMode"))
    adv["mp_cfg"] = _sub("bm_mp_cfg_v1", ("mode", "count", "skipPlayed"))
    adv["danmaku"] = _sub("bm_dm_cfg", ("on", "opacity", "speed", "density", "area"))
    return {"ok": True, "prefs": out, "advanced": {k: v for k, v in adv.items() if v is not None},
            "pref_total_keys": len(prefs),
            "note": "只返回外观/歌词/播放相关白名单键（已脱敏）；不含个人列表（bm_gen_recent/bm_pref_coinlike/bm_play_hist_ctx 等）。"}


def _condense_ai_status(st):
    if not isinstance(st, dict) or st.get("ok") is not True:
        return _err(st.get("error") if isinstance(st, dict) else "ai_status_unavailable", detail=_trim(st))
    rec = st.get("recommend") or {}
    rr = rec.get("recommended") or {}
    po = st.get("provider_order") or {}
    plan = st.get("llm_plan") or {}
    bud = st.get("budget") or {}
    hw = st.get("hardware") or {}
    net = st.get("network") or {}
    ctl = st.get("control") or {}
    dl = st.get("downloads") or {}
    asr = st.get("asr_routing") or {}
    deploy = st.get("deploy") or {}
    local = st.get("local_models") or []
    online = st.get("online_models") or []
    custom = st.get("custom_apis") or []
    out = {
        "ok": True,
        "ver": st.get("ver"),
        "generated_at": st.get("generated_at"),
        "tier": rec.get("tier"), "tier_label": rec.get("tier_label"), "summary": _censor(rec.get("summary") or "", 240),
        "roles": rec.get("roles") or {},
        "recommended": {k: ({"id": v.get("id"), "label": _censor(v.get("label") or "", 60), "installed": v.get("installed"),
                             "present": v.get("present"), "exists": v.get("exists")} if isinstance(v, dict) else v)
                        for k, v in rr.items()},
        "missing_downloads": [m.get("id") if isinstance(m, dict) else str(m) for m in (rec.get("missing_downloads") or [])][:10],
        "warnings": [_censor(w, 140) for w in (rec.get("warnings") or [])][:6],
        "hardware": {k: hw.get(k) for k in ("cpu_logical", "cpu_name", "ram_total_mb", "has_nvidia", "gpu_name", "vram_total_mb", "vram_free_mb")},
        "network_online": net.get("online"),
        "budget": {"requested": bud.get("requested"), "resolved": bud.get("resolved"), "vram_free_mb": bud.get("vram_free_mb"),
                   "vram_cap_mb": bud.get("vram_cap_mb"), "prefs_override": bud.get("prefs_override"), "env_override": bud.get("env_override")},
        "llm_plan": {k: plan.get(k) for k in ("policy", "budget", "primary", "primary_label", "note")},
        "provider_order": {"prefer_local": po.get("prefer_local"), "source": po.get("source"), "saved": po.get("saved"),
                           "effective": po.get("effective"), "default": po.get("default")},
        "control": {k: ctl.get(k) for k in ("prefer_local", "auto_start_local", "auto_unload_min", "onboarded", "first_run", "recommend_applied_at")},
        "downloads": {"active": dl.get("active"), "tasks": _trim(dl.get("tasks") or [], 1, 120)},
        "local_models": [{"pid": m.get("pid"), "label": _censor(m.get("label") or "", 50), "state": m.get("state"),
                          "available": m.get("available"), "running": m.get("running"), "file_exists": m.get("file_exists"),
                          "port": m.get("port"), "enabled": m.get("enabled"), "role": _censor(m.get("role") or "", 60)}
                         for m in local],
        "online_models": [{"id": m.get("id"), "label": _censor(m.get("label") or "", 50), "enabled": m.get("enabled"),
                           "available": m.get("available"), "has_key": m.get("has_key")} for m in online],
        "custom_apis": [{"id": m.get("id"), "name": _censor(m.get("name") or "", 40), "model": m.get("model"),
                         "enabled": m.get("enabled"), "available": m.get("available"), "has_key": m.get("has_key")} for m in custom],
        "asr_routing": {k: asr.get(k) for k in ("primary", "primary_name", "reason", "prefer", "lang", "budget")},
        "llm_assist": st.get("llm_assist"),
        "heavy": st.get("heavy"),
        "deploy": {"llama_exe_exists": deploy.get("llama_exe_exists"), "models_dir_exists": deploy.get("models_dir_exists"),
                   "managed_ports": deploy.get("managed_ports")},
        "notices": [_censor(n, 160) for n in (st.get("notices") or [])][:6],
        "note": "只读聚合；不含任何 Key/Cookie（自定义 API 仅给名称/模型/是否可用）。",
    }
    return out


def tool_ai_ability_status(args):
    st = _ai_status(refresh=_as_bool(args.get("refresh"), False))
    return _condense_ai_status(st)


def tool_list_models(args):
    st = _ai_status()
    c = _condense_ai_status(st)
    if c.get("ok") is not True:
        return c
    kind = str(args.get("kind") or "all").strip().lower()
    out = {"ok": True, "tier": c.get("tier"), "counts": {"local": len(c.get("local_models") or []),
                                                           "online": len(c.get("online_models") or []),
                                                           "custom": len(c.get("custom_apis") or [])},
           "deploy": c.get("deploy"), "recommended": c.get("recommended"), "note": "只读模型目录 + 运行状态（不含 Key）。"}
    if kind in ("all", "local"):
        out["local_models"] = c.get("local_models") or []
    if kind in ("all", "online"):
        out["online_models"] = c.get("online_models") or []
    if kind in ("all", "custom"):
        out["custom_apis"] = c.get("custom_apis") or []
    return out


def tool_ai_provider_order(args):
    st = _ai_status()
    c = _condense_ai_status(st)
    if c.get("ok") is not True:
        return c
    ap = _cached("assistant_providers", _ttl(), lambda: _get("/api/assistant/providers", 25))
    ap_ok = isinstance(ap, dict) and ap.get("ok") is True
    return {
        "ok": True,
        "prefer_local": c["provider_order"].get("prefer_local"),
        "source": c["provider_order"].get("source"),
        "saved": c["provider_order"].get("saved"),
        "effective": c["provider_order"].get("effective"),
        "default": c["provider_order"].get("default"),
        "auto_pick": ap.get("auto_pick") if ap_ok else None,
        "default_order": ap.get("default_order") if ap_ok else None,
        "bridge_version": ap.get("bridge_version") if ap_ok else None,
        "control": c.get("control"),
        "llm_plan": c.get("llm_plan"),
        "note": "effective=当前生效选型顺序（prefer_local 开启时本地前置并屏蔽付费在线）；auto_pick=当前自动选到的模型。",
    }


def tool_get_lyric_tools_info(args):
    lp = _cached("llm_providers", _ttl(), lambda: _get("/api/lyric/llm_assist/providers", 25))
    ac = _get("/api/lyric/auto_cfg", 10)
    task = _task_brief()
    out = {"ok": True}
    if isinstance(lp, dict) and lp.get("ok") is True:
        out["bridge_version"] = lp.get("bridge_version")
        out["default_order"] = lp.get("default_order")
        out["providers"] = [{"id": p.get("id"), "label": _censor(p.get("label") or "", 60), "kind": p.get("kind"),
                             "model": p.get("model"), "available": p.get("available"), "enabled": p.get("enabled"),
                             "note": _censor(p.get("note") or "", 80)} for p in (lp.get("providers") or [])]
    else:
        out["providers"] = []
        out["providers_error"] = lp.get("error") if isinstance(lp, dict) else "unavailable"
    if isinstance(ac, dict) and ac.get("ok") is True:
        st = ac.get("stats") or {}
        gg = st.get("gpu_guard") or {}
        out["auto_cfg"] = ac.get("cfg")
        out["stats"] = {"cache_count": st.get("cache_count"), "cache_mb": st.get("cache_mb"),
                        "active_task": st.get("active_task"), "running_keys": st.get("running_keys"),
                        "gpu_guard": {"enabled": gg.get("enabled"), "active_task": gg.get("active_task"), "queued": gg.get("queued")}}
    else:
        out["auto_cfg_error"] = ac.get("error") if isinstance(ac, dict) else "unavailable"
    out["task"] = task
    st_cached = _cached_peek("ai_status")
    if isinstance(st_cached, dict) and st_cached.get("ok") is True:
        out["llm_assist"] = st_cached.get("llm_assist")
    out["note"] = "歌词源/平台与大模型找词供给（llm_lyric_bridge，不含 Key）+ 自动生成配置与队列；只读。"
    return out


def tool_search_lyrics(args):
    kw = _censor(args.get("kw") or args.get("q") or args.get("title") or "", 40)
    key = _safe_key(args.get("key"))
    lp = {}
    if not kw and not key:
        lp = _last_played()
        key = lp.get("key") or ""
        kw = (lp.get("title") or "")[:40]
    if not kw and not key:
        return _err("missing_query", hint="请给 kw（歌名/关键词）或 key；或先确保有最近播放记录")
    a = {}
    if kw:
        a["kw"] = kw
    if key:
        a["key"] = key
    r = _assistant_action("search_lyric_web", a, allow_control=False, timeout=20)
    if _is_transport_err(r):
        return r
    one = _first_action(r)
    res = one.get("result") if isinstance(one.get("result"), dict) else {}
    if not res.get("ok"):
        return _err(res.get("error") or "search_failed", detail=_trim(res), audit_id=r.get("audit_id"))
    return {"ok": True, "online": bool(res.get("online")), "kw": res.get("kw"), "key": res.get("key"),
            "hits": res.get("hits") or [], "candidate_cache_files": res.get("candidate_cache_files") or [],
            "note": res.get("note") or "", "audit_id": r.get("audit_id")}


_OP_LABELS = {
    "bmLyricConsoleBtn": "打开歌词工具面板", "bmLcClose": "关闭歌词工具面板", "btnNext": "下一首",
    "btnPrev": "上一首", "btnPlay": "播放/暂停", "coverWrap": "点封面切形态", "bmW9FsBtn": "全屏",
    "bmLc2Gen": "一键生成字幕", "bmLc2RetimeManual": "手动重打轴", "bmLc2RetimeNow": "立即重打轴",
    "btnComments": "评论", "bmW10SetBtn": "设置", "btnPlMgr": "播放列表管理", "fxsNext": "特效切换",
    "bmW15eArtBtn": "动效/艺术按钮", "bmConsoleToggle": "控制台开关", "bmChClose": "关闭控制台",
    "bmChExpand": "控制台放大", "bmChShrink": "控制台收回", "bmChVoice": "控制台语音输入",
    "bmW15Rail": "监控条", "bmS2Close": "关闭设置", "▶ 一键测试": "AI 一键测试", "fltClose": "关闭筛选",
    "cmClose": "关闭弹幕面板",
}


def _op_label(name):
    n = str(name or "")
    return _OP_LABELS.get(n, _censor(n, 40))


def tool_analyze_user_habits(args):
    log = _get("/api/playlog?limit=%d" % _clamp(args.get("limit"), 1, 100, 30), 15)
    if _is_transport_err(log):
        return log
    if log.get("ok") is not True:
        return _err(log.get("error") or "playlog_unavailable")
    ops = _get("/api/monitor/log?type=op&page=1&limit=500", 20)
    lyr = _get("/api/monitor/log?type=lyric&page=1&limit=300", 20)
    ply = _get("/api/monitor/log?type=play&page=1&limit=500", 20)
    hour = log.get("hour_dist") or []
    total = int(log.get("all_plays") or 0) or 1
    peaks = sorted([{"hour": i, "plays": c} for i, c in enumerate(hour) if c], key=lambda x: -x["plays"])[:4]
    night = sum(int(hour[h]) for h in (0, 1, 2, 3) if h < len(hour))
    # 操作热点
    op_cnt = {}
    op_items = (ops.get("items") or []) if isinstance(ops, dict) else []
    for it in op_items:
        nm = str(it.get("name") or "")
        if not nm:
            continue
        op_cnt[nm] = op_cnt.get(nm, 0) + 1
    ops_top = [{"name": _op_label(k), "raw": k[:40] if k not in _OP_LABELS else k, "count": c}
               for k, c in sorted(op_cnt.items(), key=lambda x: -x[1])[:14]]
    # 歌词事件
    lyr_cnt = {}
    lyr_err = []
    lyr_items = (lyr.get("items") or []) if isinstance(lyr, dict) else []
    for it in lyr_items:
        nm = str(it.get("name") or "")
        if nm:
            lyr_cnt[nm] = lyr_cnt.get(nm, 0) + 1
        if str(it.get("status") or "") == "error" and len(lyr_err) < 6:
            lyr_err.append({"time": str(it.get("time") or ""), "name": _censor(nm, 40), "detail": _censor(it.get("detail") or "", 110)})
    lyr_top = [{"name": k, "count": c} for k, c in sorted(lyr_cnt.items(), key=lambda x: -x[1])[:10]]
    # 播放事件（来自本页样本）
    play_titles = {}
    invalid = 0
    play_items = (ply.get("items") or []) if isinstance(ply, dict) else []
    play_sample = len(play_items)
    for it in play_items:
        t = str(it.get("title") or "")
        if "已失效" in t or "已失效" in str(it.get("name") or ""):
            invalid += 1
            continue
        if t:
            play_titles[t] = play_titles.get(t, 0) + 1
    _ = play_sample
    timed = lambda ts: time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts) / 1000.0)) if ts else ""
    top_tracks = [{"title": _censor(t.get("title"), 50), "upper": _censor(t.get("upper"), 24), "plays": t.get("plays")}
                  for t in (log.get("top_tracks") or [])[:8]]
    insights = []
    if night / float(total) >= 0.15:
        insights.append("深夜 0–3 点播放占 %.0f%%（%d/%d）：夜间是主要听歌时段 → 优先低打扰、大字号/高可读歌词与稳定的后台任务。" % (100.0 * night / total, night, total))
    if peaks:
        insights.append("播放高峰时段：%s（%s 时）。" % ("、".join("%d点" % p["hour"] for p in peaks[:3]), "、".join(str(p["plays"]) for p in peaks[:3])))
    if top_tracks:
        t0 = top_tracks[0]
        insights.append("最高频曲目《%s》播放 %s 次 → 疑似单曲循环/最常听；可优先检查它的歌词质量与版式。" % (t0["title"], t0["plays"]))
    op_map = {x["raw"]: x["count"] for x in ops_top}
    lyric_ops = sum(op_map.get(k, 0) for k in ("bmLyricConsoleBtn", "bmLc2Gen", "bmLc2RetimeManual", "bmLc2RetimeNow"))
    if lyric_ops:
        insights.append("歌词相关点击（打开歌词工具/一键生成/重打轴）样本内 %d 次 → 歌词是核心痛点：优先暴露 get_lyric / search_lyrics / regenerate_lyric / proofread_lyric / reformat_lyric。" % lyric_ops)
    if op_map.get("btnNext", 0) >= 20:
        insights.append("切歌（btnNext）样本内 %d 次 → 高频切歌/试听，歌单与推荐类查询（get_play_history / analyze_user_habits）价值高。" % op_map["btnNext"])
    if invalid:
        insights.append("本页 500 条播放事件中「已失效视频」%d 条 → 收藏夹存在失效条目，适合提供清理/替换建议。" % invalid)
    if lyr_err:
        insights.append("歌词错误样本 %d 条（如多歌混剪未取到句 / 自动多路径未命中）→ 长混剪/古风合集需要 LLM 找词与多源降级。" % len(lyr_err))
    if not insights:
        insights.append("样本较少，暂无显著倾向；可增大 limit 或积累更多日志后再分析。")
    return {
        "ok": True,
        "window": {"first_at": timed(log.get("first_ts")), "last_at": timed(log.get("last_ts"))},
        "plays": {"all": log.get("all_plays"), "distinct_tracks": log.get("distinct_tracks"),
                  "distinct_uppers": log.get("distinct_uppers"), "interactions": log.get("interactions")},
        "hour_dist": hour, "peak_hours": peaks, "night_0_3_ratio": round(night / float(total), 3),
        "top_tracks": top_tracks,
        "top_uppers": [{"upper": _censor(u.get("upper"), 24), "plays": u.get("plays")} for u in (log.get("top_uppers") or [])[:8]],
        "ops_top": ops_top, "ops_sampled": len(op_items),
        "lyric_top": lyr_top, "lyric_errors": lyr_err,
        "play_invalid_in_sample": invalid,
        "insights": insights,
        "note": "只读汇总：/api/playlog + /api/monitor/log(type=op/lyric/play)；样本为上列 limit 的最近记录，不代表全量。",
    }


# ---------------------------------------------------------------------------
# 5. 工具实现 · 写操作（必须过 _gate）
# ---------------------------------------------------------------------------
def _poll_refresh(key, wait_sec):
    deadline = time.time() + max(0.0, min(120.0, float(wait_sec or 0)))
    last = {}
    while time.time() < deadline:
        tb = _task_brief(key)
        last = tb
        rj = (tb or {}).get("refresh_job") or {}
        st = str(rj.get("state") or "")
        if st in ("done", "error", "cancelled"):
            return {"state": st, "refresh_job": rj, "active": tb.get("active_tasks"), "waited": True}
        time.sleep(1.5)
    return {"state": ((last or {}).get("refresh_job") or {}).get("state") or "running_or_unknown", "refresh_job": (last or {}).get("refresh_job") or {}, "waited": True, "timeout": True}


def tool_regenerate_lyric(args):
    g = _gate("regenerate_lyric", args)
    if g:
        return g
    key = _safe_key(args.get("key"))
    if not key:
        key = (_last_played() or {}).get("key") or ""
    if not key:
        return _err("missing_key", hint="请传 key（当前曲 BV 号）；或用 get_now_playing 先查最近播放")
    mode = str(args.get("mode") or "auto").strip().lower()
    if mode not in ("auto", "smart", "refresh", "llm_assist"):
        return _err("invalid_mode", allowed=["auto", "smart", "refresh", "llm_assist"],
                    hint="mode=auto（默认，自适应经济策略全流程并写缓存）/ smart、refresh（同走自适应全流程）/ llm_assist（大模型候选区间裁判，默认只预览）")
    body = {"key": key, "mode": mode}
    provider = str(args.get("provider") or "").strip()[:60]
    if provider and provider != "auto":
        body["provider"] = provider
    if args.get("write") is not None:
        body["write"] = _as_bool(args.get("write"), True)
    elif args.get("apply") is not None:
        body["write"] = _as_bool(args.get("apply"), True)
    if args.get("allow_local_asr") is not None:
        body["allow_local_asr"] = _as_bool(args.get("allow_local_asr"), False)
    if args.get("refresh") is not None:
        body["refresh"] = _as_bool(args.get("refresh"), False)
    budget_sec = _clampf(args.get("budget_sec") if args.get("budget_sec") is not None else args.get("wait_sec"), 20, 180, 110)
    body["budget_sec"] = budget_sec
    r = _post("/api/lyric/auto_policy/mcp_regenerate", body, int(budget_sec) + 60)
    if not isinstance(r, dict):
        return _err("bad_backend_response")
    out = dict(r)
    out["key"] = out.get("key") or key
    out["mode"] = out.get("mode") or mode
    out.setdefault("written", False)
    out["note"] = (
        "指定 provider 时严格只用该模型（本地或在线），绝不偷换 deepseek 或其它模型；provider 留空/auto 走自适应经济策略。"
        "P0 人工锁定曲（manual_aligned/confirmed_by_user 等）自动保护：locked=true、written=false、0 次模型调用。"
        "mode=auto/smart/refresh 默认写缓存（write=false 仅限显式 provider 预览）；llm_assist 默认只预览，write=true 才把选中行按原候选时间轴写回缓存。"
    )
    return out


def tool_reformat_lyric(args):
    g = _gate("reformat_lyric", args)
    if g:
        return g
    a_args = {}
    prefs = {}
    fs = args.get("font_scale")
    if fs not in (None, ""):
        try:
            fv = float(fs)
        except Exception:
            return _err("invalid_font_scale", hint="font_scale 需为 0.8~1.8 的数字")
        if not (0.8 <= fv <= 1.8):
            return _err("invalid_font_scale", hint="font_scale 需在 0.8~1.8 之间")
        fv = round(fv, 2)
        a_args["font_scale"] = fv
        prefs["bm_lyric_scale"] = ("%.2f" % fv).rstrip("0").rstrip(".")
    show = args.get("show")
    if show is not None and show != "":
        sb = _as_bool(show, None)
        if sb is None:
            return _err("invalid_show", hint="show 需为 true/false")
        a_args["show"] = sb
        prefs["bm_lyric_hidden"] = "false" if sb else "true"
    al = str(args.get("text_align") or "").strip().lower()
    if al:
        if al not in ("center", "left", "right"):
            return _err("invalid_align", hint="text_align 仅支持 center/left/right")
        a_args["text_align"] = al
    if not a_args:
        return _err("no_style_args", hint="至少给 font_scale（0.8~1.8）/ show（true|false）/ text_align（center|left|right）之一")
    ra = _assistant_action("reformat_lyric", a_args, allow_control=True, timeout=25)
    if _is_transport_err(ra):
        return ra
    one = _first_action(ra)
    persisted = None
    if prefs:
        persisted = _post("/api/ui_prefs", {"prefs": prefs}, 12)
    ok = one.get("status") in ("dispatched", "ok") and (persisted is None or persisted.get("ok") is True)
    out = {
        "ok": bool(ok),
        "args": a_args,
        "action_status": one.get("status"),
        "ui_action": one.get("ui_action"),
        "audit_id": ra.get("audit_id"),
        "persisted_prefs": prefs,
        "persisted": bool(persisted and persisted.get("ok") is True) if persisted is not None else None,
        "pending_frontend": ["text_align"] if "text_align" in a_args else [],
        "note": "字号/显隐经 POST /api/ui_prefs 持久化（下次加载生效）；对齐没有后端偏好键，只以 ui_action 形式返回，需前端控件 #fltAlign 消费（MCP 无前端时不会立即生效）。",
    }
    if not ok:
        out["error"] = (persisted or {}).get("error") or one.get("error") or ra.get("error") or "reformat_failed"
    return out


def tool_proofread_lyric(args):
    g = _gate("proofread_lyric", args)
    if g:
        return g
    key = _safe_key(args.get("key")) or ((_last_played() or {}).get("key") or "")
    if not key:
        return _err("missing_key", hint="请传 key（曲目 BV 号）；会读取 lyrics/<key>.json 交给大模型做保守校对")
    max_lines = _clamp(args.get("max_lines"), 1, 60, 40)
    provider = str(args.get("provider") or "").strip()[:60]
    write_v = args.get("write") if args.get("write") is not None else args.get("apply")
    body = {"key": key, "max_lines": max_lines, "write": _as_bool(write_v, False)}
    if provider and provider != "auto":
        body["provider"] = provider
    r = _post("/api/lyric/auto_policy/mcp_proofread", body, 150)
    if _is_transport_err(r):
        return r
    if not isinstance(r, dict):
        return _err("bad_backend_response")
    out = dict(r)
    out["key"] = out.get("key") or key
    out["note"] = (
        "write=false（默认）：只返回校对建议预览（preview_only=true、written=false），不改缓存；"
        "write=true：仅把 before 原文严格匹配成功的行按行号写回（保留原时间戳），P0 锁定曲拒绝写入（locked=true、written=false）。"
        "指定 provider 时严格使用该模型，失败如实报错不偷换。"
    )
    return out


def tool_set_ai_budget(args):
    g = _gate("set_ai_budget", args)
    if g:
        return g
    b = str(args.get("budget") or "").strip().lower()
    if b not in BUDGETS:
        return _err("invalid_budget", allowed=list(BUDGETS))
    r = _post("/api/ai_ability/budget", {"budget": b}, 30)
    if _is_transport_err(r):
        return r
    _cache_drop("ai_status")
    out = {"ok": bool(r.get("ok")), "budget_override": r.get("budget_override"), "env_budget_override": r.get("env_budget_override"),
           "note": "已切换预算档（auto/eco/balanced/quality）：影响网关显存上限与可调度模型档位。"}
    if not out["ok"]:
        out["error"] = r.get("error") or "set_budget_failed"
    return out


def tool_set_prefer_local(args):
    g = _gate("set_prefer_local", args)
    if g:
        return g
    v = args.get("on", args.get("value", True))
    on = _as_bool(v, True)
    r = _post("/api/ai_ability/prefs", {"prefer_local": on}, 30)
    if _is_transport_err(r):
        return r
    _cache_drop("ai_status")
    pf = r.get("prefs") if isinstance(r.get("prefs"), dict) else {}
    out = {"ok": bool(r.get("ok")), "prefer_local": pf.get("prefer_local"),
           "provider_order": pf.get("provider_order"), "enabled_online_providers": pf.get("enabled_online_providers"),
           "note": ("已开启：本地模型前置并屏蔽付费在线（DeepSeek/Ling）；若本地端口未监听会按 auto_start_local 自动加载，失败则无在线兜底，需先 load_local_model 或关回本开关。"
                    if on else "已关闭：恢复原顺序与在线模型可用性。")}
    if not out["ok"]:
        out["error"] = r.get("error") or "set_prefer_local_failed"
    return out


def tool_set_provider_order(args):
    g = _gate("set_provider_order", args)
    if g:
        return g
    reset = args.get("reset") is True
    order = args.get("order")
    if order is None:
        order = args.get("provider_order")
    body = {}
    if reset or order == [] or (order is None and "order" in args):
        body["provider_order"] = None
        saved_want = None
    else:
        if not isinstance(order, list) or not order:
            return _err("invalid_order", hint="order 需为非空字符串数组（如 [\"local_qwen35_2b\",\"online_deepseek\"]），或传 reset:true 恢复默认")
        clean = []
        for x in order[:32]:
            s = str(x).strip()[:40]
            if s and s not in clean:
                clean.append(s)
        known = _known_provider_ids()
        unknown = [s for s in clean if known and s not in known]
        if unknown:
            return _err("unknown_provider", unknown=unknown, allowed=known, hint="provider id 必须来自 list_models / ai_provider_order 返回的 id")
        body["provider_order"] = clean
        saved_want = clean
    r = _post("/api/ai_ability/prefs", body, 30)
    if _is_transport_err(r):
        return r
    _cache_drop("ai_status")
    pf = r.get("prefs") if isinstance(r.get("prefs"), dict) else {}
    out = {"ok": bool(r.get("ok")), "requested": saved_want, "saved_order": pf.get("provider_order"),
           "prefer_local": pf.get("prefer_local"),
           "note": "已保存选型顺序（未列出的模型仍按默认顺序垫后；prefer_local 开启时会覆盖本地/在线排序）。"}
    if not out["ok"]:
        out["error"] = r.get("error") or "set_provider_order_failed"
    return out


def tool_deploy_recommended_models(args):
    g = _gate("deploy_recommended_models", args)
    if g:
        return g
    start = str(args.get("start") or "primary").strip().lower()
    if start not in ("primary", "all", "none"):
        return _err("invalid_start", allowed=["primary", "all", "none"])
    allow_dl = _as_bool(args.get("allow_download"), True)
    r = _post("/api/ai_ability/deploy_recommended", {"start": start, "allow_download": allow_dl}, 180)
    if _is_transport_err(r):
        return r
    _cache_drop("ai_status")
    out = {"ok": bool(r.get("ok")), "start": start, "allow_download": allow_dl, "result": _trim(r),
           "note": "按推荐方案启动白名单本地 llama-server（端口 18101–18104/18201–18204），缺失模型在 allow_download=true 时后台下载（白名单、单个 ≤6GB）。可用 ai_ability_status.downloads 或 /api/ai_ability/downloads 跟踪。"}
    if not out["ok"]:
        out["error"] = r.get("error") or r.get("reason") or "deploy_failed"
    return out


def tool_test_ai_services(args):
    g = _gate("test_ai_services", args)
    if g:
        return g
    online = _as_bool(args.get("online"), True)
    r = _post("/api/ai_ability/test_all", {"online": online}, 180)
    if _is_transport_err(r):
        return r
    checks = []
    for c in (r.get("checks") or [])[:40]:
        if isinstance(c, dict):
            checks.append({"kind": c.get("kind"), "id": c.get("id"), "label": _censor(c.get("label") or "", 50),
                           "level": c.get("level"), "ok": bool(c.get("ok")), "note": _censor(c.get("note") or "", 140), "ms": c.get("ms")})
    out = {"ok": bool(r.get("ok")), "summary": r.get("summary"), "tier": r.get("tier"), "elapsed_ms": r.get("elapsed_ms"),
           "checks": checks, "note": r.get("note") or "只读探测：不 chat、不消耗 token、不启动进程。"}
    if r.get("error") and not out["ok"]:
        out["error"] = r.get("error")
    return out


def tool_load_local_model(args):
    g = _gate("load_local_model", args)
    if g:
        return g
    mid = str(args.get("id") or args.get("model_id") or "").strip()[:60]
    if not mid:
        return _err("missing_id", hint="id 取 list_models 返回的模型 id（如 local_spark_1_7b / local_qwen35_2b）")
    action = str(args.get("action") or "deploy").strip().lower()
    if action not in ("deploy", "undeploy", "test", "ensure"):
        return _err("invalid_action", allowed=["deploy", "undeploy", "test", "ensure"])
    r = _post("/api/lyric/auto_policy/mcp_model_action", {"id": mid, "action": action}, 120)
    if _is_transport_err(r):
        return r
    _cache_drop("ai_status")
    if not isinstance(r, dict):
        return _err("bad_backend_response")
    out = {k: v for k, v in r.items() if k not in ("api_key", "token")}
    out["id"] = mid
    out["action"] = action
    out.setdefault("ok", False)
    out["note"] = (
        "deploy/ensure：若模型本地端口（如 Spark 18205）已在监听，直接返回 already_running=true，不重复启动进程也不触碰外部网关；"
        "test：真实连通测试；undeploy：卸载自管本地模型。在线/自定义 API 请用 action=test。"
    )
    if not out.get("ok") and not out.get("error"):
        out["error"] = r.get("reason") or "model_action_failed"
    return out


def tool_lyric_auto_status(args):
    args = args if isinstance(args, dict) else {}
    key = _safe_key(args.get("key"))
    probe = 1 if _as_bool(args.get("probe"), False) else 0
    qs = "probe=%d" % probe
    if key:
        qs += "&key=" + urllib.parse.quote(key)
    st = _get("/api/lyric/auto_policy/status?" + qs, 25)
    if _is_transport_err(st):
        return st
    pr = _get("/api/lyric/auto_policy/mcp_providers?probe=0", 20)
    brief = []
    if isinstance(pr, dict):
        for p in (pr.get("providers") or [])[:30]:
            if isinstance(p, dict):
                brief.append({k: p.get(k) for k in ("id", "label", "kind", "model", "available", "ability_enabled", "local_port", "local_port_open")})
    out = {
        "ok": bool(st.get("ok")),
        "budget": (st.get("cfg") or {}).get("budget"),
        "media_budget": (st.get("media_policy") or {}).get("budget"),
        "media_policy": st.get("media_policy"),
        "enabled": (st.get("cfg") or {}).get("enabled"),
        "privacy_mode": (st.get("cfg") or {}).get("privacy_mode"),
        "cfg": st.get("cfg"),
        "hw_tier": st.get("hw_tier"),
        "net_tier": st.get("net_tier"),
        "local_running": st.get("local_running"),
        "online_usable": st.get("online_usable"),
        "preview_chain_when_gate_triggers": st.get("preview_chain_when_gate_triggers"),
        "budgets": st.get("budgets"),
        "providers_count": pr.get("count") if isinstance(pr, dict) else None,
        "providers": brief,
        "note": "歌词自适应策略只读快照：cfg/budget 为 LLM 门控策略；media_budget/media_policy 为非 LLM 媒体模型（ASR 与人声分离）算力预算与实际选型。",
    }
    if key:
        out["key"] = key
        out["key_state"] = st.get("key_state")
    if not out["ok"]:
        out["error"] = st.get("error") or "status_failed"
    return out


def tool_set_lyric_auto_policy(args):
    g = _gate("set_lyric_auto_policy", args)
    if g:
        return g
    args = args if isinstance(args, dict) else {}
    body = {}
    if args.get("budget") is not None and str(args.get("budget")) != "":
        b = str(args.get("budget")).strip().lower()
        if b not in BUDGETS:
            return _err("invalid_budget", allowed=list(BUDGETS))
        body["budget"] = b
    for k in ("enabled", "privacy_mode"):
        if args.get(k) is not None:
            bv = _as_bool(args.get(k), None)
            if bv is None:
                return _err("invalid_bool", field=k)
            body[k] = bv
    mb = args.get("media_budget")
    mb_val = None
    if mb is not None and str(mb) != "":
        mb_val = str(mb).strip().lower()
        if mb_val not in BUDGETS:
            return _err("invalid_media_budget", allowed=list(BUDGETS))
    if not body and not mb_val:
        return _err("no_policy_args", hint="至少给 budget、enabled、privacy_mode 或 media_budget（媒体 ASR/分离预算）之一")
    out = {"ok": True, "applied": body}
    if body:
        r = _post("/api/lyric/auto_policy/config", body, 20)
        if _is_transport_err(r):
            return r
        out["ok"] = out["ok"] and bool(r.get("ok"))
        out["cfg"] = r.get("cfg")
    if mb_val:
        rm = _post("/api/lyric/auto_policy/media_policy", {"budget": mb_val}, 30)
        if _is_transport_err(rm):
            return rm
        out["ok"] = out["ok"] and bool(rm.get("ok"))
        out["media_policy"] = rm.get("media_policy")
        out["applied"]["media_budget"] = mb_val
        if not out["ok"]:
            out["error"] = rm.get("error") or "media_policy_save_failed"
    st = _get("/api/lyric/auto_policy/status?probe=0", 25)
    if isinstance(st, dict) and st.get("media_policy"):
        out["media_policy"] = st.get("media_policy")
        out["media_budget"] = st["media_policy"].get("budget")
    out["note"] = ("budget/enabled/privacy_mode 控制 LLM 门控策略；media_budget 控制非 LLM 媒体模型（ASR 模型/设备/精度/beam 与人声分离引擎）。"
                   "两者 budget 字段含义不同，互不影响。")
    return out


_UI_PREF_BOOL = ("bm_lyric_hidden", "bm_ktv_lyric_on", "bm_phonetic_on", "bm_shuffle", "bm_show_credit_lines",
                 "bm_auto_hue", "bm_sid_auto_lyric", "bm_sid_auto_pf")
_UI_PREF_ENUM = {
    "bm_repeat": ("off", "one", "all", "0", "1", "2"),
    "bm_tr_mode": ("stack", "replace", "side", "inline"),
}
_UI_PREF_STR = ("bm_theme", "bm_bg_mode", "bm_cover_mode", "bm_lyric_bar_mode", "bm_lyr_fill_mode", "bm_font_ink_mode", "bm_look_tab")
_UI_PREF_NUM = {"bm_av_offset": (-5.0, 5.0), "bm_ktv_offset": (-10.0, 10.0), "bm_volume": (0.0, 1.0)}
UI_PREF_WHITELIST = tuple(sorted(set(
    ("bm_lyric_scale", "bm_tr_on") + _UI_PREF_BOOL + tuple(_UI_PREF_ENUM.keys()) + _UI_PREF_STR + tuple(_UI_PREF_NUM.keys())
)))


def _norm_pref_value(k, v):
    if k == "bm_lyric_scale":
        try:
            f = float(v)
        except Exception:
            return False, "", "需为 0.8~1.8 的数字"
        if not (0.8 <= f <= 1.8):
            return False, "", "需在 0.8~1.8 之间"
        return True, ("%.2f" % round(f, 2)).rstrip("0").rstrip("."), ""
    if k in _UI_PREF_BOOL:
        b = _as_bool(v, None)
        if b is None:
            return False, "", "需为 true/false"
        return True, ("true" if b else "false"), ""
    if k == "bm_tr_on":
        b = _as_bool(v, None)
        if b is None:
            return False, "", "需为 true/false 或 0/1"
        return True, ("1" if b else "0"), ""
    if k in _UI_PREF_ENUM:
        s = str(v).strip().lower()
        if s not in _UI_PREF_ENUM[k]:
            return False, "", "可选值：%s" % "/".join(_UI_PREF_ENUM[k])
        return True, s, ""
    if k in _UI_PREF_STR:
        s = str(v).strip()
        if not re.match(r"^[A-Za-z0-9_\-:]{1,24}$", s):
            return False, "", "需为 1~24 位字母/数字/_/-/:"
        return True, s, ""
    if k in _UI_PREF_NUM:
        lo, hi = _UI_PREF_NUM[k]
        try:
            f = float(v)
        except Exception:
            return False, "", "需为数字（%s~%s）" % (lo, hi)
        if not (lo <= f <= hi):
            return False, "", "需在 %s~%s 之间" % (lo, hi)
        return True, ("%.2f" % round(f, 3)).rstrip("0").rstrip("."), ""
    return False, "", "not_allowlisted"


def tool_set_ui_pref(args):
    g = _gate("set_ui_pref", args)
    if g:
        return g
    items = {}
    if isinstance(args.get("prefs"), dict):
        items.update(args["prefs"])
    if "key" in args and args.get("key") not in (None, ""):
        items[str(args.get("key"))] = args.get("value")
    if not items:
        return _err("missing_pref", hint="传 key+value，或 prefs:{键:值}；允许的键见 allowed")
    out = {}
    for k, v in list(items.items())[:12]:
        ks = str(k).strip()
        if ks not in UI_PREF_WHITELIST:
            return _err("denied_pref_key", key=ks, allowed=list(UI_PREF_WHITELIST),
                        hint="只允许白名单外观/歌词/播放键；不提供曲库/账号/记录类偏好写入")
        okv, sv, er = _norm_pref_value(ks, v)
        if not okv:
            return _err("invalid_pref_value", key=ks, detail=er)
        out[ks] = sv
    r = _post("/api/ui_prefs", {"prefs": out}, 15)
    if _is_transport_err(r):
        return r
    res = {"ok": bool(r.get("ok")), "saved": out, "persisted_keys_total": r.get("count"),
           "note": "已通过 POST /api/ui_prefs 写入（下次加载/刷新生效）；仅白名单键。"}
    if not res["ok"]:
        res["error"] = r.get("error") or "set_ui_pref_failed"
    return res


def tool_ask_assistant(args):
    message = args.get("message")
    if not isinstance(message, str) or not message.strip():
        return _err("invalid_message", hint="message 需为非空字符串（<=2000 字）")
    message = message.strip()[:2000]
    want_control = args.get("allow_control") is True
    if want_control:
        g = _gate("ask_assistant(allow_control=true)", args)
        if g:
            g["hint"] = "ask_assistant 默认只读（allow_control=false）；要让它直接执行操作类工具，需宿主开启 BM_MCP_ALLOW_WRITE=1 / --allow-write（模型传入 confirm 不作数）。"
            return g
    provider = str(args.get("provider") or "").strip()[:40]
    ctx = {}
    raw_ctx = args.get("context")
    if isinstance(raw_ctx, dict):
        for k in ("curKey", "title", "scene", "time", "duration", "playing", "lyric_lines_count", "lyric_lines"):
            if k in raw_ctx:
                ctx[k] = raw_ctx[k]
    if not ctx.get("curKey"):
        lp = _last_played()
        key = _safe_key(args.get("key")) or (lp.get("key") or "")
        if key:
            ctx["curKey"] = key
            ctx["title"] = _censor(args.get("title") or lp.get("title") or "", 120)
    body = {"message": message, "allow_control": want_control}
    if provider:
        body["provider"] = provider
    if args.get("session_id"):
        body["session_id"] = str(args.get("session_id"))[:128]
    if ctx:
        body["context"] = ctx
    r = _post("/api/assistant/chat", body, 160)
    if _is_transport_err(r):
        return r
    acts = []
    for a in (r.get("actions") or [])[:8]:
        if isinstance(a, dict):
            acts.append({"tool": a.get("tool"), "level": a.get("level"), "status": a.get("status"),
                         "error": a.get("error"), "args_keys": a.get("args_keys")})
    out = {"ok": bool(r.get("ok")), "reply": _censor(r.get("reply") or "", 600), "actions": acts,
           "ui_actions": r.get("ui_actions") or [], "provider": r.get("provider"), "provider_label": _censor(r.get("provider_label") or "", 40),
           "model": r.get("model"), "allow_control": bool(r.get("allow_control")), "elapsed_sec": r.get("elapsed_sec"),
           "audit_id": r.get("audit_id"),
           "note": "转发到播放器内置 AI 助手（/api/assistant/chat，仅本机回环）。allow_control=false 时只执行只读工具并给出建议；=true 可执行操作类工具（需写权限）。"}
    if not out["ok"]:
        out["error"] = r.get("error") or "assistant_chat_failed"
        if r.get("detail"):
            out["detail"] = _censor(r.get("detail"), 160)
    return out


# ---------------------------------------------------------------------------
# 5.4 W52：情绪歌单 / 曲库检索 / 审美预设 / 深层设置（后端 mood_playlist_api.py → /api/mood/*）
#   search_songs / list_library_facets / ui_search_setting（只读）；
#   create_mood_playlist / style_set_mood（写·需允许：写闸门同 _gate/_ui_gate，未授权不触网）。
#   数据只读 library.json + play_history.db + ui_prefs.json；写只经 UI 指令桥（playlist_apply / 既有视觉动作）。
# ---------------------------------------------------------------------------
_MOOD_READ_HINT = ("后端尚未挂接 /api/mood/* 路由：请合入 work/mood_playlist/patches.json 的 app.py 两处补丁、"
                   "复制 mood_playlist_api.py（及更新版 ui_bridge_api.py）到 bili_music/ 并重启 8766")


def _need_mood_api(r):
    if _is_transport_err(r):
        return r
    e = str((r or {}).get("error") or "")
    if r.get("ok") is not True and (e.startswith("http_error_404") or e.startswith("http_error_405") or e == "non_json_response"):
        return _err("mood_api_unavailable", detail=e, hint=_MOOD_READ_HINT)
    return None


def _trim_songs(items, n=30):
    out = []
    for it in (items or [])[:n]:
        if not isinstance(it, dict):
            continue
        row = {
            "key": _censor(it.get("key"), 40), "title": _censor(it.get("title"), 100),
            "upper": _censor(it.get("upper"), 40), "duration": it.get("duration"),
            "duration_text": it.get("duration_text") or "",
            "folder": _censor(it.get("folder"), 30), "tname": _censor(it.get("tname"), 20),
            "tags": [str(x)[:16] for x in (it.get("tags") or [])][:8],
            "is_ai_cover": bool(it.get("is_ai_cover")), "is_cover": bool(it.get("is_cover")),
            "played": bool(it.get("played")), "play_count": it.get("play_count"),
            "last_played": it.get("last_played") or "",
            "genres": [str(x)[:16] for x in (it.get("genres") or [])][:3],
            "score": it.get("score"),
        }
        if it.get("reason"):
            row["reason"] = _censor(it.get("reason"), 140)
        if it.get("match"):
            row["match"] = [_censor(x, 40) for x in (it.get("match") or [])][:4]
        # W54：在线/本地来源与热度（mood 歌单融合结果）
        if it.get("source") in ("local", "bili"):
            row["source"] = it.get("source")
            row["online"] = bool(it.get("online"))
        if it.get("cover"):
            row["cover"] = _censor(it.get("cover"), 300)
        if it.get("play"):
            row["play"] = int(it.get("play") or 0)
        if it.get("query"):
            row["query"] = _censor(it.get("query"), 40)
        out.append(row)
    return out


def tool_search_songs(args):
    params = {}
    for k in ("query", "artist", "cover", "unplayed", "min_duration", "max_duration", "folder", "limit", "sort"):
        v = args.get(k)
        if v not in (None, ""):
            params[k] = v
    tag = args.get("tag") if args.get("tag") not in (None, "") else args.get("tags")
    if tag not in (None, ""):
        params["tag"] = tag
    if "query" not in params and args.get("q") not in (None, ""):
        params["query"] = args.get("q")
    r = _get("/api/mood/search" + ("?" + urllib.parse.urlencode(params) if params else ""), 20)
    na = _need_mood_api(r)
    if na:
        return na
    if r.get("ok") is not True:
        return _err(r.get("error") or "search_songs_failed", detail=_trim(r))
    return {
        "ok": True, "query": _censor(r.get("query"), 60), "artist": _censor(r.get("artist"), 24),
        "tags": r.get("tags") or [], "cover": r.get("cover"), "unplayed": r.get("unplayed"),
        "count": r.get("count"), "total_matched": r.get("total_matched"),
        "items": _trim_songs(r.get("items"), 30),
        "note": "本地曲库检索（library.json + play_history.db 只读，无网络请求）；tags 由标题/简介/分区/文件夹派生（曲库无 tags 字段）。",
    }


def tool_list_library_facets(args):
    top = _clamp(args.get("top"), 1, 50, 15)
    r = _get("/api/mood/facets?top=%d" % top, 20)
    na = _need_mood_api(r)
    if na:
        return na
    if r.get("ok") is not True:
        return _err(r.get("error") or "library_facets_failed", detail=_trim(r))
    return {k: r.get(k) for k in ("ok", "total", "music_like", "played", "unplayed", "folders", "uppers",
                                  "cats", "tnames", "tags", "keywords", "history", "note") if k in r}


def tool_ui_search_setting(args):
    params = {}
    for k in ("q", "query", "group"):
        if args.get(k) not in (None, ""):
            params[k] = args.get(k)
    r = _get("/api/mood/settings" + ("?" + urllib.parse.urlencode(params) if params else ""), 15)
    na = _need_mood_api(r)
    if na:
        return na
    if r.get("ok") is not True:
        return _err(r.get("error") or "ui_search_setting_failed", detail=_trim(r))
    items = []
    for e in (r.get("items") or [])[:20]:
        if not isinstance(e, dict):
            continue
        items.append({k: e.get(k) for k in ("id", "zh", "group", "value_type", "values", "current", "apply_via",
                                             "pref_key", "mcp_tool", "mcp_args", "commands", "note", "how", "how_get")
                      if e.get(k) not in (None, "")})
    return {"ok": True, "query": _censor(r.get("query"), 40), "group": r.get("group") or "", "count": r.get("count"),
            "total": r.get("total"), "groups": r.get("groups") or [], "items": items,
            "note": "深层设置目录（当前值只读 ui_prefs.json）。改值：apply_via=ui 的用 ui_set_appearance / lyric_style_set / effect_set / ui_set_theme / stage_*（参数见 commands）；apply_via=pref 的用 set_ui_pref（key=pref_key）；mcp_tool 的只能用对应 MCP 工具或 AI 能力面板。"}


def tool_create_mood_playlist(args):
    g = _gate("create_mood_playlist", args)
    if g:
        return g
    body = {}
    for k in ("mood", "artist", "tags", "ai_cover", "unplayed", "limit", "wait"):
        if args.get(k) not in (None, ""):
            body[k] = args.get(k)
    if "tags" not in body and args.get("tag") not in (None, ""):
        body["tags"] = args.get("tag")
    if args.get("apply") is True or args.get("replace_queue") is True:
        body["apply"] = True
        body["allow_apply"] = True  # 已通过 MCP 写闸门（BM_MCP_ALLOW_WRITE=1 / --allow-write）
        if args.get("replace_queue") is True:
            body["replace_queue"] = True
    if args.get("online") is True:
        body["online"] = True
    if args.get("include_non_music") is True:
        body["include_non_music"] = True
    # W54：默认 = 真的调 B 站搜索 + 结合用户口味画像 + 存入本地歌单库（显式传 false 才关）
    for k in ("use_bili_search", "taste", "save_to_library"):
        v = args.get(k)
        if isinstance(v, bool):
            body[k] = v
        elif isinstance(v, str) and v.strip().lower() in ("0", "false", "no", "off"):
            body[k] = False
        else:
            body[k] = True
    r = _post("/api/mood/playlist", body, 60)
    na = _need_mood_api(r)
    if na:
        return na
    if r.get("ok") is not True:
        return _err(r.get("error") or "create_mood_playlist_failed", detail=_trim(r))
    ar = r.get("apply_result") if isinstance(r.get("apply_result"), dict) else None
    if ar:
        ar = {k: ar.get(k) for k in ("ok", "error", "executed", "queued", "ui_id", "hint") if k in ar}
    out = {
        "ok": True, "name": _censor(r.get("name") or "", 40), "interpreted": r.get("interpreted") or {},
        "count": r.get("count"), "requested": r.get("requested"),
        "total_candidates": r.get("total_candidates"), "funnel": r.get("funnel") or {},
        "playlist": _trim_songs(r.get("playlist"), 30),
        "sources": r.get("sources") or {}, "summary_text": _censor(r.get("summary_text") or "", 240),
        "saved": r.get("saved") or {}, "library_playlist": r.get("library_playlist") or {},
        "notes": [_censor(x, 160) for x in (r.get("notes") or [])][:8],
        "suggestion": r.get("suggestion"), "online_candidates": r.get("online_candidates"),
        "applied": bool(r.get("applied")), "apply_result": ar,
        "note": "歌单 = 本地曲库 + 用户口味画像 + B 站搜索在线候选（约 4:1 融合，在线失败自动降级仅本地，见 bili_search/notes）；默认写入本地歌单库（saved/library_playlist）；apply/replace_queue=true 时经 UI 指令桥 playlist_apply 替换播放队列并播放首曲（需前端在线）。",
    }
    bs = r.get("bili_search")
    if isinstance(bs, dict):
        out["bili_search"] = {k: bs.get(k) for k in ("requested", "ok", "queries", "fetched", "used", "filtered", "errors", "note") if k in bs}
    ts = r.get("taste")
    if isinstance(ts, dict):
        out["taste"] = {k: ts.get(k) for k in ("used", "available", "headline", "top_tags", "top_uppers", "liked_count", "hours", "duration_bucket", "account") if k in ts}
    return out


def tool_style_set_mood(args):
    g = _ui_gate("style_set_mood", args)
    if g:
        return g
    mood = str(args.get("mood") or "").strip()[:120]
    preset = str(args.get("preset") or "").strip()[:40]
    if not mood and not preset:
        return _err("missing_mood", hint="mood 需为非空描述（如「五彩斑斓的黑」「高燃炸场」「温柔治愈」「古风」），或 preset 指定预设 id；GET /api/mood/style/presets 可看全部预设")
    body = {"mood": mood, "preset": preset, "apply": args.get("apply") is not False}
    if args.get("wait") is not None:
        body["wait"] = args.get("wait")
    r = _post("/api/mood/style/apply", body, 30)
    na = _need_mood_api(r)
    if na:
        return na
    if r.get("ok") is not True:
        return _err(r.get("error") or "style_apply_failed", detail=_trim(r))
    return {
        "ok": True, "mood": _censor(r.get("mood"), 60), "preset": r.get("preset"), "summary": r.get("summary") or [],
        "changes": r.get("changes") or [], "invalid_steps": r.get("invalid_steps") or [],
        "applied": bool(r.get("applied")), "applied_count": r.get("applied_count"),
        "results": [{k: x.get(k) for k in ("action", "args", "ok", "ui_id", "queued", "executed", "error") if k in x}
                    for x in (r.get("results") or [])][:24],
        "dry_run": bool(r.get("dry_run")), "note": _censor(r.get("note"), 140),
    }


# ---------------------------------------------------------------------------
# 5.5 舞台 / 视觉 / 播放控制（W50 UI 指令桥，前端执行端 = player.html #bmUiBridgeJs）
#   写工具 → POST /api/ui/command 入队（可 wait 等待前端结果）；读工具 → GET /api/ui/state / commands/log
#   参数校验与后端 ui_bridge_api.clean_action 同规则（双层白名单）；未授权时 _ui_gate 直接拒绝且不触网。
# ---------------------------------------------------------------------------
_UI_PRESETS = ("auto", "mv_clean", "gmv_badge", "ktv_stage", "stagger_lr", "immersive_ring", "minimal_side")
_UI_STAGE_PRESETS = ("mv_clean", "gmv_badge", "ktv_stage", "stagger_lr", "immersive_ring", "minimal_side")
_UI_PRESET_LABELS = {
    "mv_clean": "MV 本位 · 克制字（角落小封面 + 底部单行歌词，弱外延）",
    "gmv_badge": "GMV 角标 · 一侧律动（角落角标 + 一侧环形律动 + 居中歌词）",
    "ktv_stage": "K歌主场 · 大字外置封面（大字号居中歌词 + 侧下角封面）",
    "stagger_lr": "左右错开 · 对称分岔（上句左/下句右大字错位，霓虹环）",
    "immersive_ring": "沉浸大封面 · 强外延律动（黑胶大封面居中 + 强环 + 背景流光）",
    "minimal_side": "极简分置 · 左封面右歌词（留白沉稳，弱背景关环绕）",
}
_UI_GENRES = ("duet", "ktv", "edm", "guofeng", "rap", "instrumental", "quiet", "longmix")
_UI_THEMES = ("nebula", "sakura", "ocean", "ember", "crimson", "mood")
_UI_LYRIC_LAYOUTS = ("mv", "lr", "fill")
_UI_LYRIC_SWITCHES = ("sweep", "fade", "pop", "glow", "none")
_UI_APPEAR_VALUES = {
    "cover_mode": ("plain", "vinyl", "cd", "pulse"),
    "fx_cover_mode": ("mv", "plain", "vinyl", "cd", "pulse"),
    "bg_mode": ("default", "mv", "fx", "lyric"),
    "fx_bg_mode": ("solid", "mv", "mvblur", "wallpaper"),
    "auto_hue": ("bool",),
    "lyric_fill_mode": ("accent", "theme", "custom", "invert"),
    "lyric_anim": ("fade", "none", "rise", "blur", "slide"),
    "bg_blur": ("range", 0, 60),
    "ui_trans_anim": ("bool",),
    "motion": ("auto", "on", "reduced", "off"),
    # W52：深层设置补齐（与后端 ui_bridge_api.APPEAR_VALUES 同规则；range 4 元组 = (lo, hi, step)）
    "auto_volume": ("bool",),
    "lyric_stroke": ("range", 0, 20, 0.5),
    "lyric_opacity": ("range", 10, 100, 5),
    "lyric_pos": ("range", 0, 85, 1),
    "lyric_font": ("ktv", "hei", "kai", "li", "yuan", "song"),
    "ui_zoom": ("range", 0.8, 1.3, 0.05),
    "ui_opacity": ("range", 0.5, 1, 0.05),
}
_UI_EFFECT_NAMES = ("beat_shake", "beat_auto", "ring", "bgfx", "danmaku", "danmaku_zone")
_UI_PLAY_ACTIONS = ("play", "pause", "toggle", "next", "prev", "seek", "volume", "mute", "shuffle", "repeat")
_UI_PANELS = ("settings", "stage_auto", "fx_control", "mixer", "monitor", "lyric_console", "look", "gen", "phontr")
_UI_STAGE_PARTS = ("ring", "bgfx", "cover", "lyric")
_UI_ACTION_NAMES = ("stage_set_layout", "stage_auto_set", "stage_genre_config", "lyric_style_set", "ui_set_theme",
                    "ui_set_appearance", "effect_set", "play_control", "search_and_play", "ui_open_panel",
                    "playlist_apply")

UI_READ_TOOLS = ("ui_get_state", "stage_get_state", "ui_get_command_log")
UI_WRITE_TOOLS = ("stage_set_layout", "stage_auto_set", "stage_genre_config", "lyric_style_set", "ui_set_theme",
                  "ui_set_appearance", "effect_set", "play_control", "search_and_play", "ui_open_panel")
UI_TOOL_NAMES = UI_READ_TOOLS + UI_WRITE_TOOLS


def _ui_env_allowed():
    return str(os.environ.get("BM_MCP_ALLOW_UI", "")).strip().lower() not in ("0", "false", "no", "off")


def _ui_gate(tool, args):
    if not _ui_env_allowed():
        return {"ok": False, "error": "denied_ui_disabled", "executed": False, "tool": tool,
                "hint": "UI 指令总闸已关闭（BM_MCP_ALLOW_UI=0）：舞台/视觉/播放控制类工具未入队、未执行。"}
    return _gate(tool, args)


def _ui_invalid(err):
    out = {"ok": False, "error": err[0], "detail": err[1], "executed": False, "hook": "ui_bridge"}
    return out


def _ui_as_bool(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)) and v in (0, 1):
        return bool(v)
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("1", "true", "yes", "on"):
            return True
        if s in ("0", "false", "no", "off"):
            return False
    return None


def _ui_as_num(v, lo=None, hi=None):
    if isinstance(v, bool) or v is None:
        return None
    try:
        f = float(v)
    except Exception:
        return None
    if f != f or f in (float("inf"), float("-inf")):
        return None
    if lo is not None and f < lo:
        return None
    if hi is not None and f > hi:
        return None
    return f


def _ui_clean_overrides(ov):
    if not isinstance(ov, dict):
        return None, ("invalid_overrides", "overrides 需为 {genre: preset}")
    out = {}
    for k, v in list(ov.items())[:16]:
        ks = str(k).strip()
        if ks not in _UI_GENRES:
            return None, ("unknown_genre", ks + " 不在 " + "/".join(_UI_GENRES))
        vs = str(v if v is not None else "").strip()
        if vs in ("", "auto", "reset", "default"):
            continue
        if vs not in _UI_STAGE_PRESETS:
            return None, ("unknown_preset", vs + " 不在 " + "/".join(_UI_STAGE_PRESETS))
        out[ks] = vs
    return out, None


def _ui_clean_tracks(raw):
    """W54：歌单曲目元数据白名单（与后端 ui_bridge_api._clean_tracks 同规则）：[{key,bvid,aid,title,cover,upper,duration}]，最多 50 个。"""
    out, seen = [], set()
    if not isinstance(raw, list):
        return out

    def _i(v):
        try:
            return max(0, int(float(v or 0)))
        except Exception:
            return 0

    def _s(v, n):
        s = "" if v is None else str(v)
        return s.replace("\r", " ").replace("\n", " ").strip()[:n]

    for t in raw[:60]:
        if not isinstance(t, dict):
            continue
        k = str(t.get("key") or t.get("bvid") or "").strip()
        if not k or k in seen or not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", k):
            continue
        seen.add(k)
        out.append({"key": k, "bvid": _s(t.get("bvid") or k, 80), "aid": _i(t.get("aid")),
                    "title": _s(t.get("title") or k, 200), "cover": _s(t.get("cover") or "", 500),
                    "upper": _s(t.get("upper") or "", 100), "duration": _i(t.get("duration"))})
        if len(out) >= 50:
            break
    return out


def _ui_clean(action, args):
    """与后端 ui_bridge_api.clean_action 同规则：返回 (clean_args, (code, detail)|None)。"""
    a = args if isinstance(args, dict) else {}
    act = str(action or "").strip()
    if act == "stage_set_layout":
        preset = str(a.get("preset") or "").strip()
        if preset not in _UI_PRESETS:
            return None, ("unknown_preset", "preset 需为 " + "/".join(_UI_PRESETS))
        return {"preset": preset}, None
    if act == "stage_auto_set":
        out = {}
        if "layout_auto" in a:
            b = _ui_as_bool(a.get("layout_auto"))
            if b is None:
                return None, ("invalid_value", "layout_auto 需为布尔")
            out["layout_auto"] = b
        if "intensity" in a and a.get("intensity") is not None:
            n = _ui_as_num(a.get("intensity"), 0, 2)
            if n is None or int(n) != n:
                return None, ("invalid_value", "intensity 需为 0/1/2")
            out["intensity"] = int(n)
        if "avoid" in a:
            b = _ui_as_bool(a.get("avoid"))
            if b is None:
                return None, ("invalid_value", "avoid 需为布尔")
            out["avoid"] = b
        if a.get("part_auto") is not None:
            pa = a.get("part_auto")
            if not isinstance(pa, dict):
                return None, ("invalid_value", "part_auto 需为 {ring/bgfx/cover/lyric: bool}")
            po = {}
            for k, v in pa.items():
                ks = str(k).strip()
                if ks not in _UI_STAGE_PARTS:
                    return None, ("invalid_value", "part_auto 仅支持 " + "/".join(_UI_STAGE_PARTS))
                b = _ui_as_bool(v)
                if b is None:
                    return None, ("invalid_value", "part_auto." + ks + " 需为布尔")
                po[ks] = b
            if po:
                out["part_auto"] = po
        if "genre_enabled" in a:
            b = _ui_as_bool(a.get("genre_enabled"))
            if b is None:
                return None, ("invalid_value", "genre_enabled 需为布尔")
            out["genre_enabled"] = b
        if "genre_allow_llm" in a:
            b = _ui_as_bool(a.get("genre_allow_llm"))
            if b is None:
                return None, ("invalid_value", "genre_allow_llm 需为布尔")
            out["genre_allow_llm"] = b
        if a.get("genre_overrides") is not None:
            ov, e = _ui_clean_overrides(a.get("genre_overrides"))
            if e:
                return None, e
            out["genre_overrides"] = ov
        if not out:
            return None, ("no_stage_args", "layout_auto/intensity/avoid/part_auto/genre_enabled/genre_allow_llm/genre_overrides 至少一项")
        return out, None
    if act == "stage_genre_config":
        out = {}
        if "enabled" in a:
            b = _ui_as_bool(a.get("enabled"))
            if b is None:
                return None, ("invalid_value", "enabled 需为布尔")
            out["enabled"] = b
        if "allow_llm" in a:
            b = _ui_as_bool(a.get("allow_llm"))
            if b is None:
                return None, ("invalid_value", "allow_llm 需为布尔")
            out["allow_llm"] = b
        if a.get("reset_overrides") is True:
            out["reset_overrides"] = True
        elif a.get("overrides") is not None:
            ov, e = _ui_clean_overrides(a.get("overrides"))
            if e:
                return None, e
            out["overrides"] = ov
        if not out:
            return None, ("no_genre_args", "enabled/allow_llm/overrides/reset_overrides 至少一项")
        return out, None
    if act == "lyric_style_set":
        out = {}
        if a.get("layout") not in (None, ""):
            v = str(a.get("layout")).strip()
            if v not in _UI_LYRIC_LAYOUTS:
                return None, ("invalid_value", "layout 需为 " + "/".join(_UI_LYRIC_LAYOUTS))
            out["layout"] = v
        if a.get("switch") not in (None, ""):
            v = str(a.get("switch")).strip()
            if v not in _UI_LYRIC_SWITCHES:
                return None, ("invalid_value", "switch 需为 " + "/".join(_UI_LYRIC_SWITCHES))
            out["switch"] = v
        for k in ("phonetic", "translate", "trad", "hidden"):
            if k in a and a.get(k) is not None:
                b = _ui_as_bool(a.get(k))
                if b is None:
                    return None, ("invalid_value", k + " 需为布尔")
                out[k] = b
        if a.get("font_scale") is not None:
            n = _ui_as_num(a.get("font_scale"), 0.8, 1.8)
            if n is None:
                return None, ("invalid_value", "font_scale 需为 0.8~1.8")
            out["font_scale"] = round(n, 1)
        if not out:
            return None, ("no_lyric_args", "layout/switch/phonetic/translate/trad/font_scale/hidden 至少一项")
        return out, None
    if act == "ui_set_theme":
        out = {}
        if a.get("theme") not in (None, ""):
            v = str(a.get("theme")).strip().lower()
            if v not in _UI_THEMES:
                return None, ("unknown_theme", "theme 需为 " + "/".join(_UI_THEMES))
            out["theme"] = v
        if a.get("lum") not in (None, ""):
            v = str(a.get("lum")).strip().lower()
            if v not in ("dark", "light"):
                return None, ("unknown_lum", "lum 需为 dark/light")
            out["lum"] = v
        if not out:
            return None, ("no_theme_args", "theme/lum 至少一项")
        return out, None
    if act == "ui_set_appearance":
        k = str(a.get("key") or "").strip()
        if k not in _UI_APPEAR_VALUES:
            return None, ("unknown_appearance_key", "key 需为 " + "/".join(sorted(_UI_APPEAR_VALUES.keys())))
        spec = _UI_APPEAR_VALUES[k]
        v = a.get("value")
        if spec == ("bool",):
            b = _ui_as_bool(v)
            if b is None:
                return None, ("invalid_value", k + " 需为布尔")
            return {"key": k, "value": b}, None
        if spec[0] == "range":
            lo, hi = spec[1], spec[2]
            step = spec[3] if len(spec) >= 4 else 1
            n = _ui_as_num(v, lo, hi)
            if n is None:
                return None, ("invalid_value", "%s 需为 %s~%s 数字" % (k, lo, hi))
            n = round(round(n / step) * step, 4)
            if step >= 1:
                return {"key": k, "value": int(round(n))}, None
            return {"key": k, "value": n}, None
        sv = str(v).strip()
        if sv not in spec:
            return None, ("invalid_value", k + " 可选值：" + "/".join(spec))
        return {"key": k, "value": sv}, None
    if act == "effect_set":
        name = str(a.get("name") or "").strip()
        if name not in _UI_EFFECT_NAMES:
            return None, ("unknown_effect", "name 需为 " + "/".join(_UI_EFFECT_NAMES))
        out = {"name": name}
        if "on" in a and a.get("on") is not None:
            b = _ui_as_bool(a.get("on"))
            if b is None:
                return None, ("invalid_value", "on 需为布尔")
            out["on"] = b
        if a.get("value") is not None and a.get("value") != "":
            if name in ("beat_shake", "beat_auto"):
                n = _ui_as_num(a.get("value"), 0, 1)
                if n is None:
                    return None, ("invalid_value", "value（强度）需为 0~1")
                out["value"] = round(n, 3)
            elif name == "danmaku_zone":
                v = str(a.get("value")).strip()
                if v not in ("band", "stage", "off"):
                    return None, ("invalid_value", "danmaku_zone 的 value 需为 band/stage/off")
                out["value"] = v
            elif name == "ring":
                v = str(a.get("value")).strip()
                if v != "auto" and v != "off" and not re.match(r"^[a-zA-Z0-9_]{1,32}$", v):
                    return None, ("invalid_value", "ring 的 value 需为样式 id / off / auto")
                out["value"] = v
            elif name == "bgfx":
                v = str(a.get("value")).strip()
                if not re.match(r"^[a-zA-Z0-9_]{1,32}$", v):
                    return None, ("invalid_value", "bgfx 的 value 需为样式 id")
                out["value"] = v
            else:
                return None, ("invalid_value", name + " 不支持 value")
        if a.get("alpha") is not None:
            if name != "bgfx":
                return None, ("invalid_value", "alpha 仅 bgfx 支持")
            n = _ui_as_num(a.get("alpha"), 10, 100)
            if n is None:
                return None, ("invalid_value", "alpha 需为 10~100")
            out["alpha"] = int(round(n))
        if a.get("scene") not in (None, ""):
            if name != "beat_shake":
                return None, ("invalid_value", "scene 仅 beat_shake 支持")
            v = str(a.get("scene")).strip()
            if v not in ("home", "fs"):
                return None, ("invalid_value", "scene 需为 home/fs")
            out["scene"] = v
        if name in ("beat_auto", "danmaku", "bgfx") and "on" not in out:
            return None, ("missing_on", name + " 需提供 on（布尔）")
        if name == "danmaku_zone" and "value" not in out:
            return None, ("missing_value", "danmaku_zone 需提供 value（band/stage/off）")
        return out, None
    if act == "play_control":
        ac = str(a.get("action") or "").strip()
        if ac not in _UI_PLAY_ACTIONS:
            return None, ("unknown_play_action", "action 需为 " + "/".join(_UI_PLAY_ACTIONS))
        out = {"action": ac}
        v = a.get("value")
        if ac == "seek":
            n = _ui_as_num(v, 0, 86400)
            if n is None:
                return None, ("invalid_value", "seek 的 value 需为秒数（>=0）")
            out["value"] = n
        elif ac == "volume":
            n = _ui_as_num(v, 0, 1)
            if n is None:
                return None, ("invalid_value", "volume 的 value 需为 0~1")
            out["value"] = round(n, 3)
        elif ac in ("mute", "shuffle"):
            if v is not None:
                b = _ui_as_bool(v)
                if b is None:
                    return None, ("invalid_value", ac + " 的 value 需为布尔（可省略=切换）")
                out["value"] = b
        elif ac == "repeat":
            if v not in (None, ""):
                sv = str(v).strip()
                if sv not in ("all", "one", "off"):
                    return None, ("invalid_value", "repeat 的 value 需为 all/one/off（可省略=循环切换）")
                out["value"] = sv
        return out, None
    if act == "search_and_play":
        q = str(a.get("query") or "").replace("\r", " ").replace("\n", " ").strip()[:100]
        k = str(a.get("key") or "").strip()[:80]
        if k and not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", k):
            return None, ("invalid_key", "key 含非法字符")
        if not q and not k:
            return None, ("missing_query_or_key", "query / key 至少给一个")
        out = {}
        if q:
            out["query"] = q
        if k:
            out["key"] = k
        return out, None
    if act == "playlist_apply":
        # W52：歌单写入播放队列并从第 1 首播放；W54：与后端 ui_bridge_api.clean_action 同规则（tracks/append/start）
        raw = a.get("keys")
        tracks = _ui_clean_tracks(a.get("tracks"))
        if not isinstance(raw, list) and not tracks:
            return None, ("missing_keys", "keys 需为非空曲目 key 数组（最多 50 个）")
        keys = []
        for k in (raw if isinstance(raw, list) else [])[:50]:
            if isinstance(k, (dict, list)) or k is None:
                return None, ("invalid_key", "keys 元素需为曲目 key 字符串")
            ks = str(k).strip()
            if not re.match(r"^[0-9A-Za-z_#\-\.]{1,80}$", ks):
                return None, ("invalid_key", "keys 含非法字符（仅允许字母/数字/_/#/-/.，长度 1~80）")
            if ks not in keys:
                keys.append(ks)
        if not keys and tracks:
            keys = [t["key"] for t in tracks][:50]
        if not keys:
            return None, ("missing_keys", "keys 需为非空曲目 key 数组")
        out = {"keys": keys}
        nm = str(a.get("name") or "").replace("\r", " ").replace("\n", " ").strip()[:40]
        if nm:
            out["name"] = nm
        if tracks:
            by = {t["key"]: t for t in tracks}
            seq = [by[k] for k in keys if k in by]
            if seq:
                out["tracks"] = seq[:50]
        if a.get("append") is True:
            out["append"] = True
        if a.get("start") not in (None, ""):
            n = _ui_as_num(a.get("start"), 0, 49)
            if n is None:
                return None, ("invalid_value", "start 需为 0~49 的整数")
            out["start"] = int(n)
        return out, None
    if act == "ui_open_panel":
        panel = str(a.get("panel") or "").strip()
        if panel not in _UI_PANELS:
            return None, ("unknown_panel", "panel 需为 " + "/".join(_UI_PANELS))
        out = {"panel": panel}
        if "open" in a and a.get("open") is not None:
            b = _ui_as_bool(a.get("open"))
            if b is None:
                return None, ("invalid_value", "open 需为布尔")
            out["open"] = b
        if panel == "monitor" and out.get("open") is False:
            return None, ("panel_close_not_supported", "monitor 面板仅支持打开")
        if a.get("group") not in (None, ""):
            if panel != "settings":
                return None, ("invalid_value", "group 仅 settings 面板支持")
            out["group"] = str(a.get("group") or "").strip()[:24]
        return out, None
    return None, ("unknown_action", "action 不在白名单")


def _ui_unavailable(r):
    """后端未合入 /api/ui/* 路由或不可达 → 统一成清晰错误（不抛栈）。"""
    if _is_transport_err(r):
        return r
    err = str((r or {}).get("error") or "")
    if r.get("ok") is not True and (err.startswith("http_error_404") or err.startswith("http_error_405") or err == "non_json_response" or err.startswith("http_error_5")):
        return {"ok": False, "error": "ui_bridge_unavailable", "hook": "ui_bridge", "detail": err,
                "hint": "后端尚未挂接 /api/ui/* 路由：合入 work/stage_mcp/patches.json 的 app.py 两处补丁、复制 ui_bridge_api.py 到 bili_music/ 并重启 8766；前端需合入 #bmUiBridgeJs 片段。"}
    return None


def _ui_dispatch(action, clean_args, args, default_wait=1.5):
    w = args.get("wait") if isinstance(args, dict) else None
    wait_s = _clampf(w, 0.0, 8.0, default_wait) if w is not None else default_wait
    body = {"action": action, "args": clean_args, "source": "mcp", "session": "mcp"}
    r = _post("/api/ui/command", body, 10)
    un = _ui_unavailable(r)
    if un:
        return un
    if _is_transport_err(r):
        return r
    if r.get("ok") is not True:
        return {"ok": False, "error": r.get("error") or "ui_enqueue_failed", "detail": r.get("detail") or r.get("note") or "",
                "action": action, "hook": "ui_bridge"}
    cid = r.get("id")
    seq = r.get("seq")
    out = {"ok": True, "executed": False, "queued": True, "id": cid, "seq": seq, "action": action, "args": clean_args,
           "frontend_online": bool(r.get("frontend_online")), "wait_sec": wait_s}
    rr = {}
    deadline = time.time() + wait_s
    while True:
        rr = _get("/api/ui/result?id=" + urllib.parse.quote(str(cid or "")), 6)
        if _is_transport_err(rr):
            break
        if rr.get("ok") is True and rr.get("found") is True:
            break
        if time.time() >= deadline:
            break
        time.sleep(0.15)
    if rr.get("ok") is True and rr.get("found") is True:
        cok = bool(rr.get("cmd_ok"))
        out["executed"] = True
        out["queued"] = False
        out["status"] = rr.get("status") or ("done" if cok else "failed")
        out["ok"] = cok
        out["result"] = rr.get("result")
        if not cok:
            out["error"] = str(rr.get("error") or "frontend_command_failed")
        if rr.get("elapsed_ms") is not None:
            out["frontend_elapsed_ms"] = rr.get("elapsed_ms")
        out["note"] = "前端已执行并回写结果（%s）。" % out["status"]
    else:
        out["status"] = (rr.get("status") if rr.get("ok") is True else "queued")
        out["note"] = ("命令已入队（id=%s）。前端%s轮询到后执行；稍后用 ui_get_state / ui_get_command_log 查看结果，或把 wait 调大。"
                       % (cid, "在线，" if r.get("frontend_online") else "近 15s 无心跳（可能未打开播放器页面），"))
    return out


def _ui_run(action, args):
    """写工具统一入口：闸门 → 校验 → 入队(可等待)。"""
    g = _ui_gate(action, args)
    if g:
        return g
    clean, err = _ui_clean(action, args)
    if err:
        return _ui_invalid(err)
    return _ui_dispatch(action, clean, args)


def tool_ui_get_state(args):
    r = _get("/api/ui/state", 8)
    un = _ui_unavailable(r)
    if un:
        return un
    if _is_transport_err(r):
        return r
    if r.get("ok") is not True:
        return {"ok": False, "error": r.get("error") or "ui_state_failed", "detail": r.get("detail") or ""}
    st = r.get("state") if isinstance(r.get("state"), dict) else None
    fresh = bool(r.get("fresh"))
    br = (st or {}).get("bridge") if isinstance((st or {}).get("bridge"), dict) else {}
    out = {"ok": True, "fresh": fresh, "age_ms": r.get("age_ms"), "state_at": r.get("state_at"),
           "pending_commands": r.get("pending"), "bridge_version": r.get("bridge_version"),
           "frontend": {"online": fresh, "session": br.get("session"), "page_hidden": ((st or {}).get("page") or {}).get("hidden"),
                        "cursor": br.get("cursor"), "exec_count": br.get("exec_count"), "last_error": br.get("last_error")}}
    if st:
        out["state"] = {k: st.get(k) for k in ("page", "playing", "paused", "pos", "duration", "volume", "muted", "cur_key",
                                                "title", "upper", "stage", "lyric", "ui", "effects", "panels") if k in st}
    else:
        out["state"] = None
    if not fresh:
        out["note"] = "前端心跳不在线或已过期（>15s）：state 可能为空或为最后一次快照；舞台/视觉/播放写工具仍会入队（保留 180s 待前端上线执行）。"
    else:
        out["note"] = "实时前端状态（心跳 ≤15s）。state.stage.preset=当前舞台布局；state.stage.decision=自动舞台按音乐风格最近决策；state.panels/ui/effects/lyric/playing 为当前界面与播放状态。"
    return out


def tool_stage_get_state(args):
    r = _get("/api/ui/state", 8)
    un = _ui_unavailable(r)
    if un:
        return un
    if _is_transport_err(r):
        return r
    if r.get("ok") is not True:
        return {"ok": False, "error": r.get("error") or "ui_state_failed", "detail": r.get("detail") or ""}
    st = r.get("state") if isinstance(r.get("state"), dict) else None
    fresh = bool(r.get("fresh"))
    stage = (st or {}).get("stage") if isinstance((st or {}).get("stage"), dict) else None
    dec = (stage or {}).get("decision") if isinstance((stage or {}).get("decision"), dict) else None
    out = {"ok": True, "fresh": fresh, "age_ms": r.get("age_ms"), "frontend_online": fresh,
           "stage": stage, "decision": dec,
           "lyric": (st or {}).get("lyric"), "effects": (st or {}).get("effects"), "ui": (st or {}).get("ui"),
           "cur_key": (st or {}).get("cur_key"), "title": (st or {}).get("title"),
           "presets": [{"id": k, "label": _UI_PRESET_LABELS.get(k, k)} for k in _UI_STAGE_PRESETS],
           "preset_auto_option": "auto（清除手动锁定，回到自动推荐：画面识别 + 音乐风格规则）",
           "genres": list(_UI_GENRES)}
    if stage:
        dec = dec or {}
        out["summary"] = {"layout": dec.get("layout") or stage.get("preset") or "", "layoutLabel": dec.get("layoutLabel") or stage.get("presetLabel") or "",
                          "style": dec.get("style") or "", "styleLabel": dec.get("styleLabel") or "", "confidence": dec.get("confidence"),
                          "manualPreset": stage.get("manualPreset") or "", "layoutAuto": stage.get("layoutAuto"), "intensity": stage.get("intensity"),
                          "cover": stage.get("cover"), "ring": stage.get("ring"), "bgfx": stage.get("bgfx"), "lyric": stage.get("lyric")}
    if not fresh:
        out["note"] = "前端心跳不在线或已过期：返回最后一次上报快照；确认播放器页面已打开。" if st else "前端尚未上报状态（state=null）：确认播放器页面已打开且已合入 #bmUiBridgeJs 片段。"
    else:
        out["note"] = "实时舞台状态。手动锁定（manualPreset 非空）优先于音乐风格规则；硬场景约束（内嵌唱片/方形封面/频谱/低清/硬字幕）优先于风格规则。"
    return out


def tool_ui_get_command_log(args):
    limit = _clamp(args.get("limit"), 1, 50, 20)
    r = _get("/api/ui/commands/log?limit=%d" % limit, 8)
    un = _ui_unavailable(r)
    if un:
        return un
    if _is_transport_err(r):
        return r
    if r.get("ok") is not True:
        return {"ok": False, "error": r.get("error") or "ui_log_failed"}
    items = []
    for it in (r.get("items") or [])[:limit]:
        if not isinstance(it, dict):
            continue
        row = {"ev": it.get("ev"), "id": it.get("id"), "at": it.get("at"), "action": it.get("action") or "",
               "source": it.get("source") or ""}
        if it.get("ev") == "command":
            row["args"] = it.get("args")
            row["frontend_online"] = it.get("frontend_online")
            row["status"] = "queued"
        elif it.get("ev") == "result":
            row["ok"] = it.get("ok")
            row["error"] = _censor(it.get("error") or "", 120) if it.get("error") else ""
            row["elapsed_ms"] = it.get("elapsed_ms")
            row["result"] = _trim(it.get("result"), 0, 160)
            row["status"] = "done" if it.get("ok") else "failed"
        else:
            row["status"] = str(it.get("ev") or "")
        items.append(row)
    return {"ok": True, "items": items, "total": r.get("total"), "audit_file_ok": r.get("audit_file_ok"),
            "bridge_version": r.get("bridge_version"),
            "note": "UI 指令桥审计（内存最近 300 条 + ui_commands.jsonl 落盘；含入队/前端执行结果/过期事件）。"}


def tool_stage_set_layout(args):
    return _ui_run("stage_set_layout", args)


def tool_stage_auto_set(args):
    return _ui_run("stage_auto_set", args)


def tool_stage_genre_config(args):
    return _ui_run("stage_genre_config", args)


def tool_lyric_style_set(args):
    return _ui_run("lyric_style_set", args)


def tool_ui_set_theme(args):
    return _ui_run("ui_set_theme", args)


def tool_ui_set_appearance(args):
    return _ui_run("ui_set_appearance", args)


def tool_effect_set(args):
    return _ui_run("effect_set", args)


def tool_play_control(args):
    return _ui_run("play_control", args)


def tool_search_and_play(args):
    return _ui_run("search_and_play", args)


def tool_ui_open_panel(args):
    return _ui_run("ui_open_panel", args)


# ---------------------------------------------------------------------------
# 6. 工具清单（MCP tools/list）
# ---------------------------------------------------------------------------
def _schema(props=None, required=None):
    return {"type": "object", "properties": props or {}, "required": list(required or []), "additionalProperties": True}


def _p(t, desc, **kw):
    d = {"type": t, "description": desc}
    d.update(kw)
    return d


CONFIRM_PROP = _p("boolean", "保留字段（已忽略）：写权限只由服务器端 BM_MCP_ALLOW_WRITE=1 / --allow-write 决定；模型传入 confirm 不生效")

_TOOLS = []


def _tool(name, write, description, inputSchema, handler):
    _TOOLS.append({"name": name, "write": bool(write), "description": description, "inputSchema": inputSchema, "handler": handler})


_tool("app_status", False,
      "[只读] 播放器总体状态：版本/端口、系统负载与监控总览（歌词/识音/缓存统计、GPU 闸门、预生成）、歌词自动配置与缓存数、播放模式、最近一次播放、系统空闲时长。用于「全系统体检」第一步或判断后端是否在跑。",
      _schema({}), tool_app_status)

_tool("get_now_playing", False,
      "[只读] 当前/最近播放的曲目：key、标题、UP、时长、歌词缓存概况与歌词任务状态。无前端播放上下文时，key/标题取自后端最近一次播放记录（monitor play 事件）+ library.json 元数据（playing/position 可能为空）。",
      _schema({"key": _p("string", "可选：指定曲目 key（如 BV1xxxx）；缺省用最近播放")}), tool_get_now_playing)

_tool("get_play_history", False,
      "[只读] 播放流水汇总（play_history.db → /api/playlog）：总播放数/去重曲目/互动数、小时分布与高峰时段、TOP 常听曲目、TOP UP、最近播放。用于「我一般几点听歌」「最近老听什么」「整理常听歌单」。",
      _schema({"limit": _p("integer", "TOP/最近条数 1~100，默认 20", minimum=1, maximum=100),
               "year": _p("integer", "可选：指定年份，缺省当年")}), tool_get_play_history)

_tool("get_lyric", False,
      "[只读] 查看某曲本地歌词缓存状态：是否存在、行数、首句/尾句、是否带时间轴、来源与匹配名，并附带歌词任务/GPU 闸门状态（可选统一生成进度）。缺省 key 用最近播放曲目。只读 lyrics/ 缓存，不触发生成、不写缓存。",
      _schema({"key": _p("string", "可选：曲目 key；缺省用最近播放"),
               "include_task": _p("boolean", "是否附带歌词任务状态，默认 true"),
               "include_gen_status": _p("boolean", "是否附带统一智能生成状态（stage/pct），默认 false")}), tool_get_lyric)

_tool("get_recent_logs", False,
      "[只读] 读取最近 N 条运行日志（moni_log.query_logs，经 assistant_api 脱敏）：时间/类型/名称/状态/耗时/详情。用于排查歌词失败、ASR、识曲、切歌等。",
      _schema({"limit": _p("integer", "1~50，默认 15", minimum=1, maximum=50),
               "kind": _p("string", "逗号分隔：lyric/asr/songid/strip/play/op/sys/func/all，缺省为常用合集"),
               "kw": _p("string", "关键词过滤，可选")}), tool_get_recent_logs)

_tool("get_ui_prefs_summary", False,
      "[只读] 当前界面/歌词/播放关键偏好摘要（主题、模式、歌词字号/显隐/版式、KTV 歌词、注音、翻译、循环/随机、音量、节拍特效、LLM 找词开关等）。只取外观白名单键并脱敏，不含个人列表与曲库记录。",
      _schema({}), tool_get_ui_prefs_summary)

_tool("ai_ability_status", False,
      "[只读] AI 能力总览（/api/ai_ability/status，aiab-2.0）：硬件分档、推荐模型组合、预算档、LLM 选型方案与当前首选、选型顺序与 prefer_local、按需自动加载控制、模型可用性（本地/在线/自定义，不含 Key）、ASR 路由、下载任务、提示。耗时约 1~5s（有短缓存）。",
      _schema({"refresh": _p("boolean", "true 强制绕过缓存重新探测（约 4s）")}), tool_ai_ability_status)

_tool("list_models", False,
      "[只读] 模型清单与可用性：本地模型（端口/是否已启动/文件是否存在/是否启用/角色）、在线模型（是否配置 Key/可用）、自定义 API（名称/模型/可用，不含 Key）。可按 kind 过滤。",
      _schema({"kind": _p("string", "all | local | online | custom，默认 all", enum=["all", "local", "online", "custom"])}), tool_list_models)

_tool("ai_provider_order", False,
      "[只读] 当前模型选型顺序与「优先本地」状态：effective（生效顺序）、default（默认）、saved（用户覆盖）、prefer_local、来源、auto_pick（当前自动选到的模型）、默认顺序与桥接版本。",
      _schema({}), tool_ai_provider_order)

_tool("get_lyric_tools_info", False,
      "[只读] 歌词工具与来源信息：大模型找词供给（llm_lyric_bridge 各 provider 的可用/启用，不含 Key）、默认顺序、歌词自动生成配置（budget/auto_pregen/max_cache_mb/auto_align_on_play）、缓存数量与大小、任务队列与 GPU 闸门。",
      _schema({}), tool_get_lyric_tools_info)

_tool("search_lyrics", False,
      "[只读] 本地找词：按关键词/标题在曲库（library.json）与本地歌词/候选缓存中检索（online=false，不联网抓取），返回命中曲目、是否已有歌词缓存与行数。不给 kw/key 时用最近播放曲目。",
      _schema({"kw": _p("string", "歌名/关键词（也可用 q/title）"),
               "key": _p("string", "可选：直接查该 key 是否已有歌词缓存")}), tool_search_lyrics)

_tool("analyze_user_habits", False,
      "[只读] 用户听歌习惯画像：从播放流水（/api/playlog）与监控日志（op/lyric/play 事件样本）汇总常听曲目、常听 UP、高峰时段与深夜占比、高频操作热点、歌词事件与错误样本，并给出结论 insights。用于设计/选择后续工具组合。",
      _schema({"limit": _p("integer", "TOP 条数 1~100，默认 30", minimum=1, maximum=100)}), tool_analyze_user_habits)

# ---- 写工具 ----
_tool("regenerate_lyric", True,
      "[写·需允许] 重新生成某曲歌词（走自适应歌词引擎 /api/lyric/auto_policy/mcp_regenerate）。mode=auto（默认）：规则高置信直通、疑难才调模型并自动写缓存；smart/refresh 同走自适应全流程；llm_assist：大模型从候选中选句（默认只预览 write=false，write=true 按原候选时间轴写回）。显式指定 provider（如 local_spark_1_7b / online_ling / custom_glm）时严格只用该模型、绝不偷换 deepseek；P0 人工锁定曲受保护不覆盖（locked=true, written=false）。需服务端允许写入（BM_MCP_ALLOW_WRITE=1 或 --allow-write，confirm:true 参数不作数）。",
      _schema({"key": _p("string", "曲目 key（BV 号或 BV号#pN）；缺省用最近播放"),
               "mode": _p("string", "auto（默认，自适应全流程写缓存）| smart | refresh | llm_assist（模型选句，默认预览）", enum=["auto", "smart", "refresh", "llm_assist"], default="auto"),
               "provider": _p("string", "可选模型 id：如 local_spark_1_7b / online_ling / custom_glm / online_deepseek；留空或 auto=自适应自动选择"),
               "write": _p("boolean", "是否写入歌词缓存；缺省：auto/smart/refresh 为 true，llm_assist 为 false（仅预览）"),
               "allow_local_asr": _p("boolean", "是否允许本地 ASR 兜底（较慢）；缺省 auto 模式 true、llm_assist false"),
               "refresh": _p("boolean", "是否强制刷新候选池，默认 false"),
               "budget_sec": _p("number", "全流程预算秒数 20~180，默认 110", minimum=20, maximum=180),
               "wait_sec": _p("number", "兼容参数：同 budget_sec（20~180）", minimum=0, maximum=180),
               "confirm": CONFIRM_PROP}), tool_regenerate_lyric)

_tool("reformat_lyric", True,
      "[写·需允许] 调整歌词版式：font_scale（字号 0.8~1.8）、show（歌词显隐 true/false）、text_align（center/left/right）。字号/显隐经 POST /api/ui_prefs 持久化（下次加载生效）并返回 ui_action 审计；text_align 无后端偏好键，仅以 ui_action 返回、需前端控件消费。需写权限。",
      _schema({"font_scale": _p("number", "歌词字号倍率 0.8~1.8", minimum=0.8, maximum=1.8),
               "show": _p("boolean", "true 显示歌词 / false 隐藏"),
               "text_align": _p("string", "center | left | right", enum=["center", "left", "right"]),
               "confirm": CONFIRM_PROP}), tool_reformat_lyric)

_tool("proofread_lyric", True,
      "[写·需允许·消耗 LLM] 歌词校对：把歌词交给指定或自动解析的大模型做保守校对（署名/广告/错字/重复行）。write=false（默认）只返回建议预览（preview_only=true, written=false）不写缓存；write=true 把原文 before 严格匹配的行写回缓存（保留时间戳，P0 锁定曲拒绝写入 locked=true）。指定 provider 不偷换模型。需服务端允许写入（BM_MCP_ALLOW_WRITE=1 或 --allow-write）。",
      _schema({"key": _p("string", "曲目 key；缺省用最近播放"),
               "max_lines": _p("integer", "检查行数 1~60，默认 40", minimum=1, maximum=60, default=40),
               "provider": _p("string", "可选模型 id（如 local_spark_1_7b / online_ling / custom_glm / online_deepseek）；缺省或 auto 自动解析"),
               "write": _p("boolean", "true 应用校对修改到缓存（仅原文匹配成功的行）；false（默认）只出预览不写缓存", default=False),
               "confirm": CONFIRM_PROP}), tool_proofread_lyric)

_tool("lyric_auto_status", False,
      "[只读] 歌词自适应策略与模型参与状态：LLM 门控预算档（budget）与媒体算力预算（media_budget / media_policy，含 ASR 实际选用模型+设备+精度+beam 和自动人声分离档位及原因）、开关、隐私模式、硬件/网络档位、provider 状态；传 key 时附带该曲锁定/行数/最近任务状态。",
      _schema({"key": _p("string", "可选：曲目 key（BV 号），传入后返回该曲锁定与歌词缓存状态"),
               "probe": _p("boolean", "true 时强制重新探活网络/在线端点（较慢），默认 false 用缓存", default=False)}),
      tool_lyric_auto_status)

_tool("set_lyric_auto_policy", True,
      "[写·需允许] 设置歌词自适应策略与非 LLM 媒体算力预算：budget=LLM 门控预算（POST /config）；media_budget=ASR 与人声分离媒体预算（POST /media_policy：auto 自动择优 / eco Small+CPU / balanced Small+GPU+MDX / quality Turbo+RoFormer）；enabled 开关零操作自动生成，privacy_mode=true 仅用本地模型。二者可单独传其一。需服务端允许写入（BM_MCP_ALLOW_WRITE=1 或 --allow-write）。",
      _schema({"budget": _p("string", "LLM 门控预算档：auto（系统自适应，推荐）| eco | balanced | quality", enum=list(BUDGETS)),
               "media_budget": _p("string", "非 LLM 媒体模型预算（ASR 与人声分离）：auto（默认，按硬件自动选模型与设备）| eco（Small 纯 CPU）| balanced（Small GPU + MDX）| quality（Turbo GPU + RoFormer）", enum=list(BUDGETS)),
               "enabled": _p("boolean", "true 开启默认零操作自适应歌词策略 / false 关闭"),
               "privacy_mode": _p("boolean", "true 隐私模式：禁止在线模型，只用本地已运行模型与规则"),
               "confirm": CONFIRM_PROP}), tool_set_lyric_auto_policy)

_tool("set_ai_budget", True,
      "[写·需允许] 切换 AI 预算档：auto / eco / balanced / quality（影响网关显存上限与模型档位，持久化到 prefs 与 gateway_config）。需写权限。",
      _schema({"budget": _p("string", "auto | eco | balanced | quality", enum=list(BUDGETS)),
               "confirm": CONFIRM_PROP}, required=["budget"]), tool_set_ai_budget)

_tool("set_prefer_local", True,
      "[写·需允许] 开关「优先本地模型（省在线费用）」：开启后本地前置并屏蔽付费在线（DeepSeek/Ling），关闭恢复原顺序与在线可用。对应 POST /api/ai_ability/prefs {prefer_local}。需写权限。",
      _schema({"on": _p("boolean", "true 开启 / false 关闭，默认 true"),
               "confirm": CONFIRM_PROP}), tool_set_prefer_local)

_tool("set_provider_order", True,
      "[写·需允许] 设置模型选型顺序（POST /api/ai_ability/prefs {provider_order}）。order 为 provider id 数组（来自 list_models/ai_provider_order）；reset=true 恢复默认。会校验 id 是否存在。需写权限。",
      _schema({"order": {"type": "array", "items": {"type": "string"}, "description": "按优先级排列的 provider id，如 [\"local_qwen35_2b\",\"online_deepseek\"]"},
               "reset": _p("boolean", "true 恢复默认顺序（忽略 order）"),
               "confirm": CONFIRM_PROP}), tool_set_provider_order)

_tool("deploy_recommended_models", True,
      "[写·需允许·重] 按推荐方案一键部署本地模型（POST /api/ai_ability/deploy_recommended）：start=primary|all|none，allow_download 允许后台下载白名单模型（单个 ≤6GB）。会启动白名单 llama-server（18101–18104/18201–18204）。需写权限。",
      _schema({"start": _p("string", "primary（推荐主模型）| all | none，默认 primary", enum=["primary", "all", "none"]),
               "allow_download": _p("boolean", "缺失模型是否允许后台下载白名单文件，默认 true"),
               "confirm": CONFIRM_PROP}), tool_deploy_recommended_models)

_tool("test_ai_services", True,
      "[写·需允许·探测] 一键测试 AI 服务（POST /api/ai_ability/test_all）：检查 llama-server/模型目录/本地端口/在线 API /models/ASR/人声分离等，只读探测，不 chat、不消耗 token、不启动进程；会话级状态可能更新。需写权限。",
      _schema({"online": _p("boolean", "是否联网探测在线 API，默认 true"),
               "confirm": CONFIRM_PROP}), tool_test_ai_services)

_tool("load_local_model", True,
      "[写·需允许] 启动/停止/测试本地模型（经 /api/lyric/auto_policy/mcp_model_action）：action=deploy（启动白名单模型）、ensure（确保可用：若本地端口如 Spark 18205 已监听直接复用返回 already_running=true，绝不重复拉起进程）、undeploy、test（连通测试）。在线/自定义 API 仅支持 test。需写权限。",
      _schema({"id": _p("string", "本地模型 pid（见 list_models.local_models[].pid），如 local_qwen35_2b"),
               "action": _p("string", "deploy | undeploy | test | ensure，默认 deploy", enum=["deploy", "undeploy", "test", "ensure"], default="deploy"),
               "confirm": CONFIRM_PROP}, required=["id"]), tool_load_local_model)

_tool("set_ui_pref", True,
      "[写·需允许] 写入少量白名单界面偏好（POST /api/ui_prefs）：歌词字号/显隐、主题、翻译/注音开关、循环/随机、歌词栏模式、KTV 歌词、封面/背景模式、音量/偏移等。key+value 或 prefs:{...}。不提供曲库/账号/记录类偏好。需写权限。",
      _schema({"key": _p("string", "偏好键（见 allowed）"),
               "value": _p("string", "值（数字/布尔/枚举，按服务端校验）"),
               "prefs": _p("object", "可选：一次写多个 {键:值}"),
               "confirm": CONFIRM_PROP}), tool_set_ui_pref)

_tool("ask_assistant", True,
      "[写·需允许] 把自然语言请求转发给播放器内置 AI 助手（POST /api/assistant/chat，仅本机回环）：由播放器自己的模型解析为工具调用并执行。allow_control=false（默认推荐）只执行只读工具并给建议；allow_control=true 才允许执行操作类工具（此模式需写权限）。provider 可选（如 custom_glm / online_deepseek）。",
      _schema({"message": _p("string", "用户原话（<=2000 字）"),
               "provider": _p("string", "可选：助手模型 id（如 custom_glm / online_deepseek / local_qwen35_2b）；缺省自动"),
               "allow_control": _p("boolean", "是否允许助手执行操作类工具，默认 false（true 需写权限）"),
               "key": _p("string", "可选：当前曲 key（用于填充助手上下文）"),
               "title": _p("string", "可选：当前曲标题"),
               "session_id": _p("string", "可选：会话 id"),
               "context": _p("object", "可选：助手上下文（curKey/title/scene/time/duration/playing/lyric_lines_count/lyric_lines）"),
               "confirm": CONFIRM_PROP}), tool_ask_assistant)

# ---- 舞台 / 视觉 / 播放控制（W50 新增：只读 3 + 写 10） ----
_tool("ui_get_state", False,
      "[只读] 播放器前端实时状态（前端 #bmUiBridgeJs 心跳缓存，GET /api/ui/state）：是否在线/心跳年龄、当前播放（playing/pos/volume/muted/cur_key/title）、舞台（当前布局 preset/自动开关/强度/封面/环绕/背景/风格决策）、歌词（版式/切换特效/字号/注音/翻译/繁简/显隐）、界面（主题 theme/lum/背景模式/封面形态/模糊/动效档）、特效（动效抖动 beat/弹幕开关/弹幕区）、已打开面板。用于执行任何视觉/播放控制前后确认现状。",
      _schema({}), tool_ui_get_state)

_tool("stage_get_state", False,
      "[只读] 舞台画面专用状态（GET /api/ui/state 的 stage 切片）：当前舞台布局（mv_clean/gmv_badge/ktv_stage/stagger_lr/immersive_ring/minimal_side）、手动锁定、自动导演开关、强度 0/1/2、封面/环绕/背景/歌词四维参数、getStageDecision 决策（style 风格、layout、w21Profile、confidence 置信度、reasons 依据、blockedBy 硬约束）。并附 6 套预设说明与 8 类音乐风格列表。",
      _schema({}), tool_stage_get_state)

_tool("ui_get_command_log", False,
      "[只读] UI 指令桥审计日志（GET /api/ui/commands/log）：最近 N 条入队/前端执行结果/过期事件（id、action、args、ok、error、elapsed_ms、frontend_online）。用于确认某条舞台/视觉/播放控制指令是否真的被前端执行。",
      _schema({"limit": _p("integer", "最近条数 1~50，默认 20", minimum=1, maximum=50)}), tool_ui_get_command_log)

_tool("stage_set_layout", True,
      "[写·需允许] 切换舞台布局预设（入队 /api/ui/command → 前端 __bmStageAuto.setPreset）：auto=清除手动锁定回到自动推荐（画面识别+音乐风格规则）；或固定 6 套之一 mv_clean（MV本位·克制字）/ gmv_badge（GMV角标·一侧律动）/ ktv_stage（K歌大字外置封面）/ stagger_lr（左右错开对称分岔）/ immersive_ring（沉浸黑胶大封面强律动）/ minimal_side（极简分置·左封面右歌词）。默认 wait=1.5s 等前端执行结果。需写权限。",
      _schema({"preset": _p("string", "auto | mv_clean | gmv_badge | ktv_stage | stagger_lr | immersive_ring | minimal_side", enum=list(_UI_PRESETS)),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5（0=只入队不等）", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}, required=["preset"]), tool_stage_set_layout)

_tool("stage_auto_set", True,
      "[写·需允许] 调自动舞台导演（入队 /api/ui/command → 前端 __bmStageAuto / __bmStageGenre）：layout_auto 自动按画面+风格切舞台开关、intensity 自动挡强度 0低/1标准/2高、avoid 封面避让开关、part_auto 四子项自动开关{ring,bgfx,cover,lyric}、genre_enabled 按音乐风格选舞台开关、genre_allow_llm 低置信时允许小模型复核（默认关）、genre_overrides 风格→舞台手动覆盖（如 {\"edm\":\"ktv_stage\"}）。至少一项。需写权限。",
      _schema({"layout_auto": _p("boolean", "自动按画面识别/音乐风格切换舞台布局（手动锁项不动）"),
               "intensity": _p("integer", "自动挡画面强度：0 低(收敛) | 1 标准 | 2 高(丰富)", minimum=0, maximum=2),
               "avoid": _p("boolean", "封面与人物/内嵌元素/硬字幕/可见歌词避让开关"),
               "part_auto": _p("object", "分项自动开关 {ring?:bool, bgfx?:bool, cover?:bool, lyric?:bool}"),
               "genre_enabled": _p("boolean", "按音乐风格选舞台总开关（默认开）"),
               "genre_allow_llm": _p("boolean", "低置信时是否允许外部小模型复核风格（默认 false，零成本）"),
               "genre_overrides": _p("object", "风格→舞台手动覆盖 {duet/ktv/edm/guofeng/rap/instrumental/quiet/longmix: 预设id 或 auto}"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}), tool_stage_auto_set)

_tool("stage_genre_config", True,
      "[写·需允许] 配置「自动舞台按音乐风格选」（入队 /api/ui/command → 前端 __bmStageGenre.setConfig，持久化 localStorage bm_stageauto_genre_v1 并立即按当前曲重算）：enabled 总开关、allow_llm 低置信小模型复核开关（默认关）、overrides 风格→舞台覆盖、reset_overrides 清空覆盖。返回配置与最新 getStageDecision。需写权限。",
      _schema({"enabled": _p("boolean", "音乐风格规则总开关（默认 true）"),
               "allow_llm": _p("boolean", "低置信（<0.6）且无命中时是否建议外部小模型复核（默认 false；仅标记 llmSuggested，本工具不调用模型）"),
               "overrides": _p("object", "风格→舞台覆盖表 {genre: 预设id|auto}"),
               "reset_overrides": _p("boolean", "true 清空全部覆盖（忽略 overrides）"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}), tool_stage_genre_config)

_tool("lyric_style_set", True,
      "[写·需允许] 调整歌词版式与样式（入队 /api/ui/command → 前端 __bmKtvLyric / __bmLyricUnified / #rngLyricScale）：layout KTV 大字版式 mv(KTV MV双行)|lr(左右双栏大字)|fill(巨幕居中)、switch 换句特效 sweep逐字卡拉OK|fade整句淡入|pop弹跳|glow霓虹辉光|none硬切、phonetic 注音、translate 翻译、trad 繁简转换、font_scale 字号 0.8~1.8、hidden 隐藏/显示歌词。至少一项。需写权限。",
      _schema({"layout": _p("string", "mv | lr | fill", enum=list(_UI_LYRIC_LAYOUTS)),
               "switch": _p("string", "sweep | fade | pop | glow | none", enum=list(_UI_LYRIC_SWITCHES)),
               "phonetic": _p("boolean", "注音开关"),
               "translate": _p("boolean", "翻译开关"),
               "trad": _p("boolean", "繁简转换开关"),
               "font_scale": _p("number", "歌词字号倍率 0.8~1.8（0.1 档）", minimum=0.8, maximum=1.8),
               "hidden": _p("boolean", "true 隐藏歌词 / false 显示歌词"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}), tool_lyric_style_set)

_tool("ui_set_theme", True,
      "[写·需允许] 切换界面主题与亮暗（入队 /api/ui/command → 前端点既有主题芯片 #lookThemeChips/#lookLumChips）：theme nebula(星夜)|sakura(樱粉)|ocean(海盐)|ember(暖金)|crimson(绯红)|mood(随歌情绪)；lum dark(暗)|light(亮)。至少一项。需写权限。",
      _schema({"theme": _p("string", "nebula | sakura | ocean | ember | crimson | mood", enum=list(_UI_THEMES)),
               "lum": _p("string", "dark | light", enum=["dark", "light"]),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}), tool_ui_set_theme)

_tool("ui_set_appearance", True,
      "[写·需允许] 调整单项外观（入队 /api/ui/command → 前端既有控件 change/input）：key 白名单 cover_mode 首页封面 plain|vinyl|cd|pulse、fx_cover_mode 全屏封面 mv|plain|vinyl|cd|pulse、bg_mode 网页背景 default|mv|fx|lyric、fx_bg_mode 全屏背景 solid|mv|mvblur|wallpaper、auto_hue 自动色调背景 bool、lyric_fill_mode 歌词填色 accent|theme|custom|invert、lyric_anim 歌词切句动效 fade|none|rise|blur|slide、bg_blur 毛玻璃模糊 0~60、ui_trans_anim 切换过渡动画 bool、motion 动效档 auto|on|reduced|off；W52 深层设置：auto_volume 自动音量(响度平衡) bool、lyric_stroke 歌词描边粗细 0~20px(0.5档)、lyric_opacity 歌词不透明度 10~100、lyric_pos 歌词上下位置 0~85、lyric_font 歌词字体 ktv|hei|kai|li|yuan|song、ui_zoom 界面缩放 0.8~1.3(0.05档)、ui_opacity 界面透明度 0.5~1(0.05档)。不知道用哪个键/当前值：先调 ui_search_setting。需写权限。",
      _schema({"key": _p("string", "外观键（见描述）", enum=sorted(_UI_APPEAR_VALUES.keys())),
               "value": _p("string", "值（布尔/数字/枚举，按 key 校验；例 cover_mode=vinyl、bg_blur=36、motion=off）"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}, required=["key", "value"]), tool_ui_set_appearance)

_tool("effect_set", True,
      "[写·需允许] 开关/调节画面特效（入队 /api/ui/command → 前端 __bmCoverFxW21 / __bmW15E / __bmDmBridge）：name=beat_shake 动次打次动效抖动（on 开/关、value 强度 0~1、scene home|fs）、beat_auto 动效自动挡（on、value 强度）、ring 外圈环绕律动（on=false 或 value=off 关闭；value=样式id 如 mc_ring/ncs_neon/audio_smooth；value=auto 恢复自动）、bgfx 舞台背景律动（on、value 样式、alpha 10~100）、danmaku 弹幕总开关（on）、danmaku_zone 弹幕区 band|stage|off（value）。需写权限。",
      _schema({"name": _p("string", "beat_shake | beat_auto | ring | bgfx | danmaku | danmaku_zone", enum=list(_UI_EFFECT_NAMES)),
               "on": _p("boolean", "开/关（beat_shake/beat_auto/ring/bgfx/danmaku 用）"),
               "value": _p("string", "beat_shake/beat_auto: 强度 0~1；ring/bgfx: 样式 id 或 off/auto；danmaku_zone: band|stage|off"),
               "alpha": _p("integer", "仅 bgfx：背景律动透明度 10~100", minimum=10, maximum=100),
               "scene": _p("string", "仅 beat_shake：home（首页封面）| fs（全屏舞台）", enum=["home", "fs"]),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}, required=["name"]), tool_effect_set)

_tool("play_control", True,
      "[写·需允许] 播放控制（入队 /api/ui/command → 前端 #btnPlay/#btnPrev/#btnNext/#vol/#btnMute/#btnShuffle/#btnRepeat 或 audio 元素）：action=play|pause|toggle|next|prev|seek(value 秒)|volume(value 0~1)|mute(value 可选布尔，省略=切换)|shuffle(value 可选布尔，省略=切换)|repeat(value 可选 all|one|off，省略=循环切换)。需写权限。",
      _schema({"action": _p("string", "play | pause | toggle | next | prev | seek | volume | mute | shuffle | repeat", enum=list(_UI_PLAY_ACTIONS)),
               "value": _p("string", "seek: 秒数(>=0)；volume: 0~1；mute/shuffle: 可选布尔；repeat: 可选 all|one|off"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}, required=["action"]), tool_play_control)

_tool("search_and_play", True,
      "[写·需允许] 找歌并播放（入队 /api/ui/command → 前端在本地曲库 byKey 中按标题/UP 匹配后 __bmMain.replaceQueuePlay 播放）：query 歌名/关键词（模糊匹配，返回 matchedBy 与 alternatives 备选），或直接给 key（曲目 key，如 BV1xxxx）。找不到时返回 not_found + suggestions 前 5 个候选，不改变当前播放。需写权限。",
      _schema({"query": _p("string", "歌名/标题/UP 关键词（≤100 字）"),
               "key": _p("string", "可选：直接指定曲目 key（如 BV1xxxx）"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}), tool_search_and_play)

_tool("ui_open_panel", True,
      "[写·需允许] 打开/关闭界面面板（入队 /api/ui/command → 前端既有入口，适配 W72 一级菜单）：panel=settings 设置面板（open=false 关闭；group 可选 appearance 等）、stage_auto 舞台自动风格弹窗、fx_control 特效控制面板、mixer 调音台、monitor 监控台（仅支持打开）、look 歌词外观一级面板、gen 歌词内容生成一级面板（含一键智能生成与自适应策略状态）、phontr 注音·译文一级面板；兼容旧值 lyric_console 会幂等打开 W72 歌词内容生成（gen）面板（不再点击已隐藏的旧 #bmLyricConsoleBtn）。需写权限。",
      _schema({"panel": _p("string", "settings | stage_auto | fx_control | mixer | monitor | look | gen | phontr | lyric_console(映射到 gen)", enum=list(_UI_PANELS)),
               "open": _p("boolean", "true 打开（默认）/ false 关闭（monitor 不支持关闭）"),
               "group": _p("string", "仅 settings：打开时定位的分组（如 appearance）"),
               "wait": _p("number", "等待前端执行结果的秒数 0~8，默认 1.5", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}, required=["panel"]), tool_ui_open_panel)

# ---- W52 新增：情绪歌单 / 曲库检索 / 审美预设 / 深层设置（只读 3 + 写 2） ----
_tool("search_songs", False,
      "[只读] 检索本地曲库（library.json + play_history.db 只读，无网络请求）：按关键词 query、歌手 artist（含「阿梓」等别名与 UP 主名）、派生标签 tag（古风/戏腔/AI翻唱/翻唱/电音/DJ/纯音乐/二次元/说唱/摇滚/甜/emo/高燃…）、翻唱类型 cover=any|ai|human（ai=仅 AI 翻唱）、是否听过 unplayed=true(没听过)/false(听过)、时长区间、文件夹 folder 过滤；返回 key/标题/UP/时长/分区/派生标签/是否 AI 翻唱/是否听过/播放次数/最后播放/最近推荐主题/命中原因。用于「想听阿梓的歌」「没听过的 AI 翻唱」「古风有哪些」等找歌需求。",
      _schema({"query": _p("string", "关键词（歌名/歌手/描述，≤80 字）"),
               "artist": _p("string", "歌手/UP 名或别名（如 阿梓 / 路边墨缇斯）"),
               "tag": _p("string", "逗号分隔标签：古风/戏腔/AI翻唱/翻唱/电音/DJ/纯音乐/二次元/ACG/说唱/摇滚/甜/元气/emo/高燃/战歌/治愈/怀旧/运动/专注/通勤/现场"),
               "cover": _p("string", "any | ai（仅 AI 翻唱）| human（排除 AI 翻唱）", enum=["any", "ai", "human"], default="any"),
               "unplayed": _p("boolean", "true 只要没听过的 / false 只要听过的（play_history.db 有播放记录=听过）"),
               "min_duration": _p("integer", "最短时长（秒）"),
               "max_duration": _p("integer", "最长时长（秒）"),
               "folder": _p("string", "文件夹名包含关键词（如 音乐 / 默认收藏夹 / 二次元）"),
               "limit": _p("integer", "1~50，默认 10", minimum=1, maximum=50),
               "sort": _p("string", "relevance | short | long | plays", enum=["relevance", "short", "long", "plays"])}),
      tool_search_songs)

_tool("list_library_facets", False,
      "[只读] 曲库统计画像：总数/音乐类/已听/未听；文件夹、UP 主、分区、派生标签 TOP 计数；关键词命中统计（阿梓/AI翻唱/阿梓/翻唱/古风/戏腔/电音/DJ/纯音乐/钢琴/日语/二次元/高燃/emo/甜/说唱/摇滚/粤语/live/现场，各含 total/unplayed/played）；播放历史主题（src：高燃战歌/古风国风/电子电音…）分布。用于判断某歌手/类型在本地有没有数据、再决定找歌或说明原因。",
      _schema({"top": _p("integer", "TOP 条数 1~50，默认 15", minimum=1, maximum=50)}), tool_list_library_facets)

_tool("ui_search_setting", False,
      "[只读] 搜索「深层设置」目录：给中文说法（如 自动音量 / 毛玻璃 / 弹幕 / 律动 / 歌词描边 / 歌词字号 / 自动舞台 / 封面形态 / 界面缩放 / 主题 / 署名行 / 翻译显示 / 音画偏移）返回匹配设置项：id、中文名、分组、取值类型/范围、当前值（只读 ui_prefs.json，部分项实时值需 ui_get_state/stage_get_state）、apply_via（ui=用 ui_set_appearance/lyric_style_set/effect_set/ui_set_theme/stage_* 调，参数见 commands；pref=用 set_ui_pref 写白名单偏好键；mcp_tool=只能由对应 MCP 工具/AI 能力面板调）。不知道用户说的设置在哪/用哪个工具时先调它。",
      _schema({"q": _p("string", "中文/键名关键词，如 自动音量 / 毛玻璃 / 弹幕 / 歌词描边 / 缩放；留空列出全部"),
               "group": _p("string", "可选分组过滤：外观/主题 | 歌词 | 舞台/律动 | 特效/弹幕 | 播放/音量 | 偏好（持久化） | AI 能力")}),
      tool_ui_search_setting)

_tool("create_mood_playlist", True,
      "[写·需允许] 情绪/场景/喜好歌单（W54 增强）：给用户原话或结构化条件（mood 如「今天心情很亢奋」「想放松」「古风」「没听过的 AI 翻唱」「你喜欢什么歌给我来个20首」；artist 如 阿梓；tags；ai_cover true=只要 AI 翻唱；unplayed true=只要没听过的；limit 1~30 默认 10），内部解析歌手/标签/未听过/AI翻唱/情绪（亢奋→高燃/战歌/电音/DJ/EDM…；放松→抒情/治愈/轻音乐…），本地曲库 library.json + play_history.db 检索打分 → 结合用户口味画像（use_bili_search/taste 默认 true）→ 真的调用 B 站搜索（在线只读，按约 4:1 融合本地/在线，失败自动降级仅本地并在 notes 说明）→ 返回曲目（每条含 source=local|bili、BV、UP、时长、封面、入选理由）+ name/summary_text/sources/bili_search/taste；默认 save_to_library=true 写入本地歌单库 local_playlists.json（底栏「列表 → 本地歌单」可回看，结果 saved/library_playlist）；apply=true 或 replace_queue=true 时经 UI 指令桥动作 playlist_apply 替换播放队列并播放首曲（前端在线才执行，界面歌单卡片同步显示已应用）。找不到时给解释与放宽建议（online=true 保留旧在线候选字段）。需写权限（BM_MCP_ALLOW_WRITE=1 / --allow-write）。；写权限白名单：只能写「情绪歌单」（lp_mood_* / 名称以「情绪歌单」开头），用户自建歌单与收藏夹对 AI 只读（可读/可播放/可入队，删除与改名一律拒绝）",
      _schema({"mood": _p("string", "情绪/场景/需求原话（如「今天心情很亢奋，想听阿梓的歌和没听过的 AI 翻唱」「想放松」「古风」「你喜欢什么歌给我来个20首」）"),
               "artist": _p("string", "可选：歌手/UP/别名（如 阿梓）"),
               "tags": _p("string", "可选：逗号分隔标签（古风/戏腔/AI翻唱/电音/纯音乐…）"),
               "ai_cover": _p("boolean", "可选：true 只要 AI 翻唱 / false 排除 AI 翻唱"),
               "unplayed": _p("boolean", "可选：true 只要没听过的 / false 只要听过的"),
               "limit": _p("integer", "1~30，默认 10（也可在 mood 里写「N 首」）", minimum=1, maximum=30),
               "apply": _p("boolean", "默认 false；true=把歌单写入播放队列并播放首曲（经 UI 指令桥 playlist_apply）"),
               "replace_queue": _p("boolean", "默认 false；true 等价于 apply=true（把这份歌单切进播放队列）"),
               "use_bili_search": _p("boolean", "默认 true：调用 B 站搜索并融合在线候选（失败自动降级仅本地）；false=只用本地曲库"),
               "taste": _p("boolean", "默认 true：结合用户口味画像（播放足迹/点赞投币收藏/常听UP/常听时段/B站账号资料）"),
               "save_to_library": _p("boolean；仅「情绪歌单」可写，用户自建歌单/收藏夹只读", "默认 true：把生成结果写入本地歌单库 local_playlists.json（可回看/播放）"),
               "wait": _p("number", "apply=true 时等待前端执行秒数 0~8，默认 0（只入队）", minimum=0, maximum=8),
               "online": _p("boolean", "兼容旧参数：为空时附带旧在线候选字段（默认 false；W54 起 B 站搜索默认开启）"),
               "confirm": CONFIRM_PROP}), tool_create_mood_playlist)

_tool("style_set_mood", True,
      "[写·需允许] 审美/氛围预设（模糊感受→具体视觉设置组合）：mood 传「五彩斑斓的黑」「赛博朋克」「高燃炸场」「温柔治愈」「古风」「深夜 emo」「极简专注」「甜/少女心」「复古怀旧」「清爽海风」「KTV聚会」「恢复默认」等；服务端映射为一组既有 UI 桥动作（ui_set_theme / ui_set_appearance / stage_set_layout / stage_auto_set / effect_set / lyric_style_set，例：五彩斑斓的黑 = 星夜深色+纯黑底+自动色调+情绪色填词+霓虹圆环 ncs_neon+虹彩流体律动 gpt_iris_fluid+抖动/自动拍+左右错开+霓虹辉光歌词），逐条白名单校验后入队（apply 默认 true；apply=false 只预览），返回 summary 与逐项 results（ui_id/是否已入队/是否已执行）。不知道有哪些预设时先 POST /api/mood/style/presets 或直接传常见说法。需写权限。",
      _schema({"mood": _p("string", "审美/氛围描述（如「五彩斑斓的黑」「温柔治愈」）"),
               "preset": _p("string", "可选：直接指定预设 id（kaleido_black/cyberpunk/hype/soft_heal/guofeng_ink/midnight_emo/minimal_focus/sweet_pink/retro_warm/ocean_breeze/ktv_party/reset_default）"),
               "apply": _p("boolean", "默认 true 执行；false 只返回将应用的设置项（dry-run）"),
               "wait": _p("number", "等待前端执行秒数 0~8，默认 0（只入队，前端轮询到后按顺序执行）", minimum=0, maximum=8),
               "confirm": CONFIRM_PROP}), tool_style_set_mood)

TOOLS = _TOOLS
TOOL_MAP = {t["name"]: t for t in TOOLS}


def _public_tool(t):
    d = {"name": t["name"], "description": t["description"], "inputSchema": t["inputSchema"]}
    ann = {"readOnlyHint": not t["write"], "destructiveHint": False,
           "idempotentHint": not t["write"], "openWorldHint": False}
    d["annotations"] = ann
    return d


# ---------------------------------------------------------------------------
# 6b. 多层 Skill（W56）：prompts/list & prompts/get 注册 L0 路由卡 + 8 个 L1 场景 Skill + 28 个 L2 子场景 Skill
#     源与助手侧同源：skills/*.json（BM_SKILLS_DIR 可覆盖；默认 <mcp_server_bili.py 同级>/skills）。
#     Feature flag BM_W56_SKILLS（默认 0）：关闭时 prompts/list 仍返回 {"prompts":[]}、prompts/get 仍 -32601（零回归）；
#     开启（1/on 或按场景如 lyric,ui.mv）后按启用场景暴露 Skill；prompts/get 取对应 Skill 文本后再选工具。
#     另提供可选场景工具子集闸门（需 BM_W56_SKILLS 开启）：BM_MCP_SCENE_SCOPE=<scene>[.<sub>] 时 tools/list 只暴露
#     该场景子集、tools/call 拒绝子集外工具（-32602 + tool_out_of_scene）；默认不设 = 41 工具全量 + tools/call 行为不变。
def _skills_mod():
    try:
        import skill_router as _sr  # type: ignore
        return _sr
    except Exception:
        return None


def _mcp_skills_enabled(scene=None, sub_scene=None):
    """BM_W56_SKILLS 是否启用（scene=None 问总闸）；skill_router 缺失/异常 → False（保持旧行为）。"""
    sr = _skills_mod()
    if sr is None:
        return False
    try:
        return bool(sr.skills_enabled(scene, sub_scene))
    except Exception:
        return False


def _mcp_scene_scope():
    """解析 BM_MCP_SCENE_SCOPE（如 lyric / ui.mv / playlist.mood_bili）；未开启/未设置/非法返回 None。"""
    if not _mcp_skills_enabled():
        return None
    raw = str(os.environ.get("BM_MCP_SCENE_SCOPE") or "").strip().lower()
    if not raw:
        return None
    sr = _skills_mod()
    if sr is None:
        return None
    try:
        scene, _sep, sub = raw.partition(".")
        scene = dict(getattr(sr, "SCENE_ALIASES", {}) or {}).get(scene, scene)
        if not _mcp_skills_enabled(scene, sub or None):
            return None
        store = sr.load_skills()
        if not store.get("ok") or scene not in store.get("l1", {}):
            return None
        tools = sr.scene_tools(scene, sub=sub or None, platform="mcp")
        return {"scene": scene, "sub_scene": (sub or None), "tools": list(tools), "raw": raw}
    except Exception:
        return None


def _m_prompts_list():
    if not _mcp_skills_enabled():
        return []
    sr = _skills_mod()
    if sr is None:
        return []
    try:
        return sr.list_prompts(only_enabled=True)
    except Exception:
        return []


def _m_prompts_get(mid, params):
    """prompts/get：返回 (None, result) 或 rpc_error dict（关闭→-32601 保持旧行为；未知 name → -32602）。"""
    if not _mcp_skills_enabled():
        return _rpc_error(mid, -32601, "Method not found: prompts/get")
    if not isinstance(params, dict):
        return _rpc_error(mid, -32602, "Invalid params: expected object")
    name = params.get("name")
    if not isinstance(name, str) or not name:
        return _rpc_error(mid, -32602, "Invalid params: name required")
    sr = _skills_mod()
    if sr is None:
        return _rpc_error(mid, -32603, "Skill router unavailable (skill_router.py / skills/ missing)")
    try:
        out = sr.get_prompt(name, params)
    except Exception as e:
        return _rpc_error(mid, -32603, "prompts/get internal error: %s" % type(e).__name__)
    if out is None:
        avail = [p.get("name") for p in _m_prompts_list()]
        return _rpc_error(mid, -32602, "Unknown prompt: %s" % str(name)[:60], {"available": avail})
    return None, out


# ---------------------------------------------------------------------------
# 7. JSON-RPC / MCP 协议层
# ---------------------------------------------------------------------------
def _rpc_error(mid, code, message, data=None):
    err = {"code": int(code), "message": str(message)[:300]}
    if data is not None:
        err["data"] = data
    return {"jsonrpc": "2.0", "id": mid, "error": err}


def _m_initialize(params):
    p = params if isinstance(params, dict) else {}
    req = str(p.get("protocolVersion") or "")
    ver = req if req in SUPPORTED_PROTOCOLS else "2024-11-05"
    ci = p.get("clientInfo") if isinstance(p.get("clientInfo"), dict) else {}
    _dbg("initialize from %s %s protocol=%s" % (str(ci.get("name") or "?")[:40], str(ci.get("version") or "")[:20], req))
    return {
        "protocolVersion": ver,
        "capabilities": {
            "tools": {"listChanged": False},
            "resources": {"subscribe": False, "listChanged": False},
            "prompts": {"listChanged": False},
            "logging": {},
        },
        "serverInfo": {"name": SERVER_NAME, "title": "弹幕唱K社播放器 MCP", "version": VERSION},
        "instructions": (
            "弹幕唱K社播放器的 MCP 工具集：只读查询（状态/播放/歌词/日志/偏好/AI 能力/模型/找词/习惯分析）随时可用；"
            "写操作（regenerate_lyric/proofread_lyric/reformat_lyric/set_ai_budget/set_prefer_local/set_provider_order/"
            "deploy_recommended_models/test_ai_services/load_local_model/set_ui_pref/ask_assistant/set_lyric_auto_policy/"
            "stage_set_layout/stage_auto_set/stage_genre_config/lyric_style_set/ui_set_theme/ui_set_appearance/"
            "effect_set/play_control/search_and_play/ui_open_panel/set_lyric_auto_policy）需服务端允许写入"
            "（BM_MCP_ALLOW_WRITE=1 或启动参数 --allow-write；工具参数 confirm:true 不作数），否则返回 denied_need_allow_control 且不执行。"
            "舞台/视觉/播放控制类工具（stage_* / lyric_style_set / ui_set_theme / ui_set_appearance / effect_set / play_control / search_and_play / ui_open_panel）"
            "经 POST /api/ui/command 入队，由已打开的播放器页面（#bmUiBridgeJs 每约 0.9s 轮询）执行并回写；默认 wait=1.5s 等前端结果，"
            "超时返回 queued:true（前端未打开时保留 180s）。执行前后可用 ui_get_state / stage_get_state 读取前端心跳状态（fresh/frontend_online 表示在线），"
            "用 ui_get_command_log 看执行审计。UI 指令总闸 BM_MCP_ALLOW_UI=0 可一键禁用全部 UI 写工具。"
            "建议：先用 app_status / ai_ability_status 了解现状，再按需要调用具体工具；涉及花费或启动进程的操作先向用户确认。"
            "【W56 多层 Skill】BM_W56_SKILLS 开启后，prompts/list 提供 scene_router（L0 路由卡，先判场景）、scene_<scene>（8 个 L1 场景 Skill：本场景工具子集/参数规范/示例/权限/省 token/真实回执）"
            "与 sub_<scene>_<sub>（L2 子场景 Skill，可按需再下钻）；用 prompts/get 取对应 Skill 文本后再选工具（小模型建议 L0→L1/L2 加载）；"
            "可用 BM_MCP_SCENE_SCOPE=<scene>[.<sub>] 让 tools/list 只暴露该场景子集（默认不设=全量 " + str(len(TOOLS)) + " 工具）。"
        ),
    }


def _m_tools_call(mid, params):
    if not isinstance(params, dict):
        return _rpc_error(mid, -32602, "Invalid params: expected object")
    name = params.get("name")
    args = params.get("arguments")
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _rpc_error(mid, -32602, "Invalid params: arguments must be an object")
    if not isinstance(name, str) or name not in TOOL_MAP:
        return _rpc_error(mid, -32602, "Unknown tool: %s" % str(name)[:60], {"available": [t["name"] for t in TOOLS]})
    _sc = _mcp_scene_scope()
    if _sc is not None and name not in _sc["tools"]:
        return _rpc_error(mid, -32602, "Tool out of scene scope: %s" % name[:60],
                          {"scene": _sc["raw"], "allowed": _sc["tools"], "error": "tool_out_of_scene",
                           "hint": "BM_MCP_SCENE_SCOPE 限定了本场景工具子集，已拒绝执行（未改变任何状态）"})
    tool = TOOL_MAP[name]
    t0 = time.time()
    try:
        res = tool["handler"](args)
    except Exception as e:
        _log("tool %s crashed: %s: %s" % (name, type(e).__name__, str(e)[:160]))
        res = {"ok": False, "error": "tool_internal_error: %s" % type(e).__name__}
    if not isinstance(res, dict):
        res = {"ok": False, "error": "tool_bad_result"}
    res.setdefault("tool", name)
    res["elapsed_ms"] = int((time.time() - t0) * 1000)
    _dbg("tools/call %s ok=%s err=%s %dms" % (name, res.get("ok"), res.get("error"), res["elapsed_ms"]))
    is_err = (res.get("ok") is False and bool(res.get("error")))
    text = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
    return None, {"content": [{"type": "text", "text": text}], "structuredContent": res, "isError": bool(is_err)}


def handle_message(msg):
    """处理一条 JSON-RPC 消息；返回响应 dict（通知返回 None）。"""
    if not isinstance(msg, dict):
        return _rpc_error(None, -32600, "Invalid Request")
    if "method" not in msg:
        if "id" in msg and ("result" in msg or "error" in msg):
            return None  # 客户端对服务端请求的响应：本服务不发请求，忽略
        return _rpc_error(msg.get("id"), -32600, "Invalid Request")
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params")
    is_notification = "id" not in msg
    if not isinstance(method, str) or not method:
        return None if is_notification else _rpc_error(mid, -32600, "Invalid Request")
    if method.startswith("notifications/"):
        return None
    try:
        if method == "initialize":
            result = _m_initialize(params)
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            _sc = _mcp_scene_scope()
            result = {"tools": [_public_tool(t) for t in TOOLS if (_sc is None or t["name"] in _sc["tools"])]}
        elif method == "tools/call":
            out = _m_tools_call(mid, params)
            if isinstance(out, dict):
                return out
            result = out[1]
        elif method == "resources/list":
            result = {"resources": []}
        elif method == "resources/templates/list":
            result = {"resourceTemplates": []}
        elif method == "prompts/list":
            result = {"prompts": _m_prompts_list()}
        elif method == "prompts/get":
            _pg = _m_prompts_get(mid, params)
            if isinstance(_pg, dict):
                return _pg
            result = _pg[1]
        elif method == "logging/setLevel":
            result = {}
        elif method == "completion/complete":
            result = {"completion": {"values": [], "total": 0, "hasMore": False}}
        else:
            if is_notification:
                return None
            return _rpc_error(mid, -32601, "Method not found: %s" % method[:80])
    except Exception as e:
        _log("handle_message error: %s: %s" % (type(e).__name__, str(e)[:200]))
        if is_notification:
            return None
        return _rpc_error(mid, -32603, "Internal error: %s" % type(e).__name__)
    if is_notification:
        return None
    return {"jsonrpc": "2.0", "id": mid, "result": result}


def _read_message(stream):
    """从二进制流读一条消息，兼容 NDJSON 与 Content-Length 帧。返回 (obj|_BAD_JSON|None, framed)。"""
    line = stream.readline()
    if not line:
        return None, None
    stripped = line.strip()
    while stripped == b"":
        line = stream.readline()
        if not line:
            return None, None
        stripped = line.strip()
    low = stripped.lower()
    if low.startswith(b"content-length:"):
        try:
            n = int(stripped.split(b":", 1)[1].strip())
        except Exception:
            n = 0
        while True:
            h = stream.readline()
            if not h or h.strip() == b"":
                break
        body = stream.read(n) if n > 0 else b""
        try:
            return json.loads(body.decode("utf-8", "replace")), True
        except Exception:
            return _BAD_JSON, True
    buf = stripped
    for _ in range(200):
        try:
            return json.loads(buf.decode("utf-8", "replace")), False
        except ValueError as e:
            # 只在「看起来还没读完」时继续攒行（多行 pretty JSON），否则立刻判定坏 JSON，避免阻塞等下一行
            msg = str(e)
            tail = buf.rstrip()
            incomplete = (getattr(e, "pos", 0) >= max(0, len(buf) - 1)) or ("Unterminated string" in msg) \
                or (bool(tail) and tail[-1:] in (b"{", b"[", b",", b":"))
            if (not incomplete) or len(buf) > 4 * 1024 * 1024:
                return _BAD_JSON, False
        except Exception:
            return _BAD_JSON, False
        nxt = stream.readline()
        if not nxt:
            return _BAD_JSON, False
        buf = buf + b"\n" + nxt.strip()
    return _BAD_JSON, False


def _write_message(stream, obj, framed=False):
    data = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if framed:
        stream.write(b"Content-Length: %d\r\n\r\n" % len(data))
        stream.write(data)
    else:
        stream.write(data)
        stream.write(b"\n")
    stream.flush()


def serve(stdin=None, stdout=None):
    fin = stdin if stdin is not None else sys.stdin.buffer
    fout = stdout if stdout is not None else sys.stdout.buffer
    _log("%s started pid=%d api=%s allow_write=%s tools=%d" % (VERSION, os.getpid(), _api_base(), _write_allowed({}), len(TOOLS)))
    while True:
        obj, framed = _read_message(fin)
        if obj is None:
            _log("stdin closed, exit")
            break
        if obj is _BAD_JSON:
            _write_message(fout, _rpc_error(None, -32700, "Parse error"), bool(framed))
            continue
        resp = handle_message(obj)
        if resp is not None:
            _write_message(fout, resp, bool(framed))


# ---------------------------------------------------------------------------
# 8. 自检（离线，不联网）
# ---------------------------------------------------------------------------
def run_selftest():
    import contextlib
    results = []

    def chk(name, cond, detail=""):
        results.append((name, bool(cond), str(detail)[:160]))

    # --- 工具清单/schema ---
    names = [t["name"] for t in TOOLS]
    chk("tools.count", 15 <= len(TOOLS) <= 50, "count=%d" % len(TOOLS))
    chk("tools.unique_names", len(names) == len(set(names)))
    chk("tools.snake_case", all(re.match(r"^[a-z][a-z0-9_]*$", n) for n in names))
    schema_ok = True
    bad = []
    for t in TOOLS:
        s = t["inputSchema"]
        if not isinstance(s, dict) or s.get("type") != "object" or not isinstance(s.get("properties"), dict):
            schema_ok = False
            bad.append(t["name"] + ":type")
            continue
        req = s.get("required") or []
        if not isinstance(req, list) or any(r not in s["properties"] for r in req):
            schema_ok = False
            bad.append(t["name"] + ":required")
        for k, v in s["properties"].items():
            if not isinstance(v, dict) or "type" not in v or "description" not in v:
                schema_ok = False
                bad.append("%s.%s" % (t["name"], k))
        if len(t["description"]) < 20:
            schema_ok = False
            bad.append(t["name"] + ":desc")
    chk("tools.schema_valid", schema_ok, ",".join(bad[:6]))
    writes = [t["name"] for t in TOOLS if t["write"]]
    reads = [t["name"] for t in TOOLS if not t["write"]]
    chk("tools.has_read_and_write", len(writes) >= 8 and len(reads) >= 10, "read=%d write=%d" % (len(reads), len(writes)))
    chk("tools.write_marked", all("需允许" in TOOL_MAP[n]["description"] for n in writes))

    # --- 写闸门（未授权时必须 denied，且不发 HTTP）---
    old_env = os.environ.pop("BM_MCP_ALLOW_WRITE", None)
    old_flag = _ALLOW_WRITE_FLAG[0]
    _ALLOW_WRITE_FLAG[0] = False
    # 把 HTTP 层临时换成会抛异常的桩，确保 denied 分支不触网
    orig_http = globals()["_http_json"]

    def _boom(*a, **k):
        raise AssertionError("write gate leaked to HTTP")

    globals()["_http_json"] = _boom
    gate_ok = True
    gate_bad = []
    try:
        chk("gate.env_default_off", _write_allowed({}) is False)
        chk("gate.confirm_true_ignored", _write_allowed({"confirm": True}) is False)
        chk("gate.confirm_string_not_enough", _write_allowed({"confirm": "true"}) is False)
        for n in writes:
            if n == "ask_assistant":
                res = TOOL_MAP[n]["handler"]({"message": "hi", "allow_control": True})
            elif n == "set_ai_budget":
                res = TOOL_MAP[n]["handler"]({"budget": "eco"})
            elif n in ("set_provider_order",):
                res = TOOL_MAP[n]["handler"]({"order": ["local_qwen35_2b"]})
            elif n in ("load_local_model",):
                res = TOOL_MAP[n]["handler"]({"id": "local_qwen35_2b"})
            elif n in ("regenerate_lyric", "proofread_lyric"):
                res = TOOL_MAP[n]["handler"]({"key": "BV1test"})
            else:
                res = TOOL_MAP[n]["handler"]({})
            if not (isinstance(res, dict) and res.get("error") == "denied_need_allow_control" and res.get("executed") is False):
                gate_ok = False
                gate_bad.append(n)
        chk("gate.write_tools_denied_without_permission", gate_ok, ",".join(gate_bad))
        # ask_assistant 默认只读模式不被闸门拦（会触网 -> 桩抛错则说明未拦）
        try:
            TOOL_MAP["ask_assistant"]["handler"]({"message": "hi"})
            chk("gate.ask_assistant_readonly_not_blocked", False, "unexpected: handler returned without http")
        except AssertionError as e:
            chk("gate.ask_assistant_readonly_not_blocked", "write gate leaked" in str(e), str(e)[:40])
    finally:
        globals()["_http_json"] = orig_http
        _ALLOW_WRITE_FLAG[0] = old_flag
        if old_env is not None:
            os.environ["BM_MCP_ALLOW_WRITE"] = old_env

    # --- 协议层 ---
    r = handle_message({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "selftest", "version": "1"}}})
    chk("rpc.initialize", isinstance(r, dict) and r.get("result", {}).get("protocolVersion") == "2024-11-05" and "tools" in r["result"].get("capabilities", {}), "")
    r2 = handle_message({"jsonrpc": "2.0", "id": 2, "method": "initialize", "params": {"protocolVersion": "2099-01-01"}})
    chk("rpc.initialize_fallback_version", r2["result"]["protocolVersion"] in SUPPORTED_PROTOCOLS, r2["result"]["protocolVersion"])
    chk("rpc.notification_initialized_silent", handle_message({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None)
    rp = handle_message({"jsonrpc": "2.0", "id": 3, "method": "ping"})
    chk("rpc.ping", rp == {"jsonrpc": "2.0", "id": 3, "result": {}})
    rl = handle_message({"jsonrpc": "2.0", "id": 4, "method": "tools/list"})
    tl = rl.get("result", {}).get("tools", [])
    chk("rpc.tools_list", len(tl) == len(TOOLS) and all("inputSchema" in x and "description" in x for x in tl), "n=%d" % len(tl))
    ru = handle_message({"jsonrpc": "2.0", "id": 5, "method": "no/such"})
    chk("rpc.unknown_method_-32601", ru.get("error", {}).get("code") == -32601)
    rtu = handle_message({"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "nope", "arguments": {}}})
    chk("rpc.unknown_tool_-32602", rtu.get("error", {}).get("code") == -32602)
    rbad = handle_message({"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "ping_x"}})
    chk("rpc.bad_params_-32602", rbad.get("error", {}).get("code") == -32602)
    chk("rpc.resources_list", handle_message({"jsonrpc": "2.0", "id": 8, "method": "resources/list"}).get("result") == {"resources": []})
    chk("rpc.prompts_list", handle_message({"jsonrpc": "2.0", "id": 9, "method": "prompts/list"}).get("result") == {"prompts": []})
    _pg_off = handle_message({"jsonrpc": "2.0", "id": 90, "method": "prompts/get", "params": {"name": "scene_router"}})
    chk("rpc.prompts_get_disabled_-32601", _pg_off.get("error", {}).get("code") == -32601, str(_pg_off)[:80])
    _env_sk = os.environ.pop("BM_W56_SKILLS", None)
    _env_sc = os.environ.pop("BM_MCP_SCENE_SCOPE", None)
    try:
        os.environ["BM_W56_SKILLS"] = "1"
        _pl_w = handle_message({"jsonrpc": "2.0", "id": 91, "method": "prompts/list"}).get("result", {}).get("prompts", [])
        _pl_names = [p.get("name") for p in _pl_w]
        chk("rpc.prompts_list_w56", len(_pl_w) == 37 and "scene_router" in _pl_names and "scene_ai" in _pl_names and "scene_multimodal" in _pl_names and all("name" in p and "description" in p for p in _pl_w), "n=%d" % len(_pl_w))
        _pg1 = handle_message({"jsonrpc": "2.0", "id": 92, "method": "prompts/get", "params": {"name": "scene_router", "arguments": {"message": "\u4e94\u5f69\u6591\u6593\u7684\u9ed1"}}})
        chk("rpc.prompts_get_scene_router", bool(_pg1.get("result", {}).get("messages")), str(_pg1)[:120])
        _pg2 = handle_message({"jsonrpc": "2.0", "id": 93, "method": "prompts/get", "params": {"name": "sub_ui_mv"}})
        chk("rpc.prompts_get_sub_skill", bool(_pg2.get("result", {}).get("messages")), str(_pg2)[:80])
        _pg4 = handle_message({"jsonrpc": "2.0", "id": 94, "method": "prompts/get", "params": {"name": "sub_multimodal_image"}})
        chk("rpc.prompts_get_multimodal_sub", "Gemma-4-E2B" in str(_pg4.get("result", {}).get("messages")), str(_pg4)[:80])
        _pg3 = handle_message({"jsonrpc": "2.0", "id": 95, "method": "prompts/get", "params": {"name": "no_such_prompt"}})
        chk("rpc.prompts_get_unknown_-32602", _pg3.get("error", {}).get("code") == -32602, str(_pg3)[:80])
        os.environ["BM_MCP_SCENE_SCOPE"] = "ui.mv"
        _tl_sc = handle_message({"jsonrpc": "2.0", "id": 96, "method": "tools/list"}).get("result", {}).get("tools", [])
        _sc_names = [t["name"] for t in _tl_sc]
        _sc_out = handle_message({"jsonrpc": "2.0", "id": 97, "method": "tools/call", "params": {"name": "get_recent_logs", "arguments": {}}})
        chk("scene_scope.tools_list_subset", 1 <= len(_tl_sc) <= 8 and "ui_set_appearance" in _sc_names and "get_recent_logs" not in _sc_names, ",".join(_sc_names))
        chk("scene_scope.tools_call_out_of_scope_denied", _sc_out.get("error", {}).get("code") == -32602, str(_sc_out)[:80])
        os.environ.pop("BM_MCP_SCENE_SCOPE", None)
        os.environ["BM_W56_SKILLS"] = "lyric"
        _pl_l = handle_message({"jsonrpc": "2.0", "id": 98, "method": "prompts/list"}).get("result", {}).get("prompts", [])
        _pl_l_names = [p.get("name") for p in _pl_l]
        chk("rpc.prompts_list_per_scene", "scene_lyric" in _pl_l_names and "scene_ui" not in _pl_l_names and "sub_lyric_longmix" in _pl_l_names and len(_pl_l) >= 8, "n=%d" % len(_pl_l))
    finally:
        os.environ.pop("BM_W56_SKILLS", None)
        if _env_sk is not None:
            os.environ["BM_W56_SKILLS"] = _env_sk
        os.environ.pop("BM_MCP_SCENE_SCOPE", None)
        if _env_sc is not None:
            os.environ["BM_MCP_SCENE_SCOPE"] = _env_sc
    chk("rpc.invalid_request_-32600", handle_message([1, 2]).get("error", {}).get("code") == -32600)

    # --- 帧解析 ---
    nd = io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n{"jsonrpc":"2.0","id":2,"method":"ping"}\n')
    o1, f1 = _read_message(nd)
    o2, f2 = _read_message(nd)
    o3, f3 = _read_message(nd)
    chk("frame.ndjson", o1 and o1.get("id") == 1 and f1 is False and o2 and o2.get("id") == 2 and o3 is None)
    body = b'{"jsonrpc":"2.0","id":9,"method":"ping"}'
    cl = io.BytesIO(b"Content-Length: %d\r\n\r\n" % len(body) + body)
    oc, fc = _read_message(cl)
    chk("frame.content_length", oc and oc.get("id") == 9 and fc is True)
    badf = io.BytesIO(b"{not json\n")
    ob, fb = _read_message(badf)
    chk("frame.bad_json_sentinel", ob is _BAD_JSON and fb is False)
    pretty = io.BytesIO(b'{\n  "jsonrpc": "2.0",\n  "id": 11,\n  "method": "ping"\n}\n')
    op, fp = _read_message(pretty)
    chk("frame.multiline_pretty", isinstance(op, dict) and op.get("id") == 11)
    out = io.BytesIO()
    _write_message(out, {"jsonrpc": "2.0", "id": 1, "result": {}}, framed=False)
    _write_message(out, {"jsonrpc": "2.0", "id": 2, "result": {}}, framed=True)
    raw = out.getvalue()
    chk("frame.write_both", raw.startswith(b'{"jsonrpc"') and b"\nContent-Length: " in raw)

    # --- 脱敏 ---
    c = _censor("Authorization: Bearer abcdefgh12345678 cookie: sessdata=xyz; sk-abcdefgh12345")
    chk("censor.secrets_hidden", "abcdefgh12345678" not in c and "sk-abcde" not in c and "sessdata=xyz" not in c, c[:80])
    chk("safe_key.rejects_path", _safe_key("../../etc/passwd") == "" and _safe_key("BV1mNU1zjEtQ#p2") == "BV1mNU1zjEtQ#p2")

    # --- 模拟完整 stdio 会话 ---
    buf_in = io.BytesIO()
    _write_message(buf_in, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05"}})
    _write_message(buf_in, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    _write_message(buf_in, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    _write_message(buf_in, {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "set_ai_budget", "arguments": {"budget": "eco"}}})
    _write_message(buf_in, {"jsonrpc": "2.0", "id": 4, "method": "ping"})
    buf_in.seek(0)
    buf_out = io.BytesIO()
    old_api, old_flag2 = _API_BASE[0], _ALLOW_WRITE_FLAG[0]
    _API_BASE[0] = "http://127.0.0.1:1"  # 不可达端口：验证 denied 分支不触网
    _ALLOW_WRITE_FLAG[0] = False
    try:
        env_bak = os.environ.pop("BM_MCP_ALLOW_WRITE", None)
        try:
            # 读完缓冲区内全部消息（initialize / initialized 通知 / tools/list / tools/call / ping）
            while True:
                o, fr = _read_message(buf_in)
                if o is None:
                    break
                rp2 = handle_message(o)
                if rp2 is not None:
                    _write_message(buf_out, rp2, bool(fr))
            if env_bak is not None:
                os.environ["BM_MCP_ALLOW_WRITE"] = env_bak
        finally:
            if env_bak is not None:
                os.environ["BM_MCP_ALLOW_WRITE"] = env_bak
    finally:
        _API_BASE[0], _ALLOW_WRITE_FLAG[0] = old_api, old_flag2
    lines = [json.loads(x) for x in buf_out.getvalue().decode("utf-8").splitlines() if x.strip()]
    by_id = {x.get("id"): x for x in lines}
    chk("session.5_requests_1_notification->4_responses", len(lines) == 4 and all(i in by_id for i in (1, 2, 3, 4)), "lines=%d ids=%s" % (len(lines), sorted(by_id)))
    tcn = by_id.get(3, {}).get("result", {})
    try:
        tcj = json.loads(tcn["content"][0]["text"])
    except Exception:
        tcj = {}
    chk("session.write_denied_isError", tcn.get("isError") is True and tcj.get("error") == "denied_need_allow_control" and tcj.get("executed") is False, str(tcj.get("error")))
    chk("session.tools_list_count", len(by_id.get(2, {}).get("result", {}).get("tools", [])) == len(TOOLS))

    passed = sum(1 for _, ok, _ in results if ok)
    failed = len(results) - passed
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print("SELFTEST %s: %d PASS / %d FAIL (tools=%d: read=%d write=%d)" % (VERSION, passed, failed, len(TOOLS), len(reads), len(writes)))
    for nm, ok, detail in results:
        print("  [%s] %s%s" % ("PASS" if ok else "FAIL", nm, ("  <- " + detail) if (detail and not ok) else ""))
    return 0 if failed == 0 else 1


# ---------------------------------------------------------------------------
# 9. 入口
# ---------------------------------------------------------------------------
def _build_arg_parser():
    p = argparse.ArgumentParser(
        prog="mcp_server_bili.py",
        description="弹幕唱K社播放器 MCP Server（stdio / JSON-RPC 2.0）。默认只读；写操作需服务端 BM_MCP_ALLOW_WRITE=1 或 --allow-write（工具参数 confirm:true 不作数）。",
        epilog="环境变量：BM_BILI_API（默认 http://127.0.0.1:8766）、BM_MCP_ALLOW_WRITE（默认 0）、BM_MCP_TIMEOUT（默认 20）、BM_MCP_STATUS_TTL（默认 12）、BM_MCP_DEBUG。",
    )
    p.add_argument("--selftest", action="store_true", help="离线自检（不联网）后退出")
    p.add_argument("--list-tools", action="store_true", help="列出工具名/读写级别后退出")
    p.add_argument("--api", default="", help="覆盖后端地址（等价 BM_BILI_API）")
    p.add_argument("--allow-write", action="store_true", help="允许写操作（等价 BM_MCP_ALLOW_WRITE=1）")
    p.add_argument("--version", action="store_true", help="打印版本后退出")
    return p


def main(argv=None):
    args = _build_arg_parser().parse_args(argv)
    if args.version:
        print(VERSION)
        return 0
    if args.api:
        _API_BASE[0] = args.api.strip().rstrip("/")
    if args.allow_write:
        _ALLOW_WRITE_FLAG[0] = True
    if args.list_tools:
        for t in TOOLS:
            print("%-28s %s" % (t["name"], "WRITE" if t["write"] else "read"))
        print("total=%d read=%d write=%d" % (len(TOOLS), sum(1 for t in TOOLS if not t["write"]), sum(1 for t in TOOLS if t["write"])))
        return 0
    if args.selftest:
        return run_selftest()
    try:
        serve()
    except KeyboardInterrupt:
        return 0
    except BrokenPipeError:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
