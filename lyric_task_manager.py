# -*- coding: utf-8 -*-
"""统一歌词任务管理器（TaskManager / Generation Guard）。

设计目标：
1. 所有歌词生成/打轴/识曲/云识别任务绑定 (key, generation, task_id, started_ts)，并维护线程局部上下文。
2. 切歌（switch_song）或手动刷新/取消（cancel）时：
   - 立即递增受影响 key 的代次并记录作废时间戳，设置任务 cancel_event（协作式取消立即生效）；
   - 立即释放逻辑占用标记（smart_lyric 的 _MANUAL_RUNNING/_FOREGROUND_RUNNING/优先级登记、
     bcut/song_id 的内存队列与排队状态、文件 ASR 的 .req 队列、long_mix runner 停止信号）；
   - 通过 should_abort 检查使子进程/GPU 槽位排队循环尽快自行退出并释放真实锁，绝不强抢锁导致死锁；
   - 过期/被取消线程后续调用 lyrics._write_cache 或 lyric_archive.record_result 一律被拒绝（防串歌/防脏写）。
"""
import collections
import os
import queue
import threading
import time
import uuid

_LOCK = threading.RLock()
_TLS = threading.local()
_GEN = {}                         # key -> int 当前代次
_INVALIDATED_AT = {}              # key -> float 最近一次作废（取消/刷新）时间戳
_ACTIVE = {}                      # task_id -> TaskContext
_HISTORY = collections.deque(maxlen=300)
_LAST_SWITCH = {'from_keys': [], 'to_key': '', 'ts': 0.0, 'cancelled_keys': []}
_LAST_CANCEL = {'keys': [], 'ts': 0.0, 'reason': '', 'mode': ''}
_STATS = {
    'begun': 0, 'cancelled': 0, 'blocked_writes': 0, 'blocked_archive': 0,
    'finished': 0, 'switches': 0,
}
_POLICY = {
    'auto_cloud_asr': None,       # None=默认(看环境变量)，True/False=强制开/关自动云识别
    'auto_local_asr': None,       # None=默认，False=禁止自动本地 ASR 兜底
}
_POLICY_LOCK = threading.Lock()

# 内部抢占/代次作废/让位原因代号：这些是调度中间态，绝不是用户可见的生成失败错误
INTERNAL_CANCEL_REASONS = frozenset({
    'same_key_superseded', 'unified_smart_gen_force', 'smart_gen_new_priority',
    'same_key_force_regen', 'song_id_force_restart', 'lyrics_switch',
    'lyrics_force_switch', 'lyrics_force_switch', 'poll_curKey_change',
    'manual_smart_gen_click', 'manual_lyric_retry_click', 'frontend_interrupt',
    'api_switch', 'api_refresh', 'switch_song',
})


def is_internal_cancel_text(text):
    """判断字符串是否为内部任务取消/让位代号（而非真实生成失败原因）。"""
    s = str(text or '').strip()
    if not s:
        return False
    sl = s.lower()
    if sl in INTERNAL_CANCEL_REASONS:
        return True
    for code in INTERNAL_CANCEL_REASONS:
        if len(code) >= 10 and code in sl:
            return True
    if s in ('已取消', '任务已取消', '已取消本地识别', '已取消（切歌/刷新）', '已取消（切歌/强制刷新）',
             '本地识别已取消', '任务已取消（切歌/刷新）', '任务已取消（切歌/手动打断）', '识曲已取消'):
        return True
    if sl in ('cancelled', 'canceled', 'preempted', 'task_cancelled'):
        return True
    return False


def normalize_cancel_payload(payload):
    """状态输出层归一化：取消/内部让位记录不携带致命 error 字段，原因改存 cancel_reason。"""
    if not isinstance(payload, dict):
        return payload
    out = dict(payload)
    st_s = str(out.get('status') or '').lower()
    st_c = str(out.get('state') or '').lower()
    cancelled = bool(out.get('cancelled')) or st_s == 'cancelled' or st_c == 'cancelled'
    err = str(out.get('error') or '')
    if is_internal_cancel_text(err):
        cancelled = True
    if cancelled:
        if not out.get('running'):
            out['cancelled'] = True
            if out.get('done') is not True:
                out['done'] = out.get('done', False) if st_s != 'cancelled' and st_c != 'cancelled' else True
        if err and not out.get('cancel_reason'):
            out['cancel_reason'] = err[:120]
        out['error'] = ''
        if st_s == 'error':
            out['status'] = 'cancelled'
        if st_c == 'error':
            out['state'] = 'cancelled'
    return out


