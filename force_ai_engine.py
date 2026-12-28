# -*- coding: utf-8 -*-
"""force_ai_engine.py —— 「强制使用 AI 生成（最高性能预算全流程）」核心与后台任务。

与默认自适应策略的区别：
  - 默认策略在规则高置信时 rule_only 直通、LLM 门控默认关闭（eco/balanced 全关、quality 仅版本冲突开），
    或直接用线上 LRC/缓存短路，用户几乎看不到 AI 痕迹。
  - 本模块在真实业务流中强制执行完整链路：
      人声分离（按预算选 RoFormer/MDX） -> 纯净人声 ASR（按预算选 Turbo/Small GPU 或 CPU int8）
      -> 线上多源原词候选池 -> 强制 LLM 找词/选句（绕过规则直通门控；本地特化模型优先，弃答/失败可升级下一模型）
      -> 幻觉护栏 escape==0 校验 + 选句单调映射回原候选 LRC 时间轴
      -> P0 锁定复检 + 安全写缓存（lyr._write_cache）并读回核对。

安全约束：
  - P0 固化 / 手动对轴 / 宁缺勿错锁定曲绝不覆盖，直接返回 locked=True 说明。
  - 不 import vocal_separator_pro（避免 8766 主进程 CUDA_VISIBLE_DEVICES 被改成 -1）。
  - 人声分离一律走 media_tier_policy.run_separation 的 sep_env 子进程；不触碰 KTV 伴奏缓存与 sep_active.json。
  - 评测模式 write=False 时只读运行，不写歌词缓存。
"""
from __future__ import annotations

import copy
import difflib
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

_ENGINE_VERSION = 'fa1.0'

# 预设链：强制模式与 run_auto 不同——干净弃答(abstain)也继续尝试下一个更强模型，但全程护栏不放宽
PROVIDER_PRESETS = {
    'auto': ['local_spark_1_7b', 'online_deepseek', 'local_minicpm5_1b_q4'],
    'local_only': ['local_spark_1_7b', 'local_minicpm5_1b_q4'],
    'online_first': ['online_deepseek', 'local_spark_1_7b', 'local_minicpm5_1b_q4'],
    'online_glm': ['custom_glm', 'local_spark_1_7b'],
}

_PIPE_LOCK = threading.Lock()  # 全流程串行执行（保护显存与 GPU 互斥槽）

_JOBS_LOCK = threading.Lock()
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_BY_KEY: Dict[str, str] = {}
_JOBS_MAX = 40


def _line_text(x: Any) -> str:
    if isinstance(x, (list, tuple)) and len(x) >= 2:
        return str(x[1] or '').strip()
    if isinstance(x, dict):
        return str(x.get('text') or x.get('t') or '').strip()
    return str(x or '').strip()


def _line_time(x: Any) -> float:
    if isinstance(x, (list, tuple)) and len(x) >= 1:
        try:
            return float(x[0] or 0.0)
        except Exception:
            return 0.0
    if isinstance(x, dict):
        try:
            return float(x.get('start', x.get('t0', 0.0)) or 0.0)
        except Exception:
            return 0.0
    return 0.0


def _cmp_norm(s: Any) -> str:
    return re.sub(r'[^0-9A-Za-z一-鿿぀-ヿ가-힣]', '', str(s or ''))


def _char_sim(a: Sequence[Any], b: Sequence[Any]) -> float:
    """两段歌词文本的字符相似度（忽略标点空白，排除常见署名行干扰）。"""
    ta = _cmp_norm(''.join(_line_text(x) for x in (a or []) if not _is_credit(_line_text(x))))
    tb = _cmp_norm(''.join(_line_text(x) for x in (b or []) if not _is_credit(_line_text(x))))
    if not ta or not tb:
        return 0.0
    return round(difflib.SequenceMatcher(None, ta, tb, autojunk=False).ratio(), 4)


def _script_profile(lines: Sequence[Any]) -> Dict[str, float]:
    kana = hangul = han = tot = 0
    for x in (lines or []):
        t = _line_text(x)
        if _is_credit(t):
            continue
        for ch in t:
            o = ord(ch)
            if 0x3040 <= o <= 0x30FF:
                kana += 1
                tot += 1
            elif 0xAC00 <= o <= 0xD7AF or 0x1100 <= o <= 0x11FF:
                hangul += 1
                tot += 1
            elif 0x4E00 <= o <= 0x9FFF:
                han += 1
                tot += 1
            elif ch.isalnum():
                tot += 1
    if tot <= 0:
        return {'kana': 0.0, 'hangul': 0.0, 'han': 0.0, 'tot': 0}
    return {'kana': round(kana / tot, 3), 'hangul': round(hangul / tot, 3), 'han': round(han / tot, 3), 'tot': tot}


def _script_mismatch_reason(asr_lines: Sequence[Any], cand_lines: Sequence[Any]) -> str:
    pa = _script_profile(asr_lines)
    pc = _script_profile(cand_lines)
    if pa.get('tot', 0) < 40 or pc.get('tot', 0) < 40:
        return ''
    if pa['kana'] >= 0.15 and pc['kana'] < 0.03 and pc['hangul'] < 0.05:
        return 'script_guard:日文粗稿(假名%.2f)配非日文候选(假名%.2f)' % (pa['kana'], pc['kana'])
    if pa['hangul'] >= 0.25 and pc['hangul'] < 0.08:
        return 'script_guard:韩文粗稿(谚文%.2f)配非韩文候选(谚文%.2f)' % (pa['hangul'], pc['hangul'])
    if pa['kana'] < 0.02 and pa['han'] >= 0.5 and pc['kana'] >= 0.20 and pc['hangul'] < 0.05:
        return 'script_guard:中文粗稿配日文候选(假名%.2f)' % pc['kana']
    return ''


_LYR_CACHE = None


def _get_lyr():
    global _LYR_CACHE
    if _LYR_CACHE is None:
        import lyrics as _l
        _LYR_CACHE = _l
    return _LYR_CACHE


