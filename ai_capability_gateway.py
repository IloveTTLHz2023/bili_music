# -*- coding: utf-8 -*-
"""AI 服务分级自动适配与冗余网关（独立模块，仅依赖 Python 标准库）。

定位：
    把「歌词文本搜索 / ASR / 读音对齐 / LLM 选词 / 人声分离 / 控制台对话」等 AI 能力抽象成
    「服务(Service) -> 有序 Provider 链」，按本机 CPU / 内存 / GPU 显存 / 网络环境自动适配
    eco / balanced / quality 三档预算，并提供超时、异常、熔断、统计与可 JSON 序列化的状态快照。

设计要点：
    1. 只探测、不启动：nvidia-smi 只读调用一次且不重试，绝不启动 llama-server 或任何推理。
    2. 显存闸门：Provider 的 min_vram_mb 必须落在当前预算档位的显存上限内才允许入选；
       本地大模型服务占满显存（如只剩 ~0.8GB）时，大模型自动出局，回退到小模型 / 在线 / 规则。
    3. 离线安全：网络探测短超时（<=2s）、并行、结果缓存 5 分钟、可关闭；失败不抛异常。
    4. 零外部依赖：只用标准库；测试全部通过注入 mock 探测数据完成，不做真实推理。
    5. 预留给「聊天/控制台 AI 接管」的 LLM_CHAT 服务（本地大/小模型 + 在线 + 规则模板兜底）。

模块内所有时间：熔断/耗时用单调钟(monotonic)，展示/缓存用墙上钟(time.time)，均可注入。
"""

from __future__ import annotations

import copy
import ctypes
import importlib.util
import json
import math
import os
import shutil
import socket
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

MODULE_VERSION = "1.2.0"

# ---------------------------------------------------------------------------
# 1. 常量：服务类型 / Provider 种类 / 预算档位
# ---------------------------------------------------------------------------

#: 网关支持的服务类型（顺序即展示顺序）
SERVICES: Tuple[str, ...] = (
    "LYRIC_TEXT",    # 多源歌词文本搜索
    "ASR",           # 语音识别（转写粗时间轴）
    "PHON_ALIGN",    # 读音对齐打轴
    "LLM_SELECT",    # LLM 找词 / 选句 / 填词
    "STEM_SEP",      # 人声 / 伴奏分离（消音）
    "LLM_CHAT",      # 控制台对话 + 工具调用（预留）
)

SERVICE_LABELS: Dict[str, str] = {
    "LYRIC_TEXT": "多源歌词文本搜索",
    "ASR": "语音识别 ASR",
    "PHON_ALIGN": "读音对齐打轴",
    "LLM_SELECT": "LLM 找词选句填词",
    "STEM_SEP": "人声/伴奏分离消音",
    "LLM_CHAT": "控制台对话+工具调用（预留）",
}

#: Provider 运行形态
KINDS: Tuple[str, ...] = ("local_model", "local_rule", "online_api", "manual_web")

#: 三档预算（auto 仅作为请求值，会推导成三档之一）
BUDGETS: Tuple[str, ...] = ("eco", "balanced", "quality")
BUDGET_LABELS: Dict[str, str] = {
    "eco": "省电",
    "balanced": "标准",
    "quality": "性能",
}
_BUDGET_ALIASES: Dict[str, str] = {
    "auto": "auto", "": "auto",
    "eco": "eco", "save": "eco", "省电": "eco", "低": "eco",
    "balanced": "balanced", "balance": "balanced", "normal": "balanced", "标准": "balanced", "均衡": "balanced",
    "quality": "quality", "high": "quality", "性能": "quality", "高": "quality",
}

#: 各档计分权重（质量 / 速度 / 资源惩罚 / 联网惩罚）
BUDGET_WEIGHTS: Dict[str, Dict[str, float]] = {
    "eco":      {"quality": 0.10, "speed": 0.30, "resource": 0.90, "network": 0.30},
    "balanced": {"quality": 0.55, "speed": 0.30, "resource": 0.45, "network": 0.25},
    "quality":  {"quality": 1.00, "speed": 0.15, "resource": 0.10, "network": 0.05},
}

#: 各档对不同 kind 的偏好偏置
KIND_BIAS: Dict[str, Dict[str, float]] = {
    "eco":      {"local_rule": 0.35, "local_model": 0.08, "online_api": 0.00, "manual_web": -0.25},
    "balanced": {"local_rule": -0.10, "local_model": 0.03, "online_api": 0.00, "manual_web": -0.35},
    "quality":  {"local_rule": 0.00, "local_model": 0.12, "online_api": 0.00, "manual_web": -0.35},
}

#: eco 档显存上限（不碰独显重模型）
ECO_VRAM_CAP_MB = 1024
#: balanced 档显存上限系数与保留量：free * 0.5 - 256
BALANCED_VRAM_RATIO = 0.5
BALANCED_VRAM_RESERVE_MB = 256
#: quality 档默认保留显存（允许吃满剩余显存的大模型，但留少量安全余量）
DEFAULT_QUALITY_VRAM_RESERVE_MB = 512

#: 探针结果 / 网络探测缓存
PROBE_CACHE_TTL_S = 30.0
DEFAULT_NET_CACHE_TTL_S = 300.0
NET_MAX_TIMEOUT_S = 2.0

#: 常见免费/在线 AI 端点（id 仅用于展示，host 用于 TCP 可达性探测）
DEFAULT_NET_ENDPOINTS: List[Dict[str, Any]] = [
    {"id": "siliconflow", "host": "api.siliconflow.cn", "port": 443},
    {"id": "openrouter", "host": "openrouter.ai", "port": 443},
    {"id": "groq", "host": "api.groq.com", "port": 443},
    {"id": "gemini", "host": "generativelanguage.googleapis.com", "port": 443},
    {"id": "bcut", "host": "member.bilibili.com", "port": 443},
    {"id": "netease", "host": "music.163.com", "port": 443},
]

#: API Key 环境变量映射（按顺序取第一个非空）
API_KEY_ENV: Dict[str, Tuple[str, ...]] = {
    "siliconflow": ("SILICONFLOW_API_KEY", "SF_API_KEY"),
    "openrouter": ("OPENROUTER_API_KEY",),
    "groq": ("GROQ_API_KEY",),
    "gemini": ("GEMINI_API_KEY", "GOOGLE_API_KEY"),
}

#: 默认生产项目根（只读探测模型/词典路径用，绝不写入）
DEFAULT_PROJECT_ROOT = r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music"

DEFAULT_CONFIG: Dict[str, Any] = {
    "project_root": DEFAULT_PROJECT_ROOT,
    # ASR 新模型（sherpa-onnx int8，W44 实测部署）根目录；可按机器实际安装位置覆盖
    "asr_models_root": r"C:\Users\user\Documents\Trae-CN\temp_20261226_01\asr_models",
    # W44 ASR 选型路由：lang=auto/zh/ja/en/es…；need_timestamps=True 时中文且高内存优先 FireRed
    "asr_routing": {
        "lang": "auto",
        "need_timestamps": False,
        "prefer_benchmark": True,
    },
    # 首次使用可选的性能评测（不强制、不自动运行；宿主/前端触发后调用 run_benchmark）
    "benchmark": {
        "enabled": True,
        "mode": "optional_first_run",   # 首次使用时询问用户是否跑一轮快速评测
        "results_file": "",             # 留空 → 模块同目录 gateway_bench.json
    },
    # None = auto（按硬件+网络+模型可用性推导）；可手动覆盖为 eco / balanced / quality
    "budget_override": None,
    "network_probe": {
        "enabled": True,
        "timeout_s": 1.0,            # 会被钳制到 <= 2s
        "cache_ttl_s": 300.0,        # 结果缓存 5 分钟
        "force_offline": False,
        "endpoints": copy.deepcopy(DEFAULT_NET_ENDPOINTS),
    },
    "hardware": {
        "command_timeout_s": 3.0,    # nvidia-smi 只读调用一次的超时
        "nvidia_smi_path": "",
        "vram_reserve_mb": DEFAULT_QUALITY_VRAM_RESERVE_MB,
    },
    "circuit_breaker": {
        "fail_threshold": 3,         # 连续失败 N 次熔断
        "cooldown_s": 60.0,          # 冷却 M 秒后半开试探
    },
    "timeouts": {
        "default_s": 120.0,
    },
    "api_keys": {
        "siliconflow": "",
        "openrouter": "",
        "groq": "",
        "gemini": "",
    },
    # 路径模板：{project_root} 会被替换
    "paths": {
        "asr_small": "{project_root}/asr_models/faster-whisper-small",
        "asr_turbo": "{project_root}/asr_models/faster-whisper-large-v3-turbo",
        # W44 换模实测部署的 4 个 sherpa-onnx int8 模型（位于 asr_models_root 下）
        "asr_sensevoice": "{asr_models_root}/sense_voice_2025-09-09",
        "asr_firered": "{asr_models_root}/fire_red_asr2_ctc_int8",
        "asr_cohere_nano": "{asr_models_root}/cohere_nano_int8",
        "asr_funasr": "{asr_models_root}/funasr_nano_int8",
        "sep_onnx": "{project_root}/models/Kim_Vocal_2.onnx",
        "sep_pro_model": "{project_root}/models/MDX23C-InstVoc_HQ.ckpt",
        "cmudict": "{project_root}/phonetics_cmudict.txt",
        "lyrics_dir": "{project_root}/lyrics",
    },
    # 本地 LLM（llama-server / 兼容 OpenAI 端口的本地服务），只探测端口/文件，不启动
    "local_llm": {
        "host": "127.0.0.1",
        "big_port": 8080,
        "small_port": 8081,
        "big_model_path": "",     # 可选：额外要求模型文件存在
        "small_model_path": "",
    },
    # 用户手动覆盖：{provider_id: {"enabled": bool, "force_state": "available"|"unavailable",
    #                              "priority": int, "timeout_s": float}}
    "providers": {},
    # 运行时自动写入的元信息（不落盘）
    "_meta": {},
}


# ---------------------------------------------------------------------------
# 2. 异常
# ---------------------------------------------------------------------------

class GatewayError(Exception):
    """网关基础异常。"""


class UnknownServiceError(GatewayError, ValueError):
    """未知服务类型。"""


class UnknownBudgetError(GatewayError, ValueError):
    """未知预算档位。"""


class NoAvailableProviderError(GatewayError):
    """某个服务在当前档位下没有任何可用 Provider。"""


class AllProvidersFailed(GatewayError):
    """链上全部 Provider 均失败（异常 / 超时 / 熔断跳过）。"""

    def __init__(self, service: str, budget: str, attempts: Optional[List[Dict[str, Any]]] = None,
                 message: str = ""):
        self.service = service
        self.budget = budget
        self.attempts: List[Dict[str, Any]] = list(attempts or [])
        super().__init__(message or f"服务 {service} 在 {budget} 档下全部 Provider 失败")


# ---------------------------------------------------------------------------
# 3. 数据结构
# ---------------------------------------------------------------------------

@dataclass
class CostProfile:
    """Provider 成本画像。"""
    min_vram_mb: int = 0          # 运行所需最小空闲显存（MB），0=不需要 GPU
    min_ram_mb: int = 0           # 运行所需最小可用内存（MB）
    cpu: float = 0.3              # CPU 占用强度 0~1（1=吃满多核）
    est_latency_s: float = 5.0    # 单次预估耗时（秒）
    needs_network: bool = False   # 是否需要联网
    quality: float = 50.0         # 质量分 0~100
    batch: bool = False           # 是否支持批处理

    def to_dict(self) -> Dict[str, Any]:
        return {
            "min_vram_mb": int(self.min_vram_mb),
            "min_ram_mb": int(self.min_ram_mb),
            "cpu": float(self.cpu),
            "est_latency_s": float(self.est_latency_s),
            "needs_network": bool(self.needs_network),
            "quality": float(self.quality),
            "batch": bool(self.batch),
        }


@dataclass
class Provider:
    """一个可调用的 AI 能力提供方。"""
    id: str
    name: str
    kind: str                                   # local_model / local_rule / online_api / manual_web
    services: Tuple[str, ...]
    cost: CostProfile
    probes: List[Dict[str, Any]] = field(default_factory=list)
    timeout_s: float = 120.0
    priority: int = 50
    net_hosts: Tuple[str, ...] = ()             # 需要联网时校验的端点 host 列表；空=任意在线即可
    notes: str = ""
    enabled: bool = True
    force_state: Optional[str] = None           # 用户手动强制：available / unavailable / None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "services": list(self.services),
            "cost": self.cost.to_dict(),
            "probes": copy.deepcopy(self.probes),
            "timeout_s": float(self.timeout_s),
            "priority": int(self.priority),
            "net_hosts": list(self.net_hosts),
            "notes": self.notes,
            "enabled": bool(self.enabled),
            "force_state": self.force_state,
        }


@dataclass
class ProbeResult:
    """单条探针结果。"""
    type: str
    ok: bool
    detail: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"type": self.type, "ok": bool(self.ok), "detail": self.detail}


@dataclass
class ChainEntry:
    """预算链上的一项（Provider + 得分 + 说明）。"""
    provider: Provider
    score: float
    budget: str
    reason: str = ""

    @property
    def id(self) -> str:
        return self.provider.id

    @property
    def name(self) -> str:
        return self.provider.name

    def to_dict(self) -> Dict[str, Any]:
        c = self.provider.cost
        return {
            "id": self.provider.id,
            "name": self.provider.name,
            "kind": self.provider.kind,
            "score": float(self.score),
            "budget": self.budget,
            "est_latency_s": float(c.est_latency_s),
            "quality": float(c.quality),
            "min_vram_mb": int(c.min_vram_mb),
            "min_ram_mb": int(c.min_ram_mb),
            "cpu": float(c.cpu),
            "needs_network": bool(c.needs_network),
            "batch": bool(c.batch),
            "reason": self.reason,
        }


@dataclass
class RunResult:
    """run_with_fallback 的成功结果。"""
    ok: bool
    service: str
    budget: str
    provider_id: str
    value: Any
    fallback_used: bool
    attempts: List[Dict[str, Any]] = field(default_factory=list)
    total_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "ok": bool(self.ok),
            "service": self.service,
            "budget": self.budget,
            "provider_id": self.provider_id,
            "fallback_used": bool(self.fallback_used),
            "attempts": copy.deepcopy(self.attempts),
            "total_ms": int(self.total_ms),
        }


@dataclass
class HardwareProfile:
    """真实硬件画像（只读探测得到）。"""
    cpu_logical: int = 1
    cpu_name: str = ""
    ram_total_mb: int = 0
    ram_avail_mb: int = 0
    has_nvidia: bool = False
    gpu_count: int = 0
    gpu_name: str = ""
    vram_total_mb: int = 0
    vram_used_mb: int = 0
    vram_free_mb: int = 0
    source: str = ""             # "nvidia-smi" / "mock" / ""
    error: str = ""
    probed_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "cpu_logical": int(self.cpu_logical),
            "cpu_name": self.cpu_name,
            "ram_total_mb": int(self.ram_total_mb),
            "ram_avail_mb": int(self.ram_avail_mb),
            "has_nvidia": bool(self.has_nvidia),
            "gpu_count": int(self.gpu_count),
            "gpu_name": self.gpu_name,
            "vram_total_mb": int(self.vram_total_mb),
            "vram_used_mb": int(self.vram_used_mb),
            "vram_free_mb": int(self.vram_free_mb),
            "vram_pressure_pct": (round(100.0 * self.vram_used_mb / self.vram_total_mb, 1)
                                  if self.vram_total_mb > 0 else 0.0),
            "source": self.source,
            "error": self.error,
            "probed_at": float(self.probed_at),
        }


@dataclass
class NetworkProfile:
    """网络画像（短超时探测结果）。"""
    enabled: bool = True
    online: Optional[bool] = None      # True / False / None(探测关闭或未知)
    endpoints: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    timeout_s: float = 1.0
    forced_offline: bool = False
    rtt_min_ms: Optional[int] = None
    source: str = "probe"
    checked_at: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "enabled": bool(self.enabled),
            "online": self.online,
            "forced_offline": bool(self.forced_offline),
            "timeout_s": float(self.timeout_s),
            "rtt_min_ms": self.rtt_min_ms,
            "source": self.source,
            "checked_at": float(self.checked_at),
            "endpoints": {
                str(h): {
                    "reachable": bool(v.get("reachable")),
                    "rtt_ms": v.get("rtt_ms"),
                    "error": v.get("error"),
                }
                for h, v in (self.endpoints or {}).items()
            },
        }


# ---------------------------------------------------------------------------
# 4. 真实硬件探测（只读、单次 nvidia-smi、不重试、不启动任何推理）
# ---------------------------------------------------------------------------

CREATE_NO_WINDOW = 0x08000000