class TaskCancelled(Exception):
    def __init__(self, key='', msg='任务已取消'):
        super().__init__(msg)
        self.key = key


class _CtxScope(object):
    def __init__(self, ctx):
        self.ctx = ctx
        self.prev = None

    def __enter__(self):
        self.prev = getattr(_TLS, 'ctx', None)
        _TLS.ctx = self.ctx
        return self.ctx

    def __exit__(self, exc_type, exc, tb):
        _TLS.ctx = self.prev
        return False


class TaskContext(object):
    def __init__(self, key, kind='auto', meta=None, force_refresh=False):
        self.task_id = uuid.uuid4().hex[:12]
        self.key = str(key or '')
        self.kind = str(kind or 'auto')
        self.started = time.time()
        self.gen = get_gen(self.key)
        self.force_refresh = bool(force_refresh)
        self.cancel_event = threading.Event()
        self.cancelled_ts = 0.0
        self.cancel_reason = ''
        self.meta = dict(meta or {})
        self.finished_ts = 0.0

    def use(self):
        return _CtxScope(self)

    def wrap(self, fn):
        def _inner(*a, **kw):
            with self.use():
                return fn(*a, **kw)
        return _inner

    def is_cancelled(self):
        if self.cancel_event.is_set():
            return True
        k = self.key
        if k:
            with _LOCK:
                inv = float(_INVALIDATED_AT.get(k) or 0.0)
            if inv > float(self.started or 0.0):
                return True
        # 切歌全局栅栏：切歌前已启动且不属于当前播放曲的任务一律视为已作废（覆盖未登记进 _ACTIVE 的后台线程）
        with _LOCK:
            to_k = str(_LAST_SWITCH.get('to_key') or '')
            sw_ts = float(_LAST_SWITCH.get('ts') or 0.0)
        if to_k and k and k != to_k and sw_ts > 0.0 and float(self.started or 0.0) < sw_ts - 0.002:
            return True
        return False

    def check(self):
        if self.is_cancelled():
            raise TaskCancelled(self.key, self.cancel_reason or '任务已取消/过期')

    def cancel(self, reason='cancel'):
        self.cancel_event.set()
        self.cancelled_ts = time.time()
        self.cancel_reason = str(reason or 'cancel')[:120]

    def as_dict(self):
        return {
            'task_id': self.task_id, 'key': self.key, 'kind': self.kind,
            'gen': self.gen, 'started': round(self.started, 3),
            'elapsed': round(time.time() - self.started, 2),
            'cancelled': self.is_cancelled(), 'cancel_reason': self.cancel_reason,
            'force_refresh': self.force_refresh,
        }


def get_gen(key):
    with _LOCK:
        return int(_GEN.get(str(key or ''), 1) or 1)


def bump_gen(key):
    with _LOCK:
        k = str(key or '')
        _GEN[k] = int(_GEN.get(k, 1) or 1) + 1
        return _GEN[k]


def current_task():
    return getattr(_TLS, 'ctx', None)


def begin(key, kind='auto', force_refresh=False, cancel_same_key=False, meta=None, register=True):
    """创建任务上下文；force_refresh 或 cancel_same_key 会先作废旧同 key 任务并取消。"""
    key = str(key or '')
    cancelled_prev = 0
    if force_refresh or cancel_same_key:
        now = time.time()
        with _LOCK:
            _GEN[key] = int(_GEN.get(key, 1) or 1) + 1
            _INVALIDATED_AT[key] = now
            for ctx in list(_ACTIVE.values()):
                if ctx.key == key and ctx.finished_ts == 0.0:
                    ctx.cancel('same_key_superseded')
                    cancelled_prev += 1
    ctx = TaskContext(key, kind=kind, meta=meta, force_refresh=force_refresh)
    if register:
        with _LOCK:
            _ACTIVE[ctx.task_id] = ctx
            _STATS['begun'] += 1
            # 惰性清理 10 分钟前的已完成记录，避免内存膨胀
            now = time.time()
            for tid, c in list(_ACTIVE.items()):
                if c.finished_ts and now - c.finished_ts > 600:
                    _ACTIVE.pop(tid, None)
    if cancelled_prev:
        _notify_module_cancels([key], reason='same_key_superseded', exclude_keys=None)
    return ctx


