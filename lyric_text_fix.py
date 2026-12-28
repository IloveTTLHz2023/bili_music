# -*- coding: utf-8 -*-
"""lyric_text_fix.py — 候选重排 / 音源版本一致性 / 输出补行与缺口标记 / 截断缓存刷新（vcf-0.1）

生产副本：整理自沙箱 version_candidate_fix/fix_lib.py（函数名、参数、默认阈值与常量逐字保留；仅改文件头说明，并补充退化输入防护：duration 非数值 / 候选非 dict 时不抛异常，正常路径行为不变）。
纯函数、纯确定性、零模型 token、零 GT、无网络、无文件写；仅依赖标准库，pypinyin 可选。
默认不参与现网主流程：由 lyric_new_skill 只读侧车 quality_checks 调用；补行仅在 BM_TEXT_FIX=1 时启用。
覆盖四类失败（选错候选、音源版本冲突、漏行、截断缓存）：

    1) rank_candidates(item, candidates, asr_lines)          -> 候选重排 + 是否值得切换（滞回阈值）
    2) check_version_consistency(item, candidate, asr_lines) -> ok / mismatch（未覆盖且成段重复的长 ASR 句）
    3) repair_output(groups, lines, asr_lines, duration)     -> 只补候选文本内的漏行；无把握则标 gap
    4) check_cache_refresh(asr_lines, duration, cache_meta)  -> 尾部截断 / 300s 封顶 / 头部缺失 -> 刷新一次
    5) recommend(item, candidates, asr_lines, map_obj, chosen_id, cache_meta, lines) -> 汇总建议

输入口径（与生产现有结构兼容）：
    item       : {'title','short_name','duration'}；duration 秒
    candidates : [{'id'|'cid','track_name'|'track','artist','source','lines':[str]|'lyrics':str,
                   'duration_sec'|'dur','heuristic_score','asr_overlap_cov'}]  （按 C1..Cn 顺序）
    asr_lines  : [[t0, text, t1], ...] 或 [{'t0','text','t1'}]
    groups     : [[aids], [lids]]，1 起始索引（与 map_*.json 一致）
    cache_meta : {'source_file','line_count','time_range':[t0,t1]} 可选

文本相似度口径与 ktv_eval 保持一致：norm = NFKC+lower+仅字母数字与 CJK；dice = 2*LCS/(|a|+|b|)，LCS 位并行精确。
"""
import re
import unicodedata

__version__ = 'vcf-0.1'

try:  # 可选依赖：缺失时退化为字形序列（规则仍可运行，精度略降）
    from pypinyin import lazy_pinyin as _lazy_pinyin
    HAS_PINYIN = True
except Exception:  # pragma: no cover
    _lazy_pinyin = None
    HAS_PINYIN = False

# ------------------------------ 参数 ------------------------------
RANK_CFG = {
    'w_glyph': 0.35, 'w_py': 0.65,      # 内容覆盖：字形 + 拼音（拼音抗 ASR 同音错字）
    'nonlyric_free': 0.08,              # 非歌词行占比 <= 8% 不罚（A04/C1 3/38、E01/C1 3/46）
    'nonlyric_slope': 2.0,              # 超出后线性惩罚
    'nonlyric_floor': 0.5,
    'dur_slope': 0.15,                  # |dur_cand - dur_item|/dur_item 线性惩罚（缺时长不罚）
    'neg_token_factor': 0.90,           # 额外“变体”标记（伴奏/降调/0.8x/remix...）每个乘 0.9
    'switch_ratio': 1.10,               # 滞回：新最优分 >= 当前所选 * 1.10 才建议切换
}
NEG_TOKENS = ('伴奏', '纯音乐', '0.8x', '降调', '升调', '加速', '慢摇', '串烧', 'remix')
VERSION_TOKENS = ('dj', 'remix', '弹唱', '降调', '升调', '加速', '慢摇', '女声', '男声', 'live', '现场',
                  '翻唱', 'cover', '伴奏', '纯音乐', '0.8x', '串烧', '版', '抖音', '清唱', '完整',
                  '钢琴', '纯享')

VER_CFG = {
    'seg_cover_sim': 0.45,      # ASR 句与候选任一歌词行的拼音 dice >= 0.45 视为已覆盖
    'partner_sim': 0.70,        # 未覆盖句之间的重复判定阈值
    'long_chars': 10,           # “成句”的最小归一化字数（短语气词/拟声词不计）
    'mismatch_ratio': 0.15,     # 重复长未覆盖时长 / 有效 ASR 总时长 >= 0.15 -> mismatch
    'uncov_noise_ratio': 0.25,  # 未覆盖占比 >= 0.25 且非重复 -> 标 asr_noise（提示 ASR 质量差，不判版本冲突）
}

