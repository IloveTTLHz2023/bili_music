# -*- coding: utf-8 -*-
"""llm_lyric_bridge.py —— 大模型歌词找词/选句/填词桥接（W39）。

定位
----
把已验证的「本地/在线大模型 + 多源候选原词 + 原文溯源幻觉校验 + 读音对齐」工作流
（Skill: lyric-llm-web-align 的 run_workflow.process_item）封装成生产可调用的只读桥接：

- 只读取：本机 ASR 缓存（lyrics._asr_cached_lines）、模型配置文件（只读解析 Key，不外泄）；
- 只产出：内存中的预览结果（lines 时间轴 + 所选候选 + 幻觉护栏统计），**不写 lyrics/ 缓存、
  不改 library.json / ui_prefs.json / player.html**；
- 候选抓取缓存只写系统临时目录（BM_LLM_CAND_CACHE_DIR 可覆盖），绝不落生产目录。

模型供给（多款本地 + 在线，按顺序自动挑选可用者）
--------------------------------------------------
- local_qwen35_9b  : 本地 llama-server 18104，Qwen3.5-9B（W43 实测 6/6 wrong=0，默认首选）
- local_qwen35_4b  : 本地 llama-server 18102，Qwen3.5-4B（W42 实测 4/6 wrong=2，次选本地）
- local_qwen3_4b   : 本地 llama-server 18101，Qwen3-4B-Instruct-2507（3/6 旧基线，降级位）
- local_qwen25_1_5b: 本地 llama-server 18101，Qwen2.5-1.5B-Instruct（同一端口换权重，兜底）
- local_qwen4_35b  : 本地 Qwen4 网关 127.0.0.1:8091（D:\\AI\\ctl\\ai_ctl.py start 后可用）
- online_deepseek  : DeepSeek 官方 API（deepseek-flash），Key 从环境变量或 WorkBuddy models.json 只读获取
- online_ling      : Ling-3.3-flash API，同上
- online_pollinations_anon : Pollinations 旧文本端点（免 Key 匿名公共接口，仅作最后兜底，可能限流/排队）

公开函数
--------
- providers_status(probe=False) -> [{id, kind, base_url, model, available, note, ...}]（不含任何 Key）
- resolve_provider(preferred=None) -> profile id（auto 时按可用性挑选）
- run_for_item(item, asr_lines=None, provider=None, ...) -> dict（预览；永不写业务缓存）
"""
from __future__ import annotations

import json
import os
import re
import socket
import sys
import tempfile
import threading
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import paths as _paths
    _MOD_DIR = _paths.project_root()
except Exception:
    _MOD_DIR = os.path.dirname(os.path.abspath(__file__))
_MODELS_JSON = os.environ.get("BM_LLM_MODELS_JSON") or os.path.join(
    os.path.expanduser("~"), ".workbuddy", "models.json")
_SKILL_DIR = os.environ.get("BM_LLM_SKILL_DIR") or os.path.join(
    os.path.expanduser("~"), ".trae-cn", "skills", "lyric-llm-web-align")
_SKILL_SCRIPTS = os.path.join(_SKILL_DIR, "scripts")

BRIDGE_VERSION = "w51.0"

# 顺序即 auto 回退优先级：先本地高质量（零成本/隐私好），再在线，最后免 Key 匿名兜底
PROFILES: Dict[str, Dict[str, Any]] = {
    "local_qwen35_9b": {
        "kind": "local", "base_url": "http://127.0.0.1:18104/v1", "model": "local",
        "local_port": 18104, "label": "本地 Qwen3.5-9B（6/6 首选）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\Qwen3.5-9B-Q4_K_M.gguf --alias Qwen3.5-9B --host 127.0.0.1 --port 18104 -c 16384 -ngl 99 -t 6 -fa on --jinja --cache-type-k q8_0 --cache-type-v q8_0 --reasoning off',
    },
    "local_qwen35_4b": {
        "kind": "local", "base_url": "http://127.0.0.1:18102/v1", "model": "local",
        "local_port": 18102, "label": "本地 Qwen3.5-4B（次选 4/6）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\Qwen3.5-4B-Q4_K_M.gguf --alias Qwen3.5-4B --host 127.0.0.1 --port 18102 -c 16384 -ngl 99 -t 6 -fa on --jinja --reasoning off --cache-type-k q8_0 --cache-type-v q8_0',
    },
    "local_qwen35_2b": {
        "kind": "local", "base_url": "http://127.0.0.1:18103/v1", "model": "local",
        "local_port": 18103, "label": "本地 Qwen3.5-2B（W45 实测 21/4/4/0，正确率接近在线、0.32s/首）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\Qwen3.5-2B-Q4_K_M.gguf --alias Qwen3.5-2B --host 127.0.0.1 --port 18103 -c 16384 -ngl 99 -t 6 -fa on --jinja --reasoning off --cache-type-k q8_0 --cache-type-v q8_0',
    },
    "local_qwen3_4b": {
        "kind": "local", "base_url": "http://127.0.0.1:18101/v1", "model": "local",
        "local_port": 18101, "label": "本地 Qwen3-4B-Instruct-2507",
        "start_hint": r'D:\AI\llama12974\llama-server.exe --model D:\AI\models_small\Qwen3-4B-Instruct-2507-Q4_K_M.gguf --host 127.0.0.1 --port 18101 -c 16384 -ngl 99 -t 6 -fa on --parallel 1',
    },
    "local_qwen25_1_5b": {
        "kind": "local", "base_url": "http://127.0.0.1:18101/v1", "model": "local",
        "local_port": 18101, "label": "本地 Qwen2.5-1.5B-Instruct（轻量/CPU 友好）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe --model D:\AI\models_small\Qwen2.5-1.5B-Instruct-Q4_K_M.gguf --host 127.0.0.1 --port 18101 -c 16384 -ngl 0 -t 6 -fa on --parallel 1',
    },
    # W51：最低限度本地模型（508MB）——仅控制台/轻任务/弱机离线兜底可选，不用于歌词找词（29-case 17 正确/8 错版）
    "local_qwen35_0_8b": {
        "kind": "local", "base_url": "http://127.0.0.1:18201/v1", "model": "local",
        "local_port": 18201, "label": "本地 Qwen3.5-0.8B（最低限度/控制台只读类兜底；不用于找词）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\Qwen3.5-0.8B-Q4_K_M.gguf --alias Qwen3.5-0.8B --host 127.0.0.1 --port 18201 -c 8192 -ngl 99 -t 6 -fa on --jinja',
    },
    # W56：插件模型（不进 AUTO_ORDER、不进 providers_status 自动顺序；仅显式指定或能力路由选到插件时可用）
    "local_spark_1_7b": {
        "kind": "local", "base_url": "http://127.0.0.1:18205/v1", "model": "local",
        "local_port": 18205, "label": "本地 Spark-X2.6-1.7B（W56 插件 lyric_rerank：找词/候选重排特化）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\Spark-X2.6-1.7B-Q4_K_M.gguf --alias Spark-X2.6-1.7B --host 127.0.0.1 --port 18205 -c 8192 -ngl 99 -t 6 -fa on --jinja',
    },
    "ext_gemma4_e2b": {
        "kind": "local", "base_url": "http://127.0.0.1:18204/v1", "model": "local",
        "local_port": 18204, "label": "本地 gemma-4-E2B（W56 插件 multimodal：多模态可选；面板可白名单部署 18204）",
        "start_hint": r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\gemma-4-E2B-it-Q4_K_M.gguf --alias gemma-4-E2B --host 127.0.0.1 --port 18204 -c 8192 -ngl 99 -t 6 -fa on --jinja',
    },
    "local_qwen4_35b": {
        "kind": "local", "base_url": "http://127.0.0.1:8091/v1", "model": "local",
        "local_port": 8091, "label": "本地 Qwen4-35B-A3B（8091 网关）",
        "key_model_id": "qwen4-local-35b", "key_env": ("QWEN4_API_KEY", "LLM_API_KEY"),
        "start_hint": r'python D:\AI\ctl\ai_ctl.py start',
    },
    "online_deepseek": {
        "kind": "online", "base_url": "https://api.deepseek.com", "model": "deepseek-flash",
        "label": "DeepSeek deepseek-flash（在线）",
        "key_model_id": "deepseek-flash", "key_env": ("DEEPSEEK_API_KEY", "BM_LLM_API_KEY"),
    },
    "online_ling": {
        "kind": "online", "base_url": "https://api.ant-ling.com/v1", "model": "Ling-3.3-flash",
        "label": "Ling-3.3-flash（在线）",
        "key_model_id": "Ling-3.3-flash", "key_env": ("LING_API_KEY", "BM_LLM_API_KEY"),
    },
    "online_pollinations_anon": {
        "kind": "anon", "base_url": "https://text.pollinations.ai/openai", "model": "openai-fast",
        "label": "Pollinations 匿名文本（免 Key 兜底，公共接口可能限流）",
    },
}
AUTO_ORDER: Tuple[str, ...] = (
    "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_2b", "online_deepseek", "online_ling",
    "local_qwen3_4b", "local_qwen25_1_5b", "local_qwen4_35b", "online_pollinations_anon",
    # W51：local_qwen35_0_8b 排在最末（在恒可用的匿名兜底之后 → auto 永不落到它）；仅显式指定/控制台轻任务用，不进找词优先
    "local_qwen35_0_8b",
)

