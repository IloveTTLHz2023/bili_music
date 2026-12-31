# -*- coding: utf-8 -*-
"""闲时字幕预生成队列管理器。

目标：听歌/看长视频（全专辑、混剪、串烧）时，提前在显卡空闲时为接下来要播的队列生成好本地字幕。
安全准则：
- 单后台 daemon 调度线程，严格串行；所有本地 ASR 均经 moni_log.gpu_slot 全局唯一槽位执行。
- 先查本地歌词缓存（合格带时间轴且版本匹配直接跳过，绝不重烧 GPU）；先走 get_lyrics 匹配曲库/平台字幕，
  确实没有再调 _fast_local_asr 本地识别并写入标准缓存。
- 显卡利用率 >80% 或已有手动 GPU 识别任务时主动 busy_wait 让路；任务间强制 5 秒冷却缓冲。
- 队列与开关原子持久化到 <监控目录>/pregen_queue.json，重启不丢待办。
"""
import collections
import json
import os
import threading
import time

import moni_log

INTER_TASK_COOLDOWN = 5.0        # 任务间强制冷却（在 4~6 秒区间内）
BUSY_GPU_PCT = 80.0              # 高于该显卡利用率主动让路
MAX_ASR_SEC = 1800               # 单首本地识别最长处理秒数上限，防止超长合集失控

_LOCK = threading.RLock()
_WAKE = threading.Event()

# 持久化状态
_PSTATE = {'keys': [], 'enabled': True, 'updated_ts': 0.0, 'completed_total': 0}
_TITLES = {}

# 会话内运行状态（不持久化）
_PAUSED = False
_CURRENT_KEY = ''
_DONE_KEYS = set()
_DONE_TODAY = collections.deque(maxlen=20)
_RUN = {
    'state': 'idle',      # idle / running / paused / busy_wait
    'cur_key': '',
    'cur_name': '',
    'stage': '',
    'pct': 0.0,
    'message': '闲时字幕预生成就绪，等待同步播放队列',
    'yield_reason': '',    # '' / manual / foreground：W15-B 让位原因（前台歌词任务优先于后台预生成）
}

_SCHED_STARTED = False


def _priority_pending(cur_key=None):
    """W15-B：是否存在高于后台预生成的前台/手动优先任务（当前播放曲歌词识别或手动生成字幕）。"""
    try:
        import smart_lyric as _sm_pp
    except Exception:
        return False
    try:
        if _sm_pp.manual_priority_pending(cur_key):
            return True
    except Exception:
        pass
    try:
        fn = getattr(_sm_pp, 'foreground_priority_pending', None)
        if callable(fn) and fn(cur_key):
            return True
    except Exception:
        pass
    return False


def _manual_pending(cur_key=None):
    """仅手动任务（兼容旧测试/旧版 smart_lyric 桩模块缺 foreground_priority_pending 的情况）。"""
    try:
        import smart_lyric as _sm_mp
        return bool(_sm_mp.manual_priority_pending(cur_key))
    except Exception:
        return False


def _queue_file():
    return os.path.join(moni_log.monitor_dir(), 'pregen_queue.json')


def _lyr():
    import lyrics as _l
    return _l


def _app():
    import app as _a
    return _a


def _save_locked():
    try:
        d = _queue_file()
        os.makedirs(os.path.dirname(d), exist_ok=True)
        payload = {
            'keys': list(_PSTATE['keys']),
            'enabled': bool(_PSTATE['enabled']),
            'updated_ts': time.time(),
            'titles': dict(list(_TITLES.items())[-600:]),
            'completed_total': int(_PSTATE.get('completed_total') or 0),
        }
        _PSTATE['updated_ts'] = payload['updated_ts']
        tmp = '%s.tmp.%d' % (d, os.getpid())
        with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
            json.dump(payload, f, ensure_ascii=False)
        os.replace(tmp, d)
    except Exception as e:
        try:
            moni_log.log_event('sys', '预生成队列保存失败', detail=str(e)[:120], status='error')
        except Exception:
            pass


def _load_state():
    try:
        p = _queue_file()
        if not os.path.isfile(p):
            return
        with open(p, 'r', encoding='utf-8') as f:
            j = json.load(f)
        if not isinstance(j, dict):
            return
        ks = []
        for k in j.get('keys') or []:
            s = str(k or '').strip()
            if s and s not in ks:
                ks.append(s)
        _PSTATE['keys'] = ks[:200]
        if 'enabled' in j:
            _PSTATE['enabled'] = bool(j.get('enabled'))
        _PSTATE['completed_total'] = int(j.get('completed_total') or 0)
        ts = j.get('titles')
        if isinstance(ts, dict):
            for k, v in ts.items():
                _TITLES[str(k)] = str(v or '')
    except Exception:
        pass


def _good_cache(cur, lyrmod=None):
    """判断缓存是否为可直接复用的高质量已核验字幕（未核验曲库缓存交给智能引擎核验升级）。"""
    try:
        import smart_lyric as _sm
        return bool(_sm.is_reusable_cache(cur, item=None, include_verified_flag=True))
    except Exception:
        if not isinstance(cur, dict) or not cur.get('ok') or not cur.get('lines'):
            return False
        if cur.get('manual_aligned') or cur.get('smart_verified'):
            return True
        return bool(cur.get('has_time', True) and cur.get('time_ok', True))


