# -*- coding: utf-8 -*-
"""lyric_auto_prod.py —— 自适应歌词工作流（L1规则优化 + L2门控 + L3有限LLM裁判）的生产接线桥。

职责边界：
1) rerank_lrc_cands：在 lyric_orchestrator._run_lrc_pool 出池前做「清洗署名 + ASR跨度预筛择优 + 有限LLM纠偏」，
   只改变候选排序（保留中选 LRC 原始时间轴 lines，后续对齐/写缓存完全走原 _finish 流程）；
   仅在规则级安全弃答（prescreen/rule_abstain）时返回 abstain 让出池返回 None（交由后续 B站字幕/ASR 路径兜底），
   任何异常一律静默回退原排序，绝不打断原有歌词生成链路。
2) 一键生成后台任务：供用户「一键点击（或默认零操作后台自动采用最优策略）」调用 get_unified_lyrics，
   严格保护 P0 终态（confirmed_by_user / manual_aligned / lyrics_unreliable / meme_unreliable），
   任务结果只暴露摘要（不返回整首歌词大数组，前端拿到完成后调原 loadLyric 刷新）。

本模块不读取也不返回任何 API Key / Token。
"""
from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

try:
    import paths as _paths
    _HERE = _paths.project_root()
except Exception:
    _HERE = os.path.dirname(os.path.abspath(__file__))

# 进行中的后台一键任务：key -> job_id；任务详情表（有上限）
_JOBS: Dict[str, Dict[str, Any]] = {}
_JOBS_BY_KEY: Dict[str, str] = {}
_JOBS_LOCK = threading.RLock()
_JOBS_MAX = 80

_STATUS_CACHE: Dict[str, Any] = {"ts": 0.0, "data": None, "refreshing": False}
_STATUS_CACHE_TTL = 20.0

# 显式指定模型（如 MCP 指定 local_spark_1_7b / online_ling / custom_glm）的一次性钉住裁判上下文：
# key -> {'provider': pid, 'expire': ts}。钉住期间 rerank_lrc_cands 只调用该模型，不换链、不静默回退其它 provider。
_PIN_PROVIDER: Dict[str, Dict[str, Any]] = {}
_PIN_RESULT: Dict[str, Dict[str, Any]] = {}
_PIN_LOCK = threading.RLock()


# ---------------------------------------------------------------------------
# W74 质量策略消费闸门（只读接入 lyric_quality_policy.choose_quality_mode）
# ---------------------------------------------------------------------------
# 默认开启但保守：仅在「用户显式关闭字幕服务 off / 调用方明确给出不可见 / 明确给出游戏状态且策略要求重流程延期」时拦截；
# 其余场景只把策略结论记入 tried 与返回字段 quality_decision，不改变原有生成链路。
# 回退：env BM_QUALITY_POLICY_ENFORCE=0 完全恢复旧行为（不拦截）；策略模块/偏好异常一律放行。
_QUALITY_ENFORCE_ENV = 'BM_QUALITY_POLICY_ENFORCE'
_QUALITY_BG_INVISIBLE_ENV = 'BM_QUALITY_BG_INVISIBLE'   # 严格模式（默认 0 不猜不可见）：background 入口按 visible=False 交给策略
_QUALITY_SCENARIO_ENV = 'BM_QUALITY_SCENARIO'           # 可选外部场景：daily_listen/karaoke/display/game...
_QUALITY_VISIBLE_ENV = 'BM_QUALITY_VISIBLE'             # 可选显式可见性：1/0
_QUALITY_GAMING_ENV = 'BM_QUALITY_GAMING'               # 可选显式游戏状态：1/0（不做新增系统/进程检测）
_QUALITY_GPU_FREE_ENV = 'BM_QUALITY_GPU_FREE'           # 可选资源信号（未设默认 True，不做新增硬件探测）
_QUALITY_CPU_ONLY_ENV = 'BM_QUALITY_CPU_ONLY'
_QUALITY_LOW_SPEC_ENV = 'BM_QUALITY_LOW_SPEC'
_QUALITY_IDLE_ENV = 'BM_QUALITY_IDLE'
_QUALITY_ONLINE_READY_ENV = 'BM_QUALITY_ONLINE_API_READY'


def _quality_env_tri(name: str) -> Optional[bool]:
    """读三态 env 布尔：'1/true/yes/on'→True，'0/false/no/off'→False，未设/无法识别→None。"""
    s = str(os.environ.get(name, '') or '').strip().lower()
    if s in ('1', 'true', 'yes', 'on'):
        return True
    if s in ('0', 'false', 'no', 'off'):
        return False
    return None


def _quality_pick_bool(*vals) -> Optional[bool]:
    for v in vals:
        if isinstance(v, bool):
            return v
    return None


def _quality_play_mode_scenario() -> Tuple[str, str]:
    """现有播放模式 → 质量策略场景名（只读 play_modes.get_mode；异常/未知回保守默认 daily_listen）。"""
    try:
        import play_modes as _pm_q
        m = str(_pm_q.get_mode() or '').strip().lower()
    except Exception:
        m = ''
    if m == 'ktv':
        return 'karaoke', 'play_mode:ktv'
    if m == 'karaoke_hardsub':
        return 'karaoke', 'play_mode:karaoke_hardsub'
    if m == 'wallpaper':
        return 'wallpaper', 'play_mode:wallpaper'   # display 场景别名（壁纸/屏保/大屏共享舞台参数）
    return 'daily_listen', ('play_mode:%s' % m if m else 'default')