# ---- W69 S5：四小模型族（默认 MiniCPM5-1B Q4）接入歌词桥接；PROFILES / SKILL_PROFILES / AUTO_ORDER 在 SKILL_PROFILES 定义后统一追加 ----
S5_BRIDGE_ENABLED = True

# ===== W44：按模型分配的歌词任务 Skill Profile =====
# 同一条优化工作流（候选预筛 top-K → 紧凑 prompt → 索引式摘句 → 原文溯源护栏 → 读音对齐）,
# 不同大模型在「候选数、行数预算、输出 token 上限、超时/重试、弃答策略、是否网页找词」上分别调参：
#   - 强模型（9B / 35B-A3B / 在线 DeepSeek/Ling）：少候选(3~4)+索引区间输出+严格单候选护栏，
#     正常 1 次调用、completion ~30-60 token；证据不足直接弃答（abstain）不硬编。
#   - 中模型（Qwen3.5-4B / Qwen3-4B）：候选 4 个、不确定自动展开 max_k、重试 1 次短提醒。
#   - 小/CPU 模型（Qwen2.5-1.5B）：候选与行数收紧、max_tokens 192、不重试、超时 60s、宁可弃答。
#   - 免 Key 匿名兜底（Pollinations）：最小 prompt（2 候选/14 句 ASR）、不网页抓取、短超时、不重试。
_SKILL_BASE: Dict[str, Any] = {
    "engine": "opt",            # opt=W44 优化工作流；legacy=旧整句复制流程
    "top_k": 3, "max_k": 5, "max_lines_per_cand": 64, "asr_max_items": 28,
    "mode": "ranges", "fallback_mode": "abstain", "retries": 1,
    "threshold": 0.85, "temperature": 0.0, "timeout_sec": 120.0, "max_tokens_cap": 512,
    "json_mode": False, "max_candidates": 8, "enable_web_search": True, "cache_response": True,
}
SKILL_PROFILES: Dict[str, Dict[str, Any]] = {
    "local_qwen35_9b": {
        "note": "强模型：3 候选 + 索引区间摘句，弃答优先、省 token",
        "top_k": 3, "max_k": 5, "asr_max_items": 28, "max_tokens_cap": 512, "timeout_sec": 120.0, "retries": 1,
    },
    "local_qwen35_4b": {
        "note": "中模型：4 候选 + 不确定展开，重试 1 次",
        "top_k": 4, "max_k": 5, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 120.0, "retries": 1,
    },
    "local_qwen35_2b": {
        "note": "W45 小模型实测（29-case 21/4/4/0，0.32s/首）：3 候选 + 索引摘句、短超时",
        "top_k": 3, "max_k": 5, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 30.0, "retries": 1,
    },
    "local_qwen3_4b": {
        "note": "旧 4B 基线：候选略放宽，索引摘句仍可用",
        "top_k": 4, "max_k": 6, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 120.0, "retries": 1,
    },
    "local_qwen25_1_5b": {
        "note": "CPU 轻量：小 prompt + 不重试 + 宁可弃答",
        "top_k": 3, "max_k": 4, "max_lines_per_cand": 48, "asr_max_items": 16,
        "max_tokens_cap": 192, "timeout_sec": 60.0, "retries": 0,
    },
    "local_qwen35_0_8b": {
        "note": "W51 最低限度/实验：仅控制台轻任务或弱机离线兜底用（找词禁用：8/29 错版）；小 prompt + 不重试 + 宁可弃答",
        "top_k": 3, "max_k": 4, "max_lines_per_cand": 48, "asr_max_items": 16,
        "max_tokens_cap": 192, "timeout_sec": 30.0, "retries": 0,
    },
    "local_spark_1_7b": {
        "note": "W64 实测找词最强 1B 档（29-case 24 正确/1 错版/4 弃答/0 逃逸，F1 0.8671，0.35s/首，显存Δ≈2.6GB，纯 CPU≈1.6s/首）：3 候选 + 索引摘句 + 弃答优先",
        "top_k": 3, "max_k": 5, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 30.0, "retries": 1,
    },
    "local_qwen4_35b": {
        "note": "本地大 MoE：3 候选 + 索引摘句",
        "top_k": 3, "max_k": 5, "asr_max_items": 28, "max_tokens_cap": 512, "timeout_sec": 180.0, "retries": 1,
    },
    "online_deepseek": {
        "note": "在线强模型：4 候选 + 索引摘句，短超时",
        "top_k": 4, "max_k": 5, "asr_max_items": 28, "max_tokens_cap": 512, "timeout_sec": 45.0, "retries": 1,
    },
    "online_ling": {
        "note": "在线强模型：4 候选 + 索引摘句，短超时",
        "top_k": 4, "max_k": 5, "asr_max_items": 28, "max_tokens_cap": 512, "timeout_sec": 45.0, "retries": 1,
    },
    "online_pollinations_anon": {
        "note": "免 Key 匿名兜底：最小 prompt，不抓网页，短超时，不重试",
        "top_k": 2, "max_k": 3, "max_lines_per_cand": 48, "asr_max_items": 14,
        "max_tokens_cap": 192, "timeout_sec": 50.0, "retries": 0, "enable_web_search": False,
    },
}


