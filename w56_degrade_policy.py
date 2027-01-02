# -*- coding: utf-8 -*-
"""W56 · 性能降级阶梯 L0–L3 + 资源感知 AI 介入策略（消费 W56-A Capability Router）。

与契约 work/w56_contract/CONTRACT.md 对齐：
  §1 4 主档语义映射到歌词/对话降级档：
       L0 旗舰      ↔ t2 高配档 Qwen3.5-9B（网关可达时允许 t3 网关档 Qwen4-35B-A3B 做顶配仲裁）
       L1 标准16GB  ↔ t1 标准档 Qwen3.5-4B
       L2 紧凑8GB   ↔ t0 极低配 Qwen3.5-2B/0.8B（默认不自动调 AI；0.8B 不用于找词）
       L3 最低      ↔ 不加载模型：只 B 站现成字幕 + 缓存 + 提示
  §2 所有模型选择/回退都交给 Capability Router（w56_router_adapter.call_router）；
     本模块只做：档位判定、资源/负载门槛、构造契约请求、原样消费路由结果、必要时否决（绝不自己换模型）。
  §3 决策接口 decide() 返回 {level, allow_ai, task, route?, reasons, cache_ver}；cache_ver='w56-lyr-1'。
  §4 真实预算：只用「可用内存 / 空闲显存」判资源；无剩余资源不加载模型；播放/全屏/特效优先让路。
  §5 默认程序化优先；只有档位开启且资源允许才调 AI 关键节点（S2 钩子注册后由 invoke_ai_node 调）。

资源探测字段遵循 GET /api/hardware 契约（ram.total_gb/avail_gb、vram.total_gb/free_gb、gpu.name/backend、
cpu.name/cores/arch、disk.models_free_gb、shared_gpu_gb、os、bottleneck），可注入 mock；也兼容旧扁平字段。
feature flag：BM_W56_DEGRADE 默认 1；=0 时本模块全部旁路（orchestrator 走原管线）。
"""
from __future__ import annotations

import copy
import json
import os
import re
import socket
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

import w56_router_adapter as ra

MODULE_VERSION = "w56.0"
CACHE_VER = "w56-lyr-1"

LEVEL_ORDER: tuple = ("L0", "L1", "L2", "L3")
ALL_NODES: tuple = ("select_source", "phonetic_guess", "chunk_align", "bitran_clue", "global_verify")
NODE_LABELS: Dict[str, str] = {
    "select_source": "选源/候选仲裁",
    "phonetic_guess": "读音猜词/歧义裁决",
    "chunk_align": "分块打轴校验（只选行/锚点，不写歌词）",
    "bitran_clue": "外语译文→2–3 个原语言检索词（只产检索词，不产歌词）",
    "global_verify": "全局仲裁/校验（L0 专属）",
}
NODE_CONTEXT_TOKENS: Dict[str, int] = {
    "select_source": 4096, "phonetic_guess": 1536, "chunk_align": 6144,
    "bitran_clue": 1024, "global_verify": 8192,
}
#: 节点 → 契约 §2 task（global_verify 在长混剪/合集下用 longmix_judge）
def node_task(node: str, item: Optional[Dict[str, Any]] = None) -> str:
    node = str(node or "")
    if node in ("select_source", "phonetic_guess", "bitran_clue"):
        return "lyric_select"
    if node == "chunk_align":
        return "lyric_align"
    if node == "global_verify":
        try:
            if _is_longmix_item(item or {}):
                return "longmix_judge"
        except Exception:
            pass
        return "lyric_proofread"
    return "lyric_select"


#: 主档 ↔ 降级档语义映射（写进决策输出，便于 S5 UI 显示）
HOST_TIER_MAP: Dict[str, Optional[str]] = {"L0": "t2", "L1": "t1", "L2": "t0", "L3": None}
HOST_TIER_CANDIDATES: Dict[str, List[str]] = {"L0": ["t2", "t3"], "L1": ["t1"], "L2": ["t0"], "L3": []}
MAIN_TIER_TO_LEVEL: Dict[str, str] = {"t0": "L2", "t1": "L1", "t2": "L0", "t3": "L0"}

#: 各档配置（P0–P5 + P_BITRAN 阶段开关 / 超时 / 预算 / AI 节点策略）
LEVEL_CFG: Dict[str, Dict[str, Any]] = {
    "L0": {
        "name": "旗舰",
        "label": "L0 旗舰（t2 高配档 Qwen3.5-9B；网关可达时允许 t3 Qwen4-35B-A3B 顶配仲裁）",
        "hardware_hint": "内存 ≥16GB 且可用 ≥8.5GB、独显总显存 ≥8GB 且空闲 ≥6.5GB（t2 9B 预算 ≈10.3GB 可达）",
        "stages": {"run_bilibili": True, "run_lrc": True, "run_retime": True, "run_asr": True,
                   "run_bitran_clue": True, "run_bitran_fallback": True},
        "timeouts": {"bilibili_s": 10.0, "lrc_s": 14.0, "kuwo_s": 8.0, "retime_s": 12.0,
                     "asr_s": 60.0, "bitran_s": 10.0},
        "budget_sec": 95.0, "budget_sec_no_asr": 40.0,
        "ai": {"auto": True, "auto_nodes": list(ALL_NODES), "manual_nodes": list(ALL_NODES),
               "max_calls": 4, "manual_max_calls": 1, "timeout_s": 20.0,
               "budget": "quality", "speed_pref": "quality", "allow_gateway": True, "allow_load": True,
               "note": "AI 主持关键决策（选源/歧义裁判/分块打轴/翻译轨线索/全局校验），模型由 Capability Router 决定"},
        "notice": "",
    },
    "L1": {
        "name": "标准",
        "label": "L1 标准 16GB（t1 标准档 Qwen3.5-4B；2 次关键节点调用）",
        "hardware_hint": "16GB 级内存 + 可用 ≥5.2GB（t1 4B 预算 ≈6.2GB）",
        "stages": {"run_bilibili": True, "run_lrc": True, "run_retime": True, "run_asr": True,
                   "run_bitran_clue": True, "run_bitran_fallback": True},
        "timeouts": {"bilibili_s": 9.0, "lrc_s": 12.0, "kuwo_s": 7.0, "retime_s": 10.0,
                     "asr_s": 45.0, "bitran_s": 8.0},
        "budget_sec": 75.0, "budget_sec_no_asr": 38.0,
        "ai": {"auto": True,
               "auto_nodes": ["select_source", "phonetic_guess", "chunk_align", "bitran_clue"],
               "manual_nodes": ["select_source", "phonetic_guess", "chunk_align", "bitran_clue"],
               "max_calls": 2, "manual_max_calls": 1, "timeout_s": 10.0,
               "budget": "balanced", "speed_pref": "balanced", "allow_gateway": False, "allow_load": True,
               "note": "4B 只用于选源、读音猜词、分块打轴校验、翻译轨线索；其余程序化"},
        "notice": "",
    },
    "L2": {
        "name": "紧凑",
        "label": "L2 紧凑 8GB（t0 极低配 Qwen3.5-2B/0.8B；默认不自动调 AI，不加载模型）",
        "hardware_hint": "内存 <12GB（8GB 级）/ 可用内存 <5.2GB（t0 预算 2B≈4.0GB、0.8B≈2.6GB）",
        "stages": {"run_bilibili": True, "run_lrc": True, "run_retime": False, "run_asr": False,
                   "run_bitran_clue": True, "run_bitran_fallback": True},
        "timeouts": {"bilibili_s": 8.0, "lrc_s": 12.0, "kuwo_s": 6.0, "retime_s": 0.0,
                     "asr_s": 0.0, "bitran_s": 8.0},
        "budget_sec": 35.0, "budget_sec_no_asr": 35.0,
        "ai": {"auto": False, "auto_nodes": [],
               "manual_nodes": ["select_source", "phonetic_guess", "chunk_align", "bitran_clue"],
               "max_calls": 0, "manual_max_calls": 1, "timeout_s": 6.0,
               "budget": "eco", "speed_pref": "fast", "allow_gateway": False, "allow_load": True,
               "note": "默认不自动调 AI/不加载模型；仅用户手动（force）且资源足够时经路由用 t0 小模型，短 ctx 用完卸载"},
        "notice": "当前为紧凑档 L2（8GB 级/t0）：已跳过本地 ASR、缓存重打轴与自动 AI；使用 B 站现成字幕、多源 LRC 与 B 站 AI 翻译轨兜底（中文译文标机器翻译，不覆盖原词）",
    },
    "L3": {
        "name": "最低",
        "label": "L3 最低（不加载模型/不跑本地 ASR；保留 B 站字幕 + 缓存 + 多源网络 LRC）",
        "hardware_hint": "内存 <4GB / <2 核 / 可用内存 <0.9GB / 8GB 级离线且无本地模型",
        "stages": {"run_bilibili": True, "run_lrc": True, "run_retime": False, "run_asr": False,
                   "run_bitran_clue": False, "run_bitran_fallback": True},
        "timeouts": {"bilibili_s": 8.0, "lrc_s": 8.0, "kuwo_s": 6.0, "retime_s": 0.0,
                     "asr_s": 0.0, "bitran_s": 8.0},
        "budget_sec": 35.0, "budget_sec_no_asr": 35.0,
        "ai": {"auto": False, "auto_nodes": [], "manual_nodes": [], "max_calls": 0, "manual_max_calls": 0,
               "timeout_s": 0.0, "budget": "eco", "speed_pref": "fast", "allow_gateway": False, "allow_load": False,
               "note": "不启用任何 AI 模型（零额外开销）"},
        "notice": "当前为最低档 L3：不加载模型、不跑本地 ASR/AI，保留 B 站字幕、缓存与多源官方曲库网络检索；未找到时请在歌词源手动选择",
    },
}

#: 本地模型资源需求（可用内存口径 ≈ 契约 §1 真实预算；带独显时权重+KV 走显存、其余走可用内存）
PROVIDER_RESOURCE: Dict[str, Dict[str, Any]] = {
    "local_qwen35_0_8b": {"tier": "t0", "label": "Qwen3.5-0.8B", "vram_mb": 900, "ram_gpu_mb": 800, "ram_cpu_mb": 2700},
    "local_qwen35_2b": {"tier": "t0", "label": "Qwen3.5-2B", "vram_mb": 1600, "ram_gpu_mb": 1200, "ram_cpu_mb": 4100},
    "local_qwen35_4b": {"tier": "t1", "label": "Qwen3.5-4B", "vram_mb": 3500, "ram_gpu_mb": 1500, "ram_cpu_mb": 6350},
    "local_qwen35_9b": {"tier": "t2", "label": "Qwen3.5-9B", "vram_mb": 6500, "ram_gpu_mb": 2500, "ram_cpu_mb": 10550},
    "local_qwen3_4b": {"tier": "t1", "label": "Qwen3-4B(旧)", "vram_mb": 3000, "ram_gpu_mb": 1500, "ram_cpu_mb": 6000},
    "local_qwen25_1_5b": {"tier": "t0", "label": "Qwen2.5-1.5B(旧)", "vram_mb": 0, "ram_gpu_mb": 2500, "ram_cpu_mb": 2500},
    "local_qwen4_35b": {"tier": "t3", "label": "Qwen4-35B-A3B(8091 网关)", "vram_mb": 0, "ram_gpu_mb": 0, "ram_cpu_mb": 0},
}
#: 各档允许的本地模型 tier 上限（只做否决，不做选择；远程度由路由负责）
LEVEL_LOCAL_TIER_CAP: Dict[str, set] = {"L0": {"t0", "t1", "t2"}, "L1": {"t0", "t1"}, "L2": {"t0"}, "L3": set()}
GATEWAY_PROVIDERS: set = {"local_qwen4_35b"}

