# -*- coding: utf-8 -*-
"""lyric_auto_policy.py —— 环境感知 + 经济性有限大模型自动决策策略（零干预默认开启）。

设计原则（战略文档 00_战略方向）：
1. 非模型流程是主干：规则高置信直接放行（0 次 LLM），规则安全弃答不乱调 LLM；
2. 大模型只做「版本/区间裁判」：仅当规则门控触发（版本难分、锚点弱、标签冲突、对齐跨度可疑）才调用，
   且只让模型输出索引区间（由 lyric_llm_router 走 W44.2 护栏管线执行）；
3. 跨电脑/网络/API 配置自适应：
   - 只把「当前真实监听可达」的本地模型与「真实轻量探活通过」的在线模型放进候选链；
   - 不在后台无感路径里擅自加载本地大模型（allow_local_autostart 默认 False），不抢用户显卡；
   - 在线模型按实测 RTT 分档；Pollinations 免 Key 端点因实测 FREE_LIMIT 402 大量失败，默认排除在自动链外；
   - 自动排序参考 `lyric_model_evidence.json`（由 29-case 基准测试真实结果生成），不拍脑袋写死；
4. 尊重配置：privacy_mode=true 绝不把歌词/ASR 发给任何在线 API；fallback_to_rule_on_llm_fail=true 时
   LLM 调用失败/弃答/低可信可回落规则结果并如实标注 degraded，绝不假装大模型跑过。

配置存储：ui_prefs key = `bm_lyric_auto_cfg`（值为 JSON 字符串，符合 portable_pack._clean_prefs_map 约束）。
"""
from __future__ import annotations

import json
from collections import deque
import os
import socket
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import paths as _paths
    _HERE = _paths.project_root()
except Exception:
    _HERE = os.path.dirname(os.path.abspath(__file__))

POLICY_VERSION = "lyric_auto_policy.1"
PREFS_KEY = "bm_lyric_auto_cfg"

# 经 29-case 混合回放标定的三档预算门控（纯物理/可解释信号；实测触发率与准确率见对比报告）：
#   eco:      触发 1/29 (3.4%)，Ling 裁判 25对/0错/4弃/0逃逸；纯本地 Spark 24/1/4/0
#   balanced: 触发 1/29 (3.4%)，与 eco 同准确率，跨度锚定阈值略宽 0.33（默认档）
#   quality:  触发 2/29 (6.9%)，额外复核「版本标签冲突」样本（实测 Ling 裁判仍 25/0/4/0 且不误伤 C03）
# 注：回放证明把近同版本 uncertain 大批量交给 LLM（17/29）反而会把规则选对的 C03 改错，因此默认不做宽门控。
BUDGET_GATES: Dict[str, Dict[str, Any]] = {
    "eco": {"llm_on_prescreen_uncertain": False, "llm_margin": 0.0, "llm_min_anchor_cov": 0.0,
            "llm_on_version_conflict": False, "llm_min_span_anchor_ratio": 0.30, "rule_direct_min_conf": 0.34},
    "balanced": {"llm_on_prescreen_uncertain": False, "llm_margin": 0.0, "llm_min_anchor_cov": 0.0,
                 "llm_on_version_conflict": False, "llm_min_span_anchor_ratio": 0.33, "rule_direct_min_conf": 0.38},
    "quality": {"llm_on_prescreen_uncertain": False, "llm_margin": 0.0, "llm_min_anchor_cov": 0.0,
                "llm_on_version_conflict": True, "llm_min_span_anchor_ratio": 0.35, "rule_direct_min_conf": 0.40},
}
BUDGET_LLM_TIMEOUT_SEC = {"eco": 10.0, "balanced": 15.0, "quality": 22.0}


DEFAULT_CFG: Dict[str, Any] = {
    "schema_v": 1,
    "enabled": True,                  # 默认开启：用户零操作即享自适应策略
    "budget": "auto",                 # auto | eco | balanced | quality
    "privacy_mode": False,            # True = 禁一切在线 LLM
    "allow_online": True,             # 允许在线 LLM（仍受 privacy_mode 约束）
    "allow_local": True,              # 允许已在线运行的本地 LLM
    "allow_local_autostart": False,   # 默认不擅自后台拉起本地模型进程
    "allow_anon_free_fallback": False,# Pollinations 免 Key 实测 FREE_LIMIT 402 多，默认不进自动链
    "provider_order_override": [],    # 非空时作为固定链（过滤不可达后）
    "max_provider_switches": 2,       # 失败最多切换模型次数
    "max_llm_calls_per_item": 3,      # 单曲裁判总预算（含重试）
    "fallback_to_rule_on_llm_fail": True,
    "gate_overrides": {},             # 传给 lyric_rule_opt.evaluate_llm_gate 的阈值覆盖
    "cfg_rev": 1,
}

# 本地候选模型（可用于歌词索引裁判）默认候选池：不纳入实测易错版的 0.8B / 0.3B / 0.5B
DEFAULT_LOCAL_CANDIDATES: Tuple[str, ...] = (
    "local_spark_1_7b", "local_minicpm5_1b_q4", "local_qwen35_2b",
    "local_minicpm5_1b_q8", "local_qwen35_4b", "local_qwen35_9b",
    "local_qwen3_4b", "local_qwen4_35b",
)
DEFAULT_ONLINE_CANDIDATES: Tuple[str, ...] = (
    "online_ling", "custom_glm", "online_deepseek",
)
ANON_PROVIDERS = ("online_pollinations_anon",)