def _is_credit(txt: str) -> bool:
    lyr = _get_lyr()
    t = str(txt or '').strip()
    if not t:
        return True
    if len(t) <= 1:
        return True
    if re.match(r'^(作词作曲|作词|作曲|编曲|词曲|Lyricist|Composer|Author|Arranger|Mix|和声|混音|制作人)\s*[:：]', t, re.I):
        return True
    if re.match(r'^(作詞|作词|作曲|编曲|編曲|詞)(\s|・|:|：)', t) and len(t) <= 32:
        return True
    if re.match(r'^.{1,28}[（(].{2,50}[)）]\s*[-－—]\s*\S', t) and len(t) <= 90:
        return True
    if re.match(r'^[A-Za-z .&/@()\-]{1,36}[:：]', t) and re.search(
            r'Guitar|Bass|Piano|Drums|Keyboard|Strings|Arranger|Composer|Producer|Lyricist|Vocal|Mix|Master|Programmer|Chorus|Synth|Track|Engineer|Editing|Recording|Digital|Harmony|Background|Supervis', t, re.I):
        return True
    if re.match(r'^(录音|混音|母带|后期|监制|制作人|和声|和音|吉他|贝斯|键盘|鼓手|鼓|弦乐|修音|调校|填词|翻唱|演唱|视频制作|策划)\s*[:：]\s*\S', t) and len(t) <= 60:
        return True
    try:
        if lyr._is_credit_any(t):
            return True
    except Exception:
        pass
    return False


def _aln_norm(s: Any) -> str:
    lyr = _get_lyr()
    t = str(s or '')
    try:
        t = lyr._to_simp(t)
    except Exception:
        pass
    try:
        t = lyr._ja_norm_txt(t)
    except Exception:
        t = t.lower()
    return ''.join(ch for ch in t if ch.isalnum())


def _aln_sim(a: str, b: str) -> float:
    lyr = _get_lyr()
    na, nb = _aln_norm(a), _aln_norm(b)
    if len(na) < 2 or len(nb) < 2:
        return 0.0
    try:
        return float(lyr._ja_sim(na, nb))
    except Exception:
        pass
    if na == nb:
        return 1.0
    if len(na) >= 3 and na in nb:
        return min(0.95, 0.80 + 0.12 * len(na) / len(nb))
    if len(nb) >= 3 and nb in na:
        return min(0.95, 0.80 + 0.12 * len(nb) / len(na))
    return difflib.SequenceMatcher(None, na, nb, autojunk=False).ratio()


def _fallback_timed_from_asr(selected: Sequence[str], asr_lines: Sequence[Any], dur: float = 0.0):
    """候选没有带时间歌词/时间轴与选句无法一一对应时：用选句文本与 ASR 行做单调相似度对齐，生成可用时间草案。"""
    try:
        sel = [str(x or '').strip() for x in (selected or []) if str(x or '').strip()]
        asr = [[_line_time(x), _line_text(x)] for x in (asr_lines or []) if not _is_credit(_line_text(x)) and len(_aln_norm(_line_text(x))) >= 2]
        if len(sel) < 5 or len(asr) < 4:
            return None
        N, M = len(sel), len(asr)
        dp = [[0.0] * (M + 1) for _ in range(N + 1)]
        for i in range(1, N + 1):
            for j in range(1, M + 1):
                sim = _aln_sim(sel[i - 1], asr[j - 1][1])
                best = max(dp[i][j - 1], dp[i - 1][j])
                if sim >= 0.38:
                    best = max(best, dp[i - 1][j - 1] + 2.0 * sim)
                dp[i][j] = best
        pairs = []
        i, j = N, M
        while i > 0 and j > 0:
            sim = _aln_sim(sel[i - 1], asr[j - 1][1])
            if sim >= 0.38 and abs(dp[i][j] - (dp[i - 1][j - 1] + 2.0 * sim)) < 1e-6:
                pairs.append((i - 1, asr[j - 1][0])); i -= 1; j -= 1
            elif dp[i - 1][j] >= dp[i][j - 1]:
                i -= 1
            else:
                j -= 1
        pairs.reverse()
        amap = {}
        for idx, t in pairs:
            if idx not in amap:
                amap[idx] = float(t)
        if not amap:
            t0 = float(asr[0][0]); t1 = float(dur or (asr[-1][0] + 3.0))
            if t1 <= t0: t1 = t0 + max(10.0, len(sel) * 2.0)
            amap = {k: t0 + (t1 - t0) * k / max(1, N - 1) for k in range(N)}
        times = []
        for k in range(N):
            if k in amap:
                times.append(amap[k])
            else:
                prev_k = max([q for q in range(k) if q in amap], default=None)
                next_k = min([q for q in range(k + 1, N) if q in amap], default=None)
                if prev_k is not None and next_k is not None:
                    t = amap[prev_k] + (amap[next_k] - amap[prev_k]) * (k - prev_k) / max(1, next_k - prev_k)
                elif prev_k is not None:
                    t = amap[prev_k] + (k - prev_k) * 2.0
                elif next_k is not None:
                    t = amap[next_k] - (next_k - k) * 2.0
                else:
                    t = float(k) * 2.0
                times.append(t)
        cap = float(dur) - 1.0 if dur and float(dur) > 5 else max(times) + 2.0
        out = []; last = -1e9
        for k in range(N):
            t = max(0.0, min(cap, float(times[k])))
            if t < last + 0.2: t = last + 0.2
            last = t
            out.append([round(t, 3), sel[k]])
        return out if len(out) >= 5 else None
    except Exception:
        return None


