# -*- coding: utf-8 -*-
"""quality_policy.py —— 歌词生产“按需精度档位 / 场景策略”纯决策原型（只读、无副作用）。

定位
----
生产 `bili_music/lyric_task_router.py`（lyric-task-router.v1）回答“这是什么类型的歌词任务、该走哪条
路线”；本模块在它之上只增加一个**精度档位**维度，回答“这首歌、这个场景、这台机器、用户这个设置下，
现在应该做到什么精度、用什么模型、要不要算、算完能不能复用缓存”。

档位（由便宜到贵）
------------------
- fast     简单路径：候选筛选 + ASR 直接对轴 / 候选锚点守卫；不调 LLM 做语义对齐（0 token）。
           适用：健康缓存 / 旧快路结果 / ASR 与候选高度一致且无改版信号的标准单曲。
- enhanced 均衡：候选召回/版本守卫 + 旧增强流程（旧 optimized_workflow + 1B/1.7B 小模型；0.35B 仅兜底）。
           适用：普通翻唱/现场/中等信号/日常听歌里的困难歌（可后台升级）。
- full     完整：ASR 全栈语义对齐 + 分窗（每窗清上下文）+ 修复重试 1 次 + 质量门（读音证据/反机械顺排）。
           4B 本地主力；9B 可选；≤2B 不承担整首对齐。适用：K歌/舞台展示的困难歌、长混音/混剪分段后对齐。
- max      极致（用户显式开启）：最强模型（官方在线 API，需用户 key 且显式允许；否则本地 9B；再否则 4B 上限）
           + 多轮修复(≥2)/强制 clean/多候选复核 + 可离线预生成/缓存预热。用于美术展示、挑剔歌词、桌面/屏保常驻。

场景（场景策略）
----------------
- daily_listen  日常听歌（每日推荐/情绪歌单/随机下一首/预取）：默认便宜快速；困难歌先 enhanced，
                资源空闲且允许时后台升级 full（不阻塞播放）。
- karaoke       K歌：默认 auto 下 fast_single→fast（健康缓存/锚点直对），enhanced_single→enhanced，
                full_align_single/long_mix/mashup→full；不是所有歌都无脑 full。
- display       舞台展示组：屏保 / 桌面背景 / 大屏MV / 桌面常驻（与 K歌共用一套舞台参数，仅歌词样式可覆盖）：
                与 karaoke 同档位默认，但计算以非阻塞预生成/缓存预热（pregen）方式执行，一次生成多场景复用。
- 游戏模式不是场景而是资源状态（scenario 传 'game'/'gaming' 时自动置位）：默认只允许 fast，重档延迟到退出后；
  仅 allow_heavy_in_game 且 GPU 空闲时允许小模型 enhanced（≤2B、≤3 窗、≤25s）。
- 纯 CPU / 低配：full/max 不执行，降为 enhanced（1B/0.35B，CPU）并把重档排队（deferred_mode），或显式 defer。

只读约束
--------
- 不写任何文件、不联网、不启停服务；`sys.dont_write_bytecode=True` 防止 import 时写生产 __pycache__。
- 只读 import 生产 `lyric_task_router` 并调用其纯函数 `classify_task`；调用期间屏蔽它会延迟 import 的
  有副作用生产模块（lyrics / long_mix_lyric / mashup_lyric），只用 router 自带的轻量兜底规则（见
  `_safe_classify`）。因此个别依赖这些模块附加信号的边界分类可能与生产直连略有差异（报告中标“待验证”）。
- 生产 router 不可用时回落到本文件内的最小等价分类器（仅覆盖测试/离线场景）。
"""
from __future__ import annotations

import copy
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional, Tuple

sys.dont_write_bytecode = True  # 不向生产目录写 __pycache__

POLICY_VERSION = 'lyric-quality-policy.v1'
PREF_KEY = 'bm_lyric_quality_v1'
PREF_VERSION = 1

# ---------------------------------------------------------------------------
# 档位 / 场景常量
# ---------------------------------------------------------------------------
MODE_AUTO = 'auto'
MODE_FAST = 'fast'
MODE_ENHANCED = 'enhanced'
MODE_FULL = 'full'
MODE_MAX = 'max'
MODE_NONE = 'none'

SUBTITLE_OFF = 'off'
SUBTITLE_VISIBLE_ONLY = 'visible_only'
SUBTITLE_ALWAYS = 'always'
SUBTITLE_MODES = (SUBTITLE_OFF, SUBTITLE_VISIBLE_ONLY, SUBTITLE_ALWAYS)

CONCRETE_MODES = (MODE_FAST, MODE_ENHANCED, MODE_FULL, MODE_MAX)
USER_MODES = (MODE_AUTO, MODE_FAST, MODE_ENHANCED, MODE_FULL, MODE_MAX)
MODE_RANK = {MODE_NONE: 0, MODE_FAST: 1, MODE_ENHANCED: 2, MODE_FULL: 3, MODE_MAX: 4}
MODE_LABELS = {
    MODE_AUTO: '自动（推荐）',
    MODE_FAST: '快速省资源',
    MODE_ENHANCED: '均衡增强',
    MODE_FULL: '完整对齐',
    MODE_MAX: '极致（展示/离线）',
}

SCENE_DAILY = 'daily_listen'
SCENE_KARAOKE = 'karaoke'
SCENE_DISPLAY = 'display'
SCENES = (SCENE_DAILY, SCENE_KARAOKE, SCENE_DISPLAY)
SCENE_RANK = {SCENE_DAILY: 0, SCENE_KARAOKE: 1, SCENE_DISPLAY: 1}
SCENE_LABELS = {
    SCENE_DAILY: '日常听歌（推荐/歌单/随机/预取）',
    SCENE_KARAOKE: 'K歌',
    SCENE_DISPLAY: '舞台展示（屏保/桌面背景/大屏MV/桌面常驻，共享舞台参数）',
}

# scenario 别名 → (scene, subscene, is_game_state)
SCENE_ALIASES = {
    'daily': (SCENE_DAILY, 'daily', False),
    'daily_listen': (SCENE_DAILY, 'daily', False),
    'normal_listen': (SCENE_DAILY, 'daily', False),
    'normal': (SCENE_DAILY, 'daily', False),
    'listen': (SCENE_DAILY, 'daily', False),
    'random_next': (SCENE_DAILY, 'daily', False),
    'prefetch': (SCENE_DAILY, 'daily', False),
    'karaoke': (SCENE_KARAOKE, 'ktv', False),
    'ktv': (SCENE_KARAOKE, 'ktv', False),
    'sing': (SCENE_KARAOKE, 'ktv', False),
    'pmkara': (SCENE_KARAOKE, 'ktv', False),
    'display': (SCENE_DISPLAY, 'display', False),
    'stage': (SCENE_DISPLAY, 'display', False),
    'screensaver': (SCENE_DISPLAY, 'screensaver', False),
    'wallpaper': (SCENE_DISPLAY, 'wallpaper', False),
    'wallpaper_screensaver': (SCENE_DISPLAY, 'wallpaper', False),
    'pmwall': (SCENE_DISPLAY, 'wallpaper', False),
    'bigscreen': (SCENE_DISPLAY, 'bigscreen_mv', False),
    'bigscreen_mv': (SCENE_DISPLAY, 'bigscreen_mv', False),
    'mv': (SCENE_DISPLAY, 'bigscreen_mv', False),
    'desktop_pet': (SCENE_DISPLAY, 'desktop_resident', False),
    'game': (SCENE_DAILY, 'daily', True),
    'gaming': (SCENE_DAILY, 'daily', True),
    'game_mode': (SCENE_DAILY, 'daily', True),
}

# auto 模式下：场景 × 路由任务 → 默认档位（对应 K歌/展示可自动高档，日常便宜快速）
AUTO_BASE_MODE = {
    SCENE_DAILY: {
        'fast_single': MODE_FAST,
        'enhanced_single': MODE_ENHANCED,
        'partial_clip': MODE_ENHANCED,
        'full_align_single': MODE_ENHANCED,   # 日常：先增强；空闲时后台升 full
        'long_mix': MODE_ENHANCED,
        'mashup': MODE_ENHANCED,
    },
    SCENE_KARAOKE: {
        'fast_single': MODE_FAST,
        'enhanced_single': MODE_ENHANCED,
        'partial_clip': MODE_ENHANCED,
        'full_align_single': MODE_FULL,
        'long_mix': MODE_FULL,
        'mashup': MODE_FULL,
    },
    SCENE_DISPLAY: {
        'fast_single': MODE_FAST,
        'enhanced_single': MODE_ENHANCED,
        'partial_clip': MODE_ENHANCED,
        'full_align_single': MODE_FULL,
        'long_mix': MODE_FULL,
        'mashup': MODE_FULL,
    },
}