def finish_task(ctx, error=''):
    if ctx is None:
        return
    ctx.finished_ts = time.time()
    with _LOCK:
        _STATS['finished'] += 1
    if ctx.cancel_reason:
        # 取消/让位原因只记 cancel_reason，不写入 error 字段污染错误统计
        _err_out = '' if (ctx.is_cancelled() or is_internal_cancel_text(error)) else str(error or '')[:120]
        with _LOCK:
            _HISTORY.append(dict(ctx.as_dict(), finished_ts=ctx.finished_ts, error=_err_out))


def is_key_invalidated_since(key, since_ts):
    k = str(key or '')
    with _LOCK:
        inv = float(_INVALIDATED_AT.get(k) or 0.0)
    return inv > float(since_ts or 0.0)


def is_current_thread_cancelled(key=None):
    ab_ev = getattr(_TLS, 'abort_event', None)
    if ab_ev is not None and ab_ev.is_set():
        return True
    ctx = current_task()
    if ctx is not None:
        if key is not None and ctx.key and str(key) != str(ctx.key):
            return True
        return ctx.is_cancelled()
    return False


def should_block_write(key, data=None, expected_gen=None):
    """lyrics._write_cache / lyric_archive 落盘前统一守卫。返回 (block, reason)。"""
    k = str(key or '')
    ctx = current_task()
    if ctx is not None:
        if ctx.key and str(key) != str(ctx.key):
            return True, 'ctx_key_mismatch:%s->%s' % (ctx.key, k)
        if ctx.is_cancelled() or is_current_thread_cancelled(k):
            return True, 'task_cancelled'
    else:
        ab_ev = getattr(_TLS, 'abort_event', None)
        if ab_ev is not None and ab_ev.is_set():
            return True, 'stage_timeout_aborted'
    if expected_gen is not None:
        try:
            if int(expected_gen) != get_gen(k):
                return True, 'gen_mismatch'
        except Exception:
            pass
    elif isinstance(data, dict) and data.get('_task_gen') is not None:
        try:
            if int(data['_task_gen']) != get_gen(k):
                return True, 'data_gen_mismatch'
        except Exception:
            pass
    return False, ''


def note_blocked_write(reason, where='cache'):
    with _LOCK:
        if where == 'archive':
            _STATS['blocked_archive'] += 1
        else:
            _STATS['blocked_writes'] += 1
        if len(_HISTORY) > 0:
            pass


_KEEP = object()


def set_policy(auto_cloud_asr=_KEEP, auto_local_asr=_KEEP):
    with _POLICY_LOCK:
        if auto_cloud_asr is not _KEEP:
            _POLICY['auto_cloud_asr'] = None if auto_cloud_asr is None else bool(auto_cloud_asr)
        if auto_local_asr is not _KEEP:
            _POLICY['auto_local_asr'] = None if auto_local_asr is None else bool(auto_local_asr)
        return dict(_POLICY)


def cloud_auto_enabled():
    """自动云端 bcut 转写开关：默认关闭（防意外上传音频到云端/真网络识别）。
    仅当显式 set_policy(auto_cloud_asr=True) 或环境变量 BM_ENABLE_CLOUD_ASR=1 时开启；
    BM_DISABLE_CLOUD_ASR=1 始终最高优先级关闭。"""
    if (os.environ.get('BM_DISABLE_CLOUD_ASR') or '').strip().lower() in ('1', 'true', 'yes'):
        return False
    with _POLICY_LOCK:
        v = _POLICY.get('auto_cloud_asr')
    if v is not None:
        return bool(v)
    return (os.environ.get('BM_ENABLE_CLOUD_ASR') or '').strip().lower() in ('1', 'true', 'yes')