def _align_timed_to_asr(timed: Sequence[Any], asr_lines: Sequence[Any], dur: float = 0.0):
    lyr = _get_lyr()
    """LLM 选出的线上原词保留文字与行序，时间轴贴合本视频 ASR 人声时间轴。
    返回 (aligned_lines, info)。只改时间戳，绝不改字、不增删行。
    """
    raw = [[round(_line_time(x), 2), _line_text(x)] for x in (timed or [])]
    asr = [[_line_time(x), _line_text(x)] for x in (asr_lines or []) if not _is_credit(_line_text(x)) and len(_aln_norm(_line_text(x))) >= 2]
    info = {'mode': 'lrc_native_kept', 'applied': False, 'n_anchors': 0, 'verify_ratio': 0.0}
    if len(raw) < 5 or len(asr) < 4:
        return raw, info
    off, sc, ginfo = 0.0, 1.0, {}
    try:
        off, sc, ginfo = lyr._fit_lrc_to_asr(raw, asr_lines, dur)
    except Exception:
        pass
    info['global_offset'] = off
    info['global_scale'] = sc
    info['verify_ratio'] = float(ginfo.get('verify_ratio') or 0.0)

    # 非署名行索引
    L = [(i, _line_time(raw[i]), _line_text(raw[i])) for i in range(len(raw)) if not _is_credit(_line_text(raw[i])) and len(_aln_norm(_line_text(raw[i]))) >= 2]
    N, M = len(L), len(asr)
    # 单调锚点 DP（得分 = 2*文本相似 - 与全局时间预估偏差惩罚）
    n_neg = -1e9
    dp = [[0.0] * (M + 1) for _ in range(N + 1)]
    for i in range(1, N + 1):
        _, lt, ltxt = L[i - 1]
        exp_t = lt * (sc or 1.0) + (off or 0.0)
        for j in range(1, M + 1):
            at, atxt = asr[j - 1][0], asr[j - 1][1]
            s = _aln_sim(ltxt, atxt)
            best = max(dp[i][j], dp[i - 1][j], dp[i][j - 1])
            if s >= 0.42:
                tpen = min(1.6, 0.035 * abs(at - exp_t))
                mscore = dp[i - 1][j - 1] + (2.0 * s - tpen)
                if mscore > best:
                    best = mscore
            dp[i][j] = best
    pairs = []
    i, j = N, M
    while i > 0 and j > 0:
        lt, ltxt = L[i - 1][1], L[i - 1][2]
        at, atxt = asr[j - 1][0], asr[j - 1][1]
        s = _aln_sim(ltxt, atxt)
        exp_t = lt * (sc or 1.0) + (off or 0.0)
        tpen = min(1.6, 0.035 * abs(at - exp_t))
        if s >= 0.42 and abs(dp[i][j] - (dp[i - 1][j - 1] + 2.0 * s - tpen)) < 1e-6:
            pairs.append((lt, at, s))
            i -= 1
            j -= 1
        elif dp[i - 1][j] >= dp[i][j - 1]:
            i -= 1
        else:
            j -= 1
    pairs.reverse()
    # 去重保持时间与行严格递增
    clean_pairs = []
    for lt, at, s in pairs:
        if clean_pairs and (lt <= clean_pairs[-1][0] + 0.3 or at <= clean_pairs[-1][1] + 0.4):
            continue
        clean_pairs.append((lt, at, s))
    info['n_anchors'] = len(clean_pairs)

    _asr_max_t = max(a[0] for a in asr) if asr else 0.0
    _cap = max(12.0, (float(dur) - 1.2) if dur and float(dur) > 20 else (_asr_max_t + 6.0))
    # 评测只跑前 115s 时，只保留落在 ASR 实际覆盖窗口内的行用于对照与写回展示过滤（时间仍限制在曲长内）
    def _dedup_min_gap(vals, min_gap=1.2):
        res = []
        for v in vals:
            if res and v < res[-1] + min_gap:
                v = res[-1] + min_gap
            res.append(round(max(0.0, v), 2))
        return res

    def _mono_finish(vals, min_gap=2.0):
        vals = [max(0.0, float(v)) for v in vals]
        out_v = []
        for v in vals:
            if out_v and v < out_v[-1] + min_gap:
                v = out_v[-1] + min_gap
            out_v.append(v)
        if out_v and out_v[-1] > _cap:
            lo = min(1.5, _cap * 0.02)
            hi = max(lo + 2.0 * max(1, len(out_v) - 1), _cap)
            if hi > _cap:
                lo = min(vals[0], _cap * 0.05)
                hi = _cap
            span0 = max(1.0, out_v[-1] - out_v[0])
            out_v = [lo + (v - out_v[0]) / span0 * (hi - lo) for v in out_v]
            out_v = _dedup_min_gap(out_v, min_gap=max(0.8, min(1.2, (_cap - lo) / max(1, len(out_v)))))
        return [round(v, 2) for v in out_v]

    if len(clean_pairs) >= 4 and len(clean_pairs) >= max(4, int(0.22 * N)):
        xs = [p[0] for p in clean_pairs]
        ys = [p[1] for p in clean_pairs]
        # 原始（未偏移）锚点平均绝对偏差
        err_before = sum(abs(a - l) for l, a, _ in clean_pairs) / len(clean_pairs)
        # 全局偏移下锚点平均绝对偏差
        err_glob = sum(abs(a - (l * (sc or 1.0) + (off or 0.0))) for l, a, _ in clean_pairs) / len(clean_pairs)
        new_t = []
        for row in raw:
            lt = _line_time(row)
            if lt <= xs[0]:
                v = ys[0] + (lt - xs[0])  # 末端外推用 1:1 偏移防漂移
            elif lt >= xs[-1]:
                v = ys[-1] + (lt - xs[-1])
            else:
                k = 0
                while k + 1 < len(xs) and xs[k + 1] < lt:
                    k += 1
                span = max(1e-3, xs[k + 1] - xs[k])
                frac = (lt - xs[k]) / span
                v = ys[k] + frac * (ys[k + 1] - ys[k])
            new_t.append(v)
        vals = _mono_finish(new_t)
        err_after = sum(abs(ys[k] - vals[[_line_time(r) for r in raw].index(xs[k]) if False else 0]) for k in range(0))
        # 精确重算对齐后锚点残差
        raw_ts = [_line_time(r) for r in raw]
        anchor_new = []
        for l0 in xs:
            idx = min(range(len(raw_ts)), key=lambda z: abs(raw_ts[z] - l0))
            anchor_new.append(vals[idx])
        err_after = sum(abs(ys[k] - anchor_new[k]) for k in range(len(ys))) / len(ys)
        info.update({
            'mode': 'asr_anchor_interp', 'applied': True,
            'mean_abs_err_before_s': round(err_before, 2),
            'mean_abs_err_global_s': round(err_glob, 2),
            'mean_abs_err_after_s': round(err_after, 2),
        })
        return [[vals[k], raw[k][1]] for k in range(len(raw))], info

    if info['verify_ratio'] >= 0.45 and (abs(off) >= 0.5 or abs((sc or 1.0) - 1.0) >= 0.008):
        new_t = _mono_finish([lt * (sc or 1.0) + (off or 0.0) for lt in [_line_time(r) for r in raw]])
        info.update({'mode': 'global_offset_scale', 'applied': True})
        return [[new_t[k], raw[k][1]] for k in range(len(raw))], info

    vals = _mono_finish([_line_time(r) for r in raw])
    return [[vals[k], raw[k][1]] for k in range(len(raw))], info


def _clean_lines_for_sim(lines: Sequence[Any]) -> List[str]:
    return [_line_text(x) for x in (lines or []) if not _is_credit(_line_text(x)) and len(_cmp_norm(_line_text(x))) >= 2]


