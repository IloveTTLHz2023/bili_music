#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一下载中心：音频 / MV(自动混流) / 多源歌词字幕 / 弹幕 / 评论 打包下载。

后台线程跑单个任务，文件平铺落盘到 cache_media.DOWNLOADS（downloads/），
直接复用 GET /downloads/<name> 下载与 POST /api/media/open 打开目录。
仅使用标准库与项目已有模块。
"""
import os
import io
import re
import csv
import json
import time
import uuid
import zipfile
import threading
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from xml.sax.saxutils import escape as xml_escape

import app
import paths
import cache_media as cm

BASE = paths.RESOURCE_DIR if paths.IS_FROZEN else paths.SOURCE_DIR
DOWNLOADS = cm.DOWNLOADS
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36')

_LOCK = threading.Lock()
PACK_JOBS = {}
_LYRIC_PIDS = ('bilibili', 'netease', 'lrclib', 'kugou', 'migu', 'asr')


_WIN_RESERVED = {'CON', 'PRN', 'AUX', 'NUL'} | {'COM%d' % i for i in range(1, 10)} | {'LPT%d' % i for i in range(1, 10)}


def _safe_name(s, maxlen=72):
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', '_', str(s or ''))
    s = re.sub(r'\s+', ' ', s).strip()
    s = s[:maxlen].rstrip(' .') or 'track'
    if s.upper() in _WIN_RESERVED:
        s = '_' + s
    return s


def _base_name(item):
    title = _safe_name(item.get('title') or item.get('name') or 'music', 56)
    bvid = _safe_name(item.get('bvid') or item.get('key') or '', 24)
    return '%s_%s' % (title, bvid) if bvid else title


def _public_status(job):
    return {
        'ok': True,
        'job_id': job['job_id'],
        'title': job['title'],
        'bvid': job['bvid'],
        'status': job['status'],
        'percent': job['percent'],
        'steps': [dict(s) for s in job['steps']],
        'files': [dict(f) for f in job['files']],
        'zip_url': job.get('zip_url') or '',
        'error': job.get('error') or '',
        'created_at': job['created_at'],
        'updated_at': job['updated_at'],
    }


def get_status(job_id):
    with _LOCK:
        job = PACK_JOBS.get(str(job_id or ''))
        if not job:
            return {'ok': False, 'error': '下载任务不存在（可能服务已重启）'}
        return _public_status(job)


def list_jobs():
    with _LOCK:
        arr = sorted(PACK_JOBS.values(), key=lambda j: j['created_at'], reverse=True)[:10]
        return {'ok': True, 'jobs': [_public_status(j) for j in arr]}


def _http_headers():
    h = {'User-Agent': UA, 'Referer': 'https://www.bilibili.com/', 'Origin': 'https://www.bilibili.com'}
    try:
        ck = app.full_cookie()
        if ck:
            h['Cookie'] = ck
    except Exception:
        pass
    return h


def _download_to(urls, dst, label, progress_cb=None):
    if not isinstance(urls, (list, tuple)):
        urls = [urls]
    last_err = '无下载地址'
    tmp = dst + '.part'
    for idx, u in enumerate([x for x in urls if x]):
        try:
            if progress_cb:
                progress_cb('正在下载 %s%s' % (label, '（备用线路 %d）' % idx if idx else ''))
            req = urllib.request.Request(u, headers=_http_headers())
            with urllib.request.urlopen(req, timeout=25) as r, open(tmp, 'wb') as f:
                total = 0
                while True:
                    chunk = r.read(1024 * 128)
                    if not chunk:
                        break
                    f.write(chunk)
                    total += len(chunk)
            if total < 4096:
                raise RuntimeError('下载内容过小（%d B），疑似异常响应' % total)
            os.replace(tmp, dst)
            return total
        except Exception as e:
            last_err = str(e)[:100]
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    raise RuntimeError('下载失败：' + last_err)


def _record_file(job, path):
    fn = os.path.basename(path)
    size = os.path.getsize(path) if os.path.exists(path) else 0
    job['_paths'].append(path)
    job['files'].append({
        'name': fn,
        'size_mb': round(size / (1024.0 * 1024.0), 2),
        'size': size,
        'url': '/downloads/' + urllib.parse.quote(fn),
    })


def _write_text_file(job, path, text, encoding='utf-8'):
    tmp = path + '.part'
    with open(tmp, 'wb') as f:
        f.write(text.encode(encoding))
    os.replace(tmp, path)
    _record_file(job, path)


def _finish_job(job):
    with _LOCK:
        ok_files = len(job['files'])
        fails = sum(1 for s in job['steps'] if s['status'] == 'fail')
        skips = sum(1 for s in job['steps'] if s['status'] == 'skip')
        if ok_files == 0 and fails > 0:
            job['status'] = 'fail'
            job['error'] = '没有文件下载成功，请查看各步骤原因'
        elif fails > 0:
            job['status'] = 'partial'
        else:
            job['status'] = 'done'
        job['percent'] = 100 if job['status'] in ('done', 'partial', 'fail') else job['percent']
        job['updated_at'] = time.time()
        job['_finished_paths'] = list(job['_paths'])


# ----------------------------------------------------------------------------
# 纯格式化函数（可离线单测）
# ----------------------------------------------------------------------------
def _ts_mmss(t):
    t = max(0.0, float(t or 0))
    m = int(t // 60)
    s = t - m * 60
    return '%02d:%05.2f' % (m, s)


def _ts_srt(t):
    ms_total = int(round(max(0.0, float(t or 0)) * 1000))
    h = ms_total // 3600000
    ms_total %= 3600000
    m = ms_total // 60000
    ms_total %= 60000
    s = ms_total // 1000
    ms = ms_total % 1000
    return '%02d:%02d:%02d,%03d' % (h, m, s, ms)


def _norm_lyric_lines(lines):
    out = []
    for x in lines or []:
        try:
            if isinstance(x, dict):
                t, tx = float(x.get('t') or 0), str(x.get('text') or '')
                e = float(x.get('end') or 0)
            else:
                t, tx = float(x[0] or 0), str(x[1] if len(x) > 1 else '')
                e = float(x[2] or 0) if len(x) > 2 and x[2] else 0
        except Exception:
            continue
        tx = tx.strip()
        if tx:
            out.append((t, tx, e))
    out.sort(key=lambda r: r[0])
    return out


def fmt_lrc(lines, has_time=True, title='', artist=''):
    norm = _norm_lyric_lines(lines)
    head = []
    if title:
        head.append('[ti:%s]' % title)
    if artist:
        head.append('[ar:%s]' % artist)
    head.append('[by:bili_music]')
    body = []
    for i, (t, tx, e) in enumerate(norm):
        if has_time:
            body.append('[%s]%s' % (_ts_mmss(t), tx))
        else:
            body.append(tx)
    return '\n'.join(head + body) + '\n'


def fmt_srt(lines):
    norm = _norm_lyric_lines(lines)
    blocks = []
    for i, (t, tx, e) in enumerate(norm):
        nxt = norm[i + 1][0] if i + 1 < len(norm) else t + 4.0
        end = e if (e and e > t) else min(nxt, t + 6.0)
        if end <= t:
            end = t + 1.5
        blocks.append('%d\n%s --> %s\n%s\n' % (i + 1, _ts_srt(t), _ts_srt(end), tx))
    return '\n'.join(blocks)


def fmt_txt(lines):
    norm = _norm_lyric_lines(lines)
    return '\n'.join(tx for _, tx, _ in norm) + '\n'


def fmt_dm_xml(dm_list, cid=''):
    head = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<i><chatserver>chat.bilibili.com</chatserver>'
            '<chatid>%s</chatid><mission>0</mission><maxlimit>3000</maxlimit>'
            '<state>0</state><real_name>0</real_name><source>e-r</source></i>\n')
    rows = [head.replace('</i>\n', '>\n')]
    for x in dm_list or []:
        try:
            t, mode, size, color, txt = float(x[0]), int(x[1]), float(x[2]), int(x[3]), str(x[4] or '')
        except Exception:
            continue
        if not txt:
            continue
        p = '%.3f,%d,%.1f,%d,0,0,0,0' % (max(0.0, t), mode, size, color)
        rows.append('<d p="%s">%s</d>\n' % (p, xml_escape(txt)))
    rows.append('</i>\n')
    return ''.join(rows).encode('utf-8')


def _iter_comment_flat(replies):
    seen = set()

    def walk(r, depth=0):
        if not isinstance(r, dict):
            return
        rid = str(r.get('rpid') or '')
        if not rid or rid in seen:
            return
        seen.add(rid)
        yield r, depth
        for sub in (r.get('replies') or []):
            for item in walk(sub, depth + 1):
                yield item

    for r in replies or []:
        for item in walk(r, 0):
            yield item


def fmt_comments_csv(replies):
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator='\r\n')
    w.writerow(['层级', '评论ID', '根评论ID', '用户昵称', 'mid', '等级', '是否UP主', '点赞数', '回复数',
                '发布时间', 'IP属地', '评论内容'])
    for r, depth in _iter_comment_flat(replies):
        ct = r.get('ctime') or 0
        try:
            cts = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(int(ct))) if ct else ''
        except Exception:
            cts = ''
        w.writerow([
            '主评论' if depth == 0 else '楼中楼', r.get('rpid') or '', r.get('root') or '',
            r.get('uname') or '', r.get('mid') or '', r.get('level') or 0,
            '是' if r.get('is_up') else '', r.get('like') or 0, r.get('rcount') or 0,
            cts, r.get('location') or '', (r.get('msg') or '').replace('\r', ' ').strip(),
        ])
    return buf.getvalue()


def fmt_comments_txt(replies):
    out = []
    for r, depth in _iter_comment_flat(replies):
        indent = '' if depth == 0 else '  └─ '
        like = r.get('like') or 0
        up = '[UP] ' if r.get('is_up') else ''
        out.append('%s%s%s：%s  (赞 %d)' % (indent, up, r.get('uname') or '', (r.get('msg') or '').replace('\n', ' '), like))
    return '\n'.join(out) + '\n'


# ----------------------------------------------------------------------------
# 任务执行
# ----------------------------------------------------------------------------
def _step_start(job, idx, msg):
    with _LOCK:
        job['steps'][idx]['status'] = 'running'
        job['steps'][idx]['msg'] = msg
        job['updated_at'] = time.time()


def _step_end(job, idx, ok, msg):
    with _LOCK:
        job['steps'][idx]['status'] = 'ok' if ok else 'fail'
        job['steps'][idx]['msg'] = msg
        job['updated_at'] = time.time()


def _recalc_percent(job, total_units):
    done = sum(int(s.get('weight_done') or 0) for s in job['steps'])
    # 用已完成步骤数 / 总步骤数为主（运行中的步骤给少量推进）
    finished = sum(1 for s in job['steps'] if s['status'] in ('ok', 'fail', 'skip'))
    running = sum(1 for s in job['steps'] if s['status'] == 'running')
    n = max(1, len(job['steps']))
    job['percent'] = min(99, int((finished + running * 0.35) * 100 / n))


def _dl_audio(job, base):
    aq = job['opts'].get('audio_q') or None
    try:
        aq = int(aq) if aq else None
    except Exception:
        aq = None
    info = app.fetch_playurl(job['item'], aq=aq)
    urls = (info or {}).get('urls') or []
    dst = os.path.join(DOWNLOADS, base + '_音频.m4a')
    sz = _download_to(urls, dst, '音频')
    _record_file(job, dst)
    return True, '已保存音频（%.2f MB）' % (sz / 1048576.0)


def _dl_video(job, base):
    qn = job['opts'].get('video_qn') or None
    try:
        qn = int(qn) if qn else None
    except Exception:
        qn = None
    vinfo = app.fetch_video(job['item'], qn=qn)
    urls = (vinfo or {}).get('urls') or []
    tmp_dir = os.path.join(DOWNLOADS, '_dl_tmp_' + job['job_id'])
    os.makedirs(tmp_dir, exist_ok=True)
    vpath = os.path.join(tmp_dir, 'video.m4v')
    apath = os.path.join(tmp_dir, 'audio.m4a')
    out_mp4 = os.path.join(DOWNLOADS, base + '_MV.mp4')
    muxed = False
    note = ''
    try:
        vsz = _download_to(urls, vpath, 'MV 画面流')
        try:
            ainfo = app.fetch_playurl(job['item'])
            _download_to((ainfo or {}).get('urls') or [], apath, 'MV 音轨')
            import karaoke
            ff = karaoke.find_ffmpeg()
            if not ff:
                raise RuntimeError('未找到 ffmpeg')
            import subprocess
            cmd = [ff, '-y', '-i', vpath, '-i', apath, '-c', 'copy', '-movflags', '+faststart', out_mp4]
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               timeout=300, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
            if p.returncode == 0 and os.path.isfile(out_mp4) and os.path.getsize(out_mp4) > 10240:
                muxed = True
            else:
                note = 'ffmpeg 合成音轨失败，已保留纯画面文件'
        except Exception as e:
            note = '音轨获取/合成失败（%s），已保留纯画面文件' % str(e)[:60]

        if muxed:
            os.remove(vpath)
            if os.path.exists(apath):
                os.remove(apath)
            _record_file(job, out_mp4)
            q_label = str(vinfo.get('quality') or (str(qn) if qn else '最高'))
            return True, '已保存有声 MV（清晰度 %s，%.2f MB）' % (q_label, os.path.getsize(out_mp4) / 1048576.0)
        else:
            dst_nv = os.path.join(DOWNLOADS, base + '_MV_仅画面.mp4')
            os.replace(vpath, dst_nv)
            _record_file(job, dst_nv)
            return True, (note or '已保存纯画面 MV') + '（%.2f MB）' % (os.path.getsize(dst_nv) / 1048576.0)
    finally:
        try:
            for fn in os.listdir(tmp_dir):
                try:
                    os.remove(os.path.join(tmp_dir, fn))
                except Exception:
                    pass
            os.rmdir(tmp_dir)
        except Exception:
            pass


def _fetch_one_lyric(item, pid):
    import lyrics as lyrmod
    name = lyrmod.PROVIDER_MAP.get(pid, (pid,))[0]
    try:
        res = lyrmod.get_lyrics(item, src=pid)
        return pid, name, res if isinstance(res, dict) else {'ok': False, 'error': '返回异常'}
    except Exception as e:
        return pid, name, {'ok': False, 'error': str(e)[:80]}


def _dl_lyrics(job, base):
    pids = [p for p in (job['opts'].get('lyrics') or []) if p in _LYRIC_PIDS]
    fmts = [f for f in (job['opts'].get('lyric_formats') or []) if f in ('lrc', 'srt', 'txt')]
    if not pids or not fmts:
        return False, '未勾选歌词来源或格式'
    import lyrics as lyrmod
    results = {}
    with ThreadPoolExecutor(max_workers=3) as ex:
        futs = {ex.submit(_fetch_one_lyric, job['item'], p): p for p in pids}
        try:
            for fut in as_completed(futs, timeout=100):
                try:
                    pid, _, res = fut.result()
                    results[pid] = res
                except Exception:
                    pass
        except Exception:
            pass
    saved = []
    failed = []
    title = str(job['item'].get('title') or '')
    artist = str(job['item'].get('artist') or job['item'].get('upname') or '')
    for pid in pids:
        name = lyrmod.PROVIDER_MAP.get(pid, (pid,))[0]
        res = results.get(pid)
        if not res or not res.get('ok') or not res.get('lines'):
            failed.append('%s: %s' % (name, (res or {}).get('error') or '未找到/超时'))
            continue
        lines = res['lines']
        ht = bool(res.get('has_time', True))
        wrote_any = False
        for fmt in fmts:
            try:
                if fmt == 'srt' and not ht:
                    continue
                fn = '%s_歌词_%s.%s' % (base, name, fmt)
                path = os.path.join(DOWNLOADS, fn)
                text = fmt_lrc(lines, ht, title, artist) if fmt == 'lrc' else (
                    fmt_srt(lines) if fmt == 'srt' else fmt_txt(lines))
                _write_text_file(job, path, text, 'utf-8-sig' if fmt == 'txt' else 'utf-8')
                saved.append('%s.%s' % (name, fmt))
                wrote_any = True
            except Exception as e:
                failed.append('%s.%s 写入失败:%s' % (name, fmt, str(e)[:30]))
        if not wrote_any:
            failed.append('%s: 无时间轴可写所选格式' % name)
    if saved:
        msg = '已保存 %d 个歌词文件' % len(saved)
        if failed:
            msg += '；未成功：' + '、'.join(failed[:3])
        return True, msg
    return False, '歌词均未获取到：' + '、'.join(failed[:3])


def _dl_danmaku(job, base):
    import danmaku as dmmod
    res = dmmod.list_danmaku(job['item'])
    lst = (res or {}).get('danmaku') or []
    if not res or not res.get('ok'):
        return False, '弹幕拉取失败：' + str((res or {}).get('error') or '未知错误')
    if not lst:
        return False, '该视频暂无弹幕'
    kinds = job['opts'].get('dm_formats') or ['xml']
    if isinstance(kinds, bool):
        kinds = ['xml', 'json'] if kinds else []
    made = []
    cid = str(res.get('cid') or '')
    if 'xml' in kinds:
        _write_bytes(job, os.path.join(DOWNLOADS, base + '_弹幕.xml'), fmt_dm_xml(lst, cid))
        made.append('xml')
    if 'json' in kinds:
        payload = {'bvid': job['bvid'], 'cid': cid, 'title': job['title'],
                   'count': len(lst), 'danmaku': lst}
        _write_text_file(job, os.path.join(DOWNLOADS, base + '_弹幕.json'),
                         json.dumps(payload, ensure_ascii=False, indent=1), 'utf-8')
        made.append('json')
    if not made:
        return False, '未勾选弹幕格式'
    return True, '已保存 %d 条弹幕（%s）' % (len(lst), '/'.join(made))


def _write_bytes(job, path, data):
    tmp = path + '.part'
    with open(tmp, 'wb') as f:
        f.write(data)
    os.replace(tmp, path)
    _record_file(job, path)


def _dl_comments(job, base):
    import comments as cmmod
    sort = 'new' if job['opts'].get('comment_sort') == 'new' else 'hot'
    try:
        pages = max(1, min(10, int(job['opts'].get('comment_pages') or 2)))
    except Exception:
        pages = 2
    replies = []
    last_res = None
    for pn in range(1, pages + 1):
        with _LOCK:
            for s in job['steps']:
                if s['name'].startswith('评论'):
                    s['msg'] = '正在抓取评论第 %d/%d 页（已 %d 条）…' % (pn, pages, len(replies))
        try:
            r = cmmod.list_comments(job['item'], sort=sort, pn=pn)
        except Exception as e:
            r = {'ok': False, 'error': str(e)[:60]}
        last_res = r
        if not r or not r.get('ok'):
            if pn == 1:
                return False, '评论拉取失败：' + str((r or {}).get('error') or '需登录或网络异常')
            break
        got = r.get('replies') or []
        replies.extend(got)
        if r.get('is_end') or not got:
            break
        time.sleep(0.35)
    if not replies:
        return False, '评论区没有可保存的评论'
    kinds = job['opts'].get('comment_formats') or ['csv']
    made = []
    if 'csv' in kinds:
        path = os.path.join(DOWNLOADS, base + '_评论.csv')
        _write_bytes(job, path, fmt_comments_csv(replies).encode('utf-8-sig'))
        made.append('csv')
    if 'json' in kinds:
        payload = {'bvid': job['bvid'], 'title': job['title'], 'sort': sort,
                   'count': len(replies), 'replies': replies}
        _write_text_file(job, os.path.join(DOWNLOADS, base + '_评论.json'),
                         json.dumps(payload, ensure_ascii=False, indent=1), 'utf-8')
        made.append('json')
    if 'txt' in kinds:
        _write_text_file(job, os.path.join(DOWNLOADS, base + '_评论.txt'), fmt_comments_txt(replies), 'utf-8-sig')
        made.append('txt')
    if not made:
        return False, '未勾选评论格式'
    flat_cnt = sum(1 for _ in _iter_comment_flat(replies))
    return True, '已保存 %d 条评论（含楼中楼共 %d 条，%s）' % (len(replies), flat_cnt, '/'.join(made))


def _dl_zip(job, base):
    if not job['_paths']:
        return False, '没有可打包的文件'
    zpath = os.path.join(DOWNLOADS, base + '_合集.zip')
    with zipfile.ZipFile(zpath, 'w', zipfile.ZIP_DEFLATED) as zf:
        for p in job['_paths']:
            if os.path.isfile(p):
                zf.write(p, arcname=os.path.basename(p))
    zinfo = {'name': os.path.basename(zpath), 'size_mb': round(os.path.getsize(zpath) / 1048576.0, 2),
             'size': os.path.getsize(zpath), 'url': '/downloads/' + urllib.parse.quote(os.path.basename(zpath))}
    job['zip_url'] = zinfo['url']
    job['files'].append(zinfo)
    return True, '已打包 %d 个文件（%.2f MB）' % (len(job['_paths']), zinfo['size_mb'])


def _run_job(job_id):
    job = PACK_JOBS[job_id]
    base = _base_name(job['item'])
    os.makedirs(DOWNLOADS, exist_ok=True)
    jobspec = [
        ('audio', '音频', _dl_audio),
        ('video', 'MV 视频', _dl_video),
        ('lyrics', '歌词字幕（多源）', _dl_lyrics),
        ('danmaku', '弹幕', _dl_danmaku),
        ('comments', '评论', _dl_comments),
        ('zip', '打包 ZIP', _dl_zip),
    ]
    for kind, label, fn in jobspec:
        with _LOCK:
            idx = next((i for i, s in enumerate(job['steps']) if s['kind'] == kind), None)
            if idx is None:
                continue
        try:
            _step_start(job, idx, '准备中…')
            ok, msg = fn(job, base)
            _step_end(job, idx, bool(ok), msg)
        except Exception as e:
            _step_end(job, idx, False, '出错：' + str(e)[:120])
        finally:
            with _LOCK:
                _recalc_percent(job, 0)
    _finish_job(job)


def start_pack(item, opts):
    if not item or not (item.get('bvid') or item.get('key')):
        return {'ok': False, 'error': '请先选中/播放一首歌再下载'}
    opts = dict(opts or {})
    steps = []
    if opts.get('audio'):
        steps.append({'kind': 'audio', 'name': '音频', 'status': 'pending', 'msg': '等待下载'})
    if opts.get('video'):
        steps.append({'kind': 'video', 'name': 'MV 视频（自动合成音轨）', 'status': 'pending', 'msg': '等待下载'})
    if opts.get('lyrics'):
        steps.append({'kind': 'lyrics', 'name': '歌词字幕（多源）', 'status': 'pending', 'msg': '等待下载'})
    if opts.get('danmaku'):
        steps.append({'kind': 'danmaku', 'name': '弹幕', 'status': 'pending', 'msg': '等待下载'})
    if opts.get('comments'):
        steps.append({'kind': 'comments', 'name': '评论', 'status': 'pending', 'msg': '等待下载'})
    if opts.get('zip'):
        steps.append({'kind': 'zip', 'name': '打包 ZIP', 'status': 'pending', 'msg': '等待前面任务完成'})
    if not steps:
        return {'ok': False, 'error': '请至少勾选一个要下载的内容'}

    job_id = uuid.uuid4().hex[:12]
    job = {
        'job_id': job_id,
        'item': dict(item),
        'title': str(item.get('title') or ''),
        'bvid': str(item.get('bvid') or ''),
        'opts': opts,
        'status': 'running',
        'percent': 0,
        'steps': steps,
        'files': [],
        'zip_url': '',
        'error': '',
        'created_at': time.time(),
        'updated_at': time.time(),
        '_paths': [],
    }
    with _LOCK:
        if len(PACK_JOBS) >= 30:
            for k in sorted(PACK_JOBS.keys(), key=lambda x: PACK_JOBS[x]['updated_at'])[:10]:
                PACK_JOBS.pop(k, None)
        PACK_JOBS[job_id] = job
    t = threading.Thread(target=_run_job, args=(job_id,), name='dlpack-' + job_id, daemon=True)
    t.start()
    return {'ok': True, 'job_id': job_id}