def local_auto_enabled():
    """自动后台本地 ASR（非手动触发的逐句补识别 / 自动兜底 ASR）开关：默认关闭，避免自动入口偷跑 GPU 子进程。
    手动「生成字幕/本地识别」与显式 allow_local_asr=True 调用不依赖此开关。"""
    with _POLICY_LOCK:
        v = _POLICY.get('auto_local_asr')
    if v is not None:
        return bool(v)
    return (os.environ.get('BM_ENABLE_LOCAL_ASR_AUTO') or '').strip().lower() in ('1', 'true', 'yes')


def get_policy():
    with _POLICY_LOCK:
        return dict(_POLICY)


def forbid_local_asr():
    return bool(getattr(_TLS, 'forbid_local_asr', False))


class _NoAsrScope(object):
    def __enter__(self):
        self.prev = getattr(_TLS, 'forbid_local_asr', False)
        _TLS.forbid_local_asr = True
        return self

    def __exit__(self, *a):
        _TLS.forbid_local_asr = self.prev
        return False


def no_local_asr():
    return _NoAsrScope()


def bound_runner(fn, ctx=None, abort_event=None, forbid_local_asr=False):
    """返回包装函数：在指定 ctx 与 abort_event 的线程局部环境中执行 fn（供并发子线程绑定取消上下文）。"""
    def _inner(*a, **kw):
        prev_ab = getattr(_TLS, 'abort_event', None)
        prev_fa = getattr(_TLS, 'forbid_local_asr', False)
        if abort_event is not None:
            _TLS.abort_event = abort_event
        _TLS.forbid_local_asr = bool(forbid_local_asr) or prev_fa
        try:
            if ctx is not None:
                with ctx.use():
                    return fn(*a, **kw)
            return fn(*a, **kw)
        finally:
            _TLS.abort_event = prev_ab
            _TLS.forbid_local_asr = prev_fa
    return _inner


def run_daemon(fn, timeout=None, ctx=None, abort_event=None, forbid_local_asr=False):
    """在守护线程中执行 fn（绑定 ctx 与可选阶段超时 abort_event）。

    超时立即 set abort_event 并返回 (None, TimeoutError)；子进程/GPU 槽位轮询检查该事件即可快速自杀释放资源。
    forbid_local_asr=True 时该线程内 _fast_local_asr/_anchor_asr_lines 等本地 ASR 入口直接拒绝执行（纯网络/CPU 阶段）。
    线程为 daemon，不阻止解释器退出。
    """
    q = queue.Queue(maxsize=1)
    ab_ev = abort_event or threading.Event()

    def _wrap():
        prev_ab = getattr(_TLS, 'abort_event', None)
        prev_fa = getattr(_TLS, 'forbid_local_asr', False)
        _TLS.abort_event = ab_ev
        _TLS.forbid_local_asr = bool(forbid_local_asr)
        try:
            if ctx is not None:
                with ctx.use():
                    r = fn()
            else:
                r = fn()
            q.put((r, None))
        except BaseException as e:
            try:
                q.put((None, e))
            except Exception:
                pass
        finally:
            _TLS.abort_event = prev_ab
            _TLS.forbid_local_asr = prev_fa

    t = threading.Thread(target=_wrap, daemon=True, name='lyric-stage')
    t.start()
    try:
        r, err = q.get(timeout=timeout) if timeout else q.get()
    except queue.Empty:
        ab_ev.set()
        return None, TimeoutError('stage timeout')
    if err is not None:
        raise err
    return r, None


