# -*- coding: utf-8 -*-
"""capability_router_api.py —— W56 共享契约底座：硬件探测 / 模型目录 / 模型状态 / 唯一能力路由 / 统一模型调用入口。

定位（契约：work/w56_contract/CONTRACT.md §1–§4）
------------------------------------------------
W56 所有子代理（S1 Skill / S2 歌词流程 / S4 降级 / S5 UI）**不得各自直连模型、各自 fallback**：
一律通过本模块选 provider / 档位，再通过 ``invoke_model``（内部复用 llm_lyric_bridge +
assistant_api._call_llm 既有调用路径）或网关调用模型。

对外 HTTP（app.py 最小补丁，均受 ``BM_W56_ROUTER`` 控制，默认 1；=0 时整体回滚旧路径）
----------------------------------------------------------------------------------
- ``GET  /api/hardware``       -> :func:`api_hardware`      （可用内存/可用显存/磁盘/后端/共享显存/网关可达/瓶颈）
- ``GET  /api/models/catalog`` -> :func:`api_catalog`       （4 主档 t0–t3 + 插件 plugins[] 真实预算/能力/来源）
- ``GET  /api/models/status``  -> :func:`api_models_status` （每模型 installed/deployed/running/state/downloadable + 档位可达性/bottleneck/need_*）
- ``POST /api/ai/route``       -> :func:`api_route`         （唯一能力路由：{task, need_json, need_vision, lang, context_tokens, speed_pref, budget, allow_gateway}）

Python 可调用（供 S1/S2/S4/S5 直接 import）
------------------------------------------
- :func:`probe_hardware` / :func:`catalog` / :func:`models_status` / :func:`route`
- :func:`invoke_model(task, messages, opts=None, call_fn=None)` —— 统一模型调用入口（route -> 依 fallback 逐个调用 -> 返回 content/attempts）
- :func:`is_enabled` / :func:`flag_value` —— feature flag（BM_W56_ROUTER 等）

配置热更新
----------
模型画像 / 预算 / 任务策略全部来自 ``w56_router_cfg.json``（路径可用 ``BM_W56_ROUTER_CFG`` 覆盖；默认与本模块同目录）。
按 mtime 热加载（改文件即生效，无需重启）；文件缺失/损坏 → 自动回落到内置 ``DEFAULT_CFG``（不抛异常）。
缺依赖（psutil / gateway / ai_ability_api / llm_lyric_bridge / assistant_api）一律优雅降级，不抛 500。

真实预算口径（契约 §4）
----------------------
运行时预算 = 权重 + KV(ctx) + 运行时开销 + 应用预留（浏览器/播放器/UI） + 并发余量（margin_gb）。
- CPU/内存路径：要求「可用内存」≥ total 预算，且「总内存」≥ 该模型最低整机档（cpu_path_min_ram_gb）。
- GPU 路径：要求「空闲显存」≥ gpu_vram_need_gb，且「可用内存」≥ ram_with_gpu_gb（运行时+应用预留）。
- 不可达时 tiers.t* 必给 bottleneck（ram|vram|disk|gateway）与 need_ram_gb / need_vram_gb / need_disk_gb。
- 8GB 机不自动推荐 9B（t2）；16GB 机 9B 仅独显 ≥8GB 或关闭并发余量（BM_W56_NO_MARGIN=1 / cfg.budget_model.disable_concurrency_margin）时可达；
  t3 仅 8091 网关在线、或 64GB+ 内存且 16GB+ 显存的整机级机器，或显式 allow_gateway 下的在线替代。
- 探测一律用「可用内存 / 空闲显存」，不用总量。
"""
from __future__ import annotations

import copy
import ctypes
import json
import os
import platform
import shutil
import socket
import subprocess
import sys
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

MODULE_VERSION = "w56-router-1.0"
CATALOG_VERSION = "w56-1.0"
CACHE_VER = "w56-cat-1"
_ROUTER_FLAG = "BM_W56_ROUTER"
try:
    import paths as _paths
    _MOD_DIR = _paths.project_root()
except Exception:
    _MOD_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCK = threading.RLock()
_HW_CACHE: Dict[str, Any] = {"at": 0.0, "hw": None}
_INV_CACHE: Dict[str, Any] = {"at": 0.0, "data": None}
_CFG_CACHE: Dict[str, Any] = {"path": "", "mtime": -1.0, "cfg": None, "loaded": False, "error": ""}

TASKS: Tuple[str, ...] = (
    "console_route", "lyric_select", "lyric_align", "lyric_proofread",
    "fuzzy_intent", "multimodal", "readonly_qa", "longmix_judge",
)
TIER_IDS: Tuple[str, ...] = ("t0", "t1", "t2", "t3")
PLUGIN_IDS: Tuple[str, ...] = ("lyric_rerank", "json_fallback", "multimodal", "tiny_readonly")
BACKENDS: Tuple[str, ...] = ("cuda", "rocm", "vulkan", "cpu", "npu")
DEFAULT_FLAGS: Dict[str, int] = {
    "BM_W56_ROUTER": 1, "BM_W56_LYRIC_FLOW": 1, "BM_W56_SKILLS": 1,  # W69 S5：歌词 AI 工作流 / Skills 路由默认开启
    "BM_W56_DEGRADE": 1, "BM_W56_TIER_UI": 1,
}

#: 契约要求的 catalog 条目字段（可多不可少；缺的由 _public_entry 补默认值）
REQUIRED_ENTRY_KEYS: Tuple[str, ...] = (
    "tier", "id", "model_id", "label", "weights_gb", "kv_gb", "runtime_gb", "app_reserve_gb",
    "min_ram_gb", "rec_ram_gb", "min_vram_gb", "disk_gb", "context", "quant", "license",
    "backend", "capabilities", "plugin", "source",
)

