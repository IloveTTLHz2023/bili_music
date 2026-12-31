# -*- coding: utf-8 -*-
"""每视频歌词/识别档案缓存（wave9-D）。

目标：重开销操作（字幕生成/打轴、歌词显示判断、内嵌歌词/硬字幕/截屏画面检测、消音、听歌识曲）
每个视频每个操作只自动跑一次；每次判断结果落到本地档案，播放/再次触发时先命中档案直接复用（零开销）。
人工点击（manual=True）不受限制，可覆盖档案；用户「固化字幕」写入 confirmed_by_user，自动任务不得覆盖。

存档位置：monitor_logs/lyric_archive/<safe_key>.json（每视频一个 json，原子写）
并同步在 monitor_logs/artifacts_index.json 记录一条 type='lyric_archive' 的索引。
每条 entry 字段：key / video_fp / title / duration / op / op_label / result / source / ts / manual /
manual_confirmed / confirmed_by_user / note。
"""
import hashlib
import json
import os
import re
import threading
import time

_LOCK = threading.RLock()
_MEM = {}          # path -> (mtime, data)
_MEM_LIMIT = 128

# 判断/操作类型
OP_LYRIC_GEN = 'lyric_generate'          # 智能字幕生成（原词对轴/听写/拼接）
OP_LYRIC_ALIGN = 'lyric_align'           # 自动打轴/逐句打轴/按词重打轴
OP_LYRIC_DISPLAY = 'lyric_display'       # 播放时歌词显示判断（缓存是否可信/是否需后台重配）
OP_LYRIC_CONFIRM = 'lyric_confirm'       # 用户手动固化当前字幕
OP_HARDSUB = 'hardsub_region'            # 内嵌硬字幕区域检测
OP_EMBEDDED = 'embedded_visual'          # 内嵌歌词/唱片/封面等音乐画面元素检测
OP_FRAME = 'screen_frame_detect'         # 截屏帧画面检测（字幕区域+内嵌元素）
OP_VOCAL_STRIP = 'vocal_strip'           # 消音/人声分离（本地消音/AI 分离）
OP_SONGID = 'songid'                     # 听歌识曲

OP_LABELS = {
    OP_LYRIC_GEN: '智能字幕生成',
    OP_LYRIC_ALIGN: '歌词打轴',
    OP_LYRIC_DISPLAY: '歌词显示判断',
    OP_LYRIC_CONFIRM: '用户固化字幕',
    OP_HARDSUB: '内嵌硬字幕检测',
    OP_EMBEDDED: '内嵌歌词/音乐画面检测',
    OP_FRAME: '截屏画面检测',
    OP_VOCAL_STRIP: '消音/人声分离',
    OP_SONGID: '听歌识曲',
}

# 这些字段体积小、对复用判断/界面展示有价值，其它大字段（lines/phonetics/trans 等）不落档案
_KEEP_RESULT_KEYS = (
    'ok', 'cached', 'source', 'source_name', 'match', 'match_note', 'align_note', 'smart_note',
    'lines_count', 'first_time', 'last_time', 'lyric_span', 'duration', 'time_ok', 'has_time',
    'smart_verified', 'verified', 'verified_audio', 'manual_aligned', 'linewise_aligned',
    'confirmed_by_user', 'manual_confirmed', 'live_detected', 'live_reanchored', 'degraded',
    'retime_unanchored', 'timeline_suspect', 'content_suspect', 'coverage_guard_blocked',
    'asr_match', 'video_type', 'video_type_label', 'smart_scale', 'smart_shift', 'error',
    'decision', 'next_action', 'region', 'placement', 'embedded', 'matched', 'title', 'artist',
    'origin_text', 'file_path', 'size', 'took', 'elapsed_sec', 'cache_health_note',
    'engine', 'lyric_applied', 'mtime', 'samples', 'light_lines',
    # W15-A：纯音乐提示 / 识曲信息 / 鬼畜(不可靠标注) / 对齐覆盖修复追溯
    'instrumental', 'is_instrumental', 'notice', 'display_title', 'song_info',
    'meme', 'meme_kind', 'unreliable', 'meme_note', 'coverage_restored',
    'instrumental_conflict', 'archive_hit', 'instrumental_evidence', 'pure_music', 'repair_case',
    # W16-L：ASR 语种误听写按人声跨度线性拟合 / 时间元数据自愈追溯
    'cover_linear_fit', 'asr_lang_mismatch', 'time_meta_repaired', 'unreliable',
)