def _resolve_item(key):
    try:
        a = _app()
        return a.find_item(key) or a.item_from_bvid(key)
    except Exception:
        return None


def _quality_pregen_gate(k=None, item=None, signals=None):
    """W74 质量策略闸门（预生成薄封装）：透传 lyric_auto_prod._quality_gate_for_auto；异常一律放行（旧行为）。"""
    try:
        import lyric_auto_prod as _lap_pg
    except Exception:
        return {'enforce': False, 'skip': False, 'allow': True, 'reason': '', 'decision': None}
    sig = dict(signals or {}) if isinstance(signals, dict) else {}
    if item is None and k:
        try:
            item = _resolve_item(k)
        except Exception:
            item = None
    try:
        g = _lap_pg._quality_gate_for_auto(item if isinstance(item, dict) else {}, sig,
                                           entry=str(sig.get('entry') or 'pre_gen'))
        return g if isinstance(g, dict) else {'enforce': False, 'skip': False, 'allow': True}
    except Exception as e:
        return {'enforce': False, 'skip': False, 'allow': True, 'reason': '', 'decision': None,
                'error': 'pregen_gate_exception:%s' % str(e)[:80]}


def pregen_status():
    with _LOCK:
        q = []
        if _RUN.get('cur_key'):
            q.append({
                'key': _RUN['cur_key'],
                'title': _RUN.get('cur_name') or _TITLES.get(_RUN['cur_key'], _RUN['cur_key']),
                'status': 'running',
            })
        for k in list(_PSTATE['keys']):
            if len(q) >= 30:
                break
            if k == _RUN.get('cur_key'):
                continue
            q.append({'key': k, 'title': _TITLES.get(k) or k, 'status': 'pending'})
        try:
            import play_modes as _pm_st
            _pmode = _pm_st.get_mode()
        except Exception:
            _pmode = 'normal'
        _mpause = (_pmode != 'ktv')
        _st_out = str(_RUN.get('state') or 'idle')
        _stage_out = str(_RUN.get('stage') or '')
        _msg_out = str(_RUN.get('message') or '')
        if _mpause and not _RUN.get('cur_key'):
            _stage_out = '非 K歌模式，后台字幕预生成已自动暂停省显卡'
            _msg_out = '当前非 K歌火力全开字幕模式，后台自动字幕 GPU 任务已暂停（切到 KTV 自动恢复；手动点「生成字幕」仍可用）'
        return {
            'enabled': bool(_PSTATE['enabled']),
            'state': _st_out,
            'cur_key': str(_RUN.get('cur_key') or ''),
            'cur_name': str(_RUN.get('cur_name') or ''),
            'stage': _stage_out,
            'pct': round(float(_RUN.get('pct') or 0.0), 1),
            'queue': q,
            'done_today': list(_DONE_TODAY)[:20],
            'completed_total': int(_PSTATE.get('completed_total') or 0),
            'message': _msg_out,
            'paused': bool(_PAUSED or _mpause),
            'manual_paused': bool(_PAUSED),
            'play_mode': _pmode,
            'mode_paused': _mpause,
            'yield_reason': str(_RUN.get('yield_reason') or ''),
            'foreground_yield': bool(_RUN.get('yield_reason') == 'foreground' and _RUN.get('state') == 'busy_wait'),
        }


