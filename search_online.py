#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 站在线搜索：联想词、相关视频、UP 主、UP 主投稿列表（只读接口，带短缓存与并发）。"""
import html
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor

import comments
import interact

_CACHE = {}
_LOCK = threading.RLock()


def _cache_get(key, ttl):
    with _LOCK:
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
    return None


def _cache_put(key, val):
    with _LOCK:
        if len(_CACHE) > 300:
            now = time.time()
            for k in [k for k, v in _CACHE.items() if now - v[0] > 120]:
                _CACHE.pop(k, None)
        _CACHE[key] = (time.time(), val)


def _clean(s):
    s = html.unescape(str(s or ''))
    s = re.sub(r'<[^>]+>', '', s)
    return s.strip()


def _url(u):
    u = str(u or '').strip()
    if u.startswith('//'):
        return 'https:' + u
    if u.startswith('http://'):
        return 'https://' + u[7:]
    return u


def _dur(v):
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v or '').strip()
    if s.isdigit():
        return int(s)
    parts = s.split(':')
    try:
        nums = [int(x) for x in parts]
    except Exception:
        return 0
    out = 0
    for n in nums:
        out = out * 60 + n
    return out


def suggest(term):
    term = str(term or '').strip()[:80]
    if not term:
        return {'ok': True, 'suggest': []}
    ck = 'sug:' + term.lower()
    cached = _cache_get(ck, 90)
    if cached is not None:
        return cached
    u = 'https://s.search.bilibili.com/main/suggest?' + urllib.parse.urlencode({'term': term, 'main_ver': 'v3', 'highlight': ''})
    try:
        j = comments._http(u, ref='https://search.bilibili.com/', timeout=10)
        tags = (j.get('result') or {}).get('tag') if isinstance(j.get('result'), dict) else None
        tags = tags or (j.get('data') or {}).get('tag') or j.get('tag') or (j.get('result') if isinstance(j.get('result'), list) else [])
        if not isinstance(tags, list):
            tags = []
        out, seen = [], set()
        for t in tags:
            v = _clean(t.get('value') or t.get('term') or t.get('name'))
            if v and v.lower() not in seen:
                seen.add(v.lower())
                out.append(v)
            if len(out) >= 10:
                break
        res = {'ok': True, 'suggest': out}
        _cache_put(ck, res)
        return res
    except Exception as e:
        return {'ok': False, 'suggest': [], 'error': str(e)[:100]}


def _norm_video(r):
    bvid = str(r.get('bvid') or '')
    if not bvid:
        return None
    try:
        tid = int(r.get('typeid') or 0)
    except Exception:
        tid = 0
    tname = str(r.get('typename') or '').strip()
    tag = str(r.get('tag') or '').strip()
    dur = _dur(r.get('duration') if r.get('duration') is not None else r.get('length'))
    cat, cat_ext, mkind = 'online', False, ''
    try:
        import music_detect as md
        mres = md.score_music({'tid': tid, 'tname': tname, 'title': _clean(r.get('title')), 'tag': tag, 'duration': dur})
        if mres['is_music']:
            cat, cat_ext = 'music', bool(mres['ext'])
        elif mres['is_likely']:
            cat = 'likely'
        mkind = mres.get('kind') or ''
    except Exception:
        pass
    return {
        'bvid': bvid,
        'key': bvid,
        'aid': int(r.get('aid') or 0),
        'title': _clean(r.get('title')),
        'upper': _clean(r.get('author') or r.get('upper')),
        'mid': int(r.get('mid') or 0),
        'cover': _url(r.get('pic')),
        'duration': dur,
        'play': int(r.get('play') or 0) if str(r.get('play') or '0').isdigit() else 0,
        'pubdate': int(r.get('pubdate') or r.get('created') or 0),
        'tid': tid, 'tname': tname, 'tag': tag,
        'cat': cat, 'cat_ext': cat_ext, 'music_kind': mkind,
        'online': True,
    }


def _video_page(q, page, ps=24):
    u = 'https://api.bilibili.com/x/web-interface/search/type?' + urllib.parse.urlencode({
        'search_type': 'video', 'keyword': q, 'page': page, 'page_size': ps,
    })
    j = comments._http(u, ref='https://search.bilibili.com/all?keyword=' + urllib.parse.quote(q), timeout=14)
    if j.get('code') != 0:
        raise RuntimeError('%s (%s)' % (j.get('message') or '搜索失败', j.get('code')))
    d = j.get('data') or {}
    items = []
    for r in (d.get('result') or []):
        it = _norm_video(r)
        if it:
            items.append(it)
    return items, int(d.get('numResults') or len(items))


def _user_page(q):
    u = 'https://api.bilibili.com/x/web-interface/search/type?' + urllib.parse.urlencode({
        'search_type': 'bili_user', 'keyword': q, 'page': 1,
    })
    j = comments._http(u, ref='https://search.bilibili.com/upuser?keyword=' + urllib.parse.quote(q), timeout=14)
    if j.get('code') != 0:
        return []
    res = (j.get('data') or {}).get('result') or []
    out = []
    for r in res[:10]:
        out.append({
            'mid': int(r.get('mid') or 0),
            'uname': _clean(r.get('uname')),
            'face': _url(r.get('upic')),
            'fans': int(r.get('fans') or 0),
            'videos': int(r.get('videos') or 0),
            'usign': str(r.get('usign') or '')[:80],
        })
    return out