REPAIR_CFG = {
    'edge_tol': 0.6,            # 括号边界与 ASR 起止的允许误差（秒）
    'bracket_pad': 0.5,         # 括号内查找未映射 ASR 的时间容差
    'degenerate_sec': 0.5,      # 括号宽度小于该值视为退化（无时间信息）
    'head_abs': 8.0, 'head_rel': 0.08,   # 头部缺口：首个 ASR 起点 > max(8s, 8% 时长)
    'high_conf_sim': 0.45,
    'prop_ratio': 2.0,          # 段内某 ASR 句时长 > 2.0*(跨度/行数) -> 视为跨多行，整段合并按字数比例切时
}

CACHE_CFG = {
    'tail_min_ratio': 0.90,     # 已覆盖到 max_t1 / duration < 0.90 -> 尾部未覆盖
    'cap_lo': 294.0, 'cap_hi': 306.0, 'cap_tail_min': 10.0,  # 卡在 ~300s 且尾部仍缺 >10s
    'head_abs': 8.0, 'head_rel': 0.08,
}

# ------------------------------ 基础文本工具 ------------------------------
_CN = ('作词', '作曲', '编曲', '填词', '谱曲', '词曲', '制作人', '音乐制作', '监制', '出品人', '出品', '发行',
       '录音师', '录音室', '录音棚', '混音', '母带', '和声', '吉他', '贝斯', '弦乐', '键盘', '鼓手', '音乐总监',
       '企划', '统筹', '宣传', '封面设计', '封面', '设计', '版权', '未经许可', '原唱', '演唱', '字幕', '翻译',
       '校对', '滚动歌词', '特别支持', '特别鸣谢', '鸣谢', '后期', '剪辑', '制作', '人声', '营销', '制作助理',
       '许可', '录音', '推广', '工作室', '编曲')
_CN_RE = re.compile('|'.join(re.escape(x) for x in _CN))
_EN_RE = re.compile(
    r'\blyrics?\s*by\b|\bcomposed\s*by\b|\bwritten\s*by\b|\bproduced\s*by\b|\barranged\s*by\b'
    r'|\bmixed?\s*by\b|\bmaster(?:ed|ing)?\s*by\b|\brecorded\s*(?:by|at)\b|\brecording\b'
    r'|\bmix(?:ing)?\s*(?:engineer|by|:)?\b|\bmaster(?:ing)?\b|\bproducer\b|\bcover\s*art\b'
    r'|\bdesign(?:ed)?\b|\bstudio\b|\brecords?\b|\bisrc\b|\bop\s*[:：]|\bsp\s*[:：]'
    r'|\bcomposed\b|\bproduced\b|\bartwork\b|\bphotos?\b|\bvideo\b', re.I)
_ROLE_RE = re.compile(r'^\s*[A-Za-z\u4e00-\u9fff ]{1,24}\s*[:：]\s*\S')
_CREDIT_ONLY_RE = re.compile(r'^\s*[A-Za-z0-9 .]{1,16}\s*[:：]\s*$')
# 非歌词 ASR：片头/片尾/电视台/乐器标注/预告/鸣谢等
_ASR_JUNK_RE = re.compile(
    r'zither|harp|yoyo|television|exclusive|we\'ll see|next time|字幕|翻译|预告|次回|优优独播|theme\s*song'
    r'|片头|片尾|鸣谢|赞助|广告', re.I)


def norm(s):
    """与 ktv_eval.norm 同口径：NFKC + lower + 仅字母数字与 CJK。"""
    s = unicodedata.normalize('NFKC', str(s or '')).lower()
    return ''.join(ch for ch in s if ch.isalnum() or '\u4e00' <= ch <= '\u9fff')


def py(s):
    """拼音序列（声母韵母拼接，非 CJK 保留字母数字）；无 pypinyin 时退回 norm。"""
    t = unicodedata.normalize('NFKC', str(s or '')).lower()
    if not HAS_PINYIN:
        return norm(t)
    out = []
    try:
        for w in _lazy_pinyin(t, errors='default'):
            for ch in w:
                if ch.isalnum() or '\u4e00' <= ch <= '\u9fff':
                    out.append(ch)
    except Exception:
        return norm(t)
    return ''.join(out)


def lcs_len(a, b):
    """精确 LCS 长度（位并行），与 ktv_eval.lcs_len_bits 等价。"""
    if not a or not b:
        return 0
    if len(b) > len(a):
        a, b = b, a
    masks = {}
    for i, ch in enumerate(b):
        masks[ch] = masks.get(ch, 0) | (1 << i)
    S = 0
    for ch in a:
        M = masks.get(ch, 0)
        if not M:
            continue
        x = M | S
        S = x & ~(x - ((S << 1) | 1))
    return S.bit_count()


