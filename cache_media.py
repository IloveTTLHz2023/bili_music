# -*- coding: utf-8 -*-
"""缓存管理 + 本地媒体自动落盘 + 手动下载（供 app.py 调用）。

- 缓存上限 / LRU：采用本地 Qwen4 第三轮生成并通过单测的 `plan_cache_evict`。
- 保护：.json / .asr.json / .srt 永不删除，活跃写入中的文件不删。
"""
import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import paths

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
MEDIA_CACHE = paths.dir('media_cache')
DOWNLOADS = paths.dir('downloads')
CFG_FILE = os.path.join(paths.dir('config'), 'cache_cfg.json')
MEDIA_EXTS = ('.m4a', '.mp3', '.mp4', '.wav', '.flac', '.webm', '.m4s')
_KARAOKE_DIR = paths.dir('karaoke')
_ASR_JOBS_DIR = paths.asr_jobs_dir()

_LOCK = threading.Lock()
JOBS = {}
DEFAULT_CFG = {'cache_max_mb': 2048, 'asr_ahead': 8, 'media_autocache': 1,
               'cache_audio_quality': '192k', 'cache_video_quality': 'best'}
AHEAD_OK = (0, 1, 3, 5, 8, 10, 15, 20, 30)
CACHE_AUDIO_Q_OK = ('64k', '128k', '192k', 'best')
CACHE_VIDEO_Q_OK = ('360p', '480p', '720p', '1080p', 'best')
# 映射到 B 站音频码率 ID / 视频 qn 档位（best 音质取 <=30251 的 FLAC 或 192K，best 画质 None 沿用原最高清晰度）
AUDIO_AQ_MAP = {'64k': 30216, '128k': 30232, '192k': 30280, 'best': 30251}
VIDEO_QN_MAP = {'360p': 16, '480p': 32, '720p': 64, '1080p': 80, 'best': None}
META_FILE = os.path.join(paths.root_dir(), 'monitor_logs', 'media_files_meta.json')
_MEDIA_SUBTYPE_LABELS = {
    'audio_cache': '自动音频缓存',
    'mv_cache': '自动视频缓存',
    'download_audio': '下载音频',
    'download_mv': '下载MV',
}

_META_LOCK = threading.RLock()
_META_STATE = {'loaded': False, 'data': {}, 'mtime': 0.0}
_SCAN_LOCK = threading.Lock()
_SCAN_CACHE = {'ts': 0.0, 'items': []}
_BV_IN_NAME_RE = re.compile(r'BV[0-9A-Za-z]{10}')


def plan_cache_evict(files, max_bytes):
    """本地 Qwen4 第三轮产物（单测通过后收录）：按最旧 mtime 淘汰，保护 .asr.json/.srt/_delogo。"""
    def is_protected(f):
        name = os.path.basename(f['path'].replace('\\', '/'))
        return (name.endswith('.asr.json') or name.endswith('.srt')
                or '_delogo' in name or name.endswith('.json'))

    total = sum(f['size'] for f in files)
    evictable = sorted((f for f in files if not is_protected(f)),
                       key=lambda f: f['mtime'])
    plan = []
    for f in evictable:
        if total <= max_bytes:
            break
        plan.append(f['path'])
        total -= f['size']
    return plan


def get_cfg():
    cfg = dict(DEFAULT_CFG)
    try:
        with open(CFG_FILE, 'r', encoding='utf-8') as f:
            j = json.load(f)
        if isinstance(j, dict):
            cfg.update({k: j[k] for k in DEFAULT_CFG if k in j})
    except Exception:
        pass
    cfg['cache_max_mb'] = max(200, min(32768, int(cfg.get('cache_max_mb') or 2048)))
    cfg['asr_ahead'] = int(cfg.get('asr_ahead') or 0) if int(cfg.get('asr_ahead') or 0) in AHEAD_OK else 0
    cfg['media_autocache'] = int(cfg.get('media_autocache') or 0) if cfg.get('media_autocache') in (0, 1, 2, '0', '1', '2') else 1
    if str(cfg.get('cache_audio_quality') or '') not in CACHE_AUDIO_Q_OK:
        cfg['cache_audio_quality'] = '192k'
    if str(cfg.get('cache_video_quality') or '') not in CACHE_VIDEO_Q_OK:
        cfg['cache_video_quality'] = 'best'
    return cfg


