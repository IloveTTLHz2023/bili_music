# -*- coding: utf-8 -*-
"""LLM 选行子集抽取 + 本曲人声 ASR 对轴（被动自动歌词 P2 增强，默认开启，失败零侵入回退）。

背景：原曲 LRC 常比视频实际演唱多出未唱主歌/副歌，或网络原轴相对剪辑/翻唱/片段整体偏移数十秒。
既有 lyrics.extract_sung_subset 的启用门槛（ASR 末句>=72%时长、解释率>=0.82、西葡语直接不抽）会把
片段截取、加速版、半改词、西语歌等最艰难场景全部排除，退回整首原 LRC 硬铺。

本模块在 P2 LRC 候选池内（mashup/long_mix/P0 分支均在其上层短路，不会进入这里）：
1. 用本地 loopback 已在监听的模型（默认 local_spark_1_7b，18205）跑 baseline 索引区间选版选行；
   仅允许 http://127.0.0.1 / localhost 端点（绝不产生在线 API 调用，绝不自动拉起本地模型进程）。
2. 用读音相似度把候选原词与真实 ASR 人声做单调对齐，结合 LLM 选行抽取实际唱到的原词子集，
   文字一律保留线上原词原文（一字不改），时间戳取人声实测锚点插值。
3. 防退化护栏：换版需过 ASR 相似度/预筛分检查；首行不能显著晚于真实起唱；超圈时才裁未唱行；
   任何一步不过或异常，原样返回原候选（退化为旧行为）。
"""
import difflib
import json
import os
import re
import socket
import threading
import time
from urllib.parse import urlparse

try:
    import paths as _paths
    HERE = _paths.project_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
SKILL_SCRIPTS = r"C:\Users\user\.trae-cn\skills\lyric-llm-web-align\scripts"
CFG_PATH = os.path.join(HERE, 'lyric_llm_subset_cfg.json')

DEFAULT_CFG = {
    'enabled': True,
    'provider_pid': 'local_spark_1_7b',
    'timeout_sec': 8.0,
    'max_pool': 6,
    'min_lines': 5,
}


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        if os.path.isfile(CFG_PATH):
            d = json.load(open(CFG_PATH, encoding='utf-8'))
            if isinstance(d, dict):
                for k in cfg:
                    if k in d:
                        cfg[k] = d[k]
    except Exception:
        pass
    if str(os.environ.get('BM_LLM_SUBSET_DISABLE') or '') in ('1', 'true', 'yes'):
        cfg['enabled'] = False
    return cfg


def _is_loopback_url(url):
    try:
        h = (urlparse(str(url or '')).hostname or '').strip().lower()
        return h in ('127.0.0.1', 'localhost', '::1')
    except Exception:
        return False


def _endpoint_alive(url, timeout=0.25):
    try:
        u = urlparse(str(url or ''))
        port = int(u.port or (443 if u.scheme == 'https' else 80))
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(timeout)
        try:
            return s.connect_ex((u.hostname or '127.0.0.1', port)) == 0
        finally:
            s.close()
    except Exception:
        return False


def _ensure_skill_path():
    try:
        import align_audio_phon  # noqa: F401
    except Exception:
        if SKILL_SCRIPTS not in __import__('sys').path and os.path.isdir(SKILL_SCRIPTS):
            __import__('sys').path.insert(0, SKILL_SCRIPTS)


def _phon(a, b):
    _ensure_skill_path()
    from align_audio_phon import phonetic_similarity
    return phonetic_similarity(a, b)


def _asr_t(x):
    try:
        if isinstance(x, (list, tuple)):
            return float(x[0])
        return 0.0
    except Exception:
        return 0.0


def _asr_txt(x):
    if isinstance(x, (list, tuple)) and len(x) >= 2:
        return str(x[1] or '')
    return str(x or '')


def _cand_rows(cand_timed):
    import lyrics as lyr
    out = []
    for x in cand_timed or []:
        if not isinstance(x, (list, tuple)) or len(x) < 2:
            continue
        txt = str(x[1] or '').strip()
        if not txt:
            continue
        try:
            if lyr._is_credit_line(txt):
                continue
        except Exception:
            pass
        try:
            t = float(x[0])
        except Exception:
            t = 0.0
        out.append([round(max(0.0, t), 2), txt])
    return out


def monophonic_align(lrc_texts, asr_lines, min_sim=0.42):
    """原词文本序列（顺序）对 ASR 行序列做单调对齐。返回 {lrc_idx: (asr_idx, sim)} 及统计。"""
    N, M = len(lrc_texts), len(asr_lines)
    sim = [[0.0] * M for _ in range(N)]
    for i in range(N):
        for j in range(M):
            sim[i][j] = _phon(lrc_texts[i], asr_lines[j][1])
    dp = [[0.0] * (M + 1) for _ in range(N + 1)]
    bt = [[None] * (M + 1) for _ in range(N + 1)]
    for i in range(1, N + 1):
        dp[i][0] = -0.30 * i
        bt[i][0] = 'up'
    for j in range(1, M + 1):
        dp[0][j] = dp[0][j - 1] - 0.12
        bt[0][j] = 'left'
    for i in range(1, N + 1):
        for j in range(1, M + 1):
            s = sim[i - 1][j - 1]
            best_v, best_op = dp[i][j - 1] - 0.12, 'left'
            if dp[i - 1][j] - 0.30 > best_v:
                best_v, best_op = dp[i - 1][j] - 0.30, 'up'
            if s >= min_sim:
                mv = dp[i - 1][j - 1] + (2.0 * s - 0.40)
                if mv > best_v:
                    best_v, best_op = mv, 'diag'
            dp[i][j] = best_v
            bt[i][j] = best_op
    best_j = max(range(M + 1), key=lambda j: dp[N][j])
    i, j = N, best_j
    pairs = []
    while i > 0 and j > 0:
        op = bt[i][j]
        if op == 'diag':
            if sim[i - 1][j - 1] >= min_sim:
                pairs.append((i - 1, j - 1, sim[i - 1][j - 1]))
            i -= 1
            j -= 1
        elif op == 'up':
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    clean = []
    for li, ai, s in pairs:
        if clean and (li <= clean[-1][0] or asr_lines[ai][0] <= asr_lines[clean[-1][1]][0] + 0.1):
            continue
        clean.append((li, ai, s))
    matches = {li: (ai, s) for li, ai, s in clean}
    covered_asr = {ai for li, ai, s in clean if s >= 0.5}
    mean_sim = sum(s for _, _, s in clean) / max(1, len(clean))
    return matches, {
        'n_cand': N, 'n_asr': M, 'n_anchors': len(clean),
        'mean_sim': round(mean_sim, 4),
        'asr_cov': round(len(covered_asr) / max(1, M), 4),
    }