# ---------------------------------------------------------------------------
# 1. 默认配置（可被 w56_router_cfg.json 按 id 深度覆盖；不写死在逻辑里）
# ---------------------------------------------------------------------------
# 预算数字来源：契约 §1 表（权重+KV+运行时+应用预留），已逐项核对：
#   0.8B 0.5+0.3+0.3+1.5=2.6 | 2B 1.2+0.5+0.5+1.8=4.0 | 4B 2.6+1.0+0.6+2.0=6.2 | 9B 5.3+1.5+1.0+2.5=10.3
#   插件：Spark 1.65+0.4+0.4+1.2=3.65 | Qwen3-4B 2.3+0.8+0.6+1.8=5.5 | Gemma 2.9+0.6+0.5+2.0=6.0 | 0.8B 只读 0.5+0.2+0.3+1.5=2.5
DEFAULT_CFG: Dict[str, Any] = {
    "schema": 1,
    "version": CATALOG_VERSION,
    "cache_ver": CACHE_VER,
    "flags": dict(DEFAULT_FLAGS),
    "hardware": {
        "cache_ttl_s": 20.0,
        "inventory_cache_ttl_s": 5.0,
        "nvidia_smi_timeout_s": 2.0,
        "t0_2b_min_total_ram_gb": 12.0,
        "gpu_backends": ["cuda", "rocm"],
        "shared_gpu_max_gb": 8.0,
    },
    "budget_model": {
        "disable_concurrency_margin": False,
        "note": "预算 = 权重+KV+运行时开销+应用预留+并发余量(margin_gb)；关闭并发余量可让 16GB+9B 在 CPU 路径勉强可用（默认关闭）",
    },
    "gateway": {
        "port": 8091,
        "provider_id": "local_qwen4_35b",
        "host": "127.0.0.1",
        "candidates": ["local_qwen4_35b", "online_deepseek", "online_ling"],
        "high_end": {"ram_total_gb": 64.0, "vram_total_gb": 16.0},
        "note": "t3 网关档：8091 网关在线可达；或 64GB+ 内存且 16GB+ 显存整机本地托管；显式 allow_gateway 时可用 candidates 里的在线替代",
    },
    "invoke": {"max_tokens": 512, "temperature": 0.2, "timeout_local": 75.0, "timeout_online": 50.0},
    "tiers": [
        {
            "tier": "t0", "id": "t0", "variant": "0.8b", "model_id": "local_qwen35_0_8b",
            "label": "极低配 · Qwen3.5-0.8B（8GB 机默认）",
            "weights_gb": 0.5, "kv_gb": 0.3, "runtime_gb": 0.3, "app_reserve_gb": 1.5, "margin_gb": 0.3,
            "min_ram_gb": 2.6, "rec_ram_gb": 8.0, "min_vram_gb": 1.0,
            "gpu_vram_need_gb": 1.0, "ram_with_gpu_gb": 1.8, "vram_optional": True,
            "cpu_ok": True, "cpu_path_min_ram_gb": 4.0,
            "disk_gb": 0.6, "context": 8192, "quant": "Q4_K_M", "license": "Apache-2.0",
            "backend": ["cpu", "cuda"],
            "capabilities": ["readonly_qa", "fuzzy_intent", "console_route", "json"],
            "plugin": False, "source": "local_llama_server", "speed": "fast", "priority": 10,
            "serve": {"port": 18201, "managed": True, "autostart": True, "file": "Qwen3.5-0.8B-Q4_K_M.gguf"},
            "note": "只读问答/简单路由/兜底；不做重写操作；0.8B 不用于找词（29-case 17 正确/8 错版）",
            "variants": [
                {
                    "tier": "t0", "id": "t0", "variant": "2b", "model_id": "local_qwen35_2b",
                    "label": "极低配 · Qwen3.5-2B（16GB 机默认）",
                    "weights_gb": 1.2, "kv_gb": 0.5, "runtime_gb": 0.5, "app_reserve_gb": 1.8, "margin_gb": 0.4,
                    "min_ram_gb": 4.0, "rec_ram_gb": 16.0, "min_vram_gb": 1.8,
                    "gpu_vram_need_gb": 1.8, "ram_with_gpu_gb": 2.3, "vram_optional": True,
                    "cpu_ok": True, "cpu_path_min_ram_gb": 12.0,
                    "disk_gb": 1.3, "context": 16384, "quant": "Q4_K_M", "license": "Apache-2.0",
                    "backend": ["cpu", "cuda"],
                    "capabilities": ["readonly_qa", "fuzzy_intent", "console_route", "json",
                                     "lyric_select", "lyric_align", "lyric_proofread"],
                    "plugin": False, "source": "local_llama_server", "speed": "fast", "priority": 20,
                    "serve": {"port": 18103, "managed": True, "autostart": True, "file": "Qwen3.5-2B-Q4_K_M.gguf"},
                    "note": "16GB 机默认（自动二选一）；控制台 82.8 B / 找词 21-4-4（F1 0.8138）；8GB 机不常驻（改 0.8B）",
                },
            ],
        },
        {
            "tier": "t1", "id": "t1", "model_id": "local_qwen35_4b",
            "label": "标准档 · Qwen3.5-4B",
            "weights_gb": 2.6, "kv_gb": 1.0, "runtime_gb": 0.6, "app_reserve_gb": 2.0, "margin_gb": 0.6,
            "min_ram_gb": 6.2, "rec_ram_gb": 16.0, "min_vram_gb": 3.5,
            "gpu_vram_need_gb": 3.5, "ram_with_gpu_gb": 2.6, "vram_optional": True,
            "cpu_ok": True, "cpu_path_min_ram_gb": 12.0,
            "disk_gb": 2.8, "context": 16384, "quant": "Q4_K_M", "license": "Apache-2.0",
            "backend": ["cpu", "cuda"],
            "capabilities": ["console_route", "fuzzy_intent", "lyric_select", "lyric_align",
                             "lyric_proofread", "readonly_qa", "json", "longmix_judge"],
            "plugin": False, "source": "local_llama_server", "speed": "medium", "priority": 30,
            "serve": {"port": 18102, "managed": True, "autostart": True, "file": "Qwen3.5-4B-Q4_K_M.gguf"},
            "note": "控制台/意图路由/歌词工作流主力（控制台 95.0 A+）；16GB 可用；8GB 仅短上下文/关重任务，不推荐常驻",
        },
        {
            "tier": "t2", "id": "t2", "model_id": "local_qwen35_9b",
            "label": "高配档 · Qwen3.5-9B",
            "weights_gb": 5.3, "kv_gb": 1.5, "runtime_gb": 1.0, "app_reserve_gb": 2.5, "margin_gb": 1.0,
            "min_ram_gb": 10.3, "rec_ram_gb": 32.0, "min_vram_gb": 8.0,
            "gpu_vram_need_gb": 8.0, "ram_with_gpu_gb": 3.5, "vram_optional": False,
            "cpu_ok": True, "cpu_path_min_ram_gb": 32.0, "cpu_path_min_ram_tight_gb": 16.0,
            "disk_gb": 5.7, "context": 16384, "quant": "Q4_K_M", "license": "Apache-2.0",
            "backend": ["cpu", "cuda"],
            "capabilities": ["console_route", "fuzzy_intent", "lyric_select", "lyric_align",
                             "lyric_proofread", "readonly_qa", "json", "longmix_judge", "long_context"],
            "plugin": False, "source": "local_llama_server", "speed": "slow", "priority": 40,
            "serve": {"port": 18104, "managed": True, "autostart": True, "file": "Qwen3.5-9B-Q4_K_M.gguf"},
            "note": "本地全能/长混剪复杂仲裁；16GB 仅独显≥8GB 或关闭并发预留时可用；8GB 不可达",
        },
        {
            "tier": "t3", "id": "t3", "model_id": "local_qwen4_35b",
            "label": "网关档 · Qwen4-35B-A3B（千问四 A35B）",
            "weights_gb": 0.0, "kv_gb": 0.0, "runtime_gb": 0.0, "app_reserve_gb": 0.0, "margin_gb": 0.0,
            "min_ram_gb": 64.0, "rec_ram_gb": 128.0, "min_vram_gb": 16.0,
            "gpu_vram_need_gb": 16.0, "ram_with_gpu_gb": 0.0, "vram_optional": False,
            "cpu_ok": False, "cpu_path_min_ram_gb": 64.0,
            "disk_gb": 20.0, "context": 32768, "quant": "gateway", "license": "见网关模型卡",
            "backend": ["gateway"], "gateway": True, "local_usable": False,
            "capabilities": ["console_route", "fuzzy_intent", "lyric_select", "lyric_align",
                             "lyric_proofread", "readonly_qa", "json", "longmix_judge", "long_context", "gateway"],
            "plugin": False, "source": "external_gateway", "speed": "slow", "priority": 50,
            "serve": {"port": 8091, "managed": False, "autostart": False, "file": "", "external": True},
            "note": "8091 网关/在线（D:\\AI\\ctl\\ai_ctl.py 管理，面板不启停）；不标普通本地可用；普通机器只展示锁定与升级说明",
        },
    ],
    "plugins": [
        {
            "tier": "plugin", "id": "lyric_rerank", "plugin": True, "model_id": "local_spark_1_7b",
            "label": "插件 · Spark-X2.6-1.7B（找词/候选重排）",
            "weights_gb": 1.65, "kv_gb": 0.4, "runtime_gb": 0.4, "app_reserve_gb": 1.2, "margin_gb": 0.4,
            "min_ram_gb": 3.65, "rec_ram_gb": 16.0, "min_vram_gb": 2.2,
            "gpu_vram_need_gb": 2.2, "ram_with_gpu_gb": 1.8, "vram_optional": True,
            "cpu_ok": True, "cpu_path_min_ram_gb": 12.0,
            "disk_gb": 1.8, "context": 8192, "quant": "Q4_K_M", "license": "Apache-2.0",
            "backend": ["cpu", "cuda"],
            "capabilities": ["lyric_select", "lyric_rerank", "lyric_proofread"],
            "source": "local_llama_server", "speed": "fast", "priority": 25,
            "serve": {"port": 18205, "managed": False, "autostart": False, "file": "Spark-X2.6-1.7B-Q4_K_M.gguf"},
            "note": "1–2B 找词最强（29-case 24 正确/1 错版，F1 0.8671）；控制台 69.6 C 不用于工具调用；不进主档默认路由，需手动起 18205 服务后才会被路由选中",
        },
        {
            "tier": "plugin", "id": "json_fallback", "plugin": True, "model_id": "local_qwen3_4b",
            "label": "插件 · Qwen3-4B-Instruct-2507（JSON 安全回退）",
            "weights_gb": 2.3, "kv_gb": 0.8, "runtime_gb": 0.6, "app_reserve_gb": 1.8, "margin_gb": 0.5,
            "min_ram_gb": 5.5, "rec_ram_gb": 16.0, "min_vram_gb": 3.3,
            "gpu_vram_need_gb": 3.3, "ram_with_gpu_gb": 2.4, "vram_optional": True,
            "cpu_ok": True, "cpu_path_min_ram_gb": 12.0,
            "disk_gb": 2.5, "context": 16384, "quant": "Q4_K_M", "license": "Apache-2.0",
            "backend": ["cpu", "cuda"],
            "capabilities": ["json", "console_route", "fuzzy_intent", "lyric_select", "lyric_proofread",
                             "lyric_align", "readonly_qa"],
            "source": "local_llama_server", "speed": "medium", "priority": 22,
            "serve": {"port": 18101, "managed": True, "autostart": True, "file": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"},
            "note": "旧 4B 基线：控制台 90.7 A / 安全 100 / 违规 1；需要强 JSON 且 t1 不可达时使用；与 Qwen2.5-1.5B 共用 18101",
        },
        {
            "tier": "plugin", "id": "multimodal", "plugin": True, "model_id": "ext_gemma4_e2b",
            "label": "插件 · Gemma-4-E2B（多模态可选）",
            "weights_gb": 2.9, "kv_gb": 0.6, "runtime_gb": 0.5, "app_reserve_gb": 2.0, "margin_gb": 0.5,
            "min_ram_gb": 6.0, "rec_ram_gb": 16.0, "min_vram_gb": 3.8,
            "gpu_vram_need_gb": 3.8, "ram_with_gpu_gb": 2.5, "vram_optional": True,
            "cpu_ok": True, "cpu_path_min_ram_gb": 16.0,
            "disk_gb": 3.1, "context": 8192, "quant": "Q4_K_M", "license": "Gemma Terms of Use",
            "backend": ["cpu", "cuda"],
            "capabilities": ["multimodal", "vision"],
            "source": "local_llama_server", "speed": "medium", "priority": 24,
            "serve": {"port": 18204, "managed": True, "autostart": True, "file": "gemma-4-E2B-it-Q4_K_M.gguf"},
            "note": "多模态可选，默认不进路由；仅 task=multimodal / need_vision=true 时考虑（29-case 21 正确但 3 次格式失败；控制台 68.6 C）",
        },
        {
            "tier": "plugin", "id": "tiny_readonly", "plugin": True, "model_id": "local_qwen35_0_8b",
            "label": "插件 · Qwen3.5-0.8B（只读短上下文）",
            "weights_gb": 0.5, "kv_gb": 0.2, "runtime_gb": 0.3, "app_reserve_gb": 1.5, "margin_gb": 0.2,
            "min_ram_gb": 2.5, "rec_ram_gb": 8.0, "min_vram_gb": 1.0,
            "gpu_vram_need_gb": 1.0, "ram_with_gpu_gb": 1.8, "vram_optional": True,
            "cpu_ok": True, "cpu_path_min_ram_gb": 4.0,
            "disk_gb": 0.6, "context": 4096, "quant": "Q4_K_M", "license": "Apache-2.0",
            "backend": ["cpu", "cuda"],
            "capabilities": ["readonly_qa", "fuzzy_intent"],
            "source": "local_llama_server", "speed": "fast", "priority": 12,
            "serve": {"port": 18201, "managed": True, "autostart": True, "file": "Qwen3.5-0.8B-Q4_K_M.gguf"},
            "note": "与 t0 0.8B 同一模型文件；插件位只读/短上下文（4K）；不用于找词/写操作",
        },
    ],
    "task_policies": {
        "console_route": {
            "caps": ["console_route"], "need_json_default": False, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 4096,
            "prefer": [
                {"ref": "t0", "when": {"budget_in": ["eco"]}},
                {"ref": "t2", "when": {"budget_in": ["quality"]}},
                {"ref": "t1"},
                {"ref": "plugin:json_fallback", "when": {"need_json": True}},
                {"ref": "t0"},
                {"ref": "plugin:json_fallback"},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "rule"},
            ],
            "note": "控制台/意图路由：t1 4B 主力；eco 优先 t0(2B/0.8B)；quality 优先 t2；需要强 JSON 且 t1 不可达 → json_fallback 插件；t3 仅 allow_gateway",
        },
        "lyric_select": {
            "caps": ["lyric_select"], "need_json_default": False, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 8192,
            "prefer": [
                {"ref": "t0", "when": {"budget_in": ["eco"]}},
                {"ref": "t2", "when": {"budget_in": ["quality"]}},
                {"ref": "plugin:lyric_rerank"},
                {"ref": "t1"},
                {"ref": "t0"},
                {"ref": "plugin:json_fallback", "when": {"need_json": True}},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "rule"},
            ],
            "note": "找词/选版：lyric_rerank 插件（Spark-1.7B，找词最强）可用时优先作候选重排；否则 t1→t0(2B)；8GB 无找词模型 → rule（程序化管线）",
        },
        "lyric_align": {
            "caps": ["lyric_align"], "need_json_default": True, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 8192,
            "prefer": [
                {"ref": "t0", "when": {"budget_in": ["eco"]}},
                {"ref": "t2", "when": {"budget_in": ["quality"]}},
                {"ref": "t1"},
                {"ref": "t0"},
                {"ref": "plugin:json_fallback", "when": {"need_json": True}},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "rule"},
            ],
            "note": "打轴（强制 JSON：只出 candidate_id/line_index/anchor/confidence）；小模型失败块由宿主回退程序化",
        },
        "lyric_proofread": {
            "caps": ["lyric_proofread"], "need_json_default": True, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 8192,
            "prefer": [
                {"ref": "t0", "when": {"budget_in": ["eco"]}},
                {"ref": "t2", "when": {"budget_in": ["quality"]}},
                {"ref": "t1"},
                {"ref": "plugin:json_fallback"},
                {"ref": "plugin:lyric_rerank"},
                {"ref": "t0"},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "rule"},
            ],
            "note": "校对：t1 4B 主力；Qwen3-4B（安全 100/违规 1，JSON 最稳）作回退",
        },
        "fuzzy_intent": {
            "caps": ["fuzzy_intent"], "need_json_default": True, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 2048,
            "prefer": [
                {"ref": "t0", "when": {"budget_in": ["eco"]}},
                {"ref": "t2", "when": {"budget_in": ["quality"]}},
                {"ref": "t1"},
                {"ref": "t0"},
                {"ref": "plugin:json_fallback"},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "rule"},
            ],
            "note": "模糊意图（如「五彩斑斓的黑」「看 MV」）：短 JSON 分类；2B/4B 足够，8GB 回落 0.8B（弱但只读/澄清）",
        },
        "multimodal": {
            "caps": ["vision"], "need_json_default": False, "need_vision_default": True,
            "allow_gateway_default": False, "context_default": 4096,
            "prefer": [
                {"ref": "plugin:multimodal"},
                {"ref": "rule"},
            ],
            "note": "多模态：仅 multimodal 插件（Gemma-4-E2B，需视觉能力）；插件不可用 → rule（程序化/OCR/人工）",
        },
        "readonly_qa": {
            "caps": ["readonly_qa"], "need_json_default": False, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 2048,
            "prefer": [
                {"ref": "t0"},
                {"ref": "plugin:tiny_readonly"},
                {"ref": "t1"},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "rule"},
            ],
            "note": "只读问答：t0（0.8B/2B）优先；t1 仅在 t0 不可达时；不用于写操作",
        },
        "longmix_judge": {
            "caps": ["longmix_judge"], "need_json_default": True, "need_vision_default": False,
            "allow_gateway_default": False, "context_default": 16384,
            "prefer": [
                {"ref": "t2"},
                {"ref": "t3", "when": {"allow_gateway": True}},
                {"ref": "t1"},
                {"ref": "rule"},
            ],
            "note": "长混剪/复杂仲裁：t2 9B 本地首选 → t3 网关（需 allow_gateway）→ t1 4B 降级（难例弃答多）→ rule（程序化分段，不硬编）",
        },
    },
}


# ---------------------------------------------------------------------------
# 2. 小工具
# ---------------------------------------------------------------------------

def _truthy(v: Any, default: bool = False) -> bool:
    if v is None:
        return bool(default)
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v).strip().lower()
    if s == "":
        return bool(default)
    return s in ("1", "true", "yes", "on", "y", "enable", "enabled")


def _int(v: Any, default: int = 0) -> int:
    try:
        if v is None or v == "":
            return int(default)
        return int(float(v))
    except Exception:
        return int(default)


def _f(v: Any, default: float = 0.0) -> float:
    try:
        if v is None or v == "":
            return float(default)
        return float(v)
    except Exception:
        return float(default)