def dice(a, b):
    """2*LCS/(|a|+|b|)，a/b 为已归一化串。"""
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    return 2.0 * lcs_len(a, b) / (len(a) + len(b))


def lcs_cov(target, pool):
    """target 被 pool 作为子序列覆盖的比例（按 target 长度归一）。"""
    if not target or not pool:
        return 0.0
    return lcs_len(target, pool) / float(len(target))


def is_non_lyric_line(s):
    """歌词文件里的制作/版权/角色行（比 ktv_eval.is_non_lyric 多了常见署名词）。"""
    t = unicodedata.normalize('NFKC', str(s or ''))
    if not t.strip():
        return False
    if _CN_RE.search(t):          # 注意：'制作'/'发行'/'出品' 等词在正常歌词中极少整词出现
        return True
    if _EN_RE.search(t):
        return True
    if _ROLE_RE.match(t):
        return True
    if _CREDIT_ONLY_RE.match(t):
        return True
    return False


def is_non_lyric_asr(s):
    """ASR 句是否属于“非歌词”（广告/片尾/乐器/署名）。"""
    t = unicodedata.normalize('NFKC', str(s or ''))
    if not t.strip():
        return True
    if _ASR_JUNK_RE.search(t):
        return True
    if _CN_RE.search(t) and len(norm(t)) <= 12:   # “词曲 李宗盛” 这类短署名
        return True
    return False


def vtokens(s):
    t = unicodedata.normalize('NFKC', str(s or '')).lower()
    return set(tok for tok in VERSION_TOKENS if tok in t)


def _clamp(x, lo, hi):
    return lo if x < lo else (hi if x > hi else x)


def _asr_segments(asr_lines, lyric_only=False):
    """统一 ASR 结构：[{aid,t0,t1,dt,text,norm,py}]；lyric_only 时过滤广告/署名/空行。"""
    out = []
    for i, x in enumerate(asr_lines or []):
        try:
            if isinstance(x, dict):
                t0, t1, text = x.get('t0'), x.get('t1'), x.get('text')
            else:
                t0, text, t1 = x[0], x[1], x[2] if len(x) > 2 else x[0]
            if t0 is None:
                continue
            t0 = float(t0)
            t1 = float(t1) if t1 is not None else t0
        except Exception:
            continue
        text = str(text or '')
        if lyric_only and (is_non_lyric_asr(text) or len(norm(text)) <= 1):
            continue
        out.append({'aid': i + 1, 't0': t0, 't1': max(t0, t1), 'dt': max(0.0, t1 - t0),
                    'text': text, 'norm': norm(text), 'py': py(text)})
    return out


def _cand_lines(cand):
    lines = cand.get('lines')
    if lines is None and cand.get('lyrics') is not None:
        lines = str(cand.get('lyrics')).splitlines()
    return [str(x).strip() for x in (lines or []) if str(x).strip()]


def _cand_id(cand, idx):
    return str(cand.get('cid') or cand.get('id') or ('C%d' % idx))


def _cand_dur(cand):
    for k in ('duration_sec', 'dur', 'duration'):
        v = cand.get(k)
        if v is None:
            continue
        try:
            v = float(v)
            if v > 0:
                return v
        except Exception:
            pass
    return None


def _item_dur(item):
    for k in ('duration', 'duration_sec', 'dur'):
        try:
            v = float((item or {}).get(k) or 0)
            if v > 0:
                return v
        except Exception:
            pass
    return 0.0