def sync_queue(keys, titles=None, current_key=None, visible=None, gaming=None):
    """同步播放队列：当前播放曲永远排第 1 位优先；切歌立即重排并下沉/清理旧顺序非当前待办。

    W74：支持可选显式信号 visible/gaming（bool，来自 /api/pregen/sync 请求体）；不传=未知（不猜不可见，旧行为）。
    """
    global _CURRENT_KEY
    clean = []
    for k in (keys or [])[:200]:
        s = str(k or '').strip()
        if s and s not in clean:
            clean.append(s)
    ck = str(current_key or '').strip() or (clean[0] if clean else '')
    if ck and ck not in clean:
        clean.insert(0, ck)
    # W74：质量策略闸门（后台队列预取）：off 不入队；visible_only 且明确不可见不入队；always 正常；异常回退旧行为
    _q_sig = {'entry': 'pregen_sync', 'background': True}
    if isinstance(visible, bool):
        _q_sig['visible'] = visible
    if isinstance(gaming, bool):
        _q_sig['gaming'] = gaming
    _q_gate = _quality_pregen_gate(None, None, _q_sig)
    if isinstance(_q_gate, dict) and _q_gate.get('skip'):
        with _LOCK:
            _CURRENT_KEY = ck
            _PSTATE['keys'] = []   # 不入队：清空待办，避免策略恢复后旧队列突然开跑
            _q_msg = '质量策略：%s，已忽略 %d 首预生成队列（不入队、不执行）' % (
                str(_q_gate.get('message') or _q_gate.get('reason') or 'policy_skip'), len(clean))
            if not _RUN.get('cur_key'):
                _RUN.update({'state': 'idle', 'stage': '质量策略跳过：%s' % str(_q_gate.get('reason') or 'policy_skip'),
                             'pct': 0.0, 'message': _q_msg})
            else:
                _RUN['message'] = _q_msg
            _save_locked()
        try:
            if ck:
                import smart_lyric as _sm_cur_q
                _sm_cur_q.set_current_key(ck)
        except Exception:
            pass
        d = pregen_status()
        d.update({'ok': False, 'skipped': True, 'reason': str(_q_gate.get('reason') or ''),
                  'compute': False, 'quality_decision': _q_gate.get('decision')})
        return d
    with _LOCK:
        prev_ck = _CURRENT_KEY
        _CURRENT_KEY = ck
        if isinstance(titles, dict):
            for k, v in titles.items():
                ks = str(k or '').strip()
                if ks and v:
                    _TITLES[ks] = str(v)[:200]
        run_cur = _RUN.get('cur_key') or ''
        # 切回之前失败过的当前曲时允许重试一次
        if ck and prev_ck != ck:
            _DONE_KEYS.discard(ck)
        ordered = []
        if ck and ck != run_cur:
            ordered.append(ck)
        # 只保留新队列里的其它待办，旧播放顺序的残留待办自然清理/下沉
        for k in clean:
            if k == ck or k == run_cur or k in _DONE_KEYS or k in ordered:
                continue
            ordered.append(k)
        changed = (ordered != _PSTATE['keys'])
        _PSTATE['keys'] = ordered
        if changed:
            _save_locked()
        try:
            import play_modes as _pm_sq
            _non_ktv_sq = (_pm_sq.get_mode() != 'ktv')
        except Exception:
            _non_ktv_sq = True
        if _non_ktv_sq and not run_cur:
            # 非 ktv 模式仍记录队列供后续切到 KTV 立即使用，但不显示「正在生成」误导用户
            _RUN['state'] = 'idle'
            _RUN['stage'] = '非 K歌模式，后台字幕预生成已自动暂停省显卡'
            _RUN['message'] = '已同步队列 %d 首；当前非 K歌模式，后台字幕预生成暂停（切到 KTV 模式自动提前备字幕）' % len(ordered)
        elif not _PAUSED and _PSTATE['enabled'] and not run_cur:
            if _RUN.get('state') != 'busy_wait':
                if ck:
                    _RUN['message'] = '当前曲「%s」优先核验/生成中，队列随后按新顺序执行（共 %d 首待办）' % (
                        (_TITLES.get(ck) or ck)[:26], len(ordered))
                else:
                    _RUN['message'] = '已同步播放队列：待预生成 %d 首（已有核验缓存的会自动跳过）' % len(ordered)
    try:
        if ck:
            import smart_lyric as _sm_cur
            _sm_cur.set_current_key(ck)
    except Exception:
        pass
    _WAKE.set()
    d = pregen_status()
    d['ok'] = True
    return d


def prune_pending(keep_key=None, exclude_keys=None):
    """切歌/刷新时裁剪闲时预生成待办：剔除旧歌，只保留 keep_key/exclude_keys，不改变用户暂停/开关状态。"""
    keep = set(str(k) for k in (exclude_keys or ()) if k)
    if keep_key:
        keep.add(str(keep_key))
    removed = []
    with _LOCK:
        old = list(_PSTATE.get('keys') or [])
        new_list = [k for k in old if k in keep]
        removed = [k for k in old if k not in keep]
        if removed:
            _PSTATE['keys'] = new_list
            try:
                _save_locked()
            except Exception:
                pass
    if removed:
        try:
            _WAKE.set()
        except Exception:
            pass
    return {'ok': True, 'removed': removed, 'kept': list(_PSTATE.get('keys') or []), 'paused': bool(_PAUSED)}


def cancel_tasks(keys=None, exclude_keys=None, reason='cancel'):
    """统一取消钩子（供 lyric_task_manager 调用）：
    - 从待预生成队列剔除被取消 key（keys=None 表示全部，exclude_keys 保护当前播放曲）；
    - 若当前正在预生成的条目也在被取消范围内，立即触发 smart_lyric 取消并使其逻辑占用让位（不强抢持锁，子进程由 should_abort 协作杀掉）；
    - 保持用户原有暂停/自动开关状态不变。
    返回包含 cancelled_keys 的字典（闭环取消证据）。"""
    global _PAUSED
    ex = set(str(k) for k in (exclude_keys or ()) if k)
    tset = set(str(k) for k in (keys or []) if k) - ex
    removed = []
    cur_running = ''
    cancelled_keys = set()
    with _LOCK:
        old = list(_PSTATE.get('keys') or [])
        if keys is None:
            new_list = [k for k in old if k in ex]
            removed = [k for k in old if k not in ex]
            hit_all = True
        else:
            new_list = [k for k in old if k not in tset]
            removed = [k for k in old if k in tset]
            hit_all = False
        cancelled_keys.update(removed)
        _PSTATE['keys'] = new_list
        cur_running = str(_RUN.get('cur_key') or '')
        if cur_running and cur_running not in ex and (hit_all or cur_running in tset):
            cancelled_keys.add(cur_running)
            _RUN['message'] = '预生成任务已取消（%s）' % str(reason or 'cancel')[:40]
        try:
            _save_locked()
        except Exception:
            pass
    if cur_running and cur_running in cancelled_keys:
        try:
            import smart_lyric as _sm_c
            if hasattr(_sm_c, 'cancel_tasks'):
                _sm_c.cancel_tasks(keys={cur_running}, exclude_keys=ex, reason=reason)
        except Exception:
            pass
        try:
            import lyric_task_manager as _tm_pg
            _tm_pg.bump_gen(cur_running)
            with _tm_pg._LOCK:
                _tm_pg._INVALIDATED_AT[cur_running] = time.time()
        except Exception:
            pass
    _WAKE.set()
    return {'ok': True, 'cancelled_keys': sorted(cancelled_keys), 'removed': removed,
            'kept': list(_PSTATE.get('keys') or []), 'paused': bool(_PAUSED),
            'cancelled_active': bool(cur_running and cur_running in cancelled_keys)}


