#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频互动数据与一键三连（播放量 / 正在看 / 点赞 / 投币 / 收藏）。"""
import time
import json
import hashlib
import urllib.parse
import urllib.request

_STAT_CACHE = {}
_CACHE_TTL = 25
_MIXIN_CACHE = {'key': '', 'at': 0}
_FOLDER_CACHE = {'mid': '', 'fid': None, 'at': 0}
_VIEW_CACHE = {}

# B站 WBI 混淆索引表（固定 64 项）
_WBI_TAB = [
    46, 47, 18, 2, 53, 8, 23, 32, 15, 50, 10, 31, 58, 3, 45, 35, 27, 43, 5, 49,
    33, 9, 42, 19, 29, 28, 14, 39, 12, 38, 41, 13, 37, 48, 7, 16, 24, 55, 40,
    61, 26, 17, 34, 44, 57, 1, 29, 21, 52, 20, 11, 62, 30, 59, 25, 36, 54, 6,
    22, 51, 4, 56, 0, 60, 63
]


def _app():
    import app
    return app


def _cookies_str():
    A = _app()
    try:
        return A.full_cookie()
    except Exception:
        return A.load_cookie() or ''


def _csrf():
    for seg in _cookies_str().split(';'):
        if '=' in seg:
            k, v = seg.strip().split('=', 1)
            if k == 'bili_jct':
                return v
    return ''


def _mid():
    for seg in _cookies_str().split(';'):
        if '=' in seg:
            k, v = seg.strip().split('=', 1)
            if k == 'DedeUserID' and v.isdigit():
                return int(v)
    return 0


def _headers(referer='https://www.bilibili.com/'):
    A = _app()
    return {
        'User-Agent': getattr(A, 'UA', 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124.0 Safari/537.36'),
        'Referer': referer,
        'Origin': 'https://www.bilibili.com',
        'Cookie': _cookies_str(),
        'Accept': 'application/json, text/plain, */*',
    }


def _opener():
    A = _app()
    op, _jar = A.build_opener(_cookies_str())
    return op


def _get_json(url, referer='https://www.bilibili.com/', timeout=8):
    h = _headers(referer)
    h['Accept-Language'] = 'zh-CN,zh;q=0.9'
    req = urllib.request.Request(url, headers=h)
    with _opener().open(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))


def _post_form(url, params, wbi=False, referer='https://www.bilibili.com/', timeout=12):
    params = dict(params)
    csrf = _csrf()
    if csrf:
        params['csrf'] = csrf
    if wbi:
        params = _wbi_sign(params)
    body = urllib.parse.urlencode(params).encode('utf-8')
    req = urllib.request.Request(url, data=body, headers=_headers(referer), method='POST')
    req.add_header('Content-Type', 'application/x-www-form-urlencoded')
    with _opener().open(req, timeout=timeout) as r:
        j = json.loads(r.read().decode('utf-8', 'replace'))
    if isinstance(j, dict) and j.get('code') not in (0, None):
        raise RuntimeError(j.get('message') or ('B站返回错误码 ' + str(j.get('code'))))
    return j


def _mixin_key():
    now = time.time()
    if _MIXIN_CACHE['key'] and now - _MIXIN_CACHE['at'] < 6 * 3600:
        return _MIXIN_CACHE['key']
    j = _get_json('https://api.bilibili.com/x/web-interface/nav', timeout=8)
    wbi = ((j.get('data') or {}).get('wbi_img') or {})
    img = (wbi.get('img_url') or '').rsplit('/', 1)[-1].split('.')[0]
    sub = (wbi.get('sub_url') or '').rsplit('/', 1)[-1].split('.')[0]
    if not img or not sub:
        raise RuntimeError('无法获取 WBI 密钥（可能未登录 Cookie 失效）')
    raw = img + sub
    key = ''.join(raw[i] for i in _WBI_TAB)[:32]
    _MIXIN_CACHE['key'] = key
    _MIXIN_CACHE['at'] = now
    return key


def _wbi_sign(params):
    p = dict(params)
    p['wts'] = int(time.time())
    # 清理非法字符（B站规则：过滤 !'()* ）
    clean = {}
    for k in sorted(p.keys()):
        v = p[k]
        clean[k] = ''.join(ch for ch in str(v) if ch not in "!'()*")
    q = urllib.parse.urlencode(clean)
    clean['w_rid'] = hashlib.md5((q + _mixin_key()).encode('utf-8')).hexdigest()
    return clean


