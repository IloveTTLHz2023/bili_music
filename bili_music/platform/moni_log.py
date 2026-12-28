# -*- coding: utf-8 -*-
"""运行监控日志、本地成果索引、GPU 资源硬保护器（GpuGuard）与错误/性能报告导出。

设计原则：
- 高频日志绝不阻塞播放与主线程：queue.Queue(maxsize=20000) + 单 daemon writer 线程，
  每 1 秒或攒满 50 条批量追加写入当天 events_YYYY-MM-DD.jsonl；队列满直接丢弃，绝不卡业务。
- 本地成果索引 artifacts_index.json 原子写，记录歌词/消音/识曲/译文产物路径，避免重复烧算力。
- GpuGuard 全局单例：同时最多 1 个本地重型 GPU 任务，同线程可重入不死锁；
  外部 GPU 利用率 >80% 时主动让路等待；任务间强制冷却缓冲消除功耗锯齿突刺。
"""
import collections
import contextlib
import datetime
import functools
import json
import os
import shutil
import subprocess
import threading
import time

import paths

NO_WIN = 0x08000000 if os.name == 'nt' else 0

KIND_LABELS = {
    'func': '函数调用',
    'op': '用户操作',
    'play': '播放记录',
    'lyric': '歌词字幕',
    'asr': '语音识别',
    'strip': '去人声音伴',
    'songid': '听歌识曲',
    'media': '音视频缓存',
    'sys': '系统',
}
ALLOWED_KINDS = set(KIND_LABELS.keys())
ALLOWED_STATUS = ('ok', 'error', 'running', 'info')

# ---------------------------------------------------------------------------
# JSONL 滚动上限（防日志膨胀；可用环境变量临时覆盖便于测试）
# ---------------------------------------------------------------------------
MAX_EVENT_FILE_MB = 8.0     # 单日 events_*.jsonl 超过该体积时裁剪最旧记录，保留最新约 60%
KEEP_EVENT_DAYS = 7         # 按天日志最多保留最近 N 天
_PRUNE_STATE = {'day': ''}

# ---------------------------------------------------------------------------
# 存储目录（持久可写；支持 BM_MONITOR_DIR 覆盖便于测试/自定义位置）
# ---------------------------------------------------------------------------
_DIR_CACHE = {'path': '', 'ensured': False}


def monitor_dir():
    """返回监控日志与索引的根目录，并确保目录存在。"""
    env_d = (os.environ.get('BM_MONITOR_DIR') or '').strip()
    if env_d:
        d = os.path.abspath(env_d)
    else:
        d = os.path.abspath(os.path.join(paths.root_dir(), 'monitor_logs'))
    if _DIR_CACHE['path'] != d:
        _DIR_CACHE['path'] = d
        _DIR_CACHE['ensured'] = False
    if not _DIR_CACHE['ensured']:
        try:
            os.makedirs(d, exist_ok=True)
            _DIR_CACHE['ensured'] = True
        except Exception:
            pass
    return d


def _today_str(offset_days=0):
    return (datetime.datetime.now() - datetime.timedelta(days=offset_days)).strftime('%Y-%m-%d')


def _event_file(day_str=None):
    return os.path.join(monitor_dir(), 'events_%s.jsonl' % (day_str or _today_str()))


def _fmt_hms_ms(ts=None):
    dt = datetime.datetime.fromtimestamp(ts) if ts is not None else datetime.datetime.now()
    return dt.strftime('%H:%M:%S.%f')[:-3]


# ---------------------------------------------------------------------------
# 异步批量日志
# ---------------------------------------------------------------------------
import queue as _queue_mod
_Q = _queue_mod.Queue(maxsize=20000)
_WRITE_LOCK = threading.Lock()
_START_LOCK = threading.Lock()
_WRITER_STARTED = False
_FUNC_TIMINGS = collections.deque(maxlen=2000)   # (func_name, duration_ms) 最近 2000 次函数调用
_STATS = {'enqueued': 0, 'written': 0, 'dropped': 0, 'flushes': 0}
_STATS_LOCK = threading.Lock()


def _norm_files(files):
    out = []
    if files is None:
        return out
    if isinstance(files, (str, os.PathLike)):
        files = [files]
    try:
        it = list(files)
    except Exception:
        return out
    for f in it:
        try:
            s = str(f or '').strip()
        except Exception:
            continue
        if not s or s.startswith(('http://', 'https://', '/api/')):
            continue
        try:
            if not os.path.isabs(s):
                s = os.path.abspath(s)
        except Exception:
            pass
        if s not in out:
            out.append(s)
        if len(out) >= 20:
            break
    return out


def log_event(kind, name, detail='', duration_ms=0, files=None, status='ok', extra=None):
    """非阻塞投递一条监控事件到异步队列。任何异常都被吞掉，绝不影响业务。

    extra：可选附加字段（如 phase/task/key/title/gpu/result），只补充不覆盖核心字段。
    """
    try:
        k = str(kind or 'sys').strip()
        if k not in ALLOWED_KINDS:
            k = 'sys'
        st = str(status or 'ok').strip()
        if st not in ALLOWED_STATUS:
            st = 'ok'
        try:
            dur = round(float(duration_ms or 0.0), 1)
        except Exception:
            dur = 0.0
        now = datetime.datetime.now()
        ts = now.timestamp()
        ev = {
            'ts': round(ts, 3),
            'time': now.strftime('%H:%M:%S.%f')[:-3],
            'kind': k,
            'kind_label': KIND_LABELS.get(k, '系统'),
            'name': str(name or '')[:120],
            'duration_ms': max(0.0, dur),
            'status': st,
            'detail': str(detail or '')[:600],
            'files': _norm_files(files),
        }
        if isinstance(extra, dict):
            for ek, evv in extra.items():
                eks = str(ek or '').strip()
                if eks and eks not in ev:
                    ev[eks] = evv
        _ensure_writer()
        try:
            _Q.put_nowait(ev)
        except _queue_mod.Full:
            # 队列满时：func 普通日志直接丢弃；关键/错误日志采用环形覆盖丢弃最旧一条（绝不阻塞业务）
            with _STATS_LOCK:
                _STATS['dropped'] += 1
            if st == 'error' or k != 'func':
                try:
                    _Q.get_nowait()
                    _Q.put_nowait(ev)
                    with _STATS_LOCK:
                        _STATS['enqueued'] += 1
                    return True
                except Exception:
                    pass
            return False
        with _STATS_LOCK:
            _STATS['enqueued'] += 1
        return True
    except Exception:
        return False


_THROTTLE_LOG = {}
_THROTTLE_LOCK = threading.Lock()


def log_throttled(kind, name, throttle_key, min_interval=30.0, detail='', files=None, status='ok'):
    """节流监控日志：同一 throttle_key 在 min_interval 秒内只投递一条，避免 Range 分片请求刷屏。"""
    try:
        now = time.time()
        tk = str(throttle_key or ('%s|%s' % (kind, name)))
        try:
            iv = max(1.0, float(min_interval or 30.0))
        except Exception:
            iv = 30.0
        with _THROTTLE_LOCK:
            last = float(_THROTTLE_LOG.get(tk) or 0.0)
            if now - last < iv:
                return False
            _THROTTLE_LOG[tk] = now
            if len(_THROTTLE_LOG) > 1500:
                for k0, ts0 in list(_THROTTLE_LOG.items()):
                    if now - ts0 > 3600.0:
                        _THROTTLE_LOG.pop(k0, None)
        return log_event(kind, name, detail=detail, files=files, status=status)
    except Exception:
        return False


def _write_batch(batch):
    if not batch:
        return
    lines = []
    for ev in batch:
        try:
            lines.append(json.dumps(ev, ensure_ascii=False))
        except Exception:
            continue
    if not lines:
        return
    fp = _event_file()
    for attempt in range(2):
        try:
            os.makedirs(os.path.dirname(fp), exist_ok=True)
            with open(fp, 'a', encoding='utf-8', newline='\n') as f:
                f.write('\n'.join(lines) + '\n')
                f.flush()
            with _STATS_LOCK:
                _STATS['written'] += len(lines)
                _STATS['flushes'] += 1
            # 写后检查滚动上限与过期日志清理（纯本地轻量文件操作）
            try:
                _roll_events_if_needed(fp)
                _prune_old_event_files()
            except Exception:
                pass
            return
        except Exception:
            if attempt == 0:
                time.sleep(0.2)


def _max_event_bytes():
    try:
        mb = float(str(os.environ.get('BM_MON_MAX_EVENT_MB') or '').strip() or MAX_EVENT_FILE_MB)
    except Exception:
        mb = MAX_EVENT_FILE_MB
    return int(max(0.05, mb) * 1024 * 1024)


def _roll_events_if_needed(fp=None):
    """JSONL 滚动上限：单文件超过上限时裁剪最旧行、只保留最新约 60%（半截行会被丢弃），原子替换。"""
    try:
        fp = fp or _event_file()
        sz = os.path.getsize(fp)
    except Exception:
        return False
    cap = _max_event_bytes()
    if sz <= cap:
        return False
    try:
        keep_bytes = max(4096, int(cap * 0.6))
        with open(fp, 'rb') as f:
            f.seek(max(0, sz - keep_bytes))
            raw = f.read()
        lines = raw.splitlines()
        if sz > keep_bytes and lines:
            lines = lines[1:]  # 丢弃可能被截断的首行
        kept = []
        for ln in lines:
            if not ln.strip():
                continue
            try:
                json.loads(ln)
            except Exception:
                continue
            kept.append(ln)
        if not kept:
            return False
        tmp = '%s.trim.%d.%d' % (fp, os.getpid(), int(time.time() * 1000) % 100000)
        with open(tmp, 'wb') as wf:
            wf.write(b'\n'.join(kept) + b'\n')
        os.replace(tmp, fp)
        return True
    except Exception:
        return False


