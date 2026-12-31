#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B站收藏夹音乐随机播放器 —— 本地服务（仅依赖 Python 标准库）

启动：python app.py
浏览器打开：http://127.0.0.1:8766/
数据文件：library.json（曲库缓存）、cookie.txt（本机保存的 B 站登录凭据）
"""
import os
import sys
import re
import json
import time
import gzip
import copy
import base64
import socket
import struct
import shutil
import sqlite3
import hashlib
import tempfile
import subprocess
import itertools
import threading
import traceback
import urllib.request
import urllib.parse
import urllib.error
import http.cookiejar
import http.server
import socketserver
from concurrent.futures import ThreadPoolExecutor

if hasattr(sys.stdout, 'reconfigure'):
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

# 以 python app.py / pythonw app.py 方式运行时，模块名是 __main__；
# 让 rec.py 里的 `import app` 拿到同一份模块（否则会加载出第二份空 STATE）
sys.modules.setdefault('app', sys.modules[__name__])

import paths
import portable_pack
import hw_detect
import sr_bench
import vis_watch
import rtx_video

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
VENDOR_DIR = os.path.join(paths.SOURCE_DIR, '_vendor')
if not paths.IS_FROZEN and os.path.isdir(VENDOR_DIR) and VENDOR_DIR not in sys.path:
    sys.path.insert(0, VENDOR_DIR)
LIB_PATH = os.path.join(paths.dir('library'), 'library.json')
COOKIE_PATH = os.path.join(paths.dir('config'), 'cookie.txt')
LOG_PATH = os.path.join(paths.logs_dir(), 'server.log')
PORT_FILE = os.path.join(paths.dir('config'), 'port.txt')
LOCAL_PLAYLISTS_PATH = os.path.join(paths.dir('config'), 'local_playlists.json')
LOGIN_PROFILE_DIR = paths.dir('login_profile')
DEFAULT_PORT = 8766
APP_VERSION = '0.10'
_RTC_BOX = {'wall': [], 'main': []}
_RTC_BOX_LOCK = threading.Lock()

UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0')

# B 站音乐区及其子分区 tid（v1）
TID_NAME = {
    3: '音乐', 28: '原创音乐', 29: '音乐现场', 30: 'VOCALOID·UTAU', 31: '翻唱',
    59: '演奏', 130: '音乐综合', 193: 'MV', 243: '乐评盘点', 265: 'AI音乐',
}
MUSIC_TIDS = set(TID_NAME.keys())

LIKELY_RE = re.compile(
    r'(官方\s*)?(mv|mvd|live|现场|翻唱|cover|纯音乐|伴奏|钢琴|吉他|小提琴|演奏|remix|dj|bgm|'
    r'原声|ost|主题曲|片尾曲|片头曲|完整版|高音质|无损|hi[- ]?res)', re.I)
FOLDER_HINT_RE = re.compile(r'音乐|歌|music|song|bgm|纯音乐|翻唱|演奏|vocal|ost|曲', re.I)

LOCK = threading.RLock()
LOGIN_LOCK = threading.RLock()
IMPORTING = False
AUDIO_CACHE = {}  # key -> {'ts': float, 'urls': [...], 'ctype': 'audio/mp4'}
VIDEO_CACHE = {}  # key -> {'ts': float, 'urls': [...], 'ctype': 'video/mp4'}

QR_SESSIONS = {}   # qrcode_key -> {'key', 'opener', 'jar', 'created'}
BROWSER_LOGIN = {'status': 'idle', 'msg': '', 'error': '', 'port': 0, 'proc': None, 'started': 0, 'uname': ''}


def is_valid(it):
    """条目是否有效可播放（兼容旧版 library.json 没有 valid 字段的情况）"""
    v = it.get('valid')
    if v is None:
        v = (it.get('type') == 2 and bool(it.get('bvid')) and it.get('cat') != 'invalid'
             and it.get('title') != '已失效视频')
    return bool(v) and it.get('type') == 2 and bool(it.get('bvid'))

STATE = {
    'authed': False,
    'mid': 0,
    'uname': '',
    'visitor_cookie': '',
    'folders': [],
    'items': [],
    'updated': 0,
    'progress': {'phase': 'idle', 'msg': '', 'done': 0, 'total': 0, 'music': 0, 'count': 0, 'error': ''},
}


def log(*a):
    try:
        line = time.strftime('[%m-%d %H:%M:%S] ') + ' '.join(str(x) for x in a)
        with open(LOG_PATH, 'a', encoding='utf-8') as f:
            f.write(line + '\n')
        try:
            print(line, flush=True)
        except Exception:
            pass
    except Exception:
        pass


# ----------------------------------------------------------------------------
# cookie / 请求工具
# ----------------------------------------------------------------------------
def normalize_cookie(raw):
    s = (raw or '').strip()
    if s.lower().startswith('cookie:'):
        s = s[7:]
    s = s.replace('\r', '').replace('\n', '; ').strip().strip('"').strip("'")
    if not s:
        return ''
    if not re.search(r'(^|;\s*)sessdata\s*=', s, re.I):
        # 只粘贴了 SESSDATA 的值
        s = 'SESSDATA=' + s.strip()
    seen = {}
    order = []
    for seg in s.split(';'):
        seg = seg.strip()
        if not seg or '=' not in seg:
            continue
        k, v = seg.split('=', 1)
        k = k.strip()
        v = v.strip().strip('"')
        if not k:
            continue
        kl = k.lower()
        if kl not in seen:
            order.append(kl)
        seen[kl] = (k, v)
    return '; '.join('%s=%s' % seen[k] for k in order)


def load_cookie():
    try:
        with open(COOKIE_PATH, 'r', encoding='utf-8') as f:
            return normalize_cookie(f.read())
    except FileNotFoundError:
        return ''
    except Exception:
        return ''


def save_cookie(ck):
    with open(COOKIE_PATH, 'w', encoding='utf-8') as f:
        f.write(ck)


def build_opener(user_cookie):
    jar = http.cookiejar.CookieJar()
    for seg in (user_cookie or '').split(';'):
        seg = seg.strip()
        if '=' not in seg:
            continue
        k, v = seg.split('=', 1)
        k = k.strip()
        if not k:
            continue
        c = http.cookiejar.Cookie(
            version=0, name=k, value=v.strip(), port=None, port_specified=False,
            domain='.bilibili.com', domain_specified=True, domain_initial_dot=True,
            path='/', path_specified=True, secure=True, expires=None, discard=False,
            comment=None, comment_url=None, rest={}, rfc2109=False)
        jar.set_cookie(c)
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    op.addheaders = []
    return op, jar


def full_cookie():
    """visitor cookies + 用户 Cookie 合并去重"""
    parts = []
    with LOCK:
        parts.append(STATE.get('visitor_cookie') or '')
    parts.append(load_cookie())
    seen = {}
    for seg in '; '.join(parts).split(';'):
        seg = seg.strip()
        if '=' not in seg:
            continue
        k, v = seg.split('=', 1)
        k = k.strip()
        if k:
            seen[k.lower()] = (k, v.strip())
    return '; '.join('%s=%s' % v for v in seen.values())


def jget(op, url, timeout=20, retries=4):
    """GET JSON，遇到 -412/429 退避重试"""
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={
            'User-Agent': UA,
            'Referer': 'https://www.bilibili.com/',
            'Accept': 'application/json, text/plain, */*',
            'Accept-Language': 'zh-CN,zh;q=0.9',
        })
        try:
            with op.open(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get('Content-Encoding') == 'gzip':
                    raw = gzip.decompress(raw)
                return json.loads(raw.decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                raw = e.read()
            except Exception:
                raw = b''
            e.close()
            if code in (412, 429, 500, 502, 503, 504):
                last = 'HTTP %s' % code
                time.sleep(min(20, 3 * (attempt + 1)))
                continue
            try:
                return json.loads(raw.decode('utf-8', 'replace'))
            except Exception:
                last = 'HTTP %s' % code
                time.sleep(1.5)
                continue
        except Exception as e:
            last = repr(e)[:120]
            time.sleep(1.5)
    log('jget failed:', url[:110], last)
    return {'code': -1, 'message': 'request failed: %s' % last}


def set_progress(**kw):
    with LOCK:
        STATE['progress'].update(kw)


def get_progress():
    with LOCK:
        return dict(STATE['progress'])


# ----------------------------------------------------------------------------
# 数据持久化
# ----------------------------------------------------------------------------
def save_library():
    with LOCK:
        data = {
            'authed': STATE['authed'], 'mid': STATE['mid'], 'uname': STATE['uname'],
            'face': STATE.get('face') or '',
            'visitor_cookie': STATE['visitor_cookie'], 'folders': STATE['folders'],
            'items': STATE['items'], 'updated': STATE['updated'], 'music_rules_v': 2,
        }
    tmp = LIB_PATH + '.tmp'
    try:
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, LIB_PATH)
    except Exception as e:
        log('save_library failed:', repr(e))
    try:
        import profiles as pfmod
        pfmod.save_current_state(force=False, min_interval=30.0)
    except Exception:
        pass


def load_library():
    try:
        with open(LIB_PATH, 'r', encoding='utf-8') as f:
            data = json.load(f)
    except FileNotFoundError:
        return False
    except Exception as e:
        log('load_library failed:', repr(e))
        return False
    with LOCK:
        STATE['authed'] = bool(data.get('authed'))
        STATE['mid'] = data.get('mid') or 0
        STATE['uname'] = data.get('uname') or ''
        STATE['face'] = data.get('face') or ''
        STATE['visitor_cookie'] = data.get('visitor_cookie') or ''
        STATE['folders'] = data.get('folders') or []
        STATE['items'] = data.get('items') or []
        STATE['updated'] = data.get('updated') or 0
        for it in STATE['items']:
            if 'valid' not in it:
                it['valid'] = is_valid(it)
            # 旧数据迁移：放在名字带「音乐/歌」等收藏夹里的疑似音乐，直接算音乐
            if it.get('cat') == 'likely' and any(FOLDER_HINT_RE.search(n or '') for n in it.get('folder_names', [])):
                it['cat'] = 'music'
                it['cat_folder'] = True
        if int(data.get('music_rules_v') or 1) < 2:
            # 音乐范围规则已拓展（含 MMD/GMV/AMV/手书等）：对已抓过详情的旧条目纯本地重分类
            for it in STATE['items']:
                if it.get('enriched') and it.get('cat') != 'invalid' and not it.get('cat_folder'):
                    _classify_by_tid(it, int(it.get('tid') or 0), it.get('tname') or '', it.get('tname_v2') or '')
        total = len(STATE['items'])
        music = sum(1 for it in STATE['items'] if it.get('cat') == 'music')
        STATE['progress'].update(phase='idle', msg='已载入本地曲库', count=total, music=music, error='')
    if int(data.get('music_rules_v') or 1) < 2:
        save_library()
    return True


def clean_local_playlists(raw_lists):
    """本地歌单清洗：最多 200 个歌单，每个最多 500 首，只保留轻量元数据"""
    out = []
    if not isinstance(raw_lists, list):
        return out
    for pl in raw_lists[:200]:
        if not isinstance(pl, dict):
            continue
        tracks, seen = [], set()
        for t in (pl.get('tracks') or [])[:500]:
            if not isinstance(t, dict):
                continue
            k = str(t.get('key') or t.get('bvid') or '').strip()
            if not k or k in seen:
                continue
            seen.add(k)
            tracks.append({
                'key': k, 'bvid': str(t.get('bvid') or k), 'aid': int(t.get('aid') or 0),
                'title': str(t.get('title') or k)[:200], 'cover': str(t.get('cover') or '')[:500],
                'upper': str(t.get('upper') or '')[:100], 'duration': int(float(t.get('duration') or 0)),
            })
        out.append({
            'id': str(pl.get('id') or '')[:60] or ('lp_' + str(int(time.time() * 1000)) + '_' + str(len(out))),
            'name': str(pl.get('name') or '未命名歌单')[:80],
            'createdAt': int(pl.get('createdAt') or time.time() * 1000),
            'updatedAt': int(pl.get('updatedAt') or time.time() * 1000),
            'tracks': tracks,
        })
    return out



MP_STATE_PATH = os.path.join(paths.root_dir(), 'curated_playlists', 'multi_p_state.json')
MP_DEFAULT_CFG = {
    'mode': 'sample',          # sample=每次抽N个播完换下一个视频；seq_all=按顺序全部播完；rand_all=随机全部播完
    'count': 3,                # 每次抽几个 P（1~50）
    'sampleOrder': 'random',   # random=随机抽取 / seq=按集数顺序抽取（sample 模式下生效）
    'skipPlayed': True,        # 下次再遇到本视频时跳过已播过的 P、优先播没播过的 P
    'continuous': True,        # 开启多P连续播放：播完一个 P 自动接续计划内的 P，播完计划跳下一视频
    'markAfterSec': 15,        # 播放超过多少秒记为「已播」（自然播完一律记为已播）
}

def _mp_load_raw():
    try:
        with open(MP_STATE_PATH, encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict):
            return d
    except Exception:
        pass
    return {}

def _mp_save_raw(d):
    os.makedirs(os.path.dirname(MP_STATE_PATH), exist_ok=True)
    tmp = MP_STATE_PATH + '.tmp'
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, MP_STATE_PATH)

def _mp_clean_cfg(c):
    c = dict(c or {})
    out = dict(MP_DEFAULT_CFG)
    if c.get('mode') in ('sample', 'seq_all', 'rand_all'):
        out['mode'] = c['mode']
    try:
        out['count'] = max(1, min(50, int(c.get('count', out['count']))))
    except Exception:
        pass
    if c.get('sampleOrder') in ('random', 'seq'):
        out['sampleOrder'] = c['sampleOrder']
    for b in ('skipPlayed', 'continuous'):
        if b in c:
            out[b] = bool(c[b])
    try:
        out['markAfterSec'] = max(3, min(120, int(c.get('markAfterSec', out['markAfterSec']))))
    except Exception:
        pass
    return out

def _mp_state_payload():
    d = _mp_load_raw()
    cfg = _mp_clean_cfg(d.get('cfg') or {})
    played = d.get('played') if isinstance(d.get('played'), dict) else {}
    return {'ok': True, 'cfg': cfg, 'played': played}

def _mp_update_state(body):
    with LOCK:
        d = _mp_load_raw()
        cfg = _mp_clean_cfg(d.get('cfg') or {})
        played = d.get('played') if isinstance(d.get('played'), dict) else {}
        if isinstance(body.get('cfg'), dict):
            merged = dict(cfg)
            merged.update(body['cfg'])
            cfg = _mp_clean_cfg(merged)
        if body.get('clearAll'):
            played = {}
        rb = str(body.get('resetBvid') or '').strip()
        if rb:
            played.pop(rb, None)
        pd = body.get('playedDelta')
        if isinstance(pd, dict):
            now_ts = int(time.time())
            for bv, pages in list(pd.items())[:200]:
                bv = str(bv or '').strip()
                if not bv or not isinstance(pages, list):
                    continue
                entry = played.get(bv) if isinstance(played.get(bv), dict) else {}
                for p in pages[:500]:
                    try:
                        pi = int(p)
                        if pi >= 1:
                            entry[str(pi)] = now_ts
                    except Exception:
                        pass
                played[bv] = entry
        # 防止无限膨胀，最多保留 800 个视频的已播 P 记忆
        if len(played) > 800:
            for k in list(played.keys())[:-800]:
                played.pop(k, None)
        d['cfg'] = cfg
        d['played'] = played
        _mp_save_raw(d)
    return {'ok': True, 'cfg': cfg, 'played': played}

def load_local_playlists():
    with LOCK:
        try:
            with open(LOCAL_PLAYLISTS_PATH, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                data = data.get('lists')
            return clean_local_playlists(data or [])
        except FileNotFoundError:
            return []
        except Exception as e:
            log('load_local_playlists failed:', repr(e))
            return []


def save_local_playlists(lists):
    clean = clean_local_playlists(lists)
    with LOCK:
        tmp = LOCAL_PLAYLISTS_PATH + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(clean, f, ensure_ascii=False, separators=(',', ':'))
        os.replace(tmp, LOCAL_PLAYLISTS_PATH)
    return clean


# ----------------------------------------------------------------------------
# 收藏夹抓取
# ----------------------------------------------------------------------------
def refresh_tid_names(op):
    try:
        j = jget(op, 'https://api.bilibili.com/x/web-interface/ranking/v2?rid=3&type=all')
        for v in ((j.get('data') or {}).get('list') or []):
            tid = v.get('tid')
            tn = (v.get('tname') or '').strip()
            if tid and tn:
                TID_NAME[int(tid)] = tn
                MUSIC_TIDS.add(int(tid))
    except Exception:
        pass


def fetch_folders(op, mid):
    res = {}
    urls = [
        'https://api.bilibili.com/x/v3/fav/folder/created/list-all?up_mid=%s' % mid,
        'https://api.bilibili.com/x/v3/fav/folder/created/list?up_mid=%s' % mid,
    ]
    for u in urls:
        j = jget(op, u)
        data = j.get('data')
        lst = []
        if isinstance(data, dict):
            lst = data.get('list') or data.get('folders') or []
        elif isinstance(data, list):
            lst = data
        for f in lst:
            fid = f.get('id') or f.get('fid') or f.get('media_id')
            if not fid:
                continue
            res[fid] = {
                'id': fid,
                'name': (f.get('name') or f.get('title') or '未命名收藏夹').strip(),
                'count': f.get('media_count') or f.get('count') or 0,
            }
        time.sleep(0.15)
    out = list(res.values())
    out.sort(key=lambda f: (0 if '默认' in f['name'] else 1, -int(f['count'] or 0), int(f['id'])))
    return out


def parse_media(m, folder):
    bvid = (m.get('bvid') or '').strip()
    avid = m.get('id')
    title = re.sub(r'\s+', ' ', m.get('title') or '').strip()
    if not bvid and not avid:
        return None
    mtype = m.get('type') or 2
    valid = bool(bvid) and title not in ('已失效视频',) and int(mtype) == 2
    up = m.get('upper') or {}
    cover = m.get('cover') or ''
    if cover.startswith('//'):
        cover = 'https:' + cover
    return {
        'key': bvid or ('av%s' % avid),
        'bvid': bvid, 'avid': avid, 'type': int(mtype),
        'valid': valid,
        'title': title or ('视频 av%s' % avid), 'cover': cover,
        'duration': m.get('duration') or 0, 'upper': up.get('name') or '',
        'page': 1, 'fav_time': m.get('fav_time') or 0,
        'folder_id': folder['id'], 'folder_name': folder['name'],
        'folders': [folder['id']], 'folder_names': [folder['name']],
        'cat': 'unknown' if valid else 'invalid',
        'tname': '', 'tname_v2': '', 'tid': 0, 'cid': 0, 'enriched': False,
    }


def fetch_all_items(op, folders):
    index = {}
    items = []
    nfold = len(folders)
    for fi, folder in enumerate(folders):
        set_progress(done=fi, total=nfold, msg='读取「%s」' % folder['name'], count=len(items))
        fid = folder['id']
        pn = 1
        while True:
            u = ('https://api.bilibili.com/x/v3/fav/resource/list?media_id=%s&pn=%d&ps=20'
                 '&platform=web&order=mtime&type=0&tid=0' % (fid, pn))
            j = jget(op, u)
            code = j.get('code')
            if code != 0:
                log('fav resource list error:', fid, 'pn', pn, 'code', code, j.get('message'))
                break
            data = j.get('data') or {}
            medias = data.get('medias') or []
            info = data.get('info') or {}
            if pn == 1 and info.get('media_count') is not None:
                folder['count'] = info.get('media_count')
            for m in medias:
                it = parse_media(m, folder)
                if it is None:
                    continue
                key = it['key']
                if key in index:
                    ex = index[key]
                    if folder['id'] not in ex['folders']:
                        ex['folders'].append(folder['id'])
                        ex['folder_names'].append(folder['name'])
                    continue
                index[key] = it
                items.append(it)
                if len(items) % 5 == 0:
                    set_progress(count=len(items))
            set_progress(count=len(items))
            if not data.get('has_more') or not medias:
                break
            pn += 1
            if pn > 150:
                break
            time.sleep(0.16)
        time.sleep(0.12)
    return items


def _classify_by_tid(it, tid, tname, tname_v2):
    if tid in MUSIC_TIDS or tname_v2.startswith('音乐') or '/音乐' in tname_v2 \
            or tname in TID_NAME.values():
        it['cat'] = 'music'
        it.pop('cat_ext', None)
        return
    if any(FOLDER_HINT_RE.search(n or '') for n in it.get('folder_names', [])):
        # 用户自己把歌整理在「音乐」这类收藏夹里，即使分区不在音乐区也算音乐
        it['cat'] = 'music'
        it['cat_folder'] = True
        return
    # 拓展「能听歌」范围：MMD 舞蹈曲、MAD·AMV、GMV/游戏音乐混剪、CG 混剪、手书 PV、跨分区翻唱纯享等
    # 综合分区 + 标签 + 标题 + 时长打分，剔除建模展示/教程/攻略台词/助眠/长合集
    try:
        import music_detect as md
        res = md.score_music({'tid': tid, 'tname': tname, 'tname_v2': tname_v2,
                              'title': it.get('title') or '', 'tag': it.get('tag') or '',
                              'desc': it.get('desc') or '', 'duration': it.get('duration') or 0},
                             core_tids=MUSIC_TIDS)
        if res.get('is_music'):
            it['cat'] = 'music'
            it['cat_ext'] = True
            it['music_kind'] = res.get('kind') or tname
            return
        if res.get('is_likely'):
            it['cat'] = 'likely'
            it.pop('cat_ext', None)
            return
    except Exception:
        pass
    if LIKELY_RE.search(it['title']):
        it['cat'] = 'likely'
    else:
        it['cat'] = 'other'


def _enrich_one(it, op):
    bvid = it['bvid']
    j = None
    for attempt in range(3):
        j = jget(op, 'https://api.bilibili.com/x/web-interface/view?bvid=%s' % bvid, retries=2)
        if j.get('code') in (-412, -509, -799):
            time.sleep(2.0 + attempt * 2)
            continue
        break
    code = j.get('code')
    if code == 0:
        d = j.get('data') or {}
        it['cid'] = d.get('cid') or 0
        it['tid'] = d.get('tid') or 0
        it['duration'] = d.get('duration') or it.get('duration') or 0
        tname = (d.get('tname') or TID_NAME.get(it['tid']) or '').strip()
        tname_v2 = (d.get('tname_v2') or '').strip()
        it['tname'] = tname
        it['tname_v2'] = tname_v2
        if d.get('title'):
            it['title'] = re.sub(r'\s+', ' ', d['title']).strip() or it['title']
        it['desc'] = (d.get('desc') or '')[:180]
        if d.get('pic'):
            it['cover'] = d['pic']
        _classify_by_tid(it, it['tid'], tname, tname_v2)
        it['enriched'] = True
        it['valid'] = True
        it.pop('enrich_fail', None)
    elif code in (-404, 62002, 62004, 62012):
        it['cat'] = 'invalid'
        it['valid'] = False
        it['enriched'] = True
    else:
        it['enrich_fail'] = int(it.get('enrich_fail') or 0) + 1
        if it['enrich_fail'] >= 3:
            it['enriched'] = True
            _classify_by_tid(it, 0, '', '')


def enrich_worker(op=None, workers=3):
    cookie = load_cookie()
    with LOCK:
        todo = [it for it in STATE['items']
                if is_valid(it) and not it.get('enriched') and it.get('bvid')]
        existing_music = sum(1 for it in STATE['items'] if it.get('cat') == 'music')

    def prio(it):
        s = 0
        if any(FOLDER_HINT_RE.search(n or '') for n in it.get('folder_names', [])):
            s -= 2
        if LIKELY_RE.search(it.get('title', '')):
            s -= 1
        return s

    todo.sort(key=prio)
    total = len(todo)
    if total == 0:
        return
    set_progress(phase='enrich', total=total, done=0, music=existing_music,
                 msg='识别音乐分区中…')
    stat = {'done': 0}

    def worker(chunk):
        wop, _jar = build_opener(cookie)
        for it in chunk:
            try:
                _enrich_one(it, wop)
            except Exception as e:
                it['enrich_fail'] = int(it.get('enrich_fail') or 0) + 1
                if it['enrich_fail'] >= 3:
                    it['enriched'] = True
                    with LOCK:
                        _classify_by_tid(it, 0, '', '')
                log('enrich item error:', it.get('bvid'), repr(e)[:100])
            with LOCK:
                stat['done'] += 1
                d = stat['done']
                if d % 4 == 0 or d == total:
                    music = sum(1 for x in STATE['items'] if x.get('cat') == 'music')
                    STATE['progress'].update(done=d, total=total, music=music,
                                             count=len(STATE['items']), phase='enrich',
                                             msg='识别音乐分区中…')
            if stat['done'] % 20 == 0:
                save_library()
            time.sleep(0.07)

    n = max(1, int(workers))
    chunks = [todo[i::n] for i in range(n)]
    with ThreadPoolExecutor(max_workers=n) as ex:
        futs = [ex.submit(worker, c) for c in chunks if c]
        for f in futs:
            try:
                f.result()
            except Exception:
                log('enrich worker error:', traceback.format_exc()[-500:])
    save_library()


def import_worker(cookie):
    global IMPORTING
    try:
        set_progress(phase='folders', msg='连接 B 站…', done=0, total=0, error='')
        op, jar = build_opener(cookie)
        # 先访问首页拿访客 cookie（buvid3 等）
        try:
            req = urllib.request.Request('https://www.bilibili.com/', headers={'User-Agent': UA})
            op.open(req, timeout=15).read(4096)
        except Exception:
            pass
        nav = jget(op, 'https://api.bilibili.com/x/web-interface/nav')
        if nav.get('code') != 0 or not (nav.get('data') or {}).get('isLogin'):
            raise RuntimeError('Cookie 无效或已过期（%s %s）' % (nav.get('code'), nav.get('message') or ''))
        mid = nav['data']['mid']
        uname = nav['data'].get('uname') or ''
        refresh_tid_names(op)
        set_progress(msg='正在读取收藏夹列表…')
        folders = fetch_folders(op, mid)
        if not folders:
            raise RuntimeError('没有读取到任何收藏夹（可能没有公开/创建的收藏夹）')
        set_progress(phase='items', total=len(folders), done=0,
                     msg='准备读取 %d 个收藏夹' % len(folders))
        items = fetch_all_items(op, folders)
        visitor = '; '.join('%s=%s' % (c.name, c.value) for c in jar
                            if 'bilibili' in (c.domain or ''))
        try:
            import profiles as pfmod
            with LOCK:
                prev_mid = int(STATE.get('mid') or 0)
            if prev_mid and int(prev_mid) != int(mid):
                pfmod.save_current_state(force=True)
        except Exception:
            pass
        with LOCK:
            STATE['authed'] = True
            STATE['mid'] = mid
            STATE['uname'] = uname
            STATE['visitor_cookie'] = visitor
            STATE['folders'] = folders
            STATE['items'] = items
            STATE['updated'] = int(time.time())
        save_library()
        set_progress(phase='enrich', msg='识别音乐分区中…', done=0,
                     total=sum(1 for it in items if is_valid(it)),
                     music=sum(1 for it in items if it['cat'] == 'music'), count=len(items))
        enrich_worker(op)
        with LOCK:
            STATE['updated'] = int(time.time())
            total_items = len(STATE['items'])
            music = sum(1 for it in STATE['items'] if it.get('cat') == 'music')
            likely = sum(1 for it in STATE['items'] if it.get('cat') == 'likely')
            STATE['progress'].update(phase='done', done=0, total=0, music=music, count=total_items,
                                     msg='导入完成：%d 个收藏夹 · %d 条收藏 · 音乐分区 %d 首（疑似 %d 首）'
                                         % (len(folders), total_items, music, likely))
        save_library()
        try:
            import profiles as pfmod
            pfmod.save_current_state(force=True)
            pfmod.save_cookie_for(mid, cookie)
        except Exception:
            pass
        log('import done:', len(folders), 'folders,', total_items, 'items,', music, 'music')
    except Exception as e:
        log('import error:', traceback.format_exc()[-1200:])
        set_progress(phase='error', error=str(e), msg='导入失败：%s' % e)
    finally:
        with LOCK:
            IMPORTING = False


def start_import(cookie):
    global IMPORTING
    with LOCK:
        if IMPORTING:
            return False
        IMPORTING = True
    set_progress(phase='folders', msg='准备连接 B 站…', done=0, total=0, error='')
    t = threading.Thread(target=import_worker, args=(cookie,), daemon=True)
    t.start()
    return True


def start_enrich_bg():
    def _run():
        try:
            enrich_worker()
            with LOCK:
                total_items = len(STATE['items'])
                music = sum(1 for it in STATE['items'] if it.get('cat') == 'music')
                likely = sum(1 for it in STATE['items'] if it.get('cat') == 'likely')
                for it in STATE['items']:
                    if it.get('cat') == 'music' and it.get('tname'):
                        TID_NAME.setdefault(it.get('tid') or 0, it['tname'])
                STATE['progress'].update(phase='done', done=0, total=0, music=music, count=total_items,
                                         msg='识别完成：音乐分区 %d 首（疑似 %d 首）' % (music, likely), error='')
                STATE['updated'] = int(time.time())
            save_library()
        except Exception:
            log('enrich bg error:', traceback.format_exc()[-800:])
    t = threading.Thread(target=_run, daemon=True)
    t.start()


# ----------------------------------------------------------------------------
# 登录：扫码登录（官方接口） + 浏览器窗口登录（密码 / 短信验证码 / 扫码）
# ----------------------------------------------------------------------------
def find_edge():
    cands = [
        shutil.which('msedge'),
        r'C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe',
        r'C:\Program Files\Microsoft\Edge\Application\msedge.exe',
        os.path.expandvars(r'%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe'),
    ]
    for c in cands:
        if c and os.path.exists(c):
            return c
    try:
        import winreg
        for root in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
            try:
                with winreg.OpenKey(root, r'SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe') as k:
                    p = (winreg.QueryValue(k, None) or '').strip('"')
                    if p and os.path.exists(p):
                        return p
            except OSError:
                pass
    except Exception:
        pass
    return ''


def _qr_svg(url):
    try:
        import segno
        q = segno.make(url, error='m', micro=False)
        return q.svg_inline(scale=5, border=2, dark='#10131c', light='#ffffff')
    except Exception as e:
        log('qr svg failed:', repr(e))
        return ''


def _lan_ip_candidates():
    """本机可被手机访问的局域网 IPv4（过滤回环、链路本地、Clash 等虚拟网段）"""
    ips = []

    def add(ip):
        if not ip or ip.startswith(('127.', '169.254.', '198.18.', '198.19.', '0.')):
            return
        if ip not in ips:
            ips.append(ip)

    # 默认路由源地址（UDP connect 不发包）
    for target in ('223.5.5.5', '114.114.114.114', '8.8.8.8'):
        try:
            sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            sk.settimeout(0.3)
            sk.connect((target, 80))
            add(sk.getsockname()[0])
            sk.close()
        except Exception:
            pass
    # 主机名解析可拿到所有网卡（含 Radmin VPN 等）
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except Exception:
        pass

    def score(ip):
        if ip.startswith('192.168.'):
            return 0
        if ip.startswith('10.'):
            return 1
        if re.match(r'172\.(1[6-9]|2\d|3[01])\.', ip):
            return 2
        return 3

    ips.sort(key=score)
    return ips


def share_info():
    port = DEFAULT_PORT
    try:
        with open(PORT_FILE, 'r', encoding='utf-8') as f:
            p = int((f.read() or '').strip())
            if 0 < p < 65536:
                port = p
    except Exception:
        pass
    if globals().get('_RUN_PORT'):
        port = int(globals()['_RUN_PORT'])
    lan_on = bool(paths.get_server_cfg().get('lan_enabled', True))
    ips = _lan_ip_candidates() if lan_on else []
    urls = ['http://%s:%d/' % (ip, port) for ip in ips]
    primary = urls[0] if urls else ''
    svgs = {}
    for u in urls[:4]:
        try:
            svgs[u] = _qr_svg(u)
        except Exception:
            pass
    if not lan_on:
        err = '局域网访问已在设置中关闭（当前仅本机 127.0.0.1 可访问）'
    else:
        err = '' if primary else '没有找到局域网地址，请确认电脑已连接 Wi-Fi 或网线'
    return {
        'ok': bool(primary),
        'version': APP_VERSION,
        'lan_enabled': lan_on,
        'local_url': 'http://127.0.0.1:%d/' % port,
        'ips': ips,
        'port': port,
        'url': primary,
        'urls': urls,
        'svg': svgs.get(primary, '') if primary else '',
        'svgs': svgs,
        'error': err,
    }


def server_cfg_payload():
    scfg = paths.get_server_cfg()
    port = int(globals().get('_RUN_PORT') or scfg['port'] or DEFAULT_PORT)
    return {
        'ok': True,
        'version': APP_VERSION,
        'cfg': scfg,
        'boot_file': paths.BOOT_FILE,
        'running': {
            'port': port,
            'bind_host': globals().get('_RUN_HOST') or ('0.0.0.0' if scfg.get('lan_enabled', True) else '127.0.0.1'),
            'lan_enabled': bool(scfg.get('lan_enabled', True)),
            'local_url': 'http://127.0.0.1:%d/' % port,
            'urls': share_info().get('urls') or [],
        },
    }


def _manifest_json():
    return {
        'name': 'B站音乐 · 随机播放器',
        'short_name': 'B站音乐',
        'description': 'B 站收藏夹音乐随机播放、每日推荐与情绪歌单',
        'start_url': '/',
        'scope': '/',
        'display': 'standalone',
        'background_color': '#0c0e15',
        'theme_color': '#0c0e15',
        'icons': [{'src': '/icon.svg', 'sizes': 'any', 'type': 'image/svg+xml', 'purpose': 'any'}],
    }


ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 512 512">'
    '<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">'
    '<stop offset="0" stop-color="#fb7299"/><stop offset="1" stop-color="#23ade5"/>'
    '</linearGradient></defs>'
    '<rect width="512" height="512" rx="118" fill="#0c0e15"/>'
    '<circle cx="256" cy="256" r="166" fill="url(#g)"/>'
    '<g transform="translate(136 136) scale(10)" fill="#151019">'
    '<path d="M9 18.5V6.2l10-2v11.9" fill="none" stroke="#151019" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>'
    '<ellipse cx="6.6" cy="18.5" rx="2.6" ry="2.1"/>'
    '<ellipse cx="16.6" cy="16.1" rx="2.6" ry="2.1"/>'
    '</g></svg>'
)


def cookie_from_dict(d):
    order = ['SESSDATA', 'bili_jct', 'DedeUserID', 'DedeUserID__ckMd5', 'sid',
             'buvid3', 'buvid4', 'b_nut', '_uuid', 'b_lsid']
    names = [n for n in order if n in d] + [n for n in d if n not in order]
    return '; '.join('%s=%s' % (n, d[n]) for n in names if d[n])


def complete_login(cookie, source=''):
    """验证登录态 → 旧账号资料落盘 → 新账号优先秒载本地歌单资料架（无本地资料才触发全量导入）"""
    cookie = normalize_cookie(cookie)
    if not cookie or 'SESSDATA=' not in cookie.upper():
        return {'ok': False, 'status': 'error', 'error': '没有拿到登录 Cookie'}
    op, _jar = build_opener(cookie)
    nav = jget(op, 'https://api.bilibili.com/x/web-interface/nav', retries=2)
    d = nav.get('data') or {}
    if nav.get('code') != 0 or not d.get('isLogin'):
        return {'ok': False, 'status': 'error',
                'error': '登录校验失败：%s %s' % (nav.get('code'), nav.get('message') or '')}
    new_mid = int(d.get('mid') or 0)
    try:
        import profiles as pfmod
        with LOCK:
            old_mid = int(STATE.get('mid') or 0)
        if old_mid and old_mid != new_mid:
            pfmod.save_current_state(force=True)
            pfmod.save_cookie_for(old_mid, load_cookie())
        save_cookie(cookie)
        pfmod.save_cookie_for(new_mid, cookie)
        if pfmod.has_local_library(new_mid):
            pfmod.load_local_into_state(new_mid)
            with LOCK:
                STATE['authed'] = True
                STATE['visitor_cookie'] = STATE.get('visitor_cookie') or ''
                STATE['face'] = d.get('face') or STATE.get('face') or ''
            save_library()
            pfmod.maybe_auto_sync_background(new_mid)
            log('login ok (%s) reuse local profile: %s (%s)' % (source, d.get('uname'), new_mid))
            return {'ok': True, 'status': 'ok', 'from_cache': True, 'uname': d.get('uname') or '', 'started': False}
    except Exception as e:
        log('profile reuse check failed:', repr(e)[:120])
    save_cookie(cookie)
    with LOCK:
        STATE['authed'] = True
        STATE['mid'] = new_mid
        STATE['uname'] = d.get('uname') or ''
        STATE['face'] = d.get('face') or ''
    save_library()
    started = start_import(cookie)
    log('login ok (%s): %s (%s)' % (source, d.get('uname'), d.get('mid')))
    return {'ok': True, 'status': 'ok', 'uname': d.get('uname') or '', 'started': started}


def _qr_png_b64(text):
    """生成高对比 PNG（8px/格、4 模块标准留白），手机相机比 SVG 描边更容易识别。"""
    try:
        import segno
        import io as _io
        q = segno.make(text, error='m', micro=False)
        bio = _io.BytesIO()
        q.save(bio, kind='png', scale=8, border=4, dark='#10131c', light='#ffffff')
        return 'data:image/png;base64,' + base64.b64encode(bio.getvalue()).decode('ascii')
    except Exception as e:
        log('qr png failed:', repr(e))
        return ''


def qr_login_start(fmt='app'):
    op, jar = build_opener('')
    try:
        op.open(urllib.request.Request('https://www.bilibili.com/', headers={'User-Agent': UA}),
                timeout=12).read(2048)
    except Exception:
        pass
    j = jget(op, 'https://passport.bilibili.com/x/passport-login/web/qrcode/generate?source=main-fe-header',
             retries=3)
    if j.get('code') != 0:
        return {'ok': False, 'error': '生成二维码失败：%s %s' % (j.get('code'), j.get('message') or '')}
    d = j.get('data') or {}
    key = d.get('qrcode_key') or ''
    raw_url = d.get('url') or ''
    if not key or not raw_url:
        return {'ok': False, 'error': '二维码数据异常'}
    # B站新版返回 account.bilibili.com/h5/... 网页链接，部分 App 扫码器不识别；
    # 默认改写成 App 原生扫码登录链接（同一个 qrcode_key，poll 完全一致）
    if fmt == 'raw':
        scan_url = raw_url
    else:
        scan_url = ('https://passport.bilibili.com/h5-app/passport/login/scan?navhide=1&qrcode_key='
                    + urllib.parse.quote(key))
    img = _qr_png_b64(scan_url)
    svg = '' if img else _qr_svg(scan_url)
    if not img and not svg:
        return {'ok': False, 'error': '二维码渲染失败'}
    with LOGIN_LOCK:
        now = time.time()
        for k in list(QR_SESSIONS.keys()):
            if now - QR_SESSIONS[k]['created'] > 900:
                QR_SESSIONS.pop(k, None)
        QR_SESSIONS[key] = {'key': key, 'opener': op, 'jar': jar, 'created': now}
    return {'ok': True, 'key': key, 'img': img, 'svg': svg, 'url': scan_url, 'fmt': fmt}


def _parse_set_cookies(set_cookie_headers):
    out = {}
    for sc in (set_cookie_headers or []):
        first = str(sc).split(';', 1)[0].strip()
        if '=' in first:
            k, v = first.split('=', 1)
            k = k.strip()
            if k:
                out[k] = v.strip().strip('"')
    return out


def _collect_cookie_map(jar, raw_sc, d):
    cook = {}
    for ck in (jar or []):
        try:
            cook[ck.name] = ck.value
        except Exception:
            pass
    cook.update(_parse_set_cookies(raw_sc))
    info = (d or {}).get('cookie_info') or {}
    for item in (info.get('cookies') or []):
        if isinstance(item, dict) and item.get('name'):
            cook[str(item['name'])] = str(item.get('value') or '')
    try:
        q = urllib.parse.parse_qs(urllib.parse.urlsplit((d or {}).get('url') or '').query)
        for k2, v2 in q.items():
            if v2 and k2 in ('DedeUserID', 'DedeUserID__ckMd5', 'sid', 'bili_jct', 'SESSDATA') and not cook.get(k2):
                cook[k2] = v2[0]
    except Exception:
        pass
    return cook


def _qr_http_get(opener, url):
    """返回 (json_dict_or_None, set_cookie_list, err_str)，同时把响应 Cookie 留在 opener jar 里"""
    req = urllib.request.Request(url, headers={
        'User-Agent': UA, 'Referer': 'https://www.bilibili.com/',
        'Accept': 'application/json, text/plain, */*', 'Accept-Language': 'zh-CN,zh;q=0.9',
    })
    try:
        with opener.open(req, timeout=15) as r:
            body = r.read()
            if (r.headers.get('Content-Encoding') or '').lower() == 'gzip':
                body = gzip.decompress(body)
            sc = r.headers.get_all('Set-Cookie') or []
            try:
                return json.loads(body.decode('utf-8', 'replace')), sc, None
            except Exception:
                return None, sc, '响应解析失败'
    except urllib.error.HTTPError as e:
        sc = e.headers.get_all('Set-Cookie') if e.headers else []
        sc = list(sc or [])
        try:
            body = e.read()
            j = json.loads(body.decode('utf-8', 'replace'))
            e.close()
            return j, sc, None
        except Exception:
            try:
                e.close()
            except Exception:
                pass
            return None, sc, 'HTTP %s' % getattr(e, 'code', '?')
    except Exception as e:
        return None, [], repr(e)[:120]


def qr_login_poll(key):
    with LOGIN_LOCK:
        s = QR_SESSIONS.get(key)
    if not s:
        return {'ok': False, 'status': 'expired', 'error': '二维码会话已失效，请刷新二维码'}

    def _finish_login(ck_str):
        try:
            res = complete_login(ck_str, source='qr')
        except Exception as e:
            log('qr complete_login exception:', traceback.format_exc()[-400:])
            return {'ok': True, 'status': 'retry', 'message': '登录凭据已拿到，正在重试校验账号…'}
        if res.get('ok'):
            with LOGIN_LOCK:
                QR_SESSIONS.pop(key, None)
            res['status'] = 'ok'
            return res
        s['login_tries'] = int(s.get('login_tries') or 0) + 1
        if s['login_tries'] >= 6:
            with LOGIN_LOCK:
                QR_SESSIONS.pop(key, None)
            return {'ok': False, 'status': 'error',
                    'error': '登录校验未通过：' + str(res.get('error') or '')[:80] + '（请刷新二维码重试）'}
        return {'ok': True, 'status': 'retry', 'message': '登录校验中，正在自动重试…'}

    # 已拿到完整 Cookie 但上次校验因网络失败时，直接重试校验，不重复消耗二维码状态
    if s.get('ready_cookie'):
        return _finish_login(s['ready_cookie'])

    u = ('https://passport.bilibili.com/x/passport-login/web/qrcode/poll?qrcode_key=%s&source=main-fe-header'
         % urllib.parse.quote(key))
    j, raw_sc, err = _qr_http_get(s['opener'], u)
    if j is None:
        return {'ok': True, 'status': 'retry', 'message': '网络波动，正在自动重连 B 站…'}
    outer_c = j.get('code')
    if outer_c != 0:
        if outer_c == 86038 or (j.get('data') or {}).get('code') == 86038:
            with LOGIN_LOCK:
                QR_SESSIONS.pop(key, None)
            return {'ok': True, 'status': 'expired'}
        s['err_count'] = int(s.get('err_count') or 0) + 1
        if s['err_count'] > 10:
            with LOGIN_LOCK:
                QR_SESSIONS.pop(key, None)
            return {'ok': False, 'status': 'error', 'error': '扫码状态查询失败（%s），请刷新二维码' % (j.get('message') or outer_c)}
        return {'ok': True, 'status': 'retry', 'message': '扫码状态同步中（%s）…' % (j.get('message') or outer_c)}
    s['err_count'] = 0
    d = j.get('data') or {}
    c = d.get('code')
    if c == 86101:
        return {'ok': True, 'status': 'waiting'}
    if c == 86090:
        return {'ok': True, 'status': 'scanned'}
    if c == 86038:
        with LOGIN_LOCK:
            QR_SESSIONS.pop(key, None)
        return {'ok': True, 'status': 'expired'}
    if c != 0:
        return {'ok': True, 'status': 'waiting', 'raw': c, 'message': d.get('message') or ''}

    cook = _collect_cookie_map(s['jar'], raw_sc, d)
    # 兜底：部分客户端版本只给 crossDomainUrl，需要请求一遍拿齐 Set-Cookie
    if not cook.get('SESSDATA'):
        cross = d.get('crossDomainUrl') or d.get('cross_domain_url') or []
        if isinstance(cross, str):
            cross = [cross]
        for cu in list(cross)[:5]:
            if isinstance(cu, str) and cu.startswith('http'):
                _cj, _sc, _e = _qr_http_get(s['opener'], cu)
                cook.update(_parse_set_cookies(_sc))
    cook.update(_parse_set_cookies(raw_sc))
    for ck in s['jar']:
        try:
            cook.setdefault(ck.name, ck.value)
        except Exception:
            pass
    ck_str = cookie_from_dict(cook)
    if 'SESSDATA=' not in ck_str.upper():
        log('qr poll code=0 but missing SESSDATA, keys=%s' % ','.join(sorted(cook.keys())))
        return {'ok': False, 'status': 'error', 'error': 'B 站未返回登录 Cookie，请点「刷新二维码」重试（或改用浏览器登录）'}
    with LOGIN_LOCK:
        if key in QR_SESSIONS:
            QR_SESSIONS[key]['ready_cookie'] = ck_str
    return _finish_login(ck_str)


# ---- 极简 WebSocket 客户端（用于 Chrome DevTools Protocol，仅本机 127.0.0.1） ----
class MiniWS:
    def __init__(self, sock, rest):
        self.s = sock
        self.buf = rest
        self._ids = itertools.count(1)

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass

    def _read_exact(self, n):
        while len(self.buf) < n:
            d = self.s.recv(65536)
            if not d:
                raise ConnectionError('websocket closed')
            self.buf += d
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def _frame(self, opcode, payload):
        n = len(payload)
        hdr = bytearray([0x80 | opcode])
        if n < 126:
            hdr.append(0x80 | n)
        elif n < 65536:
            hdr.append(0x80 | 126)
            hdr += struct.pack('>H', n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack('>Q', n)
        mask = os.urandom(4)
        hdr += mask
        return bytes(hdr) + bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

    def send_text(self, text):
        self.s.sendall(self._frame(0x1, text.encode('utf-8')))

    def recv_text(self):
        msg = bytearray()
        while True:
            b0, b1 = self._read_exact(2)
            fin = bool(b0 & 0x80)
            op = b0 & 0x0f
            masked = bool(b1 & 0x80)
            ln = b1 & 0x7f
            if ln == 126:
                ln = struct.unpack('>H', self._read_exact(2))[0]
            elif ln == 127:
                ln = struct.unpack('>Q', self._read_exact(8))[0]
            mk = self._read_exact(4) if masked else b''
            payload = self._read_exact(ln) if ln else b''
            if mk:
                payload = bytes(b ^ mk[i & 3] for i, b in enumerate(payload))
            if op == 0x9:  # ping -> pong
                try:
                    p = bytearray([0x8A])
                    if len(payload) < 126:
                        p.append(len(payload))
                    else:
                        p.append(126)
                        p += struct.pack('>H', len(payload))
                    self.s.sendall(bytes(p) + payload)
                except Exception:
                    pass
                continue
            if op == 0x8:
                raise ConnectionError('websocket closed by peer')
            if op in (0x1, 0x0):
                msg += payload
                if fin:
                    return bytes(msg).decode('utf-8', 'replace')

    def call(self, method, params=None, timeout=10):
        mid = next(self._ids)
        self.s.settimeout(timeout)
        self.send_text(json.dumps({'id': mid, 'method': method, 'params': params or {}}))
        while True:
            m = json.loads(self.recv_text())
            if m.get('id') == mid:
                return m


def ws_connect(url):
    u = urllib.parse.urlsplit(url)
    host = u.hostname or '127.0.0.1'
    port = u.port or 80
    path = u.path or '/'
    if u.query:
        path += '?' + u.query
    s = socket.create_connection((host, port), timeout=8)
    key = base64.b64encode(os.urandom(16)).decode('ascii')
    req = ('GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
           'Sec-WebSocket-Key: %s\r\nSec-WebSocket-Version: 13\r\n\r\n') % (path, host, port, key)
    s.sendall(req.encode('ascii'))
    buf = b''
    while b'\r\n\r\n' not in buf:
        d = s.recv(4096)
        if not d:
            s.close()
            raise ConnectionError('handshake eof')
        buf += d
    head, rest = buf.split(b'\r\n\r\n', 1)
    first = head.split(b'\r\n')[0]
    if b' 101' not in first:
        s.close()
        raise ConnectionError('handshake failed: %r' % first[:80])
    return MiniWS(s, rest)


def cdp_targets(port):
    with urllib.request.urlopen('http://127.0.0.1:%d/json/list' % port, timeout=3) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def cdp_fetch_cookies(port, domain='bilibili.com'):
    targets = cdp_targets(port)
    pages = [t for t in targets if t.get('type') == 'page' and t.get('webSocketDebuggerUrl')]
    if not pages:
        pages = [t for t in targets if t.get('webSocketDebuggerUrl')]
    out = {}
    urls = []
    for t in pages:
        urls.append(t.get('url') or '')
        try:
            ws = ws_connect(t['webSocketDebuggerUrl'])
        except Exception:
            continue
        try:
            try:
                ws.call('Network.enable', {}, timeout=4)
            except Exception:
                pass
            r = ws.call('Network.getAllCookies', {}, timeout=6)
            for c in ((r.get('result') or {}).get('cookies') or []):
                if domain not in (c.get('domain') or '').lower():
                    continue
                nm = c.get('name') or ''
                if nm:
                    out[nm] = c.get('value') or ''
            if not out and (r.get('error') or not (r.get('result') or {}).get('cookies')):
                # 兜底：browser 级 Storage.getCookies
                try:
                    with urllib.request.urlopen('http://127.0.0.1:%d/json/version' % port, timeout=3) as vr:
                        burl = json.loads(vr.read().decode('utf-8', 'replace')).get('webSocketDebuggerUrl')
                    if burl:
                        bws = ws_connect(burl)
                        try:
                            r2 = bws.call('Storage.getCookies', {}, timeout=6)
                            for c in ((r2.get('result') or {}).get('cookies') or []):
                                if domain in (c.get('domain') or '').lower():
                                    nm = c.get('name') or ''
                                    if nm:
                                        out[nm] = c.get('value') or ''
                        finally:
                            bws.close()
                except Exception:
                    pass
        except Exception as e:
            log('cdp cookie error:', repr(e)[:100])
        finally:
            ws.close()
    return out, urls


def _browser_set(**kw):
    with LOGIN_LOCK:
        BROWSER_LOGIN.update(kw)


def browser_login_status():
    with LOGIN_LOCK:
        proc = BROWSER_LOGIN.get('proc')
        alive = proc is not None and proc.poll() is None
        return {
            'status': BROWSER_LOGIN['status'],
            'msg': BROWSER_LOGIN['msg'],
            'error': BROWSER_LOGIN['error'],
            'uname': BROWSER_LOGIN['uname'],
            'running': bool(alive and BROWSER_LOGIN['status'] in ('starting', 'waiting')),
        }


def _browser_close(port, proc):
    try:
        with urllib.request.urlopen('http://127.0.0.1:%d/json/version' % port, timeout=2) as vr:
            burl = json.loads(vr.read().decode('utf-8', 'replace')).get('webSocketDebuggerUrl')
        if burl:
            bws = ws_connect(burl)
            try:
                bws.call('Browser.close', {}, timeout=3)
            except Exception:
                pass
            bws.close()
    except Exception:
        pass
    for _ in range(15):
        if proc.poll() is not None:
            break
        time.sleep(0.15)
    if proc.poll() is None:
        try:
            proc.terminate()
        except Exception:
            pass
        try:
            proc.wait(timeout=3)
        except Exception:
            try:
                subprocess.run(['taskkill', '/PID', str(proc.pid), '/T', '/F'],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            except Exception:
                pass


def _browser_watch(port, proc):
    t0 = time.time()
    ready = False
    while time.time() - t0 < 25:
        if proc.poll() is not None:
            break
        try:
            if cdp_targets(port):
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.35)
    if not ready:
        _browser_set(status='error', error='登录窗口没有正常启动', msg='登录窗口启动失败，可改用扫码登录')
        _browser_close(port, proc)
        return
    _browser_set(status='waiting',
                 msg='请在弹出的 B 站窗口中登录（密码 / 短信验证码 / 扫码都可以），登录成功后这里会自动继续')
    time.sleep(1.2)
    base_sess = ''
    try:
        cook0, _u0 = cdp_fetch_cookies(port)
        base_sess = cook0.get('SESSDATA') or ''
    except Exception:
        pass
    while time.time() - t0 < 600:
        if proc.poll() is not None:
            break
        try:
            cook, urls = cdp_fetch_cookies(port)
        except Exception:
            time.sleep(0.6)
            continue
        sess = cook.get('SESSDATA') or ''
        on_main = any((u or '').startswith('https://www.bilibili.com') for u in urls)
        if sess and (sess != base_sess or on_main):
            res = complete_login(cookie_from_dict(cook), source='browser')
            if res.get('ok'):
                _browser_set(status='ok', uname=res.get('uname') or '',
                             msg='登录成功：%s，正在读取收藏夹…' % (res.get('uname') or ''), error='')
                _browser_close(port, proc)
                return
            log('browser login verify failed:', res.get('error'))
            if sess != base_sess:
                base_sess = sess  # 避免同一个无效 cookie 反复校验
        time.sleep(0.9)
    _browser_close(port, proc)
    with LOGIN_LOCK:
        if BROWSER_LOGIN['status'] in ('starting', 'waiting'):
            BROWSER_LOGIN.update(status='closed', msg='登录窗口已关闭，没有检测到登录')


def browser_login_start():
    with LOGIN_LOCK:
        proc = BROWSER_LOGIN.get('proc')
        if proc is not None and proc.poll() is None and BROWSER_LOGIN['status'] in ('starting', 'waiting'):
            return {'ok': True, 'running': True, 'status': BROWSER_LOGIN['status'],
                    'msg': BROWSER_LOGIN['msg']}
    edge = find_edge()
    if not edge:
        return {'ok': False, 'error': '没有找到 Edge 浏览器，请改用「扫码登录」'}
    try:
        os.makedirs(LOGIN_PROFILE_DIR, exist_ok=True)
    except Exception:
        pass
    port = 0
    for cand in range(9333, 9400):
        s = socket.socket()
        try:
            s.settimeout(0.12)
            if s.connect_ex(('127.0.0.1', cand)) != 0:
                port = cand
                break
        finally:
            s.close()
    if not port:
        return {'ok': False, 'error': '找不到可用端口'}
    args = [edge,
            '--remote-debugging-port=%d' % port,
            '--user-data-dir=' + LOGIN_PROFILE_DIR,
            '--no-first-run', '--no-default-browser-check', '--disable-sync',
            '--disable-background-networking',
            '--disable-features=msEdgeFirstRunExperience,msEdgeSidebarV2',
            '--window-size=1000,780',
            '--app=https://passport.bilibili.com/login']
    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as e:
        return {'ok': False, 'error': '启动浏览器窗口失败：%s' % e}
    _browser_set(status='starting', msg='正在打开 B 站登录窗口…', error='', port=port, proc=proc,
                 started=time.time(), uname='')
    threading.Thread(target=_browser_watch, args=(port, proc), daemon=True).start()
    return {'ok': True, 'running': True, 'status': 'starting'}


# ---- 读取本机浏览器保存的 B 站登录状态（尽力而为） ----
HARVEST_STOP = threading.Event()


def _dpapi_unprotect(data):
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [('cbData', wintypes.DWORD), ('pbData', ctypes.POINTER(ctypes.c_char))]

    buf = ctypes.create_string_buffer(data, len(data))
    bin_ = DATA_BLOB(len(data), buf)
    bout = DATA_BLOB()
    ok = ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(bin_), None, None, None, None, 0,
                                                  ctypes.byref(bout))
    if not ok:
        raise OSError('CryptUnprotectData failed: %d' % ctypes.get_last_error())
    try:
        return ctypes.string_at(bout.pbData, bout.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(bout.pbData)


def _chromium_master_key(user_data_dir):
    with open(os.path.join(user_data_dir, 'Local State'), 'r', encoding='utf-8') as f:
        ls = json.load(f)
    enc = base64.b64decode(ls['os_crypt']['encrypted_key'])
    if not enc.startswith(b'DPAPI'):
        raise ValueError('unsupported key format')
    return _dpapi_unprotect(enc[5:])


def _decrypt_chromium_cookie(enc, key, host_key, db_version):
    if enc[:3] == b'v20':
        raise RuntimeError('app_bound')
    if enc[:3] not in (b'v10', b'v11'):
        return None
    if not key:
        return None
    from Crypto.Cipher import AES
    iv = b' ' * 16
    dec = AES.new(key, AES.MODE_CBC, iv).decrypt(enc[3:])
    pad = dec[-1]
    if 1 <= pad <= 16:
        dec = dec[:-pad]
    if db_version >= 24 and len(dec) > 32:
        if dec[:32] == hashlib.sha256(host_key.encode('utf-8')).digest():
            dec = dec[32:]
    return dec.decode('utf-8', 'replace')


def _read_chromium_cookies(user_data_dir, browser_name):
    out, errs = {}, []
    bound = False
    profiles = []
    try:
        for name in os.listdir(user_data_dir):
            if name == 'Default' or name.startswith('Profile '):
                p = os.path.join(user_data_dir, name, 'Network', 'Cookies')
                if os.path.exists(p):
                    profiles.append((name, p))
    except Exception:
        pass
    for name, path in profiles:
        tmp = os.path.join(tempfile.gettempdir(), 'bm_ck_%s_%s.sqlite' % (browser_name, name.replace(' ', '_')))
        try:
            for suf in ('', '-wal', '-shm', '-journal'):
                if os.path.exists(path + suf):
                    shutil.copy2(path + suf, tmp + suf)
        except PermissionError:
            errs.append('%s 正在运行并独占 Cookie 文件，无法读取' % browser_name)
            continue
        except Exception as e:
            errs.append('复制 %s Cookie 失败：%s' % (browser_name, e))
            continue
        try:
            con = sqlite3.connect(tmp)
            try:
                dbv = int(con.execute("select value from meta where key='version'").fetchone()[0])
            except Exception:
                dbv = 0
            key = None
            try:
                key = _chromium_master_key(user_data_dir)
            except Exception:
                pass
            rows = con.execute("select host_key, name, value, encrypted_value from cookies "
                               "where host_key like '%bilibili.com'").fetchall()
            for host, cname, val, enc in rows:
                if not val and enc:
                    try:
                        val = _decrypt_chromium_cookie(enc, key, host, dbv)
                    except RuntimeError:
                        bound = True
                        continue
                    except Exception:
                        continue
                if val and cname not in out:
                    out[cname] = val
            con.close()
        except Exception as e:
            errs.append('%s Cookie 库读取失败：%s' % (browser_name, e))
        finally:
            for suf in ('', '-wal', '-shm', '-journal'):
                try:
                    os.remove(tmp + suf)
                except Exception:
                    pass
    if bound and 'SESSDATA' not in out:
        errs.append('%s 的 Cookie 使用应用绑定加密（v20），外部程序无法解密' % browser_name)
    return out, errs


def _read_firefox_cookies():
    out, errs = {}, []
    base = os.path.expandvars(r'%APPDATA%\Mozilla\Firefox\Profiles')
    if not os.path.isdir(base):
        return out, errs
    try:
        names = os.listdir(base)
    except Exception:
        return out, errs
    for name in names:
        p = os.path.join(base, name, 'cookies.sqlite')
        if not os.path.exists(p):
            continue
        tmp = os.path.join(tempfile.gettempdir(), 'bm_ff_ck.sqlite')
        try:
            shutil.copy2(p, tmp)
        except PermissionError:
            errs.append('Firefox 正在运行并独占 Cookie 文件，无法读取')
            continue
        except Exception:
            continue
        try:
            con = sqlite3.connect(tmp)
            for host, cname, val in con.execute(
                    "select host, name, value from moz_cookies where host like '%bilibili.com'"):
                if val and cname not in out:
                    out[cname] = val
            con.close()
        except Exception as e:
            errs.append('Firefox Cookie 库读取失败：%s' % e)
        finally:
            try:
                os.remove(tmp)
            except Exception:
                pass
    return out, errs


def harvest_browser_cookies():
    """尽力读取本机 Edge / Chrome / Firefox 里保存的 B 站 Cookie"""
    errs = []
    best = {}
    local = os.environ.get('LOCALAPPDATA') or ''
    for bname, sub in (('Edge', r'Microsoft\Edge\User Data'), ('Chrome', r'Google\Chrome\User Data')):
        d = os.path.join(local, sub)
        if os.path.isdir(d):
            o, e = _read_chromium_cookies(d, bname)
            if o.get('SESSDATA') and not best.get('SESSDATA'):
                best = o
            errs.extend(e)
    o, e = _read_firefox_cookies()
    if o.get('SESSDATA') and not best.get('SESSDATA'):
        best = o
    errs.extend(e)
    return best, errs


def browser_cookie_import():
    out, errs = harvest_browser_cookies()
    if out.get('SESSDATA'):
        res = complete_login(cookie_from_dict(out), source='browser-import')
        if res.get('ok'):
            return res
        errs.append(res.get('error') or '校验失败')
    msg = '；'.join(dict.fromkeys(errs)) if errs else '没有在本机浏览器里找到 B 站登录状态'
    return {'ok': False, 'status': 'error', 'error': msg}


def start_browser_harvest_watch():
    """后台轻量守候：一旦浏览器退出、Cookie 可读，就自动导入登录态（只跑一次）"""
    def _run():
        while not HARVEST_STOP.is_set():
            try:
                ck = load_cookie()
                if ck and 'SESSDATA=' in ck.upper():
                    return
                out, errs = harvest_browser_cookies()
                if out.get('SESSDATA'):
                    res = complete_login(cookie_from_dict(out), source='browser-auto')
                    log('auto browser harvest:', res.get('ok'), res.get('error') or res.get('uname'))
                    if res.get('ok'):
                        return
                if any('应用绑定加密' in e for e in errs):
                    return
            except Exception:
                pass
            HARVEST_STOP.wait(4)
    threading.Thread(target=_run, daemon=True).start()


# ----------------------------------------------------------------------------
# 播放地址解析与代理
# ----------------------------------------------------------------------------
BV_RE = re.compile(r'^BV[0-9A-Za-z]{10}$')
BV_PAGE_RE = re.compile(r'^(BV[0-9A-Za-z]{10})(?:#p(\d+))?$', re.I)
ADHOC_ITEMS = {}
PAGES_CACHE = {}   # bvid -> (ts, pages)
PAGES_LOCK = threading.Lock()


def get_pages(bvid):
    """获取稿件全部分P列表（30 分钟内存缓存）"""
    bvid = (bvid or '').strip()
    if not BV_RE.match(bvid):
        return []
    now = time.time()
    with PAGES_LOCK:
        ent = PAGES_CACHE.get(bvid)
        if ent and now - ent[0] < 1800:
            return ent[1]
    try:
        op, _ = build_opener(full_cookie())
        j = jget(op, 'https://api.bilibili.com/x/player/pagelist?bvid=%s' % bvid, timeout=12, retries=2)
    except Exception:
        j = {}
    data = j.get('data') or []
    if j.get('code') != 0 or not data:
        # W-COV：pagelist 失败时退回 view 接口的 pages（含各分P真实 duration），避免把合集总时长当分P时长
        try:
            op2, _ = build_opener(full_cookie())
            jv = jget(op2, 'https://api.bilibili.com/x/web-interface/view?bvid=%s' % bvid, timeout=8, retries=1)
            if jv.get('code') == 0:
                data = ((jv.get('data') or {}).get('pages') or [])
        except Exception:
            data = data or []
        if not data:
            with PAGES_LOCK:
                ent = PAGES_CACHE.get(bvid)
                return ent[1] if ent else []
    pages = [{'page': int(d.get('page') or (i + 1)), 'cid': d.get('cid') or 0,
              'part': d.get('part') or ('P%d' % (i + 1)),
              'duration': d.get('duration') or 0}
             for i, d in enumerate(data)]
    with PAGES_LOCK:
        PAGES_CACHE[bvid] = (now, pages)
    return pages


def _page_item(base_item, page_no, force_hash_key=False):
    """基于基础 item 构造指定分P的独立 item（cid/part/page_duration/独立 key）"""
    bvid = (base_item.get('bvid') or '').strip()
    pages = get_pages(bvid) if bvid else []
    if not pages:
        out = dict(base_item)
        _pno_fb = int(page_no or out.get('page') or 1)
        if force_hash_key and _pno_fb > 1:
            out['page'] = _pno_fb
            out['key'] = '%s#p%d' % (bvid, _pno_fb)
        # W-COV：拿不到分P列表时，绝不把合集总时长误当当前分P时长（否则覆盖校验全错、永远疑版本/多P不符）
        if _pno_fb > 1 and float(out.get('page_duration') or 0) <= 5:
            try:
                import lyric_covfix as _lcf_pi
                if _lcf_pi.duration_looks_like_collection_total(out):
                    out['duration'] = 0
                    out['dur'] = 0
                    out['page_duration'] = 0
                    out['duration_unknown'] = True
            except Exception:
                pass
        return out
    idx = max(0, min(len(pages) - 1, int(page_no or 1) - 1))
    pg = pages[idx]
    pno = pg['page']
    out = dict(base_item)
    main_t = base_item.get('main_title') or base_item.get('title') or pg.get('part') or bvid
    out['main_title'] = main_t
    out['page'] = pno
    out['cid'] = pg['cid'] or out.get('cid') or 0
    part_s = (pg.get('part') or '').strip()
    out['part'] = part_s
    out['part_title'] = part_s
    out['track_no'] = pno
    out['collection_title'] = main_t
    out['page_duration'] = pg['duration'] or 0
    out['pages_count'] = len(pages)
    # 按当前 P 显示对应分P的真实标题（仅当分P小标题只是纯序号如 P2/第2集 时拼接主标题）
    _part_real = bool(part_s) and not re.fullmatch(r'(?:[Pp]?\s*\d+|第\s*\d+\s*[集Pp曲首]?)', part_s)
    if _part_real:
        out['title'] = part_s
    else:
        out['title'] = ('%s（P%d）' % (main_t, pno)) if pno > 1 else main_t
    # 搜索主源：多P合集当前分P是一首独立歌，分P标题优先；仅纯序号/缺失时回退合集主标题
    out['search_title'] = part_s if _part_real else main_t
    if pg.get('duration'):
        out['total_duration'] = sum(int(p.get('duration') or 0) for p in pages)
        out['duration'] = int(pg['duration'])
        if 'dur' in out:
            out['dur'] = int(pg['duration'])
    # 规范化键：P1 统一裸 BV 键（缓存与默认页一致），P2 及以上统一 #pN，保证 key 与 page 一一对应
    out['key'] = bvid if pno == 1 else ('%s#p%d' % (bvid, pno))
    return out


def find_item(key):
    key = (key or '').strip()
    m = BV_PAGE_RE.match(key)
    if m and m.group(2):
        return item_from_bvid(key)
    with LOCK:
        for it in STATE['items']:
            if it.get('key') == key:
                try:
                    if bvid_multi(it.get('bvid')):
                        # 裸 BV 键规范化代表 P1；要取 P2 必须用 key='BVxxx#p2' 明确指定
                        return _page_item(it, 1)
                except Exception:
                    pass
                return it
        if key in ADHOC_ITEMS:
            return ADHOC_ITEMS[key]
    try:
        import rec as recmod
        extra = recmod.find_extra(key)
        if extra and (extra.get('bvid') or '') == key and bvid_multi(key):
            return _page_item(extra, 1)
        return extra
    except Exception:
        return None


def bvid_multi(bvid):
    if not bvid or not BV_RE.match(bvid):
        return False
    pages = get_pages(bvid)
    return len(pages) > 1


def item_from_bvid(bvid):
    """任意 B 站视频（含 BVxxx#pN 指定分P）临时当作可播放曲目，不写入曲库"""
    raw = (bvid or '').strip()
    m = BV_PAGE_RE.match(raw)
    if not m:
        return None
    bvid = m.group(1)
    page_no = int(m.group(2) or 1)
    explicit_p = bool(m.group(2))
    with LOCK:
        if explicit_p and raw in ADHOC_ITEMS:
            return ADHOC_ITEMS[raw]
        if not explicit_p and bvid in ADHOC_ITEMS:
            return ADHOC_ITEMS[bvid]
    base = None
    if explicit_p:
        try:
            base = find_item(bvid)
        except Exception:
            base = None
    if not base:
        with LOCK:
            if bvid in ADHOC_ITEMS:
                base = ADHOC_ITEMS[bvid]
    if not base or not base.get('title'):
        op, _ = build_opener(full_cookie())
        j = jget(op, 'https://api.bilibili.com/x/web-interface/view?bvid=%s' % bvid)
        if j.get('code') != 0:
            return None
        d = j.get('data') or {}
        try:
            _pgs_v = d.get('pages') or []
            if _pgs_v:
                with PAGES_LOCK:
                    PAGES_CACHE[bvid] = (time.time(), [
                        {'page': int(x.get('page') or (i + 1)), 'cid': x.get('cid') or 0,
                         'part': x.get('part') or ('P%d' % (i + 1)), 'duration': x.get('duration') or 0}
                        for i, x in enumerate(_pgs_v)])
        except Exception:
            pass
        base = {
            'key': bvid, 'bvid': bvid, 'type': 2, 'valid': True,
            'aid': d.get('aid') or 0,
            'cid': d.get('cid') or 0,
            'title': re.sub(r'\s+', ' ', d.get('title') or bvid).strip(),
            'desc': d.get('desc') or '',
            'cover': d.get('pic') or '',
            'upper': ((d.get('owner') or {}).get('name') or ''),
            'duration': d.get('duration') or 0,
            'total_duration': d.get('duration') or 0,
            'pages_count': len(d.get('pages') or []) or 1,
            'tid': d.get('tid') or 0,
            'tname': (d.get('tname') or TID_NAME.get(d.get('tid') or 0) or '').strip(),
            'tname_v2': (d.get('tname_v2') or '').strip(),
            'cat': 'other', 'adhoc': True,
        }
    it = _page_item(base, page_no, force_hash_key=explicit_p)
    with LOCK:
        ADHOC_ITEMS[it['key']] = it
        if explicit_p:
            ADHOC_ITEMS[raw] = it
    return it


