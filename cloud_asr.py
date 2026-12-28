#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""B站必剪（Bcut）云端语音识别：低负载单队列、播放列表提前预生成、结果落盘缓存。

实测要点：
- 接口：https://member.bilibili.com/x/bcut/rubick-interface （无需登录 Cookie，纯 urllib）
- model_id=8 建任务、model_id=7 查结果；公开可用模型均为中文模型！
  日语歌会被听成中文谐音，因此自动/预生成场景必须跳过疑似日语歌。
- 轮询间隔 1.5s，遇 HTTP 412/429 退避重试；同一时刻只跑 1 个任务，避免风控与占满带宽。
"""
import os
import re
import json
import time
import shutil
import threading
import tempfile
import subprocess
import urllib.parse
import urllib.request
import urllib.error

import app
import paths

LYRIC_DIR = paths.dir('lyrics')
os.makedirs(LYRIC_DIR, exist_ok=True)

BASE_URL = 'https://member.bilibili.com/x/bcut/rubick-interface'
BCUT_UA = 'Bilibili/1.0.0 (https://www.bilibili.com)'
MODEL_UPLOAD = '8'
MODEL_QUERY = '7'

# 自动预生成只处理 15 分钟以内的曲目，超长整轨合集不自动拉全曲去转写
MAX_AUTO_DUR = 900.0
# 手动强制生成时也最多取前 15 分钟音频，防止超长合集拖垮上传/轮询
MAX_TRANSCRIBE_SEC = 900
# 后台预生成队列上限（低优先级预生成不无限堆积）
MAX_PREFETCH_PENDING = 15
# 失败冷却：避免接口故障或风控时反复重试刷请求
ERR_COOLDOWN_AUTO = 600.0

ACTIVE_STATES = ('queued', 'extracting', 'uploading', 'recognizing')

_LOCK = threading.RLock()
_QUEUE = []          # [{'key', 'item', 'prio', 'force', 'ts'}]，prio 越小越优先（0 手动/当前插队，1 当前曲后台，2 队列预生成）
_STATUS = {}         # key -> 状态 dict
_WORKER_STARTED = False
_CANCEL_VER = {}     # key -> int 取消/覆盖版本号；递增即令旧任务立即作废并停止轮询


class _CloudCancelled(Exception):
    pass


def _cver(key):
    with _LOCK:
        return int(_CANCEL_VER.get(key, 0) or 0)


def _aborted(key, ver):
    try:
        import lyric_task_manager as _tm_c
        if _tm_c.is_current_thread_cancelled(key):
            return True
    except Exception:
        pass
    return int(ver if ver is not None else -1) != _cver(key)


def _sleep_abort(sec, should_abort=None):
    end = time.time() + float(sec)
    while time.time() < end:
        if should_abort and should_abort():
            raise _CloudCancelled('任务已取消')
        time.sleep(min(0.2, max(0.01, end - time.time())))
    if should_abort and should_abort():
        raise _CloudCancelled('任务已取消')


def cancel(keys=None, exclude_keys=None, reason='manual_cancel'):
    """取消云端必剪任务：立即剔除内存队列并递增版本号，使正在轮询/下载/重试的线程立即中止。"""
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
                          'stage': '云字幕已取消（切歌/刷新）', 'cancelled': True,
                          'error': str(reason or 'cancelled')[:80], 'finished': now, 'cancelled_at': now}
    return {'ok': True, 'cancelled_keys': sorted(cand), 'ts': now}

_BAD_LINE_RE = re.compile(
    r'^(?:music|music\s*\.|♪+|\[?音乐\]?|纯音乐|bgm|'
    r'谢谢观看|感谢观看|谢谢收看|感谢收看|谢谢大家|感谢大家|'
    r'字幕|字幕组|字幕由.*|本字幕.*|请不吝点赞.*|点赞.*订阅.*|欢迎订阅.*|'
    r'thanks?\s+for\s+watching.*|thank\s+you.*)$', re.I)


def _safe(key):
    return re.sub(r'[^0-9A-Za-z_\-]', '_', key or 'x')


def result_path(key):
    return os.path.join(LYRIC_DIR, _safe(key) + '.bcut.json')


def read_result(key):
    try:
        with open(result_path(key), 'r', encoding='utf-8') as f:
            data = json.load(f)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get('ok') or len(data.get('lines') or []) < 2:
        return None
    return data


def _write_result(key, data):
    p = result_path(key)
    tmp = p + '.tmp%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


def _clean_text(s):
    s = re.sub(r'\s+', ' ', (s or '').strip())
    s = s.strip('♪ ').strip() if s in ('♪', ' ♪ ') else s
    s = re.sub(r'\s*♪\s*', ' ', s)
    s = re.sub(r'\s+', ' ', s).strip()
    return s


def _lines_from_utterances(utterances):
    raw = []
    for u in utterances or []:
        if not isinstance(u, dict):
            continue
        txt = _clean_text(str(u.get('transcript') or ''))
        if not txt or _BAD_LINE_RE.match(txt):
            continue
        if len(re.sub(r'\W', '', txt)) < 1:
            continue
        try:
            t0 = round(float(u.get('start_time') or 0) / 1000.0, 2)
            t1 = round(float(u.get('end_time') or 0) / 1000.0, 2)
        except Exception:
            continue
        if t1 < t0:
            t1 = t0
        raw.append([t0, txt, t1])
    raw.sort(key=lambda x: x[0])
    # 去掉紧挨着重复刷出的完全同文本碎片（云端模型偶尔在长音上重复吐同一句）
    lines = []
    for ln in raw:
        if lines and ln[1] == lines[-1][1] and ln[0] - lines[-1][0] < 1.0:
            continue
        lines.append(ln)
    return lines


# ----------------------------------------------------------------------------
# Bcut HTTP 流程
# ----------------------------------------------------------------------------
def _req(method, url, payload=None, raw_body=None, extra_headers=None, timeout=45, should_abort=None):
    hdrs = {'User-Agent': BCUT_UA}
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        hdrs['Content-Type'] = 'application/json'
    elif raw_body is not None:
        data = raw_body
    if extra_headers:
        hdrs.update(extra_headers)
    last = ''
    for attempt in range(4):
        if should_abort and should_abort():
            raise _CloudCancelled('任务已取消')
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                body = r.read()
                etag = r.headers.get('Etag') or r.headers.get('ETag')
                if method == 'PUT':
                    return {'etag': (etag or '').strip('"'), 'body': body}
                j = json.loads(body.decode('utf-8', 'replace'))
                code = j.get('code')
                if code in (0, 200) or (code is None and 'data' in j):
                    return j
                # Bcut 有时业务码非 0 但 data 已就绪（如 task_id），先检查必要字段
                last = 'code=%s msg=%s' % (code, str(j.get('message') or '')[:80])
                if code in (-412, 412, 429, -400, 139105) and attempt < 3:
                    _sleep_abort(3.0 * (attempt + 1), should_abort)
                    continue
                raise RuntimeError(last)
        except _CloudCancelled:
            raise
        except urllib.error.HTTPError as e:
            code = e.code
            try:
                e.read()
            except Exception:
                pass
            e.close()
            last = 'HTTP %s' % code
            if code in (412, 429, 500, 502, 503, 504) and attempt < 3:
                _sleep_abort(3.5 * (attempt + 1), should_abort)
                continue
            raise RuntimeError(last)
        except urllib.error.URLError as e:
            if should_abort and should_abort():
                raise _CloudCancelled('任务已取消')
            last = '网络错误 %s' % str(e.reason or e)[:80]
            if attempt < 3:
                _sleep_abort(2.0 * (attempt + 1), should_abort)
                continue
            raise RuntimeError(last)
        except RuntimeError:
            raise
        except Exception as e:
            if should_abort and should_abort():
                raise _CloudCancelled('任务已取消')
            last = repr(e)[:100]
            if attempt < 3:
                _sleep_abort(2.0, should_abort)
                continue
            raise RuntimeError(last)
    raise RuntimeError(last or '请求失败')


def bcut_transcribe(mp3_path, on_stage=None, should_abort=None):
    """上传 mp3 到必剪并轮询出带时间轴的 utterances 列表（支持 should_abort 立即中止 150s 轮询）。"""
    if should_abort and should_abort():
        raise _CloudCancelled('任务已取消')
    with open(mp3_path, 'rb') as f:
        blob = f.read()
    size = len(blob)
    if size < 2000:
        raise RuntimeError('提取出的音频太小（可能该视频无人声或音频为空）')
    if on_stage:
        on_stage('uploading', '正在上传音频到 B 站云端')
    c = _req('POST', BASE_URL + '/resource/create', payload={
        'type': 2, 'name': 'audio.mp3', 'size': size,
        'ResourceFileType': 'mp3', 'model_id': MODEL_UPLOAD,
    }, should_abort=should_abort)
    d = c.get('data') or {}
    in_boss_key = d.get('in_boss_key') or d.get('InBossKey')
    resource_id = d.get('resource_id') or d.get('ResourceId')
    upload_id = d.get('upload_id') or d.get('UploadId')
    urls = d.get('upload_urls') or []
    per_size = int(d.get('per_size') or 0)
    if not (in_boss_key and urls):
        raise RuntimeError('必剪创建上传任务失败（未返回上传地址）')
    if not per_size:
        per_size = max(1, size // max(1, len(urls)))

    etags = []
    for i, u in enumerate(urls):
        if should_abort and should_abort():
            raise _CloudCancelled('任务已取消')
        chunk = blob[i * per_size:(i + 1) * per_size]
        if not chunk and len(urls) > 1:
            continue
        r = _req('PUT', u, raw_body=chunk, timeout=20, should_abort=should_abort)
        if r.get('etag'):
            etags.append(r['etag'])
        else:
            raise RuntimeError('分片上传未返回 Etag')

    comp = _req('POST', BASE_URL + '/resource/create/complete', payload={
        'InBossKey': in_boss_key, 'ResourceId': resource_id,
        'Etags': ','.join(etags), 'UploadId': upload_id,
        'model_id': MODEL_UPLOAD,
    }, should_abort=should_abort)
    download_url = ((comp.get('data') or {}).get('download_url')) or ''
    if not download_url:
        raise RuntimeError('必剪合并分片失败')

    tj = _req('POST', BASE_URL + '/task', payload={
        'resource': download_url, 'model_id': MODEL_UPLOAD,
    }, should_abort=should_abort)
    task_id = ((tj.get('data') or {}).get('task_id')) or ''
    if not task_id:
        raise RuntimeError('必剪创建识别任务失败')

    if on_stage:
        on_stage('recognizing', 'B 站云端正在识别歌词')
    deadline = time.time() + 150
    polls = 0
    while time.time() < deadline:
        _sleep_abort(1.5, should_abort)
        polls += 1
        try:
            r = _req('GET', BASE_URL + '/task/result?model_id=%s&task_id=%s' % (MODEL_QUERY, task_id),
                     timeout=10, should_abort=should_abort)
        except _CloudCancelled:
            raise
        except Exception as e:
            app.log('bcut poll transient err:', repr(e)[:80])
            continue
        data = r.get('data') or {}
        state = data.get('state')
        if state == 4:
            res_raw = data.get('result') or '{}'
            res = json.loads(res_raw) if isinstance(res_raw, str) else (res_raw or {})
            utts = res.get('utterances') or []
            return utts
        if state in (5, 6, 7, -1):
            raise RuntimeError('云端识别任务失败（state=%s）' % state)
    raise RuntimeError('云端识别超时（150 秒未完成）')


# ----------------------------------------------------------------------------
# 音频下载与压缩（16k 单声道 mp3，体积小、上传极快）
# ----------------------------------------------------------------------------
def _ffmpeg_bin():
    p = paths.resource_path('ffmpeg.exe')
    if p and os.path.exists(p):
        return p
    alt = os.path.join(os.path.dirname(os.path.abspath(paths.SOURCE_DIR)), 'tools', 'ffmpeg.exe')
    if os.path.exists(alt):
        return alt
    return shutil.which('ffmpeg') or 'ffmpeg'


def _extract_mp3(item, workdir, max_sec, on_stage, should_abort=None):
    if on_stage:
        on_stage('extracting', '正在下载音频流')
    ent = app.fetch_playurl(item)
    urls = (ent or {}).get('urls') or []
    if not urls:
        raise RuntimeError('拿不到音频流地址')
    m4s = os.path.join(workdir, 'src.m4a')
    last = ''
    for u in urls[:3]:
        if should_abort and should_abort():
            raise _CloudCancelled('任务已取消')
        try:
            req = urllib.request.Request(u, headers={
                'User-Agent': app.UA, 'Referer': 'https://www.bilibili.com/',
                'Origin': 'https://www.bilibili.com',
            })
            with urllib.request.urlopen(req, timeout=20) as r, open(m4s, 'wb') as f:
                while True:
                    if should_abort and should_abort():
                        raise _CloudCancelled('任务已取消')
                    b = r.read(256 * 1024)
                    if not b:
                        break
                    f.write(b)
            if os.path.getsize(m4s) > 10000:
                break
        except _CloudCancelled:
            raise
        except Exception as e:
            last = repr(e)[:100]
            m4s_bad = m4s
            try:
                os.remove(m4s_bad)
            except Exception:
                pass
    else:
        raise RuntimeError('音频下载失败：' + last)

    if on_stage:
        on_stage('extracting', '正在压缩为轻量语音识别音频')
    mp3 = os.path.join(workdir, 'voice.mp3')
    cmd = [_ffmpeg_bin(), '-y', '-t', str(max_sec), '-i', m4s,
           '-vn', '-ac', '1', '-ar', '16000', '-b:a', '32k', mp3]
    flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags)
    t_p = time.time()
    try:
        while proc.poll() is None:
            if should_abort and should_abort():
                proc.kill()
                proc.wait(timeout=5)
                raise _CloudCancelled('任务已取消')
            if time.time() - t_p > 120:
                proc.kill()
                proc.wait(timeout=5)
                raise RuntimeError('ffmpeg 提取音频超时')
            time.sleep(0.2)
        err_b = proc.stderr.read() if proc.stderr else b''
    finally:
        if proc.poll() is None:
            proc.kill()
    if proc.returncode != 0 or not os.path.exists(mp3) or os.path.getsize(mp3) < 2000:
        raise RuntimeError('ffmpeg 提取音频失败：' + err_b.decode('utf-8', 'replace')[-120:])
    return mp3


# ----------------------------------------------------------------------------
# 语种与资格判断
# ----------------------------------------------------------------------------
def is_ja_suspect(item):
    """是否疑似日语歌（标题假名 / 标签或标题判定偏好日语）。日语歌不自动用中文模型转写，防谐音垃圾。"""
    if not item:
        return False
    title = item.get('title') or ''
    if re.search(r'[\u3040-\u30ff]', title):
        return True
    try:
        import lyrics as lyrmod
        langs = lyrmod._item_langs(item)
        return bool(langs and langs[0] == 'ja')
    except Exception:
        return False


def lowvocal_path(key):
    return os.path.join(LYRIC_DIR, _safe(key) + '.bcut_lowvocal.json')


def read_lowvocal(key, max_age=30 * 86400):
    try:
        p = lowvocal_path(key)
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if isinstance(d, dict) and d.get('no_vocals') and time.time() - float(d.get('ts') or 0) < max_age:
            return d
    except Exception:
        pass
    return None


def _write_lowvocal(key, data):
    p = lowvocal_path(key)
    tmp = p + '.tmp%d' % os.getpid()
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(tmp, p)


def auto_eligible(item):
    dur = 0.0
    try:
        dur = float(item.get('duration') or 0)
    except Exception:
        dur = 0.0
    key = item.get('key') or item.get('bvid') or ''
    if key and read_lowvocal(key):
        return False, '纯音乐/无人声（云端已确认无唱词，不再自动重复转写）'
    try:
        import lyrics as _ly
        if _ly._is_instrumental_like(item):
            return False, '纯音乐/无人声改编曲，跳过云端唱词识别（避免幻觉词，改用原曲 LRC 匹配）'
    except Exception:
        pass
    if dur and dur > MAX_AUTO_DUR:
        return False, '视频超过 15 分钟，跳过自动云端预生成'
    if is_ja_suspect(item):
        return False, '疑似日语歌（必剪公开模型为中文，防谐音误转写）'
    return True, ''


def _run_one(entry):
    key = entry['key']
    item = entry['item']
    force = entry['force']
    ver = entry.get('ver', _cver(key))
    ctx = None
    try:
        import lyric_task_manager as _tm_r
        ctx = _tm_r.begin(key, kind='cloud_asr', register=True)
        ver = max(ver, _cver(key)) if ver is None else ver
    except Exception:
        ctx = None

    def _ab():
        return _aborted(key, ver) or (ctx is not None and ctx.is_cancelled())

    def set_st(state, stage, **kw):
        with _LOCK:
            # 旧代任务绝不覆盖同 key 新任务状态；cancelled 状态仅在未被新任务取代时写入
            cur = _STATUS.get(key) or {}
            if state != 'cancelled' and _ab():
                return
            if cur.get('state') in ACTIVE_STATES and cur.get('_ver') is not None and int(cur.get('_ver') or 0) != int(ver or 0):
                return
            st = dict(cur)
            st.update({'ok': state not in ('error', 'cancelled'), 'key': key, 'state': state,
                       'status': state, 'stage': stage, '_ver': ver})
            st.update(kw)
            _STATUS[key] = st

    t0 = time.time()
    if ctx is not None:
        ctx._bcut_start_ts = t0
    try:
        if _ab():
            raise _CloudCancelled('任务已取消')
        if not force:
            cached = read_result(key)
            if cached:
                set_st('done', '已完成', finished=time.time(), cached=True)
                return
        scope = ctx.use() if ctx is not None else _NullCtx()
        with scope:
            with tempfile.TemporaryDirectory(prefix='bcut_') as tmpd:
                mp3 = _extract_mp3(item, tmpd, MAX_TRANSCRIBE_SEC,
                                   lambda st, msg: set_st(st, msg, started=t0), should_abort=_ab)
                if _ab():
                    raise _CloudCancelled('任务已取消')
                utts = bcut_transcribe(mp3, on_stage=lambda st, msg: set_st(st, msg, started=t0), should_abort=_ab)
        if _ab():
            raise _CloudCancelled('任务已取消')
        lines = _lines_from_utterances(utts)
        if _ab():
            raise _CloudCancelled('任务已取消')
        if len(lines) < 4:
            msg = '云端未识别到足够有效唱词（仅 %d 行，可能是纯音乐/无人声）' % len(lines)
            _write_lowvocal(key, {'no_vocals': True, 'n': len(lines), 'ts': time.time()})
            set_st('error', '云端未识别到唱词（疑似纯音乐）', error=msg, finished=time.time(), no_vocals=True)
            return
        dur = float(item.get('duration') or 0)
        t_dur = min(dur, float(MAX_TRANSCRIBE_SEC)) if dur else float(MAX_TRANSCRIBE_SEC)
        data = {
            'ok': True, 'source': 'bcut', 'source_name': 'B站云字幕',
            'match': '必剪云端实时识别', 'lines': lines, 'has_time': True,
            'transcribed_dur': round(t_dur, 1), 'dur': dur,
            'took': round(time.time() - t0, 2),
            'updated_at': time.time(), 'lang': 'zh',
        }
        with _LOCK:
            still_ok = not _ab()
        if not still_ok:
            raise _CloudCancelled('任务已取消')
        _write_result(key, data)
        try:
            if os.path.exists(lowvocal_path(key)):
                os.remove(lowvocal_path(key))
        except Exception:
            pass
        set_st('done', '云字幕已生成', finished=time.time(), took=data['took'], cached=False, count=len(lines))
        app.log('cloud_asr done %s lines=%d took=%.1fs' % (key, len(lines), data['took']))
    except _CloudCancelled:
        if ctx is not None and not ctx.cancel_reason:
            ctx.cancel('bcut_aborted')
        set_st('cancelled', '云字幕已取消', finished=time.time(), cancelled=True)
    except Exception as e:
        if _ab():
            set_st('cancelled', '云字幕已取消', finished=time.time(), cancelled=True)
        else:
            err = str(e)[:160]
            app.log('cloud_asr error %s: %s' % (key, err))
            set_st('error', '云字幕生成失败', error=err, finished=time.time())
    finally:
        if ctx is not None:
            try:
                import lyric_task_manager as _tm_f
                _tm_f.finish_task(ctx)
            except Exception:
                pass


class _NullCtx(object):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _worker_loop():
    while True:
        with _LOCK:
            if not _QUEUE:
                break
            # 按优先级（数值小优先），同级按入队先后
            _QUEUE.sort(key=lambda e: (e['prio'], e['ts']))
            entry = _QUEUE.pop(0)
            if int(entry.get('ver') or 0) != _cver(entry['key']):
                continue
            set_st_queued_running = dict(_STATUS.get(entry['key']) or {})
            set_st_queued_running.update({'state': 'extracting', 'status': 'extracting',
                                          'stage': '准备开始云端识别', 'started': time.time(),
                                          '_ver': entry.get('ver')})
            _STATUS[entry['key']] = set_st_queued_running
        _run_one(entry)


def _ensure_worker():
    with _LOCK:
        if _STATUS.get('__worker_thread__', {}).get('alive'):
            return
        def _wrap():
            try:
                while True:
                    _worker_loop()
                    with _LOCK:
                        if _QUEUE:
                            continue
                        _STATUS['__worker_thread__'] = {'alive': False}
                        return
            except Exception as e:
                app.log('cloud_asr worker crash:', repr(e)[:120])
                with _LOCK:
                    _STATUS['__worker_thread__'] = {'alive': False}
        _STATUS['__worker_thread__'] = {'alive': True}
        t = threading.Thread(target=_wrap, name='bcut-cloud', daemon=True)
        t.start()


def _position_of(key):
    with _LOCK:
        ordered = sorted(_QUEUE, key=lambda e: (e['prio'], e['ts']))
        for i, e in enumerate(ordered):
            if e['key'] == key:
                return i + 1
    return 0


def status(key):
    with _LOCK:
        st = _STATUS.get(key)
        if st and st.get('state') in ACTIVE_STATES:
            out = {k: v for k, v in st.items() if not k.startswith('_')}
            if st.get('state') == 'queued':
                out['position'] = _position_of(key)
            return out
        if st and st.get('state') == 'cancelled' and not st.get('cleared'):
            return {k: v for k, v in st.items() if not k.startswith('_')}
    cached = read_result(key)
    if cached:
        return {'ok': True, 'key': key, 'state': 'done', 'status': 'done', 'stage': '已完成',
                'count': len(cached.get('lines') or []), 'took': cached.get('took'), 'cached': True}
    lv = read_lowvocal(key)
    if lv:
        return {'ok': True, 'key': key, 'state': 'error', 'status': 'error', 'stage': '云端未识别到唱词（疑似纯音乐）',
                'error': '云端未识别到足够有效唱词（可能是纯音乐/无人声）', 'no_vocals': True, 'finished': lv.get('ts')}
    if st:
        return {k: v for k, v in st.items() if not k.startswith('_')}
    return {'ok': True, 'key': key, 'state': 'idle', 'status': 'idle', 'stage': '未生成'}


def start(item, force=False, priority=0):
    """把一首歌加入云端识别（priority 0=手动立即插队，1=当前曲后台自动，2=播放列表预生成）。"""
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return {'ok': False, 'error': '缺少曲目 key'}
    if priority > 0 and not force:
        try:
            import lyric_task_manager as _tm_c
            if not _tm_c.cloud_auto_enabled():
                return {'ok': False, 'state': 'skipped', 'status': 'skipped', 'skipped': True,
                        'error': '自动云端识别已被任务策略关闭（可用 force=True 手动触发）'}
        except Exception:
            pass
        ok_e, why = auto_eligible(item)
        if not ok_e:
            return {'ok': False, 'state': 'skipped', 'status': 'skipped', 'skipped': True, 'error': why}
    if not force:
        lv0 = read_lowvocal(key)
        if lv0 and priority > 0:
            return {'ok': False, 'state': 'skipped', 'status': 'skipped', 'skipped': True, 'no_vocals': True,
                    'error': '纯音乐/无人声（云端已确认无唱词）'}
        cached = read_result(key)
        if cached:
            with _LOCK:
                _STATUS[key] = {'ok': True, 'key': key, 'state': 'done', 'status': 'done',
                                'stage': '已完成', 'cached': True, 'count': len(cached.get('lines') or [])}
            return status(key)
    with _LOCK:
        cur = _STATUS.get(key) or {}
        if cur.get('state') in ACTIVE_STATES:
            # 已在队列：若新请求优先级更高则提升优先级
            for e in _QUEUE:
                if e['key'] == key:
                    if priority < e['prio'] or (force and not e['force']):
                        e['prio'] = priority
                        e['force'] = e['force'] or force
                        e['item'] = item
                    break
            _ensure_worker()
            return status(key)
        # 自动任务遇近期失败冷却则不再反复重试
        if priority > 0 and not force and cur.get('state') == 'error':
            if time.time() - float(cur.get('finished') or 0) < ERR_COOLDOWN_AUTO:
                out = dict(cur)
                out['cooldown'] = True
                return out
        # 清掉队列里旧的同 key 项后重新插入，并递增 ver 作废仍在收尾的旧线程
        _QUEUE[:] = [e for e in _QUEUE if e['key'] != key]
        _CANCEL_VER[key] = int(_CANCEL_VER.get(key, 0) or 0) + 1
        ver_new = _CANCEL_VER[key]
        _QUEUE.append({'key': key, 'item': item, 'prio': int(priority), 'force': bool(force),
                       'ts': time.time(), 'ver': ver_new})
        _STATUS[key] = {'ok': True, 'key': key, 'state': 'queued', 'status': 'queued',
                        'stage': '已加入云字幕队列', 'priority': priority, 'ts': time.time(), '_ver': ver_new}
    _ensure_worker()
    return status(key)


def prefetch(items):
    """批量低优先级预生成（串行单 worker，最多积压 MAX_PREFETCH_PENDING 条预生成任务）。"""
    try:
        import lyric_task_manager as _tm_p
        if not _tm_p.cloud_auto_enabled():
            return {'ok': True, 'queued': 0, 'skipped': len(items or []), 'disabled': True}
    except Exception:
        pass
    added = 0
    skipped = {}
    with _LOCK:
        pending_low = sum(1 for e in _QUEUE if e['prio'] >= 2)
        active_cnt = sum(1 for st in _STATUS.values() if st.get('state') in ACTIVE_STATES)
    slots = max(0, MAX_PREFETCH_PENDING - pending_low - max(0, active_cnt - 1))
    for it in items or []:
        if slots <= 0:
            break
        key = (it or {}).get('key') or (it or {}).get('bvid') or ''
        if not key:
            continue
        ok_e, why = auto_eligible(it)
        if not ok_e:
            skipped[key] = why
            continue
        if read_result(key):
            skipped[key] = '已有缓存'
            continue
        with _LOCK:
            cur = _STATUS.get(key) or {}
            if cur.get('state') in ACTIVE_STATES:
                skipped[key] = '已在队列'
                continue
            if cur.get('state') == 'error' and time.time() - float(cur.get('finished') or 0) < ERR_COOLDOWN_AUTO:
                skipped[key] = '失败冷却中'
                continue
        start(it, force=False, priority=2)
        added += 1
        slots -= 1
    return {'ok': True, 'queued': added, 'skipped': len(skipped)}
