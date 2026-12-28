# -*- coding: utf-8 -*-
"""lyric_amll.py — AMLL Hub / amll-ttml-db 公开静态歌词库只读客户端（amll-0.1）

定位：默认不接入主流程（BM_AMLL 默认 0）；只读、无 key、无登录、失败全部静默（返回 None/[]，不抛异常）。
    - AMLL Hub: https://api.amllhub.bikonoo.com  /v1/lyrics/search（检索）、/v1/lyrics/get?ncmMusicId=（TTML）
    - 静态库（jsDelivr 镜像，CC0-1.0）: {base}/{ncm-lyrics|qq-lyrics|am-lyrics|spotify-lyrics}/{id}.lrc
纯逻辑与网络分离：所有请求走注入的 call_fn(url, headers, timeout) -> (status, body_text)，
便于离线 mock 测试。每请求超时 <= 5s（AMLL_MAX_TIMEOUT）；Hub 限流 30 req/min（本地最小间隔 2s）；
内存 LRU 缓存（默认不写磁盘）。

返回口径与生产歌词候选兼容：
    {'ok': True, 'source': 'amll', 'source_name': 'AMLL', 'match': {...},
     'lines': [[t, text], ...], 'has_time': True, 'score': 46.0, 'amll': {...}}
"""
import collections
import difflib
import html
import json
import re
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request

__version__ = 'amll-0.1'

AMLL_HUB_BASE = 'https://api.amllhub.bikonoo.com'
AMLL_STATIC_BASES = (
    'https://cdn.jsdelivr.net/gh/amll-dev/amll-ttml-db@main',
    'https://fastly.jsdelivr.net/gh/amll-dev/amll-ttml-db@main',
    'https://gcore.jsdelivr.net/gh/amll-dev/amll-ttml-db@main',
)
AMLL_STATIC_DIRS = {'ncm': 'ncm-lyrics', 'qq': 'qq-lyrics', 'apple': 'am-lyrics', 'spotify': 'spotify-lyrics'}
AMLL_UA = 'bili-music-amll/0.1 (read-only lyric client)'
AMLL_DEFAULT_TIMEOUT = 4.0
AMLL_MAX_TIMEOUT = 5.0
AMLL_MIN_TIMEOUT = 0.2
AMLL_FILL_TIMEOUT = 2.5
AMLL_FILL_MAX_REQUESTS = 2
AMLL_HUB_MIN_INTERVAL = 2.0
AMLL_STATIC_MIN_INTERVAL = 0.3
AMLL_MAX_CACHE = 256
AMLL_MIN_LINES = 4
AMLL_MAX_LINES = 400
AMLL_PICK_MIN_SCORE = 0.50
AMLL_FILL_SCORE = 46.0


# ------------------------------------------------------------------ 纯函数
def _norm_name(s):
    s = unicodedata.normalize('NFKC', str(s or '')).lower()
    return ''.join(ch for ch in s if ch.isalnum() or '\u4e00' <= ch <= '\u9fff')


def _clean_title(s):
    t = str(s or '').strip()
    t2 = re.sub(r'[\(（\[【][^\)）\]】]*[\)）\]】]', ' ', t)
    t2 = re.sub(r'\s+', ' ', t2).strip(' -_/')
    return t2 or t


def _ts_to_sec(ts):
    """'00:29.231' / '1:02:03.5' -> 秒(float)；无法解析返回 None。"""
    try:
        parts = str(ts or '').strip().split(':')
        if not parts or len(parts) > 3:
            return None
        vals = [float(p) for p in parts]
        sec = 0.0
        for v in vals:
            sec = sec * 60.0 + v
        if sec < 0:
            return None
        return sec
    except Exception:
        return None


_LRC_TAG_RE = re.compile(r'\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]')
_LRC_META_RE = re.compile(r'^\s*\[[A-Za-z#][^\]]*\]')


def parse_lrc_text(text):
    """解析标准 LRC 文本 -> [[t, text], ...]（按时间排序，跳过元数据与空行）。"""
    out = []
    try:
        for raw in str(text or '').replace('\r', '').split('\n'):
            line = raw.strip()
            if not line or '[' not in line:
                continue
            tags = list(_LRC_TAG_RE.finditer(line))
            if not tags:
                continue
            # 标签必须位于行首区域；去掉所有时间标签后的剩余部分为歌词文本
            rest = _LRC_TAG_RE.sub('', line).strip()
            if not rest:
                continue
            for m in tags:
                try:
                    mm = int(m.group(1))
                    ss = int(m.group(2))
                    frac = m.group(3) or '0'
                    fsec = float('0.' + frac)
                    t = mm * 60.0 + ss + fsec
                except Exception:
                    continue
                out.append([round(t, 2), rest])
    except Exception:
        return []
    out.sort(key=lambda x: (x[0], x[1]))
    return out