# ------------------------------ 1) 候选特征与排序 ------------------------------
def cand_features(item, cand, asr_lines, asr_lyric=None):
    """GT-free 特征：内容覆盖(a2c_g/py) + 时长加权命中 + 候选被 ASR 支持比 + 非歌词占比 + 时长差 + 版本词。"""
    if asr_lyric is None:
        asr_lyric = _asr_segments(asr_lines, lyric_only=True)
    item = item if isinstance(item, dict) else {}
    cand = cand if isinstance(cand, dict) else {}
    lines = _cand_lines(cand)
    lyric = [l for l in lines if not is_non_lyric_line(l)]
    ln = [norm(l) for l in lyric]
    lpy = [py(l) for l in lyric]
    cand_all = ''.join(ln)
    cand_all_py = ''.join(lpy)
    asr_all = ''.join(s['norm'] for s in asr_lyric)
    asr_all_py = ''.join(s['py'] for s in asr_lyric)
    a2c_g = lcs_cov(asr_all, cand_all) if cand_all else 0.0
    a2c_py = lcs_cov(asr_all_py, cand_all_py) if cand_all_py else 0.0
    asr_dur = sum(s['dt'] for s in asr_lyric)
    hit_g = hit_py = 0.0
    for s in asr_lyric:
        bg = max([dice(s['norm'], c) for c in ln], default=0.0) if ln else 0.0
        bp = max([dice(s['py'], c) for c in lpy], default=0.0) if lpy else 0.0
        if bg >= 0.5:
            hit_g += s['dt']
        if bp >= 0.5:
            hit_py += s['dt']
    asr_pys = [s['py'] for s in asr_lyric]
    sup_chars = tot_chars = 0
    for l, n, p in zip(lyric, ln, lpy):
        tot_chars += len(n)
        if asr_pys and max(dice(p, a) for a in asr_pys) >= 0.5:
            sup_chars += len(n)
    sup_ratio = sup_chars / float(max(1, tot_chars))
    nonlyric_rate = 1.0 - len(lyric) / float(max(1, len(lines)))
    dur = _cand_dur(cand)
    idur = _item_dur(item)
    dur_diff = (abs(dur - idur) / idur) if (dur and idur) else None
    itoks = vtokens(item.get('title')) | vtokens(item.get('short_name'))
    ctoks = vtokens(cand.get('track_name') or cand.get('track') or cand.get('title'))
    extra = sorted(ctoks - itoks)
    neg = sorted(t for t in extra if t in NEG_TOKENS)
    return {
        'n_lines': len(lines), 'n_lyric': len(lyric), 'nonlyric_rate': round(nonlyric_rate, 3),
        'a2c_g': round(a2c_g, 4), 'a2c_py': round(a2c_py, 4),
        'dur_hit_g50': round(hit_g / asr_dur, 4) if asr_dur > 0 else None,
        'dur_hit_py50': round(hit_py / asr_dur, 4) if asr_dur > 0 else None,
        'sup_ratio': round(sup_ratio, 3), 'dur': dur, 'dur_diff': round(dur_diff, 3) if dur_diff is not None else None,
        'tokens': sorted(ctoks), 'shared_tokens': sorted(ctoks & itoks), 'extra_tokens': extra, 'neg_tokens': neg,
    }


def cand_score(feat, cfg=None):
    """综合分 = 内容覆盖混合分 * 支持比 * 非歌词因子 * 时长因子 * 负向版本词因子。返回 (score, parts)。"""
    c = dict(RANK_CFG)
    if cfg:
        c.update(cfg)
    mix = c['w_glyph'] * feat['a2c_g'] + c['w_py'] * feat['a2c_py']
    nl_factor = _clamp(1.0 - c['nonlyric_slope'] * max(0.0, feat['nonlyric_rate'] - c['nonlyric_free']),
                       c['nonlyric_floor'], 1.0)
    dur_factor = 1.0 - c['dur_slope'] * min(1.0, feat['dur_diff'] or 0.0)
    tok_factor = c['neg_token_factor'] ** len(feat['neg_tokens'])
    score = mix * max(0.05, feat['sup_ratio']) * nl_factor * dur_factor * tok_factor
    parts = {'mix': round(mix, 4), 'sup_factor': max(0.05, feat['sup_ratio']), 'nl_factor': round(nl_factor, 4),
             'dur_factor': round(dur_factor, 4), 'tok_factor': round(tok_factor, 4)}
    return round(score, 4), parts


def rank_candidates(item, candidates, asr_lines, cfg=None, topk=None):
    """候选重排（GT-free）。返回 {'best','ranked':[{cid,score,parts,feat}],'margin'}。"""
    asr_lyric = _asr_segments(asr_lines, lyric_only=True)
    rows = []
    for idx, cd in enumerate(candidates or [], 1):
        feat = cand_features(item, cd, asr_lines, asr_lyric=asr_lyric)
        sc, parts = cand_score(feat, cfg)
        rows.append({'cid': _cand_id(cd, idx), 'idx': idx, 'score': sc, 'parts': parts, 'feat': feat})
    rows.sort(key=lambda r: (-r['score'], r['idx']))
    best = rows[0] if rows else None
    margin = (rows[0]['score'] / rows[1]['score']) if len(rows) > 1 and rows[1]['score'] > 0 else None
    return {'best': best['cid'] if best else None, 'ranked': rows[:topk] if topk else rows,
            'margin': round(margin, 3) if margin else None, 'n_candidates': len(rows)}