def _here():
    try:
        import paths as _p
        return _p.project_root()
    except Exception:
        return os.path.dirname(os.path.abspath(__file__))


def archive_dir():
    try:
        import moni_log
        base = moni_log.monitor_dir()
    except Exception:
        base = os.path.join(_here(), 'monitor_logs')
    d = os.path.join(base, 'lyric_archive')
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


def _safe_key(key):
    s = str(key or '').strip() or '_'
    return re.sub(r'[^0-9A-Za-z_\-.#]', '_', s)[:120]


def _path(key):
    return os.path.join(archive_dir(), _safe_key(key) + '.json')


def _norm_text(s):
    return re.sub(r'\s+', ' ', str(s or '').strip())[:200]


def video_fingerprint(item=None, key='', title='', duration=0.0):
    """视频指纹：key + 规范化标题 + 整数时长（同视频稳定，换P/换视频/改标题则失效）。"""
    it = item if isinstance(item, dict) else {}
    k = str(key or it.get('key') or it.get('bvid') or '').strip()
    t = _norm_text(title or it.get('title') or it.get('search_title') or '')
    try:
        d = float(duration or it.get('page_duration') or it.get('duration') or 0)
    except Exception:
        d = 0.0
    raw = '%s|%s|%d' % (k, t, int(round(d)))
    return hashlib.sha1(raw.encode('utf-8', 'replace')).hexdigest()[:16]


def _read(key):
    p = _path(key)
    if not p:
        return None
    try:
        mt = os.path.getmtime(p)
    except Exception:
        return None
    with _LOCK:
        hit = _MEM.get(p)
        if hit and abs(hit[0] - mt) < 1e-6:
            return json.loads(json.dumps(hit[1], ensure_ascii=False))
    try:
        with open(p, 'r', encoding='utf-8') as f:
            d = json.load(f)
        if not isinstance(d, dict):
            return None
    except Exception:
        return None
    with _LOCK:
        if len(_MEM) >= _MEM_LIMIT:
            try:
                _MEM.pop(next(iter(_MEM)))
            except Exception:
                pass
        _MEM[p] = (mt, d)
    return json.loads(json.dumps(d, ensure_ascii=False))