_TTML_P_RE = re.compile(r'<p\b([^>]*)>(.*?)</p>', re.S)
_TTML_ATTR_BEGIN_RE = re.compile(r'\bbegin\s*=\s*"([^"]+)"')
_TTML_ROLE_RE = re.compile(r'ttm:role\s*=\s*"([^"]+)"')
_TTML_TRANS_SPAN_RE = re.compile(
    r'<span\b[^>]*ttm:role\s*=\s*"(?:x-translation|x-roman)"[^>]*>.*?</span>', re.S | re.I)
_TTML_TAG_RE = re.compile(r'<[^>]+>')


def parse_ttml_text(text):
    """解析 AMLL/TTML -> [[t, text], ...]（跳过翻译/音译行；按 begin 排序）。"""
    out = []
    try:
        s = str(text or '')
        if '<p' not in s:
            return []
        for m in _TTML_P_RE.finditer(s):
            attrs, body = m.group(1) or '', m.group(2) or ''
            role_m = _TTML_ROLE_RE.search(attrs)
            if role_m and role_m.group(1) in ('x-translation', 'x-roman'):
                continue
            bm = _TTML_ATTR_BEGIN_RE.search(attrs)
            if not bm:
                continue
            t = _ts_to_sec(bm.group(1))
            if t is None:
                continue
            b2 = _TTML_TRANS_SPAN_RE.sub('', body)
            txt = html.unescape(_TTML_TAG_RE.sub('', b2))
            txt = re.sub(r'\s+', ' ', txt).strip()
            if not txt:
                continue
            out.append([round(t, 2), txt])
    except Exception:
        return []
    out.sort(key=lambda x: (x[0], x[1]))
    return out


def _id_list(v):
    if v is None:
        return []
    if isinstance(v, (str, int)):
        v = [v]
    out = []
    try:
        for x in v:
            s = str(x if x is not None else '').strip()
            if s and s.lower() not in ('none', 'null', '0'):
                out.append(s)
    except Exception:
        return []
    return out


def parse_search_payload(obj):
    """解析 Hub /v1/lyrics/search 返回 -> 规范化条目列表。"""
    out = []
    try:
        data = obj.get('data') if isinstance(obj, dict) else None
        items = data.get('items') if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        for it in items:
            if not isinstance(it, dict):
                continue
            out.append({
                'id': it.get('id'),
                'filename': str(it.get('filename') or ''),
                'music_names': [str(x) for x in (it.get('musicNames') or []) if x],
                'artist_names': [str(x) for x in (it.get('artistNames') or []) if x],
                'album_names': [str(x) for x in (it.get('albumNames') or []) if x],
                'ncm_ids': _id_list(it.get('ncmMusicIds')),
                'qq_ids': _id_list(it.get('qqMusicIds')),
                'apple_ids': _id_list(it.get('appleMusicIds')),
                'spotify_ids': _id_list(it.get('spotifyIds')),
                'isrcs': _id_list(it.get('isrcs')),
            })
    except Exception:
        return []
    return out


def item_ids(item):
    """规范化条目 -> [(platform, id), ...]，优先 ncm（静态 LRC 命中率最高）。"""
    out = []
    try:
        if not isinstance(item, dict):
            return []
        for key, plat in (('ncm_ids', 'ncm'), ('qq_ids', 'qq'), ('apple_ids', 'apple'), ('spotify_ids', 'spotify')):
            for sid in (item.get(key) or []):
                pair = (plat, str(sid))
                if pair[1] and pair not in out:
                    out.append(pair)
    except Exception:
        return []
    return out


def _ratio(a, b):
    try:
        return difflib.SequenceMatcher(None, _norm_name(a), _norm_name(b)).ratio()
    except Exception:
        return 0.0


def score_item(item, music_name, artist_name=None):
    """条目与查询的匹配分（0..1）：歌名 0.75 + 歌手 0.25；无歌手信息时只按歌名 * 0.75。"""
    try:
        names = item.get('music_names') or []
        qn = _norm_name(music_name)
        if not qn or not names:
            return 0.0
        name_r = max(_ratio(n, music_name) for n in names)
        arts = item.get('artist_names') or []
        qa = _norm_name(artist_name)
        if qa and arts:
            art_r = max(_ratio(a, artist_name) for a in arts)
            return round(0.75 * name_r + 0.25 * art_r, 4)
        return round(0.75 * name_r, 4)
    except Exception:
        return 0.0