# 日常场景下 enhanced 基础档可“后台升级”到 full 的任务（仅当资源空闲且用户未关闭后台升级）
AUTO_BG_UPGRADE = {
    SCENE_DAILY: {
        'full_align_single': MODE_FULL,
        'long_mix': MODE_FULL,
        'mashup': MODE_FULL,
    },
    SCENE_KARAOKE: {},
    SCENE_DISPLAY: {},
}

# 简单路径阈值（fast 资格判定；全部可被 config 覆盖）
FAST_THRESHOLDS = {
    'anchor_capture_min': 0.55,      # ASR→候选锚点字符捕获率（低于则不可信）
    'top1_mean_sim_min': 0.50,       # top1 候选与 ASR 的平均行相似度
    'cand_margin_min': 0.10,         # top1 与 top2 候选分差（版本分叉小 → 不可 fast）
    'order_consistency_min': 0.85,   # top1 与 ASR 顺序一致性
    'verify_ratio_min': 0.35,        # 旧增强校验通过率（与 router 低校验阈值一致）
    'max_missing_or_extra': 2,       # 旧结果缺/多行 >=3 视为困难（与 router 一致）
    'max_duration_sec': 600.0,       # 长单曲
    'max_asr_segs': 45,              # 长歌/长 ASR
}

# 缓存困难标记（与生产 router 对齐）
_HARD_CACHE_FLAGS = ('timeline_suspect', 'asr_timeline_conflict', 'needs_confirm',
                     'content_suspect', 'timeline_conflict')
_P0_FLAGS = ('confirmed_by_user', 'manual_aligned', 'lyrics_unreliable', 'meme_unreliable')

# 成本估算常量（来自 asr_align / prompt_ladder / ktv_eval 实测的保守取整，见报告 §1.4）
_EST = {
    'enhanced': {'tokens_in': 3000, 'tokens_out': 380, 'gpu_s': 2.0, 'cpu_s': 8.0},
    'full_win': {'tokens_in': 2800, 'tokens_out': 650, 'gpu_s_4b': 3.5, 'gpu_s_9b': 8.0, 'start_s': 2.0},
    'max_factor': 1.8,
    'online_win': {'tokens_in': 6000, 'tokens_out': 1400, 'gpu_s': 8.0},  # 保守占位；在线 API 真实用量/延迟待验证
}


# ---------------------------------------------------------------------------
# 用户偏好：默认值 / 归一化 / 迁移
# ---------------------------------------------------------------------------
def default_prefs() -> Dict[str, Any]:
    """最简单的默认：全局 auto（按场景自动），K歌/展示自动较高档，展示可预生成。"""
    return {
        'v': PREF_VERSION,
        'mode': MODE_AUTO,
        'scenes': {
            SCENE_DAILY: {'mode': MODE_AUTO},
            SCENE_KARAOKE: {'mode': MODE_AUTO},
            SCENE_DISPLAY: {'mode': MODE_AUTO, 'pregen': True},
        },
        'allow_online_api': False,        # 在线 API（max 档）默认关；需用户显式允许且已配官方 key
        'allow_heavy_in_game': False,     # 游戏模式默认不做重任务；显式开启且 GPU 空闲才允许小模型 enhanced
        'game_mode': False,               # user simple switch: gaming mode limits heavy flow when on
        'allow_background_upgrade': True, # 空闲时后台把日常 enhanced 升到 full（不阻塞播放）
        'subtitle_service_mode': SUBTITLE_VISIBLE_ONLY,  # 字幕服务：off 完全关闭 / visible_only 仅可见时 / always 常驻预生成
    }


def _as_bool(v: Any, default: bool) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    s = str(v if v is not None else '').strip().lower()
    if s in ('1', 'true', 'yes', 'on'):
        return True
    if s in ('0', 'false', 'no', 'off'):
        return False
    return default


def normalize_prefs(raw: Any = None) -> Dict[str, Any]:
    """dict / JSON 字符串 / None / 坏值 → 合法偏好（未知字段忽略，不抛错）。"""
    d = default_prefs()
    if raw is None:
        return d
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return d
        try:
            raw = json.loads(s)
        except Exception:
            return d
    if not isinstance(raw, dict):
        return d
    if str(raw.get('mode') or '').strip().lower() in USER_MODES:
        d['mode'] = str(raw.get('mode')).strip().lower()
    sc = raw.get('scenes')
    if isinstance(sc, dict):
        for name in SCENES:
            item = sc.get(name)
            if isinstance(item, dict):
                m = str(item.get('mode') or '').strip().lower()
                if m in USER_MODES:
                    d['scenes'][name]['mode'] = m
                if name == SCENE_DISPLAY:
                    d['scenes'][name]['pregen'] = _as_bool(item.get('pregen'), d['scenes'][name]['pregen'])
    for k in ('allow_online_api', 'allow_heavy_in_game', 'game_mode', 'allow_background_upgrade'):
        if k in raw:
            d[k] = _as_bool(raw.get(k), d[k])
    if str(raw.get('subtitle_service_mode') or '').strip().lower() in SUBTITLE_MODES:
        d['subtitle_service_mode'] = str(raw.get('subtitle_service_mode')).strip().lower()
    return d


def legacy_budget_to_mode(budget: Any) -> str:
    """旧设置迁移：bm_lyric_auto_cfg.budget / bm_media_budget 值 → 精度档位。"""
    s = str(budget if budget is not None else '').strip().lower()
    if s in ('eco', 'save', 'fast', 'low', 'power_save', '省电', '省资源'):
        return MODE_FAST
    if s in ('quality', 'high', 'full', '高质量'):
        return MODE_FULL
    if s in ('balanced', 'enhanced', 'medium', '均衡'):
        return MODE_ENHANCED
    if s in ('max', 'ultra', '极致'):
        return MODE_MAX
    return MODE_AUTO  # auto / 空 / 其他


def migrate_legacy_prefs(legacy_cfg: Optional[Dict[str, Any]] = None,
                         legacy_media_budget: Any = None) -> Dict[str, Any]:
    """把旧配置映射为新偏好：只做一次性初值，之后用户新设置优先。

    - 旧 bm_lyric_auto_cfg.budget: eco→fast, balanced→enhanced, quality→full, auto→auto
    - 旧 allow_online：仅当用户旧配置允许在线时才允许 max 档使用在线 API（仍只在 max 档生效）
    - 旧 bm_media_budget=eco：追加全局 cap=fast（这里体现为 allow_background_upgrade=False 且 global fast）
    """
    p = default_prefs()
    cfg = legacy_cfg if isinstance(legacy_cfg, dict) else {}
    b = legacy_budget_to_mode(cfg.get('budget'))
    if b != MODE_AUTO:
        p['mode'] = b
    p['allow_online_api'] = _as_bool(cfg.get('allow_online'), False)
    m = str(legacy_media_budget if legacy_media_budget is not None else '').strip().lower()
    if m == 'eco':
        p['mode'] = MODE_FAST
        p['allow_background_upgrade'] = False
    return p


def resolve_scene(scenario: Any) -> Tuple[str, str, bool]:
    """scenario/入口名 → (scene, subscene, is_game_state)。未知按 daily_listen。"""
    key = str(scenario if scenario is not None else '').strip().lower()
    if key in SCENE_ALIASES:
        return SCENE_ALIASES[key]
    return (SCENE_DAILY, str(key or 'daily'), False)


# ---------------------------------------------------------------------------
# 只读包装生产 lyric_task_router
# ---------------------------------------------------------------------------
_PROD_CANDIDATES = (
    os.environ.get('BM_BILI_MUSIC_DIR') or '',
    r'C:/Users/user/WorkBuddy/2026-11-28-18-17-19/bili_music',
)
_ROUTER = None
_ROUTER_SOURCE = ''
_SIDE_EFFECT_MODULES = ('lyrics', 'long_mix_lyric', 'mashup_lyric')