def _ensure_duration_valid(timed: Sequence[Any], asr_lines: Sequence[Any], dur: float, item: Dict[str, Any]):
    lyr = _get_lyr()
    """保证写回 lines 通过 lyr._validate_lines（避免被 P0_cache_hit 判不健康后遭官方 LRC 覆盖）。"""
    rows = [[round(max(0.0, _line_time(x)), 2), _line_text(x)] for x in (timed or [])]
    if not dur or dur < 20:
        return rows, {'valid': True, 'rescaled': False}
    try:
        mr = lyr.regular_cover_min_ratio(item, dur)
    except Exception:
        mr = 0.5
    try:
        ok0, why0 = lyr._validate_lines(rows, dur, True, min_ratio=mr)
    except Exception as e:
        ok0, why0 = False, str(e)[:80]
    if ok0 and (not rows or rows[-1][0] <= dur - 0.3):
        return rows, {'valid': True, 'rescaled': False, 'reason': why0}
    asr_ts = sorted(_line_time(x) for x in (asr_lines or []) if _line_time(x) > 0)
    a0 = asr_ts[0] if asr_ts else min((r[0] for r in rows), default=0.0)
    a_end = (asr_ts[-1] + 8.0) if asr_ts else (dur - 3.0)
    t0 = max(0.0, min(a0, dur * 0.2))
    t1 = max(t0 + 20.0, min(float(dur) - 2.0, a_end))
    if t1 > float(dur) - 1.0:
        t1 = float(dur) - 1.2
    ts0 = [r[0] for r in rows]
    lmin = min(ts0) if ts0 else 0.0
    lspan = max(1.0, (max(ts0) if ts0 else 1.0) - lmin)
    out_r = []
    prev = -1.0
    for idx, r in enumerate(rows):
        v = t0 + (r[0] - lmin) / lspan * (t1 - t0)
        v = round(max(0.0, v), 2)
        if out_r and v < out_r[-1][0] + 1.5:
            v = round(out_r[-1][0] + 1.5, 2)
        out_r.append([v, r[1]])
    # 若最小间隔压缩后末尾仍超时长，直接均匀铺到 [t0, t1]
    if out_r and out_r[-1][0] > dur - 1.0:
        out_r = [[round(t0 + (t1 - t0) * i / max(1, len(rows) - 1), 2), r[1]] for i, r in enumerate(rows)]
    try:
        ok2, why2 = lyr._validate_lines(out_r, dur, True, min_ratio=mr)
    except Exception as e:
        ok2, why2 = False, str(e)[:80]
    return out_r, {'valid': bool(ok2), 'rescaled': True, 'reason_before': why0, 'reason': why2}


def _pair_diffs(before_lines: Sequence[Any], after_lines: Sequence[Any], limit: int = 12, skip_substrs: Sequence[str] = ()) -> List[Dict[str, Any]]:
    """生成直观的「改前错句 -> 改后正句」对照样本。
    用归一化文本做行序对齐，按差异块成组；跳过仅断句/空格差异（相似度>=0.94 且行数比接近）的块。
    """
    b = [x for x in (before_lines or []) if not _is_credit(_line_text(x)) and len(_cmp_norm(_line_text(x))) >= 2]
    _sk = [_aln_norm(z) for z in (skip_substrs or ()) if len(_aln_norm(z)) >= 3]
    a = [x for x in (after_lines or []) if not _is_credit(_line_text(x)) and len(_cmp_norm(_line_text(x))) >= 2
         and not any(k in _aln_norm(_line_text(x))[:18] for k in _sk)]
    bt = [_line_text(x) for x in b]
    at = [_line_text(x) for x in a]
    sm = difflib.SequenceMatcher(None, [_aln_norm(x) for x in bt], [_aln_norm(x) for x in at], autojunk=False)
    out: List[Dict[str, Any]] = []
    b_max_t = max([_line_time(x) for x in b] or [0.0])
    t_limit = b_max_t + 8.0 if b_max_t > 0 else 1e9
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == 'equal':
            continue
        t_ref0 = _line_time(a[j1]) if j1 < len(a) else (_line_time(b[i1]) if i1 < len(b) else 0.0)
        if t_ref0 > t_limit:
            continue
        nb = ' '.join(bt[i1:min(i2, i1 + 3)]).strip()[:90]
        na = ' '.join(at[j1:min(j2, j1 + 3)]).strip()[:90]
        sim_ba = difflib.SequenceMatcher(None, _aln_norm(nb), _aln_norm(na), autojunk=False).ratio() if (nb and na) else 0.0
        if tag == 'equal':
            continue
        if not nb and not na:
            continue
        if nb and na and sim_ba >= 0.94 and abs((i2 - i1) - (j2 - j1)) <= 1:
            continue
        if not nb:
            kind = '漏句补全'
        elif not na:
            kind = '冗余行清理'
        else:
            kind = '错字/错句修正'
        t_ref = _line_time(a[j1]) if j1 < len(a) else (_line_time(b[i1]) if i1 < len(b) else 0.0)
        out.append({
            'kind': kind, 'before': nb, 'after': na,
            't': round(t_ref, 2), 'sim_before': round(sim_ba, 3),
        })
        if len(out) >= limit:
            return out
    return out


def _sim_line_to_ref(asr_lines: Sequence[Any], ref_lines: Sequence[Any]) -> float:
    # ASR 行序与线上 LRC 行序常有出入，用整段拼接相似度衡量整体错字漏句程度
    return _char_sim(asr_lines, ref_lines)


def _resolve_chain(body: Optional[Dict[str, Any]]) -> List[str]:
    body = body or {}
    explicit = body.get('providers')
    if isinstance(explicit, (list, tuple)) and explicit:
        return [str(x).strip() for x in explicit if str(x).strip()][:5]
    prov = str(body.get('provider') or '').strip()
    if prov and prov.lower() not in ('auto', 'default', 'smart'):
        return [prov]
    preset = str(body.get('provider_preset') or prov or 'auto').strip().lower()
    return list(PROVIDER_PRESETS.get(preset, PROVIDER_PRESETS['auto']))


def _short_prov_name(pid: str) -> str:
    m = {
        'local_spark_1_7b': 'Spark-X2.6-1.7B',
        'local_minicpm5_1b_q4': 'MiniCPM5-1B',
        'online_deepseek': 'DeepSeek',
        'custom_glm': 'GLM-4-Flash',
        'online_ling': 'Ling',
    }
    return m.get(str(pid), str(pid))


def run_force_ai_pipeline(item: Dict[str, Any], opts: Optional[Dict[str, Any]] = None,
                          on_progress: Optional[Callable[[str, float], None]] = None) -> Dict[str, Any]:
    """同步执行强制 AI 全流程（内部持有 _PIPE_LOCK 串行运行，避免显存叠加）。"""
    opts = dict(opts or {})

    def _prog(msg: str, pct: float):
        if callable(on_progress):
            try:
                on_progress(str(msg)[:100], round(float(pct), 1))
            except Exception:
                pass

    t_all = time.time()
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '').strip()
    if not key:
        return {'ok': False, 'key': '', 'error': '缺少曲目 key', 'message': '缺少曲目 key'}
    item['key'] = key

    with _PIPE_LOCK:
        return _run_force_ai_locked(item, opts, _prog, t_all)