def _quality_gate_for_auto(item: Optional[Dict[str, Any]] = None, signals: Optional[Dict[str, Any]] = None,
                           scenario: Any = None, force_refresh: bool = False,
                           entry: str = 'auto') -> Dict[str, Any]:
    """自动/预生成入口统一质量闸门：接入 lyric_quality_policy.choose_quality_mode（只读、无副作用、永不抛错）。

    signals 可含：scenario / visible(bool) / gaming(bool) / gpu_free / cpu_only / low_spec / idle /
                  online_api_ready / background(bool: 后台常驻预取) / play_mode(bool, False=不读播放模式)。
    返回：{enforce, enforced, entry, scenario, scenario_source, scene, skip, allow, reason, reason_detail,
           compute, background, visible, visible_source, gaming, env, decision, error, message}
    判定（enforce 开启时）：
      1) 策略 action == 'subtitle_off'（subtitle_service_mode=off，或 visible_only 且明确不可见）→ skip, reason='subtitle_off'
      2) 游戏状态且策略把本次重流程压到 fast 并给出 deferred_mode（compute=True）→ skip, reason='game_deferred'
      3) 其余一律放行（仅记录 decision）。策略缺失/异常/偏好不可读 → enforce=False 放行（旧行为）。
    """
    sig = signals if isinstance(signals, dict) else {}
    it = item if isinstance(item, dict) else {}
    out: Dict[str, Any] = {
        'enforce': False, 'enforced': False, 'entry': str(entry or 'auto'),
        'scenario': 'daily_listen', 'scenario_source': 'default', 'scene': '',
        'skip': False, 'allow': True, 'reason': '', 'reason_detail': '', 'compute': None,
        'background': bool(sig.get('background')), 'visible': None, 'visible_source': '',
        'gaming': None, 'env': None, 'force_refresh': bool(force_refresh),
        'decision': None, 'error': '', 'message': '',
    }
    try:
        _enf = _quality_env_tri(_QUALITY_ENFORCE_ENV)
        out['enforce'] = True if _enf is None else bool(_enf)

        # W48：W46 分类落地 —— 自动/预生成对「非音乐视频」「明确纯音乐」直接跳过（不跑候选/ASR/LLM 不占算力）；
        # 手动 force_refresh 仍可强行生成（覆盖误分类），异常一律放行不影响原闸门。
        if not force_refresh:
            try:
                import re as _re_qg
                import smart_lyric as _sl_qg
                _vc_qg = _sl_qg.classify_video(it) or {}
                _cat_qg = str(_vc_qg.get('category') or '')
                if _cat_qg == 'non_music':
                    out.update({'skip': True, 'allow': False, 'reason': 'non_music_video', 'compute': False,
                                'reason_detail': 'classified_non_music', 'category': _cat_qg,
                                'message': '非音乐视频（%s）：无需生成歌词，已跳过候选/ASR/LLM' % (_vc_qg.get('video_type_label') or '非音乐视频')})
                    return out
                if _cat_qg == 'instrumental':
                    _t_qg = str(it.get('title') or '')
                    _voc_qg = _re_qg.search(r'弹唱|翻唱|人声|演唱|合唱|清唱|唱', _t_qg)
                    _strong_qg = (str(it.get('tname') or '') == '演奏') or bool(_re_qg.search(
                        r'纯音乐|伴奏|纯伴奏|instrumental|8-?bit|红白机音源|钢琴独奏|钢琴曲|四手联弹|交响|轻音乐', _t_qg, _re_qg.I))
                    if _strong_qg and not _voc_qg:
                        out.update({'skip': True, 'allow': False, 'reason': 'instrumental_music', 'compute': False,
                                    'reason_detail': 'classified_instrumental', 'category': _cat_qg,
                                    'message': '纯音乐/演奏/伴奏（无唱词）：无需生成歌词，已跳过候选/ASR/LLM'})
                        return out
            except Exception:
                pass

        # 1) 场景来源：显式参数 > signals > item 字段 > env > 当前播放模式 > 保守默认 daily_listen
        if scenario is not None and str(scenario).strip():
            sc, sc_src = str(scenario).strip(), 'arg'
        elif str(sig.get('scenario') or '').strip():
            sc, sc_src = str(sig.get('scenario')).strip(), 'signal'
        elif str(it.get('scenario') or '').strip():
            sc, sc_src = str(it.get('scenario')).strip(), 'item.scenario'
        elif str(os.environ.get(_QUALITY_SCENARIO_ENV, '') or '').strip():
            sc, sc_src = str(os.environ.get(_QUALITY_SCENARIO_ENV)).strip(), 'env'
        elif sig.get('play_mode') is not False:
            sc, sc_src = _quality_play_mode_scenario()
        else:
            sc, sc_src = 'daily_listen', 'default'
        out['scenario'], out['scenario_source'] = sc, sc_src

        # 2) 可见性：只接受“显式”信号，未知按可见（绝不默认猜 visible=False）
        vis = _quality_pick_bool(sig.get('visible'), it.get('visible'), it.get('is_visible'))
        vis_src = 'signal_or_item' if vis is not None else ''
        if vis is None and isinstance(it.get('hidden'), bool):
            vis, vis_src = (not it['hidden']), 'item.hidden'
        if vis is None:
            _ev = _quality_env_tri(_QUALITY_VISIBLE_ENV)
            if _ev is not None:
                vis, vis_src = _ev, 'env'
        if vis is None and out['background'] and _quality_env_tri(_QUALITY_BG_INVISIBLE_ENV) is True:
            vis, vis_src = False, 'background_strict'
        if vis is None:
            vis, vis_src = True, 'unknown_default_visible'
        out['visible'], out['visible_source'] = bool(vis), vis_src

        # 3) 游戏/资源信号：仅显式来源（item/signals/env），不新增系统检测
        gam = _quality_pick_bool(sig.get('gaming'), it.get('gaming'), it.get('game_mode'))
        if gam is None:
            gam = _quality_env_tri(_QUALITY_GAMING_ENV)
        if gam is not None:
            out['gaming'] = bool(gam)

        def _res(sig_key: str, env_name: str, default: bool) -> bool:
            v = sig.get(sig_key)
            if isinstance(v, bool):
                return v
            ev = _quality_env_tri(env_name)
            return default if ev is None else ev

        env = {
            'visible': out['visible'],
            'gaming': bool(gam) if gam is not None else False,
            'gpu_free': _res('gpu_free', _QUALITY_GPU_FREE_ENV, True),
            'cpu_only': _res('cpu_only', _QUALITY_CPU_ONLY_ENV, False),
            'low_spec': _res('low_spec', _QUALITY_LOW_SPEC_ENV, False),
            'idle': _res('idle', _QUALITY_IDLE_ENV, True),
            'online_api_ready': _res('online_api_ready', _QUALITY_ONLINE_READY_ENV, False),
        }
        out['env'] = env

        try:
            import lyric_quality_policy as _lqp
        except Exception as e:
            out['enforce'] = False
            out['error'] = 'policy_import_failed:%s' % str(e)[:80]
            return out
        try:
            prefs = _lqp.load_prefs()
        except Exception:
            try:
                prefs = _lqp.default_prefs()
            except Exception:
                out['enforce'] = False
                out['error'] = 'prefs_unavailable'
                return out
        # user simple gaming switch (prefs.game_mode): if no explicit gaming signal, pass gaming to policy
        if gam is None and isinstance(prefs, dict) and prefs.get('game_mode') is True:
            gam = True
            out['gaming'] = True
            env['gaming'] = True
            out['gaming_source'] = 'prefs.game_mode'
        try:
            dec = _lqp.choose_quality_mode(it, None, None, scenario=sc, user_pref=prefs, env=env)
        except Exception as e:
            out['enforce'] = False
            out['error'] = 'policy_call_failed:%s' % str(e)[:80]
            return out
        if not isinstance(dec, dict):
            out['enforce'] = False
            out['error'] = 'policy_result_invalid'
            return out
        out['decision'] = dec
        out['scene'] = str(dec.get('scene') or '')
        out['compute'] = dec.get('compute')
        reasons = [str(x) for x in (dec.get('reasons') or [])]
        if not out['enforce']:
            return out
        out['enforced'] = True

        # A) 字幕服务：off / visible_only 且明确不可见 → 策略 action=subtitle_off / compute=False → 直接跳过
        if str(dec.get('action') or '') == 'subtitle_off':
            hidden = any('hidden_background' in r for r in reasons)
            out.update({
                'skip': True, 'allow': False, 'reason': 'subtitle_off', 'compute': False,
                'reason_detail': ('subtitle_service_hidden_background' if hidden else 'subtitle_service_off'),
                'message': ('字幕服务已关闭（off）：不生成、不预取、不占用算力' if not hidden else
                            '字幕服务为仅可见时（visible_only）且当前明确不可见：不生成、不预取、不占用算力'),
            })
            return out

        # B) 游戏状态：策略已把本次重流程压到 fast 且给出被延期的重档 → 本次延期（不启 ASR/模型/候选）；
        #    健康缓存复用（compute=False）与 allow_heavy_in_game+gpu_free 允许的 enhanced 不拦截。
        if 'gaming_state' in reasons and dec.get('compute') is True and str(dec.get('mode') or '') == 'fast':
            deferred = str(dec.get('deferred_mode') or '')
            if deferred in ('enhanced', 'full', 'max'):
                out.update({
                    'skip': True, 'allow': False, 'reason': 'game_deferred', 'compute': False,
                    'reason_detail': 'gaming_cap_fast_deferred_%s' % deferred,
                    'message': '游戏模式：%s 档重流程已延期（退出游戏/资源空闲后再做），本次不启动 ASR/模型/候选' % deferred,
                })
                return out
        return out
    except Exception as e:
        out['enforce'] = False
        out['enforced'] = False
        out['error'] = 'gate_exception:%s' % str(e)[:80]
        return out


