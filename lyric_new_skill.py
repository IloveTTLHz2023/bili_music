# -*- coding: utf-8 -*-
"""lyric_new_skill.py —— 新 ASR 全栈对齐 Skill 的生产适配（纯适配；默认未接入主链）。

把生产候选项/ASR 转成 `lyric_asr_align` 需要的 inline case，复用：
- 候选初筛/短名单 → 每候选全栈对齐（match/split/merge/repeat/asr_only/skip/uncertain）
- 确定性 materialize（文本取候选、时间取 ASR）
- 质量门 verdict=accept/needs_confirm/fallback_old_flow；
- 模型调用走现有 `lyric_llm_router`（本地/在线官方 API 均可，不联网下载）。
"""
from __future__ import annotations

import json
import os
import re
import time
from typing import Any, Callable, Dict, List, Optional, Sequence

import lyric_asr_align as aa
import lyric_llm_router as llr

try:  # 纯函数质量检查（候选重排建议/版本一致性/补行/刷新计划；无 GT、无文件写、无网络）；缺失时侧车自动降级
    import lyric_text_fix as _ltf
except Exception:  # pragma: no cover
    _ltf = None
try:  # R1 字符级时间重估（纯 CPU、无 GT；仅 BM_ALIGN_REFINE=1 时可选调用）
    import lyric_align_refine as _lar
except Exception:  # pragma: no cover
    _lar = None

NEW_SKILL_VERSION = 'lyric-new-skill.v0.1'
# 在线官方 API 单次调用保守上限（仅 online 生效；不改变本地模型参数；不联网探测）
ONLINE_TIMEOUT_CAP = 30.0
ONLINE_MAX_TOKENS_CAP = 1536
# ---- 可选增强开关（均默认关闭，不影响现网默认返回；异常一律回退旧逻辑）----
#   BM_TEXT_FIX=1     : accepted 且版本一致时用 lyric_text_fix.repair_output 补候选内漏行（默认 0 只出侧车计划）
#   BM_ALIGN_REFINE=1 : 用已有 ASR chars 做 R1 起点重估（默认 0；无 chars 自动跳过）
_ENV_TRUE = ('1', 'true', 'on', 'yes')


def _cand_to_pool_entry(c: Any, idx: int) -> Optional[Dict[str, Any]]:
    if isinstance(c, dict):
        cid = str(c.get('candidate_id') or c.get('id') or ('C%d' % (idx + 1)))
        lines = c.get('lines') or []
        plain = []
        timed = None
        for x in lines:
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                plain.append(str(x[1]).strip())
                if timed is None:
                    timed = []
                try:
                    timed.append([float(x[0]), str(x[1])])
                except Exception:
                    pass
            elif isinstance(x, str):
                plain.append(x.strip())
        return {'candidate_id': cid, 'source': c.get('source') or '', 'track_name': c.get('track_name') or c.get('track') or c.get('title') or '',
                'artist': c.get('artist') or '', 'duration_sec': c.get('duration_sec', c.get('duration')),
                'lines': plain, 'timed_lines': c.get('timed_lines') or timed}
    if isinstance(c, (list, tuple)) and len(c) >= 3 and isinstance(c[2], dict):
        rr = c[2] or {}
        lines = []
        for x in (rr.get('lines') or []):
            if isinstance(x, (list, tuple)) and len(x) >= 2:
                lines.append(str(x[1]).strip())
            elif isinstance(x, dict):
                lines.append(str(x.get('text') or '').strip())
            elif x is not None:
                lines.append(str(x).strip())
        return {'candidate_id': 'C%d' % (idx + 1), 'source': str(c[1] or ''), 'track_name': str(rr.get('match') or ''),
                'artist': '', 'duration_sec': rr.get('duration_sec') or rr.get('duration'),
                'lines': lines, 'timed_lines': None}
    return None