def map_sel_indices(cand_rows, sel_texts):
    def nrm(s):
        return re.sub(r'[^0-9A-Za-z一-鿿]', '', str(s or '')).lower()
    norm_c = [nrm(r[1]) for r in cand_rows]
    out = set()
    pos = 0
    for s in sel_texts or []:
        ns = nrm(s)
        if not ns:
            continue
        found = -1
        for k in range(pos, len(cand_rows)):
            if norm_c[k] == ns:
                found = k
                break
        if found < 0:
            best_k, best_r = -1, 0.0
            for k in range(pos, len(cand_rows)):
                r = difflib.SequenceMatcher(None, ns, norm_c[k]).ratio()
                if r >= 0.86 and r > best_r:
                    best_k, best_r = k, r
            found = best_k
        if found >= 0:
            out.add(found)
            pos = found + 1
    return out


def _interp_lrc_to_asr(chosen, cand, keep_t):
    """用 (原LRC时刻 lt -> ASR人声时刻 at) 锚点分段线性插值（不把行压成密集假轴）。"""
    anc = sorted(i for i in chosen if i in keep_t)
    pts = []
    for i in anc:
        lt, at = cand[i][0], keep_t[i][0]
        if pts and lt <= pts[-1][0] + 0.3:
            continue
        if pts and at <= pts[-1][1] + 0.15:
            continue
        pts.append((lt, at))
    steps = []
    for k in range(len(pts) - 1):
        dx, dy = pts[k + 1][0] - pts[k][0], pts[k + 1][1] - pts[k][1]
        if dx > 1.0 and dy > 0.5:
            steps.append(dy / dx)
    steps.sort()
    med_slope = max(0.6, min(1.8, steps[len(steps) // 2])) if steps else 1.0

    def interp(lt):
        if not pts:
            return lt
        if len(pts) == 1:
            return max(0.0, pts[0][1] + (lt - pts[0][0]) * med_slope)
        if lt <= pts[0][0]:
            return max(0.0, pts[0][1] - (pts[0][0] - lt) * med_slope)
        if lt >= pts[-1][0]:
            return pts[-1][1] + (lt - pts[-1][0]) * med_slope
        for k in range(len(pts) - 1):
            x0, y0 = pts[k]
            x1, y1 = pts[k + 1]
            if x0 <= lt <= x1:
                return y0 + (lt - x0) / max(1e-3, x1 - x0) * (y1 - y0)
        return lt

    return {i: interp(cand[i][0]) for i in chosen}


def extract_subset_with_asr(cand_timed, sel_texts, asr_lines, dur=0.0, guard_first_lag=True):
    """在指定候选内抽取实际唱到的原词子集并用 ASR 人声打轴。返回 (rows_or_None, info)。"""
    cand = _cand_rows(cand_timed)
    asr_all = [(_asr_t(x), _asr_txt(x)) for x in (asr_lines or [])]
    asr_all = [(t, s) for t, s in asr_all if s.strip()]
    try:
        import lyrics as lyr
        asr = [(t, s) for t, s in asr_all if not lyr._is_credit_line(s)]
    except Exception:
        asr = asr_all
    info = {'applied': False, 'orig_n': len(cand_timed or []), 'clean_cand_n': len(cand), 'reason': ''}
    if len(cand) < 5 or len(asr) < 4:
        info['reason'] = 'too_few_lines'
        return None, info

    matches, mstat = monophonic_align([r[1] for r in cand], asr, min_sim=0.42)
    info.update(mstat)
    sel_idx = map_sel_indices(cand, sel_texts) if sel_texts else None
    info['n_llm_sel_mapped'] = len(sel_idx) if sel_idx is not None else None

    keep_t = {i: (asr[ai][0], True, s) for i, (ai, s) in matches.items()}

    if sel_idx is not None and len(sel_idx) >= 5:
        chosen = sorted(i for i in sel_idx if 0 <= i < len(cand))
        lo_c, hi_c = chosen[0], chosen[-1]
        extra = [i for i in matches if lo_c < i < hi_c and matches[i][1] >= 0.60 and i not in sel_idx]
        chosen = sorted(set(chosen) | set(extra))
        info['n_strong_added_back'] = len(extra)
        anchored = [i for i in chosen if i in keep_t]
        info['n_chosen_anchored'] = len(anchored)

        over_selected = bool(len(asr) < 0.52 * len(chosen))
        info['over_selected_trim'] = over_selected

        if over_selected and len(anchored) >= max(4, int(0.20 * len(chosen))):
            # 保守裁剪原则：ASR 漏听不等于没唱，绝不因“无锚点”删除两个锚点之间的普通内嵌行；
            # 只清理首尾锚点之外明显未唱的引导/尾奏原词段，以及跨度极大的整段跳过空隙。
            a_first, a_last = min(anchored), max(anchored)
            keep_set = set(anchored)
            for i in chosen:
                if i in keep_t:
                    continue
                prev_a = [a for a in anchored if a < i]
                next_a = [a for a in anchored if a > i]
                if prev_a and next_a:
                    a0, a1 = prev_a[-1], next_a[0]
                    if (cand[a1][0] - cand[a0][0]) > 18.0 and (a1 - a0) >= 5:
                        continue
                    keep_set.add(i)
                elif not prev_a:
                    # 首锚点之前：仅当 LRC 间隔紧凑时保留前 2 行引子，其余视为未唱前奏段裁掉
                    if a_first - i <= 2 and (cand[a_first][0] - cand[i][0]) <= 8.0:
                        keep_set.add(i)
                else:
                    # 末锚点之后：仅保留紧邻的 1 行尾声
                    if i - a_last <= 1 and (cand[i][0] - cand[a_last][0]) <= 8.0:
                        keep_set.add(i)
            if len(keep_set) < 0.55 * len(asr) and len(chosen) >= 0.7 * len(asr):
                info['trim_reverted_under_asr_cov'] = True
                chosen_final = chosen
            else:
                chosen_final = sorted(keep_set)
        else:
            chosen_final = chosen
    else:
        chosen_final = sorted(i for i in matches if matches[i][1] >= 0.45)

    if len(chosen_final) < 5:
        info['reason'] = 'kept_lt_5'
        return None, info

    final_t = _interp_lrc_to_asr(chosen_final, cand, keep_t)
    rows = []
    for i in chosen_final:
        t = round(max(0.0, float(final_t[i])), 2)
        if rows and t <= rows[-1][0]:
            t = round(rows[-1][0] + 0.3, 2)
        rows.append([t, cand[i][1]])

    if guard_first_lag and rows:
        first_lag = rows[0][0] - asr[0][0]
        asr_span = max(1.0, asr[-1][0] - asr[0][0])
        info['first_lag_s'] = round(first_lag, 2)
        if first_lag > max(28.0, 0.35 * asr_span):
            info['reason'] = 'first_line_lag_too_large:%.1f' % first_lag
            return None, info

    info['kept_n'] = len(rows)
    info['removed_n'] = len(cand) - len(rows)
    info['applied'] = True
    return rows, info


def _norm_text_lines(lines):
    out = []
    for ln in lines or []:
        if isinstance(ln, (list, tuple)) and len(ln) >= 2:
            s = str(ln[1] or '').strip()
        else:
            s = str(ln or '').strip()
        if s:
            out.append(s)
    return out


def _to_cand_timed(rr):
    out = []
    for x in (rr or {}).get('lines') or []:
        if isinstance(x, (list, tuple)) and len(x) >= 2:
            try:
                t = float(x[0])
            except Exception:
                t = 0.0
            out.append([t, str(x[1] or '')])
    return out


def _clean_asr(asr_lines):
    out = [(_asr_t(x), _asr_txt(x)) for x in (asr_lines or [])]
    out = [(t, s) for t, s in out if s.strip()]
    try:
        import lyrics as lyr
        out = [(t, s) for t, s in out if not lyr._is_credit_line(s)]
    except Exception:
        pass
    return out


def axis_consistency(cand_timed, asr_lines):
    """返回原 LRC 轴与 ASR 人声轴的一致程度：(mad_s, n_good_lag, mstat, matches)。"""
    cand = _cand_rows(cand_timed)
    asc = _clean_asr(asr_lines)
    if len(cand) < 4 or len(asc) < 4:
        return 999.0, 0, {'n_anchors': 0, 'mean_sim': 0.0, 'asr_cov': 0.0}, {}
    matches, mstat = monophonic_align([r[1] for r in cand], asc, min_sim=0.42)
    lags = sorted(cand[li][0] - asc[ai][0] for li, (ai, sim) in matches.items() if sim >= 0.5)
    if len(lags) < 4:
        return 999.0, len(lags), mstat, matches
    med = lags[len(lags) // 2]
    devs = sorted(abs(x - med) for x in lags)
    mad = devs[len(devs) // 2]
    return round(mad, 3), len(lags), mstat, matches


def apply_llm_subset_to_cands(cands, item, dur, asr_lines, max_pool=6, tried=None, ctx=None):
    """对已通过基础校验的 P2 候选池做 LLM 子集抽取 + 人声对轴。返回 (new_cands, applied_bool)。"""
    if not cands or not asr_lines or len(asr_lines) < 4:
        return cands, False
    cfg = load_cfg()
    if not cfg.get('enabled', True):
        return cands, False
    dur_f = float(dur or 0.0)
    if dur_f > 600.0:
        return cands, False
    if ctx is not None:
        try:
            if ctx.is_cancelled():
                return cands, False
        except Exception:
            pass

    try:
        import model_auto_tier as _mat  # noqa: WPS433
        _mat.ensure_registered()
    except Exception:
        pass
    pid = str(cfg.get('provider_pid') or 'local_spark_1_7b')
    import lyric_llm_router as llr
    spec = llr.provider_info(pid, with_secret=True)
    if not spec or spec.get('kind') == 'online' or not _is_loopback_url(spec.get('base_url')):
        return cands, False
    if not _endpoint_alive(spec['base_url'], timeout=0.25):
        return cands, False

    # 原首位 LRC 轴本身已与 ASR 人声轴高度一致（去常数偏移后残差中位偏差 <=1.8s）时，不折腾原轴，零打扰放行
    try:
        _orig0_t = _to_cand_timed((cands[0][2] or {}))
        _mad0, _ng0, _mst0, _ = axis_consistency(_orig0_t, asr_lines)
        if _ng0 >= 6 and _mad0 <= 1.8 and (_mst0.get('mean_sim') or 0.0) >= 0.50:
            if tried is not None:
                tried.append({'stage': 'P2_llm_subset_align', 'source': str(cands[0][1] or ''), 'ok': False,
                              'reason': '原LRC轴与ASR人声一致(mad=%.2fs)，保持原轴不动' % _mad0})
            return cands, False
    except Exception:
        pass

    top_n = min(int(max_pool or cfg.get('max_pool') or 6), len(cands))
    norm_cands = []
    idx_map = []  # norm_cands position -> original cands index
    for i in range(top_n):
        entry = cands[i]
        rr = entry[2] or {}
        txt_lines = _norm_text_lines(rr.get('lines'))
        if len(txt_lines) < 3:
            continue
        mstr = str(rr.get('match') or '')
        tname, artist = mstr, ''
        if ' - ' in mstr:
            a, b = mstr.split(' - ', 1)
            tname, artist = a.strip(), b.strip()
        # 连续 C1..Ck 编号与提示词 few-shot 示例("c":"C2")一致，避免 1B 小模型照抄 C2 导致 chosen_candidate_id_not_in_topk
        cid_s = 'C%d' % (len(norm_cands) + 1)
        norm_cands.append({
            'candidate_id': cid_s,
            'lines': txt_lines,
            'track_name': tname or str((item or {}).get('title') or ''),
            'artist': artist,
            'source': str(entry[1] or ''),
            'duration_sec': dur_f,
        })
        idx_map.append((cid_s, i))
    if not norm_cands:
        return cands, False

    meta = {
        'key': str((item or {}).get('key') or ''),
        'bvid': str((item or {}).get('bvid') or ''),
        'title': str((item or {}).get('title') or (item or {}).get('search_title') or ''),
        'desc': str((item or {}).get('desc') or (item or {}).get('description') or '')[:300],
        'tags': (item or {}).get('tags') or '',
        'duration': dur_f,
    }
    def _attempt_once(pid_use, timeout_sec, is_fallback=False):
        sk = {'cache_response': False, 'top_k': 5, 'max_k': 6,
              'timeout_sec': float(timeout_sec), 'temperature': 0.0}
        t0 = time.time()
        r = llr.run_llm_opt(meta, asr_lines, norm_cands, pid_use, skill_overrides=sk)
        if ctx is not None:
            try:
                if ctx.is_cancelled():
                    return None
            except Exception:
                pass
        sel = r.get('selected_lines') or []
        llm_cid = str(r.get('chosen_cid') or r.get('chosen_candidate_id') or '')
        cid_to_orig = dict(idx_map)
        if r.get('status') != 'ok' or len(sel) < 5 or llm_cid not in cid_to_orig:
            try:
                if tried is not None:
                    tried.append({'stage': 'P2_llm_subset_align', 'source': pid_use, 'ok': False,
                                  'reason': 'LLM子集未产出有效选版/选行(status=%s, n_sel=%d)，保留原LRC候选' % (r.get('status'), len(sel))})
            except Exception:
                pass
            return None

        j_llm = cid_to_orig[llm_cid]
        orig_first_i = 0
        # 若 cands 第 0 个不在 norm_cands 里（极小概率），取第一个映射下标
        if orig_first_i not in cid_to_orig.values():
            orig_first_i = idx_map[0][1]
        orig_rr = cands[orig_first_i][2] or {}
        orig_cand_timed = _to_cand_timed(orig_rr)

        chosen_rr = cands[j_llm][2] or {}
        chosen_timed = _to_cand_timed(chosen_rr)
        sub_rows, sub_info = extract_subset_with_asr(chosen_timed, sel, asr_lines, dur_f)

        final_j = j_llm
        final_rows = sub_rows
        switch_blocked = None
        if j_llm != orig_first_i:
            # 换版防退化：LLM 换版后的整体候选读音证据不能明显劣于原首位
            orig_ev_matches, orig_ev = monophonic_align(
                [r[1] for r in _cand_rows(orig_cand_timed)],
                [(_asr_t(x), _asr_txt(x)) for x in asr_lines if _asr_txt(x).strip() and not _credit_only(x)], 0.42)
            llm_ev_matches, llm_ev = monophonic_align(
                [r[1] for r in _cand_rows(chosen_timed)],
                [(_asr_t(x), _asr_txt(x)) for x in asr_lines if _asr_txt(x).strip() and not _credit_only(x)], 0.42)
            orig_sc = orig_ev.get('mean_sim') or 0.0
            llm_sc = llm_ev.get('mean_sim') or 0.0
            if llm_sc < max(0.45, orig_sc - 0.02) or llm_ev.get('n_anchors', 0) < max(4, orig_ev.get('n_anchors', 0) - 4):
                switch_blocked = 'llm_cand_evidence_not_better(ms=%.3f/%.3f,anc=%d/%d)' % (
                    llm_sc, orig_sc, llm_ev.get('n_anchors', 0), orig_ev.get('n_anchors', 0))

        if switch_blocked:
            # 换版被拦：在原首位上尝试人声子集对轴
            o_sub, o_info = extract_subset_with_asr(orig_cand_timed, None, asr_lines, dur_f)
            final_j = orig_first_i
            final_rows = o_sub
            sub_info = o_info

        _min_anc = max(4, int(0.12 * len(final_rows))) if final_rows else 999
        if (not final_rows or len(final_rows) < int(cfg.get('min_lines') or 5)
                or int(sub_info.get('n_anchors') or 0) < _min_anc
                or float(sub_info.get('mean_sim') or 0.0) < 0.42):
            if sub_info.get('applied') and not sub_info.get('reason'):
                sub_info['reason'] = 'anchor_gate(n_anc=%s,ms=%s)' % (sub_info.get('n_anchors'), sub_info.get('mean_sim'))
            # 子集抽取失败：保留 lap/原池顺序（cands 原样），不强换
            try:
                if tried is not None:
                    tried.append({'stage': 'P2_llm_subset_align', 'source': pid_use, 'ok': False,
                                  'reason': '子集对轴未达安全门槛(reason=%s)，保留原LRC' % (sub_info.get('reason') or 'not_applied')})
            except Exception:
                pass
            return None

        sc_j, pid_j, _ = cands[final_j]
        rr_new = dict(cands[final_j][2] or {})
        rr_new['lines'] = final_rows
        rr_new['has_time'] = True
        rr_new['linewise_aligned'] = True
        rr_new['subset_extracted'] = True
        rr_new['asr_assisted'] = True
        rr_new.pop('trans', None)
        rr_new.pop('phonetics', None)
        rr_new['llm_subset'] = {
            'mode': 'llm_select_asr_align_v1', 'provider': pid_use, 'chosen_cid': llm_cid,
            'applied_on_first': final_j == orig_first_i, 'orig_lines': len(cands[final_j][2].get('lines') or []),
            'new_lines': len(final_rows), 'removed': int(sub_info.get('removed_n') or 0),
            'n_anchors': int(sub_info.get('n_anchors') or 0), 'mean_sim': sub_info.get('mean_sim'),
            'over_selected_trim': bool(sub_info.get('over_selected_trim')),
            'llm_wall_sec': r.get('llm_wall_sec'),
            'elapsed_s': round(time.time() - t0, 3),
            'switch_blocked': switch_blocked or '',
        }
        new_cands = [(sc_j, pid_j, rr_new)] + [cands[k] for k in range(len(cands)) if k != final_j]
        try:
            if tried is not None:
                tried.append({
                    'stage': 'P2_llm_subset_align', 'source': pid_use, 'ok': True,
                    'reason': ('LLM选版选行+人声子集对轴：候选#%d(%s) %d->%d行(剔除未唱%d句)，人声锚点%d个，耗时%.2fs' % (
                        final_j, pid_j, rr_new['llm_subset']['orig_lines'], len(final_rows),
                        rr_new['llm_subset']['removed'], rr_new['llm_subset']['n_anchors'],
                        rr_new['llm_subset']['elapsed_s']))[:180],
                })
        except Exception:
            pass
        if is_fallback:
            rr_new['llm_subset']['fallback_from'] = pid
        return new_cands

    _prim_t = float(cfg.get('timeout_sec') or 8.0)
    out_prim = _attempt_once(pid, _prim_t, False)
    if out_prim is not None:
        return out_prim, True

    # 第二意见兜底：主模型未产出有效子集或未过安全门时，若本机常驻 MiniCPM5-1B(18206) 在线且为 loopback，尝试一次。
    # 原轴已与 ASR 一致的正常歌在上面已早退，不会走到这里，零额外开销；兜底仍须通过同一锚点/换版防退化安全门。
    fb_pid = 'local_minicpm5_1b_q4'
    try:
        import os as _os_fb
        if str(_os_fb.environ.get('BM_SUBSET_MINICPM_FALLBACK', '1')) != '0' and pid != fb_pid and not cfg.get('disable_minicpm_fallback'):
            fb_url = 'http://127.0.0.1:18206/v1'
            fb_spec = llr.provider_info(fb_pid, with_secret=True) or {}
            fb_base = str(fb_spec.get('base_url') or fb_url)
            if _is_loopback_url(fb_base) and _endpoint_alive(fb_base, timeout=0.2):
                if tried is not None:
                    tried.append({'stage': 'P2_llm_subset_fallback_try', 'source': fb_pid, 'ok': True,
                                  'reason': '主模型子集未达门槛，调用常驻 MiniCPM5-1B 第二意见兜底（同安全门约束）'})
                out_fb = _attempt_once(fb_pid, min(6.0, _prim_t), True)
                if out_fb is not None:
                    return out_fb, True
    except Exception:
        pass
    return cands, False

def _credit_only(x):
    s = _asr_txt(x).strip()
    if len(s) < 2:
        return True
    try:
        import lyrics as lyr
        return bool(lyr._is_credit_line(s))
    except Exception:
        return False



def _clean_extra_queries(title):
    t = str(title or '').strip()
    out = []

    def add(q):
        q = re.sub(r'\s+', ' ', str(q or '')).strip(' -_|·:：,，。!！?？')
        if 2 <= len(q) <= 28 and q not in out and not q.lower().startswith(('http', 'www')):
            out.append(q)

    for m in re.findall(r'《([^》]{1,30})》', t):
        add(m)
        for part in re.split(r'[·•・—-]', m):
            if 2 <= len(part) <= 16 and not re.search(r'^(op|ed|ost|bgm)$', part, re.I):
                add(part)
    # 去未闭合尾括号（如“雨爱（宿舍版” -> “雨爱”）
    t_nounclose = re.sub(r'[（(\[【][^）)\]】]*$', ' ', t)
    t_clean = re.sub(r'[【\[（(][^】\]）)]*[】\]）)]', ' ', t_nounclose)
    t_clean = re.sub(r'「([^」]{1,20})」', r'\1', t_clean)
    for junk in (r'宿舍版', r'正式版', r'现场版', r'翻唱版?', r'cover', r'升\s*\d+\s*key', r'降\s*\d+\s*key',
                 r'戏腔', r'改部分词', r'高音', r'纯享版?', r'remastered', r'remaster', r'explicit', r'hi-res',
                 r'speed\s*up', r'sped\s*up', r'加速版?', r'变速版?', r'剪辑版?'):
        t_clean = re.sub(junk, ' ', t_clean, flags=re.I)
    add(t_clean)
    head = re.split(r'[-_—/]', t_clean)[0]
    add(head)
    for seg in re.split(r'\s+', t_clean):
        if re.search(r'[一-鿿]', seg) and 2 <= len(seg) <= 12:
            add(seg)
    return out[:6]


def _cjk_ratio(s):
    s = str(s or '')
    if not s:
        return 0.0
    cjk = sum(1 for ch in s if '\u4e00' <= ch <= '\u9fff')
    letters = sum(1 for ch in s if ch.isalnum() or '\u4e00' <= ch <= '\u9fff')
    return cjk / max(1, letters)


def _blob_key(texts):
    return re.sub(r'[^0-9A-Za-z一-鿿]', '', ''.join(texts[:10])).lower()[:160]


def _supp_fetch(pids, item, qs, budget_s=9.0):
    import threading
    import lyric_orchestrator as orch
    res = {}
    lock = threading.Lock()
    t0 = time.time()

    def work(pid):
        try:
            r = orch._fetch_provider_direct(pid, item, qs)
            if r and r.get('lines'):
                with lock:
                    res[pid] = r
        except Exception:
            pass

    ths = []
    for pid in pids:
        th = threading.Thread(target=work, args=(pid,), daemon=True)
        th.start()
        ths.append((pid, th))
    for pid, th in ths:
        rem = budget_s - (time.time() - t0)
        if rem <= 0:
            break
        th.join(timeout=min(6.0, max(0.2, rem)))
    return res


def _build_norm_cands(cand_tuples, dur_f, item):
    norm_cands, idx_map = [], []
    for pos, (pid_s, rr, sc_v) in enumerate(cand_tuples):
        txt_lines = _norm_text_lines(rr.get('lines'))
        if len(txt_lines) < 4:
            continue
        mstr = str(rr.get('match') or '')
        tname, artist = mstr, ''
        if ' - ' in mstr:
            a, b = mstr.split(' - ', 1)
            tname, artist = a.strip(), b.strip()
        cid_s = 'C%d' % (len(norm_cands) + 1)
        norm_cands.append({
            'candidate_id': cid_s, 'lines': txt_lines, 'track_name': tname or '',
            'artist': artist, 'source': str(pid_s or ''), 'duration_sec': dur_f,
        })
        idx_map.append((cid_s, pos))
    return norm_cands, idx_map


def try_rescue_lrc(item, dur, deadline=None, queries=None, rejected_pool=None, survivors=None,
                   tried=None, ctx=None, exclude=None, bili_ai_lines=None, asr_lines_override=None):
    """P2 常规曲库检索失败或被预筛硬门槛误杀时（即将掉到 B站AI字幕/ASR听写前），抢救官方原词 LRC。

    候选来源：① 预筛被拒/存活候选池；② 清洗标题后的补充检索（并发拉 netease/kugou/migu/kuwo）。
    证据来源：本机缓存 linewise/local ASR；无缓存 ASR 时退用 B站 AI 字幕时间轴作为弱锚点。
    严格门槛：读音单调锚点数/平均相似度/ASR覆盖率/首行延迟全部达标才采用，否则返回 None 原样回退。
    """
    cfg = load_cfg()
    if not cfg.get('enabled', True):
        return None
    dur_f = float(dur or 0.0)
    if dur_f <= 0 or dur_f > 600.0:
        return None
    if ctx is not None:
        try:
            if ctx.is_cancelled():
                return None
        except Exception:
            pass
    if deadline and time.time() > float(deadline) - 3.0:
        return None

    import lyrics as lyr
    import lyric_llm_router as llr
    if asr_lines_override and len(asr_lines_override) >= 6:
        asr_lines = [(float(x[0]), str(x[1])) for x in asr_lines_override
                     if isinstance(x, (list, tuple)) and len(x) >= 2 and str(x[1] or '').strip()]
        asr_tag = 'local_asr_fresh'
    else:
        asr_lines, asr_tag = lyr._asr_cached_lines(item)
    anchor_tag = str(asr_tag or 'local_asr')
    if len(asr_lines or []) < 6 and bili_ai_lines and len(bili_ai_lines) >= 6:
        asr_lines = bili_ai_lines
        anchor_tag = 'bili_ai_weak'
    if len(asr_lines or []) < 6:
        if tried is not None:
            tried.append({'stage': 'P2_llm_rescue', 'source': '', 'ok': False, 'reason': '无人声ASR/AI字幕锚点证据，跳过救援'})
        return None

    pid = str(cfg.get('provider_pid') or 'local_spark_1_7b')
    spec = llr.provider_info(pid, with_secret=True)
    if not spec or spec.get('kind') == 'online' or not _is_loopback_url(spec.get('base_url')):
        return None
    if not _endpoint_alive(spec['base_url'], timeout=0.25):
        return None

    t0 = time.time()
    excl = set(exclude or [])
    raw_entries = []  # (pid_s, rr, score)
    for tup in (survivors or []):
        try:
            sc_v, pid_s, rr = tup[0], tup[1], tup[2]
            if isinstance(rr, dict) and rr.get('lines'):
                raw_entries.append((str(pid_s), rr, float(sc_v or 0)))
        except Exception:
            continue
    for tup in (rejected_pool or []):
        try:
            sc_v, pid_s, rr = tup[0], tup[1], tup[2]
            if isinstance(rr, dict) and rr.get('lines'):
                raw_entries.append((str(pid_s), rr, float(sc_v or 0)))
        except Exception:
            continue

    # 补充干净检索词（解决未闭合括号/“宿舍版”等修饰词导致全网未命中）
    clean_qs = _clean_extra_queries((item or {}).get('title'))
    orig_qs = [q for q in (queries or []) if q]
    fetch_qs = []
    for q in clean_qs + orig_qs:
        if q not in fetch_qs:
            fetch_qs.append(q)
    fetch_qs = fetch_qs[:6]
    f_pids = [p for p in ('netease', 'kugou', 'migu', 'kuwo') if p not in excl]
    need_fetch = True
    if need_fetch and f_pids and fetch_qs and (not deadline or time.time() < float(deadline) - 8.0):
        rem_b = 8.0
        if deadline:
            rem_b = max(2.0, min(8.0, float(deadline) - time.time() - 2.0))
        got = _supp_fetch(f_pids, item, fetch_qs, budget_s=rem_b)
        for pid_s, r in got.items():
            raw_entries.append((pid_s, r, 0.0))
    elif not fetch_qs:
        pass

    asc = _clean_asr(asr_lines)
    asr_cjk = _cjk_ratio(''.join(s for _, s in asc))
    asr_txt_blob = ''.join(s for _, s in asc)

    # 去重 + 文字体系一致性 + 单调人声匹配预排序
    seen_keys = []
    scored_pool = []  # (rank_key, pid_s, rr, mstat, matches)
    for pid_s, rr, sc_v in raw_entries:
        cand_timed = _cand_rows(_to_cand_timed(rr))
        if len(cand_timed) < 6:
            continue
        ctxt = ' '.join(r[1] for r in cand_timed)
        if asr_cjk >= 0.50 and _cjk_ratio(ctxt) < 0.25:
            continue
        bk = _blob_key([r[1] for r in cand_timed])
        if not bk:
            continue
        dup = False
        for sk in seen_keys:
            if bk == sk or (len(bk) > 30 and difflib.SequenceMatcher(None, bk[:90], sk[:90]).ratio() >= 0.92):
                dup = True
                break
        if dup:
            continue
        seen_keys.append(bk)
        mstat_t = _to_cand_timed(rr)
        matches, mstat = monophonic_align([r[1] for r in cand_timed], asc, min_sim=0.42)
        anc = mstat.get('n_anchors') or 0
        ms = mstat.get('mean_sim') or 0.0
        cov = mstat.get('asr_cov') or 0.0
        if anc < 3:
            continue
        rk = round(cov * 30.0 + ms * 18.0 + min(anc, 25) * 0.35, 3)
        scored_pool.append((rk, pid_s, rr, mstat, cand_timed, matches))

    scored_pool.sort(key=lambda x: -x[0])
    top_pool = scored_pool[:10]
    if not top_pool:
        if tried is not None:
            tried.append({'stage': 'P2_llm_rescue', 'source': '', 'ok': False,
                          'reason': '候选池经过去重/语种/锚点预筛后为空(n_raw=%d)' % len(raw_entries)})
        return None

    cand_tuples = [(t[1], t[2], t[0]) for t in top_pool]
    norm_cands, idx_map = _build_norm_cands(cand_tuples, dur_f, item)
    meta = {
        'key': str((item or {}).get('key') or ''), 'bvid': str((item or {}).get('bvid') or ''),
        'title': str((item or {}).get('title') or ''), 'desc': str((item or {}).get('desc') or '')[:300],
        'tags': (item or {}).get('tags') or '', 'duration': dur_f,
    }
    sel = []
    llm_cid = ''
    llm_wall = 0.0
    llm_status = 'skip'
    if (not deadline or time.time() < float(deadline) - 2.0) and len(norm_cands) >= 2:
        sk = {'cache_response': False, 'top_k': 8, 'max_k': 10, 'max_tokens_cap': 384,
              'timeout_sec': float(cfg.get('timeout_sec') or 8.0), 'temperature': 0.0}
        try:
            r = llr.run_llm_opt(meta, asr_lines, norm_cands, pid, skill_overrides=sk)
            llm_status = str(r.get('status') or '')
            llm_wall = r.get('llm_wall_sec')
            if r.get('status') == 'ok' and len(r.get('selected_lines') or []) >= 5:
                sel = r.get('selected_lines') or []
                llm_cid = str(r.get('chosen_cid') or r.get('chosen_candidate_id') or '')
        except Exception as e:
            llm_status = 'exc:' + repr(e)[:40]

    cid_to_pos = {c: p for c, p in idx_map}
    order = []
    if llm_cid in cid_to_pos:
        order.append((cid_to_pos[llm_cid], sel))
    # 再补两个单调对齐分数最高的候选（不依赖 LLM 选行，纯锚点抽取）兜底
    for p in range(min(3, len(cand_tuples))):
        if all(p != q[0] for q in order):
            order.append((p, None))

    min_ms = 0.44 if anchor_tag == 'bili_ai_weak' else 0.52
    chosen_out = None
    reject_reasons = []
    for pos_i, sel_txt in order:
        pid_s, rr, _ = cand_tuples[pos_i]
        timed = _to_cand_timed(rr)
        rows, sinfo = extract_subset_with_asr(timed, sel_txt, asr_lines, dur_f)
        if not rows or len(rows) < 5:
            reject_reasons.append('%s:no_rows(%s)' % (pid_s, sinfo.get('reason')))
            continue
        nanc = int(sinfo.get('n_anchors') or 0)
        ms = float(sinfo.get('mean_sim') or 0.0)
        cov = float(sinfo.get('asr_cov') or 0.0)
        need_anc = max(5, int(0.20 * min(len(rows), len(asc))))
        if nanc < need_anc or ms < min_ms or cov < 0.34:
            reject_reasons.append('%s:weak(anc=%d/%d,ms=%.3f,cov=%.2f)' % (pid_s, nanc, need_anc, ms, cov))
            continue
        # 时间轴合理性抽检：最终行时间戳不超出真实人声范围太多，且不压行
        first_lag = rows[0][0] - asc[0][0]
        if first_lag > max(24.0, 0.30 * (asc[-1][0] - asc[0][0])):
            reject_reasons.append('%s:first_lag=%.1f' % (pid_s, first_lag))
            continue
        chosen_out = (pid_s, rr, rows, sinfo)
        break

    if chosen_out is None:
        if tried is not None:
            tried.append({'stage': 'P2_llm_rescue', 'source': '', 'ok': False,
                          'reason': ('LLM救援候选均未过严格人声门槛(' + '; '.join(reject_reasons[:3]) +
                                     ' llm_status=%s)' % llm_status)[:180]})
        return None

    pid_s, rr0, final_rows, sinfo = chosen_out
    rr_new = dict(rr0)
    rr_new['lines'] = final_rows
    rr_new['has_time'] = True
    rr_new['linewise_aligned'] = True
    rr_new['subset_extracted'] = True
    rr_new['asr_assisted'] = True
    rr_new['llm_rescue'] = True
    rr_new.pop('trans', None)
    rr_new.pop('phonetics', None)
    rr_new.pop('coverage_partial', None)
    if rr_new.get('coverage') == 'partial':
        rr_new.pop('coverage', None)
    rr_new['align_note'] = ('智能救援：本地LLM选版+人声实测子集对轴（%d->%d行，锚点%d个，锚点源%s），替代AI字幕听写' % (
        len(rr0.get('lines') or []), len(final_rows), sinfo.get('n_anchors') or 0, anchor_tag))
    rr_new['llm_subset'] = {
        'mode': 'llm_rescue_asr_align_v2', 'provider': pid, 'anchor_tag': anchor_tag,
        'orig_lines': len(rr0.get('lines') or []), 'new_lines': len(final_rows),
        'removed': int(sinfo.get('removed_n') or 0), 'n_anchors': int(sinfo.get('n_anchors') or 0),
        'mean_sim': sinfo.get('mean_sim'), 'asr_cov': sinfo.get('asr_cov'),
        'llm_status': llm_status, 'llm_wall_sec': llm_wall, 'elapsed_s': round(time.time() - t0, 2),
    }
    if tried is not None:
        tried.append({'stage': 'P2_llm_rescue', 'source': pid_s, 'ok': True,
                      'reason': 'LLM救援成功：%s %d->%d行 锚点%d ms=%.3f cov=%.2f 锚点源%s 总耗时%.1fs' % (
                          rr_new.get('match') or '', len(rr0.get('lines') or []), len(final_rows),
                          sinfo.get('n_anchors') or 0, float(sinfo.get('mean_sim') or 0),
                          float(sinfo.get('asr_cov') or 0), anchor_tag, time.time() - t0)})
    return rr_new


# ---------------------------------------------------------------------------
# 后台人声核验自纠错：P2 在尚无本曲 ASR 证据时提前收工且命中风险信号时挂接（用户无感）
# ---------------------------------------------------------------------------
_BG_VERIFY_LOCK = threading.Lock()
_BG_VERIFY_KEYS = {}        # key -> scheduled timestamp（去重，6 小时内不重复跑同一视频）
_BG_VERIFY_SEM = threading.Semaphore(1)   # 同一时刻最多 1 个后台核验在跑，绝不并发抢 GPU

_RISK_TITLE_RE = re.compile(
    r'填词|改词|改编|台词|混剪|串烧|拼接|鬼畜|翻唱|翻自|宿舍|片段|升\s*\d+\s*key|升\d+调|'
    r'0\.\d+\s*x|1\.\d+\s*x|加速|减速|变速|remix|mashup|cover|《[^》]{1,30}》[，,、\s]*但',
    re.I)


def _is_p0_locked(d):
    if not isinstance(d, dict):
        return False
    if d.get('confirmed_by_user') or d.get('manual_aligned'):
        return True
    if not d.get('lines') and str(d.get('source') or '') in ('lyrics_unreliable', 'meme_unreliable'):
        return True
    return False


def _same_lines(a, b, tol=0.05):
    if not isinstance(a, list) or not isinstance(b, list) or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        try:
            if abs(float(x[0]) - float(y[0])) > tol or str(x[1]) != str(y[1]):
                return False
        except Exception:
            return False
    return True


def needs_background_verify(item, served_result):
    """纯只读判断：当前发出的 P2 原词结果是否需要在后台补跑一次本机 ASR 做自纠错。"""
    try:
        if not isinstance(served_result, dict) or not served_result.get('ok'):
            return False
        if len(served_result.get('lines') or []) < 5:
            return False
        if served_result.get('manual_aligned') or served_result.get('confirmed_by_user'):
            return False
        if str(served_result.get('source') or '') not in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib'):
            return False
        if str(served_result.get('path_id') or '').startswith('P0_'):
            return False
        import lyrics as lyr
        try:
            asc, _tag = lyr._asr_cached_lines(item)
            if len(asc or []) >= 6:
                return False   # 生成阶段已有 ASR 证据，P2 核验/子集/救援已经参考过
        except Exception:
            pass
        if served_result.get('from_mix_fallback'):
            return True
        title = str((item or {}).get('title') or '')
        if _RISK_TITLE_RE.search(title):
            return True
        note = str(served_result.get('align_note') or '')
        return any(k in note for k in ('按比例', '重映射', '智能救援'))
    except Exception:
        return False


def schedule_background_verify(item, served_result):
    """启动 daemon 守护线程做无人值守人声核验；立即返回，绝不阻塞首次歌词展示。"""
    try:
        if not needs_background_verify(item, served_result):
            return False
        key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
        if not key:
            return False
        now = time.time()
        with _BG_VERIFY_LOCK:
            prev = _BG_VERIFY_KEYS.get(key)
            if prev and now - prev < 6 * 3600:
                return False
            _BG_VERIFY_KEYS[key] = now
            if len(_BG_VERIFY_KEYS) > 500:
                for k0 in list(_BG_VERIFY_KEYS.keys()):
                    if now - _BG_VERIFY_KEYS[k0] > 6 * 3600:
                        _BG_VERIFY_KEYS.pop(k0, None)
        it_copy = dict(item, key=key)
        res_copy = dict(served_result, lines=[list(x) for x in (served_result.get('lines') or [])])
        t = threading.Thread(target=_bg_verify_sem_wrap, args=(it_copy, res_copy),
                             daemon=True, name='lyric-bg-asr-verify-%s' % key[-6:])
        t.start()
        return True
    except Exception:
        return False


def _bg_verify_sem_wrap(item, served_result):
    with _BG_VERIFY_SEM:
        _bg_verify_worker(item, served_result)

def _bg_verify_worker(item, served_result):
    import lyrics as lyr
    import app
    key = str(item.get('key') or '')
    dur = float(item.get('duration') or item.get('dur') or 0)
    try:
        gen0 = None
        try:
            import lyric_task_manager as _ltm
            gen0 = _ltm.get_gen(key)
        except Exception:
            pass

        # 先复查 P0（调度到执行之间用户可能已手动固化）
        cur0 = lyr._read_cache(key)
        if _is_p0_locked(cur0):
            return

        # 后台跑全曲本地 ASR（GPU 忙/pending 时温和重试，绝不自己起进程）
        r_asr = None
        t_start = time.time()
        for attempt in range(8):
            if time.time() - t_start > 240:
                break
            try:
                r = lyr._fast_local_asr(item, manual=False)
            except Exception as e:
                app.log('bg verify _fast_local_asr err:', key, repr(e)[:100])
                r = {'ok': False, 'error': repr(e)[:80]}
            if isinstance(r, dict) and r.get('ok') and len(r.get('lines') or []) >= 4:
                r_asr = r
                break
            if isinstance(r, dict) and (r.get('forbidden') or r.get('code') == 'asr_not_ready'):
                return
            time.sleep(15.0 if (isinstance(r, dict) and (r.get('pending') or r.get('asr_busy'))) else 8.0)

        if not r_asr:
            app.log('bg verify give up (no ASR):', key)
            return

        # 与当前缓存再核对一次，防止替换了用户刚手动改的词
        cur1 = lyr._read_cache(key)
        if _is_p0_locked(cur1) or not _same_lines(cur1.get('lines') if isinstance(cur1, dict) else None,
                                                 served_result.get('lines')):
            return

        raw_l = r_asr.get('lines') or []
        asr_lines = []
        for x in raw_l:
            if not isinstance(x, (list, tuple)) or len(x) < 2:
                continue
            txt = str(x[1] or '').strip()
            try:
                if lyr._is_stock_asr_line(txt) or lyr._is_credit_line(txt):
                    continue
            except Exception:
                pass
            if txt:
                asr_lines.append((round(float(x[0]), 2), txt))
        if len(asr_lines) < 6:
            app.log('bg verify skip (too few clean ASR lines):', key, len(asr_lines))
            return

        served_l = served_result.get('lines') or []
        ratio, avg, _off = lyr._asr_match_info(served_l, asr_lines)
        # 误伤护栏：只有已发原词与实唱人声文本严重不符才替换
        if not (ratio < 0.30 and avg < 0.22):
            app.log('bg verify ok keep LRC:', key, 'ratio=%.3f avg=%.3f' % (ratio, avg))
            return

        old_match = str(served_result.get('match') or '')
        app.log('bg verify MISMATCH -> heal:', key, old_match, 'ratio=%.3f avg=%.3f' % (ratio, avg))

        out_new = None
        action = ''
        # a) 先尝试用刚拿到的真实人声去找真正匹配的原词子集（LLM 选版 + 严格人声门槛）
        try:
            tried_r = []
            rr = try_rescue_lrc(item, dur or 0, deadline=time.time() + 50.0, queries=None,
                                tried=tried_r, asr_lines_override=asr_lines)
            if rr and rr.get('lines') and len(rr['lines']) >= 5:
                r_ratio, _r_avg, _ = lyr._asr_match_info(rr['lines'], asr_lines)
                if r_ratio >= max(0.40, ratio + 0.20):
                    out_new = dict(rr)
                    out_new.pop('trans', None)
                    out_new['align_note'] = ('后台人声核验自动换版纠错（原错配「%s」ASR命中率仅%.0f%%）：' % (old_match, ratio * 100)
                                             + str(rr.get('align_note') or ''))
                    action = 'rescue_lrc'
                    app.log('bg verify rescue lrc chosen:', key, rr.get('match'), 'r_ratio=%.3f' % r_ratio)
        except Exception as e:
            app.log('bg verify rescue err:', key, repr(e)[:100])

        # b) 没有合格原词（如 AI 改词/台词混剪）：换成本机原声识别的真实唱词/台词，绝不硬套错歌原词
        if out_new is None:
            out_new = lyr._asr_lyric_result(item, r_asr, lang_lbl=str(r_asr.get('lang') or ''))
            out_new['source_name'] = '本机AI原声识别（后台人声核验纠错）'
            out_new['path_id'] = 'P5_asr_self_heal'
            out_new['align_note'] = ('后台人声核验：原匹配「%s」与实唱人声严重不符（ASR命中率仅%.0f%%），'
                                     '已自动改成本机识别的真实唱词/台词（含口音/空耳误差以原声为准）' % (old_match, ratio * 100))
            action = 'asr_transcript'

        out_new.update({
            'ok': True, 'key': key, 'lyric_ver': lyr.LYRIC_CACHE_VER, 'cached': False,
            'source': out_new.get('source') or 'asr_local',
            'self_healed': {
                'from_match': old_match, 'from_source': served_result.get('source'),
                'asr_hit_ratio': round(ratio, 3), 'asr_avg_sim': round(avg, 3), 'action': action,
            },
        })
        out_new.pop('lyric_engine_v2', None)
        out_new.pop('lyric_v2_preview', None)
        try:
            lyr._ensure_phonetics_synced(out_new)
        except Exception:
            out_new.pop('phonetics', None)
        if isinstance(out_new.get('trans'), list) and len(out_new['trans']) != len(out_new.get('lines') or []):
            out_new.pop('trans', None)

        # 写前三重核验：P0 锁未出现、缓存仍是本次发出的那份（未被人手/其它任务改动）、代际未变
        cur2 = lyr._read_cache(key)
        if _is_p0_locked(cur2) or not _same_lines(cur2.get('lines') if isinstance(cur2, dict) else None,
                                                 served_result.get('lines')):
            app.log('bg verify abort write (cache changed):', key)
            return
        ok_w = lyr._write_cache(key, dict(out_new, cached=False), expected_gen=gen0)
        app.log('bg verify heal written:', key, action, 'lines=%d' % len(out_new.get('lines') or []), 'ok=%s' % ok_w)
    except Exception as e:
        try:
            import app as _app
            _app.log('bg verify worker err:', key, repr(e)[:120])
        except Exception:
            pass
