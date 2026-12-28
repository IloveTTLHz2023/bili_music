# -*- coding: utf-8 -*-
"""大模型 + 全量 ASR 对齐：原型库（独立实现，只读输入，不依赖/不修改生产代码）。

流程阶段（对应 DESIGN_REPORT.md）:
  A 候选初筛      : rank_candidates()            —— 廉价字符/顺序打分，只产出候选短名单
  B ASR 全量转写  : parse_asr_lines()            —— 保留每段 [start,end,text]，不抽样不截断
  C LLM 语义对齐  : SYSTEM_PROMPT / build_user_prompt() / make_window() / parse_and_validate()
  D 确定性生成    : materialize_final_lines()    —— 只用原版文本 + ASR 时间轴，零编造
  E 质量门        : quality_gate()               —— 覆盖率/未知段/时间轴/顺序/空结果
  F 触发与回退    : extract_features() / decide_trigger() / run_full_pipeline()
  测试辅助        : oracle_alignment() / evaluate_final() / char_metrics()

对齐输出 schema（严格 JSON，模型只许引用输入里的 id，禁止写任何歌词文本）:
  {"v":1, "c":"C2", "a":[
      {"s":"S1","act":"skip","why":"伴奏标签"},
      {"s":"S2","act":"match","l":["L8"]},
      {"s":"S3","act":"split","l":["L9","L10"],"conf":0.9},
      {"s":"S4","act":"merge","l":["L10"]},
      {"s":"S5","act":"repeat","l":["L3"],"conf":0.8},
      {"s":"S6","act":"asr_only"},
      {"s":"S7","act":"uncertain","conf":0.3}
  ]}
  act 语义:
    match    : 1 ASR 段 -> 1 行原版歌词
    split    : 1 ASR 段 -> N>=2 行原版歌词（ASR 把多句并成一段）
    merge    : 本段是上一段最后一行歌词的延续（一句跨多段 ASR），l 必须是上一行 id
    repeat   : 再次唱到之前已用过的行（副歌重复/重唱），生成新的时间行
    asr_only : 这段确实在唱，但原版歌词里没有对应行（候选缺句/ad-lib/不同版本）
    skip     : 非歌词（伴奏标签/制作名单/报幕/闲聊/片尾/噪声）
    uncertain: 拿不准（默认丢弃并计入质量门未知率）
  另支持整窗放弃: {"c": null, "abstain": true, "why": "..."}（候选明显不是本视频版本）
"""
import bisect
import difflib
import json
import os
import re
import time
import unicodedata
from collections import Counter, defaultdict

VERSION = 'asr_align_proto_v1'

DATASET_DEFAULT = r'C:/Users/user/Documents/Trae-CN/temp_20261223_01/wave44_out/llm_eval/dataset/cases.jsonl'
BENCH_DEFAULT = r'C:/Users/user/WorkBuddy/2026-11-28-18-17-19/bili_music/lyrics_regression/bench_small_models_20261227'

ACTIONS = ('match', 'split', 'merge', 'repeat', 'asr_only', 'skip', 'uncertain')
SINGING_ACTIONS = ('match', 'split', 'merge', 'repeat', 'asr_only', 'uncertain')
MATCHED_ACTIONS = ('match', 'split', 'merge', 'repeat')

ACT_ALIASES = {
    'match': 'match', 'hit': 'match', 'ok': 'match', 'one': 'match', 'single': 'match',
    'split': 'split', 'multi': 'split', 'multi_line': 'split',
    'merge': 'merge', 'continue': 'merge', 'cont': 'merge', 'continuation': 'merge',
    'repeat': 'repeat', 'dup': 'repeat', 'replay': 'repeat', 'again': 'repeat',
    'asr_only': 'asr_only', 'asronly': 'asr_only', 'asr': 'asr_only', 'only': 'asr_only',
    'unknown': 'asr_only', 'unmatched': 'asr_only', 'no_lyric': 'asr_only',
    'skip': 'skip', 'drop': 'skip', 'noise': 'skip', 'none': 'skip', 'ignore': 'skip', 'bgm': 'skip',
    'uncertain': 'uncertain', 'unsure': 'uncertain', '?': 'uncertain', 'unclear': 'uncertain',
}

ALLOWED_TOP_KEYS = {'v', 'c', 'a', 'why', 'abstain'}
ALLOWED_ITEM_KEYS = {'s', 'act', 'l', 'conf', 'why', 'note'}
FORBIDDEN_TEXT_KEYS = {'text', 'txt', 'line', 'lines', 'lyric', 'lyrics', 'str', 'content', 'words', 'word', 'song', 'raw'}

# 明显的非歌词行（候选歌词里的制作信息）—— 仅用于打 [非歌词] 标记，模型可见；校验器禁止引用这些 id
META_LINE_RE = re.compile(
    r'(作词|作曲|编曲|填词|制作人|制作|监制|出品|发行|混音|母带|录音|和声|配唱|企划|统筹|策划|文案|宣发|封面|'
    r'OP\s*[:：]|SP\s*[:：]|Produced|Written\s+by|Composed|Lyrics?\s*(by|:)|Arranger|Mixing|Mastering|'
    r'Recorded|Vocals?\s*(by|:)|混音母带|录音室|音乐作品已获得|正版授权|已通过|腾讯音乐|'
    r'^【[^】]{0,24}】$|^\[[^\]]{0,24}\]$|^@.*@$|^歌曲名|^歌手名)',
    re.IGNORECASE)

# 明显的非歌词 ASR 片段（伴奏标签/片尾/署名）—— 只用于 oracle 构造与特征统计；LLM 仍可自行判断
NOISE_ASR_RE = re.compile(
    r'^(Zither\s+Harp|Piano|Guitar|Music|Instrumental|BGM|Applause|Laughter|Silence|'
    r'优优独播剧场.*|YoYo\s+Television.*|We\'ll\s+see\s+you\s+next\s+time\.?|Thanks?\s+for\s+watching.*|'
    r'作词.*|作曲.*|词曲.*|编曲.*|制作.*|混音.*|母带.*|字幕.*|谢谢观看.*|感谢观看.*)$',
    re.IGNORECASE)

DEFAULT_POLICY = {
    'allow_asr_only': False,   # 默认丢弃 asr_only 段（不把 ASR 错字当歌词显示）
    'emit_uncertain': False,   # 默认丢弃 uncertain 段
    'min_conf': None,          # 若设定，conf 低于该值的 match/split/repeat 也按 low_conf 丢弃
    'drop_meta': True,         # 原版 meta 行永远不出现在最终歌词里
}

GATE_DEFAULT = {
    'min_out_lines': 3,
    'reject_seg_cov': 0.45,
    'review_seg_cov': 0.65,
    'reject_unknown': 0.35,
    'review_unknown': 0.20,
    'review_low_conf': 0.35,
    'low_conf_val': 0.5,
    'max_start_overrun': 6.0,
    # 读音证据（防“S1->L1,S2->L2...”机械顺排/等步长退化输出：全 match、无 split/merge/repeat/skip/asr_only）
    'mech_reject_capture': 0.85,   # 机械模式且读音证据捕获率 < 0.85 -> reject（回退旧流程）
    'mech_review_capture': 0.93,   # 机械模式 0.85~0.93 -> review
    'review_ref_high': 0.75,
    'review_capture_low': 0.55,
    'reject_capture_low': 0.40,    # 非机械模式但读音证据捕获率极低（文本明明能对上却整体错位）-> reject
}


# ---------------------------------------------------------------------------
# 文本规范化 / 指标
# ---------------------------------------------------------------------------
def norm_text(s):
    s = unicodedata.normalize('NFKC', str(s or '')).lower()
    return ''.join(ch for ch in s if ch.isalnum() or '\u4e00' <= ch <= '\u9fff' or '\u3040' <= ch <= '\u30ff')


def norm_lines(lines):
    out = []
    for x in (lines or []):
        t = str(x if not isinstance(x, (list, tuple)) else (x[1] if len(x) > 1 else '')).strip()
        n = norm_text(t)
        if n:
            out.append(n)
    return out


def line_lcs_len(a, b):
    if not a or not b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = [0] * (len(b) + 1)
    for x in a:
        cur = [0]
        for j, y in enumerate(b, 1):
            if x == y:
                cur.append(prev[j - 1] + 1)
            else:
                p = prev[j]
                q = cur[j - 1]
                cur.append(p if p >= q else q)
        prev = cur
    return prev[-1]


def char_metrics(pred_lines, gt_lines):
    """字符级精确 LCS 指标（与基准/rescore 同口径：NFKC 小写，只保留字母数字与中日文字符）。"""
    p = ''.join(norm_lines(pred_lines))
    g = ''.join(norm_lines(gt_lines))
    if not p or not g:
        return {'char_p': 0.0, 'char_r': 0.0, 'char_f1': 0.0, 'char_match': 0, 'pred_chars': len(p), 'gt_chars': len(g)}
    sm = difflib.SequenceMatcher(None, p, g, autojunk=False)
    m = sum(bl.size for bl in sm.get_matching_blocks())
    cp = m / len(p)
    cr = m / len(g)
    cf = 2 * cp * cr / (cp + cr) if (cp + cr) else 0.0
    return {'char_p': round(cp, 4), 'char_r': round(cr, 4), 'char_f1': round(cf, 4),
            'char_match': m, 'pred_chars': len(p), 'gt_chars': len(g)}


def line_metrics(pred_lines, gt_lines):
    a = norm_lines(pred_lines)
    b = norm_lines(gt_lines)
    tp = line_lcs_len(a, b)
    lp = tp / len(a) if a else 0.0
    lr = tp / len(b) if b else 0.0
    lf = 2 * lp * lr / (lp + lr) if (lp + lr) else 0.0
    return {'line_tp': tp, 'missing': max(0, len(b) - tp), 'extra': max(0, len(a) - tp),
            'line_p': round(lp, 4), 'line_r': round(lr, 4), 'line_f1': round(lf, 4),
            'pred_n': len(a), 'gt_n': len(b)}


def _bigrams(ns):
    if len(ns) < 2:
        return Counter([ns]) if ns else Counter()
    return Counter(ns[i:i + 2] for i in range(len(ns) - 1))