def _win_memory_info() -> Tuple[int, int]:
    """返回 (物理内存总量MB, 可用物理内存MB)；失败返回 (0, 0)。"""
    if os.name == "nt":
        try:
            class _MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_ulong),
                    ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong),
                    ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong),
                    ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong),
                    ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
                ]
            st = _MEMORYSTATUSEX()
            st.dwLength = ctypes.sizeof(_MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                mb = 1024 * 1024
                return int(st.ullTotalPhys // mb), int(st.ullAvailPhys // mb)
        except Exception:
            pass
    # POSIX 兜底（读取 /proc/meminfo，只读）
    try:
        total_kb = avail_kb = 0
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_kb = int(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = int(line.split()[1])
        if total_kb:
            return total_kb // 1024, max(0, avail_kb // 1024)
    except Exception:
        pass
    return 0, 0


def _read_cpu_name() -> str:
    """读取 CPU 型号名（Windows 注册表，只读、零子进程），失败返回空串。"""
    if os.name != "nt":
        return ""
    try:
        import winreg  # type: ignore
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
            val, _ = winreg.QueryValueEx(k, "ProcessorNameString")
            return str(val).strip()
    except Exception:
        return ""


def _find_nvidia_smi(override_path: str = "") -> str:
    for cand in (override_path, shutil.which("nvidia-smi") or "",
                 r"C:\Windows\System32\nvidia-smi.exe",
                 r"C:\Program Files\NVIDIA Corporation\NVSMI\nvidia-smi.exe"):
        if cand and os.path.isfile(cand):
            return cand
    return ""


def parse_nvidia_smi_csv(text: str) -> Dict[str, Any]:
    """解析 `nvidia-smi --query-gpu=name,memory.total,memory.used,memory.free --format=csv,noheader,nounits` 输出。"""
    out: Dict[str, Any] = {
        "gpu_count": 0, "gpu_name": "", "vram_total_mb": 0,
        "vram_used_mb": 0, "vram_free_mb": 0, "has_nvidia": False, "error": "",
    }
    names: List[str] = []
    total = used = free = 0
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(",")]
        if len(parts) < 4:
            continue
        try:
            t = int(float(parts[1] or 0))
            u = int(float(parts[2] or 0))
            f = int(float(parts[3] or 0))
        except (ValueError, TypeError):
            continue
        names.append(parts[0])
        total += max(0, t)
        used += max(0, u)
        free += max(0, f)
    if names:
        out["gpu_count"] = len(names)
        out["gpu_name"] = names[0] if len(names) == 1 else " + ".join(names)
        out["vram_total_mb"] = total
        out["vram_used_mb"] = used
        out["vram_free_mb"] = max(0, min(free, total if total > 0 else free))
        out["has_nvidia"] = total > 0
    else:
        out["error"] = "nvidia-smi 输出无法解析或无 GPU"
    return out


def detect_hardware(command_timeout_s: float = 3.0, nvidia_smi_path: str = "") -> HardwareProfile:
    """真实硬件探测：CPU 逻辑核数、物理/可用内存、GPU 型号与显存。

    nvidia-smi 只读调用一次，失败/超时/缺失都不重试，仅记录到 error 字段。
    """
    hw = HardwareProfile(
        cpu_logical=int(os.cpu_count() or 1),
        cpu_name=_read_cpu_name(),
        probed_at=time.time(),
    )
    hw.ram_total_mb, hw.ram_avail_mb = _win_memory_info()
    exe = _find_nvidia_smi(nvidia_smi_path)
    if not exe:
        hw.error = "nvidia-smi not found"
    else:
        try:
            timeout_s = max(1.0, float(command_timeout_s or 3.0))
            kwargs: Dict[str, Any] = {
                "capture_output": True, "text": True, "encoding": "utf-8",
                "errors": "replace", "timeout": timeout_s,
            }
            if os.name == "nt":
                kwargs["creationflags"] = CREATE_NO_WINDOW
            r = subprocess.run(
                [exe, "--query-gpu=name,memory.total,memory.used,memory.free",
                 "--format=csv,noheader,nounits"],
                **kwargs,
            )
            if int(r.returncode) == 0:
                parsed = parse_nvidia_smi_csv(r.stdout or "")
                hw.has_nvidia = bool(parsed["has_nvidia"])
                hw.gpu_count = int(parsed["gpu_count"])
                hw.gpu_name = parsed["gpu_name"]
                hw.vram_total_mb = int(parsed["vram_total_mb"])
                hw.vram_used_mb = int(parsed["vram_used_mb"])
                hw.vram_free_mb = int(parsed["vram_free_mb"])
                hw.source = "nvidia-smi"
                hw.error = parsed["error"]
            else:
                hw.error = f"nvidia-smi 返回码 {r.returncode}"
        except subprocess.TimeoutExpired:
            hw.error = "nvidia-smi 超时"
        except Exception as e:  # 绝不因探测失败抛异常
            hw.error = f"nvidia-smi 调用失败: {e.__class__.__name__}: {e}"
    # 显存字段一致性兜底
    if hw.vram_total_mb > 0:
        if hw.vram_used_mb <= 0 and hw.vram_free_mb > 0:
            hw.vram_used_mb = max(0, hw.vram_total_mb - hw.vram_free_mb)
        if hw.vram_free_mb <= 0 and hw.vram_used_mb > 0:
            hw.vram_free_mb = max(0, hw.vram_total_mb - hw.vram_used_mb)
        hw.vram_free_mb = max(0, min(hw.vram_free_mb, hw.vram_total_mb))
        hw.vram_used_mb = max(0, min(hw.vram_used_mb, hw.vram_total_mb))
        hw.has_nvidia = True
        if not hw.gpu_count:
            hw.gpu_count = 1
    return hw


def normalize_hardware(raw: Any, now: Optional[float] = None) -> HardwareProfile:
    """把 mock/外部 dict 归一化成 HardwareProfile（测试注入用，宽容别名）。"""
    now = time.time() if now is None else float(now)
    if isinstance(raw, HardwareProfile):
        hw = copy.copy(raw)
    elif isinstance(raw, dict):
        d = raw

        def pick(*keys: Any, default: Any = 0) -> Any:
            for k in keys:
                if k in d and d[k] is not None:
                    return d[k]
            return default

        hw = HardwareProfile(
            cpu_logical=int(pick("cpu_logical", "cpu_cores", "cores", "cpu", default=1) or 1),
            cpu_name=str(pick("cpu_name", default="")),
            ram_total_mb=int(pick("ram_total_mb", "ram_mb", "ram_total", "total_ram_mb", default=0) or 0),
            ram_avail_mb=int(pick("ram_avail_mb", "ram_available_mb", "avail_ram_mb", default=0) or 0),
            gpu_name=str(pick("gpu_name", "gpu", default="") or ""),
            vram_total_mb=int(pick("vram_total_mb", "vram_total", "total_vram_mb", default=0) or 0),
            vram_used_mb=int(pick("vram_used_mb", "vram_used", "used_vram_mb", default=0) or 0),
            vram_free_mb=int(pick("vram_free_mb", "vram_free", "free_vram_mb", default=0) or 0),
            source=str(pick("source", default="mock")),
            error=str(pick("error", default="")),
            probed_at=float(pick("probed_at", default=now)),
        )
        if "has_nvidia" in d and d["has_nvidia"] is not None:
            hw.has_nvidia = bool(d["has_nvidia"])
        else:
            hw.has_nvidia = bool(hw.vram_total_mb > 0 or hw.vram_free_mb > 0 or "nvidia" in hw.gpu_name.lower())
        hw.gpu_count = int(pick("gpu_count", default=1 if hw.has_nvidia else 0) or 0)
    else:
        raise TypeError(f"无法归一化硬件画像: {type(raw)!r}")
    if hw.vram_total_mb <= 0 and (hw.vram_used_mb or hw.vram_free_mb):
        hw.vram_total_mb = hw.vram_used_mb + hw.vram_free_mb
    if hw.vram_total_mb > 0:
        if hw.vram_free_mb <= 0 and "vram_free_mb" not in (raw if isinstance(raw, dict) else {}):
            hw.vram_free_mb = max(0, hw.vram_total_mb - hw.vram_used_mb)
        if hw.vram_used_mb <= 0 and "vram_used_mb" not in (raw if isinstance(raw, dict) else {}):
            hw.vram_used_mb = max(0, hw.vram_total_mb - hw.vram_free_mb)
        hw.vram_free_mb = max(0, min(hw.vram_free_mb, hw.vram_total_mb))
        hw.vram_used_mb = max(0, min(hw.vram_used_mb, hw.vram_total_mb))
        hw.has_nvidia = True
        if not hw.gpu_count:
            hw.gpu_count = 1
    if hw.ram_total_mb <= 0 and hw.ram_avail_mb > 0:
        hw.ram_total_mb = hw.ram_avail_mb
    return hw


# ---------------------------------------------------------------------------
# 5. 网络探测（短超时 <=2s、并发、失败不算异常、可关闭、结果缓存 5 分钟）
# ---------------------------------------------------------------------------

def probe_tcp_endpoint(host: str, port: int = 443, timeout_s: float = 1.0) -> Tuple[bool, Optional[int], Optional[str]]:
    """TCP 可达性探测（不发送业务数据）。返回 (reachable, rtt_ms, error)。"""
    t0 = time.monotonic()
    try:
        with socket.create_connection((host, int(port)), timeout=max(0.05, float(timeout_s))):
            rtt = int((time.monotonic() - t0) * 1000)
            return True, rtt, None
    except Exception as e:  # 离线/超时/DNS失败都只是“不可达”
        return False, None, f"{e.__class__.__name__}: {e}"[:200]


def normalize_network(raw: Any, now: Optional[float] = None) -> NetworkProfile:
    """把 mock/bool/dict 归一化成 NetworkProfile。"""
    now = time.time() if now is None else float(now)
    if isinstance(raw, NetworkProfile):
        prof = copy.deepcopy(raw)
        if not prof.checked_at:
            prof.checked_at = now
        return prof
    if isinstance(raw, bool):
        return NetworkProfile(enabled=True, online=raw, endpoints={}, source="mock", checked_at=now)
    if isinstance(raw, dict):
        eps_raw = raw.get("endpoints") or {}
        endpoints: Dict[str, Dict[str, Any]] = {}
        for host, val in eps_raw.items():
            if isinstance(val, dict):
                endpoints[str(host)] = {
                    "reachable": bool(val.get("reachable")),
                    "rtt_ms": val.get("rtt_ms"),
                    "error": val.get("error"),
                }
            else:
                endpoints[str(host)] = {"reachable": bool(val), "rtt_ms": None, "error": None}
        if "online" in raw:
            online = raw.get("online")
            online = None if online is None else bool(online)
        elif endpoints:
            online = any(v["reachable"] for v in endpoints.values())
        else:
            online = None
        rtt_vals = [v["rtt_ms"] for v in endpoints.values() if isinstance(v.get("rtt_ms"), (int, float))]
        return NetworkProfile(
            enabled=bool(raw.get("enabled", True)),
            online=online,
            endpoints=endpoints,
            timeout_s=float(raw.get("timeout_s", 1.0) or 1.0),
            forced_offline=bool(raw.get("forced_offline", False)),
            rtt_min_ms=min(rtt_vals) if rtt_vals else raw.get("rtt_min_ms"),
            source=str(raw.get("source", "mock")),
            checked_at=float(raw.get("checked_at", now) or now),
        )
    if raw is None:
        return NetworkProfile(enabled=True, online=None, endpoints={}, source="unknown", checked_at=now)
    raise TypeError(f"无法归一化网络画像: {type(raw)!r}")


def detect_network(
    endpoints: Optional[Sequence[Dict[str, Any]]] = None,
    timeout_s: float = 1.0,
    enabled: bool = True,
    force_offline: bool = False,
    probe_fn: Optional[Callable[[str, int, float], Any]] = None,
) -> NetworkProfile:
    """探测常见在线 AI 端点可达性。

    - timeout_s 被钳制在 [0.05, 2.0] 秒；所有端点并发探测，整体等待上限 timeout_s + 0.4s。
    - enabled=False 且未强制离线：直接返回 online=None（未知，不探测）。
    - 任何异常都被吞掉，仅体现为 reachable=False，绝不向上抛。
    - 本函数不做缓存；缓存由 Gateway._ensure_net 按 cache_ttl_s（默认 300s）负责。
    """
    timeout_s = max(0.05, min(NET_MAX_TIMEOUT_S, float(timeout_s or 1.0)))
    now = time.time()
    if force_offline:
        return NetworkProfile(enabled=bool(enabled), online=False, endpoints={}, timeout_s=timeout_s,
                              forced_offline=True, source="forced_offline", checked_at=now)
    if not enabled:
        return NetworkProfile(enabled=False, online=None, endpoints={}, timeout_s=timeout_s,
                              source="disabled", checked_at=now)
    eps = list(endpoints) if endpoints else copy.deepcopy(DEFAULT_NET_ENDPOINTS)
    results: Dict[str, Dict[str, Any]] = {}
    lock = threading.Lock()
    threads: List[threading.Thread] = []

    def _worker(host: str, port: int) -> None:
        try:
            if probe_fn is not None:
                res = probe_fn(host, port, timeout_s)
                if isinstance(res, dict):
                    item = {"reachable": bool(res.get("reachable")), "rtt_ms": res.get("rtt_ms"),
                            "error": res.get("error")}
                elif isinstance(res, (tuple, list)):
                    ok = bool(res[0]) if len(res) > 0 else False
                    rtt = res[1] if len(res) > 1 else None
                    err = res[2] if len(res) > 2 else None
                    item = {"reachable": ok, "rtt_ms": rtt, "error": err}
                else:
                    item = {"reachable": bool(res), "rtt_ms": None, "error": None}
            else:
                ok, rtt, err = probe_tcp_endpoint(host, port, timeout_s)
                item = {"reachable": ok, "rtt_ms": rtt, "error": err}
        except Exception as e:
            item = {"reachable": False, "rtt_ms": None, "error": f"probe error: {e}"[:200]}
        with lock:
            results[host] = item

    for ep in eps:
        host = str(ep.get("host") or "").strip()
        if not host:
            continue
        port = int(ep.get("port") or 443)
        th = threading.Thread(target=_worker, args=(host, port), daemon=True, name=f"gw-net-{host}")
        threads.append(th)
        th.start()
    deadline = time.monotonic() + timeout_s + 0.4
    for th in threads:
        remain = deadline - time.monotonic()
        if remain > 0:
            th.join(remain)
    with lock:
        snapshot = dict(results)
    for ep in eps:
        host = str(ep.get("host") or "").strip()
        if host and host not in snapshot:
            snapshot[host] = {"reachable": False, "rtt_ms": None, "error": "timeout(deadline)"}
    online = any(v.get("reachable") for v in snapshot.values())
    rtts = [v["rtt_ms"] for v in snapshot.values() if isinstance(v.get("rtt_ms"), (int, float))]
    return NetworkProfile(
        enabled=True, online=online, endpoints=snapshot, timeout_s=timeout_s,
        forced_offline=False, rtt_min_ms=min(rtts) if rtts else None,
        source="probe", checked_at=now,
    )


# ---------------------------------------------------------------------------
# 6. 配置加载（默认 < JSON 文件 < 环境变量 < 显式覆盖）
# ---------------------------------------------------------------------------

def deep_merge(base: Any, override: Any) -> Any:
    """递归合并 dict；非 dict 值直接覆盖。返回新对象（不修改入参）。"""
    if isinstance(base, dict) and isinstance(override, dict):
        out = copy.deepcopy(base)
        for k, v in override.items():
            if isinstance(v, dict) and isinstance(out.get(k), dict):
                out[k] = deep_merge(out[k], v)
            else:
                out[k] = copy.deepcopy(v)
        return out
    return copy.deepcopy(override)


def merge_config(base: Dict[str, Any], override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """合并配置到默认配置之上。"""
    merged = deep_merge(DEFAULT_CONFIG, override or {})
    return merged


def _truthy(v: Any) -> bool:
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


def _default_config_path() -> str:
    """模块同目录下的 gateway_config.json（存在才加载）。"""
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), "gateway_config.json")


def _apply_env(cfg: Dict[str, Any], env: Dict[str, str], info: Dict[str, Any]) -> Dict[str, Any]:
    """把环境变量应用到配置（API Key、预算覆盖、离线/关闭网络探测等）。"""
    applied: List[str] = info.setdefault("env_applied", [])
    key_sources: Dict[str, str] = info.setdefault("key_sources", {})
    meta = cfg.get("_meta") or {}

    b = str(env.get("AI_GW_BUDGET") or "").strip().lower()
    if b in ("auto", "eco", "balanced", "quality"):
        cfg["budget_override"] = None if b == "auto" else b
        applied.append("AI_GW_BUDGET")

    if _truthy(env.get("AI_GW_OFFLINE")):
        cfg.setdefault("network_probe", {})["force_offline"] = True
        applied.append("AI_GW_OFFLINE")
    if _truthy(env.get("AI_GW_NO_NET_PROBE")):
        cfg.setdefault("network_probe", {})["enabled"] = False
        applied.append("AI_GW_NO_NET_PROBE")
    nt = str(env.get("AI_GW_NET_TIMEOUT") or "").strip()
    if nt:
        try:
            cfg.setdefault("network_probe", {})["timeout_s"] = max(0.05, min(NET_MAX_TIMEOUT_S, float(nt)))
            applied.append("AI_GW_NET_TIMEOUT")
        except ValueError:
            pass
    pr = str(env.get("AI_GW_PROJECT_ROOT") or "").strip()
    if pr:
        cfg["project_root"] = pr
        applied.append("AI_GW_PROJECT_ROOT")

    api_keys = cfg.setdefault("api_keys", {})
    for key_name, env_names in API_KEY_ENV.items():
        file_has = bool(str(api_keys.get(key_name) or "").strip())
        chosen = ""
        for n in env_names:
            v = env.get(n)
            if v and str(v).strip():
                chosen = n
                api_keys[key_name] = str(v).strip()
                break
        if chosen:
            key_sources[key_name] = f"env:{chosen}"
            applied.append(chosen)
        elif file_has:
            key_sources[key_name] = "config"
        else:
            key_sources[key_name] = "none"
    cfg["_meta"] = meta
    return cfg


def load_config(path: Optional[str] = None, env: Optional[Dict[str, str]] = None,
                overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """加载配置：默认值 <- JSON 文件 <- 环境变量 <- 显式 overrides。

    path=None 时依次尝试：环境变量 AI_GW_CONFIG、模块同目录 gateway_config.json；
    path="" 表示不读文件。缺文件/坏 JSON 都不抛异常，记录在 _meta 中。
    注意：_meta 只记录 Key 的来源（env:变量名 / config / none），不记录 Key 值。
    """
    env = os.environ if env is None else env
    info: Dict[str, Any] = {"config_path": None, "file_loaded": False, "config_error": "",
                            "env_applied": [], "key_sources": {}}
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    if path is None:
        path = env.get("AI_GW_CONFIG") or _default_config_path()
    if path:
        info["config_path"] = path
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    data.pop("_meta", None)
                    cfg = deep_merge(cfg, data)
                    info["file_loaded"] = True
            except Exception as e:
                info["config_error"] = f"{e.__class__.__name__}: {e}"[:200]
    cfg = _apply_env(cfg, env, info)
    if overrides:
        cfg = deep_merge(cfg, overrides)
    cfg["_meta"] = info
    return cfg


def save_config(config: Dict[str, Any], path: Optional[str] = None) -> str:
    """把配置写入 JSON 文件（去掉 _meta）。返回写入路径。用于保存用户手动覆盖。"""
    target = path or _default_config_path()
    data = {k: v for k, v in (config or {}).items() if not str(k).startswith("_")}
    parent = os.path.dirname(os.path.abspath(target))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    return target


# ---------------------------------------------------------------------------
# 7. 探针求值（文件 / 目录 / 端口 / python 包 / API Key）
# ---------------------------------------------------------------------------

def _port_open(host: str, port: int, timeout_s: float = 0.3) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=max(0.05, min(2.0, float(timeout_s)))):
            return True
    except Exception:
        return False


def evaluate_probe_spec(spec: Dict[str, Any], cfg: Dict[str, Any]) -> ProbeResult:
    """执行单条探针定义，返回 ProbeResult（不抛异常，API Key 不落明文）。"""
    try:
        t = str((spec or {}).get("type") or "")
        if t == "file":
            path = str(spec.get("path") or "")
            ok = bool(path) and os.path.isfile(path)
            return ProbeResult(t, ok, ("模型/资源文件存在: " if ok else "文件不存在: ") + path)
        if t == "dir":
            path = str(spec.get("path") or "")
            ok = bool(path) and os.path.isdir(path)
            return ProbeResult(t, ok, ("模型目录存在: " if ok else "目录不存在: ") + path)
        if t == "port":
            host = str(spec.get("host") or "127.0.0.1")
            port = int(spec.get("port") or 0)
            tmo = float(spec.get("timeout_s") or 0.3)
            ok = port > 0 and _port_open(host, port, tmo)
            return ProbeResult(t, ok, ("端口监听中: " if ok else "端口未监听: ") + f"{host}:{port}")
        if t == "module":
            name = str(spec.get("name") or "")
            ok = False
            if name:
                try:
                    ok = importlib.util.find_spec(name) is not None
                except Exception:
                    ok = False
            return ProbeResult(t, ok, ("python 包可导入: " if ok else "python 包不可导入: ") + name)
        if t == "api_key":
            key_name = str(spec.get("key") or "")
            val = str(((cfg.get("api_keys") or {}).get(key_name)) or "").strip()
            ok = bool(val)
            env_names = "/".join(API_KEY_ENV.get(key_name, ()))
            if ok:
                src = ((cfg.get("_meta") or {}).get("key_sources") or {}).get(key_name, "")
                return ProbeResult(t, True, f"API Key 已配置（{key_name}{'，来源 ' + src if src else ''}）")
            return ProbeResult(t, False, f"API Key 未配置（{key_name}；可设环境变量 {env_names or '-'} 或写入配置 api_keys）")
        if t == "always":
            return ProbeResult(t, bool(spec.get("ok", True)), str(spec.get("detail") or "恒真探针"))
        return ProbeResult(t or "unknown", False, "未知探针类型")
    except Exception as e:
        return ProbeResult(str((spec or {}).get("type") or "unknown"), False, f"探针异常: {e.__class__.__name__}: {e}")


def evaluate_provider(provider: Provider, cfg: Dict[str, Any],
                      force_state: Optional[str] = None) -> Tuple[bool, List[ProbeResult]]:
    """求值一个 Provider 的全部探针。force_state 为 available/unavailable 时直接强制结果。"""
    if force_state == "available":
        return True, [ProbeResult("manual_override", True, "配置/用户强制标记为可用")]
    if force_state == "unavailable":
        return False, [ProbeResult("manual_override", False, "配置/用户强制标记为不可用")]
    results = [evaluate_probe_spec(spec, cfg) for spec in (provider.probes or [])]
    available = all(r.ok for r in results)  # 无探针 => 恒可用（仅受网络/资源约束）
    return available, results


# ---------------------------------------------------------------------------
# 8. 默认 Provider 注册表（服务 -> 多 Provider，含本地/在线/规则/手动冗余）
# ---------------------------------------------------------------------------

def _tpl(path_value: str, project_root: str) -> str:
    v = str(path_value or "")
    if "{project_root}" in v:
        root = (project_root or "").replace("\\", "/").rstrip("/")
        if root:
            return v.replace("{project_root}", root)
        return v.replace("{project_root}/", "").replace("{project_root}", ".")
    return v


def _paths(cfg: Dict[str, Any]) -> Dict[str, str]:
    root = str(cfg.get("project_root") or DEFAULT_PROJECT_ROOT)
    amr = str(cfg.get("asr_models_root") or DEFAULT_CONFIG.get("asr_models_root") or "").replace("\\", "/").rstrip("/")
    raw = cfg.get("paths") or {}
    defaults = DEFAULT_CONFIG["paths"]
    out: Dict[str, str] = {}
    for k, dv in defaults.items():
        v = _tpl(raw.get(k, dv), root)
        if "{asr_models_root}" in v:
            v = v.replace("{asr_models_root}", amr or ".")
        out[k] = v
    return out


def _llm_probes(cfg: Dict[str, Any], which: str) -> List[Dict[str, Any]]:
    llm = cfg.get("local_llm") or {}
    host = str(llm.get("host") or "127.0.0.1")
    default_port = int(llm.get("big_port" if which == "big" else "small_port") or (8080 if which == "big" else 8081))
    probes: List[Dict[str, Any]] = []
    model_path = str(llm.get(f"{which}_model_path") or "").strip()
    if model_path:
        probes.append({"type": "file", "path": model_path})
    probes.append({"type": "port", "host": host, "port": default_port, "timeout_s": 0.3})
    return probes


def _mk(pid: str, name: str, kind: str, services: Sequence[str], probes: Sequence[Dict[str, Any]] = (), *,
        min_vram_mb: int = 0, min_ram_mb: int = 0, cpu: float = 0.3, est_latency_s: float = 5.0,
        needs_network: bool = False, quality: float = 50.0, batch: bool = False,
        timeout_s: float = 120.0, priority: int = 50, net_hosts: Sequence[str] = (),
        notes: str = "") -> Provider:
    return Provider(
        id=pid, name=name, kind=kind, services=tuple(services),
        cost=CostProfile(min_vram_mb=min_vram_mb, min_ram_mb=min_ram_mb, cpu=cpu,
                         est_latency_s=est_latency_s, needs_network=needs_network,
                         quality=quality, batch=batch),
        probes=list(probes), timeout_s=float(timeout_s), priority=int(priority),
        net_hosts=tuple(net_hosts), notes=notes,
    )


def build_providers(cfg: Dict[str, Any]) -> List[Provider]:
    """根据配置构造全部默认 Provider，并应用用户手动覆盖（enabled/priority/timeout/force_state）。"""
    p = _paths(cfg)
    providers: List[Provider] = [
        # ---------------- LYRIC_TEXT 多源歌词文本搜索 ----------------
        _mk("lyric-local-cache", "本地多源歌词缓存检索", "local_rule", ["LYRIC_TEXT"],
            [{"type": "dir", "path": p["lyrics_dir"]}],
            min_ram_mb=256, cpu=0.2, est_latency_s=0.5, quality=64, batch=True, timeout_s=20, priority=60,
            notes="离线可用，检索本地 lyrics 缓存与已有 LRC/ASR 结果"),
        _mk("lyric-online-multi", "在线多源歌词搜索（免 Key）", "online_api", ["LYRIC_TEXT"], [],
            cpu=0.0, est_latency_s=4.0, needs_network=True, quality=78, batch=True, timeout_s=20, priority=55,
            net_hosts=["music.163.com"], notes="公共歌词源在线检索，需联网、无需 Key"),
        _mk("lyric-online-llm-sf", "在线 LLM 搜词/改词（SiliconFlow）", "online_api", ["LYRIC_TEXT"],
            [{"type": "api_key", "key": "siliconflow"}],
            cpu=0.0, est_latency_s=10.0, needs_network=True, quality=88, batch=True, timeout_s=45, priority=50,
            net_hosts=["api.siliconflow.cn"], notes="LLM 生成检索词/纠错改词，需 Key 与联网"),
        _mk("lyric-manual-web", "手动网页搜词", "manual_web", ["LYRIC_TEXT"], [],
            cpu=0.0, est_latency_s=60.0, needs_network=True, quality=55, batch=False, timeout_s=300, priority=10,
            notes="人工到网页搜索粘贴，需联网"),

        # ---------------- ASR 语音识别 ----------------
        _mk("asr-local-turbo-gpu", "本地 Whisper large-v3-turbo（GPU）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_turbo"]}, {"type": "module", "name": "faster_whisper"}],
            min_vram_mb=3200, min_ram_mb=4096, cpu=0.5, est_latency_s=8.0, quality=92, batch=True,
            timeout_s=300, priority=70, notes="质量最高，需约 3.2GB 空闲显存"),
        _mk("asr-local-small-gpu", "本地 Whisper small（GPU）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_small"]}, {"type": "module", "name": "faster_whisper"}],
            min_vram_mb=1200, min_ram_mb=2048, cpu=0.5, est_latency_s=4.0, quality=82, batch=True,
            timeout_s=180, priority=65, notes="轻量 GPU 模型，约 1.2GB 显存"),
        _mk("asr-local-small-cpu", "本地 Whisper small（CPU）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_small"]}, {"type": "module", "name": "faster_whisper"}],
            min_vram_mb=0, min_ram_mb=1500, cpu=0.9, est_latency_s=35.0, quality=80, batch=True,
            timeout_s=300, priority=40, notes="省电/无显存档主力，纯 CPU 较慢"),
        # ---- W44 ASR 换模实测结论接入（work/asr_bench/REPORT.md：8首 mix + 7首 voc）----
        _mk("asr-local-cohere-nano", "本地 Cohere Transcribe 2.0 Nano int8（CPU）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_cohere_nano"]}],
            min_vram_mb=0, min_ram_mb=1536, cpu=0.5, est_latency_s=5.0, quality=92, batch=True,
            timeout_s=120, priority=78,
            notes="W44 实测跨机低配默认：文本CER 0.463全场最低、RTF 0.030、峰值1.38GB、14语；无真实词级时间戳(块内均分 MAE~2.5s)"),
        _mk("asr-local-sensevoice-small", "本地 SenseVoice-Small int8（CPU 极速）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_sensevoice"]}],
            min_vram_mb=0, min_ram_mb=640, cpu=0.5, est_latency_s=3.4, quality=60, batch=True,
            timeout_s=120, priority=50,
            notes="W44 实测最快最小：RTF 0.020、峰值445MB、中英日韩粤；无西语(空输出)、整曲需分块、CER 0.839 偏高"),
        _mk("asr-local-funasr-nano", "本地 Fun-ASR-Nano int8（CPU 中文主力）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_funasr"]}],
            min_vram_mb=0, min_ram_mb=3584, cpu=0.7, est_latency_s=14.6, quality=84, batch=True,
            timeout_s=180, priority=72,
            notes="W44 实测中文最强：中文CER 0.582、分离人声端到端 76.7%(去DADA 96.9%)、峰值3.1GB；时间戳伪均分(MAE偏大)"),
        _mk("asr-local-firered-ctc", "本地 FireRedASR2-CTC int8（CPU 高精度时间戳）", "local_model", ["ASR"],
            [{"type": "dir", "path": p["asr_firered"]}],
            min_vram_mb=0, min_ram_mb=16384, cpu=0.8, est_latency_s=40.4, quality=90, batch=True,
            timeout_s=240, priority=60,
            notes="W44 实测：CTC真实token时间戳(MAE 274-399ms 全场最低)、仅zh/en、需≥32GB内存(峰值RSS 16.6GB)、整体准确率最低(33.6%)"),
        _mk("asr-online-bcut", "必剪云端 ASR（免 Key）", "online_api", ["ASR"], [],
            cpu=0.0, est_latency_s=20.0, needs_network=True, quality=78, batch=False, timeout_s=120, priority=45,
            net_hosts=["member.bilibili.com"], notes="在线转写，无需 Key，需联网"),
        _mk("asr-manual-sub", "手动上传字幕/逐字稿", "manual_web", ["ASR"], [],
            cpu=0.0, est_latency_s=120.0, needs_network=True, quality=58, batch=False, timeout_s=300, priority=5,
            notes="人工提供字幕文件，需联网"),

        # ---------------- PHON_ALIGN 读音对齐打轴 ----------------
        _mk("align-local-rule", "本地拼音/词典规则对齐", "local_rule", ["PHON_ALIGN"],
            [{"type": "file", "path": p["cmudict"]}],
            min_ram_mb=256, cpu=0.3, est_latency_s=1.5, quality=62, batch=True, timeout_s=30, priority=60,
            notes="cmudict/拼音规则 + ASR 粗时间打轴，离线可用"),
        _mk("align-local-model-gpu", "本地声学强制对齐模型（GPU）", "local_model", ["PHON_ALIGN"],
            [{"type": "dir", "path": p["asr_turbo"]}, {"type": "module", "name": "faster_whisper"}],
            min_vram_mb=2200, min_ram_mb=3072, cpu=0.5, est_latency_s=5.0, quality=86, batch=True,
            timeout_s=120, priority=65, notes="词级时间戳强制对齐，需约 2.2GB 显存"),
        _mk("align-online-llm-sf", "在线 LLM 辅助断句纠错对齐", "online_api", ["PHON_ALIGN"],
            [{"type": "api_key", "key": "siliconflow"}],
            cpu=0.0, est_latency_s=8.0, needs_network=True, quality=80, batch=False, timeout_s=45, priority=40,
            net_hosts=["api.siliconflow.cn"], notes="LLM 辅助断句/纠错，需 Key 与联网"),

        # ---------------- LLM_SELECT / LLM_CHAT 共用本地 + 在线 ----------------
        _mk("llm-local-qwen-big", "本地 Qwen 大模型（llama-server 主服务）", "local_model",
            ["LLM_SELECT", "LLM_CHAT"], _llm_probes(cfg, "big"),
            min_vram_mb=12000, min_ram_mb=8192, cpu=0.3, est_latency_s=25.0, quality=92, batch=False,
            timeout_s=180, priority=80,
            notes="显存大户：主服务占用 ~15.6GB 只剩 <1GB 时会被显存闸门自动排除"),
        _mk("llm-local-qwen-small", "本地 Qwen 小模型（轻量）", "local_model",
            ["LLM_SELECT", "LLM_CHAT"], _llm_probes(cfg, "small"),
            min_vram_mb=3500, min_ram_mb=4096, cpu=0.4, est_latency_s=8.0, quality=76, batch=False,
            timeout_s=120, priority=70, notes="显存不足时的本地降级档，约 3.5GB 显存"),
        _mk("llm-online-siliconflow", "SiliconFlow 在线模型", "online_api", ["LLM_SELECT", "LLM_CHAT"],
            [{"type": "api_key", "key": "siliconflow"}],
            cpu=0.0, est_latency_s=10.0, needs_network=True, quality=88, batch=True, timeout_s=45, priority=60,
            net_hosts=["api.siliconflow.cn"], notes="需 SILICONFLOW_API_KEY/SF_API_KEY 与联网"),
        _mk("llm-online-gemini", "Google Gemini 在线模型", "online_api", ["LLM_SELECT", "LLM_CHAT"],
            [{"type": "api_key", "key": "gemini"}],
            cpu=0.0, est_latency_s=8.0, needs_network=True, quality=87, batch=True, timeout_s=45, priority=55,
            net_hosts=["generativelanguage.googleapis.com"], notes="需 GEMINI_API_KEY 与联网"),
        _mk("llm-online-openrouter", "OpenRouter 在线模型", "online_api", ["LLM_SELECT", "LLM_CHAT"],
            [{"type": "api_key", "key": "openrouter"}],
            cpu=0.0, est_latency_s=14.0, needs_network=True, quality=86, batch=False, timeout_s=60, priority=50,
            net_hosts=["openrouter.ai"], notes="需 OPENROUTER_API_KEY 与联网"),
        _mk("llm-online-groq", "Groq 高速在线推理", "online_api", ["LLM_SELECT", "LLM_CHAT"],
            [{"type": "api_key", "key": "groq"}],
            cpu=0.0, est_latency_s=2.0, needs_network=True, quality=80, batch=True, timeout_s=30, priority=45,
            net_hosts=["api.groq.com"], notes="速度最快，需 GROQ_API_KEY 与联网"),
        _mk("llm-rule-select", "规则关键词/模板选句", "local_rule", ["LLM_SELECT"], [],
            cpu=0.1, est_latency_s=0.2, quality=45, batch=True, timeout_s=10, priority=20,
            notes="离线/无 Key 兜底，纯本地规则"),
        _mk("chat-rule-tpl", "固定模板/关键词离线兜底回复", "local_rule", ["LLM_CHAT"], [],
            cpu=0.05, est_latency_s=0.1, quality=30, batch=False, timeout_s=10, priority=10,
            notes="LLM_CHAT 预留服务的最低可用兜底（无模型无网络时仍可应答固定指令）"),

        # ---------------- STEM_SEP 人声/伴奏分离（消音） ----------------
        _mk("sep-local-pro-gpu", "本地高质分离模型 Pro（GPU）", "local_model", ["STEM_SEP"],
            [{"type": "file", "path": p["sep_pro_model"]}, {"type": "module", "name": "onnxruntime"}],
            min_vram_mb=4500, min_ram_mb=4096, cpu=0.5, est_latency_s=40.0, quality=95, batch=True,
            timeout_s=300, priority=75, notes="高质模型（可选，需单独部署权重），约 4.5GB 显存"),
        _mk("sep-local-onnx-gpu", "本地 UVR ONNX 分离（GPU）", "local_model", ["STEM_SEP"],
            [{"type": "file", "path": p["sep_onnx"]}, {"type": "module", "name": "onnxruntime"}],
            min_vram_mb=1500, min_ram_mb=2048, cpu=0.6, est_latency_s=15.0, quality=88, batch=True,
            timeout_s=180, priority=65, notes="Kim_Vocal_2.onnx + onnxruntime GPU，约 1.5GB 显存"),
        _mk("sep-local-onnx-cpu", "本地 UVR ONNX 分离（CPU）", "local_model", ["STEM_SEP"],
            [{"type": "file", "path": p["sep_onnx"]}, {"type": "module", "name": "onnxruntime"}],
            min_vram_mb=0, min_ram_mb=2048, cpu=1.0, est_latency_s=70.0, quality=82, batch=True,
            timeout_s=300, priority=40, notes="省电档/无显存档，纯 CPU 较慢"),
        _mk("sep-manual-web", "手动上传在线分离网站", "manual_web", ["STEM_SEP"], [],
            cpu=0.0, est_latency_s=90.0, needs_network=True, quality=60, batch=False, timeout_s=300, priority=5,
            notes="人工到在线分离网站处理，需联网"),
    ]
    # 应用用户手动覆盖
    overrides = cfg.get("providers") or {}
    for prov in providers:
        oc = overrides.get(prov.id)
        if not isinstance(oc, dict):
            continue
        if "enabled" in oc:
            prov.enabled = bool(oc["enabled"])
        if "priority" in oc:
            try:
                prov.priority = int(oc["priority"])
            except (TypeError, ValueError):
                pass
        if "timeout_s" in oc:
            try:
                prov.timeout_s = float(oc["timeout_s"])
            except (TypeError, ValueError):
                pass
        if "force_state" in oc:
            fs = oc["force_state"]
            prov.force_state = fs if fs in ("available", "unavailable") else None
        if "notes" in oc and oc["notes"]:
            prov.notes = str(oc["notes"])
    return providers