def _load_router() -> Tuple[Any, str]:
    global _ROUTER, _ROUTER_SOURCE
    if _ROUTER is not None:
        return _ROUTER, _ROUTER_SOURCE
    prev = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        for d in _PROD_CANDIDATES:
            if d and os.path.isfile(os.path.join(d, 'lyric_task_router.py')):
                if d not in sys.path:
                    sys.path.insert(0, d)
                import lyric_task_router as r  # noqa: WPS433 (只读纯函数模块)
                _ROUTER, _ROUTER_SOURCE = r, 'prod'
                return _ROUTER, _ROUTER_SOURCE
    except Exception:
        pass
    finally:
        sys.dont_write_bytecode = prev
    _ROUTER, _ROUTER_SOURCE = None, 'unavailable'
    return None, 'unavailable'


class _MaskSideEffectModules:
    """调用生产 router 期间屏蔽其延迟 import 的有副作用模块（仅本进程内，退出即还原）。"""

    def __init__(self) -> None:
        self._saved: Dict[str, Any] = {}

    def __enter__(self) -> '_MaskSideEffectModules':
        for name in _SIDE_EFFECT_MODULES:
            if name not in sys.modules:
                self._saved[name] = None
                sys.modules[name] = None  # 令 import 抛 ModuleNotFoundError，走 router 轻量兜底
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        for name in list(self._saved.keys()):
            if sys.modules.get(name) is None:
                sys.modules.pop(name, None)
        return False


def _fallback_classify(item: Dict[str, Any], cache: Optional[Dict[str, Any]],
                       signals: Dict[str, Any]) -> Dict[str, Any]:
    """生产 router 不可用时的最小兜底（只覆盖常用分支，仅供离线/测试）。"""
    import re
    title = str(item.get('title') or '').strip()
    dur = float(item.get('duration') or signals.get('duration') or 0)
    forced = str(item.get('force_task_type') or signals.get('task_type') or '').strip()
    if forced:
        return {'task_type': forced, 'route': 'forced', 'reasons': ['forced_by_caller'], 'version': 'fallback'}
    if re.search(r'(纯音乐|伴奏|instrumental|无人声|纯演奏|钢琴演奏|器乐)', title, re.I) \
            and not (isinstance(cache, dict) and len(cache.get('lines') or []) >= 5):
        return {'task_type': 'instrumental', 'route': 'abstain', 'reasons': ['instrumental_like'], 'version': 'fallback'}
    if re.search(r'(mashup|混剪|联动|缝合|remix)', title, re.I) and dur and dur < 900 \
            and not re.search(r'(串烧|合集|歌单|组曲|medley|\d+\s*首)', title, re.I):
        return {'task_type': 'mashup', 'route': 'mashup', 'reasons': ['mashup_detected'], 'version': 'fallback'}
    if re.search(r'(串烧|连唱|合集|歌单|组曲|medley|\d+\s*首)', title, re.I) or dur >= 900:
        return {'task_type': 'long_mix', 'route': 'long_mix', 'reasons': ['long_mix_detected'], 'version': 'fallback'}
    if signals.get('partial') or '片段' in title:
        return {'task_type': 'partial_clip', 'route': 'partial_clip', 'reasons': ['partial_clip_signal'], 'version': 'fallback'}
    health_ok = isinstance(cache, dict) and bool(cache.get('ok', True)) and len(cache.get('lines') or []) >= 5 \
        and not any(cache.get(k) for k in _HARD_CACHE_FLAGS)
    hard = bool(re.search(r'(改词|升\s*\d*\s*key|降\s*\d*\s*key|变速|加速版|慢放|鬼畜|音mads?|拼接)', title, re.I))
    if hard or (isinstance(cache, dict) and any(cache.get(k) for k in _HARD_CACHE_FLAGS)):
        return {'task_type': 'full_align_single', 'route': 'full_align', 'reasons': ['hard_signal'], 'version': 'fallback'}
    if health_ok:
        return {'task_type': 'fast_single', 'route': 'fast', 'reasons': ['healthy_cache'], 'version': 'fallback'}
    med = bool(re.search(r'(翻唱|cover|戏腔|live|现场|演唱会)', title, re.I))
    if med or isinstance(cache, dict):
        return {'task_type': 'enhanced_single', 'route': 'enhanced', 'reasons': ['medium_title'], 'version': 'fallback'}
    return {'task_type': 'fast_single', 'route': 'fast', 'reasons': ['default_fast_single'], 'version': 'fallback'}


def _safe_classify(item: Dict[str, Any], cache: Optional[Dict[str, Any]],
                   signals: Dict[str, Any]) -> Dict[str, Any]:
    router, src = _load_router()
    if router is None:
        return _fallback_classify(item, cache, signals)
    try:
        with _MaskSideEffectModules():
            res = router.classify_task(item, cache=cache, signals=signals)
        if isinstance(res, dict) and res.get('task_type'):
            res = dict(res)
            res['_router_source'] = src
            return res
    except Exception:
        pass
    return _fallback_classify(item, cache, signals)


# ---------------------------------------------------------------------------
# 简单路径资格判定
# ---------------------------------------------------------------------------
def _to_float(v: Any, default: Optional[float] = None) -> Optional[float]:
    if v is None:
        return default
    try:
        return float(v)
    except Exception:
        return default


def fast_eligible(item: Optional[Dict[str, Any]], cache: Optional[Dict[str, Any]],
                  signals: Optional[Dict[str, Any]], task_type: str,
                  config: Optional[Dict[str, Any]] = None) -> Tuple[bool, List[str]]:
    """fast 简单路径资格：返回 (ok, reasons)。ok=False 时 reasons 为拒绝/升级原因。"""
    c = dict(FAST_THRESHOLDS)
    c.update(config or {})
    sig = signals if isinstance(signals, dict) else {}
    it = item if isinstance(item, dict) else {}
    if task_type != 'fast_single':
        return False, ['task_not_fast_single:' + str(task_type)]

    risk: List[str] = []
    # 1) 旧结果/信号风险（任一出现即不满足“无改版/一致”条件）
    vr = _to_float(sig.get('verify_ratio'))
    if vr is not None and vr < c['verify_ratio_min']:
        risk.append('verify_ratio_low')
    st_raw = sig.get('old_status')
    if not st_raw and isinstance(cache, dict):
        st_raw = cache.get('old_status')
    st = str(st_raw or '')
    if st in ('wrong_version', 'abstain', 'escape'):
        risk.append('old_status_' + st)
    for k in ('old_truncated_40', 'repeat_detected', 'order_anomaly', 'asr_candidate_conflict',
              'asr_timeline_conflict', 'timeline_suspect', 'content_suspect', 'needs_confirm'):
        if sig.get(k) or (isinstance(cache, dict) and cache.get(k)):
            risk.append(k)
    for k in ('old_missing', 'old_extra'):
        v = _to_float(sig.get(k))
        if v is not None and v > c['max_missing_or_extra']:
            risk.append(k + '_high')
    ac = _to_float(sig.get('anchor_capture'))
    if ac is not None and ac < c['anchor_capture_min']:
        risk.append('anchor_capture_low')
    ts = _to_float(sig.get('top1_mean_sim'))
    if ts is not None and ts < c['top1_mean_sim_min']:
        risk.append('top1_mean_sim_low')
    cm = _to_float(sig.get('cand_margin'))
    if cm is not None and cm < c['cand_margin_min']:
        risk.append('candidate_margin_close')
    oc = _to_float(sig.get('order_consistency'))
    if oc is not None and oc < c['order_consistency_min']:
        risk.append('order_consistency_low')
    dur = _to_float(it.get('duration') if it.get('duration') not in (None, '') else sig.get('duration'), 0.0) or 0.0
    if dur >= c['max_duration_sec']:
        risk.append('long_duration')
    asr_n = _to_float(sig.get('asr_n'))
    if asr_n is not None and asr_n >= c['max_asr_segs']:
        risk.append('long_asr')
    if risk:
        return False, risk

    # 2) 健康缓存 → 直接复用
    if isinstance(cache, dict):
        lines = cache.get('lines') or []
        n = len(lines) if isinstance(lines, list) else 0
        healthy = bool(cache.get('ok', True)) and n >= 5 \
            and not any(cache.get(k) for k in _HARD_CACHE_FLAGS) \
            and str(cache.get('q_gate') or '') != 'reject'
        if healthy:
            return True, ['healthy_cache']
    # 3) 无缓存但无任何风险信号：标准单曲，走候选+ASR 直接对轴（运行期锚点守卫失败再升级）
    return True, ['no_risk_signal_anchor_path']