def _prune_old_event_files(keep_days=None):
    """按天清理过期的 events_YYYY-MM-DD.jsonl，避免监控目录无限增长（每天最多检查一次）。"""
    try:
        today = _today_str()
        if _PRUNE_STATE['day'] == today:
            return 0
        _PRUNE_STATE['day'] = today
        kd = int(keep_days if keep_days is not None else (os.environ.get('BM_MON_KEEP_DAYS') or KEEP_EVENT_DAYS))
        kd = max(1, kd)
        cutoff = datetime.datetime.now() - datetime.timedelta(days=kd)
        removed = 0
        d = monitor_dir()
        for fn in os.listdir(d):
            if not (fn.startswith('events_') and fn.endswith('.jsonl')):
                continue
            ds = fn[len('events_'):-len('.jsonl')]
            try:
                dt = datetime.datetime.strptime(ds, '%Y-%m-%d')
            except Exception:
                continue
            if dt < cutoff:
                try:
                    os.remove(os.path.join(d, fn))
                    removed += 1
                except Exception:
                    pass
        return removed
    except Exception:
        return 0


def _writer_loop():
    while True:
        batch = []
        deadline = time.time() + 1.0
        while len(batch) < 50:
            rem = deadline - time.time()
            if rem <= 0:
                break
            try:
                ev = _Q.get(timeout=min(rem, 1.0))
            except _queue_mod.Empty:
                break
            batch.append(ev)
            # 拿到第一条后顺便排空当前已就绪的部分（最多 50 条）
            while len(batch) < 50:
                try:
                    batch.append(_Q.get_nowait())
                except _queue_mod.Empty:
                    break
            break
        # 若攒满 50 条则外层 while 已退出；否则超时/队列暂时清空后把收集到的批次落盘
        if batch:
            for ev in batch:
                if ev.get('kind') == 'func':
                    try:
                        _FUNC_TIMINGS.append((str(ev.get('name') or ''), float(ev.get('duration_ms') or 0)))
                    except Exception:
                        pass
            _write_batch(batch)


def _ensure_writer():
    global _WRITER_STARTED
    if _WRITER_STARTED:
        return
    with _START_LOCK:
        if _WRITER_STARTED:
            return
        t = threading.Thread(target=_writer_loop, name='moni-log-writer', daemon=True)
        t.start()
        _WRITER_STARTED = True


def flush(timeout=3.0):
    """尽力等待队列中已投递日志落盘（主要用于测试或导出报告前，业务无需调用）。"""
    deadline = time.time() + max(0.1, float(timeout))
    while time.time() < deadline:
        if _Q.empty():
            # 再给 writer 一个短暂落盘窗口
            time.sleep(0.15)
            if _Q.empty():
                return True
        time.sleep(0.1)
    return _Q.empty()


def record_op(action, detail=''):
    """记录一次用户操作（按钮点击、切源、调设置、导出报告等）。"""
    return log_event('op', str(action or '用户操作')[:120], detail=str(detail or '')[:500], status='ok')


_LAST_PLAY = {}
_LAST_PLAY_LOCK = threading.Lock()


def record_play(key, title, extra=''):
    """记录一次播放事件；同一 key 30 秒内重复触发只记一次，避免刷屏。"""
    k = str(key or '').strip()
    now = time.time()
    with _LAST_PLAY_LOCK:
        last = _LAST_PLAY.get(k, 0.0) if k else 0.0
        if k and now - last < 30.0:
            return False
        if k:
            _LAST_PLAY[k] = now
            if len(_LAST_PLAY) > 500:
                for ok, ots in list(_LAST_PLAY.items()):
                    if now - ots > 3600:
                        _LAST_PLAY.pop(ok, None)
    t_s = str(title or key or '未知曲目')
    det = 'key=%s；标题=%s' % (k, t_s) + (('；' + str(extra)) if extra else '')
    return log_event('play', '播放 · ' + t_s[:60], detail=det[:500], status='info',
                     extra={'key': k, 'title': t_s[:120], 'phase': 'event'})


def _task_kind(task_kind, kind=''):
    k = str(kind or '').strip()
    if k in ALLOWED_KINDS:
        return k
    tk = str(task_kind or '').strip().lower()
    mapping = {
        'lyric': 'lyric', 'subtitle': 'lyric', 'smart_lyric': 'lyric', 'pregen': 'lyric',
        'asr': 'asr', 'songid': 'songid', 'strip': 'strip', 'karaoke': 'strip',
        'media': 'media',
    }
    return mapping.get(tk, 'sys')


def record_task_start(task_kind, name, key='', title='', gpu=False, kind='', detail=''):
    """记录一项重型/长耗时任务开始（status=running，phase=start，附带是否使用 GPU 标记）。"""
    kk = _task_kind(task_kind, kind)
    key_s = str(key or '')[:80]
    title_s = str(title or '')[:120]
    gpu_b = bool(gpu)
    det = detail or ('任务开始；key=%s；标题=%s；使用GPU=%s' % (key_s or '-', title_s or '-', '是' if gpu_b else '否'))
    return log_event(kk, str(name or '任务')[:120], detail=det[:600], status='running',
                     extra={'phase': 'start', 'task': str(task_kind or kk)[:40], 'key': key_s,
                            'title': title_s, 'gpu': gpu_b})


def record_task_end(task_kind, name, key='', title='', duration_ms=0, files=None, status='ok',
                    result='', gpu=False, kind='', detail=''):
    """记录一项任务结束（status=ok/error/info，附带耗时、结果、输出文件路径与是否用 GPU）。"""
    kk = _task_kind(task_kind, kind)
    key_s = str(key or '')[:80]
    title_s = str(title or '')[:120]
    gpu_b = bool(gpu)
    res_s = str(result or '')[:200]
    det = detail or ('任务结束；key=%s；标题=%s；结果=%s；使用GPU=%s；耗时=%.1fms' % (
        key_s or '-', title_s or '-', res_s or status, '是' if gpu_b else '否', float(duration_ms or 0.0)))
    return log_event(kk, str(name or '任务')[:120], detail=det[:600], duration_ms=duration_ms,
                     files=files, status=status,
                     extra={'phase': 'end', 'task': str(task_kind or kk)[:40], 'key': key_s,
                            'title': title_s, 'gpu': gpu_b, 'result': res_s})


# ---------------------------------------------------------------------------
# 系统空闲探测 + 后台自动 GPU 任务统一闸门（后台字幕限流防死机）
# ---------------------------------------------------------------------------
_IDLE_CACHE = {'ts': 0.0, 'val': -1}
BG_IDLE_MIN_MS = 5000.0        # 用户至少静止 5 秒才视为系统空闲（可用 BM_BG_IDLE_MIN_MS 覆盖）
BG_GATE_LOG_INTERVAL = 30.0    # 同一原因 30 秒内只写一条监控日志，防刷屏


def system_idle_ms(force=False):
    """系统级用户空闲毫秒（复用 Windows GetLastInputInfo，1 秒缓存）；无法获取返回 -1。"""
    now = time.time()
    if not force and (now - _IDLE_CACHE['ts']) < 1.0:
        return int(_IDLE_CACHE['val'])
    val = -1
    try:
        if os.name == 'nt':
            import ctypes

            class _LASTINPUTINFO(ctypes.Structure):
                _fields_ = [('cbSize', ctypes.c_uint), ('dwTime', ctypes.c_uint)]

            lii = _LASTINPUTINFO()
            lii.cbSize = ctypes.sizeof(lii)
            u32 = ctypes.windll.user32
            k32 = ctypes.windll.kernel32
            u32.GetLastInputInfo(ctypes.byref(lii))
            ticks64 = int(k32.GetTickCount64()) if hasattr(k32, 'GetTickCount64') else int(k32.GetTickCount())
            val = int(((ticks64 & 0xFFFFFFFF) - (lii.dwTime & 0xFFFFFFFF)) & 0xFFFFFFFF)
    except Exception:
        val = -1
    _IDLE_CACHE.update({'ts': now, 'val': val})
    return val


def _bg_gate_log(task, key, res):
    """把闸门拒绝/排队原因节流写入监控日志（只写原因，不执行任何任务）。"""
    try:
        queued = bool(res.get('queued'))
        code = str(res.get('code') or '')
        name = ('后台字幕任务排队暂缓' if queued else '后台字幕任务已跳过')
        kind_l = 'lyric' if ('字幕' in str(task or '') or code == 'mode_disabled') else 'sys'
        log_throttled(
            kind_l, name,
            '%s|%s|%s' % (code, str(task or '-'), str(key or '-')),
            min_interval=BG_GATE_LOG_INTERVAL,
            detail='任务=%s%s；原因码=%s；模式=%s；%s' % (
                str(task or '-'), ('；key=' + str(key)) if key else '', code,
                res.get('mode') or '-', res.get('reason') or ''),
            status='info',
        )
    except Exception:
        pass