def control(action, key=None):
    """队列控制：start / pause / resume / clear / add_current / toggle_auto。

    W74：开启/加入类动作先过质量策略闸门（用户显式操作视为前台请求：off / 游戏重流程延期会拒绝；暂停/清空不受限）。
    """
    global _PAUSED
    act = str(action or '').strip().lower()
    k = str(key or '').strip()
    msg = ''
    _to_ktv = False
    if act in ('start', 'resume', 'add_current', 'toggle_auto'):
        _q_enable = True
        if act == 'toggle_auto':
            with _LOCK:
                _q_enable = not bool(_PSTATE.get('enabled'))
        if _q_enable:
            _q_gate = _quality_pregen_gate(k or None, None, {'entry': 'pregen_control', 'background': False})
            if isinstance(_q_gate, dict) and _q_gate.get('skip'):
                with _LOCK:
                    _RUN['stage'] = '质量策略禁止预生成'
                    _RUN['message'] = '质量策略跳过：%s（未开启预生成）' % str(
                        _q_gate.get('message') or _q_gate.get('reason') or 'policy_skip')
                d = pregen_status()
                d.update({'skipped': True, 'reason': str(_q_gate.get('reason') or ''), 'compute': False,
                          'quality_decision': _q_gate.get('decision')})
                return d
    with _LOCK:
        if act == 'start':
            _PAUSED = False
            _PSTATE['enabled'] = True
            _to_ktv = True
            if k and k != _RUN.get('cur_key'):
                _DONE_KEYS.discard(k)
                _PSTATE['keys'] = [k] + [x for x in _PSTATE['keys'] if x != k]
            msg = '已开始/继续闲时字幕预生成队列'
            _RUN['message'] = msg
            _save_locked()
        elif act == 'pause':
            _PAUSED = True
            msg = '已暂停预生成调度（当前正在跑的一首会安全完成并写入本地缓存后停止）'
            if not _RUN.get('cur_key'):
                _RUN['state'] = 'paused'
                _RUN['stage'] = '已暂停'
                _RUN['pct'] = 0.0
            _RUN['message'] = msg
        elif act == 'resume':
            _PAUSED = False
            _PSTATE['enabled'] = True
            _to_ktv = True
            msg = '已继续闲时字幕预生成（已切换到 K歌字幕火力全开模式）'
            _RUN['state'] = 'idle'
            _RUN['message'] = msg
            _save_locked()
        elif act == 'clear':
            _PSTATE['keys'] = []
            msg = '已清空待预生成队列（正在执行的一首会安全收尾，不破坏缓存文件）'
            if not _RUN.get('cur_key'):
                _RUN['state'] = 'idle'
                _RUN['stage'] = ''
                _RUN['pct'] = 0.0
            _RUN['message'] = msg
            _save_locked()
        elif act == 'add_current':
            if k:
                _DONE_KEYS.discard(k)
                if k != _RUN.get('cur_key'):
                    _PSTATE['keys'] = [k] + [x for x in _PSTATE['keys'] if x != k]
                msg = '已把当前曲目加入预生成队列首位：%s' % (_TITLES.get(k) or k)
            else:
                msg = '未提供曲目 key，请传入 key 参数或使用播放队列同步'
            _RUN['message'] = msg
            _save_locked()
        elif act == 'toggle_auto':
            _PSTATE['enabled'] = not bool(_PSTATE['enabled'])
            if _PSTATE['enabled']:
                _PAUSED = False
                _to_ktv = True
                msg = '已开启自动字幕预生成（已切换到 K歌字幕火力全开模式，串行提前备好字幕）'
            else:
                msg = '已关闭自动闲时字幕预生成'
            _RUN['message'] = msg
            if not _RUN.get('cur_key'):
                _RUN['state'] = 'idle'
            _save_locked()
        else:
            _RUN['message'] = '未知控制动作：%s' % act
            return pregen_status()

    if _to_ktv:
        # 用户显式手动开启后台预生成：同步把模式切到 ktv，保证「手动开启即生效」且配置自洽
        try:
            import play_modes as _pm_ctl
            _pm_ctl.set_mode('ktv')
        except Exception:
            pass
    moni_log.record_op('字幕预生成控制', '%s%s' % (act, (' key=' + k) if k else ''))
    if act in ('start', 'resume', 'add_current', 'toggle_auto', 'clear'):
        _WAKE.set()
    return pregen_status()