_LYR_PREFETCH = {'running': False, 'queue': []}
_RETIME_DEDUPE = {}
_RETIME_DEDUPE_LOCK = threading.Lock()


def _retime_sig(lines, source='', match=''):
    """重打轴幂等签名：歌词文本内容 + 来源 + 匹配歌名。"""
    import hashlib as _hl_rt
    try:
        h = _hl_rt.sha1(json.dumps((lines or [])[:600], ensure_ascii=False, sort_keys=True).encode('utf-8', 'replace')).hexdigest()[:16]
    except Exception:
        h = str(len(lines or []))
    return (h, str(source or ''), str(match or ''))


def _retime_dedupe_lookup(key, sig, now=None, window=20.0):
    """W15-A：同一视频同一份歌词文本短时间重复点击「重打轴」→ 返回上次结果（dedup=True），不重复计算/写盘/刷日志。"""
    now = time.time() if now is None else float(now)
    with _RETIME_DEDUPE_LOCK:
        prev = _RETIME_DEDUPE.get(str(key or ''))
        if prev and prev.get('sig') == sig and (now - float(prev.get('ts') or 0)) < float(window) and prev.get('result'):
            out = dict(prev['result'])
            out['dedup'] = True
            return out
        for old_k in list(_RETIME_DEDUPE.keys())[:40]:
            if now - float((_RETIME_DEDUPE.get(old_k) or {}).get('ts') or 0) > 120.0:
                _RETIME_DEDUPE.pop(old_k, None)
    return None