def _notify_module_cancels(target_keys=None, reason='manual_cancel', exclude_keys=None, switch_to=''):
    """调用各子系统取消钩子（全部懒加载 + 异常隔离，绝不因单个模块异常中断取消流程）。"""
    ex = set(exclude_keys or ())
    tset = set(target_keys or ())
    res = {}

    def _run(name, fn):
        try:
            res[name] = fn()
        except Exception as e:
            res[name] = {'error': str(e)[:100]}

    # 1) smart_lyric：清逻辑占用、记 _CANCEL_TS、唤醒让位
    def _do_smart():
        import smart_lyric
        return smart_lyric.cancel_tasks(keys=(tset if target_keys is not None else None),
                                        exclude_keys=ex, reason=reason)
    _run('smart_lyric', _do_smart)

    # 2) cloud_asr（bcut）
    def _do_cloud():
        import cloud_asr
        return cloud_asr.cancel(keys=(tset if target_keys is not None else None), exclude_keys=ex, reason=reason)
    _run('cloud_asr', _do_cloud)

    # 3) song_id
    def _do_songid():
        import song_id
        return song_id.cancel(keys=(tset if target_keys is not None else None), exclude_keys=ex, reason=reason)
    _run('song_id', _do_songid)

    # 4) asr 文件队列（asr.cancel_pending 会把 reason 直接写进 asr_jobs/*.json 的 error，这里在取消后立即归一化清空）
    def _do_asr():
        import asr
        r_asr = asr.cancel_pending(keys=(tset if target_keys is not None else None), exclude_keys=ex, reason=reason)
        try:
            import glob as _glob_a
            now_a = time.time()
            files_a = []
            if target_keys is not None:
                for k_a in tset - ex:
                    try:
                        files_a.append(asr.job_path(k_a))
                    except Exception:
                        pass
            else:
                files_a = _glob_a.glob(os.path.join(str(getattr(asr, 'JOBS_DIR', '') or ''), '*.json'))
            for p_a in files_a:
                try:
                    if not p_a or not os.path.isfile(p_a):
                        continue
                    if now_a - float(os.path.getmtime(p_a)) > 30.0:
                        continue
                    j_a = asr._read_json(p_a)
                    if not isinstance(j_a, dict):
                        continue
                    if (j_a.get('status') == 'cancelled' or j_a.get('state') == 'cancelled' or j_a.get('cancelled')):
                        j_new = normalize_cancel_payload(j_a)
                        j_new['cancelled'] = True
                        j_new['error'] = ''
                        if not j_new.get('cancel_reason'):
                            j_new['cancel_reason'] = str(reason or '')[:120]
                        if j_new != j_a:
                            asr._write_json(p_a, j_new)
                except Exception:
                    pass
        except Exception:
            pass
        return r_asr
    _run('asr_queue', _do_asr)

    # 5) long_mix runner（统一 cancel_tasks：停止 runner、协作取消 ctx，返回 cancelled_keys 闭环）
    def _do_lm():
        import long_mix_lyric
        if hasattr(long_mix_lyric, 'cancel_tasks'):
            return long_mix_lyric.cancel_tasks(
                keys=(tset if target_keys is not None else None), exclude_keys=ex, reason=reason)
        out = []
        if target_keys is None:
            keys_lm = list(long_mix_lyric.long_mix_running() or [])
        else:
            keys_lm = [k for k in target_keys if k not in ex]
        for k in keys_lm:
            long_mix_lyric.stop_long_mix(k, join_timeout=0.2)
            out.append(k)
        return {'ok': True, 'cancelled_keys': out, 'stopped': out}
    _run('long_mix', _do_lm)

    # 6) mashup：标记取消并阻止落盘（mashup 线程为纯网络+CPU 对齐，无 GPU 子进程；清 _STATUS 标记让前端停止轮询）
    def _do_mm():
        import mashup_lyric
        return mashup_lyric.cancel_tasks(keys=(tset if target_keys is not None else None), exclude_keys=ex, reason=reason)
    _run('mashup', _do_mm)

    # 7) pre_gen 预生成：剔除待办 + 取消正在执行的预生成任务（返回 cancelled_keys）
    def _do_pg():
        import pre_gen
        if hasattr(pre_gen, 'cancel_tasks'):
            keep = (switch_to or None)
            ex_all = set(ex)
            if keep:
                ex_all.add(keep)
            return pre_gen.cancel_tasks(
                keys=(tset if target_keys is not None else None), exclude_keys=ex_all, reason=reason)
        r = pre_gen.prune_pending(keep_key=switch_to or None, exclude_keys=ex)
        r['cancelled_keys'] = list(r.get('removed') or [])
        return r
    _run('pre_gen', _do_pg)

    # 8) GPU 槽位冷却时间清零：被取消的任务不应给新歌留下 3 秒冷却惩罚（只清冷却时间戳，不强抢/释放正在持锁的他人任务）
    def _do_gpu():
        import moni_log
        g = moni_log.GPU_GUARD
        with g._state_lock:
            g._last_end_mono = 0.0
            g._last_cooldown_until = 0.0
        return {'cancelled_keys': sorted(tset), 'gpu_status': g.status()}
    _run('gpu_guard', _do_gpu)

    return res


