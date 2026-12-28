# -*- coding: utf-8 -*-
"""lyric_segment_match.py —— 小模型可用的“分段步进匹配”（纯函数/可注入 call_fn）。

合并版 v0.2（merge_patch 草稿，未写生产）：生产 v0.1 窗口版 + next_step 逐句 multi/去重语义。
- 逐句版 match_asr_segments：支持 multi、split_segment_time、相邻重复 dedup(mark/off/drop)。
- 窗口版 match_asr_windows：保留整首一次/窗口/档位等行为，复用同一套 multi 拆分与 dedup 语义。

核心思想（用户 2026-12-28 新方案）：
- 把长任务拆成最小单元：一条 ASR 句子（带时间）+ 整首候选歌词（或按游标限定的候选窗），
  让模型猜它对应原词的哪一行；时间轴直接取 ASR 的，不用模型算时间。
- 循环处理下一条 ASR 句子，积少成多；每次请求独立、无聊天历史（清上下文），理论上可处理无限长歌词。
- 匹配优先级：先读音相近（同音/近音/空耳），其次语义通顺、符合上下文与常理。
- 模型档位决定每窗可处理的 ASR 句数：Tiny/Small=1 句（或 2~3 句）为主，Mid/Large/在线可更长；
  本模块先实现 1 句/请求的核心循环，并提供分段/候选窗大小配置，后续可接批处理模板。
- 模型只输出“对应行 ID / 猜的原句 / 动作 / 置信度”，禁止自由改写整首歌词；最终文本取候选或低置信 ASR 补全。
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

SEGMENT_MATCH_VERSION = 'lyric-segment-match.v0.5'
DEDUP_MODES = ('mark', 'drop', 'off')
DEFAULT_ADJACENT_DUP_MAX_GAP = 1.0

# 模型档位 → 每次请求最多 ASR 句数（设计值；当前循环以 1 句为主，batch 接口预留）
WINDOW_SEGMENTS = {
    'tiny': 1, 'small': 1, 'small_2_3': 3, 'mid': 18, 'large': 28, 'huge': 60, 'online': 80,
}

_DEFAULT_SYSTEM = (
    '你是歌词对齐助手。给你一条 ASR 语音识别出的演唱句子（可能有同音错字、空耳、繁体/简体混杂）'
    '和候选原版歌词行（每行有 L 编号）。请判断这条 ASR 句子实际对应候选歌词的哪一行：\n'
    '1) 优先按读音相近判断（同音字、近音字、空耳、连读）；\n'
    '2) 其次看语义是否通顺、是否符合上下文与常理；\n'
    '3) 通常选一行；若这条 ASR 句子实际连续唱了候选里的多行，返回 act="multi"，'
    'id 用数组按演唱顺序列出（至少 2 个，且不得重复编号）；\n'
    '4) 只能从给出的 L 编号中选；若确实没唱到/是噪声/是制作名单，返回 act="skip"；'
    '若 ASR 唱了但候选歌词里没有合适行，返回 act="asr_only"；\n'
    '5) 不要编造不存在的 L 编号，不要重写整首歌词；可给 g 字段写出你猜的原句（用于核对/补全）；\n'
    '6) 同一候选行/副歌允许在不同 ASR 时间重复出现，不要因为已经唱过就强行改选别的行；\n'
    '7) 下面示例中的 <L编号> 是占位符，不要照抄示例编号，必须使用候选列表中的真实 L 编号。\n'
    '只输出一个紧凑 JSON 对象，不要解释、不要 Markdown：'
    '{"id":"<L编号>","g":"猜测的原句","act":"match","conf":0.0}；'
    '多行时 {"id":["<L编号1>","<L编号2>"],"g":"猜测的原句","act":"multi","conf":0.0}'
)


_DEFAULT_WINDOW_SYSTEM = (
    '你是歌词对齐助手。给你一段 ASR 语音识别出的连续演唱句子（编号 S1..Sk，带时间，可能有同音错字、空耳、繁简混杂）'
    '和候选原版歌词行（编号 L1..Lm）。请为每条 ASR 句子判断它实际对应候选歌词的哪一行：\n'
    '1) 优先按读音相近判断（同音字、近音字、空耳、连读）；其次看语义通顺、上下文和常理；\n'
    '2) 一条 ASR 句子对应 1 行必须写 act="match" 且 id 为单个字符串（如 "L18"，不要加方括号）；'
    '对应多行写 act="multi" 且 id 为 JSON 字符串数组（如 ["L18","L19"]，至少 2 个不同编号，按演唱顺序）；\n'
    '3) 确实没唱到/噪声/制作名单用 act="skip"；ASR 唱了但候选没有用 act="asr_only"；拿不准 act="uncertain"；\n'
    '4) 每条 S 必须出现且只出现一次；不要编造不存在的 L 编号，不要重写整首歌词；可给 g 写出你猜的原句；\n'
    '5) 同一候选行/副歌允许在不同 ASR 时间重复出现，不要因为已经唱过就强行改选别的行；'
    '重复唱同一句时直接用 act="match" 和同一个 id，不要写 act="multi"；\n'
    '6) 不要按编号顺序机械顺排；必须逐条比较读音（同音/近音/空耳）与语义后再选编号；\n'
    '7) 示例中的 S1/L18 等只是格式示例，不要照抄编号，必须使用候选列表中的真实 S/L 编号。\n'
    '只输出紧凑 JSON：{"items":[{"s":"S1","id":"L18","g":"猜测的原句","act":"match","conf":0.0},'
    '{"s":"S2","id":["L18","L19"],"g":"猜测的原句","act":"multi","conf":0.0}]}'
)


def window_for_tier(tier: Any) -> int:
    """模型档位 → 单次请求可放多少条 ASR 句；返回 0 表示整首一次。"""
    t = str(tier or '').strip().lower()
    if t in ('all', 'full', 'online', 'huge', '35b', '35b_a3b'):
        return 0
    if t in ('large', '9b'):
        return 28
    if t in ('mid', '4b', '4b_wf_v4', '3b'):
        return 18
    if t in ('small', '1b', '1.7b', '2b'):
        return 1
    if t in ('tiny', '0.35b', '0.8b'):
        return 1
    try:
        return max(0, int(t))
    except Exception:
        return 1


def norm_text(s: Any) -> str:
    s = str(s or '').strip()
    s = re.sub(r'\[[^\]]*\]|\([^)]*\)|（[^）]*）', '', s)
    return re.sub(r'[\s\W_]+', '', s, flags=re.UNICODE)


def _pinyin_syllables(s: str) -> List[str]:
    """尽力取拼音（若环境有 pypinyin）；失败返回空列表（调用方退回字符相似度）。"""
    try:
        from pypinyin import lazy_pinyin  # type: ignore
        out = []
        for x in lazy_pinyin(str(s or '')):
            x = re.sub(r'[^a-z0-9]', '', str(x).lower())
            if x:
                out.append(x)
        return out
    except Exception:
        return []


def _char_bigram_similarity(sa: str, sb: str) -> float:
    def grams(x):
        return {x[i:i + 2] for i in range(max(0, len(x) - 1))} or {x}
    ga, gb = grams(sa), grams(sb)
    inter = len(ga & gb)
    return round(2 * inter / max(1, len(ga) + len(gb)), 4)


def _is_cjk_text(s: str) -> bool:
    """以中日韩统一表意文字为主才用拼音代理；英文/假名/韩文/数字走字符 bigram/编辑相似。"""
    s = str(s or '')
    if not s:
        return False
    cjk = sum(1 for ch in s if '\u4e00' <= ch <= '\u9fff')
    return cjk >= max(2, int(len(s) * 0.5))


def phonetic_similarity(a: Any, b: Any) -> float:
    """读音/字形相似度 0~1：CJK 为主时拼音 LCS，其它语言用字符 bigram；取两者较优，避免英文/日文假名误报。"""
    sa, sb = norm_text(a), norm_text(b)
    if not sa or not sb:
        return 0.0
    char_sim = _char_bigram_similarity(sa, sb)
    if not (_is_cjk_text(sa) and _is_cjk_text(sb)):
        return char_sim
    pa, pb = _pinyin_syllables(sa), _pinyin_syllables(sb)
    if not (pa and pb):
        return char_sim
    if len(pa) < len(pb):
        pa, pb = pb, pa
    prev = [0] * (len(pb) + 1)
    for x in pa:
        cur = [0]
        for j, y in enumerate(pb, 1):
            cur.append(prev[j - 1] + 1 if x == y else max(prev[j], cur[j - 1]))
        prev = cur
    lcs = prev[-1]
    p = lcs / len(pa)
    r = lcs / len(pb)
    py_sim = round(2 * p * r / (p + r), 4) if (p + r) else 0.0
    return max(py_sim, char_sim)


def _cand_to_dicts(cands: Sequence[Any]) -> List[Dict[str, Any]]:
    out = []
    for i, c in enumerate(cands or []):
        if isinstance(c, dict):
            lid = str(c.get('id') or c.get('line_id') or c.get('lid') or ('L%d' % (i + 1)))
            txt = str(c.get('text') or c.get('line') or '')
            out.append({'id': lid, 'text': txt})
        else:
            out.append({'id': 'L%d' % (i + 1), 'text': str(c)})
    return out


def _safe_float(v: Any, default: float = 0.0) -> float:
    if v is None:
        return default
    try:
        return float(v)
    except Exception:
        return default


def _safe_float_opt(v: Any) -> Optional[float]:
    """None/空/非数字 → None（不抛异常；用于 ASR end 可选字段）。"""
    if v is None:
        return None
    if isinstance(v, str) and v.strip().lower() in ('', 'none', 'null', 'nan'):
        return None
    try:
        return float(v)
    except Exception:
        return None


def _asr_to_list(asr: Sequence[Any]) -> List[Dict[str, Any]]:
    """ASR 输入归一化；修复 [start,text,None]（end 为 None）时 float(None) 报错的问题。"""
    out = []
    for i, a in enumerate(asr or []):
        if isinstance(a, dict):
            t = str(a.get('text') or a.get('txt') or '')
            st = _safe_float(a.get('start', a.get('t0', 0.0)), 0.0)
            en = _safe_float_opt(a.get('end', a.get('t1')))
            out.append({'idx': i, 'text': t, 'start': st, 'end': en})
        elif isinstance(a, (list, tuple)) and len(a) >= 2:
            if isinstance(a[0], str):
                txt, st = a[0], 0.0
            else:
                txt, st = a[1], _safe_float(a[0], 0.0)
            en = _safe_float_opt(a[2]) if len(a) > 2 else None
            out.append({'idx': i, 'text': str(txt), 'start': st, 'end': en})
        else:
            out.append({'idx': i, 'text': str(a), 'start': 0.0, 'end': None})
    return out


def _candidate_window(cands: List[Dict[str, Any]], cursor: int, max_chars: int) -> List[Dict[str, Any]]:
    """候选歌词太长时按游标开窗（当前及后续优先），保证每次请求上下文有界。"""
    if not cands:
        return []
    total = sum(len(x['text']) for x in cands)
    if max_chars <= 0 or total <= max_chars:
        return list(cands)
    # 以 cursor 为起点向后取，再向前补一些上下文；保证至少 1 行
    out = []
    used = 0
    start = max(0, min(int(cursor or 0), len(cands) - 1))
    # 先向后
    i = start
    while i < len(cands) and (not out or used + len(cands[i]['text']) <= max_chars):
        out.append(cands[i]); used += len(cands[i]['text']); i += 1
    # 若还有空间向前补（用于重复/回指）
    j = start - 1
    while j >= 0 and used + len(cands[j]['text']) <= max_chars:
        out.insert(0, cands[j]); used += len(cands[j]['text']); j -= 1
    return out or [cands[start]]


def build_sentence_prompt(asr_text: str, cands: List[Dict[str, Any]], prev_line_id: str = '',
                          max_cand_chars: int = 0, cursor: int = 0) -> Dict[str, str]:
    shown = _candidate_window(cands, cursor, max_cand_chars) if max_cand_chars else list(cands)
    lines = []
    for x in shown:
        lines.append('%s: %s' % (x['id'], x['text']))
    prev = ('\n上一句已匹配到: %s\n' % prev_line_id) if prev_line_id else ''
    user = ('ASR 句子（可能有错字/空耳）: %s\n%s候选歌词行（编号: 原文，共%d行）:\n%s\n'
            '请输出一个紧凑 JSON：{"id":"L编号或null（多行时改为ID数组，如 ["L3","L4"]）",'
            '"g":"猜的原句","act":"match|multi|skip|asr_only|uncertain","conf":0.0}\n'
            % (asr_text, prev, len(shown), '\n'.join(lines)))
    return {'system': _DEFAULT_SYSTEM, 'user': user, 'shown_ids': [x['id'] for x in shown]}


def _extract_json_obj(raw: Any) -> Optional[Dict[str, Any]]:
    s = str(raw or '').strip()
    if not s:
        return None
    # 去 think / code fence
    s = re.sub(r'<think>.*?</think>', '', s, flags=re.S | re.I)
    s = re.sub(r'^```(?:json)?\s*|\s*```$', '', s.strip(), flags=re.I | re.S)
    try:
        v = json.loads(s)
        return v if isinstance(v, dict) else None
    except Exception:
        pass
    # 找第一个平衡 JSON 对象
    start = s.find('{')
    if start < 0:
        return None
    depth = 0
    for i in range(start, len(s)):
        if s[i] == '{':
            depth += 1
        elif s[i] == '}':
            depth -= 1
            if depth == 0:
                try:
                    v = json.loads(s[start:i + 1])
                    return v if isinstance(v, dict) else None
                except Exception:
                    return None
    return None


def _norm_lid(v: Any) -> Optional[str]:
    """把 l2/L2/2 规范成 L2；空值返回 None。"""
    if v is None:
        return None
    s = str(v).strip()
    if not s:
        return None
    if s.startswith('l'):
        s = 'L' + s[1:]
    elif s.isdigit():
        s = 'L' + s
    return s


def _text_field(v: Any) -> str:
    if isinstance(v, (list, tuple)):
        return ' / '.join(str(x).strip() for x in v if str(x).strip())
    return str(v or '')


def parse_sentence_response(raw: Any, allowed_ids: Sequence[str], asr_text: str = '') -> Dict[str, Any]:
    """解析一条 ASR 句子的模型输出；失败/不合法返回 uncertain，不抛异常。

    返回新增 `ids`（匹配行列表，保持模型顺序）。旧单值匹配保持 `id="Lx"`、`act="match"`；
    多行匹配为 `id=None, ids=["L3","L4"], act="multi"`。
    array 只有 1 个合法 ID 时降级为单行 match；act="multi" 却给单值 ID 视为坏输出；
    含未知/重复 ID、空数组整条拒绝为 uncertain，不输出部分行。
    """
    obj = _extract_json_obj(raw)
    out = {'id': None, 'ids': [], 'g': '', 'act': 'uncertain', 'conf': 0.0,
           'raw_ok': bool(obj), 'reason': ''}
    if not obj:
        out['reason'] = 'json_parse_failed'
        return out
    if 'id' in obj:
        id_raw = obj.get('id')
    elif 'ids' in obj:
        id_raw = obj.get('ids')
    else:
        id_raw = obj.get('l', obj.get('line_id', obj.get('line')))
    g = _text_field(obj.get('g', obj.get('guess', obj.get('original', ''))))
    act = str(obj.get('act', obj.get('action', obj.get('op', 'match'))) or 'match').strip().lower()
    conf = obj.get('conf', obj.get('confidence', 0.0))
    try:
        conf = float(conf)
    except Exception:
        conf = 0.0
    conf = max(0.0, min(1.0, conf))
    act = {'match': 'match', 'multi': 'multi', 'multiple': 'multi', 'skip': 'skip',
           'asr_only': 'asr_only', 'asronly': 'asr_only', 'uncertain': 'uncertain',
           'none': 'skip', 'null': 'skip', '': 'match'}.get(act, act)
    if act in ('skip', 'asr_only', 'uncertain'):
        out.update({'id': None, 'ids': [], 'g': g, 'act': act, 'conf': conf, 'reason': 'ok'})
        return out

    allowed = set(str(x) for x in allowed_ids)
    is_seq = isinstance(id_raw, (list, tuple))
    if act == 'multi' and not is_seq:
        out.update({'g': g, 'conf': conf, 'reason': 'multi_requires_id_list'})
        return out
    if is_seq:
        norm_ids: List[str] = []
        bad = False
        for x in id_raw:
            nx = _norm_lid(x)
            if not nx or nx not in allowed:
                bad = True
                break
            norm_ids.append(nx)
        if bad:
            out.update({'g': g, 'conf': conf, 'reason': 'unknown_or_missing_id'})
            return out
        if not norm_ids:
            out.update({'g': g, 'conf': conf, 'reason': 'missing_ids'})
            return out
        if len(set(norm_ids)) != len(norm_ids):
            out.update({'g': g, 'conf': conf, 'reason': 'duplicate_ids'})
            return out
        if len(norm_ids) >= 2:
            out.update({'id': None, 'ids': norm_ids, 'g': g, 'act': 'multi',
                        'conf': conf, 'reason': 'ok'})
            return out
        out.update({'id': norm_ids[0], 'ids': norm_ids, 'g': g, 'act': 'match',
                    'conf': conf, 'reason': 'ok'})
        return out

    lid = _norm_lid(id_raw)
    if act == 'match':
        if not lid or lid not in allowed:
            out.update({'g': g, 'conf': conf, 'reason': 'unknown_or_missing_id'})
            return out
        out.update({'id': lid, 'ids': [lid], 'g': g, 'act': 'match',
                    'conf': conf, 'reason': 'ok'})
        return out
    # 未知 act 保持 v0.1 的透传行为（不 materialize）
    out.update({'id': lid, 'ids': [lid] if lid else [], 'g': g, 'act': act,
                'conf': conf, 'reason': 'ok'})
    return out


def split_segment_time(start: Any, end: Any, texts: Sequence[Any]) -> List[Dict[str, Any]]:
    """按候选行归一化字符长度权重，把 [start,end] 拆成多个时间片。

    返回 [{'start','end','weight'}, ...]，单行即原区间（时间保留 3 位小数）。
    若 end 缺失或 end <= start：不编造时长，所有片段 start 相同、end=None。
    """
    s = _safe_float(start, 0.0)
    try:
        e = float(end) if end is not None else None
    except Exception:
        e = None
    weights = [max(1, len(norm_text(t))) for t in texts]
    if not weights:
        return []
    dur = (e - s) if e is not None else 0.0
    if dur <= 0:
        return [{'start': round(s, 3), 'end': None, 'weight': w} for w in weights]
    total = sum(weights)
    out: List[Dict[str, Any]] = []
    acc = 0
    for i, w in enumerate(weights):
        a = s + dur * acc / total
        acc += w
        b = e if i == len(weights) - 1 else s + dur * acc / total
        out.append({'start': round(a, 3), 'end': round(b, 3), 'weight': w})
    return out


def _make_single_segment(lid: Optional[str], text: str, start: Any, end: Any) -> Dict[str, Any]:
    return {'id': lid, 'text': text, 'start': _safe_float(start, 0.0),
            'end': _safe_float_opt(end),
            'weight': max(1, len(norm_text(text)))}


def _normalize_dedup_mode(dedup_mode: Any) -> str:
    if dedup_mode is None:
        return 'mark'
    if isinstance(dedup_mode, bool):
        return 'mark' if dedup_mode else 'off'
    mode = str(dedup_mode).strip().lower()
    if mode not in DEDUP_MODES:
        raise ValueError('dedup_mode must be one of %s' % (DEDUP_MODES,))
    return mode


def _line_position(lid: Any) -> Optional[int]:
    s = str(lid or '')
    if len(s) >= 2 and s[1:].isdigit():
        return int(s[1:]) - 1
    return None


def _advance_cursor(cursor: int, lids: Sequence[str]) -> int:
    for lid in lids:
        pos = _line_position(lid)
        if pos is not None and pos > cursor:
            cursor = pos
    return cursor


def _annotate_segments(item: Dict[str, Any], segments: List[Dict[str, Any]],
                       mode: str, max_gap: float, state: Dict[str, Any]) -> None:
    """给片段编号并标记相邻重复（就地修改 item/segments）。

    gap = 当前.start - 前一段.end；前一段 end 缺失时退回前一段 start。
    文本按 norm_text 后完全相同且 gap <= max_gap 时，后一段标 dup_adjacent。
    """
    for seg in segments:
        seg['seg_idx'] = state['seg_no']
        state['seg_no'] += 1
        seg['dup_adjacent'] = False
        seg['dup_of'] = None
        seg['duplicate_dropped'] = False
        prev = state['prev_seg']
        if mode != 'off' and prev is not None:
            cur_norm = norm_text(seg.get('text'))
            prev_norm = norm_text(prev.get('text'))
            if cur_norm and cur_norm == prev_norm:
                anchor = prev.get('end')
                if anchor is None:
                    anchor = prev.get('start', 0.0)
                gap = round(float(seg.get('start', 0.0) or 0.0) - float(anchor or 0.0), 3)
                if gap <= max_gap:
                    seg['dup_adjacent'] = True
                    seg['dup_of'] = prev.get('seg_idx')
                    item['dup_adjacent'] = True
                    state['n_dup'] += 1
        state['prev_seg'] = seg


def _segments_for_match(act: str, lids: Sequence[str], by_id: Dict[str, Dict[str, Any]],
                        start: Any, end: Any) -> Optional[Tuple[List[Dict[str, Any]], str]]:
    """match/multi 共用的片段生成（逐句版与窗口版复用）。

    返回 (segments, item_text)；act 不符/ID 异常返回 None（调用方按不确定处理，不输出部分行）。
    """
    lids = [x for x in (lids or []) if x]
    if act == 'match' and lids and lids[0] in by_id:
        lid = lids[0]
        text = by_id[lid]['text']
        segs = [_make_single_segment(lid, text, start, end)] if text else []
        return segs, text
    if act == 'multi' and lids and all(x in by_id for x in lids):
        seg_texts = [by_id[x]['text'] for x in lids]
        slots = split_segment_time(start, end, seg_texts)
        segs = []
        for lid, txt, slot in zip(lids, seg_texts, slots):
            if txt:
                segs.append({'id': lid, 'text': txt, 'start': slot['start'],
                             'end': slot['end'], 'weight': slot['weight']})
        return segs, ' / '.join(x for x in seg_texts if x)
    return None


def _collect_final(items: Sequence[Dict[str, Any]], mode: str):
    """从 items[*]['segments'] 物化 final_lines/final_meta；drop 模式过滤被标 dup_adjacent 的后段。"""
    final_lines: List[List[Any]] = []
    final_meta: List[Dict[str, Any]] = []
    n_dropped = 0
    for it in items:
        for seg in it.get('segments') or []:
            if mode == 'drop' and seg.get('dup_adjacent'):
                seg['duplicate_dropped'] = True
                n_dropped += 1
                continue
            st = round(float(seg['start']), 2)
            en = round(float(seg['end']), 2) if seg.get('end') is not None else None
            final_lines.append([st, seg['text']])
            final_meta.append({'start': st, 'end': en, 'id': seg.get('id'), 'text': seg['text'],
                               'asr_idx': it['asr_idx'], 'seg_idx': seg.get('seg_idx'),
                               'dup_adjacent': bool(seg.get('dup_adjacent')),
                               'dup_of': seg.get('dup_of')})
    return final_lines, final_meta, n_dropped


def _call_openai_compatible(system: str, user: str, base_url: str, model: str = 'local',
                            api_key: str = '', timeout: float = 120.0) -> str:
    """极简 Ollama/llama-server/OpenAI-compatible 调用（仅供测试/原型；不依赖 requests）。"""
    import urllib.request
    url = base_url.rstrip('/')
    if not url.endswith('/v1/chat/completions'):
        url = url + '/v1/chat/completions'
    body = {'model': model, 'temperature': 0.0, 'messages': [
        {'role': 'system', 'content': system}, {'role': 'user', 'content': user}]}
    req = urllib.request.Request(url, data=json.dumps(body, ensure_ascii=False).encode('utf-8'), method='POST',
                                 headers={'Content-Type': 'application/json', 'Authorization': 'Bearer ' + (api_key or 'local')})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        j = json.loads(r.read().decode('utf-8', 'replace'))
    return str((((j.get('choices') or [{}])[0].get('message') or {}).get('content')) or '')


def match_asr_segments(asr_lines: Sequence[Any], cands: Sequence[Any],
                       call_fn: Callable[[str, str], str], *,
                       max_cand_chars: int = 0, min_conf: float = 0.0,
                       allow_asr_only: bool = False,
                       dedup_mode: Any = 'mark',
                       adjacent_dup_max_gap: float = DEFAULT_ADJACENT_DUP_MAX_GAP,
                       on_result: Optional[Callable[[int, Dict[str, Any]], None]] = None
                       ) -> Dict[str, Any]:
    """逐句循环匹配（每次独立 prompt，无状态；一批 ASR 句子循环积少成多）。

    call_fn(system, user) -> 模型原始文本。
    支持单行 match 与多行 multi，支持重复副歌与相邻重复标记。
    dedup_mode: 'mark'（默认，保留并标 dup_adjacent）/ 'off'（关闭）/ 'drop'（后段不写入 final_*）。
    返回项在 v0.1 字段外新增 ids/segments/dup_adjacent、final_meta、n_multi_lines、
    n_dup_adjacent/n_dropped_dup、dedup 配置；旧字段 final_lines 形状不变。
    """
    mode = _normalize_dedup_mode(dedup_mode)
    max_gap = max(0.0, float(adjacent_dup_max_gap))
    asr = _asr_to_list(asr_lines)
    cd = _cand_to_dicts(cands)
    by_id = {x['id']: x for x in cd}
    items: List[Dict[str, Any]] = []
    cursor = 0
    prev_id = ''
    calls = 0
    dedup_state: Dict[str, Any] = {'prev_seg': None, 'seg_no': 0, 'n_dup': 0}
    for a in asr:
        allowed = [x['id'] for x in (cd if (not max_cand_chars or sum(len(y['text']) for y in cd) <= max_cand_chars)
                                     else _candidate_window(cd, cursor, max_cand_chars))]
        prompt = build_sentence_prompt(a['text'], cd, prev_line_id=prev_id,
                                       max_cand_chars=max_cand_chars, cursor=cursor)
        raw = ''
        try:
            raw = call_fn(prompt['system'], prompt['user']) or ''
        except Exception:
            raw = ''
        calls += 1
        pr = parse_sentence_response(raw, prompt.get('shown_ids') or allowed, a['text'])
        # 确定性兜底：低置信/解析失败时，用读音相似度在可见候选里取 top-1（只作候选建议，不冒充模型）
        fallback = None
        if pr['act'] == 'uncertain' or (pr['act'] in ('match', 'multi') and pr['conf'] < float(min_conf or 0.0)):
            shown = [x for x in cd if x['id'] in set(prompt.get('shown_ids') or allowed)]
            if shown:
                best = max(shown, key=lambda x: (phonetic_similarity(a['text'], x['text']),
                                                 -abs(int(x['id'][1:]) - cursor) if x['id'][1:].isdigit() else 0))
                sc = phonetic_similarity(a['text'], best['text'])
                fallback = {'id': best['id'], 'score': sc}

        act = pr.get('act')
        lids = list(pr.get('ids') or [])
        reason = pr.get('reason') or ''
        segments: List[Dict[str, Any]] = []
        item_text = ''
        if act in ('match', 'multi'):
            made = _segments_for_match(act, lids, by_id, a['start'], a['end'])
            if made is not None:
                segments, item_text = made
                prev_id = lids[-1]
                cursor = _advance_cursor(cursor, lids)
            else:
                # 防御：解析器已校验，正常不会走到；任何异常都不输出部分匹配
                act = 'uncertain'
                reason = reason or 'unknown_or_missing_id'
                item_text = str(pr.get('g') or '')
        elif act == 'asr_only' and allow_asr_only:
            text = str(pr.get('g') or a['text'] or '').strip()
            if text:
                segments = [_make_single_segment(None, text, a['start'], a['end'])]
            item_text = text
        else:
            item_text = str(pr.get('g') or '')

        item_id = pr.get('id') if act in ('match', 'multi') or act not in ('skip', 'asr_only', 'uncertain') else None
        item_ids = lids if act in ('match', 'multi') else []
        item = {'asr_idx': a['idx'], 'asr_text': a['text'], 'start': a['start'], 'end': a['end'],
                'act': act, 'id': item_id, 'ids': item_ids,
                'text': item_text, 'g': pr.get('g') or '', 'conf': pr.get('conf', 0.0),
                'reason': reason, 'fallback': fallback, 'shown_ids': prompt.get('shown_ids'),
                'segments': segments, 'dup_adjacent': False}
        _annotate_segments(item, segments, mode, max_gap, dedup_state)
        items.append(item)
        if callable(on_result):
            try:
                on_result(a['idx'], item)
            except Exception:
                pass
    final_lines, final_meta, n_dropped = _collect_final(items, mode)
    return {'version': SEGMENT_MATCH_VERSION, 'items': items, 'final_lines': final_lines,
            'final_meta': final_meta, 'calls': calls, 'n_asr': len(asr), 'n_cand': len(cd),
            'n_match': sum(1 for x in items if x['act'] == 'match'),
            'n_multi': sum(1 for x in items if x['act'] == 'multi'),
            'n_multi_lines': sum(len(x.get('segments') or []) for x in items if x['act'] == 'multi'),
            'n_skip': sum(1 for x in items if x['act'] == 'skip'),
            'n_asr_only': sum(1 for x in items if x['act'] == 'asr_only'),
            'n_uncertain': sum(1 for x in items if x['act'] == 'uncertain'),
            'n_dup_adjacent': dedup_state['n_dup'], 'n_dropped_dup': n_dropped,
            'dedup': {'mode': mode, 'adjacent_dup_max_gap': max_gap}}


def _load_items_obj(raw: Any):
    """返回 (items_list_or_None, full_obj_or_None)；支持 {"items":[...]} / {"a":[...]} / 顶层列表 / 单条对象。"""
    s = str(raw or '').strip()
    if not s:
        return None, None
    # Try direct array first after stripping fences/think
    import re as _re
    t = _re.sub(r'<think>.*?</think>', '', s, flags=_re.S | _re.I).strip()
    t = _re.sub(r'^```(?:json)?\s*|\s*```$', '', t, flags=_re.I | _re.S).strip()
    for candidate in (t,):
        try:
            v = json.loads(candidate)  # 修复：生产原为未定义的 _json.loads（顶层数组只解析到首条）
            if isinstance(v, list):
                return v, {'items': v}
            if isinstance(v, dict):
                if isinstance(v.get('items'), list):
                    return v.get('items'), v
                if isinstance(v.get('a'), list):
                    return v.get('a'), v
                if 's' in v or 'id' in v or 'act' in v:
                    return [v], v
                return None, v
        except Exception:
            pass
    obj = _extract_json_obj(t)
    if isinstance(obj, dict):
        if isinstance(obj.get('items'), list):
            return obj.get('items'), obj
        if isinstance(obj.get('a'), list):
            return obj.get('a'), obj
        if 's' in obj or 'id' in obj or 'act' in obj:
            return [obj], obj
    return None, obj


def build_window_prompt(asr_window: List[Dict[str, Any]], cands: List[Dict[str, Any]], prev_line_id: str = '',
                        max_cand_chars: int = 0, cursor: int = 0) -> Dict[str, Any]:
    shown = _candidate_window(cands, cursor, max_cand_chars) if max_cand_chars else list(cands)
    alines = []
    for a in asr_window:
        gid = int(a.get('idx', 0)) + 1
        alines.append('S%d [%s-%s] %s' % (gid, a.get('start'), a.get('end'), a.get('text')))
    clines = ['%s: %s' % (x['id'], x['text']) for x in shown]
    prev = ('\n上一窗最后匹配行: %s\n' % prev_line_id) if prev_line_id else ''
    user = ('ASR 连续句子（编号 S1..Sk，可能同音错字/空耳）:\n%s\n%s候选歌词行（编号: 原文，共%d行）:\n%s\n'
            '请逐条输出 JSON：{"items":[{"s":"S编号","id":"L编号","g":"猜的原句","act":"match|multi|skip|asr_only|uncertain","conf":0.0}]}\n'
            '注意：单行 match 时 id 写单个字符串如 "L18"；仅 multi 时 id 写 JSON 数组如 ["L18","L19"]（至少2个不同编号）；'
            '重复唱同一句直接 match 同一个 id，不要写 multi；不要按顺序机械顺排。\n'
            % ('\n'.join(alines), prev, len(shown), '\n'.join(clines)))
    return {'system': _DEFAULT_WINDOW_SYSTEM, 'user': user, 'shown_ids': [x['id'] for x in shown]}


def _parse_id_tokens(raw_id: Any) -> List[str]:
    """把模型给的 id 归一成 L 编号列表；兼容 "[L1,L2]"、["L1","L2"]、"L1、L2"、"L1+L2"、"[L18]"、数字等。"""
    out: List[str] = []

    def _walk(v: Any) -> None:
        if v is None:
            return
        if isinstance(v, (list, tuple)):
            for x in v:
                _walk(x)
            return
        if isinstance(v, bool):
            return
        s = str(v).strip()
        if not s or s.lower() in ('none', 'null'):
            return
        # 剥掉包裹的方括号/圆括号/引号（可能嵌套）
        prev = None
        while prev != s:
            prev = s
            s = s.strip()
            if len(s) >= 2 and s[0] in '[(' and s[-1] in '])':
                s = s[1:-1].strip()
            if len(s) >= 2 and s[0] == s[-1] and s[0] in ('"', "'"):
                s = s[1:-1].strip()
        # 分隔符：逗号/顿号/加号/斜杠/分号/竖线/空白
        for part in re.split(r'[,，、+/;|\\\s]+', s):
            p = part.strip().strip('[]()"\'')
            if not p:
                continue
            nl = _norm_lid(p)
            if nl:
                out.append(nl)

    _walk(raw_id)
    return out


def parse_window_response(raw: Any, expected_sids: Sequence[str], allowed_ids: Sequence[str]) -> Dict[str, Dict[str, Any]]:
    """解析一个窗口的响应；返回 {sid: parsed_item}；缺失/坏输出补 uncertain，不抛异常。

    兼容模型常见的 id 形态：单字符串 "L18"、JSON 数组 ["L18","L19"]、
    字符串化数组 "[L1,L2]"/"[L18]"、顿号/加号/逗号分隔；multi 只含 1 个合法 id 时降级为 match，
    重复 id 去重后按剩余数量降级；坏项只影响该条，不污染整窗。
    """
    allowed = set(str(x) for x in allowed_ids or [])
    items, obj = _load_items_obj(raw)
    out: Dict[str, Dict[str, Any]] = {}
    if not items:
        return {str(sid): {'id': None, 'g': '', 'act': 'uncertain', 'conf': 0.0, 'raw_ok': False, 'reason': 'json_parse_failed'} for sid in expected_sids}
    for it in items:
        if not isinstance(it, dict):
            continue
        sid = it.get('s', it.get('sid', it.get('segment', it.get('asr'))))
        if sid is None:
            continue
        sid = str(sid).strip()
        if sid.isdigit():
            sid = 'S' + sid
        elif sid.startswith('s'):
            sid = 'S' + sid[1:]
        if sid in out:
            continue  # duplicate segment item: keep first
        act = str(it.get('act', it.get('action', 'match')) or 'match').strip().lower()
        act = {'match': 'match', 'multi': 'multi', 'multi_line': 'multi', 'split': 'multi', 'split_merge': 'multi',
               'skip': 'skip', 'asr_only': 'asr_only', 'asronly': 'asr_only', 'uncertain': 'uncertain',
               'none': 'skip', 'null': 'skip', '': 'match'}.get(act, act)
        raw_id = it.get('id', it.get('l', it.get('line_id', it.get('line'))))
        ids = _parse_id_tokens(raw_id)
        # 去重保序
        seen_ids = set()
        dedup_ids: List[str] = []
        for x in ids:
            if x not in seen_ids:
                seen_ids.add(x)
                dedup_ids.append(x)
        ids = dedup_ids
        g = str(it.get('g', it.get('guess', it.get('original', ''))) or '')
        try:
            conf = max(0.0, min(1.0, float(it.get('conf', it.get('confidence', 0.0)) or 0.0)))
        except Exception:
            conf = 0.0
        if act in ('skip', 'asr_only', 'uncertain'):
            out[sid] = {'id': None, 'ids': [], 'g': g, 'act': act, 'conf': conf, 'raw_ok': True, 'reason': 'ok'}
            continue
        bad = any(x not in allowed for x in ids)
        if bad:
            reason = 'unknown_or_bad_multi_id' if act == 'multi' else 'unknown_or_missing_id'
            out[sid] = {'id': None, 'ids': [], 'g': g, 'act': 'uncertain', 'conf': conf, 'raw_ok': True, 'reason': reason}
            continue
        if len(ids) >= 2:
            out[sid] = {'id': ids[0], 'ids': ids, 'g': g, 'act': 'multi', 'conf': conf, 'raw_ok': True, 'reason': 'ok'}
        elif len(ids) == 1:
            # act=multi 但只给 1 个合法 id（如 2B 常见）：按单行 match 处理；保留 act 提示来源
            reason = 'ok' if act != 'multi' else 'multi_downgraded_single'
            out[sid] = {'id': ids[0], 'ids': ids, 'g': g, 'act': 'match', 'conf': conf, 'raw_ok': True, 'reason': reason}
        else:
            out[sid] = {'id': None, 'ids': [], 'g': g, 'act': 'uncertain', 'conf': conf, 'raw_ok': True, 'reason': 'unknown_or_missing_id'}
    res = {}
    for sid in expected_sids:
        sid = str(sid)
        res[sid] = out.get(sid) or {'id': None, 'ids': [], 'g': '', 'act': 'uncertain', 'conf': 0.0, 'raw_ok': False, 'reason': 'segment_missing'}
    return res


MECHANICAL_MIN_SEQ_RATE = 0.85
MECHANICAL_MAX_PHON = 0.30
MECHANICAL_MAX_PHON_NON_CJK = 0.12


def alignment_signal(chunk: Sequence[Dict[str, Any]], parsed: Dict[str, Dict[str, Any]],
                     by_id: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    """窗口结果的可信度信号：解析失败率、不确定率、顺排率(seq_rate)、读音相似均值。

    mechanical=True 表示高度疑似“按编号顺序机械顺排”：覆盖率高、相邻匹配编号大多递增 1、
    但 ASR 文本与候选原文读音相似度很低。仅作防护信号，不替代模型判断。
    """
    n = len(chunk or [])
    if n <= 0:
        return {'n': 0, 'resolved_rate': 0.0, 'uncertain_rate': 0.0, 'parse_fail_rate': 0.0,
                'seq_rate': 0.0, 'phon_mean': 0.0, 'mechanical': False}
    pairs = []
    resolved = 0
    uncertain = 0
    parse_fail = 0
    for a in chunk:
        sid = 'S%d' % (int(a.get('idx', 0)) + 1)
        pr = parsed.get(sid) or {}
        act = pr.get('act')
        ids = list(pr.get('ids') or ([pr.get('id')] if pr.get('id') else []))
        if not pr.get('raw_ok', True):
            parse_fail += 1
        if act in ('match', 'multi') and ids:
            resolved += 1
            txt = ' '.join(str((by_id.get(x) or {}).get('text') or '') for x in ids)
            pairs.append((str(a.get('text') or ''), txt, ids))
        elif act == 'uncertain':
            uncertain += 1
    seq_hits = 0
    for i in range(len(pairs) - 1):
        try:
            ai = int(str(pairs[i][2][-1])[1:])
            bi = int(str(pairs[i + 1][2][0])[1:])
            if bi == ai + 1:
                seq_hits += 1
        except Exception:
            pass
    seq_rate = (seq_hits / (len(pairs) - 1)) if len(pairs) >= 2 else 0.0
    phon_mean = (sum(phonetic_similarity(p[0], p[1]) for p in pairs) / len(pairs)) if pairs else 0.0
    resolved_rate = resolved / float(n)
    uncertain_rate = uncertain / float(n)
    parse_fail_rate = parse_fail / float(n)
    # 语言相关阈值：CJK（可借拼音同音）用 0.30；非 CJK（英文/假名，空耳严重时字符相似天然偏低）用更严的 0.12，
    # 避免英文副歌/重复句被误判成机械顺排（真实模型 C05 S57–S64 phon_mean=0.1658）。
    cjk_pairs = sum(1 for _, txt, _ in pairs if _is_cjk_text(txt))
    cjk_dom = bool(pairs and cjk_pairs >= (len(pairs) + 1) // 2)
    mech_thr = MECHANICAL_MAX_PHON if cjk_dom else MECHANICAL_MAX_PHON_NON_CJK
    mechanical = bool(n >= 6 and resolved_rate >= 0.9 and seq_rate >= MECHANICAL_MIN_SEQ_RATE
                      and phon_mean < mech_thr)
    return {'n': n, 'resolved_rate': round(resolved_rate, 4), 'uncertain_rate': round(uncertain_rate, 4),
            'parse_fail_rate': round(parse_fail_rate, 4), 'seq_rate': round(seq_rate, 4),
            'phon_mean': round(phon_mean, 4), 'mech_threshold': mech_thr, 'cjk_dom': cjk_dom,
            'mechanical': mechanical}


def match_asr_windows(asr_lines: Sequence[Any], cands: Sequence[Any],
                      call_fn: Callable[[str, str], str], *,
                      window_segments: int = 1, max_cand_chars: int = 0, min_conf: float = 0.0,
                      allow_asr_only: bool = False,
                      dedup_mode: Any = 'mark',
                      adjacent_dup_max_gap: float = DEFAULT_ADJACENT_DUP_MAX_GAP,
                      mechanical_guard: bool = True, max_split_depth: int = 2,
                      on_result: Optional[Callable[[int, Dict[str, Any]], None]] = None) -> Dict[str, Any]:
    """按模型上下文把 ASR 句子分窗（可 1 句/窗，也可整首一次），每窗一次独立请求；结果按 ASR 时间轴组装。

    multi 拆分（split_segment_time）与相邻重复 dedup(mark/off/drop) 语义与 match_asr_segments 共用；
    dedup 状态跨窗连续（相邻窗交界处的重复也能识别）。
    防护：高度疑似机械顺排时带纠偏提示重试一次；仍失败/JSON 解析失败/大量 uncertain 且窗口>1 时
    自动二分窗口重试（最多 max_split_depth 层），并把仍疑似顺排的窗口标记 mechanical_suspect。
    """
    mode = _normalize_dedup_mode(dedup_mode)
    max_gap = max(0.0, float(adjacent_dup_max_gap))
    asr = _asr_to_list(asr_lines)
    cd = _cand_to_dicts(cands)
    by_id = {x['id']: x for x in cd}
    try:
        wsz = int(window_segments)
    except Exception:
        wsz = 1
    if wsz <= 0 or wsz >= len(asr):
        chunks = [asr] if asr else []
    else:
        chunks = [asr[i:i + wsz] for i in range(0, len(asr), wsz)]
    items: List[Dict[str, Any]] = []
    cursor = 0
    prev_id = ''
    calls = 0
    n_mech_retries = 0
    n_window_splits = 0
    n_mech_suspect = 0
    dedup_state: Dict[str, Any] = {'prev_seg': None, 'seg_no': 0, 'n_dup': 0}

    def _call_prompt(chunk: List[Dict[str, Any]], extra: str = '') -> Dict[str, Any]:
        nonlocal calls
        prompt = build_window_prompt(chunk, cd, prev_line_id=prev_id, max_cand_chars=max_cand_chars, cursor=cursor)
        if extra:
            prompt['user'] = prompt['user'] + extra
        try:
            raw = call_fn(prompt['system'], prompt['user']) or ''
        except Exception:
            raw = ''
        calls += 1
        expected_sids = ['S%d' % (int(a['idx']) + 1) for a in chunk]
        parsed = parse_window_response(raw, expected_sids, prompt.get('shown_ids') or [x['id'] for x in cd])
        return {'prompt': prompt, 'parsed': parsed}

    def _expand_chunk(chunk: List[Dict[str, Any]], prompt: Dict[str, Any], parsed: Dict[str, Dict[str, Any]],
                      suspect: bool = False) -> None:
        nonlocal cursor, prev_id
        for a in chunk:
            sid = 'S%d' % (int(a['idx']) + 1)
            pr = parsed.get(sid) or {'act': 'uncertain', 'id': None, 'ids': [], 'g': '', 'conf': 0.0, 'reason': 'missing'}
            act = pr.get('act') or 'uncertain'
            ids = list(pr.get('ids') or ([pr.get('id')] if pr.get('id') else []))
            reason = pr.get('reason') or ''
            fallback = None
            if act == 'uncertain' or (act in ('match', 'multi') and (pr.get('conf') or 0.0) < float(min_conf or 0.0)):
                shown = [x for x in cd if x['id'] in set(prompt.get('shown_ids') or [x['id'] for x in cd])]
                if shown:
                    best = max(shown, key=lambda x: (phonetic_similarity(a['text'], x['text']), -abs(int(x['id'][1:]) - cursor) if x['id'][1:].isdigit() else 0))
                    fallback = {'id': best['id'], 'score': phonetic_similarity(a['text'], best['text'])}
            expanded: List[Dict[str, Any]] = []
            if act in ('match', 'multi'):
                made = _segments_for_match(act, ids, by_id, a['start'], a['end'])
                if made is None:
                    act = 'uncertain'
                    reason = reason or 'unknown_or_missing_id'
                    expanded.append({'asr_idx': a['idx'], 'asr_text': a['text'], 'start': a.get('start'), 'end': a.get('end'),
                                     'act': 'uncertain', 'id': None, 'ids': [], 'text': str(pr.get('g') or ''),
                                     'g': pr.get('g') or '', 'conf': pr.get('conf', 0.0), 'reason': reason,
                                     'fallback': fallback, 'shown_ids': prompt.get('shown_ids'),
                                     'multi': False, 'segments': [], 'dup_adjacent': False})
                else:
                    segments, item_text = made
                    if segments:
                        for seg in segments:
                            st = round(float(seg['start']), 2)
                            en = round(float(seg['end']), 2) if seg.get('end') is not None else None
                            expanded.append({'asr_idx': a['idx'], 'asr_text': a['text'], 'start': st, 'end': en,
                                             'act': act, 'id': seg.get('id'),
                                             'ids': [seg.get('id')] if seg.get('id') else [],
                                             'text': seg['text'], 'g': pr.get('g') or '',
                                             'conf': pr.get('conf', 0.0), 'reason': reason,
                                             'fallback': fallback, 'shown_ids': prompt.get('shown_ids'),
                                             'multi': len(ids) > 1, 'segments': [seg], 'dup_adjacent': False})
                    else:
                        # 候选行文本为空：保留 item（与生产窗口版一致），不产出 final 行
                        expanded.append({'asr_idx': a['idx'], 'asr_text': a['text'], 'start': a['start'], 'end': a.get('end'),
                                         'act': act, 'id': ids[0] if ids else None, 'ids': list(ids),
                                         'text': item_text, 'g': pr.get('g') or '', 'conf': pr.get('conf', 0.0),
                                         'reason': reason, 'fallback': fallback, 'shown_ids': prompt.get('shown_ids'),
                                         'multi': len(ids) > 1, 'segments': [], 'dup_adjacent': False})
                    if ids:
                        prev_id = ids[-1]
                        cursor = _advance_cursor(cursor, ids)
            else:
                text = ''
                if act == 'asr_only' and allow_asr_only:
                    text = str(pr.get('g') or a['text'] or '').strip()
                segments = [_make_single_segment(None, text, a['start'], a['end'])] if text else []
                expanded.append({'asr_idx': a['idx'], 'asr_text': a['text'], 'start': a.get('start'), 'end': a.get('end'),
                                 'act': act, 'id': None, 'ids': [], 'text': text, 'g': pr.get('g') or '',
                                 'conf': pr.get('conf', 0.0), 'reason': reason, 'fallback': fallback,
                                 'shown_ids': prompt.get('shown_ids'), 'multi': False,
                                 'segments': segments, 'dup_adjacent': False})
            for it in expanded:
                it['mechanical_suspect'] = bool(suspect)
                _annotate_segments(it, it.get('segments') or [], mode, max_gap, dedup_state)
                items.append(it)
                if callable(on_result):
                    try:
                        on_result(it['asr_idx'], it)
                    except Exception:
                        pass

    def _run_chunk(chunk: List[Dict[str, Any]], depth: int = 0, inherited_suspect: bool = False) -> None:
        nonlocal n_mech_retries, n_window_splits, n_mech_suspect
        res = _call_prompt(chunk)
        parsed = res['parsed']
        sig = alignment_signal(chunk, parsed, by_id)
        if mechanical_guard and sig['mechanical'] and not inherited_suspect:
            # 带纠偏提示重试一次（不改变 cursor/prev）
            n_mech_retries += 1
            res2 = _call_prompt(chunk, '\n重要：上一次输出疑似按编号顺序机械顺排。请逐条按读音/语义重新核对，'
                                       '重复副歌允许重复选同一行，不要按 L 编号递增硬排。\n')
            sig2 = alignment_signal(chunk, res2['parsed'], by_id)
            if not sig2['mechanical'] or sig2['phon_mean'] > sig['phon_mean']:
                res, parsed, sig = res2, res2['parsed'], sig2
        suspect_now = bool(sig['mechanical'] or inherited_suspect)
        bad = (sig['parse_fail_rate'] > 0.0 or sig['uncertain_rate'] >= 0.6 or
               (mechanical_guard and sig['mechanical']))
        if bad and len(chunk) > 1 and depth < max_split_depth:
            n_window_splits += 1
            mid = len(chunk) // 2
            _run_chunk(chunk[:mid], depth + 1, inherited_suspect=suspect_now)
            _run_chunk(chunk[mid:], depth + 1, inherited_suspect=suspect_now)
            return
        if suspect_now:
            n_mech_suspect += 1
        _expand_chunk(chunk, res['prompt'], parsed, suspect=suspect_now)

    for chunk in chunks:
        _run_chunk(chunk, 0)
    final_lines, final_meta, n_dropped = _collect_final(items, mode)
    return {'version': SEGMENT_MATCH_VERSION, 'mode': 'window', 'window_segments': int(window_segments), 'items': items,
            'final_lines': final_lines, 'final_meta': final_meta, 'calls': calls, 'n_asr': len(asr), 'n_cand': len(cd),
            'n_match': sum(1 for x in items if x['act'] == 'match'),
            'n_multi': sum(1 for x in items if x['act'] == 'multi'),
            'n_multi_lines': sum(len(x.get('segments') or []) for x in items if x['act'] == 'multi'),
            'n_skip': sum(1 for x in items if x['act'] == 'skip'),
            'n_asr_only': sum(1 for x in items if x['act'] == 'asr_only'),
            'n_uncertain': sum(1 for x in items if x['act'] == 'uncertain'),
            'n_dup_adjacent': dedup_state['n_dup'], 'n_dropped_dup': n_dropped,
            'n_mech_retries': n_mech_retries, 'n_window_splits': n_window_splits,
            'n_mech_suspect': n_mech_suspect,
            'mechanical_guard': bool(mechanical_guard),
            'dedup': {'mode': mode, 'adjacent_dup_max_gap': max_gap}}


__all__ = ['SEGMENT_MATCH_VERSION', 'DEDUP_MODES', 'DEFAULT_ADJACENT_DUP_MAX_GAP',
           'WINDOW_SEGMENTS', 'norm_text', 'phonetic_similarity',
           'build_sentence_prompt', 'parse_sentence_response', 'split_segment_time', 'match_asr_segments',
           'window_for_tier', 'build_window_prompt', 'parse_window_response', 'match_asr_windows',
           'alignment_signal', 'MECHANICAL_MIN_SEQ_RATE', 'MECHANICAL_MAX_PHON', 'MECHANICAL_MAX_PHON_NON_CJK']
