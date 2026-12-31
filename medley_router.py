# -*- coding: utf-8 -*-
"""串烧分流器（W87）：把长视频/串烧分成「完整歌曲串烧」与「剪辑歌曲串烧」两类。

设计目标（纯函数为主、零副作用；只有 classify_item 在需要时会读一次目录，失败自动回退）：
- full_medley（完整歌曲串烧）：每首基本是整首或大段原曲 → 走既有 long_mix 动态拼接 + sung_excerpt 裁剪工作流；
- clip_medley（剪辑歌曲串烧）：单曲被剪短/变速/变调/重排（DJ混音、remix、热单混音、100 首串烧等）
  → 走既有 mashup_lyric 多歌混剪工作流（逐句 ASR 归属原词 + 逐字锚点，不要求整首顺序）。

判定信号（按置信度从高到低）：
1) item['medley_type'] 显式指定（clip/full）；
2) 标题歌曲数 N 与总时长 dur：dur/N <= 95s → 剪辑（每首不足约 1 分半）；>= 130s → 完整；
3) 精确时间轴目录的分段中位时长：<= 85s → 剪辑；>= 110s → 完整；
4) 有序歌单按条数估算均长：<= 80s 且 >=5 首 → 剪辑；
5) 标题关键词（DJ/混音/remix/降调/升key/加速/变速/卡点/慢摇/舞曲/电音/热单/热歌/mashup…）→ 剪辑；
   完整版/原曲/全曲/整首/连唱/live/现场/演唱会/不插电 → 完整；
6) 兜底 → 完整（保持现状，走 long_mix）。
"""
from __future__ import annotations

import re

CLIP_TITLE_RE = re.compile(
    r'(?i)(?:\bdj\b|dj版|dj音乐|dj舞曲|混音|remix|re[-\s]?mix|bootleg|megamix|mashup|降调|升调|升\s*key|'
    r'加速版|变速|倍速|卡点|慢摇|舞曲|电音|热单|热歌|无缝|串烧版|串烧片段|串烧dj)')
FULL_TITLE_RE = re.compile(
    r'(?i)(完整版|完整歌曲|原曲|全曲|整首|连唱|联唱|演唱会|现场版|\blive\b|音乐会|不插电|acoustic|纯享|原唱)')
COUNT_TITLE_RE = re.compile(r'(\d{1,3})\s*(?:首|曲|songs?)', re.I)
# 标题里数字不是歌曲数的情况（如 2026、4K、100% 等由边界与合理区间排除）
CLIP_SYN = ('clip', 'clip_medley', 'edited', 'mix', 'remix')
FULL_SYN = ('full', 'full_medley', 'complete')


def _norm_type(v):
    s = str(v or '').strip().lower()
    if s in CLIP_SYN:
        return 'clip_medley'
    if s in FULL_SYN:
        return 'full_medley'
    return ''