def pick_best_item(items, music_name, artist_name=None, min_score=AMLL_PICK_MIN_SCORE):
    best, best_s = None, 0.0
    try:
        for it in (items or []):
            sc = score_item(it, music_name, artist_name)
            if sc > best_s:
                best, best_s = it, sc
    except Exception:
        return None
    return best if (best is not None and best_s >= float(min_score)) else None


def _valid_lines(lines, duration=None):
    try:
        if not isinstance(lines, list) or len(lines) < AMLL_MIN_LINES or len(lines) > AMLL_MAX_LINES:
            return False
        ts = []
        for x in lines:
            if not (isinstance(x, (list, tuple)) and len(x) >= 2):
                return False
            t = float(x[0])
            txt = str(x[1] or '').strip()
            if t < 0 or t > 7200.0 or not txt:
                return False
            ts.append(t)
        if duration:
            dur = float(duration)
            if dur > 0 and (max(ts) > dur + 90.0 or (dur >= 120.0 and max(ts) < dur * 0.15)):
                return False
        return True
    except Exception:
        return False


# ------------------------------------------------------------------ 默认 HTTP（仅真实调用时使用；测试注入 call_fn）
def _default_call(url, headers, timeout):
    req = urllib.request.Request(url, headers=headers or {}, method='GET')
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            status = int(getattr(r, 'status', 200) or 200)
            body = r.read(4 * 1024 * 1024)
            return status, body.decode('utf-8', 'replace')
    except urllib.error.HTTPError as e:  # noqa: F821
        try:
            body = e.read(65536).decode('utf-8', 'replace')
        except Exception:
            body = ''
        return int(getattr(e, 'code', 0) or 0), body
    except Exception:
        return 0, None