def save_cfg(patch):
    cfg = get_cfg()
    for k in DEFAULT_CFG:
        if isinstance(patch, dict) and k in patch:
            cfg[k] = patch[k]
    cfg['cache_max_mb'] = max(200, min(32768, int(cfg['cache_max_mb'])))
    cfg['asr_ahead'] = int(cfg['asr_ahead']) if int(cfg['asr_ahead']) in AHEAD_OK else 0
    cfg['media_autocache'] = int(cfg['media_autocache'])
    if str(cfg.get('cache_audio_quality') or '') not in CACHE_AUDIO_Q_OK:
        cfg['cache_audio_quality'] = '192k'
    if str(cfg.get('cache_video_quality') or '') not in CACHE_VIDEO_Q_OK:
        cfg['cache_video_quality'] = 'best'
    tmp = CFG_FILE + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CFG_FILE)
    return cfg


def should_autocache(kind):
    v = int(get_cfg().get('media_autocache') or 0)
    return v == 2 or (v == 1 and kind == 'audio')


def get_audio_aq():
    """新缓存/手动下载拉流时的默认音质码率 ID（64K/128K/192K/最高原档）。"""
    return AUDIO_AQ_MAP.get(str(get_cfg().get('cache_audio_quality') or '192k'), 30280)


def get_video_qn():
    """新缓存/手动下载拉流时的默认画质 qn（None 表示最高可用清晰度）。"""
    return VIDEO_QN_MAP.get(str(get_cfg().get('cache_video_quality') or 'best'), None)


def _safe(s):
    return re.sub(r'[^0-9A-Za-z_.-]+', '_', str(s))[:80] or 'item'


def _walk_media(d, exts=MEDIA_EXTS):
    out = []
    if not os.path.isdir(d):
        return out
    for root, _, files in os.walk(d):
        for fn in files:
            p = os.path.join(root, fn)
            low = fn.lower()
            if not (low.endswith(exts) or low.endswith('.part')):
                continue
            if '_delogo' in low:
                continue
            try:
                st = os.stat(p)
                out.append((p, st.st_size, st.st_mtime))
            except Exception:
                pass
    return out


def _groups():
    return [
        ('karaoke', 'K 歌伴奏缓存', _walk_media(_KARAOKE_DIR)),
        ('asr_tmp', 'ASR 临时音频', _walk_media(_ASR_JOBS_DIR, ('.wav',))),
        ('media_cache', '播放自动落盘缓存', _walk_media(MEDIA_CACHE)),
    ]


def cache_info():
    cfg = get_cfg()
    groups = []
    total_mb = 0.0
    for gid, label, files in _groups():
        mb = round(sum(x[1] for x in files) / 1048576.0, 1)
        total_mb += mb
        groups.append({'id': gid, 'label': label, 'count': len(files), 'mb': mb})
    total_mb = round(total_mb, 1)
    dl_mb = 0.0
    if os.path.isdir(DOWNLOADS):
        for fn in os.listdir(DOWNLOADS):
            p = os.path.join(DOWNLOADS, fn)
            if os.path.isfile(p):
                try:
                    dl_mb += os.path.getsize(p) / 1048576.0
                except Exception:
                    pass
    return {
        'ok': True,
        'total_mb': total_mb,
        'limit_mb': int(cfg['cache_max_mb']),
        'over_limit': total_mb > int(cfg['cache_max_mb']),
        'groups': groups,
        'downloads_mb': round(dl_mb, 1),
        'cfg': cfg,
        'note': '识别字幕 (.asr.json/.json/.srt) 和下载到 downloads 的文件受保护，不会被自动清理。',
    }


def cache_clear(scope='all'):
    scope = (scope or 'all').lower()
    now = time.time()
    removed, freed = 0, 0
    for gid, _, files in _groups():
        if scope not in ('all', gid):
            continue
        for p, sz, mt in files:
            if now - mt < 30:
                continue  # 可能正在被播放/写入
            try:
                os.remove(p)
                removed += 1
                freed += sz
            except Exception:
                pass
    return {'ok': True, 'removed': removed, 'freed_mb': round(freed / 1048576.0, 1), 'info': cache_info()}


def enforce_lru():
    try:
        cfg = get_cfg()
        lim = int(cfg['cache_max_mb']) * 1048576
        now = time.time()
        files = [{'path': p, 'size': sz, 'mtime': mt} for _, _, fs in _groups() for (p, sz, mt) in fs if now - mt >= 60]
        plan = plan_cache_evict(files, lim)
        for p in plan:
            try:
                os.remove(p)
            except Exception:
                pass
    except Exception:
        pass