# ---------------------------------------------------------------------------
# 缓存分析
# ---------------------------------------------------------------------------
def analyze_cache(cache: Optional[Dict[str, Any]], required_mode: str,
                  distrust: bool = False) -> Dict[str, Any]:
    """判断现有缓存能否直接服务目标档位。

    返回 dict: has/healthy/p0/bad_flags/tier/q_gate/serve/serve_mode/reason/need_compute/distrusted
    tier: 'fast'|'enhanced'|'full'|'max'|'legacy'|''；legacy 视为 enhanced 等价（旧流程产物）。
    distrust=True：本次信号（锚点/候选分差等）与缓存冲突，除 P0 外不再直接复用。
    """
    out: Dict[str, Any] = {
        'has': False, 'healthy': False, 'p0': False, 'bad_flags': [], 'tier': '',
        'q_gate': '', 'serve': False, 'serve_mode': '', 'reason': '', 'need_compute': True,
        'never_downgrade': True, 'write_policy': 'verified_only', 'distrusted': bool(distrust),
    }
    if not isinstance(cache, dict):
        out['reason'] = 'no_cache'
        return out
    out['has'] = True
    lines = cache.get('lines') or []
    n = len(lines) if isinstance(lines, list) else 0
    bad = [k for k in _HARD_CACHE_FLAGS if cache.get(k)]
    p0 = bool(any(cache.get(k) for k in _P0_FLAGS))
    q_gate = str(cache.get('q_gate') or '')
    q_mode = str(cache.get('q_mode') or '')
    out.update({'bad_flags': bad, 'p0': p0, 'q_gate': q_gate})
    healthy = bool(cache.get('ok', True)) and n >= 5 and not bad and q_gate not in ('reject', 'review')
    out['healthy'] = healthy
    if not healthy:
        out['reason'] = ('cache_gate_' + q_gate) if q_gate in ('reject', 'review') else 'cache_unhealthy_or_rejected'
        return out
    if p0:
        out.update({'serve': True, 'serve_mode': MODE_FAST, 'tier': q_mode if q_mode in CONCRETE_MODES else 'p0',
                    'reason': 'p0_protected_cache', 'need_compute': False})
        return out
    if distrust:
        out.update({'serve': False, 'need_compute': True, 'reason': 'cache_distrusted_by_evidence_signals'})
        return out
    if q_mode in CONCRETE_MODES:
        out['tier'] = q_mode
        tier_rank = MODE_RANK[q_mode]
    else:
        out['tier'] = 'legacy'  # 旧流程缓存（无档位标记）≈ enhanced 等价
        tier_rank = MODE_RANK[MODE_ENHANCED]
    req_rank = MODE_RANK[required_mode]
    if tier_rank >= req_rank:
        if q_mode in CONCRETE_MODES:
            serve_mode = q_mode
            why = 'cache_tier_equal' if tier_rank == req_rank else 'higher_tier_cache_reuse'
        else:
            serve_mode = required_mode  # 旧流程缓存（无档位标记）：对 fast/enhanced 都够用
            why = 'legacy_cache_ok'
        out.update({'serve': True, 'serve_mode': serve_mode, 'reason': why, 'need_compute': False})
    else:
        out.update({'serve': False, 'need_compute': True,
                    'reason': 'cache_tier_lower_%s_than_%s' % (out['tier'], required_mode)})
    return out


