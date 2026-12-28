# -*- coding: utf-8 -*-
"""EXE 内置本机识别工作进程（随 EXE 以 sys.executable --bm-asr-worker 启动，不依赖任何外部 Python 或外部模型目录）。

数据目录由父进程通过环境变量传入（BM_DATA_ROOT / BM_ASR_DIR / BM_LYRICS_DIR），
模型与 faster-whisper / ctranslate2 全部来自 EXE 自带资源。
"""
import os
import re
import sys
import json
import time
import glob
import threading
import traceback


def _read_json(p):
    try:
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _write_json(p, data):
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = p + '.tmp%d' % os.getpid()
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)
    except Exception:
        pass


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

def _other_worker_alive(beat_file):
    b = _read_json(beat_file)
    if not b:
        return False
    try:
        if time.time() - float(b.get('ts') or 0) > 5:
            return False
        pid = int(b.get('pid') or 0)
    except Exception:
        return False
    return bool(pid and pid != os.getpid() and _pid_alive(pid))


def setup_external_runtime():
    """把父进程传入的外置运行库目录（pip --target 安装）加入搜索路径与 DLL 目录。"""
    pkgs = (os.environ.get('BM_ASR_PKGS_DIR') or '').strip()
    if pkgs and os.path.isdir(pkgs):
        if pkgs not in sys.path:
            sys.path.insert(0, pkgs)
        for d in (pkgs, os.path.join(pkgs, 'ctranslate2'), os.path.join(pkgs, 'av')):
            if os.path.isdir(d):
                try:
                    os.add_dll_directory(d)
                except Exception:
                    pass


def main():
    setup_external_runtime()
    import paths
    parent_pid = 0
    for i, a in enumerate(sys.argv):
        if a == '--parent-pid' and i + 1 < len(sys.argv):
            try:
                parent_pid = int(sys.argv[i + 1])
            except Exception:
                pass

    asr_dir = paths.dir('asr')
    queue_dir = paths.asr_queue_dir()
    jobs_dir = paths.asr_jobs_dir()
    lyric_dir = paths.dir('lyrics')
    for d in (asr_dir, queue_dir, jobs_dir, lyric_dir):
        os.makedirs(d, exist_ok=True)
    beat_file = os.path.join(jobs_dir, '_worker.json')
    log_file = os.path.join(asr_dir, 'asr_watch.log')

    def log(*a):
        try:
            with open(log_file, 'a', encoding='utf-8') as f:
                f.write(time.strftime('%m-%d %H:%M:%S ') + ' '.join(str(x) for x in a) + '\n')
        except Exception:
            pass

    try:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
    except Exception:
        pass

    # 启动先清理超过 3 分钟的陈旧后台请求，防止历史积压一次性重跑吃满 CPU
    now = time.time()
    for p in glob.glob(os.path.join(queue_dir, '*.req')):
        try:
            rq = _read_json(p) or {}
            age = now - float(rq.get('at') or os.path.getmtime(p))
            if age > (1800 if int(rq.get('pri', 1) or 0) <= 0 else 180) and not rq.get('force'):
                os.remove(p)
                log('clean stale backlog req', os.path.basename(p), int(age))
        except Exception:
            pass

    if _other_worker_alive(beat_file):
        log('another worker alive, exit')
        return 0

    stop = threading.Event()
    state = {'busy': '', 'last_parent_chk': 0.0, 'last_active': time.time()}

    def beat_loop():
        while not stop.is_set():
            _write_json(beat_file, {'pid': os.getpid(), 'ts': time.time(), 'busy': state['busy']})
            stop.wait(1.5)

    threading.Thread(target=beat_loop, daemon=True).start()
    _write_json(beat_file, {'pid': os.getpid(), 'ts': time.time(), 'busy': ''})
    log('embedded worker start pid=%d py=%s frozen=%s' % (os.getpid(), sys.version.split()[0], getattr(sys, 'frozen', False)))

    import asr_worker
    asr_worker.LOG = os.path.join(asr_dir, 'asr.log')

    def pending_sorted():
        rows = []
        for p in glob.glob(os.path.join(queue_dir, '*.req')):
            rq = _read_json(p)
            if not isinstance(rq, dict):
                try:
                    os.remove(p)
                except Exception:
                    pass
                continue
            rows.append((-int(rq.get('pri', 1) or 0), float(rq.get('at') or 0), p, rq))
        rows.sort(key=lambda r: (r[0], r[1]))
        return rows

    keep = True
    while keep and not stop.is_set():
        try:
            keep = _tick(stop, state, parent_pid, pending_sorted, log, beat_file, jobs_dir, lyric_dir, asr_worker, queue_dir)
        except Exception:
            log('loop error', traceback.format_exc()[-600:])
        time.sleep(0.05)
    try:
        if _read_json(beat_file) and int((_read_json(beat_file) or {}).get('pid') or 0) == os.getpid():
            os.remove(beat_file)
    except Exception:
        pass
    return 0