def _get_view(bvid):
    bvid = bvid or ''
    now = time.time()
    c = _VIEW_CACHE.get(bvid)
    if c and now - c[0] < 30:
        return c[1]
    j = _get_json('https://api.bilibili.com/x/web-interface/view?bvid=' + urllib.parse.quote(bvid), 'https://www.bilibili.com/video/' + bvid, timeout=10)
    if not isinstance(j, dict) or j.get('code') != 0:
        raise RuntimeError((j or {}).get('message') or 'B站视频信息获取失败')
    d = j.get('data') or {}
    _VIEW_CACHE[bvid] = (now, d)
    if len(_VIEW_CACHE) > 200:
        for k in list(_VIEW_CACHE.keys())[:80]:
            _VIEW_CACHE.pop(k, None)
    return d


def resolve_ids(item):
    bvid = (item or {}).get('bvid') or ''
    aid = int((item or {}).get('aid') or 0)
    cid = (item or {}).get('cid') or None
    vd = {}
    if bvid and (not aid or not cid):
        try:
            vd = _get_view(bvid)
            aid = aid or int(vd.get('aid') or 0)
            cid = cid or vd.get('cid')
        except Exception:
            pass
    return bvid, aid, cid, vd


def _to_int(v):
    try:
        return int(str(v).strip())
    except Exception:
        import re as _re
        m = _re.findall(r'\d+', str(v or ''))
        return int(''.join(m)) if m else 0


def get_stat(item, force=False):
    bvid, aid, cid, vd = resolve_ids(item)
    if not bvid:
        return {'ok': False, 'error': '该曲目没有 BV 号'}
    now = time.time()
    cached = _STAT_CACHE.get(bvid)
    if cached and not force and now - cached[0] < _CACHE_TTL:
        return cached[1]
    if not vd:
        vd = _get_view(bvid)
        aid = aid or int(vd.get('aid') or 0)
        cid = cid or vd.get('cid')
    st = vd.get('stat') or {}
    out = {'ok': True, 'bvid': bvid, 'aid': aid, 'authed': bool(_mid()), 'pubdate': int(vd.get('pubdate') or 0)}
    for k in ('view', 'danmaku', 'reply', 'favorite', 'coin', 'share', 'like'):
        out[k] = int(st.get(k) or 0)

    online = None
    try:
        cid_q = ('&cid=%s' % int(cid)) if cid else ''
        on_j = _get_json('https://api.bilibili.com/x/player/online/total?bvid=%s%s' % (bvid, cid_q), 'https://www.bilibili.com/video/' + bvid, timeout=6)
        od = on_j.get('data') or {}
        if od.get('count') is not None and od.get('count') != '':
            online = _to_int(od.get('count'))
    except Exception:
        online = None
    out['online'] = online

    out['my_like'] = False
    out['my_coin'] = 0
    out['my_fav'] = False
    if out['authed']:
        try:
            rel_q = urllib.parse.urlencode(_wbi_sign({'bvid': bvid, 'aid': aid}))
            rj = _get_json('https://api.bilibili.com/x/web-interface/archive/relation?' + rel_q, 'https://www.bilibili.com/video/' + bvid, timeout=6)
            rd = rj.get('data') or {}
            out['my_like'] = bool(rd.get('like') if 'like' in rd else rd.get('is_liked'))
            out['my_coin'] = int(rd.get('coin') or 0)
            out['my_fav'] = bool(rd.get('favorite'))
        except Exception:
            pass
        if not out['my_fav']:
            try:
                fq = _wbi_sign({'aid': int(aid or 0), 'bvid': bvid}) if aid else _wbi_sign({'bvid': bvid})
                fj = _get_json('https://api.bilibili.com/x/v2/fav/video/favoured?' + urllib.parse.urlencode(fq), 'https://www.bilibili.com/video/' + bvid, timeout=5)
                fd = fj.get('data') or {}
                if isinstance(fd, dict) and 'favoured' in fd:
                    out['my_fav'] = bool(fd.get('favoured'))
            except Exception:
                pass
    _STAT_CACHE[bvid] = (now, out)
    return out