def _norm_path(p):
    return os.path.normpath(os.path.abspath(str(p)))


def _meta_read_locked():
    p = META_FILE
    try:
        mt = os.path.getmtime(p)
    except Exception:
        mt = 0.0
    if _META_STATE['loaded'] and mt == _META_STATE['mtime']:
        return _META_STATE['data']
    data = {}
    if mt > 0:
        try:
            with open(p, 'r', encoding='utf-8') as f:
                j = json.load(f)
            if isinstance(j, dict):
                raw = j.get('files') if isinstance(j.get('files'), dict) else j
                if isinstance(raw, dict):
                    for k, v in raw.items():
                        if isinstance(v, dict) and ('key' in v or 'source_type' in v or 'kind' in v):
                            data[_norm_path(k)] = dict(v)
        except Exception:
            # 并发写入瞬间读取失败时保留内存中已有数据，避免覆盖丢失
            data = dict(_META_STATE['data'])
    _META_STATE['data'] = data
    _META_STATE['mtime'] = mt
    _META_STATE['loaded'] = True
    return data


def _meta_write_locked():
    p = META_FILE
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = '%s.tmp.%d' % (p, os.getpid())
    with open(tmp, 'w', encoding='utf-8', newline='\n') as f:
        json.dump(_META_STATE['data'], f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)
    try:
        _META_STATE['mtime'] = os.path.getmtime(p)
    except Exception:
        pass


def _memory_title_maps():
    """只读内存曲库（STATE['items'] 与 ADHOC_ITEMS），绝不触发 find_item / item_from_bvid 等网络请求。"""
    by_key, by_bvid = {}, {}
    try:
        import sys
        app_mod = sys.modules.get('app')
        if app_mod is None:
            return by_key, by_bvid
        lock = getattr(app_mod, 'LOCK', None)
        items, adhoc = [], []
        if lock is not None:
            with lock:
                items = list((getattr(app_mod, 'STATE', {}) or {}).get('items') or [])
                adhoc = list((getattr(app_mod, 'ADHOC_ITEMS', {}) or {}).values())
        else:
            items = list((getattr(app_mod, 'STATE', {}) or {}).get('items') or [])
        for it in items + adhoc:
            if not isinstance(it, dict):
                continue
            t = str(it.get('title') or '').strip()
            if not t:
                continue
            k = str(it.get('key') or '').strip()
            b = str(it.get('bvid') or '').strip()
            if k and k not in by_key:
                by_key[k] = t
            if b and b not in by_bvid:
                by_bvid[b] = t
    except Exception:
        pass
    return by_key, by_bvid


def _title_for_key_memory(key, by_key=None, by_bvid=None):
    k = str(key or '').strip()
    if not k:
        return ''
    if by_key is None or by_bvid is None:
        by_key, by_bvid = _memory_title_maps()
    if k in by_key:
        return by_key[k]
    base = k.split('#', 1)[0]
    if base in by_bvid:
        return by_bvid[base]
    m = _BV_IN_NAME_RE.search(k)
    if m and m.group(0) in by_bvid:
        return by_bvid[m.group(0)]
    return ''


def _media_subtype(path, kind, source_type):
    low = str(path).lower()
    is_mv = (kind == 'mv') or (kind != 'audio' and low.endswith(('.mp4', '.webm')))
    if source_type == 'download':
        return 'download_mv' if is_mv else 'download_audio'
    return 'mv_cache' if is_mv else 'audio_cache'


def _ok_media_file(p, min_size=10240):
    try:
        if not p or str(p).lower().endswith('.part') or not os.path.isfile(p):
            return False
        return os.path.getsize(p) > min_size
    except Exception:
        return False


def _record_media_index(path, key, title, kind, source_type, quality=None):
    try:
        import moni_log as _ml
        ap = _norm_path(path)
        sz_mb = round(os.path.getsize(ap) / 1048576.0, 2) if os.path.isfile(ap) else 0.0
        subtype = _media_subtype(ap, kind, source_type)
        _ml.record_artifact(
            'media', key, title or key, [ap],
            extra={
                'subtype': subtype,
                'source_type': source_type,
                'size_mb': sz_mb,
                'kind': kind,
                'quality': quality,
                'name': os.path.basename(ap),
            },
        )
    except Exception:
        pass