# ------------------------------ 2) 音源版本一致性 ------------------------------
def check_version_consistency(item, candidate, asr_lines, cfg=None):
    """ASR 与候选歌词的版本一致性。

    核心信号：有效 ASR 时长中“未被子序列/拼音匹配覆盖”的部分，若主要由**成句且彼此重复**的长段构成
    （如 C03 的 “Yo no puedo olvidarme de tu boca...” 在 30-48s、81-120s 反复出现），说明音源唱的是另一段/另一版，
    而候选歌词缺这一段 -> mismatch；若未覆盖部分只是零散、互不重复的短句（ASR 噪声，如 A02/A04/C01）-> ok(noise)。
    """
    c = dict(VER_CFG)
    if cfg:
        c.update(cfg)
    segs = _asr_segments(asr_lines, lyric_only=True)
    lines = [l for l in _cand_lines(candidate or {}) if not is_non_lyric_line(l)]
    lpy = [py(l) for l in lines]
    tot = sum(s['dt'] for s in segs)
    if tot <= 0 or not lpy:
        return {'verdict': 'ok', 'uncovered_ratio': 0.0, 'repeated_long_uncovered_ratio': 0.0,
                'long_uncovered_ratio': 0.0, 'flags': ['insufficient_asr' if tot <= 0 else 'no_lyric_lines'],
                'uncovered_segments': [], 'asr_lyric_segments': len(segs), 'asr_lyric_dur': round(tot, 1)}
    for s in segs:
        s['sim'] = max(dice(s['py'], p) for p in lpy)
    unc = [s for s in segs if s['sim'] < c['seg_cover_sim']]
    for s in unc:
        s['partner'] = max([dice(s['py'], o['py']) for o in unc if o is not s], default=0.0)
        s['long'] = len(s['norm']) >= c['long_chars']
    unc_dur = sum(s['dt'] for s in unc)
    long_unc = sum(s['dt'] for s in unc if s['long'])
    long_rep = sum(s['dt'] for s in unc if s['long'] and s['partner'] >= c['partner_sim'])
    unc_ratio = unc_dur / tot
    long_rep_ratio = long_rep / tot
    flags = []
    verdict = 'ok'
    if long_rep_ratio >= c['mismatch_ratio'] and unc_ratio >= c['mismatch_ratio']:
        verdict = 'mismatch'
        flags.append('repeated_long_uncovered')
    elif unc_ratio >= c['uncov_noise_ratio']:
        flags.append('asr_noise_high_uncovered')
    return {
        'verdict': verdict,
        'uncovered_ratio': round(unc_ratio, 3),
        'repeated_long_uncovered_ratio': round(long_rep_ratio, 3),
        'long_uncovered_ratio': round(long_unc / tot, 3),
        'flags': flags,
        'uncovered_segments': [{'aid': s['aid'], 't0': round(s['t0'], 2), 't1': round(s['t1'], 2),
                                'dt': round(s['dt'], 2), 'sim': round(s['sim'], 3), 'partner': round(s['partner'], 3),
                                'text': s['text'][:40]} for s in unc],
        'asr_lyric_segments': len(segs), 'asr_lyric_dur': round(tot, 1),
    }


# ------------------------------ 3) 输出行完整性（补行 / 标缺口） ------------------------------
def _norm_groups(groups, n_asr, n_lines):
    out = []
    for g in (groups or []):
        if not (isinstance(g, (list, tuple)) and len(g) == 2):
            continue
        try:
            aids = [int(x) for x in (g[0] or [])]
            lids = [int(x) for x in (g[1] or [])]
        except Exception:
            continue
        if not aids or not lids:
            continue
        if any(a < 1 or a > n_asr for a in aids) or any(l < 1 or l > n_lines for l in lids):
            continue
        out.append((aids, lids))
    return out