def _median(vals):
    xs = sorted(v for v in vals if v is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2.0


def parse_claimed_count(title):
    """从标题解析「N 首」；返回合理区间 [2,300] 的整数，否则 None。"""
    best = None
    for m in COUNT_TITLE_RE.finditer(str(title or '')):
        try:
            n = int(m.group(1))
        except Exception:
            continue
        if 2 <= n <= 300 and (best is None or n > best):
            best = n
    # W92：书名号串烧标题（《A》《B》《C》… ≥2 个书名号歌名）→ 数量=书名号个数。
    # 该类标题（如「《鸳鸯戏》《探故知》《琵琶行》…」）没有「N 首」字样，
    # 不解析会让长串烧退化为普通剪辑/单曲流程（案例 BV1C5gf6PE7X 曾被单曲硬铺）。
    books = re.findall(r'《[^《》]{1,40}》', str(title or ''))
    uniq_books = {b.strip('《》') for b in books if b.strip('《》')}
    if len(uniq_books) >= 2 and (best is None or len(uniq_books) > best):
        best = min(300, len(uniq_books))
    return best


def classify_item(item, discovery=None, allow_discover=True):
    """分类：返回 {'type': 'clip_medley'|'full_medley', 'signals': [...], 'reason': str, ...}。

    discovery: 可传入 {'segs': [(t_or_None, name), ...], 'mode': 'timed'|'ordered'|'none', 'src': str}
               或 callable(item) -> 该 dict；None 且 allow_discover=True 时调 compilation._discover（读一次目录，失败回退）。
    纯函数路径：allow_discover=False（离线测试/调用方已拿过目录时用 discovery 传入）。
    """
    item = item if isinstance(item, dict) else {}
    explicit = _norm_type(item.get('medley_type'))
    if explicit:
        return {'type': explicit, 'signals': ['explicit'], 'reason': '显式指定 medley_type=%s' % explicit,
                'avg_seg_sec': None, 'seg_count': 0, 'claimed_count': None}

    title = str(item.get('title') or item.get('search_title') or '')
    try:
        dur = float(item.get('page_duration') or item.get('duration') or 0.0)
    except Exception:
        dur = 0.0
    signals = []
    clip_kw = bool(CLIP_TITLE_RE.search(title))
    full_kw = bool(FULL_TITLE_RE.search(title))
    claimed = parse_claimed_count(title)

    # 目录（精确时间轴 / 有序歌单）
    disc = None
    if discovery is not None:
        try:
            disc = discovery(item) if callable(discovery) else discovery
        except Exception:
            disc = None
    elif allow_discover:
        try:
            import compilation as _comp
            segs, mode, src = _comp._discover(item, '')
            disc = {'segs': segs or [], 'mode': mode or 'none', 'src': src or ''}
        except Exception:
            disc = None
    mode = str((disc or {}).get('mode') or 'none')
    segs = list((disc or {}).get('segs') or [])
    seg_count = 0
    avg_seg = None
    seg_durs = []
    if mode == 'timed' and len(segs) >= 2:
        ts = sorted(float(t) for t, _n in segs if t is not None)
        for i, t in enumerate(ts):
            nxt = ts[i + 1] if i + 1 < len(ts) else dur
            if nxt > t + 4.0:
                seg_durs.append((nxt - t) if dur else None)
        seg_durs = [d for d in seg_durs if d and d >= 8.0]
        seg_count = len(ts)
        avg_seg = _median(seg_durs)
        if avg_seg:
            signals.append('timed_median_seg_%.0fs' % avg_seg)
    elif mode == 'ordered' and segs:
        names = [n for _t, n in segs if n]
        seg_count = len(names)
        if seg_count >= 4 and dur > 0:
            avg_seg = dur / float(seg_count)
            signals.append('ordered_avg_seg_%.0fs' % avg_seg)
    if claimed and dur > 0:
        per_song = dur / float(claimed)
        signals.append('title_count_%d_avg_%.0fs' % (claimed, per_song))
    else:
        per_song = None

    # 1) 精确时间轴中位段长
    if avg_seg is not None and mode == 'timed':
        if avg_seg <= 85.0 and seg_count >= 4:
            return {'type': 'clip_medley', 'signals': signals + ['timed_short_segments'],
                    'reason': '时间轴分段中位 %.0fs（%d 段）≤85s，按剪辑串烧处理' % (avg_seg, seg_count),
                    'avg_seg_sec': avg_seg, 'seg_count': seg_count, 'claimed_count': claimed}
        if avg_seg >= 110.0 and seg_count >= 3:
            return {'type': 'full_medley', 'signals': signals + ['timed_full_segments'],
                    'reason': '时间轴分段中位 %.0fs（%d 段）≥110s，按完整歌曲串烧处理' % (avg_seg, seg_count),
                    'avg_seg_sec': avg_seg, 'seg_count': seg_count, 'claimed_count': claimed}
    # 2) 标题歌曲数 vs 时长
    if per_song is not None:
        if per_song <= 95.0 and claimed >= 4:
            return {'type': 'clip_medley', 'signals': signals + ['count_short'],
                    'reason': '标题 %d 首 / %.0fs → 均 %.0fs/首 ≤95s，按剪辑串烧处理' % (claimed, dur, per_song),
                    'avg_seg_sec': avg_seg, 'seg_count': seg_count, 'claimed_count': claimed}
        if per_song >= 130.0 and claimed >= 2:
            return {'type': 'full_medley', 'signals': signals + ['count_full'],
                    'reason': '标题 %d 首 / %.0fs → 均 %.0fs/首 ≥130s，按完整歌曲串烧处理' % (claimed, dur, per_song),
                    'avg_seg_sec': avg_seg, 'seg_count': seg_count, 'claimed_count': claimed}
    # 3) 有序歌单均长
    if avg_seg is not None and mode == 'ordered' and avg_seg <= 80.0 and seg_count >= 5:
        if not full_kw:
            return {'type': 'clip_medley', 'signals': signals + ['ordered_short'],
                    'reason': '有序歌单 %d 首 / %.0fs → 均 %.0fs/首 ≤80s，按剪辑串烧处理' % (seg_count, dur, avg_seg),
                    'avg_seg_sec': avg_seg, 'seg_count': seg_count, 'claimed_count': claimed}
    # 4) 标题关键词（剪辑优先；带完整版/live 且不是混音/DJ 时才判完整）
    if clip_kw:
        return {'type': 'clip_medley', 'signals': signals + ['title_clip_kw'],
                'reason': '标题含剪辑/混音关键词（DJ/混音/remix/变速…）',
                'avg_seg_sec': avg_seg, 'seg_count': seg_count, 'claimed_count': claimed}
    if full_kw:
        return {'type': 'full_medley', 'signals': signals + ['title_full_kw'],
                'reason': '标题含完整/现场关键词', 'avg_seg_sec': avg_seg, 'seg_count': seg_count,
                'claimed_count': claimed}
    # 5) 兜底：完整（保持现状 long_mix）
    return {'type': 'full_medley', 'signals': signals + ['default'],
            'reason': '无剪辑特征，按完整歌曲串烧/长混剪处理', 'avg_seg_sec': avg_seg,
            'seg_count': seg_count, 'claimed_count': claimed}
