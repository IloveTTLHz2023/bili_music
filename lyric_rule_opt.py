# -*- coding: utf-8 -*-
"""lyric_rule_opt.py —— 优化后的非大模型歌词候选筛选与区间裁剪（0 次 LLM、毫秒级、纯函数）。

定位（2026-12-27 第二轮迭代战略 L1 层）：
- 不替代候选抓取与 ASR 主干，而是接管「拿到候选池后，选哪首、裁哪段、要不要升级大模型裁判」；
- 相对原 Skill `prescreen` 直接喂 raw 候选的三个具体优化：
  1) 先 `clean_candidate_lines` 清洗作词/作曲/出品等中文署名行，再做文字体系画像与预筛打分，
     避免外文歌因中文署名行被误判文字体系或稀释 anchor_cov；
  2) 选出 top1 后用 `align_audio_phon.align_lines_to_asr` 的单调 LCS 锚点求演唱首尾区间，
     只裁掉首尾明显未唱的整段块（保留区间内重复副歌与 ASR 错听句，不做逐句硬删）；
  3) 输出可解释的 `need_llm` 与 `need_llm_reasons`（版本冲突/分差小/ASR锚点弱/版本标签冲突等），
     供上层「大模型有限参与」门控决定是否花一次小模型调用。

本模块只读入参、不读写生产缓存、不联网、不调 LLM，方便离线基准测试与生产复用。
"""
from __future__ import annotations

import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import paths as _paths
    _HERE = _paths.project_root()
except Exception:
    _HERE = os.path.dirname(os.path.abspath(__file__))
_SKILL_SCRIPTS = os.environ.get("BM_LLM_SKILL_DIR") or os.path.join(
    os.path.expanduser("~"), ".trae-cn", "skills", "lyric-llm-web-align")
_SKILL_SCRIPTS = os.path.join(_SKILL_SCRIPTS, "scripts")
if _SKILL_SCRIPTS not in sys.path:
    sys.path.insert(0, _SKILL_SCRIPTS)

import align_audio_phon as _ala  # noqa: E402
import prescreen as _ps  # noqa: E402
from text_clean import clean_asr_lines as _clean_asr, clean_candidate_lines as _clean_cand  # noqa: E402

RULE_OPT_VERSION = "lyric_rule_opt.1"

# 保守的纯音乐/无人声强提示（避免误伤带「伴奏」字样但实际有演唱的视频）
_INST_RE = re.compile(r"(纯音乐|无人声|纯音版|纯伴奏无人声|instrumental\s*version|off[- ]?vocal)", re.I)

# 默认门控阈值（后续由 29-case 实测标定校准；调用方可通过 gate_overrides 覆盖）
DEFAULT_GATE = {
    # top1/top2 非硬拒候选分差小于该值，且正文不同（jaccard 低）→ 交 LLM
    "llm_margin": 3.5,
    "llm_jaccard": 0.70,
    # 预筛 uncertain（含 close_different_lyric_versions / near_tie_same_base）是否交 LLM
    "llm_on_prescreen_uncertain": True,
    # ASR 锚点覆盖率低于该阈值且不是「极弱应弃答」→ 交 LLM 核版本
    "llm_min_anchor_cov": 0.40,
    # 版本标签明确冲突（version_bonus 明显为负或视频 live 候选非 live）→ 交 LLM
    "llm_on_version_conflict": True,
    # 规则区间对齐 anchor_ratio 低于该值（选对了候选但可能裁错段）→ 交 LLM
    "llm_min_span_anchor_ratio": 0.35,
    # 规则直接放行的最低置信度（综合分，0~1）
    "rule_direct_min_conf": 0.56,
}


def clean_candidate_pool(candidates: Sequence[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], Dict[str, List[str]]]:
    """返回 (清洗后的浅拷贝候选列表, {candidate_id: cleaned_lines})；剔除清洗后不足 3 行的候选。"""
    out: List[Dict[str, Any]] = []
    cmap: Dict[str, List[str]] = {}
    for c in candidates or []:
        if not isinstance(c, dict):
            continue
        lines = [s for _, s in _clean_cand(c.get("lines") or [])]
        if len(lines) < 3:
            continue
        cid = str(c.get("candidate_id") or "")
        if not cid:
            continue
        nc = dict(c)
        nc["lines"] = lines
        nc["line_count"] = len(lines)
        out.append(nc)
        cmap[cid] = lines
    return out, cmap


