#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""串烧 / 长合集视频歌词拼接：
按「目录时间戳 / 有序歌单 + 音频起音包络定位」把每一首原曲 LRC 抽取对齐后拼成完整时间轴，
直接写入普通歌词缓存，前端可像普通单曲一样滚动跟唱。
"""
import os
import re
import html
import sys
import json
import math
import time
import bisect
import difflib
import random
import array
import queue
import threading
import subprocess

import app
import lyrics as lyrmod

_LOCK = threading.RLock()
_JOBS = {}   # key -> job dict

_TS_RE = re.compile(r'(?<!\d)(\d{1,3}):(\d{2})(?::(\d{2}))?(?!\d)')
_NOISE_ITEM_RE = re.compile(
    r'(https?://|www\.|bilibili\.com|BV[0-9A-Za-z]{10}|关注|三连|点赞|投币|收藏|弹幕|up主|UP主|主播|封面|标题|歌单|合集|串烧)', re.I)


def _sec_from_parts(a, b, c=None):
    try:
        if c is not None:
            return int(a) * 3600 + int(b) * 60 + int(c)
        return int(a) * 60 + int(b)
    except Exception:
        return -1


def _fmt_sec(s):
    s = max(0, int(s))
    return '%02d:%02d' % (s // 60, s % 60)


def _clean_song_name(s):
    # W24：B站评论 message 常带 HTML 实体（如 Can&#39;t），先解码再清洗，避免歌名含 &#39; 搜不到 LRC
    s = html.unescape(str(s or '')).strip()
    s = re.sub(r'^[\s\-–—|：:、·.]+', '', s)
    s = re.sub(r'^\d{1,3}\s*[.、)）]\s*', '', s)
    s = re.sub(r'https?://\S+', '', s)
    # W18-L：评论时间轴常写「歌手 - 歌名」（如「00:00 The Score - Miracle」），不能只取横杠前的歌手段，
    # 否则 name_hint 变成纯歌手名（The Score），long_mix 首曲/各段搜不到原词。保留完整「歌手 - 歌名」，
    # 交由 _best_lyric_for_song 同时用两段与组合查询；仅清理多余空白与首尾残符。
    s = re.sub(r'\s*//\s*', ' - ', s)
    s = re.sub(r'\s+[-–—]\s+', ' - ', s)
    s = re.sub(r'[（(]\s*(?:cover|翻唱|原唱|live|Live|COVER)[^)）]*[)）]\s*$', '', s).strip()
    s = re.sub(r'\s+', ' ', s).strip()
    s = s.strip('《》「」『』【】[] \t\r\n-_|、，。')
    return s[:80].strip()


def _extract_timed(text, total_dur=0):
    out = []
    # W81：B站评论/简介时间轴常用全角冒号（如「0：01 天后」「1：05：52 红叶寺」），
    # 旧正则只认半角 ':'，导致时间轴被当歌单编号拼入歌名、整首 38 首串烧分段错位。统一转半角再解析。
    text = (text or '').replace('：', ':').replace('﹕', ':')
    for raw in text.splitlines():
        line = raw.strip()
        if not line or len(line) > 300:
            continue
        m = _TS_RE.search(line)
        if not m:
            continue
        g = m.groups()
        t = _sec_from_parts(g[0], g[1], g[2])
        if t < 0:
            continue
        if total_dur and t >= total_dur + 10:
            continue
        name = line[:m.start()] + (' ' if line[m.end():m.end() + 1].strip() else '') + line[m.end():]
        name = _clean_song_name(name)
        if not name or re.fullmatch(r'[\d\W_]+', name):
            # 歌名在 timestamp 前面
            alt = _clean_song_name(line[:m.start()])
            name = alt if alt else ''
        if name and len(_norm_simple(name)) >= 1:
            out.append((float(t), name))
    if len(out) < 2:
        return []
    # 保持顺序合理（乱序则按时间排序）
    non_dec = sum(1 for i in range(1, len(out)) if out[i][0] >= out[i - 1][0] - 1)
    if non_dec / max(1, len(out) - 1) < 0.75:
        out.sort(key=lambda x: x[0])
    # 去掉间隔 < 8 秒的误识别时间戳行
    clean = []
    for t, n in out:
        if clean and t - clean[-1][0] < 8.0:
            continue
        clean.append((t, n))
    return clean if len(clean) >= 2 else []


def _norm_simple(s):
    return re.sub(r'[\W_]+', '', (s or '').lower())


# W86：评论区/简介歌单里混入的机器人 @、元信息与口嗨行过滤（与 long_mix_lyric._JUNK_TRACK_META_RE 同口径）
_PLAYLIST_JUNK_RE = re.compile(
    r'@|总结一下|视频总结|全文总结|听歌识曲|提取图片|笑点解析|课代表|传送门|本家|请标注|壁纸文件|手机/PC|'
    r'迟到的(?:儿童节|祝福|打卡|问候|来|一句)|神了|封神|佩服|铁人大军|工具人|程序员|小助理|识片酱|沈阳美食家|StarZ|星崽|木几萌|'
    r'^\s*歌词\s*[:：]|^\s*作\s*者\s*[:：]|^\s*名称\s*[:：]|^\s*封面|^\s*素材|^\s*模板|'
    r'！{2,}|！\?|\?{2,}|歌单模板|素材来源|背景素材|https?://|www\.', re.I)


# W87：评论区/简介里把聊天口嗨、分区标题、等级测试标签当歌名的过滤（"纯路人刷到了""第一首听过""▶ TOP100-91"…）
_PLAYLIST_CHATTER_RE = re.compile(
    r'(?:听过|看过|刷到|笑死|前排|沙发|打卡|考古|泪目|爷青回|dna\s*动|一响).{0,4}$|'
    r'听过\s*$|^第[一二三四五六七八九十\d]+首|'
    r'^[▶◀▼▲►]|^\s*TOP\s*\d+|第\s*\d+\s*[-~—]\s*\d+\s*名|'
    r'等级测试|统计规则|规则\s*[:：]?$|最佳\s*\d+|^\s*\d+\s*[-~—]\s*\d+\s*$|'
    # W92：弹幕吐槽型伪歌名（评论区歌单把吐槽当歌名→选源必失败→段级塌方）
    r'没看懂|横线|歌好多|好像还听过|这是啥歌|什么情况', re.I)


# W106：串烧/合集简介与评论里的样板句/元信息不是歌名（W102 实测《古风DJ大串烧》被样板句切成 3 段）
_SAMPLE_BOILERPLATE_RE = re.compile(
    r'群星|如有侵权|侵删|立即删除|联系删除|告知.{0,4}删|删除\s*[】\]）)]|转载|搬运|原作者|原出处|'r'歌手\s*[:：]|作词\s*[:：]|作曲\s*[:：]|编曲\s*[:：]|制作人?\s*[:：]|混音\s*[:：]|母带\s*[:：]|'r'🎤|★|☆|^[\s\*＊#\-—_=~～【\[]+$|'r'(?:记得|请|欢迎|别忘了).{0,6}(?:关注|点赞|投币|收藏|三连)|一键三连|点赞|投币|收藏|关注|'r'歌曲版权|版权归|音乐版权|封面来源|素材来源|背景音乐|歌单整理|整理不易|'r'未经(?:授权|允许)|禁止转载|仅供(?:个人)?(?:学习|欣赏|试听)|此(?:视频|歌曲)仅供|'r'本(?:视频|歌曲).{0,8}(?:版权|归属|来源)|来源\s*[:：]|出品\s*[:：]|'r'^[\s\*＊].{0,12}删除\s*$|^\s*(?:PS|P\.S\.?|注|备注|声明|Tips?)\s*[:：]', re.I)


def _playlist_name_ok(p):
    s = str(p or '').strip()
    if not s or _PLAYLIST_JUNK_RE.search(s):
        return False
    if _SAMPLE_BOILERPLATE_RE.search(s):
        return False
    if _PLAYLIST_CHATTER_RE.search(s):
        return False
    if not (1 <= len(_norm_simple(s)) <= 22):
        return False
    return True


def _extract_playlist(text):
    """从「歌单：A、B、C」或换行/编号列表提取有序歌名"""
    if not text:
        return []
    txt = text.strip()
    m = re.search(r'(?:歌单|曲目|歌曲列表|tracklist)\s*[:：]\s*([\s\S]+)$', txt, re.I)
    blob = m.group(1) if m else txt
    lines = [ln.strip() for ln in blob.splitlines() if ln.strip()]
    names = []
    # 优先逐行提取编号/短行
    if len(lines) >= 4:
        for ln in lines:
            if _TS_RE.search(ln):
                continue
            ln2 = re.sub(r'^\s*\d{1,3}\s*[.、)）:：]\s*', '', ln).strip()
            ln2 = _clean_song_name(ln2)
            if ln2 and _playlist_name_ok(ln2) and not _NOISE_ITEM_RE.search(ln2):
                names.append(ln2)
    if len(names) < 3:
        parts = re.split(r'[、，,；;|/／｜\n]+|(?<=[\u4e00-\u9fffA-Za-z])\s{2,}(?=[\u4e00-\u9fffA-Za-z])', blob)
        cand = []
        dropped = 0
        for p in parts:
            cp = _clean_song_name(p)
            if not cp or _TS_RE.search(cp):
                continue
            if not (1 <= len(_norm_simple(cp)) <= 20):
                continue
            if _NOISE_ITEM_RE.search(cp) or re.fullmatch(r'[\d\s.]+', cp):
                continue
            if not _playlist_name_ok(cp):
                dropped += 1
                continue
            cand.append(cp)
        # 机器人 @ 名单/口嗨长句：被丢弃项过多时整段不当作歌单
        if dropped > len(cand):
            cand = []
        if len(cand) > len(names):
            names = cand
    out, seen = [], set()
    for n in names:
        k = n.lower()
        if k not in seen:
            seen.add(k)
            out.append(n)
    return out if len(out) >= 3 else []


def _view_desc(item):
    desc = item.get('desc') or ''
    if desc:
        return desc
    bvid = item.get('bvid') or ''
    if bvid:
        try:
            op, _ = app.build_opener(app.full_cookie())
            j = app.jget(op, 'https://api.bilibili.com/x/web-interface/view?bvid=%s' % bvid, timeout=12, retries=1)
            if j.get('code') == 0:
                return ((j.get('data') or {}).get('desc')) or ''
        except Exception:
            pass
    return ''


def _discover(item, manual_text=''):
    total_dur = float(item.get('page_duration') or item.get('duration') or 0)
    if (manual_text or '').strip():
        segs = _extract_timed(manual_text, total_dur)
        if segs:
            return segs, 'timed', '手动粘贴时间轴目录'
        names = _extract_playlist(manual_text)
        if names:
            return [(None, n) for n in names], 'ordered', '手动粘贴歌单顺序'
        return [], 'none', '未识别出时间戳（mm:ss 歌名）或有效歌单列表'

    # 1) 视频简介
    desc = _view_desc(item)
    segs = _extract_timed(desc, total_dur)
    if len(segs) >= 3:
        return segs, 'timed', '视频简介时间轴目录'

    # 2) 置顶与热评
    best_names, best_top_names = [], []
    try:
        import comments as cmod
        cj = cmod.list_comments(item, sort='hot', pn=1)
        top_replies = []
        for k in ('upper_top', 'top'):
            if isinstance((cj or {}).get(k), dict):
                top_replies.append(cj[k])
        all_replies = top_replies + list((cj or {}).get('replies') or [])
        for r in all_replies[:24]:
            msg = (r or {}).get('msg') or ''
            if not msg:
                continue
            tsegs = _extract_timed(msg, total_dur)
            if len(tsegs) >= 4:
                return tsegs, 'timed', ('置顶评论时间轴目录' if r in top_replies else '热评时间轴目录')
            nms = _extract_playlist(msg)
            if len(nms) >= 5:
                if r in top_replies and len(nms) > len(best_top_names):
                    best_top_names = nms
                elif len(nms) > len(best_names):
                    best_names = nms
    except Exception as e:
        app.log('compilation comment parse err:', repr(e)[:100])

    picked = best_top_names or best_names
    if picked:
        return [(None, n) for n in picked], 'ordered', '评论区有序歌单（无精确时间，按音频顺序定位）'
    names = _extract_playlist(desc)
    if names:
        return [(None, n) for n in names], 'ordered', '简介歌单顺序'
    return [], 'none', '未在简介/评论找到目录，可在下方粘贴「mm:ss 歌名」或歌单后生成'


def _segs_public(segs, mode):
    out = []
    for i, (t, n) in enumerate(segs):
        out.append({
            'idx': i + 1, 'name': n,
            'start': round(t, 2) if t is not None else None,
            'start_text': _fmt_sec(t) if t is not None else '按顺序',
        })
    return out


def preview(item, manual_text='', gmv=False):
    if gmv:
        return {
            'ok': True, 'mode': 'gmv', 'source_label': 'GMV混剪自动识曲拼接',
            'count': 0, 'segments': [],
            'duration': float(item.get('page_duration') or item.get('duration') or 0),
            'text': manual_text or '',
        }
    segs, mode, src_label = _discover(item, manual_text)
    return {
        'ok': True, 'mode': mode, 'source_label': src_label,
        'count': len(segs), 'segments': _segs_public(segs, mode),
        'duration': float(item.get('page_duration') or item.get('duration') or 0),
        'text': manual_text or '',
    }


def status(key, include_lyric=True):
    with _LOCK:
        j = _JOBS.get(key)
        if not j:
            return {'ok': True, 'state': 'idle', 'pct': 0}
        out = {k: v for k, v in j.items() if k != 'lyric'}
        if include_lyric and j.get('state') == 'done' and j.get('lyric'):
            out['lyric'] = j['lyric']
        return out


def start(item, manual_text='', force=False, playlist=None, gmv=False):
    key = item.get('key') or item.get('bvid') or ''
    if not key:
        return {'ok': False, 'error': '曲目 key 为空'}
    with _LOCK:
        cur = _JOBS.get(key)
        if cur and cur.get('state') == 'running':
            return status(key)
        if cur and cur.get('state') == 'done' and not force and cur.get('lyric'):
            return status(key)
        job = {
            'ok': True, 'state': 'running', 'pct': 2, 'done_seg': 0, 'total_seg': 0,
            'cur_name': ('准备识别整片人声…' if gmv else '正在解析目录…'),
            'source_label': '', 'mode': ('gmv' if gmv else ''),
            'started': time.time(), 'lyric': None, 'error': '',
        }
        _JOBS[key] = job
    text = manual_text or ''
    it2 = dict(item)
    if playlist:
        lines_p = []
        acc = 0.0
        clean_pages = []
        for p in playlist:
            nm = (p.get('part') or '').strip() if isinstance(p, dict) else ''
            if nm:
                lines_p.append('%s %s' % (_fmt_sec(acc), nm))
            dsec = float(p.get('duration') or 240) if isinstance(p, dict) else 240.0
            acc += dsec
            if isinstance(p, dict):
                clean_pages.append(p)
        text = '\n'.join(lines_p)
        it2['_comp_pages'] = clean_pages
        it2['duration'] = acc
        it2['page_duration'] = acc
    it2['_gmv_mode'] = bool(gmv)
    threading.Thread(target=_run_job, args=(key, it2, text, bool(force)), daemon=True).start()
    return status(key)


def _set_job(key, **kw):
    with _LOCK:
        j = _JOBS.get(key)
        if j is not None:
            j.update(kw)


def _slice_pack(pack, t0, t1):
    flux, avg_all, dt = pack
    n = len(flux)
    i0 = max(0, min(n, int(round(t0 / dt))))
    i1 = max(i0 + 1, min(n, int(round(t1 / dt))))
    sub = flux[i0:i1]
    avg = sum(sub) / max(1, len(sub)) or avg_all
    return (sub, avg, dt)


def _decode_flux_for(item, dur, key):
    try:
        import karaoke as km
        ff = km.find_ffmpeg()
    except Exception:
        ff = None
    if not ff:
        return []
    src_path = None
    try:
        import cache_media as cm
        src_path = cm.local_audio_path(key) if key else None
    except Exception:
        src_path = None
    headers = []
    if not src_path:
        try:
            pu = app.fetch_playurl(item, aq=30216)
            urls = (pu or {}).get('urls') or []
            src_path = urls[0] if urls else None
        except Exception as e:
            app.log('compilation playurl failed:', repr(e)[:100])
            return []
    if not src_path:
        return []
    if str(src_path).startswith('http'):
        headers = ['-headers', 'Referer: https://www.bilibili.com/\r\nUser-Agent: %s\r\n' % app.UA]
    limit = min(max(dur + 5, 60), 8 * 3600)
    cmd = [ff, '-nostdin', '-v', 'error'] + headers + [
        '-i', src_path, '-t', str(int(limit)), '-vn', '-ac', '1', '-ar', '8000', '-f', 's16le', 'pipe:1']
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=65536)
    except Exception as e:
        app.log('compilation ffmpeg spawn failed:', repr(e)[:100])
        return []

    q = queue.Queue(maxsize=32)
    stop_flag = threading.Event()

    def _reader():
        try:
            while not stop_flag.is_set():
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                q.put(chunk)
        except Exception:
            pass
        finally:
            q.put(None)

    threading.Thread(target=_reader, daemon=True).start()
    flux = []
    env_hist = []
    pending = b''
    deadline = time.time() + min(1800, max(120, dur * 0.8))
    try:
        while time.time() < deadline:
            try:
                chunk = q.get(timeout=20)
            except queue.Empty:
                break
            if chunk is None:
                break
            data = pending + chunk
            n = len(data) // 2 * 2
            if n <= 0:
                pending = data
                continue
            pending = data[n:]
            arr = array.array('h')
            arr.frombytes(data[:n])
            ns = len(arr)
            pos = 0
            while pos + 400 <= ns:
                seg = arr[pos:pos + 400:2]
                pos += 400
                s = 0
                for v in seg:
                    s += v * v
                e = (s / max(1, len(seg))) ** 0.5
                env_hist.append(e)
                if len(env_hist) > 4:
                    env_hist.pop(0)
                if len(env_hist) >= 4:
                    prev = max(env_hist[1], env_hist[2])
                    flux.append(max(0.0, e - prev))
            if dur and len(flux) * 0.05 >= dur + 20:
                break
    finally:
        stop_flag.set()
        try:
            if proc and proc.poll() is None:
                proc.kill()
        except Exception:
            pass
    return flux


def _stream_full_flux(item, total_dur, key):
    """流式解码整段音频计算 20Hz 起音包络；多P合集按各P cid 逐段解码后拼接"""
    pages = item.get('_comp_pages') or None
    if pages:
        all_flux = []
        bvid = item.get('bvid') or ''
        for pi, pg in enumerate(pages):
            _set_job(key, pct=round(6.0 + (pi / max(1, len(pages))) * 34.0, 1),
                     cur_name='正在分析分P音频包络 P%d/%d：%s' % (pi + 1, len(pages), pg.get('part') or ''))
            sub_item = dict(item, bvid=bvid, cid=pg.get('cid'), page=pg.get('page'),
                            key=('%s#p%d' % (bvid, pg.get('page'))) if bvid else key,
                            _comp_pages=None)
            f1 = _decode_flux_for(sub_item, float(pg.get('duration') or 0), sub_item['key'])
            all_flux.extend(f1)
        if len(all_flux) < 1200:
            return None
        return (all_flux, sum(all_flux) / max(1, len(all_flux)), 0.05)
    flux = _decode_flux_for(item, total_dur, key)
    if len(flux) < 1200:
        return None
    _set_job(key, pct=40.0, cur_name='音频包络分析完成（%s），开始逐首匹配歌词…' % _fmt_sec(len(flux) * 0.05))
    return (flux, sum(flux) / max(1, len(flux)), 0.05)


def _best_lyric_for_song(name, dur_hint):
    """为一首串烧子曲目找最匹配的 LRC（netease 优先，kugou 兜底），返回 (lines, match_title, pid)"""
    qs = lyrmod.extract_song_candidates(name)
    fallback_q = re.sub(r'\s+', ' ', re.sub(r'【[^】]*】|\[[^\]]*\]', '', name)).strip(' -_|')
    if fallback_q and fallback_q.lower() not in [x.lower() for x in qs]:
        qs.append(fallback_q)
    # W18-L：评论时间轴「歌手 - 歌名」两段都参与搜索（歌名段优先），避免只在歌手名里找歌
    _parts = [p.strip() for p in re.split(r'\s+[-–—]\s+|\s*//\s*', str(name or '')) if p.strip()]
    if len(_parts) >= 2:
        _extra = ['%s %s' % (_parts[-1], _parts[0]), _parts[-1], _parts[0]]
        for _q in reversed(_extra):
            if _q and len(_norm_simple(_q)) >= 1 and _q.lower() not in [x.lower() for x in qs]:
                qs.insert(0, _q)
        # 歌名段（通常在后）排到查询前列
        qs = [x for x in qs if x.lower() == _parts[-1].lower()] + [x for x in qs if x.lower() != _parts[-1].lower()]
    qs = [q for q in qs if len(_norm_simple(q)) >= 1][:6]
    if not qs:
        return None, '', ''
    fake_item = {'title': name, 'key': 'comp_' + _norm_simple(name)[:20], 'duration': dur_hint or 240, 'upper': ''}
    for pid in ('netease', 'kugou'):
        try:
            pool = lyrmod._cand_search_pool(pid, qs[:3])
        except Exception:
            pool = []
        if not pool:
            continue

        def _sc(sn):
            if pid == 'netease':
                nm = str(sn.get('name') or '')
            else:
                nm = str(sn.get('match_name') or sn.get('filename') or '')
                if ' - ' in nm:
                    nm = re.split(r'\s+-\s+', nm, maxsplit=1)[-1]
            ns = lyrmod._name_score(nm, qs, cand=qs[0])
            cd = lyrmod._cand_duration_sec(sn, pid)
            ds = lyrmod._dur_score(cd, dur_hint) if dur_hint else 0
            return ns + ds, ns

        scored = sorted([(_sc(sn), sn) for sn in pool[:40]], key=lambda x: x[0][0], reverse=True)
        checked = 0
        for (sc, ns), sn in scored:
            if ns < 24 or checked >= 4:
                break
            checked += 1
            try:
                lines = lyrmod._cand_fetch(pid, sn)
            except Exception:
                lines = None
            if lines and len(lines) >= 6:
                mt = lyrmod._cand_title(sn, pid)
                return lines, mt, pid
    return None, '', ''


def _place_segment(lines, seg_start, seg_dur, pack_slice):
    """把原曲 LRC 对齐到局部窗口 [0, seg_dur]，返回 (local_lines, mode_tag)"""
    if lines and pack_slice and seg_dur >= 35:
        clean, delta, rel = lyrmod._fit_segment_lines(lines, seg_dur, pack_slice)
        if clean:
            return clean, 'fit'
        best_s, best_sc, ref_sc = lyrmod._best_shift_for_flux(lines, pack_slice, seg_dur)
        cand = lyrmod._crop_shifted_lines(lines, best_s, seg_dur)
        if cand and len(cand) >= 4:
            ok_c, _ = lyrmod._validate_lines(cand, seg_dur, True)
            if ok_c and best_sc / max(1e-6, ref_sc) >= 1.05:
                return cand, 'shift'
    if not lines:
        return [], 'none'
    # 兜底：按原 LRC 相对节奏等比铺进分段（无 LRC 或无法对齐时的近似滚动文本）
    first_t = float(lines[0][0])
    last_t = max(first_t + 1.0, float(lines[-1][0]))
    span = max(20.0, seg_dur - 4.0)
    scale = span / max(span, last_t - first_t)
    out = []
    for x in lines:
        t = 2.0 + (float(x[0]) - first_t) * scale
        t = max(0.5, min(seg_dur - 1.0, t))
        if out and t < out[-1][0] + 0.4:
            t = out[-1][0] + 0.4
        if t > seg_dur - 0.5:
            break
        out.append([round(t, 2), str(x[1])])
    return out, 'approx'


def _run_job(key, item, manual_text, force):
    try:
        dur = float(item.get('page_duration') or item.get('duration') or 0)
        if dur <= 0:
            dur = 1800.0
        if item.get('_gmv_mode'):
            return _run_gmv(key, item, dur, force)
        # 缓存命中直接返回
        if not force and not manual_text.strip():
            cached = lyrmod._read_cache(key)
            if cached and cached.get('ok') and not cached.get('gmv_mode') and cached.get('source') == 'compilation' and cached.get('lyric_ver') == lyrmod.LYRIC_CACHE_VER and cached.get('comp_engine_v') == 2:
                _set_job(key, state='done', pct=100, cur_name='已加载缓存', lyric=cached, cached=True)
                return
        if item.get('_comp_pages') and not manual_text.strip():
            lines_p, acc = [], 0.0
            for p in item['_comp_pages']:
                nm = (p.get('part') or '').strip()
                if nm:
                    lines_p.append('%s %s' % (_fmt_sec(acc), nm))
                acc += float(p.get('duration') or 240)
            segs, mode, src_label = _extract_timed('\n'.join(lines_p), 0), 'timed', '多P分集标题列表'
        else:
            segs, mode, src_label = _discover(item, manual_text)
        if not segs:
            _set_job(key, state='error', pct=0, error='未能解析出歌单目录：可在弹窗里粘贴「mm:ss 歌名」或每行一个歌名的列表后再试')
            return
        _set_job(key, mode=mode, source_label=src_label, total_seg=len(segs),
                 cur_name='已解析 %d 首，准备分析音频包络…' % len(segs), pct=4)

        pack = _stream_full_flux(item, dur, key)
        if not pack:
            app.log('compilation: full flux unavailable, use proportional placement')
        flux_len_sec = len(pack[0]) * 0.05 if pack else dur

        global_lines = []
        exact_cnt, approx_cnt, miss_cnt = 0, 0, 0
        pos_cursor = 0.0
        n_total = len(segs)

        for i, (t0, name) in enumerate(segs):
            _set_job(key, done_seg=i, cur_name='正在匹配 %d/%d：%s' % (i + 1, n_total, name),
                     pct=round(42.0 + (i / max(1, n_total)) * 54.0, 1))
            if mode == 'timed':
                seg_start = max(0.0, float(t0) - 2.0)
                if i + 1 < len(segs):
                    next_t = float(segs[i + 1][0])
                else:
                    next_t = min(dur, max(float(t0) + 200.0, min(dur, flux_len_sec) - 1.0))
                seg_dur = max(20.0, min(next_t - seg_start, 900.0))
                if i + 1 == len(segs) and (dur - float(t0)) > 600 and (dur - float(t0)) > seg_dur * 1.5:
                    seg_dur = min(seg_dur, 420.0)
                search_dur = seg_dur
            else:
                rem_cnt = max(1, n_total - i)
                avg_est = max(20.0, (dur - pos_cursor) / float(rem_cnt))
                seg_start = max(0.0, min(pos_cursor, dur - 20.0))
                # 分段窗口直接采用当前剩余预算估计值（避免长窗口把整首原曲后段塞进来导致游标超前进）
                seg_dur = max(18.0, min(avg_est, dur - seg_start))
                search_dur = max(120.0, min(seg_dur, 260.0))

            lines, match_title, pid = _best_lyric_for_song(name, search_dur)
            local, how = _place_segment(lines, seg_start, seg_dur, _slice_pack(pack, seg_start, seg_start + seg_dur) if pack else None)
            if how in ('fit', 'shift'):
                exact_cnt += 1
            elif how == 'approx':
                approx_cnt += 1

            placed_start = seg_start
            if mode == 'ordered':
                avg_est = max(20.0, (dur - seg_start) / float(max(1, n_total - i)))
                if local and how in ('fit', 'shift'):
                    last_local = float(local[-1][0])
                    step = min(seg_dur, max(15.0, min(last_local + 2.5, avg_est * 1.35)))
                else:
                    step = seg_dur
                pos_cursor = min(dur - 5.0, max(seg_start + 12.0, seg_start + step))

            # 歌名切换提示行：优先保证不被前一段末行挤掉（放在前末行之后 0.3s）
            prev_end = global_lines[-1][0] if global_lines else 0.0
            marker_t = max(prev_end + 0.3, round(placed_start + 0.2, 2), 0.25)
            marker_txt = '【%d/%d】%s' % (i + 1, n_total, name)
            global_lines.append([round(marker_t, 2), marker_txt])
            for x in local:
                gt = round(placed_start + float(x[0]), 2)
                if gt < global_lines[-1][0] + 0.2:
                    gt = round(global_lines[-1][0] + 0.2, 2)
                if gt >= dur - 0.2:
                    break
                global_lines.append([gt, str(x[1])])
            if not local:
                miss_cnt += 1

        if global_lines and global_lines[-1][0] < dur * 0.62:
            global_lines.append([round(max(global_lines[-1][0] + 2.0, dur - 5.0), 2), '【合集播放完毕】'])
        # 清理过密行并保证在曲目内
        clean_all = []
        for x in global_lines:
            if x[0] >= dur:
                break
            if clean_all and x[0] < clean_all[-1][0] + 0.15:
                continue
            clean_all.append([round(x[0], 2), x[1]])
        if len(clean_all) < 4:
            _set_job(key, state='error', pct=0, error='未能拼接出有效歌词，请检查歌名是否清晰可搜')
            return

        note = '按「%s」拼接 %d 首：%d 段音频对齐、%d 段比例估算' % (src_label, n_total, exact_cnt, approx_cnt)
        if miss_cnt:
            note += '、%d 首未搜到歌词仅留歌名' % miss_cnt
        res = {
            'ok': True, 'source': 'compilation', 'source_name': '合集分段拼接',
            'match': '%d 首串烧/合集拼接（%s）' % (n_total, src_label),
            'lines': clean_all, 'has_time': True, 'time_ok': True,
            'lyric_ver': lyrmod.LYRIC_CACHE_VER, 'key': key,
            'compilation': True, 'comp_count': n_total, 'comp_engine_v': 2,
            'comp_exact': exact_cnt, 'comp_approx': approx_cnt, 'comp_miss': miss_cnt,
            'align_note': note,
        }
        try:
            lyrmod._attach_phonetics(res)
        except Exception:
            pass
        lyrmod._write_cache(key, dict(res))
        _set_job(key, state='done', pct=100, done_seg=n_total, cur_name='已生成 %d 首拼接歌词' % n_total, lyric=res)
    except Exception as e:
        import traceback
        app.log('compilation run err:', traceback.format_exc()[-500:])
        _set_job(key, state='error', pct=0, error='串烧歌词生成出错：' + str(e)[:120])


# ============================================================================
# GMV / 多曲混剪：全片离线人声识别（逐字时间戳）→ 短切片搜原曲 → RANSAC 拟合倍速与偏移
# 支持乱序、截片段、同一首歌多次出现、以及 1.2x / 0.8x 等变速与混响处理。
# ============================================================================
_GMV_NOISE_RE = re.compile(r'(字幕[:：]?\s*(?:by|BY)|感谢.*字幕|请订阅|点赞.*关注|^\W+$)', re.I)
_T2S_GM = None


def _gmv_norm(s):
    global _T2S_GM
    if _T2S_GM is None:
        try:
            _T2S_GM = lyrmod._s2t_maps()[1] or {}
        except Exception:
            _T2S_GM = {}
    s = ''.join(_T2S_GM.get(ch, ch) for ch in (s or ''))
    return re.sub(r'[^0-9a-z\u4e00-\u9fff\u3040-\u30ff]+', '', s.lower())


def _gmv_clean_asr(raw_lines):
    out = []
    for x in raw_lines or []:
        try:
            st, txt, et = float(x[0]), str(x[1] or '').strip(), float(x[2] if len(x) > 2 else x[0] + 3.0)
        except Exception:
            continue
        txt = re.sub(r'^\[[^\]]*\]\s*', '', txt).strip()
        if not txt or _GMV_NOISE_RE.search(txt) or '♪' in txt:
            continue
        if len(_gmv_norm(txt)) < 2:
            continue
        out.append((st, max(st + 0.3, et), txt))
    out.sort(key=lambda r: r[0])
    return out


def _gmv_base_song(title):
    s = str(title or '')
    if ' - ' in s:
        s = s.split(' - ', 1)[0]
    s = re.sub(r'[\(（\[【][^\)）\]】]*[\)）\]】]', '', s)
    s = re.sub(r'(Live|DJ|Remix|版|伴奏|降调|加速|完整版)', '', s, flags=re.I)
    return _gmv_norm(s)


def _gmv_slice_queries(rows_w, limit=3):
    # 保留空格与英文撇号的自然短语切片（直接截 6 字符去空格会把英文切成无意义子串如 youshou/theresa）
    uniq = []
    for r in rows_w:
        raw_txt = str(r[2] or '').strip()
        txt = raw_txt.lower().replace('’', "'").replace('‘', "'")
        txt = re.sub(r"[^0-9a-z\u4e00-\u9fff\u3040-\u30ff'\s]+", ' ', txt)
        txt = re.sub(r'\s+', ' ', txt).strip(" '")
        nt = _gmv_norm(raw_txt)
        if len(nt) < 4:
            continue
        # 过滤纯短促感叹或乱码过碎的行（如 ha / oh 重复但正常保留有内容句子）
        if len(txt.replace(' ', '')) < 5:
            continue
        if all(len(set(nt) & set(x[1])) < 0.6 * min(len(nt), len(x[1])) for x in uniq):
            uniq.append((r[0], nt, txt))
    if not uniq:
        return []
    if len(uniq) == 1:
        picks = [uniq[0]]
    elif len(uniq) == 2:
        picks = [uniq[0], uniq[1]]
    else:
        picks = [uniq[0], uniq[len(uniq) // 2], uniq[-1]]
    qs = []
    for _, nt, txt in picks:
        is_latin = sum(1 for ch in txt if ch.isascii() and ch.isalpha()) >= 0.7 * max(1, sum(1 for ch in txt if ch.isalnum()))
        q = ''
        if is_latin:
            words = txt.split(' ')
            words = [w for w in words if w]
            if len(words) >= 3:
                # 取 3~5 个完整英文单词（约 15~28 字符），优先跳过最前面的 I/you 虚词重词
                w0 = 0
                if words[0] in ('i', 'you', 'and', 'the', 'to', 'oh') and len(words) >= 5:
                    w0 = 1
                grp = words[w0:w0 + 4]
                q = ' '.join(grp).strip()
                if len(q) < 10 and len(words) > w0 + 4:
                    q = ' '.join(words[w0:w0 + 5]).strip()
            else:
                q = txt
        else:
            # 中文/日文自然短语 8~12 字，保留原有空格断句（type=1006 对自然日文/中文 LRC 切片命中极准）
            compact = txt.replace(' ', '')
            if len(compact) <= 10:
                q = txt
            else:
                q = compact[:11]
        q = q.strip()
        if q and q not in qs:
            qs.append(q)
    return qs[:limit]


def _gmv_char_stream(chars_raw):
    out = []
    for c in chars_raw or []:
        if len(c) < 3:
            continue
        ch = _gmv_norm(c[0])
        if ch:
            out.append((ch, float(c[1]), float(c[2])))
    out.sort(key=lambda x: x[1])
    return out


def _gmv_chunks_in_range(char_stream, cs_all, t_lo, t_hi):
    if not char_stream:
        return []
    i_lo = max(0, bisect.bisect_right(cs_all, t_lo) - 1)
    i_hi = min(len(char_stream), bisect.bisect_left(cs_all, t_hi) + 1)
    if i_hi - i_lo < 4:
        return []
    blocks = []
    b_start = i_lo
    for k in range(i_lo + 1, i_hi):
        if char_stream[k][1] - char_stream[k - 1][2] > 2.2:
            blocks.append((b_start, k))
            b_start = k
    blocks.append((b_start, i_hi))
    chunks = []
    for b0, b1 in blocks:
        if b1 - b0 < 4:
            continue
        t_first = char_stream[b0][1]
        t_last = char_stream[b1 - 1][2]
        if t_last - t_first > 16.0:
            s0 = t_first
            while s0 < t_last - 2.5:
                sub_idx = [i for i in range(b0, b1) if s0 - 0.4 <= char_stream[i][1] <= s0 + 14.5]
                if len(sub_idx) >= 4:
                    chunks.append((''.join(char_stream[i][0] for i in sub_idx),
                                   [char_stream[i][1] for i in sub_idx]))
                s0 += 10.0
        else:
            chunks.append((''.join(char_stream[i][0] for i in range(b0, b1)),
                           [char_stream[i][1] for i in range(b0, b1)]))
    return chunks


def _gmv_ls_refine(ta_pairs, a, b):
    if len(ta_pairs) < 2:
        return a, b
    mtl = sum(p[0] for p in ta_pairs) / len(ta_pairs)
    mta = sum(p[1] for p in ta_pairs) / len(ta_pairs)
    den = sum((p[0] - mtl) ** 2 for p in ta_pairs)
    if den > 1e-6:
        a2 = sum((p[0] - mtl) * (p[1] - mta) for p in ta_pairs) / den
        if 0.60 <= a2 <= 1.55:
            return a2, mta - a2 * mtl
    return a, b


def _gmv_pairs_for(lrc, chunks, sim_min=0.40):
    chunk_meta = [(sub, cs_sub, set(sub)) for sub, cs_sub in chunks]
    units = []
    for i, x in enumerate(lrc):
        try:
            tl = float(x[0])
        except Exception:
            continue
        nt1 = _gmv_norm(str(x[1] or ''))
        if len(nt1) >= 4:
            units.append((i, tl, nt1, 1.0))
        if i + 1 < len(lrc) and len(nt1) >= 3:
            nt2 = _gmv_norm(str(lrc[i + 1][1] or ''))
            if len(nt2) >= 3 and len(nt1 + nt2) <= 34:
                units.append((i, tl, nt1 + nt2, 1.04))
    best_by_li = {}
    for i, tl, nt, w_bonus in units:
        nset = set(nt)
        loc_best = []
        for sub, cs_sub, cset in chunk_meta:
            common = sum(1 for ch in nset if ch in cset)
            if common / max(1, len(nset)) < 0.35:
                continue
            sm = difflib.SequenceMatcher(None, nt, sub, autojunk=False)
            all_blocks = sm.get_matching_blocks()
            m_chars = sum(b.size for b in all_blocks if b.size > 0)
            cont = m_chars / max(1, len(nt))
            if cont < sim_min:
                continue
            b0 = None
            for b in all_blocks:
                if b.size >= 3 or b.size >= 0.4 * len(nt):
                    b0 = b
                    break
            if b0 is None:
                b0 = sm.find_longest_match(0, len(nt), 0, len(sub))
                if b0.size < 1:
                    continue
            # 按匹配块在歌词中的偏移回推句首时间
            pos = b0.b - b0.a
            if pos < 0 and cs_sub:
                dt = (cs_sub[1] - cs_sub[0]) if len(cs_sub) > 1 and cs_sub[1] > cs_sub[0] else 0.25
                ta_est = max(cs_sub[0] - 2.5, cs_sub[0] + pos * max(0.05, min(0.5, dt)))
            else:
                ta_est = cs_sub[max(0, min(len(cs_sub) - 1, pos))]
            loc_best.append((min(1.0, cont * w_bonus), ta_est))
        loc_best.sort(key=lambda z: z[0], reverse=True)
        kept = []
        for sc_s, ta_est in loc_best:
            if all(abs(ta_est - k[1]) > 1.6 for k in kept):
                kept.append((sc_s, ta_est))
            if len(kept) >= 2:
                break
        for sc_s, ta_est in kept:
            best_by_li.setdefault(i, []).append((sc_s, i, tl, ta_est))
    pairs = []
    for i, lst in best_by_li.items():
        lst.sort(key=lambda z: z[0], reverse=True)
        pairs.extend(lst[:3])
    pairs.sort(key=lambda z: z[0], reverse=True)
    return pairs


def _gmv_inliers(pairs, a, b, tol):
    used_li = set()
    inl = []
    for s, li, tl, ta in pairs:
        if li in used_li:
            continue
        if abs(a * tl + b - ta) <= tol:
            used_li.add(li)
            inl.append((tl, ta, s))
    return inl


def _gmv_fit_lrc(lrc, chunks, tol=1.6, seed=0, iters=180):
    pairs = _gmv_pairs_for(lrc, chunks)
    if len(pairs) < 3:
        return None
    rng = random.Random(seed)
    weights = [p[0] ** 2 + 0.05 for p in pairs]
    best_inl, best_score = [], -1.0
    for _ in range(iters):
        p1 = rng.choices(pairs, weights=weights, k=1)[0]
        cand2 = [p for p in pairs if p[1] != p1[1] and abs(p[2] - p1[2]) >= 4.0]
        if not cand2:
            break
        p2 = rng.choice(cand2)
        a = (p2[3] - p1[3]) / (p2[2] - p1[2])
        if not (0.68 <= a <= 1.42):
            continue
        b = p1[3] - a * p1[2]
        inl = _gmv_inliers(pairs, a, b, tol)
        sc = len(inl) * 10.0 + sum(x[2] for x in inl)
        if sc > best_score:
            best_inl, best_score = inl, sc
    if len(best_inl) < 3:
        return None
    sb = sorted(best_inl, key=lambda x: x[0])
    dt_l = sb[-1][0] - sb[0][0]
    a0 = (sb[-1][1] - sb[0][1]) / dt_l if dt_l > 2.0 else 1.0
    a = a0 if 0.68 <= a0 <= 1.42 else 1.0
    b = sorted(x[1] - a * x[0] for x in best_inl)[len(best_inl) // 2]
    for k_it in range(3):
        a, b = _gmv_ls_refine([(x[0], x[1]) for x in best_inl], a, b)
        if not (0.68 <= a <= 1.42):
            return None
        best_inl = _gmv_inliers(pairs, a, b, tol if k_it == 0 else max(1.05, tol * 0.72))
        if len(best_inl) < 3:
            return None
    tas = [x[1] for x in best_inl]
    sim_sum = sum(x[2] for x in best_inl)
    return {
        'a': a, 'b': b, 'n': len(best_inl), 'sim_sum': sim_sum,
        'avg_sim': sim_sum / max(1, len(best_inl)),
        'ta_min': min(tas), 'ta_max': max(tas), 'span': max(tas) - min(tas),
        'inliers': best_inl, 'pairs': pairs,
    }


def _gmv_run_asr(key, item, dur, force):
    safe = re.sub(r'[^0-9A-Za-z_\-]', '_', key)
    asr_out = os.path.join(lyrmod.LYRIC_DIR, safe + '.gmv_asr.json')
    if os.path.isfile(asr_out) and not item.get('_asr_force'):
        try:
            with open(asr_out, 'r', encoding='utf-8') as f:
                d = json.load(f)
            if (d.get('ok') and d.get('gmv_asr_v') == 2 and d.get('chars')
                    and (not dur or abs(float(d.get('dur') or 0) - dur) < max(25.0, dur * 0.08))):
                return d
        except Exception:
            pass
    src, is_local = '', False
    try:
        import cache_media as cm
        p = cm.local_audio_path(key)
        if p and os.path.isfile(p):
            src, is_local = p, True
    except Exception:
        pass
    if not src:
        try:
            pu = app.fetch_playurl(item, aq=30216)
            urls = (pu or {}).get('urls') or []
            src = urls[0] if urls else ''
        except Exception as e:
            app.log('gmv playurl err:', repr(e)[:120])
    if not src:
        raise RuntimeError('无法获取音频地址（请确认视频未失效且网络可用）')

    import hw_policy as _hwp
    if not _hwp.asr_runtime_ready() or not _hwp.resolve_asr_model_dir():
        raise RuntimeError('本地离线识别组件尚未安装，请先点击顶栏「✨ AI引擎」一键安装本地识别基础组件后再使用串烧打轴')
    cmd = _hwp.build_asr_anchor_cmd(asr_out, src, int(dur or 0), bool(is_local), True, '')
    try:
        if os.path.isfile(asr_out):
            os.remove(asr_out)
    except Exception:
        pass
    prog_file = asr_out + '.prog'
    try:
        _sub_env = _hwp.asr_subprocess_env()
    except Exception:
        _sub_env = None
    # 串烧整片 ASR 进入全局 GPU 唯一槽位（与歌词识别/识曲互斥，同线程重入安全）
    import contextlib as _ctxlib
    try:
        import moni_log as _ml
        _gmv_slot_cm = _ml.gpu_slot('串烧歌词识别 ' + str(item.get('title') or key)[:24], kind='asr', timeout=180)
    except Exception:
        _gmv_slot_cm = _ctxlib.nullcontext()
    with _gmv_slot_cm:
        _gmv_t0 = time.time()
        proc = subprocess.Popen(cmd, env=_sub_env, creationflags=(0x08000000 if os.name == 'nt' else 0))
        deadline = time.time() + max(360, min(2400, (dur or 600) * 2.5))
        last_pct = 8
        last_done_sec = 0.0
        last_prog_t = time.time()
        while time.time() < deadline:
            rc = proc.poll()
            try:
                if os.path.isfile(prog_file):
                    with open(prog_file, 'r', encoding='utf-8') as pf:
                        pr = json.load(pf)
                    tot = max(1.0, float(pr.get('total_sec') or dur or 1))
                    dn = min(tot, float(pr.get('done_sec') or 0))
                    if dn > last_done_sec + 0.1:
                        last_done_sec = dn
                        last_prog_t = time.time()
                    est_extra = min(95.0, max(0.0, (time.time() - last_prog_t) * (tot / 85.0))) if (rc is None and last_done_sec < tot) else 0.0
                    frac = min(0.99, (last_done_sec + est_extra) / tot)
                    pct = int(8 + 28 * frac)
                    if pct > last_pct:
                        last_pct = pct
                    _set_job(key, pct=last_pct,
                             cur_name='正在识别整片人声（本地离线）%d%% · 已识别 %d 句' % (int(last_pct), int(pr.get('lines') or 0)))
            except Exception:
                pass
            if rc is not None:
                break
            time.sleep(1.2)
        else:
            try:
                proc.kill()
            except Exception:
                pass
            raise RuntimeError('整片人声识别超时')
        try:
            with open(asr_out, 'r', encoding='utf-8') as f:
                d = json.load(f)
        except Exception:
            d = None
        if not d or not d.get('ok'):
            raise RuntimeError('人声识别失败' + ((': ' + str(d.get('error'))[:80]) if d and d.get('error') else '（未安装本地离线识别组件或音频无人声）'))
        try:
            import moni_log as _ml
            _ml.log_event('asr', '串烧整片人声识别',
                          detail='串烧「%s」整片人声识别完成，时长 %s 秒，生成时间戳缓存' % (item.get('title') or key, int(dur or 0)),
                          duration_ms=(time.time() - float(locals().get('_gmv_t0') or time.time())) * 1000.0,
                          files=[asr_out], status='ok')
        except Exception:
            pass
        return d


def _gmv_fetch_lrc(sid, sn, lrc_cache):
    if sid in lrc_cache:
        return lrc_cache[sid]
    ls = []
    try:
        if str(sid).startswith('lrclib:'):
            raw = lyrmod.parse_lrc(sn.get('syncedLyrics') or '')
        else:
            raw = lyrmod._cand_fetch('netease', sn) or []
        raw = lyrmod._clean_credit_lines(raw)
        ls = [x for x in raw if len(_gmv_norm(str(x[1]))) >= 2 and float(x[0]) >= 0]
    except Exception:
        ls = []
    if ls and float(ls[-1][0]) > 450.0:
        ls = []
    lrc_cache[sid] = ls
    return ls


def _gmv_refine_local(lrc, pairs, a, b, lo, hi, tol=1.15, pad=2.2):
    inl = [x for x in _gmv_inliers(pairs, a, b, tol) if lo - pad <= x[1] <= hi + pad]
    for _ in range(3):
        if len(inl) < 3:
            break
        a, b = _gmv_ls_refine([(x[0], x[1]) for x in inl], a, b)
        inl = [x for x in _gmv_inliers(pairs, a, b, tol) if lo - pad <= x[1] <= hi + pad]
    if len(inl) < 3 or not (0.68 <= a <= 1.42):
        return None
    ts_sorted = sorted(x[1] for x in inl)
    if any(ts_sorted[i + 1] - ts_sorted[i] > 14.0 for i in range(len(ts_sorted) - 1)):
        return None
    resids = [abs(x[1] - (a * x[0] + b)) for x in inl]
    avg_res = sum(resids) / len(resids)
    avg_sim = sum(x[2] for x in inl) / len(inl)
    tas = [x[1] for x in inl]
    span = max(tas) - min(tas)
    if avg_res > 0.65:
        return None
    if (len(inl) == 3 and (avg_sim < 0.60 or span < 3.5)) or (len(inl) >= 4 and avg_sim < 0.46):
        return None
    return {'a': a, 'b': b, 'n': len(inl), 'ta_min': min(tas), 'ta_max': max(tas),
            'avg_res': avg_res, 'max_res': max(resids), 'avg_sim': avg_sim, 'inl': inl}


def _gmv_seed_windows(asr, char_stream, dur, key):
    cs_all = [c[1] for c in char_stream]
    win, step = 24.0, 10.0
    end_t = dur if dur and dur > 0 else (char_stream[-1][2] + 5.0)
    windows = []
    t0 = 0.0
    while t0 < end_t - 5.0:
        windows.append((t0, min(end_t, t0 + win)))
        t0 += step
    lrc_cache, cand_pool = {}, {}
    seeds = []
    n_w = max(1, len(windows))
    for wi, (w0, w1) in enumerate(windows):
        _set_job(key, pct=round(38.0 + (wi / n_w) * 48.0, 1),
                 cur_name='正在按歌词匹配原曲 %d/%d 段（已锁定 %d 处）…' % (wi + 1, n_w, len(seeds)))
        rows_w = [r for r in asr if r[0] < w1 and r[1] > w0 and len(_gmv_norm(r[2])) >= 4]
        if len(rows_w) < 2:
            continue
        chunks_local = _gmv_chunks_in_range(char_stream, cs_all, w0 - 8, w1 + 8)
        if not chunks_local:
            continue
        qs = _gmv_slice_queries(rows_w, limit=3)
        votes, cands_fit, fitted = {}, [], set()

        def _eval(sid, title):
            if sid in fitted:
                return
            fitted.add(sid)
            ls = _gmv_fetch_lrc(sid, cand_pool[sid], lrc_cache)
            if len(ls) < 6:
                return
            f = _gmv_fit_lrc(ls, chunks_local, tol=1.6,
                             seed=(int(w0) * 31 + (int(sid[-4:]) if sid[-4:].isdigit() else sum(ord(ch) for ch in sid[-8:]) * 7)) & 0xffff,
                             iters=170)
            if not f:
                return
            win_inl = [x for x in f['inliers'] if w0 - 3.5 <= x[1] <= w1 + 3.5]
            nw = len(win_inl)
            if nw < 3:
                return
            tas = [x[1] for x in win_inl]
            span_w = max(tas) - min(tas)
            sim_w = sum(x[2] for x in win_inl) / nw
            if not (nw >= 3 and sim_w >= 0.45 and span_w >= 4.0):
                return
            pen = 22.0 if any(k in title.lower() for k in ('串烧', '金曲', '合集', 'megamix', 'mashup', 'poplove')) else 0.0
            f['nw'] = nw
            f['sim_w'] = sim_w
            f['w_ta_min'], f['w_ta_max'] = min(tas), max(tas)
            f['score_w'] = nw * 10.0 + sum(x[2] for x in win_inl) - pen
            f['sid'] = sid
            f['title'] = title
            f['base'] = _gmv_base_song(title)
            f['lrc'] = ls
            f['sn'] = cand_pool[sid]
            f['w0'], f['w1'] = w0, w1
            cands_fit.append(f)

        for qi, q in enumerate(qs):
            # 1) 歌词正文搜索 type=1006（碎片来自歌词，直接搜 LRC 正文避免被同名词曲名干扰）
            try:
                found = lyrmod.ne_search(q, limit=10, stype=1006) or []
            except Exception:
                found = []
            for rk, sn in enumerate(found[:10]):
                sid = str(sn.get('id') or '')
                if not sid:
                    continue
                votes[sid] = votes.get(sid, 0.0) + 2.1 / (rk + 1.4)
                cand_pool.setdefault(sid, sn)
            # 2) 首查询补一次常规歌曲搜索 type=1（防止短标题句 / 歌名直接出现在词里时遗漏）
            if qi == 0:
                try:
                    f1 = lyrmod.ne_search(q, limit=5, stype=1) or []
                except Exception:
                    f1 = []
                for rk, sn in enumerate(f1[:5]):
                    sid = str(sn.get('id') or '')
                    if not sid:
                        continue
                    votes[sid] = votes.get(sid, 0.0) + 0.9 / (rk + 1.5)
                    cand_pool.setdefault(sid, sn)
            # 3) 拉丁字母整词短语补充 LRCLIB 曲名检索（对完整歌名/标志性短句有效）
            latin_cnt = sum(1 for ch in q if ch.isascii() and ch.isalpha())
            if qi == 0 and latin_cnt >= 8 and len(q.split(' ')) >= 3:
                try:
                    import urllib.parse as _up
                    if hasattr(lyrmod, '_lrclib_rate_wait'):
                        lyrmod._lrclib_rate_wait()
                    larr = lyrmod._http_json_any(
                        'https://lrclib.net/api/search?q=' + _up.quote(q),
                        headers={'User-Agent': getattr(lyrmod, 'UA', 'Mozilla/5.0')}, timeout=8) or []
                    ladded = 0
                    for lc in larr:
                        if not isinstance(lc, dict) or lc.get('instrumental') or not (lc.get('syncedLyrics') or '').strip():
                            continue
                        if ladded >= 3:
                            break
                        lid = 'lrclib:' + str(lc.get('id'))
                        aname = str(lc.get('artistName') or '')
                        tname = str(lc.get('trackName') or '')
                        sn = {'id': str(lc.get('id')), 'name': tname,
                              'ar': [{'name': aname}] if aname else [], 'artists': [{'name': aname}] if aname else [],
                              'syncedLyrics': lc.get('syncedLyrics') or '', '_from_lrclib': True}
                        votes[lid] = votes.get(lid, 0.0) + 0.7 / (ladded + 1.5)
                        cand_pool.setdefault(lid, sn)
                        ladded += 1
                except Exception:
                    pass
            top_now = [s for s, _ in sorted(votes.items(), key=lambda x: x[1], reverse=True)[:10]]
            for sid in top_now[:6]:
                _eval(sid, lyrmod._cand_title(cand_pool[sid], 'netease'))
            if sum(1 for x in cands_fit if x['nw'] >= 5 and x['sim_w'] >= 0.72) >= 2:
                break
            time.sleep(0.04)
        top_final = [s for s, _ in sorted(votes.items(), key=lambda x: x[1], reverse=True)[:14]]
        for sid in top_final:
            _eval(sid, lyrmod._cand_title(cand_pool[sid], 'netease'))
        # 每个窗口保留 2 个不同曲目的候选（主候选 + 时间错开>8s 的次候选），供归并阶段竞争择优
        if cands_fit:
            cands_fit.sort(key=lambda f: f['score_w'], reverse=True)
            seeds.append(cands_fit[0])
            added_extra = 0
            for extra in cands_fit[1:]:
                b0 = seeds[-1]
                if extra['base'] != b0['base'] and abs(0.5 * (extra['w_ta_min'] + extra['w_ta_max']) - 0.5 * (b0['w_ta_min'] + b0['w_ta_max'])) > 7:
                    seeds.append(extra)
                    added_extra += 1
                    break
        for sid in [s for s, _ in sorted(votes.items(), key=lambda x: x[1], reverse=True)[:10]]:
            _eval(sid, lyrmod._cand_title(cand_pool[sid], 'netease'))
    return seeds


def _gmv_assemble_segments(seeds, char_stream, dur):
    cs_all = [c[1] for c in char_stream]
    seeds_sorted = sorted(seeds, key=lambda x: (-x['score_w'], -x['nw']))
    placed = []
    for s in seeds_sorted:
        lo = max(0.0, s['w_ta_min'] - 1.0)
        hi = s['w_ta_max'] + 2.5
        overlaps = [p for p in placed if lo < p['hi'] and hi > p['lo']]
        same_ov = [p for p in overlaps if p['base'] == s['base'] or p['sid'] == s['sid']]
        diff_ov = [p for p in overlaps if p not in same_ov]
        if same_ov and not diff_ov:
            p = same_ov[0]
            p['lo'] = min(p['lo'], lo)
            p['hi'] = max(p['hi'], hi)
            p['seeds'].append(s)
        elif not overlaps:
            placed.append({'lo': lo, 'hi': hi, 'base': s['base'], 'sid': s['sid'], 'seeds': [s]})

    # 第二轮：为窗口种子补充候选，但不按已放段预裁切（避免切掉首末句内点），统一在最后划边界
    for s in seeds_sorted:
        lo0 = max(0.0, s['w_ta_min'] - 1.0)
        hi0 = s['w_ta_max'] + 2.5
        if any(p['base'] == s['base'] and lo0 >= p['lo'] - 2 and hi0 <= p['hi'] + 2 for p in placed):
            continue
        if any(min(hi0, p['hi']) - max(lo0, p['lo']) > 0.6 * (hi0 - lo0) for p in placed):
            continue
        placed.append({'lo': lo0, 'hi': hi0, 'base': s['base'], 'sid': s['sid'],
                       'title': s['title'], 'seeds': [s]})

    # 逐段局部内点精修，并保留较宽范围映射行 all_lines（供边界重划时取用，不预丢边界句）
    cands = []
    for p in placed:
        lo_ref = min(s['w_ta_min'] for s in p['seeds'])
        hi_ref = max(s['w_ta_max'] for s in p['seeds'])
        chunks_g = _gmv_chunks_in_range(char_stream, cs_all, lo_ref - 8, hi_ref + 10)
        best_s = max(p['seeds'], key=lambda z: (z['nw'], z['sim_w']))
        ls = best_s['lrc']
        p['title'] = best_s['title']
        p['base'] = best_s['base']
        p['sid'] = best_s['sid']
        f = _gmv_fit_lrc(ls, chunks_g, tol=1.5, seed=int(p['lo'] + 1) & 0xffff, iters=240)
        if not f:
            continue
        pairs = f['pairs']
        rf = _gmv_refine_local(ls, pairs, f['a'], f['b'], lo_ref, hi_ref)
        if not rf:
            continue
        a, b = rf['a'], rf['b']
        all_lines = []
        for x in ls:
            tg = a * float(x[0]) + b
            if rf['ta_min'] - 4.0 <= tg <= rf['ta_max'] + 7.0:
                all_lines.append((round(tg, 2), str(x[1]).strip()))
        all_lines.sort()
        ded_all = []
        for t, txt in all_lines:
            if not ded_all or t - ded_all[-1][0] >= 0.3:
                ded_all.append((t, txt))
        if len(ded_all) >= 3:
            cands.append({
                'lo': rf['ta_min'] - 1.2, 'hi': rf['ta_max'] + 4.0,
                'base': p['base'], 'sid': p['sid'], 'title': p['title'],
                'a': a, 'b': b, 'all_lines': ded_all,
                'ta_first': rf['ta_min'], 'ta_last': rf['ta_max'],
                'n_inl': rf['n'], 'avg_res': rf['avg_res'],
                'score': rf['n'] * 12 + rf['avg_sim'] * 20 - rf['avg_res'] * 10,
            })

    # 贪心区间调度：不同歌高度重叠时只留高分候选；同曲相邻候选时间接近则合并由区间并集承接
    cands.sort(key=lambda c: -c['score'])
    kept = []
    for c in cands:
        skip = False
        for k in kept:
            c_a0, c_a1 = c['ta_first'], c['ta_last']
            k_a0, k_a1 = k['ta_first'], k['ta_last']
            ov = min(c_a1, k_a1) - max(c_a0, k_a0)
            a_len = max(1.0, min(c_a1 - c_a0, k_a1 - k_a0))
            # 只有锚定歌词区间本身重叠才算冲突，外扩 padding 重叠不挤掉相邻短段
            if ov > 0.30 * a_len:
                if c['base'] == k['base'] and max(k['ta_first'], c['ta_first']) - min(k['ta_last'], c['ta_last']) <= 11.0:
                    # 同曲重叠：若两段映射时间差 < 5s，直接扩展已有段覆盖范围并重映射其 LRC
                    if abs((c['a'] * ((c['lo'] - c['b']) / c['a']) + c['b']) - c['lo']) < 5 and abs(c['a'] - k['a']) < 0.14:
                        k['ta_first'] = min(k['ta_first'], c['ta_first'])
                        k['ta_last'] = max(k['ta_last'], c['ta_last'])
                        k['lo'] = min(k['lo'], c['lo'])
                        k['hi'] = max(k['hi'], c['hi'])
                        # 取两段 all_lines 中映射一致的部分合并
                        ml = k['all_lines'] + c['all_lines']
                        ml.sort()
                        dk = []
                        for t, txt in ml:
                            if dk and t - dk[-1][0] < 0.3:
                                continue
                            dk.append((t, txt))
                        k['all_lines'] = dk
                    skip = True
                    break
                skip = True
                break
        if not skip:
            kept.append(c)
    kept.sort(key=lambda c: c['ta_first'])
    # 相邻不同歌若重叠较多，保留内点数更多的一个（避免两首歌歌词混叠）
    final_kept = []
    for c in kept:
        if final_kept:
            p = final_kept[-1]
            if c['ta_first'] < p['ta_last'] and c['ta_last'] > p['ta_first']:
                # 内点区间高度交错的候选（一首歌内点落在另一首内点中间）丢弃弱者
                ov_a = min(c['ta_last'], p['ta_last']) - max(c['ta_first'], p['ta_first'])
                if ov_a > 0.60 * max(1.0, min(c['ta_last'] - c['ta_first'], p['ta_last'] - p['ta_first'])) and c['n_inl'] <= p['n_inl']:
                    continue
        final_kept.append(c)
    return final_kept


def _run_gmv(key, item, dur, force):
    try:
        if not force:
            cached = lyrmod._read_cache(key)
            if cached and cached.get('ok') and cached.get('source') == 'compilation' and cached.get('gmv_mode') and cached.get('lyric_ver') == lyrmod.LYRIC_CACHE_VER:
                _set_job(key, state='done', pct=100, cur_name='已加载 GMV 缓存', lyric=cached, cached=True)
                return
        _set_job(key, pct=5, cur_name='准备音频源并加载离线识别模型…', mode='gmv', source_label='GMV混剪自动识曲拼接')
        asr_json = _gmv_run_asr(key, item, dur, force)
        asr = _gmv_clean_asr(asr_json.get('lines'))
        char_stream = _gmv_char_stream(asr_json.get('chars'))
        if not dur or dur <= 0:
            dur = float(asr_json.get('dur') or 0) or (asr[-1][1] + 5.0 if asr else 0.0)
        if len(asr) < 6 or len(char_stream) < 40:
            _set_job(key, state='error', pct=0, error='整片人声识别字量过少，可能是纯伴奏 GMV；纯音乐请改用「识曲」或手动粘贴歌单')
            return
        seeds = _gmv_seed_windows(asr, char_stream, dur, key)
        _set_job(key, pct=90, cur_name='正在精修各段偏移与倍速…')
        segs = _gmv_assemble_segments(seeds, char_stream, dur)

        # 统一按相邻段内点首末中点划边界，再从完整映射行 all_lines 重新切取（不预丢边界句）
        n_segs = len(segs)
        bnds = [0.5 * (segs[i]['ta_last'] + segs[i + 1]['ta_first']) for i in range(max(0, n_segs - 1))]
        for i, s in enumerate(segs):
            # 段首始终贴近本段第一句锚定歌词，不能被前一段中点拉到几十秒前
            lo = max(0.0, s['ta_first'] - 2.2) if i == 0 else max(0.0, min(s['ta_first'] - 0.2, max(s['ta_first'] - 2.4, bnds[i - 1])))
            hi = (s['ta_last'] + 4.5) if i + 1 >= n_segs else max(s['ta_last'] + 0.8, min(s['ta_last'] + 4.5, bnds[i]))
            if i + 1 >= n_segs and dur:
                hi = min(hi, dur)
            hi = max(lo + 3.0, hi)
            s['lo'], s['hi'] = round(lo, 2), round(hi, 2)
            s['lines'] = [x for x in s['all_lines'] if s['lo'] <= x[0] < s['hi']]

        segs = [s for s in segs if len(s['lines']) >= 3]
        raw_blocks = []
        prev_end = 0.0
        for s in segs:
            ded = s['lines']
            # 歌名分段标题紧贴本段首句歌词前 1.6s（不留大段空白标题）
            m_t = round(max(prev_end + 0.35, ded[0][0] - 1.6), 2)
            block = [[m_t, s['title'], s]]
            t_prev = m_t
            for t, txt in ded:
                t2 = max(round(t, 2), round(t_prev + 0.25, 2))
                if dur and t2 >= dur - 0.1:
                    break
                block.append([round(t2, 2), txt])
                t_prev = round(t2, 2)
            if len(block) - 2 >= 3:
                raw_blocks.append(block)
            prev_end = t_prev if raw_blocks and raw_blocks[-1] is block else prev_end

        n_final = len(raw_blocks)
        if n_final == 0:
            _set_job(key, state='error', pct=0,
                     error='未能从人声里匹配到可定位的原曲片段（纯伴奏 GMV 或片段过碎时可改用「识曲」或普通串烧粘贴歌单）')
            return
        clean_lines, final_segs, prev_t = [], [], 0.0
        for idx, block in enumerate(raw_blocks, 1):
            mt = round(block[0][0], 2)
            if clean_lines and mt < clean_lines[-1][0] + 0.25:
                mt = round(clean_lines[-1][0] + 0.25, 2)
            clean_lines.append([mt, '【%d/%d】%s' % (idx, n_final, block[0][1])])
            prev_t = mt
            seg_lines = []
            for x in block[1:]:
                t = max(x[0], prev_t + 0.25)
                if dur and t >= dur - 0.05:
                    break
                clean_lines.append([round(t, 2), x[1]])
                seg_lines.append([round(t, 2), x[1]])
                prev_t = round(t, 2)
            if seg_lines:
                final_segs.append((block[0][2], seg_lines))
        # 保证段列表与最终有效行一致，重新生成精确序号
        if len(final_segs) != n_final:
            clean_lines = []
            prev_t = 0.0
            for idx, (s, seg_lines) in enumerate(final_segs, 1):
                mt = round(max(prev_t + 0.3, (seg_lines[0][0] if seg_lines else s['lo']) - 1.6), 2)
                clean_lines.append([mt, '【%d/%d】%s' % (idx, len(final_segs), s['title'])])
                prev_t = mt
                for t, txt in seg_lines:
                    t2 = round(max(t, prev_t + 0.25), 2)
                    clean_lines.append([t2, txt])
                    prev_t = t2
        if len(final_segs) == 0:
            _set_job(key, state='error', pct=0, error='匹配到的片段有效歌词过少')
            return

        speeds = [round(1.0 / s['a'], 2) for s, _ in final_segs]
        sp_min, sp_max = min(speeds), max(speeds)
        n_speed = sum(1 for sp in speeds if abs(sp - 1.0) >= 0.05)
        note = '全片人声识曲+变速拟合：识别 %d 段歌曲' % len(final_segs)
        if n_speed:
            note += '（其中 %d 段有变速补偿，倍速范围 %.2f~%.2fx）' % (n_speed, sp_min, sp_max)
        else:
            note += '（原速/近似原速播放）'
        res = {
            'ok': True, 'source': 'compilation', 'source_name': 'GMV混剪识曲拼接',
            'match': 'GMV混剪：识别出 %d 段歌曲' % len(final_segs),
            'lines': clean_lines, 'has_time': True, 'time_ok': True,
            'lyric_ver': lyrmod.LYRIC_CACHE_VER, 'key': key,
            'compilation': True, 'gmv_mode': True, 'comp_count': len(final_segs),
            'comp_engine_v': 2, 'comp_exact': len(final_segs), 'comp_approx': 0, 'comp_miss': 0,
            'gmv_segments': [{'start': round(s['lo'], 1), 'end': round(s['hi'], 1),
                              'title': s['title'], 'speed': round(1.0 / s['a'], 2)} for s, _ in final_segs],
            'align_note': note,
        }
        try:
            lyrmod._attach_phonetics(res)
        except Exception:
            pass
        lyrmod._write_cache(key, dict(res))
        _set_job(key, state='done', pct=100, done_seg=len(final_segs), total_seg=len(final_segs),
                 cur_name='已识别并拼接 %d 段歌词' % len(final_segs), lyric=res)
        app.log('gmv compilation ok:', key, 'segments=', len(final_segs), 'lines=', len(clean_lines),
                'gmv_segments=', res['gmv_segments'])
    except Exception as e:
        import traceback
        app.log('gmv compilation err:', traceback.format_exc()[-500:])
        _set_job(key, state='error', pct=0, error='GMV 歌词生成出错：' + str(e)[:120])