# ---------------------------------------------------------------------------
# 9. 预算推导 / 显存闸门 / 计分
# ---------------------------------------------------------------------------

def normalize_service(service: str) -> str:
    s = str(service or "").strip().upper()
    if s not in SERVICES:
        raise UnknownServiceError(f"未知服务类型: {service!r}，可选: {', '.join(SERVICES)}")
    return s


def normalize_budget(budget: str) -> str:
    b = str(budget if budget is not None else "auto").strip().lower()
    if b not in _BUDGET_ALIASES:
        raise UnknownBudgetError(f"未知预算档位: {budget!r}，可选: auto / eco / balanced / quality")
    return _BUDGET_ALIASES[b]


def derive_auto_budget(hw: Any, net: Any) -> str:
    """auto 档推导：仅按硬件 + 网络环境（模型可用性在 Gateway 里二次修正）。"""
    hw = hw if isinstance(hw, HardwareProfile) else normalize_hardware(hw)
    net = net if isinstance(net, NetworkProfile) else normalize_network(net)
    cores = int(hw.cpu_logical or 1)
    ram_mb = int(hw.ram_total_mb or 0)
    free_vram = int(hw.vram_free_mb or 0)
    online = bool(net.online) if net.online is not None else False
    weak_cpu = cores < 4
    low_ram = 0 < ram_mb < 8192
    if weak_cpu or low_ram:
        return "eco"
    if free_vram < 1024:
        # 显存几乎被占满：有网走 balanced（在线/CPU 小模型），无网走 eco（纯本地规则/CPU）
        return "balanced" if online else "eco"
    if free_vram >= 6000 and cores >= 8:
        return "quality"
    if free_vram >= 2048 or online:
        return "balanced"
    return "eco"


def vram_cap_mb(budget: str, hw: Any, cfg: Optional[Dict[str, Any]] = None) -> int:
    """当前预算档位允许单个 Provider 占用的最大空闲显存（MB）。"""
    hw = hw if isinstance(hw, HardwareProfile) else normalize_hardware(hw)
    free = max(0, int(hw.vram_free_mb or 0))
    if budget == "eco":
        return min(free, ECO_VRAM_CAP_MB)
    if budget == "balanced":
        return max(0, int(free * BALANCED_VRAM_RATIO) - BALANCED_VRAM_RESERVE_MB)
    reserve = DEFAULT_QUALITY_VRAM_RESERVE_MB
    if cfg:
        try:
            reserve = int((cfg.get("hardware") or {}).get("vram_reserve_mb", DEFAULT_QUALITY_VRAM_RESERVE_MB))
        except (TypeError, ValueError):
            reserve = DEFAULT_QUALITY_VRAM_RESERVE_MB
    return max(0, free - max(0, reserve))


def score_provider(provider: Provider, budget: str, hw: Any) -> float:
    """按预算档位给 Provider 打分（质量/速度/资源惩罚/联网惩罚 + kind 偏好）。"""
    hw = hw if isinstance(hw, HardwareProfile) else normalize_hardware(hw)
    cost = provider.cost
    q = max(0.0, min(1.0, float(cost.quality) / 100.0))
    sp = max(0.0, 1.0 - max(0.0, float(cost.est_latency_s)) / 120.0)
    free_norm = max(1024, int(hw.vram_free_mb or 0))
    vram_ratio = min(1.0, max(0, int(cost.min_vram_mb)) / float(free_norm))
    ram_ratio = min(1.0, max(0, int(cost.min_ram_mb)) / 8192.0)
    cpu = max(0.0, min(1.0, float(cost.cpu)))
    res = 0.55 * vram_ratio + 0.25 * cpu + 0.20 * ram_ratio
    w = BUDGET_WEIGHTS[budget]
    score = w["quality"] * q + w["speed"] * sp - w["resource"] * res
    if cost.needs_network:
        score -= w["network"]
    score += KIND_BIAS[budget].get(provider.kind, 0.0)
    return float(score)


def network_allows(provider: Provider, net: Any) -> Tuple[bool, str]:
    """判断联网约束是否满足：不联网 Provider 恒通过；联网 Provider 校验对应端点。"""
    net = net if isinstance(net, NetworkProfile) else normalize_network(net)
    if not provider.cost.needs_network:
        return True, ""
    if net.online is False:
        return False, "当前离线"
    if provider.net_hosts:
        eps = net.endpoints or {}
        known = [h for h in provider.net_hosts if h in eps]
        if known:
            ok_hosts = [h for h in known if eps[h].get("reachable")]
            if not ok_hosts:
                return False, "端点不可达: " + ",".join(known)
            return True, ""
    # 端点未纳入探测，或探测关闭（online=None，乐观放行）
    return True, ""


def _entry_reason(provider: Provider, cap_mb: int) -> str:
    c = provider.cost
    kind_cn = {"local_model": "本地模型", "local_rule": "本地规则",
               "online_api": "在线API", "manual_web": "手动"}.get(provider.kind, provider.kind)
    net = "需联网" if c.needs_network else "离线可用"
    return (f"{kind_cn}｜质量{c.quality:.0f}｜预估{c.est_latency_s:g}s｜{net}"
            f"｜显存需求{c.min_vram_mb}MB≤上限{cap_mb}MB")


# ---------------------------------------------------------------------------
# 9b. W44 ASR 换模实测结论（数据来自 work/asr_bench/REPORT.md）→ 自动适配 / 分档路由
# ---------------------------------------------------------------------------

ASR_BENCHMARK: Dict[str, Any] = {
    "generated": "2026-12-26",
    "dataset": "8 首真实问题歌曲（原混音 mix）+ 7 首分离人声（voc），CPU 4 线程",
    "models": {
        "faster-whisper-small": {
            "label": "faster-whisper-small（生产基线）", "cer_mix": 0.5525, "rtf": 0.1546, "rss_mb": None,
            "e2e_acc": 0.777, "mae_ms": 695, "langs": "多语种",
            "note": "端到端 acc 77.7% 最高（去 DADA 92.4%）、真实词级时间戳可靠；分离人声后 CER 反升 1.207 且 2 首复读 → 不整体替换",
        },
        "asr-local-cohere-nano": {
            "label": "Cohere Transcribe 2.0 Nano int8", "cer_mix": 0.4634, "rtf": 0.0300, "rss_mb": 1382,
            "e2e_acc": 0.747, "mae_ms": 2503, "langs": "zh/ja/en/es 等14语",
            "note": "文本 CER 最低、跨机低配默认；无真实词级时间戳（块内均分伪时间戳）",
        },
        "asr-local-sensevoice-small": {
            "label": "SenseVoice-Small int8", "cer_mix": 0.8385, "rtf": 0.0204, "rss_mb": 445,
            "e2e_acc": 0.431, "mae_ms": 332, "langs": "zh/yue/en/ja/ko",
            "note": "最快最小；无西语（空输出）；整曲需分块；CER 最高",
        },
        "asr-local-funasr-nano": {
            "label": "Fun-ASR-Nano int8", "cer_mix": 0.7527, "rtf": 0.0870, "rss_mb": 3119,
            "e2e_acc": 0.532, "mae_ms": 5085, "langs": "zh/en/ja",
            "note": "中文 CER 0.582 最好；分离人声 e2e 76.7%（去 DADA 96.9%）；时间戳为伪均分",
        },
        "asr-local-firered-ctc": {
            "label": "FireRedASR2-CTC int8", "cer_mix": 0.8116, "rtf": 0.2407, "rss_mb": 15971,
            "e2e_acc": 0.336, "mae_ms": 324, "langs": "zh/en",
            "note": "CTC 真实 token 时间戳 MAE 324ms 全场最低；仅中文高精度场景；内存峰值 16.6GB",
        },
    },
    "routing_conclusion": {
        "low_spec_default": "asr-local-cohere-nano",
        "zh_primary": "asr-local-funasr-nano",
        "zh_precision_timestamps": "asr-local-firered-ctc",
        "ja_en_es": ["asr-local-cohere-nano", "asr-local-small-cpu"],
        "replace_prod_whisper": False,
        "lang_route_best": "R4 语种路由（中文 FunASR / 其余 Cohere）：mix 77.0%，voc 去 DADA 95.0%，gtplain 去 DADA 100%",
        "dada_boundary": "《DA DA DA》所有模型 e2e 命中 0–1/42，属于信号层边界，任何 ASR 路由都不该单独背锅",
    },
}

#: 语言别名归一化（zh/ja/en/es/unknown）
_ASR_LANG_ALIASES: Dict[str, str] = {
    "zh": "zh", "cn": "zh", "zh-cn": "zh", "zh-hans": "zh", "zh-hant": "zh", "chinese": "zh", "中文": "zh",
    "cmn": "zh", "yue": "zh", "粤语": "zh", "cantonese": "zh",
    "ja": "ja", "jp": "ja", "japanese": "ja", "日语": "ja",
    "en": "en", "eng": "en", "english": "en", "英语": "en",
    "es": "es", "spa": "es", "spanish": "es", "西语": "es", "西班牙语": "es", "pt": "es", "phonk": "es",
}

#: 路由顺序中只保留网关内真实存在的 ASR provider id（不存在/不可用的在 resolve_asr_route 里自动跳过）
_ASR_ALL_IDS: Tuple[str, ...] = (
    "asr-local-cohere-nano", "asr-local-funasr-nano", "asr-local-small-gpu", "asr-local-small-cpu",
    "asr-local-turbo-gpu", "asr-local-sensevoice-small", "asr-local-firered-ctc",
    "asr-online-bcut", "asr-manual-sub",
)


def normalize_asr_lang(lang: Any) -> str:
    """把语种提示归一化为 zh / ja / en / es / unknown。"""
    s = str(lang or "auto").strip().lower()
    if s in ("", "auto", "detect", "unknown", "?", "混合"):
        return "unknown"
    if s in _ASR_LANG_ALIASES:
        return _ASR_LANG_ALIASES[s]
    for k in ("zh", "chinese", "中文"):
        if s.startswith(k):
            return "zh"
    for k in ("ja", "japanese", "日语"):
        if s.startswith(k):
            return "ja"
    for k in ("en", "english", "英语"):
        if s.startswith(k):
            return "en"
    for k in ("es", "spanish", "西语"):
        if s.startswith(k):
            return "es"
    return "unknown"


