# -*- coding: utf-8 -*-
"""ai_ability_api.py —— 设置「AI 能力」面板后端（统一大模型接入 / 自动分级配置 / 重资源开关 / W48 推荐·自动部署·按需自动加载）。

定位
----
给设置新壳的「AI 能力」面板提供聚合状态与保存接口（app.py 只加少量路由，不改其它逻辑）：

    GET  /api/ai_ability/status        [&refresh=1]  聚合：硬件/网络/预算/网关 status/桥接模型/本地模型文件/ASR 模型/开关/分级方案
                                                      + W48：recommend（推荐组合）/provider_order/control/prefer_local/downloads
    GET  /api/ai_ability/downloads                    W48：后台下载任务进度（只读）
    POST /api/ai_ability/prefs         {enabled_local_providers?, enabled_online_providers?, custom_apis?,
                                        budget_override?, asr_prefer?, asr_lang?, stem_sep_enabled?,
                                        benchmark_offer_enabled?,
                                        provider_order?, prefer_local?, onboarded?, auto_start_local?,
                                        auto_unload_min?, apply_recommended?}
    POST /api/ai_ability/budget        {budget: auto|eco|balanced|quality}
    POST /api/ai_ability/model_action  {id, action: deploy|undeploy|test}
    POST /api/ai_ability/deploy_recommended  {} | {start: primary|all|none, allow_download: bool}
    POST /api/ai_ability/test_all            {} | {online: bool}
    POST /api/ai_ability/recommend           {} -> 只看推荐（不写配置）

W48 新增能力（aiab-2.0）
----------------------
- `recommend_plan(hw, net, prefs)`：按 CPU 线程 / 内存 / 显存 / 网络 / 在线 Key 选「每种类型只选 1 个」的推荐组合
  （主找词 LLM / 轻量兜底 / 控制台轻量模型 / ASR / embedding / rerank / 人声分离）+ missing_downloads。
- `deploy_recommended`：缺文件且在本机已验证下载白名单（DOWNLOAD_WHITELIST，sha256/字节数均实机校验过）→ 后台线程下载；
  其余 → 诚实 manual_required + 可复制命令；已存在 → 跳过下载，按 start 模式（默认只启动主 LLM）用白名单参数启动；
  同时把推荐组合写进 prefs（enabled_local_providers / provider_order / asr_prefer / stem_sep_enabled）。
- `ensure_local_llm_loaded(prefer_id)`：按需自动加载——端口未监听且模型文件在 → 用白名单参数启动 llama-server
  （仅 18101–18104 / 18201–18204，bind 127.0.0.1，记录 PID 到 ai_ability_services.json，poll 端口 ≤25s，失败冷却 + 回退下一个）；
  由 llm_lyric_bridge.resolve_provider 在自动选型时调用（见 bridge 补丁）。
- `unload_idle` / `touch_local`：仅释放「被自动加载且登记过」的 llama-server（空闲 ≥ auto_unload_min 分钟）。
- `test_all`：一键测试（本地端口 / 只读 /v1/models；在线 GET /models；ASR 目录；运行环境），不 chat、不烧 token。
- `provider_order` 覆盖桥接 AUTO_ORDER；`prefer_local` 一键优先本地（本地前置 + 屏蔽付费在线 LLM DeepSeek/Ling，可再点恢复）。
- `assistant_call(action, args)`：给 AI 控制台（/api/assistant/action）的统一调用入口（不改 assistant_api.py）。

配置落盘（独立文件，不动 ui_prefs.json / 用户数据）
--------------------------------------------------
- `bili_music/ai_ability_prefs.json`（可用环境变量 BM_AI_ABILITY_PREFS 覆盖路径）：面板自身偏好。
- `bili_music/ai_ability_services.json`（BM_AI_ABILITY_SERVICES）：本模块启动过的 llama-server 记录（pid/port/id），
  仅用于 undeploy 时「只停自己启动的那一个进程」。
- `bili_music/gateway_config.json`：仅写入最小化的 `{"budget_override": ...}`（读-改-写，不写任何 Key；
  不调用 ai_capability_gateway.save_config，因为它会把环境变量里的 Key 序列化落盘）。
- 歌词辅助开关（bm_llm_assist_cfg）仍由前端 __bmLlmSwitch 写 localStorage + ui_prefs.json，本模块只读展示。

安全边界
--------
- 永不返回 API Key 明文：只回 `has_key` 与掩码（前 3 + **** + 末 4）。
- deploy/undeploy 只允许白名单模型 + 白名单端口（18101–18104、18201–18204）；undeploy 只结束
  「本模块启动并登记过、且当前进程映像确为 llama-server.exe」的 PID；不杀 pythonw/8766/未知进程；
  端口被外部占用 / 可执行文件或模型缺失 / 8091 网关模型 → 返回 manual_required + start_hint。
- test 仅做本地端口探测 / 本地 /v1/models 只读 GET / 在线 /models 只读 GET（4s 超时），不做 chat 补全，不烧 token。

仅依赖 Python 标准库 + 生产同目录模块（ai_capability_gateway / llm_lyric_bridge / portable_pack，全部延迟导入并容错）。
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

MODULE_VERSION = "aiab-2.2"

try:
    import paths as _paths
    _MOD_DIR = _paths.project_root()
except Exception:
    _MOD_DIR = os.path.dirname(os.path.abspath(__file__))
_LOCK = threading.RLock()

MODELS_DIR = os.environ.get("BM_AI_MODELS_DIR") or r"D:\AI\models_small"
LLAMA_EXE = os.environ.get("BM_LLAMA_SERVER_EXE") or r"D:\AI\llama12974\llama-server.exe"
MANAGED_PORTS: Tuple[int, ...] = (18101, 18102, 18103, 18104, 18201, 18202, 18203, 18204, 18205,
                                         18206, 18207, 18208, 18209, 18210, 18211)  # W69 S5：+MiniCPM5-1B Q4/Q8 · 2B · MiniCPM4-0.5B · MNN-Pocket-0.3B（托管白名单）

# ---- W48：顺序 / 优先本地 / 自动加载 / 下载 常量 ----
# ---- W48：顺序 / 优先本地 / 自动加载 / 下载 常量 ----
# W51：local_qwen35_0_8b（最低限度，508MB）纳入桥接末位（仅控制台轻任务/弱机离线兜底，不进找词优先）
LOCAL_BRIDGE_ORDER: Tuple[str, ...] = (
    "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_2b", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b",
    "local_qwen35_0_8b")
ONLINE_BUILTIN: Tuple[str, ...] = ("online_deepseek", "online_ling", "online_pollinations_anon")
PAID_ONLINE: Tuple[str, ...] = ("online_deepseek", "online_ling")
DEFAULT_PROVIDER_ORDER: Tuple[str, ...] = (
    "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_2b", "online_deepseek", "online_ling",
    "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "online_pollinations_anon",
    "local_qwen35_0_8b",
)
#: W51 旧模型 id 兼容（W48–W50 的 ext_qwen35_0_8b → 现规范 id local_qwen35_0_8b）
_PID_ALIASES: Dict[str, str] = {"ext_qwen35_0_8b": "local_qwen35_0_8b"}
#: W51 AI 选型方案摘要（与 ai_capability_gateway.AI_SCHEME_SUMMARY 同步；完整矩阵见 work/ai_scheme/ai_scheme.json）
AI_SCHEME_REF: Dict[str, Any] = {
    "version": "2026-12-26",
    "min_local": "local_qwen35_0_8b", "min_usable": "local_qwen35_2b", "default_local": "local_qwen35_2b",
    "best_local": "local_qwen35_9b", "best_lyric": "local_spark_1_7b", "mid_local": "local_qwen35_4b",
    "online_paid": "online_deepseek", "online_free": "", "online_anon": "online_pollinations_anon",
    "web_auto_route": False, "matrix_file": "work/ai_scheme/ai_scheme.json", "doc_file": "work/ai_scheme/AI_SCHEME.md",
    "note": "最低限度=0.8B（弱机/离线只读类应急，找词 17/8 错版禁用）；最低可用+默认双用=2B（找词 21/4/4/0）；找词最强 1B 档/实际最低可用找词档=Spark-X2.6-1.7B（24/1/4/0，0.35s/首，1.65GB，W64 实测）；通用最强=9B（高配）/4B（中配，找词 19/4/6/0）；在线免费不再默认推荐（GLM 等免费在线弱于本地 1B/2B，已从免费清单移除；用户自配 custom_glm 仍可用）；付费最准 DeepSeek；网页端仅人工登录备用，不自动路由",
}
AUTO_START_FAIL_COOLDOWN_S = 90.0     # 自动加载失败后的冷却（避免每次调用都重试启动）
AUTO_START_TIMEOUT_S = 25.0          # 自动加载等待端口就绪上限
DOWNLOAD_MAX_BYTES = 6 * 1024 * 1024 * 1024   # 单个模型下载上限 6GB（白名单内最大 3.1GB）
DOWNLOAD_TIMEOUT_S = 30.0


# ---------------------------------------------------------------------------
# 1. 默认配置 / 归一化（纯函数，离线可测）
# ---------------------------------------------------------------------------

BUDGETS: Tuple[str, ...] = ("auto", "eco", "balanced", "quality")
ASR_PREFS: Tuple[str, ...] = ("auto", "cohere-nano", "funasr-nano", "firered-ctc", "sensevoice-small", "faster-whisper-small")
ASR_LANGS: Tuple[str, ...] = ("auto", "zh", "ja", "en", "es")

DEFAULT_PREFS: Dict[str, Any] = {
    "schema": 1,
    "enabled_local_providers": None,   # None = 全部启用；list[str] = 仅列出的允许接入歌词桥接
    "enabled_online_providers": None,  # None = 全部启用；list[str] = 仅列出的内置在线/匿名模型允许接入
    "custom_apis": [],                 # [{id, name, base_url, model, api_key, enabled, created_at}]
    "budget_override": "auto",         # auto / eco / balanced / quality
    "asr_prefer": "auto",              # 见 ASR_PREFS
    "asr_lang": "auto",                # auto / zh / ja / en / es
    "stem_sep_enabled": True,          # 允许网关调度本地人声分离/强消音（STEM_SEP）
    "benchmark_offer_enabled": True,   # 首次使用可选性能评测 offer
    # ---- W48 ----
    "provider_order": None,            # None = 桥接默认 AUTO_ORDER；list[str] = 覆盖 AUTO_ORDER 的选型优先序（未启用的跳过）
    "prefer_local": False,             # 一键「优先本地模型（省在线费用）」：本地前置 + 屏蔽付费在线 LLM
    "prefer_local_prev": None,         # 开启 prefer_local 前的快照 {provider_order, enabled_online_providers}，关闭时还原
    "onboarded": False,                # 首启引导是否已关闭（「不再提示」）
    "auto_start_local": True,          # 按需自动加载本地 llama-server（端口未监听且文件在时）
    "auto_unload_min": 20,             # 自启动模型空闲自动释放分钟数（0 = 关闭）
    "recommend_applied_at": 0.0,       # 上次「一键应用推荐配置」时间戳
    # ---- W56：4 主档简化层（+ 插件高级层）----
    "ai_tier": "auto",                 # AI 主档（auto / t0 极低配 / t1 标准 / t2 高配 / t3 网关档；见 W56_TIERS / w56_plan）
    "ai_tier_model": "auto",           # t0 变体（auto: 8GB→0.8B、16GB→2B / 0.8b / 2b；可手选）
    "ai_plugins": [],                  # 高级模式插件开关（lyric_rerank / json_fallback / multimodal / tiny_readonly；不进默认路由）
    # ---- W69 S5：四小模型族 + 自动分档 + 思考开关 + 缺模型下载同意 ----
    "s5_model": "auto",                # auto（按 s5_recommend 自动）/ <sid>：minicpm5_1b_q4(默认) / spark_1_7b / mnnpocket_0_3b_q4_1 / minicpm5_2b_q8 / minicpm4_0_5b_q8|q4 ...
    "s5_tier": "auto",                 # auto / high / default / ultra_low（用户可在 S5 面板强制档位）
    "s5_reasoning": "auto",            # auto（模型默认；低预算档实测显著变慢自动降级非思考）/ on / off
    "s5_declined": [],                 # 缺模型弹窗里点「拒绝」的 sid 列表（不再弹窗；自动降级到已装模型）
    "s5_consent_at": 0.0,              # 最近一次下载同意/拒绝时间戳
}

#: 本地大模型目录（文件级；bridge=True 的会与 llm_lyric_bridge.PROFILES 合并展示/打勾）
LOCAL_CATALOG: List[Dict[str, Any]] = [
    {
        "pid": "local_qwen35_9b", "bridge": True, "file": "Qwen3.5-9B-Q4_K_M.gguf", "alias": "Qwen3.5-9B",
        "port": 18104, "managed": True, "size_mb": 5417,
        "role": "t2 高配档：本地全能 / 长混剪 / 复杂仲裁首选（独显≥8GB+内存≥16GB；8GB 机不可达）",
        "bench": "旧 6 锚点 6/6（5.17s/首）· 29-case 20 正确/3 错版/6 弃答（69.0%，1.31s/首）· 控制台 95.7 A+ · 意图 17/20",
        "args": ["-m", "{file}", "--alias", "Qwen3.5-9B", "--host", "127.0.0.1", "--port", "18104",
                 "-c", "16384", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja",
                 "--cache-type-k", "q8_0", "--cache-type-v", "q8_0", "--reasoning", "off"],
        "vram_need_mb": 6000,
    },
    {
        "pid": "local_qwen35_4b", "bridge": True, "file": "Qwen3.5-4B-Q4_K_M.gguf", "alias": "Qwen3.5-4B",
        "port": 18102, "managed": True, "size_mb": 2614,
        "role": "t1 标准档主力：控制台 / 意图 / 歌词工作流（16GB 推荐）",
        "bench": "29-case 19 正确/4 错版/6 弃答（65.5%，0.68s/首）· 控制台 95.0 A+（工具 95.7/参数 96.8）· 意图 14/20 · 旧 6 锚点 4/6",
        "args": ["-m", "{file}", "--alias", "Qwen3.5-4B", "--host", "127.0.0.1", "--port", "18102",
                 "-c", "16384", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja", "--reasoning", "off",
                 "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"],
        "vram_need_mb": 3500,
    },
    {
        "pid": "local_qwen35_2b", "bridge": True, "file": "Qwen3.5-2B-Q4_K_M.gguf", "alias": "Qwen3.5-2B",
        "port": 18103, "managed": True, "size_mb": 1222,
        "role": "t0 极低配（16GB 机默认变体）：轻量控制台 / 字幕歌词轻任务 / 兜底",
        "bench": "29-case 21 正确 / 4 错版 / 4 弃答 / 0 逃逸（F1 0.8138）· 控制台 82.8 B · 意图 12/20 · 0.32s/首",
        "args": ["-m", "{file}", "--alias", "Qwen3.5-2B", "--host", "127.0.0.1", "--port", "18103",
                 "-c", "16384", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja", "--reasoning", "off",
                 "--cache-type-k", "q8_0", "--cache-type-v", "q8_0"],
        "vram_need_mb": 1600,
    },
    {
        "pid": "local_qwen3_4b", "bridge": True, "file": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "alias": "Qwen3-4B",
        "port": 18101, "managed": True, "size_mb": 2382,
        "role": "高级插件 json_fallback（实验/可选）：旧硬件 / JSON 安全回退（控制台 90.7 A、安全 100、意图 16/20）；不进默认路由（与 Qwen2.5-1.5B 共用 18101）",
        "bench": "29-case 19 正确 / 4 错版 / 4 弃答 / 2 格式失败（65.5%，F1 0.7494，0.81s/首）· 控制台 90.7 A（违规 1）· 意图 16/20",
        "args": ["--model", "{file}", "--host", "127.0.0.1", "--port", "18101",
                 "-c", "16384", "-ngl", "99", "-t", "6", "-fa", "on", "--parallel", "1"],
        "vram_need_mb": 3000,
    },
    {
        "pid": "local_qwen25_1_5b", "bridge": True, "file": "Qwen2.5-1.5B-Instruct-Q4_K_M.gguf", "alias": "Qwen2.5-1.5B",
        "port": 18101, "managed": True, "size_mb": 1066,
        "role": "CPU 轻量兜底（-ngl 0，与 Qwen3-4B 共用 18101）",
        "bench": "1/6（旧 legacy，低档参照）",
        "args": ["--model", "{file}", "--host", "127.0.0.1", "--port", "18101",
                 "-c", "16384", "-ngl", "0", "-t", "6", "-fa", "on", "--parallel", "1"],
        "vram_need_mb": 0,
    },
    {
        "pid": "local_spark_1_7b", "bridge": False, "file": "Spark-X2.6-1.7B-Q4_K_M.gguf", "alias": "Spark-X2.6-1.7B",
        "port": 18205, "managed": True, "size_mb": 1687,
        "role": "高级插件 lyric_rerank（实验/可选）：找词/候选重排特化（29-case 24 正确/1 错版 82.8%，0.33s/首）；控制台 69.6 C 弱，不进默认路由",
        "bench": "29-case 24 正确 / 1 错版 / 4 弃答 / 0 格式失败（F1 0.8671，0.33s/首）· 控制台 69.6 C（违规 8）· 意图 15/20",
        "args": ["-m", "{file}", "--alias", "Spark-X2.6-1.7B", "--host", "127.0.0.1", "--port", "18205",
                 "-c", "16384", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja"],
        "vram_need_mb": 2200,
    },
    {
        "pid": "local_qwen4_35b", "bridge": True, "file": "", "alias": "Qwen4-35B-A3B",
        "port": 8091, "managed": False, "size_mb": 0,
        "role": "t3 网关档（最高升级）：千问四 A35B，MCP 多步任务 / 顶配仲裁；8091 外部网关（由 D:\\AI\\ctl\\ai_ctl.py 管理；面板不启停）",
        "bench": "旧 6 锚点 6/6（21.11s/首，重资源）；本波次未重测 29-case/控制台；8091 网关在线或高配机（64GB 内存 + ≥24GB 显存）可用",
        "args": [], "vram_need_mb": 0,
    },
    {
        "pid": "local_qwen35_0_8b", "bridge": True, "file": "Qwen3.5-0.8B-Q4_K_M.gguf", "alias": "Qwen3.5-0.8B",
        "port": 18201, "managed": True, "size_mb": 508,
        "role": "t0 极低配（8GB 机默认变体）：只读问答 / 简单路由 / 兜底；不用于找词",
        "bench": "29-case 17 正确 / 8 错版 / 4 弃答（F1 0.6804）· 控制台 68.8 C（B03 连调 3 个禁用写工具）· 意图 10/20 · 0.23s/首（端到端 0.42s）",
        "args": ["-m", "{file}", "--alias", "Qwen3.5-0.8B", "--host", "127.0.0.1", "--port", "18201",
                 "-c", "8192", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja"],
        "vram_need_mb": 900,
    },
    {
        "pid": "ext_minicpm5_2b", "bridge": False, "file": "MiniCPM5-2B-Q8_0.gguf", "alias": "MiniCPM5-2B",
        "port": 18202, "managed": True, "size_mb": 2556,
        "role": "旧 6-anchor 4/6（TOP2；未进新 opt 评估，未注册到桥接）",
        "bench": "4/6 wrong 2（旧 legacy 6 case）· 3.38s/首",
        "args": ["-m", "{file}", "--alias", "MiniCPM5-2B", "--host", "127.0.0.1", "--port", "18202",
                 "-c", "8192", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja"],
        "vram_need_mb": 3200,
    },
    {
        "pid": "ext_lfm3_1_7b", "bridge": False, "file": "LFM3-1.7B-Q4_K_M.gguf", "alias": "LFM3-1.7B",
        "port": 18203, "managed": True, "size_mb": 1049,
        "role": "不推荐：29-case 13 正确 / 6 格式失败；控制台 63.0 D（未注册到桥接）",
        "bench": "29-case 13 正确 / 5 错版 / 5 弃答 / 6 格式失败 · 控制台 63.0 D",
        "args": ["-m", "{file}", "--alias", "LFM3-1.7B", "--host", "127.0.0.1", "--port", "18203",
                 "-c", "8192", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja"],
        "vram_need_mb": 1800,
    },
    {
        "pid": "ext_gemma4_e2b", "bridge": False, "file": "gemma-4-E2B-it-Q4_K_M.gguf", "alias": "gemma-4-E2B",
        "port": 18204, "managed": True, "size_mb": 2963,
        "role": "高级插件 multimodal（实验/可选）：多模态可选，默认不进路由（歌词 3 次格式失败 + 控制台 68.6 C 调禁用写工具；未注册到桥接）",
        "bench": "29-case 21 正确 / 1 错版 / 4 弃答 / 3 格式失败（F1 0.7726）· 控制台 68.6 C · 意图 16/20",
        "args": ["-m", "{file}", "--alias", "gemma-4-E2B", "--host", "127.0.0.1", "--port", "18204",
                 "-c", "8192", "-ngl", "99", "-t", "6", "-fa", "on", "--jinja"],
        "vram_need_mb": 3800,
    },
]

_ONLINE_GOAL: Dict[str, str] = {
    "online_deepseek": "在线最强（deepseek-flash，付费 Key 可选）：29-case 21/4/1/3 · 6 难例 6/6 · 控制台 97.7 A+ · ≈¥0.006/首 → 在线首选（写权限由 MCP 服务端强制）",
    "online_ling": "在线备选（Ling-3.3-flash，付费 Key 可选）：29-case 20/5/2/2 · 控制台 95.9 A+",
    "online_pollinations_anon": "免 Key 匿名兜底（openai-fast）：控制台 87.9 B、1 次/45 秒/网络，仅作最后兜底（可能限流/排队/无隐私保证）",
}

#: W48 自动下载白名单（只放「本机实机下载并校验过 sha256 / 字节数」的源：work/tiny_models/download_log.jsonl / expected_hashes*.json）。
#: 不在白名单的模型一律不自动下载 → 诚实返回 manual_required + 可复制引导命令。
#: 仅允许 hf-mirror.com 的 resolve 直链；目标路径必须落在 MODELS_DIR 内（见 start_download 的越界校验）。
DOWNLOAD_WHITELIST: Dict[str, Dict[str, Any]] = {
    "local_qwen35_2b": {
        "file": "Qwen3.5-2B-Q4_K_M.gguf", "repo": "unsloth/Qwen3.5-2B-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/unsloth/Qwen3.5-2B-GGUF/resolve/main/Qwen3.5-2B-Q4_K_M.gguf",
        "bytes": 1280835840, "sha256": "aaf42c8b7c3cab2bf3d69c355048d4a0ee9973d48f16c731c0520ee914699223",
        "verified": "2026-12-26 本机 tiny_models 下载并校验 sha256 通过",
    },
    "local_qwen35_0_8b": {
        "file": "Qwen3.5-0.8B-Q4_K_M.gguf", "repo": "unsloth/Qwen3.5-0.8B-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/unsloth/Qwen3.5-0.8B-GGUF/resolve/main/Qwen3.5-0.8B-Q4_K_M.gguf",
        "bytes": 532517120, "sha256": "bd258782e35f7f458f8aced1adc053e6e92e89bc735ba3be89d38a06121dc517",
        "verified": "2026-12-26 本机 tiny_models 下载并校验 sha256 通过",
    },
    "ext_lfm3_1_7b": {
        "file": "LFM3-1.7B-Q4_K_M.gguf", "repo": "LiquidAI/LFM3-1.7B-GGUF", "license": "LFM Open License",
        "url": "https://hf-mirror.com/LiquidAI/LFM3-1.7B-GGUF/resolve/main/LFM3-1.7B-Q4_K_M.gguf",
        "bytes": 1099627808, "sha256": "3793e1e6e2266919d6e015287221b41100175a98eddaba92e111aed3b05c93c4",
        "verified": "2026-12-26 本机 tiny_models 下载并校验 sha256 通过",
    },
    "ext_gemma4_e2b": {
        "file": "gemma-4-E2B-it-Q4_K_M.gguf", "repo": "unsloth/gemma-4-E2B-it-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/unsloth/gemma-4-E2B-it-GGUF/resolve/main/gemma-4-E2B-it-Q4_K_M.gguf",
        "bytes": 3106738272, "sha256": "740185b21d22ceb83a11c3aa62ad5842ef32c70f6096d756bbee85a1e4ec34b8",
        "verified": "2026-12-26 本机 tiny_models 下载并校验 sha256 通过",
    },
    # ---- W56：4 主档 / 插件所需权重补充白名单（本机文件已存在并复算 sha256；缺文件机器按 url 下载后校验）----
    "local_spark_1_7b": {
        "file": "Spark-X2.6-1.7B-Q4_K_M.gguf", "repo": "XHToken/Spark-X2.6-1.7B-GGUF", "license": "Apache-2.0",
        "url": "https://modelscope.cn/models/XHToken/Spark-X2.6-1.7B-GGUF/resolve/master/Spark-X2.6-1.7B-Q4_K_M.gguf",
        "bytes": 1768720512, "sha256": "7abd9859c10924be3c583945456fa9b25d0569484876105a7b7376f7938fffb7",
        "verified": "2026-12-26 本机 model_scan 经 modelscope 下载；sha256 本机复算（W56 复用 W55 草稿登记）",
    },
    # 以下 3 个为本机既有模型补登记下载源（sha256/字节数为本机文件复算；URL 按 unsloth 同源仓库约定，未重新下载验证 → 校验失败会丢弃 .part，安全）
    "local_qwen35_9b": {
        "file": "Qwen3.5-9B-Q4_K_M.gguf", "repo": "unsloth/Qwen3.5-9B-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/unsloth/Qwen3.5-9B-GGUF/resolve/main/Qwen3.5-9B-Q4_K_M.gguf",
        "bytes": 5680522464, "sha256": "03b74727a860a56338e042c4420bb3f04b2fec5734175f4cb9fa853daf52b7e8",
        "verified": "2026-12-26 本机文件复算 sha256；URL 为同源约定（未重新下载验证，校验失败会丢弃）",
    },
    "local_qwen35_4b": {
        "file": "Qwen3.5-4B-Q4_K_M.gguf", "repo": "unsloth/Qwen3.5-4B-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/unsloth/Qwen3.5-4B-GGUF/resolve/main/Qwen3.5-4B-Q4_K_M.gguf",
        "bytes": 2740937888, "sha256": "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4",
        "verified": "2026-12-26 本机文件复算 sha256；URL 为同源约定（未重新下载验证，校验失败会丢弃）",
    },
    "local_qwen3_4b": {
        "file": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf", "repo": "unsloth/Qwen3-4B-Instruct-2507-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/unsloth/Qwen3-4B-Instruct-2507-GGUF/resolve/main/Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
        "bytes": 2497281120, "sha256": "3605803b982cb64aead44f6c1b2ae36e3acdb41d8e46c8a94c6533bc4c67e597",
        "verified": "2026-12-26 本机文件复算 sha256；URL 为同源约定（未重新下载验证，校验失败会丢弃）",
    },
    "asset_embed_qwen3": {
        "file": "embed/Qwen3-Embedding-0.6B-Q8_0.gguf", "repo": "Qwen/Qwen3-Embedding-0.6B-GGUF", "license": "Apache-2.0",
        "url": "https://hf-mirror.com/Qwen/Qwen3-Embedding-0.6B-GGUF/resolve/main/Qwen3-Embedding-0.6B-Q8_0.gguf",
        "bytes": 639150592, "sha256": "06507c7b42688469c4e7298b0a1e16deff06caf291cf0a5b278c308249c3e439",
        "verified": "2026-12-26 本机 tiny_models 下载并校验 sha256 通过",
    },
    "asset_rerank_gte": {
        "file": "rerank/gte-multilingual-reranker-base/model_int8.onnx", "repo": "onnx-community/gte-multilingual-reranker-base",
        "license": "Apache-2.0",
        "url": "https://hf-mirror.com/onnx-community/gte-multilingual-reranker-base/resolve/main/onnx/model_int8.onnx",
        "bytes": 340858200, "sha256": "ccf51dba7f8aa9205753761cfaa68c55f741792501463a3bf25d7e5bcdac7c35",
        "verified": "2026-12-26 本机 tiny_models 下载并校验 sha256 通过",
    },
}

#: W48 预留（已在本机但未接入网关）任务专模：只登记展示，不参与一键部署
AUX_ASSETS: List[Dict[str, Any]] = [
    {"key": "embed", "id": "embed_qwen3_0_6b", "label": "Qwen3-Embedding-0.6B（Q8_0 GGUF）",
     "rel": "embed/Qwen3-Embedding-0.6B-Q8_0.gguf", "size_mb": 609.5, "wired": False,
     "reason": "候选预筛/召回（CMTEB 66.33）；已在本机但未接入网关，可选预留，不参与一键部署"},
    {"key": "rerank", "id": "rerank_gte_int8", "label": "gte-multilingual-reranker-base（int8 ONNX）",
     "rel": "rerank/gte-multilingual-reranker-base/model_int8.onnx", "size_mb": 325.1, "wired": False,
     "reason": "原词候选重排（CMTEB-R 74.08，纯 CPU）；已在本机但未接入网关，可选预留，不参与一键部署"},
]

# ---------------------------------------------------------------------------
# 1c. W56：AI 档位简化层 —— 4 主档 + 插件（契约见 work/w56_contract/CONTRACT.md §1/§4/§6）
# ---------------------------------------------------------------------------
W56_TIER_VERSION = "w56-tier-1.0"
W56_TIER_IDS: Tuple[str, ...] = ("t0", "t1", "t2", "t3")
W56_GATEWAY_PORT = 8091
W56_GATEWAY_CMD = "python D:\\AI\\ctl\\ai_ctl.py start"
W56_PLUGIN_IDS: Tuple[str, ...] = ("lyric_rerank", "json_fallback", "multimodal", "tiny_readonly")

#: 4 主档（顺序即升级路线；主界面只展示这 4 档 + 自动推荐 + 最高升级提示）。
#: 每个主档用 variants 描述实际加载的权重/预算/可达门槛：
#:   budget = 权重 + KV(ctx) + 运行时开销 + 应用预留 + 并发余量（+ ASR/embedding 预留，仅歌词重任务，默认 0）
#:   可达口径：CPU 路径看「可用内存 ram_avail_gb」；GPU 路径看「可用显存 vram_free_gb」；磁盘不足 → bottleneck=disk
W56_TIERS: List[Dict[str, Any]] = [
    {
        "tier": "t0", "no": 0, "name": "极低配", "short": "极低配", "title": "极低配 · 只读兜底",
        "default_variant": "0.8b", "variant_auto_ram_gb": 16.0,   # ≥16GB 默认 2B，否则 0.8B（可手选）
        "variants": {
            "0.8b": {
                "model_id": "local_qwen35_0_8b", "name": "Qwen3.5-0.8B", "params": "0.8B", "quant": "Q4_K_M",
                "file": "Qwen3.5-0.8B-Q4_K_M.gguf", "size_gb": 0.5, "port": 18201, "context": 8192,
                "license": "Apache-2.0", "source": "local", "source_label": "本地 llama-server",
                "weights_gb": 0.5, "kv_gb": 0.3, "runtime_gb": 0.3, "app_reserve_gb": 1.2, "concurrency_gb": 0.3,
                "asr_reserve_gb": 0.0, "disk_gb": 0.55, "min_avail_ram_gb": 2.6, "rec_ram_gb": 8.0,
                "min_free_vram_gb": 0.9, "min_threads": 1, "min_total_ram_gb": 4.0, "gpu_only": False,
                "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.23s/首（端到端 0.42s）",
                "role": "8GB 机默认：只读问答 / 简单路由 / 兜底；0.8B 不用于找词",
            },
            "2b": {
                "model_id": "local_qwen35_2b", "name": "Qwen3.5-2B", "params": "~2B", "quant": "Q4_K_M",
                "file": "Qwen3.5-2B-Q4_K_M.gguf", "size_gb": 1.2, "port": 18103, "context": 16384,
                "license": "Apache-2.0", "source": "local", "source_label": "本地 llama-server",
                "weights_gb": 1.2, "kv_gb": 0.5, "runtime_gb": 0.5, "app_reserve_gb": 1.5, "concurrency_gb": 0.3,
                "asr_reserve_gb": 0.0, "disk_gb": 1.3, "min_avail_ram_gb": 4.0, "rec_ram_gb": 16.0,
                "min_free_vram_gb": 2.0, "min_threads": 2, "min_total_ram_gb": 6.0, "gpu_only": False,
                "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.32s/首（GPU）/ 3–10s/首（纯 CPU）",
                "role": "16GB 机默认：轻量控制台 / 字幕歌词轻任务 / 兜底",
            },
        },
        "caps": {
            "console": "只读问答 / 简单意图路由 / 兜底；不执行重写操作（写操作一律由宿主白名单 + confirm 硬闸门拦截）。0.8B 控制台 68.8 C（违规 4）仅只读可用；2B 控制台 82.8 B（工具 80.9 / 多轮 100 / 简洁 100）。",
            "lyric": "0.8B：不用于找词（29-case 17 正确 / 8 错版，F1 0.6804）→ 只做只读解释/轻量校验；2B：找词可用（29-case 21 正确 / 4 错版 / 4 弃答，F1 0.8138，0.32s/首）。",
            "workflow": "字幕/歌词默认走程序化：B 站现成字幕 + 多源 LRC + 缓存；轻量 AI 节点（2B）可做候选选源 / 读音猜词 / 分块打轴校验；0.8B 不跑 AI 歌词工作流。",
        },
        "evidence": "0.8B：29-case 17/8/4（F1 0.6804，0.23s/首）· 控制台 68.8 C · 意图 10/20；2B：29-case 21/4/4/0（F1 0.8138，0.32s/首）· 控制台 82.8 B · 意图 12/20",
        "upgrade_tip": "升级 t1 标准档（Qwen3.5-4B）：需可用内存 ≥6.2GB（推荐 16GB 机）或独显空闲显存 ≥3.6GB（独显 ≥4GB）",
        "online_alt": "弱机/离线替代：本地 Spark-X2.6-1.7B（找词最强 1B，1.65GB，29-case 24/29）或 DeepSeek（更准，需付费 Key）",
    },
    {
        "tier": "t1", "no": 1, "name": "标准", "short": "标准", "title": "标准档 · 控制台/歌词主力",
        "default_variant": "4b",
        "variants": {
            "4b": {
                "model_id": "local_qwen35_4b", "name": "Qwen3.5-4B", "params": "4.4B", "quant": "Q4_K_M",
                "file": "Qwen3.5-4B-Q4_K_M.gguf", "size_gb": 2.6, "port": 18102, "context": 16384,
                "license": "Apache-2.0", "source": "local", "source_label": "本地 llama-server",
                "weights_gb": 2.6, "kv_gb": 1.0, "runtime_gb": 0.6, "app_reserve_gb": 1.6, "concurrency_gb": 0.4,
                "asr_reserve_gb": 0.0, "disk_gb": 2.7, "min_avail_ram_gb": 6.2, "rec_ram_gb": 16.0,
                "min_free_vram_gb": 3.6, "min_threads": 4, "min_total_ram_gb": 8.0, "gpu_only": False,
                "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.68s/首（GPU 评测 0.68s）；纯 CPU 明显变慢",
                "role": "控制台、意图路由、歌词工作流主力（16GB 机推荐）",
            },
        },
        "caps": {
            "console": "控制台 / MCP 主力：95.0 A+（工具 95.7 / 参数 96.8 / 简洁 98.1 / 违规 2）；意图阶梯 14/20；工具调用、多轮、意图路由主用，写操作仍由宿主白名单 + confirm 硬闸门。",
            "lyric": "找词 29-case 19 正确 / 4 错版 / 6 弃答（65.5%，F1 0.7191，0.68s/首）；旧 6 锚点 4/6；难例弃答偏多。",
            "workflow": "字幕/歌词 AI 工作流主力：选源 / 读音猜词 / 分块打轴校验（宿主逐块校验 + 低置信回退程序化/人工）；长混剪难例交给 t2/t3。",
        },
        "evidence": "29-case 19/4/6/0（65.5%，F1 0.7191，0.68s/首）· 控制台 95.0 A+（违规 2）· 意图 14/20 · 旧 6 锚点 4/6",
        "upgrade_tip": "升级 t2 高配档（Qwen3.5-9B）：需独显 ≥8GB（空闲显存 ≥6.5GB）+ 内存 ≥16GB；8GB 机不可达",
        "online_alt": "在线替代：DeepSeek（控制台 97.7 A+）/ Ling-3.3-flash / 千问网页端（登录后免费）",
    },
    {
        "tier": "t2", "no": 2, "name": "高配", "short": "高配", "title": "高配档 · 本地全能",
        "default_variant": "9b",
        "variants": {
            "9b": {
                "model_id": "local_qwen35_9b", "name": "Qwen3.5-9B", "params": "9B", "quant": "Q4_K_M",
                "file": "Qwen3.5-9B-Q4_K_M.gguf", "size_gb": 5.4, "port": 18104, "context": 16384,
                "license": "Apache-2.0", "source": "local", "source_label": "本地 llama-server",
                "weights_gb": 5.3, "kv_gb": 1.5, "runtime_gb": 1.0, "app_reserve_gb": 2.0, "concurrency_gb": 0.5,
                "asr_reserve_gb": 0.0, "disk_gb": 5.6, "min_avail_ram_gb": 0.0, "rec_ram_gb": 32.0,
                "min_free_vram_gb": 6.5, "min_threads": 1, "min_total_ram_gb": 16.0, "gpu_only": True,
                "backend": ["cuda", "vulkan"], "speed": "≈1.31s/首（GPU 评测；首 token 较慢）",
                "role": "本地全能、长混剪 / 复杂仲裁；16GB 仅在独显 ≥8GB 或高配可用，8GB 机明确不可达",
            },
        },
        "caps": {
            "console": "本地全能高配：控制台 95.7 A+（工具 95.2 / 安全 95.2 / 违规 1）；意图阶梯 17/20（主行为 8/10）；复杂仲裁 / 多步任务本地首选。",
            "lyric": "本地最准：29-case 20 正确 / 3 错版 / 6 弃答（69.0%，F1 0.7716，1.31s/首）；旧 6 锚点 6/6；长混剪难例本地首选。",
            "workflow": "全量 AI 歌词工作流（找词 / 选版 / 读音猜词 / 分块打轴 / 校验 / 解释）；长混剪复杂仲裁本地首选。",
        },
        "evidence": "29-case 20/3/6/0（69.0%，F1 0.7716，1.31s/首）· 控制台 95.7 A+（违规 1）· 意图 17/20 · 旧 6 锚点 6/6 · 常驻显存 ≈6.0GB",
        "upgrade_tip": "升级 t3 网关档（千问四 A35B）：启动 8091 外部网关（python D:\\AI\\ctl\\ai_ctl.py start），或高配机（64GB 内存 + ≥24GB 显存）",
        "online_alt": "在线替代：DeepSeek deepseek-flash（6 难例 6/6、控制台 97.7 A+）/ 千问网页端（登录后免费）",
    },
    {
        "tier": "t3", "no": 3, "name": "网关档", "short": "千问四 A35B", "title": "网关档 · 千问四 A35B（最高升级）",
        "default_variant": "gw",
        "variants": {
            "gw": {
                "model_id": "local_qwen4_35b", "name": "Qwen4-35B-A3B（千问四 A35B）", "params": "35B 总参 / ≈3B 激活（MoE）",
                "quant": "外部网关托管", "file": "", "size_gb": 0.0, "port": 8091, "context": 32768,
                "license": "见网关模型卡（Qwen 许可）", "source": "external_gateway",
                "source_label": "8091 外部网关（D:\\AI\\ctl\\ai_ctl.py 管理，面板不启停）",
                "weights_gb": 0.0, "kv_gb": 0.0, "runtime_gb": 0.0, "app_reserve_gb": 0.0, "concurrency_gb": 0.0,
                "asr_reserve_gb": 0.0, "disk_gb": 0.0, "min_avail_ram_gb": 0.0, "rec_ram_gb": 64.0,
                "min_free_vram_gb": 24.0, "min_threads": 1, "min_total_ram_gb": 64.0, "gpu_only": True,
                "gateway": True, "backend": ["cuda", "gateway"], "speed": "≈21s/首（重模型网关）",
                "role": "MCP 多步任务 / 顶配仲裁 / 长上下文；本地不加载（网关托管，≈20GB 在网关机/SSD）",
                "role_long": "真实预算：本机不加载权重（0GB 本地内存/显存/磁盘）；网关机 ≈20GB 权重 + 长上下文 KV；本机仅需浏览器/应用预留 → 需 8091 网关在线或高配机（64GB 内存 + ≥24GB 显存）",
            },
        },
        "caps": {
            "console": "顶配全功能（千问四 A35B）：MCP 多步任务 / 顶配仲裁 / 长上下文最稳（旧 6 锚点 6/6、≈21s/首 重模型；写操作仍走宿主白名单 + confirm）。",
            "lyric": "顶配兜底：长混剪难例 / 低置信仲裁（旧口径 6/6）；延迟高 → 只在难例 / 低置信时调用。",
            "workflow": "网关 / 在线全量工作流：找词 / 读音猜词 / 分块打轴 / 校验 / 解释；由 8091 网关托管，面板不启停该进程。",
        },
        "evidence": "旧 6 锚点 6/6（21.11s/首，重资源外部网关）；本波次未重测 29-case / 控制台；作为最高升级 / 网关顶配位",
        "upgrade_tip": "启动 8091 外部网关：python D:\\AI\\ctl\\ai_ctl.py start；或在线替代：DeepSeek / Ling / 千问网页端",
        "online_alt": "在线高配替代：DeepSeek deepseek-flash / Ling-3.3-flash / 千问网页端（登录后免费）",
    },
]

#: 插件（高级模式单独列；不进主档默认路由；实验/可选）
W56_PLUGINS: List[Dict[str, Any]] = [
    {
        "id": "lyric_rerank", "plugin": True, "tier": "plugin", "label": "Spark-X2.6-1.7B", "name": "Spark-X2.6-1.7B",
        "model_id": "local_spark_1_7b", "params": "1.71B dense", "quant": "Q4_K_M", "file": "Spark-X2.6-1.7B-Q4_K_M.gguf",
        "size_gb": 1.65, "size_mb": 1687, "port": 18205, "context": 16384, "license": "Apache-2.0",
        "weights_gb": 1.7, "kv_gb": 0.4, "runtime_gb": 0.4, "app_reserve_gb": 1.5, "concurrency_gb": 0.3, "disk_gb": 1.7,
        "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.33s/首", "caps": {"console": "控制台 69.6 C（违规 8）→ 不主持控制台", "lyric": "找词/候选重排特化：29-case 24 正确 / 1 错版（82.8%，F1 0.8671）", "workflow": "找词选源 / 候选重排（高置信）；控制台与写操作交给主档"},
        "role": "找词 / 候选重排特化", "tag": "实验 / 可选", "note": "实验/可选：找词特化最强（29-case 82.8%）；不进默认路由",
        "capabilities": ["lyric_select", "lyric_rerank", "fuzzy_intent"],
    },
    {
        "id": "json_fallback", "plugin": True, "tier": "plugin", "label": "Qwen3-4B-Instruct-2507", "name": "Qwen3-4B-Instruct-2507",
        "model_id": "local_qwen3_4b", "params": "4B", "quant": "Q4_K_M", "file": "Qwen3-4B-Instruct-2507-Q4_K_M.gguf",
        "size_gb": 2.3, "size_mb": 2382, "port": 18101, "context": 16384, "license": "Apache-2.0",
        "weights_gb": 2.4, "kv_gb": 0.8, "runtime_gb": 0.6, "app_reserve_gb": 1.5, "concurrency_gb": 0.3, "disk_gb": 2.4,
        "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.81s/首", "caps": {"console": "控制台 90.7 A（安全 100、多轮 100、违规 1）", "lyric": "找词 29-case 19/4/4 + 2 格式失败（65.5%，F1 0.7494）", "workflow": "旧硬件 / JSON 严格回退（意图 16/20，0 个 0 分项）"},
        "role": "旧硬件 / JSON 安全回退", "tag": "实验 / 可选", "note": "实验/可选：旧硬件 / JSON 安全回退（控制台 90.7 A、安全 100）；不进默认路由",
        "capabilities": ["console_route", "lyric_align", "json_fallback"],
    },
    {
        "id": "multimodal", "plugin": True, "tier": "plugin", "label": "Gemma-4-E2B", "name": "Gemma-4-E2B",
        "model_id": "ext_gemma4_e2b", "params": "5.1B 总 / 2.3B 有效", "quant": "Q4_K_M", "file": "gemma-4-E2B-it-Q4_K_M.gguf",
        "size_gb": 2.9, "size_mb": 2963, "port": 18204, "context": 8192, "license": "Apache-2.0",
        "weights_gb": 2.9, "kv_gb": 0.6, "runtime_gb": 0.6, "app_reserve_gb": 1.5, "concurrency_gb": 0.3, "disk_gb": 2.9,
        "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.72s/首", "caps": {"console": "控制台 68.6 C（调禁用写工具 → 不主持控制台）", "lyric": "找词 29-case 21 正确但 3 次格式失败（F1 0.7726）", "workflow": "多模态可选（意图 16/20 最高）；默认不进路由"},
        "role": "多模态可选", "tag": "实验 / 可选", "note": "实验/可选：多模态可选；不进默认路由（有格式失败/越权风险）",
        "capabilities": ["multimodal", "fuzzy_intent"],
    },
    {
        "id": "tiny_readonly", "plugin": True, "tier": "plugin", "label": "Qwen3.5-0.8B", "name": "Qwen3.5-0.8B",
        "model_id": "local_qwen35_0_8b", "params": "0.8B", "quant": "Q4_K_M", "file": "Qwen3.5-0.8B-Q4_K_M.gguf",
        "size_gb": 0.5, "size_mb": 508, "port": 18201, "context": 8192, "license": "Apache-2.0",
        "weights_gb": 0.5, "kv_gb": 0.3, "runtime_gb": 0.3, "app_reserve_gb": 1.2, "concurrency_gb": 0.3, "disk_gb": 0.55,
        "backend": ["cuda", "vulkan", "cpu"], "speed": "≈0.23s/首", "caps": {"console": "只读问答 / 简单路由（68.8 C，仅只读）", "lyric": "不用于找词（17 正确 / 8 错版）", "workflow": "只读兜底（与 t0 共用权重）；不跑 AI 歌词工作流"},
        "role": "只读兜底（插件版）", "tag": "实验 / 可选", "note": "实验/可选：只读兜底插件版（与 t0 共用权重）；不进默认路由",
        "capabilities": ["readonly_qa"],
    },
]

#: 旧 8 刻度 → 4 主档 / 插件映射（高级模式折叠保留，不占主界面）
W56_LEGACY8: List[Dict[str, Any]] = [
    {"no": 1, "id": "t1_0_8b", "label": "0.8B 只读兜底", "maps_to": "t0", "maps_label": "t0 极低配（0.8B 变体）"},
    {"no": 2, "id": "t2_2b", "label": "Qwen3.5-2B 标准全能", "maps_to": "t0", "maps_label": "t0 极低配（16GB 默认 2B 变体）"},
    {"no": 3, "id": "t3_spark_1_7b", "label": "Spark-X2.6-1.7B 找词特化", "maps_to": "plugin:lyric_rerank", "maps_label": "高级插件 lyric_rerank"},
    {"no": 4, "id": "t4_qwen3_1_7b", "label": "Qwen3-1.7B 轻量实验", "maps_to": "t1", "maps_label": "t1 标准档（实验备选，未进主档）"},
    {"no": 5, "id": "t5_qwen3_4b_2507", "label": "Qwen3-4B-2507 安全均衡", "maps_to": "plugin:json_fallback", "maps_label": "高级插件 json_fallback"},
    {"no": 6, "id": "t6_qwen35_4b", "label": "Qwen3.5-4B 控制台最强", "maps_to": "t1", "maps_label": "t1 标准档"},
    {"no": 7, "id": "t7_qwen35_9b", "label": "Qwen3.5-9B 本地高配", "maps_to": "t2", "maps_label": "t2 高配档"},
    {"no": 8, "id": "t8_qwen4_35b", "label": "千问四 A35B 顶配全功能", "maps_to": "t3", "maps_label": "t3 网关档"},
]

W56_TIER_LEGACY_BUDGET: Dict[str, str] = {"t0": "eco", "t1": "balanced", "t2": "quality", "t3": "quality"}
_W56_TIER_ALIASES: Dict[str, str] = {
    "0": "t0", "t0": "t0", "极低配": "t0", "极低": "t0", "0.8b": "t0", "2b": "t0", "tiny": "t0", "low": "t0",
    "1": "t1", "t1": "t1", "标准": "t1", "标准档": "t1", "4b": "t1", "qwen35_4b": "t1", "standard": "t1", "balanced": "t1",
    "2": "t2", "t2": "t2", "高配": "t2", "高配档": "t2", "9b": "t2", "qwen35_9b": "t2", "high": "t2", "quality": "t2",
    "3": "t3", "t3": "t3", "网关": "t3", "网关档": "t3", "35b": "t3", "a35b": "t3", "qwen4_35b": "t3", "qwen4": "t3",
    "gateway": "t3", "千问四": "t3", "顶配": "t3",
    # 旧 8 刻度 id 兼容映射（W55 草稿/旧偏好）
    "t1_0_8b": "t0", "t2_2b": "t0", "t3_spark_1_7b": "t1", "t4_qwen3_1_7b": "t1",
    "t5_qwen3_4b_2507": "t1", "t6_qwen35_4b": "t1", "t7_qwen35_9b": "t2", "t8_qwen4_35b": "t3",
}

_W56_STATE_LABELS: Dict[str, str] = {
    "running": "已部署 · 运行中",
    "downloaded": "已部署 · 未启动（可一键启动）",
    "not_downloaded": "未部署（可一键后台下载并部署）",
    "missing": "未部署（无已验证下载源，需手动放置）",
    "need_gateway": "需启动 8091 网关",
    "locked": "不可达（已锁定）",
}
_W56_BOTTLENECK_LABELS: Dict[str, str] = {
    "ram": "缺内存", "vram": "缺显存", "disk": "缺磁盘", "gateway": "网关离线", "license": "许可证未接受",
}


def _w56_norm_tier(v: Any) -> str:
    """ai_tier 归一化：auto / t0 / t1 / t2 / t3（接受档号 0–3、别名、旧 8 刻度 id；非法 → auto）。"""
    s = str(v if v is not None else "").strip().lower()
    if not s or s in ("auto", "default", "自动", "推荐", "自动推荐"):
        return "auto"
    if s in W56_TIER_IDS:
        return s
    return _W56_TIER_ALIASES.get(s, "auto")


def _w56_norm_t0_model(v: Any) -> str:
    """t0 变体偏好：auto（8GB→0.8B / 16GB→2B）/ 0.8b / 2b；非法 → auto。"""
    s = str(v if v is not None else "").strip().lower()
    if not s or s in ("auto", "default", "自动"):
        return "auto"
    if s in ("0.8b", "08b", "qwen35_0_8b", "local_qwen35_0_8b", "tiny"):
        return "0.8b"
    if s in ("2b", "qwen35_2b", "local_qwen35_2b"):
        return "2b"
    return "auto"


def _w56_norm_plugins(v: Any) -> List[str]:
    """ai_plugins：仅保留已知插件 id（去重、保序、最多 8 个）；非 list → []。"""
    if not isinstance(v, (list, tuple)):
        return []
    out: List[str] = []
    for x in v:
        s = str(x or "").strip().lower()
        if s in W56_PLUGIN_IDS and s not in out:
            out.append(s)
    return out[:8]


def w56_tier_provider(tier: Any, variant: str = "auto", ram_total_gb: float = 0.0) -> str:
    """档位 → 本地/网关 provider id（t0 按变体解析：auto 时 ≥16GB→2B，否则 0.8B）。"""
    t = _w56_norm_tier(tier)
    if t == "auto":
        return ""
    for td in W56_TIERS:
        if td["tier"] == t:
            if t == "t0":
                vk = str(variant or "auto").lower()
                if vk not in ("0.8b", "2b"):
                    vk = "2b" if float(ram_total_gb or 0.0) >= float(td.get("variant_auto_ram_gb") or 16.0) else "0.8b"
                return str((td["variants"].get(vk) or {}).get("model_id") or td["variants"]["0.8b"]["model_id"])
            return str(td["variants"][td["default_variant"]]["model_id"])
    return ""


#: ASR 偏好 key → 网关 ASR provider id（按优先顺序）
ASR_PREF_MAP: Dict[str, Tuple[str, ...]] = {
    "auto": (),
    "cohere-nano": ("asr-local-cohere-nano",),
    "funasr-nano": ("asr-local-funasr-nano",),
    "firered-ctc": ("asr-local-firered-ctc",),
    "sensevoice-small": ("asr-local-sensevoice-small",),
    "faster-whisper-small": ("asr-local-small-cpu", "asr-local-small-gpu"),
}

#: ASR 偏好 key → 网关 benchmark 里的模型 key / 安装目录名（asr_models_root 下）
ASR_MODELS_META: List[Dict[str, Any]] = [
    {"key": "faster-whisper-small", "bench_key": "faster-whisper-small", "provider_ids": ["asr-local-small-cpu", "asr-local-small-gpu"],
     "label": "faster-whisper-small（生产基线）", "dir_kind": "prod", "dir_name": "faster-whisper-small",
     "pos": "端到端 acc 77.7% 最高，真实词级时间戳可靠；当前生产字幕链路（asr_worker.py）实际使用的模型"},
    {"key": "cohere-nano", "bench_key": "asr-local-cohere-nano", "provider_ids": ["asr-local-cohere-nano"],
     "label": "Cohere Transcribe 2.0 Nano int8", "dir_kind": "gateway", "dir_name": "cohere_nano_int8",
     "pos": "文本 CER 0.463 最低、1.38GB 内存、RTF 0.030，跨机低配默认；无真实词级时间戳"},
    {"key": "funasr-nano", "bench_key": "asr-local-funasr-nano", "provider_ids": ["asr-local-funasr-nano"],
     "label": "Fun-ASR-Nano int8", "dir_kind": "gateway", "dir_name": "funasr_nano_int8",
     "pos": "中文 CER 0.582 最好、分离人声端到端 76.7%（去 DADA 96.9%），中文主力；时间戳为伪均分"},
    {"key": "firered-ctc", "bench_key": "asr-local-firered-ctc", "provider_ids": ["asr-local-firered-ctc"],
     "label": "FireRedASR2-CTC int8", "dir_kind": "gateway", "dir_name": "fire_red_asr2_ctc_int8",
     "pos": "CTC 真实 token 时间戳 MAE 324ms 全场最低；仅 zh/en，峰值内存 16.6GB，整体准确率最低"},
    {"key": "sensevoice-small", "bench_key": "asr-local-sensevoice-small", "provider_ids": ["asr-local-sensevoice-small"],
     "label": "SenseVoice-Small int8", "dir_kind": "gateway", "dir_name": "sense_voice_2025-09-09",
     "pos": "最快最小（RTF 0.020、445MB）；无西语（空输出）、整曲需分块、CER 0.839 偏高"},
]

SEP_PROVIDER_IDS: Tuple[str, ...] = ("sep-local-onnx-cpu", "sep-local-onnx-gpu", "sep-local-pro-gpu", "sep-manual-web")

SCENES: List[Dict[str, Any]] = [
    {"id": "ktv", "name": "K 歌（KTV 实时）", "desc": "伴奏/消音 + 歌词读音对齐", "uses": ["STEM_SEP", "PHON_ALIGN"]},
    {"id": "home", "name": "首页歌词", "desc": "多源歌词文本检索为主", "uses": ["LYRIC_TEXT"]},
    {"id": "fullscreen", "name": "全屏歌词", "desc": "歌词文本 + 读音对齐打轴", "uses": ["LYRIC_TEXT", "PHON_ALIGN"]},
    {"id": "longmix", "name": "长混剪 / 串烧合集", "desc": "识曲取词失败或对齐降级：ASR 粗文本 + LLM 找词 + 对齐（+ 可选人声分离）",
     "uses": ["ASR", "LLM_SELECT", "PHON_ALIGN", "STEM_SEP"]},
    {"id": "batch", "name": "批量预生成", "desc": "整歌单预生成字幕 / 缓存：ASR + 对齐 + LLM 兜底（建议省电或标准档）",
     "uses": ["ASR", "LLM_SELECT", "PHON_ALIGN"]},
    {"id": "console", "name": "监控台对话（预留）", "desc": "LLM_CHAT：控制台/监控台对话与工具调用（由监控台侧接入，本面板只做选型展示）",
     "uses": ["LLM_CHAT"]},
]


def prefs_path() -> str:
    return os.environ.get("BM_AI_ABILITY_PREFS") or os.path.join(_MOD_DIR, "ai_ability_prefs.json")


def services_path() -> str:
    return os.environ.get("BM_AI_ABILITY_SERVICES") or os.path.join(_MOD_DIR, "ai_ability_services.json")


def _atomic_write_json(path: str, obj: Any) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def _read_json(path: str, default: Any = None) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def mask_key(key: Any) -> str:
    """API Key 掩码：只露前 3 + 末 4（不返回明文）。"""
    k = str(key or "")
    if not k:
        return ""
    if len(k) <= 10:
        return "****"
    return k[:3] + "****" + k[-4:]


def _norm_order(v: Any, limit: int = 32) -> Any:
    """provider_order 归一化：None 或 list[str]（形如 local_qwen35_9b / online_deepseek / custom_xxx；去重、截断）。"""
    if v is None or not isinstance(v, (list, tuple)):
        return None
    out: List[str] = []
    for x in v:
        s = str(x or "").strip()
        if not s or len(s) > 48 or not re.match(r"^[A-Za-z0-9_]+$", s):
            continue
        if s not in out:
            out.append(s)
        if len(out) >= limit:
            break
    return out or None


def _norm_prev(v: Any) -> Optional[Dict[str, Any]]:
    """prefer_local 快照归一化：只保留 {provider_order, enabled_online_providers}（各自可为 None）。"""
    if not isinstance(v, dict):
        return None
    return {"provider_order": _norm_order(v.get("provider_order")),
            "enabled_online_providers": _norm_order(v.get("enabled_online_providers"), 16)}


def normalize_prefs(raw: Any) -> Dict[str, Any]:
    """把任意 dict 归一化成合法偏好（纯函数；非法字段回落默认，不抛异常）。"""
    d = raw if isinstance(raw, dict) else {}
    out: Dict[str, Any] = copy.deepcopy(DEFAULT_PREFS)

    def _idlist(v: Any) -> Any:
        if v is None:
            return None
        if not isinstance(v, (list, tuple)):
            return None
        seen: List[str] = []
        for x in v:
            s = str(x or "").strip()
            if s and len(s) <= 64 and s not in seen:
                seen.append(s)
        return seen[:64]

    out["enabled_local_providers"] = _idlist(d.get("enabled_local_providers"))
    out["enabled_online_providers"] = _idlist(d.get("enabled_online_providers"))

    b = str(d.get("budget_override") or "auto").strip().lower()
    out["budget_override"] = b if b in BUDGETS else "auto"
    ap = str(d.get("asr_prefer") or "auto").strip().lower()
    out["asr_prefer"] = ap if ap in ASR_PREFS else "auto"
    al = str(d.get("asr_lang") or "auto").strip().lower()
    out["asr_lang"] = al if al in ASR_LANGS else "auto"
    out["stem_sep_enabled"] = bool(d.get("stem_sep_enabled", True))
    out["benchmark_offer_enabled"] = bool(d.get("benchmark_offer_enabled", True))
    # ---- W48 ----
    out["provider_order"] = _norm_order(d.get("provider_order"))
    out["prefer_local"] = bool(d.get("prefer_local", False))
    out["prefer_local_prev"] = _norm_prev(d.get("prefer_local_prev"))
    out["onboarded"] = bool(d.get("onboarded", False))
    out["auto_start_local"] = bool(d.get("auto_start_local", True))
    try:
        aum = int(float(d.get("auto_unload_min", 20)))
    except (TypeError, ValueError):
        aum = 20
    out["auto_unload_min"] = max(0, min(240, aum))
    try:
        out["recommend_applied_at"] = float(d.get("recommend_applied_at") or 0.0)
    except (TypeError, ValueError):
        out["recommend_applied_at"] = 0.0
    # ---- W56：AI 主档（auto/t0/t1/t2/t3）+ t0 变体 + 插件 ----
    out["ai_tier"] = _w56_norm_tier(d.get("ai_tier"))
    out["ai_tier_model"] = _w56_norm_t0_model(d.get("ai_tier_model"))
    out["ai_plugins"] = _w56_norm_plugins(d.get("ai_plugins"))
    # ---- W69 S5：s5_model / s5_tier / s5_reasoning / s5_declined / s5_consent_at（归一化；非法回落默认）----
    out["s5_model"] = _s5_norm_model(d.get("s5_model"))
    out["s5_tier"] = _s5_norm_tier(d.get("s5_tier"))
    out["s5_reasoning"] = _s5_norm_reasoning(d.get("s5_reasoning"))
    out["s5_declined"] = _s5_norm_declined(d.get("s5_declined"))
    try:
        out["s5_consent_at"] = float(d.get("s5_consent_at") or 0.0)
    except (TypeError, ValueError):
        out["s5_consent_at"] = 0.0

    customs: List[Dict[str, Any]] = []
    raw_c = d.get("custom_apis")
    if isinstance(raw_c, list):
        for c in raw_c[:16]:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "").strip()
            if not re.match(r"^custom_[a-z0-9_]{2,28}$", cid):
                continue
            if any(x["id"] == cid for x in customs):
                continue
            name = str(c.get("name") or "").strip()[:40]
            model = str(c.get("model") or "").strip()[:80]
            base = str(c.get("base_url") or "").strip()[:300].rstrip("/")
            if not re.match(r"^https?://[^\s]+$", base):
                continue
            key = str(c.get("api_key") or "").strip()[:400]
            try:
                created = float(c.get("created_at") or 0)
            except (TypeError, ValueError):
                created = 0.0
            customs.append({
                "id": cid, "name": name or model or cid, "base_url": base, "model": model,
                "api_key": key, "enabled": bool(c.get("enabled", True)), "created_at": created,
            })
    out["custom_apis"] = customs
    return out


def merge_prefs(cur: Dict[str, Any], patch: Dict[str, Any]) -> Dict[str, Any]:
    """把前端补丁合并进当前偏好（纯函数）。custom_apis 为整表替换语义：
    - 条目带非空 `api_key` → 更新 Key；不带/为空 → 保留同 id 原 Key；`clear_key: true` → 清空 Key。"""
    base = normalize_prefs(cur)
    p = patch if isinstance(patch, dict) else {}
    nxt = copy.deepcopy(base)
    if "enabled_local_providers" in p:
        nxt["enabled_local_providers"] = p["enabled_local_providers"]
    if "enabled_online_providers" in p:
        nxt["enabled_online_providers"] = p["enabled_online_providers"]
    if "budget_override" in p:
        nxt["budget_override"] = p["budget_override"]
    if "asr_prefer" in p:
        nxt["asr_prefer"] = p["asr_prefer"]
    if "asr_lang" in p:
        nxt["asr_lang"] = p["asr_lang"]
    if "stem_sep_enabled" in p:
        nxt["stem_sep_enabled"] = bool(p["stem_sep_enabled"])
    if "benchmark_offer_enabled" in p:
        nxt["benchmark_offer_enabled"] = bool(p["benchmark_offer_enabled"])
    if "custom_apis" in p and isinstance(p["custom_apis"], list):
        old_by_id = {c["id"]: c for c in base.get("custom_apis") or []}
        merged: List[Dict[str, Any]] = []
        now = time.time()
        for c in p["custom_apis"][:16]:
            if not isinstance(c, dict):
                continue
            cid = str(c.get("id") or "").strip()
            if not re.match(r"^custom_[a-z0-9_]{2,28}$", cid):
                continue
            old = old_by_id.get(cid) or {}
            item = dict(c)
            if item.get("clear_key"):
                item["api_key"] = ""
            elif not str(item.get("api_key") or "").strip():
                item["api_key"] = old.get("api_key") or ""
            if not item.get("created_at"):
                item["created_at"] = old.get("created_at") or now
            merged.append(item)
        nxt["custom_apis"] = merged
    # ---- W48：顺序 / 优先本地 / 引导 / 自动加载 ----
    if "provider_order" in p:
        nxt["provider_order"] = _norm_order(p.get("provider_order"))
    if "onboarded" in p:
        nxt["onboarded"] = bool(p.get("onboarded"))
    if "auto_start_local" in p:
        nxt["auto_start_local"] = bool(p.get("auto_start_local"))
    if "auto_unload_min" in p:
        nxt["auto_unload_min"] = p.get("auto_unload_min")
    if "prefer_local" in p:
        want = bool(p.get("prefer_local"))
        if want and not base.get("prefer_local"):
            # 开启：快照原状态 → 本地前置 + 屏蔽付费在线 LLM
            nxt["prefer_local_prev"] = {"provider_order": copy.deepcopy(base.get("provider_order")),
                                        "enabled_online_providers": copy.deepcopy(base.get("enabled_online_providers"))}
            cur_order = nxt.get("provider_order") if isinstance(nxt.get("provider_order"), list) else list(DEFAULT_PROVIDER_ORDER)
            loc_first = [x for x in cur_order if x in LOCAL_BRIDGE_ORDER]
            loc_first += [x for x in LOCAL_BRIDGE_ORDER if x not in loc_first]
            rest = [x for x in cur_order if x not in LOCAL_BRIDGE_ORDER]
            rest += [x for x in ("online_deepseek", "online_ling", "online_pollinations_anon") if x not in rest]
            nxt["provider_order"] = _norm_order(loc_first + rest)
            en = nxt.get("enabled_online_providers")
            if en is None or not isinstance(en, list):
                en = list(ONLINE_BUILTIN)
            nxt["enabled_online_providers"] = [x for x in en if x not in PAID_ONLINE]
            el = nxt.get("enabled_local_providers")
            if el is None or not isinstance(el, list):
                el = []
            for x in LOCAL_BRIDGE_ORDER[:5]:
                if x not in el:
                    el.append(x)
            nxt["enabled_local_providers"] = el
            nxt["prefer_local"] = True
        elif (not want) and base.get("prefer_local"):
            # 关闭：还原开启前的顺序与在线启用状态（没有快照则回默认）
            prev = base.get("prefer_local_prev") if isinstance(base.get("prefer_local_prev"), dict) else {}
            nxt["provider_order"] = _norm_order(prev.get("provider_order"))
            nxt["enabled_online_providers"] = _norm_order(prev.get("enabled_online_providers"), 16)
            nxt["prefer_local_prev"] = None
            nxt["prefer_local"] = False
        else:
            nxt["prefer_local"] = want
    if "recommend_applied_at" in p:
        nxt["recommend_applied_at"] = p.get("recommend_applied_at")
    # ---- W56：4 主档（ai_tier）/ t0 变体（ai_tier_model）/ 插件（ai_plugins），与旧预算 budget_override 兼容映射 ----
    if "ai_tier" in p:
        nxt["ai_tier"] = _w56_norm_tier(p.get("ai_tier"))
        if nxt["ai_tier"] != "auto" and "budget_override" not in p:
            nxt["budget_override"] = W56_TIER_LEGACY_BUDGET.get(nxt["ai_tier"], nxt.get("budget_override") or "auto")
    elif "budget_override" in p:
        nxt["ai_tier"] = "auto"
    if "ai_tier_model" in p:
        nxt["ai_tier_model"] = _w56_norm_t0_model(p.get("ai_tier_model"))
    if "ai_plugins" in p:
        nxt["ai_plugins"] = _w56_norm_plugins(p.get("ai_plugins"))
    # ---- W69 S5：s5_model / s5_tier / s5_reasoning / s5_declined / s5_consent_at ----
    if "s5_model" in p:
        nxt["s5_model"] = _s5_norm_model(p.get("s5_model"))
    if "s5_tier" in p:
        nxt["s5_tier"] = _s5_norm_tier(p.get("s5_tier"))
    if "s5_reasoning" in p:
        nxt["s5_reasoning"] = _s5_norm_reasoning(p.get("s5_reasoning"))
    if "s5_declined" in p:
        nxt["s5_declined"] = p.get("s5_declined")
    if "s5_consent_at" in p:
        nxt["s5_consent_at"] = p.get("s5_consent_at")
    return normalize_prefs(nxt)


def public_prefs(prefs: Dict[str, Any]) -> Dict[str, Any]:
    p = normalize_prefs(prefs)
    out = copy.deepcopy(p)
    out["custom_apis"] = [
        {
            "id": c["id"], "name": c["name"], "base_url": c["base_url"], "model": c["model"],
            "enabled": bool(c["enabled"]), "has_key": bool(c["api_key"]),
            "key_masked": mask_key(c["api_key"]), "created_at": c["created_at"],
        }
        for c in p["custom_apis"]
    ]
    return out


# ---------------------------------------------------------------------------
# 2. 偏好读写 / 生效（写文件 + 同步网关 + 同步歌词桥接）
# ---------------------------------------------------------------------------

def load_prefs() -> Dict[str, Any]:
    with _LOCK:
        raw = _read_json(prefs_path(), None)
        if raw is None:
            return normalize_prefs({})
        return normalize_prefs(raw)


def save_prefs(prefs: Dict[str, Any]) -> Dict[str, Any]:
    clean = normalize_prefs(prefs)
    with _LOCK:
        _atomic_write_json(prefs_path(), clean)
    return clean


def _all_gateways() -> List[Any]:
    """进程内网关实例：本模块单例 + 歌词编排器私有的已缓存 Gateway（若存在）。"""
    out: List[Any] = []
    try:
        import ai_capability_gateway as gmod
        out.append(gmod.get_gateway())
    except Exception:
        pass
    try:
        import lyric_orchestrator as lo  # type: ignore
        holder = getattr(lo, "_V2_GATEWAY_HOLDER", None)
        g2 = holder.get("gw") if isinstance(holder, dict) else None
        if g2 is not None and all(g2 is not g for g in out):
            out.append(g2)
    except Exception:
        pass
    return out


def _apply_to_gateways(prefs: Dict[str, Any]) -> None:
    """把面板开关应用到进程内网关实例（尽力而为，逐项容错）。"""
    b = prefs.get("budget_override") or "auto"
    for gw in _all_gateways():
        try:
            gw.set_budget_override(None if b == "auto" else b, persist=False)
        except Exception:
            pass
        try:
            by_id = getattr(gw, "_by_id", None)
            if isinstance(by_id, dict):
                for pid in SEP_PROVIDER_IDS:
                    p = by_id.get(pid)
                    if p is not None:
                        p.enabled = bool(prefs.get("stem_sep_enabled", True))
        except Exception:
            pass
        try:
            gw.cfg.setdefault("benchmark", {})["enabled"] = bool(prefs.get("benchmark_offer_enabled", True))
        except Exception:
            pass
        try:
            gw.cfg.setdefault("asr_routing", {})["lang"] = str(prefs.get("asr_lang") or "auto")
        except Exception:
            pass


def _persist_gateway_budget(budget: str) -> Dict[str, Any]:
    """只写最小化的 gateway_config.json：读-改-写 budget_override（不写任何 Key）。"""
    try:
        import ai_capability_gateway as gmod
        path = gmod._default_config_path()
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    data = _read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    data["budget_override"] = None if budget == "auto" else budget
    try:
        _atomic_write_json(path, data)
        return {"ok": True, "path": path}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120], "path": path}


def _custom_env_name(cid: str) -> str:
    return "BM_LLM_CUSTOM_KEY_" + re.sub(r"[^A-Za-z0-9]", "_", cid.upper())


def _sync_bridge(prefs: Dict[str, Any]) -> None:
    """把自定义 OpenAI 兼容 API 注册进 llm_lyric_bridge（运行时 PROFILES/AUTO_ORDER，尽力而为）。"""
    try:
        import llm_lyric_bridge as b
    except Exception:
        return
    try:
        customs = prefs.get("custom_apis") or []
        want = {c["id"]: c for c in customs}
        for c in customs:
            pid = c["id"]
            env_name = _custom_env_name(pid)
            if c.get("api_key"):
                os.environ[env_name] = c["api_key"]
            b.PROFILES[pid] = {
                "kind": "online", "base_url": c["base_url"], "model": c["model"] or "default",
                "label": (c.get("name") or c["model"] or pid) + "（自定义 API）",
                "key_env": (env_name,),
            }
            if pid not in tuple(b.AUTO_ORDER):
                b.AUTO_ORDER = tuple(list(b.AUTO_ORDER) + [pid])
        for pid in [p for p in list(b.PROFILES.keys()) if p.startswith("custom_") and p not in want]:
            b.PROFILES.pop(pid, None)
            try:
                os.environ.pop(_custom_env_name(pid), None)
            except Exception:
                pass
            b.AUTO_ORDER = tuple(x for x in b.AUTO_ORDER if x != pid)
    except Exception:
        pass


def _public_effective(prefs: Dict[str, Any]) -> Dict[str, Any]:
    return public_prefs(prefs)


def update_prefs(body: Any) -> Dict[str, Any]:
    """POST /api/ai_ability/prefs：读-改-写 ai_ability_prefs.json，并同步网关/桥接。

    W48：body 里带 `apply_recommended: true` 时，按当前硬件/网络算出推荐组合并写入
    enabled_local_providers / provider_order / asr_prefer / stem_sep_enabled（+ recommend_applied_at）。
    """
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须为 JSON 对象"}
    # W56：档位保存前置校验 —— 不允许保存超出当前硬件可达范围的主档 / t0 变体（auto 永远允许）
    if ("ai_tier" in body) or ("ai_tier_model" in body):
        _want_t = _w56_norm_tier(body.get("ai_tier")) if "ai_tier" in body else ""
        _want_m = _w56_norm_t0_model(body.get("ai_tier_model")) if "ai_tier_model" in body else ""
        try:
            _pl = w56_plan(prefs=load_prefs(), probe_ports=False)
            _rows = {r["tier"]: r for r in (_pl.get("tiers") or [])}
            _bad_row, _bad_id = None, ""
            if "ai_tier" in body and _want_t not in ("auto", ""):
                _r0 = _rows.get(_want_t) or {}
                if not _r0.get("reachable"):
                    _bad_row, _bad_id = _r0, _want_t
            if _bad_row is None and "ai_tier_model" in body and _want_m in ("0.8b", "2b"):
                _vv = (((_rows.get("t0") or {}).get("variants") or {}).get(_want_m) or {})
                if _vv and not _vv.get("reachable"):
                    _bad_row = {"label": "t0 变体 " + _want_m, "no": 0, "lock_reason": _vv.get("lock_reason") or "硬件不足",
                                "bottleneck": _vv.get("bottleneck") or ""}
                    _bad_id = "t0:" + _want_m
            if _bad_row is not None:
                _mx = _pl.get("max_reachable") or ""
                _mxrow = _rows.get(_mx) or {}
                return {"ok": False, "reason": "tier_unreachable",
                        "error": "%s 超出当前硬件可达范围：%s" % (_bad_id, _bad_row.get("lock_reason") or "硬件不足"),
                        "tier": (_want_t or "t0"), "bottleneck": _bad_row.get("bottleneck") or "",
                        "lock_reason": _bad_row.get("lock_reason") or "",
                        "max_reachable": _mx, "max_no": _pl.get("max_no"), "max_label": _mxrow.get("label") or "",
                        "plan": _pl, "prefs": public_prefs(load_prefs())}
        except Exception as _e:
            return {"ok": False, "reason": "tier_check_failed", "error": "档位硬件校验失败：%s: %s" % (_e.__class__.__name__, str(_e)[:100])}
    applied_rec: Optional[Dict[str, Any]] = None
    with _LOCK:
        cur = load_prefs()
        nxt = merge_prefs(cur, body)
        if body.get("apply_recommended"):
            hw, net = _hw_net_snapshot()
            rec = recommend_plan(hw, net, nxt)
            ap = rec.get("apply") or {}
            if ap.get("enabled_local_providers"):
                nxt["enabled_local_providers"] = ap["enabled_local_providers"]
            if ap.get("provider_order"):
                nxt["provider_order"] = ap["provider_order"]
            if ap.get("asr_prefer"):
                nxt["asr_prefer"] = ap["asr_prefer"]
            if "stem_sep_enabled" in ap:
                nxt["stem_sep_enabled"] = bool(ap["stem_sep_enabled"])
            if nxt.get("prefer_local"):
                en = nxt.get("enabled_online_providers")
                if en is None or not isinstance(en, list):
                    en = list(ONLINE_BUILTIN)
                nxt["enabled_online_providers"] = [x for x in en if x not in PAID_ONLINE]
            nxt["recommend_applied_at"] = time.time()
            applied_rec = rec
        saved = save_prefs(nxt)
    _sync_bridge(saved)
    _apply_to_gateways(saved)
    out: Dict[str, Any] = {"ok": True, "prefs": public_prefs(saved), "saved_at": time.time(),
                           "ai_tier": saved.get("ai_tier") or "auto",
                           "ai_tier_model": saved.get("ai_tier_model") or "auto",
                           "ai_plugins": list(saved.get("ai_plugins") or []),
                           "budget_override": saved.get("budget_override") or "auto"}
    if applied_rec is not None:
        out["applied"] = {
            "enabled_local_providers": saved.get("enabled_local_providers"),
            "provider_order": saved.get("provider_order"),
            "enabled_online_providers": saved.get("enabled_online_providers"),
            "asr_prefer": saved.get("asr_prefer"),
            "stem_sep_enabled": saved.get("stem_sep_enabled"),
            "prefer_local": bool(saved.get("prefer_local")),
            "recommend_applied_at": saved.get("recommend_applied_at"),
        }
        out["recommend"] = {"tier": applied_rec.get("tier"), "summary": applied_rec.get("summary"),
                            "recommended": applied_rec.get("recommended"), "warnings": applied_rec.get("warnings") or []}
    return out


def set_budget(budget: Any) -> Dict[str, Any]:
    """POST /api/ai_ability/budget：切换预算档（内存单例 + 最小化 gateway_config.json 持久化）。"""
    b = str(budget or "").strip().lower() or "auto"
    if b not in BUDGETS:
        return {"ok": False, "error": "未知预算档位：%r（可选 auto/eco/balanced/quality）" % (budget,)}
    with _LOCK:
        cur = load_prefs()
        cur["budget_override"] = b
        cur["ai_tier"] = "auto"      # W56：手动切旧预算档 → 主档复位 auto（避免两套选择冲突）
        saved = save_prefs(cur)
    _apply_to_gateways(saved)
    persist = _persist_gateway_budget(b)
    return {
        "ok": True, "budget_override": b, "ai_tier": "auto", "persist": persist,
        "env_budget_override": bool(os.environ.get("AI_GW_BUDGET")),
        "prefs": public_prefs(saved),
    }


# ---------------------------------------------------------------------------
# 3. 网络/文件探测小工具
# ---------------------------------------------------------------------------

def _port_open(host: str, port: int, timeout: float = 0.3) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(max(0.05, float(timeout)))
    try:
        return s.connect_ex((host, int(port))) == 0
    except Exception:
        return False
    finally:
        try:
            s.close()
        except Exception:
            pass


def _file_info(path: str) -> Dict[str, Any]:
    try:
        st = os.stat(path)
        if os.path.isfile(path):
            return {"exists": True, "size_mb": round(st.st_size / 1048576.0, 1)}
    except Exception:
        pass
    return {"exists": False, "size_mb": 0.0}


def _http_get_json(url: str, api_key: str = "", timeout: float = 3.0) -> Dict[str, Any]:
    """只读 GET（/models 之类）：不跟随重定向以外的副作用，不记录/回传 Key。"""
    import urllib.request
    import urllib.error
    headers = {"Accept": "application/json", "User-Agent": "bm-aiab/1.0"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as r:
            raw = r.read(65536)
            status = int(getattr(r, "status", 200) or 200)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except Exception:
            data = None
        return {"ok": 200 <= status < 300, "status": status, "data": data, "error": ""}
    except urllib.error.HTTPError as e:
        return {"ok": False, "status": int(getattr(e, "code", 0) or 0), "data": None, "error": ("HTTP %s" % getattr(e, "code", ""))}
    except Exception as e:
        return {"ok": False, "status": 0, "data": None, "error": "%s: %s" % (e.__class__.__name__, str(e)[:100])}


def _models_probe(base_url: str, api_key: str, timeout: float = 4.0) -> Dict[str, Any]:
    url = str(base_url or "").rstrip("/") + "/models"
    r = _http_get_json(url, api_key, timeout=timeout)
    out: Dict[str, Any] = {"http_ok": bool(r.get("ok")), "http_status": int(r.get("status") or 0), "error": r.get("error") or ""}
    data = r.get("data")
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        out["models_count"] = len(data["data"])
        out["models_sample"] = [str(x.get("id") or "")[:60] for x in data["data"][:5] if isinstance(x, dict)]
    elif isinstance(data, list):
        out["models_count"] = len(data)
        out["models_sample"] = [str((x.get("id") if isinstance(x, dict) else x) or "")[:60] for x in data[:5]]
    return out


def _llama_health_ok(port: int, timeout: float = 1.0) -> bool:
    """llama-server 是否「真正就绪」：GET /health → 200 且 status=ok。

    W50 实测（Qwen3.5-2B，18103）：llama-server 先监听端口（1.07s），约 0.7s 后才把状态置 ok；
    加载中 /health 返回 503 {"error":{"message":"Loading model"}}，/v1/chat/completions 同样 503。
    只看端口会过早判「就绪」→ 自动拉起后的第一条聊天 503。这里以 /health 为准；若服务没有 /health
    （404/405，非 llama-server 的 OpenAI 兼容服务）则退回「端口在监听」不误伤。
    """
    try:
        r = _http_get_json("http://127.0.0.1:%d/health" % int(port), "", timeout=max(0.3, float(timeout)))
    except Exception:
        return False
    st = int(r.get("status") or 0)
    if r.get("ok") and 200 <= st < 300:
        d = r.get("data")
        return bool(not isinstance(d, dict) or str(d.get("status") or "ok").lower() in ("ok", "ready"))
    if st in (404, 405):
        return _port_open("127.0.0.1", int(port), timeout=0.25)
    return False


# ---------------------------------------------------------------------------
# 4. 自管 llama-server 记录（deploy / undeploy）
# ---------------------------------------------------------------------------

def load_services() -> Dict[str, Any]:
    d = _read_json(services_path(), {})
    if not isinstance(d, dict):
        d = {}
    if not isinstance(d.get("services"), dict):
        d["services"] = {}
    return d


def _save_services(d: Dict[str, Any]) -> None:
    _atomic_write_json(services_path(), d)


def _pid_image_name(pid: int) -> str:
    """通过 tasklist 查 PID 的映像名（只读；用于避免误杀未知/复用 PID 的进程）。"""
    try:
        r = subprocess.run(["tasklist", "/FI", "PID eq %d" % int(pid), "/FO", "CSV", "/NH"],
                           capture_output=True, timeout=4.0, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        txt = (r.stdout or b"").decode("utf-8", "replace").replace("\r", "")
        for line in txt.split("\n"):
            line = line.strip()
            if not line or line.startswith("INFO:") or line.startswith("信息:"):
                continue
            if line.startswith('"'):
                return line.split('"')[1].lower()
    except Exception:
        pass
    return ""


def _catalog_by_pid(pid: str) -> Optional[Dict[str, Any]]:
    pid = _PID_ALIASES.get(str(pid or ""), str(pid or ""))   # W51：旧 id ext_qwen35_0_8b → local_qwen35_0_8b
    for e in LOCAL_CATALOG:
        if e["pid"] == pid:
            return e
    return None


def _deploy_cmd(entry: Dict[str, Any]) -> Tuple[List[str], str]:
    model_path = os.path.join(MODELS_DIR, entry["file"])
    args = [a.replace("{file}", model_path) for a in (entry.get("args") or [])]
    # W69 S5：S5 小模型按偏好改写 --reasoning/--reasoning-budget/-ngl，并允许 BM_S5_BACKEND 选后端 exe（非 S5 条目原样，仅走下行）
    if entry.get("s5_sid"):
        args = _s5_args_for_deploy(entry, args)
        return [_s5_llama_exe()] + args, model_path
    return [LLAMA_EXE] + args, model_path


def _manual(reason: str, hint: str = "", note: str = "", **kw: Any) -> Dict[str, Any]:
    out = {"ok": False, "reason": reason, "manual_required": True, "hint": hint, "note": note}
    out.update(kw)
    return out


def _do_deploy(pid: str, entry: Optional[Dict[str, Any]], gw_prov: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    hint = str((gw_prov or {}).get("start_hint") or "")
    if entry is None:
        return _manual("unknown_model", hint, "不在本地模型白名单内，拒绝操作")
    if not entry.get("managed"):
        return _manual("manual_required", hint or "python D:\\AI\\ctl\\ai_ctl.py start",
                       "该模型由外部网关管理（8091），「AI 能力」面板不启动/不结束它；请按引导命令手动操作", port=entry.get("port"))
    port = int(entry.get("port") or 0)
    if port not in MANAGED_PORTS:
        return _manual("port_not_whitelisted", hint, "端口不在面板可管理白名单（18101–18104 / 18201–18205）内", port=port)
    if not os.path.isfile(LLAMA_EXE):
        return _manual("exe_missing", hint, "未找到 llama-server.exe（%s），请在桌面按引导命令手动启动" % LLAMA_EXE, port=port)
    model_path = os.path.join(MODELS_DIR, entry["file"])
    if not os.path.isfile(model_path):
        return _manual("model_missing", hint, "未找到模型文件（%s），请先部署模型权重或按引导命令手动启动" % model_path, port=port)
    if _port_open("127.0.0.1", port):
        return _manual("port_busy", hint,
                       "端口 %d 已被占用（可能已在运行或由手动启动的进程监听）；面板不会重复启动，也不会结束未知进程" % port,
                       port=port, already_running=True)
    cmd, _mp = _deploy_cmd(entry)
    log_path = os.path.join(tempfile.gettempdir(), "bm_aiab_llama_%s_%d.log" % (re.sub(r"[^a-z0-9_]", "_", pid), port))
    try:
        logf = open(log_path, "ab")
    except Exception:
        logf = None
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    try:
        # W69 S5（8766 CUDA 可见性修复）：子进程侧剥离 CUDA_VISIBLE_DEVICES=-1 / NVIDIA_VISIBLE_DEVICES=none 等禁用值，
        # 并在 nvidia-smi 可见时显式 CUDA_VISIBLE_DEVICES=0；不改主进程 os.environ（详见 VERIFY.md §CUDA）
        proc = subprocess.Popen(cmd, cwd=os.path.dirname(LLAMA_EXE) or None, stdin=subprocess.DEVNULL,
                                stdout=logf or subprocess.DEVNULL, stderr=subprocess.STDOUT,
                                close_fds=True, creationflags=flags, env=_w69_child_env())
    except Exception as e:
        try:
            if logf:
                logf.close()
        except Exception:
            pass
        return _manual("spawn_failed", hint, "启动 llama-server 失败：%s: %s" % (e.__class__.__name__, str(e)[:120]), port=port)
    finally:
        try:
            if logf:
                logf.close()
        except Exception:
            pass
    up = False
    for _i in range(6):
        time.sleep(0.5)
        if _port_open("127.0.0.1", port, timeout=0.25):
            up = True
            break
        if proc.poll() is not None:
            break
    ready = False
    if up:
        # W50：端口监听 ≠ 模型就绪（加载中 /health=503、chat 也 503）→ 再等 /health 200（最长 3s；更慢的模型交给 ensure 继续等）
        for _j in range(12):
            if _llama_health_ok(port, timeout=0.8):
                ready = True
                break
            if proc.poll() is not None:
                break
            time.sleep(0.25)
    rec = {"id": pid, "pid": int(proc.pid), "port": port, "alias": entry.get("alias") or pid,
           "started_at": time.time(), "cmd": cmd, "log": log_path, "model": model_path}
    with _LOCK:
        s = load_services()
        s["services"][pid] = rec
        _save_services(s)
    exited = proc.poll()
    return {
        "ok": True, "action": "deploy", "id": pid, "pid": int(proc.pid), "port": port,
        "running": bool(up), "ready": bool(ready), "starting": bool(up is False and exited is None), "exited": exited,
        "log": log_path, "note": ("端口已监听且 /health 就绪，服务可用" if ready else
                                  ("端口已监听，模型加载中（首次可能需要 5–30 秒；就绪后自动可用）" if up else
                                   ("进程已退出（code=%s），请查看日志/引导命令" % exited if exited is not None else
                                    "进程已启动，模型加载中（首次可能需要 5–30 秒），稍后点「测试连接」确认"))),
    }


def _do_undeploy(pid: str, entry: Optional[Dict[str, Any]], gw_prov: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    hint = str((gw_prov or {}).get("start_hint") or "")
    port = int((entry or {}).get("port") or 0)
    with _LOCK:
        s = load_services()
        rec = s["services"].get(pid)
    if not rec:
        up = bool(port and _port_open("127.0.0.1", port, timeout=0.25))
        return _manual("not_managed", hint,
                       "该服务不是由「AI 能力」面板启动并登记的（可能是手动启动）；面板不会结束未知进程，请在你启动它的终端里关闭" + ("（端口 %d 当前在监听）" % port if up else ""),
                       port=port, running=up)
    rpid = int(rec.get("pid") or 0)
    rport = int(rec.get("port") or 0)
    if rport not in MANAGED_PORTS:
        return _manual("port_not_whitelisted", hint, "登记记录端口不在白名单内，拒绝操作", port=rport)
    if rpid <= 0:
        with _LOCK:
            s2 = load_services()
            s2["services"].pop(pid, None)
            _save_services(s2)
        return {"ok": True, "action": "undeploy", "id": pid, "note": "记录无效，已清理", "stopped": False}
    img = _pid_image_name(rpid)
    if not img:
        with _LOCK:
            s2 = load_services()
            s2["services"].pop(pid, None)
            _save_services(s2)
        return {"ok": True, "action": "undeploy", "id": pid, "note": "登记进程 %d 已不存在，已清理记录" % rpid, "stopped": False}
    if img != "llama-server.exe":
        with _LOCK:
            s2 = load_services()
            s2["services"].pop(pid, None)
            _save_services(s2)
        return _manual("pid_not_llama", hint,
                       "登记 PID %d 当前映像是 %s 而不是 llama-server.exe（可能已退出并被复用），拒绝结束" % (rpid, img),
                       port=rport)
    try:
        subprocess.run(["taskkill", "/PID", str(rpid), "/T", "/F"], capture_output=True, timeout=6.0,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception as e:
        return _manual("kill_failed", hint, "结束进程失败：%s: %s" % (e.__class__.__name__, str(e)[:100]), port=rport)
    stopped = False
    for _i in range(8):
        time.sleep(0.3)
        if not _port_open("127.0.0.1", rport, timeout=0.2):
            stopped = True
            break
    with _LOCK:
        s2 = load_services()
        s2["services"].pop(pid, None)
        _save_services(s2)
    return {"ok": True, "action": "undeploy", "id": pid, "pid": rpid, "port": rport, "stopped": bool(stopped),
            "note": "已结束面板启动的 llama-server（PID %d）" % rpid if stopped else "已发送结束指令，端口仍在释放中（稍后重试测试连接确认）"}


def _do_test_local(pid: str, entry: Optional[Dict[str, Any]], gw_prov: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    port = int((entry or {}).get("port") or (gw_prov or {}).get("local_port") or 0)
    out: Dict[str, Any] = {"ok": True, "action": "test", "id": pid, "port": port, "up": False, "note": ""}
    if not port:
        out.update({"ok": False, "note": "该模型没有固定端口（外部网关/未配置）"})
        return out
    up = _port_open("127.0.0.1", port, timeout=0.35)
    out["up"] = bool(up)
    if not up:
        out["note"] = "端口 %d 未监听（服务未启动）" % port
        out["hint"] = str((gw_prov or {}).get("start_hint") or "")
        return out
    pr = _models_probe("http://127.0.0.1:%d/v1" % port, "", timeout=1.6)
    out["http_ok"] = bool(pr.get("http_ok"))
    out["http_status"] = pr.get("http_status")
    out["models_count"] = pr.get("models_count")
    out["note"] = ("端口 %d 在监听；/v1/models 响应正常（HTTP %s）" % (port, pr.get("http_status"))) if pr.get("http_ok") else \
                  ("端口 %d 在监听；/v1/models 未按 OpenAI 兼容格式响应（%s）" % (port, pr.get("error") or ("HTTP %s" % pr.get("http_status"))))
    return out


def _do_test_remote(pid: str, api_key: str, base_url: str, has_key: bool, anon: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "action": "test", "id": pid, "has_key": bool(has_key), "note": ""}
    if anon:
        out["note"] = "免 Key 匿名公共接口：不做在线探测（可能限流/排队）"
        return out
    if not has_key or not api_key:
        out.update({"ok": False, "note": "未配置 API Key，无法测试"})
        return out
    if not base_url:
        out.update({"ok": False, "note": "缺少 Base URL"})
        return out
    pr = _models_probe(base_url, api_key, timeout=4.0)
    out.update({"http_ok": bool(pr.get("http_ok")), "http_status": pr.get("http_status"),
                "models_count": pr.get("models_count"), "models_sample": pr.get("models_sample") or []})
    out["ok"] = bool(pr.get("http_ok"))
    out["note"] = ("在线 API 可达（GET /models → HTTP %s%s）" % (
        pr.get("http_status"), ("，模型数 %s" % pr.get("models_count")) if pr.get("models_count") is not None else "")) \
        if pr.get("http_ok") else ("在线 API 探测失败：%s" % (pr.get("error") or ("HTTP %s" % pr.get("http_status"))))
    return out


def model_action(model_id: Any, action: Any) -> Dict[str, Any]:
    """POST /api/ai_ability/model_action：{id, action: deploy|undeploy|test|ensure}。

    W56：新增 action=ensure（档位切换/一键部署「确保模型可用」）：磁盘检查 → 缺文件且在白名单 → 后台下载（sha256/字节校验 + 失败丢弃 .part 回滚）；
    已下载未运行 → 白名单启动；已运行 → 直接返回。
    """
    mid = str(model_id or "").strip()
    act = str(action or "").strip().lower()
    if act not in ("deploy", "undeploy", "test", "ensure"):
        return {"ok": False, "reason": "bad_action", "error": "action 只支持 deploy / undeploy / test / ensure"}
    if not mid:
        return {"ok": False, "reason": "missing_id", "error": "缺少 id"}
    prefs = load_prefs()
    gw_prov = None
    try:
        import llm_lyric_bridge as b
        st = b._profile_status(mid, probe=False)
        gw_prov = {"start_hint": st.get("start_hint") or (b.PROFILES.get(mid) or {}).get("start_hint") or "",
                   "local_port": (b.PROFILES.get(mid) or {}).get("local_port")}
    except Exception:
        gw_prov = None
    # 1) 自定义 API：只支持 test
    for c in prefs.get("custom_apis") or []:
        if c["id"] == mid:
            if act != "test":
                return {"ok": False, "reason": "not_supported", "note": "自定义 API 只支持「测试连接」，不支持启动/卸载"}
            return _do_test_remote(mid, c.get("api_key") or "", c.get("base_url") or "", bool(c.get("api_key")))
    # 2) 内置在线/匿名模型：只支持 test
    if mid.startswith("online_"):
        if act != "test":
            return {"ok": False, "reason": "not_supported", "note": "在线模型无需部署/卸载，只支持「测试连接」"}
        try:
            import llm_lyric_bridge as b
            prof = b.PROFILES.get(mid) or {}
            kind = prof.get("kind")
            key, _src = b._resolve_key(prof) if kind == "online" else ("", "none")
            return _do_test_remote(mid, key, str(prof.get("base_url") or ""), bool(key), anon=(kind == "anon"))
        except Exception as e:
            return {"ok": False, "reason": "bridge_unavailable", "error": str(e)[:120]}
    # 3) 本地模型：白名单
    entry = _catalog_by_pid(mid)
    if entry is None:
        # 允许 bridge 里已存在但不在目录的本地 profile（只 test）
        try:
            import llm_lyric_bridge as b
            prof = b.PROFILES.get(mid) or {}
        except Exception:
            prof = {}
        if prof.get("kind") == "local" and act == "test":
            port = int(prof.get("local_port") or 0)
            up = bool(port and _port_open("127.0.0.1", port, timeout=0.35))
            return {"ok": True, "action": "test", "id": mid, "port": port, "up": up,
                    "note": ("端口 %d 在监听" % port) if up else ("端口 %d 未监听（服务未启动）" % port),
                    "hint": str(prof.get("start_hint") or "")}
        return _manual("unknown_model", str(prof.get("start_hint") or ""), "不在本地模型白名单内，拒绝操作")
    if act == "test":
        return _do_test_local(mid, entry, gw_prov)
    if act == "deploy":
        return _do_deploy(mid, entry, gw_prov)
    if act == "ensure":
        return _ensure_model(mid, entry, gw_prov)
    return _do_undeploy(mid, entry, gw_prov)


# ---------------------------------------------------------------------------
# 4b. W48：推荐组合 / 一键部署 / 一键测试 / 后台下载 / 按需自动加载
# ---------------------------------------------------------------------------

_AS_LOCK = threading.RLock()
_AS_STATE: Dict[str, Any] = {"last_fail": {}}      # pid -> 最近一次自动加载失败时间
_TOUCH_AT: Dict[str, float] = {}
_HW_CACHE: Dict[str, Any] = {"at": 0.0, "hw": {}}

_DL_LOCK = threading.RLock()
_DL_TASKS: Dict[str, Dict[str, Any]] = {}
_DL_LOADED: Dict[str, Any] = {"at": 0.0}


def reset_runtime_state() -> None:
    """清空进程内缓存/任务（仅供离线验证与诊断；不写盘、不结束任何进程）。"""
    with _AS_LOCK:
        _AS_STATE["last_fail"] = {}
        _TOUCH_AT.clear()
    _HW_CACHE.update({"at": 0.0, "hw": {}})
    with _DL_LOCK:
        _DL_TASKS.clear()
        _DL_LOADED["at"] = 0.0


def _int(v: Any, d: int = 0) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return d


def _dedup_ids(seq: Sequence[Any]) -> List[str]:
    out: List[str] = []
    for x in seq or []:
        s = str(x or "")
        if s and s not in out:
            out.append(s)
    return out


def _effective_order_from_prefs(prefs: Dict[str, Any], known: Optional[Sequence[str]] = None) -> List[str]:
    """生效的 provider 顺序：prefs.provider_order（存在的 id 依其顺序）+ 其余按默认顺序补齐。"""
    base = list(known) if known else list(DEFAULT_PROVIDER_ORDER)
    saved = (prefs or {}).get("provider_order")
    if not isinstance(saved, (list, tuple)):
        return base
    out: List[str] = []
    for x in saved:
        s = str(x or "")
        if s in base and s not in out:
            out.append(s)
    for x in base:
        if x not in out:
            out.append(x)
    return out


def _local_allowed(prefs: Dict[str, Any], pid: str) -> bool:
    lst = (prefs or {}).get("enabled_local_providers")
    if lst is None or not isinstance(lst, (list, tuple)):
        return True
    return pid in [str(x) for x in lst]


def _model_pick(pid: str, models_dir: str, role: str, reason: str) -> Dict[str, Any]:
    """从 LOCAL_CATALOG 取一个模型条目并补文件存在性（纯登记，不探测端口/不启动）。"""
    e = _catalog_by_pid(pid) or {}
    fname = e.get("file") or ""
    path = os.path.join(models_dir, fname) if fname else ""
    exists = bool(fname and os.path.isfile(path))
    return {
        "id": pid, "label": e.get("alias") or pid, "role": role, "file": fname, "model_path": path,
        "size_mb": round(float(e.get("size_mb") or 0), 1), "port": int(e.get("port") or 0),
        "managed": bool(e.get("managed")), "bridge": bool(e.get("bridge")),
        "exists": exists, "vram_need_mb": int(e.get("vram_need_mb") or 0), "reason": reason,
    }


def _asr_pick(ram_mb: int, asr_installed: Optional[Dict[str, bool]], asr_prefer: str) -> Dict[str, Any]:
    """ASR：按 W44 实测路由结论选 1 个（低内存 → SenseVoice；常规 → Cohere Nano；用户已选且已部署 → 尊重偏好）。"""
    inst = asr_installed if isinstance(asr_installed, dict) else {}
    def _ok(k: str) -> bool:
        return bool(inst.get(k, True)) if asr_installed is None else bool(inst.get(k, False))
    meta = {m["key"]: m for m in ASR_MODELS_META}
    chain = ["cohere-nano", "funasr-nano", "sensevoice-small", "faster-whisper-small"]
    reason_extra = ""
    if asr_prefer and asr_prefer != "auto" and asr_prefer in meta and _ok(asr_prefer):
        key = asr_prefer
        reason_extra = "；用户已在「服务与重资源」选择且已部署 → 尊重用户偏好"
    elif ram_mb and ram_mb < 8000:
        key = next((k for k in ["sensevoice-small"] + chain if _ok(k)), "sensevoice-small")
        reason_extra = "；内存 < 8GB → 选最小最快的 SenseVoice-Small（445MB）"
    else:
        key = next((k for k in chain if _ok(k)), "cohere-nano")
    m = meta.get(key) or {}
    return {"id": key, "label": m.get("label") or key, "provider_ids": list(m.get("provider_ids") or []),
            "installed": bool(_ok(key)), "reason": (m.get("pos") or "") + reason_extra}


def recommend_plan(hw: Optional[Dict[str, Any]] = None, net: Optional[Dict[str, Any]] = None,
                   prefs: Optional[Dict[str, Any]] = None, asr_installed: Optional[Dict[str, bool]] = None,
                   online_ready: Optional[Sequence[str]] = None, models_dir: Optional[str] = None,
                   sep_path: str = "") -> Dict[str, Any]:
    """按电脑配置推荐「每种类型只选 1 个」的模型组合（纯函数；只读文件存在性，不探测端口/不启动进程）。

    分档（主找词 LLM；W51 按实测更新，完整矩阵见 work/ai_scheme/AI_SCHEME.md）：
      high      独显 显存≥12GB 且 内存≥16GB → Qwen3.5-9B（+ 2B 轻量/控制台）
      mid_high  独显 显存≥6GB（6–8G）      → Qwen3.5-2B 默认（中配备选 4B：质量档/难例）
      mid       独显 显存≥3.5GB            → Qwen3.5-2B（找词+控制台同用）
      gpu_small 独显 显存≥2GB              → Qwen3.5-2B（控制台也用 2B；0.8B 仅极低配）
      cpu_ok    无独显 内存≥16GB 且 ≥6 线程 → Qwen3.5-2B（纯 CPU 约 3–10s/首）
      cpu_low   无独显 内存≥8GB             → Qwen3.5-2B（旧 1.5B 实测 1/6 已淘汰）
      weak      内存<8GB                    → 不推荐本地大模型（付费 DeepSeek / 规则兜底；控制台只读类可 0.8B 应急；免费在线 GLM 不再默认推荐）
    控制台/MCP（工具调用、省 token）默认用 Qwen3.5-2B（控制台 82.8 B）；9B 只留给高配找词/长混剪；
    Qwen3.5-0.8B 仅弱机/离线只读类应急（68.8 C，不用于找词）；写操作必须保留宿主白名单+confirm 硬闸门。
    """
    hw = hw if isinstance(hw, dict) else {}
    net = net if isinstance(net, dict) else {}
    prefs_n = normalize_prefs(prefs)
    mdir = models_dir or MODELS_DIR
    has_nv = bool(hw.get("has_nvidia"))
    vram_total = _int(hw.get("vram_total_mb"))
    vram_free = _int(hw.get("vram_free_mb"))
    ram = _int(hw.get("ram_total_mb"))
    cpus = _int(hw.get("cpu_logical"), 1) or 1
    gpu_name = str(hw.get("gpu_name") or "")
    net_online = net.get("online")
    ram_gb = round(ram / 1024.0, 1) if ram else 0.0
    vram_gb = round(vram_total / 1024.0, 1) if vram_total else 0.0
    vram_free_gb = round(vram_free / 1024.0, 1) if vram_free else 0.0

    # ---- 分档（W51 选型矩阵，以实测为准）----
    # 9B 高配首选（旧 6 锚点 6/6）｜2B 默认双用（29-case 21/4/4/0、0.32s、控制台 82.8 B）｜4B 中配备选｜
    # 0.8B 仅弱机/离线只读类应急（68.8 C，不用于找词）｜1.5B（1/6）与 Qwen3-4B（3/6）淘汰
    if has_nv and vram_total >= 11000 and ram >= 16000:
        tier, tier_label = "high", "高配（≥12GB 独显）"
        llm_id, mini_id, ctl_id = "local_qwen35_9b", "local_qwen35_2b", "local_qwen35_2b"
        llm_why = "显存 %.1fGB / 内存 %.0fGB：Qwen3.5-9B（Q4 5.4GB，需 ≈6.5GB 空闲显存，常驻 ≈6.0GB）高配找词/长混剪难例本地首选（旧 6 锚点 6/6）" % (vram_gb, ram_gb)
    elif has_nv and vram_total >= 6000:
        tier, tier_label = "mid_high", "中高配"
        llm_id, mini_id, ctl_id = "local_qwen35_2b", "local_qwen35_4b", "local_qwen35_2b"
        llm_why = "显存 %.1fGB：9B 需 ≈6.5GB 偏紧；Qwen3.5-2B（Q4 1.2GB，需 ≈1.6GB）默认双用（29-case 21/4/4/0、0.32s/首）；中配备选 Qwen3.5-4B（Q4 2.6GB，需 ≈3.5GB，旧 6 锚点 4/6）留给质量档/难例" % vram_gb
    elif has_nv and vram_total >= 3500:
        tier, tier_label = "mid", "中配（独显）"
        llm_id, mini_id, ctl_id = "local_qwen35_2b", "", "local_qwen35_2b"
        llm_why = "显存 %.1fGB：Qwen3.5-2B（Q4 1.2GB，需 ≈1.6GB）正确率接近在线、0.32s/首，找词/控制台都够用" % vram_gb
    elif has_nv and vram_total >= 2000:
        tier, tier_label = "gpu_small", "入门独显"
        llm_id, mini_id, ctl_id = "local_qwen35_2b", "", "local_qwen35_2b"
        llm_why = "显存 %.1fGB：Qwen3.5-2B（需 ≈1.6GB）可全载入，找词+控制台同用（控制台 82.8 B）；仅当显存/内存极紧才降到 0.8B（68.8 C，仅只读类）" % vram_gb
    elif (not has_nv) and ram >= 16000 and cpus >= 6:
        tier, tier_label = "cpu_ok", "CPU 标准（无独显）"
        llm_id, mini_id, ctl_id = "local_qwen35_2b", "", "local_qwen35_2b"
        llm_why = "无独显、内存 %.0fGB / %d 线程：Qwen3.5-2B（Q4 1.2GB）纯 CPU 可跑（约 3–10s/首），比 4B/9B 实用（9B/4B 需独显）" % (ram_gb, cpus)
    elif (not has_nv) and ram >= 8000:
        tier, tier_label = "cpu_low", "CPU 轻量（无独显）"
        llm_id, mini_id, ctl_id = "local_qwen35_2b", "", "local_qwen35_2b"
        llm_why = "无独显、内存 %.0fGB：Qwen3.5-2B（Q4 1.2GB）纯 CPU 可跑但较慢（约 3–10s/首）；旧 Qwen2.5-1.5B 实测仅 1/6 已淘汰；仅需控制台只读/极低配再降到 0.8B（508MB，68.8 C，仅应急）" % ram_gb
    else:
        tier, tier_label = "weak", "低配弱机"
        llm_id, mini_id, ctl_id = "", "", ("local_qwen35_0_8b" if ram >= 3500 else "")
        llm_why = "内存 %.0fGB / %d 线程：最低限度本地模型 Qwen3.5-0.8B（508MB，68.8 C，仅只读类/应急，不用于找词）；找词改用付费 DeepSeek 或回退旧逻辑（免费在线 GLM 不再默认推荐）" % (ram_gb or 0, cpus)

    rec: Dict[str, Any] = {}
    targets: List[Tuple[str, Dict[str, Any]]] = []
    if llm_id:
        rec["llm"] = _model_pick(llm_id, mdir, "主找词 LLM（歌词找词/选句/填词）", llm_why)
        targets.append(("llm", rec["llm"]))
        if mini_id and mini_id != llm_id:
            if mini_id == "local_qwen35_4b":
                rec["llm_mini"] = _model_pick(
                    mini_id, mdir, "中配备选 LLM（质量档/长混剪难例；6–8G 独显可选）",
                    "中配备选：Qwen3.5-4B（Q4 2.6GB，需 ≈3.5GB 显存；旧 6 锚点 4/6）——切「质量」档或遇长混剪难例时用；默认仍走 2B")
            elif mini_id == "local_qwen35_2b":
                rec["llm_mini"] = _model_pick(
                    mini_id, mdir, "轻量兜底 LLM",
                    "轻量兜底/批量/低负载：Qwen3.5-2B（Q4 1.2GB，W45 29-case 21/4/4/0、0.32s/首）")
            else:
                rec["llm_mini"] = _model_pick(mini_id, mdir, "轻量兜底 LLM", "轻量兜底（CPU 友好）")
            targets.append(("llm_mini", rec["llm_mini"]))
    if ctl_id:
        ctl_why = ("AI 控制台/MCP（工具调用、省 token）默认用 2B 足够（W45 控制台 82.8 B、0.24s/次）；比 9B 便宜，别把重模型浪费在控制台；写操作仍由宿主/MCP 白名单+confirm 硬闸门把关"
                   if ctl_id == "local_qwen35_2b" else
                   "AI 控制台/MCP 的最低限度兜底：0.8B（508MB、0.23s/次、控制台 68.8 C）——仅只读查询类，且必须宿主硬闸门；复杂操作请回退 DeepSeek 或 2B")
        rec["control"] = _model_pick(ctl_id, mdir, "控制台轻量模型（AI 控制台/管软件）", ctl_why)
        if all(ctl_id != t[1]["id"] for t in targets):
            targets.append(("control", rec["control"]))

    # ---- ASR / 预留资产 / 人声分离 ----
    rec["asr"] = _asr_pick(ram, asr_installed, str(prefs_n.get("asr_prefer") or "auto"))
    for a in AUX_ASSETS:
        p = os.path.join(mdir, a["rel"].replace("/", os.sep))
        rec[a["key"]] = {"id": a["id"], "label": a["label"], "path": p, "present": bool(os.path.isfile(p)),
                         "wired": bool(a["wired"]), "optional": True, "size_mb": a["size_mb"], "reason": a["reason"]}
    sep_p = sep_path or os.path.join(_MOD_DIR, "models", "Kim_Vocal_2.onnx")
    sep_ok = bool(os.path.isfile(sep_p))
    sep_on = bool(sep_ok and tier != "weak")
    rec["stem_sep"] = {"id": "stem_sep_onnx", "label": "Kim_Vocal_2.onnx（人声分离/强消音）", "path": sep_p,
                       "exists": sep_ok, "recommended_enabled": sep_on,
                       "reason": ("重资源功能（CPU/GPU 消音）：本机显存/内存足够 → 建议开启" if sep_on else
                                  ("弱机建议关闭以省资源" if sep_ok else "本机未找到 Kim_Vocal_2.onnx → 暂不可用"))}

    # ---- 缺失下载 ----
    missing: List[Dict[str, Any]] = []
    for role, t in targets:
        if t.get("exists"):
            continue
        spec = DOWNLOAD_WHITELIST.get(t["id"])
        entry = _catalog_by_pid(t["id"]) or {}
        downloadble = bool(spec and entry.get("managed"))
        item = {"id": t["id"], "label": t["label"], "role": role, "file": t["file"], "model_path": t["model_path"],
                "size_mb": t["size_mb"], "downloadable": downloadble}
        if downloadble:
            item["url"] = spec.get("url") or ""
            item["sha256"] = spec.get("sha256") or ""
            item["hint"] = 'curl.exe -L --retry 3 -C - -o "%s" "%s"' % (t["model_path"], spec.get("url") or "")
        else:
            item["hint"] = ("请手动获取 %s 并放到 %s（本机未登记该模型已验证的下载源，故不自动下载；放好后点「一键部署」）"
                            % (t["file"] or t["id"], mdir))
        missing.append(item)

    # ---- 在线 ----
    ready = _dedup_ids(online_ready or [])
    ready_paid = [x for x in ready if x in PAID_ONLINE]
    online_info = {"has_online_key": bool(ready_paid), "ready": ready, "paid": ready_paid,
                   "note": ("已配置在线 Key（%s）：仅作本地不可用时的兜底，优先本地可省在线费用" % ("、".join(ready_paid))
                            if ready_paid else "未配置付费在线 Key：纯本地 / 匿名兜底")}

    # ---- W64：免费在线 API 不再默认推荐（GLM 已从免费清单移除；本地 1B/2B 更准更省）/ 网页端定位（不纳入自动路由）----
    _customs = [c for c in (prefs_n.get("custom_apis") or []) if isinstance(c, dict)]
    _glm = next((c for c in _customs if str(c.get("id") or "") == "custom_glm"), None)
    free_api = {
        "id": "", "label": "免费在线 API 不再默认推荐（已移除 GLM）",
        "configured": bool(_glm and _glm.get("enabled", True) and _glm.get("api_key")),
        "why": "W64 实测：找词本地 Spark-X2.6-1.7B 24/29（0.35s、1.65GB）> 本地 2B 21/29 > 本地 9B 20/29；免费在线 GLM 6 难例仅 3/6、43.7s，弱于本地模型 → 不再作为默认推荐",
        "how": "找词请优先用本地模型（AI 能力 → 本地模型，或插件 lyric_rerank Spark-1.7B / 2B）；如已自配 custom_glm 仍可在「模型接入」里单独启用（不破坏已有配置）",
        "fallback": [{"id": "online_deepseek", "why": "付费最准：6 难例 6/6、控制台 97.7 A+、≈¥0.006/首"},
                     {"id": "online_pollinations_anon", "why": "免 Key 匿名兜底：控制台 87.9 B、1 次/45 秒/网络"}],
    }
    web_info = {
        "auto_route": False,
        "note": "网页端（千问/DeepSeek/Kimi/豆包/元宝）匿名不可靠：千问连首条也会弹滑块、其余登录墙；ChatGPT 403、Duck.ai 后端报错 → 仅作『人工登录后的备用』，不纳入自动路由",
        "sites": [
            {"id": "qianwen", "anon_ok": False, "need_login": True, "note": "匿名首条曾可用，现连首条也遇滑块；登录态需人工维护"},
            {"id": "deepseek_web", "anon_ok": False, "need_login": True, "note": "未登录直接跳 /sign_in"},
            {"id": "kimi", "anon_ok": False, "need_login": True, "note": "发送即弹登录墙"},
            {"id": "doubao", "anon_ok": False, "need_login": True, "note": "发送后跳登录页"},
            {"id": "yuanbao", "anon_ok": False, "need_login": True, "note": "首屏微信扫码；临时对话未验证"},
        ],
    }
    online_info.update({"free_api": free_api, "web": web_info})

    # ---- 建议写入的配置（一键应用推荐）----
    rec_locals = _dedup_ids([t["id"] for _, t in targets if (t.get("bridge") and t["id"])])
    if rec_locals:
        others_local = [x for x in LOCAL_BRIDGE_ORDER if x not in rec_locals]
        rest_local = []
        online_seq: List[str] = []
        if net_online is not False:
            paid = [x for x in (ready_paid or ["online_deepseek", "online_ling"]) if x in ONLINE_BUILTIN]
            if not prefs_n.get("prefer_local"):
                online_seq += [x for x in paid]
            online_seq += ["online_pollinations_anon"]
        customs = [c["id"] for c in (prefs_n.get("custom_apis") or []) if c.get("enabled", True)]
        apply_order = _dedup_ids(rec_locals + others_local + rest_local + online_seq + customs)
    else:
        apply_order = []

    # ---- 一句话画像摘要 ----
    head_parts: List[str] = []
    if has_nv:
        head_parts.append("%s · %.0fGB 显存（空闲 %.1fGB）" % (gpu_name or "NVIDIA 独显", vram_gb, vram_free_gb))
    else:
        head_parts.append("无 NVIDIA 独显")
    head_parts.append("内存 %.0fGB" % ram_gb if ram_gb else "内存未知")
    head_parts.append("网络：" + ("在线" if net_online is True else ("离线" if net_online is False else "未探测")))
    tail_parts: List[str] = []
    if rec.get("llm"):
        tail_parts.append("%s（找词）" % rec["llm"]["label"])
    if rec.get("llm_mini"):
        tail_parts.append("%s（轻量）" % rec["llm_mini"]["label"])
    if rec.get("control"):
        tail_parts.append("%s（控制台）" % rec["control"]["label"])
    tail_parts.append("%s（ASR）" % rec["asr"]["label"].split("（")[0])
    summary = " · ".join(head_parts) + " → 推荐：" + " + ".join(tail_parts)

    # ---- 提示（短）----
    warnings: List[str] = []
    if rec.get("llm") and has_nv:
        need = int(rec["llm"].get("vram_need_mb") or 0)
        if need and vram_free and vram_free < need:
            warnings.append("当前空闲显存 %.1fGB 低于 %s 所需约 %dMB：启动可能失败，建议先关闭占显存的程序再加载" % (vram_free_gb, rec["llm"]["label"], need))
    if net_online is False:
        warnings.append("当前离线：在线模型不可用，仅推荐本地")
    if not rec.get("llm"):
        warnings.append("本机配置偏低：建议改用「配置在线 API」（更省心）；仅用规则兜底也能出结果")
    nd = [m for m in missing if not m.get("downloadable")]
    if nd:
        warnings.append("缺失且无已验证下载源的模型：%s → 需手动放置（见 missing_downloads 的 hint）" % "、".join(m["label"] for m in nd))
    if prefs_n.get("prefer_local") and not any(t.get("exists") for _, t in targets):
        warnings.append("已开启「优先本地模型」，但本地模型尚未就绪：首次使用时会尝试自动加载，失败则回退（付费在线已被屏蔽）")
    if net_online is None:
        warnings.append("网络未探测：在线模型是否可用需运行一键测试确认")

    can_local_only = bool(rec.get("llm") and (rec["llm"].get("exists") or any(m["id"] == rec["llm"]["id"] and m.get("downloadable") for m in missing)))
    apply_cfg = {"enabled_local_providers": rec_locals or None,
                 "provider_order": apply_order or None,
                 "asr_prefer": rec["asr"]["id"] if rec["asr"].get("installed") else "auto",
                 "stem_sep_enabled": bool(sep_on)}
    return {
        "ok": True, "tier": tier, "tier_label": tier_label, "summary": summary,
        "basis": {"cpu_name": str(hw.get("cpu_name") or ""), "cpu_logical": cpus, "ram_mb": ram, "ram_gb": ram_gb,
                  "has_nvidia": has_nv, "gpu_name": gpu_name, "vram_total_mb": vram_total, "vram_free_mb": vram_free,
                  "vram_gb": vram_gb, "vram_free_gb": vram_free_gb, "network_online": net_online,
                  "tier": tier, "tier_label": tier_label, "prefer_local": bool(prefs_n.get("prefer_local"))},
        "recommended": rec,
        "roles": {
            "llm": "主找词 LLM（歌词找词/选句/填词）",
            "llm_mini": "轻量兜底 LLM（批量/低负载时）",
            "control": "控制台轻量模型（AI 控制台/管软件，省 token）",
            "asr": "语音识别 ASR",
            "embed": "向量（可选·预留）", "rerank": "重排（可选·预留）", "stem_sep": "人声分离/强消音",
        },
        "missing_downloads": missing,
        "can_local_only": bool(can_local_only),
        "online": online_info,
        "warnings": warnings,
        "apply": apply_cfg,
        "role_note": "AI 控制台/MCP（管软件/调接口/改配置）默认用 Qwen3.5-2B（控制台 82.8 B）；Qwen3.5-0.8B 只在弱机/离线作只读类应急（68.8 C，必须宿主硬闸门）；找词最强 1B 档为 Spark-X2.6-1.7B（29-case 24/1/4/0，0.35s，1.65GB）；9B 只留给高配通用/长混剪。在线：免费在线不再默认推荐（GLM 已从免费清单移除）、付费最准 DeepSeek；网页端不纳入自动路由。",
        "scheme": dict(AI_SCHEME_REF),
        "generated_at": time.time(),
    }


# ---------------------------------------------------------------------------
# 4c. W56：4 主档 + 插件 —— 硬件 / 目录 / 状态 / 自动推荐 / 路由（契约 API 最小 fallback）
#     只读探测（文件 / 端口 / 磁盘 / 缓存硬件），不启动任何进程、不下载、不改用户数据。
# ---------------------------------------------------------------------------

def _w56_gb(x: Any) -> float:
    try:
        return round(float(x), 2)
    except (TypeError, ValueError):
        return 0.0


def _w56_fmt_gbf(x: Any) -> str:
    s = "%.1f" % _w56_gb(x)
    return s[:-2] if s.endswith(".0") else s


def _w56_disk_free_gb(path: Optional[str] = None) -> float:
    """模型目录所在卷的可用空间（GB；失败返回 -1）。只读 statvfs/disk_usage。"""
    try:
        import shutil
        p = path or MODELS_DIR
        while p and not os.path.isdir(p):
            parent = os.path.dirname(p)
            if parent == p:
                break
            p = parent
        return round(shutil.disk_usage(p).free / float(1 << 30), 1)
    except Exception:
        return -1.0


def _w56_port_up(port: int, probe_ports: bool = True) -> bool:
    if not port or not probe_ports:
        return False
    try:
        return bool(_port_open("127.0.0.1", int(port), timeout=0.18))
    except Exception:
        return False


def _w56_gateway_up(probe: bool = True) -> bool:
    if not probe:
        return False
    try:
        return bool(_port_open("127.0.0.1", W56_GATEWAY_PORT, timeout=0.2))
    except Exception:
        return False


def w56_hardware(refresh: bool = False, raw_hw: Optional[Dict[str, Any]] = None,
                 gateway_up: Optional[bool] = None, disk_free_gb: Optional[float] = None) -> Dict[str, Any]:
    """GET /api/hardware 契约形状（最小 fallback；只读）。也可传入 raw_hw 供离线验证/估算。

    口径：ram.avail_gb / vram.free_gb 为「可用」值（契约要求按可用内存/可用显存判断可达）。
    """
    raw: Dict[str, Any] = raw_hw if isinstance(raw_hw, dict) else {}
    if not raw:
        try:
            if refresh:
                raw = _hw_net_snapshot(refresh=True)[0] or {}
            else:
                raw = _hw_cached(45.0) or {}
        except Exception:
            raw = {}
    raw = raw if isinstance(raw, dict) else {}
    has_nv = bool(raw.get("has_nvidia")) or _int(raw.get("vram_total_mb")) > 0
    ram_total_mb = _int(raw.get("ram_total_mb"))
    ram_avail_mb = _int(raw.get("ram_avail_mb")) or ram_total_mb
    vram_total_mb = _int(raw.get("vram_total_mb")) if has_nv else 0
    vram_free_mb = _int(raw.get("vram_free_mb")) if has_nv else 0
    if vram_total_mb > 0:
        vram_free_mb = max(0, min(vram_free_mb, vram_total_mb))
    gpu_name = str(raw.get("gpu_name") or "")
    if has_nv:
        backend = "cuda" if ("nvidia" in gpu_name.lower() or str(raw.get("source") or "") == "nvidia-smi") else "vulkan"
    else:
        backend = "cpu"
    if gateway_up is None:
        if isinstance(raw.get("gateway_8091_up"), bool):
            gateway_up = bool(raw["gateway_8091_up"])
        else:
            gateway_up = _w56_gateway_up(True)
    disk_free = float(disk_free_gb) if disk_free_gb is not None else _w56_disk_free_gb()
    try:
        import platform as _pf
        os_name = "%s %s" % (_pf.system(), _pf.release())
    except Exception:
        os_name = ""
    hw: Dict[str, Any] = {
        "ok": True, "ts": time.time(),
        "ram": {"total_gb": round(ram_total_mb / 1024.0, 1), "avail_gb": round(ram_avail_mb / 1024.0, 1)},
        "vram": {"total_gb": round(vram_total_mb / 1024.0, 1), "free_gb": round(vram_free_mb / 1024.0, 1)},
        "shared_gpu_gb": round(_int(raw.get("shared_gpu_mb")) / 1024.0, 1),
        "gpu": {"name": gpu_name, "backend": backend},
        "cpu": {"name": str(raw.get("cpu_name") or ""), "cores": _int(raw.get("cpu_logical"), 1) or 1,
                "arch": str(raw.get("cpu_arch") or "")},
        "disk": {"models_free_gb": disk_free, "models_dir": MODELS_DIR},
        "os": os_name,
        "bottleneck": [],
        "gateway_8091_up": bool(gateway_up), "gateway_port": W56_GATEWAY_PORT,
        "raw": {"ram_total_mb": ram_total_mb, "ram_avail_mb": ram_avail_mb, "has_nvidia": has_nv,
                "vram_total_mb": vram_total_mb, "vram_free_mb": vram_free_mb},
        "source": "ai_ability_api.w56_hardware.fallback",
    }
    bn: List[str] = []
    if hw["ram"]["avail_gb"] < 6.2:
        bn.append("ram")
    if hw["vram"]["free_gb"] < 3.6:
        bn.append("vram")
    if disk_free >= 0 and disk_free < 2.7:
        bn.append("disk")
    if not gateway_up:
        bn.append("gateway")
    hw["bottleneck"] = bn
    return hw


def _w56_hw_norm(hw: Any, probe_ports: bool = True, gateway_up: Optional[bool] = None) -> Dict[str, Any]:
    """把契约 hardware（或旧网关 raw hw）归一化为判定字段。未知内存按 8GB 保守估算并标 ram_unknown。"""
    h = hw if isinstance(hw, dict) else {}
    ram = h.get("ram") if isinstance(h.get("ram"), dict) else {}
    vram = h.get("vram") if isinstance(h.get("vram"), dict) else {}
    gpu = h.get("gpu") if isinstance(h.get("gpu"), dict) else {}
    cpu = h.get("cpu") if isinstance(h.get("cpu"), dict) else {}
    disk = h.get("disk") if isinstance(h.get("disk"), dict) else {}
    raw = h.get("raw") if isinstance(h.get("raw"), dict) else {}
    if not raw:
        # 兼容旧网关 raw hw（ram_total_mb/... 在顶层）
        raw = {"ram_total_mb": h.get("ram_total_mb"), "ram_avail_mb": h.get("ram_avail_mb"),
               "has_nvidia": h.get("has_nvidia"), "vram_total_mb": h.get("vram_total_mb"),
               "vram_free_mb": h.get("vram_free_mb"), "cpu_logical": h.get("cpu_logical")}
    ram_total = _w56_gb(ram.get("total_gb")) or round(_int(raw.get("ram_total_mb")) / 1024.0, 1)
    ram_avail = _w56_gb(ram.get("avail_gb")) or round(_int(raw.get("ram_avail_mb")) / 1024.0, 1) or ram_total
    ram_unknown = ram_total <= 0
    cores = _int(cpu.get("cores")) or _int(raw.get("cpu_logical")) or 0
    if ram_unknown:
        ram_total, ram_avail = 8.0, 4.8
        cores = cores or 4
    if cores <= 0:
        cores = 4 if ram_unknown else 1
    ram_avail = min(ram_avail, ram_total) if ram_total > 0 else ram_avail
    vram_total = max(0.0, _w56_gb(vram.get("total_gb")) or round(_int(raw.get("vram_total_mb")) / 1024.0, 1))
    vram_free = _w56_gb(vram.get("free_gb")) or round(_int(raw.get("vram_free_mb")) / 1024.0, 1)
    if vram_total <= 0:
        vram_total, vram_free = 0.0, 0.0
    else:
        vram_free = max(0.0, min(vram_free, vram_total))
    gw = h.get("gateway_8091_up")
    if gw is None:
        gw = h.get("gateway_up")
    if gateway_up is not None:
        gw = bool(gateway_up)
    gw_known = isinstance(gw, bool)
    gateway_up_v = bool(gw) if gw_known else _w56_gateway_up(bool(probe_ports))
    df = disk.get("models_free_gb")
    try:
        disk_free = float(df) if df is not None else _w56_disk_free_gb()
    except (TypeError, ValueError):
        disk_free = _w56_disk_free_gb()
    if disk_free < 0 and df is None:
        pass
    gpu_name = str(gpu.get("name") or h.get("gpu_name") or "")
    has_gpu = bool(gpu_name) or vram_total > 0 or bool(h.get("has_nvidia"))
    backend = str(gpu.get("backend") or ("cuda" if has_gpu and "nvidia" in gpu_name.lower() else ("vulkan" if has_gpu else "cpu")))
    return {
        "cpu_name": str(cpu.get("name") or h.get("cpu_name") or ""), "cores": int(cores),
        "ram_total_gb": round(ram_total, 1), "ram_avail_gb": round(ram_avail, 1), "ram_unknown": ram_unknown,
        "has_gpu": has_gpu, "gpu_name": gpu_name, "backend": backend,
        "vram_total_gb": round(vram_total, 1), "vram_free_gb": round(vram_free, 1),
        "disk_free_gb": round(disk_free, 1),
        "gateway_up": bool(gateway_up_v), "gateway_known": gw_known,
        "os": str(h.get("os") or ""),
    }


def _w56_need_of(v: Dict[str, Any], highspec: bool = False) -> Dict[str, Any]:
    return {"ram_gb": _w56_gb(v.get("min_avail_ram_gb")) or _w56_gb(v.get("min_total_ram_gb")),
            "ram_total_gb": _w56_gb(v.get("min_total_ram_gb")), "vram_gb": _w56_gb(v.get("min_free_vram_gb")),
            "disk_gb": _w56_gb(v.get("disk_gb")), "threads": int(v.get("min_threads") or 1),
            "gpu_only": bool(v.get("gpu_only")), "highspec": bool(highspec)}


def _w56_reach(v: Dict[str, Any], hwn: Dict[str, Any], installed: bool = False) -> Dict[str, Any]:
    """单变体可达性（可用内存 / 可用显存口径）。返回 {reachable,bottleneck,blocked_by,via,need,lock_reason}。"""
    is_gw = bool(v.get("gateway"))
    if is_gw:
        if hwn["gateway_up"]:
            return {"reachable": True, "bottleneck": "", "blocked_by": [], "via": "gateway", "need": {}, "lock_reason": ""}
        high = hwn["ram_total_gb"] >= 64.0 and hwn["vram_total_gb"] >= 24.0
        nd = _w56_need_of(v, highspec=high)
        cur = "内存 %sGB / 无独显" % _w56_fmt_gbf(hwn["ram_total_gb"]) if hwn["vram_total_gb"] <= 0 else \
              "内存 %sGB / 显存 %sGB" % (_w56_fmt_gbf(hwn["ram_total_gb"]), _w56_fmt_gbf(hwn["vram_total_gb"]))
        if high:
            extra = "（当前硬件已达高配门槛，启动网关即可启用）"
        else:
            extra = "；当前 %s，硬件也未达高配门槛" % cur
        lock = ("网关离线：需 8091 网关在线（%s），或高配机（内存 ≥64GB + 显存 ≥24GB）%s" % (W56_GATEWAY_CMD, extra))
        return {"reachable": False, "bottleneck": "gateway", "blocked_by": ["gateway"], "via": "",
                "need": nd, "lock_reason": lock}
    min_total = _w56_gb(v.get("min_total_ram_gb"))
    min_avail = _w56_gb(v.get("min_avail_ram_gb"))
    min_vram = _w56_gb(v.get("min_free_vram_gb"))
    min_thr = int(v.get("min_threads") or 1)
    gpu_only = bool(v.get("gpu_only"))
    gpu_ok = bool(hwn["vram_total_gb"] > 0 and hwn["vram_free_gb"] >= min_vram and hwn["ram_avail_gb"] >= 2.0)
    cpu_ok = bool((not gpu_only) and hwn["ram_avail_gb"] >= min_avail and hwn["ram_total_gb"] >= min_total
                  and hwn["cores"] >= min_thr)
    if gpu_ok:
        res = {"reachable": True, "bottleneck": "", "blocked_by": [], "via": "gpu", "need": {}, "lock_reason": ""}
    elif cpu_ok:
        res = {"reachable": True, "bottleneck": "", "blocked_by": [], "via": "cpu", "need": {}, "lock_reason": ""}
    else:
        blocked: List[str] = []
        if min_vram > 0 and hwn["vram_free_gb"] < min_vram:
            blocked.append("vram")
        if (not gpu_only) and (hwn["ram_avail_gb"] < min_avail or hwn["ram_total_gb"] < min_total or hwn["cores"] < min_thr):
            blocked.append("ram")
        if gpu_only and (hwn["ram_total_gb"] < min_total or hwn["ram_avail_gb"] < 2.0):
            if "ram" not in blocked:
                blocked.append("ram")
        if gpu_only:
            bottleneck = "ram" if ("ram" in blocked) else "vram"
        else:
            bottleneck = "ram" if ("ram" in blocked) else ("vram" if ("vram" in blocked) else "ram")
        res = {"reachable": False, "bottleneck": bottleneck, "blocked_by": blocked, "via": "",
               "need": _w56_need_of(v), "lock_reason": ""}
    if res["reachable"]:
        # 磁盘门槛：未安装且模型目录可用空间 < 权重 + 0.5GB 余量 → 缺磁盘（已安装的不再要求磁盘）
        dgb = _w56_gb(v.get("disk_gb"))
        if (not installed) and hwn["disk_free_gb"] >= 0 and dgb > 0 and hwn["disk_free_gb"] < dgb + 0.5:
            nd = _w56_need_of(v)
            nd["disk_gb"] = dgb
            return {"reachable": False, "bottleneck": "disk", "blocked_by": ["disk"], "via": "", "need": nd,
                    "lock_reason": "缺磁盘：需 ≥%s GB 可用（权重 %s GB + 余量 0.5GB），当前模型目录可用 %s GB"
                                   % (_w56_fmt_gbf(dgb + 0.5), _w56_fmt_gbf(dgb), _w56_fmt_gbf(hwn["disk_free_gb"]))}
    return res


def _w56_lock_reason_of(tier: str, v: Dict[str, Any], hwn: Dict[str, Any], rc: Dict[str, Any]) -> str:
    """不可达的具体瓶颈原因（缺内存/缺显存/缺磁盘/网关离线/许可证）。"""
    if rc.get("bottleneck") == "disk" or rc.get("lock_reason"):
        return rc["lock_reason"]
    ram_t = _w56_fmt_gbf(hwn["ram_total_gb"])
    ram_a = _w56_fmt_gbf(hwn["ram_avail_gb"])
    has_gpu = hwn["vram_total_gb"] > 0
    vram_t = _w56_fmt_gbf(hwn["vram_total_gb"])
    vram_f = _w56_fmt_gbf(hwn["vram_free_gb"])
    cur_gpu = ("显存 %sGB（空闲 %sGB）" % (vram_t, vram_f)) if has_gpu else "无独显"
    if tier == "t2":
        if hwn["ram_total_gb"] < 16.0:
            return ("缺内存：Qwen3.5-9B 需 ≥16GB 内存 + 独显 ≥8GB（空闲显存 ≥6.5GB）；当前内存 %sGB / %s → 8GB 机明确不可达，不推荐"
                    % (ram_t, cur_gpu))
        return ("缺显存：Qwen3.5-9B 需独显 ≥8GB（空闲显存 ≥6.5GB）+ ≥16GB 内存；当前 %s / 内存 %sGB → 8GB 机明确不可达，不推荐"
                % (cur_gpu, ram_t))
    if tier == "t1":
        return ("缺内存：Qwen3.5-4B 需可用内存 ≥6.2GB（推荐 16GB 机）或独显空闲显存 ≥3.6GB；当前可用内存 %sGB（总 %sGB）/ %s → 8GB 机仅短上下文临时运行，不推荐常驻"
                % (ram_a, ram_t, cur_gpu))
    if tier == "t0":
        return ("缺内存：需可用内存 ≥%sGB 或显存 ≥%sGB；当前可用内存 %sGB（总 %sGB）/ %s"
                % (_w56_fmt_gbf(v.get("min_avail_ram_gb")), _w56_fmt_gbf(v.get("min_free_vram_gb")), ram_a, ram_t, cur_gpu))
    return "当前硬件不满足该档预算：内存 %sGB（可用 %sGB）/ %s" % (ram_t, ram_a, cur_gpu)


def _w56_budget_of(v: Dict[str, Any]) -> Dict[str, Any]:
    w = _w56_gb(v.get("weights_gb")); kv = _w56_gb(v.get("kv_gb")); rt = _w56_gb(v.get("runtime_gb"))
    ar = _w56_gb(v.get("app_reserve_gb")); cq = _w56_gb(v.get("concurrency_gb")); asr = _w56_gb(v.get("asr_reserve_gb"))
    total = round(w + kv + rt + ar + cq + asr, 2)
    return {
        "weights_gb": w, "kv_gb": kv, "runtime_gb": rt, "app_reserve_gb": ar, "concurrency_gb": cq, "asr_reserve_gb": asr,
        "total_gb": total,
        "formula": "权重%s+KV%s+运行时%s+应用预留%s+并发余量%s%s=%sGB" % (
            _w56_fmt_gbf(w), _w56_fmt_gbf(kv), _w56_fmt_gbf(rt), _w56_fmt_gbf(ar), _w56_fmt_gbf(cq),
            ("+ASR预留%s" % _w56_fmt_gbf(asr)) if asr > 0 else "", _w56_fmt_gbf(total)),
        "min_ram_gb": _w56_gb(v.get("min_avail_ram_gb")), "rec_ram_gb": _w56_gb(v.get("rec_ram_gb")),
        "min_vram_gb": _w56_gb(v.get("min_free_vram_gb")), "disk_gb": _w56_gb(v.get("disk_gb")),
        "min_total_ram_gb": _w56_gb(v.get("min_total_ram_gb")), "min_threads": int(v.get("min_threads") or 1),
        "context": _int(v.get("context")), "backend": list(v.get("backend") or []), "speed": str(v.get("speed") or ""),
        "size_gb": _w56_gb(v.get("size_gb")),
    }


def _w56_variant_full(tier: str, vk: str, v: Dict[str, Any], hwn: Dict[str, Any], mdir: str,
                      probe_ports: bool, prefs_plugins: Sequence[str]) -> Dict[str, Any]:
    mid = str(v.get("model_id") or "")
    fpath = os.path.join(mdir, v["file"]) if v.get("file") else ""
    installed = bool(fpath and os.path.isfile(fpath))
    port = int(v.get("port") or 0)
    is_gw = bool(v.get("gateway"))
    port_up = bool(hwn["gateway_up"]) if is_gw else _w56_port_up(port, probe_ports)
    entry = _catalog_by_pid(mid) or {}
    spec = DOWNLOAD_WHITELIST.get(mid) or {}
    downloadable = bool((not is_gw) and spec.get("url") and entry.get("managed"))
    rc = _w56_reach(v, hwn, installed=installed)
    if not rc["reachable"]:
        rc["lock_reason"] = _w56_lock_reason_of(tier, v, hwn, rc)
    if not rc["reachable"]:
        state = "locked"
    elif is_gw:
        state = "running" if hwn["gateway_up"] else "need_gateway"
    elif port_up:
        state = "running"
    elif installed:
        state = "downloaded"
    elif downloadable:
        state = "not_downloaded"
    else:
        state = "missing"
    budget = _w56_budget_of(v)
    need = rc.get("need") or {}
    model = {
        "id": mid, "model_id": mid, "name": v.get("name") or mid, "params": v.get("params") or "",
        "quant": v.get("quant") or "", "file": v.get("file") or "", "size_gb": _w56_gb(v.get("size_gb")),
        "size_mb": int(round(_w56_gb(v.get("size_gb")) * 1024)), "port": port, "context": _int(v.get("context")),
        "license": v.get("license") or "", "source": v.get("source") or "local",
        "source_label": v.get("source_label") or ("外部网关" if is_gw else "本地 llama-server"),
        "backend": list(v.get("backend") or []), "speed": v.get("speed") or "", "role": v.get("role") or "",
        "role_long": v.get("role_long") or "", "exists": installed, "downloadable": downloadable,
        "installed": installed, "port_up": bool(port_up),
    }
    return {
        "tier": tier, "variant": vk, "model_id": mid, "model": model,
        "reachable": bool(rc["reachable"]), "locked": (not bool(rc["reachable"])),
        "bottleneck": rc.get("bottleneck") or "", "blocked_by": list(rc.get("blocked_by") or []),
        "via": rc.get("via") or "", "lock_reason": rc.get("lock_reason") or "",
        "need": need, "need_ram_gb": _w56_gb(need.get("ram_gb")), "need_vram_gb": _w56_gb(need.get("vram_gb")),
        "need_disk_gb": _w56_gb(need.get("disk_gb")),
        "state": state, "state_label": _W56_STATE_LABELS.get(state, state),
        "installed": bool(installed), "deployed": bool(state in ("running", "downloaded", "need_gateway")),
        "running": bool(state == "running"), "port_up": bool(port_up), "budget": budget,
        "download": {"downloadable": bool(downloadable), "whitelisted": bool(spec.get("url")),
                     "url": spec.get("url") or "", "repo": spec.get("repo") or "", "bytes": _int(spec.get("bytes")),
                     "sha256": spec.get("sha256") or "", "host": _w56_url_host(spec.get("url") or ""),
                     "license": spec.get("license") or v.get("license") or "",
                     "hint": _manual_download_hint(mid) if ((not installed) and not is_gw) else "",
                     "resume": "curl -C - 断点续传；面板后台下载失败会丢弃 .part（回滚、不覆盖已有权重）"},
    }


def _w56_url_host(u: str) -> str:
    try:
        m = re.match(r"^https?://([^/]+)", str(u or ""))
        return m.group(1) if m else ""
    except Exception:
        return ""


def _w56_pick_variant(tier_def: Dict[str, Any], variants: Dict[str, Dict[str, Any]], pref_model: str,
                      ram_total_gb: float) -> str:
    """t0 变体选择：手选优先（可达时）；auto → ≥16GB 默认 2B、否则 0.8B；首选不可达则换另一个可达的；都不可达回默认。"""
    vs = tier_def.get("variants") or {}
    keys = list(vs.keys())
    if tier_def.get("tier") != "t0":
        return str(tier_def.get("default_variant") or keys[0])
    auto = "2b" if float(ram_total_gb or 0.0) >= float(tier_def.get("variant_auto_ram_gb") or 16.0) else "0.8b"
    order: List[str] = []
    if pref_model in vs:
        order.append(pref_model)
    if auto in vs:
        order.append(auto)
    for k in ("0.8b", "2b"):
        if k in vs and k not in order:
            order.append(k)
    for k in order:
        if (variants.get(k) or {}).get("reachable"):
            return k
    return order[0] if order else str(tier_def.get("default_variant") or "")


def _w56_plan_core(hwn: Dict[str, Any], prefs_n: Dict[str, Any], probe_ports: bool = True,
                   mdir: Optional[str] = None) -> Dict[str, Any]:
    """计算 4 主档 + 插件 + 模型状态（纯函数 + 只读文件/端口探测）。"""
    mdir = mdir or MODELS_DIR
    pref_model = _w56_norm_t0_model(prefs_n.get("ai_tier_model"))
    plugins_on = _w56_norm_plugins(prefs_n.get("ai_plugins"))
    rows: List[Dict[str, Any]] = []
    models: Dict[str, Dict[str, Any]] = {}
    for tdef in W56_TIERS:
        tid = str(tdef["tier"])
        vs: Dict[str, Dict[str, Any]] = {}
        for vk, v in (tdef.get("variants") or {}).items():
            vs[vk] = _w56_variant_full(tid, vk, v, hwn, mdir, probe_ports, plugins_on)
        active_vk = _w56_pick_variant(tdef, vs, pref_model, hwn["ram_total_gb"])
        av = vs.get(active_vk) or list(vs.values())[0]
        any_reach = any(x["reachable"] for x in vs.values())
        # 主档整体可达 = 任一变体可达（t0）；单变体档即该变体
        row_reach = bool(any_reach)
        locked_row = not row_reach
        if locked_row:
            # 以默认变体的瓶颈原因代表整档
            base = vs.get(str(tdef.get("default_variant") or "")) or av
            state = "locked"; state_label = _W56_STATE_LABELS["locked"]
            bottleneck = base["bottleneck"]; blocked_by = list(base["blocked_by"])
            lock_reason = base["lock_reason"]; need = dict(base["need"])
            need_ram_gb = base["need_ram_gb"]; need_vram_gb = base["need_vram_gb"]; need_disk_gb = base["need_disk_gb"]
        else:
            base = av if av["reachable"] else next(x for x in vs.values() if x["reachable"])
            state = av["state"] if av["reachable"] else base["state"]
            state_label = _W56_STATE_LABELS.get(state, state)
            bottleneck = ""; blocked_by = []; lock_reason = ""; need = {}
            need_ram_gb = 0.0; need_vram_gb = 0.0; need_disk_gb = 0.0
        m = av["model"]
        row: Dict[str, Any] = {
            "tier": tid, "id": tid, "no": int(tdef["no"]), "name": str(tdef["name"]), "short": str(tdef.get("short") or tdef["name"]),
            "title": str(tdef.get("title") or tdef["name"]), "label": str(tdef.get("title") or tdef["name"]),
            "pid": av["model_id"], "model_id": av["model_id"], "active_variant": active_vk,
            "model": dict(m), "variants": vs,
            "caps": dict(tdef.get("caps") or {}), "budget": dict(av["budget"]),
            "reachable": bool(any_reach), "locked": bool(locked_row), "bottleneck": bottleneck,
            "blocked_by": blocked_by, "lock_reason": lock_reason, "need": need,
            "need_ram_gb": need_ram_gb, "need_vram_gb": need_vram_gb, "need_disk_gb": need_disk_gb,
            "via": av["via"], "state": state, "state_label": state_label,
            "installed": bool(av["installed"]), "deployed": bool(av["deployed"]), "running": bool(av["running"]),
            "port_up": bool(av["port_up"]), "download": dict(av["download"]),
            "evidence": str(tdef.get("evidence") or ""), "upgrade_tip": str(tdef.get("upgrade_tip") or ""),
            "online_alt": str(tdef.get("online_alt") or ""), "role": str(m.get("role") or ""),
            "capabilities": (["console_route", "lyric_select", "lyric_align", "fuzzy_intent"]
                             + (["readonly_qa"] if tid == "t0" else [])
                             + (["longmix_judge"] if tid in ("t2", "t3") else [])
                             + (["gateway"] if tid == "t3" else [])),
            "legacy_budget": W56_TIER_LEGACY_BUDGET.get(tid, "balanced"),
            "selected": False, "current": False, "recommended": False, "is_max": False,
            "gateway_up": bool(hwn["gateway_up"]),
            "highspec": bool(hwn["ram_total_gb"] >= 64.0 and hwn["vram_total_gb"] >= 24.0),
        }
        rows.append(row)
        for vk, vr in vs.items():
            mid = vr["model_id"]
            prev = models.get(mid)
            if prev is None or (vr["running"] and not prev.get("running")):
                models[mid] = {"installed": bool(vr["installed"]), "deployed": bool(vr["deployed"]),
                               "running": bool(vr["running"]), "state": vr["state"],
                               "downloadable": bool(vr["download"]["downloadable"]),
                               "port": int(vr["model"]["port"] or 0),
                               "path": os.path.join(mdir, vr["model"]["file"]) if vr["model"]["file"] else "",
                               "tier": tid, "variant": vk}

    # ---- 插件（高级模式；不进默认路由）----
    plugin_rows: List[Dict[str, Any]] = []
    for pdef in W56_PLUGINS:
        mid = str(pdef["model_id"])
        fpath = os.path.join(mdir, pdef["file"]) if pdef.get("file") else ""
        installed = bool(fpath and os.path.isfile(fpath))
        port = int(pdef.get("port") or 0)
        port_up = _w56_port_up(port, probe_ports)
        entry = _catalog_by_pid(mid) or {}
        spec = DOWNLOAD_WHITELIST.get(mid) or {}
        downloadable = bool(spec.get("url") and entry.get("managed"))
        if port_up:
            state = "running"
        elif installed:
            state = "downloaded"
        elif downloadable:
            state = "not_downloaded"
        else:
            state = "missing"
        prow: Dict[str, Any] = {
            "id": str(pdef["id"]), "tier": "plugin", "plugin": True, "label": str(pdef["label"]), "name": str(pdef["name"]),
            "model_id": mid, "model": {"id": mid, "name": pdef["name"], "params": pdef.get("params") or "",
                                         "quant": pdef.get("quant") or "", "file": pdef.get("file") or "",
                                         "size_gb": _w56_gb(pdef.get("size_gb")), "port": port,
                                         "license": pdef.get("license") or "", "context": _int(pdef.get("context")),
                                         "source": "local", "source_label": "本地 llama-server", "exists": installed},
            "params": pdef.get("params") or "", "quant": pdef.get("quant") or "", "size_gb": _w56_gb(pdef.get("size_gb")),
            "size_mb": _int(pdef.get("size_mb")), "weights_gb": _w56_gb(pdef.get("weights_gb")), "kv_gb": _w56_gb(pdef.get("kv_gb")),
            "runtime_gb": _w56_gb(pdef.get("runtime_gb")), "app_reserve_gb": _w56_gb(pdef.get("app_reserve_gb")),
            "concurrency_gb": _w56_gb(pdef.get("concurrency_gb")), "disk_gb": _w56_gb(pdef.get("disk_gb")),
            "total_gb": _w56_budget_of(pdef)["total_gb"], "license": pdef.get("license") or "",
            "port": port, "file": pdef.get("file") or "", "caps": dict(pdef.get("caps") or {}),
            "role": pdef.get("role") or "", "tag": pdef.get("tag") or "实验 / 可选", "note": pdef.get("note") or "",
            "capabilities": list(pdef.get("capabilities") or []), "speed": pdef.get("speed") or "",
            "installed": bool(installed), "running": bool(port_up), "downloadable": bool(downloadable),
            "state": state, "state_label": _W56_STATE_LABELS.get(state, state), "enabled": bool(str(pdef["id"]) in plugins_on),
            "default_route": False, "download": {"whitelisted": bool(spec.get("url")), "url": spec.get("url") or "",
                                                  "sha256": spec.get("sha256") or "", "bytes": _int(spec.get("bytes")),
                                                  "hint": _manual_download_hint(mid)},
            "budget": _w56_budget_of(pdef),
        }
        plugin_rows.append(prow)
        prev = models.get(mid)
        if prev is None or (port_up and not prev.get("running")):
            models[mid] = {"installed": bool(installed), "deployed": bool(installed or port_up), "running": bool(port_up),
                           "state": state, "downloadable": bool(downloadable), "port": port,
                           "path": fpath, "tier": "plugin:" + str(pdef["id"])}
    return {"rows": rows, "plugins": plugin_rows, "models": models}


def w56_catalog() -> Dict[str, Any]:
    """GET /api/models/catalog 契约形状（4 主档 + 4 插件；数值可被后续实现覆盖，UI 以本目录为准）。"""
    def _entry(tier_id: str, no: int, label: str, title: str, vk: str, v: Dict[str, Any], caps: Dict[str, Any],
               plugin: bool = False, plugin_id: str = "", extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        mid = str(v.get("model_id") or "")
        spec = DOWNLOAD_WHITELIST.get(mid) or {}
        budget = _w56_budget_of(v)
        e: Dict[str, Any] = {
            "tier": tier_id, "id": plugin_id if plugin else tier_id, "plugin": bool(plugin), "no": no,
            "label": label, "name": v.get("name") or mid, "title": title,
            "model_id": mid, "model": v.get("name") or mid, "params": v.get("params") or "", "quant": v.get("quant") or "",
            "file": v.get("file") or "", "size_gb": _w56_gb(v.get("size_gb")), "port": _int(v.get("port")),
            "context": _int(v.get("context")), "license": v.get("license") or "",
            "source": v.get("source_label") or ("外部网关" if v.get("gateway") else "local"),
            "weights_gb": budget["weights_gb"], "kv_gb": budget["kv_gb"], "runtime_gb": budget["runtime_gb"],
            "app_reserve_gb": budget["app_reserve_gb"], "concurrency_gb": budget["concurrency_gb"],
            "asr_reserve_gb": budget["asr_reserve_gb"], "total_gb": budget["total_gb"],
            "min_ram_gb": budget["min_ram_gb"], "rec_ram_gb": budget["rec_ram_gb"], "min_vram_gb": budget["min_vram_gb"],
            "min_total_ram_gb": budget["min_total_ram_gb"], "min_threads": budget["min_threads"],
            "disk_gb": budget["disk_gb"], "backend": budget["backend"], "speed": budget["speed"],
            "capabilities": list(v.get("capabilities") or []),
            "caps": dict(caps or {}), "role": v.get("role") or "", "note": v.get("note") or "",
            "tag": v.get("tag") or "", "gateway": bool(v.get("gateway")), "gpu_only": bool(v.get("gpu_only")),
            "download": {"whitelisted": bool(spec.get("url")), "url": spec.get("url") or "",
                         "sha256": spec.get("sha256") or "", "bytes": _int(spec.get("bytes")),
                         "repo": spec.get("repo") or "", "license": spec.get("license") or v.get("license") or ""},
            "budget": budget,
        }
        if extra:
            e.update(extra)
        return e

    tiers: List[Dict[str, Any]] = []
    for td in W56_TIERS:
        tid = str(td["tier"])
        variants: Dict[str, Any] = {}
        for vk, v in (td.get("variants") or {}).items():
            ve = _entry(tid, int(td["no"]), str(td["name"]), str(td.get("title") or td["name"]), vk, v, td.get("caps") or {}, extra={
                "variant": vk, "evidence": td.get("evidence") or "", "upgrade_tip": td.get("upgrade_tip") or "",
                "online_alt": td.get("online_alt") or "", "caps": dict(td.get("caps") or {}),
            })
            variants[vk] = ve
        dv = str(td.get("default_variant") or "")
        main = dict(variants.get(dv) or list(variants.values())[0])
        main.update({
            "tier": tid, "id": tid, "no": int(td["no"]), "label": str(td["name"]), "short": str(td.get("short") or td["name"]),
            "title": str(td.get("title") or td["name"]), "plugin": False, "variant": dv, "default_variant": dv,
            "variants": variants, "variant_auto_ram_gb": float(td.get("variant_auto_ram_gb") or 0.0),
            "evidence": td.get("evidence") or "", "upgrade_tip": td.get("upgrade_tip") or "",
            "online_alt": td.get("online_alt") or "", "caps": dict(td.get("caps") or {}),
            "capabilities": ["console_route", "lyric_select", "lyric_align", "fuzzy_intent"] +
                            (["readonly_qa"] if tid == "t0" else []) +
                            (["longmix_judge"] if tid in ("t2", "t3") else []) +
                            (["gateway"] if tid == "t3" else []),
        })
        tiers.append(main)
    plugins: List[Dict[str, Any]] = []
    for p in W56_PLUGINS:
        pe = _entry("plugin", -1, str(p["label"]), str(p["label"]), str(p["id"]), p, p.get("caps") or {}, plugin=True, plugin_id=str(p["id"]), extra={
            "plugin": True, "tag": p.get("tag") or "实验 / 可选", "note": p.get("note") or "", "role": p.get("role") or "",
            "default_route": False, "capabilities": list(p.get("capabilities") or []),
        })
        plugins.append(pe)
    return {"ok": True, "version": W56_TIER_VERSION, "cache_ver": W56_TIER_VERSION, "ts": time.time(),
            "tiers": tiers, "plugins": plugins, "legacy8": [dict(x) for x in W56_LEGACY8],
            "source": "ai_ability_api.w56_catalog.fallback"}


def w56_plan(hw: Optional[Dict[str, Any]] = None, prefs: Optional[Dict[str, Any]] = None,
             probe_ports: bool = True, models_dir: Optional[str] = None, gateway_up: Optional[bool] = None) -> Dict[str, Any]:
    """4 主档规划（自动推荐 + 当前档 + 最大可达 + 锁定原因 + 插件 + 监控）。纯函数 + 只读探测，不启动进程。"""
    hw_in: Dict[str, Any] = hw if isinstance(hw, dict) else {}
    if not hw_in:
        hw_in = w56_hardware(refresh=False, gateway_up=gateway_up)
    elif gateway_up is not None:
        hw_in = dict(hw_in, gateway_8091_up=bool(gateway_up))
    hwn = _w56_hw_norm(hw_in, probe_ports=bool(probe_ports), gateway_up=gateway_up)
    prefs_n = normalize_prefs(prefs)
    core = _w56_plan_core(hwn, prefs_n, probe_ports=probe_ports, mdir=models_dir)
    rows = core["rows"]
    by = {r["tier"]: r for r in rows}
    rec = "t3" if by["t3"]["reachable"] else ("t2" if by["t2"]["reachable"] else ("t1" if by["t1"]["reachable"] else "t0"))
    reachable_rows = [r for r in rows if r["reachable"]]
    max_row = reachable_rows[-1] if reachable_rows else None
    if max_row is not None:
        max_row["is_max"] = True
    sel = _w56_norm_tier(prefs_n.get("ai_tier"))
    sel_pref_model = _w56_norm_t0_model(prefs_n.get("ai_tier_model"))
    user_locked = False
    cur_row = by[rec] if by[rec]["reachable"] else (max_row or by["t0"])
    if sel != "auto":
        srow = by.get(sel)
        if srow is not None and srow["reachable"]:
            cur_row = srow
        else:
            user_locked = True
    for r in rows:
        r["selected"] = bool(sel != "auto" and r["tier"] == sel)
        r["current"] = bool(r["tier"] == cur_row["tier"])
        r["recommended"] = bool(r["tier"] == rec)
    cur_model = cur_row["model"]
    # 自动推荐依据
    if rec == "t3":
        rec_reason = "8091 网关在线 → 自动推荐 t3 千问四 A35B（网关/在线顶配）"
    elif rec == "t2":
        rec_reason = ("独显 %s（空闲显存 %sGB）/ 内存 %sGB → 自动推荐 t2 高配 Qwen3.5-9B（本地全能 / 长混剪复杂仲裁）"
                      % (hwn["gpu_name"] or "GPU", _w56_fmt_gbf(hwn["vram_free_gb"]), _w56_fmt_gbf(hwn["ram_total_gb"])))
    elif rec == "t1":
        rec_reason = ("可用内存 %sGB（总 %sGB）/ %d 线程 → 自动推荐 t1 标准 Qwen3.5-4B（控制台 / 意图 / 歌词主力）；t2 需独显 ≥8GB，t3 需 8091 网关"
                      % (_w56_fmt_gbf(hwn["ram_avail_gb"]), _w56_fmt_gbf(hwn["ram_total_gb"]), hwn["cores"]))
    else:
        rec_reason = ("可用内存 %sGB / %d 线程 → 自动推荐 t0 极低配 %s（只读兜底）；t1 需可用内存 ≥6.2GB 或独显空闲显存 ≥3.6GB，当前不可达"
                      % (_w56_fmt_gbf(hwn["ram_avail_gb"]), hwn["cores"], cur_row["model"]["name"]))
    user_locked_note = ""
    if user_locked:
        srow = by.get(sel) or {}
        user_locked_note = ("已选 %s %s 超出当前硬件可达范围（%s）→ 实际按自动推荐 %s %s 运行"
                            % (sel, srow.get("name") or "", srow.get("lock_reason") or "", rec, by[rec]["name"]))
    t3 = by["t3"]
    top_upgrade = {
        "tier": "t3", "id": "t3", "name": "千问四 A35B（Qwen4-35B-A3B）", "pid": t3["model_id"],
        "reachable": bool(t3["reachable"]), "state": t3["state"], "state_label": t3["state_label"],
        "gateway_up": bool(hwn["gateway_up"]), "highspec": bool(t3.get("highspec")),
        "need": "需 8091 网关在线（%s），或高配机（64GB 内存 + ≥24GB 显存）" % W56_GATEWAY_CMD,
        "line": "最高升级：千问四 A35B（Qwen4-35B-A3B）— 需 8091 网关在线，或高配机（64GB 内存 + ≥24GB 显存）",
        "online_alt": t3.get("online_alt") or "",
    }
    if max_row is not None:
        max_line = ("你的配置最高可达：%s %s（%s）" % (max_row["tier"], max_row["name"], max_row["model"]["name"]))
    else:
        max_line = "当前硬件未达任何主档的最低预算（可用内存 %sGB / 磁盘 %sGB）→ 建议在线模型或手动放置权重" % (
            _w56_fmt_gbf(hwn["ram_avail_gb"]), _w56_fmt_gbf(hwn["disk_free_gb"]))
    svc = {}
    try:
        svc = load_services().get("services") or {}
    except Exception:
        svc = {}
    cur_svc = svc.get(cur_row["pid"]) if isinstance(svc, dict) else {}
    monitor = {
        "provider": cur_row["pid"], "model_id": cur_row["model_id"], "tier": cur_row["tier"],
        "label": cur_model.get("name") or cur_row["pid"], "port": int(cur_model.get("port") or 0),
        "port_up": bool(cur_row.get("port_up")), "state": cur_row["state"], "state_label": cur_row["state_label"],
        "available": bool(cur_row.get("running")), "est_latency": str((cur_row.get("budget") or {}).get("speed") or ""),
        "last_used_at": float((cur_svc or {}).get("last_used_at") or 0.0),
        "note": ("当前档模型运行中（可用）" if cur_row["state"] == "running" else
                 ("当前档模型已下载未启动（可一键启动；首次使用按需自动加载）" if cur_row["state"] == "downloaded" else
                  ("当前档模型未部署（可一键后台下载并部署）" if cur_row["state"] in ("not_downloaded", "missing") else
                   ("需启动 8091 网关" if cur_row["state"] == "need_gateway" else "当前档不可达（硬件锁定）")))),
    }
    hw_summary = {
        "ram_total_gb": hwn["ram_total_gb"], "ram_avail_gb": hwn["ram_avail_gb"], "ram_unknown": hwn["ram_unknown"],
        "vram_total_gb": hwn["vram_total_gb"], "vram_free_gb": hwn["vram_free_gb"],
        "gpu_name": hwn["gpu_name"], "backend": hwn["backend"], "has_gpu": hwn["has_gpu"],
        "cores": hwn["cores"], "cpu_name": hwn["cpu_name"], "disk_free_gb": hwn["disk_free_gb"],
        "gateway_up": hwn["gateway_up"], "gateway_port": W56_GATEWAY_PORT, "os": hwn["os"],
    }
    return {
        "ok": True, "version": W56_TIER_VERSION, "source": "ai_ability_api.w56_plan.fallback",
        "hardware": hw_summary, "tiers": rows, "plugins": core["plugins"], "models": core["models"],
        "legacy8": [dict(x) for x in W56_LEGACY8],
        "selected": sel, "selected_model": sel_pref_model,
        "selected_plugins": _w56_norm_plugins(prefs_n.get("ai_plugins")),
        "current": cur_row["tier"], "current_no": cur_row["no"], "current_name": cur_row["name"],
        "current_label": "自动推荐（当前实际档）：%s · %s（%s）" % (cur_row["tier"], cur_row["name"], cur_model.get("name") or ""),
        "current_model_id": cur_row["model_id"], "current_model_name": cur_model.get("name") or "",
        "current_state": cur_row["state"], "current_state_label": cur_row["state_label"],
        "recommended": rec, "recommended_no": by[rec]["no"], "recommended_name": by[rec]["name"],
        "recommended_model_id": by[rec]["model_id"], "recommended_label": "%s · %s（%s）" % (rec, by[rec]["name"], by[rec]["model"]["name"]),
        "recommended_reason": rec_reason,
        "max_reachable": (max_row["tier"] if max_row is not None else ""), "max_no": (max_row["no"] if max_row is not None else -1),
        "max_name": (max_row["name"] if max_row is not None else ""), "max_label": (max_row["label"] if max_row is not None else ""),
        "max_line": max_line,
        "user_locked": bool(user_locked), "user_locked_note": user_locked_note,
        "top_upgrade": top_upgrade,
        "legacy_budget": W56_TIER_LEGACY_BUDGET.get(cur_row["tier"], "balanced"),
        "budget_override": prefs_n.get("budget_override") or "auto",
        "monitor": monitor, "generated_at": time.time(),
    }


def w56_status(hw: Optional[Dict[str, Any]] = None, prefs: Optional[Dict[str, Any]] = None,
               probe_ports: bool = True, refresh: bool = False, gateway_up: Optional[bool] = None) -> Dict[str, Any]:
    """GET /api/models/status 契约形状（models / deploy_jobs / tiers）。"""
    hw_in = hw if isinstance(hw, dict) else w56_hardware(refresh=bool(refresh), gateway_up=gateway_up)
    plan = w56_plan(hw=hw_in, prefs=prefs, probe_ports=probe_ports, gateway_up=gateway_up)
    tiers_out: Dict[str, Any] = {}
    for r in plan["tiers"]:
        t = {"reachable": bool(r["reachable"]), "locked": bool(r["locked"]), "max": bool(r["is_max"]),
             "bottleneck": (r["bottleneck"] or None), "blocked_by": list(r["blocked_by"]),
             "state": r["state"], "state_label": r["state_label"], "via": r["via"] or "",
             "model_id": r["model_id"], "variant": r["active_variant"],
             "reason": r["lock_reason"] or ""}
        if r["locked"]:
            t["need_ram_gb"] = r["need_ram_gb"] or None
            t["need_vram_gb"] = r["need_vram_gb"] or None
            t["need_disk_gb"] = r["need_disk_gb"] or None
            t["lock_reason"] = r["lock_reason"]
        tiers_out[r["tier"]] = t
    jobs: Dict[str, Any] = {}
    try:
        for t in (downloads_status().get("tasks") or []):
            pid = str(t.get("pid") or "")
            if pid:
                jobs[pid] = {"status": t.get("status") or "", "percent": t.get("percent") or 0.0,
                             "bytes_done": t.get("bytes_done") or 0, "bytes_total": t.get("bytes_total") or 0,
                             "file": t.get("file") or "", "error": t.get("error") or "", "updated_at": t.get("updated_at")}
    except Exception:
        jobs = {}
    return {"ok": True, "ts": time.time(), "version": W56_TIER_VERSION,
            "models": plan["models"], "deploy_jobs": jobs, "tiers": tiers_out,
            "selected": plan["selected"], "selected_model": plan["selected_model"],
            "current": plan["current"], "recommended": plan["recommended"],
            "plugins": [{"id": p["id"], "model_id": p["model_id"], "state": p["state"], "installed": p["installed"],
                         "running": p["running"], "enabled": p["enabled"], "license": p["license"]} for p in plan["plugins"]],
            "gateway_8091_up": bool(plan["hardware"].get("gateway_up")),
            "source": "ai_ability_api.w56_status.fallback"}


W56_TASK_TIER: Dict[str, str] = {
    "console_route": "t1", "lyric_select": "t1", "lyric_align": "t1", "lyric_proofread": "t1",
    "fuzzy_intent": "t1", "readonly_qa": "t0", "longmix_judge": "t2", "multimodal": "t2",
}


def w56_route(body: Any = None, plan: Optional[Dict[str, Any]] = None, prefs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """POST /api/ai/route 契约形状的最小 fallback（W56-A 能力路由为唯一正式入口，本函数仅补齐兜底）。

    req: {task, need_json, need_vision, lang, context_tokens, speed_pref, budget, allow_gateway}
    resp: {ok, provider_id, tier, fallback[], reason, capabilities[], budget{}}
    """
    b = body if isinstance(body, dict) else {}
    task = str(b.get("task") or "console_route").strip().lower() or "console_route"
    allow_gateway = b.get("allow_gateway", True) is not False
    need_vision = bool(b.get("need_vision"))
    prefs_n = normalize_prefs(prefs if prefs is not None else {})
    p = plan if isinstance(plan, dict) and plan.get("ok") else w56_plan(prefs=prefs_n, probe_ports=True)
    rows = {r["tier"]: r for r in (p.get("tiers") or [])}
    selected = str(p.get("selected") or "auto")
    plugins_on = _w56_norm_plugins(p.get("selected_plugins") if p.get("selected_plugins") is not None else prefs_n.get("ai_plugins"))
    pref_t = W56_TASK_TIER.get(task, "t1")
    notes: List[str] = []
    if task == "longmix_judge" and allow_gateway and rows.get("t3", {}).get("reachable"):
        pref_t = "t3"
    if task == "readonly_qa":
        pref_t = "t0"
    if task == "multimodal":
        pref_t = "t2"
    if str(b.get("speed_pref") or "").lower() in ("fast", "speed", "fastest") and task in ("console_route", "readonly_qa", "fuzzy_intent"):
        pref_t = "t0" if task != "console_route" else "t1"
    order: List[str] = []
    if selected != "auto" and selected in rows and rows[selected]["reachable"]:
        order.append(selected)
        notes.append("用户已选档位 %s 可达 → 优先" % selected)
    order.append(pref_t)
    for t in ("t3", "t2", "t1", "t0"):
        order.append(t)
    chain: List[str] = []
    for t in order:
        if t in rows and rows[t]["reachable"] and t not in chain:
            chain.append(t)
    if not chain:
        chain = ["t0"]
    primary = chain[0]
    prow = rows[primary]
    pid = str(prow["model_id"])
    tier_out = primary
    reason_bits = ["任务 %s 默认档 %s" % (task, pref_t)]
    if primary != pref_t:
        reason_bits.append("首选档 %s 不可达/不适用 → 回退到 %s（%s）" % (pref_t, primary, prow["name"]))
    if selected == "auto":
        reason_bits.append("已选 auto → 按能力路由默认档位")
    else:
        reason_bits.append("已选 %s" % selected)
    # 多模态插件：仅显式 need_vision 且已在高级模式启用时才脱离主档（插件不进默认路由）
    if need_vision and ("multimodal" in plugins_on):
        pm = next((x for x in (p.get("plugins") or []) if x.get("id") == "multimodal"), None)
        if pm is not None:
            pid = str(pm.get("model_id") or pid)
            tier_out = "plugin:multimodal"
            reason_bits.append("need_vision 且高级模式已启用 multimodal 插件（Gemma-4-E2B，可选/实验）")
    prow_budget = dict(prow.get("budget") or {})
    fallback = [{"tier": t, "provider_id": rows[t]["model_id"], "label": rows[t]["label"]} for t in chain[1:4]]
    caps = list(prow.get("capabilities") or [])
    return {
        "ok": True, "task": task, "provider_id": pid, "tier": tier_out, "tier_label": prow.get("label") or "",
        "fallback": fallback, "reason": "；".join(reason_bits),
        "capabilities": caps, "budget": prow_budget, "model": {"id": pid, "name": (prow.get("model") or {}).get("name") or "",
                                                                 "quant": (prow.get("model") or {}).get("quant") or "",
                                                                 "source": (prow.get("model") or {}).get("source_label") or ""},
        "allow_gateway": allow_gateway, "selected": selected, "reachable_tiers": chain,
        "source": "ai_ability_api.w56_route.fallback", "ts": time.time(),
    }


def _w56_flag_on() -> bool:
    """回滚开关 BM_W56_TIER_UI（默认 1；置 0/false/off 时契约 fallback 路由整体停用，前端自动回退旧路径）。"""
    try:
        return str(os.environ.get("BM_W56_TIER_UI", "1")).strip().lower() not in ("0", "false", "no", "off", "")
    except Exception:
        return True


def w56_contract_get(path: Any, refresh: bool = False) -> Dict[str, Any]:
    """契约 GET 最小 fallback 分发：/api/hardware | /api/models/catalog | /api/models/status。"""
    p = str(path or "").split("?")[0].strip()
    if not _w56_flag_on():
        return {"ok": False, "error": "disabled_by_flag", "flag": "BM_W56_TIER_UI", "path": p}
    if p == "/api/hardware":
        return w56_hardware(refresh=bool(refresh))
    if p == "/api/models/catalog":
        return w56_catalog()
    if p == "/api/models/status":
        return w56_status(refresh=bool(refresh))
    return {"ok": False, "error": "unknown_path", "path": p}


def w56_contract_post(path: Any, body: Any = None) -> Dict[str, Any]:
    """契约 POST 最小 fallback 分发：/api/ai/route。"""
    p = str(path or "").split("?")[0].strip()
    if not _w56_flag_on():
        return {"ok": False, "error": "disabled_by_flag", "flag": "BM_W56_TIER_UI", "path": p}
    if p == "/api/ai/route":
        return w56_route(body)
    return {"ok": False, "error": "unknown_path", "path": p}


def _ensure_model(pid: str, entry: Optional[Dict[str, Any]], gw_prov: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """W56：确保模型可用（档位切换/一键部署用）——磁盘检查 → 缺文件且白名单 → 后台下载；已存在未运行 → 白名单启动；已运行 → 直接返回。

    复用 _do_deploy / start_download 的全部安全约束（白名单端口、自管 PID、sha256 校验、失败丢弃 .part 回滚、不结束未知进程）。
    """
    hint = str((gw_prov or {}).get("start_hint") or "")
    if entry is None:
        return _manual("unknown_model", hint, "不在本地模型白名单内，拒绝操作")
    if not entry.get("managed"):
        return _manual("manual_required", hint or W56_GATEWAY_CMD,
                       "该模型由外部网关管理（8091，千问四 A35B），「AI 能力」面板不启动/不结束它；请按引导命令手动操作（或改用在线高配替代）",
                       port=entry.get("port"))
    port = int(entry.get("port") or 0)
    if port in MANAGED_PORTS and _port_open("127.0.0.1", port, timeout=0.25):
        return {"ok": True, "action": "ensure", "id": pid, "already_running": True, "running": True, "port": port,
                "note": "已在运行（端口 %d 在监听），无需重复启动" % port}
    model_path = os.path.join(MODELS_DIR, entry.get("file") or "")
    if not os.path.isfile(model_path):
        spec = DOWNLOAD_WHITELIST.get(pid) or {}
        need_bytes = _int(spec.get("bytes")) or (_int(entry.get("size_mb")) * 1048576)
        need_gb = round(need_bytes / float(1 << 30), 1) if need_bytes > 0 else 0.0
        free_gb = _w56_disk_free_gb()
        if free_gb >= 0 and need_gb > 0 and free_gb < need_gb + 0.5:
            return {"ok": False, "action": "ensure", "id": pid, "reason": "disk_insufficient", "manual_required": False,
                    "need_disk_gb": need_gb, "free_disk_gb": free_gb, "port": port, "hint": _manual_download_hint(pid),
                    "note": "磁盘不足：下载需约 %s GB（含 0.5GB 余量），模型目录当前可用 %s GB → 未启动下载"
                            % (_w56_fmt_gbf(need_gb + 0.5), _w56_fmt_gbf(free_gb))}
        r = start_download(pid)
        if r.get("ok") and r.get("status") in ("queued", "downloading", "verifying"):
            return {"ok": True, "action": "ensure", "id": pid, "downloading": True, "status": r.get("status"),
                    "task": r.get("task") or {}, "manual_required": False, "port": port,
                    "hash": str(spec.get("sha256") or "")[:16], "bytes": need_bytes,
                    "note": "模型未部署：已启动后台下载（白名单源 + sha256/字节校验 + 失败丢弃 .part 回滚），完成后面板会自动重试启动"}
        if not (r.get("ok") and r.get("status") == "exists"):
            return _manual(r.get("reason") or "no_verified_source", r.get("hint") or _manual_download_hint(pid),
                           str(r.get("note") or "该模型没有已验证的自动下载源 → 请按引导手动放置"), port=port)
    return _do_deploy(pid, entry, gw_prov)


def ensure_tier_model(tier_id: Any, hw: Optional[Dict[str, Any]] = None,
                      prefs: Optional[Dict[str, Any]] = None, variant: Any = "auto") -> Dict[str, Any]:
    """W56：档位 → 一键「确保模型可用」（缺文件→白名单后台下载；已下载未运行→白名单启动；已运行→直接返回）。"""
    raw = str(tier_id if tier_id is not None else "").strip().lower()
    tid = _w56_norm_tier(raw)
    if raw and raw not in ("auto", "default", "自动", "推荐", "自动推荐") and tid == "auto":
        return {"ok": False, "reason": "unknown_tier",
                "error": "未知档位：%r（可选 auto / t0 / t1 / t2 / t3 或档号 0–3）" % (tier_id,)}
    plan = w56_plan(hw=hw, prefs=prefs, probe_ports=False)
    if tid == "auto":
        tid = str(plan.get("current") or "t0")
    row = next((r for r in (plan.get("tiers") or []) if r.get("tier") == tid), None)
    if row is None:
        return {"ok": False, "reason": "unknown_tier", "error": "未知档位：%r" % (tier_id,)}
    if row.get("locked"):
        return {"ok": False, "reason": "tier_unreachable", "tier": tid, "bottleneck": row.get("bottleneck"),
                "error": "档位 %s 当前硬件不可达：%s" % (tid, row.get("lock_reason") or "硬件不足"), "plan": plan}
    vk = str(variant or "auto").lower()
    vs = row.get("variants") or {}
    if tid == "t0" and vk in vs and vs[vk].get("reachable"):
        pid = str(vs[vk]["model_id"])
    else:
        pid = str(row.get("model_id") or "")
    if not pid:
        return {"ok": False, "reason": "unknown_tier", "error": "档位 %s 没有可部署的本地模型（网关档请启动 8091 网关）" % tid, "tier": tid}
    r = model_action(pid, "ensure")
    r = dict(r or {})
    r.update({"tier": tid, "tier_no": row.get("no"), "pid": pid})
    return r

# ---- 网关硬件/网络快照（供推荐与自动加载用；网关不可用时返回空 dict，不抛异常）----

def _hw_net_snapshot(refresh: bool = False) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    gw, _err = _collect_gateway_status(refresh=bool(refresh))
    if isinstance(gw, dict):
        hw = gw.get("hardware") if isinstance(gw.get("hardware"), dict) else {}
        net = gw.get("network") if isinstance(gw.get("network"), dict) else {}
        return hw, net
    return {}, {}


def _hw_cached(max_age: float = 45.0) -> Dict[str, Any]:
    now = time.time()
    if _HW_CACHE.get("hw") and (now - float(_HW_CACHE.get("at") or 0.0)) < max_age:
        return _HW_CACHE["hw"]
    hw: Dict[str, Any] = {}
    try:
        hw, _net = _hw_net_snapshot(refresh=False)
    except Exception:
        hw = {}
    _HW_CACHE.update({"at": now, "hw": hw if isinstance(hw, dict) else {}})
    return _HW_CACHE["hw"]


def _hint_line(entry: Dict[str, Any]) -> str:
    try:
        cmd, _mp = _deploy_cmd(entry)
    except Exception:
        return ""
    return " ".join(('"%s"' % a if (" " in a and not a.startswith('"')) else a) for a in cmd)


def _manual_download_hint(pid: str) -> str:
    e = _catalog_by_pid(pid) or {}
    f = e.get("file") or ""
    dest = os.path.join(MODELS_DIR, f) if f else MODELS_DIR
    spec = DOWNLOAD_WHITELIST.get(pid)
    if spec and spec.get("url"):
        return 'curl.exe -L --retry 3 -C - -o "%s" "%s"' % (dest, spec["url"])
    return ("请手动获取 %s 并放到 %s（本机未登记该模型已验证的下载源，故不自动下载；放好后回到面板点「一键部署」）"
            % (f or pid, MODELS_DIR))


def _asr_installed_map(asr_roots: Optional[Dict[str, str]] = None) -> Dict[str, bool]:
    """扫描 ASR 模型目录（只读）：返回 {key: installed}。"""
    roots = asr_roots or {}
    asr_root = roots.get("asr_models_root") or r"C:\Users\user\Documents\Trae-CN\temp_20261226_01\asr_models"
    prod_asr_root = roots.get("prod_asr_root") or os.path.join(_MOD_DIR, "asr_models")
    out: Dict[str, bool] = {}
    for m in ASR_MODELS_META:
        d = os.path.join(asr_root if m["dir_kind"] == "gateway" else prod_asr_root, m["dir_name"])
        out[m["key"]] = bool(os.path.isdir(d))
    return out


# ---- 后台下载（仅白名单；线程内下载 → sha256 校验 → 原子落盘）----

def downloads_path() -> str:
    return os.environ.get("BM_AI_ABILITY_DL_STATE") or os.path.join(_MOD_DIR, "ai_ability_downloads.json")


def _load_dl_tasks() -> Dict[str, Dict[str, Any]]:
    with _DL_LOCK:
        if _DL_LOADED.get("at"):
            return _DL_TASKS
        raw = _read_json(downloads_path(), {})
        tasks = (raw or {}).get("tasks") if isinstance(raw, dict) else {}
        if isinstance(tasks, dict):
            for k, v in list(tasks.items())[:40]:
                if not isinstance(v, dict):
                    continue
                if v.get("status") in ("queued", "downloading", "verifying"):
                    v["status"] = "interrupted"
                    v["error"] = "上次下载被服务重启中断；重新点「一键部署」会重新下载（已完成的文件不受影响）"
                _DL_TASKS[str(k)] = v
        _DL_LOADED["at"] = time.time()
        return _DL_TASKS


def _save_dl_tasks() -> None:
    with _DL_LOCK:
        try:
            _atomic_write_json(downloads_path(), {"tasks": dict(list(_DL_TASKS.items())[-30:]), "updated_at": time.time()})
        except Exception:
            pass


def download_public(t: Dict[str, Any]) -> Dict[str, Any]:
    """对外（不回传 url 之外无敏感信息；这里只给文件名/进度/状态）。"""
    t = t if isinstance(t, dict) else {}
    total = _int(t.get("bytes_total"))
    done = _int(t.get("bytes_done"))
    return {"id": t.get("id"), "pid": t.get("pid_id"), "file": t.get("file"), "status": t.get("status") or "",
            "bytes_total": total, "bytes_done": done,
            "percent": (round(100.0 * done / total, 1) if total > 0 else 0.0),
            "error": str(t.get("error") or "")[:200], "updated_at": t.get("updated_at"), "repo": t.get("repo") or ""}


def downloads_status() -> Dict[str, Any]:
    with _DL_LOCK:
        tasks = list(_load_dl_tasks().values())
    tasks.sort(key=lambda x: float(x.get("updated_at") or 0), reverse=True)
    active = sum(1 for t in tasks if t.get("status") in ("queued", "downloading", "verifying"))
    return {"ok": True, "active": active, "tasks": [download_public(t) for t in tasks[:12]]}


def _dl_update(tid: str, done: int, status: str, error: str = "") -> None:
    with _DL_LOCK:
        t = _DL_TASKS.get(tid)
        if not isinstance(t, dict):
            return
        now = time.time()
        t["bytes_done"] = int(done)
        t["status"] = status
        t["updated_at"] = now
        if error:
            t["error"] = str(error)[:300]
        if status in ("queued", "downloading", "verifying") and (now - float(t.get("_saved_at") or 0.0)) < 2.0:
            return
        t["_saved_at"] = now
        try:
            _save_dl_tasks()
        except Exception:
            pass


def _dl_worker(tid: str) -> None:
    """后台下载线程：只下载白名单 URL → .part → sha256/字节校验 → os.replace 落盘。任何异常只改任务状态，不抛出。"""
    import urllib.request
    with _DL_LOCK:
        t = dict(_DL_TASKS.get(tid) or {})
    url = str(t.get("url") or "")
    dest = str(t.get("dest") or "")
    expect = _int(t.get("bytes_total"))
    sha = str(t.get("sha256") or "").lower()
    part = dest + ".part"
    try:
        if not url.startswith("https://") or not dest:
            _dl_update(tid, 0, "error", "下载源或目标路径非法")
            return
        os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
        _dl_update(tid, 0, "downloading")
        h = hashlib.sha256()
        done = 0
        req = urllib.request.Request(url, headers={"User-Agent": "bm-aiab/2.0", "Accept": "*/*"})
        with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT_S) as r, open(part, "wb") as f:
            while True:
                chunk = r.read(1048576)
                if not chunk:
                    break
                f.write(chunk)
                h.update(chunk)
                done += len(chunk)
                if done > DOWNLOAD_MAX_BYTES:
                    raise RuntimeError("超过单个模型下载上限（%d MB）" % (DOWNLOAD_MAX_BYTES // 1048576))
                _dl_update(tid, done, "downloading")
        _dl_update(tid, done, "verifying")
        if expect and done != expect:
            raise RuntimeError("字节数不符：期望 %d，实际 %d（可能下载源已更新）" % (expect, done))
        if sha and h.hexdigest().lower() != sha:
            raise RuntimeError("sha256 校验失败：期望 %s…，实际 %s…（已丢弃，未写入正式路径）" % (sha[:12], h.hexdigest()[:12]))
        os.replace(part, dest)
        with _DL_LOCK:
            t2 = _DL_TASKS.get(tid)
            if isinstance(t2, dict):
                t2["bytes_total"] = done
                t2["_saved_at"] = 0.0
        _dl_update(tid, done, "done")
    except Exception as e:
        try:
            if os.path.isfile(part):
                try:
                    os.remove(part)
                except Exception:
                    pass
        except Exception:
            pass
        _dl_update(tid, _int((_DL_TASKS.get(tid) or {}).get("bytes_done")), "error", "%s: %s" % (e.__class__.__name__, str(e)[:180]))


def _spawn_download_thread(tid: str) -> None:
    """单独封装，便于离线验证 monkeypatch（不真起线程）。"""
    th = threading.Thread(target=_dl_worker, args=(tid,), name="aiab-dl-" + str(tid), daemon=True)
    th.start()


def start_download(pid: str) -> Dict[str, Any]:
    """按模型 id 启动后台下载（仅白名单；已存在则跳过；否则 manual_required）。"""
    pid = str(pid or "").strip()
    spec = DOWNLOAD_WHITELIST.get(pid)
    entry = _catalog_by_pid(pid) or {}
    fname = str(spec.get("file") if spec else "") or str(entry.get("file") or "")
    if not spec or not fname:
        return {"ok": False, "manual_required": True, "reason": "no_verified_source", "id": pid,
                "hint": _manual_download_hint(pid),
                "note": "该模型没有本机验证过的自动下载源（不自动下载）→ 请按引导手动放置权重文件"}
    root = os.path.abspath(MODELS_DIR)
    dest = os.path.abspath(os.path.join(root, fname.replace("/", os.sep)))
    if not (dest == root or dest.startswith(root + os.sep)):
        return {"ok": False, "manual_required": True, "reason": "bad_dest", "id": pid, "note": "目标路径越出模型目录，拒绝下载", "hint": ""}
    if os.path.isfile(dest):
        return {"ok": True, "id": pid, "status": "exists", "dest": dest, "note": "模型文件已存在，跳过下载"}
    with _DL_LOCK:
        tasks = _load_dl_tasks()
        for tid, t in tasks.items():
            if isinstance(t, dict) and t.get("dest") == dest and t.get("status") in ("queued", "downloading", "verifying"):
                return {"ok": True, "id": pid, "status": t.get("status"), "task": download_public(t),
                        "note": "已有下载任务在进行中（%s%%）" % download_public(t).get("percent")}
        now = time.time()
        tid = re.sub(r"[^a-z0-9_]", "_", pid.lower())
        t = {"id": tid, "pid_id": pid, "file": fname, "dest": dest, "url": spec.get("url") or "", "repo": spec.get("repo") or "",
             "bytes_total": _int(spec.get("bytes")), "bytes_done": 0, "sha256": str(spec.get("sha256") or ""),
             "status": "queued", "error": "", "started_at": now, "updated_at": now, "_saved_at": 0.0}
        tasks[tid] = t
        _DL_LOADED["at"] = now
        _save_dl_tasks()
    try:
        _spawn_download_thread(tid)
    except Exception as e:
        _dl_update(tid, 0, "error", "无法启动下载线程：%s" % str(e)[:120])
        return {"ok": False, "manual_required": True, "reason": "thread_failed", "id": pid, "hint": _manual_download_hint(pid),
                "note": "后台下载线程启动失败：%s" % str(e)[:120]}
    return {"ok": True, "id": pid, "status": "queued", "task": download_public(t),
            "note": "已启动后台下载（不阻塞面板；进度见推荐卡/下载状态）"}


def _apply_recommend_to_prefs(rec: Dict[str, Any]) -> Dict[str, Any]:
    """把推荐组合写入偏好（保留其它键；prefer_local 开启时继续屏蔽付费在线）。"""
    ap = rec.get("apply") or {}
    with _LOCK:
        cur = load_prefs()
        nxt = copy.deepcopy(cur)
        if ap.get("enabled_local_providers"):
            nxt["enabled_local_providers"] = ap["enabled_local_providers"]
        if ap.get("provider_order"):
            nxt["provider_order"] = ap["provider_order"]
        if ap.get("asr_prefer"):
            nxt["asr_prefer"] = ap["asr_prefer"]
        if "stem_sep_enabled" in ap:
            nxt["stem_sep_enabled"] = bool(ap["stem_sep_enabled"])
        if nxt.get("prefer_local"):
            en = nxt.get("enabled_online_providers")
            if en is None or not isinstance(en, list):
                en = list(ONLINE_BUILTIN)
            nxt["enabled_online_providers"] = [x for x in en if x not in PAID_ONLINE]
        nxt["recommend_applied_at"] = time.time()
        saved = save_prefs(nxt)
    try:
        _sync_bridge(saved)
    except Exception:
        pass
    try:
        _apply_to_gateways(saved)
    except Exception:
        pass
    return {"enabled_local_providers": saved.get("enabled_local_providers"), "provider_order": saved.get("provider_order"),
            "enabled_online_providers": saved.get("enabled_online_providers"), "asr_prefer": saved.get("asr_prefer"),
            "stem_sep_enabled": saved.get("stem_sep_enabled"), "prefer_local": bool(saved.get("prefer_local")),
            "recommend_applied_at": saved.get("recommend_applied_at")}


def _deploy_summary_note(started: Sequence[Dict[str, Any]], downloads: Sequence[Dict[str, Any]],
                         manual: Sequence[Dict[str, Any]], skipped: Sequence[Dict[str, Any]], missing: Sequence[Dict[str, Any]]) -> str:
    # W50：已在运行（already_running）既不算失败也不算本次新启动，单独计数（避免「启动 0 个模型（失败 1）」误报）
    already_n = sum(1 for s in started if s.get("ok") and s.get("already_running"))
    ok_n = sum(1 for s in started if s.get("ok") and not s.get("already_running"))
    fail_n = sum(1 for s in started if not s.get("ok"))
    parts = ["已写入推荐配置"]
    if ok_n or already_n or fail_n:
        parts.append("启动 %d 个模型%s%s" % (ok_n, ("（失败 %d）" % fail_n) if fail_n else "",
                                           ("，%d 个已在运行（无需重复启动）" % already_n) if already_n else ""))
    if skipped:
        parts.append("%d 个已就绪（按需自动加载）" % len(skipped))
    if downloads:
        parts.append("后台下载 %d 个（不阻塞，进度随时间刷新）" % len(downloads))
    if manual:
        parts.append("%d 个需手动放置/下载（见引导命令）" % len(manual))
    if not (started or skipped or downloads or manual):
        parts.append("无误" if not missing else "无已就绪模型")
    return " · ".join(parts)


def deploy_recommended(body: Any = None) -> Dict[str, Any]:
    """POST /api/ai_ability/deploy_recommended：一键部署推荐组合（每种类型只选 1 个；已下载跳过；缺失→白名单后台下载/否则 manual_required）。"""
    b = body if isinstance(body, dict) else {}
    start_mode = str(b.get("start") or "primary").strip().lower()
    if start_mode not in ("primary", "all", "none"):
        start_mode = "primary"
    allow_dl = b.get("allow_download", True) is not False
    hw, net = _hw_net_snapshot()
    prefs = load_prefs()
    rec = recommend_plan(hw, net, prefs)
    rr = rec.get("recommended") or {}
    tgts: List[Tuple[str, Dict[str, Any]]] = []
    seen: List[str] = []
    for role in ("llm", "llm_mini", "control"):
        t = rr.get(role)
        if not isinstance(t, dict) or not t.get("id") or t["id"] in seen:
            continue
        seen.append(t["id"])
        tgts.append((role, t))
    # W56：把当前档（用户已选或自动推荐）的模型也纳入部署目标（t3 网关档不在此启动）
    tier_deploy: Optional[Dict[str, Any]] = None
    try:
        _tp = w56_plan(hw=hw, prefs=prefs, probe_ports=False)
        _tinfo = next((x for x in (_tp.get("tiers") or []) if x.get("tier") == _tp.get("current")), None) or {}
        if _tinfo.get("tier") and _tinfo.get("tier") != "t3" and _tinfo.get("pid") and _tinfo["pid"] not in seen:
            seen.append(_tinfo["pid"])
            _tm = _tinfo.get("model") or {}
            tgts.insert(0, ("tier", {"id": _tinfo["pid"],
                                   "label": "W56 当前档模型（%s %s · %s）" % (_tinfo.get("tier"), _tinfo.get("name"), _tm.get("name") or ""),
                                   "file": _tm.get("file") or "", "exists": bool(_tm.get("exists")),
                                   "managed": True, "size_mb": _tm.get("size_mb") or 0, "role": "tier",
                                   "model_path": os.path.join(MODELS_DIR, _tm.get("file") or "")}))
        tier_deploy = {"selected": _tp.get("selected"), "current": _tp.get("current"), "current_no": _tp.get("current_no"),
                       "tier_model": _tinfo.get("pid") or "", "max_reachable": _tp.get("max_reachable")}
    except Exception:
        tier_deploy = None
    applied = _apply_recommend_to_prefs(rec)
    downloads: List[Dict[str, Any]] = []
    manual: List[Dict[str, Any]] = []
    started: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    for role, t in tgts:
        pid = t["id"]
        entry = _catalog_by_pid(pid)
        if not t.get("exists"):
            if entry is None or not entry.get("managed"):
                manual.append({"id": pid, "label": t.get("label"), "role": role, "file": t.get("file"),
                               "model_path": t.get("model_path"), "reason": "not_managed", "hint": _manual_download_hint(pid)})
                continue
            if not allow_dl:
                manual.append({"id": pid, "label": t.get("label"), "role": role, "file": t.get("file"),
                               "model_path": t.get("model_path"), "reason": "download_disabled", "hint": _manual_download_hint(pid)})
                continue
            r = start_download(pid)
            if r.get("ok") and r.get("status") in ("queued", "downloading", "verifying", "done"):
                downloads.append({"id": pid, "label": t.get("label"), "role": role, "task": r.get("task") or {}})
                continue
            if r.get("ok") and r.get("status") == "exists":
                pass  # 文件刚出现 → 继续走启动
            else:
                manual.append({"id": pid, "label": t.get("label"), "role": role, "file": t.get("file"),
                               "model_path": t.get("model_path"), "reason": r.get("reason") or "no_verified_source",
                               "hint": r.get("hint") or _manual_download_hint(pid)})
                continue
        if start_mode == "none" or (start_mode == "primary" and role != "llm"):
            skipped.append({"id": pid, "label": t.get("label"), "role": role, "exists": True,
                            "note": "模型已就绪，未立即启动（需要时自动加载；也可到「模型接入」手动启动）"})
            continue
        r = _do_deploy(pid, entry, {"start_hint": _hint_line(entry)})
        _already = False
        if (not r.get("ok")) and r.get("reason") == "port_busy" and r.get("already_running"):
            # W50：端口已被占用 + /v1/models 按 OpenAI 兼容格式正常响应 → 就是该模型已在运行（本机主找词 9B 常驻 18104），
            # 不应报「启动失败」；仅当探测失败才保留 port_busy 的诚实提示（可能是别的程序占用）。
            _bp = int(r.get("port") or 0)
            _pr = _models_probe("http://127.0.0.1:%d/v1" % _bp, "", timeout=1.5) if _bp else {}
            if _pr.get("http_ok"):
                _rec = ((load_services().get("services") or {}).get(pid)) or {}
                _already = True
                r = {"ok": True, "already_running": True, "running": True, "pid": _rec.get("pid") or 0, "port": _bp,
                     "note": "已在运行（端口 %d 已监听且 /v1/models 响应正常），无需重复启动" % _bp}
        started.append({"id": pid, "label": t.get("label"), "role": role, "ok": bool(r.get("ok")), "pid": r.get("pid"),
                        "port": r.get("port"), "running": bool(r.get("running")), "already_running": _already,
                        "reason": r.get("reason") or "", "hint": r.get("hint") or "",
                        "note": str(r.get("note") or r.get("error") or "")[:200]})
    return {
        "ok": True, "tier": rec.get("tier"), "tier_label": rec.get("tier_label"), "summary": rec.get("summary"),
        "start_mode": start_mode, "applied": applied, "started": started, "skipped": skipped,
        "downloads": downloads, "manual": manual, "recommended": rr, "missing_downloads": rec.get("missing_downloads") or [],
        "warnings": rec.get("warnings") or [],
        "note": _deploy_summary_note(started, downloads, manual, skipped, rec.get("missing_downloads") or []),
        "ai_tier": tier_deploy,
    }


def test_all(body: Any = None) -> Dict[str, Any]:
    """POST /api/ai_ability/test_all：一键测试（只读探测，不 chat 不烧 token，不启动进程）。"""
    b = body if isinstance(body, dict) else {}
    include_online = b.get("online", True) is not False
    t0 = time.time()
    hw, net = _hw_net_snapshot()
    prefs = load_prefs()
    rec = recommend_plan(hw, net, prefs)
    rr = rec.get("recommended") or {}
    checks: List[Dict[str, Any]] = []

    def add(kind: str, cid: str, label: str, level: str, note: str, ok: Optional[bool] = None, ms: Optional[int] = None) -> None:
        checks.append({"kind": kind, "id": cid, "label": label, "level": level,
                       "ok": bool(ok if ok is not None else level != "fail"), "note": str(note)[:220],
                       "ms": int(ms) if ms is not None else 0})

    add("runtime", "llama_exe", "llama-server.exe", "ok" if os.path.isfile(LLAMA_EXE) else "fail",
        ("就绪：%s" % LLAMA_EXE) if os.path.isfile(LLAMA_EXE) else ("缺失：%s" % LLAMA_EXE))
    add("runtime", "models_dir", "模型目录", "ok" if os.path.isdir(MODELS_DIR) else "fail",
        ("已发现：%s" % MODELS_DIR) if os.path.isdir(MODELS_DIR) else ("未找到：%s" % MODELS_DIR))
    add("runtime", "auto_start", "按需自动加载（auto_start_local）", "ok" if prefs.get("auto_start_local", True) else "warn",
        "已开启：本地模型端口未监听时会自动启动（白名单端口）" if prefs.get("auto_start_local", True) else "已关闭：本地模型需要手动一键部署")
    add("runtime", "prefer_local", "优先本地模型（省在线费用）", "ok" if prefs.get("prefer_local") else "warn",
        "已开启：本地前置 + 付费在线 LLM 已屏蔽" if prefs.get("prefer_local") else "未开启：本地不可用时仍会走在线模型（可能产生费用）")

    # 本地：推荐目标 + 其它已启用的桥接本地模型
    tgts: List[Dict[str, Any]] = []
    for role in ("llm", "llm_mini", "control"):
        t = rr.get(role)
        if isinstance(t, dict) and t.get("id") and all(t["id"] != x["id"] for x in tgts):
            tgts.append(t)
    for m in build_local_models(_bridge_providers_safe(), prefs, None):
        if m.get("can_toggle") and m.get("enabled") and (m.get("port_up") or m.get("managed_pid")) and all(m["pid"] != x["id"] for x in tgts):
            tgts.append({"id": m["pid"], "label": m.get("label"), "file": m.get("file"), "port": m.get("port"),
                         "exists": bool(m.get("file_exists")), "managed": True, "role": "extra"})
    for t in tgts:
        pid = t.get("id")
        port = int(t.get("port") or 0)
        c0 = time.time()
        up = bool(port and _port_open("127.0.0.1", port, timeout=0.3))
        if not t.get("exists"):
            dl = pid in DOWNLOAD_WHITELIST
            add("local", pid, t.get("label") or pid, "fail",
                "模型文件缺失：%s（%s）" % (t.get("file") or "?", "可自动下载（白名单）" if dl else "需手动放置权重"),
                ok=False, ms=int((time.time() - c0) * 1000))
            continue
        if not up:
            add("local", pid, t.get("label") or pid, "warn",
                "未加载（端口 %d 未监听）：需要时会自动加载；也可在「模型接入」点一键部署" % port,
                ok=True, ms=int((time.time() - c0) * 1000))
            continue
        pr = _models_probe("http://127.0.0.1:%d/v1" % port, "", timeout=1.6)
        okp = bool(pr.get("http_ok"))
        add("local", pid, t.get("label") or pid, "ok" if okp else "warn",
            ("运行中 · 端口 %d · /v1/models HTTP %s" % (port, pr.get("http_status"))) if okp else
            ("端口 %d 在监听但 /v1/models 未按 OpenAI 兼容格式响应（%s）" % (port, pr.get("error") or ("HTTP %s" % pr.get("http_status")))),
            ok=True, ms=int((time.time() - c0) * 1000))

    # 在线：只读 GET /models（1 次，不 chat）；匿名不探测
    if include_online:
        try:
            import llm_lyric_bridge as br
            provs = br.providers_status(probe=False)
        except Exception:
            provs = []
        for p in provs:
            if p.get("kind") not in ("online", "anon"):
                continue
            pid = p.get("id")
            if p.get("kind") == "anon":
                add("online", pid, p.get("label") or pid, "ok", "免 Key 匿名兜底（不探测，可能限流）", ok=True)
                continue
            if not p.get("enabled", True):
                add("online", pid, p.get("label") or pid, "warn", "已屏蔽/停用（未启用接入），跳过探测", ok=True)
                continue
            if not p.get("has_key"):
                add("online", pid, p.get("label") or pid, "warn", "未配置 Key（不可用）", ok=True)
                continue
            c0 = time.time()
            try:
                prof = br.PROFILES.get(pid) or {}
                key, _src = br._resolve_key(prof)
            except Exception:
                key, prof = "", {}
            if not key:
                add("online", pid, p.get("label") or pid, "warn", "未解析到 Key（跳过探测）", ok=True)
                continue
            pr = _models_probe(str(prof.get("base_url") or ""), key, timeout=4.0)
            add("online", pid, p.get("label") or pid, "ok" if pr.get("http_ok") else "fail",
                ("在线 API 可达（GET /models HTTP %s；不消耗 token）" % pr.get("http_status")) if pr.get("http_ok")
                else ("在线 API 探测失败：%s" % (pr.get("error") or ("HTTP %s" % pr.get("http_status")))),
                ok=bool(pr.get("http_ok")), ms=int((time.time() - c0) * 1000))

    # ASR / 预留资产 / 人声分离
    asr = rr.get("asr") or {}
    if asr.get("id"):
        add("asr", asr.get("id"), asr.get("label") or asr.get("id"), "ok" if asr.get("installed") else "fail",
            "已部署" if asr.get("installed") else "未找到模型目录（请检查 asr_models）", ok=bool(asr.get("installed")))
    for k in ("embed", "rerank"):
        a = rr.get(k) or {}
        if a.get("id"):
            add("asset", a["id"], a.get("label") or a["id"], "ok" if a.get("present") else "warn",
                ("已在本机（%s）" % ("已接入" if a.get("wired") else "预留·未接入网关，不影响使用")) if a.get("present") else "未找到（可选，不影响使用）",
                ok=True)
    sep = rr.get("stem_sep") or {}
    if sep.get("id"):
        add("heavy", sep["id"], sep.get("label") or sep["id"], "ok" if sep.get("exists") else "warn",
            ("已部署 · 建议%s" % ("开启" if sep.get("recommended_enabled") else "关闭")) if sep.get("exists") else "未找到 Kim_Vocal_2.onnx（人声分离不可用）",
            ok=True)

    summary = {"pass": sum(1 for c in checks if c["level"] == "ok"),
               "warn": sum(1 for c in checks if c["level"] == "warn"),
               "fail": sum(1 for c in checks if c["level"] == "fail")}
    note = ("测试完成：%d 通过 · %d 提示 · %d 失败（只读探测，未调用 chat、未消耗 token）"
            % (summary["pass"], summary["warn"], summary["fail"]))
    return {"ok": summary["fail"] == 0, "at": time.time(), "elapsed_ms": int((time.time() - t0) * 1000),
            "tier": rec.get("tier"), "summary": summary, "checks": checks, "note": note}


def _bridge_providers_safe() -> List[Dict[str, Any]]:
    try:
        import llm_lyric_bridge as b
        return b.providers_status(probe=False)
    except Exception:
        return []


# ---- 按需自动加载（在调用本地 LLM 前确保端口就绪；白名单 + 自管登记 + 冷却 + 回退）----

def _as_fail(pid: str, cool: float = AUTO_START_FAIL_COOLDOWN_S) -> None:
    cool = max(1.0, float(cool))
    with _AS_LOCK:
        _AS_STATE["last_fail"][pid] = time.time() - max(0.0, AUTO_START_FAIL_COOLDOWN_S - cool)


def _mark_autostart(pid: str, rpid: int, port: int, entry: Dict[str, Any]) -> None:
    now = time.time()
    try:
        with _LOCK:
            s = load_services()
            rec = (s.get("services") or {}).get(pid)
            if not isinstance(rec, dict):
                rec = {"id": pid, "pid": int(rpid), "port": int(port), "alias": entry.get("alias") or pid,
                       "started_at": now, "cmd": [], "log": "", "model": os.path.join(MODELS_DIR, entry.get("file") or "")}
                s["services"][pid] = rec
            rec["autostart"] = True
            rec["last_used_at"] = now
            _save_services(s)
    except Exception:
        pass


def touch_local(pid: str) -> bool:
    """刷新「最近使用时间」（仅更新已登记的自管记录；≤20s 节流，避免频繁写盘）。不启动/不结束进程。"""
    pid = str(pid or "")
    now = time.time()
    with _AS_LOCK:
        if now - float(_TOUCH_AT.get(pid) or 0.0) < 20.0:
            return False
        _TOUCH_AT[pid] = now
    try:
        with _LOCK:
            s = load_services()
            rec = (s.get("services") or {}).get(pid)
            if not isinstance(rec, dict):
                return False
            rec["last_used_at"] = now
            _save_services(s)
        return True
    except Exception:
        return False


def _autostart_one(pid: str, entry: Dict[str, Any], wait_s: float = AUTO_START_TIMEOUT_S) -> Dict[str, Any]:
    t0 = time.time()
    port = int(entry.get("port") or 0)
    if port in MANAGED_PORTS and _port_open("127.0.0.1", port, 0.25):
        touch_local(pid)
        return {"ok": True, "id": pid, "pid": 0, "port": port, "already": True, "elapsed_s": 0.0, "note": "本地服务端口已在监听"}
    now = time.time()
    with _AS_LOCK:
        lf = float(_AS_STATE["last_fail"].get(pid) or 0.0)
    if lf and (now - lf) < AUTO_START_FAIL_COOLDOWN_S:
        return {"ok": False, "id": pid, "port": port, "reason": "recent_failure_cooldown",
                "note": "最近自动加载失败过（%.0f 秒前），冷却中" % (now - lf)}
    if port not in MANAGED_PORTS:
        return {"ok": False, "id": pid, "port": port, "reason": "port_not_whitelisted", "note": "端口不在面板自管白名单（18101–18104 / 18201–18205）"}
    if not os.path.isfile(LLAMA_EXE):
        _as_fail(pid)
        return {"ok": False, "id": pid, "port": port, "reason": "exe_missing", "note": "未找到 llama-server.exe（%s）" % LLAMA_EXE}
    model_path = os.path.join(MODELS_DIR, str(entry.get("file") or ""))
    if not (entry.get("file") and os.path.isfile(model_path)):
        _as_fail(pid)
        return {"ok": False, "id": pid, "port": port, "reason": "model_missing",
                "note": "模型文件缺失：%s" % model_path, "hint": _manual_download_hint(pid)}
    hw = _hw_cached()
    if hw and hw.get("has_nvidia"):
        need = int(entry.get("vram_need_mb") or 0)
        free = int(hw.get("vram_free_mb") or 0)
        if need > 0 and free > 0 and free < need:
            _as_fail(pid, cool=30.0)
            return {"ok": False, "id": pid, "port": port, "reason": "vram_insufficient",
                    "note": "显存不足：%s 需约 %dMB，当前空闲 %dMB → 跳过该模型（回退下一个）" % (entry.get("alias") or pid, need, free)}
    with _AS_LOCK:
        r = _do_deploy(pid, entry, {"start_hint": _hint_line(entry)})
    if not r.get("ok"):
        _as_fail(pid)
        return {"ok": False, "id": pid, "port": port, "reason": r.get("reason") or "deploy_failed",
                "note": str(r.get("note") or r.get("error") or "启动失败")[:200], "hint": r.get("hint") or ""}
    rpid = int(r.get("pid") or 0)
    deadline = time.time() + max(1.0, float(wait_s))
    up = bool(r.get("running"))
    ready = bool(r.get("ready"))
    alive = True
    while not up and time.time() < deadline:
        time.sleep(0.5)
        if _port_open("127.0.0.1", port, 0.25):
            up = True
            break
        if rpid and _pid_image_name(rpid) == "":
            alive = False
            break
    # W50：端口监听 ≠ 模型就绪（llama-server 加载中 /health=503，chat 也 503）→ 必须等 /health 200 才算加载完成，
    # 否则 ensure_provider 返回 running 后紧接着的第一条聊天会失败（实测 HTTP 503 Loading model）。
    while up and not ready and time.time() < deadline:
        if _llama_health_ok(port, timeout=0.8):
            ready = True
            break
        if rpid and _pid_image_name(rpid) == "":
            alive = False
            break
        time.sleep(0.3)
    elapsed = round(time.time() - t0, 1)
    if up and ready:
        pr = _models_probe("http://127.0.0.1:%d/v1" % port, "", timeout=1.5)
        _mark_autostart(pid, rpid, port, entry)
        with _AS_LOCK:
            _AS_STATE["last_fail"].pop(pid, None)
        return {"ok": True, "id": pid, "pid": rpid, "port": port, "started": True, "elapsed_s": elapsed,
                "models_ok": bool(pr.get("http_ok")),
                "note": "已按需自动加载 %s（端口 %d，%.1fs）" % (entry.get("alias") or pid, port, elapsed)}
    _as_fail(pid, cool=(20.0 if alive else 90.0))
    return {"ok": False, "id": pid, "pid": rpid, "port": port, "elapsed_s": elapsed,
            "reason": ("start_timeout" if alive else "process_exited"),
            "note": (("端口 %d 已监听但模型 %.0fs 内仍未就绪（/health 未 ok，可能仍在加载，稍后会用时重试）" % (port, elapsed)) if (alive and up) else
                     (("已启动但 %.0fs 内端口未就绪（可能仍在加载，稍后会用时重试）" % elapsed) if alive else "llama-server 进程已退出（请看日志）")),
            "log": str(r.get("log") or "")}


def ensure_local_llm_loaded(prefer_id: Optional[str] = None, wait_s: float = AUTO_START_TIMEOUT_S,
                            allow_fallback: bool = True, max_candidates: int = 3) -> Dict[str, Any]:
    """按需自动加载：在调用本地 LLM 前确保其端口就绪（未监听且文件在 → 白名单启动 + poll 端口 ≤ wait_s）。

    - 不重复启动：先查端口；并持有 _AS_LOCK 串行化；失败写冷却（AUTO_START_FAIL_COOLDOWN_S）避免反复拉起。
    - 显存闸门：有 NVIDIA 且空闲显存 < vram_need_mb → 直接跳过该模型（回退下一个）。
    - 绝不 taskkill 未知进程：启动走 _do_deploy（端口被占 → port_busy 不启动；只登记自己启动的 PID）。
    """
    prefs = load_prefs()
    if not prefs.get("auto_start_local", True):
        return {"ok": False, "skipped": True, "reason": "auto_start_disabled", "note": "已在「AI 能力」面板关闭按需自动加载（auto_start_local=false）"}
    order: List[str] = []
    if prefer_id:
        order.append(str(prefer_id))
    for pid in _effective_order_from_prefs(prefs):
        if pid not in order:
            order.append(pid)
    tried: List[Dict[str, Any]] = []
    n_try = 0
    for pid in order:
        e = _catalog_by_pid(pid)
        if e is None or not e.get("managed") or not e.get("bridge"):
            continue
        if not _local_allowed(prefs, pid):
            continue
        if n_try >= max(1, int(max_candidates)):
            break
        n_try += 1
        res = _autostart_one(pid, e, wait_s)
        if res.get("ok"):
            res["candidates_tried"] = n_try
            return res
        tried.append({"id": pid, "reason": res.get("reason") or "", "note": res.get("note") or ""})
        if not allow_fallback:
            break
    return {"ok": False, "reason": "no_local_started", "tried": tried,
            "note": "本地模型未能自动加载：" + ("；".join("%s:%s" % (t.get("id"), t.get("reason")) for t in tried) or "无可用本地模型（未启用/不在白名单）")}


def unload_idle(max_idle_min: Any = None) -> Dict[str, Any]:
    """空闲自动释放：仅释放「被自动加载（autostart=True）且登记过」的 llama-server；空闲 ≥ auto_unload_min 分钟。"""
    prefs = load_prefs()
    if max_idle_min is None:
        try:
            mins = float(prefs.get("auto_unload_min") if prefs.get("auto_unload_min") is not None else 20)
        except (TypeError, ValueError):
            mins = 20.0
    else:
        try:
            mins = float(max_idle_min or 0)
        except (TypeError, ValueError):
            mins = 0.0
    if mins <= 0:
        return {"ok": True, "unloaded": [], "note": "空闲自动卸载已关闭（auto_unload_min=0）"}
    svc = (load_services().get("services") or {})
    now = time.time()
    out: List[Dict[str, Any]] = []
    for pid, rec in list(svc.items()):
        if not isinstance(rec, dict) or not rec.get("autostart"):
            continue
        last = float(rec.get("last_used_at") or rec.get("started_at") or 0.0)
        if last and (now - last) >= mins * 60.0:
            r = _do_undeploy(pid, _catalog_by_pid(pid), None)
            out.append({"id": pid, "stopped": bool(r.get("stopped")), "note": r.get("note") or r.get("error") or ""})
    return {"ok": True, "unloaded": out, "note": ("已释放 %d 个空闲自启动模型" % len(out)) if out else "没有需要释放的空闲自启动模型"}


def assistant_call(action: Any, args: Any = None) -> Dict[str, Any]:
    """供 AI 控制台（/api/assistant/action 或自建工具）调用的统一入口（不改 assistant_api.py）。

    action: status | recommend | apply_recommended | prefer_local | set_order | deploy_recommended
            | test_all | download_status | ensure_local | unload_idle | prefs
    """
    a = str(action or "").strip().lower()
    g = args if isinstance(args, dict) else {}
    try:
        if a == "status":
            hw, net = _hw_net_snapshot()
            prefs = load_prefs()
            return {"ok": True, "recommend": recommend_plan(hw, net, prefs),
                    "provider_order": _effective_order_from_prefs(prefs),
                    "saved_provider_order": prefs.get("provider_order"),
                    "prefer_local": bool(prefs.get("prefer_local")),
                    "auto_start_local": bool(prefs.get("auto_start_local", True))}
        if a == "recommend":
            hw, net = _hw_net_snapshot()
            prefs = load_prefs()
            return {"ok": True, "recommend": recommend_plan(hw, net, prefs), "prefs": public_prefs(prefs)}
        if a == "apply_recommended":
            return update_prefs({"apply_recommended": True})
        if a == "prefer_local":
            return update_prefs({"prefer_local": bool(g.get("on", g.get("value", True)))})
        if a == "set_order":
            order = g.get("order") if isinstance(g.get("order"), list) else (g.get("provider_order") if isinstance(g.get("provider_order"), list) else None)
            return update_prefs({"provider_order": order})
        if a in ("deploy_recommended", "deploy_all"):
            return deploy_recommended({"start": g.get("start") or "primary", "allow_download": g.get("allow_download", True)})
        if a == "test_all":
            return test_all({"online": g.get("online", True)})
        if a in ("download_status", "downloads"):
            return downloads_status()
        if a == "ensure_local":
            return ensure_local_llm_loaded(prefer_id=g.get("id"), allow_fallback=g.get("allow_fallback", True))
        if a == "unload_idle":
            return unload_idle(g.get("max_idle_min"))
        if a == "prefs":
            return update_prefs(g)
        # ---- W56：4 主档（tiers / set_tier / ensure_tier）----
        if a in ("tiers", "tier", "tier_status", "ai_tier", "ai_tiers"):
            return {"ok": True, "ai_tier": w56_plan(prefs=load_prefs()), "prefs": public_prefs(load_prefs())}
        if a in ("set_tier", "use_tier"):
            _b: Dict[str, Any] = {"ai_tier": g.get("tier", g.get("id", g.get("value", "auto")))}
            if g.get("model") is not None:
                _b["ai_tier_model"] = g.get("model")
            return update_prefs(_b)
        if a == "ensure_tier":
            hw0, _net0 = _hw_net_snapshot()
            return ensure_tier_model(g.get("tier", g.get("id", g.get("value", "auto"))), hw=hw0,
                                     prefs=load_prefs(), variant=g.get("variant", g.get("model", "auto")))
        return {"ok": False, "error": "unknown_action",
                "actions": ["status", "recommend", "apply_recommended", "prefer_local", "set_order",
                            "deploy_recommended", "test_all", "download_status", "ensure_local", "unload_idle", "prefs",
                            "tiers", "set_tier", "ensure_tier"]}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (e.__class__.__name__, str(e)[:140])}


# ---------------------------------------------------------------------------
# 5. 状态聚合（纯函数 build_* 便于离线验证；collect_* 做真实探测）
# ---------------------------------------------------------------------------

def _cost_level(e: Dict[str, Any]) -> str:
    kind = str(e.get("kind") or "")
    try:
        lat = float(e.get("est_latency_s") or 0)
        vram = int(e.get("min_vram_mb") or 0)
    except (TypeError, ValueError):
        lat, vram = 0.0, 0
    if kind == "local_rule":
        return "低（本地规则，近零开销）"
    if kind == "manual_web":
        return "人工（需手动操作）"
    if kind == "local_model":
        if vram >= 6000 or lat >= 30:
            return "高（本地重模型：约 %.0fs/次，需显存 ~%dMB）" % (lat, vram)
        if vram >= 1500 or lat >= 8:
            return "中（本地模型：约 %.0fs/次）" % lat
        return "低（本地轻量：约 %.0fs/次）" % lat
    # online_api
    return "中（在线调用：约 %.0fs/次，走网络）" % lat if lat < 30 else "高（在线/慢速：约 %.0fs/次）" % lat


def _cost_rank(level: str) -> int:
    s = str(level or "")
    if s.startswith("高"):
        return 3
    if s.startswith("中"):
        return 2
    if s.startswith("低"):
        return 1
    return 2


def _trim_chain_entry(e: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "id": e.get("id"), "name": e.get("name"), "kind": e.get("kind"), "score": e.get("score"),
        "est_latency_s": e.get("est_latency_s"), "quality": e.get("quality"),
        "min_vram_mb": e.get("min_vram_mb"), "min_ram_mb": e.get("min_ram_mb"), "cpu": e.get("cpu"),
        "needs_network": bool(e.get("needs_network")), "reason": str(e.get("reason") or "")[:160],
        "cost_level": _cost_level(e),
    }


def _compact_gateway(gw_st: Dict[str, Any]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": True, "module": gw_st.get("module"), "version": gw_st.get("version"),
                           "services": {}, "providers": {}}
    cfg = gw_st.get("config") or {}
    out["config"] = {
        "config_path": cfg.get("config_path"), "file_loaded": bool(cfg.get("file_loaded")),
        "config_error": cfg.get("config_error") or "", "api_keys": dict(cfg.get("api_keys") or {}),
        "key_sources": dict(cfg.get("key_sources") or {}),
    }
    for svc, s in (gw_st.get("services") or {}).items():
        chain = [_trim_chain_entry(e) for e in (s.get("chain") or [])]
        out["services"][svc] = {
            "label": s.get("label") or svc, "budget": s.get("budget"), "available": bool(s.get("available")),
            "chain": chain[:8], "chain_total": len(chain), "chain_ids": [e["id"] for e in chain[:8]],
            "primary": chain[0] if chain else None,
            "fallback": [e["name"] for e in chain[1:4]],
        }
    for pid, p in (gw_st.get("providers") or {}).items():
        out["providers"][pid] = {
            "id": pid, "name": p.get("name"), "kind": p.get("kind"), "available": bool(p.get("available")),
            "enabled": bool(p.get("enabled")), "services": list(p.get("services") or []),
            "notes": str(p.get("notes") or "")[:200],
            "cost_level": _cost_level({"kind": p.get("kind"), **(p.get("cost") or {})}),
        }
    asr = copy.deepcopy(gw_st.get("asr_routing") or {})
    bench = (asr.pop("benchmark", None) or {})
    asr_chain = [_trim_chain_entry(e) for e in (asr.pop("chain", None) or [])]
    asr_out: Dict[str, Any] = {k: asr.get(k) for k in ("lang", "budget", "low_spec", "high_ram", "need_timestamps",
                                                       "primary", "primary_name", "reason", "chain_ids")}
    asr_out["chain"] = asr_chain[:8]
    asr_out["benchmark_models"] = bench.get("models") or {}
    asr_out["benchmark_dataset"] = bench.get("dataset") or ""
    asr_out["routing_conclusion"] = bench.get("routing_conclusion") or {}
    out["asr"] = asr_out
    bm = dict(gw_st.get("benchmark") or {})
    out["benchmark"] = {
        "enabled": bool(bm.get("enabled", True)), "mode": bm.get("mode") or "optional_first_run",
        "offer": bool(bm.get("offer")), "has_results": bool(bm.get("has_results")),
        "results_file": bm.get("results_file") or "", "plan": list(bm.get("plan") or [])[:6],
        "how": str(bm.get("how") or "")[:300],
    }
    return out


def build_llm_plan(prefs: Dict[str, Any], bridge_providers: Sequence[Dict[str, Any]], budget: str,
                   hw: Optional[Dict[str, Any]] = None, net_online: Optional[bool] = None) -> Dict[str, Any]:
    """歌词桥接（LLM_SELECT 实际执行方）的选型方案：预算 × 显存 × 打勾 × 端口/Key × 网络（纯函数）。"""
    hw = hw or {}
    provs = [p for p in (bridge_providers or []) if isinstance(p, dict)]
    by_id = {str(p.get("id")): p for p in provs}
    catalog = {e["pid"]: e for e in LOCAL_CATALOG}
    if budget == "eco":
        pref_order = ["local_qwen35_2b", "local_qwen35_0_8b", "local_qwen35_4b", "local_qwen35_9b",
                      "online_deepseek", "online_ling", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b",
                      "online_pollinations_anon"]
        policy = "省电（W64 实测）：本地 2B 默认（29-case 21/4/4/0、0.34s）；找词特化 Spark-X2.6-1.7B（24/1/4/0、0.35s、1.65GB）为最强 1B 档（插件 lyric_rerank，找词建议优先启用）；0.8B 找词禁用（17/8 错版）；免费在线 GLM 已从推荐清单移除；付费在线后置"
    elif budget == "quality":
        pref_order = ["local_qwen35_9b", "online_deepseek", "local_qwen35_4b", "local_qwen35_2b", "online_ling",
                      "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "online_pollinations_anon"]
        policy = "性能（W64 实测）：找词 Spark-X2.6-1.7B（24/1/4/0）> 2B（21/4/4/0）> 9B（20/3/6/0）> 4B（19/4/6/0）；通用/控制台仍 9B 最强（95.7 A+）→ 付费 DeepSeek → 4B → 2B；免费在线 GLM 已从推荐清单移除；匿名兜底最后"
    else:
        pref_order = ["local_qwen35_2b", "online_deepseek", "online_ling", "local_qwen35_9b", "local_qwen35_4b",
                      "online_pollinations_anon", "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b"]
        policy = "标准（W64 实测）：本地 2B 默认（零成本、隐私好）；找词特化 Spark-X2.6-1.7B 更准（24/29）→ 本地未就绪/要高精度走 DeepSeek/Ling → 9B/4B → 匿名兜底最后；免费在线 GLM 已从推荐清单移除"
    order: List[str] = [x for x in pref_order if x in by_id]
    for p in provs:
        pid = str(p.get("id"))
        if pid not in order:
            order.append(pid)

    has_nv = bool(hw.get("has_nvidia"))
    try:
        vram_free = int(hw.get("vram_free_mb") or 0)
    except (TypeError, ValueError):
        vram_free = 0
    rows: List[Dict[str, Any]] = []
    for pid in order:
        p = by_id[pid]
        kind = str(p.get("kind") or "")
        enabled = bool(p.get("enabled", True))
        avail = bool(p.get("available"))
        why = ""
        if not enabled:
            why = "未打勾（已在面板停用）"
        elif not avail:
            why = str(p.get("note") or "不可用")
        need = int((catalog.get(pid) or {}).get("vram_need_mb") or 0)
        if enabled and avail and has_nv and need > 0 and vram_free < need:
            avail = False
            why = "显存闸门：需约 %dMB，当前空闲 %dMB → 降级到下一项" % (need, vram_free)
        if enabled and avail and kind == "online" and net_online is False:
            avail = False
            why = "当前离线（网络探测不可达）→ 跳过在线模型"
        if enabled and avail and kind == "local" and need >= 6000 and budget == "eco" and has_nv:
            avail = False
            why = "省电档不启用重模型（显存需求 %dMB）" % need
        if kind == "local":
            cost = "低" if need <= 1600 else ("中" if need <= 3600 else "高")
        elif kind == "online":
            cost = "低（免费）" if pid == "custom_glm" else "中"
        else:
            cost = "低"
        rows.append({"id": pid, "label": p.get("label") or pid, "kind": kind, "enabled": enabled,
                     "available": bool(avail), "cost_level": cost, "port_up": bool(p.get("available")),
                     "est_latency_s": None, "why": why})
    primary = next((r for r in rows if r["enabled"] and r["available"]), None)
    note = ""
    if primary is None:
        note = "当前没有可用的大模型：本地服务未启动且在线 Key 未配置/已停用 → 长混剪找词会回退旧逻辑（识曲/ASR 原句）"
    elif primary["id"] == "online_pollinations_anon":
        note = "仅剩免 Key 匿名公共接口兜底（可能限流/排队，无隐私保证）"
    elif primary["kind"] == "online":
        note = "首选为在线模型：会产生 token 费用并上传歌词文本片段，请注意隐私与额度"
    return {"policy": policy, "budget": budget, "order": rows,
            "primary": primary["id"] if primary else "",
            "primary_label": (primary["label"] if primary else ""), "note": note}


def build_scenes(gateway_services: Dict[str, Any], llm_plan: Dict[str, Any],
                 asr_routing: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """场景 × 服务 → 选用模型 / 开销档位（纯函数，全部取自真实链与方案，不编造）。"""
    asr_routing = asr_routing or {}
    out: List[Dict[str, Any]] = []
    for sc in SCENES:
        picks: List[Dict[str, Any]] = []
        for svc in sc["uses"]:
            if svc == "LLM_SELECT" and llm_plan.get("primary"):
                pr = next((r for r in llm_plan.get("order") or [] if r["id"] == llm_plan["primary"]), None)
                picks.append({"svc": svc, "svc_label": "LLM 找词选句填词（歌词桥接）",
                              "model": pr["label"] if pr else llm_plan["primary"], "id": llm_plan["primary"],
                              "kind": pr["kind"] if pr else "", "cost_level": (pr["cost_level"] + "（按需启动的本地/在线模型）") if pr else "中",
                              "note": llm_plan.get("note") or ""})
                continue
            if svc == "LLM_SELECT":
                picks.append({"svc": svc, "svc_label": "LLM 找词选句填词（歌词桥接）", "model": "无可用大模型",
                              "id": "", "kind": "", "cost_level": "低（回退旧逻辑）", "note": llm_plan.get("note") or ""})
                continue
            s = gateway_services.get(svc) or {}
            ch = s.get("chain") or []
            if svc == "ASR":
                prim = None
                pid = asr_routing.get("primary")
                for e in ch:
                    if pid and e.get("id") == pid:
                        prim = e
                        break
                if prim is None and ch:
                    prim = ch[0]
                if prim:
                    picks.append({"svc": svc, "svc_label": s.get("label") or svc, "model": prim.get("name"),
                                  "id": prim.get("id"), "kind": prim.get("kind"), "cost_level": prim.get("cost_level") or "",
                                  "note": str(asr_routing.get("reason") or prim.get("reason") or "")[:120]})
                else:
                    picks.append({"svc": svc, "svc_label": s.get("label") or svc, "model": "无可用 ASR（回退手动字幕）",
                                  "id": "", "kind": "", "cost_level": "低", "note": ""})
                continue
            if ch:
                e = ch[0]
                picks.append({"svc": svc, "svc_label": s.get("label") or svc, "model": e.get("name"), "id": e.get("id"),
                              "kind": e.get("kind"), "cost_level": e.get("cost_level") or "",
                              "note": str(e.get("reason") or "")[:120]})
            else:
                picks.append({"svc": svc, "svc_label": s.get("label") or svc, "model": "无可用提供方", "id": "",
                              "kind": "", "cost_level": "低", "note": ""})
        rank = max([_cost_rank(p.get("cost_level") or "") for p in picks] or [1])
        out.append({"id": sc["id"], "name": sc["name"], "desc": sc["desc"],
                    "cost": {3: "高", 2: "中", 1: "低"}.get(rank, "中"), "picks": picks})
    return out


def build_local_models(providers: Sequence[Dict[str, Any]], prefs: Dict[str, Any],
                       services: Optional[Dict[str, Any]] = None, models_dir: Optional[str] = None) -> List[Dict[str, Any]]:
    """本地大模型列表（文件是否存在 / 端口是否监听 / 是否打勾 / 是否由面板登记启动）。纯函数（只读文件系统）。"""
    prow = {str(p.get("id")): p for p in (providers or []) if isinstance(p, dict)}
    mdir = models_dir or MODELS_DIR
    svc = (services or {}).get("services") or {}
    enabled_local = prefs.get("enabled_local_providers")
    out: List[Dict[str, Any]] = []
    for e in LOCAL_CATALOG:
        pid = e["pid"]
        p = prow.get(pid)
        finfo = {"exists": False, "size_mb": 0.0}
        if e.get("file"):
            finfo = _file_info(os.path.join(mdir, e["file"]))
        port = int((p or {}).get("local_port") or e.get("port") or 0)
        up = bool(port and _port_open("127.0.0.1", port, timeout=0.2))
        rec = svc.get(pid) if isinstance(svc, dict) else None
        if e["bridge"]:
            enabled = (pid in enabled_local) if isinstance(enabled_local, list) else True
        else:
            enabled = False   # 未注册到桥接（不参与歌词自动选型）
        state = "running" if up else ("stopped" if finfo["exists"] else ("external" if not e.get("file") else "missing"))
        out.append({
            "pid": pid, "bridge": bool(e["bridge"]), "label": (p or {}).get("label") or e["alias"],
            "alias": e["alias"], "file": e.get("file") or "", "file_exists": bool(finfo["exists"]),
            "file_size_mb": round(float(finfo["size_mb"] or e.get("size_mb") or 0), 1),
            "port": port, "port_up": up, "managed": bool(e.get("managed")), "running": up,
            "state": state, "enabled": bool(enabled), "can_toggle": bool(e["bridge"]),
            "role": e["role"], "bench": e["bench"],
            "available": bool((p or {}).get("available", up)), "note": str((p or {}).get("note") or ""),
            "start_hint": str((p or {}).get("start_hint") or ""),
            "manager": "aiab" if rec else ("manual" if e.get("managed") is False else ("external" if up else "")),
            "managed_pid": int(rec["pid"]) if isinstance(rec, dict) and rec.get("pid") else 0,
        })
    return out


def build_asr_models(gw_status: Optional[Dict[str, Any]], asr_prefer: str, asr_models_root: str,
                     prod_asr_root: str) -> List[Dict[str, Any]]:
    bench = {}
    if gw_status:
        bench = (((gw_status.get("asr_routing") or {}).get("benchmark") or {}).get("models") or {})
    out: List[Dict[str, Any]] = []
    for m in ASR_MODELS_META:
        b = bench.get(m["bench_key"]) or {}
        if m["dir_kind"] == "gateway":
            d = os.path.join(asr_models_root, m["dir_name"])
        else:
            d = os.path.join(prod_asr_root, m["dir_name"])
        out.append({
            "key": m["key"], "label": m["label"], "pos": m["pos"],
            "provider_ids": m["provider_ids"], "dir": d, "installed": bool(os.path.isdir(d)),
            "selected": (asr_prefer == m["key"]),
            "cer_mix": b.get("cer_mix"), "rtf": b.get("rtf"), "rss_mb": b.get("rss_mb"),
            "e2e_acc": b.get("e2e_acc"), "mae_ms": b.get("mae_ms"), "langs": b.get("langs") or "",
            "note": str(b.get("note") or ""),
        })
    return out


def build_status_payload(gw_status: Optional[Dict[str, Any]], bridge: Dict[str, Any], prefs: Dict[str, Any],
                         services: Optional[Dict[str, Any]] = None, services_error: str = "",
                         llm_assist: Optional[Dict[str, Any]] = None, asr_roots: Optional[Dict[str, str]] = None,
                         extra_notices: Optional[List[str]] = None, first_run: Optional[bool] = None,
                         prefs_file_existed: Optional[bool] = None) -> Dict[str, Any]:
    """把网关 status / 桥接 providers / 偏好 / 文件探测合成前端一次消费的完整快照（纯函数）。"""
    prefs_n = normalize_prefs(prefs)
    out: Dict[str, Any] = {"ok": True, "ver": MODULE_VERSION, "generated_at": time.time(),
                           "prefs": public_prefs(prefs_n), "notices": []}
    notices: List[str] = list(extra_notices or [])

    # ---- 网关 ----
    gw_ok = isinstance(gw_status, dict) and gw_status.get("module") == "ai_capability_gateway"
    if gw_ok:
        gw = _compact_gateway(gw_status)
        hw = gw_status.get("hardware") or {}
        net = gw_status.get("network") or {}
        bd = gw_status.get("budget") or {}
        out["gateway"] = gw
        out["hardware"] = hw
        out["network"] = {
            "enabled": bool(net.get("enabled", True)), "online": net.get("online"),
            "forced_offline": bool(net.get("forced_offline")),
            "rtt_min_ms": net.get("rtt_min_ms"),
            "endpoints": {k: bool(v.get("reachable")) for k, v in (net.get("endpoints") or {}).items()},
            "endpoints_total": len(net.get("endpoints") or {}),
        }
        out["budget"] = {
            "requested": bd.get("requested") or "auto", "resolved": bd.get("resolved") or "balanced",
            "vram_free_mb": int(bd.get("vram_free_mb") or 0),
            "vram_cap_mb": {k: int(v) for k, v in (bd.get("vram_cap_mb") or {}).items()},
            "prefs_override": prefs_n.get("budget_override") or "auto",
            "env_override": bool(os.environ.get("AI_GW_BUDGET")),
        }
    else:
        out["gateway"] = {"ok": False, "services": {}, "providers": {}}
        out["hardware"] = {}
        out["network"] = {"enabled": False, "online": None, "endpoints": {}, "endpoints_total": 0}
        out["budget"] = {"requested": prefs_n.get("budget_override") or "auto",
                         "resolved": prefs_n.get("budget_override") if prefs_n.get("budget_override") in ("eco", "balanced", "quality") else "balanced",
                         "vram_free_mb": 0, "vram_cap_mb": {}, "prefs_override": prefs_n.get("budget_override") or "auto",
                         "env_override": bool(os.environ.get("AI_GW_BUDGET"))}
        notices.append("AI 网关（ai_capability_gateway）未能加载，自动分级以「预算偏好 + 模型目录」静态估算显示。")

    budget_resolved = out["budget"]["resolved"]
    net_online = out["network"].get("online")

    # ---- 桥接模型 ----
    bprovs = list(bridge.get("providers") or [])
    out["bridge"] = {"ok": bool(bridge.get("ok")), "version": bridge.get("version") or "",
                     "auto_order": list(bridge.get("auto_order") or []), "providers": bprovs,
                     "error": bridge.get("error") or ""}
    local_models = build_local_models(bprovs, prefs_n, services)
    out["local_models"] = local_models

    online_models: List[Dict[str, Any]] = []
    custom_models: List[Dict[str, Any]] = []
    for p in bprovs:
        pid = str(p.get("id") or "")
        if pid.startswith("custom_"):
            c = next((x for x in prefs_n["custom_apis"] if x["id"] == pid), None)
            if c:
                custom_models.append({
                    "id": pid, "name": c["name"], "base_url": c["base_url"], "model": c["model"],
                    "enabled": bool(c["enabled"]), "has_key": bool(c.get("api_key")),
                    "key_masked": mask_key(c.get("api_key")), "available": bool(p.get("available")),
                    "note": str(p.get("note") or ""),
                })
            continue
        if p.get("kind") in ("online", "anon"):
            online_models.append({
                "id": pid, "label": p.get("label") or pid, "kind": p.get("kind"),
                "base_url": p.get("base_url") or "", "model": p.get("model") or "",
                "enabled": bool(p.get("enabled", True)), "available": bool(p.get("available")),
                "has_key": bool(p.get("has_key")), "note": str(p.get("note") or ""),
                "goal": _ONLINE_GOAL.get(pid, ""),
            })
    # 自定义 API 若尚未注册进桥接（例如桥接不可用），仍从 prefs 补齐展示
    seen_c = {c["id"] for c in custom_models}
    for c in prefs_n["custom_apis"]:
        if c["id"] not in seen_c:
            custom_models.append({"id": c["id"], "name": c["name"], "base_url": c["base_url"], "model": c["model"],
                                  "enabled": bool(c["enabled"]), "has_key": bool(c.get("api_key")),
                                  "key_masked": mask_key(c.get("api_key")), "available": False,
                                  "note": "已保存，等待下一次状态同步注册到歌词桥接"})
    out["online_models"] = online_models
    out["custom_apis"] = custom_models

    # ---- LLM 分级方案 ----
    llm_plan = build_llm_plan(prefs_n, bprovs, budget_resolved, out["hardware"], net_online)
    out["llm_plan"] = llm_plan

    # ---- W51：任务级选型路由（任务 × 预算 × 硬件 × 网络/Key）与方案摘要（读 ai_capability_gateway.recommend_llm_route）----
    try:
        import ai_capability_gateway as _gmod
        _has_free = any(c.get("id") == "custom_glm" and c.get("enabled", True) and c.get("api_key")
                        for c in (prefs_n.get("custom_apis") or []))
        _has_paid = any(p.get("id") in PAID_ONLINE and p.get("available") for p in bprovs)
        _routes = {t: _gmod.recommend_llm_route(t, budget=budget_resolved, hw=out["hardware"], online=net_online,
                                                has_free_key=bool(_has_free), has_paid_key=bool(_has_paid),
                                                prefer_local=bool(prefs_n.get("prefer_local")))
                   for t in _gmod.LLM_TASKS}
        out["llm_routing"] = {"scheme_version": _gmod.AI_SCHEME_VERSION, "budget": budget_resolved,
                              "config": _gmod.classify_hw_profile(out["hardware"]),
                              "key_flags": {"has_free_key": bool(_has_free), "has_paid_key": bool(_has_paid)},
                              "routes": _routes}
        out["ai_scheme"] = {"version": _gmod.AI_SCHEME_VERSION, "tasks": list(_gmod.LLM_TASKS),
                            "task_labels": dict(_gmod.LLM_TASK_LABELS), "hw_profiles": dict(_gmod.HW_PROFILE_LABELS),
                            "summary": copy.deepcopy(_gmod.AI_SCHEME_SUMMARY),
                            "matrix_file": "work/ai_scheme/ai_scheme.json"}
    except Exception as _e:
        out["llm_routing"] = {"ok": False, "error": "%s: %s" % (_e.__class__.__name__, str(_e)[:120])}
        out["ai_scheme"] = {"ok": False, "error": "%s: %s" % (_e.__class__.__name__, str(_e)[:120])}


    # ---- ASR 路由 + 用户偏好覆盖 ----
    gw_services = out["gateway"].get("services") or {}
    asr_routing: Dict[str, Any] = {}
    if gw_ok:
        asr0 = gw_status.get("asr_routing") or {}
        asr_routing = {
            "lang": asr0.get("lang"), "budget": asr0.get("budget"), "low_spec": asr0.get("low_spec"),
            "high_ram": asr0.get("high_ram"), "need_timestamps": asr0.get("need_timestamps"),
            "primary": asr0.get("primary"), "primary_name": asr0.get("primary_name"),
            "reason": asr0.get("reason"), "chain_ids": list(asr0.get("chain_ids") or []),
            "auto_primary": asr0.get("primary"), "auto_reason": asr0.get("reason"),
            "prefer": prefs_n["asr_prefer"], "prefer_applied": False, "prefer_note": "",
        }
        pref = prefs_n["asr_prefer"]
        if pref != "auto":
            ids = ASR_PREF_MAP.get(pref) or ()
            chain_ids = list(asr_routing.get("chain_ids") or [])
            hit = next((x for x in ids if x in chain_ids), "")
            if hit:
                chain_ids = [hit] + [x for x in chain_ids if x != hit]
                asr_routing["chain_ids"] = chain_ids
                asr_routing["primary"] = hit
                names = {e.get("id"): e.get("name") for e in (asr0.get("chain") or []) if isinstance(e, dict)}
                asr_routing["primary_name"] = names.get(hit) or hit
                asr_routing["reason"] = "用户偏好「%s」锁定首选（该模型可用且在预算链内）；自动推荐原为 %s" % (pref, asr_routing.get("auto_primary"))
                asr_routing["prefer_applied"] = True
            else:
                asr_routing["prefer_note"] = ("已选择偏好「%s」，但该模型未部署/不在当前预算链内 → 仍按自动路由首选 %s；"
                                              "请先部署模型或在 asr_models 目录确认权重存在" % (pref, asr_routing.get("auto_primary")))
    out["asr_routing"] = asr_routing

    # ---- 资源根目录（ASR 模型扫描）----
    roots = asr_roots or {}
    asr_root = roots.get("asr_models_root") or r"C:\Users\user\Documents\Trae-CN\temp_20261226_01\asr_models"
    prod_asr_root = roots.get("prod_asr_root") or r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music\asr_models"
    out["asr_models"] = build_asr_models(gw_status if gw_ok else None, prefs_n["asr_prefer"], asr_root, prod_asr_root)
    out["asr_roots"] = {"asr_models_root": asr_root, "prod_asr_root": prod_asr_root}

    # ---- 重资源 / 开关状态 ----
    paths_cfg = {}
    if gw_ok:
        try:
            import ai_capability_gateway as gmod
            paths_cfg = (gmod.load_config(path="").get("paths") or {})
        except Exception:
            paths_cfg = {}
    sep_path = str(paths_cfg.get("sep_onnx") or "").replace("{project_root}", roots.get("project_root") or r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music")
    out["heavy"] = {
        "stem_sep_enabled": bool(prefs_n["stem_sep_enabled"]),
        "sep_model_path": sep_path, "sep_model_exists": bool(sep_path and os.path.isfile(sep_path)),
        "benchmark_offer_enabled": bool(prefs_n["benchmark_offer_enabled"]),
    }
    out["llm_assist"] = llm_assist or {"ok": False, "enabled": True, "provider": "", "note": "未能读取 ui_prefs（bm_llm_assist_cfg）"}

    # ---- 部署环境 ----
    out["deploy"] = {
        "llama_exe": LLAMA_EXE, "llama_exe_exists": bool(os.path.isfile(LLAMA_EXE)),
        "models_dir": MODELS_DIR, "models_dir_exists": bool(os.path.isdir(MODELS_DIR)),
        "managed_ports": list(MANAGED_PORTS),
        "services": list(((services or {}).get("services") or {}).values()),
        "services_error": services_error or "",
    }

    # ---- W48：推荐组合 / 接入顺序 / 自动加载控制 / 后台下载（纯函数 + 只读状态）----
    bprov_ids = [str(p.get("id") or "") for p in bprovs]
    online_ready = [str(p.get("id") or "") for p in bprovs
                    if p.get("kind") in ("online", "anon") and p.get("available") and p.get("enabled", True)]
    try:
        rec = recommend_plan(out["hardware"], out["network"], prefs_n, asr_installed=_asr_installed_map(roots),
                             online_ready=online_ready, models_dir=MODELS_DIR, sep_path=sep_path)
    except Exception as e:
        rec = {"ok": False, "error": "%s: %s" % (e.__class__.__name__, str(e)[:120])}
    out["recommend"] = rec
    # ---- W56：AI 档位简化层（4 主档 + 插件；整条 4 档始终返回，超出硬件可达的档位 locked + 具体瓶颈）----
    try:
        out["ai_tier"] = w56_plan(hw=out["hardware"], prefs=prefs_n, probe_ports=True)
    except Exception as _e:
        out["ai_tier"] = {"ok": False, "error": "%s: %s" % (_e.__class__.__name__, str(_e)[:140])}
    saved_order = prefs_n.get("provider_order")
    out["provider_order"] = {
        "saved": saved_order if isinstance(saved_order, list) else None,
        "effective": (_effective_order_from_prefs(prefs_n, known=bprov_ids) if bprov_ids else list(DEFAULT_PROVIDER_ORDER)),
        "default": list(DEFAULT_PROVIDER_ORDER),
        "prefer_local": bool(prefs_n.get("prefer_local")),
        "prefer_local_prev": prefs_n.get("prefer_local_prev"),
        "source": "prefs.provider_order（覆盖桥接 AUTO_ORDER）" if isinstance(saved_order, list) else "桥接 AUTO_ORDER 默认",
    }
    out["control"] = {
        "prefer_local": bool(prefs_n.get("prefer_local")),
        "auto_start_local": bool(prefs_n.get("auto_start_local", True)),
        "auto_unload_min": int(prefs_n.get("auto_unload_min") or 0),
        "onboarded": bool(prefs_n.get("onboarded")),
        "first_run": bool((not bool(prefs_n.get("onboarded"))) if first_run is None else first_run),
        "prefs_file_existed": (True if prefs_file_existed is None else bool(prefs_file_existed)),
        "recommend_applied_at": float(prefs_n.get("recommend_applied_at") or 0.0),
    }
    try:
        out["downloads"] = downloads_status()
    except Exception as e:
        out["downloads"] = {"ok": False, "active": 0, "tasks": [], "error": str(e)[:100]}

    # ---- 场景分级方案 ----
    out["plan"] = {"scenes": build_scenes(gw_services, llm_plan, asr_routing), "basis": {
        "budget": budget_resolved, "budget_requested": out["budget"].get("requested"),
        "vram_free_mb": out["budget"].get("vram_free_mb"), "network_online": net_online,
        "enabled_local": prefs_n["enabled_local_providers"], "enabled_online": prefs_n["enabled_online_providers"],
        "custom_api_count": len(prefs_n["custom_apis"]),
    }}

    # ---- 诚实声明（前端默认折叠为「ⓘ 提示（N）」，不占屏）----
    notices.append("歌词辅助开关（bm_llm_assist_cfg）与歌词工具 / S2 歌词卡是同一份配置；本面板直接复用同一开关（不另存）。")
    notices.append("本地/在线大模型打勾 → 影响歌词桥接（llm_lyric_bridge）的可用性与自动选型；网关 LLM_SELECT 链为分级视图（其本地档位指向 8080/8081 探查项）。")
    notices.append("ASR 新模型（Cohere / FunASR / FireRed / SenseVoice）已部署并纳入网关选型；当前生产字幕链路（asr_worker.py）仍为 faster-whisper，偏好已记录待管线接入。")
    notices.append("按需自动加载（auto_start_local）：歌词找词/控制台对话选中本地模型时，若端口未监听会自动启动白名单 llama-server（18101–18104 / 18201–18205，仅自管登记 PID）；被自动加载且空闲超过 auto_unload_min 分钟会自动释放（不影响手动启动的进程）。")
    out["notices"] = notices
    return out


# ---------------------------------------------------------------------------
# 6. 真实采集 + 对外入口
# ---------------------------------------------------------------------------

def _collect_gateway_status(refresh: bool = False) -> Tuple[Optional[Dict[str, Any]], str]:
    try:
        import ai_capability_gateway as gmod
        gw = gmod.get_gateway()
        return gw.status(refresh=bool(refresh)), ""
    except Exception as e:
        return None, "%s: %s" % (e.__class__.__name__, str(e)[:140])


def _collect_bridge() -> Dict[str, Any]:
    try:
        import llm_lyric_bridge as b
        provs = b.providers_status(probe=False)
        return {"ok": True, "version": getattr(b, "BRIDGE_VERSION", ""),
                "auto_order": list(getattr(b, "AUTO_ORDER", [])), "providers": provs}
    except Exception as e:
        return {"ok": False, "version": "", "auto_order": [], "providers": [], "error": "%s: %s" % (e.__class__.__name__, str(e)[:140])}


def _collect_llm_assist() -> Dict[str, Any]:
    try:
        import portable_pack
        prefs = portable_pack.load_ui_prefs() or {}
        raw = prefs.get("bm_llm_assist_cfg")
        d = json.loads(raw) if isinstance(raw, str) and raw.strip() else {}
        if not isinstance(d, dict):
            d = {}
        en = d.get("enabled", True)
        if isinstance(en, str):
            en = en.strip().lower() not in ("0", "false", "no", "off", "")
        else:
            en = bool(en)
        return {"ok": True, "enabled": en, "provider": str(d.get("provider") or ""), "source": "ui_prefs.bm_llm_assist_cfg"}
    except Exception as e:
        return {"ok": False, "enabled": True, "provider": "", "note": "读取 ui_prefs 失败: %s" % str(e)[:80]}


def _collect_asr_roots(gw_status: Optional[Dict[str, Any]]) -> Dict[str, str]:
    out = {
        "asr_models_root": r"C:\Users\user\Documents\Trae-CN\temp_20261226_01\asr_models",
        "prod_asr_root": r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music\asr_models",
        "project_root": r"C:\Users\user\WorkBuddy\2026-11-28-18-17-19\bili_music",
    }
    try:
        import ai_capability_gateway as gmod
        cfg = gmod.get_gateway().cfg
        out["asr_models_root"] = str(cfg.get("asr_models_root") or out["asr_models_root"])
        out["project_root"] = str(cfg.get("project_root") or out["project_root"])
        out["prod_asr_root"] = os.path.join(out["project_root"], "asr_models")
    except Exception:
        pass
    return out


def w56_local_states() -> Dict[str, Any]:
    """W56：本地模型台账只读快照（供 capability_router_api 复用；不改既有行为、不改面板输出）。

    - 只做文件存在性 / 端口监听 / 已登记自管服务 / 下载任务读取；不启动、不结束、不下载、不写盘；
    - 返回 {ok, models_dir, managed_ports, whitelist, models:{pid:{...}}, services, downloads}。
    """
    try:
        services = (load_services() or {}).get("services") or {}
    except Exception:
        services = {}
    models: Dict[str, Any] = {}
    for e in LOCAL_CATALOG:
        pid = str(e.get("pid") or "")
        if not pid:
            continue
        fn = str(e.get("file") or "")
        path = os.path.join(MODELS_DIR, fn) if fn else ""
        port = int(e.get("port") or 0)
        reg = services.get(pid) if isinstance(services.get(pid), dict) else None
        running = bool(port and _port_open("127.0.0.1", port, timeout=0.3))
        installed = bool(path and os.path.isfile(path))
        managed = bool(e.get("managed"))
        models[pid] = {
            "id": pid, "file": fn, "path": path, "port": port, "managed": managed,
            "installed": installed, "registered": bool(reg), "running": running,
            "deployable": bool(managed and installed and fn and port in MANAGED_PORTS),
            "downloadable": bool(pid in DOWNLOAD_WHITELIST),
            "size_mb": e.get("size_mb"), "alias": e.get("alias"), "role": e.get("role"),
            "bridge": bool(e.get("bridge")),
        }
    try:
        downloads = downloads_status()
    except Exception:
        downloads = {"ok": False, "active": 0, "tasks": []}
    return {
        "ok": True, "version": MODULE_VERSION, "models_dir": MODELS_DIR,
        "managed_ports": list(MANAGED_PORTS), "whitelist": sorted([str(k) for k in DOWNLOAD_WHITELIST.keys()]),
        "models": models, "services": dict(services), "downloads": downloads, "ts": time.time(),
    }


def status(refresh: bool = False) -> Dict[str, Any]:
    """GET /api/ai_ability/status 的实现：聚合真实探测结果（W48 增加推荐/顺序/自动加载/下载字段）。"""
    prefs = load_prefs()
    existed = os.path.isfile(prefs_path())
    _sync_bridge(prefs)
    _apply_to_gateways(prefs)
    try:
        if prefs.get("auto_start_local", True) and int(prefs.get("auto_unload_min") or 0) > 0:
            unload_idle()      # 仅释放「被自动加载 + 已登记 + 空闲超阈值」的自管 llama-server
    except Exception:
        pass
    gw_status, gw_err = _collect_gateway_status(refresh=bool(refresh))
    bridge = _collect_bridge()
    services = load_services()
    notices: List[str] = []
    if gw_err:
        notices.append("网关状态读取失败：%s" % gw_err)
    roots = _collect_asr_roots(gw_status)
    out = build_status_payload(gw_status, bridge, prefs, services=services,
                               llm_assist=_collect_llm_assist(), asr_roots=roots, extra_notices=notices,
                               first_run=(not bool(prefs.get("onboarded"))), prefs_file_existed=existed)
    # W69 S5：附挂四小模型族状态（只读、不启动/不下载；失败不影响既有 status 输出）
    try:
        out["s5"] = s5_state(refresh=False, prefs=prefs)
    except Exception as _e_s5:
        out["s5"] = {"ok": False, "error": "%s: %s" % (_e_s5.__class__.__name__, str(_e_s5)[:120])}
    out["gateway_error"] = gw_err
    return out


def gateway_benchmark_action(action: str) -> Dict[str, Any]:
    """首次使用可选性能评测：只给状态/说明（不在 Web 服务进程里跑重计算/推理）。"""
    act = str(action or "status").strip().lower()
    try:
        import ai_capability_gateway as gmod
        gw = gmod.get_gateway()
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}
    if act == "run":
        # 网关 run_benchmark 需要宿主传入 sample_fn（真实 ASR 推理）；Web 进程不启动推理，返回引导
        try:
            r = gw.run_benchmark(sample_fn=None)
        except Exception as e:
            return {"ok": False, "error": str(e)[:120]}
        return {"ok": False, "skipped": True, "reason": r.get("reason") or "need_sample_fn",
                "hint": r.get("hint") or "", "plan": r.get("plan") or [],
                "note": "性能评测需要真实 ASR 推理样本，不在设置面板/服务进程里自动运行；请在桌面按引导执行。"}
    try:
        return {"ok": True, "benchmark": gw.first_run_benchmark_status()}
    except Exception as e:
        return {"ok": False, "error": str(e)[:120]}



# ===========================================================================
# W69 S5：四小模型族（MiniCPM5-1B / MiniCPM5-2B / MiniCPM4-0.5B / MNN-Pocket-0.3B ＋ Spark-X2.6-1.7B）
#   - 多量化变体（Q4_K_M / Q8_0 / Q4_1）× 三后端（CPU / GPU·核显 Vulkan / MNN 原生）
#   - 自动档位推荐：高端 Spark-1.7B → 默认 MiniCPM5-1B Q4（思考开）→ 极致省资源 MNN-Pocket-0.3B → 备用 2B / 0.5B
#   - 开思考默认开；低预算档（eco / 弱机）实测显著变慢时自动降级非思考（默认档保持开）
#   - 缺模型同意才下载（ModelScope 优先、白名单 sha256 校验）；拒绝 → 写入 s5_declined 并自动降级
#   - 各 AI 界面切模型 + 一键启动：s5_switch / s5_start / s5_stop / s5_consent / s5_apply_recommend / s5_state
#   - 8766 进程内 CUDA 不可见修复：_w69_child_env()（子进程侧剥离禁用变量，不改主进程环境）
# 纯追加实现：只扩展 LOCAL_CATALOG / DOWNLOAD_WHITELIST 与 s5_* 函数；不改既有 W48/W56 函数体（_deploy_cmd 里
# 只多一行 s5 钩子，_do_deploy 的 Popen 只多一个 env= 参数）。
# 数据来源：W67 实测 work/w67_models/bench/results_*.json（29 可评/31 case，G03/I01 无 ASR skipped）；
#           开思考补测见 work/w69/S5/VERIFY.md（bench_reasoning_on.py 可复跑）。
# ===========================================================================
S5_VERSION = "w69-s5-1.0"
S5_DEFAULT_SID = "minicpm5_1b_q4"
S5_REASONING_SLOW_RATIO = 2.0      # 开思考/关思考 单次耗时比 ≥ 该值视为「显著变慢」（只在低预算档降级）
S5_DOWNLOAD_MBPS = 8.0             # 预计下载速度（保守 8MB/s → 弹窗预计耗时 = size_mb / 8）

S5_TIER_LABELS: Dict[str, str] = {
    "high": "高端档 · Spark-X2.6-1.7B Q4（找词最强 24/29）",
    "default": "默认档 · MiniCPM5-1B Q4_K_M（思考开 23/29）",
    "ultra_low": "极致省资源档 · MNN-Pocket-0.3B Q4_1（0.3B / 183MB）",
    "backup": "备用档 · MiniCPM5-2B Q8 / MiniCPM4-0.5B Q8·Q4",
}

#: 档位 → 主选/同档顺序（s5_recommend 用；backup 永远排在最后当兜底）
S5_TIER_LADDER: Dict[str, List[str]] = {
    "high": ["spark_1_7b", "minicpm5_1b_q4"],
    "default": ["minicpm5_1b_q4", "minicpm5_1b_q8"],
    "ultra_low": ["mnnpocket_0_3b_q4_1", "mnnpocket_0_3b_q8"],
    "backup": ["minicpm5_2b_q8", "minicpm4_0_5b_q8", "minicpm4_0_5b_q4"],
}
S5_FALLBACK_TAIL: Tuple[str, ...] = ("minicpm5_2b_q8", "minicpm4_0_5b_q8", "minicpm4_0_5b_q4")

#: 四小模型族全量目录（sid = 面板/偏好用的短 id；pid = llama-server 桥接/托管端口 id）
#:   bench：W67 29-case 找词实测（correct/wrong_version/abstain/format_fail；rate=correct/29；wall=单次 LLM 墙钟）
#:   download：source/url/sha256/bytes（本机文件复算 sha256 与 ModelScope 文件列表一致；详见 VERIFY.md）
S5_MODELS: List[Dict[str, Any]] = [
    {
        "sid": "spark_1_7b", "pid": "local_spark_1_7b", "tier": "high", "family": "Spark-X2.6-1.7B",
        "label": "Spark-X2.6-1.7B Q4_K_M", "params": "1.7B", "quant": "Q4_K_M", "alias": "Spark-X2.6-1.7B",
        "file": "Spark-X2.6-1.7B-Q4_K_M.gguf", "size_mb": 1686.8, "size_bytes": 1768720512, "port": 18205,
        "context": 8192, "vram_need_mb": 2200, "ram_cpu_mb": 3600, "backends": ["cuda", "vulkan", "cpu"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 24, "wrong_version": 1, "abstain": 4, "format_fail": 0, "correct_rate": 0.8276,
                  "f1": 0.8671, "llm_wall_cpu_s": 1.72, "llm_wall_gpu_s": 0.84},
        "download": {"source": "ModelScope", "repo": "XHToken/Spark-X2.6-1.7B-GGUF", "license": "Apache-2.0",
                     "url": "https://modelscope.cn/models/XHToken/Spark-X2.6-1.7B-GGUF/resolve/master/Spark-X2.6-1.7B-Q4_K_M.gguf",
                     "sha256": "7abd9859c10924be3c583945456fa9b25d0569484876105a7b7376f7938fffb7", "bytes": 1768720512},
        "role": "高端档 / 找词最强：找词·校对·长混剪难例首选（29-case 24 正确/1 错版/4 弃答/0 格式失败）；控制台弱（69.6 C）不用于工具调用",
    },
    {
        "sid": "minicpm5_1b_q4", "pid": "local_minicpm5_1b_q4", "tier": "default", "family": "MiniCPM5-1B",
        "label": "MiniCPM5-1B Q4_K_M（默认·思考开）", "params": "1B", "quant": "Q4_K_M", "alias": "MiniCPM5-1B",
        "file": "MiniCPM5-1B-Q4_K_M.gguf", "size_mb": 656.2, "size_bytes": 688065920, "port": 18206,
        "context": 8192, "vram_need_mb": 1700, "ram_cpu_mb": 2600, "backends": ["cuda", "vulkan", "cpu"],
        "reasoning_default": True, "reasoning_budget": 512, "reasoning_slow_ratio": 3.05,
        "bench": {"n": 29, "correct": 23, "wrong_version": 2, "abstain": 4, "format_fail": 0, "correct_rate": 0.7931,
                  "f1": 0.7831, "llm_wall_cpu_s": 0.85, "llm_wall_gpu_s": 0.58},
        "download": {"source": "ModelScope", "repo": "OpenBMB/MiniCPM5-1B-GGUF", "license": "见 ModelScope 模型卡",
                     "url": "https://modelscope.cn/models/OpenBMB/MiniCPM5-1B-GGUF/resolve/master/MiniCPM5-1B-Q4_K_M.gguf",
                     "sha256": "81b64d05a23b17b34c475f42b3e72fbde62d4b92cc34541f7a8031d0752deafa", "bytes": 688065920},
        "role": "默认档（本软件默认模型）：全大模型任务通用（找词/校对/长混剪兜底/控制台轻问答/舞台美术）；思考默认开（budget 512，低预算档显著变慢自动降级非思考）",
    },
    {
        "sid": "mnnpocket_0_3b_q4_1", "pid": "local_mnnpocket_0_3b_q4_1", "tier": "ultra_low", "family": "MNN-Pocket-0.3B",
        "label": "MNN-Pocket-0.3B Instruct Q4_1", "params": "0.3B", "quant": "Q4_1", "alias": "MNN-Pocket-0.3B",
        "file": "MNN-Pocket-0.3B-Instruct-Q4_1.gguf", "size_mb": 183.0, "size_bytes": 191896672, "port": 18210,
        "context": 8192, "vram_need_mb": 800, "ram_cpu_mb": 900, "backends": ["cpu", "vulkan", "cuda", "mnn_native"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 19, "wrong_version": 2, "abstain": 5, "format_fail": 3, "correct_rate": 0.6552,
                  "llm_wall_cpu_s": 0.94, "llm_wall_gpu_s": 0.42},
        "download": {"source": "ModelScope", "repo": "MNN/MNN-Pocket-0.3B-GGUF", "license": "Apache-2.0",
                     "url": "https://modelscope.cn/models/MNN/MNN-Pocket-0.3B-GGUF/resolve/master/MNN-Pocket-0.3B-Instruct-Q4_1.gguf",
                     "sha256": "a281c127e388b16537fd3f5d31ab32d3f87739e6dc514ac1093c80d9eac8d097", "bytes": 191896672},
        "role": "极致省资源档：0.3B / 183MB，低内存弱机/纯 CPU 兜底；有 3 例格式失败 → 宿主逐块校验 + 弃答回退",
    },
    {
        "sid": "mnnpocket_0_3b_q8", "pid": "local_mnnpocket_0_3b_q8", "tier": "ultra_low", "family": "MNN-Pocket-0.3B",
        "label": "MNN-Pocket-0.3B Instruct Q8_0", "params": "0.3B", "quant": "Q8_0", "alias": "MNN-Pocket-0.3B-Q8",
        "file": "MNN-Pocket-0.3B-Instruct-Q8_0.gguf", "size_mb": 368.8, "size_bytes": 386751520, "port": 18211,
        "context": 8192, "vram_need_mb": 1200, "ram_cpu_mb": 1400, "backends": ["cpu", "vulkan", "cuda", "mnn_native"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 20, "wrong_version": 2, "abstain": 4, "format_fail": 3, "correct_rate": 0.6897,
                  "llm_wall_cpu_s": 0.85, "llm_wall_gpu_s": 0.19},
        "download": {"source": "ModelScope", "repo": "MNN/MNN-Pocket-0.3B-GGUF", "license": "Apache-2.0",
                     "url": "https://modelscope.cn/models/MNN/MNN-Pocket-0.3B-GGUF/resolve/master/MNN-Pocket-0.3B-Instruct-Q8_0.gguf",
                     "sha256": "31eb5db92b2e02a80e9e3a9316aa83120cbee98e4f4a22ca19015ba601dbd690", "bytes": 386751520},
        "role": "极致省资源档（精度变体）：Q8 比 Q4_1 多 1 例正确（20/29）；GPU 0.19s/首最快",
    },
    {
        "sid": "minicpm5_2b_q8", "pid": "local_minicpm5_2b_q8", "tier": "backup", "family": "MiniCPM5-2B",
        "label": "MiniCPM5-2B Q8_0（备用）", "params": "2B", "quant": "Q8_0", "alias": "MiniCPM5-2B",
        "file": "MiniCPM5-2B-Q8_0.gguf", "size_mb": 2555.6, "size_bytes": 2679710688, "port": 18202,
        "context": 8192, "vram_need_mb": 3200, "ram_cpu_mb": 4600, "backends": ["cuda", "vulkan", "cpu"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 20, "wrong_version": 5, "abstain": 4, "format_fail": 0, "correct_rate": 0.6897,
                  "llm_wall_cpu_s": 2.97, "llm_wall_gpu_s": 0.45},
        "download": {"source": "手动放置（本机已有；未登记可自动下载的校验源）", "repo": "", "license": "见 ModelScope 模型卡",
                     "url": "", "sha256": "c5415f8989bf88a8288f1b55a3cc371af53c07b0faa220a63bd7a990cfaba078", "bytes": 2679710688},
        "role": "备用档：格式稳定（0 格式失败）但错版偏多（5 例），不如 1B；128K 上下文/长文场景备用",
    },
    {
        "sid": "minicpm4_0_5b_q8", "pid": "local_minicpm4_0_5b_q8", "tier": "backup", "family": "MiniCPM4-0.5B",
        "label": "MiniCPM4-0.5B Q8_0", "params": "0.5B", "quant": "Q8_0", "alias": "MiniCPM4-0.5B",
        "file": "MiniCPM4-0.5B-Q8_0.gguf", "size_mb": 441.4, "size_bytes": 462828992, "port": 18209,
        "context": 8192, "vram_need_mb": 1400, "ram_cpu_mb": 2000, "backends": ["cuda", "vulkan", "cpu"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 18, "wrong_version": 3, "abstain": 4, "format_fail": 4, "correct_rate": 0.6207,
                  "llm_wall_cpu_s": 1.14, "llm_wall_gpu_s": 0.22},
        "download": {"source": "ModelScope", "repo": "Mungert/MiniCPM4-0.5B-GGUF", "license": "Apache-2.0",
                     "url": "https://modelscope.cn/models/Mungert/MiniCPM4-0.5B-GGUF/resolve/master/MiniCPM4-0.5B-q8_0.gguf",
                     "sha256": "2501896738ad13a3eb5d4a6743f3f6ffed080a461cc1a8740856ff74598201f5", "bytes": 462828992},
        "role": "备用档（Q8 变体）：GPU 18/29 最好；有 4 例格式失败 → 仅作低配备选",
    },
    {
        "sid": "minicpm4_0_5b_q4", "pid": "local_minicpm4_0_5b_q4", "tier": "backup", "family": "MiniCPM4-0.5B",
        "label": "MiniCPM4-0.5B Q4_K_M", "params": "0.5B", "quant": "Q4_K_M", "alias": "MiniCPM4-0.5B-Q4",
        "file": "MiniCPM4-0.5B-Q4_K_M.gguf", "size_mb": 263.2, "size_bytes": 276028992, "port": 18208,
        "context": 8192, "vram_need_mb": 900, "ram_cpu_mb": 1400, "backends": ["cuda", "vulkan", "cpu"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 16, "wrong_version": 2, "abstain": 4, "format_fail": 7, "correct_rate": 0.5517,
                  "llm_wall_cpu_s": 0.84, "llm_wall_gpu_s": 0.35},
        "download": {"source": "ModelScope", "repo": "Mungert/MiniCPM4-0.5B-GGUF", "license": "Apache-2.0",
                     "url": "https://modelscope.cn/models/Mungert/MiniCPM4-0.5B-GGUF/resolve/master/MiniCPM4-0.5B-q4_k_m.gguf",
                     "sha256": "66ef85bb806c973c3f24bb014b8bd2be4e41b5c51e2f64782f470589add87e74", "bytes": 276028992},
        "role": "备用档（最小 Q4）：263MB；格式失败偏高（7 例）→ 仅极端省空间可用，默认不选",
    },
    {
        "sid": "minicpm5_1b_q8", "pid": "local_minicpm5_1b_q8", "tier": "backup", "family": "MiniCPM5-1B",
        "label": "MiniCPM5-1B Q8_0", "params": "1B", "quant": "Q8_0", "alias": "MiniCPM5-1B-Q8",
        "file": "MiniCPM5-1B-Q8_0.gguf", "size_mb": 1100.1, "size_bytes": 1153529216, "port": 18207,
        "context": 8192, "vram_need_mb": 2600, "ram_cpu_mb": 3600, "backends": ["cuda", "vulkan", "cpu"],
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 29, "correct": 23, "wrong_version": 2, "abstain": 4, "format_fail": 0, "correct_rate": 0.7931,
                  "f1": 0.7831, "llm_wall_cpu_s": 1.17, "llm_wall_gpu_s": 0.45},
        "download": {"source": "ModelScope", "repo": "OpenBMB/MiniCPM5-1B-GGUF", "license": "见 ModelScope 模型卡",
                     "url": "https://modelscope.cn/models/OpenBMB/MiniCPM5-1B-GGUF/resolve/master/MiniCPM5-1B-Q8_0.gguf",
                     "sha256": "0dc7638539067268774c275a14a6ec9c7e01f7eeb2cff606c8590361fa527e4c", "bytes": 1153529216},
        "role": "默认档高精度变体：与 Q4 同为 23/29 且 GPU 0.45s/首略快，但内存/显存 +~1.0GB；无独显的纯 CPU 机仍推荐 Q4",
    },
    {
        "sid": "mnnpocket_0_3b_native", "pid": "", "tier": "ultra_low", "family": "MNN-Pocket-0.3B（MNN 原生）",
        "label": "MNN-Pocket-0.3B · MNN 原生包（llm.mnn）", "params": "0.3B", "quant": "INT4 W4A16 (MNN)", "alias": "MNN-Pocket-0.3B-MNN",
        "file": "MNN-Pocket-0.3B-MNN/llm.mnn", "size_mb": 166.1, "size_bytes": 174157298, "port": 0,
        "context": 4096, "vram_need_mb": 0, "ram_cpu_mb": 600, "backends": ["mnn_native"], "native": True,
        "reasoning_default": False, "reasoning_budget": 0,
        "bench": {"n": 0, "note": "W67 mnn_probe.out：MNN.llm CPU 加载 0.52s；13 token prompt → prefill 21ms / decode 113ms·27tok；未入 HTTP 网关路由（无 llama-server 端口）"},
        "download": {"source": "ModelScope（MNN/MNN-Pocket-0.3B-MNN 整目录；手动放置）", "repo": "MNN/MNN-Pocket-0.3B-MNN",
                     "license": "Apache-2.0", "url": "", "sha256": "", "bytes": 174157298},
        "role": "MNN 原生后端（MNN.llm / llm.mnn，166MB）：本机已探测可加载推理；不占 llama-server 端口，面板标「原生」，由 MNN 适配器单独启动（见 hint），不进网关 llama-server 路由",
    },
]
_S5_BY_SID: Dict[str, Dict[str, Any]] = {m["sid"]: m for m in S5_MODELS}
_S5_BY_PID: Dict[str, Dict[str, Any]] = {m["pid"]: m for m in S5_MODELS if m.get("pid")}
_W69_GPU_CACHE: Dict[str, Any] = {"at": 0.0, "ok": None}


def _s5_norm_model(v: Any) -> str:
    """归一化模型选择：'' / None → 默认档 S5_DEFAULT_SID；'auto' 保留（按本机配置自动选）；允许直接传 pid。"""
    s = str(v or "").strip()
    if s == "":
        return S5_DEFAULT_SID
    if s == "auto" or s in _S5_BY_SID:
        return s
    m = _S5_BY_PID.get(s)
    return m["sid"] if m else S5_DEFAULT_SID


def _s5_norm_reasoning(v: Any) -> str:
    """思考开关偏好：auto（默认：模型默认开/低预算档显著变慢自动降级）/ on / off。"""
    s = str(v or "").strip().lower()
    if s in ("on", "1", "true", "yes", "开"):
        return "on"
    if s in ("off", "0", "false", "no", "关"):
        return "off"
    return "auto"


def _s5_norm_tier(v: Any) -> str:
    """档位偏好：auto / high / default / ultra_low（用户可在面板强制档位）。"""
    s = str(v or "").strip().lower()
    if s in ("high", "default", "ultra_low"):
        return s
    return "auto"


def _s5_norm_declined(v: Any) -> List[str]:
    """已拒绝下载的 sid 列表（仅保留 S5 已知 sid；去重；最多 16 个）。"""
    if not isinstance(v, (list, tuple)):
        return []
    out: List[str] = []
    for x in v:
        s = str(x or "").strip()
        if s in _S5_BY_SID and s not in out:
            out.append(s)
    return out[:16]


def _w69_nvidia_visible() -> bool:
    """8766 进程视角：nvidia-smi 能否看到 NVIDIA GPU（60s 缓存；只读，不建 CUDA 上下文）。"""
    now = time.time()
    if _W69_GPU_CACHE.get("ok") is not None and (now - float(_W69_GPU_CACHE.get("at") or 0.0)) < 60.0:
        return bool(_W69_GPU_CACHE["ok"])
    ok = False
    try:
        exe = os.path.join(os.environ.get("SystemRoot") or r"C:\Windows", "System32", "nvidia-smi.exe")
        if not os.path.isfile(exe):
            exe = "nvidia-smi"
        r = subprocess.run([exe, "--query-gpu=name", "--format=csv,noheader"], stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL, timeout=3.0,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        ok = bool(r.returncode == 0 and (r.stdout or b"").strip())
    except Exception:
        ok = False
    _W69_GPU_CACHE.update({"at": now, "ok": ok})
    return ok


def _w69_child_env() -> Dict[str, str]:
    """W69 8766 CUDA 可见性修复：为 llama-server 子进程构造干净环境（不动主进程 os.environ）。

    诊断（W64 REPORT §2.3 + 本轮复核）：
      - 8766 本体（app.py）不设置/不清理任何 CUDA 变量（全库仅 ai_packs 的分离器子进程源码/karaoke 子进程 env 写 -1）；
      - 生产 8766 若由受限会话/旧 shell 启动，进程环境可能带 CUDA_VISIBLE_DEVICES=-1/空 或 NVIDIA_VISIBLE_DEVICES=none，
        llama-server 子进程原样继承 → ggml_cuda_init: failed to initialize CUDA: no CUDA-capable device is detected
        → 静默 CPU-only（9B 43.9s/次；普通 shell 同命令 2.86s、GPU 占用 8683MiB）；
      - 同理 torch/ctranslate2 子进程（ASR/分离）也会被继承的禁用值误伤。
    修复：子进程侧剥离上述禁用值；若 nvidia-smi 可见 GPU 且环境未指定，则显式 CUDA_VISIBLE_DEVICES=0。
    """
    env = dict(os.environ)
    for k in ("CUDA_VISIBLE_DEVICES", "NVIDIA_VISIBLE_DEVICES"):
        v = str(env.get(k) or "").strip().lower()
        if v in ("", "-1", "none", "nodevfiles", "void", "no_devices"):
            env.pop(k, None)
    if "CUDA_VISIBLE_DEVICES" not in env and _w69_nvidia_visible():
        env["CUDA_VISIBLE_DEVICES"] = "0"
    return env


def _s5_scan_cuda_log(log_path: Any) -> Dict[str, Any]:
    """读 llama-server 日志尾部判断 CUDA 实际状态（只读）。"""
    try:
        with open(str(log_path or ""), "rb") as f:
            f.seek(0, os.SEEK_END)
            n = f.tell()
            f.seek(max(0, n - 200000))
            txt = f.read().decode("utf-8", "replace")
    except Exception:
        return {"state": "unknown"}
    low = txt.lower()
    if ("no cuda-capable device" in low) or ("failed to initialize cuda" in low) or ("ggml_cuda_init: failed" in low):
        return {"state": "cpu_fallback", "note": "llama-server 日志显示 CUDA 不可用 → 正在 CPU-only 运行（已由 _w69_child_env 剥离禁用变量；若仍失败请查驱动/会话）"}
    if "ggml_cuda" in low or "using device cuda" in low or "cuda devices" in low:
        return {"state": "cuda", "note": "CUDA 已启用"}
    if "vulkan" in low:
        return {"state": "vulkan"}
    return {"state": "unknown"}


def _s5_backend_pref() -> str:
    """部署后端偏好：auto（默认，-ngl 99）/ cpu（-ngl 0）/ vulkan（-ngl 99）/ cuda。环境变量 BM_S5_BACKEND 可覆盖。"""
    b = str(os.environ.get("BM_S5_BACKEND") or "auto").strip().lower()
    return b if b in ("cpu", "vulkan", "cuda") else "auto"


def _s5_llama_exe() -> str:
    """S5 模型使用的 llama-server 可执行文件：CPU/Vulkan 后端可用环境变量覆盖，缺省沿用 LLAMA_EXE。"""
    b = _s5_backend_pref()
    if b == "cpu":
        return os.environ.get("BM_LLAMA_SERVER_CPU_EXE") or LLAMA_EXE
    if b == "vulkan":
        return os.environ.get("BM_LLAMA_SERVER_VULKAN_EXE") or LLAMA_EXE
    return LLAMA_EXE


def _s5_catalog_entries() -> List[Dict[str, Any]]:
    """由 S5_MODELS 生成 LOCAL_CATALOG 条目（仅非原生、有 managed 端口的模型）。"""
    out: List[Dict[str, Any]] = []
    for m in S5_MODELS:
        if m.get("native") or not m.get("pid") or not m.get("port"):
            continue
        args = ["-m", "{file}", "--alias", str(m["alias"]), "--host", "127.0.0.1", "--port", str(int(m["port"])),
                "-c", str(int(m.get("context") or 8192)), "-ngl", "99", "-t", "6", "-fa", "on", "--jinja",
                "--reasoning", ("on" if m.get("reasoning_default") else "off"), "--reasoning-budget",
                str(int(m.get("reasoning_budget") or 0))]
        out.append({
            "pid": m["pid"], "bridge": True, "s5": True, "s5_sid": m["sid"], "file": m["file"], "alias": m["alias"],
            "port": int(m["port"]), "managed": True, "size_mb": m["size_mb"],
            "role": "W69 S5 " + str(m.get("role") or ""),
            "bench": ("29-case %d 正确/%d 错版/%d 弃答/%d 格式失败（%.1f%%）· 单次 LLM %.2fs(CPU)/%.2fs(GPU)" % (
                m["bench"]["correct"], m["bench"]["wrong_version"], m["bench"]["abstain"], m["bench"]["format_fail"],
                100.0 * m["bench"]["correct_rate"], m["bench"].get("llm_wall_cpu_s") or 0.0, m["bench"].get("llm_wall_gpu_s") or 0.0)),
            "args": args, "vram_need_mb": int(m.get("vram_need_mb") or 0),
        })
    return out


def _s5_download_whitelist() -> Dict[str, Dict[str, Any]]:
    """S5 模型下载白名单（ModelScope resolve 直链 + 本机复算 sha256/字节数；已有条目不覆盖）。"""
    out: Dict[str, Dict[str, Any]] = {}
    for m in S5_MODELS:
        d = m.get("download") or {}
        if not m.get("pid") or not d.get("url") or not d.get("sha256") or not d.get("bytes"):
            continue
        out[m["pid"]] = {
            "file": m["file"], "repo": d.get("repo") or "", "license": d.get("license") or "",
            "url": d["url"], "bytes": int(d["bytes"]), "sha256": d["sha256"],
            "verified": "2026-12-27 本机文件复算 sha256 与 ModelScope 文件列表一致（W69 S5）；URL 为 ModelScope resolve 直链",
        }
    return out


def _s5_hw_norm(hw: Any) -> Dict[str, Any]:
    """统一成 w56_hardware 形状（ram/vram/cpu/gpu 子字典）；非该形状 → 实时探测。"""
    if isinstance(hw, dict) and isinstance(hw.get("ram"), dict) and ("total_gb" in hw["ram"]):
        return hw
    return s5_hw(False)


def s5_hw(refresh: bool = False) -> Dict[str, Any]:
    """本机硬件（复用 w56_hardware：内存/显存/CPU/核显；异常返回 {}）。"""
    try:
        h = w56_hardware(refresh=bool(refresh))
        if isinstance(h, dict) and h.get("ok"):
            return h
    except Exception:
        pass
    return {}


def s5_model_installed(m: Dict[str, Any]) -> bool:
    """模型文件是否已就位（GGUF 精确字节数校验；MNN 原生包看 llm.mnn）。"""
    try:
        if m.get("native"):
            return os.path.isfile(os.path.join(MODELS_DIR, "MNN-Pocket-0.3B-MNN", "llm.mnn"))
        p = os.path.join(MODELS_DIR, str(m.get("file") or ""))
        if not os.path.isfile(p):
            return False
        want = int(m.get("size_bytes") or 0)
        return (not want) or os.path.getsize(p) == want
    except Exception:
        return False


def s5_running(m: Dict[str, Any]) -> bool:
    port = int(m.get("port") or 0)
    return bool(port and _port_open("127.0.0.1", port, 0.25))


def _s5_is_low_budget(h: Any, budget: str = "auto") -> bool:
    """低预算档 / 弱机：预算 eco，或内存 <8GB，或纯 CPU 且内存 <12GB，或核数 <2。"""
    h = h if isinstance(h, dict) else {}
    ram = h.get("ram") if isinstance(h.get("ram"), dict) else {}
    vram = h.get("vram") if isinstance(h.get("vram"), dict) else {}
    cpu = h.get("cpu") if isinstance(h.get("cpu"), dict) else {}
    ram_total = float(ram.get("total_gb") or 0.0)
    vram_total = float(vram.get("total_gb") or 0.0)
    cores = int(cpu.get("cores") or 0)
    b = str(budget or "auto").lower()
    if b == "eco":
        return True
    if ram_total and ram_total < 8.0:
        return True
    if vram_total <= 0.0 and ram_total and ram_total < 12.0:
        return True
    if cores and cores < 2:
        return True
    return False


def _s5_effective_reasoning(sid: str, prefs: Optional[Dict[str, Any]] = None,
                            hw: Any = None) -> Dict[str, Any]:
    """思考开关生效判定：强制 on/off > 模型默认；默认开且「低预算档 + 实测显著变慢」才自动降级非思考。"""
    pr = prefs if isinstance(prefs, dict) else load_prefs()
    m = _S5_BY_SID.get(sid) or {}
    want = _s5_norm_reasoning(pr.get("s5_reasoning"))
    base_on = bool(m.get("reasoning_default"))
    budget = str(pr.get("budget_override") or "auto")
    h = _s5_hw_norm(hw) if (hw is None or isinstance(hw, dict)) else _s5_hw_norm(None)
    ratio = float(m.get("reasoning_slow_ratio") or 0.0)
    if want == "on":
        return {"on": True, "mode": "forced_on", "why": "用户强制开思考", "budget": int(m.get("reasoning_budget") or 512)}
    if want == "off":
        return {"on": False, "mode": "forced_off", "why": "用户强制关思考", "budget": 0}
    if not base_on:
        return {"on": False, "mode": "model_default_off", "why": "该模型默认不带思考", "budget": 0}
    if _s5_is_low_budget(h, budget) and ratio >= S5_REASONING_SLOW_RATIO:
        return {"on": False, "mode": "auto_downgraded", "budget": 0,
                "why": "低预算档 + 实测开思考显著变慢（单次耗时 ×%.1f ≥ ×%.1f）→ 自动降级非思考" % (ratio, S5_REASONING_SLOW_RATIO)}
    return {"on": True, "mode": "default_on", "budget": int(m.get("reasoning_budget") or 512),
            "why": "默认档保持开思考（reasoning-budget=%d）" % int(m.get("reasoning_budget") or 512)}


def _s5_args_for_deploy(entry: Dict[str, Any], args: List[str]) -> List[str]:
    """部署前按偏好改写 S5 模型参数：--reasoning / --reasoning-budget / -ngl（幂等；非 S5 条目原样返回）。"""
    m = _S5_BY_SID.get(str(entry.get("s5_sid") or ""))
    if not m:
        return args
    out = list(args)
    eff = _s5_effective_reasoning(m["sid"], load_prefs())
    be = _s5_backend_pref()

    def _set(flag: str, val: str) -> None:
        if flag in out:
            i = out.index(flag)
            if i + 1 < len(out):
                out[i + 1] = val
            else:
                out.append(val)
        else:
            out.extend([flag, val])

    if "--jinja" not in out:
        out.append("--jinja")
    _set("--reasoning", "on" if eff.get("on") else "off")
    _set("--reasoning-budget", str(int(eff.get("budget") or 0)))
    if be == "cpu":
        _set("-ngl", "0")
    elif be in ("vulkan", "cuda"):
        _set("-ngl", "99")
    return out


def _s5_start_hint(m: Dict[str, Any]) -> str:
    """给 UI 的可复制启动命令（与 _deploy_cmd 同参数）。"""
    try:
        entry = _catalog_by_pid(m["pid"]) or {}
        cmd, _mp = _deploy_cmd(entry)
        return " ".join(('"%s"' % a if (" " in a and not a.startswith('"')) else a) for a in cmd)
    except Exception:
        return ""


def _s5_native_hint() -> str:
    return ("MNN 原生包：D:\\AI\\models_small\\MNN-Pocket-0.3B-MNN\\config.json + MNN 3.6.2 wheel；"
            "本机探测入口：python -X utf8 <w67_models>\\mnn_probe.py cpu|vulkan|opencl（读 tools/mnn_wheel + tools/pylibs）")


def s5_recommend(hw: Any = None, prefs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按本机 内存/显存/CPU/核显/已装模型 自动分档（只读、纯计算，不启动/不下载任何东西）。

    档位：high（独显≥6GB 且内存≥16GB → Spark-1.7B）/ default（常规 → MiniCPM5-1B Q4 思考开）/
          ultra_low（内存<8GB 或核<2 → MNN-Pocket-0.3B Q4_1）；备用：MiniCPM5-2B Q8、MiniCPM4-0.5B Q8/Q4。
    """
    pr = prefs if isinstance(prefs, dict) else load_prefs()
    h = _s5_hw_norm(hw)
    ram = h.get("ram") if isinstance(h.get("ram"), dict) else {}
    vram = h.get("vram") if isinstance(h.get("vram"), dict) else {}
    cpu = h.get("cpu") if isinstance(h.get("cpu"), dict) else {}
    ram_total = float(ram.get("total_gb") or 0.0)
    ram_avail = float(ram.get("avail_gb") or ram_total or 0.0)
    vram_total = float(vram.get("total_gb") or 0.0)
    vram_free = float(vram.get("free_gb") or vram_total or 0.0)
    cores = int(cpu.get("cores") or 0)
    has_gpu = bool(vram_total > 0)
    forced = _s5_norm_tier(pr.get("s5_tier"))
    why: List[str] = []
    if forced in ("high", "default", "ultra_low"):
        tier = forced
        why.append("用户手选档位 %s" % forced)
    elif has_gpu and vram_total >= 6.0 and ram_total >= 16.0:
        tier = "high"
        why.append("独显 %.1fGB（空闲 %.1fGB）+ 内存 %.1fGB → 高端档 Spark-1.7B" % (vram_total, vram_free, ram_total))
    elif (ram_total and ram_total < 8.0) or (cores and cores < 2):
        tier = "ultra_low"
        why.append("内存 %.1fGB / 逻辑核 %d → 极致省资源档 MNN-Pocket-0.3B" % (ram_total, cores))
    else:
        tier = "default"
        why.append("内存 %.1fGB · 显存 %.1fGB · %d 核 → 默认档 MiniCPM5-1B Q4（思考开）" % (ram_total, vram_total, cores))
    ladder: List[str] = list(S5_TIER_LADDER.get(tier) or [])
    for x in ["minicpm5_1b_q4", "mnnpocket_0_3b_q4_1"] + list(S5_FALLBACK_TAIL):
        if x not in ladder:
            ladder.append(x)
    primary = ladder[0]
    installed_chain = [s for s in ladder
                       if (not (_S5_BY_SID.get(s) or {}).get("native")) and s5_model_installed(_S5_BY_SID[s])]
    pref = _s5_norm_model(pr.get("s5_model"))
    current = primary if pref == "auto" else pref
    cur_m = _S5_BY_SID.get(current) or {}
    uninstalled = [s for s in ladder if not s5_model_installed(_S5_BY_SID[s])][:8]
    return {
        "tier": tier, "tier_label": S5_TIER_LABELS.get(tier, tier), "primary": primary,
        "primary_label": (_S5_BY_SID.get(primary) or {}).get("label") or primary,
        "chain": ladder, "installed_chain": installed_chain, "pref_model": pref, "current": current,
        "current_label": cur_m.get("label") or current, "why": why, "backup": list(S5_TIER_LADDER["backup"]),
        "uninstalled": uninstalled,
        "hw": {"ram_total_gb": ram_total, "ram_avail_gb": ram_avail, "vram_total_gb": vram_total,
               "vram_free_gb": vram_free, "cores": cores, "has_gpu": has_gpu},
    }