# 内置兜底证据（在 lyric_model_evidence.json 未生成时使用；正式值以基准测试生成为准）
_FALLBACK_EVIDENCE: Dict[str, Dict[str, Any]] = (
{'custom_glm': {'abstain': 5,
                'avg_completion_tokens': 63.3,
                'avg_elapsed_sec': 2.97,
                'avg_prompt_tokens': 2464.7,
                'correct': 11,
                'escape': 0,
                'label': 'custom_glm',
                'other': 10,
                'wrong_version': 3},
 'local_minicpm5_1b_q4': {'abstain': 4,
                          'avg_completion_tokens': 32.6,
                          'avg_elapsed_sec': 0.31,
                          'avg_prompt_tokens': 2168.8,
                          'correct': 23,
                          'escape': 0,
                          'label': 'local_minicpm5_1b_q4',
                          'other': 0,
                          'wrong_version': 2},
 'local_minicpm5_1b_q4_cpu_only': {'abstain': 4,
                                   'avg_completion_tokens': 33.7,
                                   'avg_elapsed_sec': 0.96,
                                   'avg_prompt_tokens': 2248.2,
                                   'correct': 22,
                                   'escape': 0,
                                   'label': 'MiniCPM5-1B Q4 CPU推理(模拟弱机)',
                                   'ngl': 0,
                                   'other': 1,
                                   'wrong_version': 2},
 'local_qwen35_2b': {'abstain': 4,
                     'avg_completion_tokens': 36.7,
                     'avg_elapsed_sec': 0.48,
                     'avg_prompt_tokens': 2075.2,
                     'correct': 21,
                     'escape': 0,
                     'label': 'local_qwen35_2b',
                     'other': 0,
                     'wrong_version': 4},
 'local_qwen35_9b': {'abstain': 6,
                     'avg_completion_tokens': 53.4,
                     'avg_elapsed_sec': 1.17,
                     'avg_prompt_tokens': 2681.8,
                     'correct': 21,
                     'escape': 0,
                     'label': 'local_qwen35_9b',
                     'other': 0,
                     'wrong_version': 2},
 'local_spark_1_7b': {'abstain': 4,
                      'avg_completion_tokens': 33.2,
                      'avg_elapsed_sec': 0.52,
                      'avg_prompt_tokens': 2190.6,
                      'correct': 24,
                      'escape': 0,
                      'label': 'local_spark_1_7b',
                      'other': 0,
                      'wrong_version': 1},
 'online_deepseek': {'abstain': 4,
                     'avg_elapsed_sec': 5.0,
                     'correct': 10,
                     'escape': 1,
                     'label': 'DeepSeek(未实测29题,余额402待测)',
                     'other': 3,
                     'unmeasured': True,
                     'wrong_version': 3},
 'online_ling': {'abstain': 4,
                 'avg_completion_tokens': 27.2,
                 'avg_elapsed_sec': 4.83,
                 'avg_prompt_tokens': 2304.9,
                 'correct': 19,
                 'escape': 0,
                 'label': 'online_ling',
                 'other': 3,
                 'wrong_version': 3},
 'online_pollinations_anon': {'abstain': 4,
                              'avg_completion_tokens': 1.2,
                              'avg_elapsed_sec': 1.5,
                              'avg_prompt_tokens': 73.9,
                              'correct': 1,
                              'escape': 0,
                              'label': 'online_pollinations_anon',
                              'other': 24,
                              'wrong_version': 0}}
)

_EVID_CACHE: Tuple[float, Dict[str, Dict[str, Any]]] = (0.0, {})
_HW_CACHE: Tuple[float, Optional[Dict[str, Any]]] = (0.0, None)
_LOCAL_RUN_CACHE: Tuple[float, List[str]] = (0.0, [])
_ENV_LOCK = threading.Lock()
_RECENT_RUNS = deque(maxlen=20)


def load_measured_evidence() -> Dict[str, Dict[str, Any]]:
    global _EVID_CACHE
    with _ENV_LOCK:
        if time.time() - _EVID_CACHE[0] < 30 and _EVID_CACHE[1]:
            return dict(_EVID_CACHE[1])
    data = dict(_FALLBACK_EVIDENCE)
    p = os.path.join(_HERE, "lyric_model_evidence.json")
    try:
        if os.path.isfile(p):
            d = json.load(open(p, encoding="utf-8"))
            models = d.get("models") if isinstance(d, dict) else None
            if isinstance(models, dict):
                for k, v in models.items():
                    if isinstance(v, dict) and "correct" in v:
                        merged = dict(data.get(k) or {})
                        merged.update(v)
                        data[k] = merged
    except Exception:
        pass
    with _ENV_LOCK:
        _EVID_CACHE = (time.time(), data)
    return data