class AmllClient(object):
    """只读 AMLL 客户端：可注入 call_fn / now_fn / sleep_fn；内存缓存；限流；请求预算。"""

    def __init__(self, call_fn=None, timeout=AMLL_DEFAULT_TIMEOUT, hub_base=AMLL_HUB_BASE,
                 static_bases=AMLL_STATIC_BASES, hub_min_interval=AMLL_HUB_MIN_INTERVAL,
                 static_min_interval=AMLL_STATIC_MIN_INTERVAL, max_cache=AMLL_MAX_CACHE,
                 now_fn=None, sleep_fn=None, ua=None):
        self._call_fn = call_fn or _default_call
        self.timeout = float(timeout or AMLL_DEFAULT_TIMEOUT)
        self.hub_base = str(hub_base or AMLL_HUB_BASE).rstrip('/')
        self.static_bases = tuple(static_bases or AMLL_STATIC_BASES)
        self._min_interval = {'hub': float(hub_min_interval or 0.0), 'static': float(static_min_interval or 0.0)}
        self.max_cache = int(max_cache or AMLL_MAX_CACHE)
        self._now = now_fn or time.time
        self._sleep = sleep_fn or time.sleep
        self.ua = ua or AMLL_UA
        self._cache = collections.OrderedDict()
        self._last_ts = {'hub': 0.0, 'static': 0.0}
        self.stats = {'calls': 0, 'cache_hits': 0, 'errors': 0, 'sleeps': 0}

    def _cap_timeout(self, timeout):
        try:
            t = float(timeout if timeout is not None else self.timeout)
        except Exception:
            t = AMLL_DEFAULT_TIMEOUT
        return max(AMLL_MIN_TIMEOUT, min(t, AMLL_MAX_TIMEOUT))

    def _request(self, kind, url, timeout=None, ctx=None, headers=None):
        """返回 (status, body)；预算耗尽/异常 -> (0, None)。同一 URL 成功结果内存缓存。"""
        try:
            if not isinstance(url, str) or not url.startswith('http'):
                return 0, None
            hit = self._cache.get(url)
            if hit is not None:
                self.stats['cache_hits'] += 1
                try:
                    self._cache.move_to_end(url)
                except Exception:
                    pass
                return hit
            if ctx is not None and int(ctx.get('left', 0)) <= 0:
                return 0, None
            t = self._cap_timeout(timeout)
            now = float(self._now())
            last = float(self._last_ts.get(kind, 0.0) or 0.0)
            gap = float(self._min_interval.get(kind, 0.0))
            if last > 0.0 and (now - last) < gap:
                w = gap - (now - last)
                try:
                    self._sleep(w)
                except Exception:
                    pass
                self.stats['sleeps'] += 1
                now = float(self._now())
            self._last_ts[kind] = now
            if ctx is not None:
                ctx['left'] = int(ctx.get('left', 0)) - 1
            self.stats['calls'] += 1
            hdrs = {'User-Agent': self.ua, 'Accept': 'application/json, text/plain, */*'}
            if headers:
                hdrs.update(headers)
            try:
                res = self._call_fn(url, hdrs, t)
                status, body = res[0], res[1]
            except Exception:
                self.stats['errors'] += 1
                return 0, None
            try:
                status = int(status or 0)
            except Exception:
                status = 0
            if status in (200, 404):
                try:
                    self._cache[url] = (status, body)
                    while len(self._cache) > self.max_cache:
                        self._cache.popitem(last=False)
                except Exception:
                    pass
            return status, body
        except Exception:
            return 0, None

    # ---------------- 检索 / 取词 ----------------
    def search(self, music_name, artist_name=None, page_size=5, timeout=None, ctx=None):
        """Hub 检索；失败返回 []。"""
        try:
            name = str(music_name or '').strip()
            if not name:
                return []
            qs = urllib.parse.urlencode({
                'musicName': name,
                'artistName': str(artist_name or '').strip(),
                'page': 1,
                'pageSize': int(max(1, min(int(page_size or 5), 10))),
            })
            url = self.hub_base + '/v1/lyrics/search?' + qs
            status, body = self._request('hub', url, timeout=timeout, ctx=ctx)
            if status != 200 or not body:
                return []
            try:
                obj = json.loads(body)
            except Exception:
                self.stats['errors'] += 1
                return []
            return parse_search_payload(obj)
        except Exception:
            return []

    def get_lrc_by_id(self, platform, song_id, timeout=None, ctx=None, max_bases=None):
        """按平台 ID 取静态 LRC（jsDelivr 镜像轮询）；失败返回 None。"""
        try:
            p = str(platform or '').strip().lower()
            if p not in AMLL_STATIC_DIRS:
                return None
            sid = re.sub(r'[^0-9A-Za-z_\-]', '', str(song_id or '').strip())
            if not sid:
                return None
            bases = self.static_bases if max_bases is None else self.static_bases[:max(1, int(max_bases))]
            for base in bases:
                url = str(base).rstrip('/') + '/' + AMLL_STATIC_DIRS[p] + '/' + sid + '.lrc'
                status, body = self._request('static', url, timeout=timeout, ctx=ctx)
                if status == 200 and body:
                    lines = parse_lrc_text(body)
                    if _valid_lines(lines):
                        return {'lines': lines, 'platform': p, 'id': sid, 'kind': 'lrc',
                                'url': url, 'n_items': len(lines)}
            return None
        except Exception:
            return None

    def get_ttml_by_ncm(self, ncm_id, timeout=None, ctx=None):
        """按网易云 ID 从 Hub 取 TTML；失败返回 None。"""
        try:
            sid = re.sub(r'[^0-9A-Za-z_\-]', '', str(ncm_id or '').strip())
            if not sid:
                return None
            url = self.hub_base + '/v1/lyrics/get?' + urllib.parse.urlencode({'ncmMusicId': sid})
            status, body = self._request('hub', url, timeout=timeout, ctx=ctx)
            if status != 200 or not body:
                return None
            try:
                obj = json.loads(body)
            except Exception:
                self.stats['errors'] += 1
                return None
            data = obj.get('data') if isinstance(obj, dict) else None
            if not isinstance(data, dict):
                return None
            lines = parse_ttml_text(data.get('lyrics') or '')
            if not _valid_lines(lines):
                return None
            return {'lines': lines, 'platform': 'ncm', 'id': sid, 'kind': 'ttml', 'url': url,
                    'n_items': len(lines),
                    'meta': {'id': data.get('id'), 'music_names': data.get('musicNames') or [],
                             'artist_names': data.get('artistNames') or []}}
        except Exception:
            return None

    def _by_ids(self, ids, timeout, ctx):
        """按 (platform, id) 列表取词：ncm 先静态 LRC 再 Hub TTML；其余平台只取静态 LRC。"""
        for pair in (ids or []):
            try:
                platform, sid = str(pair[0] or '').lower(), str(pair[1] or '')
            except Exception:
                continue
            if not platform or not sid:
                continue
            if platform == 'ncm':
                got = self.get_lrc_by_id('ncm', sid, timeout=timeout, ctx=ctx, max_bases=1)
                if got:
                    return got
                got = self.get_ttml_by_ncm(sid, timeout=timeout, ctx=ctx)
                if got:
                    return got
            else:
                got = self.get_lrc_by_id(platform, sid, timeout=timeout, ctx=ctx, max_bases=1)
                if got:
                    return got
            if ctx is not None and int(ctx.get('left', 0)) <= 0:
                break
        return None

    def _build_result(self, got, derived_from):
        lines = got.get('lines') or []
        return {
            'ok': True,
            'source': 'amll',
            'source_name': 'AMLL',
            'match': {'platform': got.get('platform'), 'id': got.get('id'), 'kind': got.get('kind'),
                      'derived_from': derived_from},
            'lines': [[round(float(t), 2), str(txt)] for t, txt in lines],
            'has_time': True,
            'score': AMLL_FILL_SCORE,
            'amll': {'platform': got.get('platform'), 'id': got.get('id'), 'kind': got.get('kind'),
                     'derived_from': derived_from, 'n_lines': len(lines), 'url': got.get('url')},
        }

    def fetch(self, item=None, queries=None, duration=None, ids=None, music_name=None, artist_name=None,
              timeout=None, max_requests=AMLL_FILL_MAX_REQUESTS):
        """检索+取词一体化（补位用）：绝不抛异常，失败返回 None。"""
        try:
            t = self._cap_timeout(timeout if timeout is not None else AMLL_FILL_TIMEOUT)
            ctx = {'left': int(max(1, min(int(max_requests or AMLL_FILL_MAX_REQUESTS), 4)))}
            item = item if isinstance(item, dict) else {}
            title = music_name or item.get('title') or item.get('short_name') or (queries[0] if queries else '')
            artist = artist_name if artist_name is not None else (
                item.get('upper') or item.get('artist') or item.get('singer') or '')
            title = _clean_title(title)
            # 1) 已知 ID 直接取词
            id_pairs = list(ids or [])
            if not id_pairs:
                for k, plat in (('ncm_id', 'ncm'), ('qq_id', 'qq'), ('apple_id', 'apple'), ('spotify_id', 'spotify')):
                    v = item.get(k)
                    if v:
                        id_pairs.append((plat, str(v)))
            got = None
            derived = 'ids'
            if id_pairs:
                got = self._by_ids(id_pairs, t, ctx)
            # 2) 检索后再取词
            if got is None and title and int(ctx.get('left', 0)) > 0:
                derived = 'search'
                items = self.search(title, artist, page_size=5, timeout=t, ctx=ctx)
                pick = pick_best_item(items, title, artist)
                if pick is not None and int(ctx.get('left', 0)) > 0:
                    got = self._by_ids(item_ids(pick), t, ctx)
            if got is None:
                return None
            if not _valid_lines(got.get('lines'), duration):
                return None
            return self._build_result(got, derived)
        except Exception:
            return None