def _quality_skip_result(gate: Optional[Dict[str, Any]], key: str = '') -> Dict[str, Any]:
    """把闸门跳过结论整理为 run_item_auto 兼容返回（不启 ASR/模型/候选；正常字段对齐并追加 skipped/reason/compute/quality_decision）。"""
    g = gate if isinstance(gate, dict) else {}
    reason = str(g.get('reason') or 'policy_skip')
    return {
        'ok': False, 'key': str(key or ''), 'locked': False, 'manual_preserved': False,
        'path_id': '', 'n_lines': 0, 'source': None, 'match': None,
        'message': str(g.get('message') or ('质量策略跳过：%s' % reason)),
        'instrumental': False, 'auto_policy': None, 'cancelled': False,
        'error': None, 'elapsed_sec': 0.0,
        'skipped': True, 'reason': reason, 'reason_detail': str(g.get('reason_detail') or ''),
        'compute': False, 'quality_decision': g.get('decision'),
    }


def _quality_tried_entry(gate: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """把闸门结论整理成 orchestrator tried 钩子条目。"""
    g = gate if isinstance(gate, dict) else {}
    d = g.get('decision') or {}
    return {
        'stage': 'quality_policy_gate', 'source': 'lyric_quality_policy', 'ok': True,
        'reason': ('质量策略闸门放行 entry=%s 场景=%s(%s) 档位=%s 动作=%s 计算=%s 依据=%s' % (
            g.get('entry'), g.get('scenario'), g.get('scenario_source'), d.get('mode'), d.get('action'),
            d.get('compute'), ','.join(str(x) for x in (d.get('reasons') or [])[:4])))[:220],
    }



def set_pinned_provider(key: str, provider: str, ttl: float = 240.0) -> None:
    k, p = str(key or '').strip(), str(provider or '').strip()
    if not k or not p:
        return
    with _PIN_LOCK:
        if len(_PIN_PROVIDER) > 64:
            for kk in list(_PIN_PROVIDER.keys())[:-32]:
                _PIN_PROVIDER.pop(kk, None)
        _PIN_PROVIDER[k] = {'provider': p, 'expire': time.time() + float(ttl)}


def clear_pinned_provider(key: str, provider: str = '') -> None:
    k = str(key or '').strip()
    with _PIN_LOCK:
        cur = _PIN_PROVIDER.get(k)
        if cur and (not provider or str(cur.get('provider')) == str(provider)):
            _PIN_PROVIDER.pop(k, None)


def _get_pinned_provider(key: str) -> str:
    with _PIN_LOCK:
        cur = _PIN_PROVIDER.get(str(key or ''))
        if not cur:
            return ''
        if time.time() > float(cur.get('expire') or 0):
            _PIN_PROVIDER.pop(str(key or ''), None)
            return ''
        return str(cur.get('provider') or '')


def _orig_idx_of_cid(cid, norm_cands):
    """把 LLM 返回的 candidate_id（C1..Ck，兼容旧 P2C<i>）精确映射回原始 cands 下标。"""
    s = str(cid or '')
    for nc in (norm_cands or []):
        if str(nc.get('candidate_id')) == s:
            try:
                return int(nc.get('orig_idx'))
            except Exception:
                return -1
    if s.startswith('P2C') and s[3:].isdigit():
        return int(s[3:])
    return -1


def _judge_with_pinned_provider(pin_pid: str, meta, asr_lines, norm_cands, cands, tried, ctx):
    """指定模型裁判真实 LRC 候选池（chain=[pin_pid] 单模型，绝不切到其它模型）。返回 (new_cands, info_brief)。"""
    import lyric_llm_router as llr
    t0 = time.time()
    r = llr.run_chain(
        meta, asr_lines, norm_cands, chain=[pin_pid], max_attempts=1, probe_first=False,
        skill_overrides={'timeout_sec': 28.0, 'max_tokens_cap': 512, 'retries': 0},
    )
    r = r if isinstance(r, dict) else {}
    cid = str(r.get('chosen_cid') or '')
    sel = list(r.get('selected_lines') or [])
    esc = int((r.get('guard') or {}).get('escape') or 0)
    actual_prov = str(r.get('provider') or pin_pid)
    _pj = _orig_idx_of_cid(cid, norm_cands)
    ok = (str(r.get('status') or '') == 'ok' and actual_prov == pin_pid and len(sel) >= 5
          and 0 <= _pj < len(cands) and esc == 0)
    brief = {
        'mode': 'pinned_model_judge', 'llm_used': bool(ok), 'llm_called': True, 'llm_provider': actual_prov,
        'requested_provider': pin_pid, 'status': r.get('status'),
        'degraded': not ok, 'chosen_cid': cid if ok else None,
        'n_selected': len(sel), 'guard_escape': esc,
        'prompt_tokens': int(r.get('prompt_tokens') or 0),
        'completion_tokens': int(r.get('completion_tokens') or 0),
        'elapsed_sec': round(time.time() - t0, 2),
        'error': (str(r.get('error') or '')[:120] if not ok else None),
    }
    if ctx is not None and ctx.is_cancelled():
        return cands, dict(brief, degraded=True, error='task_cancelled')
    if ok:
        j = _orig_idx_of_cid(cid, norm_cands)
        if 0 <= j < len(cands):
            order = [j] + [k for k in range(len(cands)) if k != j]
            new_cands = [cands[k] for k in order]
            try:
                cands[j][2]['auto_policy'] = brief
                tried.append({'stage': 'P2_pinned_model', 'source': pin_pid, 'ok': True,
                              'reason': '指定模型 %s 裁判中选候选#%d（共%d行）' % (pin_pid, j, len(sel))})
            except Exception:
                pass
            return new_cands, brief
    brief['degraded'] = True
    try:
        tried.append({'stage': 'P2_pinned_model', 'source': pin_pid, 'ok': False,
                      'reason': ('指定模型未给出可用选择(status=%s, esc=%s)，保留原候选排序、未切换其它模型'
                                 % (r.get('status'), esc))[:180]})
    except Exception:
        pass
    return cands, brief


def _is_p0_locked(cur: Any) -> Tuple[bool, str, str]:
    """与 lyric_orchestrator.get_unified_lyrics 的 P0 终态写保护完全对齐。"""
    if isinstance(cur, dict) and cur.get('ok'):
        lines = cur.get('lines')
        if lines and (cur.get('confirmed_by_user') or cur.get('manual_aligned')):
            return True, 'P0_manual_cache', '用户已固化/手动对轴歌词受 P0 保护，未做改动'
        if lines == [] and str(cur.get('source') or '') in ('lyrics_unreliable', 'meme_unreliable'):
            return True, 'P0_unreliable_preserved', '已判定无可靠人声歌词（宁缺勿错终态受保护），未强行填词'
    return False, '', ''


def get_key_state(item: Optional[Dict[str, Any]], key: str = '') -> Dict[str, Any]:
    """查询某曲目的缓存/锁定/进行中任务状态（只读，轻量）。"""
    it = item if isinstance(item, dict) else {}
    k = str(key or it.get('key') or it.get('bvid') or '').strip()
    out: Dict[str, Any] = {
        'key': k, 'has_cache': False, 'locked': False, 'lock_reason': '',
        'n_lines': 0, 'source': None, 'confirmed_by_user': False, 'manual_aligned': False,
        'active_job_id': None,
    }
    if not k:
        return out
    try:
        import lyrics as lyr
        cur = lyr._read_cache(k)
    except Exception:
        cur = None
    if isinstance(cur, dict):
        ls = cur.get('lines') if isinstance(cur.get('lines'), list) else []
        locked, lpath, _ = _is_p0_locked(cur)
        out.update({
            'has_cache': bool(cur), 'locked': locked, 'lock_reason': lpath if locked else '',
            'n_lines': len(ls), 'source': cur.get('source'),
            'confirmed_by_user': bool(cur.get('confirmed_by_user')),
            'manual_aligned': bool(cur.get('manual_aligned')),
        })
    with _JOBS_LOCK:
        jid = _JOBS_BY_KEY.get(k)
        if jid and jid in _JOBS and _JOBS[jid].get('status') == 'running':
            out['active_job_id'] = jid
    return out


def _norm_text_lines(raw_lines: Any) -> List[str]:
    out: List[str] = []
    for ln in raw_lines or []:
        if isinstance(ln, (list, tuple)):
            t = ln[1] if len(ln) > 1 else ''
        elif isinstance(ln, dict):
            t = ln.get('text') or ln.get('line') or ''
        else:
            t = ln
        s = str(t or '').strip()
        if s:
            out.append(s)
    return out


# [recall-topk] 候选短名单扩池配置：默认开启，BM_RECALL_EXPAND=0/off/false/no 完全回退旧 Top(max_pool) 行为。
# BM_RECALL_POOL_K：扩池上限（默认 10，夹取 1~20）；向下兼容旧 max_pool 参数（取较大值，绝不收窄旧池）。
# BM_RECALL_LLM_K：送 policy/LLM 的短名单上限（默认 3：只把 旧Top1+召回Top(llm_k-1) 送给策略/LLM，
#                 不把整池 K 全喂 LLM；设 0 关闭短名单，改由 policy/subset 内部 prescreen 视图硬上限 top_k=5/max_k=6 兜底）。
_RECALL_EXPAND_ENV = 'BM_RECALL_EXPAND'
_RECALL_POOL_K_ENV = 'BM_RECALL_POOL_K'
_RECALL_LLM_K_ENV = 'BM_RECALL_LLM_K'
_RECALL_DEFAULT_K = 10
_RECALL_HARD_CAP_K = 20
_RECALL_LLM_DEFAULT_K = 3


def _recall_expand_enabled() -> bool:
    try:
        return str(os.environ.get(_RECALL_EXPAND_ENV, '1')).strip().lower() not in ('0', 'false', 'off', 'no')
    except Exception:
        return True


def _recall_pool_k(max_pool: int = 6) -> int:
    """扩池保留上限：默认 10，env 可配 1~20；向下兼容旧 max_pool（取 max(旧值, env/默认)）。"""
    try:
        old = max(1, int(max_pool or 6))
    except Exception:
        old = 6
    try:
        raw = str(os.environ.get(_RECALL_POOL_K_ENV, '') or '').strip()
        k = int(raw) if raw else _RECALL_DEFAULT_K
    except Exception:
        k = _RECALL_DEFAULT_K
    k = max(1, min(_RECALL_HARD_CAP_K, k))
    return max(old, k)


def _recall_llm_k() -> int:
    try:
        raw = str(os.environ.get(_RECALL_LLM_K_ENV, '') or '').strip()
        return int(raw) if raw else _RECALL_LLM_DEFAULT_K
    except Exception:
        return _RECALL_LLM_DEFAULT_K


def rerank_lrc_cands(cands, item, dur, tried, ctx=None, max_pool: int = 6):
    """LRC 候选池自适应择优挂钩。返回 (new_cands, abstain_reason_or_None)。

    - 无缓存 ASR / 策略关闭 / 任何异常：原样返回 (cands, None)。
    - 规则安全弃答（mode == 'safe_abstain'）：返回 ([], 原因)，由 _run_lrc_pool 返回 None。
    - 正常择优：返回把中选候选提到第 0 位的新列表（原元组与 rr 完全复用，保留 LRC 时间轴）。
    - [recall-topk] 短名单扩池：旧 Top(max_pool) 原序保留，再用 lyric_candidate_recall 只对池内新增候选
      做确定性补漏排序（不新增网络/模型调用、不丢弃旧候选；ASR 不足/召回不确定不硬重排）。
    """
    if not cands:
        return cands, None
    try:
        if ctx is not None and ctx.is_cancelled():
            return cands, None
        import lyric_auto_policy as lap
        cfg = lap.load_cfg()
        if not cfg.get('enabled', True):
            return cands, None

        import lyrics as lyr
        asr_lines, asr_tag = lyr._asr_cached_lines(item if isinstance(item, dict) else {})
        if not asr_lines or len(asr_lines) < 4:
            # 没有本机 ASR 证据时不冒然用规则否决曲库候选，保持原排序交给原核验链路
            return cands, None

        dur_f = 0.0
        try:
            dur_f = float(dur or (item or {}).get('duration') or (item or {}).get('page_duration') or 0.0)
        except Exception:
            dur_f = 0.0

        # [task-router-shadow] 只记录建议路由，不改现有候选择优/返回结果
        try:
            import lyric_task_router as _ltr_shadow
            _ltr_shadow.shadow_snapshot(item, cands=cands, asr_lines=asr_lines, cache=None,
                                        signals={'dur_f': dur_f})
        except Exception:
            pass

        # [recall-shadow] Stage-1.5 候选粗排影子日志（只记录，不改候选顺序/返回）
        try:
            if str(os.environ.get('BM_RECALL_SHADOW', '1')).strip().lower() not in ('0', 'false', 'off', 'no'):
                import json as _json_s
                import lyric_candidate_recall as _lcr_shadow
                _rk = _lcr_shadow.rank_candidates(asr_lines, list(cands), item if isinstance(item, dict) else {}, top_k=20)
                _rec = {'t': round(time.time(), 3), 'key': str((item or {}).get('key') or ''), 'n': _rk.get('n'),
                        'confident': _rk.get('confident'), 'margin': _rk.get('margin'),
                        'ranked': [{'cid': x.get('candidate_id'), 'orig': x.get('orig_idx'), 'score': x.get('score')} for x in (_rk.get('ranked') or [])[:10]]}
                _d = os.path.join(_HERE, 'monitor_logs')
                try:
                    os.makedirs(_d, exist_ok=True)
                except Exception:
                    pass
                with open(os.path.join(_d, 'recall_shadow.jsonl'), 'a', encoding='utf-8') as _f:
                    _f.write(_json_s.dumps(_rec, ensure_ascii=False) + '\n')
        except Exception:
            pass
        old_n = min(int(max_pool), len(cands))
        expand_on = _recall_expand_enabled()
        pool_n = min(_recall_pool_k(max_pool), len(cands)) if expand_on else old_n
        llm_k = _recall_llm_k()
        recall_ranked = []
        sel_idx = list(range(old_n))
        if expand_on and pool_n > old_n:
            # [recall-topk] 补漏重排：旧 Top old_n 原序保留在前；仅对池内新增候选(old_n..pool_n)按召回排序，
            # 纯函数、不联网/不调模型/不新增候选来源；召回不确定或异常时保持原候选顺序补齐，不硬重排旧 Top。
            extra_idx = list(range(old_n, pool_n))
            _rec_conf = None
            _rec_margin = None
            try:
                import lyric_candidate_recall as _lcr_exp
                _rk_exp = _lcr_exp.rank_candidates(asr_lines, [cands[i] for i in range(pool_n)],
                                                   item if isinstance(item, dict) else {}, top_k=pool_n)
                recall_ranked = list(_rk_exp.get('ranked') or [])
                _rec_conf = bool(_rk_exp.get('confident'))
                _rec_margin = _rk_exp.get('margin')
                if _rec_conf:
                    seen = set()
                    ordered = []
                    for x in recall_ranked:
                        try:
                            oi = int(x.get('orig_idx'))
                        except Exception:
                            continue
                        if old_n <= oi < pool_n and oi not in seen:
                            seen.add(oi)
                            ordered.append(oi)
                    for oi in range(old_n, pool_n):
                        if oi not in seen:
                            ordered.append(oi)
                    extra_idx = ordered
            except Exception:
                extra_idx = list(range(old_n, pool_n))
            sel_idx = list(range(old_n)) + extra_idx
            try:
                tried.append({
                    'stage': 'P2_recall_expand', 'source': 'lyric_candidate_recall', 'ok': True,
                    'reason': ('候选短名单 %d->%d：旧Top%d原序保留+召回补漏%d(confident=%s, margin=%s)' % (
                        old_n, pool_n, old_n, len(extra_idx), _rec_conf, _rec_margin))[:180],
                })
            except Exception:
                pass
            try:
                if str(os.environ.get('BM_RECALL_SHADOW', '1')).strip().lower() not in ('0', 'false', 'off', 'no'):
                    import json as _json_e
                    _d2 = os.path.join(_HERE, 'monitor_logs')
                    try:
                        os.makedirs(_d2, exist_ok=True)
                    except Exception:
                        pass
                    with open(os.path.join(_d2, 'recall_shadow.jsonl'), 'a', encoding='utf-8') as _f2:
                        _f2.write(_json_e.dumps({
                            't': round(time.time(), 3), 'key': str((item or {}).get('key') or ''),
                            'event': 'expand', 'old_n': old_n, 'pool_n': pool_n,
                            'new_cnt': len(extra_idx), 'sel_idx': sel_idx,
                            'confident': _rec_conf, 'margin': _rec_margin,
                        }, ensure_ascii=False) + '\n')
            except Exception:
                pass
        norm_cands = []
        for i in sel_idx:
            entry = cands[i]
            sc, pid, rr = entry[0], entry[1], entry[2]
            txt_lines = _norm_text_lines((rr or {}).get('lines'))
            if len(txt_lines) < 3:
                continue
            mstr = str((rr or {}).get('match') or '')
            tname, artist = mstr, ''
            if ' - ' in mstr:
                a, b = mstr.split(' - ', 1)
                tname, artist = a.strip(), b.strip()
            norm_cands.append({
                'candidate_id': 'C%d' % (len(norm_cands) + 1),
                'orig_idx': i,
                'lines': txt_lines,
                'track_name': tname or str((item or {}).get('title') or ''),
                'artist': artist,
                'source': str(pid or ''),
                'duration_sec': dur_f,
            })
        if not norm_cands:
            return cands, None

        meta = {
            'key': str((item or {}).get('key') or ''),
            'bvid': str((item or {}).get('bvid') or ''),
            'title': str((item or {}).get('title') or (item or {}).get('search_title') or ''),
            'desc': str((item or {}).get('desc') or (item or {}).get('description') or '')[:300],
            'tags': (item or {}).get('tags') or '',
            'duration': dur_f,
        }
        pin_pid = _get_pinned_provider(meta['key'])
        if pin_pid:
            new_cands, pbrief = _judge_with_pinned_provider(pin_pid, meta, asr_lines, norm_cands, cands, tried, ctx)
            with _PIN_LOCK:
                _PIN_RESULT[meta['key']] = {'ts': time.time(), 'brief': pbrief}
            return new_cands, None

        # 被动生成挂钩严格控制 LLM 换链次数与单次超时，避免拖慢整曲 60s 预算
        cfg_hook = dict(cfg)
        try:
            cfg_hook['max_provider_switches'] = min(int(cfg.get('max_provider_switches') or 1), 1)
        except Exception:
            cfg_hook['max_provider_switches'] = 1
        # [recall-topk] LLM/策略成本控制：扩池生效时默认 BM_RECALL_LLM_K=3，只把 旧Top1+召回Top2 送入
        # policy/LLM（不再把整池 K 全喂 LLM）；BM_RECALL_LLM_K=0 可关闭短名单（由内部 prescreen 视图上限兜底）。
        # 未发生扩池(pool_n==old_n)时保持旧行为：原样把全部旧候选交给 policy。
        policy_cands = norm_cands
        map_cands = norm_cands
        if expand_on and pool_n > old_n and llm_k > 0 and len(norm_cands) > llm_k:
            try:
                by_orig = {int(nc.get('orig_idx')): nc for nc in norm_cands}
                order_llm = []
                for x in (recall_ranked or []):
                    try:
                        oi = int(x.get('orig_idx'))
                    except Exception:
                        continue
                    if oi in by_orig and oi not in order_llm:
                        order_llm.append(oi)
                for oi in sorted(by_orig):
                    if oi not in order_llm:
                        order_llm.append(oi)
                if 0 in by_orig:
                    order_llm = [0] + [oi for oi in order_llm if oi != 0]
                keep_order = order_llm[:max(1, llm_k)]
                picked = {int(nc.get('orig_idx')): nc for nc in norm_cands
                          if int(nc.get('orig_idx')) in set(keep_order)}
                short = []
                for oi in keep_order:
                    nc0 = picked.get(oi)
                    if nc0 is None:
                        continue
                    nc1 = dict(nc0)
                    nc1['candidate_id'] = 'C%d' % (len(short) + 1)  # 连续编号，兼容小模型 few-shot
                    short.append(nc1)
                if short:
                    policy_cands = short
                    map_cands = policy_cands
            except Exception:
                policy_cands = norm_cands
        res = lap.run_auto(meta, asr_lines, policy_cands, cfg=cfg_hook, timeout_sec_override=12.0)
        if ctx is not None and ctx.is_cancelled():
            return cands, None

        mode = str(res.get('mode') or '')
        brief = res.get('rule_signals_brief') or {}
        info_brief = {
            'mode': mode, 'budget': res.get('budget'), 'llm_used': bool(res.get('llm_used')),
            'llm_provider': res.get('llm_provider_used') or None,
            'degraded': bool(res.get('degraded')), 'rule_conf': res.get('rule_confidence'),
            'elapsed_sec': res.get('elapsed_sec'), 'chosen_cid': res.get('chosen_cid'),
            'asr_tag': asr_tag,
        }

        if res.get('status') == 'abstain' and mode == 'safe_abstain':
            reason = '自适应安全弃答：LRC 候选池预筛判定与真实人声/曲目不符或无词(prescreen_abstain=%s)，交后续ASR/字幕兜底' % (
                brief.get('prescreen_abstain'))
            try:
                tried.append({'stage': 'P2_adaptive_policy', 'source': 'lyric_auto_policy',
                              'ok': False, 'reason': reason[:180]})
            except Exception:
                pass
            return [], reason

        # LLM 选行子集抽取 + 人声实测对轴（默认本地 loopback Spark 1.7B；仅本地端点、0 在线花费、异常/不达标时原样回退下方旧重排）
        try:
            import lyric_llm_subset as _lls
            # LLM子集仅把扩池候选送入其确定性 prescreen（视图硬上限 max_k=6），不把整池 K 送 LLM；
            # 未扩池或回退时保持旧 max(6, max_pool) 原值。
            _sub_pool = max(6, int(max_pool or 6))
            if expand_on and pool_n > old_n:
                _sub_pool = max(6, int(pool_n))
            sub_cands, sub_ok = _lls.apply_llm_subset_to_cands(
                cands, item, dur_f, asr_lines, max_pool=max(1, int(_sub_pool)), tried=tried, ctx=ctx)
            if sub_ok and sub_cands:
                return sub_cands, None
        except Exception:
            pass

        if res.get('status') == 'ok' and res.get('chosen_cid'):
            cid = str(res.get('chosen_cid'))
            j = _orig_idx_of_cid(cid, map_cands)
            if j >= 0:
                if 0 <= j < len(cands):
                    order = [j] + [k for k in range(len(cands)) if k != j]
                    new_cands = [cands[k] for k in order]
                    try:
                        cands[j][2]['auto_policy'] = info_brief
                        old_first = cands[0][1]
                        tried.append({
                            'stage': 'P2_adaptive_policy', 'source': 'lyric_auto_policy', 'ok': True,
                            'reason': ('自适应择优[%s]：选中候选#%d(source=%s)，原首位=%s，LLM=%s' % (
                                mode, j, cands[j][1], old_first,
                                res.get('llm_provider_used') if res.get('llm_used') else '未用(规则直通/回落)'))[:180],
                        })
                    except Exception:
                        pass
                    return new_cands, None
        return cands, None
    except Exception:
        return cands, None


def run_item_auto(item: Dict[str, Any], force_refresh: bool = True, allow_local_asr: bool = True,
                  budget_sec: float = 110.0, on_progress=None, provider_pin: str = '') -> Dict[str, Any]:
    """同步执行一键自适应生成（供后台线程或 MCP 调用）。保护 P0，返回安全摘要。

    provider_pin 非空时：钉住该模型作为唯一 LLM 裁判（绝不静默换模型），仍走完整 LRC 池/时间轴/注音/_finish 链路。
    W74：入口先过质量策略闸门（字幕服务 off / visible_only 明确不可见 / 游戏重流程延期 → 直接返回 skipped，
    不启 ASR/模型/候选；BM_QUALITY_POLICY_ENFORCE=0 回退旧行为；放行时返回追加 quality_decision，其余字段不变）。
    """
    _q_gate = _quality_gate_for_auto(item, None, force_refresh=bool(force_refresh), entry='run_item_auto')
    if _q_gate.get('skip'):
        _q_skip = _quality_skip_result(_q_gate, key=str((item or {}).get('key') or (item or {}).get('bvid') or ''))
        try:
            if callable(on_progress):
                on_progress(str(_q_skip.get('message') or '质量策略跳过'), 100.0)
        except Exception:
            pass
        return _q_skip
    pin_pid = str(provider_pin or '').strip()
    if pin_pid:
        set_pinned_provider(str((item or {}).get('key') or (item or {}).get('bvid') or ''), pin_pid, ttl=max(180.0, budget_sec + 60.0))
    try:
        return _run_item_auto_impl(item, force_refresh=force_refresh, allow_local_asr=allow_local_asr,
                                   budget_sec=budget_sec, on_progress=on_progress, pin_pid=pin_pid)
    finally:
        if pin_pid:
            clear_pinned_provider(str((item or {}).get('key') or (item or {}).get('bvid') or ''), pin_pid)


def _run_item_auto_impl(item: Dict[str, Any], force_refresh: bool, allow_local_asr: bool,
                        budget_sec: float, on_progress, pin_pid: str) -> Dict[str, Any]:
    # W74：防御性二次闸门（直接调用 impl 同样生效；正常路径在 run_item_auto 已判定，结果一致）
    _q_gate = _quality_gate_for_auto(item, None, force_refresh=bool(force_refresh), entry='_run_item_auto_impl')
    if _q_gate.get('skip'):
        return _quality_skip_result(_q_gate, key=str((item or {}).get('key') or (item or {}).get('bvid') or ''))
    t0 = time.time()
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '').strip()
    if not key:
        return {'ok': False, 'key': '', 'error': '缺少曲目 key', 'n_lines': 0, 'message': '缺少曲目 key'}
    item['key'] = key
    import lyrics as lyr
    try:
        cur = lyr._read_cache(key)
    except Exception:
        cur = None
    locked, lpath, lmsg = _is_p0_locked(cur)
    if locked:
        return {
            'ok': True, 'key': key, 'locked': True, 'manual_preserved': True, 'path_id': lpath,
            'n_lines': len(cur.get('lines') or []), 'source': cur.get('source'),
            'match': cur.get('match'), 'message': lmsg, 'elapsed_sec': round(time.time() - t0, 2),
            'quality_decision': _q_gate.get('decision'),
        }

    import lyric_orchestrator as orch
    r = orch.get_unified_lyrics(
        item, force_refresh=bool(force_refresh), allow_local_asr=bool(allow_local_asr),
        async_asr=False, budget_sec=budget_sec, write_cache=True, on_progress=on_progress,
    )
    r = r if isinstance(r, dict) else {}
    # W74：闸门结论写入 tried（不改结果主体；返回字段 quality_decision 见下方）
    if isinstance(_q_gate.get('decision'), dict):
        try:
            _q_tried = r.get('tried')
            _q_tried = list(_q_tried) if isinstance(_q_tried, list) else []
            _q_tried.append(_quality_tried_entry(_q_gate))
            r['tried'] = _q_tried
        except Exception:
            pass
    lines = r.get('lines') if isinstance(r.get('lines'), list) else []
    n_lines = len(lines)
    path_id = str(r.get('path_id') or '')
    src = r.get('source')
    is_locked = bool(r.get('manual_preserved')) or path_id in ('P0_manual_cache', 'P0_unreliable_preserved')

    if is_locked:
        msg = '已固化/受保护的歌词未被覆盖' if path_id != 'P0_unreliable_preserved' else lmsg
    elif r.get('ok') and n_lines > 0:
        msg = '自适应生成完成：%d 行（路径 %s · 来源 %s）' % (n_lines, path_id or '-', src or '-')
    elif n_lines == 0 and (r.get('instrumental') or src in ('lyrics_unreliable', 'meme_unreliable') or r.get('ok')):
        msg = '已安全判定无可靠人声歌词，未强行填词（宁缺勿错）'
    else:
        msg = '本次未产出歌词：%s' % str(r.get('error') or '候选均未通过可靠性校验')[:90]

    auto_info = r.get('auto_policy') if isinstance(r.get('auto_policy'), dict) else None
    if auto_info is None and pin_pid:
        with _PIN_LOCK:
            ent = _PIN_RESULT.get(key)
            if ent and time.time() - float(ent.get('ts') or 0) < 600.0:
                auto_info = ent.get('brief')
    if auto_info is None:
        # 从 tried 钩子中补取自适应择优摘要（P4 对齐路径自身不携带 rr['auto_policy']）
        for t in (r.get('tried') or []):
            if isinstance(t, dict) and t.get('stage') in ('P2_adaptive_policy', 'P2_pinned_model'):
                auto_info = {'hook_stage': t.get('stage'), 'hook_ok': t.get('ok'), 'hook_reason': t.get('reason')}
                break
    return {
        'ok': bool(r.get('ok')), 'key': key, 'locked': is_locked,
        'manual_preserved': bool(r.get('manual_preserved')),
        'path_id': path_id, 'n_lines': n_lines, 'source': src,
        'match': r.get('match'), 'message': msg,
        'instrumental': bool(r.get('instrumental')),
        'auto_policy': auto_info,
        'cancelled': bool(r.get('cancelled')),
        'error': (str(r.get('error'))[:120] if r.get('error') and not (r.get('ok') and n_lines > 0) else None),
        'elapsed_sec': round(time.time() - t0, 2),
        'quality_decision': _q_gate.get('decision'),
    }