def line_sim(a, b):
    """两行文本的字符 bigram Dice 相似度 0~1。"""
    na, nb = norm_text(a), norm_text(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    ca, cb = _bigrams(na), _bigrams(nb)
    inter = sum((ca & cb).values())
    tot = sum(ca.values()) + sum(cb.values())
    return 2.0 * inter / tot if tot else 0.0


def containment(asr_norm, line_norm):
    """原版行有多少比例的 bigram 出现在 ASR 段里（对 ASR 截断/合并较稳）。"""
    if not asr_norm or not line_norm:
        return 0.0
    ca, cb = _bigrams(asr_norm), _bigrams(line_norm)
    tot = sum(cb.values())
    if not tot:
        return 0.0
    inter = sum((ca & cb).values())
    return inter / tot


# ---------------------------------------------------------------------------
# 数据装载
# ---------------------------------------------------------------------------
def load_cases(path=DATASET_DEFAULT):
    cases = [json.loads(l) for l in open(path, encoding='utf-8') if l.strip()]
    return cases


def cases_by_id(path=DATASET_DEFAULT):
    return {c['id']: c for c in load_cases(path)}


def _case_meta(case):
    item = case.get('item') if isinstance(case.get('item'), dict) else {}
    title = item.get('title') or item.get('short_name') or case.get('title') or case.get('id')
    dur = item.get('duration')
    try:
        dur = float(dur) if dur not in (None, '') else None
    except Exception:
        dur = None
    return {'title': str(title), 'duration': dur, 'bvid': item.get('bvid') or case.get('bvid') or case.get('key')}


def load_candidate_pool(case):
    """读取候选池 cache（只读）。返回 {candidate_id: {...}}，保留原始顺序。"""
    cands_info = case.get('candidates') or {}
    cache_path = cands_info.get('cache_path')
    brief = {b['id']: b for b in (cands_info.get('candidate_brief') or []) if isinstance(b, dict) and b.get('id')}
    pool = {}
    # 内联候选池（生产适配用：不落临时文件，直接传候选行；兼容列表/字典两种形态）
    inline = case.get('candidate_pool') or cands_info.get('pool') or cands_info.get('inline') or {}
    if isinstance(inline, dict):
        inline_items = [dict(v, candidate_id=v.get('candidate_id') or k) for k, v in inline.items() if isinstance(v, dict)]
    elif isinstance(inline, (list, tuple)):
        inline_items = [v for v in inline if isinstance(v, dict)]
    else:
        inline_items = []
    for i, c in enumerate(inline_items):
        cid = str(c.get('candidate_id') or c.get('id') or ('C%d' % (i + 1)))
        lines = [str(x).strip() for x in (c.get('lines') or []) if str(x or '').strip()]
        timed = c.get('timed_lines') or c.get('timed')
        if not timed and lines and all(isinstance(x, (list, tuple)) and len(x) >= 2 for x in (c.get('lines') or [])):
            lines = [str(x[1]).strip() for x in (c.get('lines') or []) if str(x[1] if len(x) > 1 else '').strip()]
            timed = [[float(x[0]), str(x[1])] for x in (c.get('lines') or []) if isinstance(x, (list, tuple)) and len(x) >= 2]
        pool[cid] = {
            'candidate_id': cid,
            'source': c.get('source') or '',
            'track': c.get('track_name') or c.get('track') or c.get('title') or '',
            'artist': c.get('artist') or '',
            'duration': c.get('duration_sec', c.get('duration')),
            'lines': lines,
            'timed_lines': timed,
            'asr_overlap_cov': c.get('asr_overlap_cov'),
            'heuristic_score': c.get('heuristic_score'),
        }
    if cache_path and os.path.isfile(cache_path):
        d = json.load(open(cache_path, encoding='utf-8'))
        for i, c in enumerate(d.get('candidates') or []):
            cid = c.get('candidate_id') or ('C%d' % (i + 1))
            lines = [str(x).strip() for x in (c.get('lines') or []) if str(x or '').strip()]
            pool[cid] = {
                'candidate_id': cid,
                'source': c.get('source') or '',
                'track': c.get('track_name') or '',
                'artist': c.get('artist') or '',
                'duration': c.get('duration_sec'),
                'lines': lines,
                'timed_lines': c.get('timed_lines'),
                'asr_overlap_cov': c.get('asr_overlap_cov'),
                'heuristic_score': c.get('heuristic_score'),
            }
    for cid, b in brief.items():
        if cid not in pool:
            pool[cid] = {'candidate_id': cid, 'source': b.get('source') or '', 'track': b.get('track') or '',
                         'artist': b.get('artist') or '', 'duration': None, 'lines': [], 'timed_lines': None,
                         'asr_overlap_cov': None, 'heuristic_score': None}
    return pool


def parse_asr_lines(asr_lines):
    """ASR 行 -> 统一 [{start,end,text}]。输入形态: [start, text] 或 [start, text, end]。"""
    raw = []
    for ln in (asr_lines or []):
        if isinstance(ln, (list, tuple)):
            if len(ln) < 2:
                continue
            try:
                st = float(ln[0])
            except Exception:
                continue
            txt = str(ln[1] or '').strip()
            en = None
            if len(ln) >= 3:
                try:
                    en = float(ln[2])
                except Exception:
                    en = None
            if txt:
                raw.append({'start': st, 'end': en, 'text': txt})
        elif isinstance(ln, dict):
            txt = str(ln.get('text') or '').strip()
            if not txt:
                continue
            try:
                raw.append({'start': float(ln.get('start') or 0.0), 'end': (float(ln['end']) if ln.get('end') is not None else None), 'text': txt})
            except Exception:
                continue
    raw.sort(key=lambda x: x['start'])
    out = []
    for i, s in enumerate(raw):
        en = s['end']
        if en is None or en <= s['start']:
            nxt = raw[i + 1]['start'] if i + 1 < len(raw) else None
            if nxt is not None and nxt > s['start']:
                en = nxt
            else:
                en = s['start'] + max(1.5, min(6.0, 0.12 * len(s['text']) + 0.8))
        out.append({'start': round(float(s['start']), 2), 'end': round(float(en), 2), 'text': s['text']})
    return out


def build_align_input(case, candidate_id):
    """从 case + 候选池构造一次对齐的完整输入（一个候选版本）。"""
    pool = load_candidate_pool(case)
    if candidate_id not in pool:
        raise KeyError('candidate %s not in pool for %s' % (candidate_id, case.get('id')))
    cand = pool[candidate_id]
    lyrics = []
    for i, txt in enumerate(cand['lines']):
        if not txt.strip():
            continue
        lyrics.append({'id': 'L%d' % (len(lyrics) + 1), 'text': txt.strip(),
                       'meta': bool(META_LINE_RE.search(txt.strip())), 'orig_idx': i})
    segs = parse_asr_lines(case.get('asr_lines') or [])
    asr = [{'id': 'S%d' % (k + 1), 'start': s['start'], 'end': s['end'], 'text': s['text']} for k, s in enumerate(segs)]
    meta = _case_meta(case)
    briefs = {}
    for cid, c in pool.items():
        briefs[cid] = {'candidate_id': cid, 'source': c['source'], 'track': c['track'], 'artist': c['artist'],
                       'duration': c['duration'], 'n_lines': len(c['lines'])}
    return {
        'version': VERSION,
        'case_id': case.get('id'),
        'title': meta['title'],
        'duration': meta['duration'],
        'candidate': {'candidate_id': candidate_id, 'source': cand['source'], 'track': cand['track'],
                      'artist': cand['artist'], 'duration': cand['duration'], 'n_lines': len(lyrics)},
        'lyrics': lyrics,
        'asr': asr,
        'candidates': briefs,
    }


# ---------------------------------------------------------------------------
# A. 候选初筛（廉价、确定性、不用 GT）
# ---------------------------------------------------------------------------
def _lis_len(seq):
    """最长非降子序列长度（O(n log n)）。"""
    tails = []
    for x in seq:
        i = bisect.bisect_right(tails, x)
        if i == len(tails):
            tails.append(x)
        else:
            tails[i] = x
    return len(tails)


def rank_candidates(case, pool=None):
    """对候选池做廉价排序：ASR 行对候选行的 best-match 相似度 + 命中行号顺序一致性 + 碎片惩罚。"""
    pool = pool or load_candidate_pool(case)
    segs = parse_asr_lines(case.get('asr_lines') or [])
    asr_norms = [norm_text(s['text']) for s in segs if norm_text(s['text']) and not NOISE_ASR_RE.match(s['text'].strip())]
    out = []
    for cid, c in pool.items():
        lines = c['lines']
        cl = []
        for i, t in enumerate(lines):
            nt = norm_text(t)
            if nt and not META_LINE_RE.search(t):
                cl.append((i, nt, _bigrams(nt)))
        if not cl or not asr_norms:
            out.append({'candidate_id': cid, 'score': 0.0, 'mean_best_sim': 0.0, 'order_ratio': 0.0,
                        'frag_ratio': 1.0, 'n_lines': len(lines)})
            continue
        # 碎片率：极短行占比（web 逐字分词/逐字注音候选）
        frag = sum(1 for _, nt, _ in cl if len(nt) <= 2) / float(len(cl))
        best_idx = []
        sims = []
        for an in asr_norms:
            ab = _bigrams(an)
            bi, bs = -1, 0.0
            for i, nt, cb in cl:
                if not cb:
                    continue
                tot = sum(cb.values())
                inter = sum((ab & cb).values())
                # 以原版行被覆盖比例为主，ASR 行覆盖比例做次项，兼顾合并/拆分
                cov_line = inter / tot if tot else 0.0
                inter2 = sum((ab & cb).values())
                cov_asr = inter2 / max(1, sum(ab.values()))
                s = 0.65 * cov_line + 0.35 * cov_asr
                if s > bs:
                    bi, bs = i, s
            if bi >= 0 and bs > 0.02:
                best_idx.append(bi)
                sims.append(bs)
        if not sims:
            mean_sim, order_ratio = 0.0, 0.0
        else:
            mean_sim = sum(sims) / len(sims)
            order_ratio = _lis_len(best_idx) / float(len(best_idx))
        score = mean_sim * (0.55 + 0.45 * order_ratio) * (1.0 - 0.6 * frag)
        out.append({'candidate_id': cid, 'score': round(score, 4), 'mean_best_sim': round(mean_sim, 4),
                    'order_ratio': round(order_ratio, 4), 'frag_ratio': round(frag, 3),
                    'n_lines': len(lines), 'source': c['source'], 'track': c['track']})
    out.sort(key=lambda x: (-x['score'], x['candidate_id']))
    return out


# ---------------------------------------------------------------------------
# 触发决策（何时跑全栈对齐 / 何时走旧快路径）
# ---------------------------------------------------------------------------
def extract_features(case, pool=None, old_rec=None):
    """抽取触发特征；old_rec 可传旧流程 records[case_id]（含 aligned_segments/align_stats/selected_lines）。"""
    pool = pool or load_candidate_pool(case)
    segs = parse_asr_lines(case.get('asr_lines') or [])
    rank = rank_candidates(case, pool)
    top1 = rank[0] if rank else {'score': 0.0, 'candidate_id': None}
    top2 = rank[1] if len(rank) > 1 else {'score': 0.0}
    margin = float(top1.get('score', 0.0)) - float(top2.get('score', 0.0))
    # 候选重复行比例
    dup_ratio = 0.0
    n_cand_lines = 0
    if top1.get('candidate_id') in pool:
        ns = [norm_text(x) for x in pool[top1['candidate_id']]['lines'] if norm_text(x)]
        n_cand_lines = len(ns)
        if ns:
            dup_ratio = 1.0 - len(set(ns)) / float(len(ns))
    asr_span = (segs[-1]['end'] - segs[0]['start']) if segs else 0.0
    sing_n = sum(1 for s in segs if not NOISE_ASR_RE.match(s['text'].strip()))
    feats = {
        'case_id': case.get('id'),
        'n_asr': len(segs), 'n_asr_singing_like': sing_n,
        'n_cand_lines_top1': n_cand_lines,
        'asr_span_sec': round(asr_span, 1),
        'video_duration': _case_meta(case)['duration'],
        'cand_dup_ratio': round(dup_ratio, 3),
        'top1_cid': top1.get('candidate_id'), 'top1_score': top1.get('score', 0.0),
        'top1_order_ratio': top1.get('order_ratio', 0.0),
        'top1_mean_sim': top1.get('mean_best_sim', 0.0),
        'cand_margin': round(margin, 4),
        'old_anchor_ratio': None, 'old_n_lines': 0, 'old_char_f1_est': None,
    }
    if isinstance(old_rec, dict):
        st = old_rec.get('align_stats') or {}
        if isinstance(st, str):
            try:
                st = json.loads(st)
            except Exception:
                st = {}
        if st.get('anchor_ratio') is not None:
            feats['old_anchor_ratio'] = float(st.get('anchor_ratio') or 0.0)
        sel = old_rec.get('selected_lines') or []
        feats['old_n_lines'] = len(sel)
    return feats


TRIGGER_DEFAULT = {
    'long_song_lines': 45,      # 候选原版行数 >= 45 视为长歌（旧流程常截断在 ~40 行）
    'long_asr_segs': 45,
    'dup_ratio_high': 0.25,     # 重复行比例高（副歌重复/多段重复）
    'old_anchor_low': 0.55,     # 旧对齐锚定率低
    'margin_close': 0.04,       # 首选与次选分数太接近（版本风险）
    'order_low': 0.72,          # 首选顺序一致率低（改序/剪辑/错版风险）
    'fast_min_sim': 0.45,       # 快路径要求首选相似度足够高
}


def decide_trigger(feats, env=None, cfg=None):
    """返回 {mode: 'full_align'|'fast_path'|'defer', reasons, budget}。
    env: {'gaming': bool, 'gpu_free': bool, 'cpu_only': bool, 'model_tier': '1B'|'1.7B'|'2B'|'4B', 'allow_heavy_in_game': bool,
          'p0_locked': bool, 'force_refresh': bool}
    """
    c = dict(TRIGGER_DEFAULT)
    c.update(cfg or {})
    env = dict(env or {})
    reasons = []
    if env.get('p0_locked') and not env.get('force_refresh'):
        return {'mode': 'fast_path', 'reasons': ['p0_locked_candidate'], 'budget': {'windows': 0, 'wall_cap_s': 0}}
    trig = []
    if feats.get('n_cand_lines_top1', 0) >= c['long_song_lines']:
        trig.append('long_song_lines')
    if feats.get('n_asr', 0) >= c['long_asr_segs']:
        trig.append('long_asr')
    if feats.get('cand_dup_ratio', 0.0) >= c['dup_ratio_high']:
        trig.append('high_repeat_ratio')
    if feats.get('old_anchor_ratio') is not None and feats['old_anchor_ratio'] < c['old_anchor_low']:
        trig.append('old_anchor_low')
    if feats.get('cand_margin', 1.0) <= c['margin_close']:
        trig.append('candidate_margin_close')
    if feats.get('top1_order_ratio', 1.0) < c['order_low']:
        trig.append('order_consistency_low')
    if feats.get('old_n_lines', 0) and feats.get('old_n_lines', 0) <= 12 and feats.get('n_asr_singing_like', 0) >= 25:
        trig.append('old_selection_suspiciously_short')
    if feats.get('top1_mean_sim', 0.0) < c['fast_min_sim']:
        trig.append('top1_text_sim_low')
    reasons.extend(trig)
    if not trig:
        return {'mode': 'fast_path', 'reasons': ['no_risk_signals'], 'budget': {'windows': 0, 'wall_cap_s': 0}}
    # 资源策略：游戏/纯 CPU/GPU 忙
    gpu_free = bool(env.get('gpu_free', False))
    gaming = bool(env.get('gaming', False))
    if gaming:
        if gpu_free and env.get('allow_heavy_in_game'):
            return {'mode': 'full_align', 'reasons': reasons + ['gaming_but_gpu_free_optin'],
                    'budget': {'model_tier': '2B', 'max_windows': 3, 'wall_cap_s': 25, 'gpu': True}}
        return {'mode': 'defer', 'reasons': reasons + ['gaming_mode_no_heavy_align'],
                'budget': {'max_windows': 0, 'wall_cap_s': 0}}
    if gpu_free:
        return {'mode': 'full_align', 'reasons': reasons,
                'budget': {'model_tier': env.get('model_tier') or '2B', 'max_windows': 6, 'wall_cap_s': 45, 'gpu': True}}
    # 纯 CPU / 无空闲 GPU：空闲时可用轻量档，长歌限制窗口
    tier = env.get('model_tier') or '1B'
    n_win = max(1, (int(feats.get('n_asr', 0)) + 29) // 30)
    if not env.get('idle', True):
        return {'mode': 'defer', 'reasons': reasons + ['cpu_busy_defer'],
                'budget': {'model_tier': tier, 'max_windows': 0, 'wall_cap_s': 0}}
    if n_win > 4:
        return {'mode': 'defer', 'reasons': reasons + ['too_long_for_cpu_tier'],
                'budget': {'model_tier': tier, 'max_windows': 4, 'wall_cap_s': 80}}
    return {'mode': 'full_align', 'reasons': reasons,
            'budget': {'model_tier': tier, 'max_windows': 4, 'wall_cap_s': 90, 'gpu': False}}


# ---------------------------------------------------------------------------
# C. Prompt 构建
# ---------------------------------------------------------------------------
SYSTEM_PROMPT = (
    '你是歌词对齐引擎。输入是：一段翻唱/剪辑/改词视频的 ASR 识别片段（带 id、起止秒数；常含错字、同音字、漏字、错分词，'
    '一段 ASR 可能把多句原版歌词并在一起），以及一份原版歌词（带 id）。\n'
    '你的工作分三步：\n'
    '1) 逐条读 ASR 片段，先按读音和上下文把它“猜回”成实际在唱的词句（例如把“浪雅月/一人憔悴”猜成“狼牙月/伊人憔悴”，'
    '把“さんざ寝く夜越え”猜成“さんざめく夜越え”）；ASR 一段里挤了多句就拆成多句。\n'
    '2) 把猜出的每句映射到【原版歌词】里同一位置的行 id。\n'
    '3) 按 ASR 的真实顺序，为每个 ASR 片段输出一个对齐动作。\n'
    '动作 act 只有 7 种：\n'
    '- match：这段唱了 1 行原版歌词，l 恰好 1 个 id；\n'
    '- split：这段把 2 行及以上原版歌词并在一起唱了，l 列出 2 个及以上 id（按先后、行号递增）；只有 1 行时必须用 match，不能用 split；\n'
    '- merge：这段只是上一段最后那一行歌词的拖长/延续（同一行跨了多段 ASR），l 只能填上一段用过的那个 id（必须完全相同）；如果这段开始唱新的一行，必须用 match（1 行）或 split（>=2 行），绝对不要用 merge 列新行；\n'
    '- repeat：这段又唱了一次之前已经用过的行（副歌重复/重唱），l 填之前用过的 id；\n'
    '- asr_only：这段确实在唱，但原版歌词里没有对应行（候选缺句 / 即兴 / 不同版本），不带 l；\n'
    '- skip：非歌词（伴奏标签、署名制作名单、报幕、闲聊、片尾、噪声），不带 l；\n'
    '- uncertain：拿不准，不带 l。\n'
    '硬性规则：\n'
    '- 只能引用输入里给出的 id。禁止写任何歌词文本，禁止编造 id，禁止引用不同窗口外的 L id。\n'
    '- 每个 ASR 片段必须且只能出现一次，顺序与输入一致，不能遗漏、重复或截断。\n'
    '- 原版歌词按演唱顺序向前使用；视频可能被剪辑、少唱、多唱、改词、换顺序：只对齐“实际唱到的”内容，没唱到的原版行直接不用。\n'
    '- 翻唱改词、谐音、鬼畜、跨语种请按读音近似匹配；即使错字严重/戏腔/空耳，只要读音近似或语义在附近，优先用 match/split 对齐到最接近的行；不要因为歌词荒诞、粗口或敏感而拒绝对齐，也不要轻易判 asr_only。\n'
    '- 动作硬约束：match 的 l 必须恰好 1 个 id；同一行再次唱到（该 id 之前已出现）必须用 repeat，不能用 match；split 的 l 必须 >=2 个且行号递增；merge 只能填上一段用过的同一 id。\n'
    '- 带 [非歌词] 标记的原版行不要引用。\n'
    '- 如果这份原版歌词与本视频唱的内容整体完全不是同一首歌/同一版本（大面积对不上），输出 {"c":null,"abstain":true,"a":[]}。\n'
    '- 只输出一个 JSON 对象；输出完这个对象后立即结束，不要再输出第二个 JSON，不要解释，不要 Markdown 代码块，不要复述输入。\n'
    '格式示例（id 均为示例假数据，只演示动作写法）：\n'
    '例：ASR 片段 S2[2.0-5.0] 识别为“浪雅月 一人憔悴 我聚悲”、S3[5.0-7.0]“饮尽了风雪”、S4[7.0-9.0]“爱不灭”、S5[9.0-10.0]“嗯嗯”、S6[10.0-12.0]“缘自觉 几番轮回”，'
    '原版 L1|狼牙月 伊人憔悴、L2|我举杯 饮尽了风雪、L3|爱不灭、L4|缘字诀 几番轮回，'
    '则输出：{"c":"C1","a":[{"s":"S2","act":"split","l":["L1","L2"]},{"s":"S3","act":"merge","l":["L2"]},{"s":"S4","act":"match","l":["L3"]},{"s":"S5","act":"asr_only"},{"s":"S6","act":"match","l":["L4"]}]}'
)


def _fmt_lyric(l):
    return '%s|%s%s' % (l['id'], l['text'], ' [非歌词]' if l.get('meta') else '')


def _fmt_seg(s):
    return '%s [%.1f-%.1fs] %s' % (s['id'], s['start'], s['end'], s['text'])


def build_user_prompt(align_input, window=None, feedback=None):
    """构造单窗口 user prompt。window 由 make_window() 产生；None 表示全量单窗口。"""
    c = align_input['candidate']
    lyr_by_id = {l['id']: l for l in align_input['lyrics']}
    segs = align_input['asr']
    if window is None:
        seg_ids = [s['id'] for s in segs]
        lyric_ids = [l['id'] for l in align_input['lyrics']]
        note = '单窗口：覆盖上面列出的全部 S 片段。'
    else:
        seg_ids = window['seg_ids']
        lyric_ids = window['lyric_ids']
        note = window.get('note') or ''
    seg_by_id = {s['id']: s for s in segs}
    parts = []
    head = '【视频】标题：%s' % str(align_input.get('title') or '').strip()
    if align_input.get('duration'):
        head += ' | 视频时长：%ds' % int(round(align_input['duration']))
    if align_input.get('case_id'):
        head += ' | 编号：%s' % align_input['case_id']
    parts.append(head)
    src = (' | 来源：%s' % c['source']) if c.get('source') else ''
    tr = (' | 曲名：%s' % c['track']) if c.get('track') else ''
    ar = (' | 歌手：%s' % str(c['artist'])[:40]) if c.get('artist') else ''
    parts.append('【原版歌词 %s】%s%s%s | 全曲共 %d 行（本窗口给出 %d 个可用 L id；格式：id|文本）'
                 % (c['candidate_id'], src.lstrip(' |'), tr, ar, len(align_input['lyrics']), len(lyric_ids)))
    for lid in lyric_ids:
        parts.append(_fmt_lyric(lyr_by_id[lid]))
    parts.append('')
    parts.append('【ASR 识别片段】本窗口 %d 段（格式：id [起-止秒] 识别文本；按真实演唱顺序排列，可能有错字/合并/截断）' % len(seg_ids))
    for sid in seg_ids:
        parts.append(_fmt_seg(seg_by_id[sid]))
    parts.append('')
    parts.append('【本窗口任务】' + note)
    parts.append('l 只允许使用上面列出的 L id（%s..%s）。每个 S 片段输出一个动作。' % (lyric_ids[0], lyric_ids[-1]))
    o = (window.get('cursor', -1) + 1) if window else 0
    example = ('{"c":"%s","a":[{"s":"%s","act":"skip","why":"伴奏标签"},'
               '{"s":"%s","act":"match","l":["L%d"]},'
               '{"s":"%s","act":"split","l":["L%d","L%d"],"conf":0.9},'
               '{"s":"%s","act":"merge","l":["L%d"]},'
               '{"s":"%s","act":"asr_only"}]}'
               % (c['candidate_id'], seg_ids[0],
                  seg_ids[min(1, len(seg_ids) - 1)], min(o + 1, len(align_input['lyrics'])),
                  seg_ids[min(2, len(seg_ids) - 1)], min(o + 2, len(align_input['lyrics'])), min(o + 3, len(align_input['lyrics'])),
                  seg_ids[min(3, len(seg_ids) - 1)], min(o + 3, len(align_input['lyrics'])),
                  seg_ids[min(4, len(seg_ids) - 1)]))
    parts.append('【输出】只输出一个 JSON 对象（不要代码块）。必须包含本窗口全部 %d 个 S 片段。示例格式：%s' % (len(seg_ids), example))
    parts.append('硬约束：match 恰好 1 个 id；同一行之前已用过再次出现必须用 repeat（不是 match）；split 至少 2 个递增 id；merge 只能填上一段同一 id。')
    if feedback:
        parts.append('【上一次输出不合法，必须修正】' + feedback)
    return '\n'.join(parts).rstrip()


def make_window(align_input, w_idx, n_win, cursor, seg_size=30, lyric_ahead=60, lyric_lookback=30):
    """按 ASR 段窗口 + 当前歌词游标生成窗口（歌词取 [cursor-lookback, cursor+ahead]）。"""
    segs = align_input['asr']
    all_lids = [l['id'] for l in align_input['lyrics']]
    seg_ids = [s['id'] for s in segs[w_idx * seg_size:(w_idx + 1) * seg_size]]
    if n_win == 1:
        lyric_ids = all_lids
        note = '单窗口：覆盖全部 %d 个 S 片段。' % len(seg_ids)
    else:
        lo = max(0, cursor - lyric_lookback)
        hi = min(len(all_lids), cursor + lyric_ahead)
        lyric_ids = all_lids[lo:hi]
        note = ('第 %d/%d 窗口：只对齐 %s..%s（共 %d 段）。前面已经用过 %d 行原版歌词（最后一行是 L%d）；'
                '普通动作(match/split)只能使用 L%d 及其之后的行（严格向后），repeat 可引用已用过的行。'
                % (w_idx + 1, n_win, seg_ids[0], seg_ids[-1], len(seg_ids), max(0, cursor + 1), max(1, cursor + 1), cursor + 2))
    return {'idx': w_idx + 1, 'n': n_win, 'seg_ids': seg_ids, 'lyric_ids': lyric_ids,
            'cursor': cursor, 'note': note}


# ---------------------------------------------------------------------------
# C2. 解析 + 严格校验（防编造 / ID 合法性 / 顺序 / 覆盖）
# ---------------------------------------------------------------------------
def _extract_json_obj(raw):
    """从模型原始输出里提取一个 JSON 对象（容忍代码块围栏/前后闲话）。"""
    if isinstance(raw, dict):
        return raw, None
    s = str(raw or '').strip()
    if not s:
        return None, 'empty_output'
    # 去 <think>...</think>
    s = re.sub(r'<think>.*?</think>', '', s, flags=re.S).strip()
    if s.startswith('```'):
        s = re.sub(r'^```[a-zA-Z]*\s*', '', s)
        s = re.sub(r'\s*```\s*$', '', s).strip()
    if s.startswith('['):
        return None, 'json_not_object:array_top_level'
    try:
        obj = json.loads(s)
        if isinstance(obj, dict):
            return obj, None
        if isinstance(obj, list):
            return None, 'json_not_object:array_top_level'
    except Exception:
        pass
    # 找第一个 { 起的最外层平衡对象
    start = s.find('{')
    if start < 0:
        return None, 'json_not_found'
    depth = 0
    in_str = False
    esc = False
    end = -1
    for i in range(start, len(s)):
        ch = s[i]
        if in_str:
            if esc:
                esc = False
            elif ch == '\\':
                esc = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                end = i
                break
    if end < 0:
        return None, 'json_unbalanced'
    frag = s[start:end + 1]
    try:
        obj = json.loads(frag)
        if isinstance(obj, dict):
            return obj, None
        return None, 'json_not_object'
    except Exception as e:
        return None, 'json_parse_error:%s' % str(e)[:80]


def _norm_ids_field(val, warnings):
    if val is None:
        return []
    if isinstance(val, str):
        warnings.append('l_string_coerced')
        return [val]
    if isinstance(val, int):
        warnings.append('l_int_coerced')
        return ['L%d' % val]
    if isinstance(val, (list, tuple)):
        out = []
        for x in val:
            if isinstance(x, int):
                warnings.append('l_int_coerced')
                out.append('L%d' % x)
            elif isinstance(x, str):
                out.append(x.strip())
            else:
                out.append(x)
        return out
    return val


def parse_and_validate(raw_text, ctx):
    """严格校验模型输出。

    ctx 必填: seg_ids(有序窗口段 id 列表), lyric_index(dict id->int), meta_ids(set),
              allowed_candidates(set), candidate_id, allowed_lyric_ids(set 或 None), cursor(int),
              seen(set), prev_id(str|None), allow_abstain(bool, 默认 True)
    返回: {'ok', 'abstain', 'errors':[{'code','msg','where'}], 'warnings':[...], 'alignment':{'v','c','a'},
           'cursor_out', 'seen_out', 'prev_out', 'stats', 'n_items'}
    """
    res = {'ok': False, 'abstain': False, 'errors': [], 'warnings': [], 'alignment': None,
           'cursor_out': ctx.get('cursor', -1), 'seen_out': set(ctx.get('seen') or set()),
           'prev_out': ctx.get('prev_id'), 'stats': {}, 'n_items': 0}

    def err(code, msg, where=''):
        res['errors'].append({'code': code, 'msg': msg, 'where': where})

    obj, jerr = _extract_json_obj(raw_text)
    if jerr or obj is None:
        err('json_' + str(jerr or 'invalid'), '输出不是合法 JSON 对象：%s' % jerr)
        return res
    if not isinstance(obj, dict):
        err('json_not_object', '顶层不是对象')
        return res
    # 顶层 key 检查（防编造文本字段）
    for k in obj.keys():
        kl = str(k).lower()
        if k not in ALLOWED_TOP_KEYS:
            if kl in FORBIDDEN_TEXT_KEYS:
                err('fabrication_field', '输出包含禁止的文本字段 "%s"' % k, 'top')
            else:
                err('unexpected_top_key', '未知顶层字段 "%s"' % k, 'top')
    seg_ids = list(ctx['seg_ids'])
    lyric_index = ctx.get('lyric_index') or {}
    allowed_lids = ctx.get('allowed_lyric_ids')
    meta_ids = set(ctx.get('meta_ids') or set())
    allowed_cands = set(ctx.get('allowed_candidates') or set())
    cand_id = ctx.get('candidate_id')

    # 放弃/弃答
    c_val = obj.get('c', None)
    a_val = obj.get('a', None)
    if c_val is None or obj.get('abstain') is True:
        if ctx.get('allow_abstain', True) and (a_val in (None, [], ())):
            res['ok'] = True
            res['abstain'] = True
            res['alignment'] = {'v': 1, 'c': None, 'a': [], 'abstain': True}
            res['n_items'] = 0
            return res
        err('bad_abstain', '放弃输出必须 c=null 且 a=[]')
        return res
    if not isinstance(c_val, str) or c_val not in allowed_cands:
        err('bad_candidate', 'c=%r 不在允许的候选 %s 中' % (c_val, sorted(allowed_cands)))
        return res
    if isinstance(a_val, dict):
        err('a_not_list', 'a 必须是数组而不是对象')
        return res
    if not isinstance(a_val, list):
        err('a_missing', '缺少数组字段 a')
        return res

    cursor = int(ctx.get('cursor', -1))
    seen = set(ctx.get('seen') or set())
    prev_id = ctx.get('prev_id')
    items = []
    counts = Counter()

    for pos, raw_it in enumerate(a_val):
        where = 'a[%d]' % pos
        if not isinstance(raw_it, dict):
            err('item_not_object', 'a[%d] 不是对象' % pos, where)
            continue
        for k in raw_it.keys():
            kl = str(k).lower()
            if k not in ALLOWED_ITEM_KEYS:
                if kl in FORBIDDEN_TEXT_KEYS:
                    err('fabrication_field', '对齐项包含禁止的文本字段 "%s"（模型只许引用 id）' % k, where)
                else:
                    err('unexpected_item_key', '对齐项出现未知字段 "%s"' % k, where)
        # s: 段 id
        s_val = raw_it.get('s', raw_it.get('asr', None))
        if isinstance(s_val, int):
            res['warnings'].append('%s:s_int_coerced:%s' % (where, s_val))
            s_val = 'S%d' % s_val
        if not isinstance(s_val, str) or s_val.strip() not in seg_ids:
            err('unknown_seg_id', 's=%r 不在本窗口段 id 中' % (raw_it.get('s'),), where)
            continue
        s_val = s_val.strip()
        # act
        act_raw = raw_it.get('act', None)
        act = ACT_ALIASES.get(str(act_raw).strip().lower()) if act_raw is not None else None
        if act is None:
            err('unknown_action', 'act=%r 不是合法动作（允许：%s）' % (act_raw, ','.join(ACTIONS)), where)
            continue
        if str(act_raw).strip().lower() != act:
            res['warnings'].append('%s:act_normalized:%s->%s' % (where, act_raw, act))
        # l: 行 id 列表
        l_raw = raw_it.get('l', raw_it.get('ids', None))
        ids = _norm_ids_field(l_raw, res['warnings'])
        if not isinstance(ids, list):
            err('l_not_list', 'l 必须是 id 数组', where)
            continue
        bad_ids = [x for x in ids if not isinstance(x, str) or not re.match(r'^L\d+$', x.strip())]
        if bad_ids:
            # 模型在 l 里写了歌词文本/奇怪值 → 直接拒绝（防编造）
            err('fabrication_or_bad_id', 'l 中含非 id 值：%r（模型只许引用 L 开头的 id，禁止写歌词文本）' % bad_ids[:3], where)
            continue
        ids = [x.strip() for x in ids]
        # conf
        conf = raw_it.get('conf', None)
        if conf is not None:
            try:
                conf = float(conf)
                if not (0.0 <= conf <= 1.0):
                    err('conf_range', 'conf=%r 超出 0~1' % conf, where)
                    conf = None
                else:
                    conf = round(conf, 3)
            except Exception:
                err('conf_not_number', 'conf=%r 不是数字' % (raw_it.get('conf'),), where)
                conf = None
        why = raw_it.get('why', raw_it.get('note', ''))
        why = str(why or '')[:40]

        # ---- 动作语义校验 ----
        if act in ('skip', 'asr_only', 'uncertain'):
            if ids:
                err('%s_must_have_no_ids' % act, '%s 动作不能带 l（实际带了 %s）' % (act, ids[:3]), where)
                continue
        elif act == 'match':
            if len(ids) != 1:
                err('match_needs_one_id', 'match 需要且只能带 1 个 L id（若多句请用 split），实际 %d 个' % len(ids), where)
                continue
            idx = lyric_index.get(ids[0])
            if idx is None:
                err('unknown_lyric_id', '未知歌词行 id %s' % ids[0], where)
                continue
            if allowed_lids is not None and ids[0] not in allowed_lids:
                err('lyric_id_outside_window', '%s 不在本窗口允许的 L id 范围' % ids[0], where)
                continue
            if ids[0] in meta_ids:
                err('meta_lyric_id', '%s 是非歌词行（[非歌词]），不能引用' % ids[0], where)
                continue
            if idx <= cursor:
                err('lyric_order_backwards', '%s 回退到已用过的行（上一已用行 L%d）；重复请用 repeat，延续请用 merge' % (ids[0], cursor + 1), where)
                continue
            cursor = idx
            seen.add(ids[0])
            prev_id = ids[0]
        elif act == 'split':
            if len(ids) < 2:
                err('split_needs_multi_ids', 'split 需要 >=2 个 L id（单句请用 match），实际 %d 个' % len(ids), where)
                continue
            idxs = []
            ok = True
            for x in ids:
                idx = lyric_index.get(x)
                if idx is None:
                    err('unknown_lyric_id', '未知歌词行 id %s' % x, where)
                    ok = False
                    break
                if allowed_lids is not None and x not in allowed_lids:
                    err('lyric_id_outside_window', '%s 不在本窗口允许的 L id 范围' % x, where)
                    ok = False
                    break
                if x in meta_ids:
                    err('meta_lyric_id', '%s 是非歌词行（[非歌词]），不能引用' % x, where)
                    ok = False
                    break
                idxs.append((idx, x))
            if not ok:
                continue
            if any(idxs[i][0] >= idxs[i + 1][0] for i in range(len(idxs) - 1)):
                err('split_not_increasing', 'split 的 L id 必须按行号严格递增：%s' % ids, where)
                continue
            if idxs[0][0] <= cursor:
                err('lyric_order_backwards', 'split 首行 %s 回退到已用过的行（上一已用行 L%d）' % (ids[0], cursor + 1), where)
                continue
            cursor = idxs[-1][0]
            seen.update(ids)
            prev_id = ids[-1]
        elif act == 'merge':
            if len(ids) == 1 and prev_id is not None and ids[0] == prev_id:
                # 真正的续接：同一行跨段
                if ids[0] not in lyric_index or (allowed_lids is not None and ids[0] not in allowed_lids):
                    err('lyric_id_outside_window', '%s 不在本窗口允许的 L id 范围' % ids[0], where)
                    continue
            else:
                # 白名单容错：模型把“向后的新行”也写成 merge（常见于小模型，把 merge 当“接着往下合并”用）→
                # 若 l 里全是尚未用过的新行且行号严格递增，就改判为 match/split 并记 warning；其余仍严格报错。
                idxs = []
                ok = True
                for x in ids:
                    idx = lyric_index.get(x)
                    if idx is None:
                        err('unknown_lyric_id', '未知歌词行 id %s' % x, where)
                        ok = False
                        break
                    if allowed_lids is not None and x not in allowed_lids:
                        err('lyric_id_outside_window', '%s 不在本窗口允许的 L id 范围' % x, where)
                        ok = False
                        break
                    if x in meta_ids:
                        err('meta_lyric_id', '%s 是非歌词行（[非歌词]），不能引用' % x, where)
                        ok = False
                        break
                    idxs.append((idx, x))
                if not ok:
                    continue
                all_new = bool(idxs) and idxs[0][0] > cursor
                inc = all(idxs[i][0] < idxs[i + 1][0] for i in range(len(idxs) - 1))
                if all_new and inc:
                    new_act = 'split' if len(idxs) >= 2 else 'match'
                    res['warnings'].append('%s:merge_reclassified_as_%s' % (where, new_act))
                    act = new_act
                    ids = [x for _, x in idxs]
                    cursor = idxs[-1][0]
                    seen.update(ids)
                    prev_id = ids[-1]
                    counts[act] += 1
                    items.append({'s': s_val, 'act': act, 'l': ids, 'conf': conf, 'why': why})
                    continue
                if len(ids) != 1:
                    err('merge_needs_one_id', 'merge 需要且只能带 1 个 L id（且该 id 必须等于上一段最后一行 %s）' % prev_id, where)
                else:
                    err('merge_must_continue_prev', 'merge 的 id=%s 必须等于上一段最后一行（%s）；若是新的一行请用 match/split' % (ids[0], prev_id), where)
                continue
        elif act == 'repeat':
            if len(ids) < 1:
                err('repeat_needs_id', 'repeat 需要至少 1 个 L id', where)
                continue
            ok = True
            for x in ids:
                if x not in lyric_index:
                    err('unknown_lyric_id', '未知歌词行 id %s' % x, where)
                    ok = False
                    break
                if allowed_lids is not None and x not in allowed_lids:
                    err('lyric_id_outside_window', '%s 不在本窗口允许的 L id 范围' % x, where)
                    ok = False
                    break
                if x in meta_ids:
                    err('meta_lyric_id', '%s 是非歌词行' % x, where)
                    ok = False
                    break
                if x not in seen:
                    err('repeat_never_used', 'repeat 引用了从未用过的行 %s' % x, where)
                    ok = False
                    break
            if not ok:
                continue
            seen.update(ids)
            prev_id = ids[-1]
        counts[act] += 1
        items.append({'s': s_val, 'act': act, 'l': ids, 'conf': conf, 'why': why})

    # 片段覆盖与顺序：必须与窗口 seg_ids 完全一致
    got_s = [it['s'] for it in items]
    if got_s != seg_ids:
        missing = [x for x in seg_ids if x not in got_s]
        dup = [k for k, v in Counter(got_s).items() if v > 1]
        extra = [x for x in got_s if x not in seg_ids]
        if missing:
            err('segment_missing', '遗漏了 ASR 片段：%s' % (','.join(missing[:8]) + ('...' if len(missing) > 8 else '')), 'coverage')
        if dup:
            err('segment_duplicate', 'ASR 片段重复出现：%s' % ','.join(dup[:8]), 'coverage')
        if extra:
            err('segment_unknown', '出现窗口外的 ASR 片段：%s' % ','.join(extra[:8]), 'coverage')
        if not missing and not dup and not extra and got_s != seg_ids:
            err('segment_order', 'ASR 片段顺序与输入不一致（必须按输入顺序输出）', 'coverage')

    if res['errors']:
        return res
    res['ok'] = True
    res['alignment'] = {'v': 1, 'c': c_val, 'a': items}
    res['cursor_out'] = cursor
    res['seen_out'] = seen
    res['prev_out'] = prev_id
    res['stats'] = dict(counts)
    res['n_items'] = len(items)
    return res


# ---------------------------------------------------------------------------
# D. 确定性生成最终带时间歌词
# ---------------------------------------------------------------------------
def materialize_final_lines(align_input, alignment, policy=None):
    """依据 LLM 对齐结果 + ASR 时间轴生成最终歌词 [[start, text], ...]。
    文本永远取原版歌词行（或 allow_asr_only 时的 ASR 文本），不取模型输出，保证零编造。
    """
    pol = dict(DEFAULT_POLICY)
    pol.update(policy or {})
    segs = {s['id']: s for s in align_input['asr']}
    lyr = {l['id']: l for l in align_input['lyrics']}
    out = []
    dropped = {'asr_only': [], 'uncertain': [], 'skip': [], 'low_conf': [], 'unknown_seg': []}
    used_ids = set()
    merge_extended = 0
    merge_orphan = 0

    for it in (alignment.get('a') or []):
        sid = it.get('s')
        s = segs.get(sid)
        if s is None:
            dropped['unknown_seg'].append(sid)
            continue
        act = it.get('act')
        ids = list(it.get('l') or [])
        t0, t1 = float(s['start']), float(s['end'])
        if t1 < t0:
            t1 = t0
        conf = it.get('conf')
        if pol['min_conf'] is not None and conf is not None and conf < pol['min_conf'] and act in ('match', 'split', 'repeat'):
            dropped['low_conf'].append(sid)
            continue
        if act in ('match', 'split', 'repeat'):
            ids = [x for x in ids if x in lyr and not (pol['drop_meta'] and lyr[x].get('meta'))]
            if not ids:
                dropped['uncertain'].append(sid)
                continue
            texts = [lyr[i]['text'] for i in ids]
            lens = [max(1, len(norm_text(t))) for t in texts]
            tot = float(sum(lens))
            cum = 0.0
            for k, lid in enumerate(ids):
                a0 = t0 + (t1 - t0) * (cum / tot)
                cum += lens[k]
                a1 = t0 + (t1 - t0) * (cum / tot)
                out.append({'line_id': lid, 'text': lyr[lid]['text'], 'start': round(a0, 2), 'end': round(a1, 2),
                            'seg_ids': [sid], 'action': act, 'conf': conf, 'interpolated': bool(len(ids) > 1 and k > 0),
                            'part': k})
                used_ids.add(lid)
        elif act == 'merge':
            lid = ids[0] if ids else None
            target = None
            if lid:
                for o in reversed(out):
                    if o['line_id'] == lid:
                        target = o
                        break
            if target is None:
                merge_orphan += 1
                if lid and lid in lyr:
                    out.append({'line_id': lid, 'text': lyr[lid]['text'], 'start': round(t0, 2), 'end': round(t1, 2),
                                'seg_ids': [sid], 'action': 'merge_orphan', 'conf': conf, 'interpolated': False, 'part': 0})
                    used_ids.add(lid)
            else:
                target['end'] = round(max(target['end'], t1), 2)
                target['seg_ids'].append(sid)
                target['merged'] = True
                merge_extended += 1
        elif act == 'skip':
            dropped['skip'].append(sid)
        elif act == 'asr_only':
            if pol['allow_asr_only']:
                out.append({'line_id': None, 'text': s['text'], 'start': round(t0, 2), 'end': round(t1, 2),
                            'seg_ids': [sid], 'action': 'asr_only', 'conf': conf, 'interpolated': False, 'part': 0})
            else:
                dropped['asr_only'].append(sid)
        elif act == 'uncertain':
            if pol['emit_uncertain']:
                out.append({'line_id': None, 'text': s['text'], 'start': round(t0, 2), 'end': round(t1, 2),
                            'seg_ids': [sid], 'action': 'uncertain', 'conf': conf, 'interpolated': False, 'part': 0})
            else:
                dropped['uncertain'].append(sid)
        else:
            dropped['uncertain'].append(sid)

    # 时间轴兜底：非降序
    n_clamped = 0
    prev_start = -1.0
    for o in out:
        if o['start'] < prev_start:
            o['start'] = prev_start
            if o['end'] < o['start']:
                o['end'] = o['start']
            n_clamped += 1
        prev_start = o['start']

    lines = [[o['start'], o['text']] for o in out]
    meta_ids = [l['id'] for l in align_input['lyrics'] if l.get('meta')]
    non_meta = [l['id'] for l in align_input['lyrics'] if not l.get('meta')]
    unmatched = [x for x in non_meta if x not in used_ids]
    stats = {
        'n_out_lines': len(out),
        'n_line_events': sum(1 for o in out if o['action'] in ('match', 'split', 'repeat')),
        'merge_extended': merge_extended,
        'merge_orphan': merge_orphan,
        'dropped_asr_only': len(dropped['asr_only']),
        'dropped_uncertain': len(dropped['uncertain']),
        'dropped_skip': len(dropped['skip']),
        'dropped_low_conf': len(dropped['low_conf']),
        'n_clamped': n_clamped,
        'used_lyric_ids': len([x for x in non_meta if x in used_ids]),
        'unmatched_lyric_ids': len(unmatched),
        'total_non_meta_lyrics': len(non_meta),
        'total_meta_lyrics': len(meta_ids),
    }
    return {'lines': lines, 'detail': out, 'dropped': dropped, 'stats': stats, 'policy': pol}


# ---------------------------------------------------------------------------
# E. 实际效果质量门（无 GT、确定性）
# ---------------------------------------------------------------------------
try:  # 可选依赖：有 pypinyin 时对中文用拼音近似比对同音错字；没有则只用字符比对
    from pypinyin import lazy_pinyin as _lazy_pinyin
except Exception:  # pragma: no cover
    _lazy_pinyin = None

_PY_CACHE = {}
_CJK_RE = re.compile(r'[\u4e00-\u9fff]')


def _pinyin_norm(norm_s):
    if not _lazy_pinyin or not _CJK_RE.search(norm_s):
        return ''
    v = _PY_CACHE.get(norm_s)
    if v is None:
        try:
            v = re.sub(r'[^a-z0-9]', '', ''.join(_lazy_pinyin(norm_s, errors=lambda x: list(x))))
        except Exception:
            v = ''
        _PY_CACHE[norm_s] = v
    return v


def _evidence_pair(asr_norm, line_pack):
    """ASR 段文本对某原版行的“读音证据”：原版行有多少比例的字符按序出现在 ASR 里（字符 LCS 或拼音 LCS 取大）。"""
    ln, lpy, lcnt = line_pack
    if not asr_norm or not ln:
        return 0.0
    e = 0.0
    if sum((Counter(asr_norm) & lcnt).values()) / float(len(ln)) >= 0.34:
        e = line_lcs_len(list(asr_norm), list(ln)) / float(len(ln))
    if lpy:
        apy = _pinyin_norm(asr_norm)
        if apy:
            lp = line_lcs_len(list(apy), list(lpy)) / float(len(lpy))
            if lp > e:
                e = lp
    return e


def text_evidence_metrics(align_input, alignment, min_len=6):
    """确定性“读音证据”指标：模型映射到的原版行与 ASR 段文本是否真的对得上。
    用于识别“机械顺排 S1->L1,S2->L2...”这类不读内容的退化输出。"""
    segs = {s['id']: s for s in align_input['asr']}
    lyr = {l['id']: l for l in align_input['lyrics']}
    packs = {}
    for l in align_input['lyrics']:
        if l.get('meta'):
            continue
        ln = norm_text(l['text'])
        if len(ln) >= min_len:
            packs[l['id']] = (ln, _pinyin_norm(ln), Counter(ln))
    if not packs:
        return None
    models, refs = {}, {}
    acts = Counter(it.get('act') for it in (alignment or {}).get('a') or [])
    for it in (alignment or {}).get('a') or []:
        if it.get('act') not in ('match', 'split', 'repeat'):
            continue
        s = segs.get(it.get('s'))
        if s is None:
            continue
        an = norm_text(s['text'])
        if not an:
            continue
        es = [_evidence_pair(an, packs[x]) for x in (it.get('l') or []) if x in packs]
        if not es:
            continue
        models[it['s']] = sum(es) / len(es)
        refs[it['s']] = max(_evidence_pair(an, p) for p in packs.values())
    if not models:
        return {'n': 0, 'ev_model': None, 'ev_ref': None, 'capture': None, 'lost_ratio': None, 'mechanical_pattern': False}
    n = len(models)
    sm = sum(models.values())
    sr = sum(refs.values())
    lost = sum(1 for k in models if refs[k] >= 0.55 and models[k] < refs[k] - 0.25) / float(n)
    n_seg = len(align_input['asr'])
    mechanical = (acts.get('match', 0) == n_seg and acts.get('split', 0) == 0 and acts.get('merge', 0) == 0
                  and acts.get('repeat', 0) == 0 and acts.get('skip', 0) == 0 and acts.get('asr_only', 0) == 0
                  and acts.get('uncertain', 0) == 0 and n_seg > 0)
    return {'n': n, 'ev_model': round(sm / n, 4), 'ev_ref': round(sr / n, 4),
            'capture': round(sm / sr, 4) if sr > 1e-9 else None, 'lost_ratio': round(lost, 4),
            'mechanical_pattern': bool(mechanical)}


def quality_gate(align_input, alignment, mat, validation=None, cfg=None):
    c = dict(GATE_DEFAULT)
    c.update(cfg or {})
    segs = {s['id']: s for s in align_input['asr']}
    items = (alignment or {}).get('a') or []
    acts = Counter(it.get('act') for it in items)
    n_seg = len(align_input['asr'])
    n_matched = sum(acts.get(a, 0) for a in MATCHED_ACTIONS)
    n_asr_only = acts.get('asr_only', 0)
    n_uncertain = acts.get('uncertain', 0)
    n_skip = acts.get('skip', 0)
    n_sing = n_matched + n_asr_only + n_uncertain
    seg_cov = n_matched / float(n_sing) if n_sing else 0.0
    unknown_ratio = (n_asr_only + n_uncertain) / float(n_sing) if n_sing else 0.0
    dur_matched = sum(max(0.0, segs[it['s']]['end'] - segs[it['s']]['start']) for it in items if it.get('act') in MATCHED_ACTIONS and it.get('s') in segs)
    dur_sing = sum(max(0.0, segs[it['s']]['end'] - segs[it['s']]['start']) for it in items if it.get('act') in SINGING_ACTIONS and it.get('s') in segs)
    time_cov = dur_matched / dur_sing if dur_sing else 0.0
    low_conf_n = sum(1 for it in items if it.get('act') in SINGING_ACTIONS and it.get('conf') is not None and it['conf'] < c['low_conf_val'])
    low_conf_ratio = low_conf_n / float(n_sing) if n_sing else 0.0
    lines = (mat or {}).get('lines') or []
    starts = [float(t) for t, _ in lines]
    mono = all(starts[i] <= starts[i + 1] + 1e-6 for i in range(len(starts) - 1))
    dur = align_input.get('duration')
    overrun = (max(starts) > float(dur) + c['max_start_overrun']) if (dur and starts) else False
    neg = bool(starts) and min(starts) < -0.05
    gaps = [round(starts[i + 1] - starts[i], 1) for i in range(len(starts) - 1)]
    max_gap = max(gaps) if gaps else 0.0
    used = (mat or {}).get('stats', {}).get('used_lyric_ids', 0)
    total_non_meta = (mat or {}).get('stats', {}).get('total_non_meta_lyrics', 0)
    ev = text_evidence_metrics(align_input, alignment) if items else None
    metrics = {
        'n_seg': n_seg, 'n_singing_seg': n_sing, 'n_matched_seg': n_matched,
        'acts': {a: acts.get(a, 0) for a in ACTIONS},
        'seg_cov': round(seg_cov, 4), 'time_cov': round(time_cov, 4),
        'unknown_ratio': round(unknown_ratio, 4), 'low_conf_ratio': round(low_conf_ratio, 4),
        'n_out_lines': len(lines), 'timeline_monotonic': bool(mono), 'timeline_overrun': bool(overrun),
        'timeline_negative': bool(neg), 'max_gap_sec': max_gap,
        'lyric_used_ratio': round(used / float(total_non_meta), 4) if total_non_meta else None,
        'n_clamped': (mat or {}).get('stats', {}).get('n_clamped', 0),
        'validation_ok': bool(validation.get('ok')) if isinstance(validation, dict) else True,
        'text_evidence': ev,
    }
    capture = ev.get('capture') if ev else None
    ev_model = ev.get('ev_model') if ev else None
    ev_ref = ev.get('ev_ref') if ev else None
    mechanical = bool(ev.get('mechanical_pattern')) if ev else False
    reasons = []
    reject = False
    review = False
    if isinstance(validation, dict) and not validation.get('ok'):
        reject = True
        reasons.append('validation_failed')
    if n_seg == 0:
        reject = True
        reasons.append('no_asr_segments')
    if len(lines) == 0:
        reject = True
        reasons.append('empty_output')
    elif len(lines) < c['min_out_lines'] and n_sing >= c['min_out_lines']:
        reject = True
        reasons.append('too_few_lines')
    if n_sing and seg_cov < c['reject_seg_cov']:
        reject = True
        reasons.append('seg_cov_too_low:%.2f' % seg_cov)
    if n_sing and unknown_ratio > c['reject_unknown']:
        reject = True
        reasons.append('unknown_ratio_too_high:%.2f' % unknown_ratio)
    if not mono or overrun or neg:
        reject = True
        reasons.append('timeline_invalid')
    # 退化输出识别：全部都是机械顺排 match（无 split/merge/repeat/skip/asr_only/uncertain）且读音证据捕获率不够高
    if mechanical and (capture is None or capture < c['mech_reject_capture']):
        reject = True
        reasons.append('mechanical_identity_alignment:capture=%s,ev=%s' % (
            ('%.2f' % capture) if capture is not None else 'na', ('%.2f' % ev_model) if ev_model is not None else 'na'))
    elif (not mechanical) and capture is not None and ev_ref is not None and ev_ref >= c['review_ref_high'] and capture < c['reject_capture_low']:
        reject = True
        reasons.append('text_evidence_too_low:capture=%.2f,ref=%.2f' % (capture, ev_ref))
    if not reject:
        if n_sing and seg_cov < c['review_seg_cov']:
            review = True
            reasons.append('seg_cov_marginal:%.2f' % seg_cov)
        if n_sing and unknown_ratio > c['review_unknown']:
            review = True
            reasons.append('unknown_ratio_marginal:%.2f' % unknown_ratio)
        if n_sing and low_conf_ratio > c['review_low_conf']:
            review = True
            reasons.append('low_conf_high:%.2f' % low_conf_ratio)
        if mechanical and capture is not None and capture < c['mech_review_capture']:
            review = True
            reasons.append('mechanical_pattern_marginal:capture=%.2f' % capture)
        elif capture is not None and ev_ref is not None and ev_ref >= c['review_ref_high'] and capture < c['review_capture_low']:
            review = True
            reasons.append('text_evidence_low:capture=%.2f,ref=%.2f' % (capture, ev_ref))
    verdict = 'reject' if reject else ('review' if review else 'accept')
    return {'verdict': verdict, 'reasons': reasons, 'metrics': metrics}


# ---------------------------------------------------------------------------
# 窗口化对齐编排 + 整条流水线（可注入 call_llm；离线测试用 oracle 注入，真实测试用 llama-server）
# ---------------------------------------------------------------------------
def run_align_windows(align_input, call_llm, seg_size=30, lyric_ahead=60, lyric_lookback=30,
                      max_windows=6, repair_retries=1, policy=None, gate_cfg=None, env=None):
    """对一个候选版本跑完整对齐：切窗 -> LLM -> 校验(可修复1次) -> 拼接 -> materialize -> 质量门。
    call_llm(messages, meta) -> {'text': str, 'usage': {'prompt_tokens','completion_tokens'}, 'wall_sec': float, 'model': str}
    返回 {verdict, reasons, alignment, materialized, gate, windows, usage, chosen_candidate}
    """
    segs = align_input['asr']
    lyrics = align_input['lyrics']
    all_lids = [l['id'] for l in lyrics]
    lyric_index = {l['id']: k for k, l in enumerate(lyrics)}
    meta_ids = {l['id'] for l in lyrics if l.get('meta')}
    cid = align_input['candidate']['candidate_id']
    usage = {'calls': 0, 'prompt_tokens': 0, 'completion_tokens': 0, 'wall_sec': 0.0, 'llm_wall_sec': 0.0}
    logs = []
    if not segs:
        return {'verdict': 'reject', 'reasons': ['no_asr_segments'], 'chosen_candidate': cid,
                'alignment': None, 'materialized': None, 'gate': None, 'windows': [], 'usage': usage}
    n_win = (len(segs) + seg_size - 1) // seg_size
    if n_win > max_windows:
        return {'verdict': 'reject', 'reasons': ['too_many_windows:%d' % n_win], 'chosen_candidate': cid,
                'alignment': None, 'materialized': None, 'gate': None, 'windows': [], 'usage': usage}
    cursor, seen, prev_id = -1, set(), None
    all_items = []
    t_all = time.time()
    for w in range(n_win):
        window = make_window(align_input, w, n_win, cursor, seg_size=seg_size,
                             lyric_ahead=lyric_ahead, lyric_lookback=lyric_lookback)
        allowed = set(window['lyric_ids'])
        ctx = {'seg_ids': window['seg_ids'], 'allowed_lyric_ids': allowed, 'lyric_index': lyric_index,
               'meta_ids': meta_ids, 'allowed_candidates': {cid}, 'candidate_id': cid, 'allow_abstain': True,
               'cursor': cursor, 'seen': set(seen), 'prev_id': prev_id}
        prompt = build_user_prompt(align_input, window)
        messages = [{'role': 'system', 'content': SYSTEM_PROMPT}, {'role': 'user', 'content': prompt}]
        attempt = 0
        final_v = None
        while attempt <= repair_retries:
            t0 = time.time()
            out = call_llm(messages, {'case_id': align_input.get('case_id'), 'candidate_id': cid,
                                      'window': w + 1, 'n_windows': n_win, 'attempt': attempt,
                                      'seg_ids': window['seg_ids']}) or {}
            wall = float(out.get('wall_sec') if out.get('wall_sec') is not None else (time.time() - t0))
            text = out.get('text') or ''
            u = out.get('usage') or {}
            usage['calls'] += 1
            usage['prompt_tokens'] += int(u.get('prompt_tokens') or 0)
            usage['completion_tokens'] += int(u.get('completion_tokens') or 0)
            usage['llm_wall_sec'] += wall
            v = parse_and_validate(text, ctx)
            logs.append({'window': w + 1, 'attempt': attempt, 'wall_sec': round(wall, 3),
                         'prompt_chars': len(prompt), 'completion_chars': len(text),
                         'prompt_tokens': u.get('prompt_tokens'), 'completion_tokens': u.get('completion_tokens'),
                         'usage_extra': {k: u.get(k) for k in ('prompt_tps', 'gen_tps', 'total_tokens') if k in u},
                         'ok': v['ok'], 'abstain': v['abstain'],
                         'errors': v['errors'][:8], 'warnings': v['warnings'][:8],
                         'stats': v['stats'], 'text_head': text[:300]})
            if v['ok']:
                final_v = v
                break
            fb = ('你上一次的输出不合法：' + '；'.join(e['msg'] for e in v['errors'][:6]) +
                  '。请只输出修正后的完整 JSON 对象，必须覆盖本窗口全部 %d 个 S 片段（%s..%s），l 只能用窗口内 L id。'
                  '强制自检：match 的 l 恰好 1 个 id；同一行之前已用过再次出现必须写 act="repeat"（不是 match）；'
                  '多行并唱才用 split 且 l>=2 个递增 id；merge 仅用于延续上一段同一 id。'
                  % (len(window['seg_ids']), window['seg_ids'][0], window['seg_ids'][-1]))
            messages = messages + [{'role': 'assistant', 'content': text[:1800]}, {'role': 'user', 'content': fb}]
            attempt += 1
        if final_v is None or not final_v['ok']:
            usage['wall_sec'] = round(time.time() - t_all, 3)
            return {'verdict': 'reject', 'reasons': ['window_validation_failed:w%d' % (w + 1)], 'chosen_candidate': cid,
                    'alignment': None, 'materialized': None, 'gate': None, 'windows': logs, 'usage': usage}
        if final_v['abstain']:
            usage['wall_sec'] = round(time.time() - t_all, 3)
            return {'verdict': 'abstain', 'reasons': ['llm_abstain:w%d' % (w + 1)], 'chosen_candidate': cid,
                    'alignment': final_v['alignment'], 'materialized': None, 'gate': None, 'windows': logs, 'usage': usage}
        all_items.extend(final_v['alignment']['a'])
        cursor, seen, prev_id = final_v['cursor_out'], final_v['seen_out'], final_v['prev_out']
    alignment = {'v': 1, 'c': cid, 'a': all_items}
    mat = materialize_final_lines(align_input, alignment, policy)
    gate = quality_gate(align_input, alignment, mat, validation={'ok': True}, cfg=gate_cfg)
    usage['wall_sec'] = round(time.time() - t_all, 3)
    return {'verdict': gate['verdict'], 'reasons': gate['reasons'], 'chosen_candidate': cid,
            'alignment': alignment, 'materialized': mat, 'gate': gate, 'windows': logs, 'usage': usage}


def run_full_pipeline(case, call_llm_factory, shortlist_size=2, seg_size=30, lyric_ahead=60,
                      lyric_lookback=30, max_windows=6, repair_retries=1, policy=None, gate_cfg=None,
                      env=None, prescreen=None):
    """候选初筛 -> 前 shortlist_size 个候选依次全栈对齐 -> 质量门通过即采用，否则尝试下一候选/回退旧流程。
    call_llm_factory(candidate_id, align_input) -> call_llm(messages, meta)
    """
    pool = load_candidate_pool(case)
    rank = prescreen if prescreen is not None else rank_candidates(case, pool)
    shortlist = [r['candidate_id'] for r in rank[:shortlist_size] if r['candidate_id'] in pool]
    tried = []
    best_review = None
    last_res = None
    for cid in shortlist:
        ai = build_align_input(case, cid)
        call_llm = call_llm_factory(cid, ai)
        res = run_align_windows(ai, call_llm, seg_size=seg_size, lyric_ahead=lyric_ahead,
                                lyric_lookback=lyric_lookback, max_windows=max_windows,
                                repair_retries=repair_retries, policy=policy, gate_cfg=gate_cfg, env=env)
        res['align_input'] = ai
        last_res = res
        tried.append({'candidate_id': cid, 'verdict': res.get('verdict'), 'reasons': res.get('reasons'),
                      'usage': res.get('usage'), 'n_out_lines': (res.get('materialized') or {}).get('stats', {}).get('n_out_lines'),
                      'rank_score': next((r.get('score') for r in rank if r['candidate_id'] == cid), None)})
        if res.get('verdict') == 'accept':
            res['status'] = 'accepted'
            res['rank'] = rank
            res['tried'] = tried
            return res
        if res.get('verdict') == 'review' and best_review is None:
            best_review = res
    if best_review is not None:
        # 写成“待确认/smart_pending”，不直接覆盖正式缓存；调用方也可选择回退旧流程
        best_review['status'] = 'needs_confirm'
        best_review['rank'] = rank
        best_review['tried'] = tried
        return best_review
    last_diag = last_res if isinstance(last_res, dict) else {}
    return {'verdict': 'fallback_old_flow', 'status': 'fallback_old_flow', 'reasons': ['all_candidates_failed_gate'],
            'chosen_candidate': last_diag.get('chosen_candidate'), 'alignment': None, 'materialized': None,
            'gate': last_diag.get('gate'), 'windows': last_diag.get('windows') or [],
            'usage': last_diag.get('usage'), 'last_verdict': last_diag.get('verdict'),
            'last_reasons': last_diag.get('reasons') or [], 'rank': rank, 'tried': tried}


# ---------------------------------------------------------------------------
# 测试辅助：由 GT 构造“理想 LLM 对齐” oracle；GT 评估
# ---------------------------------------------------------------------------
def _offset_line_index(offsets, pos):
    """offsets: list of (start,end) 有序；返回包含 pos 的行号（bisect）。"""
    starts = [o[0] for o in offsets]
    i = bisect.bisect_right(starts, pos) - 1
    if i < 0:
        return 0
    if pos >= offsets[i][1] and i + 1 < len(offsets):
        # 落在行间空白
        return i + 1 if pos >= offsets[i][1] else i
    return i


def _lcs_ratio(na, nb):
    """两行规范文本的字符 LCS 相似度：2*LCS/(|a|+|b|)，对错字/漏字/增字比 bigram 更稳。"""
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    la, lb = len(na), len(nb)
    if min(la, lb) * 3 < max(la, lb):
        return 0.0
    # 快速上界剪枝：字符集合交集必须足够
    common = sum((Counter(na) & Counter(nb)).values())
    if 2.0 * common / (la + lb) < 0.45:
        return 0.0
    l = line_lcs_len(list(na), list(nb))
    return 2.0 * l / (la + lb)


def _dp_line_sim(na, nb):
    """行级相似度（供 DP 对齐）：字符 LCS 相似度 + 子串包含提升。na/nb 为已规范化文本。"""
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    s = _lcs_ratio(na, nb)
    if na in nb or nb in na:
        short = min(len(na), len(nb))
        long_ = max(len(na), len(nb))
        s = max(s, 0.35 + 0.5 * short / float(long_))
    return s


def align_lines_dp(cand_norms, gt_norms, min_sim=0.5):
    """候选行序列 vs GT 行序列的单调最大权匹配（支持重复行/剪辑/换序子集）。
    返回 [(k, g, sim), ...]（k 为候选行下标，g 为 GT 行下标，按顺序）。"""
    n, m = len(cand_norms), len(gt_norms)
    if n == 0 or m == 0:
        return []
    sim = [[0.0] * m for _ in range(n)]
    for i in range(n):
        a = cand_norms[i]
        if not a:
            continue
        for j in range(m):
            b = gt_norms[j]
            if not b:
                continue
            # 快速剪枝：长度差太大跳过
            if min(len(a), len(b)) * 3 < max(len(a), len(b)):
                continue
            s = _dp_line_sim(a, b)
            if s >= min_sim:
                sim[i][j] = s
    # dp[i][j]: 前 i 个候选行与前 j 个 GT 行的最大匹配权
    dp = [[0.0] * (m + 1) for _ in range(n + 1)]
    import array
    take = [bytearray(m + 1) for _ in range(n + 1)]
    for i in range(1, n + 1):
        row = dp[i]
        prev = dp[i - 1]
        simrow = sim[i - 1]
        trow = take[i]
        for j in range(1, m + 1):
            best = prev[j]
            if row[j - 1] > best:
                best = row[j - 1]
            s = simrow[j - 1]
            if s > 0.0:
                v = prev[j - 1] + s
                if v > best + 1e-9:
                    best = v
                    trow[j] = 1
            row[j] = best
    # 回溯
    pairs = []
    i, j = n, m
    while i > 0 and j > 0:
        if take[i][j]:
            pairs.append((i - 1, j - 1, sim[i - 1][j - 1]))
            i -= 1
            j -= 1
        elif dp[i - 1][j] >= dp[i][j - 1]:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    return pairs


def map_candidate_lines_to_gt(align_input, gt_timed_lines):
    """把候选原版行映射到 GT 行（行级 DP 单调匹配，抗重复副歌/剪辑/改序），
    返回 [{lid, k, gt_idx, t, t_next, matched_chars, line_len}]。"""
    gt = [(float(t), str(x)) for t, x in (gt_timed_lines or [])]
    gt_norm = [norm_text(x) for _, x in gt]
    lyr = align_input['lyrics']
    cand_norm = [norm_text(l['text']) for l in lyr]
    pairs = align_lines_dp([('' if l.get('meta') else cn) for l, cn in zip(lyr, cand_norm)], gt_norm)
    # DP 是 1:1 行匹配；若候选把一句拆成多行（如 "我为你唱一曲" + "如游丝的气息" = GT 一行），
    # 把两侧“漏配”的候选行按高相似度补挂到相邻 GT 行（同一 GT 行 → 之后 materialize 会 split）。
    matched_k = {k: g for k, g, _ in pairs}
    extra = {}
    for k, l in enumerate(lyr):
        if k in matched_k or l.get('meta') or not cand_norm[k]:
            continue
        prev_pair = [(kk, gg) for kk, gg in matched_k.items() if kk < k]
        next_pair = [(kk, gg) for kk, gg in matched_k.items() if kk > k]
        g_cands = []
        if prev_pair:
            g_cands.append(max(prev_pair, key=lambda x: x[0])[1])
        if next_pair:
            g_cands.append(min(next_pair, key=lambda x: x[0])[1])
        best = (0.0, None)
        for g in set(g_cands):
            if len(cand_norm[k]) >= 3 and cand_norm[k] in gt_norm[g]:
                s = 1.0
            else:
                s = 0.0
            if s > best[0]:
                best = (s, g)
        if best[1] is not None:
            extra[k] = (best[1], best[0])
    all_pairs = sorted([(k, g, s) for k, g, s in pairs] + [(k, g, s) for k, (g, s) in extra.items()], key=lambda x: x[0])
    res = []
    for k, g, s in all_pairs:
        if lyr[k].get('meta'):
            continue
        # 候选行可能合并了连续多个 GT 行（长行包含/相似多个连续 GT 行）→ 估计该行覆盖到的最后一个 GT 行
        last_g = g
        for g2 in range(g + 1, min(len(gt_norm), g + 4)):
            b = gt_norm[g2]
            if not b:
                continue
            if (b in cand_norm[k]) or _dp_line_sim(cand_norm[k], b) >= 0.55:
                last_g = g2
            else:
                break
        t = gt[g][0]
        t_next = gt[last_g + 1][0] if last_g + 1 < len(gt) else t + 4.0
        res.append({'lid': lyr[k]['id'], 'k': k, 'gt_idx': g, 'gt_last': last_g, 't': t, 't_next': t_next,
                    'matched_chars': len(cand_norm[k]), 'line_len': len(cand_norm[k]), 'sim': round(s, 3)})
    return res


def oracle_alignment(align_input, gt_timed_lines, use_text=True, tol=1.0):
    """由 GT 构造“理想 LLM”的整首对齐（[{s,act,l,conf,why}]）。不用于生产，只做离线基准上限。"""
    segs = align_input['asr']
    lyr = align_input['lyrics']
    mapping = map_candidate_lines_to_gt(align_input, gt_timed_lines)
    if not segs:
        return {'v': 1, 'c': align_input['candidate']['candidate_id'], 'a': []}, {'mapping': mapping}
    # 时间非降 + 每个候选行选一个段（时间邻近 + 文本包含度，且段号单调）
    assign = defaultdict(list)
    prev_j = 0
    prev_t = -1.0
    linfo = []
    for mp in mapping:
        t = max(mp['t'], prev_t)
        prev_t = t
        k = mp['k']
        cand_js = [j for j, s in enumerate(segs) if j >= prev_j and s['start'] - tol <= t <= s['end'] + tol]
        if not cand_js:
            rest = [j for j in range(prev_j, len(segs))]
            if not rest:
                j = len(segs) - 1
            else:
                def _dist(j):
                    s = segs[j]
                    if t < s['start']:
                        return s['start'] - t
                    if t > s['end']:
                        return t - s['end']
                    return 0.0
                j = min(rest, key=lambda j: (_dist(j), j))
        elif len(cand_js) == 1 or not use_text:
            j = min(cand_js, key=lambda j: ((0.0 if segs[j]['start'] <= t <= segs[j]['end'] else 0.5), j))
        else:
            lnorm = norm_text(lyr[k]['text'])
            def _score(j):
                s = segs[j]
                sim = containment(norm_text(s['text']), lnorm)
                center = 0.5 * (s['start'] + s['end'])
                inside = 0.0 if s['start'] - 0.5 <= t <= s['end'] + 0.5 else -0.3
                return sim * 1.0 - 0.06 * abs(center - t) + inside
            j = max(cand_js, key=lambda j: (_score(j), -j))
        assign[j].append(k)
        prev_j = j
        linfo.append({'lid': lyr[k]['id'], 'seg': 'S%d' % (j + 1), 't_gt': mp['t']})

    a = []
    prev_lid = None
    prev_mp = None
    for j, s in enumerate(segs):
        sid = s['id']
        ks = assign.get(j) or []
        if ks:
            lids = [lyr[k]['id'] for k in ks]
            act = 'match' if len(lids) == 1 else 'split'
            a.append({'s': sid, 'act': act, 'l': lids, 'conf': 0.9, 'why': ''})
            prev_lid = lids[-1]
            prev_mp = next((mp for mp in mapping if mp['lid'] == prev_lid), None)
        else:
            is_noise = bool(NOISE_ASR_RE.match(s['text'].strip()))
            cont = False
            if (not is_noise) and prev_lid is not None and prev_mp is not None:
                if prev_mp['t'] < s['start'] and prev_mp['t_next'] > s['start'] + 0.3:
                    cont = True
            if is_noise:
                a.append({'s': sid, 'act': 'skip', 'l': [], 'conf': 0.9, 'why': '噪声/标签'})
            elif cont:
                a.append({'s': sid, 'act': 'merge', 'l': [prev_lid], 'conf': 0.7, 'why': '续接'})
            else:
                a.append({'s': sid, 'act': 'asr_only', 'l': [], 'conf': 0.5, 'why': 'GT无对应行'})
    return {'v': 1, 'c': align_input['candidate']['candidate_id'], 'a': a}, {'mapping': linfo, 'mapped_lines': len(mapping)}


def oracle_call_llm_factory(align_input, gt_timed_lines, use_text=True):
    """生成一个满足 call_llm(messages, meta) 接口的 oracle 桩：按窗口从整首 oracle 里切片返回 JSON。"""
    full, diag = oracle_alignment(align_input, gt_timed_lines, use_text=use_text)
    by_s = {it['s']: it for it in full['a']}

    def _call(messages, meta):
        seg_ids = meta['seg_ids']
        items = [by_s[s] for s in seg_ids if s in by_s]
        obj = {'c': align_input['candidate']['candidate_id'], 'a': items}
        text = json.dumps(obj, ensure_ascii=False)
        return {'text': text, 'usage': {'prompt_tokens': 0, 'completion_tokens': 0}, 'wall_sec': 0.0, 'model': 'oracle'}

    _call.diag = diag
    return _call


def evaluate_final(final_lines, gt_lines=None, gt_timed_lines=None, asr=None, tol_good=2.5):
    """按“实际效果”评估最终歌词：字符覆盖/多余、行级、时间轴误差（与 GT 时间比对）。"""
    texts = [str(x[1] if isinstance(x, (list, tuple)) and len(x) > 1 else x) for x in (final_lines or [])]
    res = {'n_out': len(texts)}
    if gt_lines:
        res.update(char_metrics(texts, gt_lines))
        res.update(line_metrics(texts, gt_lines))
    if gt_timed_lines:
        gt_lines2 = [str(x[1]) for x in gt_timed_lines]
        if not gt_lines:
            res.update(char_metrics(texts, gt_lines2))
            res.update(line_metrics(texts, gt_lines2))
        # 时间轴：字符级保序对齐（对断行差异/重复副歌更稳），再换算成每个输出行与 GT 行的 start 误差
        out_t = [(float(t), norm_text(txt)) for t, txt in (final_lines or [])]
        gt_t = [(float(t), norm_text(txt)) for t, txt in gt_timed_lines]
        a_chars, a_line = [], []
        for li, (t, nx) in enumerate(gt_t):
            for ch in nx:
                a_chars.append(ch)
                a_line.append(li)
        b_chars, b_line = [], []
        for li, (t, nx) in enumerate(out_t):
            for ch in nx:
                b_chars.append(ch)
                b_line.append(li)
        diffs = []
        n_pairs = 0
        if a_chars and b_chars:
            sm = difflib.SequenceMatcher(None, ''.join(a_chars), ''.join(b_chars), autojunk=False)
            per_line = defaultdict(list)
            for i, j, n in sm.get_matching_blocks():
                # 每个匹配块内按字符采样（避免长行重复采样太慢/权重过高）
                step = max(1, n // 24)
                for d in range(0, n, step):
                    gi = a_line[i + d]
                    oi = b_line[j + d]
                    per_line[oi].append(abs(out_t[oi][0] - gt_t[gi][0]))
            diffs = [min(v) for v in per_line.values() if v]
            n_pairs = len(diffs)
        if diffs:
            sd = sorted(diffs)
            res['time_pairs'] = n_pairs
            res['time_out_lines_compared'] = len(out_t)
            res['time_mean_abs'] = round(sum(sd) / len(sd), 3)
            res['time_median_abs'] = round(sd[len(sd) // 2], 3)
            res['time_p90_abs'] = round(sd[min(len(sd) - 1, int(len(sd) * 0.9))], 3)
            res['time_within_1_5'] = round(sum(1 for x in sd if x <= 1.5) / len(sd), 4)
            res['time_within_2_5'] = round(sum(1 for x in sd if x <= 2.5) / len(sd), 4)
            res['time_within_4_0'] = round(sum(1 for x in sd if x <= 4.0) / len(sd), 4)
        else:
            res.update({'time_pairs': 0, 'time_mean_abs': None, 'time_median_abs': None, 'time_p90_abs': None,
                        'time_within_1_5': None, 'time_within_2_5': None, 'time_within_4_0': None})
        # ASR 可锚定上限：GT 行时间落在某个 ASR 段区间（±1.0s）内
        if asr:
            anchored = []
            for t, txt in gt_timed_lines:
                ok = False
                for s in asr:
                    st, en = float(s.get('start', 0.0)), float(s.get('end', 0.0))
                    if st - 1.0 <= float(t) <= en + 1.0:
                        ok = True
                        break
                anchored.append(ok)
            res['gt_anchored_ratio'] = round(sum(anchored) / max(1, len(anchored)), 4)
            if any(anchored):
                gt_anch_text = [str(gt_timed_lines[i][1]) for i in range(len(gt_timed_lines)) if anchored[i]]
                p = ''.join(norm_lines(texts))
                g = ''.join(norm_lines(gt_anch_text))
                if p and g:
                    sm2 = difflib.SequenceMatcher(None, p, g, autojunk=False)
                    m = sum(bl.size for bl in sm2.get_matching_blocks())
                    res['char_r_anchored'] = round(m / len(g), 4)
                else:
                    res['char_r_anchored'] = 0.0
    # 输出自身的时间轴合法性
    starts = [float(t) for t, _ in (final_lines or [])]
    res['out_monotonic'] = all(starts[i] <= starts[i + 1] + 1e-6 for i in range(len(starts) - 1))
    res['out_span'] = [round(min(starts), 2), round(max(starts), 2)] if starts else None
    return res


def estimate_tokens(text):
    """粗略 token 估算（CJK/假名约 1.0 token/字，ASCII 约 0.3 token/字符），用于设计期估量；真实值以服务端 usage 为准。"""
    s = str(text or '')
    n_cjk = sum(1 for ch in s if ord(ch) >= 0x2E80)
    n_other = len(s) - n_cjk
    return int(round(n_cjk * 1.0 + n_other * 0.32))
