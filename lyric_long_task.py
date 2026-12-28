# -*- coding: utf-8 -*-
"""lyric_long_task.py —— 长混音/串烧/拼接任务的 Stage 0 分段与按段窗口计划（纯函数；未接入主链）。

对应 long_task 报告结论：
- 长任务必须先按强边界（章节/分P/人工切点/外部切歌检测）分成单歌段，不能把多首歌混进一个窗/候选池；
- 每段独立检索候选（无可靠候选段弃权，不猜），再按模型档位/上下文对该段调用 gate_window_segments；
- 本模块只做确定性分段、窗口计划与结果合并，不联网/不调模型/不读写文件。
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence

import lyric_segment_match as seg
import lyric_align_service as svc

LONG_TASK_VERSION = 'lyric-long-task.v0.1'


def _f(v: Any, default: Optional[float] = None) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return default
    try:
        return float(v)
    except Exception:
        return default


def normalize_bounds(bounds: Any, duration: Optional[float] = None) -> List[Dict[str, float]]:
    """把多种边界形态归一成按 start 排序的 [{start,end}]；无效项丢弃，不抛异常。

    支持：{'start':..,'end':..}、[start,end]、(start,end)、{'t0':..,'t1':..}、{'start_sec':..,'end_sec':..}。
    """
    out: List[Dict[str, float]] = []
    for b in (bounds or []):
        st = en = None
        if isinstance(b, dict):
            st = _f(b.get('start', b.get('t0', b.get('start_sec', b.get('from')))))
            en = _f(b.get('end', b.get('t1', b.get('end_sec', b.get('to')))))
        elif isinstance(b, (list, tuple)) and len(b) >= 2:
            st, en = _f(b[0]), _f(b[1])
        elif isinstance(b, (list, tuple)) and len(b) == 1:
            st, en = _f(b[0]), None
        if st is None:
            continue
        if st < 0:
            st = 0.0
        if en is not None and en <= st:
            en = None
        out.append({'start': round(float(st), 3), 'end': (round(float(en), 3) if en is not None else None)})
    out.sort(key=lambda x: x['start'])
    # 去掉完全相同的 start（保留第一个）
    ded = []
    for b in out:
        if ded and abs(ded[-1]['start'] - b['start']) < 1e-6:
            continue
        ded.append(b)
    # 未给 end 的边界：用下一个 start（或 duration）补齐
    for i, b in enumerate(ded):
        if b.get('end') is None:
            nxt = ded[i + 1]['start'] if i + 1 < len(ded) else _f(duration)
            b['end'] = round(float(nxt), 3) if nxt is not None and nxt > b['start'] else None
    return ded


def split_asr_by_bounds(asr_lines: Sequence[Any], bounds: Any, duration: Optional[float] = None) -> List[Dict[str, Any]]:
    """按边界把 ASR 句子分到各歌段（按 ASR 起点归属）。

    返回 [{seg_idx, i0, i1, start, end, n_asr, asr}]；asr 内保留原 idx（生产 match_asr_windows 以 idx+1 为 S 编号）。
    边界之外（早于首段起点）的 ASR 归入第一段开头；晚于末段 end 的归入最后一段。
    """
    asr = seg._asr_to_list(asr_lines)
    b = normalize_bounds(bounds, duration=duration)
    if not asr:
        return []
    if not b:
        return [{'seg_idx': 0, 'i0': 0, 'i1': len(asr) - 1, 'start': asr[0]['start'],
                 'end': (asr[-1]['end'] if asr[-1].get('end') is not None else asr[-1]['start']),
                 'n_asr': len(asr), 'asr': list(asr)}]
    groups: List[List[Dict[str, Any]]] = [[] for _ in b]
    # 每段有效范围 [start, next_start)（end 仅作展示/约束）
    starts = [x['start'] for x in b]
    for a in asr:
        t = float(a.get('start') or 0.0)
        idx = 0
        for j, st in enumerate(starts):
            if t >= st:
                idx = j
            else:
                break
        groups[idx].append(a)
    out = []
    for j, grp in enumerate(groups):
        bj = b[j]
        en = bj.get('end')
        if en is None and grp:
            en = grp[-1].get('end') if grp[-1].get('end') is not None else grp[-1].get('start')
        out.append({
            'seg_idx': j,
            'i0': grp[0]['idx'] if grp else -1,
            'i1': grp[-1]['idx'] if grp else -1,
            'start': bj['start'],
            'end': en,
            'n_asr': len(grp),
            'asr': grp,
        })
    return out


def plan_segment_windows(model_tier: Optional[str], segments: Sequence[Dict[str, Any]],
                         ctx_size: int = 8192, requested_window: Optional[int] = None,
                         max_tokens_by_seg: Optional[Dict[int, int]] = None) -> List[Dict[str, Any]]:
    """对每个歌段按生产 `gate_window_segments` 计算生效窗口；空段/无候选段跳过。

    requested_window=None 时按档位默认（tiny/small=1、mid=18、large=28、online=0）；
    显式 requested_window 仅在档位安全范围内生效（≤2B 仍强制 1）。
    """
    plans: List[Dict[str, Any]] = []
    for s in (segments or []):
        n = int(s.get('n_asr') or 0)
        if n <= 0:
            continue
        req = svc.gate_window_segments(model_tier, n, requested_window, ctx_size=ctx_size)
        mt = None
        if max_tokens_by_seg:
            mt = max_tokens_by_seg.get(s.get('seg_idx'))
        plans.append({
            'seg_idx': s.get('seg_idx'),
            'n_asr': n,
            'requested_window': requested_window,
            'window_segments': int(req or 0),
            'ctx_size': int(ctx_size),
            'max_tokens': mt,
            'asr': s.get('asr') or [],
        })
    return plans


def merge_segment_results(seg_results: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """合并各段 match_asr_windows/run_segment_match 结果，保持歌段顺序与段内时间顺序。

    每项 seg_result 需含 ok(bool)、final_lines([[t,text],...])；无候选/跳过的段计入 skipped，不编造歌词。
    """
    final_lines: List[Any] = []
    used: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    calls = 0
    n_suspect = 0
    for r in (seg_results or []):
        if not isinstance(r, dict):
            continue
        sid = r.get('seg_idx')
        if r.get('skipped') or not r.get('ok'):
            skipped.append({'seg_idx': sid, 'reason': r.get('reason') or r.get('error') or 'not_ok'})
            continue
        lines = r.get('final_lines') if isinstance(r.get('final_lines'), list) else []
        for ln in lines:
            if isinstance(ln, (list, tuple)) and len(ln) >= 2:
                final_lines.append([ln[0], ln[1]])
        calls += int(r.get('calls') or 0)
        n_suspect += int(r.get('n_mech_suspect') or 0)
        used.append({'seg_idx': sid, 'n_lines': len(lines), 'window_segments': r.get('window_segments'),
                     'n_mech_suspect': r.get('n_mech_suspect', 0)})
    return {
        'version': LONG_TASK_VERSION,
        'final_lines': final_lines,
        'segments_used': used,
        'segments_skipped': skipped,
        'n_segments_used': len(used),
        'n_segments_skipped': len(skipped),
        'n_lines': len(final_lines),
        'calls': calls,
        'n_mech_suspect': n_suspect,
    }


def estimate_prompt_tokens(system: str, user: str) -> int:
    """与 real_test/prompt_ladder 同口径字符估算：CJK 1.0/字 + 其他 0.3/字 + 1。"""
    s = str(system or '') + str(user or '')
    cjk = sum(1 for ch in s if ord(ch) > 0x2E7F)
    other = len(s) - cjk
    return int(cjk * 1.0 + other * 0.3) + 1


__all__ = ['LONG_TASK_VERSION', 'normalize_bounds', 'split_asr_by_bounds', 'plan_segment_windows',
           'merge_segment_results', 'estimate_prompt_tokens']