def _span_trim(lines: List[str], asr_lines: Sequence[Any], duration: Optional[float]) -> Tuple[List[str], Dict[str, Any]]:
    """用单调 LCS 锚点求演唱首尾区间；返回 (裁剪后行列表, 区间诊断)。"""
    n = len(lines)
    if n < 5 or not asr_lines:
        al = _ala.align_lines_to_asr(lines, asr_lines, duration)
        st = al.get("stats") or {}
        return list(lines), {"lo": 0, "hi": max(0, n - 1), "span_count": n,
                             "orig_count": n, "anchor_ratio": float(st.get("anchor_ratio") or 0.0),
                             "anchored_lines": int(st.get("anchored_count") or 0), "trimmed": False}
    al = _ala.align_lines_to_asr(lines, asr_lines, duration)
    st = al.get("stats") or {}
    anch = sorted(int(s["line_index"]) for s in (al.get("segments") or []) if not s.get("interpolated"))
    lo, hi, trimmed = 0, n - 1, False
    if len(anch) >= 4:
        cand_lo, cand_hi = anch[0], anch[-1]
        # 保守护栏：首端最多裁 12 行、尾端最多裁 25 行，且剩余行数不得少于原行数 40%（防剪辑过度裁剪）
        max_head_drop = min(12, int(n * 0.30))
        max_tail_drop = min(25, int(n * 0.45))
        lo = min(cand_lo, max_head_drop)
        hi = max(cand_hi, n - 1 - max_tail_drop)
        if hi - lo + 1 >= max(5, int(n * 0.35)) and (lo > 0 or hi < n - 1):
            trimmed = True
    sel = list(lines[lo:hi + 1]) if hi >= lo else list(lines)
    return sel, {"lo": lo, "hi": hi, "span_count": len(sel), "orig_count": n,
                 "anchor_ratio": float(st.get("anchor_ratio") or 0.0),
                 "anchored_lines": int(st.get("anchored_count") or 0), "trimmed": trimmed}