def build_inline_case(item: Optional[Dict[str, Any]], asr_lines: Sequence[Any], candidates: Sequence[Any]) -> Dict[str, Any]:
    """把生产 item + ASR + 候选构造为 inline case（不落临时文件、不写生产缓存）。"""
    it = dict(item or {}) if isinstance(item, dict) else {}
    pool = []
    for i, c in enumerate(candidates or []):
        e = _cand_to_pool_entry(c, i)
        if e and any(str(x).strip() for x in (e.get('lines') or [])):
            pool.append(e)
    dur = it.get('duration') or it.get('page_duration') or it.get('dur')
    return {
        'id': str(it.get('key') or it.get('bvid') or it.get('id') or 'item'),
        'title': str(it.get('title') or it.get('search_title') or ''),
        'duration': dur,
        'asr_lines': list(asr_lines or []),
        'candidate_pool': pool,
        'candidates': {'pool': pool},
    }


def make_provider_call_factory(provider_pid: str, timeout: float = 90.0, max_tokens: int = 2048) -> Callable[[str, Dict[str, Any]], Callable]:
    """返回 run_full_pipeline 需要的 call_llm_factory(candidate_id, align_input) -> call_llm(messages, meta)。
    在线官方 API 自动收敛超时(<=30s)/max_tokens(<=1536)，本地模型参数不变；不发起真实请求。"""
    spec = llr.provider_info(str(provider_pid), with_secret=True)
    if not spec:
        raise ValueError('unknown_provider:%s' % provider_pid)
    if spec.get('kind') == 'online' and not spec.get('has_key'):
        raise ValueError('missing_api_key:%s' % provider_pid)
    if spec.get('kind') == 'online':
        # 在线官方 API：超时/最大 token 收敛到保守上限（不改变本地模型参数；不发起真实请求）
        try:
            timeout = float(timeout)
        except Exception:
            timeout = ONLINE_TIMEOUT_CAP
        if not (timeout == timeout) or timeout <= 0:
            timeout = ONLINE_TIMEOUT_CAP
        timeout = min(max(timeout, 3.0), ONLINE_TIMEOUT_CAP)
        try:
            max_tokens = int(max_tokens)
        except Exception:
            max_tokens = ONLINE_MAX_TOKENS_CAP
        max_tokens = min(max(max_tokens, 128), ONLINE_MAX_TOKENS_CAP)
    raw_call = llr.make_call_fn(spec)
    base_url = spec.get('base_url') or ''
    model = spec.get('model') or 'local'

    def _factory(candidate_id: str, align_input: Dict[str, Any]):
        def _call_llm(messages: List[Dict[str, Any]], meta: Dict[str, Any]) -> Dict[str, Any]:
            t0 = time.time()
            content, m = raw_call(base_url, model, messages, max_tokens=int(max_tokens), temperature=0.0,
                                  timeout=float(timeout), json_mode=True)
            m = m or {}
            wall = float(m.get('wall_sec') or (time.time() - t0))
            usage = {
                'prompt_tokens': int(m.get('prompt_tokens') or m.get('prompt_tokens_prompt') or 0),
                'completion_tokens': int(m.get('completion_tokens') or 0),
            }
            return {'text': str(content or ''), 'usage': usage, 'wall_sec': wall, 'model': model}
        return _call_llm
    return _factory


# ============================ 只读质量侧车 / 可选修复（纯函数；异常吞掉） ============================
def _qc_flag(name: str, default: str = '0') -> bool:
    """读取布尔开关环境变量（仅显式 1/true/on/yes 为开；默认关）。"""
    try:
        return str(os.environ.get(name, default)).strip().lower() in _ENV_TRUE
    except Exception:
        return False


def _qc_safe_key(key: Any) -> str:
    try:
        return re.sub(r'[^0-9A-Za-z_\-]', '_', str(key or 'x')) or 'x'
    except Exception:
        return 'x'


def _qc_duration(item: Any, asr_norm: Optional[Sequence[Any]] = None) -> Optional[float]:
    """从 item 取音频时长；缺失时退回 ASR 覆盖末时间（纯本地，无外部请求）。"""
    try:
        it = item if isinstance(item, dict) else {}
        for k in ('duration', 'page_duration', 'dur', 'duration_sec'):
            v = it.get(k)
            if v:
                d = float(v)
                if d > 0:
                    return d
        mx = 0.0
        for s in (asr_norm or []):
            try:
                mx = max(mx, float(s[2]))
            except Exception:
                continue
        return mx or None
    except Exception:
        return None