def cancel(key=None, keys=None, all_tasks=False, exclude_keys=None, reason='manual_cancel', hard=True):
    """统一取消入口。keys 为 None 且 all_tasks=False 时取消当前所有活动任务。"""
    now = time.time()
    ex = set(exclude_keys or ())
    if key and not keys:
        keys = [key]
    broad = (keys is None) or bool(all_tasks)
    target_keys = set(str(k) for k in (keys or []) if k) - ex

    with _LOCK:
        if keys is None or all_tasks:
            for ctx in list(_ACTIVE.values()):
                if ctx.finished_ts == 0.0 and ctx.key and ctx.key not in ex:
                    target_keys.add(ctx.key)
        # 即使某 key 当前没有登记的 TaskContext（如纯 _lw_kick_background 线程），也递增代次防止迟到写缓存
        for k in target_keys:
            _GEN[k] = int(_GEN.get(k, 1) or 1) + 1
            _INVALIDATED_AT[k] = now
        cancelled_ctx = []
        for ctx in list(_ACTIVE.values()):
            if ctx.finished_ts != 0.0:
                continue
            hit = (ctx.key in target_keys) if (target_keys or keys is not None) else True
            if all_tasks and not (target_keys & {ctx.key}):
                hit = (ctx.key not in ex) if ctx.key else False
            if ctx.key in ex:
                hit = False
            if hit:
                ctx.cancel(reason)
                cancelled_ctx.append(ctx.task_id)
                _STATS['cancelled'] += 1

    mod_res = {}
    if hard:
        mod_keys = None if broad else sorted(target_keys)
        mod_res = _notify_module_cancels(
            target_keys=mod_keys, reason=reason, exclude_keys=ex)

    _LAST_CANCEL.update({'keys': sorted(target_keys), 'ts': now, 'reason': str(reason), 'mode': 'cancel'})
    for tid in cancelled_ctx:
        _HISTORY.append({'task_id': tid, 'cancelled_at': now, 'reason': reason, 'keys': sorted(target_keys)})

    # 立即统计取消后逻辑资源释放情况
    status_after = occupancy_snapshot()
    return {
        'ok': True, 'cancelled_keys': sorted(target_keys), 'cancelled_tasks': len(cancelled_ctx),
        'reason': str(reason), 'ts': now, 'modules': mod_res, 'occupancy_after': status_after,
    }


def switch_song(new_key, prev_key=None, reason='song_switch'):
    """切歌：立即取消/作废所有非当前新歌的任务与队列占用，并把当前播放 key 切到 new_key。"""
    new_key = str(new_key or '').strip()
    ex = {new_key} if new_key else set()
    prev_keys = set(str(k) for k in (prev_key if isinstance(prev_key, (list, tuple)) else ([prev_key] if prev_key else [])) if k)

    # 收集当前正在运行但 key != new_key 的 key，一并递增代次（覆盖未登记 ctx 的遗留后台线程）
    other_running = set()
    with _LOCK:
        for ctx in list(_ACTIVE.values()):
            if ctx.finished_ts == 0.0 and ctx.key and ctx.key not in ex:
                other_running.add(ctx.key)
    try:
        import smart_lyric
        for k in smart_lyric.running_keys():
            if k not in ex:
                other_running.add(k)
        if new_key:
            smart_lyric.set_current_key(new_key)
    except Exception:
        pass
    try:
        import pre_gen as _pg_sw
        with _pg_sw._LOCK:
            cur_pg = str((_pg_sw._RUN or {}).get('cur_key') or '')
        if cur_pg and cur_pg not in ex:
            other_running.add(cur_pg)
    except Exception:
        pass
    try:
        import sys as _sys_sw
        _lyr_mod = _sys_sw.modules.get('lyrics')
        if _lyr_mod is not None:
            for lk in list(getattr(_lyr_mod, '_LW_BG_RUNNING', set()) or set()):
                if lk not in ex:
                    other_running.add(str(lk))
    except Exception:
        pass
    all_targets = sorted((other_running | prev_keys) - ex)
    now_sw = time.time()
    # 先落切歌栅栏与代次递增，再执行模块取消：保证旧歌任何迟到写入在取消函数返回前即已被判作废
    with _LOCK:
        _LAST_SWITCH.update({'to_key': new_key, 'ts': now_sw, 'cancelled_keys': all_targets})
        for k in all_targets:
            _GEN[k] = int(_GEN.get(k, 1) or 1) + 1
            _INVALIDATED_AT[k] = now_sw
    # 直接以 broad 模式取消全部非新歌后台任务：覆盖未登记进 _ACTIVE 的旧子线程/云识曲/混剪任务，exclude_keys 保护新歌
    out = cancel(keys=None, all_tasks=True, exclude_keys=ex, reason=reason)
    _LAST_SWITCH.update({'to_key': new_key, 'ts': now_sw, 'cancelled_keys': all_targets})
    with _LOCK:
        _STATS['switches'] += 1
    out['switch_to'] = new_key
    return out