def recommend_asr_order(lang: Any = "auto", budget: str = "eco", need_timestamps: bool = False,
                        low_spec: bool = False, high_ram: bool = False,
                        ram_mb: int = 0) -> List[str]:
    """按 W44 实测结论给出 ASR provider 偏好顺序（仅为 id 列表；未安装/不可用的会在 resolve 阶段剔除）。

    规则：
      - 跨机低配（low_spec 或 eco 档）→ Cohere Nano 默认（文本 CER 最低、仅 1.4GB 内存）
      - 中文：Fun-ASR-Nano 主力；若需要高精度时间戳且内存充足（≥32GB 或 high_ram）→ FireRedASR2-CTC 优先
      - 日语：Whisper small 或 Cohere（Fun-ASR 对日语出现过复读）
      - 英语/西语：Cohere 优先，Whisper 其次；西语禁用 SenseVoice（空输出）
      - 未知语种：Cohere → Whisper → Fun-ASR（再兜底）
    """
    ln = normalize_asr_lang(lang)
    low = bool(low_spec) or str(budget or "").lower() == "eco"
    order: List[str] = []

    def add(*ids: str) -> None:
        for i in ids:
            if i not in order:
                order.append(i)

    if low:
        add("asr-local-cohere-nano")
        if need_timestamps and ln == "zh" and (high_ram or int(ram_mb or 0) >= 32768):
            add("asr-local-firered-ctc")
        if ln == "zh":
            add("asr-local-funasr-nano")
        add("asr-local-small-cpu", "asr-local-small-gpu")
        if ln != "es":
            add("asr-local-sensevoice-small")
        add("asr-local-turbo-gpu", "asr-online-bcut", "asr-manual-sub")
        return order

    if ln == "zh":
        if need_timestamps and (high_ram or int(ram_mb or 0) >= 32768):
            add("asr-local-firered-ctc")
        add("asr-local-funasr-nano", "asr-local-cohere-nano")
        if need_timestamps:
            add("asr-local-firered-ctc")
        add("asr-local-small-gpu", "asr-local-small-cpu", "asr-local-turbo-gpu", "asr-local-sensevoice-small")
    elif ln == "ja":
        add("asr-local-small-gpu", "asr-local-small-cpu", "asr-local-cohere-nano", "asr-local-turbo-gpu",
            "asr-local-funasr-nano", "asr-local-sensevoice-small")
    elif ln == "en":
        add("asr-local-cohere-nano", "asr-local-small-gpu", "asr-local-small-cpu", "asr-local-turbo-gpu",
            "asr-local-funasr-nano", "asr-local-sensevoice-small")
    elif ln == "es":
        add("asr-local-cohere-nano", "asr-local-small-gpu", "asr-local-small-cpu", "asr-local-turbo-gpu")
        # 西语禁用 SenseVoice（实测空输出）与 FunASR（英文复读幻觉）
    else:  # unknown
        add("asr-local-cohere-nano", "asr-local-small-gpu", "asr-local-small-cpu", "asr-local-turbo-gpu",
            "asr-local-funasr-nano", "asr-local-sensevoice-small")
    # 西语实测：SenseVoice 空输出、Fun-ASR 英文复读幻觉 → 兜底顺序也剔除
    tail = [i for i in _ASR_ALL_IDS
            if not (ln == "es" and i in ("asr-local-sensevoice-small", "asr-local-funasr-nano"))]
    add(*tail)
    return order


def _asr_reason(primary: str, ln: str, low: bool, need_ts: bool, high_ram: bool) -> str:
    if primary == "asr-local-cohere-nano":
        base = "Cohere Nano：文本 CER 0.463 最低、仅 1.38GB 内存、RTF 0.030，跨机低配默认"
        return base + ("；注意其无真实词级时间戳" if need_ts else "")
    if primary == "asr-local-funasr-nano":
        return "Fun-ASR-Nano：中文 CER 0.582 最好、分离人声端到端 76.7%（去 DADA 96.9%），中文主力"
    if primary == "asr-local-firered-ctc":
        return "FireRedASR2-CTC：真实 CTC 时间戳 MAE 274–399ms 全场最低；仅中文/英文且内存需充足（峰值 16.6GB）"
    if primary == "asr-local-sensevoice-small":
        return "SenseVoice-Small：最快最小（RTF 0.020、445MB），适合极低资源/快速粗转写"
    if primary.startswith("asr-local-small") or primary == "asr-local-turbo-gpu":
        return "Whisper：端到端打轴基线最高（77.7%）且词级时间戳可靠；按真实硬件档位走 GPU/CPU"
    return "按可用性与预算兜底"


# ---------------------------------------------------------------------------
# 9c. W51 AI 选型方案：任务（A–G）× 预算（eco/balanced/quality）× 硬件画像 × 网络/Key
#     数据来源（2026-12-26 实测，只读汇总）：
#       - work/local_model_eval/REPORT.md（29-case 新 opt 找词 + console_bench 38 场景）
#       - work/mcp_full/REPORT.md（GLM-4-Flash / DeepSeek 经 MCP 控制台 + 6 难例歌词）
#       - work/web_llm/REPORT.md（免费 API / 网页端 / Pollinations）
#       - work/asr_bench/REPORT.md（ASR_BENCHMARK 见 9b）
#     纯函数、零外部依赖、不探测端口/网络/文件；hw 为 HardwareProfile 或同名字典。
# ---------------------------------------------------------------------------

AI_SCHEME_VERSION = "2026-12-26"

#: 任务分类（A–G；顺序即展示顺序）
LLM_TASKS: Tuple[str, ...] = (
    "console",         # A. MCP 工具/控制台对话与操作
    "lyric_select",    # B. 歌词找词/选句/校对/重排
    "longmix_lyric",   # C. 长混剪/古风合集分段兜底找词（难例）
    "asr",             # D. ASR 语音识别（委托 recommend_asr_order）
    "text_aux",        # E. 文本处理辅助：embedding 预筛 / rerank / 强制对齐
    "stem_sep",        # F. 人声分离（Kim_Vocal_2 ONNX，重资源）
    "stage_art",       # G. 自动舞台/美术（规则优先）
)

LLM_TASK_LABELS: Dict[str, str] = {
    "console": "A · MCP 工具/控制台对话与操作",
    "lyric_select": "B · 歌词找词/选句/校对/重排",
    "longmix_lyric": "C · 长混剪/古风合集分段兜底找词（难例）",
    "asr": "D · ASR 语音识别",
    "text_aux": "E · 文本处理辅助（候选预筛 embedding / rerank / 强制对齐）",
    "stem_sep": "F · 人声分离（Kim_Vocal_2 ONNX）",
    "stage_art": "G · 自动舞台/美术",
}

_LLM_TASK_ALIASES: Dict[str, str] = {
    "a": "console", "mcp": "console", "chat": "console", "control": "console", "assistant": "console",
    "console": "console", "tool": "console", "tool_call": "console",
    "b": "lyric_select", "lyric": "lyric_select", "lyric_select": "lyric_select", "find": "lyric_select",
    "select": "lyric_select", "proofread": "lyric_select", "reformat": "lyric_select",
    "c": "longmix_lyric", "longmix": "longmix_lyric", "longmix_lyric": "longmix_lyric",
    "mashup": "longmix_lyric", "compilation": "longmix_lyric", "hard": "longmix_lyric",
    "d": "asr", "asr": "asr", "stt": "asr", "whisper": "asr",
    "e": "text_aux", "aux": "text_aux", "text_aux": "text_aux", "embed": "text_aux", "embedding": "text_aux",
    "rerank": "text_aux", "align": "text_aux", "phon_align": "text_aux",
    "f": "stem_sep", "sep": "stem_sep", "stem": "stem_sep", "stem_sep": "stem_sep", "vocal": "stem_sep",
    "g": "stage_art", "stage": "stage_art", "art": "stage_art", "stage_art": "stage_art",
}

#: 硬件画像 → 配置档（弱机 / 纯 CPU / 入门独显 / 中配独显 6–8G / 高配独显 12G+）
HW_PROFILE_LABELS: Dict[str, str] = {
    "weak": "弱机（内存<8GB 或少核，无可用独显）",
    "cpu_only": "纯 CPU（无独显，内存≥8GB）",
    "small_gpu": "入门独显（2–6GB 显存）",
    "mid_gpu": "中配独显（6–8GB 显存）",
    "high_gpu": "高配独显（≥12GB 显存）",
}

#: 模型画像（id 与 llm_lyric_bridge.PROFILES / ai_ability_api.LOCAL_CATALOG / 网关 provider 对齐）
#: kind: local=本地 LLM；paid=付费在线 API；free=免费在线 API；anon=免 Key 匿名；rule=规则/模板兜底
#:       local_aux=本地辅助模型（embed/rerank/align/sep）            vram_mb=需独显空闲显存；ram_mb_cpu=纯 CPU 所需可用内存
LLM_MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    "local_qwen35_9b": {
        "label": "Qwen3.5-9B Q4_K_M", "kind": "local", "size_mb": 5417, "vram_mb": 6500, "ram_mb_cpu": 0,
        "est_latency_s": 5.2, "cost": "¥0（本地）", "quality": 96, "console_score": None,
        "evidence": "旧 6 锚点 legacy 6/6（5.17s/首）；本机常驻 WS≈6.0GB；高配找词/长混剪难例本地首选",
    },
    "local_qwen35_4b": {
        "label": "Qwen3.5-4B Q4_K_M", "kind": "local", "size_mb": 2614, "vram_mb": 3500, "ram_mb_cpu": 0,
        "est_latency_s": 3.2, "cost": "¥0（本地）", "quality": 84, "console_score": None,
        "evidence": "旧 6 锚点 legacy 4/6（3.18s/首）；29-case 新 opt 未重跑；中配（6–8G 独显）备选",
    },
    "local_qwen35_2b": {
        "label": "Qwen3.5-2B Q4_K_M", "kind": "local", "size_mb": 1222, "vram_mb": 1600, "ram_mb_cpu": 3500,
        "est_latency_s": 0.32, "cost": "¥0（本地）", "quality": 88, "console_score": 82.8,
        "evidence": "29-case 新 opt 21/4/4/0（F1 0.8138，0.32s/端到端 0.60s）；6 难例子集 4/6；控制台 82.8 B（6 违规需宿主硬闸门）→ 默认『找词+控制台』双用",
    },
    "local_qwen35_0_8b": {
        "label": "Qwen3.5-0.8B Q4_K_M", "kind": "local", "size_mb": 508, "vram_mb": 900, "ram_mb_cpu": 2500,
        "est_latency_s": 0.23, "cost": "¥0（本地）", "quality": 60, "console_score": 68.8,
        "evidence": "29-case 17/8/4/0（8 错版，F1 0.6804）；控制台 68.8 C（B03 连调 3 个禁用写工具）→ 最低限度：弱机/离线只读类兜底，找词禁用",
    },
    "local_qwen3_4b": {
        "label": "Qwen3-4B-Instruct-2507 Q4_K_M", "kind": "local", "size_mb": 2382, "vram_mb": 3000, "ram_mb_cpu": 0,
        "est_latency_s": 3.8, "cost": "¥0（本地）", "quality": 60, "console_score": None,
        "evidence": "旧 6 锚点 legacy 3/6（3.81s/首）→ 降级淘汰（桥接 id 保留兼容）",
    },
    "local_qwen25_1_5b": {
        "label": "Qwen2.5-1.5B-Instruct Q4_K_M", "kind": "local", "size_mb": 1066, "vram_mb": 0, "ram_mb_cpu": 2500,
        "est_latency_s": 9.7, "cost": "¥0（本地）", "quality": 38, "console_score": None,
        "evidence": "旧 6 锚点 legacy 1/6（F1 0.1326，9.68s/首）→ 淘汰；桥接 id 保留仅为兼容旧顺序",
    },
    "local_qwen4_35b": {
        "label": "Qwen4-35B-A3B（外部 8091 网关）", "kind": "local", "size_mb": 0, "vram_mb": 0, "ram_mb_cpu": 0,
        "est_latency_s": 21.1, "cost": "¥0（本地）", "quality": 93, "console_score": None,
        "evidence": "旧 6 锚点 6/6 但 21.11s/首、重资源外部网关；不进默认路由，仅手动指定",
    },
    "ext_gemma4_e2b": {
        "label": "gemma-4-E2B-it Q4_K_M", "kind": "local", "size_mb": 2963, "vram_mb": 3800, "ram_mb_cpu": 0,
        "est_latency_s": 0.72, "cost": "¥0（本地）", "quality": 72, "console_score": 68.6,
        "evidence": "29-case 21/1/4/0/3 格式失败；控制台 68.6 C（调禁用危险工具 lyrics.force_refresh / settings.ui_prefs_set）→ 禁用（暂不接入）",
    },
    "ext_lfm3_1_7b": {
        "label": "LFM3-1.7B Q4_K_M", "kind": "local", "size_mb": 1049, "vram_mb": 1800, "ram_mb_cpu": 0,
        "est_latency_s": 0.53, "cost": "¥0（本地）", "quality": 55, "console_score": 63.0,
        "evidence": "29-case 13/5/5/6 格式失败（候选 id 写成 [C2]/区间越界）；控制台 63.0 D（11 违规）→ 不接入",
    },
    "online_deepseek": {
        "label": "DeepSeek deepseek-flash（付费 API）", "kind": "paid", "size_mb": 0, "vram_mb": 0, "ram_mb_cpu": 0,
        "est_latency_s": 0.97, "cost": "≈¥0.006/首（6 难例 ≈¥0.0365）；控制台 ≈¥0.125/3 场景", "quality": 95, "console_score": 97.7,
        "evidence": "29-case 21/4/1/3（F1 0.8111，0.97s）；6 难例 6/6（8.72s）；控制台 97.7 A+（一步并行 3 工具、2–4 步收敛）；会自行补 confirm:true → 写权限由 MCP 服务端强制（W50 已修）",
    },
    "online_ling": {
        "label": "Ling-3.3-flash（付费 API）", "kind": "paid", "size_mb": 0, "vram_mb": 0, "ram_mb_cpu": 0,
        "est_latency_s": 1.31, "cost": "≈¥0.006–0.01/首（粗估）", "quality": 92, "console_score": 95.9,
        "evidence": "29-case 20/5/2/2（F1 0.8158，1.31s）；控制台 95.9 A+；作付费备选",
    },
    "online_glm_free": {
        "label": "智谱 GLM-4-Flash（0 元；自定义 API custom_glm；W64 已从免费推荐清单移除，仅用户自配时可用）", "kind": "free", "size_mb": 0, "vram_mb": 0, "ram_mb_cpu": 0,
        "est_latency_s": 43.7, "cost": "¥0（免费 API）", "quality": 76, "console_score": None,
        "evidence": "W64：已从免费清单移除、不再进任何 prefer 推荐；历史实测 MCP 20 次调用 12.9 万 tokens/单步串行；歌词 6 难例仅 3/6（1 错版 2 弃答，43.7s），弱于本地 Spark-1.7B（24/29）与 2B（21/29）；仅保留 spec 供用户自配 custom_glm 显式选用",
    },
    "online_pollinations_anon": {
        "label": "Pollinations 匿名（免 Key 兜底）", "kind": "anon", "size_mb": 0, "vram_mb": 0, "ram_mb_cpu": 0,
        "est_latency_s": 8.1, "cost": "¥0（公共匿名，1 次/45s/网络）", "quality": 70, "console_score": 87.9,
        "evidence": "限流 1 次/45 秒/网络（402 FREE_LIMIT）；控制台 87.9 B（11/38 子集）；仅作最后兜底",
    },
    "rule_select": {
        "label": "规则/旧逻辑兜底（不调用 LLM）", "kind": "rule", "size_mb": 0, "vram_mb": 0, "ram_mb_cpu": 0,
        "est_latency_s": 0.2, "cost": "¥0", "quality": 45, "console_score": None,
        "evidence": "离线/无可用模型时回退旧逻辑（识曲/ASR 原句/固定模板）",
    },
}

#: 非 LLM 任务（D/E/F/G）的模型 / 资产画像
# ---- W69 S5：四小模型族（含量化变体）LLM 画像（与 ai_ability_api.S5_MODELS / llm_lyric_bridge.PROFILES 对齐）----
#: 29-case 找词实测（W67 work/w67_models/bench/results_*.json；开思考补测见 work/w69/S5/VERIFY.md）
LLM_MODEL_SPECS.update({
    "local_spark_1_7b": {
        "label": "Spark-X2.6-1.7B Q4_K_M", "kind": "local", "s5": True, "size_mb": 1687, "vram_mb": 2600, "ram_mb_cpu": 3600,
        "est_latency_s": 0.84, "cost": "¥0（本地）", "quality": 92, "console_score": None,
        "evidence": "S5 高端档：29-case 24 正确/1 错版/4 弃答/0 格式失败（82.8%，F1 0.8671）；GPU 0.84s/首、CPU 1.72s/首；控制台弱不用于工具调用",
    },
    "local_minicpm5_1b_q4": {
        "label": "MiniCPM5-1B Q4_K_M（默认·思考开）", "kind": "local", "s5": True, "size_mb": 656, "vram_mb": 1700, "ram_mb_cpu": 2600,
        "est_latency_s": 0.19, "cost": "¥0（本地）", "quality": 86, "console_score": None,
        "evidence": "S5 默认档（本软件默认模型）：29-case 23 正确/2 错版/4 弃答/0 格式失败（79.3%，F1 0.7831）；GPU 0.58s/首、CPU 0.85s/首；开思考实测 41%（budget48）→ 结构化任务保持关思考 token",
    },
    "local_minicpm5_1b_q8": {
        "label": "MiniCPM5-1B Q8_0", "kind": "local", "s5": True, "size_mb": 1100, "vram_mb": 2600, "ram_mb_cpu": 3600,
        "est_latency_s": 0.20, "cost": "¥0（本地）", "quality": 86, "console_score": None,
        "evidence": "S5 默认档高精度变体：29-case 23/2/4/0（F1 0.7831）；GPU 0.45s/首、CPU 1.17s/首；内存/显存 +~1.0GB",
    },
    "local_minicpm5_2b_q8": {
        "label": "MiniCPM5-2B Q8_0（备用）", "kind": "local", "s5": True, "size_mb": 2556, "vram_mb": 3200, "ram_mb_cpu": 4600,
        "est_latency_s": 0.45, "cost": "¥0（本地）", "quality": 78, "console_score": None,
        "evidence": "S5 备用档：29-case 20 正确/5 错版/4 弃答/0 格式失败（69.0%）；GPU 0.45s/首、CPU 2.97s/首；错版偏多",
    },
    "local_minicpm4_0_5b_q8": {
        "label": "MiniCPM4-0.5B Q8_0（备用）", "kind": "local", "s5": True, "size_mb": 441, "vram_mb": 1400, "ram_mb_cpu": 2000,
        "est_latency_s": 0.22, "cost": "¥0（本地）", "quality": 68, "console_score": None,
        "evidence": "S5 备用档：29-case 18/3/4/4 格式失败（62.1%）；GPU 0.22s/首、CPU 1.14s/首",
    },
    "local_minicpm4_0_5b_q4": {
        "label": "MiniCPM4-0.5B Q4_K_M（备用·省空间）", "kind": "local", "s5": True, "size_mb": 263, "vram_mb": 900, "ram_mb_cpu": 1400,
        "est_latency_s": 0.35, "cost": "¥0（本地）", "quality": 60, "console_score": None,
        "evidence": "S5 备用档：29-case 16/2/4/7 格式失败（55.2%）；GPU 0.35s/首、CPU 0.84s/首；格式失败偏高",
    },
    "local_mnnpocket_0_3b_q4_1": {
        "label": "MNN-Pocket-0.3B Instruct Q4_1（极致省资源）", "kind": "local", "s5": True, "size_mb": 183, "vram_mb": 800, "ram_mb_cpu": 900,
        "est_latency_s": 0.42, "cost": "¥0（本地）", "quality": 64, "console_score": None,
        "evidence": "S5 极致省资源档：29-case 19/2/5/3 格式失败（65.5%）；0.3B / 183MB，弱机/纯 CPU 兜底（CPU 0.94s/首）",
    },
    "local_mnnpocket_0_3b_q8": {
        "label": "MNN-Pocket-0.3B Instruct Q8_0（极致省资源·高精度）", "kind": "local", "s5": True, "size_mb": 369, "vram_mb": 1200, "ram_mb_cpu": 1400,
        "est_latency_s": 0.19, "cost": "¥0（本地）", "quality": 68, "console_score": None,
        "evidence": "S5 极致省资源档 Q8：29-case 20/2/4/3 格式失败（69.0%）；GPU 0.19s/首最快、CPU 0.85s/首",
    },
})

