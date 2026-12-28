# -*- coding: utf-8 -*-
"""lyric_align_refine.py — R1 phonetic/character monotonic forced alignment of lyric lines to ASR chars.

生产副本：整理自沙箱 asr_iter/align_lib.py（align_lines_to_asr_chars / align_gt_to_chars 及全部辅助函数、
参数名与默认阈值逐字保留）；文末新增生产封装 retime_lines 与 REFINE_PROFILES（R1 strict: min_sim=0.62,
min_conf=0.35；retime_lines 对非 list 的 lines 视为空输入、异常全部回退原值不抛）。纯 CPU、确定性、无 GT、无网络、无文件写；pypinyin 可选。

General-purpose only; no case ids, no GT. Uses existing ASR char timestamps
([char, start, end]) and output lyric lines (with optional old starts).
"""
import functools
import math
import unicodedata
from collections import defaultdict

try:
    from pypinyin import lazy_pinyin, Style
    _HAS_PINYIN = True
except Exception:  # pragma: no cover
    _HAS_PINYIN = False


def is_cjk(ch):
    o = ord(ch)
    return (0x4e00 <= o <= 0x9fff) or (0x3400 <= o <= 0x4dbf) or (0xf900 <= o <= 0xfaff)


def _latin_norm(ch):
    s = unicodedata.normalize('NFKD', ch)
    s = ''.join(c for c in s if not unicodedata.combining(c))
    return s.lower()


@functools.lru_cache(maxsize=8192)
def char_token(ch):
    """Return (kind, key) for one normalized char, or None if dropped."""
    if not ch:
        return None
    if is_cjk(ch):
        if _HAS_PINYIN:
            py = lazy_pinyin(ch, style=Style.NORMAL, errors='ignore')
            key = py[0] if py else ch
        else:
            key = ch
        return ('zh', key)
    s = _latin_norm(ch)
    s = ''.join(c for c in s if c.isalnum())
    if not s:
        return None
    return ('lat', s)


def tokenize_text(text):
    s = unicodedata.normalize('NFKC', str(text or '')).lower()
    out = []
    for ch in s:
        if not (ch.isalnum() or is_cjk(ch)):
            continue
        tok = char_token(ch)
        if tok:
            out.append((tok[0], tok[1], ch))
    return out


def tokenize_asr_chars(asr_chars):
    """asr_chars: [[char, start, end], ...] -> list of dict tokens."""
    toks = []
    for idx, ent in enumerate(asr_chars or []):
        if not isinstance(ent, (list, tuple)) or len(ent) < 2:
            continue
        ch = str(ent[0] or '')
        try:
            s = float(ent[1])
            e = float(ent[2]) if len(ent) > 2 and ent[2] is not None else s
        except Exception:
            continue
        s = max(0.0, s)
        e = max(s, e)
        for sub in tokenize_text(ch):
            toks.append({
                'kind': sub[0], 'key': sub[1], 'raw': sub[2],
                's': s, 'e': e, 'src_idx': idx,
            })
    # keep stable start ordering but do not reorder equal starts; cache is already monotonic
    return toks


_INITIALS = ('zh', 'ch', 'sh', 'b', 'p', 'm', 'f', 'd', 't', 'n', 'l', 'g', 'k',
             'h', 'j', 'q', 'x', 'r', 'z', 'c', 's', 'y', 'w')
_RHYME_GROUPS = (
    ('in', 'ing', 'ian', 'iang'),
    ('en', 'eng', 'un', 'ong', 'uen'),
    ('an', 'ang', 'uan', 'uang'),
    ('ou', 'uo', 'o', 'ao'),
    ('i', 'v', 'u', 'yu'),
    ('ai', 'ei'),
    ('ie', 'ue', 've'),
    ('ia', 'ua', 'a'),
)


def _initial(syl):
    for p in _INITIALS:
        if syl.startswith(p):
            return p
    return syl[:1] if syl else ''


def _rhyme_group(syl):
    ini = _initial(syl)
    r = syl[len(ini):]
    for gi, group in enumerate(_RHYME_GROUPS):
        if r in group:
            return 'g%d' % gi
    return 'r:' + r


def zh_syllable_sim(a, b):
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    ini_a, ini_b = _initial(a), _initial(b)
    rhy_a, rhy_b = _rhyme_group(a), _rhyme_group(b)
    same_ini = ini_a == ini_b
    same_rhy = rhy_a == rhy_b
    if same_ini and same_rhy:
        return 0.8
    if same_rhy:
        return 0.62
    if same_ini:
        return 0.46
    # light orthographic overlap for latin-ish pinyin (e.g. 'si' vs 'shi' handled above)
    return 0.0