def _tick(stop, state, parent_pid, pending_sorted, log, beat_file, jobs_dir, lyric_dir, asr_worker, queue_dir):
    if True:
        if parent_pid and time.time() - state['last_parent_chk'] > 3.0:
            state['last_parent_chk'] = time.time()
            if not _pid_alive(parent_pid):
                log('parent exited, worker exit')
                return False
        try:
            rows = pending_sorted()
        except Exception:
            rows = []
        if not rows:
            if time.time() - float(state.get('last_active') or 0) > 120.0:
                log('idle >120s, worker exits to release model memory')
                return False
            stop.wait(0.8)
            return True

        _prio, at, p, req = rows[0]
        try:
            os.remove(p)
        except Exception:
            pass
        key = str(req.get('key') or '').strip()
        if not key:
            return True
        age = time.time() - float(req.get('at') or at or time.time())
        max_age = 1800 if int(req.get('pri', 1) or 0) <= 0 else 240
        if age > max_age and not req.get('force'):
            log('skip expired auto req', key, int(age))
            return True

        sk_req = re.sub(r'[^0-9A-Za-z_\-]', '_', key)
        cmark = os.path.join(jobs_dir, sk_req + '.cancel')
        jpath = os.path.join(jobs_dir, sk_req + '.json')

        def _is_cancelled_req():
            try:
                cm = _read_json(cmark) or {}
                cts = float(cm.get('ts') or os.path.getmtime(cmark) if os.path.exists(cmark) else 0.0)
                return bool(cts and cts > float(req.get('at') or at or 0.0) + 1e-3)
            except Exception:
                return False

        if _is_cancelled_req():
            log('skip cancelled req', key)
            _write_json(jpath, {'status': 'cancelled', 'state': 'cancelled', 'key': key,
                                'cancelled': True, 'started': at or time.time(),
                                'finished': time.time(), 'lines': 0, 'error': '已取消'})
            return True

        out_path = req.get('out') or os.path.join(lyric_dir, re.sub(r'[^0-9A-Za-z_\-]', '_', key) + '.asr.json')
        t0 = time.time()
        state['busy'] = key
        _write_json(os.path.join(jobs_dir, re.sub(r'[^0-9A-Za-z_\-]', '_', key) + '.json'),
                    {'status': 'running', 'key': key, 'started': at or t0, 'worker_started': t0, 'lines': 0, 'error': ''})
        _write_json(beat_file, {'pid': os.getpid(), 'ts': time.time(), 'busy': key})
        log('job start', key)
        state['last_active'] = time.time()
        prev_req_at = os.environ.get('BM_ASR_REQ_AT')
        os.environ['BM_ASR_REQ_AT'] = str(float(req.get('at') or at or t0))
        try:
            res = asr_worker.transcribe(key, out_path)
        except Exception as e:
            log('transcribe failed', key, traceback.format_exc()[-300:])
            res = {'ok': False, 'source': 'asr', 'source_name': '本机识别字幕', 'error': str(e)[:160]}
        finally:
            if prev_req_at is None:
                os.environ.pop('BM_ASR_REQ_AT', None)
            else:
                os.environ['BM_ASR_REQ_AT'] = prev_req_at
        if _is_cancelled_req() or (isinstance(res, dict) and res.get('cancelled')):
            log('job cancelled after transcribe', key)
            try:
                if os.path.exists(out_path):
                    os.remove(out_path)
            except Exception:
                pass
            _write_json(jpath, {'status': 'cancelled', 'state': 'cancelled', 'key': key,
                                'cancelled': True, 'started': at or t0, 'finished': time.time(),
                                'lines': 0, 'error': '已取消'})
            state['busy'] = ''
            state['last_active'] = time.time()
            return True
        if not isinstance(res, dict):
            res = {'ok': False, 'source': 'asr', 'source_name': '本机识别字幕', 'error': '识别未返回有效结果'}
        res.setdefault('source', 'asr')
        res.setdefault('source_name', '本机识别字幕')
        _write_json(out_path, res)
        _write_json(os.path.join(jobs_dir, re.sub(r'[^0-9A-Za-z_\-]', '_', key) + '.json'),
                    {'status': 'done' if res.get('ok') else 'error', 'key': key, 'started': at or t0,
                     'finished': time.time(), 'error': res.get('error') or '',
                     'took': res.get('took') or round(time.time() - t0, 1),
                     'lines': len(res.get('lines') or [])})
        log('job done', key, 'ok=%s lines=%s took=%s' % (bool(res.get('ok')), len(res.get('lines') or []), res.get('took') or round(time.time() - t0, 1)))
        state['busy'] = ''
        state['last_active'] = time.time()

    return True