def _prune_jobs_locked():
    while len(_JOBS) > _JOBS_MAX:
        try:
            k0 = next(iter(_JOBS))
        except StopIteration:
            break
        j0 = _JOBS.get(k0) or {}
        if j0.get('status') == 'running':
            # 跳过仍在运行的任务，找下一个可清理的
            nxt = None
            for kk, vv in _JOBS.items():
                if vv.get('status') != 'running':
                    nxt = kk
                    break
            if nxt is None:
                break
            k0 = nxt
        _JOBS.pop(k0, None)


def start_oneclick_job(item: Dict[str, Any], force_refresh: bool = True, allow_local_asr: bool = True,
                       budget_sec: float = 110.0) -> Dict[str, Any]:
    """启动（或复用同 key 正在运行的）一键自适应生成后台任务。立即返回不阻塞 HTTP。"""
    item = dict(item or {})
    key = str(item.get('key') or item.get('bvid') or '').strip()
    if not key:
        return {'ok': False, 'error': '缺少曲目 key'}
    # W74：一键任务入口先过质量策略闸门（off / visible_only 明确不可见 / 游戏重流程延期 → 不建任务、不起线程）
    _q_gate = _quality_gate_for_auto(item, None, force_refresh=bool(force_refresh), entry='start_oneclick_job')
    if _q_gate.get('skip'):
        _q_res = _quality_skip_result(_q_gate, key=key)
        return {'ok': False, 'started': False, 'skipped': True, 'reason': _q_res['reason'],
                'compute': False, 'job_id': '', 'key': key, 'status': 'skipped',
                'message': _q_res['message'], 'result': _q_res,
                'quality_decision': _q_gate.get('decision')}
    with _JOBS_LOCK:
        old_jid = _JOBS_BY_KEY.get(key)
        if old_jid and old_jid in _JOBS and _JOBS[old_jid].get('status') == 'running':
            return {'ok': True, 'started': False, 'deduped': True, 'job_id': old_jid, 'key': key}

    # 同步预检 P0 锁：锁定曲目直接落一条已完成任务，毫秒级反馈，不占线程跑流程
    try:
        import lyrics as lyr
        cur = lyr._read_cache(key)
    except Exception:
        cur = None
    locked, lpath, lmsg = _is_p0_locked(cur)
    now = time.time()
    jid = 'aj%d_%d' % (int(now * 1000), os.getpid() % 100000)
    job = {
        'job_id': jid, 'key': key, 'title': str(item.get('title') or '')[:80],
        'status': 'done' if locked else 'running',
        'created_ts': round(now, 3), 'updated_ts': round(now, 3),
        'result': None, 'progress': ('受保护跳过' if locked else '已排队，准备自适应生成'),
        'progress_pct': (100.0 if locked else 2.0),
    }
    if locked:
        job['result'] = {
            'ok': True, 'key': key, 'locked': True, 'manual_preserved': True, 'path_id': lpath,
            'n_lines': len(cur.get('lines') or []), 'source': cur.get('source'),
            'match': cur.get('match'), 'message': lmsg, 'elapsed_sec': 0.0,
        }
    with _JOBS_LOCK:
        _JOBS[jid] = job
        _JOBS_BY_KEY[key] = jid
        _prune_jobs_locked()

    if locked:
        return {'ok': True, 'started': True, 'job_id': jid, 'key': key, 'locked': True,
                'status': 'done', 'result': job['result']}

    def _run():
        def _prog(stage, pct):
            with _JOBS_LOCK:
                jb = _JOBS.get(jid)
                if jb is not None:
                    jb['progress'] = str(stage or '')[:60]
                    jb['progress_pct'] = round(float(pct or 0), 1)
                    jb['updated_ts'] = round(time.time(), 3)
        try:
            res = run_item_auto(item, force_refresh=force_refresh, allow_local_asr=allow_local_asr,
                                budget_sec=budget_sec, on_progress=_prog)
            with _JOBS_LOCK:
                jb = _JOBS.get(jid)
                if jb is not None:
                    jb['status'] = 'done'
                    jb['result'] = res
                    jb['progress'] = str(res.get('message') or '完成')[:80]
                    jb['progress_pct'] = 100.0
                    jb['updated_ts'] = round(time.time(), 3)
        except Exception as e:
            with _JOBS_LOCK:
                jb = _JOBS.get(jid)
                if jb is not None:
                    jb['status'] = 'error'
                    jb['result'] = {'ok': False, 'key': key, 'error': str(e)[:120],
                                    'message': '自适应生成异常：%s' % str(e)[:80]}
                    jb['updated_ts'] = round(time.time(), 3)

    th = threading.Thread(target=_run, name='lyric-auto-oneclick-%s' % key[:24], daemon=True)
    th.start()
    return {'ok': True, 'started': True, 'job_id': jid, 'key': key, 'status': 'running'}