@functools.lru_cache(maxsize=262144)
def token_sim(okind, okey, akind, akey):
    if okind == 'zh' and akind == 'zh':
        return zh_syllable_sim(okey, akey)
    if okind == 'lat' and akind == 'lat':
        if okey == akey:
            return 1.0
        # same normalized letter prefix/suffix is not treated as a match at letter level
        return 0.0
    if okey == akey:
        return 1.0
    return 0.0


def _default_step(kind_seq, matched_pairs, tokens):
    """Default seconds per token from matched pairs in the line, else language prior."""
    if len(matched_pairs) >= 2:
        ps = [p for p, _, _ in matched_pairs]
        ts = [t for _, t, _ in matched_pairs]
        span_p = ps[-1] - ps[0]
        if span_p > 0:
            slope = (ts[-1] - ts[0]) / span_p
            if 0.04 <= slope <= 1.0:
                return slope
    # line-level prior
    kinds = [k for k in kind_seq if k]
    if kinds and all(k == 'lat' for k in kinds):
        return 0.085
    return 0.36


def _split_clusters(matches, kind, max_asr_gap_lat, max_asr_gap_zh,
                    max_out_gap_lat, max_out_gap_zh):
    """Split line-level token matches into locally dense clusters.

    A cluster is broken when the distance in output positions or ASR indices is
    larger than a small threshold. This rejects scattered letter coincidences
    (e.g. 'dime' spread over unrelated Spanish words) while tolerating a few
    misrecognized syllables inside a real phrase.
    """
    if not matches:
        return []
    max_a = max_asr_gap_zh if kind == 'zh' else max_asr_gap_lat
    max_o = max_out_gap_zh if kind == 'zh' else max_out_gap_lat
    clusters = []
    cur = [matches[0]]
    for x in matches[1:]:
        if (x[0] - cur[-1][0] - 1) <= max_o and (x[3] - cur[-1][3] - 1) <= max_a:
            cur.append(x)
        else:
            clusters.append(cur)
            cur = [x]
    clusters.append(cur)
    return clusters