def _record_done_item(k, title, status_s, lines_n, note):
    _DONE_KEYS.add(k)
    _DONE_TODAY.appendleft({
        'key': k,
        'title': str(title or k),
        'ts': round(time.time(), 2),
        'time': time.strftime('%H:%M:%S'),
        'status': status_s,          # done / skipped / failed
        'lines': int(lines_n or 0),
        'note': str(note or ''),
    })


def _finish_ok(k, title, lines, file_paths, note, t0):
    fps = [p for p in (file_paths or []) if p]
    n = len(lines or [])
    try:
        moni_log.record_artifact('lyric', k, title, fps, lines_count=n,
                                 extra={'source': 'pregen' if '识别' in note else 'lyric',
                                        'label': '闲时预生成字幕', 'note': note})
    except Exception:
        pass
    dt_ms = (time.time() - t0) * 1000.0 if t0 else 0.0
    moni_log.log_event('lyric', '闲时预生成字幕',
                       detail='「%s」（%s）：%s，共 %d 行' % (title, k, note, n),
                       duration_ms=dt_ms, files=fps, status='ok')
    with _LOCK:
        _record_done_item(k, title, 'done', n, note)
        _PSTATE['completed_total'] = int(_PSTATE.get('completed_total') or 0) + 1
        _RUN.update({'state': 'idle', 'cur_key': '', 'cur_name': '', 'stage': '本首已完成',
                     'pct': 100.0, 'message': '已为「%s」准备好本地字幕（%d 行，已落盘）' % (title[:30], n)})
        _save_locked()


def _progress_mirror(k, stop_ev):
    """本地识别期间把 lyrics._ALIGN_JOBS 的进度同步到监控状态，不额外消耗算力。"""
    try:
        lyrmod = _lyr()
    except Exception:
        return
    while not stop_ev.wait(1.0):
        try:
            j = (getattr(lyrmod, '_ALIGN_JOBS', {}) or {}).get(k) or {}
            stg = str(j.get('stage') or '')
            pct = float(j.get('pct') or 0)
            with _LOCK:
                if _RUN.get('cur_key') == k and _RUN.get('state') == 'running':
                    if stg:
                        _RUN['stage'] = '本地 AI 字幕识别：' + stg
                    if pct > 0:
                        _RUN['pct'] = max(15.0, min(98.0, 15.0 + pct * 0.8))
        except Exception:
            pass


