#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日推荐定时任务入口：确保本地播放器服务在跑，然后调用 /api/rec/ensure 生成今天的歌单。
由 Windows 计划任务（每天 08:30）或 `每日推荐_定时任务.bat` 调用。
也支持命令行直接运行 `python daily_job.py`，会等待生成完成并把结果写入 daily_job.log。
"""
import os
import sys
import json
import time
import socket
import urllib.request

try:
    import paths as _paths
    BASE = _paths.project_root()
except Exception:
    BASE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(BASE, 'daily_job.log')
PORT_FILE = os.path.join(BASE, 'port.txt')
APP = os.path.join(BASE, 'app.py')
LOCK_FILE = os.path.join(BASE, '.daily_job.lock')
LOCK_STALE = 900  # 秒：上次异常退出残留的锁超过这个时间视为失效


def log(*a):
    line = time.strftime('[%Y-%m-%d %H:%M:%S] ') + ' '.join(str(x) for x in a)
    try:
        with open(LOG, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
    except Exception:
        pass


def today_str():
    return time.strftime('%Y-%m-%d')


def read_port():
    try:
        with open(PORT_FILE, 'r', encoding='utf-8') as f:
            return int((f.read() or '').strip() or 8766)
    except Exception:
        return 8766


def port_open(port):
    s = socket.socket()
    try:
        s.settimeout(0.5)
        return s.connect_ex(('127.0.0.1', port)) == 0
    finally:
        s.close()


def ensure_server(port):
    if port_open(port):
        return True
    exe = sys.executable
    pyw = os.path.join(os.path.dirname(exe), 'pythonw.exe')
    runner = pyw if os.path.exists(pyw) else exe
    try:
        import subprocess
        creation = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        subprocess.Popen([runner, '-X', 'utf8', APP], cwd=BASE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         creationflags=creation)
    except Exception as e:
        log('start server failed:', repr(e))
        return False
    for _ in range(60):
        time.sleep(0.5)
        if port_open(port):
            return True
    return False


def http_json(url, method='GET', timeout=30):
    data = b'{}' if method == 'POST' else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        body = r.read().decode('utf-8', 'replace')
    try:
        return json.loads(body)
    except Exception:
        return {'ok': False, 'error': 'bad json: ' + body[:120]}


def _acquire_lock():
    try:
        now = time.time()
        if os.path.exists(LOCK_FILE):
            try:
                age = now - os.path.getmtime(LOCK_FILE)
            except Exception:
                age = LOCK_STALE + 1
            if age < LOCK_STALE:
                return False
            try:
                os.remove(LOCK_FILE)
            except Exception:
                pass
        fd = os.open(LOCK_FILE, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        try:
            os.write(fd, ('%d %s\n' % (os.getpid(), today_str())).encode('utf-8'))
        finally:
            os.close(fd)
        return True
    except Exception:
        # 锁文件不可写时不阻塞主流程
        return True


def _release_lock():
    try:
        os.remove(LOCK_FILE)
    except Exception:
        pass


def _wait_pending(port, deadline):
    """另一个生成任务正在跑时，只读轮询 /api/library 等它结束"""
    last = ''
    while time.time() < deadline:
        time.sleep(5)
        try:
            lib = http_json('http://127.0.0.1:%d/api/library' % port, 'GET', timeout=30)
        except Exception as e:
            last = 'poll err: ' + repr(e)[:100]
            continue
        rec = lib.get('recommend') or {}
        d = rec.get('date') or ''
        n = len(rec.get('daily') or [])
        last = 'pending=%s date=%s daily=%d error=%s' % (rec.get('pending'), d, n, str(rec.get('error') or '')[:100])
        if not rec.get('pending'):
            return d == today_str() and n > 0, last
    return False, last


def main():
    if not _acquire_lock():
        log('another daily_job is running, skip this run')
        return 0
    try:
        port = read_port()
        if not ensure_server(port):
            log('server not reachable on port', port)
            return 1
        ensure_url = 'http://127.0.0.1:%d/api/rec/ensure?force=1' % port
        last_err = ''
        for attempt in range(1, 4):
            t0 = time.time()
            try:
                j = http_json(ensure_url, 'POST', timeout=300)
            except Exception as e:
                last_err = 'ensure request failed: ' + repr(e)[:160]
                log('attempt %d: %s' % (attempt, last_err))
                time.sleep(5 * attempt)
                continue
            log('ensure result (attempt %d, %.1fs): %s'
                % (attempt, time.time() - t0, json.dumps(j, ensure_ascii=False)[:400]))
            if j.get('ok') and not j.get('pending'):
                if j.get('skipped') or j.get('date') == today_str():
                    return 0
                last_err = 'ok but date mismatch: %s != %s' % (j.get('date'), today_str())
            elif j.get('pending') or j.get('busy'):
                ok_today, tail = _wait_pending(port, time.time() + 240)
                log('waited pending -> %s (fresh_today=%s)' % (tail, ok_today))
                if ok_today:
                    return 0
                last_err = 'pending timeout / not fresh: ' + tail
            else:
                last_err = str(j.get('error') or j)
                if '还没有登录' in last_err:
                    log('give up: B站未登录，无法生成今日推荐')
                    return 2
            time.sleep(3 * attempt)
        log('daily_job failed after retries (today=%s): %s' % (today_str(), last_err[:200]))
        return 2
    finally:
        _release_lock()


if __name__ == '__main__':
    sys.exit(main())