#: 模型文件/热态端口（与 ai_ability_api.MODELS_DIR / llm_lyric_bridge.PROFILES 对齐；只读探测）
MODEL_FILES: Dict[str, str] = {
    "local_qwen35_9b": "Qwen3.5-9B-Q4_K_M.gguf",
    "local_qwen35_4b": "Qwen3.5-4B-Q4_K_M.gguf",
    "local_qwen35_2b": "Qwen3.5-2B-Q4_K_M.gguf",
    "local_qwen35_0_8b": "Qwen3.5-0.8B-Q4_K_M.gguf",
}
MODEL_PORTS: Dict[str, int] = {
    "local_qwen35_9b": 18104, "local_qwen35_4b": 18102,
    "local_qwen35_2b": 18103, "local_qwen35_0_8b": 18201,
}
DEFAULT_MODELS_DIR = r"D:\AI\models_small"

HW_TTL_S = 30.0
HOT_PORTS_TTL_S = 3.0
PREFS_TTL_S = 15.0
MODEL_FILES_TTL_S = 120.0
ROUTE_TTL_DEFAULT_S = 20.0
NET_TTL_S = 300.0
LONG_MIX_RE = re.compile(r"合集|串烧|连唱|混剪|medley|盘点|歌曲集|精选集|榜单", re.I)

_LOCK = threading.RLock()
_HW_CACHE: Dict[str, Any] = {"ts": 0.0, "hw": None}
_HOT_CACHE: Dict[str, Any] = {"ts": 0.0, "hot": None}
_PREFS_CACHE: Dict[str, Any] = {"ts": 0.0, "path": "", "mtime": -1.0, "prefs": None}
_MODEL_FILES_CACHE: Dict[str, Any] = {"ts": 0.0, "dir": "", "files": None}
_NET_CACHE: Dict[str, Any] = {"ts": 0.0, "online": None}
_ROUTE_CACHE: Dict[str, Any] = {}
_AI_HOOK: Optional[Callable[..., Any]] = None
_SKILL_ROUTER: Optional[Callable[..., Any]] = None


# ---------------------------------------------------------------------------
# feature flag / 开关
# ---------------------------------------------------------------------------

def _flag_off(v: Any) -> bool:
    return str(v if v is not None else "").strip().lower() in ("0", "false", "off", "no", "disable", "disabled")


def is_enabled(env: Optional[Dict[str, str]] = None) -> bool:
    """总开关 BM_W56_DEGRADE 默认 1；=0/false/off 时回滚原管线。"""
    e = os.environ if env is None else env
    v = e.get("BM_W56_DEGRADE", None)
    if v is None:
        return True
    return not _flag_off(v)


def _env_bool(name: str, env: Optional[Dict[str, str]] = None) -> Optional[bool]:
    e = os.environ if env is None else env
    v = str(e.get(name, "") or "").strip().lower()
    if v in ("1", "true", "yes", "on"):
        return True
    if v in ("0", "false", "no", "off"):
        return False
    return None


def _norm_level_override(v: Any) -> Optional[str]:
    s = str(v or "").strip().upper()
    if s in LEVEL_ORDER:
        return s
    if s.lower() in MAIN_TIER_TO_LEVEL:
        return MAIN_TIER_TO_LEVEL[s.lower()]
    return None


# ---------------------------------------------------------------------------
# /api/hardware 契约字段归一化（可注入 mock；也兼容旧扁平 dict）
# ---------------------------------------------------------------------------

_BACKENDS = ("cuda", "rocm", "vulkan", "cpu", "npu")


def _is_api_shape(d: Dict[str, Any]) -> bool:
    return any(isinstance(d.get(k), dict) for k in ("ram", "vram", "gpu", "cpu", "disk"))


def normalize_hardware(raw: Any) -> Dict[str, Any]:
    """把 /api/hardware 契约形状或旧扁平字典归一化为内部扁平（单位 MB + backend/disk/os）。"""
    d: Dict[str, Any] = {}
    if isinstance(raw, dict):
        d = dict(raw)
    elif hasattr(raw, "to_dict"):
        try:
            d = dict(raw.to_dict())
        except Exception:
            d = {}
    out: Dict[str, Any] = {
        "cpu_logical": int(os.cpu_count() or 1), "cpu_name": "", "cpu_arch": "",
        "ram_total_mb": 0, "ram_avail_mb": 0,
        "has_nvidia": False, "gpu_count": 0, "gpu_name": "", "gpu_backend": "cpu",
        "vram_total_mb": 0, "vram_used_mb": 0, "vram_free_mb": 0,
        "shared_gpu_gb": 0.0, "models_free_gb": None, "os": "", "bottleneck": [],
        "source": str(d.get("source") or ""), "error": str(d.get("error") or ""),
    }
    if not d:
        return out
    if _is_api_shape(d):
        ram = d.get("ram") if isinstance(d.get("ram"), dict) else {}
        vram = d.get("vram") if isinstance(d.get("vram"), dict) else {}
        gpu = d.get("gpu") if isinstance(d.get("gpu"), dict) else {}
        cpu = d.get("cpu") if isinstance(d.get("cpu"), dict) else {}
        disk = d.get("disk") if isinstance(d.get("disk"), dict) else {}

        def _gb_mb(v: Any) -> int:
            try:
                return int(round(float(v or 0) * 1024.0))
            except Exception:
                return 0

        out["ram_total_mb"] = _gb_mb(ram.get("total_gb"))
        out["ram_avail_mb"] = _gb_mb(ram.get("avail_gb"))
        out["vram_total_mb"] = _gb_mb(vram.get("total_gb"))
        out["vram_free_mb"] = _gb_mb(vram.get("free_gb"))
        out["shared_gpu_gb"] = float(d.get("shared_gpu_gb") or 0.0)
        try:
            out["models_free_gb"] = float(disk.get("models_free_gb")) if disk.get("models_free_gb") is not None else None
        except Exception:
            out["models_free_gb"] = None
        out["gpu_name"] = str(gpu.get("name") or "")
        be = str(gpu.get("backend") or "").strip().lower()
        out["gpu_backend"] = be if be in _BACKENDS else ""
        out["cpu_name"] = str(cpu.get("name") or "")
        out["cpu_arch"] = str(cpu.get("arch") or "")
        try:
            out["cpu_logical"] = int(cpu.get("cores") or os.cpu_count() or 1)
        except Exception:
            out["cpu_logical"] = int(os.cpu_count() or 1)
        out["os"] = str(d.get("os") or "")
        bn = d.get("bottleneck")
        out["bottleneck"] = [str(x) for x in bn] if isinstance(bn, (list, tuple)) else []
        out["source"] = str(d.get("source") or "hardware_api")
        if "ok" in d and d.get("ok") is False:
            out["error"] = str(d.get("error") or "hardware_api_not_ok")
        vt, vf = out["vram_total_mb"], out["vram_free_mb"]
        out["has_nvidia"] = bool(vt > 0 or vf > 0 or out["gpu_backend"] in ("cuda", "rocm", "vulkan", "npu"))
        out["vram_used_mb"] = max(0, vt - vf) if vt > 0 else 0
        out["gpu_count"] = int(d.get("gpu_count") or (1 if out["has_nvidia"] else 0) or 0)
    else:
        def pick(*keys: Any, default: Any = 0) -> Any:
            for k in keys:
                if k in d and d[k] is not None:
                    return d[k]
            return default

        out["cpu_logical"] = int(pick("cpu_logical", "cpu_cores", "cores", default=os.cpu_count() or 1) or 1)
        out["cpu_name"] = str(pick("cpu_name", default=""))
        out["ram_total_mb"] = int(pick("ram_total_mb", "ram_total", default=0) or 0)
        out["ram_avail_mb"] = int(pick("ram_avail_mb", "ram_available_mb", "ram_avail", default=0) or 0)
        out["gpu_name"] = str(pick("gpu_name", default="") or "")
        out["vram_total_mb"] = int(pick("vram_total_mb", "vram_total", default=0) or 0)
        out["vram_used_mb"] = int(pick("vram_used_mb", "vram_used", default=0) or 0)
        out["vram_free_mb"] = int(pick("vram_free_mb", "vram_free", default=0) or 0)
        out["shared_gpu_gb"] = float(pick("shared_gpu_gb", default=0.0) or 0.0)
        mfg = pick("models_free_gb", default=None)
        try:
            out["models_free_gb"] = float(mfg) if mfg is not None else None
        except Exception:
            out["models_free_gb"] = None
        be = str(pick("gpu_backend", "backend", default="") or "").strip().lower()
        out["gpu_backend"] = be if be in _BACKENDS else ""
        out["has_nvidia"] = bool(pick("has_nvidia", default=False))
        out["gpu_count"] = int(pick("gpu_count", default=0) or 0)
        out["os"] = str(pick("os", default=""))
        bn = pick("bottleneck", default=None)
        out["bottleneck"] = [str(x) for x in bn] if isinstance(bn, (list, tuple)) else []
        out["source"] = str(pick("source", default="") or "")
        out["error"] = str(pick("error", default="") or "")
        if not out["has_nvidia"]:
            out["has_nvidia"] = bool(out["vram_total_mb"] > 0 or out["vram_free_mb"] > 0
                                     or out["gpu_backend"] in ("cuda", "rocm", "vulkan", "npu")
                                     or "nvidia" in out["gpu_name"].lower())
        if out["vram_total_mb"] <= 0 and (out["vram_used_mb"] or out["vram_free_mb"]):
            out["vram_total_mb"] = out["vram_used_mb"] + out["vram_free_mb"]
        if out["vram_total_mb"] > 0:
            if out["vram_free_mb"] <= 0 and "vram_free_mb" not in d:
                out["vram_free_mb"] = max(0, out["vram_total_mb"] - out["vram_used_mb"])
            if out["vram_used_mb"] <= 0 and "vram_used_mb" not in d:
                out["vram_used_mb"] = max(0, out["vram_total_mb"] - out["vram_free_mb"])
            out["vram_free_mb"] = max(0, min(out["vram_free_mb"], out["vram_total_mb"]))
            out["vram_used_mb"] = max(0, min(out["vram_used_mb"], out["vram_total_mb"]))
            out["has_nvidia"] = True
            if not out["gpu_count"]:
                out["gpu_count"] = 1
    if out["has_nvidia"] and not out["gpu_backend"]:
        out["gpu_backend"] = "cuda"
    if not out["has_nvidia"] and not out["gpu_backend"]:
        out["gpu_backend"] = "cpu"
    return out