def _process_key(k):
    """单首预生成改由智能字幕引擎完成（内部核验缓存、音频防错配、自动选型与 GpuGuard 串行）。"""
    t0 = time.time()
    item = _resolve_item(k)
    # W74：单首入口二次闸门（后台常驻预取语义 background=True）：off / visible_only 明确不可见 / 游戏重流程延期 → 不调用智能引擎/ASR
    _q_gate = _quality_pregen_gate(k, item if isinstance(item, dict) else None,
                                   {'entry': 'pregen_process', 'background': True})
    if isinstance(_q_gate, dict) and _q_gate.get('skip'):
        with _LOCK:
            _record_done_item(k, _TITLES.get(k) or k, 'skipped', 0,
                              '质量策略跳过：%s' % str(_q_gate.get('reason') or 'policy_skip'))
            _RUN.update({'state': 'idle', 'cur_key': '', 'cur_name': '', 'stage': '质量策略跳过', 'pct': 0.0,
                         'message': '质量策略跳过预生成：%s' % str(
                             _q_gate.get('message') or _q_gate.get('reason') or 'policy_skip')})
            _save_locked()
        return
    if not item:
        with _LOCK:
            _record_done_item(k, _TITLES.get(k) or k, 'skipped', 0, '本地曲库与视频信息中未找到该 key')
            _RUN.update({'state': 'idle', 'cur_key': '', 'cur_name': '', 'message': '跳过未找到信息的条目 %s' % k})
            _save_locked()
        return
    title = str(item.get('title') or _TITLES.get(k) or k)
    with _LOCK:
        _TITLES[k] = title[:200]
        _RUN.update({'state': 'running', 'cur_key': k, 'cur_name': title,
                     'stage': '智能字幕引擎分析中…', 'pct': 4.0,
                     'message': '智能字幕引擎正在为「%s」自动选型、核验并生成字幕' % title[:32]})

    import smart_lyric as _sm
    try:
        scfg = _sm.get_cfg()
    except Exception:
        scfg = {'budget': 'balanced'}
    budget = str(scfg.get('budget') or 'balanced')

    # W79-LyrTool：后台闲时预生成不覆盖已有的曲库原词推荐缓存（防把默认推荐原词偷换成纯 ASR 听写，并省后台 GPU）
    try:
        _cur_c = _lyr()._read_cache(k)
        if isinstance(_cur_c, dict) and _cur_c.get('ok') and len(_cur_c.get('lines') or []) >= 8:
            _csrc = str(_cur_c.get('source') or '')
            if _csrc in ('netease', 'kugou', 'kuwo', 'migu', 'lrclib', 'bilibili', 'bitran', 'long_mix') and not _cur_c.get('asr_only'):
                with _LOCK:
                    _record_done_item(k, title, 'skipped', len(_cur_c.get('lines') or []), '已有推荐原词缓存，后台预生成不覆盖')
                    _RUN.update({'state': 'idle', 'cur_key': '', 'cur_name': '', 'stage': '已有推荐原词，保留不覆盖', 'pct': 0.0,
                                 'message': '已为「%s」保留原推荐歌词（%d 行），未用后台听写覆盖' % (title[:30], len(_cur_c.get('lines') or []))})
                    _save_locked()
                return
    except Exception:
        pass

    # 若用户手动生成/当前播放曲前台优先任务正在跑，非当前首立即让位，不烧后台算力
    if _manual_pending(k) or _priority_pending(k):
        _yield_fg = (not _manual_pending(k)) and _priority_pending(k)
        with _LOCK:
            if k not in _PSTATE['keys']:
                _PSTATE['keys'].insert(0, k)
            if _yield_fg:
                _RUN.update({'state': 'busy_wait', 'yield_reason': 'foreground',
                             'stage': '前台正在播放歌曲优先，后台预生成让路',
                             'message': '检测到正在播放歌曲的前台歌词/识别任务，已重新排回待办首位让路'})
            else:
                _RUN.update({'state': 'busy_wait', 'yield_reason': 'manual',
                             'stage': '手动生成字幕优先，后台让路',
                             'message': '检测到手动「生成字幕」任务，已重新排回待办首位让路'})
            _save_locked()
        _WAKE.set()
        return

    res = None
    err = ''
    try:
        res = _sm.generate_for_item(item, budget=budget, force=False, manual_fast=False)
    except Exception as e:
        err = '智能字幕调用异常：%s' % str(e)[:140]
        moni_log.log_event('lyric', '闲时预生成-智能引擎异常', detail='「%s」：%s' % (title, err), status='error')

    # 手动优先抢占/让位：不加 _DONE_KEYS，重新排回队列稍后继续
    if isinstance(res, dict) and (res.get('preempted') or res.get('running')):
        with _LOCK:
            if k not in _PSTATE['keys'] and not _PAUSED:
                _PSTATE['keys'].insert(0, k)
            _RUN.update({'state': 'idle', 'stage': '已让位给手动/当前优先任务',
                         'message': '「%s」预生成已让路，稍后自动继续' % title[:26]})
            _save_locked()
        return
    if _sm.should_yield_for_manual(k, t0):
        with _LOCK:
            if k not in _PSTATE['keys'] and not _PAUSED:
                _PSTATE['keys'].insert(0, k)
            _RUN.update({'state': 'idle', 'stage': '手动优先任务运行中，稍后继续后台队列'})
            _save_locked()
        return

    lines = (res or {}).get('lines') or [] if isinstance(res, dict) else []
    if isinstance(res, dict) and res.get('ok') and (lines or res.get('source') == 'instrumental'):
        cp = _lyr()._cache_path(k)
        fps = [cp] if os.path.isfile(cp) else []
        note = str(res.get('match_note') or res.get('smart_note') or '智能字幕生成成功')
        if res.get('manual_preserved'):
            note = '用户手动校对字幕已保留'
        _finish_ok(k, title, lines, fps, ('智能引擎：' + note)[:160], t0)
        return

    err_s = err or str((res or {}).get('error') or '')[:140] or '未获得有效字幕'
    soft_fail = ('纯音乐' in err_s or '无人声' in err_s or '未检测到连续人声' in err_s or '拒绝使用' in err_s)
    moni_log.log_event('lyric', '闲时预生成字幕', detail='「%s」（%s）智能引擎未完成：%s' % (title, k, err_s),
                       duration_ms=(time.time() - t0) * 1000.0, status=('info' if soft_fail else 'error'))
    with _LOCK:
        _record_done_item(k, title, 'skipped' if soft_fail else 'failed', 0, err_s)
        _RUN.update({'state': 'idle', 'cur_key': '', 'cur_name': '', 'stage': '本首未完成，继续下一首',
                     'pct': 0.0, 'message': '「%s」暂未生成字幕：%s' % (title[:25], err_s[:50])})
        _save_locked()


def _cooldown_sleep(sec):
    remain = float(sec)
    while remain > 0:
        with _LOCK:
            if _PAUSED or not _PSTATE['enabled']:
                return
        try:
            import smart_lyric as _sm
            if _sm.manual_priority_pending():
                return
        except Exception:
            pass
        if _priority_pending():
            return
        step = min(0.25, remain)
        time.sleep(step)
        remain -= step