def search_all(q, page=1):
    q = str(q or '').strip()[:80]
    if not q:
        return {'ok': False, 'error': '请输入搜索关键词'}
    try:
        page = max(1, min(20, int(page or 1)))
    except Exception:
        page = 1
    ck = 'all:%s:%d' % (q.lower(), page)
    cached = _cache_get(ck, 120)
    if cached is not None:
        return cached

    def _sug():
        return suggest(q).get('suggest') or []

    def _vid():
        return _video_page(q, page, 24)

    def _usr():
        return _user_page(q) if page == 1 else []

    sug, videos, ups, errs, num_total = [], [], [], [], 0
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = [('suggest', ex.submit(_sug)), ('videos', ex.submit(_vid)), ('ups', ex.submit(_usr))]
        for name, f in futs:
            try:
                v = f.result()
                if name == 'suggest':
                    sug = v
                elif name == 'videos':
                    videos, num_total = v
                else:
                    ups = v
            except Exception as e:
                errs.append('%s: %s' % (name, str(e)[:80]))
    if errs and not videos:
        return {'ok': False, 'error': 'B 站搜索暂时失败：' + '; '.join(errs)[:120]}
    out = {
        'ok': True,
        'q': q,
        'page': page,
        'numResults': num_total,
        'suggest': sug,
        'videos': videos,
        'ups': ups,
        'errors': errs,
    }
    _cache_put(ck, out)
    return out


def keyword_playlist_videos(q, pages=2, listen_gate=False):
    q = str(q or '').strip()[:80]
    pages = max(1, min(4, int(pages or 2)))
    if not q:
        return {'ok': False, 'error': '关键词为空'}
    ck = 'kwpl:%s:%d%s' % (q.lower(), pages, ':listen' if listen_gate else '')
    cached = _cache_get(ck, 180)
    if cached is not None:
        return cached
    items, seen, errs, total = [], set(), [], 0
    with ThreadPoolExecutor(max_workers=min(4, pages)) as ex:
        futs = {ex.submit(_video_page, q, p, 50): p for p in range(1, pages + 1)}
        results = []
        for f, p in futs.items():
            try:
                lst, tot = f.result()
                results.append((p, lst, tot))
            except Exception as e:
                errs.append(str(e)[:60])
        for _, lst, tot in sorted(results, key=lambda x: x[0]):
            total = max(total, tot)
            for it in lst:
                if it['bvid'] not in seen:
                    seen.add(it['bvid'])
                    items.append(it)
    if listen_gate and items:
        try:
            import listening_suitability as _ls_lg
            items, _dropped_lg = _ls_lg.filter_auto(items, entry='theme_playlist')
        except Exception:
            _dropped_lg = []
    if not items:
        return {'ok': False, 'error': '没有找到相关视频' + (('（' + errs[0] + '）') if errs else '')}
    res = {'ok': True, 'keyword': q, 'numResults': total, 'items': items}
    _cache_put(ck, res)
    return res


def _space_page(mid, page, ps):
    params = interact._wbi_sign({'mid': int(mid), 'ps': ps, 'pn': int(page)})
    u = 'https://api.bilibili.com/x/space/wbi/arc/search?' + urllib.parse.urlencode(params)
    j = comments._http(u, ref='https://space.bilibili.com/%d/video' % int(mid), timeout=14)
    if j.get('code') != 0:
        raise RuntimeError('%s (%s)' % (j.get('message') or '获取失败', j.get('code')))
    d = j.get('data') or {}
    page_info = d.get('page') or {}
    out = []
    for r in ((d.get('list') or {}).get('vlist') or []):
        it = _norm_video(r)
        if it:
            out.append(it)
    return out, int(page_info.get('count') or 0)


def up_videos(mid, pages=1, uname=''):
    try:
        mid = int(mid or 0)
    except Exception:
        mid = 0
    pages = max(1, min(4, int(pages or 1)))
    if not mid:
        return {'ok': False, 'error': '缺少 UP 主 mid'}
    ck = 'up:%d:%d' % (mid, pages)
    cached = _cache_get(ck, 180)
    if cached is not None:
        return cached
    items, seen, count = [], set(), 0
    err_msg = ''
    try:
        with ThreadPoolExecutor(max_workers=min(4, pages)) as ex:
            futs = {ex.submit(_space_page, mid, p, 50): p for p in range(1, pages + 1)}
            results = []
            for f, p in futs.items():
                try:
                    results.append((p,) + f.result())
                except Exception as e:
                    err_msg = str(e)[:80]
            for _, lst, cnt in sorted(results, key=lambda x: x[0]):
                count = max(count, cnt)
                for it in lst:
                    if it['bvid'] not in seen:
                        seen.add(it['bvid'])
                        items.append(it)
    except Exception as e:
        err_msg = str(e)[:80]

    # WBI 投稿接口风控失败时，用搜索接口按 mid+昵称 兜底
    if not items and uname:
        try:
            lst, tot = _video_page(str(uname), 1, 50)
            mid_videos = [it for it in lst if int(it.get('mid') or 0) == mid]
            for it in (mid_videos or lst[:20]):
                if it['bvid'] not in seen:
                    seen.add(it['bvid'])
                    items.append(it)
            count = count or tot
        except Exception as e:
            err_msg = (err_msg + ' / ' + str(e)[:60]).strip(' /')

    if not items:
        return {'ok': False, 'error': '拉取该 UP 主投稿失败：' + (err_msg or '暂无公开投稿')}
    for it in items:
        if not it.get('upper'):
            it['upper'] = uname or ('UP ' + str(mid))
    res = {'ok': True, 'mid': mid, 'uname': uname, 'count': count or len(items), 'items': items}
    _cache_put(ck, res)
    return res