def register_media_file(path, key, title=None, kind='audio', source_type='autocache', quality=None):
    """把本地媒体文件的绝对路径、关联 key、歌名与来源持久登记到 media_files_meta.json，并同步成果索引。"""
    if not path:
        return None
    ap = _norm_path(path)
    key_s = str(key or '').strip()
    if not key_s:
        m = _BV_IN_NAME_RE.search(os.path.basename(ap))
        key_s = m.group(0) if m else ''
    kind_s = 'mv' if kind in ('mv', 'video') else 'audio'
    src_s = 'download' if source_type == 'download' else 'autocache'
    with _META_LOCK:
        data = _meta_read_locked()
        old = data.get(ap) or {}
        title_s = str(title or '').strip() or str(old.get('title') or '').strip() or _title_for_key_memory(key_s)
        if not title_s:
            title_s = os.path.splitext(os.path.basename(ap))[0]
        entry = {
            'key': key_s,
            'title': title_s[:200],
            'kind': kind_s,
            'source_type': src_s,
            'quality': quality if quality is not None else old.get('quality'),
            'ts': time.time(),
        }
        data[ap] = entry
        if len(data) > 20000:
            ordered = sorted(data.items(), key=lambda kv: float((kv[1] or {}).get('ts') or 0), reverse=True)
            _META_STATE['data'] = dict(ordered[:20000])
        try:
            _meta_write_locked()
        except Exception:
            pass
        _SCAN_CACHE['ts'] = 0.0
    if key_s and os.path.isfile(ap):
        _record_media_index(ap, key_s, entry['title'], kind_s, src_s, quality=entry['quality'])
    return dict(entry)


def _match_files_by_key(dir_path, key, exts):
    """在目录（含子目录）中按完整 BV/key 或文件名末尾 `_<key前10位>` 匹配媒体文件，忽略 .part，按 mtime 新到旧排序。"""
    key_s = str(key or '').strip()
    if not key_s or not dir_path or not os.path.isdir(dir_path):
        return []
    exts_l = tuple(str(e).lower() for e in (exts or ('.m4a', '.mp4')) if e)
    base_key = key_s.split('#', 1)[0]
    m_bv = _BV_IN_NAME_RE.search(key_s)
    bv = m_bv.group(0) if m_bv else (base_key if base_key.startswith('BV') and len(base_key) == 12 else '')
    k10 = key_s[:10]
    # 分P隔离：#pN 只匹配带该 P 标记的文件；不带 #p 的基础 key 也不误拿其它分P的文件
    _pm = re.search(r'#p(\d+)$', key_s, re.I)
    req_page = int(_pm.group(1)) if _pm else 1
    tag_rx = re.compile(r'[#_]p(\d+)(?!\d)', re.I)
    hits = []
    try:
        for root, dirs, files in os.walk(dir_path):
            dirs[:] = [d for d in dirs if not d.startswith('_dl_tmp_')]
            for fn in files:
                low = fn.lower()
                if low.endswith('.part') or '.part' in low or not low.endswith(exts_l):
                    continue
                stem = fn[:-len(os.path.splitext(fn)[1])] if '.' in fn else fn
                matched = False
                tags = [int(x) for x in tag_rx.findall(stem)]
                if tags:
                    # 文件名自带分P标记时，页码必须与请求一致（基础 P1 key 也不可匹配 _p2）
                    matched = bool(bv and bv in fn and req_page in tags)
                elif req_page > 1:
                    # 显式请求 #p2 及以上时，绝不拿无分P标记的（默认P1）文件
                    matched = False
                elif key_s in fn or base_key in fn or (bv and bv in fn):
                    matched = True
                elif k10 and (stem.endswith('_' + k10) or stem == k10):
                    matched = not tags
                if matched:
                    p = _norm_path(os.path.join(root, fn))
                    try:
                        hits.append((os.path.getmtime(p), p))
                    except Exception:
                        pass
    except Exception:
        pass
    hits.sort(key=lambda x: -x[0])
    return [p for _, p in hits]


def find_download_file(key, kind='audio', exts=None):
    """返回 downloads 目录中属于该 key 且完整的已下载文件绝对路径（>10KB），没有则 None。"""
    k_mv = kind in ('mv', 'video')
    if exts is None:
        exts = ('.mp4',) if k_mv else ('.m4a',)
    for p in _match_files_by_key(DOWNLOADS, key, exts):
        if _ok_media_file(p):
            return p
    return None