def _retime_dedupe_store(key, sig, result, now=None):
    if not isinstance(result, dict) or not result.get('ok'):
        return
    with _RETIME_DEDUPE_LOCK:
        _RETIME_DEDUPE[str(key or '')] = {'sig': sig, 'ts': time.time() if now is None else float(now),
                                          'result': dict(result)}


def _w53_manual_override_call(key, fn, *args, **kwargs):
    """W53：手动点击生成/选源/打轴等入口统一包装（手动优先级高于固化缓存，但不覆盖固化缓存）。

    在 lyrics 手动覆盖作用域内执行 fn：作用域内 lyrics._write_cache 遇到已固化（confirmed_by_user）/
    手动对轴（manual_aligned）缓存一律拒绝写入，因此手动生成的新歌词只返回当前会话显示，
    固化缓存文件原样保留（下次重播仍用原固化歌词）；仅用户再次显式「固化」
    （/api/lyrics/confirm → lyrics.confirm_lyrics）才覆盖固化缓存。
    返回结果补 manual_override=True；若本次确有固化缓存被保留，再补 solidified_preserved=True。
    """
    k = str(key or '')
    was_solid = False
    mo_on = False
    try:
        import lyrics as _lyr_mo
    except Exception:
        _lyr_mo = None
    if _lyr_mo is not None and k:
        try:
            was_solid = bool(_lyr_mo._is_solidified_cache(_lyr_mo._read_cache(k)))
        except Exception:
            was_solid = False
        try:
            mo_on = bool(_lyr_mo.manual_override_enter(k))
        except Exception:
            mo_on = False
    try:
        res = fn(*args, **kwargs)
    finally:
        if _lyr_mo is not None and mo_on:
            try:
                _lyr_mo.manual_override_exit(k)
            except Exception:
                pass
    if isinstance(res, dict) and k:
        try:
            res = dict(res)
            res['manual_override'] = True
            if was_solid:
                res['solidified_preserved'] = True
        except Exception:
            pass
    return res


def start_lyric_prefetch(keys):
    """后台单线程串行预热普通歌词缓存（跳过已有合格缓存，不打断前台即时取词）"""
    clean_keys = []
    seen = set()
    for k in (keys or []):
        k = str(k or '').strip()
        if k and k not in seen:
            seen.add(k)
            clean_keys.append(k)
    if not clean_keys:
        return False
    _LYR_PREFETCH['queue'] = list(dict.fromkeys(clean_keys[:12] + list(_LYR_PREFETCH['queue'])))[:16]
    if _LYR_PREFETCH['running']:
        return True
    _LYR_PREFETCH['running'] = True

    def _worker():
        try:
            import lyrics as lyrmod
        except Exception:
            _LYR_PREFETCH['running'] = False
            return
        try:
            while _LYR_PREFETCH['queue']:
                k = _LYR_PREFETCH['queue'].pop(0)
                try:
                    it = find_item(k) or item_from_bvid(k)
                    if not it:
                        continue
                    # W15-A：自动预热先去重——同一视频已完成过字幕生成/显示判断（档案命中）直接跳过，不再重复自动识别
                    try:
                        import lyric_archive as _arc_pf
                        if (_arc_pf.should_skip_auto(it.get('key') or k, _arc_pf.OP_LYRIC_GEN, it)
                                or _arc_pf.should_skip_auto(it.get('key') or k, _arc_pf.OP_LYRIC_DISPLAY, it)):
                            continue
                    except Exception:
                        pass
                    # 合集/串烧且已有编译缓存时不要覆盖
                    cur = lyrmod._read_cache(it.get('key') or k)
                    if cur and cur.get('ok') and cur.get('source') == 'compilation':
                        continue
                    # 按需字幕性能预算：非 ktv 模式后台预热只走轻量曲库匹配，不触发 lyrics src='auto' 的全曲 GPU ASR
                    _bg_auto_pf = False
                    try:
                        import play_modes as _pm_pf
                        _bg_auto_pf = _pm_pf.bg_subtitle_auto_enabled()
                    except Exception:
                        _bg_auto_pf = False
                    if _bg_auto_pf:
                        lyrmod.get_lyrics(it, src='auto', force=False)
                    else:
                        try:
                            import smart_lyric as _sm_pf
                            _sm_pf.get_smart_lyrics(it, force=False)
                        except Exception:
                            pass
                except Exception as e:
                    log('lyric prefetch item err:', k, repr(e)[:80])
                time.sleep(2.5)
        finally:
            _LYR_PREFETCH['running'] = False

    threading.Thread(target=_worker, name='lyric-prefetch', daemon=True).start()
    return True


def resolve_link_target(raw):
    """解析评论里的 B 站链接（BV、av、b23 短链、完整视频 URL）为临时可播放 item（不写曲库）"""
    s = str(raw or '').strip()
    if not s:
        return {'ok': False, 'error': '链接为空'}
    m = re.search(r'BV[0-9A-Za-z]{10}', s)
    if m:
        it = item_from_bvid(m.group(0))
        return {'ok': True, 'item': it} if it else {'ok': False, 'error': 'BV 视频信息获取失败（可能已下架或需登录）'}
    m23 = re.search(r'(?:https?://)?b23\.tv/([A-Za-z0-9]+)', s, re.I)
    if m23:
        u = 'https://b23.tv/' + m23.group(1)
        op, _ = build_opener(full_cookie())
        try:
            req = urllib.request.Request(u, headers={'User-Agent': UA, 'Referer': 'https://www.bilibili.com/'})
            with op.open(req, timeout=10) as r:
                final_url = r.geturl() or ''
        except Exception as e:
            return {'ok': False, 'error': 'b23 短链跳转失败：' + str(e)[:80]}
        mb = re.search(r'BV[0-9A-Za-z]{10}', final_url)
        if mb:
            it = item_from_bvid(mb.group(0))
            return {'ok': True, 'item': it} if it else {'ok': False, 'error': '短链目标视频信息获取失败'}
        ma2 = re.search(r'av(\d{1,12})', final_url, re.I)
        if ma2:
            s = 'av' + ma2.group(1)
        else:
            return {'ok': False, 'error': '短链目标不是视频页（' + final_url[:60] + '）'}
    m_av = re.search(r'(?:av(\d{1,12})|[?&]aid=(\d{1,12}))', s, re.I)
    if m_av:
        aid = m_av.group(1) or m_av.group(2)
        op, _ = build_opener(full_cookie())
        try:
            j = jget(op, 'https://api.bilibili.com/x/web-interface/view?aid=%s' % aid)
        except Exception as e:
            return {'ok': False, 'error': 'av 视频查询失败：' + str(e)[:80]}
        if j.get('code') != 0 or not (j.get('data') or {}).get('bvid'):
            return {'ok': False, 'error': 'av%d 视频不存在或不可见（%s）' % (int(aid), j.get('message') or '')}
        d = j['data']
        bvid = d['bvid']
        with LOCK:
            hit = ADHOC_ITEMS.get(bvid)
        if hit:
            return {'ok': True, 'item': hit}
        it = {
            'key': bvid, 'bvid': bvid, 'type': 2, 'valid': True,
            'cid': d.get('cid') or 0,
            'title': re.sub(r'\s+', ' ', d.get('title') or bvid).strip(),
            'cover': d.get('pic') or '',
            'upper': ((d.get('owner') or {}).get('name') or ''),
            'duration': d.get('duration') or 0,
            'tname': '评论链接', 'cat': 'other', 'adhoc': True,
        }
        with LOCK:
            ADHOC_ITEMS[bvid] = it
        return {'ok': True, 'item': it}
    return {'ok': False, 'error': '未识别到 BV 号、av 号或 b23 短链'}


def resolve_cid(item):
    if not item:
        return 0
    bvid0 = (item.get('bvid') or '').strip()
    pno0 = int(item.get('page') or 1)
    if bvid0 and BV_RE.match(bvid0):
        pages0 = get_pages(bvid0) or []
        if len(pages0) > 1:
            for pg0 in pages0:
                if int(pg0.get('page') or 0) == pno0 and pg0.get('cid'):
                    return pg0['cid']
            idx0 = max(0, min(len(pages0) - 1, pno0 - 1))
            if pages0[idx0].get('cid'):
                return pages0[idx0]['cid']
    if item.get('cid'):
        return item['cid']
    op, _ = build_opener(full_cookie())
    bvid = item.get('bvid') or ''
    if not bvid:
        return 0
    j = jget(op, 'https://api.bilibili.com/x/player/pagelist?bvid=%s' % bvid)
    data = j.get('data') or []
    if j.get('code') == 0 and data:
        idx = int(item.get('page') or 1) - 1
        if idx < 0 or idx >= len(data):
            idx = 0
        item['cid'] = data[idx].get('cid') or 0
        save_library()
        return item['cid']
    return 0


_AUDIO_PREF = [30280, 30232, 30216]   # 192K / 132K / 64K（从高到低）
AUDIO_LABELS = {30280: '高 · 192K', 30232: '中 · 132K', 30216: '低 · 64K', 30250: '杜比全景声', 30251: 'Hi-Res 无损'}
VIDEO_LABELS = {127: '8K', 126: '杜比视界', 125: 'HDR', 120: '4K', 116: '1080P60', 112: '1080P+', 80: '1080P',
                74: '720P60', 64: '720P', 32: '480P', 16: '360P'}


def _pick_audio(audios, aq=None):
    """按偏好挑一条音频流：aq 给定时取最接近且不高于 aq 的；默认最高（192K）"""
    if not audios:
        return None
    ids = sorted({int(a.get('id') or 0) for a in audios} - {0}, reverse=True)
    want = None
    if aq:
        try:
            want = int(aq)
        except Exception:
            want = None
    if want and want in ids:
        tid = want
    elif want:
        lower = [i for i in ids if i <= want]
        tid = lower[0] if lower else min(ids)
    else:
        tid = 30280 if 30280 in ids else ids[0]
    for a in audios:
        if int(a.get('id') or 0) == tid:
            return a
    return audios[0]


def _cache_default_aq():
    try:
        import cache_media as _cm
        return _cm.get_audio_aq()
    except Exception:
        return None


def _cache_default_qn():
    try:
        import cache_media as _cm
        return _cm.get_video_qn()
    except Exception:
        return None


def fetch_playurl(item, aq=None):
    cid = resolve_cid(item)
    if not cid:
        raise RuntimeError('无法获取视频分P信息')
    bvid = item.get('bvid')
    if not bvid:
        raise RuntimeError('仅支持视频稿件')
    op, _ = build_opener(full_cookie())
    u = ('https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&fnval=16&qn=64&fourk=0'
         % (bvid, cid))
    j = jget(op, u)
    if j.get('code') != 0:
        raise RuntimeError('playurl %s %s' % (j.get('code'), j.get('message') or ''))
    data = j.get('data') or {}
    dash = data.get('dash') or {}
    audios = list(dash.get('audio') or [])
    if dash.get('flac') and dash['flac'].get('audio'):
        audios.append(dict(dash['flac']['audio'], id=dash['flac'].get('display') or 30251))
    if dash.get('dolby') and (dash['dolby'].get('audio') or []):
        for a in dash['dolby']['audio']:
            audios.append(dict(a, id=30250))
    eu = None
    urls = []
    ctype = 'audio/mp4'
    a = _pick_audio(audios, aq) if audios else None
    if a:
        aid = int(a.get('id') or 0)
        cand = []
        for k in ('baseUrl', 'base_url'):
            if a.get(k):
                cand.append(a[k])
        for x in (a.get('backupUrl') or a.get('backup_url') or []):
            if x:
                cand.append(x)
        if cand:
            urls = cand
            eu = aid
    if not urls:
        # 老视频可能只有 durl
        for d in (data.get('durl') or []):
            if d.get('url'):
                urls.append(d['url'])
        if urls:
            ctype = None  # 用上游返回的类型
    if not urls:
        raise RuntimeError('没有可用的音频流（可能是充电专属/付费/版权受限稿件）')
    return {'ts': time.time(), 'urls': urls, 'ctype': ctype, 'aid': eu, 'aid_us': bool(urls)}


def _video_qn(j, want_qn=None):
    """从 playurl 响应的 dash.video 里按 qn 选画面：默认取账号可用的最高清晰度；指定 qn 时取 ≤qn 的最高档。
    同档优先 H.264(avc1)，其次 HEVC；音频不在这里处理。"""
    dash = ((j.get('data') or {}).get('dash') or {})
    vids = list(dash.get('video') or [])
    if not vids:
        raise RuntimeError('该视频没有可用的 DASH 画面流')
    acc = [int(x) for x in ((j.get('data') or {}).get('accept_quality') or []) if str(x).isdigit()]
    ids = sorted({int(v.get('id') or 0) for v in vids if v.get('id')}, reverse=True)
    if acc:
        ids = [i for i in ids if i in acc] or ids
    if want_qn:
        lower = [i for i in ids if i <= int(want_qn)]
        tid = lower[0] if lower else min(ids)
    else:
        tid = ids[0] if ids else 0
    tier = [v for v in vids if int(v.get('id') or 0) == tid]

    def rank(v):
        codec = (v.get('codecs') or '').lower()
        avc = 2 if codec.startswith('avc1') else (0 if (codec.startswith('hev') or codec.startswith('hvc') or codec.startswith('av01')) else 1)
        return (avc, int(v.get('bandwidth') or 0))

    tier.sort(key=rank, reverse=True)
    best = tier[0]
    urls = []
    for k in ('baseUrl', 'base_url'):
        if best.get(k):
            urls.append(best[k])
    for x in (best.get('backupUrl') or best.get('backup_url') or []):
        if x:
            urls.append(x)
    if not urls:
        raise RuntimeError('没有可用的视频流地址')
    return {'ts': time.time(), 'urls': urls, 'ctype': 'video/mp4',
            'quality': tid, 'codecs': best.get('codecs'), 'width': best.get('width'), 'height': best.get('height'),
            'fps': (best.get('frameRate') or best.get('frame_rate')), 'ids': ids, 'accept': acc}


def fetch_video(item, qn=None):
    """取 MV 画面流：默认自动取该账号权限内最高的清晰度；qn 指定则取不高于该档且可用的最高档"""
    cid = resolve_cid(item)
    bvid = item.get('bvid') or ''
    if not cid or not bvid:
        raise RuntimeError('无法获取视频信息')
    op, _ = build_opener(full_cookie())
    u = ('https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&fnval=4048&qn=%s&fourk=1'
         % (bvid, cid, int(qn) if qn else 127))
    j = jget(op, u)
    if j.get('code') != 0:
        raise RuntimeError('playurl %s %s' % (j.get('code'), j.get('message') or ''))
    return _video_qn(j, qn)


def account_perm():
    """当前登录账号的权限（是否登录 / 是否大会员），用于说明“为什么最高只有这个清晰度”"""
    out = {'login': False, 'vip': False, 'vip_label': '', 'uname': ''}
    try:
        op, _ = build_opener(full_cookie())
        j = jget(op, 'https://api.bilibili.com/x/web-interface/nav')
        d = j.get('data') or {}
        out['login'] = bool(d.get('isLogin'))
        vs = int(d.get('vipStatus') or 0)
        out['vip'] = vs == 1
        out['vip_label'] = str((d.get('vip_label') or {}).get('text') or '')
        out['uname'] = str(d.get('uname') or '')
    except Exception as e:
        out['error'] = str(e)[:80]
    return out


def video_quality_info(item):
    """给前端画质菜单：账号权限 + 实际可用的视频档位 / 音频档位"""
    perm = account_perm()
    cid = resolve_cid(item)
    bvid = item.get('bvid') or ''
    op, _ = build_opener(full_cookie())
    u = ('https://api.bilibili.com/x/player/playurl?bvid=%s&cid=%s&fnval=4048&qn=127&fourk=1' % (bvid, cid))
    j = jget(op, u)
    if j.get('code') != 0:
        return {'ok': False, 'error': 'playurl %s %s' % (j.get('code'), j.get('message') or ''), 'perm': perm}
    data = j.get('data') or {}
    acc = [int(x) for x in (data.get('accept_quality') or []) if str(x).isdigit()]
    desc = data.get('accept_description') or []
    vids = list(((data.get('dash') or {}).get('video')) or [])
    have = {}
    for v in vids:
        q = int(v.get('id') or 0)
        if q not in have or str(v.get('codecs') or '').startswith('avc1'):
            have.setdefault(q, []).append(str(v.get('codecs') or ''))
            if str(v.get('codecs') or '').startswith('avc1'):
                have[q] = ['AVC'] + [x for x in have[q] if x != 'AVC']
    tiers = []
    for i, q in enumerate(acc):
        if q in have:
            tiers.append({'id': q, 'label': desc[i] if i < len(desc) else VIDEO_LABELS.get(q, str(q)),
                          'codec': 'AVC/HEVC' if len(set(have[q])) > 1 else have[q][0]})
    tiers.sort(key=lambda x: x['id'], reverse=True)
    auds = list(((data.get('dash') or {}).get('audio')) or [])
    aids = sorted({int(a.get('id') or 0) for a in auds} - {0}, reverse=True)
    atiers = [{'id': a, 'label': AUDIO_LABELS.get(a, str(a))} for a in aids]
    return {'ok': True, 'perm': perm, 'accept': acc, 'video': tiers, 'audio': atiers,
            'best_video': tiers[0]['id'] if tiers else 0, 'best_audio': atiers[0]['id'] if atiers else 0}


def send_json(handler, code, obj):
    body = json.dumps(obj, ensure_ascii=False).encode('utf-8')
    try:
        handler.send_response(code)
        handler.send_header('Content-Type', 'application/json; charset=utf-8')
        handler.send_header('Content-Length', str(len(body)))
        handler.send_header('Cache-Control', 'no-store')
        handler.end_headers()
        handler.wfile.write(body)
    except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
        pass


# ---- 音频单流共享：把一次完整拉取的结果缓存在内存/磁盘，所有客户端读同一份 ----
_AS_BUF = {}          # key -> {'data': bytes, 'ts': float, 'ctype': str}
_AS_LOCK = threading.Lock()
_AS_MAX_TOTAL = 3 * 1024 * 1024 * 1024   # 3GB 上限


def _as_shared_get(key):
    with _AS_LOCK:
        ent = _AS_BUF.get(key)
        if ent and time.time() - ent['ts'] < 1800:
            return ent
        return None


def _as_shared_put(key, data, ctype):
    with _AS_LOCK:
        _AS_BUF[key] = {'data': data, 'ts': time.time(), 'ctype': ctype or 'audio/mp4'}
        # 超限时淘汰最旧
        tot = sum(len(v['data']) for v in _AS_BUF.values())
        while tot > _AS_MAX_TOTAL and len(_AS_BUF) > 1:
            old = sorted(_AS_BUF.items(), key=lambda kv: kv[1]['ts'])[0][0]
            tot -= len(_AS_BUF[old]['data'])
            _AS_BUF.pop(old, None)


def _find_item_memory_only(key):
    """只查内存曲库 STATE['items'] 与 ADHOC_ITEMS，绝不触发 bvid_multi/get_pages/item_from_bvid 网络请求。"""
    k = str(key or '').strip()
    if not k:
        return None
    base_k = k.split('#', 1)[0]
    with LOCK:
        for it in STATE.get('items') or []:
            if not isinstance(it, dict):
                continue
            if it.get('key') == k:
                return it
        if k in ADHOC_ITEMS and isinstance(ADHOC_ITEMS[k], dict):
            return ADHOC_ITEMS[k]
        for it in ADHOC_ITEMS.values():
            if isinstance(it, dict) and it.get('key') == k:
                return it
        for it in STATE.get('items') or []:
            if isinstance(it, dict) and it.get('bvid') and (it.get('bvid') == k or it.get('bvid') == base_k):
                return it
    return None


def _log_local_media_hit(key, item, path, media_kind='audio'):
    """本地缓存命中播放监控日志（按 key+文件 30 秒节流，files 记录本地文件绝对路径）。"""
    try:
        import moni_log as _ml
        try:
            sz_mb = os.path.getsize(path) / 1048576.0
        except Exception:
            sz_mb = 0.0
        kind_cn = '视频' if media_kind == 'mv' else '音频'
        t = str((item or {}).get('title') or key or '')
        _ml.log_throttled(
            'media', '本地媒体缓存命中播放',
            'play_hit:%s:%s:%s' % (media_kind, key, path), min_interval=30.0,
            detail='直接读取本地文件，未从网络重复下载（本地%s文件，%.2f MB）；key=%s；曲目=%s' % (
                kind_cn, sz_mb, key, t[:60]),
            files=[path], status='ok')
    except Exception:
        pass


def _lookup_local_audio(key):
    try:
        import cache_media as _cm
        return _cm.lookup_local_media(key, 'audio', allow_downloads=True)
    except Exception:
        return None


def _as_stream_shared(handler, item, head_only=False, aq=None):
    """把整首音频一次性拉进共享缓冲并分发给所有客户端（Range 也按本地字节切）。返回 True 表示已处理。"""
    key = str(item.get('key') or item.get('bvid') or '')
    if not key:
        return False
    ck = key + '|' + (str(aq) if aq else 'auto')
    # 1) 本地落盘缓存优先（cache_media：自动缓存 + downloads 已下载音频）
    if not aq:
        try:
            import cache_media as _cm
            _lp = _cm.lookup_local_media(key, 'audio', allow_downloads=True)
            if _lp:
                try:
                    if isinstance(item, dict) and item.get('aid'):
                        handler.qid = item.get('aid')
                except Exception:
                    pass
                _log_local_media_hit(key, item, _lp, 'audio')
                _cm.serve_local(handler, _lp, head_only=head_only)
                return True
        except Exception:
            pass
    ent = _as_shared_get(ck)
    if ent is None:
        # 2) 拉一次上游（走原有逻辑，但只取一次完整数据）
        data = None
        ctype = 'audio/mp4'
        try:
            with LOCK:
                pu = AUDIO_CACHE.get(ck)
            if not pu or time.time() - pu.get('ts', 0) > 1500:
                pu = fetch_playurl(item, aq=(aq if aq else _cache_default_aq()))
                with LOCK:
                    AUDIO_CACHE[ck] = pu
            headers = {'User-Agent': UA, 'Referer': 'https://www.bilibili.com/', 'Origin': 'https://www.bilibili.com'}
            ckc = full_cookie()
            if ckc:
                headers['Cookie'] = ckc
            for url in (pu.get('urls') or [])[:3]:
                try:
                    req = urllib.request.Request(url, headers=headers)
                    resp = urllib.request.urlopen(req, timeout=30)
                    try:
                        data = resp.read()
                        ctype = resp.headers.get('Content-Type') or 'audio/mp4'
                    finally:
                        try:
                            resp.close()
                        except Exception:
                            pass
                    if data:
                        break
                except Exception:
                    continue
        except Exception as e:
            log('shared audio fetch error:', repr(e)[:120])
            data = None
        if not data:
            return False
        _as_shared_put(ck, data, ctype)
        ent = {'data': data, 'ctype': ctype}
    data = ent['data']
    size = len(data)
    rng = handler.headers.get('Range') if handler.headers else None
    start, end = 0, size - 1
    status = 200
    if rng and rng.startswith('bytes='):
        try:
            spec = rng[6:].split(',')[0].strip()
            a0, _, b0 = spec.partition('-')
            if a0:
                start = int(a0)
                if b0:
                    end = min(size - 1, int(b0))
            elif b0:
                start = max(0, size - int(b0))
            if start > end or start >= size:
                handler.send_response(416)
                handler.send_header('Content-Range', 'bytes */%d' % size)
                handler.send_header('Content-Length', '0')
                handler.end_headers()
                return True
            status = 206
        except Exception:
            start, end, status = 0, size - 1, 200
    chunk = data[start:end + 1]
    handler.send_response(status)
    handler.send_header('Content-Type', ent.get('ctype') or 'audio/mp4')
    handler.send_header('Accept-Ranges', 'bytes')
    handler.send_header('Content-Length', str(len(chunk)))
    if status == 206:
        handler.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
    handler.send_header('Cache-Control', 'no-store')
    handler.send_header('X-BM-Shared-Stream', '1')
    handler.end_headers()
    if head_only:
        return True
    try:
        handler.wfile.write(chunk)
    except Exception:
        pass
    return True


