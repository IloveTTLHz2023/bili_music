# -*- coding: utf-8 -*-
"""lyric_candidate_recall.py —— Stage -1 候选召回/粗排（纯函数，不联网/不读写文件/不调模型）。

解决“候选池里有没有正确原词”的地基问题：
- 不把候选池截断在 Top4：保留更多候选（默认 Top20），按 ASR 锚点先粗排；
- 粗排依据：字符/读音相似、ASR 覆盖度、顺序一致性、时长接近、候选行数合理；
- 输出排序后的候选与原索引/id，便于后续分段步进匹配或全栈对齐；
- 无把握时给出 confidence/margin 供上层决定先召回/弃权，不硬猜。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any, Dict, List, Optional, Sequence, Tuple

RECALL_VERSION = 'lyric-candidate-recall.v0.1'


def _norm(s: Any) -> str:
    s = unicodedata.normalize('NFKC', str(s or '')).lower()
    return ''.join(ch for ch in s if ch.isalnum() or '\u4e00' <= ch <= '\u9fff')


def _text_of(lines: Any) -> str:
    out = []
    for x in (lines or []):
        if isinstance(x, (list, tuple)):
            out.append(str(x[1] if len(x) > 1 else x[0] or ''))
        elif isinstance(x, dict):
            out.append(str(x.get('text') or x.get('line') or ''))
        else:
            out.append(str(x))
    return ''.join(out)


def _asr_texts(asr_lines: Sequence[Any]) -> List[str]:
    out = []
    for a in (asr_lines or []):
        if isinstance(a, (list, tuple)):
            out.append(str(a[1] if len(a) > 1 else a[0] or ''))
        elif isinstance(a, dict):
            out.append(str(a.get('text') or a.get('txt') or ''))
        else:
            out.append(str(a))
    return out


def _lcs_len(a: str, b: str) -> int:
    if not a or not b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    return prev[-1]


def _char_metrics(asr_s: str, cand_s: str) -> Dict[str, float]:
    if not asr_s or not cand_s:
        return {'r': 0.0, 'p': 0.0, 'f1': 0.0}
    l = _lcs_len(asr_s, cand_s)
    r = l / len(asr_s)
    p = l / len(cand_s)
    f = 2 * r * p / (r + p) if (r + p) else 0.0
    return {'r': round(r, 4), 'p': round(p, 4), 'f1': round(f, 4)}


def _line_order_score(asr_texts: List[str], cand_lines: List[str]) -> Tuple[float, float, int]:
    """用每条 ASR 的 best candidate line index 估算顺序一致性与锚点覆盖。"""
    if not asr_texts or not cand_lines:
        return 0.0, 0.0, 0
    cn = [_norm(x) for x in cand_lines]
    idxs, sims = [], []
    for a in asr_texts:
        an = _norm(a)
        if not an:
            continue
        best = (-1.0, -1)
        for j, c in enumerate(cn):
            if not c:
                continue
            # bigram + 短串命中近似
            if an in c or c in an:
                sc = 1.0
            else:
                sc = _lcs_len(an, c) / max(1, min(len(an), len(c)))
            if sc > best[0]:
                best = (sc, j)
        if best[1] >= 0:
            sims.append(best[0]); idxs.append(best[1])
    if not sims:
        return 0.0, 0.0, 0
    # 顺序一致性：best-line 序列非递减占比（允许等值重复）
    inc = sum(1 for i in range(1, len(idxs)) if idxs[i] >= idxs[i - 1])
    order = inc / max(1, len(idxs) - 1) if len(idxs) > 1 else 1.0
    cov = sum(1 for s in sims if s >= 0.55) / max(1, len(asr_texts))
    return round(order, 3), round(cov, 3), len(idxs)


def _duration_score(cand_dur: Any, item_dur: float) -> float:
    try:
        d = float(cand_dur or 0.0)
    except Exception:
        d = 0.0
    if d <= 0 or item_dur <= 0:
        return 0.5  # 未知时长中性分，不惩罚
    diff = abs(d - item_dur)
    if diff <= 8:
        return 1.0
    if diff <= 20:
        return 0.8
    if diff <= 45:
        return 0.55
    if diff <= 90:
        return 0.3
    return 0.15


def _get_cand_fields(c: Any) -> Tuple[str, str, List[str], Any]:
    if isinstance(c, dict):
        cid = str(c.get('candidate_id') or c.get('id') or '')
        lines = [str(x if not isinstance(x, (list, tuple)) else (x[1] if len(x) > 1 else '')) for x in (c.get('lines') or [])]
        return cid, str(c.get('track_name') or ''), lines, c.get('duration_sec')
    # tuple/list entry from production: (score, pid, rr)
    if isinstance(c, (list, tuple)) and len(c) >= 3 and isinstance(c[2], dict):
        rr = c[2] or {}
        lines = [str(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else (x.get('text') if isinstance(x, dict) else x)) for x in (rr.get('lines') or [])]
        return '', str(rr.get('match') or ''), lines, rr.get('duration_sec') or rr.get('duration')
    if isinstance(c, (list, tuple)):
        lines = [str(x) for x in c]
        return '', '', lines, None
    return '', '', [str(c)], None


def score_candidate(asr_lines: Sequence[Any], cand: Any, item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    item = item or {}
    asr_texts = _asr_texts(asr_lines)
    asr_s = _norm(''.join(asr_texts))
    cid, track, clines, cdur = _get_cand_fields(cand)
    cs = _norm(_text_of(clines))
    cm = _char_metrics(asr_s, cs)
    order, cov, matched = _line_order_score(asr_texts, clines)
    try:
        item_dur = float(item.get('duration') or item.get('dur') or item.get('page_duration') or 0.0)
    except Exception:
        item_dur = 0.0
    ds = _duration_score(cdur, item_dur)
    # 行数合理性：候选行数太少或极多轻微惩罚；主要看内容覆盖
    n_lines = len(clines)
    len_pen = 0.0
    if n_lines < 3:
        len_pen = -0.2
    elif n_lines > 400:
        len_pen = -0.08
    # 综合分：ASR 覆盖/相似优先，顺序和时长辅助
    score = 0.38 * cm['r'] + 0.20 * cm['f1'] + 0.20 * cov + 0.12 * order + 0.10 * ds + len_pen
    return {'candidate_id': cid, 'track_name': track, 'duration_sec': cdur, 'n_lines': n_lines,
            'char_r': cm['r'], 'char_p': cm['p'], 'char_f1': cm['f1'],
            'cov': cov, 'order': order, 'matched': matched, 'dur_score': round(ds, 3),
            'score': round(score, 4)}


def rank_candidates(asr_lines: Sequence[Any], cands: Sequence[Any], item: Optional[Dict[str, Any]] = None,
                    top_k: int = 20, keep_original_index: bool = True) -> Dict[str, Any]:
    """对候选池粗排，返回 {'ranked': [{candidate_id, orig_idx, score, ...}], 'top_k', 'confident', 'margin'}。

    cands 支持 dict（candidate_id/lines/duration_sec）或生产 tuple (score, pid, rr)。
    """
    scored = []
    for i, c in enumerate(cands or []):
        r = score_candidate(asr_lines, c, item)
        r['orig_idx'] = i
        r['_raw'] = c
        scored.append(r)
    scored.sort(key=lambda x: (-x['score'], x['orig_idx']))
    # 保证有 candidate_id 时可配对
    for j, r in enumerate(scored):
        if not r.get('candidate_id'):
            r['candidate_id'] = 'C%d' % (j + 1)
    top = scored[:max(1, int(top_k or 20))]
    margin = round(top[0]['score'] - top[1]['score'], 4) if len(top) >= 2 else 1.0
    confident = bool(top and top[0]['score'] >= 0.42 and (len(top) == 1 or margin >= 0.015))
    return {'version': RECALL_VERSION, 'n': len(scored), 'top_k': len(top),
            'ranked': top, 'confident': confident, 'margin': margin,
            'top1': top[0] if top else None}


__all__ = ['RECALL_VERSION', 'score_candidate', 'rank_candidates']