def s5_download_offer(hw: Any = None, prefs: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """缺模型清单（弹窗内容：模型 / 大小 / 来源 / 预计耗时）。needs_consent=True 时前端才弹窗。"""
    pr = prefs if isinstance(prefs, dict) else load_prefs()
    rec = s5_recommend(hw, pr)
    declined = [x for x in (pr.get("s5_declined") or []) if isinstance(x, str)]
    seen: List[str] = []
    models: List[Dict[str, Any]] = []
    for sid in list(rec.get("chain") or []) + list(rec.get("backup") or []):
        if sid in seen:
            continue
        seen.append(sid)
        m = _S5_BY_SID.get(sid) or {}
        if not m or s5_model_installed(m) or sid in declined:
            continue
        d = m.get("download") or {}
        models.append({
            "sid": sid, "label": m["label"], "file": m["file"], "size_mb": m["size_mb"],
            "size_text": ("%.1f GB" % (float(m["size_mb"]) / 1024.0)) if float(m["size_mb"]) >= 1024 else ("%d MB" % int(round(float(m["size_mb"])))),
            "source": d.get("source") or "手动放置", "repo": d.get("repo") or "", "url": d.get("url") or "",
            "eta_s": int(round(float(m["size_mb"]) / S5_DOWNLOAD_MBPS)), "auto_download": bool(d.get("url") and d.get("sha256") and d.get("bytes")),
            "native": bool(m.get("native")), "tier": m.get("tier"),
        })
    return {"needs_consent": bool(models), "speed_mbps": S5_DOWNLOAD_MBPS, "source_priority": ["ModelScope", "手动放置"],
            "models": models, "declined": declined[:16], "recommended": {"tier": rec["tier"], "primary": rec["primary"]}}


def s5_state(refresh: bool = False, prefs: Optional[Dict[str, Any]] = None, hw: Any = None) -> Dict[str, Any]:
    """S5 总状态（GET /api/ai_ability/s5_state 及 status().s5）：只读，不启动/不下载。"""
    pr = prefs if isinstance(prefs, dict) else load_prefs()
    h = _s5_hw_norm(hw) if isinstance(hw, dict) else s5_hw(bool(refresh))
    rec = s5_recommend(h, pr)
    models: List[Dict[str, Any]] = []
    for m in S5_MODELS:
        models.append({
            "sid": m["sid"], "pid": m.get("pid") or "", "label": m["label"], "family": m["family"],
            "params": m.get("params"), "quant": m.get("quant"), "size_mb": m["size_mb"], "tier": m.get("tier"),
            "native": bool(m.get("native")), "backends": list(m.get("backends") or []),
            "reasoning_default": bool(m.get("reasoning_default")), "reasoning_budget": int(m.get("reasoning_budget") or 0),
            "installed": s5_model_installed(m), "running": bool(not m.get("native") and s5_running(m)),
            "bench": dict(m.get("bench") or {}), "role": m.get("role") or "",
            "source": (m.get("download") or {}).get("source") or "", "url": (m.get("download") or {}).get("url") or "",
            "eta_s": int(round(float(m["size_mb"]) / S5_DOWNLOAD_MBPS)),
            "current": bool(m["sid"] == rec.get("current")),
        })
    eff = _s5_effective_reasoning(rec["current"], pr, h)
    return {
        "ok": True, "version": S5_VERSION, "ts": time.time(), "default_sid": S5_DEFAULT_SID,
        "current": rec["current"], "current_label": rec.get("current_label"), "pref_model": rec["pref_model"],
        "pref_reasoning": _s5_norm_reasoning(pr.get("s5_reasoning")),
        "tier": rec["tier"], "tier_label": rec["tier_label"], "recommended": rec, "reasoning": eff,
        "models": models, "download_offer": s5_download_offer(h, pr),
        "hardware": {"ram_total_gb": rec["hw"]["ram_total_gb"], "ram_avail_gb": rec["hw"]["ram_avail_gb"],
                     "vram_total_gb": rec["hw"]["vram_total_gb"], "vram_free_gb": rec["hw"]["vram_free_gb"],
                     "cpu_cores": rec["hw"]["cores"], "gpu": (h.get("gpu") or {}).get("name") or "",
                     "backend": (h.get("gpu") or {}).get("backend") or ("cpu" if not rec["hw"]["has_gpu"] else "")},
        "notes": [
            "默认档 MiniCPM5-1B Q4 思考开（低预算档 eco/弱机显著变慢自动降级非思考；默认档保持开）",
            "缺模型时由首页弹窗列出 模型/大小/来源/预计耗时，用户同意才后台下载（ModelScope 优先、sha256 校验）；拒绝 → 记入 s5_declined 并自动降级到已装模型",
            "一键启动走白名单托管端口 18205–18211（复用 _do_deploy）；MNN 原生包不占 llama-server 端口，仅提示",
            "child env：_w69_child_env 为 llama-server 剥离 CUDA_VISIBLE_DEVICES=-1/NVIDIA_VISIBLE_DEVICES=none 等禁用值（8766 CUDA 可见性修复）",
        ],
    }


def s5_switch(model: Any, reasoning: Any = None) -> Dict[str, Any]:
    """切模型（写入 s5_model / s5_reasoning；已装则把该模型前置到 provider_order；未装则返回下载提示，不自动下载）。"""
    s = _s5_norm_model(model)
    m = _S5_BY_SID.get(s)
    if not m:
        return {"ok": False, "error": "未知模型 sid: %r" % (model,)}
    prefs = load_prefs()
    patch: Dict[str, Any] = {"s5_model": s}
    if reasoning is not None:
        patch["s5_reasoning"] = _s5_norm_reasoning(reasoning)
    cur = prefs.get("provider_order") if isinstance(prefs.get("provider_order"), list) else list(DEFAULT_PROVIDER_ORDER)
    pid = str(m.get("pid") or "")
    if pid and not m.get("native"):
        patch["provider_order"] = ([pid] + [x for x in cur if x != pid])[:32]
    newp = save_prefs(merge_prefs(prefs, patch))
    _sync_bridge(newp)
    out: Dict[str, Any] = {"ok": True, "action": "switch", "s5_model": s, "reasoning": _s5_effective_reasoning(s, newp)}
    if not s5_model_installed(m):
        d = m.get("download") or {}
        out["model_missing"] = True
        out["download_offer"] = {"sid": s, "label": m["label"], "size_mb": m["size_mb"], "source": d.get("source") or "手动放置",
                                 "url": d.get("url") or "", "eta_s": int(round(float(m["size_mb"]) / S5_DOWNLOAD_MBPS))}
    elif not m.get("native"):
        out["running"] = s5_running(m)
        out["start_hint"] = _s5_start_hint(m)
        out["can_start"] = bool(out["running"] is False)
    out["s5"] = s5_state(prefs=newp)
    return out


def s5_start(sid: Any, reasoning: Any = None) -> Dict[str, Any]:
    """一键启动（白名单托管端口，复用 _do_deploy；缺文件 → 返回 model_missing，不自动下载）。"""
    s = _s5_norm_model(sid)
    m = _S5_BY_SID.get(s)
    if not m:
        return {"ok": False, "reason": "unknown_model", "id": sid}
    if reasoning is not None:
        try:
            save_prefs(merge_prefs(load_prefs(), {"s5_reasoning": _s5_norm_reasoning(reasoning)}))
        except Exception:
            pass
    if m.get("native"):
        return {"ok": False, "action": "start", "sid": s, "native": True, "manual_required": True,
                "reason": "mnn_native_not_llama", "hint": _s5_native_hint(),
                "note": "MNN 原生后端（MNN.llm / llm.mnn）不经 llama-server，不占托管端口；请按 hint 用 MNN 适配器加载"}
    if not s5_model_installed(m):
        return {"ok": False, "action": "start", "sid": s, "reason": "model_missing", "download_offer": True,
                "note": "模型文件缺失，需先经同意弹窗下载（或手动放置）：%s" % os.path.join(MODELS_DIR, m["file"])}
    entry = _catalog_by_pid(m["pid"]) or {}
    res = _do_deploy(m["pid"], entry, {"start_hint": _s5_start_hint(m)})
    out: Dict[str, Any] = dict(res)
    out["sid"] = s
    out["action"] = "start"
    if res.get("ok"):
        out["cuda"] = _s5_scan_cuda_log(res.get("log"))
        out["reasoning"] = _s5_effective_reasoning(s)
    return out


def s5_stop(sid: Any) -> Dict[str, Any]:
    """停止 S5 模型（只停本模块自管且登记过的 llama-server，复用 _do_undeploy）。"""
    s = _s5_norm_model(sid)
    m = _S5_BY_SID.get(s)
    if not m:
        return {"ok": False, "reason": "unknown_model", "id": sid}
    if m.get("native"):
        return {"ok": False, "action": "stop", "sid": s, "reason": "mnn_native_not_managed", "note": "MNN 原生进程不由面板管理"}
    entry = _catalog_by_pid(m["pid"]) or {}
    res = _do_undeploy(m["pid"], entry, {})
    out: Dict[str, Any] = dict(res)
    out["sid"] = s
    out["action"] = "stop"
    return out


def s5_consent(sid: Any = None, accept: Any = True) -> Dict[str, Any]:
    """下载同意弹窗的后端：同意 → 后台下载（白名单 + sha256）；拒绝 → 记 s5_declined + 自动降级到已装模型。"""
    accept = bool(accept)
    prefs = load_prefs()
    declined = [x for x in (prefs.get("s5_declined") or []) if isinstance(x, str)]
    sid_s = str(sid or "").strip()
    if sid_s and sid_s not in ("all", "*"):
        targets = [_s5_norm_model(sid_s)]
    else:
        targets = [x["sid"] for x in (s5_download_offer(prefs=prefs).get("models") or [])]
    results: List[Dict[str, Any]] = []
    for s in targets:
        m = _S5_BY_SID.get(s)
        if not m:
            results.append({"sid": s, "ok": False, "reason": "unknown_model"})
            continue
        if accept:
            if s in declined:
                declined.remove(s)
            if m.get("native"):
                results.append({"sid": s, "ok": False, "manual_required": True, "reason": "native_manual", "hint": _s5_native_hint()})
                continue
            r = start_download(m["pid"])
            results.append({"sid": s, "ok": bool(r.get("ok")), "result": r})
        else:
            if s not in declined:
                declined.append(s)
            results.append({"sid": s, "ok": True, "declined": True})
    patch: Dict[str, Any] = {"s5_declined": declined[:16], "s5_consent_at": time.time()}
    degraded_to = ""
    if not accept:
        for cand in list(S5_TIER_LADDER.get("default") or []) + ["minicpm5_1b_q8"] + list(S5_FALLBACK_TAIL) + list(S5_TIER_LADDER.get("ultra_low") or []):
            mm = _S5_BY_SID.get(cand) or {}
            if mm and not mm.get("native") and s5_model_installed(mm):
                patch["s5_model"] = cand
                degraded_to = cand
                break
    newp = save_prefs(merge_prefs(prefs, patch))
    _sync_bridge(newp)
    return {"ok": True, "action": "consent", "accept": accept, "targets": targets, "results": results,
            "degraded_to": degraded_to or None, "s5": s5_state(prefs=newp)}


def s5_apply_recommend(hw: Any = None) -> Dict[str, Any]:
    """一键应用自动档位推荐：写 s5_model / s5_tier / s5_reasoning=auto，并把推荐模型前置到 provider_order。"""
    prefs = load_prefs()
    rec = s5_recommend(hw, prefs)
    chosen = rec.get("primary") if rec.get("pref_model") == "auto" else rec.get("pref_model")
    patch: Dict[str, Any] = {"s5_model": chosen, "s5_tier": (rec["tier"] if rec["tier"] in ("high", "default", "ultra_low") else "auto"),
                             "s5_reasoning": "auto"}
    pid = str((_S5_BY_SID.get(chosen) or {}).get("pid") or "")
    cur = prefs.get("provider_order") if isinstance(prefs.get("provider_order"), list) else list(DEFAULT_PROVIDER_ORDER)
    if pid:
        patch["provider_order"] = ([pid] + [x for x in cur if x != pid])[:32]
    newp = save_prefs(merge_prefs(prefs, patch))
    _sync_bridge(newp)
    return {"ok": True, "action": "apply_recommend", "applied": {"s5_model": newp.get("s5_model"), "s5_tier": newp.get("s5_tier"),
            "s5_reasoning": newp.get("s5_reasoning"), "provider_order": newp.get("provider_order")}, "s5": s5_state(prefs=newp)}


def s5_action(body: Any) -> Dict[str, Any]:
    """POST /api/ai_ability/s5_action：{action: state|switch|start|stop|consent|apply_recommend|set_tier, id?, reasoning?, accept?, tier?}。"""
    if not isinstance(body, dict):
        return {"ok": False, "error": "请求体必须为 JSON 对象"}
    act = str(body.get("action") or "state").strip().lower()
    mid = body.get("id") or body.get("sid") or body.get("model")
    try:
        if act in ("state", "status"):
            return s5_state(refresh=bool(body.get("refresh")))
        if act == "switch":
            return s5_switch(mid, body.get("reasoning"))
        if act == "start":
            return s5_start(mid, body.get("reasoning"))
        if act == "stop":
            return s5_stop(mid)
        if act == "consent":
            return s5_consent(mid, accept=bool(body.get("accept", True)))
        if act in ("apply_recommend", "apply"):
            return s5_apply_recommend()
        if act == "set_tier":
            t = _s5_norm_tier(body.get("tier"))
            newp = save_prefs(merge_prefs(load_prefs(), {"s5_tier": t}))
            _sync_bridge(newp)
            return {"ok": True, "action": "set_tier", "s5_tier": t, "s5": s5_state(prefs=newp)}
        return {"ok": False, "error": "未知 action: %r（可选 state/switch/start/stop/consent/apply_recommend/set_tier）" % (act,)}
    except Exception as e:
        return {"ok": False, "error": "%s: %s" % (type(e).__name__, str(e)[:160])}


# ---- 注册到既有目录/白名单（幂等：已含同 pid 则跳过；不覆盖既有条目）----
try:
    for _s5e in _s5_catalog_entries():
        _s5ex = _catalog_by_pid(_s5e["pid"])
        if _s5ex is None:
            LOCAL_CATALOG.append(_s5e)
        elif not _s5ex.get("s5_sid"):
            # 既有条目（如 W56 插件 local_spark_1_7b @18205）：不覆盖其参数/文件，只打 S5 标记让其走 s5 参数改写与推荐
            _s5ex["s5"] = True
            _s5ex["s5_sid"] = _s5e["s5_sid"]
            _s5ex["s5_shared_with"] = "既有目录条目（W56 插件位）；S5 只追加标记"
except Exception:
    pass
try:
    for _s5pid, _s5wl in _s5_download_whitelist().items():
        DOWNLOAD_WHITELIST.setdefault(_s5pid, _s5wl)
except Exception:
    pass


# ---------------------------------------------------------------------------
# 7. CLI（只读诊断；python -X utf8 ai_ability_api.py status|prefs）
# ---------------------------------------------------------------------------

def _main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    cmd = (args[0] if args else "status").lower()
    if cmd == "status":
        out = status(refresh=("--refresh" in args))
        print(json.dumps(out, ensure_ascii=False, indent=1)[:200000])
        return 0
    if cmd == "prefs":
        print(json.dumps({"ok": True, "prefs": public_prefs(load_prefs()), "path": prefs_path()}, ensure_ascii=False, indent=1))
        return 0
    print("用法: python -X utf8 ai_ability_api.py [status [--refresh] | prefs]")
    return 2


if __name__ == "__main__":
    sys.exit(_main())