def bg_auto_gate(task='后台字幕任务', key='', idle_min_ms=None, check_gpu=True, check_idle=True):
    """后台自动重型字幕/识别任务的统一闸门（只检查并节流写原因，绝不执行任务）。

    规则：
    1. 模式硬闸门：只有 bg_auto_gen=True（K歌字幕火力全开模式）允许后台自动 GPU 字幕任务；
       normal / wallpaper / karaoke_hardsub 一律 allow=False（跳过，不排队）。
    2. 并发互斥：已有其它 GPU 重型任务在跑或排队时 allow=False 且 queued=True（禁止并发多个 GPU 字幕任务）。
    2.5) 性能保护（perf_guard）：启用且已节流(hot)或显卡利用率超过保护上限（100-reserve_pct，默认 70%）时
         allow=False 且 queued=True，原因码 perf_guard（仅约束后台自动任务，不影响手工触发任务）。
    3. 显卡负载：GPU 利用率 > GpuGuard.high_gpu_threshold 时 allow=False 且 queued=True。
    4. 系统空闲：用户刚有键鼠输入（空闲 < idle_min_ms）时 allow=False 且 queued=True（忙时排队）。
    返回 {'allow','queued','code','reason','mode','idle_ms','gpu_pct','retry_sec'}。
    """
    res = {
        'allow': False, 'queued': False, 'code': 'ok', 'reason': '',
        'mode': '', 'idle_ms': None, 'gpu_pct': None, 'retry_sec': 3.0,
    }
    # 1) 模式硬闸门（导入失败时按最严格策略拒绝，绝不误启动后台 GPU 任务）
    mode = 'normal'
    bg_auto = False
    try:
        import play_modes as _pm
        try:
            mode = str(_pm.get_mode() or 'normal')
        except Exception:
            mode = 'normal'
        try:
            bg_auto = bool(_pm.bg_subtitle_auto_enabled())
        except Exception:
            bg_auto = (mode == 'ktv')
    except Exception:
        mode = 'normal'
        bg_auto = False
    res['mode'] = mode
    if not bg_auto:
        res['code'] = 'mode_disabled'
        res['queued'] = False
        res['reason'] = '当前模式 %s（bg_auto_gen=false），非 K歌字幕模式禁止自动启动高负载 GPU 字幕任务' % (mode or 'normal')
        _bg_gate_log(task, key, res)
        return res

    # 2) GPU 并发互斥 + 3) 显卡外部高负载让路
    if check_gpu:
        gpu_pct = 0.0
        try:
            gpu_pct = float(gpu_util_pct())
        except Exception:
            gpu_pct = 0.0
        res['gpu_pct'] = round(gpu_pct, 1)
        # 2.5) 性能保护闸门（perf_guard）：已节流(hot) 或 GPU 超保护上限时排队跳过，原因码 perf_guard
        #      只挡后台自动 GPU 任务（手工触发路径不经过本闸门），绝不执行任何真实任务
        try:
            import perf_guard as _pgd
            _pg_reason = _pgd.block_reason(gpu_pct)
        except Exception:
            _pg_reason = ''
        if _pg_reason:
            res['code'] = 'perf_guard'
            res['queued'] = True
            res['retry_sec'] = 6.0
            res['reason'] = _pg_reason + '，后台 GPU 字幕/识曲/消音任务排队等待'
            _bg_gate_log(task, key, res)
            return res
        busy_guard = False
        try:
            busy_guard = bool(gpu_guard_busy() and not gpu_guard_in_slot())
        except Exception:
            busy_guard = False
        thr_gpu = 80.0
        try:
            thr_gpu = float(GPU_GUARD.high_gpu_threshold)
        except Exception:
            thr_gpu = 80.0
        if busy_guard:
            res['code'] = 'gpu_busy'
            res['queued'] = True
            res['retry_sec'] = 3.0
            res['reason'] = '已有其它 GPU 重型任务运行或排队（禁止并发多个 GPU 字幕任务），本次排队等待'
        elif gpu_pct > thr_gpu:
            res['code'] = 'gpu_high'
            res['queued'] = True
            res['retry_sec'] = 5.0
            res['reason'] = '显卡利用率 %.0f%% 高于阈值 %.0f%%，本次排队等待避免叠负载' % (gpu_pct, thr_gpu)

    # 4) 系统空闲检查（忙时排队，不抢用户操作时的 CPU/GPU）
    if res['code'] == 'ok' and check_idle:
        try:
            im = int(system_idle_ms())
        except Exception:
            im = -1
        res['idle_ms'] = im
        if im >= 0:
            try:
                thr_ms = float(idle_min_ms if idle_min_ms is not None
                               else (str(os.environ.get('BM_BG_IDLE_MIN_MS') or '').strip() or BG_IDLE_MIN_MS))
            except Exception:
                thr_ms = BG_IDLE_MIN_MS
            if im < thr_ms:
                res['code'] = 'user_active'
                res['queued'] = True
                res['retry_sec'] = 4.0
                res['reason'] = '用户正在使用电脑（系统空闲 %.1f 秒 < %.1f 秒），忙时排队暂缓' % (
                    im / 1000.0, thr_ms / 1000.0)

    if res['code'] == 'ok':
        res['allow'] = True
        res['reason'] = '通过：模式=%s；系统空闲=%s ms；GPU=%s%%' % (
            mode, res.get('idle_ms'), res.get('gpu_pct'))
        return res
    _bg_gate_log(task, key, res)
    return res


def _files_from_result(val, depth=0):
    """从函数返回值 dict 中尽量提取本地输出文件路径。"""
    out = []
    if depth > 2 or not isinstance(val, dict):
        return out
    for fk in ('path', 'out', 'file', 'file_path', 'output', 'cache_path', 'cache_p'):
        v = val.get(fk)
        if isinstance(v, str) and v.strip() and not v.startswith(('http://', 'https://', '/api/')):
            # 仅当像文件路径（含扩展名或盘符/斜杠）时收录
            if ('.' in os.path.basename(v)) or os.path.exists(v):
                out.append(v)
    for f in _norm_files(val.get('files')):
        if f not in out:
            out.append(f)
    return _norm_files(out)


def trace(name=None):
    """装饰器：记录函数开始时刻、耗时毫秒、产物文件与异常（异常原样 raise）。

    支持 @trace、@trace()、@trace('自定义名称') 三种写法。
    """
    def _decorator(fn):
        label = name if isinstance(name, str) and name else (fn.__name__)

        @functools.wraps(fn)
        def _wrapped(*args, **kwargs):
            t0 = time.perf_counter()
            start_hms = _fmt_hms_ms()
            key_hint = ''
            try:
                for a in args[:1]:
                    if isinstance(a, dict) and (a.get('key') or a.get('bvid')):
                        key_hint = ' key=%s' % (a.get('key') or a.get('bvid'))
            except Exception:
                pass
            try:
                res = fn(*args, **kwargs)
            except Exception as e:
                dur_ms = (time.perf_counter() - t0) * 1000.0
                log_event('func', label,
                          detail='开始 %s%s · 异常 %s: %s' % (start_hms, key_hint, type(e).__name__, str(e)[:200]),
                          duration_ms=dur_ms, status='error')
                raise
            dur_ms = (time.perf_counter() - t0) * 1000.0
            files = _files_from_result(res)
            extra_info = ''
            if isinstance(res, dict):
                if res.get('from_cache') or res.get('cached'):
                    extra_info = ' · 命中本地缓存'
                elif res.get('ok') is False and res.get('error'):
                    extra_info = ' · 返回错误：%s' % str(res.get('error'))[:80]
            log_event('func', label,
                      detail='开始 %s%s · 耗时 %.1fms%s' % (start_hms, key_hint, dur_ms, extra_info),
                      duration_ms=dur_ms, files=files, status='ok')
            return res
        return _wrapped

    if callable(name):
        fn0 = name
        name = None
        return _decorator(fn0)
    return _decorator


# ---------------------------------------------------------------------------
# 本地成果索引（防重复烧算力 + 方便定位文件）
# ---------------------------------------------------------------------------
_ART_LOCK = threading.RLock()
_ART = {'loaded': False, 'items': {}, 'mtime': 0.0, 'last_disk_check': 0.0}
_MAX_ARTIFACTS = 6000


def _art_index_path():
    return os.path.join(monitor_dir(), 'artifacts_index.json')


def _load_artifacts_locked(force=False):
    p = _art_index_path()
    now = time.time()
    if _ART['loaded'] and not force:
        # 每 3 秒检查一次磁盘 mtime，兼容其它进程追加写入；内存中的新写入优先保留
        if now - _ART['last_disk_check'] < 3.0:
            return
    _ART['last_disk_check'] = now
    try:
        mtime = os.path.getmtime(p)
    except Exception:
        mtime = 0.0
    if _ART['loaded'] and not force and mtime <= _ART['mtime']:
        return
    items = {}
    if mtime > 0:
        try:
            with open(p, 'r', encoding='utf-8') as f:
                j = json.load(f)
            raw = j.get('items') if isinstance(j, dict) else None
            if isinstance(raw, dict):
                items = {str(k): v for k, v in raw.items() if isinstance(v, dict)}
            elif isinstance(j, list):
                for v in j:
                    if isinstance(v, dict) and v.get('type') and v.get('key'):
                        items['%s:%s' % (v['type'], v['key'])] = v
        except Exception:
            items = {}
    if _ART['loaded'] and _ART['items']:
        # 合并内存里尚未落盘的更新项
        for k, v in _ART['items'].items():
            old = items.get(k)
            if not old or float(v.get('updated_at') or 0) >= float(old.get('updated_at') or 0):
                items[k] = v
    _ART['items'] = items
    _ART['mtime'] = mtime
    _ART['loaded'] = True


def _save_artifacts_locked():
    p = _art_index_path()
    d = {'version': 1, 'updated_ts': time.time(), 'items': _ART['items']}
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = '%s.tmp.%d' % (p, os.getpid())
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(d, f, ensure_ascii=False)
    os.replace(tmp, p)
    try:
        _ART['mtime'] = os.path.getmtime(p)
    except Exception:
        pass
    _ART['last_disk_check'] = time.time()


def _art_with_exists(art):
    d = dict(art)
    fps = [str(x) for x in (art.get('file_paths') or []) if x]
    exists_map = {}
    for p in fps:
        try:
            exists_map[p] = os.path.isfile(p)
        except Exception:
            exists_map[p] = False
    d['exists'] = bool(fps) and any(exists_map.values())
    d['all_exist'] = bool(fps) and all(exists_map.values())
    return d