def load_cfg(raw: Optional[Any] = None) -> Dict[str, Any]:
    """读取并规范化配置；raw 为 None 时从 portable_pack.load_ui_prefs() 读取。"""
    cfg = dict(DEFAULT_CFG)
    val = raw
    if val is None:
        try:
            import portable_pack  # type: ignore
            val = (portable_pack.load_ui_prefs() or {}).get(PREFS_KEY)
        except Exception:
            val = None
    if isinstance(val, str) and val.strip():
        try:
            val = json.loads(val)
        except Exception:
            val = None
    if isinstance(val, dict):
        for k in DEFAULT_CFG:
            if k in val and val[k] is not None:
                if k in ("enabled", "privacy_mode", "allow_online", "allow_local", "allow_local_autostart",
                         "allow_anon_free_fallback", "fallback_to_rule_on_llm_fail"):
                    cfg[k] = bool(val[k])
                elif k in ("max_provider_switches", "max_llm_calls_per_item", "schema_v", "cfg_rev"):
                    try:
                        cfg[k] = int(val[k])
                    except (TypeError, ValueError):
                        pass
                elif k == "budget":
                    b = str(val[k] or "auto").lower()
                    if b in ("auto", "eco", "balanced", "quality"):
                        cfg[k] = b
                elif k in ("provider_order_override",):
                    if isinstance(val[k], list):
                        cfg[k] = [str(x) for x in val[k] if x][:6]
                elif k == "gate_overrides":
                    if isinstance(val[k], dict):
                        cfg[k] = dict(val[k])
    if cfg["privacy_mode"]:
        cfg["allow_online"] = False
    return cfg


def save_cfg(patch: Dict[str, Any]) -> Dict[str, Any]:
    """合并写入 ui_prefs（始终 replace=False，绝不覆盖其他 tab 的偏好）。"""
    cur = load_cfg()
    merged = dict(cur)
    if isinstance(patch, dict):
        for k in DEFAULT_CFG:
            if k in patch:
                merged[k] = patch[k]
    merged["schema_v"] = 1
    merged["cfg_rev"] = int(cur.get("cfg_rev") or 1) + 1
    import portable_pack  # type: ignore
    portable_pack.save_ui_prefs({PREFS_KEY: json.dumps(merged, ensure_ascii=False)}, replace=False)
    return load_cfg()


def _nvidia_vram() -> Optional[Dict[str, float]]:
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.used,memory.free", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2.5,
        )
        line = (r.stdout or "").strip().splitlines()[0]
        tot, used, free = [float(x.strip()) for x in line.split(",")[:3]]
        return {"vram_total_mb": tot, "vram_used_mb": used, "vram_free_mb": free}
    except Exception:
        return None


def classify_hw_tier(info: Dict[str, Any]) -> str:
    vtot = float(info.get("vram_total_mb") or 0)
    vfree = float(info.get("vram_free_mb") or 0)
    ram = float(info.get("ram_gb") or 0)
    has_nv = bool(info.get("has_nvidia")) and vtot > 0
    has_dgpu = bool(info.get("has_dgpu")) or has_nv
    if has_nv and vtot >= 12000 and ram >= 24:
        # 高配置卡但若当前显存几乎被别人吃满（剩 <2.5GB），本地自动链也应降级看待
        return "high" if vfree >= 2500 or vfree == 0 else "mid"
    if (has_nv and vtot >= 6000) or (has_dgpu and ram >= 16):
        return "mid"
    if has_dgpu:
        return "low"
    return "cpu_only"


