#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 站视频弹幕抓取（list.so XML 格式，标准库解压/解析，带本地磁盘缓存）。

每条弹幕紧凑存为 [time_sec, mode, size, color_int, text]：
  mode: 1/2/3 滚动，4 底部，5 顶部，6 反向滚动（7/8 高级弹幕在此降级忽略或按滚动处理）
"""
import os
import re
import json
import time
import zlib
import threading
import urllib.request
import xml.etree.ElementTree as ET

import app
import paths

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
CACHE_DIR = paths.dir('danmaku_cache')
os.makedirs(CACHE_DIR, exist_ok=True)

_TTL = 1800.0
_LOCK = threading.RLock()
_MEM = {}          # cid -> (ts, list)
MAX_ITEMS = 6000


def _decompress(raw):
    for wbits in (15, -15, 31):
        try:
            return zlib.decompress(raw, wbits)
        except Exception:
            continue
    return raw


def _fetch_xml(cid, bvid):
    op, _ = app.build_opener(app.full_cookie())
    url = 'https://api.bilibili.com/x/v1/dm/list.so?oid=%s' % cid
    req = urllib.request.Request(url, headers={
        'User-Agent': app.UA,
        'Referer': 'https://www.bilibili.com/video/%s' % (bvid or ''),
        'Accept': '*/*',
    })
    with op.open(req, timeout=18) as r:
        raw = r.read()
    xml_bytes = _decompress(raw)
    return xml_bytes


def _parse(xml_bytes):
    root = ET.fromstring(xml_bytes)
    out = []
    for d in root.iter('d'):
        p = (d.attrib or {}).get('p') or ''
        parts = p.split(',')
        if len(parts) < 4:
            continue
        txt = (d.text or '').strip()
        if not txt:
            continue
        try:
            t = max(0.0, float(parts[0]))
            mode = int(float(parts[1]))
            size = float(parts[2]) or 25.0
            color = int(float(parts[3]))
        except Exception:
            continue
        if mode in (7, 8):
            mode = 1
        elif mode not in (1, 2, 3, 4, 5, 6):
            mode = 1
        if len(txt) > 120:
            txt = txt[:118] + '…'
        out.append([round(t, 2), mode, round(size, 1), color, txt])
    out.sort(key=lambda x: x[0])
    if len(out) > MAX_ITEMS:
        # 弹幕过多时均匀抽样，保留时间轴分布
        step = len(out) / float(MAX_ITEMS)
        out = [out[int(i * step)] for i in range(MAX_ITEMS)]
    return out


def list_danmaku(item, force=False):
    cid = app.resolve_cid(item)
    if not cid:
        return {'ok': False, 'error': '拿不到该视频的 cid（弹幕分P标识）'}
    bvid = item.get('bvid') or ''
    cache_path = os.path.join(CACHE_DIR, '%s_%s.json' % (bvid or 'cid', cid))

    with _LOCK:
        mem = _MEM.get(cid)
        if not force and mem and time.time() - mem[0] < 120:
            return {'ok': True, 'bvid': bvid, 'cid': cid, 'count': len(mem[1]), 'danmaku': mem[1]}

    if not force:
        try:
            if os.path.isfile(cache_path) and time.time() - os.path.getmtime(cache_path) < _TTL:
                with open(cache_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                lst = data.get('danmaku') or []
                with _LOCK:
                    _MEM[cid] = (time.time(), lst)
                return {'ok': True, 'bvid': bvid, 'cid': cid, 'count': len(lst), 'danmaku': lst, 'cached': True}
        except Exception:
            pass

    try:
        lst = _parse(_fetch_xml(cid, bvid))
    except Exception as e:
        # 网络失败时尽量退回旧缓存
        try:
            with open(cache_path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            lst = data.get('danmaku') or []
            if lst:
                return {'ok': True, 'bvid': bvid, 'cid': cid, 'count': len(lst), 'danmaku': lst, 'stale': True}
        except Exception:
            pass
        app.log('danmaku fetch failed:', bvid, cid, repr(e)[:120])
        return {'ok': False, 'error': '弹幕获取失败：' + str(e)[:80]}

    with _LOCK:
        _MEM[cid] = (time.time(), lst)
    try:
        tmp = cache_path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump({'ts': time.time(), 'danmaku': lst}, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, cache_path)
    except Exception:
        pass
    return {'ok': True, 'bvid': bvid, 'cid': cid, 'count': len(lst), 'danmaku': lst}