def _qc_groups_from_detail(detail: Any, n_lines: int) -> List[List[List[int]]]:
    """把 pipeline 行级 detail（line_id='L3' / seg_ids=['S5']）还原为 map 风格 groups（1 起始索引）。"""
    try:
        groups = []
        idx = {}
        for d in (detail or []):
            if not isinstance(d, dict):
                continue
            lid = int(re.sub(r'[^0-9]', '', str(d.get('line_id') or '')) or 0)
            if lid < 1 or lid > int(n_lines or 0):
                continue
            aids = []
            for s in (d.get('seg_ids') or []):
                a = int(re.sub(r'[^0-9]', '', str(s)) or 0)
                if a > 0:
                    aids.append(a)
            if not aids:
                continue
            if lid in idx:
                groups[idx[lid]][0].extend(aids)
            else:
                idx[lid] = len(groups)
                groups.append([aids, [lid]])
        out = []
        for aids, lids in groups:
            seen = set()
            ua = []
            for a in aids:
                if a not in seen:
                    seen.add(a)
                    ua.append(a)
            out.append([ua, lids])
        return out
    except Exception:
        return []


def _qc_load_chars(key: Any) -> Optional[List[Any]]:
    """只读取现有逐句 ASR 缓存的 chars（<key>.linewise_asr.json），不写任何缓存；失败返回 None。"""
    try:
        k = str(key or '').strip()
        if not k:
            return None
        try:
            import paths as _paths
            root = _paths.dir('lyrics')
        except Exception:
            return None
        p = os.path.join(str(root), _qc_safe_key(k) + '.linewise_asr.json')
        if not os.path.isfile(p):
            return None
        try:
            if os.path.getsize(p) > 16 * 1024 * 1024:
                return None
        except Exception:
            pass
        with open(p, 'r', encoding='utf-8') as rf:
            d = json.load(rf)
        if not isinstance(d, dict) or not d.get('ok'):
            return None
        chs = d.get('chars') or []
        if not isinstance(chs, list) or len(chs) < 30:
            return None
        return chs
    except Exception:
        return None