def stream_audio(handler, item, head_only=False, aq=None):
    # 单流共享：同一首歌只从上游拉一次（本地缓存/内存共享），多窗口多标签共享同一份字节
    try:
        if _as_stream_shared(handler, item, head_only=head_only, aq=aq):
            return
    except Exception as _e:
        log('shared audio path error:', repr(_e)[:120])
    key = str(item['key']) + '|' + (str(aq) if aq else 'auto')
    # 本地播放自动落盘缓存/已下载音频命中：直接走本地文件（秒开、可拖动进度）
    if not aq:
        try:
            import cache_media as _cm
            _lp = _cm.lookup_local_media(item['key'], 'audio', allow_downloads=True)
            if _lp:
                try:
                    if item.get('aid'):
                        handler.qid = item.get('aid')
                except Exception:
                    pass
                _log_local_media_hit(item['key'], item, _lp, 'audio')
                _cm.serve_local(handler, _lp, head_only=head_only)
                return
        except Exception as _e:
            log('local audio serve error:', repr(_e)[:100])
    last_err = 'unknown'
    for attempt in range(2):
        with LOCK:
            ent = AUDIO_CACHE.get(key)
        if not ent or time.time() - ent['ts'] > 1500:
            try:
                ent = fetch_playurl(item, aq=(aq if aq else _cache_default_aq()))
            except Exception as e:
                last_err = str(e)
                send_json(handler, 502, {'error': last_err})
                return
            with LOCK:
                AUDIO_CACHE[key] = ent
        if isinstance(ent, dict) and ent.get('aid'):
            try:
                handler.qid = ent['aid']
            except Exception:
                pass
        rng = handler.headers.get('Range')
        for url in ent['urls'][:3]:
            headers = {
                'User-Agent': UA,
                'Referer': 'https://www.bilibili.com/',
                'Origin': 'https://www.bilibili.com',
            }
            ck = full_cookie()
            if ck:
                headers['Cookie'] = ck
            if rng:
                headers['Range'] = rng
            req = urllib.request.Request(url, headers=headers)
            try:
                resp = urllib.request.urlopen(req, timeout=25)
            except urllib.error.HTTPError as e:
                code = e.code
                e.close()
                last_err = 'upstream HTTP %s' % code
                if code in (401, 403, 410):
                    continue  # 链接过期，换备选/刷新
                if code == 416:
                    try:
                        handler.send_response(416)
                        handler.send_header('Content-Range', 'bytes */*')
                        handler.send_header('Content-Length', '0')
                        handler.end_headers()
                    except Exception:
                        pass
                    return
                continue
            except Exception as e:
                last_err = repr(e)[:100]
                continue
            # 成功拿到上游流
            try:
                status = resp.status
                ct = resp.headers.get('Content-Type') or 'audio/mp4'
                if ent.get('ctype') == 'audio/mp4' and 'mp4' in ct:
                    ct = 'audio/mp4'
                handler.send_response(status)
                handler.send_header('Content-Type', ct)
                if isinstance(ent, dict) and ent.get('aid'):
                    handler.send_header('X-Audio-Id', str(ent.get('aid')))
                cl = resp.headers.get('Content-Length')
                if cl:
                    handler.send_header('Content-Length', cl)
                cr = resp.headers.get('Content-Range')
                if cr:
                    handler.send_header('Content-Range', cr)
                handler.send_header('Accept-Ranges', 'bytes')
                handler.send_header('Cache-Control', 'no-store')
                handler.end_headers()
                if head_only:
                    resp.close()
                    return
                _tw = _tf = None
                if not rng or rng.startswith('bytes=0-'):
                    try:
                        import cache_media as _cm
                        if _cm.should_autocache('audio'):
                            _tw, _tf = _cm.make_tee('audio', item['key'])
                    except Exception:
                        _tw = _tf = None
                _eof = False
                try:
                    while True:
                        chunk = resp.read(64 * 1024)
                        if not chunk:
                            _eof = True
                            break
                        if _tw:
                            _tw(chunk)
                        handler.wfile.write(chunk)
                finally:
                    if _tf:
                        _tf(_eof)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass
            except Exception as e:
                log('stream relay error:', repr(e)[:120])
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            return
        with LOCK:
            AUDIO_CACHE.pop(key, None)
        time.sleep(0.25)
    send_json(handler, 502, {'error': last_err})


def stream_video(handler, item, head_only=False, qn=None):
    raw_key = str(item.get('key') or item.get('bvid') or '')
    # 本地视频缓存优先：命中自动缓存或 downloads 已下载 MP4 直接本地分片播放，不碰网络流
    if raw_key:
        try:
            import cache_media as _cm
            _lpv = _cm.lookup_local_media(raw_key, 'mv', allow_downloads=True)
            if _lpv:
                try:
                    handler.qid = item.get('aid') or item.get('cid') or (qn or 0)
                except Exception:
                    pass
                _log_local_media_hit(raw_key, item, _lpv, 'mv')
                _cm.serve_local(handler, _lpv, head_only=head_only, content_type='video/mp4')
                return
        except Exception as _e:
            log('local video serve error:', repr(_e)[:100])
    key = str(item['key']) + '|' + (str(qn) if qn else 'auto')
    last_err = 'unknown'
    for attempt in range(2):
        with LOCK:
            ent = VIDEO_CACHE.get(key)
        if not ent or time.time() - ent['ts'] > 1500:
            try:
                ent = fetch_video(item, qn=(qn if qn else _cache_default_qn()))
            except Exception as e:
                last_err = str(e)
                send_json(handler, 502, {'error': last_err})
                return
            with LOCK:
                VIDEO_CACHE[key] = ent
        try:
            handler.qid = ent.get('quality')
        except Exception:
            pass
        rng = handler.headers.get('Range')
        for url in ent['urls'][:3]:
            headers = {
                'User-Agent': UA,
                'Referer': 'https://www.bilibili.com/',
                'Origin': 'https://www.bilibili.com',
            }
            ck = full_cookie()
            if ck:
                headers['Cookie'] = ck
            if rng:
                headers['Range'] = rng
            req = urllib.request.Request(url, headers=headers)
            try:
                resp = urllib.request.urlopen(req, timeout=25)
            except urllib.error.HTTPError as e:
                code = e.code
                e.close()
                last_err = 'upstream HTTP %s' % code
                if code in (401, 403, 410):
                    continue
                if code == 416:
                    try:
                        handler.send_response(416)
                        handler.send_header('Content-Range', 'bytes */*')
                        handler.send_header('Content-Length', '0')
                        handler.end_headers()
                    except Exception:
                        pass
                    return
                continue
            except Exception as e:
                last_err = repr(e)[:100]
                continue
            try:
                status = resp.status
                ct = resp.headers.get('Content-Type') or 'video/mp4'
                if 'mp4' in ct:
                    ct = 'video/mp4'
                handler.send_response(status)
                handler.send_header('Content-Type', ct)
                if isinstance(ent, dict) and ent.get('quality'):
                    handler.send_header('X-Video-Qn', str(ent.get('quality')))
                cl = resp.headers.get('Content-Length')
                if cl:
                    handler.send_header('Content-Length', cl)
                cr = resp.headers.get('Content-Range')
                if cr:
                    handler.send_header('Content-Range', cr)
                handler.send_header('Accept-Ranges', 'bytes')
                handler.send_header('Cache-Control', 'no-store')
                handler.end_headers()
                if head_only:
                    resp.close()
                    return
                _tw = _tf = None
                if not rng or rng.startswith('bytes=0-'):
                    try:
                        import cache_media as _cm
                        if _cm.should_autocache('mv'):
                            _tw, _tf = _cm.make_tee('mv', item['key'])
                    except Exception:
                        _tw = _tf = None
                _eof = False
                try:
                    while True:
                        chunk = resp.read(96 * 1024)
                        if not chunk:
                            _eof = True
                            break
                        if _tw:
                            _tw(chunk)
                        handler.wfile.write(chunk)
                finally:
                    if _tf:
                        _tf(_eof)
            except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
                pass
            except Exception as e:
                log('video relay error:', repr(e)[:120])
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            return
        with LOCK:
            VIDEO_CACHE.pop(key, None)
        time.sleep(0.25)
    send_json(handler, 502, {'error': last_err})


# ----------------------------------------------------------------------------
# HTTP 服务
# ----------------------------------------------------------------------------
_LYRIC_REFRESH_LOCK = threading.RLock()
_LYRIC_REFRESH_JOBS = {}