def repair_output(groups, lines, asr_lines, duration, version=None, cfg=None):
    """对映射输出做确定性补行/缺口标注。只使用候选自身文本，不生成新文本。

    返回 {'status', 'groups'(补行后的 groups，可直接 materialize), 'fills', 'gaps', 'n_filled', 'n_gap_lines'}。
    规则（保守）：
      - version['verdict']=='mismatch' -> 整个输出不补行（status='blocked_version_mismatch'），只标 gap；
      - 对每段未使用候选行（连续区间 lo..hi）求时间括号 [t_lo, t_hi]，取其内未映射的**有效 ASR 句** U；
      - 括号退化（宽 < 0.5s）或无 U -> gap；
      - 头部缺口（首 ASR 起点 > max(8s, 8% 时长)）或 U 不贴括号边界（误差 > 0.6s）-> gap（位置不可信，不硬塞）；
      - 仅当 |U| == 行数 时逐行按时间锚定补入（与 GT 时间天然对齐）；否则 gap（reason=count_mismatch）。
    """
    c = dict(REPAIR_CFG)
    if cfg:
        c.update(cfg)
    lines = [str(x).strip() for x in (lines or [])]
    all_asr = _asr_segments(asr_lines, lyric_only=False)
    lyric_asr = _asr_segments(asr_lines, lyric_only=True)
    junk_aids = set(s['aid'] for s in all_asr) - set(s['aid'] for s in lyric_asr)
    all_by_aid = {s['aid']: s for s in all_asr}
    n_asr, n_lines = len(asr_lines or []), len(lines)
    grp = _norm_groups(groups, n_asr, n_lines)
    asr_end = max([s['t1'] for s in all_asr], default=0.0)
    try:
        dur = float(duration) if duration else asr_end
    except (TypeError, ValueError):
        dur = asr_end

    used_l, used_a = set(), set()
    for aids, lids in grp:
        used_a.update(aids)
        used_l.update(lids)

    blocked = bool(version and version.get('verdict') == 'mismatch')
    fills, gaps, fill_groups = [], [], []
    new_groups = []
    for aids, lids in grp:
        new_groups.append((list(aids), list(lids)))

    # 每行 -> 出现它的 group 时间（用于括号）
    def _gtime(aids):
        segs = [all_by_aid[a] for a in aids if a in all_by_aid]
        if not segs:
            return None
        return min(s['t0'] for s in segs), max(s['t1'] for s in segs)

    lid_span = {}
    for aids, lids in grp:
        gt = _gtime(aids)
        if gt is None:
            continue
        for l in lids:
            if l in lid_span:
                lid_span[l] = (min(lid_span[l][0], gt[0]), max(lid_span[l][1], gt[1]))
            else:
                lid_span[l] = gt

    i = 1
    while i <= n_lines:
        if i in used_l:
            i += 1
            continue
        j = i
        while j <= n_lines and j not in used_l:
            j += 1
        lo, hi, n = i, j - 1, j - i
        prev_used = max([x for x in used_l if x < lo], default=None)
        next_used = min([x for x in used_l if x >= hi + 1], default=None)
        if prev_used is not None and prev_used in lid_span:
            t_lo = lid_span[prev_used][1]
        else:
            t_lo = 0.0
        if next_used is not None and next_used in lid_span:
            t_hi = lid_span[next_used][0]
        else:
            t_hi = max(dur, asr_end) if prev_used is not None else max(asr_end, 0.0)
        if next_used is None and duration:
            t_hi = max(t_hi, dur)
        rec = {'lo': lo, 'hi': hi, 'n': n, 'prev_used': prev_used, 'next_used': next_used,
               'bracket': [round(t_lo, 2), round(t_hi, 2)], 'u_n': 0, 'aids': []}
        # 括号内未映射且有效的 ASR
        U = []
        for s in lyric_asr:
            if s['aid'] in used_a:
                continue
            if s['t0'] >= t_lo - c['bracket_pad'] and s['t1'] <= t_hi + c['bracket_pad']:
                U.append(s)
        # 括号内属于非歌词/广告的未映射 ASR（用于判断是否只是广告噪声）
        junk_in = [a for a in junk_aids if a not in used_a and a in all_by_aid
                   and all_by_aid[a]['t0'] >= t_lo - c['bracket_pad'] and all_by_aid[a]['t1'] <= t_hi + c['bracket_pad']]
        rec['u_n'] = len(U)
        rec['aids'] = [s['aid'] for s in U]
        rec['junk_asr_in_bracket'] = len(junk_in)
        rec['lines'] = list(range(lo, hi + 1))

        def _gap(reason, hint=None, conf='none'):
            rec['reason'] = reason
            rec['conf'] = conf
            rec['hint'] = hint
            gaps.append(rec)

        if blocked:
            _gap('version_mismatch', 'do_not_fill_reselect_or_abstain')
        elif t_hi - t_lo < c['degenerate_sec']:
            _gap('degenerate_bracket', 'refresh_asr_then_retry' if next_used is None else None)
        elif not U:
            _gap('no_asr_in_bracket', 'refresh_asr_then_retry' if (next_used is None and duration and asr_end < duration - 10) else None)
        else:
            u_t0 = min(s['t0'] for s in U)
            u_t1 = max(s['t1'] for s in U)
            head_gap = u_t0 - t_lo
            tail_gap = t_hi - u_t1
            head_tol = max(c['head_abs'], c['head_rel'] * (dur or 0.0))
            if prev_used is None and t_lo <= 0.01 and u_t0 > c['edge_tol'] and u_t0 > head_tol:
                _gap('head_asr_gap', 'asr_missing_head', )
            elif head_gap > c['edge_tol']:
                _gap('bracket_not_tight_head', 'asr_does_not_start_at_bracket')
            elif next_used is not None and tail_gap > c['edge_tol']:
                _gap('bracket_not_tight_tail', 'asr_does_not_fill_bracket')
            elif len(U) != n:
                _gap('count_mismatch', 'u_n=%d!=n=%d' % (len(U), n))
            else:
                sims = []
                for k, s in enumerate(U):
                    ln_py = py(lines[lo - 1 + k])
                    sims.append(dice(ln_py, s['py']))
                mean_sim = sum(sims) / len(sims)
                conf = 'high' if mean_sim >= c['high_conf_sim'] else 'medium'
                span = max(0.01, u_t1 - u_t0)
                durs = [max(0.05, s['dt']) for s in U]
                # 句子时长极不均匀（某句覆盖多行，如 A02 A58=12.3s 覆盖 4 行）-> 整段合并为一组，由下游按字数比例切分时间
                merged = n >= 2 and max(durs) > c['prop_ratio'] * (span / n)
                if merged:
                    lens = [max(1, len(norm(lines[lo - 1 + k]))) for k in range(n)]
                    tot_len = float(sum(lens))
                    cur = u_t0
                    for k in range(n):
                        lid = lo + k
                        dur_k = span * lens[k] / tot_len
                        fills.append({'lid': lid, 'aid': U[k]['aid'], 't0': round(cur, 2), 't1': round(cur + dur_k, 2),
                                      'text': lines[lid - 1], 'sim_py': round(sims[k], 3), 'conf': conf, 'mode': 'prop'})
                        cur += dur_k
                    fill_groups.append(([s['aid'] for s in U], [lo + k for k in range(n)]))
                else:
                    for k, s in enumerate(U):
                        lid = lo + k
                        fills.append({'lid': lid, 'aid': s['aid'], 't0': round(s['t0'], 2), 't1': round(s['t1'], 2),
                                      'text': lines[lid - 1], 'sim_py': round(sims[k], 3), 'conf': conf, 'mode': 'anchor'})
                        fill_groups.append(([s['aid']], [lid]))
        i = j

    new_groups.extend(fill_groups)

    def _gkey(g):
        gt = _gtime(g[0])
        return (gt[0] if gt else 0.0)
    new_groups_sorted = sorted(enumerate(new_groups), key=lambda kv: (_gkey(kv[1]), kv[0]))
    out_groups = [[list(a), list(l)] for _, (a, l) in new_groups_sorted]
    return {
        'status': 'blocked_version_mismatch' if blocked else 'ok',
        'groups': out_groups,
        'fills': fills,
        'gaps': gaps,
        'n_filled': len(fills),
        'n_gap_lines': sum(g['n'] for g in gaps),
    }