# ---------------------------------------------------------------------------
# 资源配置
# ---------------------------------------------------------------------------
def normalize_env(env: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    e = env if isinstance(env, dict) else {}
    cpu_only = _as_bool(e.get('cpu_only'), False)
    low_spec = _as_bool(e.get('low_spec'), False) or cpu_only
    gpu_free = _as_bool(e.get('gpu_free'), False) and not cpu_only
    return {
        'gpu_free': gpu_free,
        'cpu_only': cpu_only,
        'low_spec': low_spec,
        'gaming': _as_bool(e.get('gaming'), False),
        'idle': _as_bool(e.get('idle'), True),
        'online_api_ready': _as_bool(e.get('online_api_ready'), False),  # 已配官方 key 且网络可用
        'has_4b': _as_bool(e.get('has_4b'), True),
        'has_9b': _as_bool(e.get('has_9b'), False),
        'has_9b_model': _as_bool(e.get('has_9b_model'), _as_bool(e.get('has_9b'), False)),
        'allow_9b': _as_bool(e.get('allow_9b'), False),
        'has_small': _as_bool(e.get('has_small'), True),
        'has_tiny': _as_bool(e.get('has_tiny'), True),
        'visible': _as_bool(e.get('visible'), True),  # 播放器/舞台是否可见；最小化/托盘/纯后台=False
    }


def _apply_resource_policy(requested: str, scene: str, prefs: Dict[str, Any],
                           env: Dict[str, Any], explicit: bool,
                           bg_target: Optional[str]) -> Dict[str, Any]:
    """按游戏/纯CPU/GPU占用/空闲 对目标档位钳制，返回 target/deferred/action_hint/bg/reasons。"""
    target = requested
    deferred: Optional[str] = None
    bg = bg_target
    reasons: List[str] = []
    gaming = env['gaming']
    gpu = env['gpu_free']
    cpu = env['cpu_only'] or env['low_spec']
    idle = env['idle']

    if gaming:
        bg = None
        reasons.append('gaming_state')
        if target in (MODE_FULL, MODE_MAX):
            if prefs['allow_heavy_in_game'] and gpu and idle:
                deferred = requested
                target = MODE_ENHANCED
                reasons.append('gaming_optin_limited_enhanced')
            else:
                deferred = requested
                target = MODE_FAST
                reasons.append('gaming_cap_fast')
                reasons.append('heavy_deferred_until_game_exit')
        elif target == MODE_ENHANCED:
            if not (prefs['allow_heavy_in_game'] and gpu and idle):
                deferred = requested
                target = MODE_FAST
                reasons.append('gaming_cap_fast')
                reasons.append('small_llm_deferred_until_game_exit')

    if cpu:
        bg = None
        if target in (MODE_FULL, MODE_MAX):
            deferred = requested
            target = MODE_ENHANCED
            reasons.append('cpu_or_low_spec_cap_enhanced')
            reasons.append('full_deferred_need_gpu')
            if explicit:
                reasons.append('explicit_heavy_downgraded_on_cpu')
        elif target == MODE_ENHANCED and not idle:
            deferred = requested
            target = MODE_FAST
            reasons.append('cpu_busy_defer_enhanced')
    return {'target': target, 'deferred': deferred, 'bg': bg, 'reasons': reasons, 'explicit': explicit}


# ---------------------------------------------------------------------------
# 模型/流程计划
# ---------------------------------------------------------------------------
def build_model_plan(mode: str, task_type: str, prefs: Dict[str, Any], env: Dict[str, Any],
                     n_asr: int = 0, config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    cfg = config if isinstance(config, dict) else {}
    pre = 'segment_first' if task_type in ('long_mix', 'mashup') else ''
    if mode == MODE_NONE:
        return {'primary': 'none', 'fallback': 'none', 'workflow': 'none', 'llm': False,
                'online': False, 'gpu_required': False, 'seg_size': 0, 'retries': 0,
                'clean': False, 'multi_candidate': False, 'preprocess': pre, 'strong_model_available': False}
    if mode == MODE_FAST:
        return {'primary': 'none', 'fallback': 'rule_cache', 'workflow': 'candidate_pick+asr_anchor_align_v1',
                'llm': False, 'online': False, 'gpu_required': False, 'seg_size': 0, 'retries': 0,
                'clean': False, 'multi_candidate': False, 'preprocess': pre, 'strong_model_available': False,
                'note': '候选筛选 + ASR 直接对轴/锚点守卫；不做 LLM 语义对齐'}
    if mode == MODE_ENHANCED:
        if env['gpu_free']:
            primary, wf = 'local_1.7b_or_2b', 'optimized_workflow_v44'
        else:
            primary, wf = 'local_1b', 'optimized_workflow_v44'
        return {'primary': primary, 'fallback': ('local_0.35b' if env['has_tiny'] else 'rule_fast'),
                'workflow': wf, 'llm': True, 'online': False, 'gpu_required': False, 'seg_size': 0,
                'retries': 1, 'clean': False, 'multi_candidate': False, 'preprocess': pre,
                'strong_model_available': True,
                'note': '候选召回/版本守卫 + 旧增强流程/小模型；失败再升级'}
    if mode == MODE_FULL:
        seg = int(cfg.get('full_seg_size', 18))
        if task_type in ('long_mix', 'mashup'):
            seg = int(cfg.get('longmix_seg_size', 30))
        up9 = bool(env['has_9b_model'] and env['allow_9b'])
        return {'primary': 'local_4b', 'optional_upgrade': ('local_9b' if up9 else None),
                'fallback': 'enhanced_old_flow', 'workflow': 'asr_full_align_v2', 'llm': True,
                'online': False, 'gpu_required': True, 'seg_size': seg, 'retries': 1,
                'clean': 'on_demand', 'multi_candidate': False, 'preprocess': pre,
                'strong_model_available': True,
                'windows': (max(1, int(math.ceil(float(n_asr) / seg))) if n_asr else None),
                'note': '4B 本地主力；分窗+重试1+读音证据质量门；9B 可选；≤2B 不整首对齐'}
    # MODE_MAX
    online_ok = bool(prefs['allow_online_api'] and env['online_api_ready'])
    has9 = bool(env['has_9b_model'])
    if online_ok:
        primary, fallback, online, capped, cap_reason = 'online_api_official', ('local_9b' if has9 else 'local_4b'), True, False, ''
        seg = int(cfg.get('max_seg_size', 28))
    elif has9:
        primary, fallback, online, capped, cap_reason = 'local_9b', 'local_4b', False, False, ''
        seg = int(cfg.get('max_seg_size', 28))
    else:
        primary, fallback, online, capped, cap_reason = 'local_4b', 'enhanced_old_flow', False, True, 'no_9b_and_online_not_allowed'
        seg = int(cfg.get('full_seg_size', 18))
    return {'primary': primary, 'fallback': fallback, 'workflow': 'asr_full_align_v2+max_verify',
            'llm': True, 'online': online, 'gpu_required': (not online), 'seg_size': seg, 'retries': 2,
            'clean': True, 'multi_candidate': True, 'preprocess': pre,
            'strong_model_available': (not capped), 'capped_to_local_4b': capped, 'cap_reason': cap_reason,
            'windows': (max(1, int(math.ceil(float(n_asr) / seg))) if n_asr else None),
            'note': '最强模型(在线API/9B)+多轮修复+clean+多候选复核；无强模型时上限为4B多轮'}


# ---------------------------------------------------------------------------
# 成本估算
# ---------------------------------------------------------------------------
def estimate_cost(mode: str, task_type: str = 'full_align_single', n_asr: int = 40,
                  model_plan: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按实测资料取整的粗略估算（tokens / 秒），用于策略对比与 UI 提示，不是承诺值。"""
    if mode == MODE_NONE:
        return {'tokens_in': 0, 'tokens_out': 0, 'wall_s_gpu': 0.0, 'wall_s_cpu': 0.0,
                'cost_class': 'L0', 'pending_real_api': False, 'note': '不调用模型'}
    if mode == MODE_FAST:
        return {'tokens_in': 0, 'tokens_out': 0, 'wall_s_gpu': 0.3, 'wall_s_cpu': 0.5,
                'cost_class': 'L0', 'pending_real_api': False,
                'note': '0 token；健康缓存命中≈即时，未命中走 ASR 直接对轴(待实测计时)'}
    if mode == MODE_ENHANCED:
        e = _EST['enhanced']
        return {'tokens_in': e['tokens_in'], 'tokens_out': e['tokens_out'],
                'wall_s_gpu': e['gpu_s'], 'wall_s_cpu': e['cpu_s'], 'cost_class': 'L1',
                'pending_real_api': False, 'note': '1 次小模型选词/守卫'}
    plan = model_plan or {}
    seg = int(plan.get('seg_size') or 18) or 18
    n = max(1, int(n_asr or 40))
    wins = max(1, int(math.ceil(float(n) / seg)))
    fw = _EST['full_win']
    if mode == MODE_FULL:
        return {'tokens_in': int(fw['tokens_in'] * wins), 'tokens_out': int(fw['tokens_out'] * wins),
                'wall_s_gpu': round(fw['gpu_s_4b'] * wins + fw['start_s'], 1),
                'wall_s_cpu': None, 'cost_class': 'L2', 'pending_real_api': False,
                'windows': wins, 'note': '4B 分窗对齐估算；CPU 不推荐跑 full（待验证）'}
    if mode == MODE_MAX:
        f = _EST['max_factor']
        ow = _EST['online_win']
        if plan.get('online'):
            return {'tokens_in': int(ow['tokens_in'] * wins * f), 'tokens_out': int(ow['tokens_out'] * wins * f),
                    'wall_s_gpu': round(ow['gpu_s'] * wins * f, 1), 'wall_s_cpu': None,
                    'cost_class': 'L3', 'pending_real_api': True, 'windows': wins,
                    'note': '官方在线 API 多轮估算（真实 token/延迟待验证）'}
        per = fw['gpu_s_9b'] if str(plan.get('primary')) == 'local_9b' else fw['gpu_s_4b']
        return {'tokens_in': int(fw['tokens_in'] * wins * f), 'tokens_out': int(fw['tokens_out'] * wins * f),
                'wall_s_gpu': round(per * wins * f + fw['start_s'], 1), 'wall_s_cpu': None,
                'cost_class': 'L3', 'pending_real_api': False, 'windows': wins,
                'note': '本地 9B/4B 多轮修复估算；在线不可用时上限为 4B 多轮'}
    return {'tokens_in': 0, 'tokens_out': 0, 'wall_s_gpu': 0.0, 'wall_s_cpu': 0.0,
            'cost_class': 'L0', 'pending_real_api': False}


# ---------------------------------------------------------------------------
# 核心决策
# ---------------------------------------------------------------------------
def _ui_hint(res: Dict[str, Any]) -> str:
    mode = res.get('mode')
    act = res.get('action')
    mp = res.get('model_plan') or {}
    if mode == MODE_NONE:
        return '无需配词：' + str(res.get('route'))
    if act == 'serve_cache':
        return '直接复用缓存（%s 档，0 计算）' % str(res.get('cache', {}).get('tier') or mode)
    if act == 'pregen':
        return '后台预生成（%s，%s）' % (MODE_LABELS.get(mode, mode), str(mp.get('primary')))
    if res.get('deferred_mode'):
        return '当前先走%s，%s 档等条件满足后执行' % (MODE_LABELS.get(mode, mode), MODE_LABELS.get(res['deferred_mode'], res['deferred_mode']))
    return '%s（%s）' % (MODE_LABELS.get(mode, mode), str(mp.get('primary') or mp.get('workflow') or ''))


def choose_quality_mode(item: Optional[Dict[str, Any]] = None,
                        cache: Optional[Dict[str, Any]] = None,
                        signals: Optional[Dict[str, Any]] = None,
                        scenario: Any = SCENE_DAILY,
                        user_pref: Any = None,
                        env: Optional[Dict[str, Any]] = None,
                        config: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """核心：选择精度档位/动作/模型计划/缓存策略（纯函数，无副作用）。

    item/cache/signals 同生产 `lyric_task_router.classify_task`；
    scenario: daily_listen/karaoke/display 及其别名（screensaver/wallpaper/bigscreen_mv/...），
              'game' 表示当前处于游戏模式；
    user_pref: 偏好 dict 或 JSON 字符串（见 default_prefs）；
    env: {'gpu_free','cpu_only','low_spec','gaming','idle','online_api_ready','has_4b','has_9b_model','allow_9b',...}
    """
    cfg = dict(config or {}) if isinstance(config, dict) else {}
    prefs = normalize_prefs(user_pref)
    scene, subscene, gaming_scn = resolve_scene(scenario)
    envn = normalize_env(env)
    if gaming_scn:
        envn['gaming'] = True
    it = dict(item or {}) if isinstance(item, dict) else {}
    sig = dict(signals or {}) if isinstance(signals, dict) else {}
    router_res = _safe_classify(it, cache, sig)
    task = str(router_res.get('task_type') or 'fast_single')
    route = str(router_res.get('route') or 'fast')
    reasons: List[str] = ['scene=%s' % scene]

    base: Dict[str, Any] = {
        'version': POLICY_VERSION,
        'scene': scene,
        'subscene': subscene,
        'scenario_input': str(scenario),
        'task_type': task,
        'route': route,
        'router_source': router_res.get('_router_source') or _ROUTER_SOURCE or 'unknown',
        'router_reasons': list(router_res.get('reasons') or []),
        'prefs_mode': {'global': prefs['mode'], 'scene': prefs['scenes'][scene]['mode']},
        'changed_behavior': False,
        'subtitle_service_mode': prefs.get('subtitle_service_mode', SUBTITLE_VISIBLE_ONLY),
    }

    # 0a) 字幕服务总开关：off / visible_only 且不可见（最小化/托盘/纯后台）→ 完全不做歌词任务
    _sub_mode = str(prefs.get('subtitle_service_mode') or SUBTITLE_VISIBLE_ONLY).lower()
    _sub_off = (_sub_mode == SUBTITLE_OFF) or (_sub_mode == SUBTITLE_VISIBLE_ONLY and not envn.get('visible', True))
    if _sub_off:
        base.update({
            'mode': MODE_NONE, 'mode_label': '字幕服务关闭', 'requested_mode': MODE_NONE,
            'target_mode': MODE_NONE, 'action': 'subtitle_off', 'compute': False,
            'cache': {'reuse': False, 'tier': '', 'write_policy': 'never', 'never_downgrade': True},
            'model_plan': build_model_plan(MODE_NONE, task, prefs, envn),
            'background_upgrade': None, 'deferred_mode': None, 'fallback_now': None,
            'reasons': reasons + ['subtitle_service_%s' % ('off' if _sub_mode == SUBTITLE_OFF else 'hidden_background')],
            'validation': [], 'cost': {'tokens_in': 0, 'tokens_out': 0, 'wall_s_gpu': 0, 'wall_s_cpu': 0, 'cost_class': 'L0'},
            'ui_hint': '字幕/歌词服务已关闭（不生成、不预取、不显示）',
        })
        return base

    # 0) 不配词 / 身份不明：不进入档位计算
    if task == 'instrumental':
        base.update({
            'mode': MODE_NONE, 'mode_label': '无需配词', 'requested_mode': MODE_NONE,
            'target_mode': MODE_NONE, 'action': 'abstain', 'compute': False,
            'cache': {'reuse': False, 'tier': '', 'write_policy': 'never', 'never_downgrade': True},
            'model_plan': build_model_plan(MODE_NONE, task, prefs, envn),
            'background_upgrade': None, 'deferred_mode': None, 'fallback_now': None,
            'reasons': reasons + ['instrumental_abstain'],
            'validation': ['instrumental_zero_line_guard'],
            'cost': estimate_cost(MODE_NONE, task), 'ui_hint': '无需配词（纯音乐/伴奏，安全弃答）',
        })
        return base
    if task == 'unknown_identity':
        base.update({
            'mode': MODE_NONE, 'mode_label': '先识别', 'requested_mode': MODE_NONE,
            'target_mode': MODE_NONE, 'action': 'recall_first', 'compute': False,
            'cache': {'reuse': False, 'tier': '', 'write_policy': 'recall_pending_only', 'never_downgrade': True},
            'model_plan': build_model_plan(MODE_NONE, task, prefs, envn),
            'background_upgrade': None, 'deferred_mode': None, 'fallback_now': None,
            'reasons': reasons + ['identity_unknown_recall_first_no_guess'],
            'validation': ['identity_confidence', 'no_guess_guard'],
            'cost': estimate_cost(MODE_NONE, task), 'ui_hint': '身份不明：先候选召回/识曲，未确认不写缓存',
        })
        return base

    # 1) 请求档位：场景覆盖 > 全局 > 场景 auto 策略
    sc_pref = prefs['scenes'][scene]['mode']
    gl_pref = prefs['mode']
    explicit = True
    if sc_pref != MODE_AUTO:
        requested = sc_pref
        req_src = 'scene_pref'
    elif gl_pref != MODE_AUTO:
        requested = gl_pref
        req_src = 'global_pref'
    else:
        requested = AUTO_BASE_MODE[scene].get(task, MODE_ENHANCED)
        req_src = 'auto_scene_policy'
        explicit = False
    reasons.append('requested=%s(%s)' % (requested, req_src))
    base['requested_mode'] = requested
    base['request_source'] = req_src

    # 2) auto 场景：fast 基础档先过“简单路径资格”；日常 enhanced 记录后台升级目标
    bg_target: Optional[str] = None
    distrust_cache = False
    if req_src == 'auto_scene_policy':
        if requested == MODE_FAST:
            ok, freasons = fast_eligible(it, cache, sig, task, cfg)
            if ok:
                reasons.extend('fast_ok:' + r for r in freasons)
            else:
                requested = MODE_ENHANCED
                distrust_cache = True  # 新证据与缓存/候选冲突：不得直接复用旧缓存
                reasons.append('fast_guard_rejected:' + ','.join(freasons))
                reasons.append('auto_escalate_enhanced')
                base['requested_mode'] = requested
        if scene == SCENE_DAILY and requested == MODE_ENHANCED:
            bg_target = AUTO_BG_UPGRADE[SCENE_DAILY].get(task)
            if bg_target and not prefs['allow_background_upgrade']:
                bg_target = None

    # 3) 资源/游戏钳制
    rp = _apply_resource_policy(requested, scene, prefs, envn, explicit, bg_target)
    target = rp['target']
    deferred = rp['deferred']
    bg = rp['bg']
    reasons.extend(rp['reasons'])
    base['target_mode'] = target
    base['deferred_mode'] = deferred

    # 4) 缓存能否直接服务目标档位
    cinfo = analyze_cache(cache, target, distrust=distrust_cache)
    base['cache'] = cinfo
    background_upgrade = None
    if cinfo['serve']:
        mode = str(cinfo['serve_mode'])
        if cinfo['tier'] == 'p0' or cinfo.get('p0'):
            mode = MODE_FAST
        # 展示/日常：本次直接复用，但仍可后台把更高档预热出来（只升不降）
        if bg and not deferred and envn['gpu_free'] and envn['idle'] and not envn['gaming'] \
                and MODE_RANK.get(mode, 0) < MODE_RANK.get(bg, 0):
            background_upgrade = {'to': bg, 'when': 'idle_background', 'reason': 'bg_upgrade_after_cache_serve'}
        base.update({
            'mode': mode,
            'mode_label': MODE_LABELS.get(mode, mode),
            'action': 'serve_cache',
            'compute': False,
            'background_upgrade': background_upgrade,
            'fallback_now': None,
            'reasons': reasons + ['serve_cache:' + cinfo['reason']],
            'model_plan': build_model_plan(mode, task, prefs, envn, int(_to_float(sig.get('asr_n'), 0) or 0), cfg),
            'validation': ([] if mode == MODE_FAST else (
                ['cache_health', 'actual_ktv_score'] if mode == MODE_ENHANCED else
                ['actual_ktv_score', 'asr_evidence', 'anti_mechanical_order', 'timeline_p90'])),
            'cost': {'tokens_in': 0, 'tokens_out': 0, 'wall_s_gpu': 0.05, 'wall_s_cpu': 0.05,
                     'cost_class': 'L0', 'pending_real_api': False, 'saved_by_cache': True,
                     'saved_tokens_vs_compute': estimate_cost(target, task, int(_to_float(sig.get('asr_n'), 40) or 40)).get('tokens_in', 0)},
        })
        base['ui_hint'] = _ui_hint(base)
        return base

    # 5) 需要计算：模型计划 / 动作 / 失败回退 / 后台升级
    n_asr = int(_to_float(sig.get('asr_n'), 0) or 0)
    plan = build_model_plan(target, task, prefs, envn, n_asr, cfg)
    needs_gpu = bool(plan.get('gpu_required'))
    action = 'run'
    defer_reason = ''
    # 资源不足（无空闲 GPU 槽 / 非空闲 CPU）→ 重档延后，先保留快路/旧缓存
    if not (envn['gpu_free'] or not needs_gpu):
        action = 'defer'
        defer_reason = 'gpu_slot_busy' if not envn['cpu_only'] else 'no_gpu'
    if action == 'run' and not envn['idle'] and \
            (needs_gpu or (target == MODE_ENHANCED and (envn['cpu_only'] or envn['low_spec']))):
        if not cinfo.get('healthy'):
            action = 'defer'
            defer_reason = 'system_busy'
    if scene == SCENE_DISPLAY and action == 'run':
        pregen_on = bool(prefs['scenes'][SCENE_DISPLAY].get('pregen', True))
        action = 'pregen' if pregen_on else 'run'
        if action == 'pregen':
            reasons.append('display_pregen_nonblocking')

    # 日常后台升级（本次不阻塞当前档位）
    if bg and not deferred and not envn['gaming'] and envn['gpu_free'] and envn['idle'] \
            and MODE_RANK.get(target, 0) < MODE_RANK.get(bg, 0) and action != 'defer':
        background_upgrade = {'to': bg, 'when': 'idle_background', 'reason': 'daily_auto_upgrade_to_full'}

    healthy_lower = bool(cinfo.get('healthy')) and not cinfo.get('serve') and not cinfo.get('distrusted')
    if action == 'defer':
        fallback_now = 'serve_cache' if (cinfo.get('healthy') and not cinfo.get('distrusted')) else 'fast_anchor'
    elif deferred:
        # 本次已降档立即执行；只有存在更低档健康缓存/重档被推迟时才需要提示兜底
        fallback_now = 'serve_cache' if healthy_lower else None
    elif healthy_lower:
        fallback_now = 'serve_cache_lower'
    else:
        fallback_now = None

    validation = {
        MODE_FAST: ['cache_health', 'basic_coverage', 'timeline_sanity', 'anchor_consistency'],
        MODE_ENHANCED: ['cache_health', 'candidate_guard', 'actual_ktv_score'],
        MODE_FULL: ['actual_ktv_score', 'asr_evidence', 'anti_mechanical_order', 'timeline_p90'],
        MODE_MAX: ['actual_ktv_score', 'asr_evidence', 'anti_mechanical_order', 'timeline_p90',
                   'multi_round_consistency', 'no_guess_guard'],
    }.get(target, [])

    cost = estimate_cost(target, task, n_asr or 40, plan)
    base.update({
        'mode': target,
        'mode_label': MODE_LABELS.get(target, target),
        'action': action,
        'compute': True,
        'defer_reason': defer_reason,
        'background_upgrade': background_upgrade,
        'fallback_now': fallback_now,
        'model_plan': plan,
        'reasons': reasons + (['cache:' + cinfo['reason']] if cinfo.get('reason') else []),
        'validation': list(validation),
        'cost': cost,
    })
    if target == MODE_MAX and plan.get('capped_to_local_4b'):
        base['reasons'].append('max_capped_local_4b:' + str(plan.get('cap_reason') or ''))
    base['ui_hint'] = _ui_hint(base)
    return base


# ---------------------------------------------------------------------------
# 场景切换时任务的继承/升级/取消
# ---------------------------------------------------------------------------
def inherit_or_cancel(task: Optional[Dict[str, Any]], new_scenario: Any,
                      user_pref: Any = None, env: Optional[Dict[str, Any]] = None,
                      key_in_new_queue: bool = True) -> Dict[str, Any]:
    """场景切换时对一个已有任务（key/scene/mode/status/task_type）的处理建议。

    task: {'key','scene','mode','status':'queued'|'running'|'done','task_type'}
    返回 {'action': 'keep_cache'|'continue'|'upgrade'|'demote_background'|'cancel'|'keep_background', 'reason':...}
    """
    t = task if isinstance(task, dict) else {}
    prefs = normalize_prefs(user_pref)
    scene, subscene, gaming_scn = resolve_scene(new_scenario)
    envn = normalize_env(env)
    if gaming_scn:
        envn['gaming'] = True
    status = str(t.get('status') or 'queued')
    mode = str(t.get('mode') or MODE_FAST)
    task_type = str(t.get('task_type') or 'fast_single')
    old_scene = str(t.get('scene') or SCENE_DAILY)

    if status == 'done':
        return {'action': 'keep_cache', 'reason': 'completed_result_reused_across_scenes'}

    # 进入游戏模式：重档取消（保留已接受缓存/快路），小模型仅在显式允许且 GPU 空闲时可继续
    if envn['gaming']:
        if MODE_RANK.get(mode, 0) >= MODE_RANK[MODE_FULL]:
            return {'action': 'cancel', 'reason': 'gaming_cancel_heavy_task'}
        if mode == MODE_ENHANCED and not (prefs['allow_heavy_in_game'] and envn['gpu_free'] and envn['idle']):
            return {'action': 'cancel', 'reason': 'gaming_cancel_small_llm'}
        return {'action': 'continue', 'reason': 'gaming_light_task_allowed'}

    if not key_in_new_queue:
        if scene == SCENE_DISPLAY and prefs['scenes'][SCENE_DISPLAY].get('pregen', True):
            return {'action': 'keep_background', 'reason': 'display_pregen_keeps_precompute'}
        return {'action': 'cancel', 'reason': 'key_not_in_new_queue'}

    # 同一 key 留在新队列：比较新旧场景所需档位
    required = AUTO_BASE_MODE[scene].get(task_type, MODE_ENHANCED)
    cur_pref = prefs['scenes'][scene]['mode']
    if cur_pref == MODE_AUTO and prefs['mode'] != MODE_AUTO:
        cur_pref = prefs['mode']
    if cur_pref != MODE_AUTO:
        required = cur_pref
    rank_req = MODE_RANK.get(required, 2)
    rank_cur = MODE_RANK.get(mode, 1)
    if SCENE_RANK.get(scene, 0) >= SCENE_RANK.get(old_scene, 0) and rank_cur < rank_req:
        return {'action': 'upgrade', 'reason': 'new_scene_needs_higher_mode:%s->%s' % (mode, required)}
    if SCENE_RANK.get(scene, 0) < SCENE_RANK.get(old_scene, 0) and MODE_RANK.get(mode, 0) >= MODE_RANK[MODE_FULL]:
        if status == 'running':
            return {'action': 'continue', 'reason': 'finish_higher_tier_then_reuse_cache'}
        return {'action': 'continue', 'reason': 'higher_tier_result_reused_by_lower_scene'}
    return {'action': 'continue', 'reason': 'same_or_compatible_mode'}


# ---------------------------------------------------------------------------
# 解释 / 自检辅助
# ---------------------------------------------------------------------------
def explain_decision(res: Dict[str, Any]) -> str:
    if not isinstance(res, dict):
        return ''
    mp = res.get('model_plan') or {}
    return 'scene=%s task=%s mode=%s(target=%s) action=%s primary=%s defer=%s cost=%s reasons=%s' % (
        res.get('scene'), res.get('task_type'), res.get('mode'), res.get('target_mode'),
        res.get('action'), mp.get('primary'), res.get('deferred_mode') or '-',
        (res.get('cost') or {}).get('cost_class'), ','.join(res.get('reasons') or []))


def scene_default_table() -> Dict[str, Dict[str, str]]:
    """给报告/UI 的 场景×任务 默认档位表。"""
    return copy.deepcopy(AUTO_BASE_MODE)


# ---------------------------------------------------------------------------
# 偏好持久化（复用 ui_prefs.json 的 bm_lyric_quality_v1 键；不破坏旧配置）
# ---------------------------------------------------------------------------
PREFS_ENV_FILE = 'BM_LYRIC_QUALITY_PREFS_FILE'   # 可选：覆盖存储文件（便携/测试用；未设时走 portable_pack）
LEGACY_AUTO_CFG_KEY = 'bm_lyric_auto_cfg'
LEGACY_MEDIA_BUDGET_KEY = 'bm_media_budget'
_PREF_FIELDS = ('mode', 'scenes', 'allow_online_api', 'allow_heavy_in_game', 'game_mode',
                'allow_background_upgrade', 'subtitle_service_mode')


def _prefs_json_dumps(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(',', ':'))


def _prefs_json_loads(v: Any) -> Any:
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        try:
            return json.loads(s)
        except Exception:
            return None
    return v


def _prefs_override_path() -> str:
    return str(os.environ.get(PREFS_ENV_FILE) or '').strip()


def _read_prefs_file(path: str) -> Dict[str, Any]:
    """读 ui_prefs 风格 JSON（键 -> 值）；缺失/损坏返回 {}。只读，不创建文件。"""
    try:
        with open(path, 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _write_prefs_file(path: str, patch: Dict[str, Any]) -> None:
    """合并写入 ui_prefs 风格 JSON（保留其他键；UTF-8；同目录临时文件 + os.replace 原子替换）。"""
    cur = dict(_read_prefs_file(path))
    cur.update(patch)
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(cur, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)


def _load_prefs_map() -> Dict[str, Any]:
    """当前生效的偏好键值表（只读）：env 覆盖文件 > portable_pack ui_prefs > 空。"""
    p = _prefs_override_path()
    if p:
        return _read_prefs_file(p)
    try:
        import portable_pack  # type: ignore
        m = portable_pack.load_ui_prefs()
        if isinstance(m, dict):
            return m
    except Exception:
        pass
    return {}


def _extract_prefs(mapping: Any) -> Tuple[Dict[str, Any], str, bool]:
    """ui_prefs 映射 / 偏好 dict / 旧配置 dict → (prefs, source, migrated)。永不抛错。"""
    d = mapping if isinstance(mapping, dict) else {}
    if PREF_KEY in d and d.get(PREF_KEY) is not None:
        raw = _prefs_json_loads(d.get(PREF_KEY))
        if isinstance(raw, dict):
            return normalize_prefs(raw), 'pref_key', False
    if 'prefs' in d and d.get('prefs') is not None:
        raw = _prefs_json_loads(d.get('prefs'))
        if isinstance(raw, dict):
            return normalize_prefs(raw), 'prefs_field', False
    if any(k in d for k in _PREF_FIELDS):
        return normalize_prefs(d), 'raw_prefs', False
    # 旧配置迁移（只读视图，不落盘）：bm_lyric_auto_cfg / bm_media_budget 或裸 legacy cfg
    legacy_cfg = None
    legacy_media = None
    if LEGACY_AUTO_CFG_KEY in d:
        legacy_cfg = _prefs_json_loads(d.get(LEGACY_AUTO_CFG_KEY))
        legacy_media = d.get(LEGACY_MEDIA_BUDGET_KEY)
    elif any(k in d for k in ('budget', 'allow_online', 'privacy_mode', 'enabled')):
        legacy_cfg = d
    if isinstance(legacy_cfg, dict) or legacy_media is not None:
        return migrate_legacy_prefs(legacy_cfg if isinstance(legacy_cfg, dict) else {},
                                    legacy_media), 'legacy_migrated', True
    return default_prefs(), 'default', False


def load_prefs_ex(path_or_cfg: Any = None) -> Dict[str, Any]:
    """读取偏好并附带来源信息：{prefs, source, migrated, key, version}。

    path_or_cfg:
      None            → env BM_LYRIC_QUALITY_PREFS_FILE > portable_pack.load_ui_prefs()（键 bm_lyric_quality_v1）
      str/os.PathLike → JSON 文件路径（ui_prefs 风格 / 直接偏好 / 旧配置均可； '{' 开头按内联 JSON 解析）
      dict            → ui_prefs 映射 / {'prefs': ...} / 直接偏好 / 旧 auto cfg
    source 取值：pref_key | prefs_field | raw_prefs | legacy_migrated | default
    """
    if path_or_cfg is None:
        prefs, src, migrated = _extract_prefs(_load_prefs_map())
    else:
        obj = path_or_cfg
        if isinstance(path_or_cfg, (str, os.PathLike)):
            s = str(path_or_cfg)
            if s.strip().startswith('{'):
                try:
                    obj = json.loads(s)
                except Exception:
                    obj = {}
            else:
                obj = _read_prefs_file(s)
        if isinstance(obj, dict):
            prefs, src, migrated = _extract_prefs(obj)
        else:
            prefs, src, migrated = default_prefs(), 'default', False
    return {'prefs': prefs, 'source': src, 'migrated': bool(migrated), 'key': PREF_KEY, 'version': PREF_VERSION}


def load_prefs(path_or_cfg: Any = None) -> Dict[str, Any]:
    """读取并归一化偏好（永不抛错；缺失/损坏回默认；不修改任何文件）。"""
    return load_prefs_ex(path_or_cfg)['prefs']


def save_prefs(prefs: Any = None, path: Optional[Any] = None) -> Dict[str, Any]:
    """normalize_prefs 白名单归一化后持久化，返回实际保存值。

    存储优先级：path 参数 > env BM_LYRIC_QUALITY_PREFS_FILE > portable_pack.save_ui_prefs(replace=False)。
    只写键 bm_lyric_quality_v1（JSON 字符串），不覆盖旧键 bm_lyric_auto_cfg / bm_media_budget。
    """
    norm = normalize_prefs(prefs)
    norm['v'] = PREF_VERSION
    payload = _prefs_json_dumps(norm)
    target = str(path).strip() if path else _prefs_override_path()
    if target:
        _write_prefs_file(target, {PREF_KEY: payload})
    else:
        import portable_pack  # type: ignore
        portable_pack.save_ui_prefs({PREF_KEY: payload}, replace=False)
    return copy.deepcopy(norm)


def prefs_schema() -> Dict[str, Any]:
    """给 UI/API 的自描述 schema（字段/枚举/默认值；未知字段忽略）。"""
    d = default_prefs()
    return {
        'key': PREF_KEY, 'version': PREF_VERSION, 'policy_version': POLICY_VERSION,
        'modes': list(USER_MODES), 'mode_labels': copy.deepcopy(MODE_LABELS),
        'scenes': list(SCENES), 'scene_labels': copy.deepcopy(SCENE_LABELS),
        'subtitle_modes': list(SUBTITLE_MODES),
        'subtitle_labels': {SUBTITLE_OFF: '关闭字幕服务', SUBTITLE_VISIBLE_ONLY: '仅可见时（默认）',
                            SUBTITLE_ALWAYS: '常驻预生成'},
        'fields': {
            'v': {'type': 'int', 'const': PREF_VERSION},
            'mode': {'type': 'enum', 'values': list(USER_MODES), 'default': d['mode']},
            'scenes.daily_listen.mode': {'type': 'enum', 'values': list(USER_MODES),
                                         'default': d['scenes'][SCENE_DAILY]['mode']},
            'scenes.karaoke.mode': {'type': 'enum', 'values': list(USER_MODES),
                                    'default': d['scenes'][SCENE_KARAOKE]['mode']},
            'scenes.display.mode': {'type': 'enum', 'values': list(USER_MODES),
                                    'default': d['scenes'][SCENE_DISPLAY]['mode']},
            'scenes.display.pregen': {'type': 'bool', 'default': d['scenes'][SCENE_DISPLAY]['pregen']},
            'allow_online_api': {'type': 'bool', 'default': d['allow_online_api']},
            'allow_heavy_in_game': {'type': 'bool', 'default': d['allow_heavy_in_game']},
            'game_mode': {'type': 'bool', 'default': d['game_mode']},
            'allow_background_upgrade': {'type': 'bool', 'default': d['allow_background_upgrade']},
            'subtitle_service_mode': {'type': 'enum', 'values': list(SUBTITLE_MODES),
                                      'default': d['subtitle_service_mode']},
        },
        'unknown_fields': 'ignored',
    }



__all__ = [
    'POLICY_VERSION', 'PREF_KEY', 'PREF_VERSION',
    'MODE_AUTO', 'MODE_FAST', 'MODE_ENHANCED', 'MODE_FULL', 'MODE_MAX', 'MODE_NONE',
    'CONCRETE_MODES', 'USER_MODES', 'MODE_RANK', 'MODE_LABELS',
    'SCENE_DAILY', 'SCENE_KARAOKE', 'SCENE_DISPLAY', 'SCENES', 'SCENE_LABELS', 'SCENE_ALIASES',
    'AUTO_BASE_MODE', 'AUTO_BG_UPGRADE', 'FAST_THRESHOLDS',
    'default_prefs', 'normalize_prefs', 'legacy_budget_to_mode', 'migrate_legacy_prefs', 'resolve_scene',
    'fast_eligible', 'analyze_cache', 'normalize_env', 'build_model_plan', 'estimate_cost',
    'choose_quality_mode', 'inherit_or_cancel', 'explain_decision', 'scene_default_table',
    'PREFS_ENV_FILE', 'LEGACY_AUTO_CFG_KEY', 'LEGACY_MEDIA_BUDGET_KEY',
    'prefs_schema', 'load_prefs_ex', 'load_prefs', 'save_prefs',
]
