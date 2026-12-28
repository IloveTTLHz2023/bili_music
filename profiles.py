#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按账号分开的本地「歌单资料架」。

每个账号 mid 一个目录 profiles/<mid>/：
  - library.json    该账号的收藏夹、曲库分类结果（切号回来直接秒载，免重新抓取分类）
  - cookie.txt      该账号上次有效登录 Cookie（用于一键切回原账号）
  - history.json    B 站播放历史（复用 rec.fetch_bili_history 接口）
  - watchlater.json 稍后再看列表
  - meta.json       昵称 / 头像 / 各列表数量与最后同步时间
"""
import os
import json
import time
import threading
import urllib.parse

import app
import paths

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
PROFILES_DIR = paths.profiles_dir()
os.makedirs(PROFILES_DIR, exist_ok=True)

_LOCK = threading.RLock()
_LAST_SAVE = {}          # mid -> ts（节流写盘）
SYNC_STATE = {'running': False, 'mid': 0, 'msg': '', 'ts': 0}


def _dir(mid):
    return os.path.join(PROFILES_DIR, str(int(mid)))


def _read_json(path, default=None):
    try:
        with open(path, 'r', encoding='utf-8') as f:
            return json.load(f)
    except Exception:
        return default


def _write_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, path)


def save_cookie_for(mid, cookie):
    mid = int(mid or 0)
    ck = (cookie or '').strip()
    if not mid or 'SESSDATA=' not in ck.upper():
        return False
    try:
        p = os.path.join(_dir(mid), 'cookie.txt')
        os.makedirs(_dir(mid), exist_ok=True)
        with open(p, 'w', encoding='utf-8') as f:
            f.write(ck)
        return True
    except Exception:
        return False


def load_cookie_for(mid):
    try:
        with open(os.path.join(_dir(int(mid)), 'cookie.txt'), 'r', encoding='utf-8') as f:
            return f.read().strip()
    except Exception:
        return ''


def _touch_meta(mid, **kw):
    with _LOCK:
        mp = os.path.join(_dir(mid), 'meta.json')
        meta = _read_json(mp, {}) or {}
        meta.update(kw)
        meta['mid'] = int(mid)
        meta['meta_updated'] = int(time.time())
        _write_json(mp, meta)
        return meta


def save_current_state(force=False, min_interval=20.0):
    """把 app.STATE 中当前 mid 的收藏夹/分类结果快照存到 profiles/<mid>/library.json。"""
    with app.LOCK:
        mid = int(app.STATE.get('mid') or 0)
        authed = bool(app.STATE.get('authed'))
        uname = app.STATE.get('uname') or ''
        face = app.STATE.get('face') or ''
        folders = list(app.STATE.get('folders') or [])
        items = list(app.STATE.get('items') or [])
        updated = app.STATE.get('updated') or 0
    if not mid or (not items and not folders):
        return False
    now = time.time()
    with _LOCK:
        last = _LAST_SAVE.get(mid, 0)
        if not force and now - last < min_interval:
            return False
        _LAST_SAVE[mid] = now
    data = {
        'authed': True, 'mid': mid, 'uname': uname, 'face': face,
        'folders': folders, 'items': items, 'updated': updated, 'saved_at': int(now),
    }
    try:
        _write_json(os.path.join(_dir(mid), 'library.json'), data)
        music = sum(1 for it in items if it.get('cat') == 'music')
        _touch_meta(mid, uname=uname, face=face, library_saved_at=int(now),
                    folder_count=len(folders), item_count=len(items), music_count=music)
        return True
    except Exception as e:
        app.log('profiles save failed:', mid, repr(e)[:100])
        return False


def has_local_library(mid):
    d = _read_json(os.path.join(_dir(mid), 'library.json'))
    return bool(d and (d.get('items') or d.get('folders')))


def load_local_into_state(mid):
    """从本地资料架把指定 mid 的曲库和分类直接装进当前内存（不抓网络收藏夹）。"""
    mid = int(mid)
    d = _read_json(os.path.join(_dir(mid), 'library.json'))
    if not d or not (d.get('items') or d.get('folders')):
        return False
    meta = _read_json(os.path.join(_dir(mid), 'meta.json'), {}) or {}
    items = d.get('items') or []
    folders = d.get('folders') or []
    for it in items:
        if 'valid' not in it:
            it['valid'] = app.is_valid(it)
    music = sum(1 for it in items if it.get('cat') == 'music')
    with app.LOCK:
        app.STATE['mid'] = mid
        app.STATE['uname'] = d.get('uname') or meta.get('uname') or ''
        app.STATE['face'] = d.get('face') or meta.get('face') or ''
        app.STATE['folders'] = folders
        app.STATE['items'] = items
        app.STATE['updated'] = d.get('updated') or int(time.time())
        app.STATE['progress'].update(
            phase='done', done=0, total=0, error='',
            count=len(items), music=music,
            msg='已载入本地歌单资料架：%d 个收藏夹 · %d 条 · 音乐 %d 首（未重新抓取）' % (len(folders), len(items), music))
    with _LOCK:
        _LAST_SAVE[mid] = time.time()
    _touch_meta(mid, last_used=int(time.time()))
    return True


def _is_musicish(it):
    tid = it.get('tid') or 0
    tname = it.get('tname') or it.get('tag') or ''
    title = it.get('title') or ''
    if tid in app.MUSIC_TIDS or '音乐' in tname or '翻唱' in tname or '演奏' in tname:
        return True
    return bool(app.LIKELY_RE.search(title))


def sync_history_and_watchlater(mid=None):
    """拉取当前 Cookie 对应账号的播放历史与稍后再看并落盘（后台线程调用）。"""
    mid = int(mid or app.STATE.get('mid') or 0)
    if not mid:
        return {'ok': False, 'error': '当前未登录账号'}
    with _LOCK:
        if SYNC_STATE['running']:
            return {'ok': False, 'busy': True, 'error': '历史/稍后再看同步正在进行中'}
        SYNC_STATE.update(running=True, mid=mid, ts=int(time.time()), msg='正在同步播放历史…')
    try:
        ck = app.load_cookie() or app.full_cookie()
        op, _ = app.build_opener(ck)
        # 1. 播放历史（复用 rec 里验证过的游标接口）
        import rec as recmod
        hist = recmod.fetch_bili_history(limit=240)
        _write_json(os.path.join(_dir(mid), 'history.json'),
                    {'updated': int(time.time()), 'items': hist})
        with app.LOCK:
            SYNC_STATE['msg'] = '正在同步稍后再看…'
        # 2. 稍后再看
        wl_raw = []
        for u in ('https://api.bilibili.com/x/v2/history/toview',
                  'https://api.bilibili.com/x/v2/history/toview/web'):
            j = app.jget(op, u, retries=2)
            if j.get('code') == 0:
                wl_raw = ((j.get('data') or {}).get('list') or [])
                if wl_raw:
                    break
        wl = []
        for v in wl_raw[:300]:
            bv = v.get('bvid') or ''
            if not bv:
                continue
            owner = v.get('owner') or {}
            wl.append({
                'bvid': bv, 'cid': v.get('cid') or 0,
                'title': v.get('title') or bv,
                'author': (owner.get('name') or v.get('upper') or '').strip(),
                'upper': (owner.get('name') or v.get('upper') or '').strip(),
                'pic': v.get('pic') or '', 'cover': v.get('pic') or '',
                'duration': v.get('duration') or 0, 'tid': v.get('tid') or 0,
                'tag': '稍后再看',
            })
        _write_json(os.path.join(_dir(mid), 'watchlater.json'),
                    {'updated': int(time.time()), 'items': wl})
        wl_music = [x for x in wl if _is_musicish(x)]
        meta = _touch_meta(mid, history_count=len(hist), watchlater_count=len(wl),
                           wl_music_count=len(wl_music), hist_synced_at=int(time.time()))
        with _LOCK:
            SYNC_STATE.update(running=False, msg='已同步播放历史 %d 条、稍后再看 %d 条（其中音乐相关 %d 条）' % (len(hist), len(wl), len(wl_music)))
        return {'ok': True, 'history_count': len(hist), 'watchlater_count': len(wl),
                'wl_music_count': len(wl_music), 'meta': meta}
    except Exception as e:
        with _LOCK:
            SYNC_STATE.update(running=False, msg='同步失败：' + str(e)[:80])
        app.log('profiles sync failed:', repr(e)[:150])
        return {'ok': False, 'error': str(e)[:120]}


def maybe_auto_sync_background(mid):
    """某账号历史/稍后再看超过 6 小时没同步时，后台静默补一次，不阻塞登录/听歌。"""
    mid = int(mid or 0)
    if not mid or SYNC_STATE['running']:
        return
    meta = _read_json(os.path.join(_dir(mid), 'meta.json'), {}) or {}
    if time.time() - (meta.get('hist_synced_at') or 0) < 6 * 3600:
        return
    t = threading.Thread(target=sync_history_and_watchlater, args=(mid,), daemon=True)
    t.start()


def rec_extra_signals(mid=None):
    """给自动推荐提供本地已存的播放历史 + 稍后再看（音乐相关）。"""
    mid = int(mid or app.STATE.get('mid') or 0)
    if not mid:
        return [], []
    hd = _read_json(os.path.join(_dir(mid), 'history.json'), {}) or {}
    wd = _read_json(os.path.join(_dir(mid), 'watchlater.json'), {}) or {}
    hist = hd.get('items') or []
    wl_all = wd.get('items') or []
    wl_music = []
    for v in wl_all:
        if not _is_musicish(v):
            continue
        wl_music.append({
            'key': v['bvid'], 'bvid': v['bvid'], 'cid': v.get('cid') or 0,
            'title': v.get('title') or v['bvid'], 'upper': v.get('author') or v.get('upper') or '',
            'cover': v.get('pic') or v.get('cover') or '', 'pic': v.get('pic') or '',
            'duration': v.get('duration') or 0, 'type': 2, 'valid': True, 'cat': 'likely',
            'cat_from': 'watchlater', 'source_tag': '稍后再看',
        })
    return hist, wl_music


def list_profiles():
    out = []
    try:
        names = os.listdir(PROFILES_DIR)
    except Exception:
        names = []
    active = int(app.STATE.get('mid') or 0)
    for n in names:
        if not n.isdigit():
            continue
        mid = int(n)
        d = _dir(mid)
        meta = _read_json(os.path.join(d, 'meta.json'), {}) or {}
        lib = _read_json(os.path.join(d, 'library.json'), {}) or {}
        items = lib.get('items') or []
        folders = lib.get('folders') or []
        h = _read_json(os.path.join(d, 'history.json'), {}) or {}
        w = _read_json(os.path.join(d, 'watchlater.json'), {}) or {}
        meta.setdefault('uname', lib.get('uname') or '')
        meta.setdefault('face', lib.get('face') or '')
        meta.update({
            'item_count': len(items) or meta.get('item_count', 0),
            'folder_count': len(folders) or meta.get('folder_count', 0),
            'music_count': sum(1 for it in items if it.get('cat') == 'music') if items else meta.get('music_count', 0),
            'library_saved_at': lib.get('saved_at') or meta.get('library_saved_at') or 0,
            'history_count': len(h.get('items') or []) if h else meta.get('history_count', 0),
            'watchlater_count': len(w.get('items') or []) if w else meta.get('watchlater_count', 0),
            'has_cookie': os.path.isfile(os.path.join(d, 'cookie.txt')),
            'active': mid == active,
        })
        out.append(meta)
    out.sort(key=lambda m: m.get('last_used') or m.get('library_saved_at') or 0, reverse=True)
    return out


def log_interaction(mid, bvid, item, action, num=1):
    """记录本机成功的投币/点赞/收藏/一键三连，作为口味画像的强喜好信号（只写本地文件）。"""
    mid = int(mid or app.STATE.get('mid') or 0)
    if not mid or not bvid:
        return
    try:
        p = os.path.join(_dir(mid), 'interactions.json')
        cur = _read_json(p, {}) or {}
        arr = cur.get('items') if isinstance(cur.get('items'), list) else []
        it = item or {}
        arr.append({
            'bvid': bvid, 'key': bvid, 'action': str(action or ''), 'num': int(num or 1),
            'title': it.get('title') or '', 'upper': it.get('upper') or '',
            'cover': it.get('cover') or '', 'duration': it.get('duration') or 0,
            'ts': int(time.time()),
        })
        arr = arr[-400:]
        _write_json(p, {'updated': int(time.time()), 'items': arr})
    except Exception as e:
        app.log('log_interaction failed:', repr(e)[:100])


def _norm_seed_item(d):
    bvid = (d.get('bvid') or d.get('key') or '').strip()
    if not bvid:
        return None
    return {
        'key': bvid, 'bvid': bvid, 'type': 2, 'valid': True,
        'title': d.get('title') or bvid,
        'upper': d.get('author') or d.get('upper') or '',
        'tag': d.get('tag') or d.get('source_tag') or '',
        'cover': d.get('cover') or d.get('pic') or '',
        'duration': d.get('duration') or 0,
        'progress': d.get('progress') or 0,
        'view_at': d.get('view_at') or 0,
    }


def music_seed_signals(mid=None):
    """给前端主题联想提供本地已存的历史/稍后再看/投币点赞记录（只读本地磁盘 JSON，不访问网络）。"""
    mid = int(mid or app.STATE.get('mid') or 0)
    out = {'history': [], 'watchlater': [], 'coins': [], 'has_history_file': False, 'hist_updated': 0, 'wl_updated': 0}
    if not mid:
        return out
    try:
        d = _dir(mid)
        hp = os.path.join(d, 'history.json')
        wp = os.path.join(d, 'watchlater.json')
        hd = _read_json(hp, {}) or {}
        out['has_history_file'] = bool(hd.get('items'))
        out['hist_updated'] = hd.get('updated') or 0
        for x in (hd.get('items') or [])[:240]:
            it = _norm_seed_item(x)
            if it:
                out['history'].append(it)
        wd = _read_json(wp, {}) or {}
        out['wl_updated'] = wd.get('updated') or 0
        for v in (wd.get('items') or [])[:300]:
            if not _is_musicish(v):
                continue
            it = _norm_seed_item(dict(v, tag='稍后再看'))
            if it:
                out['watchlater'].append(it)
        cd = _read_json(os.path.join(d, 'interactions.json'), {}) or {}
        items = (cd.get('items') or [])[-240:]
        out['coins'] = [dict(x, key=x.get('bvid') or '') for x in reversed(items) if x.get('bvid')]
    except Exception as e:
        app.log('music_seed_signals failed:', repr(e)[:100])
    return out