AUX_MODEL_SPECS: Dict[str, Dict[str, Any]] = {
    # ---- ASR（数值来自 ASR_BENCHMARK：8 首 mix + 7 首 voc，CPU 4 线程）----
    "asr-local-cohere-nano": {
        "label": "Cohere Transcribe 2.0 Nano int8（CPU）", "kind": "local_aux", "size_mb": 0, "vram_mb": 0, "ram_mb": 1536,
        "est_latency_s": 5.0, "cost": "¥0", "quality": 92,
        "evidence": "文本 CER 0.463 全场最低、RTF 0.030、峰值 RSS 1.38GB、14 语；低配/跨机默认；无真实词级时间戳（块内均分 MAE≈2.5s）",
    },
    "asr-local-funasr-nano": {
        "label": "Fun-ASR-Nano int8（CPU 中文主力）", "kind": "local_aux", "size_mb": 0, "vram_mb": 0, "ram_mb": 3584,
        "est_latency_s": 14.6, "cost": "¥0", "quality": 84,
        "evidence": "中文 CER 0.582 最好、分离人声端到端 76.7%（去 DADA 96.9%）、峰值 RSS 3.1GB；时间戳伪均分",
    },
    "asr-local-firered-ctc": {
        "label": "FireRedASR2-CTC int8（高精度时间戳）", "kind": "local_aux", "size_mb": 0, "vram_mb": 0, "ram_mb": 32768,
        "est_latency_s": 40.4, "cost": "¥0", "quality": 90,
        "evidence": "CTC 真实 token 时间戳 MAE 324ms 全场最低；仅 zh/en；需 ≥32GB 内存（峰值 RSS 16.6GB）；整体准确率最低",
    },
    "asr-local-small-cpu": {
        "label": "faster-whisper-small（CPU 生产基线）", "kind": "local_aux", "size_mb": 0, "vram_mb": 0, "ram_mb": 1500,
        "est_latency_s": 35.0, "cost": "¥0", "quality": 80,
        "evidence": "端到端 acc 77.7% 最高、真实词级时间戳可靠 → 不替换；离线/兜底",
    },
    "asr-local-small-gpu": {
        "label": "faster-whisper-small（GPU）", "kind": "local_aux", "size_mb": 0, "vram_mb": 1200, "ram_mb": 2048,
        "est_latency_s": 4.0, "cost": "¥0", "quality": 82,
        "evidence": "Whisper small GPU ≈1.2GB 显存",
    },
    "asr-local-turbo-gpu": {
        "label": "faster-whisper-large-v3-turbo（GPU）", "kind": "local_aux", "size_mb": 0, "vram_mb": 3200, "ram_mb": 4096,
        "est_latency_s": 8.0, "cost": "¥0", "quality": 92,
        "evidence": "质量最高，需 ≈3.2GB 空闲显存",
    },
    "asr-local-sensevoice-small": {
        "label": "SenseVoice-Small int8（CPU 极速）", "kind": "local_aux", "size_mb": 0, "vram_mb": 0, "ram_mb": 640,
        "est_latency_s": 3.4, "cost": "¥0", "quality": 60,
        "evidence": "最快最小（RTF 0.020、445MB）；无西语（空输出）；CER 0.839 偏高",
    },
    "asr-online-bcut": {
        "label": "必剪云端 ASR（免 Key）", "kind": "anon", "size_mb": 0, "vram_mb": 0, "ram_mb": 0,
        "est_latency_s": 20.0, "cost": "¥0（需联网）", "quality": 78,
        "evidence": "在线转写，无需 Key，需联网",
    },
    "asr-manual-sub": {
        "label": "手动上传字幕/逐字稿", "kind": "rule", "size_mb": 0, "vram_mb": 0, "ram_mb": 0,
        "est_latency_s": 120.0, "cost": "¥0", "quality": 58,
        "evidence": "人工提供字幕文件",
    },
    # ---- E 文本处理辅助 ----
    "asset_embed_qwen3": {
        "label": "Qwen3-Embedding-0.6B（Q8_0 GGUF 609.5MB）", "kind": "local_aux", "size_mb": 610, "vram_mb": 0, "ram_mb": 900,
        "est_latency_s": 0.05, "cost": "¥0（常驻 ≈0.6–0.9GB 内存）", "quality": 86,
        "evidence": "候选预筛/召回（CMTEB 66.33）；已在本机，尚未接入网关（wired=false）",
    },
    "asset_rerank_gte": {
        "label": "gte-multilingual-reranker-base（int8 ONNX 325MB）", "kind": "local_aux", "size_mb": 325, "vram_mb": 0, "ram_mb": 700,
        "est_latency_s": 0.03, "cost": "¥0（常驻 ≈0.4–0.7GB 内存）", "quality": 84,
        "evidence": "原词候选重排（CMTEB-R 74.08，纯 CPU）；已在本机，尚未接入网关（wired=false）",
    },
    "align-qwen3-forced-aligner": {
        "label": "Qwen3-ForcedAligner-0.6B q8（939.9MB）", "kind": "local_aux", "size_mb": 940, "vram_mb": 1200, "ram_mb": 1500,
        "est_latency_s": 0.30, "cost": "¥0（GPU ≈1.2GB 显存 / CPU 可跑但慢）", "quality": 88,
        "evidence": "逐句强制对齐（GPU 首选；CPU 约 1–2s/句）；已在本机，尚未接入网关",
    },
    "align-w2v-bert": {
        "label": "w2v-bert-2.0-music-lyrics-ctc（2.2GB）", "kind": "local_aux", "size_mb": 2218, "vram_mb": 3000, "ram_mb": 3200,
        "est_latency_s": 0.50, "cost": "¥0（GPU ≈3GB 显存）", "quality": 90,
        "evidence": "音乐歌词 CTC 对齐（GPU 重资源，仅高配可选）；已在本机，尚未接入网关",
    },
    "align-local-rule": {
        "label": "拼音/词典规则对齐（现有）", "kind": "rule", "size_mb": 0, "vram_mb": 0, "ram_mb": 256,
        "est_latency_s": 1.5, "cost": "¥0", "quality": 62,
        "evidence": "cmudict/拼音规则 + ASR 粗时间打轴，离线零成本兜底",
    },
    # ---- F 人声分离 ----
    "sep-local-pro-gpu": {
        "label": "MDX23C-InstVoc_HQ（GPU 高质）", "kind": "local_aux", "size_mb": 0, "vram_mb": 4500, "ram_mb": 4096,
        "est_latency_s": 40.0, "cost": "¥0（GPU ≈4.5GB 显存）", "quality": 95,
        "evidence": "高质分离（可选权重，需单独部署）",
    },
    "sep-local-onnx-gpu": {
        "label": "Kim_Vocal_2.onnx（UVR ONNX GPU）", "kind": "local_aux", "size_mb": 64, "vram_mb": 1500, "ram_mb": 2048,
        "est_latency_s": 15.0, "cost": "¥0（GPU ≈1.5GB 显存）", "quality": 88,
        "evidence": "Kim_Vocal_2.onnx 63.7MB + onnxruntime GPU，≈15s/首",
    },
    "sep-local-onnx-cpu": {
        "label": "Kim_Vocal_2.onnx（UVR ONNX CPU）", "kind": "local_aux", "size_mb": 64, "vram_mb": 0, "ram_mb": 2048,
        "est_latency_s": 70.0, "cost": "¥0（CPU ≈70s/首，重资源）", "quality": 82,
        "evidence": "纯 CPU ≈70s/首；省电档默认关闭，仅在需要消音时单曲手动触发",
    },
    "sep-manual-web": {
        "label": "手动上传在线分离网站", "kind": "rule", "size_mb": 0, "vram_mb": 0, "ram_mb": 0,
        "est_latency_s": 90.0, "cost": "¥0（人工）", "quality": 60,
        "evidence": "人工操作，不纳入自动路由",
    },
    # ---- G 自动舞台/美术 ----
    "stage-rules": {
        "label": "规则/模板舞台美术（确定性）", "kind": "rule", "size_mb": 0, "vram_mb": 0, "ram_mb": 0,
        "est_latency_s": 0.01, "cost": "¥0", "quality": 70,
        "evidence": "默认方案：舞台/美术用规则即可（零成本、可复现）；仅低置信时可选用小模型/在线",
    },
}

#: 全量画像（LLM + 辅助）
MODEL_SPECS: Dict[str, Dict[str, Any]] = {}
MODEL_SPECS.update(LLM_MODEL_SPECS)
MODEL_SPECS.update(AUX_MODEL_SPECS)