def compute_gate_signals(meta: Dict[str, Any], asr_lines: Sequence[Any], candidates: Sequence[Dict[str, Any]],
                         clean_prescreen: bool = True, do_trim: bool = True) -> Dict[str, Any]:
    """跑完清洗+预筛+区间裁剪，输出选中结果与门控特征（不做任何模型调用）。"""
    t0 = time.time()
    pool, cmap = clean_candidate_pool(candidates)
    used_cands = pool if clean_prescreen else list(candidates or [])
    if not cmap:
        cmap = {str(c.get("candidate_id")): list(c.get("lines") or []) for c in used_cands if isinstance(c, dict)}
    pres = _ps.prescreen_candidates(meta, asr_lines, used_cands, top_k=3, max_k=5)
    valid_ranked = [r for r in (pres.get("ranked") or []) if not r.get("hard_reject")]
    top1 = valid_ranked[0] if valid_ranked else None
    top2 = valid_ranked[1] if len(valid_ranked) > 1 else None
    dur = meta.get("duration")
    try:
        dur = float(dur) if dur else None
    except (TypeError, ValueError):
        dur = None

    title = str(meta.get("title") or "")
    desc = str(meta.get("desc") or "")
    tags = meta.get("tags") or ""
    if isinstance(tags, (list, tuple)):
        tags = " ".join(str(x) for x in tags)
    inst_hint = bool(_INST_RE.search(title + " " + desc + " " + tags))

    if not top1:
        return {
            "ok": False, "status": "no_valid_candidate", "chosen_candidate_id": None,
            "selected_lines": [], "ranges": [], "confidence": 0.0, "need_llm": False,
            "need_llm_reasons": ["no_valid_candidate"], "rule_abstain": True,
            "signals": {"n_candidates": len(candidates or []), "inst_hint": inst_hint,
                        "prescreen_abstain": bool(pres.get("abstain"))},
            "prescreen_summary": {"reason": pres.get("reason"), "uncertain": pres.get("uncertain")},
            "elapsed_ms": round((time.time() - t0) * 1000.0, 2),
        }

    cid = str(top1["candidate_id"])
    lines_all = list(cmap.get(cid) or [])
    s = top1.get("signals") or {}
    margin = s.get("margin_to_next")
    jacc = s.get("jaccard_to_next")
    margin_f = float(margin) if isinstance(margin, (int, float)) else 99.0
    jacc_f = float(jacc) if isinstance(jacc, (int, float)) else 0.0
    anchor_cov = float(s.get("anchor_cov") or 0.0)
    anchor_mean = float(s.get("anchor_mean_best") or 0.0)
    vb = float(s.get("version_bonus") or 0.0)
    vreasons = list(s.get("version_reasons") or [])
    version_conflict = bool(
        vb <= -2.0 or any("cand_live_but_video_not_live)" == r or r == "video_live_but_cand_not" or r == "cand_dj_version_but_video_not_dj"
                          for r in vreasons)
    )
    uncertain_reasons = list(pres.get("uncertain_reasons") or [])
    close_version_uncertain = any("close_different_lyric_versions" in r for r in uncertain_reasons)

    if do_trim and lines_all:
        sel_lines, span_info = _span_trim(lines_all, asr_lines, dur)
    else:
        sel_lines = list(lines_all)
        span_info = {"lo": 0, "hi": max(0, len(lines_all) - 1), "span_count": len(lines_all),
                     "orig_count": len(lines_all), "anchor_ratio": None, "anchored_lines": 0, "trimmed": False}
        if asr_lines and sel_lines:
            al = _ala.align_lines_to_asr(sel_lines, asr_lines, dur)
            span_info["anchor_ratio"] = float((al.get("stats") or {}).get("anchor_ratio") or 0.0)

    # 版本区间在完整候选 lines 中的对应 ranges（供预览与外部参考；selected_lines 本身已按原顺序）
    ranges = [[int(span_info["lo"]) + 1, int(span_info["hi"]) + 1]] if span_info["span_count"] > 0 else []

    # 综合置信度（启发式 0~1，用于纯规则放行判断）
    conf = 0.30
    conf += min(0.32, anchor_cov * 0.55)
    conf += min(0.18, max(0.0, margin_f) / 40.0)
    conf += min(0.12, max(0.0, float(s.get("title_bonus") or 0.0)) / 60.0)
    ar = span_info.get("anchor_ratio")
    if isinstance(ar, (int, float)):
        conf += min(0.10, float(ar) * 0.13)
    if pres.get("uncertain"):
        conf -= 0.14
    if version_conflict:
        conf -= 0.18
    if inst_hint:
        conf -= 0.15
    conf = round(max(0.0, min(1.0, conf)), 4)

    rule_abstain = bool(pres.get("abstain")) or (inst_hint and anchor_cov < 0.15) or len(sel_lines) < 5
    return {
        "ok": not rule_abstain,
        "status": "rule_abstain" if rule_abstain else "ok",
        "chosen_candidate_id": cid,
        "chosen_track": next((v.get("track_name") for v in (pres.get("views") or []) if v.get("candidate_id") == cid), None),
        "selected_lines": [] if rule_abstain else sel_lines,
        "rule_candidate_lines": sel_lines,  # 即使门控判 abstain，也保留供诊断（不进 selected_lines）
        "ranges": [] if rule_abstain else ranges,
        "confidence": conf,
        "rule_abstain": rule_abstain,
        "signals": {
            "margin_to_next": margin, "margin_f": round(margin_f, 3) if margin_f != 99.0 else None,
            "jaccard_to_next": jacc, "jaccard_f": round(jacc_f, 4),
            "anchor_cov": round(anchor_cov, 4), "anchor_mean_best": round(anchor_mean, 4),
            "version_bonus": vb, "version_reasons": vreasons, "version_conflict": version_conflict,
            "close_version_uncertain": close_version_uncertain,
            "prescreen_uncertain": bool(pres.get("uncertain")), "uncertain_reasons": uncertain_reasons,
            "prescreen_abstain": bool(pres.get("abstain")), "prescreen_reason": pres.get("reason"),
            "inst_hint": inst_hint, "n_asr_clean": len(_clean_asr(asr_lines)),
            "span_anchor_ratio": span_info.get("anchor_ratio"), "span_info": span_info,
            "top1_score": s.get("score") if "score" in s else top1.get("score"),
            "top2_id": (top2 or {}).get("candidate_id"), "top2_score": (top2 or {}).get("score"),
            "n_candidates": len(candidates or []), "n_clean_pool": len(pool),
        },
        "prescreen_summary": {"top_k_used": pres.get("top_k_used"), "reason": pres.get("reason"),
                              "views_ids": [v.get("candidate_id") for v in (pres.get("views") or [])]},
        "rule_opt_version": RULE_OPT_VERSION,
        "elapsed_ms": round((time.time() - t0) * 1000.0, 2),
    }