def record_artifact(art_type, key, title, file_paths, lines_count=0, extra=None):
    """记录一项本地已生成成果。失败静默返回 None，不影响业务。"""
    try:
        t = str(art_type or '').strip() or 'other'
        k = str(key or '').strip()
        if not k:
            return None
        ex = dict(extra) if isinstance(extra, dict) else {}
        fps = _norm_files(file_paths)
        try:
            lc = int(lines_count or 0)
        except Exception:
            lc = 0
        entry = {
            'type': t,
            'key': k,
            'title': str(title or ex.get('match') or '')[:200],
            'label': str(ex.get('label') or ex.get('source_name') or ex.get('source') or '')[:80],
            'source': str(ex.get('source') or '')[:60],
            'file_paths': fps,
            'lines_count': lc,
            'updated_at': time.time(),
            'extra': ex,
        }
        with _ART_LOCK:
            _load_artifacts_locked()
            # 合并已有 file_paths，避免后写的局部文件覆盖掉已有主缓存文件路径
            old = _ART['items'].get('%s:%s' % (t, k))
            if old:
                if isinstance(old.get('extra'), dict):
                    mex = dict(old['extra'])
                    mex.update(entry['extra'])
                    entry['extra'] = mex
                merged = list(entry['file_paths'])
                for op in (old.get('file_paths') or []):
                    if op and op not in merged and os.path.isfile(op):
                        merged.append(op)
                entry['file_paths'] = merged[:20]
            _ART['items']['%s:%s' % (t, k)] = entry
            if len(_ART['items']) > _MAX_ARTIFACTS:
                ordered = sorted(_ART['items'].items(), key=lambda kv: float(kv[1].get('updated_at') or 0))
                for dk, _ in ordered[:len(_ART['items']) - _MAX_ARTIFACTS]:
                    _ART['items'].pop(dk, None)
            try:
                _save_artifacts_locked()
            except Exception:
                pass
        return _art_with_exists(entry)
    except Exception:
        return None


def get_artifact(art_type, key):
    with _ART_LOCK:
        _load_artifacts_locked()
        ent = _ART['items'].get('%s:%s' % (art_type, key))
        return _art_with_exists(ent) if ent else None


def list_artifacts(limit=300, art_type=None):
    """返回本地成果列表（按更新时间倒序），每条带 exists / all_exist 校验状态。"""
    try:
        lim = max(1, min(2000, int(limit or 300)))
    except Exception:
        lim = 300
    with _ART_LOCK:
        _load_artifacts_locked()
        vals = list(_ART['items'].values())
    if art_type:
        vals = [v for v in vals if v.get('type') == art_type]
    vals.sort(key=lambda v: -float(v.get('updated_at') or 0))
    return [_art_with_exists(v) for v in vals[:lim]]


def remove_artifact(art_type, key):
    """删除一条索引记录（不删除磁盘上的实际产物文件）。"""
    with _ART_LOCK:
        _load_artifacts_locked()
        existed = _ART['items'].pop('%s:%s' % (art_type, key), None) is not None
        if existed:
            try:
                _save_artifacts_locked()
            except Exception:
                pass
        return existed


_DISK_COUNT_CACHE = {'ts': 0.0, 'vals': {}}
_SONGID_FILES_CACHE = {'ts': 0.0, 'items': []}
_BACKFILL_TS = {'songid': 0.0, 'media': 0.0}
_ART_DISK_LIST_CACHE = {'ts': 0.0, 'items': []}
_ART_TYPE_LABELS = {
    'lyric': '歌词字幕',
    'strip': '去人声音伴',
    'songid': '听歌识曲',
    'translation': '歌词译文',
    'media': '音视频文件',
}
_MEDIA_SUB_LABELS = {
    'audio_cache': '自动音频缓存',
    'mv_cache': '自动视频缓存',
    'download_audio': '下载音频',
    'download_mv': '下载MV',
}


def _memory_key_title_maps():
    """只读内存曲库 key->歌名 映射（不 import 新模块、不发任何网络请求）。"""
    by_safe, by_bvid = {}, {}
    try:
        import sys
        app_mod = sys.modules.get('app')
        if app_mod is None:
            return by_safe, by_bvid
        lock = getattr(app_mod, 'LOCK', None)
        import re as _re
        items, adhoc = [], []
        if lock is not None:
            with lock:
                items = list((getattr(app_mod, 'STATE', {}) or {}).get('items') or [])
                adhoc = list((getattr(app_mod, 'ADHOC_ITEMS', {}) or {}).values())
        else:
            items = list((getattr(app_mod, 'STATE', {}) or {}).get('items') or [])
        for it in items + adhoc:
            if not isinstance(it, dict):
                continue
            t = str(it.get('title') or '').strip()
            if not t:
                continue
            k = str(it.get('key') or '').strip()
            b = str(it.get('bvid') or '').strip()
            if k:
                sk = _re.sub(r'[^0-9A-Za-z_\-]', '_', k)
                by_safe.setdefault(sk, (k, t))
            if b and b not in by_bvid:
                by_bvid[b] = t
    except Exception:
        pass
    return by_safe, by_bvid


def _songid_matched_files(force=False):
    """扫描 lyrics 目录下已成功匹配的 *.songid.json 识曲结果文件（15 秒缓存，纯本地只读）。"""
    now = time.time()
    if not force and now - _SONGID_FILES_CACHE['ts'] < 15.0 and _SONGID_FILES_CACHE['items']:
        return list(_SONGID_FILES_CACHE['items'])
    out = []
    try:
        ldir = paths.dir('lyrics')
        if os.path.isdir(ldir):
            suf = '.songid.json'
            for fn in os.listdir(ldir):
                if not fn.endswith(suf):
                    continue
                fp = os.path.abspath(os.path.join(ldir, fn))
                if not os.path.isfile(fp):
                    continue
                try:
                    with open(fp, 'r', encoding='utf-8') as f:
                        rec = json.load(f)
                    if not isinstance(rec, dict) or not rec.get('matched'):
                        continue
                    mt = os.path.getmtime(fp)
                except Exception:
                    continue
                key_s = str(rec.get('key') or fn[:-len(suf)]).strip()
                title_s = ('%s - %s' % (rec.get('title') or '', rec.get('artist') or '')).strip(' -') or key_s
                out.append({'path': fp, 'key': key_s, 'title': title_s, 'rec': rec, 'mtime': mt})
    except Exception:
        pass
    _SONGID_FILES_CACHE['ts'] = now
    _SONGID_FILES_CACHE['items'] = list(out)
    return out


def _backfill_songid_index(force=False):
    """把磁盘上已存在的成功识曲结果回填进 artifacts_index.json（保留真实时间戳，只读本地文件，单次原子落盘）。"""
    now = time.time()
    if not force and now - _BACKFILL_TS['songid'] < 30.0:
        return 0
    _BACKFILL_TS['songid'] = now
    files = _songid_matched_files()
    if not files:
        return 0
    added = 0
    try:
        with _ART_LOCK:
            _load_artifacts_locked()
            changed = False
            for it in files:
                k = it['key']
                fp = it['path']
                rec = it['rec']
                ik = 'songid:%s' % k
                old = _ART['items'].get(ik)
                if old:
                    fps = list(old.get('file_paths') or [])
                    if fp not in fps:
                        fps.append(fp)
                        old['file_paths'] = fps[:20]
                        changed = True
                    if not old.get('title') and it['title']:
                        old['title'] = it['title']
                        changed = True
                    continue
                ts = float(rec.get('ts') or 0) or float(it['mtime'] or now)
                _ART['items'][ik] = {
                    'type': 'songid',
                    'key': k,
                    'title': it['title'][:200],
                    'label': '听歌识曲',
                    'source': 'shazam',
                    'file_paths': [fp],
                    'lines_count': int(rec.get('lyric_count') or 0),
                    'updated_at': ts,
                    'extra': {
                        'source': 'shazam',
                        'label': '听歌识曲',
                        'matched': it['title'],
                        'title': rec.get('title') or '',
                        'artist': rec.get('artist') or '',
                        'origin_text': rec.get('origin_text') or '',
                    },
                }
                added += 1
                changed = True
            if changed:
                try:
                    _save_artifacts_locked()
                except Exception:
                    pass
    except Exception:
        return 0
    return added


def _backfill_media_index(force=False):
    """把本地已有自动缓存/已下载媒体路径批量回填到 artifacts_index.json（按 key 合并 file_paths）。"""
    now = time.time()
    if not force and now - _BACKFILL_TS['media'] < 60.0:
        return 0
    _BACKFILL_TS['media'] = now
    try:
        import cache_media as _cm
        rows = _cm.scan_local_media_files()
    except Exception:
        return 0
    if not rows:
        return 0
    added = 0
    try:
        with _ART_LOCK:
            _load_artifacts_locked()
            changed = False
            # 清理已无任何现存文件的 media 索引残留（媒体列表以真实存在的本地文件为准）
            for ik, iv in list(_ART['items'].items()):
                if (iv.get('type') or '') != 'media':
                    continue
                live_fps = [p for p in (iv.get('file_paths') or []) if p and os.path.isfile(p)]
                if not live_fps:
                    _ART['items'].pop(ik, None)
                    changed = True
                elif len(live_fps) != len(iv.get('file_paths') or []):
                    iv['file_paths'] = live_fps
                    changed = True
            for r in rows:
                k = str(r.get('key') or '').strip()
                p = str(r.get('path') or '').strip()
                if not k or not p or not os.path.isfile(p):
                    continue
                ik = 'media:%s' % k
                old = _ART['items'].get(ik)
                mt = float(r.get('mtime') or now)
                ex = {
                    'subtype': r.get('subtype') or 'audio_cache',
                    'source_type': r.get('source_type') or 'autocache',
                    'size_mb': r.get('size_mb') or 0.0,
                    'name': r.get('name') or os.path.basename(p),
                    'kind': r.get('kind') or 'audio',
                }
                if old:
                    fps = list(old.get('file_paths') or [])
                    if p not in fps:
                        fps.append(p)
                        old['file_paths'] = fps[:20]
                        changed = True
                    if not old.get('title') and r.get('title'):
                        old['title'] = str(r.get('title'))[:200]
                        changed = True
                    mex = dict(old.get('extra') or {})
                    for ek, ev in ex.items():
                        mex.setdefault(ek, ev)
                    old['extra'] = mex
                    continue
                _ART['items'][ik] = {
                    'type': 'media',
                    'key': k,
                    'title': str(r.get('title') or k)[:200],
                    'label': str(r.get('type_label') or ''),
                    'source': str(r.get('source_type') or ''),
                    'file_paths': [p],
                    'lines_count': 0,
                    'updated_at': mt,
                    'extra': ex,
                }
                added += 1
                changed = True
            if changed:
                try:
                    _save_artifacts_locked()
                except Exception:
                    pass
    except Exception:
        return 0
    return added