def align_lines_to_asr_chars(lines, asr_chars, old_starts=None, duration=None,
                             min_sim=0.5, gap_out=0.25, gap_asr=0.0,
                             min_conf=0.28, onset_mode='regress',
                             min_matches_short=1, min_matches_ratio=0.34,
                             max_slope=1.0, use_clusters=True,
                             max_asr_gap_lat=1, max_asr_gap_zh=2,
                             max_out_gap_lat=1, max_out_gap_zh=2,
                             max_leading_unmatched=2):
    """Monotonic forced alignment; returns per-line starts and diagnostics.

    Score: skip output token = -gap_out; skip ASR token = -gap_asr;
    match token = sim - min_sim (only sim >= min_sim). Leading/trailing ASR is free.
    After global DP, each line keeps its densest local match cluster; the first
    output token of a line may be unmatched by at most max_leading_unmatched
    tokens (otherwise the line falls back instead of anchoring on a suffix).
    Onset: by default linear extrapolation from matched tokens back to line token 0,
    clamped to a plausible local slope; if first token itself matched, use its start.
    Unanchored lines keep old_starts (if supplied) or interpolate between anchored lines.
    """
    lines = [str(x or '').strip() for x in (lines or [])]
    old_starts = list(old_starts) if old_starts is not None else [None] * len(lines)
    while len(old_starts) < len(lines):
        old_starts.append(None)
    asr_toks = tokenize_asr_chars(asr_chars)

    line_toks = []
    out_toks = []
    for li, line in enumerate(lines):
        toks = tokenize_text(line)
        line_toks.append(toks)
        for pos, tok in enumerate(toks):
            out_toks.append((tok[0], tok[1], tok[2], li, pos))

    n, m = len(out_toks), len(asr_toks)
    result_lines = []

    if n == 0 or m == 0:
        # nothing to align
        for li, line in enumerate(lines):
            st = old_starts[li] if isinstance(old_starts[li], (int, float)) else 0.0
            result_lines.append({
                'line_index': li, 'text': line, 'start': round(float(st), 2),
                'old_start': old_starts[li], 'anchored': False, 'reason': 'empty_tokens',
                'n_tokens': len(line_toks[li]), 'n_matched': 0, 'conf': 0.0,
                'first_match_time': None, 'first_match_pos': None,
            })
        return {'segments': result_lines, 'stats': {
            'n_lines': len(lines), 'n_out_tokens': n, 'n_asr_tokens': m,
            'anchored': 0, 'interpolated': len(lines)}, 'tokens': out_toks, 'asr_tokens': asr_toks}

    # DP rows. back[i][j]: 0 skip output, 1 skip asr, 2 match
    prev = [0.0] * (m + 1)
    back = [bytearray(m + 1) for _ in range(n + 1)]
    neg_inf = -1e18
    for i in range(1, n + 1):
        okind, okey = out_toks[i - 1][0], out_toks[i - 1][1]
        cur = [neg_inf] * (m + 1)
        cur[0] = prev[0] - gap_out
        # back[i][0] = 0 (skip output)
        for j in range(1, m + 1):
            best = prev[j] - gap_out
            bt = 0
            if cur[j - 1] - gap_asr > best + 1e-12:
                best = cur[j - 1] - gap_asr
                bt = 1
            at = asr_toks[j - 1]
            s = token_sim(okind, okey, at['kind'], at['key'])
            if s >= min_sim - 1e-9:
                val = prev[j - 1] + (s - min_sim)
                if val > best + 1e-12:
                    best = val
                    bt = 2
            cur[j] = best
            back[i][j] = bt
        prev = cur

    # backtrack from (n, m); trailing ASR skips are free
    pairs = []  # (out_idx, asr_idx, sim)
    i, j = n, m
    while i > 0:
        if j == 0:
            break
        bt = back[i][j]
        if bt == 2:
            ot = out_toks[i - 1]
            at = asr_toks[j - 1]
            pairs.append((i - 1, j - 1, token_sim(ot[0], ot[1], at['kind'], at['key'])))
            i -= 1
            j -= 1
        elif bt == 1:
            j -= 1
        else:
            i -= 1
    pairs.reverse()

    by_line = defaultdict(list)
    for oi, aj, s in pairs:
        li, pos = out_toks[oi][3], out_toks[oi][4]
        by_line[li].append((pos, asr_toks[aj]['s'], s, aj))

    anchored_starts = {}
    for li, line in enumerate(lines):
        toks = line_toks[li]
        nt = len(toks)
        mt_all = sorted(by_line.get(li, []), key=lambda x: x[0])  # (pos, time, sim, asr_idx)
        line_kind = 'lat' if (nt and all(t[0] == 'lat' for t in toks)) else 'zh'
        clusters = _split_clusters(mt_all, line_kind, max_asr_gap_lat, max_asr_gap_zh,
                                   max_out_gap_lat, max_out_gap_zh) if use_clusters else [mt_all]
        best_cluster = []
        if clusters:
            best_cluster = max(clusters, key=lambda c: (sum(x[2] for x in c), len(c), -c[0][0]))
        mt = best_cluster
        n_match = len(mt)
        conf = sum(x[2] for x in mt) / nt if nt else 0.0
        min_matches = max(2, int(math.ceil(min_matches_ratio * nt))) if nt > 3 else min_matches_short
        if nt >= 2 and nt <= 3:
            min_matches = max(1, min_matches)
        lead_gap_ok = bool(mt) and mt[0][0] <= max_leading_unmatched
        anchored = bool(n_match >= min_matches and conf >= min_conf and lead_gap_ok)
        rec = {
            'line_index': li, 'text': line, 'old_start': old_starts[li],
            'n_tokens': nt, 'n_matched': n_match, 'conf': round(conf, 4),
            'match_positions': [x[0] for x in mt],
            'match_sims': [round(x[2], 3) for x in mt],
            'asr_src_indices': [x[3] for x in mt],
            'first_match_time': round(mt[0][1], 3) if mt else None,
            'first_match_pos': mt[0][0] if mt else None,
            'first_match_sim': round(mt[0][2], 3) if mt else None,
            'last_match_time': round(mt[-1][1], 3) if mt else None,
            'last_match_pos': mt[-1][0] if mt else None,
            'n_clusters': len(clusters), 'raw_n_matched': len(mt_all),
            'anchored': anchored,
            'reason': 'ok' if anchored else (
                'leading_gap' if (mt and not lead_gap_ok) else ('low_conf' if mt else 'no_match')),
        }
        if anchored:
            first_pos, first_t = mt[0][0], mt[0][1]
            if first_pos == 0:
                onset = first_t
                rec['onset_mode'] = 'first_token'
            elif onset_mode == 'first_match':
                onset = first_t
                rec['onset_mode'] = 'first_match'
            else:
                kind_seq = [t[0] for t in toks]
                step = _default_step(kind_seq, [(p, t, s) for p, t, s, _ in mt], toks)
                step = max(0.04, min(max_slope, step))
                onset = first_t - step * first_pos
                # avoid extrapolating before zero; clamp to not exceed first match
                onset = max(0.0, min(first_t, onset))
                rec['onset_mode'] = 'regress'
                rec['step'] = round(step, 4)
            rec['start'] = round(onset, 2)
            anchored_starts[li] = onset
        else:
            rec['start'] = None
            rec['onset_mode'] = None
        result_lines.append(rec)

    # fallback for unanchored lines: keep old start, else interpolate between anchored neighbors
    for li, rec in enumerate(result_lines):
        if rec['start'] is not None:
            continue
        old = old_starts[li]
        if isinstance(old, (int, float)):
            rec['start'] = round(float(old), 2)
            rec['fallback'] = 'old_start'
            continue
        left = [x for x in anchored_starts if x < li]
        right = [x for x in anchored_starts if x > li]
        if left and right:
            l = max(left)
            r = min(right)
            tl, tr = anchored_starts[l], anchored_starts[r]
            val = tl + (tr - tl) * (li - l) / float(r - l) if r > l else tl
            rec['start'] = round(val, 2)
            rec['fallback'] = 'interp'
        elif left:
            l = max(left)
            rec['start'] = round(anchored_starts[l], 2)
            rec['fallback'] = 'left'
        elif right:
            r = min(right)
            rec['start'] = round(anchored_starts[r], 2)
            rec['fallback'] = 'right'
        else:
            rec['start'] = 0.0
            rec['fallback'] = 'zero'

    # enforce monotonic start (no regression); clamp >=0
    prev_t = 0.0
    for rec in result_lines:
        st = float(rec['start'])
        if st < 0:
            st = 0.0
        if st < prev_t:
            st = prev_t
            rec['monotonic_clamped'] = True
        rec['start'] = round(st, 2)
        prev_t = st

    n_anch = sum(1 for x in result_lines if x.get('anchored'))
    return {
        'segments': result_lines,
        'stats': {
            'n_lines': len(lines), 'n_out_tokens': n, 'n_asr_tokens': m,
            'anchored': n_anch, 'interpolated': len(lines) - n_anch,
            'anchor_ratio': round(n_anch / max(1, len(lines)), 4),
        },
        'tokens': out_toks, 'asr_tokens': asr_toks,
    }