# ---- W69 S5：四小模型族接入歌词桥接（PROFILES / SKILL_PROFILES 追加；端口与 ai_ability_api.S5_MODELS 对齐）----
# 默认：local_minicpm5_1b_q4（MiniCPM5-1B Q4_K_M，思考开，29-case 23/2/4/0）→ AUTO_ORDER 首位；
# 备用：MiniCPM5-1B Q8 / MiniCPM5-2B Q8 / MiniCPM4-0.5B Q8·Q4 / MNN-Pocket-0.3B Q4_1·Q8；Spark-1.7B 保留插件位（18205）。
_S5_BRIDGE_HINT = (r'D:\AI\llama12974\llama-server.exe -m D:\AI\models_small\{file} --alias {alias} '
                   r'--host 127.0.0.1 --port {port} -c 8192 -ngl 99 -t 6 -fa on --jinja '
                   r'--reasoning {rs} --reasoning-budget {rb}')
_S5_BRIDGE_DEFS: Tuple[Tuple[str, int, str, str, str, str, int, Dict[str, Any]], ...] = (
    ("local_minicpm5_1b_q4", 18206, "本地 MiniCPM5-1B Q4_K_M（W69 S5 默认档·思考开；29-case 23/2/4/0）",
     "MiniCPM5-1B", "MiniCPM5-1B-Q4_K_M.gguf", "on", 512,
     {"note": "S5 默认档（思考开）：3 候选 + 索引摘句 + 弃答优先；0 格式失败（关思考实测 23/29，0.19s/首）",
      "top_k": 3, "max_k": 5, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 30.0, "retries": 1,
      "prompt_variant": "small"}),
    ("local_minicpm5_1b_q8", 18207, "本地 MiniCPM5-1B Q8_0（默认档高精度变体；29-case 23/2/4/0）",
     "MiniCPM5-1B-Q8", "MiniCPM5-1B-Q8_0.gguf", "off", 0,
     {"note": "S5 默认档高精度变体（Q8）：同 23/29，GPU 0.45s/首；内存/显存 +~1.0GB",
      "top_k": 3, "max_k": 5, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 30.0, "retries": 1}),
    ("local_minicpm5_2b_q8", 18202, "本地 MiniCPM5-2B Q8_0（S5 备用档；29-case 20/5/4/0）",
     "MiniCPM5-2B", "MiniCPM5-2B-Q8_0.gguf", "off", 0,
     {"note": "S5 备用档：0 格式失败但错版偏多（5 例）；3 候选 + 索引摘句、较长超时",
      "top_k": 3, "max_k": 5, "asr_max_items": 24, "max_tokens_cap": 384, "timeout_sec": 60.0, "retries": 1}),
    ("local_minicpm4_0_5b_q8", 18209, "本地 MiniCPM4-0.5B Q8_0（S5 备用档；29-case 18/3/4/4）",
     "MiniCPM4-0.5B", "MiniCPM4-0.5B-Q8_0.gguf", "off", 0,
     {"note": "S5 备用档（0.5B）：4 例格式失败 → 小 prompt + 不重试 + 宁可弃答",
      "top_k": 3, "max_k": 4, "max_lines_per_cand": 48, "asr_max_items": 16, "max_tokens_cap": 384,
      "timeout_sec": 45.0, "retries": 1}),
    ("local_minicpm4_0_5b_q4", 18208, "本地 MiniCPM4-0.5B Q4_K_M（S5 备用档·省空间；29-case 16/2/4/7）",
     "MiniCPM4-0.5B-Q4", "MiniCPM4-0.5B-Q4_K_M.gguf", "off", 0,
     {"note": "S5 备用档（最小 Q4 263MB）：7 例格式失败 → 仅极端省空间；小 prompt + 不重试",
      "top_k": 3, "max_k": 4, "max_lines_per_cand": 48, "asr_max_items": 16, "max_tokens_cap": 384,
      "timeout_sec": 45.0, "retries": 0}),
    ("local_mnnpocket_0_3b_q4_1", 18210, "本地 MNN-Pocket-0.3B Instruct Q4_1（S5 极致省资源档；29-case 19/2/5/3）",
     "MNN-Pocket-0.3B", "MNN-Pocket-0.3B-Instruct-Q4_1.gguf", "off", 0,
     {"note": "S5 极致省资源档（0.3B / 183MB）：3 例格式失败 → 2 候选 + 最小 prompt + 宁可弃答",
      "top_k": 2, "max_k": 3, "max_lines_per_cand": 48, "asr_max_items": 14, "max_tokens_cap": 384,
      "timeout_sec": 45.0, "retries": 1}),
    ("local_mnnpocket_0_3b_q8", 18211, "本地 MNN-Pocket-0.3B Instruct Q8_0（极致省资源档·高精度；29-case 20/2/4/3）",
     "MNN-Pocket-0.3B-Q8", "MNN-Pocket-0.3B-Instruct-Q8_0.gguf", "off", 0,
     {"note": "S5 极致省资源档 Q8（369MB）：GPU 0.19s/首最快；3 例格式失败 → 2 候选 + 宁可弃答",
      "top_k": 2, "max_k": 3, "max_lines_per_cand": 48, "asr_max_items": 14, "max_tokens_cap": 384,
      "timeout_sec": 45.0, "retries": 1}),
)
for _s5_pid, _s5_port, _s5_label, _s5_alias, _s5_file, _s5_rs, _s5_rb, _s5_skill in _S5_BRIDGE_DEFS:
    PROFILES[_s5_pid] = {
        "kind": "local", "base_url": "http://127.0.0.1:%d/v1" % _s5_port, "model": "local",
        "local_port": _s5_port, "label": _s5_label, "s5": True,
        "start_hint": _S5_BRIDGE_HINT.format(file=_s5_file, alias=_s5_alias, port=_s5_port, rs=_s5_rs, rb=_s5_rb),
    }
    SKILL_PROFILES[_s5_pid] = dict(_s5_skill)
# 默认模型 MiniCPM5-1B Q4 前置到 AUTO_ORDER 首位（未安装/未启用时 _profile_status 自动判不可用 → 顺延旧顺序）
AUTO_ORDER = ("local_minicpm5_1b_q4",) + tuple(x for x in AUTO_ORDER if x != "local_minicpm5_1b_q4")
# 注：思考开关默认开（服务端 --reasoning on --reasoning-budget 512）；请求侧 Skill llm_fill_align 对本地 URL 默认
# enable_thinking=false（结构化找词实测开思考 0–41% 不如关思考 79%，见 S5/VERIFY.md），故结构化任务不会产出思考 token。