def _run_force_ai_locked(item: Dict[str, Any], opts: Dict[str, Any],
                         _prog: Callable[[str, float], None], t_all: float) -> Dict[str, Any]:
    key = str(item.get('key') or item.get('bvid') or '').strip()
    import lyrics as lyr
    import lyric_auto_prod as lap_prod
    import llm_lyric_bridge as br
    import lyric_llm_router as llr
    import media_tier_policy as mtp
    import mcp_lyric_ops as mops

    do_write = bool(opts.get('write', True))
    media_budget = str(opts.get('media_budget') or 'quality').strip().lower()
    if media_budget not in ('auto', 'eco', 'balanced', 'quality'):
        media_budget = 'quality'
    hw_ov = opts.get('hw') if isinstance(opts.get('hw'), dict) else None

    try:
        before_cache = lyr._read_cache(key)
    except Exception:
        before_cache = None
    before_lines = list(before_cache.get('lines') or []) if isinstance(before_cache, dict) else []
    before_brief = {
        'source': (before_cache.get('source') if isinstance(before_cache, dict) else None),
        'source_name': (before_cache.get('source_name') if isinstance(before_cache, dict) else None),
        'match': (before_cache.get('match') if isinstance(before_cache, dict) else None),
        'n_lines': len(before_lines),
        'lines_preview': [[round(_line_time(x), 2), _line_text(x)] for x in before_lines[:40]],
    }
    locked, lpath, lmsg = lap_prod._is_p0_locked(before_cache)
    if locked and do_write:
        return {
            'ok': True, 'key': key, 'locked': True, 'manual_preserved': True, 'path_id': lpath,
            'written': False, 'write_skipped_reason': 'p0_locked', 'message': lmsg + '，已拒绝强制覆盖',
            'before': before_brief, 'elapsed_sec': round(time.time() - t_all, 2),
        }

    # ---------------- 1. 人声分离（可选）+ ASR ----------------
    _prog('解析媒体算力计划（预算 %s）…' % media_budget, 4.0)
    use_sep = bool(opts.get('use_sep', opts.get('with_sep', False)))
    plan_sep = (opts.get('sep_plan') or mtp.resolve_sep_plan(budget=media_budget, hw=hw_ov, for_manual=True)) if use_sep else None
    plan_asr = opts.get('asr_plan') or mtp.resolve_asr_plan(budget=media_budget, hw=hw_ov)
    max_sec = int(opts.get('max_sec') or 0)
    asr_timeout = float(opts.get('asr_timeout') or (120.0 if plan_asr.get('device') == 'cuda' else 360.0))

    trace: Dict[str, Any] = {
        'version': _ENGINE_VERSION,
        'media_budget': media_budget,
        'hw_override': hw_ov,
        'sep_plan_label': (plan_sep or {}).get('label'),
        'sep_mode': (plan_sep or {}).get('mode'),
        'use_sep': bool(use_sep),
        'asr_plan_label': plan_asr.get('label'),
        'asr_model_id': plan_asr.get('model_id'),
        'asr_device': plan_asr.get('device'),
        'asr_compute': plan_asr.get('compute_type'),
        'asr_beam': plan_asr.get('beam_size'),
        'asr_threads': plan_asr.get('cpu_threads'),
        'llm_chain_requested': _resolve_chain(opts),
        'llm_attempts': [],
    }

    asr_lines: List[Any] = []
    asr_source_tag = ''
    sep_err = ''
    asr_audio = ''
    asr_tag = 'mix'
    if use_sep:
        _prog('正在用 %s 分离人声…' % (plan_sep.get('label') or plan_sep.get('mode') or '分离模型'), 10.0)
        sep_t0 = time.time()
        sep_res = mtp.run_separation(opts.get('audio_src') or item, sep_plan=plan_sep, budget=media_budget, for_manual=True)
        trace['sep'] = {
            'ok': bool(sep_res.get('ok')), 'mode': sep_res.get('mode'), 'device': sep_res.get('device'),
            'model_key': sep_res.get('model_key'), 'from_cache': bool(sep_res.get('from_cache')),
            'took_sec': round(time.time() - sep_t0, 2), 'error': str(sep_res.get('error') or '')[:160],
        }
        if sep_res.get('ok') and sep_res.get('vocals_path'):
            asr_audio = sep_res['vocals_path']
            asr_tag = plan_sep.get('model_key') or 'sep'
        else:
            sep_err = str(sep_res.get('error') or '分离失败')[:120]
            trace['asr'] = {'ok': False, 'n_lines': 0, 'skipped_reason': 'sep_failed'}
    else:
        trace['sep'] = {'ok': True, 'skipped': True, 'reason': 'use_sep_false', 'took_sec': 0.0}
        try:
            asr_audio, _is_local = mtp._resolve_audio_src(opts.get('audio_src') or item)
        except Exception as e:
            asr_audio = ''
            trace['sep']['resolve_error'] = str(e)[:120]
        if asr_audio:
            _prog('已跳过人声分离，直接对原音频做 %s 识别…' % (plan_asr.get('label') or plan_asr.get('model_id') or 'ASR'), 12.0)
        else:
            trace['asr'] = {'ok': False, 'n_lines': 0, 'skipped_reason': 'no_audio'}
    if asr_audio:
        _prog('正在对%s音频做 %s 识别…' % ('' if use_sep else '原', plan_asr.get('label') or plan_asr.get('model_id') or 'ASR'), 28.0)
        asr_t0 = time.time()
        asr_res = mtp.transcribe_audio_file(
            asr_audio, max_sec=max_sec, asr_plan=plan_asr,
            timeout_s=asr_timeout, sep_tag=asr_tag)
        asr_lines = list(asr_res.get('lines') or []) if isinstance(asr_res.get('lines'), list) else []
        trace['asr'] = {
            'ok': bool(asr_res.get('ok')), 'n_lines': len(asr_lines),
            'model_id': asr_res.get('model_id') or plan_asr.get('model_id'),
            'device': asr_res.get('device') or plan_asr.get('device'),
            'compute': asr_res.get('compute') or plan_asr.get('compute_type'),
            'beam_size': asr_res.get('beam_size') or plan_asr.get('beam_size'),
            'took_sec': round(time.time() - asr_t0, 2),
            'error': str(asr_res.get('error') or '')[:160],
        }
        if asr_lines:
            asr_source_tag = 'sep_vocals_asr' if use_sep else 'direct_asr'

    if len(asr_lines) < 4:
        try:
            cached_asr, ctag = br._asr_lines_for_item(item, None)
        except Exception:
            cached_asr, ctag = [], ''
        if len(cached_asr or []) >= 4:
            asr_lines = list(cached_asr)
            asr_source_tag = 'fallback_' + str(ctag or 'cache')
            trace['asr_fallback'] = 'sep 结果不足，回退已有本机 ASR 缓存作为候选检索锚点'

    trace['asr_n_lines'] = len(asr_lines)
    trace['asr_source_tag'] = asr_source_tag

    # ---------------- 2. 线上原词候选池 ----------------
    _prog('人声识别得到 %d 行粗稿，正在检索线上原词候选池…' % len(asr_lines), 45.0)
    meta = br._build_meta(item)
    meta['key'] = key
    meta['asr_lines'] = asr_lines
    try:
        mods = br._ensure_skill_modules()
        sk_cand = {'max_candidates': int(opts.get('max_candidates') or 10), 'enable_web_search': bool(opts.get('web_search', False))}
        cand_dir = opts.get('candidates_cache_dir') or None
        cand_data, cand_src = br._ensure_candidates(
            meta, cand_dir or br._cand_cache_dir(),
            bool(opts.get('refresh_candidates', True)), sk_cand, mods)
    except Exception as e:
        return {
            'ok': False, 'key': key, 'written': False, 'error': 'candidate_load_failed',
            'message': '候选原词检索失败：%s' % str(e)[:100],
            'before': before_brief, 'trace': trace, 'elapsed_sec': round(time.time() - t_all, 2),
        }

    raw_cands = [c for c in (cand_data.get('candidates') or [])
                 if isinstance(c, dict) and len(c.get('lines') or []) >= 3][:10]
    norm_cands: List[Dict[str, Any]] = []
    cand_by_cid: Dict[str, Dict[str, Any]] = {}
    for i, c in enumerate(raw_cands):
        cid = str(c.get('candidate_id') or ('C%d' % (i + 1)))
        cand_by_cid[cid] = c
        norm_cands.append({
            'candidate_id': cid, 'lines': [str(x) for x in (c.get('lines') or [])],
            'track_name': c.get('track_name') or '', 'artist': c.get('artist') or '',
            'source': c.get('source') or '', 'duration_sec': c.get('duration_sec') or 0,
        })
    trace['candidate_source'] = cand_src
    trace['candidates_count'] = len(norm_cands)

    # 参照线上正确歌词（独立于 LLM 输出：取与 ASR 重叠度/时长最匹配的候选原词）
    ref_cand = None
    fixed_cid = str(opts.get('ref_cand_id') or '').strip()
    if fixed_cid and fixed_cid in cand_by_cid:
        ref_cand = cand_by_cid[fixed_cid]
    elif raw_cands:
        dur_item = 0.0
        try:
            dur_item = float(item.get('duration') or item.get('page_duration') or 0)
        except Exception:
            dur_item = 0.0

        def _ref_score(c):
            s = 0.5 * float(c.get('asr_overlap_cov') or 0.0) + 0.5 * float(c.get('asr_mean_best_sim') or 0.0) \
                + 0.002 * float(c.get('heuristic_score') or 0.0)
            try:
                cd = float(c.get('duration_sec') or 0)
            except Exception:
                cd = 0.0
            if dur_item and cd and abs(cd - dur_item) > 15:
                s -= 0.2
            return s

        ref_cand = max(raw_cands, key=_ref_score)
    ref_cid = str((ref_cand or {}).get('candidate_id') or '')
    ref_lines = list((ref_cand or {}).get('lines') or [])
    ref_brief = {
        'candidate_id': ref_cid,
        'track_name': (ref_cand or {}).get('track_name') or '',
        'artist': (ref_cand or {}).get('artist') or '',
        'source': (ref_cand or {}).get('source') or '',
        'n_lines': len(ref_lines),
        'lines': [[round(_line_time(x), 3), _line_text(x)] for x in
                  ((ref_cand or {}).get('timed_lines') or [])[:120]] if (ref_cand or {}).get('timed_lines') else [],
    }

    sim_asr_ref = _sim_line_to_ref(asr_lines, ref_lines) if ref_lines else None

    # ---------------- 3. 强制 LLM 找词/选句（绕过规则直通门控） ----------------
    chain = _resolve_chain(opts)
    accepted = None
    for pid in chain:
        if len(pid) > 60 or not re.match(r'^[0-9A-Za-z_\-]+$', pid):
            continue
        llr.sync_profiles()
        info = llr.provider_info(pid)
        if not info:
            trace['llm_attempts'].append({'provider': pid, 'accepted': False, 'status': 'unknown_provider'})
            continue
        kind = str(info.get('kind') or 'local')
        if kind != 'local' and not info.get('has_key'):
            trace['llm_attempts'].append({'provider': pid, 'accepted': False, 'status': 'missing_api_key'})
            continue
        _prog('正在调用大模型 %s 找词与选句（护栏校验中）…' % (info.get('label') or pid)[:30], 62.0)
        sk_ov = {
            'timeout_sec': float(opts.get('llm_timeout_sec') or (40.0 if kind == 'local' else 60.0)),
            'retries': 0,
            'max_tokens_cap': int(opts.get('max_tokens_cap') or 768),
        }
        res = llr.run_chain(
            meta, asr_lines, norm_cands, chain=[pid], max_attempts=1, probe_first=True,
            skill_overrides=sk_ov)
        res = res if isinstance(res, dict) else {}
        st = str(res.get('status') or '')
        guard = res.get('guard') or {}
        cid = res.get('chosen_cid') or res.get('chosen_candidate_id')
        sel = [str(x) for x in (res.get('selected_lines') or [])]
        cand = cand_by_cid.get(str(cid)) if cid is not None else None
        timed = None
        reason = ''
        if not info.get('local_port') and str(res.get('provider') or pid) != pid:
            reason = 'provider_mismatch'
        elif str(res.get('provider') or pid) != pid:
            reason = 'provider_mismatch:' + str(res.get('provider'))
        elif st != 'ok' or not res.get('ok'):
            reason = 'llm_status:' + (st or 'not_ok')
        elif len(sel) < 5:
            reason = 'too_few_lines:%d' % len(sel)
        elif int(guard.get('escape') or 0) != 0:
            reason = 'guard_escape:%s' % guard.get('escape')
        elif cand is None:
            reason = 'chosen_cid_not_in_pool:%s' % str(cid)[:20]
        elif _script_mismatch_reason(asr_lines, cand.get('timed_lines') or cand.get('lines') or []):
            reason = _script_mismatch_reason(asr_lines, cand.get('timed_lines') or cand.get('lines') or [])
        else:
            timed = mops._timed_subset_for_selection(cand, sel)
            if not timed or len(timed) < 5:
                timed = _fallback_timed_from_asr(sel, asr_lines, dur=float(item.get('duration') or item.get('page_duration') or 0) if isinstance(item, dict) else 0.0)
                reason = 'ok_asr_timing_fallback' if (timed and len(timed) >= 5) else 'timemap_mismatch'
        att = {
            'provider': pid, 'kind': kind, 'label': info.get('label') or pid,
            'status': st, 'ok': bool(res.get('ok')), 'accepted': bool(timed and len(timed) >= 5),
            'reason': reason if not (timed and len(timed) >= 5) else 'ok',
            'chosen_cid': str(cid) if cid is not None else None,
            'n_selected': len(sel), 'guard_escape': int(guard.get('escape') or 0),
            'guard_rejected': guard.get('rejected'),
            'prompt_tokens': int(res.get('prompt_tokens') or 0),
            'completion_tokens': int(res.get('completion_tokens') or 0),
            'llm_calls': int(res.get('llm_calls') or 0),
            'elapsed_sec': res.get('elapsed_sec'), 'llm_wall_sec': res.get('llm_wall_sec'),
            'probe_note': (str((res.get('chain_attempts') or [{}])[0].get('error') or '')[:100]
                           if (res.get('chain_attempts') and not (res.get('chain_attempts')[0].get('ok', True))) else ''),
        }
        trace['llm_attempts'].append(att)
        if timed and len(timed) >= 5 and cand is not None:
            accepted = (pid, info, cand, cid, timed, res, att)
            break

    sim_llm_ref = None
    diff_samples: List[Dict[str, Any]] = []
    compare_base = before_lines if before_lines else asr_lines

    if not accepted:
        _stage_desc = '分离+ASR' if use_sep else 'ASR（已跳过人声分离）'
        msg = '强制 AI 已完成%s，但 %d 个大模型均未产出通过护栏的可用结果（宁缺勿错，未写入缓存）' % (_stage_desc, len(trace['llm_attempts']))
        _prog(msg, 100.0)
        return {
            'ok': False, 'key': key, 'written': False, 'write': False, 'llm_used': False,
            'error': 'all_llm_attempts_failed', 'message': msg, 'script_guard_blocked': any(str(a.get('reason', '')).startswith('script_guard') for a in trace['llm_attempts']), 'asr_script_profile': _script_profile(asr_lines),
            'before': before_brief, 'ref': ref_brief,
            'asr_lines_preview': [[round(_line_time(x), 2), _line_text(x)] for x in asr_lines[:40]],
            'asr_lines_full': asr_lines,
            'asr_n_lines': len(asr_lines), 'sim_asr_ref': sim_asr_ref, 'sim_llm_ref': None,
            'trace': trace, 'elapsed_sec': round(time.time() - t_all, 2),
        }

    pid, info, cand, cid, timed, res, att = accepted
    short_prov = _short_prov_name(pid)
    sim_llm_ref = _char_sim(timed, ref_lines) if ref_lines else None
    try:
        _dur_v = float(item.get('duration') or 0.0)
    except Exception:
        _dur_v = 0.0
    _prog('大模型选句已通过护栏，正在把原词时间轴对齐到本视频人声…', 80.0)
    timed, tl_fit = _align_timed_to_asr(timed, asr_lines, _dur_v)
    timed, dv_fit = _ensure_duration_valid(timed, asr_lines, _dur_v, item)
    tl_fit['duration_check'] = dv_fit
    trace['timeline_fit'] = tl_fit
    if do_write and not dv_fit.get('valid'):
        _msg = '强制 AI 选词成功（%s），但时间轴未能通过播放器健康校验（%s），为避免被官方 LRC 覆盖已放弃写回' % (short_prov, dv_fit.get('reason'))
        return {
            'ok': False, 'key': key, 'written': False, 'write': True, 'llm_used': True,
            'llm_provider_used': pid, 'error': 'timeline_validation_failed', 'message': _msg,
            'before': before_brief, 'ref': ref_brief, 'asr_lines_full': asr_lines,
            'asr_n_lines': len(asr_lines), 'sim_asr_ref': sim_asr_ref, 'sim_llm_ref': sim_llm_ref,
            'timeline_fit': tl_fit, 'trace': trace, 'elapsed_sec': round(time.time() - t_all, 2),
        }
    diff_samples = _pair_diffs(compare_base, timed, limit=12, skip_substrs=[cand.get('track_name') or ''])
    texts = [_line_text(x) for x in timed]
    mstr = str(cand.get('track_name') or '')[:80]
    if cand.get('artist'):
        mstr = (mstr + ' - ' + str(cand.get('artist'))).strip(' -')[:100]

    written = False
    write_err = ''
    lock_after = None
    if do_write:
        _prog('模型 %s 已通过护栏，正在写回生产歌词缓存…' % pid, 86.0)
        try:
            cur2 = lyr._read_cache(key)
        except Exception:
            cur2 = before_cache
        lk2, lp2, lm2 = lap_prod._is_p0_locked(cur2)
        if lk2:
            lock_after = lm2
            write_err = 'p0_locked_during_run:' + lp2
        else:
            base = copy.deepcopy(cur2) if isinstance(cur2, dict) and cur2 else {}
            for _k in ('timeline_suspect', 'content_suspect', 'confirmed_by_user', 'manual_aligned', '_task_gen'):
                base.pop(_k, None)
            base.update({
                'ok': True, 'key': key, 'lines': timed, 'has_time': True, 'time_ok': True,
                'source': 'llm_assist',
                'source_name': ('强制AI·%s' % short_prov)[:60],
                'llm_used': True, 'llm_provider_used': pid, 'force_ai': True,
                'force_ai_trace': {
                    'ts': round(time.time(), 2), 'provider': pid, 'media_budget': media_budget,
                    'sep_mode': trace.get('sep_mode'), 'asr_label': trace.get('asr_plan_label'),
                    'asr_lines': len(asr_lines), 'sep_from_cache': trace.get('sep', {}).get('from_cache'),
                    'llm_attempts_n': len(trace['llm_attempts']),
                    'prompt_tokens': int(res.get('prompt_tokens') or 0),
                    'completion_tokens': int(res.get('completion_tokens') or 0),
                    'timeline_fit': tl_fit,
                },
                'llm_assist': {
                    'provider': pid, 'requested_provider': pid, 'chosen_cid': str(cid),
                    'n_lines': len(timed), 'ts': round(time.time(), 2), 'forced': True,
                },
                'align_note': ('强制AI全流程：人声分离+ASR → 大模型找词选句（%s） → 原词贴合本视频人声时间轴' % short_prov if tl_fit.get('applied') else '强制AI全流程：人声分离+ASR → 大模型找词选句（%s） → 线上原 LRC 原生时间轴' % short_prov),
            })
            if mstr:
                base['match'] = mstr
            try:
                if getattr(lyr, 'LYRIC_CACHE_VER', None) is not None:
                    base['lyric_ver'] = lyr.LYRIC_CACHE_VER
            except Exception:
                pass
            written, write_err = mops._write_cache_verified(key, base, texts)

    chosen_label = att.get('label') or pid
    msg = ('强制 AI 完成：%s 参与生成并写回 %d 行（%s）' % (short_prov, len(timed), mstr or '原候选')) if written else (
        '强制 AI 选句完成（%s，%d 行）%s' % (
            short_prov, len(timed),
            '（只读评测预览，未写生产缓存）' if not do_write else (
                '，但' + ('P0 锁定未覆盖' if lock_after else ('写回未生效：' + str(write_err or '失败'))))))

    out = {
        'ok': bool(written) if do_write else True,
        'key': key, 'written': bool(written), 'write_requested': do_write,
        'preview_only': not do_write, 'llm_used': True, 'llm_provider_used': pid,
        'llm_provider_label': chosen_label, 'llm_kind': att.get('kind'),
        'chosen_cid': str(cid), 'chosen_track': cand.get('track_name'), 'chosen_artist': cand.get('artist'),
        'match': mstr, 'n_lines': len(timed), 'n_lines_before': len(before_lines),
        'lines': timed if not do_write else timed[:120],
        'before': before_brief,
        'after_preview': [[round(_line_time(x), 2), _line_text(x)] for x in timed[:40]],
        'asr_lines_preview': [[round(_line_time(x), 2), _line_text(x)] for x in asr_lines[:40]],
        'asr_lines_full': asr_lines,
        'asr_n_lines': len(asr_lines),
        'diff_samples': diff_samples, 'diff_changed_n': len(diff_samples),
        'ref': ref_brief, 'sim_asr_ref': sim_asr_ref, 'sim_llm_ref': sim_llm_ref,
        'chosen_is_ref': bool(ref_cid and str(cid) == str(ref_cid)),
        'guard': att.get('guard_escape'), 'prompt_tokens': att.get('prompt_tokens'),
        'completion_tokens': att.get('completion_tokens'),
        'timeline_fit': tl_fit, 'trace': trace, 'message': msg,
        'elapsed_sec': round(time.time() - t_all, 2),
    }
    if write_err:
        out['write_error'] = write_err
    _prog(msg, 100.0)
    return out