def r_rf_stage(r):
    if isinstance(r, dict) and r.get('ok'):
        return '已完成（%s）' % (r.get('path_id') or '歌词')
    return str((r or {}).get('error') or '未完成')[:60] if isinstance(r, dict) else '未完成'


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def _send_bytes(self, code, ctype, data, extra=None):
        try:
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Cache-Control', 'no-store')
            if extra:
                for k, v in extra.items():
                    self.send_header(k, v)
            self.end_headers()
            if self.command != 'HEAD':
                self.wfile.write(data)
        except (BrokenPipeError, ConnectionAbortedError, ConnectionResetError):
            pass

    def _serve_mp4_range(self, path, ctype):
        try:
            sz = os.path.getsize(path)
            rng = self.headers.get('Range')
            code, start, end = 200, 0, sz - 1
            if rng and rng.startswith('bytes='):
                parts = rng[6:].split('-')
                try:
                    start = int(parts[0] or 0)
                    if parts[1]:
                        end = min(sz - 1, int(parts[1]))
                    code = 206
                except Exception:
                    pass
            ln = max(0, end - start + 1)
            self.send_response(code)
            self.send_header('Content-Type', ctype)
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Cache-Control', 'no-store')
            if code == 206:
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, sz))
            self.send_header('Content-Length', str(ln))
            self.end_headers()
            with open(path, 'rb') as f:
                f.seek(start)
                rem = ln
                while rem > 0:
                    ch = f.read(min(262144, rem))
                    if not ch:
                        break
                    self.wfile.write(ch)
                    rem -= len(ch)
        except Exception:
            pass

    def _serve_player(self):
        path = paths.resource_path('player.html')
        try:
            with open(path, 'rb') as f:
                data = f.read()
            # 把服务端本地落盘的外观/界面配置（ui_prefs.json）注入到所有 <script> 之前写回 localStorage，
            # 保证换浏览器、换端口、换电脑甚至全新浏览器配置下，第一次打开就是上次调好的外观，不用重调。
            prefs = portable_pack.load_ui_prefs() or {}
            html = data.decode('utf-8', 'replace')
            try:
                mtime_val = os.path.getmtime(path)
            except Exception:
                mtime_val = 0
            pj = json.dumps(prefs, ensure_ascii=False).replace('</', '<\\/') if prefs else '{}'
            # 同时注入 player.html 落盘修改时间戳，供前端自动检测新版本并自刷新，彻底告别旧缓存页面
            boot = ('<script>window.__BM_HTML_MTIME__=' + repr(mtime_val) + ';(function(){try{var p=' + pj +
                    ';for(var k in p){localStorage.setItem(k,p[k]);}}catch(e){}})();</script>')
            pos = html.find('<script')
            html = (html[:pos] + boot + html[pos:]) if pos >= 0 else (boot + html)
            data = html.encode('utf-8')
        except Exception as e:
            data = ('<h1>缺少 player.html</h1><pre>%s</pre>' % e).encode('utf-8')
            self._send_bytes(500, 'text/html; charset=utf-8', data)
            return
        self._send_bytes(200, 'text/html; charset=utf-8', data)

    def _serve_player_asset(self, rel):
        """W88：player.html 外置静态片段（static/player/*.js|.css）。
        仅允许白名单文件名（字母数字下划线点横线 + .js/.css），禁止目录穿越；找不到时 404，
        不影响 player.html 其余内联脚本。Cache-Control: no-store 由 _send_bytes 统一给出。"""
        try:
            name = os.path.basename(rel or '')
            if not name or name != rel or name.startswith('.') or not re.match(r'^[A-Za-z0-9_.-]+\.(js|css)$', name):
                self._send_bytes(404, 'text/plain; charset=utf-8', b'not found')
                return
            fp = paths.resource_path(os.path.join('static', 'player', name))
            with open(fp, 'rb') as f:
                data = f.read()
            ctype = 'application/javascript; charset=utf-8' if name.endswith('.js') else 'text/css; charset=utf-8'
            self._send_bytes(200, ctype, data)
        except Exception:
            try:
                self._send_bytes(404, 'text/plain; charset=utf-8', b'not found')
            except Exception:
                pass

    def _library_payload(self):
        with LOCK:
            payload = {
                'authed': STATE['authed'],
                'mid': STATE['mid'],
                'uname': STATE['uname'],
                'face': STATE.get('face') or '',
                'folders': STATE['folders'],
                # 裸 BV 键在曲库中统一代表第 1 集，绝不把历史/分页残留的 page>1 下发给前端造成错显「第N集」
                'items': [dict(it, page=1) if (isinstance(it, dict) and '#p' not in str(it.get('key') or '') and int(it.get('page') or 1) > 1) else it for it in STATE['items']],
                'updated': STATE['updated'],
                'progress': dict(STATE['progress']),
                'importing': IMPORTING,
            }
        try:
            import rec as recmod
            payload['recommend'] = recmod.public_rec()
        except Exception:
            payload['recommend'] = {}
        return payload

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path.startswith('/player_assets/'):
            self._serve_player_asset(path[len('/player_assets/'):])
            return
        if path in ('/', '/index.html', '/player.html'):
            self._serve_player()
            return
        if path in ('/force_ai_report', '/force_ai_report.html'):
            try:
                with open(os.path.join(BASE, 'force_ai_report.html'), 'rb') as _fr_f:
                    _fr_b = _fr_f.read()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(_fr_b)))
                self.end_headers()
                self.wfile.write(_fr_b)
            except Exception as _fr_e:
                send_json(self, 404, {'ok': False, 'error': '报告文件尚未生成：%s' % str(_fr_e)[:60]})
            return
        if path == '/api/sr_live/status':
            try:
                import sr_live
                send_json(self, 200, sr_live.status())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/sr_live/progress':
            try:
                import sr_live
                send_json(self, 200, {'ok': True, 'render': sr_live.get_render_progress()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/sr_live/output/'):
            try:
                import sr_live
                sr_live.serve_output(self, path[len('/api/sr_live/output/'):].strip('/'), head_only=False)
            except Exception:
                pass
            return
        if path == '/api/sr_live/output.mp4':
            try:
                import sr_live
                sr_live.serve_output(self, None, head_only=False)
            except Exception:
                pass
            return
        if path == '/api/lyric/auto_cfg':
            try:
                import smart_lyric as _smart_lyric
                send_json(self, 200, _smart_lyric.get_cfg_payload())
            except Exception as e:
                log('smart auto_cfg get err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120], 'cfg': {}, 'stats': {}})
            return
        if path == '/api/lyric/long_mix/status':
            try:
                import long_mix_api as _lmapi
                _qs_lm = urllib.parse.parse_qs(parsed.query)
                _key_lm = str((_qs_lm.get('key') or [''])[0] or '').strip()
                _since_lm = (_qs_lm.get('since') or [''])[0]
                _it_lm = None
                if _key_lm:
                    try:
                        _it_lm = _find_item_memory_only(_key_lm)
                    except Exception:
                        _it_lm = None
                send_json(self, 200, _lmapi.status(_key_lm, item=_it_lm, since=_since_lm))
            except Exception as e:
                log('long_mix status err:', traceback.format_exc()[-300:])
                send_json(self, 200, {
                    'ok': False, 'key': '', 'running': False, 'done': False, 'updating': False,
                    'state': 'error', 'version': 0, 'long_mix_version': 0,
                    'stable_until': 0, 'lines': [], 'lines_count': 0,
                    'error': str(e)[:120],
                })
            return
        if path == '/api/lyric/smart_gen_status':
            try:
                _qs_st = urllib.parse.parse_qs(parsed.query)
                _key_st = str((_qs_st.get('key') or [''])[0] or '').strip()
                import lyric_orchestrator as _orch_st
                send_json(self, 200, _orch_st.get_unified_smart_status(_key_st))
            except Exception as e:
                log('smart_gen_status err:', traceback.format_exc()[-300:])
                # 状态查询异常也不向前端抛旧模块残留红框错误，回干净就绪态（前端按 key 守卫处理）
                send_json(self, 200, {
                    'ok': True, 'key': str(locals().get('_key_st') or ''), 'running': False, 'done': False,
                    'cancelled': False, 'error': '', 'preview_lines': [], 'lines': [], 'lines_count': 0,
                    'stage': '准备就绪', 'pct': 0, 'video_type': '', 'video_type_label': '',
                    'method_note': '', 'result': None,
                })
            return
        if path in ('/api/hardware', '/api/models/catalog', '/api/models/status'):
            # W56 能力底座（唯一事实源）：硬件探测 / 模型目录 / 模型状态；BM_W56_ROUTER=0 时回滚旧路径
            try:
                import capability_router_api as _w56cr
                _w56_refresh = str((urllib.parse.parse_qs(parsed.query).get('refresh') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
                if path == '/api/hardware':
                    send_json(self, 200, _w56cr.api_hardware(refresh=_w56_refresh))
                elif path == '/api/models/catalog':
                    send_json(self, 200, _w56cr.api_catalog())
                else:
                    send_json(self, 200, _w56cr.api_models_status(refresh=_w56_refresh))
            except Exception as e:
                log('w56 router get err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path == '/api/ai_ability/status':
            # AI 能力面板（设置 S2 新组 ai）：聚合硬件/预算/网关/桥接模型/本地模型/ASR/开关/分级方案（只读，不返回 Key 明文）
            try:
                import ai_ability_api as _aiab
                _qs_ab = urllib.parse.parse_qs(parsed.query)
                _ab_refresh = str((_qs_ab.get('refresh') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
                send_json(self, 200, _aiab.status(refresh=_ab_refresh))
            except Exception as e:
                log('ai_ability status err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path == '/api/ai_ability/s5_state':
            # W69 S5：四小模型族状态（只读：自动分档推荐 / 缺模型下载清单 / 思考生效位；不启动/不下载）
            try:
                import ai_ability_api as _aiab
                _qs_s5 = urllib.parse.parse_qs(parsed.query)
                _s5_refresh = str((_qs_s5.get('refresh') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
                send_json(self, 200, _aiab.s5_state(refresh=_s5_refresh))
            except Exception as e:
                log('ai_ability s5_state err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path == '/api/ai_ability/downloads':
            # W48 AI 能力：后台下载任务进度（只读，不触发下载）
            try:
                import ai_ability_api as _aiab
                send_json(self, 200, _aiab.downloads_status())
            except Exception as e:
                log('ai_ability downloads err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path == '/api/lyric/llm_assist/providers':
            try:
                import llm_lyric_bridge as _llm_b
                try:
                    import lyric_llm_router as _llr_ps
                    _llr_ps.sync_profiles()
                except Exception:
                    pass
                _qs_p = urllib.parse.parse_qs(parsed.query)
                _probe_p = str((_qs_p.get('probe') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
                _provs = _llm_b.providers_status(probe=_probe_p)
                send_json(self, 200, {'ok': True, 'bridge_version': _llm_b.BRIDGE_VERSION,
                                      'default_order': list(_llm_b.AUTO_ORDER), 'providers': _provs})
            except Exception as e:
                log('llm_assist providers err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'providers': [], 'error': str(e)[:120]})
            return
        if path == '/api/lyric/bgm_rhythm_candidates':
            try:
                _qs_bc = urllib.parse.parse_qs(parsed.query)
                _key_bc = str((_qs_bc.get('key') or [''])[0] or '').strip()
                _net_bc = str((_qs_bc.get('net') or _qs_bc.get('online') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
                _it_bc = find_item(_key_bc) or item_from_bvid(_key_bc) if _key_bc else None
                if not _it_bc:
                    send_json(self, 200, {'ok': False, 'key': _key_bc, 'candidates': [], 'error': '曲目不存在'})
                    return
                import bgm_rhythm_lyric as _brl_c
                _cands_bc = _brl_c.list_orig_candidates(_it_bc, allow_network=_net_bc)
                send_json(self, 200, {'ok': True, 'key': _key_bc, 'candidates': _cands_bc})
            except Exception as e:
                log('bgm_rhythm_candidates err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'candidates': [], 'error': '候选列表读取失败：' + str(e)[:80]})
            return
        if path == '/api/assistant/tools':
            # W47 监控台 AI 助手：工具清单（只读/操作/权限级别）
            try:
                import assistant_api as _asst_t
                send_json(self, 200, _asst_t.tools_payload())
            except Exception as e:
                log('assistant tools err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'tools': [], 'error': str(e)[:120]})
            return
        if path == '/api/assistant/providers':
            try:
                import assistant_api as _asst_p
                _qs_as = urllib.parse.parse_qs(parsed.query)
                _probe_as = str((_qs_as.get('probe') or ['0'])[0] or '0').lower() in ('1', 'true', 'yes')
                send_json(self, 200, _asst_p.providers_payload(probe=_probe_as))
            except Exception as e:
                log('assistant providers err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'providers': [], 'error': str(e)[:120]})
            return
        if path == '/api/assistant/audit':
            try:
                import assistant_api as _asst_a
                _qs_au = urllib.parse.parse_qs(parsed.query)
                try:
                    _lim_au = max(1, min(200, int((_qs_au.get('limit') or ['50'])[0] or 50)))
                except Exception:
                    _lim_au = 50
                send_json(self, 200, _asst_a.audit_payload(_lim_au))
            except Exception as e:
                log('assistant audit err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'audit': [], 'error': str(e)[:120]})
            return
        if path == '/api/assistant/ui_events':
            # W50 监控台行为记录：最近 UI/特效/系统/工具事件（只读，来自 ui_events.jsonl）
            try:
                import assistant_api as _asst_ue
                _qs_ue = urllib.parse.parse_qs(parsed.query)
                try:
                    _lim_ue = max(1, min(500, int((_qs_ue.get('limit') or ['100'])[0] or 100)))
                except Exception:
                    _lim_ue = 100
                send_json(self, 200, _asst_ue.ui_events_payload(_lim_ue))
            except Exception as e:
                log('assistant ui_events err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'events': [], 'error': str(e)[:120]})
            return
        if path == '/api/voice/status':
            # W57 语音输入：本地短句 ASR 就绪探测（只查文件/标记，不加载模型、不拉起子进程）
            try:
                import voice_input_api as _voice_api
                _v_code, _v_pay = _voice_api.http_get(urllib.parse.parse_qs(parsed.query))
                send_json(self, _v_code, _v_pay)
            except Exception as e:
                log('voice status err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'ready': False, 'engine': 'faster-whisper-small',
                                      'error': 'voice_internal_error', 'message': str(e)[:90]})
            return
        if path == '/api/monitor/artifacts':
            try:
                import moni_log as _ml
                qs = urllib.parse.parse_qs(parsed.query)
                atype = (qs.get('type') or ['all'])[0] or 'all'
                kw_s = (qs.get('kw') or [''])[0] or ''
                try:
                    lim = max(1, min(2000, int((qs.get('limit') or ['300'])[0] or 300)))
                except Exception:
                    lim = 300
                send_json(self, 200, _ml.query_artifacts(art_type=atype, kw=kw_s, limit=lim))
            except Exception as e:
                log('monitor artifacts err:', traceback.format_exc()[-300:])
                send_json(self, 200, {
                    'ok': False, 'error': str(e)[:150], 'items': [], 'total': 0,
                    'summary': {'media_cache_count': 0, 'media_cache_mb': 0.0, 'download_count': 0, 'download_mb': 0.0},
                })
            return
        if path == '/api/playmodes/sources':
            try:
                import play_modes as _pm
                send_json(self, 200, {'ok': True, 'sources': _pm.get_sources_cfg(), 'counts': _pm.source_counts()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/html_version':
            try:
                send_json(self, 200, {'ok': True, 'mtime': os.path.getmtime(paths.resource_path('player.html'))})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': repr(e)})
            return
        if path == '/api/playmodes/overview':
            try:
                import play_modes as _pm_ov
                _d_ov = _pm_ov.get_overview()
                _d_ov['ok'] = True
                send_json(self, 200, _d_ov)
            except Exception as e:
                log('playmodes overview err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path.startswith('/api/playmodes/audio/'):
            _rest_pm = path[len('/api/playmodes/audio/'):]
            _kp_pm, _sep_pm, _which_pm = _rest_pm.rpartition('/')
            if not _sep_pm or _which_pm not in ('orig', 'acc'):
                send_json(self, 404, {'ok': False, 'error': '无效的音频接口'})
                return
            self.close_connection = True
            try:
                import play_modes as _pm_au
                _pm_au.serve_audio(self, _kp_pm, _which_pm, head_only=False)
            except Exception:
                pass
            return
        if path == '/api/monitor/overview':
            try:
                import moni_log as _ml
                send_json(self, 200, _ml.overview())
            except Exception as e:
                log('monitor overview err:', traceback.format_exc()[-300:])
                send_json(self, 200, {
                    'ok': False, 'error': str(e)[:150],
                    'sys': {'cpu_pct': None, 'gpu_pct': None, 'gpu_mem_mb': None, 'mem_used_mb': None},
                    'stats': {'lyric_count': 0, 'strip_count': 0, 'songid_count': 0, 'log_count': 0, 'log_dir': ''},
                    'gpu_guard': {'enabled': True, 'max_concurrent': 1, 'active_task': None, 'queued': 0, 'high_gpu_threshold': 80},
                    'pregen': {'enabled': False, 'state': 'idle', 'queue': [], 'done_today': []},
                    'top_slow': [],
                })
            return
        if path == '/api/monitor/logs':
            try:
                import moni_log as _ml
                qs = urllib.parse.parse_qs(parsed.query)
                try:
                    lim = max(1, min(2000, int((qs.get('limit') or ['200'])[0] or 200)))
                except Exception:
                    lim = 200
                kind_s = (qs.get('kind') or ['all'])[0]
                kw_s = (qs.get('kw') or [''])[0]
                send_json(self, 200, {'ok': True, 'logs': _ml.query_logs(limit=lim, kind=kind_s, kw=kw_s)})
            except Exception as e:
                log('monitor logs err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150], 'logs': []})
            return
        if path == '/api/monitor/log':
            # 运行监控台只读分页接口：?type=all|play|lyric|...&page=1&limit=100&kw=
            try:
                import moni_log as _ml
                qs = urllib.parse.parse_qs(parsed.query)
                ev_type = (qs.get('type') or qs.get('kind') or ['all'])[0] or 'all'
                kw_s = (qs.get('kw') or [''])[0] or ''
                try:
                    pg_n = max(1, int((qs.get('page') or ['1'])[0] or 1))
                except Exception:
                    pg_n = 1
                try:
                    lim_n = max(1, min(500, int((qs.get('limit') or ['100'])[0] or 100)))
                except Exception:
                    lim_n = 100
                send_json(self, 200, _ml.query_logs_paged(ev_type=ev_type, page=pg_n, limit=lim_n, kw=kw_s))
            except Exception as e:
                log('monitor log err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150], 'items': [], 'logs': [],
                                      'total': 0, 'page': 1, 'limit': 100, 'has_more': False})
            return
        if path == '/api/monitor/assets':
            # 本地成果索引只读接口：歌词缓存 / 伴奏消音 / 识曲结果 / 下载与缓存音视频（路径、大小、时间）
            try:
                import moni_log as _ml
                qs = urllib.parse.parse_qs(parsed.query)
                atype = (qs.get('type') or ['all'])[0] or 'all'
                kw_s = (qs.get('kw') or [''])[0] or ''
                try:
                    lim_n = max(1, min(2000, int((qs.get('limit') or ['500'])[0] or 500)))
                except Exception:
                    lim_n = 500
                send_json(self, 200, _ml.query_assets(art_type=atype, kw=kw_s, limit=lim_n))
            except Exception as e:
                log('monitor assets err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150], 'items': [], 'total': 0, 'summary': {}})
            return
        if path == '/api/ai_packs':
            try:
                import ai_packs as _aip
                send_json(self, 200, _aip.list_packs())
            except Exception as e:
                log('ai_packs list err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path == '/api/perf/tasks':
            try:
                import perf_tasks as _ptm
                send_json(self, 200, _ptm.overview())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120], 'tasks': []})
            return
        if path == '/api/perf/guard':
            # 性能保护只读状态：enabled/reserve_pct/max_pct/实时 GPU/CPU/内存/hot/state（纯内存读取，不阻塞）
            try:
                import perf_guard as _pgd
                send_json(self, 200, _pgd.get_guard_state())
            except Exception as e:
                log('perf guard get err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/degrade/policy':
            # W56 资源感知降级阶梯 L0-L3 + 关键节点 AI 介入决策（契约：{level, allow_ai, task, route?, reasons, cache_ver}）
            # 纯只读快照：模型由 W56-A Capability Router 决定；不启模型、不推理、不写缓存、不返回任何 Key。
            try:
                import w56_degrade_policy as _w56_pol_mod
                _w56_qs = urllib.parse.parse_qs(parsed.query)
                _w56_manual = (_w56_qs.get('manual') or ['0'])[0] in ('1', 'true', 'yes')
                _w56_node = ((_w56_qs.get('node') or [''])[0] or '').strip() or None
                _w56_lv = ((_w56_qs.get('level') or [''])[0] or '').strip().upper() or None
                _w56_item = {}
                _w56_key = (_w56_qs.get('key') or [''])[0].strip()
                if _w56_key:
                    try:
                        _w56_item = find_item(_w56_key) or item_from_bvid(_w56_key) or {}
                    except Exception:
                        _w56_item = {}
                _w56_dec = _w56_pol_mod.decide(_w56_item, node=_w56_node, manual=_w56_manual,
                                               level_override=_w56_lv, force_refresh=_w56_manual)
                send_json(self, 200, dict(_w56_dec, ok=bool(_w56_dec.get('ok', True))))
            except Exception as e:
                log('degrade policy err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'degrade_policy_error: ' + str(e)[:120],
                                      'cache_ver': 'w56-lyr-1'})
            return
        if path == '/api/hw/workflow':
            try:
                import hw_policy as _hwp
                send_json(self, 200, _hwp.workflow_summary())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path.startswith('/api/lyrics_tr/'):
            _tk = urllib.parse.unquote(path[len('/api/lyrics_tr/'):]).strip('/')
            _tit = find_item(_tk) or item_from_bvid(_tk)
            if not _tit:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import lyrics as _lyrm
                _tqs = urllib.parse.parse_qs(parsed.query)
                _tlang = (_tqs.get('lang') or ['zh'])[0]
                _tforce = (_tqs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
                send_json(self, 200, _lyrm.get_lyric_translation(_tit, lang=_tlang, force=_tforce))
            except Exception as e:
                log('lyrics_tr err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': True, 'trans': [], 'src': '', 'note': str(e)[:100]})
            return
        if path == '/api/pages':
            qs = urllib.parse.parse_qs(parsed.query)
            bvid = (qs.get('bvid') or [''])[0].strip()
            if not bvid or not BV_RE.match(bvid):
                send_json(self, 400, {'ok': False, 'error': '缺少有效 bvid'})
                return
            try:
                pages = get_pages(bvid)
                send_json(self, 200, {'ok': True, 'bvid': bvid, 'pages': pages})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/rtc/signal':
            data = json.dumps(_manifest_json(), ensure_ascii=False).encode('utf-8')
            self._send_bytes(200, 'application/manifest+json; charset=utf-8', data,
                             {'Cache-Control': 'public, max-age=3600'})
            return
        if path == '/api/rtc/signal':
            qs = urllib.parse.parse_qs(parsed.query)
            role = 'wall' if (qs.get('role') or [''])[0] == 'wall' else 'main'
            now = time.time()
            with _RTC_BOX_LOCK:
                for k in ('wall', 'main'):
                    _RTC_BOX[k] = [x for x in _RTC_BOX[k] if now - x[0] < 20]
                mine = _RTC_BOX[role]
                msgs = [m for _t, m in mine]
                _RTC_BOX[role] = []
            send_json(self, 200, {'ok': True, 'msgs': msgs})
            return
        if path == '/icon.svg':
            self._send_bytes(200, 'image/svg+xml; charset=utf-8', ICON_SVG.encode('utf-8'),
                             {'Cache-Control': 'public, max-age=86400'})
            return
        if path == '/api/share':
            send_json(self, 200, share_info())
            return
        if path == '/api/_ping1':
            import karaoke as _kk, threading as _th, time as _tm
            ff = _kk.find_ffmpeg()
            t0 = _tm.time()
            try:
                pr = subprocess.run([ff, '-version'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
                send_json(self, 200, {'rc': pr.returncode, 'n': (pr.stdout or b'')[:12].decode('utf-8','replace'), 'ms': int((_tm.time()-t0)*1000), 'threads': _th.active_count(), 't': _tm.strftime('%H:%M:%S')})
            except Exception as e:
                send_json(self, 200, {'exc': str(e)[:120], 't': _tm.strftime('%H:%M:%S')})
            return
        if path == '/api/_dbgproc':
            try:
                import karaoke as _kk
                out = {'cwd': os.getcwd(), 'exe': sys.executable, 'ppid': os.getppid()}
                ff = _kk.find_ffmpeg()
                out['ff'] = ff
                qs = urllib.parse.parse_qs(parsed.query)
                if qs.get('do') == ['sf']:
                    # 尝试用 ShellExecute（os.startfile）经由资源管理器起子进程：绕开本进程 CreateProcess 受限的问题
                    try:
                        bat = os.path.join(paths.dir('karaoke'), '_sf_test.bat')
                        outp = os.path.join(paths.dir('karaoke'), '_sf_test.txt')
                        try:
                            os.remove(outp)
                        except Exception:
                            pass
                        with open(bat, 'w', encoding='gbk') as f:
                            f.write('@echo off\r\nfltmc >nul 2>&1\r\ncmd /c echo sf-ok > "' + outp + '"\r\n')
                        try:
                            os.startfile(bat)
                            out['sf'] = 'started'
                        except Exception as e:
                            out['sf'] = 'exc:' + repr(e)[:100]
                        _t0 = time.time()
                        while time.time() - _t0 < 3:
                            if os.path.exists(outp):
                                break
                            time.sleep(0.2)
                        out['sf_file'] = os.path.exists(outp)
                    except Exception as e:
                        out['sf_exc'] = repr(e)[:120]
                    send_json(self, 200, out)
                    return
                if qs.get('do') == ['nw']:
                    # 只用 CREATE_NO_WINDOW 起子进程（不申请控制台），验证“无窗口方式不会把进程环境搞坏”
                    r = []
                    for _i in range(3):
                        try:
                            pp = subprocess.run(['cmd', '/c', 'echo', 'hi'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                                stderr=subprocess.PIPE, timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                            r.append(pp.returncode)
                        except Exception as e:
                            r.append('exc:' + repr(e)[:60])
                    out['nw'] = r
                    send_json(self, 200, out)
                    return
                if qs.get('do') == ['strip']:
                    it = find_item(qs.get('key', [''])[0])
                    out['item'] = bool(it)
                    out['strip'] = _kk.strip_vocals(it)
                    send_json(self, 200, out)
                    return
                if qs.get('do') == ['fetch']:
                    it = find_item(qs.get('key', [''])[0])
                    ent = fetch_playurl(it)
                    out['urls'] = len(ent.get('urls') or [])
                    p2 = subprocess.run([ff, '-version'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, timeout=15)
                    out['ffver_after_fetch'] = {'rc': p2.returncode, 'out': (p2.stdout or b'')[:40].decode('utf-8', 'replace')}
                    send_json(self, 200, out)
                    return
                for name, cmd in (('ffver', [ff, '-version']), ('cmd', ['cmd', '/c', 'echo hi']), ('where', ['where', 'ffmpeg'])):
                    try:
                        p = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                           stderr=subprocess.PIPE, timeout=15)
                        out[name] = {'rc': p.returncode, 'out': (p.stdout or b'')[:80].decode('utf-8', 'replace'),
                                     'err': (p.stderr or b'')[:120].decode('utf-8', 'replace')}
                    except Exception as e:
                        out[name] = {'exc': str(e)[:160]}
                try:
                    pp = subprocess.Popen([ff, '-version'], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    o, e2 = pp.communicate(timeout=15)
                    out['popen'] = {'rc': pp.returncode, 'out': (o or b'')[:40].decode('utf-8', 'replace')}
                except Exception as e:
                    out['popen'] = {'exc': repr(e)}
                import ctypes, ctypes.wintypes as wt
                out['ctypes_probe'] = {}
                try:
                    out['ctypes_probe']['os_system'] = os.system('"' + ff + '" -version > nul 2>&1')
                except Exception as e:
                    out['ctypes_probe']['os_system_exc'] = repr(e)
                try:
                    ctypes.windll.kernel32.SetLastError(0)
                    h = ctypes.windll.kernel32.OpenProcess(0x1000, False, os.getpid())
                    out['ctypes_probe']['open_self'] = bool(h)
                except Exception as e:
                    out['ctypes_probe']['exc2'] = repr(e)
                send_json(self, 200, out)
            except Exception as e:
                send_json(self, 500, {'error': str(e)})
            return
        if path == '/api/s2t':
            try:
                with open(paths.resource_path('s2t.json'), 'rb') as f:
                    data = f.read()
                self._send_bytes(200, 'application/json; charset=utf-8', data,
                                 {'Cache-Control': 'public, max-age=86400'})
            except Exception as e:
                send_json(self, 404, {'error': str(e)})
            return
        if path == '/api/library':
            # 播放器每次打开/切回前台都会拉这个接口：顺带检查今日推荐是否跨天/漏跑，陈旧则后台补齐（不阻塞本次响应）
            try:
                import rec as recmod
                recmod.ensure_today_async('library')
            except Exception:
                pass
            send_json(self, 200, self._library_payload())
            return
        if path == '/api/profiles':
            try:
                import profiles as pfmod
                send_json(self, 200, {'ok': True, 'active_mid': STATE.get('mid') or 0,
                                      'profiles': pfmod.list_profiles(), 'sync': dict(pfmod.SYNC_STATE)})
            except Exception as e:
                send_json(self, 500, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/desktop_live/frame':
            try:
                import wallpaper_live as wl
                send_json(self, 200, {'ok': True, 'ts': wl.FRAME.get('ts', 0), 'data': wl.FRAME.get('data') or {}})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'data': {}, 'error': str(e)[:80]})
            return
        if path == '/api/desktop_live/status':
            try:
                import wallpaper_live as wl
                send_json(self, 200, wl.status())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'active': False, 'error': str(e)[:100]})
            return
        if path == '/wallpaper_live.html':
            try:
                with open(paths.resource_path('wallpaper_live.html'), 'rb') as f:
                    _data = f.read()
                self.send_response(200)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Content-Length', str(len(_data)))
                self.end_headers()
                self.wfile.write(_data)
            except Exception as e:
                send_json(self, 404, {'ok': False, 'error': str(e)[:80]})
            return
        if path == '/api/playlog':
            try:
                import playlog as plog
                qs = urllib.parse.parse_qs(parsed.query or '')
                lim = int((qs.get('limit') or [99])[0] or 99)
                yr_s = (qs.get('year') or [''])[0]
                yr = int(yr_s) if str(yr_s).isdigit() else None
                send_json(self, 200, plog.get_summary(limit=lim, year=yr))
            except Exception as e:
                log('playlog summary failed:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/playlog/export':
            try:
                import playlog as plog
                qs = urllib.parse.parse_qs(parsed.query or '')
                yr_s = (qs.get('year') or [''])[0]
                yr = int(yr_s) if str(yr_s).isdigit() else None
                send_json(self, 200, {'ok': True, 'events': plog.export_year(yr)})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/system_idle':
            try:
                # 复用 moni_log.system_idle_ms（后台字幕限流闸门与接口共用同一套 GetLastInputInfo 探测）
                import moni_log as _ml_idle
                idle_ms = int(_ml_idle.system_idle_ms(force=True))
                if idle_ms >= 0:
                    send_json(self, 200, {'ok': True, 'idle_ms': idle_ms})
                else:
                    send_json(self, 200, {'ok': True, 'idle_ms': -1})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'idle_ms': -1, 'error': str(e)[:60]})
            return
        if path == '/api/desktop_wallpaper':
            try:
                wp = ''
                try:
                    import winreg
                    k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r'Control Panel\Desktop')
                    wp, _ = winreg.QueryValueEx(k, 'WallPaper')
                    winreg.CloseKey(k)
                except Exception:
                    wp = ''
                cands = [wp] if wp and os.path.isfile(wp) else []
                cands.append(os.path.expandvars(r'%APPDATA%\Microsoft\Windows\Themes\TranscodedWallpaper'))
                src = next((p for p in cands if p and os.path.isfile(p)), '')
                if not src:
                    send_json(self, 404, {'ok': False, 'error': '未找到当前系统桌面壁纸文件'})
                    return
                with open(src, 'rb') as f:
                    raw = f.read()
                if raw[:8] == b'\x89PNG\r\n\x1a\n':
                    mime = 'image/png'
                elif raw[:4] == b'RIFF' and raw[8:12] == b'WEBP':
                    mime = 'image/webp'
                elif raw[:2] == b'BM':
                    mime = 'image/bmp'
                else:
                    mime = 'image/jpeg'
                self.send_response(200)
                self.send_header('Content-Type', mime)
                self.send_header('Content-Length', str(len(raw)))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                self.wfile.write(raw)
            except Exception as e:
                send_json(self, 500, {'ok': False, 'error': str(e)[:80]})
            return
        if path == '/api/taste/seeds':
            try:
                import profiles as pfmod
                sig = pfmod.music_seed_signals(STATE.get('mid'))
                try:
                    if STATE.get('authed') and STATE.get('mid') and not sig.get('has_history_file'):
                        pfmod.maybe_auto_sync_background(STATE.get('mid'))
                        sig['syncing'] = True
                except Exception:
                    pass
                sig['ok'] = True
                send_json(self, 200, sig)
            except Exception as e:
                send_json(self, 200, {'ok': True, 'history': [], 'watchlater': [], 'coins': [], 'error': str(e)[:80]})
            return
        if path == '/api/multi_p/state':
            # 多P播放策略与「各视频已播过哪些 P」持久化记录
            try:
                send_json(self, 200, _mp_state_payload())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/local_playlists':
            send_json(self, 200, {'ok': True, 'lists': load_local_playlists()})
            return
        if path == '/api/progress':
            with LOCK:
                send_json(self, 200, {'progress': dict(STATE['progress']), 'importing': IMPORTING})
            return
        if path == '/api/login/qr/poll':
            qs = urllib.parse.parse_qs(parsed.query)
            key = (qs.get('key') or [''])[0]
            try:
                send_json(self, 200, qr_login_poll(key))
            except Exception as e:
                log('qr poll error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': True, 'status': 'retry', 'message': '状态同步重试中…'})
            return
        if path == '/api/login/browser/status':
            send_json(self, 200, browser_login_status())
            return
        if path == '/api/ne/login/status':
            import rec as recmod
            send_json(self, 200, recmod.ne_status())
            return
        if path.startswith('/api/cloud_asr/'):
            key = path[len('/api/cloud_asr/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import cloud_asr as cmod
                kk = item.get('key') or key
                qs = urllib.parse.parse_qs(parsed.query)
                want_res = (qs.get('result') or ['0'])[0] in ('1', 'true', 'yes')
                st = cmod.status(kk)
                if want_res and st.get('state') == 'done':
                    import lyrics as lyrmod
                    st['lyric'] = lyrmod.get_lyrics(item, src='bcut')
                send_json(self, 200, st)
            except Exception as e:
                log('cloud_asr get error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'state': 'error', 'error': '云字幕服务出错：' + str(e)[:120]})
            return
        if path.startswith('/api/asr/'):
            key = path[len('/api/asr/'):].strip('/')
            if key == 'info':
                import asr as asrmod
                send_json(self, 200, asrmod.info())
                return
            if key == 'setup/status':
                import asr_setup
                send_json(self, 200, asr_setup.status())
                return
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import asr as asrmod
                qs = urllib.parse.parse_qs(parsed.query)
                force = (qs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
                prefetch = (qs.get('prefetch') or ['0'])[0] in ('1', 'true', 'yes')
                if force:
                    st = asrmod.start(item.get('key') or key, force=True)
                    send_json(self, 200, st)
                else:
                    kk = item.get('key') or key
                    st = asrmod.status(kk)
                    if prefetch:
                        # 后台预取：空闲/排队/低级预取中都能提交（同曲去重，不会打扰正在识别的其它曲目）
                        if st.get('status') == 'idle' or st.get('state') == 'queued' or st.get('status') == 'error':
                            st = asrmod.start(kk, prefetch=True)
                    else:
                        # 当前播放/轮询：空闲或只是排队中（低优先级可升级）时提交
                        if st.get('status') == 'idle' or st.get('state') == 'queued':
                            st = asrmod.start(kk, prefetch=False)
                    send_json(self, 200, st)
            except Exception as e:
                log('asr error:', traceback.format_exc()[-400:])
                send_json(self, 200, {'ok': False, 'status': 'error', 'error': '本机识别服务出错：' + str(e)[:120]})
            return
        if path.startswith('/api/comments/'):
            rest = path[len('/api/comments/'):].strip('/')
            parts = [x for x in rest.split('/') if x]
            key = parts[0] if parts else ''
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            try:
                import comments as cmmod
                if len(parts) >= 2 and parts[1] == 'replies':
                    root = (qs.get('root') or [''])[0]
                    try:
                        pn = int((qs.get('pn') or ['1'])[0]); ps = int((qs.get('ps') or ['10'])[0])
                    except Exception:
                        pn, ps = 1, 10
                    res = cmmod.list_replies(item, root, pn=pn, ps=ps)
                else:
                    sort = (qs.get('sort') or ['hot'])[0]
                    try:
                        pn = int((qs.get('pn') or ['1'])[0])
                    except Exception:
                        pn = 1
                    res = cmmod.list_comments(item, sort=sort, pn=pn)
            except Exception as e:
                log('comments error:', traceback.format_exc()[-500:])
                res = {'ok': False, 'error': '评论区服务出错：' + str(e)[:120]}
            send_json(self, 200, res)
            return
        if path.startswith('/api/danmaku/'):
            key = path[len('/api/danmaku/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            force = (qs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
            try:
                import danmaku as dmmod
                res = dmmod.list_danmaku(item, force=force)
            except Exception as e:
                log('danmaku error:', traceback.format_exc()[-400:])
                res = {'ok': False, 'error': '弹幕服务出错：' + str(e)[:100]}
            send_json(self, 200, res)
            return
        if path.startswith('/api/fav/folders'):
            q = urllib.parse.urlparse(self.path).query
            qs = urllib.parse.parse_qs(q)
            key = (qs.get('key') or [''])[0]
            item = find_item(key) or item_from_bvid(key) or ({'bvid': key} if key.startswith('BV') else None)
            try:
                import interact
                send_json(self, 200, interact.list_folders(item))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '获取收藏夹失败：' + str(e)[:120]})
            return
        if path.startswith('/api/stat/'):
            key = path[len('/api/stat/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import interact
                send_json(self, 200, interact.get_stat(item))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '拉取互动数据失败：' + str(e)[:120]})
            return
        if path in ('/api/search/online', '/api/search/videos', '/api/search/up_videos'):
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            try:
                import search_online
                if path == '/api/search/online':
                    q = (qs.get('q') or [''])[0]
                    page = (qs.get('page') or ['1'])[0]
                    res = search_online.search_all(q, page)
                elif path == '/api/search/videos':
                    kw = (qs.get('q') or qs.get('keyword') or [''])[0]
                    pages = (qs.get('pages') or ['2'])[0]
                    _lg = str((qs.get('listen_gate') or qs.get('auto') or ['0'])[0]).lower() in ('1', 'true', 'yes', 'on')
                    res = search_online.keyword_playlist_videos(kw, pages, listen_gate=_lg)
                else:
                    mid = (qs.get('mid') or [''])[0]
                    pages = (qs.get('pages') or ['1'])[0]
                    uname = (qs.get('uname') or [''])[0]
                    res = search_online.up_videos(mid, pages, uname)
                send_json(self, 200, res)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '在线搜索出错：' + str(e)[:120]})
            return
        if path == '/api/dlpack/status':
            qs = urllib.parse.parse_qs(parsed.query)
            jid = (qs.get('id') or [''])[0]
            try:
                import dl_pack
                send_json(self, 200, dl_pack.get_status(jid))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '下载任务查询失败：' + str(e)[:100]})
            return
        if path == '/api/resolve_link':
            qs = urllib.parse.parse_qs(parsed.query)
            raw = (qs.get('url') or [''])[0]
            try:
                send_json(self, 200, resolve_link_target(raw))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '链接解析异常：' + str(e)[:100]})
            return
        if path == '/api/dlpack/list':
            try:
                import dl_pack
                send_json(self, 200, dl_pack.list_jobs())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/song_id/status':
            try:
                import song_id as smod
                qs = urllib.parse.parse_qs(parsed.query)
                keys = [k for k in (qs.get('keys') or [''])[0].split(',') if k][:60]
                send_json(self, 200, smod.overview(keys))
            except Exception as e:
                log('song_id status error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/song_id/'):
            key = path[len('/api/song_id/'):].strip('/')
            try:
                import song_id as smod
                st = smod.status(key)
                qs = urllib.parse.parse_qs(parsed.query)
                if (qs.get('lyric') or [''])[0] in ('1', 'true'):
                    d = smod._read_json(os.path.join(paths.dir('lyrics'), re.sub(r'[^0-9A-Za-z_\-]', '_', key) + '.songid_lyric.json'))
                    st['lyric_res'] = (d or {}).get('lyric')
                send_json(self, 200, st)
            except Exception as e:
                log('song_id get error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'state': 'error', 'error': str(e)[:120]})
            return
        if path.startswith('/api/compilation/'):
            key = path[len('/api/compilation/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import compilation as cmod
                qs = urllib.parse.parse_qs(parsed.query)
                if (qs.get('preview') or ['0'])[0] in ('1', 'true'):
                    res = cmod.preview(item, (qs.get('text') or [''])[0],
                                       gmv=(qs.get('gmv') or ['0'])[0] in ('1', 'true'))
                else:
                    res = cmod.status(key, include_lyric=True)
            except Exception as e:
                log('compilation get error:', traceback.format_exc()[-400:])
                res = {'ok': False, 'error': str(e)[:120]}
            send_json(self, 200, res)
            return
        if path == '/api/lyric/task/status':
            try:
                import lyric_task_manager as _tm_st
                qs_st = urllib.parse.parse_qs(parsed.query)
                k_st = (qs_st.get('key') or [''])[0].strip()
                out_st = _tm_st.task_status(k_st or None)
                out_st['ok'] = True
                if k_st:
                    with _LYRIC_REFRESH_LOCK:
                        out_st['refresh_job'] = dict(_LYRIC_REFRESH_JOBS.get(k_st) or {})
                send_json(self, 200, out_st)
            except Exception as e:
                log('lyric task status err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/lyrics/'):
            key = path[len('/api/lyrics/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            src = (qs.get('src') or ['auto'])[0]
            q = (qs.get('q') or [''])[0]
            force = (qs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
            do_align = (qs.get('align') or ['0'])[0] in ('1', 'true', 'yes')
            do_linewise = (qs.get('linewise') or ['0'])[0] in ('1', 'true', 'yes')
            cands_pid = (qs.get('cands') or [''])[0]
            cand_id = (qs.get('cand') or [''])[0]
            pipe_v = (qs.get('pipe') or ['0'])[0] in ('1', 'true', 'yes')
            interrupt_v = (qs.get('interrupt') or ['0'])[0] in ('1', 'true', 'yes')
            probe_v = (qs.get('probe') or ['0'])[0] in ('1', 'true', 'yes')
            allow_asr_v = (qs.get('allow_local_asr') or [''])[0]
            _bgm_qs = (qs.get('bgm_rhythm') or [''])[0]
            bgm_rhythm_v = (_bgm_qs.lower() in ('1', 'true', 'yes')) if _bgm_qs else None
            _bgm_cand_id_v = str((qs.get('cand_id') or [''])[0] or '').strip()
            _bgm_r_opts = ({'cand_id': _bgm_cand_id_v} if (_bgm_cand_id_v and bgm_rhythm_v) else None)
            # 切歌/显式打断：先取消非当前 key 的所有后台残留任务并释放逻辑占用（保护用户手动锁定缓存）
            if interrupt_v or pipe_v:
                try:
                    import lyric_task_manager as _tm_i
                    _tm_i.switch_song(key, reason=('lyrics_force_switch' if force else 'lyrics_switch'))
                except Exception:
                    pass
            if pipe_v and (src or 'auto') in ('', 'auto') and not q and not cand_id and not cands_pid and not do_align and not do_linewise:
                try:
                    import lyric_task_manager as _tm_p
                    import lyric_orchestrator as _orch_p
                    _al_p = (allow_asr_v in ('1', 'true', 'yes')) if allow_asr_v else False
                    _ctx_p = _tm_p.begin(key, kind='lyrics_pipe', force_refresh=force, meta={'allow_local_asr': _al_p})
                    try:
                        with _ctx_p.use():
                            res = _orch_p.get_unified_lyrics(
                                item, force_refresh=force, task_ctx=_ctx_p, allow_local_asr=_al_p,
                                async_asr=False, bgm_rhythm=bgm_rhythm_v, bgm_rhythm_opts=_bgm_r_opts,
                                budget_sec=70.0, write_cache=True)
                    finally:
                        _tm_p.finish_task(_ctx_p)
                    send_json(self, 200, res)
                except Exception as e:
                    log('lyrics pipe err:', traceback.format_exc()[-300:])
                    send_json(self, 200, {'ok': False, 'key': key, 'error': '统一歌词管线异常：%s' % str(e)[:100]})
                return
            t_lyr0 = time.time()
            cache_before_lyr = False
            try:
                import lyrics as lyrmod
                if probe_v:
                    # W79-LyrTool：歌词源只读探测直通出口，跳过手动音频对轴/写缓存/后处理，杜绝探测覆盖当前歌词
                    send_json(self, 200, lyrmod.get_lyrics(item, src=src, q=q, probe=True))
                    return
                cache_before_lyr = bool(os.path.isfile(lyrmod._cache_path(key)))
                if cands_pid:
                    res = lyrmod.get_candidates(item, cands_pid, q=q)
                elif cand_id:
                    # W53：手动选候选版本 = 手动点击生成：返回新歌词但不覆盖固化缓存
                    try:
                        res = _w53_manual_override_call(key, lyrmod.get_lyric_by_candidate, item, src, cand_id, q=q)
                    except TypeError:
                        res = _w53_manual_override_call(key, lyrmod.get_lyric_by_candidate, item, src, cand_id)
                elif do_linewise or do_align:
                    lang_v = (qs.get('lang') or [''])[0].strip()
                    rebuild_v = (qs.get('rebuild') or ['0'])[0] in ('1', 'true', 'yes')
                    # W53：手动点「对轴/逐句打轴」= 手动生成：返回新时间轴但不覆盖固化缓存
                    if do_linewise:
                        try:
                            res = _w53_manual_override_call(key, lyrmod.linewise_align_current, item, q=q, lang=lang_v or None, rebuild=rebuild_v)
                        except TypeError:
                            res = _w53_manual_override_call(key, lyrmod.linewise_align_current, item, q=q)
                    else:
                        try:
                            res = _w53_manual_override_call(key, lyrmod.align_current_lyric, item, src=src, q=q, lang=lang_v or None, rebuild=rebuild_v)
                        except TypeError:
                            res = _w53_manual_override_call(key, lyrmod.align_current_lyric, item, src=src, q=q)
                elif (src or 'auto') in ('', 'auto') and not q:
                    # W24 唯一主流程：普通自动获取、长混剪、多歌混剪、纯音乐保护全部走 lyric_orchestrator.get_unified_lyrics，
                    # 分支互斥、单 key 单任务、缓存优先；不再先跑 smart_lyric 再回退 run_auto_pipeline 造成双跑。
                    # W53：force=1（用户手动点「重新匹配」）→ manual_override=True：绕过固化锁生成新歌词但不覆盖固化缓存；
                    # 非 force 的自动请求保持 P0 固化保护原样。
                    import lyric_orchestrator as _orch_u
                    _al_auto = (allow_asr_v in ('1', 'true', 'yes')) if allow_asr_v else False
                    _al_bg = False
                    if not allow_asr_v:
                        try:
                            import play_modes as _pm_ua
                            _al_bg = bool(_pm_ua.bg_subtitle_auto_enabled())
                        except Exception:
                            _al_bg = False
                    res = _orch_u.get_unified_lyrics(
                        item, force_refresh=force, allow_local_asr=bool(_al_auto or _al_bg),
                        async_asr=True, bgm_rhythm=bgm_rhythm_v, bgm_rhythm_opts=_bgm_r_opts,
                        budget_sec=40.0, write_cache=True, manual_override=bool(force))
                else:
                    # W53：显式指定源/手动搜索词 = 手动点击生成/选源：返回新歌词但不覆盖固化缓存
                    res = lyrmod.get_lyrics(item, src=src, q=q, force=force, manual_override=True)
            except Exception as e:
                log('lyrics error:', traceback.format_exc()[-400:])
                res = {'ok': False, 'error': '歌词服务出错：' + str(e)[:100]}
            # 手动自动对轴/逐句打轴的判断结果落档案（人工点击不受自动去重限制，但结果可追溯/复用）
            if (do_align or do_linewise) and isinstance(res, dict):
                try:
                    import lyric_archive as _arc_ag
                    _arc_ag.record_result(key, _arc_ag.OP_LYRIC_ALIGN, res, item=item, source='manual', manual=True)
                except Exception:
                    pass
            try:
                import moni_log as _ml
                lines_n = len((res or {}).get('lines') or []) if isinstance(res, dict) else 0
                src_out = (res or {}).get('source') or src if isinstance(res, dict) else src
                cp_lyr = os.path.abspath(os.path.join(
                    (lyrmod.LYRIC_DIR if 'lyrmod' in locals() else os.path.join(BASE, 'lyrics')),
                    ''.join(ch if (ch.isalnum() or ch in '_-') else '_' for ch in key) + '.json'))
                cache_hit = bool(cache_before_lyr and not force and not do_align and not do_linewise and not cand_id and not cands_pid)
                mode_lbl = '手动选词' if cand_id else ('候选列表' if cands_pid else ('逐句打轴' if do_linewise else ('自动对轴' if do_align else '获取歌词')))
                from_cache_flag = bool((res or {}).get('cached')) or cache_hit
                detail_l = 'key=%s；%s；来源=%s；行数=%d；耗时=%.0fms；%s' % (
                    key, mode_lbl, src_out, lines_n, (time.time() - t_lyr0) * 1000.0,
                    ('命中本地缓存' if from_cache_flag else '实时匹配/生成'))
                if isinstance(res, dict) and res.get('error'):
                    detail_l += '；备注=' + str(res.get('error'))[:80]
                fps_l = [cp_lyr] if (lines_n and os.path.isfile(cp_lyr)) else []
                _ml.log_event('lyric', '歌词接口 · ' + mode_lbl, detail=detail_l,
                              duration_ms=(time.time() - t_lyr0) * 1000.0, files=fps_l,
                              status=('ok' if (lines_n or (isinstance(res, dict) and res.get('ok'))) else 'error'))
            except Exception:
                pass
            # 按当前实际分P的时长校准歌词时长字段与覆盖度，杜绝拿全P总时长误判时间轴
            try:
                if isinstance(res, dict) and res.get('ok') and isinstance(item, dict):
                    import lyric_covfix as _lcf_ap
                    _pdd_ap = _lcf_ap.page_duration_of(item)
                    pdur = float(_pdd_ap if _pdd_ap is not None else (item.get('page_duration') or item.get('duration') or 0))
                    if pdur > 5:
                        old_dur = float(res.get('duration') or 0)
                        res['part'] = item.get('part') or res.get('part')
                        res['part_duration'] = round(pdur, 1)
                        if old_dur > pdur + 12:
                            res['duration'] = round(pdur, 1)
                        if res.get('lines') and res.get('has_time'):
                            last_t = float(res.get('last_time') or max(float(x[0]) for x in res['lines'] if x and x[0] is not None) or 0)
                            _covv = _lcf_ap.coverage_verdict(
                                res.get('lines'), pdur, item=item, source=str(res.get('source') or ''),
                                subset_extracted=bool(res.get('subset_extracted')),
                                manual=bool(res.get('manual_aligned') or res.get('confirmed_by_user')),
                                instrumental=bool(res.get('instrumental') or res.get('bgm_rhythm')),
                                title=str(item.get('title') or res.get('title') or ''))
                            if _covv.get('suspect') and not res.get('coverage_partial'):
                                res['timeline_suspect'] = True
                                res['time_ok'] = False
                                warn = _covv.get('reason') or ('歌词只覆盖到 %.0fs / 本P总长 %.0fs，疑版本或多P时长不符' % (last_t, pdur))
                                if warn not in str(res.get('match_note') or ''):
                                    res['match_note'] = (str(res.get('match_note') or '') + '；' + warn).strip('；')
                            elif res.get('timeline_suspect') and not _covv.get('suspect'):
                                res.pop('timeline_suspect', None)
                    if (res.get('timeline_suspect') and (src or 'auto') in ('', 'auto')
                            and not cand_id and not cands_pid and not do_align and not do_linewise
                            and not res.get('instrumental') and not res.get('bgm_rhythm')
                            and res.get('source') not in ('bilibili', 'bitran', 'bili_cc', 'long_mix', 'mashup', 'bgm_rhythm_lyric')):
                        try:
                            _bres = lyrmod.get_lyrics(item, src='bilibili', force=False)
                            if isinstance(_bres, dict) and _bres.get('ok') and len(_bres.get('lines') or []) >= 6 and _bres.get('has_time'):
                                _bts = [float(x[0]) for x in _bres['lines'] if x and x[0] is not None]
                                _blast = max(_bts) if _bts else 0.0
                                _last_now = float(res.get('last_time') or 0)
                                if _blast > _last_now + 15 or _blast >= pdur * 0.55:
                                    _bres['auto_fallback_from'] = res.get('source')
                                    _bres['duration'] = round(pdur, 1)
                                    _bres['part_duration'] = round(pdur, 1)
                                    _cov_b = _lcf_ap.coverage_verdict(
                                        _bres.get('lines'), pdur, item=item, source='bilibili',
                                        manual=False, instrumental=False, title=str(item.get('title') or ''))
                                    if _cov_b.get('suspect'):
                                        _bres = _lcf_ap.mark_partial(_bres, 'B站原片字幕仍仅覆盖到 %.0fs/本P总长 %.0fs，按部分覆盖安全降级' % (_blast, pdur))
                                    else:
                                        _bres.pop('timeline_suspect', None)
                                        _bres['time_ok'] = True
                                        _bres['coverage'] = 'full'
                                    _bres['match_note'] = ('已自动改用B站原片字幕（原匹配词轴只到%.0fs/总长%.0fs）' % (_last_now, pdur))
                                    res = _bres
                                    # 成功替换后回写正式缓存并失效旧 smart_verified 标记，避免下次仍命中低覆盖短版
                                    try:
                                        _wb = dict(_bres, cached=False, key=key)
                                        _wb.pop('smart_verified', None)
                                        _wb.pop('verified_audio', None)
                                        _wb['lyric_ver'] = getattr(lyrmod, 'LYRIC_CACHE_VER', _wb.get('lyric_ver'))
                                        if _lcf_ap.is_partial(_wb):
                                            _lcf_ap.write_partial(lyrmod, key, _wb)
                                        else:
                                            lyrmod._write_cache(key, _wb)
                                    except Exception:
                                        pass
                        except Exception:
                            pass
            except Exception:
                pass
            # W54：长混剪/混剪拼接歌词「默认就是坏的、点一下才变好」修复。
            # 长混剪(long_mix)/混剪(mashup) 结果常有多段缺失（实测 BV1Mc57z2ELR：前 429s 无词、中途一段跳成英文、
            # timeline_suspect=True），但上面那套「可疑→自动改用 B 站原片字幕」的兜底把 long_mix/mashup 排除在外，
            # 前端 syncSuspectTip 同样排除它们，于是默认一直显示缺段的拼接版，用户点「重新匹配 / 选 B 站字幕」才变好。
            # 这里对长混剪做保守仲裁：仅当拼接版有明显空洞（首句过晚 / 超过 120s 空洞 / 尾部缺 60s 以上），
            # 且 B 站原片字幕「开头更早 + 结尾不更短 + 最大空洞更小」时才自动改用原片字幕并回写正式缓存；
            # 同一 key 失败后 10 分钟内不重复尝试，避免拖慢正常请求。
            try:
                if (isinstance(res, dict) and res.get('ok') and isinstance(res.get('lines'), list) and len(res.get('lines') or []) >= 4
                        and (src or 'auto') in ('', 'auto') and not cand_id and not cands_pid
                        and not do_align and not do_linewise
                        and not res.get('instrumental') and not res.get('bgm_rhythm')
                        and str(res.get('source') or '') in ('long_mix', 'mashup')
                        and not res.get('confirmed_by_user') and not res.get('manual_aligned')):
                    _w54_ts = sorted(float(x[0]) for x in res['lines'] if x and x[0] is not None)
                    if _w54_ts:
                        _w54_first, _w54_last = _w54_ts[0], _w54_ts[-1]
                        _w54_gap = max([_w54_ts[_i] - _w54_ts[_i - 1] for _i in range(1, len(_w54_ts))] or [0.0])
                        _w54_holey = ((_w54_first > max(60.0, pdur * 0.08)) or (_w54_gap > 120.0) or (_w54_last < pdur - 60.0))
                        _W54_LM_FB = globals().setdefault('_W54_LM_FB', {})
                        _w54_key = str(key or '')
                        _w54_now = time.time()
                        if _w54_holey and (_w54_now - float(_W54_LM_FB.get(_w54_key, 0.0))) > 600.0:
                            _W54_LM_FB[_w54_key] = _w54_now
                            _w54_b = lyrmod.get_lyrics(item, src='bilibili', force=False)
                            if isinstance(_w54_b, dict) and _w54_b.get('ok') and _w54_b.get('has_time') and len(_w54_b.get('lines') or []) >= 8:
                                _w54_bts = sorted(float(x[0]) for x in _w54_b['lines'] if x and x[0] is not None)
                                if _w54_bts:
                                    _w54_bfirst, _w54_blast = _w54_bts[0], _w54_bts[-1]
                                    _w54_bgap = max([_w54_bts[_i] - _w54_bts[_i - 1] for _i in range(1, len(_w54_bts))] or [0.0])
                                    _w54_tol = max(20.0, pdur * 0.03)
                                    if ((_w54_bfirst <= max(45.0, _w54_first - 30.0))
                                            and (_w54_blast >= _w54_last - _w54_tol)
                                            and (_w54_bgap < max(120.0, _w54_gap))):
                                        _w54_b = dict(_w54_b)
                                        _w54_b['auto_fallback_from'] = res.get('source')
                                        _w54_b['duration'] = round(pdur, 1)
                                        _w54_b['part_duration'] = round(pdur, 1)
                                        _w54_b['match_note'] = ('已自动改用B站原片字幕（%s 拼接版从 %.0fs 才出词/存在 %.0fs 空洞）'
                                                                % (str(res.get('source') or ''), _w54_first, _w54_gap))
                                        _w54_b['key'] = _w54_key
                                        _w54_b['lyric_ver'] = getattr(lyrmod, 'LYRIC_CACHE_VER', _w54_b.get('lyric_ver'))
                                        res = _w54_b
                                        _W54_LM_FB.pop(_w54_key, None)
                                        try:
                                            _w54_wb = dict(_w54_b, cached=False, key=_w54_key)
                                            _w54_wb.pop('smart_verified', None)
                                            _w54_wb.pop('verified_audio', None)
                                            lyrmod._write_cache(_w54_key, _w54_wb)
                                        except Exception:
                                            pass
            except Exception:
                pass
            try:
                if isinstance(res, dict) and (src or 'auto') in ('', 'auto') and not cand_id and not do_align and not do_linewise:
                    import re as _re_rw
                    _it_title = str((item or {}).get('title') or '')
                    if _re_rw.search(r'填词|改词|翻填', _it_title) and (res.get('source') == 'smart_mix' or '混合拼接' in str(res.get('match_note') or '')):
                        _b2 = lyrmod.get_lyrics(item, src='bilibili', force=False)
                        if isinstance(_b2, dict) and _b2.get('ok') and len(_b2.get('lines') or []) >= 6:
                            _b2['match_note'] = '填词改词版自动换用B站字幕（原曲词库拼接不适用）'
                            res = _b2
                        else:
                            res['timeline_suspect'] = True
                            res['time_ok'] = False
                            res['match_note'] = '填词改词二创与原曲词不同，当前词轴不可信 · 可在「歌词源」选正确文本后点「按词重打轴」'
            except Exception:
                pass
            # W-COV 终态：自动流程仍判可疑/覆盖不足时，不把「可疑」直接丢给前端；转 coverage=partial 安全降级并只写隔离缓存
            try:
                if (isinstance(res, dict) and res.get('timeline_suspect') and res.get('lines')
                        and (src or 'auto') in ('', 'auto') and not cand_id and not cands_pid
                        and not do_align and not do_linewise and not res.get('confirmed_by_user')
                        and not res.get('manual_aligned')):
                    import lyric_covfix as _lcf_dg
                    res = _lcf_dg.mark_partial(res, '自动匹配歌词覆盖本曲时长不足/版本待复核，已安全降级为部分覆盖（可在歌词源手动重匹配）')
                    try:
                        _lcf_dg.write_partial(lyrmod, key, res)
                    except Exception:
                        pass
            except Exception:
                pass
            res = (lyrmod if 'lyrmod' in locals() else __import__('lyrics'))._sanitize_lyric_result(res, item=item)
            send_json(self, 200, res)
            return
        if path.startswith('/api/karaoke/proaudio/'):
            key = path[len('/api/karaoke/proaudio/'):].strip('/')
            import karaoke as krmod
            krmod.serve_pro_audio(self, key, head_only=(self.command == 'HEAD'))
            return
        if path.startswith('/api/karaoke/aiaudio/'):
            key = path[len('/api/karaoke/aiaudio/'):].strip('/')
            import karaoke as krmod
            krmod.serve_ai_audio(self, key, head_only=(self.command == 'HEAD'))
            return
        if path.startswith('/api/karaoke/audio/'):
            key = path[len('/api/karaoke/audio/'):].strip('/')
            self.close_connection = True
            try:
                import karaoke as krmod
                krmod.serve_audio(self, key, head_only=False)
            except Exception:
                log('karaoke audio error:', traceback.format_exc()[-300:])
                try:
                    self.close_connection = True
                except Exception:
                    pass
            return
        if path.startswith('/api/karaoke/find/'):
            key = path[len('/api/karaoke/find/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            q = (qs.get('q') or [''])[0]
            try:
                import karaoke as krmod
                res = krmod.find_accomp(item, q=q)
            except Exception as e:
                log('karaoke find error:', traceback.format_exc()[-400:])
                res = {'ok': False, 'error': '搜索伴奏出错：' + str(e)[:100]}
            send_json(self, 200, res)
            return
        if path.startswith('/api/qualities/'):
            key = path[len('/api/qualities/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                send_json(self, 200, video_quality_info(item))
            except Exception as e:
                log('qualities error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/video/'):
            key = path[len('/api/video/'):].strip('/')
            qs = urllib.parse.parse_qs(parsed.query)
            qv = (qs.get('qn') or [''])[0]
            qn = int(qv) if qv.isdigit() and int(qv) > 0 else None
            self.close_connection = True
            # 本地已有缓存/已下载视频时直接本地播放，无需联网解析曲目信息
            try:
                import cache_media as _cm
                if _cm.lookup_local_media(key, 'mv', allow_downloads=True):
                    item_l = _find_item_memory_only(key) or {
                        'key': key, 'bvid': key.split('#', 1)[0], 'title': key}
                    stream_video(self, item_l, head_only=False, qn=qn)
                    return
            except Exception:
                pass
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'error': '曲目不存在'})
                return
            stream_video(self, item, head_only=False, qn=qn)
            return
        if path == '/api/server_cfg':
            try:
                send_json(self, 200, server_cfg_payload())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/version':
            send_json(self, 200, {'ok': True, 'version': APP_VERSION,
                                  'port': int(globals().get('_RUN_PORT') or DEFAULT_PORT)})
            return
        if path == '/api/storage_paths':
            try:
                send_json(self, 200, paths.snapshot())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path in ('/api/ui/commands', '/api/ui/state', '/api/ui/result', '/api/ui/commands/log', '/api/ui/ping'):
            # W50 UI 指令桥（只读路由：前端长轮询取指令 / 状态缓存 / 指令结果 / 审计日志）；实现见 ui_bridge_api.py
            try:
                import ui_bridge_api as _uib
                send_json(self, 200, _uib.handle_get(path, parsed.query))
            except Exception as e:
                log('ui_bridge get err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'ui_bridge_error: ' + str(e)[:100]})
            return
        if path in ('/api/mood/ping', '/api/mood/facets', '/api/mood/search', '/api/mood/settings', '/api/mood/style/presets', '/api/mood/playlist', '/api/mood/taste', '/api/mood/playlists'):
            # W52 情绪歌单 / 审美预设 / 深层设置（只读路由；数据只读 library.json / play_history.db / ui_prefs.json）；实现见 mood_playlist_api.py
            try:
                import mood_playlist_api as _mood
                send_json(self, 200, _mood.handle_get(path, parsed.query))
            except Exception as e:
                log('mood_api get err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'mood_api_error: ' + str(e)[:100]})
            return
        if path.startswith('/api/lyric/auto_policy/'):
            try:
                import lyric_auto_api as _lauto
                send_json(self, 200, _lauto.handle_get(path, parsed.query))
            except Exception as e:
                log('lyric auto_policy get err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'auto_policy_api_error: ' + str(e)[:100]})
            return
        if path == '/api/ui_prefs':
            try:
                send_json(self, 200, {'ok': True, 'prefs': portable_pack.load_ui_prefs()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'prefs': {}, 'error': str(e)[:120]})
            return
        if path == '/api/migrate/status':
            try:
                send_json(self, 200, {'ok': True, 'state': portable_pack.get_status()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/sr_bench/video.mp4':
            vp = sr_bench.get_test_video_path()
            if vp and os.path.isfile(vp):
                self._serve_mp4_range(vp, 'video/mp4')
            else:
                self._send_bytes(404, 'text/plain; charset=utf-8', b'video not ready')
            return
        if path == '/api/rtx_video/status':
            try:
                send_json(self, 200, rtx_video.status())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/fg_visibility':
            try:
                vd = vis_watch.get_visibility()
                try:
                    vd['wp_active'] = bool((wallpaper_live.status() or {}).get('active'))
                except Exception:
                    vd['wp_active'] = False
                send_json(self, 200, vd)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'wp_visible': True, 'main_visible': True, 'error': str(e)[:80]})
            return
        if path == '/api/sr_ext_tools':
            try:
                send_json(self, 200, {'ok': True, 'tools': sr_bench.find_sr_tools()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'tools': {}, 'error': str(e)[:100]})
            return
        if path == '/api/sr_bench/status':
            try:
                send_json(self, 200, {'ok': True, 'state': sr_bench.get_status()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/sr_bench/compare.jpg':
            jpg = sr_bench.get_compare_jpg()
            if jpg:
                self._send_bytes(200, 'image/jpeg', jpg)
            else:
                self._send_bytes(404, 'text/plain; charset=utf-8', b'no image yet')
            return
        if path == '/api/hw_info' or path == '/api/perf_cfg':
            try:
                force = 'force=1' in (self.path.split('?', 1)[1] if '?' in self.path else '')
                send_json(self, 200, {'ok': True, 'effective': hw_detect.effective_perf(force_hw=force),
                                     'cfg': paths.get_perf_cfg()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/cache/info':
            try:
                import cache_media as cm
                send_json(self, 200, cm.cache_info())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/cache/clear':
            import cache_media as cm
            qs_c = urllib.parse.parse_qs(parsed.query)
            scope = (qs_c.get('scope') or ['all'])[0]
            send_json(self, 200, cm.cache_clear(scope))
            return
        if path == '/api/media/status':
            try:
                import cache_media as cm
                send_json(self, 200, cm.media_status())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/downloads/'):
            self.close_connection = True
            try:
                import cache_media as cm
                cm.serve_download(self, path[len('/downloads/'):], head_only=False)
            except Exception:
                pass
            return
        if path.startswith('/api/audio/'):
            key = path[len('/api/audio/'):].strip('/')
            qs_a0 = urllib.parse.parse_qs(parsed.query)
            av0 = (qs_a0.get('aq') or [''])[0]
            item = None
            if not (av0.isdigit() and int(av0) > 0):
                _lpa0 = _lookup_local_audio(key)
                if _lpa0:
                    item = _find_item_memory_only(key) or {'key': key, 'bvid': key.split('#', 1)[0], 'title': key}
            if not item:
                item = find_item(key) or item_from_bvid(key)
            try:
                import moni_log as _ml
                _ml.record_play(key, (item or {}).get('title') or key, extra='音频流请求')
            except Exception:
                pass
            if not item:
                send_json(self, 404, {'error': '曲目不存在'})
                return
            qs = urllib.parse.parse_qs(parsed.query)
            av = (qs.get('aq') or [''])[0]
            aq = int(av) if av.isdigit() and int(av) > 0 else None
            self.close_connection = True
            stream_audio(self, item, head_only=False, aq=aq)
            return
        if path == '/favicon.ico':
            self.send_response(204)
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        self._send_bytes(404, 'text/plain; charset=utf-8', b'not found')

    def do_HEAD(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        if path.startswith('/api/playmodes/audio/'):
            _rest_h = path[len('/api/playmodes/audio/'):]
            _kp_h, _sep_h, _which_h = _rest_h.rpartition('/')
            if not _sep_h or _which_h not in ('orig', 'acc'):
                send_json(self, 404, {'ok': False, 'error': '无效的音频接口'})
                return
            self.close_connection = True
            try:
                import play_modes as _pm_ah
                _pm_ah.serve_audio(self, _kp_h, _which_h, head_only=True)
            except Exception:
                pass
            return
        if path in ('/', '/index.html'):

            self._serve_player()
            return
        if path.startswith('/api/video/'):
            key = path[len('/api/video/'):].strip('/')
            try:
                import cache_media as _cm
                _lph = _cm.lookup_local_media(key, 'mv', allow_downloads=True)
                if _lph:
                    _log_local_media_hit(key, {'key': key}, _lph, 'mv')
                    _cm.serve_local(self, _lph, head_only=True, content_type='video/mp4')
                    return
            except Exception:
                pass
            item = find_item(key) or item_from_bvid(key)
            if not item:
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'video/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if path.startswith('/api/audio/'):
            key = path[len('/api/audio/'):].strip('/')
            try:
                _lpha = _lookup_local_audio(key)
                if _lpha:
                    import cache_media as _cm
                    _cm.serve_local(self, _lpha, head_only=True)
                    return
            except Exception:
                pass
            item = find_item(key) or item_from_bvid(key)
            if not item:
                self.send_response(404)
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'audio/mp4')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Length', '0')
            self.end_headers()
            return
        if path.startswith('/downloads/'):
            try:
                import cache_media as cm
                cm.serve_download(self, path[len('/downloads/'):], head_only=True)
            except Exception:
                pass
            return
        self.send_response(404)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def do_POST(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = urllib.parse.unquote(parsed.path)
        try:
            ln = int(self.headers.get('Content-Length') or 0)
        except Exception:
            ln = 0
        raw = self.rfile.read(ln) if ln > 0 else b''
        if path == '/api/lyrics/workflow':
            # W56-B 歌词 AI 约束工作流（BM_W56_LYRIC_FLOW 默认 0；关闭时返回 flow_disabled，前端继续走旧路径）
            try:
                import lyric_flow_w56 as _lf56
                _body_lf = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                if isinstance(_body_lf, dict) and not _body_lf.get('item'):
                    _k_lf = str(_body_lf.get('key') or '').strip()
                    _it_lf = (find_item(_k_lf) or item_from_bvid(_k_lf.split('#', 1)[0])) if _k_lf else None
                    if _it_lf:
                        _body_lf['item'] = _it_lf
                _code_lf, _resp_lf = _lf56.handle_post(_body_lf)
                send_json(self, _code_lf, _resp_lf)
            except Exception as _e_lf:
                log('lyrics workflow err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'stage': '', 'chosen_candidate_id': None, 'confidence': 0.0,
                                      'anchors': [], 'enums': {'decision': 'error'}, 'needs_human': False,
                                      'reason': 'internal_error: %s' % str(_e_lf)[:120], 'model_used': None,
                                      'cache_key': ''})
            return
        if path == '/api/lyrics/prefetch':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                body = {}
            keys = [str(k) for k in (body.get('keys') or []) if k][:int(body.get('max') or 6)]
            try:
                started = start_lyric_prefetch(keys)
            except Exception:
                started = False
            send_json(self, 200, {'ok': True, 'started': started, 'count': len(keys)})
            return
        if path.startswith('/api/compilation/'):
            key = path[len('/api/compilation/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                body = {}
            try:
                import compilation as cmod
                res = cmod.start(item, manual_text=str(body.get('manual_text') or ''),
                                 force=bool(body.get('force')), playlist=body.get('playlist'),
                                 gmv=bool(body.get('gmv')))
                send_json(self, 200, res)
            except Exception as e:
                log('compilation post error:', traceback.format_exc()[-400:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/server_cfg':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                body = {}
            try:
                paths.set_server_cfg(body or {})
                send_json(self, 200, server_cfg_payload())
            except ValueError as ve:
                send_json(self, 200, {'ok': False, 'error': str(ve)})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '保存启动参数失败：' + str(e)[:80]})
            return
        if path == '/api/storage_paths':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
            except Exception:
                body = {}
            try:
                snap = paths.set_paths(root=body.get('root'), updates=body.get('updates'),
                                       reset_keys=body.get('reset'), do_reset_root=bool(body.get('reset_root')))
                send_json(self, 200, snap)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '保存路径失败：' + str(e)[:80]})
            return
        if path == '/api/storage/open':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
            except Exception:
                body = {}
            target = str(body.get('path') or '') or paths.root_dir()
            try:
                os.makedirs(target, exist_ok=True)
                os.startfile(target)
                send_json(self, 200, {'ok': True})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '打不开这个文件夹：' + str(e)[:60]})
            return
        if path in ('/api/ui/command', '/api/ui/command_result', '/api/ui/state'):
            # W50 UI 指令桥（写路由：入队 / 前端结果回写 / 前端状态心跳）；仅本机回环 + 同源 Origin；动作白名单在 ui_bridge_api.py
            try:
                _uib_remote = str(getattr(self, 'client_address', ('',))[0] or '')
                _uib_origin = str(self.headers.get('Origin') or '').strip()
                _uib_host = str(self.headers.get('Host') or '').strip()
                _uib_same = True
                if _uib_origin:
                    _uib_same = (urllib.parse.urlsplit(_uib_origin).netloc == _uib_host)
                if _uib_remote not in ('127.0.0.1', '::1', 'localhost') or not _uib_same:
                    send_json(self, 403, {'ok': False, 'error': 'forbidden_origin'})
                    return
                try:
                    _uib_body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _uib_body = {}
                if not isinstance(_uib_body, dict):
                    _uib_body = {}
                import ui_bridge_api as _uib
                send_json(self, 200, _uib.handle_post(path, _uib_body))
            except Exception as e:
                log('ui_bridge post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'ui_bridge_error: ' + str(e)[:100]})
            return
        if path in ('/api/mood/search', '/api/mood/playlist', '/api/mood/style/apply', '/api/mood/settings/apply', '/api/mood/playlist/save'):
            # W52 写路由：歌单应用 / 审美预设 / 深层设置（仅本机回环 + 同源 Origin；白名单与校验在 mood_playlist_api.py）
            try:
                _mood_remote = str(getattr(self, 'client_address', ('',))[0] or '')
                _mood_origin = str(self.headers.get('Origin') or '').strip()
                _mood_host = str(self.headers.get('Host') or '').strip()
                _mood_same = True
                if _mood_origin:
                    _mood_same = (urllib.parse.urlsplit(_mood_origin).netloc == _mood_host)
                if _mood_remote not in ('127.0.0.1', '::1', 'localhost') or not _mood_same:
                    send_json(self, 403, {'ok': False, 'error': 'forbidden_origin'})
                    return
                try:
                    _mood_body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _mood_body = {}
                if not isinstance(_mood_body, dict):
                    _mood_body = {}
                import mood_playlist_api as _mood
                send_json(self, 200, _mood.handle_post(path, _mood_body))
            except Exception as e:
                log('mood_api post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'mood_api_error: ' + str(e)[:100]})
            return
        if path.startswith('/api/lyric/auto_policy/'):
            # 自适应歌词策略 / 一键生成写路由：仅本机回环 + 同源 Origin
            try:
                _la_remote = str(getattr(self, 'client_address', ('',))[0] or '')
                _la_origin = str(self.headers.get('Origin') or '').strip()
                _la_host = str(self.headers.get('Host') or '').strip()
                _la_same = True
                if _la_origin:
                    _la_same = (urllib.parse.urlsplit(_la_origin).netloc == _la_host)
                if _la_remote not in ('127.0.0.1', '::1', 'localhost') or not _la_same:
                    send_json(self, 403, {'ok': False, 'error': 'forbidden_origin'})
                    return
                try:
                    _la_body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _la_body = {}
                if not isinstance(_la_body, dict):
                    _la_body = {}
                import lyric_auto_api as _lauto_p
                send_json(self, 200, _lauto_p.handle_post(path, _la_body))
            except Exception as e:
                log('lyric auto_policy post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'auto_policy_api_error: ' + str(e)[:100]})
            return
        if path == '/api/ui_prefs':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                saved = portable_pack.save_ui_prefs(body.get('prefs') or {}, replace=bool(body.get('replace')))
                send_json(self, 200, {'ok': True, 'count': len(saved)})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/migrate/export':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                body['app_version'] = APP_VERSION
                send_json(self, 200, portable_pack.start_export(body))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/migrate/open':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                send_json(self, 200, portable_pack.open_export(str(body.get('which') or 'dir')))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/perf_cfg':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                cfg = paths.set_perf_cfg(body)
                send_json(self, 200, {'ok': True, 'cfg': cfg, 'effective': hw_detect.effective_perf(force_hw=False)})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/perf/guard':
            # 校验并保存性能保护配置（enabled / reserve_pct / heavy_task_pause / sample_interval_sec），
            # 持久化到 perf_guard.json 并立即生效；不改变播放模式与字幕自动生成开关。
            try:
                try:
                    body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                updates = {}
                for _k in ('enabled', 'reserve_pct', 'sample_interval_sec', 'heavy_task_pause'):
                    if _k in body:
                        updates[_k] = body[_k]
                import perf_guard as _pgd
                st = _pgd.set_guard_config(**updates)
                st['ok'] = True
                send_json(self, 200, st)
            except ValueError as ve:
                send_json(self, 200, {'ok': False, 'error': str(ve)})
            except Exception as e:
                log('perf guard post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/sr_ext_tools':
            try:
                body = {}
                try:
                    body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                except Exception:
                    body = {}
                send_json(self, 200, sr_bench.launch_sr_tool(str(body.get('key') or '')))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/rtx_video/enable_all':
            try:
                send_json(self, 200, rtx_video.enable_all())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/rtc/signal':
            # WebRTC 本地信令信箱：只在内存里转交 SDP/ICE，视频画面点对点直连不经过服务器中转
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
            except Exception:
                body = {}
            role = 'wall' if body.get('role') == 'wall' else 'main'
            other = 'main' if role == 'wall' else 'wall'
            msg = body.get('data')
            now = time.time()
            with _RTC_BOX_LOCK:
                if isinstance(msg, dict):
                    q = _RTC_BOX[other]
                    q.append((now, msg))
                    while len(q) > 400:
                        q.pop(0)
                for k in ('wall', 'main'):
                    _RTC_BOX[k] = [x for x in _RTC_BOX[k] if now - x[0] < 20]
            send_json(self, 200, {'ok': True})
            return
        if path == '/api/sr_bench/open_nvapp':
            try:
                send_json(self, 200, sr_bench.open_nvidia_app())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/sr_bench/start':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                send_json(self, 200, sr_bench.start_bench(body))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/cache/') or path.startswith('/api/media/'):
            import cache_media as cm
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
            except Exception:
                body = {}
            try:
                if path == '/api/cache/config':
                    cfg = cm.save_cfg(body)
                    threading.Thread(target=cm.enforce_lru, daemon=True).start()
                    send_json(self, 200, {'ok': True, 'cfg': cfg, 'info': cm.cache_info()})
                elif path == '/api/cache/clear':
                    send_json(self, 200, cm.cache_clear(str(body.get('scope') or 'all')))
                elif path == '/api/media/fetch':
                    key = str(body.get('key') or '')
                    kind_b = str(body.get('kind') or 'audio')
                    item = _find_item_memory_only(key)
                    if not item:
                        dl_hit = cm.find_download_file(key, kind='mv' if kind_b in ('mv', 'video') else 'audio')
                        if dl_hit:
                            item = {'key': key, 'bvid': key.split('#', 1)[0], 'title': key}
                    if not item:
                        item = find_item(key) or item_from_bvid(key)
                    if not item:
                        send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                    else:
                        send_json(self, 200, cm.start_download(item, kind_b, body.get('quality')))
                elif path == '/api/media/open':
                    import os as _os
                    folder = cm.DOWNLOADS if (body.get('which') or 'downloads') == 'downloads' else cm.MEDIA_CACHE
                    _os.makedirs(folder, exist_ok=True)
                    try:
                        _os.startfile(folder)
                    except Exception as e:
                        send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
                        return
                    send_json(self, 200, {'ok': True, 'folder': folder})
                else:
                    send_json(self, 404, {'ok': False, 'error': '未知接口'})
            except Exception as e:
                log('cache/media api error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/dlpack/start':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                body = {}
            key = str(body.get('key') or '')
            item = find_item(key) or item_from_bvid(key)
            if not item and isinstance(body.get('item'), dict):
                it = body['item']
                if it.get('bvid') or it.get('key'):
                    item = it
            if not item:
                send_json(self, 200, {'ok': False, 'error': '请先播放/选中一首歌再下载'})
                return
            try:
                import dl_pack
                send_json(self, 200, dl_pack.start_pack(item, body.get('opts') or {}))
            except Exception as e:
                log('dlpack start error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': '启动下载失败：' + str(e)[:120]})
            return
        if path == '/api/login/qr/start':
            try:
                qb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                qb = {}
            try:
                send_json(self, 200, qr_login_start(str((qb or {}).get('fmt') or 'app')))
            except Exception as e:
                log('qr start error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': '生成二维码失败：' + str(e)[:80]})
            return
        if path == '/api/login/browser/start':
            send_json(self, 200, browser_login_start())
            return
        if path == '/api/login/browser-import':
            send_json(self, 200, browser_cookie_import())
            return
        if path == '/api/rec/generate':
            try:
                import rec as recmod
                send_json(self, 200, recmod.trigger_generate(force=True))
            except Exception as e:
                send_json(self, 500, {'ok': False, 'error': str(e)})
            return
        if path == '/api/rec/ensure':
            try:
                import rec as recmod
                qs = urllib.parse.parse_qs(parsed.query or '')
                force = str((qs.get('force') or [''])[0]).lower() in ('1', 'true', 'yes')
                send_json(self, 200, recmod.ensure_today(force=force))
            except Exception as e:
                send_json(self, 500, {'ok': False, 'error': str(e)})
            return
        if path == '/api/ne/login/start':
            try:
                import rec as recmod
                send_json(self, 200, recmod.ne_login_start())
            except Exception as e:
                send_json(self, 500, {'ok': False, 'error': str(e)})
            return
        if path == '/api/cookie':
            try:
                data = json.loads(raw.decode('utf-8', 'replace'))
            except Exception:
                data = {}
            ck = normalize_cookie(data.get('cookie') or '')
            if not ck or 'SESSDATA=' not in ck.upper():
                send_json(self, 400, {'ok': False, 'error': '没有识别到 SESSDATA'})
                return
            try:
                import profiles as pfmod
                with LOCK:
                    om = int(STATE.get('mid') or 0)
                if om:
                    pfmod.save_current_state(force=True)
                    pfmod.save_cookie_for(om, load_cookie())
            except Exception:
                pass
            save_cookie(ck)
            started = start_import(ck)
            send_json(self, 200, {'ok': True, 'started': started})
            return
        if path == '/api/import':
            ck = load_cookie()
            if not ck:
                send_json(self, 400, {'ok': False, 'error': '还没有保存 Cookie'})
                return
            started = start_import(ck)
            send_json(self, 200, {'ok': True, 'started': started})
            return
        if path.startswith('/api/comments/'):
            rest = path[len('/api/comments/'):].strip('/')
            parts = [x for x in rest.split('/') if x]
            key = parts[0] if parts else ''
            action = parts[1] if len(parts) >= 2 else ''
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            try:
                import comments as cmmod
                if action == 'action':
                    res = cmmod.do_like(item, data.get('rpid'), data.get('action'))
                elif action == 'add':
                    res = cmmod.do_add(item, data.get('message'), root=data.get('root') or '', parent=data.get('parent') or '')
                elif action == 'del':
                    res = cmmod.do_del(item, data.get('rpid'))
                else:
                    res = {'ok': False, 'error': '未知的评论操作'}
            except Exception as e:
                log('comments post error:', traceback.format_exc()[-500:])
                res = {'ok': False, 'error': '评论区操作失败：' + str(e)[:120]}
            send_json(self, 200, res)
            return
        if path == '/api/song_id/setup':
            try:
                import song_id as smod
                send_json(self, 200, smod.start_setup())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/song_id/prefetch':
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            items = []
            for k in (data.get('keys') or [])[:8]:
                k = str(k or '').strip()
                if not k:
                    continue
                it = find_item(k) or item_from_bvid(k)
                if it:
                    items.append(it)
            auto_lyric = data.get('auto_lyric', True)
            if isinstance(auto_lyric, str):
                auto_lyric = auto_lyric.lower() not in ('0', 'false', 'no')
            # W15-A：自动预取识曲先去重——档案已有该视频识曲结果（成功/未匹配/失败）直接跳过，不再每 6s 重复识曲
            _sid_skipped = []
            try:
                import lyric_archive as _arc_sp
                _kept_sid = []
                for _it_s in items:
                    _kk_s = _it_s.get('key') or _it_s.get('bvid')
                    if _arc_sp.should_skip_auto(_kk_s, _arc_sp.OP_SONGID, _it_s):
                        _sid_skipped.append(_kk_s)
                    else:
                        _kept_sid.append(_it_s)
                items = _kept_sid
            except Exception:
                _sid_skipped = []
            try:
                import song_id as smod
                r_pf = smod.prefetch(items, auto_lyric=bool(auto_lyric), priority=2, origin='auto') if items else {'ok': True, 'queued': 0, 'items': []}
                cur_key_pf = str(data.get('cur_key') or '').strip()
                if cur_key_pf and cur_key_pf not in _sid_skipped:
                    cit = find_item(cur_key_pf) or item_from_bvid(cur_key_pf)
                    if cit:
                        try:
                            import lyric_archive as _arc_sp2
                            if not _arc_sp2.should_skip_auto(cur_key_pf, _arc_sp2.OP_SONGID, cit):
                                smod.start(cit, force=False, auto_lyric=bool(auto_lyric), priority=1, origin='auto')
                            else:
                                _sid_skipped.append(cur_key_pf)
                        except Exception:
                            smod.start(cit, force=False, auto_lyric=bool(auto_lyric), priority=1, origin='auto')
                if _sid_skipped and isinstance(r_pf, dict):
                    r_pf['skipped_archived'] = _sid_skipped
                send_json(self, 200, r_pf)
            except Exception as e:
                log('song_id prefetch error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/song_id/queue':
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            items = []
            for k in (data.get('keys') or [])[:60]:
                k = str(k or '').strip()
                if not k:
                    continue
                it = find_item(k) or item_from_bvid(k)
                if it:
                    items.append(it)
            auto_lyric = data.get('auto_lyric', True)
            if isinstance(auto_lyric, str):
                auto_lyric = auto_lyric.lower() not in ('0', 'false', 'no')
            _q_force = data.get('force') is True or str(data.get('force') or '').lower() in ('1', 'true', 'yes')
            _sid_q_skipped = []
            if not _q_force:
                try:
                    import lyric_archive as _arc_qsid
                    _kept_q = []
                    for _it_q in items:
                        _kk_q = _it_q.get('key') or _it_q.get('bvid')
                        if _arc_qsid.should_skip_auto(_kk_q, _arc_qsid.OP_SONGID, _it_q):
                            _sid_q_skipped.append(_kk_q)
                        else:
                            _kept_q.append(_it_q)
                    items = _kept_q
                except Exception:
                    _sid_q_skipped = []
            try:
                import song_id as smod
                _r_q = smod.prefetch(items, auto_lyric=bool(auto_lyric), priority=1, origin='user_batch')
                if _sid_q_skipped and isinstance(_r_q, dict):
                    _r_q['skipped_archived'] = _sid_q_skipped
                send_json(self, 200, _r_q)
            except Exception as e:
                log('song_id queue error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path in ('/api/song_id/restore', '/api/song_id/apply'):
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            key = str(data.get('key') or '').strip()
            try:
                import song_id as smod
                if path.endswith('/restore'):
                    send_json(self, 200, smod.restore(key))
                else:
                    item = find_item(key) or item_from_bvid(key)
                    # W15-A：纯音乐/识曲到纯音乐版本与视频人声版本不一致 → 不把原版人声歌词套到本视频
                    try:
                        import lyrics as _lyr_sa
                        _cur_sa = _lyr_sa._read_cache(key) or {}
                        _ei_sa, _es_sa, _ew_sa = _lyr_sa._instrumental_evidence(item, _cur_sa)
                        _block_sa = None
                        if _ei_sa:
                            _block_sa = _lyr_sa._pure_music_subtitle(item, float((item or {}).get('duration') or 0), evidence=_es_sa)
                        elif _lyr_sa._songid_conflict_info(item, {'song_id_applied': True}):
                            _block_sa = _lyr_sa._instrumental_conflict_result(item, key)
                        if _block_sa:
                            send_json(self, 200, {
                                'ok': False, 'error': _block_sa.get('notice') or '该视频判定为纯音乐/版本不一致，不套用识曲歌词',
                                'instrumental': bool(_block_sa.get('instrumental')),
                                'instrumental_conflict': bool(_block_sa.get('instrumental_conflict')),
                                'notice': _block_sa.get('notice') or '', 'song_info': _block_sa.get('song_info') or {},
                            })
                            return
                    except Exception:
                        pass
                    send_json(self, 200, smod.apply_lyric(key, item=item, manual=True, confirm=bool(data.get('confirm'))))
            except Exception as e:
                log('song_id apply/restore error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/song_id/'):
            key = path[len('/api/song_id/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            force = bool(data.get('force'))
            auto_lyric = data.get('auto_lyric', True)
            if isinstance(auto_lyric, str):
                auto_lyric = auto_lyric.lower() not in ('0', 'false', 'no')
            # W15-A：纯音乐/识曲纯音乐版本不一致时只识曲取歌名/专辑/作者，不自动套用原曲人声歌词
            try:
                import lyrics as _lyr_sm
                _cur_sm = _lyr_sm._read_cache(key) or {}
                _ei_sm, _es_sm, _ew_sm = _lyr_sm._instrumental_evidence(item, _cur_sm)
                if _ei_sm or _lyr_sm._songid_conflict_info(item, {'song_id_applied': True}):
                    auto_lyric = False
            except Exception:
                pass
            try:
                import song_id as smod
                r_sid_m = smod.start(item, force=force, auto_lyric=bool(auto_lyric), priority=0)
                try:
                    import moni_log as _ml
                    _ml.record_op('手动点击识曲', 'key=%s，force=%s' % (key, force))
                except Exception:
                    pass
                send_json(self, 200, r_sid_m)
            except Exception as e:
                log('song_id start error:', traceback.format_exc()[-400:])
                send_json(self, 200, {'ok': False, 'state': 'error', 'error': '识曲启动出错：' + str(e)[:120]})
            return
        if path == '/api/cloud_asr/prefetch':
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            items = []
            for k in (data.get('keys') or [])[:20]:
                k = str(k or '').strip()
                if not k:
                    continue
                it = find_item(k)
                if it:
                    items.append(it)
            try:
                import cloud_asr as cmod
                send_json(self, 200, cmod.prefetch(items))
            except Exception as e:
                log('cloud_asr prefetch error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path.startswith('/api/cloud_asr/'):
            key = path[len('/api/cloud_asr/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            qs = urllib.parse.parse_qs(parsed.query)
            force = bool(data.get('force')) or (qs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
            try:
                import cloud_asr as cmod
                send_json(self, 200, cmod.start(item, force=force, priority=0))
            except Exception as e:
                log('cloud_asr start error:', traceback.format_exc()[-400:])
                send_json(self, 200, {'ok': False, 'state': 'error', 'error': '云字幕启动出错：' + str(e)[:120]})
            return
        if path == '/api/playmodes/sources':
            try:
                import play_modes as _pm
                body = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                sc = body.get('sources') if isinstance(body, dict) and isinstance(body.get('sources'), dict) else body
                send_json(self, 200, {'ok': True, 'sources': _pm.set_sources_cfg(sc), 'counts': _pm.source_counts()})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/lyrics/confirm':
            # 用户固化当前显示的字幕为唯一权威值：校验 -> 原子写缓存 -> 写档案/索引 -> 刷新 ts 供前端热更新
            try:
                body = {}
                try:
                    body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    body = {}
                if not isinstance(body, dict):
                    body = {}
                key = str(body.get('key') or '').strip()
                raw_lines = body.get('lines')
                _undo_cf = (body.get('undo') is True) or str(body.get('undo') or '').lower() in ('1', 'true', 'yes')
                if _undo_cf:
                    if not key:
                        send_json(self, 200, {'ok': False, 'error': '缺少 key'})
                        return
                    _item_u = find_item(key) or item_from_bvid(key.split('#', 1)[0])
                    import lyrics as _lyrmod_u
                    _res_u = _lyrmod_u.undo_confirm_lyrics(key, item=_item_u)
                    try:
                        import moni_log as _ml_uc
                        _ml_uc.log_event('lyric', '撤销固化字幕',
                                         detail='key=%s；已撤销固化并恢复固化前缓存（%s）' % (
                                             key, '备份恢复' if _res_u.get('restored_from_backup') else '清除固化标记'),
                                         status='ok')
                    except Exception:
                        pass
                    send_json(self, 200, _res_u)
                    return
                if not key or not isinstance(raw_lines, list):
                    send_json(self, 200, {'ok': False, 'error': '缺少 key 或当前歌词 lines'})
                    return
                item = find_item(key) or item_from_bvid(key.split('#', 1)[0])
                if not item and isinstance(body.get('item'), dict):
                    item = body['item']
                if not item:
                    item = {'key': key, 'bvid': key.split('#', 1)[0],
                            'title': str(body.get('match') or key), 'duration': 0}
                import lyrics as lyrmod
                res = lyrmod.confirm_lyrics(key, raw_lines, source=str(body.get('source') or ''),
                                            match=str(body.get('match') or ''), item=item,
                                            source_name=str(body.get('source_name') or ''),
                                            client_ts=body.get('ts'))
                if not (isinstance(res, dict) and res.get('ok')):
                    send_json(self, 200, res or {'ok': False, 'error': '固化失败'})
                    return
                try:
                    import moni_log as _ml_cf
                    _ml_cf.log_event('lyric', '用户固化字幕',
                                     detail='key=%s；固化当前字幕 %d 句为唯一权威值（来源=%s；匹配=%s）；后续自动任务不得覆盖' % (
                                         key, len(res.get('lines') or []), res.get('source') or '',
                                         str(res.get('match') or '')[:50]),
                                     duration_ms=0, files=[lyrmod._cache_path(key)], status='ok')
                except Exception:
                    pass
                send_json(self, 200, res)
            except Exception as e:
                log('lyrics confirm error:', traceback.format_exc()[-400:])
                send_json(self, 200, {'ok': False, 'error': '固化失败：' + str(e)[:120]})
            return
        if path == '/api/lyrics/orig_tr':
            # 外文原词+罗马注音为主、中文作对照（沿用当前准确时间轴）；undo=true 恢复之前歌词
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                body = {}
            key = str(body.get('key') or '').strip()
            item = find_item(key) or item_from_bvid(key.split('#', 1)[0]) if key else None
            if not item and isinstance(body.get('item'), dict):
                item = dict(body['item'])
            if not item and key:
                item = {'key': key, 'bvid': key.split('#', 1)[0], 'title': str(body.get('title') or key), 'duration': 0}
            if not item:
                send_json(self, 200, {'ok': False, 'error': '曲目不存在'})
                return
            if isinstance(body.get('item'), dict) and body['item'].get('title') and not item.get('title'):
                item['title'] = body['item']['title']
            try:
                import lyrics as _lyr_ot
                # W53：手动「原词+译文」生成 = 手动生成：返回新结果但不覆盖固化缓存（undo 撤销恢复原样，不加覆盖保护）
                if body.get('undo'):
                    r = _lyr_ot.build_orig_translation_lyrics(item, script=(body.get('script') or None), undo=True)
                else:
                    r = _w53_manual_override_call(key, _lyr_ot.build_orig_translation_lyrics, item,
                                                  script=(body.get('script') or None), undo=False)
                send_json(self, 200, r)
            except Exception as e:
                log('orig_tr error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/lyrics/retime_song':
            # 按歌名找原词（或用户给定的歌词文字）用本曲中文人声锚点重打轴，不请求听歌识曲；preview_only=true 仅搜词预览
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
            except Exception:
                body = {}
            try:
                import lyrics as _lyr_sr
                sq = str(body.get('song_query') or body.get('q') or '').strip()
                if body.get('preview_only'):
                    dur0 = 0.0
                    _itp = find_item(str(body.get('key') or ''))
                    if _itp:
                        try: dur0 = float(_itp.get('duration') or 0)
                        except Exception: dur0 = 0.0
                    pv = _lyr_sr.search_orig_lrc_preview(sq, dur=dur0, key=str(body.get('key') or ''))
                    send_json(self, 200, pv)
                    return
                key = str(body.get('key') or '').strip()
                item = find_item(key) or item_from_bvid(key.split('#', 1)[0]) if key else None
                if not item and key:
                    item = {'key': key, 'bvid': key.split('#', 1)[0], 'title': str(body.get('title') or key), 'duration': 0}
                if not item:
                    send_json(self, 200, {'ok': False, 'error': '曲目不存在'})
                    return
                import lyric_task_manager as _tm_rs
                _ctx_rs = _tm_rs.begin(key, kind='retime_song', cancel_same_key=bool(body.get('force')))
                try:
                    with _ctx_rs.use():
                        # W53：手动「搜原词/改词重打轴」= 手动生成：返回新歌词但不覆盖固化缓存
                        r = _w53_manual_override_call(key, _lyr_sr.retime_song_by_name, item,
                                                      song_query=sq, lrc_text=body.get('lrc_text'), lines=body.get('lines'))
                finally:
                    _tm_rs.finish_task(_ctx_rs)
                if isinstance(r, dict) and r.get('cancelled'):
                    send_json(self, 200, r)
                    return
                try:
                    import lyric_archive as _arc_rs
                    if isinstance(r, dict):
                        _arc_rs.record_result(key, _arc_rs.OP_LYRIC_ALIGN, r, item=item, source='manual', manual=True)
                except Exception:
                    pass
                if r and r.get('ok') and r.get('lines'):
                    # 接口返回精简字段，完整数据已写入歌词缓存（W53 固化缓存被保留时只返回当前会话显示）
                    _rs_out = {
                        'ok': True, 'key': r.get('key'), 'match': r.get('match'), 'count': len(r['lines']),
                        'align_note': r.get('align_note'), 'elapsed_sec': r.get('elapsed_sec'),
                        'lines': r['lines'], 'live_detected': bool(r.get('live_detected')),
                        'live_reanchored': bool(r.get('live_reanchored')),
                    }
                    if r.get('manual_override'):
                        _rs_out['manual_override'] = True
                    if r.get('solidified_preserved'):
                        _rs_out['solidified_preserved'] = True
                    send_json(self, 200, _rs_out)
                else:
                    send_json(self, 200, r or {'ok': False, 'error': '重打轴失败'})
            except Exception as e:
                log('retime_song error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/lyrics/retime_text':
            # 按用户选定/当前的歌词文本重打轴（保留原文一字不改、纯 CPU 人声锚点/包络对齐，不跑新 GPU ASR）
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                key = str(body.get('key') or '').strip()
                lines = body.get('lines')
                if not key or not isinstance(lines, list):
                    send_json(self, 200, {'ok': False, 'error': '缺少 key 或歌词 lines'})
                    return
                item = find_item(key) or item_from_bvid(key)
                if not item and isinstance(body.get('item'), dict):
                    item = body['item']
                if not item:
                    send_json(self, 200, {'ok': False, 'error': '曲目不存在'})
                    return
                item = dict(item)
                item['key'] = key
                import lrc_retime as _rt
                import lyric_task_manager as _tm_rt
                # W15-A：重打轴幂等去重——同一视频同一份歌词文本在短时间内重复点击/重复请求直接复用上次结果，
                # 避免一次卡顿/误触连续打轴反复写缓存/刷日志。去重命中优先于打断，避免双击把在跑任务误杀。
                _sig_src = str(body.get('source') or '')
                _sig_match = str(body.get('match') or '')
                _sig_rt = _retime_sig(lines, _sig_src, _sig_match)
                _reuse_rt = None if body.get('force') else _retime_dedupe_lookup(key, _sig_rt)
                if _reuse_rt is not None:
                    send_json(self, 200, _reuse_rt)
                    return
                _ctx_rt = _tm_rt.begin(key, kind='retime_text', force_refresh=bool(body.get('force')), cancel_same_key=False)
                try:
                    with _ctx_rt.use():
                        # W79-LongMix 护栏：长视频不再硬截断 600 行；短文本不得覆盖已完成的 source=long_mix 缓存
                        _dur_rt = 180.0
                        try:
                            _dur_rt = float((item or {}).get('page_duration') or (item or {}).get('duration') or 0) or 180.0
                            if _dur_rt >= 900.0 and len(lines) < 600:
                                try:
                                    import lyrics as _lyr_g
                                    _old = _lyr_g._read_cache(key) or {}
                                    _old_n = len(_old.get('lines') or [])
                                    if _old.get('source') == 'long_mix' and _old_n >= 600:
                                        res = {'ok': False, 'key': key, 'error':
                                               '当前仅提供 %d 行文本，不足覆盖 %.0f 秒长视频；已保留原 %d 行长混音歌词，未覆盖。请提供全量歌词或改用分段重打轴。'
                                               % (len(lines), _dur_rt, _old_n)}
                                        send_json(self, 200, res)
                                        return
                                except Exception:
                                    pass
                        except Exception:
                            pass
                        # W53：手动「按词重打轴」= 手动生成：返回新时间轴但不覆盖固化缓存
                        res = _w53_manual_override_call(key, _rt.retime_lines, item,
                                                        lines if _dur_rt >= 900.0 else lines[:600],
                                                        source=_sig_src, match=_sig_match)
                finally:
                    _tm_rt.finish_task(_ctx_rt)
                _retime_dedupe_store(key, _sig_rt, res)
                try:
                    import lyric_archive as _arc_rt2
                    if isinstance(res, dict):
                        _arc_rt2.record_result(key, _arc_rt2.OP_LYRIC_ALIGN, res, item=item, source='manual', manual=True)
                except Exception:
                    pass
                try:
                    import moni_log as _ml
                    _ml.log_event('lyric', '按词重打轴', detail='key=%s；行数=%s；保留原文重打时间轴；现场版=%s；是否已重锚=%s%s' % (
                        key, len(res.get('lines') or []), '是' if res.get('live_detected') else '否',
                        '是' if res.get('live_reanchored') else '否',
                        ('；' + str(res.get('error') or '')[:90]) if res.get('error') else ''),
                        duration_ms=float(res.get('elapsed_sec', 0) or 0) * 1000.0,
                        status=('ok' if res.get('ok') else 'info'))
                except Exception:
                    pass
                send_json(self, 200, res)
            except Exception as e:
                log('retime_text error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/playmodes/subtitle_region':
            # 画面硬字幕区域检测（纯 CPU 图像特征分析，不用 OCR 也不用 GPU）
            # 支持 body.frames（浏览器从正在播放的视频抓的几帧 JPEG dataURL）或 body.key（本地已缓存视频）
            try:
                import base64 as _b64, io as _io, os as _os, play_modes as _pm_hr
                import hardsub_region as _hsr
                body = {}
                try:
                    body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    body = {}
                reg = None
                cr = body.get('cover_ratio')
                try:
                    cr = float(cr) if cr else 0.24
                except Exception:
                    cr = 0.24
                frames = body.get('frames')
                emb = None
                _key_hr = str(body.get('key') or '').strip()
                # 档案命中（零开销）：同一视频画面检测已有结果且非人工强制刷新 → 直接复用档案结果，不再抽帧/分析
                _arc_force = str(body.get('force') or '').lower() in ('1', 'true', 'yes') or bool(body.get('manual'))
                _arc_hr = None
                _arc_item_hr = None
                try:
                    import lyric_archive as _arc_hr
                    if _key_hr:
                        _arc_item_hr = find_item(_key_hr) or item_from_bvid(_key_hr)
                        # W15-A：画面/内嵌检测档案命中按 key 复用（不再因标题/时长指纹变化而重复抽帧分析）
                        _ent_fr = _arc_hr.get_entry(_key_hr, _arc_hr.OP_FRAME)
                        if not _ent_fr:
                            _ent_fr = _arc_hr.get_entry(_key_hr, _arc_hr.OP_FRAME, item=_arc_item_hr)
                        if _ent_fr and not _arc_force:
                            _rr = (_ent_fr.get('result') or {}).get('region')
                            if isinstance(_rr, dict) and _rr.get('ok'):
                                try:
                                    _rr = _hsr._clean_result(_rr)
                                except Exception:
                                    pass
                                try:
                                    _pl0 = _hsr.suggest_cover_placement(_rr, cr)
                                except Exception:
                                    _pl0 = None
                                send_json(self, 200, {'ok': True, 'region': _rr, 'placement': _pl0,
                                                      'embedded': (_ent_fr.get('result') or {}).get('embedded'),
                                                      'cached': True, 'archive_hit': True, 'engine': 'cpu'})
                                return
                except Exception:
                    _arc_hr = None
                if isinstance(frames, list) and frames and hasattr(_hsr, 'analyze_pil_frames'):
                    # 运行环境不依赖 PIL：用项目自带 ffmpeg 管道把 JPEG 解成固定 480x270 RGB 字节，包成 numpy 兼容对象
                    import numpy as _np_hr, subprocess as _sp_hr
                    _ff = _hsr._find_ffmpeg()
                    _FW, _FH = 480, 270
                    _cf = getattr(_sp_hr, 'CREATE_NO_WINDOW', 0)
                    class _RgbFrame(object):
                        def __init__(self, arr):
                            self._a = arr
                            self.size = (_FW, _FH)
                        def __array__(self, dtype=None):
                            return self._a.astype(dtype) if dtype is not None else self._a
                    pil_imgs = []
                    for du in frames[:8]:
                        try:
                            s64 = str(du)
                            if ',' in s64 and s64.startswith('data:'):
                                s64 = s64.split(',', 1)[1]
                            jb = _b64.b64decode(s64)
                            pr = _sp_hr.run(
                                [_ff, '-hide_banner', '-loglevel', 'error', '-i', 'pipe:0',
                                 '-vf', 'scale=%d:%d' % (_FW, _FH), '-f', 'rawvideo', '-pix_fmt', 'rgb24', 'pipe:1'],
                                input=jb, stdout=_sp_hr.PIPE, stderr=_sp_hr.PIPE, timeout=6, creationflags=_cf)
                            raw = pr.stdout or b''
                            if len(raw) == _FW * _FH * 3:
                                arr = _np_hr.frombuffer(raw, dtype=_np_hr.uint8).reshape((_FH, _FW, 3)).copy()
                                pil_imgs.append(_RgbFrame(arr))
                        except Exception:
                            continue
                    if pil_imgs:
                        reg = _hsr.analyze_pil_frames(pil_imgs)
                        # 同一批帧顺带检测「内嵌唱片/人头像/音乐可视化/方形封面」元素（纯 CPU 启发式）
                        if hasattr(_hsr, 'detect_embedded_music_visual'):
                            try:
                                _eck = ('frames|%s|v%s' % (_key_hr, _hsr.EMB_CACHE_VERSION)) if _key_hr else ''
                                emb = _hsr.get_cached_embedded(_eck) if _eck else None
                                if emb is None:
                                    emb = _hsr.detect_embedded_music_visual(pil_imgs)
                                    if emb and emb.get('ok') and _eck:
                                        _hsr.put_cached_embedded(_eck, emb)
                            except Exception:
                                emb = None
                if reg is None:
                    key = _key_hr
                    vp = None
                    if key:
                        try:
                            import cache_media as _cm_hr
                            vp = _cm_hr.lookup_local_media(key, 'mv', allow_downloads=True)
                        except Exception:
                            vp = None
                    if vp and _os.path.exists(vp):
                        reg = _hsr.detect_subtitle_region(vp)
                        if emb is None and hasattr(_hsr, 'detect_embedded_for_video'):
                            try:
                                emb = _hsr.detect_embedded_for_video(vp)
                            except Exception:
                                emb = None
                    elif reg is None:
                        send_json(self, 200, {'ok': False, 'error': '无可用帧或本地视频缓存'})
                        return
                pl = None
                try:
                    pl = _hsr.suggest_cover_placement(reg, cr)
                except Exception:
                    pl = None
                # 判断结果落档案：同一视频同一检测下次直接命中档案（零开销），人工 force/manual 可刷新
                try:
                    if _arc_hr is not None and _key_hr and isinstance(reg, dict) and reg.get('ok'):
                        _src_arc = 'manual' if _arc_force else 'auto'
                        _arc_hr.record_result(_key_hr, _arc_hr.OP_FRAME,
                                              {'ok': True, 'region': reg, 'embedded': emb},
                                              item=_arc_item_hr, source=_src_arc, manual=_arc_force)
                        _arc_hr.record_result(_key_hr, _arc_hr.OP_HARDSUB, {'ok': True, 'region': reg},
                                              item=_arc_item_hr, source=_src_arc, manual=_arc_force)
                        if isinstance(emb, dict) and emb.get('ok'):
                            _arc_hr.record_result(_key_hr, _arc_hr.OP_EMBEDDED, {'ok': True, 'embedded': emb},
                                                  item=_arc_item_hr, source=_src_arc, manual=_arc_force)
                except Exception:
                    pass
                send_json(self, 200, {'ok': True, 'region': reg, 'placement': pl, 'embedded': emb, 'engine': 'cpu'})
            except Exception as e:
                log('subtitle_region error:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/playmodes/edit':
            try:
                import play_modes as _pm
                body = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                res = _pm.edit_playlist(str(body.get('kind') or ''), str(body.get('action') or ''), body)
                send_json(self, 200, res)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:140]})
            return
        if path == '/api/playmodes/recommend':
            try:
                import play_modes as _pm
                body = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                res = _pm.recommend_for(str(body.get('kind') or 'karaoke'), limit=int(body.get('limit') or 10), seed=int(body.get('seed') or 0))
                send_json(self, 200, res)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:140]})
            return
        if path == '/api/playmodes/mode':
            try:
                import play_modes as _pm_md
                try:
                    _mb_md = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _mb_md = {}
                if not isinstance(_mb_md, dict):
                    _mb_md = {}
                try:
                    _m_after = _pm_md.set_mode(str(_mb_md.get('mode') or '').strip())
                    send_json(self, 200, {'ok': True, 'mode': _m_after, 'subtitle_policy': _pm_md.subtitle_policy()})
                except ValueError as ve:
                    send_json(self, 200, {'ok': False, 'error': str(ve)})
            except Exception as e:
                log('playmodes mode err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path == '/api/playmodes/build':
            try:
                import play_modes as _pm_bd
                try:
                    _mb_bd = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _mb_bd = {}
                if not isinstance(_mb_bd, dict):
                    _mb_bd = {}
                _started_bd = bool(_pm_bd.start_build_job(_mb_bd.get('wall_count', 36), _mb_bd.get('kara_count', 12)))
                send_json(self, 200, {'ok': True, 'started': _started_bd, 'job': _pm_bd.get_job()})
            except Exception as e:
                log('playmodes build err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path == '/api/playmodes/playlist':
            try:
                import play_modes as _pm_pl
                try:
                    _mb_pl = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _mb_pl = {}
                if not isinstance(_mb_pl, dict):
                    _mb_pl = {}
                send_json(self, 200, _pm_pl.get_playlist_payload(_mb_pl.get('kind')))
            except Exception as e:
                log('playmodes playlist err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path == '/api/voice/transcribe':
            # W57 语音输入：短句「语音→文字」（仅本机回环 + 同源 Origin；只做转写；语义/意图交给 /api/assistant/chat 或前端确定性解析）
            try:
                import voice_input_api as _voice_api
                _v_remote = str(getattr(self, 'client_address', ('',))[0] or '')
                _v_code, _v_pay = _voice_api.http_post(
                    raw,
                    content_type=str(self.headers.get('Content-Type') or ''),
                    remote=_v_remote,
                    origin=str(self.headers.get('Origin') or ''),
                    host=str(self.headers.get('Host') or ''),
                    query_params=urllib.parse.parse_qs(parsed.query),
                )
                send_json(self, _v_code, _v_pay)
            except Exception as e:
                log('voice transcribe err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'voice_internal_error', 'engine': 'faster-whisper-small',
                                      'message': '语音转写内部错误：' + str(e)[:90]})
            return
        if path == '/api/assistant/chat' or path == '/api/assistant/action' or path == '/api/assistant/ensure_provider' or path == '/api/assistant/ui_event':
            # W47 监控台 AI 助手：对话 + 工具执行 / 直接动作；W50 追加 ui_event（行为事件落盘）；仅本机回环 + 同源 Origin 才允许（不随局域网暴露）
            try:
                _asst_remote = str(getattr(self, 'client_address', ('',))[0] or '')
                _asst_origin = str(self.headers.get('Origin') or '').strip()
                _asst_host = str(self.headers.get('Host') or '').strip()
                _asst_same = True
                if _asst_origin:
                    _asst_same = (urllib.parse.urlsplit(_asst_origin).netloc == _asst_host)
                if _asst_remote not in ('127.0.0.1', '::1', 'localhost') or not _asst_same:
                    send_json(self, 403, {'ok': False, 'error': 'forbidden_origin', 'reply': '仅允许本机同源页面调用助手接口', 'actions': []})
                    return
                try:
                    _ab = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _ab = {}
                if not isinstance(_ab, dict):
                    _ab = {}
                import assistant_api as _asst_api
                if path == '/api/assistant/chat':
                    _ares = _asst_api.handle_chat(_ab)
                elif path == '/api/assistant/ensure_provider':
                    _ares = _asst_api.handle_ensure_provider(_ab)
                elif path == '/api/assistant/ui_event':
                    _ares = _asst_api.handle_ui_event(_ab)
                else:
                    _ares = _asst_api.handle_action(_ab)
                send_json(self, 200, _ares)
            except Exception as e:
                log('assistant post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': 'assistant_internal_error', 'reply': '助手内部错误：' + str(e)[:100], 'actions': []})
            return
        if path == '/api/monitor/op':
            try:
                import moni_log as _ml
                try:
                    _ob = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _ob = {}
                if not isinstance(_ob, dict):
                    _ob = {}
                _ml.record_op(str(_ob.get('action') or '用户操作')[:120], str(_ob.get('detail') or '')[:500])
                send_json(self, 200, {'ok': True})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/monitor/export_report':
            try:
                import moni_log as _ml
                send_json(self, 200, _ml.export_report())
            except Exception as e:
                log('monitor export report err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': '生成报告失败：' + str(e)[:140]})
            return
        if path == '/api/pregen/sync':
            try:
                import pre_gen as _pg
                try:
                    _pb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _pb = {}
                if not isinstance(_pb, dict):
                    _pb = {}
                _pg_kw = {}
                if isinstance(_pb.get('visible'), bool):
                    _pg_kw['visible'] = _pb.get('visible')
                if isinstance(_pb.get('gaming'), bool):
                    _pg_kw['gaming'] = _pb.get('gaming')
                _pg.sync_queue(_pb.get('keys') or [], titles=_pb.get('titles') or {}, current_key=_pb.get('current_key'), **_pg_kw)
                send_json(self, 200, {'ok': True, 'pregen': _pg.pregen_status()})
            except Exception as e:
                log('pregen sync err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/pregen/control':
            try:
                import pre_gen as _pg
                try:
                    _pc = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _pc = {}
                if not isinstance(_pc, dict):
                    _pc = {}
                _pg.control(str(_pc.get('action') or ''), key=_pc.get('key'))
                send_json(self, 200, {'ok': True, 'pregen': _pg.pregen_status()})
            except Exception as e:
                log('pregen control err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/lyric/auto_cfg':
            try:
                import smart_lyric as _smart_lyric
                try:
                    _cb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _cb = {}
                if not isinstance(_cb, dict):
                    _cb = {}
                _new_cfg = _smart_lyric.set_cfg(_cb)
                if 'auto_pregen' in _cb:
                    try:
                        import pre_gen as _pg_cfg
                        _pg_cfg.control('resume' if _new_cfg.get('auto_pregen') else 'pause')
                    except Exception:
                        pass
                send_json(self, 200, _smart_lyric.get_cfg_payload())
            except Exception as e:
                log('smart auto_cfg post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120], 'cfg': {}, 'stats': {}})
            return
        if path == '/api/lyric/long_mix/start':
            try:
                import long_mix_api as _lmapi_start
                try:
                    _lb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _lb = {}
                if not isinstance(_lb, dict):
                    _lb = {}
                _key_lms = str(_lb.get('key') or '').strip()
                if not _key_lms:
                    send_json(self, 200, {'ok': False, 'key': '', 'started': False, 'already_running': False,
                                          'error': '缺少 key 参数'})
                    return
                _item_lms = find_item(_key_lms) or item_from_bvid(_key_lms)
                if not _item_lms:
                    send_json(self, 200, {'ok': False, 'key': _key_lms, 'started': False,
                                          'already_running': False, 'error': '未找到该视频信息'})
                    return
                _force_lms = (_lb.get('force') if isinstance(_lb.get('force'), bool)
                              else str(_lb.get('force') or '').lower() in ('1', 'true', 'yes'))
                _llm_lms = _lb.get('llm_assist')
                if _llm_lms is not None and not isinstance(_llm_lms, (bool, dict)):
                    _llm_lms = str(_llm_lms).strip().lower() in ('1', 'true', 'yes', 'on')
                _res_lms = _lmapi_start.start(_item_lms, force=bool(_force_lms), llm_assist=_llm_lms)
                send_json(self, 200, _res_lms)
            except Exception as e:
                log('long_mix start err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'key': '', 'started': False, 'already_running': False,
                                      'error': str(e)[:120]})
            return
        if path == '/api/lyric/bgm_rhythm':
            try:
                _bd_bg = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                import bgm_rhythm_lyric as _brl_api
                if 'enabled' in _bd_bg:
                    _brl_api.set_enabled(None if _bd_bg.get('enabled') is None else bool(_bd_bg.get('enabled')))
                send_json(self, 200, {'ok': True, 'enabled': _brl_api.is_enabled(), 'experimental': True})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/lyric/task/cancel':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                if not isinstance(body, dict):
                    body = {}
                import lyric_task_manager as _tm_c
                sw_to = str(body.get('switch_to') or body.get('new_key') or '').strip()
                prev_k = body.get('prev_key')
                reason_c = str(body.get('reason') or 'api_cancel')
                # 防御旧前端片段点「生成/重试」时并发发来的取消请求：生成按钮的打断统一由 force 入口处理，绝不在这里取消
                if reason_c in ('manual_smart_gen_click', 'manual_lyric_retry_click', 'manual_smart_gen', 'manual_lyric_retry') and not sw_to:
                    send_json(self, 200, {'ok': True, 'ignored': True, 'cancelled_keys': [],
                                          'reason': 'handled_by_force_smart_gen', 'ts': time.time()})
                    return
                if sw_to:
                    # 切歌取消只针对非新 key（switch_song 内部已 exclude 新 key）
                    out_c = _tm_c.switch_song(sw_to, prev_key=prev_k, reason=reason_c)
                else:
                    _ks = body.get('keys')
                    if _ks is None and body.get('key'):
                        _ks = [str(body.get('key'))]
                    out_c = _tm_c.cancel(
                        key=None, keys=_ks,
                        all_tasks=bool(body.get('all') or body.get('all_tasks')),
                        exclude_keys=body.get('exclude_keys') or None,
                        reason=reason_c)
                send_json(self, 200, _tm_c.normalize_cancel_payload(out_c))
            except Exception as e:
                log('lyric task cancel err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/lyric/task/refresh':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                if not isinstance(body, dict):
                    body = {}
                key = str(body.get('key') or '').strip()
                item = body.get('item') if isinstance(body.get('item'), dict) else None
                if not item and key:
                    item = find_item(key) or item_from_bvid(key)
                if not item and key:
                    item = {'key': key, 'bvid': key.split('#', 1)[0],
                            'title': str(body.get('title') or key), 'duration': float(body.get('duration') or 0)}
                if not item or not key:
                    send_json(self, 200, {'ok': False, 'error': '缺少有效 key 或曲目信息'})
                    return
                key = str(item.get('key') or key)
                item = dict(item)
                item['key'] = key
                import lyric_task_manager as _tm_rf
                import lyric_orchestrator as _orch_rf
                # 强制刷新：先作废并取消所有后台残留（含同 key 旧任务），再为当前曲开启新代次
                canc_out = _tm_rf.cancel(keys=None, all_tasks=True, reason='force_refresh')
                allow_asr = body.get('allow_local_asr')
                meta_rf = {
                    'allow_local_asr': allow_asr,
                    'asr_timeout': float(body.get('asr_timeout') or 60.0),
                    'cloud_asr_fallback': bool(body.get('cloud_asr_fallback', False)),
                }
                ctx_rf = _tm_rf.begin(key, kind='refresh', force_refresh=True, meta=meta_rf)
                is_async = bool(body.get('async')) or (body.get('sync') is False)

                def _do_refresh():
                    t_rf = time.time()
                    try:
                        with ctx_rf.use():
                            r_rf = _orch_rf.get_unified_lyrics(
                                item, force_refresh=True, task_ctx=ctx_rf,
                                allow_local_asr=bool(allow_asr),
                                async_asr=False, bgm_rhythm=body.get('bgm_rhythm'),
                                budget_sec=float(body.get('budget_sec') or (95.0 if allow_asr else 45.0)),
                                asr_timeout=float(body.get('asr_timeout') or 60.0),
                                write_cache=bool(body.get('write_cache', True)),
                                exclude_sources=body.get('exclude_sources') or None,
                                manual_override=True)
                        r_rf['cancel_prev_summary'] = {
                            'cancelled_keys': canc_out.get('cancelled_keys'),
                            'cancelled_tasks': canc_out.get('cancelled_tasks'),
                        }
                        r_rf['task_id'] = ctx_rf.task_id
                        return r_rf
                    except Exception as e:
                        return {'ok': False, 'key': key, 'error': '强制刷新异常：%s' % str(e)[:120],
                                'elapsed_sec': round(time.time() - t_rf, 2)}
                    finally:
                        _tm_rf.finish_task(ctx_rf)

                if is_async:
                    with _LYRIC_REFRESH_LOCK:
                        _LYRIC_REFRESH_JOBS[key] = {
                            'task_id': ctx_rf.task_id, 'state': 'running', 'key': key,
                            'started': ctx_rf.started, 'stage': '已打断上一首，正在识别当前歌曲…',
                        }

                    def _run_bg_rf():
                        r_bg = _do_refresh()
                        with _LYRIC_REFRESH_LOCK:
                            _LYRIC_REFRESH_JOBS[key] = {
                                'task_id': ctx_rf.task_id, 'key': key,
                                'state': ('cancelled' if r_bg.get('cancelled') else ('done' if r_bg.get('ok') else 'error')),
                                'finished': time.time(), 'result': r_bg,
                                'path_id': r_bg.get('path_id'), 'stage': ('已取消' if r_bg.get('cancelled') else r_rf_stage(r_bg)),
                            }

                    threading.Thread(target=_run_bg_rf, daemon=True, name='lyric-refresh-' + key[:12]).start()
                    send_json(self, 200, {
                        'ok': True, 'async': True, 'task_id': ctx_rf.task_id, 'key': key,
                        'smart_pending': True, 'refresh_started': True,
                        'message': '已打断上一首，正在识别当前歌曲…',
                        'cancelled_keys': canc_out.get('cancelled_keys'),
                        'occupancy_after': canc_out.get('occupancy_after'),
                    })
                else:
                    r_out = _do_refresh()
                    with _LYRIC_REFRESH_LOCK:
                        _LYRIC_REFRESH_JOBS[key] = {
                            'task_id': ctx_rf.task_id, 'key': key,
                            'state': ('cancelled' if r_out.get('cancelled') else ('done' if r_out.get('ok') else 'error')),
                            'finished': time.time(), 'path_id': r_out.get('path_id'),
                        }
                    r_out['refresh_sync'] = True
                    send_json(self, 200, r_out)
            except Exception as e:
                log('lyric task refresh err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/web_llm/qianwen_bridge':
            # W52：千问网页端桥控制（action: start|stop|status|login|test）——只操作本机 127.0.0.1:18300 与白名单脚本（qianwen_web_bridge.py 自身）
            try:
                try:
                    _wb_body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _wb_body = {}
                if not isinstance(_wb_body, dict):
                    _wb_body = {}
                import qianwen_web_bridge as _qwb
                send_json(self, 200, _qwb.bridge_action(_wb_body.get('action') or 'status'))
            except Exception as e:
                log('web_llm qianwen err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path == '/api/ai/route':
            # W56 唯一能力路由（POST，只读计算、无副作用）：{task, need_json, need_vision, lang, context_tokens, speed_pref, budget, allow_gateway}
            try:
                try:
                    _rt_body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _rt_body = {}
                if not isinstance(_rt_body, dict):
                    _rt_body = {}
                import capability_router_api as _w56cr
                send_json(self, 200, _w56cr.api_route(_rt_body))
            except Exception as e:
                log('w56 route err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path in ('/api/ai_ability/prefs', '/api/ai_ability/budget', '/api/ai_ability/model_action', '/api/ai_ability/benchmark',
                    '/api/ai_ability/deploy_recommended', '/api/ai_ability/test_all', '/api/ai_ability/recommend',
                    '/api/ai_ability/s5_action'):  # W69 S5：四小模型族切模型/一键启动/停止/同意下载/应用推荐/设档
            # AI 能力面板写接口：偏好保存 / 预算切换 / 模型动作(部署·卸载·测试) / 性能评测引导（均只操作本机配置与白名单自管服务）
            try:
                try:
                    _ab_body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _ab_body = {}
                if not isinstance(_ab_body, dict):
                    _ab_body = {}
                import ai_ability_api as _aiab
                if path == '/api/ai_ability/prefs':
                    send_json(self, 200, _aiab.update_prefs(_ab_body))
                elif path == '/api/ai_ability/budget':
                    send_json(self, 200, _aiab.set_budget(_ab_body.get('budget')))
                elif path == '/api/ai_ability/s5_action':
                    # W69 S5：{action: state|switch|start|stop|consent|apply_recommend|set_tier, id?, reasoning?, accept?, tier?}
                    send_json(self, 200, _aiab.s5_action(_ab_body))
                elif path == '/api/ai_ability/benchmark':
                    send_json(self, 200, _aiab.gateway_benchmark_action(_ab_body.get('action') or 'status'))
                elif path == '/api/ai_ability/deploy_recommended':
                    send_json(self, 200, _aiab.deploy_recommended(_ab_body))
                elif path == '/api/ai_ability/test_all':
                    send_json(self, 200, _aiab.test_all(_ab_body))
                elif path == '/api/ai_ability/recommend':
                    _ab_hw, _ab_net = _aiab._hw_net_snapshot()
                    send_json(self, 200, {'ok': True, 'recommend': _aiab.recommend_plan(_ab_hw, _ab_net, _aiab.load_prefs())})
                else:
                    send_json(self, 200, _aiab.model_action(_ab_body.get('id'), _ab_body.get('action')))
            except Exception as e:
                log('ai_ability post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:160]})
            return
        if path == '/api/lyric/llm_assist':
            # W39: 大模型找词/选句/填词/读音对齐（只读预览；不写 lyrics/ 缓存，候选缓存只落系统临时目录）
            try:
                try:
                    _lb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _lb = {}
                if not isinstance(_lb, dict):
                    _lb = {}
                _key_lb = str(_lb.get('key') or '').strip()
                if not _key_lb:
                    send_json(self, 200, {'ok': False, 'key': '', 'written': False, 'error': '缺少 key 参数'})
                    return
                _item_lb = find_item(_key_lb) or item_from_bvid(_key_lb)
                if not _item_lb:
                    send_json(self, 200, {'ok': False, 'key': _key_lb, 'written': False, 'error': '未找到该视频信息'})
                    return
                import llm_lyric_bridge as _llm_b2
                _prov_lb = str(_lb.get('provider') or '').strip() or None
                _res_lb = _llm_b2.run_for_item(_item_lb, provider=_prov_lb,
                                               refresh_candidates=bool(_lb.get('refresh')))
                _res_lb['key'] = _key_lb
                send_json(self, 200, _res_lb)
            except Exception as e:
                log('llm_assist err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'written': False, 'error': '内部错误: %s' % str(e)[:120]})
            return
        if path == '/api/lyric/smart_gen':
            try:
                import smart_lyric as _smart_lyric
                try:
                    _sb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _sb = {}
                if not isinstance(_sb, dict):
                    _sb = {}
                _key_sg = str(_sb.get('key') or '').strip()
                if not _key_sg:
                    send_json(self, 200, {'ok': False, 'key': '', 'started': False, 'already_running': False,
                                          'error': '缺少 key 参数'})
                    return
                _item_sg = find_item(_key_sg) or item_from_bvid(_key_sg)
                if not _item_sg:
                    send_json(self, 200, {'ok': False, 'key': _key_sg, 'started': False, 'already_running': False,
                                          'error': '未找到该视频信息'})
                    return
                _fast_sg = (_sb.get('fast') if isinstance(_sb.get('fast'), bool)
                            else str(_sb.get('fast') or '').lower() in ('1', 'true', 'yes'))
                _force_sg = (_sb.get('force') if isinstance(_sb.get('force'), bool)
                             else str(_sb.get('force') or '').lower() in ('1', 'true', 'yes'))
                # W26 统一一键生成主入口：普通单曲/混剪/长混剪/纯音乐全部走 lyric_orchestrator，
                # 启动来源与 smart_gen_status 查询严格绑定到同一统一任务（task_id），不再三模块各跑各的。
                import lyric_orchestrator as _orch_sg
                _al_sg = _sb.get('allow_local_asr')
                if _al_sg is None:
                    _al_sg = True
                _bg_sg = _sb.get('bgm_rhythm')
                if _bg_sg is not None and not isinstance(_bg_sg, bool):
                    _bg_sg = str(_bg_sg).lower() in ('1', 'true', 'yes')
                _opts_sg = dict(_sb.get('bgm_rhythm_opts') or {}) if isinstance(_sb.get('bgm_rhythm_opts'), dict) else None
                if _sb.get('cand_id') and _opts_sg is None:
                    _opts_sg = {'cand_id': str(_sb.get('cand_id'))}
                _res_sg = _orch_sg.start_unified_smart_job(
                    _item_sg, force=bool(_force_sg), allow_local_asr=_al_sg,
                    bgm_rhythm=_bg_sg, fast=bool(_fast_sg), bgm_rhythm_opts=_opts_sg,
                    manual_override=bool(_force_sg))
                # 跨硬件提示：无 NVIDIA/CUDA 时本地识别自动降级 CPU int8（速度较慢但功能完整），原词对轴/重打轴为纯 CPU
                try:
                    _dev_sg = _smart_lyric.asr_device_label()
                    _res_sg['device'] = _dev_sg
                    if _dev_sg != 'cuda':
                        _res_sg['device_note'] = ('当前无 NVIDIA/CUDA：本地识别自动降级 CPU int8（耗时更长但结果可正常生成）；'
                                                  '原词对轴/重打轴/包络对齐始终纯 CPU 运行')
                except Exception:
                    pass
                send_json(self, 200, _res_sg)
            except Exception as e:
                log('smart_gen post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'key': '', 'started': False, 'already_running': False,
                                      'error': str(e)[:120]})
            return
        if path in ('/api/sr_live/install', '/api/sr_live/render', '/api/sr_live/cancel'):
            try:
                import sr_live
                try:
                    _sb = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                except Exception:
                    _sb = {}
                if not isinstance(_sb, dict):
                    _sb = {}
                if path == '/api/sr_live/install':
                    send_json(self, 200, sr_live.start_install(_sb.get('model_id') or 'anime6b', force=bool(_sb.get('force'))))
                elif path == '/api/sr_live/render':
                    send_json(self, 200, sr_live.start_render(
                        _sb.get('key') or _sb.get('item') or _sb.get('bvid'),
                        seconds=_sb.get('seconds', 8), model_id=_sb.get('model_id') or 'anime6b',
                        start=_sb.get('start', 0), out_height=_sb.get('out_height', 1080),
                        fps=_sb.get('fps', 0), qn=_sb.get('qn', 0)))
                else:
                    send_json(self, 200, sr_live.cancel_render())
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path == '/api/ai_packs/install' or path == '/api/ai_packs/use':
            try:
                import ai_packs as _aip
                _bd = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                if not isinstance(_bd, dict):
                    _bd = {}
                _pid = str(_bd.get('id') or '').strip()
                if path.endswith('/install'):
                    send_json(self, 200, _aip.start_install(_pid))
                else:
                    send_json(self, 200, _aip.use_pack(_pid))
            except Exception as e:
                log('ai_packs post err:', traceback.format_exc()[-300:])
                send_json(self, 200, {'ok': False, 'error': str(e)[:150]})
            return
        if path.startswith('/api/asr/'):
            key = path[len('/api/asr/'):].strip('/')
            if key == 'setup/download':
                import asr_setup
                try:
                    data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                except Exception:
                    data = {}
                send_json(self, 200, asr_setup.start_download(force=bool(data.get('force'))))
                return
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            qs = urllib.parse.parse_qs(parsed.query)
            force = bool(data.get('force')) or (qs.get('force') or ['0'])[0] in ('1', 'true', 'yes')
            try:
                import asr as asrmod
                send_json(self, 200, asrmod.start(item.get('key') or key, force=force))
            except Exception as e:
                log('asr start error:', traceback.format_exc()[-400:])
                send_json(self, 200, {'ok': False, 'status': 'error', 'error': '本机识别启动出错：' + str(e)[:120]})
            return
        if path == '/api/interact':
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            key = str(data.get('key') or data.get('bvid') or '')
            item = find_item(key) or item_from_bvid(key) or ({'bvid': key} if key.startswith('BV') else None)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import interact
                res = interact.do_action(item, data.get('action') or '', data.get('value', 1), data.get('num', 1), data.get('like_it', True), data.get('folder_ids'))
                send_json(self, 200, res)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': '互动请求出错：' + str(e)[:120]})
            return
        if path.startswith('/api/karaoke/prepare/'):
            key = path[len('/api/karaoke/prepare/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            qs = urllib.parse.parse_qs(parsed.query)
            apref = data.get('audio') or (qs.get('audio') or ['auto'])[0]
            mpref = data.get('mv') or (qs.get('mv') or ['orig'])[0]
            try:
                import karaoke as krmod
                res = krmod.prepare(item, audio_pref=apref, mv_pref=mpref)
            except Exception as e:
                log('karaoke prepare error:', traceback.format_exc()[-500:])
                res = {'ok': False, 'error': 'K 歌准备出错：' + str(e)[:120]}
            send_json(self, 200, res)
            return
        if path.startswith('/api/karaoke/strip/'):
            key = path[len('/api/karaoke/strip/'):].strip('/')
            item = find_item(key) or item_from_bvid(key)
            if not item:
                send_json(self, 404, {'ok': False, 'error': '曲目不存在'})
                return
            try:
                import karaoke as krmod
                res = krmod.strip_vocals(item)
            except Exception as e:
                log('karaoke strip error:', traceback.format_exc()[-400:])
                res = {'ok': False, 'error': '消音失败：' + str(e)[:100]}
            send_json(self, 200, res)
            return
        if path == '/api/desktop_live/sync':
            try:
                import time as _time
                import wallpaper_live as wl
                body = json.loads(raw.decode('utf-8', 'replace') or '{}')
                if isinstance(body, dict):
                    # 增量合并：lines / fx 未变化时不随包发送，保留上次缓存的对应字段供壁纸随时拉取
                    cur = wl.FRAME.get('data') if isinstance(wl.FRAME.get('data'), dict) else {}
                    merged = dict(cur)
                    merged.update(body)
                    wl.FRAME['data'] = merged
                    wl.FRAME['ts'] = _time.time()
                send_json(self, 200, {'ok': True})
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:80]})
            return
        if path in ('/api/desktop_live/start', '/api/desktop_live/stop'):
            try:
                import wallpaper_live as wl
                if path.endswith('/stop'):
                    send_json(self, 200, wl.stop())
                else:
                    body = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                    scope = (body or {}).get('scope') or 'main'
                    port = int(getattr(self.server, 'server_port', 0) or 8766)
                    send_json(self, 200, wl.start(port=port, scope=scope))
            except Exception as e:
                send_json(self, 200, {'ok': False, 'active': False, 'error': str(e)[:120]})
            return
        if path == '/api/playlog':
            try:
                import playlog as plog
                body = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
                evs_pl = (body or {}).get('events') or []
                res = plog.record_events(evs_pl)
                try:
                    import moni_log as _ml
                    for _pe in evs_pl[:50]:
                        if not isinstance(_pe, dict) or str(_pe.get('act') or 'play') != 'play':
                            continue
                        _bk = str(_pe.get('bvid') or '').strip()
                        if _bk:
                            _ml.record_play(_bk, _pe.get('title') or _bk, extra='播放记录上报')
                except Exception:
                    pass
                send_json(self, 200, res)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/multi_p/state':
            try:
                body = json.loads(raw.decode('utf-8', 'replace') or '{}') if raw else {}
                res = _mp_update_state(body if isinstance(body, dict) else {})
                send_json(self, 200, res)
            except Exception as e:
                send_json(self, 200, {'ok': False, 'error': str(e)[:100]})
            return
        if path == '/api/local_playlists':
            try:
                body = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                body = {}
            if not isinstance(body, dict) or not isinstance(body.get('lists'), list):
                send_json(self, 400, {'ok': False, 'error': 'lists 必须是数组'})
                return
            try:
                saved = save_local_playlists(body['lists'])
                send_json(self, 200, {'ok': True, 'count': len(saved)})
            except Exception as e:
                log('save_local_playlists failed:', traceback.format_exc()[-400:])
                send_json(self, 500, {'ok': False, 'error': str(e)[:120]})
            return
        if path == '/api/profiles/sync':
            try:
                import profiles as pfmod
                res = pfmod.sync_history_and_watchlater(STATE.get('mid'))
            except Exception as e:
                res = {'ok': False, 'error': str(e)[:120]}
            send_json(self, 200, res)
            return
        if path == '/api/profiles/use':
            try:
                data = json.loads(raw.decode('utf-8', 'replace')) if raw else {}
            except Exception:
                data = {}
            target_mid = int(data.get('mid') or 0)
            try:
                import profiles as pfmod
                with LOCK:
                    cur_mid = int(STATE.get('mid') or 0)
                if not target_mid:
                    send_json(self, 400, {'ok': False, 'error': '缺少账号 mid'})
                    return
                if cur_mid and cur_mid != target_mid:
                    pfmod.save_current_state(force=True)
                    pfmod.save_cookie_for(cur_mid, load_cookie())
                if target_mid == cur_mid and STATE.get('authed'):
                    send_json(self, 200, {'ok': True, 'mode': 'already', 'uname': STATE.get('uname') or ''})
                    return
                ck = pfmod.load_cookie_for(target_mid)
                valid_ck = False
                if ck:
                    op, _ = build_opener(ck)
                    nav = jget(op, 'https://api.bilibili.com/x/web-interface/nav', retries=1)
                    nd = nav.get('data') or {}
                    if nav.get('code') == 0 and nd.get('isLogin') and int(nd.get('mid') or 0) == target_mid:
                        valid_ck = True
                        save_cookie(ck)
                        with LOCK:
                            STATE['authed'] = True
                            STATE['face'] = nd.get('face') or ''
                if not pfmod.load_local_into_state(target_mid):
                    send_json(self, 200, {'ok': False, 'need_login': True, 'error': '该账号还没有本地歌单资料，请先登录一次让它保存'})
                    return
                save_library()
                if valid_ck:
                    pfmod.maybe_auto_sync_background(target_mid)
                    send_json(self, 200, {'ok': True, 'mode': 'full', 'uname': STATE.get('uname') or ''})
                else:
                    with LOCK:
                        STATE['authed'] = False
                    send_json(self, 200, {'ok': True, 'mode': 'local_only', 'need_login': True, 'uname': STATE.get('uname') or ''})
            except Exception as e:
                log('profiles use failed:', repr(e)[:120])
                send_json(self, 200, {'ok': False, 'error': '切换资料架失败：' + str(e)[:100]})
            return
        if path == '/api/clear_cookie':
            HARVEST_STOP.set()
            try:
                import profiles as pfmod
                pfmod.save_current_state(force=True)
                with LOCK:
                    cm = int(STATE.get('mid') or 0)
                if cm:
                    pfmod.save_cookie_for(cm, load_cookie())
            except Exception:
                pass
            try:
                os.remove(COOKIE_PATH)
            except FileNotFoundError:
                pass
            with LOCK:
                STATE['authed'] = False
            send_json(self, 200, {'ok': True})
            return
        send_json(self, 404, {'error': 'not found'})


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _relaunch_detached():
    """Windows 上以“完全脱离控制台”的方式重新拉起自己（仅源码模式默认使用，EXE 直接原地运行）。"""
    if os.name != 'nt' or os.environ.get('BM_DETACHED') == '1' or paths.IS_FROZEN or os.environ.get('BM_PORT'):
        return False
    try:
        env = dict(os.environ)
        env['BM_DETACHED'] = '1'
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        CREATE_BREAKAWAY_FROM_JOB = 0x01000000
        cur = sys.executable
        pyw = os.path.join(os.path.dirname(cur), 'pythonw.exe')
        exe = pyw if os.path.exists(pyw) else cur
        args = [exe, '-X', 'utf8', os.path.join(BASE, 'app.py')]
        kw = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                  cwd=BASE, env=env, close_fds=True)
        flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        try:
            subprocess.Popen(args, creationflags=flags | CREATE_BREAKAWAY_FROM_JOB, **kw)
        except Exception:
            subprocess.Popen(args, creationflags=flags, **kw)
        return True
    except Exception:
        return False


def _free_port():
    s = socket.socket()
    try:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]
    finally:
        s.close()



_SINGLE_MUTEX = None


def _single_instance_acquire():
    """Windows 命名互斥量：同一登录会话内只允许运行一个播放器服务进程。
    返回 (is_first, existing_port)。若已有实例在运行，则返回 (False, 端口)。"""
    global _SINGLE_MUTEX
    if os.name != 'nt':
        return True, 0
    try:
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.windll.kernel32
        kernel.CreateMutexW.restype = wintypes.HANDLE
        kernel.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel.GetLastError.restype = wintypes.DWORD
        _BS = chr(92)
        name = 'Local' + _BS + 'BiliMusicPlayer_SingleInstance_v1'
        h = kernel.CreateMutexW(None, False, name)
        _SINGLE_MUTEX = h
        ERR_ALREADY_EXISTS = 183
        if h and kernel.GetLastError() == ERR_ALREADY_EXISTS:
            # 已有实例：探测它的端口（配置端口优先，其次 port.txt）
            for cand in _single_ports():
                try:
                    s0 = socket.socket(); s0.settimeout(0.35)
                    if s0.connect_ex(('127.0.0.1', cand)) == 0:
                        s0.close()
                        return False, cand
                    s0.close()
                except Exception:
                    pass
            return False, 0
        return True, 0
    except Exception:
        return True, 0


def _single_ports():
    out = []
    try:
        out.append(int(paths.get_server_cfg().get('port') or DEFAULT_PORT))
    except Exception:
        out.append(DEFAULT_PORT)
    try:
        with open(PORT_FILE, 'r', encoding='utf-8') as f:
            v = int((f.read() or '').strip())
            if v not in out:
                out.append(v)
    except Exception:
        pass
    return out


def _single_instance_open_existing(port):
    """已有实例：打开它的页面并结束本次启动（不重新起服务、不重复解码/播放）。"""
    try:
        if port:
            try:
                urllib.request.urlopen('http://127.0.0.1:%d/api/ping' % port, timeout=1.0).read()
            except Exception:
                pass
            import webbrowser
            webbrowser.open('http://127.0.0.1:%d/' % port)
            log('single-instance: already running on port', port, '-> open existing page')
        else:
            log('single-instance: another instance holds the lock (port unknown)')
    except Exception:
        pass

def main():
    if '--rtx-vsr-ctl' in sys.argv:
        rtx_video._worker_run()
        os._exit(0)
    if '--bm-asr-worker' in sys.argv:
        import asr_sub
        rc = asr_sub.main()
        os._exit(int(rc or 0))
    if '--bm-asr-pip' in sys.argv:
        # 打包后的 EXE 自身不带 pip 包，但可用外置解压好的 pip 引导目录执行安装（用于按需部署本地识别组件）
        _i = sys.argv.index('--bm-asr-pip')
        _bdir = sys.argv[_i + 1]
        sys.path.insert(0, _bdir)
        from pip._internal.cli.main import main as _pip_main
        sys.argv = ['pip'] + sys.argv[_i + 2:]
        os._exit(int(_pip_main() or 0))
    if '--bm-asr-anchor' in sys.argv:
        # 打包 EXE 重入本地 ASR 锚点/逐字识别子进程：不取单实例锁、不启动 HTTP 服务，跑完立即退出
        _i = sys.argv.index('--bm-asr-anchor')
        _args = list(sys.argv[_i + 1:])
        _out_p = _args[0] if _args else ''
        if _out_p:
            try:
                if os.path.isfile(_out_p):
                    os.remove(_out_p)
            except Exception:
                pass
        _rc = 0
        try:
            try:
                import asr_worker
                asr_worker.setup_runtime_paths()
            except Exception:
                pass
            try:
                import asr_setup
                _pkd = asr_setup.pkgs_dir()
                if _pkd and os.path.isdir(_pkd):
                    if _pkd in sys.path:
                        sys.path.remove(_pkd)
                    sys.path.insert(0, _pkd)
                    for _sub in ('', 'ctranslate2', 'av'):
                        _dp = os.path.join(_pkd, _sub) if _sub else _pkd
                        if os.path.isdir(_dp):
                            try:
                                os.add_dll_directory(_dp)
                            except Exception:
                                pass
            except Exception:
                pass
            sys.argv = ['asr_anchor.py'] + _args
            import asr_anchor
            _rc = int(asr_anchor.main() or 0)
        except Exception as _e:
            _rc = 1
            try:
                sys.stderr.write('[bm-asr-anchor] failed: %r\n' % _e)
            except Exception:
                pass
        if _out_p and not os.path.isfile(_out_p):
            try:
                _tmp_j = '%s.tmp.%d' % (_out_p, os.getpid())
                with open(_tmp_j, 'w', encoding='utf-8') as _wf:
                    json.dump({'ok': False, 'error': '本地识别子进程异常退出，未生成结果（code=%s）' % _rc},
                              _wf, ensure_ascii=False)
                os.replace(_tmp_j, _out_p)
            except Exception:
                pass
        os._exit(0 if (_out_p and os.path.isfile(_out_p)) else max(1, _rc))
    if os.environ.get('BM_SELFTEST') == '1':
        out = {}
        for k, fn in [('player', 'player.html'), ('wp', 'wallpaper_live.html'), ('s2t', 's2t.json'),
                      ('dict', 'phonetics_cmudict.txt.gz'), ('ffmpeg', 'ffmpeg.exe'), ('paths_py', 'paths.py'),
                      ('asr_worker', 'asr_worker.py'), ('asr_watch', 'asr_watch.py')]:
            out[k] = os.path.isfile(paths.resource_path(fn))
        try:
            import asr_setup as _as
            out['asr_model'] = _as.is_model_ready()
            out['asr_optional'] = True
        except Exception:
            out['asr_model'] = False
        try:
            import segno
            from Crypto.Cipher import AES
            AES.new(b'0' * 16, AES.MODE_ECB)
            import phonetics as _ph
            out['crypto_segno'] = True
            out['phonetics_dict'] = os.path.isfile(_ph.DICT_GZ)
            out['version'] = APP_VERSION
        except Exception as e:
            out['crypto_segno'] = repr(e)
        for _m in ('ai_packs', 'perf_tasks', 'asr_anchor', 'hw_policy', 'sr_live'):
            try:
                __import__(_m)
                out[_m] = True
            except Exception:
                out[_m] = False
        print('BM_SELFTEST ' + json.dumps(out, ensure_ascii=False), flush=True)
        return
    # 单实例守护：同一时间只运行一个服务（重复双击不会再起第二个解码/播放源）
    if os.environ.get('BM_NO_SINGLE') != '1':
        _first, _old_port = _single_instance_acquire()
        if not _first:
            _single_instance_open_existing(_old_port)
            try:
                if not paths.IS_FROZEN:
                    return
            except Exception:
                pass
            return
    load_library()
    scfg = paths.get_server_cfg()
    env_port = (os.environ.get('BM_PORT') or '').strip()
    auto_free = bool(scfg.get('auto_free_port', True))
    lan_enabled = bool(scfg.get('lan_enabled', True))
    open_browser_cfg = bool(scfg.get('open_browser', True))
    bind_host = '0.0.0.0' if lan_enabled else '127.0.0.1'
    port = int(scfg.get('port') or DEFAULT_PORT)
    if env_port:
        try:
            port = max(1, min(65535, int(env_port)))
        except Exception:
            port = int(scfg.get('port') or DEFAULT_PORT)
    should_open = (open_browser_cfg or os.environ.get('BM_OPEN_BROWSER') == '1') and os.environ.get('BM_NO_BROWSER') != '1'
    # 已有实例在运行：开启自动换端口（或指定了 BM_PORT / 打包版）时换空闲端口；关闭自动换端口则明确报错退出
    try:
        s = socket.socket()
        s.settimeout(0.6)
        alive = s.connect_ex(('127.0.0.1', port)) == 0
        s.close()
        if alive:
            is_new_backend = False
            try:
                with urllib.request.urlopen('http://127.0.0.1:%d/api/storage_paths' % port, timeout=1.2) as _r:
                    is_new_backend = (_r.status == 200)
            except Exception:
                is_new_backend = False
            if auto_free and (env_port or paths.IS_FROZEN or not is_new_backend):
                new_port = _free_port()
                log('port busy (%s), fallback to free port %d' % ('BM_PORT' if env_port else ('frozen' if paths.IS_FROZEN else 'old backend'), new_port))
                port = new_port
            elif not env_port and not paths.IS_FROZEN and is_new_backend:
                log('already running on port', port)
                if should_open:
                    try:
                        import webbrowser
                        webbrowser.open('http://127.0.0.1:%d/' % port)
                    except Exception:
                        pass
                return
            else:
                msg = '端口 %d 已被占用，且设置中关闭了「自动换空闲端口」，本次启动已退出。请改端口或开启自动换端口后再启动。' % port
                log(msg)
                print('==================================================', flush=True)
                print('  启动失败：' + msg, flush=True)
                print('  修改配置文件: ' + paths.BOOT_FILE, flush=True)
                print('==================================================', flush=True)
                try:
                    time.sleep(8)
                except Exception:
                    pass
                return
    except Exception:
        pass
    # 以脱离控制台的守护方式重新拉起自己（新进程会重新走到这里，但带 BM_DETACHED=1 不会递归）
    if _relaunch_detached():
        return
    try:
        httpd = Server((bind_host, port), Handler)
    except OSError as e:
        if not auto_free:
            log('cannot bind %s:%d (auto_free_port off): %r' % (bind_host, port, e))
            print('启动失败：端口 %d 绑定失败（%s），且已关闭自动换端口。' % (port, str(e)[:60]), flush=True)
            time.sleep(8)
            return
        log('port %d busy, trying free port: %r' % (port, e))
        port = _free_port()
        try:
            httpd = Server((bind_host, port), Handler)
        except OSError as e2:
            log('cannot bind server port: %r' % (e2,))
            return
    globals()['_RUN_PORT'] = int(port)
    globals()['_RUN_HOST'] = bind_host
    if not paths.IS_FROZEN:
        try:
            with open(PORT_FILE, 'w', encoding='utf-8') as f:
                f.write(str(port))
        except Exception:
            pass
    log('B站音乐播放器已启动: http://127.0.0.1:%d/ (bind %s)' % (port, bind_host))
    try:
        if lan_enabled:
            for _u in share_info().get('urls') or []:
                log('  手机/局域网访问: ' + _u)
        else:
            log('  局域网访问已关闭，仅本机 127.0.0.1 可访问')
    except Exception:
        pass

    # 启动时：如果本地曲库里有未识别的曲目，后台续跑；如果没曲库但有 cookie 且未导入，自动导入
    with LOCK:
        need_enrich = any(is_valid(it) and not it.get('enriched') and it.get('bvid')
                          for it in STATE['items'])
        has_items = bool(STATE['items'])
    if os.environ.get('BM_NO_HARVEST') == '1':
        pass
    elif need_enrich:
        start_enrich_bg()
    elif not has_items:
        ck = load_cookie()
        if ck:
            start_import(ck)
    if os.environ.get('BM_NO_HARVEST') != '1' and not (load_cookie() or '').upper().count('SESSDATA='):
        start_browser_harvest_watch()
    try:
        import rec as recmod
        recmod.start_scheduler()
    except Exception:
        log('rec init error:', traceback.format_exc()[-400:])
    try:
        # 电脑性能保护：启动轻量守护采样线程（默认启用，仅每 5 秒采样一次，不阻塞主服务）
        import perf_guard as _pgd
        _pgd.ensure_started()
    except Exception:
        log('perf_guard init error:', traceback.format_exc()[-300:])
    try:
        # W93D 懒加载：非驻留本地模型「闲置自动卸载」守护（默认 20 分钟闲置回收，只管理本模块拉起的进程；
        # 18205/18206 常驻 1B/1.7B 与 8091 网关永不触碰；lazy_model_cfg.json 可关闭）
        import model_auto_tier as _mat
        _mat.ensure_reaper_started()
    except Exception:
        log('model lazy reaper init error:', traceback.format_exc()[-300:])

    # 本机识别已改为可选后置组件：不再在启动后自动预热 Whisper（避免后台偷跑占满 CPU / 下载本地模型）。
    # 在线云字幕队列预生成由前端根据「云字幕 · 队列预生成」配置调用 /api/cloud_asr/prefetch 触发。
    if paths.IS_FROZEN or env_port:
        try:
            print('==================================================', flush=True)
            print('  弹幕唱K社播放器已启动（v%s）' % APP_VERSION, flush=True)
            print('  浏览器访问: http://127.0.0.1:%d/' % port, flush=True)
            if lan_enabled:
                for _u in share_info().get('urls') or []:
                    print('  手机/局域网访问: ' + _u, flush=True)
            else:
                print('  手机/局域网访问: 已关闭（仅本机可访问）', flush=True)
            print('  监听设置: 端口 %d | 自动换端口 %s | 局域网 %s | 自动开浏览器 %s' % (
                int(scfg.get('port') or DEFAULT_PORT),
                '开' if auto_free else '关', '开' if lan_enabled else '关', '开' if open_browser_cfg else '关'), flush=True)
            print('  参数配置文件: %s（可在「设置 → 启动与网络参数」里调整，重启生效）' % paths.BOOT_FILE, flush=True)
            print('  数据保存位置: %s' % paths.root_dir(), flush=True)
            print('  关闭本窗口即退出播放器', flush=True)
            print('==================================================', flush=True)
        except Exception:
            pass
    if should_open:
        def _open_ui():
            try:
                import webbrowser
                webbrowser.open('http://127.0.0.1:%d/' % port)
            except Exception:
                pass
        threading.Timer(1.0, _open_ui).start()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
