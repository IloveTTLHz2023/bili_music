#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机识别字幕（ASR）任务管理 —— 文件队列版（服务进程不创建任何子进程）。

  app.py（3.13 服务进程）: 写请求 asr_queue/*.req  →  读结果 lyrics/<key>.asr.json / asr_jobs/<key>.json
  asr_watch.py（3.11 常驻识别进程，由 启动B站音乐播放器.bat 启动）: 轮询 asr_queue → faster-whisper → 写结果
  心跳文件 asr_jobs/_worker.json 每 1.5 秒刷新，服务进程据此判断识别进程是否在跑。

接口（app.py 路由）：
  POST /api/asr/<key>[?force=1]   提交识别任务（已有结果会直接返回 done）
  GET  /api/asr/<key>             查询任务状态：{"status": "idle|running|done|error", ...}
  GET  /api/asr/info              运行环境与识别进程状态
"""
import os
import re
import sys
import json
import time
import glob
import threading
import subprocess

import app
import paths

BASE = paths.dir('asr')
LYRIC_DIR = paths.dir('lyrics')
QUEUE_DIR = paths.asr_queue_dir()
JOBS_DIR = paths.asr_jobs_dir()
for _d in (LYRIC_DIR, QUEUE_DIR, JOBS_DIR, BASE):
    try:
        os.makedirs(_d, exist_ok=True)
    except Exception:
        pass
WORKER = paths.resource_path('asr_worker.py')
WATCH = paths.resource_path('asr_watch.py')
BEAT_FILE = os.path.join(JOBS_DIR, '_worker.json')
NO_WIN = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
DETACHED = getattr(subprocess, 'DETACHED_PROCESS', 0) | getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)

_LOCK = threading.RLock()
_MEM = {}           # key -> (mtime, data)
_SEQ = [0]
_HEARTBEAT_FRESH = 5.0

# 带 faster-whisper / ctranslate2 的 Python 3.11 解释器候选
_PY_CANDS = [
    os.environ.get('BM_ASR_PY'),
    os.path.join(os.path.expanduser('~'), '.pyenv', 'pyenv-win', 'versions', '3.11.9', 'python.exe'),
    r'C:\Users\user\.pyenv\pyenv-win\versions\3.11.9\python.exe',
]


def _safe(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')


def find_asr_python():
    for p in _PY_CANDS:
        if p and os.path.exists(p):
            return p
    return None


def py_variants():
    """同一解释器的 pythonw.exe（无控制台窗口）优先，其次 python.exe。"""
    out = []
    for p in _PY_CANDS:
        if not p or not os.path.exists(p):
            continue
        d, n = os.path.split(p)
        w = os.path.join(d, n.lower().replace('python.exe', 'pythonw.exe'))
        for q in (w, p):
            if os.path.exists(q) and q not in out:
                out.append(q)
        if out:
            break
    return out


def result_path(key):
    return os.path.join(LYRIC_DIR, _safe(key) + '.asr.json')


def job_path(key):
    return os.path.join(JOBS_DIR, _safe(key) + '.json')


def cancel_path(key):
    return os.path.join(JOBS_DIR, _safe(key) + '.cancel')


def cancel_ts(key):
    """最近一次对该 key 发出取消的时间戳；新请求的 at 大于它时不被取消（新旧共存安全）。"""
    d = _read_json(cancel_path(key))
    if isinstance(d, dict) and d.get('ts'):
        try:
            return float(d.get('ts') or 0.0)
        except Exception:
            return 0.0
    try:
        return os.path.getmtime(cancel_path(key))
    except Exception:
        return 0.0


def is_req_cancelled(key, req_at):
    ct = cancel_ts(key)
    return bool(ct and ct > float(req_at or 0.0) + 1e-3)


def cancel_pending(keys=None, exclude_keys=None, reason='cancelled'):
    """取消文件队列里的待处理 ASR 请求，并为正在运行的任务写 .cancel 标记（worker 检查后立即停止且不落盘）。"""
    now = time.time()
    ex = set(exclude_keys or ())
    cand = set(str(k) for k in (keys or []) if k)
    if keys is None:
        cand |= {str(r[2].get('key') or '') for r in _pending_requests(None)}
        busy = (worker_beat() or {}).get('busy') or ''
        if busy:
            cand.add(str(busy))
        for p in glob.glob(os.path.join(JOBS_DIR, '*.json')):
            j = _read_json(p)
            if isinstance(j, dict) and j.get('status') in ('queued', 'running') and j.get('key'):
                cand.add(str(j.get('key')))
        cand.discard('')
    cand -= ex
    removed_req = 0
    for k in cand:
        before = len(_pending_requests(k))
        _clear_requests(k)
        removed_req += max(0, before - len(_pending_requests(k)))
        _write_json(cancel_path(k), {'ts': now, 'reason': str(reason or 'cancelled')[:120]})
        prev = _read_json(job_path(k)) or {}
        st_prev = prev.get('started') or prev.get('request_at') or now
        _write_json(job_path(k), {
            'status': 'cancelled', 'state': 'cancelled', 'key': k, 'cancelled': True,
            'started': st_prev, 'finished': now, 'error': str(reason or '已取消')[:120], 'lines': 0,
        })
    return {'ok': True, 'cancelled_keys': sorted(cand), 'removed_req': removed_req, 'ts': now}


def _read_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, data):
    try:
        tmp = path + '.tmp%d' % os.getpid()
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
        return True
    except Exception:
        return False


def read_result(key, max_age=None):
    """读取已有识别结果（dict 或 None）"""
    p = result_path(key)
    try:
        mt = os.path.getmtime(p)
    except Exception:
        return None
    if max_age and time.time() - mt > max_age:
        return None
    with _LOCK:
        hit = _MEM.get(key)
        if hit and hit[0] == mt:
            return hit[1]
    data = _read_json(p)
    if not isinstance(data, dict):
        return None
    data['cached'] = True
    data.setdefault('source', 'asr')
    data.setdefault('source_name', '本机识别字幕')
    with _LOCK:
        _MEM[key] = (mt, data)
    return data


def _mtime(key):
    try:
        return os.path.getmtime(result_path(key))
    except Exception:
        return 0


def worker_beat():
    b = _read_json(BEAT_FILE)
    return b if isinstance(b, dict) else None


def _pid_alive(pid):
    try:
        pid = int(pid or 0)
    except Exception:
        return True
    if pid <= 0:
        return True
    if os.name != 'nt':
        return True
    try:
        import ctypes, time as _t
        kernel = ctypes.windll.kernel32
        for _i in range(3):
            h = kernel.OpenProcess(0x1000, False, pid)
            if h:
                try:
                    code = ctypes.c_ulong(0)
                    kernel.GetExitCodeProcess(h, ctypes.byref(code))
                    return code.value == 259
                finally:
                    kernel.CloseHandle(h)
            _t.sleep(0.05)
        return True
    except Exception:
        return True

def worker_alive():
    b = worker_beat()
    if not b:
        return False
    try:
        age = time.time() - float(b.get('ts') or 0)
        if age < _HEARTBEAT_FRESH:
            return True
        # 心跳略旧但进程仍在（例如模型加载/系统休眠后）：5 秒内按存活处理，避免重复拉起
        return age < 8.0 and _pid_alive(b.get('pid'))
    except Exception:
        return False


def _pending_requests(key=None):
    out = []
    try:
        files = glob.glob(os.path.join(QUEUE_DIR, '*.req'))
    except Exception:
        files = []
    for p in files:
        req = _read_json(p)
        if not isinstance(req, dict):
            continue
        if key is not None and req.get('key') != key:
            continue
        out.append((float(req.get('at') or 0), p, req))
    out.sort(key=lambda x: x[0])
    return out


def _cleanup_stale_queue(max_age=180):
    now = time.time()
    for _at, p, req in _pending_requests(None):
        try:
            lim = 1800 if int(req.get('pri', 1) or 0) <= 0 else max_age
            if not req.get('force') and now - float(req.get('at') or now) > lim:
                os.remove(p)
        except Exception:
            pass


def _child_env():
    env = dict(os.environ)
    # 识别子进程是独立的本机 worker，不需要且不应继承宿主的外来 Python 注入路径
    # （如开发环境/沙箱的 PYTHONPATH=sitecustomize shim、PYTHONSTARTUP、PYTHONHOME），
    # 否则子解释器启动时可能被第三方 shim 干扰直接退出（实测 rc=5）。
    for _k in ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE'):
        env.pop(_k, None)
    env['PYTHONIOENCODING'] = 'utf-8'
    env['PYTHONUTF8'] = '1'
    env['BM_DATA_ROOT'] = paths.root_dir()
    env['BM_ASR_DIR'] = paths.dir('asr')
    env['BM_LYRICS_DIR'] = paths.dir('lyrics')
    try:
        import asr_setup
        if asr_setup.is_model_ready():
            env['BM_ASR_MODEL_DIR'] = asr_setup.effective_model_dir()
        if asr_setup.external_pkgs_ready():
            env['BM_ASR_PKGS_DIR'] = asr_setup.pkgs_dir()
    except Exception:
        pass
    if 'BM_ASR_MODEL_DIR' not in env:
        mdir = paths.resource_path(os.path.join('asr_models', 'faster-whisper-small'))
        if os.path.isdir(mdir):
            env['BM_ASR_MODEL_DIR'] = mdir
        elif os.path.isdir(os.path.join(paths.SOURCE_DIR, 'asr_models', 'faster-whisper-small')):
            env['BM_ASR_MODEL_DIR'] = os.path.join(paths.SOURCE_DIR, 'asr_models', 'faster-whisper-small')
    return env


def _worker_python_candidates():
    try:
        import asr_setup
        if asr_setup.external_pkgs_ready():
            return [sys.executable, os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')]
        lp = asr_setup.legacy_runtime_python()
        return [lp] if lp else []
    except Exception:
        return []


def _ensure_worker():
    """按需拉起本机识别工作进程（只有本地组件已安装就绪时才允许启动）。"""
    try:
        import asr_setup
        if not asr_setup.is_ready():
            return False
    except Exception:
        return False
    if worker_alive():
        return True
    _cleanup_stale_queue(180)
    logp = os.path.join(paths.dir('asr'), 'asr_watch.log')
    os.makedirs(paths.dir('asr'), exist_ok=True)
    env = _child_env()
    frozen = bool(getattr(sys, 'frozen', False))
    # 冷却：仅在“已存在的 worker 进程崩了”时短暂等待（2s）让内核/旧进程退出，不做长冷却
    _now = time.time()
    _fail_at = getattr(_ensure_worker, '_fail_at', 0.0)
    if _now - _fail_at < 2.0 and not worker_alive():
        return False
    tries = 3
    # 解释器候选：只使用已就绪的运行时（外置隔离运行库 + 当前解释器，或验证通过的旧 3.11）
    cands = []
    for c in ([None] if frozen else _worker_python_candidates()):
        if c and os.path.exists(c) and c not in cands:
            cands.append(c)
    if not frozen and not cands:
        return False
    if frozen:
        cands = [None]
    for _attempt in range(min(tries, max(1, len(cands)))):
        if worker_alive():
            _ensure_worker._fail_at = 0.0
            return True
        proc = None
        try:
            with open(logp, 'ab') as lf:
                if frozen:
                    cmd = [sys.executable, '--bm-asr-worker', '--parent-pid', str(os.getpid())]
                    proc = subprocess.Popen(cmd, cwd=paths.dir('asr'), env=env, stdin=subprocess.DEVNULL,
                                            stdout=lf, stderr=lf, creationflags=NO_WIN | 0x00004000)
                else:
                    py = cands[_attempt % len(cands)] or sys.executable
                    code0 = "import sys; sys.path.insert(0, %r); import asr_sub; sys.exit(asr_sub.main())" % paths.SOURCE_DIR
                    _NL = chr(10)
                    code = 'import sys, traceback' + _NL + 'try:' + _NL + '    ' + code0.replace('; ', _NL + '    ') + _NL + 'except SystemExit:' + _NL + '    raise' + _NL + 'except BaseException:' + _NL + '    sys.stderr.write(traceback.format_exc()[-1200:]); sys.exit(5)' + _NL
                    proc = subprocess.Popen([py, '-X', 'utf8', '-c', code, '--parent-pid', str(os.getpid())],
                                            cwd=paths.dir('asr'), env=env, stdin=subprocess.DEVNULL,
                                            stdout=lf, stderr=lf, creationflags=NO_WIN | 0x00004000)
        except Exception as e:
            try:
                with open(logp, 'a', encoding='utf-8') as lf:
                    lf.write(time.strftime('%H:%M:%S ') + 'spawn embedded worker failed: ' + repr(e)[:150] + '\n')
            except Exception:
                pass
            continue
        t0 = time.time()
        while time.time() - t0 < 2.2:
            if worker_alive():
                _ensure_worker._fail_at = 0.0
                return True
            if proc is not None and proc.poll() is not None:
                try:
                    with open(logp, 'a', encoding='utf-8') as lf:
                        lf.write(time.strftime('%H:%M:%S ') + 'worker exited early rc=%s after %.2fs pid=%s\n' % (proc.returncode, time.time() - t0, proc.pid))
                except Exception:
                    pass
                break
            time.sleep(0.25)
    ok = worker_alive()
    if not ok:
        _ensure_worker._fail_at = time.time()
    return ok


def _enqueue(key, force, out, pri=1):
    with _LOCK:
        _SEQ[0] += 1
        seq = _SEQ[0]
    now = time.time()
    name = '%d_%03d_%s.req' % (int(now * 1000), seq, _safe(key))
    req = {'key': key, 'force': bool(force), 'pri': int(pri), 'at': now, 'out': out}
    tmp = os.path.join(QUEUE_DIR, name + '.tmp')
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(req, f, ensure_ascii=False)
        os.replace(tmp, os.path.join(QUEUE_DIR, name))
    except Exception as e:
        app.log('asr enqueue failed:', repr(e)[:120])
        return 0
    return now


def _clear_requests(key):
    for _, p, _req in _pending_requests(key):
        try:
            os.remove(p)
        except Exception:
            pass


def start(key, force=False, prefetch=False):
    key = key or ''
    if not key:
        return {'ok': False, 'status': 'error', 'key': key, 'error': '缺少曲目 key'}
    pri = 2 if force else (0 if prefetch else 1)
    st = status(key)
    if not force:
        res = read_result(key)
        if res is not None:
            return {'ok': bool(res.get('ok')), 'status': 'done' if res.get('ok') else 'error', 'key': key,
                    'cached': True, 'error': res.get('error') or '', 'lines': len(res.get('lines') or [])}
        pend_same = _pending_requests(key)
        busy_key = (worker_beat() or {}).get('busy') or ''
        if st.get('status') == 'running' or pend_same:
            cur_pri = max([int((r[2] or {}).get('pri', 1) or 0) for r in pend_same] or [0])
            if busy_key == key and not pend_same:
                cur_pri = 2
            if cur_pri >= pri:
                # 已有同级/更高优先级请求在排队或正在识别，不重复入队
                return {'ok': True, 'status': 'running', 'key': key, 'started': st.get('started') or time.time()}
            # 当前是低优先级预取请求，用户正在播放/手动识别这首 → 升级优先级重新排到前面
            _clear_requests(key)
    try:
        import asr_setup
        if not asr_setup.is_ready():
            return {'ok': False, 'status': 'error', 'not_installed': True, 'key': key,
                    'error': '本机离线识别组件尚未安装（可在 设置 → 本机离线识别 中按需下载部署）'}
    except Exception:
        return {'ok': False, 'status': 'error', 'not_installed': True, 'key': key,
                'error': '本机离线识别组件未就绪'}
    out = result_path(key)
    if not force and not _pending_requests(key) and len(_pending_requests(None)) >= 24:
        return {'ok': True, 'status': 'deferred', 'key': key}
    if force:
        for p in (out, job_path(key)):
            try:
                os.remove(p)
            except Exception:
                pass
    _clear_requests(key)
    at = _enqueue(key, force, out, pri)
    if not at:
        return {'ok': False, 'status': 'error', 'key': key, 'error': '写入识别任务失败（目录不可写）'}
    _write_json(job_path(key), {'status': 'queued', 'key': key, 'started': at, 'request_at': at, 'pri': pri, 'error': ''})
    alive = _ensure_worker()
    if not alive and not worker_alive():
        return {'ok': True, 'status': 'running', 'state': 'starting', 'key': key, 'started': at}
    return {'ok': True, 'status': 'running', 'key': key, 'started': at}


def status(key):
    key = key or ''
    now = time.time()
    alive = worker_alive()
    job = _read_json(job_path(key))
    if isinstance(job, dict):
        stt = job.get('status')
        started = float(job.get('started') or job.get('request_at') or 0)
        if stt == 'cancelled':
            # 若取消之后又有新请求入队，则以新队列状态为准
            pend_c = _pending_requests(key)
            if not pend_c:
                return {'status': 'cancelled', 'state': 'cancelled', 'key': key,
                        'cancelled': True, 'error': job.get('error') or '已取消', 'started': started}
        if stt in ('done', 'error'):
            # 旧的“过期/失败”记录：如果现在已有更新的结果文件或已有排队请求，优先按结果/进行中处理
            res0 = read_result(key)
            if res0 is not None and _mtime(key) > started:
                out = {'status': 'done' if res0.get('ok') else 'error', 'key': key, 'error': res0.get('error') or '',
                       'took': res0.get('took') or round(now - started, 1), 'lines': len(res0.get('lines') or []),
                       'started': started}
                _write_json(job_path(key), dict(job, status=out['status'], error=out.get('error') or '',
                                                took=out.get('took'), lines=out.get('lines'), finished=now))
                return out
            if stt == 'error' and _pending_requests(key):
                return {'status': 'running', 'key': key, 'started': now, 'elapsed': 0.0, 'state': 'queued'}
            if stt == 'error' and res0 is None:
                # 上次失败（如进程未运行/过期）且没有可用结果：按 idle 处理，允许调用方重新开始
                return {'status': 'idle', 'key': key, 'last_error': job.get('error') or ''}
            return {'status': stt, 'key': key, 'error': job.get('error') or '', 'took': job.get('took'),
                    'lines': job.get('lines'), 'started': started}
        # queued / running → 看结果文件是否已经更新
        res = read_result(key)
        if res is not None and _mtime(key) >= started - 1.0:
            out = {'status': 'done' if res.get('ok') else 'error', 'key': key, 'error': res.get('error') or '',
                   'took': res.get('took') or round(now - started, 1), 'lines': len(res.get('lines') or []),
                   'started': started}
            _write_json(job_path(key), dict(job, status=out['status'], error=out.get('error') or '',
                                            took=out.get('took'), lines=out.get('lines'), finished=now))
            return out
        if not alive:
            try:
                import asr_setup as _as
                if not _as.is_ready():
                    return {'status': 'idle', 'key': key, 'not_installed': True}
            except Exception:
                pass
            if now - started <= 20:
                return {'status': 'running', 'key': key, 'started': started, 'elapsed': round(now - started, 1), 'state': 'starting'}
            # 尝试再拉起一次内置识别进程（旧积压崩溃残留或进程意外退出时自愈）
            if _ensure_worker():
                return {'status': 'running', 'key': key, 'started': started, 'elapsed': round(now - started, 1), 'state': 'starting'}
            msg = '内置本机识别进程未能运行，请再点一次「本机识别」重试'
            _write_json(job_path(key), dict(job, status='error', error=msg, finished=now))
            return {'status': 'error', 'key': key, 'error': msg, 'started': started}
        if now - started > 1500:
            msg = '本机识别超时（超过 25 分钟）'
            _write_json(job_path(key), dict(job, status='error', error=msg, finished=now))
            return {'status': 'error', 'key': key, 'error': msg, 'started': started}
        # 计算排队位置（手动优先任务排在前面）
        pos = 1
        if stt != 'running':
            pend_all = sorted(_pending_requests(None), key=lambda x: (-int(x[2].get('pri', 1) or 0), x[0]))
            for idx, (_a, _pp, _rq) in enumerate(pend_all):
                if _rq.get('key') == key:
                    pos = idx + 1
                    break
        busy = (worker_beat() or {}).get('busy') or ''
        return {'status': 'running', 'key': key, 'started': started, 'elapsed': round(now - started, 1), 'state': stt, 'position': pos, 'busy': busy}
    # 没有 job 记录：看有没有排队请求
    pend = _pending_requests(key)
    if pend:
        try:
            import asr_setup as _as
            if not _as.is_ready():
                _clear_requests(key)
                return {'status': 'idle', 'key': key, 'not_installed': True}
        except Exception:
            pass
        at, _p, _req = pend[-1]
        if alive or now - at <= 20:
            return {'status': 'running', 'key': key, 'started': at, 'elapsed': round(now - at, 1), 'state': 'queued'}
        if _ensure_worker():
            return {'status': 'running', 'key': key, 'started': at, 'elapsed': round(now - at, 1), 'state': 'queued'}
        return {'status': 'error', 'key': key, 'error': '内置本机识别进程未能运行，请再点一次「本机识别」重试'}
    res = read_result(key)
    if res:
        return {'status': 'done' if res.get('ok') else 'error', 'key': key, 'error': res.get('error') or '',
                'took': res.get('took'), 'lines': len(res.get('lines') or []), 'source_name': res.get('source_name')}
    return {'status': 'idle', 'key': key}


def info():
    b = worker_beat() or {}
    setup_st = {}
    try:
        import asr_setup
        setup_st = asr_setup.status()
    except Exception as e:
        setup_st = {'ready': False, 'model_ready': False, 'runtime_ready': False, 'error': repr(e)[:80]}
    return {'python': sys.executable, 'worker': True, 'watch': True,
            'model': bool(setup_st.get('model_ready')),
            'model_ready': bool(setup_st.get('model_ready')),
            'runtime_ready': bool(setup_st.get('runtime_ready')),
            'ready': bool(setup_st.get('ready')),
            'worker_alive': worker_alive(), 'worker_pid': b.get('pid'), 'worker_busy': b.get('busy') or '',
            'queued': len(_pending_requests())}