def _disk_artifact_counts():
    now = time.time()
    if now - _DISK_COUNT_CACHE['ts'] < 15.0 and _DISK_COUNT_CACHE['vals']:
        return dict(_DISK_COUNT_CACHE['vals'])
    vals = {'lyric': 0, 'strip': 0, 'songid': 0, 'translation': 0}
    try:
        import paths as _p
        ldir = _p.dir('lyrics')
        kdir = _p.dir('karaoke')
        for fn in os.listdir(ldir):
            if not fn.endswith('.json'):
                continue
            # 主歌词缓存是 <key>.json（排除各类 .xxx.json 附属缓存文件）
            if '.' in fn[:-5]:
                continue
            vals['lyric'] += 1
        for fn in os.listdir(ldir):
            if fn.endswith('.trans_v1.json'):
                vals['translation'] += 1
        if os.path.isdir(kdir):
            for fn in os.listdir(kdir):
                if fn.startswith('inst_') and fn.endswith('.m4a'):
                    vals['strip'] += 1
    except Exception:
        pass
    try:
        vals['songid'] = len(_songid_matched_files())
    except Exception:
        pass
    _DISK_COUNT_CACHE['ts'] = now
    _DISK_COUNT_CACHE['vals'] = dict(vals)
    return vals
def _artifact_counts():
    c = {'lyric': 0, 'strip': 0, 'songid': 0, 'translation': 0}
    with _ART_LOCK:
        _load_artifacts_locked()
        for v in _ART['items'].values():
            t = v.get('type')
            if t in c:
                c[t] += 1
    return c


def _fmt_ymd_hm(ts):
    try:
        if not ts:
            return ''
        return datetime.datetime.fromtimestamp(float(ts)).strftime('%Y-%m-%d %H:%M')
    except Exception:
        return ''


def _media_index_row_from_entry(v):
    ex = v.get('extra') if isinstance(v.get('extra'), dict) else {}
    fps = [str(x) for x in (v.get('file_paths') or []) if x]
    path = ''
    for fp in fps:
        if os.path.isfile(fp):
            path = fp
            break
    if not path and fps:
        path = fps[0]
    subtype = str(ex.get('subtype') or '')
    if subtype not in _MEDIA_SUB_LABELS:
        subtype = ('download_mv' if str(path).lower().endswith('.mp4') and 'downloads' in str(path).lower()
                   else 'download_audio' if 'downloads' in str(path).lower()
                   else 'mv_cache' if str(path).lower().endswith('.mp4') else 'audio_cache')
    sz_mb = ex.get('size_mb')
    mt = float(v.get('updated_at') or 0)
    exists = bool(path and os.path.isfile(path))
    if exists:
        try:
            sz_mb = round(os.path.getsize(path) / 1048576.0, 2)
            mt = os.path.getmtime(path)
        except Exception:
            pass
    try:
        sz_mb = round(float(sz_mb or 0.0), 2)
    except Exception:
        sz_mb = 0.0
    name = os.path.basename(path) if path else str(ex.get('name') or '')
    return {
        'type': 'media',
        'subtype': subtype,
        'type_label': _MEDIA_SUB_LABELS.get(subtype, '音视频文件'),
        'key': str(v.get('key') or ''),
        'title': str(v.get('title') or name or v.get('key') or ''),
        'name': name,
        'path': path,
        'file_paths': fps or ([path] if path else []),
        'size_mb': sz_mb,
        'mtime': mt,
        'updated_at': float(v.get('updated_at') or mt),
        'time_str': _fmt_ymd_hm(mt),
        'exists': exists,
        'source_type': str(ex.get('source_type') or ('download' if subtype.startswith('download') else 'autocache')),
    }


def _disk_nonmedia_artifact_files():
    """磁盘上已有但未全部进索引的字幕/消音/译文/识曲成果文件（15 秒缓存，纯本地）。"""
    now = time.time()
    if now - _ART_DISK_LIST_CACHE['ts'] < 15.0 and _ART_DISK_LIST_CACHE['items']:
        return list(_ART_DISK_LIST_CACHE['items'])
    out = []
    by_safe, by_bvid = _memory_key_title_maps()
    import re as _re
    bv_re = _re.compile(r'BV[0-9A-Za-z]{10}')
    ldir = paths.dir('lyrics')
    kdir = paths.dir('karaoke')

    def _resolve_key_title(raw_stem, fallback_title=''):
        mb = bv_re.search(raw_stem or '')
        bv = mb.group(0) if mb else ''
        if raw_stem in by_safe:
            rk, rt = by_safe[raw_stem]
            return rk, (rt or fallback_title)
        if bv and bv in by_bvid:
            return bv, (by_bvid[bv] or fallback_title)
        return str(raw_stem or ''), (fallback_title or str(raw_stem or ''))

    try:
        if os.path.isdir(ldir):
            for fn in os.listdir(ldir):
                fp = os.path.abspath(os.path.join(ldir, fn))
                if not os.path.isfile(fp):
                    continue
                try:
                    st = os.stat(fp)
                except Exception:
                    continue
                if fn.endswith('.trans_v1.json'):
                    stem = fn[:-len('.trans_v1.json')]
                    k, t = _resolve_key_title(stem)
                    out.append({'type': 'translation', 'subtype': 'translation', 'key': k,
                                'title': (t + '（译文）') if t else k, 'path': fp, 'mtime': st.st_mtime})
                elif fn.endswith('.json') and '.' not in fn[:-5]:
                    stem = fn[:-5]
                    k, t = _resolve_key_title(stem)
                    out.append({'type': 'lyric', 'subtype': 'lyric', 'key': k,
                                'title': t or stem, 'path': fp, 'mtime': st.st_mtime})
    except Exception:
        pass
    try:
        if os.path.isdir(kdir):
            for fn in os.listdir(kdir):
                if not (fn.startswith('inst_') and fn.endswith('.m4a')):
                    continue
                fp = os.path.abspath(os.path.join(kdir, fn))
                if not os.path.isfile(fp):
                    continue
                try:
                    st = os.stat(fp)
                except Exception:
                    continue
                stem = fn[:-4]
                raw_k = stem[7:] if (stem.startswith('inst_ai_') or stem.startswith('inst_v3_')) else stem[5:]
                k, t = _resolve_key_title(raw_k)
                out.append({'type': 'strip', 'subtype': 'strip', 'key': k,
                            'title': ('消音伴奏 · ' + t) if t else (t or fn[:-4]),
                            'path': fp, 'mtime': st.st_mtime})
    except Exception:
        pass
    try:
        for it in _songid_matched_files():
            out.append({'type': 'songid', 'subtype': 'songid', 'key': it['key'],
                        'title': it['title'], 'path': it['path'], 'mtime': it['mtime']})
    except Exception:
        pass
    _ART_DISK_LIST_CACHE['ts'] = now
    _ART_DISK_LIST_CACHE['items'] = list(out)
    return out


def _media_summary_from_scan():
    summary = {
        'media_cache_count': 0, 'media_cache_mb': 0.0,
        'download_count': 0, 'download_mb': 0.0,
        'media_count': 0, 'media_mb': 0.0,
    }
    try:
        import cache_media as _cm
        rows = _cm.scan_local_media_files()
        mc = [r for r in rows if r.get('source_type') != 'download']
        dl = [r for r in rows if r.get('source_type') == 'download']
        mc_mb = float(round(sum(float(r.get('size_mb') or 0.0) for r in mc), 1))
        dl_mb = float(round(sum(float(r.get('size_mb') or 0.0) for r in dl), 1))
        summary.update({
            'media_cache_count': len(mc),
            'media_cache_mb': mc_mb,
            'download_count': len(dl),
            'download_mb': dl_mb,
            'media_count': len(mc),
            'media_mb': mc_mb,
        })
    except Exception:
        pass
    return summary


