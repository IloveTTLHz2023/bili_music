# -*- coding: utf-8 -*-
"""lyric_asr_autoswitch.py —— W52：「B站云字幕（必剪在线 bcut）↔ 本地全 ASR」自动切换兜底。

用途：
  当平台原声字幕/多平台官方 LRC/缓存重打轴/本地对齐都没产出可靠歌词时，
  生产自动管线（lyric_orchestrator.run_auto_pipeline）在收尾前自动尝试这两条「全曲语音识别」路径，
  并按可用性与结果质量自动切换：
    1) B站云字幕（在线，必剪云识别，约十几秒、不占 GPU）：先查缓存，未生成则后台发起并等待（有超时）；
    2) 本地全 ASR（faster-whisper 全曲识别，走本机 GPU/CPU）：云字幕不可用/失败/疑似日语歌/剩余时间不足时兜底；
    3) 若云字幕仍在进行中但本次已等不及，返回 cloud_pending=True，由前端既有轮询在完成后自动升级为云字幕。

开关（环境变量，均为可选）：
  BM_ASR_AUTOSWITCH=0        关闭本自动切换（默认 1 开启）
  BM_DISABLE_CLOUD_ASR=1     关闭云字幕路径（只保留本地全 ASR）
  BM_ASR_SWITCH_CLOUD_WAIT   单次等待云字幕的最长秒数（默认 30）
  BM_ASR_SWITCH_LOCAL_MIN    剩余预算低于该秒数时不再新起本地全 ASR（默认 8）

只读/只调用既有歌词与 ASR 接口，不写库文件、不改用户锁定缓存；异常一律吞掉返回 None，绝不打断原链路。
"""
from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional

_CLOUD_WAIT_DEF = 30.0
_LOCAL_MIN_DEF = 8.0


def enabled() -> bool:
    s = str(os.environ.get('BM_ASR_AUTOSWITCH', '1') or '1').strip().lower()
    return s not in ('0', 'false', 'no', 'off')


def cloud_enabled() -> bool:
    s = str(os.environ.get('BM_DISABLE_CLOUD_ASR', '0') or '0').strip().lower()
    return s not in ('1', 'true', 'yes')


def _fenv(name: str, default: float) -> float:
    try:
        v = float(os.environ.get(name) or default)
        return v if v > 0 else default
    except Exception:
        return default


def _log(msg: str) -> None:
    try:
        import app
        app.log('[asr_autoswitch] ' + str(msg)[:200])
    except Exception:
        pass


def _cancelled(ctx) -> bool:
    try:
        return bool(ctx is not None and ctx.is_cancelled())
    except Exception:
        return False


def _cloud_cached_result(item: Dict[str, Any], key: str):
    """读取已缓存的云字幕结果并构造歌词 dict（不触发网络/转写）。"""
    try:
        import cloud_asr as cmod
        cr = cmod.read_result(key)
        if not cr or len(cr.get('lines') or []) < 4:
            return None
    except Exception:
        return None
    try:
        import lyrics as lyr
        res = lyr._prov_bcut(item, [])
    except Exception:
        res = None
    if not isinstance(res, dict) or not res.get('ok') or len(res.get('lines') or []) < 4:
        return None
    res = dict(res)
    res['source_name'] = 'B站云字幕（在线自动切换）'
    res['match'] = res.get('match') or '必剪云端实时识别'
    res['asr_fallback'] = True
    res['time_ok'] = True
    res['has_time'] = True
    res['autoswitch'] = 'cloud_bcut'
    return res


def _kick_cloud(item: Dict[str, Any], key: str, tried: List[Dict[str, Any]]):
    """发起云字幕任务（本模块已做资格校验，故可绕过旧默认关闭策略）。返回 (state, kicked)。"""
    try:
        import cloud_asr as cmod
    except Exception as e:
        tried.append({'stage': 'P6_cloud_asr_auto', 'ok': False, 'reason': '云字幕模块不可用：%s' % str(e)[:60]})
        return 'unavailable', False
    st = {}
    try:
        st = cmod.status(key) or {}
    except Exception:
        st = {}
    state = str(st.get('state') or '')
    if state in ('done', 'error'):
        return state, False
    if state in getattr(cmod, 'ACTIVE_STATES', ('queued', 'extracting', 'uploading', 'recognizing')):
        return state, False
    try:
        r = cmod.start(item, force=False, priority=1)
        if isinstance(r, dict) and (r.get('skipped') or r.get('state') == 'skipped'):
            # 旧任务策略默认关闭自动云识别：本模块已通过 auto_eligible 校验，按当前曲手动级发起
            r = cmod.start(item, force=True, priority=0)
        stt = str((r or {}).get('state') or '')
        kicked = stt in getattr(cmod, 'ACTIVE_STATES', ('queued', 'extracting', 'uploading', 'recognizing'))
        if kicked:
            tried.append({'stage': 'P6_cloud_asr_auto', 'source': 'bcut', 'ok': True,
                          'reason': '已发起 B站云字幕在线识别（state=%s）' % stt})
        else:
            tried.append({'stage': 'P6_cloud_asr_auto', 'source': 'bcut', 'ok': False,
                          'reason': '云字幕未启动：%s' % str((r or {}).get('error') or stt or '未知')[:80]})
        return stt or 'idle', kicked
    except Exception as e:
        tried.append({'stage': 'P6_cloud_asr_auto', 'source': 'bcut', 'ok': False,
                      'reason': '云字幕发起异常：%s' % str(e)[:80]})
        return 'error', False