# ------------------------------ 4) 截断缓存刷新 ------------------------------
def check_cache_refresh(asr_lines, duration, cache_meta=None):
    """ASR 缓存覆盖检查：尾部未覆盖 / 卡在 ~300s 封顶 / 头部缺失 -> 计划刷新一次（不重复重跑）。"""
    c = dict(CACHE_CFG)
    meta = cache_meta if isinstance(cache_meta, dict) else {}
    segs = _asr_segments(asr_lines, lyric_only=False)
    try:
        dur = float(duration) if duration else 0.0
    except (TypeError, ValueError):
        dur = 0.0
    flags, reasons = [], []
    if segs:
        cov_t0 = min(s['t0'] for s in segs)
        cov_t1 = max(s['t1'] for s in segs)
    else:
        tr = meta.get('time_range') or [None, None]
        try:
            cov_t0, cov_t1 = tr[0], tr[1]
        except (TypeError, IndexError, KeyError):
            cov_t0, cov_t1 = None, None
    try:
        if cov_t0 is not None:
            cov_t0 = float(cov_t0)
        if cov_t1 is not None:
            cov_t1 = float(cov_t1)
    except (TypeError, ValueError):
        cov_t0, cov_t1 = None, None
    if cov_t0 is None or cov_t1 is None:
        ratio = None
        if dur > 20:
            flags.append('asr_empty')
            reasons.append('无 ASR 行但音频时长 %.0fs' % dur)
    else:
        cov_t0, cov_t1 = float(cov_t0), float(cov_t1)
        ratio = (cov_t1 / dur) if dur > 0 else None
        if dur > 0 and cov_t1 < dur * c['tail_min_ratio'] - 1e-6:
            flags.append('tail_uncovered')
            reasons.append('ASR 覆盖到 %.2fs / 音频 %.1fs（%.1f%%），尾部缺 %.1fs' % (
                cov_t1, dur, 100.0 * cov_t1 / dur, dur - cov_t1))
        if c['cap_lo'] <= cov_t1 <= c['cap_hi'] and dur > cov_t1 + c['cap_tail_min']:
            flags.append('cap_300s_suspect')
            reasons.append('ASR 恰停在 %.2fs（≈300s 上限）而音频 %.1fs' % (cov_t1, dur))
        head_lim = max(c['head_abs'], c['head_rel'] * dur) if dur > 0 else c['head_abs']
        if cov_t0 > head_lim:
            flags.append('head_uncovered')
            reasons.append('首个 ASR 起点 %.2fs 晚于 %.1fs（头部 %.1fs 无识别）' % (cov_t0, head_lim, cov_t0))
    need = bool(flags)
    plan = None
    if need:
        plan = {'action': 'refresh_asr_once',
                'key': meta.get('source_file') or meta.get('vid') or meta.get('cache_key') or 'unknown',
                'expected_gain_sec': round(max(0.0, dur - (cov_t1 or 0.0)), 1) if dur else None,
                'dedupe': '同一 key + duration 只刷新一次，成功后覆盖写缓存'}
    return {'need_refresh': need, 'flags': flags, 'reasons': reasons, 'plan': plan,
            'covered_t0': cov_t0, 'covered_t1': cov_t1, 'duration': dur or None,
            'covered_ratio': round(ratio, 3) if ratio is not None else None}