def query_artifacts(art_type='all', kw='', limit=300):
    """查询本地媒体与全成果文件列表（纯本地磁盘 + 内存索引，绝不触发网络下载或 GPU 任务）。"""
    t_in = str(art_type or 'all').strip().lower()
    if t_in not in ('all', 'media', 'lyric', 'strip', 'songid', 'translation'):
        t_in = str(art_type or '').strip()
    try:
        lim = max(1, min(2000, int(limit or 300)))
    except Exception:
        lim = 300
    kw_terms = [w.lower() for w in str(kw or '').strip().split() if w]

    try:
        _backfill_songid_index()
        _backfill_media_index()
    except Exception:
        pass

    rows = []
    seen = set()

    def _push_path_row(row):
        p = str(row.get('path') or '').strip()
        if p:
            p = os.path.normpath(os.path.abspath(p))
            row['path'] = p
            fps = [os.path.normpath(os.path.abspath(str(x))) for x in (row.get('file_paths') or []) if x]
            row['file_paths'] = fps or [p]
            dk = os.path.normcase(p)
            if dk in seen:
                return
            seen.add(dk)
        else:
            row['file_paths'] = []
            row['exists'] = False
        rows.append(row)

    want_media = (t_in in ('all', 'media'))
    want_types = set()
    if t_in == 'all':
        want_types = {'lyric', 'strip', 'songid', 'translation'}
    elif t_in in ('lyric', 'strip', 'songid', 'translation'):
        want_types = {t_in}

    # 1) 媒体文件：以磁盘实时扫描为主（每个文件一行，subtype 精确）
    if want_media:
        try:
            import cache_media as _cm
            for r in _cm.scan_local_media_files():
                mt = float(r.get('mtime') or 0)
                _push_path_row({
                    'type': 'media',
                    'subtype': r.get('subtype') or 'audio_cache',
                    'type_label': _MEDIA_SUB_LABELS.get(r.get('subtype'), r.get('type_label') or '音视频文件'),
                    'key': str(r.get('key') or ''),
                    'title': str(r.get('title') or r.get('name') or ''),
                    'name': str(r.get('name') or os.path.basename(r.get('path') or '')),
                    'path': str(r.get('path') or ''),
                    'file_paths': [str(r.get('path') or '')] if r.get('path') else [],
                    'size_mb': round(float(r.get('size_mb') or 0.0), 2),
                    'mtime': mt,
                    'updated_at': mt,
                    'time_str': _fmt_ymd_hm(mt),
                    'exists': bool(r.get('path') and os.path.isfile(r.get('path'))),
                    'source_type': r.get('source_type') or 'autocache',
                })
        except Exception:
            pass

    # 2) 成果索引中的条目（含 index 中已记录但不在默认扫描目录内的 media 路径）
    with _ART_LOCK:
        _load_artifacts_locked()
        art_vals = list(_ART['items'].values())
    for v in art_vals:
        vt = v.get('type')
        if vt == 'media' and want_media:
            row = _media_index_row_from_entry(v)
            # 媒体文件仅合并仍真实存在于磁盘的索引路径（磁盘扫描已覆盖其余全部现存媒体文件）
            if row.get('path') and row.get('exists'):
                _push_path_row(row)
            continue
        if vt not in want_types:
            continue
        fps = [str(x) for x in (v.get('file_paths') or []) if x]
        path = ''
        for fp in fps:
            if os.path.isfile(fp):
                path = fp
                break
        if not path and fps:
            path = fps[0]
        if not path:
            continue
        exists = os.path.isfile(path)
        mt = float(v.get('updated_at') or 0)
        sz_mb = 0.0
        if exists:
            try:
                st = os.stat(path)
                mt = st.st_mtime
                sz_mb = round(st.st_size / 1048576.0, 2)
            except Exception:
                pass
        ex = v.get('extra') if isinstance(v.get('extra'), dict) else {}
        title_s = str(v.get('title') or ex.get('title') or v.get('key') or os.path.basename(path))
        _push_path_row({
            'type': vt,
            'subtype': str(ex.get('subtype') or vt),
            'type_label': _ART_TYPE_LABELS.get(vt, vt),
            'key': str(v.get('key') or ''),
            'title': title_s,
            'name': os.path.basename(path),
            'path': path,
            'file_paths': fps or [path],
            'size_mb': sz_mb,
            'mtime': mt,
            'updated_at': float(v.get('updated_at') or mt),
            'time_str': _fmt_ymd_hm(mt),
            'exists': exists,
        })

    # 3) 磁盘上其它字幕/消音/译文/识曲成果合并补齐（按绝对路径去重，已移走的索引路径仍保留 exists=False 供用户查看）
    if want_types:
        for it in _disk_nonmedia_artifact_files():
            if it.get('type') not in want_types:
                continue
            p = str(it.get('path') or '')
            dk = os.path.normcase(os.path.normpath(os.path.abspath(p)))
            if dk in seen:
                continue
            mt = float(it.get('mtime') or 0)
            exists = os.path.isfile(p)
            sz_mb = 0.0
            if exists:
                try:
                    sz_mb = round(os.path.getsize(p) / 1048576.0, 2)
                except Exception:
                    pass
            _push_path_row({
                'type': it['type'],
                'subtype': it.get('subtype') or it['type'],
                'type_label': _ART_TYPE_LABELS.get(it['type'], it['type']),
                'key': str(it.get('key') or ''),
                'title': str(it.get('title') or ''),
                'name': os.path.basename(p),
                'path': p,
                'file_paths': [p],
                'size_mb': sz_mb,
                'mtime': mt,
                'updated_at': mt,
                'time_str': _fmt_ymd_hm(mt),
                'exists': exists,
            })

    # 4) 关键词过滤（多词 AND，匹配标题/文件名/路径/key）
    if kw_terms:
        def _kw_ok(r):
            fps_s = ' '.join(r.get('file_paths') or [])
            hay = '%s %s %s %s %s' % (r.get('title') or '', r.get('name') or '',
                                      r.get('path') or '', r.get('key') or '', fps_s)
            hl = hay.lower()
            return all(t in hl for t in kw_terms)
        rows = [r for r in rows if _kw_ok(r)]

    rows.sort(key=lambda r: -float(r.get('mtime') or r.get('updated_at') or 0))
    total = len(rows)
    return {
        'ok': True,
        'items': rows[:lim],
        'total': total,
        'summary': _media_summary_from_scan(),
    }


# ---------------------------------------------------------------------------
# GPU 资源硬保护器 GpuGuard
# ---------------------------------------------------------------------------
def _nvidia_smi_exe():
    for c in (
        shutil.which('nvidia-smi'),
        os.path.join(os.environ.get('ProgramFiles') or r'C:\Program Files', 'NVIDIA Corporation', 'NVSMI', 'nvidia-smi.exe'),
        os.path.join(os.environ.get('SystemRoot') or r'C:\Windows', 'System32', 'nvidia-smi.exe'),
    ):
        try:
            if c and os.path.isfile(c):
                return c
        except Exception:
            pass
    return ''


class GpuGuard:
    """全局 GPU 重型任务互斥 + 外部负载让路 + 冷却缓冲节流（同线程可重入）。"""

    def __init__(self):
        self.max_concurrent = 1
        self.high_gpu_threshold = 80.0
        self.cooldown_sec = 3.0
        self.enabled = True
        self._mu = threading.Lock()
        self._state_lock = threading.Lock()
        self._tls = threading.local()
        self._last_end_mono = 0.0
        self._last_cooldown_until = 0.0
        self._active_task = None
        self._active_kind = ''
        self._active_started = 0.0
        self._queued = 0
        self._yielding = False
        self._yield_count = 0
        self._run_count = 0
        self._last_gpu_pct = 0.0
        self._smi_cache = {'ts': 0.0, 'val': 0.0, 'exe': None}

    def gpu_util_pct(self, force=False):
        """查询当前 N 卡 GPU 利用率（缓存 2s，超时 3s，无 N 卡/失败视为 0）。"""
        if (os.environ.get('BM_SIM_NO_GPU') or '').strip().lower() in ('1', 'true', 'yes', 'on'):
            return 0.0
        now = time.time()
        with self._state_lock:
            if not force and now - self._smi_cache['ts'] < 2.0:
                return float(self._smi_cache['val'] or 0.0)
            exe = self._smi_cache.get('exe')
        if exe is None:
            exe = _nvidia_smi_exe()
            with self._state_lock:
                self._smi_cache['exe'] = exe
        val = 0.0
        if exe:
            try:
                r = subprocess.run(
                    [exe, '--query-gpu=utilization.gpu', '--format=csv,noheader,nounits'],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=3, creationflags=NO_WIN,
                )
                if r.returncode == 0 and r.stdout:
                    first = r.stdout.decode('utf-8', 'replace').strip().splitlines()[0]
                    val = max(0.0, min(100.0, float(first.strip())))
            except Exception:
                val = 0.0
        with self._state_lock:
            self._smi_cache.update({'ts': time.time(), 'val': val})
            self._last_gpu_pct = val
        return val

    def busy(self):
        """是否有 GPU 重型任务正在跑或排队等锁（不含同线程重入判断）。"""
        with self._state_lock:
            return self._active_task is not None or self._queued > 0

    @contextlib.contextmanager
    def slot(self, task_name, kind='asr', timeout=180):
        """获取一个全局唯一 GPU 槽位。同一线程嵌套进入时直接透传，绝不死锁。

        - 互斥：self._mu 普通 Lock，跨线程严格同时最多 1 个任务执行；
        - 冷却：拿到 _mu 后先补齐距上次任务结束的 cooldown_sec 间隔（持锁睡眠，杜绝插队与饥饿）；
        - 让路：若显卡当前利用率 > high_gpu_threshold，每 2s 重查一次，最多让路 timeout 秒；
                超时后仍执行但并发严格为 1（绝不放弃互斥）。
        """
        depth = getattr(self._tls, 'depth', 0)
        if depth > 0:
            self._tls.depth = depth + 1
            try:
                yield self
            finally:
                self._tls.depth -= 1
            return

        name_s = str(task_name or '本地GPU任务')[:80]

        def _abort_req():
            try:
                import lyric_task_manager as _ltm
                return _ltm.is_current_thread_cancelled()
            except Exception:
                return False

        with self._state_lock:
            self._queued += 1
        acquired = False
        left_queue = [False]

        def _leave_queue_once():
            if not left_queue[0]:
                left_queue[0] = True
                with self._state_lock:
                    self._queued = max(0, self._queued - 1)

        try:
            # 可取消的排队等待：切歌/刷新打断时，排队中的旧任务 0.2s 内放弃排队并递减 _queued（不释放不属于自己的锁）
            try:
                while not self._mu.acquire(timeout=0.2):
                    if _abort_req():
                        raise RuntimeError('任务已取消：退出 GPU 槽位排队 ' + name_s)
            finally:
                _leave_queue_once()
            acquired = True
            if _abort_req():
                raise RuntimeError('任务已取消：已获得 GPU 槽位但任务作废 ' + name_s)
            with self._state_lock:
                # 1) 冷却缓冲（持锁内等待，保证任务结束 -> 下一任务开始间隔 >= cooldown_sec）
                cd = max(0.0, float(self.cooldown_sec or 0.0))
                gap = (self._last_end_mono + cd) - time.monotonic()
                if gap > 0:
                    self._last_cooldown_until = time.time() + gap
                while True:
                    remain_cd = (self._last_end_mono + cd) - time.monotonic()
                    if remain_cd <= 0:
                        break
                    if _abort_req():
                        raise RuntimeError('任务已取消：冷却等待中退出 ' + name_s)
                    time.sleep(min(remain_cd, 0.2))
                self._last_cooldown_until = time.time() + cd

            # 2) 外部 GPU 高负载让路
            t_wait0 = time.time()
            to_s = max(0.0, float(timeout if timeout is not None else 180.0))
            util = self.gpu_util_pct(force=(t_wait0 > 0))
            while self.enabled and util > float(self.high_gpu_threshold):
                elapsed = time.time() - t_wait0
                if elapsed >= to_s:
                    log_event('sys', 'GPU让路超时放行', status='info',
                              detail='等待 %.0fs 后显卡利用率仍 %.0f%%，开始单并发执行「%s」' % (elapsed, util, name_s))
                    break
                with self._state_lock:
                    self._yielding = True
                    self._yield_count += 1
                if elapsed == 0 or int(elapsed) % 10 < 2:
                    log_event('sys', 'GPU高负载主动让路', status='info',
                              detail='显卡利用率 %.0f%% > %.0f%%，暂停「%s」等待空闲' % (util, self.high_gpu_threshold, name_s))
                if _abort_req():
                    raise RuntimeError('任务已取消：GPU 高负载让路中退出 ' + name_s)
                # 0.25s 粒度睡眠，保证取消时及时醒来释放锁
                end_sl = time.time() + min(2.0, max(0.05, to_s - elapsed))
                while time.time() < end_sl:
                    if _abort_req():
                        raise RuntimeError('任务已取消：GPU 让路睡眠中退出 ' + name_s)
                    time.sleep(min(0.25, max(0.01, end_sl - time.time())))
                util = self.gpu_util_pct(force=True)

            with self._state_lock:
                self._yielding = False
                self._active_task = name_s
                self._active_kind = str(kind or 'asr')
                self._active_started = time.time()
                self._run_count += 1
            self._tls.depth = 1
            try:
                yield self
            finally:
                self._tls.depth = 0
                try:
                    _ab_end = bool(_abort_req())
                except Exception:
                    _ab_end = False
                with self._state_lock:
                    self._active_task = None
                    self._active_kind = ''
                    self._active_started = 0.0
                    if _ab_end:
                        # 被取消的任务不给下一首留下冷却惩罚，下一首可立即获得槽位
                        self._last_end_mono = 0.0
                        self._last_cooldown_until = 0.0
                    else:
                        self._last_end_mono = time.monotonic()
                        self._last_cooldown_until = time.time() + max(0.0, float(self.cooldown_sec or 0.0))
        finally:
            if acquired:
                self._mu.release()

    def status(self):
        with self._state_lock:
            return {
                'enabled': True,
                'max_concurrent': 1,
                'active_task': self._active_task,
                'active_kind': self._active_kind,
                'active_elapsed': round(time.time() - self._active_started, 1) if self._active_started else 0,
                'queued': int(self._queued),
                'high_gpu_threshold': int(self.high_gpu_threshold) if float(self.high_gpu_threshold).is_integer() else self.high_gpu_threshold,
                'cooldown_sec': float(self.cooldown_sec),
                'last_cooldown_until': round(self._last_cooldown_until, 3),
                'cooling': bool(self._last_cooldown_until > time.time()),
                'yielding': bool(self._yielding),
                'last_gpu_pct': round(float(self._last_gpu_pct or 0.0), 1),
                'run_count': int(self._run_count),
                'yield_count': int(self._yield_count),
            }