def start_force_ai_job(item: Dict[str, Any], body: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    body = dict(body or {})
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or body.get('key') or '').strip()
    if not key:
        return {'ok': False, 'error': '缺少曲目 key'}
    with _JOBS_LOCK:
        old_jid = _JOBS_BY_KEY.get(key)
        if old_jid and old_jid in _JOBS and _JOBS[old_jid].get('status') == 'running':
            return {'ok': True, 'started': False, 'deduped': True, 'job_id': old_jid, 'key': key, 'status': 'running'}
    now = time.time()
    jid = 'fa%d_%d' % (int(now * 1000), os.getpid() % 100000)
    job = {
        'job_id': jid, 'key': key, 'title': str(item.get('title') or '')[:80],
        'status': 'running', 'created_ts': round(now, 3), 'updated_ts': round(now, 3),
        'progress': '已排队，准备强制 AI 全流程…', 'progress_pct': 1.0, 'result': None,
        'provider_preset': body.get('provider_preset') or body.get('provider') or 'auto',
    }
    with _JOBS_LOCK:
        _JOBS[jid] = job
        _JOBS_BY_KEY[key] = jid
        while len(_JOBS) > _JOBS_MAX:
            oldest = sorted(_JOBS.items(), key=lambda kv: float(kv[1].get('updated_ts') or 0))[0][0]
            if _JOBS[oldest].get('status') == 'running':
                break
            _JOBS.pop(oldest, None)

    def _prog(msg: str, pct: float):
        with _JOBS_LOCK:
            jb = _JOBS.get(jid)
            if jb is not None:
                jb['progress'] = str(msg or '')[:110]
                jb['progress_pct'] = round(float(pct or 0), 1)
                jb['updated_ts'] = round(time.time(), 3)

    def _run():
        opts = {
            'media_budget': body.get('media_budget') or 'quality',
            'provider': body.get('provider'),
            'provider_preset': body.get('provider_preset'),
            'providers': body.get('providers'),
            'write': bool(body.get('write', True)),
            'refresh_candidates': bool(body.get('refresh_candidates', True)),
            'max_candidates': body.get('max_candidates') or 10,
            'use_sep': bool(body.get('use_sep', body.get('with_sep', False))),
        }
        try:
            res = run_force_ai_pipeline(item, opts, on_progress=_prog)
            # HTTP 返回精简版（去掉全量 lines 列表，保留 after_preview 与 diff_samples）
            res = dict(res or {})
            res.pop('lines', None)
            res.pop('asr_lines_full', None)
            if isinstance(res.get('ref'), dict):
                _rf = dict(res['ref'])
                _rf.pop('lines', None)
                res['ref'] = _rf
            with _JOBS_LOCK:
                jb = _JOBS.get(jid)
                if jb is not None:
                    jb['status'] = 'done'
                    jb['result'] = res
                    jb['progress'] = str(res.get('message') or '完成')[:110]
                    jb['progress_pct'] = 100.0
                    jb['updated_ts'] = round(time.time(), 3)
        except Exception as e:
            import traceback
            with _JOBS_LOCK:
                jb = _JOBS.get(jid)
                if jb is not None:
                    jb['status'] = 'error'
                    jb['result'] = {
                        'ok': False, 'key': key, 'error': 'force_ai_exception',
                        'message': '强制 AI 全流程异常：%s' % str(e)[:120],
                        'detail': traceback.format_exc()[-300:],
                    }
                    jb['updated_ts'] = round(time.time(), 3)

    th = threading.Thread(target=_run, name='lyric-force-ai-%s' % key[:20], daemon=True)
    th.start()
    return {'ok': True, 'started': True, 'job_id': jid, 'key': key, 'status': 'running'}


def get_force_ai_job(job_id: str = '', key: str = '') -> Optional[Dict[str, Any]]:
    with _JOBS_LOCK:
        jb = None
        if job_id:
            jb = _JOBS.get(str(job_id))
        elif key:
            jid = _JOBS_BY_KEY.get(str(key))
            if jid:
                jb = _JOBS.get(jid)
        if not isinstance(jb, dict):
            return None
        import json as _json
        return _json.loads(_json.dumps(jb, ensure_ascii=False))