def skill_profile(pid: str, overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """返回某 provider 的歌词任务 skill 配置（默认参数 + 模型档 + 调用方覆盖）。"""
    prof = dict(_SKILL_BASE)
    prof.update(SKILL_PROFILES.get(str(pid or "")) or {})
    if isinstance(overrides, dict):
        for k, v in overrides.items():
            if v is not None:
                prof[k] = v
    return prof


# ===== W51：AI 选型方案（任务 × 档位 → 桥接 provider 顺序）=====
# 与 ai_capability_gateway.LLM_SCHEME 保持一致（online_glm_free ↔ custom_glm；rule_select/stage-rules ↔ 桥接无对应，回退旧逻辑）。
# 仅作选型/报告/路由映射；AUTO_ORDER 仍是找词默认顺序（local_qwen35_0_8b 在最末，不进找词优先）。
TASK_ROLES: Dict[str, Dict[str, List[str]]] = {
    "console": {
        "eco": ["local_qwen35_2b", "local_qwen35_0_8b", "online_pollinations_anon"],
        "balanced": ["local_qwen35_2b", "online_deepseek", "online_ling",
                     "local_qwen35_0_8b", "online_pollinations_anon"],
        "quality": ["online_deepseek", "online_ling", "local_qwen35_2b",
                    "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_0_8b", "online_pollinations_anon"],
    },
    "lyric_select": {
        "eco": ["local_spark_1_7b", "local_qwen35_2b", "online_pollinations_anon"],
        "balanced": ["local_spark_1_7b", "local_qwen35_2b", "online_deepseek", "online_ling", "local_qwen35_9b",
                     "local_qwen35_4b", "online_pollinations_anon"],
        "quality": ["local_spark_1_7b", "local_qwen35_9b", "online_deepseek", "local_qwen35_4b", "local_qwen35_2b",
                    "online_ling", "online_pollinations_anon"],
    },
    "longmix_lyric": {
        "eco": ["local_qwen35_2b", "online_pollinations_anon"],
        "balanced": ["local_qwen35_9b", "online_deepseek", "local_qwen35_4b", "local_qwen35_2b",
                     "online_ling", "online_pollinations_anon"],
        "quality": ["online_deepseek", "local_qwen35_9b", "local_qwen35_4b", "local_qwen35_2b",
                    "online_ling", "online_pollinations_anon"],
    },
    "stage_art": {
        "eco": ["local_qwen35_2b"],
        "balanced": ["local_qwen35_2b"],
        "quality": ["local_qwen35_2b", "online_deepseek"],
    },
}

# ---- W69 S5：把四小模型族并入 TASK_ROLES（找词/长混剪：默认 MiniCPM5-1B Q4 首位；控制台：1B 末位兜底）----
_S5_ROLE_TAIL: Tuple[str, ...] = ("local_minicpm5_2b_q8", "local_minicpm5_1b_q8",
                                  "local_mnnpocket_0_3b_q4_1", "local_minicpm4_0_5b_q8")
for _t_role, _t_tiers in TASK_ROLES.items():
    for _b_role, _b_lst in _t_tiers.items():
        if not isinstance(_b_lst, list):
            continue
        for _s5_r in _S5_ROLE_TAIL:
            if _s5_r not in _b_lst:
                _b_lst.append(_s5_r)
        if _t_role in ("lyric_select", "longmix_lyric"):
            if "local_minicpm5_1b_q4" in _b_lst:
                _b_lst.remove("local_minicpm5_1b_q4")
            _b_lst.insert(0, "local_minicpm5_1b_q4")
            if _t_role == "lyric_select" and "local_spark_1_7b" in _b_lst and _b_lst.index("local_spark_1_7b") > 1:
                _b_lst.remove("local_spark_1_7b")
                _b_lst.insert(1, "local_spark_1_7b")
        elif "local_minicpm5_1b_q4" not in _b_lst:
            _b_lst.append("local_minicpm5_1b_q4")

#: 不进找词自动顺序的 provider（仅实验 / 控制台轻任务用）
EXPERIMENTAL_PROVIDERS: Tuple[str, ...] = ("local_qwen35_0_8b",)


def scheme() -> Dict[str, Any]:
    """W51：桥接视角的 AI 选型方案映射（只读；给报告/网关/前端读取，不改任何运行状态）。"""
    return {
        "bridge_version": BRIDGE_VERSION,
        "scheme_version": "2026-12-26",
        "auto_order": list(AUTO_ORDER),
        "lyric_auto": [p for p in AUTO_ORDER if p not in EXPERIMENTAL_PROVIDERS],
        "experimental": list(EXPERIMENTAL_PROVIDERS),
        "roles": {t: {b: list(v) for b, v in d.items()} for t, d in TASK_ROLES.items()},
        "profiles": {pid: {"label": (p or {}).get("label") or pid, "kind": (p or {}).get("kind"),
                           "local_port": (p or {}).get("local_port"), "base_url": (p or {}).get("base_url"),
                           "model": (p or {}).get("model"), "skill": (SKILL_PROFILES.get(pid) or {}).get("note") or ""}
                     for pid, p in PROFILES.items()},
        "notes": [
            "AUTO_ORDER 仍是歌词找词默认顺序；local_qwen35_0_8b 排在 online_pollinations_anon 之后，仅显式指定/控制台轻任务用（不用于找词）",
            "找词最强 1B 档 local_spark_1_7b（W64 29-case 24 正确/1 错版/4 弃答，F1 0.8671，0.35s/首，1.65GB）已排入 lyric_select 各预算档首位；需显式指定 provider 或启用 lyric_rerank 插件（18205 服务在线）",
            "custom_*（含用户自配的 custom_glm）仍由 ai_ability_api._sync_bridge 追加在 AUTO_ORDER 末尾：可显式选用，但 GLM 已从免费推荐清单移除、不再进 TASK_ROLES 默认推荐",
            "console 任务路由由宿主/网关决定；TASK_ROLES.console 为建议顺序（本地 2B 默认；online_deepseek=最强付费）",
        ],
    }


_LLM_LOCK = threading.Lock()
_SKILL_LOADED: Dict[str, Any] = {}


def _models_entries() -> List[Dict[str, Any]]:
    try:
        if os.path.isfile(_MODELS_JSON):
            with open(_MODELS_JSON, "r", encoding="utf-8") as f:
                arr = json.load(f)
            if isinstance(arr, list):
                return [x for x in arr if isinstance(x, dict)]
    except Exception:
        pass
    return []


def _resolve_key(profile: Dict[str, Any]) -> Tuple[str, str]:
    """返回 (api_key, key_source)；只读，绝不打印/回传明文。"""
    for n in profile.get("key_env") or ():
        v = str(os.environ.get(n) or "").strip()
        if v:
            return v, "env:%s" % n
    mid = str(profile.get("key_model_id") or "").strip()
    if mid:
        for m in _models_entries():
            if str(m.get("id") or "") == mid:
                v = str(m.get("apiKey") or "").strip()
                if v:
                    return v, "models.json:%s" % mid
    return "", "none"


def _port_open(host: str, port: int, timeout: float = 0.35) -> bool:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((host, int(port))) == 0
    finally:
        try:
            s.close()
        except Exception:
            pass


_AB_PREFS_CACHE: Dict[str, Any] = {"path": "", "mtime": -1.0, "prefs": {}, "at": 0.0}


def ability_prefs_path() -> str:
    """「AI 能力」面板配置文件（ai_ability_prefs.json；BM_AI_ABILITY_PREFS 可覆盖）：与 ai_ability_api 共用。"""
    return os.environ.get("BM_AI_ABILITY_PREFS") or os.path.join(_MOD_DIR, "ai_ability_prefs.json")


def ability_prefs() -> Dict[str, Any]:
    """只读加载 AI 能力面板偏好（按 mtime + 5s 缓存；缺失/坏文件返回 {}，绝不抛异常）。"""
    p = ability_prefs_path()
    try:
        st = os.stat(p)
    except Exception:
        _AB_PREFS_CACHE.update({"path": p, "mtime": -1.0, "prefs": {}, "at": time.time()})
        return {}
    now = time.time()
    if (_AB_PREFS_CACHE.get("path") == p and _AB_PREFS_CACHE.get("mtime") == st.st_mtime
            and (now - float(_AB_PREFS_CACHE.get("at") or 0.0)) < 5.0):
        return _AB_PREFS_CACHE.get("prefs") or {}
    prefs: Dict[str, Any] = {}
    try:
        with open(p, "r", encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            prefs = d
    except Exception:
        prefs = {}
    _AB_PREFS_CACHE.update({"path": p, "mtime": st.st_mtime, "prefs": prefs, "at": now})
    return prefs


def ability_allowed(pid: str) -> bool:
    """「AI 能力」面板打勾接入判定：未配置/对应列表缺失 → 允许；在列表中才允许接入。

    - 本地模型看 enabled_local_providers；内置在线/匿名模型看 enabled_online_providers；
    - 自定义 API（custom_*）看 custom_apis[].enabled。
    """
    pid = str(pid or "")
    prefs = ability_prefs()
    if not prefs:
        return True
    prof = PROFILES.get(pid) or {}
    kind = prof.get("kind")
    if kind == "local":
        lst = prefs.get("enabled_local_providers")
    else:
        customs = prefs.get("custom_apis")
        if isinstance(customs, list) and pid.startswith("custom_"):
            for c in customs:
                if isinstance(c, dict) and str(c.get("id") or "") == pid:
                    return bool(c.get("enabled", True))
            return True
        lst = prefs.get("enabled_online_providers")
    if lst is None or not isinstance(lst, (list, tuple)):
        return True
    return pid in [str(x) for x in lst]


def effective_order() -> List[str]:
    """W48：生效的 provider 选型顺序 = prefs.provider_order（若配置；仅保留已注册 id）+ AUTO_ORDER 补齐。

    - 未打勾/被屏蔽的仍由 ability_allowed() 在 _profile_status 里判 available=False → resolve_provider 自动跳过；
    - 自定义 API（custom_*）始终在 AUTO_ORDER 末尾，不在 provider_order 里也会补齐到后面。
    """
    try:
        import model_auto_tier as _mat  # noqa: WPS433
        _mat.ensure_registered()
    except Exception:
        pass
    prefs = ability_prefs()
    base = list(AUTO_ORDER)
    po = prefs.get("provider_order") if isinstance(prefs, dict) else None
    if not isinstance(po, (list, tuple)):
        return base
    out: List[str] = []
    for x in po:
        s = str(x or "").strip()
        if s in PROFILES and s not in out:
            out.append(s)
    for x in base:
        if x not in out:
            out.append(x)
    return out


def _autostart_local(pid: str) -> bool:
    """W48 按需自动加载：本地 provider 端口未监听时调用 ai_ability_api.ensure_local_llm_loaded（白名单自管端口；失败静默回落下一个）。

    只读列举（如 AI 控制台的 providers 列表 → assistant_api.providers_payload 里的 resolve_provider(None)）不应触发加载：
    调用栈里出现 providers_payload 时直接跳过（不启动进程）。
    """
    try:
        if not ability_allowed(pid):
            return False
        f = sys._getframe(1)
        for _ in range(12):
            if f is None:
                break
            if f.f_code.co_name in ("providers_payload",):
                return False
            f = f.f_back
        import ai_ability_api as _ab
        r = _ab.ensure_local_llm_loaded(prefer_id=pid, allow_fallback=False)
        return bool(isinstance(r, dict) and r.get("ok"))
    except Exception:
        return False


def _notify_local_use(pid: str) -> None:
    """W48：刷新本地模型「最近使用时间」（供空闲自动释放；仅更新已登记自管记录，不启动/不结束任何进程）。"""
    try:
        if (PROFILES.get(pid) or {}).get("kind") == "local":
            import ai_ability_api as _ab
            _ab.touch_local(pid)
    except Exception:
        pass


def _profile_status(pid: str, probe: bool = False) -> Dict[str, Any]:
    p = PROFILES.get(pid)
    if not isinstance(p, dict):
        return {"id": pid, "available": False, "note": "unknown_profile"}
    sk = skill_profile(pid)
    out: Dict[str, Any] = {
        "id": pid, "label": p.get("label") or pid, "kind": p.get("kind"),
        "base_url": p.get("base_url"), "model": p.get("model"),
        "available": False, "note": "",
        "skill": {"engine": sk.get("engine"), "top_k": sk.get("top_k"), "max_k": sk.get("max_k"),
                  "max_tokens_cap": sk.get("max_tokens_cap"), "timeout_sec": sk.get("timeout_sec"),
                  "retries": sk.get("retries"), "fallback_mode": sk.get("fallback_mode"),
                  "note": sk.get("note") or ""},
    }
    try:
        if p.get("kind") == "local":
            port = int(p.get("local_port") or 0)
            up = bool(port and _port_open("127.0.0.1", port))
            out["available"] = bool(up)
            if port == 18101 and not up:
                out["note"] = "本地 llama-server 未启动（127.0.0.1:18101 未监听）"
            elif not up:
                out["note"] = "本地网关未启动（127.0.0.1:%d 未监听）" % port
                # W63：给出更具体的不可用原因（llama-server.exe / 模型文件缺失），供面板「一键本地模型」如实提示
                try:
                    import ai_ability_api as _ab_p
                    _ent = _ab_p._catalog_by_pid(pid) or {}
                    if not os.path.isfile(str(_ab_p.LLAMA_EXE)):
                        out["note"] = "未找到 llama-server.exe（%s）" % _ab_p.LLAMA_EXE
                    elif _ent.get("file") and not os.path.isfile(os.path.join(str(_ab_p.MODELS_DIR), str(_ent.get("file")))):
                        out["note"] = "模型文件缺失：%s" % os.path.join(str(_ab_p.MODELS_DIR), str(_ent.get("file")))
                except Exception:
                    pass
            else:
                out["note"] = "本地服务在线"
            out["start_hint"] = p.get("start_hint") or ""
            out["local_port"] = port
        elif p.get("kind") == "anon":
            # 免 Key 公共匿名接口：无可用性探测，始终作为最后兜底；失败由 run_for_item 返回错误
            out["available"] = True
            out["note"] = "免 Key 匿名公共接口（可能限流/排队/无隐私保证）"
        else:
            key, src = _resolve_key(p)
            out["has_key"] = bool(key)
            out["available"] = bool(key)
            out["note"] = "已配置 Key（%s）" % src if key else "未配置 Key"
            if probe and key:
                try:
                    import urllib.request
                    req = urllib.request.Request(
                        str(p.get("base_url") or "").rstrip("/") + "/models",
                        headers={"Authorization": "Bearer " + key})
                    with urllib.request.urlopen(req, timeout=6) as r:
                        out["available"] = (r.status == 200)
                        out["note"] = "在线 API 可达（HTTP %s）" % r.status
                except Exception as e:
                    out["available"] = False
                    out["note"] = "在线 API 探测失败: %s" % str(e)[:80]
    except Exception as e:
        out["note"] = "探测异常: %s" % str(e)[:80]
    try:
        _ab_ok = ability_allowed(pid)
        out["enabled"] = bool(_ab_ok)
        if not _ab_ok:
            out["available"] = False
            out["note"] = "已在「AI 能力」面板停用（未打勾接入）"
    except Exception:
        out["enabled"] = True
    return out


def providers_status(probe: bool = False) -> List[Dict[str, Any]]:
    """列出全部模型供给的可用状态（绝不返回 Key 明文）。"""
    return [_profile_status(pid, probe=probe) for pid in effective_order()]


def resolve_provider(preferred: Optional[str] = None) -> str:
    """选定 provider：显式 > 环境变量 BM_LLM_PROVIDER > auto（W48：按 effective_order 取第一个可用的；本地未监听时按需自动加载）。"""
    want = str(preferred or os.environ.get("BM_LLM_PROVIDER") or "").strip()
    if want and want not in ("auto", "default"):
        if want in PROFILES:
            # W63：用户显式指定本地模型但服务未启动时，按白名单按需启动一次（限 8s；不伪造成功，失败由 run_for_item 如实返回不可用原因）
            try:
                if (PROFILES.get(want) or {}).get("kind") == "local":
                    st_w = _profile_status(want)
                    if not st_w.get("available") and ability_allowed(want):
                        import ai_ability_api as _ab_w
                        _ab_w.ensure_local_llm_loaded(prefer_id=want, wait_s=8.0, allow_fallback=False)
            except Exception:
                pass
            _notify_local_use(want)
            return want
        raise ValueError("未知 LLM provider: %r（可选: %s）" % (want, ", ".join(AUTO_ORDER)))
    for pid in effective_order():
        st = _profile_status(pid)
        if not st.get("available") and (PROFILES.get(pid) or {}).get("kind") == "local":
            _autostart_local(pid)
            st = _profile_status(pid)
        if st.get("available"):
            _notify_local_use(pid)
            return pid
    return "online_deepseek"


def _ensure_skill_modules() -> Dict[str, Any]:
    """延迟导入 Skill 脚本（run_workflow / llm_fill_align）。"""
    if _SKILL_LOADED.get("rw") is not None:
        return _SKILL_LOADED
    if not os.path.isdir(_SKILL_SCRIPTS):
        raise RuntimeError("缺少 lyrics LLM Skill 脚本目录: %s" % _SKILL_SCRIPTS)
    if _SKILL_SCRIPTS not in sys.path:
        sys.path.insert(0, _SKILL_SCRIPTS)
    import run_workflow as rw  # type: ignore
    import llm_fill_align as llm  # type: ignore
    _SKILL_LOADED["rw"] = rw
    _SKILL_LOADED["llm"] = llm
    try:
        import fetch_candidates as fc  # type: ignore
        import optimized_workflow as opt  # type: ignore
        from index_select import ResponseCache as rc_cls  # type: ignore
        _SKILL_LOADED["fc"] = fc
        _SKILL_LOADED["opt"] = opt
        _SKILL_LOADED["rc_cls"] = rc_cls
    except Exception:
        _SKILL_LOADED["fc"] = None
        _SKILL_LOADED["opt"] = None
        _SKILL_LOADED["rc_cls"] = None
    return _SKILL_LOADED


def _patch_online_chat(llm: Any, online: bool) -> None:
    """在线思考模型默认关闭思考（reasoning_effort=none）以稳定返回 JSON 并省 token。"""
    if not getattr(llm, "_bm_w39_wrapped", False):
        orig = llm.call_chat

        def wrapped(*a: Any, **kw: Any) -> Any:
            if getattr(llm, "_bm_w39_online", {}).get("on"):
                eb = dict(kw.get("extra_body") or {})
                eb.setdefault("reasoning_effort", "none")
                kw["extra_body"] = eb
                kw["disable_thinking"] = False
            return orig(*a, **kw)

        llm.call_chat = wrapped
        llm._bm_w39_wrapped = True
        llm._bm_w39_online = {"on": False}
    llm._bm_w39_online["on"] = bool(online)


def _asr_lines_for_item(item: Dict[str, Any], asr_lines: Optional[Sequence[Any]]) -> Tuple[List[Any], str]:
    if isinstance(asr_lines, list) and asr_lines:
        return list(asr_lines), "provided"
    try:
        import lyrics as lyr
        ls, tag = lyr._asr_cached_lines(item)
        if isinstance(ls, list) and ls:
            return list(ls), ("cache:%s" % (tag or "asr"))
    except Exception:
        pass
    return [], ""


def _build_meta(item: Dict[str, Any]) -> Dict[str, Any]:
    it = item if isinstance(item, dict) else {}
    dur = it.get("page_duration") or it.get("duration") or it.get("dur") or it.get("length") or 0
    try:
        dur_f = float(dur or 0)
    except (TypeError, ValueError):
        dur_f = 0.0
    tags = it.get("tags") if it.get("tags") not in (None, "") else (it.get("tname") or "")
    if isinstance(tags, list):
        tags = " ".join(str(x) for x in tags)
    upper = it.get("upper") or it.get("author") or it.get("owner") or it.get("up_name") or ""
    title = it.get("title") or it.get("full_page_title") or it.get("search_title") or ""
    return {
        "key": str(it.get("key") or it.get("bvid") or ""),
        "title": str(title), "part": str(it.get("part") or ""),
        "desc": str(it.get("desc") or it.get("description") or ""),
        "tags": str(tags or ""), "upper": str(upper), "duration": round(dur_f, 2),
    }


def _cand_cache_dir(override: Optional[str] = None) -> str:
    d = str(override or os.environ.get("BM_LLM_CAND_CACHE_DIR") or "").strip() or os.path.join(
        tempfile.gettempdir(), "bm_llm_lyric_cands")
    d = os.path.abspath(d)
    try:
        prod = os.path.abspath(_MOD_DIR)
        if os.path.commonpath([d.lower(), prod.lower()]) == prod.lower():
            d = os.path.join(tempfile.gettempdir(), "bm_llm_lyric_cands")
    except Exception:
        pass
    os.makedirs(d, exist_ok=True)
    return d


def _segments_to_lines(segments: Any) -> List[List[Any]]:
    rows: List[Tuple[float, str]] = []
    for s in segments or []:
        if not isinstance(s, dict):
            continue
        try:
            st = float(s.get("start", s.get("t0", 0.0)) or 0.0)
        except (TypeError, ValueError):
            continue
        txt = str(s.get("text") or "").strip()
        if txt:
            rows.append((st, txt))
    rows.sort(key=lambda x: x[0])
    return [[round(t, 2), tx] for t, tx in rows]


def _safe_name(s: Any) -> str:
    s = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", str(s or "item"))[:80].strip("_")
    return s or "item"


def _ensure_candidates(meta: Dict[str, Any], cache_dir: str, refresh_candidates: bool,
                       sk: Dict[str, Any], mods: Dict[str, Any]) -> Tuple[Dict[str, Any], str]:
    """取/写候选原词缓存（与旧 run_workflow 同格式）；缓存缺失时抓取并落临时缓存。"""
    key = str(meta.get("key") or meta.get("title") or "item")
    path = os.path.join(cache_dir, _safe_name(key) + ".json")
    if (not refresh_candidates) and os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            if isinstance(d, dict) and isinstance(d.get("candidates"), list):
                d["cache_hit"] = True
                return d, "candidate_cache"
        except Exception:
            pass
    fc = mods.get("fc")
    if fc is None:
        return {"candidates": []}, "none"
    raw = fc.fetch_all(meta, asr_lines=meta.get("asr_lines") or [],
                       max_candidates=int(sk.get("max_candidates") or 8),
                       enable_web_search=bool(sk.get("enable_web_search", True)))
    cand_data: Dict[str, Any] = {k: v for k, v in (raw or {}).items() if k != "all_ranked_candidates"}
    cand_data["full_pool_for_recall"] = [
        {"candidate_id": "P%d" % (i + 1), "source": c.get("source"), "track_name": c.get("track_name"),
         "artist": c.get("artist"), "lines": c.get("lines"), "heuristic_score": c.get("heuristic_score")}
        for i, c in enumerate((raw or {}).get("all_ranked_candidates") or [])
    ]
    try:
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(cand_data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass
    cand_data["cache_hit"] = False
    return cand_data, "fetched"


def _resp_cache_dir(override: Optional[str] = None) -> str:
    d = str(override or os.environ.get("BM_LLM_RESP_CACHE_DIR") or "").strip() or os.path.join(
        tempfile.gettempdir(), "bm_llm_resp_cache")
    return os.path.abspath(d)


def run_for_item(item: Dict[str, Any], asr_lines: Optional[Sequence[Any]] = None,
                 provider: Optional[str] = None, max_tokens: Optional[int] = None,
                 temperature: Optional[float] = None, timeout: Optional[float] = None,
                 threshold: Optional[float] = None, max_candidates: Optional[int] = None,
                 enable_web_search: Optional[bool] = None,
                 candidates_cache_dir: Optional[str] = None,
                 refresh_candidates: bool = False,
                 engine: Optional[str] = None,
                 skill: Optional[Dict[str, Any]] = None,
                 response_cache_dir: Optional[str] = None) -> Dict[str, Any]:
    """对单曲运行 LLM 找词/选句/填词/读音对齐，返回预览结果（不写任何业务缓存）。

    W44：未显式传入的参数由 provider 的 skill_profile() 决定（模型专属歌词任务 skill）。
    engine='legacy' 可强制走旧整句复制工作流做 A/B 对照。
    """
    t0 = time.time()
    if not isinstance(item, dict):
        return {"ok": False, "error_code": "invalid_item", "error": "item 非法", "written": False}
    key = str(item.get("key") or item.get("bvid") or "")
    try:
        pid = resolve_provider(provider)
    except Exception as e:
        return {"ok": False, "key": key, "error_code": "provider_resolve_error",
                "error": str(e)[:160], "written": False}
    prof = PROFILES[pid]
    st = _profile_status(pid)
    if not st.get("available"):
        return {"ok": False, "key": key, "provider": pid, "error_code": "provider_unavailable",
                "error": "模型不可用：%s" % (st.get("note") or ""), "written": False}
    overrides: Dict[str, Any] = dict(skill) if isinstance(skill, dict) else {}
    if engine:
        overrides["engine"] = str(engine)
    if max_tokens is not None:
        overrides["max_tokens_cap"] = int(max_tokens)
    if temperature is not None:
        overrides["temperature"] = float(temperature)
    if timeout is not None:
        overrides["timeout_sec"] = float(timeout)
    if threshold is not None:
        overrides["threshold"] = float(threshold)
    if max_candidates is not None:
        overrides["max_candidates"] = int(max_candidates)
    if enable_web_search is not None:
        overrides["enable_web_search"] = bool(enable_web_search)
    # W44.2: legacy 档还原旧流程基线默认值（仅当调用方未显式覆盖）
    if str(overrides.get("engine") or "opt") == "legacy":
        overrides.setdefault("timeout_sec", 180.0)
        overrides.setdefault("max_tokens_cap", 2560)
        overrides.setdefault("max_candidates", 8)
        overrides.setdefault("enable_web_search", True)
    sk = skill_profile(pid, overrides)
    asr, asr_tag = _asr_lines_for_item(item, asr_lines)
    if not asr:
        return {"ok": False, "key": key, "provider": pid, "written": False, "error_code": "no_asr_cache",
                "error": "无本机 ASR 粗文本缓存（桥接不启动 ASR），无法定位原词"}
    api_key = ""
    if prof.get("kind") == "online" or pid == "local_qwen4_35b":
        api_key, _src = _resolve_key(prof)
        if not api_key:
            return {"ok": False, "key": key, "provider": pid, "written": False, "error_code": "missing_api_key",
                    "error": "缺少该模型 API Key（%s）" % (prof.get("key_env") or "")}
    meta = _build_meta(item)
    if isinstance(meta, dict) and sk.get("prompt_variant"):
        meta["_prompt_variant"] = str(sk.get("prompt_variant"))
    meta["asr_lines"] = asr
    cache_dir = _cand_cache_dir(candidates_cache_dir)
    try:
        mods = _ensure_skill_modules()
        rw, llm = mods["rw"], mods["llm"]
    except Exception as e:
        return {"ok": False, "key": key, "provider": pid, "written": False, "error_code": "skill_deps_unavailable",
                "error": "Skill 依赖未就绪: %s: %s" % (e.__class__.__name__, str(e)[:120])}
    use_opt = bool(sk.get("engine") == "opt" and mods.get("opt") is not None)
    with _LLM_LOCK:
        try:
            _patch_online_chat(llm, online=(prof.get("kind") == "online"))
            if use_opt:
                cand_data, cand_src = _ensure_candidates(meta, cache_dir, refresh_candidates, sk, mods)
                rc = None
                if sk.get("cache_response") and mods.get("rc_cls") is not None:
                    try:
                        rc = mods["rc_cls"](_resp_cache_dir(sk.get("response_cache_dir") or response_cache_dir))
                    except Exception:
                        rc = None
                r = mods["opt"].process_item_opt(
                    meta, candidates=list(cand_data.get("candidates") or []), candidates_cache_dir=None,
                    base_url=str(prof.get("base_url")), model=str(prof.get("model") or "local"),
                    api_key=api_key, response_cache=rc, threshold=float(sk["threshold"]),
                    retries=int(sk["retries"]), top_k=int(sk["top_k"]), max_k=int(sk["max_k"]),
                    max_lines_per_cand=int(sk["max_lines_per_cand"]), asr_max_items=int(sk["asr_max_items"]),
                    mode=str(sk["mode"]), fallback_mode=str(sk["fallback_mode"]),
                    temperature=float(sk["temperature"]), timeout=float(sk["timeout_sec"]),
                    json_mode=bool(sk["json_mode"]), max_tokens_cap=int(sk["max_tokens_cap"]),
                    long_candidate_max_lines=int(sk.get("long_candidate_max_lines") or 160),
                )
                r["candidate_source"] = cand_src
            else:
                r = rw.process_item(
                    meta, base_url=str(prof.get("base_url")), model=str(prof.get("model") or "local"),
                    api_key=api_key, max_tokens=int(sk["max_tokens_cap"]), temperature=float(sk["temperature"]),
                    timeout=float(sk["timeout_sec"]), threshold=float(sk["threshold"]),
                    max_candidates=int(sk["max_candidates"]), enable_web_search=bool(sk["enable_web_search"]),
                    candidates_cache_dir=cache_dir, refresh_candidates=bool(refresh_candidates), keep_raw_llm=False,
                )
        except Exception as e:
            return {"ok": False, "key": key, "provider": pid, "written": False, "error_code": "workflow_exception",
                    "error": "工作流异常: %s: %s" % (e.__class__.__name__, str(e)[:160])}
        finally:
            try:
                llm._bm_w39_online["on"] = False
            except Exception:
                pass
    sel = [str(x) for x in (r.get("selected_lines") or [])]
    lines = _segments_to_lines(r.get("aligned_segments"))
    guard = r.get("hallucination_guard") or {}
    calls = (r.get("llm_metrics") or {}).get("calls") or []
    chosen = r.get("chosen_candidate_meta") or {}
    ok = bool(sel and lines)
    err_code = ""
    if not ok:
        st_r = str(r.get("status") or "")
        err_code = ("no_reliable_candidate" if st_r.startswith("abstain") else
                    ("llm_error" if r.get("error") else "no_output"))
    return {
        "ok": ok, "key": key, "provider": pid, "error_code": err_code,
        "provider_label": prof.get("label") or pid,
        "model": prof.get("model"), "status": r.get("status") or "",
        "error": "" if ok else (str(r.get("error") or "模型拒填/未产出可用歌词")[:160]),
        "lines": lines, "lines_count": len(lines),
        "selected_lines": sel,
        "selected_lines_preview": sel[:80],
        "selected_lines_count": len(sel),
        "chosen": {"candidate_id": r.get("chosen_candidate_id"),
                   "track_name": chosen.get("track_name"), "artist": chosen.get("artist"),
                   "source": chosen.get("source")},
        "guard": {"raw_proposed": guard.get("raw_proposed_count"),
                  "accepted": guard.get("accepted_count"), "rejected": guard.get("rejected_count"),
                  "fuzzy_canonicalized": guard.get("fuzzy_canonicalized_count"),
                  "escape": guard.get("hallucination_escape_count")},
        "parse_ok": bool(r.get("parse_ok")), "needs_manual_review": bool(r.get("needs_manual_review")),
        "llm_calls": len(calls),
        "llm_calls_detail": [
            {"prompt_tokens": int(c.get("prompt_tokens") or 0),
             "completion_tokens": int(c.get("completion_tokens") or 0),
             "wall_sec": c.get("wall_sec"), "finish_reason": c.get("finish_reason")}
            for c in calls
        ],
        "prompt_tokens": sum(int(c.get("prompt_tokens") or 0) for c in calls),
        "completion_tokens": sum(int(c.get("completion_tokens") or 0) for c in calls),
        "asr_source": asr_tag, "asr_lines_used": len(asr),
        "engine": ("opt" if use_opt else "legacy"),
        "skill": {"profile": pid, "note": sk.get("note") or "", "top_k": sk.get("top_k"),
                  "max_k": sk.get("max_k"), "max_tokens_cap": sk.get("max_tokens_cap"),
                  "timeout_sec": sk.get("timeout_sec"), "retries": sk.get("retries"),
                  "fallback_mode": sk.get("fallback_mode")},
        "candidate_source": r.get("candidate_source"),
        "selection_mode": r.get("selection_mode"),
        "elapsed_sec": round(time.time() - t0, 2),
        "written": False, "preview_only": True, "bridge_version": BRIDGE_VERSION,
    }


def _cli() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="LLM 歌词桥接（只读预览）")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--key", default="", help="歌曲 key（从 library.json 找曲目）")
    ap.add_argument("--provider", default="")
    ap.add_argument("--cache-dir", default="")
    ap.add_argument("--input-json", default="", help="直接给 item JSON 文件（含 asr_lines）")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    if a.status:
        print(json.dumps(providers_status(probe=a.probe), ensure_ascii=False, indent=1))
        return 0
    if a.input_json:
        raw = json.load(open(a.input_json, encoding="utf-8"))
        item = raw if isinstance(raw, dict) else {}
    else:
        item = {"key": a.key}
        try:
            lib = json.load(open(os.path.join(_MOD_DIR, "library.json"), encoding="utf-8"))
            seq = (lib.get("items") or []) if isinstance(lib, dict) else (lib if isinstance(lib, list) else [])
            for it in seq:
                if isinstance(it, dict) and str(it.get("key") or it.get("bvid") or "") == a.key:
                    item = it
                    break
        except Exception:
            pass
    res = run_for_item(item, provider=a.provider or None,
                       candidates_cache_dir=a.cache_dir or None)
    txt = json.dumps(res, ensure_ascii=False, indent=1)
    if a.out:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write(txt)
        print("written:", a.out, "ok=", res.get("ok"), "lines=", res.get("lines_count"))
    else:
        print(txt[:4000])
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(_cli())
