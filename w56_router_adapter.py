# -*- coding: utf-8 -*-
"""W56 · Capability Router 适配层（只消费 W56-A 路由结果，绝不自己选模型/直连模型）。

契约（work/w56_contract/CONTRACT.md §2/§3）：
  输入需求: {task, need_json, need_vision, lang, context_tokens, speed_pref, budget, allow_gateway}
  输出:     {provider_id, tier, fallback[], reason, capabilities, budget}

解析顺序：
  1) 显式 adapter 参数（单测/调用方注入）；
  2) register_router_adapter(fn) 注册的适配器；
  3) 进程内 W56-A Capability Router（capability_router.route / ai_capability_gateway.route_ai 等）；
  4) HTTP POST {BM_W56_ROUTE_URL}/api/ai/route（默认 http://127.0.0.1:8766，可用 BM_W56_ROUTE_HTTP=0 关闭）；
  5) 占位：复用现有 ai_capability_gateway.recommend_llm_route（既有网关路由）并把结果映射成契约形状，
     标记 source='gateway_legacy_placeholder' / placeholder=True；W56-A 合入后自动走 3/4，不再用占位。

本模块不做模型选择、不做 fallback 选择（fallback 列表原样透传），不调用任何 LLM。
"""
from __future__ import annotations

import importlib
import json
import os
import time
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

MODULE_VERSION = "w56.0"

#: 契约 §2 冻结的 tasks 枚举
CONTRACT_TASKS: Tuple[str, ...] = (
    "console_route", "lyric_select", "lyric_align", "lyric_proofread",
    "fuzzy_intent", "multimodal", "readonly_qa", "longmix_judge",
)

#: 契约任务 → 现有 ai_capability_gateway.recommend_llm_route 的 LLM_TASKS（仅占位适配用）
LEGACY_TASK_MAP: Dict[str, str] = {
    "console_route": "console", "fuzzy_intent": "console", "readonly_qa": "console",
    "lyric_select": "lyric_select", "lyric_align": "lyric_select", "lyric_proofread": "lyric_select",
    "longmix_judge": "longmix_lyric", "multimodal": "stage_art",
}

#: provider_id → 主档 tier（仅诊断/占位映射用，不参与选型）
PROVIDER_TIER: Dict[str, Optional[str]] = {
    "local_qwen35_0_8b": "t0", "local_qwen35_2b": "t0",
    "local_qwen35_4b": "t1",
    "local_qwen35_9b": "t2",
    "local_qwen4_35b": "t3",
    "online_deepseek": "t3", "online_ling": "t3", "online_glm_free": "t3",
    "online_pollinations_anon": "t3",
    "rule_select": None,
}

_ROUTER_ADAPTER: Optional[Callable[[Dict[str, Any]], Any]] = None
_LAST_SOURCE: str = ""
_LAST_ERROR: str = ""


def register_router_adapter(fn: Optional[Callable[[Dict[str, Any]], Any]]) -> Optional[Callable[[Dict[str, Any]], Any]]:
    """注册 W56-A 路由适配器：fn(req) -> resp；传 None 注销。返回旧适配器。"""
    global _ROUTER_ADAPTER
    old = _ROUTER_ADAPTER
    _ROUTER_ADAPTER = fn if callable(fn) else None
    return old


def clear_router_adapter() -> None:
    global _ROUTER_ADAPTER
    _ROUTER_ADAPTER = None


def last_source() -> str:
    return _LAST_SOURCE


def last_error() -> str:
    return _LAST_ERROR


def build_request(task: str = "lyric_select", need_json: bool = True, need_vision: bool = False,
                  lang: Any = "auto", context_tokens: int = 2048, speed_pref: str = "balanced",
                  budget: str = "balanced", allow_gateway: bool = False) -> Dict[str, Any]:
    """构造契约 §2 冻结的 8 字段请求（不多塞私有字段，避免 W56-A 严格校验拒绝）。"""
    t = str(task or "lyric_select").strip().lower()
    if t not in CONTRACT_TASKS:
        t = "lyric_select"
    b = str(budget or "balanced").strip().lower()
    if b not in ("eco", "balanced", "quality", "auto"):
        b = "balanced"
    sp = str(speed_pref or "balanced").strip().lower()
    if sp not in ("fast", "balanced", "quality"):
        sp = "balanced"
    try:
        ctx_n = int(context_tokens or 2048)
    except Exception:
        ctx_n = 2048
    return {
        "task": t,
        "need_json": bool(need_json),
        "need_vision": bool(need_vision),
        "lang": (str(lang).strip() if lang not in (None, "") else "auto"),
        "context_tokens": max(256, ctx_n),
        "speed_pref": sp,
        "budget": b,
        "allow_gateway": bool(allow_gateway),
    }


