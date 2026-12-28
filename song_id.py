#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""听歌识曲（音频指纹识曲，非语音转写）：

- 用 shazamio_core（Rust 指纹签名）+ Shazam 官方在线接口识别视频里真实 BGM 的歌名与歌手。
- 单 worker 串行低负载队列：支持当前曲手动插队、队列后面 N 首自动预识别。
- 识别后从网易云曲库的「别名 alia / 译名 tns」提取出处（如「TV动画《刻刻》片头曲」），生成搜索关键词与一键搜索链接。
- 自动按真实歌名+歌手搜歌词并用音频起音能量自动对轴写入歌词缓存；覆盖前自动备份原匹配，支持一键恢复。
"""
import os
import re
import sys
import json
import time
import uuid
import gzip
import shutil
import contextlib as _contextlib
import zipfile
import asyncio
import difflib
import platform
import tempfile
import threading
import subprocess
import urllib.parse
import urllib.request
import urllib.error
from concurrent.futures import ThreadPoolExecutor, as_completed

import app
import paths
import lyrics as lyr

LYRIC_DIR = paths.dir('lyrics')
os.makedirs(LYRIC_DIR, exist_ok=True)

ACTIVE_STATES = ('queued', 'extracting', 'recognizing', 'origin', 'lyrics')
MAX_PREFETCH_PENDING = 6
MAX_QUEUE_TOTAL = 12            # 待处理队列总上限（不含正在执行的 1 首）
AUTO_PENDING_MAX = 2            # 前端自动预识别最多保留 2 个待办，多余自动请求直接合并丢弃
USER_BATCH_PENDING_MAX = 8      # 用户手动点击「识别当前队列」最多保留 8 个待办
AUTO_RETRY_TTL = 900.0          # 自动来源 15 分钟内已识过/已失败过的同 key 直接复用结果，不重复烧算力
_LAST_DROP_LOG = [0.0]          # 限流丢弃日志节流（避免每 6 秒刷错误日志）
MAX_AUTO_DUR = 3600.0          # 超过 1 小时的合集不自动预识别，避免反复拉大文件
NOTFOUND_TTL = 7 * 86400.0     # 未匹配结果缓存 7 天，避免自动预识别反复刷同一首冷门曲
ERR_COOLDOWN_AUTO = 600.0
WINDOW_SEC = 12
SID_CACHE_VER = 2              # W61-F1 识曲持久化缓存版本：v2 起记录置信度/标题冲突/候选摘要；版本不符视为失效重识
ERR_CACHE_TTL = 120.0          # W61-F1 瞬时失败（429/网络/切片超时）负缓存 120 秒：同一 BV 冷却期内不重复烧 Shazam
TITLE_CONFLICT_SIM = 0.34      # W61-F1 Shazam 歌名与视频标题/分P/UP 相似度低于此值视为「明显冲突」
CONF_TRUST_MIN = 0.62          # W61-F1 标题冲突时需达到该置信度才允许自动候选歌词；否则只保留面板手动确认

_SHAZAM_UA = 'Dalvik/2.1.0 (Linux; U; Android 5.0.2; VS980 4G Build/LRX22G)'

_LOCK = threading.RLock()
_QUEUE = []
_STATUS = {}
_CANCEL_VER = {}     # key -> int 取消版本号，递增即作废正在执行/排队的识曲任务


class _SongIdCancelled(Exception):
    pass


def _cver(key):
    with _LOCK:
        return int(_CANCEL_VER.get(key, 0) or 0)


def _sab(key, entry=None):
    try:
        import lyric_task_manager as _tm_s
        if _tm_s.is_current_thread_cancelled(key):
            return True
    except Exception:
        pass
    if entry is not None and entry.get('cver') is not None:
        return int(entry.get('cver') or 0) != _cver(key)
    return False


def cancel(keys=None, exclude_keys=None, reason='manual_cancel'):
    """取消识曲任务：立即清空匹配队列、递增取消版本，运行中的识曲在切片/采样/写盘检查点立即退出。"""
    now = time.time()
    ex = set(exclude_keys or ())
    kset = set(str(k) for k in (keys or []) if k)
    with _LOCK:
        cand = set(kset)
        if keys is None:
            cand = {e['key'] for e in _QUEUE} | {k for k, st in _STATUS.items()
                                                 if isinstance(st, dict) and st.get('state') in ACTIVE_STATES}
        cand -= ex
        for k in cand:
            _CANCEL_VER[k] = int(_CANCEL_VER.get(k, 0) or 0) + 1
        _QUEUE[:] = [e for e in _QUEUE if e['key'] not in cand]
        for k in cand:
            _STATUS[k] = {'ok': False, 'key': k, 'state': 'cancelled', 'status': 'cancelled',
                          'stage': '识曲已取消（切歌/刷新）', 'cancelled': True,
                          'error': str(reason or 'cancelled')[:80], 'finished': now, 'ts': now}
    return {'ok': True, 'cancelled_keys': sorted(cand), 'ts': now}


def _run_ff_abort(cmd, timeout, ab):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    t_p = time.time()
    try:
        while proc.poll() is None:
            if ab():
                proc.kill()
                proc.wait(timeout=5)
                raise _SongIdCancelled('已取消')
            if time.time() - t_p > timeout:
                proc.kill()
                proc.wait(timeout=5)
                raise RuntimeError('ffmpeg 切片超时')
            time.sleep(0.2)
    finally:
        if proc.poll() is None:
            proc.kill()
    return proc.returncode
_WORKER_ALIVE = False
_SETUP_LOCK = threading.Lock()
_SETUP = {'state': 'idle', 'error': '', 'msg': ''}

_ORIGIN_HINT_RE = re.compile(
    r'OP|ED|OP\s*[:：]|片头|片尾|插曲|主题曲|主题歌|动画|动漫|游戏|剧场|番剧|电影|特摄|电视剧|插入歌|OST',
    re.I)
_KANA_ONLY_RE = re.compile(r'^[ぁ-んァ-ヶー\s]+$')
_INTERLUDE_RE = re.compile(r'^(?:interlude|intro|prologue|prelude)\b', re.I)
# W17-L：识曲/曲库返回「伴奏/纯音乐/卡拉OK/消音」等非人声版本名 → 不套用其歌词
_SID_INST_NAME_RE = re.compile(r'伴奏|纯音乐|instrumental|karaoke|卡拉\s*[oO][kK]|消音|无人声|无唱词|off\s*vocal|演奏版|(?<![A-Za-z])inst\.?(?![A-Za-z])', re.I)


def _safe(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')


def result_path(key):
    return os.path.join(LYRIC_DIR, _safe(key) + '.songid.json')


def lyric_result_path(key):
    return os.path.join(LYRIC_DIR, _safe(key) + '.songid_lyric.json')


def backup_path(key):
    return os.path.join(LYRIC_DIR, _safe(key) + '.presongid.json')


def _read_json(p):
    try:
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except Exception:
        return None


def _write_json(p, data):
    tmp = p + '.tmp%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


def read_result(key):
    return _read_json(result_path(key))


# ----------------------------------------------------------------------------
# 指纹核心库加载与按需自举（纯标准库下载官方 wheel，不依赖 aiohttp / pip）
# ----------------------------------------------------------------------------
def _runtime_dir():
    return os.path.join(paths.dir('asr'), 'runtime_pkgs')


def _core_dirs():
    dirs = [
        os.path.join(paths.SOURCE_DIR, 'runtime_pkgs'),
        _runtime_dir(),
        os.path.join(paths.RESOURCE_DIR, 'runtime_pkgs'),
        paths.RESOURCE_DIR,
    ]
    return dirs


def _import_core():
    import importlib
    try:
        import shazamio_core as sc
        return sc
    except Exception:
        pass
    for d in _core_dirs():
        if os.path.isdir(os.path.join(d, 'shazamio_core')) or os.path.isfile(os.path.join(d, 'shazamio_core.pyd')):
            if d not in sys.path:
                sys.path.insert(0, d)
            importlib.invalidate_caches()
            try:
                import shazamio_core as sc
                return sc
            except Exception:
                continue
    return None


def core_ready():
    return _import_core() is not None


def setup_state():
    with _SETUP_LOCK:
        st = dict(_SETUP)
    st['engine'] = core_ready()
    return st


def start_setup():
    with _SETUP_LOCK:
        if core_ready():
            _SETUP.update({'state': 'done', 'error': '', 'msg': '识曲组件已就绪'})
            return setup_state()
        if _SETUP.get('state') == 'installing':
            return setup_state()
        _SETUP.update({'state': 'installing', 'error': '', 'msg': '正在下载识曲指纹核心库…'})

    def _job():
        try:
            if platform.machine().lower() not in ('amd64', 'x86_64'):
                raise RuntimeError('当前 CPU 架构暂不支持自动安装，请使用 64 位 Windows')
            ver = '%d.%d' % (sys.version_info[0], sys.version_info[1])
            if sys.version_info < (3, 10):
                raise RuntimeError('识曲组件要求 Python 3.10 及以上（当前 %s）' % ver)
            idx_urls = [
                'https://mirrors.aliyun.com/pypi/simple/shazamio-core/',
                'https://pypi.org/simple/shazamio-core/',
            ]
            wheel_url = ''
            # 优先 PyPI JSON 精确找 cp310-abi3-win_amd64 轮子
            for meta_url in ('https://pypi.org/pypi/shazamio-core/json',
                             'https://mirrors.aliyun.com/pypi/json/shazamio-core'):
                try:
                    req = urllib.request.Request(meta_url, headers={'User-Agent': _SHAZAM_UA})
                    with urllib.request.urlopen(req, timeout=15) as r:
                        j = json.loads(r.read().decode('utf-8', 'replace'))
                    urls = (j.get('urls')) or []
                    for u in urls:
                        fn = u.get('filename') or ''
                        if 'win_amd64' in fn and ('abi3' in fn or ('cp%d%d' % sys.version_info[:2]) in fn) and fn.endswith('.whl'):
                            wheel_url = u['url']
                            break
                    if wheel_url:
                        break
                except Exception:
                    continue
            if not wheel_url:
                raise RuntimeError('找不到适配当前环境的识曲组件安装包')
            with _SETUP_LOCK:
                _SETUP['msg'] = '正在下载并安装识曲组件…'
            with tempfile.TemporaryDirectory(prefix='shz_setup_') as td:
                whl = os.path.join(td, 'core.whl')
                req = urllib.request.Request(wheel_url, headers={'User-Agent': _SHAZAM_UA})
                with urllib.request.urlopen(req, timeout=90) as r, open(whl, 'wb') as f:
                    shutil.copyfileobj(r, f)
                dst = _runtime_dir()
                os.makedirs(dst, exist_ok=True)
                with zipfile.ZipFile(whl, 'r') as zf:
                    zf.extractall(dst)
            if not core_ready():
                raise RuntimeError('组件解压后加载失败，请重启播放器后再试')
            with _SETUP_LOCK:
                _SETUP.update({'state': 'done', 'error': '', 'msg': '识曲组件安装完成'})
        except Exception as e:
            with _SETUP_LOCK:
                _SETUP.update({'state': 'error', 'error': str(e)[:160], 'msg': '安装失败'})
            app.log('song_id setup error:', repr(e)[:160])

    threading.Thread(target=_job, name='song-id-setup', daemon=True).start()
    return setup_state()


# ----------------------------------------------------------------------------
# 音频提取与 Shazam 识别
# ----------------------------------------------------------------------------
def _ffmpeg_bin():
    p = paths.resource_path('ffmpeg.exe')
    if p and os.path.exists(p):
        return p
    alt = os.path.join(os.path.dirname(os.path.abspath(paths.SOURCE_DIR)), 'tools', 'ffmpeg.exe')
    if os.path.exists(alt):
        return alt
    return shutil.which('ffmpeg') or 'ffmpeg'


def _local_audio(key):
    try:
        import cache_media as cm
        p = cm.local_audio_path(key)
        if p and os.path.exists(p) and os.path.getsize(p) > 10000:
            return p
    except Exception:
        pass
    return None


def _download_m4s(item, dst, should_abort=None):
    ent = app.fetch_playurl(item)
    urls = (ent or {}).get('urls') or []
    if not urls:
        raise RuntimeError('拿不到音频流地址')
    last = ''
    for u in urls[:3]:
        if should_abort and should_abort():
            raise _SongIdCancelled('已取消')
        try:
            req = urllib.request.Request(u, headers={
                'User-Agent': app.UA, 'Referer': 'https://www.bilibili.com/',
                'Origin': 'https://www.bilibili.com',
            })
            with urllib.request.urlopen(req, timeout=25) as r, open(dst, 'wb') as f:
                while True:
                    if should_abort and should_abort():
                        raise _SongIdCancelled('已取消')
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
            if os.path.getsize(dst) > 10000:
                return dst
        except _SongIdCancelled:
            raise
        except Exception as e:
            last = repr(e)[:100]
    raise RuntimeError('音频下载失败：' + last)


async def _sig_async(sc, wav, seg_sec):
    rec = sc.Recognizer(segment_duration_seconds=int(seg_sec))
    return await rec.recognize_path(value=wav, options=sc.SearchParams(segment_duration_seconds=int(seg_sec)))


# Shazam 限流退避状态（纯内存；429 冷却翻倍 15s -> 30s -> 60s，且限制最小请求间隔，防连续刷 429）
_shazam_sleep = time.sleep
_shazam_now = time.time
_SHAZAM_RL_LOCK = threading.RLock()
_SHAZAM_RL = {'cooldown_until': 0.0, 'next_backoff': 15.0, 'last_req': 0.0, 'min_interval': 3.0}


def _shazam_throttle_wait(should_abort=None):
    """进入 Shazam 请求前等待限流冷却结束并满足最小请求间隔；支持切歌取消立即打断等待。"""
    for _ in range(2000):
        if should_abort and should_abort():
            raise _SongIdCancelled('识曲已取消')
        with _SHAZAM_RL_LOCK:
            now = _shazam_now()
            wait_c = float(_SHAZAM_RL.get('cooldown_until') or 0.0) - now
            wait_i = float(_SHAZAM_RL.get('last_req') or 0.0) + float(_SHAZAM_RL.get('min_interval') or 3.0) - now
            wait = max(0.0, wait_c, wait_i)
            if wait <= 1e-6:
                _SHAZAM_RL['last_req'] = now
                return True
        _shazam_sleep(min(0.5, wait))
    return True


def _shazam_note_429(headers=None):
    """记录一次 HTTP 429：冷却时间按 15/30/60/120s 指数翻倍（尊重 Retry-After 更大值）。"""
    retry_after = 0.0
    try:
        ra = headers.get('Retry-After') if headers else None
        if ra is not None:
            retry_after = max(0.0, float(ra))
    except Exception:
        retry_after = 0.0
    with _SHAZAM_RL_LOCK:
        base = max(15.0, float(_SHAZAM_RL.get('next_backoff') or 15.0))
        cool = min(300.0, max(base, retry_after))
        now = _shazam_now()
        _SHAZAM_RL['cooldown_until'] = max(float(_SHAZAM_RL.get('cooldown_until') or 0.0), now + cool)
        _SHAZAM_RL['next_backoff'] = min(120.0, max(15.0, cool * 2.0))
        return cool


def _shazam_note_success():
    with _SHAZAM_RL_LOCK:
        _SHAZAM_RL['next_backoff'] = 15.0
        _SHAZAM_RL['cooldown_until'] = 0.0


def _shazam_recognize(sc, wav, seg_sec=WINDOW_SEC, should_abort=None):
    if should_abort and should_abort():
        raise _SongIdCancelled('识曲已取消')
    sig = asyncio.run(_sig_async(sc, wav, seg_sec))
    body = json.dumps({
        'timezone': sig.timezone or 'Asia/Shanghai',
        'signature': {'uri': sig.signature.uri, 'samplems': sig.signature.samples},
        'timestamp': int(sig.timestamp),
        'context': {},
        'geolocation': {},
    }).encode('utf-8')
    url = ('https://amp.shazam.com/discovery/v5/zh-CN/CN/iphone/-/tag/%s/%s'
           '?sync=true&webv3=true&sampling=true&connected=&shazamapiversion=v3'
           '&sharehub=true&hubv5minorversion=v5.1&hidelb=true&video=v3'
           % (str(uuid.uuid4()).upper(), str(uuid.uuid4()).upper()))
    last = ''
    for attempt in range(3):
        if should_abort and should_abort():
            raise _SongIdCancelled('识曲已取消')
        _shazam_throttle_wait(should_abort)
        req = urllib.request.Request(url, data=body, method='POST', headers={
            'Content-Type': 'application/json',
            'X-Shazam-Platform': 'IPHONE',
            'X-Shazam-AppVersion': '14.1.0',
            'Accept': '*/*',
            'Accept-Encoding': 'gzip',
            'Accept-Language': 'zh-CN',
            'User-Agent': _SHAZAM_UA,
        })
        try:
            with urllib.request.urlopen(req, timeout=22) as r:
                raw = r.read()
                if r.headers.get('Content-Encoding') == 'gzip':
                    raw = gzip.decompress(raw)
            _shazam_note_success()
            return json.loads(raw.decode('utf-8', 'replace'))
        except urllib.error.HTTPError as e:
            last = 'HTTP %s' % e.code
            hdrs = getattr(e, 'headers', None)
            try:
                e.close()
            except Exception:
                pass
            if e.code == 429:
                cool = _shazam_note_429(hdrs)
                last = 'HTTP 429（限流退避冷却 %.0fs）' % cool
                if attempt < 2:
                    continue
                raise RuntimeError('Shazam 请求失败：' + last)
            if e.code in (500, 502, 503, 504):
                if attempt < 2:
                    _shazam_sleep(2.0 * (attempt + 1))
                continue
            raise RuntimeError('Shazam 接口返回 %s' % e.code)
        except _SongIdCancelled:
            raise
        except Exception as e:
            last = repr(e)[:100]
            if attempt < 2:
                _shazam_sleep(1.5 * (attempt + 1))
    raise RuntimeError('Shazam 请求失败：' + last)


def _remote_slice_wav(item, m4s_url, ss, seg_sec, wav, should_abort=None):
    hdr = 'Referer: https://www.bilibili.com/\r\nUser-Agent: %s\r\n' % app.UA
    cmd = [_ffmpeg_bin(), '-y', '-nostdin', '-ss', str(round(ss, 1)), '-t', str(seg_sec + 0.5),
           '-headers', hdr, '-i', m4s_url, '-vn', '-ac', '1', '-ar', '44100', '-f', 'wav', wav]
    ab = should_abort or (lambda: False)
    if ab():
        raise _SongIdCancelled('已取消')
    rc = _run_ff_abort(cmd, 45, ab)
    return rc == 0 and os.path.exists(wav) and os.path.getsize(wav) >= 2000


def _sample_offsets(dur):
    dur = float(dur or 0)
    if dur >= 45:
        c1 = min(max(dur * 0.28, 8.0), max(0.0, dur - 14.0))
        c2 = min(max(dur * 0.58, 18.0), max(0.0, dur - 14.0))
        offs = [round(c1, 1)]
        if abs(c2 - c1) >= 8:
            offs.append(round(c2, 1))
        return offs, WINDOW_SEC
    if dur >= 12:
        c1 = max(0.0, (dur - WINDOW_SEC) * 0.35)
        c2 = max(0.0, (dur - WINDOW_SEC) * 0.75)
        return [round(c1, 1), round(c2, 1)], WINDOW_SEC
    return [0.0], max(3, min(WINDOW_SEC, int(dur or WINDOW_SEC)))


def _track_info(out):
    tr = (out or {}).get('track') or {}
    meta = {}
    for sec in tr.get('sections') or []:
        for m in sec.get('metadata') or []:
            t = str(m.get('title') or '').strip().lower()
            v = str(m.get('text') or '').strip()
            if t and v and t not in meta:
                meta[t] = v
    album = meta.get('专辑') or meta.get('album') or ''
    release = meta.get('发行时间') or meta.get('发行日期') or meta.get('release date') or meta.get('released') or ''
    label = meta.get('唱片公司') or meta.get('厂牌') or meta.get('label') or ''
    cover = (tr.get('images') or {}).get('coverart') or ''
    return {
        'title': str(tr.get('title') or '').strip(),
        'artist': str(tr.get('subtitle') or '').strip(),
        'isrc': tr.get('isrc') or '',
        'shazam_url': tr.get('url') or '',
        'cover': cover,
        'album': album,
        'release': release,
        'label': label,
        'genre': str(((tr.get('genres') or {}).get('primary')) or ''),
    }


# ----------------------------------------------------------------------------
# 出处 / 别名 / 关键词（网易云曲库 alia + tns，比通用网页搜索准确得多）
# ----------------------------------------------------------------------------
def _norm(s):
    try:
        s = lyr._to_trad(s or '')
    except Exception:
        s = s or ''
    s = s.lower()
    return re.sub(r'[^a-z0-9\u3040-\u30ff\u4e00-\u9fff]+', '', s)


def _base_title(s):
    s = re.sub(r'[\(（\[【][^\)）\]】]*(?:tv|size|short|ver|version|inst|off vocal|feat|cover|cover|edit|remix|live|from)[^\)）\]】]*[\)）\]】]', '', s or '', flags=re.I)
    return s.strip()


def _sim(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return min(0.96, min(len(a), len(b)) / max(len(a), len(b)) + 0.35)
    return difflib.SequenceMatcher(None, a, b).ratio()


def _artists_of(song):
    arr = song.get('ar') or song.get('artists') or []
    return [str(a.get('name') or '').strip() for a in arr if isinstance(a, dict) and a.get('name')]


def _score_ne_song(song, title, artist, dur):
    name = song.get('name') or ''
    alts = [name, _base_title(name)] + list(song.get('tns') or [])
    name_sim = max([_sim(title, x) for x in alts if x] + [0.0])
    base_sim = _sim(_base_title(title), _base_title(name))
    name_sim = max(name_sim, base_sim * 0.96)
    artists = _artists_of(song)
    art_sim = max([_sim(artist, a) for a in artists if a] + [0.0]) if artist else 0.0
    sc = name_sim * 72.0
    if artist:
        sc += art_sim * 26.0
        if art_sim >= 0.85:
            sc += 12.0
        elif art_sim >= 0.5:
            sc += 5.0
    else:
        sc += 10.0
    t_dur = float(song.get('duration') or song.get('dt') or 0) / 1000.0
    if dur and t_dur:
        dd = abs(t_dur - float(dur))
        if dd <= 4:
            sc += 14.0
        elif dd <= 10:
            sc += 10.0
        elif dd <= 25:
            sc += 4.0
        elif dd <= 60:
            sc -= 2.0
        else:
            sc -= 8.0
    # 排除伴奏版/纯音乐版（除非原曲本身就叫这个）
    if re.search(r'伴奏|纯音乐|instrumental|off\s*vocal', name, re.I) and not re.search(r'伴奏|instrumental|off\s*vocal', title, re.I):
        sc -= 30.0
    return round(sc, 2), name_sim, art_sim


def _clean_alias_list(arr):
    out = []
    for x in arr or []:
        s = str(x or '').strip()
        if not s or len(s) > 70 or _KANA_ONLY_RE.match(s):
            continue
        if s not in out:
            out.append(s)
    return out


def _extract_origin(best_song, pool_songs):
    title_cn_list = []
    for t in (best_song.get('tns') or []):
        t = str(t or '').strip()
        if t and t not in title_cn_list:
            title_cn_list.append(t)
    alia_all = _clean_alias_list(best_song.get('alia'))
    for s in pool_songs:
        for a in _clean_alias_list(s.get('alia')):
            if a not in alia_all:
                alia_all.append(a)
    origin_tags = [a for a in alia_all if _ORIGIN_HINT_RE.search(a) or '《' in a]

    def _wkey(t):
        m = re.search(r'《([^》]+)》', t)
        return re.sub(r'[\s【】\[\]]+', '', m.group(1)) if m else ''

    # 优先带干净《作品名》（无内层【】）的精确标签，其次更短的标签
    origin_tags.sort(key=lambda a: (0 if ('《' in a and '【' not in a) else (1 if '《' in a else 2), len(a)))
    chosen_origins = []
    for t in origin_tags:
        if len(chosen_origins) >= 2:
            break
        wk = _wkey(t)
        dup = False
        for old in chosen_origins:
            owk = _wkey(old)
            if wk and owk and wk == owk:
                dup = True
                break
        if not dup:
            chosen_origins.append(t)
    if not chosen_origins and origin_tags:
        chosen_origins = origin_tags[:1]
    origin_text = ' · '.join(chosen_origins)
    title_cn = title_cn_list[0] if title_cn_list else ''
    return title_cn, origin_text, chosen_origins, alia_all[:6]


def _build_keywords(title, artist, title_cn, origin_text, album):
    kws = []

    def add(k):
        k = re.sub(r'\s+', ' ', (k or '').strip(' -'))
        if k and len(k) >= 2 and k not in kws and len(kws) < 6:
            kws.append(k)

    m = re.search(r'《([^》]+)》', origin_text or '')
    work = m.group(1).strip() if m else ''
    media_kw = 'OP'
    if re.search(r'片尾|\bED\b', origin_text or '', re.I):
        media_kw = 'ED'
    elif '插曲' in (origin_text or ''):
        media_kw = '插曲'

    if work:
        add('%s %s' % (work, media_kw))
        add('%s %s' % (title, work))
    add('%s %s' % (title, artist))
    if title_cn and title_cn != title:
        add('%s %s' % (title_cn, artist))
    if work:
        add('%s %s %s' % (work, title, media_kw))
    elif origin_text:
        add('%s %s' % (title, origin_text[:24]))
    if title_cn and work:
        add('%s %s' % (title_cn, work))
    add('%s %s 出处' % (title, artist))
    return kws


def _netease_lookup(title, artist, dur, queries):
    pool = {}
    for q in queries[:3]:
        try:
            songs = lyr.ne_search(q, limit=14)
        except Exception:
            songs = []
        for s in songs:
            sid = s.get('id')
            if not sid or sid in pool:
                continue
            sc, nsim, asim = _score_ne_song(s, title, artist, dur)
            pool[sid] = (sc, nsim, asim, s)
    ranked = sorted(pool.values(), key=lambda x: x[0], reverse=True)
    if not ranked:
        return None, [], [], []
    best = ranked[0][3]
    related = [x[3] for x in ranked[1:6] if x[1] >= 0.55 and (x[2] >= 0.3 or not artist)]
    title_cn, origin_text, chosen_origins, alia_all = _extract_origin(best, related)
    lyric_pool = []
    for sc, nsim, asim, s in ranked[:8]:
        if nsim < 0.45:
            continue
        lyric_pool.append((sc, 'netease', '网易云音乐', s, s.get('name') or title))
    return best, lyric_pool, (title_cn, origin_text, chosen_origins, alia_all), ranked[:5]


# ----------------------------------------------------------------------------
# 歌词候选取回 + 音频起音能量对轴（不依赖旧 ASR 文本，避免错误转写否决真歌词）
# ----------------------------------------------------------------------------
def _candidate_lyrics(item, title, artist, dur, queries, ne_lyric_pool):
    cands = []
    # 视频本身是否就是伴奏/纯音乐版本（标题/标签明确伴奏类）→ 才允许套用伴奏版歌词
    try:
        _item_inst = bool(lyr._is_instrumental_like(item))
    except Exception:
        _item_inst = False
    for sc, src_id, src_name, song, match_name in (ne_lyric_pool or []):
        try:
            raw = lyr.parse_lrc(lyr.ne_lyric(song.get('id')))
            lines = lyr._ne_real_lines(raw)
        except Exception:
            lines = None
        try:
            lines = lyr._clean_credit_lines(lines or [])
        except Exception:
            pass
        if lines and len(lines) >= 4:
            arts = _artists_of(song)
            m_str = (song.get('name') or match_name) + ((' - ' + ' / '.join(arts)) if arts else '')
            # 识曲到了「伴奏/纯音乐」版本，而视频本身不是纯音乐 → 其歌词不适用于人声视频（常带制作名单/空行）
            if (not _item_inst) and _SID_INST_NAME_RE.search(m_str):
                continue
            cands.append((sc, src_id, src_name, lines, m_str, (song.get('dt') or song.get('duration') or 0)))

    # 网易云没拿到足够候选时，补充酷狗 / LRCLIB
    if len(cands) < 2:
        for pid in ('kugou', 'lrclib', 'migu'):
            try:
                res = lyr._run_provider_cached(pid, item, queries[:3], align=False)
            except Exception:
                res = None
            if res and res.get('lines') and len(res['lines']) >= 4:
                _m_r = res.get('match') or (title + ' - ' + artist)
                if (not _item_inst) and _SID_INST_NAME_RE.search(str(_m_r)):
                    continue
                try:
                    lines = lyr._clean_credit_lines([list(x[:2]) for x in res['lines'] if isinstance(x, (list, tuple)) and len(x) >= 2])
                except Exception:
                    lines = [list(x[:2]) for x in res['lines'] if isinstance(x, (list, tuple)) and len(x) >= 2]
                if len(lines) < 4:
                    continue
                src_name = (lyr.PROVIDER_MAP.get(pid) or (pid,))[0]
                cands.append((res.get('score') or 45.0, pid, src_name, lines, _m_r, 0))
                if len(cands) >= 4:
                    break
    return _align_best(cands, item, dur)


def _align_best(cands, item, dur):
    if not cands:
        return None
    pack = None
    try:
        pack = lyr._audio_flux(item)
    except Exception:
        pack = None
    best = None
    for meta_sc, src_id, src_name, lines, m_str, _td in cands[:10]:
        orig_lines = [list(x[:2]) for x in lines]
        ok0, why0 = lyr._validate_lines(orig_lines, dur, True)
        ts0 = [float(x[0]) for x in orig_lines]
        first_t0, last_t0 = min(ts0), max(ts0)
        need_shift = (not ok0) or first_t0 > 1.5 or (dur and last_t0 / dur < 0.75)
        cur_lines = orig_lines
        off = 0.0
        flux_gain = 1.0
        if pack and (need_shift or dur):
            try:
                s, sc, ref = lyr._best_shift_for_flux(orig_lines, pack, dur)
                gain = (sc / max(1e-6, ref)) if ref else 1.0
                accept = False
                if not ok0:
                    accept = (gain >= 1.03 and abs(s) >= 0.3) or abs(s) >= 0.8
                else:
                    accept = (abs(s) >= 0.45 and gain >= 1.12)
                if accept:
                    shifted = lyr._crop_shifted_lines(orig_lines, s, dur)
                    # 防止窗口偏移把大半原词挤出时间边界删没：若丢行超过 35%，改用等比例映射铺满本曲有效唱段区间，全行保留
                    if len(shifted) < max(5, int(len(orig_lines) * 0.65)) and len(orig_lines) >= 5 and dur and dur > 25:
                        _f0, _l0 = float(orig_lines[0][0]), float(orig_lines[-1][0])
                        _span = max(1.0, _l0 - _f0)
                        _ws = max(1.5, min(10.0, dur * 0.06))
                        _we = max(_ws + 10.0, dur - 3.0)
                        shifted = [[round(_ws + (float(x[0]) - _f0) * (_we - _ws) / _span, 2), x[1]] for x in orig_lines]
                    if len(shifted) < 4:
                        shifted = lyr._apply_shift_lines(orig_lines, s)
                    ok1, _w1 = lyr._validate_lines(shifted, dur, True)
                    # 必须时间结构合格且不能丢超过 35% 的原词行（严禁 6 行挤在短窗口里被当成整曲合格词接受）
                    if ok1 and len(shifted) >= max(5, int(len(orig_lines) * 0.65)):
                        cur_lines = shifted
                        off = round(s, 2)
                        ok_v = True
                        flux_gain = gain
                    else:
                        ok_v = ok0
                else:
                    ok_v = ok0
            except Exception:
                ok_v = ok0
        else:
            ok_v = ok0
        ts = [float(x[0]) for x in cur_lines]
        end_t = max(ts) if ts else 0.0
        cover = (end_t / dur) if (dur and dur > 30) else 1.0
        cov_bonus = min(24.0, max(-12.0, (cover - 0.72) * 55.0)) if dur and dur > 30 else 0.0
        rank = float(meta_sc) * 0.6 + (28.0 if ok_v else -22.0) + cov_bonus + min(16.0, max(0.0, (flux_gain - 1.0) * 45.0))
        rank -= min(8.0, abs(off) * 0.12)
        if best is None or rank > best[0]:
            best = (rank, src_id, src_name, cur_lines, m_str, off, ok_v, len(orig_lines))
    if not best:
        return None
    _rank, src_id, src_name, cur_lines, m_str, off, ok_v, orig_n = best
    res = {
        'ok': True, 'source': src_id,
        'source_name': '听歌识曲·' + src_name,
        'match': m_str, 'lines': cur_lines, 'has_time': True,
        'time_ok': bool(ok_v), 'auto_offset': round(float(off or 0), 2),
        'dur': round(dur, 1) if dur else None, 'duration': round(dur, 1) if dur else None,
        'updated_at': time.time(),
    }
    res.update(lyr._lines_time_info(res, dur))
    if orig_n and len(cur_lines) < orig_n - 3:
        res['seg_fitted'] = True
        res['align_note'] = '已按音频定位并裁剪到当前片段（偏移 %+.1fs）' % (off or 0)
    elif off:
        res['align_note'] = '已按音频自动对轴 %+.1fs' % off
    return res


# ----------------------------------------------------------------------------
# 备份、应用、恢复原歌词匹配
# ----------------------------------------------------------------------------
def _ensure_backup(key):
    bp = backup_path(key)
    if os.path.exists(bp):
        return
    existing = None
    try:
        existing = lyr._read_cache(key)
    except Exception:
        existing = None
    if existing and existing.get('song_id_applied'):
        return
    _write_json(bp, {'had_cache': bool(existing and existing.get('lines')), 'data': existing})


def apply_lyric(key, item=None, manual=True, _entry=None, confirm=False):
    key = (key or '').strip()
    if _entry is not None and _sab(key, _entry):
        return {'ok': False, 'cancelled': True, 'error': '识曲任务已取消，拒绝套用歌词'}
    st_lyr = _read_json(lyric_result_path(key)) or {}
    res = st_lyr.get('lyric') or {}
    lines = res.get('lines') or []
    rec = read_result(key) or {}
    if not manual:
        # W26 铁律：后台识曲（无论命中缓存还是新识别）绝不自动写主歌词缓存、绝不覆盖当前字幕；
        # 只把候选结果留在 .songid_lyric.json / rec 中，由用户点「应用识曲歌词」并确认后手动套用。
        return {'ok': True, 'skipped': True, 'candidate_only': True, 'auto_apply_disabled': True,
                'lyric_count': len(lines), 'result': status(key)}
    if len(lines) < 3 and rec.get('matched') and item:
        title, artist = rec.get('title') or '', rec.get('artist') or ''
        dur = float(lyr._it_dur(item) or item.get('duration') or 0)
        queries = ['%s %s' % (title, artist), title]
        queries = [q.strip() for q in queries if q.strip()]
        try:
            _best_ne, ne_pool, _orig, _rk = _netease_lookup(title, artist, dur, queries)
            res = _candidate_lyrics(item, title, artist, dur, queries, ne_pool) or {}
            if res.get('lines'):
                _write_json(lyric_result_path(key), {'lyric': res, 'ts': time.time()})
        except Exception as e:
            return {'ok': False, 'error': '搜索歌词出错：' + str(e)[:80]}
        lines = res.get('lines') or []
    if len(lines) < 3:
        return {'ok': False, 'error': '还没有可用的识曲歌词结果，请先识曲'}
    if manual and not confirm:
        # 覆盖确认机制：当前已有官方/CC/健康字幕时，首次点击只返回候选摘要与 need_confirm，确认后才写缓存
        cur_c = None
        try:
            cur_c = lyr._read_cache(key)
        except Exception:
            cur_c = None
        if isinstance(cur_c, dict) and cur_c.get('lines') and not cur_c.get('song_id_applied'):
            return {
                'ok': True, 'need_confirm': True, 'applied': False, 'key': key,
                'candidate_match': str(res.get('match') or rec.get('title') or ''),
                'candidate_lines_count': len(lines),
                'current_source': str(cur_c.get('source') or ''),
                'message': '当前已有可用歌词，确认后才会替换为识曲候选歌词',
            }
    res = dict(res)
    # W17-L：套用前剔除制作名单/版权声明行（"和声编写/制作公司：…"等），避免混进滚动唱词
    try:
        _cl_sa = lyr._clean_credit_lines([list(x[:2]) for x in (res.get('lines') or [])
                                          if isinstance(x, (list, tuple)) and len(x) >= 2])
        # 同时剔除 LRC 自带的「歌名 - 歌手」元信息头行
        _cl_sa2 = []
        for _x in _cl_sa:
            try:
                if item and lyr._lw_is_title_header(_x[1], item):
                    continue
            except Exception:
                pass
            _cl_sa2.append(_x)
        _cl_sa = _cl_sa2
        if len(_cl_sa) >= 3:
            res['lines'] = _cl_sa
    except Exception:
        pass
    res['lyric_ver'] = lyr.LYRIC_CACHE_VER
    res['key'] = key
    res['song_id_applied'] = True
    res['song_id_manual_confirm'] = True
    res.pop('cloud_pending', None)
    try:
        lyr._attach_phonetics(res)
    except Exception:
        pass
    if _entry is not None and _sab(key, _entry):
        return {'ok': False, 'cancelled': True, 'error': '识曲任务已取消，拒绝写入缓存'}
    try:
        import lyric_task_manager as _tm_w
        if _tm_w.is_current_thread_cancelled(key):
            return {'ok': False, 'cancelled': True, 'error': '识曲任务已取消，拒绝写入缓存'}
    except Exception:
        pass
    _ensure_backup(key)
    ok_wc = lyr._write_cache(key, res)
    if ok_wc is False or (_entry is not None and _sab(key, _entry)):
        return {'ok': False, 'cancelled': True, 'error': '识曲结果写入已被代次守卫拦截'}
    # 清理内存引用避免旧缓存残留（仅在磁盘写入成功后更新）
    with lyr._LOCK:
        lyr._MEM[key] = res
    rec = rec or {}
    rec.update({
        'lyric_applied': True, 'lyric_applied_at': time.time(),
        'lyric_time_ok': bool(res.get('time_ok', True)), 'lyric_count': len(lines),
        'lyric_match': res.get('match') or '', 'lyric_source_name': res.get('source_name') or '',
        'lyric_offset': res.get('auto_offset') or 0, 'lyric_error': '',
    })
    _write_json(result_path(key), rec)
    try:
        import moni_log as _ml
        _ml.record_artifact('lyric', key, res.get('match') or (rec.get('title') or key), [lyr._cache_path(key)],
                            lines_count=len(lines), extra={'source': res.get('source') or '', 'label': '识曲匹配歌词'})
        if rec.get('matched'):
            rp0 = result_path(key)
            _ml.record_artifact('songid', key, ('%s - %s' % (rec.get('title') or '', rec.get('artist') or '')).strip(' -'),
                                [rp0] if os.path.isfile(rp0) else [], lines_count=len(lines),
                                extra={'source': 'shazam', 'label': '听歌识曲', 'title': rec.get('title') or '',
                                       'artist': rec.get('artist') or '', 'origin_text': rec.get('origin_text') or ''})
    except Exception:
        pass
    return {'ok': True, 'lyric': res, 'result': status(key)}


def restore(key):
    key = (key or '').strip()
    bp = backup_path(key)
    bak = _read_json(bp)
    restored = False
    if bak:
        if bak.get('had_cache') and bak.get('data'):
            with lyr._LOCK:
                lyr._MEM.pop(key, None)
            lyr._write_cache(key, bak['data'])
            restored = True
        else:
            try:
                os.remove(lyr._cache_path(key))
            except OSError:
                pass
            with lyr._LOCK:
                lyr._MEM.pop(key, None)
            restored = True
        try:
            os.remove(bp)
        except OSError:
            pass
    else:
        # 无显式备份但当前缓存是识曲写入的：删除识曲缓存，下次自动重新匹配
        cur = None
        try:
            cur = lyr._read_cache(key)
        except Exception:
            pass
        if cur and cur.get('song_id_applied'):
            try:
                os.remove(lyr._cache_path(key))
            except OSError:
                pass
            with lyr._LOCK:
                lyr._MEM.pop(key, None)
            restored = True
    rec = read_result(key) or {}
    if rec:
        rec['lyric_applied'] = False
        rec['lyric_restored'] = True
        _write_json(result_path(key), rec)
    return {'ok': True, 'restored': restored, 'result': status(key)}


# ----------------------------------------------------------------------------
# 主识别流程
# ----------------------------------------------------------------------------
def auto_eligible(item):
    dur = 0.0
    try:
        dur = float(item.get('duration') or 0)
    except Exception:
        dur = 0.0
    if dur and dur > MAX_AUTO_DUR:
        return False, '视频超过 1 小时，跳过自动预识别（可手动点击识曲）'
    return True, ''


def _set_st(key, state, stage, **kw):
    with _LOCK:
        cur = _STATUS.get(key) or {}
        # 已取消的 key 不被旧线程迟到状态覆盖；新 start 会把 state 重新置为 queued/extracting
        if cur.get('state') == 'cancelled' and state != 'cancelled':
            return
        st = dict(cur)
        st.update({'ok': True, 'key': key, 'state': state, 'status': state, 'stage': stage})
        st.update(kw)
        _STATUS[key] = st


def _record_songid_artifact(key, rec=None, cached=False):
    """小埋点：识曲成功或命中本地识曲缓存时，把识曲结果与本地 JSON 路径记入成果索引（纯本地）。"""
    try:
        rec = rec if isinstance(rec, dict) else (read_result(key) or {})
        if not rec.get('matched'):
            return
        rp = result_path(key)
        if os.path.isfile(rp):
            fps = [rp]
        else:
            import moni_log as _ml0
            d = os.path.join(_ml0.monitor_dir(), 'songid_cache')
            os.makedirs(d, exist_ok=True)
            rp2 = os.path.join(d, _safe(key) + '.json')
            _write_json(rp2, rec)
            fps = [rp2]
        import moni_log as _ml
        if cached:
            try:
                ent = _ml.get_artifact('songid', key)
                if ent and fps[0] in (ent.get('file_paths') or []):
                    return
            except Exception:
                pass
        title_s = ('%s - %s' % (rec.get('title') or '', rec.get('artist') or '')).strip(' -')
        _ml.record_artifact(
            'songid', key, title_s or str(key), fps,
            lines_count=int(rec.get('lyric_count') or 0),
            extra={
                'source': 'shazam', 'label': '听歌识曲',
                'matched': title_s or str(key),
                'title': rec.get('title') or '', 'artist': rec.get('artist') or '',
                'origin_text': rec.get('origin_text') or '',
            },
        )
    except Exception:
        pass


# ----------------------------------------------------------------------------
# W61-F1：识曲结果持久化缓存治理（按 BV/key 落盘；换 BV / 缓存版本升级 / 用户手动重识才失效）
# ----------------------------------------------------------------------------
def _sid_cache_ver(rec):
    try:
        return int((rec or {}).get('cache_ver') or 0)
    except Exception:
        return 0


def _sid_cache_fresh(rec, key=None):
    """识曲正缓存是否可直接命中：同 key + matched + 缓存版本等于当前 SID_CACHE_VER。"""
    if not isinstance(rec, dict) or not rec.get('matched'):
        return False
    if key is not None and str(rec.get('key') or '') != str(key):
        return False
    return _sid_cache_ver(rec) == SID_CACHE_VER


def _sid_neg_cache_valid(rec, key=None):
    """未匹配/瞬时错误的负缓存是否仍在有效期内（瞬时错误只缓存 ERR_CACHE_TTL 秒）。"""
    if not isinstance(rec, dict) or rec.get('matched'):
        return False
    if key is not None and str(rec.get('key') or '') != str(key):
        return False
    if _sid_cache_ver(rec) != SID_CACHE_VER:
        return False
    age = time.time() - float(rec.get('ts') or 0)
    if age < 0:
        return False
    if rec.get('transient'):
        return age < ERR_CACHE_TTL
    return age < NOTFOUND_TTL


def _sid_cache_lookup(key):
    """返回 (kind, rec)：'hit' 命中正缓存 / 'negative' 命中负缓存 / 'stale' 版本过期需重识 / None 无缓存。"""
    rec = read_result(key)
    if not isinstance(rec, dict):
        return None, None
    if rec.get('matched'):
        return ('hit' if _sid_cache_fresh(rec, key) else 'stale'), rec
    return ('negative' if _sid_neg_cache_valid(rec, key) else 'stale'), rec


def _sid_title_tokens(item):
    it = item if isinstance(item, dict) else {}
    raw = ' '.join(str(it.get(k) or '') for k in ('title', 'main_title', 'part', 'part_title', 'upper'))
    toks = []
    for m in re.finditer(r'《([^》]{1,40})》', raw):
        t = _norm(m.group(1))
        if t and t not in toks:
            toks.append(t)
    for m in re.finditer(r'「([^」]{1,40})」', raw):
        t = _norm(m.group(1))
        if t and t not in toks:
            toks.append(t)
    for seg in re.split(r'[\s,，。;；:：/|｜、\-—–_]+', raw):
        t = _norm(seg)
        if len(t) >= 2 and t not in toks:
            toks.append(t)
    return toks


def _sid_title_conflict(item, title, artist=''):
    """Shazam 结果歌名/歌手与视频标题/分P/UP 是否明显冲突（合集/采样片段误识别守卫）。
    返回 (conflict, best_sim, reason)；歌名或歌手与标题/分P/UP 任一明显关联即视为不冲突（保守）。"""
    it = item if isinstance(item, dict) else {}
    t_norm = _norm(_base_title(title) or title)
    if not t_norm:
        return False, 1.0, ''
    raw_title = ' '.join(str(it.get(k) or '') for k in ('title', 'main_title', 'part', 'part_title'))
    title_norm = _norm(raw_title)
    upper_norm = _norm(it.get('upper') or '')
    if len(t_norm) >= 2 and t_norm in title_norm:
        return False, 1.0, ''
    best = 0.0
    for tok in _sid_title_tokens(it):
        if len(tok) < 2:
            continue
        if t_norm in tok or tok in t_norm:
            return False, 1.0, ''
        best = max(best, _sim(t_norm, tok))
    a_norm = _norm(_base_title(artist) or artist)
    if a_norm and len(a_norm) >= 2 and (a_norm in title_norm or (upper_norm and a_norm in upper_norm)):
        return False, 1.0, ''
    if best < TITLE_CONFLICT_SIM:
        return True, round(best, 3), '识曲歌名「%s」与视频标题「%s」相似度仅 %.2f' % (
            title, str(it.get('title') or '')[:40], best)
    return False, round(best, 3), ''


def _sid_confidence(out, hit_windows=1, same_title_windows=1):
    """由 Shazam 响应估计识曲置信度（0~1）：匹配段数、timeskew/frequency_skew 偏移、跨采样窗一致性。"""
    out = out if isinstance(out, dict) else {}
    matches = out.get('matches') or []
    conf = 0.50
    if len(matches) >= 2:
        conf += 0.08
    if len(matches) >= 4:
        conf += 0.07
    m0 = matches[0] if matches and isinstance(matches[0], dict) else {}
    try:
        ts = abs(float(m0.get('timeskew') or 0.0))
        fs = abs(float(m0.get('frequency_skew') or 0.0))
        if ts <= 0.08:
            conf += 0.10
        elif ts > 0.25:
            conf -= 0.12
        if fs <= 0.03:
            conf += 0.08
        elif fs > 0.10:
            conf -= 0.08
    except Exception:
        pass
    try:
        hw = int(hit_windows or 1)
        sw = int(same_title_windows or 1)
        if hw >= 2:
            conf += 0.08
        if sw >= 2:
            conf += 0.10
    except Exception:
        pass
    return round(max(0.0, min(1.0, conf)), 2)


def _sid_result_trusted(rec):
    """识曲结果是否可信：与视频标题不冲突，或冲突但置信度达到 CONF_TRUST_MIN。"""
    if not isinstance(rec, dict):
        return False
    if not rec.get('title_conflict'):
        return True
    try:
        return float(rec.get('confidence') or 0.0) >= CONF_TRUST_MIN
    except Exception:
        return False


def _save_neg_cache(key, error='', transient=True, _entry=None):
    """持久化负缓存（未匹配/瞬时错误），同一 BV 在 TTL 内不重复跑 Shazam；绝不覆盖已有的有效正缓存。"""
    old = read_result(key)
    if isinstance(old, dict) and old.get('matched') and _sid_cache_fresh(old, key):
        return old
    if _entry is not None and _sab(key, _entry):
        return None
    rec = {'key': key, 'ok': False, 'matched': False, 'ts': time.time(),
           'cache_ver': SID_CACHE_VER, 'transient': bool(transient), 'error': str(error or '')[:160]}
    try:
        _write_json(result_path(key), rec)
    except Exception:
        return None
    return rec


def _save_rec(key, rec, _entry=None):
    if _entry is not None and _sab(key, _entry):
        return None
    if isinstance(rec, dict):
        rec.setdefault('cache_ver', SID_CACHE_VER)
        rec['saved_at'] = time.time()
    _write_json(result_path(key), rec)
    _record_songid_artifact(key, rec, cached=False)
    return rec


def _run_one_inner(entry):
    key = entry['key']
    item = entry['item']
    force = entry['force']
    auto_lyric = bool(entry.get('auto_lyric', True))
    is_manual_entry = (int(entry.get('priority') or 0) == 0 or bool(entry.get('force')))
    t0 = time.time()
    ab = lambda: _sab(key, entry)
    try:
        if ab():
            raise _SongIdCancelled('任务已取消')
        sc = _import_core()
        if not sc:
            if entry['priority'] == 0:
                _set_st(key, 'error', '识曲组件未安装', error='识曲指纹核心未安装，请点击「安装识曲组件」', finished=time.time(), need_setup=True)
            else:
                with _LOCK:
                    _STATUS[key] = {'ok': True, 'key': key, 'state': 'error', 'stage': '识曲组件未安装',
                                    'error': '识曲组件未安装', 'finished': time.time(), 'need_setup': True}
            return

        if not force:
            _ck_kind, cached = _sid_cache_lookup(key)
            if _ck_kind == 'hit':
                _record_songid_artifact(key, cached, cached=True)
                # 命中识曲缓存也只返回候选信息，不自动 apply_lyric 覆盖当前歌词
                _set_st(key, 'done', '已识别（本地缓存）', finished=time.time(), cached=True,
                        cache_ver=SID_CACHE_VER, title=cached.get('title') or '',
                        artist=cached.get('artist') or '', confidence=cached.get('confidence'),
                        title_conflict=bool(cached.get('title_conflict')),
                        trusted=_sid_result_trusted(cached),
                        lyric_count=int(cached.get('lyric_count') or 0),
                        lyric_applied=bool(cached.get('lyric_applied')))
                return
            if _ck_kind == 'negative':
                if cached.get('transient'):
                    _set_st(key, 'error', '识曲上次失败（缓存冷却中）', finished=time.time(), cached=True,
                            error=cached.get('error') or '识曲失败')
                else:
                    _set_st(key, 'not_found', '未识别到已知曲目（缓存）', finished=time.time(), cached=True,
                            error=cached.get('error') or '')
                return
            # 'stale'（缓存版本升级/换 BV）或无缓存：继续重新识曲（force=用户手动重识，同样跳过缓存）

        src_local = _local_audio(key) if (item.get('key') or key) else None
        with tempfile.TemporaryDirectory(prefix='songid_') as tmpd:
            dur = float(lyr._it_dur(item) or item.get('duration') or 0)
            remote_url = ''
            m4s = ''
            # 超长视频（>10分钟）或远端切片优先直接 HTTP Range 取片段，避免下载几百 MB 合集
            use_remote = False
            if dur > 600:
                ent = app.fetch_playurl(item)
                rurls = (ent or {}).get('urls') or []
                if rurls:
                    remote_url = rurls[0]
                    use_remote = True
            if not src_local and not use_remote:
                _set_st(key, 'extracting', '正在提取音频…', started=t0)
                m4s = os.path.join(tmpd, 'src.m4a')
                _download_m4s(item, m4s, should_abort=ab)
            elif src_local:
                m4s = src_local

            if ab():
                raise _SongIdCancelled('任务已取消')
            offsets, seg_sec = _sample_offsets(dur)
            _set_st(key, 'recognizing', '正在听歌识曲（Shazam 指纹比对）…', started=t0)
            best_out = None
            best_sec = 0.0
            last_err = ''
            _sid_hits = 0
            _sid_titles = {}
            for idx, ss in enumerate(offsets):
                if ab():
                    raise _SongIdCancelled('任务已取消')
                wav = os.path.join(tmpd, 'clip_%d.wav' % idx)
                ok_cut = False
                if use_remote:
                    ok_cut = _remote_slice_wav(item, remote_url, ss, seg_sec, wav, should_abort=ab)
                if not ok_cut:
                    if not m4s:
                        try:
                            m4s = os.path.join(tmpd, 'src.m4a')
                            _download_m4s(item, m4s, should_abort=ab)
                        except _SongIdCancelled:
                            raise
                        except Exception as e:
                            last_err = str(e)[:100]
                            continue
                    cmd = [_ffmpeg_bin(), '-y', '-nostdin', '-ss', str(ss), '-t', str(seg_sec + 0.5),
                           '-i', m4s, '-vn', '-ac', '1', '-ar', '44100', '-f', 'wav', wav]
                    pr_rc = _run_ff_abort(cmd, 60, ab)
                    ok_cut = (pr_rc == 0 and os.path.exists(wav) and os.path.getsize(wav) >= 2000)
                if ab():
                    raise _SongIdCancelled('任务已取消')
                if not ok_cut:
                    last_err = '音频切片失败'
                    continue
                try:
                    out = _shazam_recognize(sc, wav, seg_sec, should_abort=ab)
                except _SongIdCancelled:
                    raise
                except Exception as e:
                    last_err = str(e)[:120]
                    continue
                matches = out.get('matches') or []
                tr = out.get('track') or {}
                if matches and tr.get('title'):
                    _sid_hits += 1
                    _tkey = _norm(tr.get('title') or '')
                    if _tkey:
                        _sid_titles[_tkey] = _sid_titles.get(_tkey, 0) + 1
                    best_out = out
                    best_sec = ss
                    # 第 1 窗口若撞到纯过场/前奏曲且还有第 2 窗口，换一处再确认
                    if idx == 0 and len(offsets) > 1 and _INTERLUDE_RE.search(str(tr.get('title') or '')):
                        continue
                    break
            if not best_out:
                rec = {
                    'key': key, 'ok': True, 'matched': False, 'ts': time.time(),
                    'took': round(time.time() - t0, 2),
                    'error': last_err if last_err and 'Shazam' in last_err else '未在曲库指纹中匹配到这首歌（可能是冷门配乐、纯音效或变速处理过的 BGM）',
                }
                if ab():
                    raise _SongIdCancelled('任务已取消')
                _save_rec(key, rec, _entry=entry)
                _set_st(key, 'not_found', '未识别到已知曲目', finished=time.time(), error=rec['error'], cached=False)
                return

        ti = _track_info(best_out)
        title, artist = ti['title'], ti['artist']
        if ab():
            raise _SongIdCancelled('任务已取消')
        # W61-F1：置信度 + 与视频标题冲突检测；冲突且低置信 → 不自动搜候选歌词/不自动强提示
        _sid_conf = _sid_confidence(best_out, hit_windows=_sid_hits,
                                    same_title_windows=max(list(_sid_titles.values()) or [1]))
        _sid_cf, _sid_cf_sim, _sid_cf_why = _sid_title_conflict(item, title, artist)
        rec = {
            'key': key, 'ok': True, 'matched': True, 'ts': time.time(),
            'cache_ver': SID_CACHE_VER, 'saved_at': time.time(),
            'title': title, 'artist': artist,
            'album': ti['album'], 'release': ti['release'], 'label': ti['label'],
            'cover': ti['cover'], 'shazam_url': ti['shazam_url'], 'isrc': ti['isrc'], 'genre': ti['genre'],
            'sample_sec': round(best_sec, 1),
            'confidence': _sid_conf, 'title_conflict': bool(_sid_cf), 'title_conflict_sim': _sid_cf_sim,
            'title_conflict_reason': _sid_cf_why, 'candidates': [],
            'title_cn': '', 'origin_text': '', 'origins': [], 'aliases': [], 'keywords': [],
            'lyric_applied': False, 'lyric_time_ok': False, 'lyric_count': 0, 'lyric_updated_at': 0,
        }
        rec['trusted'] = _sid_result_trusted(rec)
        _save_rec(key, rec, _entry=entry)
        if _sid_cf:
            app.log('song_id title conflict %s -> %s / %s (%s, conf=%.2f)' % (key, title, artist, _sid_cf_why, _sid_conf))
        _set_st(key, 'origin', '已识别出「%s」，正在查 BGM 出处与关键词…' % title,
                title=title, artist=artist, started=t0)

        ne_item = dict(item)
        dur = float(lyr._it_dur(ne_item) or item.get('duration') or 0)
        queries = []
        for q in ('%s %s' % (title, artist), title):
            q = q.strip()
            if q and q not in queries:
                queries.append(q)
        best_ne = None
        ne_pool = []
        origin_tuple = ('', '', [], [])
        try:
            best_ne, ne_pool, origin_tuple, _ranked = _netease_lookup(title, artist, dur, queries)
        except Exception as e:
            app.log('song_id ne lookup err:', repr(e)[:100])
        title_cn, origin_text, chosen_origins, alia_all = origin_tuple
        if best_ne:
            rec['ne_id'] = best_ne.get('id') or 0
            rec['ne_album'] = (best_ne.get('al') or {}).get('name') or ''
            rec['ne_url'] = 'https://music.163.com/song?id=%s' % best_ne.get('id')
            if best_ne.get('name') and _sim(best_ne.get('name'), title) > 0.5:
                rec['ne_title'] = best_ne.get('name')
        if not rec.get('album') and rec.get('ne_album'):
            rec['album'] = rec['ne_album']
        rec['title_cn'] = title_cn
        rec['origin_text'] = origin_text
        rec['origins'] = chosen_origins
        rec['aliases'] = alia_all
        rec['keywords'] = _build_keywords(title, artist, title_cn, origin_text, rec.get('album') or '')
        primary_kw = (rec['keywords'][0] if rec['keywords'] else '%s %s' % (title, artist))
        rec['bili_search_url'] = 'https://search.bilibili.com/all?keyword=' + urllib.parse.quote(primary_kw)
        rec['web_search_url'] = 'https://www.bing.com/search?q=' + urllib.parse.quote(('%s %s OP ED 出处' % (primary_kw, '')).strip())
        rec['took'] = round(time.time() - t0, 2)
        if ab():
            raise _SongIdCancelled('任务已取消')
        _save_rec(key, rec, _entry=entry)

        # 歌词匹配与自动对轴
        lyr_applied = False
        lyr_err = ''
        if auto_lyric and not rec.get('trusted'):
            # W61-F1：识曲结果与视频标题明显冲突且置信度不足（合集/采样片段误识别）→ 不搜候选歌词、不自动采用，保留面板手动确认
            lyr_err = '识曲结果「%s」与视频标题明显不符（%s），未自动匹配歌词；如确认是这首歌可在识曲面板手动确认' % (
                title, _sid_cf_why or '疑似合集片段误识别')
        if auto_lyric and rec.get('trusted'):
            if ab():
                raise _SongIdCancelled('任务已取消')
            _set_st(key, 'lyrics', '已找到出处，正在按识曲结果搜歌词并对轴…', started=t0)
            cand_res = None
            try:
                cand_res = _candidate_lyrics(item, title, artist, dur, queries, ne_pool)
            except _SongIdCancelled:
                raise
            except Exception as e:
                lyr_err = str(e)[:100]
            if ab():
                raise _SongIdCancelled('任务已取消')
            if cand_res and len(cand_res.get('lines') or []) >= 3:
                cand_res['song_id_info'] = {
                    'title': title, 'artist': artist, 'origin_text': origin_text,
                    'title_cn': title_cn,
                }
                cand_res['lyric_ver'] = lyr.LYRIC_CACHE_VER
                _write_json(lyric_result_path(key), {'lyric': cand_res, 'ts': time.time()})
                rec.update({
                    'lyric_time_ok': bool(cand_res.get('time_ok')),
                    'lyric_count': len(cand_res['lines']),
                    'lyric_match': cand_res.get('match') or '',
                    'lyric_source_name': cand_res.get('source_name') or '',
                    'lyric_offset': cand_res.get('auto_offset') or 0,
                    'lyric_updated_at': time.time(),
                    'lyric_error': ('' if cand_res.get('time_ok') else '找到歌词但时间轴覆盖与视频长度不完全一致，可在面板里手动应用或换源'),
                })
                # 候选歌词已就绪：不再后台自动 apply_lyric，仅提供「应用识曲歌词」手动确认入口
                rec['lyric_candidate_ready'] = True
                rec['lyric_needs_confirm'] = not bool(rec.get('lyric_applied'))
                # W61-F1：缓存里记录候选摘要（title/artist/来源/行数/时间/置信度），重进同一 BV 直接复用不重跑 Shazam
                rec['candidates'] = [{
                    'title': title, 'artist': artist,
                    'match': cand_res.get('match') or '',
                    'source': cand_res.get('source') or '',
                    'lines': len(cand_res.get('lines') or []),
                    'time_ok': bool(cand_res.get('time_ok')),
                    'confidence': rec.get('confidence'),
                    'ts': time.time(),
                }]
                if cand_res.get('time_ok'):
                    lyr_err = ''
                elif auto_lyric:
                    lyr_err = rec['lyric_error']
            else:
                lyr_err = '找到歌名出处，但未搜到可用的带时间轴歌词（可在面板按关键词手动选版本）'
        if ab():
            raise _SongIdCancelled('任务已取消')
        rec['lyric_error'] = lyr_err
        rec['took'] = round(time.time() - t0, 2)
        rec['ts'] = time.time()
        _save_rec(key, rec, _entry=entry)
        _set_st(key, 'done', '识曲完成', finished=time.time(), cached=False, took=rec['took'],
                confidence=rec.get('confidence'), title_conflict=bool(rec.get('title_conflict')),
                trusted=bool(rec.get('trusted')), cache_ver=SID_CACHE_VER)
        app.log('song_id done %s -> %s / %s (%s) lyric=%s conf=%.2f%s' % (
            key, title, artist, origin_text or '-',
            'applied' if lyr_applied else ('candidate' if rec.get('lyric_candidate_ready') else 'no'),
            float(rec.get('confidence') or 0.0),
            (' conflict=' + str(rec.get('title_conflict_reason') or '')) if rec.get('title_conflict') else ''))
    except _SongIdCancelled:
        with _LOCK:
            if _cver(key) == int(entry.get('cver') or _cver(key)):
                _STATUS[key] = {'ok': False, 'key': key, 'state': 'cancelled', 'status': 'cancelled',
                                'stage': '识曲已取消（切歌/刷新）', 'cancelled': True,
                                'finished': time.time(), 'ts': time.time()}
    except Exception as e:
        if ab():
            with _LOCK:
                _STATUS[key] = {'ok': False, 'key': key, 'state': 'cancelled', 'status': 'cancelled',
                                'stage': '识曲已取消（切歌/刷新）', 'cancelled': True,
                                'finished': time.time(), 'ts': time.time()}
        else:
            err = str(e)[:160]
            app.log('song_id error %s: %s' % (key, err))
            # W61-F1：瞬时失败（429/网络/切片超时）写短 TTL 负缓存，同一 BV 冷却期内不重复烧 Shazam；不覆盖已有正缓存
            try:
                _save_neg_cache(key, err, transient=True, _entry=entry)
            except Exception:
                pass
            _set_st(key, 'error', '识曲失败', error=err, finished=time.time())


def _run_one(entry):
    """识曲任务串行执行外壳：有 NVIDIA/CUDA 时进 GpuGuard 全局唯一槽位；无卡机器自动走 CPU 降级直跑（不占 GPU 槽位）。

    说明：听歌识曲（Shazam 音频指纹 + 网易云/曲库文本搜索 + 本曲音频起音包络对齐）全程是纯 CPU/网络路径，
    不依赖 CUDA/Whisper；GPU 槽位仅用于与本地 ASR/字幕等 GPU 重任务互斥，无 N 卡时跳过即可正常识曲。
    """
    key = str(entry.get('key') or '')
    t0 = time.time()
    try:
        import lyrics as _lyr_dev
        _gpu_real = bool(_lyr_dev._has_cuda_ok())
    except Exception:
        _gpu_real = False
    try:
        import moni_log as _ml_st
        _ml_st.record_task_start('songid', '听歌识曲', key=key,
                                 title=str((entry or {}).get('title') or key), gpu=_gpu_real,
                                 detail='key=%s；识曲为纯 CPU/网络指纹路径（设备=%s）' % (
                                     key, 'GPU/CUDA 可用（仅互斥保护，不用于识别）' if _gpu_real else 'CPU（无N卡/CUDA 自动降级，功能完整）'))
    except Exception:
        pass
    slot_cm = _contextlib.nullcontext()
    if _gpu_real:
        try:
            import moni_log as _ml0
            slot_cm = _ml0.gpu_slot('听歌识曲 ' + key[:24], kind='songid', timeout=180)
        except Exception:
            slot_cm = _contextlib.nullcontext()
    raised = None
    ctx = None
    try:
        import lyric_task_manager as _tm_sid
        ctx = _tm_sid.begin(key, kind='song_id', register=True, meta={'entry_ts': entry.get('ts')})
        ctx._entry_cver = entry.get('cver')
        # 若任务在进入前已被 song_id.cancel 取消，则 ctx 也立即作废
        if entry.get('cver') is not None and int(entry.get('cver')) != _cver(key):
            ctx.cancel('song_id_cancelled')
    except Exception:
        ctx = None
    try:
        scope = ctx.use() if ctx is not None else _contextlib.nullcontext()
        with scope:
            with slot_cm:
                _run_one_inner(entry)
    except Exception as e:
        raised = e
        try:
            import moni_log as _ml1
            _ml1.log_event('songid', '听歌识曲异常', detail='key=%s 异常：%s' % (key, str(e)[:140]),
                           duration_ms=(time.time() - t0) * 1000.0, status='error')
        except Exception:
            pass
    try:
        import moni_log as _ml
        with _LOCK:
            st_cur = dict(_STATUS.get(key) or {})
        st_name = str(st_cur.get('state') or '')
        rec = read_result(key) or {}
        rp = result_path(key)
        fps = [rp] if os.path.isfile(rp) else []
        dur_ms = (time.time() - t0) * 1000.0
        # 档案缓存：记录本视频识曲判断结果（自动/手动），后续自动任务/播放直接复用档案不重复识曲
        try:
            import lyric_archive as _arc_sid2
            if st_name in ('done', 'not_found', 'error'):
                _arc_sid2.record_result(key, _arc_sid2.OP_SONGID, {
                    'ok': (st_name == 'done' and bool(rec.get('matched'))),
                    'matched': bool(rec.get('matched')),
                    'title': str(rec.get('title') or ''),
                    'artist': str(rec.get('artist') or ''),
                    'origin_text': str(rec.get('origin_text') or ''),
                    'source': 'shazam',
                    'decision': ('matched' if rec.get('matched') else ('not_found' if st_name != 'error' else 'error')),
                    'lyric_applied': bool(rec.get('lyric_applied')),
                    'lines_count': int(rec.get('lyric_count') or 0),
                    'error': ('' if st_name == 'done' else str(st_cur.get('error') or st_name)),
                }, item=(entry or {}).get('item'), source=('manual' if int((entry or {}).get('priority') or 0) == 0 else 'auto'),
                    manual=(int((entry or {}).get('priority') or 0) == 0))
        except Exception:
            pass
        if st_name == 'error':
            _ml.log_event('songid', '听歌识曲失败',
                          detail='key=%s：%s' % (key, st_cur.get('error') or st_cur.get('stage') or '识曲失败'),
                          duration_ms=dur_ms, files=fps, status='error')
        elif st_name == 'done':
            title_s = rec.get('title') or st_cur.get('title') or key
            artist_s = rec.get('artist') or ''
            _ml.log_event('songid', '听歌识曲成功',
                          detail='key=%s 识别为「%s」%s（%s）' % (key, title_s, (' - ' + artist_s) if artist_s else '', st_cur.get('stage') or '识曲完成'),
                          duration_ms=dur_ms, files=fps, status='ok')
            if rec.get('matched'):
                _ml.record_artifact('songid', key, ('%s - %s' % (title_s, artist_s)).strip(' -'), fps,
                                    lines_count=int(rec.get('lyric_count') or 0),
                                    extra={'source': 'shazam', 'label': '听歌识曲', 'title': title_s,
                                           'artist': artist_s, 'origin_text': rec.get('origin_text') or ''})
        elif st_name == 'not_found':
            _ml.log_event('songid', '听歌识曲未匹配',
                          detail='key=%s：%s' % (key, st_cur.get('error') or '曲库未匹配到该 BGM'),
                          duration_ms=dur_ms, files=fps, status='info')
    except Exception:
        pass
    if ctx is not None:
        try:
            import lyric_task_manager as _tm_fin
            _tm_fin.finish_task(ctx)
        except Exception:
            pass
    if raised is not None and not _sab(key, entry):
        raise raised


# ----------------------------------------------------------------------------
# 队列调度
# ----------------------------------------------------------------------------
def _position_of(key):
    with _LOCK:
        ordered = sorted(_QUEUE, key=lambda e: (e['priority'], e['ts']))
        for i, e in enumerate(ordered):
            if e['key'] == key:
                return i + 1
    return 0


def status(key):
    key = (key or '').strip()
    with _LOCK:
        st = _STATUS.get(key)
        if st and st.get('state') == 'cancelled':
            return {k: v for k, v in st.items() if not k.startswith('_')}
        if st and st.get('state') in ACTIVE_STATES:
            out = {k: v for k, v in st.items() if not k.startswith('_')}
            if st.get('state') == 'queued':
                out['position'] = _position_of(key)
            cached = read_result(key)
            if cached and cached.get('matched') and st.get('state') in ('origin', 'lyrics'):
                # 识曲已成功，后台还在搜出处/歌词时把已知歌名一并给前端显示
                out.setdefault('title', cached.get('title'))
                out.setdefault('artist', cached.get('artist'))
                out.setdefault('cover', cached.get('cover'))
                out['partial_title'] = cached.get('title')
                out['partial_artist'] = cached.get('artist')
            return out
    cached = read_result(key)
    if cached and cached.get('matched'):
        if not _sid_cache_fresh(cached, key):
            # W61-F1：缓存版本升级/结构过期 → 视为未识曲，由预识别或手动重新识曲刷新
            return {'ok': True, 'key': key, 'state': 'idle', 'status': 'idle',
                    'stage': '识曲缓存版本已升级，待重新识曲', 'cache_stale': True,
                    'cache_ver': _sid_cache_ver(cached), 'cur_cache_ver': SID_CACHE_VER}
        out = dict(cached)
        out.update({'state': 'done', 'status': 'done', 'stage': '识曲完成', 'cached': True,
                    'cache_ver': SID_CACHE_VER, 'trusted': _sid_result_trusted(cached)})
        return out
    if cached and not cached.get('matched'):
        if _sid_neg_cache_valid(cached, key):
            out = dict(cached)
            _neg_state = 'error' if cached.get('transient') else 'not_found'
            out.update({'state': _neg_state, 'status': _neg_state,
                        'stage': ('识曲失败（缓存冷却中）' if cached.get('transient') else '未识别到已知曲目'),
                        'cached': True, 'finished': cached.get('ts')})
            return out
    with _LOCK:
        st = _STATUS.get(key)
        if st:
            return {k: v for k, v in st.items() if not k.startswith('_')}
    return {'ok': True, 'key': key, 'state': 'idle', 'status': 'idle', 'stage': '未识曲'}


def start(item, force=False, auto_lyric=True, priority=0, origin='', auto_apply=False):
    if not origin:
        origin = 'manual' if int(priority or 0) == 0 else 'auto'
    if not item:
        return {'ok': False, 'state': 'error', 'error': '曲目不存在'}
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return {'ok': False, 'state': 'error', 'error': '缺少曲目 key'}
    # 档案去重：同一视频自动识曲已跑过一次（成功或已判定未匹配/失败）→ 不再重复自动识曲；人工点击(priority=0/force)不受限
    if int(priority or 0) > 0 and not force:
        try:
            import lyric_archive as _arc_sid
            if _arc_sid.should_skip_auto(key, _arc_sid.OP_SONGID, item):
                # W61-F1：档案里只有「瞬时失败(error)」不算有效结果，允许自动重试；ERR_CACHE_TTL 内仍由负缓存拦住不重跑 Shazam
                _arc_ent = None
                try:
                    _arc_ent = _arc_sid.get_entry(key, _arc_sid.OP_SONGID, item=item)
                except Exception:
                    _arc_ent = None
                _arc_dec = str(((_arc_ent or {}).get('result') or {}).get('decision') or '')
                if _arc_dec != 'error':
                    return {'ok': True, 'key': key, 'state': 'skipped', 'skipped': True,
                            'stage': '档案已有该视频识曲结果，自动任务不重复识曲（人工点击可重新识曲）'}
        except Exception:
            pass
    if not core_ready():
        if priority == 0:
            return {'ok': True, 'key': key, 'state': 'error', 'status': 'error', 'need_setup': True,
                    'stage': '识曲组件未安装', 'error': '首次使用需安装识曲指纹组件（约 1MB，无需本地 Whisper）'}
        st = setup_state()
        if st.get('state') == 'idle':
            start_setup()
        return {'ok': True, 'key': key, 'state': 'idle', 'need_setup': True, 'stage': '正在准备识曲组件'}

    if priority > 0 and not force:
        ok_e, why = auto_eligible(item)
        if not ok_e:
            return {'ok': True, 'state': 'skipped', 'skipped': True, 'stage': why}
    if force:
        try:
            cancel(keys=[key], reason='song_id_force_restart')
        except Exception:
            pass

    if not force:
        _ck_kind, cached = _sid_cache_lookup(key)
        if _ck_kind == 'hit':
            _record_songid_artifact(key, cached, cached=True)
            # 缓存命中也只展示候选歌词，不自动套用覆盖当前字幕
            return status(key)
        if _ck_kind == 'negative':
            if priority > 0:
                return {'ok': True, 'key': key, 'state': 'skipped', 'skipped': True,
                        'stage': ('此前识曲失败（%.0f 秒冷却缓存）' % ERR_CACHE_TTL) if cached.get('transient') else '此前未识别到（已缓存）'}
            return status(key)
        # 'stale'（缓存版本升级/换 BV）或无缓存：继续走识曲队列；force=True 为用户手动重识，同样跳过缓存

    with _LOCK:
        cur = _STATUS.get(key) or {}
        if cur.get('state') in ACTIVE_STATES:
            for e in _QUEUE:
                if e['key'] == key:
                    if priority < e['priority'] or (force and not e['force']):
                        e['priority'] = int(priority)
                        e['force'] = e['force'] or bool(force)
                    e['auto_lyric'] = e['auto_lyric'] or bool(auto_lyric)
                    e['item'] = item
                    break
            _ensure_worker_locked()
            return status(key)
        if priority > 0 and not force and cur.get('state') in ('error', 'not_found'):
            cool_s = max(ERR_COOLDOWN_AUTO, AUTO_RETRY_TTL)
            if time.time() - float(cur.get('finished') or 0) < cool_s:
                return {'ok': True, 'key': key, 'state': 'skipped', 'skipped': True,
                        'stage': '15 分钟内已识过或失败过，冷却期内直接复用结果（不重复识曲）'}

        _QUEUE[:] = [e for e in _QUEUE if e['key'] != key]
        auto_pend = sum(1 for e in _QUEUE if int(e.get('priority') or 0) > 0)
        # 1) 自动预识别限流：最多保留 2 个自动待办且总待办不超 12；多余自动请求直接合并丢弃
        if origin == 'auto' and (auto_pend >= AUTO_PENDING_MAX or len(_QUEUE) >= MAX_QUEUE_TOTAL):
            now_ts = time.time()
            if now_ts - _LAST_DROP_LOG[0] > 30.0:
                _LAST_DROP_LOG[0] = now_ts
                try:
                    import moni_log as _ml
                    _ml.log_event('songid', '自动识曲限流保护', status='info',
                                  detail='后台自动识曲待办已达上限（自动待办 %d/%d，总待办 %d），多余请求自动合并丢弃以保护 GPU' % (
                                      auto_pend, AUTO_PENDING_MAX, len(_QUEUE)))
                except Exception:
                    pass
            return {'ok': True, 'key': key, 'state': 'skipped', 'skipped': True,
                    'stage': '自动识曲队列限流中（保留最多 %d 个待办），本次自动请求已合并' % AUTO_PENDING_MAX}
        # 2) 用户手动点「识别当前队列」批量请求：独立额度（最多 8 个），满了挤掉最旧自动待办
        if origin == 'user_batch':
            ub_pend = sum(1 for e in _QUEUE if e.get('origin') == 'user_batch')
            if ub_pend >= USER_BATCH_PENDING_MAX:
                return {'ok': True, 'key': key, 'state': 'skipped', 'skipped': True,
                        'stage': '队列识曲待办已达上限 %d，请稍后再试' % USER_BATCH_PENDING_MAX}
        # 3) 手动当前曲识曲（priority=0）与批量请求享有更高优先级：队列满时挤掉最旧的自动待办，手动插队优先
        if len(_QUEUE) >= MAX_QUEUE_TOTAL:
            lo_items = [e for e in _QUEUE if int(e.get('priority') or 0) > 0]
            if lo_items:
                oldest = min(lo_items, key=lambda e: e['ts'])
                _QUEUE[:] = [e for e in _QUEUE if e['key'] != oldest['key']]
                try:
                    with _LOCK:
                        old_st = _STATUS.get(oldest['key'])
                        if old_st and old_st.get('state') == 'queued':
                            _STATUS.pop(oldest['key'], None)
                except Exception:
                    pass
            elif len(_QUEUE) >= MAX_QUEUE_TOTAL:
                return {'ok': True, 'key': key, 'state': 'skipped', 'skipped': True, 'stage': '识曲队列已满，请稍候'}
        cv_now = _cver(key)
        _QUEUE.append({'key': key, 'item': item, 'priority': int(priority), 'origin': origin,
                       'force': bool(force), 'auto_lyric': bool(auto_lyric), 'ts': time.time(), 'cver': cv_now})
        _STATUS[key] = {'ok': True, 'key': key, 'state': 'queued', 'status': 'queued',
                        'stage': '排队等待识曲', 'priority': int(priority), 'ts': time.time(), '_cver': cv_now}
        _ensure_worker_locked()
        return status(key)


def prefetch(items, auto_lyric=True, priority=2, origin='auto'):
    added = 0
    results = {}
    for it in (items or [])[:12]:
        if not it:
            continue
        k = it.get('key') or it.get('bvid') or ''
        st = start(it, force=False, auto_lyric=auto_lyric, priority=priority, origin=origin)
        results[k] = st.get('state') or ''
        if st.get('state') in ACTIVE_STATES and not st.get('skipped'):
            added += 1
    return {'ok': True, 'added': added, 'states': results, 'queue_len': len(_QUEUE)}


def status_batch(keys):
    out = {}
    for k in (keys or [])[:60]:
        k = str(k or '').strip()
        if k:
            out[k] = status(k)
    return out


def overview(keys=None):
    with _LOCK:
        running_key = next((k for k, s in _STATUS.items() if s.get('state') in ACTIVE_STATES and s.get('state') != 'queued'), '')
        qlen = len(_QUEUE)
    st = setup_state()
    return {
        'ok': True, 'engine': core_ready(), 'setup': st,
        'queue_len': qlen, 'running_key': running_key,
        'results': status_batch(keys or []),
    }


def _worker_loop():
    while True:
        with _LOCK:
            if not _QUEUE:
                _STATUS['__worker__'] = {'alive': False}
                return
            _QUEUE.sort(key=lambda e: (e['priority'], e['ts']))
            entry = _QUEUE.pop(0)
            if entry.get('cver') is not None and int(entry.get('cver') or 0) != _cver(entry['key']):
                continue
        try:
            _run_one(entry)
        except Exception as e:
            app.log('song_id worker crash item:', repr(e)[:120])


def _ensure_worker_locked():
    if _WORKER_ALIVE_GLOBAL():
        return
    _STATUS['__worker__'] = {'alive': True}
    t = threading.Thread(target=_wrap_worker, name='song-id-worker', daemon=True)
    t.start()


def _WORKER_ALIVE_GLOBAL():
    return bool((_STATUS.get('__worker__') or {}).get('alive'))


def _wrap_worker():
    try:
        _worker_loop()
    except Exception as e:
        app.log('song_id worker fatal:', repr(e)[:120])
        with _LOCK:
            _STATUS['__worker__'] = {'alive': False}