def compute_bottleneck(hw: Dict[str, Any], online: Any = None) -> List[str]:
    """按 /api/hardware 契约给出瓶颈标签（ram/vram/disk/gateway）。"""
    bn: List[str] = []
    hw = hw or {}
    try:
        ram_total = int(hw.get("ram_total_mb") or 0)
        ram_avail = int(hw.get("ram_avail_mb") or 0)
        if ram_total > 0 and ram_avail > 0 and (ram_avail < 4100 or (ram_total >= 12000 and ram_avail < 5200)):
            bn.append("ram")
        if bool(hw.get("has_nvidia")) and int(hw.get("vram_free_mb") or 0) < 3500:
            bn.append("vram")
        mfg = hw.get("models_free_gb")
        if mfg is not None and float(mfg) < 8.0:
            bn.append("disk")
        if online is False:
            bn.append("gateway")
    except Exception:
        pass
    return bn


def to_hardware_api(hw: Any, online: Any = None, ts: Optional[float] = None) -> Dict[str, Any]:
    """内部扁平硬件 → GET /api/hardware 契约形状（给复用/联调/测试；不含任何 Key/隐私）。"""
    n = normalize_hardware(hw)

    def _gb(mb: Any) -> float:
        try:
            return round(float(mb or 0) / 1024.0, 2)
        except Exception:
            return 0.0

    return {
        "ok": True, "ts": round(float(ts if ts is not None else time.time()), 3),
        "ram": {"total_gb": _gb(n.get("ram_total_mb")), "avail_gb": _gb(n.get("ram_avail_mb"))},
        "vram": {"total_gb": _gb(n.get("vram_total_mb")), "free_gb": _gb(n.get("vram_free_mb"))},
        "shared_gpu_gb": round(float(n.get("shared_gpu_gb") or 0.0), 2),
        "gpu": {"name": str(n.get("gpu_name") or ""), "backend": str(n.get("gpu_backend") or ("cuda" if n.get("has_nvidia") else "cpu"))},
        "cpu": {"name": str(n.get("cpu_name") or ""), "cores": int(n.get("cpu_logical") or 1), "arch": str(n.get("cpu_arch") or "")},
        "disk": {"models_free_gb": (float(n.get("models_free_gb")) if n.get("models_free_gb") is not None else None)},
        "os": str(n.get("os") or ""),
        "bottleneck": compute_bottleneck(n, online=online),
    }


# ---------------------------------------------------------------------------
# 轻量资源探测（复用网关缓存/只读；全部输入可注入；无 Key 明文）
# ---------------------------------------------------------------------------

def _minimal_hw() -> Dict[str, Any]:
    return {"cpu_logical": int(os.cpu_count() or 1), "cpu_name": "", "cpu_arch": "", "ram_total_mb": 0,
            "ram_avail_mb": 0, "has_nvidia": False, "gpu_count": 0, "gpu_name": "", "gpu_backend": "cpu",
            "vram_total_mb": 0, "vram_used_mb": 0, "vram_free_mb": 0, "shared_gpu_gb": 0.0,
            "models_free_gb": None, "os": "", "bottleneck": [], "source": "fallback", "error": "",
            "probed_at": time.time()}


def _hw_profile(hw: Dict[str, Any]) -> str:
    ram = int(hw.get("ram_total_mb") or 0)
    cores = int(hw.get("cpu_logical") or 1)
    if hw.get("has_nvidia"):
        vt = int(hw.get("vram_total_mb") or hw.get("vram_free_mb") or 0)
        if vt >= 12000:
            return "high_gpu"
        if vt >= 6000:
            return "mid_gpu"
        if vt >= 2000:
            return "small_gpu"
    if ram <= 0:
        return "cpu_only"
    if ram < 8000 or cores < 2:
        return "weak"
    return "cpu_only"


def _hw_from_w56_or_gateway(use_cache: bool = True) -> Any:
    now = time.time()
    if use_cache:
        with _LOCK:
            if _HW_CACHE.get("hw") is not None and (now - float(_HW_CACHE.get("ts") or 0.0)) < HW_TTL_S:
                return copy.deepcopy(_HW_CACHE["hw"]), "cache"
    hw: Dict[str, Any] = None
    src = ""
    # 1) W56-A 进程内 /api/hardware 实现（存在才复用）
    import importlib
    for modname in ("hardware_api", "capability_router", "w56_router", "router_api"):
        try:
            m = importlib.import_module(modname)
        except Exception:
            continue
        for attr in ("get_hardware", "hardware_snapshot", "probe_hardware", "hardware", "snapshot"):
            fn = getattr(m, attr, None)
            if callable(fn):
                try:
                    r = fn()
                except Exception:
                    continue
                if isinstance(r, dict) and _is_api_shape(r):
                    hw = normalize_hardware(r)
                    src = "w56:%s.%s" % (modname, attr)
                    break
            elif isinstance(fn, dict) and _is_api_shape(fn):
                hw = normalize_hardware(fn)
                src = "w56:%s.%s" % (modname, attr)
                break
        if hw is not None:
            break
    # 2) 既有网关硬件探测（nvidia-smi 一次，网关内缓存；只读）
    if hw is None:
        try:
            import ai_capability_gateway as _gw  # type: ignore
            r = _gw.detect_hardware().to_dict()
            hw = normalize_hardware(r)
            src = "ai_capability_gateway.detect_hardware"
        except Exception as e:
            hw = _minimal_hw()
            hw["error"] = str(e)[:80]
            src = "fallback"
    hw["source"] = hw.get("source") or src
    hw["probed_at"] = time.time()
    with _LOCK:
        _HW_CACHE.update({"ts": time.time(), "hw": copy.deepcopy(hw)})
    return copy.deepcopy(hw), src


def _tcp_open(host: str, port: int, timeout_s: float = 0.1) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(max(0.03, float(timeout_s)))
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _probe_hot_models(use_cache: bool = True, override: Any = None) -> List[str]:
    if override is not None:
        if isinstance(override, (list, tuple, set)):
            return [str(x) for x in override]
        if isinstance(override, dict):
            return [str(k) for k, v in override.items() if v]
        return []
    now = time.time()
    with _LOCK:
        if use_cache and _HOT_CACHE.get("hot") is not None and (now - float(_HOT_CACHE.get("ts") or 0.0)) < HOT_PORTS_TTL_S:
            return list(_HOT_CACHE["hot"])
    _items_p = list(MODEL_PORTS.items())
    try:
        if len(_items_p) > 1:
            from concurrent.futures import ThreadPoolExecutor as _TPE_hp
            with _TPE_hp(max_workers=min(8, len(_items_p))) as _ex_hp:
                _flags_hp = list(_ex_hp.map(lambda _kv: _tcp_open("127.0.0.1", int(_kv[1])), _items_p))
            hot = [pid for (pid, _pt), _okp in zip(_items_p, _flags_hp) if _okp]
        else:
            hot = [pid for pid, port in _items_p if _tcp_open("127.0.0.1", int(port))]
    except Exception:
        hot = [pid for pid, port in _items_p if _tcp_open("127.0.0.1", int(port))]
    with _LOCK:
        _HOT_CACHE.update({"ts": now, "hot": list(hot)})
    return hot


def _probe_model_files(use_cache: bool = True, override: Any = None) -> Dict[str, Any]:
    base = {pid: {"exists": False, "size_mb": 0.0} for pid in MODEL_FILES}
    if override is not None:
        if isinstance(override, dict) and isinstance(override.get("files"), dict):
            override = override["files"]
        if isinstance(override, dict):
            for pid, v in override.items():
                if isinstance(v, dict):
                    base[str(pid)] = {"exists": bool(v.get("exists", v.get("ok", False))), "size_mb": float(v.get("size_mb") or 0)}
                else:
                    base[str(pid)] = {"exists": bool(v), "size_mb": 0.0}
        elif isinstance(override, (list, tuple, set)):
            for pid in override:
                base[str(pid)] = {"exists": True, "size_mb": 0.0}
        return base
    mdir = os.environ.get("BM_W56_MODELS_DIR") or os.environ.get("BM_AI_MODELS_DIR") or DEFAULT_MODELS_DIR
    now = time.time()
    with _LOCK:
        c = _MODEL_FILES_CACHE
        if use_cache and c.get("files") is not None and c.get("dir") == mdir and (now - float(c.get("ts") or 0.0)) < MODEL_FILES_TTL_S:
            return copy.deepcopy(c["files"])
    files: Dict[str, Any] = {}
    for pid, fn in MODEL_FILES.items():
        try:
            st = os.stat(os.path.join(mdir, fn))
            files[pid] = {"exists": bool(st.st_size > 0), "size_mb": round(st.st_size / 1048576.0, 1)}
        except Exception:
            files[pid] = {"exists": False, "size_mb": 0.0}
    with _LOCK:
        _MODEL_FILES_CACHE.update({"ts": now, "dir": mdir, "files": copy.deepcopy(files)})
    return files


def _read_ui_state(override: Any = None) -> Dict[str, Any]:
    if override is not None:
        if isinstance(override, dict) and isinstance(override.get("state"), dict):
            return dict(override["state"])
        return dict(override) if isinstance(override, dict) else {}
    try:
        import ui_bridge_api as _ui  # type: ignore
        d = _ui._state_get()
        st = d.get("state") if isinstance(d, dict) else None
        return st if isinstance(st, dict) else {}
    except Exception:
        return {}


def _read_guard(override: Any = None) -> Dict[str, Any]:
    if override is not None:
        return dict(override) if isinstance(override, dict) else {}
    try:
        import perf_guard as _pg  # type: ignore
        g = _pg.get_guard_state()
        return g if isinstance(g, dict) else {}
    except Exception:
        return {}


def _default_prefs_path() -> str:
    p = os.environ.get("BM_AI_ABILITY_PREFS")
    if p:
        return p
    try:
        import lyrics as _lyr  # type: ignore
        return os.path.join(os.path.dirname(os.path.abspath(_lyr.__file__)), "ai_ability_prefs.json")
    except Exception:
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "ai_ability_prefs.json")