def list_folders(item):
    mid = _mid()
    if not mid:
        return {'ok': False, 'need_login': True, 'error': '请先登录 B 站账号（右上角头像扫码登录）'}
    lst = None
    last_msg = ''
    for url in (
        'https://api.bilibili.com/x/v3/fav/folder/created/list-all?up_mid=%s' % int(mid),
        'https://api.bilibili.com/x/v3/fav/folder/created/list?up_mid=%s' % int(mid),
    ):
        try:
            j = _get_json(url, 'https://www.bilibili.com/video/')
            if j.get('code') not in (0, None):
                last_msg = str(j.get('message') or j.get('code'))
                continue
            d = j.get('data') or []
            part = d.get('list') if isinstance(d, dict) else d
            if isinstance(part, list) and part:
                lst = part
                break
            if lst is None and isinstance(part, list):
                lst = part
        except Exception as e:
            last_msg = str(e)[:60]
    if lst is None:
        return {'ok': False, 'error': '收藏夹列表拉取失败：' + (last_msg or '请确认已登录 B 站'), 'need_login': '登录' in last_msg}
    folders = []
    for f in lst or []:
        folders.append({
            'id': int(f.get('id') or f.get('fid') or 0),
            'fid': int(f.get('fid') or 0),
            'title': f.get('title') or '收藏夹',
            'media_count': int(f.get('media_count') or 0),
        })
    return {'ok': True, 'folders': folders, 'my_fav': bool(get_stat(item).get('my_fav'))}


def _default_folder_id(mid):
    now = time.time()
    if _FOLDER_CACHE['fid'] and _FOLDER_CACHE['mid'] == mid and now - _FOLDER_CACHE['at'] < 600:
        return _FOLDER_CACHE['fid']
    j = _get_json('https://api.bilibili.com/x/v3/fav/folder/created/list-all?up_mid=%s' % int(mid))
    lst = j.get('data') or []
    if not isinstance(lst, list) or not lst:
        raise RuntimeError('未找到可用的自建收藏夹')
    # 优先选默认收藏夹（is_default），否则第一个自建夹
    pick = next((f for f in lst if f.get('is_default')), lst[0])
    fid = int(pick['id'])
    _FOLDER_CACHE.update({'mid': mid, 'fid': fid, 'at': now})
    return fid