def lookup_local_media(key, kind='audio', allow_downloads=True):
    """查找本地可直接播放的完整媒体文件：优先 media_cache 自动缓存，其次 downloads 已下载文件。纯本地零网络。"""
    key_s = str(key or '').strip()
    if not key_s:
        return None
    is_mv = kind in ('mv', 'video')
    safe_k = _safe(key_s)
    if not is_mv:
        # 1) 自动缓存目录固定命名
        for ext in ('.m4a', '.mp3', '.flac'):
            p = os.path.join(MEDIA_CACHE, safe_k + ext)
            if _ok_media_file(p):
                return _norm_path(p)
        # 2) 自动缓存元数据与目录兜底（兼容特殊文件名）
        with _META_LOCK:
            meta = dict(_meta_read_locked())
        meta_audio = []
        for fp, m in meta.items():
            if (m.get('key') or '') == key_s and m.get('source_type') != 'download' and str(fp).lower().endswith(('.m4a', '.mp3', '.flac')):
                if _ok_media_file(fp):
                    meta_audio.append((float(m.get('ts') or 0), fp))
        for _, fp in sorted(meta_audio, key=lambda x: -x[0]):
            return fp
        for ext in ('.m4a', '.mp3', '.flac'):
            for p in _match_files_by_key(MEDIA_CACHE, key_s, (ext,)):
                if _ok_media_file(p):
                    return p
        # 3) downloads 已下载音频复用
        if allow_downloads:
            for ext in ('.m4a', '.mp3', '.flac'):
                dl = find_download_file(key_s, kind='audio', exts=(ext,))
                if dl:
                    return dl
    else:
        p = os.path.join(MEDIA_CACHE, safe_k + '.mp4')
        if _ok_media_file(p):
            return _norm_path(p)
        with _META_LOCK:
            meta = dict(_meta_read_locked())
        meta_mv = []
        for fp, m in meta.items():
            if (m.get('key') or '') == key_s and m.get('source_type') != 'download' and str(fp).lower().endswith('.mp4'):
                if _ok_media_file(fp):
                    meta_mv.append((float(m.get('ts') or 0), fp))
        for _, fp in sorted(meta_mv, key=lambda x: -x[0]):
            return fp
        for p in _match_files_by_key(MEDIA_CACHE, key_s, ('.mp4',)):
            if _ok_media_file(p):
                return p
        if allow_downloads:
            dl = find_download_file(key_s, kind='mv', exts=('.mp4',))
            if dl:
                return dl
    return None


def local_audio_path(key):
    p = os.path.join(MEDIA_CACHE, _safe(key) + '.m4a')
    return p if os.path.isfile(p) else None


def local_video_path(key, allow_downloads=True):
    return lookup_local_media(key, 'mv', allow_downloads=allow_downloads)


def make_tee(kind, key):
    """流式响应时旁路落盘；完整读完(ok=True 且 EOF)且 >10KB 才改名为正式文件并登记索引。

    若正式缓存文件已存在（>10KB），直接返回空操作，绝不重复写盘覆盖已有完整缓存。
    """
    is_mv = kind in ('mv', 'video')
    kind_n = 'mv' if is_mv else 'audio'
    os.makedirs(MEDIA_CACHE, exist_ok=True)
    ext = '.mp4' if is_mv else '.m4a'
    final = os.path.join(MEDIA_CACHE, _safe(key) + ext)
    if _ok_media_file(final):
        with _META_LOCK:
            known = _norm_path(final) in _meta_read_locked()
        if not known:
            threading.Thread(target=lambda: register_media_file(
                final, key, kind=kind_n, source_type='autocache'), daemon=True).start()

        def _noop_write(_chunk):
            return None

        def _noop_finish(_ok):
            return None

        return _noop_write, _noop_finish

    part = final + '.part'
    st = {'fp': None, 'n': 0}

    def write_chunk(chunk):
        try:
            if st['fp'] is None:
                st['fp'] = open(part, 'wb')
            st['fp'].write(chunk)
            st['n'] += len(chunk)
        except Exception:
            pass

    def finish(ok):
        try:
            if st['fp'] is not None:
                st['fp'].close()
                st['fp'] = None
            # 只有调用方确认完整读完到 EOF 且体积合格才入库正式缓存，杜绝半截文件被当成正式缓存
            if ok and st['n'] > 10240 and os.path.isfile(part):
                os.replace(part, final)
                try:
                    register_media_file(final, key, kind=kind_n, source_type='autocache')
                except Exception:
                    pass
                threading.Thread(target=enforce_lru, daemon=True).start()
            elif os.path.exists(part):
                os.remove(part)
        except Exception:
            pass

    return write_chunk, finish