# ------------------------------ 5) 汇总建议 ------------------------------
def recommend(item, candidates, asr_lines, map_obj=None, chosen_id=None, cache_meta=None,
              lines=None, cfg=None):
    """一体化建议：候选重排 + 版本一致性 + 补行/缺口 + 刷新。

    map_obj: {'chosen': 'C1', 'groups': [[aids],[lids]], ...}（map 输出；可为 None 只做排序/一致性）
    lines  : 输出所用候选的歌词行；缺省取 chosen 对应的候选
    """
    item = item or {}
    candidates = list(candidates or [])
    by_id = {}
    for idx, cd in enumerate(candidates, 1):
        by_id[_cand_id(cd, idx)] = cd
    rank = rank_candidates(item, candidates, asr_lines, cfg=cfg)
    if chosen_id is None and map_obj:
        chosen_id = map_obj.get('chosen')
    if chosen_id is None:
        chosen_id = rank['best']
    chosen_cd = by_id.get(str(chosen_id)) or {}
    if lines is None:
        lines = _cand_lines(chosen_cd)
    dur = _item_dur(item)
    ver = check_version_consistency(item, chosen_cd, asr_lines)
    refresh = check_cache_refresh(asr_lines, dur, cache_meta)
    groups = (map_obj or {}).get('groups') or []
    rep = repair_output(groups, lines, asr_lines, dur, version=ver, cfg=cfg)

    sc = {r['cid']: r['score'] for r in rank['ranked']}
    best = rank['best']
    best_score = sc.get(best, 0.0)
    chosen_score = sc.get(str(chosen_id), 0.0)
    ratio = (best_score / chosen_score) if chosen_score > 0 else None
    action, target, why = 'keep', str(chosen_id), []
    if ver['verdict'] == 'mismatch':
        consistent = []
        for cid, s in sorted(sc.items(), key=lambda kv: -kv[1]):
            if cid == str(chosen_id):
                continue
            v2 = check_version_consistency(item, by_id.get(cid, {}), asr_lines)
            if v2['verdict'] == 'ok':
                consistent.append((cid, s, v2))
        action = 'reselect'
        why = ['version_mismatch: 所选候选缺音源中成段重复的段落，输出不可信']
        if consistent:
            target = consistent[0][0]
            why.append('切到与音源一致的最佳候选 %s（分数 %.4f，覆盖缺口 %.1f%% -> %.1f%%）' % (
                target, consistent[0][1], 100 * ver['uncovered_ratio'], 100 * consistent[0][2]['uncovered_ratio']))
        else:
            action, target = 'abstain', None
            why.append('池内无与音源一致的候选：标记 gap/弃权，不硬映射')
    elif best != str(chosen_id) and ratio is not None and ratio >= RANK_CFG['switch_ratio']:
        action, target = 'reselect', best
        why = ['内容覆盖更优：%s 分 %.4f >= 当前 %s 分 %.4f 的 %.2f 倍' % (best, best_score, chosen_id, chosen_score, ratio)]
    return {
        'lib_version': __version__,
        'chosen': str(chosen_id), 'action': action, 'target_cid': target, 'why': why,
        'switch_ratio': round(ratio, 3) if ratio is not None else None,
        'rank': {'best': best, 'margin': rank['margin'],
                 'top': [{'cid': r['cid'], 'score': r['score'], 'parts': r['parts']} for r in rank['ranked'][:3]]},
        'version': ver,
        'refresh': refresh,
        'repair': {'status': rep['status'], 'n_filled': rep['n_filled'], 'n_gap_lines': rep['n_gap_lines'],
                   'fills': [{'lid': f['lid'], 'aid': f['aid'], 't0': f['t0'], 't1': f['t1'], 'conf': f['conf'], 'mode': f.get('mode')} for f in rep['fills']],
                   'gaps': [{'lo': g['lo'], 'hi': g['hi'], 'n': g['n'], 'reason': g['reason'], 'u_n': g['u_n'],
                             'bracket': g['bracket'], 'hint': g.get('hint')} for g in rep['gaps']]},
        'groups': rep['groups'],
        '_repair_full': rep,
    }
