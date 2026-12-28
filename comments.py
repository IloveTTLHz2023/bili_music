#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B 站评论区代理：列表 / 回复 / 点赞 / 发表 / 删除。

逻辑对齐 B 站网页端 / 手机端评论区：
  - 评论列表：热门（sort=2）/ 最新（sort=0），带置顶（top / upper.top）
  - 楼中楼：按 root 分页拉取回复
  - 点赞：action=1 赞 / 0 取消
  - 发评论 / 回复：message + 可选 root / parent
  - 读评论匿名可用（用本机已保存的 Cookie 更稳）；发评论 / 点赞需要完整登录 Cookie（含 bili_jct）
"""
import os
import re
import json
import time
import threading
import urllib.parse
import urllib.request

import app
import paths

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
CACHE_DIR = paths.dir('comments_cache')
os.makedirs(CACHE_DIR, exist_ok=True)

_LOCK = threading.RLock()
_META = {}          # bvid -> {'aid': int, 'owner': str, 'title': str, 'updated': ts}
CACHE_TTL = 45.0


def _cookie():
    try:
        return app.full_cookie() or ''
    except Exception:
        return ''


def _csrf():
    m = re.search(r'(?:^|;\s*)bili_jct=([^;]+)', _cookie())
    return urllib.parse.unquote(m.group(1)) if m else ''


def _has_login():
    return bool(re.search(r'(?:^|;\s*)SESSDATA=', _cookie()))


def _my_mid():
    m = re.search(r'(?:^|;\s*)DedeUserID=([^;]+)', _cookie())
    return urllib.parse.unquote(m.group(1)) if m else ''


def _hdrs(ref):
    return {
        'User-Agent': app.UA,
        'Referer': ref,
        'Origin': 'https://www.bilibili.com',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9',
    }


def _http(url, data=None, ref='https://www.bilibili.com/', timeout=15):
    op, _jar = app.build_opener(_cookie())
    h = _hdrs(ref)
    body = None
    if data is not None:
        body = urllib.parse.urlencode(data).encode('utf-8')
        h['Content-Type'] = 'application/x-www-form-urlencoded'
    req = urllib.request.Request(url, data=body, headers=h)
    with op.open(req, timeout=timeout) as r:
        raw = r.read()
    return json.loads(raw.decode('utf-8', 'replace'))


def _video_ref(item):
    bv = item.get('bvid') or item.get('key') or ''
    return 'https://www.bilibili.com/video/' + urllib.parse.quote(bv)


def _meta(item):
    """取 aid / UP 主 mid（带内存缓存）"""
    bv = item.get('bvid') or item.get('key') or ''
    with _LOCK:
        m = _META.get(bv)
        if m and time.time() - m.get('updated', 0) < 3600 and m.get('aid'):
            return m
    aid = int(item.get('aid') or 0)
    owner = str(item.get('mid') or '')
    title = item.get('title') or ''
    try:
        j = _http('https://api.bilibili.com/x/web-interface/view?' + urllib.parse.urlencode({'bvid': bv}))
        d = (j.get('data') or {}) if j.get('code') == 0 else {}
        if d:
            aid = aid or int(d.get('aid') or 0)
            owner = owner or str(((d.get('owner') or {}).get('mid')) or '')
            title = title or (d.get('title') or '')
    except Exception as e:
        app.log('comments meta failed:', repr(e)[:120])
    m = {'aid': aid, 'owner': owner, 'title': title, 'updated': time.time()}
    if aid:
        with _LOCK:
            _META[bv] = m
    return m


# ----------------------------------------------------------------------------
# 数据规整
# ----------------------------------------------------------------------------
def _fix_url(u):
    u = u or ''
    if u.startswith('//'):
        return 'https:' + u
    return u


def _emotes(content):
    out = {}
    for k, v in (content.get('emote') or {}).items():
        if not isinstance(v, dict):
            continue
        u = _fix_url(v.get('url') or '')
        if not u:
            continue
        out[k] = {
            'url': u,
            'w': int(v.get('width') or 24) * 2,
            'h': int(v.get('height') or 24) * 2,
        }
    return out


def _norm_reply(r, owner='', top_kind=''):
    if not isinstance(r, dict) or not (r.get('rpid') or r.get('rpid_str')):
        return None
    m = r.get('member') or {}
    c = r.get('content') or {}
    rc = r.get('reply_control') or {}
    mid = str(m.get('mid') or '')
    lvl = 0
    try:
        lvl = int(((m.get('level_info') or {}).get('current_level')) or 0)
    except Exception:
        lvl = 0
    out = {
        'rpid': str(r.get('rpid_str') or r.get('rpid') or ''),
        'root': str(r.get('root_str') or r.get('root') or '0'),
        'parent': str(r.get('parent_str') or r.get('parent') or '0'),
        'mid': mid,
        'uname': str(m.get('uname') or ''),
        'avatar': _fix_url(m.get('avatar') or ''),
        'level': lvl,
        'is_up': bool(owner and mid == owner),
        'msg': str(c.get('message') or ''),
        'emotes': _emotes(c),
        'like': int(r.get('like') or 0),
        'liked': int(r.get('action') or 0) == 1,
        'ctime': int(r.get('ctime') or 0),
        'rcount': int(r.get('rcount') or 0),
        'time_desc': str(rc.get('time_desc') or ''),
        'location': str(rc.get('location') or ''),
        'is_top': bool(top_kind),
        'top_kind': top_kind,
        'replies': [],
    }
    subs = []
    for x in (r.get('replies') or [])[:3]:
        nx = _norm_reply(x, owner=owner)
        if nx:
            nx['root'] = out['rpid']
            subs.append(nx)
    out['replies'] = subs
    out['reply_count'] = out['rcount'] or len(subs)
    return out


def _cache_file(key, name):
    safe = re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')
    return os.path.join(CACHE_DIR, '%s_%s.json' % (safe, name))


def _cache_get(path, max_age):
    try:
        st = os.stat(path)
        if time.time() - st.st_mtime <= max_age:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
    except Exception:
        pass
    return None


def _cache_put(path, obj):
    try:
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(obj, f, ensure_ascii=False)
        os.replace(tmp, path)
    except Exception:
        pass


def _err_from(j, default='评论服务出错'):
    code = j.get('code')
    msg = j.get('message') or default
    if code in (-101, -111, -403):
        return {'ok': False, 'code': code, 'need_login': True,
                'error': 'B 站登录态不足（%s %s）。请在「登录/账号」里重新扫码登录 B 站后再试。' % (code, msg)}
    return {'ok': False, 'code': code, 'error': msg}


# ----------------------------------------------------------------------------
# 对外接口
# ----------------------------------------------------------------------------
def list_comments(item, sort='hot', pn=1):
    key = item.get('key') or item.get('bvid') or ''
    sort = 'new' if sort == 'new' else 'hot'
    try:
        pn = max(1, min(200, int(pn or 1)))
    except Exception:
        pn = 1
    ps = 20
    meta = _meta(item)
    aid = meta.get('aid') or 0
    if not aid:
        return {'ok': False, 'error': '无法定位这个视频的评论区（没取到 aid）'}
    ref = _video_ref(item)
    url = ('https://api.bilibili.com/x/v2/reply?type=1&oid=%d&sort=%d&ps=%d&pn=%d'
           % (aid, 2 if sort == 'hot' else 0, ps, pn))
    cpath = _cache_file(key, 'list_%s_%d' % (sort, pn))
    j = None
    try:
        j = _http(url, ref=ref)
    except Exception as e:
        app.log('comments list failed:', repr(e)[:120])
        old = _cache_get(cpath, 7 * 86400)
        if old:
            out = dict(old)
            out['stale'] = True
            out['cached_at'] = int(os.path.getmtime(cpath))
            return out
        return {'ok': False, 'error': '读取评论区失败：' + str(e)[:100] + '（检查网络后重试）'}
    if j.get('code') != 0:
        return _err_from(j, '读取评论区失败')
    d = j.get('data') or {}
    page = d.get('page') or {}
    owner = meta.get('owner') or ''
    top = _norm_reply(d.get('top'), owner=owner, top_kind='top') if d.get('top') else None
    upper = d.get('upper') if isinstance(d.get('upper'), dict) else {}
    upper_top = _norm_reply(upper.get('top'), owner=owner, top_kind='upper') if upper.get('top') else None
    replies = [_norm_reply(x, owner=owner) for x in (d.get('replies') or [])]
    replies = [x for x in replies if x]
    # 置顶评论如果也出现在普通列表里，避免重复
    seen = set()
    for t in (top, upper_top):
        if t:
            seen.add(t['rpid'])
    if seen:
        replies = [x for x in replies if x['rpid'] not in seen]
    mode = ((d.get('control') or {}).get('mode')) if isinstance(d.get('control'), dict) else None
    out = {
        'ok': True,
        'key': key,
        'bvid': item.get('bvid') or key,
        'title': meta.get('title') or item.get('title') or '',
        'sort': sort,
        'pn': pn,
        'ps': ps,
        'count': int(page.get('count') or 0),
        'acount': int(page.get('acount') or page.get('count') or 0),
        'is_end': pn * ps >= int(page.get('count') or 0),
        'top': top,
        'upper_top': upper_top,
        'replies': replies,
        'mode': mode,
        'login': _has_login(),
        'can_post': bool(_csrf()),
        'my_mid': _my_mid(),
        'fetched_at': int(time.time()),
    }
    if pn == 1 or _csrf():
        _cache_put(cpath, out)
    return out


def list_replies(item, root, pn=1, ps=10):
    key = item.get('key') or item.get('bvid') or ''
    root = str(root or '').strip()
    if not root:
        return {'ok': False, 'error': '缺少 root 评论号'}
    try:
        pn = max(1, min(200, int(pn or 1)))
        ps = max(1, min(20, int(ps or 10)))
    except Exception:
        pn, ps = 1, 10
    meta = _meta(item)
    aid = meta.get('aid') or 0
    if not aid:
        return {'ok': False, 'error': '无法定位这个视频的评论区（没取到 aid）'}
    ref = _video_ref(item)
    url = ('https://api.bilibili.com/x/v2/reply/reply?type=1&oid=%d&root=%s&ps=%d&pn=%d'
           % (aid, urllib.parse.quote(root), ps, pn))
    cpath = _cache_file(key, 'sub_%s_%d' % (root, pn))
    try:
        j = _http(url, ref=ref)
    except Exception as e:
        app.log('comments replies failed:', repr(e)[:120])
        old = _cache_get(cpath, 7 * 86400)
        if old:
            out = dict(old)
            out['stale'] = True
            return out
        return {'ok': False, 'error': '读取回复失败：' + str(e)[:100]}
    if j.get('code') != 0:
        return _err_from(j, '读取回复失败')
    d = j.get('data') or {}
    page = d.get('page') or {}
    owner = meta.get('owner') or ''
    root_reply = _norm_reply(d.get('root'), owner=owner) if d.get('root') else None
    reps = [_norm_reply(x, owner=owner) for x in (d.get('replies') or [])]
    reps = [x for x in reps if x]
    for x in reps:
        if x.get('root') in ('', '0'):
            x['root'] = root
    count = int(page.get('count') or 0)
    out = {
        'ok': True,
        'key': key,
        'root': root,
        'pn': pn,
        'ps': ps,
        'count': count,
        'is_end': pn * ps >= count,
        'root_reply': root_reply,
        'replies': reps,
        'login': _has_login(),
        'can_post': bool(_csrf()),
        'my_mid': _my_mid(),
        'fetched_at': int(time.time()),
    }
    if pn == 1:
        _cache_put(cpath, out)
    return out


def do_like(item, rpid, action):
    rpid = str(rpid or '').strip()
    if not rpid:
        return {'ok': False, 'error': '缺少 rpid'}
    if not _has_login():
        return {'ok': False, 'need_login': True, 'error': '还没有登录 B 站，无法点赞。请在「登录/账号」里扫码登录。'}
    csrf = _csrf()
    if not csrf:
        return {'ok': False, 'need_login': True, 'code': -111,
                'error': '当前登录 Cookie 缺少 bili_jct，无法点赞/发评论。请在「登录/账号」里点「扫码登录」重新登录一次 B 站（会自动保存完整 Cookie）。'}
    meta = _meta(item)
    aid = meta.get('aid') or 0
    if not aid:
        return {'ok': False, 'error': '无法定位这个视频（没取到 aid）'}
    act = 1 if str(action) in ('1', 'true', 'like', 'True') else 0
    try:
        j = _http('https://api.bilibili.com/x/v2/reply/action',
                  data={'type': 1, 'oid': aid, 'rpid': rpid, 'action': act, 'csrf': csrf},
                  ref=_video_ref(item))
    except Exception as e:
        return {'ok': False, 'error': '点赞请求失败：' + str(e)[:100]}
    if j.get('code') != 0:
        return _err_from(j, '点赞失败')
    d = j.get('data') or {}
    return {'ok': True, 'rpid': rpid, 'action': act,
            'like': d.get('like') if d.get('like') is not None else None,
            'message': '已赞' if act else '已取消赞'}


def do_add(item, message, root='', parent=''):
    msg = str(message or '').replace('\r\n', '\n').strip()
    if not msg:
        return {'ok': False, 'error': '评论内容不能为空'}
    if len(msg) > 1000:
        return {'ok': False, 'error': '评论太长了（B 站最多 1000 字）'}
    if not _has_login():
        return {'ok': False, 'need_login': True, 'error': '还没有登录 B 站，无法发评论。请在「登录/账号」里扫码登录。'}
    csrf = _csrf()
    if not csrf:
        return {'ok': False, 'need_login': True, 'code': -111,
                'error': '当前登录 Cookie 缺少 bili_jct，无法发评论。请在「登录/账号」里点「扫码登录」重新登录一次 B 站（会自动保存完整 Cookie）。'}
    meta = _meta(item)
    aid = meta.get('aid') or 0
    if not aid:
        return {'ok': False, 'error': '无法定位这个视频（没取到 aid）'}
    root = str(root or '').strip()
    parent = str(parent or '').strip()
    data = {'type': 1, 'oid': aid, 'message': msg, 'plat': 1, 'csrf': csrf}
    if root and root != '0':
        data['root'] = root
        data['parent'] = parent if (parent and parent != '0') else root
    try:
        j = _http('https://api.bilibili.com/x/v2/reply/add', data=data, ref=_video_ref(item))
    except Exception as e:
        return {'ok': False, 'error': '发送评论失败：' + str(e)[:100]}
    if j.get('code') != 0:
        return _err_from(j, '发送评论失败')
    d = j.get('data') or {}
    reply = _norm_reply(d.get('reply'), owner=meta.get('owner') or '')
    out = {'ok': True, 'rpid': str(d.get('rpid_str') or d.get('rpid') or (reply or {}).get('rpid') or ''),
           'my_mid': _my_mid(),
           'message': '回复成功' if root and root != '0' else '评论成功'}
    if reply:
        if root and root != '0':
            reply['root'] = root
            reply['parent'] = parent or root
        out['reply'] = reply
    return out


def do_del(item, rpid):
    rpid = str(rpid or '').strip()
    if not rpid:
        return {'ok': False, 'error': '缺少 rpid'}
    csrf = _csrf()
    if not csrf:
        return {'ok': False, 'need_login': True, 'code': -111, 'error': '当前登录 Cookie 缺少 bili_jct，无法删除评论。请重新扫码登录 B 站。'}
    meta = _meta(item)
    aid = meta.get('aid') or 0
    if not aid:
        return {'ok': False, 'error': '无法定位这个视频（没取到 aid）'}
    try:
        j = _http('https://api.bilibili.com/x/v2/reply/del',
                  data={'type': 1, 'oid': aid, 'rpid': rpid, 'csrf': csrf},
                  ref=_video_ref(item))
    except Exception as e:
        return {'ok': False, 'error': '删除失败：' + str(e)[:100]}
    if j.get('code') != 0:
        return _err_from(j, '删除失败')
    return {'ok': True, 'rpid': rpid, 'message': '已删除'}