def _wait_cloud(item: Dict[str, Any], key: str, timeout: float, ctx):
    """等待云字幕完成；返回 (res_or_None, final_state, still_active)。"""
    try:
        import cloud_asr as cmod
    except Exception:
        return None, 'unavailable', False
    active = getattr(cmod, 'ACTIVE_STATES', ('queued', 'extracting', 'uploading', 'recognizing'))
    t0 = time.time()
    last_state = ''
    while True:
        if _cancelled(ctx):
            return None, 'cancelled', False
        try:
            st = cmod.status(key) or {}
        except Exception:
            st = {}
        state = str(st.get('state') or '')
        last_state = state
        if state == 'done':
            return _cloud_cached_result(item, key), 'done', False
        if state == 'error':
            return None, 'error', False
        if time.time() - t0 >= timeout:
            return None, last_state or 'timeout', (state in active)
        time.sleep(0.7)


def _run_local_asr(item: Dict[str, Any], key: str, ctx, timeout: float,
                   asr_max_sec: int, asr_rebuild: bool, tried: List[Dict[str, Any]]):
    """跑本地全曲 ASR 并构造歌词 dict；失败返回 None。"""
    try:
        import lyrics as lyr
        import lyric_task_manager as tm
    except Exception as e:
        tried.append({'stage': 'P6_local_asr_auto', 'ok': False, 'reason': '模块不可用：%s' % str(e)[:60]})
        return None
    t0 = time.time()
    asr_res, err = None, None
    try:
        asr_res, err = tm.run_daemon(
            lambda: lyr._fast_local_asr(item, lang=None, rebuild=bool(asr_rebuild),
                                        max_sec=int(asr_max_sec or 0), manual=True),
            timeout=max(8.0, float(timeout)), ctx=ctx)
    except Exception as e:
        err = e
    if _cancelled(ctx):
        return None
    raw_lines = (asr_res or {}).get('lines') or [] if isinstance(asr_res, dict) else []
    if not (isinstance(asr_res, dict) and asr_res.get('ok')) or len(raw_lines) < 4:
        tried.append({'stage': 'P6_local_asr_auto', 'ok': False,
                      'reason': ('本地全 ASR 超时(>%.0fs)' % timeout if isinstance(err, TimeoutError)
                                 else '本地全 ASR 无有效人声行：%s' % str((asr_res or {}).get('error') if isinstance(asr_res, dict) else err)[:70]),
                      'ms': round((time.time() - t0) * 1000)})
        return None
    try:
        dur = lyr._it_dur(item)
        clean = lyr._asr_lines_to_lyrics(raw_lines, dur, lang=(asr_res.get('lang') or ''))
        if len(clean) < 4:
            tried.append({'stage': 'P6_local_asr_auto', 'ok': False,
                          'reason': '本地全 ASR 清洗后有效行不足（%d 行）' % len(clean),
                          'ms': round((time.time() - t0) * 1000)})
            return None
        res = lyr._asr_lyric_result(item, asr_res)
        res = dict(res)
        res['source_name'] = '本机 ASR 字幕（自动切换兜底）'
        res['asr_fallback'] = True
        res['autoswitch'] = 'local_asr'
        res['time_ok'] = True
        res['has_time'] = True
        tried.append({'stage': 'P6_local_asr_auto', 'ok': True,
                      'reason': '采用本地全 ASR 原句 %d 行' % len(clean),
                      'ms': round((time.time() - t0) * 1000)})
        return res
    except Exception as e:
        tried.append({'stage': 'P6_local_asr_auto', 'ok': False,
                      'reason': '本地全 ASR 结果整理异常：%s' % str(e)[:70]})
        return None