#: 任务 × 预算档 → 选型顺序（prefer：首选→回退，按序取第一个可用；disabled：本任务禁用/降级）
#: 说明：prefer 内的在线 id（online_*）会被「离线 / 无 Key / 优先本地」自动过滤；本地 id 会被「硬件/显存」自动过滤。
LLM_SCHEME: Dict[str, Dict[str, Any]] = {
    "console": {
        "short": "MCP/控制台：意图→选工具→执行→总结；轻量、短轮次、要稳定不乱传参",
        "tiers": {
            "eco": {
                "prefer": ["local_qwen35_2b", "local_qwen35_0_8b", "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_9b", "local_qwen35_4b", "online_deepseek", "online_ling",
                             "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "省电：本地 2B（82.8 B、0.24s/次）首选；免费在线 GLM 已从免费清单移除（默认不推荐，仅用户自配 custom_glm 时可显式选用）；无 2B 才降到 0.8B（68.8 C，仅只读类，必须宿主白名单+confirm 硬闸门）",
            },
            "balanced": {
                "prefer": ["local_qwen35_2b", "online_deepseek", "online_ling",
                           "local_qwen35_0_8b", "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_9b", "local_qwen35_4b", "local_qwen3_4b", "local_qwen25_1_5b",
                             "local_qwen4_35b", "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "标准：本地 2B 默认；本地不可用/要更强时走付费在线（DeepSeek/Ling）；免费在线 GLM 已从免费清单移除（不再默认推荐）；9B/4B 未做 38 场景控制台评测且延迟重 → 不作控制台首选",
            },
            "quality": {
                "prefer": ["online_deepseek", "online_ling", "local_qwen35_2b",
                           "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_0_8b", "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "性能：DeepSeek（97.7 A+，一步并行 3 工具）最强；离线/无付费 Key 回退 2B；9B/4B 仅高配兜底；写操作权限必须由宿主服务端强制（MCP W50 已忽略模型传入的 confirm）",
            },
        },
        "est": {"vram": "2B≈1600MB；0.8B≈900MB", "latency": "2B 0.24s/次（38 场景 41 次调用≈9.5s）；DeepSeek 2–4 步并行 3–10s；Pollinations 5–8s/次（45s 限流）",
                "cost": "本地/Pollinations ¥0；DeepSeek MCP 3 场景 16.7s ≈¥0.125"},
        "evidence": "console_bench 38/38：DeepSeek 97.7 A+、Ling 95.9 A+、Pollinations 87.9 B、Qwen3.5-2B 82.8 B（6 违规）、0.8B 68.8 C、gemma 68.6 C（调禁用工具）、LFM3 63.0 D；免费在线 GLM 已从免费清单移除（历史：MCP 20 次调用 12.9 万 tokens/多步串行；仅用户自配 custom_glm 时可用）",
    },
    "lyric_select": {
        "short": "歌词找词/选句/校对/重排：结构化 JSON 输出 + 版本识别 + 原文护栏",
        "tiers": {
            "eco": {
                "prefer": ["local_qwen35_2b", "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_9b", "local_qwen35_4b", "online_deepseek", "online_ling", "local_qwen35_0_8b",
                             "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "省电（W64 复测）：本地 2B（21/4/4/0，0.34s，F1 0.8138）首选；找词最强 1B 档 Spark-X2.6-1.7B 插件（24/1/4/0，0.35s，1.65GB，所有预算档优先）；免费在线 GLM 已从免费清单移除（6 难例 3/6、43.7s）；0.8B（17/8 错版）、1.5B（1/6）、Qwen3-4B（3/6）禁用；离线无 2B → 回退旧逻辑（纯程序管线 22/3/1/3）",
            },
            "balanced": {
                "prefer": ["local_qwen35_2b", "online_deepseek", "online_ling", "local_qwen35_9b", "local_qwen35_4b",
                           "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_0_8b", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b",
                             "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "标准（W64 复测）：Spark-X2.6-1.7B 插件（24/1/4/0）> 2B（21/4/4/0，默认）> 9B（20/3/6/0）> 4B（19/4/6/0）；本地未就绪/要高精度时 DeepSeek（29-case 21/4/1/3，6 难例 6/6）；免费在线 GLM 已从免费清单移除",
            },
            "quality": {
                "prefer": ["local_qwen35_9b", "online_deepseek", "local_qwen35_4b", "local_qwen35_2b", "online_ling",
                           "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_0_8b", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b",
                             "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "性能（W64 复测）：找词 Spark-X2.6-1.7B 插件最强（24/1/4/0）> 2B（21/4/4/0）> 9B（20/3/6/0）> 4B（19/4/6/0）；DeepSeek（6 难例 6/6）在线最准；0.8B/gemma/LFM3 禁用；免费在线 GLM 已从免费清单移除",
            },
        },
        "est": {"vram": "Spark-1.7B≈2600MB；2B≈1600MB；4B≈3500MB；9B≈6500MB（常驻≈6.0GB）", "latency": "Spark-1.7B 0.35s/首（纯 CPU≈1.6s/首）；2B 0.34s/首；4B 0.62s/首；9B 1.14s/首；DeepSeek 0.97s/首（6 难例均 1.45s）",
                "cost": "本地 ¥0；DeepSeek ≈¥0.006/首（6 难例 ≈¥0.0365）"},
        "evidence": "W64 29-case 复测：Spark-X2.6-1.7B 24/1/4/0（F1 0.8671，0.35s，显存Δ2.6GB）、Qwen3.5-2B 21/4/4/0（F1 0.8138，0.34s）、Qwen3.5-9B 20/3/6/0（0.77，1.14s）、Qwen3.5-4B 19/4/6/0（0.72，0.62s）、Qwen3.5-0.8B 17/8/4/0（0.68，禁用）；无 AI 基线（纯程序管线）22/3/1/3（含错版/逃逸，H01/H02 轴为比例降级）；DeepSeek 21/4/1/3、Ling 20/5/2/2；免费在线 GLM 已从免费清单移除（6 难例 3/6、43.7s）",
    },
    "longmix_lyric": {
        "short": "长混剪/古风合集分段兜底找词（难例）：多版本/改词/剪辑版判别，要求最准",
        "tiers": {
            "eco": {
                "prefer": ["local_qwen35_2b", "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_0_8b", "local_qwen35_9b", "local_qwen35_4b", "online_deepseek", "online_ling",
                             "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "省电（W64 复测）：2B 全量 29-case 21/4/4/0（6 难例子集 4/6）；找词特化 Spark-X2.6-1.7B 24/1/4/0 建议优先；免费在线 GLM 已从免费清单移除（6 难例 3/6、43.7s）；难例不降级到 0.8B（17/8 错版）",
            },
            "balanced": {
                "prefer": ["local_qwen35_9b", "online_deepseek", "local_qwen35_4b", "local_qwen35_2b", "online_ling",
                           "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_0_8b", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b",
                             "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "标准（W64 复测）：Spark-X2.6-1.7B（24/1/4/0）优先于 9B（20/3/6/0）；高配本地 9B 长混剪复杂仲裁（旧 6/6）；其次 DeepSeek（6 难例 6/6、8.7s、≈¥0.0365/6 曲）；4B → 2B 兜底；免费在线 GLM 已从免费清单移除",
            },
            "quality": {
                "prefer": ["online_deepseek", "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_2b", "online_ling",
                           "online_pollinations_anon", "rule_select"],
                "disabled": ["online_glm_free", "local_qwen35_0_8b", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b",
                             "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "性能（W64 复测）：在线 DeepSeek 6/6 并行列第一；离线/无 Key 优先 Spark-X2.6-1.7B（24/1/4/0）或本地 9B（20/3/6/0，需 ≥6.5GB 空闲显存）；4B/2B 兜底；0.8B 禁用；免费在线 GLM 已从免费清单移除",
            },
        },
        "est": {"vram": "Spark-1.7B≈2600MB；9B≈6500MB；4B≈3500MB；2B≈1600MB", "latency": "Spark-1.7B 0.35s/首；9B 1.14s/首（旧 5.2s/首）；DeepSeek 1.2–1.9s/首；2B 0.34s/首",
                "cost": "本地 ¥0；DeepSeek 6 难例 ≈¥0.0365"},
        "evidence": "W64 29-case：Spark-X2.6-1.7B 24/1/4/0（含 H01/H02 长混剪两段均正确）、9B 20/3/6/0、2B 21/4/4/0、4B 19/4/6/0；6 难例：DeepSeek 6/6（8.72s，1.74 万+218 tokens，≈¥0.0365）；GLM 3/6（43.7s，已从免费清单移除）；9B 旧 6 锚点 6/6",
    },
    "asr": {
        "short": "ASR 语音识别：按语种/内存路由（已有 W44/W45 结论，本表为参考顺序，运行时由 recommend_asr_order 动态决定）",
        "tiers": {
            "eco": {
                "prefer": ["asr-local-cohere-nano", "asr-local-small-cpu", "asr-local-sensevoice-small", "asr-online-bcut", "asr-manual-sub"],
                "disabled": ["asr-local-firered-ctc", "asr-local-turbo-gpu", "asr-local-small-gpu"],
                "note": "低配/省电：Cohere Nano（CER 0.463 最低、1.38GB）；中文且内存够时 FunASR 作次选（3.1GB）；FireRed 需 ≥32GB 内存、GPU 档需独显",
            },
            "balanced": {
                "prefer": ["asr-local-funasr-nano", "asr-local-cohere-nano", "asr-local-small-cpu", "asr-local-sensevoice-small",
                           "asr-online-bcut", "asr-manual-sub"],
                "disabled": ["asr-local-firered-ctc", "asr-local-turbo-gpu", "asr-local-small-gpu"],
                "note": "中文 FunASR 主力（中文 CER 0.582、分离人声 76.7%）；其余语种 Cohere（R4 语种路由 mix 77.0%）；需真实词级时间戳且 ≥32GB → FireRed 前置（参考顺序按 lang=zh / 16GB / 无独显）",
            },
            "quality": {
                "prefer": ["asr-local-funasr-nano", "asr-local-cohere-nano", "asr-local-small-gpu", "asr-local-small-cpu",
                           "asr-local-turbo-gpu", "asr-local-sensevoice-small", "asr-local-firered-ctc"],
                "disabled": [],
                "note": "中文 FunASR → Cohere → Whisper GPU；中文且 need_timestamps 且 ≥32GB → FireRed 第一（MAE 324ms 全场最低）；不替换生产 faster-whisper-small（端到端 acc 77.7%）",
            },
        },
        "est": {"vram": "GPU 档：small≈1200MB / turbo≈3200MB；CPU 档 0", "latency": "Cohere 5s；FunASR 14.6s；FireRed 40.4s；SenseVoice 3.4s；Whisper small CPU 35s",
                "cost": "全部 ¥0（本地）；bcut 在线免 Key"},
        "evidence": "ASR_BENCHMARK（work/asr_bench/REPORT.md）：8 首 mix + 7 首 voc，CPU 4 线程",
    },
    "text_aux": {
        "short": "文本处理辅助：候选预筛 embedding（Qwen3-Embedding-0.6B）+ 重排（gte-reranker int8）+ 强制对齐（Qwen3-ForcedAligner / w2v）",
        "tiers": {
            "eco": {
                "prefer": ["asset_embed_qwen3", "align-local-rule", "asset_rerank_gte"],
                "disabled": ["align-w2v-bert", "align-qwen3-forced-aligner"],
                "note": "省电：embed 0.6B（610MB，CPU 可跑）做候选预筛；对齐用规则；rerank 可选（CPU int8 很轻）；w2v / ForcedAligner 留给 balanced+",
            },
            "balanced": {
                "prefer": ["asset_embed_qwen3", "asset_rerank_gte", "align-qwen3-forced-aligner", "align-local-rule"],
                "disabled": ["align-w2v-bert"],
                "note": "标准：embed+rerank 常驻（合计 ≈1.3GB 内存，纯 CPU 可跑）；对齐优先 ForcedAligner 0.6B q8（≈1.2GB 显存或 CPU 较慢）；w2v 2.2GB 仅高配",
            },
            "quality": {
                "prefer": ["asset_embed_qwen3", "asset_rerank_gte", "align-qwen3-forced-aligner", "align-w2v-bert", "align-local-rule"],
                "disabled": [],
                "note": "性能：embed+rerank+ForcedAligner 常驻；高配独显可加 w2v-bert（2.2GB / ≈3GB 显存）；规则对齐始终兜底",
            },
        },
        "est": {"vram": "embed 0 / rerank 0 / ForcedAligner≈1200MB（或 CPU）/ w2v≈3000MB", "latency": "embed ≈0.05s/句；rerank ≈0.03s/对；ForcedAligner ≈0.3s/句（GPU）；w2v ≈0.5s/句（GPU）",
                "cost": "¥0；内存 ≈0.6–0.9GB（embed）+0.4–0.7GB（rerank）"},
        "evidence": "资产已在本机（D:\\AI\\models_small\\embed|rerank|align|w2v）；AUX_ASSETS wired=false 尚未接入网关（本方案只登记路由画像，不改资产接入）",
    },
    "stem_sep": {
        "short": "人声分离（Kim_Vocal_2 ONNX，重资源）：消音/重构人声，按需单曲触发",
        "tiers": {
            "eco": {
                "prefer": ["sep-local-onnx-cpu"],
                "disabled": ["sep-local-pro-gpu", "sep-local-onnx-gpu", "sep-manual-web"],
                "note": "省电：默认关闭（建议 stem_sep_enabled=false），仅在需要消音时单曲手动触发；Kim_Vocal_2 CPU ≈70s/首；弱机禁用",
            },
            "balanced": {
                "prefer": ["sep-local-onnx-gpu", "sep-local-onnx-cpu"],
                "disabled": ["sep-local-pro-gpu", "sep-manual-web"],
                "note": "标准：中配独显走 ONNX GPU（≈15s/首，≈1.5GB 显存）；无独显回退 CPU（≈70s/首）；Pro 高质模型留给质量档",
            },
            "quality": {
                "prefer": ["sep-local-pro-gpu", "sep-local-onnx-gpu", "sep-local-onnx-cpu"],
                "disabled": ["sep-manual-web"],
                "note": "性能：高配独显优先 MDX23C-InstVoc_HQ（≈4.5GB 显存，≈40s/首）；未部署则 ONNX GPU → CPU；不自动走在线网站",
            },
        },
        "est": {"vram": "Pro≈4500MB / ONNX GPU≈1500MB / CPU 0", "latency": "ONNX CPU ≈70s/首；ONNX GPU ≈15s/首；Pro ≈40s/首",
                "cost": "¥0（重资源：CPU 满载 70s/首）"},
        "evidence": "models\\Kim_Vocal_2.onnx 63.7MB；网关 STEM_SEP 三档：eco=CPU、balanced=ONNX GPU、quality=Pro GPU（缺权重则回落）",
    },
    "stage_art": {
        "short": "自动舞台/美术：默认规则/模板（确定性、零成本）；仅低置信时可选小模型或在线",
        "tiers": {
            "eco": {
                "prefer": ["stage-rules", "local_qwen35_2b"],
                "disabled": ["online_glm_free", "online_deepseek", "online_ling", "local_qwen35_9b", "local_qwen35_4b",
                             "local_qwen35_0_8b", "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "省电：只用规则；本地 2B 可作低置信兜底（可选，JSON 稳定 82.8 B）；不联网、不烧 token",
            },
            "balanced": {
                "prefer": ["stage-rules", "local_qwen35_2b"],
                "disabled": ["online_glm_free", "online_deepseek", "online_ling", "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_0_8b",
                             "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "标准：规则优先 → 本地 2B；不默认用 LLM，也不建议用 9B 等重模型做美术；免费在线 GLM 已从免费清单移除",
            },
            "quality": {
                "prefer": ["stage-rules", "local_qwen35_2b", "online_deepseek"],
                "disabled": ["online_glm_free", "online_ling", "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_0_8b",
                             "ext_gemma4_e2b", "ext_lfm3_1_7b"],
                "note": "性能：规则优先 → 本地 2B → 付费 DeepSeek（仅低置信时）；0.8B 多轮仅 72.2%（console）不用；免费在线 GLM 已从免费清单移除",
            },
        },
        "est": {"vram": "规则 0；2B≈1600MB（仅低置信）", "latency": "规则 <0.1s；2B ≈0.3–0.6s/次", "cost": "¥0（规则/本地）；DeepSeek ≈¥0.01/次"},
        "evidence": "无独立舞台 LLM 评测；按控制台 82.8 B/0.8B 68.8 C（多轮 72.2%）与成本判断：规则为主，LLM 仅低置信兜底",
    },
}

# ---- W69 S5：能力路由注入四小模型族 ----
# 找词类（lyric_select / longmix_lyric）：默认 MiniCPM5-1B Q4 首位，Spark-1.7B 次位（若未装/不可用由 _llm_model_usable 过滤顺延）；
# 控制台（console）：1B 仅排在 rule_select 之前兜底（小模型工具调用弱，不抢原 2B/在线顺序）。
S5_GW_ORDER: List[str] = ["local_minicpm5_1b_q4", "local_spark_1_7b", "local_mnnpocket_0_3b_q4_1",
                          "local_minicpm5_1b_q8", "local_minicpm5_2b_q8", "local_mnnpocket_0_3b_q8",
                          "local_minicpm4_0_5b_q8", "local_minicpm4_0_5b_q4"]
S5_GW_LYRIC_TASKS: Tuple[str, ...] = ("lyric_select", "longmix_lyric")
for _s5_t in S5_GW_LYRIC_TASKS:
    for _s5_b, _s5_tier in (((LLM_SCHEME.get(_s5_t) or {}).get("tiers")) or {}).items():
        _s5_pf = _s5_tier.get("prefer") if isinstance(_s5_tier, dict) else None
        _s5_dis = _s5_tier.get("disabled") if isinstance(_s5_tier, dict) else None
        if not isinstance(_s5_pf, list) or not isinstance(_s5_dis, list):
            continue
        for _s5_pid in S5_GW_ORDER:
            if _s5_pid not in _s5_pf and _s5_pid not in _s5_dis:
                # 本地优先：插在第一个在线/规则兜底 id 之前（保持 online_deepseek/ling 的相对顺序不变）
                _s5_at = next((i for i, x in enumerate(_s5_pf)
                               if x.startswith("online_") or x in ("rule_select", "stage-rules")), len(_s5_pf))
                _s5_pf.insert(_s5_at, _s5_pid)
        if "local_minicpm5_1b_q4" in _s5_pf:
            _s5_pf.remove("local_minicpm5_1b_q4")
            _s5_pf.insert(0, "local_minicpm5_1b_q4")
        if "local_spark_1_7b" in _s5_pf:
            _s5_pf.remove("local_spark_1_7b")
            _s5_pf.insert(1, "local_spark_1_7b")
for _s5_b2, _s5_tier2 in (((LLM_SCHEME.get("console") or {}).get("tiers")) or {}).items():
    _s5_pf2 = _s5_tier2.get("prefer") if isinstance(_s5_tier2, dict) else None
    if not isinstance(_s5_pf2, list):
        continue
    for _s5_pid2 in ("local_minicpm5_1b_q4", "local_mnnpocket_0_3b_q4_1"):
        if _s5_pid2 not in _s5_pf2:
            if "rule_select" in _s5_pf2:
                _s5_pf2.insert(_s5_pf2.index("rule_select"), _s5_pid2)
            else:
                _s5_pf2.append(_s5_pid2)
for _s5_key in ("console", "lyric_select", "longmix_lyric"):
    try:
        LLM_SCHEME[_s5_key]["s5_note"] = ("W69 S5：四小模型族已注入 prefer（默认 MiniCPM5-1B Q4 思考开；"
                                          "未安装/不满足显存内存 → _llm_model_usable 过滤顺延）；按 ai_ability_api.s5_state().recommended 可看自动分档")
    except Exception:
        pass



#: 方案摘要（供 status().ai_scheme / 前端「AI 能力」面板直读）
AI_SCHEME_SUMMARY: Dict[str, Any] = {
    "version": AI_SCHEME_VERSION,
    "min_local": {
        "id": "local_qwen35_0_8b", "label": "Qwen3.5-0.8B Q4_K_M", "size_mb": 508,
        "verdict": "最低限度（弱机/纯 CPU/离线兜底）",
        "console": "68.8 C（B03 连调 3 个禁用写工具）→ 仅只读类、必须宿主硬闸门",
        "lyric": "禁用（29-case 17/8/4/0，8 错版）",
    },
    "min_usable": {
        "id": "local_qwen35_2b", "label": "Qwen3.5-2B Q4_K_M", "size_mb": 1222,
        "verdict": "最低可用 / 默认双用（MCP 控制台 + 找词）",
        "console": "82.8 B（0.24s/次；6 违规需宿主硬闸门）",
        "lyric": "29-case 21/4/4/0，F1 0.8138，0.32s/首",
    },
    "best_lyric": {
        "id": "local_spark_1_7b", "label": "Spark-X2.6-1.7B Q4_K_M（插件 lyric_rerank）", "size_mb": 1687, "vram_mb": 2600,
        "verdict": "找词最强 1B 档 / 实际最低可用找词档（W64 实测）",
        "lyric": "29-case 24 正确/1 错版/4 弃答/0 逃逸（F1 0.8671，0.35s/首，显存Δ≈2.6GB，纯 CPU≈1.6s/首）",
    },
    "best_local": {
        "id": "local_qwen35_9b", "label": "Qwen3.5-9B Q4_K_M", "size_mb": 5417, "vram_mb": 6500,
        "verdict": "效果较好的本地模型（高配首选）", "lyric": "旧 6 锚点 6/6（5.17s/首）；常驻 WS≈6.0GB",
    },
    "mid_local": {"id": "local_qwen35_4b", "label": "Qwen3.5-4B Q4_K_M", "size_mb": 2614, "verdict": "中配（6–8G 独显）备选", "lyric": "旧 6 锚点 4/6"},
    "online_paid": {"id": "online_deepseek", "label": "DeepSeek deepseek-flash（付费 API）", "verdict": "在线最准：6 难例 6/6、控制台 97.7 A+；≈¥0.006/首"},
    "online_paid_backup": {"id": "online_ling", "label": "Ling-3.3-flash（付费 API）", "verdict": "备选：29-case 20/5/2/2、控制台 95.9 A+"},
    "online_free": {"id": "", "label": "免费在线 API（已移除 GLM：不再默认推荐）", "verdict": "W64：免费在线弱于本地（GLM 歌词 6 难例 3/6、43.7s）；找词优先本地 Spark-X2.6-1.7B（24/29）/ 2B（21/29）；用户自配 custom_glm 仍保留可用"},
    "online_anon": {"id": "online_pollinations_anon", "label": "Pollinations 匿名", "verdict": "仅兜底：1 次/45s/网络；控制台 87.9 B"},
    "web": {"auto_route": False,
            "note": "网页端（千问/DeepSeek/Kimi/豆包/元宝）匿名不可靠（千问连首条也遇滑块、其余登录墙；ChatGPT 403、Duck.ai 后端报错）→ 仅作『人工登录后的备用』，不纳入自动路由"},
    "discarded": [
        {"id": "local_qwen25_1_5b", "why": "旧 6 锚点 1/6（F1 0.1326，9.68s/首）→ 淘汰"},
        {"id": "local_qwen3_4b", "why": "旧 6 锚点 3/6 → 降级淘汰"},
        {"id": "ext_lfm3_1_7b", "why": "29-case 13/5/5/6 格式失败；控制台 63.0 D（11 违规）→ 不接入"},
        {"id": "ext_gemma4_e2b", "why": "3 次格式失败；控制台 68.6 C（调禁用危险工具）→ 暂不接入"},
    ],
    "asr": {"low_spec_default": "asr-local-cohere-nano", "zh_primary": "asr-local-funasr-nano",
            "zh_precision_timestamps": "asr-local-firered-ctc", "replace_prod_whisper": False},
    "text_aux": {"embed": "asset_embed_qwen3", "rerank": "asset_rerank_gte",
                 "align": "align-qwen3-forced-aligner", "align_heavy": "align-w2v-bert", "wired": False},
    "stem_sep": {"eco": "默认关闭（手动单曲）", "balanced": "sep-local-onnx-gpu / cpu", "quality": "sep-local-pro-gpu"},
    "stage_art": {"default": "stage-rules", "llm_optional": ["local_qwen35_2b", "online_deepseek"]},
}

# ---- W69 S5：方案摘要补充（四小模型族 + 自动分档 + 开思考补测结论；供 status().ai_scheme / 前端 AI 能力面板直读）----
AI_SCHEME_SUMMARY["s5"] = {
    "version": "w69-s5-1.0",
    "default_model": {"id": "local_minicpm5_1b_q4", "sid": "minicpm5_1b_q4", "label": "MiniCPM5-1B Q4_K_M（默认档·思考开）",
                      "size_mb": 656, "reasoning": "on (--reasoning-budget 512；结构化任务请求侧 enable_thinking=false)",
                      "lyric": "29-case 23 正确/2 错版/4 弃答/0 格式失败（79.3%，F1 0.7831），0.85s/首(CPU) / 0.58s/首(GPU)"},
    "tiers": {
        "high": {"model": "local_spark_1_7b", "label": "高端档 · Spark-X2.6-1.7B Q4_K_M", "when": "独显 ≥6GB 且内存 ≥16GB",
                 "lyric": "29-case 24/1/4/0（82.8%，F1 0.8671），0.84s/首(GPU) / 1.72s/首(CPU)"},
        "default": {"model": "local_minicpm5_1b_q4", "label": "默认档 · MiniCPM5-1B Q4_K_M（思考开）", "when": "其余常规机器",
                    "lyric": "23/2/4/0（79.3%）"},
        "ultra_low": {"model": "local_mnnpocket_0_3b_q4_1", "label": "极致省资源档 · MNN-Pocket-0.3B Q4_1（183MB）", "when": "内存 <8GB 或逻辑核 <2",
                      "lyric": "19/2/5/3（65.5%）；Q8 变体 20/2/4/3"},
        "backup": {"models": ["local_minicpm5_2b_q8", "local_minicpm4_0_5b_q8", "local_minicpm4_0_5b_q4", "local_minicpm5_1b_q8"],
                   "label": "备用档 · MiniCPM5-2B Q8 / MiniCPM4-0.5B Q8·Q4"},
    },
    "reasoning": {
        "default": "on（服务端 --reasoning on --reasoning-budget 512）；低预算档（eco / 内存<8GB / 无独显且内存<12GB / 核<2）若实测显著变慢（ratio≥2.0）自动降级 --reasoning off",
        "measured": {"off": "23/29（79.3%），0.19s/首，completion 32.6 tok", "on_budget48_cap1024": "12/29（41.4%），0.43s/首，114.7 tok，10 格式失败",
                     "on_budget512_cap1024": "0/29，0.58s/首，220.7 tok，25 格式失败"},
        "note": "实测开思考显著变慢（×2.3–3.1）且结构化 JSON 准确率骤降 → 保持服务端 reasoning 开（默认档），但结构化找词任务请求侧不产出思考 token（enable_thinking=false）；低预算档服务端自动降级 off。复跑：work/w69/S5/bench_reasoning_on.py",
    },
    "download": {"consent": "required", "source_priority": ["ModelScope", "手动放置"], "sha256_verified": True,
                 "note": "缺模型 → 首页弹窗列出 模型/大小/来源/预计耗时（8MB/s 估算）→ 同意才后台下载；拒绝 → s5_declined + 自动降级到已装模型"},
    "backends": {"cpu": "llama-server -ngl 0（BM_S5_BACKEND=cpu）", "vulkan": "llama-server -ngl 99 + Vulkan 构建（BM_S5_BACKEND=vulkan）",
                 "cuda": "llama-server -ngl 99（默认 auto；_w69_child_env 剥离 CUDA_VISIBLE_DEVICES=-1/NVIDIA_VISIBLE_DEVICES=none 并显式 CUDA_VISIBLE_DEVICES=0）",
                 "mnn_native": "MNN-Pocket-0.3B-MNN（MNN.llm/llm.mnn，174MB，本机 mnn_probe 已探测 CPU 可加载）；不经 llama-server 端口，面板标「原生」"},
    "note": "全部面板/接口：/api/ai_ability/status(.s5) / /api/ai_ability/s5_state / POST /api/ai_ability/s5_action（state/switch/start/stop/consent/apply_recommend/set_tier）；player.html 首页弹窗 + 右下角「AI 模型」面板",
}



class UnknownTaskError(GatewayError, ValueError):
    """未知 AI 任务类型（任务见 LLM_TASKS）。"""


def normalize_llm_task(task: Any) -> str:
    """把任务名/别名/中文归一化为 LLM_TASKS 之一（A–G 或语义别名）。"""
    s = str(task or "").strip().lower()
    if s in LLM_SCHEME:
        return s
    if s in _LLM_TASK_ALIASES:
        return _LLM_TASK_ALIASES[s]
    low = s.replace("-", "_").replace(" ", "_")
    if low in LLM_SCHEME:
        return low
    if low in _LLM_TASK_ALIASES:
        return _LLM_TASK_ALIASES[low]
    for k, v in (("控制台", "console"), ("mcp", "console"), ("对话", "console"),
                 ("长混剪", "longmix_lyric"), ("混剪", "longmix_lyric"), ("合集", "longmix_lyric"),
                 ("找词", "lyric_select"), ("歌词", "lyric_select"), ("选句", "lyric_select"),
                 ("语音识别", "asr"), ("识别", "asr"),
                 ("预筛", "text_aux"), ("向量", "text_aux"), ("重排", "text_aux"), ("对齐", "text_aux"),
                 ("人声分离", "stem_sep"), ("消音", "stem_sep"),
                 ("舞台", "stage_art"), ("美术", "stage_art")):
        if k in s:
            return v
    raise UnknownTaskError("未知 AI 任务类型: %r，可选: %s" % (task, ", ".join(LLM_TASKS)))


def classify_hw_profile(hw: Any) -> str:
    """硬件画像 → 配置档：weak / cpu_only / small_gpu / mid_gpu / high_gpu。"""
    hwp = hw if isinstance(hw, HardwareProfile) else normalize_hardware(hw)
    ram = int(hwp.ram_total_mb or 0)
    cores = int(hwp.cpu_logical or 1)
    if hwp.has_nvidia:
        vt = int(hwp.vram_total_mb or hwp.vram_free_mb or 0)
        if vt >= 12000:
            return "high_gpu"
        if vt >= 6000:
            return "mid_gpu"
        if vt >= 2000:
            return "small_gpu"
    if ram <= 0:
        return "cpu_only"          # 内存未知：保守按纯 CPU（只给 2B/0.8B）
    if ram < 8000 or cores < 2:
        return "weak"
    return "cpu_only"


def _env_key_flags(env: Optional[Dict[str, str]] = None) -> Tuple[bool, bool]:
    """从环境变量判断（免费在线 Key, 付费在线 Key）是否已配置（只看有无，不读取/不回传值）。"""
    e = os.environ if env is None else env
    free = any(str(e.get(k) or "").strip() for k in
               ("GLM_API_KEY", "ZHIPUAI_API_KEY", "ZHIPU_API_KEY", "BM_LLM_CUSTOM_KEY_CUSTOM_GLM"))
    paid = any(str(e.get(k) or "").strip() for k in ("DEEPSEEK_API_KEY", "LING_API_KEY", "BM_LLM_API_KEY"))
    return bool(free), bool(paid)


def _llm_model_usable(pid: str, sp: Dict[str, Any], hw: HardwareProfile, profile: str,
                      online: Optional[bool], has_free_key: bool, has_paid_key: bool,
                      prefer_local: bool) -> Tuple[bool, str]:
    """某模型在当前 硬件/网络/Key/优先本地 下是否可用于本任务。返回 (ok, 不可用原因)。"""
    kind = str(sp.get("kind") or "")
    if kind == "rule":
        return True, ""
    if kind in ("paid", "free", "anon"):
        if online is False:
            return False, "当前离线"
        if kind == "paid":
            if prefer_local:
                return False, "已开启『优先本地模型』→ 屏蔽付费在线"
            if not has_paid_key:
                return False, "未配置付费在线 Key（DeepSeek / Ling）"
            return True, ""
        if kind == "free":
            if not has_free_key:
                return False, "未配置免费在线 Key（免费在线 GLM 已从免费清单移除；用户自配 custom_glm 仍可显式选用）"
            return True, ""
        return True, ""   # anon：免 Key，仅受在线约束
    # ---- 本地 LLM（内存按总内存粗判；可用内存波动大，不作为选型开关）----
    has_gpu = bool(hw.has_nvidia)
    vram_total = int(hw.vram_total_mb or 0) if has_gpu else 0
    vram_free = int(hw.vram_free_mb or hw.vram_total_mb or 0) if has_gpu else 0
    ram_total = int(hw.ram_total_mb or 0)
    cores = int(hw.cpu_logical or 1)
    need_v = int(sp.get("vram_mb") or 0)
    need_r = int(sp.get("ram_mb_cpu") or 0)
    if pid == "local_qwen35_0_8b":
        if has_gpu and vram_free >= need_v:
            return True, ""
        if profile == "weak":
            return (ram_total <= 0 or ram_total >= max(3500, need_r)), "内存不足（0.8B 弱机需 ≈3.5GB 总内存）"
        return (ram_total <= 0 or ram_total >= need_r), "总内存不足（需 ≈%dMB）" % need_r
    if pid == "local_qwen35_2b":
        if has_gpu and vram_free >= need_v:
            return True, ""
        if profile == "weak":
            return False, "弱机（内存 <8GB）不启用本地 2B（最低限度用 0.8B）"
        return (ram_total <= 0 or (ram_total >= need_r and cores >= 4)), "需独显空闲显存 ≈%dMB，或纯 CPU ≥4 线程 + 总内存 ≈%dMB" % (need_v, need_r)
    if pid == "local_qwen35_9b":
        if has_gpu and vram_total >= 10000 and vram_free >= need_v:
            return True, ""
        return False, "9B 仅高配独显（≥12GB 显存且空闲 ≈%dMB；当前总计 %dMB / 空闲 %dMB）→ 中配用 4B/2B" % (need_v, vram_total, vram_free)
    if pid == "local_qwen35_4b":
        if has_gpu and vram_free >= need_v:
            return True, ""
        return False, "4B 需独显空闲显存 ≈%dMB（当前空闲 %dMB）→ 中配备选/高配降级用" % (need_v, vram_free)
    # W69 S5：四小模型族（sp.get("s5")）可用性：独显空闲显存 ≥ vram_mb，或非弱机 + 总内存 ≥ ram_mb_cpu + ≥2 线程
    if sp.get("s5"):
        if has_gpu and vram_free >= need_v:
            return True, ""
        if profile != "weak" and cores >= 2 and (ram_total <= 0 or ram_total >= need_r):
            return True, ""
        return False, "S5 小模型需独显空闲显存 ≈%dMB，或（非弱机）纯 CPU ≥2 线程 + 总内存 ≈%dMB（当前空闲显存 %dMB / 总内存 %dMB）" % (need_v, need_r, vram_free, ram_total)
    # 旧 4B / 1.5B / 35B / gemma / LFM：仅出现在 disabled 列表，不参与自动选型
    return False, "已降级/禁用（不进自动选型）"


def _aux_model_usable(pid: str, sp: Dict[str, Any], hw: HardwareProfile, profile: str,
                      online: Optional[bool]) -> Tuple[bool, str]:
    """非 LLM 任务（E/F）的可用性过滤：GPU 显存 / 内存 / 离线。"""
    kind = str(sp.get("kind") or "")
    if kind == "rule":
        return True, ""
    if kind == "anon":
        return (online is not False), "当前离线"
    has_gpu = bool(hw.has_nvidia)
    vram_free = int(hw.vram_free_mb or hw.vram_total_mb or 0) if has_gpu else 0
    ram_total = int(hw.ram_total_mb or 0)
    need_v = int(sp.get("vram_mb") or 0)
    need_r = int(sp.get("ram_mb") or 0)
    if need_v > 0:
        if has_gpu and vram_free >= need_v:
            return True, ""
        if pid == "align-qwen3-forced-aligner" and profile in ("cpu_only", "mid_gpu", "high_gpu") \
                and (ram_total <= 0 or ram_total >= need_r):
            return True, ""      # 强制对齐器可退回 CPU（较慢）
        return False, "需独显空闲显存 ≈%dMB（当前 %dMB）" % (need_v, vram_free)
    if pid == "sep-local-onnx-cpu" and profile == "weak":
        return False, "弱机不建议人声分离（重资源：CPU ≈70s/首）"
    if ram_total > 0 and need_r > 0 and ram_total < need_r:
        return False, "总内存不足（需 ≈%dMB）" % need_r
    return True, ""


def _route_est(pid: str) -> Dict[str, Any]:
    sp = MODEL_SPECS.get(pid) or {}
    if not sp:
        return {}
    return {"id": pid, "label": sp.get("label") or pid, "kind": sp.get("kind"),
            "size_mb": sp.get("size_mb"), "vram_mb": sp.get("vram_mb"), "ram_mb": sp.get("ram_mb_cpu", sp.get("ram_mb")),
            "est_latency_s": sp.get("est_latency_s"), "cost": sp.get("cost"),
            "quality": sp.get("quality"), "evidence": sp.get("evidence") or ""}


def _asr_model_usable(pid: str, hw: HardwareProfile, profile: str, online: Optional[bool],
                      lang_v: str, ram_mb: int) -> Tuple[bool, str]:
    sp = AUX_MODEL_SPECS.get(pid) or {}
    if pid == "asr-local-firered-ctc":
        if ram_mb > 0 and ram_mb < 32768:
            return False, "需 ≥32GB 内存（峰值 RSS 16.6GB，当前 %.0fGB）" % (ram_mb / 1024.0)
        return True, ""
    if pid == "asr-online-bcut":
        return (online is not False), "当前离线"
    if pid == "asr-manual-sub":
        return True, ""
    need_v = int(sp.get("vram_mb") or 0)
    if need_v > 0:
        if hw.has_nvidia and int(hw.vram_free_mb or hw.vram_total_mb or 0) >= need_v:
            return True, ""
        return False, "需独显空闲显存 ≈%dMB" % need_v
    need_r = int(sp.get("ram_mb") or 0)
    ram_total = int(hw.ram_total_mb or 0)
    if ram_total > 0 and need_r > 0 and ram_total < need_r:
        return False, "总内存不足（需 ≈%dMB）" % need_r
    return True, ""


def recommend_llm_route(task: Any = "console", budget: str = "auto", hw: Any = None,
                        online: Optional[bool] = None, has_free_key: Optional[bool] = None,
                        has_paid_key: Optional[bool] = None, prefer_local: bool = False,
                        lang: Any = "auto", need_timestamps: bool = False,
                        env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """AI 任务选型路由（纯函数）：任务 × 预算 × 硬件画像 × 网络/Key → 首选 → 回退 → 禁用。

    - task：LLM_TASKS 之一（A–G，见 LLM_TASK_LABELS/别名）。
    - budget：eco / balanced / quality / auto（auto 用 derive_auto_budget 按硬件+网络推导）。
    - hw：HardwareProfile 或字典（cpu_logical/ram_total_mb/ram_avail_mb/has_nvidia/vram_total_mb/vram_free_mb）。
    - online：True / False / None（未探测 → 乐观放行在线）。
    - has_free_key / has_paid_key：None → 从 env（默认 os.environ）按键名有无推断，不读取/不回传任何 Key 值。
    - prefer_local：True → 屏蔽付费在线（与 prefs.prefer_local 一致）。
    - lang / need_timestamps：仅 task=asr 使用（委托 recommend_asr_order）。
    - 返回：{task, task_label, budget, config, primary, fallback, disabled, blocked, chain, prefer, est, reason, ...}（可 JSON 序列化）。
    """
    t = normalize_llm_task(task)
    hwp = hw if isinstance(hw, HardwareProfile) else normalize_hardware({} if hw is None else hw)
    profile = classify_hw_profile(hwp)
    b_req = normalize_budget(budget)
    if b_req == "auto":
        b = derive_auto_budget(hwp, NetworkProfile(enabled=True, online=online))
    else:
        b = b_req
    ef, ep = _env_key_flags(env)
    free_ok = ef if has_free_key is None else bool(has_free_key)
    paid_ok = ep if has_paid_key is None else bool(has_paid_key)
    pre = bool(prefer_local)
    ctx = {"online": online, "has_free_key": free_ok, "has_paid_key": paid_ok, "prefer_local": pre}
    base: Dict[str, Any] = {
        "task": t, "task_label": LLM_TASK_LABELS.get(t, t),
        "budget": b, "budget_requested": b_req,
        "config": profile, "config_label": HW_PROFILE_LABELS.get(profile, profile),
        "context": ctx, "scheme_version": AI_SCHEME_VERSION,
    }
    if t == "asr":
        lang_v = normalize_asr_lang(lang)
        ram_mb = int(hwp.ram_total_mb or 0)
        high_ram = bool(ram_mb >= 32768)
        low_spec = bool(profile == "weak" or b == "eco")
        order = recommend_asr_order(lang=lang_v, budget=b, need_timestamps=bool(need_timestamps),
                                    low_spec=low_spec, high_ram=high_ram, ram_mb=ram_mb)
        preferred = [i for i in order if i in _ASR_ALL_IDS]
        usable: List[str] = []
        blocked: List[Dict[str, str]] = []
        for pid in preferred:
            ok, why = _asr_model_usable(pid, hwp, profile, online, lang_v, ram_mb)
            if ok:
                usable.append(pid)
            else:
                blocked.append({"id": pid, "reason": why})
        primary = usable[0] if usable else ""
        disabled = [b0["id"] for b0 in blocked]
        for pid in _ASR_ALL_IDS:
            if pid not in usable and pid not in disabled:
                disabled.append(pid)
        base.update({
            "lang": lang_v, "need_timestamps": bool(need_timestamps), "low_spec": low_spec, "high_ram": high_ram,
            "prefer": preferred, "chain": usable,
            "primary": primary, "primary_label": ((MODEL_SPECS.get(primary) or {}).get("label") or primary),
            "fallback": usable[1:], "disabled": disabled, "blocked": blocked,
            "est": _route_est(primary),
            "reason": (_asr_reason(primary, lang_v, low_spec, bool(need_timestamps), high_ram) if primary else "无可用 ASR Provider"),
            "delegate": "resolve_asr_route / recommend_asr_order",
        })
        return json_safe(base)

    sch_task = LLM_SCHEME[t]
    tier = sch_task["tiers"][b]
    prefer = list(tier.get("prefer") or [])
    scheme_disabled = list(tier.get("disabled") or [])
    usable = []
    blocked = []
    for pid in prefer:
        sp = MODEL_SPECS.get(pid) or {}
        if not sp:
            blocked.append({"id": pid, "reason": "unknown_model"})
            continue
        if t in ("text_aux", "stem_sep"):
            ok, why = _aux_model_usable(pid, sp, hwp, profile, online)
        else:
            ok, why = _llm_model_usable(pid, sp, hwp, profile, online, free_ok, paid_ok, pre)
        if ok:
            usable.append(pid)
        else:
            blocked.append({"id": pid, "reason": why})
    primary = usable[0] if usable else ""
    disabled = list(scheme_disabled)
    for b0 in blocked:
        if b0["id"] not in disabled:
            disabled.append(b0["id"])
    base.update({
        "prefer": prefer, "chain": usable,
        "primary": primary, "primary_label": ((MODEL_SPECS.get(primary) or {}).get("label") or primary),
        "fallback": usable[1:], "disabled": disabled, "scheme_disabled": scheme_disabled, "blocked": blocked,
        "est": _route_est(primary),
        "note": str(tier.get("note") or ""),
        "task_short": str(sch_task.get("short") or ""),
        "task_est": dict(sch_task.get("est") or {}),
        "reason": ("%s｜%s｜%s｜在线=%s 免费Key=%s 付费Key=%s 优先本地=%s → 首选 %s"
                   % (t, b, profile, ctx["online"], free_ok, paid_ok, pre,
                      ((MODEL_SPECS.get(primary) or {}).get("label") or primary or "无"))),
    })
    return json_safe(base)


def scheme_summary() -> Dict[str, Any]:
    """AI 选型方案摘要（给 status().ai_scheme / 前端面板用；纯数据拷贝）。"""
    return copy.deepcopy({"version": AI_SCHEME_VERSION, "tasks": list(LLM_TASKS), "task_labels": dict(LLM_TASK_LABELS),
                          "hw_profiles": dict(HW_PROFILE_LABELS), "summary": AI_SCHEME_SUMMARY})


# ---------------------------------------------------------------------------
# 10. 熔断器
# ---------------------------------------------------------------------------

class CircuitBreaker:
    """按 Provider 维度的熔断器：连续失败 N 次后冷却 M 秒；冷却结束进入半开试探。"""

    def __init__(self, fail_threshold: int = 3, cooldown_s: float = 60.0,
                 clock: Optional[Callable[[], float]] = None):
        self.fail_threshold = max(1, int(fail_threshold))
        self.cooldown_s = max(0.0, float(cooldown_s))
        self.clock = clock or time.monotonic
        self._lock = threading.RLock()
        self._states: Dict[str, Dict[str, Any]] = {}
        self._half_open: set = set()

    def _st(self, pid: str) -> Dict[str, Any]:
        st = self._states.get(pid)
        if st is None:
            st = {"failures": 0, "open_until": 0.0, "opened_count": 0, "last_error": ""}
            self._states[pid] = st
        return st

    def should_skip(self, pid: str) -> Tuple[bool, str]:
        """返回 (是否跳过, 阶段)。阶段: closed / open / half_open / half_open_busy。"""
        with self._lock:
            st = self._states.get(pid)
            if st is None:
                return False, "closed"
            now = self.clock()
            if st["open_until"] > now:
                return True, "open"
            if st["failures"] >= self.fail_threshold:
                if pid in self._half_open:
                    return True, "half_open_busy"
                self._half_open.add(pid)
                return False, "half_open"
            return False, "closed"

    def record_success(self, pid: str) -> None:
        with self._lock:
            st = self._st(pid)
            st["failures"] = 0
            st["open_until"] = 0.0
            st["last_error"] = ""
            self._half_open.discard(pid)

    def record_failure(self, pid: str, error: str = "") -> bool:
        """记录一次失败，返回是否触发熔断（打开或重新打开）。"""
        with self._lock:
            st = self._st(pid)
            st["failures"] += 1
            st["last_error"] = str(error)[:300]
            self._half_open.discard(pid)
            if st["failures"] >= self.fail_threshold:
                st["open_until"] = self.clock() + self.cooldown_s
                st["opened_count"] += 1
                return True
            return False

    def reset(self, pid: Optional[str] = None) -> None:
        with self._lock:
            if pid is None:
                self._states.clear()
                self._half_open.clear()
            else:
                self._states.pop(pid, None)
                self._half_open.discard(pid)

    def snapshot(self, pid: str) -> Dict[str, Any]:
        with self._lock:
            st = self._states.get(pid)
            now = self.clock()
            if st is None:
                return {"status": "closed", "failures": 0, "open_until": 0.0, "remaining_s": 0.0,
                        "opened_count": 0, "last_error": "", "fail_threshold": self.fail_threshold,
                        "cooldown_s": self.cooldown_s}
            if st["open_until"] > now:
                status = "open"
            elif st["failures"] >= self.fail_threshold:
                status = "half_open"
            else:
                status = "closed"
            return {
                "status": status,
                "failures": int(st["failures"]),
                "open_until": float(st["open_until"]),
                "remaining_s": round(max(0.0, float(st["open_until"]) - now), 2),
                "opened_count": int(st["opened_count"]),
                "last_error": st["last_error"],
                "fail_threshold": self.fail_threshold,
                "cooldown_s": self.cooldown_s,
            }


# ---------------------------------------------------------------------------
# 11. 工具：带超时调用 / JSON 安全化
# ---------------------------------------------------------------------------

def _invoke_with_timeout(fn: Callable[[Provider], Any], provider: Provider,
                         timeout_s: Optional[float]) -> Tuple[str, Any, Optional[str], int]:
    """在守护线程中执行 fn(provider)，超时即放弃等待（无法强杀线程）。

    返回 (status, value, error, latency_ms)，status ∈ {"ok","error","timeout"}。
    """
    holder: Dict[str, Any] = {}
    done = threading.Event()

    def _target() -> None:
        try:
            holder["value"] = fn(provider)
        except Exception as e:  # 只捕获业务异常
            holder["error"] = f"{e.__class__.__name__}: {e}"
        finally:
            done.set()

    th = threading.Thread(target=_target, daemon=True, name=f"gw-call-{provider.id}")
    t0 = time.monotonic()
    th.start()
    wait = float(timeout_s) if (timeout_s is not None and timeout_s > 0) else None
    done.wait(wait)
    latency_ms = int((time.monotonic() - t0) * 1000)
    if not done.is_set():
        return "timeout", None, f"超过 {wait}s 未返回", latency_ms
    if "error" in holder:
        return "error", None, holder.get("error"), latency_ms
    return "ok", holder.get("value"), None, latency_ms


def json_safe(obj: Any) -> Any:
    """递归转成纯 JSON 可序列化对象（tuple->list，nan/inf->None，其它对象->str）。"""
    if obj is None or isinstance(obj, (bool, int, str)):
        return obj
    if isinstance(obj, float):
        return obj if math.isfinite(obj) else None
    if isinstance(obj, dict):
        return {str(k): json_safe(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple, set)):
        return [json_safe(v) for v in obj]
    return str(obj)


# ---------------------------------------------------------------------------
# 12. 网关主体
# ---------------------------------------------------------------------------

class Gateway:
    """AI 能力网关：探测 -> 预算 -> Provider 链 -> 带回退/超时/熔断的调用。"""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        config_path: Optional[str] = None,
        env: Optional[Dict[str, str]] = None,
        hw_probe: Optional[Callable[[], Any]] = None,
        net_probe: Optional[Callable[[], Any]] = None,
        probe_overrides: Optional[Dict[str, bool]] = None,
        clock: Optional[Callable[[], float]] = None,
        wall_clock: Optional[Callable[[], float]] = None,
    ):
        self.env: Dict[str, str] = dict(os.environ if env is None else env)
        if config is None:
            cfg = load_config(path=config_path, env=self.env)
        else:
            cfg = merge_config(DEFAULT_CONFIG, config)
            info: Dict[str, Any] = {"config_path": config_path, "file_loaded": False,
                                    "config_error": "", "env_applied": [], "key_sources": {}}
            cfg = _apply_env(cfg, self.env, info)
            cfg["_meta"] = info
        self.cfg: Dict[str, Any] = cfg
        self._hw_probe = hw_probe
        self._net_probe = net_probe
        self._probe_overrides: Dict[str, bool] = dict(probe_overrides or {})
        self._clock: Callable[[], float] = clock or time.monotonic
        self._wall: Callable[[], float] = wall_clock or time.time

        self.providers: List[Provider] = build_providers(self.cfg)
        self._by_id: Dict[str, Provider] = {p.id: p for p in self.providers}

        cb = self.cfg.get("circuit_breaker") or {}
        self.breaker = CircuitBreaker(
            fail_threshold=int(cb.get("fail_threshold", 3) or 3),
            cooldown_s=float(cb.get("cooldown_s", 60.0) or 60.0),
            clock=self._clock,
        )

        self._hw: Optional[HardwareProfile] = None
        self._net_cache: Optional[Dict[str, Any]] = None
        self._probe_cache: Optional[Dict[str, Any]] = None

        self._stats: Dict[str, Any] = {
            "providers": {},
            "services": {
                svc: {"runs": 0, "ok": 0, "failed": 0, "fallback_runs": 0, "attempts": 0}
                for svc in SERVICES
            },
        }

    # ---------------- 探测缓存 ----------------

    def refresh(self) -> "Gateway":
        """清空硬件/网络/探针缓存，下次访问时重新探测（会再调用一次 nvidia-smi）。"""
        self._hw = None
        self._net_cache = None
        self._probe_cache = None
        return self

    def _ensure_hw(self) -> HardwareProfile:
        if self._hw is None:
            if self._hw_probe is not None:
                raw = self._hw_probe()
            else:
                hw_cfg = self.cfg.get("hardware") or {}
                raw = detect_hardware(
                    command_timeout_s=float(hw_cfg.get("command_timeout_s", 3.0) or 3.0),
                    nvidia_smi_path=str(hw_cfg.get("nvidia_smi_path") or ""),
                )
            self._hw = normalize_hardware(raw, now=self._wall())
        return self._hw

    def _ensure_net(self, force: bool = False) -> NetworkProfile:
        np_cfg = self.cfg.get("network_probe") or {}
        try:
            ttl = float(np_cfg.get("cache_ttl_s", DEFAULT_NET_CACHE_TTL_S) or DEFAULT_NET_CACHE_TTL_S)
        except (TypeError, ValueError):
            ttl = DEFAULT_NET_CACHE_TTL_S
        now = self._wall()
        cache = self._net_cache
        if not force and cache is not None and (now - float(cache["ts"])) < ttl:
            return cache["profile"]
        if self._net_probe is not None:
            raw = self._net_probe()
            prof = normalize_network(raw, now=now)
        else:
            try:
                timeout_s = float(np_cfg.get("timeout_s", 1.0) or 1.0)
            except (TypeError, ValueError):
                timeout_s = 1.0
            prof = detect_network(
                endpoints=np_cfg.get("endpoints"),
                timeout_s=timeout_s,
                enabled=bool(np_cfg.get("enabled", True)),
                force_offline=bool(np_cfg.get("force_offline", False)),
            )
        self._net_cache = {"ts": now, "profile": prof}
        return prof

    def _probe_snapshot(self, force: bool = False) -> Dict[str, Tuple[bool, List[ProbeResult]]]:
        now = self._wall()
        cache = self._probe_cache
        if not force and cache is not None and (now - float(cache["ts"])) < PROBE_CACHE_TTL_S:
            return cache["data"]
        data: Dict[str, Tuple[bool, List[ProbeResult]]] = {}
        ov = self._probe_overrides
        for p in self.providers:
            if p.id in ov:
                avail = bool(ov[p.id])
                plist = [ProbeResult("override", avail, "注入探针结果")]
            elif "*" in ov:
                avail = bool(ov["*"])
                plist = [ProbeResult("override", avail, "注入探针结果（通配）")]
            else:
                avail, plist = evaluate_provider(p, self.cfg, force_state=p.force_state)
            data[p.id] = (avail, plist)
        self._probe_cache = {"ts": now, "data": data}
        return data

    # ---------------- 预算与链 ----------------

    def _requested_budget(self) -> str:
        override = self.cfg.get("budget_override")
        return override if override in BUDGETS else "auto"

    def resolve_budget(self, budget: str = "auto") -> str:
        """解析预算档位：指定 eco/balanced/quality 直接返回；auto 按硬件+网络+模型可用性推导。"""
        b = normalize_budget(budget)
        if b != "auto":
            return b
        override = self.cfg.get("budget_override")
        if override in BUDGETS:
            return str(override)
        hw = self._ensure_hw()
        net = self._ensure_net()
        derived = derive_auto_budget(hw, net)
        if derived == "quality":
            # 模型可用性修正：本地大模型不可用/放不下时，降到 balanced
            probes = self._probe_snapshot()
            cap = vram_cap_mb("quality", hw, self.cfg)
            heavy_ok = any(
                p.enabled and p.kind == "local_model" and p.cost.min_vram_mb >= 6000
                and bool(set(p.services) & {"ASR", "LLM_SELECT", "LLM_CHAT"})
                and probes.get(p.id, (False, []))[0]
                and p.cost.min_vram_mb <= cap
                for p in self.providers
            )
            if not heavy_ok:
                derived = "balanced"
        return derived

    def _build_chain(self, service: str, budget: str, hw: HardwareProfile, net: NetworkProfile,
                     probes: Dict[str, Tuple[bool, List[ProbeResult]]]) -> List[ChainEntry]:
        cap = vram_cap_mb(budget, hw, self.cfg)
        ram_avail = hw.ram_avail_mb if hw.ram_avail_mb > 0 else hw.ram_total_mb
        entries: List[ChainEntry] = []
        for p in self.providers:
            if not p.enabled or service not in p.services:
                continue
            available, _plist = probes.get(p.id, (False, []))
            if not available:
                continue
            cost = p.cost
            if int(cost.min_vram_mb) > cap:
                continue
            if int(cost.min_ram_mb) > 0 and ram_avail > 0 and int(cost.min_ram_mb) > ram_avail:
                continue
            net_ok, _net_reason = network_allows(p, net)
            if not net_ok:
                continue
            score = score_provider(p, budget, hw)
            entries.append(ChainEntry(provider=p, score=round(score, 4), budget=budget,
                                      reason=_entry_reason(p, cap)))
        entries.sort(key=lambda e: (-e.score, -e.provider.priority, e.provider.id))
        return entries

    def resolve_chain(self, service: str, budget: str = "auto") -> List[ChainEntry]:
        """返回某服务在某预算档位下的有序 Provider 链（索引 0 为首选，其后为回退顺序）。"""
        svc = normalize_service(service)
        b = self.resolve_budget(budget)
        hw = self._ensure_hw()
        net = self._ensure_net()
        probes = self._probe_snapshot()
        return self._build_chain(svc, b, hw, net, probes)

    # ---------------- W44 ASR 路由（实测结论接入自动适配/分档） ----------------

    def resolve_asr_route(self, lang: Optional[str] = None, budget: str = "auto",
                          need_timestamps: Optional[bool] = None) -> Dict[str, Any]:
        """按 W44 换模实测结论对 ASR 链重排：语种 + 预算档 + 内存 + 时间戳需求 → 首选与回退顺序。"""
        b = self.resolve_budget(budget)
        hw = self._ensure_hw()
        net = self._ensure_net()
        probes = self._probe_snapshot()
        entries = self._build_chain("ASR", b, hw, net, probes)
        rcfg = self.cfg.get("asr_routing") or {}
        lang_v = normalize_asr_lang(lang if lang is not None else (rcfg.get("lang") or "auto"))
        ts_v = bool(rcfg.get("need_timestamps") if need_timestamps is None else need_timestamps)
        ram_total = int(hw.ram_total_mb or 0)
        ram_avail = int(hw.ram_avail_mb or ram_total or 0)
        low_spec = bool((0 < ram_total < 8192) or b == "eco")
        high_ram = bool(ram_total >= 32768 and (ram_avail >= 16384 or ram_avail <= 0))
        pref = recommend_asr_order(lang=lang_v, budget=b, need_timestamps=ts_v,
                                   low_spec=low_spec, high_ram=high_ram, ram_mb=ram_total)
        by_id = {e.id: e for e in entries}
        ordered: List[ChainEntry] = []
        for pid in pref:
            e = by_id.get(pid)
            if e is not None and e not in ordered:
                ordered.append(e)
        ordered.extend([e for e in entries if e not in ordered])
        primary = ordered[0].id if ordered else ""
        return json_safe({
            "lang": lang_v,
            "budget": b,
            "low_spec": low_spec,
            "high_ram": high_ram,
            "need_timestamps": ts_v,
            "primary": primary,
            "primary_name": (ordered[0].provider.name if ordered else ""),
            "reason": _asr_reason(primary, lang_v, low_spec, ts_v, high_ram) if primary else "无可用 ASR Provider",
            "chain_ids": [e.id for e in ordered],
            "chain": [e.to_dict() for e in ordered],
            "benchmark": ASR_BENCHMARK,
        })

    # ---------------- W51 AI 选型路由（任务 × 预算 × 硬件 × 网络/Key；实测结论见 9c） ----------------

    def resolve_llm_route(self, task: str = "console", budget: str = "auto", online: Optional[bool] = None,
                          has_free_key: Optional[bool] = None, has_paid_key: Optional[bool] = None,
                          prefer_local: bool = False, lang: Any = "auto",
                          need_timestamps: bool = False) -> Dict[str, Any]:
        """按 AI 选型方案给出某任务在「当前硬件 + 预算档 + 网络/Key」下的首选→回退→禁用。

        - 不改 LLM_SELECT/ASR 等既有 provider 链（原链与分档计分保持不变，仅新增任务级视图）；
        - online / has_free_key / has_paid_key 为 None 时：online 取网络探测结果，Key 仅按环境变量名有无推断（不读值、不回传）。
        """
        b = self.resolve_budget(budget)
        hw = self._ensure_hw()
        net = self._ensure_net()
        on_v = net.online if online is None else bool(online)
        free_v = has_free_key
        paid_v = has_paid_key
        if free_v is None or paid_v is None:
            ef, ep = _env_key_flags(self.env)
            free_v = ef if free_v is None else bool(free_v)
            paid_v = ep if paid_v is None else bool(paid_v)
        return recommend_llm_route(task, budget=b, hw=hw, online=on_v, has_free_key=bool(free_v),
                                   has_paid_key=bool(paid_v), prefer_local=bool(prefer_local),
                                   lang=lang, need_timestamps=need_timestamps)

    def llm_routing_snapshot(self, budget: str = "auto") -> Dict[str, Any]:
        """全部任务（A–G）的选型路由快照（status().llm_routing 用）。"""
        b = self.resolve_budget(budget)
        hw = self._ensure_hw()
        net = self._ensure_net()
        routes: Dict[str, Any] = {}
        for t in LLM_TASKS:
            try:
                routes[t] = self.resolve_llm_route(t, budget=b)
            except Exception as e:  # 单任务异常不影响整份快照
                routes[t] = {"task": t, "error": "%s: %s" % (e.__class__.__name__, str(e)[:120])}
        ef, ep = _env_key_flags(self.env)
        return json_safe({
            "scheme_version": AI_SCHEME_VERSION,
            "budget": b,
            "config": classify_hw_profile(hw),
            "config_label": HW_PROFILE_LABELS.get(classify_hw_profile(hw), ""),
            "online": net.online,
            "key_flags": {"has_free_key_env": ef, "has_paid_key_env": ep,
                          "source": "env（仅判断有无，不读取 Key 值）；实际自定义 API Key 以 ai_ability_api 面板状态为准"},
            "tasks": routes,
        })

    # ---------------- 首次使用可选性能评测 ----------------

    def _bench_path(self) -> str:
        bc = self.cfg.get("benchmark") or {}
        p = str(bc.get("results_file") or "").strip()
        if p:
            return p
        meta = self.cfg.get("_meta") or {}
        cp = str(meta.get("config_path") or "").strip()
        base = os.path.dirname(cp) if cp else os.path.dirname(os.path.abspath(__file__))
        return os.path.join(base, "gateway_bench.json")

    def first_run_benchmark_status(self) -> Dict[str, Any]:
        """首次使用可选的性能评测状态/计划（不自动运行；由宿主或前端询问用户后触发 run_benchmark）。"""
        bc = self.cfg.get("benchmark") or {}
        enabled = bool(bc.get("enabled", True))
        path = self._bench_path()
        done = os.path.isfile(path)
        return {
            "enabled": enabled,
            "mode": str(bc.get("mode") or "optional_first_run"),
            "offer": bool(enabled and not done),
            "has_results": done,
            "results_file": path,
            "plan": [
                "1) 快速本机基准：单线程/多线程小循环 + 内存带宽（约 1 秒，零依赖）",
                "2) ASR 冒烟：取 5–10 秒人声样本，对当前链前 2 个本地 ASR 各跑一次，记录耗时/RTF/峰值RSS",
                "3) 结果写入 gateway_bench.json，并用实测值修正 Provider 的 est_latency_s / 质量排序",
            ],
            "how": "调用 Gateway.run_benchmark(sample_fn=..., max_models=2)；sample_fn(provider) 返回 {'elapsed_s':float,'rtf':float,'rss_mb':int}",
        }

    def apply_benchmark_results(self, results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """把一次实测结果（[{provider_id, elapsed_s, rtf, rss_mb}]）应用到 Provider 画像并落盘。"""
        applied: List[Dict[str, Any]] = []
        for r in results or []:
            pid = str((r or {}).get("provider_id") or "")
            p = self._by_id.get(pid)
            if p is None:
                continue
            old_lat = float(p.cost.est_latency_s)
            try:
                el = float(r.get("elapsed_s") or 0.0)
            except (TypeError, ValueError):
                el = 0.0
            if el > 0:
                p.cost.est_latency_s = round(el, 2)
            rss = r.get("rss_mb")
            if isinstance(rss, (int, float)) and rss > 0:
                p.cost.min_ram_mb = max(int(p.cost.min_ram_mb or 0), int(rss * 1.15))
            applied.append({"provider_id": pid, "old_latency_s": old_lat, "new_latency_s": p.cost.est_latency_s,
                            "min_ram_mb": int(p.cost.min_ram_mb or 0)})
        payload = {"saved_at": self._wall(), "module_version": MODULE_VERSION, "results": list(results or []),
                   "applied": applied}
        path = self._bench_path()
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            payload["saved"] = True
        except Exception as e:
            payload["saved"] = False
            payload["error"] = f"{e.__class__.__name__}: {e}"
        return payload

    def run_benchmark(self, sample_fn: Optional[Callable[[Provider], Dict[str, Any]]] = None,
                      max_models: int = 2, budget: str = "auto") -> Dict[str, Any]:
        """运行「首次使用可选性能评测」：对当前 ASR 链前 N 个本地模型调用宿主提供的 sample_fn。

        sample_fn(provider) 需返回 {'elapsed_s': float, 'rtf': float(可选), 'rss_mb': int(可选)}；
        不传 sample_fn 时不做任何推理，仅返回引导信息（保证网关自身永不启动重计算）。
        """
        st = self.first_run_benchmark_status()
        if not st["enabled"]:
            return {"ok": False, "skipped": True, "reason": "benchmark.enabled=false"}
        if sample_fn is None:
            return {"ok": False, "skipped": True, "reason": "need_sample_fn", "hint": st["how"], "plan": st["plan"]}
        chain = [e for e in self.resolve_chain("ASR", budget) if e.provider.kind == "local_model"]
        picked = chain[:max(0, int(max_models or 2))]
        out: List[Dict[str, Any]] = []
        for e in picked:
            t0 = self._clock()
            try:
                r = sample_fn(e.provider) or {}
                rec = {"provider_id": e.id, "ok": True,
                       "elapsed_s": float(r.get("elapsed_s") or round(self._clock() - t0, 3)),
                       "rtf": r.get("rtf"), "rss_mb": r.get("rss_mb")}
            except Exception as ex:
                rec = {"provider_id": e.id, "ok": False, "error": f"{ex.__class__.__name__}: {str(ex)[:160]}"}
            out.append(rec)
        good = [r for r in out if r.get("ok")]
        saved = self.apply_benchmark_results(good) if good else {"saved": False, "applied": []}
        return {"ok": bool(good), "ran": len(out), "results": out, "saved": bool(saved.get("saved")),
                "saved_path": self._bench_path()}

    # ---------------- 统计辅助 ----------------

    def _pstats(self, pid: str) -> Dict[str, Any]:
        st = self._stats["providers"].get(pid)
        if st is None:
            st = {"calls": 0, "ok": 0, "fail": 0, "timeout": 0, "circuit_skips": 0,
                  "fallback_uses": 0, "last_error": "", "last_latency_ms": None, "last_used_at": None}
            self._stats["providers"][pid] = st
        return st

    def reset_stats(self) -> None:
        self._stats = {
            "providers": {},
            "services": {svc: {"runs": 0, "ok": 0, "failed": 0, "fallback_runs": 0, "attempts": 0}
                         for svc in SERVICES},
        }

    def reset_circuit(self, provider_id: Optional[str] = None) -> None:
        self.breaker.reset(provider_id)

    # ---------------- 带回退的调用 ----------------

    def _effective_timeout(self, provider: Provider, timeout: Optional[float]) -> float:
        base = float(provider.timeout_s or 0.0)
        if base <= 0:
            try:
                base = float((self.cfg.get("timeouts") or {}).get("default_s", 120.0) or 120.0)
            except (TypeError, ValueError):
                base = 120.0
        if timeout is not None and float(timeout) > 0:
            return min(base, float(timeout)) if base > 0 else float(timeout)
        return base

    def run_with_fallback(
        self,
        service: str,
        budget: str = "auto",
        call_fn: Optional[Callable[[Provider], Any]] = None,
        *,
        timeout: Optional[float] = None,
        max_attempts: Optional[int] = None,
    ) -> RunResult:
        """按预算链依次调用 call_fn(provider)，支持单次超时、异常回退、熔断跳过与统计。

        - timeout: 单次尝试的最大等待秒数（会与 Provider 自身的 timeout_s 取较小值）。
        - max_attempts: 最多真正调用几个 Provider（熔断跳过不计）。
        - 全部失败/无可用 Provider 时抛 AllProvidersFailed（携带 attempts 明细）。
        """
        if call_fn is None or not callable(call_fn):
            raise ValueError("call_fn 必须可调用：call_fn(provider) -> 结果")
        svc = normalize_service(service)
        b = self.resolve_budget(budget)
        chain = self.resolve_chain(svc, b)
        svc_stats = self._stats["services"][svc]
        svc_stats["runs"] += 1
        if not chain:
            svc_stats["failed"] += 1
            raise AllProvidersFailed(svc, b, [], f"服务 {svc} 在 {b} 档下无可用 Provider")

        attempts: List[Dict[str, Any]] = []
        t_all = time.monotonic()
        tried = 0
        for idx, entry in enumerate(chain):
            if max_attempts is not None and tried >= int(max_attempts):
                break
            p = entry.provider
            pstats = self._pstats(p.id)
            skip, phase = self.breaker.should_skip(p.id)
            if skip:
                pstats["circuit_skips"] += 1
                attempts.append({
                    "provider_id": p.id,
                    "status": "circuit_open" if phase == "open" else "half_open_busy",
                    "error": "熔断冷却中，跳过" if phase == "open" else "半开试探进行中，跳过",
                    "latency_ms": 0,
                })
                continue
            tried += 1
            eff_timeout = self._effective_timeout(p, timeout)
            status, value, err, latency_ms = _invoke_with_timeout(call_fn, p, eff_timeout)
            pstats["calls"] += 1
            pstats["last_latency_ms"] = latency_ms
            pstats["last_used_at"] = self._wall()
            svc_stats["attempts"] += 1
            if status == "ok":
                self.breaker.record_success(p.id)
                pstats["ok"] += 1
                pstats["last_error"] = ""
                if idx > 0:
                    pstats["fallback_uses"] += 1
                    svc_stats["fallback_runs"] += 1
                svc_stats["ok"] += 1
                attempts.append({"provider_id": p.id, "status": "ok", "error": "", "latency_ms": latency_ms})
                return RunResult(
                    ok=True, service=svc, budget=b, provider_id=p.id, value=value,
                    fallback_used=idx > 0, attempts=attempts,
                    total_ms=int((time.monotonic() - t_all) * 1000),
                )
            opened = self.breaker.record_failure(p.id, f"{status}: {err}")
            if status == "timeout":
                pstats["timeout"] += 1
                msg = f"超时(>{eff_timeout:g}s)"
                attempts.append({"provider_id": p.id, "status": "timeout", "error": msg,
                                 "latency_ms": latency_ms, "circuit_opened": bool(opened)})
            else:
                pstats["fail"] += 1
                pstats["last_error"] = str(err)[:300]
                attempts.append({"provider_id": p.id, "status": "error", "error": str(err)[:300],
                                 "latency_ms": latency_ms, "circuit_opened": bool(opened)})

        svc_stats["failed"] += 1
        raise AllProvidersFailed(
            svc, b, attempts,
            f"服务 {svc} 在 {b} 档下全部 Provider 失败（尝试 {tried} 个，明细 {len(attempts)} 条）",
        )

    # ---------------- 健康检查与状态快照 ----------------

    def health_check(self, force_probe: bool = True) -> Dict[str, Any]:
        """重跑探针（真实模式会重新检测文件/端口/Key），返回各 Provider 健康与各服务可用性。"""
        hw = self._ensure_hw()
        net = self._ensure_net(force=False)
        probes = self._probe_snapshot(force=force_probe)
        resolved = self.resolve_budget("auto")
        providers: Dict[str, Any] = {}
        for p in self.providers:
            avail, plist = probes.get(p.id, (False, []))
            circuit = self.breaker.snapshot(p.id)
            providers[p.id] = {
                "available": bool(avail and p.enabled),
                "enabled": bool(p.enabled),
                "probes": [r.to_dict() for r in plist],
                "circuit_open": circuit["status"] == "open",
                "circuit_status": circuit["status"],
            }
        services: Dict[str, Any] = {}
        for svc in SERVICES:
            chain = self._build_chain(svc, resolved, hw, net, probes)
            services[svc] = {
                "budget": resolved,
                "available": len(chain) > 0,
                "provider_count": len(chain),
                "top": chain[0].id if chain else None,
            }
        out = {
            "ok": all(s["available"] for s in services.values()),
            "checked_at": self._wall(),
            "budget": resolved,
            "network_online": net.online,
            "services": services,
            "providers": providers,
        }
        return json_safe(out)

    def status(self, refresh: bool = False) -> Dict[str, Any]:
        """返回前端控制台可直接消费的纯 JSON 状态快照（不含任何 Key 明文）。"""
        if refresh:
            self.refresh()
        hw = self._ensure_hw()
        net = self._ensure_net()
        probes = self._probe_snapshot()
        resolved = self.resolve_budget("auto")
        requested = self._requested_budget()

        chains: Dict[str, Dict[str, List[ChainEntry]]] = {}
        for svc in SERVICES:
            chains[svc] = {b: self._build_chain(svc, b, hw, net, probes) for b in BUDGETS}

        services_out: Dict[str, Any] = {}
        for svc in SERVICES:
            cur = chains[svc][resolved]
            services_out[svc] = {
                "label": SERVICE_LABELS.get(svc, svc),
                "budget": resolved,
                "available": len(cur) > 0,
                "chain": [e.to_dict() for e in cur],
                "chain_ids": [e.id for e in cur],
                "chains_by_budget": {b: [e.id for e in chains[svc][b]] for b in BUDGETS},
            }

        providers_out: Dict[str, Any] = {}
        for p in self.providers:
            avail, plist = probes.get(p.id, (False, []))
            providers_out[p.id] = {
                "id": p.id,
                "name": p.name,
                "kind": p.kind,
                "services": list(p.services),
                "notes": p.notes,
                "enabled": bool(p.enabled),
                "available": bool(avail and p.enabled),
                "probe_ok": bool(avail),
                "force_state": p.force_state,
                "probes": [r.to_dict() for r in plist],
                "cost": p.cost.to_dict(),
                "priority": int(p.priority),
                "timeout_s": float(p.timeout_s),
                "net_hosts": list(p.net_hosts),
                "circuit": self.breaker.snapshot(p.id),
                "stats": copy.deepcopy(self._pstats(p.id)),
            }

        api_keys_cfg = self.cfg.get("api_keys") or {}
        key_info = {k: bool(str(api_keys_cfg.get(k) or "").strip()) for k in API_KEY_ENV}
        meta = self.cfg.get("_meta") or {}

        out = {
            "module": "ai_capability_gateway",
            "version": MODULE_VERSION,
            "generated_at": self._wall(),
            "budget": {
                "requested": requested,
                "resolved": resolved,
                "vram_free_mb": int(hw.vram_free_mb),
                "vram_cap_mb": {b: vram_cap_mb(b, hw, self.cfg) for b in BUDGETS},
            },
            "hardware": hw.to_dict(),
            "network": net.to_dict(),
            "config": {
                "config_path": meta.get("config_path"),
                "file_loaded": bool(meta.get("file_loaded")),
                "config_error": meta.get("config_error", ""),
                "network_probe_enabled": bool((self.cfg.get("network_probe") or {}).get("enabled", True)),
                "api_keys": key_info,
                "key_sources": dict(meta.get("key_sources") or {}),
                "circuit_breaker": {
                    "fail_threshold": self.breaker.fail_threshold,
                    "cooldown_s": self.breaker.cooldown_s,
                },
            },
            "services": services_out,
            "providers": providers_out,
            "stats": copy.deepcopy(self._stats),
            "asr_routing": self.resolve_asr_route(),
            "benchmark": self.first_run_benchmark_status(),
            "w56_router": self.w56_snapshot(),
            "llm_routing": self.llm_routing_snapshot(),
            "ai_scheme": {"version": AI_SCHEME_VERSION, "tasks": list(LLM_TASKS),
                          "task_labels": dict(LLM_TASK_LABELS), "hw_profiles": dict(HW_PROFILE_LABELS),
                          "summary": copy.deepcopy(AI_SCHEME_SUMMARY),
                          "matrix": {t: {b: {"prefer": list(LLM_SCHEME[t]["tiers"][b].get("prefer") or []),
                                             "disabled": list(LLM_SCHEME[t]["tiers"][b].get("disabled") or [])}
                                          for b in BUDGETS} for t in LLM_TASKS}},
        }
        return json_safe(out)

    # ---------------- W56 唯一能力路由（委托 capability_router_api；缺失/关闭时安全降级，不改既有路由与链） ----------------

    def _w56_hw_dict(self) -> Optional[Dict[str, Any]]:
        """把本网关缓存/探测到的 HardwareProfile 转成 dict（供 capability_router_api 复用，不重复探测）。"""
        try:
            return json.loads(json.dumps(self._ensure_hw().to_dict()))
        except Exception:
            return None

    def w56_route(self, req: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """W56 能力路由入口（契约 §2）：委托 capability_router_api.route；模块缺失/关闭返回 ok=False，调用方走旧路径。"""
        try:
            import capability_router_api as _w56cr  # type: ignore
        except Exception as e:
            return {"ok": False, "disabled": True, "error": "capability_router_api_unavailable: %s" % str(e)[:80]}
        try:
            return _w56cr.route(req if isinstance(req, dict) else {}, hw=self._w56_hw_dict())
        except Exception as e:
            return {"ok": False, "error": "w56_route_failed: %s: %s" % (type(e).__name__, str(e)[:120])}

    def w56_snapshot(self) -> Dict[str, Any]:
        """W56 底座快照（档位可达性/最大可达档/插件/启用标志；只读、无 Key 明文）。"""
        try:
            import capability_router_api as _w56cr  # type: ignore
        except Exception as e:
            return {"ok": False, "enabled": False, "error": "capability_router_api_unavailable: %s" % str(e)[:80]}
        try:
            st = _w56cr.models_status(hw=self._w56_hw_dict())
        except Exception as e:
            return {"ok": False, "error": "w56_snapshot_failed: %s: %s" % (type(e).__name__, str(e)[:120])}
        tiers: Dict[str, Any] = {}
        for k, v in (st.get("tiers") or {}).items():
            if not isinstance(v, dict):
                continue
            tiers[k] = {"reachable": bool(v.get("reachable")), "bottleneck": v.get("bottleneck"),
                        "blocked_by": list(v.get("blocked_by") or []), "model_id": v.get("model_id"),
                        "path": v.get("path"), "need_ram_gb": v.get("need_ram_gb"),
                        "need_vram_gb": v.get("need_vram_gb"), "need_disk_gb": v.get("need_disk_gb")}
        return {"ok": bool(st.get("ok")), "enabled": bool(_w56cr.is_enabled()),
                "version": getattr(_w56cr, "MODULE_VERSION", ""), "catalog_version": st.get("version"),
                "max_reachable_tier": st.get("max_reachable_tier"), "tiers": tiers,
                "gateway": {k: (st.get("gateway") or {}).get(k) for k in ("port", "online", "online_alt_available")},
                "route_api": "/api/ai/route", "catalog_api": "/api/models/catalog",
                "status_api": "/api/models/status", "hardware_api": "/api/hardware"}

    def set_budget_override(self, budget: Optional[str], persist: bool = False,
                            path: Optional[str] = None) -> Optional[str]:
        """设置/取消预算手动覆盖；persist=True 时写入配置文件（默认模块目录 gateway_config.json）。"""
        b = str(budget or "").strip().lower()
        if b in ("", "auto"):
            self.cfg["budget_override"] = None
        elif b in BUDGETS:
            self.cfg["budget_override"] = b
        else:
            raise UnknownBudgetError(f"未知预算档位: {budget!r}")
        if not persist:
            return None
        target = path or (self.cfg.get("_meta") or {}).get("config_path") or _default_config_path()
        return save_config(self.cfg, target)


# ---------------------------------------------------------------------------
# 13. 默认单例与命令行入口（只读探测，不启动任何推理）
# ---------------------------------------------------------------------------

_DEFAULT_GATEWAY: Optional[Gateway] = None
_DEFAULT_LOCK = threading.Lock()


def get_gateway() -> Gateway:
    """进程级默认网关（懒加载，首次访问才探测）。"""
    global _DEFAULT_GATEWAY
    if _DEFAULT_GATEWAY is None:
        with _DEFAULT_LOCK:
            if _DEFAULT_GATEWAY is None:
                _DEFAULT_GATEWAY = Gateway()
    return _DEFAULT_GATEWAY


def _main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = (args[0] if args else "status").lower()
    g = Gateway()
    if cmd in ("status", "json"):
        out = g.status(refresh=("--refresh" in args))
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "asr":
        # 用法：ai_capability_gateway.py asr [lang=auto] [budget=auto]
        lang = next((a.split("=", 1)[1] for a in args if a.startswith("lang=")), None)
        budget = next((a.split("=", 1)[1] for a in args if a.startswith("budget=")), "auto")
        print(json.dumps(g.resolve_asr_route(lang=lang, budget=budget), ensure_ascii=False, indent=2))
        return 0
    if cmd in ("llm", "route", "ai_scheme"):
        # 用法：ai_capability_gateway.py llm [task=console] [budget=auto] [online=1|0|] [free=1] [paid=1] [local=1] [lang=zh] [ts=1]
        def _kv(name: str, default: str = "") -> str:
            return next((a.split("=", 1)[1] for a in args if a.startswith(name + "=")), default)

        def _opt_bool(name: str) -> Optional[bool]:
            raw = _kv(name, "")
            return None if raw == "" else (raw.strip().lower() in ("1", "true", "yes", "on"))

        task = _kv("task", "console")
        budget = _kv("budget", "auto")
        out = g.resolve_llm_route(task, budget=budget, online=_opt_bool("online"), has_free_key=_opt_bool("free"),
                                  has_paid_key=_opt_bool("paid"), prefer_local=bool(_opt_bool("local")),
                                  lang=_kv("lang", "auto"), need_timestamps=bool(_opt_bool("ts")))
        if "--all" in args:
            out = {"budget": g.resolve_budget(budget), "routes": {t: g.resolve_llm_route(t, budget=budget) for t in LLM_TASKS}}
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    if cmd == "health":
        out = g.health_check()
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0 if out.get("ok") else 1
    if cmd == "chain":
        svc = args[1] if len(args) > 1 else "LYRIC_TEXT"
        b = args[2] if len(args) > 2 else "auto"
        for e in g.resolve_chain(svc, b):
            print(f"{e.id}\t{e.score:.4f}\t{e.reason}")
        return 0
    print("用法: python -X utf8 ai_capability_gateway.py [status|health|chain <SERVICE> <BUDGET>]")
    return 2


if __name__ == "__main__":
    sys.exit(_main())