def _tick_once():
    """执行一次调度检查（供后台循环调用；测试中也可直接同步调用，返回建议等待秒数）。"""
    global _PAUSED
    with _LOCK:
        if _RUN.get('cur_key'):
            # 正常 inline 执行时不会走到这里；防御性保护避免重入并发
            return 1.5
        # 按需字幕性能预算：仅 ktv（K歌字幕火力全开）模式自动消费后台预生成队列；
        # normal / wallpaper / karaoke_hardsub 一律暂停后台 GPU 字幕任务，把显卡留给听歌与屏保。
        try:
            from play_modes import get_mode as _pm_get_mode
            _cur_pm = _pm_get_mode()
        except Exception:
            _cur_pm = 'normal'
        if _cur_pm != 'ktv':
            _RUN['state'] = 'idle'
            _RUN['yield_reason'] = ''
            _RUN['stage'] = '非 K歌模式，后台字幕预生成已自动暂停省显卡'
            _RUN['pct'] = 0.0
            _RUN['message'] = '当前为 %s 模式，后台字幕 GPU 预生成已自动暂停（切到 KTV 模式自动恢复）' % _cur_pm
            return 3.0
        if _PAUSED:
            _RUN['state'] = 'paused'
            _RUN['yield_reason'] = ''
            _RUN['stage'] = '已暂停'
            _RUN['pct'] = 0.0
            _RUN['message'] = '预生成已暂停（在监控台点击「继续」或「开始」恢复）'
            return 1.5
        if not _PSTATE['enabled']:
            _RUN['state'] = 'idle'
            _RUN['yield_reason'] = ''
            _RUN['stage'] = ''
            _RUN['pct'] = 0.0
            _RUN['message'] = '自动预生成开关已关闭（点击「开始」可手动启动队列）'
            return 2.0
        if not _PSTATE['keys']:
            _RUN['state'] = 'idle'
            _RUN['yield_reason'] = ''
            _RUN['stage'] = ''
            _RUN['pct'] = 0.0
            _RUN['message'] = '待预生成队列为空，正在待命（播放队列同步后自动补充）'
            return 1.5
        budget_now = 'balanced'
        try:
            import smart_lyric as _sm_cfg
            budget_now = str((_sm_cfg.get_cfg() or {}).get('budget') or 'balanced')
        except Exception:
            pass
        # W15-B：手动「生成字幕」与当前播放曲前台歌词/识别任务优先级高于后台预生成队列，先让位再谈派发
        if _manual_pending():
            _RUN['state'] = 'busy_wait'
            _RUN['yield_reason'] = 'manual'
            _RUN['stage'] = '手动生成字幕优先，后台让路…'
            _RUN['pct'] = 0.0
            _RUN['message'] = '手动「生成字幕」正在执行，闲时预生成暂停派发新任务（手动完成后自动恢复）'
            return 0.8
        if _priority_pending():
            _RUN['state'] = 'busy_wait'
            _RUN['yield_reason'] = 'foreground'
            _RUN['stage'] = '前台正在播放歌曲优先，后台预生成让路…'
            _RUN['pct'] = 0.0
            _RUN['message'] = '正在播放歌曲的前台歌词/识别任务优先，闲时预生成暂停派发新任务（前台完成后自动恢复）'
            return 0.8
        _RUN['yield_reason'] = ''
        if budget_now == 'eco':
            ck_eco = _CURRENT_KEY
            if not ck_eco or ck_eco not in _PSTATE['keys']:
                _RUN['state'] = 'idle'
                _RUN['stage'] = '省资源模式待命（仅处理当前播放曲）'
                _RUN['message'] = '省资源预算已开启：后台只预生成当前播放曲，其余队列待办拉长间隔暂缓'
                return 12.0
            k = ck_eco
        else:
            k = _PSTATE['keys'][0]
        title_hint = _TITLES.get(k) or k

    # W74：质量策略闸门（后台常驻预取：background=True；off 禁止、visible_only 仅在显式不可见/严格模式下跳过、
    # always 允许；待办队列保留不丢，策略恢复后自动继续；BM_QUALITY_POLICY_ENFORCE=0 回退旧行为）
    _q_gate = _quality_pregen_gate(k, None, {'entry': 'pregen_tick', 'background': True})
    if isinstance(_q_gate, dict) and _q_gate.get('skip'):
        with _LOCK:
            _RUN['state'] = 'idle'
            _RUN['yield_reason'] = ''
            _RUN['stage'] = '质量策略跳过：%s' % str(_q_gate.get('reason') or 'policy_skip')
            _RUN['pct'] = 0.0
            _RUN['message'] = '质量策略禁止后台预生成（%s），待办保留、稍后重试' % str(
                _q_gate.get('reason_detail') or _q_gate.get('reason') or 'policy_skip')
        return 5.0

    # 1) 先查本地缓存：已有合格歌词直接跳过出队，不碰 GPU
    try:
        lyrmod = _lyr()
        cur = lyrmod._read_cache(k)
    except Exception:
        lyrmod = None
        cur = None
    if _good_cache(cur, lyrmod):
        with _LOCK:
            _PSTATE['keys'] = [x for x in _PSTATE['keys'] if x != k]
            _record_done_item(k, title_hint, 'skipped', len(cur.get('lines') or []), '本地已有合格字幕缓存，直接复用')
            _RUN['message'] = '「%s」已有本地字幕，直接跳过（未占用 GPU）' % title_hint[:30]
            _save_locked()
        return 0.2

    # 1.5) 档案去重：同一视频自动字幕生成已跑过（成功或已判定失败）→ 直接出队跳过，不再重复占用 GPU；人工点「生成字幕」不受限
    try:
        import lyric_archive as _arc_pg
        if _arc_pg.should_skip_auto(k, _arc_pg.OP_LYRIC_GEN):
            with _LOCK:
                _PSTATE['keys'] = [x for x in _PSTATE['keys'] if x != k]
                _record_done_item(k, title_hint, 'skipped', len((cur or {}).get('lines') or []),
                                  '档案已有该视频自动字幕生成记录，不重复跑')
                _RUN['message'] = '「%s」档案已有字幕生成记录，直接跳过（未占用 GPU）' % title_hint[:30]
                _save_locked()
            return 0.2
    except Exception:
        pass

    # 2) 统一后台闸门（moni_log.bg_auto_gate）：模式硬闸门 + GPU 并发互斥 + 显卡高负载 + 系统空闲（复用 GetLastInputInfo）
    #    任一项不通过即排队/跳过并把原因节流写入监控日志，绝不硬抢显卡或并发多个 GPU 字幕任务
    try:
        gate = moni_log.bg_auto_gate(task='后台字幕预生成', key=k)
    except Exception:
        gate = {'allow': True, 'queued': False, 'code': 'ok', 'reason': '', 'retry_sec': 3.0}
    if not gate.get('allow'):
        try:
            _retry_s = max(1.0, min(30.0, float(gate.get('retry_sec') or 3.0)))
        except Exception:
            _retry_s = 3.0
        with _LOCK:
            if gate.get('queued'):
                _RUN.update({'state': 'busy_wait', 'stage': '系统繁忙/有其它 GPU 任务，排队等空闲…', 'pct': 0.0,
                             'message': '后台字幕已排队等待：%s（约 %.0f 秒后重试）' % (gate.get('reason') or '忙碌', _retry_s)})
            else:
                _RUN.update({'state': 'idle', 'stage': '非 K歌模式，后台字幕 GPU 任务已暂停', 'pct': 0.0,
                             'message': gate.get('reason') or '后台自动字幕任务已被闸门拒绝'})
        return _retry_s

    # 3) 出队并执行本首（执行期间 cur_key 标记当前项，sync_queue 不会打断）
    with _LOCK:
        _PSTATE['keys'] = [x for x in _PSTATE['keys'] if x != k]
        _RUN['cur_key'] = k
        _save_locked()
    try:
        _process_key(k)
    except Exception as e:
        moni_log.log_event('lyric', '闲时预生成异常', detail='key=%s err=%s' % (k, str(e)[:150]), status='error')
        with _LOCK:
            _record_done_item(k, _TITLES.get(k) or k, 'failed', 0, '调度异常：%s' % str(e)[:80])
    finally:
        with _LOCK:
            _RUN['cur_key'] = ''
            _RUN['cur_name'] = ''
            _save_locked()

    # 4) 任务间冷却缓冲 4~6 秒（消除连续重载锯齿功耗）
    if INTER_TASK_COOLDOWN > 0:
        with _LOCK:
            if not _PAUSED and _PSTATE['enabled'] and _PSTATE['keys']:
                _RUN['stage'] = '任务间冷却缓冲（平稳功耗）…'
                _RUN['message'] = '已完成一首处理，冷却缓冲 %.0f 秒后处理下一首' % INTER_TASK_COOLDOWN
        _cooldown_sleep(INTER_TASK_COOLDOWN)
    try:
        import smart_lyric as _sm_b
        b_end = str((_sm_b.get_cfg() or {}).get('budget') or 'balanced')
    except Exception:
        b_end = 'balanced'
    # 单首间 5s 冷却保持不变；省资源模式拉长完成后的调度间隔，极速模式加快派发下一首
    return {'eco': 10.0, 'balanced': 1.5, 'fast': 0.6}.get(b_end, 1.5)


def _scheduler_loop():
    while True:
        try:
            interval = _tick_once()
        except Exception as e:
            try:
                moni_log.log_event('sys', '预生成调度循环异常', detail=str(e)[:120], status='error')
            except Exception:
                pass
            interval = 3.0
        _WAKE.wait(timeout=max(0.2, min(5.0, float(interval or 1.5))))
        _WAKE.clear()


def ensure_scheduler():
    global _SCHED_STARTED
    if _SCHED_STARTED:
        return
    if (os.environ.get('BM_PREGEN_AUTOSTART') or '').strip() == '0':
        return
    with _LOCK:
        if _SCHED_STARTED:
            return
        _SCHED_STARTED = True
    t = threading.Thread(target=_scheduler_loop, name='pre-gen-scheduler', daemon=True)
    t.start()


_load_state()
ensure_scheduler()
