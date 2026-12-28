# -*- coding: utf-8 -*-
"""lyric_task_router.py —— 歌词任务类型/强度路由器（纯规则决策，不读写文件、不触网、不启停服务）。

定位：生产流程的第一层“任务分配”。先判断这是一个什么类型的歌词任务，再分配给不同强度的
模型/工作流与验收方式，避免所有歌都走同一条重流程。

研究依据（2026-12-28 既有结论，不改模型、不重新训练）：
- 简单且与实唱一致的歌：继续走旧快速通道（缓存/在线候选 + 轻量流程/小模型）最省资源；
- 改版翻唱/改词/同名多版本：先走增强候选守卫/旧模型，必要时升级全栈对齐；
- 剪辑/少唱多唱/重复/长歌截断/低锚定：需要完整 ASR 语义对齐（新 Skill，重流程）；
- 长混音/串烧/合集/多歌：交给 long_mix / mashup 预处理与分段流程，不硬套单曲；
- 纯音乐/伴奏/应弃答：直接弃答，不配词；
- 无元数据（MAD/MMD/纯混剪等）：先走候选召回/识曲，找不到不猜；
- 游戏模式/低配：只允许快路或推迟重任务（具体资源策略由上游调度层决定）。
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

ROUTER_VERSION = 'lyric-task-router.v1'

TASK_FAST = 'fast_single'
TASK_ENHANCED = 'enhanced_single'
TASK_FULL = 'full_align_single'
TASK_LONG_MIX = 'long_mix'
TASK_MASHUP = 'mashup'
TASK_INSTRUMENTAL = 'instrumental'
TASK_PARTIAL = 'partial_clip'
TASK_UNKNOWN = 'unknown_identity'

ROUTE_FAST = 'fast'
ROUTE_ENHANCED = 'enhanced'
ROUTE_FULL_ALIGN = 'full_align'
ROUTE_LONG_MIX = 'long_mix'
ROUTE_MASHUP = 'mashup'
ROUTE_ABSTAIN = 'abstain'
ROUTE_PARTIAL = 'partial_clip'
ROUTE_RECALL_FIRST = 'recall_first'

DIFFICULTY_BY_TASK = {
    TASK_FAST: 'easy',
    TASK_ENHANCED: 'medium',
    TASK_FULL: 'hard',
    TASK_LONG_MIX: 'hard',
    TASK_MASHUP: 'hard',
    TASK_INSTRUMENTAL: 'skip',
    TASK_PARTIAL: 'medium',
    TASK_UNKNOWN: 'unknown',
}

TIER_HINT_BY_TASK = {
    TASK_FAST: {'primary': 'small', 'fallback': 'tiny', 'note': '1B baseline；极弱机可 0.35B+WF_small'},
    TASK_ENHANCED: {'primary': 'small', 'fallback': 'mid', 'note': '1.7B/2B 增强；失败可升级 4B 全栈对齐'},
    TASK_FULL: {'primary': 'mid', 'fallback': 'large', 'note': '4B 主力；9B 更强；≤2B 只做子任务，不整首对齐'},
    TASK_LONG_MIX: {'primary': 'mid', 'fallback': 'large', 'note': '先按曲目分段，再逐段对齐；可先复用 long_mix 预处理'},
    TASK_MASHUP: {'primary': 'mid', 'fallback': 'large', 'note': '先复用 mashup 预处理/切分，再逐段对齐'},
    TASK_INSTRUMENTAL: {'primary': 'none', 'fallback': 'none', 'note': '不调用模型'},
    TASK_PARTIAL: {'primary': 'small', 'fallback': 'mid', 'note': '关键句/片段校验，按需升级'},
    TASK_UNKNOWN: {'primary': 'none', 'fallback': 'small', 'note': '先候选召回/识曲；未确认不写正式缓存'},
}

VALIDATION_BY_TASK = {
    TASK_FAST: ['cache_health', 'basic_coverage', 'timeline_sanity'],
    TASK_ENHANCED: ['cache_health', 'candidate_guard', 'actual_ktv_score'],
    TASK_FULL: ['actual_ktv_score', 'asr_evidence', 'anti_mechanical_order', 'timeline_p90'],
    TASK_LONG_MIX: ['segment_coverage', 'segment_order', 'overall_bounds'],
    TASK_MASHUP: ['segment_coverage', 'segment_order', 'overall_bounds'],
    TASK_INSTRUMENTAL: ['instrumental_zero_line_guard'],
    TASK_PARTIAL: ['key_line_coverage', 'key_time_refs', 'actual_ktv_score'],
    TASK_UNKNOWN: ['identity_confidence', 'no_guess_guard'],
}

# 标题/元数据信号
_HARD_TITLE_RX = re.compile(
    r'(改词|鬼畜|音mads?|音MAD|升\s*\d*\s*key|降\s*\d*\s*key|升调|降调|变速|加速版|慢放|'
    r'拼接|串烧|连唱|组曲|合集|混剪|medley|mashup|re-?mix|rearrange|串烧版|缝合)', re.I)
_MEDIUM_TITLE_RX = re.compile(r'(翻唱|cover|AI翻唱|AI\s*翻唱|戏腔|升调版|降调版|片段|截取|短版|片段版|live|现场|演唱会)', re.I)
_LONG_TITLE_RX = re.compile(r'(串烧|连唱|合集|歌单|整专|专辑连播|组曲|medley|non[\s\-]?stop|多首|\d+\s*首)', re.I)
_MASHUP_TITLE_RX = re.compile(r'(mashup|混剪|联动|缝合|串烧|remix|re-?mix|多歌手|梦幻联动)', re.I)
_GENERIC_MAD_TITLE_RX = re.compile(
    r'(MAD|AMV|GMV|MMD|PV|手书|高燃|超燃|燃向|踩点|纯享|听歌向|神曲|混剪|'
    r'歌单|BGM|音乐分享|好听|循环|4K|1080P|60帧|动态壁纸)', re.I)

_HARD_CACHE_FLAGS = ('timeline_suspect', 'asr_timeline_conflict', 'needs_confirm',
                     'content_suspect', 'timeline_conflict')
_P0_FLAGS = ('confirmed_by_user', 'manual_aligned', 'lyrics_unreliable', 'meme_unreliable')


def _to_float(v: Any, default: float = 0.0) -> float:
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v or '').strip()
    if not s:
        return default
    try:
        return float(s)
    except Exception:
        pass
    if ':' in s:
        try:
            parts = [int(float(x)) for x in s.split(':') if x != '']
            n = 0
            for p in parts:
                n = n * 60 + p
            return float(n)
        except Exception:
            return default
    try:
        return float(re.sub(r'[^0-9.]', '', s) or default)
    except Exception:
        return default


def _duration(item: Dict[str, Any], signals: Dict[str, Any]) -> float:
    for k in ('duration', 'dur', 'page_duration', 'total_duration'):
        if item.get(k) not in (None, ''):
            v = _to_float(item.get(k), 0.0)
            if v > 0:
                return v
    v = _to_float(signals.get('duration'), 0.0)
    return v


def _clean_title(item: Dict[str, Any]) -> str:
    return str(item.get('title') or item.get('part') or item.get('part_title') or '').strip()


def _try_long_mix(item: Dict[str, Any]) -> Dict[str, Any]:
    try:
        import long_mix_lyric as lm
        r = lm.is_long_mix_candidate(item) or {}
        if isinstance(r, dict) and r.get('use'):
            return {'use': True, 'reason': r.get('reason') or '', 'signals': list(r.get('signals') or [])}
    except Exception:
        pass
    # 轻量兜底（模块不可用或导入失败时）
    title = _clean_title(item)
    dur = _duration(item, {})
    if _LONG_TITLE_RX.search(title) or item.get('long_mix') or item.get('force_long_mix') \
            or item.get('tracklist') or item.get('long_mix_timed') or item.get('long_mix_names'):
        return {'use': True, 'reason': '标题/字段含长混音或歌单特征', 'signals': ['fallback_rule']}
    if dur >= 900.0:
        return {'use': True, 'reason': '视频时长 >= 15 分钟', 'signals': ['duration_%ds' % int(dur)]}
    return {'use': False, 'reason': '', 'signals': []}


def _try_mashup(item: Dict[str, Any]) -> Dict[str, Any]:
    try:
        import mashup_lyric as mm
        det = mm.is_mashup_candidate(item) or {}
        if det.get('use'):
            try:
                if mm.should_take_precedence(item):
                    return {'use': True, 'reason': det.get('reason') or '', 'signals': list(det.get('signals') or [])}
            except Exception:
                return {'use': True, 'reason': det.get('reason') or '', 'signals': list(det.get('signals') or [])}
    except Exception:
        pass
    title = _clean_title(item)
    dur = _duration(item, {})
    if _MASHUP_TITLE_RX.search(title) and dur and dur < 900.0 and not _LONG_TITLE_RX.search(title):
        return {'use': True, 'reason': '标题含混剪/联动/mashup 特征', 'signals': ['fallback_rule']}
    return {'use': False, 'reason': '', 'signals': []}


def _try_instrumental(item: Dict[str, Any], cache: Optional[Dict[str, Any]],
                      signals: Optional[Dict[str, Any]] = None) -> bool:
    # 有实际歌词缓存 or ASR 已证持续人声 → 不判纯音乐（防止 tname=伴奏 等元数据误杀）
    sig = signals or {}
    if isinstance(cache, dict) and str(cache.get('source') or '') == 'instrumental':
        return True
    try:
        if isinstance(cache, dict) and len(cache.get('lines') or []) >= 5:
            return False
    except Exception:
        pass
    try:
        if int(sig.get('asr_n') or 0) >= 4:
            return False
    except Exception:
        pass
    try:
        import lyrics as lyr
        if hasattr(lyr, '_is_instrumental_like') and bool(lyr._is_instrumental_like(item)):
            return True
    except Exception:
        pass
    t = _clean_title(item)
    if re.search(r'(纯音乐|伴奏|instrumental|无人声|无唱词|纯演奏|钢琴演奏|器乐)', t, re.I):
        if re.search(r'(无人声|无唱词)', t) or not re.search(r'(翻唱|演唱|清唱|cover)', t, re.I):
            return True
    return False


def _identity_unknown(item: Dict[str, Any], signals: Dict[str, Any], title: str) -> bool:
    if signals.get('identity_unknown') or item.get('identity_unknown'):
        return True
    if signals.get('candidate_recall_low'):
        return True
    if not title:
        return True
    # 抽象 MAD/MMD/GMV 等标题：去掉通用标签后几乎没有歌名/歌手信息，且无书名号/横杠/feat
    if _GENERIC_MAD_TITLE_RX.search(title) and not re.search(r'[《》\-—]|\bfeat\.?\b', title, re.I):
        residue = _GENERIC_MAD_TITLE_RX.sub('', title)
        residue = re.sub(r'[\s\W_【】\[\]()（）!！?？,，.。·\-_/\\|]+', '', residue)
        if len(residue) <= 2:
            return True
    return False


def _cache_health(cache: Optional[Dict[str, Any]], signals: Dict[str, Any]) -> Dict[str, Any]:
    out = {'has_cache': bool(cache), 'ok': False, 'bad_flags': [], 'p0': False, 'lines': 0}
    if isinstance(cache, dict):
        lines = cache.get('lines') or []
        out['lines'] = len(lines) if isinstance(lines, list) else 0
        out['ok'] = bool(cache.get('ok', True)) and out['lines'] >= 5 and not any(cache.get(k) for k in _HARD_CACHE_FLAGS)
        out['bad_flags'] = [k for k in _HARD_CACHE_FLAGS if cache.get(k)]
        out['p0'] = bool(any(cache.get(k) for k in _P0_FLAGS))
        src = str(cache.get('source') or '')
        if src in ('asr_local', 'asr', 'linewise_asr'):
            out.setdefault('source', src)
    # 外部 signals 也可传旧评估结果
    if signals.get('old_missing') is not None:
        try:
            out['old_missing'] = int(signals.get('old_missing') or 0)
        except Exception:
            pass
    if signals.get('old_extra') is not None:
        try:
            out['old_extra'] = int(signals.get('old_extra') or 0)
        except Exception:
            pass
    if signals.get('verify_ratio') is not None:
        try:
            out['verify_ratio'] = float(signals.get('verify_ratio'))
        except Exception:
            pass
    if signals.get('old_status'):
        out['old_status'] = str(signals.get('old_status'))
    if signals.get('old_truncated_40') or signals.get('repeat_detected') or signals.get('order_anomaly'):
        out['complex_flags'] = [k for k in ('old_truncated_40', 'repeat_detected', 'order_anomaly') if signals.get(k)]
    return out


def classify_task(item: Optional[Dict[str, Any]], cache: Optional[Dict[str, Any]] = None,
                  signals: Optional[Dict[str, Any]] = None,
                  config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """返回一个纯决策结果 dict（不产生副作用）。

    参数：
      item: 曲目 dict（title/duration/tid/tname/tag/desc/pages_count/part/tracklist/...）
      cache: 现有歌词缓存 dict（可为 None）
      signals: 上游已有分析结果（asr_n/cand_n/old_missing/old_extra/verify_ratio/
               repeat_detected/order_anomaly/old_truncated_40/identity_unknown/
               candidate_recall_low/partial 等）
      config: 预留配置项（可含 min_duration_long_sec 等）
    """
    item = dict(item or {}) if isinstance(item, dict) else {}
    signals = dict(signals or {}) if isinstance(signals, dict) else {}
    config = dict(config or {}) if isinstance(config, dict) else {}
    title = _clean_title(item)
    dur = _duration(item, signals)

    # 上游显式指定（更高优先级，便于测试与未来人工标记）
    forced = str(item.get('force_task_type') or signals.get('task_type') or '').strip()
    if forced in (TASK_FAST, TASK_ENHANCED, TASK_FULL, TASK_LONG_MIX, TASK_MASHUP,
                  TASK_INSTRUMENTAL, TASK_PARTIAL, TASK_UNKNOWN):
        return _result(forced, ['forced_by_caller'], {'title': title, 'duration': dur, 'forced': True}, cache, signals)

    # 1) 纯音乐/伴奏/无人声 → 不配词，不调用模型
    if _try_instrumental(item, cache, signals):
        return _result(TASK_INSTRUMENTAL, ['instrumental_like'], {'title': title, 'duration': dur}, cache, signals)

    # 2) 长混音/串烧/合集/多歌 vs 多歌手混剪：先问 mashup 分工（短时长多歌手混剪优先 mashup），再问 long_mix
    mm = _try_mashup(item)
    lm = _try_long_mix(item)
    if mm.get('use'):
        return _result(TASK_MASHUP, ['mashup_detected'] + ([mm.get('reason')] if mm.get('reason') else []),
                       {'title': title, 'duration': dur, 'mashup_signals': mm.get('signals') or []}, cache, signals)
    # long_mix 若只因为 duration>=min 触发、标题无混音/歌单特征，且不是显式 long_mix，则视为长单曲/长改版
    if lm.get('use'):
        lm_sig = lm.get('signals') or []
        only_duration = bool(lm_sig) and all(str(x).startswith('duration_') for x in lm_sig)
        explicit_lm = bool(item.get('long_mix') or item.get('force_long_mix') or item.get('tracklist')
                           or item.get('long_mix_timed') or item.get('long_mix_names'))
        if not (only_duration and not explicit_lm and not _LONG_TITLE_RX.search(title)):
            return _result(TASK_LONG_MIX, ['long_mix_detected'] + ([lm.get('reason')] if lm.get('reason') else []),
                           {'title': title, 'duration': dur, 'long_mix_signals': lm_sig}, cache, signals)
        # 否则落到长单曲/长改版
        signals.setdefault('long_duration_single', dur)

    # 3) 无元数据/身份不明（MAD/MMD/抽象标题）→ 先候选召回
    if _identity_unknown(item, signals, title):
        return _result(TASK_UNKNOWN, ['identity_unknown_or_no_metadata'],
                       {'title': title, 'duration': dur}, cache, signals)

    # 4) 片段/截短
    if signals.get('partial') or item.get('partial') or re.search(r'(片段|截取|短版|cut版|片段版)', title, re.I):
        return _result(TASK_PARTIAL, ['partial_clip_signal'], {'title': title, 'duration': dur}, cache, signals)

    health = _cache_health(cache, signals)
    hard_title = bool(_HARD_TITLE_RX.search(title))
    medium_title = bool(_MEDIUM_TITLE_RX.search(title))
    hard_signals = []
    if health.get('bad_flags'):
        hard_signals.append('cache_bad:' + ','.join(health['bad_flags']))
    if health.get('complex_flags'):
        hard_signals.append('complex:' + ','.join(health['complex_flags']))
    if signals.get('repeat_detected'):
        hard_signals.append('repeat_detected')
    if signals.get('order_anomaly'):
        hard_signals.append('order_anomaly')
    if signals.get('old_truncated_40'):
        hard_signals.append('old_truncated_40')
    try:
        if health.get('old_missing', 0) >= 3 or health.get('old_extra', 0) >= 3:
            hard_signals.append('old_missing_or_extra')
    except Exception:
        pass
    try:
        if health.get('verify_ratio') is not None and float(health['verify_ratio']) < 0.35:
            hard_signals.append('low_verify_ratio')
    except Exception:
        pass
    if str(health.get('old_status') or '') in ('wrong_version', 'abstain', 'escape'):
        hard_signals.append('old_status_' + str(health.get('old_status')))
    if signals.get('asr_n') is not None and signals.get('cand_n') is not None:
        try:
            a, c = int(signals['asr_n']), int(signals['cand_n'])
            if a >= 25 and c >= 60:
                hard_signals.append('long_lyric_or_long_asr')
        except Exception:
            pass
    if dur >= float(config.get('long_single_sec', 600.0)):
        hard_signals.append('long_duration_%ds' % int(dur))

    # 缓存健康且无困难信号：即使标题是翻唱/戏腔也先走快路（简单一致的歌词交给便宜流程）
    if health.get('ok') and not hard_title and not hard_signals:
        return _result(TASK_FAST, ['healthy_cache', 'no_hard_signal'],
                       {'title': title, 'duration': dur, 'cache_health': health}, cache, signals)

    # 硬信号 / 标题明显改版 → 全栈对齐
    if hard_title or hard_signals:
        reasons = []
        if hard_title:
            reasons.append('hard_title')
        reasons.extend(hard_signals)
        return _result(TASK_FULL, reasons,
                       {'title': title, 'duration': dur, 'cache_health': health,
                        'hard_signals': hard_signals}, cache, signals)

    # 中等信号：翻唱/现场/截短等，先增强旧流程
    if medium_title or (cache is not None and not health.get('ok')):
        reasons = ['medium_title'] if medium_title else ['cache_not_healthy']
        return _result(TASK_ENHANCED, reasons,
                       {'title': title, 'duration': dur, 'cache_health': health}, cache, signals)

    # 默认：标准单曲走快路
    return _result(TASK_FAST, ['default_fast_single'],
                   {'title': title, 'duration': dur, 'cache_health': health}, cache, signals)


def _result(task_type: str, reasons: List[str], signals: Dict[str, Any],
            cache: Optional[Dict[str, Any]] = None, extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    route = {
        TASK_FAST: ROUTE_FAST,
        TASK_ENHANCED: ROUTE_ENHANCED,
        TASK_FULL: ROUTE_FULL_ALIGN,
        TASK_LONG_MIX: ROUTE_LONG_MIX,
        TASK_MASHUP: ROUTE_MASHUP,
        TASK_INSTRUMENTAL: ROUTE_ABSTAIN,
        TASK_PARTIAL: ROUTE_PARTIAL,
        TASK_UNKNOWN: ROUTE_RECALL_FIRST,
    }.get(task_type, ROUTE_FAST)
    out = {
        'version': ROUTER_VERSION,
        'task_type': task_type,
        'route': route,
        'difficulty': DIFFICULTY_BY_TASK.get(task_type, 'medium'),
        'model_tier_hint': dict(TIER_HINT_BY_TASK.get(task_type) or {}),
        'validation': list(VALIDATION_BY_TASK.get(task_type) or []),
        'reasons': [str(r) for r in (reasons or []) if r],
        'signals': signals or {},
        'priority': 100,
        'changed_behavior': False,  # 路由器只给决策，不直接改生产行为
    }
    if isinstance(extra, dict):
        # 不覆盖核心字段
        for k, v in extra.items():
            if k not in out:
                out[k] = v
    return out


_SHADOW_SEEN = set()


def shadow_snapshot(item: Optional[Dict[str, Any]], cands: Any = None, asr_lines: Any = None,
                    cache: Optional[Dict[str, Any]] = None, signals: Optional[Dict[str, Any]] = None,
                    path: Optional[str] = None, write: Optional[bool] = None) -> Dict[str, Any]:
    """影子模式：只计算路由并以 JSONL 记录，不改变任何生产行为；异常吞掉由调用方兜底。"""
    import os as _os
    import json as _json
    import time as _time
    sig = dict(signals or {}) if isinstance(signals, dict) else {}
    try:
        sig['asr_n'] = len(asr_lines or [])
        sig['cand_n'] = len(cands or [])
    except Exception:
        pass
    res = classify_task(item, cache=cache, signals=sig)
    if write is None:
        write = str(_os.environ.get('BM_TASK_ROUTER_SHADOW', '1')).strip().lower() not in ('0', 'false', 'off', 'no')
    if write:
        try:
            d = _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), 'monitor_logs')
            p = path or _os.path.join(d, 'task_router_shadow.jsonl')
            key = str((item or {}).get('key') or (item or {}).get('bvid') or '')
            mark = (key, res.get('task_type'), res.get('route'))
            if mark not in _SHADOW_SEEN:
                if len(_SHADOW_SEEN) > 4000:
                    _SHADOW_SEEN.clear()
                _SHADOW_SEEN.add(mark)
                rec = {
                    'ts': round(_time.time(), 2), 'key': key,
                    'title': _clean_title(item or {}), 'duration': _duration(item or {}, sig),
                    'task_type': res.get('task_type'), 'route': res.get('route'),
                    'difficulty': res.get('difficulty'), 'reasons': res.get('reasons'),
                    'model_tier_hint': (res.get('model_tier_hint') or {}).get('primary'),
                    'asr_n': sig.get('asr_n'), 'cand_n': sig.get('cand_n'),
                }
                _os.makedirs(_os.path.dirname(p), exist_ok=True)
                with open(p, 'a', encoding='utf-8') as f:
                    f.write(_json.dumps(rec, ensure_ascii=False) + '\n')
        except Exception:
            pass
    return res


def explain(result: Dict[str, Any]) -> str:
    """给日志/界面用的一行解释。"""
    if not isinstance(result, dict):
        return ''
    r = ','.join(result.get('reasons') or [])
    return 'task=%s route=%s difficulty=%s tier=%s reasons=%s' % (
        result.get('task_type'), result.get('route'), result.get('difficulty'),
        (result.get('model_tier_hint') or {}).get('primary'), r)


__all__ = [
    'ROUTER_VERSION', 'TASK_FAST', 'TASK_ENHANCED', 'TASK_FULL', 'TASK_LONG_MIX',
    'TASK_MASHUP', 'TASK_INSTRUMENTAL', 'TASK_PARTIAL', 'TASK_UNKNOWN',
    'ROUTE_FAST', 'ROUTE_ENHANCED', 'ROUTE_FULL_ALIGN', 'ROUTE_LONG_MIX', 'ROUTE_MASHUP',
    'ROUTE_ABSTAIN', 'ROUTE_PARTIAL', 'ROUTE_RECALL_FIRST',
    'classify_task', 'shadow_snapshot', 'explain',
]