# ------------------------------------------------------------------ 模块级便捷入口
_DEFAULT_CLIENT = None
_DEFAULT_LOCK = threading.Lock()


def get_default_client():
    global _DEFAULT_CLIENT
    if _DEFAULT_CLIENT is None:
        try:
            with _DEFAULT_LOCK:
                if _DEFAULT_CLIENT is None:
                    _DEFAULT_CLIENT = AmllClient()
        except Exception:
            return AmllClient()
    return _DEFAULT_CLIENT


def amll_search(music_name, artist_name=None, client=None, call_fn=None, **kw):
    try:
        c = client or (AmllClient(call_fn=call_fn) if call_fn is not None else get_default_client())
        return c.search(music_name, artist_name, **kw)
    except Exception:
        return []


def amll_get_lrc_by_id(platform, song_id, client=None, call_fn=None, **kw):
    try:
        c = client or (AmllClient(call_fn=call_fn) if call_fn is not None else get_default_client())
        return c.get_lrc_by_id(platform, song_id, **kw)
    except Exception:
        return None


def amll_get_ttml_by_ncm(ncm_id, client=None, call_fn=None, **kw):
    try:
        c = client or (AmllClient(call_fn=call_fn) if call_fn is not None else get_default_client())
        return c.get_ttml_by_ncm(ncm_id, **kw)
    except Exception:
        return None


def amll_fetch(item=None, queries=None, duration=None, ids=None, client=None, **kw):
    try:
        c = client or get_default_client()
        return c.fetch(item=item, queries=queries, duration=duration, ids=ids, **kw)
    except Exception:
        return None


def amll_fill(item, queries=None, duration=None, client=None, timeout=AMLL_FILL_TIMEOUT,
              max_requests=AMLL_FILL_MAX_REQUESTS):
    """供 lyrics._lw_fetch_lrc_multi 在 BM_AMLL=1 时调用的补位入口：失败静默返回 None。"""
    try:
        c = client or get_default_client()
        return c.fetch(item=item, queries=queries, duration=duration, timeout=timeout, max_requests=max_requests)
    except Exception:
        return None