def normalize_response(raw: Any, req: Optional[Dict[str, Any]] = None, source: str = "") -> Optional[Dict[str, Any]]:
    """把路由响应规范成契约 §3 冻结形状；非字典返回 None。"""
    if not isinstance(raw, dict):
        return None
    req = req or {}
    pid = raw.get("provider_id")
    if pid is None:
        pid = raw.get("provider") or raw.get("model_id") or ""
    pid = str(pid or "").strip()
    tier = raw.get("tier")
    tier = (str(tier).strip().lower() if tier not in (None, "") else None)
    if tier == "":
        tier = None
    fb = raw.get("fallback")
    if not isinstance(fb, (list, tuple)):
        fb = []
    fb_l = [str(x) for x in fb if x]
    caps = raw.get("capabilities")
    if not isinstance(caps, (list, tuple)):
        caps = []
    caps_l = [str(x) for x in caps if x]
    ok_raw = raw.get("ok")
    err = str(raw.get("error") or "")
    reason = str(raw.get("reason") or err or "")
    ok = bool(pid) and (ok_raw is not False)
    out: Dict[str, Any] = {
        "ok": ok,
        "provider_id": pid,
        "tier": tier,
        "fallback": fb_l,
        "reason": reason,
        "capabilities": caps_l,
        "budget": str(raw.get("budget") or req.get("budget") or ""),
        "source": str(raw.get("source") or source or ""),
        "placeholder": bool(raw.get("placeholder", source.startswith("gateway_legacy_placeholder"))),
    }
    if not ok and not out["reason"]:
        out["reason"] = err or "router_returned_no_provider"
    return out


def _call_fn(fn: Callable[..., Any], req: Dict[str, Any]) -> Any:
    return fn(req)


def _discover_inprocess() -> List[Tuple[str, Callable[[Dict[str, Any]], Any]]]:
    """发现进程内 W56-A Capability Router（存在才用，不存在返回空）。"""
    out: List[Tuple[str, Callable[[Dict[str, Any]], Any]]] = []
    for modname in ("capability_router_api", "capability_router", "ai_capability_router", "w56_router", "router_api",
                    "ai_capability_gateway"):
        try:
            m = importlib.import_module(modname)
        except Exception:
            continue
        for attr in ("route_ai", "capability_route", "route_request", "ai_route", "resolve_ai_route",
                     "route", "route_capability"):
            fn = getattr(m, attr, None)
            if callable(fn):
                out.append(("%s.%s" % (modname, attr), fn))
        for attr in ("get_capability_router", "get_router", "capability_router"):
            obj = getattr(m, attr, None)
            if obj is None:
                continue
            if callable(obj) and not hasattr(obj, "route"):
                try:
                    obj = obj()
                except Exception:
                    continue
            fn = getattr(obj, "route", None)
            if callable(fn):
                out.append(("%s.%s().route" % (modname, attr), fn))
    return out


def _http_enabled() -> bool:
    v = str(os.environ.get("BM_W56_ROUTE_HTTP", "1") or "1").strip().lower()
    return v not in ("0", "false", "off", "no", "disable", "disabled")


def route_url() -> str:
    base = str(os.environ.get("BM_W56_ROUTE_URL") or "").strip()
    if not base:
        port = str(os.environ.get("BM_W56_PORT") or os.environ.get("PORT") or "8766").strip() or "8766"
        base = "http://127.0.0.1:%s" % port
    return base.rstrip("/") + "/api/ai/route"


