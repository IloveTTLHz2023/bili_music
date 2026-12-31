# -*- coding: utf-8 -*-
"""lyric_llm_router.py —— 多模型统一调用、真实探活与故障切换路由（无全局大锁）。

解决的问题（对照 llm_lyric_bridge 的短板）：
1. 桥接 `_profile_status(probe=False)` 把「有 Key」当「可用」→ 本模块 `probe_provider` 用最小 chat 真实探活，
   能识别 DeepSeek 402 余额不足、401/403 Key 失效、429 限流、10061 拒连、超时与模型不存在；
2. 桥接用一把 `_LLM_LOCK` 串行化所有模型（包括不同在线 API）→ 本模块按 `(base_url, model)` 分池信号量
   （本地默认 1、在线默认 3），本地单模型串行保护显存，不同在线端点可并行；
3. 桥接每次只试一个 provider，失败即返回 → 本模块 `run_chain` 支持有序链自动故障切换
   （超时/HTTP错/坏JSON/护栏逃逸才切换；模型主动干净弃答默认视为有效判断，不乱换模型以免增加逃逸）；
4. 只调 Skill `optimized_workflow.process_item_opt`（索引区间模式 + 原文溯源护栏），严禁模型自由编造歌词。
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import paths as _paths
    _HERE = _paths.project_root()
except Exception:
    _HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

import llm_lyric_bridge as br  # noqa: E402

_SKILL_DIR = br._SKILL_SCRIPTS  # noqa: SLF001 - 复用桥接同一 Skill scripts 路径解析
if _SKILL_DIR not in sys.path:
    sys.path.insert(0, _SKILL_DIR)

import llm_fill_align as _lfa  # noqa: E402
import optimized_workflow as _ow  # noqa: E402

ROUTER_VERSION = "lyric_llm_router.1"

_SEM_LOCK = threading.Lock()
_SEMS: Dict[Tuple[str, str, int], threading.BoundedSemaphore] = {}
_PROBE_LOCK = threading.Lock()
_PROBE_CACHE: Dict[str, Tuple[float, Dict[str, Any]]] = {}


def sync_profiles() -> List[str]:
    """把 ai_ability_api 里的 custom_* 自定义 OpenAI 兼容模型同步进本进程 br.PROFILES（幂等，不写文件）。"""
    try:
        import ai_ability_api as aa  # noqa: WPS433
        prefs = br.ability_prefs() or {}
        aa._sync_bridge(prefs)  # noqa: SLF001
    except Exception:
        pass
    return [k for k in br.PROFILES.keys() if str(k).startswith("custom")]


def _sem_for(pid: str, base_url: str, model: str, kind: str) -> threading.BoundedSemaphore:
    key = (str(base_url), str(model), 1)
    with _SEM_LOCK:
        sem = _SEMS.get(key)
        if sem is None:
            n = 1 if kind == "local" else 3
            sem = threading.BoundedSemaphore(n)
            _SEMS[key] = sem
        return sem


def _port_open(host: str, port: int, timeout: float = 0.2) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


_CUSTOM_SYNCED_ONCE = False


def _ensure_custom_synced() -> None:
    global _CUSTOM_SYNCED_ONCE
    if not _CUSTOM_SYNCED_ONCE:
        _CUSTOM_SYNCED_ONCE = True
        try:
            sync_profiles()
        except Exception:
            pass


_CUSTOM_SYNC_LOCK = threading.Lock()
_LAST_SYNC_TS = [0.0]


def provider_info(pid: str, with_secret: bool = False) -> Optional[Dict[str, Any]]:
    pid = str(pid or "")
    prof = br.PROFILES.get(pid)
    if not prof and pid.startswith("custom"):
        # br.PROFILES 可能被 bridge/ability_api 的其他 _sync 覆盖重建；缺失时在锁内重同步（1s 节流）
        with _CUSTOM_SYNC_LOCK:
            if time.time() - _LAST_SYNC_TS[0] >= 1.0 or not br.PROFILES.get(pid):
                try:
                    sync_profiles()
                except Exception:
                    pass
                _LAST_SYNC_TS[0] = time.time()
        prof = br.PROFILES.get(pid)
    if not prof:
        return None
    kind = str(prof.get("kind") or "local")
    api_key = ""
    if kind in ("online", "anon") or prof.get("key_env"):
        try:
            api_key, _ = br._resolve_key(prof)
        except Exception:
            api_key = ""
    base_url = str(prof.get("base_url") or "").rstrip("/")
    model = str(prof.get("model") or "local")
    info = {
        "id": pid, "kind": kind, "base_url": base_url, "model": model,
        "label": str(prof.get("label") or pid), "local_port": prof.get("local_port"),
        "has_key": bool(api_key),
    }
    if with_secret:
        info["api_key"] = api_key
    return info


def list_provider_ids(include_experimental: bool = False) -> List[str]:
    sync_profiles()
    out = []
    for pid in br.PROFILES.keys():
        if not include_experimental and pid in br.EXPERIMENTAL_PROVIDERS:
            continue
        out.append(pid)
    return out


def _raw_chat(spec: Dict[str, Any], messages: Sequence[Dict[str, str]], max_tokens: int,
              temperature: float, timeout: float, online_reasoning_off: bool = True,
              json_schema: Any = None, json_mode: bool = False,
              disable_thinking: Optional[bool] = None) -> Tuple[str, Dict[str, Any]]:
    kind = spec["kind"]
    is_local = (kind == "local") or _lfa._is_local_url(spec["base_url"])
    if is_local and disable_thinking is None:
        disable_thinking = True
    sem = _sem_for(spec["id"], spec["base_url"], spec["model"], kind)
    with sem:
        kw: Dict[str, Any] = dict(
            api_key=spec.get("api_key") or "", max_tokens=int(max_tokens), temperature=float(temperature),
            timeout=float(timeout), json_mode=bool(json_mode), disable_thinking=disable_thinking,
            json_schema=json_schema, cache_prompt=is_local,
        )
        if not is_local and online_reasoning_off:
            kw["extra_body"] = {"reasoning_effort": "none"}
        try:
            content, m = _lfa.call_chat(spec["base_url"], spec["model"], list(messages), **kw)
        except Exception as e:
            msg = str(e)
            # 在线端点不认 reasoning_effort / json_schema 时降级重试一次（仅当确有相关参数且是 400）
            if "LLM HTTP 400" in msg and ("extra_body" in kw or "json_schema" in kw):
                retry_kw = dict(kw)
                extra = dict(retry_kw.get("extra_body") or {})
                extra.pop("reasoning_effort", None)
                if extra:
                    retry_kw["extra_body"] = extra
                else:
                    retry_kw.pop("extra_body", None)
                if retry_kw.get("json_schema") is not None:
                    retry_kw["json_schema"] = None
                # 若还是 400 且因 response_format，lfa.call_chat 自身还会再剥一次重试
                content, m = _lfa.call_chat(spec["base_url"], spec["model"], list(messages), **retry_kw)
            else:
                raise
    m = dict(m or {})
    m["provider_id"] = spec["id"]
    return str(content or ""), m


def _probe_cache_put(pid: str, now: float, out: Dict[str, Any], default_ttl: float) -> None:
    code = str(out.get("error_code") or "")
    if code in ("auth_failed", "insufficient_balance", "forbidden"):
        real_ttl = 180.0
    elif code in ("rate_limited", "timeout", "call_error", "conn_refused") or code.startswith("http_5"):
        real_ttl = min(default_ttl, 20.0)
    else:
        real_ttl = default_ttl
    with _PROBE_LOCK:
        _PROBE_CACHE[pid] = (now + real_ttl, out)


def probe_provider(pid: str, force: bool = False, ttl: float = 45.0, timeout: float = 10.0,
                   local_timeout_ms: int = 200) -> Dict[str, Any]:
    """真实探活（带 TTL 缓存，存 (过期时间戳, out)）。返回不含 Key 的状态 dict。"""
    now = time.time()
    with _PROBE_LOCK:
        hit = _PROBE_CACHE.get(pid)
        if hit and not force and now < hit[0]:
            out = dict(hit[1])
            out["cache_hit"] = True
            return out
    spec = provider_info(pid, with_secret=True)
    if spec is None:
        return {"id": pid, "ok": False, "error_code": "no_profile", "error": "provider 未定义", "probed_at": now}
    kind = spec["kind"]
    if kind == "local" or spec.get("local_port"):
        port = spec.get("local_port")
        if port and not _port_open("127.0.0.1", int(port), timeout=local_timeout_ms / 1000.0):
            out = {"id": pid, "kind": kind, "ok": False, "error_code": "local_port_closed",
                   "error": "本地端口 %s 未监听" % port, "latency_ms": 0.0, "probed_at": now, "cache_hit": False}
            _probe_cache_put(pid, now, out, ttl)
            return out
    if kind == "online" and not spec.get("api_key"):
        out = {"id": pid, "kind": kind, "ok": False, "error_code": "missing_api_key",
               "error": "缺少 API Key", "probed_at": now, "cache_hit": False}
        _probe_cache_put(pid, now, out, ttl)
        return out

    t0 = time.time()
    try:
        _raw_chat(spec, [{"role": "user", "content": "只回复两个字：正常"}], max_tokens=8,
                  temperature=0.0, timeout=timeout, online_reasoning_off=True, disable_thinking=True)
        lat_ms = round((time.time() - t0) * 1000.0, 1)
        out = {"id": pid, "kind": kind, "model": spec["model"], "label": spec["label"],
               "ok": True, "error_code": "", "latency_ms": lat_ms, "probed_at": now, "cache_hit": False}
    except Exception as e:
        lat_ms = round((time.time() - t0) * 1000.0, 1)
        msg = str(e)
        code = "call_error"
        m_http = re.search(r"LLM HTTP (\d+)", msg)
        if m_http:
            hc = int(m_http.group(1))
            code = {401: "auth_failed", 403: "forbidden", 402: "insufficient_balance",
                    404: "model_not_found", 429: "rate_limited"}.get(hc, "http_%d" % hc)
        elif "10061" in msg or "Connection refused" in msg or "ConnectError" in msg:
            code = "conn_refused"
        elif "timed out" in msg or "timeout" in msg.lower() or "ReadTimeout" in msg or "ConnectTimeout" in msg:
            code = "timeout"
        out = {"id": pid, "kind": kind, "model": spec["model"], "label": spec["label"],
               "ok": False, "error_code": code, "error": msg[:180], "latency_ms": lat_ms,
               "probed_at": now, "cache_hit": False}
    _probe_cache_put(pid, now, out, ttl)
    return dict(out)


def make_call_fn(spec: Dict[str, Any], online_reasoning_off: bool = True,
                 allow_local_json_schema: bool = True):
    """构造可直接传给 process_item_opt(call_fn=...) 的函数（含分模型并发锁与 400 降级）。"""
    def call_fn(base_url_arg, model_arg, messages, **kw):
        kw = dict(kw)
        kw.pop("cache_prompt", None)
        js = kw.get("json_schema")
        if not allow_local_json_schema or spec["kind"] != "local":
            js = None
        kw["json_schema"] = js
        content, m = _raw_chat(
            spec, messages,
            max_tokens=int(kw.get("max_tokens") or 384),
            temperature=float(kw.get("temperature") or 0.0),
            timeout=float(kw.get("timeout") or 60.0),
            online_reasoning_off=online_reasoning_off,
            json_schema=js, json_mode=bool(kw.get("json_mode")),
            disable_thinking=True if spec["kind"] == "local" else False,
        )
        return content, m
    return call_fn


_EARLY_FAIL_KEYS = {"selected_lines": [], "chosen_cid": None, "guard": None, "llm_calls": 0,
                    "prompt_tokens": 0, "completion_tokens": 0, "llm_wall_sec": 0.0}


def run_llm_opt(meta: Dict[str, Any], asr_lines: Sequence[Any], candidates: Sequence[Dict[str, Any]],
                pid: str, skill_overrides: Optional[Dict[str, Any]] = None,
                response_cache_dir: Optional[str] = None,
                online_reasoning_off: bool = True,
                base_url_override: Optional[str] = None,
                model_override: Optional[str] = None) -> Dict[str, Any]:
    """用指定 provider 跑 W44.2 索引区间选句工作流（不写任何生产缓存）。"""
    t0 = time.time()
    spec = provider_info(pid, with_secret=True)
    if spec is None:
        return dict(_EARLY_FAIL_KEYS, **{"ok": False, "status": "no_profile", "error": "未知 provider: %s" % pid,
                                        "format_fail": True, "fail_kind": "call_error", "elapsed_sec": 0.0, "provider": pid})
    if base_url_override:
        spec["base_url"] = str(base_url_override).rstrip("/")
    if model_override:
        spec["model"] = str(model_override)
    if spec["kind"] == "online" and not spec.get("api_key"):
        return dict(_EARLY_FAIL_KEYS, **{"ok": False, "status": "missing_api_key", "error": "缺少 API Key",
                                        "format_fail": True, "fail_kind": "call_error", "elapsed_sec": 0.0, "provider": pid})

    sk = br.skill_profile(pid, skill_overrides)
    asr_list = list(asr_lines or [])
    m2 = dict(meta)
    m2["asr_lines"] = asr_list
    call_fn = make_call_fn(spec, online_reasoning_off=online_reasoning_off)

    rc = None
    if sk.get("cache_response"):
        try:
            from index_select import ResponseCache  # type: ignore
            rc = ResponseCache(response_cache_dir) if response_cache_dir else None
        except Exception:
            rc = None

    res = None
    err = None
    try:
        res = _ow.process_item_opt(
            m2, candidates=list(candidates or []),
            base_url=spec["base_url"], model=spec["model"], api_key=spec.get("api_key") or "",
            call_fn=call_fn, response_cache=rc,
            threshold=float(sk["threshold"]), retries=int(sk["retries"]),
            top_k=int(sk["top_k"]), max_k=int(sk["max_k"]),
            max_lines_per_cand=int(sk["max_lines_per_cand"]), asr_max_items=int(sk["asr_max_items"]),
            mode=str(sk["mode"]), fallback_mode=str(sk["fallback_mode"]),
            temperature=float(sk["temperature"]), timeout=float(sk["timeout_sec"]),
            json_mode=bool(sk.get("json_mode", False)), max_tokens_cap=int(sk["max_tokens_cap"]),
            long_candidate_max_lines=int(sk.get("long_candidate_max_lines") or 160),
        )
    except Exception as e:
        err = "%s: %s" % (type(e).__name__, str(e)[:200])

    wall = round(time.time() - t0, 3)
    if res is None:
        return {"ok": False, "status": "workflow_exception", "error": err, "format_fail": True,
                "fail_kind": "call_error", "provider": pid, "model_name": spec["model"],
                "chosen_cid": None, "selected_lines": [], "guard": None, "llm_calls": 0,
                "prompt_tokens": 0, "completion_tokens": 0, "llm_wall_sec": 0.0, "elapsed_sec": wall,
                "llm_calls_detail": [], "elapsed_ms": round(wall * 1000.0, 1)}

    metrics = res.get("llm_metrics") or {}
    calls = metrics.get("calls") or []
    pt = sum(int(c.get("prompt_tokens") or 0) for c in calls)
    ct = sum(int(c.get("completion_tokens") or 0) for c in calls)
    lw = round(sum(float(c.get("wall_sec") or 0.0) for c in calls), 3)
    status = str(res.get("status") or "")
    call_errs = [str(c.get("error")) for c in calls if c.get("error")]
    fail_kind = None
    if status in ("llm_error_or_invalid_json", "selection_missing"):
        fail_kind = "call_error" if call_errs else "format_fail"
    # 区分「模型主动弃答」与「调用失败」：status 以 abstain 开头且 parse_ok 为 True 是干净弃答
    clean_abstain = status.startswith("abstain") and not call_errs
    format_fail = fail_kind is not None and not clean_abstain
    sel = [str(x) for x in (res.get("selected_lines") or [])]
    guard = res.get("hallucination_guard") or {}
    csm = res.get("chosen_candidate_meta") or {}
    first_err = call_errs[0] if call_errs else (res.get("error") or "")
    return {
        "ok": bool(sel) and status == "ok", "status": status, "parse_ok": bool(res.get("parse_ok")),
        "error": str(first_err or "")[:200] if not sel else "",
        "format_fail": format_fail, "fail_kind": fail_kind,
        "provider": pid, "model_name": spec["model"], "provider_label": spec["label"],
        "chosen_candidate_id": res.get("chosen_candidate_id"),
        "chosen_cid": res.get("effective_chosen_candidate_id") or res.get("chosen_candidate_id"),
        "chosen_track": csm.get("track_name"), "chosen_artist": csm.get("artist"), "chosen_source": csm.get("source"),
        "selected_lines": sel, "aligned_segments": res.get("aligned_segments"),
        "align_stats": (res.get("align_stats") or {}), "ranges": res.get("ranges"),
        "selection_mode": res.get("selection_mode"), "fallback_used": res.get("fallback_used"),
        "guard": {"escape": int(guard.get("hallucination_escape_count") or 0),
                  "accepted": guard.get("accepted_count"), "rejected": guard.get("rejected_count")},
        "llm_calls": len(calls), "llm_calls_detail": calls,
        "prompt_tokens": pt, "completion_tokens": ct,
        "llm_wall_sec": lw, "elapsed_sec": wall, "elapsed_ms": round(wall * 1000.0, 1),
        "clean_abstain": clean_abstain,
        "prescreen": {"uncertain": (res.get("prescreen") or {}).get("uncertain"),
                      "abstain": (res.get("prescreen") or {}).get("abstain"),
                      "reason": (res.get("prescreen") or {}).get("reason")},
    }


def should_switch_provider(res: Dict[str, Any]) -> bool:
    """判断该结果是否应该触发换下一个模型重试（干净弃答不换，避免乱试导致逃逸）。"""
    if res.get("format_fail"):
        return True
    st = str(res.get("status") or "")
    if st in ("workflow_exception", "no_profile", "missing_api_key"):
        return True
    g = res.get("guard") or {}
    if int(g.get("escape") or 0) > 0:
        return True
    if st in ("llm_error_or_invalid_json", "selection_missing", "harness_exception"):
        return True
    return False


def run_chain(meta: Dict[str, Any], asr_lines: Sequence[Any], candidates: Sequence[Dict[str, Any]],
              chain: Sequence[str], max_attempts: Optional[int] = None,
              probe_first: bool = True, per_call_overrides: Optional[Dict[str, Dict[str, Any]]] = None,
              skill_overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按 chain 顺序调用模型；遇探活失败/调用失败/坏JSON/逃逸自动切换下一模型。返回首个可用结果与 attempts 轨迹。"""
    t0 = time.time()
    attempts: List[Dict[str, Any]] = []
    last_res: Optional[Dict[str, Any]] = None
    used = 0
    max_n = int(max_attempts or max(len(chain), 1))
    for pid in chain:
        if used >= max_n:
            break
        if probe_first:
            st = probe_provider(pid)
            if not st.get("ok"):
                attempts.append({"provider": pid, "stage": "probe", "ok": False,
                                 "error_code": st.get("error_code"), "error": st.get("error", "")[:100],
                                 "latency_ms": st.get("latency_ms")})
                continue
        ov = dict(skill_overrides or {})
        if per_call_overrides and isinstance(per_call_overrides.get(pid), dict):
            ov.update(per_call_overrides[pid])
        r = run_llm_opt(meta, asr_lines, candidates, pid, skill_overrides=ov or None)
        used += 1
        last_res = r
        attempts.append({"provider": pid, "stage": "run", "ok": bool(r.get("ok")), "status": r.get("status"),
                         "n_sel": len(r.get("selected_lines") or []), "format_fail": bool(r.get("format_fail")),
                         "error": str(r.get("error") or "")[:120], "elapsed_sec": r.get("elapsed_sec"),
                         "llm_wall_sec": r.get("llm_wall_sec"), "prompt_tokens": r.get("prompt_tokens"),
                         "completion_tokens": r.get("completion_tokens"),
                         "llm_calls_n": int(r.get("llm_calls") or 0)})
        if not should_switch_provider(r):
            break

    out = last_res or {
        "ok": False, "status": "all_providers_unavailable_probe", "format_fail": True, "fail_kind": "call_error",
        "selected_lines": [], "chosen_cid": None, "llm_calls": 0, "prompt_tokens": 0, "completion_tokens": 0,
        "elapsed_sec": round(time.time() - t0, 3),
    }
    out = dict(out)
    # 汇总整条链所有真实运行尝试的 LLM 调用数与 token（含中途失败切换的那些次）
    run_attempts = [a for a in attempts if a.get("stage") == "run"]
    chain_pt = sum(int(a.get("prompt_tokens") or 0) for a in run_attempts)
    chain_ct = sum(int(a.get("completion_tokens") or 0) for a in run_attempts)
    chain_llm_wall = round(sum(float(a.get("llm_wall_sec") or 0.0) for a in run_attempts), 3)
    sum_calls = sum(int(a.get("llm_calls_n") or 0) for a in run_attempts)
    out["chain_attempts"] = attempts
    out["chain_providers_tried"] = [a["provider"] for a in attempts]
    out["chain_elapsed_sec"] = round(time.time() - t0, 3)
    out["chain_prompt_tokens"] = chain_pt
    out["chain_completion_tokens"] = chain_ct
    out["llm_calls"] = int(sum_calls)
    out["prompt_tokens"] = chain_pt
    out["completion_tokens"] = chain_ct
    out["llm_wall_sec"] = chain_llm_wall
    return out