def evaluate_llm_gate(rule_res: Dict[str, Any], overrides: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
    """基于 compute_gate_signals 的结果决定是否建议升级大模型裁判。纯函数。"""
    g = dict(DEFAULT_GATE)
    if isinstance(overrides, dict):
        for k, v in overrides.items():
            if v is not None:
                g[k] = v
    s = rule_res.get("signals") or {}
    reasons: List[str] = []

    # 规则本身判无词/极弱证据：不升级 LLM（避免 LLM 在无人声/错歌池里硬填逃逸）
    if rule_res.get("rule_abstain") or s.get("prescreen_abstain") or s.get("inst_hint") and float(s.get("anchor_cov") or 0) < 0.15:
        return False, ["rule_safe_abstain"]

    if g.get("llm_on_prescreen_uncertain") and s.get("close_version_uncertain"):
        reasons.append("close_different_versions")
    elif g.get("llm_on_prescreen_uncertain") and s.get("prescreen_uncertain"):
        # near_tie_same_base 等同底本分差极小且低于阈值时也升级
        if float(s.get("margin_f") if s.get("margin_f") is not None else 99.0) < float(g["llm_margin"]):
            reasons.append("prescreen_uncertain_low_margin")

    mf = s.get("margin_f")
    if mf is not None and float(mf) < float(g["llm_margin"]) and float(s.get("jaccard_f") or 0.0) < float(g["llm_jaccard"]):
        r = "low_margin_diff_body(%.2f)" % float(mf)
        if r.split("(")[0] not in [x.split("(")[0] for x in reasons]:
            reasons.append(r)

    if float(s.get("anchor_cov") or 0.0) < float(g["llm_min_anchor_cov"]):
        reasons.append("weak_asr_anchor(cov=%.3f)" % float(s.get("anchor_cov") or 0.0))

    if g.get("llm_on_version_conflict") and s.get("version_conflict"):
        reasons.append("version_tag_conflict")

    sar = s.get("span_anchor_ratio")
    if isinstance(sar, (int, float)) and float(sar) < float(g["llm_min_span_anchor_ratio"]):
        reasons.append("low_span_anchor_ratio(%.3f)" % float(sar))

    if float(rule_res.get("confidence") or 0.0) < float(g["rule_direct_min_conf"]):
        reasons.append("low_rule_conf(%.2f)" % float(rule_res.get("confidence") or 0.0))

    # 去重前缀相近项保持简短
    uniq: List[str] = []
    for r in reasons:
        head = r.split("(")[0]
        if head not in [u.split("(")[0] for u in uniq]:
            uniq.append(r)
    return bool(uniq), uniq


def run_rule_opt(meta: Dict[str, Any], asr_lines: Sequence[Any], candidates: Sequence[Dict[str, Any]],
                 gate_overrides: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """一站式非模型优化流程：返回结果 + need_llm 决策。"""
    res = compute_gate_signals(meta, asr_lines, candidates, clean_prescreen=True, do_trim=True)
    need_llm, reasons = evaluate_llm_gate(res, gate_overrides)
    res["need_llm"] = bool(need_llm and not res.get("rule_abstain"))
    res["need_llm_reasons"] = reasons
    return res