def _http_post_route(req: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not _http_enabled():
        return None
    try:
        timeout = float(os.environ.get("BM_W56_ROUTE_TIMEOUT") or 1.2)
    except Exception:
        timeout = 1.2
    data = json.dumps(req, ensure_ascii=False).encode("utf-8")
    r = urllib.request.Request(route_url(), data=data, method="POST",
                               headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=max(0.2, timeout)) as resp:
            body = resp.read().decode("utf-8", "replace")
        j = json.loads(body or "{}")
        return j if isinstance(j, dict) else None
    except Exception as e:
        global _LAST_ERROR
        _LAST_ERROR = "http_route_error: %s" % str(e)[:120]
        return None


def _legacy_placeholder_route(req: Dict[str, Any], probe: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """占位适配：复用现有网关路由 recommend_llm_route（不是本模块选模型），映射成契约形状。"""
    src = "gateway_legacy_placeholder"
    base: Dict[str, Any] = {"ok": False, "provider_id": "", "tier": None, "fallback": [],
                            "reason": "", "capabilities": [], "budget": req.get("budget") or "",
                            "source": src, "placeholder": True}
    try:
        import ai_capability_gateway as gw  # type: ignore
    except Exception as e:
        base["reason"] = "router_unavailable: %s" % str(e)[:80]
        return base
    probe = probe or {}
    onl = probe.get("online") or {}
    hw = dict(probe.get("hardware") or {})
    legacy_task = LEGACY_TASK_MAP.get(str(req.get("task") or ""), "lyric_select")
    allow_gw = bool(req.get("allow_gateway"))
    prefer_local = bool(onl.get("prefer_local")) or (not allow_gw)
    try:
        r = gw.recommend_llm_route(
            task=legacy_task, budget=str(req.get("budget") or "balanced"), hw=(hw or None),
            online=onl.get("online"), has_free_key=bool(onl.get("has_free_key")),
            has_paid_key=bool(onl.get("has_paid_key")), prefer_local=prefer_local)
    except Exception as e:
        base["reason"] = "gateway_route_error: %s" % str(e)[:100]
        return base
    if not isinstance(r, dict):
        base["reason"] = "gateway_route_empty"
        return base
    primary = str(r.get("primary") or "")
    fallback = [str(x) for x in (r.get("fallback") or []) if x]
    caps = ["text", "json"]
    if primary == "ext_gemma4_e2b":
        caps.append("vision")
    base.update({
        "ok": bool(primary),
        "provider_id": primary,
        "tier": PROVIDER_TIER.get(primary),
        "fallback": fallback,
        "reason": str(r.get("reason") or ""),
        "capabilities": caps,
        "budget": str(r.get("budget") or req.get("budget") or ""),
        "legacy_task": legacy_task,
        "prefer_local": prefer_local,
    })
    if not primary:
        base["reason"] = str(r.get("reason") or "无可用 Provider")
    return base


def call_router(req: Dict[str, Any], adapter: Optional[Callable[[Dict[str, Any]], Any]] = None,
                probe: Optional[Dict[str, Any]] = None, allow_http: Optional[bool] = None) -> Dict[str, Any]:
    """按契约请求路由；返回规范化契约响应（ok=False 也不抛异常）。"""
    global _LAST_SOURCE, _LAST_ERROR
    _LAST_ERROR = ""
    req_n = build_request(
        task=req.get("task"), need_json=req.get("need_json", True), need_vision=req.get("need_vision", False),
        lang=req.get("lang", "auto"), context_tokens=req.get("context_tokens", 2048),
        speed_pref=req.get("speed_pref", "balanced"), budget=req.get("budget", "balanced"),
        allow_gateway=req.get("allow_gateway", False))

    # 1) 显式 adapter / 注册 adapter（测试或宿主注入，优先且不缓存）
    fn = adapter if callable(adapter) else _ROUTER_ADAPTER
    if callable(fn):
        try:
            raw = _call_fn(fn, req_n)
            n = normalize_response(raw, req_n, source="injected_adapter")
            if n is not None:
                n["source"] = str(raw.get("source") or "injected_adapter") if isinstance(raw, dict) else "injected_adapter"
                n["placeholder"] = bool(raw.get("placeholder", False)) if isinstance(raw, dict) else False
                _LAST_SOURCE = "injected_adapter"
                return n
            _LAST_ERROR = "adapter_returned_non_dict"
        except Exception as e:
            _LAST_ERROR = "adapter_error: %s" % str(e)[:120]
        return normalize_response({"ok": False, "error": _LAST_ERROR, "reason": _LAST_ERROR}, req_n,
                                  source="injected_adapter") or {}

    # 2) 进程内 W56-A Capability Router
    for name, f in _discover_inprocess():
        try:
            raw = _call_fn(f, req_n)
        except Exception as e:
            _LAST_ERROR = "%s_error: %s" % (name, str(e)[:100])
            continue
        if isinstance(raw, dict):
            n = normalize_response(raw, req_n, source="inprocess:%s" % name)
            if n is not None:
                if not n.get("source"):
                    n["source"] = "inprocess:%s" % name
                _LAST_SOURCE = "inprocess:%s" % name
                return n
    # 3) HTTP POST /api/ai/route（W56-A 唯一入口；localhost 短超时）
    if allow_http is not False:
        j = _http_post_route(req_n)
        if isinstance(j, dict):
            n = normalize_response(j, req_n, source="http:/api/ai/route")
            if n is not None:
                n["source"] = str(j.get("source") or "http:/api/ai/route")
                _LAST_SOURCE = "http:/api/ai/route"
                return n
    # 4) 占位：既有网关路由（标记 placeholder，W56-A 合入后自动让位）
    raw = _legacy_placeholder_route(req_n, probe=probe)
    n = normalize_response(raw, req_n, source="gateway_legacy_placeholder") or {}
    n["placeholder"] = True
    _LAST_SOURCE = "gateway_legacy_placeholder"
    return n


__all__ = [
    "MODULE_VERSION", "CONTRACT_TASKS", "LEGACY_TASK_MAP", "PROVIDER_TIER",
    "register_router_adapter", "clear_router_adapter", "last_source", "last_error",
    "build_request", "normalize_response", "call_router", "route_url",
]