def run_auto_switch(item: Dict[str, Any], key: str, dur: float, deadline: float, ctx=None,
                    allow_local_asr: bool = False, asr_block: bool = False, local_tried: bool = False,
                    inst_like: bool = False, exclude: Optional[set] = None,
                    asr_timeout: float = 60.0, asr_max_dur: float = 600.0, asr_max_sec: int = 0,
                    asr_rebuild: bool = False, tried: Optional[List[Dict[str, Any]]] = None,
                    cloud_wait_cap: Optional[float] = None) -> Dict[str, Any]:
    """平台路径失败后的「B站云字幕 ↔ 本地全 ASR」自动切换。

    返回 {'res': dict|None, 'path_id': str, 'cloud_pending': bool}；tried 由调用方传入并原地追加。
    """
    tried = tried if isinstance(tried, list) else []
    out = {'res': None, 'path_id': '', 'cloud_pending': False}
    if not enabled():
        return out
    try:
        import cloud_asr as cmod
        import lyrics as lyr
    except Exception:
        return out
    exclude = set(exclude or ())

    # ---------------- 1) B站云字幕（在线 bcut） ----------------
    cloud_eligible = False
    cloud_why = ''
    if cloud_enabled() and ('bcut' not in exclude):
        try:
            ok_e, cloud_why = cmod.auto_eligible(item)
            cloud_eligible = bool(ok_e)
        except Exception as e:
            cloud_eligible = False
            cloud_why = '资格校验异常：%s' % str(e)[:60]
    if cloud_eligible:
        # 1a) 已有缓存结果 → 直接采用（零等待）
        cached_res = _cloud_cached_result(item, key)
        if cached_res is not None:
            tried.append({'stage': 'P6_cloud_asr_cache', 'source': 'bcut', 'ok': True,
                          'reason': '命中已生成的 B站云字幕 %d 行' % len(cached_res.get('lines') or [])})
            out['res'] = cached_res
            out['path_id'] = 'P6_cloud_asr_cache'
            return out
        # 1b) 发起并等待（有界）
        now = time.time()
        remain = max(0.0, float(deadline or now) + 5.0 - now)
        st_before = ''
        try:
            st_before = str((cmod.status(key) or {}).get('state') or '')
        except Exception:
            st_before = ''
        kicked = False
        if st_before not in ('done', 'error'):
            _, kicked = _kick_cloud(item, key, tried)
        if _cancelled(ctx):
            return out
        wait_cap = _fenv('BM_ASR_SWITCH_CLOUD_WAIT', _CLOUD_WAIT_DEF)
        if cloud_wait_cap is not None:
            wait_cap = min(wait_cap, max(0.0, float(cloud_wait_cap)))
        wait_sec = min(wait_cap, remain)
        if wait_sec >= 3.0:
            res_c, fstate, still_active = _wait_cloud(item, key, wait_sec, ctx)
            if res_c is not None:
                tried.append({'stage': 'P6_cloud_asr_auto', 'source': 'bcut', 'ok': True,
                              'reason': 'B站云字幕在线识别完成，采用 %d 行' % len(res_c.get('lines') or [])})
                out['res'] = res_c
                out['path_id'] = 'P6_cloud_asr_auto'
                return out
            out['cloud_pending'] = bool(still_active)
            if fstate == 'error':
                tried.append({'stage': 'P6_cloud_asr_auto', 'source': 'bcut', 'ok': False,
                              'reason': '云字幕识别失败或未识别到唱词'})
        else:
            # 剩余预算不足等待：保持后台进行，前端完成后再自动升级
            try:
                out['cloud_pending'] = str((cmod.status(key) or {}).get('state') or '') in getattr(
                    cmod, 'ACTIVE_STATES', ('queued', 'extracting', 'uploading', 'recognizing'))
            except Exception:
                out['cloud_pending'] = bool(kicked)
    elif cloud_enabled():
        tried.append({'stage': 'P6_cloud_asr_auto', 'source': 'bcut', 'ok': False,
                      'reason': '云字幕自动切换跳过：%s' % (cloud_why or '不满足资格')})

    # ---------------- 2) 本地全 ASR（云不可用/失败时切换） ----------------
    if _cancelled(ctx):
        return out
    if out['res'] is None and not local_tried:
        local_min = _fenv('BM_ASR_SWITCH_LOCAL_MIN', _LOCAL_MIN_DEF)
        now = time.time()
        remain = max(0.0, float(deadline or now) + 5.0 - now)
        # W111：尊重调用方 allow_local_asr（默认前端裸 GET 传 False，原代码漏检导致关闭本地 ASR 时仍偷跑 30~60s GPU 识别）
        can_local = bool(allow_local_asr) and (not asr_block) and (not inst_like) and (not dur or float(dur) <= float(asr_max_dur))
        if ('asr' in exclude and 'asr_local' in exclude):
            can_local = False
        if can_local and remain >= local_min:
            res_l = _run_local_asr(item, key, ctx, min(float(asr_timeout or 60.0), max(10.0, remain)),
                                   asr_max_sec, asr_rebuild, tried)
            if res_l is not None:
                out['res'] = res_l
                out['path_id'] = 'P6_local_asr_auto'
                return out
        elif can_local:
            tried.append({'stage': 'P6_local_asr_auto', 'ok': False,
                          'reason': '剩余预算不足（%.0fs < %.0fs），跳过本地全 ASR 自动切换' % (remain, local_min)})
    return out