def align_gt_to_chars(gt_timed_lines, asr_chars, duration=None, **kw):
    """Diagnostic helper (NOT used for generation): measure raw ASR char onset per GT line."""
    lines = [txt for _, txt in gt_timed_lines]
    # no old starts allowed; lines absent from ASR will fall back to interpolated/zero
    res = align_lines_to_asr_chars(lines, asr_chars, old_starts=None, duration=duration, **kw)
    out = []
    for (t, txt), seg in zip(gt_timed_lines, res['segments']):
        out.append({
            'gt_time': float(t), 'text': txt, 'pred_start': seg['start'],
            'err': round(seg['start'] - float(t), 3),
            'anchored': seg.get('anchored'), 'n_matched': seg.get('n_matched'),
            'n_tokens': seg.get('n_tokens'), 'conf': seg.get('conf'),
            'first_match_time': seg.get('first_match_time'),
            'first_match_pos': seg.get('first_match_pos'),
        })
    return out


# ===================== 生产封装（新增，不改动上方 R1 原始实现） =====================
# R1 最终选型（见 asr_iter/REPORT.md §7）：字符/读音单调强制对齐 + 线性回归起点 + 聚类约束。
REFINE_PROFILES = {
    'default': {},
    'strict': {
        'min_sim': 0.62, 'gap_out': 0.25, 'gap_asr': 0.0, 'min_conf': 0.35,
        'onset_mode': 'regress', 'use_clusters': True, 'max_slope': 0.5,
    },
}
RETIME_MIN_CHARS = 30   # ASR chars 少于该值视为不可靠，跳过重估
RETIME_MIN_ANCHORED = 1  # 至少 1 行锚定才生效