def _read_prefs(use_cache: bool = True) -> Dict[str, Any]:
    """只读 ai_ability_prefs.json 的安全子集（不含任何 api_key）；缺文件返回默认。"""
    path = _default_prefs_path()
    try:
        st = os.stat(path)
        mtime = float(st.st_mtime)
    except Exception:
        return {"exists": False, "prefer_local": False, "budget_override": None,
                "free_custom": False, "paid_custom": False}
    now = time.time()
    with _LOCK:
        c = _PREFS_CACHE
        if use_cache and c.get("prefs") is not None and c.get("path") == path and c.get("mtime") == mtime \
                and (now - float(c.get("ts") or 0.0)) < PREFS_TTL_S:
            return dict(c["prefs"])
    raw: Dict[str, Any] = {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            raw = d
    except Exception:
        raw = {}
    free_custom = paid_custom = False
    for c in (raw.get("custom_apis") if isinstance(raw.get("custom_apis"), list) else []):
        if not isinstance(c, dict) or not c.get("enabled", True):
            continue
        blob = ("%s %s %s" % (c.get("id") or "", c.get("model") or "", c.get("name") or "")).lower()
        if str(c.get("id") or "").lower() == "custom_glm" or ("glm" in blob and "flash" in blob) or "glm-4-flash" in blob:
            free_custom = True
        if "deepseek" in blob or "ling" in blob:
            paid_custom = True
    b_ov = str(raw.get("budget_override") or "").strip().lower()
    pref = {"exists": True, "prefer_local": bool(raw.get("prefer_local")),
            "budget_override": (b_ov if b_ov in ("eco", "balanced", "quality") else None),
            "free_custom": free_custom, "paid_custom": paid_custom}
    with _LOCK:
        _PREFS_CACHE.update({"ts": now, "path": path, "mtime": mtime, "prefs": dict(pref)})
    return dict(pref)


def _env_key_flags_safe(env: Optional[Dict[str, str]] = None) -> Any:
    try:
        import ai_capability_gateway as _gw  # type: ignore
        return _gw._env_key_flags(env)
    except Exception:
        pass
    e = os.environ if env is None else env
    free = any(str(e.get(k) or "").strip() for k in
               ("GLM_API_KEY", "ZHIPUAI_API_KEY", "ZHIPU_API_KEY", "BM_LLM_CUSTOM_KEY_CUSTOM_GLM"))
    paid = any(str(e.get(k) or "").strip() for k in ("DEEPSEEK_API_KEY", "LING_API_KEY", "BM_LLM_API_KEY"))
    return bool(free), bool(paid)


def _online_from_gateway(force: bool = False, use_cache: bool = True) -> Dict[str, Any]:
    now = time.time()
    with _LOCK:
        if use_cache and not force and _NET_CACHE.get("online") is not None \
                and (now - float(_NET_CACHE.get("ts") or 0.0)) < NET_TTL_S:
            return {"online": _NET_CACHE.get("online"), "source": "cache"}
    try:
        import ai_capability_gateway as _gw  # type: ignore
        net = _gw.get_gateway()._ensure_net(force=bool(force))
        v = getattr(net, "online", None)
        with _LOCK:
            _NET_CACHE.update({"ts": now, "online": v})
        return {"online": v, "source": "gateway.network"}
    except Exception:
        return {"online": None, "source": "unavailable"}


def _runtime_from_ui_guard(ui_state: Any, guard: Any, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    st = _read_ui_state(ui_state)
    g = _read_guard(guard)
    playing = bool(st.get("playing")) and not bool(st.get("paused"))
    page = st.get("page") if isinstance(st.get("page"), dict) else {}
    page_hidden = bool(page.get("hidden")) or str(page.get("visibility") or "").lower() == "hidden"
    stage = st.get("stage") if isinstance(st.get("stage"), dict) else {}
    eff = st.get("effects") if isinstance(st.get("effects"), dict) else {}
    fx_active = False
    beat = eff.get("beat") if isinstance(eff, dict) else None
    if isinstance(beat, dict) and beat.get("enabled") and str(beat.get("mode") or "on").lower() not in ("off", "0", "false"):
        fx_active = True
    if isinstance(eff, dict) and eff.get("danmaku"):
        fx_active = True
    for k in ("bgfx", "ring"):
        v = stage.get(k) if isinstance(stage, dict) else None
        if isinstance(v, dict) and v.get("on"):
            fx_active = True
    ui_sub = st.get("ui") if isinstance(st.get("ui"), dict) else {}
    fullscreen = bool(st.get("fullscreen")) or bool(ui_sub.get("fullscreen")) or bool(stage.get("fullscreen"))
    f_play = _env_bool("BM_W56_FORCE_PLAYING", env)
    f_full = _env_bool("BM_W56_FORCE_FULLSCREEN", env)
    f_fx = _env_bool("BM_W56_FORCE_FX", env)
    if f_play is not None:
        playing = f_play
    if f_full is not None:
        fullscreen = f_full
    if f_fx is not None:
        fx_active = f_fx
    perf_hot = bool(g.get("hot"))
    if g.get("enabled") is False:
        perf_hot = False
    elif not perf_hot and bool(g.get("enabled")) and bool(g.get("heavy_task_pause")):
        try:
            gp, mx = g.get("gpu_pct"), g.get("max_pct")
            if gp is not None and mx is not None and float(gp) >= float(mx):
                perf_hot = True
        except Exception:
            pass
    return {
        "playing": bool(playing), "paused": bool(st.get("paused")), "page_hidden": page_hidden,
        "fullscreen": bool(fullscreen), "fx_active": bool(fx_active),
        "playing_heavy": bool(playing and (fullscreen or fx_active)),
        "perf_hot": bool(perf_hot), "perf_state": str(g.get("state") or ""),
        "perf_gpu_pct": g.get("gpu_pct"), "perf_max_pct": g.get("max_pct"),
        "perf_guard_enabled": (g.get("enabled") if g else None),
    }


def resource_probe(hw: Any = None, online: Any = None, ui_state: Any = None, guard: Any = None,
                   prefs: Any = None, model_files: Any = None, hot_models: Any = None,
                   has_free_key: Optional[bool] = None, has_paid_key: Optional[bool] = None,
                   budget_override: Optional[str] = None, use_cache: bool = True,
                   force_network: bool = False, runtime: Any = None, models: Any = None,
                   hw_api: Any = None, env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """轻量资源探测（全部输入可注入；默认只读复用网关/UI 心跳/性能保护缓存；不启动模型/不推理/不写文件）。"""
    now = time.time()
    # ---- 硬件（/api/hardware 契约形状 或 旧扁平；None → 复用 W56-A / 网关探测） ----
    hw_src = "injected"
    raw_hw = hw_api if hw_api is not None else hw
    if raw_hw is not None:
        hw_d = normalize_hardware(raw_hw)
    else:
        hw_d, hw_src = _hw_from_w56_or_gateway(use_cache=use_cache)
        hw_d = normalize_hardware(hw_d)
    hw_d.setdefault("probed_at", now)
    # ---- 在线/Key/预算/偏好 ----
    pref = dict(prefs) if isinstance(prefs, dict) else _read_prefs(use_cache)
    if online is None:
        _o = _online_from_gateway(force=bool(force_network), use_cache=use_cache)
        online_v, onl_src = _o.get("online"), _o.get("source")
    else:
        online_v = online if online in (True, False, None) else bool(online)
        onl_src = "injected"
    if has_free_key is None or has_paid_key is None:
        try:
            ef0, ep0 = _env_key_flags_safe(env)
        except Exception:
            ef0, ep0 = False, False
        if has_free_key is None:
            has_free_key = ef0
        if has_paid_key is None:
            has_paid_key = ep0
    free_key = bool(has_free_key) or bool(pref.get("free_custom"))
    paid_key = bool(has_paid_key) or bool(pref.get("paid_custom"))
    b_ov = budget_override if budget_override in ("eco", "balanced", "quality") else None
    if not b_ov:
        p_ov = pref.get("budget_override")
        b_ov = p_ov if p_ov in ("eco", "balanced", "quality") else None
    # ---- 模型文件/热态 ----
    files = _probe_model_files(use_cache=use_cache, override=model_files)
    hot = _probe_hot_models(use_cache=use_cache, override=hot_models)
    # ---- 运行负载 ----
    rt = dict(runtime) if isinstance(runtime, dict) else _runtime_from_ui_guard(ui_state, guard, env)
    rt.setdefault("playing_heavy", bool(rt.get("playing") and (rt.get("fullscreen") or rt.get("fx_active"))))
    # ---- 汇总 ----
    memory = {
        "ram_total_mb": int(hw_d.get("ram_total_mb") or 0), "ram_avail_mb": int(hw_d.get("ram_avail_mb") or 0),
        "has_nvidia": bool(hw_d.get("has_nvidia")), "gpu_name": str(hw_d.get("gpu_name") or ""),
        "gpu_backend": str(hw_d.get("gpu_backend") or "cpu"),
        "vram_total_mb": int(hw_d.get("vram_total_mb") or 0), "vram_free_mb": int(hw_d.get("vram_free_mb") or 0),
        "vram_used_mb": int(hw_d.get("vram_used_mb") or 0),
        "cpu_logical": int(hw_d.get("cpu_logical") or 1), "cpu_name": str(hw_d.get("cpu_name") or ""),
        "models_free_gb": hw_d.get("models_free_gb"),
    }
    online_d = {"online": online_v, "reachable": (online_v is not False), "has_free_key": bool(free_key),
                "has_paid_key": bool(paid_key), "has_any_key": bool(free_key or paid_key),
                "budget_override": b_ov, "prefer_local": bool(pref.get("prefer_local")), "source": onl_src}
    models_d = {"files": files, "hot": list(hot), "any_file": any(bool((v or {}).get("exists")) for v in files.values()),
                "any_hot": bool(hot), "model_dir": ("injected" if (model_files is not None or models is not None) else "probed")}
    if isinstance(models, dict):
        models_d.update({k: models[k] for k in ("files", "hot", "any_file", "any_hot") if k in models})
    bn = compute_bottleneck(hw_d, online=online_v)
    hw_api_d = to_hardware_api(hw_d, online=online_v, ts=now)
    hw_api_d["bottleneck"] = bn
    return {
        "ok": True, "module": "w56_degrade_policy", "version": MODULE_VERSION,
        "cache_ver": CACHE_VER, "probed_at": round(now, 3), "hw_source": hw_src,
        "hardware": hw_d, "hardware_api": hw_api_d, "hw_profile": _hw_profile(hw_d),
        "bottleneck": bn, "memory": memory, "runtime": rt, "models": models_d, "online": online_d,
        "ttl_s": {"hardware": HW_TTL_S, "hot_ports": HOT_PORTS_TTL_S, "prefs": PREFS_TTL_S, "route": ROUTE_TTL_DEFAULT_S},
    }


def probe_brief(probe: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """给结果/日志/前端的安全摘要（无 Key、无隐私路径；仅布尔/数值/短标签）。"""
    p = probe or {}
    mem = p.get("memory") or {}
    rt = p.get("runtime") or {}
    onl = p.get("online") or {}
    mods = p.get("models") or {}
    files = mods.get("files") or {}
    return {
        "hw_profile": p.get("hw_profile") or "",
        "cpu_logical": int(mem.get("cpu_logical") or 0),
        "ram_total_mb": int(mem.get("ram_total_mb") or 0), "ram_avail_mb": int(mem.get("ram_avail_mb") or 0),
        "has_nvidia": bool(mem.get("has_nvidia")), "gpu_backend": mem.get("gpu_backend") or "",
        "vram_total_mb": int(mem.get("vram_total_mb") or 0), "vram_free_mb": int(mem.get("vram_free_mb") or 0),
        "gpu_name": str(mem.get("gpu_name") or ""), "models_free_gb": mem.get("models_free_gb"),
        "online": onl.get("online"), "has_free_key": bool(onl.get("has_free_key")),
        "has_paid_key": bool(onl.get("has_paid_key")), "budget_override": onl.get("budget_override"),
        "prefer_local": bool(onl.get("prefer_local")),
        "playing": bool(rt.get("playing")), "page_hidden": bool(rt.get("page_hidden")),
        "fullscreen": bool(rt.get("fullscreen")), "fx_active": bool(rt.get("fx_active")),
        "playing_heavy": bool(rt.get("playing_heavy")), "perf_hot": bool(rt.get("perf_hot")),
        "perf_state": rt.get("perf_state") or "", "hot_models": list(mods.get("hot") or []),
        "model_files": {str(k): bool((v or {}).get("exists")) for k, v in files.items()},
        "bottleneck": list(p.get("bottleneck") or []), "probed_at": p.get("probed_at"),
    }


# ---------------------------------------------------------------------------
# 档位选择（可用内存/空闲显存口径 + 负载让路）
# ---------------------------------------------------------------------------

def select_level(probe: Optional[Dict[str, Any]], force_level: Optional[str] = None) -> Any:
    """按资源/负载选档：返回 (level_base, level_effective, reasons[])。"""
    p = probe or {}
    mem = p.get("memory") or {}
    rt = p.get("runtime") or {}
    mods = p.get("models") or {}
    onl = p.get("online") or {}
    total = int(mem.get("ram_total_mb") or 0)
    avail = int(mem.get("ram_avail_mb") or 0)
    cores = int(mem.get("cpu_logical") or 1)
    has_gpu = bool(mem.get("has_nvidia"))
    vt = int(mem.get("vram_total_mb") or 0)
    vf = int(mem.get("vram_free_mb") or 0)
    online_v = onl.get("online")
    any_model = bool(mods.get("any_file")) or bool(mods.get("any_hot"))
    fl = _norm_level_override(force_level)
    if fl:
        return fl, fl, ["强制档位 %s（BM_W56_DEGRADE_LEVEL / level_override）" % fl]
    reasons: List[str] = []
    if (0 < total < 4000) or (0 < cores < 2):
        base = "L3"
        reasons.append("内存/核心过低（总内存 <4GB 或 <2 核）→ L3 最低档")
    elif 0 < avail < 900:
        base = "L3"
        reasons.append("可用内存极低（<0.9GB）→ L3 最低档（不加载模型/不跑重任务）")
    elif online_v is False and (not any_model) and (0 < total < 12000):
        base = "L3"
        reasons.append("8GB 级离线且无本地模型可依 → L3 最低档（只读缓存/B 站不可达时给手动提示）")
    elif total >= 15000 and avail >= 8500 and has_gpu and vt >= 8192 and vf >= 6500 and cores >= 4:
        base = "L0"
        reasons.append("内存 %.1fGB、可用 %.1fGB，独显显存 %.1fGB/空闲 %.1fGB（t2 9B 预算≈10.3GB 可达）→ L0 旗舰"
                       % (total / 1024.0, avail / 1024.0, vt / 1024.0, vf / 1024.0))
    elif total >= 12000 and avail >= 5200:
        base = "L1"
        reasons.append("16GB 级标准配置（总内存 %.1fGB / 可用 %.1fGB；t1 4B 预算≈6.2GB）→ L1 标准 16GB"
                       % (total / 1024.0, avail / 1024.0))
    else:
        base = "L2"
        if 0 < total < 12000:
            reasons.append("内存 %.1fGB（8GB 级紧凑配置）→ L2 紧凑 8GB" % (total / 1024.0))
        if 0 < avail < 5200:
            reasons.append("当前可用内存紧张（%.1fGB < 5.2GB）→ L2 紧凑档" % (avail / 1024.0))
        if total <= 0:
            reasons.append("硬件信息未知 → 保守按 L2 紧凑档")
    eff = base
    hot = bool(rt.get("perf_hot"))
    playing_heavy = bool(rt.get("playing_heavy")) or (bool(rt.get("playing")) and (bool(rt.get("fullscreen")) or bool(rt.get("fx_active"))))
    if hot and base in ("L0", "L1"):
        eff = "L2"
        reasons.append("性能保护节流(hot) → 临时降为 L2（不跑重 ASR/AI）")
    if playing_heavy and base in ("L0", "L1"):
        eff = "L2"
        reasons.append("正在播放且全屏/特效占用 → 优先让路播放，临时降为 L2（不跑重 ASR/AI、不加载模型）")
    return base, eff, reasons


# ---------------------------------------------------------------------------
# 路由调用（统一经 Capability Router；带短 TTL 缓存）
# ---------------------------------------------------------------------------

def clear_caches_for_tests() -> None:
    with _LOCK:
        _ROUTE_CACHE.clear()
        _HW_CACHE.update({"ts": 0.0, "hw": None})
        _NET_CACHE.update({"ts": 0.0, "online": None})


def _route_ttl() -> float:
    try:
        return max(0.0, float(os.environ.get("BM_W56_ROUTE_TTL") or ROUTE_TTL_DEFAULT_S))
    except Exception:
        return ROUTE_TTL_DEFAULT_S


def _route_key(req: Dict[str, Any], probe: Dict[str, Any], level: str) -> str:
    hw = probe.get("hardware") or {}
    onl = probe.get("online") or {}
    def _b512(v):
        try:
            return int(float(v) // 512)
        except Exception:
            return v
    # 可用内存/显存按 512MB 分桶，避免几十 MB 的正常抖动令同任务路由缓存永久 miss
    sig = [hw.get("ram_total_mb"), _b512(hw.get("ram_avail_mb")), hw.get("has_nvidia"),
           hw.get("vram_total_mb"), _b512(hw.get("vram_free_mb")),
           hw.get("cpu_logical"), hw.get("gpu_backend")] + [onl.get("online"), onl.get("has_free_key"),
                                                                  onl.get("has_paid_key"), onl.get("prefer_local"), level]
    return json.dumps([req, sig], sort_keys=True, ensure_ascii=False)


def route_for_request(req: Dict[str, Any], probe: Dict[str, Any], level: str,
                      adapter: Optional[Callable[..., Any]] = None, use_cache: bool = True) -> Dict[str, Any]:
    """经 w56_router_adapter 调路由（不自己选模型）；注入 adapter 时不缓存。"""
    can_cache = bool(use_cache) and adapter is None and ra._ROUTER_ADAPTER is None and _route_ttl() > 0
    key = _route_key(req, probe, level) if can_cache else ""
    if can_cache:
        with _LOCK:
            hit = _ROUTE_CACHE.get(key)
            if hit and (time.time() - float(hit.get("ts") or 0.0)) < _route_ttl():
                return copy.deepcopy(hit["route"])
    try:
        r = ra.call_router(req, adapter=adapter, probe=probe)
    except Exception as e:
        r = {"ok": False, "provider_id": "", "tier": None, "fallback": [], "reason": "adapter_error: %s" % str(e)[:100],
             "capabilities": [], "budget": req.get("budget") or "", "source": "error", "placeholder": False}
    if not isinstance(r, dict):
        r = {"ok": False, "provider_id": "", "tier": None, "fallback": [], "reason": "router_returned_non_dict",
             "capabilities": [], "budget": req.get("budget") or "", "source": "error", "placeholder": False}
    if can_cache and r.get("ok"):
        with _LOCK:
            if len(_ROUTE_CACHE) > 64:
                _ROUTE_CACHE.clear()
            _ROUTE_CACHE[key] = {"ts": time.time(), "route": copy.deepcopy(r)}
    return r


# ---------------------------------------------------------------------------
# 资源/负载门槛：只否决路由结果，绝不自己换模型
# ---------------------------------------------------------------------------

def provider_resource_fit(provider_id: str, tier: Optional[str], probe: Dict[str, Any], level: str,
                          allow_load: bool, task: str, manual: bool = False) -> Dict[str, Any]:
    """检查路由返回的 provider 能否在当前资源/负载/档位下使用。返回 {ok, kind, load, unload_after, ctx, reason}。"""
    pid = str(provider_id or "")
    if level == "L3":
        return {"ok": False, "kind": "", "load": "none", "reason": "L3 最低档不加载模型（只 B 站现成字幕+缓存+提示）"}
    if not pid or pid == "rule_select":
        return {"ok": False, "kind": "rule", "load": "none", "reason": "路由回退到规则/程序化（当前无可用 AI 模型）"}
    onl = probe.get("online") or {}
    mods = probe.get("models") or {}
    mem = probe.get("memory") or {}
    rt = probe.get("runtime") or {}
    is_gateway = (pid in GATEWAY_PROVIDERS) or pid.startswith("online_") or pid.startswith("gateway_")
    if is_gateway:
        if onl.get("online") is False:
            return {"ok": False, "kind": "remote", "load": "none", "reason": "当前离线，在线/网关模型不可用"}
        if rt.get("perf_hot"):
            return {"ok": False, "kind": "remote", "load": "none", "reason": "性能保护节流中，不新增 AI 调用"}
        if rt.get("playing_heavy"):
            return {"ok": False, "kind": "remote", "load": "none", "reason": "正在播放且全屏/特效占用：AI 让路播放"}
        return {"ok": True, "kind": "remote", "load": "remote", "unload_after": False, "ctx": "remote",
                "reason": "在线/网关模型（不占本地内存/显存，路由已判定可达）"}
    if not pid.startswith("local_"):
        # W56-A catalog 新增 provider：由路由/网关管理可用性，本模块不擅自否决或替换
        if rt.get("perf_hot") or rt.get("playing_heavy"):
            return {"ok": False, "kind": "unknown", "load": "none", "reason": "性能保护/播放让路：不新增 AI 调用"}
        return {"ok": True, "kind": "unknown", "load": "remote", "unload_after": False, "ctx": "default",
                "reason": "由 Capability Router 管理的 provider（本模块不独立选型）"}
    spec = PROVIDER_RESOURCE.get(pid)
    hot = pid in (mods.get("hot") or [])
    perf_hot = bool(rt.get("perf_hot"))
    playing = bool(rt.get("playing"))
    playing_heavy = bool(rt.get("playing_heavy")) or (playing and (bool(rt.get("fullscreen")) or bool(rt.get("fx_active"))))
    if hot:
        if perf_hot:
            return {"ok": False, "kind": "local", "load": "none", "reason": "性能保护节流中，不新增本地推理"}
        if playing_heavy:
            return {"ok": False, "kind": "local", "load": "none", "reason": "正在播放且全屏/特效占用：本地模型让路播放"}
        return {"ok": True, "kind": "local", "load": "hot", "unload_after": False,
                "ctx": ("small" if level == "L2" else "default"), "reason": "模型已热，零加载开销"}
    if perf_hot:
        return {"ok": False, "kind": "local", "load": "none", "reason": "性能保护节流中，不自动加载模型"}
    if playing_heavy:
        return {"ok": False, "kind": "local", "load": "none", "reason": "正在播放且全屏/特效占用：不加载模型（让路播放）"}
    if playing:
        return {"ok": False, "kind": "local", "load": "none", "reason": "正在播放：不加载本地模型（让路播放/保播放流畅）"}
    if not allow_load:
        return {"ok": False, "kind": "local", "load": "none", "reason": "当前档位/模式不允许加载本地模型"}
    if spec:
        tier_cap = LEVEL_LOCAL_TIER_CAP.get(level) or set()
        if spec.get("tier") not in tier_cap:
            return {"ok": False, "kind": "local", "load": "none",
                    "reason": "%s 档不使用 %s（%s 档位，超出本档本地模型上限）" % (level, spec.get("label"), spec.get("tier"))}
        if pid == "local_qwen35_0_8b" and task in ("lyric_select", "lyric_align", "longmix_judge", "lyric_proofread"):
            return {"ok": False, "kind": "local", "load": "none",
                    "reason": "0.8B 仅只读问答/简单路由/兜底，不用于歌词找词/打轴（契约 §1）"}
        ram_avail = int(mem.get("ram_avail_mb") or 0)
        ram_total = int(mem.get("ram_total_mb") or 0)
        has_gpu = bool(mem.get("has_nvidia"))
        vf = int(mem.get("vram_free_mb") or 0)
        eff_ram = ram_avail if ram_avail > 0 else ram_total
        need_v = int(spec.get("vram_mb") or 0)
        need_r_gpu = int(spec.get("ram_gpu_mb") or 0)
        need_r_cpu = int(spec.get("ram_cpu_mb") or 0)
        fit_gpu = bool(has_gpu and vf >= need_v and eff_ram >= need_r_gpu)
        fit_cpu = bool(eff_ram >= need_r_cpu)
        if not (fit_gpu or fit_cpu):
            return {"ok": False, "kind": "local", "load": "none",
                    "reason": "剩余资源不足：%s 需空闲显存≈%dMB/可用内存≈%dMB（当前显存 %dMB、可用内存 %dMB），不加载模型"
                              % (spec.get("label"), need_v, need_r_cpu, vf, eff_ram)}
        if level == "L2":
            return {"ok": True, "kind": "local", "load": "temp_load", "unload_after": True, "ctx": "small",
                    "reason": "L2 手动触发：经路由用 t0 小模型临时加载（小 ctx，用完卸载）"}
        return {"ok": True, "kind": "local", "load": "auto_start", "unload_after": False, "ctx": "default",
                "reason": "有剩余资源：按路由结果加载模型介入关键节点"}
    # 未知的本地 provider：不否决加载门槛，仅检查最基础的可用内存>1GB
    if int(mem.get("ram_avail_mb") or 0) > 0 and int(mem.get("ram_avail_mb") or 0) < 1024:
        return {"ok": False, "kind": "local", "load": "none", "reason": "可用内存 <1GB，不加载本地模型"}
    return {"ok": True, "kind": "local", "load": ("temp_load" if level == "L2" else "auto_start"),
            "unload_after": (level == "L2"), "ctx": ("small" if level == "L2" else "default"),
            "reason": "由 Capability Router 判定模型与资源"}


# ---------------------------------------------------------------------------
# 策略评估
# ---------------------------------------------------------------------------

def _is_longmix_item(item: Dict[str, Any]) -> bool:
    try:
        dur = float(item.get("duration") or item.get("page_duration") or 0.0)
    except Exception:
        dur = 0.0
    title = str(item.get("title") or "")
    return bool(dur > 420.0 or LONG_MIX_RE.search(title))


def item_task_of(item: Dict[str, Any]) -> str:
    return "longmix_judge" if _is_longmix_item(item or {}) else "lyric_select"


def _item_lang(item: Dict[str, Any]) -> str:
    t = str((item or {}).get("title") or "")
    if re.search(r"[\u3040-\u30ff]", t):
        return "ja"
    if re.search(r"[\u4e00-\u9fff]", t):
        return "zh"
    if re.search(r"[A-Za-z]", t):
        return "en"
    return "auto"


def _cap_budget(level: str, desired: Optional[str]) -> str:
    order = {"eco": 0, "balanced": 1, "quality": 2}
    d = desired if desired in order else {"L0": "quality", "L1": "balanced", "L2": "eco", "L3": "eco"}[level]
    cap = {"L0": "quality", "L1": "quality", "L2": "eco", "L3": "eco"}[level]
    return d if order.get(d, 1) <= order.get(cap, 1) else cap


def _ctx_tokens(node: str, level: str) -> int:
    base = int(NODE_CONTEXT_TOKENS.get(node, 2048))
    if level == "L2":
        return min(base, 1024 if node == "bitran_clue" else 2048)
    if level == "L1":
        return min(base, 4096)
    return base


def _disabled_policy(item: Optional[Dict[str, Any]], reason: str = "") -> Dict[str, Any]:
    task = item_task_of(item or {})
    reasons = [reason or "BM_W56_DEGRADE=0：W56 降级策略已关闭（回滚原管线）"]
    dec_base = {"level": None, "allow_ai": False, "task": task, "route": None, "reasons": reasons, "cache_ver": CACHE_VER}
    decs = {n: dict(dec_base, node=n, label=NODE_LABELS.get(n, n), use_ai=False, reasons=list(reasons)) for n in ALL_NODES}
    return {
        "ok": True, "enabled": False, "module": "w56_degrade_policy", "version": MODULE_VERSION,
        "cache_ver": CACHE_VER, "item_key": str((item or {}).get("key") or (item or {}).get("bvid") or ""),
        "task": task, "item_task": task, "level": None, "level_base": None, "level_name": "", "level_label": "",
        "tier": None, "tier_base": None, "host_tier": None, "host_tiers": [],
        "allow_ai": False, "route": None, "reasons": reasons,
        "primary_node": "select_source", "manual": False, "force_refresh": False,
        "stages": {"run_bilibili": True, "run_lrc": True, "run_retime": True, "run_asr": True,
                   "run_bitran_clue": False, "run_bitran_fallback": False},
        "timeouts": {}, "budget_sec": None, "allow_local_asr_intent": False, "allow_local_asr_effective": False,
        "ai_enabled": False, "ai_max_calls": 0, "ai_timeout_s": 0.0, "ai_decisions": decs,
        "ai_route": None, "notice": "", "probe_brief": {}, "bottleneck": [],
    }


def policy_for_item(item: Optional[Dict[str, Any]] = None, probe: Optional[Dict[str, Any]] = None,
                    allow_local_asr: Optional[bool] = None, manual: bool = False,
                    force_refresh: bool = False, level_override: Optional[str] = None,
                    tier_override: Optional[str] = None, env: Optional[Dict[str, str]] = None,
                    adapter: Optional[Callable[..., Any]] = None, use_cache: bool = True,
                    compute_ai_decisions: bool = True, **probe_kw: Any) -> Dict[str, Any]:
    """主策略：档位 + 阶段开关/超时/预算 + 每关键节点 AI 决策（经 Capability Router）。"""
    item_d = dict(item or {}) if isinstance(item, dict) else {}
    e = os.environ if env is None else env
    if not is_enabled(e):
        return _disabled_policy(item_d)
    probe_d = probe if isinstance(probe, dict) else resource_probe(use_cache=use_cache, env=e, **probe_kw)
    ov = _norm_level_override(level_override) or _norm_level_override(tier_override) \
        or _norm_level_override(e.get("BM_W56_DEGRADE_LEVEL")) or _norm_level_override(e.get("BM_W56_DEGRADE_TIER"))
    base, eff, reasons = select_level(probe_d, force_level=ov)
    cfg = LEVEL_CFG[eff]
    flags = dict(cfg["stages"])
    timeouts = dict(cfg["timeouts"])
    ai_cfg = dict(cfg["ai"])
    rt = probe_d.get("runtime") or {}
    mem = probe_d.get("memory") or {}
    onl = probe_d.get("online") or {}
    allow_asr_intent = bool(allow_local_asr)
    # 手动一键生成（force + allow_local_asr）：在 L1/L2（非性能过热）允许用户显式跑一次本地 ASR/重打轴，
    # 不再被紧凑档静默跳过（否则用户点生成字幕只得到降级提示/空结果）。
    try:
        if bool(manual and allow_asr_intent and eff in ("L1", "L2") and not bool(rt.get("perf_hot"))):
            flags["run_asr"] = True
            if float(timeouts.get("asr_s") or 0) <= 0:
                timeouts["asr_s"] = 45.0
            flags["run_retime"] = True
            if float(timeouts.get("retime_s") or 0) <= 0:
                timeouts["retime_s"] = 12.0
    except Exception:
        pass
    budget_sec = float(cfg["budget_sec"] if (allow_asr_intent and flags.get("run_asr")) else cfg["budget_sec_no_asr"])
    if bool(manual and allow_asr_intent and flags.get("run_asr")):
        budget_sec = max(budget_sec, 60.0)
    if bool(rt.get("perf_hot")):
        budget_sec = min(budget_sec, 30.0 if eff in ("L0", "L1") else budget_sec)
    if 0 < int(mem.get("ram_avail_mb") or 0) < 2600 and eff in ("L0", "L1"):
        budget_sec = min(budget_sec, 35.0)

    longmix = _is_longmix_item(item_d)
    itask = item_task_of(item_d)
    lang = _item_lang(item_d)
    perf_hot = bool(rt.get("perf_hot"))
    playing = bool(rt.get("playing"))
    playing_heavy = bool(rt.get("playing_heavy")) or (playing and (bool(rt.get("fullscreen")) or bool(rt.get("fx_active"))))
    allow_load = bool(eff != "L3" and (not perf_hot) and (not playing_heavy) and (not playing))
    budget_used = _cap_budget(eff, onl.get("budget_override") if onl.get("budget_override") in ("eco", "balanced", "quality") else None)

    primary_node = "global_verify" if (longmix and eff == "L0" and ai_cfg.get("auto") and "global_verify" in (ai_cfg.get("auto_nodes") or [])) else "select_source"
    auto_on = bool(ai_cfg.get("auto"))
    auto_nodes = set(ai_cfg.get("auto_nodes") or [])
    manual_nodes = set(ai_cfg.get("manual_nodes") or [])
    manual_ok = bool(manual)
    if auto_on:
        max_calls = int(ai_cfg.get("max_calls") or 0)
    else:
        max_calls = int(ai_cfg.get("manual_max_calls") or 0) if manual_ok else 0
    timeout_s = float(ai_cfg.get("timeout_s") or 0.0)

    decisions: Dict[str, Dict[str, Any]] = {}
    used_models: List[str] = []
    for node in ALL_NODES:
        task_n = node_task(node, item_d)
        allowed = (auto_on and node in auto_nodes) or (manual_ok and node in manual_nodes and eff in ("L0", "L1", "L2"))
        if node == "global_verify" and eff != "L0":
            allowed = False
        fallback_route = None
        dec_reasons: List[str] = []
        if not allowed:
            if eff == "L3":
                r_why = "L3 最低档不加载模型（只 B 站现成字幕+缓存+提示）"
            elif eff == "L2" and not manual_ok:
                r_why = "L2 紧凑档默认不自动调 AI（程序化优先；仅用户手动 force 时经路由用 t0 小模型）"
            elif node == "global_verify" and eff != "L0":
                r_why = "%s 档不开全局仲裁节点 global_verify" % eff
            else:
                r_why = "当前档位/模式不启用该 AI 节点"
            decisions[node] = {
                "node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False, "use_ai": False,
                "task": task_n, "route": None, "model": "", "provider_kind": "", "load": "none",
                "unload_after": False, "ctx": "none", "timeout_s": timeout_s, "reasons": [r_why],
                "reason": r_why, "cache_ver": CACHE_VER,
            }
            continue
        if perf_hot:
            r_why = "性能保护节流(hot)：不新增 AI 调用（程序化优先）"
            decisions[node] = {"node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False,
                               "use_ai": False, "task": task_n, "route": None, "model": "", "provider_kind": "",
                               "load": "none", "unload_after": False, "ctx": "none", "timeout_s": timeout_s,
                               "reasons": [r_why], "reason": r_why, "cache_ver": CACHE_VER}
            continue
        if playing_heavy:
            r_why = "正在播放且全屏/特效占用：AI 让路播放（程序化优先）"
            decisions[node] = {"node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False,
                               "use_ai": False, "task": task_n, "route": None, "model": "", "provider_kind": "",
                               "load": "none", "unload_after": False, "ctx": "none", "timeout_s": timeout_s,
                               "reasons": [r_why], "reason": r_why, "cache_ver": CACHE_VER}
            continue
        if max_calls <= 0:
            r_why = "AI 调用预算为 0（程序化优先）"
            decisions[node] = {"node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False,
                               "use_ai": False, "task": task_n, "route": None, "model": "", "provider_kind": "",
                               "load": "none", "unload_after": False, "ctx": "none", "timeout_s": timeout_s,
                               "reasons": [r_why], "reason": r_why, "cache_ver": CACHE_VER}
            continue
        if not compute_ai_decisions:
            # W111b：仅取歌词资源预算（level/stages/timeouts/budget_sec/notice）的调用方不需要预跑 AI 节点路由。
            # stages/timeouts/budget_sec 在上面已由 cfg/probe_d 定稿，跳过逐节点 models_status 冷扫描不影响任何歌词阶段开关与预算。
            decisions[node] = {
                "node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False, "use_ai": False,
                "task": task_n, "route": None, "model": "", "provider_kind": "", "load": "none",
                "unload_after": False, "ctx": "none", "timeout_s": timeout_s,
                "reasons": ["纯预算模式：跳过 AI 节点路由预探测"], "reason": "纯预算模式：跳过 AI 节点路由预探测",
                "cache_ver": CACHE_VER,
            }
            continue
        req = ra.build_request(
            task=task_n, need_json=True, need_vision=False, lang=lang,
            context_tokens=_ctx_tokens(node, eff),
            speed_pref=str(ai_cfg.get("speed_pref") or "balanced"),
            budget=budget_used, allow_gateway=bool(ai_cfg.get("allow_gateway")))
        route = route_for_request(req, probe_d, eff, adapter=adapter, use_cache=use_cache)
        dec_reasons = list(reasons)
        if route.get("ok") and route.get("provider_id"):
            fit = provider_resource_fit(str(route.get("provider_id") or ""), route.get("tier"), probe_d, eff,
                                        allow_load=allow_load, task=task_n, manual=manual_ok)
            if fit.get("ok"):
                model_id = str(route.get("provider_id") or "")
                used_models.append(model_id)
                dec_reasons.append("Capability Router → %s（tier=%s，%s）" % (
                    model_id, route.get("tier") or "-", "占位路由" if route.get("placeholder") else (route.get("source") or "router")))
                if route.get("reason"):
                    dec_reasons.append("路由理由：%s" % str(route.get("reason"))[:160])
                dec_reasons.append(str(fit.get("reason") or ""))
                decisions[node] = {
                    "node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": True, "use_ai": True,
                    "task": task_n, "route": route, "model": model_id,
                    "provider_kind": str(fit.get("kind") or ""), "load": str(fit.get("load") or "none"),
                    "unload_after": bool(fit.get("unload_after")), "ctx": str(fit.get("ctx") or "default"),
                    "timeout_s": (min(timeout_s, 6.0) if (eff == "L2" and not auto_on) else timeout_s),
                    "reasons": dec_reasons, "reason": str(fit.get("reason") or "ok"), "cache_ver": CACHE_VER,
                }
                continue
            fallback_route = route
            r_why = "资源/档位门槛否决路由结果 %s：%s" % (route.get("provider_id"), fit.get("reason"))
            dec_reasons.append(r_why)
            decisions[node] = {
                "node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False, "use_ai": False,
                "task": task_n, "route": fallback_route, "model": "", "provider_kind": str(fit.get("kind") or ""),
                "load": "none", "unload_after": False, "ctx": "none", "timeout_s": timeout_s,
                "reasons": dec_reasons, "reason": r_why, "cache_ver": CACHE_VER, "vetoed": True,
            }
            continue
        r_why = "Capability Router 未返回可用模型：%s" % (str(route.get("reason") or route.get("error") or "no_provider")[:160])
        dec_reasons.append(r_why)
        decisions[node] = {
            "node": node, "label": NODE_LABELS.get(node, node), "level": eff, "allow_ai": False, "use_ai": False,
            "task": task_n, "route": (route if (route.get("provider_id") or route.get("ok") is False) else None),
            "model": "", "provider_kind": "", "load": "none", "unload_after": False, "ctx": "none",
            "timeout_s": timeout_s, "reasons": dec_reasons, "reason": r_why, "cache_ver": CACHE_VER,
        }

    # 手动 L2 时实际可用调用次数不超过 manual_max_calls
    primary_dec = decisions.get(primary_node) or decisions["select_source"]
    allow_ai_any = any(bool(d.get("allow_ai")) for d in decisions.values())
    if eff == "L2" and manual_ok:
        # L2 手动只给 1 次预算；多节点都允许但由 ai_max_calls 限制
        max_calls = int(ai_cfg.get("manual_max_calls") or 0)
    if eff == "L3":
        max_calls = 0

    notice = str(cfg.get("notice") or "")
    dyn = ""
    if perf_hot and base in ("L0", "L1"):
        dyn = "检测到性能保护节流：本次歌词任务临时按 L2 轻管线（不跑重 ASR/AI、不加载模型）"
    elif playing_heavy and base in ("L0", "L1"):
        dyn = "正在播放且全屏/特效占用：本次任务优先让路播放（临时按 L2 轻管线，不跑重 ASR/AI、不加载模型）"
    elif playing_heavy and base in ("L2",):
        dyn = "正在播放且全屏/特效占用：AI 让路播放（仅程序化管线）"
    if dyn:
        notice = dyn + ("；" + notice if notice else "")

    route_out = primary_dec.get("route") if primary_dec.get("allow_ai") else None
    if route_out is None and eff in ("L0", "L1") and not manual_ok:
        route_out = None
    return {
        "ok": True, "enabled": True, "module": "w56_degrade_policy", "version": MODULE_VERSION,
        "cache_ver": CACHE_VER, "item_key": str(item_d.get("key") or item_d.get("bvid") or ""),
        "task": primary_dec.get("task") or itask, "item_task": itask,
        "level": eff, "level_base": base, "level_name": cfg["name"], "level_label": cfg["label"],
        "tier": eff, "tier_base": base, "host_tier": HOST_TIER_MAP.get(eff),
        "host_tiers": list(HOST_TIER_CANDIDATES.get(eff) or []),
        "allow_ai": bool(primary_dec.get("allow_ai")),
        "route": route_out,
        "reasons": reasons, "manual": bool(manual_ok), "force_refresh": bool(force_refresh),
        "primary_node": primary_node,
        "stages": flags, "timeouts": timeouts, "budget_sec": round(budget_sec, 1),
        "allow_local_asr_intent": allow_asr_intent,
        "allow_local_asr_effective": bool(allow_asr_intent and flags.get("run_asr")),
        "ai_enabled": bool(allow_ai_any), "ai_max_calls": int(max_calls), "ai_timeout_s": float(timeout_s),
        "ai_route": {
            "primary_node": primary_node,
            "provider_id": (route_out or {}).get("provider_id") if isinstance(route_out, dict) else "",
            "tier": (route_out or {}).get("tier") if isinstance(route_out, dict) else None,
            "source": (route_out or {}).get("source") if isinstance(route_out, dict) else "",
            "placeholder": bool((route_out or {}).get("placeholder")) if isinstance(route_out, dict) else False,
            "reason": (route_out or {}).get("reason") if isinstance(route_out, dict) else "",
            "budget": budget_used, "allow_gateway": bool(ai_cfg.get("allow_gateway")),
            "models": sorted(set(used_models)),
        },
        "ai_decisions": decisions,
        "notice": notice,
        "probe_brief": probe_brief(probe_d),
        "bottleneck": list(probe_d.get("bottleneck") or []),
        "config_summary": {
            "level": eff, "host_tier": HOST_TIER_MAP.get(eff), "budget": budget_used,
            "allow_load": allow_load, "playing": playing, "playing_heavy": playing_heavy, "perf_hot": perf_hot,
        },
    }


def decide(item: Optional[Dict[str, Any]] = None, node: Optional[str] = None,
           probe: Optional[Dict[str, Any]] = None, level_override: Optional[str] = None,
           tier_override: Optional[str] = None, manual: bool = False, force_refresh: bool = False,
           env: Optional[Dict[str, str]] = None, adapter: Optional[Callable[..., Any]] = None,
           use_cache: bool = True, **probe_kw: Any) -> Dict[str, Any]:
    """决策接口（契约字段）：返回 {level, allow_ai, task, route?, reasons, cache_ver, ...}。

    - node 为空时按本曲主节点（普通曲 select_source / 长混剪 L0 global_verify）给出决策；
    - 传 node（select_source|phonetic_guess|chunk_align|bitran_clue|global_verify）则返回该关键节点决策；
    - 纯决策：不加载模型、不推理、不写缓存；模型一律由 W56-A Capability Router 决定。
    """
    item_d = dict(item or {}) if isinstance(item, dict) else {}
    e = os.environ if env is None else env
    if not is_enabled(e):
        pol = _disabled_policy(item_d)
        return {"ok": True, "enabled": False, "level": None, "level_base": None, "level_name": "", "host_tier": None,
                "allow_ai": False, "task": pol["task"], "item_task": pol["task"], "route": None,
                "reasons": list(pol["reasons"]), "cache_ver": CACHE_VER, "module": "w56_degrade_policy",
                "version": MODULE_VERSION, "notice": "", "probe_brief": {}, "bottleneck": []}
    probe_d = probe if isinstance(probe, dict) else resource_probe(use_cache=use_cache, env=e, **probe_kw)
    pol = policy_for_item(item_d, probe=probe_d, manual=manual, force_refresh=force_refresh,
                          level_override=level_override, tier_override=tier_override, env=e,
                          adapter=adapter, use_cache=use_cache)
    n = str(node or "").strip()
    if n not in ALL_NODES:
        n = pol.get("primary_node") or "select_source"
    dec = (pol.get("ai_decisions") or {}).get(n) or {}
    reasons_all = list(pol.get("reasons") or []) + [r for r in (dec.get("reasons") or []) if r not in (pol.get("reasons") or [])]
    return {
        "ok": True, "enabled": True, "module": "w56_degrade_policy", "version": MODULE_VERSION,
        "cache_ver": CACHE_VER, "item_key": pol.get("item_key") or "",
        "level": pol.get("level"), "level_base": pol.get("level_base"), "level_name": pol.get("level_name"),
        "level_label": pol.get("level_label"), "tier": pol.get("level"), "host_tier": pol.get("host_tier"),
        "host_tiers": list(pol.get("host_tiers") or []),
        "allow_ai": bool(dec.get("allow_ai")), "task": dec.get("task") or pol.get("task"),
        "item_task": pol.get("item_task"), "node": n,
        "route": (dec.get("route") if dec.get("allow_ai") else None),
        "route_considered": dec.get("route"),
        "reasons": reasons_all,
        "manual": bool(pol.get("manual")), "force_refresh": bool(pol.get("force_refresh")),
        "stages": pol.get("stages"), "timeouts": pol.get("timeouts"), "budget_sec": pol.get("budget_sec"),
        "ai_max_calls": pol.get("ai_max_calls"), "ai_timeout_s": pol.get("ai_timeout_s"),
        "allow_local_asr_effective": pol.get("allow_local_asr_effective"),
        "notice": pol.get("notice"), "probe_brief": pol.get("probe_brief"),
        "bottleneck": list(pol.get("bottleneck") or []),
        "nodes": {k: {"allow_ai": bool(v.get("allow_ai")), "task": v.get("task"),
                      "provider_id": (v.get("route") or {}).get("provider_id") if isinstance(v.get("route"), dict) else "",
                      "reason": v.get("reason") or ""}
                  for k, v in (pol.get("ai_decisions") or {}).items()},
        "decision": dec,
    }


def policy_brief(policy: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """给 orchestrator 结果/日志/接口的精简摘要（含契约字段；不含探测细节/Key）。"""
    if not isinstance(policy, dict):
        return {}
    r = policy.get("route") if isinstance(policy.get("route"), dict) else {}
    return {
        "enabled": bool(policy.get("enabled", True)), "level": policy.get("level"),
        "level_base": policy.get("level_base"), "level_name": policy.get("level_name") or "",
        "host_tier": policy.get("host_tier"), "cache_ver": CACHE_VER,
        "allow_ai": bool(policy.get("allow_ai")), "task": policy.get("task") or "",
        "item_task": policy.get("item_task") or "",
        "route": ({"provider_id": r.get("provider_id"), "tier": r.get("tier"), "reason": r.get("reason") or "",
                   "source": r.get("source") or "", "placeholder": bool(r.get("placeholder"))} if r else None),
        "reasons": list(policy.get("reasons") or [])[:4],
        "ai_enabled": bool(policy.get("ai_enabled")), "ai_max_calls": int(policy.get("ai_max_calls") or 0),
        "budget_sec": policy.get("budget_sec"), "notice": policy.get("notice") or "",
    }


def levels_table() -> Dict[str, Any]:
    """L0–L3 档位表（可 JSON 序列化；主档映射/阶段/超时/预算）。"""
    out: Dict[str, Any] = {}
    for code in LEVEL_ORDER:
        t = LEVEL_CFG[code]
        out[code] = {
            "level": code, "name": t["name"], "label": t["label"], "hardware_hint": t["hardware_hint"],
            "host_tier": HOST_TIER_MAP.get(code), "host_tiers": list(HOST_TIER_CANDIDATES.get(code) or []),
            "stages": dict(t["stages"]), "timeouts": dict(t["timeouts"]),
            "budget_sec": t["budget_sec"], "budget_sec_no_asr": t["budget_sec_no_asr"],
            "ai": copy.deepcopy(t["ai"]), "notice": t["notice"],
        }
    return out


def snapshot(decision: Optional[Dict[str, Any]] = None, probe: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """GET /api/degrade/policy 用：档位表 + 决策快照（无 Key 明文）。"""
    dec = decision if isinstance(decision, dict) else decide({})
    return {
        "module": "w56_degrade_policy", "version": MODULE_VERSION, "cache_ver": CACHE_VER,
        "enabled": bool(dec.get("enabled", True)), "level_order": list(LEVEL_ORDER),
        "main_tier_map": {k: HOST_TIER_MAP[k] for k in LEVEL_ORDER},
        "levels": levels_table(), "decision": dec,
        "probe_brief": (probe_brief(probe) if isinstance(probe, dict) else (dec or {}).get("probe_brief") or {}),
        "host_tier_map_main_to_level": dict(MAIN_TIER_TO_LEVEL),
    }


# ---------------------------------------------------------------------------
# S2 AI 歌词工作流钩子 / S1 Skill 路由（未合入时安全返回 skipped/fallback=procedural）
# ---------------------------------------------------------------------------

def register_ai_hook(fn: Optional[Callable[..., Any]]) -> Optional[Callable[..., Any]]:
    """注册 S2 钩子：fn(node, payload, ctx) -> dict；ctx 含 route/model/decision；传 None 注销。"""
    global _AI_HOOK
    old = _AI_HOOK
    _AI_HOOK = fn if callable(fn) else None
    return old


def register_skill_router(fn: Optional[Callable[..., Any]]) -> Optional[Callable[..., Any]]:
    global _SKILL_ROUTER
    old = _SKILL_ROUTER
    _SKILL_ROUTER = fn if callable(fn) else None
    return old


def get_skill_hint(scene: str = "lyric", sub_scene: Optional[str] = None,
                   payload: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    if _SKILL_ROUTER is None:
        return {"ok": False, "skipped": True, "reason": "skill_router_not_registered"}
    try:
        r = _SKILL_ROUTER(scene, sub_scene, payload or {})
        if isinstance(r, dict):
            r.setdefault("ok", True)
            return r
        return {"ok": True, "value": r}
    except Exception as e:
        return {"ok": False, "skipped": True, "reason": "skill_router_error: %s" % str(e)[:80]}


def clear_hooks_for_tests() -> None:
    global _AI_HOOK, _SKILL_ROUTER
    _AI_HOOK = None
    _SKILL_ROUTER = None


def invoke_ai_node(node: str, payload: Optional[Dict[str, Any]] = None,
                   policy: Optional[Dict[str, Any]] = None,
                   hook_fn: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    """按策略决策调用 S2 钩子（模型由路由决定，本函数不直连模型）；不允许/未注册/异常 → procedural。"""
    node = str(node or "")
    if not isinstance(policy, dict):
        return {"ok": False, "skipped": True, "fallback": "procedural", "reason": "no_policy"}
    dec = (policy.get("ai_decisions") or {}).get(node)
    if not isinstance(dec, dict) or not dec.get("allow_ai"):
        return {"ok": False, "skipped": True, "fallback": "procedural",
                "reason": (dec or {}).get("reason") or "ai_not_allowed_by_policy", "decision": dec or {}}
    used = int(policy.get("_ai_calls_used") or 0)
    max_calls = int(policy.get("ai_max_calls") or 0)
    if max_calls <= 0 or used >= max_calls:
        return {"ok": False, "skipped": True, "fallback": "procedural",
                "reason": "ai_call_budget_exhausted(%d/%d)" % (used, max_calls), "decision": dec}
    fn = hook_fn if callable(hook_fn) else _AI_HOOK
    if fn is None:
        return {"ok": False, "skipped": True, "fallback": "procedural",
                "reason": "ai_hook_not_registered", "decision": dec}
    route = dec.get("route") if isinstance(dec.get("route"), dict) else {}
    ctx = {"policy": policy, "decision": dec, "route": route, "model": dec.get("model")}
    try:
        res = fn(node, payload or {}, ctx)
    except Exception as e:
        return {"ok": False, "fallback": "procedural", "error": "ai_hook_error: %s" % str(e)[:100], "decision": dec}
    policy["_ai_calls_used"] = used + 1
    if not isinstance(res, dict):
        res = {"ok": True, "value": res}
    res = dict(res)
    res.setdefault("ok", True)
    res["node"] = node
    res["model"] = dec.get("model")
    res["route"] = copy.deepcopy(route)
    res["cache_ver"] = CACHE_VER
    if not res.get("ok"):
        res["fallback"] = "procedural"
    return res


__all__ = [
    "MODULE_VERSION", "CACHE_VER", "LEVEL_ORDER", "ALL_NODES", "NODE_LABELS", "LEVEL_CFG", "HOST_TIER_MAP",
    "HOST_TIER_CANDIDATES", "MAIN_TIER_TO_LEVEL", "PROVIDER_RESOURCE", "is_enabled", "normalize_hardware",
    "to_hardware_api", "compute_bottleneck", "resource_probe", "probe_brief", "select_level",
    "provider_resource_fit", "route_for_request", "policy_for_item", "policy_brief", "decide",
    "levels_table", "snapshot", "item_task_of", "node_task", "register_ai_hook", "register_skill_router",
    "get_skill_hint", "invoke_ai_node", "clear_hooks_for_tests", "clear_caches_for_tests",
]