def serve_local(handler, path, head_only=False, download_name=None, content_type=None):
    try:
        size = os.path.getsize(path)
    except Exception:
        handler.send_response(404)
        handler.end_headers()
        return
    if content_type is None:
        low = path.lower()
        content_type = ('audio/mp4' if low.endswith(('.m4a', '.mp4')) else 'audio/mpeg')
    rng = handler.headers.get('Range')
    start, end = 0, size - 1
    code = 200
    if rng:
        m = re.match(r'bytes=(\d*)-(\d*)', rng)
        if m:
            if m.group(1) == '':
                # 最后 N 字节
                n = int(m.group(2) or 0)
                start = max(0, size - n)
            else:
                start = int(m.group(1))
                if m.group(2):
                    end = min(size - 1, int(m.group(2)))
            if start >= size or end < start:
                handler.send_response(416)
                handler.send_header('Content-Range', 'bytes */%d' % size)
                handler.send_header('Content-Length', '0')
                handler.end_headers()
                return
            code = 206
    handler.send_response(code)
    handler.send_header('Content-Type', content_type)
    handler.send_header('Accept-Ranges', 'bytes')
    handler.send_header('Content-Length', str(end - start + 1))
    if code == 206:
        handler.send_header('Content-Range', 'bytes %d-%d/%d' % (start, end, size))
    if download_name:
        fn_ascii = re.sub(r'[^0-9A-Za-z._-]+', '_', download_name)
        fn_q = urllib.parse.quote(download_name)
        handler.send_header('Content-Disposition', "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (fn_ascii, fn_q))
    handler.end_headers()
    if head_only:
        return
    with open(path, 'rb') as f:
        f.seek(start)
        rem = end - start + 1
        while rem > 0:
            chunk = f.read(min(262144, rem))
            if not chunk:
                break
            try:
                handler.wfile.write(chunk)
            except Exception:
                break
            rem -= len(chunk)


def serve_download(handler, name, head_only=False):
    fn = os.path.basename(urllib.parse.unquote(name))
    p = os.path.join(DOWNLOADS, fn)
    if not os.path.isfile(p):
        handler.send_response(404)
        handler.end_headers()
        return
    serve_local(handler, p, head_only=head_only, download_name=fn)


def start_download(item, kind='audio', quality=None):
    import app
    key = str(item.get('key') or item.get('bvid') or '')
    title = str(item.get('title') or key)
    kind = 'mv' if kind in ('mv', 'video') else 'audio'
    ext = '.mp4' if kind == 'mv' else '.m4a'
    safe_t = re.sub(r'[\\/:*?"<>|\r\n]+', '_', title).strip()[:60] or key
    fname = safe_t + '_' + key[:10] + ext
    final = os.path.join(DOWNLOADS, fname)
    os.makedirs(DOWNLOADS, exist_ok=True)
    url = '/downloads/' + urllib.parse.quote(fname)
    with _LOCK:
        for j in JOBS.values():
            if j['key'] == key and j['kind'] == kind and j['status'] == 'downloading':
                return {'ok': True, 'started': True, 'job': j, 'msg': '这首歌已在下载中'}

    # 本地已有下载文件直接复用：先精确文件名，再按 BV / key 前缀兜底匹配其它标题前缀的同曲文件，绝不重下
    existing = _norm_path(final) if _ok_media_file(final) else find_download_file(key, kind=kind, exts=(ext,))
    if existing:
        ex_path = _norm_path(existing)
        try:
            sz_bytes = os.path.getsize(ex_path)
        except Exception:
            sz_bytes = 0
        ex_name = os.path.basename(ex_path)
        ex_url = '/downloads/' + urllib.parse.quote(ex_name)
        j = {'key': key, 'title': title, 'kind': kind, 'status': 'done', 'progress': 100,
             'url': ex_url, 'name': ex_name, 'size_mb': round(sz_bytes / 1048576.0, 1),
             'path': ex_path, 'cached_local': True}
        with _LOCK:
            JOBS[key + ':' + kind] = j
        subtype = 'download_mv' if kind == 'mv' else 'download_audio'
        try:
            register_media_file(ex_path, key, title=title, kind=kind, source_type='download', quality=quality)
        except Exception:
            pass
        try:
            import moni_log as _ml
            _ml.record_artifact('media', key, title, [ex_path],
                                extra={'subtype': subtype, 'size_mb': round(sz_bytes / 1048576.0, 2),
                                       'source_type': 'download', 'name': ex_name})
            _ml.log_throttled(
                'media', '重复下载复用本地文件',
                'dl_reuse:%s:%s' % (key, kind), min_interval=30.0,
                detail='重复下载已拦截复用本地文件，未重新从网络下载（%.2f MB）：%s' % (sz_bytes / 1048576.0, ex_path),
                files=[ex_path], status='ok')
        except Exception:
            pass
        return {
            'ok': True, 'done': True, 'cached_local': True, 'existing_path': ex_path,
            'job': j, 'url': ex_url, 'path': ex_path,
            'msg': '本地已有该视频/音频文件，直接复用未重复下载',
        }

    j = {'key': key, 'title': title, 'kind': kind, 'status': 'downloading', 'progress': 0,
         'url': '', 'name': fname, 'size_mb': 0}
    with _LOCK:
        JOBS[key + ':' + kind] = j

    def run():
        part = final + '.part'
        try:
            if kind == 'mv':
                qn = get_video_qn()
                if quality:
                    try:
                        qn = int(quality)
                    except Exception:
                        pass
                ent = app.fetch_video(item, qn=qn)
            else:
                aq = get_audio_aq()
                if quality:
                    try:
                        aq = int(quality)
                    except Exception:
                        pass
                ent = app.fetch_playurl(item, aq=aq)
            u = (ent.get('urls') or [''])[0]
            if not u:
                raise RuntimeError('没有拿到播放地址')
            headers = {'User-Agent': app.UA, 'Referer': 'https://www.bilibili.com/', 'Origin': 'https://www.bilibili.com'}
            ck = app.full_cookie()
            if ck:
                headers['Cookie'] = ck
            req = urllib.request.Request(u, headers=headers)
            got = 0
            with urllib.request.urlopen(req, timeout=60) as resp, open(part, 'wb') as f:
                total = int(resp.headers.get('Content-Length') or 0)
                while True:
                    buf = resp.read(262144)
                    if not buf:
                        break
                    f.write(buf)
                    got += len(buf)
                    if total > 0:
                        j['progress'] = min(99, int(got * 100 / total))
                        j['size_mb'] = round(got / 1048576.0, 1)
            os.replace(part, final)
            j.update({'status': 'done', 'progress': 100, 'url': url, 'size_mb': round(got / 1048576.0, 1),
                      'path': _norm_path(final)})
            try:
                register_media_file(final, key, title=title, kind=kind, source_type='download', quality=quality)
                import moni_log as _ml
                _ml.record_artifact(
                    'media', key, title, [final],
                    extra={'subtype': ('download_mv' if kind == 'mv' else 'download_audio'),
                           'size_mb': round(got / 1048576.0, 2), 'source_type': 'download', 'name': fname})
            except Exception:
                pass
        except Exception as e:
            try:
                if os.path.exists(part):
                    os.remove(part)
            except Exception:
                pass
            j.update({'status': 'error', 'error': str(e)[:120]})

    threading.Thread(target=run, daemon=True).start()
    return {'ok': True, 'started': True, 'job': j, 'msg': '开始下载到 downloads 文件夹'}


def scan_local_media_files(force=False):
    """扫描 media_cache 与 downloads（含子目录）的全部本地媒体文件，返回统一元数据列表（10 秒缓存，零网络）。"""
    now = time.time()
    with _SCAN_LOCK:
        if not force and now - _SCAN_CACHE['ts'] < 10.0 and _SCAN_CACHE['items']:
            return [dict(x) for x in _SCAN_CACHE['items']]
        exts = ('.m4a', '.mp3', '.mp4', '.wav', '.flac', '.webm', '.m4s')
        by_key, by_bvid = _memory_title_maps()
        prefix10 = {}
        for k in by_key:
            if len(k) >= 10:
                prefix10.setdefault(k[:10], k)
        with _META_LOCK:
            meta = dict(_meta_read_locked())
        out = []
        new_meta = {}
        for base_dir, source_type in ((MEDIA_CACHE, 'autocache'), (DOWNLOADS, 'download')):
            if not os.path.isdir(base_dir):
                continue
            try:
                walker = os.walk(base_dir)
                for root, dirs, files in walker:
                    dirs[:] = [d for d in dirs if not d.startswith('_dl_tmp_')]
                    for fn in files:
                        low = fn.lower()
                        if low.endswith('.part') or '.part' in low or '_delogo' in low or not low.endswith(exts):
                            continue
                        p = _norm_path(os.path.join(root, fn))
                        try:
                            st = os.stat(p)
                        except Exception:
                            continue
                        m = meta.get(p) or new_meta.get(p) or {}
                        ext = os.path.splitext(fn)[1].lower()
                        kind_m = m.get('kind') if m.get('kind') in ('audio', 'mv') else ('mv' if ext in ('.mp4', '.webm') else 'audio')
                        if ext == '.mp4':
                            kind_m = 'mv'
                        subtype = _media_subtype(p, kind_m, source_type)
                        key_s = str(m.get('key') or '').strip()
                        if not key_s:
                            mbv = _BV_IN_NAME_RE.search(fn)
                            if mbv:
                                key_s = mbv.group(0)
                            else:
                                for k10, full_k in prefix10.items():
                                    if '_' + k10 in fn or fn.endswith(k10 + ext):
                                        key_s = full_k
                                        break
                        title_s = str(m.get('title') or '').strip()
                        # 若 meta 里暂存的是 key/BV 占位名，而内存曲库已有真实歌名，自动升级为真实歌名
                        title_is_key = (not title_s) or (key_s and title_s in (key_s, _safe(key_s)))
                        if not title_is_key and _BV_IN_NAME_RE.fullmatch(title_s or ''):
                            title_is_key = True
                        if title_is_key and key_s:
                            real_t = _title_for_key_memory(key_s, by_key, by_bvid)
                            if real_t:
                                title_s = real_t
                        if not title_s:
                            stem = os.path.splitext(fn)[0]
                            if key_s and stem.endswith('_' + key_s[:10]):
                                title_s = stem[:-(len(key_s[:10]) + 1)] or stem
                            else:
                                title_s = stem
                        mtime = float(st.st_mtime or 0)
                        row = {
                            'path': p,
                            'name': fn,
                            'key': key_s,
                            'title': title_s,
                            'kind': kind_m,
                            'source_type': source_type,
                            'subtype': subtype,
                            'type_label': _MEDIA_SUBTYPE_LABELS.get(subtype, '音视频文件'),
                            'size_mb': round(st.st_size / 1048576.0, 2),
                            'mtime': mtime,
                            'exists': True,
                        }
                        out.append(row)
                        if p not in meta and p not in new_meta:
                            new_meta[p] = {
                                'key': key_s,
                                'title': title_s,
                                'kind': kind_m,
                                'source_type': source_type,
                                'quality': None,
                                'ts': mtime or now,
                            }
            except Exception:
                continue
        out.sort(key=lambda r: -(r.get('mtime') or 0))
        _SCAN_CACHE['ts'] = time.time()
        _SCAN_CACHE['items'] = [dict(x) for x in out]
        if new_meta:
            try:
                with _META_LOCK:
                    cur = _meta_read_locked()
                    for k, v in new_meta.items():
                        if k not in cur:
                            cur[k] = v
                    _meta_write_locked()
            except Exception:
                pass
        return [dict(x) for x in out]


def media_status(key=None):
    with _LOCK:
        jobs = sorted(JOBS.values(), key=lambda x: 0 if x.get('status') == 'downloading' else 1)[:12]
    files = []
    os.makedirs(DOWNLOADS, exist_ok=True)
    for fn in sorted(os.listdir(DOWNLOADS), key=lambda x: -os.path.getmtime(os.path.join(DOWNLOADS, x)) if os.path.exists(os.path.join(DOWNLOADS, x)) else 0):
        p = os.path.join(DOWNLOADS, fn)
        if not os.path.isfile(p) or fn.endswith('.part'):
            continue
        try:
            files.append({'name': fn, 'size_mb': round(os.path.getsize(p) / 1048576.0, 1),
                          'url': '/downloads/' + urllib.parse.quote(fn),
                          'mtime': int(os.path.getmtime(p))})
        except Exception:
            pass
        if len(files) >= 30:
            break
    return {'ok': True, 'jobs': jobs, 'files': files, 'downloads_dir': DOWNLOADS}