def do_action(item, action, value=1, num=1, like_it=True, folder_ids=None):
    bvid, aid, _, _ = resolve_ids(item)
    if not bvid:
        return {'ok': False, 'error': '无法确定视频 BV 号'}
    ref = 'https://www.bilibili.com/video/' + bvid
    mid = _mid()
    if not mid or not _csrf():
        return {'ok': False, 'need_login': True, 'error': '未登录 B 站（或 Cookie 已过期），请点右上角头像扫码登录后再试'}

    value = 1 if int(value or 0) else 0
    done = []
    errs = []

    try:
        if action == 'like':
            _post_form('https://api.bilibili.com/x/web-interface/archive/like',
                       {'bvid': bvid, 'aid': aid, 'like': 1 if value else 2}, wbi=True, referer=ref)
            done.append('已点赞' if value else '已取消点赞')
        elif action == 'coin':
            cnum = 2 if int(num or 1) >= 2 else 1
            params = {'bvid': bvid, 'aid': aid, 'num': cnum, 'select_like': 1 if like_it else 0, 'cross_domain': 'true'}
            try:
                _post_form('https://api.bilibili.com/x/web-interface/coin/add', params, wbi=True, referer=ref)
            except RuntimeError as e:
                # 部分账号/场景 select_like 参数敏感时去掉重试，随后单独点赞
                if like_it and 'select_like' in params:
                    params2 = dict(params, select_like=0)
                    _post_form('https://api.bilibili.com/x/web-interface/coin/add', params2, wbi=True, referer=ref)
                    try:
                        _post_form('https://api.bilibili.com/x/web-interface/archive/like', {'bvid': bvid, 'aid': aid, 'like': 1}, wbi=True, referer=ref)
                    except Exception:
                        pass
                else:
                    raise e
            done.append('已投 %d 枚硬币%s' % (cnum, '（同时已点赞）' if like_it else ''))
        elif action == 'fav':
            ids = []
            for x in (folder_ids or []):
                try:
                    xi = int(str(x).strip())
                    if xi > 0 and xi not in ids:
                        ids.append(xi)
                except Exception:
                    pass
            if not ids and value and folder_ids is not None:
                return {'ok': False, 'error': '收藏夹编号无效，请重新打开弹窗刷新列表'}
            if not aid:
                return {'ok': False, 'error': '未获取到视频 avid（aid），无法写入收藏夹'}
            # B 站 x/v3/fav/resource/deal 参数名为 add_media_ids / del_media_ids（传错 add_ids 会报「参数错误」）
            key_name = 'add_media_ids' if value else 'del_media_ids'
            params = {'rid': int(aid), 'type': 2, 'platform': 'web'}
            if ids:
                params[key_name] = ','.join(str(x) for x in ids)
            else:
                fid = _default_folder_id(mid)
                params[key_name] = str(int(fid))
            try:
                _post_form('https://api.bilibili.com/x/v3/fav/resource/deal', params, wbi=False, referer=ref)
            except RuntimeError as e:
                # 部分账号列表返回的 id 与 deal 需要的 fid 不同，做一次 fid 映射兼容重试（同样用 add_media_ids / del_media_ids）
                if ids and value:
                    try:
                        f2 = list_folders(item).get('folders') or []
                        alt_map = {}
                        for f in f2:
                            alt_map[int(f['id'])] = int(f.get('fid') or f['id'])
                        mapped = []
                        for x in ids:
                            mx = alt_map.get(x, x)
                            if mx not in mapped:
                                mapped.append(mx)
                        p2 = dict(params)
                        p2['add_media_ids'] = ','.join(str(x) for x in mapped)
                        _post_form('https://api.bilibili.com/x/v3/fav/resource/deal', p2, wbi=False, referer=ref)
                    except Exception:
                        raise e
                elif ids and not value and all(len(str(x)) > 6 for x in ids):
                    try:
                        f2 = list_folders(item).get('folders') or []
                        alt_map = {}
                        for f in f2:
                            alt_map[int(f['id'])] = int(f.get('fid') or f['id'])
                        mapped = []
                        for x in ids:
                            mx = alt_map.get(x, x)
                            if mx not in mapped:
                                mapped.append(mx)
                        p2 = dict(params)
                        p2['del_media_ids'] = ','.join(str(x) for x in mapped)
                        _post_form('https://api.bilibili.com/x/v3/fav/resource/deal', p2, wbi=False, referer=ref)
                    except Exception:
                        raise e
                else:
                    raise e
            if ids:
                done.append('已更新 %d 个收藏夹（%s）' % (len(ids), '加入' if value else '移出'))
            else:
                done.append('已加入默认收藏夹' if value else '已取消收藏')
        elif action == 'triple':
            triple_ok = False
            try:
                _post_form('https://api.bilibili.com/x/web-interface/archive/like/triple',
                           {'bvid': bvid, 'aid': aid}, wbi=True, referer=ref)
                triple_ok = True
            except Exception as e:
                errs.append('官方一键三连通道未通：' + str(e)[:40])
            if triple_ok:
                done.append('一键三连成功（点赞+投币+收藏）')
            else:
                # 兜底逐步执行，每一步结果如实反馈
                try:
                    _post_form('https://api.bilibili.com/x/web-interface/archive/like',
                               {'bvid': bvid, 'aid': aid, 'like': 1}, wbi=True, referer=ref)
                    done.append('已点赞')
                except Exception as e:
                    errs.append('点赞失败(' + str(e)[:30] + ')')
                try:
                    _post_form('https://api.bilibili.com/x/web-interface/coin/add',
                               {'bvid': bvid, 'aid': aid, 'num': 1, 'select_like': 0, 'cross_domain': 'true'}, wbi=True, referer=ref)
                    done.append('已投币')
                except Exception as e:
                    errs.append('投币失败(' + str(e)[:30] + ')')
                try:
                    fid = _default_folder_id(mid)
                    _post_form('https://api.bilibili.com/x/v3/fav/resource/deal',
                               {'rid': aid, 'type': 2, 'add_media_ids': str(fid)}, wbi=False, referer=ref)
                    done.append('已收藏')
                except Exception as e:
                    errs.append('收藏失败(' + str(e)[:30] + ')')
                if not done:
                    return {'ok': False, 'error': '；'.join(errs) or '一键三连未完成'}
        else:
            return {'ok': False, 'error': '不支持的互动操作：' + str(action)}
    except Exception as e:
        return {'ok': False, 'error': '；'.join(done + [str(e)[:80]]) or '操作失败'}

    _STAT_CACHE.pop(bvid, None)
    try:
        if action in ('coin', 'triple', 'like', 'fav') and (action in ('coin', 'triple') or value):
            import profiles as pfmod
            pfmod.log_interaction(mid, bvid, item, action, num)
    except Exception:
        pass
    try:
        st = get_stat(item, force=True)
    except Exception:
        st = None
    return {'ok': True, 'msg': '，'.join(done) + ('（部分未成功：' + '；'.join(errs) + '）' if action == 'triple' and errs and done else ''), 'stat': st}
