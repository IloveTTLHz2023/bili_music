# -*- coding: utf-8 -*-
"""lyric_align_service.py —— 新对齐 Skill 的生产侧调用适配（纯适配，不自动改现有主链）。

把 `lyric_segment_match.match_asr_segments` 接到现有多模型/在线 API 路由
（`lyric_llm_router.provider_info/make_call_fn`）；每次单句一个独立请求，无聊天历史。
"""
from __future__ import annotations

import time
from typing import Any, Callable, Dict, List, Optional, Sequence

import lyric_segment_match as seg
import lyric_llm_router as llr

SERVICE_VERSION = 'lyric-align-service.v0.3'


def make_provider_call_fn(provider_pid: str, timeout: float = 40.0, max_tokens: int = 640) -> Callable[[str, str], str]:
    """返回 (system, user) -> raw_text；使用现有 provider 配置（本地/在线官方 API 均可）。"""
    spec = llr.provider_info(str(provider_pid), with_secret=True)
    if not spec:
        raise ValueError('unknown_provider:%s' % provider_pid)
    if spec.get('kind') == 'online' and not spec.get('has_key'):
        raise ValueError('missing_api_key:%s' % provider_pid)
    raw_call = llr.make_call_fn(spec)

    def _call(system: str, user: str) -> str:
        msgs = [{'role': 'system', 'content': str(system or '')}, {'role': 'user', 'content': str(user or '')}]
        content, _meta = raw_call(spec.get('base_url') or '', spec.get('model') or 'local', msgs,
                                  max_tokens=int(max_tokens), temperature=0.0, timeout=float(timeout), json_mode=True)
        return str(content or '')
    return _call


def gate_window_segments(model_tier: Optional[str], n_asr: int, requested: Optional[int] = None,
                         ctx_size: int = 8192, est_prompt_tokens: Optional[int] = None,
                         max_tokens: int = 0) -> int:
    """按模型档位/上下文/ASR 段数给窗口大小兜底（P1 门控，返回 0 表示整首一次）。

    - tiny/small(≤2B)：强制逐句(1)，避免 2B/1.7B 长窗 JSON 截断与机械顺排；
    - mid/4B/3B：整首仅 ≤35 段且 ctx≥4k（且可选 est_prompt+max_tokens≤ctx）允许，否则 18 窗；
    - large/9B：整首仅 ≤28 段且 ctx≥4k 允许；更长优先 28 窗（ctx≥8k 时），否则 18/1；
    - online/huge/35B：按 4k(≤35段)/8k(≥40段) 允许整首，否则降窗；
    - 显式非整首窗口保持原值（受 tiny/small 强制 1 约束）。
    """
    tier = str(model_tier or '').strip().lower()
    n = max(0, int(n_asr or 0))
    ctx = max(512, int(ctx_size or 8192))
    small = tier in ('tiny', 'small', '1b', '1.7b', '2b', '0.35b', '0.8b', '0.3b', '0.5b', '0.6b', '1.2b', '1.5b')
    mid = tier in ('mid', '4b', '3b', '4b_wf_v4', 'qwen35_4b', 'qwen35_3b', 'spark_4b')
    large = tier in ('large', '9b', 'qwen35_9b')
    online = tier in ('online', 'huge', '35b', '35b_a3b', 'all', 'full', 'qwen4_35b')
    req = seg.window_for_tier(tier) if (requested is None and tier) else (1 if requested is None else int(requested))
    if small:
        return 1
    if req > 0:
        return req
    need_ctx = 8192 if n >= 40 else 4096
    if mid:
        # 长任务实测：79 段整首会触 max_tokens 截断，4B/3B 整首仅建议 <=35 段；ctx>=8k 也不放宽
        _fit = (est_prompt_tokens is None) or (int(est_prompt_tokens) + int(max_tokens or 0) <= ctx)
        if n <= 35 and ctx >= 4096 and _fit:
            return 0
        return 18 if ctx >= 4096 and n > 1 else 1
    if large:
        _fit = (est_prompt_tokens is None) or (int(est_prompt_tokens) + int(max_tokens or 0) <= ctx)
        if n <= 28 and ctx >= 4096 and _fit:
            return 0
        if ctx >= 8192 and n > 1:
            return 28
        if ctx >= 4096 and n > 1:
            return 18
        return 1
    if online:
        _fit = (est_prompt_tokens is None) or (int(est_prompt_tokens) + int(max_tokens or 0) <= ctx)
        if ctx >= need_ctx and _fit:
            return 0
        return 28 if (ctx >= 4096 and n > 1) else (18 if n > 1 else 1)
    return req if req > 0 else 1


def run_segment_match(asr_lines: Sequence[Any], cands: Sequence[Any], provider_pid: str = '',
                      call_fn: Optional[Callable[[str, str], str]] = None,
                      max_cand_chars: int = 0, min_conf: float = 0.0,
                      allow_asr_only: bool = False, timeout: float = 40.0,
                      max_tokens: int = 640, window_segments: Optional[int] = None,
                      model_tier: Optional[str] = None, ctx_size: int = 8192,
                      apply_window_gate: bool = True) -> Dict[str, Any]:
    """对一首歌跑对齐：window_segments=1 逐句；>1 按窗口；0/'all' 整首一次。
    model_tier 可用 tiny/small/mid(18)/large(28)/online(整首) 推导窗口大小；显式 window_segments 优先。"""
    t0 = time.time()
    pid = str(provider_pid or '').strip()
    if call_fn is None:
        if not pid:
            raise ValueError('provider_pid_or_call_fn_required')
        call_fn = make_provider_call_fn(pid, timeout=timeout, max_tokens=max_tokens)
    if window_segments is None:
        window_segments = seg.window_for_tier(model_tier) if model_tier else 1
    raw_window = int(window_segments or 0)
    if apply_window_gate:
        window_segments = gate_window_segments(model_tier, len(asr_lines or []), raw_window, ctx_size=ctx_size)
    if int(window_segments or 0) == 1:
        res = seg.match_asr_segments(asr_lines, cands, call_fn, max_cand_chars=max_cand_chars,
                                     min_conf=min_conf, allow_asr_only=allow_asr_only)
    else:
        res = seg.match_asr_windows(asr_lines, cands, call_fn, window_segments=int(window_segments or 0),
                                    max_cand_chars=max_cand_chars, min_conf=min_conf, allow_asr_only=allow_asr_only)
    res = dict(res or {})
    res.update({'service_version': SERVICE_VERSION, 'provider_pid': pid, 'elapsed_sec': round(time.time() - t0, 2),
                'model_tier': str(model_tier or ''), 'window_segments': int(window_segments or 0),
                'raw_window_segments': raw_window})
    return res


def choose_plan(item: Optional[Dict[str, Any]] = None, cache: Optional[Dict[str, Any]] = None,
                scenario: Any = 'daily_listen', env: Optional[Dict[str, Any]] = None,
                user_pref: Any = None) -> Dict[str, Any]:
    """薄封装：透传 lyric_quality_policy.choose_quality_mode（纯函数；不改变任何 run_* 行为、不触发 IO）。"""
    import lyric_quality_policy as _lqp
    return _lqp.choose_quality_mode(item, cache, None, scenario=scenario, user_pref=user_pref, env=env)


__all__ = ['SERVICE_VERSION', 'make_provider_call_fn', 'gate_window_segments', 'run_segment_match', 'choose_plan']