def get_job(job_id: str = '', key: str = '') -> Optional[Dict[str, Any]]:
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
        # 深拷贝出安全摘要（result 本身只含摘要字段）
        import json as _json
        return _json.loads(_json.dumps(jb, ensure_ascii=False))


def get_policy_status_snapshot(force: bool = False) -> Dict[str, Any]:
    """非阻塞 stale-while-revalidate 获取策略状态快照（首次同步生成，之后后台刷新，避免 HTTP 卡 6s 探活）。"""
    import lyric_auto_policy as lap
    now = time.time()
    need_sync = _STATUS_CACHE['data'] is None or force
    with _JOBS_LOCK:
        data = _STATUS_CACHE['data']
        fresh = data is not None and (now - float(_STATUS_CACHE['ts'] or 0.0)) < _STATUS_CACHE_TTL
        if not fresh and data is not None and not _STATUS_CACHE['refreshing']:
            _STATUS_CACHE['refreshing'] = True
            def _bg():
                try:
                    d = lap.get_status(force_probe=False)
                    with _JOBS_LOCK:
                        _STATUS_CACHE['data'] = d
                        _STATUS_CACHE['ts'] = time.time()
                except Exception:
                    pass
                finally:
                    with _JOBS_LOCK:
                        _STATUS_CACHE['refreshing'] = False
            threading.Thread(target=_bg, name='lyric-auto-status-refresh', daemon=True).start()

    if need_sync or data is None:
        d = lap.get_status(force_probe=bool(force))
        with _JOBS_LOCK:
            _STATUS_CACHE['data'] = d
            _STATUS_CACHE['ts'] = time.time()
        data = d
    out = dict(data)
    out['cache_age_sec'] = round(time.time() - float(_STATUS_CACHE['ts'] or now), 2)
    return out