def detect_hardware(force: bool = False) -> Dict[str, Any]:
    global _HW_CACHE
    with _ENV_LOCK:
        if not force and _HW_CACHE[1] and (time.time() - _HW_CACHE[0]) < 60:
            return dict(_HW_CACHE[1])
    info: Dict[str, Any] = {"cpu_name": "", "cpu_cores": max(2, (os.cpu_count() or 8) // 2),
                            "cpu_threads": os.cpu_count() or 8, "ram_gb": 16.0, "gpus": [],
                            "has_dgpu": False, "has_nvidia": False}
    try:
        import hw_detect  # type: ignore
        d = hw_detect.get_info() or {}
        for k in ("cpu_name", "cpu_cores", "cpu_threads", "ram_gb", "gpus", "has_dgpu", "has_nvidia"):
            if k in d and d[k] is not None:
                info[k] = d[k]
    except Exception:
        pass
    vram = _nvidia_vram()
    if vram:
        info.update(vram)
    else:
        info.update({"vram_total_mb": 0.0, "vram_used_mb": 0.0, "vram_free_mb": 0.0})
    info["hw_tier"] = classify_hw_tier(info)
    with _ENV_LOCK:
        _HW_CACHE = (time.time(), info)
    return dict(info)


def detect_local_running(cfg: Optional[Dict[str, Any]] = None) -> List[str]:
    """探测当前已监听的本地候选模型端口（150ms TCP，多线程并发；不擅自拉起未启动的模型）。"""
    try:
        import model_auto_tier as _mat  # noqa: WPS433
        _mat.ensure_registered()
    except Exception:
        pass
    cfg = cfg or load_cfg()
    if not cfg.get("allow_local", True):
        return []
    import lyric_llm_router as llr  # noqa: WPS433
    llr._ensure_custom_synced()  # noqa: SLF001
    try:
        import llm_lyric_bridge as br  # noqa: WPS433
        profiles = br.PROFILES
    except Exception:
        profiles = {}

    ports_to_check: Dict[str, int] = {}
    # 同端口不同权重只能有一个在监听（如 18101 可能是 qwen3_4b 或 qwen25_1_5b），仅按候选池与已知 1.7B/1B 特化端口判定
    ordered = list(DEFAULT_LOCAL_CANDIDATES)
    # 用户显式指定的本地模型（最高 35B，如 local_qwen4_35b）也纳入端口探活，不再只认默认 1B/1.7B
    for _op in (cfg.get("provider_order_override") or []):
        _op = str(_op or '').strip()
        if _op.startswith("local_") and _op not in ordered and _op in profiles:
            ordered.append(_op)
    for pid in ordered:
        prof = profiles.get(pid) or {}
        port = prof.get("local_port")
        if port:
            ports_to_check[pid] = int(port)
    # local_qwen25_1_5b / 其他旧端口不进默认自动候选（有实测更强替代）
    out: List[str] = []
    if ports_to_check:
        import concurrent.futures as cf
        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            fut_map = {ex.submit(_is_openai_local_server, p, 0.7): pid for pid, p in ports_to_check.items()}
            for fut in cf.as_completed(fut_map):
                pid = fut_map[fut]
                try:
                    if fut.result():
                        out.append(pid)
                except Exception:
                    pass
    # 保持 DEFAULT_LOCAL_CANDIDATES 顺序稳定
    out.sort(key=lambda x: DEFAULT_LOCAL_CANDIDATES.index(x) if x in DEFAULT_LOCAL_CANDIDATES else 99)
    return out


def _is_openai_local_server(port: int, timeout: float = 0.7) -> bool:
    try:
        import urllib.request
        with urllib.request.urlopen("http://127.0.0.1:%d/v1/models" % int(port), timeout=timeout) as resp:
            if int(getattr(resp, "status", 200) or 200) != 200:
                return False
            body = json.loads(resp.read(65536).decode("utf-8", "ignore"))
            return isinstance(body, dict) and isinstance(body.get("data"), list)
    except Exception:
        return False


def _tcp_open(host: str, port: int, timeout: float) -> bool:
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


def probe_online_for_policy(cfg: Optional[Dict[str, Any]] = None, force: bool = False) -> Dict[str, Any]:
    """并发真实探活在线候选模型，返回可用列表、各模型探活信息与网络档位。"""
    cfg = cfg or load_cfg()
    cands = list(DEFAULT_ONLINE_CANDIDATES)
    if cfg.get("allow_anon_free_fallback"):
        cands += [x for x in ANON_PROVIDERS if x not in cands]
    if not cfg.get("allow_online") or cfg.get("privacy_mode"):
        return {"allow_online": False, "usable": [], "probes": {}, "best_rtt_ms": None, "net_tier": "offline"}

    import lyric_llm_router as llr  # noqa: WPS433
    probes: Dict[str, Any] = {}
    import concurrent.futures as cf
    with cf.ThreadPoolExecutor(max_workers=min(5, max(1, len(cands)))) as ex:
        futs = {ex.submit(llr.probe_provider, pid, force, 45.0, 8.0): pid for pid in cands}
        for f in futs:
            pid = futs[f]
            try:
                probes[pid] = f.result()
            except Exception as e:
                probes[pid] = {"id": pid, "ok": False, "error_code": "probe_exception", "error": str(e)[:100]}
    usable = [pid for pid in cands if (probes.get(pid) or {}).get("ok")]
    best_rtt = min([float(probes[p].get("latency_ms") or 99999) for p in usable], default=None)
    if not usable:
        net_tier = "offline"
    elif best_rtt is not None and best_rtt < 2500:
        net_tier = "fast"
    elif best_rtt is not None and best_rtt < 8000:
        net_tier = "ok"
    else:
        net_tier = "slow"
    return {"allow_online": True, "usable": usable, "probes": probes,
            "best_rtt_ms": best_rtt, "net_tier": net_tier}


def build_env_snapshot(cfg: Optional[Dict[str, Any]] = None, force_probe: bool = False) -> Dict[str, Any]:
    cfg = cfg or load_cfg()
    hw = detect_hardware(force=force_probe)
    local_running = detect_local_running(cfg)
    net = probe_online_for_policy(cfg, force=force_probe)
    return {
        "hw": hw, "hw_tier": hw.get("hw_tier") or "mid",
        "local_running": local_running,
        "net": net, "net_tier": net.get("net_tier") or "offline",
        "online_usable": list(net.get("usable") or []),
        "online_best_rtt_ms": net.get("best_rtt_ms"),
        "ts": time.time(),
    }


def _score_model_for_role(pid: str, ev: Dict[str, Any], role: str) -> float:
    """按实测 correct/wrong/escape 与速度给模型打分（错版与逃逸重罚，因为代价远高于弃答）。"""
    c = float(ev.get("correct") or 0)
    w = float(ev.get("wrong_version") or 0)
    esc = float(ev.get("escape") or 0)
    other = float(ev.get("other") or 0)
    t = float(ev.get("avg_elapsed_sec") or 2.0)
    # 正确 +4，错版 -3.2，逃逸 -5，调用/格式失败 -1.2，耗时轻罚
    s = c * 4.0 - w * 3.2 - esc * 5.0 - other * 1.2 - min(20.0, max(0.0, t - 0.5) * 1.5)
    if role == "fast_local":
        s -= min(8.0, max(0.0, t - 0.8) * 2.0)
    return s


def _filter_usable_chain(chain: Sequence[str], env: Dict[str, Any], cfg: Dict[str, Any],
                         evidence: Dict[str, Dict[str, Any]]) -> List[str]:
    local_ok = set(env.get("local_running") or []) if cfg.get("allow_local") else set()
    online_ok = set(env.get("online_usable") or []) if cfg.get("allow_online") and not cfg.get("privacy_mode") else set()
    override_local = set(str(x) for x in (cfg.get("provider_order_override") or []) if x)
    allow_local_autostart = bool(cfg.get("allow_local_autostart"))
    out: List[str] = []
    for pid in chain:
        if pid in ANON_PROVIDERS and not cfg.get("allow_anon_free_fallback"):
            continue
        # 证据里调用/格式失败率过高的模型（如 Pollinations）不进自动链
        ev = evidence.get(pid) or {}
        n_ev = sum(int(ev.get(k) or 0) for k in ("correct", "wrong_version", "abstain", "escape", "other"))
        if n_ev >= 20 and float(ev.get("other") or 0) / max(1, n_ev) > 0.25:
            continue
        is_online = not str(pid).startswith("local_")
        if is_online:
            if pid in online_ok and pid not in out:
                out.append(pid)
        else:
            # 本地只收当前已监听的；或用户显式在 override 中指定且允许自动拉起（先放行进链，由后端负责拉起/提示）
            if (pid in local_ok or (pid in override_local and allow_local_autostart)) and pid not in out:
                out.append(pid)
    return out


def decide_plan(rule_res: Optional[Dict[str, Any]] = None, env: Optional[Dict[str, Any]] = None,
                cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """根据环境 + 规则体检结果 + 用户预算配置，给出当前这首的自动执行计划。

    经济性优化：规则高置信直通 / 规则安全弃答时完全不发起在线探活或本地端口扫描（0 额外网络开销）。
    """
    import lyric_rule_opt as lro  # noqa: WPS433

    cfg = cfg or load_cfg()
    budget = cfg.get("budget") or "auto"
    budget_resolved = budget if budget in BUDGET_GATES else "balanced"

    gate_ov = dict(BUDGET_GATES.get(budget_resolved) or BUDGET_GATES["balanced"])
    if isinstance(cfg.get("gate_overrides"), dict):
        for k, v in cfg["gate_overrides"].items():
            if v is not None:
                gate_ov[k] = v

    if not cfg.get("enabled"):
        return {
            "policy_version": POLICY_VERSION, "mode": "legacy_rule_only", "call_llm": False,
            "llm_chain": [], "rule_gate_need_llm": False, "fallback_to_rule_on_llm_fail": True,
            "max_provider_switches": 0, "budget_resolved": budget_resolved,
            "gate_overrides_used": gate_ov, "reasons": ["policy_disabled"],
        }

    if rule_res is not None:
        gate_need_llm, gate_reasons = lro.evaluate_llm_gate(rule_res, gate_ov)
        gate_need_llm = bool(gate_need_llm and not rule_res.get("rule_abstain"))
        reasons = ["budget_resolved=%s" % budget_resolved] + ["gate:" + r for r in gate_reasons[:3]]

        if rule_res.get("rule_abstain"):
            return {
                "policy_version": POLICY_VERSION, "mode": "safe_abstain", "call_llm": False,
                "llm_chain": [], "rule_gate_need_llm": False, "rule_gate_reasons": gate_reasons,
                "fallback_to_rule_on_llm_fail": bool(cfg.get("fallback_to_rule_on_llm_fail")),
                "max_provider_switches": int(cfg.get("max_provider_switches") or 2),
                "budget_resolved": budget_resolved, "gate_overrides_used": gate_ov,
                "reasons": reasons + ["rule_safe_abstain_no_llm"],
            }
        if not gate_need_llm and rule_res:
            # 高置信直通：不构建 env、不做任何网络探活
            hw_t = (env or {}).get("hw_tier")
            if not hw_t:
                try:
                    hw_t = detect_hardware().get("hw_tier")
                except Exception:
                    hw_t = "mid"
            return {
                "policy_version": POLICY_VERSION, "mode": "rule_only", "call_llm": False,
                "llm_chain": [], "rule_gate_need_llm": False, "rule_gate_reasons": gate_reasons,
                "fallback_to_rule_on_llm_fail": bool(cfg.get("fallback_to_rule_on_llm_fail")),
                "max_provider_switches": 0, "budget_resolved": budget_resolved,
                "gate_overrides_used": gate_ov, "hw_tier": hw_t, "net_tier": None,
                "reasons": reasons + ["rule_direct_pass_zero_llm"],
            }
    else:
        gate_need_llm, gate_reasons = True, ["preview_no_item_rule_signals"]
        reasons = ["budget_resolved=%s(preview)" % budget_resolved] + ["gate:" + gate_reasons[0]]

    if env is None:
        env = build_env_snapshot(cfg)
    evidence = load_measured_evidence()
    hw_tier = env.get("hw_tier") or (env.get("hw") or {}).get("hw_tier") or "mid"
    net_tier = env.get("net_tier") or (env.get("net") or {}).get("net_tier") or "offline"
    reasons.append("env(hw=%s,net=%s)" % (hw_tier, net_tier))

    local_cands = [p for p in DEFAULT_LOCAL_CANDIDATES if p in (env.get("local_running") or [])]
    if budget_resolved == "eco":
        light_first = [p for p in ("local_spark_1_7b", "local_minicpm5_1b_q4", "local_minicpm5_1b_q8", "local_qwen35_2b") if p in local_cands]
        local_cands = light_first + [p for p in local_cands if p not in light_first]
    role_local = "cpu_local" if hw_tier in ("cpu_only", "low") else "fast_local"
    local_sorted = sorted(local_cands, key=lambda p: -_score_model_for_role(p, evidence.get(p) or {}, role_local))

    online_cands = list(env.get("online_usable") or [])
    online_sorted = sorted(online_cands, key=lambda p: -_score_model_for_role(p, evidence.get(p) or {}, "online"))

    if cfg.get("provider_order_override"):
        chain = _filter_usable_chain(cfg["provider_order_override"], env, cfg, evidence)
        reasons.append("provider_order_override_filtered")
    elif hw_tier in ("cpu_only", "low"):
        if net_tier in ("fast", "ok") and online_sorted and budget_resolved != "eco":
            chain = online_sorted + local_sorted
            reasons.append("weak_pc_online_first")
        elif net_tier in ("fast", "ok") and online_sorted and local_sorted:
            chain = (local_sorted[:1] + online_sorted) if net_tier != "slow" else online_sorted
            reasons.append("weak_pc_hybrid")
        else:
            chain = local_sorted
            reasons.append("weak_pc_local_or_rule")
    else:
        if budget_resolved == "eco":
            chain = (local_sorted + online_sorted) if local_sorted else online_sorted
            reasons.append("eco_local_free_first_chain")
        elif online_sorted and net_tier in ("fast", "ok"):
            # 实测：跨度锚定失配类门控上，本地 1B/1.7B 容易复刻规则错版，而在线 Ling 能改对版本；
            # 门控只触发极少数歌曲，在线优先的全局摊销耗时极小，本地模型作为在线失败/超时备链。
            chain = online_sorted + local_sorted
            reasons.append("balanced_online_judge_first_local_backup_chain")
        else:
            chain = local_sorted + online_sorted
            reasons.append("offline_or_slow_net_local_primary_chain")

    chain = _filter_usable_chain(chain, env, cfg, evidence)
    has_override = bool(cfg.get("provider_order_override"))
    if has_override:
        # 用户显式指定介入模型：只要指定模型在线就直接介入，不再受规则小门控拦截
        max_sw = min(max(0, int(cfg.get("max_provider_switches") or 2)), max(0, len(chain) - 1))
        call_llm = bool(chain)
        reasons.append("user_provider_order_override")
        if not chain:
            reasons.append("override_models_offline_need_start:" + ",".join(str(x) for x in cfg.get("provider_order_override")[:3]))
    else:
        max_sw = min(int(cfg.get("max_provider_switches") or 2), max(0, len(chain) - 1))
        call_llm = bool(gate_need_llm and chain)
        if gate_need_llm and not chain:
            reasons.append("gate_wants_llm_but_no_usable_provider_degrade_to_rule")

    mode = ("model_override" if call_llm else "model_override_offline") if has_override else ("rule_llm_gate" if call_llm else "rule_only")
    return {
        "policy_version": POLICY_VERSION,
        "mode": mode,
        "call_llm": call_llm,
        "llm_chain": chain[: max(1, max_sw + 1)],
        "rule_gate_need_llm": bool(gate_need_llm),
        "rule_gate_reasons": gate_reasons,
        "fallback_to_rule_on_llm_fail": bool(cfg.get("fallback_to_rule_on_llm_fail")),
        "max_provider_switches": max_sw,
        "max_llm_calls_per_item": int(cfg.get("max_llm_calls_per_item") or 3),
        "budget_resolved": budget_resolved,
        "gate_overrides_used": gate_ov,
        "hw_tier": hw_tier, "net_tier": net_tier,
        "env_summary": {"local_running": list(env.get("local_running") or []),
                        "online_usable": list(env.get("online_usable") or []),
                        "online_best_rtt_ms": env.get("online_best_rtt_ms")},
        "reasons": reasons,
    }


def _record_run(out: Dict[str, Any], meta: Dict[str, Any]) -> Dict[str, Any]:
    try:
        _RECENT_RUNS.appendleft({
            "ts": round(time.time(), 1), "bvid": str((meta or {}).get("bvid") or (meta or {}).get("key") or "")[:32],
            "title": str((meta or {}).get("title") or "")[:40], "status": out.get("status"),
            "source": out.get("source"), "llm_used": out.get("llm_used"),
            "llm_provider_used": out.get("llm_provider_used"), "chosen_cid": out.get("chosen_cid"),
            "n_lines": len(out.get("selected_lines") or []), "prompt_tokens": out.get("prompt_tokens"),
            "elapsed_sec": out.get("elapsed_sec"), "degraded": out.get("degraded"),
            "mode": out.get("mode"), "budget": out.get("budget"),
        })
    except Exception:
        pass
    return out


def run_auto(meta: Dict[str, Any], asr_lines: Sequence[Any], candidates: Sequence[Dict[str, Any]],
             cfg: Optional[Dict[str, Any]] = None, env: Optional[Dict[str, Any]] = None,
             prefer_online_judge: bool = True, timeout_sec_override: Optional[float] = None) -> Dict[str, Any]:
    """统一自动歌词裁判入口（生产与 MCP 共用）：

    流程：L1 lyric_rule_opt 清洗+预筛+区间裁剪 → L2 环境/预算门控 → （仅触发时）L3 run_chain 索引区间裁判。
    写回安全：本函数只返回结果字典，不写任何生产缓存/文件；P0 用户锁定与降级保护由上层调用方负责。
    """
    import lyric_rule_opt as lro  # noqa: WPS433
    import lyric_llm_router as llr  # noqa: WPS433

    t_all = time.time()
    cfg = cfg or load_cfg()
    budget0 = cfg.get("budget") or "auto"
    # 先用预算档门控跑规则（budget=auto 在 decide_plan 内解析，这里先按 balanced 跑再用解析档重评门控）
    pre_b = budget0 if budget0 in BUDGET_GATES else "balanced"
    gov_pre = dict(BUDGET_GATES.get(pre_b) or BUDGET_GATES["balanced"])
    gov_pre.update({k: v for k, v in (cfg.get("gate_overrides") or {}).items() if v is not None})
    rule_res = lro.run_rule_opt(meta, asr_lines, candidates, gate_overrides=gov_pre)

    plan = decide_plan(rule_res, env=env, cfg=cfg)
    b_res = plan.get("budget_resolved") or "balanced"
    if b_res != pre_b and not cfg.get("gate_overrides"):
        rule_res = lro.run_rule_opt(meta, asr_lines, candidates, gate_overrides=BUDGET_GATES.get(b_res) or BUDGET_GATES["balanced"])
        plan = decide_plan(rule_res, env=env, cfg=cfg)
        plan["gate_overrides_used"] = dict(BUDGET_GATES.get(b_res) or BUDGET_GATES["balanced"])
    plan["gate_overrides_used"] = plan.get("gate_overrides_used") or (dict(BUDGET_GATES.get(b_res) or BUDGET_GATES["balanced"]))

    rule_lines = list(rule_res.get("selected_lines") or [])
    rule_cid = rule_res.get("chosen_candidate_id")
    base_out: Dict[str, Any] = {
        "policy_version": POLICY_VERSION,
        "mode": plan.get("mode"),
        "budget": b_res,
        "plan_reasons": list(plan.get("reasons") or []),
        "gate_reasons": list(plan.get("rule_gate_reasons") or []),
        "rule_confidence": rule_res.get("confidence"),
        "rule_elapsed_ms": rule_res.get("elapsed_ms"),
        "degraded": False,
        "llm_used": False,
        "llm_provider_used": None,
        "llm_calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "llm_wall_sec": 0.0,
    }

    def _rule_payload(status: str, extra_reason: str = "") -> Dict[str, Any]:
        out = dict(base_out)
        ok = status == "ok" and len(rule_lines) >= 5
        out.update({
            "ok": ok, "status": status, "source": "rule_opt",
            "chosen_cid": rule_cid if ok else None,
            "chosen_candidate_id": rule_cid if ok else None,
            "selected_lines": rule_lines if ok else [],
            "ranges": list(rule_res.get("ranges") or []) if ok else [],
            "span_info": (rule_res.get("signals") or {}).get("span_info"),
            "rule_signals_brief": {k: (rule_res.get("signals") or {}).get(k) for k in
                                   ("prescreen_abstain", "anchor_cov", "span_anchor_ratio", "inst_hint", "confidence_not_used")},
            "elapsed_sec": round(time.time() - t_all, 3),
            "plan": plan,
        })
        if extra_reason:
            out["llm_fallback_reason"] = extra_reason
            if plan.get("call_llm"):
                out["degraded"] = True
        return _record_run(out, meta)

    if rule_res.get("rule_abstain") or plan.get("mode") == "safe_abstain":
        return _record_run(_rule_payload("abstain"), meta)

    if not plan.get("call_llm") or not plan.get("llm_chain"):
        return _record_run(_rule_payload("ok"), meta)

    chain = list(plan.get("llm_chain") or [])
    b_res = plan.get("budget_resolved") or "balanced"
    timeout_sec = float(timeout_sec_override or BUDGET_LLM_TIMEOUT_SEC.get(b_res) or 15.0)
    sk_ov = {"timeout_sec": timeout_sec, "retries": 0, "max_tokens_cap": 512}
    # 本地模型推理快，超时再收紧，避免本地服务卡死拖长单曲耗时
    local_timeout = min(timeout_sec, 10.0)

    # run_chain 用统一 timeout_sec；对纯本地链收紧到 local_timeout
    if all(str(p).startswith("local_") for p in chain):
        sk_ov["timeout_sec"] = local_timeout

    llm_res = llr.run_chain(
        meta, asr_lines, candidates, chain,
        max_attempts=min(len(chain), int(plan.get("max_provider_switches") or 2) + 1),
        probe_first=True, skill_overrides=sk_ov,
    )

    llm_cid = llm_res.get("chosen_cid") or llm_res.get("chosen_candidate_id")
    llm_lines = list(llm_res.get("selected_lines") or [])
    guard = llm_res.get("guard") or {}
    pool_ids = {str(c.get("candidate_id")) for c in (candidates or []) if isinstance(c, dict) and c.get("candidate_id")}
    llm_ok = (
        not llr.should_switch_provider(llm_res)
        and str(llm_res.get("status") or "") == "ok"
        and len(llm_lines) >= 5
        and llm_cid is not None
        and str(llm_cid) in pool_ids
        and int(guard.get("escape") or 0) == 0
    )
    attempts_brief = [
        {"provider": a.get("provider"), "ok": a.get("ok"), "status": a.get("status"),
         "error_code": (str(a.get("error") or "")[:80] if not a.get("ok") else None),
         "elapsed_sec": a.get("elapsed_sec")}
        for a in (llm_res.get("chain_attempts") or [])
    ]

    if llm_ok:
        out = dict(base_out)
        out.update({
            "ok": True, "status": "ok", "source": "llm_judge", "llm_used": True,
            "llm_provider_used": llm_res.get("provider"),
            "llm_provider_label": llm_res.get("provider_label") or llm_res.get("model_name"),
            "chosen_cid": str(llm_cid), "chosen_candidate_id": str(llm_cid),
            "chosen_track": llm_res.get("chosen_track"),
            "selected_lines": llm_lines,
            "ranges": llm_res.get("ranges") or [],
            "aligned_segments": llm_res.get("aligned_segments"),
            "align_stats": llm_res.get("align_stats"),
            "llm_calls": int(llm_res.get("llm_calls") or 0),
            "prompt_tokens": int(llm_res.get("prompt_tokens") or 0),
            "completion_tokens": int(llm_res.get("completion_tokens") or 0),
            "llm_wall_sec": round(float(llm_res.get("llm_wall_sec") or 0.0), 3),
            "chain_attempts": attempts_brief,
            "differs_from_rule": str(llm_cid) != str(rule_cid),
            "elapsed_sec": round(time.time() - t_all, 3),
            "plan": plan,
        })
        return _record_run(out, meta)

    # H1 回落：LLM 调用失败/超时/弃答/护栏逃逸时回到规则结果，如实记 degraded（若规则本身 ok）
    fb = _rule_payload("ok", extra_reason="llm_not_accepted:%s" % str(llm_res.get("status") or "abstain")[:60])
    fb["chain_attempts"] = attempts_brief
    fb["llm_calls"] = int(llm_res.get("llm_calls") or 0)
    fb["prompt_tokens"] = int(llm_res.get("prompt_tokens") or 0)
    fb["completion_tokens"] = int(llm_res.get("completion_tokens") or 0)
    fb["llm_wall_sec"] = round(float(llm_res.get("llm_wall_sec") or 0.0), 3)
    fb["elapsed_sec"] = round(time.time() - t_all, 3)
    if not cfg.get("fallback_to_rule_on_llm_fail", True):
        # 用户显式关闭回落时，不强行给规则结果（仅异常模式用；默认 True）
        out = dict(base_out)
        out.update({"ok": False, "status": "llm_abstain_or_failed", "source": "llm_judge",
                    "chosen_cid": None, "chosen_candidate_id": None, "selected_lines": [], "ranges": [],
                    "llm_calls": fb["llm_calls"], "prompt_tokens": fb["prompt_tokens"],
                    "completion_tokens": fb["completion_tokens"], "elapsed_sec": fb["elapsed_sec"], "plan": plan})
        return _record_run(out, meta)
    return _record_run(fb, meta)


def get_status(force_probe: bool = False) -> Dict[str, Any]:
    """供 HTTP /api/lyric/auto_policy/status 与 UI 面板使用的脱敏状态快照。"""
    cfg = load_cfg()
    env = build_env_snapshot(cfg, force_probe=force_probe)
    # 预览一条「需要裁判」时的候选链（取第一条非 abstain 预览链）
    plan_preview = decide_plan(None, env=env, cfg=cfg)
    probes_safe: Dict[str, Any] = {}
    for pid, pr in (env.get("net", {}).get("probes") or {}).items():
        probes_safe[pid] = {k: pr.get(k) for k in ("id", "label", "model", "ok", "error_code", "latency_ms", "cache_hit")}
    ev = load_measured_evidence()
    ev_brief = {}
    for pid in sorted(ev.keys()):
        m = ev[pid] or {}
        ev_brief[pid] = {k: m.get(k) for k in ("correct", "wrong_version", "abstain", "escape", "other", "avg_elapsed_sec")}
    return {
        "ok": True,
        "policy_version": POLICY_VERSION,
        "cfg": cfg,
        "hw_tier": env.get("hw_tier"),
        "hardware": {k: (env.get("hw") or {}).get(k) for k in ("cpu_name", "cpu_cores", "ram_gb", "vram_total_mb", "vram_free_mb")},
        "local_running": list(env.get("local_running") or []),
        "online_usable": list(env.get("online_usable") or []),
        "online_probes": probes_safe,
        "net_tier": env.get("net_tier"),
        "online_best_rtt_ms": env.get("online_best_rtt_ms"),
        "preview_chain_when_gate_triggers": list(plan_preview.get("llm_chain") or []),
        "budget_gates": BUDGET_GATES,
        "evidence": ev_brief,
        "recent_runs": list(_RECENT_RUNS),
        "ts": round(time.time(), 1),
    }