def _port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(max(0.05, float(timeout)))
    try:
        return s.connect_ex((str(host or "127.0.0.1"), int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _arch() -> str:
    m = str(platform.machine() or "").strip().lower()
    return {"amd64": "x86_64", "x64": "x86_64", "x86": "x86", "i386": "x86", "i686": "x86",
            "arm64": "arm64", "aarch64": "arm64", "arm": "arm"}.get(m, m or "unknown")


def _mem_info_mb() -> Tuple[float, float]:
    """返回 (物理内存总MB, 可用物理内存MB)；psutil → ctypes → /proc/meminfo；全失败 (0, 0)。"""
    try:
        import psutil  # type: ignore
        vm = psutil.virtual_memory()
        return float(vm.total) / 1048576.0, float(vm.available) / 1048576.0
    except Exception:
        pass
    if os.name == "nt":
        try:
            class _MSX(ctypes.Structure):
                _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                            ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                            ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                            ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                            ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]
            st = _MSX()
            st.dwLength = ctypes.sizeof(_MSX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(st)):
                return float(st.ullTotalPhys) / 1048576.0, float(st.ullAvailPhys) / 1048576.0
        except Exception:
            pass
    try:
        total_kb = avail_kb = 0.0
        with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("MemTotal:"):
                    total_kb = float(line.split()[1])
                elif line.startswith("MemAvailable:"):
                    avail_kb = float(line.split()[1])
        if total_kb > 0:
            return total_kb / 1024.0, max(0.0, avail_kb / 1024.0)
    except Exception:
        pass
    return 0.0, 0.0


def _cpu_name() -> str:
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


def _models_dir(cfg: Optional[Dict[str, Any]] = None) -> str:
    try:
        import ai_ability_api as _ab  # type: ignore
        d = str(getattr(_ab, "MODELS_DIR", "") or "")
        if d:
            return d
    except Exception:
        pass
    return os.environ.get("BM_AI_MODELS_DIR") or r"D:\AI\models_small"


def _disk_probe(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    d = _models_dir(cfg)
    probe = d
    while probe and not os.path.exists(probe):
        parent = os.path.dirname(probe)
        if not parent or parent == probe:
            probe = ""
            break
        probe = parent
    if not probe:
        probe = _MOD_DIR
    try:
        u = shutil.disk_usage(probe)
        return {"free_gb": round(float(u.free) / float(1 << 30), 2),
                "total_gb": round(float(u.total) / float(1 << 30), 2),
                "dir": probe, "models_dir": d, "models_dir_exists": bool(d and os.path.exists(d))}
    except Exception as e:
        return {"free_gb": None, "dir": probe, "models_dir": d, "error": str(e)[:80]}


def _gpu_cache_info() -> Dict[str, Any]:
    """只读解析生产 hw_cache.json 里的 GPU 列表（仅用于 iGPU/共享显存估算与无 nvidia-smi 时的 GPU 名）。"""
    out: Dict[str, Any] = {"dgpu": [], "igpu": [], "npu": [], "cache_found": False}
    p = os.environ.get("BM_W56_HW_CACHE") or os.path.join(_MOD_DIR, "hw_cache.json")
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        info = (d or {}).get("info") if isinstance(d, dict) else None
        for g in ((info or {}).get("gpus") or []):
            if not isinstance(g, dict):
                continue
            kind = str(g.get("kind") or "").lower()
            name = str(g.get("name") or "")
            low = name.lower()
            if "npu" in kind or "npu" in low:
                out["npu"].append({"name": name, "kind": kind})
            elif kind.startswith("dgpu") or "nvidia" in kind or "geforce" in low or "rtx" in low:
                out["dgpu"].append({"name": name, "kind": kind})
            elif kind.startswith("igpu") or "amd" in kind or "intel" in kind or "radeon" in low or "intel" in low:
                out["igpu"].append({"name": name, "kind": kind})
        out["cache_found"] = True
    except Exception:
        pass
    return out


# ---------------------------------------------------------------------------
# 3. Feature flag / 配置热加载
# ---------------------------------------------------------------------------

def cfg_path() -> str:
    return os.environ.get("BM_W56_ROUTER_CFG") or os.path.join(_MOD_DIR, "w56_router_cfg.json")


def _list_key(lst: Any) -> Optional[str]:
    if not isinstance(lst, list) or not lst:
        return None
    if not all(isinstance(x, dict) for x in lst):
        return None
    for k in ("id", "tier"):
        if all(k in x for x in lst):
            vals = [str(x.get(k)) for x in lst]
            if len(set(vals)) == len(vals):
                return k
    return None


def _merge_cfg(base: Any, over: Any) -> Any:
    """深度合并配置：dict 递归；元素带唯一 id/tier 的 list 按 key 合并（可只覆盖某一项）；其它替换。"""
    if isinstance(base, dict) and isinstance(over, dict):
        out = copy.deepcopy(base)
        for k, v in over.items():
            if k in out and isinstance(out[k], dict) and isinstance(v, dict):
                out[k] = _merge_cfg(out[k], v)
            elif (k in out and isinstance(out[k], list) and isinstance(v, list)
                  and _list_key(out[k]) and all(isinstance(x, dict) for x in v)):
                # 以基础列表的 key（id 优先）匹配覆盖项；覆盖项缺 id 时用 tier 兜底（如 {"tier":"t1", ...}）
                key = _list_key(out[k])
                merged = copy.deepcopy(out[k])
                idx = {str(x.get(key)): i for i, x in enumerate(merged)}
                for item in v:
                    kk = item.get(key)
                    if kk is None and key == "id":
                        kk = item.get("tier")
                    if kk is not None and str(kk) in idx:
                        merged[idx[str(kk)]] = _merge_cfg(merged[idx[str(kk)]], item)
                    else:
                        merged.append(copy.deepcopy(item))
                out[k] = merged
            else:
                out[k] = copy.deepcopy(v)
        return out
    return copy.deepcopy(over)


def load_cfg(force: bool = False) -> Dict[str, Any]:
    """加载配置（mtime 热更新；缺失/损坏 → 内置默认；不抛异常）。"""
    p = cfg_path()
    try:
        mt = os.path.getmtime(p)
    except Exception:
        mt = -1.0
    with _LOCK:
        c = _CFG_CACHE
        if not force and c.get("cfg") is not None and c.get("path") == p and c.get("mtime") == mt:
            return c["cfg"]
        cfg = copy.deepcopy(DEFAULT_CFG)
        loaded = False
        err = ""
        if mt >= 0:
            try:
                with open(p, "r", encoding="utf-8") as f:
                    over = json.load(f)
                if isinstance(over, dict):
                    cfg = _merge_cfg(cfg, over)
                    loaded = True
                else:
                    err = "config_not_object"
            except Exception as e:
                err = "%s: %s" % (type(e).__name__, str(e)[:80])
        cfg["_loaded"] = loaded
        cfg["_error"] = err
        _normalize_budgets(cfg)
        c.update({"path": p, "mtime": mt, "cfg": cfg, "loaded": loaded, "error": err})
        return cfg


def _normalize_budgets(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """预算口径统一：本地档/插件的 min_ram_gb 恒等于 权重+KV+运行时+应用预留（契约 §4）。
    热更新预算请改分量（weights_gb/kv_gb/runtime_gb/app_reserve_gb/margin_gb/cpu_path_min_ram_gb 等），min_ram_gb 由分量推导。"""
    def _one(e: Any) -> None:
        if not isinstance(e, dict) or e.get("gateway"):
            return
        if any(k in e for k in ("weights_gb", "kv_gb", "runtime_gb", "app_reserve_gb")):
            e["min_ram_gb"] = round(_f(e.get("weights_gb")) + _f(e.get("kv_gb")) + _f(e.get("runtime_gb"))
                                    + _f(e.get("app_reserve_gb")), 2)
    for e in cfg.get("tiers") or []:
        _one(e)
        for v in (e.get("variants") or []):
            _one(v)
    for p in cfg.get("plugins") or []:
        _one(p)
    return cfg


def default_config() -> Dict[str, Any]:
    """内置默认配置的深拷贝（构建发布用 w56_router_cfg.json 即此内容）。"""
    cfg = copy.deepcopy(DEFAULT_CFG)
    _normalize_budgets(cfg)
    return _finalize_catalog_cfg(cfg)


def _finalize_catalog_cfg(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """给 t0 主条目补 variants / alt_model_ids（配置里只存非主变体 2B；对外目录由 catalog() 拼出 0.8B+2B）。"""
    for e in cfg.get("tiers") or []:
        if e.get("tier") == "t0":
            vs = _t0_variants(cfg)
            primary = vs[0] if vs else {}
            e["variants"] = [copy.deepcopy(v) for v in vs[1:]]
            e["alt_model_ids"] = [str(v.get("model_id")) for v in vs[1:] if v.get("model_id") != primary.get("model_id")]
    return cfg


def flag_value(name: str, cfg: Optional[Dict[str, Any]] = None) -> int:
    """feature flag：env 优先 > 配置 flags > 内置默认（1/0）。"""
    key = str(name or "").strip()
    if not key:
        return 0
    default = DEFAULT_FLAGS.get(key, 0)
    if cfg is None:
        try:
            cfg = load_cfg()
        except Exception:
            cfg = None
    if isinstance(cfg, dict):
        try:
            default = int((cfg.get("flags") or {}).get(key, default))
        except Exception:
            pass
    v = os.environ.get(key)
    if v is None or str(v).strip() == "":
        return 1 if default else 0
    return 1 if str(v).strip().lower() in ("1", "true", "yes", "on", "y") else 0


def flags_snapshot(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, int]:
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    return {k: flag_value(k, cfg) for k in DEFAULT_FLAGS}


def is_enabled(cfg: Optional[Dict[str, Any]] = None) -> bool:
    """BM_W56_ROUTER（默认 1）；=0 时所有 W56 路由出口回滚旧路径。"""
    return flag_value(_ROUTER_FLAG, cfg) == 1


def _tight_mode(cfg: Dict[str, Any]) -> bool:
    """关闭并发余量（BM_W56_NO_MARGIN=1 或 cfg.budget_model.disable_concurrency_margin）。"""
    if _truthy(os.environ.get("BM_W56_NO_MARGIN"), False):
        return True
    return _truthy((cfg.get("budget_model") or {}).get("disable_concurrency_margin"), False)


# ---------------------------------------------------------------------------
# 4. 目录条目读取
# ---------------------------------------------------------------------------

def _tier_entry(cfg: Dict[str, Any], tid: str) -> Optional[Dict[str, Any]]:
    for e in cfg.get("tiers") or []:
        if isinstance(e, dict) and str(e.get("tier") or e.get("id") or "") == tid:
            return e
    return None


def _find_plugin(cfg: Dict[str, Any], plugin_id: str) -> Optional[Dict[str, Any]]:
    for p in cfg.get("plugins") or []:
        if isinstance(p, dict) and str(p.get("id") or "") == plugin_id:
            return p
    return None


def _norm_variant(v: Any) -> str:
    s = str(v or "").strip().lower().replace("_", "").replace("-", "").replace(".", "")
    if s in ("08b", "8b", "08", "08bq4", "tiny"):
        return "0.8b"
    if s in ("2b", "2", "20b"):
        return "2b"
    return str(v or "").strip().lower()


def _t0_variants(cfg: Dict[str, Any]) -> List[Dict[str, Any]]:
    t0 = _tier_entry(cfg, "t0")
    if not isinstance(t0, dict):
        return []
    v08 = {k: v for k, v in t0.items() if k not in ("variants", "alt_model_ids")}
    v08["tier"] = "t0"
    v08["id"] = "t0"
    v08["variant"] = _norm_variant(v08.get("variant") or "0.8b")
    out = [v08]
    seen = {v08["variant"]}
    for v in (t0.get("variants") or []):
        if isinstance(v, dict):
            vv = copy.deepcopy(v)
            vv["tier"] = "t0"
            vv.setdefault("id", "t0")
            vv["variant"] = _norm_variant(vv.get("variant") or "2b")
            if vv["variant"] in seen or str(vv.get("model_id")) == str(v08.get("model_id")):
                continue
            seen.add(vv["variant"])
            out.append(vv)
    return out


def _t0_auto_variant(hw: Dict[str, Any], cfg: Dict[str, Any]) -> str:
    thr = _f((cfg.get("hardware") or {}).get("t0_2b_min_total_ram_gb"), 12.0)
    return "2b" if _f(hw["ram"]["total_gb"]) >= thr else "0.8b"


def _t0_variant_order(variants: List[Dict[str, Any]], hw: Dict[str, Any], cfg: Dict[str, Any],
                      explicit: Optional[str]) -> List[Dict[str, Any]]:
    by = {str(v.get("variant")): v for v in variants}
    if not by:
        return []
    first = _norm_variant(explicit) if explicit else ""
    if first not in by:
        first = _t0_auto_variant(hw, cfg)
    if first not in by:
        first = list(by.keys())[0]
    return [by[first]] + [by[k] for k in by if k != first]


def _model_specs(cfg: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    out: Dict[str, Dict[str, Any]] = {}
    for e in cfg.get("tiers") or []:
        if not isinstance(e, dict):
            continue
        if e.get("tier") == "t0":
            for v in _t0_variants(cfg):
                out.setdefault(str(v.get("model_id") or ""), v)
        else:
            out.setdefault(str(e.get("model_id") or ""), e)
    for p in cfg.get("plugins") or []:
        if isinstance(p, dict):
            out.setdefault(str(p.get("model_id") or ""), p)
    out.pop("", None)
    return out


def _public_entry(e: Dict[str, Any], plugin: Optional[bool] = None) -> Dict[str, Any]:
    d = copy.deepcopy(e)
    d.setdefault("tier", "plugin" if (plugin if plugin is not None else d.get("plugin")) else "t0")
    d.setdefault("id", d.get("model_id") or "")
    d.setdefault("label", d.get("model_id") or d.get("id") or "")
    d.setdefault("weights_gb", 0.0)
    d.setdefault("kv_gb", 0.0)
    d.setdefault("runtime_gb", 0.0)
    d.setdefault("app_reserve_gb", 0.0)
    d.setdefault("min_ram_gb", round(_f(d.get("weights_gb")) + _f(d.get("kv_gb")) + _f(d.get("runtime_gb"))
                                     + _f(d.get("app_reserve_gb")), 2))
    d.setdefault("rec_ram_gb", 0.0)
    d.setdefault("min_vram_gb", 0.0)
    d.setdefault("disk_gb", 0.0)
    d.setdefault("context", 0)
    d.setdefault("quant", "")
    d.setdefault("license", "")
    d.setdefault("backend", ["cpu"])
    d.setdefault("capabilities", [])
    d.setdefault("source", "")
    if plugin is not None:
        d["plugin"] = bool(plugin)
    else:
        d.setdefault("plugin", False)
    for k in REQUIRED_ENTRY_KEYS:
        if k not in d:
            d[k] = None
    return d


# ---------------------------------------------------------------------------
# 5. 硬件探测（可用内存 / 空闲显存 / 磁盘 / 后端 / 共享显存 / 网关）
# ---------------------------------------------------------------------------

def _hw_brief(hw: Dict[str, Any]) -> Dict[str, Any]:
    return {"ram": {"total_gb": hw["ram"]["total_gb"], "avail_gb": hw["ram"]["avail_gb"]},
            "vram": {"total_gb": hw["vram"]["total_gb"], "free_gb": hw["vram"]["free_gb"]},
            "gpu": dict(hw.get("gpu") or {}), "shared_gpu_gb": hw.get("shared_gpu_gb", 0.0),
            "disk_free_gb": (hw.get("disk") or {}).get("models_free_gb"),
            "ram_total_gb": hw["ram"]["total_gb"], "ram_avail_gb": hw["ram"]["avail_gb"],
            "vram_total_gb": hw["vram"]["total_gb"], "vram_free_gb": hw["vram"]["free_gb"]}


def _norm_hw(raw: Any, cfg: Optional[Dict[str, Any]] = None, source: Optional[str] = None) -> Dict[str, Any]:
    """把探测结果 / 网关硬件画像 / mock dict 归一化成 /api/hardware 形状（幂等）。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    if isinstance(raw, dict) and raw.get("_w56_norm"):
        return raw
    if not isinstance(raw, dict):
        return probe_hardware(cfg=cfg)
    src = source or str(raw.get("source") or "mock")
    ram_in = raw.get("ram") if isinstance(raw.get("ram"), dict) else None
    vram_in = raw.get("vram") if isinstance(raw.get("vram"), dict) else None
    gpu_in = raw.get("gpu") if isinstance(raw.get("gpu"), dict) else None
    cpu_in = raw.get("cpu") if isinstance(raw.get("cpu"), dict) else None
    disk_in = raw.get("disk") if isinstance(raw.get("disk"), dict) else None

    def gb_mb(v: Any) -> float:
        return round(_f(v) / 1024.0, 2)

    if ram_in is not None:
        ram_total = round(_f(ram_in.get("total_gb")), 2)
        ram_avail = round(_f(ram_in.get("avail_gb")), 2)
    else:
        ram_total = gb_mb(raw.get("ram_total_mb"))
        ram_avail = gb_mb(raw.get("ram_avail_mb"))
    if vram_in is not None:
        vram_total = round(_f(vram_in.get("total_gb") if vram_in.get("total_gb") is not None else vram_in.get("total")), 2)
        vram_free = round(_f(vram_in.get("free_gb") if vram_in.get("free_gb") is not None else vram_in.get("free")), 2)
    else:
        vram_total = gb_mb(raw.get("vram_total_mb"))
        vram_free = gb_mb(raw.get("vram_free_mb"))
    if vram_free > vram_total and vram_total > 0:
        vram_free = vram_total
    backend = str((gpu_in or {}).get("backend") or "").strip().lower()
    gpu_name = str((gpu_in or {}).get("name") or raw.get("gpu_name") or "")
    if not backend:
        backend = "cuda" if (bool(raw.get("has_nvidia")) or vram_total > 0) else "cpu"
    if backend not in BACKENDS:
        backend = "cpu"
    if vram_total > 0 and backend == "cpu":
        backend = "cuda"
    cpu = {"name": str((cpu_in or {}).get("name") or raw.get("cpu_name") or ""),
           "cores": _int((cpu_in or {}).get("cores") or raw.get("cpu_logical") or raw.get("cpu_cores"),
                         os.cpu_count() or 1),
           "arch": str((cpu_in or {}).get("arch") or raw.get("arch") or _arch())}
    if disk_in is not None:
        df = disk_in.get("models_free_gb", disk_in.get("free_gb"))
        disk_free = None if df is None else round(_f(df), 2)
        disk_dir = str(disk_in.get("models_dir") or disk_in.get("dir") or "")
    else:
        dp = _disk_probe(cfg)
        disk_free = None if dp.get("free_gb") is None else round(_f(dp.get("free_gb")), 2)
        disk_dir = str(dp.get("dir") or "")
    gw_in = raw.get("gateway") if isinstance(raw.get("gateway"), dict) else None
    if gw_in is not None and gw_in.get("online") is not None:
        gw_obj = {"port": _int(gw_in.get("port"), _int((cfg.get("gateway") or {}).get("port"), 8091)),
                  "online": bool(gw_in.get("online"))}
    else:
        gport = _int((cfg.get("gateway") or {}).get("port"), 8091)
        gw_obj = {"port": gport, "online": _port_open("127.0.0.1", gport, 0.25)}
    hw: Dict[str, Any] = {
        "ok": True, "ts": time.time(),
        "ram": {"total_gb": ram_total, "avail_gb": ram_avail},
        "vram": {"total_gb": vram_total, "free_gb": vram_free},
        "shared_gpu_gb": round(_f(raw.get("shared_gpu_gb")), 2),
        "gpu": {"name": gpu_name, "backend": backend},
        "cpu": cpu,
        "disk": {"models_free_gb": disk_free, "models_dir": disk_dir},
        "os": str(raw.get("os") or ("%s %s" % (platform.system(), platform.release()))),
        "gateway": gw_obj,
        "bottleneck": [], "bottleneck_codes": [], "source": src, "_w56_norm": True,
    }
    bl = hw_bottlenecks(hw, cfg)
    hw["bottleneck"] = bl["messages"]
    hw["bottleneck_codes"] = bl["codes"]
    return hw


def hw_bottlenecks(hw: Dict[str, Any], cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """当前机器的主要瓶颈（相对 4 主档）：返回 {codes:[...], messages:[...]}（供 /api/hardware.bottleneck）。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    codes: List[str] = []
    msgs: List[str] = []
    t1 = _tier_entry(cfg, "t1") or {}
    t2 = _tier_entry(cfg, "t2") or {}
    f1 = _fit(t1, hw, cfg) if t1 else {"reachable": True, "blocked_by": []}
    if not f1.get("reachable"):
        if "disk" in (f1.get("blocked_by") or []):
            codes.append("disk")
            msgs.append("disk: 模型盘可用 %.1fGB < t1 标准档需 %.1fGB（%s）"
                        % (_f((hw.get("disk") or {}).get("models_free_gb")), _f(t1.get("disk_gb")),
                           (hw.get("disk") or {}).get("models_dir") or ""))
        if "ram" in (f1.get("blocked_by") or []):
            codes.append("ram")
            msgs.append("ram: 可用内存 %.1fGB 低于 t1 标准档预算 %.1fGB（总内存 %.1fGB，CPU 路径需整机 ≥%.1fGB）"
                        % (_f(hw["ram"]["avail_gb"]), _f(f1.get("need_ram_gb")), _f(hw["ram"]["total_gb"]),
                           _f(t1.get("cpu_path_min_ram_gb"))))
    backend = str((hw.get("gpu") or {}).get("backend") or "cpu")
    vram_free = _f(hw["vram"]["free_gb"])
    v2 = _f(t2.get("gpu_vram_need_gb") if t2.get("gpu_vram_need_gb") is not None else t2.get("min_vram_gb"))
    if backend not in tuple((cfg.get("hardware") or {}).get("gpu_backends") or ("cuda", "rocm")) or vram_free <= 0:
        codes.append("vram")
        msgs.append("vram: 无可用独立显存（backend=%s；仅 CPU/共享显存 %.1fGB，不能走 GPU 路径）"
                    % (backend, _f(hw.get("shared_gpu_gb"))))
    elif t2 and vram_free < v2:
        codes.append("vram")
        msgs.append("vram: 空闲显存 %.1fGB < t2 高配档 9B 需 %.1fGB" % (vram_free, v2))
    gw = hw.get("gateway") or {}
    if not gw.get("online"):
        codes.append("gateway")
        msgs.append("gateway: 8091 网关离线（t3 网关档 Qwen4-35B-A3B 不可用；需启动网关或 64GB+内存/16GB+显存高配机）")
    df = (hw.get("disk") or {}).get("models_free_gb")
    if df is not None and _f(df) < 20.0:
        codes.append("disk")
        msgs.append("disk: 模型盘可用 %.1fGB（t3 需 20GB、t2 需 5.7GB）" % _f(df))
    return {"codes": codes, "messages": msgs}


def _probe_raw(cfg: Dict[str, Any]) -> Dict[str, Any]:
    """真实硬件探测原始结果（contract 形状；不抛异常）。"""
    hwcfg = cfg.get("hardware") or {}
    gwport = _int((cfg.get("gateway") or {}).get("port"), 8091)
    raw: Dict[str, Any] = {
        "ram": {"total_gb": 0.0, "avail_gb": 0.0}, "vram": {"total_gb": 0.0, "free_gb": 0.0},
        "shared_gpu_gb": 0.0, "gpu": {"name": "", "backend": "cpu"},
        "cpu": {"name": "", "cores": int(os.cpu_count() or 1), "arch": _arch()},
        "disk": {"models_free_gb": None},
        "os": "%s %s" % (platform.system(), platform.release()),
        "gateway": {"port": gwport, "online": _port_open("127.0.0.1", gwport, 0.25)},
        "source": "probe",
    }
    gw: Optional[Dict[str, Any]] = None
    try:
        import ai_capability_gateway as _gw  # type: ignore
        p = _gw.detect_hardware(command_timeout_s=_f(hwcfg.get("nvidia_smi_timeout_s"), 2.0))
        gw = p.to_dict() if hasattr(p, "to_dict") else (dict(p) if isinstance(p, dict) else None)
    except Exception:
        gw = None
    # ---- RAM（可用口径）----
    ram_total = ram_avail = 0.0
    if isinstance(gw, dict) and _f(gw.get("ram_total_mb")) > 0:
        ram_total = round(_f(gw.get("ram_total_mb")) / 1024.0, 2)
        ram_avail = round(_f(gw.get("ram_avail_mb")) / 1024.0, 2)
    if ram_total <= 0:
        t_mb, a_mb = _mem_info_mb()
        ram_total = round(t_mb / 1024.0, 2)
        ram_avail = round(a_mb / 1024.0, 2)
    raw["ram"] = {"total_gb": ram_total, "avail_gb": ram_avail}
    # ---- CPU ----
    if isinstance(gw, dict):
        if gw.get("cpu_name"):
            raw["cpu"]["name"] = str(gw.get("cpu_name"))
        if _int(gw.get("cpu_logical"), 0) > 0:
            raw["cpu"]["cores"] = _int(gw.get("cpu_logical"), raw["cpu"]["cores"])
    if not raw["cpu"]["name"]:
        raw["cpu"]["name"] = _cpu_name() or platform.processor() or ""
    # ---- GPU / VRAM ----
    ginfo = _gpu_cache_info()
    dg = ginfo.get("dgpu") or []
    ig = ginfo.get("igpu") or []
    npu = ginfo.get("npu") or []
    backend = "cpu"
    gpu_name = ""
    vram_total = vram_free = 0.0
    if isinstance(gw, dict) and bool(gw.get("has_nvidia")) and _f(gw.get("vram_total_mb")) > 0:
        backend = "cuda"
        gpu_name = str(gw.get("gpu_name") or (dg[0]["name"] if dg else ""))
        vram_total = round(_f(gw.get("vram_total_mb")) / 1024.0, 2)
        vram_free = round(_f(gw.get("vram_free_mb")) / 1024.0, 2)
    elif dg:
        gpu_name = str(dg[0].get("name") or "")
        kind = str(dg[0].get("kind") or "").lower()
        backend = "cuda" if ("nvidia" in kind or "nvidia" in gpu_name.lower()) else "rocm"
    elif npu:
        gpu_name = str(npu[0].get("name") or "")
        backend = "npu"
    elif ig:
        gpu_name = str(ig[0].get("name") or "")
        backend = "cpu"
    shared = 0.0
    if ig:
        shared = round(min(ram_total * 0.5, _f(hwcfg.get("shared_gpu_max_gb"), 8.0)), 1)
    raw["vram"] = {"total_gb": vram_total, "free_gb": vram_free}
    raw["gpu"] = {"name": gpu_name, "backend": backend}
    raw["shared_gpu_gb"] = shared
    dp = _disk_probe(cfg)
    raw["disk"] = {"models_free_gb": dp.get("free_gb"), "models_dir": dp.get("dir") or "", "models_dir_real": dp.get("models_dir") or ""}
    return raw


def probe_hardware(cfg: Optional[Dict[str, Any]] = None, refresh: bool = False,
                   override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """硬件探测（只读、轻量；默认缓存 cfg.hardware.cache_ttl_s 秒）。override 用于 mock/单测。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    if override is not None:
        return _norm_hw(override, cfg, source="mock")
    ttl = _f((cfg.get("hardware") or {}).get("cache_ttl_s"), 20.0)
    with _LOCK:
        c = _HW_CACHE
        if (not refresh) and isinstance(c.get("hw"), dict) and (time.time() - _f(c.get("at"))) < ttl:
            return copy.deepcopy(c["hw"])
    hw = _norm_hw(_probe_raw(cfg), cfg, source="probe")
    with _LOCK:
        _HW_CACHE.update({"at": time.time(), "hw": copy.deepcopy(hw)})
    return hw


# ---------------------------------------------------------------------------
# 6. 真实预算拟合（可达性 + bottleneck + need_*）
# ---------------------------------------------------------------------------

def _primary_bottleneck(blocked: Sequence[str]) -> Optional[str]:
    b = list(blocked or [])
    for k in ("disk", "vram", "ram", "gateway"):
        if k in b:
            return k
    return b[0] if b else None


def _gateway_budget(entry: Dict[str, Any], hw: Dict[str, Any], path: str) -> Dict[str, Any]:
    return {
        "total_gb": 0.0, "weights_gb": _f(entry.get("weights_gb")), "kv_gb": _f(entry.get("kv_gb")),
        "runtime_gb": _f(entry.get("runtime_gb")), "app_reserve_gb": _f(entry.get("app_reserve_gb")),
        "margin_gb": 0.0, "min_ram_gb": 0.0, "context": _int(entry.get("context")), "disk_gb": _f(entry.get("disk_gb")),
        "gpu_vram_need_gb": _f(entry.get("gpu_vram_need_gb")), "ram_with_gpu_gb": 0.0,
        "path": path, "have_ram_gb": _f(hw["ram"]["avail_gb"]), "have_vram_gb": _f(hw["vram"]["free_gb"]),
        "have_disk_gb": (hw.get("disk") or {}).get("models_free_gb"),
        "ram_total_gb": _f(hw["ram"]["total_gb"]), "vram_total_gb": _f(hw["vram"]["total_gb"]), "tight": False,
    }


def _fit(entry: Dict[str, Any], hw: Dict[str, Any], cfg: Dict[str, Any], tight: Optional[bool] = None) -> Dict[str, Any]:
    """单个本地模型条目在 hw 上的可达性（CPU/内存路径 或 GPU 路径）。"""
    if tight is None:
        tight = _tight_mode(cfg)
    w = _f(entry.get("weights_gb"))
    kv = _f(entry.get("kv_gb"))
    rt = _f(entry.get("runtime_gb"))
    app = _f(entry.get("app_reserve_gb"))
    margin = _f(entry.get("margin_gb"))
    total = round(w + kv + rt + app, 2)
    min_ram = round(total - (margin if tight else 0.0), 2)
    need_vram = _f(entry.get("gpu_vram_need_gb") if entry.get("gpu_vram_need_gb") is not None else entry.get("min_vram_gb"))
    ram_with_gpu = _f(entry.get("ram_with_gpu_gb"))
    cpu_ok = _truthy(entry.get("cpu_ok"), True)
    cpu_min_total = _f(entry.get("cpu_path_min_ram_gb"))
    if tight and entry.get("cpu_path_min_ram_tight_gb") is not None:
        cpu_min_total = _f(entry.get("cpu_path_min_ram_tight_gb"))
    disk_gb = _f(entry.get("disk_gb"))
    ram_total = _f(hw["ram"]["total_gb"])
    ram_avail = _f(hw["ram"]["avail_gb"])
    vram_total = _f(hw["vram"]["total_gb"])
    vram_free = _f(hw["vram"]["free_gb"])
    backend = str((hw.get("gpu") or {}).get("backend") or "cpu")
    gpu_backends = tuple((cfg.get("hardware") or {}).get("gpu_backends") or ("cuda", "rocm"))
    disk_free = (hw.get("disk") or {}).get("models_free_gb")
    disk_free = None if disk_free is None else _f(disk_free)
    disk_ok = (disk_free is None) or (disk_free >= disk_gb)
    gpu_ok = bool(disk_ok and backend in gpu_backends and vram_free >= need_vram and ram_avail >= ram_with_gpu)
    cpu_path_ok = bool(disk_ok and cpu_ok and ram_avail >= min_ram and ram_total >= cpu_min_total)
    blocked: List[str] = []
    path: Optional[str] = None
    reachable = False
    if gpu_ok:
        reachable, path = True, "gpu"
    elif cpu_path_ok:
        reachable, path = True, "cpu"
    else:
        if not disk_ok:
            blocked.append("disk")
        if (cpu_ok and (ram_avail < min_ram or ram_total < cpu_min_total)) or ((not cpu_ok) and ram_total < cpu_min_total):
            blocked.append("ram")
        if backend in gpu_backends:
            if vram_free < need_vram:
                blocked.append("vram")
            if ram_avail < ram_with_gpu and "ram" not in blocked:
                blocked.append("ram")
        if not blocked:
            blocked.append("ram")
    bottleneck = _primary_bottleneck(blocked) if not reachable else None
    if reachable:
        if path == "gpu":
            reason = ("可达（GPU 路径：空闲显存 %.1fGB ≥ 需 %.1fGB，可用内存 %.1fGB ≥ 需 %.1fGB）"
                      % (vram_free, need_vram, ram_avail, ram_with_gpu))
        else:
            reason = ("可达（CPU/内存路径：可用内存 %.1fGB ≥ 预算 %.1fGB，总内存 %.1fGB ≥ 需 %.1fGB）"
                      % (ram_avail, min_ram, ram_total, cpu_min_total))
        if tight:
            reason += "（已关闭并发余量，预算 %.2fGB）" % min_ram
    else:
        parts: List[str] = []
        if "disk" in blocked:
            parts.append("磁盘不足（可用 %.1fGB < 需 %.1fGB）" % ((disk_free if disk_free is not None else 0.0), disk_gb))
        if "vram" in blocked:
            parts.append("显存不足（空闲 %.1fGB < 需 %.1fGB）" % (vram_free, need_vram))
        if "ram" in blocked:
            parts.append("内存不足（可用 %.1fGB / 预算 %.1fGB；总内存 %.1fGB / 需 %.1fGB）"
                         % (ram_avail, min_ram, ram_total, cpu_min_total))
        reason = "不可达：" + ("；".join(parts) if parts else "资源不足")
    budget = {
        "total_gb": total, "weights_gb": w, "kv_gb": kv, "runtime_gb": rt, "app_reserve_gb": app,
        "margin_gb": margin, "min_ram_gb": min_ram, "context": _int(entry.get("context")), "disk_gb": disk_gb,
        "gpu_vram_need_gb": need_vram, "ram_with_gpu_gb": ram_with_gpu, "ram_with_gpu_min_gb": ram_with_gpu,
        "path": path, "have_ram_gb": ram_avail, "have_vram_gb": vram_free, "have_disk_gb": disk_free,
        "ram_total_gb": ram_total, "vram_total_gb": vram_total, "tight": bool(tight),
    }
    return {"reachable": reachable, "path": path, "blocked_by": blocked, "bottleneck": bottleneck,
            "need_ram_gb": min_ram, "need_vram_gb": need_vram, "need_disk_gb": disk_gb,
            "have_ram_gb": ram_avail, "have_vram_gb": vram_free, "have_disk_gb": disk_free,
            "total_gb": total, "min_ram_gb": min_ram, "tight": bool(tight), "reason": reason, "budget": budget}


def _fit_gateway(entry: Dict[str, Any], hw: Dict[str, Any], cfg: Dict[str, Any], gateway_online: bool) -> Dict[str, Any]:
    gwcfg = cfg.get("gateway") or {}
    high = gwcfg.get("high_end") or {}
    hi_ram = _f(high.get("ram_total_gb"), 64.0)
    hi_vram = _f(high.get("vram_total_gb"), 16.0)
    ram_total = _f(hw["ram"]["total_gb"])
    vram_total = _f(hw["vram"]["total_gb"])
    port = _int(gwcfg.get("port"), 8091)
    blocked: List[str] = []
    if gateway_online:
        reachable, path = True, "gateway"
        reason = "可达（8091 网关在线：Qwen4-35B-A3B；外部网关托管，不占本机常规预算）"
    elif ram_total >= hi_ram and vram_total >= hi_vram:
        reachable, path = True, "high_end_local"
        reason = ("高配本机条件满足（总内存 %.1fGB ≥ %.0fGB 且 总显存 %.1fGB ≥ %.0fGB）：可本地托管/启动 8091 网关；"
                  "当前网关未启动，调用前需先启动网关" % (ram_total, hi_ram, vram_total, hi_vram))
    else:
        reachable, path = False, None
        blocked = ["gateway"]
        if ram_total < hi_ram:
            blocked.append("ram")
        if vram_total < hi_vram:
            blocked.append("vram")
        reason = ("不可达：8091 网关离线（127.0.0.1:%d 未监听）；本机总内存 %.1fGB/%.0fGB、总显存 %.1fGB/%.0fGB，"
                  "不满足高配本地托管 → 普通机器请启动网关、升级硬件或改用在线替代（显式 allow_gateway）"
                  % (port, ram_total, hi_ram, vram_total, hi_vram))
    return {"reachable": reachable, "path": path, "blocked_by": blocked,
            "bottleneck": ("gateway" if not reachable else None),
            "need_ram_gb": hi_ram, "need_vram_gb": hi_vram, "need_disk_gb": _f(entry.get("disk_gb")),
            "have_ram_gb": _f(hw["ram"]["avail_gb"]), "have_vram_gb": _f(hw["vram"]["free_gb"]),
            "have_disk_gb": (hw.get("disk") or {}).get("models_free_gb"),
            "total_gb": 0.0, "min_ram_gb": 0.0, "tight": False, "reason": reason,
            "budget": _gateway_budget(entry, hw, path or "gateway")}


# ---------------------------------------------------------------------------
# 7. 本地模型台账（复用 ai_ability_api / llm_lyric_bridge；不启动/不下载/不写盘）
# ---------------------------------------------------------------------------

def _bridge_profile(pid: str) -> Optional[Dict[str, Any]]:
    try:
        import llm_lyric_bridge as _b  # type: ignore
        p = (getattr(_b, "PROFILES", {}) or {}).get(str(pid or ""))
        if isinstance(p, dict):
            return p
    except Exception:
        pass
    return None


def _bridge_provider_available(pid: str) -> Dict[str, Any]:
    try:
        import llm_lyric_bridge as _b  # type: ignore
        st = _b._profile_status(pid, probe=False)
        return {"provider_id": pid, "available": bool(st.get("available")),
                "label": st.get("label") or pid, "kind": st.get("kind")}
    except Exception as e:
        return {"provider_id": pid, "available": False, "label": pid, "error": str(e)[:80]}


def _inventory_raw(cfg: Dict[str, Any], refresh: bool = False) -> Dict[str, Any]:
    """真实本地台账（带短 TTL 缓存，避免每次路由都探测端口/文件）。"""
    ttl = _f((cfg.get("hardware") or {}).get("inventory_cache_ttl_s"), 5.0)
    with _LOCK:
        c = _INV_CACHE
        if (not refresh) and isinstance(c.get("data"), dict) and (time.time() - _f(c.get("at"))) < ttl:
            return copy.deepcopy(c["data"])
    base: Dict[str, Any] = {
        "ok": True, "source": "fallback", "models": {}, "services": {}, "downloads": {"active": 0, "tasks": []},
        "models_dir": _models_dir(cfg), "managed_ports": [], "whitelist": [],
    }
    try:
        import ai_ability_api as _ab  # type: ignore
        fn = getattr(_ab, "w56_local_states", None)
        if callable(fn):
            st = fn()
            if isinstance(st, dict):
                base["models"] = dict(st.get("models") or {})
                base["services"] = dict(st.get("services") or {})
                base["downloads"] = st.get("downloads") or {"active": 0, "tasks": []}
                base["models_dir"] = st.get("models_dir") or base["models_dir"]
                base["managed_ports"] = list(st.get("managed_ports") or [])
                base["whitelist"] = list(st.get("whitelist") or [])
                base["source"] = "ai_ability_api"
    except Exception as e:
        base["error"] = "%s: %s" % (type(e).__name__, str(e)[:100])
    with _LOCK:
        _INV_CACHE.update({"at": time.time(), "data": copy.deepcopy(base)})
    return base


def _local_inventory(cfg: Dict[str, Any], inv_override: Optional[Dict[str, Any]] = None,
                     refresh: bool = False) -> Dict[str, Any]:
    base = _inventory_raw(cfg, refresh=refresh)
    if inv_override is None:
        inv_override = {}
    if isinstance(inv_override, dict):
        for mid, ov in (inv_override.get("models") or {}).items():
            if not isinstance(ov, dict):
                continue
            cur = dict(base["models"].get(mid) or {})
            for k in ("installed", "registered", "running", "downloadable", "port", "managed", "autostart",
                      "deployable", "path", "file"):
                if k in ov:
                    cur[k] = ov[k]
            base["models"][mid] = cur
    return base


def _model_state(mid: str, spec: Dict[str, Any], inv: Dict[str, Any], gateway_online: bool,
                 cfg: Dict[str, Any]) -> Dict[str, Any]:
    serve = spec.get("serve") if isinstance(spec.get("serve"), dict) else {}
    if spec.get("gateway") or spec.get("tier") == "t3":
        port = _int(serve.get("port"), _int((cfg.get("gateway") or {}).get("port"), 8091))
        online = bool(gateway_online)
        return {"id": mid, "installed": online, "deployed": online, "running": online,
                "state": "gateway_online" if online else "gateway_offline", "downloadable": False,
                "path": None, "port": port, "managed": False, "autostart": False, "deployable": False,
                "provider_ready": online, "gateway": True,
                "note": "8091 外部网关（D:\\AI\\ctl\\ai_ctl.py start；面板不启停）"}
    raw = inv["models"].get(mid) if isinstance(inv.get("models"), dict) else None
    raw = raw if isinstance(raw, dict) else {}
    file = str(raw.get("file") or serve.get("file") or "")
    port = _int(raw.get("port") or serve.get("port"), 0)
    mdir = str(inv.get("models_dir") or "")
    path = str(raw.get("path") or (os.path.join(mdir, file) if (file and mdir) else ""))
    installed = bool(raw["installed"]) if "installed" in raw else bool(path and os.path.isfile(path))
    running = bool(raw.get("running"))
    registered = bool(raw.get("registered"))
    managed = bool(raw["managed"]) if "managed" in raw else bool(serve.get("managed"))
    autostart = bool(raw["autostart"]) if "autostart" in raw else bool(serve.get("autostart"))
    deployable = bool(raw["deployable"]) if "deployable" in raw else bool(managed and installed and file and port)
    if "downloadable" in raw:
        downloadable = bool(raw.get("downloadable"))
    else:
        downloadable = bool(mid in (inv.get("whitelist") or []))
    state = "running" if running else ("stopped" if registered else ("not_deployed" if installed else "missing"))
    provider_ready = bool(running or (installed and managed and autostart))
    rec: Dict[str, Any] = {
        "id": mid, "installed": installed, "deployed": bool(running or registered), "running": running,
        "state": state, "downloadable": downloadable, "port": port, "managed": managed,
        "autostart": autostart, "deployable": deployable, "provider_ready": provider_ready,
        "gateway": False, "file": file,
    }
    if installed and path:
        rec["path"] = path
    if not installed:
        rec["hint"] = ("可后台下载（已验证白名单）：POST /api/ai_ability/model_action {id, action:'deploy'}"
                       if downloadable else "缺失且不在已验证下载白名单：需手动放置 %s 到 %s" % (file or mid, mdir))
        rec["deploy_action"] = "download" if downloadable else "manual"
    elif deployable:
        rec["deploy_action"] = "deploy"
    else:
        rec["deploy_action"] = "manual"
    rec["deploy_hint"] = {"api": "/api/ai_ability/model_action", "id": mid, "action": "deploy" if deployable else rec["deploy_action"],
                          "note": "部署/卸载/测试复用既有模型面板白名单（ai_ability_api.model_action）"}
    return rec


# ---------------------------------------------------------------------------
# 8. catalog / models_status / api_* （GET 接口实现）
# ---------------------------------------------------------------------------

def catalog(cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """GET /api/models/catalog 的实现：4 主档 + 插件（契约 §1 字段齐全，可多不可少）。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    tiers: List[Dict[str, Any]] = []
    for e in cfg.get("tiers") or []:
        if not isinstance(e, dict):
            continue
        d = _public_entry(e, plugin=False)
        if str(d.get("tier")) == "t0":
            vs = _t0_variants(cfg)
            d["variants"] = [_public_entry(v, plugin=False) for v in vs]
            d["alt_model_ids"] = [str(v.get("model_id")) for v in vs if v.get("model_id") != d.get("model_id")]
        tiers.append(d)
    plugins = [_public_entry(p, plugin=True) for p in (cfg.get("plugins") or []) if isinstance(p, dict)]
    return {
        "ok": True, "version": str(cfg.get("version") or CATALOG_VERSION),
        "cache_ver": str(cfg.get("cache_ver") or CACHE_VER),
        "tiers": tiers, "plugins": plugins, "tasks": list(TASKS),
        "flags": flags_snapshot(cfg), "config_path": cfg_path(),
        "config_file_loaded": bool(cfg.get("_loaded")), "config_error": str(cfg.get("_error") or ""),
        "module_version": MODULE_VERSION, "ts": time.time(),
    }


def _gw_info(cfg: Dict[str, Any], hw: Dict[str, Any], inv_override: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    gwcfg = cfg.get("gateway") or {}
    gw_port = _int(gwcfg.get("port"), 8091)
    if isinstance(inv_override, dict) and "gateway_online" in inv_override:
        online = bool(inv_override.get("gateway_online"))
    elif isinstance(hw.get("gateway"), dict) and hw["gateway"].get("online") is not None:
        online = bool(hw["gateway"].get("online"))
    else:
        online = _port_open("127.0.0.1", gw_port, 0.3)
    high = gwcfg.get("high_end") or {}
    hi_ram = _f(high.get("ram_total_gb"), 64.0)
    hi_vram = _f(high.get("vram_total_gb"), 16.0)
    high_ok = bool(_f(hw["ram"]["total_gb"]) >= hi_ram and _f(hw["vram"]["total_gb"]) >= hi_vram)
    cands = [str(x) for x in (gwcfg.get("candidates") or []) if str(x) and str(x) != str(gwcfg.get("provider_id") or "local_qwen4_35b")]
    alts = [_bridge_provider_available(p) for p in cands[:4]]
    return {"port": gw_port, "online": bool(online), "provider_id": str(gwcfg.get("provider_id") or "local_qwen4_35b"),
            "high_end_local_ok": high_ok, "high_end": {"ram_total_gb": hi_ram, "vram_total_gb": hi_vram},
            "online_alternatives": alts, "online_alt_available": any(a.get("available") for a in alts)}


def models_status(hw: Optional[Dict[str, Any]] = None, inv_override: Optional[Dict[str, Any]] = None,
                  cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """GET /api/models/status 的实现：每模型状态 + 4 档可达性（不可达必给 bottleneck 与 need_*）。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    hw_n = _norm_hw(hw, cfg) if hw is not None else probe_hardware(cfg=cfg)
    inv = _local_inventory(cfg, inv_override)
    gw = _gw_info(cfg, hw_n, inv_override)
    gw_online = bool(gw.get("online"))
    tight = _tight_mode(cfg)

    models: Dict[str, Any] = {}
    for mid, spec in _model_specs(cfg).items():
        models[mid] = _model_state(mid, spec, inv, gw_online, cfg)

    tiers: Dict[str, Any] = {}
    for tid in TIER_IDS:
        entry = _tier_entry(cfg, tid)
        if not isinstance(entry, dict):
            continue
        if tid == "t3":
            fit = _fit_gateway(entry, hw_n, cfg, gw_online)
            mid = str(entry.get("model_id") or "")
            mst = models.get(mid) or {}
            out: Dict[str, Any] = {
                "tier": "t3", "type": "gateway", "label": entry.get("label"), "model_id": mid,
                "reachable": bool(fit["reachable"]), "path": fit["path"],
                "blocked_by": list(fit["blocked_by"]), "bottleneck": fit["bottleneck"],
                "need_ram_gb": fit["need_ram_gb"], "need_vram_gb": fit["need_vram_gb"], "need_disk_gb": fit["need_disk_gb"],
                "have_ram_gb": fit["have_ram_gb"], "have_vram_gb": fit["have_vram_gb"], "have_disk_gb": fit["have_disk_gb"],
                "state": mst.get("state"), "provider_ready": bool(mst.get("provider_ready")),
                "gateway_online": gw_online, "online_alt_available": gw.get("online_alt_available"),
                "reason": fit["reason"], "budget": fit["budget"],
                "local_usable": False, "max": False,
            }
            tiers["t3"] = out
            continue
        if tid == "t0":
            vs = _t0_variants(cfg)
            if not vs:
                continue
            order = _t0_variant_order(vs, hw_n, cfg, None)
            vfits = {str(v.get("variant")): _fit(v, hw_n, cfg, tight) for v in vs}
            vmap = {str(v.get("variant")): v for v in vs}
            chosen = str(order[0].get("variant"))
            if not vfits[chosen]["reachable"] and len(order) > 1:
                alt = str(order[1].get("variant"))
                if vfits[alt]["reachable"]:
                    chosen = alt
            f = vfits[chosen]
            ve = vmap[chosen]
            mid = str(ve.get("model_id") or "")
            mst = models.get(mid) or {}
            vstatus: Dict[str, Any] = {}
            for vn, fv in vfits.items():
                vm = vmap[vn]
                vmid = str(vm.get("model_id") or "")
                vmst = models.get(vmid) or {}
                vstatus[vn] = {
                    "variant": vn, "model_id": vmid, "label": vm.get("label"),
                    "reachable": bool(fv["reachable"]), "path": fv["path"],
                    "blocked_by": list(fv["blocked_by"]), "bottleneck": fv["bottleneck"],
                    "need_ram_gb": fv["need_ram_gb"], "need_vram_gb": fv["need_vram_gb"], "need_disk_gb": fv["need_disk_gb"],
                    "state": vmst.get("state"), "provider_ready": bool(vmst.get("provider_ready")),
                    "reason": fv["reason"],
                }
            out = {
                "tier": "t0", "type": "local", "label": ve.get("label"), "model_id": mid, "variant": chosen,
                "variants": vstatus, "auto_variant": _t0_auto_variant(hw_n, cfg),
                "reachable": bool(f["reachable"]), "path": f["path"],
                "blocked_by": list(f["blocked_by"]), "bottleneck": f["bottleneck"],
                "need_ram_gb": f["need_ram_gb"], "need_vram_gb": f["need_vram_gb"], "need_disk_gb": f["need_disk_gb"],
                "have_ram_gb": f["have_ram_gb"], "have_vram_gb": f["have_vram_gb"], "have_disk_gb": f["have_disk_gb"],
                "state": mst.get("state"), "provider_ready": bool(mst.get("provider_ready")),
                "reason": f["reason"], "budget": f["budget"], "max": False,
            }
            tiers["t0"] = out
            continue
        fit = _fit(entry, hw_n, cfg, tight)
        mid = str(entry.get("model_id") or "")
        mst = models.get(mid) or {}
        tiers[tid] = {
            "tier": tid, "type": "local", "label": entry.get("label"), "model_id": mid,
            "reachable": bool(fit["reachable"]), "path": fit["path"],
            "blocked_by": list(fit["blocked_by"]), "bottleneck": fit["bottleneck"],
            "need_ram_gb": fit["need_ram_gb"], "need_vram_gb": fit["need_vram_gb"], "need_disk_gb": fit["need_disk_gb"],
            "have_ram_gb": fit["have_ram_gb"], "have_vram_gb": fit["have_vram_gb"], "have_disk_gb": fit["have_disk_gb"],
            "state": mst.get("state"), "provider_ready": bool(mst.get("provider_ready")),
            "reason": fit["reason"], "budget": fit["budget"], "max": False,
        }

    max_tier: Optional[str] = None
    for tid in TIER_IDS:
        t = tiers.get(tid)
        if isinstance(t, dict) and t.get("reachable"):
            max_tier = tid
    if max_tier and isinstance(tiers.get(max_tier), dict):
        tiers[max_tier]["max"] = True

    plugins_out: Dict[str, Any] = {}
    for p in cfg.get("plugins") or []:
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "")
        if not pid:
            continue
        pfit = _fit(p, hw_n, cfg, tight)
        pmid = str(p.get("model_id") or "")
        pmst = models.get(pmid) or {}
        plugins_out[pid] = {
            "id": pid, "plugin": True, "tier": "plugin", "model_id": pmid, "label": p.get("label"),
            "reachable": bool(pfit["reachable"]), "path": pfit["path"],
            "blocked_by": list(pfit["blocked_by"]), "bottleneck": pfit["bottleneck"],
            "need_ram_gb": pfit["need_ram_gb"], "need_vram_gb": pfit["need_vram_gb"], "need_disk_gb": pfit["need_disk_gb"],
            "have_ram_gb": pfit["have_ram_gb"], "have_vram_gb": pfit["have_vram_gb"], "have_disk_gb": pfit["have_disk_gb"],
            "state": pmst.get("state"), "provider_ready": bool(pmst.get("provider_ready")),
            "running": bool(pmst.get("running")), "reason": pfit["reason"], "budget": pfit["budget"],
            "capabilities": list(p.get("capabilities") or []),
        }

    downloads = inv.get("downloads") if isinstance(inv.get("downloads"), dict) else {}
    services = inv.get("services") if isinstance(inv.get("services"), dict) else {}
    deploy_jobs = {
        "active": _int(downloads.get("active"), 0),
        "downloads": list(downloads.get("tasks") or [])[:8],
        "services": {str(k): dict(v) for k, v in services.items() if isinstance(v, dict)},
        "model_action_api": "/api/ai_ability/model_action",
        "note": "部署/下载/卸载任务复用 ai_ability_api（downloads_status / load_services / model_action）；本模块只读展示，不启动/不下载",
    }
    return {
        "ok": True, "ts": time.time(), "version": str(cfg.get("version") or CATALOG_VERSION),
        "cache_ver": str(cfg.get("cache_ver") or CACHE_VER),
        "hardware": _hw_brief(hw_n), "gateway": gw,
        "models": models, "deploy_jobs": deploy_jobs, "tiers": tiers, "plugins": plugins_out,
        "max_reachable_tier": max_tier, "enabled": is_enabled(cfg), "flags": flags_snapshot(cfg),
        "inventory_source": inv.get("source"), "module_version": MODULE_VERSION,
    }


# ---------------------------------------------------------------------------
# 9. 唯一能力路由 route()
# ---------------------------------------------------------------------------

def _norm_speed(v: Any) -> str:
    s = str(v or "").strip().lower()
    if s in ("fast", "low", "low_latency", "quick", "turbo", "speed"):
        return "fast"
    if s in ("quality", "slow", "accurate", "high", "best"):
        return "quality"
    return "normal"


def _norm_budget(v: Any) -> Tuple[str, Optional[float]]:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return "auto", float(v)
    s = str(v or "").strip().lower()
    if s in ("eco", "balanced", "quality"):
        return s, None
    if s in ("", "auto", "default"):
        return "auto", None
    try:
        return "auto", float(s)
    except Exception:
        return "auto", None


def _when_ok(when: Any, r: Dict[str, Any]) -> bool:
    if not isinstance(when, dict):
        return True
    if "budget_in" in when and r["budget_mode"] not in [str(x) for x in (when.get("budget_in") or [])]:
        return False
    if "speed_pref_in" in when and r["speed_pref"] not in [str(x) for x in (when.get("speed_pref_in") or [])]:
        return False
    if "need_json" in when and bool(when.get("need_json")) != bool(r["need_json"]):
        return False
    if "need_vision" in when and bool(when.get("need_vision")) != bool(r["need_vision"]):
        return False
    if when.get("allow_gateway") and not r["allow_gateway"]:
        return False
    if "context_min" in when and _int(r.get("context_tokens"), 0) < _int(when.get("context_min"), 0):
        return False
    return True


def _ref_label(ref: str, cfg: Dict[str, Any]) -> str:
    if ref.startswith("plugin:"):
        p = _find_plugin(cfg, ref.split(":", 1)[1]) or {}
        return "插件 %s（%s）" % (ref.split(":", 1)[1], p.get("model_id") or "")
    if ref == "rule":
        return "程序化/规则兜底"
    e = _tier_entry(cfg, ref) or {}
    return "%s（%s）" % (ref, e.get("model_id") or "")


def _check_candidate(entry: Dict[str, Any], kind: str, rnorm: Dict[str, Any], hw: Dict[str, Any],
                     st: Dict[str, Any], cfg: Dict[str, Any], via: str = "policy") -> Dict[str, Any]:
    tier_out = "plugin" if kind == "plugin" else str(entry.get("tier") or "")
    mid = str(entry.get("model_id") or "")
    plugin_id = str(entry.get("id")) if kind == "plugin" else None
    ref_name = ("plugin:" + str(plugin_id)) if kind == "plugin" else tier_out
    base: Dict[str, Any] = {"ref": ref_name, "provider_id": mid, "tier": tier_out, "plugin": plugin_id,
                            "model_id": mid, "via": via}
    if entry.get("gateway") or tier_out == "t3":
        return _check_gateway(entry, rnorm, hw, st, cfg, base)
    caps = list(entry.get("capabilities") or [])
    missing = [c for c in rnorm["need_caps"] if c not in caps]
    if missing:
        return dict(base, ok=False, skip="capability",
                    detail="能力不满足：缺 %s（模型能力 %s）" % (",".join(missing), ",".join(caps)))
    ctx = _int(entry.get("context"), 0)
    if ctx and _int(rnorm.get("context_tokens"), 0) > ctx:
        return dict(base, ok=False, skip="context",
                    detail="上下文不足：需 %d tokens > 模型 %d tokens" % (_int(rnorm.get("context_tokens"), 0), ctx))
    langs = entry.get("langs")
    lang = str(rnorm.get("lang") or "auto")
    if lang not in ("auto", "") and isinstance(langs, list) and langs and "multi" not in langs and lang not in langs:
        return dict(base, ok=False, skip="lang", detail="语言不支持：%s" % lang)
    mst = (st.get("models") or {}).get(mid)
    if not isinstance(mst, dict):
        return dict(base, ok=False, skip="no_model_state", detail="模型状态缺失：%s" % mid)
    fit = _fit(entry, hw, cfg)
    if not fit["reachable"]:
        return dict(base, ok=False, skip="unreachable", bottleneck=fit["bottleneck"],
                    blocked_by=fit["blocked_by"], detail=fit["reason"], fit=fit)
    running = bool(mst.get("running"))
    installed = bool(mst.get("installed"))
    managed = bool(mst.get("managed"))
    autostart = bool(mst.get("autostart"))
    if not (running or (installed and managed and autostart)):
        if not installed and not running:
            return dict(base, ok=False, skip="not_installed", fit=fit,
                        detail="模型未安装（downloadable=%s；%s）" % (bool(mst.get("downloadable")),
                                                               mst.get("hint") or "需手动放置"))
        return dict(base, ok=False, skip="not_running", fit=fit,
                    detail="模型未运行且不可自动拉起（%s 需手动启动端口 %s）" % (mid, mst.get("port")))
    budget_gb = rnorm.get("budget_gb")
    if budget_gb is not None and fit["path"] != "gpu":
        if _f(fit["budget"].get("total_gb")) > _f(budget_gb):
            return dict(base, ok=False, skip="budget_gb", fit=fit,
                        detail="超出内存预算 %.1fGB（需 %.2fGB）" % (_f(budget_gb), _f(fit["budget"].get("total_gb"))))
    needs_start = bool((not running) and managed and autostart)
    return dict(base, ok=True, entry=entry, fit=fit, state=mst.get("state"), running=running,
                needs_start=needs_start, managed=managed, path=fit["path"], gateway=False,
                capabilities=caps, tier=tier_out)


def _check_gateway(entry: Dict[str, Any], rnorm: Dict[str, Any], hw: Dict[str, Any], st: Dict[str, Any],
                   cfg: Dict[str, Any], base: Dict[str, Any]) -> Dict[str, Any]:
    gw = st.get("gateway") or {}
    port = _int(gw.get("port"), 8091)
    if not rnorm.get("allow_gateway"):
        return dict(base, ok=False, skip="gateway_not_allowed", bottleneck="gateway", blocked_by=["gateway"],
                    detail="t3 网关档仅在 8091 网关可达且显式 allow_gateway=true 时使用（普通机器不自动选）")
    caps = list(entry.get("capabilities") or [])
    if gw.get("online"):
        mid = str(entry.get("model_id") or "")
        mst = (st.get("models") or {}).get(mid) or {}
        budget = _gateway_budget(entry, hw, "gateway")
        return dict(base, ok=True, entry=entry,
                    fit={"reachable": True, "path": "gateway", "bottleneck": None, "blocked_by": [],
                         "need_ram_gb": 0.0, "need_vram_gb": 0.0, "need_disk_gb": _f(entry.get("disk_gb")),
                         "reason": "8091 网关在线（Qwen4-35B-A3B）", "budget": budget},
                    state=mst.get("state") or "gateway_online", running=bool(mst.get("running")),
                    needs_start=False, managed=False, path="gateway", gateway=True, capabilities=caps)
    missing_caps = [c for c in rnorm["need_caps"] if c not in caps]
    if not missing_caps and "vision" not in rnorm["need_caps"]:
        for alt in (gw.get("online_alternatives") or []):
            if not isinstance(alt, dict) or not alt.get("available"):
                continue
            apid = str(alt.get("provider_id") or "")
            if not apid:
                continue
            budget = _gateway_budget(entry, hw, "online")
            budget["online_provider"] = apid
            return dict(base, ok=True, provider_id=apid, model_id=apid, entry=entry,
                        fit={"reachable": True, "path": "online", "bottleneck": None, "blocked_by": [],
                             "need_ram_gb": 0.0, "need_vram_gb": 0.0, "need_disk_gb": 0.0,
                             "reason": "8091 网关离线；显式允许网关 → 在线替代 %s（%s）" % (apid, alt.get("label") or ""),
                             "budget": budget},
                        state="online", running=False, needs_start=False, managed=False, path="online",
                        gateway=True, capabilities=caps, online_alt=True)
    return dict(base, ok=False, skip="gateway_offline", bottleneck="gateway", blocked_by=["gateway"],
                detail=("8091 网关离线（127.0.0.1:%d 未监听）；普通机器需启动网关/升级高配机；"
                        "或显式 allow_gateway 且配置在线替代 Key" % port))


_SKIP_LABELS: Dict[str, str] = {
    "unreachable": "资源不足", "not_installed": "未安装", "not_running": "未运行且不可自启",
    "capability": "能力不满足", "context": "上下文不足", "gateway_not_allowed": "未允许网关",
    "gateway_offline": "网关离线", "speed_pref_fast": "跳过慢档", "explicit_unavailable": "显式指定不可用",
    "lang": "语言不支持", "budget_gb": "超内存预算", "unknown_plugin": "未知插件",
    "unknown_tier": "未知档位", "unknown_ref": "未知引用", "no_model_state": "状态缺失",
}


def _brief_rejected(rejected: Sequence[Dict[str, Any]]) -> str:
    seen: List[str] = []
    for r in rejected or []:
        if not isinstance(r, dict):
            continue
        ref = str(r.get("ref") or r.get("provider_id") or "")
        skip = str(r.get("skip") or "")
        txt = "%s:%s" % (ref, _SKIP_LABELS.get(skip, skip))
        if txt not in seen:
            seen.append(txt)
    return "；".join(seen[:8]) if seen else "无候选"


def _provider_refs(cfg: Dict[str, Any], pid: str) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for p in cfg.get("plugins") or []:
        if isinstance(p, dict) and str(p.get("model_id")) == pid:
            out.append({"ref": "plugin:" + str(p.get("id")), "variant": ""})
    for e in cfg.get("tiers") or []:
        if not isinstance(e, dict):
            continue
        tid = str(e.get("tier") or e.get("id") or "")
        if str(e.get("model_id")) == pid:
            out.append({"ref": tid, "variant": str(e.get("variant") or "")})
        for v in (e.get("variants") or []):
            if isinstance(v, dict) and str(v.get("model_id")) == pid:
                out.append({"ref": tid, "variant": str(v.get("variant") or "")})
    return out


def _ref_is_slow(ref: str, variant: str, cfg: Dict[str, Any]) -> bool:
    if ref.startswith("plugin:"):
        e = _find_plugin(cfg, ref.split(":", 1)[1]) or {}
    elif ref == "t0":
        vs = _t0_variants(cfg)
        e = next((v for v in vs if _norm_variant(v.get("variant")) == _norm_variant(variant)), vs[0] if vs else {})
    else:
        e = _tier_entry(cfg, ref) or {}
    return str(e.get("speed") or "") == "slow"


def route(req: Optional[Dict[str, Any]] = None, hw: Optional[Dict[str, Any]] = None,
          inv_override: Optional[Dict[str, Any]] = None, cfg: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """唯一能力路由（契约 §2）：输入需求 + 硬件 + 部署状态 + 能力标签 → 输出 provider/tier/fallback/reason/budget。"""
    cfg = cfg if isinstance(cfg, dict) else load_cfg()
    if not is_enabled(cfg):
        return {"ok": False, "disabled": True, "flag": _ROUTER_FLAG, "ts": time.time(),
                "error": "BM_W56_ROUTER=0：能力路由已关闭，请回滚旧路径（/api/ai_ability/status + llm_lyric_bridge）"}
    if not isinstance(req, dict):
        return {"ok": False, "error": "bad_request", "detail": "req 必须为 JSON 对象", "ts": time.time()}
    task = str(req.get("task") or "").strip().lower()
    if task not in TASKS:
        return {"ok": False, "task": task, "error": "unknown_task", "tasks": list(TASKS),
                "detail": "task 必须为: " + ", ".join(TASKS), "ts": time.time()}
    pol = (cfg.get("task_policies") or {}).get(task) or {}
    hw_n = _norm_hw(hw, cfg) if hw is not None else probe_hardware(cfg=cfg)
    st = models_status(hw=hw_n, inv_override=inv_override, cfg=cfg)

    need_json = _truthy(req.get("need_json"), bool(pol.get("need_json_default", False)))
    need_vision = _truthy(req.get("need_vision"), bool(pol.get("need_vision_default", False)))
    lang = str(req.get("lang") or "auto").strip().lower() or "auto"
    context_tokens = _int(req.get("context_tokens"), _int(pol.get("context_default"), 4096))
    speed_pref = _norm_speed(req.get("speed_pref"))
    budget_mode, budget_gb = _norm_budget(req.get("budget"))
    allow_gateway = _truthy(req.get("allow_gateway"), bool(pol.get("allow_gateway_default", False)))
    prefer_provider = str(req.get("provider_id") or req.get("prefer_provider") or "").strip() or None
    prefer_tier = str(req.get("prefer_tier") or "").strip().lower() or None
    t0_variant = str(req.get("t0_variant") or "").strip().lower() or None
    need_caps = list(pol.get("caps") or [task])
    if need_json and "json" not in need_caps:
        need_caps.append("json")
    if need_vision and "vision" not in need_caps:
        need_caps.append("vision")
    rnorm: Dict[str, Any] = {
        "task": task, "need_json": need_json, "need_vision": need_vision, "lang": lang,
        "context_tokens": context_tokens, "speed_pref": speed_pref, "budget_mode": budget_mode,
        "budget_gb": budget_gb, "allow_gateway": allow_gateway, "prefer_provider": prefer_provider,
        "prefer_tier": prefer_tier, "t0_variant": t0_variant, "need_caps": need_caps,
    }
    refs: List[Dict[str, Any]] = [dict(x) if isinstance(x, dict) else {"ref": str(x)} for x in (pol.get("prefer") or [])]
    if prefer_tier in TIER_IDS:
        refs = [{"ref": prefer_tier}] + [r for r in refs if str(r.get("ref")) != prefer_tier]

    viable: List[Dict[str, Any]] = []
    rejected: List[Dict[str, Any]] = []
    explicit_note = ""
    # 显式指定的 provider 变体（t0 手选 0.8B/2B）
    if prefer_provider:
        for pr in _provider_refs(cfg, prefer_provider):
            if pr.get("ref") == "t0" and pr.get("variant"):
                t0_variant = _norm_variant(pr.get("variant"))

    def add_viable(chk: Dict[str, Any]) -> bool:
        pid = str(chk.get("provider_id") or "")
        if any(str(v.get("provider_id")) == pid for v in viable):
            return True
        viable.append(chk)
        return True

    def consider_ref(ref: str, via: str = "policy", variant: str = "") -> bool:
        if not ref or ref in ("rule", "none"):
            return False
        if ref.startswith("plugin:"):
            pentry = _find_plugin(cfg, ref.split(":", 1)[1])
            if not isinstance(pentry, dict):
                rejected.append({"ref": ref, "skip": "unknown_plugin", "via": via})
                return False
            chk = _check_candidate(pentry, "plugin", rnorm, hw_n, st, cfg, via=via)
            if chk.get("ok"):
                return add_viable(chk)
            rejected.append(chk)
            return False
        if ref in TIER_IDS:
            if ref == "t0":
                vs = _t0_variants(cfg)
                order = _t0_variant_order(vs, hw_n, cfg, variant or t0_variant)
                last: Optional[Dict[str, Any]] = None
                for v in order:
                    chk = _check_candidate(v, "tier", rnorm, hw_n, st, cfg, via=via)
                    chk["requested_variant"] = str(v.get("variant"))
                    if chk.get("ok"):
                        return add_viable(chk)
                    last = chk
                    rejected.append(chk)
                return False
            entry = _tier_entry(cfg, ref)
            if not isinstance(entry, dict):
                rejected.append({"ref": ref, "skip": "unknown_tier", "via": via})
                return False
            chk = _check_candidate(entry, "tier", rnorm, hw_n, st, cfg, via=via)
            if chk.get("ok"):
                return add_viable(chk)
            rejected.append(chk)
            return False
        rejected.append({"ref": ref, "skip": "unknown_ref", "via": via})
        return False

    if prefer_provider:
        hit = False
        for pr in _provider_refs(cfg, prefer_provider):
            if consider_ref(str(pr.get("ref")), via="explicit", variant=str(pr.get("variant") or "")):
                hit = True
                break
        if hit:
            explicit_note = "显式指定 provider=%s 可用" % prefer_provider
        else:
            if not any(str(v.get("provider_id")) == prefer_provider for v in viable):
                rejected.append({"ref": prefer_provider, "provider_id": prefer_provider, "skip": "explicit_unavailable",
                                 "via": "explicit", "detail": "显式指定的 provider 不可用（不在目录/不可达/未运行/能力不满足）"})
            explicit_note = "显式指定 provider=%s 不可用，已按能力路由回退" % prefer_provider

    skipped_slow = False
    if speed_pref == "fast":
        for item in refs:
            ref = str(item.get("ref") or "")
            if ref in ("rule", "") or ref.startswith("plugin:"):
                continue
            if _when_ok(item.get("when"), rnorm) and _ref_is_slow(ref, t0_variant or "", cfg):
                skipped_slow = True
                break
    for item in refs:
        ref = str(item.get("ref") or "")
        if ref in ("rule", ""):
            continue
        if not _when_ok(item.get("when"), rnorm):
            continue
        if speed_pref == "fast" and _ref_is_slow(ref, t0_variant or "", cfg):
            rejected.append({"ref": ref, "skip": "speed_pref_fast", "detail": "speed_pref=fast：跳过慢档（9B/网关）"})
            continue
        consider_ref(ref, via="policy")
    if not viable and skipped_slow:
        # 第二轮：放宽 speed_pref（宁可慢也要有模型，而不是直接落规则）
        for item in refs:
            ref = str(item.get("ref") or "")
            if ref in ("rule", "") or not _when_ok(item.get("when"), rnorm):
                continue
            if _ref_is_slow(ref, t0_variant or "", cfg):
                continue
            consider_ref(ref, via="policy_relaxed_speed")

    has_rule = any(str(it.get("ref")) == "rule" for it in refs)
    if not viable:
        reason = ("task=%s：无可用本地/网关模型（%s）→ 回退程序化/规则（provider_id=rule，不调用模型）"
                  % (task, _brief_rejected(rejected)))
        return {
            "ok": True, "task": task, "provider_id": "rule", "tier": None, "model_id": None, "plugin": None,
            "fallback": [], "fallback_detail": [], "reason": reason, "capabilities": [],
            "budget": {"total_gb": 0.0, "path": None, "context_tokens": context_tokens, "budget_mode": budget_mode,
                       "have_ram_gb": _f(hw_n["ram"]["avail_gb"]), "have_vram_gb": _f(hw_n["vram"]["free_gb"])},
            "selected": None, "degraded": True, "rejected": rejected, "req": rnorm,
            "hardware_brief": _hw_brief(hw_n), "gateway": {k: st.get("gateway", {}).get(k) for k in
                                                            ("port", "online", "high_end_local_ok", "online_alt_available")},
            "max_reachable_tier": st.get("max_reachable_tier"), "version": str(cfg.get("version") or CATALOG_VERSION),
            "module_version": MODULE_VERSION, "ts": time.time(),
        }

    chosen = viable[0]
    fb_detail: List[Dict[str, Any]] = []
    fallback: List[str] = []
    for c in viable[1:]:
        pid = str(c.get("provider_id") or "")
        if pid and pid not in fallback:
            fallback.append(pid)
            fb_detail.append({"provider_id": pid, "tier": c.get("tier"), "plugin": c.get("plugin"),
                              "model_id": c.get("model_id"), "path": c.get("path"), "state": c.get("state"),
                              "needs_start": bool(c.get("needs_start"))})
    if has_rule and "rule" not in fallback:
        fallback.append("rule")
        fb_detail.append({"provider_id": "rule", "tier": None, "plugin": None, "model_id": None,
                          "path": "programmatic", "note": "程序化/规则兜底（不调用模型）"})
    entry = chosen.get("entry") or {}
    label = str(entry.get("label") or chosen.get("model_id") or "")
    fit = chosen.get("fit") or {}
    reason = "task=%s → 选 %s（%s，档位 %s，路径 %s）；%s" % (
        task, chosen.get("provider_id"), label, chosen.get("tier"), chosen.get("path"), fit.get("reason") or "")
    if chosen.get("needs_start"):
        reason += "；模型未常驻，调用前需启动（invoke_model 会按需拉起）"
    if explicit_note:
        reason += "；" + explicit_note
    if rejected:
        reason += "；跳过：" + _brief_rejected(rejected)
    budget = dict(fit.get("budget") or {})
    budget["context_tokens"] = context_tokens
    budget["budget_mode"] = budget_mode
    if budget_gb is not None:
        budget["budget_gb_limited"] = budget_gb
    selected = {
        "provider_id": chosen.get("provider_id"), "tier": chosen.get("tier"), "plugin": chosen.get("plugin"),
        "model_id": chosen.get("model_id"), "label": label, "path": chosen.get("path"),
        "state": chosen.get("state"), "running": bool(chosen.get("running")),
        "needs_start": bool(chosen.get("needs_start")), "managed": bool(chosen.get("managed")),
        "gateway": bool(chosen.get("gateway")), "online_alt": bool(chosen.get("online_alt")),
        "capabilities": list(chosen.get("capabilities") or []),
    }
    return {
        "ok": True, "task": task, "provider_id": chosen.get("provider_id"), "tier": chosen.get("tier"),
        "model_id": chosen.get("model_id"), "plugin": chosen.get("plugin"),
        "fallback": fallback, "fallback_detail": fb_detail, "reason": reason,
        "capabilities": list(chosen.get("capabilities") or []), "budget": budget,
        "selected": selected, "degraded": bool(chosen.get("tier") == "t3" and chosen.get("online_alt")),
        "rejected": rejected, "req": rnorm, "hardware_brief": _hw_brief(hw_n),
        "gateway": {k: st.get("gateway", {}).get(k) for k in ("port", "online", "high_end_local_ok", "online_alt_available")},
        "max_reachable_tier": st.get("max_reachable_tier"),
        "version": str(cfg.get("version") or CATALOG_VERSION), "module_version": MODULE_VERSION, "ts": time.time(),
    }


# ---------------------------------------------------------------------------
# 10. 统一模型调用入口 invoke_model()（复用 bridge + assistant_api._call_llm，不重复造轮子）
# ---------------------------------------------------------------------------

def _default_llm_call(provider_id: str, messages: List[Dict[str, Any]], max_tokens: int = 512,
                      temperature: float = 0.2, timeout: Optional[float] = None) -> Dict[str, Any]:
    try:
        import assistant_api as _asst  # type: ignore
    except Exception as e:
        return {"ok": False, "error": "assistant_api_unavailable: %s" % str(e)[:100], "provider": provider_id}
    fn = getattr(_asst, "_call_llm", None)
    if not callable(fn):
        return {"ok": False, "error": "assistant_api_call_llm_missing", "provider": provider_id}
    try:
        res = fn(provider_id, messages, max_tokens=max_tokens, temperature=temperature, timeout=timeout)
        return res if isinstance(res, dict) else {"ok": False, "error": "bad_call_result", "provider": provider_id}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:120]), "provider": provider_id}


def _ensure_local_ready(provider_id: str) -> bool:
    """按需拉起本地白名单 llama-server（复用 ai_ability_api.ensure_local_llm_loaded；失败静默 False）。"""
    try:
        import ai_ability_api as _ab  # type: ignore
        r = _ab.ensure_local_llm_loaded(prefer_id=provider_id, allow_fallback=False)
        return bool(isinstance(r, dict) and r.get("ok"))
    except Exception:
        return False


def invoke_model(task: str, messages: Sequence[Any], opts: Optional[Dict[str, Any]] = None,
                 call_fn: Optional[Callable[..., Dict[str, Any]]] = None) -> Dict[str, Any]:
    """统一模型调用入口：route() 选 provider → 依 fallback 逐个调用 → 返回结果与尝试明细。

    opts: need_json / need_vision / lang / context_tokens / speed_pref / budget / allow_gateway /
          provider_id / prefer_tier / t0_variant / max_tokens / temperature / timeout / autostart(默认 True) /
          hw / inv_override（注入 mock 测试）；call_fn 可注入替身（默认 assistant_api._call_llm）。
    """
    cfg = load_cfg()
    if not is_enabled(cfg):
        return {"ok": False, "disabled": True, "flag": _ROUTER_FLAG,
                "error": "BM_W56_ROUTER=0：能力路由已关闭，请走旧路径"}
    if not isinstance(messages, (list, tuple)) or not messages:
        return {"ok": False, "error": "bad_messages", "detail": "messages 必须为非空 chat 消息数组 [{role, content}, ...]"}
    o = dict(opts) if isinstance(opts, dict) else {}
    req: Dict[str, Any] = {"task": task}
    for k in ("need_json", "need_vision", "lang", "context_tokens", "speed_pref", "budget", "allow_gateway",
              "provider_id", "prefer_provider", "prefer_tier", "t0_variant"):
        if k in o and o[k] is not None:
            req[k] = o[k]
    rt = route(req, hw=o.get("hw"), inv_override=o.get("inv_override"), cfg=cfg)
    if not rt.get("ok"):
        return {"ok": False, "error": rt.get("error") or "route_failed", "route": rt}
    inv_cfg = cfg.get("invoke") or {}
    max_tokens = _int(o.get("max_tokens"), _int(inv_cfg.get("max_tokens"), 512))
    temperature = _f(o.get("temperature") if o.get("temperature") is not None else inv_cfg.get("temperature"), 0.2)
    call_fn = call_fn or _default_llm_call
    msgs = [dict(m) if isinstance(m, dict) else {"role": "user", "content": str(m)} for m in messages]
    chain: List[Dict[str, Any]] = [{"provider_id": rt.get("provider_id"), "tier": rt.get("tier"), "plugin": rt.get("plugin")}]
    for fd in (rt.get("fallback_detail") or []):
        pid = fd.get("provider_id")
        if pid in (None, "", "rule", "none"):
            continue
        if any(str(c.get("provider_id")) == str(pid) for c in chain):
            continue
        chain.append({"provider_id": pid, "tier": fd.get("tier"), "plugin": fd.get("plugin")})
    attempts: List[Dict[str, Any]] = []
    for i, c in enumerate(chain):
        pid = str(c.get("provider_id") or "")
        prof = _bridge_profile(pid) or {}
        is_local = str(prof.get("kind") or "") == "local" or pid.startswith("local_")
        timeout = o.get("timeout")
        if timeout is None:
            timeout = _f(inv_cfg.get("timeout_local" if is_local else "timeout_online"), 75.0 if is_local else 50.0)
        started = False
        if _truthy(o.get("autostart"), True) and is_local:
            try:
                port = _int(prof.get("local_port"), 0)
                if port and not _port_open("127.0.0.1", port, 0.25):
                    started = _ensure_local_ready(pid)
            except Exception:
                started = False
        t0 = time.time()
        try:
            res = call_fn(pid, msgs, max_tokens=max_tokens, temperature=temperature, timeout=float(timeout))
        except Exception as e:
            res = {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:120])}
        res = res if isinstance(res, dict) else {"ok": False, "error": "bad_call_result"}
        el = round(time.time() - t0, 3)
        if res.get("ok"):
            attempts.append({"provider_id": pid, "ok": True, "elapsed_sec": el, "autostart_tried": started})
            return {
                "ok": True, "provider_id": pid, "tier": c.get("tier") or rt.get("tier"), "plugin": c.get("plugin"),
                "model_id": pid, "content": str(res.get("content") or ""), "usage": res.get("usage"),
                "finish_reason": res.get("finish_reason"), "elapsed_sec": res.get("elapsed_sec", el),
                "fallback_used": bool(i > 0), "attempts": attempts, "task": rt.get("task"),
                "route": {k: rt.get(k) for k in ("provider_id", "tier", "fallback", "reason", "budget", "capabilities")},
                "ts": time.time(),
            }
        attempts.append({"provider_id": pid, "ok": False, "error": str(res.get("error") or "")[:160],
                         "elapsed_sec": el, "autostart_tried": started})
    return {"ok": False, "error": "all_providers_failed", "attempts": attempts, "task": rt.get("task"),
            "route": {k: rt.get(k) for k in ("provider_id", "tier", "fallback", "reason")}, "ts": time.time()}


# ---------------------------------------------------------------------------
# 11. HTTP 路由处理函数（app.py 最小补丁直接调用）
# ---------------------------------------------------------------------------

def _disabled_payload(what: str) -> Dict[str, Any]:
    return {"ok": False, "disabled": True, "flag": _ROUTER_FLAG, "what": what, "ts": time.time(),
            "error": "BM_W56_ROUTER=0：W56 能力路由已关闭（回滚旧路径 /api/ai_ability/status + llm_lyric_bridge）"}


def api_hardware(refresh: bool = False, override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = load_cfg()
    if not is_enabled(cfg):
        return _disabled_payload("hardware")
    return probe_hardware(cfg=cfg, refresh=bool(refresh), override=override)


def api_catalog() -> Dict[str, Any]:
    cfg = load_cfg()
    if not is_enabled(cfg):
        return _disabled_payload("catalog")
    return catalog(cfg)


def api_models_status(refresh: bool = False, hw: Optional[Dict[str, Any]] = None,
                      inv_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = load_cfg()
    if not is_enabled(cfg):
        return _disabled_payload("models_status")
    if refresh:
        with _LOCK:
            _INV_CACHE["at"] = 0.0
    hw_n = _norm_hw(hw, cfg) if hw is not None else probe_hardware(cfg=cfg, refresh=bool(refresh))
    return models_status(hw=hw_n, inv_override=inv_override, cfg=cfg)


def api_route(body: Any = None, hw: Optional[Dict[str, Any]] = None,
              inv_override: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = load_cfg()
    if not is_enabled(cfg):
        return _disabled_payload("route")
    if not isinstance(body, dict):
        return {"ok": False, "error": "bad_request", "detail": "请求体必须为 JSON 对象", "ts": time.time()}
    return route(body, hw=hw, inv_override=inv_override, cfg=cfg)


# ---------------------------------------------------------------------------
# 12. CLI（只读诊断：python -X utf8 capability_router_api.py hardware|status|catalog|route '{...}'）
# ---------------------------------------------------------------------------

def _coerce(v: str) -> Any:
    s = str(v or "").strip()
    low = s.lower()
    if low in ("true", "false"):
        return low == "true"
    if low in ("null", "none"):
        return None
    try:
        return int(s)
    except Exception:
        pass
    try:
        return float(s)
    except Exception:
        return s


def _main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = (args[0] if args else "catalog").lower()
    if cmd == "hardware":
        out = api_hardware(refresh=("--refresh" in args))
    elif cmd == "status":
        out = api_models_status(refresh=("--refresh" in args))
    elif cmd == "catalog":
        out = api_catalog()
    elif cmd == "route":
        body: Dict[str, Any] = {}
        for a in args[1:]:
            if a.startswith("{"):
                try:
                    d = json.loads(a)
                    if isinstance(d, dict):
                        body.update(d)
                except Exception:
                    pass
            elif "=" in a:
                k, v = a.split("=", 1)
                body[k] = _coerce(v)
        out = api_route(body)
    elif cmd == "flags":
        out = {"ok": True, "flags": flags_snapshot(), "enabled": is_enabled(), "cfg_path": cfg_path()}
    else:
        print(__doc__)
        return 2
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore
    except Exception:
        pass
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