def _qc_analyze(item: Any, case: Dict[str, Any], res: Dict[str, Any], asr_lines: Sequence[Any]) -> Dict[str, Any]:
    """只读质量检查：版本一致性 / 缺口与补行计划 / 缓存刷新计划 / 候选重排建议。

    无 GT、无文件写、无网络；任何子项异常只记录到 errors，不向外抛。返回内部信息 dict（qc 为可序列化侧车）。
    """
    qc: Dict[str, Any] = {'available': False, 'lib_version': None}
    info: Dict[str, Any] = {'qc': qc, 'rep': None, 'ver': None, 'cand_lines': None, 'asr_norm': None,
                            'duration': None, 'cid': None, 'rank': None, 'rep_skip_reason': None}
    errors: List[str] = []
    try:
        if _ltf is None:
            qc['error'] = 'lyric_text_fix_unavailable'
            qc['errors'] = errors
            return info
        qc['lib_version'] = getattr(_ltf, '__version__', None)
        # 1) ASR 规范化（与 aa.parse_asr_lines 同序，S 编号一致）
        asr_norm: List[List[Any]] = []
        try:
            for s in (aa.parse_asr_lines(asr_lines) or []):
                st = float(s.get('start') or 0.0)
                en = s.get('end')
                asr_norm.append([st, str(s.get('text') or ''), float(en) if en is not None else st])
        except Exception as e:
            errors.append('parse_asr:' + type(e).__name__)
            asr_norm = []
        info['asr_norm'] = asr_norm
        dur = _qc_duration(item, asr_norm)
        info['duration'] = dur
        mat = res.get('materialized') if isinstance(res, dict) else None
        mat = mat if isinstance(mat, dict) else {}
        cid = str(mat.get('candidate_id') or (res.get('chosen_candidate') if isinstance(res, dict) else '') or '')
        info['cid'] = cid
        pool = case.get('candidate_pool') or []
        pool_map: Dict[str, Dict[str, Any]] = {}
        for i, e in enumerate(pool or []):
            try:
                if isinstance(e, dict):
                    pool_map[str(e.get('candidate_id') or ('C%d' % (i + 1)))] = e
            except Exception:
                continue
        chosen_entry = pool_map.get(cid) or {}
        cand_lines = [str(x).strip() for x in (chosen_entry.get('lines') or []) if str(x).strip()]
        info['cand_lines'] = cand_lines
        item_obj = {'title': case.get('title') or '', 'short_name': case.get('title') or '',
                    'duration': dur or 0.0}
        # 2) 音源版本一致性
        ver = None
        try:
            cand_obj = {'id': cid, 'lines': cand_lines, 'track_name': chosen_entry.get('track_name') or '',
                        'artist': chosen_entry.get('artist') or '', 'source': chosen_entry.get('source') or '',
                        'duration_sec': chosen_entry.get('duration_sec')}
            ver = _ltf.check_version_consistency(item_obj, cand_obj, asr_norm)
            info['ver'] = ver
        except Exception as e:
            errors.append('version:' + type(e).__name__)
        # 3) ASR 缓存刷新计划（仅告知，不自动重跑）
        refresh = None
        try:
            refresh = _ltf.check_cache_refresh(asr_norm, dur or 0.0)
        except Exception as e:
            errors.append('refresh:' + type(e).__name__)
        # 4) 输出完整性：补行计划 / 缺口标注（有被丢弃 ASR 句或 ASR-only 行时只报告不计划修复）
        rep = None
        rep_skip: Optional[str] = None
        try:
            detail = mat.get('detail') or []
            groups = _qc_groups_from_detail(detail, len(cand_lines))
            st = mat.get('stats') if isinstance(mat.get('stats'), dict) else {}
            n_bad = (int(st.get('dropped_asr_only') or 0) + int(st.get('dropped_uncertain') or 0)
                     + int(st.get('dropped_low_conf') or 0))
            any_asr_only = any(isinstance(d, dict) and d.get('line_id') is None for d in detail)
            if not groups:
                rep_skip = 'no_groups'
            elif any_asr_only:
                rep_skip = 'asr_only_lines_present'
            elif n_bad > 0:
                rep_skip = 'dropped_asr_segments'
            else:
                rep = _ltf.repair_output(groups, cand_lines, asr_norm, dur or 0.0, version=ver)
                info['rep'] = rep
        except Exception as e:
            errors.append('repair:' + type(e).__name__)
        info['rep_skip_reason'] = rep_skip
        # 5) 候选重排建议（仅小池计算，纯 CPU；只给建议不切换）
        rank_info = None
        try:
            if 2 <= len(pool_map) <= 12 and asr_norm:
                cands = []
                for i, e in enumerate(pool or []):
                    if not isinstance(e, dict):
                        continue
                    cands.append({'id': str(e.get('candidate_id') or ('C%d' % (i + 1))),
                                  'track_name': e.get('track_name') or '', 'artist': e.get('artist') or '',
                                  'source': e.get('source') or '', 'lines': e.get('lines') or [],
                                  'duration_sec': e.get('duration_sec')})
                rk = _ltf.rank_candidates(item_obj, cands, asr_norm, topk=3)
                best = rk.get('best')
                sc_by = {str(r.get('cid')): float(r.get('score') or 0.0) for r in (rk.get('ranked') or [])}
                best_sc = float(sc_by.get(str(best)) or 0.0)
                chosen_sc = float(sc_by.get(str(cid)) or 0.0)
                ratio = (best_sc / chosen_sc) if chosen_sc > 0 else None
                switch = bool(best and str(best) != str(cid) and ratio is not None
                              and ratio >= float((_ltf.RANK_CFG or {}).get('switch_ratio', 1.10)))
                rank_info = {'best': best, 'chosen': cid, 'switch_recommended': switch,
                             'switch_ratio': round(ratio, 3) if ratio is not None else None,
                             'margin': rk.get('margin'),
                             'top': [{'cid': str(r.get('cid')), 'score': round(float(r.get('score') or 0.0), 4)}
                                     for r in (rk.get('ranked') or [])]}
            info['rank'] = rank_info
        except Exception as e:
            errors.append('rank:' + type(e).__name__)
        # 6) 侧车汇总（紧凑、只读）
        ver_c = None
        if isinstance(ver, dict):
            ver_c = {'verdict': ver.get('verdict'), 'uncovered_ratio': ver.get('uncovered_ratio'),
                     'repeated_long_uncovered_ratio': ver.get('repeated_long_uncovered_ratio'),
                     'long_uncovered_ratio': ver.get('long_uncovered_ratio'), 'flags': ver.get('flags') or [],
                     'asr_lyric_segments': ver.get('asr_lyric_segments'), 'asr_lyric_dur': ver.get('asr_lyric_dur'),
                     'uncovered_segments': (ver.get('uncovered_segments') or [])[:6]}
        refresh_c = None
        if isinstance(refresh, dict):
            refresh_c = {'need_refresh': bool(refresh.get('need_refresh')), 'flags': refresh.get('flags') or [],
                         'reasons': refresh.get('reasons') or [], 'plan': refresh.get('plan'),
                         'covered_t0': refresh.get('covered_t0'), 'covered_t1': refresh.get('covered_t1'),
                         'covered_ratio': refresh.get('covered_ratio')}
        rep_c: Dict[str, Any] = {'skipped': bool(rep_skip), 'skip_reason': rep_skip, 'status': None,
                                 'n_filled_planned': 0, 'n_gap_lines': 0, 'fills_planned': [], 'gaps': []}
        if isinstance(rep, dict):
            rep_c = {'skipped': False, 'skip_reason': None, 'status': rep.get('status'),
                     'n_filled_planned': len(rep.get('fills') or []),
                     'n_gap_lines': int(rep.get('n_gap_lines') or 0),
                     'fills_planned': [{'lid': f.get('lid'), 'aid': f.get('aid'), 't0': f.get('t0'), 't1': f.get('t1'),
                                        'conf': f.get('conf'), 'mode': f.get('mode')}
                                       for f in (rep.get('fills') or [])],
                     'gaps': [{'lo': g.get('lo'), 'hi': g.get('hi'), 'n': g.get('n'), 'reason': g.get('reason'),
                               'u_n': g.get('u_n'), 'bracket': g.get('bracket'), 'hint': g.get('hint')}
                              for g in (rep.get('gaps') or [])]}
        qc.update({'available': True, 'candidate_id': cid, 'duration': dur,
                   'version_check': ver_c, 'refresh': refresh_c, 'gaps': rep_c,
                   'candidate_rank': rank_info, 'errors': errors})
    except Exception as e:
        try:
            qc['available'] = False
            qc['error'] = type(e).__name__
            qc['errors'] = errors
        except Exception:
            pass
    return info