def _norm_chars(asr_chars):
    out = []
    for it in (asr_chars or []):
        try:
            if isinstance(it, dict):
                ch = it.get('char') if it.get('char') is not None else it.get('text')
                s = it.get('start', it.get('t0'))
                e = it.get('end', it.get('t1'))
            elif isinstance(it, (list, tuple)) and len(it) >= 2:
                ch = it[0]
                s = it[1]
                e = it[2] if len(it) > 2 else None
            else:
                continue
            ch = str(ch or '').strip()
            if not ch:
                continue
            s = float(s)
            e = float(e) if e is not None else s + 0.3
            if e < s:
                e = s
            out.append([ch, s, e])
        except Exception:
            continue
    return out


def retime_lines(lines, asr_chars, old_starts=None, duration=None, profile='strict',
                 min_chars=RETIME_MIN_CHARS, min_anchored=RETIME_MIN_ANCHORED, **kw):
    """生产封装：用已有 ASR chars 重估歌词行起点（R1）。纯 CPU、无 GT、无文件写、绝不抛异常。

    lines      : [[start, text], ...] 或 [{'start','text'}, ...]（按显示顺序）
    asr_chars  : [[char, start, end], ...]（如生产缓存 .linewise_asr.json 的 chars，只读）
    old_starts : 可选，显式旧起点（缺省取 lines 的 start）
    duration   : 可选，音频总时长（秒），用于未锚定行插值上限
    profile    : 'strict'（R1 选型，默认）或 'default'（库默认阈值）；kw 可覆盖任意对齐参数
    返回：
        {'applied': bool, 'reason': str, 'lines': [[start,text],...], 'starts': [...],
         'stats': {...}, 'changes': [{'i','old','new','text','anchored','conf'}], 'params': {...}}
    applied=False 时 lines/starts 为原值（异常时同样回退原值）。
    """
    res = {'applied': False, 'reason': '', 'lines': [], 'starts': [], 'stats': {}, 'changes': [], 'params': {}}
    try:
        if isinstance(lines, (str, bytes, dict)):
            lines = []
        orig = []
        for ln in (lines or []):
            try:
                if isinstance(ln, dict):
                    t = round(float(ln.get('start', 0.0)), 2)
                    txt = str(ln.get('text', ''))
                elif isinstance(ln, (list, tuple)) and len(ln) >= 2:
                    t = round(float(ln[0]), 2)
                    txt = str(ln[1])
                elif isinstance(ln, str):
                    t, txt = 0.0, ln
                else:
                    continue
                orig.append([t, txt])
            except Exception:
                continue
        res['lines'] = [list(x) for x in orig]
        res['starts'] = [x[0] for x in orig]
        if not orig:
            res['reason'] = 'no_lines'
            return res
        chars = _norm_chars(asr_chars)
        if len(chars) < int(min_chars):
            res['reason'] = 'asr_chars_too_few'
            res['stats'] = {'n_asr_chars': len(chars), 'min_chars': int(min_chars)}
            return res
        params = dict(REFINE_PROFILES.get(profile or 'strict') or REFINE_PROFILES['strict'])
        params.update(kw or {})
        texts = [x[1] for x in orig]
        starts = [x[0] for x in orig]
        if old_starts is not None:
            try:
                os_ = [round(float(x), 2) for x in old_starts]
                if len(os_) == len(orig):
                    starts = os_
            except Exception:
                pass
        r = align_lines_to_asr_chars(texts, chars, old_starts=starts, duration=duration, **params)
        segs = r.get('segments') or []
        st = r.get('stats') or {}
        res['params'] = dict(params)
        res['stats'] = st
        if len(segs) != len(orig):
            res['reason'] = 'segment_count_mismatch'
            return res
        if int(st.get('anchored') or 0) < int(min_anchored):
            res['reason'] = 'no_anchored'
            return res
        new_lines = []
        changes = []
        for i, sg in enumerate(segs):
            try:
                ns = round(float(sg.get('start', starts[i])), 2)
            except Exception:
                ns = starts[i]
            txt = texts[i]
            new_lines.append([ns, txt])
            if abs(ns - starts[i]) >= 0.005:
                changes.append({'i': i, 'old': starts[i], 'new': ns, 'text': txt,
                                'anchored': bool(sg.get('anchored')), 'conf': sg.get('conf')})
        res['lines'] = new_lines
        res['starts'] = [x[0] for x in new_lines]
        res['changes'] = changes
        res['applied'] = True
        res['reason'] = 'ok'
        return res
    except Exception as e:
        res['applied'] = False
        res['reason'] = 'error:' + type(e).__name__
        return res