GPU_GUARD = GpuGuard()


def gpu_slot(task_name, kind='asr', timeout=180):
    return GPU_GUARD.slot(task_name, kind=kind, timeout=timeout)


def gpu_guard_status():
    return GPU_GUARD.status()


def gpu_guard_busy():
    return GPU_GUARD.busy()


def gpu_guard_in_slot():
    """当前线程是否已经持有 GpuGuard 槽位（用于避免自锁误判）。"""
    return int(getattr(GPU_GUARD._tls, 'depth', 0) or 0) > 0


def gpu_util_pct(force=False):
    return GPU_GUARD.gpu_util_pct(force=force)


# ---------------------------------------------------------------------------
# 查询与报告导出
# ---------------------------------------------------------------------------
def _read_tail_lines(fp, max_bytes=4 * 1024 * 1024):
    try:
        if not os.path.isfile(fp):
            return []
        sz = os.path.getsize(fp)
        with open(fp, 'rb') as f:
            if sz > max_bytes:
                f.seek(sz - max_bytes)
            raw = f.read()
        txt = raw.decode('utf-8', 'replace')
        lines = txt.splitlines()
        if sz > max_bytes and lines:
            lines = lines[1:]  # 丢弃可能被截断的首行
        return lines
    except Exception:
        return []


def _scan_recent(max_n, match_fn, max_bytes=8 * 1024 * 1024):
    """从今天往昨天（最多回溯 3 天）倒序扫描日志，收集满足 match_fn 的最多 max_n 条（最新在前）。"""
    out = []
    for off in range(0, 3):
        fp = _event_file(_today_str(-off))
        lines = _read_tail_lines(fp, max_bytes=max_bytes)
        for ln in reversed(lines):
            ln = ln.strip()
            if not ln:
                continue
            # 快速字符串预筛减少 JSON 解析开销
            try:
                ev = json.loads(ln)
            except Exception:
                continue
            if not isinstance(ev, dict):
                continue
            try:
                if match_fn(ev):
                    out.append(ev)
                    if len(out) >= max_n:
                        return out
            except Exception:
                continue
        if len(out) >= max_n:
            break
    return out


def query_logs(limit=200, kind='all', kw=''):
    """读取最近 N 条日志（最新在前）。kind 支持 'all' 或逗号分隔的多种 kind。"""
    try:
        lim = max(1, min(2000, int(limit or 200)))
    except Exception:
        lim = 200
    ks = set(s.strip() for s in str(kind or 'all').split(',') if s.strip())
    if not ks:
        ks = {'all'}
    kw_s = str(kw or '').strip().lower()

    def _m(ev):
        k = ev.get('kind')
        if 'all' not in ks and k not in ks:
            return False
        if kw_s:
            hay = '%s %s %s %s' % (ev.get('name') or '', ev.get('detail') or '',
                                   ev.get('kind_label') or '', ' '.join(ev.get('files') or []))
            if kw_s not in hay.lower():
                return False
        return True

    return _scan_recent(lim, _m)


def query_logs_paged(ev_type='all', page=1, limit=100, kw=''):
    """分页读取运行日志（最新在前）。GET /api/monitor/log?type=&page=&limit= 只读数据源。

    ev_type 支持 'all'、单个 kind 或逗号分隔多 kind；page 从 1 开始；最多回看 2000 条匹配项。
    """
    try:
        pg = max(1, int(page or 1))
    except Exception:
        pg = 1
    try:
        lim = max(1, min(500, int(limit or 100)))
    except Exception:
        lim = 100
    ks = set(s.strip() for s in str(ev_type or 'all').split(',') if s.strip())
    if not ks:
        ks = {'all'}
    kw_s = str(kw or '').strip().lower()
    need = min(2000, pg * lim + 1)

    def _m(ev):
        k = ev.get('kind')
        if 'all' not in ks and k not in ks:
            return False
        if kw_s:
            hay = '%s %s %s %s %s' % (ev.get('name') or '', ev.get('detail') or '', ev.get('kind_label') or '',
                                      ' '.join(ev.get('files') or []), ev.get('title') or '')
            if kw_s not in hay.lower():
                return False
        return True

    found = _scan_recent(need, _m)
    start = (pg - 1) * lim
    items = found[start:start + lim]
    has_more = (pg * lim) < len(found)
    return {
        'ok': True,
        'items': items,
        'logs': items,
        'total': len(found),
        'page': pg,
        'limit': lim,
        'has_more': bool(has_more),
        'type': str(ev_type or 'all'),
        'kw': str(kw or ''),
        'capped': len(found) >= 2000,
    }


def query_assets(art_type='all', kw='', limit=500):
    """本地成果索引只读查询（GET /api/monitor/assets）：歌词缓存、伴奏/消音、识曲结果、下载/缓存音视频。"""
    r = query_artifacts(art_type=art_type, kw=kw or '', limit=limit)
    r = r if isinstance(r, dict) else {}
    items = r.get('items') or []
    r.update({'ok': bool(r.get('ok', True)), 'items': items, 'total': int(r.get('total') or len(items))})
    return r


def top_slow_functions():
    """按函数名聚合最近 2000 次 func 调用耗时，返回平均耗时 Top 15。"""
    agg = {}
    for name, dur in list(_FUNC_TIMINGS):
        ent = agg.get(name)
        if not ent:
            agg[name] = [1, dur, dur]
        else:
            ent[0] += 1
            ent[1] += dur
            if dur > ent[2]:
                ent[2] = dur
    rows = []
    for name, (cnt, s, mx) in agg.items():
        rows.append({
            'name': name,
            'avg_ms': round(s / max(1, cnt), 1),
            'max_ms': round(mx, 1),
            'count': cnt,
            'total_ms': round(s, 1),
        })
    rows.sort(key=lambda r: (-r['avg_ms'], -r['max_ms']))
    return rows[:15]


_LOGCNT_CACHE = {'ts': 0.0, 'val': 0}


def _today_log_count():
    """统计当天日志文件实际行数（2s 缓存），保证重启后监控台计数连续真实。"""
    now = time.time()
    if now - _LOGCNT_CACHE['ts'] < 2.0:
        return _LOGCNT_CACHE['val']
    cnt = 0
    try:
        fp = _event_file()
        if os.path.isfile(fp):
            with open(fp, 'rb') as f:
                for _ in f:
                    cnt += 1
    except Exception:
        with _STATS_LOCK:
            cnt = int(_STATS['written'])
    with _STATS_LOCK:
        cnt = max(cnt, int(_STATS['written']))
    _LOGCNT_CACHE.update({'ts': now, 'val': cnt})
    return cnt