def _qc_apply_text_fix(out: Dict[str, Any], info: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """BM_TEXT_FIX=1：仅 accepted 且版本一致时，用 repair_output 的计划补行（文本取候选自身）；异常返回 None 不改旧结果。"""
    try:
        rep = info.get('rep')
        ver = info.get('ver') or {}
        cand_lines = info.get('cand_lines') or []
        if not isinstance(rep, dict) or rep.get('status') != 'ok' or ver.get('verdict') != 'ok':
            return None
        fills = []
        for f in (rep.get('fills') or []):
            try:
                lid = int(f.get('lid') or 0)
            except Exception:
                continue
            if 1 <= lid <= len(cand_lines):
                fills.append((f, lid))
        if not fills:
            return None
        merged = []
        for ln in (out.get('final_lines') or []):
            if isinstance(ln, (list, tuple)) and len(ln) >= 2:
                try:
                    merged.append([round(float(ln[0]), 2), str(ln[1])])
                except Exception:
                    pass
        for f, lid in fills:
            merged.append([round(float(f.get('t0') or 0.0), 2), str(cand_lines[lid - 1])])
        merged.sort(key=lambda x: x[0])
        out['final_lines'] = merged
        out['n_lines'] = len(merged)
        return {'applied': True, 'lib_version': (info.get('qc') or {}).get('lib_version'), 'n_filled': len(fills),
                'n_gap_lines': int(rep.get('n_gap_lines') or 0),
                'fills': [{'lid': lid, 't0': f.get('t0'), 't1': f.get('t1'), 'conf': f.get('conf'),
                           'mode': f.get('mode'), 'text': str(cand_lines[lid - 1])[:60]} for f, lid in fills]}
    except Exception as e:
        return {'applied': False, 'error': type(e).__name__}


def run_new_skill(item: Optional[Dict[str, Any]], asr_lines: Sequence[Any], candidates: Sequence[Any],
                  provider_pid: str = '', call_llm_factory: Optional[Callable] = None,
                  shortlist_size: int = 2, seg_size: int = 30, lyric_ahead: int = 60,
                  lyric_lookback: int = 30, max_windows: int = 6, repair_retries: int = 1,
                  timeout: float = 90.0, max_tokens: int = 2048,
                  policy: Optional[Dict[str, Any]] = None, gate_cfg: Optional[Dict[str, Any]] = None,
                  env: Optional[Dict[str, Any]] = None,
                  asr_chars: Optional[Sequence[Any]] = None) -> Dict[str, Any]:
    """跑新 Skill 全栈对齐；返回统一摘要 + final_lines（[[start,text],...]），不写任何缓存。

    附加只读侧车 `quality_checks`（版本一致性/缺口与补行计划/缓存刷新计划/候选重排建议；失败吞掉，不影响旧字段）。
    可选开关（默认关）：BM_TEXT_FIX=1 补 accepted 且版本一致的漏行；BM_ALIGN_REFINE=1 用已有 ASR chars 重估起点。
    """
    t0 = time.time()
    case = build_inline_case(item, asr_lines, candidates)
    if not case['candidate_pool']:
        return {'ok': False, 'version': NEW_SKILL_VERSION, 'status': 'no_candidates', 'verdict': 'fallback_old_flow',
                'final_lines': [], 'reasons': ['no_candidates'], 'elapsed_sec': round(time.time() - t0, 3)}
    if not case['asr_lines']:
        return {'ok': False, 'version': NEW_SKILL_VERSION, 'status': 'no_asr', 'verdict': 'fallback_old_flow',
                'final_lines': [], 'reasons': ['no_asr'], 'elapsed_sec': round(time.time() - t0, 3)}
    factory = call_llm_factory
    if factory is None:
        if not str(provider_pid or '').strip():
            return {'ok': False, 'version': NEW_SKILL_VERSION, 'status': 'no_provider', 'verdict': 'fallback_old_flow',
                    'final_lines': [], 'reasons': ['no_provider'], 'elapsed_sec': round(time.time() - t0, 3)}
        factory = make_provider_call_factory(provider_pid, timeout=timeout, max_tokens=max_tokens)
    res = aa.run_full_pipeline(case, factory, shortlist_size=int(shortlist_size), seg_size=int(seg_size),
                               lyric_ahead=int(lyric_ahead), lyric_lookback=int(lyric_lookback),
                               max_windows=int(max_windows), repair_retries=int(repair_retries),
                               policy=policy, gate_cfg=gate_cfg, env=env) or {}
    mat = res.get('materialized') or {}
    lines = mat.get('lines') if isinstance(mat, dict) else []
    if not isinstance(lines, list):
        lines = []
    out_lines = []
    for ln in lines:
        if isinstance(ln, (list, tuple)) and len(ln) >= 2:
            try:
                out_lines.append([round(float(ln[0]), 2), str(ln[1])])
            except Exception:
                pass
    status = str(res.get('status') or res.get('verdict') or '')
    out = {
        'ok': status == 'accepted' and bool(out_lines),
        'version': NEW_SKILL_VERSION,
        'status': status,
        'verdict': res.get('verdict'),
        'reasons': res.get('reasons') or [],
        'last_verdict': res.get('last_verdict'),
        'last_reasons': res.get('last_reasons') or [],
        'chosen_candidate': res.get('chosen_candidate'),
        'candidate_id': (mat.get('candidate_id') if isinstance(mat, dict) else None) or res.get('chosen_candidate'),
        'final_lines': out_lines,
        'n_lines': len(out_lines),
        'stats': (mat.get('stats') if isinstance(mat, dict) else None),
        'gate': res.get('gate'),
        'usage': res.get('usage'),
        'windows': res.get('windows'),
        'rank': res.get('rank'),
        'tried': res.get('tried'),
        'elapsed_sec': round(time.time() - t0, 3),
    }
    # ---- 只读侧车 quality_checks（默认仅附加，不改任何旧字段；异常吞掉）----
    info: Dict[str, Any] = {}
    try:
        info = _qc_analyze(item, case, res, asr_lines) or {}
        qc = info.get('qc')
        if isinstance(qc, dict):
            out['quality_checks'] = qc
    except Exception as e:
        try:
            out['quality_checks'] = {'available': False, 'error': type(e).__name__}
        except Exception:
            pass
    # ---- 可选 BM_TEXT_FIX=1：补 accepted 且版本一致的漏行（默认 0 完全不改 final_lines）----
    try:
        if _qc_flag('BM_TEXT_FIX', '0') and out.get('ok'):
            fx = _qc_apply_text_fix(out, info)
            if fx is None:
                _ver = (info.get('ver') or {}).get('verdict') if isinstance(info.get('ver'), dict) else None
                _rep = info.get('rep') if isinstance(info.get('rep'), dict) else None
                if _ver == 'mismatch' or (_rep or {}).get('status') == 'blocked_version_mismatch':
                    _why = 'version_mismatch'
                elif info.get('rep_skip_reason'):
                    _why = str(info.get('rep_skip_reason'))
                else:
                    _why = 'no_fills'
                out['text_fix'] = {'applied': False, 'reason': _why}
            else:
                out['text_fix'] = fx
    except Exception as e:
        try:
            out['text_fix'] = {'applied': False, 'error': type(e).__name__}
        except Exception:
            pass
    # ---- 可选 BM_ALIGN_REFINE=1：R1 字符级起点重估（默认 0；无 chars 跳过；异常全回退）----
    try:
        if _qc_flag('BM_ALIGN_REFINE', '0') and out.get('final_lines'):
            if _lar is None:
                out['align_refine'] = {'applied': False, 'reason': 'module_unavailable'}
            else:
                chars = asr_chars if asr_chars is not None else _qc_load_chars(case.get('id'))
                if not chars:
                    out['align_refine'] = {'applied': False, 'reason': 'no_asr_chars'}
                else:
                    rr = _lar.retime_lines(out.get('final_lines') or [], chars, duration=info.get('duration'), profile='strict')
                    if isinstance(rr, dict) and rr.get('applied'):
                        new_lines = []
                        for x in (rr.get('lines') or []):
                            if isinstance(x, (list, tuple)) and len(x) >= 2:
                                new_lines.append([round(float(x[0]), 2), str(x[1])])
                        if new_lines:
                            out['final_lines'] = new_lines
                            out['n_lines'] = len(new_lines)
                        st = rr.get('stats') or {}
                        out['align_refine'] = {'applied': True, 'reason': rr.get('reason'),
                                               'n_changed': len(rr.get('changes') or []),
                                               'changes': (rr.get('changes') or [])[:80],
                                               'stats': {k: st.get(k) for k in ('n_lines', 'n_out_tokens', 'n_asr_tokens',
                                                                                'anchored', 'interpolated', 'anchor_ratio')}}
                    else:
                        out['align_refine'] = {'applied': False, 'reason': (rr or {}).get('reason') if isinstance(rr, dict) else 'bad_result'}
    except Exception as e:
        try:
            out['align_refine'] = {'applied': False, 'error': type(e).__name__}
        except Exception:
            pass
    return out


def choose_plan(item: Optional[Dict[str, Any]] = None, cache: Optional[Dict[str, Any]] = None,
                scenario: Any = 'daily_listen', env: Optional[Dict[str, Any]] = None,
                user_pref: Any = None) -> Dict[str, Any]:
    """薄封装：透传 lyric_quality_policy.choose_quality_mode（纯函数；不改变任何 run_* 行为、不触发 IO）。"""
    import lyric_quality_policy as _lqp
    return _lqp.choose_quality_mode(item, cache, None, scenario=scenario, user_pref=user_pref, env=env)


__all__ = ['NEW_SKILL_VERSION', 'build_inline_case', 'make_provider_call_factory', 'run_new_skill', 'choose_plan']