def occupancy_snapshot():
    """采集各模块当前实际占用情况（用于状态查询与取消延迟验证）。"""
    snap = {}
    with _LOCK:
        active = [c for c in _ACTIVE.values() if c.finished_ts == 0.0 and not c.cancel_event.is_set()]
        cancelling = [c for c in _ACTIVE.values() if c.finished_ts == 0.0 and c.cancel_event.is_set()]
        snap['active_tasks'] = [c.as_dict() for c in active]
        snap['cancelling_tasks'] = [c.as_dict() for c in cancelling]
    try:
        import smart_lyric
        with smart_lyric._LOCK:
            snap['smart_running'] = sorted(list(smart_lyric._RUNNING.keys()))
            snap['manual_running'] = sorted(list(smart_lyric._MANUAL_RUNNING.keys()))
            snap['fg_running'] = sorted(list(smart_lyric._FOREGROUND_RUNNING.keys()))
            snap['current_play_key'] = str(smart_lyric._CURRENT_PLAY.get('key') or '')
    except Exception:
        pass
    try:
        import moni_log
        snap['gpu_guard'] = moni_log.GPU_GUARD.status()
    except Exception:
        pass
    try:
        import cloud_asr
        with cloud_asr._LOCK:
            snap['cloud_queue_len'] = len(cloud_asr._QUEUE)
            snap['cloud_active'] = sorted([k for k, st in cloud_asr._STATUS.items()
                                           if isinstance(st, dict) and st.get('state') in cloud_asr.ACTIVE_STATES])
    except Exception:
        pass
    try:
        import song_id
        with song_id._LOCK:
            snap['song_id_queue_len'] = len(song_id._QUEUE)
            snap['song_id_active'] = sorted([k for k, st in song_id._STATUS.items()
                                             if isinstance(st, dict) and st.get('state') in song_id.ACTIVE_STATES])
    except Exception:
        pass
    try:
        import asr
        snap['asr_queue_len'] = len(asr._pending_requests(None))
        beat = asr.worker_beat() or {}
        snap['asr_worker_busy'] = beat.get('busy') or ''
    except Exception:
        pass
    try:
        import long_mix_lyric
        snap['long_mix_running'] = list(long_mix_lyric.long_mix_running() or [])
    except Exception:
        pass
    return snap


def task_status(key=None):
    occ = occupancy_snapshot()
    if key:
        k = str(key)
        occ['key'] = k
        occ['gen'] = get_gen(k)
    occ['stats'] = dict(_STATS)
    lc = dict(_LAST_CANCEL)
    if is_internal_cancel_text(lc.get('reason')):
        lc['internal_cancel'] = True
    occ['last_cancel'] = lc
    occ['last_switch'] = dict(_LAST_SWITCH)
    occ['policy'] = dict(_POLICY)
    occ['cloud_auto_enabled'] = cloud_auto_enabled()
    occ['local_auto_enabled'] = local_auto_enabled()
    return occ
