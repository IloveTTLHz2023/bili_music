#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""独立弹幕小服务（127.0.0.1:8767）。

作用：主服务 8766 未重启、还没有 /api/danmaku 路由时，前端自动回退到这里拉 B 站弹幕，
无需重启 8766、不会打断正在播放的音乐。自带 CORS 头，只读本地曲库（不写 library.json）。
"""
import os
import json
import time
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import app
import danmaku

PORT = 8767
_LIB_MTIME = [0.0]
_LAST_RELOAD = [0.0]
_LOCK = threading.Lock()


def _ensure_lib():
    try:
        st = os.stat(app.LIB_PATH)
        now = time.time()
        if st.st_mtime != _LIB_MTIME[0] and now - _LAST_RELOAD[0] > 20:
            with _LOCK:
                app.load_library()
                _LIB_MTIME[0] = st.st_mtime
                _LAST_RELOAD[0] = now
    except Exception:
        pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Private-Network', 'true')
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def do_OPTIONS(self):
        self.send_response(204)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', '*')
        self.send_header('Access-Control-Allow-Private-Network', 'true')
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path == '/healthz':
            self._send(200, {'ok': True, 'port': PORT})
            return
        key = None
        if path.startswith('/api/danmaku/'):
            key = path[len('/api/danmaku/'):].strip('/')
        elif path.startswith('/dm/'):
            key = path[len('/dm/'):].strip('/')
        if key is None:
            self._send(404, {'ok': False, 'error': 'not found'})
            return
        try:
            _ensure_lib()
            item = app.find_item(key) or app.item_from_bvid(key)
            if not item:
                self._send(404, {'ok': False, 'error': '曲目不存在'})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            force = (qs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
            res = danmaku.list_danmaku(item, force=force)
            self._send(200 if res.get('ok') else 502, res)
        except Exception as e:
            self._send(500, {'ok': False, 'error': '弹幕服务出错：' + str(e)[:100]})


def main():
    try:
        app.load_library()
        _LIB_MTIME[0] = os.stat(app.LIB_PATH).st_mtime
    except Exception:
        pass
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), Handler)
    srv.daemon_threads = True
    srv.serve_forever(poll_interval=0.5)


if __name__ == '__main__':
    main()
