#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻本机识别进程（Python 3.11 + faster-whisper）。由 启动B站音乐播放器.bat 启动；
也可以手动运行：  python.exe -X utf8 asr_watch.py

它只做两件事：
  1) 后台线程每 1.5 秒写一次心跳 asr_jobs/_worker.json（服务进程据此判断它是否在跑）
  2) 轮询 asr_queue/*.req 请求文件 → asr_worker.transcribe() → 写 lyrics/<key>.asr.json 和 asr_jobs/<key>.json
"""
import os
import re
import sys
import json
import time
import glob
import threading
import traceback

try:
    import paths as _paths
    HERE = _paths.project_root()
except Exception:
    HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import paths
_pkgs = (os.environ.get('BM_ASR_PKGS_DIR') or '').strip()
if _pkgs and os.path.isdir(_pkgs):
    if _pkgs not in sys.path:
        sys.path.insert(0, _pkgs)
    for _d in (_pkgs, os.path.join(_pkgs, 'ctranslate2'), os.path.join(_pkgs, 'av')):
        if os.path.isdir(_d):
            try:
                os.add_dll_directory(_d)
            except Exception:
                pass
os.chdir(paths.dir('asr'))

QUEUE_DIR = paths.asr_queue_dir()
JOBS_DIR = paths.asr_jobs_dir()
LYRIC_DIR = paths.dir('lyrics')
BEAT_FILE = os.path.join(JOBS_DIR, '_worker.json')
LOG_FILE = os.path.join(paths.dir('asr'), 'asr_watch.log')
for _d in (QUEUE_DIR, JOBS_DIR, LYRIC_DIR):
    os.makedirs(_d, exist_ok=True)

_BUSY = ['']          # 当前正在识别的 key（心跳里带上，便于服务端/排查）


def _safe(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')


def _log(*a):
    try:
        with open(LOG_FILE, 'a', encoding='utf-8') as f:
            f.write(time.strftime('%m-%d %H:%M:%S ') + ' '.join(str(x) for x in a) + '\n')
    except Exception:
        pass


def _read_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return None


def _write_json(path, data):
    tmp = path + '.tmp%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, path)


def _beat_loop(stop):
    while not stop.is_set():
        try:
            _write_json(BEAT_FILE, {'pid': os.getpid(), 'ts': time.time(), 'busy': _BUSY[0]})
        except Exception:
            pass
        stop.wait(1.5)


def _other_alive():
    """已有另一个识别进程在跑（心跳新鲜且进程存在）时本进程直接退出，避免重复占用资源。"""
    b = _read_json(BEAT_FILE)
    if not isinstance(b, dict):
        return False
    try:
        if time.time() - float(b.get('ts') or 0) > 5:
            return False
        pid = int(b.get('pid') or 0)
    except Exception:
        return False
    if not pid or pid == os.getpid():
        return False
    try:
        import ctypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        code = ctypes.c_ulong(0)
        k32.GetExitCodeProcess(h, ctypes.byref(code))
        k32.CloseHandle(h)
        return code.value == 259   # STILL_ACTIVE
    except Exception:
        return False


def _job_write(key, **kw):
    try:
        d = dict(kw)
        d['key'] = key
        _write_json(os.path.join(JOBS_DIR, _safe(key) + '.json'), d)
    except Exception:
        pass


def _process_one(asr_worker, k, at, p, req):
    try:
        os.remove(p)
    except Exception:
        pass
    key = str(req.get('key') or k)
    max_age = 1800 if int(req.get('pri', 1) or 0) <= 0 else 180
    if time.time() - at > max_age:
        _log('skip stale request', key, int(time.time() - at))
        _job_write(key, status='error', started=at, finished=time.time(), lines=0,
                   error='请求已过期，请重新点「本机识别」')
        return
    sk = _safe(key)
    cmark = os.path.join(JOBS_DIR, sk + '.cancel')

    def _cancelled():
        try:
            cm = _read_json(cmark) or {}
            cts = float(cm.get('ts') or (os.path.getmtime(cmark) if os.path.exists(cmark) else 0.0))
            return bool(cts and cts > float(at or 0) + 1e-3)
        except Exception:
            return False

    if _cancelled():
        _job_write(key, status='cancelled', started=at, finished=time.time(), lines=0, error='已取消')
        return
    out_path = req.get('out') or os.path.join(LYRIC_DIR, sk + '.asr.json')
    t0 = time.time()
    _BUSY[0] = key
    _job_write(key, status='running', started=at, worker_started=t0, error='', lines=0)
    try:
        _write_json(BEAT_FILE, {'pid': os.getpid(), 'ts': time.time(), 'busy': key})
    except Exception:
        pass
    _log('job start', key)
    res = None
    prev_ra = os.environ.get('BM_ASR_REQ_AT')
    os.environ['BM_ASR_REQ_AT'] = str(float(at or t0))
    try:
        res = asr_worker.transcribe(key, out_path)
    except Exception as e:
        _log('transcribe failed', key, repr(e)[:200])
        res = {'ok': False, 'source': 'asr', 'source_name': '本机识别字幕', 'error': str(e)[:160]}
    finally:
        if prev_ra is None:
            os.environ.pop('BM_ASR_REQ_AT', None)
        else:
            os.environ['BM_ASR_REQ_AT'] = prev_ra
    if _cancelled() or (isinstance(res, dict) and res.get('cancelled')):
        try:
            if os.path.exists(out_path):
                os.remove(out_path)
        except Exception:
            pass
        _job_write(key, status='cancelled', started=at, finished=time.time(), lines=0, error='已取消')
        _BUSY[0] = ''
        _log('job cancelled', key)
        return
    if not isinstance(res, dict):
        res = {'ok': False, 'source': 'asr', 'error': '识别进程没有返回结果'}
    res.setdefault('source', 'asr')
    res.setdefault('source_name', '本机识别字幕')
    try:
        _write_json(out_path, res)
    except Exception:
        _log('write result failed', key, traceback.format_exc()[-200:])
    _job_write(key, status='done' if res.get('ok') else 'error', started=at, finished=time.time(),
               error=res.get('error') or '', took=res.get('took') or round(time.time() - t0, 1),
               lines=len(res.get('lines') or []))
    _BUSY[0] = ''
    _log('job done', key, 'ok=%s lines=%d took=%s' % (bool(res.get('ok')), len(res.get('lines') or []),
                                                      res.get('took') or round(time.time() - t0, 1)))


def _set_low_priority():
    try:
        import ctypes
        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)
    except Exception:
        pass


def _clear_stale_queue():
    """启动时清掉超过 10 分钟前的积压请求文件，防止重启后重跑陈旧识别队列吃满 CPU。"""
    now = time.time()
    try:
        for p in glob.glob(os.path.join(QUEUE_DIR, '*.req')):
            try:
                if now - os.path.getmtime(p) > 600:
                    os.remove(p)
            except Exception:
                pass
    except Exception:
        pass


def main():
    try:
        import asr_setup
        if not asr_setup.is_ready():
            _log('asr optional component not installed, watcher exits without running')
            return 0
    except Exception:
        return 0
    _set_low_priority()
    _clear_stale_queue()
    if _other_alive():
        _log('another watcher alive, exit pid=%d' % os.getpid())
        return 0
    stop = threading.Event()
    beat = threading.Thread(target=_beat_loop, args=(stop,), daemon=True)
    beat.start()
    try:
        _write_json(BEAT_FILE, {'pid': os.getpid(), 'ts': time.time(), 'busy': ''})
    except Exception:
        pass
    _log('watcher start pid=%d py=%s' % (os.getpid(), sys.version.split()[0]))
    try:
        import asr_worker
    except Exception:
        _log('import asr_worker failed:', traceback.format_exc()[-400:])
        return 1
    idle_logged = False
    while True:
        try:
            files = glob.glob(os.path.join(QUEUE_DIR, '*.req'))
        except Exception:
            files = []
        if not files:
            if not idle_logged:
                _log('watching queue (idle)')
                idle_logged = True
            time.sleep(0.35)
            continue
        idle_logged = False
        reqs = []
        for p in files:
            req = _read_json(p)
            if not isinstance(req, dict) or not req.get('key'):
                try:
                    os.remove(p)
                except Exception:
                    pass
                continue
            reqs.append((float(req.get('at') or 0), p, req))
        reqs.sort(key=lambda x: (-int(x[2].get('pri', 1) or 0), x[0]))
        # 同一个 key 有多个请求时只做优先级最高/最新的那一个
        latest = {}
        for at, p, req in reqs:
            k = req['key']
            if k in latest:
                try:
                    os.remove(latest[k][1])
                except Exception:
                    pass
            latest[k] = (at, p, req)
        for k, (at, p, req) in sorted(latest.values(), key=lambda x: (-int(x[2].get('pri', 1) or 0), x[0])):
            try:
                _process_one(asr_worker, k, at, p, req)
            except Exception:
                _BUSY[0] = ''
                _log('process loop error', k, traceback.format_exc()[-500:])


if __name__ == '__main__':
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(0)