def _write(key, data):
    p = _path(key)
    d = dict(data or {})
    d['version'] = 1
    d['key'] = str(key or d.get('key') or '')
    d['updated_ts'] = time.time()
    try:
        os.makedirs(os.path.dirname(p), exist_ok=True)
        tmp = '%s.tmp.%d.%d' % (p, os.getpid(), threading.get_ident())
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(d, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
        os.replace(tmp, p)
    except Exception:
        return None
    try:
        with _LOCK:
            _MEM[p] = (os.path.getmtime(p), json.loads(json.dumps(d, ensure_ascii=False)))
    except Exception:
        pass
    try:
        import moni_log
        moni_log.record_artifact(
            'lyric_archive', d['key'], str(d.get('video', {}).get('title') or d['key']),
            [p], lines_count=int(d.get('last_lines_count') or 0),
            extra={'source': 'lyric_archive', 'label': '歌词/识别档案',
                   'ops': sorted(list((d.get('entries') or {}).keys()))[:24],
                   'confirmed_by_user': bool(d.get('confirmed_by_user'))})
    except Exception:
        pass
    return d


def _compact_result(result):
    if not isinstance(result, dict):
        return {'ok': bool(result)}
    out = {}
    for k in _KEEP_RESULT_KEYS:
        if k in result:
            v = result.get(k)
            if isinstance(v, (str, int, float, bool)) or v is None:
                out[k] = v if not isinstance(v, str) else v[:600]
            elif isinstance(v, (list, tuple)) and k in ('region', 'placement', 'embedded', 'light_lines'):
                out[k] = list(v)[:300]
            elif isinstance(v, dict) and k in ('region', 'placement', 'embedded', 'song_info'):
                try:
                    out[k] = json.loads(json.dumps(v, ensure_ascii=False))
                except Exception:
                    pass
    if 'lines_count' not in out and isinstance(result.get('lines'), list):
        out['lines_count'] = len(result.get('lines') or [])
    if 'ok' not in out:
        out['ok'] = bool(result.get('lines') or result.get('matched') or result.get('region'))
    if 'cache_ts' not in out and result.get('ts') is not None:
        try:
            out['cache_ts'] = float(result.get('ts'))
        except Exception:
            pass
    return out


def _video_meta(item=None, key='', title='', duration=0.0):
    it = item if isinstance(item, dict) else {}
    k = str(key or it.get('key') or it.get('bvid') or '').strip()
    t = _norm_text(title or it.get('title') or it.get('search_title') or '')
    try:
        d = float(duration or it.get('page_duration') or it.get('duration') or 0)
    except Exception:
        d = 0.0
    return {'key': k, 'title': t, 'duration': round(d, 2),
            'fingerprint': video_fingerprint(it, k, t, d)}


def get_entry(key, op, item=None, title='', duration=0.0):
    """读取某视频某操作的档案项；传 item 时会校验视频指纹（不一致视为无档案）。"""
    k = str(key or (item or {}).get('key') or (item or {}).get('bvid') or '').strip()
    if not k or not op:
        return None
    d = _read(k)
    if not d:
        return None
    ent = (d.get('entries') or {}).get(str(op))
    if not isinstance(ent, dict):
        return None
    if item is not None or title or duration:
        fp = video_fingerprint(item, k, title, duration)
        if ent.get('video_fp') and fp and ent.get('video_fp') != fp:
            return None
    return ent


def has_done(key, op, item=None, title='', duration=0.0):
    return get_entry(key, op, item=item, title=title, duration=duration) is not None


def should_skip_auto(key, op, item=None, title='', duration=0.0):
    """自动任务是否应跳过：同一视频同一操作已有档案记录（成功或已判定的失败）即跳过。

    W15-A：去重判定以「同一 key（含 #pN 分P）+ 同一 op」为准，**不再用标题/时长指纹二次否决**。
    旧实现传 item 时若标题是临时占位（如仅 BV 号）、分P标题变化或时长取整不同，指纹不一致会被误判为
    「无档案」，导致同一视频自动字幕生成/听歌识曲/内嵌检测反复重跑（如 BV11Ch8zWE4Y 18 次、BV1dj411K7vb 24 次）。
    标题/时长指纹仍保留在档案中用于展示与追溯；人工点击(manual/force)不受此限制。
    """
    k = str(key or (item or {}).get('key') or (item or {}).get('bvid') or '').strip()
    if not k or not op:
        return False
    d = _read(k)
    if not d:
        return False
    ent = (d.get('entries') or {}).get(str(op))
    if not (isinstance(ent, dict) and ent.get('ts')):
        return False
    # 2026-12-27 自适应歌词工作流：仅「成功结果 / 终态无词结论 / 人工确认」永久跳过自动任务；
    # 自动失败记录改为指数退避后可重试（解除旧失败墓碑把后来更准的新策略永久挡在门外的锁死）。
    res = ent.get('result') if isinstance(ent.get('result'), dict) else {}
    src = str(res.get('source') or '')
    if ent.get('manual') or ent.get('manual_confirmed') or ent.get('confirmed_by_user') \
            or res.get('confirmed_by_user') or res.get('manual_aligned'):
        return True
    if res.get('ok') or src in ('lyrics_unreliable', 'meme_unreliable') or res.get('unreliable') \
            or res.get('instrumental') or res.get('pure_music'):
        return True
    try:
        age = max(0.0, time.time() - float(ent.get('ts') or 0))
    except Exception:
        age = 999999.0
    if 'auto_fail_count' not in ent:
        # 历史遗留无重试计数的旧失败档案：超过 3 分钟允许自动重试一次（后续由 record_result 计数）
        return age < 180.0
    try:
        fc = int(ent.get('auto_fail_count') or 0)
    except Exception:
        fc = 0
    if fc >= 10:
        return True
    backoff = min(3600.0, 120.0 * (2 ** min(max(0, fc), 5)))
    return age < backoff


def record_result(key, op, result, item=None, source='auto', manual=False, note='', confirmed=False):
    """记录一次操作的判断结果到档案；返回 entry（失败返回 None）。"""
    k = str(key or (item or {}).get('key') or (item or {}).get('bvid') or '').strip()
    if not k or not op:
        return None
    try:
        import lyric_task_manager as _ltm
        _blk_arc, _why_arc = _ltm.should_block_write(k, result if isinstance(result, dict) else None)
        if _blk_arc:
            _ltm.note_blocked_write(_why_arc, where='archive')
            return None
    except Exception:
        pass
    res = result if isinstance(result, dict) else {'ok': bool(result)}
    # 排队/让位/取消等中间态不算完成结果，不落档案（防止取消任务占位导致后续 should_skip_auto 误判不再重试）
    if res.get('preempted') or res.get('running') or res.get('queued') or res.get('cancelled'):
        return None
    if res.get('skipped') is True and str(res.get('reason') or '') in ('gate', 'mode'):
        return None
    title = str((item or {}).get('title') or res.get('title') or res.get('match') or '').strip()
    meta = _video_meta(item, k, title)
    compact = _compact_result(res)
    now = time.time()
    ent = {
        'key': k,
        'op': str(op),
        'op_label': OP_LABELS.get(str(op), str(op)),
        'video_fp': meta['fingerprint'],
        'title': meta['title'],
        'duration': meta['duration'],
        'result': compact,
        'source': str(source or ('manual' if manual else 'auto')),
        'ts': now,
        'manual': bool(manual),
        'manual_confirmed': bool(confirmed or compact.get('manual_confirmed') or compact.get('confirmed_by_user')),
        'confirmed_by_user': bool(confirmed or compact.get('confirmed_by_user')),
        'note': str(note or '')[:300],
    }
    with _LOCK:
        d = _read(k) or {'version': 1, 'key': k, 'entries': {}}
        d.setdefault('entries', {})
        # 结果完全一致时不重复写盘（播放轮询/重复命中零开销）
        old = d['entries'].get(str(op))
        _src_c = str(compact.get('source') or '')
        _ok_c = bool(compact.get('ok')) or _src_c in ('lyrics_unreliable', 'meme_unreliable')
        if _ok_c or manual or ent.get('confirmed_by_user'):
            ent['auto_fail_count'] = 0
        else:
            _prev_fc = 0
            if isinstance(old, dict):
                try:
                    _prev_fc = int(old.get('auto_fail_count') or 0)
                except Exception:
                    _prev_fc = 0
            ent['auto_fail_count'] = min(50, _prev_fc + 1)
        # 结果完全一致的重复失败仍走下方去重早退（不刷新 ts），因此退避窗口会自然到期并重试
        if (isinstance(old, dict) and old.get('video_fp') == meta['fingerprint']
                and bool(old.get('manual')) == bool(manual) and old.get('source') == ent['source']
                and bool(old.get('confirmed_by_user')) == bool(ent.get('confirmed_by_user'))
                and (old.get('result') or {}) == compact):
            return old
        d['video'] = {'title': meta['title'], 'duration': meta['duration'], 'fingerprint': meta['fingerprint']}
        d['entries'][str(op)] = ent
        if ent.get('confirmed_by_user'):
            d['confirmed_by_user'] = True
            d['confirmed_ts'] = now
        try:
            d['last_lines_count'] = int(compact.get('lines_count') or d.get('last_lines_count') or 0)
        except Exception:
            pass
        _write(k, d)
    return ent


def mark_confirmed(key, payload, item=None, lines_count=0):
    """把用户固化的结果写入档案：新建 lyric_confirm 项，并把已有相关字幕操作标为人工确认。"""
    k = str(key or (item or {}).get('key') or (item or {}).get('bvid') or '').strip()
    if not k:
        return None
    pl = payload if isinstance(payload, dict) else {}
    title = str((item or {}).get('title') or pl.get('match') or '').strip()
    meta = _video_meta(item, k, title)
    now = time.time()
    base = {
        'ok': True, 'confirmed_by_user': True, 'manual_confirmed': True, 'manual_aligned': True,
        'source': str(pl.get('source') or 'manual'),
        'match': str(pl.get('match') or ''),
        'lines_count': int(lines_count or 0),
        'time_ok': True, 'cache_ts': pl.get('ts'),
        'decision': 'user_confirmed',
    }
    ent = {
        'key': k, 'op': OP_LYRIC_CONFIRM, 'op_label': OP_LABELS[OP_LYRIC_CONFIRM],
        'video_fp': meta['fingerprint'], 'title': meta['title'], 'duration': meta['duration'],
        'result': base, 'source': 'manual', 'ts': now, 'manual': True,
        'manual_confirmed': True, 'confirmed_by_user': True,
        'note': '用户固化当前显示字幕为唯一权威值',
    }
    with _LOCK:
        d = _read(k) or {'version': 1, 'key': k, 'entries': {}}
        d.setdefault('entries', {})
        d['video'] = {'title': meta['title'], 'duration': meta['duration'], 'fingerprint': meta['fingerprint']}
        d['entries'][OP_LYRIC_CONFIRM] = ent
        for op in (OP_LYRIC_GEN, OP_LYRIC_ALIGN, OP_LYRIC_DISPLAY):
            old = d['entries'].get(op)
            if isinstance(old, dict):
                old['manual_confirmed'] = True
                old['confirmed_by_user'] = True
                old['ts'] = now
                old['note'] = '用户已固化字幕，自动任务不得覆盖'
                try:
                    old.setdefault('result', {})['confirmed_by_user'] = True
                    old['result']['manual_aligned'] = True
                    old['result']['time_ok'] = True
                    old['result'].pop('timeline_suspect', None)
                    old['result'].pop('content_suspect', None)
                    old['result']['cache_ts'] = pl.get('ts')
                except Exception:
                    pass
            else:
                d['entries'][op] = {
                    'key': k, 'op': op, 'op_label': OP_LABELS.get(op, op),
                    'video_fp': meta['fingerprint'], 'title': meta['title'], 'duration': meta['duration'],
                    'result': dict(base), 'source': 'manual', 'ts': now, 'manual': True,
                    'manual_confirmed': True, 'confirmed_by_user': True,
                    'note': '用户已固化字幕',
                }
        d['confirmed_by_user'] = True
        d['confirmed_ts'] = now
        d['last_lines_count'] = int(lines_count or d.get('last_lines_count') or 0)
        _write(k, d)
    try:
        import moni_log
        moni_log.record_artifact('lyric', k, str(pl.get('match') or title or k), [],
                                 lines_count=int(lines_count or 0),
                                 extra={'source': pl.get('source') or 'manual', 'label': '用户固化字幕',
                                        'match': pl.get('match') or '',
                                        'confirmed_by_user': True, 'manual_aligned': True})
    except Exception:
        pass
    return ent


def unmark_confirmed(key, item=None):
    """撤销用户固化（W15-A）：清除 lyric_confirm 档案及自动操作项上的固化标记，允许重新自动/手动打轴。"""
    k = str(key or (item or {}).get('key') or (item or {}).get('bvid') or '').strip()
    if not k:
        return False
    with _LOCK:
        d = _read(k)
        if not d:
            return False
        entries = d.get('entries') or {}
        entries.pop(OP_LYRIC_CONFIRM, None)
        for op in (OP_LYRIC_GEN, OP_LYRIC_ALIGN, OP_LYRIC_DISPLAY):
            old = entries.get(op)
            if isinstance(old, dict):
                old['manual_confirmed'] = False
                old['confirmed_by_user'] = False
                try:
                    old.setdefault('result', {}).pop('confirmed_by_user', None)
                    old['result'].pop('manual_confirmed', None)
                    old['result'].pop('decision', None)
                except Exception:
                    pass
                old['note'] = '用户已撤销固化（W15-A），可重新自动/手动打轴'
        d.pop('confirmed_by_user', None)
        d.pop('confirmed_ts', None)
        d['await_auto_retry'] = True
        _write(k, d)
    return True


def invalidate(key, op=None):
    """清除某视频档案（op 为空清全部；否则只清该操作）。用于用户手动换源/重打轴后允许重新记录。"""
    k = str(key or '').strip()
    if not k:
        return False
    with _LOCK:
        d = _read(k)
        if not d:
            return False
        if not op:
            d['entries'] = {}
            d.pop('confirmed_by_user', None)
            d.pop('confirmed_ts', None)
        else:
            (d.get('entries') or {}).pop(str(op), None)
        _write(k, d)
        return True


def summary(key):
    """返回某视频档案摘要（供诊断/接口使用）。"""
    d = _read(str(key or '').strip())
    if not d:
        return {'ok': False, 'key': key, 'entries': {}}
    return {'ok': True, 'key': d.get('key'), 'video': d.get('video') or {},
            'confirmed_by_user': bool(d.get('confirmed_by_user')),
            'entries': d.get('entries') or {}, 'updated_ts': d.get('updated_ts')}