def overview():
    """监控台概览数据（与 GET /api/monitor/overview 契约一致）。"""
    sys_info = {'cpu_pct': None, 'gpu_pct': None, 'gpu_mem_mb': None, 'mem_used_mb': None}
    try:
        import perf_tasks as _ptm
        po = _ptm.overview() or {}
        if isinstance(po.get('sys'), dict):
            sys_info.update(po['sys'])
    except Exception:
        try:
            sys_info['gpu_pct'] = gpu_util_pct()
        except Exception:
            pass
    try:
        _backfill_songid_index()
        _backfill_media_index()
    except Exception:
        pass
    counts = _artifact_counts()
    dc = _disk_artifact_counts()
    for _k in ('lyric', 'strip', 'songid', 'translation'):
        counts[_k] = max(int(counts.get(_k) or 0), int(dc.get(_k) or 0))
    msum = _media_summary_from_scan()
    written = _today_log_count()
    try:
        import pre_gen as _pg
        pg_st = _pg.pregen_status()
    except Exception as e:
        pg_st = {'enabled': False, 'state': 'idle', 'cur_key': '', 'cur_name': '',
                 'stage': '', 'pct': 0, 'queue': [], 'done_today': [], 'completed_total': 0,
                 'message': '预生成模块未就绪：%s' % str(e)[:60]}
    return {
        'ok': True,
        'sys': sys_info,
        'stats': {
            'lyric_count': counts['lyric'],
            'strip_count': counts['strip'],
            'songid_count': counts['songid'],
            'translation_count': counts['translation'],
            'log_count': written,
            'log_dir': monitor_dir(),
            'media_count': int(msum.get('media_count') or 0),
            'media_mb': float(msum.get('media_mb') or 0.0),
            'download_count': int(msum.get('download_count') or 0),
            'download_mb': float(msum.get('download_mb') or 0.0),
        },
        'gpu_guard': gpu_guard_status(),
        'pregen': pg_st,
        'top_slow': top_slow_functions(),
    }


def _hw_report_lines():
    lines = []
    try:
        import hw_policy as _hwp
        ws = _hwp.workflow_summary() or {}
        lines.append('- GPU：%s（NVIDIA=%s，CUDA可用=%s）' % (
            ws.get('gpu_name') or '未检测到/未知', ws.get('has_nvidia'), ws.get('has_cuda')))
        lines.append('- CPU 核心数（有效调度）：%s；内存：%s GB' % (ws.get('cpu_cores'), ws.get('ram_gb')))
        lines.append('- 本地 ASR 运行时就绪：%s；当前模型：%s（%s）' % (
            ws.get('asr_runtime_ready'), ws.get('asr_model_effective_id') or '-', ws.get('asr_note') or '默认'))
    except Exception as e:
        lines.append('- 硬件摘要读取失败：%s' % str(e)[:100])
    try:
        import perf_tasks as _ptm
        si = (_ptm.overview() or {}).get('sys') or {}
        lines.append('- 当前实时负载：CPU %s%%，GPU %s%%，显存占用 %s MB，内存已用 %s MB' % (
            si.get('cpu_pct'), si.get('gpu_pct'), si.get('gpu_mem_mb'), si.get('mem_used_mb')))
    except Exception:
        pass
    return lines


def export_report():
    """生成本地 Markdown 错误与性能报告，返回 {'ok': True, 'path': ..., 'summary': ...}。"""
    now = datetime.datetime.now()
    fname = '错误与性能报告_%s.md' % now.strftime('%Y%m%d_%H%M%S')
    rdir = os.path.join(monitor_dir(), 'reports')
    os.makedirs(rdir, exist_ok=True)
    rp = os.path.abspath(os.path.join(rdir, fname))

    try:
        flush(timeout=2.5)
    except Exception:
        pass

    slow = top_slow_functions()
    errs = _scan_recent(50, lambda ev: ev.get('status') == 'error')
    ops = _scan_recent(30, lambda ev: ev.get('kind') in ('op', 'play'))
    all_recent = query_logs(limit=100, kind='all')
    slow_events = [e for e in all_recent if float(e.get('duration_ms') or 0) > 0]
    slow_events.sort(key=lambda e: -float(e.get('duration_ms') or 0))

    gg = gpu_guard_status()
    try:
        import pre_gen as _pg
        pg = _pg.pregen_status()
    except Exception as e:
        pg = {'state': 'idle', 'message': str(e)[:80], 'queue': [], 'done_today': [], 'completed_total': 0}

    L = []
    L.append('# 播放器错误与性能监控报告')
    L.append('')
    L.append('- 报告生成时间：%s' % now.strftime('%Y-%m-%d %H:%M:%S'))
    L.append('- 监控日志与成果索引目录：`%s`' % monitor_dir())
    L.append('')
    L.append('## 1. 系统与硬件信息')
    L.extend(_hw_report_lines())
    L.append('')
    L.append('## 2. GPU 资源保护器（GpuGuard）状态')
    L.append('- 启用硬保护：%s；最大并发重型 GPU 任务数：%s' % (gg.get('enabled'), gg.get('max_concurrent')))
    L.append('- 当前正在执行：%s；排队等锁线程数：%s；是否让路等待中：%s' % (
        gg.get('active_task') or '无', gg.get('queued'), gg.get('yielding')))
    L.append('- 外部高负载让路阈值：GPU 利用率 > %s%%；任务间冷却间隔：%s 秒' % (
        gg.get('high_gpu_threshold'), gg.get('cooldown_sec')))
    L.append('- 累计执行槽位次数：%s；累计触发高负载让路次数：%s' % (gg.get('run_count'), gg.get('yield_count')))
    L.append('')
    L.append('## 3. 闲时字幕预生成队列状态')
    L.append('- 状态：%s；自动开关 enabled：%s；累计已完成：%s' % (
        pg.get('state'), pg.get('enabled'), pg.get('completed_total')))
    L.append('- 当前曲目：%s（%s）；阶段：%s（%s%%）' % (
        pg.get('cur_name') or pg.get('cur_key') or '-', pg.get('cur_key') or '-',
        pg.get('stage') or '-', pg.get('pct')))
    L.append('- 中文状态说明：%s' % (pg.get('message') or '-'))
    q_items = pg.get('queue') or []
    if q_items:
        L.append('- 待处理队列（前 15 项）：')
        for it in q_items[:15]:
            L.append('  - `%s` %s（%s）' % (it.get('key'), it.get('title'), it.get('status')))
    L.append('')
    L.append('## 4. Top 慢函数耗时表（最近 2000 次函数调用统计）')
    L.append('')
    if slow:
        L.append('| 排名 | 函数名 | 调用次数 | 平均耗时 (ms) | 最大耗时 (ms) |')
        L.append('| --- | --- | --- | --- | --- |')
        for i, r in enumerate(slow, 1):
            L.append('| %d | `%s` | %d | %.1f | %.1f |' % (i, r['name'], r['count'], r['avg_ms'], r['max_ms']))
    else:
        L.append('（暂无 @trace / kind=func 函数耗时采样；下方列出近期耗时较长的业务事件供参考）')
    if slow_events:
        L.append('')
        L.append('近期耗时较长业务事件参考：')
        for e in slow_events[:10]:
            L.append('- `%s` %s — %.1f ms（%s）' % (e.get('time'), e.get('name'), float(e.get('duration_ms') or 0), e.get('detail')))
    L.append('')
    L.append('## 5. 最近 50 条错误记录（共找到 %d 条）' % len(errs))
    if errs:
        for i, e in enumerate(errs, 1):
            L.append('%d. `[%s]` **%s**（%s，耗时 %.1fms）' % (
                i, e.get('time'), e.get('name'), e.get('kind_label'), float(e.get('duration_ms') or 0)))
            L.append('   - 详情：%s' % str(e.get('detail') or '').replace('\n', ' '))
            for fp in (e.get('files') or []):
                L.append('   - 相关文件：`%s`' % fp)
    else:
        L.append('- 最近日志窗口内未发现 status=error 的错误事件。')
    L.append('')
    L.append('## 6. 最近 30 条用户操作与播放记录（共找到 %d 条）' % len(ops))
    if ops:
        for e in ops:
            L.append('- `%s` [%s] %s — %s' % (e.get('time'), e.get('kind_label'), e.get('name'), str(e.get('detail') or '').replace('\n', ' ')))
    else:
        L.append('- 最近日志窗口内暂无操作/播放记录（可通过 POST /api/monitor/op 上报前端操作）。')
    L.append('')
    L.append('## 7. 详细原始日志文件（.jsonl，可按时刻检索）')
    log_files = []
    try:
        for fn in os.listdir(monitor_dir()):
            if fn.startswith('events_') and fn.endswith('.jsonl'):
                log_files.append(os.path.join(monitor_dir(), fn))
    except Exception:
        pass
    log_files.sort(key=lambda p: -os.path.getmtime(p) if os.path.exists(p) else 0)
    if log_files:
        for p in log_files[:14]:
            try:
                kb = os.path.getsize(p) / 1024.0
            except Exception:
                kb = 0.0
            L.append('- `%s`（%.1f KB）' % (p, kb))
    else:
        L.append('- 今日日志文件路径（首条事件写入后自动生成）：`%s`' % _event_file())

    text = '\n'.join(L) + '\n'
    tmp = rp + '.tmp.%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
    os.replace(tmp, rp)

    summary = '已生成报告（慢函数 %d 项、错误样本 %d 条、操作/播放 %d 条）' % (len(slow), len(errs), len(ops))
    log_event('sys', '导出错误与性能报告', detail=summary + '：' + rp, files=[rp], status='ok')
    return {'ok': True, 'path': rp, 'summary': summary}
